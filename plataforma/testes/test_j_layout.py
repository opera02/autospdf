"""Layout de páginas (PDF-26): recorte, tamanho, várias por folha, livreto, página única, pôster e sobreposição."""

from __future__ import annotations

import io

import httpx
import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject, RectangleObject

from autospdf import automacoes, sinteticos
from conftest import URL_NUCLEO
from imagem_png import caixa_escura

P = sinteticos.Pagina
CINCO = sinteticos.montar_pdf([P().texto(72, 760, f"Topo {i}", 24).texto(72, 60, f"Base {i}", 24) for i in range(1, 6)], "Cinco páginas")


def _ler(dados: bytes) -> PdfReader:
    return PdfReader(io.BytesIO(dados))


def _textos(dados: bytes) -> list[str]:
    return [" ".join((p.extract_text() or "").split()) for p in _ler(dados).pages]


def _tamanhos(dados: bytes) -> list[tuple[int, int]]:
    return [(round(float(p.cropbox.width)), round(float(p.cropbox.height))) for p in _ler(dados).pages]


def _gravar(w: PdfWriter) -> bytes:
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _girar(dados: bytes, pagina: int = 1, angulo: int = 90) -> bytes:
    w = PdfWriter(clone_from=io.BytesIO(dados))
    w.pages[pagina - 1].rotate(angulo)
    return _gravar(w)


def _executar(usuario, executor, op, dados, **params):
    d = usuario.enviar(f"Layout {op}.pdf", dados).json()
    r, t = usuario.operar(op, [d["versao_atual"]["id"]], executor, **params)
    assert r.status_code == 202, r.text
    assert t["estado"] == "concluido", t["erro"]
    s = t["resultado"]["saidas"]
    assert len(s) == 1 and s[0]["documento_id"] == d["id"] and s[0]["numero"] == 2
    assert usuario.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content == dados
    return usuario.get(f"/api/v1/versoes/{s[0]['versao_id']}/conteudo").content


def _caixa_escura(dados: bytes, pagina: int = 1) -> tuple[int, int, int, int]:
    """Caixa (x0, y0, x1, y1), em pixels a 72 dpi, do que aparece escuro na página renderizada pelo núcleo."""
    png = httpx.post(URL_NUCLEO + "/api/v1/convert/pdf/img", files={"fileInput": ("a.pdf", dados, "application/pdf")}, timeout=60,
                     data={"imageFormat": "png", "singleOrMultiple": "single", "pageNumbers": str(pagina), "dpi": "72", "colorType": "greyscale"}).content
    return caixa_escura(png)


def _quadrado() -> bytes:
    p = P()
    p.retangulos_depois.append((100, 500, 200, 200, 0.0))
    return sinteticos.montar_pdf([p], "Quadrado")


# ---------------------------------------------------------------- recorte
def test_recortar_area_mantem_links_rotacao_e_as_demais_paginas(contas, executor):
    """O recorte do núcleo refaz a página e perde links e rotação; o da plataforma só muda as caixas da página."""
    w = PdfWriter(clone_from=io.BytesIO(_girar(CINCO, 2)))
    w.add_annotation(0, Link(rect=(72, 750, 200, 790), url="https://exemplo.local"))
    dados = _executar(contas["ana"], executor, "recortar", _gravar(w), area=[{"pagina": 1, "x": 0, "y": 0, "largura": 1, "altura": 0.5}],
                      paginas="1-2")
    assert _tamanhos(dados)[0] == (595, 421) and _tamanhos(dados)[2] == (595, 842)
    pags = _ler(dados).pages
    assert len(pags[0]["/Annots"]) == 1 and pags[1].get("/Rotate") == 90
    # Página 2 girada: a metade de cima do que se vê é a metade esquerda da página sem rotação.
    assert [round(float(v)) for v in pags[1].cropbox] == [0, 0, 298, 842]


