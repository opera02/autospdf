"""Julgados do STF por classe e número, na pesquisa de jurisprudência do próprio tribunal (VER-01, ADR 110).

A pesquisa traz os acórdãos e as decisões de um só ministro do mesmo processo: o principal, os embargos, os agravos, as medidas cautelares. Nem toda
decisão está nela. O que se procura diz que julgado o documento cita, e por isso nada daqui é guardado.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from .guarda import Guarda
from .leitura import data, ler_objeto, sem_titulo
from .rede import Fonte, Rede, Regra
from .stj import data_iso, formato, limpo, pedido_invalido, resposta

NOME, LINK = "STF, pesquisa de jurisprudência", "https://jurisprudencia.stf.jus.br/"
ENDERECOS = {"jurisprudencia.stf.jus.br": Regra((re.compile(r"/api/search/search"),), frozenset({"POST"}), pausa_s=2.0)}
CLASSES = {c.upper(): c for c in ("RE", "ARE", "AI", "ADI", "ADC", "ADO", "ADPF", "HC", "RHC", "MS", "RMS", "MI", "Rcl", "CC", "AR", "ACO", "AO", "AP", "Inq", "Pet", "Ext",
                                  "SS", "SL", "STA", "STP", "PSV")}
_DIVIDEM_NUMERACAO = frozenset({"RE", "ARE"})         # o mesmo recurso é citado das duas formas
_FONTE = "a pesquisa do STF"
_BUSCADOS = 60
MAXIMO = 3_999_999         # em 12/2026 os recursos estão em 1,6 milhão
_MAX_ITENS = 40            # um processo tem vários julgados, e o citado pode ser qualquer um deles
_P = "processo_classe_processual_unificada_"
_CAMPOS = ["base", "processo_numero", f"{_P}classe_sigla", f"{_P}incidente_sigla", "relator_processo_nome", "relator_acordao_nome", "relator_decisao_nome",
           "orgao_julgador", "julgamento_data", "publicacao_data", "ementa_texto", "procedencia_geografica_uf_sigla"]


def _validar(consulta: dict) -> dict:
    c = {"julgado_em": "", "publicado_em": ""} | consulta
    if set(c) != {"classe", "numero", "julgado_em", "publicado_em"} or not isinstance(c["classe"], str) or c["classe"].upper() not in CLASSES \
            or type(c["numero"]) is not int or not 1 <= c["numero"] <= MAXIMO or any(
                not isinstance(c[k], str) or c[k] and data_iso(c[k]) != c[k] for k in ("julgado_em", "publicado_em")):
        raise pedido_invalido()
    return c | {"classe": c["classe"].upper()}


def _consultar(rede: Rede, guarda: Guarda, consulta: dict) -> dict:
    classe, numero = consulta["classe"], consulta["numero"]
    d = ler_objeto(rede.pedir("POST", f"{LINK}api/search/search", aceita="application/json", json={
        "query": {"bool": {"filter": [{"term": {"processo_numero": str(numero)}}, {"terms": {"base": ["acordaos", "decisoes"]}}]}},
        "size": _BUSCADOS, "_source": _CAMPOS}).dados, _FONTE)
    r = d["result"].get("hits") if isinstance(d.get("result"), dict) else None
    achados, total = (r.get("hits"), r["total"].get("value")) if isinstance(r, dict) and isinstance(r.get("total"), dict) else (None, None)
    if not isinstance(achados, list) or type(total) is not int or bool(total) != bool(achados):
        raise formato(_FONTE)
    documentos = [x["_source"] for x in achados if isinstance(x, dict) and isinstance(x.get("_source"), dict)]
    if any(str(x.get("processo_numero")) != str(numero) or not isinstance(x.get(f"{_P}classe_sigla"), str) for x in documentos) or len(documentos) != len(achados):
        raise formato(_FONTE)
    aceitas = _DIVIDEM_NUMERACAO if classe in _DIVIDEM_NUMERACAO else {classe}       # o número se repete de uma classe para outra
    itens = [i for x in documentos if x[f"{_P}classe_sigla"].upper() in aceitas for i in _itens(x, numero)]
    itens.sort(key=lambda i: (not any(consulta[k] and i[k] == consulta[k] for k in ("julgado_em", "publicado_em")), bool(i["incidente"]), not i["ementa"]))
    onde = f"{CLASSES[classe]} {numero:,}".replace(",", ".") + ", na pesquisa de jurisprudência do STF"
    if not itens:
        return resposta("nao_encontrado" if total < _BUSCADOS else "insuficiente", [], onde + ", que não tem todas as decisões de um só ministro", NOME, LINK)
    return resposta("encontrado", itens[:_MAX_ITENS], onde, NOME, LINK)


def _itens(x: dict, numero: int) -> list[dict]:
    """Quando o relator do processo ficou vencido, há dois nomes certos, e a citação traz um ou outro: sai um item para cada."""
    classe = CLASSES.get(x[f"{_P}classe_sigla"].upper(), x[f"{_P}classe_sigla"])
    incidente, uf, acordao = limpo(x.get(f"{_P}incidente_sigla"), 40), limpo(x.get("procedencia_geografica_uf_sigla"), 2), x.get("base") == "acordaos"
    nomes: dict[Any, None] = dict.fromkeys(n for k in ("relator_acordao_nome", "relator_decisao_nome", "relator_processo_nome") if (n := sem_titulo(limpo(x.get(k), 150))))
    comum = {"classe": f"{classe} {incidente}".strip(), "incidente": incidente, "numero": numero, "tribunal": "STF", "orgao": limpo(x.get("orgao_julgador"), 80),
             "julgado_em": data(x.get("julgamento_data")), "publicado_em": data(x.get("publicacao_data")), "uf": uf,
             "ementa": limpo(x.get("ementa_texto")) if acordao else "",          # nas decisões de um só ministro, o texto traz o nome das partes
             "link": f"{LINK}pages/search?base={'acordaos' if acordao else 'decisoes'}&queryString={quote(f'{classe} {numero}')}&sort=_score&sortBy=desc"}
    return [comum | {"relator": n} for n in nomes or {"": None}]


FONTES = {"acordao_stf": Fonte(NOME, LINK, _validar, _consultar)}
