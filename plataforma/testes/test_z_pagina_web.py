"""Página da web → PDF (PDF-36, ADR 70), contra um site sintético neste computador.

O que se prova: o coletor só fala com endereço público, resolvido e fixado por ele, inclusive a cada redirecionamento; os
limites param páginas feitas para travar; scripts não rodam; estilos e imagens vão embutidos; e a função nasce desligada."""

from __future__ import annotations

import gzip
import io
import socket
import threading
import time
import tracemalloc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pypdf import PdfReader

from autospdf import coletor, folhas_estilo
from imagem_png import png_solido

PUBLICO = "93.184.215.14"
PNG = png_solido(40, 20, (200, 30, 30))
PAGINA = """<!doctype html><html lang="pt-br"><head><meta charset="utf-8"><title>Notícia – decisão</title><base href="/materias/">
<link rel="stylesheet" href="/estilo.css"><style>.interno { font-weight: bold } nav { display: none }</style>
<script>document.body.innerHTML = "SCRIPT RODOU"</script></head>
<body onload="alert(1)"><nav>MENU DO SITE</nav><h1 class="titulo">Decisão do tribunal</h1><p class="interno">O acórdão foi publicado.</p>
<div class="aviso-cookies">ACEITE OS COOKIES</div><div class="so-tela">SO NA TELA</div>
<img src="/foto.png" alt="Foto"><img src="http://interno.teste/segredo.png" alt="Imagem interna"><img data-src="/foto.png" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="preguiçosa">
<a href="outra.html">Leia mais</a> <a href="javascript:alert(1)">perigo</a><iframe src="/quadro.html"></iframe><noscript>Texto sem script</noscript></body></html>"""
ESTILO = """@import url("/cores.css"); @charset "utf-8"; /* comentário { } */
.titulo { color: var(--marca); font-size: 2rem } .aviso-cookies { position: fixed; bottom: 0 }
@media print { .so-tela { display: none } } @media screen { .titulo { display: none } }
@media (min-width: 5000px) { .interno { display: none } }"""

QUEBRADA = """<title>Quebrada</title><link rel="stylesheet" href="http://[x"><style>@import "http://[y"; p { color: red }</style>
<p>Texto que tem de sair</p><img src="http://[z" alt="Foto sem endereco"><img srcset="," alt="Lista vazia"><picture><source srcset=" , "><img alt="Outra"></picture>"""
COBRE = """<title>Cobre</title><style>.a { margin: -90px 0 0 5px } .b { margin-top: -80px; margin-left: 4px } .c { font-size: 200px; line-height: 0 } .d { line-height: 1.5 }
.e { --m: -70px; margin-top: var(--m) } .f { line-height: 1px } .h { font: 190px/0 serif } .g { margin-top: 3px }</style>
<p class="a">um</p><p class="b">dois</p><p class="c">tres</p><p class="d">quatro</p><p class="e">cinco</p><p class="f">seis</p><p class="g">sete</p><p class="h">oito</p>"""


class Site(BaseHTTPRequestHandler):
    vistos: list[tuple[str, str, dict]] = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        Site.vistos.append((self.headers.get("Host", ""), self.path, dict(self.headers)))
        rotas = {"/": (200, "text/html", PAGINA.encode()), "/estilo.css": (200, "text/css", ESTILO.encode()),
                 "/cores.css": (200, "text/css", b":root { --marca: #0a5c2e }"), "/foto.png": (200, "image/png", PNG),
                 "/pdf": (200, "application/pdf", b"%PDF-1.4"), "/grande": (200, "text/html", b"<p>" + b"a" * 9_000_000),
                 "/bomba": (200, "text/html", gzip.compress(b"\0" * 60_000_000)), "/vazia": (200, "text/html", b"<div id=app></div><script src=/a.js></script>"),
                 "/quebrada": (200, "text/html", QUEBRADA.encode()), "/cobre": (200, "text/html", COBRE.encode()),
                 "/latin": (200, "text/html; charset=iso-8859-1", "<title>Ação</title><p>Petição e réu</p>".encode("latin-1"))}
        if self.path == "/para-interno":
            return self._desviar("http://interno.teste/admin")
        if self.path == "/para-metadados":
            return self._desviar("http://169.254.169.254/latest/meta-data/")
        if self.path == "/para-arquivo":
            return self._desviar("file:///etc/passwd")
        if self.path == "/volta":
            return self._desviar("/volta")
        if self.path == "/certo":
            return self._desviar("/")
        if self.path == "/lenta":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b"<p>x</p>")
                    self.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                pass
            return None
        status, tipo, corpo = rotas.get(self.path, (404, "text/html", b"nao"))
        self.send_response(status)
        self.send_header("Content-Type", tipo)
        if self.path == "/bomba":
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Set-Cookie", "rastreio=1")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        try:
            self.wfile.write(corpo)
        except OSError:
            pass
        return None

    def _desviar(self, para: str):
        self.send_response(302)
        self.send_header("Location", para)
        self.send_header("Content-Length", "0")
        self.end_headers()