def test_recortar_avisa_que_o_conteudo_de_fora_continua_e_pode_elimina_lo(contas, executor):
    ana, area = contas["ana"], [{"pagina": 1, "x": 0, "y": 0, "largura": 1, "altura": 0.5}]
    assert "Base 1" in _textos(_executar(ana, executor, "recortar", CINCO, area=area))[0]
    dados = _executar(ana, executor, "recortar", CINCO, area=area, eliminar_fora=True)
    assert _tamanhos(dados)[0] == (595, 421) and not any(_textos(dados))  # virou imagem: nada fica por baixo
    x0, y0, x1, y1 = _caixa_escura(dados)
    assert 60 < x0 < 90 and 50 < y0 < 100  # o que estava dentro continua visível
    op = next(o for o in ana.get("/api/v1/operacoes").json()["operacoes"] if o["id"] == "recortar")
    assert "continua no arquivo" in op["observacao"]


def test_remover_margens_acompanha_o_conteudo_mesmo_em_pagina_girada(contas, executor):
    for dados in (_quadrado(), _girar(_quadrado())):
        saida = _executar(contas["ana"], executor, "remover_margens", dados, folga=0)
        larg, alt = _tamanhos(saida)[0]
        assert abs(larg - 200) <= 3 and abs(alt - 200) <= 3, (larg, alt)
    com_folga = _tamanhos(_executar(contas["ana"], executor, "remover_margens", _quadrado(), folga=10))[0]
    assert all(abs(v - (200 + 2 * 10 * 72 / 25.4)) <= 3 for v in com_folga), com_folga


# ---------------------------------------------------------------- redesenho das páginas
def test_tamanho_da_pagina(contas, executor):
    dados = _executar(contas["ana"], executor, "redimensionar_paginas", CINCO, tamanho="A5")
    assert set(_tamanhos(dados)) == {(420, 595)} and _textos(dados) == _textos(CINCO)


def _com_o_que_fica_fora_das_paginas(dados: bytes) -> bytes:
    from pypdf.annotations import Text

    w = PdfWriter(clone_from=io.BytesIO(dados))
    w.add_annotation(0, Link(rect=(72, 750, 200, 790), url="https://exemplo.local"))
    w.add_annotation(1, Text(rect=(100, 100, 120, 120), text="Conferir a data"))
    w.add_attachment("planilha.csv", b"a;b")
    fatos = w.add_outline_item("Dos fatos", 0)
    w.add_outline_item("Da prova", 1, parent=fatos)
    return _gravar(w)


@pytest.mark.parametrize("params", [{"tamanho": "A4"}, {"tamanho": "KEEP"}, {"tamanho": "CUSTOM", "largura": 210, "altura": 297}, {"tamanho": "A4", "orientacao": "PORTRAIT"}])
def test_paginas_que_ja_tem_o_tamanho_pedido_ficam_como_estao(contas, executor, params):
    ana, dados = contas["ana"], _com_o_que_fica_fora_das_paginas(CINCO)
    _, t = ana.operar("redimensionar_paginas", [ana.enviar("Já em A4.pdf", dados).json()["versao_atual"]["id"]], executor, **params)
    assert t["estado"] == "concluido" and not t["resultado"]["saidas"], t
    assert t["resultado"]["conferencia"]["estado"] == "sem_mudanca" and "já têm" in t["resultado"]["conferencia"]["resumo"]


def test_uma_pagina_fora_do_tamanho_basta_para_redesenhar(contas, executor):
    misto = PdfWriter(clone_from=io.BytesIO(CINCO))
    misto.pages[3].mediabox = RectangleObject((0, 0, 612, 792))
    for dados, params in ((_gravar(misto), {"tamanho": "A4"}), (CINCO, {"tamanho": "A4", "orientacao": "LANDSCAPE"}), (CINCO, {"tamanho": "A4", "escala": 90})):
        assert len(_tamanhos(_executar(contas["ana"], executor, "redimensionar_paginas", dados, **params))) == 5


