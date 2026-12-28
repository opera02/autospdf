"""A assinatura visual e o carimbo da assinatura digital no lugar certo da página como ela aparece na tela.

O núcleo põe a mesma imagem em todas as páginas, mas grava uma cópia dela em cada uma e conta a posição sem olhar o giro nem o
corte da página. Aqui ele só prepara a imagem, uma vez, e ela entra em cada página pedida, na medida de cada página.

As medidas contam do canto inferior esquerdo da página exibida (girada e cortada), como na prévia do visualizador."""

from __future__ import annotations

import io
import re

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, StreamObject

from . import ferramentas_pdf
from .ferramentas_pdf import ErroPdf

Matriz = tuple[float, float, float, float, float, float]

MARGEM = 36.0
_NUMERO = rb"(-?\d+\.\d{3})"
_DESENHO = re.compile(rb"\nq " + rb" ".join([_NUMERO] * 6) + rb" cm (/AutosPDFRubrica\d*) Do Q\s*$")


def folha_da_imagem(largura: int, altura: int) -> bytes:
    """Página do tamanho da imagem, para o núcleo carimbar uma vez só."""
    w, b = PdfWriter(), io.BytesIO()
    w.add_blank_page(largura, altura)
    w.write(b)
    return b.getvalue()


def recorte_vazio(pagina) -> bool:
    """O recorte (CropBox) não alcança a folha. Os leitores então a mostram inteira, e é nela que o lugar é contado."""
    try:
        (ax, ay, bx, by), (cx, cy, dx, dy) = (ferramentas_pdf._cantos([v.get_object() for v in pagina[n]]) for n in ("/MediaBox", "/CropBox"))
    except Exception:  # noqa: BLE001 — sem recorte, ou com medidas que não são números
        return False
    return max(ax, cx) >= min(bx, dx) or max(ay, cy) >= min(by, dy)


def aviso_do_recorte(paginas: list[int]) -> str:
    onde = f"da página {paginas[0]} não alcança" if len(paginas) == 1 else f"das páginas {por_extenso(paginas)} não alcança"
    return f"O recorte guardado no arquivo {onde} a folha, e o lugar foi contado na folha inteira. Abra o resultado e confira."


def medidas(pagina, numero: int) -> tuple[int, float, float, float, float]:
    """Giro e parte visível (x0, y0, largura, altura) da página, sem giro. O recorte que não alcança a folha não conta."""
    folha = DictionaryObject({NameObject("/MediaBox"): pagina["/MediaBox"]}) if recorte_vazio(pagina) else pagina
    try:
        ferramentas_pdf._exigir_medidas_claras(folha, numero)
    except ErroPdf:
        raise ErroPdf("medidas_invalidas", f"As medidas da página {numero} são inválidas e a assinatura poderia cair fora do lugar. Recrie o PDF "
                                           "(por exemplo, imprimindo em PDF) e tente de novo.") from None
    return ferramentas_pdf._rotacao(pagina), *ferramentas_pdf._caixa(pagina)


def exibida(m: tuple[int, float, float, float, float]) -> tuple[float, float]:
    giro, _, _, largura, altura = m
    return (altura, largura) if giro in (90, 270) else (largura, altura)


def ponto(m: tuple[int, float, float, float, float], x: float, y: float) -> tuple[float, float]:
    """Do ponto da página exibida para o da página sem giro, que é como o PDF conta."""
    giro, x0, y0, largura, altura = m
    if giro == 90:
        return x0 + largura - y, y0 + x
    if giro == 180:
        return x0 + largura - x, y0 + altura - y
    if giro == 270:
        return x0 + y, y0 + altura - x
    return x0 + x, y0 + y


def retangulo(m: tuple[int, float, float, float, float], x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
    """(esquerda, base, largura, altura) na página sem giro."""
    (ax, ay), (bx, by) = ponto(m, x, y), ponto(m, x + w, y + h)
    return min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay)


def canto(largura: float, altura: float, w: float, h: float, posicao: str) -> tuple[float, float]:
    return (MARGEM if posicao.endswith("esquerdo") else largura - MARGEM - w,
            MARGEM if posicao.startswith("inferior") else altura - MARGEM - h)


def lugar(m: tuple[int, float, float, float, float], proporcao: float, *, posicao: str, altura: float, x: float | None = None,
          y: float | None = None) -> tuple[float, float, float, float]:
    """(x, y, largura, altura) da imagem na página exibida. A largura segue a proporção da imagem, o que não cabe diminui e nada sai da folha."""
    lp, ap = exibida(m)
    livre_l, livre_a = (d - 2 * MARGEM if d >= 3 * MARGEM else d for d in (lp, ap))   # na etiqueta, a margem tomaria o lugar da rubrica
    h = min(altura, livre_a, livre_l / proporcao)
    w = h * proporcao
    if posicao != "personalizada":
        x, y = canto(lp, ap, w, h, posicao)
    elif x is None or y is None:
        raise ErroPdf("posicao_incompleta", "Informe as duas coordenadas (x e y) para a posição personalizada.")
    return max(0.0, min(float(x), lp - w)), max(0.0, min(float(y), ap - h)), w, h


