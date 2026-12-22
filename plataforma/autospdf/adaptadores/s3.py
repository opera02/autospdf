"""Cliente S3 mínimo (ADR 59): PUT, GET, HEAD e DELETE de objetos, HEAD e PUT do balde, com assinatura AWS v4.

Escrito sobre o httpx, sem SDK, para manter a superfície pequena e o controle sobre TLS, tempo, tamanho da resposta e
redirecionamentos. Serve para qualquer serviço compatível com S3 (AWS, MinIO, Cloudflare R2, Backblaze B2, Wasabi etc.).

O conteúdo que passa por aqui já vem cifrado pelo envelope do armazenamento: o provedor nunca vê o PDF em claro nem as
chaves. O segredo da chave de acesso nunca vai pela rede (só a assinatura HMAC de cada pedido).
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import socket
import ssl
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx

log = logging.getLogger("autospdf.s3")

_SEGURO = "-_.~"
_BALDE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_REGIAO = re.compile(r"^[a-z0-9-]{2,32}$")
_CHAVE = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")
_TEMPORARIOS = {500, 502, 503, 504}
_TENTATIVAS = 3


class ErroConfigS3(ValueError):
    """Configuração do S3 inválida ou insegura (endpoint, balde, região, credenciais)."""


class ErroS3(Exception):
    """O S3 recusou o pedido ou não respondeu. Nunca carrega o segredo nem o conteúdo."""

    def __init__(self, status: int, codigo: str, metodo: str, mensagem: str = "") -> None:
        self.status, self.codigo, self.metodo = status, codigo, metodo
        texto = mensagem or {
            403: "acesso negado pelo S3: confira a chave de acesso, o segredo e a política do balde",
            404: "não encontrado no S3",
        }.get(status, "o S3 recusou o pedido")
        super().__init__(f"{texto} ({metodo}, {status} {codigo})" if status else f"{texto} ({metodo}, {codigo})")


def _hmac(chave: bytes, texto: str) -> bytes:
    return hmac.new(chave, texto.encode("utf-8"), hashlib.sha256).digest()


def assinar_v4(metodo: str, caminho: str, consulta: dict[str, str], cabecalhos: dict[str, str], hash_corpo: str,
               chave: str, segredo: str, regiao: str, quando: datetime, servico: str = "s3") -> str:
    """Valor do cabeçalho Authorization (AWS Signature Version 4). `caminho` é o caminho já codificado, como vai na URL;
    todos os `cabecalhos` recebidos são assinados."""
    data_hora = quando.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dia = data_hora[:8]
    nomes = sorted(k.lower() for k in cabecalhos)
    normalizados = {k.lower(): " ".join(str(v).strip().split()) for k, v in cabecalhos.items()}
    consulta_canonica = "&".join(f"{quote(k, safe=_SEGURO)}={quote(v, safe=_SEGURO)}" for k, v in sorted(consulta.items()))
    pedido_canonico = "\n".join([metodo, caminho or "/", consulta_canonica,
                                 "".join(f"{n}:{normalizados[n]}\n" for n in nomes), ";".join(nomes), hash_corpo])
    escopo = f"{dia}/{regiao}/{servico}/aws4_request"
    a_assinar = "\n".join(["AWS4-HMAC-SHA256", data_hora, escopo, hashlib.sha256(pedido_canonico.encode("utf-8")).hexdigest()])
    k = _hmac(_hmac(_hmac(_hmac(("AWS4" + segredo).encode("utf-8"), dia), regiao), servico), "aws4_request")
    assinatura = hmac.new(k, a_assinar.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"AWS4-HMAC-SHA256 Credential={chave}/{escopo}, SignedHeaders={';'.join(nomes)}, Signature={assinatura}"


@dataclass(frozen=True)
class ConfigS3:
    endpoint: str                    # vazio = AWS na região; senão URL base, como https://s3.exemplo.com.br
    balde: str
    regiao: str = "us-east-1"
    chave_acesso: str = ""
    segredo: str = ""
    estilo_caminho: str = "auto"     # "auto" (caminho fora da AWS, virtual na AWS), "sim" ou "nao"
    enderecos_privados: bool = False # permite endpoint em rede interna/própria máquina (e http só nesse caso)
    ca: str = ""                     # CA extra (arquivo PEM); o TLS é sempre verificado
    timeout_s: float = 60.0

    @classmethod
    def da_config(cls, cfg) -> "ConfigS3":
        return cls(endpoint=cfg.s3_endpoint, balde=cfg.s3_balde, regiao=cfg.s3_regiao, chave_acesso=cfg.s3_chave_acesso,
                   segredo=cfg.s3_segredo, estilo_caminho=cfg.s3_estilo_caminho, enderecos_privados=cfg.s3_enderecos_privados,
                   ca=cfg.s3_ca, timeout_s=cfg.s3_timeout_s)


def _ip_privado(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified


class ClienteS3:
    def __init__(self, cfg: ConfigS3, *, transporte: httpx.BaseTransport | None = None, resolver=socket.getaddrinfo,
                 relogio=lambda: datetime.now(timezone.utc), espera=time.sleep) -> None:
        if not cfg.chave_acesso or not cfg.segredo:
            raise ErroConfigS3("informe a chave de acesso e o segredo do S3 (AUTOSPDF_S3_CHAVE_ACESSO e AUTOSPDF_S3_SEGREDO_ARQUIVO)")
        if not _BALDE.match(cfg.balde or "") or ".." in cfg.balde or re.fullmatch(r"[\d.]+", cfg.balde):
            raise ErroConfigS3("nome de balde inválido: use de 3 a 63 letras minúsculas, números, ponto ou hífen (AUTOSPDF_S3_BALDE)")
        if cfg.estilo_caminho not in ("auto", "sim", "nao"):
            raise ErroConfigS3("AUTOSPDF_S3_ESTILO_CAMINHO deve ser auto, sim ou nao")
        if not _REGIAO.match(cfg.regiao or ""):
            raise ErroConfigS3("região do S3 inválida (AUTOSPDF_S3_REGIAO), por exemplo us-east-1 ou sa-east-1")
        self.cfg = cfg
        self._a_conferir = None
        if cfg.endpoint:
            u = urlsplit(cfg.endpoint.rstrip("/"))
            if u.scheme not in ("https", "http") or not u.hostname or u.username or u.password or u.path or u.query or u.fragment:
                raise ErroConfigS3("endpoint do S3 inválido: use só esquema, servidor e porta, como https://s3.exemplo.com.br")
            self._resolver, self._a_conferir = resolver, (u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80))
            try:
                self._conferir_endereco()
            except OSError:      # o serviço pode subir depois (MinIO na rede interna): confere no primeiro pedido
                log.warning("endpoint do S3 sem resolução na partida (%s); conferido de novo no primeiro pedido", u.hostname)
            self._esquema, self._servidor = u.scheme, u.hostname + (f":{u.port}" if u.port and u.port != (443 if u.scheme == "https" else 80) else "")
            caminho = cfg.estilo_caminho != "nao"
        else:
            self._esquema, self._servidor = "https", f"s3.{cfg.regiao}.amazonaws.com"
            caminho = cfg.estilo_caminho == "sim"
        if not caminho and "." in cfg.balde and self._esquema == "https":
            raise ErroConfigS3("balde com ponto no nome só funciona com AUTOSPDF_S3_ESTILO_CAMINHO=sim (o certificado do provedor não cobre o nome)")
        self._estilo_caminho = caminho
        self._relogio, self._espera = relogio, espera
        verificar = ssl.create_default_context(cafile=cfg.ca) if cfg.ca else True
        self._http = httpx.Client(transport=transporte, verify=verificar, follow_redirects=False, trust_env=False,
                                  timeout=httpx.Timeout(cfg.timeout_s, connect=10.0), headers={"User-Agent": "AutosPDF"})

    def _conferir_endereco(self) -> None:
        """Recusa endpoint privado ou desta máquina sem permissão, e http fora da rede interna. OSError = sem resolução."""
        if self._a_conferir is None:
            return
        esquema, servidor, porta = self._a_conferir
        ips = {r[4][0] for r in self._resolver(servidor, porta, proto=socket.IPPROTO_TCP)}
        privado = any(_ip_privado(ip) for ip in ips)
        if privado and not self.cfg.enderecos_privados:
            raise ErroConfigS3("o endpoint do S3 aponta para endereço privado ou desta máquina; se for um serviço seu na rede "
                               "interna, defina AUTOSPDF_S3_ENDERECOS_PRIVADOS=true")
        if esquema == "http" and not privado:
            raise ErroConfigS3("use https no endpoint do S3 (http só é aceito em rede interna, com AUTOSPDF_S3_ENDERECOS_PRIVADOS=true)")
        self._a_conferir = None

    @property
    def endpoint(self) -> str:
        return f"{self._esquema}://{self._servidor}" if self.cfg.endpoint else ""

    def _alvo(self, chave: str | None) -> tuple[str, str]:
        if chave is not None and not (_CHAVE.match(chave) and ".." not in chave.split("/") and len(chave) <= 900):
            raise ValueError("chave de objeto inválida")
        sufixo = "/" + quote(chave, safe="/" + _SEGURO) if chave else ""
        if self._estilo_caminho:
            return self._servidor, f"/{self.cfg.balde}{sufixo}"
        return f"{self.cfg.balde}.{self._servidor}", sufixo or "/"

    def _pedir(self, metodo: str, chave: str | None, corpo=b"", limite: int | None = None, saida=None) -> tuple[int, bytes]:
        """`saida`: arquivo que recebe o objeto de um GET, em vez de ele voltar inteiro na memória. `corpo`: bytes ou um arquivo,
        que é lido em blocos."""
        servidor, caminho = self._alvo(chave)
        try:
            self._conferir_endereco()
        except OSError as e:
            raise ErroS3(0, "DNS", metodo, "sem conexão com o S3 (o endpoint não foi resolvido)") from e
        url = f"{self._esquema}://{servidor}{caminho}"
        hash_corpo, tamanho = _resumo(corpo)
        ultimo: ErroS3 | None = None
        for tentativa in range(_TENTATIVAS):
            if tentativa:
                self._espera(0.5 * 2 ** (tentativa - 1))
            quando = self._relogio()
            cab = {"host": servidor, "x-amz-date": quando.strftime("%Y%m%dT%H%M%SZ"), "x-amz-content-sha256": hash_corpo}
            cab["authorization"] = assinar_v4(metodo, caminho, {}, cab, hash_corpo, self.cfg.chave_acesso, self.cfg.segredo,
                                              self.cfg.regiao, quando)
            try:
                conteudo = corpo if isinstance(corpo, bytes) else _blocos(corpo)
                if metodo == "PUT" and conteudo is not corpo:   # sem o tamanho o envio sairia em pedaços, que o S3 recusa
                    cab["content-length"] = str(tamanho)
                with self._http.stream(metodo, url, headers=cab, content=conteudo if metodo == "PUT" else None) as r:
                    if r.status_code in _TEMPORARIOS:
                        ultimo = ErroS3(r.status_code, _codigo(r.read()[:4096]), metodo, "o S3 está indisponível no momento")
                        continue
                    if r.status_code >= 300:
                        return r.status_code, r.read()[:4096] if metodo != "HEAD" else b""
                    if metodo in ("HEAD", "DELETE", "PUT"):
                        return r.status_code, b""
                    teto = limite if limite is not None else 2 * 1024 ** 3
                    declarado = r.headers.get("content-length")
                    if declarado and declarado.isdigit() and int(declarado) > teto:
                        raise ErroS3(r.status_code, "TamanhoInesperado", metodo, "objeto maior que o esperado no S3")
                    partes, total = [], 0
                    if saida is not None:   # uma tentativa anterior pode ter parado no meio
                        saida.seek(0)
                        saida.truncate()
                    for bloco in r.iter_bytes():
                        total += len(bloco)
                        if total > teto:
                            raise ErroS3(r.status_code, "TamanhoInesperado", metodo, "objeto maior que o esperado no S3")
                        partes.append(bloco) if saida is None else saida.write(bloco)
                    return r.status_code, b"".join(partes)
            except httpx.TransportError as e:
                ultimo = ErroS3(0, type(e).__name__, metodo, "sem conexão com o S3")
        assert ultimo is not None
        raise ultimo

    def _falha(self, metodo: str, status: int, corpo: bytes) -> ErroS3:
        return ErroS3(status, _codigo(corpo) or ("Redirecionamento" if 300 <= status < 400 else "Erro"), metodo)

    def gravar(self, chave: str, dados) -> None:
        """`dados`: bytes ou um arquivo aberto para leitura."""
        status, corpo = self._pedir("PUT", chave, dados)
        if status >= 300:
            raise self._falha("PUT", status, corpo)

    def baixar(self, chave: str, saida, limite: int | None = None) -> None:
        self.ler(chave, limite, saida)

    def ler(self, chave: str, limite: int | None = None, saida=None) -> bytes:
        status, corpo = self._pedir("GET", chave, limite=limite, saida=saida)
        if status == 404 and _codigo(corpo) in ("NoSuchKey", ""):
            raise FileNotFoundError(chave)
        if status >= 300:
            raise self._falha("GET", status, corpo)
        return corpo

    def existe(self, chave: str) -> bool:
        status, corpo = self._pedir("HEAD", chave)
        if status == 404:
            return False
        if status >= 300:
            raise self._falha("HEAD", status, corpo)
        return True

    def remover(self, chave: str) -> None:
        status, corpo = self._pedir("DELETE", chave)
        if status >= 300 and status != 404:
            raise self._falha("DELETE", status, corpo)

    def verificar(self) -> None:
        """Confere que o balde existe e aceita as credenciais (HEAD no balde)."""
        status, corpo = self._pedir("HEAD", None)
        if status >= 300:
            raise ErroS3(status, "NoSuchBucket" if status == 404 else _codigo(corpo) or "Erro", "HEAD",
                         "o balde não existe" if status == 404 else "")

    def criar_balde(self) -> None:
        """Só para preparar instâncias de teste; a plataforma nunca cria baldes."""
        corpo = b""
        if self.cfg.regiao != "us-east-1":
            corpo = (f'<CreateBucketConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                     f"<LocationConstraint>{self.cfg.regiao}</LocationConstraint></CreateBucketConfiguration>").encode()
        status, resposta = self._pedir("PUT", None, corpo)
        if status >= 300 and _codigo(resposta) != "BucketAlreadyOwnedByYou":
            raise self._falha("PUT", status, resposta)

    def fechar(self) -> None:
        self._http.close()


def _blocos(arquivo):
    arquivo.seek(0)
    while bloco := arquivo.read(1024 * 1024):
        yield bloco


def _resumo(corpo) -> tuple[str, int]:
    h, n = hashlib.sha256(), 0
    for bloco in (corpo,) if isinstance(corpo, bytes) else _blocos(corpo):
        h.update(bloco)
        n += len(bloco)
    return h.hexdigest(), n


def _codigo(corpo: bytes) -> str:
    m = re.search(rb"<Code>([A-Za-z0-9.]{1,64})</Code>", corpo or b"")
    return m.group(1).decode() if m else ""
