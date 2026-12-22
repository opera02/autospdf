"""Onde cortar um PDF (PDF-27). Quem corta é sempre o núcleo, por /api/v1/general/split-pages; aqui só se decide onde.

As divisões prontas do núcleo não servem para autos (medido em 2026-12-20): a por tamanho confere a cada cinco páginas e
devolve partes acima do limite; a por capítulos descarta as páginas antes do primeiro marcador; a por folha separadora
deixa a folha dentro do primeiro documento quando ela abre o lote. A leitura do QR Code continua com o núcleo.
"""
from __future__ import annotations

import io
from array import array
from collections.abc import Callable

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject, NumberObject, StreamObject

from . import sinteticos
from .ferramentas_pdf import ErroPdf, _leitor, info_paginas, marcadores

MAX_PARTES = 200
MAX_VINCULOS = 20_000_000  # objetos usados por página, somados em todas as páginas (8 bytes cada)
MB = 1_000_000  # a menor das duas leituras de "MB": a parte cabe qualquer que seja a conta de quem recebe
_MARCA = "/AutosPDFPagina"
Cortar = Callable[[list[int]], list[bytes]]  # recebe "cortar depois destas páginas" e devolve todas as partes


def _exigir_partes(n: int) -> None:
    if n > MAX_PARTES:
        raise ErroPdf("partes_demais", f"A divisão criaria {n} arquivos; o máximo é {MAX_PARTES}. Use partes maiores.")


def faixas(cortes: list[int], n: int) -> list[tuple[int, int]]:
    """Cortes "depois da página" → (primeira, última) página de cada parte."""
    limites = [0, *cortes, n]
    return [(a + 1, b) for a, b in zip(limites, limites[1:])]


# ---------------------------------------------------------------------------- quantidade
def cortes_por_paginas(n: int, por_parte: int) -> list[int]:
    if por_parte >= n:
        raise ErroPdf("nada_a_dividir", f"O PDF tem só {n} página(s): já cabe em uma parte.")
    cortes = list(range(por_parte, n, por_parte))
    _exigir_partes(len(cortes) + 1)
    return cortes


def cortes_em_partes(n: int, partes: int) -> list[int]:
    if partes > n:
        raise ErroPdf("paginas_insuficientes", f"O PDF tem {n} página(s): não é possível formar {partes} partes.")
    menor, sobra = divmod(n, partes)
    return [menor * i + min(i, sobra) for i in range(1, partes)]


# ---------------------------------------------------------------------------- tamanho
def _medir(obj) -> tuple[int, list]:
    """Peso de um objeto, com os que estão dentro dele, e as referências que ele faz a outros."""
    peso, referencias, internos = 0, [], [obj]
    while internos:
        o = internos.pop()
        if isinstance(o, IndirectObject):
            referencias.append(o)
            continue
        peso += 12
        if isinstance(o, StreamObject):
            peso += len(o._data) + 60
        if isinstance(o, DictionaryObject):
            internos += [o.raw_get(k) for k in o if k not in ("/Parent", "/P")]
        elif isinstance(o, ArrayObject):
            internos += list(o)
    return peso, referencias


def _objetos_por_pagina(dados: bytes) -> tuple[list[array], dict[int, int]]:
    """Objetos que cada página usa (pelo número; a própria página é negativa) e o peso de cada um. Fontes e imagens
    repetidas contam uma vez por parte, como no arquivo cortado."""
    pesos: dict[int, int] = {}
    ligados: dict[int, list[int]] = {}  # referências de cada objeto, lidas uma vez só
    paginas, vinculos = [], 0

    def abrir(chave: int, obj) -> list[int]:
        pesos[chave], referencias = _medir(obj)
        numeros = []
        for ref in dict.fromkeys(referencias):
            alvo = ref.get_object()
            if not (isinstance(alvo, DictionaryObject) and alvo.get("/Type") in ("/Page", "/Pages", "/Catalog")):
                numeros.append(ref.idnum)
                objetos.setdefault(ref.idnum, alvo)
        return numeros

    try:
        objetos: dict = {}
        for numero, pagina in enumerate(_leitor(dados).pages):
            vistos = {-1 - numero}
            pilha = abrir(-1 - numero, pagina)
            vinculos += len(pilha)
            while pilha:
                chave = pilha.pop()
                if chave in vistos:
                    continue
                vistos.add(chave)
                if chave not in ligados:
                    ligados[chave] = abrir(chave, objetos[chave])
                vinculos += len(ligados[chave])
                if vinculos > MAX_VINCULOS:
                    raise ErroPdf("pdf_complexo", "As páginas deste PDF compartilham objetos demais para a divisão por tamanho. Divida por páginas.")
                pilha += ligados[chave]
            paginas.append(array("q", vistos))
    except ErroPdf:
        raise
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível medir as páginas deste PDF.") from None
    return paginas, pesos


