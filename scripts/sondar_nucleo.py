"""Sonda o núcleo em execução (Docker): o que funciona de fato entre as rotas que a plataforma ainda não usa.

Só arquivos sintéticos. Mostra que a rota responde com um arquivo do tipo certo; não mede fidelidade de conversão.

  docker compose exec -T trabalhador python - < scripts/sondar_nucleo.py
"""
import io, json, random, struct, time, zipfile, zlib
import httpx
from autospdf import sinteticos
from pypdf import PdfReader, PdfWriter
P = sinteticos.Pagina
C = httpx.Client(base_url="http://nucleo:8080", timeout=180)
pdf = sinteticos.montar_pdf([P().texto(72, 760, f"Capitulo {i}", 24).texto(72, 700, "Valor 1.234,56 CPF 123.456.789-00", 12) for i in (1, 2, 3, 4)], "Sonda")
def tipo(b):
    for m, n in ((b"%PDF", "PDF"), (b"PK", "ZIP/OOXML"), (b"\x89PNG", "PNG"), (b"<", "HTML/XML"), (b"{", "JSON"), (b"[", "JSON")):
        if b.startswith(m): return n
    return "?"
def ir(nome, rota, arqs, **dados):
    t = time.monotonic()
    try:
        r = C.post("/api/v1/" + rota, files=arqs, data=dados)
        b = r.content; extra = ""
        if r.status_code == 200 and b[:4] == b"%PDF":
            try:
                rd = PdfReader(io.BytesIO(b)); extra = f"{len(rd.pages)} pág. texto={(rd.pages[0].extract_text() or '')[:50]!r}"
            except Exception as e: extra = f"pypdf: {e}"
        elif b[:2] == b"PK": extra = str(zipfile.ZipFile(io.BytesIO(b)).namelist()[:4])
        else: extra = b[:170].decode("utf-8", "replace").replace("\n", " ")
        print(f"{'OK   ' if r.status_code == 200 and b else 'FALHA'} {nome:34} {r.status_code} {tipo(b):9} {len(b):8} B {time.monotonic()-t:5.1f}s {extra}", flush=True)
        return b if r.status_code == 200 else None
    except Exception as e:
        print(f"FALHA {nome:34} {type(e).__name__}: {e}", flush=True)
f = lambda d=pdf, n="a.pdf", c="fileInput", m="application/pdf": [(c, (n, d, m))]
docx = ir("pdf>docx (preparo)", "convert/pdf/word", f(), outputFormat="docx")
pptx = ir("pdf>pptx", "convert/pdf/presentation", f(), outputFormat="pptx")
linhas = P()
for i, l in enumerate((("Parcela", "Vencimento", "Valor"), ("1", "10/01/2027", "500,00"), ("2", "10/02/2027", "500,00"), ("3", "10/03/2027", "700,00"))):
    for j, t in enumerate(l): linhas = linhas.texto(72 + 150 * j, 700 - 20 * i, t, 12)
tab = sinteticos.montar_pdf([linhas], "Tabela")
ir("PDF>xlsx (tabela)", "convert/pdf/xlsx", f(tab), tableDetection="LENIENT")
if docx: ir("Word>PDF", "convert/file/pdf", f(docx, "a.docx", m="application/octet-stream"))
if pptx: ir("PowerPoint>PDF", "convert/file/pdf", f(pptx, "a.pptx", m="application/octet-stream"))
def zipar(d):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z: [z.writestr(k, v) for k, v in d.items()]
    return b.getvalue()
CT = '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
RL = '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/{}" Target="{}"/></Relationships>'
meuxlsx = zipar({"[Content_Types].xml": CT + '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
    "_rels/.rels": RL.format("officeDocument", "xl/workbook.xml"), "xl/_rels/workbook.xml.rels": RL.format("worksheet", "worksheets/sheet1.xml"),
    "xl/workbook.xml": '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Custas" sheetId="1" r:id="rId1"/></sheets></workbook>',
    "xl/worksheets/sheet1.xml": '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Custas iniciais</t></is></c><c r="B1"><v>150</v></c></row></sheetData></worksheet>'})
