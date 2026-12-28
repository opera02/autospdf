"""Se um processo existe, pelo número: a pesquisa de jurisprudência do tribunal (`pesquisas.py`) e, para os que não têm uma que se possa usar ou
quando ela não acha, o Diário de Justiça Eletrônico Nacional (DJEN) e o DataJud, do CNJ (VER-01, ADR 92 e 110).

O número diz em que causas o escritório trabalha: não se guarda resposta nenhuma daqui. E as fontes devolvem muito mais do que o que
se quer conferir (partes, advogados, a sentença inteira). Só passam classe, órgão, relator, datas e a ementa de acórdão, que é feita
para circular. Site que muda de cara gera erro de formato, nunca "não encontrado": quem lê o relatório não tem como saber a diferença.
"""
from __future__ import annotations

import os
import re
from itertools import zip_longest

from . import pesquisas
from .guarda import Guarda
from .leitura import (NUMERO, do_primeiro_grau, em_segredo, fala_de_segredo, ler_objeto, montar_item, sem_nomes, so_a_ementa, so_algarismos,
                      texto_do_html)
from .rede import ErroConsulta, Fonte, Rede, Regra
from .stj import MAX_ITENS, data_iso, formato, limpo, pedido_invalido, resposta, sem_acento

_UFS = ("ac", "al", "ap", "am", "ba", "ce", "dft", "es", "go", "ma", "mt", "ms", "mg", "pa", "pb", "pr", "pe", "pi", "rj", "rn", "rs", "ro", "rr", "sc",
        "se", "sp", "to")                 # na ordem dos códigos TR da Resolução CNJ 65/2008

_DJEN = "https://comunicaapi.pje.jus.br/api/v1/comunicacao"
_DATAJUD = "https://api-publica.datajud.cnj.jus.br"
ENDERECOS = pesquisas.ENDERECOS | {
    "comunicaapi.pje.jus.br": Regra((re.compile(r"/api/v1/comunicacao"),), pausa_s=3.0),       # aceitam 20 pedidos por minuto
    "api-publica.datajud.cnj.jus.br": Regra((re.compile(r"/api_publica_[a-z0-9-]{3,8}/_search"),), frozenset({"POST"})),
}


def _validar(consulta: dict) -> dict:
    """`so_tribunal` pergunta só à pesquisa do próprio tribunal: é como a administração testa cada uma, sem gastar o limite do DJEN."""
    m = NUMERO.fullmatch(consulta["numero"]) if set(consulta) - {"so_tribunal"} == {"numero"} and isinstance(consulta["numero"], str) \
        and consulta.get("so_tribunal", True) is True else None
    if not m or int(m[1] + m[3] + m[4] + m[5] + m[6] + m[2]) % 97 != 1:
        raise pedido_invalido()
    return dict(consulta)


# ------------------------------------------------------------------ fontes do CNJ
def _djen(rede: Rede, numero: str) -> list[dict]:
    """Uma entrada por classe, órgão e ementa, com a data da comunicação mais recente em `comunicado_em`: ela não é a data da decisão citada. As que têm
    ementa vêm antes: é por aqui que se confere o acórdão do tribunal cuja pesquisa pede captcha."""
    d = ler_objeto(rede.pedir("GET", f"{_DJEN}?numeroProcesso={so_algarismos(numero)}&pagina=1&itensPorPagina=100", aceita="application/json",
                               maximo=12 * 1024 * 1024).dados, "o DJEN")
    comunicacoes, total, itens = d.get("items"), d.get("count"), {}
    if not isinstance(comunicacoes, list) or type(total) is not int:
        raise formato("o DJEN")
    for x in comunicacoes:
        if not isinstance(x, dict) or x.get("numero_processo") != so_algarismos(numero):
            continue
        item = montar_item(numero, limpo(x.get("siglaTribunal"), 20), classe=limpo(x.get("nomeClasse"), 200).upper(), orgao=limpo(x.get("nomeOrgao"), 200),
                     link="https://comunica.pje.jus.br/", comunicado_em=data_iso(x.get("data_disponibilizacao")), ementa=_ementa_do_diario(x))
        if fala_de_segredo(str(x.get("texto") or "")):
            item = em_segredo(item)
        igual = itens.setdefault((item["tribunal"], item["classe"], item["orgao"], item["ementa"]), item)
        igual["comunicado_em"] = max(igual["comunicado_em"], item["comunicado_em"])
    if total and not itens:
        raise formato("o DJEN")
    com_ementa = {k[:3] for k, i in itens.items() if i["ementa"]}
    return sorted((i for k, i in itens.items() if i["ementa"] or k[:3] not in com_ementa), key=lambda i: not i["ementa"])


