"""S3 simulado em memória (httpx.MockTransport) para os testes do armazenamento S3 (ADR 59).

Confere a assinatura de cada pedido recalculando-a a partir do que o httpx de fato enviou (método, caminho, consulta e
cabeçalhos assinados): pega diferenças entre o que se assina e o que vai pela rede, como a porta no Host ou a
codificação do caminho. A correção do algoritmo em si é conferida pelos exemplos publicados da AWS e pelo MinIO real.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from urllib.parse import parse_qsl, unquote

import httpx

from autospdf.adaptadores.s3 import assinar_v4


def resolver_publico(host, porta, *a, **k):
    return [(2, 1, 6, "", ("52.216.8.10", porta))]


def resolver_privado(host, porta, *a, **k):
    return [(2, 1, 6, "", ("10.0.0.5", porta))]


class S3Simulado:
    def __init__(self, balde: str = "balde-teste", chave: str = "CHAVETESTE", segredo: str = "segredo-de-teste-123",
                 regiao: str = "us-east-1", estilo_caminho: bool = True) -> None:
        self.balde, self.chave, self.segredo, self.regiao, self.estilo_caminho = balde, chave, segredo, regiao, estilo_caminho
        self.objetos: dict[str, bytes] = {}
        self.pedidos: list[httpx.Request] = []
        self.falhas: list[int] = []          # respostas de erro a devolver antes de atender
        self.substituto = None               # função(pedido) -> httpx.Response, para casos especiais
        self.corpo_get_extra = b""           # bytes acrescentados ao responder um GET (resposta maior que o objeto)

    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def _erro(self, status: int, codigo: str) -> httpx.Response:
        return httpx.Response(status, content=f"<?xml version=\"1.0\"?><Error><Code>{codigo}</Code><Message>m</Message></Error>".encode(),
                              headers={"Content-Type": "application/xml"})

    def _confere_assinatura(self, pedido: httpx.Request) -> bool:
        aut = pedido.headers.get("authorization", "")
        m = re.fullmatch(r"AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([^/]+)/s3/aws4_request, SignedHeaders=([a-z0-9;-]+), Signature=([0-9a-f]{64})", aut)
        if not m or m.group(1) != self.chave or m.group(3) != self.regiao:
            return False
        assinados = m.group(4).split(";")
        if "host" not in assinados or "x-amz-date" not in assinados or "x-amz-content-sha256" not in assinados:
            return False
        if hashlib.sha256(pedido.content).hexdigest() != pedido.headers["x-amz-content-sha256"]:
            return False
        quando = datetime.strptime(pedido.headers["x-amz-date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        cab = {k: pedido.headers[k] for k in assinados}
        consulta = dict(parse_qsl(pedido.url.query.decode(), keep_blank_values=True))
        esperado = assinar_v4(pedido.method, pedido.url.raw_path.split(b"?")[0].decode(), consulta, cab,
                              pedido.headers["x-amz-content-sha256"], self.chave, self.segredo, self.regiao, quando)
        return esperado == aut

    def __call__(self, pedido: httpx.Request) -> httpx.Response:
        self.pedidos.append(pedido)
        if self.substituto:
            r = self.substituto(pedido)
            if r is not None:
                return r
        if self.falhas:
            return self._erro(self.falhas.pop(0), "SlowDown")
        if not self._confere_assinatura(pedido):
            return self._erro(403, "SignatureDoesNotMatch")
        caminho = unquote(pedido.url.raw_path.split(b"?")[0].decode())
        if self.estilo_caminho:
            partes = caminho.lstrip("/").split("/", 1)
            balde, chave = partes[0], (partes[1] if len(partes) > 1 else "")
        else:
            balde, chave = pedido.url.host.split(".", 1)[0], caminho.lstrip("/")
        if balde != self.balde:
            return self._erro(404, "NoSuchBucket")
        if not chave:
            if pedido.method == "HEAD":
                return httpx.Response(200)
            if pedido.method == "PUT":
                return self._erro(409, "BucketAlreadyOwnedByYou")
            return self._erro(400, "InvalidRequest")
        if pedido.method == "PUT":
            self.objetos[chave] = pedido.content
            return httpx.Response(200, headers={"ETag": '"' + hashlib.md5(pedido.content).hexdigest() + '"'})
        if pedido.method in ("GET", "HEAD"):
            if chave not in self.objetos:
                return self._erro(404, "NoSuchKey") if pedido.method == "GET" else httpx.Response(404)
            corpo = self.objetos[chave] + (self.corpo_get_extra if pedido.method == "GET" else b"")
            return httpx.Response(200, content=corpo if pedido.method == "GET" else b"",
                                  headers={"Content-Length": str(len(corpo))})
        if pedido.method == "DELETE":
            self.objetos.pop(chave, None)
            return httpx.Response(204)
        return self._erro(405, "MethodNotAllowed")