@pytest.mark.parametrize("op, params", [("redimensionar_paginas", {"tamanho": "A5"}), ("varias_por_folha", {"por_folha": "2"}), ("livreto", {}), ("pagina_unica", {})])
def test_o_que_ficou_so_no_original_e_dito(contas, executor, op, params):
    ana = contas["ana"]
    for dados, esperado in ((_com_o_que_fica_fora_das_paginas(CINCO), ["Ficaram só no original: 2 marcadores, 1 anexo, 1 link e o texto de 1 comentário."]), (CINCO, [])):
        _, t = ana.operar(op, [ana.enviar(f"{op}.pdf", dados).json()["versao_atual"]["id"]], executor, **params)
        assert t["estado"] == "concluido" and t["resultado"]["saidas"], t
        assert (t["resultado"]["conferencia"].get("observacoes") or []) == esperado, t["resultado"]["conferencia"]


@pytest.mark.parametrize("op, params", [("redimensionar_paginas", {"tamanho": "A3"}), ("varias_por_folha", {"por_folha": "4"}),
                                        ("livreto", {}), ("poster", {"colunas": 1, "linhas": 1})])
def test_pagina_girada_nao_sai_esticada(contas, executor, op, params):
    """Sozinho, o núcleo estica páginas com /Rotate (medido em 2026-12-20)."""
    dados = _executar(contas["ana"], executor, op, _girar(_quadrado()), **params)
    x0, y0, x1, y1 = _caixa_escura(dados)
    assert abs((x1 - x0) - (y1 - y0)) <= 3 and x1 - x0 > 40, (x0, y0, x1, y1)


def test_orientacao_automatica_acompanha_cada_pagina(contas, executor):
    """Uma página deitada no meio dos autos continua deitada, sem encolher para caber em pé."""
    dados = _executar(contas["ana"], executor, "redimensionar_paginas", _girar(CINCO, 2), tamanho="A5")
    vistos = [tuple(reversed(t)) if p.get("/Rotate", 0) % 180 else t for t, p in zip(_tamanhos(dados), _ler(dados).pages)]
    assert vistos == [(420, 595), (595, 420)] + [(420, 595)] * 3


def test_pagina_recortada_antes_usa_so_a_parte_visivel(contas, executor):
    w = PdfWriter(clone_from=io.BytesIO(_quadrado()))
    w.pages[0].cropbox = RectangleObject((100, 500, 300, 700))  # MediaBox continua inteira
    x0, _, x1, _ = _caixa_escura(_executar(contas["ana"], executor, "redimensionar_paginas", _gravar(w), tamanho="A4"))
    assert x1 - x0 >= 590  # o quadrado visível ocupa a largura da folha


def test_tamanho_personalizado_e_escala(contas, executor):
    ana = contas["ana"]
    dados = _executar(ana, executor, "redimensionar_paginas", _quadrado(), tamanho="CUSTOM", largura=100, altura=200)
    assert _tamanhos(dados) == [(283, 567)]
    x0, _, x1, _ = _caixa_escura(_executar(ana, executor, "redimensionar_paginas", _quadrado(), tamanho="KEEP", escala=50))
    assert abs((x1 - x0) - 100) <= 3


def test_achatar_em_imagem_respeita_a_rotacao(contas, executor):
    dados = _executar(contas["ana"], executor, "achatar", _girar(_quadrado()), somente_formularios=False)
    x0, y0, x1, y1 = _caixa_escura(dados)
    assert _tamanhos(dados) == [(842, 595)] and abs((x1 - x0) - (y1 - y0)) <= 3


def test_varias_por_folha(contas, executor):
    dados = _executar(contas["ana"], executor, "varias_por_folha", CINCO, por_folha="2", orientacao="LANDSCAPE", borda=True)
    assert _tamanhos(dados)[0] == (842, 595)
    assert _textos(dados) == ["Topo 1 Base 1 Topo 2 Base 2", "Topo 3 Base 3 Topo 4 Base 4", "Topo 5 Base 5"]


