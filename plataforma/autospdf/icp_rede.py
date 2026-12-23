"""O único programa que sai para a internet na conferência ICP-Brasil (SIG-07, ADR 84): LCRs, respostas OCSP e o pacote de raízes do ITI.

Os endereços das LCRs vêm de dentro de certificados, que são dados não confiáveis. Por isso este serviço roda separado, sem banco,
volumes nem segredos dos outros, e só abre endereço que esteja na lista de liberados: em cada redirecionamento o nome é conferido de
novo, resolvido aqui, e a conexão vai para o endereço IP conferido, que tem de ser público (as defesas do coletor, ADR 70). Recebe só
um endereço e devolve só bytes: nada do documento passa por aqui. Quem confere a assinatura do que chega é icp_brasil.py.
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import re
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import coletor, observabilidade
from .coletor import ColetaRecusada
from .icp_brasil import Indisponivel

MAX_LCR = 30 * 1024 * 1024           # as maiores conferidas em 12/2026 têm 2,4 MB
MAX_OCSP = 256 * 1024
MAX_PACOTE = 20 * 1024 * 1024
PRAZO_S = 40.0
MAX_JUNTAS = 4
MAX_URL_OCSP = 1500

# Arquivo único do ITI: as cadeias vigentes e as completas (com as vencidas), cada uma com o SHA-512 publicado.
_ITI = "https://acraiz.icpbrasil.gov.br/credenciadas/CertificadosAC-ICP-Brasil/"
PACOTES = {"vigente": (_ITI + "ACcompactado.zip", _ITI + "hashsha512.txt"), "completa": (_ITI + "ACcompactadox.zip", _ITI + "hashsha512x.txt")}

# Os pontos de LCR das autoridades em vigor no pacote do ITI de 12/2026, mais um da AC-JUS. Outros entram por AUTOSPDF_ICP_ENDERECOS.
ENDERECOS = ("acraiz.icpbrasil.gov.br", "icp-brasil.certisign.com.br", "icp-brasil.outralcr.com.br", "ccd.acsoluti.com.br", "ccd2.acsoluti.com.br",
             "repositorio.acsafeweb.com.br", "repositorio2.acsafeweb.com.br", "repositorio.serpro.gov.br", "certificados2.serpro.gov.br",
             "icp-brasil.validcertificadora.com.br", "icp-brasil2.validcertificadora.com.br", "www.receita.fazenda.gov.br", "www.acjus.jus.br",
             "lcr.acjus.jus.br", "syngularid.com.br", "icp-brasil.syngularid.com.br", "www.digitalsigncertificadora.com.br", "www.certificadodigital.com.br",
             "lcr.certificados.com.br", "repositorio.acdigital.com.br", "repositorio2.acdigital.com.br", "lcr1.prodesp.sp.gov.br", "lcr2.prodesp.sp.gov.br")
_LIBERADO = re.compile(r"(\*\.)?((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})")
_SUFIXOS_PUBLICOS = re.compile(r"(?:com|gov|org|net|edu|jus|leg|mp|adv|ind)\.br")
_MENSAGENS = {
    "endereco_invalido": "o endereço não é http nem https, ou está malformado", "endereco_recusado": "o endereço é de rede interna ou não é aceito",
    "endereco_nao_encontrado": "o endereço não foi encontrado", "tempo_excedido": "a autoridade demorou demais para responder",
    "certificado_invalido": "o certificado de segurança do site não é válido", "pagina_indisponivel": "a autoridade não respondeu com o arquivo",
    "pagina_grande": "o arquivo é maior que o limite", "redirecionamentos_demais": "o endereço redireciona sem parar"}


def enderecos_liberados() -> tuple[str, ...]:
    """AUTOSPDF_ICP_ENDERECOS troca a lista de fábrica: nomes separados por vírgula; "*.dominio" vale para os subdomínios."""
    texto = os.environ.get("AUTOSPDF_ICP_ENDERECOS", "").strip().lower()
    if not texto:
        return ENDERECOS
    nomes = tuple(dict.fromkeys(n for n in re.split(r"[\s,]+", texto) if n))
    for n in nomes:
        m = _LIBERADO.fullmatch(n)
        if not m or (m.group(1) and ("." not in m.group(2) or _SUFIXOS_PUBLICOS.fullmatch(m.group(2)))):
            sys.exit(f"AUTOSPDF_ICP_ENDERECOS: \"{n}\" não é um nome de site aceito (use, por exemplo, lcr.autoridade.com.br ou *.autoridade.com.br)")
    return nomes


class BuscadorICP(coletor.Buscador):
    """O buscador do coletor, com mais uma porta: o nome tem de estar na lista, no primeiro endereço e em cada desvio."""

    def __init__(self, liberados: tuple[str, ...] | None = None, *, so_https: bool = False, prazo_s: float = PRAZO_S, **kw) -> None:
        super().__init__(prazo_s=prazo_s, **kw)
        self.liberados, self.so_https = liberados if liberados is not None else enderecos_liberados(), so_https

    def _abrir(self, esquema: str, host: str, porta: int):
        if not any(host == n or (n.startswith("*.") and host.endswith(n[1:])) for n in self.liberados):
            raise ColetaRecusada("endereco_nao_liberado", f"o endereço {host} não está liberado nesta instalação")
        if self.so_https and esquema != "https":
            raise ColetaRecusada("endereco_recusado", "o pacote de raízes só é buscado por https")
        return super()._abrir(esquema, host, porta)


def buscar_lista(url: str, tipo: str, buscador: BuscadorICP) -> bytes:
    maximo = {"lcr": MAX_LCR, "ocsp": MAX_OCSP}.get(tipo, MAX_PACOTE)
    try:
        return buscador.buscar(url, "*/*", maximo).dados
    except ColetaRecusada as e:
        raise ColetaRecusada(e.codigo, _MENSAGENS.get(e.codigo, e.mensagem)) from None


def buscar_pacote(qual: str, buscador: BuscadorICP) -> tuple[bytes, str]:
    """(pacote, texto com o SHA-512 publicado)."""
    pacote, conferencia = PACOTES[qual]
    buscador.so_https = pacote.startswith("https:")
    return buscar_lista(pacote, "raizes", buscador), buscar_lista(conferencia, "ocsp", buscador).decode("latin-1")[:1000]


# ------------------------------------------------------------------ serviço
def criar_servidor(porta: int, host: str = "0.0.0.0", buscador: Callable[[], BuscadorICP] = BuscadorICP) -> ThreadingHTTPServer:
    arq = os.environ.get("AUTOSPDF_ICP_TOKEN_ARQUIVO")
    token = Path(arq).read_text(encoding="utf-8").strip() if arq else os.environ.get("AUTOSPDF_ICP_TOKEN", "")
    if len(token) < 24:
        sys.exit("AUTOSPDF_ICP_TOKEN(_ARQUIVO) ausente ou curto demais")
    liberados = buscador().liberados
    vagas = threading.BoundedSemaphore(MAX_JUNTAS)

    class Manipulador(BaseHTTPRequestHandler):
        server_version = "icp"
        sys_version = ""
        timeout = 30

        def log_message(self, formato, *args):  # sem endereços nos registros: eles dizem quais certificados o escritório confere
            sys.stderr.write("icp %s %s\n" % (self.command, args[1] if len(args) > 1 else ""))

        def _responder(self, status: int, dados: bytes, tipo: str = "application/octet-stream") -> None:
            self.send_response(status)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(dados)))
            self.end_headers()
            self.wfile.write(dados)

        def _json(self, status: int, corpo: dict) -> None:
            self._responder(status, json.dumps(corpo, ensure_ascii=False).encode("utf-8"), "application/json")

        def _autorizado(self) -> bool:
            return hmac.compare_digest(self.headers.get("X-ICP-Token", "").encode(), token.encode())

        def do_GET(self):
            if self.path == "/saude":
                return self._json(200, {"estado": "ok"})
            if self.path == "/enderecos" and self._autorizado():
                return self._json(200, {"enderecos": list(liberados)})
            return self._json(404, {"erro": "nao_encontrado"})

        def do_POST(self):
            self.close_connection = True
            if not self._autorizado():
                return self._json(401, {"erro": "nao_autorizado"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                pedido = json.loads(self.rfile.read(n)) if self.path == "/buscar" and 2 <= n <= 20_000 else None
            except ValueError:
                pedido = None
            pacote = isinstance(pedido, dict) and set(pedido) == {"tipo", "pacote"} and pedido["tipo"] == "raizes" and pedido["pacote"] in PACOTES
            lista = isinstance(pedido, dict) and set(pedido) == {"tipo", "url"} and pedido["tipo"] in ("lcr", "ocsp") and isinstance(pedido["url"], str)
            if not pacote and not lista:
                return self._json(400, {"erro": "pedido_invalido"})
            if not vagas.acquire(timeout=20):
                return self._json(422, {"erro": "servico_ocupado", "mensagem": "há muitas buscas em andamento"})
            try:
                if pacote:
                    dados, conferencia = buscar_pacote(pedido["pacote"], buscador())
                    return self._json(200, {"pacote": base64.b64encode(dados).decode(), "sha512": conferencia})
                return self._responder(200, buscar_lista(pedido["url"], pedido["tipo"], buscador()))
            except ColetaRecusada as e:
                return self._json(422, {"erro": e.codigo, "mensagem": e.mensagem})
            except Exception as e:  # noqa: BLE001 — o registro leva só o tipo do erro, nunca o endereço
                sys.stderr.write(f"icp falha {type(e).__name__}\n")
                return self._json(422, {"erro": "falha_busca", "mensagem": "a busca falhou"})
            finally:
                vagas.release()

    return ThreadingHTTPServer((host, porta), Manipulador)


def servir(porta: int = 8097) -> None:
    s = criar_servidor(porta, os.environ.get("AUTOSPDF_ICP_HOST", "0.0.0.0"))
    sys.stderr.write(f"icp pronto na porta {porta}\n")
    sys.stderr.flush()
    s.serve_forever()


def cliente(config) -> ClienteICP | None:
    return ClienteICP(config.url_icp, config.extras.get("token_icp", "")) if config.url_icp else None


class ClienteICP:
    """Usado pela plataforma e pelo trabalhador quando AUTOSPDF_URL_ICP está definido (compose.icp-brasil.yaml)."""

    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url.rstrip("/"), token

    def _pedir(self, corpo: dict) -> httpx.Response:
        falha = Indisponivel("o serviço que busca na internet não respondeu")
        try:
            with observabilidade.filho("POST /buscar", "cliente", {"autospdf.componente": "icp", "url.path": "/buscar", "http.request.method": "POST"}) as tr:
                r = httpx.post(f"{self.url}/buscar", json=corpo, timeout=httpx.Timeout(PRAZO_S + 30, connect=10),
                               headers={"X-ICP-Token": self.token, **observabilidade.cabecalhos()})
                tr.atributo("http.response.status_code", r.status_code)
            if r.status_code == 422:
                raise Indisponivel(str(r.json()["mensagem"])[:200])
            if r.status_code != 200 or len(r.content) > 2 * MAX_LCR:
                raise falha
            return r
        except Indisponivel:
            raise
        except Exception:
            raise falha from None

    def buscar(self, url: str, tipo: str) -> bytes:
        if len(url) > MAX_URL_OCSP or not urlsplit(url).hostname:
            raise Indisponivel("o endereço da lista está malformado")
        return self._pedir({"tipo": tipo, "url": url}).content

    def pacote(self, qual: str) -> tuple[bytes, str]:
        try:
            d = self._pedir({"tipo": "raizes", "pacote": qual}).json()
            return base64.b64decode(d["pacote"], validate=True), str(d["sha512"])
        except (ValueError, KeyError, TypeError):
            raise Indisponivel("o serviço que busca na internet respondeu num formato inesperado") from None

    def enderecos(self) -> list[str] | None:
        """Os endereços liberados, ou None com o serviço fora do ar."""
        try:
            r = httpx.get(f"{self.url}/enderecos", timeout=5, headers={"X-ICP-Token": self.token})
            return [str(x)[:253] for x in r.json()["enderecos"][:500]] if r.status_code == 200 else None
        except Exception:
            return None
