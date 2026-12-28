"""Editor livre de parágrafos (PDF-32): ler os parágrafos, mudar texto, fonte, tamanho, cor, alinhamento e posição, e aplicar.

A leitura (texto e caixa de cada parágrafo) é conteúdo do documento: fica só no relatório cifrado, e o resultado do
trabalho leva contagens. A aplicação recebe o número da leitura e as alterações (página, parágrafo e o que muda); a
geometria vem sempre da leitura guardada no servidor, e o PdfCraft lê a página de novo antes de editar: se a nova
leitura não coincidir com a que a pessoa viu, nada é gravado. O resultado só é aceito depois da conferência pelo pypdf.
"""

from __future__ import annotations

import io
import json
import uuid

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, FloatObject, NameObject

from autospdf import catalogo, paragrafos, sinteticos
from autospdf.adaptadores import pdfcraft
from autospdf.adaptadores.pdfcraft import FalhaExecucao

P = sinteticos.Pagina


def _doc() -> bytes:
    return sinteticos.montar_pdf([
        P().texto(72, 760, "Peticao inicial", 20).texto(72, 720, "O autor requer a juntada dos documentos.", 12)
           .texto(72, 704, "Segunda linha do mesmo paragrafo.", 12).texto(72, 650, "Outro paragrafo separado.", 12),
        P().texto(72, 760, "Pedidos", 20).texto(72, 720, "Requer a citacao do reu.", 12),
    ], "Peticao")


def _girado(rotacao: int) -> bytes:
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(_doc())))
    for pg in w.pages:
        pg.rotate(rotacao)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def _enviar(u, nome: str, dados: bytes) -> dict:
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def _ler(u, executor, versao_id: str, **p) -> dict:
    r, t = u.operar("ler_paragrafos", [versao_id], executor, **p)
    assert r.status_code == 202, r.text
    return t


def _relatorio(u, t: dict) -> dict:
    assert t["estado"] == "concluido", t
    r = u.get(f"/api/v1/trabalhos/{t['id']}/relatorio")
    assert r.status_code == 200, r.text
    return r.json()


def _editar(u, executor, versao_id: str, leitura: str, edicoes: list[dict], **extra):
    return u.operar("editar_paragrafos", [versao_id], executor, leitura=leitura, edicoes=edicoes, **extra)


def _pedir(u, versao_id: str, leitura: str, edicoes: list[dict]):
    return u.post("/api/v1/operacoes/editar_paragrafos", json={"entradas": [versao_id], "parametros": {"leitura": leitura, "edicoes": edicoes}})


def _baixar(u, t: dict) -> bytes:
    assert t["estado"] == "concluido", t
    r = u.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo")
    assert r.status_code == 200, r.text
    return r.content


def _textos(pdf: bytes) -> list[str]:
    return [" ".join(pg.extract_text().split()) for pg in PdfReader(io.BytesIO(pdf)).pages]


def _cores(pdf: bytes, pagina: int) -> set[tuple[float, ...]]:
    """Cores de preenchimento (rg) usadas na página, arredondadas."""
    pg = PdfReader(io.BytesIO(pdf)).pages[pagina - 1]
    ops = ContentStream(pg.get_contents(), pg.pdf).operations
    return {tuple(round(float(v), 2) for v in args) for args, op in ops if op == b"rg"}


def _paragrafo(rel: dict, pagina: int, contendo: str) -> dict:
    pg = next(p for p in rel["paginas"] if p["pagina"] == pagina)
    return next(x for x in pg["paragrafos"] if contendo in x["texto"])


