"""Preparo e recorte de páginas, com pypdf.

O núcleo redesenha cada página como um formulário e ignora /Rotate, CropBox e anotações (medido em 2026-12-20: páginas
giradas saem esticadas; carimbos e campos preenchidos somem). Por isso as páginas são "fixadas" aqui antes de ir ao
núcleo. O recorte é próprio porque o do núcleo perde links e rotação.
"""
from __future__ import annotations

import io

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, RectangleObject, StreamObject

from .ferramentas_pdf import ErroPdf, _caixa, _leitor, _para_pagina_sem_rotacao, _rotacao, info_paginas

MAX_ALTURA_PAGINA = 14_400  # em pontos; leitores comuns não abrem páginas maiores
MAX_ANOTACOES = 300_000  # anotações somadas de todas as páginas ao fixá-las; a mesma anotação conta em cada página
MAX_CONTEUDO = 300 * 1024 * 1024  # conteúdo descomprimido das folhas de sobreposição, somado
MAX_COPIAS = 5_000_000  # itens de recursos e de conteúdo copiados para as páginas, somados
_OCULTA = 2 | 32  # sinalizadores Hidden e NoView de uma anotação
_CAIXAS_EXTRAS = ("/BleedBox", "/TrimBox", "/ArtBox")
Area = tuple[float, float, float, float]  # x, y, largura, altura em frações da página exibida, a partir do topo esquerdo


def lista_paginas(texto: str | None, n: int) -> list[int]:
    """"all" ou "1,3-5" em números de página (a partir de 1), sem repetição e em ordem crescente."""
    if not texto or texto.strip().lower() == "all":
        return list(range(1, n + 1))
    paginas: set[int] = set()
    for parte in texto.split(","):
        a, _, b = parte.partition("-")
        ini, fim = sorted((int(a), int(b or a)))
        if ini < 1 or fim > n:
            raise ErroPdf("pagina_inexistente", f"A página {fim if fim > n else ini} não existe: o PDF tem {n} página(s).")
        paginas.update(range(ini, fim + 1))
    return sorted(paginas)


def _gravar(escritor: PdfWriter) -> bytes:
    saida = io.BytesIO()
    escritor.write(saida)
    return saida.getvalue()


def _editar(dados: bytes, acao, mensagem: str) -> bytes:
    """Aplica `acao(escritor)` a uma cópia do documento inteiro (marcadores, formulário e anexos continuam)."""
    leitor = _leitor(dados)
    try:
        escritor = PdfWriter(clone_from=leitor)
        acao(escritor)
        return _gravar(escritor)
    except ErroPdf:
        raise
    except Exception:
        raise ErroPdf("pdf_ilegivel", mensagem) from None


def altura_total(dados: bytes) -> float:
    return sum(h for _, h in info_paginas(dados)["tamanhos"])


def girar(dados: bytes, paginas: list[int], angulo: int) -> bytes:
    def acao(w: PdfWriter) -> None:
        for numero in paginas:
            w.pages[numero - 1].rotate(angulo)

    return _editar(dados, acao, "Não foi possível girar as páginas deste PDF.") if paginas else dados


# ---------------------------------------------------------------------------- recorte
def recortar(dados: bytes, areas: dict[int, Area]) -> bytes:
    """Muda só as caixas das páginas indicadas. Links, campos, marcadores e rotação continuam; o que ficou fora também."""
    def acao(w: PdfWriter) -> None:
        for numero, area in areas.items():
            p = w.pages[numero - 1]
            x0, y0, larg, alt = _caixa(p)
            fx, fy, fw, fh = _para_pagina_sem_rotacao(_rotacao(p), *area)
            caixa = (x0 + fx * larg, y0 + (1 - fy - fh) * alt, x0 + (fx + fw) * larg, y0 + (1 - fy) * alt)
            for nome in _CAIXAS_EXTRAS:
                p.pop(nome, None)
            p[NameObject("/MediaBox")] = RectangleObject(caixa)
            p[NameObject("/CropBox")] = RectangleObject(caixa)

    return _editar(dados, acao, "Não foi possível recortar as páginas deste PDF.")


def areas_de_conteudo(fixado: bytes, recortado: bytes, folga: float) -> dict[int, Area]:
    """Compara as páginas fixadas com as recortadas automaticamente pelo núcleo e devolve a área de cada uma, com folga em
    pontos. Páginas sem conteúdo detectado ficam de fora."""
    areas: dict[int, Area] = {}
    for i, (a, b) in enumerate(zip(_leitor(fixado).pages, _leitor(recortado).pages), 1):
        x0, y0, larg, alt = _caixa(a)
        bx, by, bw, bh = _caixa(b)
        if bw < 2 or bh < 2:
            continue
        esq, dir_ = max(0.0, bx - x0 - folga), min(larg, bx - x0 + bw + folga)
        baixo, cima = max(0.0, by - y0 - folga), min(alt, by - y0 + bh + folga)
        areas[i] = (esq / larg, (alt - cima) / alt, (dir_ - esq) / larg, (cima - baixo) / alt)
    return areas


