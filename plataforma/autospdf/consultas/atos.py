"""Atos administrativos e leis dos estados (VER-01, ADR 110): resoluções, provimentos e portarias do CNJ, normas do Banco Central e do CMN, resoluções e
instruções da ANS, os atos de ministérios, agências e conselhos no Diário Oficial da União e, pelo LexML, do Senado, as leis estaduais.

O CNJ, o Banco Central e a ANS publicam ali tudo o que editam, e o número que não está lá não foi achado. A busca do Diário Oficial não tem os atos mais
antigos, e o LexML junta o que cada órgão mandou: não achar neles não diz nada, e a resposta é "insuficiente". O Diário Oficial mostra a publicação, e não
diz se o ato foi revogado depois. Do robots.txt dele só valem para programas os endereços `/urn`, com 5 segundos
entre um pedido e outro.
"""
from __future__ import annotations

import json
import re
from urllib.parse import quote, urlencode

from .guarda import Guarda
from .leitura import data, dia_de_ms, dia_em_brasilia, ler_objeto, ler_pagina, texto_do_html
from .rede import Fonte, Rede, Regra
from .stj import formato, limpo, pedido_invalido, resposta, sem_acento

_CNJ, _BCB, _LEXML = "https://atos.cnj.jus.br/", "https://www.bcb.gov.br/", "https://www.lexml.gov.br/"
_ANS, _DOU = "https://componentes-portal.ans.gov.br/", "https://www.in.gov.br/"
ENDERECOS = {
    "atos.cnj.jus.br": Regra((re.compile(r"/atos"),)),
    "www.bcb.gov.br": Regra((re.compile(r"/api/conteudo/app/normativos/exibenormativo"),)),
    "componentes-portal.ans.gov.br": Regra((re.compile(r"/xas/"), re.compile(r"/pages/pt_BR/Legislacao/Legislacao_Overview_Gov\.page\.xml")), frozenset({"GET", "POST"})),
    "www.in.gov.br": Regra((re.compile(r"/consulta/-/buscar/dou\?q=[^#]{1,300}"),), pausa_s=2.0, tentativas=2),
    "www.lexml.gov.br": Regra((re.compile(r"/urn/urn:lex:br[a-z.;]{0,120}:[a-z.;]{4,120}:[a-z.]{3,60}:\d{4};\d{1,6}"),), pausa_s=5.0, tentativas=2),
}
DIAS, DIAS_SEM_ACHAR = 7, 1
MAX_NORMATIVO = 12 * 1024 * 1024          # o Banco Central manda o texto inteiro da norma, com todas as versões

_TIPOS_CNJ = {"resolucao": 7, "provimento": 20, "portaria": 9, "recomendacao": 13, "instrucao normativa": 8, "portaria conjunta": 11, "resolucao conjunta": 19}
_TIPOS_BCB = {("resolucao", "BCB"): ("Resolução BCB", "Resolução"), ("resolucao", "CMN"): ("Resolução CMN", "Resolução"), ("circular", "BCB"): ("Circular",),
              ("instrucao normativa", "BCB"): ("Instrução Normativa BCB",)}
_NOMES = {"resolucao": "Resolução", "provimento": "Provimento", "portaria": "Portaria", "recomendacao": "Recomendação", "instrucao normativa": "Instrução Normativa",
          "portaria conjunta": "Portaria Conjunta", "resolucao conjunta": "Resolução Conjunta", "circular": "Circular", "lei": "Lei",
          "lei complementar": "Lei Complementar", "decreto": "Decreto", "resolucao normativa": "Resolução Normativa", "portaria interministerial": "Portaria Interministerial",
          "deliberacao": "Deliberação"}
_TIPOS_ANS = {"resolucao normativa": r"resolucao normativa", "instrucao normativa": r"instrucao normativa", "portaria": r"portaria",
              "resolucao": r"resolucao (?:normativa|de diretoria colegiada)"}
