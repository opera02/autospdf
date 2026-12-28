"""PDF → PowerPoint, Excel, CSV, HTML, XML, EPUB e CBZ (PDF-25): o que a plataforma faz depois da conversão do núcleo.

A planilha não vem pronta do núcleo: ele lê "1.234" como 1,234 e transforma em número códigos e CPF sem pontuação (medido
em 2026-12-20). O CSV dele preserva o texto de cada célula, e é dele que a plataforma monta o XLSX e o CSV brasileiros.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import unicodedata
import zipfile
from html import escape, unescape
from xml.sax.saxutils import escape as escape_xml

from . import imagens
from .ferramentas_pdf import ErroPdf, info_paginas, texto_por_pagina
from .pdf_util import chave_natural

_OOXML = "application/vnd.openxmlformats-officedocument."
TIPOS = {  # operação → (tipo MIME, extensão)
    "pdf_para_powerpoint": (_OOXML + "presentationml.presentation", "pptx"), "pdf_para_excel": (_OOXML + "spreadsheetml.sheet", "xlsx"),
    "pdf_para_csv": ("text/csv; charset=utf-8", "csv"), "pdf_para_html": ("text/html; charset=utf-8", "html"), "pdf_para_xml": ("application/xml", "xml"),
    "pdf_para_epub": ("application/epub+zip", "epub"), "pdf_para_cbz": ("application/vnd.comicbook+zip", "cbz"),
}
SO_LE_A_PAGINA = {"pdf_para_texto", "pdf_para_markdown", "pdf_para_excel", "pdf_para_csv"}   # o que está preenchido no formulário não faz parte dela
DESENHA_A_PAGINA = {"pdf_para_word", "pdf_para_powerpoint", "pdf_para_html", "pdf_para_xml", "pdf_para_epub", "pdf_para_imagens", "pdf_para_cbz"}   # com o
#                    campo que traz o próprio desenho
MAX_TABELAS = 500
_INESPERADO = ErroPdf("resposta_invalida", "O núcleo devolveu um formato de resultado inesperado.")


def concluir(op_id: str, pdf: bytes, resposta: bytes, nome: str, juntar: bool = False) -> tuple[bytes, tuple[str, str], dict]:
    """Resposta do núcleo → (arquivo, (tipo, extensão), conferência). `nome` é o do documento, sem extensão."""
    tipo = TIPOS[op_id]
    if op_id in ("pdf_para_excel", "pdf_para_csv"):
        tabelas = ler_tabelas(resposta)
        conferencia = {"estado": "conferida", "leitor": "pypdf", "tabelas": len(tabelas), "celulas": sum(bool(c) for t in tabelas for ln in t for c in ln)}
        if not _celulas_no_pdf(pdf, tabelas):
            conferencia["estado"] = "divergente"
        if op_id == "pdf_para_excel":
            return planilha(tabelas), tipo, conferencia
        if len(tabelas) == 1:
            return csv_brasileiro(tabelas[0]), tipo, conferencia
        if juntar:
            linhas = []
            for i, t in enumerate(tabelas, 1):
                linhas += [*([[]] if i > 1 else []), [f"Tabela {i} de {len(tabelas)}"], *t]
            return csv_brasileiro(linhas), tipo, conferencia
        return _zipar([(f"tabela-{i:02d}.csv", csv_brasileiro(t)) for i, t in enumerate(tabelas, 1)]), ("application/zip", "zip"), conferencia
    try:
        if op_id == "pdf_para_html":
            with zipfile.ZipFile(io.BytesIO(resposta)) as z:
                if z.namelist() != ["index.html"]:
                    raise _INESPERADO
                html = z.read("index.html").decode("utf-8")
            html = re.sub(r"<title>.*?</title>", lambda _: f"<title>{escape(nome)}</title>", html, count=1, flags=re.S).replace("<html>", '<html lang="pt-BR">', 1)
            return html.encode("utf-8"), tipo, conferir_texto(pdf, _so_texto(html))
        if op_id == "pdf_para_xml":
            xml = resposta.decode("utf-8")
            if not xml.lstrip("\ufeff").startswith("<?xml"):
                raise _INESPERADO
            return resposta, tipo, conferir_texto(pdf, _so_texto(xml))
        with zipfile.ZipFile(io.BytesIO(resposta)) as z:
            if op_id == "pdf_para_powerpoint":
                slides = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
                if not slides:
                    raise _INESPERADO
                return resposta, tipo, conferir_texto(pdf, " ".join(_so_texto(z.read(n).decode("utf-8")) for n in slides))
            if op_id == "pdf_para_epub":
                partes = _epub_em_portugues([(n, z.read(n)) for n in z.namelist()], nome)
                texto = " ".join(_so_texto(d.decode("utf-8")) for n, d in partes if n.startswith("OEBPS/text/"))
                return _zipar(partes), tipo, conferir_texto(pdf, texto)
            paginas = info_paginas(pdf)["paginas"]
            if len(z.namelist()) != paginas:
                raise ErroPdf("conferencia_divergente", "A conferência encontrou imagens a mais ou a menos. O resultado foi descartado.")
            for n in z.namelist():
                imagens.ler(z.read(n), max_bytes=1 << 30, max_lado=100_000)
            return resposta, tipo, {"estado": "conferida", "leitor": "autospdf", "paginas": paginas}
    except (zipfile.BadZipFile, UnicodeDecodeError, KeyError, imagens.ImagemInvalida):
        raise _INESPERADO from None


def _zipar(partes: list[tuple[str, bytes]]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for nome, dados in partes:  # o EPUB exige "mimetype" primeiro e sem compressão
            z.writestr(nome, dados, zipfile.ZIP_STORED if nome == "mimetype" else None)
    return b.getvalue()


# ---------------------------------------------------------------------------- tabelas
def ler_tabelas(resposta: bytes) -> list[list[list[str]]]:
    """CSV do núcleo, ou ZIP com um por tabela. Resposta vazia quer dizer que nenhuma foi encontrada."""
    if not resposta:
        raise ErroPdf("sem_tabelas", "Nenhuma tabela foi encontrada. Se o PDF é digitalizado, faça o OCR antes; se a tabela não tem linhas "
                                     "desenhadas, escolha “Incluir as duvidosas” no reconhecimento.")
    try:
        if resposta.startswith(b"PK\x03\x04"):
            with zipfile.ZipFile(io.BytesIO(resposta)) as z:
                arquivos = [z.read(n) for n in sorted(z.namelist(), key=chave_natural)]
        else:
            arquivos = [resposta]
        if len(arquivos) > MAX_TABELAS:
            raise ErroPdf("tabelas_demais", f"O PDF tem {len(arquivos)} tabelas; o máximo é {MAX_TABELAS}. Escolha menos páginas.")
        csv.field_size_limit(10_000_000)
        return [[[_sem_protecao(c) for c in ln] for ln in csv.reader(io.StringIO(a.decode("utf-8-sig"), newline=""))] for a in arquivos]
    except (zipfile.BadZipFile, UnicodeDecodeError, csv.Error):
        raise _INESPERADO from None


def _sem_protecao(celula: str) -> str:
    """O núcleo põe um apóstrofo antes do que parece fórmula. Aqui a proteção é refeita conforme o formato de saída."""
    return celula[1:] if re.match(r"'[=+\-@]", celula) else celula


_VALOR = re.compile(r"([-−])?\s?(R\$)?\s?([-−])?(0|[1-9][0-9]{0,2}(?:\.[0-9]{3})+|[1-9][0-9]*)(?:,([0-9]+))?(%)?")


def numero(texto: str) -> tuple[str, str] | None:
    """(valor, formato) quando a célula é um número brasileiro sem dúvida; senão None, e ela fica como texto. Códigos com zero
    à esquerda, sequências longas (CPF, processo) e números no padrão americano ficam como texto."""
    t = texto.strip()
    if re.fullmatch(r"[0-9]{2}/[0-9]{2}/[0-9]{4}", t):
        try:
            dia = dt.date(int(t[6:]), int(t[3:5]), int(t[:2]))
        except ValueError:
            return None
        return (str((dia - dt.date(1899, 12, 30)).days), "data") if dia >= dt.date(1900, 3, 1) else None
    entre_parenteses = re.fullmatch(r"\((.+)\)", t)
    m = _VALOR.fullmatch(entre_parenteses.group(1) if entre_parenteses else t)
    if not m or (m.group(1) and m.group(3)) or (entre_parenteses and (m.group(1) or m.group(3))):
        return None
    inteiro, decimais, real, porcento = m.group(4).replace(".", ""), m.group(5) or "", m.group(2), m.group(6)
    if len(inteiro) + len(decimais) > 15 or (real and porcento) or (not decimais and "." not in m.group(4) and not real and len(inteiro) > 9):
        return None
    sinal = "-" if m.group(1) or m.group(3) or entre_parenteses else ""
    if porcento:
        if len(decimais) > 2:
            return None
        digitos = (inteiro + decimais).rjust(len(decimais) + 3, "0")
        corte = len(digitos) - len(decimais) - 2
        return f"{sinal}{digitos[:corte]}.{digitos[corte:]}", "porcento"
    valor = f"{sinal}{inteiro}" + (f".{decimais}" if decimais else "")
    if len(decimais) > 2 or (len(decimais) == 1 and "." not in m.group(4) and not real):
        return valor, "geral"
    return valor, "reais" if real else "centavos" if decimais else "milhar" if "." in m.group(4) else "geral"


_INICIO_FORMULA = ("=", "+", "-", "@", "\t", "\r")
_FORMULA_NO_MEIO = re.compile(r'(?<![\s",;|])([\s",;|]++)([=+\-@])')


def _sem_formula(celula: str) -> str:
    """Apóstrofo antes do que a planilha leria como fórmula, também depois de vírgula, tabulação ou outro separador que ela use
    no lugar do ponto e vírgula. Número fica como está; no meio da célula, sinal de mais ou de menos só conta se o que vem
    depois puder chamar função ou programa (o travessão e o item de lista continuam iguais)."""
    if numero(celula) is not None:
        return celula
    perigo = max(celula.rfind(c) for c in "(|!")

    def protegido(m: re.Match) -> str:
        separa = m.start() == 0 or any(c in ",;|\t\r\n" for c in m.group(1))
        return m.group(1) + "'" + m.group(2) if separa and (m.group(2) in "=@" or perigo > m.start(2)) else m.group()

    return ("'" if celula.startswith(_INICIO_FORMULA) else "") + _FORMULA_NO_MEIO.sub(protegido, celula)


def csv_brasileiro(tabela: list[list[str]]) -> bytes:
    """Separado por ponto e vírgula e com BOM, como o Excel em português espera."""
    saida = io.StringIO()
    csv.writer(saida, delimiter=";", lineterminator="\r\n").writerows(
        [[_sem_formula(c) for c in ln] for ln in tabela])
    return saida.getvalue().encode("utf-8-sig")


_FORMATOS = {"geral": 0, "milhar": 1, "centavos": 2, "reais": 3, "porcento": 4, "data": 5}
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_CABECA = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
_ESTILOS = (f'{_CABECA}<styleSheet xmlns="{_NS}"><numFmts count="2"><numFmt numFmtId="164" formatCode="&quot;R$&quot;\\ #,##0.00;\\-&quot;R$&quot;\\ #,##0.00"/>'
            '<numFmt numFmtId="165" formatCode="dd/mm/yyyy"/></numFmts>'
            '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="6">'
            + "".join(f'<xf numFmtId="{n}" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' for n in (0, 3, 4, 164, 10, 165)) + "</cellXfs></styleSheet>")


def _coluna(j: int) -> str:
    letras = ""
    while j >= 0:
        letras, j = chr(65 + j % 26) + letras, j // 26 - 1
    return letras


def planilha(tabelas: list[list[list[str]]]) -> bytes:
    """XLSX com uma aba por tabela. Texto entra como texto, nunca como fórmula."""
    def celula(ref: str, texto: str) -> str:
        valor = numero(texto)
        if valor:
            return f'<c r="{ref}" s="{_FORMATOS[valor[1]]}"><v>{valor[0]}</v></c>'
        limpo = "".join(c for c in texto if c in "\t\n" or (c >= " " and not "\ud800" <= c <= "\udfff" and c not in "\ufffe\uffff"))[:32_767]
        return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape_xml(limpo)}</t></is></c>'

    partes, n = [], len(tabelas)
    for i, t in enumerate(tabelas, 1):
        larguras = [min(60, max([len(ln[j]) for ln in t if j < len(ln)] + [6]) + 2) for j in range(max(map(len, t), default=0))]
        linhas = "".join(f'<row r="{k}">' + "".join(celula(f"{_coluna(j)}{k}", c) for j, c in enumerate(ln) if c) + "</row>" for k, ln in enumerate(t, 1))
        colunas = "".join(f'<col min="{j}" max="{j}" width="{w}" customWidth="1"/>' for j, w in enumerate(larguras, 1))
        partes.append((f"xl/worksheets/sheet{i}.xml", f'{_CABECA}<worksheet xmlns="{_NS}">' + (f"<cols>{colunas}</cols>" if colunas else "") + f"<sheetData>{linhas}</sheetData></worksheet>"))
    tipo = _OOXML + "spreadsheetml."
    pacote = "http://schemas.openxmlformats.org/package/2006/"
    geral = [
        ("[Content_Types].xml", f'{_CABECA}<Types xmlns="{pacote}content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
         f'<Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="{tipo}sheet.main+xml"/>'
         f'<Override PartName="/xl/styles.xml" ContentType="{tipo}styles+xml"/>'
         + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="{tipo}worksheet+xml"/>' for i in range(1, n + 1)) + "</Types>"),
        ("_rels/.rels", f'{_CABECA}<Relationships xmlns="{pacote}relationships"><Relationship Id="rId1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'),
        ("xl/workbook.xml", f'{_CABECA}<workbook xmlns="{_NS}" xmlns:r="{_REL}"><sheets>'
         + "".join(f'<sheet name="Tabela {i}" sheetId="{i}" r:id="rId{i}"/>' for i in range(1, n + 1)) + "</sheets></workbook>"),
        ("xl/_rels/workbook.xml.rels", f'{_CABECA}<Relationships xmlns="{pacote}relationships">'
         + "".join(f'<Relationship Id="rId{i}" Type="{_REL}/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, n + 1))
         + f'<Relationship Id="rId{n + 1}" Type="{_REL}/styles" Target="styles.xml"/></Relationships>'),
        ("xl/styles.xml", _ESTILOS)]
    return _zipar([(nome, xml.encode("utf-8")) for nome, xml in (*geral, *partes)])


# ---------------------------------------------------------------------------- EPUB
def _epub_em_portugues(partes: list[tuple[str, bytes]], nome: str) -> list[tuple[str, bytes]]:
    """O núcleo não recebe o nome do documento: o título, o idioma e os rótulos do sumário entram aqui."""
    titulo = escape(nome)
    saida = []
    for n, d in partes:
        if n.endswith((".opf", ".ncx", ".xhtml")):
            t = d.decode("utf-8")
            t = re.sub(r"(<dc:title>|<docTitle><text>|<title>)[^<]*", lambda m: m.group(1) + titulo, t)
            t = re.sub(r"<dc:language>[^<]*", "<dc:language>pt-BR", t)
            if n.endswith(("nav.xhtml", ".ncx")):
                t = re.sub(r">(Contents|Guide|Start|Cover)<", lambda m: ">" + {"Contents": "Sumário", "Guide": "Guia", "Start": "Início", "Cover": "Capa"}[m.group(1)] + "<", t)
                t = re.sub(r">Part (\d+)<", r">Parte \1<", t)
            d = t.encode("utf-8")
        saida.append((n, d))
    return saida


# ---------------------------------------------------------------------------- conferência
def _so_texto(marcado: str) -> str:
    marcado = re.sub(r"<style\b[^>]*>[^<]*</style>|<office:binary-data>[^<]*</office:binary-data>|<head>.*?</head>", " ", marcado, flags=re.S)
    return unescape(re.sub(r"<[^<>]*>", " ", marcado))


def _palavras(texto: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", texto).casefold())


MAX_BUSCA = 50_000_000_000   # caracteres percorridos ao procurar palavras emendadas; perto de 1 minuto


def _encontradas(palavras: set[str], lista: list[str]) -> int:
    """Quantas das palavras aparecem na lista, soltas ou emendadas em outras."""
    soltas, juntas = set(lista), "".join(lista)
    procurar = palavras - soltas
    if len(procurar) * len(juntas) > MAX_BUSCA:
        raise ErroPdf("texto_extenso", "O texto deste PDF é extenso demais para conferir o resultado. Divida o arquivo e exporte as partes.")
    return len(palavras) - len(procurar) + sum(p in juntas for p in procurar)


def conferir_texto(pdf: bytes, saida: str) -> dict:
    """Quantas palavras que outro leitor encontra no PDF estão no arquivo. Espaços não contam: cada leitor separa de um jeito."""
    esperadas = set(_palavras(" ".join(texto_por_pagina(pdf))))
    if not esperadas:
        return {"estado": "nao_aplicavel"}
    achadas = _encontradas(esperadas, _palavras(saida))
    return {"estado": "conferida" if achadas >= 0.98 * len(esperadas) else "divergente", "leitor": "pypdf", "palavras": len(esperadas), "encontradas": achadas}


def _celulas_no_pdf(pdf: bytes, tabelas: list[list[list[str]]]) -> bool:
    celulas = {p for t in tabelas for ln in t for c in ln for p in _palavras(c)}
    return _encontradas(celulas, _palavras(" ".join(texto_por_pagina(pdf)))) >= 0.98 * len(celulas)
