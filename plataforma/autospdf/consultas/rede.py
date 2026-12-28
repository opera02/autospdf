"""A saída para a internet das consultas às fontes oficiais (VER-01, ADR 92).

Só sai pedido para endereço que uma fonte declarou: site, caminho e método, conferidos de novo em cada desvio. O nome é resolvido
aqui e a conexão vai para o endereço IP conferido, que tem de ser público (as defesas do coletor, ADR 70). O pedido diz que vem de
um programa e para que serve, salvo no site cuja regra traz outro nome (ADR 110), respeita uma pausa entre pedidos ao mesmo site e, quando o site
recusa ou pede prova de que há uma pessoa do outro lado, para e deixa o site em repouso: não insiste e não procura outro caminho.
"""
from __future__ import annotations

import http.client
import json as _json
import math
import re
import socket
import ssl
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urljoin

import certifi

from .. import coletor
from ..coletor import ColetaRecusada

AGENTE = "Mozilla/5.0 (compatible; conferencia-de-citacoes/1.0)"       # sem o nome do sistema: o tribunal não precisa saber qual o escritório usa
NAVEGADOR = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"       # só onde a regra do site pede
PRAZO_S = 60.0             # cada ida ao site, do nome ao último byte
SILENCIO_S = 30.0          # sem chegar nada: há tribunal que leva 20 s para começar a responder
FILA_S = 60.0              # o máximo que um pedido espera a vez de falar com o site
REPOUSO_S = 15 * 60.0
MAX_REPOUSO_S = 24 * 3600.0
MAX_DESVIOS = 3
MAX_CORPO = 64 * 1024
MAX_COOKIES = 30
_DISFARCE = re.compile(r"%(?:2e|2f|5c|00)|//|/\.{1,2}(?:/|$)", re.I)      # caminho que o site pode ler de um jeito e a lista de outro
_COOKIE = re.compile(r"([!#$%&'*+.^_`|~\w-]{1,100})=([!-+\--:<-\[\]-~]{0,4000})", re.A)
_DESAFIO = re.compile(rb"<title>\s*(?:just a moment|attention required|um momento)|confirmando que este acesso|<title>[^<]{0,20}p\xc3\xa1gina bloqueada", re.I)
_CAPTCHA = re.compile(rb"g-recaptcha|recaptcha/api\.js|h-captcha|hcaptcha\.com|cf-turnstile", re.I)
_PAGINA_CURTA = 40_000     # página de resultado pode falar de captcha; a de desafio é só isso


class ErroConsulta(Exception):
    """`codigo`: indisponivel, bloqueado, tempo_excedido, formato, ocupado ou pedido_invalido. A mensagem é para a pessoa."""

    def __init__(self, codigo: str, mensagem: str, *, repouso_s: float = 0.0, passageiro: bool = False) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem, self.repouso_s, self.passageiro = codigo, mensagem, repouso_s, passageiro


@dataclass(frozen=True)
class Regra:
    """O que se pode pedir a um site. Cada expressão tem de casar inteira com o caminho, ou com o caminho e a consulta ("/x\\?acao=y")
    quando é a consulta que diz o que o site vai fazer. `agente` é o nome com que o programa se apresenta, quando o site recusa o de sempre;
    `tls_comum` abre a conexão com as opções das bibliotecas mais usadas, para o site que estranha as deste programa; `navegador` faz o pedido como o
    navegador que tivesse aberta a página dada, para o site que recusa todo o resto (ADR 110)."""
    caminhos: tuple[re.Pattern, ...]
    metodos: frozenset[str] = frozenset({"GET"})
    pausa_s: float = 1.0
    tentativas: int = 1
    agente: str = ""
    tls_comum: bool = False
    navegador: str = ""


@dataclass(frozen=True)
class Resposta:
    status: int
    tipo: str
    dados: bytes
    cabecalhos: dict[str, str]          # nomes em minúsculas, sem os cookies


@dataclass(frozen=True)
class Fonte:
    """Uma fonte do serviço. `validar` devolve a consulta arrumada ou levanta `pedido_invalido`, antes de qualquer saída. `link` é a página para a
    pessoa; `sites`, os que o serviço abre, quando não são só o do link."""
    nome: str
    link: str
    validar: Callable[[dict], dict]
    consultar: Callable[["Rede", Any, dict], dict]
    sites: Callable[[], list[str]] | None = None