# O nome por que o Diário Oficial chama cada órgão. O ministério muda de nome com o governo.
NO_DIARIO = {"ANVISA": "agencia nacional de vigilancia sanitaria", "ANEEL": "agencia nacional de energia eletrica", "ANATEL": "agencia nacional de telecomunicacoes",
           "ANAC": "agencia nacional de aviacao civil", "ANTT": "agencia nacional de transportes terrestres", "ANA": "agencia nacional de aguas", "ANP": "agencia nacional do petroleo",
           "ANPD": "nacional de protecao de dados",
           "CVM": "comissao de valores mobiliarios", "SUSEP": "superintendencia de seguros privados", "CNSP": "conselho nacional de seguros privados",
           "CONAMA": "conselho nacional do meio ambiente", "IBAMA": "instituto brasileiro do meio ambiente", "CONTRAN": "conselho nacional de transito",
           "INSS": "instituto nacional do seguro social", "PGFN": "procuradoria-geral da fazenda nacional", "RFB": "receita federal do brasil", "CADE": "conselho administrativo de defesa economica",
           "CNMP": "conselho nacional do ministerio publico", "CJF": "conselho da justica federal", "CSJT": "conselho superior da justica do trabalho", "CFM": "conselho federal de medicina",
           "COFEN": "conselho federal de enfermagem",
           "CFF": "conselho federal de farmacia", "CFC": "conselho federal de contabilidade", "CFP": "conselho federal de psicologia", "INPI": "instituto nacional da propriedade industrial",
           "DNIT": "departamento nacional de infraestrutura de transportes", "MEC": "ministerio da educacao/gabinete", "MS": "ministerio da saude/gabinete",
           "MTE": r"ministerio do trabalho[\w ]*/gabinete", "MTP": r"ministerio do trabalho[\w ]*/gabinete",
           "MF": r"ministerio da (?:fazenda|economia)/gabinete", "MinC": "ministerio da cultura/gabinete"}
_TIPOS_DOU = {"resolucao": r"resolucao(?!-re\b| conjunta| normativa conjunta)", "resolucao normativa": r"resolucao normativa(?! conjunta)", "resolucao conjunta": r"resolucao (?:normativa )?conjunta",
              "instrucao normativa": r"instrucao normativa(?! conjunta)", "portaria": r"portaria(?! conjunta| interministerial)", "portaria conjunta": r"portaria conjunta",
              "portaria interministerial": r"portaria interministerial", "deliberacao": r"deliberacao", "circular": r"circular", "recomendacao": r"recomendacao"}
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
    return orgao == "CNJ" and especie in _TIPOS_CNJ or (especie, orgao) in _TIPOS_BCB or orgao == "ANS" and especie in _TIPOS_ANS \
        or orgao in NO_DIARIO and especie in _TIPOS_DOU or orgao in UFS and especie in _LEIS          # "MS" é o ministério nas portarias e o estado nas leis


def _validar(consulta: dict) -> dict:
    c = {"ano": None} | consulta
    if set(c) != {"especie", "orgao", "numero", "ano"} or not isinstance(c["especie"], str) or not isinstance(c["orgao"], str) or not tem(c["especie"], c["orgao"]) \
            or type(c["numero"]) is not int or not 1 <= c["numero"] <= 999_999 or not (c["ano"] is None or type(c["ano"]) is int and 1889 <= c["ano"] <= 2100):
        raise pedido_invalido()
    return c


