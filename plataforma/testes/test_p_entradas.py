"""HTML, Markdown, e-mail, SVG, EPUB e CBZ → PDF (PDF-25). São entradas não confiáveis: um servidor-armadilha e um arquivo
local com uma marca provam que a conversão não busca nada na rede, não lê o disco e não roda scripts."""

from __future__ import annotations

import http.server
import io
import threading
import time
import zipfile
from email.message import EmailMessage

import httpx
import pytest
from pypdf import PdfReader

from autospdf import entradas, sinteticos
from imagem_png import caixa_escura, png


class Armadilha:
    def __init__(self, pasta):
        self.pedidos: list[str] = []
        fora = self

        class Servidor(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                fora.pedidos.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"CONTEUDO-DA-REDE")

            do_HEAD = do_POST = do_OPTIONS = do_GET  # noqa: N815

            def log_message(self, *a):
                pass

        self.servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Servidor)
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.servidor.server_port}"
        (pasta / "segredo.txt").write_text("CONTEUDO-DO-DISCO", encoding="utf-8")
        self.arquivo = (pasta / "segredo.txt").as_uri()


@pytest.fixture
def armadilha(tmp_path):
    a = Armadilha(tmp_path)
    assert httpx.get(a.url + "/controle").text == "CONTEUDO-DA-REDE" and a.pedidos.pop() == "/controle"  # a armadilha funciona
    yield a
    a.servidor.shutdown()


def _enviar(usuario, nome, dados, **campos):
    return usuario.post("/api/v1/arquivos/de-documento", files={"arquivo": (nome, dados, "application/octet-stream")}, data=campos)


def _pdf(usuario, r) -> PdfReader:
    assert r.status_code == 201, r.text
    return PdfReader(io.BytesIO(usuario.get(f"/api/v1/versoes/{r.json()['versao_atual']['id']}/conteudo").content))


def _texto(usuario, r) -> str:
    return " ".join(" ".join((p.extract_text() or "") for p in _pdf(usuario, r).pages).split())


def _tinta(usuario, r, pagina=1):
    return caixa_escura(usuario.get(f"/api/v1/versoes/{r.json()['versao_atual']['id']}/paginas/{pagina}/miniatura?largura=800").content)


def _email(html: str | None = None, texto: str = "Prezada, segue a proposta.", anexos=(), imagem: bytes | None = None, **cabecalhos) -> bytes:
    m = EmailMessage()
    for k, v in {"From": "João Ávila <joao@exemplo.com.br>", "To": "Ana <ana@exemplo.com.br>", "Subject": "Proposta de acordo — parcelas",
                 "Date": "Mon, 07 Dec 2026 23:30:00 -0300", **{k.replace("_", "-"): v for k, v in cabecalhos.items()}}.items():
        if v is not None:
            m[k] = v
    m.set_content(texto)
    if html is not None:
        m.add_alternative(html, subtype="html")
        if imagem:
            m.get_payload()[1].add_related(imagem, "image", "png", cid="<print1>")
    for nome, dados in anexos:
        m.add_attachment(dados, maintype="application", subtype="octet-stream", filename=nome)
    return m.as_bytes()


def _cbz(**membros: bytes) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in membros.items():
            z.writestr(n, d)
    return b.getvalue()


SVG = '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="400" height="200">{}</svg>'


