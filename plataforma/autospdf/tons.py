"""Clarear ou escurecer as páginas digitalizadas, sem redesenhar nada.

A folha escaneada é uma imagem dentro da página. Aqui muda só o modo de ler as cores dela (o espaço de cor): a imagem em cinza ganha
uma tabela de tons, e a colorida, um perfil de cor com a curva escolhida. Os pontos da imagem, o conteúdo da página e o texto do OCR
ficam byte a byte como estavam, e o arquivo não cresce. O atalho do PDF para isso (/Decode) não serve: o núcleo, que desenha as páginas
desta tela, o ignora; e uma camada por cima com mistura de cores fez cada página levar de 2 a 14 segundos para ser desenhada."""

from __future__ import annotations

import hashlib
import io
import struct
from collections import Counter
from collections.abc import Callable

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, ByteStringObject, ContentStream, DecodedStreamObject, DictionaryObject, IndirectObject, NameObject, NullObject,
                           NumberObject, StreamObject)

from . import ferramentas_pdf
from .ferramentas_pdf import ErroPdf
from .rubrica import Matriz, _bytes_da_pagina, _copia, _vezes, por_extenso

PARTE_DIGITALIZADA = 0.5        # a página em que as imagens cobrem isto é uma digitalização
MAX_CONTEUDO = 2 * 1024 * 1024  # comandos de desenho lidos por página, contando os repetidos: folha escaneada fica longe disto
MAX_NIVEIS = 4                  # desenho dentro de desenho
MAX_DESENHOS = 5000             # por página, também contando os repetidos
# Os pontos em que o tom vira preto e branco puros.
_PRONTOS = {"escurecer": (0.35, 0.92), "clarear": (0.08, 0.78)}
SEM_COMO, IGUAL = "sem_ajuste", "iguais"   # o formato da imagem não deixa; ou o ajuste já não muda nada nela


def curva(ajuste: str, brilho: float = 0, contraste: float = 0) -> Callable[[float], float]:
    """Tom de entrada e de saída, de 0 (preto) a 1 (branco)."""
    if ajuste in _PRONTOS:
        preto, branco = _PRONTOS[ajuste]
        inclinacao, soma = 1 / (branco - preto), -preto / (branco - preto)
    else:
        if not brilho and not contraste:
            raise ErroPdf("nada_a_ajustar", "Escolha um brilho ou um contraste diferente de zero.")
        inclinacao = 1 + contraste / 100 * (3 if contraste > 0 else 0.8)
        soma = 0.5 + inclinacao * (brilho / 200 - 0.5)
    return lambda v: min(1.0, max(0.0, inclinacao * v + soma))


# ---------------------------------------------------------------------------- achar as imagens da folha
class _Demais(Exception):
    """A página tem desenhos demais para olhar um a um."""


def _gastar(gasto: list[int], comandos: int) -> None:
    gasto[0], gasto[1] = gasto[0] + 1, gasto[1] + comandos
    if gasto[0] > MAX_DESENHOS or gasto[1] > MAX_CONTEUDO:
        raise _Demais


def _imagens(conteudo, recursos, m: Matriz, caminho: tuple[str, ...], saida: list, gasto: list[int]) -> None:
    """Cada imagem desenhada: os nomes que levam a ela, desde a página, e a matriz com que o quadrado de lado 1 dela cai na folha."""
    desenhos = _dic(_dic(recursos).get("/XObject"))
    pilha: list[Matriz] = []
    for operandos, operador in conteudo.operations:
        if operador == b"q":
            pilha.append(m)
        elif operador == b"Q" and pilha:
            m = pilha.pop()
        elif operador == b"cm" and len(operandos) == 6:
            m = _vezes(tuple(float(v) for v in operandos), m)
        elif operador == b"Do" and operandos and operandos[0] in desenhos:
            _gastar(gasto, 0)
            alvo, onde = desenhos[operandos[0]].get_object(), (*caminho, str(operandos[0]))
            if alvo.get("/Subtype") == "/Image":
                saida.append((onde, m))
            elif alvo.get("/Subtype") == "/Form" and len(onde) < MAX_NIVEIS:
                _gastar(gasto, len(alvo.get_data()))
                propria = alvo.get("/Matrix")
                dentro = _vezes(tuple(float(v) for v in propria), m) if propria is not None else m
                _imagens(ContentStream(alvo, None), alvo.get("/Resources") or recursos, dentro, onde, saida, gasto)