def _milhar(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _nome(c: dict) -> str:
    if c["especie"] in _LEIS:
        return f"{_NOMES[c['especie']]} {_milhar(c['numero'])} d{_CONTRAI.get(c['orgao'], 'e')} {UFS[c['orgao']]}"
    return f"{_NOMES[c['especie']]} {c['orgao']} {_milhar(c['numero'])}"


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


# ------------------------------------------------------------------ ANS
def _do_ans(rede: Rede, c: dict) -> list[dict]:
    """O site é um aplicativo Mendix: uma sessão anônima, a tela da busca, que diz o código da consulta, e a consulta pelo número."""
    fonte, sessao = "a busca de legislação da ANS", rede.sessao()
    chave = ler_objeto(sessao.pedir("POST", f"{_ANS}xas/", aceita="application/json", json={"action": "get_session_data", "params": {
        "hybrid": False, "offline": False, "referrer": None, "profile": "", "timezoneoffset": 180, "timezoneId": "America/Sao_Paulo", "preferredLanguages": ["pt-BR"],
        "version": 2}}).dados, fonte).get("csrftoken")
    tela = sessao.pedir("GET", f"{_ANS}pages/pt_BR/Legislacao/Legislacao_Overview_Gov.page.xml").dados.decode("utf-8", "replace")
    codigo = re.search(r'"entity":"Legislacao\.Legislacao"[^{}]{0,300}?"queryId":"([\w+/=-]{10,60})"[^{}]{0,200}?"arguments":\{"currentObject\$Legislacao_Numero"', tela) \
        or re.search(r'"entity":"Legislacao\.Legislacao"[^{}]{0,300}?"queryId":"([\w+/=-]{10,60})"', tela)
    if not isinstance(chave, str) or not codigo:
        raise formato(fonte)
    d = ler_objeto(sessao.pedir("POST", f"{_ANS}xas/", aceita="application/json", chave=chave, json={"action": "retrieve", "changes": {}, "objects": [], "params": {
        "queryId": codigo[1], "params": {"currentObject$Legislacao_Numero": {"value": str(c["numero"])}, "currentObject$RevogadasIncluir": {"value": "Sim"}},
        "options": {"offset": 0, "amount": 30, "sort": [["DataDOU", "desc"]], "wantCount": True, "extraXpath": ""}}}).dados, fonte)
    achados, total = d.get("partialObjects"), d.get("count")
    if not isinstance(achados, list) or type(total) is not int or total and not achados:
        raise formato(fonte)
    itens = []
    for x in achados:
        campos = {k: v.get("value") for k, v in x["attributes"].items() if isinstance(v, dict)} if isinstance(x, dict) and isinstance(x.get("attributes"), dict) else {}
        titulo, situacao = limpo(campos.get("Titulo"), 200), limpo(campos.get("Status"), 40)
        m = re.match(rf"{_TIPOS_ANS[c['especie']]}\b.{{0,80}}? n[º°o.]* ?([\d.]+)(?!\d)", sem_acento(titulo))
        if not titulo or not situacao:
            raise formato(fonte)
        if m and int(m[1].replace(".", "") or 0) == c["numero"]:
            dia = dia_de_ms(campos.get("DataDOU"))
            item = _item(c, titulo, dia, limpo(texto_do_html(campos.get("Ementa"))), situacao, f"{_ANS}link/legislacoes")
            itens.append(item | ({"ano": int(do_titulo[1])} if (do_titulo := re.search(r"\b(\d{4})$", titulo)) else {}))
    return itens


# ------------------------------------------------------------------ Diário Oficial da União
def _publicados(rede: Rede, c: dict, tipo: str = "") -> list[dict]:
    """O que a busca acha com o número do ato, na seção 1, do começo do ano dele até março do seguinte."""
    fonte = "a busca do Diário Oficial da União"
    consulta = {"q": f'"Nº {_milhar(c["numero"])}"', "s": "do1", "exactDate": "personalizado", "publishFrom": f"01-01-{c['ano']}", "publishTo": f"31-03-{c['ano'] + 1}",
                "sortType": 0, "delta": _CHEIA} | ({"artType": tipo} if tipo else {})
    pagina = ler_pagina(rede.pedir("GET", f"{_DOU}consulta/-/buscar/dou?{urlencode(consulta)}", aceita="text/html", maximo=MAX_NORMATIVO).dados, fonte)
    try:
        achados = json.loads(pagina.xpath("string(//script[contains(@id, 'BuscaDouPortlet_params')])")).get("jsonArray")
    except (ValueError, AttributeError, RecursionError):
        raise formato(fonte) from None
    if not isinstance(achados, list) or not all(isinstance(x, dict) and isinstance(x.get("title"), str) and isinstance(x.get("hierarchyStr"), str) for x in achados):
        raise formato(fonte)
    return achados


def _titulo_no_diario(x: dict) -> str:
    """O título, ou o começo do texto quando o título é só "Portaria"."""
    titulo, texto = (re.sub(r" (?=[,.;])", "", " ".join(texto_do_html(x.get(k)).split())) for k in ("title", "content"))
    if not re.search(r"\d", titulo) and (m := re.match(rf"(?:{re.escape(titulo)} )?(\D{{3,80}} N[º°o.]* ?\d[\d.]*, DE .{{8,25}}? \d{{4}})\b", texto, re.I)):
        return m[1]
    return titulo


def _do_dou(rede: Rede, c: dict) -> list[dict]:
    """A busca acha também quem só cita o número: vale o que o tem no título e é do órgão. Quando ela enche a página, é repetida só com o tipo do ato."""
    achados = _publicados(rede, c)
    if len(achados) >= _CHEIA:
        achados += _publicados(rede, c, _NOMES[c["especie"]].removesuffix(" Normativa") if c["especie"] == "resolucao normativa" else _NOMES[c["especie"]])
    itens: dict[str, dict] = {}
    for x in achados:
        titulo = _titulo_no_diario(x)
        m = re.match(rf"{_TIPOS_DOU[c['especie']]}\b(?P<meio>.{{0,80}}?) n[º°o.]* ?(?P<n>\d[\d.]*)(?!\d)(?P<resto>.*)", sem_acento(titulo))
        if not m or int(m["n"].replace(".", "")) != c["numero"] or not re.search(rf"(?:^|/).{{0,40}}{NO_DIARIO[c['orgao']]}", sem_acento(x["hierarchyStr"])):
            continue
        ano, dia = re.search(r"\b(?:19|20)\d\d\b", m["resto"]), data(x.get("pubDate"))
        if ano and int(ano[0]) != c["ano"] or not ano and dia[:4] != str(c["ano"]):
            continue
        endereco = x.get("urlTitle") if isinstance(x.get("urlTitle"), str) and re.fullmatch(r"[\w./-]{1,300}", x["urlTitle"], re.A) else ""
        nome = limpo(re.sub(r" ?\(\*\)$", "", titulo), 200)
        item = _item(c, nome, dia, "", "", f"{_DOU}web/dou/-/{endereco}" if endereco else _DOU) | {
            "ano": c["ano"], "orgao": limpo(x["hierarchyStr"].replace("/", " / "), 200),
            "nota": "O Diário Oficial mostra a publicação. Ele não diz se o ato foi alterado ou revogado depois."}
        if (antes := itens.get(sem_acento(nome))) is None or dia < antes["data"]:             # republicado, fica a data da primeira publicação
            itens[sem_acento(nome)] = item
    return list(itens.values())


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
_COMPLETAS = {"CNJ": ("CNJ, atos normativos", "nos atos normativos do CNJ", _CNJ), "BCB": _NORMAS_BCB, "CMN": _NORMAS_BCB,
              "ANS": ("ANS, busca de legislação", "na legislação da ANS", f"{_ANS}link/legislacoes")}
_CHEIA = 75          # o máximo de resultados que a busca do Diário Oficial põe numa página
_DIARIO = ("Diário Oficial da União", "no Diário Oficial da União", f"{_DOU}consulta/")
_NO_LEXML = ("LexML, do Senado Federal", "no LexML, do Senado Federal", _LEXML)


def _ler(rede: Rede, c: dict) -> list[dict]:
    if c["orgao"] in _COMPLETAS:
        return (_do_cnj if c["orgao"] == "CNJ" else _do_ans if c["orgao"] == "ANS" else _do_bcb)(rede, c)
    if c["especie"] in _LEIS:
        return _do_lexml(rede, c)
    return c["orgao"] == "RFB" and _do_lexml(rede, c) or _do_dou(rede, c)          # as instruções da Receita mais antigas só estão no LexML


def _consultar(rede: Rede, guarda: Guarda, c: dict) -> dict:
    completa = c["orgao"] in _COMPLETAS
    nome, onde, link = _COMPLETAS.get(c["orgao"]) or (_NO_LEXML if c["especie"] in _LEIS else _DIARIO)
    procurado = f"{_nome(c)}{f', de {c['ano']}' if c['ano'] else ''}, {onde}"
    if not completa and not c["ano"]:
        return resposta("insuficiente", [], f"{procurado}, que só procura com o ano", nome, link)
    chave = f"ato:{c['orgao']}:{c['especie']}:{c['numero']}" + ("" if completa else f":{c['ano']}")
    if (guardado := guarda.obter(chave)) is None:
        itens = _ler(rede, c)
        guardado = resposta("", itens, "", nome, link)
        guarda.gravar(chave, guardado, DIAS if itens else DIAS_SEM_ACHAR)
    em, todos = guardado["consultado_em"], guardado["itens"]
    if c["orgao"] == "RFB" and todos and todos[0]["link"].startswith(_LEXML):
        nome, onde, link = _NO_LEXML
        procurado = f"{_nome(c)}, de {c['ano']}, {onde}"
    itens = [i for i in todos if c["ano"] in (None, i["ano"])]
    if not itens and not completa:
        return resposta("insuficiente", [], f"{procurado}, que não tem todos os atos", nome, link, em)
    if not itens:
        outros = f". Com esse número só há de {', '.join(dict.fromkeys(str(i['ano']) for i in todos[:5]))}" if todos else ""
        return resposta("nao_encontrado", todos[:5], procurado + outros, nome, link, em)
    if c["ano"] is None and len(itens) > 1:
        return resposta("insuficiente", itens[:5], f"{procurado}: há {len(itens)} com esse número, e falta o ano para saber qual é", nome, link, em)
    return resposta("encontrado", itens[:5], procurado, nome, link, em)


FONTES = {"ato": Fonte("Atos do CNJ, do Banco Central, da ANS e do Diário Oficial, e leis dos estados pelo LexML", _LEXML, _validar, _consultar,
                       lambda: list(ENDERECOS))}