@dataclass
class _Site:
    trava: threading.Lock = field(default_factory=threading.Lock)
    livre_em: float = -math.inf
    repouso_ate: float = -math.inf


class _Estado:
    """O que todas as sessões de uma rede dividem: a vez de cada site, o repouso e o contexto TLS."""

    def __init__(self) -> None:
        self._trava, self._sites, self._tls = threading.Lock(), {}, {}

    def site(self, host: str) -> _Site:
        with self._trava:
            return self._sites.setdefault(host, _Site())

    def tls(self, comum: bool = False) -> ssl.SSLContext:
        with self._trava:
            if comum not in self._tls:
                self._tls[comum] = c = ssl.create_default_context(cafile=certifi.where())
                if comum:
                    c.set_alpn_protocols(["http/1.1"])
                    c.options |= ssl.OP_NO_TICKET
                    c.post_handshake_auth = True
            return self._tls[comum]


class Rede:
    """`so_https=False` é só para a internet de mentira dos testes: fala sem TLS e por isso exige que a conexão também seja trocada."""

    def __init__(self, regras: dict[str, Regra], *, resolver: Callable = socket.getaddrinfo, conectar: Callable = coletor._conectar,
                 so_https: bool = True, relogio: Callable[[], float] = time.monotonic, dormir: Callable[[float], None] = time.sleep) -> None:
        if not so_https and conectar is coletor._conectar:
            raise ValueError("sem https só com a conexão simulada")
        self.regras, self.resolver, self.conectar, self.so_https, self.relogio, self.dormir = regras, resolver, conectar, so_https, relogio, dormir
        self._estado, self._cookies, self._fim = _Estado(), None, math.inf
        self.responderam: set[str] = set()          # os sites que responderam a esta consulta: o que saiu da guarda não conta

    def _filha(self, cookies: dict | None, fim: float) -> Rede:
        r = Rede(self.regras, resolver=self.resolver, conectar=self.conectar, so_https=self.so_https, relogio=self.relogio, dormir=self.dormir)
        r._estado, r._cookies, r._fim = self._estado, cookies, fim
        return r

    def sessao(self) -> Rede:
        """A mesma rede, com os próprios cookies (sites que pedem JSESSIONID), que morrem com ela."""
        r = self._filha({}, self._fim)
        r.responderam = self.responderam
        return r

    def com_prazo(self, segundos: float) -> Rede:
        """A mesma rede para uma consulta, que desiste de tudo quando o tempo acaba, inclusive de esperar a vez."""
        return self._filha(self._cookies, min(self._fim, self.relogio() + segundos))

    def pedir(self, metodo: str, url: str, *, formulario: dict | list | None = None, json: Any = None, aceita: str = "*/*",
              maximo: int = 5 * 1024 * 1024, faixa: tuple[int, int] | None = None, codificacao: str = "utf-8",
              aceitar: tuple[int, ...] = (200,), autorizacao: str = "", chave: str = "") -> Resposta:
        """`chave` é a que o próprio site deu à sessão, e volta para ele em X-Csrf-Token.
        `faixa` (primeiro e último byte) aceita também a resposta 206; quem chama olha o `status` para saber se o site a atendeu.
        `autorizacao` só vai ao site do primeiro endereço."""
        corpo, cabecalhos = _corpo(metodo, formulario, json, codificacao)
        if faixa is not None:
            if not 0 <= faixa[0] <= faixa[1]:
                raise ErroConsulta("pedido_invalido", "a parte pedida do arquivo não existe")
            cabecalhos["Range"], aceitar = f"bytes={faixa[0]}-{faixa[1]}", (*aceitar, 206)
        cabecalhos |= {"Accept": aceita, "Accept-Encoding": "identity" if faixa else "gzip"} | ({"X-Csrf-Token": chave} if re.fullmatch(r"[\w.-]{8,200}", chave, re.A) else {})
        regra = self._conferir(metodo, url)[2]
        for tentativa in range(1, regra.tentativas + 1):
            try:
                return self._seguir(metodo, url, corpo, cabecalhos, autorizacao, maximo, aceitar)
            except ErroConsulta as e:
                if not e.passageiro or tentativa == regra.tentativas:
                    raise
        raise ErroConsulta("indisponivel", "a fonte não respondeu")

    def _conferir(self, metodo: str, url: str) -> tuple[str, str, Regra]:
        """(site, caminho com a consulta, regra), se o pedido estiver na lista."""
        proibido = ErroConsulta("pedido_invalido", "o endereço não está na lista de fontes desta instalação")
        try:
            esquema, host, _, caminho = coletor.conferir_url(url)
        except ColetaRecusada:
            raise proibido from None
        regra, puro = self.regras.get(host), caminho.partition("?")[0]
        if regra is None or metodo not in regra.metodos or (self.so_https and esquema != "https") or _DISFARCE.search(puro) \
                or not any(p.fullmatch(puro) or p.fullmatch(caminho) for p in regra.caminhos):
            raise proibido
        return host, caminho, regra

    def _seguir(self, metodo: str, url: str, corpo: bytes | None, cabecalhos: dict[str, str], autorizacao: str, maximo: int,
                aceitar: tuple[int, ...]) -> Resposta:
        origem = None
        for _ in range(MAX_DESVIOS + 1):
            try:
                host, caminho, regra = self._conferir(metodo, url)
            except ErroConsulta:
                if origem is None:
                    raise
                raise ErroConsulta("indisponivel", "a fonte mandou para um endereço que não está na lista") from None
            origem = origem or host
            extras = {"Authorization": autorizacao} if autorizacao and host == origem else {}
            r, destino = self._ir(metodo, host, caminho, regra, corpo, cabecalhos | extras, maximo, aceitar)
            if r is not None:
                return r
            if metodo != "GET":
                raise ErroConsulta("indisponivel", "a fonte mandou o pedido para outro endereço")
            try:
                url = urljoin(f"https://{host}{caminho}", destino).partition("#")[0]
            except ValueError:
                url = ""
        raise ErroConsulta("indisponivel", "a fonte manda de um endereço para outro sem parar")

    @contextmanager
    def _vez(self, host: str, pausa_s: float) -> Iterator[_Site]:
        site, limite = self._estado.site(host), min(self.relogio() + FILA_S, self._fim)
        ocupado = ErroConsulta("ocupado", "há muitas consultas a esta fonte agora; tente de novo em alguns minutos")
        if not site.trava.acquire(timeout=max(0.0, limite - self.relogio())):
            raise ocupado
        try:
            if (falta := site.repouso_ate - self.relogio()) > 0:
                raise ErroConsulta("bloqueado", "a fonte recusou consultas há pouco e está em repouso", repouso_s=falta)
            espera = max(0.0, site.livre_em - self.relogio())
            if self.relogio() + espera > limite:
                raise ocupado
            if espera:
                self.dormir(espera)
            try:
                yield site
            finally:
                site.livre_em = self.relogio() + pausa_s
        finally:
            site.trava.release()

    def _ir(self, metodo: str, host: str, caminho: str, regra: Regra, corpo: bytes | None, cabecalhos: dict[str, str], maximo: int,
            aceitar: tuple[int, ...]) -> tuple[Resposta | None, str]:
        """Uma ida ao site: (resposta, "") ou (None, para onde ele mandou)."""
        with self._vez(host, regra.pausa_s) as site:
            sobra = self._fim - self.relogio()
            if sobra <= 0:
                raise ErroConsulta("tempo_excedido", "a consulta demorou demais")
            if self._cookies and (meus := self._cookies.get(host)):
                cabecalhos = cabecalhos | {"Cookie": "; ".join(f"{n}={v}" for n, v in meus.items())}
            if regra.agente:
                cabecalhos = cabecalhos | {"User-Agent": regra.agente}
            if regra.navegador:
                cabecalhos = cabecalhos | {"Referer": regra.navegador, "Origin": regra.navegador.rstrip("/")}
            ida = _IdaDeNavegador if regra.navegador and self.so_https else _Ida
            r = ida(self, min(PRAZO_S, sobra), maximo, regra.tls_comum).fazer(metodo, host, caminho, corpo, cabecalhos, maximo, aceitar)
            if r.status in (401, 403, 429) or "cf-mitigated" in r.cabecalhos or "x-amzn-waf-action" in r.cabecalhos or _desafio(r):
                pedido = r.cabecalhos.get("retry-after", "") or r.cabecalhos.get("x-rate-limit-retry-after-seconds", "")      # o segundo é o do Falcão
                repouso = min(MAX_REPOUSO_S, max(REPOUSO_S, float(pedido) if re.fullmatch(r"\d{1,9}", pedido, re.A) else 0.0))
                site.repouso_ate = self.relogio() + repouso
                raise ErroConsulta("bloqueado", "a fonte recusou a consulta deste servidor", repouso_s=repouso)
        if r.status in aceitar:
            self.responderam.add(host)
            return r, ""
        if r.status in (301, 302, 303, 307, 308) and r.cabecalhos.get("location"):
            return None, r.cabecalhos["location"].strip()
        raise ErroConsulta("indisponivel", "a fonte não respondeu à consulta", passageiro=r.status >= 500)

    def _guardar_cookies(self, host: str, recebidos: list[str]) -> None:
        """Cada cookie volta só ao site exato que o deu, diga ele o que disser de domínio."""
        if self._cookies is None:
            return
        meus = self._cookies.setdefault(host, {})
        for texto in recebidos[:MAX_COOKIES]:
            par, _, atributos = texto.partition(";")
            if m := _COOKIE.fullmatch(par.strip()):
                meus.pop(m[1], None)
                if len(meus) < MAX_COOKIES and m[2] and not re.search(r"max-age\s*=\s*[-0]", atributos, re.I):
                    meus[m[1]] = m[2]