def _dic(d) -> DictionaryObject:
    d = d.get_object() if d is not None else None
    return d if isinstance(d, DictionaryObject) else DictionaryObject()


def _da_folha(pagina) -> list[tuple[str, ...]] | None:
    """As imagens de uma página digitalizada (o nome ou os nomes de cada uma); vazio se a página não é uma, e None se não deu para olhar."""
    conteudo = pagina.get_contents()
    if conteudo is None or len(conteudo.get_data()) > MAX_CONTEUDO:
        return None if conteudo is not None else []
    achadas: list[tuple[tuple[str, ...], Matriz]] = []
    try:
        _imagens(conteudo, pagina.get("/Resources"), (1, 0, 0, 1, 0, 0), (), achadas, [0, 0])
    except _Demais:
        return None
    x0, y0, largura, altura = ferramentas_pdf._caixa(pagina)
    coberta = 0.0
    for _, (a, b, c, d, e, f) in achadas:
        xs, ys = (e, e + a, e + c, e + a + c), (f, f + b, f + d, f + b + d)
        coberta += (max(0.0, min(max(xs), x0 + largura) - max(min(xs), x0)) * max(0.0, min(max(ys), y0 + altura) - max(min(ys), y0)))
    return list(dict.fromkeys(onde for onde, _ in achadas)) if coberta >= PARTE_DIGITALIZADA * largura * altura else []


