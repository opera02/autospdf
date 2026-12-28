"""Tabelas da verificação de citações: súmulas, temas, leis e a numeração dos processos.

Saem de arquivos oficiais, por `scripts/tabelas_juridicas.py`, e dizem de quando são: servem sem internet e respondem o que a consulta não
alcança. O que a fonte oficial não confirmou vem marcado (`conferida`, situação "desconhecida"), porque só um dado conferido pode dizer que
uma citação está errada. O texto das leis mais citadas está em `dados/leis`, no mesmo formato em que o serviço de consultas o guarda.
"""
from __future__ import annotations

import gzip
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from ..consultas import pangea
from ..consultas.leis import _identificacao, _montar, responder_artigo

PASTA = Path(__file__).resolve().parent / "dados"
ESTADOS = {
    "AC": "acre", "AL": "alagoas", "AP": "amapa", "AM": "amazonas", "BA": "bahia", "CE": "ceara", "DF": "distrito federal", "ES": "espirito santo",
    "GO": "goias",
    "MA": "maranhao", "MT": "mato grosso", "MS": "mato grosso do sul", "MG": "minas gerais", "PA": "para", "PB": "paraiba", "PR": "parana",
        "PE": "pernambuco",
    "PI": "piaui", "RJ": "rio de janeiro", "RN": "rio grande do norte", "RS": "rio grande do sul", "RO": "rondonia", "RR": "roraima", "SC": "santa catarina",
    "SE": "sergipe", "SP": "sao paulo", "TO": "tocantins",
}
UFS = tuple(ESTADOS)               # na ordem do número do tribunal (Resolução CNJ 65/2008)
SUPERIORES = {"1.00": "STF", "2.00": "CNJ", "3.00": "STJ", "4.90": "CJF", "5.00": "TST", "5.90": "CSJT", "6.00": "TSE", "7.00": "STM",
              "9.13": "TJMMG", "9.21": "TJMRS", "9.26": "TJMSP"}
_eproc = lambda onde: f"https://{onde}/externo_controlador.php?acao=jurisprudencia@jurisprudencia/pesquisar"  # noqa: E731
PESQUISA = {
    "STF": "https://jurisprudencia.stf.jus.br/", "STJ": "https://scon.stj.jus.br/SCON/", "TST": "https://jurisprudencia.tst.jus.br/",
    "TSE": "https://jurisprudencia.tse.jus.br/",
    "TJSP": "https://esaj.tjsp.jus.br/cjsg/consultaCompleta.do", "TJPR": "https://portal.tjpr.jus.br/jurisprudencia/", "TJDFT": "https://jurisdf.tjdft.jus.br/",
    "TJRS": "https://www.tjrs.jus.br/buscas/jurisprudencia/?aba=jurisprudencia", "TNU": "https://www.cjf.jus.br/jurisprudencia/unificada/",
    "CJF": "https://www.cjf.jus.br/", "CNJ": "https://www.cnj.jus.br/", "CSJT": "https://www.csjt.jus.br/", "STM": "https://jurisprudencia.stm.jus.br/",
    "TRF1": "https://jurisprudencia.cjf.jus.br/unificada/index.xhtml", "TRF2": _eproc("eproc.trf2.jus.br/eproc"), "TRF3": "https://web.trf3.jus.br/jurisprudencia/",
    "TRF4": _eproc("jurisprudencia.trf4.jus.br/eproc2trf4"), "TRF5": "https://juliapesquisa.trf5.jus.br/julia-pesquisa/pesquisa",
    "TRF6": _eproc("eproc2g.trf6.jus.br/eproc"), **{f"TRT{n}": "https://jurisprudencia.jt.jus.br/jurisprudencia-nacional/pesquisa" for n in range(1, 25)},
    "TJAC": "https://esaj.tjac.jus.br/cjsg/consultaCompleta.do", "TJAL": "https://www2.tjal.jus.br/cjsg/consultaCompleta.do",
    "TJAM": "https://consultasaj.tjam.jus.br/cjsg/consultaCompleta.do", "TJAP": "https://tucujuris.tjap.jus.br/tucujuris/pages/consultar-jurisprudencia/consultar-jurisprudencia.html",
    "TJBA": "https://jurisprudencia.tjba.jus.br/", "TJCE": "https://esaj.tjce.jus.br/cjsg/consultaCompleta.do", "TJES": "https://sistemas.tjes.jus.br/consulta-jurisprudencia/",
    "TJGO": "https://projudi.tjgo.jus.br/ConsultaJurisprudencia", "TJMA": "https://jurisconsult.tjma.jus.br/", "TJMG": "https://www5.tjmg.jus.br/jurisprudencia/formEspelhoAcordao.do",
    "TJMS": "https://esaj.tjms.jus.br/cjsg/consultaCompleta.do", "TJMT": "https://jurisprudencia.tjmt.jus.br/", "TJPA": "https://jurisprudencia.tjpa.jus.br/",
    "TJPB": "https://pje-jurisprudencia.tjpb.jus.br/", "TJPE": "https://www.tjpe.jus.br/consultajurisprudenciaweb/xhtml/consulta/consulta.xhtml",
    "TJPI": "https://jurisprudencia.tjpi.jus.br/", "TJRJ": "https://www3.tjrj.jus.br/ejuris/ConsultarJurisprudencia.aspx", "TJRN": "https://jurisprudencia.tjrn.jus.br/",
    "TJRO": "https://juris.tjro.jus.br/", "TJRR": "https://jurisprudencia.tjrr.jus.br/", "TJSC": "https://busca.tjsc.jus.br/jurisprudencia/",
    "TJSE": "https://www.tjse.jus.br/portal/consultas/jurisprudencia/judicial", "TJTO": "https://jurisprudencia.tjto.jus.br/",
    "TJMMG": "https://jurisprudencia.tjmmg.jus.br/", "TJMRS": "https://www.tjmrs.jus.br/jurisprudencia", "TJMSP": "https://jurisprudencia-client.tjmsp.jus.br/",
}
PRIMEIRO_GRAU = {"TJSP": "https://esaj.tjsp.jus.br/cjpg/"}         # onde as sentenças têm pesquisa separada da dos acórdãos


