"""Página girada, recortada, ou com o giro guardado no grupo de páginas: a folha que vira imagem, ou que é redesenhada, continua com a medida e a
posição em que a pessoa a vê. Contra o núcleo de verdade."""

from __future__ import annotations

import base64
import io

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, NameObject, NumberObject

from autospdf import execucao_js, ferramentas_pdf, imagem_cor, layout, sinteticos
from autospdf.adaptadores.stirling import Resposta
from imagem_png import caixa_escura, png
from test_z_imagem_em_blocos import _inverte

P, N = sinteticos.Pagina, NameObject
PNG = base64.b64encode(png(40, 20)).decode()


def _gravar(w: PdfWriter) -> bytes:
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _girado(*giros: int, recorte: tuple[int, int, int, int] | None = None, no_grupo: bool = False) -> bytes:
    """Uma página por giro, com uma barra preta perto do canto de cima da folha gravada."""
    folha = P().texto(72, 700, "Texto da folha", 14)
    folha.retangulos_depois.append((60, 730, 160, 30, 0.0))
    w = PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf([folha] * len(giros))))
    for p, g in zip(w.pages, giros):
        if g and not no_grupo:
            p[N("/Rotate")] = NumberObject(g)
        if recorte:
            p[N("/CropBox")] = ArrayObject(map(NumberObject, recorte))
    if no_grupo:
        w.root_object["/Pages"][N("/Rotate")] = NumberObject(giros[0])
    return _gravar(w)


def _aplicar(ana, executor, op: str, pdf: bytes, **parametros) -> bytes:
    vid = ana.enviar("Autos.pdf", pdf).json()["versao_atual"]["id"]
    r, t = ana.operar(op, [vid], executor, **parametros)
    assert r.status_code == 202, r.text
    assert t["estado"] == "concluido", t["erro"]
    return ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content


def _vista(executor, pdf: bytes) -> list[tuple]:
    """Onde a barra aparece em cada página, em pontos."""
    return [caixa_escura(img, 25) for img in executor.stirling.imagens_paginas(pdf, 1, len(PdfReader(io.BytesIO(pdf)).pages), 72)]


VIRAM_IMAGEM = [("tarjar_regioes", {"regioes": [{"pagina": 1, "x": 0.9, "y": 0.9, "largura": 0.02, "altura": 0.02}]}), ("tarjar_texto", {"termos": "nada", "rasterizar": True}),
                ("achatar", {"somente_formularios": False}), ("marca_dagua", {"texto": "MINUTA", "rasterizar": True, "opacidade": 0.05}),
                ("marca_dagua_imagem", {"imagem": PNG, "rasterizar": True, "opacidade": 0.05}), ("efeito_digitalizacao", {"rotacao": "nenhuma"})]


@pytest.mark.parametrize("op, parametros", VIRAM_IMAGEM, ids=[op for op, _ in VIRAM_IMAGEM])
@pytest.mark.parametrize("pdf", [_girado(90, 0, 270, 180), _girado(0, 90, recorte=(40, 300, 440, 800)), _girado(90, 90, no_grupo=True)], ids=["giradas", "recortadas", "no-grupo"])
def test_folha_que_vira_imagem_continua_como_era_vista(contas, executor, op, parametros, pdf):
    """O núcleo desenha a página girada e grava a imagem na folha sem o giro: ela saía espremida."""
    novo = _aplicar(contas["ana"], executor, op, pdf, **parametros)
    antes, depois = (ferramentas_pdf.info_paginas(x)["tamanhos"] for x in (pdf, novo))
    assert all(a == pytest.approx(d, abs=1.5) for a, d in zip(antes, depois)) and len(antes) == len(depois), (antes, depois)
    folga = 35 if op == "efeito_digitalizacao" else 3   # o efeito põe uma borda em volta, a folha encolhe para caber, e o tanto varia a cada vez
    for n, (a, d) in enumerate(zip(_vista(executor, pdf), _vista(executor, novo)), 1):
        assert a == pytest.approx(d, abs=folga), (n, a, d)


def test_inverter_todas_as_cores_recebe_a_folha_como_ela_aparece(contas, executor, monkeypatch):
    """O núcleo desta máquina não tem o programa que inverte: confere-se o que ele recebe. Ele gravava a folha já girada numa página que gira de novo."""
    enviados, original = [], executor.stirling.chamar

    def chamar(endpoint, arquivos, *a, **k):
        if "replace-invert" not in endpoint:
            return original(endpoint, arquivos, *a, **k)
        enviados.append(arquivos[0][1])
        return Resposta(_inverte(arquivos[0][1]), "application/pdf", 1)

    monkeypatch.setattr(executor.stirling, "chamar", chamar)
    pdf = _girado(90, 0, 180)
    novo = _aplicar(contas["ana"], executor, "cores", pdf, modo="inverter_tudo")
    assert enviados and not any(layout.vista_diferente(x) for x in enviados)
    assert ferramentas_pdf.info_paginas(novo)["tamanhos"] == ferramentas_pdf.info_paginas(pdf)["tamanhos"]