# ---------------------------------------------------------------------------- páginas fixadas
def tem_campos(dados: bytes) -> bool:
    leitor = _leitor(dados)
    try:
        formulario = leitor.trailer["/Root"].get_object().get("/AcroForm")
        return bool(formulario is not None and formulario.get_object().get("/Fields"))
    except Exception:
        return False


def _aparencia(anotacao) -> StreamObject | None:
    """Desenho normal (/AP /N) de uma anotação visível."""
    if not isinstance(anotacao, DictionaryObject) or anotacao.get("/Subtype") == "/Popup" or int(anotacao.get("/F", 0)) & _OCULTA:
        return None
    ap = anotacao.get("/AP")
    n = ap.get_object().get("/N") if ap is not None else None
    n = n.get_object() if n is not None else None
    if isinstance(n, DictionaryObject) and not isinstance(n, StreamObject):  # um desenho por estado (caixas de seleção)
        n = n.get(anotacao.get("/AS"))
        n = n.get_object() if n is not None else None
    return n if isinstance(n, StreamObject) and "/BBox" in n and "/Rect" in anotacao else None


def _matriz_da_anotacao(aparencia: StreamObject, retangulo) -> tuple[float, ...] | None:
    """Matriz que leva a aparência ao retângulo da anotação (ISO 32000-1, 12.5.5)."""
    b = [float(v) for v in aparencia["/BBox"][:4]]
    m = [float(v) for v in aparencia.get("/Matrix", (1, 0, 0, 1, 0, 0))[:6]]
    cantos = [(x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5]) for x in (b[0], b[2]) for y in (b[1], b[3])]
    xs, ys = [c[0] for c in cantos], [c[1] for c in cantos]
    larg, alt = max(xs) - min(xs), max(ys) - min(ys)
    r = [float(v) for v in retangulo[:4]]
    rw, rh = abs(r[2] - r[0]), abs(r[3] - r[1])
    if min(larg, alt, rw, rh) <= 0:
        return None
    sx, sy = rw / larg, rh / alt
    return sx, 0, 0, sy, min(r[0], r[2]) - min(xs) * sx, min(r[1], r[3]) - min(ys) * sy


def _cm(m) -> bytes:
    return (" ".join(f"{v:.5f}" for v in m) + " cm\n").encode("ascii")


def _fluxo(w: PdfWriter, dados: bytes):
    s = DecodedStreamObject()
    s.set_data(dados)
    return w._add_object(s)


class _Contagem:
    """Totais do documento inteiro: páginas podem apontar para as mesmas anotações, recursos e conteúdos."""

    def __init__(self) -> None:
        self.anotacoes = self.copias = 0

    def somar_anotacoes(self, n: int) -> None:
        self.anotacoes += n
        if self.anotacoes > MAX_ANOTACOES:
            raise ErroPdf("anotacoes_demais", f"Este PDF tem mais de {MAX_ANOTACOES} anotações somadas nas páginas. Divida-o antes de usar esta função.")

    def somar_copias(self, n: int) -> None:
        self.copias += n
        if self.copias > MAX_COPIAS:
            raise ErroPdf("pdf_complexo", "As páginas deste PDF compartilham recursos demais para serem preparadas. Divida-o antes de usar esta função.")


def _xobjetos(pagina, contagem: _Contagem) -> DictionaryObject:
    """Dicionário /XObject só desta página (cópia rasa), para acrescentar desenhos sem mexer em recursos compartilhados."""
    atual = pagina.get("/Resources")
    atual = atual.get_object() if atual is not None else {}
    contagem.somar_copias(len(atual))
    recursos = DictionaryObject(atual)
    xo = recursos.get("/XObject")
    xo = xo.get_object() if xo is not None else {}
    contagem.somar_copias(len(xo))
    recursos[NameObject("/XObject")] = DictionaryObject(xo)
    pagina[NameObject("/Resources")] = recursos
    return recursos["/XObject"]