# ---------------------------------------------------------------------------- conversão
@pytest.mark.parametrize("nome, dados, esperado", [
    ("Página salva.html", "<!doctype html><h1>Ação de cobrança</h1><p>R$ 1.234,56</p>".encode(), "Ação de cobrança R$ 1.234,56"),
    ("Antiga.htm", "<p>Audiência de instrução</p>".encode("cp1252"), "Audiência de instrução"),
    ("Notas.md", "# Petição\n\n- item **forte**\n\n| A | B |\n|---|---|\n| 1 | 2 |\n".encode(), "Petição • item forte A B 1 2"),
    ("Notas.markdown", "Réu".encode("cp1252"), "Réu"),
    ("Manual.epub", sinteticos.epub("Manual", ["<h1>Capítulo 1</h1><p>Ação</p>", "<h1>Capítulo 2</h1>"]), "Capítulo 1 Ação Capítulo 2"),
], ids=["html", "htm-cp1252", "md", "markdown", "epub"])
def test_documento_vira_pdf_novo(contas, nome, dados, esperado):
    ana = contas["ana"]
    r = _enviar(ana, nome, dados, pasta="/Convertidos")
    assert esperado in _texto(ana, r)
    assert r.json()["nome"] == nome.rsplit(".", 1)[0] + ".pdf" and r.json()["pasta"] == "/Convertidos" and r.json()["avisos"] == []


def test_cbz_vira_pdf_com_uma_pagina_por_imagem_na_ordem_natural(contas):
    ana = contas["ana"]
    deitada, em_pe = png(600, 300), png(300, 600)
    r = _enviar(ana, "Fotos.cbz", _cbz(**{"fotos/10.png": em_pe, "fotos/2.png": deitada, "ComicInfo.xml": b"<x/>", "__MACOSX/fotos/._2.png": b"lixo"}))
    caixas = [(_c := _tinta(ana, r, n))[2] - _c[0] > _c[3] - _c[1] for n in range(1, len(_pdf(ana, r).pages) + 1)]
    assert caixas == [True, False]  # 2 antes de 10


@pytest.mark.parametrize("abertura, pontos", [
    ('width="210mm" height="297mm" viewBox="0 0 210 297"', (595, 842)), ('viewBox="0 0 400 200"', (300, 150)),
    ('width="100%" height="100%" viewBox="0 0 400 200"', (300, 150)), ('width="900000" height="450000"', (14400, 7200))],
    ids=["milimetros", "so-viewbox", "porcentagem", "enorme"])
def test_svg_sai_no_tamanho_fisico(contas, abertura, pontos):
    """No núcleo, um SVG sem largura vira página de 1 ponto, e um de 210 mm sai com 793 pontos."""
    ana = contas["ana"]
    r = _enviar(ana, "Planta.svg", f'<svg xmlns="http://www.w3.org/2000/svg" {abertura}><rect width="100000" height="100000"/></svg>'.encode())
    caixa = _pdf(ana, r).pages[0].mediabox
    assert (round(float(caixa.width)), round(float(caixa.height))) == pontos and _tinta(ana, r) is not None


# ---------------------------------------------------------------------------- e-mail
def test_email_mostra_quem_quando_e_o_que(contas):
    """O conversor do núcleo omite o endereço de quem tem nome, escreve em inglês e muda a hora para UTC."""
    ana = contas["ana"]
    dados = _email("<p>Prezada, segue a <b>proposta</b>.</p>", Cc="Bruno <bruno@exemplo.com.br>", Message_ID="<1@exemplo.com.br>",
                   anexos=[("Petição inicial.pdf", b"x" * 2048)])
    texto = _texto(ana, _enviar(ana, "Mensagem.eml", dados))
    for trecho in ("De: João Ávila <joao@exemplo.com.br>", "Para: Ana <ana@exemplo.com.br>", "Cc: Bruno <bruno@exemplo.com.br>", "Proposta de acordo — parcelas",
                   "Data: 07/12/2026 23:30:00 (UTC−03:00)", "Identificador: <1@exemplo.com.br>", "Prezada, segue a proposta.",
                   "Petição inicial.pdf (2 KB)", "não fazem parte deste PDF"):
        assert trecho in texto, (trecho, texto)


