"""Se um processo existe, pelo número: pesquisa de jurisprudência do TJDFT, do TJPR e do TJSP e, para todos os outros ou quando ela não
acha, o Diário de Justiça Eletrônico Nacional (DJEN) e o DataJud, do CNJ (VER-01, ADR 92).

O número diz em que causas o escritório trabalha: não se guarda resposta nenhuma daqui. E as fontes devolvem muito mais do que o que
se quer conferir (partes, advogados, a sentença inteira). Só passam classe, órgão, relator, datas e a ementa de acórdão, que é feita
para circular. Site que muda de cara gera erro de formato, nunca "não encontrado": quem lê o relatório não tem como saber a diferença.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from collections.abc import Callable
from typing import Any

from lxml import etree
from lxml import html as lh

from .guarda import Guarda
from .rede import ErroConsulta, Fonte, Rede, Regra
from .stj import MAX_ITENS, data_iso, formato, limpo, pedido_invalido, resposta, sem_acento

_NUMERO = re.compile(r"(\d{7})-(\d\d)\.(\d{4})\.(\d)\.(\d\d)\.(\d{4})", re.A)
_BRASILIA = dt.timezone(dt.timedelta(hours=-3))
_UFS = ("ac", "al", "ap", "am", "ba", "ce", "dft", "es", "go", "ma", "mt", "ms", "mg", "pa", "pb", "pr", "pe", "pi", "rj", "rn", "rs", "ro", "rr", "sc",
        "se", "sp", "to")                 # na ordem dos códigos TR da Resolução CNJ 65/2008

_TJDFT = "https://jurisdf.tjdft.jus.br"
_TJPR = "https://portal.tjpr.jus.br/jurisprudencia/"
_CJPG = "https://esaj.tjsp.jus.br/cjpg/"
_EPROC = "https://eproc1g.tjsp.jus.br/eproc/externo_controlador.php?acao=jurisprudencia@jurisprudencia/"
_DJEN = "https://comunicaapi.pje.jus.br/api/v1/comunicacao"
_DATAJUD = "https://api-publica.datajud.cnj.jus.br"
_GET, _POST, _AMBOS = frozenset({"GET"}), frozenset({"POST"}), frozenset({"GET", "POST"})
ENDERECOS = {
    "jurisdf.tjdft.jus.br": Regra((re.compile(r"/api/v1/pesquisa"),), _POST, tentativas=3),     # às vezes a primeira pesquisa não vem
    "portal.tjpr.jus.br": Regra((re.compile(r"/jurisprudencia/"), re.compile(r"/jurisprudencia/publico/pesquisa\.do\?actionType=pesquisar")), _AMBOS),
    "esaj.tjsp.jus.br": Regra((re.compile(r"/cjpg/(?:pesquisar\.do)?"),), _GET),
    "eproc1g.tjsp.jus.br": Regra((re.compile(r"/eproc/externo_controlador\.php\?acao=jurisprudencia@jurisprudencia/(?:pesquisar|listar_resultados)"),), _AMBOS),
    "comunicaapi.pje.jus.br": Regra((re.compile(r"/api/v1/comunicacao"),), _GET, pausa_s=3.0),       # aceitam 20 pedidos por minuto
    "api-publica.datajud.cnj.jus.br": Regra((re.compile(r"/api_publica_[a-z0-9-]{3,8}/_search"),), _POST),
}

_CAMPOS_CJPG = ("conversationId", "dadosConsulta.pesquisaLivre", "numeroDigitoAnoUnificado", "foroNumeroUnificado", "dadosConsulta.nuProcessoAntigo",
                "classeTreeSelection.values", "classeTreeSelection.text", "assuntoTreeSelection.values", "assuntoTreeSelection.text",
                "agenteSelectedEntitiesList", "cdAgente", "nmAgente", "dadosConsulta.dtInicio", "dadosConsulta.dtFim", "varasTreeSelection.values",
                "varasTreeSelection.text")
_CAMPOS_EPROC = ("txtPesquisa", "hdnExibirPesquisaAvancada", "dtDecisaoInicio", "dtDecisaoFim", "hdnDecisaoInicio", "hdnDecisaoFim", "dtPublicacaoInicio",
                 "dtPublicacaoFim", "hdnPublicacaoInicio", "hdnPublicacaoFim")


def _validar(consulta: dict) -> dict:
    m = _NUMERO.fullmatch(consulta["numero"]) if set(consulta) == {"numero"} and isinstance(consulta["numero"], str) else None
    if not m or int(m[1] + m[3] + m[4] + m[5] + m[6] + m[2]) % 97 != 1:
        raise pedido_invalido()
    return dict(consulta)


def _item(numero: str, tribunal: str, **campos: str) -> dict:
    return dict.fromkeys(("classe", "orgao", "relator", "julgado_em", "publicado_em", "ementa", "grau", "link"), "") \
        | {"numero": numero, "tribunal": tribunal} | campos


def _em_segredo(item: dict) -> dict:
    return item | {"ementa": "", "orgao": ""}


def _fala_de_segredo(texto: str) -> bool:
    return "segredo de justica" in sem_acento(texto)


def _objeto(dados: bytes, fonte: str) -> dict:
    try:
        d = json.loads(dados)
    except (ValueError, RecursionError):
        d = None
    if not isinstance(d, dict):
        raise formato(fonte)
    return d


def _pagina(dados: bytes, fonte: str) -> Any:
    """A codificação declarada não vale: o TJPR diz ISO-8859-1 e manda UTF-8."""
    try:
        texto = dados.decode("utf-8")
    except UnicodeDecodeError:
        texto = dados.decode("cp1252", "replace")
    try:
        return lh.document_fromstring(texto.replace("\0", "").encode("utf-8"), parser=lh.HTMLParser(encoding="utf-8", no_network=True))
    except (etree.ParserError, etree.XMLSyntaxError, ValueError, AssertionError):
        raise formato(fonte) from None


def _da_classe(no: Any, classe: str) -> list:
    return no.xpath(".//*[contains(concat(' ', normalize-space(@class), ' '), $c)]", c=f" {classe} ")


def _campo(no: Any, rotulo: str) -> str:
    """O texto que vem depois de `rotulo` (sem acento, em minúsculas): no mesmo pedaço de texto ou no seguinte."""
    pedacos = [t for t in (" ".join(str(p).split()) for p in no.itertext()) if t]
    for i, t in enumerate(pedacos):
        nome, dois_pontos, valor = t.partition(":")
        if dois_pontos and sem_acento(nome).strip() == rotulo:
            return limpo(valor or "".join(pedacos[i + 1:i + 2]), 200)
    return ""


# ------------------------------------------------------------------ tribunais com pesquisa própria
def _tjdft(rede: Rede, numero: str) -> list[dict]:
    fonte = "a pesquisa do TJDFT"
    d = _objeto(rede.pedir("POST", f"{_TJDFT}/api/v1/pesquisa", aceita="application/json", json={
        "query": "", "termosAcessorios": [{"campo": "processo", "valor": numero}], "pagina": 0, "tamanho": MAX_ITENS}).dados, fonte)
    registros, total = d.get("registros"), d["hits"].get("value") if isinstance(d.get("hits"), dict) else None
    if not isinstance(registros, list) or type(total) is not int:
        raise formato(fonte)
    # O registro só traz o código da classe; o nome vem no resumo da busca, e só serve se for o mesmo para todos.
    classes = d["agregacoes"].get("classe") if isinstance(d.get("agregacoes"), dict) else None
    classe = limpo(classes[0].get("nome"), 200) if isinstance(classes, list) and len(classes) == 1 and isinstance(classes[0], dict) else ""
    itens = []
    for r in registros:
        if not isinstance(r, dict) or r.get("processo") != numero:
            continue
        acordao = r.get("base") == "acordaos"       # nas decisões, "ementa" é a decisão inteira, com o nome das partes
        item = _item(numero, "TJDFT", classe=classe, orgao=limpo(r.get("descricaoOrgaoJulgador"), 200), relator=limpo(r.get("nomeRelator"), 150),
                     julgado_em=_dia_em_brasilia(r.get("dataJulgamento")), publicado_em=_dia_em_brasilia(r.get("dataPublicacao")),
                     ementa=limpo(r.get("ementa")) if acordao else "", grau="2º grau" if acordao and not r.get("turmaRecursal") else "", link=_TJDFT)
        itens.append(_em_segredo(item) if r.get("segredoJustica") else item)
    if total and not itens:
        raise formato(fonte)
    return itens


def _dia_em_brasilia(texto: Any) -> str:
    try:
        return dt.datetime.fromisoformat(texto).astimezone(_BRASILIA).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return ""


def _tjpr(rede: Rede, numero: str) -> list[dict]:
    fonte, sessao = "a pesquisa do TJPR", rede.sessao()
    sessao.pedir("GET", _TJPR, aceita="text/html")
    pagina = _pagina(sessao.pedir("POST", f"{_TJPR}publico/pesquisa.do?actionType=pesquisar", aceita="text/html", formulario={
        "criterioPesquisa": "", "processo": numero, "idLocalPesquisa": "1", "ambito": "-1", "idsTipoDecisaoSelecionados": "-1",
        "segredoJustica": "pesquisar com", "iniciar": "Pesquisar"}).dados, fonte)
    itens, do_tribunal = [], 0
    for linha in pagina.iter("tr"):
        dados = linha.xpath("./td/div[contains(@class, 'juris-tabela-propriedades')]")
        if not dados or "cidh" in (linha.get("class") or "").split():      # a pesquisa traz junto decisões da Corte Interamericana
            continue
        do_tribunal += 1
        dados, tudo = dados[0], limpo(dados[0].text_content(), 1000)
        if numero not in tudo:
            continue
        ementa = limpo(" ".join(e.text_content() for e in linha.xpath("./td[2]//div[starts-with(@id, 'ementa')]")[:1]))
        item = _item(numero, "TJPR", orgao=_campo(dados, "orgao julgador"), relator=_campo(dados, "relator") or _campo(dados, "relatora"),
                     julgado_em=data_iso(_campo(dados, "data julgamento")), ementa=ementa if "(Acórdão)" in tudo else "", link=_TJPR)
        itens.append(_em_segredo(item) if _fala_de_segredo(f"{tudo} {ementa[:300]}") else item)
    if not itens:
        total = re.search(r"(\d[\d.]{0,12}) registro\(s\)(?! da Corte)", " ".join(pagina.text_content().split()))
        if do_tribunal or not total or (total[1] != "0" and not _da_classe(pagina, "cidh")):
            raise formato(fonte)
    return itens


def _cjpg(rede: Rede, numero: str) -> list[dict]:
    """Sentenças do TJSP. O magistrado não vai em `relator`, nem a data em `publicado_em`: a citação costuma ser do acórdão."""
    if numero.endswith(".0000"):        # processo que nasce no tribunal não tem sentença
        return []
    fonte, sessao = "a pesquisa de sentenças do TJSP", rede.sessao()
    sessao.pedir("GET", _CJPG, aceita="text/html")
    campos = dict.fromkeys(_CAMPOS_CJPG, "") | {"dadosConsulta.nuProcesso": numero, "tipoNumero": "UNIFICADO", "contadoragente": "0",
                                                "contadorMaioragente": "0", "dadosConsulta.ordenacao": "DESC"}
    pagina = _pagina(sessao.pedir("GET", f"{_CJPG}pesquisar.do?" + "&".join(f"{k}={v}" for k, v in campos.items()), aceita="text/html").dados, fonte)
    itens = []
    for linha in _da_classe(pagina, "fundocinza1"):
        if numero not in {" ".join(n.text_content().split()) for n in _da_classe(linha, "fonteNegrito")}:
            continue
        item = _item(numero, "TJSP", classe=_campo(linha, "classe"), grau="1º grau", link=_CJPG,
                     orgao=" - ".join(p for p in (_campo(linha, "foro"), _campo(linha, "vara")) if p))
        itens.append(_em_segredo(item) if _fala_de_segredo(linha.text_content()) else item)
    if not itens and (_da_classe(pagina, "fundocinza1") or not re.search(r"nao foi encontrado|nenhum resultado|nao ha resultado",
                                                                         " ".join(sem_acento(pagina.text_content()).split()))):
        raise formato(fonte)
    return itens


def _eproc(rede: Rede, numero: str) -> list[dict]:
    """Acórdãos e decisões do TJSP no eproc, que substitui o e-SAJ aos poucos."""
    fonte, sessao = "a pesquisa do eproc do TJSP", rede.sessao()
    sessao.pedir("GET", f"{_EPROC}pesquisar", aceita="text/html")
    pagina = _pagina(sessao.pedir("POST", f"{_EPROC}listar_resultados", aceita="text/html", codificacao="iso-8859-1", formulario=dict.fromkeys(
        _CAMPOS_EPROC, "") | {"txtProcesso": numero, "selOrigem[]": ["5"], "selTipoDocumento[]": ["1", "2"], "chkAgruparResultados": "on",
                              "rdoCampo": "I"}).dados, fonte)
    itens = []
    for cartao in _da_classe(pagina, "resultadoItem"):
        campos = {}
        for r in _da_classe(cartao, "resLabel"):
            valor = r.getnext()
            if valor is not None:
                campos.setdefault(sem_acento(limpo(r.text_content(), 60)), valor.text_content())
        processo = limpo(campos.get("processo"), 300)
        if numero not in processo:
            continue
        acordao = any(limpo(t.text_content(), 60) == "Acórdão" for t in _da_classe(cartao, "resValueTipoJurisprudencia"))
        item = _item(numero, "TJSP", classe=processo.partition(" - ")[2].strip(), orgao=limpo(campos.get("orgao julgador"), 200),
                     relator=limpo(campos.get("relator"), 150), julgado_em=data_iso(campos.get("data do julgamento")),
                     publicado_em=data_iso(campos.get("data da publicacao")), ementa=limpo(campos.get("ementa")) if acordao else "", grau="2º grau",
                     link=f"{_EPROC}pesquisar")
        itens.append(_em_segredo(item) if _fala_de_segredo(" ".join(campos.values())[:5000]) else item)
    if not itens:
        total = pagina.xpath("string(//input[@id='hdnTotalResultado']/@value)")
        if _da_classe(pagina, "resultadoItem") or not (total == "0" or re.search(
                r"nenhum resultado|(?<![\d.])0 documentos encontrados", " ".join(sem_acento(pagina.text_content()).split()))):
            raise formato(fonte)
    return itens


# ------------------------------------------------------------------ fontes do CNJ
def _djen(rede: Rede, numero: str) -> list[dict]:
    """Uma entrada por classe e órgão, com a data da comunicação mais recente em `comunicado_em`: ela não é a data da decisão citada."""
    d = _objeto(rede.pedir("GET", f"{_DJEN}?numeroProcesso={re.sub('[^0-9]', '', numero)}&pagina=1&itensPorPagina=5", aceita="application/json").dados,
                "o DJEN")
    comunicacoes, total, itens = d.get("items"), d.get("count"), {}
    if not isinstance(comunicacoes, list) or type(total) is not int:
        raise formato("o DJEN")
    for x in comunicacoes:
        if not isinstance(x, dict) or x.get("numero_processo") != re.sub(r"\D", "", numero):
            continue
        item = _item(numero, limpo(x.get("siglaTribunal"), 20), classe=limpo(x.get("nomeClasse"), 200).upper(), orgao=limpo(x.get("nomeOrgao"), 200),
                     link="https://comunica.pje.jus.br/", comunicado_em=data_iso(x.get("data_disponibilizacao")))
        if _fala_de_segredo(str(x.get("texto") or "")):
            item = _em_segredo(item)
        igual = itens.setdefault((item["tribunal"], item["classe"], item["orgao"]), item)
        igual["comunicado_em"] = max(igual["comunicado_em"], item["comunicado_em"])
    if total and not itens:
        raise formato("o DJEN")
    return list(itens.values())


def _chave_datajud() -> str:
    """Vazia, o DataJud não é perguntado."""
    return os.environ.get("AUTOSPDF_DATAJUD_CHAVE", "").strip()


def _indice_datajud(numero: str) -> str:
    """O nome do tribunal nos endereços do DataJud, ou "" para os que não estão lá."""
    j, tr = _NUMERO.fullmatch(numero).group(4, 5)
    n = int(tr)
    if j in "36" and n == 0:
        return {"3": "stj", "6": "tse"}[j]
    if j in "68" and 1 <= n <= 27:
        return ("tre-" if j == "6" else "tj") + _UFS[n - 1]
    if j == "4" and 1 <= n <= 6:
        return f"trf{n}"
    if j == "5" and n <= 24:
        return f"trt{n}" if n else "tst"
    if j == "7" and n == 0:
        return "stm"
    return {"13": "tjmmg", "21": "tjmrs", "26": "tjmsp"}.get(tr, "") if j == "9" else ""


def _datajud(rede: Rede, numero: str) -> list[dict]:
    d = _objeto(rede.pedir("POST", f"{_DATAJUD}/api_publica_{_indice_datajud(numero)}/_search", aceita="application/json",
                           autorizacao=f"APIKey {_chave_datajud()}",
                           json={"size": MAX_ITENS, "query": {"match": {"numeroProcesso": re.sub(r"\D", "", numero)}},
                                 "_source": ["numeroProcesso", "tribunal", "grau", "nivelSigilo", "classe.nome", "orgaoJulgador.nome"]}).dados, "o DataJud")
    achados = d["hits"].get("hits") if isinstance(d.get("hits"), dict) else None
    if not isinstance(achados, list):
        raise formato("o DataJud")
    itens = []
    for x in achados:
        s = x.get("_source") if isinstance(x, dict) else None
        if not isinstance(s, dict) or s.get("numeroProcesso") != re.sub(r"\D", "", numero):
            continue
        nome = lambda k, s=s: limpo(s[k].get("nome"), 200) if isinstance(s.get(k), dict) else ""  # noqa: E731
        item = _item(numero, limpo(s.get("tribunal"), 20), classe=nome("classe"), orgao=nome("orgaoJulgador"), link="https://www.cnj.jus.br/sistemas/datajud/",
                     grau={"G1": "1º grau", "G2": "2º grau"}.get(s.get("grau"), ""))
        itens.append(_em_segredo(item) if s.get("nivelSigilo") else item)
    if achados and not itens:
        raise formato("o DataJud")
    return itens


# ------------------------------------------------------------------ a consulta
_Etapa = tuple[str, str, tuple[Callable[[Rede, str], list[dict]], ...]]
_DJEN_ETAPA: _Etapa = ("Diário de Justiça Eletrônico Nacional (DJEN)", "https://comunica.pje.jus.br/", (_djen,))
_PROPRIAS: dict[str, _Etapa] = {
    "8.07": ("pesquisa de jurisprudência do TJDFT", _TJDFT, (_tjdft,)), "8.16": ("pesquisa de jurisprudência do TJPR", _TJPR, (_tjpr,)),
    "8.26": ("pesquisas do TJSP (sentenças e eproc)", _CJPG, (_eproc, _cjpg))}


_DATAJUD_ETAPA: _Etapa = ("DataJud, do CNJ", "https://www.cnj.jus.br/sistemas/datajud/", (_datajud,))


def _consultar(rede: Rede, guarda: Guarda, consulta: dict) -> dict:
    numero = consulta["numero"]
    etapas = [e for e in (_PROPRIAS.get(numero[16:20]), _DJEN_ETAPA) if e]
    if _chave_datajud() and _indice_datajud(numero):
        etapas.append(_DATAJUD_ETAPA)
    falhas: list[ErroConsulta] = []
    procurados, sem_resposta = [], []
    for nome, link, buscas in etapas:
        itens, antes = [], len(falhas)
        for buscar in buscas:
            try:
                itens += buscar(rede, numero)
            except ErroConsulta as e:
                falhas.append(e)
        (sem_resposta if len(falhas) > antes else procurados).append(nome)
        if itens:
            aviso = f" Sem resposta completa: {'; '.join(sem_resposta)}." if sem_resposta else ""
            return resposta("encontrado", itens[:MAX_ITENS], f"Número do processo: {'; '.join(dict.fromkeys([*procurados, nome]))}.{aviso}", nome, link)
    if sem_resposta == [_DATAJUD_ETAPA[0]]:
        # O DataJud só completa os outros: mudo sozinho, não vira fonte fora do ar, e não se diz que o processo não foi encontrado.
        return resposta("insuficiente", [], f"Número do processo: {'; '.join(procurados)}. O DataJud não respondeu.", *_DJEN_ETAPA[:2])
    if falhas:        # com uma fonte muda, não se pode dizer que não foi encontrado
        raise falhas[0]
    return resposta("nao_encontrado", [], f"Número do processo: {'; '.join(procurados)}. Processo antigo, em segredo de justiça ou sem publicação "
                    "recente não aparece ali.", etapas[-1][0], etapas[-1][1])


def _sites() -> list[str]:
    return [h for h in ENDERECOS if h not in _DATAJUD or _chave_datajud()]


FONTES = {"processo": Fonte("Tribunais e CNJ, por número de processo", "https://comunica.pje.jus.br/", _validar, _consultar, _sites)}