class _Ida(coletor.Buscador):
    """Uma ida ao site com as defesas do coletor: nome resolvido aqui, só endereço público, prazo total e tamanho já descompactado."""

    def __init__(self, rede: Rede, prazo_s: float, maximo: int, tls_comum: bool = False) -> None:
        super().__init__(resolver=rede.resolver, conectar=rede.conectar, prazo_s=prazo_s)
        self.rede, self.sobra = rede, maximo
        if rede.so_https:
            self._tls = rede._estado.tls(tls_comum)

    def fazer(self, metodo: str, host: str, caminho: str, corpo: bytes | None, cabecalhos: dict[str, str], maximo: int,
              aceitar: tuple[int, ...]) -> Resposta:
        acabou = ErroConsulta("tempo_excedido", "a fonte demorou demais para responder")
        s, relogio = None, None
        try:
            s = self._abrir(*(("https", host, 443) if self.rede.so_https else ("http", host, 80)))
            relogio = threading.Timer(max(0.05, self.fim - time.monotonic()), self._derrubar, (s,))   # um byte de cada vez não segura a leitura
            relogio.daemon = True
            relogio.start()
            s.settimeout(SILENCIO_S)
            c = http.client.HTTPConnection(host)
            c.sock = s
            c.putrequest(metodo, caminho, skip_host=True, skip_accept_encoding=True)
            for nome, valor in ({"Host": host, "User-Agent": AGENTE, "Accept-Language": "pt-BR"} | cabecalhos | {"Connection": "close"}).items():
                c.putheader(nome, valor)
            c.endheaders(corpo)
            r = c.getresponse()
            self.rede._guardar_cookies(host, r.headers.get_all("Set-Cookie") or [])
            dados = self._ler(r, maximo) if r.status in aceitar else b""
            self.restante()
            return Resposta(r.status, (r.getheader("Content-Type") or "").partition(";")[0].strip().lower()[:100], dados,
                            {n.lower(): v[:2000] for n, v in r.headers.items() if n.lower() != "set-cookie"})
        except ColetaRecusada as e:
            if e.codigo == "tempo_excedido" or time.monotonic() >= self.fim:
                raise acabou from None
            if e.codigo == "pagina_grande":
                raise ErroConsulta("formato", "a fonte respondeu com um arquivo maior que o esperado") from None
            raise ErroConsulta("indisponivel", _RECUSAS.get(e.codigo, "a fonte não respondeu"), passageiro=e.codigo == "pagina_indisponivel") from None
        except TimeoutError:
            raise acabou from None
        except (OSError, http.client.HTTPException, zlib.error, ValueError):
            if time.monotonic() >= self.fim:
                raise acabou from None
            raise ErroConsulta("indisponivel", "a conexão com a fonte falhou no meio do caminho", passageiro=True) from None
        finally:
            if relogio:
                relogio.cancel()
            if s:
                s.close()

    def _derrubar(self, s: socket.socket) -> None:
        self.fim = 0.0                  # o despertador pode tocar um instante antes do fim, e o erro que vem daqui é de tempo
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


