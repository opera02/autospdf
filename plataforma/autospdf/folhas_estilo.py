"""Folhas de estilo → estilo em linha, para a página da web virar PDF (PDF-36, ADR 70).

O conversor do núcleo descarta `<style>` e `<link>` e só respeita `style="…"`. Este módulo lê as folhas, resolve a cascata
(origem, importância, especificidade e ordem) e grava em cada elemento só as propriedades que o conversor entende. É um
leitor de CSS de propósito limitado: o que ele não conhece é ignorado, nunca adivinhado. A folha é dado não confiável: a leitura é
linear, sem expressão regular que volte atrás, e a aplicação tem limite de regras, de comparações e de tempo.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

MAX_CSS = 3_000_000
MAX_REGRAS = 20_000
MAX_DECLARACOES = 200
MAX_PARTES = 12          # compostos num seletor
MAX_VALOR = 300
MAX_VARIAVEIS = 1000     # por elemento, contando as herdadas
PRAZO_S = 6.0
LARGURA_PX = 1000        # largura de tela considerada nas consultas de mídia

# Só o que muda a página impressa e o conversor respeita. Nada que busque recurso: valores com url() são descartados.
PROPRIEDADES = frozenset("""color background-color background font font-size font-weight font-style font-family text-align text-decoration
text-transform text-indent line-height letter-spacing vertical-align white-space list-style-type width height min-width max-width
min-height margin margin-top margin-right margin-bottom margin-left padding padding-top padding-right padding-bottom padding-left border
border-top border-right border-bottom border-left border-color border-width border-style border-collapse border-spacing display float
clear visibility position page-break-before page-break-after page-break-inside break-before break-after flex-direction
grid-template-columns""".split())
_NOME = re.compile(r"[-_a-zA-Z0-9\u0080-\uffff\\]+")
_SIMPLES = frozenset({"first-child", "last-child", "only-child", "root", "empty", "link", "any-link", "first-of-type", "last-of-type"})
# Os textos entre aspas são pulados. A aspa que fecha é opcional: sem ela, cada aspa solta faria reler o resto da folha.
_SINAIS = re.compile(r"""[{};]|"(?:[^"\\\n]|\\.)*+"?|'(?:[^'\\\n]|\\.)*+'?""")
_NUMERO = re.compile(r"(-?(?:\d{1,9}+(?:\.\d{0,9}+)?|\.\d{1,9}+))(rem|em|vw|vh|ch|px|pt)")
_IMPORTACAO = re.compile(r"""@import\s*+(?:url\(\s*+)?["']?([^"'()\s]{1,2000}+)["']?\s*+\)?\s*+(.{0,200})""", re.I | re.S)
_FUNCAO = re.compile(r"(?<![-\w])([-\w]*+)\(")
# Lista fechada: url(), image-set(), src() e o que mais vier a buscar recurso ficam de fora.
FUNCOES = frozenset("var calc rgb rgba hsl hsla hwb lab lch oklab oklch repeat minmax fit-content linear-gradient radial-gradient".split())


@dataclass(slots=True)
class Composto:
    tag: str = ""
    id: str = ""
    classes: tuple[str, ...] = ()
    atributos: tuple[tuple[str, str, str], ...] = ()
    pseudos: tuple[tuple[str, object], ...] = ()
    ligacao: str = ""    # como se liga ao composto da esquerda: "" (primeiro), " ", ">", "+", "~"


@dataclass(slots=True)
class Regra:
    partes: tuple[Composto, ...]
    peso: tuple[int, int, int]
    ordem: int
    declaracoes: dict = field(default_factory=dict)


# ------------------------------------------------------------------ leitura
def _sem_comentarios(css: str) -> str:
    partes, i = [], 0
    while (a := css.find("/*", i)) >= 0:
        partes.append(css[i:a])
        f = css.find("*/", a + 2)
        if f < 0:
            return "".join(partes)
        i = f + 2
    return "".join([*partes, css[i:]])


def importacoes(css: str) -> list[str]:
    """Endereços dos @import do começo da folha (os únicos que valem), na ordem."""
    css, saida, i = _sem_comentarios(css[:MAX_CSS]), [], 0
    while len(saida) < 20:
        while i < len(css) and css[i].isspace():
            i += 1
        if css[i:i + 8].lower() not in ("@import ", "@import\"", "@import'", "@charset"):
            break
        f = css.find(";", i)
        if f < 0:
            break
        regra, i = css[i:f], f + 1
        if (m := _IMPORTACAO.fullmatch(regra)) and midia_vale(m.group(2)):
            saida.append(m.group(1))
    return saida


