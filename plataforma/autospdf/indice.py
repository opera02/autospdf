"""Página de índice do “Unir PDFs”: o nome de cada arquivo e a página em que ele começa. Ela entra com a união já pronta: do primeiro
arquivo o núcleo mantém também o que fica fora das páginas (anexos, idioma, camadas, destinos dos links), e o primeiro não pode ser o índice."""
from __future__ import annotations

import io
import re
import unicodedata

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject

from . import sinteticos
from .ferramentas_pdf import ErroPdf

_LARGURA_NOME = 440   # pontos; o resto da folha A4 é a coluna das páginas
_DIREITA, _ESQUERDA, _TOPO, _FIM = 539, 56, 750, 60
_TAMANHO, _LINHA, _ENTRE = 11, 15, 7
_PEDACOS = re.compile(r"[^ _.\-]*[ _.\-]|[^ _.\-]+")   # quebra depois de espaço, sublinhado, ponto ou hífen


def _escrevivel(texto: str) -> tuple[str, bool]:
    """O texto com o que a fonte do índice (Helvetica, WinAnsi) escreve, e se algo precisou ser trocado."""
    saida, trocado = [], False
    for c in unicodedata.normalize("NFC", texto):
        for tentativa in (c, "".join(x for x in unicodedata.normalize("NFKD", c) if not unicodedata.combining(x)), "?"):
            try:
                if tentativa and tentativa.isprintable():
                    tentativa.encode("cp1252")
                    break
            except UnicodeError:
                pass
        saida.append(tentativa)
        trocado = trocado or tentativa != c
    return "".join(saida), trocado


def _largura(texto: str) -> float:
    """Largura em pontos, por cima: melhor quebrar a linha cedo que sair da folha."""
    return _TAMANHO * sum(0.95 if c in "mwMW@%&" else 0.35 if c in "ijlI.,;:'|!()[]ftr/\\- " else 0.78 if c.isupper() else 0.56 for c in texto)


def _linhas(nome: str) -> list[str]:
    linhas, atual = [], ""
    for pedaco in _PEDACOS.findall(nome):
        if atual and _largura(atual + pedaco) > _LARGURA_NOME:
            linhas.append(atual)
            atual = ""
        for c in pedaco:   # um pedaço maior que a linha é cortado onde couber
            if atual and _largura(atual + c) > _LARGURA_NOME:
                linhas.append(atual)
                atual = ""
            atual += c
    return [x.strip() for x in [*linhas, atual] if x.strip()] or ["?"]


def montar(arquivos: list[tuple[str, int]]) -> tuple[bytes, int, bool]:
    """(PDF do índice, número de páginas dele, se algum caractere foi trocado). `arquivos`: (nome, número de páginas), na ordem da união."""
    trocado, folhas, y = False, [[]], _TOPO
    for i, (nome, _) in enumerate(arquivos):
        nome, mudou = _escrevivel(nome)
        trocado = trocado or mudou
        linhas = _linhas(nome)
        if folhas[-1] and y - _LINHA * (len(linhas) - 1) < _FIM:
            folhas.append([])
            y = _TOPO
        folhas[-1].append((i, y, linhas))
        y -= _LINHA * len(linhas) + _ENTRE
    comeca, atual = [], len(folhas) + 1   # o número de folhas não depende dos números de página: a coluna deles é fixa
    for _, n in arquivos:
        comeca.append(atual)
        atual += n
    paginas = []
    for entradas in folhas:
        p = sinteticos.Pagina().texto(_ESQUERDA, 790, "Índice", 18).texto(_DIREITA - 38, 768, "Página", 10)
        for i, y, linhas in entradas:
            for j, linha in enumerate(linhas):
                p.texto(_ESQUERDA, y - _LINHA * j, linha, _TAMANHO)
            numero = str(comeca[i])
            p.texto(_DIREITA - 0.556 * _TAMANHO * len(numero), y, numero, _TAMANHO)   # algarismos da Helvetica: 556 cada
        paginas.append(p)
    return sinteticos.montar_pdf(paginas, "Índice"), len(paginas), trocado


def por_no_comeco(uniao: bytes, folhas: bytes, marcador: bool) -> bytes:
    """A união com as folhas do índice na frente; `marcador`: com um que leva a elas."""
    try:
        w = PdfWriter(clone_from=PdfReader(io.BytesIO(uniao)))
        _apontar_para_as_paginas(w)
        novas = PdfReader(io.BytesIO(folhas)).pages
        for i, p in enumerate(novas):
            w.insert_page(p, i)
        raiz = w.root_object
        if rotulos := _rotulos(raiz.get("/PageLabels")):
            decimal = DictionaryObject({NameObject("/S"): NameObject("/D")})
            pares = [(0, decimal)] + [(n + len(novas), r) for n, r in rotulos]
            raiz[NameObject("/PageLabels")] = DictionaryObject({NameObject("/Nums"): ArrayObject([x for n, r in pares for x in (NumberObject(n), r)])})
        abertura = raiz.get("/OpenAction")
        abertura = abertura.get_object() if abertura is not None else None
        if isinstance(abertura, ArrayObject) or (isinstance(abertura, DictionaryObject) and abertura.get("/S") == "/GoTo"):
            del raiz["/OpenAction"]   # o primeiro arquivo mandava abrir numa página dele
        if marcador:
            primeiro = raiz["/Outlines"].get_object().get("/First") if "/Outlines" in raiz else None
            w.add_outline_item("Índice", 0, before=primeiro.get_object() if primeiro is not None else None)
        saida = io.BytesIO()
        w.write(saida)
    except Exception:
        raise ErroPdf("indice_impossivel", "Não foi possível pôr a página de índice nesta união. Desmarque essa opção e una de novo.") from None
    return saida.getvalue()


def _apontar_para_as_paginas(w: PdfWriter) -> None:
    """O núcleo escreve nos marcadores o número da página. Com folhas novas na frente ele mudaria de sentido: passa a ser a própria página."""
    vistos, pilha = set(), [w.root_object.get("/Outlines")]
    while pilha:
        item = pilha.pop()
        item = item.get_object() if item is not None else None
        if not isinstance(item, DictionaryObject) or id(item) in vistos:
            continue
        vistos.add(id(item))
        acao = item.get("/A")
        acao = acao.get_object() if acao is not None else None
        for dono, chave in ((item, "/Dest"), (acao, "/D")):
            destino = dono.get(chave) if isinstance(dono, DictionaryObject) and (dono is item or dono.get("/S") == "/GoTo") else None
            destino = destino.get_object() if destino is not None else None
            if isinstance(destino, ArrayObject) and destino and isinstance(destino[0], int) and 0 <= destino[0] < len(w.pages):
                destino[0] = w.pages[destino[0]].indirect_reference
        pilha += [item.get("/First"), item.get("/Next")]


def _rotulos(arvore) -> list[tuple[int, DictionaryObject]]:
    """(página, a partir de 0, rótulo) de cada trecho, com a árvore de números já aberta."""
    saida, pilha, nos = [], [arvore], 0
    while pilha and nos < 10_000:
        no = pilha.pop()
        no = no.get_object() if no is not None else None
        nos += 1
        if not isinstance(no, DictionaryObject):
            continue
        filhos, pares = (no[k].get_object() if k in no else ArrayObject() for k in ("/Kids", "/Nums"))
        pilha += reversed(filhos)
        saida += [(int(pares[i].get_object()), pares[i + 1].get_object()) for i in range(0, len(pares) - 1, 2)]
    return sorted(saida, key=lambda x: x[0])
