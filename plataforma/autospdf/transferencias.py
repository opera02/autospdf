"""Cópias entre a plataforma e as nuvens da pessoa, fora do pedido que as começou (ADR 83).

Trazer ou levar centenas de MB passa do prazo de um proxy na frente da instalação. A cópia corre numa linha deste processo, e o
pedido espera por ela alguns segundos: se terminou, responde como sempre; se não, responde 202 com o número dela, que a tela
consulta. A linha do banco mostra o andamento em qualquer servidor do conjunto e serve para cancelar: apagada, a cópia para. Se o
servidor cair no meio, a cópia não continua sozinha e aparece como interrompida."""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

from . import memoria
from .envios import ErroEnvio

log = logging.getLogger("autospdf.transferencias")

SIMULTANEAS = 6      # neste processo; cada envio tem uma parte de 10 MB na memória por vez
POR_PESSOA = 3
ESPERA_S = 15        # quanto o pedido espera antes de responder 202
CONFERIR_S = 2.0     # de quanto em quanto tempo a cópia grava o andamento e confere se ainda pode continuar
SEM_SINAL_S = 120    # sem sinal por este tempo, o servidor que copiava caiu
GUARDAR_H = 24       # o resultado que ninguém veio buscar
_PARADA = f"atualizado_em < now() - interval '{SEM_SINAL_S} seconds'"
_INTERROMPIDA = {"status": 503, "codigo": "interrompida", "mensagem": "O servidor parou no meio da cópia. Comece de novo."}


class Cancelada(ErroEnvio):
    def __init__(self) -> None:
        super().__init__(409, "cancelada", "A cópia foi cancelada.")


class Interrompida(ErroEnvio):
    def __init__(self) -> None:
        super().__init__(**_INTERROMPIDA)


class Andamento:
    """O que a cópia chama enquanto anda. Interrompe-a se foi cancelada, se quem pediu perdeu o acesso ou se o servidor vai parar."""

    def __init__(self, gerente: "Transferencias", tid: uuid.UUID, reconferir: Callable[[Any], Any]) -> None:
        self._g, self._id, self._reconferir, self._proxima = gerente, tid, reconferir, 0.0

    def __call__(self, feito: int, *, ja: bool = False) -> None:
        if self._g.parando.is_set():
            raise Interrompida
        agora = time.monotonic()
        if agora < self._proxima and not ja:
            return
        self._proxima = agora + CONFERIR_S
        with self._g.banco.conexao() as c:
            self._reconferir(c)
            self._mudar(c, "feito = %s", feito)

    def comecou(self, tamanho: int | None, nome: str | None) -> None:
        with self._g.banco.conexao() as c:
            self._mudar(c, "feito = 0, tamanho = %s, nome = coalesce(%s, nome)", tamanho, nome)

    def terminou(self, c, resultado: dict) -> None:
        """Na mesma transação do que a cópia produziu: cancelada antes disso, nada fica; depois, o cancelamento chega tarde."""
        self._mudar(c, "estado = 'concluida', feito = coalesce(tamanho, feito), resultado = %s", json.dumps(resultado))

    def _mudar(self, c, campos: str, *valores) -> None:
        if not c.execute(f"UPDATE transferencias SET {campos}, atualizado_em = now() WHERE id = %s AND estado = 'andando'",
                         (*valores, self._id)).rowcount:
            raise Cancelada


class Chegada:
    """Onde o arquivo de fora espera até chegar inteiro: cifrado, no disco temporário (memoria.EnvioTemporario). O lugar no disco é
    pedido quando o provedor informa o tamanho, antes de baixar."""

    def __init__(self, arm, dono, maximo: int, conferir_espaco: Callable[[int], None], andamento: Andamento) -> None:
        self._arm, self._dono, self._maximo, self._conferir, self._andamento = arm, dono, maximo, conferir_espaco, andamento
        self._reserva, self._arquivo = None, memoria.EnvioTemporario(dir=arm.dir_temp)

    @property
    def tamanho(self) -> int:
        return self._arquivo.tamanho

    def comecar(self, tamanho: int | None, nome: str | None = None) -> None:
        self._soltar()
        if tamanho:
            self._conferir(tamanho)
        self._reserva = self._arm.disco.reservar(tamanho or self._maximo, self._dono)
        self._andamento.comecou(tamanho, nome)

    def reiniciar(self) -> None:
        self._arquivo.reiniciar()

    def write(self, dados: bytes) -> int:
        n = self._arquivo.write(dados)
        self._andamento(self._arquivo.tamanho)
        return n

    def blocos(self, tamanho: int = 256 * 1024):
        self._arquivo.seek(0)
        while bloco := self._arquivo.read(tamanho):
            yield bloco

    def _soltar(self) -> None:
        reserva, self._reserva = self._reserva, None
        if reserva is not None:
            reserva.soltar()

    def __enter__(self) -> "Chegada":
        return self

    def __exit__(self, *_) -> None:
        self._arquivo.close()
        self._soltar()