@pytest.fixture(scope="module")
def site():
    s = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1]
    s.shutdown()


NOMES = {"site.teste": [PUBLICO], "interno.teste": ["10.0.0.5"], "misto.teste": [PUBLICO, "192.168.0.9"], "laco.teste": ["127.0.0.1"],
         "azure.teste": ["168.63.129.16"], "v6.teste": ["::1"], "mapeado.teste": ["::ffff:10.0.0.5"], "nat64.teste": ["64:ff9b::a00:5"], "seis4.teste": ["2002:a00:5::1"]}


def _resolver(host, porta, *a, **k):
    if host not in NOMES:
        raise socket.gaierror("desconhecido")
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, porta)) for ip in NOMES[host]]


def conectar_ao(porta_do_site: int):
    """O endereço público do site sintético cai no servidor local; qualquer outro destino seria erro do teste."""
    def conectar(ip, porta, prazo):
        assert ip == PUBLICO, f"tentou conectar em {ip}"
        return socket.create_connection(("127.0.0.1", porta_do_site), timeout=prazo)
    return conectar


@pytest.fixture()
def buscador(site):
    Site.vistos.clear()
    return lambda **k: coletor.Buscador(resolver=_resolver, conectar=conectar_ao(site), **k)


# ------------------------------------------------------------------ rede
@pytest.mark.parametrize("url,codigo", [
    ("ftp://site.teste/", "endereco_invalido"), ("file:///etc/passwd", "endereco_invalido"), ("site", "endereco_invalido"), ("", "endereco_invalido"),
    ("http://ana:segredo@site.teste/", "endereco_invalido"), ("http://site.teste:8080/", "endereco_recusado"), ("http://site.teste:22/", "endereco_recusado"),
    ("http://127.0.0.1/", "endereco_recusado"), ("http://[::1]/", "endereco_recusado"), ("http://2130706433/", "endereco_recusado"),
    ("http://0x7f.1/", "endereco_recusado"), ("http://169.254.169.254/latest/", "endereco_recusado"), ("http://interno.teste/", "endereco_recusado"),
    ("http://misto.teste/", "endereco_recusado"), ("http://laco.teste/", "endereco_recusado"), ("http://v6.teste/", "endereco_recusado"),
    ("http://mapeado.teste/", "endereco_recusado"), ("http://nat64.teste/", "endereco_recusado"), ("http://seis4.teste/", "endereco_recusado"),
    ("http://azure.teste/", "endereco_recusado"), ("http://nao-existe.teste/", "endereco_nao_encontrado"),
    ("http://site.teste/para-interno", "endereco_recusado"), ("http://site.teste/para-metadados", "endereco_recusado"),
    ("http://site.teste/para-arquivo", "endereco_invalido"), ("http://site.teste/volta", "redirecionamentos_demais"),
    ("http://site.teste/pdf", "nao_e_pagina"), ("http://site.teste/falta", "pagina_indisponivel"),
    ("http://site.teste/grande", "pagina_grande"), ("http://site.teste/bomba", "pagina_grande"),
])
def test_endereco_fora_da_regra_e_recusado(buscador, url, codigo):
    with pytest.raises(coletor.ColetaRecusada) as e:
        coletor.coletar(url, buscador())
    assert e.value.codigo == codigo, e.value.mensagem
    assert not any(h.startswith("interno") for h, _, _ in Site.vistos)


def test_site_lento_para_no_prazo(buscador):
    t = time.monotonic()
    with pytest.raises(coletor.ColetaRecusada) as e:
        coletor.coletar("http://site.teste/lenta", buscador(prazo_s=1.5))
    assert e.value.codigo == "tempo_excedido" and time.monotonic() - t < 5


