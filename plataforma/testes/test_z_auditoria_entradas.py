"""Correções da auditoria de segurança nas entradas (HTML, Markdown, e-mail e SVG): tempo e memória com arquivos feitos para
travar, sem afrouxar a limpeza. Só funções puras: sem servidor, banco ou rede."""

from __future__ import annotations

import base64
import subprocess
import sys
from pathlib import Path

import pytest

from autospdf import entradas
from imagem_png import png

SVG = '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="400" height="200">{}</svg>'
CABECALHO = b"From: a@exemplo.com.br\r\nSubject: s\r\n"


def _email(corpo: str, tipo: str = "text/html; charset=utf-8", partes: bytes = b"") -> bytes:
    return (CABECALHO + b'Content-Type: multipart/related; boundary="b"\r\n\r\n--b\r\nContent-Type: ' + tipo.encode() + b"\r\n\r\n" + corpo.encode()
            + b"\r\n" + partes + b"--b--\r\n")


def _imagem(cid: str, dados: bytes) -> bytes:
    return (f"--b\r\nContent-Type: image/png\r\nContent-ID: <{cid}>\r\nContent-Transfer-Encoding: base64\r\n\r\n".encode() + base64.encodebytes(dados))


def _corpo(dados: bytes) -> str:
    pagina = entradas.preparar("a.eml", dados).arquivos[0][1].decode("utf-8")
    return pagina[pagina.index("<hr><div>") + 9:pagina.rindex("</div>")]


# ---------------------------------------------------------------------------- a limpeza continua a mesma
@pytest.mark.parametrize("html, fora", [
    ('<img src="http://x/a">', True), ("<IMG\nSRC\t=\r\n http://x/a>", True), ("<img src='  http://x/a'>", True), ('<img src = "\n//x/a">', True),
    ("<img src=a.png", True), ('<image xlink:href="http://x/a"/>', True), ("<iframe srcset=x>", True), ("<object data=x>", True), ('<link href=" x">', True),
    ('<img src="data:image/png;base64,AA">', False), ("<img src=' \n DATA:x'>", False), ('<image href=" #a"/>', False), ("<img src = cid:a>", False),
    ('<img src="">', False), ("<img src=   >", False), ("<img src", False), ("<p src=http://x>", False), ("<img src=' ' alt=x>", False)])
def test_pedido_de_fora_continua_reconhecido(html, fora):
    for nome in ("a.html", "a.md"):
        assert bool(entradas.preparar(nome, html.encode()).avisos) is fora


@pytest.mark.parametrize("valor, fica", [
    ("url(#a)", "url(#a)"), ("URL ( #a )", "URL ( #a )"), ("url('#a')", "url('#a')"), ("url(' #a ')", "url(' #a ')"), ("url(&#10;#a&#9;)", "url(&#10;#a&#09;)"),
    ("url(#a) red", "url(#a) red"), ("url(#a", "url(#a"), ("url(#b)", "none"), ("url(#a) url( #b )", "url(#a) none"), ("url(#url(#a)", "none"), ("url(#url( #a )", "url(#url( #a )"), ("url(#url( #b )", "url(#none"), ("url(#x_url ('#b')", "url(#x_none"), ("url(#b x url(#b)", "url(#b x none"),
    ("url( '#a')", None), ("url(http://x/a)", None), ("uRl\n(\n'http://x/a#a')", None), ("url(&#32;http://x#a", None), ("url(", None), ("url( )", None),
    ("url(&#x22;&#x22;#a)", None), ("url(#a) url(//x)", None), ("u\\72l(#a) url(#a)", None)])
def test_url_no_atributo_do_svg(valor, fica):
    limpo = entradas.limpar_svg(SVG.format(f'<g id="a"/><rect fill="{valor}"/>').encode()).decode()
    assert limpo.endswith((f'<rect fill="{fica}" />' if fica else "<rect />") + "</svg>"), limpo