def _matriz(m, onde: tuple[float, float, float, float]) -> Matriz:
    x, y, w, h = onde
    (ox, oy), (dx, dy), (sx, sy) = ponto(m, x, y), ponto(m, x + w, y), ponto(m, x, y + h)
    return dx - ox, dy - oy, sx - ox, sy - oy, ox, oy


def _vezes(a: Matriz, b: Matriz) -> Matriz:
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3], a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


# Os textos, os comentários e as imagens embutidas são pulados: dentro deles, um “q” é só uma letra
_PECA = re.compile(rb"\((?:[^()\\]++|\\.)*+\)|\(|%[^\r\n]*+|(?<![^\s\0()<>\[\]{}])(?:[qQ]|BI)(?![^\s\0()<>\[\]{}/%])", re.S)
_PARENTESES = re.compile(rb"\\.|[()]", re.S)
_DADOS, _FIM_DOS_DADOS = re.compile(rb"[\s\0>\])]ID[\s\0]"), re.compile(rb"[\s\0]EI(?=[\s\0](?:[\s\x20-\x7e]{8}|[\s\x20-\x7e]{0,7}\Z)|\Z)")


def niveis(conteudo: bytes) -> tuple[int, int]:
    """(menor nível, nível no fim) dos `q` e `Q` da página. (0, 0) é a que fecha tudo o que abre: nas outras, o que se desenha depois herda a
    escala e a cor que ela deixou, ou perde as que se guardaram antes dela."""
    nivel = menor = i = 0
    while peca := _PECA.search(conteudo, i):
        i = peca.end()
        if peca[0] == b"q":
            nivel += 1
        elif peca[0] == b"Q":
            nivel -= 1
            menor = min(menor, nivel)
        elif peca[0] == b"(":   # texto com parênteses dentro
            fundo = 1
            for p in _PARENTESES.finditer(conteudo, i):
                fundo += {b"(": 1, b")": -1}.get(p[0], 0)
                i = p.end()
                if not fundo:
                    break
            else:
                break
        elif peca[0] == b"BI" and (dados := _DADOS.search(conteudo, i)):
            fim = _FIM_DOS_DADOS.search(conteudo, dados.end())
            i = fim.end() if fim else len(conteudo)
    return menor, nivel


def fechar(dados: bytes) -> bytes:
    """O mesmo PDF com os `q` e `Q` que faltam nas páginas: sem isso, o carimbo e o número saem na escala que a página deixou aberta. O arquivo protegido
    fica como está, porque gravá-lo aqui tiraria a proteção."""
    try:
        leitor = ferramentas_pdf._leitor(dados)
        if leitor.is_encrypted:
            return dados
        faltam = {}
        for i, pagina in enumerate(leitor.pages):
            conta = niveis(_bytes_da_pagina(pagina))
            ferramentas_pdf._largar(ferramentas_pdf._conteudos(pagina))
            if conta != (0, 0):
                faltam[i] = conta
        if not faltam:
            return dados
        w, saida = PdfWriter(clone_from=leitor), io.BytesIO()
        for i, (menor, fim) in faltam.items():
            pagina = w.pages[i]
            pagina[NameObject("/Contents")] = ArrayObject([_fluxo(w, b" ".join([b"q"] * (1 - menor)) + b"\n"), *_partes(pagina),
                                                           _fluxo(w, b"\n" + b" ".join([b"Q"] * (1 - menor + fim)))])
        w.write(saida)
        return saida.getvalue()
    except Exception:  # noqa: BLE001 — o motor pode abrir o que o pypdf não lê
        return dados


def _partes(pagina) -> list:
    atual = pagina.raw_get("/Contents") if "/Contents" in pagina else None
    lista = atual.get_object() if atual is not None else None
    return list(lista) if isinstance(lista, ArrayObject) else [atual] if isinstance(lista, StreamObject) else []


def _exigir_paginas(paginas: list[int], total: int) -> None:
    fora = next((n for n in paginas if not 1 <= n <= total), None)
    if fora is not None:
        raise ErroPdf("pagina_inexistente", f"O documento tem {total} página(s); a página {fora} não existe.")


def _imagem_pronta(folha: bytes):
    """A imagem que o núcleo pôs na folha de preparo, já com a transparência dela."""
    recursos = PdfReader(io.BytesIO(folha)).pages[0].get("/Resources")
    desenhos = recursos.get_object().get("/XObject") if recursos is not None else None
    for nome in desenhos.get_object() if desenhos is not None else ():
        if desenhos.get_object()[nome].get("/Subtype") == "/Image":
            return desenhos.get_object()[nome].get_object()
    raise ErroPdf("imagem_invalida", "A imagem da assinatura não pôde ser preparada.")


def _fluxo(w: PdfWriter, conteudo: bytes):
    f = StreamObject()
    f.set_data(conteudo)
    return w._add_object(f)


