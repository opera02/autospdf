"""O desenho das letras de uma fonte que vem no PDF (TrueType e CFF), medido como o FreeType o traça: é ele que desenha no Chrome e em quase todo leitor livre.

A fonte pode dizer que um código é a letra A, com a largura do A, e ter ali um desenho vazio, minúsculo ou fora do lugar: a página não mostra nada, e o
programa lê o texto. Aqui só se mede. O que não dá para medir lança, e quem chama fica em dúvida, porque é fácil estragar uma fonte de propósito."""
from __future__ import annotations

import math
import struct
from abc import ABC, abstractmethod
from array import array
from collections.abc import Iterable, Sequence
from functools import cached_property
from itertools import cycle, pairwise
from typing import NamedTuple

PASSOS = 20_000          # do desenho de uma letra; uma comum não chega a mil
NIVEIS = 8               # desenho dentro de desenho
LINHAS = 12              # deitadas, e outras tantas em pé, para ver o que o desenho pinta
# Em relação ao corpo:
FOLGA = 0.0015           # quanto a reta que faz as vezes de um pedaço de curva pode se afastar dela
FIO = 0.003              # um traço mais fino não se vê: a letra mais fina de 324 fontes comuns tem o dobro
TINTA = 0.001            # do quadrado do corpo: a letra mais fina pinta cinco vezes isso
RALA = 0.012             # parte da própria caixa que a letra pinta: menos que isso são pontinhos afastados
RASTEIRA = 0.1           # nenhuma letra é mais baixa: é um risco no lugar dela
PEQUENA = 0.2            # menos que isso, o que se achou pode não ser a letra
LONGE = 2.0              # até onde se procura a tinta, a partir do ponto em que se escreve
PESO = 150               # bytes por letra de uma fonte CFF, depois que se faz a lista delas

Contornos = list[list[tuple[float, float]]]
Caixa = tuple[float, float, float, float]
Matriz = tuple[float, float, float, float, float, float]

# Os nomes que uma fonte CFF usa sem escrever, na ordem da especificação da Adobe (Technical Note 5176, apêndice A).
_NOMES = (
    ".notdef space exclam quotedbl numbersign dollar percent ampersand quoteright parenleft parenright asterisk plus comma hyphen period slash zero one two "
    "three four five six seven eight nine colon semicolon less equal greater question at A B C D E F G H I J K L M N O P Q R S T U V W X Y Z bracketleft "
    "backslash bracketright asciicircum underscore quoteleft a b c d e f g h i j k l m n o p q r s t u v w x y z braceleft bar braceright asciitilde "
    "exclamdown cent sterling fraction yen florin section currency quotesingle quotedblleft guillemotleft guilsinglleft guilsinglright fi fl endash dagger "
    "daggerdbl periodcentered paragraph bullet quotesinglbase quotedblbase quotedblright guillemotright ellipsis perthousand questiondown grave acute "
    "circumflex tilde macron breve dotaccent dieresis ring cedilla hungarumlaut ogonek caron emdash AE ordfeminine Lslash Oslash OE ordmasculine ae "
    "dotlessi lslash oslash oe germandbls onesuperior logicalnot mu trademark Eth onehalf plusminus Thorn onequarter divide brokenbar degree thorn "
    "threequarters twosuperior registered minus eth multiply threesuperior copyright Aacute Acircumflex Adieresis Agrave Aring Atilde Ccedilla Eacute "
    "Ecircumflex Edieresis Egrave Iacute Icircumflex Idieresis Igrave Ntilde Oacute Ocircumflex Odieresis Ograve Otilde Scaron Uacute Ucircumflex "
    "Udieresis Ugrave Yacute Ydieresis Zcaron aacute acircumflex adieresis agrave aring atilde ccedilla eacute ecircumflex edieresis egrave iacute "
    "icircumflex idieresis igrave ntilde oacute ocircumflex odieresis ograve otilde scaron uacute ucircumflex udieresis ugrave yacute ydieresis zcaron "
    "exclamsmall Hungarumlautsmall dollaroldstyle dollarsuperior ampersandsmall Acutesmall parenleftsuperior parenrightsuperior twodotenleader "
    "onedotenleader zerooldstyle oneoldstyle twooldstyle threeoldstyle fouroldstyle fiveoldstyle sixoldstyle sevenoldstyle eightoldstyle nineoldstyle "
    "commasuperior threequartersemdash periodsuperior questionsmall asuperior bsuperior centsuperior dsuperior esuperior isuperior lsuperior msuperior "
    "nsuperior osuperior rsuperior ssuperior tsuperior ff ffi ffl parenleftinferior parenrightinferior Circumflexsmall hyphensuperior Gravesmall Asmall "
    "Bsmall Csmall Dsmall Esmall Fsmall Gsmall Hsmall Ismall Jsmall Ksmall Lsmall Msmall Nsmall Osmall Psmall Qsmall Rsmall Ssmall Tsmall Usmall Vsmall "
    "Wsmall Xsmall Ysmall Zsmall colonmonetary onefitted rupiah Tildesmall exclamdownsmall centoldstyle Lslashsmall Scaronsmall Zcaronsmall "
    "Dieresissmall Brevesmall Caronsmall Dotaccentsmall Macronsmall figuredash hypheninferior Ogoneksmall Ringsmall Cedillasmall questiondownsmall "
    "oneeighth threeeighths fiveeighths seveneighths onethird twothirds zerosuperior foursuperior fivesuperior sixsuperior sevensuperior eightsuperior "
    "ninesuperior zeroinferior oneinferior twoinferior threeinferior fourinferior fiveinferior sixinferior seveninferior eightinferior nineinferior "
    "centinferior dollarinferior periodinferior commainferior Agravesmall Aacutesmall Acircumflexsmall Atildesmall Adieresissmall Aringsmall AEsmall "
    "Ccedillasmall Egravesmall Eacutesmall Ecircumflexsmall Edieresissmall Igravesmall Iacutesmall Icircumflexsmall Idieresissmall Ethsmall Ntildesmall "
    "Ogravesmall Oacutesmall Ocircumflexsmall Otildesmall Odieresissmall OEsmall Oslashsmall Ugravesmall Uacutesmall Ucircumflexsmall Udieresissmall "
    "Yacutesmall Thornsmall Ydieresissmall 001.000 001.001 001.002 001.003 Black Bold Book Light Medium Regular Roman Semibold"
).split()