@pytest.mark.parametrize("css, limpo", [
    ("a{fill:url( http://x/a )}", "a{fill:none}"), ("a{fill:URL\n(\t'http://x/a#b')}", "a{fill:none}"), ("a{fill:url( '#a')}", "a{fill:none}"), ("a{fill:url(http://x", "a{fill:none"),
    ("a{fill:url('#a')}", "a{fill:url('#a')}"), ("@import 'http://x';b{}", " b{}"), ("@IMPORT url(http://x);b{}", " b{}"), ("@media x{a{fill:url(http://x)}}b{}", " b{}"),
    ("@im\\70ort 'http://x';", " "), ("a{fill:u\\72l(http://x)}", ""), ("/* */@import url(http://x", "  "), ("a{}@{", "")])
def test_css_do_svg(css, limpo):
    assert entradas._css_limpo(css) == limpo


@pytest.mark.parametrize("medida, pontos", [("10mm", "28.346"), (" 1.5 in ", "108.000"), ("\n.5\tcm\n", "14.173"), ("96", "72.000"), ("96 px", "72.000"), ("7.", "5.250"),
                                             ("10 mm x", "595.300"), ("10%", "595.300"), ("1 2", "595.300"), ("-5", "595.300"), ("", "595.300")])
def test_medida_do_svg(medida, pontos):
    assert f' width="{pontos}"' in entradas.limpar_svg(f'<svg xmlns="http://www.w3.org/2000/svg" width="{medida}"/>'.encode()).decode()


def test_svg_perde_elementos_mas_mantem_o_texto_em_volta():
    dentro = ('<text>a<set/>b<rect onclick="x()"/>c<script>alert(1)</script>d<x:y xmlns:x="urn:x">fora</x:y>e<image href="http://x/a"/>f<use href="#sumiu"/>g'
              '<use xlink:href=" javascript:x"/>h</text>')
    assert '<text>ab<rect />cdefgh</text></svg>' in entradas.limpar_svg(SVG.format(dentro).encode()).decode()


def test_corpo_do_email_continua_limpo():
    sujo = ('<script>x</script><p onclick=x style="color:red;background:url(http://x);position:fixed">a<b>b</p><IMG SRC = "http://x/a" alt="&lt;logo&gt;"><a href="javascript:x">c</a>'
            '<a HREF=\' https://x/?a=1&amp;b \'>d</a><iframe src=x></iframe>&lt;script&gt;<img src="cid:p" width=9 onerror=x><!-- <b> --><td>e<img src="data:text/html,x">é')
    limpo = ('<p style="color:red">a<b>b</b></p><i>[imagem: &lt;logo&gt;]</i><a>c</a><a href="https://x/?a=1&amp;b">d</a>&lt;script&gt;'
             '<img src="data:image/png;base64,{}" width="9"><td>eé</td>')
    imagem = png(3, 3)
    assert _corpo(_email(sujo, partes=_imagem("p", imagem))) == limpo.format(base64.b64encode(imagem).decode())


def test_corpo_de_texto_mantem_linhas_e_recuo():
    assert _corpo(_email("a\r\n  <b>\r\n\tç & d\r\n", "text/plain; charset=utf-8")) == "<p>a<br>&nbsp;&nbsp;&lt;b&gt;<br>&nbsp;&nbsp;&nbsp;&nbsp;ç &amp; d<br></p>"


