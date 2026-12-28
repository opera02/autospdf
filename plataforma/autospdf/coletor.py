"""Página da web → HTML completo num arquivo só (PDF-36, ADR 70).

É o único programa da instalação que abre endereços escritos por quem usa, e por isso roda separado: serviço próprio, sem banco,
volumes nem segredos dos outros, numa rede que só ele tem com saída para a internet. Recebe um endereço e devolve a página com
os estilos resolvidos em cada elemento e as imagens embutidas; o conversor, que continua sem rede, faz o PDF.

Defesas: só http/https nas portas padrão; o nome é resolvido aqui, todos os endereços dele têm de ser públicos e a conexão vai
para o endereço conferido (não há segunda consulta de DNS); cada redirecionamento passa pela mesma conferência; não se mandam
cookies, credenciais nem a página de origem; há limite de tamanho (já descompactado), de quantidade e de tempo. Scripts não rodam.
"""
from __future__ import annotations

import base64
import concurrent.futures
import datetime as dt
import hmac
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import struct
import sys
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import zip_longest
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

import certifi
import httpx
from lxml import etree
from lxml import html as lh

from . import entradas, folhas_estilo, imagens, observabilidade, office
from .desenhos import BRASILIA

MAX_URL = 2000
MAX_PAGINA = 5 * 1024 * 1024
MAX_FOLHA = 2 * 1024 * 1024
MAX_IMAGEM = 8 * 1024 * 1024
MAX_TOTAL = 30 * 1024 * 1024
MAX_RECURSOS = 80
MAX_REDIRECIONAMENTOS = 5
MAX_ELEMENTOS = 100_000
PRAZO_S = 45.0
ESPERA_S = 10.0           # por conexão e por leitura
LARGURA_UTIL_PX = 700     # A4 com as margens do conversor
AGENTE = "Mozilla/5.0 (compatible; AutosPDF)"
MAX_RESPOSTA = 80 * 1024 * 1024

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_PUBLICO_V6 = ipaddress.ip_network("2000::/3")
_DA_NUVEM = ipaddress.ip_address("168.63.129.16")     # serviço interno do Azure num endereço que parece público
_NOME_HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
_CHARSET = re.compile(r"charset\s*=\s*[\"']?([-\w]{2,30})", re.I)


class ColetaRecusada(Exception):
    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem = codigo, mensagem


@dataclass(frozen=True)
class Pagina:
    html: str
    titulo: str
    url: str
    avisos: tuple[str, ...]


@dataclass(frozen=True)
class Resposta:
    url: str
    tipo: str
    codificacao: str
    dados: bytes


# ------------------------------------------------------------------ rede
def _embutido(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """O IPv4 que um IPv6 de transição carrega: quem o recebe acaba falando com aquele IPv4."""
    if ip.ipv4_mapped:
        return ip.ipv4_mapped
    if ip.sixtofour:
        return ip.sixtofour
    return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF) if ip in _NAT64 else None


def endereco_publico(texto: str) -> bool:
    try:
        ip = ipaddress.ip_address(texto.partition("%")[0])
    except ValueError:
        return False
    if ip.version == 6:
        if (v4 := _embutido(ip)) is not None:
            return endereco_publico(str(v4))
        if ip not in _PUBLICO_V6 or ip.teredo:
            return False
    return ip != _DA_NUVEM and ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or ip.is_private or ip.is_unspecified)


