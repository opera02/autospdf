"""O que o serviço de consultas guarda para não pedir de novo às fontes (VER-01, ADR 92): só dado público delas, com validade.

Número de processo nunca entra: ele diria em que causas o escritório trabalha. A guarda é descartável: se o arquivo se estragar, é
refeito vazio, e uma falha dela não impede a consulta.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

MAX_LINHAS = 5_000
_PROCESSO = re.compile(r"\d{7}\D?\d{2}\D?\d{4}\D?\d\D?\d{2}\D?\d{4}")


class Guarda:
    def __init__(self, pasta: Path | None, *, relogio: Callable[[], float] = time.time) -> None:
        self.relogio, self._trava = relogio, threading.RLock()
        self._arquivo = Path(pasta) / "consultas.sqlite" if pasta else None
        try:
            self._abrir()
        except sqlite3.DatabaseError as e:
            if self._arquivo is None or isinstance(e, sqlite3.OperationalError):
                raise
            for sufixo in ("", "-wal", "-shm"):
                self._arquivo.with_name(self._arquivo.name + sufixo).unlink(missing_ok=True)
            self._abrir()

    def _abrir(self) -> None:
        self._c = sqlite3.connect(self._arquivo or ":memory:", check_same_thread=False, timeout=20)
        try:
            self._c.executescript("PRAGMA journal_mode = WAL; PRAGMA synchronous = NORMAL;"
                                  "CREATE TABLE IF NOT EXISTS guardados (chave TEXT PRIMARY KEY, valor BLOB NOT NULL, vence REAL NOT NULL);")
        except sqlite3.DatabaseError:
            self._c.close()
            raise

    @contextmanager
    def conexao(self) -> Iterator[sqlite3.Connection]:
        """`with guarda.conexao() as c`: uma transação, de um fio de cada vez; grava ao sair e desfaz se der erro."""
        with self._trava, self._c:
            yield self._c

    def obter(self, chave: str) -> dict | None:
        try:
            with self._trava:
                linha = self._c.execute("SELECT valor FROM guardados WHERE chave = ? AND vence > ?", (chave, self.relogio())).fetchone()
            return json.loads(zlib.decompress(linha[0])) if linha else None
        except (sqlite3.Error, zlib.error, ValueError) as e:
            return _avisar(e)

    def gravar(self, chave: str, valor: dict, dias: float) -> None:
        if _PROCESSO.search(chave):
            raise ValueError("número de processo não pode ser guardado")
        dados, agora = zlib.compress(json.dumps(valor, ensure_ascii=False).encode("utf-8"), 6), self.relogio()
        try:
            with self.conexao() as c:
                c.execute("DELETE FROM guardados WHERE vence <= ?", (agora,))
                c.execute("INSERT OR REPLACE INTO guardados VALUES (?, ?, ?)", (chave, dados, agora + dias * 86400))
                c.execute("DELETE FROM guardados WHERE chave IN (SELECT chave FROM guardados ORDER BY vence DESC LIMIT -1 OFFSET ?)", (MAX_LINHAS,))
        except sqlite3.Error as e:
            _avisar(e)

    def fechar(self) -> None:
        with self._trava:
            self._c.close()


def _avisar(e: Exception) -> None:
    sys.stderr.write(f"consultas guarda {type(e).__name__}\n")      # só o tipo do erro: a chave diz o que foi consultado