# ------------------------------------------------------------------ contrato
def test_catalogo_editor_de_texto():
    ler, editar = catalogo.OPERACOES["ler_paragrafos"], catalogo.OPERACOES["editar_paragrafos"]
    assert ler.saida == "relatorio" and not ler.altera_conteudo and ler.componente == "pdfcraft"
    assert editar.saida == "pdf" and editar.altera_conteudo and editar.componente == "pdfcraft"
    assert "confirmar_alteracao_assinado" in {p.nome for p in editar.parametros}
    for op in (ler, editar):  # editar é olhar a página e decidir: não entra em automações nem no MCP
        assert not op.automatizavel and "mcp" not in op.canais, op.id
    assert {p.nome: p for p in editar.parametros}["edicoes"].sigiloso  # o texto novo é conteúdo do documento


def test_edicoes_sao_validadas():
    op = catalogo.OPERACOES["editar_paragrafos"]
    leitura = str(uuid.uuid4())
    ok = catalogo.validar_parametros(op, {"leitura": leitura, "edicoes": [
        {"pagina": 2, "paragrafo": 1, "dx": 10, "dy": 0},
        {"pagina": 1, "paragrafo": 2, "texto": "  Novo\r\ntexto  ", "fonte": "times", "negrito": True, "tamanho": 14, "cor": "#1f3a93",
         "alinhamento": "centro", "largura": 300},
        {"pagina": 1, "paragrafo": 3, "texto": "   "},
    ]})
    assert ok["leitura"] == leitura
    assert ok["edicoes"] == [  # na ordem da página e do parágrafo; deslocamento zero é omitido; texto só de espaços apaga
        {"pagina": 1, "paragrafo": 2, "texto": "Novo\ntexto", "fonte": "times", "negrito": True, "tamanho": 14.0, "cor": "#1F3A93",
         "alinhamento": "centro", "largura": 300.0},
        {"pagina": 1, "paragrafo": 3, "texto": ""},
        {"pagina": 2, "paragrafo": 1, "dx": 10.0},
    ]
    ruins = [
        [],  # nada a aplicar
        [{"pagina": 1, "paragrafo": 1}],
        [{"pagina": 1, "paragrafo": 1, "dx": 0, "dy": 0}],
        [{"pagina": 1, "paragrafo": 1, "texto": "a"}, {"pagina": 1, "paragrafo": 1, "tamanho": 12}],  # o mesmo parágrafo duas vezes
        [{"pagina": 0, "paragrafo": 1, "texto": "a"}],
        [{"pagina": 1, "paragrafo": 0, "texto": "a"}],
        [{"pagina": "1", "paragrafo": 1, "texto": "a"}],
        [{"pagina": 1, "paragrafo": True, "texto": "a"}],
        [{"pagina": 1, "paragrafo": 1, "texto": "a\x00b"}],
        [{"pagina": 1, "paragrafo": 1, "texto": "x" * (paragrafos.MAX_TEXTO + 1)}],
        [{"pagina": 1, "paragrafo": 1, "fonte": "arial"}],
        [{"pagina": 1, "paragrafo": 1, "tamanho": 2}],
        [{"pagina": 1, "paragrafo": 1, "tamanho": 200}],
        [{"pagina": 1, "paragrafo": 1, "tamanho": "12"}],
        [{"pagina": 1, "paragrafo": 1, "cor": "azul"}],
        [{"pagina": 1, "paragrafo": 1, "alinhamento": "left"}],
        [{"pagina": 1, "paragrafo": 1, "dx": float("nan")}],
        [{"pagina": 1, "paragrafo": 1, "dy": float("inf")}],
        [{"pagina": 1, "paragrafo": 1, "dx": 5000}],
        [{"pagina": 1, "paragrafo": 1, "largura": 5}],
        [{"pagina": 1, "paragrafo": 1, "negrito": "sim"}],
        [{"pagina": 1, "paragrafo": 1, "texto": "", "tamanho": 12}],  # apagar não combina com formatar ou mover
        [{"pagina": 1, "paragrafo": 1, "caixa": [0, 0, 1, 1]}],  # a geometria nunca vem de fora
        [{"pagina": 1, "paragrafo": 1, "texto": "a", "font": "times"}],  # só as chaves do contrato
        [{"pagina": 1, "paragrafo": i, "texto": "a"} for i in range(1, paragrafos.MAX_EDICOES + 2)],
        [{"pagina": 1, "paragrafo": i, "texto": "x" * paragrafos.MAX_TEXTO} for i in range(1, paragrafos.MAX_TEXTO_TOTAL // paragrafos.MAX_TEXTO + 2)],
        {"pagina": 1},
    ]
    for e in ruins:
        with pytest.raises(catalogo.ParametroInvalido):
            catalogo.validar_parametros(op, {"leitura": leitura, "edicoes": e})
    with pytest.raises(catalogo.ParametroInvalido):
        catalogo.validar_parametros(op, {"leitura": "não é um número", "edicoes": [{"pagina": 1, "paragrafo": 1, "texto": "a"}]})


def _leitura(rotacao: int = 0) -> dict:
    deitada = rotacao in (90, 270)
    largura, altura = (842.0, 595.0) if deitada else (595.0, 842.0)
    caixa = [700.0, 72.0, 23.0, 122.0] if deitada else [72.0, 64.0, 122.0, 23.0]  # deitada, o texto corre na vertical da tela
    return {"paginas": [{"pagina": 1, "largura": largura, "altura": altura, "rotacao": rotacao, "paragrafos": [
        {"numero": 1, "texto": "Titulo", "caixa": caixa, "fonte": "Helvetica", "tamanho": 20.0, "linhas": 1, "recorte": False},
        {"numero": 2, "texto": "Desenhado como recorte", "caixa": [72.0, 100.0, 120.0, 20.0], "fonte": "F1", "tamanho": 12.0, "linhas": 1,
         "recorte": True}]}]}


def test_referencias_sao_conferidas_na_leitura_guardada():
    leitura = _leitura()
    paragrafos.conferir_referencias(leitura, [{"pagina": 1, "paragrafo": 1, "dx": 10, "dy": 700, "largura": 400}])
    ruins = [
        {"pagina": 2, "paragrafo": 1, "texto": "a"},  # página que não foi lida
        {"pagina": 1, "paragrafo": 3, "texto": "a"},  # parágrafo que não existe
        {"pagina": 1, "paragrafo": 2, "texto": "a"},  # texto desenhado como recorte: o PdfCraft não edita
        {"pagina": 1, "paragrafo": 1, "dx": -80},  # sairia pela esquerda
        {"pagina": 1, "paragrafo": 1, "dy": 770},  # sairia por baixo
        {"pagina": 1, "paragrafo": 1, "largura": 600},  # mais larga que a página
        {"pagina": 1, "paragrafo": 1, "dx": 100, "largura": 450},  # a largura nova a partir da posição nova passa da margem
    ]
    for e in ruins:
        with pytest.raises(paragrafos.EdicaoInvalida):
            paragrafos.conferir_referencias(leitura, [e])
    # numa página deitada (90° ou 270°) o texto corre na vertical da tela: a largura do parágrafo se mede na altura dela
    for rotacao in (90, 270):
        paragrafos.conferir_referencias(_leitura(rotacao), [{"pagina": 1, "paragrafo": 1, "largura": 190}])
        with pytest.raises(paragrafos.EdicaoInvalida):  # cabe na largura da tela (842), não na altura (595)
            paragrafos.conferir_referencias(_leitura(rotacao), [{"pagina": 1, "paragrafo": 1, "largura": 700}])


def test_deslocamento_da_tela_vira_o_da_pagina_conforme_a_rotacao():
    """dx e dy chegam como na tela (dy para baixo); o PdfCraft move na orientação da página sem rotação (dy para cima)."""
    esperado = {0: (20.0, -30.0), 90: (30.0, 20.0), 180: (-20.0, 30.0), 270: (-30.0, -20.0)}
    for rotacao, (dx, dy) in esperado.items():
        pedido = paragrafos.pedido_componente(_leitura(rotacao), [{"pagina": 1, "paragrafo": 1, "dx": 20.0, "dy": 30.0}])
        assert pedido == [{"pagina": 1, "paragrafo": 1, "dx": dx, "dy": dy}], rotacao
    pedido = paragrafos.pedido_componente(_leitura(), [{"pagina": 1, "paragrafo": 1, "texto": "Novo", "fonte": "courier", "italico": True,
                                                        "sublinhado": False, "tamanho": 14.0, "cor": "#000000", "alinhamento": "justificado"}])
    assert pedido == [{"pagina": 1, "paragrafo": 1, "texto": "Novo", "fonte": "courier", "italico": True, "sublinhado": False,
                       "tamanho": 14.0, "cor": "#000000", "alinhamento": "justify"}]


def test_interpretar_paragrafos_do_componente():
    bruto = {"count": 2, "page": 1, "paragraphs": [
        {"paragraph": 1, "text": "Petic\u0327a\u0303o inicial", "editor_text": "Petic\u0327a\u0303o inicial", "rect": [72.0, 64.0, 194.26, 87.0],
         "font": "Helvetica", "size": 20.0, "rows": [[1]], "lines": [1]},
        {"paragraph": 2, "text": "Texto recortado", "editor_text": "Texto\nrecortado", "rect": [72, 100, 200, 120], "font": "F1", "size": 12,
         "clipping": True, "rows": [[2], [3]], "lines": [2, 3]}]}
    assert pdfcraft.interpretar_paragrafos(bruto, 1) == [
        {"numero": 1, "texto": "Petição inicial", "caixa": [72.0, 64.0, 122.26, 23.0], "fonte": "Helvetica", "tamanho": 20.0, "linhas": 1,
         "recorte": False},
        {"numero": 2, "texto": "Texto recortado", "caixa": [72.0, 100.0, 128.0, 20.0], "fonte": "F1", "tamanho": 12.0, "linhas": 2,
         "recorte": True}]
    p = bruto["paragraphs"][0]
    hostis = [
        {"page": 2, "paragraphs": [p]},  # outra página
        {"page": 1, "paragraphs": "x"},
        {"page": 1, "paragraphs": [{**p, "paragraph": 2}]},  # a numeração começa em 1 e não pula
        {"page": 1, "paragraphs": [{**p, "rect": [0, 0, float("nan"), 1]}]},
        {"page": 1, "paragraphs": [{**p, "rect": [0, 0, 1]}]},
        {"page": 1, "paragraphs": [{**p, "rect": [10, 10, 5, 20]}]},  # caixa ao contrário
        {"page": 1, "paragraphs": [{**p, "text": 5}]},
        {"page": 1, "paragraphs": [{**p, "text": "a" * (pdfcraft.MAX_TEXTO_PARAGRAFO + 1)}]},
        {"page": 1, "paragraphs": [{**p, "size": -1}]},
        {"page": 1, "paragraphs": [{**p, "font": "F" * 300}]},
        {"page": 1, "paragraphs": [{**p, "clipping": "sim"}]},
        {"page": 1, "paragraphs": [{k: v for k, v in p.items() if k != "text"}]},  # sem texto (cópia proibida): não há o que editar
    ]
    for h in hostis:
        with pytest.raises(FalhaExecucao):
            pdfcraft.interpretar_paragrafos(h, 1)


# ------------------------------------------------------------------ fluxo completo, com o PdfCraft
def test_ler_e_editar_os_paragrafos(contas, executor):
    ana = contas["ana"]
    original = _doc()
    vid = _enviar(ana, "Peticao.pdf", original)["versao_atual"]["id"]
    t = _ler(ana, executor, vid)
    assert t["estado"] == "concluido", t
    assert t["resultado"]["edicao_texto"] == {"paginas": 2, "paragrafos": 5, "recortados": 0}
    assert "juntada" not in json.dumps(t["resultado"])  # o texto lido fica só no relatório cifrado

    rel = _relatorio(ana, t)
    assert rel["versao_id"] == vid and rel["tipo"] == "edicao_texto"
    p1 = rel["paginas"][0]
    assert (p1["pagina"], p1["rotacao"]) == (1, 0) and abs(p1["largura"] - 595) < 1 and abs(p1["altura"] - 842) < 1
    assert [x["texto"] for x in p1["paragrafos"]] == ["Peticao inicial", "O autor requer a juntada dos documentos. Segunda linha do mesmo paragrafo.",
                                                       "Outro paragrafo separado."]
    titulo, corpo = p1["paragrafos"][0], p1["paragrafos"][1]
    assert titulo["tamanho"] == 20.0 and corpo["linhas"] == 2 and not corpo["recorte"]
    x, y, w, h = titulo["caixa"]
    assert 70 < x < 74 and 55 < y < 70 and w > 100 and h > 15, titulo
    pedido_antes = _paragrafo(rel, 2, "citacao")["caixa"]

    edicoes = [
        {"pagina": 1, "paragrafo": 1, "tamanho": 24, "negrito": True, "cor": "#1F3A93", "alinhamento": "centro", "largura": 451},
        {"pagina": 1, "paragrafo": 2, "texto": "O autor requer a juntada dos documentos anexos e a citação do réu para responder no prazo legal."},
        {"pagina": 1, "paragrafo": 3, "texto": ""},
        {"pagina": 2, "paragrafo": 2, "dx": 20, "dy": 30},
    ]
    r, t2 = _editar(ana, executor, vid, t["id"], edicoes)
    assert r.status_code == 202, r.text
    assert t2["estado"] == "concluido", t2
    conf = t2["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["paginas_editadas"] == [1, 2], conf
    assert (conf["editados"], conf["removidos"], conf["movidos"], conf["sobreposicoes"]) == (4, 1, 1, []), conf
    assert "réu" not in json.dumps(t2["resultado"], ensure_ascii=False)

    novo = _baixar(ana, t2)
    textos = _textos(novo)
    assert "a citação do réu para responder no prazo legal" in textos[0] and "Outro paragrafo" not in textos[0], textos
    assert textos[1] == _textos(original)[1]  # na página 2 o parágrafo só mudou de lugar
    assert (0.12, 0.23, 0.58) in _cores(novo, 1)  # #1F3A93
    assert ana.get(f"/api/v1/versoes/{vid}/conteudo").content == original  # o original continua preservado

    # relendo a versão nova: o título ficou maior, em negrito e centralizado na largura nova; o pedido desceu e foi à direita
    nova = t2["resultado"]["saidas"][0]["versao_id"]
    rel2 = _relatorio(ana, _ler(ana, executor, nova))
    tit = _paragrafo(rel2, 1, "Peticao")
    assert tit["tamanho"] == 24.0 and "Bold" in tit["fonte"], tit
    x, _, w, _ = tit["caixa"]
    assert abs((x + w / 2) - (72 + 451 / 2)) < 1.5, tit
    depois = _paragrafo(rel2, 2, "citacao")["caixa"]
    assert abs(depois[0] - (pedido_antes[0] + 20)) < 1 and abs(depois[1] - (pedido_antes[1] + 30)) < 1, (pedido_antes, depois)

    # a leitura vale para a versão lida: a versão nova não pode usá-la
    r = _pedir(ana, nova, t["id"], [{"pagina": 1, "paragrafo": 1, "texto": "x"}])
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "leitura_de_outra_versao", r.text


def test_apagar_um_paragrafo_nao_desloca_os_outros(contas, executor):
    """Os números do pedido são os da leitura que a pessoa viu, mesmo quando um parágrafo anterior é apagado na mesma aplicação
    (sem listagem prévia, o PdfCraft renumeraria os seguintes)."""
    ana = contas["ana"]
    vid = _enviar(ana, "Apagar.pdf", _doc())["versao_atual"]["id"]
    t = _ler(ana, executor, vid, paginas="1")
    r, t2 = _editar(ana, executor, vid, t["id"], [{"pagina": 1, "paragrafo": 1, "texto": ""},
                                                  {"pagina": 1, "paragrafo": 3, "texto": "Terceiro trocado."}])
    assert t2["estado"] == "concluido", t2
    texto = _textos(_baixar(ana, t2))[0]
    assert "Peticao inicial" not in texto and "O autor requer a juntada" in texto and "Terceiro trocado." in texto, texto
    assert "Outro paragrafo" not in texto


def test_a_leitura_e_de_quem_pediu_e_as_referencias_existem(contas, executor):
    ana, bruno = contas["ana"], contas["bruno"]
    vid = _enviar(ana, "Contestacao.pdf", _doc())["versao_atual"]["id"]
    t = _ler(ana, executor, vid, paginas="1")
    assert t["estado"] == "concluido" and t["resultado"]["edicao_texto"]["paginas"] == 1, t
    um = [{"pagina": 1, "paragrafo": 1, "texto": "Contestacao"}]

    # outra pessoa não usa a leitura de Ana, nem sobre um arquivo dela mesma
    assert _pedir(bruno, _enviar(bruno, "Do Bruno.pdf", _doc())["versao_atual"]["id"], t["id"], um).status_code == 404
    # nem Ana sobre outro arquivo
    r = _pedir(ana, _enviar(ana, "Outro.pdf", _doc())["versao_atual"]["id"], t["id"], um)
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "leitura_de_outra_versao", r.text
    # a página e o parágrafo precisam existir na leitura, e o parágrafo não pode sair da página
    for e in ([{"pagina": 2, "paragrafo": 1, "texto": "a"}], [{"pagina": 1, "paragrafo": 9, "texto": "a"}],
              [{"pagina": 1, "paragrafo": 1, "dx": -100}], [{"pagina": 1, "paragrafo": 1, "dy": 900}],
              [{"pagina": 1, "paragrafo": 2, "largura": 700}]):
        r = _pedir(ana, vid, t["id"], e)
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "parametro_invalido", (e, r.text)
    # leitura de outra operação não serve
    r, outro = ana.operar("informacoes_pdf", [vid], executor)
    assert _pedir(ana, vid, outro["id"], um).status_code == 404
    assert _pedir(ana, vid, t["id"], um).status_code == 202


@pytest.mark.parametrize("rotacao", [90, 180, 270])
def test_pagina_girada_move_na_direcao_da_tela(contas, executor, rotacao):
    ana = contas["ana"]
    vid = _enviar(ana, f"Girada {rotacao}.pdf", _girado(rotacao))["versao_atual"]["id"]
    t = _ler(ana, executor, vid, paginas="2")
    rel = _relatorio(ana, t)
    pg = rel["paginas"][0]
    assert pg["rotacao"] == rotacao and (pg["largura"] > pg["altura"]) == (rotacao in (90, 270)), pg
    alvo = _paragrafo(rel, 2, "citacao")
    r, t2 = _editar(ana, executor, vid, t["id"], [{"pagina": 2, "paragrafo": alvo["numero"], "dx": 20, "dy": 30}])
    assert t2["estado"] == "concluido", t2
    nova = t2["resultado"]["saidas"][0]["versao_id"]
    depois = _paragrafo(_relatorio(ana, _ler(ana, executor, nova, paginas="2")), 2, "citacao")["caixa"]
    antes = alvo["caixa"]
    assert abs(depois[0] - (antes[0] + 20)) < 1 and abs(depois[1] - (antes[1] + 30)) < 1, (rotacao, antes, depois)


def test_na_pagina_com_escala_propria_a_caixa_e_a_folha_usam_a_mesma_medida(contas, executor):
    """UserUnit: a tela põe a caixa pela proporção com a folha, e o componente responde em pontos já multiplicados por ela."""
    ana, w, b = contas["ana"], PdfWriter(clone_from=io.BytesIO(_doc())), io.BytesIO()
    w.pages[0][NameObject("/UserUnit")] = FloatObject(2)
    w.write(b)
    rel = _relatorio(ana, _ler(ana, executor, _enviar(ana, "Escala.pdf", b.getvalue())["versao_atual"]["id"]))
    folha, x = rel["paginas"][0], _paragrafo(rel, 1, "Outro paragrafo")
    assert [x["caixa"][0] / folha["largura"], (x["caixa"][1] + x["caixa"][3]) / folha["altura"]] == pytest.approx([72 / 595, (842 - 650) / 842], abs=0.01)
    assert (rel["paginas"][1]["largura"], rel["paginas"][1]["altura"]) == (595, 842)


def test_leitura_divergente_descarta_o_resultado(contas, executor, monkeypatch):
    """Se a página lida de novo na hora de aplicar não coincidir com a leitura que a pessoa viu, os números não valem mais."""
    ana = contas["ana"]
    d = _enviar(ana, "Divergente.pdf", _doc())
    vid = d["versao_atual"]["id"]
    t = _ler(ana, executor, vid)
    original = pdfcraft.PdfCraft.editar_paragrafos

    def editar(self, dados, edicoes):
        novo, feito = original(self, dados, edicoes)
        feito["paginas"][0]["antes"][1]["texto"] = "Outro texto no lugar"
        return novo, feito
    monkeypatch.setattr(pdfcraft.PdfCraft, "editar_paragrafos", editar)
    r, t2 = _editar(ana, executor, vid, t["id"], [{"pagina": 1, "paragrafo": 2, "texto": "Trocado"}])
    assert t2["estado"] == "falhou" and t2["erro"]["codigo"] == "leitura_divergente", t2
    assert len(ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1  # nada foi gravado


def test_caractere_sem_fonte_falha_e_texto_sobreposto_e_avisado(contas, executor):
    ana = contas["ana"]
    d = _enviar(ana, "Fontes.pdf", _doc())
    vid = d["versao_atual"]["id"]
    t = _ler(ana, executor, vid, paginas="1")
    r, t2 = _editar(ana, executor, vid, t["id"], [{"pagina": 1, "paragrafo": 2, "texto": "Teste \U0001F600 aqui"}])
    assert t2["estado"] == "falhou" and t2["erro"]["codigo"] == "caracteres_nao_aceitos", t2
    assert "parágrafo 2 da página 1" in t2["erro"]["mensagem"] and "\U0001F600" not in t2["erro"]["mensagem"]
    assert len(ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1

    # um texto bem maior avança sobre o parágrafo de baixo: o PdfCraft aplica, e o resultado avisa onde conferir
    r, t3 = _editar(ana, executor, vid, t["id"], [{"pagina": 1, "paragrafo": 2, "texto": " ".join(["palavra"] * 120)}])
    assert t3["estado"] == "concluido", t3
    assert t3["resultado"]["conferencia"]["sobreposicoes"] == [1], t3["resultado"]


def test_pagina_sem_texto_e_pdf_assinado(contas, executor):
    ana = contas["ana"]
    vazio = _enviar(ana, "Em branco.pdf", sinteticos.montar_pdf([P()], "Vazio"))["versao_atual"]["id"]
    t = _ler(ana, executor, vazio)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "sem_texto_editavel", t

    assinado = _enviar(ana, "Assinado.pdf", sinteticos.peticao_assinada())["versao_atual"]["id"]
    t = _ler(ana, executor, assinado)  # ler não altera nada: não pede confirmação
    rel = _relatorio(ana, t)
    alvo = rel["paginas"][0]["paragrafos"][0]
    r = _pedir(ana, assinado, t["id"], [{"pagina": 1, "paragrafo": alvo["numero"], "tamanho": 16}])
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao", r.text
    r, t2 = _editar(ana, executor, assinado, t["id"], [{"pagina": 1, "paragrafo": alvo["numero"], "tamanho": 16}],
                    confirmar_alteracao_assinado=True)
    assert t2["estado"] == "concluido" and t2["resultado"]["conferencia"]["estado"] == "conferida", t2
