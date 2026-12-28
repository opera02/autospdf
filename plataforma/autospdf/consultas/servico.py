"""O serviço de consultas às fontes oficiais (VER-01, ADR 92): roda isolado, sem banco, sem documentos e sem segredos dos outros.

Recebe só o nome da fonte e os campos da consulta, nunca um endereço nem texto do documento, e confere cada campo antes de sair. O
registro leva método, fonte e resultado: o que o escritório consulta não fica escrito em lugar nenhum. `/testar` é `/consultar` sem as
respostas guardadas: quem testa quer saber se a fonte está de pé.
"""
from __future__ import annotations

import datetime as dt
import hmac
import json
import os
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from ..desenhos import BRASILIA
from .guarda import Guarda
from .rede import ErroConsulta, Fonte, Rede, Regra

MAX_PEDIDO = 4096
MAX_RESPOSTA = 1024 * 1024
MAX_JUNTAS = 6
ESPERA_VAGA_S = 20.0
PRAZO_CONSULTA_S = 120.0            # com a espera da vaga, menos que os 150 s que o cliente espera
_SITUACOES = ("encontrado", "nao_encontrado", "insuficiente")


def todas_as_fontes() -> tuple[dict[str, Fonte], dict[str, Regra]]:
    from . import atos, leis, pangea, stf, stj, tribunais
    modulos = (leis, stj, stf, pangea, atos, tribunais)
    return {k: v for m in modulos for k, v in m.FONTES.items()}, {k: v for m in modulos for k, v in m.ENDERECOS.items()}


class _Quadro:
    """Como cada fonte respondeu da última vez, para a tela da administração."""

    def __init__(self, fontes: dict[str, Fonte]) -> None:
        self._trava = threading.Lock()
        self._linhas = {i: {"id": i, "nome": f.nome, "endereco": f.link, "sites": f.sites() if f.sites else [urlsplit(f.link).hostname],
                            "situacao": "sem_uso", "ultima_resposta": "", "ate": 0.0} for i, f in fontes.items()}

    def anotar(self, fonte: str, situacao: str, repouso_s: float = 0.0) -> None:
        with self._trava:
            linha = self._linhas[fonte]
            linha["situacao"], linha["ate"] = situacao, time.monotonic() + repouso_s
            if situacao == "respondeu":
                linha["ultima_resposta"] = dt.datetime.now(BRASILIA).isoformat(timespec="seconds")

    def como_lista(self) -> list[dict]:
        with self._trava:
            return [{k: v for k, v in x.items() if k != "ate"} | {"repouso_s": max(0, round(x["ate"] - time.monotonic()))} for x in self._linhas.values()]


def _conferida(r: object) -> bytes:
    if isinstance(r, dict) and r.get("situacao") in _SITUACOES and isinstance(r.get("itens"), list) and isinstance(r.get("fonte"), dict):
        dados = json.dumps(r, ensure_ascii=False).encode("utf-8", "replace")
        if len(dados) <= MAX_RESPOSTA:
            return dados
    raise ErroConsulta("formato", "a fonte respondeu num formato que este programa não conhece")