# ------------------------------------------------------------------ montagem
def test_pagina_chega_completa_e_sem_nada_ativo(buscador):
    c = coletor.coletar("http://site.teste/certo", buscador())
    h = c.html
    assert c.titulo == "Notícia – decisão" and c.url == "http://site.teste/"
    assert "Decisão do tribunal" in h and "O acórdão foi publicado." in h and "Texto sem script" in h
    for fora in ("<script", "SCRIPT RODOU", "onload", "javascript:", "<iframe", "<style", "<link", "MENU DO SITE", "ACEITE OS COOKIES", "SO NA TELA"):
        assert fora not in h, fora
    assert "color:#0a5c2e" in h.replace(" ", "") and "font-size:32px" in h.replace(" ", "") and "font-weight:bold" in h.replace(" ", "")
    assert h.count("data:image/png;base64,") == 2 and "Imagem interna" in h                 # a interna virou o texto alternativo
    assert 'href="http://site.teste/materias/outra.html"' in h
    assert "http://site.teste/" in h and "Capturada em" in h                                  # de onde e quando
    assert any("imagem" in a for a in c.avisos)
    # um pedido por endereço, sem cookies, sem referência e com identificação neutra
    assert sorted(p for _, p, _ in Site.vistos) == ["/", "/certo", "/cores.css", "/estilo.css", "/foto.png"]
    assert not any("Cookie" in cab or "Referer" in cab or "Authorization" in cab for _, _, cab in Site.vistos)


def test_codificacao_e_pagina_montada_por_script(buscador):
    assert "Petição e réu" in coletor.coletar("http://site.teste/latin", buscador()).html
    c = coletor.coletar("http://site.teste/vazia", buscador())
    assert any("script" in a.lower() for a in c.avisos)


def test_endereco_quebrado_de_um_recurso_nao_derruba_a_pagina(buscador):
    c = coletor.coletar("http://site.teste/quebrada", buscador())
    assert "Texto que tem de sair" in c.html and "[imagem: Foto sem endereco]" in c.html and "color:red" in c.html
    assert any("imagem" in a for a in c.avisos) and any("estilos" in a for a in c.avisos)


def test_o_texto_da_pagina_nao_pode_subir_sobre_o_cabecalho(buscador):
    """O endereço e a data ficam no topo do PDF: a página capturada não pode cobri-los com outro texto."""
    h = coletor.coletar("http://site.teste/cobre", buscador()).html.replace(" ", "")
    assert "margin:-" not in h and "margin-top:-" not in h and "line-height:0" not in h and "line-height:1px" not in h and "/0" not in h
    assert "margin-left:4px" in h and "margin-top:3px" in h and "line-height:1.5" in h and "font-size:200px" in h and "font:190pxserif" in h


def test_limite_de_recursos(buscador, monkeypatch):
    monkeypatch.setattr(coletor, "MAX_RECURSOS", 1)
    c = coletor.coletar("http://site.teste/", buscador())
    assert len(Site.vistos) == 2 and "Decisão do tribunal" in c.html and c.avisos


# ------------------------------------------------------------------ folhas de estilo
def _estilos(css: str, corpo: str, prazo_s: float = folhas_estilo.PRAZO_S) -> dict[str, str]:
    from lxml import html as lh

    raiz = lh.document_fromstring(f"<html><body>{corpo}</body></html>")
    folhas_estilo.aplicar(raiz, [css], prazo_s)
    return {e.get("id"): (e.get("style") or "") for e in raiz.iter() if isinstance(e.tag, str) and e.get("id")}


def test_cascata_segue_especificidade_ordem_e_importancia():
    corpo = '<div class="a b" id="x" style="margin:1px"><p id="y" class="c">1</p><p id="z">2</p></div><p id="w">3</p>'
    r = _estilos("p{color:red} .c{color:blue} div p{color:green} #x{margin:9px;padding:2px} #x > p + p{color:black} p.c{font-weight:bold!important;font-weight:normal}"
                 " .a:hover p{color:pink} p::before{content:'x'} [id=w]{text-align:center} p:not(.c){font-style:italic} p:first-child{width:50px}", corpo)
    assert r["x"].replace(" ", "") == "padding:2px;margin:1px"
    assert "color:blue" in r["y"] and "font-weight:bold" in r["y"] and "width:50px" in r["y"] and "italic" not in r["y"]
    assert "color:black" in r["z"] and "italic" in r["z"] and "text-align:center" in r["w"] and "color:red" in r["w"]