def midia_vale(consulta: str) -> bool:
    """A consulta de mídia vale para uma página impressa de LARGURA_PX? Na dúvida, não."""
    consulta = " ".join(consulta.lower().split())
    return not consulta or any(_uma_midia(c.strip()) for c in consulta.split(",")[:20])


def _uma_midia(c: str) -> bool:
    if c.startswith("only "):
        c = c[5:]
    for parte in c.split(" and "):
        parte = parte.strip()
        if parte in ("all", "print", "not screen", ""):
            continue
        m = re.fullmatch(r"\(\s*(min|max)-width\s*:\s*(\d{1,6}(?:\.\d{1,4})?)(px|em|rem)\s*\)", parte)
        if not m:
            return False
        px = float(m.group(2)) * (1 if m.group(3) == "px" else 16)
        if (m.group(1) == "min" and LARGURA_PX < px) or (m.group(1) == "max" and LARGURA_PX > px):
            return False
    return True


def _blocos(css: str):
    """(preâmbulo, corpo) de cada regra que vale, já abrindo os @media/@supports/@layer aceitos. Um passo só pela folha."""
    pilha: list[bool] = []      # um por agrupador aberto: o que está dentro vale?
    inicio, corpo, antes, ponto = 0, -1, "", -1
    for m in _SINAIS.finditer(css):
        ch, i = css[m.start()], m.start()
        if ch in "\"'":
            continue
        vale = not pilha or pilha[-1]
        if corpo >= 0:                          # dentro de uma regra
            if ch == ";":
                ponto = i
            elif ch == "}":
                if vale:
                    yield antes, css[corpo:i]
                corpo, inicio = -1, i + 1
            else:                               # regra aninhada: valem só as declarações que vieram antes dela
                if vale and ponto > corpo:
                    yield antes, css[corpo:ponto]
                pilha.append(False)
                corpo = i + 1
        elif ch == ";":
            inicio = i + 1
        elif ch == "}":
            if pilha:
                pilha.pop()
            inicio = i + 1
        else:
            antes = css[inicio:i].strip()
            if antes.startswith("@"):
                nome = re.match(r"@([-a-z]{0,30})", antes, re.I).group(1).lower()
                pilha.append(vale and (nome in ("layer", "supports") or (nome == "media" and midia_vale(antes[6:2000]))))
                inicio = i + 1
            else:
                corpo, ponto = i + 1, -1


def _so_aparencia(valor: str) -> bool:
    """O valor só descreve aparência? Nada de endereço, escape ou função fora da lista."""
    valor = valor.lower()
    return not any(x in valor for x in ("javascript", "@", "\\", "<", ">", "{", '"&')) and all(f in FUNCOES for f in _FUNCAO.findall(valor))


def _declaracoes(corpo: str) -> dict[str, tuple[str, bool]]:
    saida: dict[str, tuple[str, bool]] = {}
    for d in corpo[:200_000].split(";")[:MAX_DECLARACOES]:
        nome, dois, valor = d.partition(":")
        nome, valor = nome.strip().lower(), valor.strip()
        importante = valor[-10:].lower() == "!important"
        if importante:
            valor = valor[:-10].strip()
        if not dois or not valor or len(valor) > MAX_VALOR or not (nome.startswith("--") or nome in PROPRIEDADES):
            continue
        if not _so_aparencia(valor):
            continue
        if nome not in saida or importante or not saida[nome][1]:
            saida.pop(nome, None)
            saida[nome] = (valor, importante)
    return saida


def _seletor(texto: str) -> tuple[Composto, ...] | None:
    """Os compostos do seletor, da esquerda para a direita; None se tiver algo que este leitor não conhece."""
    partes: list[Composto] = []
    i, n, ligacao = 0, len(texto), ""
    if n > 400:
        return None
    while i < n:
        c, i = _composto(texto, i, True)
        if c is None or len(partes) >= MAX_PARTES:
            return None
        c.ligacao = ligacao
        partes.append(c)
        j = i
        while j < n and texto[j].isspace():
            j += 1
        if j >= n:
            break
        if texto[j] in ">+~":
            ligacao, i = texto[j], j + 1
            while i < n and texto[i].isspace():
                i += 1
            if i >= n:
                return None
        elif j > i:
            ligacao, i = " ", j
        else:
            return None
    return tuple(partes) or None