class Transferencias:
    def __init__(self, banco) -> None:
        self.banco, self.parando = banco, threading.Event()
        self.gravando = threading.Lock()   # quem grava segura uma conexão do banco por bastante tempo: um por vez
        self._linhas = ThreadPoolExecutor(SIMULTANEAS, thread_name_prefix="transferencia")
        self._aqui: set[uuid.UUID] = set()

    def comecar(self, *, usuario_id: uuid.UUID, chave_id: uuid.UUID | None, sentido: str, provedor: str, nome: str | None, tamanho: int | None,
                reconferir: Callable[[Any], Any], fazer: Callable[[Andamento], dict], traduzir: Callable[[Exception], dict]) -> tuple[uuid.UUID, Future]:
        tid = uuid.uuid4()
        with self.banco.conexao() as c:
            c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"transferencias:{usuario_id}",))
            n = c.execute(f"SELECT count(*) AS n FROM transferencias WHERE usuario_id = %s AND estado = 'andando' AND NOT {_PARADA}",
                          (usuario_id,)).fetchone()["n"]
            if n >= POR_PESSOA:
                raise ErroEnvio(409, "transferencias_abertas", f"Você já tem {POR_PESSOA} cópias em andamento. Espere uma delas terminar.")
            c.execute("INSERT INTO transferencias (id, usuario_id, chave_id, sentido, provedor, nome, tamanho) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                      (tid, usuario_id, chave_id, sentido, provedor, nome, tamanho))
        self._aqui.add(tid)
        return tid, self._linhas.submit(self._correr, tid, Andamento(self, tid, reconferir), fazer, traduzir)

    def _correr(self, tid: uuid.UUID, andamento: Andamento, fazer, traduzir) -> dict:
        try:
            andamento(0, ja=True)   # esperou a vez na fila: pode ter sido cancelada
            return fazer(andamento)
        except Exception as ex:
            if not isinstance(ex, Cancelada):
                self.banco.executar("UPDATE transferencias SET estado = 'falhou', erro = %s, atualizado_em = now() WHERE id = %s",
                                    (json.dumps(traduzir(ex)), tid))
            raise
        finally:
            self._aqui.discard(tid)

    def sinal(self) -> None:
        """Junto do sinal do servidor: a cópia pode passar minutos sem andar, à espera do provedor."""
        if self._aqui:
            self.banco.executar("UPDATE transferencias SET atualizado_em = now() WHERE id = ANY(%s) AND estado = 'andando'", (list(self._aqui),))

    def parar(self) -> None:
        self.parando.set()
        self._linhas.shutdown(wait=True, cancel_futures=True)


def _minha(usuario_id: uuid.UUID, chave_id: uuid.UUID | None) -> tuple[str, tuple]:
    return ("usuario_id = %s", (usuario_id,)) if chave_id is None else ("usuario_id = %s AND chave_id = %s", (usuario_id, chave_id))


def listar(c, usuario_id: uuid.UUID, chave_id: uuid.UUID | None) -> list[dict]:
    onde, valores = _minha(usuario_id, chave_id)
    return c.execute(f"SELECT *, estado = 'andando' AND {_PARADA} AS parada FROM transferencias WHERE {onde} ORDER BY criado_em", valores).fetchall()


def obter(c, usuario_id: uuid.UUID, chave_id: uuid.UUID | None, tid: str) -> dict:
    onde, valores = _minha(usuario_id, chave_id)
    reg = c.execute(f"SELECT *, estado = 'andando' AND {_PARADA} AS parada FROM transferencias WHERE id::text = %s AND {onde}", (tid, *valores)).fetchone()
    if reg is None:
        raise ErroEnvio(404, "nao_encontrado", "Esta cópia não existe mais.")
    return reg


def apagar(c, usuario_id: uuid.UUID, chave_id: uuid.UUID | None, tid: str) -> str:
    """Cancela a cópia que anda ou esquece a que terminou. Devolve o estado em que ela estava."""
    onde, valores = _minha(usuario_id, chave_id)
    reg = c.execute(f"DELETE FROM transferencias WHERE id::text = %s AND {onde} RETURNING estado", (tid, *valores)).fetchone()
    if reg is None:
        raise ErroEnvio(404, "nao_encontrado", "Esta cópia não existe mais.")
    return reg["estado"]


def publico(reg: dict) -> dict:
    return {"transferencia_id": str(reg["id"]), "sentido": reg["sentido"], "provedor": reg["provedor"], "nome": reg["nome"], "tamanho": reg["tamanho"],
            "feito": reg["feito"], "estado": "falhou" if reg["parada"] else reg["estado"], "resultado": reg["resultado"],
            "erro": _INTERROMPIDA if reg["parada"] else reg["erro"]}


def limpar(banco) -> int:
    with banco.conexao() as c:
        return c.execute(f"DELETE FROM transferencias WHERE atualizado_em < now() - interval '{GUARDAR_H} hours'").rowcount
