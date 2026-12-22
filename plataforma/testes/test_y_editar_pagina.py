"""Edição na página (PDF-32): substituir texto e anotar, pelo PdfCraft, com conferência independente e o original preservado."""

from __future__ import annotations

import io

from pypdf import PdfReader

from autospdf import sinteticos

P = sinteticos.Pagina


def _doc() -> bytes:
    return sinteticos.montar_pdf([
        P().texto(72, 760, "Peticao inicial", 20).texto(72, 720, "O autor requer a juntada dos documentos.", 12),
        P().texto(72, 760, "Pedidos", 20).texto(72, 720, "Requer a citacao do reu e a juntada dos documentos anexos.", 12),
        P().texto(72, 760, "Encerramento", 20).texto(72, 720, "Termos em que pede deferimento.", 12),
    ], "Peticao")


def _saida(u, t) -> bytes:
    assert t["estado"] == "concluido", t["erro"]
    return u.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content


def _anots(pdf: bytes) -> list[list[dict]]:
    out = []
    for pg in PdfReader(io.BytesIO(pdf)).pages:
        lista = [a.get_object() for a in (pg.get("/Annots") or [])]
        out.append([a for a in lista if a.get("/Subtype") not in ("/Popup", "/Link", "/Widget")])
    return out


def test_substituir_texto_corrige_so_o_trecho_e_preserva_o_original(contas, executor):
    ana = contas["ana"]
    original = _doc()
    d = ana.enviar("Peticao.pdf", original).json()
    vid = d["versao_atual"]["id"]
    r, t = ana.operar("substituir_texto", [vid], executor, procurar="juntada", substituir="inclusao", paginas="2")
    assert r.status_code == 202, r.text
    novo = _saida(ana, t)
    res = t["resultado"]
    assert res["conferencia"]["estado"] == "conferida" and res["conferencia"]["substituidos"] == 1, res
    paginas = [p.extract_text() for p in PdfReader(io.BytesIO(novo)).pages]
    assert "inclusao" in paginas[1] and "juntada" not in paginas[1]
    assert "juntada" in paginas[0]  # a página 1 ficou fora do pedido
    assert ana.get(f"/api/v1/versoes/{vid}/conteudo").content == original

    # todas as páginas, palavra inteira: "documentos" nas páginas 1 e 2
    r, t = ana.operar("substituir_texto", [vid], executor, procurar="documentos", substituir="papeis")
    assert t["resultado"]["conferencia"]["substituidos"] == 2, t["resultado"]
    texto = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(_saida(ana, t))).pages)
    assert "documentos" not in texto and texto.count("papeis") == 2

    # nada encontrado: falha clara, sem nova versão
    r, t = ana.operar("substituir_texto", [vid], executor, procurar="inexistente", substituir="x")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "texto_nao_encontrado", t
    # página fora do documento
    r, t = ana.operar("substituir_texto", [vid], executor, procurar="juntada", substituir="x", paginas="9")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "parametro_invalido"
    # quebra de linha no trecho procurado é recusada antes da fila
    r, _ = ana.operar("substituir_texto", [vid], executor, procurar="a\nb", substituir="x")
    assert r.status_code == 422


def test_destacar_marca_todas_as_paginas_com_o_trecho_e_nao_muda_o_texto(contas, executor):
    ana = contas["ana"]
    original = _doc()
    vid = ana.enviar("Peticao.pdf", original).json()["versao_atual"]["id"]
    r, t = ana.operar("anotar", [vid], executor, tipo="destacar", procurar="juntada", cor="#FFD400")
    assert r.status_code == 202, r.text
    novo = _saida(ana, t)
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["paginas"] == [1, 2] and conf["ocorrencias"] == 2, conf
    anots = _anots(novo)
    assert [len(a) for a in anots] == [1, 1, 0]
    assert anots[0][0]["/Subtype"] == "/Highlight" and str(anots[0][0].get("/T")) == "Ana Teste"
    antes = [p.extract_text() for p in PdfReader(io.BytesIO(original)).pages]
    assert [p.extract_text() for p in PdfReader(io.BytesIO(novo)).pages] == antes

    # riscar só na página 2
    r, t = ana.operar("anotar", [vid], executor, tipo="riscar", procurar="citacao", paginas="2", cor="#D32F2F")
    assert [len(a) for a in _anots(_saida(ana, t))] == [0, 1, 0]
    # trecho que não existe
    r, t = ana.operar("anotar", [vid], executor, tipo="sublinhar", procurar="inexistente")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "texto_nao_encontrado"


def test_caixa_de_texto_retangulo_e_nota_nas_areas_desenhadas(contas, executor):
    ana = contas["ana"]
    vid = ana.enviar("Peticao.pdf", _doc()).json()["versao_atual"]["id"]
    area = {"pagina": 3, "x": 0.1, "y": 0.5, "largura": 0.4, "altura": 0.08}
    r, t = ana.operar("anotar", [vid], executor, tipo="caixa_texto", areas=[area], texto="Conferido pela equipe", cor="#1565C0")
    assert r.status_code == 202, r.text
    novo = _saida(ana, t)
    anots = _anots(novo)
    assert [len(a) for a in anots] == [0, 0, 1]
    caixa = anots[2][0]
    assert caixa["/Subtype"] == "/FreeText" and "Conferido pela equipe" in str(caixa["/Contents"])
    assert [round(float(v), 2) for v in caixa["/C"]] == [0.08, 0.4, 0.75]  # no FreeText, /C é o fundo: a cor escolhida (#1565C0)
    assert str(caixa["/DA"]).startswith("0 0 0 rg")  # letras em preto
    x0, y0, x1, y1 = sorted(float(v) for v in caixa["/Rect"][::2]) + sorted(float(v) for v in caixa["/Rect"][1::2])
    x0, x1, y0, y1 = x0, y0, x1, y1  # (x0, x1) e (y0, y1) já ordenados acima
    w, h = (float(v) for v in PdfReader(io.BytesIO(novo)).pages[2].mediabox[2:])
    # a área vai de 10% a 50% da largura e de 50% a 58% da altura, contada do topo (no PDF, contada de baixo)
    assert abs(x0 - 0.1 * w) < 3 and abs(x1 - 0.5 * w) < 3 and abs(y1 - 0.5 * h) < 3 and abs(y0 - 0.42 * h) < 3, (x0, x1, y0, y1)
    r, t = ana.operar("anotar", [vid], executor, tipo="retangulo", areas=[area, {**area, "pagina": 1}], cor="#D32F2F")
    assert [len(a) for a in _anots(_saida(ana, t))] == [1, 0, 1]
    r, t = ana.operar("anotar", [vid], executor, tipo="nota", areas=[area], texto="Ver jurisprudência")
    nota = _anots(_saida(ana, t))[2][0]
    assert nota["/Subtype"] == "/Text" and "jurisprud" in str(nota["/Contents"])

    # o servidor confere o que cada escolha precisa
    for params in ({"tipo": "destacar"}, {"tipo": "caixa_texto", "texto": "x"}, {"tipo": "caixa_texto", "areas": [area]},
                   {"tipo": "retangulo"}):
        r, _ = ana.operar("anotar", [vid], executor, **params)
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "parametro_invalido", (params, r.text)


def test_pdf_assinado_exige_decisao_explicita(contas, executor):
    ana = contas["ana"]
    vid = ana.enviar("Assinado.pdf", sinteticos.peticao_assinada()).json()["versao_atual"]["id"]
    r, t = ana.operar("anotar", [vid], executor, tipo="destacar", procurar="Peti")
    assert (r.status_code == 409) or (t and t["estado"] == "falhou"), r.text
