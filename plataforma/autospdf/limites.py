"""Quanto do corpo de um pedido é lido antes de saber quem pede (ADR 66).

O FastAPI lê e interpreta o corpo inteiro antes das dependências, inclusive a que confere o login. Sem este limite, um
pedido anônimo de 100 MB de JSON viraria gigabytes de objetos na memória da plataforma. Aqui os bytes são contados conforme
chegam (o Content-Length pode faltar ou mentir):

- até LIVRE, qualquer pedido;
- acima disso, só com credencial válida, até JSON_AUTENTICADO ou, nas rotas que recebem arquivos, até o máximo delas.
"""

from __future__ import annotations

import re
from typing import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import Response

LIVRE = 1024 * 1024
JSON_AUTENTICADO = 4 * 1024 * 1024   # 65.536 correções de OCR e a proposta de edição de parágrafos cabem aqui
FOLGA_MULTIPART = 1024 * 1024        # cabeçalhos e campos em volta do arquivo
# Anexos novos vão em base64 dentro do JSON, até 15 MB somados (anexos.MAX_TOTAL); a folga deixa a rota explicar o excesso.
ANEXOS = "/api/v1/operacoes/adicionar_anexos"
JSON_ANEXOS = 22 * 1024 * 1024

# Rotas que recebem arquivo (multipart). Uma rota nova de envio entra aqui (há um teste que confere).
ENVIOS = re.compile(r"/api/v1/(?:arquivos(?:/(?:de-imagens|de-office|de-documento))?|arquivos/[^/]+/versoes"
                    r"|celular/[^/]+/arquivos|certificados)")


def e_envio(metodo: str, caminho: str) -> bool:
    return metodo == "POST" and ENVIOS.fullmatch(caminho) is not None


def teto(metodo: str, caminho: str, max_envio: int) -> int:
    if e_envio(metodo, caminho):
        return max_envio + FOLGA_MULTIPART
    return JSON_ANEXOS if metodo == "POST" and caminho == ANEXOS else JSON_AUTENTICADO


class CorpoRecusado(Exception):
    """Interrompe a leitura; a resposta já está decidida."""


class LimiteDeCorpo:
    """`conferir(pedido)` devolve None se a credencial vale, ou a resposta de recusa. `grande(pedido)` é a resposta 413."""

    def __init__(self, app, *, max_envio: int, conferir: Callable[[Request], Awaitable[Response | None]],
                 grande: Callable[[Request], Response]) -> None:
        self.app, self.max_envio, self.conferir, self.grande = app, max_envio, conferir, grande

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        pedido = Request(scope)
        maximo = teto(scope["method"], scope["path"], self.max_envio)
        conferido, recusa, comecou, lidos = False, None, False, 0

        async def avaliar(tamanho: int) -> Response | None:
            nonlocal conferido
            if tamanho > maximo:
                return self.grande(pedido)
            if tamanho > LIVRE and not conferido:
                conferido = True
                return await self.conferir(pedido)
            return None

        declarado = pedido.headers.get("content-length", "")
        if declarado.isdigit():
            recusa = await avaliar(int(declarado))
            if recusa is not None:
                return await recusa(scope, receive, send)

        async def receber():
            nonlocal lidos, recusa
            m = await receive()
            if m["type"] == "http.request":
                lidos += len(m.get("body", b""))
                recusa = recusa or await avaliar(lidos)
                if recusa is not None:
                    raise CorpoRecusado
            return m

        async def enviar(m) -> None:
            nonlocal comecou
            if recusa is not None and not comecou:
                return   # o que a rota responderia à leitura interrompida; vale a recusa, abaixo
            comecou = True
            await send(m)

        try:
            await self.app(scope, receber, enviar)
        except CorpoRecusado:
            if comecou:
                raise
        if recusa is not None and not comecou:
            await recusa(scope, receive, send)