def _fixar_pagina(w: PdfWriter, p, em_pe: bool, contagem: _Contagem) -> bool:
    rot, (x0, y0, larg, alt) = _rotacao(p), _caixa(p)
    vista = (alt, larg) if rot in (90, 270) else (larg, alt)
    virar = em_pe and vista[0] > vista[1]
    if virar:
        rot, vista = (rot + 90) % 360, (vista[1], vista[0])
    m = {0: (1, 0, 0, 1, -x0, -y0), 90: (0, -1, 1, 0, -y0, x0 + larg), 180: (-1, 0, 0, -1, x0 + larg, y0 + alt),
         270: (0, 1, -1, 0, y0 + alt, -x0)}[rot]
    desenhos, xobjetos = [], None
    anotacoes = p.get("/Annots")
    anotacoes = anotacoes.get_object() if anotacoes is not None else ()
    contagem.somar_anotacoes(len(anotacoes))
    for j, ref in enumerate(anotacoes):
        anotacao = ref.get_object()
        ap = _aparencia(anotacao)
        matriz = _matriz_da_anotacao(ap, anotacao["/Rect"]) if ap is not None else None
        if matriz is None:
            continue
        xobjetos = _xobjetos(p, contagem) if xobjetos is None else xobjetos
        ap[NameObject("/Type")], ap[NameObject("/Subtype")] = NameObject("/XObject"), NameObject("/Form")
        xobjetos[NameObject(f"/AutosPDFAn{j}")] = ap.indirect_reference or w._add_object(ap)
        desenhos.append(b"q " + _cm(matriz) + f"/AutosPDFAn{j} Do Q\n".encode("ascii"))
    p.pop("/Annots", None)
    if desenhos or m != (1, 0, 0, 1, 0, 0):
        partes: list = []
        if "/Contents" in p:
            bruto = p["/Contents"]
            contagem.somar_copias(len(bruto) if isinstance(bruto, ArrayObject) else 1)
            partes = list(bruto) if isinstance(bruto, ArrayObject) else [p.raw_get("/Contents")]
        p[NameObject("/Contents")] = ArrayObject(
            [_fluxo(w, b"q " + _cm(m) + b"q\n"), *partes, _fluxo(w, b"\nQ\n" + b"".join(desenhos) + b"Q\n")])
    for nome in ("/Rotate", *_CAIXAS_EXTRAS):
        p.pop(nome, None)
    p[NameObject("/MediaBox")] = RectangleObject((0, 0, *vista))
    p[NameObject("/CropBox")] = RectangleObject((0, 0, *vista))
    return virar


def fixar_paginas(dados: bytes, em_pe: bool = False) -> tuple[bytes, list[int]]:
    """Deixa cada página como ela aparece na tela: a rotação entra no conteúdo, a área visível passa a começar em (0, 0)
    e os desenhos das anotações viram conteúdo. Com `em_pe`, páginas deitadas são postas em pé; devolve os números delas,
    para que `girar(…, 270)` as deite de novo depois."""
    viradas: list[int] = []

    def acao(w: PdfWriter) -> None:
        contagem = _Contagem()
        viradas.extend(n for n, p in enumerate(w.pages, 1) if _fixar_pagina(w, p, em_pe, contagem))

    return _editar(dados, acao, "Não foi possível preparar as páginas deste PDF."), viradas


# ---------------------------------------------------------------------------- sobreposição
def folhas_de_sobreposicao(base: bytes, sobre: bytes, repetir: bool) -> bytes:
    """Um PDF com uma folha para cada página da base, na medida e na rotação dela: a sobreposição aparece em pé, centrada e
    ajustada à página. Sem `repetir`, as folhas que sobram ficam vazias. `sobre` já vem com as páginas fixadas."""
    destino, origem = _leitor(base), _leitor(sobre)
    try:
        w = PdfWriter()
        formas, total = [], 0
        for p in origem.pages:
            conteudo, recursos = p.get_contents(), p.get("/Resources")
            _, _, larg, alt = _caixa(p)
            forma = DecodedStreamObject()
            forma.set_data(conteudo.get_data() if conteudo is not None else b"")
            total += len(forma.get_data())
            if total > MAX_CONTEUDO:
                raise ErroPdf("pdf_complexo", "O conteúdo do PDF de sobreposição é grande demais. Use um arquivo com menos páginas.")
            forma.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"),
                          NameObject("/BBox"): RectangleObject((0, 0, larg, alt)),
                          NameObject("/Resources"): recursos.get_object().clone(w) if recursos is not None else DictionaryObject()})
            formas.append((w._add_object(forma), larg, alt))
        for i, p in enumerate(destino.pages):
            caixa = [float(v) for v in p.mediabox]
            folha = w.add_blank_page(abs(caixa[2] - caixa[0]), abs(caixa[3] - caixa[1]))
            folha[NameObject("/MediaBox")] = RectangleObject(caixa)
            desenho = b""
            if repetir or i < len(formas):
                ref, larg, alt = formas[i % len(formas)]
                rot, (x0, y0, w0, h0) = _rotacao(p), _caixa(p)
                vw, vh = (h0, w0) if rot in (90, 270) else (w0, h0)
                s = min(vw / larg, vh / alt)
                dx, dy = (vw - larg * s) / 2, (vh - alt * s) / 2
                m = {0: (s, 0, 0, s, x0 + dx, y0 + dy), 90: (0, s, -s, 0, x0 + w0 - dy, y0 + dx),
                     180: (-s, 0, 0, -s, x0 + w0 - dx, y0 + h0 - dy), 270: (0, -s, s, 0, x0 + dy, y0 + h0 - dx)}[rot]
                folha[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/Folha"): ref})})
                desenho = b"q " + _cm(m) + b"/Folha Do Q\n"
            folha[NameObject("/Contents")] = _fluxo(w, desenho)
        return _gravar(w)
    except ErroPdf:
        raise
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível preparar o PDF de sobreposição.") from None
