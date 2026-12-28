"""Leitor de PDF da verificação (VER-01, ADR 92): o texto na ordem em que um programa o extrai e, em cada trecho, por que a pessoa
não o vê.

O `extract_text` do pypdf dá as letras, mas não a cor, o que está pintado por baixo nem o que foi pintado por cima. Aqui o conteúdo da
página é interpretado em três passos: os comandos viram peças de texto e áreas pintadas, na ordem; cada peça é olhada contra os recortes,
as áreas de antes (o fundo) e as de depois (que mudam a cor dela e a do fundo), inteira quando dá, por palavra ou por letra quando só um
pedaço está escondido; e as peças vizinhas com a mesma aparência viram um `Trecho`. O desenho de cada letra é medido uma vez na fonte
(`glifos.py`), que pode ter ali um desenho vazio, minúsculo ou fora do lugar.

As duas perguntas não têm o mesmo peso. Alarme falso cansa: na dúvida sobre a aparência (padrão, degradê, máscara, imagem que não se abre,
função de tinta que não se calcula, recorte em forma de letra, letra que cada programa mostra de um jeito), o texto não é acusado e sai com a
certeza "indeterminada". O que não pôde ser lido, ao contrário, vira sempre um `NaoLido`. Letra grande desenhada por cima não conta como
cobertura, porque o contorno dela não é lido.
"""
from __future__ import annotations

import math
import re
import time
import unicodedata
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from functools import cached_property, lru_cache, partial
from itertools import accumulate, islice
from operator import itemgetter, mul
from statistics import median
from typing import Any

from lxml import etree
from pypdf._cmap import _parse_encoding
from pypdf._codecs.adobe_glyphs import adobe_glyphs
from pypdf.errors import LimitReachedError, PyPdfError
from pypdf.generic import (ArrayObject, ContentStream, DictionaryObject, EncodedStreamObject, IndirectObject, NameObject, NullObject,
                           NumberObject, StreamObject, decode_pdfdocencoding)
from pypdf.generic._font import Font

from ..ferramentas_pdf import (MAX_CONTEUDO_PAGINA, MAX_CONTEUDO_TEXTO, MAX_PAGINAS_TEXTO, ErroPdf, _bytes_de_conteudo, _caixa, _cantos, _conteudos,
                               _extenso, _largar, _leitor, _leitor_direto, _rotacao, so_o_dicionario)
from . import glifos
from .jpeg_cinza import tons
from .modelo import MAX_LETRAS, MOTIVOS, ErroVerificacao, Leitura, NaoLido, Trecho, esconde, letras_demais

MAX_COMANDOS_PAGINA = 5_000_000      # somando os desenhos chamados de novo; o pypdf já para em 2 milhões por fluxo
MAX_NIVEIS = 20                      # desenho dentro de desenho
MAX_PARTES_EXPRESSAO = 200           # da regra que liga e desliga uma camada
MAX_NOS = 500_000                    # da árvore de estrutura, dos marcadores e dos campos
MAX_XML = 5 * 1024 * 1024
MAX_ANEXOS = 5 * 1024 * 1024         # somados
MAX_IMAGEM = 32 * 1024 * 1024        # imagem aberta para ver se é de uma cor só, e o que se guarda das máscaras de um documento
MAX_MASCARA = 2_000_000              # pontos guardados de uma máscara de transparência: numa folha, um a cada meio ponto
MAX_MEMORIA = 600 * 1024 * 1024      # do que se guarda de uma página: 1 KB de desenho repetido mil vezes pede gigabytes; dos trechos, dois terços
FRASE, MEIO_CHEIO = 24, 40             # letras seguidas que já podem ser um recado, e a tinta (de 0 a 255) com que um quadrado pode tapar um pedaço de letra
JANELA, ACOMPANHA = 24, 0.4            # letras seguidas em que a largura tem de acompanhar a da letra lida, e com que correlação
BLOCO = 4_000                          # quantas letras se comparam de cada vez
LETRA_ESTREITA = 150                   # milésimos do corpo: nenhuma fonte de largura fixa tem letra mais estreita
# A largura de cada letra, em milésimos do corpo: a mediana de 327 fontes comuns.
LARGURAS = dict(zip("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    523, 563, 467, 567, 509, 330, 548, 572, 270, 270, 522, 271, 850, 574, 550, 566, 565, 379, 427, 350, 570, 495, 743, 497, 504, 464,
    666, 621, 636, 708, 575, 534, 700, 728, 306, 414, 649, 534, 879, 731, 729, 587, 733, 636, 541, 576, 700, 638, 945, 626, 599, 585)))
MAX_FONTE = 32 * 1024 * 1024           # o arquivo de uma fonte
MIUDA = 0.4                            # a letra com menos que essa parte do tamanho comum: a menor de 324 fontes comuns tem metade dele
DUZIA = 12                             # letras seguidas, se não há espaço, em que se decide se a fonte as desenha
TEMPO_DAS_LETRAS = 0.2                 # a parte do prazo que se gasta vendo o que a fonte desenha
FIO_DA_LETRA = 20.0                    # milésimos do corpo: numa letra riscada, o traço mais fino, que a tela mostra com um ponto
CHAO = 0.35                            # até que altura da linha, em relação ao corpo, começa uma letra: só o expoente (ª, º) e o número (o da nota) começam mais acima
Cores = tuple["Cor | None", ...] | None
Aspecto = tuple[float, Cores]          # de uma letra: a parte do tamanho comum que a fonte desenha, e as cores, se ela tem as suas
COMUM, SEM_DESENHO, DUVIDA = (1.0, None), (0.0, None), (-1.0, None)   # a dúvida: não se sabe se ela aparece
NAO_SE_VE = frozenset(("invisivel", "transparente", "sem_desenho"))   # não importa o que há em volta de uma letra assim
PECA, LETRA, AREA, PONTO, ESTADO, TRECHO, SINAL, CELULA = 2_200, 120, 800, 120, 300, 500, 120, 450   # quantos bytes ocupa, por alto, cada coisa
_COSTUMAM = {c: (math.log(largura), math.log(LARGURAS[c.upper()])) for c, largura in LARGURAS.items()}
FORMATOS_ANEXO = ("docx", "html", "htm", "md", "txt", "json", "csv", "xml")

COBERTURA = 0.85                     # parte da letra que tem de estar escondida
COBERTURA_DE_FIOS = 0.95             # e entre fios: por vãos espalhados pela letra toda ainda se lê; da de cima até esta, é dúvida
CONTRASTE_NADA, CONTRASTE_FRACO = 1.25, 1.6
CORPO_GRANDE, CONTRASTE_GRANDE = 20, 1.1   # letra de marca-d'água se vê com menos contraste
CAIXA_ALTA = 0.66                    # da linha de base ao alto das maiúsculas, em relação ao corpo
FOLGA_PALAVRA = 0.18                 # espaço entre palavras, em relação ao corpo
FIO, HASTE = 0.06, 0.15              # contorno da letra, em relação ao corpo: mais fino não a apaga; mais grosso a cobre toda; no meio, depende da fonte
MESMA_LINHA = 0.35                     # do corpo: mais perto que isso, as letras de duas linhas se misturam
COR_DIFERENTE = 0.4                    # de 0 a 1, num dos três componentes: a letra se lê sobre outra
EMPILHADAS, VIZINHAS, FAIXA = 8, 60, 32   # letras num monte, quantas se comparam com cada uma, e de quantos em quantos pontos se separam as linhas
DENSIDADE = 0.3                      # parte da folha que os traços finos têm de pintar para que possam cobrir uma letra ou lhe servir de fundo
SEQUENCIA = 8                        # letras seguidas repetidas no mesmo lugar para que isso seja negrito falso, se a cópia não vem logo depois
# Onde olhar numa letra (largura, altura): sem repetir linha nem coluna, para uma trama de fios não acertar todos os pontos por acaso.
PONTOS = tuple((0.1 + 0.8 * i / 11, 0.1 + 0.8 * (5 * i % 12) / 11) for i in range(12))
# Com traços finos em volta, mais pontos, sem ordem nenhuma e na altura toda: a trama pode ter o passo de qualquer desenho regular.
MUITOS_PONTOS = tuple((0.1 + 0.8 * (i * i * 0.7548776662 % 1), 0.02 + 0.96 * (i * i * 0.5698402910 % 1)) for i in range(1, 25))
POUCO_TEXTO = 400                    # letras; com uma imagem grande e menos que isso, o que importa está na imagem

_FILTROS = frozenset(("/FlateDecode", "/LZWDecode", "/RunLengthDecode", "/ASCII85Decode", "/ASCIIHexDecode", "/Fl", "/LZW", "/RL", "/A85", "/AHx"))
_JPEG = frozenset(("/DCTDecode", "/DCT"))
_POR_EXTENSO = {"/W": "/Width", "/H": "/Height", "/CS": "/ColorSpace", "/BPC": "/BitsPerComponent", "/F": "/Filter", "/DP": "/DecodeParms", "/D": "/Decode",
                "/IM": "/ImageMask"}   # as chaves da imagem escrita no meio do conteúdo
BRANCO, PRETO = (1.0, 1.0, 1.0), (0.0, 0.0, 0.0)
Cor = tuple[float, float, float]
Tinta = tuple[Cor | None, float, str]      # cor (None: não se sabe), opacidade e modo de mistura
Caixa = tuple[float, float, float, float]
SEM_AREA = (math.inf, math.inf, -math.inf, -math.inf)
SEM_LIMITE = (-math.inf, -math.inf, math.inf, math.inf)
DO_TEXTO = (-1.0, -1.0, -1.0)              # numa letra desenhada por comandos: a cor que não é dela
PERTO = tuple(1_000 * v for v in (-glifos.LONGE, -glifos.LONGE, 1 + glifos.LONGE, 1 + glifos.LONGE))     # e onde ela tem de estar, com mil pontos por corpo
_ARQUIVOS = ("/FontFile", "/FontFile2", "/FontFile3")
_DE_COR = frozenset((b"g", b"G", b"rg", b"RG", b"k", b"K", b"cs", b"CS", b"sc", b"SC", b"scn", b"SCN"))
_ESPACOS = " \t\r\n\f\v\xa0"
_SEPARADORES = b" \t\r\n\f\0/([<"     # do que vem escrito no conteúdo da página
_ERROS_DE_COMANDO = (TypeError, ValueError, IndexError, KeyError, AttributeError, OverflowError, ZeroDivisionError, PyPdfError)


# ------------------------------------------------------------------ contas
def _vezes(m: tuple, n: tuple) -> tuple:
    a, b, c, d, e, f = m
    g, h, i, j, k, l = n
    return a * g + b * i, a * h + b * j, c * g + d * i, c * h + d * j, e * g + f * i + k, e * h + f * j + l


def _pontos_da_caixa(m: tuple, x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    a, b, c, d, e, f = m
    return [(a * x + c * y + e, b * x + d * y + f) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]


def _aplicar(m: tuple, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _envelope(pontos: Iterable[tuple[float, float]]) -> Caixa:
    xs, ys = zip(*pontos)
    return min(xs), min(ys), max(xs), max(ys)


def _cruza(a: Caixa, b: Caixa) -> Caixa:
    return max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])


def _e_retangulo(p: list[tuple[float, float]]) -> bool:
    """Quatro cantos alinhados com a página."""
    if len(p) == 5 and p[0] == p[4]:
        p = p[:4]
    if len(p) != 4:
        return False
    (ax, ay), (bx, by), (cx, cy), (dx, dy) = p
    t = 0.01
    return (abs(ay - by) < t and abs(bx - cx) < t and abs(cy - dy) < t and abs(dx - ax) < t) or \
           (abs(ax - bx) < t and abs(by - cy) < t and abs(cx - dx) < t and abs(dy - ay) < t)


def _como_fio(caixa: Caixa) -> tuple | None:
    """O retângulo fino demais para ser fundo, como o traço que ele parece."""
    x0, y0, x1, y1 = caixa
    largura, altura = x1 - x0, y1 - y0
    if not 0.1 <= min(largura, altura) < 0.5 or max(largura, altura) < 3:
        return None
    if largura > altura:
        return x0, (y0 + y1) / 2, 1.0, 0.0, largura, altura / 2, 0.0, False
    return (x0 + x1) / 2, y0, 0.0, 1.0, altura, largura / 2, 0.0, False


Lado = tuple[float, float, float, float]