class NaoSeLe(Exception):
    """Fonte de um tipo que não se lê aqui, e que muito documento honesto usa: a Type 1 antiga."""


class _SemLetra(Exception):
    """Quem desenha recusa a letra, e a página fica sem ela."""


class Medida(NamedTuple):
    """O que uma letra pinta, em relação ao corpo: o maior lado (0 se é quase nada) e onde fica, a partir do ponto em que se escreve."""
    tamanho: float
    caixa: Caixa = (0.0, 0.0, 0.0, 0.0)


# ------------------------------------------------------------------ medir
def medir(contornos: Contornos, matriz: Matriz) -> Medida:
    a, b, c, d, e, f = matriz
    contornos = [[(a * x + c * y + e, b * x + d * y + f) for x, y in contorno] for contorno in contornos]
    deitadas, em_pe = _varrer(contornos), _varrer([[(y, x) for x, y in contorno] for contorno in contornos])
    vistas = [v for v in (deitadas, em_pe and (em_pe[1], em_pe[0], em_pe[3], em_pe[2], em_pe[4])) if v]
    medida = Medida(0.0)
    if vistas:
        *caixa, tinta = (g(v[i] for v in vistas) for g, i in ((min, 0), (min, 1), (max, 2), (max, 3), (max, 4)))
        medida = Medida(tamanho(caixa, tinta), tuple(caixa))
    if medida.tamanho < PEQUENA and any(not -LONGE <= v <= 1 + LONGE for contorno in contornos for ponto in contorno for v in ponto):
        raise ValueError("há tinta longe do lugar da letra, que pode aparecer lá, ou sair da página")
    return medida


def tamanho(caixa: Sequence[float], tinta: float) -> float:
    x0, y0, x1, y1 = caixa
    largura, altura = x1 - x0, y1 - y0
    if not math.isfinite(largura + altura + tinta):
        raise ValueError("medida sem fim")
    if tinta < max(TINTA, RALA * largura * altura):
        return 0.0
    return max(largura, altura) if altura > RASTEIRA else altura


def _varrer(contornos: Contornos) -> tuple[float, float, float, float, float] | None:
    """A caixa e a área do que se pinta, vistas por linhas deitadas. Só se pinta o ponto em torno do qual o contorno dá alguma volta: um risco sem largura,
    ou um contorno por cima de outro igual e no sentido contrário, não pinta nada."""
    lados = [(x0, y0, x1, y1) for k in contornos for (x0, y0), (x1, y1) in zip(k, k[1:] + k[:1]) if y0 != y1]
    alturas = sorted({min(max(y, -LONGE), 1 + LONGE) for x0, y0, x1, y1 in lados for y in (y0, y1)})
    faixas = list(pairwise(alturas))
    passo = math.ceil(len(faixas) / LINHAS) or 1
    caixas, tinta = [], 0.0
    for i in range(0, len(faixas), passo):
        juntas = faixas[i:i + passo]
        de, ate = max(juntas, key=lambda f: f[1] - f[0])
        y, voltas = (de + ate) / 2, 0
        cruzam = sorted((x0 + (y - y0) * (x1 - x0) / (y1 - y0), 1 if y1 > y0 else -1) for x0, y0, x1, y1 in lados if (y0 <= y) != (y1 <= y))
        for (x, sentido), (seguinte, _) in pairwise(cruzam):
            voltas += sentido
            x, seguinte = max(x, -LONGE), min(seguinte, 1 + LONGE)
            if voltas and seguinte - x > FIO:
                caixas.append((x, de, seguinte, ate))
                tinta += (seguinte - x) * (juntas[-1][1] - juntas[0][0])
    if not caixas:
        return None
    return *(g(v[i] for v in caixas) for g, i in ((min, 0), (min, 1), (max, 2), (max, 3))), tinta


def _gastar(passos: list[int], quantos: int) -> None:
    passos[0] -= quantos
    if passos[0] < 0:
        raise ValueError("desenho comprido demais")


