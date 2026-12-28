"""Rotas da administração das fontes oficiais de leis e jurisprudência (VER-01, ADR 92 e 110). Só com login de quem administra a instalação:
ligar a consulta é deixar o servidor falar com sites de fora."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from .autorizacao import Principal
from .consultas import ajuste
from .consultas.cliente import Indisponivel
from .verificacao import tabelas

JUNTOS = 4                  # o serviço atende seis consultas ao mesmo tempo, e as conferências em andamento também precisam delas


def _de_ninguem(jtr: str) -> str:
    """Um número de processo bem formado, da origem 0999, que não é de ninguém."""
    j, tr = jtr.split(".")
    return f"0000001-{98 - int(f'00000012023{j}{tr}099900') % 97:02d}.2023.{jtr}.0999"


# O que se pergunta para testar cada fonte, sempre público: leis, temas e julgados conhecidos e, em cada tribunal com pesquisa própria, um número que
# não é de ninguém. O nome diz qual falhou, quando a fonte tem mais de um. O número do TJMG vai ao DJEN, porque o tribunal não tem pesquisa que se use.
_PESQUISAS = {"Justiça do Trabalho": "5.02", "STM": "7.00", "TRF1 e TNU": "4.01", "TRF2 e TNU": "4.02", "TRF3": "4.03", "TRF4": "4.04", "TRF5": "4.05", "TRF6": "4.06",
              "TJAC": "8.01", "TJAM": "8.04", "TJAP": "8.03", "TJBA": "8.05", "TJDFT": "8.07", "TJES": "8.08", "TJMS": "8.12", "TJMSP": "9.26", "TJPA": "8.14", "TJPB": "8.15",
              "TJPE": "8.17", "TJPR": "8.16", "TJRJ": "8.19", "TJRN": "8.20", "TJRO": "8.22", "TJRR": "8.23", "TJRS": "8.21", "TJSC": "8.24", "TJSP": "8.26", "TJTO": "8.27"}
TESTES = {
    "lei": {"": {"tipo": "LEI", "numero": 8078, "ano": 1990}},
    "artigo": {"": {"urn": "urn:lex:br:federal:lei:1990-09-11;8078", "artigo": "18", "letra": "", "paragrafo": "", "inciso": "", "alinea": ""}},
    "tema_stj": {"": {"numero": 1}},
    "precedente": {"": {"tribunal": "STF", "especie": "RG", "numero": 1}},
    "acordao_stf": {"": {"classe": "RE", "numero": 574706}},
    "ato": {"CNJ": {"especie": "resolucao", "orgao": "CNJ", "numero": 65, "ano": 2008}, "Banco Central": {"especie": "circular", "orgao": "BCB", "numero": 3978, "ano": 2020},
            "ANS": {"especie": "resolucao normativa", "orgao": "ANS", "numero": 465, "ano": 2021},
            "Diário Oficial": {"especie": "portaria", "orgao": "MTE", "numero": 3665, "ano": 2023}, "LexML": {"especie": "lei", "orgao": "SP", "numero": 13296, "ano": 2008}},
    "processo": {"DJEN": {"numero": _de_ninguem("8.13")}} | {nome: {"numero": _de_ninguem(jtr), "so_tribunal": True} for nome, jtr in _PESQUISAS.items()},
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
        def falha(consulta: dict) -> str:
            try:
                r = servico.testar(corpo.fonte, consulta)
                return r.get("procurado") if r.get("situacao") == "insuficiente" else ""       # uma parte da fonte ficou muda
            except Indisponivel as e:
                return e.mensagem
        servico, testes, inicio = E().consultas, TESTES[corpo.fonte], time.monotonic()
        with ThreadPoolExecutor(JUNTOS) as fila:
            falhas = [f"{nome}: {f}" if nome else f for nome, f in zip(testes, fila.map(falha, testes.values())) if f]
        if falhas:
            return {"fonte": corpo.fonte, "respondeu": False, "mensagem": "; ".join(falhas)}
        return {"fonte": corpo.fonte, "respondeu": True, "segundos": round(time.monotonic() - inicio, 1)}