def conferir_url(url: str) -> tuple[str, str, int, str]:
    """(esquema, host em ASCII, porta, caminho com consulta). Só o que um navegador abriria como página pública."""
    invalido = ColetaRecusada("endereco_invalido", "Informe um endereço completo, como https://www.exemplo.com.br/pagina.")
    if not isinstance(url, str) or not 8 <= len(url) <= MAX_URL or any(ord(c) < 33 or c == "\\" or ord(c) == 127 for c in url):
        raise invalido
    try:
        u = urlsplit(url)
        porta = u.port
        host = (u.hostname or "").rstrip(".")
    except ValueError:
        raise invalido from None
    if u.scheme not in ("http", "https") or not host:
        raise invalido
    if u.username is not None or u.password is not None:
        raise ColetaRecusada("endereco_invalido", "O endereço não pode levar usuário nem senha.")
    padrao = 443 if u.scheme == "https" else 80
    if porta not in (None, padrao):
        raise ColetaRecusada("endereco_recusado", "Só são aceitos endereços nas portas padrão da web.")
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise invalido from None
    if not _NOME_HOST.fullmatch(host):   # números de IP em qualquer grafia e nomes sem ponto são da rede interna, não de sites
        raise ColetaRecusada("endereco_recusado", "Só são aceitos sites públicos, pelo nome. Endereços numéricos e da rede interna são recusados.")
    caminho = quote(u.path or "/", safe="/%:@!$&'()*+,;=~-._") + (f"?{quote(u.query, safe='/%:@!$&()*+,;=~-._?[]|')}" if u.query else "")
    return u.scheme, host, padrao, caminho


def _conectar(ip: str, porta: int, prazo: float) -> socket.socket:
    return socket.create_connection((ip, porta), timeout=prazo)