def test_livreto_na_ordem_de_dobra(contas, executor):
    oito = sinteticos.montar_pdf([P().texto(72, 700, f"p{i}", 24) for i in range(1, 9)], "Oito")
    assert _textos(_executar(contas["ana"], executor, "livreto", oito)) == ["p8 p1", "p2 p7", "p6 p3", "p4 p5"]


def test_pagina_unica(contas, executor):
    dados = _executar(contas["ana"], executor, "pagina_unica", CINCO)
    assert _tamanhos(dados) == [(595, 842 * 5)] and all(f"Base {i}" in _textos(dados)[0] for i in range(1, 6))


def test_pagina_unica_recusa_altura_que_os_leitores_nao_abrem(contas, executor):
    ana = contas["ana"]
    longo = sinteticos.montar_pdf([P().texto(72, 700, f"p{i}") for i in range(18)], "Longo")  # 18 x 842 > 14.400 pontos
    vid = ana.enviar("Longo.pdf", longo).json()["versao_atual"]["id"]
    _, t = ana.operar("pagina_unica", [vid], executor)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pagina_longa_demais", t


def test_poster(contas, executor):
    dados = _executar(contas["ana"], executor, "poster", _quadrado(), colunas=2, linhas=3, folha="A4")
    assert _tamanhos(dados) == [(595, 842)] * 6


def test_valores_de_formulario_e_carimbos_nao_somem(contas, executor):
    """O núcleo redesenha só o conteúdo da página; campos preenchidos e carimbos (anotações) precisam ser fixados antes."""
    campo = b'[{"name":"nome","type":"text","pageIndex":0,"x":72,"y":500,"width":200,"height":20,"defaultValue":"Maria Exemplo"}]'
    com_campo = httpx.post(URL_NUCLEO + "/api/v1/form/add-fields", timeout=60, files=[
        ("file", ("a.pdf", CINCO, "application/pdf")), ("fields", ("f.json", campo, "application/json"))]).content
    w = PdfWriter(clone_from=io.BytesIO(com_campo))
    ap = DecodedStreamObject()
    ap.set_data(b"BT /F1 12 Tf 5 8 Td (JUNTADO AOS AUTOS) Tj ET")
    fonte = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    ap.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"), NameObject("/BBox"): RectangleObject((0, 0, 200, 30)),
               NameObject("/Resources"): DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): fonte})})})
    w.add_annotation(0, DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Stamp"), NameObject("/F"): NumberObject(4),
                                          NameObject("/Rect"): RectangleObject((300, 300, 500, 330)), NameObject("/AP"): DictionaryObject({NameObject("/N"): w._add_object(ap)})}))
    for op, params in (("varias_por_folha", {"por_folha": "2"}), ("redimensionar_paginas", {"tamanho": "A5"}), ("pagina_unica", {}), ("livreto", {})):
        texto = " ".join(_textos(_executar(contas["ana"], executor, op, _gravar(w), **params)))
        assert "Maria Exemplo" in texto and "JUNTADO AOS AUTOS" in texto, (op, texto)


# ---------------------------------------------------------------- sobrepor
def test_sobrepor_papel_timbrado_em_todas_as_paginas(contas, executor):
    ana = contas["ana"]
    timbre = sinteticos.montar_pdf([P().texto(300, 810, "Escritório Exemplo", 12)], "Timbre")
    base, sobre = (ana.enviar(n, d).json()["versao_atual"]["id"] for n, d in (("Petição.pdf", CINCO), ("Timbre.pdf", timbre)))
    r, t = ana.operar("sobrepor", [base, sobre], executor, camada="fundo")
    assert t["estado"] == "concluido", t["erro"]
    s = t["resultado"]["saidas"][0]
    assert s["numero"] == 1  # arquivo novo; os dois originais ficam como estão
    textos = _textos(ana.get(f"/api/v1/versoes/{s['versao_id']}/conteudo").content)
    assert len(textos) == 5 and all("Escritório Exemplo" in x and f"Topo {i}" in x for i, x in enumerate(textos, 1))
    r, t = ana.operar("sobrepor", [base, sobre], executor, camada="frente", repetir=False)
    textos = _textos(ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content)
    assert ["Escritório Exemplo" in x for x in textos] == [True, False, False, False, False]


