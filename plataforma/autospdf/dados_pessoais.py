"""Dados pessoais brasileiros no texto de um PDF: o que o “Tarjar texto” procura quando a pessoa marca um tipo em vez de digitar os termos.

O núcleo recebe uma lista de expressões regulares e apaga o que elas casam. Duas coisas ele não faz, e ficam aqui: conferir o dígito verificador
(CPF, CNPJ, processo e cartão) e dizer, depois, o que sobrou legível. Por isso cada tipo tem duas formas de procurar:

- com a pontuação própria (123.456.789-09) vai a expressão do formato, menos os números que o dígito ou a palavra de antes mostrou não serem daquele
  tipo. Se o nosso leitor não enxergar um deles, o núcleo ainda o encontra;
- sem pontuação ou espaçado, qualquer sequência serviria: vão só os números que passaram na conferência ou vêm depois da palavra certa (“tel.”, “CEP”).

O núcleo só tarja o texto da página. Carimbo, selo de assinatura e campo preenchido são desenhados por cima dela: os que mostram o que se procura viram
parte da página antes (`fundir`). O que está fora das páginas, como as propriedades e os marcadores, é procurado no resultado e avisado (`fora_do_texto`).

As expressões são lidas por três motores (o do núcleo, o do Java dele e o do Python) e só têm repetição com limite."""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

from pypdf import PageObject
from pypdf.generic import ArrayObject, ByteStringObject, DictionaryObject, NameObject, StreamObject, TextStringObject

from . import ferramentas_pdf, layout, metadados, ocr_blocos, protecao

MAX_TERMO = 4096   # o núcleo descarta calado o termo maior que isso
_CABE = 4000
MAX_TERMOS = 1_000_000   # letras de todas as expressões de um pedido
MAX_NOTAS = 50_000
MAX_OBJETOS = 200_000   # partes do arquivo, fora das páginas, em que se procura o que sobrou
PRAZO_FORA_S = 60

_LINHA = " \t\u00a0\u2009\u202f"   # espaços que não quebram a linha
_ESP = "\\s\u00a0\u2009\u202f"
_HIF = "\\-\u2010-\u2014\u2212\u00ad"
_E = f"[{_ESP}]{{0,3}}"   # a quebra de linha do núcleo são dois caracteres
_H = f"{_E}[{_HIF}]{_E}"
_P = f"{_E}\\.{_E}"
_SOLTO = f"(?:[{_LINHA}]{{0,2}}[.,/{_HIF}]{_E}|[{_LINHA}]{{0,2}})"   # só muda de linha junto da pontuação: numa tabela, a linha de baixo é outro número
_ENTRE = f"[{_ESP}.,/{_HIF}]{{0,4}}"
_FIM = "(?![0-9])"
_INICIO = "(?<![0-9])"
_ISOLADO = "(?<![0-9])(?<![0-9][.,/\\-])"   # nem no meio de um número maior, escrito com pontos ou barras
_ACABA = "(?![0-9])(?![.,/\\-][0-9])"


def _d(n: int) -> str:
    """n algarismos, mesmo com espaço entre eles: o texto de um PDF justificado ou em caixinhas chega assim."""
    return f"[0-9](?:{_E}[0-9]){{{n - 1}}}"


def _digitos(texto: str) -> str:
    return re.sub(r"[^0-9]", "", texto)