def aplicar(dados: bytes, folha: bytes, proporcao: float, paginas: list[int], **onde) -> bytes:
    """`folha`: o PDF de uma página em que o núcleo pôs a imagem. `onde`: posicao, altura, x e y (ver `lugar`)."""
    leitor = ferramentas_pdf._leitor(dados)
    _exigir_paginas(paginas, len(leitor.pages))
    try:
        w = PdfWriter(clone_from=leitor)
        imagem = w._add_object(_imagem_pronta(folha).clone(w))
        aberturas: dict[int, object] = {}
        for n in paginas:
            pagina = w.pages[n - 1]
            m = medidas(pagina, n)
            menor, fim = niveis(_bytes_da_pagina(pagina))
            abertos = 1 - menor   # a página que fecha demais fecharia também o nosso, e a rubrica herdaria a escala dela
            if abertos not in aberturas:
                aberturas[abertos] = _fluxo(w, b"\n".join([b"q"] * abertos))
            recursos = _copia(pagina.get("/Resources"))   # as páginas podem dividir os mesmos recursos, e as outras não ganham nada
            desenhos = _copia(recursos.get("/XObject"))
            nome, i = "/AutosPDFRubrica", 1
            while nome in desenhos:
                nome, i = f"/AutosPDFRubrica{i}", i + 1
            desenhos[NameObject(nome)] = imagem
            recursos[NameObject("/XObject")] = desenhos
            matriz = " ".join(f"{v:.3f}" for v in _matriz(m, lugar(m, proporcao, **onde)))
            partes = _partes(pagina)
            pagina[NameObject("/Resources")] = recursos
            fecha = " ".join(["Q"] * (abertos + fim))
            pagina[NameObject("/Contents")] = ArrayObject([aberturas[abertos], *partes, _fluxo(w, f"\n{fecha}\nq {matriz} cm {nome} Do Q".encode("ascii"))])
        saida = io.BytesIO()
        w.write(saida)
    except ErroPdf:
        raise
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível pôr a assinatura nas páginas deste PDF.") from None
    return saida.getvalue()


def _copia(d) -> DictionaryObject:
    d = d.get_object() if d is not None else None
    return DictionaryObject({NameObject(k): d.raw_get(k) for k in d}) if isinstance(d, DictionaryObject) else DictionaryObject()


def _bytes_da_pagina(pagina) -> bytes:
    c = pagina.get_contents()
    return c.get_data() if c is not None else b""   # sem o "is not None", um conteúdo lido conta como vazio: ele é um dicionário sem chaves


def _em_vigor(pagina) -> Matriz:
    """A transformação que vale no último desenho da página, com o que o conteúdo dela deixou aberto."""
    atual = ultima = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    pilha: list[Matriz] = []
    for operandos, operador in pagina.get_contents().operations:
        if operador == b"q":
            pilha.append(atual)
        elif operador == b"Q":
            atual = pilha.pop() if pilha else atual
        elif operador == b"cm":
            atual = _vezes(tuple(float(v) for v in operandos), atual)
        elif operador == b"Do":
            ultima = atual
    return ultima


def conferir(antes: bytes, depois: bytes, proporcao: float, paginas: list[int], **onde) -> dict:
    """Cada página pedida guarda o conteúdo que tinha e ganha a imagem no lugar pedido; as outras ficam como estavam."""
    def divergente(motivo: str) -> dict:
        return {"estado": "divergente", "motivo": motivo}
    try:
        a, d = PdfReader(io.BytesIO(antes)), PdfReader(io.BytesIO(depois))
        if len(a.pages) != len(d.pages):
            return divergente("o número de páginas mudou.")
        pedidas = set(paginas)
        for n, (pa, pd) in enumerate(zip(a.pages, d.pages), 1):
            ca, cd = _bytes_da_pagina(pa), _bytes_da_pagina(pd)
            if n not in pedidas:
                if ca != cd:
                    return divergente(f"a página {n} também foi alterada.")
                continue
            m = medidas(pa, n)
            achado = _DESENHO.search(cd[-400:])
            if not achado or pd["/Resources"]["/XObject"][achado[7].decode("ascii")].get("/Subtype") != "/Image":
                return divergente(f"a imagem não apareceu na página {n}.")
            if ca not in cd:
                return divergente(f"o conteúdo da página {n} mudou.")
            # a página que deixou algo aberto tem a conta toda refeita: o que está escrito no fim não diz onde a imagem aparece
            achada = [float(v) for v in achado.groups()[:6]] if niveis(ca) == (0, 0) else _em_vigor(pd)
            if any(abs(v - e) > 0.01 for v, e in zip(achada, _matriz(m, lugar(m, proporcao, **onde)))):
                return divergente(f"a imagem da página {n} saiu do lugar pedido.")
    except Exception:
        return divergente("o resultado não pôde ser lido pelo conferente independente.")
    return {"estado": "conferida", "leitor": "pypdf", "paginas": len(d.pages)}


def por_extenso(paginas: list[int]) -> str:
    """[1, 2, 3, 7] vira "1-3, 7"."""
    trechos: list[list[int]] = []
    for n in sorted(set(paginas)):
        if trechos and trechos[-1][1] == n - 1:
            trechos[-1][1] = n
        else:
            trechos.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in trechos)
