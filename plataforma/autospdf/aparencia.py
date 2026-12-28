"""Comparar a aparência das páginas de dois PDFs: pega o que o texto não mostra (carimbo, rubrica, foto, documento digitalizado).

O núcleo desenha as páginas dos dois em tons de cinza, poucas por vez, e aqui se comparam os pontos. Sem biblioteca de imagem na
plataforma, o PNG é lido com o zlib. A imagem comprimida de novo muda de leve, e isso não conta. Quando a página inteira sai do
lugar por menos de um ponto (o mesmo documento gerado por outro programa), só conta o que não existe nem perto do lugar.
Medido com páginas A4 a 100 pontos por polegada: perto de 0,1 s para o núcleo desenhar cada uma e, aqui, de 0,02 s (iguais) a 1 s
(tudo mudou) por par."""

from __future__ import annotations

import time
import zlib
from collections.abc import Callable, Iterator

DPI = 100
DPI_MINIMO = 10
MAX_PONTOS = 4_000_000          # pontos por página: uma planta A0 é desenhada com menos detalhe
MAX_PAGINAS = 500
MAX_SEGUNDOS = 1500             # no total; o que não couber fica de fora, e o relatório diz quantas
POR_VEZ = 8                     # páginas de cada arquivo por pedido ao núcleo
MAX_IMAGENS = 64 * 1024 * 1024
MAX_AREAS = 60                  # por página, no relatório
LADO = 8                        # a página é olhada em quadrados deste tamanho, em pontos da imagem
CLARO = 10                      # diferença de tom que conta quando o resto da página está igual. Com a página toda mexida, só se for quase o quadrado
#                                 inteiro para o mesmo lado (carimbo claro, marca d'água)
FORTE = 56                      # a que conta quando a página toda mudou de leve: uma digitalização comprimida de novo
VIZINHO = 90                    # página fora do lugar: quanto o tom pode sair do que há em volta no outro arquivo e ainda ser o mesmo traço
MINIMO_PONTOS = 3               # mancha menor que isto é resto do desenho
MINIMO_FORA_DO_LUGAR = 12


class ImagemInesperada(Exception):
    """O núcleo devolveu outra coisa no lugar do PNG em tons de cinza."""


def ler_png(png: bytes, maximo: int = MAX_PONTOS * 2) -> tuple[int, int, bytes]:
    """Largura, altura e um byte por ponto, de um PNG de 8 bits em tons de cinza."""
    if png[:8] != b"\x89PNG\r\n\x1a\n" or png[12:16] != b"IHDR":
        raise ImagemInesperada("não é PNG")
    largura, altura = int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
    if png[24:29] != b"\x08\x00\x00\x00\x00":
        raise ImagemInesperada("não é PNG de 8 bits em tons de cinza")
    if not largura or not altura or largura * altura > maximo:
        raise ImagemInesperada("medidas fora do limite")
    partes, i = [], 8
    while i + 12 <= len(png):
        n, tipo = int.from_bytes(png[i:i + 4], "big"), png[i + 4:i + 8]
        if tipo == b"IDAT":
            partes.append(png[i + 8:i + 8 + n])
        if tipo == b"IEND":
            break
        i += 12 + n
    total = (largura + 1) * altura
    try:
        cru = zlib.decompressobj().decompress(b"".join(partes), total)
    except zlib.error:
        raise ImagemInesperada("dados corrompidos") from None
    if len(cru) != total:
        raise ImagemInesperada("dados incompletos")
    linhas, anterior = [], bytes(largura)
    for y in range(altura):
        filtro, linha = cru[y * (largura + 1)], cru[y * (largura + 1) + 1:(y + 1) * (largura + 1)]
        if filtro:
            linha = _sem_filtro(filtro, linha, anterior)
        linhas.append(linha)
        anterior = linha
    return largura, altura, b"".join(linhas)