def _pedacos(passos: list[int], curva: float, folga: float) -> int:
    """Em quantas retas se parte uma curva. `curva`: quanto ela se afasta da reta entre as pontas, vezes quatro."""
    n = min(16, 1 + int(math.sqrt(curva / (4 * folga))))
    _gastar(passos, n)
    return n


# ------------------------------------------------------------------ abrir
class Fonte(ABC):
    """O desenho das letras de uma fonte. Das letras que um código pode mostrar, a primeira é a que o Chrome escolhe; as outras, as de outros programas."""
    peso = 0          # em bytes, o que se guarda dela além do arquivo

    def __init__(self) -> None:
        self._medidas: dict[int, Medida | None] = {}

    def medir(self, glifo: int) -> Medida:
        """Um milhão de códigos podem dar na mesma letra, que é medida uma vez só."""
        if glifo not in self._medidas:
            self._medidas[glifo] = None
            self._medidas[glifo] = self._medir(glifo)
        medida = self._medidas[glifo]
        if medida is None:
            raise ValueError("letra que não se mediu")
        return medida

    @abstractmethod
    def _medir(self, glifo: int) -> Medida: ...

    @abstractmethod
    def do_numero(self, numero: int) -> list[int]:
        """Numa fonte composta, em que o código é o número da letra."""


def abrir(dados: bytes) -> "TrueType | Cff":
    if dados[:64].lstrip()[:2] == b"%!" or dados[:1] == b"\x80":
        raise NaoSeLe("Type 1")
    if dados[:1] == b"\1":
        return Cff(dados)
    inicio = struct.unpack_from(">I", dados, 12)[0] if dados[:4] == b"ttcf" else 0          # de uma coleção, vale a primeira
    versao, quantas = struct.unpack_from(">4sH", dados, inicio)
    if versao not in (b"\0\1\0\0", b"\0\2\0\0", b"true", b"OTTO"):
        raise ValueError("fonte de outro tipo")
    tabelas: dict[bytes, tuple[int, int]] = {}
    for i in range(quantas):
        nome, _, de, tamanho_ = struct.unpack_from(">4s3I", dados, inicio + 12 + 16 * i)
        if de <= len(dados) and (de + tamanho_ <= len(dados) or nome == b"hmtx"):       # das repetidas vale a primeira, e a que não cabe no arquivo não conta
            tabelas.setdefault(nome, (de, min(tamanho_, len(dados) - de)))
    tabelas = {nome: v for nome, v in tabelas.items() if v[1]}
    if b"glyf" not in tabelas and b"CFF " in tabelas and versao != b"OTTO":
        raise ValueError("diz ser TrueType, e os desenhos são de outro tipo")
    if versao == b"OTTO":
        de, tamanho_ = tabelas[b"CFF "]
        return Cff(dados[de:de + tamanho_], struct.unpack_from(">H", dados, tabelas[b"head"][0] + 18)[0] if b"head" in tabelas else 0)
    return TrueType(dados, tabelas)