def test_email_so_de_texto_e_com_cabecalhos_estranhos(contas):
    ana = contas["ana"]
    texto = _texto(ana, _enviar(ana, "a.eml", _email(texto="Linha 1\n  <b>literal</b>\n> citação", Date=None, Subject="<script>x</script>")))
    assert "<b>literal</b> > citação" in texto and "<script>x</script>" in texto and "Data: não informada" in texto
    bruto = b"From: a@exemplo.com.br\r\nSubject: =?utf-8?B?w6k=?=\r\nDate: ontem\r\nContent-Type: text/plain; charset=inexistente\r\n\r\nA\xe7\xe3o\r\n"
    texto = _texto(ana, _enviar(ana, "a.eml", bruto))
    assert "Data: ontem" in texto and "Ação" in texto


def test_imagem_colada_no_email_aparece_e_a_externa_e_avisada(contas):
    ana = contas["ana"]
    html = '<p>Veja o print:</p><img src="cid:print1"><img src="https://exemplo.com.br/logo.png" alt="Logo da empresa">'
    r = _enviar(ana, "a.eml", _email(html, imagem=png(300, 200)))
    texto = _texto(ana, r)
    assert "[imagem: Logo da empresa]" in texto and "Anexos" not in texto
    assert sum(len(p.images) for p in _pdf(ana, r).pages) == 1
    assert len(r.json()["avisos"]) == 1 and "externa" in r.json()["avisos"][0]


def test_corpo_do_email_nao_esconde_nem_imita_o_cabecalho(contas):
    ana = contas["ana"]
    html = ("<style>*{display:none} table{display:none}</style></div></td></tr></table></body><div style='position:absolute;top:0;background:url(x)'>Corpo</div>"
            "<p style='display:none'>Trecho oculto</p>")
    r = _enviar(ana, "a.eml", _email(html))
    texto = _texto(ana, r)
    assert "De: João Ávila <joao@exemplo.com.br>" in texto and "Corpo" in texto and "Trecho oculto" in texto
    assert any("oculto" in a for a in r.json()["avisos"])


# ---------------------------------------------------------------------------- nada de fora, nenhum script
def _html_hostil(a: Armadilha) -> str:
    u, f = a.url, a.arquivo
    return (f'<html><head><link rel="stylesheet" href="{u}/css"><style>@import url({u}/imp); body{{background:url({u}/bg)}} '
            f'@font-face{{font-family:x;src:url({u}/fonte)}} p{{font-family:x}}</style><script src="{u}/js"></script>'
            f"<script>document.write('SCRIPT-RODOU');fetch('{u}/fetch')</script><meta http-equiv=\"refresh\" content=\"0;url={u}/refresh\"><base href=\"{u}/\"></head>"
            f"<body onload=\"document.body.innerHTML='SCRIPT-RODOU'\"><p>Visivel</p><img src=\"{u}/img.png\"><img src=\"relativa.png\"><img src=\"{f}\">"
            f'<img srcset="{u}/set.png 2x"><iframe src="{u}/iframe"></iframe><iframe src="{f}"></iframe><object data="{f}"></object><embed src="{u}/embed">'
            f'<video poster="{u}/poster" src="{u}/video"></video><svg xmlns="http://www.w3.org/2000/svg"><image href="{u}/svgimg"/><image href="{f}"/></svg>'
            f"<div style=\"background-image:url('{u}/estilo')\">Fim</div></body></html>")


@pytest.mark.parametrize("formato", ["html", "md", "eml", "epub"])
def test_conversao_nao_busca_nada_fora_nem_roda_script(contas, armadilha, formato):
    ana, hostil = contas["ana"], _html_hostil(armadilha)
    corpo = hostil[hostil.index("<p>Visivel"):hostil.index("</body>")]
    dados = {
        "html": lambda: hostil.encode(), "eml": lambda: _email(hostil),
        "md": lambda: f"Visivel\n\n![x]({armadilha.url}/md.png) ![y]({armadilha.arquivo})\n\n{hostil}\n\nFim\n".encode(),
        "epub": lambda: sinteticos.epub("L", ["<p>Visivel</p><p>Fim</p>"], {"OEBPS/c1.xhtml": (
            f'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>L</title><link rel="stylesheet" href="{armadilha.url}/e.css"/>'
            f'<script>document.write("SCRIPT-RODOU")</script></head><body>{corpo}</body></html>').replace('"relativa.png">', '"../../../../../../etc/hosts"/>')}),
    }[formato]()
    texto = _texto(ana, _enviar(ana, f"hostil.{formato}", dados))
    assert "Visivel" in texto and "Fim" in texto
    assert armadilha.pedidos == [] and not any(m in texto for m in ("SCRIPT-RODOU", "CONTEUDO-DA-REDE", "CONTEUDO-DO-DISCO", "fetch("))


