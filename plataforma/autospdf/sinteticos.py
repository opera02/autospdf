"""Gerador de PDFs sintéticos (sem dados de clientes) para demonstração e testes.

Escreve PDF 1.7 à mão, com fonte Helvetica em WinAnsiEncoding, para controlar exatamente
o que fica no conteúdo: texto extraível, retângulos desenhados depois do texto (tarja falsa),
anotações /Redact não aplicadas e trechos efetivamente removidos.
"""

from __future__ import annotations

import io
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape


def _lit(texto: str) -> bytes:
    b = texto.encode("cp1252")
    return b"(" + b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


@dataclass
class Pagina:
    linhas: list[tuple[float, float, float, str]] = field(default_factory=list)  # (x, y, tamanho, texto)
    retangulos_depois: list[tuple[float, float, float, float, float]] = field(default_factory=list)  # x,y,l,a,cinza
    marcas_redact: list[tuple[float, float, float, float]] = field(default_factory=list)
    imagens: list[tuple[float, float, float, float, tuple[int, int, int]]] = field(default_factory=list)  # x,y,l,a,cor RGB

    def texto(self, x: float, y: float, s: str, tamanho: float = 14) -> "Pagina":
        self.linhas.append((x, y, tamanho, s))
        return self


def montar_pdf(paginas: list[Pagina], titulo: str = "Documento sintético", extras: tuple[bytes, ...] = ()) -> bytes:
    objetos: list[bytes] = []

    def add(corpo: bytes) -> int:
        objetos.append(corpo)
        return len(objetos)

    catalogo = add(b"")  # preenchido depois
    arvore = add(b"")
    fonte = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    info = add(b"<< /Title " + _lit(titulo) + b" /Producer (AutosPDF sinteticos) >>")
    filhos = []
    for p in paginas:
        ops = []
        for x, y, tam, s in p.linhas:
            ops.append(b"BT /F1 %.1f Tf %.1f %.1f Td " % (tam, x, y) + _lit(s) + b" Tj ET")
        for x, y, l, a, cinza in p.retangulos_depois:
            ops.append(b"q %.2f g %.1f %.1f %.1f %.1f re f Q" % (cinza, x, y, l, a))
        xobjs = []
        for i, (x, y, l, a, cor) in enumerate(p.imagens, 1):  # imagem RGB de cor única (8 x 8 px), esticada na caixa
            bruto = zlib.compress(bytes(cor) * 64)
            n = add(b"<< /Type /XObject /Subtype /Image /Width 8 /Height 8 /ColorSpace /DeviceRGB /BitsPerComponent 8 "
                    b"/Filter /FlateDecode /Length %d >>\nstream\n" % len(bruto) + bruto + b"\nendstream")
            xobjs.append(b"/Im%d %d 0 R" % (i, n))
            ops.append(b"q %.1f 0 0 %.1f %.1f %.1f cm /Im%d Do Q" % (l, a, x, y, i))
        conteudo = b"\n".join(ops)
        cont = add(b"<< /Length %d >>\nstream\n" % len(conteudo) + conteudo + b"\nendstream")
        anots = []
        for x, y, l, a in p.marcas_redact:
            quad = b"%.1f %.1f %.1f %.1f %.1f %.1f %.1f %.1f" % (x, y + a, x + l, y + a, x, y, x + l, y)
            anots.append(add(b"<< /Type /Annot /Subtype /Redact /Rect [%.1f %.1f %.1f %.1f] /QuadPoints [" % (x, y, x + l, y + a) + quad + b"] /IC [0 0 0] >>"))
        annots = b" /Annots [" + b" ".join(b"%d 0 R" % n for n in anots) + b"]" if anots else b""
        recursos = b"/XObject << " + b" ".join(xobjs) + b" >> " if xobjs else b""
        filhos.append(add(
            b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 %d 0 R >> %s>> /Contents %d 0 R%s >>"
            % (arvore, fonte, recursos, cont, annots)
        ))
    for corpo in extras:  # objetos avulsos (ex.: dicionário de assinatura para a heurística de assinado)
        add(corpo)
    objetos[catalogo - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % arvore
    objetos[arvore - 1] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % n for n in filhos) + b"] /Count %d >>" % len(filhos)

    saida = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    posicoes = []
    for i, corpo in enumerate(objetos, start=1):
        posicoes.append(len(saida))
        saida += b"%d 0 obj\n" % i + corpo + b"\nendobj\n"
    xref = len(saida)
    saida += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objetos) + 1)
    for pos in posicoes:
        saida += b"%010d 00000 n \n" % pos
    saida += b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objetos) + 1, catalogo, info, xref)
    return bytes(saida)