def por_tamanho(dados: bytes, limite: int, cortar: Cortar) -> tuple[list[bytes], list[int], list[int]]:
    """Partes, cortes e os números das partes que passam do limite mesmo com uma página só. O tamanho de cada parte é
    medido depois do corte; a estimativa só serve para acertar em poucas tentativas."""
    if len(dados) <= limite:
        raise ErroPdf("nada_a_dividir", "O arquivo inteiro já cabe no tamanho pedido.")
    objetos, pesos = _objetos_por_pagina(dados)
    n = len(objetos)

    def estimar(a: int, b: int) -> int:
        return sum(pesos[k] for k in set().union(*objetos[a:b]))

    def juntar(a: int, b: int, alvo: float) -> list[int]:
        cortes, usados, soma, inicio = [], set(), 0, a
        for i in range(a, b):
            soma += sum(pesos[k] for k in objetos[i] if k not in usados)
            if i > inicio and soma > alvo:
                cortes.append(i)
                inicio, usados, soma = i, set(), sum(pesos[k] for k in objetos[i])
            usados.update(objetos[i])
        return cortes

    cortes = juntar(0, n, limite * 0.98) or [n // 2] if n > 1 else []
    while True:
        _exigir_partes(len(cortes) + 1)
        partes = cortar(cortes) if cortes else [dados]
        novos, acima = [], []
        for i, (parte, (a, b)) in enumerate(zip(partes, faixas(cortes, n)), 1):
            if len(parte) <= limite:
                continue
            if a == b:
                acima.append(i)
                continue
            alvo = limite * 0.98 * estimar(a - 1, b) / len(parte)  # corrige a estimativa pelo tamanho real
            novos += juntar(a - 1, b, alvo) or [(a - 1 + b) // 2]
        if not novos:
            return partes, cortes, acima
        cortes = sorted({*cortes, *novos})


# ---------------------------------------------------------------------------- capítulos
def capitulos(dados: bytes, nivel: int) -> tuple[list[int], list[str]]:
    """Cortes e título de cada parte, pelos marcadores até `nivel`. As páginas antes do primeiro viram "Início"."""
    n = info_paginas(dados)["paginas"]
    achados: list[tuple[int, str]] = []

    def percorrer(lista: list[dict], profundidade: int) -> None:
        for m in lista:
            if m["pagina"]:
                achados.append((m["pagina"], m["titulo"]))
            if profundidade < nivel:
                percorrer(m["filhos"], profundidade + 1)

    percorrer(marcadores(dados), 1)
    if not achados:
        raise ErroPdf("sem_marcadores", "Este PDF não tem marcadores que indiquem os capítulos. Crie-os em “Editar marcadores” ou divida por páginas.")
    inicio: dict[int, str] = {}
    for pagina, titulo in sorted(achados, key=lambda x: x[0]):
        inicio.setdefault(pagina, titulo)
    inicio.setdefault(1, "Início")
    if len(inicio) < 2:
        raise ErroPdf("nada_a_dividir", "Os marcadores indicam um único capítulo, que começa na primeira página.")
    _exigir_partes(len(inicio))
    ordem = sorted(p for p in inicio if p <= n)
    return [p - 1 for p in ordem[1:]], [inicio[p] for p in ordem]


# ---------------------------------------------------------------------------- folha separadora
# QR Code (versão 3, correção H). O texto é o endereço do site do fornecedor, porque o leitor do núcleo só aceita os dele:
# é só uma marca no papel, e nada aqui nem no núcleo abre esse endereço (docs/lacunas.md).
_QR = ("1fc2cc7f 10424841 1747775d 17444a5d 175c365d 104a5e41 1fd5557f 1c3000 67a36d0 2c9ff5 15c7746e d097921 1842aba7 72d9a6d "
       "1060cffb 52dbeda 4d6cd3b 88a9d24 13561954 a583ef b69e3ff 156f1b 1fd6e356 104b4510 17490dfe 1759161e 175ca125 1045c55a "
       "1fc79b6a").split()


def folha_separadora() -> bytes:
    p = sinteticos.Pagina().texto(72, 740, "Folha separadora", 30)
    for i, linha in enumerate(("Imprima esta folha e coloque uma cópia entre um documento e outro antes de digitalizar.",
                               "Depois, envie o lote ao AutosPDF e use “Dividir por folha separadora”.",
                               "Cada documento vira um arquivo, e estas folhas são retiradas.")):
        p.texto(72, 700 - 20 * i, linha, 12)
    lado, n = 10.0, len(_QR)
    x0, y0 = (595 - lado * n) / 2, 250.0
    for i, linha in enumerate(_QR):
        bits = f"{int(linha, 16):0{n}b}"
        for j, bit in enumerate(bits):
            if bit == "1":
                p.retangulos_depois.append((x0 + j * lado, y0 + (n - 1 - i) * lado, lado + 0.5, lado + 0.5, 0.0))
    return sinteticos.montar_pdf([p], "Folha separadora")


def marcar_paginas(dados: bytes) -> bytes:
    """Cópia de trabalho com o número de cada página e uma folha em branco na frente: o núcleo não retira a separadora
    da primeira página, e o número mostra depois o que foi para cada parte."""
    leitor = _leitor(dados)
    try:
        w = PdfWriter(clone_from=leitor)
        for i, p in enumerate(w.pages, 1):
            p[NameObject(_MARCA)] = NumberObject(i)
        w.insert_blank_page(595, 842, 0)
        b = io.BytesIO()
        w.write(b)
        return b.getvalue()
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível preparar as páginas deste PDF.") from None


def documentos_do_lote(partes: list[bytes], n: int) -> list[tuple[int, int]]:
    """(primeira, última) página de cada documento do lote, pelas marcas que voltaram do núcleo."""
    documentos = []
    for parte in partes:
        numeros = [int(p[_MARCA]) for p in _leitor(parte).pages if _MARCA in p]
        if numeros:
            if numeros != list(range(numeros[0], numeros[-1] + 1)):
                raise ErroPdf("conferencia_divergente", "A conferência encontrou páginas fora de ordem. O resultado foi descartado.")
            documentos.append((numeros[0], numeros[-1]))
    if not documentos:
        raise ErroPdf("sem_conteudo", "O arquivo só tem folhas separadoras.")
    if documentos == [(1, n)]:
        raise ErroPdf("sem_folha_separadora", "Nenhuma folha separadora foi reconhecida. Use a folha do AutosPDF, impressa inteira e sem dobras sobre o código.")
    return documentos


def cortes_dos_documentos(documentos: list[tuple[int, int]], n: int) -> list[int]:
    return sorted({p for a, b in documentos for p in (a - 1, b)} - {0, n})