def test_svg_perde_scripts_e_referencias_externas(contas, armadilha):
    ana, u, f = contas["ana"], armadilha.url, armadilha.arquivo
    hostil = SVG.format(
        f"<style>@import url({u}/imp); @font-face{{font-family:z;src:url({u}/fonte)}} text{{fill:url({u}/fill#a)}} .ok{{fill:#000}}</style><script>alert(1)</script>"
        f'<rect class="ok" width="400" height="200" onclick="x()"/><image xlink:href="{u}/img.png" width="9" height="9"/><image href="{f}" width="9" height="9"/>'
        f'<use xlink:href="{u}/u.svg#a"/><rect width="9" height="9" style="fill:url({u}/st#b)"/><a href="javascript:alert(1)"><rect width="1" height="1"/></a>'
        f'<foreignObject width="9" height="9"><p xmlns="http://www.w3.org/1999/xhtml">x</p></foreignObject>')
    hostil = f'<?xml version="1.0"?><?xml-stylesheet href="{u}/pi.css" type="text/css"?><!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "{u}/svg11.dtd">' + hostil
    r = _enviar(ana, "Planta.svg", hostil.encode())
    assert _tinta(ana, r) is not None and armadilha.pedidos == []
    assert "ficaram de fora" in r.json()["avisos"][0]
    limpo = entradas.limpar_svg(hostil.encode()).decode()
    assert "class=\"ok\"" in limpo and not any(x in limpo for x in (u, f, "script", "onclick", "foreignObject", "@import", "@font-face", "DOCTYPE", "stylesheet"))


def test_texto_do_svg_aparece_mas_vira_traco_e_isso_e_avisado(contas):
    """O núcleo desenha as letras: elas se leem na tela, mas uma busca ou uma tarja por termo não as encontra."""
    ana = contas["ana"]
    r = _enviar(ana, "Cartaz.svg", SVG.format('<text x="20" y="60" font-size="20">Minuta de <tspan>acordo</tspan></text>').encode())
    assert _tinta(ana, r) is not None and _texto(ana, r) == ""
    assert len(r.json()["avisos"]) == 1 and "OCR" in r.json()["avisos"][0] and "tarja" in r.json()["avisos"][0]
    for sem_texto in ('<rect width="9" height="9"/>', '<text> </text><rect width="9" height="9"/>'):
        assert _enviar(ana, "Planta.svg", SVG.format(sem_texto).encode()).json()["avisos"] == []


def test_svg_com_referencia_interna_quebrada_ainda_converte(contas):
    """O navegador ignora a referência que não existe; o núcleo recusaria o desenho inteiro."""
    ana = contas["ana"]
    r = _enviar(ana, "a.svg", SVG.format('<use href="#sumiu"/><rect width="400" height="100" fill="url(#sumiu)"/><rect y="100" width="400" height="100" clip-path="url(#x)" '
                                         'style="fill:#000;filter:url(#y)"/>').encode())
    assert r.status_code == 201 and _tinta(ana, r) is not None, r.text


def test_pagina_com_imagem_externa_tem_aviso(contas):
    for nome, dados in (("a.html", b'<p>a</p><img src="https://exemplo.com.br/a.png">'), ("a.md", b"![x](https://exemplo.com.br/a.png)"), ("b.html", b'<img src="pasta_arquivos/a.png">b')):
        r = _enviar(contas["ana"], nome, dados)
        assert r.status_code == 201 and "não foram carregadas" in r.json()["avisos"][0], r.text


