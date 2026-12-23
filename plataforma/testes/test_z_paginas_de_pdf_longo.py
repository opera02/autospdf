"""Mostrar uma página de um PDF de milhares de folhas não pode custar a leitura do arquivo todo (ADR 82)."""

from __future__ import annotations

import io
import os

import pytest
from pypdf import PdfReader

from autospdf import armazenamento, ferramentas_pdf, ocr_blocos
from test_z_envio_em_partes import _concluir, _mandar_tudo, ana, app_partes, cfg, chefe, e  # noqa: F401  (fixtures)

PAGINAS = 160


def _longo(paginas: int = PAGINAS, kb: int = 60, *, ramo: int = 0, pai_errado: int | None = None) -> bytes:
    """Uma imagem que não comprime por página, e a página logo depois dela. Árvore plana, ou em ramos de `ramo` páginas, de que
    elas herdam recursos, tamanho e giro. A página n tem 300 + n pontos de largura; em ramos, a largura é a do ramo."""
    f, pos = io.BytesIO(), {}

    def obj(i: int, corpo: bytes) -> None:
        pos[i] = f.tell()
        f.write(b"%d 0 obj\n" % i + corpo + b"\nendobj\n")

    f.write(b"%PDF-1.7\n")
    pagina = [10 + 3 * i for i in range(paginas)]
    no = [10 + 3 * paginas + r for r in range(-(-paginas // ramo))] if ramo else []
    for i, n in enumerate(pagina):
        dados = os.urandom(kb * 1024)
        obj(n + 1, b"<</Type/XObject/Subtype/Image/Width 1/Height 1/BitsPerComponent 8/ColorSpace/DeviceGray/Length %d>>stream\n%s\nendstream"
            % (len(dados), dados))
        texto = b"%% pagina %d" % (i + 1)
        obj(n + 2, b"<</Length %d>>stream\n%s\nendstream" % (len(texto), texto))
        proprio = b"" if ramo else b"/MediaBox[0 0 %d 800]/Resources<</XObject<</I %d 0 R>>>>" % (301 + i, n + 1)
        pai = 2 if not ramo else no[0] if pai_errado == i + 1 else no[i // ramo]
        obj(n, b"<</Type/Page/Parent %d 0 R%s/Contents %d 0 R>>" % (pai, proprio, n + 2))
    lista = lambda ns: b" ".join(b"%d 0 R" % n for n in ns)   # noqa: E731
    for r, n in enumerate(no):
        filhas = pagina[r * ramo:(r + 1) * ramo]
        obj(n, b"<</Type/Pages/Parent 2 0 R/Count %d/Kids[%s]/MediaBox[0 0 %d 800]/Rotate 90/Resources<</XObject<</R%d %d 0 R>>>>>>"
            % (len(filhas), lista(filhas), 400 + r, r, filhas[0] + 1))
    obj(2, b"<</Type/Pages/Count %d/Kids[%s]>>" % (paginas, lista(no or pagina)))
    obj(1, b"<</Type/Catalog/Pages 2 0 R>>")
    inicio, total = f.tell(), max(pos) + 1
    f.write(b"xref\n0 %d\n0000000000 65535 f \n" % total)
    for i in range(1, total):
        f.write(b"%010d 00000 n \n" % pos[i] if i in pos else b"0000000000 00000 f \n")
    f.write(b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (total, inicio))
    return f.getvalue()


def _contar(monkeypatch) -> list[int]:
    """Os bytes decifrados a cada leitura no acesso direto."""
    lidos, original = [], armazenamento.Conteudo._trecho

    def contado(self, i):
        claro = original(self, i)
        lidos.append(len(claro))
        return claro

    monkeypatch.setattr(armazenamento.Conteudo, "_trecho", contado)
    return lidos


def _paginas(pdf: bytes) -> list[tuple]:
    return [(float(p.mediabox.width), p.get("/Rotate", 0), p.get_contents().get_data().strip(), sorted(p["/Resources"]["/XObject"]))
            for p in PdfReader(io.BytesIO(pdf)).pages]


@pytest.mark.parametrize("ramo", [0, 25])
def test_recorte_le_so_as_paginas_pedidas_e_devolve_as_mesmas(e, monkeypatch, ramo):   # noqa: F811
    pdf = _longo(ramo=ramo)
    with e.arm.reter(pdf) as c:
        info = ferramentas_pdf.info_paginas(c.direto())
        lidos = _contar(monkeypatch)
        recorte = ocr_blocos.recortar_paginas(c.direto(), range(81, 89), info["onde"])
        assert sum(lidos) < len(pdf) / 5, f"{sum(lidos)} de {len(pdf)} bytes"
    assert _paginas(recorte) == _paginas(ocr_blocos.recortar_paginas(io.BytesIO(pdf), range(81, 89))) == _paginas(pdf)[80:88]
    assert [p[2] for p in _paginas(recorte)] == [b"%% pagina %d" % n for n in range(81, 89)]


def test_lista_de_paginas_nao_le_o_arquivo_duas_vezes(e, monkeypatch):   # noqa: F811
    pdf = _longo(kb=200, paginas=60)
    with e.arm.reter(pdf) as c:
        f, lidos = c.direto(), _contar(monkeypatch)
        info = ferramentas_pdf.info_paginas(f)
    assert info["paginas"] == 60 and info["tamanhos"][:2] == [[301.0, 800.0], [302.0, 800.0]]
    assert sum(lidos) < len(pdf) / 2, f"{sum(lidos)} de {len(pdf)} bytes"   # só o pedaço em que cada página está


def test_arvore_que_nao_confere_volta_ao_caminho_seguro():
    """Uma página cujo /Parent aponta para outro ramo herdaria o que não é dela: sem índice, vale a leitura completa."""
    pdf = _longo(ramo=25, pai_errado=100)
    info = ferramentas_pdf.info_paginas(pdf)
    assert info["paginas"] == PAGINAS and info["onde"] is None
    assert _paginas(ocr_blocos.recortar_paginas(io.BytesIO(pdf), range(97, 105), info["onde"])) == _paginas(pdf)[96:104]


def test_indice_de_objetos_errado_volta_a_leitura_tolerante():
    certo = _longo(paginas=30, kb=2)
    onde = PdfReader(io.BytesIO(certo)).pages[11].indirect_reference.idnum
    i = certo.index(b"0000000000 65535 f \n") + 20 * onde
    pdf = certo[:i] + b"0000000007" + certo[i + 10:]   # a posição da página 12 aponta para o meio do cabeçalho
    info = ferramentas_pdf.info_paginas(pdf)
    assert info["paginas"] == 30
    assert _paginas(ocr_blocos.recortar_paginas(io.BytesIO(pdf), range(10, 15), info["onde"])) == _paginas(pdf)[9:14]


def test_a_tela_de_paginas_usa_o_indice_e_nao_o_mostra(ana, e, monkeypatch):   # noqa: F811
    pdf = _longo()
    v = _concluir(ana, _mandar_tudo(ana, pdf))["resultado"]["versao_atual"]
    corpo = ana.get(f"/api/v1/versoes/{v['id']}/paginas").json()
    assert set(corpo) == {"versao_id", "paginas", "tamanhos"}
    recebidos = []
    monkeypatch.setattr(e.stirling, "miniatura", lambda arquivo: recebidos.append(arquivo) or b"png")
    lidos = _contar(monkeypatch)
    assert ana.get(f"/api/v1/versoes/{v['id']}/miniatura").status_code == 200
    assert _paginas(recebidos[0]) == _paginas(pdf)[:1] and sum(lidos) < len(pdf) / 5