def test_sobrepor_fica_em_pe_em_pagina_girada_e_preserva_links(contas, executor):
    ana = contas["ana"]
    w = PdfWriter(clone_from=io.BytesIO(_girar(sinteticos.montar_pdf([P()], "Vazia"))))
    w.add_annotation(0, Link(rect=(72, 750, 200, 790), url="https://exemplo.local"))
    faixa = P()
    faixa.retangulos_depois.append((0, 742, 595, 100, 0.0))  # faixa no topo de uma folha em pé
    ids = [ana.enviar(n, d).json()["versao_atual"]["id"]
           for n, d in (("Girada.pdf", _gravar(w)), ("Faixa.pdf", sinteticos.montar_pdf([faixa], "Faixa")))]
    _, t = ana.operar("sobrepor", ids, executor)
    assert t["estado"] == "concluido", t["erro"]
    dados = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    x0, y0, x1, y1 = _caixa_escura(dados)
    assert y0 <= 2 and (x1 - x0) > 4 * (y1 - y0), (x0, y0, x1, y1)  # continua uma faixa horizontal no topo do que se vê
    assert len(_ler(dados).pages[0]["/Annots"]) == 1


def test_girar_automatico(contas, executor):
    """Depende do Tesseract no ambiente do núcleo (presente na imagem Linux do compose)."""
    ana = contas["ana"]
    d = ana.enviar("Torto.pdf", _girar(CINCO, 2, 180)).json()
    r, t = ana.operar("endireitar_paginas", [d["versao_atual"]["id"]], executor)
    assert r.status_code == 202, r.text
    if t["estado"] != "concluido":
        pytest.xfail(f"correção de orientação indisponível neste ambiente (núcleo sem Tesseract): {t['erro']['codigo']}")
    dados = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    assert all(int(p.get("/Rotate", 0)) % 360 == 0 for p in _ler(dados).pages)


# ---------------------------------------------------------------- validação e automação
def test_parametros_invalidos(contas):
    ana = contas["ana"]
    vid = ana.enviar("Validar layout.pdf", CINCO).json()["versao_atual"]["id"]
    duas = [{"pagina": 1, "x": 0, "y": 0, "largura": 0.5, "altura": 0.5}] * 2
    for op, params in (("recortar", {}), ("recortar", {"area": duas}), ("remover_margens", {"folga": -1}), ("varias_por_folha", {"por_folha": "3"}),
                       ("poster", {"colunas": 11}), ("redimensionar_paginas", {"tamanho": "CUSTOM", "largura": 100}),
                       ("redimensionar_paginas", {"tamanho": "Z9"})):
        r = ana.post(f"/api/v1/operacoes/{op}", json={"entradas": [vid], "parametros": params})
        assert r.status_code == 422, (op, params, r.text)


def test_pagina_fora_do_documento_falha_com_mensagem_clara(contas, executor):
    ana = contas["ana"]
    vid = ana.enviar("Curto.pdf", sinteticos.anexo()).json()["versao_atual"]["id"]
    for op, params in (("recortar", {"area": [{"pagina": 1, "x": 0, "y": 0, "largura": 1, "altura": 0.5}], "paginas": "9"}),
                       ("remover_margens", {"paginas": "9"})):
        _, t = ana.operar(op, [vid], executor, **params)
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pagina_inexistente", t


def test_operacoes_de_layout_entram_em_automacoes():
    permitidas = set(automacoes.operacoes_permitidas())
    assert {"remover_margens", "redimensionar_paginas", "varias_por_folha", "livreto", "pagina_unica", "poster", "endireitar_paginas"} <= permitidas
    assert "sobrepor" not in permitidas