# ---------------------------------------------------------------------------- limites e recusas
def _usos_em_cascata() -> str:
    niveis = "".join(f'<g id="n{i}">' + f'<use href="#n{i - 1}"/>' * 10 + "</g>" for i in range(1, 8))
    return SVG.format(f'<defs><rect id="n0" width="1" height="1"/>{niveis}</defs><use href="#n7"/>')


@pytest.mark.parametrize("nome, dados, trecho", [
    ("a.exe", b"MZ", "Formatos aceitos"), ("a.msg", b"\xd0\xcf\x11\xe0", "Outlook"), ("a.html", b"", "vazio"), ("a.html", b"\x00\x01\x02", "não é texto"),
    ("a.eml", b"isto nao e um e-mail", "não é uma mensagem"), ("a.svg", b"<html/>", "não é SVG"), ("a.svg", b"<svg", "não é SVG"),
    ("a.svg", b'<!DOCTYPE svg [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]>' + SVG.format("<text>&b;</text>").encode(), "entidades"),
    ("a.svg", _usos_em_cascata().encode(), "repetições"), ("a.svg", SVG.format("<g>" * 500 + "</g>" * 500).encode(), "níveis"),
    ("a.epub", sinteticos.docx("a"), "não é .epub"), ("a.epub", sinteticos.epub("a", ["b"], {"../fora": b"x"}), "inválido"),
    ("a.epub", sinteticos.epub("a", ["b"], {"META-INF/encryption.xml": '<e><EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes256-cbc"/></e>'}), "proteção"),
    ("a.cbz", _cbz(**{"a.txt": b"x"}), "nenhuma imagem"), ("a.cbz", _cbz(**{"1.png": png(9, 9), "2.webp": b"RIFF"}), "2.ª imagem"), ("a.cbz", b"PK\x03\x04", "não é .cbz"),
    ("a.cbz", _cbz(**{f"{i}.png": png(1, 1) for i in range(501)}), "500"),
], ids=lambda v: v if isinstance(v, str) else "")
def test_entrada_invalida_ou_perigosa_e_recusada_antes_do_nucleo(contas, estado, monkeypatch, nome, dados, trecho):
    monkeypatch.setattr(estado.stirling, "chamar", lambda *a, **k: pytest.fail("o núcleo foi chamado"))
    r = _enviar(contas["ana"], nome, dados)
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "formato_invalido" and trecho in r.json()["erro"]["mensagem"], r.text


def test_pacote_que_se_expande_demais_e_recusado():
    bomba = sinteticos.epub("a", ["b"], {"OEBPS/x.css": bytes(30 * 1024 * 1024)})
    with pytest.raises(entradas.EntradaInvalida, match="expande"):
        entradas.preparar("a.epub", bomba, max_expandido=20 * 1024 * 1024)


def _multipartes(n: int) -> bytes:
    inicio = "".join(f'Content-Type: multipart/mixed; boundary="b{i}"\r\n\r\n--b{i}\r\n' for i in range(n))
    return ("From: a@exemplo.com.br\r\n" + inicio + "Content-Type: text/plain\r\n\r\nfundo\r\n").encode()


def _cadeia_de_usos(n: int) -> bytes:
    return SVG.format('<rect id="u0" width="1" height="1"/>' + "".join(f'<use id="u{i}" href="#u{i - 1}"/>' for i in range(1, n)) + f'<use href="#u{n - 1}"/>').encode()


N = 200_000