@lru_cache(maxsize=None)
def _dados(nome: str) -> dict:
    caminho = PASTA / nome
    return json.loads(gzip.decompress(caminho.read_bytes()) if nome.endswith(".gz") else caminho.read_bytes())


def _fontes() -> dict[str, dict]:
    return {"sumula:STJ": _dados("sumulas_stj.json.gz")["fonte"], "sumula:TST": _dados("sumulas_tst.json.gz")["fonte"], "tema:STJ": _dados("temas_stj.json.gz")["fonte"],
            "precedente": _dados("precedentes_bnp.json.gz")["fonte"], "norma": _dados("leis.json")["fonte"]}


FONTES: dict[str, dict] = _fontes()      # por tabela: nome, link oficial, "em" (dia da conferência) e "ultimo" (último número, ou quantos itens)


def sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)).lower()


def ultimo(tabela: str) -> int | None:
    """O último número da tabela ("sumula:STJ", "sumula:SDI1", "tema:STJ")."""
    if tabela in FONTES:
        return FONTES[tabela]["ultimo"]
    familia = _dados("sumulas_tst.json.gz")["itens"].get(tabela.removeprefix("sumula:"))
    return max(map(int, familia)) if familia else None


def sumula(tribunal: str, numero: int, vinculante: bool = False) -> dict | None:
    """{"texto", "situacao": "vigente" | "cancelada" | "alterada" | …, "nota"}; None se a tabela não tem o tribunal ou o número.
    Também responde pelas orientações do TST ("SDI1", "SDI1T", "SDI2", "SDC", "TP") e pelos precedentes normativos ("PN")."""
    if tribunal == "STF":
        itens = precedente("STF", "SV" if vinculante else "SUM", numero)["itens"]
        nomes = {"cancelado": "cancelada", "alterado": "alterada", "superado": "superada"}
        return {"texto": itens[0]["texto"], "situacao": nomes.get(itens[0]["efeito"], itens[0]["situacao"].lower()),
                "nota": itens[0]["nota"]} if itens else None
    return _dados("sumulas_stj.json.gz" if tribunal == "STJ" else "sumulas_tst.json.gz")["itens"].get(tribunal, {}).get(str(numero))


def tema(tribunal: str, numero: int) -> dict | None:
    """{"situacao", "questao", "tese", "orgao", "afetado_em", "julgado_em"} de um tema repetitivo do STJ."""
    return _dados("temas_stj.json.gz")["itens"].get(tribunal, {}).get(str(numero))


