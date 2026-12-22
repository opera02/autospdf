"""Leitura defensiva de imagens pequenas enviadas pelo usuário (rubrica da assinatura visual).

Só o cabeçalho é lido, sem decodificar pixels: o tipo vem dos bytes mágicos, e as dimensões vêm do IHDR (PNG) ou do
marcador SOF (JPEG). O núcleo decodifica a imagem inteira em memória (ImageIO), então dimensões e tamanho são
limitados aqui, antes de qualquer envio.
"""
from __future__ import annotations

import base64
import binascii
import re
import struct
from dataclasses import dataclass

MAX_BYTES = 512 * 1024
MAX_LADO_PX = 2000
_DATA_URL = re.compile(r"^data:image/(png|jpeg);base64,", re.IGNORECASE)
# Marcadores SOF que trazem altura e largura (exclui DHT=C4, JPG=C8 e DAC=CC, que dividem a faixa).
_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


class ImagemInvalida(ValueError):
    pass


@dataclass(frozen=True)
class Imagem:
    tipo: str  # image/png | image/jpeg
    largura: int
    altura: int
    dados: bytes

    @property
    def extensao(self) -> str:
        return "png" if self.tipo == "image/png" else "jpg"


def de_texto(valor: str) -> Imagem:
    """Aceita data URL (data:image/png;base64,...) ou base64 puro."""
    if not isinstance(valor, str) or len(valor) > MAX_BYTES * 4 // 3 + 64:
        raise ImagemInvalida("A imagem excede 512 KB.")
    texto = _DATA_URL.sub("", valor.strip(), count=1)
    try:
        dados = base64.b64decode(texto, validate=True)
    except (binascii.Error, ValueError):
        raise ImagemInvalida("A imagem não está em base64 válido.") from None
    return ler(dados)


def ler(dados: bytes, *, max_bytes: int = MAX_BYTES, max_lado: int = MAX_LADO_PX, max_pixels: int | None = None) -> Imagem:
    if not dados or len(dados) > max_bytes:
        raise ImagemInvalida(f"A imagem precisa ter entre 1 byte e {max_bytes // 1024} KB.")
    if dados.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(dados) < 33 or dados[12:16] != b"IHDR":
            raise ImagemInvalida("PNG sem cabeçalho IHDR.")
        largura, altura = struct.unpack(">II", dados[16:24])
        tipo = "image/png"
    elif dados.startswith(b"\xff\xd8\xff"):
        largura, altura = _dimensoes_jpeg(dados)
        tipo = "image/jpeg"
    else:
        raise ImagemInvalida("Use uma imagem PNG ou JPEG.")
    if not (1 <= largura <= max_lado and 1 <= altura <= max_lado):
        raise ImagemInvalida(f"A imagem precisa ter no máximo {max_lado} × {max_lado} pixels.")
    if max_pixels is not None and largura * altura > max_pixels:
        raise ImagemInvalida(f"A imagem tem pixels demais ({largura} × {altura}).")
    return Imagem(tipo, largura, altura, dados)


def _dimensoes_jpeg(dados: bytes) -> tuple[int, int]:
    i = 2
    while i + 4 <= len(dados):
        if dados[i] != 0xFF:
            raise ImagemInvalida("JPEG malformado.")
        marcador = dados[i + 1]
        if marcador == 0xFF:  # preenchimento
            i += 1
            continue
        if marcador in (0xD8, 0x01) or 0xD0 <= marcador <= 0xD7:  # sem segmento de tamanho
            i += 2
            continue
        if marcador == 0xDA or marcador == 0xD9:  # início dos dados comprimidos / fim sem SOF
            break
        tamanho = struct.unpack(">H", dados[i + 2:i + 4])[0]
        if tamanho < 2:
            raise ImagemInvalida("JPEG malformado.")
        if marcador in _SOF:
            if i + 9 > len(dados):
                break
            altura, largura = struct.unpack(">HH", dados[i + 5:i + 9])
            return largura, altura
        i += 2 + tamanho
    raise ImagemInvalida("JPEG sem dimensões legíveis.")