meudocx = zipar({"[Content_Types].xml": CT + '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
    "_rels/.rels": RL.format("officeDocument", "word/document.xml"),
    "word/document.xml": '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Petição inicial: ação de cobrança</w:t></w:r></w:p></w:body></w:document>'})
ir("Word próprio (acentos)>PDF", "convert/file/pdf", f(meudocx, "p.docx", m="application/octet-stream"))
ir("Excel>PDF", "convert/file/pdf", f(meuxlsx, "c.xlsx", m="application/octet-stream"))
ir("ODT>PDF", "convert/file/pdf", f(C.post("/api/v1/convert/pdf/word", files=f(), data={"outputFormat": "odt"}).content, "a.odt", m="application/octet-stream"))
ir("HTML>PDF", "convert/html/pdf", f("<h1>Petição</h1><p>ação</p>".encode(), "a.html", m="text/html"), zoom="1")
ir("Markdown>PDF", "convert/markdown/pdf", f("# Petição\n\nação".encode(), "a.md", m="text/markdown"))
eml = b"From: a@exemplo.local\r\nTo: b@exemplo.local\r\nSubject: Prazo\r\nDate: Fri, 18 Dec 2026 10:00:00 -0300\r\nMIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nSegue o prazo.\r\n"
ir("E-mail (EML)>PDF", "convert/eml/pdf", f(eml, "a.eml", m="message/rfc822"), includeAttachments="false", downloadHtml="false")
ir("SVG>PDF", "convert/svg/pdf", f(b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><rect width="50" height="50"/></svg>', "a.svg", m="image/svg+xml"), combineIntoSinglePdf="false")
for n, r in (("html", "html"), ("xml", "xml"), ("epub", "epub"), ("cbz", "cbz")): ir("PDF>" + n, "convert/pdf/" + r, f(), **({"dpi": "72"} if n == "cbz" else {}))
ir("PDF>csv (tabela)", "convert/pdf/csv", f(tab), tableDetection="LENIENT")
ir("recortar", "general/crop", f(), x="0", y="0", width="300", height="400", removeDataOutsideCrop="true")
ir("tamanho da página", "general/scale-pages", f(), pageSize="A5", scaleFactor="1")
ir("várias páginas por folha", "general/multi-page-layout", f(), mode="DEFAULT", pagesPerSheet="4")
ir("livreto", "general/booklet-imposition", f(), pagesPerSheet="2")
ir("página única longa", "general/pdf-to-single-page", f())
ir("pôster", "general/split-for-poster-print", f(), pageSize="A4")
ir("sobrepor PDFs", "general/overlay-pdfs", f() + [("overlayFiles", ("b.pdf", sinteticos.anexo(), "application/pdf"))], overlayMode="SequentialOverlay", overlayPosition="0")
ir("remover imagens", "general/remove-image-pdf", f())
ir("dividir por tamanho/quantidade", "general/split-by-size-or-count", f(), splitType="1", splitValue="2")
w = PdfWriter(clone_from=io.BytesIO(pdf)); [w.add_outline_item(title=f"Capitulo {i+1}", page_number=i) for i in range(4)]; b = io.BytesIO(); w.write(b)
ir("dividir por capítulos", "general/split-pdf-by-chapters", f(b.getvalue()), bookmarkLevel="1")
ir("dividir em seções", "general/split-pdf-by-sections", f(), horizontalDivisions="1", verticalDivisions="1", splitMode="SPLIT_ALL")
ir("adicionar anexo", "misc/add-attachments", f() + [("attachments", ("n.txt", b"nota", "text/plain"))])
ir("portfólio", "misc/create-portfolio", [("files", ("a.pdf", pdf, "application/pdf")), ("files", ("b.pdf", sinteticos.anexo(), "application/pdf"))])
ir("comentários no PDF", "misc/add-comments", f(), comments=json.dumps([{"pageIndex": 0, "x": 100, "y": 700, "width": 20, "height": 20, "text": "Revisar"}]))
def png(w, h):
    random.seed(1); bruto = b"".join(b"\0" + (b"\xff\xff\xff" * w if y < 60 or y > h-60 else b"\xff\xff\xff" * 60 + bytes(random.randrange(0, 160) for _ in range(3 * (w - 120))) + b"\xff\xff\xff" * 60) for y in range(h))
    b = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + b(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + b(b"IDAT", zlib.compress(bruto)) + b(b"IEND", b"")
img = C.post("/api/v1/convert/img/pdf", files=[("fileInput", ("i.png", png(500, 600), "image/png"))], data={"fitOption": "fillPage", "colorType": "color", "autoRotate": "false"}).content
ir("extrair imagens", "misc/extract-images", f(img), format="png")
ir("separar fotos digitalizadas", "misc/extract-image-scans", f(png(500, 600), "s.png", m="image/png"), angleThreshold="10", tolerance="30", minArea="5000", minContourArea="500", borderSize="1")
ir("girar automático", "misc/auto-rotate-pdf", f(), detectionMode="text")
ir("renomear automático", "misc/auto-rename", f())
ir("dividir por QR", "misc/auto-split-pdf", f())
ir("inverter cores", "misc/replace-invert-pdf", f(), replaceAndInvertOption="FULL_INVERSION", highContrastColorCombination="WHITE_TEXT_ON_BLACK")
ir("efeito de digitalização", "misc/scanner-effect", f(), quality="low", rotation="slight")
ir("incorporar fontes", "misc/embed-fonts", f())
ir("mostrar JavaScript", "misc/show-javascript", f())
ir("desbloquear formulário", "misc/unlock-pdf-forms", f())
ir("campos de formulário", "form/fields", f(c="file"))
frm = ir("criar campo de formulário", "form/add-fields", f(c="file") + [("fields", ("f.json", json.dumps([{"name": "nome", "type": "text", "pageIndex": 0, "x": 72, "y": 500, "width": 200, "height": 20}]).encode(), "application/json"))])
ir("preencher formulário", "form/fill", f(frm, c="file") + [("data", ("d.json", json.dumps({"nome": "Maria"}).encode(), "application/json"))])
ir("todas as informações", "security/get-info-on-pdf", f())
ir("conformidade PDF/A (veraPDF)", "security/verify-pdf", f())
ir("remover assinatura digital", "security/remove-cert-sign", f())
ir("carimbo de tempo RFC 3161", "security/timestamp-pdf", f())
ir("e-book>PDF", "convert/ebook/pdf", f(C.post("/api/v1/convert/pdf/epub", files=f(), data={"outputFormat": "EPUB"}).content, "a.epub", m="application/epub+zip"), includeTableOfContents="false", includePageNumbers="false", optimizeForEbook="false")
txt = [("attachments", ("n.txt", b"nota", "text/plain"))]
anx = C.post("/api/v1/misc/add-attachments", files=f() + txt).content
ir("listar anexos", "misc/list-attachments", f(anx))
ir("extrair anexos", "misc/extract-attachments", f(anx))
ir("renomear anexo", "misc/rename-attachment", f(anx), attachmentName="n.txt", newName="m.txt")
ir("excluir anexo", "misc/delete-attachment", f(anx), attachmentName="n.txt")
ir("adicionar imagem", "misc/add-image", f() + [("imageFile", ("i.png", png(200, 200), "image/png"))], x="50", y="50", everyPage="false")
ir("CBZ>PDF", "convert/cbz/pdf", f(C.post("/api/v1/convert/pdf/cbz", files=f(), data={"dpi": "72"}).content, "a.cbz", m="application/zip"), optimizeForEbook="false")
ir("PDF>CBR (precisa do rar)", "convert/pdf/cbr", f(), dpi="72")
ir("endereço da web>PDF", "convert/url/pdf", [("urlInput", (None, "https://exemplo.local"))])
