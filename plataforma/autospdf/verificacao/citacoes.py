"""Reconhece as citações de um documento: súmulas, temas, leis e artigos, processos, precedentes, OJs, enunciados e atos.

Trabalha só com o que a pessoa vê. O texto passa antes por uma limpeza que não perde o lugar de cada letra (acentos, espaços, quebras de linha
e palavras partidas pelo fim da linha), porque a mesma citação aparece de muitas formas num PDF. Toda expressão tem repetição limitada: um
arquivo hostil não faz a leitura demorar mais do que o tamanho dele pede. Acima de MAX_MENCOES, a leitura para com o erro "citacoes_demais".

Cada tipo de `Citacao` leva em `dados`:
- sumula {tribunal, numero, vinculante, itens}; tema {tribunal, numero, incidente}
  nos dois, `dito` quando o tribunal está escrito junto do número, e não só na mesma frase; `perto` é o que a frase menciona sem dizer que é o dono
- norma {tipo, numero, ano, ano_dito, ano_escrito, sigla, nome, dispositivos: [{artigo, letra, paragrafo, inciso, alinea, caput}]}
- processo {numero, leitura_provavel, classe, segundo_grau, j, tr, tribunal, relator, orgao, julgado_em, publicado_em}
- precedente {tribunal, classe, sufixos, numero, uf, relator, orgao, julgado_em, publicado_em}
  nos dois, `datas_impossiveis` [[campo, como está escrita]] quando a data escrita não existe no calendário
- orientacao {tribunal, secao, numero}; enunciado {entidade, numero}; ato {especie, orgao, numero, ano, ano_dito, dispositivos}
  `ano_dito` é o ano como o documento escreve, e `ano` fica None quando os dois algarismos dele servem a dois séculos ("Decreto 2.681/12")
Tribunal que o documento não diz fica "" (e "?" na chave). Lei que o documento nomeia e o programa não conhece fica com `tipo` "". O primeiro texto
citado vai em `citado`; os outros, se forem diferentes, em `dados["outros_citados"]`.
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache

from ..cabecalhos import hoje
from ..consultas import pangea
from .modelo import Citacao, ErroVerificacao, Leitura, lugares, recorte, visivel
from .tabelas import (ESTADOS, UFS, nome_da_lei, nomes_de_leis, norma, sem_acento, tem_o_tema, tema_do_processo, texto_do_artigo, tribunal_cnj,
    ultimo_tema)

MAX_MENCOES = 300_000       # no documento todo: cada uma custa até 2 KB, e o trabalhador tem 2 GB
MAX_CITADO = 1500
PALAVRAS_CITADO = 6
MAX_OUTROS = 9              # textos diferentes atribuídos à mesma citação, além do primeiro


def _tabela_de_letras() -> dict[int, str]:
    tabela = {}
    for codigo in [*range(0x80, 0x250), *range(0x1E00, 0x1F00), *range(0xFF01, 0xFF5F)]:
        base = [c for c in unicodedata.normalize("NFKD", chr(codigo)) if not unicodedata.combining(c)]
        if len(base) == 1 and base[0].isascii() and base[0].isprintable():
            tabela[codigo] = base[0]
    # O número sobrescrito é chamada de nota, não algarismo do que vem antes: "Súmula 7²".
    for c in "²³¹":
        del tabela[ord(c)]
    return tabela | {ord(c): "o" for c in "°˚"} | {ord(c): "-" for c in "‐‑‒–—−"} | {ord(c): "'" for c in "‘’´`"} | {ord(c): " "
        for c in "\u2002\u2003\u2007\u2009\u200a\u202f\t\v\f\r"} \
        | {ord(c): '"' for c in "„«»"}


_LETRAS = _tabela_de_letras()
_MINUSCULAS = {i: chr(i + 32) for i in range(65, 91)}


def _minusculas(texto: str) -> str:
    baixo = texto.lower()
    return baixo if len(baixo) == len(texto) else texto.translate(_MINUSCULAS)      # "İ" vira duas letras e tiraria tudo do lugar


_EMENDA = re.compile(r"[\u0300-\u036f\u00ad\u200b-\u200f\u2060\ufeff]+|(?<=[a-zA-Z])- ?\n ?(?=[a-z])|(?<=[0-9])-\n(?=[0-9A-Z])|[ \n]{2,}|\n")


class _Texto:
    """`caixa` tem as letras sem acento, com maiúsculas; `baixo`, o mesmo em minúsculas. As posições valem para os dois."""

    def __init__(self, original: str) -> None:
        cru = original.translate(_LETRAS)
        partes, limpos, crus = [], [0], [0]
        fim = tamanho = 0
        for m in _EMENDA.finditer(cru):
            partes.append(cru[fim:m.start()])
            tamanho += m.start() - fim
            troca = self._troca(cru, m)
            partes.append(troca)
            tamanho, fim = tamanho + len(troca), m.end()
            limpos.append(tamanho)
            crus.append(fim)
        partes.append(cru[fim:])
        self.original, self._limpos, self._crus = original, limpos, crus
        self._mencoes = 0
        self.caixa = "".join(partes)
        self.baixo = _minusculas(self.caixa)

    @staticmethod
    def _troca(cru: str, m: re.Match) -> str:
        """Fim de linha vira espaço; só fim de frase ou linha em branco separa parágrafos."""
        achado = m[0]
        if achado[0] not in " \n-":
            return ""
        if achado[0] == "-":
            return "-" if cru[m.start() - 1].isdigit() else ""
        if "\n" not in achado:
            return " "
        antes, depois = cru[m.start() - 1:m.start()], cru[m.end():m.end() + 1]
        em_branco = achado.count("\n") > 1 and antes not in ",(-" and not (depois.islower() or depois.isdigit())
        return "\n" if em_branco or antes in ".!?:;" and not cru[max(0, m.start() - 5):m.start()].lower().endswith(_ABREVIADAS) else " "

    def no_original(self, pos: int) -> int:
        i = bisect_right(self._limpos, pos) - 1
        return min(self._crus[i] + pos - self._limpos[i], len(self.original))

    def contar(self, quantas: int = 1) -> None:
        """Soma as menções guardadas até aqui. A conta é feita durante a leitura, porque depois dela a memória já foi gasta."""
        self._mencoes += quantas
        if self._mencoes > MAX_MENCOES:
            raise ErroVerificacao("citacoes_demais", "O documento tem citações demais para uma verificação. Divida-o em partes e verifique cada uma.")

    def apagar(self, trechos: list[tuple[int, int]]) -> None:
        """Tira da frente o que já foi reconhecido, sem mudar as posições."""
        partes, fim = [], 0
        for a, b in trechos:
            partes += [self.caixa[fim:a], "#" * (b - a)]
            fim = b
        self.caixa = "".join([*partes, self.caixa[fim:]])
        self.baixo = _minusculas(self.caixa)


_ABREVIADAS = ("art.", "arts.", " n.", " inc.", " rel.", " min.", " des.", " c.", " e.", " p.", " sum.", " tel.", "resp.", "resps.", " ns.", " dr.", "c.c.",
    " dra.", " sr.", "(rel.", "(art.")


@dataclass(slots=True)
class _Achado:
    ini: int
    fim: int
    tipo: str
    dados: dict
    chave: str = ""
    rotulo: str = ""


_NO = r"(?: ?n(?:umeros?|s\.?|os?|\.? ?os?\.?|\.o?s?\.?|r\.?|um\.)?\.? ?(?=[0-9ol])| )?"
_NUM = r"(?:[0-9]{1,3}(?:\.[0-9]{3}){1,3}|[0-9]{1,11})"
_UF = "|".join(UFS).lower()
_HONRA = r"(?:(?:(?:e|c|eg|col|exc)\. ?|egregi[oa] |colend[oa] |excels[oa] |augusto |proprio |nosso ){0,2})"
_TRIBUNAL = (
    r"(?:stf|stj|tst|tse|stm|tnu|carf|tcu|csjt|supremo tribunal federal|supremo|superior tribunal de justica|tribunal superior do trabalho|"
    r"tribunal superior eleitoral|superior tribunal militar|turma nacional de uniformizacao|excelso pretorio|pretorio excelso|suprema corte|corte suprema|"
    r"tribunal da cidadania|tribunal de contas da uniao|tjdft|"
    rf"tj ?[/-]? ?(?:{_UF})|tre ?[/-]? ?(?:{_UF})|tr[ft] ?[/-]? ?(?:da )?[0-9]{{1,2}}a?(?: regiao)?|"
    r"tribunal regional (?:federal|do trabalho) da [0-9]{1,2}a? regiao|"
    r"tribunal de justica (?:do estado )?(?:d[aeo] )?(?:" + "|".join(sorted(ESTADOS.values(), key=len, reverse=True)) + r"))(?![a-z0-9])")
_NOMES_TRIBUNAL = {
    "supremo tribunal federal": "STF", "supremo": "STF", "excelso pretorio": "STF", "pretorio excelso": "STF", "suprema corte": "STF", "corte suprema": "STF",
    "superior tribunal de justica": "STJ", "tribunal da cidadania": "STJ", "tribunal superior do trabalho": "TST", "tribunal superior eleitoral": "TSE",
    "superior tribunal militar": "STM", "turma nacional de uniformizacao": "TNU", "tribunal de contas da uniao": "TCU",
}
_ROMANO = re.compile(r"(?=[IVXL])(?:X[LC]|L?X{0,3})(?:I[XV]|V?I{0,3})(?:-[A-Z](?![a-zA-Z]))?(?![a-zA-Z0-9])")
_ORDINAIS = {"primeir": 1, "segund": 2, "terceir": 3, "quart": 4, "quint": 5, "sext": 6, "setim": 7, "oitav": 8, "non": 9, "decim": 10, "vigesim": 20,
    "trigesim": 30}
_DEZENAS = {"decim": 10, "vigesim": 20, "trigesim": 30, "quadragesim": 40}
_MESES = {m: i for i, m in enumerate(("janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro",
    "dezembro"), 1)}
_DATA = r"[0-9]{1,2}(?: ?[./-] ?[0-9]{1,2} ?[./-] ?(?:[0-9]{4}|[0-9]{2})(?![0-9])|o? de (?:" + "|".join(_MESES) + r") de [0-9]{4})"


def _no_documento(t: _Texto, ini: int, fim: int) -> str:
    """O pedaço como está no documento, com os acentos."""
    return " ".join(t.original[t.no_original(ini):t.no_original(fim)].split())


def _inteiro(texto: str) -> int:
    return int(re.sub(r"\D", "", texto))


def _milhar(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _ano(texto: str) -> int:
    """O ano de uma data de julgado ou de publicação. Dois algarismos: até o ano que vem é deste século."""
    n = int(texto)
    return n if n > 99 else n + (2000 if n <= hoje().year % 100 + 1 else 1900)


def _ano_da_norma(dito: str) -> int | None:
    """O ano de uma lei ou de um ato. Com dois algarismos, só é certo quando este século ainda não chegou nele: "/12" pode ser 1912 ou 2012."""
    if len(dito) != 2:
        return int(dito) if dito[:1] > "0" else None      # nem o "0000" de um erro de digitação é ano
    return 1900 + int(dito) if int(dito) > hoje().year % 100 else None


def mesmo_ano(dito: str, ano: int) -> bool:
    """O ano que o documento escreve, com quatro ou com dois algarismos, pode ser `ano`?"""
    return dito in (str(ano), f"{ano % 100:02d}")


def _data(texto: str) -> str:
    numeros = re.findall(r"[0-9]+", texto)
    mes = next((i for nome, i in _MESES.items() if nome in texto), None)
    dia, mes, ano = (int(numeros[0]), mes, int(numeros[1])) if mes else (int(numeros[0]), int(numeros[1]), _ano(numeros[2]))
    try:
        return date(ano, mes, dia).isoformat()
    except ValueError:
        return ""


def _sigla_tribunal(texto: str) -> str:
    texto = texto.strip()
    if sigla := _NOMES_TRIBUNAL.get(texto):
        return sigla
    if texto.startswith("tribunal de justica"):
        estado = next(uf for uf, nome in sorted(ESTADOS.items(), key=lambda par: -len(par[1])) if texto.endswith(nome))
        return "TJDFT" if estado == "DF" else f"TJ{estado}"
    if texto.startswith("tr") and (m := re.search(r"[0-9]+", texto)):
        return ("TRF" if "federal" in texto or texto.startswith("trf") else "TRT") + str(int(m[0]))
    limpo = re.sub(r"[ /-]", "", texto).upper()
    return "TJDFT" if limpo == "TJDF" else f"TRE-{limpo[3:]}" if limpo.startswith("TRE") else limpo


def _romano(n: int) -> str:
    saida = ""
    for valor, letra in ((90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        saida, n = saida + letra * (n // valor), n % valor
    return saida


def _valor(romano: str) -> int:
    valores = [{"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}[c] for c in romano.split("-")[0]]
    return sum(-v if v < max(valores[i:]) else v for i, v in enumerate(valores))


_D = "[0-9OoIlBSQ]"
_CNJ = re.compile(
    rf"(?<![0-9A-Za-z.])(?:({_D}(?:[ .]?{_D}){{6}}) ?[-.] ?({_D} ?{_D}) ?[. ] ?({_D}(?: ?{_D}){{3}}) ?\. ?({_D}) ?\.? ?({_D} ?{_D}) ?\.? ?({_D}(?: ?{_D}){{3}})"
    r"|([0-9]{1,6})-([0-9]{2})\.([0-9]{4})\.([0-9])\.([0-9]{2})\.([0-9]{4})|([0-9]{20}))(?![0-9A-Za-z])")
_OCR = str.maketrans("OoQIlBS", "0001185")
_CLASSES_LOCAIS = (
    r"(?:(?:e-)?(?:ed-|ag-|agr-)?(?:rrag|airr|arr|rot?|rorsum|rr|ro|ap|ag)|ai|ac|apciv|apcrim|apl?|agint|agins|aginst|hc|ms|re|rese|resp|respel|rms|"
    r"rcl|cc|ar|"
    r"apelac(?:ao|oes)(?: (?:civel|criminal|remessa necessaria))?(?:/remessa necessaria)?|agravo (?:de instrumento|de peticao|interno|"
        r"regimental)(?: (?:civel|criminal))?|"
    r"recurso (?:ordinario|inominado|de revista|em sentido estrito|especial|extraordinario)(?: (?:trabalhista|civel))?|"
        r"embargos de declaracao(?: (?:civel|criminal))?|"
    r"habeas corpus(?: (?:criminal|civel))?|mandado de seguranca(?: (?:civel|criminal))?|remessa necessaria(?: civel)?|"
        r"conflito de competencia(?: civel)?|acao rescisoria|"
    r"reclamacao|execucao fiscal|cumprimento de sentenca|acao penal|acao civil publica|procedimento comum(?: civel)?)")
# O pedaço olhado acaba antes do número: `_NO` sem o que ele exige depois.
_ANTES_DO_NUMERO = re.compile(rf"(?<![a-z0-9/-])({_CLASSES_LOCAIS})(?: ?[-,:] ?|{_NO.replace('(?=[0-9ol])', '')})$")
# O que diz que o processo está no 2º grau, antes do número ou logo depois dele. As siglas valem só com as maiúsculas: "Ap" e "AI", não "ap" e "ai".
_CLASSE_DO_TRIBUNAL = (
    r"(?<![A-Za-z0-9/-])(?:(?i:apelac(?:ao|oes)|(?:ap|apel|apl)\.|acordao|emb(?:argos|s?\.) ?(?:de )?(?:decl|infring|diverg)[a-z]{0,10}\.?|"
    r"(?:reexame|remessa) necessari[ao]|agravo (?:de instrumento|interno|regimental|em execucao)|recurso (?:em sentido estrito|de oficio|de apelacao)|"
    r"e\. ?dcl|edcl|agint|agrg|a\.i\.|conflito de competencia|acao rescisoria|irdr|iac)|Ap|AI|AC|Ag|EDs?|RESE)(?![a-z0-9])")
_DO_TRIBUNAL_ANTES = re.compile(_CLASSE_DO_TRIBUNAL + r"(?:(?!(?i:sentenc|vara |juizo|orige|cumprimento|execucao fiscal|acao |procedimento))"
    r"(?:(?i:n|no|proc|civ|crim|rev)\.|[^.;\n0-9])){0,40}$")
_DO_TRIBUNAL_DEPOIS = re.compile(r"[ ,(-]{0,3}(?:em |n[ao] )?" + _CLASSE_DO_TRIBUNAL + r"(?![^;\n]{0,30}[0-9]{5})")
_DO_JUIZADO = re.compile(r"(?:turma|colegio)s? recursa")
_DIZ_PROCESSO = re.compile(r"(?:process[oa]s?|autos|proc\.|cnj|numeracao unica|acao)[^.\n]{0,20}$")


def _processos(t: _Texto) -> list[_Achado]:
    achados = []
    for m in _CNJ.finditer(t.caixa):
        grupos = m.groups()
        exato = True
        if grupos[0]:
            letras = re.sub("[ .]", "", "".join(grupos[:6]))
            d = letras.translate(_OCR)
            exato = letras.isdigit() and re.sub(r" ?([-.]) ?", r"\1", m[0]) == f"{d[:7]}-{d[7:9]}.{d[9:13]}.{d[13]}.{d[14:16]}.{d[16:]}"
            if sum(c.isdigit() for c in letras) < 12:
                continue
        elif grupos[6]:
            d = grupos[6].zfill(7) + "".join(grupos[7:12])
        else:
            d = grupos[12]
        if d[9:11] not in ("19", "20") and not (grupos[0] and exato):       # escrito no formato do CNJ, é processo mesmo com o ano errado
            continue
        if grupos[12] and int(d[:7] + d[9:] + d[7:9]) % 97 != 1 and not _DIZ_PROCESSO.search(t.baixo[max(0, m.start() - 40):m.start()]):
            continue
        numero = f"{d[:7]}-{d[7:9]}.{d[9:13]}.{d[13]}.{d[14:16]}.{d[16:]}"
        base = max(0, m.start() - 60)
        classe = _ANTES_DO_NUMERO.search(t.baixo[base:m.start()])
        ini = base + classe.start(1) if classe else m.start()
        nome_classe = _no_documento(t, ini, base + classe.end(1)) if classe else ""
        if classe and len(classe[1]) < 4 and not nome_classe.isupper():
            ini, nome_classe = m.start(), ""
        tribunal = tribunal_cnj(numero) or {}
        segundo_grau = bool(_DO_TRIBUNAL_ANTES.search(t.caixa[base:m.start()]) or _DO_TRIBUNAL_DEPOIS.match(t.caixa[m.end():m.end() + 90])) \
            and not _DO_JUIZADO.search(t.baixo[base:m.end() + 90])
        dados = {"numero": numero, "leitura_provavel": "" if exato else numero, "classe": nome_classe, "segundo_grau": segundo_grau,
            "j": d[13], "tr": d[14:16], "tribunal": tribunal.get("tribunal", "")}
        t.contar()
        achados.append(_Achado(ini, m.end(), "processo", dados, f"processo:{numero}", f"Processo {numero}"))
    return achados


_NOME = r"[A-Z][A-Za-z'-]+(?:\.(?= [A-Z]))?(?: (?:d[aeo]s? |e )?[A-Z][A-Za-z'-]*\.?(?![a-z])){0,7}"
_RELATOR = re.compile(
    r"\b(?:[Rr]el|REL)(?:ator[a]?|ATOR[A]?|a)?\b\.?(?: ?\([aA]\))?(?P<acordao> ?(?:p/|para|P/|PARA) ?(?:o |O )?(?:ac|"
    r"AC)[A-Za-z]{0,6}\.?)?[:,]? ?(?:[oa] )?(?:[Ee]xm[oa]\.? )?(?:[Ss]r[a]?\.? )?"
    r"(?:(?:[Mm]in(?:istr[oa]|a)?|MIN(?:ISTR[OA]|A)?|[Dd]es(?:embargador[a]?|a)?|DES(?:EMBARGADOR[A]?|A)?|[Jj]uiz[a]?|JUIZ[A]?|[Cc]onselheir[oa]|"
        r"[Dd]r[a]?|DR[A]?)\b\.? ?(?:[Ff]ederal |FEDERAL |[Cc]onvocad[oa] )?){0,2}"
    rf"(?P<nome>{_NOME})")
_NAO_E_NOME = re.compile(r"\b(?:Primeira|Segunda|Terceira|Quarta|Quinta|Sexta|Setima|Oitava|Corte|Turma|Secao|Tribunal|Pleno|Plenario|Camara|DJe?|"
    r"DJEN|DEJT|Julg[a-z]*|PRIMEIRA|SEGUNDA|"
                         r"TERCEIRA|QUARTA|QUINTA|SEXTA|SETIMA|OITAVA|CORTE|TURMA|SECAO|TRIBUNAL|PLENO|PLENARIO|CAMARA|DJE|JULGADO|STJ|STF|TST)\b")
_ORGAO = re.compile(
    r"\b(?:(?:(?P<dezena>" + "|".join(_DEZENAS) + r")a[ -])?(?P<ordem>primeir|segund|terceir|quart|quint|sext|setim|oitav|decim|"
    r"[0-9]{1,2} ?(?=a))a (?P<tipo>turma|secao|camara|t\.)"
    r"(?P<resto>(?: (?:reservada )?(?:de direito (?:privado|publico|criminal|comercial|empresarial)|civel|criminal|recursal|especializada))?)"
    r"|(?P<nome>corte especial|tribunal pleno|plenario virtual|plenario|orgao especial|s[b]?di-?(?:2|ii|1|i)\b|sdc)\b|"
        r"(?P<curto>(?<![a-z0-9])[ts][1-6])(?![a-z0-9]))")
_JULGADO = re.compile(rf"\b(?:julgad[oa]s?|julgamento|julg\.|j\.|sessao(?: virtual)?|decisao)(?: (?:finalizado|concluido))?:? ?(?:em|de|do dia|"
    rf"realizada em|aos)? ?(?:sessao (?:virtual )?de )?({_DATA})")
# Depois de "p.", número com traço é de página: "DJe 91, p. 30-31-32".
_PUBLICADO = re.compile(
    rf"\b(?:d\.?j\.?e?n?|dejt|dou|publicad[oa]|publicacao|publ?\.|p\.(?! ?[0-9]{{1,4}} ?-))(?: ?(?:no|na))?(?: ?(?:d\.?j\.?e?n?|"
    rf"dejt))?(?:[/-][a-z]{{2,4}})?(?: ?n?\.?o? ?[0-9]{{1,4}},)?[:,]? ?(?:divulg(?:ado)?\.? ?)?(?:em|de|do dia)? ?({_DATA})")
# O ponto vem antes das exceções na expressão: olhar para trás em cada letra custava metade do tempo.
_FIM_DE_FRASE = re.compile(r"\n|\. " + "".join(rf"(?<!\b{x}\. )" for x in (
    "rel", "min", "des", "mina", "desa", "rela", "dr", "dra", "sr", "sra", "exmo", "c", "j", "dj", "dje", "p", "n", "art", "julg", "publ", "jr", "t",
    "p/ ac", "acord")) + r"(?<! [a-z]\. )")


def _vizinhanca(t: _Texto, ini: int, fim: int, piso: int, teto: int) -> tuple[int, int]:
    """O parêntese ou a frase em que a citação está, sem entrar na citação vizinha."""
    a = max(piso, ini - 160)
    for m in _FIM_DE_FRASE.finditer(t.baixo, a, ini):
        a = m.end()
    if (abre := t.baixo.rfind("(", a, ini)) > max(a, t.baixo.rfind(")", a, ini)):
        a = abre + 1
    b = min(teto, fim + 450, len(t.baixo))
    if m := _FIM_DE_FRASE.search(t.baixo, fim, b):
        b = m.start()
    fundo = 0
    for m in re.finditer(r"[()]", t.baixo[fim:b]):
        fundo += 1 if m[0] == "(" else -1
        if fundo < 0:
            return a, fim + m.start()
    return a, b


def nome_do_orgao(baixo: str) -> str:
    """O órgão julgador num texto sem acento e em minúsculas, sempre escrito do mesmo jeito ("3ª Turma"); "" se não houver."""
    m = _ORGAO.search(baixo)
    if not m:
        return ""
    if m["nome"]:
        return m["nome"].title().replace("Sbdi", "SBDI").replace("Sdi", "SDI").replace("Sdc", "SDC").replace("Orgao", "Órgão").replace("Plenario", "Plenário")
    if m["curto"]:
        return f"{m['curto'][1]}ª {'Turma' if m['curto'][0] == 't' else 'Seção'}"
    numero = _DEZENAS.get(m["dezena"], 0) + (_ORDINAIS.get(m["ordem"]) or int(re.sub(r"\D", "", m["ordem"])))
    tipo = {"secao": "Seção", "camara": "Câmara"}.get(m["tipo"], "Turma")
    resto = re.sub(r"\bpublico\b", "Público", m["resto"]).replace("civel", "Cível").replace("criminal", "Criminal").replace("privado",
        "Privado").replace("direito", "Direito")
    return f"{numero}ª {tipo}{resto}"


def _pormenores(t: _Texto, ini: int, fim: int, piso: int, teto: int) -> dict:
    a, b = _vizinhanca(t, ini, fim, piso, teto)
    depois = t.baixo[fim:b]
    relatores = {}
    for m in _RELATOR.finditer(t.caixa, fim, b):
        nome = m["nome"]
        if corte := _NAO_E_NOME.search(nome):
            nome = nome[:corte.start()]
        if nome := nome.strip(" .,-"):
            p = m.start("nome")
            relatores.setdefault("relator_acordao" if m["acordao"] else "relator", _no_documento(t, p, p + len(nome)))
    julgado, publicado = _JULGADO.search(depois), _PUBLICADO.search(depois)
    achadas = {"julgado_em": julgado, "publicado_em": publicado}
    datas = {campo: _data(m[1]) if m else "" for campo, m in achadas.items()}
    impossiveis = [[campo, _no_documento(t, fim + m.start(1), fim + m.end(1))] for campo, m in achadas.items() if m and not datas[campo]]
    return {"relator": relatores.get("relator") or relatores.get("relator_acordao", ""),
            "orgao": nome_do_orgao(depois) or nome_do_orgao(t.baixo[a:ini]), **datas} \
        | ({"relator_acordao": relatores["relator_acordao"]} if len(relatores) == 2 else {}) | ({"datas_impossiveis": impossiveis} if impossiveis else {})


_SUFIXOS = (
    ("AgInt", r"ag\.? ?int\.?|agravo interno"), ("AgRg", r"ag\.? ?rg\.?|agravo regimental"), ("EDcl", r"e\.? ?dcl\.?|embargos de declaracao|embs?\. ?decl\."),
    ("EDv", r"edv|embargos de divergencia"), ("AgR", r"ag\.? ?r|agreg"), ("ED", r"eds?"), ("QO", r"qo|questao de ordem"), ("RCD", r"rcd"), ("PET",
        r"pet"), ("MC", r"mc"),
    ("RE", r"re"), ("IDC", r"idc"),
)
# classe, forma por extenso ou variante, tribunais possíveis, exige maiúsculas
_CLASSES = (
    ("EAREsp", r"earesps?|embargos de divergencia em agravo em recurso especial", "STJ", False), ("EREsp",
    r"eresps?|embargos de divergencia em recurso especial", "STJ", False),
    ("EAg", r"eags?|embargos de divergencia em agravo", "STJ", True), ("AREsp", r"aresps?|agravos? em recurso especial", "STJ", False), ("REsp",
        r"resps?|recursos? especia(?:l|is)", "STJ", False),
    ("ARE", r"ares?|agravo em recurso extraordinario|recurso extraordinario com agravo", "STF", True), ("RE", r"res?|recursos? extraordinarios?",
        "STF", True),
    ("ADI", r"adis?|adins?|acao direta de inconstitucionalidade", "STF", True), ("ADC", r"adcs?|adecon|acao declaratoria de constitucionalidade",
        "STF", True),
    ("ADPF", r"adpfs?|arguicao de descumprimento de preceito fundamental", "STF", True), ("ADO", r"ados?", "STF", True),
    ("SLS", r"sls", "STJ", True), ("STA", r"sta", "STF", True), ("STP", r"stp", "STF", True), ("SS", r"ss", "", True), ("SL", r"sl", "", True),
    ("RHC", r"rhcs?|recurso ordinario em habeas corpus", "", True), ("HC", r"hcs?|habeas corpus", "", True), ("RMS",
        r"rms|recurso ordinario em mandado de seguranca", "", True),
    ("MS", r"ms|mandado de seguranca", "", True), ("Rcl", r"rcls?|reclamacao", "", True), ("CC", r"ccs?|conflito de competencia", "", True), ("AR",
        r"ar|acao rescisoria", "", True),
    ("AI", r"ais?|agravo de instrumento", "", True), ("Ag", r"ag", "", True), ("MI", r"mi|mandado de injuncao", "", True), ("ACO", r"aco", "STF",
        True), ("Inq", r"inq", "", True),
    ("AP", r"ap|acao penal", "", True), ("Pet", r"pet", "", True), ("Ext", r"ext", "STF", True), ("SEC", r"sec", "STJ", True), ("HDE", r"hde", "STJ",
        True), ("PUIL", r"puil", "STJ", True),
    ("Ap", r"apelacao(?: (?:civel|criminal))?", "", False),
)
_SUFIXO = r"(?:" + "|".join(p for _, p in _SUFIXOS) + r")"
_PRECEDENTE = re.compile(
    rf"(?<![a-z0-9/])(?P<sufixos>(?:{_SUFIXO} (?:n[oa]s?|em) ){{0,5}})(?P<classe>" + "|".join(p for _, p, _,
    _ in _CLASSES) + rf")(?P<colado>-(?:agr|ed|qo|mc|edv)(?:-(?:agr|ed|qo|mc|edv))?)?[.:]?"
    rf"(?: repetitivos?| representativos? da controversia)?{_NO}"
    rf"(?P<numero>{_NUM})(?P<digito>-[0-9](?![0-9]))?(?![0-9a-z%]|[.,/][0-9])(?P<depois> (?:agr|ed|qo|mc|edv|agrg|agint|edcl)(?:-(?:agr|ed|qo|mc|"
        r"edv))?(?![a-z0-9]))?"
    rf"(?: ?[/-] ?(?P<uf>{_UF})(?![a-z0-9])| ?\((?P<uf2>{_UF})\)| (?P<uf3>{_UF})(?= [0-9]{{4}}/[0-9]))?")
_MAIS_UM = re.compile(rf"(?:,| e|, e|;) (?P<numero>[0-9]{{1,3}}(?:\.[0-9]{{3}})+)(?![0-9a-z%]|[.,/-][0-9])(?: ?[/-] ?(?P<uf>{_UF})(?![a-z0-9]))?")
_NAO_E_CLASSE = re.compile(r"(?:conta(?: corrente)?|deposit[oa]\w*(?: n[ao]s?)?|banco|agencia|\bag\.?(?: ?n?\.?o?\.?)? ?[0-9-]{1,8}[,;/ ]*(?:e )?|"
    r"matricula|bloco|apto\.?|cep|rua [^,\n]{0,30},[^,\n]{0,10},) ?$")
_ORGAO_STJ = re.compile(r"\b(?:corte especial|(?:primeira|segunda|terceira|[123]a) secao|(?:terceira|quarta|quinta|sexta|[3-6]a) turma)\b")
_TRIBUNAL_E_ORGAO = re.compile(rf"(?<![a-z0-9])({_TRIBUNAL})[ ,:;(-]*(?:{re.sub(r'[(][?]P<[a-z]+>', '(?:', _ORGAO.pattern)})?"
                               r"[ ,:;(-]*(?:(?:n[oa]s?|os?|as?|julgamento d[oa]) )?$")
_TRIBUNAL_PERTO = re.compile(rf"(?=[cepts])(?<![a-z0-9]){_TRIBUNAL}")


def _precedentes(t: _Texto) -> list[_Achado]:
    achados = []
    for m in _PRECEDENTE.finditer(t.baixo):
        classe, tribunal = next((c, tr) for c, p, tr, _ in _CLASSES if re.fullmatch(p, m["classe"]))
        maiuscula = next(x for c, _, _, x in _CLASSES if c == classe)
        escrito = t.caixa[m.start("classe"):m.end("classe")]
        if maiuscula and len(m["classe"]) < 6 and not escrito.rstrip("s").isupper() and escrito != classe:
            continue
        if m["numero"][0] == "0" or _NAO_E_CLASSE.search(t.baixo[max(0, m.start() - 60):m.start()]):
            continue
        if classe == "AR" and t.baixo[m.end("classe")] == ".":
            continue                                       # "ar. 833 do CPC"
        if classe == "CC" and m["numero"] in ("1916", "2002") and not (m["uf"] or m["uf2"] or m["uf3"]):
            continue                                       # o Código Civil: "CC 2002, art. 422"
        if classe in ("MS", "AP") and (t.baixo[max(0, m.start() - 2):m.start()] in ("- ", "a-", "o-") or re.match(r"-[0-9]{3}",
            t.baixo[m.end("numero"):m.end("numero") + 4])):
            continue                                       # "Campo Grande - MS 79002-000"
        numero = _inteiro(m["numero"])
        if classe == "Ap" or numero < 10 and tribunal != "STF":
            continue
        if classe in ("Ag", "AP") and not _parece_autos(t, m, classe, numero):
            continue
        extras = "".join(m[g] or "" for g in ("depois", "colado"))
        anteriores = [next(s for s, p in _SUFIXOS if re.fullmatch(p, x)) for x in re.findall(rf"({_SUFIXO}) (?:n[oa]s?|em) ", m["sufixos"] or "")]
        ligacoes = re.findall(r" (n[oa]s?|em) ", m["sufixos"] or "")
        for extra in re.findall(r"agrg|agint|edcl|agr|edv|ed|qo|mc", extras):
            anteriores.insert(0, next(s for s, p in _SUFIXOS if re.fullmatch(p, extra)))
            ligacoes.insert(0, "na" if classe in ("ADI", "ADC", "ADPF", "ADO", "AR", "STA", "SLS", "SS", "Rcl", "AP") else "no")
        completa = "".join(f"{s} {no} " for s, no in zip(anteriores, ligacoes)) + classe
        uf = (m["uf"] or m["uf2"] or m["uf3"] or "").upper()
        dados = {"tribunal": tribunal, "classe": classe, "sufixos": anteriores, "numero": numero, "uf": uf}
        t.contar()
        achados.append(_Achado(m.start(), m.end(), "precedente", dados, completa))
        fim = m.end()
        while mais := _MAIS_UM.match(t.baixo, fim):
            outro = dados | {"numero": _inteiro(mais["numero"]), "uf": (mais["uf"] or "").upper(), "sufixos": list(anteriores)}
            t.contar()
            achados.append(_Achado(mais.start("numero"), mais.end(), "precedente", outro, completa))
            fim = mais.end()
    return achados


def _parece_autos(t: _Texto, m: re.Match, classe: str, numero: int) -> bool:
    """"Ag" e "AP" também são agência, apartamento e matrícula: só valem com UF, tribunal ao lado ou número com cara de autos."""
    if m["uf"] or m["uf2"] or m["uf3"] or m["sufixos"] or len(m["classe"]) > 2:
        return True
    perto = t.baixo[max(0, m.start() - 25):m.end() + 25]
    if _TRIBUNAL_PERTO.search(perto):
        return True
    return numero > 9999 and "." in m["numero"] if classe == "Ag" else bool(re.search(r"(?:\bna|\bda|\(|\bnessa) $",
        t.baixo[:m.start()][-6:])) and 100 <= numero <= 3000


def _completar_precedentes(t: _Texto, achados: list[_Achado], ocupados: list[tuple[int, int]]) -> None:
    """Tribunal, relator, órgão e datas: o que está no mesmo parêntese ou na mesma frase, sem passar da citação vizinha."""
    inicios = [a for a, _ in ocupados]
    for x in achados:
        i = bisect_right(inicios, x.ini)
        piso = max((b for a, b in ocupados[max(0, i - 3):i] if a < x.ini), default=0)
        teto = next((a for a in inicios[i:i + 50] if a >= x.fim), len(t.baixo))
        x.dados.update(_pormenores(t, x.ini, x.fim, piso, teto))
        if x.tipo == "processo":
            continue
        d = x.dados
        if not d["tribunal"]:
            d["tribunal"] = _tribunal_do_precedente(t, x, piso, teto)
        completa, uf = x.chave, f"/{d['uf']}" if d["uf"] else ""
        x.chave = f"precedente:{d['tribunal'] or '?'}:{completa}:{d['numero']}"
        x.rotulo = f"{completa} {_milhar(d['numero'])}{uf}"


def _tribunal_do_precedente(t: _Texto, x: _Achado, piso: int, teto: int) -> str:
    a, b = _vizinhanca(t, x.ini, x.fim, piso, teto)
    antes = _TRIBUNAL_E_ORGAO.search(t.baixo[a:x.ini])
    if antes:
        return _sigla_tribunal(antes[1])
    if depois := _TRIBUNAL_PERTO.search(t.baixo, x.fim, b):
        return _sigla_tribunal(depois[0])
    if re.match(r" ?\(", t.baixo[x.fim:x.fim + 2]) and (m := re.match(rf" ?\({_HONRA}({_TRIBUNAL})", t.baixo[x.fim:x.fim + 60])):
        return _sigla_tribunal(m[1])
    d = x.dados
    if d["orgao"] and _ORGAO_STJ.search(t.baixo, a, b):
        return "STJ"
    # O STF está longe destes números em habeas corpus; no conflito de competência, também.
    return "STJ" if d["classe"] == "HC" and d["numero"] > 300_000 or d["classe"] == "CC" and d["numero"] > 9_000 or {"AgInt", "AgRg",
        "EDcl"} & set(d["sufixos"]) else ""


_LIGA = r"(?: ?[,;/] ?(?:e |ou )?| (?:e|ou) (?:d?a |o )?(?:de )?(?:n\.?o?\.? ?(?=[0-9]))?)"
_COM_TRIBUNAL = rf"(?: ?(?P<sinal>[/(-]) ?| d[oa] {_HONRA}| ){_TRIBUNAL}\)?"
_ROMANOS = r"(?:[ivx]{1,5}(?![a-z])(?:(?: ?, ?| e )(?=[ivx]{1,5}(?![a-z])))?){1,8}"
_ITENS = (rf"(?:(?: ?[,(-]? ?(?:itens|item|incisos?|inc\.) {_ROMANOS}\)?| ?, ?{_ROMANOS})"
    r"""(?: ?, ?(?:["'“”][a-h]["'“”]|(?:alinea|al\.) ["'“”]?[a-h](?![a-z0-9])["'“”]?))?)""")
_QUANTIDADE = r" (?:dias?|vez(?:es)?|mes(?:es)?|anos?|horas?|minutos?|salarios?|reais|paginas?|folhas?|de (?:" + "|".join(_MESES) + r"))\b"
_ITEM_DA_LISTA = re.compile(rf"(?:n\.?o?\.? ?(?=[0-9]))?(?P<numero>{_NUM})(?![0-9a-z%]|[.,][0-9]|/[0-9]|- ?[0-9]{{2}}\.[0-9]|{_QUANTIDADE})"
    rf"(?P<itens>{_ITENS})?(?P<tribunal>{_COM_TRIBUNAL})?(?P<itens2>{_ITENS})?")
_NO_FIM = re.compile(
    rf"[ ,]*(?:(?:todas|todos|ambas|ambos|editadas?|dos enunciados) )?(?:(?P<de>(?:as |os )?(?:sumulas )?(?:d[aeo]s?|(?P<em>n[oa])) )|(?P<abre>\()|- ?|"
    rf"/ ?)?{_HONRA}(?P<tribunal>{_TRIBUNAL})(?P<vinculante> vinculantes?)?")
_SEGUE = re.compile(r" (?!(?:e|ou|c/c) )[a-z]")
_AO_LADO = re.compile(rf" ?(?:\(|, ?|- ?){_HONRA}({_TRIBUNAL})")
_DO_PAIS = ("STF", "STJ")                    # os tribunais cujos temas o país inteiro cita; nas súmulas, também o TST
_DO_PAIS_NAS_SUMULAS = (*_DO_PAIS, "TST")
_SUMULA = re.compile(
    r"(?<![a-z0-9])(?:(?P<prefixo>(?:itens|item|incisos?) (?:[ivx]{1,5}(?: ?, ?| e )?){1,8} d[ao]s? )?"
    rf"(?:(?:enunciados?|verbetes?)(?: sumular(?:es)?)?(?P<n1>{_NO}{_NUM}(?:{_LIGA}{_NUM}){{0,10}}) d[ae]s? sumulas?(?: d[ae] jurisprudencia(?: dominante| predominante)?)?|"
    rf"(?:enunciados? (?:d[ae]s? )?)?(?:sumulas?|sums?\.)(?: enunciados?)?(?P<v1> vinculantes?| vinc\.)?|enunciados? sumular(?:es)?|"
        r"verbetes? sumular(?:es)?(?P<v2> vinculantes?)?)|(?P<sv>svs?(?= ?(?:n|[0-9]))))")
_CABECA = re.compile(rf"(?: ?[,/]? ?(?:d[oa] )?{_HONRA}(?P<tribunal>{_TRIBUNAL}))?,?{_NO}(?=[0-9])")
_AMBAS = re.compile(r"\b(?:todas|todos|ambas|ambos) ")
_E_A = re.compile(r",? ?(?:(?:e|ou|c/c|combinad[ao] com) )?(?:(?:as?|[dn]as?|pelas?) )?")
_TRIBUNAL_ANTES = re.compile(rf"(?<![a-z0-9])(?P<de>(?:d|n|a|pel)?[oa]s? {_HONRA})?(?P<tribunal>{_TRIBUNAL}) ?[,:(-] ?$")


def _no_fim(t: _Texto, pos: int, do_pais: tuple[str, ...] = _DO_PAIS) -> tuple[str, int]:
    """O tribunal dito depois dos números e onde ele acaba. "Súmula 331 no TRT4", "Súmula 297 (TJSP, Apelação…)" e "Súmula 297, TJSP negou" não dizem
    que a súmula é dele, a não ser que seja um dos que o país inteiro cita (`do_pais`)."""
    m = _NO_FIM.match(t.baixo, pos)
    if not m:
        return "", pos
    sigla, fechado = "SV" if m["vinculante"] else _sigla_tribunal(m["tribunal"]), bool(m["abre"]) and t.baixo.startswith(")", m.end())
    solto = m["em"] or (not fechado if m["abre"] else not m["de"] and _SEGUE.match(t.baixo, m.end()))
    if solto and sigla not in (*(_DO_PAIS if m["em"] else do_pais), "SV"):
        return "", pos
    return sigla, m.end() + fechado


def _ao_lado(t: _Texto, pos: int) -> str:
    """O tribunal que vem logo depois sem ser o dono, como o do julgado em "Súmula 297 (TJSP, Apelação…)"."""
    m = _AO_LADO.match(t.baixo, pos)
    return _sigla_tribunal(m[1]) if m else ""


def _antes(t: _Texto, ini: int, do_pais: tuple[str, ...]) -> tuple[str, str]:
    """(o dono, o que só está perto) da citação que vem logo depois de um tribunal. "TJSP, Súmula 38" é dele. Em "acórdão do TJSP (Súmula 7)", ele só
    aplicou a de outro, a não ser que seja um dos que o país inteiro cita (`do_pais`)."""
    m = _TRIBUNAL_ANTES.search(t.baixo[max(0, ini - 70):ini])
    sigla = _sigla_tribunal(m["tribunal"]) if m else ""
    return ("", sigla) if m and m["de"] and sigla not in do_pais else (sigla, "")


# "O STJ editou a Súmula 385", "o STJ, ao editar a Súmula 385" e "Súmula 385, editada pelo STJ": é dele. "O TJSP aplicou a Súmula 385" não diz isso.
_FAZ_SUMULA = "(?:edit|aprov|public|cancel|revog|revis)"
_ELE_EDITOU = re.compile(rf"(?<![a-z0-9])(?P<tribunal>{_TRIBUNAL})\)?(?:(?: (?:ja|tambem|depois))? {_FAZ_SUMULA}ou|,? ao {_FAZ_SUMULA}ar) [ao]s? $")
_EDITADA_POR = re.compile(rf",? (?:(?:que )?fo(?:i|ram) )?{_FAZ_SUMULA}ad[ao]s? pel[oa] (?:pleno d[oa] )?{_HONRA}(?P<tribunal>{_TRIBUNAL})(?![a-z0-9])")


def _quem_editou(t: _Texto, ini: int, fim: int) -> str:
    """O tribunal que a frase diz ter feito, mudado ou cancelado a súmula que está de `ini` a `fim`."""
    m = _ELE_EDITOU.search(t.baixo[max(0, ini - 90):ini]) or _EDITADA_POR.match(t.baixo, fim)
    return _sigla_tribunal(m["tribunal"]) if m else ""


def _lista(t: _Texto, pos: int, tribunal: str, do_pais: tuple[str, ...] = _DO_PAIS) -> tuple[list[tuple[int, int, int, str, str]], int]:
    """Os números a partir de `pos`: (início, fim, número, tribunal, itens). O tribunal dito depois vale para os que vieram antes sem ele. Para
    `do_pais`, veja `_no_fim`."""
    itens: list[list] = []
    fim = pos
    while len(itens) < 200 and (m := _ITEM_DA_LISTA.match(t.baixo, pos)):
        dono, fim = _sigla_tribunal(re.search(_TRIBUNAL, m["tribunal"])[0]) if m["tribunal"] else "", m.end()
        solto = m["sinal"] == "(" and m["tribunal"][-1] != ")" or m["sinal"] == "-" and _SEGUE.match(t.baixo, m.end("tribunal"))
        if solto and dono not in do_pais:
            dono, fim = "", m.start("tribunal")
        itens.append([m.start(), fim, _inteiro(m["numero"]), dono, (m["itens"] or "") + (m["itens2"] or "")])
        liga = re.compile(_LIGA).match(t.baixo, fim)
        if not liga:
            break
        pos = liga.end()
    herdado = ""
    if itens and not itens[-1][3]:
        herdado, fim = _no_fim(t, fim, do_pais)
        itens[-1][1] = fim
    herdado = herdado or tribunal
    for item in reversed(itens):
        item[3] = herdado = item[3] or herdado
    return [tuple(i) for i in itens], fim


def _romanos(texto: str) -> list[str]:
    return [r.upper() for r in re.findall(r"(?<![a-z])[ivx]{1,5}(?![a-z])", texto)]


def _sumulas(t: _Texto) -> list[_Achado]:
    achados = []
    for m in _SUMULA.finditer(t.baixo):
        if m["sv"] and not t.caixa[m.start("sv"):m.start("sv") + 2] == "SV":
            continue
        dono, perto = _antes(t, m.start(), _DO_PAIS_NAS_SUMULAS)
        if m["n1"]:
            lista, fim = _lista(t, m.start("n1") + re.match(_NO, m["n1"]).end(), "", _DO_PAIS_NAS_SUMULAS)
            tribunal, acaba = _no_fim(t, m.end(), _DO_PAIS_NAS_SUMULAS)
            if tribunal and lista:
                lista = [(a, acaba if b == lista[-1][1] else b, n, tribunal, i) for a, b, n, _, i in lista]
        else:
            cabeca = _CABECA.match(t.baixo, m.end())
            if not cabeca:
                continue
            lista, fim = _lista(t, cabeca.end(), _sigla_tribunal(cabeca["tribunal"]) if cabeca["tribunal"] else "", _DO_PAIS_NAS_SUMULAS)
        vinculante = bool(m["v1"] or m["v2"] or m["sv"]) or t.baixo[fim:fim + 12].startswith(" vinculante")
        dono, perto = dono or _quem_editou(t, m.start(), fim), perto or _ao_lado(t, fim)
        t.contar(len(lista))
        for i, (ini, fim, numero, tribunal, itens) in enumerate(lista):
            seu = re.compile(_TRIBUNAL).search(t.baixo, ini, fim) if vinculante and i else None          # "Súmula Vinculante 24 e 436/STJ"
            serie = "SV" if vinculante and not (seu and _sigla_tribunal(seu[0]) != "STF") or tribunal == "SV" else tribunal or dono
            achados.append(_sumula(m.start() if i == 0 else ini, fim, serie, numero, _romanos(itens + (m["prefixo"] or "")),
                _origem(vinculante or tribunal, serie, perto)))
        if lista and lista[-1][3] and _AMBAS.search(t.baixo, *lista[-1][:2]):                      # "Súmula 297 c/c Súmula 479, ambas do STJ"
            i = len(achados) - len(lista)
            while i and not (x := achados[i - 1]).dados["tribunal"] and _E_A.fullmatch(t.baixo, x.fim, achados[i].ini):
                i -= 1
                achados[i] = _sumula(x.ini, x.fim, lista[-1][3], x.dados["numero"], x.dados["itens"], {"dito": True})
    return achados


def _sumula(ini: int, fim: int, serie: str, numero: int, itens: list[str], origem: dict) -> _Achado:
    dados = {"tribunal": "STF" if serie == "SV" else serie, "numero": numero, "vinculante": serie == "SV", "itens": itens} | origem
    nome = f"Súmula Vinculante {numero}" if serie == "SV" else f"Súmula {_milhar(numero)}" + (f" {do_tribunal(serie)}" if serie else "")
    return _Achado(ini, fim, "sumula", dados, f"sumula:{serie or '?'}:{numero}", nome)


def _origem(dito: object, tribunal: str, perto: str) -> dict:
    return {"dito": True} if dito else {"perto": perto} if perto and not tribunal else {}


def do_tribunal(sigla: str) -> str:
    """"do STJ", "da TNU": serve também às entidades dos enunciados."""
    return f"da {sigla}" if sigla in ("TNU", "ENFAM", "ANAMATRA") else f"do {sigla}"


_TEMA = re.compile(
    r"(?<![a-z0-9])(?P<palavra>temas?)(?P<rep>[ /]repetitivos?| (?:de|em) recursos? (?:especia(?:l|is) )?repetitivos?)?"
    r"(?P<revista> (?:de|em) recursos? de revista repetitivos?)?(?: vinculantes?)?(?P<rg> (?:da|de|com|em) repercussao geral| rg)?"
    rf"(?:(?P<de> d[oa] | ?/ ?| ){_HONRA}(?P<tribunal>{_TRIBUNAL}))?(?: de(?= n))?(?P<no>{_NO})(?=[0-9])")
_NOME_DO_INCIDENTE = r"irdrs?|iacs?|incidentes? de (?:resolucao de demandas repetitivas|assuncao de competencia)"
_DEPOIS_DO_TEMA = re.compile(r"[ ,]*(?:(?P<rg>[(/-]? ?(?:d[ae] )?rg\b|\(?(?:d[ae]|em|com|sob) (?:regime d[ae] )?repercussao geral|\(repercussao geral)|"
    r"(?P<rep>\(?(?:d[aeo]s? )?(?:tabela d[eo]s? )?(?:incidentes? d[eo]s? )?(?:recursos? )?(?:de revista )?repetitivos?)|"
    rf"[(/-]? ?(?:(?:d[aeo]s?|em|n[oa]s?) )?(?P<inc>{_NOME_DO_INCIDENTE})(?: \((?:irdr|iac)\))?\)?"
    rf"(?:(?: ?[/-] ?| d[oa] {_HONRA}| ?, ?| )(?P<tribunal>{_TRIBUNAL}))?)")
_INCIDENTE = re.compile(
    rf"(?<![a-z0-9])(?:(?P<inc>{_NOME_DO_INCIDENTE})|(?P<irr>irrs?|incidentes? de recursos? (?:de revista )?repetitivos?))(?: \((?:irdr|iac|irr)s?\))?"
    rf"(?:(?: d[oa] | ?/ ?| ){_HONRA}(?P<tribunal>{_TRIBUNAL}))?(?:,? ?[(-]? ?temas?)?(?: d[oa] {_HONRA}(?P<tribunal2>{_TRIBUNAL}))?(?:-|{_NO})(?=[0-9])")
# "IAC no REsp 1.604.412/SC (Tema 1)": o tema é do incidente
_INCIDENTE_ANTES = re.compile(r"(?<![a-z0-9])(irdr|iac) n[oa]s? [a-z]{2,6} (?:n[.o]{0,2} ?)?[0-9][0-9.]*(?: ?[/-] ?[a-z]{2})? ?[,(-] ?$")
_DE_REVISTA = re.compile(r"\bde revista repetitivos?[ .:,(-]*$")
_CONTEXTO_TEMA = re.compile(r"\b(?:tese|julgamento|repetitiv|repercussao|firmad|fixad|precedente|afetad|vinculante|recurso|acordao|sobrestad|suspens)")
_PISTA = re.compile(rf"(?=[aceiprst])(?<![a-z0-9])(?:(?P<stf>re|are|repercussao geral|recurso extraordinario)|(?P<stj>resps?|aresps?|"
    rf"recursos? especia(?:l|is))|(?P<tst>irrs?|(?:rr|recursos? de revista) repetitivos?)|(?P<tribunal>{_TRIBUNAL}))(?![a-z])")


# "O TST, no Tema 21", "o TRF4 fixou a tese no Tema 5": o tema é do tribunal. "O TST, com base no Tema 1.046" não diz isso.
_ELE_JULGOU = re.compile(
    r"\)?(?: (?:ja )?(?:firmou|fixou|definiu|decidiu|julgou|aprovou|editou|pacificou)(?: [ao]s?)?(?: (?:teses?|entendimento|orientacao|questao))?"
    r"(?:,? [dn][ao]s?(?: julgamento d[eo]s?)?)?|,? (?:ao julgar [ao]s?|n[ao]s?(?: (?:julgamento|exame|apreciacao) d[eo]s?)?)) ")
# "No Tema 5, o TJPR fixou a tese", "O Tema 21, julgado pelo TST"
_NO_TEMA = re.compile(r"(?:^|[.;:,(\n] ?)(?:(?:ja|e|mas|recentemente),? )?(?:n[ao]s? (?:julgamento d[eo]s? )?|ao julgar [ao]s? )$")
_O_TRIBUNAL = re.compile(rf",? ?[ao]s? (?:pleno d[oa] )?{_HONRA}")
_POR_ELE = re.compile(rf",? (?:(?:que )?fo(?:i|ram) )?(?:julgad|fixad|firmad|definid|afetad|aprovad)[oa]s? pel[oa]s? (?:pleno d[oa] )?{_HONRA}")
_AO_STF = re.compile(r"(?<![a-z0-9])(?:a?re|(?P<ai>ai)|recurso extraordinario(?: com agravo)?)(?: ?- ?| )?(?:n[.o]{0,2} ?)?"
    r"(?P<numero>[0-9]{1,3}(?:\.[0-9]{3}){1,2}|[0-9]{5,7})(?![0-9])")
_UM_RECURSO = r"(?:n[.o]{0,2} ?)?[0-9][0-9.]*(?: ?[/-] ?[a-z]{2})?"
_NUMEROS_DO_RECURSO = re.compile(rf"(?: repetitivos?)? ?{_UM_RECURSO}(?:(?: ?, ?| e ){_UM_RECURSO}){{0,5}}[ ,-]*(?P<abre>\()?")


def _tribunal_por_perto(t: _Texto, ini: int, fim: int, numero: int, incidente: str) -> tuple[str, str]:
    """(o tribunal que a frase indica, o que ela só menciona): a pista mais próxima, primeiro a que vem depois, sem sair da frase. O STF e o STJ basta
    estarem ali. Os outros, só quando a frase diz que o tema é deles: em "o TJSP, aplicando o Tema 1.046", o tema é de Brasília. O incidente é local."""
    def dona(m: re.Match) -> bool:
        if incidente or not m["tribunal"] or _sigla_tribunal(m["tribunal"]) in _DO_PAIS:
            return True
        if m.end() <= ini:
            return bool(_ELE_JULGOU.fullmatch(t.baixo, m.end(), ini))
        no_tema = _O_TRIBUNAL.fullmatch(t.baixo, fim, m.start()) and _NO_TEMA.search(t.baixo, max(0, ini - 45), ini)
        return bool(no_tema or _POR_ELE.fullmatch(t.baixo, fim, m.start()))

    limite = _FIM_DE_FRASE.search(t.baixo, fim, fim + 60)
    comeco = max([max(0, ini - 90)] + [m.end() for m in _FIM_DE_FRASE.finditer(t.baixo, max(0, ini - 90), ini)])
    acaba = limite.start() if limite else fim + 60
    if not incidente and any(tema_do_processo("AI" if m["ai"] else "RE", _inteiro(m["numero"])) == numero for m in _AO_STF.finditer(t.baixo, comeco, acaba)):
        return "STF", ""                                                # o recurso em que o STF julga este tema está na frase
    de_antes = list(_PISTA.finditer(t.baixo, comeco, ini))[::-1]
    de_depois = list(_PISTA.finditer(t.baixo, fim, acaba))
    antes, depois = next(filter(dona, de_antes), None), next(filter(dona, de_depois), None)
    colada = antes and ini - antes.end() <= 2                       # "em repercussão geral (Tema 1.011), o recurso especial…"
    if antes and not colada:                                        # "REsp 1.495.146 (Tema 905) e RE 870.947", "O TST, no Tema 21, e o STF, no Tema 1.046"
        recurso, separa = _NUMEROS_DO_RECURSO.fullmatch(t.baixo, antes.end(), ini), depois and re.compile(r" e |;").search(t.baixo, fim, depois.start())
        colada = recurso and (recurso["abre"] or separa) or separa and _ELE_JULGOU.fullmatch(t.baixo, antes.end(), ini)
    pista = depois if depois and not colada and (not antes or depois.start() - fim <= ini - antes.end() + 10) else antes
    if pista:
        return "STF" if pista["stf"] else "STJ" if pista["stj"] else "TST" if pista["tst"] else _sigla_tribunal(pista["tribunal"]), ""
    perto = _sigla_tribunal((de_antes or de_depois)[0]["tribunal"]) if de_antes or de_depois else ""
    if not incidente and re.search(r"(?<!demandas )repetitiv", t.baixo[max(0, ini - 90):fim + 40]):
        return _dos_repetitivos(perto), ""
    return "", perto


def _dos_repetitivos(perto: str) -> str:
    """O STJ e o TST têm temas repetitivos: o da Justiça do Trabalho é do TST."""
    return "TST" if perto.startswith(("TST", "TRT")) else "STJ"


def _temas(t: _Texto) -> list[_Achado]:
    achados = []
    for m in _TEMA.finditer(t.baixo):
        if m["tribunal"] and " d" not in m["de"] and not m["no"].strip() and re.compile(r"(?:19|20)[0-9]{2}(?!\.?[0-9])").match(t.baixo, m.end()):
            continue                                       # "tema STJ 2022" é assunto e ano
        dono, vizinho = _antes(t, m.start(), _DO_PAIS)
        serie = "STF" if m["rg"] else _sigla_tribunal(m["tribunal"]) if m["tribunal"] else "TST" if m["revista"] else ""
        lista, fim = _lista(t, m.end(), serie)
        depois, no_recurso = _DEPOIS_DO_TEMA.match(t.baixo, fim), _INCIDENTE_ANTES.search(t.baixo, max(0, m.start() - 60), m.start())
        incidente = ""
        if depois and depois["inc"]:
            incidente = _qual_incidente(depois["inc"])
            serie = _sigla_tribunal(depois["tribunal"]) if depois["tribunal"] else ""
        elif depois and depois["rg"]:
            serie = "STF"
        elif depois:
            dito, _ = _no_fim(t, depois.end())                 # "dos recursos repetitivos do TST": só ele e o STJ os têm
            serie = serie or (dito if dito in ("STJ", "TST") else "TST" if "de revista" in depois["rep"] else "")
        elif no_recurso and not serie:
            incidente = no_recurso[1].upper()
        repetitivo, vizinho = bool(m["rep"] or depois and depois["rep"]), vizinho or _ao_lado(t, fim)
        if not dono and _DE_REVISTA.search(t.baixo, max(0, m.start() - 40), m.start()):
            dono = "TST"
        for i, (ini, fim, numero, tribunal, _) in enumerate(lista):
            dito, perto = tribunal or serie, ""
            tribunal = dito or dono
            if not tribunal:
                tribunal, perto = _tribunal_por_perto(t, m.start(), fim, numero, incidente)
            if repetitivo and not dito:                    # é do STJ, a não ser que a frase aponte o TST; aí a dedução não conta como dita
                tribunal, perto = _dos_repetitivos(tribunal or vizinho), ""
                dito = tribunal if tribunal == "STJ" else ""
            perto = perto or vizinho
            if not tribunal and not incidente and not perto and not _e_tema_juridico(t, m, numero):
                continue
            t.contar()
            achados.append(_tema(m.start() if i == 0 else ini, fim, tribunal, numero, incidente, _origem(dito, tribunal, perto)))
    return achados + _incidentes(t)


def _qual_incidente(nome: str) -> str:
    return "IAC" if nome.startswith("iac") or "assuncao" in nome else "IRDR"


def _incidentes(t: _Texto) -> list[_Achado]:
    achados = []
    for m in _INCIDENTE.finditer(t.baixo):
        if m["irr"] and m["irr"].startswith("irr") and not t.caixa.startswith("IRR", m.start()):
            continue
        sigla, incidente = m["tribunal"] or m["tribunal2"], _qual_incidente(m["inc"]) if m["inc"] else ""
        lista, fim = _lista(t, m.end(), _sigla_tribunal(sigla) if sigla else "TST" if m["irr"] else "", ())
        if lista and lista[0][2] > 9999:
            continue                                       # o número do processo, e não o do tema
        if lista and not lista[-1][3] and t.baixo.startswith(")", fim):              # "IRDR (Tema 28) do TJSP"
            sigla, fim = _no_fim(t, fim + 1)
            lista = [(a, b, n, sigla, i) for a, b, n, _, i in lista]
        t.contar(len(lista))
        for i, (ini, fim, numero, tribunal, _) in enumerate(lista):
            dito, perto = tribunal, ""
            if not dito:                                   # o incidente é local: vale o tribunal da frase que tenha incidentes desta espécie
                tribunal, vizinho = _antes(t, m.start(), ())
                tribunal = tribunal or vizinho or _tribunal_por_perto(t, m.start(), fim, numero, incidente)[0]
                tribunal, perto = (tribunal, "") if pangea.tem(tribunal, incidente) else ("", tribunal)
            achados.append(_tema(m.start() if i == 0 else ini, fim, tribunal, numero, incidente, _origem(dito, tribunal, perto)))
    return achados


def _e_tema_juridico(t: _Texto, m: re.Match, numero: int) -> bool:
    """Sem tribunal, "Tema 1" pode ser o assunto de uma aula. Junto do número de um processo, que `apagar` trocou por "#", não é."""
    if _CONTEXTO_TEMA.search(t.baixo, max(0, m.start() - 80), m.end() + 60) or re.search(r"#[ ,(-]*$", t.baixo[max(0, m.start() - 4):m.start()]):
        return True
    return numero >= 100 and not 1900 <= numero <= 2100


def _tema(ini: int, fim: int, tribunal: str, numero: int, incidente: str, origem: dict) -> _Achado:
    nome = f"Tema {_milhar(numero)}" + (f" do {incidente}" if incidente else "") + (f" {do_tribunal(tribunal)}" if tribunal else "")
    chave = ":".join(["tema", tribunal or "?", *([incidente] if incidente else []), str(numero)])
    return _Achado(ini, fim, "tema", {"tribunal": tribunal, "numero": numero, "incidente": incidente} | origem, chave, nome)


_SECAO = r"(?:(?P<t{0}>transitorias? )?(?:da |do |a )?(?P<s{0}>s[b]?di ?-? ?(?:1|2|ii|i)(?:[- ]?t)?(?![a-z0-9])|sdc|tribunal pleno|pleno|tp)(?P<u{0}>[ ,]*\(?transitoria\)?)?)"
_ORIENTACAO = re.compile(r"(?<![a-z0-9])(?:(?P<pn>precedentes? normativos?)|(?:ojs?|orientac(?:ao|oes) jurisprudencia(?:l|"
    r"is))(?P<t>[ -]transitorias?)?)(?:(?: |-)" + _SECAO.format(1) + r")?(?: ex ?se)?"
    rf"(?:(?: d[oa] | ?/ ?| ){_HONRA}(?P<tribunal>{_TRIBUNAL}))?(?:-|{_NO})(?=[0-9])")
_SECAO_DEPOIS = re.compile(r"[ ,/(-]*" + _SECAO.format(2))
_SECAO_DO_REGIONAL = re.compile(r"[ ,/(-]*(?:d[ao] )?(?:secao especializada em execucao|seex|ex ?se)[ ,/(-]*"
    rf"(?:(?:d[oa]|deste) )?{_HONRA}(?P<tribunal>{_TRIBUNAL})\)?")
_SECAO_DE_QUEM = re.compile(rf",? ?(?:d[oa]|deste) {_HONRA}(?P<tribunal>{_TRIBUNAL})")
_NOME_SECAO = {"SDI1": "da SBDI-1 do TST", "SDI1T": "Transitória da SBDI-1 do TST", "SDI2": "da SBDI-2 do TST", "SDC": "da SDC do TST",
    "TP": "do Tribunal Pleno do TST", "": ""}


def _secao(texto: str, transitoria: bool) -> str:
    limpo = re.sub(r"[ -]", "", texto)
    if limpo == "sdc":
        return "SDC"
    if limpo in ("tribunalpleno", "pleno", "tp"):
        return "TP"
    return "SDI2" if re.match(r"sb?di(?:2|ii)", limpo) else "SDI1T" if transitoria or limpo.endswith("t") else "SDI1"


def _orientacoes(t: _Texto) -> list[_Achado]:
    achados = []
    for m in _ORIENTACAO.finditer(t.baixo):
        secao = _secao(m["s1"], bool(m["t"] or m["t1"] or m["u1"])) if m["s1"] else ""
        lista, fim = _lista(t, m.end(), _sigla_tribunal(m["tribunal"]) if m["tribunal"] else "TST")
        regional = _SECAO_DO_REGIONAL.match(t.baixo, fim)
        if not secao and (depois := _SECAO_DEPOIS.match(t.baixo, fim)):
            secao, fim = _secao(depois["s2"], bool(m["t"] or depois["t2"] or depois["u2"])), depois.end()
            regional = _SECAO_DE_QUEM.match(t.baixo, fim)                       # "Precedente Normativo nº 5 da SDC do TRT da 2ª Região"
        if regional:
            fim, lista = regional.end(), [(a, b, n, _sigla_tribunal(regional["tribunal"]), i) for a, b, n, _, i in lista]
        secao = "PN" if m["pn"] else secao
        t.contar(len(lista))
        for i, (ini, b, numero, tribunal, _) in enumerate(lista):
            regional = tribunal != "TST"
            nome = f"{'Precedente Normativo' if m['pn'] else 'OJ'} {numero} " + (do_tribunal(tribunal if regional else "TST")
                if regional or m["pn"] else _NOME_SECAO[secao])
            serie = f"{tribunal}:PN" if regional and m["pn"] else tribunal if regional else secao or "?"
            achados.append(_Achado(m.start() if i == 0 else ini, fim if i == len(lista) - 1 else b, "orientacao",
                {"tribunal": tribunal, "secao": secao, "numero": numero}, f"orientacao:{serie}:{numero}", nome.strip()))
    return achados


_ENTIDADES = {
    "conselho da justica federal": "CJF", "cjf": "CJF", "jornada": "CJF", "fppc": "FPPC", "forum permanente de processualistas civis": "FPPC",
    "fonajef": "FONAJEF", "fonaje": "FONAJE",
    "enfam": "ENFAM", "fonamec": "FONAMEC", "fonajus": "FONAJUS", "fnpt": "FNPT", "anamatra": "ANAMATRA", "cej": "CJF", "ibdfam": "IBDFAM", "fdcl": "FDCL",
}
_ENUNCIADO = re.compile(r"(?<![a-z0-9])enunciados?(?P<adm> administrativos?)?(?: (?:d[oa] )?(?P<antes>cjf|fppc|fonajef|fonaje|enfam|fonamec|fonajus|"
    r"anamatra))?(?: civeis| civel| criminal)?" + _NO + "(?=[0-9])")
_ENTIDADE = re.compile(r"[ ,/(-]*(?:(?:aprovad[oa]s? |editad[oa]s? )?(?:d[oa]|n[oa]|pel[oa]) )?(?:(?:[ivx]{1,5}|[0-9]{1,2}a|primeira|segunda|terceira|"
    r"quarta) )?(?P<nome>"
                       + "|".join(sorted(_ENTIDADES, key=len, reverse=True)) + r")(?![a-z])(?P<resto> de (?:direito|prevencao)[a-z ]{0,40})?")


def _enunciados(t: _Texto) -> list[_Achado]:
    achados = []
    for m in _ENUNCIADO.finditer(t.baixo):
        lista, fim = _lista(t, m.end(), "", tuple(pangea.TRIBUNAIS.values()))            # "Enunciado 5 (TJSP, Câmaras de Direito Privado)" é dele
        entidade = _ENTIDADES.get(m["antes"] or "", "")
        if not entidade and (depois := _ENTIDADE.match(t.baixo, fim)):
            entidade, fim = _ENTIDADES[depois["nome"]], depois.end()
        t.contar(len(lista))
        for i, (ini, b, numero, tribunal, _) in enumerate(lista):
            inicio, final = m.start() if i == 0 else ini, fim if i == len(lista) - 1 else b
            if tribunal in ("STJ", "STF", "TST", "TNU") and not m["adm"] and not entidade:
                achados.append(_Achado(inicio, final, "sumula", {"tribunal": tribunal, "numero": numero, "vinculante": False, "itens": []},
                    f"sumula:{tribunal}:{numero}",
                                       f"Súmula {_milhar(numero)} {do_tribunal(tribunal)}"))
            elif quem := entidade or tribunal:
                rotulo = f"Enunciado {'administrativo ' if m['adm'] else ''}{_milhar(numero)} {do_tribunal(quem)}"
                achados.append(_Achado(inicio, final, "enunciado", {"entidade": quem, "numero": numero}, f"enunciado:{quem}:{'administrativo:'
                    if m['adm'] else ''}{numero}", rotulo))
    return achados


_ORGAOS = {
    "conselho nacional de justica": "CNJ", "conselho da justica federal": "CJF", "conselho superior da justica do trabalho": "CSJT",
    "conselho nacional do ministerio publico": "CNMP",
    "conselho federal da oab": "OAB", "conselho federal da ordem dos advogados do brasil": "OAB", "cfoab": "OAB",
        "conselho federal de medicina": "CFM", "banco central do brasil": "BCB",
    "banco central": "BCB", "bacen": "BCB", "conselho monetario nacional": "CMN", "receita federal do brasil": "RFB", "receita federal": "RFB",
        "ministerio do trabalho e emprego": "MTE",
    "ministerio do trabalho e previdencia": "MTP", "ministerio do trabalho": "MTE", "ministerio da saude": "MS", "ministerio da fazenda": "MF",
        "ministerio da cultura": "MinC", "minc": "MinC", "gm/ms": "MS", "gm/mte": "MTE", "gm/mtp": "MTP",
    **{s: s.upper() for s in ("cnj", "cjf", "csjt", "cnmp", "oab", "cfm", "cff", "cofen", "coffito", "bcb", "cmn", "cvm", "ans", "anvisa", "anatel",
        "aneel", "anac", "antt", "ana", "anp", "anpd", "rfb", "srf",
                              "pgfn", "inss", "mte", "mtp", "mtb", "susep", "cnsp", "conama", "ibama", "contran", "denatran", "carf", "cade", "coaf",
                              "tcu", "conanda", "cnas", "cfc", "cfp", "cofeci", "inpi", "dnit", "mec")},
}
_ORGAO_ATO = r"(?:" + "|".join(sorted(_ORGAOS, key=len, reverse=True)) + r")(?:/[a-z]{2,6})?(?![a-z0-9])"
_ESPECIES = {
    "resolucao normativa": ("resolucao normativa", "Resolução Normativa"), "rn": ("resolucao normativa", "Resolução Normativa"),
    "in": ("instrucao normativa", "Instrução Normativa"), "resolucao conjunta": ("resolucao conjunta", "Resolução Conjunta"),
        "resolucao": ("resolucao", "Resolução"),
    "resolucao rdc": ("resolucao", "Resolução RDC"), "resolucao da diretoria colegiada rdc": ("resolucao", "Resolução RDC"),
        "resolucao da diretoria colegiada - rdc": ("resolucao", "Resolução RDC"), "rdc": ("resolucao", "Resolução RDC"),
    "provimento conjunto": ("provimento conjunto", "Provimento Conjunto"), "provimento": ("provimento", "Provimento"),
        "portaria conjunta": ("portaria conjunta", "Portaria Conjunta"),
    "portaria interministerial": ("portaria interministerial", "Portaria Interministerial"), "portaria": ("portaria", "Portaria"),
        "instrucao normativa": ("instrucao normativa", "Instrução Normativa"),
    "recomendacao": ("recomendacao", "Recomendação"), "ato normativo": ("ato normativo", "Ato Normativo"),
        "medida provisoria estadual": ("medida provisoria estadual", "Medida Provisória Estadual"),
    "circular": ("circular", "Circular"), "deliberacao": ("deliberacao", "Deliberação"),
}
# "9.514/19 97": o PDF põe um espaço no meio do ano. Só vale antes de pontuação: em "13.979/20 30 dias depois", o 30 é de outra coisa.
_DATA_LEI = rf"(?: ?/ ?(?P<ano>[0-9]{{4}}|(?:19|20) [0-9]{{2}}(?=[.,;:)\n]|$)|[0-9]{{2}})(?![0-9])|,? de (?P<data>{_DATA})|,? de (?P<so>[12][0-9]{{3}})(?![0-9]))"
_ATO = re.compile(
    r"(?<![a-z0-9])(?P<especie>" + "|".join(_ESPECIES) + rf")(?:[ /-](?:d[oa] )?(?P<orgao>{_ORGAO_ATO}|"
    rf"{_TRIBUNAL})(?:/[a-z]{{2,6}}(?![a-z]))?)?(?: cg[jn]?| rdc)?{_NO}(?P<numero>{_NUM})(?![0-9%]|[.,][0-9])" + _DATA_LEI + "?"
    rf"(?:[ ,/(-]*(?:d[oa] )?{_HONRA}(?P<orgao2>{_ORGAO_ATO}|{_TRIBUNAL}))?")


def _atos(t: _Texto) -> list[_Lei]:
    achados = []
    for m in _ATO.finditer(t.baixo):
        if len(m["especie"]) < 4 and not t.caixa[m.start():m.start() + len(m["especie"])].isupper():
            continue
        orgao, dito = m["orgao"] or m["orgao2"] or "", _ano_dito(m)
        if not orgao and not dito:
            continue
        base = orgao.split("/")[0] if orgao.split("/")[0] in _ORGAOS else orgao
        sigla = _ORGAOS.get(base) or (_sigla_tribunal(orgao) if orgao else "ANVISA" if m["especie"].endswith("rdc") else "")
        especie, nome = _ESPECIES[m["especie"]]
        ato = _ato(m.start(), m.end(), especie, nome, sigla, _inteiro(m["numero"]), dito)
        t.contar()
        achados.append(_Lei(ato.ini, ato.fim, "", None, ato.dados["ano"], ato.rotulo, ato=ato, ano_dito=dito))
    return achados


def _ato(ini: int, fim: int, especie: str, nome: str, orgao: str, numero: int | None, dito: str = "", lugar: str = "") -> _Achado:
    ano = _ano_da_norma(dito)
    dados = {"especie": especie, "orgao": orgao, "numero": numero, "ano": ano, "ano_dito": dito, "dispositivos": []}
    do_ano = f"/{ano or dito}" if dito else ""
    final = "" if numero is None else f":{numero}{do_ano}"
    rotulo = nome + ("" if numero is None else f" {_milhar(numero)}{do_ano}") + (f" ({lugar or orgao})" if orgao else "")
    return _Achado(ini, fim, "ato", dados, f"ato:{especie}:{sem_acento(orgao) if lugar else orgao or '?'}{final}", rotulo)


def _ano_dito(m: re.Match) -> str:
    """O ano da lei ou do ato como o documento escreve; vazio se ele não diz, ou se a data não existe."""
    if m["ano"] or m["so"]:
        return (m["ano"] or m["so"]).replace(" ", "")
    return re.findall(r"[0-9]+", m["data"])[-1] if m["data"] and _data(m["data"]) else ""


_COMBINADO = r"c ?[/.] ?c[./]?|combinad[oa]s? com"
# "art. 33 cc art. 40": em minúsculas e antes de outro dispositivo, "cc" liga os dois. Fora daí é o Código Civil: "art. 186 CC 2002".
_CC_LIGA = r"(?-i:cc)(?: com)?(?= (?:os? )?(?:art|§|paragrafo))"
_TIPOS_LEI = (("LCP", r"lei complementar|leis complementares|lc|lcp"), ("DEL", r"decretos?-?\s?leis?|dec\. ?-? ?lei|dec-lei|dl|del"), ("EMC",
    r"emendas? constituciona(?:l|is)|ec"),
              ("MPV", r"medidas? provisorias?|mp|mpv"), ("DEC", r"decretos?|dec\."), ("LEI", r"leis?|l\."))
_SO_MAIUSCULAS = {"lc", "lcp", "dl", "del", "ec", "mp", "mpv", "l."}
_NOME_TIPO = {"LEI": "Lei", "LCP": "Lei Complementar", "DEL": "Decreto-Lei", "DEC": "Decreto", "EMC": "Emenda Constitucional", "MPV": "Medida Provisória"}
_LEI = re.compile(
    r"(?<![a-z0-9/.-])(?P<tipo>" + "|".join(p for _, p in _TIPOS_LEI) + r")(?P<ente>(?: (?:ordinaria|delegada))?(?: (?:federal|estadual|municipal|"
    r"distrital))?)(?: n\.?o?\.?(?= n))?" + _NO
    + rf"(?P<numero>[0-9]{{1,3}}(?:\.[0-9]{{3}}){{1,2}}|[0-9]{{1,6}})(?:-[0-9]{{1,2}}(?![0-9]))?(?![0-9%]|[.,][0-9])" + _DATA_LEI + "?")
_OUTRA_LEI = re.compile(rf"(?:,| e|, e|;| (?:{_COMBINADO}))(?: a| o)?{_NO}(?P<numero>[0-9]{{1,3}}(?:\.[0-9]{{3}}){{1,2}}|[0-9]{{3,6}})(?![0-9%]|[.,][0-9])"
    + _DATA_LEI)
_LUGAR = re.compile(r",? (?:d[oa] )?(?P<ente>[Ee]stado|ESTADO|[Mm]unicipio|MUNICIPIO|[Dd]istrito [Ff]ederal|DISTRITO FEDERAL|[Mm]unicipal|"
    r"[Ee]stadual)(?: d[aeo] (?P<nome>[A-Z][A-Za-z'-]+(?: (?:d[aeo]s? |e )?[A-Z][A-Za-z'-]+){0,5}))?(?![a-z])")
_CONSTITUICAO_LOCAL = re.compile(r"constituicao (?:estadual|do estado)(?: d[aeo] (?:" + "|".join(sorted(ESTADOS.values(), key=len,
    reverse=True)) + r"))?|constituicao (?:paulista|mineira|fluminense|gaucha|paranaense|catarinense)")
_REGIMENTO = re.compile(rf"(?:regimento interno|ri)(?: d[oa] |/){_HONRA}(?P<tribunal>{_TRIBUNAL})|ri(?P<sigla>st[fj]|tst|tj(?:{_UF})|tjdft|"
    r"trf[1-6])(?![a-z0-9])")
_SEM_NOME = re.compile(r"(?:diploma (?:processual|civil|penal|repressivo|legal)(?: (?:civil|penal))?|codex(?: [a-z]{5,12})?|estatuto (?:repressivo|"
    r"penal|processual)|lei (?:adjetiva|instrumental)(?: civil| penal)?|"
                       r"codigo (?:tributario|sanitario|de posturas|de obras|ambiental)(?: (?:do )?(?:municipal|municipio|estadual|estado))?)(?![a-z])")
_NOMES_DE_LEIS = nomes_de_leis() | {outro: nomes_de_leis()[nome] for outro, nome in {
    "lei das execucoes penais": "lei de execucao penal",
    "texto constitucional": "constituicao federal", "carta constitucional": "constituicao federal", "codigo do consumidor": "codigo de defesa do consumidor",
    "codigo fux": "novo codigo de processo civil", "diploma consolidado": "consolidacao das leis do trabalho", "ncc": "novo codigo civil"}.items()}
_DE_FORA = r"(?! (?:portugues|italian|alem|frances|argentin|espanhol|chilen|suic|uruguai|militar))"


def _expressao_dos_nomes() -> str:
    """Nomes e siglas das leis, juntos pela primeira palavra: a maioria das posições falha na primeira comparação."""
    grupos: dict[str, list[str]] = {}
    for nome in sorted(_NOMES_DE_LEIS, key=len, reverse=True):
        primeira, _, resto = nome.partition(" ")
        grupos.setdefault(primeira, []).append(resto)
    partes = [re.escape(p) + (r"(?:" + "|".join(" " + re.escape(r) if r else "" for r in rs) + ")" if any(rs) else "") for p,
        rs in sorted(grupos.items(), key=lambda g: -len(g[0]))]
    return "(?:" + "|".join(partes) + ")(?![a-z0-9])" + _DE_FORA


_NOMES = _expressao_dos_nomes()
_ANO_DO_NOME = r"(?:(?: ?/ ?| de )(?P<ano>(?:1\.?9|2\.?0) ?[0-9]{2}|[0-9]{2})(?![0-9])| (?P<solto>(?:19|20)[0-9]{2})(?![0-9]|[/.-][0-9]))?"
_LEI_POR_NOME = re.compile(rf"(?P<nome>{_NOMES}){_ANO_DO_NOME}")
_DISPOE = (r"(?:(?:por sua vez|por seu turno|tambem|ja|ainda|igualmente|expressamente|assim),? )?(?:disp(?:oe|unha)|prev(?:e|ia)|estabelec(?:e|ia)|"
           r"determina(?:va)?|prescreve|preceitua|estatui|consagra|garante|assegura|exige|veda|proibe|autoriza|permite|define|estipula|fixa|diz|enuncia|"
           r"reza|disciplina|regula|contempla|traz)(?: (?:tambem|ainda|expressamente|claramente))?,? ")
_LIGA_DA_LEI = rf"(?: \([a-z0-9 /.]{{2,20}}\))?[ ,;:(-]*(?:que,? )?(?:{_DISPOE})?(?:(?:em|n?os?|com|pel[oa]|por|d?o|cf\.|vide) )?(?:seus? |o )?$"
_LEI_ANTES = re.compile(rf"(?<![a-z0-9])(?P<nome>{_NOMES}){_ANO_DO_NOME}{_LIGA_DA_LEI}")
_LIGA_ANTES = re.compile(_LIGA_DA_LEI)
_LEI_DO_SEGUINTE = re.compile(r"(?: \([a-z0-9 /.]{2,20}\))?[ ,:(-]*(?:(?:em|n?os?|cf\.|vide) )?(?:seus? |o )?(?:arts?\b|artigos?\b)")
_CC = re.compile(_CC_LIGA)
# "art. 791-A (incluído pela Lei 13.467/2017) da CLT": a lei do artigo é a que vem depois da nota.
_NOTA = r"(?:incluid|acrescid|acrescentad|introduzid|inserid|alterad|modificad|(?:com|na) (?:a )?(?:nova )?redacao|redacao dada)"
_NOTA_DO_ARTIGO = re.compile(rf" ?\({_NOTA}[^()\n]{{0,80}}\)|, {_NOTA}[^(),\n]{{0,80}}(?=,)")
_ATE_A_LEI = re.compile(
    rf"(?:{_NOTA_DO_ARTIGO.pattern})?"
    r"[ ,;(/-]*(?:(?:tod[oa]s|ambos|ambas)(?: el[ea]s)? )?(?:(?P<prep>d[aeo]s?|n[oa]s?|pel[oa]s?) )?(?:(?:ja|entao|r\.|vigente|atual|nossa|nosso|novel|"
    r"referid[oa]s?|citad[oa]s?|aludid[oa]s?|mencionad[oa]s?|supracitad[oa]s?|"
    r"supramencionad[oa]s?|propri[oa]) ){0,2}(?:nov[oa] (?:texto|redacao) d[aeo] )?")
_MESMA_LEI = re.compile(r"[ ,;(-]*(?:d[aeo]s?|n[oa]s?) (?:mesm[oa]|referid[oa]|citad[oa]|aludid[oa]) (?P<nome>diploma(?: legal)?|codigo|lei|estatuto|norma|"
    r"carta|codex|decreto)(?![a-z])")


@dataclass(slots=True)
class _Lei:
    """Uma lei citada. `achado` é o que ela vira quando aparece sem artigo; None para a que só aparece por nome."""
    ini: int
    fim: int
    tipo: str
    numero: int | None
    ano: int | None
    nome: str
    sigla: str = ""
    ato: _Achado | None = None
    ano_escrito: bool = False       # "CPC" sozinho, em texto antigo, é o de 1973
    ano_dito: str = ""              # como o documento escreve: "16", "1916"
    usada: bool = False


def _leis(t: _Texto) -> list[_Lei]:
    leis = []
    for m in _LEI.finditer(t.baixo):
        escrito = m["tipo"]
        if escrito in _SO_MAIUSCULAS and not t.caixa[m.start("tipo"):m.end("tipo")].isupper():
            continue
        tipo = next(c for c, p in _TIPOS_LEI if re.fullmatch(p, escrito))
        fim = m.end()
        numero, dito = _inteiro(m["numero"]), _ano_dito(m)
        if not dito and (len(m["numero"]) < 3 and tipo not in ("LCP", "EMC") or escrito in ("mp", "l.")):
            continue
        t.contar()
        leis.append(_lei(t, m.start(), fim, tipo, numero, dito, m["ente"]))
        while escrito.endswith("s") and (mais := _OUTRA_LEI.match(t.baixo, fim)):
            fim = mais.end()
            t.contar()
            leis.append(_lei(t, mais.start("numero"), fim, tipo, _inteiro(mais["numero"]), _ano_dito(mais), m["ente"]))
    return leis


def _lei(t: _Texto, ini: int, fim: int, tipo: str, numero: int, dito: str, ente: str) -> _Lei:
    lugar = _LUGAR.match(t.caixa, fim) if tipo in ("LEI", "LCP", "DEC", "DEL") and "federal" not in ente else None
    nivel = next((n for n in ("estadual", "municipal", "distrital") if n in ente), "")
    nome_lugar = ""
    if lugar:
        qual = lugar["ente"].lower()
        nivel = "municipal" if qual.startswith("municip") else "distrital" if qual.startswith("distrito") else "estadual"
        if lugar["nome"]:
            a = lugar.start("nome")
            nome_lugar = _no_documento(t, a, lugar.end("nome"))
        fim = lugar.end()
    if nivel:
        especie = f"{sem_acento(_NOME_TIPO[tipo])} {nivel}"
        ato = _ato(ini, fim, especie, f"{_NOME_TIPO[tipo]} {nivel}", nome_lugar, numero, dito, nome_lugar)
        return _Lei(ini, fim, "", numero, ato.dados["ano"], ato.rotulo, ato=ato, ano_dito=dito)
    conhecida = norma(tipo, numero)
    if conhecida and (not dito or mesmo_ano(dito, conhecida["ano"])):
        return _Lei(ini, fim, tipo, numero, conhecida["ano"], f"{_NOME_TIPO[tipo]} {_milhar(numero)}/{conhecida['ano']}", conhecida["sigla"],
            ano_escrito=True, ano_dito=dito)
    ano = _ano_da_norma(dito)
    return _Lei(ini, fim, tipo, numero, ano, f"{_NOME_TIPO[tipo]} {_milhar(numero)}" + (f"/{ano or dito}" if dito else ""),
        ano_escrito=True, ano_dito=dito)


def _dar_seculo(leis: list[_Lei]) -> None:
    """"Decreto 9.999/19" é o "Decreto nº 9.999/2019" que o mesmo documento cita, se ele não cita também o de 1919."""
    def quem(x: _Lei) -> tuple:
        return (x.tipo, x.numero) if not x.ato else tuple(x.ato.dados[k] for k in ("especie", "orgao", "numero"))

    inteiras: dict[tuple, dict[int, _Lei]] = {}
    for x in leis:
        if x.ano:
            inteiras.setdefault((quem(x), f"{x.ano % 100:02d}"), {})[x.ano] = x
    for x in leis:
        if x.ano_dito and not x.ano and len(iguais := inteiras.get((quem(x), x.ano_dito), {})) == 1:
            (x.ano, modelo), = iguais.items()
            x.nome = modelo.nome
            if x.ato:
                x.ato = replace(modelo.ato, ini=x.ato.ini, fim=x.ato.fim, dados=dict(modelo.ato.dados))


_POR_EXTENSO = {"cpc": "codigo de processo civil", "cc": "codigo civil"}


def _pelo_nome(ini: int, m: re.Match) -> _Lei:
    lei, fim, dito = _NOMES_DE_LEIS[m["nome"]], ini + len(m[0]), re.sub(r"\D", "", m["ano"] or m["solto"] or "")
    ano = lei["ano"]
    if dito and not mesmo_ano(dito, ano):
        por_extenso = _POR_EXTENSO.get(m["nome"], m["nome"])
        outra = next((x for seculo in (("19", "20") if len(dito) == 2 else ("",)) if (x := _NOMES_DE_LEIS.get(f"{por_extenso} de {seculo}{dito}"))), None)
        if outra:
            lei, ano = outra, outra["ano"]
        elif len(dito) == 2 or int(dito) < ano:
            # Um ano mais antigo é de lei anterior com o mesmo nome (Constituição de 1967), que a tabela não tem. "CF/91" pode ser a de 1891.
            return _Lei(ini, fim, "", None, _ano_da_norma(dito), m[0], ano_escrito=True, ano_dito=dito)
        elif m["solto"]:                                   # "a CLT 2017 mudou": o ano não é da lei
            fim, dito = ini + len(m["nome"]), ""
        else:
            ano = int(dito)
    nome = nome_da_lei(lei)
    if ano != lei["ano"]:
        nome = f"{nome}/{ano}"
    return _Lei(ini, fim, lei["tipo"], lei["numero"], ano, nome, lei["sigla"], ano_dito=dito, ano_escrito=bool(dito) or m["nome"].startswith(("n",
        "cpc ", "antig")) or "19" in m["nome"])


_ANCORA = re.compile(r"(?<![a-z0-9])(?:artigos?|arts?\.?|arti?gs?\.) ?(?=[0-9l])")
_ARTIGO = re.compile(r"(?P<n>[0-9]{1,2}\.[0-9]{3}|[12][. ] ?[0-9]{3}|l[.] ?[0-9]{3}|[0-9]{1,4})(?![0-9]|\.[0-9])(?:\.?o(?![a-zA-Z0-9])|"
    r" o(?=[ ,.;)-])|(?<=[^0-9][1-9])O(?![a-zA-Z0-9]))?(?:(?:-)?(?P<letra>[A-Z](?:-[A-Z])?)(?![a-zA-Z0-9]))?")
_ENTRE = re.compile(rf"(?P<sep> ?[,;/]? ?(?:(?P<e>e|ou|bem como|{_COMBINADO}|{_CC_LIGA}) )?|(?P<abre> ?\())"
    r"(?:(?:em )?seus? |n?d?[oa]s? (?=paragr|inc|al|cap|§|ite))?", re.I)
_ATE = re.compile(r" (?:a|ao|ate)(?: o)? (?=[0-9IVXL\"'a-z])")
_CAPUT = re.compile(r"[\"'“]?caput[\"'”]?(?![a-z])")
_PARAGRAFO = re.compile(r"(?P<sinal>§ ?§|§|paragrafos?|pars?\.|p\.(?= ?u))s? ?(?:(?P<unico>unico|un?\.|un(?![a-z]))|"
    r"(?P<n>[0-9]{1,3})(?![0-9])(?:\.?o(?![a-z0-9])| o(?=[ ,.;)-]))?(?:-(?P<letra>[a-z])(?![a-z0-9]))?|(?P<ordem>" + "|".join(_ORDINAIS) + r")[oa](?![a-z]))")
_NUMERO_INCISO = r"[ivxl]{1,8}(?:-[a-z](?![a-z0-9]))?"         # "I-A" é um inciso só
_NUMERO_PARAGRAFO = r"[0-9]{1,3}\.?o?(?:-[a-z](?![a-z0-9]))?"
_INCISO = re.compile(r"inc(?:isos?|s?\.)? ?(?=[0-9ivxl])")
_ALINEA = re.compile(r"(?:alineas?|letras?|al\.) ?[\"'“]?([a-z])[\"'”]?(?![a-z0-9])|[\"'“]([a-z])[\"'”]|"
    r"(e)(?=, (?:d[aeo]s?|tod[oa]s|amb[oa]s) )|([a-df-np-z])(?=,|\)| e [\"'“]?[a-z][\"'”]?(?:,| d[oa] )| d[oa] )")
# "no CPC, ao art. 1.022, II, e, da Constituição, ao art. 93": o "e" liga duas leis, e a que vem depois dele é a do outro artigo.
# Só serve quando o programa não tem o texto da lei que vem depois.
_ALINEAS_SOLTAS = re.compile(r"[a-z](?:(?:, ?| e )[a-z](?![a-z0-9])){0,8}(?![a-z0-9])")
_E_LIGA = re.compile(rf", d[aeo]s? (?:(?! (?:e|ou|bem como|{_COMBINADO}) (?:[a-z]{{1,3}} )?art|\. [^0-9])[^,;\n]){{2,70}}"
    r"(?:, de [^,;\n]{4,30})?,? (?:(?:[dn]?[oa]s?|aos?) )?(?:arts?\b|artigo)")
_PARTE = re.compile(r"(?:e )?(?:seus )?(?:incisos|paragrafos|§§|alineas)(?=[ ,)](?! ?[0-9ivxl]))|(?:itens|item) [0-9]{1,2}(?![0-9])|(?:[0-9]a|primeira|"
    r"segunda|terceira) (?:parte|figura)(?![a-z])|in fine(?![a-z])|parte final(?![a-z])|(?:primeira|segunda) hipotese")
_SEGUINTES = re.compile(r",? ?(?:e|et) (?:seguintes?|segs?\.?|ss\.?|sgts?\.?|seqs?\.?)(?![a-z])|,? ss\.(?![a-z])")
_VEM_ANTES = re.compile(
    r"(?<![a-z0-9])(?:(?:n?d?as? )?alineas? (?P<ali>[\"'“]?[a-z][\"'”]?(?:(?:, |"
    r" e )[\"'“]?[a-z][\"'”]?){0,6}),? d[oa]s? )?(?:(?:n?d?os? )?incisos? (?P<inc>" + _NUMERO_INCISO + "(?:(?:, | e )" + _NUMERO_INCISO + "){0,8})"
    r"(?:,? d[oa]s? |(?P<e> e )(?:os? )?(?=§|paragrafo)))?"
    r"(?:(?:n?d?os? )?(?P<par>§§? ?" + _NUMERO_PARAGRAFO + "(?:(?:, | e )" + _NUMERO_PARAGRAFO + "){0,6}|paragrafo unico|"
    "paragrafos? " + _NUMERO_PARAGRAFO + "|caput),? d[oa]s? )?$")
# "o § 2º, inciso I, do art. 121" e "o § 2º e seus incisos I e II do art. 85", do maior para o menor.
_DESCENDO = re.compile(r"(?<![a-z0-9])(?:(?P<par>(?:§ ?|paragrafo )" + _NUMERO_PARAGRAFO + "|paragrafo unico)"
    r"(?:, ?|,? e (?:em )?seus? |(?P<e>,? e )(?:os? )?))?(?:incisos?|inc\.) (?P<inc>" + _NUMERO_INCISO + "(?:(?:, | e )" + _NUMERO_INCISO + "){0,8})"
    r"(?:, ?alineas? (?P<ali>[\"'“]?[a-z][\"'”]?(?:(?:, | e )[\"'“]?[a-z][\"'”]?){0,6}))?,? d[oa] $")
_DISPOSITIVO_DEPOIS = re.compile(r", ?(?:em seus? )?(?:inciso|inc\.|§|paragrafo|alinea|caput)")
_OUTRO_ARTIGO = re.compile(r"(?:,| e|, e|;|; e) (?:(?:o|a)s? )?(?=[0-9])")
# "o art. 290 e o inciso IV do art. 485": o inciso é do segundo.
_DE_OUTRO = re.compile(r"(?:(?:incisos?|inc\.|alineas?|§§?|paragrafos?) ?[\"']?[a-z0-9]{1,8}(?:-[a-z])?[\"']?"
    r"(?:(?:, | e )[\"']?[a-z0-9]{1,8}(?:-[a-z])?[\"']?){0,6}|caput)"
    r"(?:,? e (?:em )?seus? incisos? [ivxl]{1,8}(?:(?:, | e )[ivxl]{1,8}){0,8})?,? d[oa]s? (?:art|§|parag|inc)")
_VAZIO = ("", "", "", False)


def _artigos(t: _Texto, pos: int, leis: dict[int, _Lei], varios: bool = True) -> tuple[list[tuple[str, str, list]], int]:
    """Lê "1.022, II e parágrafo único, II" a partir de `pos`: [(artigo, letra, [(parágrafo, inciso, alínea, caput)])] e onde a leitura parou."""
    m = _ARTIGO.match(t.caixa, pos)
    if not m:
        return [], pos
    artigos = [(_numero_do_artigo(m), m["letra"] or "", [])]
    return artigos, _dispositivos(t, m.end(), artigos, leis, varios=varios)


def _numero_do_artigo(m: re.Match) -> str:
    return str(_inteiro(m["n"].replace("l", "1")))


def _dispositivos(t: _Texto, fim: int, artigos: list[tuple[str, str, list]], leis: dict[int, _Lei], novos: bool = True, varios: bool = False) -> int:
    """Junta ao último artigo de `artigos` o que vem depois dele. O último dispositivo lido é o pai do que não repete o nome do pai. `novos`
    aceita outros artigos na lista; `varios` diz que ela foi anunciada no plural."""
    ultimo, paragrafos, fechada = "artigo", False, False      # `paragrafos`: abriu com "§§"; `fechada`: essa lista já teve o "e" do último
    for _ in range(400):
        lista = artigos[-1][2]
        par, inc, ali, caput = lista[-1] if lista else _VAZIO
        if intervalo := _ATE.match(t.caixa, fim):
            fecha = _fim_do_intervalo(t, intervalo.end(), ultimo, artigos)
            if not fecha:
                break
            fim = fecha
            continue
        entre = _ENTRE.match(t.caixa, fim)
        p, sep = entre.end(), entre["sep"].strip().lower()
        if _DE_OUTRO.match(t.baixo, p):
            break
        if m := _CAPUT.match(t.baixo, p):
            lista.append(("", "", "", True))
            ultimo = "caput"
        elif m := _PARAGRAFO.match(t.baixo, p):
            if caput and not entre["e"] and sep != ",":
                lista.pop()
            numero = "unico" if m["unico"] else (m["n"] or str(_ORDINAIS[m["ordem"]])) + (f"-{m['letra'].upper()}" if m["letra"] else "")
            lista.append((numero, "", "", False))
            ultimo, paragrafos, fechada = "paragrafo", m["sinal"].replace(" ", "") == "§§" or m["sinal"] == "paragrafos", False
        elif paragrafos and not (fechada and varios) and sep in (",", "e", ", e") and (m := re.compile(r"([0-9]{1,3})(?![0-9]|"
            r"\.[0-9])(?:\.?o)?(?:-([a-z])(?![a-z0-9]))?(?![a-z])").match(t.baixo, p)) \
                and _e_paragrafo(int(m[1]), int(re.sub(r"\D", "", par) or 0), t.baixo[m.end():m.end() + 8],
                                 ultimo == "paragrafo" and sep != ", e"):
            lista.append((m[1] + (f"-{m[2].upper()}" if m[2] else ""), "", "", False))
            ultimo, fechada = "paragrafo", bool(entre["e"])
        elif (m := _romano_em(t, p)) and (p > fim or novos):
            if lista and not inc and not ali and not (caput and entre["e"]):
                lista.pop()
            lista.append((par, m[1], "", False))
            ultimo, m = "inciso", m[0]
        elif (m := _ALINEA.match(t.baixo, p)) and p > fim and (
                inc or par and not m[3] or m[1] or m[2] or ultimo == "alinea" or not par and _alinea_solta(t, p, leis)) and (
                not m[3] or _e_alinea(t, m.end(), *artigos[-1][:2], leis)):
            if lista and not ali:
                lista.pop()
            lista.append((par, inc, m[m.lastindex], False))
            ultimo = "alinea"
        elif m := _PARTE.match(t.baixo, p):
            pass
        elif novos and sep and (varios or sep != "/") and (m := _ARTIGO.match(t.caixa,
            p)) and not re.match(r" (?:anos?|dias?|meses|mes|horas?|vezes|reais|por|de (?:janeiro|fev|marco|abril|maio|junho|julho|agosto|set|out|nov|"
            r"dez))", t.baixo[m.end():m.end() + 12]):
            artigos.append((_numero_do_artigo(m), m["letra"] or "", []))
            ultimo, paragrafos = "artigo", False
        else:
            break
        fim = m.end()
        if entre["abre"] and t.baixo[fim:fim + 1] == ")":
            fim += 1
    if m := _SEGUINTES.match(t.baixo, fim):
        fim = m.end()
    return fim


def _alinea_solta(t: _Texto, pos: int, leis: dict[int, _Lei]) -> bool:
    """"Art. 483, d, da CLT" e "(CLT, art. 483, d)": a letra sem aspas nem a palavra "alínea", logo depois do artigo, é alínea se a lei vem depois
    dela ou se ela fecha o parêntese em que o artigo está. Em "art. 300, a) seja concedida…", quem numera é a petição."""
    fim = _ALINEAS_SOLTAS.match(t.baixo, pos).end()
    if t.baixo[fim:fim + 1] == ")":
        return t.baixo.rfind("(", max(0, pos - 120), pos) > t.baixo.rfind(")", max(0, pos - 120), pos)
    p = _ATE_A_LEI.match(t.baixo, fim).end()
    return p > fim and (p in leis or _nomeada(t, p) is not None)


def _e_alinea(t: _Texto, fim: int, artigo: str, letra: str, leis: dict[int, _Lei]) -> bool:
    """O "e" de "art. 102, I, e, da CF" é alínea, e o de "no CPC, o art. 1.022, II, e, da CF, por ofensa ao art. 93" liga duas leis. Quem decide é a
    lei que vem depois dele: se o artigo dela não tem alínea "e" e a frase segue depois de vírgula, o "e" liga."""
    p = _ATE_A_LEI.match(t.baixo, fim).end()
    lei = leis.get(p) or _nomeada(t, p)
    conhecida = norma(lei.tipo, lei.numero) if lei else None
    tem_e = None
    if conhecida and int(artigo) > (conhecida["ultimo_artigo"] or 9999):
        tem_e = False
    elif conhecida and not letra:
        tem_e = _tem_alinea_e(lei.tipo, lei.numero, artigo)
    if tem_e is None:
        return not _E_LIGA.match(t.baixo, fim)
    return tem_e or not re.match(r"[^,;.\n]{0,40},", t.baixo[lei.fim:lei.fim + 41])


@lru_cache(maxsize=None)               # só entram artigos que cabem nas leis da tabela
def _tem_alinea_e(tipo: str, numero: int, artigo: str) -> bool | None:
    """None se o programa não tem o texto do artigo."""
    texto = texto_do_artigo(tipo, numero, artigo, "")
    return bool(re.search(r"\ne ?\)", texto)) if texto else None


def _e_paragrafo(numero: int, anterior: int, depois: str, seguido: bool) -> bool:
    """"§§ 2º e 4º, I" ainda é parágrafo; em "§§ 2º e 4º, e 525, § 4º", o 525 já é outro artigo. Se não vem logo depois de outro parágrafo
    ("§§ 3º, I, e 4º"), só um número próximo é parágrafo."""
    return numero > anterior and not re.match(r",? §", depois) and (
        numero <= anterior + 5 or not re.match(r",? [ivxl]+(?![a-z])", depois) and (seguido or numero <= anterior + 15))


def _romano_em(t: _Texto, pos: int) -> tuple[re.Match, str] | None:
    """Um inciso em `pos`: "inciso II", "inc. 2º" ou só "II" em maiúsculas."""
    palavra = _INCISO.match(t.baixo, pos)
    if palavra:
        pos = palavra.end()
        if m := re.compile(r"([0-9]{1,2})o?(?![0-9a-z])").match(t.baixo, pos):
            return m, _romano(int(m[1]))
        if m := re.compile(_NUMERO_INCISO + "(?![a-z0-9])").match(t.baixo, pos):
            if _ROMANO.fullmatch(m[0].upper()):
                return m, m[0].upper()
    m = _ROMANO.match(t.caixa, pos)
    return (m, m[0]) if m else None


def _fim_do_intervalo(t: _Texto, pos: int, ultimo: str, artigos: list) -> int | None:
    """"I a III", "§§ 1º a 4º", "1.036 a 1.041": acrescenta os do meio quando são poucos; senão, só as pontas."""
    artigo, letra, lista = artigos[-1]
    if ultimo == "inciso" and (r := _romano_em(t, pos)):
        par, inc, _, _ = lista[-1]
        de, ate = _valor(inc), _valor(r[1])
        lista += [(par, _romano(n), "", False) for n in range(de + 1, ate)] if de < ate <= de + 60 else []
        lista.append((par, r[1], "", False))
        return r[0].end()
    if ultimo == "alinea" and (m := re.compile(r"[\"'“]?([a-z])[\"'”]?(?![a-z0-9])").match(t.baixo, pos)):
        par, inc, ali, _ = lista[-1]
        lista += [(par, inc, chr(c), False) for c in range(ord(ali) + 1, ord(m[1]) + 1)]
        return m.end()
    if ultimo == "paragrafo" and lista[-1][0].isdigit() and (m := re.compile(r"(?:§ ?)?([0-9]{1,3})(?![0-9]|\.[0-9])(?:\.?o)?(?![a-z0-9])").match(
            t.baixo, pos)):
        de, ate = int(lista[-1][0]), int(m[1])
        lista += [(str(n), "", "", False) for n in range(de + 1, ate + 1)] if de < ate <= de + 40 else [(m[1], "", "", False)]
        return m.end()
    if ultimo == "artigo" and (m := _ARTIGO.match(t.caixa, pos)):
        de, ate = int(artigo), int(_numero_do_artigo(m))
        if not letra and not m["letra"] and de < ate <= de + 30:
            artigos += [(str(n), "", []) for n in range(de + 1, ate)]
        artigos.append((str(ate), m["letra"] or "", []))
        return m.end()
    return None


def _antes_do_artigo(t: _Texto, ini: int, piso: int) -> tuple[int, list]:
    """"incisos I e II do", "§ 1º do", "alínea a do inciso III do", logo antes de "art.". Antes de `piso` está o artigo anterior."""
    base = max(piso, ini - 110)
    antes = t.baixo[base:ini]
    m = _DESCENDO.search(antes)
    if not m or not (m["par"] or m["ali"]):
        m = _VEM_ANTES.search(antes)
    if not m or not m[0]:
        return ini, []
    pars = ["unico"] if "unico" in (m["par"] or "") else [n + letra.upper() for n, letra in re.findall(r"([0-9]+)\.?o?(-[a-z])?", m["par"] or "")]
    incs = [r.upper() for r in re.findall(_NUMERO_INCISO, m["inc"] or "")]
    alis = re.findall(r"(?<![a-z])[a-df-z](?![a-z])|(?<=[\"'“])e", m["ali"] or "")
    if m["par"] == "caput" and not incs:
        return base + m.start(), [("", "", "", True)]
    if m["e"]:                                             # "o inciso II e o parágrafo único do": um não é do outro
        return base + m.start(), [*(("", i, a, False) for i in incs for a in alis or [""]), *((p, "", "", False) for p in pars)]
    return base + m.start(), [(p, i, a, False) for p in pars or [""] for i in incs or [""] for a in alis or [""]]


def _juntar(lista: list, antes: int) -> None:
    """"alínea c do art. 105, III" e "inciso III do art. 105, alínea c" são o art. 105, III, c: junta as alíneas de um lado do artigo ao único inciso do
    outro (os `antes` primeiros vieram antes dele), que pode ter as suas: "alínea a do art. 105, III, e alínea c". "Inciso III do art. 485, § 1º" são
    dois dispositivos, e ficam como estão."""
    for alineas, resto in ((lista[:antes], lista[antes:]), (lista[antes:], lista[:antes])):
        if len({x[:2] for x in resto}) == 1 and resto[0][1] and alineas and all(a and not (p or i) for p, i, a, _ in alineas):
            lista[:] = [(*resto[0][:2], a, False) for a in dict.fromkeys(a for _, _, a, _ in lista if a)]
            return


def _rotulo(dispositivo: tuple) -> str:
    par, inc, ali, caput = dispositivo
    if caput:
        return "caput"
    return ",".join(x for x in ("§u" if par == "unico" else f"§{par}" if par else "", inc, ali) if x)


def _por_extenso(dispositivo: tuple) -> str:
    par, inc, ali, caput = dispositivo
    if caput:
        return "caput"
    if par and par != "unico":
        par = f"§ {par}º" if par.isdigit() and int(par) < 10 else f"§ {par}"
    return ", ".join(x for x in ("parágrafo único" if par == "unico" else par, inc, f'"{ali}"' if ali else "") if x)


def _quantos(artigos: list[tuple[str, str, list]]) -> int:
    """"Art. 5º, I a LX" guarda sessenta dispositivos, e cada um pesa como uma menção."""
    return sum(len(lista) or 1 for _, _, lista in artigos)


def _normas(t: _Texto) -> list[_Achado]:
    leis = [*_leis(t), *_atos(t)]
    _dar_seculo(leis)
    leis_em_ordem = sorted(leis, key=lambda x: x.ini)
    por_inicio, fins = {x.ini: x for x in leis}, {x.fim: x for x in leis}
    achados: list[_Achado] = []
    pendentes: list[tuple[int, int, list]] = []        # artigos que ainda esperam a lei: "art. 186 c/c art. 927 do CC"
    soltos: list[tuple[int, int, list]] = []           # os de trás, sem ligação: só "todos do CC" os alcança
    anterior: _Lei | None = None
    fim_anterior, veio_antes = 0, False
    for ancora in _ANCORA.finditer(t.baixo):
        if ancora.start() < fim_anterior:
            continue
        artigos, fim = _artigos(t, ancora.end(), por_inicio, "s" in ancora[0])
        if not artigos:
            continue
        ini, prefixo = _antes_do_artigo(t, ancora.start(), fim_anterior)
        if prefixo:
            artigos[0][2][:0] = prefixo
            _juntar(artigos[0][2], len(prefixo))
        t.contar(_quantos(artigos))
        ligados = bool(re.fullmatch(rf"[ ,;]*(?:(?:e|ou|{_COMBINADO}|cc(?: com)?|bem como|assim como|com|mais) ?)?(?:c/ ?)?(?:o|os|n?d?os?|ao)? ?",
            t.baixo[fim_anterior:ini])) and fim_anterior > 0
        if not ligados:
            soltos, pendentes = [*soltos, *pendentes][-20:], []
        solta = leis_em_ordem[k - 1] if (k := bisect_right(leis_em_ordem, ini, key=lambda x: x.ini)) else None
        recente = max((x for x in (solta, anterior) if x and ini - x.fim < 600), key=lambda x: x.ini, default=None)
        lei, fim_lei = _lei_do_artigo(t, ini, fim, por_inicio, fins, recente, ligados and veio_antes, fim_anterior, artigos)
        if lei is None:
            pendentes.append((ini, fim, artigos))
            fim_anterior = fim
            continue
        depois, fim_artigos = fim_lei > fim, fim
        if depois and len(artigos) == 1 and _DISPOSITIVO_DEPOIS.match(t.baixo, fim_lei):
            contados = _quantos(artigos)
            fim = _dispositivos(t, fim_lei, artigos, por_inicio, novos=False)
            _juntar(artigos[0][2], len(prefixo))
            t.contar(_quantos(artigos) - contados)
        elif depois:
            fim = fim_lei
        if depois and re.match(r"[ ,;(-]*(?:tod[oa]s|ambos|ambas) ", t.baixo[fim_artigos:fim_artigos + 12]):
            pendentes = [x for x in soltos if ini - x[1] < 400 and not _FIM_DE_FRASE.search(t.baixo, x[1], ini)] + pendentes
        soltos = []
        for a, b, lista in pendentes:
            achados += _achados_da_norma(a, b, lista, lei)
        com_nota = depois and _NOTA_DO_ARTIGO.match(t.baixo, fim_artigos)       # a lei da nota também é uma citação, e não pode ficar coberta
        achados += _achados_da_norma(ini, fim_artigos if com_nota else fim, artigos, lei)
        pendentes, lei.usada = [], True
        anterior, fim_anterior, veio_antes = lei, fim, not depois
        # "arts. 8º do CPC e 37 da CF": cada número seguinte com a lei dele.
        while depois and (mais := _OUTRO_ARTIGO.match(t.baixo, fim_anterior)):
            artigos, fim = _artigos(t, mais.end(), por_inicio)
            lei, fim_lei = _lei_do_artigo(t, mais.end(), fim, por_inicio, {}, None, False, fim_anterior, artigos) if artigos else (None, fim)
            if lei is None or fim_lei <= fim:
                break
            t.contar(_quantos(artigos))
            achados += _achados_da_norma(mais.end(), fim_lei, artigos, lei)
            lei.usada, anterior, fim_anterior = True, lei, fim_lei
    for lei in leis:
        if lei.usada:
            continue
        if lei.ato:
            achados.append(lei.ato)
        else:
            achados.append(_Achado(lei.ini, lei.fim, "norma", _dados_da_norma(lei, []), _chave_da_norma(lei), lei.nome + (f" ({lei.sigla})"
                if lei.sigla else "")))
    return achados


# Uma norma que o programa não conhece: "da Lei dos Juros", "da nossa lei processual civil", "da Lei nº 14.11/20", "do RICMS".
_PARECE_NORMA = re.compile(
    r"(?P<palavra>[Ll]ei|LEI|[Cc]odigo|CODIGO|[Cc]onsolidacao|CONSOLIDACAO|[Ee]statuto|ESTATUTO|[Dd]iploma|DIPLOMA|[Cc]onstituicao|CONSTITUICAO|[Cc]arta|CARTA|"
    r"[Dd]ecreto|DECRETO|[Rr]egimento|REGIMENTO|[Rr]egulamento|REGULAMENTO)(?![A-Za-z])"
    r"(?P<resto>(?: (?:(?:d[aeo]s?|e|as?|aos?|sobre) )?[A-Z][A-Za-z'-]*){1,8}| d[aeo]s? [a-z]{3,}(?: d[aeo]s? [a-z]{3,})?|"
    r"(?: (?:[a-z]+al|civil|organica)){1,3}| (?:n[.o]{0,2} ?)?[0-9][0-9./-]*)?|(?P<sigla>[A-Z]{2,8})(?:/[A-Z]{2})?(?![A-Za-z0-9])")


# As outras palavras com que se chama uma lei já dita: "Nos termos do CPC, o art. 300 do Código de Ritos". Só valem para a lei dita antes, porque
# "Código de Ritos" sozinho pode ser o de processo civil ou o de processo penal.
_APELIDOS = {
    ("CON", 1988): "maior magno fundamental cidada politica", ("LEI", 13105): "ritos adjetivo instrumental fux", ("LEI", 5869): "ritos adjetivo instrumental",
    ("DEL", 3689): "ritos adjetivo instrumental", ("LEI", 10406): "substantivo material reale", ("LEI", 3071): "substantivo material",
    ("DEL", 2848): "substantivo material repressivo punitivo", ("DEL", 5452): "consolidado celetista laboral obreiro", ("LEI", 8078): "consumerista protetivo",
    ("LEI", 5172): "fiscal", ("LEI", 8069): "menorista infantojuvenil protetivo", ("LEI", 7210): "executiva", ("LEI", 8245): "locaticia inquilinaria",
    ("LEI", 11101): "falimentar recuperacional quebras", ("LEI", 9514): "garantia", ("DEL", 911): "alienacao fiduciaria garantia",
    ("DEL", 3365): "expropriatoria", ("LEI", 11343): "toxicos entorpecentes", ("LEI", 12016): "mandamental writ mandamus",
    ("LEI", 6404): "societaria acionaria companhias", ("LEI", 6015): "registral", ("LEI", 8213): "previdenciaria",
    ("LEI", 8212): "previdenciaria", ("LEI", 8112): "estatutaria", ("LEI", 9279): "marcaria"}
_CABECA_DO_NOME = re.compile(r"(?:lei|codigo|estatuto|diploma|codex|consolidacao|carta|constituicao)(?![a-z0-9-])")
_OUTRO_NOME = re.compile(r" (?:d[aeo]s? )?[A-Z]")
_PALAVRA_DO_NOME = re.compile(r" (?:(?:d[aeo]s?|em) )?([a-z-]{3,})")
# Depois do apelido, o que faz dele o nome de outra lei: "Código Tributário Municipal", "Código de Processo do Trabalho", "Código de Processo anterior".
_E_OUTRA_LEI = re.compile(r" (?:d[aeo]s? )?(?:municip|estad|distrit|milit|trabalh|constituc|admin|penal|civil|elei|n[.o]{0,2} ?[0-9]|[0-9]|local|anterior|"
    r"revogad|antig|estrangeir|portugues|italian|alem|frances|argentin|espanhol|chilen|suic|uruguai|mineir|gauch|carioc|"
    r"(?!lista)[a-z]+(?:ista|an[oa]|ense)(?![a-z]))")
_DE_OUTRO_ENTE = re.compile(r" (?:d[aeo]s? )?(?:municip|estad|distrit|local|estrangeir)")
_ESPECIE = re.compile("(?:" + "|".join(rf"(?P<{c}>{p})" for c, p in _TIPOS_LEI if c != "LEI") + ")(?![a-z0-9-])")
# Depois da espécie, qualquer qualificação faz dela outra norma: "decreto expropriatório", "Decreto de indulto", "lei complementar local".
_QUALIFICADA = re.compile(r" (?!(?:supra)?(?:citad|referid|mencionad)o|aludido|mesmo|como|caso|logo|lista|federal|em )"
    r"(?:d[aeo]s? [a-z]+|s/n|n[.o]{0,2} ?[0-9]|[0-9]+|[a-z]{3,}(?:(?<!n[dt])o|al|or|ar|il|nte|ista|ense|eira|iva|aria|oria))(?![a-z0-9])")


@lru_cache(maxsize=256)
def _palavras_da_lei(tipo: str, numero: int | None, nome: str) -> tuple[frozenset[str], ...]:
    """Os cinco primeiros caracteres de cada palavra dos nomes da lei, um conjunto por nome, e por último os dos apelidos."""
    nomes = [sem_acento(n) for n in (norma(tipo, numero) or {"nomes": [nome]})["nomes"]]
    return tuple(frozenset(p[:5] for p in re.findall(r"[a-z]{3,}", n)) for n in (*(n.partition(" ")[2] for n in nomes), _APELIDOS.get((tipo, numero), "")))


def _fim_do_apelido(t: _Texto, pos: int, lei: _Lei, maiusculas: bool) -> int | None:
    """Onde acaba, se está em `pos`, outro jeito de chamar `lei`: um pedaço do nome ("do Código de Processo") ou um apelido ("do Código de Ritos")."""
    if not (m := _CABECA_DO_NOME.match(t.baixo, pos)):
        return None
    nomes, ditas, fim = _palavras_da_lei(lei.tipo, lei.numero, lei.nome), set(), m.end()
    conhecidas = frozenset().union(*nomes)
    while (m := _PALAVRA_DO_NOME.match(t.baixo, fim)) and m[1][:5] in conhecidas:
        ditas.add(m[1][:5])
        fim = m.end()
    # "Diploma Civil" é o Código Civil, e não o de Processo Civil.
    if not ditas or ditas <= {"civil", "penal"} and ditas not in nomes:
        return None
    return None if _E_OUTRA_LEI.match(t.baixo, fim) or not maiusculas and _OUTRO_NOME.match(t.caixa, fim) else fim


def _pela_especie(t: _Texto, m: re.Match, lei: _Lei, perto: bool, maiusculas: bool, artigo: int) -> tuple[_Lei | None, int]:
    """De quem é o artigo "do Decreto-Lei", "do Decreto" ou "da LC", ditos sem número (`m`). É de `lei` se o documento a chamou pela espécie (ninguém
    chama o CP de "Decreto") e nada qualifica a palavra. "Decreto" e "lei complementar" também são o nome comum de outras normas: só valem com
    maiúscula, ou logo depois da lei (`perto`), e se ela tem o artigo. Se não é dela e ela está perto, é de uma norma não identificada."""
    tipo, fim = m.lastgroup, m.end()
    if qualificada := _QUALIFICADA.match(t.baixo, fim):
        fim = qualificada.end()
    outra = qualificada or not maiusculas and _OUTRO_NOME.match(t.caixa, fim)
    mesma = not outra and _ESPECIE.match(t.baixo, lei.ini) and (tipo == lei.tipo or tipo == "DEC" and lei.tipo == "DEL" and t.caixa[m.start()].isupper())
    if mesma and tipo != "DEL":
        ultimo = (norma(lei.tipo, lei.numero) or {}).get("ultimo_artigo")
        mesma = (perto or t.caixa[m.start()].isupper()) and artigo <= (ultimo or artigo)
    if mesma:
        return lei, fim
    if not perto:
        return None, fim
    if not maiusculas and (nome := _PARECE_NORMA.match(t.caixa, m.start())):
        fim = max(fim, nome.end())
    return _Lei(m.start(), fim, "", None, None, _no_documento(t, m.start(), fim)), fim


def _mesma_palavra_outra_norma(t: _Texto, m: re.Match, anterior: _Lei) -> bool:
    """"O art. 157 do CP… o art. 4º do referido decreto": o decreto não é o CP. Nem "da mesma lei municipal" é a lei federal dita antes."""
    if m["nome"] != "decreto":
        return bool(_DE_OUTRO_ENTE.match(t.baixo, m.end()))
    if t.baixo.startswith("-lei", m.end()):
        return anterior.tipo != "DEL"
    return bool(_QUALIFICADA.match(t.baixo, m.end())) or not _ESPECIE.match(t.baixo, anterior.ini)


def _nao_identificada(t: _Texto, pos: int, prep: str, anterior: _Lei) -> _Lei | None:
    """"Pela Lei 14.905/2024, o art. 3º da Lei dos Juros": o artigo não é da lei dita antes, é de uma que o programa não conhece. Só "da lei" e
    "do Código" são a de antes, se ela também se chama assim."""
    m = _PARECE_NORMA.match(t.caixa, pos)
    if not m:
        return None
    # Em texto todo em maiúsculas, qualquer palavra pareceria sigla ou parte do nome.
    if prep.isupper() and not re.search(r"[0-9]", m["resto"] or ""):
        return None
    if m["sigla"]:
        if m["sigla"].lower() in _ORGAOS or re.match(_TRIBUNAL, t.baixo[pos:pos + 60]) or _ROMANO.fullmatch(m["sigla"]):
            return None
    elif not m["resto"] or re.match(r" (?:federal|especial|geral|legal|atual|d[aeo] (?:regencia|especie|materia))(?![a-z])", m["resto"]):
        palavra = m["palavra"].lower()
        conhecida = norma(anterior.tipo, anterior.numero)
        if palavra in ("lei", "diploma") or any(palavra in sem_acento(n) for n in (conhecida or {"nomes": [anterior.nome]})["nomes"]):
            return None
    return _Lei(pos, m.end(), "", None, None, _no_documento(t, pos, m.end()))


def _lei_do_artigo(t: _Texto, ini: int, fim: int, por_inicio: dict, fins: dict, anterior: _Lei | None, herda: bool,
                  piso: int, artigos: list[tuple[str, str, list]]) -> tuple[_Lei | None, int]:
    """A lei dita depois do artigo ("do CPC") vale mais que a dita antes ("CPC, art."); esta, mais que uma sigla solta depois (", CPC"), a não ser que já
    seja a do artigo anterior, que acaba em `piso`: "art. 7º, CF, art. 818, CLT"."""
    if anterior and (m := _MESMA_LEI.match(t.baixo, fim)):
        if (dita := por_inicio.get(m.start("nome"))) and re.search("[0-9]", t.baixo[dita.ini:dita.fim]):      # "da mesma Lei 8.112/90"
            return dita, dita.fim
        if not (anterior.tipo and _mesma_palavra_outra_norma(t, m, anterior)):
            return anterior, m.end()
    liga = _ATE_A_LEI.match(t.baixo, fim)
    p = liga.end()
    depois = por_inicio.get(p) or _nomeada(t, p) if p > fim and (liga["prep"] or not _CC.match(t.caixa, p)) else None
    if depois and liga["prep"] and (depois.tipo or depois.ato):
        return depois, depois.fim
    base = max(0, ini - 110)
    antes = None
    if (m := _LEI_ANTES.search(t.baixo[base:ini])) and _sigla_valida(t, base + m.start(), m["nome"]):
        antes = _pelo_nome(base + m.start(), m)
    elif m := _LIGA_ANTES.search(t.baixo[base:ini]):
        antes = fins.get(base + m.start())
    if liga["prep"]:
        prep, dita = t.caixa[liga.start("prep"):liga.end("prep")], antes or anterior
        if dita and dita.tipo and (especie := _ESPECIE.match(t.baixo, p)):
            lei, fim_especie = _pela_especie(t, especie, dita, bool(antes), prep.isupper(), max(int(a) for a, _, _ in artigos))
            return (lei, fim_especie) if lei else (None, fim)
        if dita and (fim_apelido := _fim_do_apelido(t, p, dita, prep.isupper())):
            return dita, fim_apelido
        if outra := depois or antes and _nao_identificada(t, p, prep, antes):
            return outra, outra.fim
    if antes and not (depois and antes.ini < piso and ";" not in liga[0]):
        return antes, fim
    if herda and anterior and depois and not liga["prep"] and _LEI_DO_SEGUINTE.match(t.baixo, depois.fim):
        return anterior, fim                               # "CF, art. 5º; art. 93, IX; CPC, art. 489": o art. 93 é da CF
    if depois:
        return depois, depois.fim
    return (anterior, fim) if herda and anterior and not liga["prep"] else (None, fim)


def _sigla_valida(t: _Texto, ini: int, nome: str) -> bool:
    """"ce", "cp" e "cc" em minúsculas são restos de outras palavras quando não vêm depois de "art. N do"."""
    return len(nome) > 4 or t.caixa[ini:ini + 2].isupper()


def _nomeada(t: _Texto, pos: int) -> _Lei | None:
    if m := _CONSTITUICAO_LOCAL.match(t.baixo, pos):
        estado = next((n for n in sorted(ESTADOS.values(), key=len, reverse=True) if m[0].endswith(n)), {"paulista": "sao paulo",
            "mineira": "minas gerais", "fluminense": "rio de janeiro",
                      "gaucha": "rio grande do sul", "paranaense": "parana", "catarinense": "santa catarina"}.get(m[0].split()[-1], ""))
        ato = _ato(pos, m.end(), "constituicao estadual", "Constituição estadual", estado, None,
            lugar=_no_documento(t, pos, m.end()).partition("stado ")[2])
        return _Lei(pos, m.end(), "", None, None, "Constituição estadual" + (f" ({estado.title()})" if estado else ""), ato=ato)
    if m := _REGIMENTO.match(t.baixo, pos):
        tribunal = _sigla_tribunal(m["tribunal"] or m["sigla"])
        return _Lei(pos, m.end(), "", None, None, f"Regimento Interno {do_tribunal(tribunal)}", ato=_ato(pos, m.end(),
            "regimento interno", "Regimento Interno", tribunal, None))
    if m := _LEI_POR_NOME.match(t.baixo, pos):
        return _pelo_nome(pos, m)
    if m := _SEM_NOME.match(t.baixo, pos):
        return _Lei(pos, m.end(), "", None, None, m[0])
    return None


def _chave_da_norma(lei: _Lei) -> str:
    if not lei.tipo:
        return f"norma:?:{sem_acento(lei.nome)}"
    conhecida, ano = norma(lei.tipo, lei.numero), lei.ano or lei.ano_dito
    return f"norma:{lei.tipo}:{lei.numero}" + (f"/{ano}" if ano and not (conhecida and conhecida["ano"] == ano) else "")


def _dados_da_norma(lei: _Lei, dispositivos: list[dict]) -> dict:
    return {"tipo": lei.tipo, "numero": lei.numero, "ano": lei.ano, "ano_dito": lei.ano_dito, "sigla": lei.sigla, "nome": lei.nome,
        "ano_escrito": lei.ano_escrito, "dispositivos": dispositivos}


def _achados_da_norma(ini: int, fim: int, artigos: list, lei: _Lei) -> list[_Achado]:
    achados = []
    for artigo, letra, lista in artigos:
        lista = list(dict.fromkeys(lista))
        numero = artigo + (f"-{letra}" if letra else "")
        dispositivos = [{"artigo": artigo, "letra": letra, "paragrafo": p, "inciso": i, "alinea": a, "caput": c} for p, i, a, c in lista or [_VAZIO]]
        detalhe = "+".join(_rotulo(d) for d in lista)
        ordinal = f"{artigo}º" + (f"-{letra}" if letra else "") if int(artigo) < 10 else _milhar(int(artigo)) + (f"-{letra}" if letra else "")
        partes = [_por_extenso(d) for d in lista]
        extenso = f"Art. {ordinal}" + (", " + " e ".join(x for x in (", ".join(partes[:-1]), partes[-1]) if x) + "," if partes else "")
        base = lei.ato.chave if lei.ato else _chave_da_norma(lei)
        dados = {**lei.ato.dados, "dispositivos": dispositivos} if lei.ato else _dados_da_norma(lei, dispositivos)
        artigo_da = "da" if re.match(r"(?i)l|n(?:ova )?l|antiga l|reforma|constitui|consolid|carta|emenda|medida|clt|resol|portaria|circular|instru|"
            r"recomend|delibera|conven", lei.nome) else "do"
        achados.append(_Achado(ini, fim, "ato" if lei.ato else "norma", dados, f"{base}:{numero}" + (f":{detalhe}" if detalhe else ""),
            f"{extenso} {artigo_da} {lei.nome}"))
    return achados


_ASPAS = re.compile(r"“[^“”]{0,1600}”|\"[^\"\n]{0,1600}\"")
_ANUNCIA = re.compile(r"verbis|dispoe|preve|estabelec|enuncia|determina|\bdiz\b|preceitua|\breza\b|consagra|prescreve|assent|consolid|orienta|"
    r"\bfix(?:a|ou)|sumulou|assim redigid|seguinte (?:teor|redacao|enunciado|tese|texto)|"
                      r"seguintes termos|segundo [oa] qual|cuj[oa] (?:teor|enunciado|texto|redacao|ementa)|transcrev|com (?:a|esta) redacao|: ?$|"
                          r"^ ?[-,:(] ?$|^\)? ?[:,-]? ?$")
_SEM_ASPAS = re.compile(r"(?:in verbis|verbis|(?:dispoe|preve|estabelece|enuncia|determina|preceitua|prescreve)(?: que)?|seguinte (?:teor|redacao|"
    r"enunciado)|seguintes termos) ?: ?(?=[^\"“ ])")
_VOLTA = re.compile(r"[ .,;]*(?:\(|, ?(?:conforme|segundo|nos termos d[aeo]|a teor d[aeo]|ex vi d[oa])? ?(?:[oa]s? )?|- ?)(?:[a-z0-9/., -]{0,40})?$")


def _citados(t: _Texto, achados: list[_Achado]) -> dict[int, tuple[str, int]]:
    """O texto que o documento atribui a cada citação, por posição na lista, e onde ele começa: entre aspas logo depois ou logo antes dela, ou depois de
    "in verbis:"."""
    aspas = [(m.start(), m.end()) for m in _ASPAS.finditer(t.baixo) if m[0].count(" ") >= PALAVRAS_CITADO - 1]
    inicios = [a for a, _ in aspas]
    citados: dict[int, tuple[str, int]] = {}
    usadas: set[int] = set()
    textos: dict[int, str] = {}                            # os trinta artigos de "arts. 1º a 30: “…”" dividem o mesmo texto

    def texto(ini: int, fim: int) -> tuple[str, int]:
        if ini not in textos:
            textos[ini] = _original(t, ini, fim)
        return textos[ini], ini

    for i, x in enumerate(achados):
        proxima = next((y.ini for y in achados[i + 1:i + 40] if y.ini >= x.fim), len(t.baixo))
        k = bisect_right(inicios, x.fim - 1)
        entre = t.baixo[x.fim:inicios[k]] if k < len(aspas) and inicios[k] - x.fim <= 140 else None
        if entre is not None and inicios[k] <= proxima and not re.search(r"[.;] ", entre) and _ANUNCIA.search(entre):
            citados[i] = texto(aspas[k][0] + 1, aspas[k][1] - 1)
            usadas.add(k)
        elif (m := _SEM_ASPAS.search(t.baixo, x.fim, min(x.fim + 120, proxima))) and not re.search(r"[.;] ", t.baixo[x.fim:m.start()]):
            fim = t.baixo.find("\n", m.end())
            citados[i] = texto(m.end(), fim if fim >= 0 else len(t.baixo))
    for i, x in enumerate(achados):
        k = bisect_right(inicios, x.ini) - 1
        if i in citados or k < 0 or k in usadas or not 0 <= x.ini - aspas[k][1] <= 70:
            continue
        if _VOLTA.match(t.baixo[aspas[k][1]:x.ini]) and not (i and achados[i - 1].fim > aspas[k][1]):
            citados[i] = texto(aspas[k][0] + 1, aspas[k][1] - 1)
            usadas.add(k)
    return {i: (citado, onde) for i, (citado, onde) in citados.items() if len(citado.split()) >= PALAVRAS_CITADO}


def _original(t: _Texto, ini: int, fim: int) -> str:
    fim = min(fim, ini + 2 * MAX_CITADO)
    texto = re.sub(r"(?<=\w)[-\u00ad] ?\n ?(?=[a-zà-ÿ])", "", t.original[t.no_original(ini):t.no_original(fim)])
    texto = " ".join(texto.split())
    return texto if len(texto) <= MAX_CITADO else texto[:MAX_CITADO].rpartition(" ")[0]


def reconhecer(leitura: Leitura) -> list[Citacao]:
    fluxo = visivel(leitura)
    t = _Texto(fluxo.texto)
    processos = _processos(t)
    t.apagar([(x.ini, x.fim) for x in processos])
    precedentes = _precedentes(t)
    outros = _sem_sobrepor([*_sumulas(t), *_temas(t), *_orientacoes(t), *_enunciados(t), *_normas(t)])
    precedentes = [x for x in precedentes if not any(y.ini <= x.ini < y.fim for y in _perto(outros, x.ini))]
    com_autos = sorted([*processos, *precedentes], key=lambda x: x.ini)
    _completar_precedentes(t, com_autos, [(x.ini, x.fim) for x in com_autos])
    achados = sorted([*com_autos, *outros], key=lambda x: (x.ini, x.fim))
    citados = _citados(t, achados)
    _dar_tribunal(achados)

    citacoes: dict[str, Citacao] = {}
    lugares_de: dict[str, list] = {}
    for i, x in enumerate(achados):
        ini, fim = t.no_original(x.ini), t.no_original(x.fim)
        atual = citacoes.get(x.chave)
        citado, em = citados.get(i, ("", 0))
        if atual is None:
            citacoes[x.chave] = atual = Citacao(x.tipo, x.chave, x.rotulo, x.dados, recorte(fluxo.texto, ini, fim), [], citado=citado)
        else:
            atual.vezes += 1
            if not atual.citado:
                atual.citado = citado
            elif citado and citado != atual.citado and citado not in (outros := atual.dados.setdefault("outros_citados", [])) and len(outros) < MAX_OUTROS:
                outros.append(citado)
            for campo, valor in x.dados.items():
                if campo == "itens":
                    atual.dados[campo] = list(dict.fromkeys(atual.dados[campo] + valor))
                elif not atual.dados.get(campo):
                    atual.dados[campo] = valor
        if citado:
            atual.lugares_do_citado.setdefault(citado, set()).add(em)
        if atual.vezes <= 50:
            lugares_de.setdefault(x.chave, []).extend(fluxo.em(ini, fim))
    for chave, citacao in citacoes.items():
        citacao.onde = lugares(lugares_de.get(chave, []))
    return list(citacoes.values())


def _perto(achados: list[_Achado], pos: int) -> list[_Achado]:
    i = bisect_right(achados, pos, key=lambda x: x.ini)
    return achados[max(0, i - 4):i]


def _sem_sobrepor(achados: list[_Achado]) -> list[_Achado]:
    """Em cada lugar fica a leitura que começa antes e, no empate, a mais longa. Artigos da mesma lista dividem o mesmo lugar e ficam todos."""
    saida: list[_Achado] = []
    for x in sorted(achados, key=lambda x: (x.ini, -x.fim)):
        if saida and x.ini < saida[-1].fim and (x.ini, x.fim) != (saida[-1].ini, saida[-1].fim):
            continue
        saida.append(x)
    return saida


def _dar_tribunal(achados: list[_Achado]) -> None:
    """"Súmula 7/STJ… a Súmula 7": a menção sem tribunal é a mesma citação quando o documento só fala de uma com esse número. Depois de "Tema 1.046 da
    repercussão geral", "o TST, no Tema 1.046" também é, porque os temas do TST não chegam lá. O Tema 21, que ele tem, pode ser o dele."""
    com_tribunal = [x for x in achados if x.tipo in ("sumula", "tema", "precedente")]
    deduzidos = [x for x in com_tribunal if x.tipo == "tema" and not x.dados.get("dito") and x.dados["tribunal"] not in ("", *_DO_PAIS)
                 and 0 < ultimo_tema(x.dados["tribunal"], x.dados["incidente"]) < x.dados["numero"]]
    _igualar(deduzidos, [x for x in com_tribunal if x.dados.get("dito")])
    incertos = [x for x in com_tribunal if ":?:" in x.chave and not (
        x.tipo == "tema" and x.dados.get("perto") and tem_o_tema(x.dados["perto"], x.dados["incidente"], x.dados["numero"]))]
    _igualar(incertos, [x for x in com_tribunal if ":?:" not in x.chave])


def _igualar(incertos: list[_Achado], certos: list[_Achado]) -> None:
    def sem_tribunal(x: _Achado) -> str:
        tipo, _, resto = x.chave.split(":", 2)
        return f"{tipo}:{resto}"

    modelos: dict[str, dict[str, _Achado]] = {}
    for x in certos:
        modelos.setdefault(sem_tribunal(x), {})[x.chave] = x
    for x in incertos:
        if len(iguais := modelos.get(sem_tribunal(x), {})) == 1:
            modelo = next(iter(iguais.values()))
            x.chave, x.rotulo = modelo.chave, modelo.rotulo
            x.dados = x.dados | {"tribunal": modelo.dados["tribunal"]} | ({"vinculante": modelo.dados["vinculante"]} if x.tipo == "sumula" else {})
