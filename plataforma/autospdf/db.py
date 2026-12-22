"""Acesso ao PostgreSQL e migrações versionadas do esquema próprio."""

from __future__ import annotations

from contextlib import contextmanager
from importlib import resources
from typing import Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_TRAVA_MIGRACAO = 727_272_001  # advisory lock: réplicas migram uma de cada vez


class Banco:
    def __init__(self, url: str, minimo: int = 1, maximo: int = 10) -> None:
        self.url = url
        # check: confere a conexão antes de entregá-la. Depois de um reinício do banco (com vários servidores, o do
        # principal), as conexões guardadas estão mortas e falhariam o primeiro pedido de cada uma (ADR 60).
        self.pool = ConnectionPool(url, min_size=minimo, max_size=maximo, kwargs={"row_factory": dict_row}, open=True,
                                   check=ConnectionPool.check_connection)

    @contextmanager
    def conexao(self) -> Iterator[psycopg.Connection]:
        with self.pool.connection() as c:
            yield c

    def consultar(self, sql: str, params: tuple | dict = ()) -> list[dict]:
        with self.conexao() as c:
            return c.execute(sql, params).fetchall()

    def um(self, sql: str, params: tuple | dict = ()) -> dict | None:
        with self.conexao() as c:
            return c.execute(sql, params).fetchone()

    def executar(self, sql: str, params: tuple | dict = ()) -> None:
        with self.conexao() as c:
            c.execute(sql, params)

    def fechar(self) -> None:
        self.pool.close()


def migrar(url: str) -> list[str]:
    """Aplica migrações pendentes em ordem. Idempotente e segura com várias réplicas."""
    aplicadas: list[str] = []
    arquivos = sorted(
        (f for f in resources.files("autospdf.migracoes").iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("SELECT pg_advisory_lock(%s)", (_TRAVA_MIGRACAO,))
        try:
            c.execute(
                "CREATE TABLE IF NOT EXISTS esquema_migracoes (versao text PRIMARY KEY, aplicada_em timestamptz NOT NULL DEFAULT now())"
            )
            feitas = {r[0] for r in c.execute("SELECT versao FROM esquema_migracoes").fetchall()}
            for arq in arquivos:
                versao = arq.name.removesuffix(".sql")
                if versao in feitas:
                    continue
                with c.transaction():
                    c.execute(arq.read_text(encoding="utf-8"))
                    c.execute("INSERT INTO esquema_migracoes (versao) VALUES (%s)", (versao,))
                aplicadas.append(versao)
        finally:
            c.execute("SELECT pg_advisory_unlock(%s)", (_TRAVA_MIGRACAO,))
    return aplicadas
