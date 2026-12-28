"""O tom médio de cada quadrado de 8 por 8 pontos de um JPEG em cinza (VER-01, ADR 92).

A rubrica de fundo transparente que passou por um compressor de PDF costuma ter a transparência gravada em JPEG. Para saber se ela tapa o texto
basta a média de cada quadrado, que é o primeiro número dele no arquivo: os outros são lidos só para ser pulados. JPEG colorido, de outro tipo
ou estragado lança uma exceção qualquer.
"""
from __future__ import annotations

import re
import struct
from collections.abc import Callable

MAX_QUADRADOS = 1_000_000
_FIM_DOS_DADOS = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")
_REINICIO = re.compile(rb"\xff[\xd0-\xd7]")
Codigos = list[tuple[int, int] | None]   # pelos próximos 16 bits: o símbolo e quantos bits ele ocupa


def _codigos(quantos: bytes, simbolos: bytes) -> Codigos:
    saida: Codigos = []
    simbolo = iter(simbolos)
    for bits, n in enumerate(quantos, 1):
        for _ in range(n):
            saida += [(next(simbolo), bits)] * (1 << 16 - bits)
            if len(saida) > 65_536:
                raise ValueError("tabela de códigos impossível")
    return saida + [None] * (65_536 - len(saida))


def tons(dados: bytes, conferir_prazo: Callable[[], None]) -> tuple[bytes, int, int]:
    """(um byte por quadrado, de 0 a 255; quantos quadrados na largura; quantos na altura)."""
    if dados[:2] != b"\xff\xd8":
        raise ValueError("não é um JPEG")
    passos: dict[int, int] = {}
    tabelas: dict[int, Codigos] = {}
    largura = altura = passo = reinicio = 0
    progressivo, i = False, 2
    while True:
        conferir_prazo()
        while dados[i] == 0xFF:
            i += 1
        marca, (tamanho,) = dados[i], struct.unpack_from(">H", dados, i + 1)
        corpo, i = dados[i + 3:i + 1 + tamanho], i + 1 + tamanho
        if marca == 0xDB:
            while corpo:
                dois = corpo[0] >> 4
                passos[corpo[0] & 15] = int.from_bytes(corpo[1:2 + dois], "big")
                corpo = corpo[1 + 64 * (1 + dois):]
        elif marca == 0xC4:
            while corpo:
                conferir_prazo()
                if corpo[0] & ~0x13:
                    raise ValueError("tabela de códigos que não existe")
                n = sum(corpo[1:17])
                tabelas[corpo[0]] = _codigos(corpo[1:17], corpo[17:17 + n])
                corpo = corpo[17 + n:]
        elif marca == 0xDD:
            reinicio = int.from_bytes(corpo, "big")
        elif marca in (0xC0, 0xC1, 0xC2):
            bits, pontos_v, pontos_h, cores, _, _, tabela = struct.unpack(">BHHBBBB", corpo)
            largura, altura, passo, progressivo = -(-pontos_h // 8), -(-pontos_v // 8), passos[tabela], marca == 0xC2
            if bits != 8 or cores != 1 or not 0 < largura * altura <= MAX_QUADRADOS:
                raise ValueError("não é um JPEG em cinza de tamanho comum")
        elif marca == 0xDA:
            break
        elif 0xC3 <= marca <= 0xCF or marca == 0xD9:
            raise ValueError("tipo de JPEG que não se lê aqui")
    _, _, quais, primeiro, ultimo, precisao = corpo
    if primeiro or (progressivo and ultimo):
        raise ValueError("a primeira leitura não traz a média")
    das_medias, dos_outros, desloca = tabelas[quais >> 4], None if progressivo else tabelas[16 + (quais & 15)], precisao & 15
    fim = _FIM_DOS_DADOS.search(dados, i)
    saida, total = bytearray(), largura * altura
    for parte in _REINICIO.split(dados[i:fim.start() if fim else len(dados)]):
        _medias(parte.replace(b"\xff\x00", b"\xff"), das_medias, dos_outros, passo << desloca, saida, min(total, len(saida) + (reinicio or total)), conferir_prazo)
    if len(saida) != total:
        raise ValueError("faltam pontos")
    return bytes(saida), largura, altura


def _medias(dados: bytes, das_medias: Codigos, dos_outros: Codigos | None, passo: int, saida: bytearray, ate: int, conferir_prazo: Callable[[], None]) -> None:
    """Acrescenta à `saida` os quadrados até `ate`. A média de cada um vem como a diferença para a do anterior."""
    limite, dados = 8 * len(dados), dados + bytes(8)
    p = media = 0

    def bits(n: int) -> int:
        return int.from_bytes(dados[p >> 3:(p >> 3) + 4], "big") >> 32 - (p & 7) - n & (1 << n) - 1

    while len(saida) < ate:
        if not len(saida) & 1023:
            conferir_prazo()
        n, ocupa = das_medias[bits(16)]
        p += ocupa
        if n:
            valor = bits(n)
            media += valor if valor >> n - 1 else valor - (1 << n) + 1
            p += n
        k = 1
        while dos_outros and k < 64:
            simbolo, ocupa = dos_outros[bits(16)]
            p += ocupa + (simbolo & 15)
            if not simbolo & 15 and simbolo != 0xF0:
                break
            k += (simbolo >> 4) + 1
        if p > limite:
            raise ValueError("faltam pontos")
        saida.append(max(0, min(255, media * passo // 8 + 128)))