# ---------------------------------------------------------------------------- tempo
# O `re` não solta o interpretador enquanto procura: só um processo à parte pode ser interrompido.
DEMORADOS = {
    "html-espacos": ("a.html", '"<img src=" + " " * N + ">"'),
    "md-espacos": ("a.md", '"<img src=" + " " * N + ">"'),
    "html-charset": ("a.html", '"<meta " * 300 + "charset=" + " " * 2200 + ">"'),
    "svg-url": ("a.svg", 'SVG % (\'<rect fill="url(\' + " " * N + \'#a)"/>\')'),
    "svg-url-css": ("a.svg", 'SVG % ("<style>a{fill:url(" + " " * N + "#a)}</style>")'),
    "svg-medida": ("a.svg", '(SVG % "").replace(\'width="4\', \'width="4\' + " " * N + "x")'),
    "svg-referencia-sem-fim": ("a.svg", 'SVG % (\'<rect fill="url(#a\' + " " * N + \'x"/>\')'),
    "svg-referencias-emendadas": ("a.svg", 'SVG % (\'<rect fill="\' + "url(#" * N + \'"/>\')'),
    "svg-retirados": ("a.svg", 'SVG % ("<set/>" * (N // 2))'),
    "svg-usos-quebrados": ("a.svg", 'SVG % (\'<use href="#x"/>\' * (N // 2))'),
    "html-punycode": ("a.html", '"<meta charset=punycode>-" + "b" * 8 * N'),
    "eml-punycode": ("a.eml", '"From: a@b.br\\nContent-Type: text/html; charset=punycode\\n\\n-" + "b" * 8 * N'),
    "eml-tipo-dobrado-com-cr": ("a.eml", '"From: a@b.br\\nContent-Type: text/html;" + "\\r a=b;" * N + "\\n\\nx"'),
    "eml-tipos-longos": ("a.eml", '"From: a@b.br\\nContent-Type: multipart/mixed; boundary=b\\n\\n" + ("--b\\nContent-Type: text/plain; " + "a=b; " * 3900 + "\\n\\nx\\n") * 20'),
    "eml-anexado-com-cabecalho-longo": ("a.eml", '"From: a@b.br\\nContent-Type: multipart/mixed; boundary=b\\n\\n--b\\nContent-Type: message/rfc822\\n\\nX-A: " + "a " * N + "\\n\\nx\\n--b--\\n"'),
}


@pytest.mark.parametrize("caso", DEMORADOS)
def test_arquivo_feito_para_travar_termina_logo(caso):
    nome, dados = DEMORADOS[caso]
    programa = ("from autospdf import entradas\nN = 100_000\n"
                "SVG = '<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"4\" height=\"4\">%s</svg>'\n"
                f"dados = ({dados}).encode()\nprint('pronto', flush=True)\n"
                f"try:\n    entradas.preparar({nome!r}, dados)\nexcept entradas.EntradaInvalida:\n    pass\nprint('fim')\n")
    with subprocess.Popen([sys.executable, "-c", programa], cwd=Path(entradas.__file__).parents[1], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True) as p:
        comecou = p.stdout.readline().strip()   # o prazo conta daqui: carregar o Python já passou de 14 s numa máquina com o disco ocupado
        try:
            saida, erro = p.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            p.kill()
            pytest.fail("a leitura não terminou em 15 segundos")
    assert [comecou, *saida.split()] == ["pronto", "fim"], erro


# ---------------------------------------------------------------------------- memória
def test_imagem_do_email_repetida_tem_limite(monkeypatch):
    imagem = png(30, 30)
    repetida = _email('<img src="cid:p">' * 200, partes=_imagem("p", imagem))
    assert _corpo(repetida).count("<img ") == 200
    monkeypatch.setattr(entradas, "MAX_HTML_EMAIL", 50 * len(imagem), raising=False)
    with pytest.raises(entradas.EntradaInvalida, match="grande demais"):
        entradas.preparar("a.eml", repetida)


@pytest.mark.parametrize("tipo, corpo", [("text/plain", "\t" * 1000), ("text/plain", "'\n" * 1000), ("text/html", "'" * 1000), ("text/html", "<br>" * 1000)])
def test_corpo_que_cresce_ao_ser_montado_tem_limite(monkeypatch, tipo, corpo):
    dados = _email(corpo, tipo)
    entradas.preparar("a.eml", dados)
    monkeypatch.setattr(entradas, "MAX_HTML_EMAIL", 3000, raising=False)
    with pytest.raises(entradas.EntradaInvalida, match="grande demais"):
        entradas.preparar("a.eml", dados)


@pytest.mark.parametrize("tipo", ["text/plain", "text/html"])
def test_trecho_de_texto_do_email_tem_limite(monkeypatch, tipo):
    monkeypatch.setattr(entradas, "MAX_TEXTO_EMAIL", 1000, raising=False)
    entradas.preparar("a.eml", _email("a" * 900, tipo))
    with pytest.raises(entradas.EntradaInvalida, match="texto demais"):
        entradas.preparar("a.eml", _email("a" * 1100, tipo))