def _composto(t: str, i: int, com_not: bool) -> tuple[Composto | None, int]:
    c, classes, atributos, pseudos, inicio, n = Composto(), [], [], [], i, len(t)
    if i < n and t[i] == "*":
        i += 1
    elif m := _NOME.match(t, i):
        c.tag, i = m.group().lower(), m.end()
    while i < n and t[i] in "#.[:":
        ch = t[i]
        if ch in "#.":
            m = _NOME.match(t, i + 1)
            if not m:
                return None, i
            nome = m.group().replace("\\", "")
            if ch == "#":
                c.id = nome
            else:
                classes.append(nome)
            i = m.end()
        elif ch == "[":
            f = t.find("]", i)
            m = re.fullmatch(r"""\s*([-\w]{1,60})\s*(?:([~|^$*]?=)\s*["']?([^"']{0,200}?)["']?\s*)?""", t[i + 1:f]) if f > 0 else None
            if not m:
                return None, i
            atributos.append((m.group(1).lower(), m.group(2) or "", m.group(3) or ""))
            i = f + 1
        else:
            m = _NOME.match(t, i + 1)
            nome = m.group().lower() if m else ""
            if nome in _SIMPLES:
                pseudos.append((nome, None))
                i = m.end()
            elif nome == "not" and com_not and t[m.end():m.end() + 1] == "(":
                dentro, j = _composto(t, m.end() + 1, False)
                if dentro is None or t[j:j + 1] != ")":
                    return None, i
                pseudos.append(("not", dentro))
                i = j + 1
            else:                        # :hover, ::before, :nth-child()… não valem no papel ou não são conhecidos
                return None, i
    if i == inicio:
        return None, i
    c.classes, c.atributos, c.pseudos = tuple(classes), tuple(atributos), tuple(pseudos)
    return c, i


def _peso(c: Composto) -> tuple[int, int, int]:
    a, b, d = int(bool(c.id)), len(c.classes) + len(c.atributos), int(bool(c.tag))
    for nome, dentro in c.pseudos:
        if nome == "not":
            x = _peso(dentro)
            a, b, d = a + x[0], b + x[1], d + x[2]
        else:
            b += 1
    return a, b, d


# ------------------------------------------------------------------ comparação
def _irmaos(e, anterior: bool):
    x = e.getprevious() if anterior else e.getnext()
    while x is not None and not isinstance(x.tag, str):
        x = x.getprevious() if anterior else x.getnext()
    return x


def _mesmo_tipo(e, anterior: bool) -> bool:
    x = _irmaos(e, anterior)
    while x is not None:
        if x.tag == e.tag:
            return True
        x = _irmaos(x, anterior)
    return False


def _casa(c: Composto, e, classes: frozenset) -> bool:
    if (c.tag and c.tag != e.tag) or (c.id and c.id != e.get("id")) or not all(x in classes for x in c.classes):
        return False
    for nome, op, valor in c.atributos:
        v = e.get(nome)
        if v is None or (op == "=" and v != valor) or (op == "~=" and valor not in v.split()) or (op == "|=" and v != valor and not v.startswith(valor + "-")) \
                or (op == "^=" and not (valor and v.startswith(valor))) or (op == "$=" and not (valor and v.endswith(valor))) or (op == "*=" and not (valor and valor in v)):
            return False
    for nome, dentro in c.pseudos:
        ok = (not _casa(dentro, e, classes)) if nome == "not" else e.getparent() is None if nome == "root" \
            else (e.tag == "a" and e.get("href") is not None) if nome in ("link", "any-link") else (len(e) == 0 and not (e.text or "").strip()) if nome == "empty" \
            else not _mesmo_tipo(e, True) if nome == "first-of-type" else not _mesmo_tipo(e, False) if nome == "last-of-type" \
            else (nome == "last-child" or _irmaos(e, True) is None) and (nome == "first-child" or _irmaos(e, False) is None)
        if not ok:
            return False
    return True


class _Tempo(Exception):
    pass


class _Aplicador:
    def __init__(self, prazo: float) -> None:
        self.fim, self.contas, self.classes = time.monotonic() + prazo, 0, {}

    def _de(self, e) -> frozenset:
        if (c := self.classes.get(e)) is None:
            c = self.classes[e] = frozenset((e.get("class") or "").split())
        return c

    def casa(self, partes: tuple[Composto, ...], i: int, e) -> bool:
        """partes[i] vale para `e`, e as da esquerda para os parentes dele?"""
        self.contas += 1
        if self.contas % 2000 == 0 and time.monotonic() > self.fim:
            raise _Tempo
        if not _casa(partes[i], e, self._de(e)):
            return False
        if i == 0:
            return True
        lig = partes[i].ligacao
        x = e.getparent() if lig in " >" else _irmaos(e, True)
        while x is not None:
            if self.casa(partes, i - 1, x):
                return True
            if lig in ">+":
                return False
            x = x.getparent() if lig == " " else _irmaos(x, True)
        return False