# ---------------------------------------------------------------------------- trocar o modo de ler as cores
class _Tons:
    """As imagens e os perfis de cor com a curva, feitos uma vez por documento."""

    def __init__(self, w: PdfWriter, tom: Callable[[float], float]) -> None:
        self.w, self.tom = w, tom
        self._perfis: dict[bytes, IndirectObject | str] = {}
        self._prontas: dict[int, IndirectObject | str] = {}

    def imagem(self, ref) -> IndirectObject | str:
        """A mesma imagem com os tons novos, ou por que ela fica como está: SEM_COMO ou IGUAL."""
        chave = ref.idnum if isinstance(ref, IndirectObject) else id(ref)
        if chave not in self._prontas:
            antiga = ref.get_object()
            espaco = self._prontas[chave] = self._espaco(antiga)
            if not isinstance(espaco, str):
                nova = type(antiga)()
                nova._data = antiga._data
                nova.update({NameObject(k): antiga.raw_get(k) for k in antiga if k not in ("/ColorSpace", "/Decode")})
                nova[NameObject("/ColorSpace")] = espaco
                self._prontas[chave] = self.w._add_object(nova)
        return self._prontas[chave]

    def _espaco(self, imagem) -> ArrayObject | str:
        filtro = imagem.get("/Filter")
        filtros = [filtro] if isinstance(filtro, NameObject) else list(filtro or ())
        if "/JPXDecode" in filtros or "/ColorSpace" not in imagem:
            return SEM_COMO
        bits, cru = int(imagem.get("/BitsPerComponent", 8)), imagem.raw_get("/ColorSpace")
        espaco, decode = cru.get_object(), [float(v) for v in imagem.get("/Decode") or ()]
        canais = _canais(espaco)
        if canais == 1 and bits in (2, 4, 8) and decode in ([], [0, 1], [1, 0]):
            tons = bytes(range(0, 256, 255 // (2 ** bits - 1)))
            return self._tabela(cru, tons[::-1] if decode == [1, 0] else tons)
        if canais == 3 and bits == 8 and decode in ([], [0, 1] * 3):
            return self._com_perfil(espaco)
        if isinstance(espaco, ArrayObject) and espaco[0] == "/Indexed" and _canais(espaco[1].get_object()) and not decode:
            cores = espaco[3].get_object()
            cores = cores.get_data() if isinstance(cores, StreamObject) else cores.original_bytes if hasattr(cores, "original_bytes") else bytes(cores)
            return self._tabela(espaco[1], cores, int(espaco[2]))
        return SEM_COMO

    def _tabela(self, base, cores: bytes, maior: int | None = None) -> ArrayObject | str:
        novas = bytes(round(255 * self.tom(v / 255)) for v in cores)
        if novas == cores:
            return IGUAL
        return ArrayObject([NameObject("/Indexed"), base, NumberObject(len(cores) - 1 if maior is None else maior), ByteStringObject(novas)])

    def _com_perfil(self, espaco) -> ArrayObject | str:
        """O perfil da própria imagem com a curva na frente das dele: as cores continuam as mesmas, e um segundo ajuste parte do primeiro."""
        nome = espaco[0] if isinstance(espaco, ArrayObject) else espaco
        if nome == "/CalRGB" and not _calibrado_como_srgb(espaco[1].get_object()):
            return SEM_COMO
        fluxo = espaco[1].get_object() if nome == "/ICCBased" else None
        atual = fluxo.get_data() if fluxo is not None else perfil_icc()
        ferramentas_pdf._largar([fluxo])
        chave = hashlib.sha256(atual).digest()   # e não o perfil: cada imagem pode trazer o seu
        if chave not in self._perfis:
            novo = com_a_curva(atual, self.tom)
            if novo is None or novo == atual:
                self._perfis[chave] = SEM_COMO if novo is None else IGUAL
            else:
                fluxo = DecodedStreamObject()
                fluxo.set_data(novo)
                fluxo = fluxo.flate_encode()
                fluxo.update({NameObject("/N"): NumberObject(3), NameObject("/Alternate"): NameObject("/DeviceRGB")})
                self._perfis[chave] = self.w._add_object(fluxo)
        pronto = self._perfis[chave]
        return pronto if isinstance(pronto, str) else ArrayObject([NameObject("/ICCBased"), pronto])


def _canais(espaco) -> int:
    nome = espaco if isinstance(espaco, NameObject) else espaco[0] if isinstance(espaco, ArrayObject) and espaco else None
    if nome == "/ICCBased":
        n = int(espaco[1].get_object().get("/N", 0))
        return n if n in (1, 3) else 0
    return {"/DeviceGray": 1, "/CalGray": 1, "/DeviceRGB": 3, "/CalRGB": 3}.get(nome, 0)


def _calibrado_como_srgb(d: DictionaryObject) -> bool:
    """O jeito antigo de dizer que as cores são sRGB. Com outras cores de base, cada leitor as mostra de um modo, e não há a que somar a curva."""
    matriz, gama = d.get("/Matrix") or (), d.get("/Gamma") or (1, 1, 1)
    srgb = (0.4124, 0.2126, 0.0193, 0.3576, 0.7152, 0.1192, 0.1805, 0.0722, 0.9505)
    return len(matriz) == 9 and all(abs(float(a) - b) < 0.02 for a, b in zip(matriz, srgb)) and all(1.8 <= float(g) <= 2.6 for g in gama)


# ---------------------------------------------------------------------------- perfil de cor (ICC)
MAX_MARCAS = 100   # partes de um perfil; os de verdade têm menos de 30
MAX_PERFIL = 4 * 1024 * 1024   # os de curva têm poucos KB


def perfil_icc(tom: Callable[[float], float] = lambda v: v) -> bytes:
    """Perfil de cor sRGB (ICC v2) em que cada canal passa por `tom` antes de virar luz."""
    def xyz(*v: float) -> bytes:
        return b"XYZ " + bytes(4) + struct.pack(">3i", *(round(x * 65536) for x in v))
    nome, serie, branco = b"AutosPDF: brilho e contraste\0", _serie(lambda v: _acende(tom(v))), (0.9642, 1.0, 0.8249)
    cabecalho = struct.pack(">4s4x4s4s4s4s6H4s28x3i48x", bytes(4), b"\x02\x20\0\0", b"mntr", b"RGB ", b"XYZ ", 2026, 1, 1, 0, 0, 0, b"acsp",
                            *(round(x * 65536) for x in branco))
    return _perfil(cabecalho, {
        b"desc": b"desc" + struct.pack(">II", 0, len(nome)) + nome + bytes(78), b"cprt": b"text" + bytes(4) + b"CC0\0", b"wtpt": xyz(*branco),
        b"rXYZ": xyz(0.4360747, 0.2225045, 0.0139322), b"gXYZ": xyz(0.3850649, 0.7168786, 0.0971045), b"bXYZ": xyz(0.1430804, 0.0606169, 0.7141733),
        b"rTRC": serie, b"gTRC": serie, b"bTRC": serie})


def com_a_curva(perfil: bytes, tom: Callable[[float], float]) -> bytes | None:
    """O mesmo perfil, com o tom mudado no que as curvas dele mostram: assim o segundo ajuste parte do que o primeiro deixou. None se ele
    converte as cores por tabela, ou se não dá para ler."""
    try:
        quantas = int.from_bytes(perfil[128:132], "big")
        if len(perfil) > MAX_PERFIL or perfil[16:24] != b"RGB XYZ " or perfil[36:40] != b"acsp" or quantas > MAX_MARCAS:
            return None
        marcas = [struct.unpack_from(">4s2I", perfil, 132 + 12 * i) for i in range(quantas)]
        trechos = {(onde, tamanho): b"" for _, onde, tamanho in marcas}
        if sum(tamanho for _, tamanho in trechos) > len(perfil):   # partes de verdade só se repetem inteiras; pela metade, somariam muitas vezes o perfil
            return None
        for onde, tamanho in trechos:
            trechos[onde, tamanho] = perfil[onde:onde + tamanho]
        partes = {marca: trechos[onde, tamanho] for marca, onde, tamanho in marcas}
        if any(marca[:3] in (b"A2B", b"D2B") for marca in partes):   # com tabela, o leitor nem olha as curvas
            return None
        partes |= {marca: _serie(lambda v, luz=_luz(partes[marca]): _acende(tom(_apaga(luz(v))))) for marca in (b"rTRC", b"gTRC", b"bTRC")}
    except Exception:  # noqa: BLE001 — perfil que não segue o formato
        return None
    return _perfil(perfil[:128], partes)


def _acende(tom: float) -> float:
    """Do tom, como a vista o percebe (sRGB), à quantidade de luz."""
    return tom / 12.92 if tom <= 0.04045 else ((tom + 0.055) / 1.055) ** 2.4


def _apaga(luz: float) -> float:
    return luz * 12.92 if luz <= 0.0031308 else 1.055 * luz ** (1 / 2.4) - 0.055


def _luz(serie: bytes) -> Callable[[float], float]:
    """A curva de um canal do perfil: do tom à quantidade de luz, os dois de 0 a 1."""
    if serie[:4] == b"curv":
        quantos = int.from_bytes(serie[8:12], "big")
        pontos = struct.unpack_from(f">{quantos}H", serie, 12)
        if quantos < 2:
            gama = pontos[0] / 256 if pontos else 1.0
            return lambda v: v ** gama

        def entre_pontos(v: float) -> float:
            i = min(int(v * (quantos - 1)), quantos - 2)
            return (pontos[i] + (pontos[i + 1] - pontos[i]) * (v * (quantos - 1) - i)) / 65535
        return entre_pontos
    if serie[:4] != b"para":
        raise ValueError("curva desconhecida")
    forma = int.from_bytes(serie[8:10], "big")
    lidos = [x / 65536 for x in struct.unpack_from(f">{(1, 3, 4, 5, 7)[forma]}i", serie, 12)]
    g, a, b, c, d, e, f = lidos + [1.0, 0.0, 0.0, 0.0, 0.0, 0.0][len(lidos) - 1:]
    if forma in (1, 2):   # nestas, antes de a potência começar a luz é fixa
        c, d, e, f = 0.0, -b / a, c, c
    return lambda v: min(1.0, max(0.0, max(0.0, a * v + b) ** g + e if v >= d else c * v + f))


def _serie(luz: Callable[[float], float], n: int = 1024) -> bytes:
    return b"curv" + struct.pack(">II", 0, n) + struct.pack(f">{n}H", *(round(65535 * luz(i / (n - 1))) for i in range(n)))


def _perfil(cabecalho: bytes, partes: dict[bytes, bytes]) -> bytes:
    """`cabecalho`: os 128 bytes do começo; o tamanho é escrito aqui, e o resumo do conteúdo, que mudou, sai em branco."""
    indice, corpo, inicio, onde = b"", b"", 132 + 12 * len(partes), {}
    for marca, dados in partes.items():
        if dados not in onde:   # os três canais usam a mesma curva
            onde[dados] = inicio + len(corpo)
            corpo += dados + bytes(-len(dados) % 4)
        indice += marca + struct.pack(">II", onde[dados], len(dados))
    return (struct.pack(">I", inicio + len(corpo)) + cabecalho[4:84] + bytes(16) + cabecalho[100:128] + struct.pack(">I", len(partes)) + indice + corpo)


# ---------------------------------------------------------------------------- o documento
def ajustar(dados: bytes, paginas: list[int], tom: Callable[[float], float]) -> tuple[bytes, dict]:
    """O PDF novo e o que aconteceu: `ajustadas`, `sem_digitalizacao`, `sem_ajuste` e `iguais`, em números de página."""
    leitor = ferramentas_pdf._leitor(dados)
    feito: dict[str, list[int]] = {"ajustadas": [], "sem_digitalizacao": [], SEM_COMO: [], IGUAL: []}
    try:
        w = PdfWriter(clone_from=leitor)
        tons, antigas = _Tons(w, tom), set()
        for n in paginas:
            pagina = w.pages[n - 1]
            nomes = _da_folha(pagina)
            if not nomes:
                feito[SEM_COMO if nomes is None else "sem_digitalizacao"].append(n)
                continue
            novos, contas = _trocar(pagina.get("/Resources"), nomes, tons, antigas)
            if contas["trocadas"]:
                pagina[NameObject("/Resources")] = novos
                feito["ajustadas"].append(n)
            if contas[SEM_COMO]:
                feito[SEM_COMO].append(n)
            elif not contas["trocadas"]:
                feito[IGUAL].append(n)
        if feito["ajustadas"]:
            _soltar(w, antigas)
        saida = io.BytesIO()
        w.write(saida)
    except ErroPdf:
        raise
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível ajustar as imagens deste PDF.") from None
    if not feito["ajustadas"]:
        if feito["sem_ajuste"]:
            raise ErroPdf("imagem_sem_ajuste", "As imagens destas páginas estão em um formato que não dá para clarear nem escurecer por aqui, como o "
                                               "preto e branco puro, em que não há tons de cinza, ou a página tem desenhos demais. Nada foi alterado.")
        if feito[IGUAL]:
            raise ErroPdf("ja_ajustada", "As páginas escolhidas já estão com estes tons: repetir o ajuste não muda mais nada nelas. Nada foi alterado.")
        raise ErroPdf("sem_digitalizacao", "Nenhuma das páginas escolhidas é uma digitalização: nelas não há imagem que ocupe a maior parte da folha. "
                                           "Nada foi alterado.")
    return saida.getvalue(), feito


def _trocar(recursos, nomes: list[tuple[str, ...]], tons: _Tons, antigas: set[int]) -> tuple[DictionaryObject, Counter]:
    """Uma cópia dos recursos com as imagens trocadas (outra página pode usar os mesmos, e ela não muda), e quantas foram `trocadas`, SEM_COMO e IGUAL."""
    recursos = _copia(recursos)
    desenhos = _copia(recursos.get("/XObject"))
    contas: Counter = Counter()
    for nome in dict.fromkeys(caminho[0] for caminho in nomes):
        ref = desenhos.raw_get(nome)
        dentro = [caminho[1:] for caminho in nomes if caminho[0] == nome and len(caminho) > 1]
        if dentro:
            forma = ref.get_object()
            novos, de_dentro = _trocar(forma.get("/Resources") or recursos, dentro, tons, antigas)
            contas += de_dentro
            if not de_dentro["trocadas"]:
                continue
            nova = type(forma)()
            nova._data = forma._data
            nova.update({NameObject(k): forma.raw_get(k) for k in forma})
            nova[NameObject("/Resources")] = novos
            novo = tons.w._add_object(nova)
        else:
            novo = tons.imagem(ref)
            contas[novo if isinstance(novo, str) else "trocadas"] += 1
            if isinstance(novo, str):
                continue
        if isinstance(ref, IndirectObject):
            antigas.add(ref.idnum)
        desenhos[NameObject(nome)] = novo
    recursos[NameObject("/XObject")] = desenhos
    return recursos, contas


def _soltar(w: PdfWriter, antigas: set[int]) -> None:
    """As imagens antigas que ninguém mais usa saem do arquivo; senão ele dobraria de tamanho."""
    mudou = True
    while antigas and mudou:   # o desenho que guardava a imagem sai primeiro, e ela na volta seguinte
        usadas: set[int] = set()
        pilha = [o for o in w._objects if o is not None]
        while pilha:
            o = pilha.pop()
            if isinstance(o, IndirectObject):
                usadas.add(o.idnum)
            elif isinstance(o, DictionaryObject):
                pilha += [o.raw_get(k) for k in o]
            elif isinstance(o, ArrayObject):
                pilha += list.__iter__(o)
        livres = antigas - usadas
        for numero in livres:
            w._objects[numero - 1] = NullObject()
        antigas, mudou = antigas - livres, bool(livres)


def conferir(antes: bytes, depois: bytes, feito: dict) -> dict:
    """Relê os dois arquivos: o conteúdo das páginas e os pontos das imagens são os mesmos; só as páginas ajustadas leem as cores de outro modo."""
    def divergente(motivo: str) -> dict:
        return {"estado": "divergente", "motivo": motivo}
    try:
        a, d = PdfReader(io.BytesIO(antes)), PdfReader(io.BytesIO(depois))
        if len(a.pages) != len(d.pages):
            return divergente("o número de páginas mudou.")
        ajustadas = set(feito["ajustadas"])
        for n, (pa, pd) in enumerate(zip(a.pages, d.pages), 1):
            if _bytes_da_pagina(pa) != _bytes_da_pagina(pd):
                return divergente(f"o conteúdo da página {n} mudou.")
            ia, id_ = ([_dados(p, caminho) for caminho in _da_folha(p) or ()] for p in (pa, pd))
            if [x[0] for x in ia] != [x[0] for x in id_]:
                return divergente(f"os pontos da imagem da página {n} mudaram.")
            if ([x[1] for x in ia] != [x[1] for x in id_]) != (n in ajustadas):
                return divergente(f"a página {n} não ficou como pedido.")
    except Exception:
        return divergente("o resultado não pôde ser lido pelo conferente independente.")
    return {"estado": "conferida", "leitor": "pypdf", "paginas": len(d.pages)}


def _dados(pagina, caminho: tuple[str, ...]) -> tuple[int, str]:
    recursos = pagina.get("/Resources")
    for nome in caminho:
        alvo = _dic(_dic(recursos).get("/XObject"))[nome].get_object()
        recursos = alvo.get("/Resources") or recursos
    espaco = alvo.get("/ColorSpace")
    nome = espaco[0] if isinstance(espaco, ArrayObject) else espaco
    fluxo = espaco[1].get_object() if nome == "/ICCBased" else espaco[3] if nome == "/Indexed" else None
    return hash(alvo._data), f"{nome} {hash(bytes(fluxo._data) if isinstance(fluxo, StreamObject) else str(fluxo))}"


def contar(feito: dict) -> tuple[str, list[str]]:
    """A frase do que foi feito e o que a pessoa precisa conferir."""
    def paginas(lista: list[int]) -> str:
        return f"{'na página' if len(lista) == 1 else 'nas páginas'} {por_extenso(lista)}"
    avisos = []
    if feito["sem_ajuste"]:
        avisos.append(f"Há imagem que não pôde ser ajustada {paginas(feito['sem_ajuste'])}: o formato dela não deixa, como no preto e branco puro, ou a página tem desenhos demais.")
    if feito["sem_digitalizacao"]:
        avisos.append(f"Nada mudou {paginas(feito['sem_digitalizacao'])}: ali não há imagem que ocupe a maior parte da folha.")
    if feito[IGUAL]:
        avisos.append(f"Nada mudou {paginas(feito[IGUAL])}: a digitalização já estava com estes tons.")
    return f"Os tons da digitalização mudaram {paginas(feito['ajustadas'])}. O texto pesquisável continua igual.", avisos