class _Quadro:
    """Um quadrado da folha, os lados do contorno que passam por ele e quantas voltas o contorno dá em torno do canto de baixo, à esquerda."""
    __slots__ = ("x", "y", "tamanho", "lados", "voltas", "partes")

    def __init__(self, x: float, y: float, tamanho: float, lados: list[Lado], voltas: int) -> None:
        self.x, self.y, self.tamanho, self.lados, self.voltas = x, y, tamanho, lados, voltas
        self.partes: list[_Quadro] | None = None

    def repartir(self, doc: "_Documento") -> list["_Quadro"]:
        """Em 16 iguais. Da maior parte dos lados basta saber em qual deles está; o que passa de um a outro muda as voltas dos cantos."""
        if self.partes is None:
            x, y, passo = self.x, self.y, self.tamanho / 4
            voltas, lados = [self.voltas] * 16, [[] for _ in range(16)]
            for feitos, lado in enumerate(self.lados):
                if not feitos & 1023:
                    doc.conferir_prazo()
                ax, ay, bx, by = lado
                i, i2, j, j2 = int((ax - x) // passo), int((bx - x) // passo), int((ay - y) // passo), int((by - y) // passo)
                if i == i2 and j == j2 and 0 <= i < 4 and 0 <= j < 4:
                    lados[4 * j + i].append(lado)
                    continue
                if (ax <= x) != (bx <= x):       # subindo pela esquerda até a linha de cada canto…
                    corta = (ay + (x - ax) * (by - ay) / (bx - ax) - y) / passo
                    for n in range(4 * max(1, math.ceil(corta)), 16) if 0 < corta < 4 else ():
                        voltas[n] += 1 if bx > ax else -1
                de, ate = max(0, min(j, j2)), min(3, max(j, j2))
                esquerda, direita = max(0, min(i, i2)), min(3, max(i, i2))
                for n in range(de, ate + 1):
                    baixo = y + n * passo
                    if (ay <= baixo) != (by <= baixo):       # …e andando por ela para a direita
                        corta = (ax + (baixo - ay) * (bx - ax) / (by - ay) - x) / passo
                        for k in range(max(1, math.ceil(corta)), 4) if 0 < corta < 4 else ():
                            voltas[4 * n + k] -= 1 if by > ay else -1
                    for k in range(esquerda, direita + 1):
                        if i == i2 or j == j2 or _atravessa(lado, x + k * passo, baixo, x + (k + 1) * passo, baixo + passo):
                            lados[4 * n + k].append(lado)
            doc.ocupar(16 * ESTADO + 8 * sum(map(len, lados)))
            self.partes = [_Quadro(x + n % 4 * passo, y + n // 4 * passo, passo, lados[n], voltas[n]) for n in range(16)]
        return self.partes


def _atravessa(lado: Lado, x0: float, y0: float, x1: float, y1: float) -> bool:
    """O segmento passa por dentro do retângulo? Só encostar não conta."""
    ax, ay, bx, by = lado
    if ax <= x0 >= bx or ax >= x1 <= bx or ay <= y0 >= by or ay >= y1 <= by:
        return False
    cantos = [(bx - ax) * (y - ay) - (by - ay) * (x - ax) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    return min(cantos) < 0 < max(cantos)


class _Forma:
    """Contornos fechados. Um mapa ou um gráfico tem milhares de lados: a folha é repartida em volta de cada letra até restarem os que passam por ali."""
    __slots__ = ("contornos", "alternado", "_doc", "_folha")
    POUCOS, MENOR = 32, 16.0                 # lados que se olham um a um, e o quadrado que não se reparte mais

    def __init__(self, contornos: list, alternado: bool, doc: "_Documento") -> None:
        self.contornos, self.alternado, self._doc = contornos, alternado, doc
        self._folha: _Quadro | None = None
        doc.ocupar(PONTO * sum(map(len, contornos)))

    def _toda(self) -> _Quadro:
        if self._folha is None:
            contornos = [[(max(-1e9, min(1e9, x)), max(-1e9, min(1e9, y))) for x, y in c] for c in self.contornos]   # uma matriz pode levar ao infinito
            lados = [(*a, *b) for c in contornos for a, b in zip([c[-1], *c], c) if a != b]
            self._doc.ocupar(PONTO * len(lados))
            x0, y0, x1, y1 = _envelope(p for c in contornos for p in c)
            self._folha = _Quadro(x0 - 1.37, y0 - 1.73, max(x1 - x0, y1 - y0) + 3.91, lados, 0)   # as divisões não caem em número redondo, como os lados
        return self._folha

    def dentro(self, x: float, y: float) -> bool:
        q = self._toda()
        if not (q.x < x < q.x + q.tamanho and q.y < y < q.y + q.tamanho):
            return False
        while len(q.lados) > self.POUCOS and q.tamanho > self.MENOR:
            passo = q.tamanho / 4
            q = q.repartir(self._doc)[4 * min(3, int((y - q.y) / passo)) + min(3, int((x - q.x) / passo))]
        if len(q.lados) > self.POUCOS:
            self._doc.conferir_prazo()
        n, qx, qy = q.voltas, q.x, q.y
        for ax, ay, bx, by in q.lados:           # do canto do quadro ao ponto: para cima e depois para a direita
            if (ax <= qx) != (bx <= qx) and qy < ay + (qx - ax) * (by - ay) / (bx - ax) <= y:
                n += 1 if bx > ax else -1
            if (ay <= y) != (by <= y) and qx < ax + (y - ay) * (bx - ax) / (by - ay) <= x:
                n -= 1 if by > ay else -1
        return bool(n % 2) if self.alternado else n != 0

    def passa(self, caixa: Caixa) -> bool:
        """O contorno atravessa a caixa?"""
        x0, y0, x1, y1 = caixa
        pilha = [self._toda()]
        while pilha:
            q = pilha.pop()
            if len(q.lados) > self.POUCOS:
                self._doc.conferir_prazo()
            if len(q.lados) > self.POUCOS and q.tamanho > self.MENOR:
                pilha += [p for p in q.repartir(self._doc) if p.lados and p.x < x1 and p.y < y1 and p.x + p.tamanho > x0 and p.y + p.tamanho > y0]
            elif any(_atravessa(lado, x0, y0, x1, y1) for lado in q.lados):
                return True
        return False


def _faixas_de(y0: float, y1: float, altura: float) -> tuple[int, int]:
    """A primeira e a última das faixas horizontais entre duas alturas."""
    a, b = int(max(-1e6, min(1e6, y0)) // altura), int(max(-1e6, min(1e6, y1)) // altura)
    return (a, b) if a <= b else (b, a)


def _lado(formas: tuple[_Forma, ...], caixa: Caixa) -> bool | None:
    """A caixa está dentro de todas as formas (True), fora de alguma (False) ou no limite delas (None)?"""
    dentro: bool | None = True
    for f in formas:
        if f.passa(caixa):
            dentro = None
        elif not f.dentro((caixa[0] + caixa[2]) / 2, (caixa[1] + caixa[3]) / 2):
            return False
    return dentro


@lru_cache(4096)
def _luz(cor: Cor) -> float:
    r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in cor)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contraste(a: Cor, b: Cor) -> float:
    x, y = _luz(a), _luz(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


_MISTURAS: dict[str, Callable[[float, float], float]] = {   # (cor de baixo, cor de cima)
    "/Normal": lambda b, c: c, "/Multiply": lambda b, c: b * c, "/Screen": lambda b, c: b + c - b * c, "/Darken": min, "/Lighten": max,
    "/Difference": lambda b, c: abs(b - c)}


def _sobre(base: tuple[Cor, float], tinta: Tinta, suposta: Cor | None) -> tuple[Cor, float]:
    """(cor, opacidade) depois de mais uma tinta. A folha em si não conta como pintada: a mistura só vale contra tinta que está embaixo. O que
    não se calcula fica com a cor `suposta`; None: como se não tivesse sido pintado."""
    (cor, alfa, mistura), (baixo, opaco) = tinta, base
    if cor is None or (opaco and mistura not in _MISTURAS):
        if suposta is None:
            return base
        cor, mistura = suposta, mistura if mistura in _MISTURAS else "/Normal"
    if alfa >= 0.95 and mistura == "/Normal":
        return cor, 1.0
    misturar, total = _MISTURAS.get(mistura, _MISTURAS["/Normal"]), opaco + alfa - opaco * alfa
    return tuple(((1 - alfa) * opaco * b + alfa * ((1 - opaco) * c + opaco * misturar(b, c))) / total for b, c in zip(baixo, cor)), total


def _contrastes(cores: tuple[Cor | None, ...], alfa: float, mistura: str, antes: tuple[Tinta, ...], depois: tuple[Tinta, ...]) -> list[tuple[float, float]]:
    """O contraste da letra com o fundo, antes e depois do que foi pintado por cima. Se há cor que não se calcula, um par para cada hipótese:
    ela é branca, é preta ou não aparece."""
    def ver() -> float:
        na_folha = [tuple(o * v + 1 - o for v in c) for c, o in (fundo, *letras)]
        return max(_contraste(c, na_folha[0]) for c in na_folha[1:])

    tintas = [(c, alfa, mistura) for c in cores]
    incerto = any(c is None or m not in _MISTURAS for c, _, m in (*tintas, *antes, *depois))
    saida = []
    for suposta in (BRANCO, PRETO, None) if incerto else (BRANCO,):
        fundo = BRANCO, 0.0
        for t in antes:
            fundo = _sobre(fundo, t, suposta)
        letras = [_sobre(fundo, t, suposta) for t in tintas]
        primeiro = ver()
        for t in depois:
            fundo, *letras = (_sobre(x, t, suposta) for x in (fundo, *letras))
        saida.append((primeiro, ver() if depois else primeiro))
    return saida


_contrastes_guardados = lru_cache(4096)(_contrastes)
_contrastes_de_muitas = lru_cache(16)(_contrastes)   # uma pilha de milhares de camadas ocupa memória, mas quase sempre é a mesma para a página toda


def _limitar(valores: Iterable) -> list[float]:
    return [min(1.0, max(0.0, float(v))) for v in valores]


# ------------------------------------------------------------------ objetos do PDF
def _obj(v: Any) -> Any:
    v = v.get_object() if isinstance(v, IndirectObject) else v
    return None if isinstance(v, NullObject) else v


def _dic(v: Any) -> DictionaryObject:
    v = _obj(v)
    return v if isinstance(v, DictionaryObject) else DictionaryObject()


def _lista(v: Any) -> list:
    v = _obj(v)
    return v if isinstance(v, ArrayObject) else []


def _chave(bruto: Any) -> Any:
    return (bruto.idnum, bruto.generation) if isinstance(bruto, IndirectObject) else id(bruto)


def _bruto(d: DictionaryObject, nome: str) -> Any:
    return d.raw_get(nome) if nome in d else None


def _texto(v: Any) -> str:
    return _texto_inteiro(v).strip()


def _texto_inteiro(v: Any) -> str:
    """O texto de um valor do PDF (cadeia ou fluxo), com os espaços das pontas; "" se ele não é texto."""
    v = _obj(v)
    if isinstance(v, StreamObject):
        v = v.get_data()
    if isinstance(v, NameObject):
        return ""
    if isinstance(v, bytes):
        for marca, codigo in ((b"\xfe\xff", "utf-16-be"), (b"\xff\xfe", "utf-16-le"), (b"\xef\xbb\xbf", "utf-8")):
            if v.startswith(marca):
                v = v[len(marca):].decode(codigo, "replace")
                break
        else:
            try:
                v = decode_pdfdocencoding(v)
            except UnicodeDecodeError:
                v = v.decode("latin-1")
    return v.replace("\x00", "") if isinstance(v, str) else ""


def _essencia(t: str) -> str:
    """Só letras e números, para dizer se dois textos são o mesmo."""
    return "".join(c for c in unicodedata.normalize("NFKC", t).casefold() if c.isalnum())


def _xml(dados: bytes) -> Any:
    """A raiz do XML, sem entidades nem rede; None se não se aproveita nada."""
    leitor = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, recover=True, remove_comments=True, remove_pis=True)
    return etree.fromstring(dados, leitor)


# ------------------------------------------------------------------ letras
_SIMBOLOS = re.compile(r"symbol|dingbat|wingding|webding|marlett|mt.?extra", re.I)
_MAPAS_UNICODE = re.compile(r"UTF16|UCS2|RKSJ|GBK|GB-EUC|GBpc|B5")


@lru_cache(maxsize=1)
def _nomes_da_letra() -> dict[str, list[str]]:
    """Como uma fonte pode chamar cada letra."""
    saida: dict[str, list[str]] = {}
    for nome, letra in adobe_glyphs.items():
        saida.setdefault(letra, []).append(nome[1:])
    return saida


def _costuma_medir(letra: str) -> float:
    """O maior lado do desenho de uma letra comum, em relação ao corpo. Das que não são daqui, só se estranha a que quase não aparece."""
    base = unicodedata.normalize("NFD", letra)[0]
    return 0.5 if base in "acemnorsuvwxz" else 0.7 if base in LARGURAS else 0.45 if base in "0123456789" else 0.3


def _sem_desenhos_a_mais(dic: DictionaryObject) -> DictionaryObject:
    """A fonte que traz mais de um arquivo de letras, sem nenhum: o pypdf a recusaria inteira, e com ela o texto que os outros programas leem."""
    filhas = _lista(dic.get("/DescendantFonts"))
    dona = _dic(filhas[0]) if filhas else dic
    descritor = _dic(dona.get("/FontDescriptor"))
    if len(descritor.keys() & set(_ARQUIVOS)) < 2:
        return dic
    limpo = DictionaryObject({k: v for k, v in descritor.items() if k not in _ARQUIVOS})
    dona = DictionaryObject({**dona, NameObject("/FontDescriptor"): limpo})
    return DictionaryObject({**dic, NameObject("/DescendantFonts"): ArrayObject([dona])}) if filhas else dona


class _Fonte(dict):
    """código -> (texto, largura em relação ao corpo, se o texto é conhecido)."""

    def __init__(self, dic: DictionaryObject, doc: "_Documento | None" = None, recursos: "_Recursos | None" = None) -> None:
        super().__init__()
        self._dic, self._doc, self._recursos = dic, doc, recursos
        self.raras: dict[str, Aspecto] = {}      # as letras que ela não desenha, desenha miúdas ou pinta, e as que não se sabe
        self._desenho: Callable[[str], Aspecto] | None = None
        self._a_rever: list[str] = []            # as que ficaram em dúvida porque medir não coube nesta página
        self._f = f = Font.from_font_resource(_sem_desenhos_a_mais(dic))
        self.por_comandos = f.sub_type == "Type3"
        self.simples = isinstance(f.encoding, dict) and f.sub_type != "Type0"
        self._codificacao = "utf-16-be" if isinstance(f.encoding, dict) else f.encoding
        self._codigo_e_letra = f.sub_type == "Type0" and bool(_MAPAS_UNICODE.search(str(dic.get("/Encoding", ""))))
        self.simbolos = bool(_SIMBOLOS.search(f.name))
        self.medida = f.sub_type == "Type0" or "/Widths" in dic or len(set(f.character_widths.values())) > 3   # o arquivo diz a largura das letras
        self.escala = 1.0
        if self.por_comandos:   # o corpo de uma letra desenhada só faz sentido com a matriz da fonte: 1 pode ser 1 ponto ou uma polegada
            larguras = [v for k, v in f.character_widths.items() if k != "default" and v > 0]
            media = median(larguras) / 500 if larguras else 1.0
            self.escala = media if not 0.5 <= media <= 2 else 1.0
        # Se a fonte não vem no arquivo, a letra que aparece é a da codificação, diga o /ToUnicode o que disser.
        self._do_leitor = self.simples and not self.por_comandos and not set(_ARQUIVOS) & _dic(dic.get("/FontDescriptor")).keys()
        self._medidas: dict[str, tuple[float, str]] = {}
        self._irregular = (0, False)             # com quantos códigos vistos, e a resposta

    @property
    def tamanho(self) -> int:
        """Quanto ela ocupa: cem bytes de arquivo podem dar largura e texto a 65 mil códigos."""
        mapa = self._f.character_map
        return LETRA * (len(mapa) + len(self._f.character_widths)) + 2 * sum(map(len, mapa.values()))

    @cached_property
    def _letra_da_fonte(self) -> dict[int, str]:
        """A letra que a codificação dá a cada código de um byte. O pypdf a esquece se o /ToUnicode diz outra coisa."""
        codificacao = _parse_encoding(self._dic)
        return codificacao if isinstance(codificacao, dict) else {}

    def medir(self, codigo: str) -> Iterator[tuple[float, float, float]]:
        """De cada letra que o código diz ser, em logaritmo: a largura do que a página mostra e a que a letra costuma ter, como é e em maiúscula."""
        if codigo not in self._medidas:
            texto, largura, _ = self[codigo]
            letras = "".join(c for c in unicodedata.normalize("NFD", texto) if c in LARGURAS)
            mostrada = unicodedata.normalize("NFD", self._letra_da_fonte.get(ord(codigo), ""))[:1] if self._do_leitor else ""
            largura = LARGURAS.get(mostrada, 1000 * largura / self.escala / max(1, len(letras)))
            self._medidas[codigo] = (math.log(largura), letras) if largura > 0 else (0.0, "")
        largura, letras = self._medidas[codigo]
        return ((largura, *_COSTUMAM[c]) for c in letras)

    def irregular(self) -> bool:
        """Há letra de largura bem diferente da que costuma ter, sem que a fonte toda seja estreita, larga, de versalete ou de largura fixa? Com poucas
        letras não dá para saber, e a resposta é sim."""
        if self._irregular[0] != len(self):
            medidas = {m for codigo in self for m in islice(self.medir(codigo), 4)}   # uma ligadura tem até três letras
            sim = bool(medidas)
            if len(medidas) >= 8:
                larguras = sorted(m[0] for m in medidas)
                fixa = larguras[len(larguras) * 9 // 10] - larguras[len(larguras) // 10] < 0.15 and larguras[0] > math.log(LETRA_ESTREITA)
                sobras = [[m[0] - m[k] for m in medidas] for k in (1, 2)]
                sim = not fixa and all(max(max(r) - meio, meio - min(r)) > 0.35 for r in sobras for meio in (median(r),))
            self._irregular = len(self), sim
        return self._irregular[1]

    def separar(self, dados: bytes) -> str:
        if self.simples:
            return dados.decode("latin-1")
        try:
            return dados.decode(self._codificacao, "surrogatepass")
        except UnicodeDecodeError:
            return dados.decode(self._codificacao, "replace")

    def __missing__(self, codigo: str) -> tuple[str, float, bool]:
        f = self._f
        texto = f.character_map.get(codigo)
        sabido = f.interpretable
        if texto is None:
            if self.simples:
                texto = f.encoding.get(ord(codigo), "")
                sabido = sabido and not (len(texto) > 1 and texto[0] == "/")
            else:
                texto, sabido = codigo, self._codigo_e_letra
        if texto and texto.strip("\t\r\n") and any(c < " " or c == "\ufffd" for c in texto):
            sabido = False
        if not sabido or any("\ud800" <= c <= "\udfff" for c in texto):
            texto, sabido = "\ufffd", False
        larguras = f.character_widths
        largura = f.space_width if codigo == f.space_char else larguras.get(codigo, larguras["default"])
        self[codigo] = r = (texto, float(largura) / 1000, sabido)
        if self._doc and sabido and any(map(str.isalnum, texto)):
            self._conferir_desenho(self._doc, codigo, texto)
        return r

    def juntar(self, codigo: str) -> bytes:
        return codigo.encode("latin-1" if self.simples else self._codificacao, "surrogatepass")

    # -------- o que a página mostra de cada letra
    def _conferir_desenho(self, doc: "_Documento", codigo: str, texto: str) -> None:
        """Anota a letra que a página não mostra como se espera, e a que não se sabe se ela mostra."""
        doc.conferir_prazo()
        inicio, prazo, memoria, guardada = time.monotonic(), doc.fim, doc.memoria, doc.guardada
        doc.fim = min(prazo, inicio + doc.resta_medir)
        self.raras[codigo] = SEM_DESENHO           # quem desenha uma letra com ela mesma não desenha nada
        try:
            doc.conferir_prazo()
            if self._desenho is None:
                self._desenho = _duvidar           # se o arquivo dela não se abre, vale para todas
                self._desenho = self._abrir_desenho(doc)
            tamanho, cores = self._desenho(codigo)
            parte = min(1.0, tamanho / max(map(_costuma_medir, texto)))
            self.raras[codigo] = math.ceil(10 * parte) / 10, cores
            if parte >= MIUDA and cores is None:
                del self.raras[codigo]
        except _PaginaPesada:                      # quem não coube foi a medida, e não a página; na outra, talvez caiba
            doc.memoria = memoria + doc.guardada - guardada
            self.raras[codigo] = DUVIDA
            self._a_rever.append(codigo)
            doc.a_rever[id(self)] = self
            if self._desenho is _duvidar:          # foi o arquivo inteiro: não se tenta de novo a cada letra
                self._desenho = _nao_coube
        except (ErroPdf, MemoryError) as erro:
            if isinstance(erro, MemoryError) or time.monotonic() >= prazo:
                del self[codigo], self.raras[codigo]
                raise
            self.raras[codigo] = DUVIDA            # quem acabou foi o tempo de medir letras
        except Exception:
            self.raras[codigo] = DUVIDA
        finally:
            doc.fim = prazo
            doc.resta_medir -= time.monotonic() - inicio

    def rever(self) -> None:
        for codigo in self._a_rever:
            self.pop(codigo, None)
            self.raras.pop(codigo, None)
        self._a_rever, self._desenho = [], None

    def _abrir_desenho(self, doc: "_Documento") -> Callable[[str], Aspecto]:
        """Quem diz o tamanho do desenho de um código, em relação ao corpo, e as cores, se ele tem as suas."""
        dic = self._dic
        if self.por_comandos:
            return partial(self._por_comandos, doc, _dic(dic.get("/CharProcs")), {})
        if self._do_leitor:      # a do programa que abre o PDF, que desenha tudo menos o espaço e o código sem letra
            sem_letra = {} if self.simbolos else {n: SEM_DESENHO for n in range(256) if not (letra := self._letra_da_fonte.get(n, "")).strip(" □") or not letra.isprintable()}
            return lambda codigo: sem_letra.get(ord(codigo), NAO_SE_MEDE)
        filha = dic if self.simples else _dic(_lista(dic.get("/DescendantFonts"))[0])
        if not self.simples and (tabela := str(_obj(dic.get("/Encoding")))) != "/Identity-H":
            if tabela.endswith("-V"):
                raise ValueError("na escrita em pé, quem diz o lugar da letra é outra medida")
            return lambda _: NAO_SE_MEDE          # o número da letra vem de uma tabela que não se lê
        descritor = _dic(filha.get("/FontDescriptor"))
        arquivos = [bruto for nome in _ARQUIVOS if isinstance(_obj(bruto := _bruto(descritor, nome)), StreamObject)]
        if len(arquivos) > 1 or self.simples and not arquivos:
            raise ValueError("cada programa escolhe um")
        fonte = doc.desenhos(arquivos[0]) if arquivos else None
        if fonte is None:
            return lambda _: NAO_SE_MEDE
        opcoes = self._glifo_simples(fonte, descritor) if self.simples else self._glifo_composto(doc, fonte, filha)

        def medir(codigo: str) -> Aspecto:
            escolhida, *outras = opcoes(codigo)
            medida = fonte.medir(escolhida)
            if medida.tamanho < glifos.PEQUENA and any(fonte.medir(outra).tamanho > glifos.PEQUENA for outra in outras) or escolhida == 0 and medida.tamanho:
                raise ValueError("cada programa mostra uma coisa, ou o sinal de que falta a letra")
            return self._no_lugar(codigo, medida), None
        return medir

    def _no_lugar(self, codigo: str, medida: glifos.Medida) -> float:
        """O tamanho da letra, se ela fica na linha e na largura que diz ter. A que fica acima ou ao lado pode cair fora de um recorte, ou da folha."""
        texto, largura, _ = self[codigo]
        x0, y0, x1, y1 = medida.caixa
        alto = CHAO if any(c.isalpha() and not unicodedata.decomposition(c).startswith("<super>") for c in texto) else 1.0
        if medida.tamanho and not (x0 <= largura / self.escala and x1 >= 0 and -alto <= y1 and y0 <= alto):     # a de comandos pode vir de cabeça para baixo
            raise ValueError("letra fora do lugar dela")
        return medida.tamanho

    def _glifo_composto(self, doc: "_Documento", fonte: glifos.Fonte, filha: DictionaryObject) -> Callable[[str], list[int]]:
        mapa, tabela = _obj(filha.get("/CIDToGIDMap")), None
        if isinstance(mapa, StreamObject):
            if filha.get("/Subtype") != "/CIDFontType2":
                raise ValueError("a tabela não é para fonte desse tipo")
            tabela = mapa.get_data()
            _largar([mapa])
            doc.guardar(len(tabela))

        def opcoes(codigo: str) -> list[int]:
            n = ord(codigo)
            if n > 0xFFFF or tabela is not None and 2 * n + 2 > len(tabela):
                raise ValueError("são dois códigos, ou a tabela acaba antes")
            return fonte.do_numero(n) if tabela is None else [int.from_bytes(tabela[2 * n:2 * n + 2], "big")]
        return opcoes

    def _glifo_simples(self, fonte: glifos.Fonte, descritor: DictionaryObject) -> Callable[[str], list[int]]:
        letras, trocados, codificacao = self._letra_da_fonte, self._nomes, _obj(self._dic.get("/Encoding"))
        base = _obj(codificacao.get("/BaseEncoding")) if isinstance(codificacao, DictionaryObject) else codificacao
        marcas = int(_obj(descritor.get("/Flags", 32)))
        simbolica = bool(marcas & 4)

        def pelas_tabelas(codigo: str) -> list[int]:
            n = ord(codigo)
            achadas = fonte.do_codigo(n, letras.get(n, ""), bool(marcas & 32) or base in ("/WinAnsiEncoding", "/MacRomanEncoding") and not trocados, simbolica)
            if n in trocados and not achadas[0]:
                raise ValueError("o nome da letra pode estar em outra tabela")
            return achadas

        def pelo_nome(codigo: str) -> list[int]:
            n = ord(codigo)
            return fonte.do_codigo(n, (*filter(None, [trocados.get(n)]), *_nomes_da_letra().get(letras.get(n, ""), ())), n in trocados or base is not None or not simbolica)
        return pelas_tabelas if isinstance(fonte, glifos.TrueType) else pelo_nome

    @cached_property
    def _nomes(self) -> dict[int, str]:
        """O nome da letra de cada código, dos que o arquivo troca."""
        nomes, codigo = {}, 0
        for v in map(_obj, _lista(_dic(self._dic.get("/Encoding")).get("/Differences"))):
            if isinstance(v, NameObject):
                nomes[codigo] = str(v)[1:]
                codigo += 1
            else:
                codigo = int(v)
        return nomes

    def _por_comandos(self, doc: "_Documento", programas: DictionaryObject, vistos: dict[Any, tuple[glifos.Medida, Cores] | None], codigo: str) -> Aspecto:
        """A letra é um desenho, com os mesmos comandos da página."""
        n = ord(codigo)
        nomes = [self._nomes[n]] if n in self._nomes else _nomes_da_letra().get(self._letra_da_fonte.get(n, ""), ())
        bruto = next((x for nome in nomes if isinstance(_obj(x := _bruto(programas, "/" + nome)), StreamObject)), None)
        if bruto is None:
            return SEM_DESENHO
        chave = _chave(bruto)
        if chave not in vistos:                   # todos os códigos podem chamar o mesmo desenho
            vistos[chave] = None
            vistos[chave] = self._ver_comandos(doc, bruto)
        if vistos[chave] is None:
            raise ValueError("desenho que não se mediu")
        medida, cores = vistos[chave]
        return self._no_lugar(codigo, medida), cores

    def _ver_comandos(self, doc: "_Documento", bruto: Any) -> tuple[glifos.Medida, Cores]:
        antes, guardada = doc.memoria, doc.guardada
        doc.nivel_da_letra += 1
        try:
            if doc.nivel_da_letra > glifos.NIVEIS:
                raise ValueError("letra dentro de letra demais")
            comandos = doc.abrir(_obj(bruto))[0]
            tipos = {comando for _, comando in comandos if comando in (b"d0", b"d1")}
            if len(tipos) > 1:
                raise ValueError("letra que diz ter cor e não ter")
            if tipos == {b"d1"}:                  # a cor dela é a do texto, diga ela o que disser
                comandos = [x for x in comandos if x[1] not in _DE_COR]
            t = _Interprete(doc, SEM_LIMITE, SEM_LIMITE)
            t.fio = FIO_DA_LETRA
            t.e.ctm = tuple(1_000 / self.escala * float(v) for v in _lista(self._dic.get("/FontMatrix")))     # mil pontos por corpo
            t.e.cor = t.e.cor_traco = DO_TEXTO
            t.executar(comandos, _Recursos(_dic(self._dic.get("/Resources")), self._recursos))
            medida, cores = t.ver_letra()
            if not medida.tamanho and any(comando == b"gs" for _, comando in comandos):
                raise ValueError("há programa que não obedece à transparência")
            return medida, cores
        finally:
            doc.memoria = antes + doc.guardada - guardada
            doc.nivel_da_letra -= 1


NAO_SE_MEDE: Aspecto = (math.inf, None)           # vale como letra comum: muito documento honesto tem fonte assim


def _duvidar(_: str) -> Aspecto:
    raise ValueError("a fonte não se abre")


def _nao_coube(_: str) -> Aspecto:
    raise _PaginaPesada


# ------------------------------------------------------------------ cores
class _Espaco:
    """Espaço de cor: quantos números tem uma cor e como virar RGB. `rgb` devolve None quando não se sabe."""

    def __init__(self, tipo: str, n: int, base: "_Espaco | None" = None, extra: Any = None) -> None:
        self.tipo, self.n, self.base, self.extra = tipo, n, base, extra

    def inicial(self) -> Cor | None:
        return self.rgb([1.0] * self.n if self.tipo == "tinta" else [0.0, 0.0, 0.0, 1.0] if self.tipo == "cmyk" else [0.0] * self.n)

    def rgb(self, v: list) -> Cor | None:
        if self.tipo in ("padrao", "desconhecido", "nenhuma") or len(v) < self.n:
            return None
        if self.tipo == "indice":
            i = max(0, int(v[0])) * self.base.n
            return self.base.de_bytes(self.extra[i:i + self.base.n])
        if self.tipo == "lab":   # só a claridade interessa ao contraste
            luz = ((max(0.0, min(100.0, float(v[0]))) + 16) / 116) ** 3
            c = 1.055 * luz ** (1 / 2.4) - 0.055 if luz > 0.0031308 else 12.92 * luz
            return (round(c, 4),) * 3
        v = _limitar(v[:self.n])
        if self.tipo == "cinza":
            return (v[0],) * 3
        if self.tipo == "rgb":
            return tuple(v)
        if self.tipo == "cmyk":
            return tuple(round((1 - x) * (1 - v[3]), 4) for x in v[:3])
        try:
            saida = _funcao(self.extra, v)
        except _ERROS_DE_COMANDO:   # função quebrada: a cor é desconhecida, e não a que valia antes
            saida = None
        if saida is not None:
            return self.base.rgb(saida)
        return BRANCO if max(v) <= 0.02 else None   # sem tinta nenhuma

    def de_bytes(self, b: bytes) -> Cor | None:
        return self.rgb([x / 255 * (100 if self.tipo == "lab" else 1) for x in b])


CINZA, RGB, CMYK = _Espaco("cinza", 1), _Espaco("rgb", 3), _Espaco("cmyk", 4)
PADRAO, DESCONHECIDO = _Espaco("padrao", 0), _Espaco("desconhecido", 0)
NENHUMA = _Espaco("nenhuma", 0)      # a tinta /None, que não se imprime nem se mostra
_POR_NOME = {"/DeviceGray": CINZA, "/G": CINZA, "/CalGray": CINZA, "/DeviceRGB": RGB, "/RGB": RGB, "/CalRGB": RGB, "/DeviceCMYK": CMYK, "/CMYK": CMYK,
             "/Pattern": PADRAO}


def _espaco(v: Any, nivel: int = 0) -> _Espaco:
    v = _obj(v)
    if isinstance(v, NameObject):
        return _POR_NOME.get(v, DESCONHECIDO)
    if not isinstance(v, ArrayObject) or not v or nivel > 4:
        return DESCONHECIDO
    nome = _obj(v[0])
    if nome == "/ICCBased":
        return {1: CINZA, 3: RGB, 4: CMYK}.get(_dic(v[1]).get("/N"), DESCONHECIDO)
    if nome == "/Lab":
        return _Espaco("lab", 3)
    if nome in ("/Indexed", "/I"):
        base, tabela = _espaco(v[1], nivel + 1), _obj(v[3])
        tabela = tabela.get_data() if isinstance(tabela, StreamObject) else getattr(tabela, "original_bytes", tabela)
        return _Espaco("indice", 1, base, tabela) if base.n and base.tipo != "indice" and isinstance(tabela, bytes) else DESCONHECIDO
    if nome == "/Pattern":
        return PADRAO
    if nome in ("/Separation", "/DeviceN"):
        nomes = _lista(v[1]) or [_obj(v[1])]
        if all(_obj(x) == "/None" for x in nomes):
            return NENHUMA
        return _Espaco("tinta", len(nomes), _espaco(v[2], nivel + 1), _obj(v[3]))
    return _POR_NOME.get(nome, DESCONHECIDO)


def _funcao(f: Any, xs: list[float], nivel: int = 0) -> list[float] | None:
    """Função de tinta do PDF. A do tipo 4 é um programa: não é executada."""
    d = _dic(f)
    tipo = d.get("/FunctionType")
    if tipo == 2 and len(xs) == 1:
        c0, c1, n = _lista(d.get("/C0")) or [0], _lista(d.get("/C1")) or [1], float(d.get("/N", 1))
        return [float(a) + xs[0] ** n * (float(b) - float(a)) for a, b in zip(c0, c1)]
    if tipo == 3 and len(xs) == 1 and nivel < 4:
        limites, partes = [float(b) for b in _lista(d.get("/Bounds"))], _lista(d.get("/Functions"))
        i = sum(xs[0] >= b for b in limites)
        dominio = [float(x) for x in _lista(d.get("/Domain"))]
        a, b = ([dominio[0], *limites, dominio[1]])[i:i + 2]
        e0, e1 = (float(x) for x in _lista(d.get("/Encode"))[2 * i:2 * i + 2])
        return _funcao(partes[i], [e0 + (xs[0] - a) * (e1 - e0) / ((b - a) or 1)], nivel + 1)
    if tipo == 0 and isinstance(_obj(f), StreamObject) and d.get("/BitsPerSample") == 8:
        tamanhos, faixa = [int(x) for x in _lista(d.get("/Size"))], [float(x) for x in _lista(d.get("/Range"))]
        if len(tamanhos) != len(xs):
            return None
        i, passo = 0, 1
        for x, t in zip(xs, tamanhos):
            i, passo = i + round(x * (t - 1)) * passo, passo * t
        n = len(faixa) // 2
        amostra = _obj(f).get_data()[i * n:(i + 1) * n]
        return [faixa[2 * k] + b / 255 * (faixa[2 * k + 1] - faixa[2 * k]) for k, b in enumerate(amostra)] if len(amostra) == n else None
    return None


# ------------------------------------------------------------------ o que está pintado
def _filtros(d: DictionaryObject) -> set[str]:
    filtros = _obj(d.get("/Filter"))
    return {filtros} if isinstance(filtros, NameObject) else set(filtros or ())


def _bytes_da_imagem(bruto: Any, d: DictionaryObject, tamanho: int, filtros: frozenset[str]) -> bytes:
    if not 0 < tamanho <= MAX_IMAGEM or not _filtros(d) <= filtros:
        raise ValueError("imagem que não se abre")
    fluxo = _obj(bruto)
    dados = fluxo.get_data()[:tamanho]
    _largar([fluxo])
    return dados


def _dados_da_imagem(bruto: Any, d: DictionaryObject, tamanho: int) -> bytes:
    """Os pontos da imagem, se ela é de um formato que se abre sem outro programa. Lança se não é, ou se faltam pontos."""
    dados = _bytes_da_imagem(bruto, d, tamanho, _FILTROS)
    if len(dados) < tamanho:
        raise ValueError("imagem incompleta")
    return dados


class _Mascara:
    """Quanto a imagem pinta em cada ponto dela, de 0 a 255. Só é aberta quando há texto no lugar da imagem."""
    __slots__ = ("doc", "bruto", "dic", "chave", "estencil", "dados", "largura", "altura", "por_quadrado")

    def __init__(self, doc: "_Documento", bruto: Any, dic: DictionaryObject, chave: list | None = None) -> None:
        self.doc, self.bruto, self.dic = doc, bruto, dic
        self.chave = chave                       # a faixa de cores da própria imagem que não se pinta
        self.estencil = bool(dic.get("/ImageMask"))
        self.dados: bytes | None = None          # b"": não dá para abrir
        self.largura = self.altura = 0
        self.por_quadrado = False                # cada valor é a média de 8 por 8 pontos

    def abrir(self) -> bytes:
        if self.dados is None:
            self.doc.conferir_prazo()
            try:
                self.dados = self._reduzida()
            except Exception:
                self.dados = b""
            self.doc.guardar_mascara(self)
        return self.dados

    def _reduzida(self) -> bytes:
        """Uma linha de cada vez, já sem os pontos que sobram: um estêncil de poucos KB pode ter centenas de milhões."""
        d, largura, altura = self.dic, int(self.dic["/Width"]), int(self.dic["/Height"])
        bits = 1 if self.estencil else d.get("/BitsPerComponent")
        n = _espaco(d.get("/ColorSpace")).n if self.chave else 1
        if self.chave and (bits != 8 or len(self.chave) != 2 * n):
            return b""
        ao_contrario = bytes(range(255, -1, -1))
        inverte = [float(v) for v in _lista(d.get("/Decode"))] == [1.0, 0.0]
        troca = bytes(range(256)) if inverte == self.estencil else ao_contrario   # no estêncil, é o zero que pinta
        if _filtros(d) & _JPEG and bits == 8 and not self.chave:
            dados, self.largura, self.altura = tons(_bytes_da_imagem(self.bruto, d, MAX_IMAGEM, _FILTROS | _JPEG), self.doc.conferir_prazo)
            self.por_quadrado = True
            return dados.translate(troca)
        tamanho, passo = (largura * n * bits + 7) // 8, math.isqrt(largura * altura // MAX_MASCARA) + 1
        dados = _dados_da_imagem(self.bruto, d, altura * tamanho)
        linhas = (dados[k:k + tamanho] for k in range(0, altura * tamanho, passo * tamanho))
        self.largura, self.altura = -(-largura // passo), -(-altura // passo)
        if self.chave:
            faixas = [bytes(255 * (de <= v <= ate) for v in range(256)) for de, ate in zip(self.chave[::2], self.chave[1::2])]
            return b"".join(self._na_faixa(linha, faixas)[::passo] for linha in linhas).translate(ao_contrario)
        if bits in (8, 16):   # de cada ponto, o byte que mais pesa
            return b"".join(linha[::passo * bits // 8] for linha in linhas).translate(troca)
        maior = (1 << bits) - 1
        pontos = [bytes((k >> s & maior) * 255 // maior for s in range(8 - bits, -1, -bits)) for k in range(256)]
        return b"".join(b"".join([pontos[b] for b in linha])[:largura:passo] for linha in linhas).translate(troca)

    @staticmethod
    def _na_faixa(linha: bytes, faixas: list[bytes]) -> bytes:
        """255 onde a cor é das que a imagem manda deixar em branco, um componente de cada vez."""
        dentro = -1
        for i, faixa in enumerate(faixas):
            dentro &= int.from_bytes(linha[i::len(faixas)].translate(faixa), "big")
        return dentro.to_bytes(len(linha) // len(faixas), "big")

    def em(self, u: float, v: float) -> int:
        x, y = int(u * self.largura), int((1 - v) * self.altura)
        return self.dados[max(0, min(self.altura - 1, y)) * self.largura + max(0, min(self.largura - 1, x))]

    def entre(self, u0: float, v0: float, u1: float, v1: float) -> tuple[int, int]:
        """O menor e o maior valor de um pedaço, por amostra: um risco que caiba entre dois pontos dela não esconde letra."""
        x0, x1 = (max(0, min(self.largura - 1, int(u * self.largura))) for u in (u0, u1))
        y0, y1 = (max(0, min(self.altura - 1, int((1 - v) * self.altura))) for v in (v1, v0))
        linhas = [self.dados[y * self.largura + x0:y * self.largura + x1 + 1:(x1 - x0) // 256 + 1] for y in range(y0, y1 + 1, (y1 - y0) // 12 + 1)]
        return min(map(min, linhas)), max(map(max, linhas))


class _Area:
    __slots__ = ("caixa", "formas", "tinta", "cobre", "imagem", "provavel", "traco", "fino", "mascara", "_niveis")

    def __init__(self, caixa: Caixa, formas: tuple[_Forma, ...], tinta: Tinta, cobre: bool | None, imagem: bool = False, provavel: bool = False,
                 traco: tuple | None = None, mascara: tuple[_Mascara, tuple] | None = None) -> None:
        self.caixa, self.formas, self.tinta = caixa, formas, tinta   # formas: o contorno, se não é a própria caixa nem um traço, e os recortes
        self.cobre, self.imagem, self.provavel = cobre, imagem, provavel   # cobre: None se não se sabe; provavel: nem todo leitor a mostra
        self.traco = traco       # de um segmento: começo, direção, comprimento, metade da largura, quanto a ponta o alonga e se ela é redonda
        self.fino = traco is not None and traco[5] < 1
        self.mascara, self._niveis = mascara, {} if mascara else None   # a máscara e a matriz que leva da página à imagem

    def tem(self, x: float, y: float) -> bool:
        c = self.caixa
        if not (c[0] <= x <= c[2] and c[1] <= y <= c[3]) or (self.traco and self._distancia(x, y) > 0):
            return False
        for f in self.formas:
            if not f.dentro(x, y):
                return False
        return True

    def _distancia(self, x: float, y: float) -> float:
        """Do ponto ao traço; zero ou menos se está nele."""
        ax, ay, ux, uy, comprimento, metade, ponta, redonda = self.traco
        x, y = x - ax, y - ay
        ao_lado, ao_longo = abs(x * uy - y * ux), x * ux + y * uy
        alem = max(-ao_longo, ao_longo - comprimento)
        if redonda and alem > 0:
            return math.hypot(ao_lado, alem) - metade
        return max(ao_lado - metade, alem - ponta)

    def lado(self, caixa: Caixa) -> bool | None:
        """A caixa está toda dentro da área (True), toda fora (False) ou em parte (None)?"""
        c, (x0, y0, x1, y1) = self.caixa, caixa
        if c[0] >= x1 or c[2] <= x0 or c[1] >= y1 or c[3] <= y0:
            return False
        lado: bool | None = True
        if self.traco:
            if self._distancia((x0 + x1) / 2, (y0 + y1) / 2) > math.hypot(x1 - x0, y1 - y0) / 2:
                return False
            if any(self._distancia(x, y) > 0 for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))):
                return None
        if self.formas:
            lado = _lado(self.formas, caixa)
        return lado if not lado or (c[0] <= x0 and c[1] <= y0 and x1 <= c[2] and y1 <= c[3]) else None

    def no_ponto(self, x: float, y: float) -> "_Area | None":
        """A área com a tinta que ela tem ali; None se não pinta nada."""
        if not self.tem(x, y):
            return None
        if self.mascara is None:
            return self
        mascara, m = self.mascara
        return self._nivel(mascara.em(*_aplicar(m, x, y)) if mascara.abrir() else None)

    def na_caixa(self, caixa: Caixa) -> tuple["_Area | None", bool]:
        """A área como é onde mais pinta dentro da caixa, e se é assim na caixa toda."""
        if self.mascara is None:
            return self, True
        mascara, m = self.mascara
        if not mascara.abrir():
            return self._nivel(None), True
        menor, maior = mascara.entre(*_envelope(_pontos_da_caixa(m, *caixa)))
        return self._nivel(maior), maior - menor < 13

    def _nivel(self, valor: int | None) -> "_Area | None":
        """A área onde a máscara vale isso; None, quando ela não pôde ser aberta."""
        if valor not in self._niveis:
            cor, alfa, mistura = self.tinta if valor is not None else (None, 1.0, "/Normal")
            alfa *= 1 if valor is None else valor / 255
            cobre = self.cobre and valor is not None and alfa >= 0.95
            if self.cobre and not cobre and valor is not None and valor > MEIO_CHEIO and self.mascara[0].por_quadrado:
                cobre = None                      # a tinta pode estar toda em cima da letra, ou toda ao lado
            self._niveis[valor] = _Area(self.caixa, (), (cor, alfa, mistura), cobre, True, self.provavel) if alfa > 0.02 else None
        return self._niveis[valor]


def _amostra(a: _Area, quantas: int) -> Iterator[tuple[float, float, float, float, float]]:
    """Pontos de uma das áreas que formam uma letra: onde estão, metade da largura e da altura do pedaço que cada um representa, e a tinta dele."""
    if a.traco:                              # por cima do próprio traço, que é fino
        x, y, ux, uy, comprimento, metade, ponta, _ = a.traco
        n, inteiro = max(2, min(8, 512 // quantas)), comprimento + 2 * ponta
        for k in range(n):
            s = (k + 0.5) / n * inteiro - ponta
            yield x + ux * s, y + uy * s, abs(ux) * inteiro / n / 2 + abs(uy) * metade, abs(uy) * inteiro / n / 2 + abs(ux) * metade, 2 * metade * inteiro / n
        return
    x0, y0, x1, y1 = _cruza(a.caixa, PERTO)
    if x0 < x1 and y0 < y1:
        n = max(3, min(12, math.isqrt(1024 // quantas)))
        dx, dy = (x1 - x0) / n, (y1 - y0) / n
        for k in range(n * n):
            yield x0 + (k % n + 0.5) * dx, y0 + (k // n + 0.5) * dy, dx / 2, dy / 2, dx * dy


class _Areas:
    """As áreas pintadas, achadas pelo lugar na página: um desenho técnico tem dezenas de milhares."""
    FAIXA, CELULA = 24.0, 8.0

    def __init__(self, areas: list[_Area], doc: "_Documento") -> None:
        self.todas, self._doc = areas, doc
        self._faixas: dict[int, list[int]] = {}
        self._grandes: list[int] = []
        self._finos: list[int] = []
        self._cores: set[Cor] = set()
        self._celula = self.CELULA
        self._malha: dict[tuple[int, int], tuple] | None = None
        for i, a in enumerate(areas):
            if a.fino:
                if a.tinta[0]:   # o de padrão ou degradê não cobre nem serve de fundo
                    self._finos.append(i)
                    if len(self._cores) < 50:   # um degradê feito de fios tem milhares
                        self._cores.add(a.tinta[0])
                continue
            de, ate = _faixas_de(a.caixa[1], a.caixa[3], self.FAIXA)
            if ate - de > 8:
                self._grandes.append(i)
            else:
                for k in range(de, ate + 1):
                    self._faixas.setdefault(k, []).append(i)

    def perto(self, caixa: Caixa) -> list[int]:
        """As que tocam a caixa, menos os traços finos."""
        de, ate = _faixas_de(caixa[1], caixa[3], self.FAIXA)
        faixas = range(de, ate + 1) if ate - de < len(self._faixas) else [k for k in self._faixas if de <= k <= ate]
        return sorted(set(self.afinar(self._grandes + [i for k in faixas for i in self._faixas.get(k, ())], caixa)))

    def afinar(self, indices: Iterable[int], caixa: Caixa) -> list[int]:
        x0, y0, x1, y1 = caixa
        return [i for i in indices if (c := self.todas[i].caixa)[0] <= x1 and c[2] >= x0 and c[1] <= y1 and c[3] >= y0]

    def finos(self, p: "_Peca", caixa: Caixa, sem_fundo: bool) -> list[int]:
        """Os traços finos que podem mudar o que se vê da peça: os que vêm depois dela e, dos que vêm antes, os da cor dela, ou todos se ela não tem
        fundo que a mostre. Um ou dois não servem de fundo, mas podem cobrir a letra miúda."""
        if len(self._finos) < (3 if sem_fundo else 1):
            return []
        parecidas: dict[Cor, bool] = {}

        def pesa(cor: Cor) -> bool:
            if cor not in parecidas:
                parecidas[cor] = sem_fundo or any(c and _contraste(c, cor) < CONTRASTE_FRACO for c in p.cores)
            return parecidas[cor]

        if self._finos[-1] < p.ordem and len(self._cores) < 50 and not any(map(pesa, self._cores)):
            return []
        if self._malha is None:
            self._tecer()
        celulas = []
        # Para a letra clara, meia trama já mostra um pedaço dela; e um traço que cobre a letra miúda pinta só uma parte do quadrado.
        basta, minimo = False, DENSIDADE / 2 if sem_fundo else min(DENSIDADE, p.altura / 2 / self._celula)
        for indices, somas, cores in self._celulas(caixa):
            k = bisect_left(indices, p.ordem)
            parecida = sum(tinta for cor, tinta in cores.items() if pesa(cor)) if k else 0.0
            basta = basta or parecida + somas[-1] - (somas[k - 1] if k else 0.0) >= minimo
            celulas.append((indices, k, parecida))
        if not basta:
            return []
        achados = {i for indices, k, _ in celulas for i in indices[k:]}
        achados.update(i for indices, k, parecida in celulas if parecida for i in indices[:k] if pesa(self.todas[i].tinta[0]))
        return sorted(achados)

    def _celulas(self, caixa: Caixa) -> list[tuple]:
        (de, ate), (baixo, alto) = (_faixas_de(caixa[k] - 1, caixa[k + 2] + 1, self._celula) for k in (0, 1))
        if (ate - de) * (alto - baixo) > len(self._malha):
            return [c for (x, y), c in self._malha.items() if de <= x <= ate and baixo <= y <= alto]
        return [c for x in range(de, ate + 1) for y in range(baixo, alto + 1) if (c := self._malha.get((x, y)))]

    def _tecer(self) -> None:
        """Em cada quadrado da página, os traços finos que passam por ele, quanto dele pintam somados um a um e quanto pinta cada cor."""
        malha: dict[tuple[int, int], tuple[list[int], list[float], dict]] = {}
        ao_todo = sum(math.hypot(c[2] - c[0], c[3] - c[1]) for c in (self.todas[i].caixa for i in self._finos))
        lado = self._celula = max(self.CELULA, ao_todo * 2_000 / self._doc.max_memoria)   # com linhas demais, os quadrados crescem, e não a memória
        passo = 0.7 * lado
        for n, i in enumerate(self._finos):
            if not n & 255:
                self._doc.conferir_prazo()
            a, antes = self.todas[i], len(malha)
            (x0, y0, x1, y1), (ax, ay, ux, uy, comprimento, metade, _, _) = a.caixa, a.traco
            de, ate = 0.0, comprimento
            for p, u, menor, maior in ((ax, ux, x0, x1), (ay, uy, y0, y1)):   # só o que está à vista
                if abs(u) > 1e-6:
                    k, z = sorted(((menor - p) / u, (maior - p) / u))
                    de, ate = max(de, k), min(ate, z)
            pedacos = max(1, math.ceil((ate - de) / passo))
            trecho = max(0.0, ate - de) / pedacos
            tinta, cor = 2 * metade * trecho / lado ** 2, a.tinta[0]
            for k in range(pedacos):
                t = de + (k + 0.5) * trecho
                onde = int((ax + ux * t) // lado), int((ay + uy * t) // lado)
                celula = malha.get(onde)
                if celula is None:
                    malha[onde] = [i], [tinta], {cor: tinta}
                    continue
                indices, somas, cores = celula
                if indices[-1] == i:
                    somas[-1] += tinta
                else:
                    indices.append(i)
                    somas.append(somas[-1] + tinta)
                cores[cor] = cores.get(cor, 0.0) + tinta
            self._doc.ocupar(CELULA * (len(malha) - antes) + PONTO // 2 * pedacos)
        self._malha = malha

    def riscos(self, finos: list[int], caixa: Caixa, parte: float = 0.0) -> list[int]:
        """Os traços finos que passam por este pedaço, se todos juntos têm tinta para pintar essa parte dele."""
        x0, y0, x1, y1 = caixa
        x, y, raio = (x0 + x1) / 2, (y0 + y1) / 2, math.hypot(x1 - x0, y1 - y0) / 2
        passam, tinta = [], 0.0
        for i in finos:
            ax, ay, ux, uy, comprimento, metade, ponta, _ = self.todas[i].traco
            if abs((x - ax) * uy - (y - ay) * ux) >= raio + metade:
                continue
            de, ate = -ponta, comprimento + ponta     # a parte do traço que cai dentro da caixa
            for p, u, menor, maior in ((ax, ux, x0 - metade, x1 + metade), (ay, uy, y0 - metade, y1 + metade)):
                if abs(u) > 1e-6:
                    a, b = (menor - p) / u, (maior - p) / u
                    de, ate = max(de, min(a, b)), min(ate, max(a, b))
                elif not menor <= p <= maior:
                    ate = -math.inf
            if ate >= de:
                passam.append(i)
                tinta += 2 * metade * (ate - de)
        return passam if tinta >= parte * (x1 - x0) * (y1 - y0) else []


class _Estado:
    """Estado gráfico que o q guarda e o Q devolve."""
    __slots__ = ("ctm", "clip", "recortes", "fonte", "corpo", "tc", "tw", "th", "tl", "ts", "tr", "espaco", "espaco_traco", "cor", "cor_traco",
                 "alfa", "alfa_traco", "alfa_grupo", "mistura", "mascara", "largura", "ponta", "tracejado", "letras_recorte")

    def __init__(self, clip: Caixa) -> None:
        self.ctm, self.clip = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), clip
        self.recortes: tuple[_Forma, ...] = ()   # os que não são um retângulo
        self.fonte: _Fonte | None = None
        self.corpo, self.tc, self.tw, self.th, self.tl, self.ts, self.tr = 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0
        self.espaco = self.espaco_traco = CINZA
        self.cor: Cor | None = (0.0, 0.0, 0.0)
        self.cor_traco: Cor | None = (0.0, 0.0, 0.0)
        self.alfa = self.alfa_traco = self.alfa_grupo = 1.0
        self.mistura, self.mascara, self.largura, self.ponta, self.tracejado = "/Normal", False, 1.0, 0, False
        self.letras_recorte: tuple[tuple[_Peca, ...], ...] = ()   # de cada BT, as letras que recortam o que vem depois do ET (Tr 4 a 7)

    def copia(self) -> "_Estado":
        novo = _Estado.__new__(_Estado)
        for nome in _Estado.__slots__:
            setattr(novo, nome, getattr(self, nome))
        return novo


class _Peca:
    """O texto de um comando de mostrar, com o que é preciso para achar cada letra dele depois."""
    __slots__ = ("texto", "itens", "ini", "fim", "m", "corpo", "th", "ts", "tc", "tw", "fonte", "ordem", "clip", "recortes", "letras_recorte",
                 "motivos", "duvidas", "cores", "alfa", "mistura", "altura", "largura_letra", "sem_mapa", "codigos", "apertada", "trocado")

    def ponto(self, u: float, v: float) -> tuple[float, float]:
        return _aplicar(self.m, u, v)

    def caixa(self, u0: float, u1: float, baixo: float = 0.0, alto: float = CAIXA_ALTA) -> Caixa:
        y0, y1 = self.ts + baixo * self.corpo, self.ts + alto * self.corpo
        a, b, c, d, e, f = self.m
        if b or c:
            return _envelope(_pontos_da_caixa(self.m, u0, y0, u1, y1))
        x0, x1, y0, y1 = a * u0 + e, a * u1 + e, d * y0 + f, d * y1 + f
        return (x0 if x0 < x1 else x1), (y0 if y0 < y1 else y1), (x1 if x0 < x1 else x0), (y1 if y0 < y1 else y0)

    def letras(self) -> list[tuple[str, float, float]]:
        """(texto, começo, fim) de cada letra, em unidades do texto. O texto substituto não tem letra por letra."""
        if self.trocado:
            return [(self.texto, self.ini, self.fim)]
        saida: list[tuple[str, float, float]] = []
        u, ultimo = 0.0, None
        for item in self.itens:
            if not isinstance(item, bytes):
                u -= item / 1000 * self.corpo * self.th
                continue
            for codigo in self.fonte.separar(item):
                texto, largura, _ = self.fonte[codigo]
                if ultimo is not None and self._separa(u - ultimo):
                    saida.append((" ", ultimo, u))
                depois = u + (largura * self.corpo + self.tc + (self.tw if codigo == " " and self.fonte.simples else 0)) * self.th
                saida.append((texto, u, depois))
                u = ultimo = depois
        return saida

    def tamanho(self, ini: float, fim: float) -> float:
        """A largura da letra desenhada, na página: sem o espaço que o arquivo põe ou tira depois dela, nem o exagero da fonte que não diz qual é."""
        largura = abs(fim - ini - self.tc * self.th) * math.hypot(self.m[0], self.m[1])
        return min(largura, 0.6 * self.largura_letra) if largura > 0.1 * self.largura_letra else 0.5 * self.largura_letra

    def _separa(self, folga: float) -> bool:
        return folga * (1 if self.corpo * self.th >= 0 else -1) > FOLGA_PALAVRA * abs(self.corpo * self.th) * self.fonte.escala


class _Corrida:
    """Unidades escritas uma depois da outra na mesma linha, e onde nela, a contar do começo, cada uma começa e acaba."""
    __slots__ = ("x", "y", "ux", "uy", "altura", "comecos", "fins", "unidades")

    def __init__(self, x: float, y: float, ux: float, uy: float) -> None:
        self.x, self.y, self.ux, self.uy, self.altura = x, y, ux, uy, 0.0
        self.comecos: list[float] = []
        self.fins: list[float] = []
        self.unidades: list[int] = []

    def _lugar(self, x: float, y: float) -> float:
        return (x - self.x) * self.ux + (y - self.y) * self.uy

    def junto(self, x: float, y: float, ux: float, uy: float, altura: float) -> bool:
        """É a mesma linha de base?"""
        return ux * self.ux + uy * self.uy > 0.97 and abs((y - self.y) * self.ux - (x - self.x) * self.uy) < MESMA_LINHA * altura

    def continua(self, x: float, y: float, ux: float, uy: float, altura: float, folga: float) -> bool:
        return self.junto(x, y, ux, uy, altura) and self._lugar(x, y) >= self.fins[-1] - folga

    def por(self, x: float, y: float, comprimento: float, altura: float, unidade: int) -> None:
        self.comecos.append(self._lugar(x, y))
        self.fins.append(self.comecos[-1] + comprimento)
        self.unidades.append(unidade)
        self.altura = max(self.altura, altura)

    def entre(self, x: float, y: float, comprimento: float, folga: float) -> list[int]:
        """As unidades que estão onde cai outra, que começa em `x`, `y`."""
        de = self._lugar(x, y)
        return self.unidades[bisect_right(self.fins, de + folga):bisect_left(self.comecos, de + comprimento - folga)]


class _Fila:
    """As letras de uma unidade, pelo lugar que ocupam na linha dela, e as outras que caem no lugar de cada uma, com a resposta a "é de cor
    parecida?": "" é outra igual."""
    __slots__ = ("letras", "lugares", "eixo", "maior")

    def __init__(self, p: _Peca, letras: list[tuple[str, float, float]]) -> None:
        tamanho = math.hypot(p.m[0], p.m[1])
        a, b = self.eixo = p.m[0] / tamanho, p.m[1] / tamanho
        self.letras: list[tuple] = []        # o lugar na linha, o meio na página, a largura, a altura, o texto e as outras
        for texto, ini, fim in letras:
            if texto.isalnum():
                largura = p.tamanho(ini, fim)
                x, y = p.ponto(ini + math.copysign(largura / 2 / tamanho, p.corpo * p.th), p.ts)
                self.letras.append((x * a + y * b, x, y, largura, p.altura, texto, {texto: True}))
        self.letras.sort(key=itemgetter(0))
        self.lugares, self.maior = [letra[0] for letra in self.letras], max((letra[3] for letra in self.letras), default=0.0)

    def perto(self, x: float, y: float, largura: float) -> list[tuple]:
        lugar, alcance = x * self.eixo[0] + y * self.eixo[1], max(largura, self.maior) / 2
        de = bisect_left(self.lugares, lugar - alcance)
        return self.letras[de:min(de + VIZINHAS, bisect_right(self.lugares, lugar + alcance))]


class _Unidade:
    """Uma peça, ou o pedaço dela que tem aparência própria."""
    __slots__ = ("texto", "peca", "ini", "fim", "motivos", "certeza", "sob_imagem", "de", "ate")

    def __init__(self, texto: str, peca: _Peca, ini: float, fim: float, aparencia: tuple, de: int = 0) -> None:
        self.texto, self.peca, self.ini, self.fim = texto, peca, ini, fim
        self.motivos, self.certeza, self.sob_imagem = aparencia
        self.de, self.ate = de, None      # quais letras da peça são dela; None: até o fim

    @property
    def codigos(self) -> int:
        return self.peca.codigos if self.ate is None else self.ate - self.de

    @property
    def escondida(self) -> bool:
        return esconde(self.motivos, self.certeza)

    @property
    def falta(self) -> int:
        """0: a pessoa a vê; 1: não se sabe; 2: não a vê."""
        return 2 if self.escondida else self.certeza == "indeterminada"


# ------------------------------------------------------------------ o documento
class _PaginaPesada(Exception):
    """O que se guarda da página passou do limite: ela fica sem ler, e as outras não."""


class _Documento:
    """O que se guarda de uma página para outra: fontes, desenhos repetidos, imagens e camadas."""

    def __init__(self, leitor: Any, fim: float, max_letras: int, max_memoria: int) -> None:
        self.leitor, self.fim, self.max_letras, self.max_memoria = leitor, fim, max_letras, max_memoria
        self.memoria = 0                     # do que se guardou da página até agora
        self.guardada = 0                    # das fontes e dos desenhos, que passam de uma página para outra
        self.resta_medir = TEMPO_DAS_LETRAS * (fim - time.monotonic())
        self.nivel_da_letra = 0                  # letra desenhada com outra, e esta com mais outra
        self.a_rever: dict[int, _Fonte] = {}
        self._fontes: dict[Any, _Fonte] = {}
        self._desenhos: dict[Any, glifos.Fonte | None] = {}
        self._xobjetos: dict[Any, DictionaryObject] = {}
        self._comandos: dict[Any, list] = {}
        self._imagens: dict[Any, tuple] = {}
        self._mascaras: list[_Mascara] = []
        self._presos: list[Any] = []   # objetos diretos cujo id() virou chave
        self.raiz = _dic(leitor.trailer.get("/Root"))
        self.padroes: dict[Any, bool] = {}   # se o desenho do padrão tem texto
        self.camadas_ilegiveis = False
        try:
            self._desligadas, self._base_desligada, self._ligadas = self._camadas()
        except Exception:
            self._desligadas, self._base_desligada, self._ligadas, self.camadas_ilegiveis = set(), False, set(), True

    def conferir_prazo(self) -> None:
        if time.monotonic() >= self.fim:
            raise _extenso("a leitura demorou demais")

    def ocupar(self, tamanho: int) -> None:
        self.memoria += tamanho
        if self.memoria > self.max_memoria:
            raise _PaginaPesada

    def nova_pagina(self) -> None:
        for fonte in self.a_rever.values():
            fonte.rever()
        self.a_rever = {}
        if self.guardada > self.max_memoria // 4:   # o que ainda for usado se lê de novo
            self._fontes, self._desenhos, self._comandos, self.guardada = {}, {}, {}, 0
        self.memoria = self.guardada

    def guardar(self, tamanho: int) -> None:
        self.ocupar(tamanho)
        self.guardada += tamanho

    def conferir_letras(self, letras: int) -> None:
        if letras > self.max_letras:
            raise ErroPdf("texto_grande", letras_demais(self.max_letras))

    def _chave(self, bruto: Any) -> Any:
        if not isinstance(bruto, IndirectObject):
            self._presos.append(bruto)
        return _chave(bruto)

    def fonte(self, bruto: Any, recursos: "_Recursos | None" = None) -> _Fonte:
        chave = _chave(bruto) if bruto is not None else None
        if chave not in self._fontes:
            try:
                fonte = _Fonte(_dic(bruto), self, recursos)
            except MemoryError:
                raise
            except LimitReachedError:
                raise _PaginaPesada from None
            except Exception:   # fonte quebrada: as letras contam como sem mapa, e não como texto
                fonte = _Fonte(DictionaryObject({NameObject("/Subtype"): NameObject("/Type0"), NameObject("/Encoding"): NameObject("/Identity-H")}))
            self.guardar(fonte.tamanho)
            self._fontes[self._chave(bruto) if bruto is not None else None] = fonte
        return self._fontes[chave]

    def desenhos(self, bruto: Any) -> glifos.Fonte | None:
        """O arquivo que desenha as letras, que várias fontes podem ter em comum. None: é dos que não se leem."""
        chave = _chave(bruto)
        if chave not in self._desenhos:
            fluxo = _obj(bruto)
            dados = fluxo.get_data()
            _largar([fluxo])
            if len(dados) > MAX_FONTE:
                raise ValueError("fonte grande demais")
            try:
                fonte = glifos.abrir(dados)
                self.guardar(len(dados) + fonte.peso)
            except glifos.NaoSeLe:
                fonte = None
            self._desenhos[self._chave(bruto)] = fonte
        return self._desenhos[chave]

    def xobjeto(self, bruto: Any) -> DictionaryObject:
        """O dicionário do desenho. Da imagem, sem trazer o conteúdo dela à memória."""
        if not isinstance(bruto, IndirectObject):
            return _dic(bruto)
        chave = _chave(bruto)
        if chave not in self._xobjetos:
            try:
                d = so_o_dicionario(bruto)[0]
            except Exception:   # dentro de um fluxo de objetos ou fora do lugar que o índice diz: o pypdf que procure
                d = _dic(bruto)
            self._xobjetos[chave] = d
        return self._xobjetos[chave]

    def abrir(self, conteudo: Any) -> tuple[list, int, int]:
        """Os comandos de um conteúdo, o tamanho dele e quanto ocupam, contado antes que ocupem: cada nome ou número vira um objeto."""
        fluxo = ContentStream(conteudo, self.leitor, "bytes")
        dados = fluxo._data
        ocupam = SINAL * (len(dados) - len(dados.translate(None, _SEPARADORES)))
        self.ocupar(ocupam)
        return fluxo.operations, len(dados), ocupam

    def comandos(self, bruto: Any) -> tuple[list, int, int]:
        """Os comandos do desenho, o tamanho dele e quanto se devolve ao acabar. Se já estavam guardados, os dois são 0."""
        chave = _chave(bruto)
        if chave in self._comandos:
            return self._comandos[chave], 0, 0
        comandos, tamanho, ocupam = self.abrir(_obj(bruto))
        if self.guardada + ocupam <= self.max_memoria // 8:    # o papel timbrado
            self.guardada += ocupam
            self._comandos[self._chave(bruto)] = comandos
            ocupam = 0
        return comandos, tamanho, ocupam

    # -------- imagens
    def imagem(self, bruto: Any, d: DictionaryObject) -> tuple[bool, Cor | None, float, _Mascara | None]:
        """(se tem desenho, a cor se é de uma só, a opacidade, a máscara se a opacidade muda de um ponto a outro)."""
        chave = _chave(bruto)
        if chave not in self._imagens:
            self._imagens[self._chave(bruto)] = self.examinar(bruto, d)
        return self._imagens[chave]

    def examinar(self, bruto: Any, d: DictionaryObject) -> tuple[bool, Cor | None, float, _Mascara | None]:
        try:
            if d.get("/ImageMask"):
                return True, None, 1.0, _Mascara(self, bruto, d)
            alfa, mascara = 1.0, None
            if d.get("/SMaskInData"):   # a transparência está dentro do JPX, que não é aberto
                mascara = _Mascara(self, None, d)
            elif isinstance(_obj(dela := _bruto(d, "/SMask")), StreamObject):
                dic = self.xobjeto(dela)
                if cor := self._cor_unica(dela, dic):
                    alfa = cor[0]
                else:
                    mascara = _Mascara(self, dela, dic)
            elif isinstance(_obj(dela := _bruto(d, "/Mask")), StreamObject):
                mascara = _Mascara(self, dela, self.xobjeto(dela))
            elif faixa := _lista(dela):
                mascara = _Mascara(self, bruto, d, [int(v) for v in faixa])
            cor = self._cor_unica(bruto, d)
            return cor is None, cor, alfa, mascara
        except Exception:   # imagem que não se consegue abrir: vale como foto
            return True, None, 1.0, None

    def guardar_mascara(self, mascara: _Mascara) -> None:
        """As máscaras abertas ocupam a memória de uma imagem grande, e não a de todas as do documento."""
        self._mascaras.append(mascara)
        while len(self._mascaras) > 1 and sum(len(m.dados) for m in self._mascaras) > MAX_IMAGEM:
            self._mascaras.pop(0).dados = None

    @staticmethod
    def _cor_unica(bruto: Any, d: DictionaryObject) -> Cor | None:
        """Uma imagem lisa se comprime mais de cem vezes: só essas são abertas."""
        espaco, bits = _espaco(d.get("/ColorSpace")), d.get("/BitsPerComponent")
        if not espaco.n or bits not in (1, 8) or (bits == 1 and espaco.n > 1) or _obj(d.get("/Decode")) is not None:
            return None
        tamanho = int(d["/Height"]) * ((int(d["/Width"]) * espaco.n * bits + 7) // 8)
        if tamanho > 4096 and (int(_obj(d.get("/Length")) or 0) * 100 > tamanho or _filtros(d) & {"/ASCII85Decode", "/ASCIIHexDecode"}):   # estes são lentos
            return None
        try:
            dados = _dados_da_imagem(bruto, d, tamanho)
        except Exception:
            return None
        ponto = dados[:espaco.n] if bits == 8 else dados[:1]
        if dados != ponto * (tamanho // len(ponto)) or (bits == 1 and ponto not in (b"\x00", b"\xff")):
            return None
        if espaco.tipo == "indice":
            return espaco.rgb([ponto[0] if bits == 8 else ponto[0] & 1])
        return espaco.de_bytes(ponto)

    # -------- camadas (Optional Content)
    def _camadas(self) -> tuple[set, bool, set]:
        """As camadas desligadas na tela, se o padrão é desligada, e as ligadas uma a uma."""
        propriedades = _dic(self.raiz.get("/OCProperties"))
        d = _dic(propriedades.get("/D"))
        desligadas = {_chave(x) for x in _lista(d.get("/OFF"))}
        ligadas = {_chave(x) for x in _lista(d.get("/ON"))}
        for regra in _lista(d.get("/AS")):
            regra = _dic(regra)
            if regra.get("/Event") == "/View":
                for grupo in _lista(regra.get("/OCGs")):
                    estado = _dic(_dic(_dic(grupo).get("/Usage")).get("/View")).get("/ViewState")
                    if estado == "/OFF":
                        desligadas.add(_chave(grupo))
                    elif estado == "/ON":
                        desligadas.discard(_chave(grupo))
                        ligadas.add(_chave(grupo))
        return desligadas, d.get("/BaseState") == "/OFF", ligadas

    def desligada(self, bruto: Any) -> bool:
        d = _dic(bruto)
        if d.get("/Type") != "/OCMD":
            return _chave(bruto) in self._desligadas or (self._base_desligada and d.get("/Type") == "/OCG" and _chave(bruto) not in self._ligadas)
        if (expressao := _lista(d.get("/VE"))):
            return not self._expressao(expressao, [MAX_PARTES_EXPRESSAO])
        grupos = _bruto(d, "/OCGs")
        grupos = [g for g in (_lista(grupos) or [grupos]) if _obj(g) is not None]
        if not grupos:
            return False
        ligados = [not self.desligada(g) for g in grupos if _dic(g).get("/Type") != "/OCMD"]
        regra = {"/AllOn": all(ligados), "/AnyOff": not all(ligados), "/AllOff": not any(ligados)}
        return not regra.get(d.get("/P"), any(ligados))

    def _expressao(self, e: Any, resta: list[int]) -> bool:
        """`resta`: quantas partes ainda se examinam; uma expressão que chama a si mesma não teria fim."""
        resta[0] -= 1
        partes = _lista(e)
        if resta[0] < 0 or _dic(e).get("/Type") == "/OCMD":
            return True
        if not partes:
            return not self.desligada(e)
        valores = [self._expressao(x, resta) for x in partes[1:]]
        return {"/And": all(valores), "/Or": any(valores), "/Not": not any(valores)}.get(partes[0], True)


class _Recursos:
    """Os nomes que o conteúdo usa. O que falta num desenho é procurado na página, como fazem os leitores."""

    def __init__(self, dic: DictionaryObject, pai: "_Recursos | None" = None) -> None:
        self._dic, self._pai = dic, pai
        self._grupos: dict[str, DictionaryObject] = {}
        self._espacos: dict[str, _Espaco] = {}

    def bruto(self, grupo: str, nome: str) -> Any:
        if grupo not in self._grupos:
            self._grupos[grupo] = _dic(self._dic.get(grupo))
        achado = _bruto(self._grupos[grupo], nome)
        return achado if achado is not None or self._pai is None else self._pai.bruto(grupo, nome)

    def espaco(self, nome: str) -> _Espaco:
        if nome not in self._espacos:
            try:
                self._espacos[nome] = _POR_NOME.get(nome) or _espaco(self.bruto("/ColorSpace", nome))
            except _ERROS_DE_COMANDO:
                self._espacos[nome] = DESCONHECIDO
        return self._espacos[nome]


# ------------------------------------------------------------------ interpretação de uma página
class _Interprete:
    def __init__(self, doc: _Documento, media: Caixa, visivel: Caixa, unidade: float = 1.0) -> None:
        self.doc, self.media, self.visivel, self.unidade = doc, media, visivel, unidade
        self.pecas: list[_Peca] = []
        self.areas: list[_Area] = []
        self.substitutos: list[tuple[int, int, str]] = []   # /ActualText: primeira peça, última e o texto
        self.e = _Estado((-math.inf, -math.inf, math.inf, math.inf))
        self.tm = self.tlm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        self.rec = _Recursos(DictionaryObject())
        self.desligadas = 0                  # marcas de camada desligada abertas
        self.oculta = False                  # anotação que não aparece
        self.anotacao = ""                   # o tipo da anotação que está sendo desenhada
        self.nem_todos = False               # o que se pinta agora só alguns leitores mostram
        self.fio = 0.0                       # a largura do traço mais fino, se até ele conta
        self.pintados: list[tuple] = []      # o que as anotações pintam: as caixas, quantas letras cabem em cada uma e as cores
        self.tracos = 0
        self.comandos = self.conteudo = self.letras = 0
        self.falhou_desenho = self.falhou_texto = self.texto_em_padrao = False
        self._pilha: list[_Estado] = []
        self._marcas: list[tuple[bool, str, int]] = []
        self._abertos: list[Any] = []
        self._caminho: list[list[tuple[float, float]]] = []
        self._recorte: str | None = None
        self._letras_do_bloco: list[_Peca] = []
        self._medida: tuple[_Peca | None, list] = (None, [])
        self._caixas_dos_blocos: dict[int, list[Caixa]] = {}

    # -------- execução
    def executar(self, comandos: list, recursos: _Recursos) -> None:
        antes, self.rec = self.rec, recursos
        for i, (operandos, comando) in enumerate(comandos):
            tratar = _COMANDOS.get(comando)
            if tratar is None:
                if not i & 1023:
                    self.doc.conferir_prazo()
                continue
            self.doc.conferir_prazo()         # um só pode custar muito: a fonte ou o /ActualText de dezenas de megabytes
            try:
                tratar(self, operandos)
            except _ERROS_DE_COMANDO:   # comando malfeito: os leitores também o pulam
                if comando in (b"Tj", b"TJ", b"'", b'"'):
                    self.falhou_texto = self.falhou_texto or any(isinstance(o, (bytes, list)) and o for o in operandos)
                elif comando == b"Do":
                    self.falhou_desenho = True
                elif comando == b"BDC":   # o EMC dela ainda vem
                    self._marcas.append((False, "", 0))
        self.comandos += len(comandos)
        if self.comandos > MAX_COMANDOS_PAGINA:
            raise _PaginaPesada
        self.rec = antes

    def desenho(self, bruto: Any, d: DictionaryObject, matriz: tuple | None = None) -> None:
        """Um Form XObject. `matriz` é a que põe a aparência de uma anotação no lugar dela."""
        chave = _chave(bruto)
        if chave in self._abertos:
            return
        if len(self._abertos) >= MAX_NIVEIS:
            self.falhou_desenho = True
            return
        try:
            comandos, tamanho, ocupam = self.doc.comandos(bruto)
        except LimitReachedError:
            raise _PaginaPesada from None
        except (_PaginaPesada, MemoryError):
            raise
        except Exception:
            self.falhou_desenho = True
            return
        self.conteudo += tamanho
        if self.conteudo > MAX_CONTEUDO_PAGINA:
            raise _PaginaPesada
        guardado = self.e, self.tm, self.tlm, self._pilha, self._marcas, self._caminho, self.desligadas, self.rec
        e = self.e = self.e.copia()
        self._pilha, self._marcas, self._caminho = [], [], []
        self._abertos.append(chave)
        try:
            if matriz:
                e.ctm = _vezes(matriz, e.ctm)
            propria = _lista(d.get("/Matrix"))
            if len(propria) == 6:
                e.ctm = _vezes(tuple(float(v) for v in propria), e.ctm)
            caixa = _lista(d.get("/BBox"))
            if len(caixa) == 4:
                self._recortar([_pontos_da_caixa(e.ctm, *_cantos(caixa))], False)
            if _obj(d.get("/Group")) is not None:
                e.alfa_grupo, e.alfa, e.alfa_traco = e.alfa_grupo * e.alfa, 1.0, 1.0
            recursos = _obj(d.get("/Resources"))
            self.executar(comandos, _Recursos(recursos, self.rec) if isinstance(recursos, DictionaryObject) else self.rec)
        finally:
            self._abertos.pop()
            self.doc.ocupar(-ocupam)
            self.e, self.tm, self.tlm, self._pilha, self._marcas, self._caminho, self.desligadas, self.rec = guardado

    # -------- estado
    def _q(self, _: list) -> None:
        self.doc.ocupar(ESTADO)
        self._pilha.append(self.e)
        self.e = self.e.copia()

    def _Q(self, _: list) -> None:
        if self._pilha:
            self.doc.ocupar(-ESTADO)
            self.e = self._pilha.pop()

    def _cm(self, o: list) -> None:
        self.e.ctm = _vezes(tuple(float(v) for v in o[:6]), self.e.ctm)

    def _w(self, o: list) -> None:
        self.e.largura = float(o[0])

    def _J(self, o: list) -> None:
        self.e.ponta = int(o[0])

    def _d(self, o: list) -> None:
        self.e.tracejado = any(_obj(v) for v in (_lista(o[0]) * 2)[1::2])   # sem vãos, a linha é cheia

    def _gs(self, o: list) -> None:
        e, d = self.e, _dic(self.rec.bruto("/ExtGState", o[0]))
        for nome, valor in d.items():
            valor = _obj(valor)
            if nome == "/ca":
                e.alfa = float(valor)
            elif nome == "/CA":
                e.alfa_traco = float(valor)
            elif nome == "/BM":
                e.mistura = str(_obj(valor[0]) if isinstance(valor, ArrayObject) else valor).replace("/Compatible", "/Normal")
            elif nome == "/SMask":
                e.mascara = isinstance(valor, DictionaryObject)
            elif nome == "/LW":
                e.largura = float(valor)
            elif nome == "/LC":
                e.ponta = int(valor)
            elif nome == "/D":
                self._d(valor)
            elif nome == "/Font" and len(_lista(valor)) == 2:
                e.fonte, e.corpo = self.doc.fonte(valor[0], self.rec), float(_obj(valor[1]))

    # -------- cor
    def _cor(self, espaco: _Espaco, valores: list, traco: bool) -> None:
        if espaco is PADRAO and valores:
            self._olhar_padrao(valores[-1])
        cor = espaco.rgb([v for v in valores if not isinstance(v, NameObject)])
        if traco:
            self.e.espaco_traco, self.e.cor_traco = espaco, cor
        else:
            self.e.espaco, self.e.cor = espaco, cor

    def _olhar_padrao(self, nome: Any) -> None:
        """O texto dentro de um padrão não é lido (o lugar dele depende do ladrilho), mas há programa que o lê: a página é avisada."""
        bruto = self.rec.bruto("/Pattern", nome)
        chave = _chave(bruto)
        if chave not in self.doc.padroes and isinstance(_obj(bruto), StreamObject):
            self.doc.padroes[self.doc._chave(bruto)] = False
            t = _Interprete(self.doc, self.media, self.visivel)
            t.rec, t._abertos = self.rec, self._abertos
            try:
                t.desenho(bruto, _dic(bruto))
            except _PaginaPesada:             # a página seguinte pode caber
                del self.doc.padroes[chave]
                raise
            self.conteudo += t.conteudo
            self.comandos += t.comandos
            self.falhou_desenho = self.falhou_desenho or t.falhou_desenho
            self.doc.padroes[chave] = t.texto_em_padrao or any(p.texto.strip() for p in t.pecas)
        self.texto_em_padrao = self.texto_em_padrao or self.doc.padroes.get(chave, False)

    def _espaco_atual(self, o: list, traco: bool) -> None:
        espaco = self.rec.espaco(o[0])
        if traco:
            self.e.espaco_traco, self.e.cor_traco = espaco, espaco.inicial()
        else:
            self.e.espaco, self.e.cor = espaco, espaco.inicial()

    # -------- texto
    def _BT(self, _: list) -> None:
        self.tm = self.tlm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        self._letras_do_bloco = []

    def _ET(self, _: list) -> None:
        if self._letras_do_bloco:   # as linhas de um mesmo bloco não recortam umas às outras
            self.e.letras_recorte += (tuple(self._letras_do_bloco),)
            self._letras_do_bloco = []

    def _Tf(self, o: list) -> None:
        self.e.fonte, self.e.corpo = self.doc.fonte(self.rec.bruto("/Font", o[0]), self.rec), float(o[1])

    def _Tc(self, o: list) -> None:
        self.e.tc = float(o[0])

    def _Tw(self, o: list) -> None:
        self.e.tw = float(o[0])

    def _Tz(self, o: list) -> None:
        self.e.th = float(o[0]) / 100

    def _TL(self, o: list) -> None:
        self.e.tl = float(o[0])

    def _Ts(self, o: list) -> None:
        self.e.ts = float(o[0])

    def _Tr(self, o: list) -> None:
        self.e.tr = int(o[0])

    def _Td(self, o: list) -> None:
        a, b, c, d, e, f = self.tlm
        x, y = float(o[0]), float(o[1])
        self.tm = self.tlm = (a, b, c, d, a * x + c * y + e, b * x + d * y + f)

    def _TD(self, o: list) -> None:
        self.e.tl = -float(o[1])
        self._Td(o)

    def _Tm(self, o: list) -> None:
        a, b, c, d, e, f = o[:6]
        self.tm = self.tlm = (float(a), float(b), float(c), float(d), float(e), float(f))

    def _linha(self, _: list) -> None:
        self._Td([0, -self.e.tl])

    def _Tj(self, o: list) -> None:
        self._mostrar(o[:1])

    def _TJ(self, o: list) -> None:
        self._mostrar(o[0])

    def _apostrofo(self, o: list) -> None:
        self._linha(o)
        self._mostrar(o[:1])

    def _aspas(self, o: list) -> None:
        self.e.tw, self.e.tc = float(o[0]), float(o[1])
        self._linha(o)
        self._mostrar(o[2:3])

    def _mostrar(self, itens: list, rara: Aspecto | None = None) -> None:
        e = self.e
        fonte = e.fonte if e.fonte is not None else self.doc.fonte(None)   # vazia, a fonte ainda é falsa: é um dicionário
        itens = [i for i in itens if isinstance(i, (bytes, int, float))]
        corpo, th = e.corpo, e.th
        p = _Peca()
        p.m, p.corpo, p.th, p.ts, p.tc, p.tw, p.fonte, p.itens = _vezes(self.tm, e.ctm), corpo, th, e.ts, e.tc, e.tw, fonte, itens
        u, ultimo, ini, partes, sem_mapa, codigos, recua = 0.0, None, 0.0, [], 0, 0, False
        for item in itens:
            if not isinstance(item, bytes):
                u -= item / 1000 * corpo * th
                continue
            separados = fonte.separar(item)
            if not separados:
                continue
            letras = [fonte[c] for c in separados]
            if ultimo is None:
                ini = u
            else:
                recua = recua or (ultimo - u) * corpo * th > 0.3 * (corpo * th) ** 2
                if p._separa(u - ultimo):
                    partes.append(" ")
            partes += [t for t, _, _ in letras]
            sem_mapa += sum(not s for _, _, s in letras)
            codigos += len(letras)
            brancos = separados.count(" ") * e.tw if e.tw and fonte.simples else 0
            u += (sum(l for _, l, _ in letras) * corpo + len(letras) * e.tc + brancos) * th
            ultimo = u
        if fonte.raras and rara is None:
            for parte, dela in _por_desenho(p):
                self._mostrar(parte, dela)
            return
        a, b, c, d, x, y = self.tm
        self.tm = (a, b, c, d, a * u + x, b * u + y)
        tamanho = sum(map(len, partes))         # um código pode dizer ser centenas de letras
        if not tamanho:
            return
        self.doc.ocupar(PECA + LETRA * codigos + 2 * tamanho + 8 * (len(e.recortes) + len(e.letras_recorte)))
        self.letras += tamanho
        self.doc.conferir_letras(self.letras)   # um desenho chamado mil vezes repete o texto mil vezes
        p.texto = "".join(partes)
        p.ini, p.fim, p.sem_mapa, p.codigos, p.trocado, p.duvidas = ini, ultimo, sem_mapa, codigos, False, frozenset()
        p.apertada = recua or codigos > 1 and abs(ultimo - ini) < 0.25 * codigos * abs(corpo * th) * fonte.escala
        self._aparencia_propria(p, *(rara or COMUM))
        self.pecas.append(p)
        if e.tr >= 4:
            self._letras_do_bloco.append(p)

    def _aparencia_propria(self, p: _Peca, parte: float, proprias: tuple[Cor | None, ...] | None) -> None:
        """O que se sabe sem olhar para o resto da página: modo, transparência, tamanho e camada."""
        e = self.e
        a, b, c, d, _, _ = p.m
        base = math.hypot(a, b)
        p.largura_letra = base * abs(p.corpo * p.th) * p.fonte.escala
        p.altura = (abs(a * d - b * c) / base if base else 0.0) * abs(p.corpo) * p.fonte.escala
        menor, maior = sorted((p.altura, p.largura_letra))
        motivos = set()
        if e.tr in (3, 7):
            motivos.add("invisivel")
        traco, cheio, cor = e.tr in (1, 2, 5, 6), e.tr in (0, 2, 4, 6), e.cor
        if p.fonte.por_comandos and traco:      # cada programa pinta com uma das duas cores
            traco, cheio, cor = False, True, cor if cor == e.cor_traco else None
        if parte < 0 or not parte and traco:    # a letra feita só de linhas não tem área, mas o traço a mostra
            p.duvidas, parte = frozenset(("sem_desenho",)), 1
        elif not parte:
            motivos.add("sem_desenho")
        if traco and cheio and not e.tracejado and cor != e.cor_traco and self._grossura() > FIO * p.altura:
            cor, cheio = None, self._grossura() <= HASTE * p.altura or e.alfa_traco < 0.95
        p.alfa = e.alfa_grupo * max(e.alfa_traco if traco and e.espaco_traco is not NENHUMA else 0, e.alfa if cheio and e.espaco is not NENHUMA else 0)
        p.cores = ((cor,) if cheio else ()) + ((None if e.tracejado else e.cor_traco,) if traco else ())
        if proprias and cheio:
            p.cores = tuple(cor if dela is DO_TEXTO else dela for dela in proprias)
        p.mistura = e.mistura
        if e.mascara and p.cores:
            p.cores = (None,)
        if p.alfa <= 0.05 and p.cores:
            motivos.add("transparente")
        if menor * (parte or 1) * self.unidade < 3:
            motivos.add("letra_minuscula")
        elif menor * (parte or 1) * self.unidade < 4.5:
            motivos.add("letra_pequena")
        if menor < 0.2 * maior:
            motivos.add("comprimida")
        if self.desligadas:
            motivos.add("camada_desligada")
        if self.oculta:
            motivos.add("oculto")
        p.motivos, p.ordem, p.clip, p.letras_recorte = motivos, len(self.areas), e.clip, e.letras_recorte
        p.recortes = e.recortes

    def ver_letra(self) -> tuple[glifos.Medida, Cores]:
        """O que uma letra feita de comandos pinta, com mil pontos por corpo, e as cores que se veem, se alguma não é a do texto."""
        if self.falhou_desenho or self.falhou_texto or any(p.duvidas or None in p.cores for p in self.pecas):
            raise ValueError("letra que não se leu toda")
        pintam = [(i, a) for i, a in enumerate(self.areas)]
        for p in self.pecas:                      # letras de outra fonte
            if p.texto.strip() and not p.motivos & NAO_SE_VE and p.cores:
                caixa = _cruza(p.caixa(p.ini, p.fim), p.clip)
                pintam += [(p.ordem - 0.5, _Area(caixa, p.recortes, (cor, p.alfa, p.mistura), False)) for cor in p.cores]
        areas = [a for _, a in sorted(pintam, key=itemgetter(0))]
        if any(not (x1 <= x0 or y1 <= y0 or PERTO[0] <= x0 and PERTO[1] <= y0 and x1 <= PERTO[2] and y1 <= PERTO[3]) for x0, y0, x1, y1 in (a.caixa for a in areas)):
            raise ValueError("há tinta longe do lugar da letra")
        pontos: dict[Cor | None, list[tuple[float, ...]]] = {}
        for i, a in enumerate(areas):
            for x, y, dx, dy, tinta in _amostra(a, len(areas)):
                self.doc.conferir_prazo()
                ali = a.no_ponto(x, y)
                if ali and not any(b.cobre and b.tinta != a.tinta and b.no_ponto(x, y) for b in islice(areas, i + 1, None)):
                    pontos.setdefault(ali.tinta[0], []).append((x - dx, y - dy, x + dx, y + dy, tinta))
        medidas = {}
        for cor, deste in pontos.items():
            x0, y0, x1, y1, tinta = zip(*deste)
            caixa = min(x0) / 1e3, min(y0) / 1e3, max(x1) / 1e3, max(y1) / 1e3
            medidas[cor] = glifos.Medida(glifos.tamanho(caixa, sum(tinta) / 1e6), caixa)
        maior = max(medidas.values(), default=glifos.Medida(0.0))
        cores = tuple(cor for cor, medida in medidas.items() if maior.tamanho and medida.tamanho >= maior.tamanho / 2)
        return maior, None if cores in ((), (DO_TEXTO,)) else cores if len(cores) <= 3 else (None,)

    # -------- desenho
    def _grossura(self) -> float:
        a, b, c, d, _, _ = self.e.ctm
        return self.e.largura * math.sqrt(abs(a * d - b * c))

    def _m(self, o: list) -> None:
        self._caminho.append([self._no_papel(o[0], o[1])])

    def _no_papel(self, x: Any, y: Any) -> tuple[float, float]:
        return _aplicar(self.e.ctm, float(x), float(y))

    def _l(self, o: list) -> None:
        self._caminho[-1].append(self._no_papel(o[0], o[1]))

    def _curva(self, o: list, comando: bytes) -> None:
        pontos = [self._no_papel(o[i], o[i + 1]) for i in range(0, 6 if comando == b"c" else 4, 2)]
        p0 = self._caminho[-1][-1]
        if comando == b"v":
            pontos.insert(0, p0)
        elif comando == b"y":
            pontos.append(pontos[-1])
        miuda = max(abs(x - p0[0]) + abs(y - p0[1]) for x, y in pontos) < 3   # curva de letra desenhada: há milhares, e a ponta basta
        for t in (1.0,) if miuda else (0.25, 0.5, 0.75, 1.0):
            s = 1 - t
            k = (s * s * s, 3 * s * s * t, 3 * s * t * t, t * t * t)
            self._caminho[-1].append(tuple(sum(q * p[i] for q, p in zip(k, (p0, *pontos))) for i in (0, 1)))

    def _h(self, _: list) -> None:
        self._caminho[-1].append(self._caminho[-1][0])

    def _re(self, o: list) -> None:
        x, y, l, a = (float(v) for v in o[:4])
        cantos = _pontos_da_caixa(self.e.ctm, x, y, x + l, y + a)
        self._caminho.append([*cantos, cantos[0]])

    def _W(self, _: list) -> None:
        self._recorte = "nao_zero"

    def _W2(self, _: list) -> None:
        self._recorte = "alternado"

    def _fim_do_caminho(self, cheio: bool = False, alternado: bool = False, traco: bool = False, fechar: bool = False) -> None:
        havia, caminho, self._caminho = bool(self._caminho), [p for p in self._caminho if len(p) > 1], []
        if fechar and caminho:
            caminho[-1].append(caminho[-1][0])
        e = self.e
        if cheio and caminho and e.espaco is not NENHUMA:
            if len(caminho) == 1 or (not alternado and all(map(_e_retangulo, caminho))):
                for parte in caminho:
                    self._pintar([parte], alternado, e.cor, e.alfa, cobre=e.espaco is not PADRAO)
            else:
                self._pintar(caminho, alternado, e.cor, e.alfa, cobre=e.espaco is not PADRAO)   # o padrão pode ser uma trama vazada
        if traco and e.espaco_traco is not NENHUMA:
            self._riscar(caminho)
        if self.anotacao and not self.oculta and not self.desligadas:
            cores = ((e.cor,) if cheio and e.alfa > 0.05 else ()) + ((e.cor_traco,) if traco and e.alfa_traco > 0.05 else ())
            self.doc.ocupar(ESTADO * (1 + len(caminho)))
            self.pintados.append(([_cruza(_envelope(p), e.clip) for p in caminho], 1, cores))
        if self._recorte and caminho:
            self._recortar(caminho, self._recorte == "alternado")
        elif self._recorte and havia:   # um caminho sem área nenhuma recorta tudo; sem caminho, o comando não vale
            e.clip = SEM_AREA
        self._recorte = None

    def _riscar(self, caminho: list) -> None:
        """O traço de cada segmento, com a largura que ele tem na direção dele: a matriz pode esticar mais de um lado que do outro."""
        e = self.e
        a, b, c, d, _, _ = e.ctm
        escala = max(math.hypot(a, b), math.hypot(c, d))
        largura = max(e.largura, self.fio / escala) if self.fio and escala else e.largura
        if largura * escala < 0.2:
            return
        cor, cobre = (None, False) if e.tracejado else (e.cor_traco, e.espaco_traco is not PADRAO)
        for parte in caminho:
            canto = _e_retangulo(parte)
            for i in range(1, len(parte)):
                (ax, ay), (bx, by) = parte[i - 1], parte[i]
                comprimento = math.hypot(bx - ax, by - ay)
                if not comprimento and e.ponta != 1:
                    continue
                ux, uy = ((bx - ax) / comprimento, (by - ay) / comprimento) if comprimento else (1.0, 0.0)
                metade = largura * math.hypot(d * ux - c * uy, a * uy - b * ux) / 2
                # Fio fino só pesa se é cheio e tem algum comprimento: vários juntos fecham uma área. Os miúdos são de gráfico e de letra desenhada.
                if metade < 0.1 or (metade < 1 and (comprimento < 3 or e.tracejado)):
                    continue
                redonda = e.ponta == 1 and i in (1, len(parte) - 1)
                ponta = metade if canto or redonda or (e.ponta == 2 and i in (1, len(parte) - 1)) else 0.0
                sobra = metade + ponta
                caixa = (min(ax, bx) - sobra, min(ay, by) - sobra, max(ax, bx) + sobra, max(ay, by) + sobra)
                self._pintar([], False, cor, e.alfa_traco, cobre=cobre, caixa=caixa, traco=(ax, ay, ux, uy, comprimento, metade, ponta, redonda))

    def _recortar(self, caminho: list, alternado: bool) -> None:
        e = self.e
        e.clip = _cruza(e.clip, _envelope(p for parte in caminho for p in parte))
        if len(caminho) > 1 or not _e_retangulo(caminho[0]):
            e.recortes += (_Forma(caminho, alternado, self.doc),)

    def _pintar(self, contornos: list, alternado: bool, cor: Cor | None, alfa: float, imagem: bool = False, cobre: bool = True, *, caixa: Caixa | None = None,
                traco: tuple | None = None, mascara: tuple | None = None) -> None:
        """A forma vem nos `contornos` ou, se é um segmento riscado, em `caixa` e `traco`."""
        e = self.e
        if self.desligadas or self.oculta:
            return
        self.tracos += 1
        caixa = _cruza(_cruza(caixa or _envelope(p for parte in contornos for p in parte), e.clip), self.media)
        alfa *= e.alfa_grupo
        if e.letras_recorte:   # a tinta só aparece dentro das letras: é ela que as mostra, se passa por elas
            for n, p in enumerate(p for bloco in e.letras_recorte for p in bloco):
                if not n & 255:
                    self.doc.conferir_prazo()
                comum = _cruza(caixa, p.caixa(p.ini, p.fim))
                if alfa > 0.05 and comum[0] < comum[2] and comum[1] < comum[3] and cor not in p.cores:
                    p.motivos -= {"invisivel", "transparente"}
                    p.cores, p.alfa = (*p.cores, cor), max(p.alfa, alfa)
            return
        contorno = contornos[0] if len(contornos) == 1 and _e_retangulo(contornos[0]) else None
        if contorno and not imagem and mascara is None:
            traco = _como_fio(caixa)   # muitas linhas preenchidas também fecham uma faixa
        minimo = 0.05 if imagem or traco else 0.5   # fio de tabela não é fundo; tira de digitalização é
        if not (caixa[2] - caixa[0] >= minimo and caixa[3] - caixa[1] >= minimo) or alfa <= 0.02:
            return
        mistura = e.mistura
        if self.anotacao == "/Highlight" and cor and _luz(cor) > 0.3 and max(cor) - min(cor) > 0.1:
            mistura = "/Multiply"   # marca-texto colorido: alguns programas esquecem a transparência, e ninguém esconde recado com ele
        cobre = cobre and mistura == "/Normal" and alfa >= 0.95 and not e.mascara
        tinta = (None, 1.0, "/Normal") if e.mascara else (cor, alfa, mistura)
        formas = e.recortes if traco or contorno else (_Forma(contornos, alternado, self.doc), *e.recortes)
        self.doc.ocupar(AREA + 8 * len(formas))
        self.areas.append(_Area(caixa, formas, tinta, cobre, imagem, self.nem_todos, traco, mascara))

    def _sh(self, _: list) -> None:
        x0, y0, x1, y1 = _cruza(self.e.clip, self.media)
        self._pintar([[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]], False, None, self.e.alfa, cobre=False)   # pode acabar antes da borda

    def _Do(self, o: list) -> None:
        bruto = self.rec.bruto("/XObject", o[0])
        if bruto is None:
            return
        d = self.doc.xobjeto(bruto)
        fora = "/OC" in d and self.doc.desligada(_bruto(d, "/OC"))
        self.desligadas += fora
        try:
            if d.get("/Subtype") == "/Form":
                self.desenho(bruto, d)
            elif d.get("/Subtype") == "/Image":
                self._imagem(*self.doc.imagem(bruto, d), d)
        finally:
            self.desligadas -= fora

    def _imagem(self, desenhada: bool, cor: Cor | None, opacidade: float, mascara: _Mascara | None, d: DictionaryObject) -> None:
        contorno, e = _pontos_da_caixa(self.e.ctm, 0, 0, 1, 1), self.e
        cor = e.cor if mascara and mascara.estencil else cor
        a, b, c, d_, x, y = e.ctm
        det = a * d_ - b * c
        inversa = (d_ / det, -b / det, -c / det, a / det, (c * y - d_ * x) / det, (b * x - a * y) / det) if det else None
        self._pintar([contorno], False, cor, e.alfa * opacidade, desenhada, mascara=(mascara, inversa) if mascara and inversa else None)
        if self.anotacao and desenhada and not self.oculta and not self.desligadas:   # letra legível pede uns 15 pontos da imagem e uns 5 da folha
            caixa = _cruza(_envelope(contorno), e.clip)
            cabem = min(int(d["/Width"]) * int(d["/Height"]) / 15, (caixa[2] - caixa[0]) * (caixa[3] - caixa[1]) / 5)
            self.pintados.append(([caixa], cabem, (cor,)))

    def _imagem_no_texto(self, o: Any) -> None:
        fluxo = EncodedStreamObject()
        fluxo._data, fluxo[NameObject("/Filter")] = o["data"], ArrayObject()
        for chave, valor in o["settings"].items():
            fluxo[NameObject(_POR_EXTENSO.get(chave, chave))] = valor
        fluxo[NameObject("/Length")] = NumberObject(len(fluxo._data))
        if (espaco := fluxo.get("/ColorSpace")) and espaco not in _POR_NOME and isinstance(espaco, NameObject):
            fluxo[NameObject("/ColorSpace")] = self.rec.bruto("/ColorSpace", espaco) or espaco
        self._imagem(*self.doc.examinar(fluxo, fluxo), fluxo)

    # -------- conteúdo marcado
    def _BMC(self, _: list) -> None:
        self._marcas.append((False, "", 0))

    def _BDC(self, o: list) -> None:
        propriedades = self.rec.bruto("/Properties", o[1]) if isinstance(o[1], NameObject) else o[1]
        fora = o[0] == "/OC" and propriedades is not None and self.doc.desligada(propriedades)
        d = _dic(propriedades)
        substituto = _texto_inteiro(d["/ActualText"]) if "/ActualText" in d else ""     # pode ser só o espaço entre duas palavras
        self.doc.ocupar(LETRA + len(substituto))
        self._marcas.append((fora, substituto, len(self.pecas)))
        self.desligadas += fora

    def _EMC(self, _: list) -> None:
        if self._marcas:
            fora, substituto, primeira = self._marcas.pop()
            self.desligadas -= fora
            if substituto:
                self.substitutos.append((primeira, len(self.pecas), substituto))

    # -------- olhar
    def trocar_sem_mapa(self) -> list[str]:
        """/ActualText de letras que a fonte não traduz entra no lugar delas; o que diz coisa diferente do que está na página volta à parte."""
        diferentes = []
        for de, ate, substituto in self.substitutos:
            pecas = self.pecas[de:ate]
            mostrado = _essencia("".join(p.texto for p in pecas))
            codigos = sum(p.codigos for p in pecas)
            if pecas and not mostrado and any(p.sem_mapa for p in pecas) and len(substituto) <= 3 * codigos + 2:
                pecas[0].texto, pecas[0].trocado, pecas[0].sem_mapa = substituto, True, 0
                pecas[0].fim = pecas[0].fim if len(pecas) == 1 or pecas[-1].m[:4] != pecas[0].m[:4] else max(pecas[0].fim, pecas[-1].fim)
                for p in pecas[1:]:
                    p.texto, p.sem_mapa = "", 0
            elif (e := _essencia(substituto)) and e != mostrado:
                diferentes.append(substituto)
        return diferentes

    def olhar(self, areas: _Areas) -> list[list[_Unidade]]:
        """As unidades de cada peça, com a aparência que ela tem na página pronta."""
        self._marcar_outras_letras()
        saida: list[list[_Unidade]] = []
        for p in self.pecas:
            self.doc.conferir_prazo()   # com milhares de camadas por cima, uma peça só já demora
            saida.append(self._olhar_peca(p, areas) if p.texto else [])
        _soltar_curtas([u for unidades in saida for u in unidades])
        for some in (False, True):      # o texto antigo que uma tampa escondeu não borra o que foi escrito por cima dela
            self._marcar_empilhadas([u for unidades in saida for u in unidades if u.escondida == some])
        return saida

    def _marcar_empilhadas(self, unidades: list[_Unidade]) -> None:
        """Letras que caem umas sobre as outras viram um borrão, venham de um comando só, de um para cada letra ou palavra por palavra. Se são só
        duas ou três frases, não se sabe se dá para ler."""
        linhas: dict[int, deque[_Corrida]] = {}   # pela distância da linha ao canto da página
        abertas: dict[int, _Fila] = {}            # as unidades que caem umas sobre as outras
        iguais: set[int] = set()                  # as que caem sobre outra igual, como no negrito falso
        atual: _Corrida | None = None
        vizinhas: list[_Corrida] = []
        for i, u in enumerate(unidades):
            if not i & 255:
                self.doc.conferir_prazo()
            p = u.peca
            tamanho = math.hypot(p.m[0], p.m[1])
            if p.trocado or not u.texto.strip() or not tamanho or p.motivos & NAO_SE_VE:
                continue
            sinal = 1 if p.corpo * p.th >= 0 else -1
            ux, uy = p.m[0] / tamanho * sinal, p.m[1] / tamanho * sinal
            ini, fim = u.ini, u.fim
            if p.apertada and u.codigos > 1:   # o comando pode voltar para trás: o começo e o fim são os das letras
                lugares = [v * sinal for _, *pontas in self._letras_de(u) for v in pontas]
                ini, fim = min(lugares) * sinal, max(lugares) * sinal
            x, y = p.ponto(ini, p.ts)
            comprimento = max(p.tamanho(ini, fim) if u.codigos == 1 else (fim - ini) * tamanho * sinal, 0.1)
            folga = 0.1 * p.largura_letra
            if not atual or not atual.continua(x, y, ux, uy, p.altura, folga):
                atual, faixa = _Corrida(x, y, ux, uy), (y * ux - x * uy) // FAIXA
                vizinhas = [c for k in (-1, 0, 1) for c in linhas.get(faixa + k, ()) if c.junto(x, y, ux, uy, c.altura)]
                linhas.setdefault(faixa, deque(maxlen=VIZINHAS)).append(atual)
            debaixo = []
            for n in [n for c in vizinhas if c.junto(x, y, ux, uy, min(p.altura, c.altura)) for n in c.entre(x, y, comprimento, folga)]:
                outra = unidades[n]
                if outra.texto == u.texto and math.dist(outra.peca.ponto(outra.ini, outra.peca.ts), (x, y)) < folga:
                    iguais.update((n, i))
                else:
                    debaixo.append(n)
            atual.por(x, y, comprimento, p.altura, i)
            if debaixo or p.apertada:
                self._empilhar(unidades, i, debaixo + [i] * p.apertada, abertas)
        for n in _montes(unidades, abertas, iguais, lambda texto, outras: len(outras) - ("" in outras), 4, 3, 1 / 2):   # no meio, letra repetida conta menos
            u = unidades[n]
            u.motivos, u.certeza = (u.motivos if u.escondida else u.peca.motivos) | {"comprimida"}, "certa"

        def misturadas(texto: str, outras: dict[str, bool]) -> int | None:
            """Número sobre número é formulário preenchido ou rodapé trocado; de cores diferentes, uma letra se lê sobre a outra, como no carimbo; e a
            letra igual pode ser sombra, que encosta também na letra vizinha."""
            return sum(parecida and outra.isalpha() for outra, parecida in outras.items()) - ("" in outras) if texto.isalpha() else None

        for n in _montes(unidades, {n: fila for n, fila in abertas.items() if unidades[n].peca.fonte.medida}, iguais, misturadas, 2, 2, 2 / 3):
            u = unidades[n]
            if not u.escondida:
                u.motivos, u.certeza = u.motivos | {"comprimida"}, "indeterminada"

    def _letras_de(self, u: _Unidade) -> list[tuple[str, float, float]]:
        """As letras de uma unidade. As da mesma peça vêm seguidas, e ela só é medida uma vez."""
        if self._medida[0] is not u.peca:
            self._medida = u.peca, u.peca.letras()
        return self._medida[1][u.de:u.ate]

    def _marcar_outras_letras(self) -> None:
        """A fonte pode desenhar uma letra e dizer que é outra. A largura continua a do desenho: se ela não acompanha a das letras lidas, a página pode
        estar mostrando outro texto."""
        por_fonte: dict[int, list[int]] = {}
        for i, p in enumerate(self.pecas):
            if p.fonte.irregular() and not p.trocado and not p.motivos & NAO_SE_VE:
                por_fonte.setdefault(id(p.fonte), []).append(i)
        poucas: list[int] = []                # pode haver uma fonte para cada palavra: as de poucas letras contam juntas
        seguidas = [poucas]
        for pecas in por_fonte.values():
            if sum(len(self.pecas[i].texto) for i in pecas) < 2 * JANELA:
                poucas += pecas
            else:
                seguidas.append(pecas)
        poucas.sort()
        diferentes = {i for pecas in seguidas for i in self._outras_letras(pecas)}
        # O /ActualText no lugar de letras que a fonte não traduz é o único texto que há, e nada o confirma. Uma ligadura ou um marcador de lista
        # vem no meio de muitas letras traduzidas; um recado, de poucas.
        substituidas, saldo, recado = [], 0, False
        for i, p in enumerate(self.pecas):
            letras = len(p.texto.strip())
            if p.trocado and letras:
                substituidas.append(i)
                saldo += letras
                recado = recado or saldo >= JANELA
                if recado:
                    diferentes.update(substituidas)
                    substituidas = []
            elif (saldo := saldo - letras) <= 0:
                substituidas, saldo, recado = [], 0, False
        for i in diferentes:
            self.pecas[i].duvidas |= {"outra_letra"}

    def _outras_letras(self, pecas: list[int]) -> Iterator[int]:
        """As peças com letras de largura que não acompanha a das lidas. Aos blocos, porque um código pode dizer ser centenas de letras."""
        letras = ((i, *medida) for i in pecas for item in self.pecas[i].itens if isinstance(item, bytes)
                  for codigo in self.pecas[i].fonte.separar(item) for medida in self.pecas[i].fonte.medir(codigo))
        bloco: list[tuple] = []
        while novas := list(islice(letras, BLOCO)):
            self.doc.conferir_prazo()
            bloco = bloco[1 - JANELA:] + novas
            yield from {m[0] for de in _nao_acompanham(bloco) for m in bloco[de:de + JANELA]}

    def _empilhar(self, unidades: list[_Unidade], i: int, debaixo: list[int], abertas: dict[int, _Fila]) -> None:
        """Anota, em cada letra da unidade e das que estão debaixo dela, quais outras ocupam o mesmo lugar."""
        for n in (i, *debaixo):
            if n not in abertas:
                self.doc.ocupar(2 * LETRA * unidades[n].codigos)
                abertas[n] = _Fila(unidades[n].peca, self._letras_de(unidades[n]))
        cores, (a, b) = unidades[i].peca.cores, abertas[i].eixo
        filas = [(abertas[n], _cores_parecidas(cores, unidades[n].peca.cores)) for n in debaixo]
        for k, letra in enumerate(abertas[i].letras):
            if not k & 63:
                self.doc.conferir_prazo()
            _, x, y, largura, corpo, texto, outras = letra
            for fila, parecida in filas:
                for vizinha in fila.perto(x, y, largura):
                    _, ox, oy, largura_dela, corpo_dela, texto_dela, outras_dela = vizinha
                    nesta, nela = (texto_dela, texto) if texto_dela != texto else ("", "")
                    if outras.get(nesta, -1) >= parecida <= outras_dela.get(nela, -1) or vizinha is letra or max(corpo, corpo_dela) > 2 * min(corpo, corpo_dela):
                        continue
                    dx, dy = ox - x, oy - y
                    if abs(dx * a + dy * b) <= max(largura, largura_dela) / 2 and abs(dy * a - dx * b) < MESMA_LINHA * min(corpo, corpo_dela):
                        outras[nesta] = parecida or outras.get(nesta, False)
                        outras_dela[nela] = parecida or outras_dela.get(nela, False)

    def _olhar_peca(self, p: _Peca, areas: _Areas) -> list[_Unidade]:
        caixa = p.caixa(p.ini, p.fim)
        if not all(map(math.isfinite, caixa)):
            return [_Unidade(p.texto, p, p.ini, p.fim, (p.motivos | {"fora_da_pagina"}, "certa", False))]
        perto = areas.perto(caixa) if areas.todas else []
        inteira = self._de_uma_vez(p, caixa, areas.todas, perto)
        sem_fundo = not inteira or "cor_fundo" in inteira[0]
        finos = areas.finos(p, caixa, sem_fundo) if areas.todas and not (inteira and esconde(inteira[0] - {"cor_fundo"}, inteira[1])) else []
        if inteira and not finos:
            return [_Unidade(p.texto, p, p.ini, p.fim, inteira)]
        grupos: list[_Unidade] = []
        n = 0
        for palavra in _palavras(p.letras()):
            caixa = p.caixa(palavra[0][1], palavra[-1][2])
            da_palavra, finos_dela = areas.afinar(perto, caixa), areas.riscos(finos, caixa)
            aparencia = inteira or self._de_uma_vez(p, caixa, areas.todas, da_palavra)
            for texto, ini, fim in palavra:
                self.doc.conferir_prazo()
                riscos = areas.riscos(finos_dela, p.caixa(ini, fim), DENSIDADE / 2 if sem_fundo else 0.8 * COBERTURA) if finos_dela else []
                dela = aparencia if aparencia and not riscos else \
                    self._por_pontos(p, ini, fim, areas.todas, sorted(da_palavra + riscos), MUITOS_PONTOS if riscos else PONTOS)
                if grupos and (texto.isspace() or dela == (grupos[-1].motivos, grupos[-1].certeza, grupos[-1].sob_imagem)):
                    grupos[-1].texto += texto
                    grupos[-1].fim = fim
                else:
                    grupos.append(_Unidade(texto, p, ini, fim, dela, n))
                n += 1
                grupos[-1].ate = n
        # Uma ou duas letras tapadas no meio de um texto que se lê (carimbo, borda, assinatura) não são recado escondido.
        lidos = [g for g in grupos if g.falta == 0 and g.texto.strip()]
        if lidos and 0 < sum(len(g.texto.strip()) for g in grupos if g.falta) < 3:
            return [_Unidade(p.texto, p, p.ini, p.fim, (lidos[0].motivos, lidos[0].certeza, lidos[0].sob_imagem))]
        return grupos

    def _de_uma_vez(self, p: _Peca, caixa: Caixa, todas: list[_Area], perto: list[int]) -> tuple | None:
        """A aparência do pedaço, se é a mesma nele todo; None se é preciso olhar de mais perto."""
        x0, y0, x1, y1 = caixa
        motivos = p.motivos
        for limite, motivo in ((self.media, "fora_da_pagina"), (_cruza(self.visivel, p.clip), "recortado")):
            if x1 <= limite[0] or x0 >= limite[2] or y1 <= limite[1] or y0 >= limite[3] or limite[0] >= limite[2] or limite[1] >= limite[3]:
                return motivos | {motivo}, "certa", False
            if x0 < limite[0] - 0.1 or y0 < limite[1] - 0.1 or x1 > limite[2] + 0.1 or y1 > limite[3] + 0.1:
                return None
        if p.recortes and not (lado := _lado(p.recortes, caixa)):
            return None if lado is None else (motivos | {"recortado"}, "certa", False)
        if motivos & NAO_SE_VE:
            return motivos, "certa", False
        if p.letras_recorte:
            return None
        antes, depois, provavel = [], [], False
        for i in reversed(perto):
            a, igual = todas[i].na_caixa(caixa)
            lado = todas[i].lado(caixa) if a else False
            if lado is None or (lado and not igual):
                return None
            if not lado:
                continue
            if i < p.ordem:
                antes.append(a)
                if a.cobre:
                    break
            elif a.provavel:
                provavel = provavel or a.cobre
            elif a.cobre:
                return motivos | {"coberto"}, "certa", a.imagem
            elif a.cobre is None:
                return None
            else:
                depois.append(a)
        motivo, certo = self._motivo_da_cor(p, antes, depois)
        return self._concluir(p, motivo, certo, provavel, motivo == "coberto" and any(a.imagem for a in depois))

    def _por_pontos(self, p: _Peca, ini: float, fim: float, todas: list[_Area], perto: list[int], onde: tuple = PONTOS) -> tuple:
        pontos = [p.ponto(ini + (fim - ini) * h, p.ts + p.corpo * CAIXA_ALTA * v) for h, v in onde]
        trama = onde is MUITOS_PONTOS
        minimo = (COBERTURA_DE_FIOS if trama else COBERTURA) * len(pontos)
        motivos = p.motivos
        for limite, motivo, formas in ((self.media, "fora_da_pagina", ()), (_cruza(self.visivel, p.clip), "recortado", p.recortes)):
            if sum(not (limite[0] <= x <= limite[2] and limite[1] <= y <= limite[3] and all(f.dentro(x, y) for f in formas))
                   for x, y in pontos) >= minimo:
                return motivos | {motivo}, "certa", False
        if motivos & NAO_SE_VE:
            return motivos, "certa", False
        for bloco in p.letras_recorte:
            self.doc.conferir_prazo()
            x0, y0, x1, y1 = _envelope(pontos)
            caixas = [c for c in self._caixas(bloco) if c[0] <= x1 and c[2] >= x0 and c[1] <= y1 and c[3] >= y0]
            if sum(not any(c[0] <= x <= c[2] and c[1] <= y <= c[3] for c in caixas) for x, y in pontos) >= minimo:
                return motivos | {"recortado"}, "certa", False
        cobertos, provaveis, talvez, resto, camadas = [], 0, 0, [], None
        for x, y in pontos:
            antes, depois, coberto, provavel, pode = [], [], None, False, False
            for i in reversed(perto):
                a = todas[i].no_ponto(x, y)
                if a is None:
                    continue
                if i < p.ordem:
                    antes.append(a)
                    if a.cobre:
                        break
                elif a.provavel:
                    provavel = provavel or a.cobre
                elif a.cobre:
                    coberto = a.imagem
                    break
                else:
                    depois.append(a)
                    pode = pode or a.cobre is None
            if coberto is None:
                if (antes, depois) != camadas:   # quase sempre são as mesmas do ponto anterior
                    camadas = antes, depois
                    motivo, certo = self._motivo_da_cor(p, antes, depois)
                if motivo != "coberto":
                    provaveis += provavel
                    talvez += pode
                    resto.append((motivo, certo))
                    continue
                coberto = any(a.imagem for a in depois)
            cobertos.append(coberto)
        if len(cobertos) >= minimo:
            return motivos | {"coberto"}, "certa", any(cobertos)
        if talvez and len(cobertos) + talvez >= minimo and not esconde(motivos):
            return motivos | {"coberto"}, "indeterminada", False
        certos = sorted((m for m, certo in resto if certo), key=("cor_fundo", "baixo_contraste", None).index)
        certo = len(certos) * 2 > len(resto)
        motivo, somem = certos[len(certos) // 2] if certo else None, len(cobertos) + certos.count("cor_fundo")
        if motivo == "cor_fundo" and somem < minimo:
            motivo, certo = None, trama   # some em mais da metade, mas o que sobra pode bastar para ler; entre os fios, basta
        if trama and COBERTURA * len(pontos) <= somem < minimo:
            certo = False
        return self._concluir(p, motivo, certo, len(cobertos) + provaveis >= minimo)

    def _caixas(self, bloco: tuple[_Peca, ...]) -> list[Caixa]:
        if id(bloco) not in self._caixas_dos_blocos:
            self._caixas_dos_blocos[id(bloco)] = [q.caixa(q.ini, q.fim, -0.3, 1.0) for q in bloco]
        return self._caixas_dos_blocos[id(bloco)]

    @staticmethod
    def _motivo_da_cor(p: _Peca, antes: list[_Area], depois: list[_Area]) -> tuple[str | None, bool]:
        """O motivo que vem da cor da letra na página pronta, e se é certo. As áreas vêm da de cima para a de baixo."""
        contar = _contrastes_guardados if len(antes) + len(depois) < 20 else _contrastes_de_muitas
        pares = contar(p.cores, p.alfa, p.mistura, tuple(a.tinta for a in reversed(antes)), tuple(a.tinta for a in reversed(depois)))
        nada = CONTRASTE_NADA if p.altura < CORPO_GRANDE else CONTRASTE_GRANDE
        somem = [fim < nada for _, fim in pares]
        if all(somem):
            return "cor_fundo" if all(inicio < nada for inicio, _ in pares) else "coberto", True
        if len(pares) > 1:   # letra escura sobre uma foto se vê; se a hipótese for a de fundo preto, não basta para duvidar
            return None, not (somem[0] or somem[2])
        return "baixo_contraste" if pares[0][1] < CONTRASTE_FRACO else None, True

    @staticmethod
    def _concluir(p: _Peca, motivo: str | None, certo: bool, provavel: bool, sob_imagem: bool = False) -> tuple:
        motivos = p.motivos | {motivo} if motivo else p.motivos
        if esconde(motivos):
            return motivos, "certa", sob_imagem
        if provavel:
            return motivos | {"coberto"}, "provavel", False
        duvidas = p.duvidas if certo else p.duvidas | {"cor_incerta"}
        if p.letras_recorte:   # aparece só o que cai dentro delas, e o contorno das letras não é lido
            duvidas |= {"recortado"}
        return motivos | duvidas, "indeterminada" if duvidas else "certa", False

    def letras_desenhadas(self, de: int, areas: int, caixa: Caixa) -> float:
        """Quantas letras cabem no que a anotação pintou a partir de `de`: conta o que tem tamanho e contraste para ser letra e cai na página."""
        x, y, soma, vistas = (caixa[0] + caixa[2]) / 2, (caixa[1] + caixa[3]) / 2, 0.0, set()
        fundos = [((-math.inf, -math.inf, math.inf, math.inf), next((a.tinta[0] for a in reversed(self.areas[:areas]) if a.cobre and a.tem(x, y)), BRANCO))]
        for partes, cabem, cores in self.pintados[de:]:
            for parte in partes:
                x0, y0, x1, y1 = c = _cruza(parte, self.visivel)
                fundo = next(cor for f, cor in reversed(fundos) if f[0] <= x0 and f[1] <= y0 and x1 <= f[2] and y1 <= f[3])
                visivel = fundo is None or any(cor is None or _contraste(cor, fundo) >= CONTRASTE_NADA for cor in cores)
                if min(x1 - x0, y1 - y0) >= 0 and max(x1 - x0, y1 - y0) >= 2 and visivel and c not in vistas:
                    vistas.add(c)
                    soma += cabem
                if cores and (x1 - x0) * (y1 - y0) > 400 and len(fundos) < 50:
                    fundos.append((c, cores[0]))
        return soma

    # -------- digitalização
    def parte_com_imagem(self) -> float:
        """Que parte do que se vê da página está sob imagens com desenho, em pontos de uma grade."""
        imagens = [a for a in self.areas if a.imagem]
        if not imagens:
            return 0.0
        x0, y0, x1, y1 = self.visivel
        n, dentro = 20, 0
        for i in range(n):
            self.doc.conferir_prazo()
            x = x0 + (x1 - x0) * (i + 0.5) / n
            dentro += sum(any(a.tem(x, y0 + (y1 - y0) * (j + 0.5) / n) for a in imagens) for j in range(n))
        return dentro / n ** 2

    def texto_reconhecido(self, unidades: Iterable[_Unidade], parte: float, areas: _Areas) -> set[int]:
        """Os ids das unidades que são a camada de texto de uma digitalização: letra que não aparece (ou que a imagem cobre) numa página que é
        imagem, ou em cima de uma imagem que ocupa boa parte dela (o PJe encolhe a folha para pôr o carimbo na margem)."""
        x0, y0, x1, y1 = self.visivel
        grandes = [a for a in self.areas if a.imagem and
                   (min(a.caixa[2], x1) - max(a.caixa[0], x0)) * (min(a.caixa[3], y1) - max(a.caixa[1], y0)) >= 0.3 * (x1 - x0) * (y1 - y0)]
        somem = [u for u in unidades if u.sob_imagem or u.peca.motivos & NAO_SE_VE]
        if parte >= 0.8:
            return {id(u) for u in somem}
        achadas = []
        for u in somem:
            self.doc.conferir_prazo()
            x, y = u.peca.ponto((u.ini + u.fim) / 2, u.peca.ts + u.peca.corpo * CAIXA_ALTA / 2)
            if any(a.tem(x, y) for a in grandes) or self._sobre_letras_desenhadas(u, areas):
                achadas.append(u)
        # Numa página reconhecida sempre sobra um pedaço fora do lugar: um til, um número de página.
        quase_todas = sum(len(u.texto) for u in achadas) >= 0.8 * sum(len(u.texto) for u in somem)
        return {id(u) for u in (somem if quase_todas else achadas)}

    def _sobre_letras_desenhadas(self, u: _Unidade, areas: _Areas) -> bool:
        """Digitalização vetorizada: cada letra virou um desenho, e o texto reconhecido fica invisível em cima delas."""
        caixa = u.peca.caixa(u.ini, u.fim)
        if not all(map(math.isfinite, caixa)):
            return False
        x0, y0, x1, y1 = caixa
        maior = 2 * u.peca.altura
        desenhos = sum(x0 <= (c[0] + c[2]) / 2 <= x1 and y0 <= (c[1] + c[3]) / 2 <= y1 and c[2] - c[0] < maior and c[3] - c[1] < maior
                       for c in (areas.todas[i].caixa for i in areas.perto(caixa)))
        return desenhos >= max(2, len(u.texto.replace(" ", "")) / 2)


def _soltar_curtas(unidades: list[_Unidade]) -> None:
    """Não se sabe se a tinta de um JPEG, dada pela média, tapa mesmo a letra. Numa frase inteira, fica a dúvida; em poucas letras seguidas, é rubrica
    ou carimbo."""
    seguidas: list[_Unidade] = []
    for u in [*unidades, None]:
        if u and u.certeza == "indeterminada" and "coberto" in u.motivos:
            seguidas.append(u)
        elif not u or not u.texto.isspace():
            if sum(len(v.texto.strip()) for v in seguidas) < FRASE:
                for v in seguidas:
                    v.motivos, v.certeza = v.peca.motivos, "certa"
            seguidas = []


def _cores_parecidas(a: tuple[Cor | None, ...], b: tuple[Cor | None, ...]) -> bool:
    return any(c is None or d is None or max(abs(x - y) for x, y in zip(c, d)) < COR_DIFERENTE for c in a for d in b)


def _montes(unidades: list[_Unidade], abertas: dict[int, _Fila], iguais: set[int], quantas: Callable[[str, dict[str, bool]], int | None],
            basta: int, segue: int, parte: float) -> Iterator[int]:
    """As unidades seguidas em que `parte` das letras tem outras no mesmo lugar, `basta` ao todo na primeira e `segue` nas seguintes, se ao menos
    EMPILHADAS letras estão assim. Vão junto as que ficam entre elas e são só sinais ou caem sobre alguma outra."""
    def separada(n: int) -> bool:
        return n not in abertas and n not in iguais and any(map(str.isalnum, unidades[n].texto))

    monte: list[int] = []
    soma = 0
    for i in [*sorted(abertas), math.inf]:
        if monte and (i - monte[-1] > 3 * EMPILHADAS or sum(map(separada, range(monte[-1] + 1, i))) > 2):
            if soma >= EMPILHADAS:
                yield from (n for n in range(monte[0], monte[-1] + 1) if not separada(n))
            monte, soma = [], 0
        contas = [k for *_, texto, outras in (abertas[i].letras if i in abertas else ()) if (k := quantas(texto, outras)) is not None]
        if contas and sum(k >= (segue if monte else basta) for k in contas) >= parte * len(contas):
            monte.append(i)
            soma += sum(k >= basta for k in contas)


def _nao_acompanham(medidas: list[tuple]) -> Iterator[int]:
    """Onde começam as JANELA letras seguidas cuja largura não acompanha a da letra lida, nem como minúscula nem como versalete. Letras todas da mesma
    largura não dizem nada, a menos que sejam tão estreitas que não cabem nela: é um sinal só que diz ser uma frase."""
    if len(medidas) < JANELA:
        return
    _, ys, *lidas = zip(*medidas)
    y, yy, *resto = (list(accumulate(v, initial=0.0)) for v in (ys, map(mul, ys, ys), *(v for x in lidas for v in (x, map(mul, x, x), map(mul, x, ys)))))
    for i in range(len(ys) - JANELA + 1):
        j = i + JANELA
        soma_y = y[j] - y[i]
        varia_y = yy[j] - yy[i] - soma_y * soma_y / JANELA
        for x, xx, xy in (resto[:3], resto[3:]):
            soma_x = x[j] - x[i]
            varia_x = xx[j] - xx[i] - soma_x * soma_x / JANELA
            if min(varia_x, varia_y) < 0.06:
                acompanha = soma_y > JANELA * math.log(LETRA_ESTREITA)
            else:
                acompanha = xy[j] - xy[i] - soma_x * soma_y / JANELA >= ACOMPANHA * math.sqrt(varia_x * varia_y)
            if acompanha:
                break
        else:
            yield i


def _por_desenho(p: _Peca) -> list[tuple[list, Aspecto]]:
    """Reparte o que um comando mostra onde a fonte deixa de desenhar as letras, ou volta a desenhar. Quem decide é a palavra: uma letra que falta na
    fonte não faz dela um recado."""
    partes: list[tuple[list, Aspecto]] = []
    palavra: list = []
    dela: list[Aspecto] = []

    def fechar() -> None:
        nonlocal palavra, dela
        como = sorted(dela, key=itemgetter(0))[len(dela) // 2] if dela else partes[-1][1] if partes else COMUM
        if partes and partes[-1][1] == como:
            partes[-1][0].extend(palavra)
        else:
            partes.append((palavra, como))
        palavra, dela = [], []

    for item in p.itens:
        if not isinstance(item, bytes):
            if p._separa(-item / 1000 * p.corpo * p.th):
                fechar()
            palavra.append(item)
            continue
        for codigo in p.fonte.separar(item):
            texto = p.fonte[codigo][0]
            palavra.append(p.fonte.juntar(codigo))
            if any(map(str.isalnum, texto)):
                dela.append(p.fonte.raras.get(codigo, COMUM))
            if texto.isspace() or len(dela) >= DUZIA:
                fechar()
    fechar()
    return partes


def _palavras(letras: list[tuple[str, float, float]]) -> Iterator[list[tuple[str, float, float]]]:
    atual: list[tuple[str, float, float]] = []
    for letra in letras:
        atual.append(letra)
        if letra[0].isspace():
            yield atual
            atual = []
    if atual:
        yield atual


_COMANDOS: dict[bytes, Callable] = {
    b"q": _Interprete._q, b"Q": _Interprete._Q, b"cm": _Interprete._cm, b"w": _Interprete._w, b"J": _Interprete._J, b"d": _Interprete._d,
    b"gs": _Interprete._gs,
    b"g": lambda s, o: s._cor(CINZA, o, False), b"G": lambda s, o: s._cor(CINZA, o, True),
    b"rg": lambda s, o: s._cor(RGB, o, False), b"RG": lambda s, o: s._cor(RGB, o, True),
    b"k": lambda s, o: s._cor(CMYK, o, False), b"K": lambda s, o: s._cor(CMYK, o, True),
    b"cs": lambda s, o: s._espaco_atual(o, False), b"CS": lambda s, o: s._espaco_atual(o, True),
    b"sc": lambda s, o: s._cor(s.e.espaco, o, False), b"scn": lambda s, o: s._cor(s.e.espaco, o, False),
    b"SC": lambda s, o: s._cor(s.e.espaco_traco, o, True), b"SCN": lambda s, o: s._cor(s.e.espaco_traco, o, True),
    b"BT": _Interprete._BT, b"ET": _Interprete._ET, b"Tf": _Interprete._Tf, b"Tc": _Interprete._Tc, b"Tw": _Interprete._Tw, b"Tz": _Interprete._Tz,
    b"TL": _Interprete._TL, b"Ts": _Interprete._Ts, b"Tr": _Interprete._Tr, b"Td": _Interprete._Td, b"TD": _Interprete._TD, b"Tm": _Interprete._Tm,
    b"T*": _Interprete._linha, b"Tj": _Interprete._Tj, b"TJ": _Interprete._TJ, b"'": _Interprete._apostrofo, b'"': _Interprete._aspas,
    b"m": _Interprete._m, b"l": _Interprete._l, b"h": _Interprete._h, b"re": _Interprete._re, b"W": _Interprete._W, b"W*": _Interprete._W2,
    b"c": lambda s, o: s._curva(o, b"c"), b"v": lambda s, o: s._curva(o, b"v"), b"y": lambda s, o: s._curva(o, b"y"),
    b"n": lambda s, o: s._fim_do_caminho(), b"f": lambda s, o: s._fim_do_caminho(True), b"F": lambda s, o: s._fim_do_caminho(True),
    b"f*": lambda s, o: s._fim_do_caminho(True, True), b"B": lambda s, o: s._fim_do_caminho(True, traco=True),
    b"B*": lambda s, o: s._fim_do_caminho(True, True, True), b"b": lambda s, o: s._fim_do_caminho(True, False, True, True),
    b"b*": lambda s, o: s._fim_do_caminho(True, True, True, True), b"S": lambda s, o: s._fim_do_caminho(traco=True),
    b"s": lambda s, o: s._fim_do_caminho(traco=True, fechar=True),
    b"sh": _Interprete._sh, b"Do": _Interprete._Do, b"INLINE IMAGE": _Interprete._imagem_no_texto,
    b"BMC": _Interprete._BMC, b"BDC": _Interprete._BDC, b"EMC": _Interprete._EMC,
}


# ------------------------------------------------------------------ das peças aos trechos
class _Folha:
    """Do espaço da página para a página como aparece na tela."""

    def __init__(self, pagina: Any) -> None:
        self.x, self.y, self.largura, self.altura = _caixa(pagina)
        self.giro = _rotacao(pagina)

    def na_tela(self, caixa: Caixa) -> Caixa | None:
        if not all(map(math.isfinite, caixa)):
            return None
        pontos = []
        for x, y in ((caixa[0] - self.x, caixa[1] - self.y), (caixa[2] - self.x, caixa[3] - self.y)):
            pontos.append({0: (x, self.altura - y), 90: (y, x), 180: (self.largura - x, y), 270: (self.altura - y, self.largura - x)}[self.giro])
        return tuple(round(v, 2) for v in _envelope(pontos))


def _sem_repetidas(unidades: list[_Unidade]) -> list[_Unidade]:
    """Negrito e sombra feitos com o mesmo texto duas vezes, deslocado menos de um ponto, contam uma vez, com a aparência da que se vê.

    Só vale para a sequência repetida, que vem logo depois do original ou tem o tamanho de uma palavra. Letra que cai por acaso em cima de outra
    igual é texto, e a do monte de letras também: outro programa as extrai."""
    com_texto = [u for u in unidades if not u.texto.isspace()]
    vistas: dict[tuple, int] = {}
    copias: dict[int, tuple[int, float, float]] = {}    # de cada cópia, o original e o deslocamento
    for n, u in enumerate(com_texto):
        x, y = u.peca.ponto(u.ini, u.peca.ts)
        if "comprimida" in u.motivos or not (math.isfinite(x) and math.isfinite(y)):
            continue
        limite, i, j = min(1.0, 0.12 * u.peca.altura), int(x // 1), int(y // 1)
        for m in (vistas.get((u.texto, i + a, j + b)) for a in (0, -1, 1) for b in (0, -1, 1)):
            if m is None:
                continue
            outra = com_texto[m]
            ox, oy = outra.peca.ponto(outra.ini, outra.peca.ts)
            if math.hypot(x - ox, y - oy) < limite and abs(outra.peca.altura - u.peca.altura) < 0.2 * u.peca.altura:
                copias[n] = m, x - ox, y - oy
                break
        else:
            vistas[(u.texto, i, j)] = n
    fora: set[int] = set()
    n, ultima = 0, -1                   # ultima: a última que fica
    while n < len(com_texto):
        de, n = n, n + 1
        if de not in copias:
            ultima = de
            continue
        original, dx, dy = copias[de]
        while n in copias and copias[n][0] == original + n - de and math.hypot(copias[n][1] - dx, copias[n][2] - dy) < 0.1:
            n += 1
        if ultima >= original + n - de and sum(len(u.texto.strip()) for u in com_texto[de:n]) < SEQUENCIA:
            ultima = n - 1
            continue
        for u, outra in zip(com_texto[de:n], com_texto[original:original + n - de]):
            fora.add(id(u))
            if u.falta < outra.falta:
                outra.motivos, outra.certeza, outra.sob_imagem = u.motivos, u.certeza, u.sob_imagem
            elif "cor_fundo" in u.motivos and not outra.falta:    # escrita por cima, a cópia da cor da folha apaga a outra
                outra.motivos, outra.certeza = outra.motivos | {"coberto"}, "indeterminada"
    return [u for u in unidades if id(u) not in fora]


def _passo(ant: _Unidade, u: _Unidade) -> tuple[float, float] | None:
    """Quanto a unidade anda para a frente e para baixo a partir do fim da anterior, em relação ao corpo; None se muda de direção."""
    p, q = ant.peca, u.peca
    sinal = 1 if q.corpo * q.th >= 0 else -1
    base, outra = math.hypot(q.m[0], q.m[1]), math.hypot(p.m[0], p.m[1])
    corpo = max(p.altura, q.altura)
    if not base or not outra or not corpo or (q.m[0] * p.m[0] + q.m[1] * p.m[1]) / (base * outra) < 0.97:
        return None
    dx, dy = q.m[0] / base * sinal, q.m[1] / base * sinal
    (ax, ay), (bx, by) = p.ponto(ant.fim, p.ts), q.ponto(u.ini, q.ts)
    frente, sobe = (bx - ax) * dx + (by - ay) * dy, (by - ay) * dx - (bx - ax) * dy
    if q.m[0] * q.m[3] - q.m[1] * q.m[2] < 0:   # texto espelhado: o alto da letra fica do outro lado
        sobe = -sobe
    return frente / (max(p.largura_letra, q.largura_letra) or 1), -sobe * (1 if q.corpo >= 0 else -1) / corpo


def _em_fila(unidades: list[_Unidade]) -> bool:
    """Há 8 letras sem mapa seguidas na mesma linha?"""
    linhas, ant = "", None
    for u in unidades:
        passo = _passo(ant, u) if ant else None
        if passo is None or abs(passo[1]) > 0.5:
            linhas += "\n"
        linhas += "*" if u.peca.fonte.simbolos else "".join(u.texto.split())
        ant = u
    return "\ufffd" * 8 in linhas


def _em_corpos(u: _Unidade) -> float:
    return abs(u.fim - u.ini) * math.hypot(u.peca.m[0], u.peca.m[1]) / (u.peca.largura_letra or 1)


def _recuos_no_monte(unidades: list[_Unidade], passos: list[tuple[float, float] | None]) -> set[int]:
    """Quais voltas para trás não separam palavras: as de pedaços postos uns sobre os outros que já trazem os seus espaços ("Env", "ie ", "os d").
    Se não os trazem, cada pedaço é uma palavra. `passos`: entre cada unidade com texto e a seguinte."""
    com_texto = [n for n, u in enumerate(unidades) if not u.texto.isspace()]
    saida: set[int] = set()
    monte: list[int] = []
    com_espaco = False                  # algum começa ou acaba com espaço
    for k, p in enumerate([*passos, None]):
        ant, u = (unidades[com_texto[k]], unidades[com_texto[k + 1]]) if p else (None, None)
        if p is None or abs(p[1]) > 0.5:
            if com_espaco and len(monte) > 1:
                texto = "".join(u.texto for u in unidades[com_texto[monte[0]]:com_texto[monte[-1] + 1] + 1])
                if sum(texto.count(c) for c in _ESPACOS) * 12 >= len(texto):
                    saida.update(monte)
            monte, com_espaco = [], False
        elif p[0] < -FOLGA_PALAVRA and _em_corpos(ant) + _em_corpos(u) + p[0] > 0:
            monte.append(k)
            com_espaco = com_espaco or com_texto[k + 1] - com_texto[k] > 1 or ant.texto[-1] in _ESPACOS or u.texto[0] in _ESPACOS
    return saida


_LETRA_RTL = r"\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc"
_DA_DIREITA = re.compile(f"[{_LETRA_RTL}](?:[{_LETRA_RTL}\\s.,;:!?'-]*[{_LETRA_RTL}])?")   # hebraico e árabe: o PDF guarda na ordem do desenho


def _montar(unidades: list[_Unidade], folha: _Folha, pagina: int, camada: str, ocr: set[int]) -> list[Trecho]:
    unidades = _sem_repetidas(unidades)
    trechos: list[Trecho] = []
    com_texto = [u for u in unidades if not u.texto.isspace()]
    passos = [_passo(a, b) for a, b in zip(com_texto, com_texto[1:])]
    descidas = [p[1] for p in passos if p and 0.5 < p[1] < 4]
    paragrafo = max(1.9, 1.3 * median(descidas)) if descidas else 1.9   # petição em espaço um e meio não vira um parágrafo por linha
    passo, juntos = iter(enumerate(passos)), _recuos_no_monte(unidades, passos)
    ant, espaco, partes, aparencia, caixa = None, False, [], None, None

    def fechar() -> None:
        if partes:
            trechos[-1].texto, trechos[-1].retangulo = "".join(partes), folha.na_tela(caixa)
            partes.clear()

    for u in unidades:
        if u.texto.isspace():
            espaco = True
            continue
        if ant is None:
            separa = "\n\n"
        else:
            k, p = next(passo)
            if p is None or p[1] > paragrafo or p[1] < -0.5:
                separa = "\n\n"
            elif p[1] > 0.5:
                separa = "\n"
            else:
                separa = " " if espaco or u.texto[0] in _ESPACOS or p[0] > FOLGA_PALAVRA or (p[0] < -1 and k not in juntos) else ""
        texto = u.texto.strip(_ESPACOS)
        espaco = u.texto[-1] in _ESPACOS
        if any(c in texto for c in "\t\r\n") or "  " in texto:
            texto = re.sub(r"[ \t\r\n]+", " ", texto)
        if any(c >= "\u0590" for c in texto):
            texto = _DA_DIREITA.sub(lambda m: m[0][::-1], texto)
        reconhecido = id(u) in ocr
        motivos = u.motivos & {"fora_da_pagina", "recortado", "camada_desligada", "oculto"} if reconhecido else u.motivos
        propria = ("ocr" if reconhecido else camada, tuple(m for m in MOTIVOS if m in motivos), u.certeza)
        lugar = u.peca.caixa(u.ini, u.fim, -0.2, 0.8)
        if "\n" in separa or propria != aparencia:
            fechar()
            trechos.append(Trecho("", separa, pagina, propria[0], motivos=propria[1], certeza=propria[2]))
            aparencia, caixa = propria, lugar
        else:
            partes.append(separa)
            caixa = (min(caixa[0], lugar[0]), min(caixa[1], lugar[1]), max(caixa[2], lugar[2]), max(caixa[3], lugar[3]))
        partes.append(texto)
        ant = u
    fechar()
    return trechos


# ------------------------------------------------------------------ leitura do arquivo
_FORA = ("fora_do_texto",)
_FORMAS = ("/Square", "/Circle", "/Ink", "/Line", "/PolyLine", "/Polygon", "/FreeText", "/Highlight")   # as que o leitor desenha sozinho
_PROPRIEDADES = {"/Title": "Título", "/Author": "Autor", "/Subject": "Assunto", "/Keywords": "Palavras-chave"}
_SEM_INTERESSE = ("/CreationDate", "/ModDate", "/Producer", "/Creator", "/Trapped")
_NOMES_XMP = {"title": "Título", "description": "Descrição", "creator": "Autor", "subject": "Palavras-chave", "keywords": "Palavras-chave"}
_XMP_SEM_INTERESSE = frozenset(("producer", "creatortool", "softwareagent", "createdate", "modifydate", "metadatadate", "date", "when",
                               "documentid", "instanceid", "originaldocumentid", "versionid", "format", "part", "conformance", "trapped"))
_AVISOS = {
    "pagina_ilegivel": "páginas que não puderam ser lidas",
    "desenho_ilegivel": "páginas com um desenho que não pôde ser lido",
    "texto_ilegivel": "páginas com trechos que não puderam ser lidos",
    "pagina_so_imagem": "páginas sem texto: só a imagem, que não foi lida",
    "imagem_nao_lida": "páginas com pouco texto e uma imagem grande, que não foi lida",
    "pagina_so_desenho": "páginas sem texto: só desenhos, que não foram lidos",
    "texto_em_padrao": "páginas com texto dentro de um padrão de preenchimento, que não foi lido",
    "fonte_sem_mapa": "páginas com letras que o arquivo não diz quais são",
    "anexo_nao_lido": "arquivos anexados que não foram abertos",
    "anexo_protegido": "arquivos anexados protegidos por senha",
    "propriedades_ilegiveis": "propriedades do arquivo que não puderam ser lidas",
    "anotacao_ilegivel": "páginas com anotações ou campos que não puderam ser lidos",
    "parte_desconhecida": "partes do arquivo, fora das páginas, que não puderam ser lidas",
}


class _Anotada:
    """Uma anotação, com o que o desenho dela mostrou."""
    __slots__ = ("dic", "de", "ate", "some", "desenhos", "amostra")

    def __init__(self, dic: DictionaryObject, de: int) -> None:
        self.dic, self.de, self.ate = dic, de, de      # as peças de texto que ela pôs na página
        self.some = ""                                 # o motivo de ela não aparecer
        self.desenhos: float | None = None             # quantas letras podem estar no desenho da aparência gravada; None se não há aparência
        self.amostra = False                           # a peça é só uma letra, para saber como o texto do campo vai aparecer


def _cor_solta(v: Any) -> Cor | None:
    """A cor de uma lista de números: o que ela é depende de quantos são."""
    v = [_obj(x) for x in _lista(v)]
    return {1: CINZA, 3: RGB, 4: CMYK}[len(v)].rgb(v) if len(v) in (1, 3, 4) else None


def _contornos_da_forma(a: DictionaryObject, tipo: str, caixa: Caixa, largura: float) -> list[list[tuple[float, float]]]:
    x0, y0, x1, y1 = caixa
    if tipo in ("/Square", "/Circle"):   # a borda fica dentro do retângulo
        meia = min(largura, x1 - x0, y1 - y0) / 2
        x0, y0, x1, y1 = x0 + meia, y0 + meia, x1 - meia, y1 - meia
    if tipo == "/Circle":
        voltas = [2 * math.pi * k / 32 for k in range(32)]
        return [[((x0 + x1 + (x1 - x0) * math.cos(k)) / 2, (y0 + y1 + (y1 - y0) * math.sin(k)) / 2) for k in voltas]]
    if tipo in ("/Square", "/FreeText"):
        return [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]
    if tipo == "/Highlight":   # um quadrilátero a cada oito números, na ordem em que se escreve: em cima e depois embaixo
        v = [float(_obj(k)) for k in _lista(a.get("/QuadPoints"))]
        return [[(v[k + i], v[k + i + 1]) for i in (0, 2, 6, 4)] for k in range(0, len(v) - 7, 8)]
    riscos = _lista(a.get("/InkList")) if tipo == "/Ink" else [a.get("/L" if tipo == "/Line" else "/Vertices")]
    return [list(zip(v[::2], v[1::2])) for v in ([float(_obj(k)) for k in _lista(r)] for r in riscos)]


class _LeituraPdf:
    def __init__(self, dados: Any, fim: float, max_letras: int, max_memoria: int, nivel: int, avancar: Callable[[int, int], None]) -> None:
        self.leitor = _leitor(dados) if isinstance(dados, bytes) else _leitor_direto(dados)
        self.doc = _Documento(self.leitor, fim, max_letras, max_memoria)
        self.nivel, self.avancar = nivel, avancar
        self.saida = Leitura("pdf", paginas=len(self.leitor.pages))
        self._faltou: dict[tuple[str, str], tuple[set[int], list[int]]] = {}
        self._letras = self._conteudo = self._memoria = 0
        self._campos_vistos: set[Any] = set()
        self._anexos: dict[Any, Any] = {}
        self._notas: dict[tuple, tuple[str, str]] = {}
        if self.doc.camadas_ilegiveis:
            self._faltar("parte_desconhecida", texto="camadas do arquivo que não puderam ser lidas: um texto desligado na tela pode ter contado como visível")

    def ler(self, paginas: list[int] | None) -> Leitura:
        total = self.saida.paginas
        if paginas is not None:
            if fora := [n for n in paginas if not 1 <= n <= total]:
                raise ErroVerificacao("pagina_inexistente", f"A página {fora[0]} não existe: o PDF tem {total} página(s).")
            numeros = sorted(set(paginas))
        else:
            numeros = range(1, total + 1)
        if len(numeros) > MAX_PAGINAS_TEXTO:
            raise _extenso(f"ele tem mais de {MAX_PAGINAS_TEXTO} páginas")
        for feitas, numero in enumerate(numeros, 1):
            self.doc.conferir_prazo()
            try:
                self._pagina(self.leitor.pages[numero - 1], numero, completa=paginas is None)
            except (ErroPdf, MemoryError):
                raise
            except Exception:                 # quebrada, ou grande demais: as outras se leem
                self._faltar("pagina_ilegivel", numero)
            self.avancar(feitas, len(numeros))
        if paginas is None:
            for parte in (self._propriedades, self._marcadores, self._campos_sem_pagina, self._xfa, self._estrutura, self._arquivos_anexados):
                self.doc.conferir_prazo()
                try:
                    parte()
                except (ErroPdf, MemoryError):
                    raise
                except Exception:
                    self._faltar("parte_desconhecida")
        self.saida.nao_lido = [NaoLido(c, t, tuple(sorted(p)), n[0] or len(p)) for (c, t), (p, n) in self._faltou.items()]
        return self.saida

    def _faltar(self, codigo: str, pagina: int | None = None, quantos: int = 1, texto: str = "") -> None:
        paginas, soma = self._faltou.setdefault((codigo, texto or _AVISOS[codigo]), (set(), [0]))
        if pagina:
            paginas.add(pagina)
        else:
            soma[0] += quantos

    def _por(self, texto: str, camada: str, *, pagina: int | None = None, local: str = "", motivos: tuple[str, ...] = (),
             certeza: str = "certa", retangulo: Caixa | None = None, antes: str = "\n\n") -> None:
        if texto:
            self._contar(texto)
            self.saida.trechos.append(Trecho(texto, antes, pagina, camada, local, motivos, certeza, retangulo))

    def _contar(self, texto: str) -> None:
        self._letras += len(texto)
        self.doc.conferir_letras(self._letras)
        self._memoria += TRECHO + len(texto)
        if self._memoria > self.doc.max_memoria * 2 // 3:
            raise _extenso("o texto dele vem em pedaços demais")

    # -------- página
    def _pagina(self, pagina: Any, numero: int, completa: bool) -> None:
        folha = _Folha(pagina)
        self.doc.nova_pagina()
        visivel = (folha.x, folha.y, folha.x + folha.largura, folha.y + folha.altura)
        try:
            media = _cantos(pagina.mediabox)
        except (TypeError, ValueError):
            media = visivel
        unidade = _obj(pagina.get("/UserUnit"))   # quantos pontos vale uma unidade da página
        t = _Interprete(self.doc, media, visivel, float(unidade) if isinstance(unidade, (int, float)) and unidade > 0 else 1.0)
        partes = _conteudos(pagina)
        try:
            t.conteudo = _bytes_de_conteudo(partes, MAX_CONTEUDO_PAGINA)
            self._conteudo += t.conteudo
            if self._conteudo > MAX_CONTEUDO_TEXTO:
                raise _extenso("o conteúdo das páginas é grande demais")
            if t.conteudo > MAX_CONTEUDO_PAGINA:
                raise _PaginaPesada
            recursos = _Recursos(_dic(pagina.get("/Resources")))
            if partes:
                comandos, _, ocupam = self.doc.abrir(pagina["/Contents"])
                t.executar(comandos, recursos)
                self.doc.ocupar(-ocupam)
                del comandos
        finally:
            _largar(partes)
        do_corpo = len(t.pecas)
        diferentes = t.trocar_sem_mapa()
        anotacoes = []
        for a in _lista(pagina.get("/Annots")):
            self.doc.conferir_prazo()
            anotacoes.append(self._aparencia(t, a, recursos))
        areas = _Areas(t.areas, self.doc)
        unidades = t.olhar(areas)
        corpo = [u for p in unidades[:do_corpo] for u in p]
        parte = t.parte_com_imagem()
        ocr = t.texto_reconhecido(corpo, parte, areas)
        trechos = _montar(corpo, folha, numero, "corpo", ocr)
        for x in trechos:
            self._contar(x.texto)
        self.saida.trechos += trechos
        for texto in dict.fromkeys(diferentes):
            self._por(texto, "descricao", pagina=numero, motivos=_FORA)
        if completa:
            for x in anotacoes:
                self.doc.conferir_prazo()
                try:
                    self._anotacao(x, _montar([u for p in unidades[x.de:x.ate] for u in p], folha, numero, "corpo", set()), folha, numero)
                except _ERROS_DE_COMANDO:
                    self._faltar("anotacao_ilegivel", numero)
        self._avisar_da_pagina(t, [u for p in unidades for u in p], trechos, parte, numero)

    def _avisar_da_pagina(self, t: _Interprete, unidades: list[_Unidade], trechos: list[Trecho], parte: float, numero: int) -> None:
        if t.falhou_desenho:
            self._faltar("desenho_ilegivel", numero)
        if t.falhou_texto:
            self._faltar("texto_ilegivel", numero)
        if t.texto_em_padrao:
            self._faltar("texto_em_padrao", numero)
        sem_mapa = sum(p.sem_mapa for p in t.pecas if not p.fonte.simbolos)
        # Poucas e soltas são marcadores de lista e símbolos; em fila ou escondidas, podem ser um recado.
        if sem_mapa and (sem_mapa >= 3 and sem_mapa * 100 >= t.letras or _em_fila(unidades)
                         or any(u.escondida and "\ufffd" in u.texto and not u.peca.fonte.simbolos for u in unidades)):
            self._faltar("fonte_sem_mapa", numero)
        a_vista = sum(len(x.texto) for x in trechos if not x.escondido)
        if not trechos and parte >= 0.1:
            self._faltar("pagina_so_imagem", numero)
        elif not trechos and t.tracos >= 50:
            self._faltar("pagina_so_desenho", numero)
        elif parte >= 0.5 and a_vista < POUCO_TEXTO and not any(x.camada == "ocr" for x in trechos):
            self._faltar("imagem_nao_lida", numero)

    # -------- anotações e campos
    def _aparencia(self, t: _Interprete, bruto: Any, recursos: _Recursos) -> _Anotada:
        """Desenha a anotação por cima da página."""
        a = _dic(bruto)
        x = _Anotada(a, len(t.pecas))
        pintados, areas, tipo = len(t.pintados), len(t.areas), a.get("/Subtype")
        try:
            marcas = int(_obj(a.get("/F")) or 0)
            x0, y0, x1, y1 = _cantos(_lista(a.get("/Rect"))) if len(_lista(a.get("/Rect"))) == 4 else (0.0, 0.0, 0.0, 0.0)
            v = t.visivel
            if marcas & (2 | 32) or x1 - x0 < 0.1 or y1 - y0 < 0.1:
                x.some = "oculto"
            elif "/OC" in a and self.doc.desligada(_bruto(a, "/OC")):
                x.some = "camada_desligada"
            elif x1 <= v[0] or x0 >= v[2] or y1 <= v[1] or y0 >= v[3]:
                x.some = "fora_da_pagina"
            normal = _bruto(_dic(a.get("/AP")), "/N")
            if not isinstance(_obj(normal), StreamObject):
                normal = _bruto(_dic(normal), str(_obj(a.get("/AS")) or "/Off"))
            forma = _obj(normal)
            t.e, t.rec, t.anotacao = _Estado((-math.inf, -math.inf, math.inf, math.inf)), recursos, tipo
            t.oculta, t.desligadas = x.some == "oculto", int(x.some == "camada_desligada")
            t.nem_todos = tipo == "/Link"
            if isinstance(forma, StreamObject) and tipo != "/Popup":
                m = _lista(forma.get("/Matrix"))
                m = tuple(float(k) for k in m) if len(m) == 6 else (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                b = _lista(forma.get("/BBox"))
                b = _envelope(_pontos_da_caixa(m, *_cantos(b))) if len(b) == 4 else (0.0, 0.0, x1 - x0, y1 - y0)
                sx, sy = ((x1 - x0) / (b[2] - b[0]) if b[2] > b[0] else 1.0), ((y1 - y0) / (b[3] - b[1]) if b[3] > b[1] else 1.0)
                t.desenho(normal, forma, (sx, 0.0, 0.0, sy, x0 - b[0] * sx, y0 - b[1] * sy))
                x.desenhos = t.letras_desenhadas(pintados, areas, (x0, y0, x1, y1)) if tipo in ("/FreeText", "/Widget") else 0
            elif not x.some and _obj(_bruto(_dic(a.get("/AP")), "/N")) is None:
                self._sem_aparencia(t, x, (x0, y0, x1, y1))
        except _ERROS_DE_COMANDO:
            t.falhou_desenho = True
        t.oculta, t.desligadas, t.nem_todos, t.anotacao, x.ate = False, 0, False, "", len(t.pecas)
        return x

    def _sem_aparencia(self, t: _Interprete, x: _Anotada, caixa: Caixa) -> None:
        """O que o próprio programa de leitura desenha: a forma, com a cor, a largura e a opacidade que a anotação declara, e no campo uma letra de
        amostra, com a cor e o corpo que o texto terá."""
        a, tipo, (x0, y0, x1, y1), e = x.dic, x.dic.get("/Subtype"), caixa, t.e
        if tipo in _FORMAS:
            borda, estilo = _lista(a.get("/Border")), _dic(a.get("/BS"))
            e.largura = float(_obj(estilo["/W"] if "/W" in estilo else borda[2] if len(borda) > 2 else 1))
            e.tracejado, e.ponta = estilo.get("/S") == "/D" or len(borda) > 3, int(tipo == "/Ink")
            e.alfa = e.alfa_traco = float(_obj(a.get("/CA", 1.0)))
            e.cor, e.cor_traco = _cor_solta(a.get("/IC")), _cor_solta(a.get("/C"))
            if tipo in ("/FreeText", "/Highlight"):   # nelas, /C é o fundo
                e.cor, e.cor_traco, e.mistura = e.cor_traco, None, "/Normal" if tipo == "/FreeText" else "/Multiply"
            t.nem_todos = tipo in ("/Line", "/PolyLine", "/Polygon")
            for t._caminho in ([c] for c in _contornos_da_forma(a, tipo, caixa, e.largura)):
                t._fim_do_caminho(e.cor is not None, traco=e.cor_traco is not None, fechar=tipo not in ("/Ink", "/Line", "/PolyLine"))
        elif tipo == "/Widget":
            formulario = _dic(self.doc.raiz.get("/AcroForm"))
            comandos = ContentStream(None, self.leitor, "bytes")
            comandos.set_data((_texto(self._herdado(a, "/DA")) or _texto(formulario.get("/DA"))).encode("latin-1", "replace"))
            t.executar([c for c in comandos.operations if c[1] in (b"Tf", b"g", b"rg", b"k")], _Recursos(_dic(formulario.get("/DR")), t.rec))
            if fundo := _cor_solta(_dic(a.get("/MK")).get("/BG")):
                t._pintar([_pontos_da_caixa(e.ctm, *caixa)], False, fundo, 1.0)
            e.fonte, e.corpo = None, e.corpo or 12.0   # corpo 0: o programa escolhe o que couber
            t.tm = (1.0, 0.0, 0.0, 1.0, x0 + 2, (y0 + y1 - CAIXA_ALTA * e.corpo) / 2)
            t._mostrar([b"x"])
            t.pecas[-1].texto, t.pecas[-1].sem_mapa = "x", 0
            x.amostra = True

    def _nota(self, a: DictionaryObject, chave: str, numero: int) -> tuple[str, str]:
        """O texto de /Contents ou de /RC e a essência dele. Milhares de anotações podem apontar para o mesmo texto, que é lido uma vez."""
        bruto = _bruto(a, chave)
        guardado = chave, _chave(bruto)
        if bruto is None:
            return "", ""
        if guardado not in self._notas:
            texto = _texto(bruto)
            if len(texto) > MAX_XML:
                self._faltar("anotacao_ilegivel", numero)
                texto = ""
            if chave == "/RC":
                raiz = _xml(texto.encode()) if texto else None
                texto = " ".join("".join(raiz.itertext()).split()) if raiz is not None else ""
            self._notas[chave, self.doc._chave(bruto)] = texto, _essencia(texto)
        return self._notas[guardado]

    def _anotacao(self, x: _Anotada, desenhado: list[Trecho], folha: _Folha, numero: int) -> None:
        a, tipo, motivos, certeza = x.dic, x.dic.get("/Subtype"), (x.some,) if x.some else (), "certa"
        caixa = _lista(a.get("/Rect"))
        onde = {"pagina": numero, "retangulo": folha.na_tela(_cantos(caixa)) if len(caixa) == 4 else None}
        campo = tipo == "/Widget"
        nome = self._nome_do_campo(a) if campo else ""
        if x.amostra:
            motivos, certeza, desenhado = desenhado[0].motivos, desenhado[0].certeza, []
        for d in desenhado:
            d.camada, d.local = "campo" if campo else "anotacao", nome
            self._contar(d.texto)
        self.saida.trechos += desenhado
        mostrado = _essencia("".join(d.texto for d in desenhado))
        # A aparência gravada pode trazer as letras como imagem, como traços ou numa fonte sem mapa: só a que não tem lugar para elas não as mostra.
        refeita = campo and _obj(_dic(self.doc.raiz.get("/AcroForm")).get("/NeedAppearances"))   # o programa desenha o campo de novo
        cabem = math.inf if x.desenhos is None or refeita else x.desenhos + sum(len(d.texto) for d in desenhado if not d.escondido)
        if campo:
            self._campo(a, nome, motivos, onde, mostrado, certeza, cabem)
        elif tipo != "/Popup":
            conteudo, essencia = self._nota(a, "/Contents", numero)
            if essencia not in mostrado or not mostrado:
                # O que não está escrito na anotação desenhada só se vê com o ponteiro em cima, no link, ou não se vê, na caixa de texto.
                fora = mostrado or tipo == "/Link" or (tipo == "/FreeText" and cabem < len(essencia))
                self._por(conteudo, "anotacao", motivos=_FORA if fora and not x.some else motivos, **onde)
            rico, essencia_rica = self._nota(a, "/RC", numero)
            if essencia_rica not in essencia + "\n" + mostrado:
                self._por(rico, "anotacao", motivos=_FORA, **onde)
        endereco = _texto(_dic(a.get("/A")).get("/URI"))
        self._por(endereco, "link", motivos=_FORA, **onde)
        if tipo == "/FileAttachment":
            self._guardar_anexo(_bruto(a, "/FS"))

    @staticmethod
    def _herdado(campo: DictionaryObject, chave: str) -> Any:
        for _ in range(MAX_NIVEIS):
            if chave in campo:
                return _obj(campo.get(chave))
            if not (campo := _dic(campo.get("/Parent"))):
                break
        return None

    @staticmethod
    def _nome_do_campo(campo: DictionaryObject) -> str:
        partes = []
        for _ in range(MAX_NIVEIS):
            if parte := _texto(campo.get("/T")):
                partes.append(parte)
            if not (campo := _dic(campo.get("/Parent"))):
                break
        return ".".join(reversed(partes))

    def _campo(self, campo: DictionaryObject, nome: str, motivos: tuple[str, ...], onde: dict, mostrado: str = "", certeza: str = "certa",
               cabem: float = math.inf) -> None:
        """O valor, o valor de fábrica, a dica e o nome de exportação. O que a aparência do campo já mostrou não se repete."""
        dono = campo if "/T" in campo or "/Parent" not in campo else _dic(campo.get("/Parent"))
        chave = _chave(getattr(dono, "indirect_reference", None) or dono)   # o campo escrito dentro da página não tem referência
        if chave in self._campos_vistos:
            return
        self._campos_vistos.add(chave)
        botao = self._herdado(campo, "/FT") in ("/Btn", "/Sig")

        def valor(qual: str) -> str:
            v = self._herdado(campo, qual)
            return "" if botao else "; ".join(filter(None, map(_texto, v))) if isinstance(v, ArrayObject) else _texto(v)

        de_apertar = botao and int(self._herdado(campo, "/Ff") or 0) & 1 << 16
        atual = _texto(_dic(campo.get("/MK")).get("/CA")) if de_apertar else valor("/V")   # do botão, o que se lê é a legenda
        if not (e := _essencia(atual)) or e not in mostrado:
            self._por(atual, "campo", local=nome, motivos=motivos or (_FORA if mostrado or cabem < len(e) else ()), certeza=certeza, **onde)
        for texto in dict.fromkeys((valor("/DV"), _texto(self._herdado(campo, "/TU")), _texto(self._herdado(campo, "/TM")))):
            if texto not in (atual, nome):
                self._por(texto, "campo", local=nome, motivos=_FORA, **onde)

    def _campos_sem_pagina(self) -> None:
        pilha, vistos = [x for x in reversed(_lista(_dic(self.doc.raiz.get("/AcroForm")).get("/Fields")))], set()
        while pilha:
            bruto = pilha.pop()
            chave, campo = _chave(bruto), _dic(bruto)
            if chave in vistos:
                continue
            vistos.add(chave)
            self._conferir_nos(len(vistos))
            filhos = _lista(campo.get("/Kids"))
            if any("/T" in _dic(f) for f in filhos):
                pilha += reversed(filhos)
            else:
                self._campo(campo, self._nome_do_campo(campo), _FORA, {})

    def _conferir_nos(self, n: int) -> None:
        if n > MAX_NOS:
            raise _extenso("ele tem marcadores, campos ou descrições demais")
        if not n & 255:
            self.doc.conferir_prazo()

    # -------- arquivo
    def _propriedades(self) -> None:
        vistos: set[str] = set()

        def por(texto: str, local: str) -> None:
            if (e := _essencia(texto)) and e not in vistos:
                vistos.add(e)
                self._por(texto, "metadado", local=local, motivos=_FORA)

        info = _dic(self.leitor.trailer.get("/Info"))
        for chave in info:
            if chave not in _SEM_INTERESSE:
                por(_texto(info.get(chave)), _PROPRIEDADES.get(chave, chave.removeprefix("/")))
        fluxo = _obj(self.doc.raiz.get("/Metadata"))
        if not isinstance(fluxo, StreamObject):
            return
        try:
            dados = fluxo.get_data()
            raiz = _xml(dados) if dados.strip(b"\x00 \r\n\t") and len(dados) <= MAX_XML else None
        except Exception:
            raiz = None
        if raiz is None:
            self._faltar("propriedades_ilegiveis")
            return
        for no in raiz.iter(etree.Element):
            nome = etree.QName(no).localname
            dono = no
            while nome in ("li", "Alt", "Bag", "Seq", "Description", "value") and dono.getparent() is not None:
                dono = dono.getparent()
                nome = etree.QName(dono).localname
            atributos = [(etree.QName(k).localname, v) for k, v in no.attrib.items()]
            valores = [(nome, no.text or ""), *((k, v) for k, v in atributos if k not in ("about", "lang"))]
            for local, texto in valores:
                if local.lower() not in _XMP_SEM_INTERESSE:
                    por(texto.strip(), _NOMES_XMP.get(local.lower(), local))

    def _numeros_das_paginas(self) -> dict[Any, int]:
        return {_chave(p.indirect_reference): i for i, p in enumerate(self.leitor.pages, 1) if p.indirect_reference is not None}

    def _marcadores(self) -> None:
        primeiro = _bruto(_dic(self.doc.raiz.get("/Outlines")), "/First")
        if primeiro is None:
            return
        numeros, pilha, vistos = self._numeros_das_paginas(), [primeiro], set()
        while pilha:
            bruto = pilha.pop()
            if _obj(bruto) is None or _chave(bruto) in vistos:
                continue
            vistos.add(_chave(bruto))
            self._conferir_nos(len(vistos))
            item = _dic(bruto)
            destino = _lista(item.get("/Dest")) or _lista(_dic(item.get("/A")).get("/D"))
            self._por(_texto(item.get("/Title")), "marcador", pagina=numeros.get(_chave(destino[0])) if destino else None, antes="\n")
            pilha += [x for x in (_bruto(item, "/Next"), _bruto(item, "/First")) if x is not None]

    def _estrutura(self) -> None:
        """Texto alternativo e texto substituto. O que a página já mostra não se repete; o que diverge do que ela mostra é o que importa."""
        raiz = _bruto(self.doc.raiz, "/StructTreeRoot")
        if _obj(raiz) is None:
            return
        numeros, vistos, nos = self._numeros_das_paginas(), set(), 0
        paginas: dict[int, list[str]] = {}
        for t in self.saida.trechos:
            if t.camada in ("corpo", "ocr") and t.pagina:
                paginas.setdefault(t.pagina, []).append(t.texto)
        juntas: dict[int, str] = {}
        lidos: dict[Any, tuple[str, str]] = {}   # milhares de nós podem apontar para o mesmo texto
        pilha: list[tuple[Any, int | None]] = [(raiz, None)]
        while pilha:
            bruto, pagina = pilha.pop()
            no = _obj(bruto)
            if isinstance(bruto, IndirectObject):
                if _chave(bruto) in vistos:
                    continue
                vistos.add(_chave(bruto))
            nos += 1
            self._conferir_nos(nos)
            if isinstance(no, ArrayObject):
                pilha += [(x, pagina) for x in reversed(no) if not isinstance(x, int)]
                continue
            if not isinstance(no, DictionaryObject):
                continue
            if "/Pg" in no:
                pagina = numeros.get(_chave(_bruto(no, "/Pg")), pagina)
            for chave in ("/Alt", "/ActualText", "/E"):
                if chave not in no:
                    continue
                valor = _bruto(no, chave)
                if (lido := lidos.get(_chave(valor))) is None:
                    self.doc.conferir_prazo()
                    texto = _texto(valor)
                    lido = texto, _essencia(texto)
                    if isinstance(valor, IndirectObject):
                        lidos[_chave(valor)] = lido
                texto, e = lido
                if len(e) < 2 or (pagina, e) in vistos:
                    continue
                vistos.add((pagina, e))
                if pagina and pagina not in juntas:
                    juntas[pagina] = _essencia("".join(paginas.get(pagina, ())))
                if chave != "/ActualText" or e not in juntas.get(pagina, ""):
                    self._por(texto, "descricao", pagina=pagina, motivos=_FORA)
            if "/K" in no:
                pilha.append((_bruto(no, "/K"), pagina))

    def _xfa(self) -> None:
        xfa = _obj(_dic(self.doc.raiz.get("/AcroForm")).get("/XFA"))
        partes = [x for x in map(_obj, xfa) if isinstance(x, StreamObject)] if isinstance(xfa, ArrayObject) else [xfa] if isinstance(xfa, StreamObject) else []
        if not partes:
            return
        pacotes, tamanho = [], 0
        for p in partes:
            pacotes.append(p.get_data())
            tamanho += len(pacotes[-1])
            _largar([p])
            if tamanho > MAX_XML:
                raise ValueError("XFA grande demais")
        # Os pacotes são pedaços de um documento só; um deles sozinho, ou faltando a abertura, também tem de ser lido.
        dados = re.sub(rb"<\?xml[^<>]*\?>|<!DOCTYPE[^<>\[]*>", b"", b"".join(pacotes))
        raiz = _xml(b"<tudo>" + dados + b"</tudo>")
        if raiz is None:
            raise ValueError("XFA ilegível")
        vistos: set[str] = set()
        for no in raiz.iter(etree.Element):
            self.doc.conferir_prazo()
            nome = etree.QName(no)
            if nome.localname in ("text", "exData", "speak", "toolTip") or "xfa-data" in (nome.namespace or "") or any(
                    "xfa-data" in (etree.QName(p).namespace or "") for p in no.iterancestors()):
                texto = " ".join("".join(no.itertext()).split() if nome.localname == "exData" else (no.text or "").split())
                if texto and texto not in vistos:
                    vistos.add(texto)
                    self._por(texto, "campo", local="Formulário XFA", motivos=_FORA)

    # -------- anexos
    def _guardar_anexo(self, bruto: Any) -> None:
        if isinstance(_obj(bruto), DictionaryObject):
            self._anexos.setdefault(_chave(bruto), bruto)

    def _arquivos_anexados(self) -> None:
        pilha, vistos = [_bruto(_dic(self.doc.raiz.get("/Names")), "/EmbeddedFiles")], set()
        while pilha:
            bruto = pilha.pop()
            if bruto is None or _chave(bruto) in vistos:
                continue
            vistos.add(_chave(bruto))
            self._conferir_nos(len(vistos))
            no = _dic(bruto)
            for arquivo in _lista(no.get("/Names"))[1::2]:
                self._guardar_anexo(arquivo)
            pilha += reversed(_lista(no.get("/Kids")))
        for arquivo in _lista(self.doc.raiz.get("/AF")):
            self._guardar_anexo(arquivo)
        lidos, somados = set(), 0
        for bruto in self._anexos.values():
            d = _dic(bruto)
            fluxos = _dic(d.get("/EF"))
            fluxo = next((x for x in (_bruto(fluxos, k) for k in ("/UF", "/F")) if isinstance(_obj(x), StreamObject)), None)
            if fluxo is not None and _chave(fluxo) in lidos:
                continue
            nome = _texto(d.get("/UF")) or _texto(d.get("/F"))
            self._por(nome, "anexo")
            self._por(_texto(d.get("/Desc")), "anexo", local=nome)
            if fluxo is None:
                continue
            lidos.add(_chave(fluxo))
            try:
                dados = _obj(fluxo).get_data() if self.nivel == 0 and len(_obj(fluxo)._data) <= MAX_ANEXOS else b""
            except Exception:
                dados = b""
            _largar([_obj(fluxo)])
            somados += len(dados)
            if not dados or somados > MAX_ANEXOS or not self._ler_anexo(nome, dados):
                self._faltar("anexo_nao_lido")

    def _ler_anexo(self, nome: str, dados: bytes) -> bool:
        try:
            if b"%PDF-" in dados[:1024]:
                dentro = _LeituraPdf(dados, self.doc.fim, self.doc.max_letras, self.doc.max_memoria, self.nivel + 1, lambda *_: None).ler(None)
            elif nome.rpartition(".")[2].lower() in FORMATOS_ANEXO:
                from . import leitor_arquivos

                dentro = leitor_arquivos.ler(nome, dados)
            else:
                return False
        except (ErroPdf, ErroVerificacao) as erro:
            self.doc.conferir_prazo()
            if erro.codigo != "pdf_protegido":
                return False
            self._faltar("anexo_protegido")
            return True
        except MemoryError:
            raise
        except Exception:   # um anexo quebrado não leva junto os outros
            return False
        for t in dentro.trechos:
            t.camada, t.local, t.pagina, t.retangulo = "anexo", nome, None, None
            self._contar(t.texto)
        self.saida.trechos += dentro.trechos
        for n in dentro.nao_lido:
            self._faltar(n.codigo, quantos=n.quantos, texto=_AVISOS[n.codigo] if n.codigo == "anexo_nao_lido" else f"em arquivo anexado: {n.texto}")
        return True


def ler(dados: Any, *, paginas: list[int] | None = None, prazo_s: float = 900, max_letras: int = MAX_LETRAS, max_memoria: int = MAX_MEMORIA,
        avancar: Callable[[int, int], None] = lambda feitas, total: None) -> Leitura:
    """Os trechos do PDF, na ordem do conteúdo. `dados`: os bytes ou um arquivo de acesso direto. `paginas` (a partir de 1) limita a leitura
    a elas e deixa de fora o que é do arquivo inteiro. Prazo ou tamanho do documento estourado é `ErroPdf`, nunca texto pela metade; a página que,
    sozinha, é grande demais ou pede memória demais sai como não lida."""
    try:
        leitura = _LeituraPdf(dados, time.monotonic() + prazo_s, max_letras, max_memoria, 0, avancar)
    except (ErroPdf, MemoryError):
        raise
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível ler a estrutura do PDF.") from None
    return leitura.ler(paginas)   # daqui em diante cada parte se protege, e o que `avancar` lança (trabalho cancelado) tem de passar
