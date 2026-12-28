"""Atos administrativos e leis dos estados (VER-01, ADR 109): resoluções, provimentos e portarias do CNJ, normas do Banco Central e do CMN e, pelo LexML,
do Senado, as leis estaduais e as instruções normativas da Receita.

O CNJ e o Banco Central publicam ali tudo o que editam, e o número que não está lá não foi achado. O LexML junta o que cada órgão mandou, e nem todos
mandam tudo: não achar ali não diz nada, e a resposta é "insuficiente". Do robots.txt dele só valem para programas os endereços `/urn`, com 5 segundos
entre um pedido e outro.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from .guarda import Guarda
from .leitura import data, dia_em_brasilia, ler_objeto, ler_pagina
from .rede import Fonte, Rede, Regra
from .stj import formato, limpo, pedido_invalido, resposta, sem_acento

_CNJ, _BCB, _LEXML = "https://atos.cnj.jus.br/", "https://www.bcb.gov.br/", "https://www.lexml.gov.br/"
ENDERECOS = {
    "atos.cnj.jus.br": Regra((re.compile(r"/atos"),)),
    "www.bcb.gov.br": Regra((re.compile(r"/api/conteudo/app/normativos/exibenormativo"),)),
    "www.lexml.gov.br": Regra((re.compile(r"/urn/urn:lex:br[a-z.;]{0,120}:[a-z.;]{4,120}:[a-z.]{3,60}:\d{4};\d{1,6}"),), pausa_s=5.0, tentativas=2),
}
DIAS, DIAS_SEM_ACHAR = 7, 1
MAX_NORMATIVO = 12 * 1024 * 1024          # o Banco Central manda o texto inteiro da norma, com todas as versões

_TIPOS_CNJ = {"resolucao": 7, "provimento": 20, "portaria": 9, "recomendacao": 13, "instrucao normativa": 8, "portaria conjunta": 11, "resolucao conjunta": 19}
_TIPOS_BCB = {("resolucao", "BCB"): ("Resolução BCB", "Resolução"), ("resolucao", "CMN"): ("Resolução CMN", "Resolução"), ("circular", "BCB"): ("Circular",),
              ("instrucao normativa", "BCB"): ("Instrução Normativa BCB",)}
_NOMES = {"resolucao": "Resolução", "provimento": "Provimento", "portaria": "Portaria", "recomendacao": "Recomendação", "instrucao normativa": "Instrução Normativa",
          "portaria conjunta": "Portaria Conjunta", "resolucao conjunta": "Resolução Conjunta", "circular": "Circular", "lei": "Lei",
          "lei complementar": "Lei Complementar", "decreto": "Decreto"}
_RECEITA = "ministerio.fazenda;secretaria.receita.federal.brasil"
UFS = {"AC": "Acre", "AL": "Alagoas", "AP": "Amapá", "AM": "Amazonas", "BA": "Bahia", "CE": "Ceará", "DF": "Distrito Federal", "ES": "Espírito Santo", "GO": "Goiás",
       "MA": "Maranhão", "MT": "Mato Grosso", "MS": "Mato Grosso do Sul", "MG": "Minas Gerais", "PA": "Pará", "PB": "Paraíba", "PR": "Paraná", "PE": "Pernambuco",
       "PI": "Piauí", "RJ": "Rio de Janeiro", "RN": "Rio Grande do Norte", "RS": "Rio Grande do Sul", "RO": "Rondônia", "RR": "Roraima", "SC": "Santa Catarina",
       "SE": "Sergipe", "SP": "São Paulo", "TO": "Tocantins"}
_CONTRAI = {"AC": "o", "AP": "o", "AM": "o", "CE": "o", "DF": "o", "ES": "o", "MA": "o", "PA": "o", "PR": "o", "PI": "o", "RJ": "o", "RN": "o", "RS": "o", "TO": "o",
            "BA": "a", "PB": "a"}
_LEIS = ("lei", "lei complementar", "decreto")


def tem(especie: str, orgao: str) -> bool:
    """Há fonte para esta espécie de ato deste órgão? `orgao` é a sigla do órgão ou a do estado."""
    return orgao == "CNJ" and especie in _TIPOS_CNJ or (especie, orgao) in _TIPOS_BCB or orgao == "RFB" and especie == "instrucao normativa" \
        or orgao in UFS and especie in _LEIS


def _validar(consulta: dict) -> dict:
    c = {"ano": None} | consulta
    if set(c) != {"especie", "orgao", "numero", "ano"} or not isinstance(c["especie"], str) or not isinstance(c["orgao"], str) or not tem(c["especie"], c["orgao"]) \
            or type(c["numero"]) is not int or not 1 <= c["numero"] <= 999_999 or not (c["ano"] is None or type(c["ano"]) is int and 1889 <= c["ano"] <= 2100):
        raise pedido_invalido()
    return c


def _milhar(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _nome(c: dict) -> str:
    de = f"d{_CONTRAI.get(c['orgao'], 'e')} {UFS[c['orgao']]}" if c["orgao"] in UFS else c["orgao"]
    return f"{_NOMES[c['especie']]} {de} {_milhar(c['numero'])}" if c["orgao"] not in UFS else f"{_NOMES[c['especie']]} {_milhar(c['numero'])} {de}"


def _item(c: dict, nome: str, dia: str, ementa: str, situacao: str, link: str) -> dict:
    return {"nome": nome, "numero": c["numero"], "ano": int(dia[:4]) if dia else c["ano"] or 0, "data": dia, "ementa": ementa, "situacao": situacao,
            "link": link}


# ------------------------------------------------------------------ CNJ
def _do_cnj(rede: Rede, c: dict) -> list[dict]:
    fonte = "a pesquisa de atos do CNJ"
    pagina = ler_pagina(rede.pedir("GET", f"{_CNJ}atos?atos=sim&tipoAto%5B%5D={_TIPOS_CNJ[c['especie']]}&numero={c['numero']}&ano=&argumento=&tema=&origem=&situacao=&assunto=",
                                   aceita="text/html").dados, fonte)
    tabela = next((t for t in pagina.xpath("//table") if {"tipo", "numero", "data", "situacao", "ementa"} <= {
        sem_acento(" ".join(h.text_content().split())) for h in t.xpath(".//th")}), None)
    if tabela is None:
        raise formato(fonte)
    itens = []
    for linha in tabela.xpath(".//tr[td]"):
        v, ident = [" ".join(t.text_content().split()) for t in linha.xpath("./td")], re.search(r"atos/detalhar/(\d{1,9})", " ".join(linha.xpath(".//a/@href")), re.A)
        if len(v) < 6 or not ident or not v[1].isdecimal():
            raise formato(fonte)
        if int(v[1]) == c["numero"] and sem_acento(v[0]) == c["especie"]:
            dia = data(v[2])
            itens.append(_item(c, f"{v[0]} CNJ {_milhar(c['numero'])}" + (f"/{dia[:4]}" if dia else "") + (f" ({v[3]})" if v[3] else ""), dia, limpo(v[5]), v[4],
                               f"{_CNJ}atos/detalhar/{ident[1]}"))
    return itens


# ------------------------------------------------------------------ Banco Central e CMN
def _do_bcb(rede: Rede, c: dict) -> list[dict]:
    fonte, itens = "a pesquisa de normas do Banco Central", []
    for tipo in _TIPOS_BCB[c["especie"], c["orgao"]]:
        d = ler_objeto(rede.pedir("GET", f"{_BCB}api/conteudo/app/normativos/exibenormativo?p1={quote(tipo)}&p2={c['numero']}", aceita="application/json",
                                  maximo=MAX_NORMATIVO).dados, fonte)
        normas = d.get("conteudo")
        if not isinstance(normas, list):
            raise formato(fonte)
        for x in normas:
            if not isinstance(x, dict) or not isinstance(x.get("Titulo"), str) or type(x.get("Revogado")) is not bool or x.get("Numero") != c["numero"]:
                raise formato(fonte)
            dia = dia_em_brasilia(x.get("Data"))
            itens.append(_item(c, re.sub(r" N[°º]", " nº", limpo(x["Titulo"], 200)) + (f"/{dia[:4]}" if dia else ""), dia, limpo(x.get("Assunto")),
                               "Revogado" if x["Revogado"] or x.get("Cancelado") is True else "Vigente",
                               f"{_BCB}estabilidadefinanceira/exibenormativo?tipo={quote(tipo)}&numero={c['numero']}"))
        if any(c["ano"] in (None, i["ano"]) for i in itens):
            break
    return itens


# ------------------------------------------------------------------ LexML
def _urn(c: dict) -> str:
    if c["orgao"] == "RFB":
        lugar = f"br:{_RECEITA}"
    else:       # "Mato Grosso do Sul" → mato.grosso.sul
        partes = [p for p in sem_acento(UFS[c["orgao"]]).split() if p not in ("de", "do", "da")]
        lugar = f"br;{'.'.join(partes)}:{'distrital' if c['orgao'] == 'DF' else 'estadual'}"
    return f"urn:lex:{lugar}:{c['especie'].replace(' ', '.')}:{c['ano']};{c['numero']}"


def _do_lexml(rede: Rede, c: dict) -> list[dict]:
    fonte, urn = "o LexML", _urn(c)
    pagina = ler_pagina(rede.pedir("GET", f"{_LEXML}urn/{urn}", aceita="text/html").dados, fonte)
    texto = " ".join(sem_acento(pagina.text_content()).split())
    if "urn nao encontrada" in texto:
        return []
    campos: dict[str, str] = {}
    for linha in pagina.xpath("//*[contains(concat(' ', normalize-space(@class), ' '), ' row ')][count(./div) = 2]"):
        nome, valor = (" ".join(d.text_content().split()) for d in linha.xpath("./div"))
        campos.setdefault(sem_acento(nome), valor)
    dia, achada = data(campos.get("data")), re.search(rf"{re.escape(urn.rpartition(':')[0])}:(\d{{4}})[\d-]*;{c['numero']}(?!\d)", campos.get("nome uniforme", ""))
    if not campos.get("titulo") or not achada or int(achada[1]) != c["ano"]:          # veio outra norma, ou a página mudou
        raise formato(fonte)
    return [_item(c, limpo(campos["titulo"], 200), dia, limpo(campos.get("ementa")), "", f"{_LEXML}urn/{urn}")]


# ------------------------------------------------------------------ a consulta
_NORMAS_BCB = ("Banco Central, normas", "nas normas do Banco Central", f"{_BCB}estabilidadefinanceira/buscanormas")
_COMPLETAS = {"CNJ": ("CNJ, atos normativos", "nos atos normativos do CNJ", _CNJ), "BCB": _NORMAS_BCB, "CMN": _NORMAS_BCB}


def _consultar(rede: Rede, guarda: Guarda, c: dict) -> dict:
    completa = c["orgao"] in _COMPLETAS
    nome, onde, link = _COMPLETAS.get(c["orgao"], ("LexML, do Senado Federal", "no LexML, do Senado Federal", _LEXML))
    procurado = f"{_nome(c)}{f', de {c['ano']}' if c['ano'] else ''}, {onde}"
    if not completa and not c["ano"]:
        return resposta("insuficiente", [], f"{procurado}, que só procura com o ano", nome, link)
    chave = f"ato:{c['orgao']}:{c['especie']}:{c['numero']}" + ("" if completa else f":{c['ano']}")
    if (guardado := guarda.obter(chave)) is None:
        itens = (_do_cnj if c["orgao"] == "CNJ" else _do_bcb if completa else _do_lexml)(rede, c)
        guardado = resposta("", itens, "", nome, link)
        guarda.gravar(chave, guardado, DIAS if itens else DIAS_SEM_ACHAR)
    em, todos = guardado["consultado_em"], guardado["itens"]
    itens = [i for i in todos if c["ano"] in (None, i["ano"])]
    if not itens and not completa:
        return resposta("insuficiente", [], f"{procurado}, que não tem todos os atos", nome, link, em)
    if not itens:
        outros = f". Com esse número só há de {', '.join(dict.fromkeys(str(i['ano']) for i in todos[:5]))}" if todos else ""
        return resposta("nao_encontrado", todos[:5], procurado + outros, nome, link, em)
    if c["ano"] is None and len(itens) > 1:
        return resposta("insuficiente", itens[:5], f"{procurado}: há {len(itens)} com esse número, e falta o ano para saber qual é", nome, link, em)
    return resposta("encontrado", itens[:5], procurado, nome, link, em)


FONTES = {"ato": Fonte("Atos do CNJ e do Banco Central, e leis dos estados pelo LexML", _LEXML, _validar, _consultar,
                       lambda: list(ENDERECOS))}
