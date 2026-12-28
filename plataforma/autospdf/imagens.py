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


TIFF = (b"II*\x00", b"MM\x00*")   # o BigTIFF tem outro número e não é aceito
MAX_QUADROS_TIFF, MAX_TRECHOS_TIFF = 200, 4096


@dataclass(frozen=True)
class Imagem:
    tipo: str  # image/png | image/jpeg | image/tiff
    largura: int
    altura: int
    dados: bytes
    quadros: int = 1   # o TIFF tem um por página

    @property
    def extensao(self) -> str:
        return {"image/png": "png", "image/tiff": "tif"}.get(self.tipo, "jpg")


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


@dataclass(frozen=True)
class Quadro:
    """Uma página do TIFF como deve ser vista. O núcleo desenha os pontos na ordem em que estão gravados, sem olhar estes campos."""
    largura: int
    altura: int
    orientacao: int = 1   # do campo Orientation: 1, como está; 3, de cabeça para baixo; 6 e 8, de lado; as outras, espelhadas
    esticar: float = 1.0   # quanto a altura cresce para o ponto ficar quadrado: o fax comum tem 204 por 98 pontos por polegada

    @property
    def como_esta(self) -> bool:
        return self.orientacao == 1 and self.esticar == 1.0

    @property
    def vista(self) -> tuple[float, float]:
        w, h = self.largura, self.altura * self.esticar
        return (h, w) if self.orientacao >= 5 else (w, h)


# Sem compressão, as três de fax, LZW, JPEG, Deflate (dois números) e PackBits: as que o leitor do núcleo abre
_COMPRESSOES_TIFF = {1, 2, 3, 4, 5, 7, 8, 32946, 32773}


def ler_tiff(dados: bytes, *, max_lado: int, max_pixels: int, max_total: int) -> tuple[Imagem, int, list[Quadro]]:
    """TIFF de uma ou várias páginas: (imagem, soma dos pixels, as páginas). Só os diretórios e o começo de cada trecho JPEG são lidos."""
    if not dados.startswith(TIFF):
        raise ImagemInvalida("Não é um TIFF comum.")
    ordem = "<" if dados[:2] == b"II" else ">"
    vista, vistos, total, trechos, maior, quadros = memoryview(dados), set(), 0, 0, (0, 0), []

    def numero(formato: str, onde: int) -> int:
        try:
            return struct.unpack_from(ordem + formato, dados, onde)[0]
        except struct.error:
            raise ImagemInvalida("TIFF incompleto ou malformado.") from None

    def valores(tipo: int, quantos: int, onde: int) -> list[int]:
        letra = {3: "H", 4: "I"}.get(tipo)
        if letra is None or not 1 <= quantos <= MAX_TRECHOS_TIFF:
            raise ImagemInvalida("TIFF malformado, ou dividido em trechos demais.")
        passo = struct.calcsize(letra)
        inicio = onde if passo * quantos <= 4 else numero("I", onde)
        return [numero(letra, inicio + i * passo) for i in range(quantos)]

    onde = numero("I", 4)
    while onde:
        if onde in vistos:
            raise ImagemInvalida("TIFF com as páginas em círculo.")
        vistos.add(onde)
        if len(vistos) > MAX_QUADROS_TIFF:
            raise ImagemInvalida(f"O TIFF tem páginas demais (o máximo é {MAX_QUADROS_TIFF}).")
        n = numero("H", onde)
        campos = {}
        for i in range(n):
            a = onde + 2 + 12 * i
            campos[numero("H", a)] = (numero("H", a + 2), numero("I", a + 4), a + 8)

        def um(marca: int, padrao: int | None = None) -> int:
            if marca not in campos:
                if padrao is None:
                    raise ImagemInvalida("TIFF sem as medidas de uma página.")
                return padrao
            return valores(*campos[marca])[0]

        def razao(marca: int) -> float:
            tipo, quantos, a = campos.get(marca, (0, 0, 0))
            if tipo != 5 or quantos < 1:
                return 0.0
            inicio = numero("I", a)
            return numero("I", inicio) / (numero("I", inicio + 4) or 1)

        largura, altura = um(256), um(257)
        ladrilho = um(322, 0) * um(323, 0)
        if not (1 <= largura <= max_lado and 1 <= altura <= max_lado) or largura * altura > max_pixels or ladrilho > max_pixels:
            raise ImagemInvalida(f"Uma página do TIFF tem pixels demais ({largura} × {altura}).")
        bits = valores(*campos[258]) if 258 in campos else [1]
        if um(277, 1) > 5 or len(bits) > 5 or max(bits) > 16:
            raise ImagemInvalida("TIFF com um tipo de cor que não é aceito.")
        compressao = um(259, 1)
        if compressao not in _COMPRESSOES_TIFF:
            raise ImagemInvalida(f"TIFF com {'o JPEG antigo, que não é aceito' if compressao == 6 else 'uma compressão que não é aceita'}. Salve de novo com outra compressão.")
        if compressao == 7:   # as medidas que valem para a memória são as de dentro do JPEG
            posicoes, tamanhos = (324, 325) if 324 in campos else (273, 279)
            if posicoes not in campos or tamanhos not in campos:
                raise ImagemInvalida("TIFF malformado.")
            inicios = valores(*campos[posicoes])
            trechos += len(inicios)
            if trechos > MAX_TRECHOS_TIFF:
                raise ImagemInvalida("TIFF dividido em trechos demais.")
            for inicio, tamanho in zip(inicios, valores(*campos[tamanhos])):
                w, h = _dimensoes_jpeg(vista[inicio:inicio + min(tamanho, 65_536)])
                if w > max_lado or h > max_lado or w * h > max_pixels:
                    raise ImagemInvalida(f"Uma página do TIFF tem pixels demais ({w} × {h}).")
        total += largura * altura
        if total > max_total:
            raise ImagemInvalida("Somadas, as páginas do TIFF têm pixels demais. Divida o arquivo.")
        maior = max(maior, (largura, altura), key=lambda m: m[0] * m[1])
        horizontal, vertical, orientacao = razao(282), razao(283), um(274, 1)
        esticar = horizontal / vertical if horizontal and vertical else 1.0
        if not 0.2 <= esticar <= 5 or abs(esticar - 1) < 0.02:   # além disso é erro de quem gravou; aquém, arredondamento
            esticar = 1.0
        quadros.append(Quadro(largura, altura, orientacao if 1 <= orientacao <= 8 else 1, esticar))
        onde = numero("I", onde + 2 + 12 * n)
    if not vistos:
        raise ImagemInvalida("TIFF sem páginas.")
    return Imagem("image/tiff", maior[0], maior[1], dados, len(vistos)), total, quadros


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