class TrueType(Fonte):
    """As tabelas de uma fonte TrueType que dizem o desenho de cada letra."""
    UNICODE = ((3, 1), (3, 10), (0, 3), (0, 4), (0, 6), (0, 2), (0, 1), (0, 0))

    def __init__(self, dados: bytes, tabelas: dict[bytes, tuple[int, int]]) -> None:
        super().__init__()
        self._d = dados
        cabeca, quantos = tabelas[b"head"][0], self._u16(tabelas[b"maxp"][0] + 4)
        self.corpo, self._cada = self._u16(cabeca + 18), 4 if self._u16(cabeca + 50) else 2
        if not self.corpo:
            raise ValueError("fonte sem corpo")
        self._indice, ha = tabelas[b"loca"]
        if ha < self._cada * (quantos + 1) <= min([de for de, _ in tabelas.values() if de > self._indice] + [len(dados)]) - self._indice:
            ha = self._cada * (quantos + 1)              # o índice diz ter menos do que promete, e o resto está logo ali
        self.quantos = min(quantos, ha // self._cada - 1)
        self._glyf, self._hmtx = tabelas.get(b"glyf", (0, 0)), tabelas[b"hmtx"]
        self._recuos = self._u16(tabelas[b"hhea"][0] + 34)           # quantas letras dizem a largura; as outras têm a da última
        self._em_imagem = bool(tabelas.keys() & {b"CBDT", b"EBDT", b"sbix", b"SVG ", b"COLR"})
        self._mapas: dict[tuple[int, int], int] = {}
        if b"cmap" in tabelas:
            inicio = tabelas[b"cmap"][0]
            for i in range(self._u16(inicio + 2)):
                plataforma, qual, onde = struct.unpack_from(">HHI", dados, inicio + 4 + 8 * i)
                if (plataforma, qual) in (*self.UNICODE, (3, 0), (1, 0)):
                    self._mapas.setdefault((plataforma, qual), inicio + onde)

    def _u16(self, onde: int) -> int:
        return struct.unpack_from(">H", self._d, onde)[0]

    def _medir(self, glifo: int) -> Medida:
        medida = medir(self.tracar(glifo), (1 / self.corpo, 0, 0, 1 / self.corpo, 0, 0))
        if not medida.tamanho and self._em_imagem:
            raise ValueError("a letra pode ser uma imagem")
        return medida

    def do_numero(self, numero: int) -> list[int]:
        return [numero]

    # -------- o desenho
    def tracar(self, glifo: int) -> Contornos:
        """Os contornos no lugar em que a letra é posta, com as curvas trocadas por retas. Nenhum, se quem desenha recusa a letra."""
        passos = [PASSOS]
        try:
            contornos, desvio = self._contornos(glifo, 0, passos)
        except (_SemLetra, IndexError, struct.error):
            return []
        return [_alisar([(x + desvio, y, na_curva) for x, y, na_curva in contorno], FOLGA * self.corpo, passos) for contorno in contornos]

    def _letra(self, glifo: int) -> bytes:
        """O que a fonte guarda da letra."""
        if not 0 <= glifo < self.quantos:
            raise _SemLetra
        de, ate = (v * (4 // self._cada) for v in struct.unpack_from(">II" if self._cada == 4 else ">HH", self._d, self._indice + self._cada * glifo))
        inicio, tamanho_ = self._glyf
        if de > tamanho_ or ate > tamanho_ and glifo != self.quantos - 1:
            return b""
        return self._d[inicio + de:inicio + (ate if de <= ate <= tamanho_ else tamanho_)]

    def _recuo(self, glifo: int) -> int:
        """A distância entre o ponto em que se escreve e o canto da letra, pela tabela de medidas."""
        onde, tamanho_ = self._hmtx
        p = 4 * glifo + 2 if glifo < self._recuos else 4 * self._recuos + 2 * (glifo - self._recuos)
        return struct.unpack_from(">h", self._d, onde + p)[0] if self._recuos and p + 2 <= tamanho_ else 0

    def _contornos(self, glifo: int, nivel: int, passos: list[int]) -> tuple[list[list[tuple[float, float, int]]], float]:
        """Os pontos (e se cada um é da curva ou só a puxa), e quanto a letra anda para o lado: o que a tabela de medidas manda, menos o canto que o desenho
        diz ter, seja ele qual for."""
        d = self._letra(glifo)
        if not d:
            return [], self._recuo(glifo)
        quantos, canto = struct.unpack_from(">hh", d)
        desvio = self._recuo(glifo) - canto
        if quantos < 0:
            return self._composto(d, desvio, nivel, passos)
        fins = struct.unpack_from(f">{quantos}H", d, 10)
        if any(b <= a for a, b in pairwise(fins)):
            raise _SemLetra
        pontos = fins[-1] + 1 if fins else 0
        _gastar(passos, pontos + quantos)
        p = 10 + 2 * quantos
        p += 2 + struct.unpack_from(">H", d, p)[0] if quantos else 0
        marcas: list[int] = []
        while len(marcas) < pontos:
            marca = d[p]
            p += 1
            marcas.append(marca)
            if marca & 8:
                marcas += [marca] * d[p]
                p += 1
        eixos = []
        for curto, igual in ((2, 16), (4, 32)):
            v, valores = 0, []
            for marca in marcas[:pontos]:
                if marca & curto:
                    v += d[p] if marca & igual else -d[p]
                    p += 1
                elif not marca & igual:
                    v += struct.unpack_from(">h", d, p)[0]
                    p += 2
                valores.append(v)
            eixos.append(valores)
        todos = list(zip(*eixos, (marca & 1 for marca in marcas)))
        return [todos[de:ate + 1] for de, ate in zip((0, *(f + 1 for f in fins)), fins)], desvio

    def _composto(self, d: bytes, desvio: float, nivel: int, passos: list[int]) -> tuple[list[list[tuple[float, float, int]]], float]:
        if nivel >= NIVEIS:
            raise ValueError("desenho dentro de desenho demais")
        saida: list[list[tuple[float, float, int]]] = []
        p, marcas = 10, 0x20
        while marcas & 0x20:
            _gastar(passos, 1)
            marcas, glifo = struct.unpack_from(">HH", d, p)
            formato = ">" + 2 * ("bBhH"[marcas % 2 * 2 + (not marcas & 2)])
            dx, dy = struct.unpack_from(formato, d, p + 4)
            p += 4 + struct.calcsize(formato)
            quantos = 1 if marcas & 8 else 2 if marcas & 0x40 else 4 if marcas & 0x80 else 0
            v = [n / 16384 for n in struct.unpack_from(f">{quantos}h", d, p)]
            p += 2 * quantos
            a, b, c, e = v if quantos == 4 else (v[0], 0, 0, v[-1]) if v else (1, 0, 0, 1)
            parte, dela = self._contornos(glifo, nivel + 1, passos)
            desvio = dela if marcas & 0x200 else desvio
            parte = [[(a * x + c * y, b * x + e * y, k) for x, y, k in contorno] for contorno in parte]
            if not marcas & 2:        # os números são de dois pontos que se encaixam: um do que já se pôs, outro desta parte
                fixo, movel = ([q for contorno in x for q in contorno][n] for x, n in ((saida, dx), (parte, dy)))
                dx, dy = fixo[0] - movel[0], fixo[1] - movel[1]
            saida += [[(x + dx, y + dy, k) for x, y, k in contorno] for contorno in parte]
        return saida, desvio

    # -------- a letra de cada código
    def do_codigo(self, codigo: int, letra: str, pela_letra: bool, simbolica: bool) -> list[int]:
        """De um código de um byte. No Chrome, quem decide é a primeira tabela que existe, tenha ela a letra ou não."""
        letra = letra if len(letra) == 1 else ""
        pela_letra = pela_letra and not (simbolica and all(plataforma == 1 for plataforma, _ in self._mapas))
        outras = ((3, 0), (1, 0)) if simbolica or not pela_letra else ((1, 0), (3, 0))
        ordem = (*self.UNICODE, *outras) if pela_letra else (*outras, *self.UNICODE)
        simbolos, no_mac = [parte + codigo for parte in (0, 0xF000, 0xF100, 0xF200)], letra.encode("mac_roman", "ignore")
        achadas = []
        for direto in (not (pela_letra and letra), bool(pela_letra and letra)):
            for mapa in ordem:
                if mapa in self._mapas:
                    valores = simbolos if mapa == (3, 0) else [codigo] if direto else no_mac if mapa == (1, 0) else map(ord, letra)
                    achadas.append(next(filter(None, (self._no_mapa(self._mapas[mapa], v) for v in valores)), 0))
        if not self._mapas:
            achadas = [0, codigo] if pela_letra else [codigo]
        return [achadas[0], *filter(None, achadas[1:])]

    def _no_mapa(self, p: int, codigo: int) -> int:
        d, formato = self._d, self._u16(p)
        if formato == 0:
            return d[p + 6 + codigo] if codigo < 256 else 0
        if formato in (6, 10):
            primeiro, quantos = struct.unpack_from(">HH" if formato == 6 else ">II", d, p + (6 if formato == 6 else 12))
            return self._u16(p + (10 if formato == 6 else 20) + 2 * (codigo - primeiro)) if 0 <= codigo - primeiro < quantos else 0
        if formato == 4:
            n = self._u16(p + 6) // 2
            fins = struct.unpack_from(f">{n}H", d, p + 14)
            inicios, somas, saltos = (p + 16 + 2 * n * k for k in (1, 2, 3))
            for i, fim in enumerate(fins):
                if codigo <= fim:
                    inicio, soma, salto = (self._u16(q + 2 * i) for q in (inicios, somas, saltos))
                    if codigo < inicio:
                        return 0
                    glifo = self._u16(saltos + 2 * i + salto + 2 * (codigo - inicio)) if salto else codigo
                    return (glifo + soma) & 0xFFFF if glifo or not salto else 0
            return 0
        if formato in (12, 13):
            de, ate = 0, struct.unpack_from(">I", d, p + 12)[0]       # as faixas estão em ordem
            while de < ate:
                meio = (de + ate) // 2
                inicio, fim, glifo = struct.unpack_from(">III", d, p + 16 + 12 * meio)
                if inicio <= codigo <= fim:
                    return glifo + (codigo - inicio if formato == 12 else 0)
                de, ate = (meio + 1, ate) if codigo > fim else (de, meio)
            return 0
        raise ValueError("tabela de letras desconhecida")


def _alisar(contorno: list[tuple[float, float, int]], folga: float, passos: list[int]) -> list[tuple[float, float]]:
    """Um contorno TrueType, com as curvas trocadas por retas. O ponto fora da curva só a puxa, e entre dois deles seguidos há um dela."""
    pontos: list[tuple[float, float, int]] = []
    for (x0, y0, antes), (x1, y1, este) in zip(contorno[-1:] + contorno, contorno):
        if not antes and not este:
            pontos.append(((x0 + x1) / 2, (y0 + y1) / 2, 1))
        pontos.append((x1, y1, este))
    saida: list[tuple[float, float]] = []
    for i, (x, y, na_curva) in enumerate(pontos):
        if na_curva:
            saida.append((x, y))
            continue
        (x0, y0, _), (x2, y2, _) = pontos[i - 1], pontos[(i + 1) % len(pontos)]
        n = _pedacos(passos, abs(x0 - 2 * x + x2) + abs(y0 - 2 * y + y2), folga)
        for t in (j / n for j in range(1, n)):
            u = 1 - t
            saida.append((u * u * x0 + 2 * u * t * x + t * t * x2, u * u * y0 + 2 * u * t * y + t * t * y2))
    return saida


# ------------------------------------------------------------------ CFF
class _Indice(Sequence):
    """Uma lista de pedaços da fonte CFF, cada um com o começo e o fim. Só se lê o que se pede: ela pode dizer que tem 65 mil."""

    def __init__(self, dados: bytes, p: int) -> None:
        self._d, self._quantos = dados, struct.unpack_from(">H", dados, p)[0]
        self._cada = dados[p + 2] if self._quantos else 1
        if not 1 <= self._cada <= 4 or p < 0:
            raise ValueError("lista malfeita")
        self._tabela = p + 3
        self._base = self._tabela + self._cada * (self._quantos + 1) - 1
        self.fim = self._base + self._onde(self._quantos) if self._quantos else p + 2

    def _onde(self, i: int) -> int:
        p = self._tabela + self._cada * i
        return int.from_bytes(self._d[p:p + self._cada], "big")

    def __len__(self) -> int:
        return self._quantos

    def __getitem__(self, i: int) -> tuple[int, int]:
        if not 0 <= i < self._quantos:
            raise IndexError(i)
        return self._base + self._onde(i), self._base + self._onde(i + 1)


class Cff(Fonte):
    """Uma fonte CFF: o desenho de cada letra é um programinha. `corpo`: as unidades que a OpenType em volta dela diz ter, se há uma."""

    def __init__(self, dados: bytes, corpo: int = 0) -> None:
        super().__init__()
        self._d, self._corpo = dados, corpo
        principais = _Indice(dados, _Indice(dados, dados[2]).fim)
        self._textos = _Indice(dados, principais.fim)
        self._gerais = _Indice(dados, self._textos.fim)
        self._topo = topo = self._dicionario(*principais[0])
        self._letras = _Indice(dados, int(topo[17][0]))
        if topo.get(1206, [2])[0] != 2:
            raise ValueError("desenho de outro tipo")
        self.por_numero = 1230 in topo            # as letras têm número (CID), e não nome
        self._grupos = _Indice(dados, int(topo[1236][0])) if self.por_numero else None
        if self._grupos and len(self._grupos) > 256:
            raise ValueError("grupos demais")
        self._feitos: dict[int, tuple[Sequence[tuple[int, int]], set[Matriz]]] = {}
        self.peso = PESO * len(self._letras)

    def _dicionario(self, p: int, fim: int) -> dict[int, list[float]]:
        """operador -> os números dele. Os de dois bytes valem 1200 mais o segundo."""
        d, saida, numeros = self._d, {}, []
        if fim - p > 4_000:
            raise ValueError("dicionário comprido demais")
        while p < fim:
            b = d[p]
            if b <= 21:
                p += 1
                if b == 12:
                    b, p = 1200 + d[p], p + 1
                saida[b], numeros = numeros, []
            elif b == 30:
                n, p = _real(d, p + 1)
                numeros.append(n)
            elif b == 29:
                numeros.append(struct.unpack_from(">i", d, p + 1)[0])
                p += 5
            else:
                n, p = _numero(d, p)
                numeros.append(n)
        return saida

    # -------- os grupos de letras
    def _grupo(self, glifo: int) -> tuple[Sequence[tuple[int, int]], set[Matriz]]:
        """Os pedaços de desenho que as letras do grupo repetem, e as matrizes que levam o desenho ao corpo."""
        n = self._de_quem[glifo] if self._grupos else 0
        if n not in self._feitos:
            dic = self._dicionario(*self._grupos[n]) if self._grupos else self._topo
            self._feitos[n] = self._proprias(dic), self._matrizes(dic)
        return self._feitos[n]

    def _matrizes(self, dic: dict[int, list[float]]) -> set[Matriz]:
        """A do grupo e a da fonte, se vêm as duas, multiplicam-se. Dentro de uma OpenType, há programa que tira o tamanho da matriz e há quem o tire dela."""
        duas = [d[1207][:6] for d in ([dic] if dic is self._topo else [dic, self._topo]) if d.get(1207)]
        m = duas[0] if duas else [0.001, 0, 0, 0.001, 0, 0]
        for n in duas[1:]:
            m = [m[0] * n[0] + m[1] * n[2], m[0] * n[1] + m[1] * n[3], m[2] * n[0] + m[3] * n[2], m[2] * n[1] + m[3] * n[3],
                 m[4] * n[0] + m[5] * n[2] + n[4], m[4] * n[1] + m[5] * n[3] + n[5]]
        escala = self._corpo * abs(m[3] or m[1])
        return {tuple(m), tuple(v / escala for v in m) if escala else tuple(m)}

    def _proprias(self, dic: dict[int, list[float]]) -> Sequence[tuple[int, int]]:
        if len(dic.get(18, ())) < 2:
            return ()
        tamanho_, onde = map(int, dic[18][:2])
        privado = self._dicionario(onde, onde + tamanho_)
        return _Indice(self._d, onde + int(privado[19][0])) if privado.get(19) else ()

    @cached_property
    def _de_quem(self) -> bytes:
        """O grupo de cada letra."""
        d, quantas, p = self._d, len(self._letras), int(self._topo[1237][0])
        if d[p] == 0:
            return d[p + 1:p + 1 + quantas]
        if d[p] != 3:
            raise ValueError("grupos de outro tipo")
        saida = bytearray()
        for i in range(struct.unpack_from(">H", d, p + 1)[0]):
            primeiro, grupo, seguinte = struct.unpack_from(">HBH", d, p + 3 + 3 * i)
            if primeiro != len(saida) or seguinte <= primeiro:
                raise ValueError("grupos fora de ordem")
            saida += bytes([grupo]) * (min(seguinte, quantas) - primeiro)
        return bytes(saida)

    # -------- a letra de cada código
    @cached_property
    def _glifos(self) -> dict[int | str, int]:
        """O nome de cada letra, ou o número dela -> o lugar em que está."""
        glifos: dict[int | str, int] = {}
        for glifo, n in enumerate(self._numeros()):
            if self.por_numero:
                glifos.setdefault(n, glifo)
            elif n < len(_NOMES):
                glifos.setdefault(_NOMES[n], glifo)
            elif 0 <= n - 391 < len(self._textos):
                de, ate = self._textos[n - 391]
                glifos.setdefault(self._d[de:min(ate, de + 100)].decode("latin-1"), glifo)
        return glifos

    def _numeros(self) -> Sequence[int]:
        """O número de cada letra da fonte, na ordem em que ela as guarda."""
        d, quantas, p = self._d, len(self._letras), int(self._topo.get(15, [0])[0])
        if p == 0:
            return range(quantas)
        formato, p, saida = d[p], p + 1, array("H", [0])
        if formato == 0:
            saida.extend(struct.unpack_from(f">{quantas - 1}H", d, p))
        elif formato > 2 or p <= 3:
            raise ValueError("conjunto de letras de outro tipo")
        while len(saida) < quantas:
            primeiro, resta = struct.unpack_from(">HB" if formato == 1 else ">HH", d, p)
            saida.extend(range(primeiro, min(primeiro + resta, 0xFFFF) + 1))
            p += 3 if formato == 1 else 4
        return saida[:quantas]

    @cached_property
    def _codigos(self) -> dict[int, int]:
        """O código de cada letra, se é a fonte que diz: vazio se vale a tabela comum."""
        p = int(self._topo.get(16, [0])[0])
        if p <= 1 or self.por_numero:
            return {}
        d, formato, quantas, saida = self._d, self._d[p] & 127, self._d[p + 1], {}
        if formato == 0:
            return {codigo: i + 1 for i, codigo in enumerate(d[p + 2:p + 2 + quantas])}
        for i in range(quantas):
            primeiro, resta = d[p + 2 + 2 * i], d[p + 3 + 2 * i]
            for codigo in range(primeiro, primeiro + resta + 1):
                saida[codigo] = len(saida) + 1
        return saida

    def do_numero(self, numero: int) -> list[int]:
        """Numa OpenType, há programa que toma o número pelo lugar da letra, e há quem o procure na lista dela. Se ela não o tem, não se desenha nada."""
        na_lista = [self._glifos.get(numero, -1)] if self.por_numero else []
        return [numero, *na_lista] if self._corpo or not na_lista else na_lista

    def do_codigo(self, codigo: int, nomes: Iterable[str], pelo_nome: bool) -> list[int]:
        """De um código de um byte: pelo nome da letra, ou pela tabela que a fonte traz."""
        if self.por_numero:
            raise ValueError("as letras não têm nome")
        achadas = [*(self._glifos[n] for n in nomes if n in self._glifos), *filter(None, [self._codigos.get(codigo)])]
        return (achadas if pelo_nome else achadas[::-1]) or [0]

    # -------- o desenho
    def tracar(self, glifo: int) -> Contornos:
        """Os contornos, nas unidades da fonte, com as curvas trocadas por retas."""
        if not 0 <= glifo < len(self._letras):
            return []
        proprias, matrizes = self._grupo(glifo)
        return _Desenho(self._d, proprias, self._gerais, FOLGA / max(abs(v) for m in matrizes for v in m[:4])).tracar(*self._letras[glifo])

    def _medir(self, glifo: int) -> Medida:
        contornos = self.tracar(glifo)
        if not contornos:
            return Medida(0.0)
        medidas = []
        for m in self._grupo(glifo)[1]:
            a, b, c, d, _, _ = m
            achatada = abs(a * d - b * c) / max(a * a + b * b, c * c + d * d)       # 1 se a matriz estica igual dos dois lados
            if not achatada > 0:
                raise ValueError("matriz sem altura ou sem largura")
            medida = medir(contornos, m)
            medidas.append(medida._replace(tamanho=medida.tamanho * achatada))
        if max(medidas).tamanho > 1.5 * min(medidas).tamanho:
            raise ValueError("a matriz e a fonte em volta dela não concordam")
        return medidas[0]


class _Desenho:
    """Segue o programinha de uma letra e anota por onde a pena passa."""

    def __init__(self, dados: bytes, proprias: Sequence[tuple[int, int]], gerais: Sequence[tuple[int, int]], folga: float) -> None:
        self._d, self._proprias, self._gerais, self._folga = dados, proprias, gerais, folga
        self._pilha: list[float] = []
        self._x = self._y = 0.0
        self._guias = 0
        self._passos = [PASSOS]
        self._saida: Contornos = []

    def tracar(self, p: int, fim: int) -> Contornos:
        self._seguir(p, fim, 0)
        return self._saida

    def _mover(self, dx: float, dy: float) -> None:
        self._x += dx
        self._y += dy
        self._saida.append([(self._x, self._y)])

    def _retas(self, *v: float) -> None:
        """Pares de deslocamento, um depois do outro."""
        if not self._saida:
            self._saida.append([(self._x, self._y)])
        for dx, dy in zip(v[::2], v[1::2]):
            self._x += dx
            self._y += dy
            self._saida[-1].append((self._x, self._y))

    def _curvas(self, *v: float) -> None:
        """Cada seis números, uma curva: os deslocamentos até os dois pontos que a puxam e até o fim dela."""
        for i in range(0, len(v) - 5, 6):
            x0, y0 = self._x, self._y
            x1, y1 = x0 + v[i], y0 + v[i + 1]
            x2, y2 = x1 + v[i + 2], y1 + v[i + 3]
            self._x, self._y = x3, y3 = x2 + v[i + 4], y2 + v[i + 5]
            if not self._saida:
                self._saida.append([(x0, y0)])
            n = _pedacos(self._passos, 3 * max(abs(x0 - 2 * x1 + x2) + abs(y0 - 2 * y1 + y2), abs(x1 - 2 * x2 + x3) + abs(y1 - 2 * y2 + y3)), self._folga)
            for t in (j / n for j in range(1, n)):
                u = 1 - t
                a, b, c, d = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
                self._saida[-1].append((a * x0 + b * x1 + c * x2 + d * x3, a * y0 + b * y1 + c * y2 + d * y3))
            self._saida[-1].append((x3, y3))

    def _seguir(self, p: int, fim: int, nivel: int) -> bool:
        """Verdadeiro quando a letra acabou."""
        if nivel > 10:
            raise ValueError("desenho dentro de desenho demais")
        d, pilha = self._d, self._pilha
        while p < fim:
            _gastar(self._passos, 1)
            b = d[p]
            if b >= 32 or b == 28:
                n, p = _numero(d, p)
                pilha.append(n)
                continue
            p += 1
            if b in (10, 29):
                pedacos = self._proprias if b == 10 else self._gerais
                n = int(pilha.pop()) + (107 if len(pedacos) < 1240 else 1131 if len(pedacos) < 33900 else 32768)
                if self._seguir(*pedacos[n], nivel + 1):
                    return True
                continue
            if b == 11:
                return False
            if b == 14:
                if len(pilha) >= 4:
                    raise ValueError("letra feita de outras duas")
                return True
            if b in (1, 3, 18, 23, 19, 20):
                self._guias += len(pilha) // 2
                p += (self._guias + 7) // 8 if b in (19, 20) else 0
            elif b == 12:
                b, p = d[p], p + 1
                self._flexionar(b, pilha)
            else:
                self._comando(b, pilha)
            pilha.clear()
        return False

    def _comando(self, b: int, v: list[float]) -> None:
        if b == 21:
            self._mover(v[-2], v[-1])
        elif b == 22:
            self._mover(v[-1], 0)
        elif b == 4:
            self._mover(0, v[-1])
        elif b == 5:
            self._retas(*v)
        elif b in (6, 7):                         # retas deitadas e em pé, uma sim, outra não
            for n, deitada in zip(v, cycle((b == 6, b == 7))):
                self._retas(*((n, 0) if deitada else (0, n)))
        elif b == 8:
            self._curvas(*v)
        elif b == 24:                             # curvas, e uma reta no fim
            self._curvas(*v[:-2])
            self._retas(*v[-2:])
        elif b == 25:                             # retas, e uma curva no fim
            self._retas(*v[:-6])
            self._curvas(*v[-6:])
        elif b in (26, 27):                       # curvas que começam e acabam na mesma direção
            solto = v.pop(0) if len(v) % 4 else 0
            for i in range(0, len(v) - 3, 4):
                a, x, y, z = v[i:i + 4]
                self._curvas(*((solto, a, x, y, 0, z) if b == 26 else (a, solto, x, y, z, 0)))
                solto = 0
        elif b in (30, 31):                       # curvas que alternam a direção
            deitada = b == 31
            for i in range(0, len(v) - 3, 4):
                a, x, y, z = v[i:i + 4]
                solto = v[-1] if len(v) - i == 5 else 0
                self._curvas(*((a, 0, x, y, solto, z) if deitada else (0, a, x, y, z, solto)))
                deitada = not deitada
        else:
            raise ValueError("comando desconhecido")

    def _flexionar(self, b: int, v: list[float]) -> None:
        if b == 35:
            self._curvas(*v[:12])
        elif b == 34:
            self._curvas(v[0], 0, v[1], v[2], v[3], 0, v[4], 0, v[5], -v[2], v[6], 0)
        elif b == 36:
            self._curvas(v[0], v[1], v[2], v[3], v[4], 0, v[5], 0, v[6], v[7], v[8], -(v[1] + v[3] + v[7]))
        elif b == 37:
            dx, dy = sum(v[0:10:2]), sum(v[1:10:2])
            self._curvas(*v[:10], *((v[10], -dy) if abs(dx) > abs(dy) else (-dx, v[10])))
        else:
            raise ValueError("conta dentro do desenho")


def _real(d: bytes, p: int) -> tuple[float, int]:
    """Um número com vírgula: um algarismo ou sinal a cada meio byte."""
    texto = ""
    while True:
        for meio in (d[p] >> 4, d[p] & 15):
            if meio == 15:
                return float(texto), p + 1
            texto += (*"0123456789.E", "E-", "?", "-")[meio]
        p += 1


def _numero(d: bytes, p: int) -> tuple[float, int]:
    b = d[p]
    if b == 28:
        return struct.unpack_from(">h", d, p + 1)[0], p + 3
    if 32 <= b <= 246:
        return b - 139, p + 1
    if 247 <= b <= 250:
        return (b - 247) * 256 + d[p + 1] + 108, p + 2
    if 251 <= b <= 254:
        return -(b - 251) * 256 - d[p + 1] - 108, p + 2
    if b == 255:
        return struct.unpack_from(">i", d, p + 1)[0] / 65536, p + 5
    raise ValueError("número malfeito")
