"""Quanto de documento cabe ao mesmo tempo na memória e no disco temporário do processo que atende a todos (ADR 73).

Baixar e mostrar miniaturas não carregam o arquivo (armazenamento.Conteudo). O que precisa dele inteiro (ler com o pypdf,
marcar, mandar para uma nuvem, receber um envio) reserva antes a memória que vai usar. Sem lugar, espera um pouco e depois
pede para tentar de novo: alguns arquivos grandes ao mesmo tempo não podem derrubar a plataforma de todo mundo.
"""

from __future__ import annotations

import ctypes
import gc
import io
import os
import secrets
import sys
import tempfile
import threading
from contextlib import contextmanager

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .armazenamento import ErroIntegridade

MB = 1024 * 1024
ISENTO = MB          # até aqui não há reserva: o número de pedidos simultâneos já limita a soma
TENTAR_DEPOIS_S = 5  # Retry-After da recusa


def devolver_ao_sistema() -> None:
    """Depois de um arquivo grande. Os leitores de PDF têm ciclos de referências, e no Linux o que o Python solta fica com o
    alocador: sem isto, um trabalhador parado continuava com 860 MB depois de dividir um PDF de 300 MB."""
    gc.collect()
    if sys.platform == "linux":
        try:
            ctypes.CDLL(None).malloc_trim(0)
        except (OSError, AttributeError):   # outra biblioteca C: fica como estava
            pass


class Ocupado(Exception):
    """Não há lugar agora para mais este arquivo."""

    codigo = "servidor_ocupado"
    mensagem = "O servidor está ocupado com outros arquivos. Tente de novo em instantes."


class Fila:
    """Quem espera segura um dos atendentes do servidor (40, no Starlette). A fila é uma só para a memória, o disco, o núcleo e
    os pedidos iguais, e tem fim, no total e por conta: assim sempre sobra quem atenda os outros, o login inclusive."""

    def __init__(self, maximo: int = 24, por_dono: int = 8) -> None:
        self.maximo, self._por_dono = maximo, por_dono
        self._trava, self._esperando = threading.Lock(), []

    @contextmanager
    def lugar(self, dono=None):
        with self._trava:
            if len(self._esperando) >= self.maximo or self._esperando.count(dono) >= self._por_dono:
                raise Ocupado
            self._esperando.append(dono)
        try:
            yield
        finally:
            with self._trava:
                self._esperando.remove(dono)


class Reserva:
    def __init__(self, orcamento: "Orcamento | None", dono, n: int) -> None:
        self._orcamento, self._dono, self._n = orcamento, dono, n

    def soltar(self) -> None:
        orcamento, self._orcamento = self._orcamento, None
        if orcamento is not None:
            orcamento._devolver(self._dono, self._n)

    def __enter__(self) -> "Reserva":
        return self

    def __exit__(self, *_) -> None:
        self.soltar()

    def __del__(self) -> None:   # resposta interrompida antes de começar: ninguém mais chamaria soltar()
        self.soltar()