def criar_servidor(porta: int, host: str = "0.0.0.0", rede: Rede | None = None, guarda: Guarda | None = None) -> ThreadingHTTPServer:
    arq = os.environ.get("AUTOSPDF_CONSULTAS_TOKEN_ARQUIVO")
    token = Path(arq).read_text(encoding="utf-8").strip() if arq else os.environ.get("AUTOSPDF_CONSULTAS_TOKEN", "")
    if len(token) < 24:
        sys.exit("AUTOSPDF_CONSULTAS_TOKEN(_ARQUIVO) ausente ou curto demais")
    fontes, enderecos = todas_as_fontes()
    rede = rede or Rede(enderecos)
    if guarda is None:
        pasta = os.environ.get("AUTOSPDF_CONSULTAS_PASTA", "").strip()
        try:
            guarda = Guarda(Path(pasta) if pasta else None)
        except (sqlite3.Error, OSError):
            sys.exit("AUTOSPDF_CONSULTAS_PASTA: a pasta não existe ou não aceita gravação")
    vagas, quadro = threading.BoundedSemaphore(MAX_JUNTAS), _Quadro(fontes)

    class Manipulador(BaseHTTPRequestHandler):
        server_version = "consultas"
        sys_version = ""
        timeout = 30
        fonte = "-"

        def log_message(self, formato, *args):
            pass

        def log_request(self, code="-", size="-"):
            sys.stderr.write(f"consultas {self.command if self.command in ('GET', 'POST') else '-'} {self.fonte} {int(code)}\n")

        def _responder(self, status: int, dados: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(dados)))
            self.end_headers()
            self.wfile.write(dados)

        def _json(self, status: int, corpo: dict) -> None:
            self._responder(status, json.dumps(corpo, ensure_ascii=False).encode("utf-8"))

        def _erro(self, e: ErroConsulta, status: int = 422) -> None:
            self._json(status, {"erro": e.codigo, "mensagem": e.mensagem})

        def _autorizado(self) -> bool:
            return hmac.compare_digest(self.headers.get("X-Consultas-Token", "").encode(), token.encode())

        def do_GET(self):
            if self.path == "/saude":
                return self._json(200, {"estado": "ok"})
            if self.path != "/fontes":
                return self._json(404, {"erro": "nao_encontrado"})
            return self._json(200, {"fontes": quadro.como_lista()}) if self._autorizado() else self._json(401, {"erro": "nao_autorizado"})

        def _pedido(self) -> tuple[str, dict]:
            """(fonte, consulta já conferida)."""
            try:
                n = int(self.headers.get("Content-Length", "0"))
                p = json.loads(self.rfile.read(n)) if self.path in ("/consultar", "/testar") and 2 <= n <= MAX_PEDIDO else None
            except (ValueError, RecursionError):
                p = None
            if not isinstance(p, dict) or set(p) != {"fonte", "consulta"} or not isinstance(p["fonte"], str) or p["fonte"] not in fontes \
                    or not isinstance(p["consulta"], dict):
                raise ErroConsulta("pedido_invalido", "a consulta não está no formato aceito")
            self.fonte = p["fonte"]
            return p["fonte"], fontes[p["fonte"]].validar(p["consulta"])

        def do_POST(self):
            self.close_connection = True
            if not self._autorizado():
                return self._json(401, {"erro": "nao_autorizado"})
            try:
                fonte, consulta = self._pedido()
            except ErroConsulta as e:
                return self._erro(e, 400)
            if not vagas.acquire(timeout=ESPERA_VAGA_S):
                return self._erro(ErroConsulta("ocupado", "há muitas consultas em andamento; tente de novo em instantes"))
            saida = rede.com_prazo(PRAZO_CONSULTA_S)
            try:
                dados = _conferida(fontes[fonte].consultar(saida, Guarda(None) if self.path == "/testar" else guarda, consulta))
                if saida.responderam:
                    quadro.anotar(fonte, "respondeu")
            except ErroConsulta as e:
                quadro.anotar(fonte, e.codigo, e.repouso_s)
                return self._erro(e)
            except Exception as e:  # noqa: BLE001 — o registro leva só o tipo do erro, nunca a consulta
                sys.stderr.write(f"consultas falha {type(e).__name__}\n")
                quadro.anotar(fonte, "indisponivel")
                return self._erro(ErroConsulta("indisponivel", "a consulta falhou"))
            finally:
                vagas.release()
            return self._responder(200, dados)

    return ThreadingHTTPServer((host, porta), Manipulador)


def servir(porta: int = 8098) -> None:
    s = criar_servidor(porta, os.environ.get("AUTOSPDF_CONSULTAS_HOST", "0.0.0.0"))
    sys.stderr.write(f"consultas pronto na porta {porta}\n")
    sys.stderr.flush()
    s.serve_forever()