@pytest.mark.parametrize("css", ["p{color:red", "}}}}{{{{", "@media{", "p{color:url(javascript:alert(1))}", "@import", "a" * 200_000, "{" * 100_000,
                                 "@media print{" * 5000, "p " * 60_000 + "{color:red}", ":not(" * 50_000, "/*" * 100_000, "p{" + "color:red;" * 60_000 + "}",
                                 '"' + '\\"' * 40_000])
def test_folha_quebrada_ou_feita_para_travar_nao_derruba(css):
    t = time.monotonic()
    r = _estilos(css, '<p id="y">1</p>')
    assert time.monotonic() - t < 3 and "url(" not in r["y"]


def test_medida_com_algarismos_demais_nao_trava():
    css = "p{" + "".join(f"{n}:{'1' * 299};" for n in ("width", "min-width", "max-width", "margin", "padding")) + "color:red}"
    t = time.monotonic()
    assert "color:red" in _estilos(css, "<p>a</p>" * 400 + '<p id="y">1</p>')["y"]
    assert time.monotonic() - t < 1.5


@pytest.mark.parametrize("css", ["@import a" + " " * 1_500 + "x" * 300 + ";", "@import" + " " * 100_000 + ";", "@import url(" + "a" * 100_000 + ";" + "@import 'b.css';"])
def test_importacao_feita_para_travar(css):
    t = time.monotonic()
    folhas_estilo.importacoes(css)
    assert time.monotonic() - t < 1


def test_importacoes_validas():
    css = """@charset "utf-8"; @import "a.css"; @import  url( 'b.css' ) print; @import url(c.css) screen; @IMPORT 'd.css' (min-width: 100px); p{color:red} @import "e.css";"""
    assert folhas_estilo.importacoes(css) == ["a.css", "b.css", "d.css"]


@pytest.mark.parametrize("css", [
    "#y{--a:ur;background:var(--a)l(http://exemplo.test/x.png)}", "#y{--a:url;background:var(--a)(http://exemplo.test/x.png)}",
    '#y{background:image-set("http://exemplo.test/x.png" 1x)}', '#y{background:-webkit-image-set("http://exemplo.test/x.png" 1x)}',
    '#y{--a:image-set;background:var(--a)("http://exemplo.test/x.png" 1x)}', '#y{background:src("http://exemplo.test/x.png")}',
])
def test_valor_que_busca_recurso_nunca_sai_da_folha(css):
    assert "exemplo.test" not in _estilos(css, '<p id="y">1</p>')["y"]


def test_estilo_em_linha_com_comentario_nao_esconde_endereco():
    assert "exemplo.test" not in _estilos("", '<p id="y" style="background:url/**/(http://exemplo.test/x.png)">1</p>')["y"]


def test_cores_e_variaveis_comuns_continuam_valendo():
    r = _estilos(":root{--c:12,34,56;--d:var(--c)} #y{color:rgb(var(--d));background-color:rgba(1,2,3,.5);border-color:var(--nada, hsl(10, 20%, 30%))}", '<p id="y">1</p>')["y"]
    assert "rgb(12,34,56)" in r and "rgba(1,2,3,.5)" in r and "hsl(10," in r


def test_variaveis_em_excesso_nao_enchem_a_memoria():
    css = "".join("*{" + ";".join(f"--v{i}x{j}:1" for j in range(200)) + "}" for i in range(10)) + "b{--cor:red;color:var(--cor)}"
    corpo = "".join('<p>x</p>' for _ in range(300)) + '<p><b id="y">x</b></p>'
    tracemalloc.start()
    try:
        r = _estilos(css, corpo, 60)
        assert tracemalloc.get_traced_memory()[1] < 8_000_000 and r["y"] == "color:red"
    finally:
        tracemalloc.stop()


def test_muitas_regras_e_muitos_elementos_respeitam_o_tempo():
    css = "".join(f".c{i} .d div div div p{{color:red}}" for i in range(4000)) + " div div div div div p{color:blue}"
    corpo = "<div>" * 60 + "".join(f'<p id="p{i}" class="c{i % 50}">x</p>' for i in range(4000)) + "</div>" * 60
    t = time.monotonic()
    _estilos(css, corpo)
    assert time.monotonic() - t < folhas_estilo.PRAZO_S + 3