# ---------------------------------------------------------------- conjuntos prontos

TRECHO_SIGILOSO = "CPF 000.111.222-33"  # número fictício, apenas para teste


def peticao() -> bytes:
    return montar_pdf(
        [
            Pagina().texto(72, 760, "Petição 1", 28).texto(72, 720, "Processo nº 0000000-00.2026.8.26.0000 (fictício)"),
            Pagina().texto(72, 760, "Petição 2", 28).texto(72, 720, "Pedido de juntada dos documentos anexos."),
        ],
        titulo="Petição sintética",
    )


def anexo() -> bytes:
    return montar_pdf([Pagina().texto(72, 760, "Anexo 1", 28).texto(72, 720, "Documento de apoio sintético.")], titulo="Anexo sintético")


def anexo_tarja_falsa() -> bytes:
    """Retângulo opaco preto pintado DEPOIS de texto que continua extraível."""
    p = Pagina().texto(72, 760, "Anexo 1", 28).texto(72, 700, TRECHO_SIGILOSO, 16)
    p.retangulos_depois.append((66, 692, 220, 26, 0.0))
    return montar_pdf([p], titulo="Anexo com tarja falsa")


def anexo_marca_pendente() -> bytes:
    """Anotação /Redact marcada e não aplicada sobre o trecho."""
    p = Pagina().texto(72, 760, "Anexo 1", 28).texto(72, 700, TRECHO_SIGILOSO, 16)
    p.marcas_redact.append((66, 692, 220, 26))
    return montar_pdf([p], titulo="Anexo com marcação pendente")


def anexo_tarja_aplicada() -> bytes:
    """Trecho removido do conteúdo; resta só o retângulo preto."""
    p = Pagina().texto(72, 760, "Anexo 1", 28).texto(72, 640, "Trecho sigiloso removido acima.", 12)
    p.retangulos_depois.append((66, 692, 220, 26, 0.0))
    return montar_pdf([p], titulo="Anexo com tarja aplicada")


def pdf_corrompido() -> bytes:
    return b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\nlixo-sem-xref\n"


def corrompido_com_fim() -> bytes:
    """Tem cabeçalho e marcador de fim (passa na triagem de envio), mas não tem estrutura legível."""
    return b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog /Pages 9 0 R >>\nendobj\nlixo lixo lixo\nstartxref\n999999\n%%EOF\n"


def peticao_assinada() -> bytes:
    """Petição com dicionário /Sig e /ByteRange (assinatura fictícia, sem valor criptográfico)."""
    sig = b"<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached /ByteRange [0 0 0 0] /Contents <00> >>"
    return montar_pdf([Pagina().texto(72, 760, "Petição assinada 1", 28)], titulo="Petição assinada sintética", extras=(sig,))