_DE_ACORDAO, _DE_OUTRA_COISA = re.compile(r"acordao|ementa|relatorio e voto"), re.compile(r"sentenca|edital|\bata\b|certidao|audiencia|despacho|decisao|ordinatorio|outros")
_ACORDAM = re.compile(r"\bA ?C ?O ?R ?D ?A ?M\b|\bacordam\b")
_PAPEIS = (r"(?:Agravante|Agravad[oa]|Apelante|Apelad[oa]|Recorrente|Recorrid[oa]|Embargante|Embargad[oa]|Impetrante|Impetrad[oa]|Paciente|Requerente|Requerid[oa]|Exequente|"
           r"Executad[oa]|Autor(?:a|es)?|R[ée]u|Suscitante|Suscitad[oa])s?(?:\([A-Za-z]{1,3}\)){0,2}")
_DEPOIS_DA_EMENTA = re.compile(rf"\b(?:Advs?|Advogad[oa]s?(?:\([oa]s?\))?|Relatora?|{_PAPEIS})\.? ?:", re.I)
_PARTE = re.compile(rf"\b(?i:{_PAPEIS}) ?: ?([^:]{{5,120}}?)(?= (?i:Advs?|Advogad[oa]s?|Procurador|Defensor|Relatora?|{_PAPEIS})(?:\([A-Za-z]{{1,3}}\))?\.? ?:| ?\(| - )")


def _ementa_do_diario(x: dict) -> str:
    """A ementa, quando a publicação é de um acórdão. A sentença e o despacho também trazem ementas, mas dos processos que citam. Os nomes dos envolvidos,
    que o diário lista ao lado do texto, saem dela."""
    tipo = sem_acento(limpo(x.get("tipoDocumento"), 200))
    if do_primeiro_grau(limpo(x.get("nomeOrgao"), 200)) or not _DE_ACORDAO.search(tipo) and _DE_OUTRA_COISA.search(tipo):
        return ""
    texto = texto_do_html(x.get("texto"))
    if not _DE_ACORDAO.search(tipo) and not _ACORDAM.search(texto):
        return ""
    ementa = re.sub(r"^ementa(?:/voto)? ?[:.–-]? ?", "", so_a_ementa(texto), flags=re.I)
    if fim := _DEPOIS_DA_EMENTA.search(ementa):
        ementa = ementa[:fim.start()].rstrip(" .–-")
    lista = lambda k: [p for p in x[k] if isinstance(p, dict)] if isinstance(x.get(k), list) else []  # noqa: E731
    advogados = [a["advogado"].get("nome") for a in lista("destinatarioadvogados") if isinstance(a.get("advogado"), dict)]
    return sem_nomes(ementa, [p.get("nome") for p in lista("destinatarios")] + advogados + [m.strip(" .,-") for m in _PARTE.findall(texto[:6000])])


def _chave_datajud() -> str:
    """Vazia, o DataJud não é perguntado."""
    return os.environ.get("AUTOSPDF_DATAJUD_CHAVE", "").strip()