def precedente(tribunal: str, especie: str, numero: int) -> dict | None:
    """O que o serviço de consultas responderia pelo banco do CNJ, tirado da cópia que vem no programa; None para o que a cópia não leva: as ações do
    STF, que são muitas e o banco não tem todas, e as súmulas do STJ, que têm tabela própria."""
    if not pangea.tem(tribunal, especie) or especie in pangea.ACOES or (tribunal, especie) == ("STJ", "SUM"):
        return None
    lista, f = _dados("precedentes_bnp.json.gz")["itens"].get(f"{tribunal}:{especie}", {}), FONTES["precedente"]
    r = pangea.resultado(tribunal, especie, numero, lista.get(str(numero)), len(lista), max(map(int, lista), default=0), em=f["em"],
                         onde=f"na cópia de {'/'.join(reversed(f['em'].split('-')))} do Banco Nacional de Precedentes do CNJ")
    return r | {"origem": {"nome": f["nome"], "link": f["link"], "em": f["em"], "internet": False}}


TEMAS = {"STF": ("RG",), "TST": ("IRR",), "TNU": ("PUIL",)}


def listas_do_tema(tribunal: str, incidente: str) -> tuple[str, ...]:
    """Em que listas do banco o tema pode estar: nos tribunais locais, "Tema 5" pode ser do IRDR ou do IAC."""
    return (incidente,) if incidente else TEMAS.get(tribunal, ("IRDR", "IAC"))


def tem_o_tema(tribunal: str, incidente: str, numero: int) -> bool:
    """A cópia do banco tem este número entre os temas do tribunal?"""
    return any(str(numero) in _dados("precedentes_bnp.json.gz")["itens"].get(f"{tribunal}:{e}", {}) for e in listas_do_tema(tribunal, incidente))


@lru_cache(maxsize=256)
def ultimo_tema(tribunal: str, incidente: str) -> int:
    """O maior número entre os temas do tribunal na cópia do banco; 0 se ela não tem nenhum."""
    return max((int(n) for e in listas_do_tema(tribunal, incidente) for n in _dados("precedentes_bnp.json.gz")["itens"].get(f"{tribunal}:{e}", {})), default=0)


_NUMERACAO = {"RE": "RE", "ARE": "RE", "AI": "AI"}           # no STF, o ARE divide a numeração com o RE, e o AI tem a dele


@lru_cache(maxsize=1)
def _paradigmas() -> dict[tuple[str, int], int]:
    itens = _dados("precedentes_bnp.json.gz")["itens"]["STF:RG"]
    return {(_NUMERACAO[classe], int(numero.replace(".", ""))): int(n) for n, x in itens.items() for classe, _, numero in [x.get("processo", "").partition(" ")] if classe}


def tema_do_processo(classe: str, numero: int) -> int | None:
    """O tema da repercussão geral em que este recurso ao STF é o processo paradigma: 69 para o RE 574.706."""
    return _paradigmas().get((_NUMERACAO.get(classe, ""), numero))


@lru_cache(maxsize=1)
def _leis() -> dict[tuple[str, int], dict]:
    return {(x["tipo"], x["numero"]): x for x in _dados("leis.json")["itens"]}


def norma(tipo: str, numero: int) -> dict | None:
    return _leis().get((tipo, numero))


def ultima_lei(tipo: str) -> dict | None:
    """{"numero", "ano"} da última lei ordinária, lei complementar ou emenda no dia da tabela; None para o que já recomeçou a numeração (decretos,
    decretos-leis e medidas provisórias)."""
    return _dados("leis.json")["ultimas"].get(tipo)


@lru_cache(maxsize=1)
def nomes_de_leis() -> dict[str, dict]:
    """Sigla ou nome, sem acento e em minúsculas, para a lei."""
    return {sem_acento(nome): lei for lei in _leis().values() for nome in (lei["sigla"], *lei["nomes"]) if nome}


def alcance() -> list[dict]:
    """O que a administração vê de cada tabela: o nome, o dia da conferência e até onde ela vai."""
    vai = {nome: f"até o número {f['ultimo']:,}".replace(",", ".") for nome, f in FONTES.items()}
    vai["norma"] = f"{FONTES['norma']['ultimo']} leis, {len(list((PASTA / 'leis').glob('*.json.gz')))} com o texto"
    quantos, com_sumulas = f"{FONTES['precedente']['ultimo']:,}".replace(",", "."), sum(k.endswith(":SUM") for k in _dados("precedentes_bnp.json.gz")["itens"])
    vai["precedente"] = f"{quantos} precedentes: súmulas e temas do STF, temas do TST e da TNU, IRDR e IAC dos tribunais, e súmulas de {com_sumulas - 1} deles"
    return [{"nome": f["nome"], "em": f["em"], "alcance": vai[nome]} for nome, f in FONTES.items()]


