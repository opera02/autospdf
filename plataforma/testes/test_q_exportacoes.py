"""PDF → PowerPoint, Excel, CSV, HTML, XML, EPUB e CBZ (PDF-25). O resultado é aberto por outro leitor, e os números das
tabelas são lidos no padrão brasileiro: o conversor de planilhas do núcleo transforma "1.234" em 1,234."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from xml.etree import ElementTree as ET

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link

from autospdf import entradas, exportacao
from autospdf.sinteticos import Pagina, montar_pdf

XLSX = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _tabela(p: Pagina, y: int, linhas, largura: int = 130) -> Pagina:
    for i, linha in enumerate(linhas):
        for j, c in enumerate(linha):
            if c:
                p.texto(72 + largura * j, y - 20 * i, c, 12)
    return p


LINHAS = [("Parcela", "Valor", "Pago em"), ("001", "1.234", "01/02/2027"), ("002", "2.500", "15/03/2027"), ("003", "10.000", "31/12/2027"), ("004", "R$ 1.234,56", "a pagar")]


def _exportar(usuario, executor, op, dados, nome="Autos do réu.pdf", **params):
    vid = usuario.enviar(nome, dados).json()["versao_atual"]["id"]
    r, t = usuario.operar(op, [vid], executor, **params)
    assert r.status_code == 202, r.text
    return t


def _baixar(usuario, t, tipo: str) -> bytes:
    assert t["estado"] == "concluido", t["erro"]
    r = usuario.get(f"/api/v1/trabalhos/{t['id']}/arquivo")
    assert r.status_code == 200 and r.headers["content-type"] == tipo and r.headers["content-disposition"].startswith("attachment") and "sandbox" in r.headers["content-security-policy"]
    return r.content


def _planilhas(dados: bytes) -> dict[str, list[list]]:
    """Leitor próprio do teste: número vira float, texto fica texto."""
    with zipfile.ZipFile(io.BytesIO(dados)) as z:
        nomes = [s.get("name") for s in ET.fromstring(z.read("xl/workbook.xml")).iter(f"{XLSX}sheet")]
        saida = {}
        for i, nome in enumerate(nomes, 1):
            saida[nome] = [[float(c.findtext(f"{XLSX}v")) if c.get("t") != "inlineStr" else "".join(c.itertext()) for c in ln.iter(f"{XLSX}c")]
                           for ln in ET.fromstring(z.read(f"xl/worksheets/sheet{i}.xml")).iter(f"{XLSX}row")]
    return saida


# ---------------------------------------------------------------------------- tabelas
@pytest.mark.parametrize("texto, esperado", [
    ("1.234", ("1234", "milhar")), ("10.000", ("10000", "milhar")), ("1.234.567,89", ("1234567.89", "centavos")), ("0,50", ("0.50", "centavos")), ("-700,00", ("-700.00", "centavos")),
    ("−700,00", ("-700.00", "centavos")), ("(1.234,56)", ("-1234.56", "centavos")), ("R$ 1.234,56", ("1234.56", "reais")), ("- R$ 10,00", ("-10.00", "reais")), ("R$-5", ("-5", "reais")),
    ("12,5%", ("0.125", "porcento")), ("1,2345", ("1.2345", "geral")), ("42", ("42", "geral")), ("0", ("0", "geral")), ("31/12/2027", ("46752", "data")), ("01/03/1900", ("61", "data")),
    *((t, None) for t in ("001", "0123,4", "12345678901", "123.456.789-01", "1,234.56", "12.5", "1.23", "01.234", "31/02/2027", "01/02/27", "12/2027", "1e5", "", "-", "R$", "%", "1.234,",
                          "=1+1", "12.345,678%", "1234567890123456,78", "٣", "NaN", "Infinity", "1 234", "5-")),
])
def test_numero_so_quando_a_leitura_brasileira_e_certa(texto, esperado):
    assert exportacao.numero(texto) == esperado


def test_tabela_vira_planilha_com_numeros_certos(contas, executor):
    ana = contas["ana"]
    t = _exportar(ana, executor, "pdf_para_excel", montar_pdf([_tabela(Pagina(), 700, LINHAS)]))
    dados = _baixar(ana, t, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    assert t["resultado"]["arquivo"]["nome"] == "Autos do réu.xlsx"
    assert _planilhas(dados) == {"Tabela 1": [["Parcela", "Valor", "Pago em"], ["001", 1234.0, 46419.0], ["002", 2500.0, 46461.0], ["003", 10000.0, 46752.0], ["004", 1234.56, "a pagar"]]}
    assert t["resultado"]["conferencia"] == {"estado": "conferida", "leitor": "pypdf", "tabelas": 1, "celulas": 15}


def test_planilha_gerada_abre_em_outro_programa(contas, executor, estado):
    """O conversor de documentos do núcleo abre a planilha e mostra os valores formatados."""
    ana = contas["ana"]
    dados = _baixar(ana, _exportar(ana, executor, "pdf_para_excel", montar_pdf([_tabela(Pagina(), 700, LINHAS)])), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    r = estado.stirling.chamar("/api/v1/convert/file/pdf", [], anexos=[("fileInput", "entrada.xlsx", dados, "application/octet-stream")])
    texto = " ".join(" ".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(r.conteudo)).pages).split())
    assert all(v in texto for v in ("001", "31/12/2027", "a pagar")) and re.search(r"10[.,]000", texto) and re.search(r"R\$ ?1[.,]234[.,]56", texto), texto


def test_varias_tabelas_e_intervalo_de_paginas(contas, executor):
    ana = contas["ana"]
    outra = [("Nome", "Idade"), ("Ana", "41"), ("Bruno", "39"), ("Carla", "28")]
    pdf = montar_pdf([_tabela(Pagina(), 700, LINHAS), _tabela(Pagina(), 700, outra)])
    t = _exportar(ana, executor, "pdf_para_excel", pdf)
    p = _planilhas(_baixar(ana, t, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
    assert list(p) == ["Tabela 1", "Tabela 2"] and p["Tabela 2"][1] == ["Ana", 41.0] and t["resultado"]["conferencia"]["tabelas"] == 2
    with zipfile.ZipFile(io.BytesIO(_baixar(ana, _exportar(ana, executor, "pdf_para_csv", pdf), "application/zip"))) as z:
        assert z.namelist() == ["tabela-01.csv", "tabela-02.csv"] and z.read("tabela-02.csv").startswith(b"\xef\xbb\xbfNome;Idade\r\nAna;41\r\n")
    so_segunda = _baixar(ana, _exportar(ana, executor, "pdf_para_csv", pdf, paginas="2"), "text/csv; charset=utf-8")
    assert so_segunda.startswith(b"\xef\xbb\xbfNome;Idade")


def test_texto_que_parece_formula_continua_texto(contas, executor):
    ana = contas["ana"]
    perigosa = [("Item", "Valor", "Obs"), *((a, "1,50", b) for a, b in (("A", "=1+1"), ("B", "@SUM(A1)"), ("C", "-700,00"), ("D", "+cmd"), ("E", "tem; e \"aspas\"")))]
    pdf = montar_pdf([_tabela(Pagina(), 700, perigosa)])
    linhas = list(csv.reader(io.StringIO(_baixar(ana, _exportar(ana, executor, "pdf_para_csv", pdf), "text/csv; charset=utf-8").decode("utf-8-sig")), delimiter=";"))
    assert [ln[2] for ln in linhas[1:]] == ["'=1+1", "'@SUM(A1)", "-700,00", "'+cmd", "tem; e \"aspas\""]
    dados = _baixar(ana, _exportar(ana, executor, "pdf_para_excel", pdf), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    assert [ln[2] for ln in _planilhas(dados)["Tabela 1"][1:]] == ["=1+1", "@SUM(A1)", -700.0, "+cmd", "tem; e \"aspas\""]
    assert b"<f>" not in zipfile.ZipFile(io.BytesIO(dados)).read("xl/worksheets/sheet1.xml")


@pytest.mark.parametrize("op", ["pdf_para_excel", "pdf_para_csv"])
def test_pdf_sem_tabela_explica_o_que_fazer(contas, executor, op):
    t = _exportar(contas["ana"], executor, op, montar_pdf([Pagina().texto(72, 700, "Só um parágrafo.", 12)]))
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "sem_tabelas" and "OCR" in t["erro"]["mensagem"]


# ---------------------------------------------------------------------------- documentos
def _documento() -> bytes:
    """Duas páginas com acentos, texto que parece HTML e links perigosos."""
    w = PdfWriter(clone_from=io.BytesIO(montar_pdf([Pagina().texto(72, 700, "Ação de cobrança <script>alert(1)</script>", 12), Pagina().texto(72, 700, "Segunda página: “réu”", 12)], "")))
    for i, url in enumerate(("javascript:alert(1)", "file:///c:/x", "https://exemplo.com.br/a")):
        w.add_annotation(0, Link(rect=(72, 690 - 30 * i, 300, 712 - 30 * i), url=url))
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _conferida(t) -> None:
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["leitor"] == "pypdf" and c["palavras"] == c["encontradas"] > 5


def test_html_sai_em_um_arquivo_sem_script_com_o_nome_do_documento(contas, executor):
    ana = contas["ana"]
    t = _exportar(ana, executor, "pdf_para_html", _documento(), "Autos & réu.pdf")
    html = _baixar(ana, t, "text/html; charset=utf-8").decode("utf-8")
    assert t["resultado"]["arquivo"]["nome"] == "Autos & réu.html" and "<title>Autos &amp; réu</title>" in html and '<html lang="pt-BR">' in html
    assert "Ação de cobrança &lt;script&gt;" in html and "Segunda página" in html
    assert not re.search(r"<script|javascript:|file:|\son\w+=", html, re.I)
    _conferida(t)


def test_xml_e_bem_formado(contas, executor):
    ana = contas["ana"]
    t = _exportar(ana, executor, "pdf_para_xml", _documento())
    raiz = ET.fromstring(_baixar(ana, t, "application/xml"))
    assert raiz.tag.endswith("}document") and "Segunda página: “réu”" in "".join(raiz.itertext())
    _conferida(t)


def test_powerpoint_tem_um_slide_por_pagina(contas, executor):
    ana = contas["ana"]
    t = _exportar(ana, executor, "pdf_para_powerpoint", _documento())
    with zipfile.ZipFile(io.BytesIO(_baixar(ana, t, "application/vnd.openxmlformats-officedocument.presentationml.presentation"))) as z:
        assert sorted(n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)) == ["ppt/slides/slide1.xml", "ppt/slides/slide2.xml"]
        assert "Segunda página" in z.read("ppt/slides/slide2.xml").decode("utf-8")
    assert t["resultado"]["arquivo"]["nome"] == "Autos do réu.pptx"
    _conferida(t)


def test_epub_tem_titulo_e_idioma_e_volta_a_abrir(contas, executor, estado):
    ana = contas["ana"]
    t = _exportar(ana, executor, "pdf_para_epub", _documento(), "Autos & réu.pdf")
    dados = _baixar(ana, t, "application/epub+zip")
    with zipfile.ZipFile(io.BytesIO(dados)) as z:
        assert z.infolist()[0].filename == "mimetype" and z.infolist()[0].compress_type == zipfile.ZIP_STORED
        opf = ET.fromstring(z.read("OEBPS/content.opf"))
        dc = "{http://purl.org/dc/elements/1.1/}"
        assert next(opf.iter(f"{dc}title")).text == "Autos & réu" and next(opf.iter(f"{dc}language")).text == "pt-BR"
        nav = z.read("OEBPS/nav.xhtml").decode("utf-8")
        assert "Sumário" in nav and not any(x in nav for x in ("Contents", "Guide", "Document<", ">Start<"))
        for n in z.namelist():
            if n.endswith((".xhtml", ".opf", ".ncx")):
                ET.fromstring(z.read(n))
    pdf = entradas.converter(estado.stirling, entradas.preparar("a.epub", dados))
    assert "Segunda página" in " ".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf)).pages)
    _conferida(t)


def test_epub_sem_cabecalho_repetido_avisa_antes_e_depois(contas, executor):
    """O núcleo retira do livro o cabeçalho e o rodapé que se repetem. Quem converte precisa saber antes, e o resultado aponta a falta."""
    ana = contas["ana"]
    op = next(o for o in ana.get("/api/v1/operacoes").json()["operacoes"] if o["id"] == "pdf_para_epub")
    assert "cabeçalhos e rodapés" in op["observacao"]
    paginas = []
    for i in range(1, 5):
        p = Pagina().texto(72, 760, f"Processo zeta folha {i}", 12)
        for k in range(10):
            p.texto(72, 640 - 20 * k, f"Linha {k} do corpo alfa{i}x{k} com texto suficiente.", 12)
        paginas.append(p)
    t = _exportar(ana, executor, "pdf_para_epub", montar_pdf(paginas))
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "divergente" and c["palavras"] - c["encontradas"] == 3  # processo, zeta, folha
    with zipfile.ZipFile(io.BytesIO(_baixar(ana, t, "application/epub+zip"))) as z:
        texto = " ".join(z.read(n).decode("utf-8") for n in z.namelist() if n.startswith("OEBPS/text/"))
    assert all(f"alfa{i}x{k}" in texto for i in range(1, 5) for k in range(10))  # o corpo fica inteiro


def test_cbz_tem_uma_imagem_por_pagina_na_resolucao_pedida(contas, executor, estado):
    ana = contas["ana"]
    t = _exportar(ana, executor, "pdf_para_cbz", _documento(), dpi=72)
    dados = _baixar(ana, t, "application/vnd.comicbook+zip")
    preparado = entradas.preparar("a.cbz", dados)
    assert preparado.paginas == 2 and t["resultado"]["conferencia"] == {"estado": "conferida", "leitor": "autospdf", "paginas": 2}
    from autospdf import imagens
    img = imagens.ler(preparado.arquivos[0][1])
    assert abs(img.largura - 595) <= 1 and abs(img.altura - 842) <= 1


def test_texto_perdido_na_conversao_e_avisado():
    """O aviso vem de comparar as palavras do PDF com as do arquivo, sem contar espaços."""
    pdf = montar_pdf([Pagina().texto(72, 700, "um dois três quatro cinco seis sete oito nove dez", 12)])
    assert exportacao.conferir_texto(pdf, "umdoistrês quatro cinco seis sete oito nove dez") == {"estado": "conferida", "leitor": "pypdf", "palavras": 10, "encontradas": 10}
    assert exportacao.conferir_texto(pdf, "um dois três quatro cinco") == {"estado": "divergente", "leitor": "pypdf", "palavras": 10, "encontradas": 5}
    assert exportacao.conferir_texto(montar_pdf([Pagina()]), "")["estado"] == "nao_aplicavel"


def test_nome_original_nao_vai_ao_nucleo(contas, executor, estado, monkeypatch):
    vistos, original = [], estado.stirling.chamar
    monkeypatch.setattr(estado.stirling, "chamar", lambda ep, arqs, *a, **k: vistos.append((ep, [n for n, _ in arqs])) or original(ep, arqs, *a, **k))
    for op in ("pdf_para_epub", "pdf_para_html"):
        assert _exportar(contas["ana"], executor, op, _documento(), "Cliente Sigiloso.pdf")["estado"] == "concluido"
    assert [n for _, n in vistos] == [["entrada.pdf"]] * 2