# ------------------------------------------------------------------ rota da plataforma
@pytest.fixture()
def ligado(estado, buscador, monkeypatch):
    class Cliente:
        def coletar(self, url):
            return coletor.coletar(url, buscador())

    monkeypatch.setattr(estado, "coletor", Cliente())
    return estado


def test_desligada_por_padrao(contas):
    ana = contas["ana"]
    assert ana.get("/api/v1/eu").json()["recursos"]["pagina_web"] is False
    r = ana.post("/api/v1/arquivos/de-pagina", json={"url": "http://site.teste/"})
    assert r.status_code == 404 and r.json()["erro"]["codigo"] == "pagina_web_desligada"


def test_pagina_vira_pdf_em_meus_arquivos(contas, ligado):
    ana = contas["ana"]
    assert ana.get("/api/v1/eu").json()["recursos"]["pagina_web"] is True
    r = ana.post("/api/v1/arquivos/de-pagina", json={"url": "http://site.teste/", "pasta": "/Pesquisa"})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["nome"] == "Notícia – decisão.pdf" and d["pasta"] == "/Pesquisa" and d["avisos"]
    pdf = PdfReader(io.BytesIO(ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content))
    texto = " ".join(" ".join(p.extract_text().split()) for p in pdf.pages)
    assert "Decisão do tribunal" in texto and "http://site.teste/" in texto and "SCRIPT" not in texto and "COOKIES" not in texto
    assert sum(len(p.images) for p in pdf.pages) >= 1
    with ligado.banco.conexao() as c:
        a = c.execute("SELECT * FROM auditoria WHERE acao = 'documento.converter_pagina' ORDER BY id DESC LIMIT 1").fetchone()
    assert a["detalhe"]["host"] == "site.teste" and "decis" not in str(a["detalhe"]).lower()


def test_recusas_da_rota(contas, ligado):
    ana = contas["ana"]
    r = ana.post("/api/v1/arquivos/de-pagina", json={"url": "http://interno.teste/"})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "endereco_recusado"
    assert ana.post("/api/v1/arquivos/de-pagina", json={"url": "x" * 3000}).status_code == 422
    assert ana.post("/api/v1/arquivos/de-pagina", json={"url": "nao-existe.teste/x"}).json()["erro"]["codigo"] == "endereco_nao_encontrado"  # sem o https://


def test_servico_exige_o_segredo_e_devolve_a_pagina(buscador, monkeypatch):
    monkeypatch.setenv("AUTOSPDF_COLETOR_TOKEN", "segredo-de-teste-com-mais-de-24")
    s = coletor.criar_servidor(0, "127.0.0.1", buscador=buscador)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{s.server_address[1]}"
    try:
        c = coletor.ClienteColetor(url, "segredo-de-teste-com-mais-de-24").coletar("http://site.teste/")
        assert c.titulo == "Notícia – decisão" and "Decisão do tribunal" in c.html and c.avisos
        with pytest.raises(coletor.ColetaRecusada) as e:
            coletor.ClienteColetor(url, "segredo-de-teste-com-mais-de-24").coletar("http://interno.teste/")
        assert e.value.codigo == "endereco_recusado"
        with pytest.raises(coletor.ColetaRecusada) as e:
            coletor.ClienteColetor(url, "errado").coletar("http://site.teste/")
        assert e.value.codigo == "coletor_indisponivel"
    finally:
        s.shutdown()

@pytest.mark.parametrize("ordem, esperado", [
    (["2606:4700::1", "2606:4700::2", "2606:4700::3", "2606:4700::4", "1.1.1.1", "1.0.0.1"], ["2606:4700::1", "1.1.1.1", "2606:4700::2", "1.0.0.1"]),
    (["1.1.1.1", "1.0.0.1", "2606:4700::1"], ["1.1.1.1", "2606:4700::1", "1.0.0.1"]),       # máquina sem IPv6: o sistema põe o IPv4 na frente
    (["1.1.1.1"], ["1.1.1.1"])])
def test_enderecos_na_ordem_do_sistema_sem_uma_familia_esconder_a_outra(ordem, esperado):
    """Forçar IPv4 fazia a máquina sair por um endereço que o navegador dela não usa, e há site que recusa um e aceita o outro."""
    b = coletor.Buscador(resolver=lambda host, porta, **k: [(0, 0, 0, "", (ip, porta)) for ip in ordem])
    assert b._enderecos("fonte.teste", 443) == esperado