def nome_da_lei(lei: dict) -> str:
    """Como o relatório chama a lei: a sigla que todos usam ou o nome dela, que a tabela guarda em minúsculas."""
    if lei["tipo"] == "CON":
        return "Constituição Federal"
    return lei["sigla"] or re.sub(r"[^\W\d_]+", lambda m: m[0] if m[0] in ("a", "à", "o", "da", "das", "de", "do", "dos", "e", "sobre", "contra") else
        m[0].upper() if m[0] in ("fgts", "iss", "adi", "adc", "adpf") else m[0].capitalize(), lei["nomes"][0])


@lru_cache(maxsize=12)
def _texto_da_lei(tipo: str, numero: int) -> dict | None:
    caminho = PASTA / "leis" / f"{tipo}-{numero}.json.gz"
    return json.loads(gzip.decompress(caminho.read_bytes())) if caminho.is_file() else None


def artigo(tipo: str, numero: int, campos: dict) -> dict | None:
    """O que o serviço de consultas responderia sobre o dispositivo, tirado do texto que vem no programa; None se a lei não tem texto aqui."""
    if not (lei := _texto_da_lei(tipo, numero)):
        return None
    f = lei["fonte"]
    return responder_artigo(lei["norma"], {"urn": lei["urn"], **campos}) | {"origem": {"nome": f["nome"], "link": f["link"], "em": f["em"], "internet": False}}


@lru_cache(maxsize=12)
def _por_artigo(tipo: str, numero: int) -> dict[str, list[list[str]]]:
    artigos: dict[str, list[list[str]]] = {}
    for x in (_texto_da_lei(tipo, numero) or {"norma": {"linhas": []}})["norma"]["linhas"]:
        artigos.setdefault(x[0].partition("_")[0], []).append(x)
    return artigos


def texto_do_artigo(tipo: str, numero: int, artigo: str, letra: str) -> str:
    """O artigo inteiro, uma linha por dispositivo, sem o corte que a resposta de `artigo` tem; vazio se o programa não tem o texto da lei ou se a lei
    não tem o artigo."""
    ident = _identificacao({"artigo": artigo, "letra": letra, "paragrafo": "", "inciso": "", "alinea": ""})[0]
    return "\n".join(_montar(_por_artigo(tipo, numero).get(ident, [])))


def homonimas(lei: dict) -> list[dict]:
    """As leis que já tiveram a mesma sigla: para o CPC, o de 1973."""
    base = lei["sigla"].partition("/")[0]
    return [x for x in _leis().values() if base and x is not lei and x["sigla"].partition("/")[0] == base]


def digito_cnj(numero: str) -> str:
    """O dígito verificador certo para o número do processo (Resolução CNJ 65/2008), qualquer que seja o que está nele."""
    d = re.sub(r"\D", "", numero)
    if len(d) != 20:
        raise ValueError("O número do processo tem 20 algarismos.")
    return f"{98 - int(d[:7] + d[9:] + '00') % 97:02d}"


def tribunal_cnj(numero: str) -> dict | None:
    """{"j", "tr", "tribunal", "link"} pelo segmento e pelo tribunal do número; None se essa combinação não existe."""
    d = re.sub(r"\D", "", numero)
    j, tr = d[13:14], d[14:16]
    if len(d) != 20:
        return None
    n, sigla = int(tr), SUPERIORES.get(f"{j}.{tr}")
    if sigla:
        pass
    elif j == "4" and 1 <= n <= 6:
        sigla = f"TRF{n}"
    elif j == "5" and 1 <= n <= 24:
        sigla = f"TRT{n}"
    elif j == "6" and 1 <= n <= 27:
        sigla = f"TRE-{UFS[n - 1]}"
    elif j == "7" and 1 <= n <= 12:
        sigla = "STM"
    elif j == "8" and 1 <= n <= 27:
        sigla = "TJDFT" if n == 7 else f"TJ{UFS[n - 1]}"
    else:
        return None
    return {"j": j, "tr": tr, "tribunal": sigla, "link": pagina_do_tribunal(sigla)}


def pagina_do_tribunal(sigla: str) -> str:
    """A pesquisa pública do tribunal, ou a página inicial dele quando o endereço da pesquisa não é conhecido."""
    if sigla in PESQUISA:
        return PESQUISA[sigla]
    return f"https://www.{sigla.lower()}.jus.br/" if re.fullmatch(r"(?:TJ(?:M)?[A-Z]{2}|TR[FT]\d{1,2}|TRE-[A-Z]{2})", sigla) else ""