@pytest.mark.parametrize("giro", [90, 180, 270])
def test_giro_guardado_no_grupo_nao_conta_duas_vezes(contas, executor, giro):
    pdf = _girado(giro, giro, no_grupo=True)
    fixado, _ = layout.fixar_paginas(pdf)
    assert [p.rotation for p in PdfReader(io.BytesIO(fixado)).pages] == [0, 0]
    assert _vista(executor, fixado) == [pytest.approx(x, abs=2) for x in _vista(executor, pdf)]
    novo = _aplicar(contas["ana"], executor, "recortar", pdf, como="medidas", cortar_cima=1)
    (l0, a0), (l1, a1) = ferramentas_pdf.info_paginas(pdf)["tamanhos"][0], ferramentas_pdf.info_paginas(novo)["tamanhos"][0]
    assert (l1, a1) == (pytest.approx(l0, abs=1), pytest.approx(a0 - 72 / 25.4, abs=1)), "o corte é no alto da folha como ela aparece"


def test_marca_de_tarja_falsa_cai_no_lugar_em_pagina_com_escala_propria(contas, executor):
    """Com UserUnit 2, o verificador responde em pontos já dobrados, e a tela mede a página sem a escala."""
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(sinteticos.anexo_tarja_falsa())))
    w.pages[0][NameObject("/UserUnit")] = NumberObject(2)
    lugares = []
    for pdf in (sinteticos.anexo_tarja_falsa(), _gravar(w)):
        vid = contas["ana"].enviar("Tarja.pdf", pdf).json()["versao_atual"]["id"]
        assert contas["ana"].operar("verificar_tarjas", [vid], executor)[1]["estado"] == "concluido"
        verificacao, = contas["ana"].get(f"/api/v1/versoes/{vid}/verificacoes").json()["verificacoes"]
        lugares.append([a["retangulo"] for a in verificacao["achados"]])
    assert lugares[0] and lugares[1] == lugares[0]


def test_a_conferencia_ve_a_pagina_que_nao_devia_mudar():
    """O pypdf trata o conteúdo da página como um dicionário vazio: o teste de existência dava falso, e nada era comparado."""
    antes, depois = (sinteticos.montar_pdf([P().texto(72, 700, "Um"), P().texto(72, y, "Dois")]) for y in (700, 500))
    a, d = PdfReader(io.BytesIO(antes)), PdfReader(io.BytesIO(depois))
    assert imagem_cor._conferir_insercao(a, a, {1}, imagem=False)["estado"] == "conferida"
    assert imagem_cor._conferir_insercao(a, d, {1}, imagem=False) == {"estado": "divergente", "leitor": "pypdf", "motivo": "a página 2 também foi alterada."}
    assert execucao_js.conferir(antes, antes)["estado"] == "conferida"
    assert execucao_js.conferir(antes, depois)["estado"] == "divergente"


@pytest.mark.parametrize("op, parametros", [("cores", {"modo": "inverter_tudo"}), ("efeito_digitalizacao", {"rotacao": "nenhuma"})], ids=["cores", "efeito"])
def test_pdf_maior_que_o_nucleo_nao_vai_inteiro_para_ser_endireitado(contas, executor, monkeypatch, op, parametros):
    """Com campo e uma página girada, o arquivo todo ia ao achatamento antes de ser dividido em blocos."""
    import os
    from pypdf.generic import DictionaryObject, TextStringObject
    from autospdf import capacidade

    w = PdfWriter(clone_from=io.BytesIO(_girado(*[90, 0, 0, 0] * 3)))
    campo = DictionaryObject({N("/Type"): N("/Annot"), N("/Subtype"): N("/Widget"), N("/FT"): N("/Tx"), N("/T"): TextStringObject("nome"),
                              N("/V"): TextStringObject("Ana"), N("/DA"): TextStringObject("/Helv 10 Tf 0 g"),
                              N("/Rect"): ArrayObject(map(NumberObject, (72, 600, 200, 620)))})
    ref = w._add_object(campo)
    w.pages[1][N("/Annots")] = ArrayObject([ref])
    w.root_object[N("/AcroForm")] = w._add_object(DictionaryObject({N("/Fields"): ArrayObject([ref])}))
    w.add_attachment("peso.bin", os.urandom(600_000))   # pesa no arquivo e não vai nos blocos
    pdf = _gravar(w)
    maximo, enviados, original = 300_000, [], executor.stirling.chamar

    def chamar(endpoint, arquivos, *a, **k):
        enviados.append(len(arquivos[0][1]))
        if "replace-invert" in endpoint:
            return Resposta(_inverte(arquivos[0][1]), "application/pdf", 1)
        return original(endpoint, arquivos, *a, **k)

    monkeypatch.setattr(executor.stirling, "chamar", chamar)
    monkeypatch.setattr(capacidade, "nucleo_mb", lambda *a, **k: maximo / capacidade.MB)
    novo = _aplicar(contas["ana"], executor, op, pdf, **parametros)
    assert enviados and max(enviados) <= maximo, max(enviados)
    antes, depois = (ferramentas_pdf.info_paginas(x)["tamanhos"] for x in (pdf, novo))
    assert len(antes) == len(depois) and all(a == pytest.approx(d, abs=1.5) for a, d in zip(antes, depois)), (antes, depois)
    if op == "efeito_digitalizacao":
        for n, (a, d) in enumerate(zip(_vista(executor, pdf), _vista(executor, novo)), 1):
            assert a == pytest.approx(d, abs=35), (n, a, d)