def _px(valor: str, base: float) -> str:
    """Unidades relativas à tela ou à raiz viram px; o conversor só acerta as absolutas."""
    m = _NUMERO.fullmatch(valor)
    if not m or m.group(2) in ("px", "pt", "em"):
        return valor
    n = float(m.group(1)) * {"rem": 16.0, "vw": LARGURA_PX / 100, "vh": 8.0, "ch": base / 2}[m.group(2)]
    return f"{n:.4g}px"


def _variaveis(valor: str, vars_: dict[str, str], nivel: int = 0) -> str | None:
    while (i := valor.find("var(")) >= 0:
        if nivel >= 20:
            return None
        nivel += 1
        prof, j = 0, i + 3
        while j < len(valor):
            prof += {"(": 1, ")": -1}.get(valor[j], 0)
            if prof == 0:
                break
            j += 1
        if prof:
            return None
        nome, _, reserva = valor[i + 4:j].partition(",")
        novo = vars_.get(nome.strip(), reserva.strip())
        valor = valor[:i] + novo + valor[j + 1:]
        if not novo or len(valor) > MAX_VALOR:
            return None
    return valor


def aplicar(raiz, folhas: list[str], prazo_s: float = PRAZO_S) -> bool:
    """Grava a cascata em `style` de cada elemento de `raiz` (lxml). Devolve False se parou no limite, com o que já deu."""
    regras: list[Regra] = []
    inteiro, sobra = True, MAX_CSS
    aplicador = _Aplicador(prazo_s)
    for folha in folhas:
        inteiro = inteiro and len(folha) <= sobra
        css, sobra = _sem_comentarios(folha[:max(0, sobra)]), max(0, sobra - len(folha))
        for antes, corpo in _blocos(css):
            if len(regras) >= MAX_REGRAS or time.monotonic() > aplicador.fim:
                inteiro = False
                break
            if len(antes) > 20_000 or not (d := _declaracoes(corpo)):
                continue
            for s in antes.split(",")[:200]:
                if partes := _seletor(s.strip()):
                    peso = tuple(map(sum, zip(*(_peso(c) for c in partes))))
                    regras.append(Regra(partes, peso, len(regras), d))
    por_id, por_classe, por_tag, gerais = {}, {}, {}, []
    for r in regras:                          # índice pela parte da direita: cada elemento só é comparado com quem pode valer
        c = r.partes[-1]
        if c.id:
            por_id.setdefault(c.id, []).append(r)
        elif c.classes:
            por_classe.setdefault(c.classes[0], []).append(r)
        elif c.tag:
            por_tag.setdefault(c.tag, []).append(r)
        else:
            gerais.append(r)
    abertos: list[tuple] = []                 # (elemento, variáveis) só dos antecessores: as dos ramos já lidos são soltas
    for e in raiz.iter():
        if not isinstance(e.tag, str):
            continue
        pai = e.getparent()
        while abertos and abertos[-1][0] is not pai:
            abertos.pop()
        achadas: list[Regra] = []
        if inteiro:
            try:
                for r in (*gerais, *por_tag.get(e.tag, ()), *por_id.get(e.get("id") or "", ()), *(r for c in aplicador._de(e) for r in por_classe.get(c, ()))):
                    if aplicador.casa(r.partes, len(r.partes) - 1, e):
                        achadas.append(r)
            except _Tempo:
                inteiro = False
        em_linha = _declaracoes(e.get("style") or "")
        achadas.sort(key=lambda r: (r.peso, r.ordem))
        final: dict[str, str] = {}
        for importante in (False, True):
            for d in [*(r.declaracoes for r in achadas), em_linha]:
                for nome, (valor, imp) in d.items():
                    if imp == importante:
                        final.pop(nome, None)
                        final[nome] = valor
        vars_e = abertos[-1][1] if abertos else {}
        if proprias := {k: v for k, v in final.items() if k.startswith("--")}:
            vars_e = {**vars_e, **proprias}
            if len(vars_e) > MAX_VARIAVEIS:       # ficam as últimas: as mais específicas
                vars_e = dict(list(vars_e.items())[-MAX_VARIAVEIS:])
        abertos.append((e, vars_e))
        saida = []
        for nome, valor in final.items():
            if nome.startswith("--"):
                continue
            v = _variaveis(valor, vars_e)
            if v and "calc(" not in v and _so_aparencia(v):      # de novo: a troca das variáveis pode ter montado outro valor
                saida.append(f"{nome}:{' '.join(_px(x, 16.0) for x in v.split())}")
        if saida:
            e.set("style", ";".join(saida))
        elif "style" in e.attrib:
            del e.attrib["style"]
    return inteiro