_RECUSAS = {"certificado_invalido": "o certificado de segurança da fonte não é válido", "endereco_nao_encontrado": "o endereço da fonte não foi encontrado",
            "endereco_recusado": "o endereço da fonte aponta para uma rede interna"}



class _IdaDeNavegador(_Ida):
    """A ida feita pela biblioteca httpcloak, que abre a conexão e ordena os cabeçalhos como o Chrome. O endereço continua a ser resolvido e conferido
    aqui, e não segue desvio, não guarda cookie nem tenta de novo."""

    def fazer(self, metodo: str, host: str, caminho: str, corpo: bytes | None, cabecalhos: dict[str, str], maximo: int, aceitar: tuple[int, ...]) -> Resposta:
        try:
            import httpcloak
        except (ImportError, OSError):
            raise ErroConsulta("indisponivel", "falta neste servidor o componente que conversa com este site (httpcloak)") from None
        sessao = None
        try:
            ip = self._enderecos(host, 443)[0]
            sessao = httpcloak.Session(preset="chrome-latest", connect_to={host: ip}, timeout=max(1, int(self.restante())), allow_redirects=False, retry=0,
                                       disable_http3=True, disable_ech=True, without_cookie_jar=True)
            r = sessao.request(metodo, f"https://{host}{caminho}", data=corpo, headers={k: v for k, v in cabecalhos.items() if k not in ("Accept-Encoding", "Content-Length")})
            if len(r.content) > maximo:
                raise ErroConsulta("formato", "a fonte respondeu com um arquivo maior que o esperado")
            cab = {n.lower(): str(v[0] if isinstance(v, list) and v else v)[:2000] for n, v in r.headers.items() if n.lower() != "set-cookie"}
            return Resposta(r.status_code, cab.get("content-type", "").partition(";")[0].strip().lower()[:100], r.content if r.status_code in aceitar else b"", cab)
        except ColetaRecusada as e:
            raise ErroConsulta("tempo_excedido" if e.codigo == "tempo_excedido" else "indisponivel", _RECUSAS.get(e.codigo, "a fonte não respondeu")) from None
        except (httpcloak.HTTPCloakError, OSError, ValueError):
            raise ErroConsulta("indisponivel", "a conexão com a fonte falhou no meio do caminho", passageiro=True) from None
        finally:
            if sessao:
                sessao.close()


