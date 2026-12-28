"""Comentário que não traz o próprio desenho (o destaque e a nota que muitos programas gravam só com as medidas). O leitor da pessoa desenha, e o núcleo também:
ele não pode sumir só porque a página foi separada do arquivo, nem levar para a imagem o dado que se mandou tarjar."""

from __future__ import annotations

import io

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, NumberObject, TextStringObject

from autospdf import ocr_blocos, sinteticos
from imagem_png import pontos_escuros
from test_z_campos_preenchidos import _enviar, _formulario
from test_z_opcoes_protecao import _fazer, _imagem

N = NameObject
AREA = (60 / 595, 1 - 570 / 842, 410 / 595, 1 - 510 / 842)


def _medidas(*v) -> ArrayObject:
    return ArrayObject([FloatObject(x) for x in v])


PRETO, TRACO = _medidas(0, 0, 0), DictionaryObject({N("/W"): NumberObject(3)})
QUADRO = _medidas(72, 560, 400, 560, 72, 520, 400, 520)
COMENTARIOS = {
    "Highlight": {"QuadPoints": QUADRO, "C": PRETO}, "Underline": {"QuadPoints": QUADRO, "C": PRETO}, "StrikeOut": {"QuadPoints": QUADRO, "C": PRETO},
    "FreeText": {"Contents": TextStringObject("CPF 123.456.789-09"), "DA": TextStringObject("/Helv 24 Tf 0 g")},
    "Square": {"C": PRETO, "BS": TRACO}, "Circle": {"C": PRETO, "BS": TRACO}, "Ink": {"C": PRETO, "BS": TRACO, "InkList": ArrayObject([_medidas(80, 530, 200, 550, 390, 525)])},
    "Line": {"C": PRETO, "BS": TRACO, "L": _medidas(80, 530, 390, 550)}, "Polygon": {"C": PRETO, "BS": TRACO, "Vertices": _medidas(80, 530, 390, 550, 300, 525)},
    "PolyLine": {"C": PRETO, "BS": TRACO, "Vertices": _medidas(80, 530, 390, 550, 300, 525)}, "Text": {"Contents": TextStringObject("nota")}, "Caret": {"C": PRETO},
}


def _comentado(tipo: str, paginas: int = 1, base: bytes | None = None, sinais: int = 4) -> bytes:
    w = PdfWriter(clone_from=io.BytesIO(base or sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 700, f"Folha {n}") for n in range(1, paginas + 1)])))
    p = w.pages[0]
    if "/Annots" not in p:
        p[N("/Annots")] = ArrayObject()
    p["/Annots"].append(w._add_object(DictionaryObject({N("/Type"): N("/Annot"), N("/Subtype"): N("/" + tipo), N("/F"): NumberObject(sinais),
        N("/Rect"): _medidas(72, 520, 400, 560),
                                                       N("/P"): p.indirect_reference, **{N("/" + k): v for k, v in COMENTARIOS[tipo].items()}})))
    s = io.BytesIO()
    w.write(s)
    return s.getvalue()


def _escuros(executor, pdf: bytes, pagina: int = 1) -> int:
    return pontos_escuros(_imagem(executor, pdf, pagina, 72), AREA)


@pytest.mark.parametrize("tipo", COMENTARIOS)
def test_a_pagina_separada_mostra_o_mesmo_comentario(executor, tipo):
    pdf = _comentado(tipo, paginas=2)
    no_arquivo = _escuros(executor, pdf)
    separada = ocr_blocos.recortar_paginas(pdf, [1], comentarios=True)
    assert no_arquivo > 0 and abs(_escuros(executor, separada) - no_arquivo) <= no_arquivo * 0.02
    assert len(PdfReader(io.BytesIO(separada)).pages) == 1 and b"Folha 2" not in separada   # nada mais do documento foi junto
    assert _escuros(executor, ocr_blocos.recortar_paginas(pdf, [1])) == 0                   # quem não pede fica sem ele
    assert _escuros(executor, ocr_blocos.recortar_paginas(_comentado(tipo, sinais=2), [1], comentarios=True)) == 0   # oculto continua oculto


def test_o_visualizador_mostra_o_comentario_junto_do_campo(contas):
    """O campo sem desenho faz a página ir separada para o núcleo, mesmo num arquivo pequeno."""
    ana = contas["ana"]
    versao = _enviar(ana, _comentado("Highlight", base=_formulario()))
    assert pontos_escuros(ana.get(f"/api/v1/versoes/{versao}/paginas/1/miniatura?largura=480").content, AREA) > 5000


def test_o_efeito_em_blocos_leva_o_comentario(contas, executor):
    uma, tres = (_fazer(contas["ana"], executor, "efeito_digitalizacao", _comentado("Highlight", paginas=n), rotacao="nenhuma")[0] for n in (1, 3))
    assert _escuros(executor, uma) > 5000 and _escuros(executor, tres) > 5000


@pytest.mark.parametrize("paginas", [1, 10], ids=["inteiro", "blocos"])
def test_a_tarja_em_imagem_nao_desenha_a_nota_com_o_dado(contas, executor, paginas):
    for parametros in ({"tipos": ["cpf"]}, {"termos": "123.456.789-09"}):
        novo, _ = _fazer(contas["ana"], executor, "tarjar_texto", _comentado("FreeText", paginas), rasterizar=True, **parametros)
        assert _escuros(executor, novo) == 0


@pytest.mark.parametrize("tipo, dito", [("Ink", "1 anotação"), (None, None)])
def test_achatar_diz_o_que_nao_entrou_na_imagem(contas, executor, tipo, dito):
    pdf = _comentado(tipo) if tipo else sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 700, "Folha")])
    _, conf = _fazer(contas["ana"], executor, "achatar", pdf, somente_formularios=False)
    observacoes = conf.get("observacoes") or []
    assert [dito in x and "sem desenho próprio" in x for x in observacoes] == ([True] if dito else []), conf
