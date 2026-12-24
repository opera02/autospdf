"""Rotas das notificações por e-mail (ADR 89): as escolhas de cada pessoa e, para quem administra a instalação, o estado do envio e o teste."""
from __future__ import annotations

import json
from typing import Callable

from fastapi import Depends, FastAPI
from pydantic import StrictBool

from . import notificacoes
from .autorizacao import Principal


def registrar_notificacoes(app: FastAPI, E: Callable, principal: Callable, so_sessao: Callable, administra: Callable, erro_api: type[Exception],
                           auditar: Callable) -> None:
    def _escolhas(c, p: Principal) -> dict:
        u = c.execute("SELECT email, preferencias FROM usuarios WHERE id = %s", (p.usuario_id,)).fetchone()
        ligadas = notificacoes.ligadas(u["preferencias"])
        return {"ligado": bool(E().config.smtp_servidor), "email": u["email"],
                "categorias": [{"id": k, "nome": nome, "descricao": descricao, "ligada": ligadas[k]} for k, (nome, descricao) in notificacoes.CATEGORIAS.items()]}

    @app.get("/api/v1/eu/notificacoes")
    def minhas_notificacoes(p: Principal = Depends(principal)):
        with E().banco.conexao() as c:
            return _escolhas(c, p)

    @app.patch("/api/v1/eu/notificacoes")
    def alterar_notificacoes(dados: dict[str, StrictBool], p: Principal = Depends(so_sessao)):
        if not set(dados) <= set(notificacoes.CATEGORIAS):
            raise erro_api(422, "categoria_invalida", "Categoria de notificação inexistente.")
        with E().banco.conexao() as c:
            c.execute("""UPDATE usuarios SET atualizado_em = now(), preferencias = preferencias
                                || jsonb_build_object('notificacoes', coalesce(preferencias->'notificacoes', '{}'::jsonb) || %s::jsonb) WHERE id = %s""",
                      (json.dumps(dados), p.usuario_id))
            return _escolhas(c, p)

    @app.get("/api/v1/admin/email")
    def email_situacao(p: Principal = Depends(administra)):
        with E().banco.conexao() as c:
            return notificacoes.situacao(c, E().config)

    @app.post("/api/v1/admin/email/teste")
    def email_teste(p: Principal = Depends(administra)):
        """Vai só para o e-mail de quem pediu: não serve para mandar mensagem a terceiros."""
        e = E()
        if not e.config.smtp_servidor:
            raise erro_api(409, "email_desligado", "O envio de e-mails não está configurado neste servidor.")
        with e.banco.conexao() as c:
            u = c.execute("SELECT email, nome FROM usuarios WHERE id = %s", (p.usuario_id,)).fetchone()
        falha = None
        try:
            notificacoes.testar(e.config, u["email"], u["nome"])
        except notificacoes.ErroEmail as ex:
            falha = ex
        with e.banco.conexao() as c:
            auditar(c, p, "email.testar", None, None, "falha" if falha else "sucesso", {"codigo": falha.codigo} if falha else None)
        if falha:
            raise erro_api(502, falha.codigo, falha.mensagem)
        return {"enviado_para": u["email"]}