def _indice_datajud(numero: str) -> str:
    """O nome do tribunal nos endereços do DataJud, ou "" para os que não estão lá."""
    j, tr = NUMERO.fullmatch(numero).group(4, 5)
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
    d = ler_objeto(rede.pedir("POST", f"{_DATAJUD}/api_publica_{_indice_datajud(numero)}/_search", aceita="application/json",
                           autorizacao=f"APIKey {_chave_datajud()}",
                           json={"size": MAX_ITENS, "query": {"match": {"numeroProcesso": so_algarismos(numero)}},
                                 "_source": ["numeroProcesso", "tribunal", "grau", "nivelSigilo", "classe.nome", "orgaoJulgador.nome"]}).dados, "o DataJud")
    achados = d["hits"].get("hits") if isinstance(d.get("hits"), dict) else None
    if not isinstance(achados, list):
        raise formato("o DataJud")
    itens = []
    for x in achados:
        s = x.get("_source") if isinstance(x, dict) else None
        if not isinstance(s, dict) or s.get("numeroProcesso") != so_algarismos(numero):
            continue
        nome = lambda k, s=s: limpo(s[k].get("nome"), 200) if isinstance(s.get(k), dict) else ""  # noqa: E731
        item = montar_item(numero, limpo(s.get("tribunal"), 20), classe=nome("classe"), orgao=nome("orgaoJulgador"), link="https://www.cnj.jus.br/sistemas/datajud/",
                     grau={"G1": "1º grau", "G2": "2º grau"}.get(s.get("grau"), ""))
        itens.append(em_segredo(item) if s.get("nivelSigilo") else item)
    if achados and not itens:
        raise formato("o DataJud")
    return itens


# ------------------------------------------------------------------ a consulta
_DJEN_ETAPA: pesquisas.Etapa = ("Diário de Justiça Eletrônico Nacional (DJEN)", "https://comunica.pje.jus.br/", (_djen,))
_DATAJUD_ETAPA: pesquisas.Etapa = ("DataJud, do CNJ", "https://www.cnj.jus.br/sistemas/datajud/", (_datajud,))


def _consultar(rede: Rede, guarda: Guarda, consulta: dict) -> dict:
    """`parcial` diz que alguma das fontes não respondeu: o julgado citado pode estar nela, e o que diverge do achado não prova erro. `diario`, que a
    resposta é do diário, que só tem o que foi publicado nele: o acórdão citado pode ser outro."""
    numero = consulta["numero"]
    propria = pesquisas.PROPRIAS.get(numero[16:20])
    etapas = [e for e in (propria, None if propria and consulta.get("so_tribunal") else _DJEN_ETAPA) if e]
    if _chave_datajud() and _indice_datajud(numero) and not consulta.get("so_tribunal"):
        etapas.append(_DATAJUD_ETAPA)
    falhas: list[ErroConsulta] = []
    procurados, sem_resposta, sem_acordao = [], [], ()
    for nome, link, buscas in etapas:
        achados, antes = [], len(falhas)
        for buscar in buscas:
            try:
                achados.append(buscar(rede, numero))
            except ErroConsulta as e:
                falhas.append(e)
        (sem_resposta if len(falhas) > antes else procurados).append(nome)
        itens = [x for um_de_cada in zip_longest(*achados) for x in um_de_cada if x]        # a pesquisa que tem muitos não deixa os da outra de fora
        diario = nome == _DJEN_ETAPA[0]
        if itens and not diario and nome != etapas[-1][0] and not any(i["relator"] or i["ementa"] for i in itens):
            sem_acordao = itens, nome, link          # só a sentença, ou só a classe: o acórdão pode estar no diário, que é a etapa seguinte
            continue
        if sem_acordao:
            com_ementa = [i for i in itens if i["ementa"]]
            itens, diario = com_ementa + sem_acordao[0], bool(com_ementa)
            nome, link = (nome, link) if diario else sem_acordao[1:]
        if itens:
            aviso = f" Sem resposta completa: {'; '.join(sem_resposta)}." if sem_resposta else ""
            return resposta("encontrado", itens[:MAX_ITENS], f"Número do processo: {'; '.join(dict.fromkeys([*procurados, nome]))}.{aviso}", nome, link) | {
                "parcial": bool(sem_resposta), "diario": diario}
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