def _alfanumericos(texto: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", texto.upper())


# ---------------------------------------------------------------------------- dígitos verificadores
def _modulo_11(valores: list[int], maior_peso: int) -> int:
    soma = sum(v * (2 + i % (maior_peso - 1)) for i, v in enumerate(reversed(valores)))
    return 0 if soma % 11 < 2 else 11 - soma % 11


def cpf_valido(texto: str) -> bool:
    n = [int(c) for c in _digitos(texto)]
    return len(n) == 11 and len(set(n)) > 1 and all(_modulo_11(n[:k], 12) == n[k] for k in (9, 10))


def cnpj_valido(texto: str) -> bool:
    """Numérico ou alfanumérico (Instrução Normativa RFB 2.229/2024): cada caractere vale o código dele menos 48."""
    t = _alfanumericos(texto)
    if len(t) != 14 or not t[12:].isdigit() or len(set(t)) == 1:
        return False
    n = [ord(c) - 48 for c in t]
    return all(_modulo_11(n[:k], 9) == n[k] for k in (12, 13))


def processo_valido(texto: str) -> bool:
    """Número único (Resolução CNJ 65/2008). Os zeros da frente às vezes são omitidos."""
    d = _digitos(texto).zfill(20)
    return len(d) == 20 and d[13] != "0" and 1900 <= int(d[9:13]) <= 2100 and int(d[:7] + d[9:] + d[7:9]) % 97 == 1


def cartao_valido(texto: str) -> bool:
    d = _digitos(texto)
    if not re.fullmatch(r"(?:3[47][0-9]{13}|(?:4|5[0-9]|2[2-7]|6)[0-9]{14,15})", d) or len(d) not in (15, 16) or len(set(d)) == 1:
        return False
    return sum(int(c) if i % 2 == 0 else sum(divmod(2 * int(c), 10)) for i, c in enumerate(reversed(d))) % 10 == 0


# ---------------------------------------------------------------------------- tipos
@dataclass(frozen=True)
class Tipo:
    um: str
    varios: str
    formatos: tuple[str, ...]   # basta casar, ou casar e ter o dígito certo
    soltos: tuple[str, ...] = ()   # só com a conferência
    valido: Callable[[str], bool] | None = None
    formato_basta: bool = False   # não há dígito a conferir no que tem o formato; `valido` só separa os outros
    rotulados: tuple[str, ...] = ()   # só com `rotulo` logo antes, ou em seguida a outro do mesmo tipo
    rotulo: str = ""
    duvidosos: int = 0   # quantos dos `rotulados`, a partir do primeiro, são avisados quando falta o rótulo
    nao_e: str = ""   # palavra que, logo antes de um número, mostra que ele é outra coisa
    perto: str = ""   # o nome do dado na mesma frase, mesmo com palavras no meio: vence `nao_e` no número que tem o formato inteiro


_DDD = "(?:1[1-9]|2[12478]|3[1-578]|4[1-9]|5[1345]|6[1-9]|7[134579]|8[1-9]|9[1-9])"
_CELULAR = f"9[{_LINHA}.\\-]?[0-9]{{4}}"   # também 90000: nenhuma linha começa assim, e é o que se usa em modelo e exemplo
_SEM_LETRA = "(?<![A-Za-zÀ-ÖØ-öø-ÿ])"
_ROTULO_TELEFONE = (f"{_SEM_LETRA}(?:tels?|telefs?|telefones?|fones?|fax|cels?|celular(?:es)?|whats(?:app)?|zap|contatos?|recados?|ligar|ligue)"
                    "(?![A-Za-zÀ-ÖØ-öø-ÿ])[^0-9]{0,30}$")
_OUTRA_COISA = (f"{_SEM_LETRA}(?:fls?|folhas?|p[áa]gs?|p[áa]ginas?|(?<!\\.)pp?|protocolo|notas?|nf-?e?|atos?|arts?|artigos?|leis?|itens|item|docs?|documentos?|eventos?|ids?|conta"
                "|c/c|ag[êe]ncia|matr[íi]cula|processo|autos|contrato|pedido|boleto|rg|oab|inscri[çc][ãa]o|registro|s[ée]rie|c[óo]digo)"
                "\\.?\\s{0,3}(?:n[º°o.]{0,2}|sob|de)?\\s{0,3}[:\\-\u2013]?\\s{0,3}$|R\\$\\s{0,3}$")
_ANOS = f"(?!(?:19|20)[0-9]{{2}}{_E}[{_HIF}]?{_E}(?:19|20)[0-9]{{2}})"   # 2023-2024
_LETRA = "A-Za-zÀ-ÖØ-öø-ÿ0-9"
_FINAIS = "(?:com|org|gov|net|edu|jus|adv|leg|mil|mp|def|ind|eco|art|br|pt|io)"

TIPOS: dict[str, Tipo] = {
    "processo": Tipo("número de processo", "números de processo",
                     (f"{_INICIO}(?:{_d(7)}|[0-9]{{1,6}}){_H}{_d(2)}{_P}{_d(4)}{_P}[0-9]{_P}{_d(2)}{_P}{_d(4)}{_FIM}",),
                     (f"{_INICIO}[0-9]{{7}}{_SOLTO}[0-9]{{2}}{_SOLTO}[0-9]{{4}}{_SOLTO}[0-9]{_SOLTO}[0-9]{{2}}{_SOLTO}[0-9]{{4}}{_FIM}",), processo_valido),
    "cnpj": Tipo("CNPJ", "CNPJs",
                 (f"{_INICIO}{_d(2)}{_P}{_d(3)}{_P}{_d(3)}{_E}/{_E}{_d(4)}{_H}{_d(2)}{_FIM}",
                  "(?<![0-9A-Za-z])" + _P.join(("[0-9A-Za-z]{2}", "[0-9A-Za-z]{3}", "[0-9A-Za-z]{3}")) + f"{_E}/{_E}[0-9A-Za-z]{{4}}{_H}[0-9]{{2}}{_FIM}"),
                 (f"{_INICIO}[0-9]{{2}}{_SOLTO}[0-9]{{3}}{_SOLTO}[0-9]{{3}}{_SOLTO}[0-9]{{4}}{_SOLTO}[0-9]{{2}}{_FIM}",
                  f"{_INICIO}(?<![0-9][{_LINHA}])[0-9](?:[{_LINHA}]{{1,3}}[0-9]){{13}}(?![{_LINHA}]?[0-9])"),
                 cnpj_valido,
                 rotulados=(f"(?<![0-9A-Za-z])[0-9A-Z]{{2}}{_SOLTO}[0-9A-Z]{{3}}{_SOLTO}[0-9A-Z]{{3}}{_SOLTO}[0-9A-Z]{{4}}{_SOLTO}[0-9]{{2}}(?![0-9A-Za-z])",),
                 rotulo="cnpj"),
    "cpf": Tipo("CPF", "CPFs", (f"{_INICIO}{_d(3)}{_P}{_d(3)}{_P}{_d(3)}{_H}{_d(2)}{_FIM}",),
                (f"{_INICIO}[0-9]{{3}}{_SOLTO}[0-9]{{3}}{_SOLTO}[0-9]{{3}}{_SOLTO}[0-9]{{2}}{_FIM}",
                 f"{_INICIO}(?<![0-9][{_LINHA}])[0-9](?:[{_LINHA}]{{1,3}}[0-9]){{10}}(?![{_LINHA}]?[0-9])"), cpf_valido),
    # Uma chave de nota fiscal tem onze grupos de quatro: o cartão não pode ter outro grupo colado antes nem depois.
    "cartao": Tipo("número de cartão", "números de cartão", (),
                   (f"{_INICIO}(?<![0-9]{{4}}[ .\\-])[0-9]{{4}}(?:[{_ESP}{_HIF}.]{{0,2}}[0-9]{{4}}){{3}}(?![{_ESP}.\\-]?[0-9]{{4}}(?![0-9])){_FIM}",
                    f"{_INICIO}3[47][0-9]{{2}}[{_ESP}{_HIF}.]{{0,2}}[0-9]{{6}}[{_ESP}{_HIF}.]{{0,2}}[0-9]{{5}}{_FIM}"), cartao_valido),
    "telefone": Tipo("telefone", "telefones", (
        f"{_INICIO}(?:\\+?55{_E})?\\({_E}0?(?:[xX]{{2}})?{_DDD}{_E}\\){_E}{_ANOS}(?:{_CELULAR}|[1-9][0-9]{{3}}){_E}[.{_HIF}]?{_E}[0-9]{{4}}{_ACABA}",
        f"\\+55{_E}\\(?{_DDD}\\)?{_E}(?:{_CELULAR}|[2-9][0-9]{{3}}){_E}[.{_HIF}]?{_E}[0-9]{{4}}{_ACABA}",
        f"{_ISOLADO}0?{_DDD}[{_LINHA}.\\-/]{{1,3}}{_ANOS}(?:{_CELULAR}|[2-9][0-9]{{3}}){_H}[0-9]{{4}}{_ACABA}",
        f"{_ISOLADO}0?{_DDD}9[0-9]{{4}}{_H}[0-9]{{4}}{_ACABA}",
        f"{_ISOLADO}0?{_DDD}[{_LINHA}.\\-]{{1,2}}9[{_LINHA}.]?[0-9]{{4}}[{_LINHA}.]{{1,2}}[0-9]{{4}}{_ACABA}",
        f"(?<![A-Za-z]){_ISOLADO}9[{_LINHA}.\\-]?[0-9]{{4}}[{_HIF}]{_E}[0-9]{{4}}{_ACABA}",
        f"{_ISOLADO}0[358]00[{_LINHA}.\\-]{{0,2}}[0-9]{{3}}[{_LINHA}.\\-]{{0,2}}[0-9]{{4}}{_ACABA}"),
        (f"{_ISOLADO}(?:55)?{_DDD}9[0-9]{{8}}{_ACABA}",), lambda t: not cpf_valido(t) and len(set(t[-8:])) > 1, formato_basta=True, rotulados=(
        f"(?<![A-Za-z]){_ISOLADO}{_ANOS}[2-9][0-9]{{3}}[{_HIF}]{_E}[0-9]{{4}}{_ACABA}",
        f"{_ISOLADO}0?{_DDD}[{_LINHA}.\\-/]{{1,3}}{_ANOS}[2-5][0-9]{{3}}[{_LINHA}.]{{1,2}}[0-9]{{4}}{_ACABA}",
        f"{_ISOLADO}(?:0?{_DDD}[{_LINHA}]?)?{_ANOS}(?:{_CELULAR}|[2-9][0-9]{{3}})[{_LINHA}.]?[0-9]{{4}}{_ACABA}"), rotulo=_ROTULO_TELEFONE, duvidosos=2, nao_e=_OUTRA_COISA,
        perto=_ROTULO_TELEFONE),
    "cep": Tipo("CEP", "CEPs", (f"{_ISOLADO}[0-9]{{5}}[{_LINHA}]?[{_HIF}]{_E}[0-9]{{3}}{_ACABA}", f"{_ISOLADO}[0-9]{{2}}\\.[0-9]{{3}}[{_LINHA}]?[{_HIF}]{_E}[0-9]{{3}}{_ACABA}"),
                rotulados=(f"{_ISOLADO}[0-9]{{2}}[{_LINHA}.]?[0-9]{{3}}[{_LINHA}.]?[0-9]{{3}}{_ACABA}",),
                rotulo=f"{_SEM_LETRA}c\\.?\\s?e\\.?\\s?p\\.?[\\s:nºo°.\\-\u2013]{{0,8}}$", nao_e=_OUTRA_COISA,
                perto=f"{_SEM_LETRA}c\\.?\\s?e\\.?\\s?p\\.?(?![A-Za-zÀ-ÖØ-öø-ÿ])[^0-9]{{0,30}}$"),
    "email": Tipo("e-mail", "e-mails", (
        f"(?<![{_LETRA}._%+\\-])(?:[{_LETRA}._%+\\-]{{1,40}}[\\-_][\\r\\n]{{1,2}})?[{_LETRA}._%+\\-]{{1,64}}(?:[\\r\\n]{{1,2}})?@{_E}"
        f"[{_LETRA}\\-]{{1,63}}(?:\\.[{_LETRA}\\-]{{1,63}}){{0,5}}(?:\\.[\\r\\n]{{1,2}}{_FINAIS}(?![{_LETRA}])(?:\\.[{_LETRA}\\-]{{1,63}}){{0,2}}|\\.[{_LETRA}\\-]{{1,63}})",)),
}
OPCOES = (("cpf", "CPF"), ("cnpj", "CNPJ"), ("email", "E-mail"), ("telefone", "Telefone"), ("processo", "Número de processo (CNJ)"), ("cep", "CEP"),
          ("cartao", "Cartão de crédito ou débito"))


FORMATO, SOLTO, ROTULADO = range(3)
DIGITO, DUVIDA, RECUSADO, OUTRO = "digito", "duvida", "recusado", "outro"   # por que o número não foi tomado pelo dado; de OUTRO não se avisa
_JUNTO = 45   # letras antes do número em que se procura o rótulo
_EM_SEGUIDA = re.compile(r"[\s,;/|]{0,3}(?:e|ou)?[\s,;/|]{0,3}")


def _compilar(tipo: Tipo) -> tuple:
    return (tuple([re.compile(x) for x in grupo] for grupo in (tipo.formatos, tipo.soltos, tipo.rotulados)),
            *(re.compile(x, re.I) if x else None for x in (tipo.rotulo, tipo.nao_e, tipo.perto)))


_PRONTOS = {k: _compilar(t) for k, t in TIPOS.items()}


@dataclass
class Achado:
    tipo: str
    inicio: int
    fim: int
    texto: str
    no_formato: bool
    motivo: str = ""


def achar(texto: str, tipos: list[str], fim: float | None = None) -> tuple[list[Achado], list[Achado]]:
    """(os dados, os números com formato de dado que não são ou podem não ser). Um trecho só conta para um tipo, na ordem de `TIPOS`.
    `fim`: até quando procurar, no relógio de time.monotonic()."""
    certos: list[Achado] = []
    errados: list[Achado] = []
    ocupado, vistos, voltas = bytearray(len(texto)), set(), 0

    def livre(i: int, f: int) -> bool:
        return not any(ocupado[i:f])

    for nome, tipo in TIPOS.items():
        if nome not in tipos:
            continue
        grupos, rotulo, nao_e, perto = _PRONTOS[nome]
        suspeitos, fins = [], set()
        for origem, padroes in enumerate(grupos):
            for k, padrao in enumerate(padroes):
                i = 0
                while m := padrao.search(texto, i):
                    voltas += 1
                    if fim is not None and voltas % 256 == 1 and time.monotonic() > fim:
                        raise ferramentas_pdf._extenso("a leitura demorou demais")
                    a, f = m.span()
                    i = max(f, i + 1)
                    if not livre(a, f):
                        continue
                    valor, antes, motivo = m.group(), max(0, a - _JUNTO), None
                    if tipo.valido and not (origem == FORMATO and tipo.formato_basta) and not tipo.valido(valor):
                        motivo = DIGITO if origem == FORMATO else ""
                    elif origem != SOLTO and nao_e and valor[0].isdigit() and nao_e.search(texto, antes, a):
                        nomeado = perto.search(texto, antes, a)
                        if origem != FORMATO or not nomeado:
                            motivo = RECUSADO if nomeado or origem == FORMATO else OUTRO
                    elif origem == ROTULADO and not rotulo.search(texto, antes, a) and not any(
                            b in fins and _EM_SEGUIDA.fullmatch(texto, b, a) for b in range(max(0, a - 8), a)):
                        motivo = DUVIDA if k < tipo.duvidosos else ""
                    if motivo is not None:
                        i = a + 1
                        if motivo:
                            suspeitos.append(Achado(nome, a, f, valor, origem == FORMATO, motivo))
                        continue
                    certos.append(Achado(nome, a, f, valor, origem == FORMATO))
                    ocupado[a:f] = b"\1" * (f - a)
                    fins.add(f)
        ditos = bytearray(len(texto)) if suspeitos else b""
        for s in suspeitos:
            if s.inicio in vistos or not livre(s.inicio, s.fim) or s.motivo == DUVIDA and any(ditos[s.inicio:s.fim]):
                continue
            vistos.add(s.inicio)
            errados.append(s)
            if s.motivo == RECUSADO:   # o fim dele, sozinho, também parece um telefone
                ditos[s.inicio:s.fim] = b"\1" * (s.fim - s.inicio)
    return certos, errados


_PODE_TER = re.compile("[0-9@]")
MAX_TRECHO = 200_000   # letras de um texto fora da página em que se procura termo digitado
MAX_TERMOS_CONTADOS = 300   # numa lista maior que esta, não se diz quais não foram achados


def _junto(texto: str) -> str:
    """Cada acento na própria letra. Há PDF que guarda os dois separados, e na folha é igual."""
    return texto if texto.isascii() else unicodedata.normalize("NFC", texto)


class Procura:
    """O que a pessoa mandou tarjar: os tipos de dado e os termos, estes na forma do Python. `termos`: pela ordem em que foram digitados; None é o que o
    Python não lê e fica só para o núcleo."""

    def __init__(self, tipos: list[str], params: dict | None = None) -> None:
        self.tipos, self.termos, sinais = tipos, [], 0 if (params or {}).get("diferenciar_maiusculas") else re.I
        for t in termos_digitados(params or {}):
            try:
                self.termos.append(re.compile(_junto(t), sinais))
            except re.error:
                self.termos.append(None)
        prontos = [t.pattern for t in self.termos if t]
        try:
            self._algum = re.compile("|".join(f"(?:{t})" for t in prontos), sinais) if prontos else None
        except re.error:   # cada um serve sozinho, e juntos não: “(?i)” só pode vir no começo
            self._algum = None

    def tem_termo(self, texto: str) -> bool:
        texto = _junto(texto)
        return bool(self._algum.search(texto)) if self._algum else any(t and t.search(texto) for t in self.termos)

    def quais(self, texto: str, menos: set[int]) -> set[int]:
        """As posições dos termos que aparecem, fora as que já se sabe."""
        texto = _junto(texto)
        return {i for i, t in enumerate(self.termos) if t and i not in menos and t.search(texto)} if len(self.termos) <= MAX_TERMOS_CONTADOS else set()

    def tem(self, texto: str, fim: float | None = None) -> bool:
        if self.termos and self.tem_termo(texto[:MAX_TRECHO]):
            return True
        return bool(self.tipos and _PODE_TER.search(texto) and achar(texto, self.tipos, fim)[0])


# ---------------------------------------------------------------------------- o que vai ao núcleo
def _flexivel(texto: str) -> str:
    """O mesmo número, com o espaço e a pontuação que o leitor do núcleo enxergar: ele e o nosso separam o texto de jeitos diferentes."""
    return _ENTRE.join(re.findall(r"[0-9A-Za-z]+", texto))


def _alternativas(valores: list[str]) -> list[str]:
    antes, depois = "(?<![0-9A-Za-z])", "(?![0-9A-Za-z])"
    soletra = all(v.isdigit() for v in re.findall(r"[0-9A-Za-z]+", " ".join(valores)))
    if soletra:
        antes, depois = _INICIO, _FIM
    termos, atual, tamanho = [], [], 0
    for v in valores:
        if atual and tamanho + len(v) + 1 > _CABE:
            termos.append(f"{antes}(?:{'|'.join(atual)}){depois}")
            atual, tamanho = [], 0
        atual.append(v)
        tamanho += len(v) + 1
    return termos + ([f"{antes}(?:{'|'.join(atual)}){depois}"] if atual else [])


def expressoes(achados: list[Achado], errados: list[Achado], tipos: list[str]) -> list[str]:
    saida: list[str] = []
    for nome, tipo in TIPOS.items():
        if nome not in tipos:
            continue
        meus = [a for a in achados if a.tipo == nome]
        certos = {_flexivel(a.texto) for a in meus}   # o mesmo número pode ser o dado numa linha e outra coisa em outra
        fora = "|".join(dict.fromkeys(x + "(?![0-9])" for e in errados if e.tipo == nome and e.no_formato and (x := _flexivel(e.texto)) not in certos))
        formatos = [f"(?!{fora}){x}" if fora else x for x in tipo.formatos]
        if any(len(x) > _CABE for x in formatos):   # números errados demais para listar: vão só os certos
            formatos = []
        saida += formatos
        soltos = list(dict.fromkeys(_flexivel(a.texto) for a in meus if not (a.no_formato and formatos)))
        saida += _alternativas([v for v in soltos if not re.search("[A-Za-z]", v)]) + _alternativas([v for v in soltos if re.search("[A-Za-z]", v)])
    if sum(map(len, saida)) > MAX_TERMOS:
        raise ferramentas_pdf.ErroPdf("dados_demais", "Há dados demais neste PDF para tarjar de uma vez. Divida o arquivo e tarje cada parte.")
    return saida or ["(?!)"]   # o núcleo exige um termo; este não casa com nada


def literal(termo: str) -> str:
    """O termo digitado, como expressão: casa o que o núcleo casaria sem ela (lá, um espaço vale por qualquer espaço, inclusive o fim da linha) e também a
    letra com o acento guardado à parte."""
    partes = []
    for c in unicodedata.normalize("NFC", termo):
        d = unicodedata.normalize("NFD", c)
        partes.append(f"(?:{c}|{d})" if d != c else c if re.match(r"[\w\s]", c) or unicodedata.combining(c) else "\\" + c)
    return re.sub(r"\s+", r"\\s+", "".join(partes))


def termos_digitados(params: dict) -> list[str]:
    linhas = [t for linha in (params.get("termos") or "").split("\n") if (t := linha.strip())]
    termos = linhas if params.get("regex") else [literal(t) for t in linhas]
    return [f"\\b{t}\\b" for t in termos] if params.get("palavra_inteira") else termos   # sem agrupar o "|", como faz o núcleo


def problema(params: dict) -> str | None:
    for i, t in enumerate(termos_digitados(params), 1):
        if len(t) > MAX_TERMO:
            return f"“Termos a tarjar”: o {i}º termo é longo demais. Use um trecho menor."
    return None


# ---------------------------------------------------------------------------- leitura e conferência
@dataclass
class Leitura:
    """O que cada página tem, no texto e nos carimbos, selos e campos sobre ela. `cegas`: as páginas em que há desenho e nenhum texto; `quase`: a página
    é uma imagem com pouco texto em volta; `ilegiveis`: há letras que a fonte desenha e não diz quais são."""
    tipos: list[str]
    certos: list[list[Achado]] = field(default_factory=list)
    errados: list[list[Achado]] = field(default_factory=list)
    cegas: list[int] = field(default_factory=list)
    quase: list[int] = field(default_factory=list)
    ilegiveis: list[int] = field(default_factory=list)
    letras: list[int] = field(default_factory=list)   # quantas letras e algarismos cada página tem
    achados: set[int] = field(default_factory=set)   # as posições dos termos digitados que aparecem em algum lugar
    com_termo: list[int] = field(default_factory=list)   # as páginas em que aparece algum

    def termos(self, paginas: list[int] | None) -> list[str]:
        ns = paginas or range(1, len(self.certos) + 1)
        return expressoes([a for n in ns for a in self.certos[n - 1]], [a for n in ns for a in self.errados[n - 1]], self.tipos)

    def quantos(self, tipo: str) -> int:
        return sum(a.tipo == tipo for pagina in self.certos for a in pagina)

    def paginas(self, *tipos: str) -> list[int]:
        return [n for n, pagina in enumerate(self.certos, 1) if any(a.tipo in tipos for a in pagina)]


def mudaram(antes: Leitura, depois: Leitura) -> list[int]:
    return [n for n, (a, d) in enumerate(zip(antes.letras, depois.letras), 1) if d < a]


PRAZO_AVISO_S = 180
POUCO_TEXTO, IMAGEM_CHEIA = 600, 1_000_000   # letras de um rodapé de assinatura eletrônica; pontos de uma folha digitalizada a 100 DPI
# O nome do desenho no lugar da letra (/g12), um código de controle ou de uso privado. As marcas do Word (Symbol, F0xx) são de uso privado e não contam.
_NAO_E_LETRA = re.compile("/[A-Za-z]{1,8}[0-9]{1,5}(?![0-9A-Za-z])|[\x00-\x08\x0e-\x1f\x7f-\x9f\ufffd\ue000-\uefff\uf100-\uf8ff]")
_BASTAM = 8   # algarismos de um CEP


def ler(pdf: bytes, tipos: list[str], prazo_s: float | None = None, procura: Procura | None = None) -> Leitura:
    """Com `procura`, conta também os termos digitados."""
    textos, r = ferramentas_pdf.Textos(pdf, prazo_s=prazo_s), Leitura(tipos)
    leitor, fim = textos._leitor, time.monotonic() + (prazo_s or ferramentas_pdf.PRAZO_TEXTO_S)
    sobre, digitados = Desenhos(leitor, fim), procura if procura and procura.termos else None
    for i in range(len(textos)):
        texto = textos[i]
        partes = [texto] + ([t for _, t in sobre.da_pagina(leitor.pages[i])] if tipos or digitados else [])
        certos, errados = [], []
        for t in partes:
            mais = achar(t, tipos, fim)
            certos, errados = certos + mais[0], errados + mais[1]
        if digitados and (com := [t for t in partes if digitados.tem_termo(t)]):
            r.com_termo.append(i + 1)
            for t in com:
                r.achados |= digitados.quais(t, r.achados)
        r.certos.append(certos)
        r.errados.append(errados)
        letras = len(texto.strip())
        if sum(1 for _ in zip(range(_BASTAM), _NAO_E_LETRA.finditer(texto))) == _BASTAM:
            r.ilegiveis.append(i + 1)
        r.letras.append(sum(map(str.isalnum, texto)))
        if not letras and ferramentas_pdf.tem_desenho(leitor.pages[i]):
            r.cegas.append(i + 1)
        elif 0 < letras < POUCO_TEXTO and maior_imagem(leitor.pages[i]) >= IMAGEM_CHEIA:
            r.quase.append(i + 1)
    return r


def maior_imagem(pagina, limite: int = 2000) -> int:
    """Os pontos da maior imagem da página; 0 se não há nenhuma."""
    maior, vistos, pilha = 0, 0, [(pagina.get("/Resources"), 0)]
    while pilha and vistos < limite:
        recursos, fundo = pilha.pop()
        for x in ocr_blocos._dic(ocr_blocos._dic(recursos).get("/XObject")).values():
            vistos += 1
            x = ocr_blocos._dic(x)
            try:
                if x.get("/Subtype") == "/Image":
                    maior = max(maior, int(x["/Width"]) * int(x["/Height"]))
                elif fundo < 4:
                    pilha.append((x.get("/Resources"), fundo + 1))
            except (KeyError, TypeError, ValueError):
                continue
    return maior


class Desenhos:
    """O texto dos carimbos, selos de assinatura e campos à vista. Eles têm desenho próprio, que o leitor de páginas não traz."""

    def __init__(self, leitor, fim: float) -> None:
        self._leitor, self._fim, self._notas, self._prontos = leitor, fim, 0, {}

    def da_pagina(self, pagina) -> list[tuple[int, str]]:
        """(posição em /Annots, texto) das que têm algum."""
        lista, saida = pagina.get("/Annots"), []
        lista = lista.get_object() if lista is not None else None
        for j, ref in enumerate(lista if isinstance(lista, ArrayObject) else ()):
            self._notas += 1
            if self._notas > MAX_NOTAS:
                break
            try:
                desenho = layout._aparencia(ref.get_object())
            except Exception:   # anotação sem sentido: nenhum leitor a mostra
                continue
            if desenho is not None and (texto := self._texto(pagina, desenho)).strip():
                saida.append((j, texto))
        return saida

    def escondido(self, pagina, nota: DictionaryObject) -> str:
        """O que está desenhado numa anotação que a tela não mostra: ela continua no arquivo, e pode sair na impressão."""
        try:
            desenho = layout._aparencia(nota, ocultas=True) if ocr_blocos.oculta(nota) else None
        except Exception:
            return ""
        return self._texto(pagina, desenho) if desenho is not None else ""

    def _texto(self, pagina, desenho: StreamObject) -> str:
        ref = desenho.indirect_reference   # o mesmo carimbo costuma estar em todas as páginas
        chave = (ref.idnum, ref.generation) if ref is not None else id(desenho)
        if chave not in self._prontos:
            if time.monotonic() > self._fim:
                raise ferramentas_pdf._extenso("a leitura demorou demais")
            try:
                folha = PageObject(self._leitor)
                formulario = ocr_blocos._dic(self._leitor.trailer["/Root"].get_object().get("/AcroForm"))
                recursos = desenho.get("/Resources") or formulario.get("/DR") or pagina.get("/Resources") or DictionaryObject()
                folha.update({NameObject("/Type"): NameObject("/Page"), NameObject("/Contents"): desenho, NameObject("/Resources"): recursos})
                self._prontos[chave] = ferramentas_pdf.sem_imagens(folha, self._leitor, {}).extract_text() or ""
            except Exception:
                self._prontos[chave] = ""
        return self._prontos[chave]


def fundir(pdf: bytes, procura: Procura) -> tuple[bytes, list[int], bool]:
    """Os carimbos, selos e campos que mostram o que se procura viram parte da página, onde a tarja os alcança. Devolve também as páginas e se uma
    assinatura digital saiu do arquivo junto com o selo dela."""
    leitor = ferramentas_pdf._leitor(pdf)
    fim = time.monotonic() + ferramentas_pdf.PRAZO_TEXTO_S
    sobre, quais = Desenhos(leitor, fim), {}
    for n, p in enumerate(leitor.pages, 1):
        if com := {j for j, t in sobre.da_pagina(p) if procura.tem(t, fim)}:
            quais[n] = com
    if not quais:
        return pdf, [], False
    novo, assinatura = layout.fundir_anotacoes(pdf, quais)
    return novo, sorted(quais), assinatura


NOTAS, MARCADORES, FICHA, FIGURAS, SELO, RESTO = ("em comentário, link ou campo de formulário", "nos marcadores", "nas propriedades do arquivo",
                                                  "na descrição de figuras ou de trechos", "na assinatura digital", "em outra parte do arquivo")
_ONDE = {"/Outlines": MARCADORES, "/Metadata": FICHA, "/StructTreeRoot": FIGURAS, "/AcroForm": NOTAS, "/Perms": SELO, "/DSS": SELO}
_PULA = {"/Pages", "/Annots", "/P", "/Pg", "/Obj", "/Parent", "/Font", "/XObject", "/AP", "/DR", "/EmbeddedFiles", "/OutputIntents", "/ByteRange", "/AF"}


@dataclass
class Fora:
    lugares: list[str] = field(default_factory=list)
    anexos: bool = False
    completo: bool = True   # deu para olhar tudo


def fora_do_texto(pdf: bytes, procura: Procura) -> Fora:
    """Os lugares em que a tarja de texto não chega e onde ainda está o que se procura."""
    leitor, fim, r = ferramentas_pdf._leitor(pdf), time.monotonic() + PRAZO_FORA_S, Fora()
    paginas, achados, notas = [], dict.fromkeys((NOTAS, MARCADORES, FICHA, FIGURAS, SELO, RESTO), False), 0
    sobre, pilha = Desenhos(leitor, fim), []
    try:
        for n, p in enumerate(leitor.pages, 1):
            pilha += [(p.raw_get(k), RESTO) for k in ("/Metadata", "/PieceInfo", "/AA") if k in p]
            for _, a in ocr_blocos._anotacoes(p):
                notas += 1
                if notas > MAX_NOTAS:
                    r.completo = False
                    break
                r.anexos |= a.get("/Subtype") == "/FileAttachment"
                if paginas[-1:] != [n] and any(procura.tem(t, fim) for t in (*_textos_da_nota(a), sobre.escondido(p, a)) if t):
                    paginas.append(n)
                acao = ocr_blocos._dic(a.get("/A"))
                if acao and (acao.get("/S") not in ("/URI", "/GoTo") or "/Next" in acao):   # o endereço já foi visto, e o destino não tem texto
                    pilha.append((a.raw_get("/A"), NOTAS))
                if "/AA" in a:
                    pilha.append((a.raw_get("/AA"), NOTAS))
        raiz, vistos, partes = leitor.trailer["/Root"].get_object(), set(), 0
        pilha += [(raiz.raw_get(k), _ONDE.get(k, RESTO)) for k in raiz if k not in _PULA]
        if "/Info" in leitor.trailer:
            pilha.append((leitor.trailer.raw_get("/Info"), FICHA))
        while pilha:
            valor, onde = pilha.pop()
            ref = getattr(valor, "idnum", None)
            if ref is not None:
                if ref in vistos:
                    continue
                vistos.add(ref)
                valor = valor.get_object()
            partes += 1
            if partes > MAX_OBJETOS or time.monotonic() > fim:
                r.completo = False
                break
            if isinstance(valor, DictionaryObject):
                if valor.get("/Type") in ("/Page", "/Pages"):
                    continue
                if "/ByteRange" in valor:
                    onde = SELO
                if isinstance(valor, StreamObject):   # a ficha XMP, um script, os dados de um formulário XFA, um certificado
                    pilha.append((_dos_bytes(valor.get_data()[:metadados.MAX_XMP]), onde))
                pilha += [(valor.raw_get(k), onde) for k in valor if k not in _PULA]
            elif isinstance(valor, ArrayObject):
                pilha += [(x, onde) for x in valor]
            elif not achados[onde] and not isinstance(valor, NameObject) and (texto := _escrito(valor)) and procura.tem(texto, fim):
                achados[onde] = True
        r.anexos |= bool(leitor.attachments)
    except Exception:   # o leitor não entende essa parte do arquivo: a tarja vale do mesmo jeito
        r.completo = False
    if paginas:
        achados[NOTAS] = True
    r.lugares = [f"{k} ({_paginas(paginas)})" if k == NOTAS and paginas else k for k, v in achados.items() if v]
    return r


def _escrito(valor) -> str:
    if isinstance(valor, (ByteStringObject, TextStringObject)) and _CERTIFICADO.match(valor.original_bytes):
        return _dos_bytes(valor.original_bytes)
    return valor.original_bytes.decode("latin-1") if isinstance(valor, ByteStringObject) else str(valor) if isinstance(valor, str) else ""


_CERTIFICADO = re.compile(rb"\x30[\x80-\x84]")   # o começo de uma assinatura ou de um certificado
_TEXTO_DO_CERTIFICADO = re.compile(rb"[\x04\x0c\x13\x14\x16](?=(?:\x81)?([\x05-\xff]))")
_DO_TITULAR = re.compile("[0-9]{8}([0-9]{11})[0-9]{26}")   # ICP-Brasil: nascimento, CPF, NIS e identidade, tudo emendado


def _dos_bytes(dados: bytes) -> str:
    """Num certificado, os textos que ele guarda (“NOME:CPF”), um por linha: nos bytes, o que vem logo depois de cada um pode parecer mais um algarismo."""
    if not _CERTIFICADO.match(dados):
        return metadados.como_texto(dados)
    linhas = []
    for m in _TEXTO_DO_CERTIFICADO.finditer(dados):
        inicio = m.end(1)
        texto = dados[inicio:inicio + m[1][0]].decode("utf-8", "replace")
        if texto.isprintable() and "\ufffd" not in texto:
            linhas.append(texto)
            linhas += _DO_TITULAR.findall(texto)
    return "\n".join(linhas)


def _textos_da_nota(a: DictionaryObject) -> list[str]:
    """O que uma anotação ou um campo guarda, com o autor e o assunto dela. O valor do campo pode estar em qualquer um dos de cima."""
    preso = ocr_blocos._dic(a.get("/FS"))
    saida, dono = [_escrito(ocr_blocos._dic(a.get("/A")).get("/URI")), _escrito(a.get("/Subj")), *(_escrito(preso.get(k)) for k in ("/F", "/UF", "/Desc"))], a
    for _ in range(32):
        for k in ("/T", "/V", "/DV", "/Contents", "/TU", "/RC", "/RV"):
            valor = ocr_blocos._cru(dono, k)
            valor = valor.get_object() if valor is not None else None
            for v in valor if isinstance(valor, ArrayObject) else (valor,):
                saida.append(_dos_bytes(v.get_data()[:metadados.MAX_XMP]) if isinstance(v, StreamObject) else _escrito(v))
        dono = ocr_blocos._dic(dono.get("/Parent"))
        if not dono:
            break
    return [x for x in saida if x]


# ---------------------------------------------------------------------------- o que dizer à pessoa
def _paginas(ns: list[int]) -> str:
    return f"{'página' if len(ns) == 1 else 'páginas'} {protecao.por_extenso(ns)}"


def _quantos(n: int, nome: str) -> str:
    return f"{n} {TIPOS[nome].um if n == 1 else TIPOS[nome].varios}" if n else f"nenhum {TIPOS[nome].um}"


def _lista(partes: list[str]) -> str:
    return partes[0] if len(partes) == 1 else ", ".join(partes[:-1]) + " e " + partes[-1]


def aviso_sem_texto(r: Leitura) -> list[str]:
    avisos = []
    if r.cegas:
        avisos.append(f"Nada foi tarjado {'na' if len(r.cegas) == 1 else 'nas'} {_paginas(r.cegas)}: não há texto pesquisável ali, só imagem ou desenho. "
                      "Faça o OCR antes ou cubra com “Tarjar áreas”.")
    if r.quase:
        avisos.append(f"{'A' if len(r.quase) == 1 else 'As'} {_paginas(r.quase)} {'parece digitalizada' if len(r.quase) == 1 else 'parecem digitalizadas'}, com pouco "
                      "texto pesquisável. O que está dentro da imagem não foi tarjado. Confira ou cubra com “Tarjar áreas”.")
    if r.ilegiveis:
        avisos.append(f"{'Na' if len(r.ilegiveis) == 1 else 'Nas'} {_paginas(r.ilegiveis)} há texto que nenhum programa consegue ler: a fonte o desenha e não diz que "
                      "letras são. Ali pode haver dado sem tarja. Confira e cubra com “Tarjar áreas”.")
    return avisos


def aviso_fora(resultado: bytes, procura: Procura) -> tuple[list[str], list[str]]:
    """(avisos, observações) sobre o que está fora do texto das páginas."""
    fora = fora_do_texto(resultado, procura)
    avisos = [f"O que você mandou tarjar ainda está {_lista(fora.lugares)}, onde a tarja de texto não chega. Limpe essas partes antes de enviar, ou repita com "
              "“Converter páginas em imagem após tarjar” marcado: aí só as páginas vão para o resultado."] if fora.lugares else []
    observacoes = ["Os anexos do PDF não foram examinados."] if fora.anexos else []
    if not fora.completo:
        observacoes.append("Não foi possível examinar todas as partes do arquivo que ficam fora das páginas, como comentários e propriedades.")
    return avisos, observacoes


MAX_ORDINAIS = 10


def _sobre_os_termos(antes: Leitura, depois: Leitura, procura: Procura, outras: list[int]) -> tuple[str, list[str], list[str]]:
    """(o que foi feito, avisos, observações) dos termos digitados. O termo não aparece: diz-se a posição dele na lista. `outras`: páginas em que o núcleo
    tarjou o que o nosso leitor não enxerga."""
    feitas = sorted({n for n in antes.com_termo if n not in depois.com_termo} | set(() if antes.tipos else outras))
    faz = f"Tarja por termo: {_paginas(feitas) if feitas else 'nenhuma página'}."
    avisos, observacoes, total = [], [], len(procura.termos)
    if depois.com_termo:
        avisos.append(f"{'Na' if len(depois.com_termo) == 1 else 'Nas'} {_paginas(depois.com_termo)} continua legível o que você digitou. Cubra com “Tarjar áreas” antes de enviar.")
    faltam = [i for i, t in enumerate(procura.termos) if t and i not in antes.achados] if total <= MAX_TERMOS_CONTADOS and not outras else []
    if faltam and len(faltam) == total:
        faz = "Nenhum termo digitado está no texto das páginas." if antes.tipos else "Nada foi tarjado: o que você digitou não está no texto das páginas."
        observacoes.append("Confira a grafia do que você digitou: acento faz diferença.")
    elif faltam:
        mais = [f"mais {len(faltam) - MAX_ORDINAIS}"] if len(faltam) > MAX_ORDINAIS else []
        observacoes.append(f"Não achamos no texto das páginas {_lista([f'o {i + 1}º' for i in faltam[:MAX_ORDINAIS]] + mais)} termo da sua lista. Confira a grafia: acento faz diferença.")
    return faz, avisos, observacoes


def conferencia(antes: Leitura, depois: Leitura, resultado: bytes, procura: Procura) -> dict:
    tipos = [t for t, _ in OPCOES if t in antes.tipos]
    outras = [n for n in mudaram(antes, depois) if not antes.certos[n - 1] and n not in antes.com_termo]   # o núcleo lê o texto em outra ordem
    resumo, avisos, observacoes = [], [], []
    if tipos:
        resumo.append(f"Tarja por tipo: {_lista([_quantos(max(0, antes.quantos(t) - depois.quantos(t)), t) for t in tipos])}.")
        if outras:
            observacoes.append(f"{'Na' if len(outras) == 1 else 'Nas'} {_paginas(outras)} também houve tarja, em trechos que a contagem acima não inclui. Confira.")
    for t in tipos:
        if n := depois.quantos(t):
            avisos.append(f"{'Continua legível' if n == 1 else 'Continuam legíveis'} no resultado {_quantos(n, t)} ({_paginas(depois.paginas(t))}). "
                          "Cubra com “Tarjar áreas” antes de enviar.")
    if procura.termos:
        faz, sobrou, nota = _sobre_os_termos(antes, depois, procura, outras)
        resumo, avisos, observacoes = [*resumo, faz], avisos + sobrou, observacoes + nota
    avisos += aviso_sem_texto(antes)
    for t in tipos:
        certos = {_digitos(a.texto) for pagina in antes.certos for a in pagina if a.tipo == t}   # o número que é dado noutro lugar foi tarjado nos dois
        if recusados := [n for n, pagina in enumerate(antes.errados, 1) for a in pagina
                         if a.tipo == t and a.motivo == RECUSADO and _digitos(a.texto) not in certos]:
            um = len(recusados) == 1
            avisos.append(f"{len(recusados)} {'número' if um else 'números'} com formato de {TIPOS[t].um} não {'foi tarjado' if um else 'foram tarjados'}, porque a palavra antes "
                          f"{'dele' if um else 'deles'} indica outra coisa, como folha, processo ou contrato ({_paginas(sorted(set(recusados)))}). "
                          f"Se for mesmo {'um' if um else 'o'} {TIPOS[t].um}, tarje pelo termo.")
        if duvidas := [n for n, pagina in enumerate(antes.errados, 1) for a in pagina if a.tipo == t and a.motivo == DUVIDA]:
            um = len(duvidas) == 1
            avisos.append(f"{len(duvidas)} {'número parecido' if um else 'números parecidos'} com {TIPOS[t].um} não {'foi tarjado' if um else 'foram tarjados'}, porque não há "
                          f"uma palavra como “telefone” por perto ({_paginas(sorted(set(duvidas)))}). Se for mesmo um telefone, tarje pelo termo.")
        errados = [(n, a) for n, pagina in enumerate(antes.errados, 1) for a in pagina if a.tipo == t and a.motivo == DIGITO]
        if errados:
            paginas = _paginas(sorted({n for n, _ in errados}))
            avisos.append(f"{len(errados)} {'número' if len(errados) == 1 else 'números'} com formato de {TIPOS[t].um.removeprefix('número de ')} não "
                          f"{'foi tarjado' if len(errados) == 1 else 'foram tarjados'}, porque o dígito verificador não confere ({paginas}). "
                          "Se for um dado com erro de digitação, tarje pelo termo.")
    mais, notas = aviso_fora(resultado, procura)
    return {"estado": "conferida", "leitor": "pypdf", "resumo": " ".join(resumo), "avisos": avisos + mais, "observacoes": observacoes + notas}