class Buscador:
    """As buscas de uma página: divide entre elas o tempo, a quantidade de bytes e o que já foi baixado."""

    def __init__(self, *, resolver: Callable = socket.getaddrinfo, conectar: Callable = _conectar, prazo_s: float = PRAZO_S) -> None:
        self.resolver, self.conectar = resolver, conectar
        self.fim, self.sobra = time.monotonic() + prazo_s, MAX_TOTAL
        self._trava, self._tls = threading.Lock(), None

    def restante(self) -> float:
        r = self.fim - time.monotonic()
        if r <= 0:
            raise ColetaRecusada("tempo_excedido", "O site demorou demais para responder. Tente de novo mais tarde.")
        return r

    def _enderecos(self, host: str, porta: int) -> list[str]:
        try:
            achados = self.resolver(host, porta, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            raise ColetaRecusada("endereco_nao_encontrado", "O site não foi encontrado. Confira o endereço.") from None
        ips = list(dict.fromkeys(a[4][0] for a in achados))
        if not ips or not all(endereco_publico(ip) for ip in ips):
            raise ColetaRecusada("endereco_recusado", "Este endereço aponta para uma rede interna e não pode ser aberto.")
        # Na ordem do sistema, que põe na frente o que a máquina alcança (num contêiner sem IPv6, o IPv4). As famílias se alternam para
        # que os endereços de uma, que podem ser muitos, não escondam os da outra.
        iguais, outros = ([ip for ip in ips if ((":" in ip) == (":" in ips[0])) is igual] for igual in (True, False))
        return [ip for par in zip_longest(iguais, outros) for ip in par if ip][:4]

    def _abrir(self, esquema: str, host: str, porta: int) -> socket.socket:
        for ip in self._enderecos(host, porta):
            try:
                s = self.conectar(ip, porta, min(ESPERA_S, self.restante()))
            except OSError:
                continue
            if esquema == "http":
                return s
            try:
                with self._trava:
                    self._tls = self._tls or ssl.create_default_context(cafile=certifi.where())
                return self._tls.wrap_socket(s, server_hostname=host)
            except ssl.SSLCertVerificationError:
                s.close()
                raise ColetaRecusada("certificado_invalido", "O certificado de segurança do site não é válido. A página não foi aberta.") from None
            except OSError:
                s.close()
        raise ColetaRecusada("pagina_indisponivel", "Não foi possível conectar ao site.")

    def buscar(self, url: str, aceita: str, maximo: int) -> Resposta:
        for _ in range(MAX_REDIRECIONAMENTOS + 1):
            esquema, host, porta, caminho = conferir_url(url)
            s = self._abrir(esquema, host, porta)
            estourou = threading.Event()

            def derrubar(s=s, estourou=estourou) -> None:   # quem manda um byte de cada vez não segura a leitura além do prazo
                estourou.set()
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            relogio = threading.Timer(max(0.05, self.fim - time.monotonic()), derrubar)
            relogio.daemon = True
            relogio.start()
            try:
                s.settimeout(ESPERA_S)
                r = self._pedir(s, host, caminho, aceita)
                if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                    url = urljoin(f"{esquema}://{host}{caminho}", r.getheader("Location").strip()).partition("#")[0]
                    continue
                if r.status != 200:
                    raise ColetaRecusada("pagina_indisponivel", f"O site respondeu com o código {r.status} em vez da página.")
                tipo = (r.getheader("Content-Type") or "")[:200]
                m = _CHARSET.search(tipo)
                dados = self._ler(r, maximo)
                if estourou.is_set():
                    self.restante()
                return Resposta(f"{esquema}://{host}{caminho}", tipo.partition(";")[0].strip().lower(), m.group(1) if m else "", dados)
            except ColetaRecusada:
                if estourou.is_set():
                    self.restante()
                raise
            except (OSError, http.client.HTTPException, zlib.error, ValueError):
                self.restante()
                raise ColetaRecusada("pagina_indisponivel", "A conexão com o site falhou no meio do caminho.") from None
            finally:
                relogio.cancel()
                s.close()
        raise ColetaRecusada("redirecionamentos_demais", "O site redireciona sem parar. A página não foi aberta.")

    @staticmethod
    def _pedir(s: socket.socket, host: str, caminho: str, aceita: str) -> http.client.HTTPResponse:
        c = http.client.HTTPConnection(host)
        c.sock = s
        c.putrequest("GET", caminho, skip_host=True, skip_accept_encoding=True)
        for nome, valor in (("Host", host), ("User-Agent", AGENTE), ("Accept", aceita), ("Accept-Language", "pt-BR,pt;q=0.9,en;q=0.5"),
                            ("Accept-Encoding", "gzip"), ("Connection", "close")):
            c.putheader(nome, valor)
        c.endheaders()
        return c.getresponse()

    def _ler(self, r: http.client.HTTPResponse, maximo: int) -> bytes:
        grande = ColetaRecusada("pagina_grande", "A página é grande demais para ser convertida.")
        codificacao = (r.getheader("Content-Encoding") or "identity").strip().lower()
        if codificacao not in ("identity", "gzip", "x-gzip", "deflate"):
            raise ColetaRecusada("pagina_indisponivel", "O site respondeu num formato que não é aceito.")
        abrir = None if codificacao == "identity" else zlib.decompressobj(15 if codificacao == "deflate" else 31)
        partes, bruto, total = [], 0, 0
        while bloco := r.read1(65536):
            bruto += len(bloco)
            if abrir:
                bloco = abrir.decompress(bloco, maximo - total + 1)
            total += len(bloco)
            if max(bruto, total) > maximo:
                raise grande
            partes.append(bloco)
            self.restante()
        if r.length or bruto and abrir and not abrir.eof:      # faltou um pedaço
            raise http.client.IncompleteRead(b"", r.length)
        with self._trava:
            self.sobra -= total
            if self.sobra < 0:
                raise grande
        return b"".join(partes)


# ------------------------------------------------------------------ montagem
_FORA = ("script", "style", "link", "meta", "base", "title", "head", "iframe", "frame", "frameset", "object", "embed", "applet", "param", "template", "svg", "math",
         "canvas", "audio", "video", "source", "track", "map", "area", "input", "button", "select", "textarea", "progress", "meter", "dialog", "portal")
_FICAM = frozenset("""p br div span b strong i em u s strike del ins mark h1 h2 h3 h4 h5 h6 ul ol li dl dt dd table caption colgroup col thead tbody tfoot tr td th
blockquote q cite pre code kbd samp hr a img font center small big sub sup section article main header footer aside nav figure figcaption address
abbr time""".split())
_ATRIBUTOS = {"colspan": r"\d{1,3}", "rowspan": r"\d{1,3}", "align": r"[a-zA-Z]{1,10}", "valign": r"[a-zA-Z]{1,10}", "width": r"\d{1,5}%?",
              "height": r"\d{1,5}%?", "bgcolor": r"#?\w{1,20}", "color": r"#?\w{1,20}", "border": r"\d{1,2}", "start": r"\d{1,6}"}
_CLARAS = frozenset("white snow ivory whitesmoke ghostwhite floralwhite azure mintcream honeydew aliceblue seashell lightyellow lightcyan".split())


def _imagem(dados: bytes) -> str:
    """O tipo real da imagem, ou "" se não for uma das aceitas ou se tiver pixels demais para abrir com segurança."""
    try:
        if dados[:6] in (b"GIF87a", b"GIF89a"):
            tipo, (w, h) = "image/gif", struct.unpack("<HH", dados[6:10])
        elif dados[:2] == b"BM" and len(dados) > 26:
            tipo, (w, h) = "image/bmp", struct.unpack("<ii", dados[18:26])
        elif dados[:4] == b"RIFF" and dados[8:12] == b"WEBP":
            tipo, trecho = "image/webp", dados[12:16]
            if trecho == b"VP8X":
                w, h = int.from_bytes(dados[24:27], "little") + 1, int.from_bytes(dados[27:30], "little") + 1
            elif trecho == b"VP8L":
                n = int.from_bytes(dados[21:25], "little")
                w, h = (n & 0x3FFF) + 1, ((n >> 14) & 0x3FFF) + 1
            else:
                w, h = (x & 0x3FFF for x in struct.unpack("<HH", dados[26:30]))
        else:
            i = imagens.ler(dados, max_bytes=MAX_IMAGEM, max_lado=12_000, max_pixels=40_000_000)
            return i.tipo
    except (struct.error, ValueError):
        return ""
    return tipo if 1 <= w <= 12_000 and 1 <= abs(h) <= 12_000 and w * abs(h) <= 40_000_000 else ""


def _texto(r: Resposta) -> str:
    if r.codificacao and not r.dados.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
        try:
            return entradas._decodificar(r.dados, r.codificacao)
        except (LookupError, UnicodeError, ValueError):
            pass
    try:
        return entradas._texto_html(r.dados)
    except (entradas.EntradaInvalida, office.OfficeInvalido, UnicodeError):
        raise ColetaRecusada("nao_e_pagina", "O endereço não devolveu uma página da web.") from None


def _unir(base: str, endereco: str) -> str:
    """O endereço completo, ou "" quando não dá para lê-lo: um recurso com endereço quebrado não derruba a página."""
    try:
        return urljoin(base, endereco.strip())
    except ValueError:
        return ""


def _primeira(srcset: str) -> str:
    return next(iter(srcset.split(",")[0].split()), "")


def _origem_da_imagem(img) -> str:
    """O endereço real da imagem: os sites guardam em data-src o que só carregam ao rolar a página."""
    src = (img.get("src") or "").strip()
    if src and not src.lower().startswith("data:"):
        return src
    for nome in ("data-src", "data-original", "data-lazy-src", "data-srcset", "srcset"):
        if v := (img.get(nome) or "").strip():
            return _primeira(v) if "srcset" in nome else v
    pai = img.getparent()
    if pai is not None and pai.tag == "picture":
        for s in pai.iter("source"):
            if v := (s.get("srcset") or "").strip():
                return _primeira(v)
    return src


def _clara(cor: str) -> bool | None:
    """A cor é clara? None quando não dá para saber."""
    cor = cor.strip().lower()
    if m := re.fullmatch(r"#([0-9a-f]{3,8})", cor):
        x = m.group(1)
        x = "".join(c * 2 for c in x[:3]) if len(x) in (3, 4) else x[:6]
        if len(x) != 6:
            return None
        r, g, b = (int(x[i:i + 2], 16) for i in (0, 2, 4))
    elif m := re.match(r"rgba?\(\s*(\d{1,3})\s*[, ]\s*(\d{1,3})\s*[, ]\s*(\d{1,3})", cor):
        r, g, b = (int(x) for x in m.groups())
    else:
        return True if cor in _CLARAS else False if cor in ("black", "navy", "darkblue", "maroon", "darkred", "darkgreen", "purple") else None
    return 0.299 * r + 0.587 * g + 0.114 * b > 180


def _estilo(e) -> dict[str, str]:
    return {n.strip(): v for n, d, v in (x.partition(":") for x in (e.get("style") or "").split(";")) if d}


def _arrumar_estilos(corpo) -> None:
    """Tira o que só faz sentido na tela (posição, altura fixa, largura maior que o papel), o texto claro que perdeu o fundo e o
    que faria um trecho subir sobre o anterior: no topo do PDF vão o endereço e a data, e a página não pode cobri-los."""
    pilha = [(corpo, False)]
    while pilha:
        e, escuro = pilha.pop()
        est = _estilo(e)
        for nome in ("position", "visibility", *(() if e.tag == "img" else ("height", "min-height"))):
            est.pop(nome, None)
        for nome in [n for n, v in est.items() if n.startswith("margin") and "-" in v]:
            est.pop(nome)
        if not re.fullmatch(r"[1-4](\.\d{1,4})?|1[0-9]{2}%", est.get("line-height", "1")):   # medida fixa pode ser menor que a letra
            est.pop("line-height")
        if "/" in est.get("font", ""):                                                    # "font: 12px/0 serif" também traz a altura da linha
            est["font"] = re.sub(r"\s*/\s*\S+", "", est["font"])
        for nome in ("width", "min-width", "max-width"):
            if (m := re.fullmatch(r"([\d.]+)(px|pt|em)", est.get(nome, ""))) and float(m.group(1)) * {"px": 1, "pt": 4 / 3, "em": 16}[m.group(2)] > LARGURA_UTIL_PX:
                est.pop(nome)
        for cor in (est.get("background-color", ""), *est.get("background", "").split(), e.get("bgcolor") or ""):
            if (c := _clara(cor)) is not None:
                escuro = not c
        if not escuro and _clara(est.get("color", "")):
            est.pop("color")
        if est:
            e.set("style", ";".join(f"{n}:{v}" for n, v in est.items()))
        else:
            e.attrib.pop("style", None)
        pilha += [(f, escuro) for f in e if isinstance(f.tag, str)]


def _tirar_ocultos(corpo) -> None:
    tamanho = len(corpo.text_content().strip()) or 1
    for e in [x for x in corpo.iterdescendants() if isinstance(x.tag, str)]:
        est = _estilo(e)
        oculto = est.get("display") == "none" or est.get("visibility") in ("hidden", "collapse") or (e.get("hidden") is not None and "display" not in est)
        # Faixas presas à tela (cookies, conversa, cabeçalho flutuante) não fazem parte do texto; a página inteira, sim.
        presa = est.get("position") == "fixed" and len(e.text_content().strip()) < tamanho / 2
        if (oculto or presa) and e.getparent() is not None:
            e.drop_tree()


def _limpar(corpo, base: str) -> None:
    for e in list(corpo.iterdescendants()):
        if e.getparent() is None:
            continue
        if not isinstance(e.tag, str):
            e.drop_tree()          # comentários e instruções
        elif e.tag not in _FICAM:
            e.drop_tag()
    for e in corpo.iter():
        antes = dict(e.attrib)
        e.attrib.clear()
        for nome, v in antes.items():
            if nome == "style" or (nome in _ATRIBUTOS and re.fullmatch(_ATRIBUTOS[nome], v)) or (e.tag == "img" and nome == "src"):
                e.set(nome, v)
            elif nome in ("alt", "title"):
                e.set(nome, v[:500])
            elif nome == "href" and e.tag == "a":
                try:
                    destino = urljoin(base, v.strip())
                    if urlsplit(destino).scheme in ("http", "https", "mailto") and len(destino) <= MAX_URL:
                        e.set("href", destino)
                except ValueError:
                    pass


def _folhas(raiz, base: str, tentar) -> list[str]:
    """Os textos das folhas de estilo da página, na ordem da cascata; as importadas vêm antes de quem importa."""
    folhas: list[str] = []

    def juntar(css: str, endereco: str, nivel: int) -> None:
        if nivel < 3:
            for alvo in folhas_estilo.importacoes(css):
                if r := tentar(_unir(endereco, alvo), "text/css,*/*;q=0.1", MAX_FOLHA):
                    juntar(_folha(r), r.url, nivel + 1)
        folhas.append(css)

    for e in raiz.iter("style", "link"):
        if not folhas_estilo.midia_vale(e.get("media") or ""):
            continue
        if e.tag == "style":
            juntar(e.text or "", base, 0)
        elif "stylesheet" in (e.get("rel") or "").lower().split() and "alternate" not in (e.get("rel") or "").lower() and e.get("href"):
            if r := tentar(_unir(base, e.get("href")), "text/css,*/*;q=0.1", MAX_FOLHA):
                juntar(_folha(r), r.url, 0)
    return folhas


def _folha(r: Resposta) -> str:
    return r.dados.decode("utf-8", "replace") if r.tipo in ("text/css", "", "text/plain") else ""


def coletar(url: str, buscador: Buscador | None = None) -> Pagina:
    b = buscador or Buscador()
    r = b.buscar(url, "text/html,application/xhtml+xml;q=0.9", MAX_PAGINA)
    if r.tipo not in ("text/html", "application/xhtml+xml", ""):
        raise ColetaRecusada("nao_e_pagina", "O endereço não é de uma página da web. Se for um arquivo, baixe e envie pelo computador.")
    try:
        raiz = lh.document_fromstring(_texto(r).replace("\0", "").encode("utf-8"), parser=lh.HTMLParser(encoding="utf-8", no_network=True))
    except (etree.ParserError, etree.XMLSyntaxError, ValueError, AssertionError):
        raise ColetaRecusada("nao_e_pagina", "O endereço não devolveu uma página da web.") from None
    corpo = raiz.find("body")
    if corpo is None:
        raise ColetaRecusada("nao_e_pagina", "O endereço não devolveu uma página que possa ser convertida.")
    if sum(1 for _ in raiz.iter()) > MAX_ELEMENTOS:
        raise ColetaRecusada("pagina_grande", "A página é grande demais para ser convertida.")
    titulo = " ".join((raiz.findtext(".//title") or "").split())[:150]
    marca = raiz.find(".//base[@href]")
    try:
        base = urljoin(r.url, marca.get("href").strip()) if marca is not None else r.url
    except ValueError:
        base = r.url
    com_script = next(raiz.iter("script"), None) is not None
    avisos: list[str] = []
    pedidos: dict[str, Resposta | None] = {}
    fora = 0

    def tentar(endereco: str, aceita: str, maximo: int) -> Resposta | None:
        """Um recurso da página: a falta dele não impede a conversão."""
        nonlocal fora
        endereco = endereco.partition("#")[0]
        if endereco not in pedidos:
            if len(pedidos) >= MAX_RECURSOS:
                fora += 1
                return None
            try:
                pedidos[endereco] = None
                pedidos[endereco] = b.buscar(endereco, aceita, maximo)
            except (ColetaRecusada, ValueError):
                fora += 1
        return pedidos[endereco]

    folhas = _folhas(raiz, base, tentar)
    if not folhas_estilo.aplicar(raiz, folhas):
        avisos.append("Os estilos da página são extensos demais e foram aplicados só em parte.")
    folhas_fora, fora = fora, 0
    if folhas_fora:
        avisos.append("Parte dos estilos não pôde ser baixada: a aparência pode ficar diferente da do site.")
    for e in list(corpo.iter(*_FORA)):
        if e.tag not in ("source", "head") and e.getparent() is not None:
            e.drop_tree()
    _tirar_ocultos(corpo)

    def tamanho_de_rastreio(img) -> bool:
        return any(re.fullmatch(r"[012](px)?", (img.get(n) or "").strip()) for n in ("width", "height"))

    figuras = []
    for img in list(corpo.iter("img")):
        origem = _origem_da_imagem(img)
        if not origem or tamanho_de_rastreio(img):
            img.drop_tree()
            continue
        figuras.append((img, origem if origem.lower().startswith("data:") else _unir(base, origem)))
    externas = list(dict.fromkeys(o for _, o in figuras if not o.lower().startswith("data:")))
    with concurrent.futures.ThreadPoolExecutor(4) as grupo:
        baixadas = dict(zip(externas, grupo.map(lambda o: tentar(o, "image/png,image/jpeg,image/webp,image/gif;q=0.9", MAX_IMAGEM), externas)))
    embutidas: dict[str, str] = {}
    perdidas = 0
    for img, origem in figuras:
        if origem not in embutidas:
            dados = _dados_da_uri(origem) if origem.lower().startswith("data:") else (baixadas[origem].dados if baixadas.get(origem) else b"")
            tipo = _imagem(dados)
            embutidas[origem] = f"data:{tipo};base64,{base64.b64encode(dados).decode()}" if tipo else ""
        if embutidas[origem]:
            img.set("src", embutidas[origem])
            continue
        perdidas += 1
        alt = " ".join((img.get("alt") or "").split())[:300]
        if alt:
            troca = lh.Element("span")
            troca.text, troca.tail = f"[imagem: {alt}]", img.tail
            img.getparent().replace(img, troca)
        else:
            img.drop_tree()
    if perdidas:
        avisos.append(f"{perdidas} {'imagem não pôde' if perdidas == 1 else 'imagens não puderam'} ser {'incluída' if perdidas == 1 else 'incluídas'}; no lugar ficou a descrição, quando havia.")
    _arrumar_estilos(corpo)
    _limpar(corpo, base)
    if com_script and len(" ".join(corpo.text_content().split())) < 200:
        avisos.append("Esta página parece ser montada por script no navegador, e scripts não são executados aqui: o PDF pode sair vazio ou "
                      "incompleto. Se for o caso, use “Imprimir → Salvar como PDF” no navegador e envie o arquivo.")
    corpo.tag = "div"
    corpo.tail = None
    quando = dt.datetime.now(BRASILIA).strftime("%d/%m/%Y às %H:%M")
    topo = lh.Element("p", style="font-size:9px;color:#555555;border-bottom:1px solid #999999;padding-bottom:4px")
    topo.text = f"{r.url} · Capturada em {quando} (horário de Brasília)"
    cab = lh.Element("title")
    cab.text = titulo or urlsplit(r.url).hostname
    html = ('<!doctype html><html lang="pt-br"><head><meta charset="utf-8">' + lh.tostring(cab, encoding="unicode") + "</head><body>"
            + lh.tostring(topo, encoding="unicode") + lh.tostring(corpo, encoding="unicode") + "</body></html>")
    return Pagina(html, cab.text, r.url, tuple(avisos))


def _dados_da_uri(uri: str) -> bytes:
    cab, virgula, corpo = uri.partition(",")
    if not virgula or not cab.lower().endswith(";base64") or len(corpo) > MAX_IMAGEM * 4 // 3 + 4:
        return b""
    try:
        return base64.b64decode("".join(corpo.split()))
    except ValueError:
        return b""


# ------------------------------------------------------------------ serviço e cliente
MAX_JUNTAS = 3


def criar_servidor(porta: int, host: str = "0.0.0.0", buscador: Callable[[], Buscador] = Buscador) -> ThreadingHTTPServer:
    arq = os.environ.get("AUTOSPDF_COLETOR_TOKEN_ARQUIVO")
    token = Path(arq).read_text(encoding="utf-8").strip() if arq else os.environ.get("AUTOSPDF_COLETOR_TOKEN", "")
    if len(token) < 24:
        sys.exit("AUTOSPDF_COLETOR_TOKEN(_ARQUIVO) ausente ou curto demais")
    vagas = threading.BoundedSemaphore(MAX_JUNTAS)

    class Manipulador(BaseHTTPRequestHandler):
        server_version = "coletor"
        sys_version = ""
        timeout = 30

        def log_message(self, formato, *args):  # sem endereços nos registros: eles dizem o que o escritório pesquisa
            sys.stderr.write("coletor %s %s\n" % (self.command, args[1] if len(args) > 1 else ""))

        def _json(self, status: int, corpo: dict) -> None:
            dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(dados)))
            self.end_headers()
            self.wfile.write(dados)

        def do_GET(self):
            self._json(200, {"estado": "ok"}) if self.path == "/saude" else self._json(404, {"erro": "nao_encontrado"})

        def do_POST(self):
            self.close_connection = True
            if not hmac.compare_digest(self.headers.get("X-Coletor-Token", "").encode(), token.encode()):
                return self._json(401, {"erro": "nao_autorizado"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                pedido = json.loads(self.rfile.read(n)) if self.path == "/coletar" and 2 <= n <= 20_000 else None
            except ValueError:
                pedido = None
            if not isinstance(pedido, dict) or set(pedido) != {"url"}:
                return self._json(400, {"erro": "pedido_invalido"})
            if not vagas.acquire(timeout=20):
                return self._json(422, {"erro": "coletor_ocupado", "mensagem": "Há muitas páginas sendo convertidas agora. Tente de novo em instantes."})
            try:
                p = coletar(pedido["url"], buscador())
                self._json(200, {"html": p.html, "titulo": p.titulo, "url": p.url, "avisos": list(p.avisos)})
            except ColetaRecusada as e:
                self._json(422, {"erro": e.codigo, "mensagem": e.mensagem})
            except Exception as e:  # noqa: BLE001 — o registro leva só o tipo do erro, nunca o endereço
                sys.stderr.write(f"coletor falha {type(e).__name__}\n")
                self._json(422, {"erro": "falha_coleta", "mensagem": "Não foi possível montar esta página."})
            finally:
                vagas.release()

    return ThreadingHTTPServer((host, porta), Manipulador)


def servir(porta: int = 8096) -> None:
    s = criar_servidor(porta, os.environ.get("AUTOSPDF_COLETOR_HOST", "0.0.0.0"))
    sys.stderr.write(f"coletor pronto na porta {porta}\n")
    sys.stderr.flush()
    s.serve_forever()


class ClienteColetor:
    """Usado pela plataforma quando AUTOSPDF_URL_COLETOR está definido (compose.pagina-web.yaml)."""

    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url.rstrip("/"), token

    def coletar(self, url: str) -> Pagina:
        falha = ColetaRecusada("coletor_indisponivel", "O serviço que abre páginas da web não respondeu. Tente de novo em instantes ou avise a administração.")
        try:
            with observabilidade.filho("POST /coletar", "cliente", {"autospdf.componente": "coletor", "url.path": "/coletar", "http.request.method": "POST"}) as tr:
                r = httpx.post(f"{self.url}/coletar", json={"url": url}, timeout=httpx.Timeout(PRAZO_S + 60, connect=10),
                               headers={"X-Coletor-Token": self.token, **observabilidade.cabecalhos()})
                tr.atributo("http.response.status_code", r.status_code)
            d = r.json()
            if r.status_code == 422:
                raise ColetaRecusada(str(d["erro"])[:60], str(d["mensagem"])[:300])
            if r.status_code != 200 or len(r.content) > MAX_RESPOSTA or not all(isinstance(d.get(k), str) for k in ("html", "titulo", "url")) \
                    or not isinstance(d.get("avisos"), list):
                raise falha
            return Pagina(d["html"], d["titulo"][:200], d["url"][:MAX_URL], tuple(str(a)[:400] for a in d["avisos"][:10]))
        except ColetaRecusada:
            raise
        except Exception:
            raise falha from None

    def saude(self) -> bool:
        try:
            return httpx.get(f"{self.url}/saude", timeout=5).status_code == 200
        except Exception:
            return False
