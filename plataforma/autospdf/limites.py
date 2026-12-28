"""Quanto do corpo de um pedido é lido antes de saber quem pede (ADR 66).

O FastAPI lê e interpreta o corpo inteiro antes das dependências, inclusive a que confere o login. Sem este limite, um
pedido anônimo de 100 MB de JSON viraria gigabytes de objetos na memória da plataforma. Aqui os bytes são contados conforme
chegam (o Content-Length pode faltar ou mentir):

- até LIVRE, qualquer pedido;
- acima disso, só com credencial válida, até JSON_AUTENTICADO ou, nas rotas que recebem arquivos, até o máximo delas.

Acima de LIVRE, o pedido também reserva o que vai ocupar (memoria.Orcamento, ADR 73): um arquivo espera no disco temporário
enquanto chega e só reserva memória quando chegou inteiro; os demais corpos ficam na memória desde o começo.
"""

from __future__ import annotations

import re
from typing import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import Response

from .memoria import Ocupado, Reserva

LIVRE = 1024 * 1024
JSON_AUTENTICADO = 4 * 1024 * 1024   # 65.536 correções de OCR e a proposta de edição de parágrafos cabem aqui
FOLGA_MULTIPART = 1024 * 1024        # cabeçalhos e campos em volta do arquivo
# Anexos novos e o arquivo só para conferir vão em base64 dentro do JSON, até 15 MB (anexos.MAX_TOTAL); a folga deixa a rota explicar o excesso.
MEMORIA_ENVIO = 2      # vezes o tamanho do arquivo: ele e o que se lê dele para conferir
NUCLEO_AO_MESMO_TEMPO = 256 * 1024 * 1024   # arquivos que as telas mandam juntos ao núcleo: com 12 de 90 MB ele caía (ADR 73)
MEMORIA_JSON = 4       # vezes o tamanho do corpo: os bytes, o texto, os valores e o que sai deles
ANEXOS = {"/api/v1/operacoes/adicionar_anexos", "/api/v1/operacoes/criar_portfolio", "/api/v1/operacoes/verificar_prompts_citacoes"}
JSON_ANEXOS = 22 * 1024 * 1024

# Rotas que recebem arquivo (multipart). Uma rota nova de envio entra aqui (há um teste que confere).
ENVIOS = re.compile(r"/api/v1/(?:arquivos(?:/(?:de-imagens|de-office|de-documento))?|arquivos/[^/]+/versoes"
                    r"|(?:celular/[^/]+/)?envios/[^/]+/partes/[^/]+|celular/[^/]+/arquivos|certificados|admin/icp/(?:propostas|lcrs))")


def e_envio(metodo: str, caminho: str) -> bool:
    return metodo == "POST" and ENVIOS.fullmatch(caminho) is not None


def teto(metodo: str, caminho: str, max_envio: int) -> int:
    if e_envio(metodo, caminho):
        return max_envio + FOLGA_MULTIPART
    return JSON_ANEXOS if metodo == "POST" and caminho in ANEXOS else JSON_AUTENTICADO


class CorpoRecusado(Exception):
    """Interrompe a leitura; a resposta já está decidida."""


class LimiteDeCorpo:
    """`conferir(pedido)` devolve None se a credencial vale, ou a resposta de recusa. `grande(pedido)` é a resposta 413.
    `reservar(pedido, onde, tamanho)` reserva em "disco" ou "memoria" (ou levanta Ocupado, e a resposta é `ocupado(pedido)`)."""

    def __init__(self, app, *, max_envio: int, conferir: Callable[[Request], Awaitable[Response | None]],
                 grande: Callable[[Request], Response], reservar: Callable[[Request, str, int], Awaitable[Reserva]],
                 ocupado: Callable[[Request], Response]) -> None:
        self.app, self.max_envio, self.conferir, self.grande = app, max_envio, conferir, grande
        self.reservar, self.ocupado = reservar, ocupado

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        reservas: list[Reserva] = []
        try:
            await self._atender(scope, receive, send, reservas)
        finally:
            for r in reservas:
                r.soltar()

    async def _atender(self, scope, receive, send, reservas: list[Reserva]) -> None:
        pedido = Request(scope)
        maximo = teto(scope["method"], scope["path"], self.max_envio)
        envio = e_envio(scope["method"], scope["path"])
        declarado = pedido.headers.get("content-length", "")
        conferido, recusa, comecou, lidos = False, None, False, 0

        async def reservar(onde: str, tamanho: int) -> Response | None:
            try:
                reservas.append(await self.reservar(pedido, onde, tamanho))
            except Ocupado:
                return self.ocupado(pedido)
            return None

        async def avaliar(tamanho: int) -> Response | None:
            nonlocal conferido
            if tamanho > maximo:
                return self.grande(pedido)
            if tamanho > LIVRE and not conferido:
                conferido = True
                negado = await self.conferir(pedido)
                if negado is not None:
                    return negado
                esperado = int(declarado) if declarado.isdigit() else maximo
                return await (reservar("disco", esperado) if envio else reservar("memoria", MEMORIA_JSON * esperado))
            return None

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
                if recusa is None and envio and lidos > LIVRE and not m.get("more_body", False):
                    recusa = await reservar("memoria", MEMORIA_ENVIO * lidos)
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
