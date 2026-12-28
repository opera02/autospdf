"""Quanto ocupa um texto na fonte do carimbo do núcleo (NotoSans Regular) e nas da numeração, para ele não sair da página.

As larguras vêm da própria fonte (tabela hmtx) e, na numeração, das medidas padrão da Adobe, em milésimos do tamanho da letra; o núcleo não
aplica ajuste entre pares."""

from __future__ import annotations

import math
import re
import unicodedata

SOBE, DESCE = 1.069, 0.293  # acima e abaixo da linha de base, em vezes o tamanho da letra (tabela hhea da fonte)
ALTURA_DA_LINHA = SOBE + DESCE
_FORA_DA_TABELA = 1000  # o que não está aqui é contado largo, para sobrar folga
_ASCII = (  # U+0020 a U+007E
    260, 269, 408, 646, 572, 831, 732, 225, 300, 300, 551, 572, 268, 322, 268, 372, 572, 572, 572, 572, 572, 572, 572, 572,
    572, 572, 268, 268, 572, 572, 572, 434, 899, 639, 650, 632, 730, 556, 519, 728, 741, 339, 273, 619, 524, 907, 760, 781,
    605, 781, 622, 549, 556, 731, 600, 930, 586, 566, 572, 329, 372, 329, 572, 444, 281, 561, 615, 480, 615, 564, 344, 615,
    618, 258, 258, 534, 258, 935, 618, 605, 615, 615, 413, 479, 361, 618, 508, 786, 529, 510, 470, 380, 551, 380, 572)
_LATIN1 = (  # U+00A0 a U+00FF
    260, 269, 572, 572, 572, 572, 551, 513, 580, 832, 357, 509, 572, 322, 832, 500, 428, 572, 350, 350, 281, 623, 655, 268,
    225, 350, 376, 509, 745, 771, 781, 434, 639, 639, 639, 639, 639, 639, 881, 632, 556, 556, 556, 556, 339, 339, 339, 339,
    730, 760, 781, 781, 781, 781, 781, 572, 781, 731, 731, 731, 731, 566, 605, 631, 561, 561, 561, 561, 561, 561, 864, 480,
    564, 564, 564, 564, 258, 258, 258, 258, 605, 618, 605, 605, 605, 605, 605, 572, 605, 618, 618, 618, 618, 510, 615, 510)
_OUTRAS = dict(zip('ŒœŠšŸŽžƒˆ˜–—‘’‚“”„†‡•…‰‹›€™',  # o resto do cp1252
    (928, 946, 549, 479, 566, 572, 470, 414, 418, 447, 500, 1000, 175, 175, 250, 359, 359, 416, 512, 512, 376, 791, 1177, 310,
    310, 572, 773)))
# A numeração do núcleo usa a Liberation, e a Bates, as fontes padrão do PDF: as medidas são as mesmas. U+0020 a U+007E.
_NUMERACAO = {
    "helvetica": (
        278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556,
        556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
        667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556,
        556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584),
    "times": (
        250, 333, 408, 500, 500, 833, 778, 180, 333, 333, 500, 564, 250, 333, 250, 278, 500, 500, 500, 500, 500, 500, 500, 500,
        500, 500, 278, 278, 564, 564, 564, 444, 921, 722, 667, 667, 722, 611, 556, 722, 722, 333, 389, 722, 611, 889, 722, 722,
        556, 722, 667, 556, 611, 722, 722, 944, 722, 722, 611, 333, 278, 333, 469, 500, 333, 444, 500, 444, 500, 444, 333, 500,
        500, 278, 278, 500, 278, 778, 500, 500, 500, 500, 333, 389, 278, 500, 500, 722, 500, 500, 444, 480, 200, 480, 541)}
_SINAIS = dict(zip("ªº°§–—…•‘’“”ìíîï", zip(
    (370, 365, 400, 556, 556, 1000, 1000, 350, 222, 222, 333, 333, 278, 278, 278, 278),
    (276, 310, 400, 500, 500, 1000, 1000, 350, 333, 333, 444, 444, 278, 278, 278, 278))))

_QUEBRA = re.compile(r"\\n|\r?\n")  # o núcleo também quebra no “\n” digitado


def linhas(texto: str) -> list[str]:
    """As linhas como o núcleo as separa: as vazias do fim não contam."""
    partes = _QUEBRA.split(texto)
    while partes and not partes[-1]:
        partes.pop()
    return partes


def _letra(c: str) -> int:
    n = ord(c)
    if 0x20 <= n < 0x7F:
        return _ASCII[n - 0x20]
    if 0xA0 <= n <= 0xFF:
        return _LATIN1[n - 0xA0]
    return _OUTRAS.get(c, _FORA_DA_TABELA)


def _letra_da_numeracao(fonte: str, c: str) -> int:
    if fonte == "courier":
        return 600
    if c in _SINAIS:
        return _SINAIS[c][fonte == "times"]
    base = ord(unicodedata.normalize("NFD", c)[0])   # com acento, a letra ocupa o mesmo que sem
    return _NUMERACAO[fonte][base - 0x20] if 0x20 <= base < 0x7F else _FORA_DA_TABELA


def largura(linha: str, tamanho: float, fonte: str = "") -> float:
    """`fonte`: "helvetica", "times" ou "courier", as da numeração; sem ela, a do carimbo."""
    return sum(_letra_da_numeracao(fonte, c) if fonte else _letra(c) for c in linha) * tamanho / 1000


def caixa(texto: list[str], tamanho: float, angulo: float, sobe: float = SOBE, desce: float = DESCE) -> tuple[float, float, float, float]:
    """Retângulo que o texto ocupa (x0, y0, x1, y1), contado do começo da linha de base da primeira linha. Como o núcleo faz,
    cada linha começa uma altura de linha abaixo da anterior e é girada em torno do próprio começo."""
    c, s = math.cos(math.radians(angulo)), math.sin(math.radians(angulo))
    pontos = [(u * c - v * s, u * s + v * c - i * ALTURA_DA_LINHA * tamanho)
              for i, linha in enumerate(texto) if linha for u in (0.0, largura(linha, tamanho)) for v in (-desce * tamanho, sobe * tamanho)]
    if not pontos:
        return 0.0, 0.0, 0.0, 0.0
    xs, ys = zip(*pontos)
    return min(xs), min(ys), max(xs), max(ys)


def para_a_pagina(u: float, v: float, recorte: tuple[float, float, float, float], rotacao: int) -> tuple[float, float]:
    """Ponto da página como ela aparece (u para a direita, v para cima, do canto inferior esquerdo) nas coordenadas da própria
    página. `recorte`: x0, y0, largura e altura da parte visível, sem a rotação."""
    x0, y0, w, h = recorte
    if rotacao == 90:
        return x0 + w - v, y0 + u
    if rotacao == 180:
        return x0 + w - u, y0 + h - v
    if rotacao == 270:
        return x0 + v, y0 + h - u
    return x0 + u, y0 + v