@pytest.mark.parametrize("declaracao", ['boundary="b"', "BOUNDARY=b", "boundary*=utf-8''b", "boundary*0=b"])
def test_partes_do_email_sao_contadas_e_nao_os_separadores_declarados(monkeypatch, declaracao):
    monkeypatch.setattr(entradas, "MAX_PARTES_EMAIL", 20)

    def mensagem(n: int) -> bytes:  # a própria mensagem conta como uma parte
        return CABECALHO + f"Content-Type: multipart/mixed; {declaracao}\r\n\r\n".encode() + b"--b\r\n\r\nx\r\n" * n + b"--b--\r\n"

    entradas.preparar("a.eml", mensagem(19))
    with pytest.raises(entradas.EntradaInvalida, match="partes demais"):
        entradas.preparar("a.eml", mensagem(20))


@pytest.mark.parametrize("dentro", ["<set/>" * 100, "<metadata>" + "<a/>" * 100 + "</metadata>", '<x:a xmlns:x="urn:x"/>' * 100, "<style>" + "<a/>" * 100 + "</style>", "<g/>" * 100])
def test_elementos_do_svg_sao_contados_antes_de_montar_a_arvore(monkeypatch, dentro):
    dados = SVG.format(dentro).encode()
    entradas.limpar_svg(dados)
    monkeypatch.setattr(entradas, "MAX_ELEMENTOS", 100)
    monkeypatch.setattr(entradas.ET, "fromstring", lambda *a: pytest.fail("a árvore foi montada"))
    with pytest.raises(entradas.EntradaInvalida, match="elementos demais"):
        entradas.limpar_svg(dados)


def test_niveis_do_svg_contam_no_que_sera_retirado():
    entradas.limpar_svg(SVG.format("<g>" * 199 + "</g>" * 199).encode())
    for tag in ("g", "metadata"):
        with pytest.raises(entradas.EntradaInvalida, match="níveis demais"):
            entradas.limpar_svg(SVG.format(f"<{tag}>" * 200 + f"</{tag}>" * 200).encode())


# ---------------------------------------------------------------------------- codificação declarada
@pytest.mark.parametrize("nome, dados, texto", [
    ("windows-1252", b"A\xe7\xe3o \x80", "Ação €"), ("ISO-8859-1", b"A\xe7\xe3o", "Ação"), ("windows-1251", b"\xcf\xf0", "Пр"), ("koi8-r", b"\xf0\xd2", "Пр"),
    ("shift_jis", b"\x83e\x83X", "テス"), ("gb2312", b"\xd6\xd0", "中"), ("big5", b"\xa4\xa4", "中"), ("euc-kr", b"\xc7\xd1", "한"), ("iso-2022-jp", b"\x1b$B%F\x1b(B", "テ"),
    ("utf-7", b"+AOc-", "ç"), ("UTF8", "ação".encode(), "ação"),
    # fora da lista: como a codificação que não existe, UTF-8 e depois Windows-1252
    ("punycode", b"abc-", "abc-"), ("idna", b"xn--4ca", "xn--4ca"), ("unicode_escape", b"\\x3cscript\\x3e", "\\x3cscript\\x3e"), ("raw_unicode_escape", b"\\u003cb", "\\u003cb"),
    ("cp037", b"abc", "abc"), ("rot13", b"abc", "abc"), ("inexistente", b"A\xe7\xe3o", "Ação"), ("x" * 5000, b"abc", "abc")])
def test_codificacao_declarada(nome, dados, texto):
    html = entradas.preparar("a.html", f'<meta charset = " {nome}">'.encode() + b"|" + dados).arquivos[0][1].decode("utf-8-sig")
    assert html.partition("|")[2] == texto
    assert _corpo(CABECALHO + f"Content-Type: text/plain; charset={nome}\r\n\r\n".encode() + dados) == f"<p>{entradas.escape(texto)}</p>"


@pytest.mark.parametrize("corpo", ["a&#" + "1" * 5000 + ";b", '<b title="&#' + "1" * 5000 + ';">ab</b>'])
def test_entidade_com_milhares_de_digitos_nao_vira_erro_interno(corpo):
    """O Python recusa converter números com mais de 4.300 dígitos; o e-mail continua sendo lido."""
    texto = _corpo(_email(corpo))
    assert "a" in texto and "b" in texto and "1111" not in texto
