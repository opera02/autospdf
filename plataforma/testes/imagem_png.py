"""Leitor mínimo de PNG (8 bits), só para os testes: diz onde a imagem tem tinta, sem depender de biblioteca de imagens."""

from __future__ import annotations

import itertools
import struct
import zlib


def caixa_escura(png: bytes, seguidos: int = 1) -> tuple[int, int, int, int] | None:
    """Caixa (x0, y0, x1, y1), em pixels, do que aparece escuro; None se a imagem estiver em branco. `seguidos`: só as faixas com ao menos
    tantos pontos escuros lado a lado, para achar uma tarja no meio do texto."""
    xs, ys = [], []
    for y, bpp, ln in _linhas(png):
        escuros = [x // bpp for x in range(0, len(ln), bpp) if ln[x] < 128]
        if seguidos > 1:
            faixas = [list(g) for _, g in itertools.groupby(enumerate(escuros), lambda par: par[1] - par[0])]
            escuros = [x for g in faixas if len(g) >= seguidos for _, x in g]
        if escuros:
            xs += [escuros[0], escuros[-1]]
            ys.append(y)
    if not xs:
        return None
    return min(xs), min(ys), max(xs) + 1, max(ys) + 1


def pontos_escuros(png: bytes, area: tuple[float, float, float, float]) -> int:
    """Quantos pontos escuros há na área (x0, y0, x1, y1), em frações da imagem a partir do alto à esquerda."""
    larg, alt = struct.unpack(">II", png[16:24])
    x0, y0, x1, y1 = (round(v * m) for v, m in zip(area, (larg, alt, larg, alt)))
    return sum(1 for y, bpp, ln in _linhas(png) if y0 <= y < y1 for x in range(max(0, x0) * bpp, min(x1, larg) * bpp, bpp) if ln[x] < 128)


def _linhas(png: bytes):
    """(número, bytes por ponto, linha) de cada linha da imagem."""
    larg, alt, prof, cor = struct.unpack(">IIBB", png[16:26])
    assert prof == 8 and cor in (0, 2, 6)
    bpp, i, comp = {0: 1, 2: 3, 6: 4}[cor], 8, b""
    while i < len(png):
        n, tipo = struct.unpack(">I4s", png[i:i + 8])
        if tipo == b"IDAT":
            comp += png[i + 8:i + 8 + n]
        i += 12 + n
    bruto, passo, anterior = zlib.decompress(comp), larg * bpp, bytearray(larg * bpp)
    for y in range(alt):
        filtro, ln = bruto[y * (passo + 1)], bytearray(bruto[y * (passo + 1) + 1:(y + 1) * (passo + 1)])
        for x in range(passo if filtro else 0):
            a, b, c = (ln[x - bpp] if x >= bpp else 0), anterior[x], (anterior[x - bpp] if x >= bpp else 0)
            if filtro == 4:
                pr = a + b - c
                da, db, dc = abs(pr - a), abs(pr - b), abs(pr - c)
                soma = a if da <= db and da <= dc else b if db <= dc else c
            else:
                soma = (0, a, b, (a + b) // 2)[filtro]
            ln[x] = (ln[x] + soma) & 255
        yield y, bpp, ln
        anterior = ln


def png(larg: int, alt: int, rgb: tuple[int, int, int] = (0, 0, 0)) -> bytes:
    """PNG liso, de uma cor só."""
    def bloco(tipo: bytes, dados: bytes) -> bytes:
        return struct.pack(">I", len(dados)) + tipo + dados + struct.pack(">I", zlib.crc32(tipo + dados))

    return (b"\x89PNG\r\n\x1a\n" + bloco(b"IHDR", struct.pack(">IIBBBBB", larg, alt, 8, 2, 0, 0, 0))
            + bloco(b"IDAT", zlib.compress((b"\0" + bytes(rgb) * larg) * alt)) + bloco(b"IEND", b""))


def png_solido(larg: int, alt: int, cor: tuple[int, int, int]) -> bytes:
    """PNG de uma cor só, para servir de imagem de teste."""
    def bloco(tipo: bytes, dados: bytes) -> bytes:
        return struct.pack(">I", len(dados)) + tipo + dados + struct.pack(">I", zlib.crc32(tipo + dados))

    linhas = (b"\0" + bytes(cor) * larg) * alt
    return (b"\x89PNG\r\n\x1a\n" + bloco(b"IHDR", struct.pack(">IIBBBBB", larg, alt, 8, 2, 0, 0, 0)) + bloco(b"IDAT", zlib.compress(linhas))
            + bloco(b"IEND", b""))