def _sem_filtro(filtro: int, linha: bytes, acima: bytes) -> bytes:
    """O núcleo de hoje não filtra as linhas; outro modo de gravar o PNG custaria tempo, não erro."""
    saida = bytearray(linha)
    esq = diag = 0
    for x, cima in enumerate(acima):
        if filtro == 1:
            base = esq
        elif filtro == 2:
            base = cima
        elif filtro == 3:
            base = (esq + cima) // 2
        elif filtro == 4:
            p = esq + cima - diag
            pa, pb, pc = abs(p - esq), abs(p - cima), abs(p - diag)
            base = esq if pa <= pb and pa <= pc else cima if pb <= pc else diag
        else:
            raise ImagemInesperada("filtro desconhecido")
        esq = saida[x] = (saida[x] + base) & 255
        diag = cima
    return bytes(saida)


def _saiu_do_lugar(tom: int, outra: bytes, i: int, x: int, largura: int) -> bool:
    """O tom não existe nem perto deste ponto na outra imagem. Um traço meio ponto para o lado tem o mesmo tom no vizinho."""
    a, b = (1 if x else 0), (2 if x < largura - 1 else 1)
    volta = outra[max(0, i - a):i + b] + outra[i - largura - a:i - largura + b] * (i >= largura) + outra[i + largura - a:i + largura + b]
    return not min(volta) - VIZINHO <= tom <= max(volta) + VIZINHO