def peticao_com_javascript() -> bytes:
    """Petição com três scripts inofensivos: um na árvore de nomes, um que roda ao abrir e um num link da página 2."""
    import io

    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, NumberObject, TextStringObject

    def js(codigo: str) -> DictionaryObject:
        return DictionaryObject({NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject(codigo)})

    w = PdfWriter(clone_from=io.BytesIO(peticao()))
    nomes = w._add_object(js("app.alert('boas-vindas');"))
    w._root_object[NameObject("/Names")] = DictionaryObject({NameObject("/JavaScript"): DictionaryObject(
        {NameObject("/Names"): ArrayObject([TextStringObject("boasvindas"), nomes])})})
    w._root_object[NameObject("/OpenAction")] = js("this.print({bUI: false});")
    link = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Link"),
                             NameObject("/Rect"): ArrayObject([FloatObject(v) for v in (72, 700, 200, 720)]),
                             NameObject("/Border"): ArrayObject([NumberObject(0)] * 3), NameObject("/A"): js("this.submitForm('x');")})
    w.pages[1][NameObject("/Annots")] = ArrayObject([w._add_object(link)])
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def formulario_com_javascript(ao_abrir: str, no_botao: str) -> bytes:
    """Formulário com total calculado (quantidade × valor), um script do documento e, se pedido, um botão com código."""
    import io

    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, TextStringObject

    def js(codigo: str) -> DictionaryObject:
        return DictionaryObject({NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject(codigo)})

    def campo(tipo: str, nome: str, caixa: tuple, **extra) -> DictionaryObject:
        d = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Widget"), NameObject("/FT"): NameObject(tipo),
                              NameObject("/T"): TextStringObject(nome), NameObject("/F"): NumberObject(4), NameObject("/DA"): TextStringObject("/Helv 12 Tf 0 g"),
                              NameObject("/Rect"): ArrayObject([NumberObject(v) for v in caixa])})
        d.update({NameObject("/" + k): v for k, v in extra.items()})
        return d

    w = PdfWriter(clone_from=io.BytesIO(montar_pdf([Pagina().texto(72, 780, "Planilha de honorarios sintetica", 14)], titulo="Planilha")))
    conta = 'event.value = this.getField("quantidade").value * this.getField("valor").value;'
    campos = [w._add_object(campo("/Tx", n, (72, 700 - 40 * i, 220, 720 - 40 * i), V=TextStringObject(v)))
              for i, (n, v) in enumerate((("quantidade", "3"), ("valor", "150")))]
    total = w._add_object(campo("/Tx", "total", (72, 620, 220, 640), V=TextStringObject("0"), AA=DictionaryObject({NameObject("/C"): js(conta)})))
    campos.append(total)
    if no_botao:
        campos.append(w._add_object(campo("/Btn", "botao", (260, 620, 360, 650), Ff=NumberObject(65536), A=js(no_botao))))
    w.pages[0][NameObject("/Annots")] = ArrayObject(campos)
    w._root_object[NameObject("/AcroForm")] = w._add_object(DictionaryObject({
        NameObject("/Fields"): ArrayObject(campos), NameObject("/CO"): ArrayObject([total]), NameObject("/DA"): TextStringObject("/Helv 12 Tf 0 g")}))
    if ao_abrir:
        w._root_object[NameObject("/Names")] = DictionaryObject({NameObject("/JavaScript"): DictionaryObject(
            {NameObject("/Names"): ArrayObject([TextStringObject("inicio"), js(ao_abrir)])})})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def nao_pdf() -> bytes:
    return b"PK\x03\x04 isto nao e um PDF, e um arquivo compactado falso\n"


# ---- documentos de escritório mínimos (Office Open XML e OpenDocument), montados à mão -------------------------
_CT = ('<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
       '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
       '<Default Extension="xml" ContentType="application/xml"/>{}</Types>')
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_OOXML = "application/vnd.openxmlformats-officedocument."