class Orcamento:
    """Bytes que podem estar em uso ao mesmo tempo. Uma conta fica com metade, no máximo, para não parar as outras. Um pedido
    maior que o limite não é recusado para sempre: espera ficar sozinho."""

    def __init__(self, total: int, *, espera_s: float = 20.0, fila: Fila | None = None) -> None:
        self.total, self._espera_s, self._fila = total, espera_s, fila or Fila()
        self._mudou = threading.Condition(threading.RLock())   # RLock: __del__ de outra reserva pode rodar aqui dentro
        self.usado = 0
        self._por_dono: dict = {}

    def _cabe(self, dono, n: int) -> bool:
        do_dono = self._por_dono.get(dono, 0)
        return (self.usado == 0 or self.usado + n <= self.total) and (do_dono == 0 or do_dono + n <= self.total // 2)

    def reservar(self, tamanho: int, dono=None, *, esperar: bool = True) -> Reserva:
        if tamanho <= ISENTO:
            return Reserva(None, dono, 0)
        n = min(tamanho, self.total)
        with self._mudou:
            if self._cabe(dono, n):
                return self._ocupar(dono, n)
        if not esperar:
            raise Ocupado
        with self._fila.lugar(dono), self._mudou:   # nesta ordem: ninguém pede lugar na fila segurando a trava do orçamento
            if not self._mudou.wait_for(lambda: self._cabe(dono, n), self._espera_s):
                raise Ocupado
            return self._ocupar(dono, n)

    def _ocupar(self, dono, n: int) -> Reserva:
        self.usado += n
        self._por_dono[dono] = self._por_dono.get(dono, 0) + n
        return Reserva(self, dono, n)

    def _devolver(self, dono, n: int) -> None:
        with self._mudou:
            self.usado -= n
            self._por_dono[dono] -= n
            if not self._por_dono[dono]:
                del self._por_dono[dono]
            self._mudou.notify_all()


class _Vez:
    def __init__(self) -> None:
        self.trava, self.dentro, self.recusado = threading.Lock(), 0, False


class UmPorVez:
    """Pedidos iguais ao mesmo tempo: um calcula e os outros esperam o resultado, em vez de cada um abrir o arquivo. A espera tem
    prazo e fila. Se quem calculava não conseguiu lugar, os que esperavam recebem a mesma recusa: tentar um depois do outro
    somaria uma espera inteira por pedido."""

    def __init__(self, fila: Fila | None = None, *, espera_s: float = 30.0) -> None:
        self._fila, self._espera_s = fila or Fila(), espera_s
        self._trava, self._chaves = threading.Lock(), {}

    @contextmanager
    def fazendo(self, chave: str, dono=None):
        with self._trava:
            vez = self._chaves.setdefault(chave, _Vez())
            vez.dentro += 1
        try:
            if not vez.trava.acquire(blocking=False):
                with self._fila.lugar(dono):
                    if not vez.trava.acquire(timeout=self._espera_s):
                        raise Ocupado
            try:
                if vez.recusado:
                    raise Ocupado
                yield
            except Ocupado:
                vez.recusado = True
                with self._trava:   # quem chegar agora começa de novo
                    if self._chaves.get(chave) is vez:
                        del self._chaves[chave]
                raise
            finally:
                vez.trava.release()
        finally:
            with self._trava:
                vez.dentro -= 1
                if not vez.dentro and self._chaves.get(chave) is vez:
                    del self._chaves[chave]


class EnvioTemporario:
    """Onde um arquivo que chega espera até o envio terminar: na memória até `max_size` e, acima disso, num arquivo temporário
    do disco, cifrado com uma chave que só existe aqui. Quem envia devagar não segura memória. Substitui o
    SpooledTemporaryFile do Starlette, que gravaria o PDF aberto em /tmp (na instalação com Docker, a própria memória).

    Escreve-se tudo, volta-se ao início e lê-se em ordem; a etiqueta do GCM é conferida quando a leitura chega ao fim."""

    def __init__(self, max_size: int = MB, dir=None) -> None:
        self._max_size, self._dir = max_size, dir
        self._rolled = False   # nomes que o UploadFile do Starlette consulta
        self._memoria: io.BytesIO | None = io.BytesIO()
        self._arquivo = None
        self.tamanho = self._pos = 0
        self.closed = False

    def write(self, dados: bytes) -> int:
        if self._pos != self.tamanho:
            raise io.UnsupportedOperation("escrita só no fim")
        if self._memoria is not None and self.tamanho + len(dados) > self._max_size:
            self._ir_para_o_disco()
        if self._memoria is not None:
            self._memoria.write(dados)
        elif self._cifra is None:
            raise io.UnsupportedOperation("escrita depois da leitura")
        else:
            self._arquivo.write(self._cifra.update(dados))
        self.tamanho += len(dados)
        self._pos = self.tamanho
        return len(dados)

    def _ir_para_o_disco(self) -> None:
        self._rolled = True
        self._chave, self._nonce, self._etiqueta = secrets.token_bytes(32), secrets.token_bytes(12), None
        self._cifra = Cipher(algorithms.AES(self._chave), modes.GCM(self._nonce)).encryptor()
        self._arquivo = tempfile.TemporaryFile(dir=self._dir)
        self._arquivo.write(self._cifra.update(self._memoria.getbuffer()))
        self._memoria = None

    def reiniciar(self) -> None:
        """Volta ao estado vazio (uma importação que recomeça do zero)."""
        self.close()
        self.__init__(self._max_size, self._dir)

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, de: int = os.SEEK_SET) -> int:
        if self._memoria is not None:
            self._pos = self._memoria.seek(pos, de)
            return self._pos
        if (de == os.SEEK_CUR and pos == 0) or (de == os.SEEK_SET and pos == self._pos and pos):
            return self._pos
        if de != os.SEEK_SET or pos != 0:
            raise io.UnsupportedOperation("só volta ao início")
        if self._cifra is not None:
            self._cifra.finalize()
            self._etiqueta, self._cifra = self._cifra.tag, None
        self._arquivo.seek(0)
        self._decifra = Cipher(algorithms.AES(self._chave), modes.GCM(self._nonce)).decryptor()
        self._pos = 0
        return 0

    def read(self, n: int | None = -1) -> bytes:
        if self._memoria is not None:
            dados = self._memoria.read(-1 if n is None else n)
            self._pos = self._memoria.tell()
            return dados
        falta = self.tamanho - self._pos
        n = falta if n is None or n < 0 else min(n, falta)
        if n and self._cifra is not None:
            raise io.UnsupportedOperation("volte ao início antes de ler")
        saida = io.BytesIO()
        while n:
            bloco = self._arquivo.read(min(n, 256 * 1024))
            if not bloco:
                raise ErroIntegridade("arquivo temporário incompleto")
            saida.write(self._decifra.update(bloco))
            n -= len(bloco)
            self._pos += len(bloco)
            if self._pos == self.tamanho:
                try:
                    self._decifra.finalize_with_tag(self._etiqueta)
                except InvalidTag as e:
                    raise ErroIntegridade("arquivo temporário não confere") from e
        return saida.getvalue()

    def close(self) -> None:
        self.closed = True
        self._memoria = self._memoria and io.BytesIO()
        if self._arquivo is not None:
            self._arquivo.close()

    def __enter__(self) -> "EnvioTemporario":
        return self

    def __exit__(self, *_) -> None:
        self.close()


def envios_no_disco(dir_temp) -> None:
    """Os arquivos dos formulários que o Starlette lê passam a esperar num EnvioTemporario."""
    from starlette import formparsers
    formparsers.SpooledTemporaryFile = lambda max_size=0: EnvioTemporario(max_size or MB, dir_temp)
