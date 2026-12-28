"""Rotas da administração das fontes oficiais de leis e jurisprudência (VER-01, ADR 92). Só com login de quem administra a instalação:
ligar a consulta é deixar o servidor falar com sites de fora."""
from __future__ import annotations

import time
from typing import Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from .autorizacao import Principal
from .consultas import ajuste
from .consultas.cliente import Indisponivel
from .verificacao import tabelas

# O que se pergunta para testar cada fonte, sempre público: leis e temas conhecidos e, em cada tribunal com pesquisa própria, um número bem formado
# que não é de ninguém. O nome diz qual falhou, quando a fonte tem mais de um.
TESTES = {
    "lei": {"": {"tipo": "LEI", "numero": 8078, "ano": 1990}},
    "artigo": {"": {"urn": "urn:lex:br:federal:lei:1990-09-11;8078", "artigo": "18", "letra": "", "paragrafo": "", "inciso": "", "alinea": ""}},
    "tema_stj": {"": {"numero": 1}},
    "precedente": {"": {"tribunal": "STF", "especie": "RG", "numero": 1}},
    "processo": {"TJDFT": {"numero": "0000001-23.2023.8.07.0999"}, "TJPR": {"numero": "0000001-71.2023.8.16.0999"},
                 "TJSP": {"numero": "0000001-92.2023.8.26.0999"}},
}


class PedidoConfiguracao(BaseModel):
    internet: bool


class PedidoTeste(BaseModel):
    fonte: str = Field(max_length=40)


def registrar_consultas(app: FastAPI, E: Callable, administra: Callable, erro_api: type[Exception], auditar: Callable) -> None:
    @app.get("/api/v1/admin/consultas")
    def consultas_situacao(p: Principal = Depends(administra)):
        with E().banco.conexao() as c:
            ligada = ajuste.ligada(c)
        fontes = E().consultas.fontes() if E().consultas else None
        return {"instalada": E().consultas is not None, "disponivel": fontes is not None, "ligada": ligada, "fontes": fontes or [],
                "testes": sorted(TESTES), "tabelas": tabelas.alcance()}

    @app.post("/api/v1/admin/consultas/configuracao")
    def consultas_configurar(corpo: PedidoConfiguracao, p: Principal = Depends(administra)):
        if corpo.internet and E().consultas is None:
            raise erro_api(409, "servico_nao_instalado", "O serviço que consulta as fontes oficiais não está instalado neste servidor. Veja o guia de instalação.")
        with E().banco.conexao() as c:
            antes = ajuste.configurar(c, corpo.internet, p.usuario_id)
            auditar(c, p, "consultas.configurar", detalhe={"internet": corpo.internet, "internet_antes": antes})
        return {"internet": corpo.internet}

    @app.post("/api/v1/admin/consultas/testar")
    def consultas_testar(corpo: PedidoTeste, p: Principal = Depends(administra)):
        """Pergunta algo público à fonte e diz se ela respondeu."""
        if corpo.fonte not in TESTES:
            raise erro_api(404, "fonte_desconhecida", "Esta fonte não tem teste.")
        with E().banco.conexao() as c:
            ligada = ajuste.ligada(c)
        if not ligada or E().consultas is None:
            raise erro_api(409, "internet_desligada", "Ligue a consulta às fontes oficiais antes de testar.")
        inicio, falhas = time.monotonic(), []
        for nome, consulta in TESTES[corpo.fonte].items():
            try:
                r = E().consultas.testar(corpo.fonte, consulta)
                falha = r.get("procurado") if r.get("situacao") == "insuficiente" else ""       # uma parte da fonte ficou muda
            except Indisponivel as e:
                falha = e.mensagem
            if falha:
                falhas.append(f"{nome}: {falha}" if nome else falha)
        if falhas:
            return {"fonte": corpo.fonte, "respondeu": False, "mensagem": "; ".join(falhas)}
        return {"fonte": corpo.fonte, "respondeu": True, "segundos": round(time.monotonic() - inicio, 1)}