def _zipar(membros: dict[str, str | bytes]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for nome, dados in membros.items():
            z.writestr(zipfile.ZipInfo(nome), dados, zipfile.ZIP_STORED if nome == "mimetype" else zipfile.ZIP_DEFLATED)
    return b.getvalue()


def acrescentar_zip(pacote: bytes, membros: dict[str, bytes]) -> bytes:
    with zipfile.ZipFile(io.BytesIO(pacote)) as z:
        return _zipar({**{n: z.read(n) for n in z.namelist()}, **membros})


def _tipos(*partes: tuple[str, str]) -> str:
    return _CT.format("".join(f'<Override PartName="{p}" ContentType="{_OOXML}{t}+xml"/>' for p, t in partes))


def _relacoes(*alvos: tuple[str, str]) -> str:
    itens = "".join(f'<Relationship Id="rId{i}" Type="{_REL}{t}" Target="{a}"/>' for i, (t, a) in enumerate(alvos, 1))
    return f'<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{itens}</Relationships>'


def docx(*paragrafos: str) -> bytes:
    corpo = "".join(f"<w:p><w:r><w:t>{escape(p)}</w:t></w:r></w:p>" for p in paragrafos)
    return _zipar({"[Content_Types].xml": _tipos(("/word/document.xml", "wordprocessingml.document.main")),
                   "_rels/.rels": _relacoes(("officeDocument", "word/document.xml")),
                   "word/document.xml": '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
                                        f'wordprocessingml/2006/main"><w:body>{corpo}</w:body></w:document>'})


def xlsx(linhas: list[list[str | int | float]]) -> bytes:
    def celula(i: int, j: int, v) -> str:
        ref = f"{chr(65 + j)}{i}"
        return f'<c r="{ref}"><v>{v}</v></c>' if isinstance(v, (int, float)) else f'<c r="{ref}" t="inlineStr"><is><t>{escape(v)}</t></is></c>'

    dados = "".join(f'<row r="{i}">' + "".join(celula(i, j, v) for j, v in enumerate(ln)) + "</row>" for i, ln in enumerate(linhas, 1))
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    return _zipar({"[Content_Types].xml": _tipos(("/xl/workbook.xml", "spreadsheetml.sheet.main"), ("/xl/worksheets/sheet1.xml", "spreadsheetml.worksheet")),
                   "_rels/.rels": _relacoes(("officeDocument", "xl/workbook.xml")),
                   "xl/_rels/workbook.xml.rels": _relacoes(("worksheet", "worksheets/sheet1.xml")),
                   "xl/workbook.xml": f'<?xml version="1.0"?><workbook xmlns="{ns}" xmlns:r="{_REL[:-1]}"><sheets><sheet name="Plan1" sheetId="1" r:id="rId1"/></sheets></workbook>',
                   "xl/worksheets/sheet1.xml": f'<?xml version="1.0"?><worksheet xmlns="{ns}"><sheetData>{dados}</sheetData></worksheet>'})


def pptx(texto: str) -> bytes:
    a, p = "http://schemas.openxmlformats.org/drawingml/2006/main", "http://schemas.openxmlformats.org/presentationml/2006/main"
    ns = f'xmlns:a="{a}" xmlns:p="{p}" xmlns:r="{_REL[:-1]}"'
    grupo = '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
    forma = ('<p:sp><p:nvSpPr><p:cNvPr id="2" name="T"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="914400" y="914400"/>'
             '<a:ext cx="6858000" cy="914400"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr><p:txBody><a:bodyPr/><a:p><a:r>'
             f'<a:rPr lang="pt-BR" sz="2400"/><a:t>{escape(texto)}</a:t></a:r></a:p></p:txBody></p:sp>')
    mapa = ('<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" '
            'accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>')
    x = '<?xml version="1.0" encoding="UTF-8"?>'
    return _zipar({
        "[Content_Types].xml": _tipos(("/ppt/presentation.xml", "presentationml.presentation.main"), ("/ppt/slides/slide1.xml", "presentationml.slide"),
                                      ("/ppt/slideLayouts/slideLayout1.xml", "presentationml.slideLayout"),
                                      ("/ppt/slideMasters/slideMaster1.xml", "presentationml.slideMaster")),
        "_rels/.rels": _relacoes(("officeDocument", "ppt/presentation.xml")),
        "ppt/_rels/presentation.xml.rels": _relacoes(("slideMaster", "slideMasters/slideMaster1.xml"), ("slide", "slides/slide1.xml")),
        "ppt/presentation.xml": f'{x}<p:presentation {ns}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
                                '<p:sldIdLst><p:sldId id="256" r:id="rId2"/></p:sldIdLst><p:sldSz cx="9144000" cy="6858000"/>'
                                '<p:notesSz cx="6858000" cy="9144000"/></p:presentation>',
        "ppt/slides/_rels/slide1.xml.rels": _relacoes(("slideLayout", "../slideLayouts/slideLayout1.xml")),
        "ppt/slides/slide1.xml": f"{x}<p:sld {ns}><p:cSld><p:spTree>{grupo}{forma}</p:spTree></p:cSld></p:sld>",
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": _relacoes(("slideMaster", "../slideMasters/slideMaster1.xml")),
        "ppt/slideLayouts/slideLayout1.xml": f"{x}<p:sldLayout {ns}><p:cSld><p:spTree>{grupo}</p:spTree></p:cSld></p:sldLayout>",
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": _relacoes(("slideLayout", "../slideLayouts/slideLayout1.xml")),
        "ppt/slideMasters/slideMaster1.xml": f"{x}<p:sldMaster {ns}><p:cSld><p:spTree>{grupo}</p:spTree></p:cSld>{mapa}"
                                             '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>',
    })


def _opendocument(classe: str, corpo: str) -> bytes:
    ns, tipo = "urn:oasis:names:tc:opendocument:xmlns:", f"application/vnd.oasis.opendocument.{classe}"
    nomes = " ".join(f'xmlns:{p}="{ns}{n}:1.0"' for p, n in (("office", "office"), ("text", "text"), ("table", "table"), ("draw", "drawing"),
                                                              ("svg", "svg-compatible")))
    return _zipar({"mimetype": tipo,
                   "META-INF/manifest.xml": f'<?xml version="1.0"?><manifest:manifest xmlns:manifest="{ns}manifest:1.0"><manifest:file-entry '
                                            f'manifest:full-path="/" manifest:media-type="{tipo}"/><manifest:file-entry manifest:full-path="content.xml" '
                                            'manifest:media-type="text/xml"/></manifest:manifest>',
                   "content.xml": f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {nomes} office:version="1.2"><office:body>'
                                  f"<office:{classe}>{corpo}</office:{classe}></office:body></office:document-content>"})


def odt(*paragrafos: str) -> bytes:
    return _opendocument("text", "".join(f"<text:p>{escape(p)}</text:p>" for p in paragrafos))


def ods(linhas: list[list[str]]) -> bytes:
    corpo = "".join("<table:table-row>" + "".join(f'<table:table-cell office:value-type="string"><text:p>{escape(str(v))}</text:p></table:table-cell>'
                                                  for v in linha) + "</table:table-row>" for linha in linhas)
    return _opendocument("spreadsheet", f'<table:table table:name="Planilha1">{corpo}</table:table>')


def odp(texto: str) -> bytes:
    return _opendocument("presentation", '<draw:page draw:name="p1"><draw:frame svg:x="2cm" svg:y="2cm" svg:width="20cm" svg:height="4cm">'
                                         f"<draw:text-box><text:p>{escape(texto)}</text:p></draw:text-box></draw:frame></draw:page>")


# ---------------------------------------------------------------- Office 97-2003 (contêiner OLE2)
_LIVRE, _FIM, _SETOR_FAT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD


def ole2(fluxos: dict[str, bytes], pastas: tuple[str, ...] = ()) -> bytes:
    """Contêiner OLE2 com setores de 512 bytes. Cada fluxo é completado até 4096 bytes, o que dispensa o mini-FAT."""
    corpo, fat, inicio = b"", [], {}
    for nome, d in fluxos.items():
        d = d.ljust(max(4096, -(-len(d) // 512) * 512), b"\0")
        inicio[nome] = (len(fat), len(d))
        fat += [len(fat) + i + 1 for i in range(len(d) // 512 - 1)] + [_FIM]
        corpo += d
    nomes = [*fluxos, *pastas]
    setores_dir, primeiro_dir = -(-(len(nomes) + 1) // 4), len(fat)
    fat += [primeiro_dir + i + 1 for i in range(setores_dir - 1)] + [_FIM]
    primeiro_fat, n_fat = len(fat), 1
    while -(-(len(fat) + n_fat) // 128) > n_fat:
        n_fat += 1
    fat += [_SETOR_FAT] * n_fat
    fat += [_LIVRE] * (n_fat * 128 - len(fat))
    esq, dir_ = {}, {}

    def arvore(itens: list[int]) -> int:
        if not itens:
            return _LIVRE
        m = len(itens) // 2
        esq[itens[m]], dir_[itens[m]] = arvore(itens[:m]), arvore(itens[m + 1:])
        return itens[m] + 1

    def entrada(nome: str, tipo: int, e: int, d: int, filho: int, setor: int, tamanho: int) -> bytes:
        b = (nome + "\0").encode("utf-16-le")
        return b.ljust(64, b"\0") + struct.pack("<HBBIII", len(b), tipo, 1, e, d, filho) + bytes(36) + struct.pack("<IQ", setor, tamanho)

    raiz = arvore(sorted(range(len(nomes)), key=lambda i: (len(nomes[i]), nomes[i].upper())))
    diretorio = entrada("Root Entry", 5, _LIVRE, _LIVRE, raiz, _FIM, 0)
    for i, n in enumerate(nomes):
        diretorio += entrada(n, 2 if n in fluxos else 1, esq[i], dir_[i], _LIVRE, *inicio.get(n, (0, 0)))
    vazia = bytes(64) + struct.pack("<HBBIII", 0, 0, 0, _LIVRE, _LIVRE, _LIVRE) + bytes(48)
    while len(diretorio) % 512:
        diretorio += vazia
    corpo += diretorio + struct.pack(f"<{len(fat)}I", *fat)
    cab = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(16) + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + bytes(6)
    cab += struct.pack("<IIIIIIIII", 0, n_fat, primeiro_dir, 0, 4096, _FIM, 0, _FIM, 0)
    return cab + struct.pack("<109I", *[primeiro_fat + i for i in range(n_fat)], *[_LIVRE] * (109 - n_fat)) + corpo


def doc_antigo(*paragrafos: str, fluxos: dict[str, bytes] | None = None, pastas: tuple[str, ...] = (), cifrado: bool = False) -> bytes:
    """Word 97-2003 mínimo: FIB, texto em UTF-16, propriedades vazias, folha de estilos com "Normal" e uma fonte."""
    texto = "\r".join(paragrafos) + "\r"
    t, fc, ccp = texto.encode("utf-16-le"), 1024, len(texto)
    wd = bytearray(fc) + t
    wd += bytes(-len(wd) % 512)
    chpx = len(wd) // 512
    wd += (struct.pack("<II", fc, fc + len(t)) + b"\0").ljust(511, b"\0") + b"\x01"
    limites = [fc]
    for x in paragrafos:
        limites.append(limites[-1] + (len(x) + 1) * 2)
    n, papx, pag = len(paragrafos), len(wd) // 512, bytearray(512)
    struct.pack_into(f"<{n + 1}I", pag, 0, *limites)
    for i in range(n):
        pag[4 * (n + 1) + 13 * i] = 250
    pag[500:504], pag[511] = bytes([0, 1, 0, 0]), n
    wd += pag
    tabela, posicoes = b"", {}

    def por(indice: int, dados: bytes) -> None:
        nonlocal tabela
        posicoes[indice] = (len(tabela), len(dados))
        tabela += dados

    estilo = struct.pack("<HHHHHH", 0, 1 | (0xFFF << 4), 2, 0, 0, 6) + "Normal".encode("utf-16-le") + b"\0\0" + struct.pack("<HHH", 2, 0, 0)
    folha = struct.pack("<HHHHHHHHH", 15, 10, 1, 15, 15, 0, 0, 0, 0)
    por(1, struct.pack("<H", len(folha)) + folha + struct.pack("<H", len(estilo)) + estilo + bytes(28))
    por(6, struct.pack("<IIHIH", 0, ccp, 0, _LIVRE, 0))
    por(12, struct.pack("<III", fc, fc + len(t), chpx))
    por(13, struct.pack("<III", fc, fc + len(t), papx))
    fonte = "Times New Roman".encode("utf-16-le") + b"\0\0"
    por(15, struct.pack("<HH", 1, 0) + bytes([39 + len(fonte), 0x16]) + struct.pack("<HBB", 400, 0, 0) + bytes(34) + fonte)
    por(31, bytes(500))
    por(33, b"\x02" + struct.pack("<IIIHIH", 16, 0, ccp, 0, fc, 0))
    struct.pack_into("<HHHHHH", wd, 0, 0xA5EC, 0xC1, 0, 0x0416, 0, 0x1200 | (0x0100 if cifrado else 0))
    struct.pack_into("<HHQII", wd, 12, 0xBF, 0, 0, fc, fc + len(t))
    struct.pack_into("<H", wd, 32, 14)
    struct.pack_into("<HI", wd, 62, 22, len(wd))
    struct.pack_into("<I", wd, 76, ccp)
    struct.pack_into("<H", wd, 152, 0x5D)
    for i, (a, b) in posicoes.items():
        struct.pack_into("<II", wd, 154 + 8 * i, a, b)
    return ole2({"WordDocument": bytes(wd), "1Table": tabela, **(fluxos or {})}, pastas)


def com_macro(pacote: bytes, parte: str, tipo_antes: str, tipo_depois: str) -> bytes:
    """Pacote do Office com `vbaProject.bin` ligado à parte principal e o tipo de conteúdo "macroEnabled"."""
    pasta, _, arquivo = parte.rpartition("/")
    rels = f"{pasta}/_rels/{arquivo}.rels"
    with zipfile.ZipFile(io.BytesIO(pacote)) as z:
        m = {n: z.read(n) for n in z.namelist()}
    ligacao = b'<Relationship Id="rIdVba" Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" Target="vbaProject.bin"/>'
    m[rels] = m.get(rels, _relacoes().encode()).replace(b"</Relationships>", ligacao + b"</Relationships>")
    m["[Content_Types].xml"] = m["[Content_Types].xml"].replace(f"{_OOXML}{tipo_antes}+xml".encode(), f"application/vnd.ms-{tipo_depois}+xml".encode()) \
        .replace(b"<Override", b'<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/><Override', 1)
    m[f"{pasta}/vbaProject.bin"] = ole2({"PROJECT": b'Name="Sintetico"', "dir": b""}, ("VBA",))
    return _zipar(m)


def docm(*paragrafos: str) -> bytes:
    return com_macro(docx(*paragrafos), "word/document.xml", "wordprocessingml.document.main", "word.document.macroEnabled.main")


def xlsm(linhas: list[list[str | int | float]]) -> bytes:
    return com_macro(xlsx(linhas), "xl/workbook.xml", "spreadsheetml.sheet.main", "excel.sheet.macroEnabled.main")


def pptm(texto: str) -> bytes:
    return com_macro(pptx(texto), "ppt/presentation.xml", "presentationml.presentation.main", "powerpoint.presentation.macroEnabled.main")


CONJUNTO = {
    "peticao.pdf": peticao,
    "anexo.pdf": anexo,
    "anexo-tarja-falsa.pdf": anexo_tarja_falsa,
    "anexo-marca-pendente.pdf": anexo_marca_pendente,
    "anexo-tarja-aplicada.pdf": anexo_tarja_aplicada,
    "corrompido.pdf": pdf_corrompido,
    "corrompido-com-fim.pdf": corrompido_com_fim,
    "peticao-assinada.pdf": peticao_assinada,
    "nao-pdf.pdf": nao_pdf,
}


def gerar(diretorio: Path) -> list[Path]:
    diretorio.mkdir(parents=True, exist_ok=True)
    feitos = []
    for nome, fabrica in CONJUNTO.items():
        destino = diretorio / nome
        destino.write_bytes(fabrica())
        feitos.append(destino)
    return feitos


def epub(titulo: str, capitulos: list[str], extras: dict[str, str | bytes] | None = None) -> bytes:
    """EPUB 3 mínimo. Cada capítulo é o XHTML que vai dentro de <body>."""
    ids = [f"c{i}" for i in range(1, len(capitulos) + 1)]
    xhtml = '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>{}</title></head><body>{}</body></html>'
    return _zipar({
        "mimetype": "application/epub+zip",
        "META-INF/container.xml": '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
        '<rootfile full-path="OEBPS/livro.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        "OEBPS/livro.opf": '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="i"><metadata '
        f'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="i">sintetico</dc:identifier><dc:title>{escape(titulo)}</dc:title>'
        "<dc:language>pt-BR</dc:language></metadata><manifest>"
        + "".join(f'<item id="{i}" href="{i}.xhtml" media-type="application/xhtml+xml"/>' for i in ids)
        + "</manifest><spine>" + "".join(f'<itemref idref="{i}"/>' for i in ids) + "</spine></package>",
        **{f"OEBPS/{i}.xhtml": xhtml.format(escape(titulo), c) for i, c in zip(ids, capitulos)}, **(extras or {})})