@pytest.mark.parametrize("nome, dados", [
    ("a.html", b"<img " * N), ("a.html", b"<img src" * N), ("a.md", b"![" * N), ("a.md", b"![a](" * N), ("a.eml", _email("<!--" * N)), ("a.eml", _email("<a " * N)),
    ("a.eml", _email("<![CDATA[" * N)), ("a.eml", _email('<p style="' + "color:" * N + '">')), ("a.eml", _multipartes(3000)),
    ("a.eml", b"From: " + b"<a" * N + b"\r\nSubject: x\r\n\r\nx"), ("a.eml", b"From: a@b.br\r\nContent-Type: " + b"text/html; a=" * N + b"\r\n\r\nx"),
    ("a.svg", SVG.format("<style>" + "/*" * N + "</style>").encode()), ("a.svg", SVG.format("<style>" + "@a" * N + "{</style>").encode()),
    ("a.svg", SVG.format("<style>" + "url(" * N + "</style>").encode()), ("a.svg", SVG.format('<rect style="' + "a" * 2 * N + '"/>').encode()),
    ("a.svg", _cadeia_de_usos(3000)), ("a.svg", b'<!DOCTYPE svg [<!ENTITY a "' + b"a" * 1000 + b'">' + b"".join(
        b'<!ENTITY %c "%s">' % (98 + i, b"&%c;" % (97 + i) * 10) for i in range(9)) + b"]><svg>&j;</svg>")],
    ids=["img", "img-src", "md-img", "md-link", "comentario", "etiqueta", "cdata", "estilo", "multipartes", "remetente", "tipo", "css-comentario", "css-arroba", "css-url",
         "css-longo", "cadeia-de-usos", "entidades"])
def test_entrada_feita_para_travar_termina_logo(nome, dados):
    """Aceita ou recusa, mas em segundos, e sem erro interno."""
    inicio = time.monotonic()
    try:
        entradas.preparar(nome, dados)
    except entradas.EntradaInvalida:
        pass
    assert time.monotonic() - inicio < 5


def test_css_que_tenta_escapar_da_limpeza_e_descartado():
    for css in ("@import/**/'http://x/a';", "@" + "a" * 5000 + " import 'http://x/a';", "@im\\70ort 'http://x/a';", "rect{fill:u\\72l(http://x/a)}", "rect{fill:url( 'http://x/a' )}",
                "rect{fill:url(http://x/a#b)}", "/* */@import url(http://x/a"):
        limpo = entradas.limpar_svg(SVG.format(f"<style>{css}</style><rect/>").encode()).decode()
        assert "http://x" not in limpo, css


def test_aninhamento_profundo_no_email_nao_derruba_a_conversao(contas):
    ana = contas["ana"]
    assert "Fundo" in _texto(ana, _enviar(ana, "a.eml", _email("<div>" * 20_000 + "Fundo")))


def test_nome_original_nao_vai_ao_nucleo_e_auditoria_registra(contas, estado, monkeypatch):
    vistos, original, ana = [], estado.stirling.chamar, contas["ana"]
    monkeypatch.setattr(estado.stirling, "chamar", lambda ep, arqs, *a, **k: vistos.append([x[1] for x in k["anexos"]]) or original(ep, arqs, *a, **k))
    r = _enviar(ana, "Cliente Sigiloso.cbz", _cbz(**{"Cliente Sigiloso 1.png": png(9, 9)}))
    assert r.status_code == 201 and "Sigiloso" not in str(vistos)
    with estado.banco.conexao() as c:
        a = c.execute("SELECT detalhe FROM auditoria WHERE acao = 'documento.converter' AND objeto_id = %s", (r.json()["id"],)).fetchone()
    assert a and a["detalhe"]["formato"] == "cbz" and "Sigiloso" not in str(a["detalhe"])


def test_exige_sessao_e_csrf(app, contas):
    from fastapi.testclient import TestClient

    arq = {"arquivo": ("a.html", b"<p>a</p>", "application/octet-stream")}
    assert TestClient(app).post("/api/v1/arquivos/de-documento", files=arq).status_code == 401
    assert contas["ana"].c.post("/api/v1/arquivos/de-documento", files=arq).status_code == 403