def diferencas(a: tuple[int, int, bytes], b: tuple[int, int, bytes]) -> tuple[float, list[tuple[int, int, int, int]], bool]:
    """A parte da página que mudou (0 a 1), os retângulos (x0, y0, x1, y1), em pontos da imagem, e se a página inteira saiu do lugar por
    menos de um ponto: aí só conta o que não existe nem perto, e uma troca miúda pode escapar. As duas têm a mesma medida."""
    largura, altura, pa = a
    pb = b[2]
    if pa == pb:
        return 0.0, [], False
    fracos, fortes, claros = _marcar(pa, pb, largura, altura)
    fora_do_lugar, minimo = False, MINIMO_PONTOS
    tinta = _com_tinta(pa, largura, altura) if len(fracos) > 20 else set()
    if 2 * len(fracos.keys() & tinta) <= len(tinta):   # só um pedaço do que havia mudou: ali, qualquer diferença é de verdade
        fortes = _sem_grao(fracos, fortes, largura * altura // LADO ** 2)
    elif 2 * len(fortes.keys() & tinta) > len(tinta):
        # A mesma página deslocada, ou outra página? Uma faixa em cada quatro basta para saber: olhar em volta de cada ponto é caro.
        amostra = [y for y in range(altura) if y // LADO % 4 == 0]
        _, ainda, _ = _marcar(pa, pb, largura, altura, amostra, tolerar=True)
        if fora_do_lugar := 2 * len(ainda.keys() & tinta) < sum(1 for q in fortes.keys() & tinta if q[1] % 4 == 0):
            _, fortes, claros = _marcar(pa, pb, largura, altura, tolerar=True)
            minimo = MINIMO_FORA_DO_LUGAR
    mudou, areas = 0, []
    for grupo in _grupos(set(fortes) | claros):
        if sum(fortes.get(q, 0) for q in grupo) < minimo and len(claros & grupo) < 2:
            continue
        mudou += len(grupo)
        xs, ys = [q[0] for q in grupo], [q[1] for q in grupo]
        areas.append((min(xs) * LADO, min(ys) * LADO, min(largura, (max(xs) + 1) * LADO), min(altura, (max(ys) + 1) * LADO)))
    return mudou / (-(-largura // LADO) * -(-altura // LADO)), sorted(areas, key=lambda r: (r[1], r[0])), fora_do_lugar


def _sem_grao(fracos: dict, fortes: dict, quadrados: int) -> dict:
    """Um ou dois pontos mexidos de leve em quadrados espalhados pela página são o grão da digitalização. Aí só conta o quadrado com ponto que
    mudou bastante, ou com uma linha inteira mexida."""
    soltos = sum(1 for q, n in fracos.items() if n <= 2 and q not in fortes)
    if 2 * soltos <= len(fracos) or 100 * soltos <= quadrados:
        return fracos
    return {q: n for q, n in fracos.items() if n >= LADO or q in fortes}


def _marcar(pa: bytes, pb: bytes, largura: int, altura: int, linhas=None, *, tolerar: bool = False) -> tuple[dict, dict, set]:
    """Os quadrados com algum ponto que mudou e quantos são, os com ponto que mudou bastante, e os que mudaram quase inteiros."""
    fortes: dict[tuple[int, int], int] = {}
    mais: dict[tuple[int, int], int] = {}
    menos: dict[tuple[int, int], int] = {}
    for y in linhas or range(altura):
        ini = y * largura
        la, lb = pa[ini:ini + largura], pb[ini:ini + largura]
        if la == lb:
            continue
        for x0 in range(0, largura, LADO):
            qa, qb = la[x0:x0 + LADO], lb[x0:x0 + LADO]
            if qa == qb:
                continue
            onde = (x0 // LADO, y // LADO)
            for x, (va, vb) in enumerate(zip(qa, qb), x0):
                d = va - vb
                if d > CLARO:
                    mais[onde] = mais.get(onde, 0) + 1
                elif d < -CLARO:
                    menos[onde] = menos.get(onde, 0) + 1
                else:
                    continue
                if (d > FORTE or d < -FORTE) and (not tolerar or _saiu_do_lugar(va, pb, ini + x, x, largura) or _saiu_do_lugar(vb, pa, ini + x, x, largura)):
                    fortes[onde] = fortes.get(onde, 0) + 1
    quase_todo = LADO * LADO * 0.6
    fracos = {q: mais.get(q, 0) + menos.get(q, 0) for q in mais.keys() | menos.keys()}
    return fracos, fortes, {q for lado in (mais, menos) for q, n in lado.items() if n >= quase_todo}


def _com_tinta(pontos: bytes, largura: int, altura: int) -> set[tuple[int, int]]:
    """Os quadrados que têm algum desenho."""
    saida = set()
    for y in range(0, altura, LADO):
        linhas = [pontos[k * largura:(k + 1) * largura] for k in range(y, min(altura, y + LADO))]
        for x in range(0, largura, LADO):
            quadrado = b"".join(linha[x:x + LADO] for linha in linhas)
            if max(quadrado) - min(quadrado) > FORTE:
                saida.add((x // LADO, y // LADO))
    return saida


def _grupos(quadrados: set[tuple[int, int]]) -> Iterator[set[tuple[int, int]]]:
    """Junta os quadrados próximos: uma palavra ou uma assinatura é um lugar só, e não vinte."""
    while quadrados:
        fila = [quadrados.pop()]
        grupo = set(fila)
        while fila:
            x, y = fila.pop()
            perto = {(x + dx, y + dy) for dy in (-2, -1, 0, 1, 2) for dx in (-3, -2, -1, 0, 1, 2, 3)} & quadrados
            quadrados -= perto
            grupo |= perto
            fila += perto
        yield grupo


def dpi_da_pagina(tamanho) -> int:
    largura, altura = max(1.0, tamanho[0]), max(1.0, tamanho[1])
    return max(DPI_MINIMO, min(DPI, int(72 * (MAX_PONTOS / (largura * altura)) ** 0.5)))


def _blocos(numeros: list[int]) -> list[tuple[int, int]]:
    """Páginas seguidas viram um pedido só."""
    saida: list[tuple[int, int]] = []
    for n in numeros:
        if saida and n == saida[-1][1] + 1:
            saida[-1] = (saida[-1][0], n)
        else:
            saida.append((n, n))
    return saida


def comparar(pares: list[tuple[int | None, int | None]], tamanhos_a: list, tamanhos_b: list,
             desenhar: Callable[[int, int, int, int], list[bytes]], avancar: Callable[[int, int], None] = lambda feitas, total: None) -> dict:
    """`pares`: as páginas de cada arquivo, contadas de 1; None onde ela só existe no outro. `desenhar(arquivo, inicio, fim, dpi)`
    devolve os PNG, com o arquivo 0 ou 1. O relatório tem a forma do da comparação de texto, com `areas` (em pontos do PDF, a partir
    do canto superior esquerdo da página exibida) e `parte` no lugar dos trechos."""
    fim = time.monotonic() + MAX_SEGUNDOS
    todos, pares = pares, pares[:MAX_PAGINAS]
    paginas: list[dict] = []
    i = 0
    while i < len(pares) and time.monotonic() < fim:
        dpi = _dpi_do_par(pares[i], tamanhos_a, tamanhos_b)
        bloco = [pares[i]]
        while len(bloco) < POR_VEZ and i + len(bloco) < len(pares) and _dpi_do_par(pares[i + len(bloco)], tamanhos_a, tamanhos_b) == dpi:
            bloco.append(pares[i + len(bloco)])
        juntos = [(a, b) for a, b in bloco if a and b and _mesma_medida(tamanhos_a[a - 1], tamanhos_b[b - 1])]
        imagens = [{n: png for de, ate in _blocos([par[lado] for par in juntos]) for n, png in zip(range(de, ate + 1), desenhar(lado, de, ate, dpi), strict=True)}
                   for lado in (0, 1)]
        for a, b in bloco:
            paginas.append(_pagina(a, b, tamanhos_a, tamanhos_b, imagens, dpi))
        i += len(bloco)
        avancar(i, len(pares))
    resumo = {"modo": "aparencia", "paginas_a": len(tamanhos_a), "paginas_b": len(tamanhos_b),
              "iguais": sum(1 for p in paginas if p["estado"] == "igual"), "alteradas": sum(1 for p in paginas if p["estado"] != "igual")}
    avisos = []
    if deslocadas := sum(1 for p in paginas if p.get("fora_do_lugar")):
        avisos.append(f"Em {deslocadas} página(s) o conteúdo inteiro saiu um pouco do lugar: ali, uma troca pequena, como a de um número, pode "
                      "escapar. Compare também o texto.")
    if faltam := len(todos) - len(paginas):
        resumo["nao_comparadas"] = faltam
        avisos.append(f"As {len(paginas)} primeiras páginas foram comparadas; {faltam} ficaram de fora, pelo limite de páginas e de tempo. "
                           "Para ver o resto, extraia essas páginas dos dois arquivos e compare de novo.")
    if avisos:
        resumo["aviso"] = " ".join(avisos)
    return {"modo": "aparencia", "resumo": resumo, "paginas": paginas}


def _dpi_do_par(par, tamanhos_a: list, tamanhos_b: list) -> int:
    return min(dpi_da_pagina(t[n - 1]) for n, t in zip(par, (tamanhos_a, tamanhos_b)) if n)


def _mesma_medida(a, b) -> bool:
    return abs(a[0] - b[0]) <= 1 and abs(a[1] - b[1]) <= 1


def _pagina(a: int | None, b: int | None, tamanhos_a: list, tamanhos_b: list, imagens: list[dict[int, bytes]], dpi: int) -> dict:
    base = {"pagina": b or a, "pagina_a": a, "pagina_b": b}
    if not a or not b:
        return {**base, "estado": "somente_a" if a else "somente_b", "areas": []}
    ta, tb = tamanhos_a[a - 1], tamanhos_b[b - 1]
    if not _mesma_medida(ta, tb):
        return {**base, "estado": "alterada", "areas": [], "tamanhos": [ta, tb]}
    ia, ib = ler_png(imagens[0].pop(a)), ler_png(imagens[1].pop(b))
    if ia[:2] != ib[:2]:   # um ponto a mais no arredondamento da medida
        largura, altura = min(ia[0], ib[0]), min(ia[1], ib[1])
        ia, ib = (_aparar(x, largura, altura) for x in (ia, ib))
    parte, areas, fora_do_lugar = diferencas(ia, ib)
    if fora_do_lugar:
        base["fora_do_lugar"] = True
    if not areas:
        return {**base, "estado": "igual", "areas": []}
    pt = 72 / dpi
    pagina = {**base, "estado": "alterada", "parte": round(parte, 4)}
    if len(areas) > MAX_AREAS:   # ficam as maiores, na ordem da leitura
        maiores = set(sorted(areas, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]), reverse=True)[:MAX_AREAS])
        pagina["areas_a_mais"] = len(areas) - len(maiores)
        areas = [r for r in areas if r in maiores]
    return {**pagina, "areas": [[round(v * pt, 1) for v in r] for r in areas]}


def _aparar(imagem: tuple[int, int, bytes], largura: int, altura: int) -> tuple[int, int, bytes]:
    n, _, pontos = imagem
    return largura, altura, b"".join(pontos[y * n:y * n + largura] for y in range(altura))