def _corpo(metodo: str, formulario: dict | list | None, json: Any, codificacao: str) -> tuple[bytes | None, dict[str, str]]:
    if formulario is None and json is None:
        return (b"" if metodo == "POST" else None), ({"Content-Length": "0"} if metodo == "POST" else {})
    invalido = ErroConsulta("pedido_invalido", "o pedido não pôde ser montado")
    if metodo != "POST" or (formulario is not None and json is not None):
        raise invalido
    try:
        if formulario is not None:
            corpo, tipo = urlencode(formulario, doseq=True, encoding=codificacao).encode("ascii"), "application/x-www-form-urlencoded"
        else:
            corpo, tipo = _json.dumps(json, ensure_ascii=False, allow_nan=False).encode("utf-8"), "application/json"
    except (UnicodeError, TypeError, ValueError, LookupError):
        raise invalido from None
    if len(corpo) > MAX_CORPO:
        raise invalido
    return corpo, {"Content-Type": tipo, "Content-Length": str(len(corpo))}


def _desafio(r: Resposta) -> bool:
    if "html" not in r.tipo:
        return False
    return bool(_DESAFIO.search(r.dados[:_PAGINA_CURTA]) or (len(r.dados) < _PAGINA_CURTA and _CAPTCHA.search(r.dados)))
