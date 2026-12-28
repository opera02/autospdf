"""OCR de arquivos grandes em blocos de páginas (ADR 77).

O OCRmyPDF guarda os arquivos de trabalho de todas as páginas até o fim, no /tmp do núcleo, que é memória: algumas centenas de
páginas numa chamada só derrubavam o núcleo. Aqui o documento vai em blocos: cada bloco é um PDF novo, só com as páginas dele,
e cada página lida volta para o lugar dela no original. O resto do documento (marcadores, campos, anexos, links, dados do
arquivo) nunca sai daqui, e a página que não precisou de OCR fica como estava.

O OCRmyPDF devolve a página de dois jeitos: a original com uma camada de texto invisível a mais, ou uma página nova, só com a
imagem dela (forçar OCR, endireitar). No segundo caso a imagem já mostra as anotações, e a página pode ter outra orientação."""

from __future__ import annotations

import functools
import io
from collections.abc import Callable

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, NullObject, NumberObject, PdfObject

from . import ferramentas_pdf, pdf_util
from .campos import Formulario

PAGINAS_POR_BLOCO = 20
PRAZO_SEM_TEXTO_S = 20   # por bloco; medido: menos de 1 s em 20 páginas cheias

_MARCA = "/AutosPDFPagina"   # some quando o OCRmyPDF troca a página inteira
_SONDA = "/AutosPDFSonda"    # link invisível: a posição em que ele volta diz como a página foi girada
_CAIXAS = ("/MediaBox", "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox")
_DA_PAGINA = (*_CAIXAS, "/Rotate", "/UserUnit", "/Group", "/Resources", "/Contents")
_DA_ANOTACAO = ("/Rect", "/F", "/AP", "/AS", "/Border", "/BS", "/C", "/CA", "/QuadPoints", "/OC")
_OCULTA = 2 | 32   # Hidden, NoView
# O núcleo desenha sozinho estes comentários quando o arquivo não traz o desenho deles, e precisa destas chaves.
_DESENHA_O_NUCLEO = {"/Caret", "/Circle", "/FileAttachment", "/FreeText", "/Highlight", "/Ink", "/Line", "/PolyLine", "/Polygon", "/Square", "/Squiggly",
                     "/StrikeOut", "/Text", "/Underline"}
_DO_COMENTARIO = (*_DA_ANOTACAO, "/Contents", "/DA", "/DS", "/Q", "/RD", "/IC", "/BE", "/InkList", "/L", "/LE", "/LL", "/LLE", "/LLO", "/Cap", "/CP", "/CO",
                  "/Vertices", "/CL", "/IT", "/Name", "/Sy")


class NaoSepara(Exception):
    """O pypdf não conseguiu separar ou remontar este PDF: mande o arquivo inteiro."""


def _so_nao_separa(f):
    """Um PDF estranho pode dar qualquer exceção no pypdf; para quem chama todas querem dizer a mesma coisa."""
    @functools.wraps(f)
    def com(*a, **k):
        try:
            return f(*a, **k)
        except Exception as e:
            raise NaoSepara() from e
    return com


def paginas_sem_texto(pdf: bytes) -> list[int] | None:
    """As páginas em que não há nenhum texto depois do OCR: em branco, ou que o OCR não conseguiu ler. None: não deu para saber."""
    try:
        textos = ferramentas_pdf.texto_por_pagina(pdf, max_caracteres=20_000_000, prazo_s=PRAZO_SEM_TEXTO_S)
    except Exception:   # é só um aviso: o resultado do OCR vale sem ele
        return None
    return [n for n, texto in enumerate(textos, 1) if not texto.strip()]


class Blocos:
    """Separa o documento e recebe de volta as páginas lidas. `sem_texto`: as que voltaram sem nenhum texto."""

    @_so_nao_separa
    def __init__(self, dados: bytes) -> None:
        self._leitor = PdfReader(pdf_util.como_arquivo(dados), strict=False)
        if self._leitor.is_encrypted:
            raise ValueError("PDF protegido")
        self._escritor = PdfWriter(clone_from=self._leitor)
        self.total = len(self._leitor.pages)
        self._trocadas = 0
        self.sem_texto: list[int] = []
        self._idioma: PdfObject | None = None

    @_so_nao_separa
    def bloco(self, inicio: int, quantas: int = PAGINAS_POR_BLOCO) -> bytes:
        w, formulario = _caderno(self._leitor), Formulario(self._leitor)
        for n in range(inicio, min(inicio + quantas, self.total)):
            nova = _folha(w, self._leitor.pages[n], formulario)
            nova[NameObject(_MARCA)] = NumberObject(n + 1)
            nova["/Annots"].append(w._add_object(_sonda(self._leitor.pages[n])))
        return _gravar(w)

    @_so_nao_separa
    def trocar(self, inicio: int, quantas: int, resultado: bytes, limpar: Callable[[DictionaryObject], None]) -> None:
        """As páginas viraram imagem, seja qual for a operação: cada uma entra no lugar da original, depois de `limpar`."""
        r = PdfReader(pdf_util.como_arquivo(resultado), strict=False)
        if len(r.pages) != quantas:
            raise ValueError("o núcleo devolveu outro número de páginas")
        for k, lida in enumerate(r.pages):
            limpar(lida)
            self._trocar(self._escritor.pages[inicio + k], lida)
        self._trocadas += quantas
        self._escritor.reset_translation(r)

    @_so_nao_separa
    def receber(self, inicio: int, resultado: bytes) -> None:
        r = PdfReader(pdf_util.como_arquivo(resultado), strict=False)
        if len(r.pages) != min(PAGINAS_POR_BLOCO, self.total - inicio):
            raise ValueError("o OCR devolveu outro número de páginas")
        for k, lida in enumerate(r.pages):
            pagina = self._escritor.pages[inicio + k]
            if _MARCA in lida:
                self._acrescentar_texto(pagina, lida)
            else:
                self._trocar(pagina, lida)
                self._trocadas += 1
        self.sem_texto += [inicio + n for n in paginas_sem_texto(resultado) or []]
        self._idioma = self._idioma or r.root_object.get("/Lang")
        self._escritor.reset_translation(r)   # a tabela é por id(): outro leitor pode nascer no mesmo endereço

    @_so_nao_separa
    def terminar(self) -> bytes:
        w, raiz = self._escritor, self._escritor.root_object
        if self._trocadas == self.total:   # nada mais corresponde à estrutura de acessibilidade antiga
            for chave in ("/StructTreeRoot", "/MarkInfo"):
                raiz.pop(chave, None)
        if self._idioma is not None and "/Lang" not in raiz:
            raiz[NameObject("/Lang")] = self._idioma.clone(w)
        w.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)   # páginas trocadas não ficam no arquivo
        novo = _gravar(w)
        if len(PdfReader(pdf_util.como_arquivo(novo), strict=False).pages) != self.total:
            raise ValueError("o arquivo montado ficou com outro número de páginas")
        return novo

    def _acrescentar_texto(self, pagina, lida) -> None:
        """Só entra o que é novo: as imagens e as fontes da página continuam as do original."""
        w = self._escritor
        atuais, lidos = _dic(_cru(pagina, "/Resources")), _dic(lida.get("/Resources"))
        recursos, novos = _copia(atuais), 0
        for grupo in lidos:
            de_la, daqui = lidos[grupo].get_object(), _dic(atuais.get(grupo))
            if not isinstance(de_la, DictionaryObject):
                continue
            faltam = [k for k in de_la if k not in daqui]
            if faltam:
                juntos = _copia(daqui)
                for k in faltam:
                    juntos[NameObject(k)] = de_la.raw_get(k).clone(w)
                recursos[NameObject(grupo)] = juntos
                novos += len(faltam)
        if novos:
            pagina[NameObject("/Resources")] = recursos
            pagina[NameObject("/Contents")] = lida.raw_get("/Contents").clone(w)
        elif _giro(pagina) == _giro(lida):
            return
        pagina[NameObject("/Rotate")] = NumberObject(_giro(lida))

    def _trocar(self, pagina, lida) -> None:
        mapa = _mapa(pagina, lida)
        ficam, desenhadas = [], set()
        for ref, a in _anotacoes(pagina):
            if _desenhada(a) and a.get("/Subtype") != "/Link":
                desenhadas.add(getattr(ref, "idnum", None))
                continue
            ficam.append((ref, a))
        restantes = ArrayObject()
        for ref, a in ficam:
            dona = _cru(a, "/Parent")
            if a.get("/Subtype") == "/Popup" and getattr(dona, "idnum", None) in desenhadas - {None}:
                continue
            _mudar_de_lugar(a, mapa)
            restantes.append(ref)
        for chave in (*_DA_PAGINA, "/Annots", "/StructParents", "/Thumb"):
            pagina.pop(chave, None)
        for chave in _DA_PAGINA:
            valor = _cru(lida, chave)
            if valor is not None:
                pagina[NameObject(chave)] = valor.clone(self._escritor)
        pagina[NameObject("/Rotate")] = NumberObject(_giro(lida))   # sempre escritos: o documento pode ter outros para herdar
        if "/CropBox" not in pagina:
            pagina[NameObject("/CropBox")] = ArrayObject([FloatObject(v) for v in _caixa(lida)])
        if restantes:
            pagina[NameObject("/Annots")] = restantes


def recortar_paginas(pdf, paginas, onde: list[list[int]] | None = None, comentarios: bool = False) -> bytes:
    """Um PDF só com essas páginas, para desenhar ou ler: mandar um arquivo de centenas de MB ao núcleo a cada tela
    não é viável (ADR 79). `pdf`: bytes ou arquivo de acesso direto. Com `onde` (ferramentas_pdf.info_paginas), só se lê o que
    estas páginas usam; sem ele, a busca de uma página passa por todas as outras. `comentarios`: ver _folha."""
    if onde is not None:
        try:
            leitor = ferramentas_pdf.abrir_sem_conferir(pdf)
            if not leitor.is_encrypted:
                w, formulario = _caderno(leitor), Formulario(leitor)
                for n in paginas:
                    _folha(w, ferramentas_pdf.pagina_em(leitor, onde[n - 1]), formulario, comentarios)
                return _gravar(w)
        except Exception:   # defeito que só a leitura tolerante contorna
            pass
    leitor = PdfReader(pdf_util.como_arquivo(pdf), strict=False)
    if leitor.is_encrypted:
        raise ValueError("PDF protegido")
    w, formulario = _caderno(leitor), Formulario(leitor)
    for n in paginas:
        _folha(w, leitor.pages[n - 1], formulario, comentarios)
    return _gravar(w)


def _caderno(leitor: PdfReader) -> PdfWriter:
    w = PdfWriter()
    camadas = _cru(leitor.root_object, "/OCProperties")
    if camadas is not None:   # sem elas o que está oculto apareceria
        w.root_object[NameObject("/OCProperties")] = camadas.clone(w)
    return w


def _folha(w: PdfWriter, origem, formulario: Formulario | None = None, comentarios: bool = False):
    """Só o que é da página, sem o que levaria ao resto do documento. `formulario`, o do documento de `origem`: desenha o campo que veio sem desenho.
    `comentarios`: vão também os que não trazem o próprio desenho, para o núcleo desenhar. Quem tarja ou lê o texto não pede: a tarja não os
    alcança, e quem procura no texto não os vê."""
    nova = w.add_blank_page(1, 1)
    for chave in _DA_PAGINA:
        valor = _cru(origem, chave)
        if valor is not None:
            nova[NameObject(chave)] = valor.clone(w)
    anotacoes = [a if formulario is None else formulario.pronta(w, a) for _, a in _anotacoes(origem)]
    nova[NameObject("/Annots")] = ArrayObject([
        w._add_object(_so_aparencia(a, w, not _desenhada(a))) for a in anotacoes if _desenhada(a) or a.get("/Subtype") == "/Link"
        or comentarios and a.get("/Subtype") in _DESENHA_O_NUCLEO and not oculta(a)])
    return nova


# ---------------------------------------------------------------------------- objetos do PDF
def _cru(d: DictionaryObject, chave: str):
    """O valor como está escrito (a referência, se for uma), para o que é compartilhado continuar compartilhado. O que a página
    herda do documento (recursos, caixas, giro) o pypdf já copiou para ela em `pages`."""
    valor = d.raw_get(chave) if chave in d else None
    return None if valor is None or isinstance(valor.get_object(), NullObject) else valor


def _dic(valor) -> DictionaryObject:
    valor = valor.get_object() if valor is not None else None
    return valor if isinstance(valor, DictionaryObject) else DictionaryObject()


def _copia(d: DictionaryObject) -> DictionaryObject:
    return DictionaryObject({NameObject(k): d.raw_get(k) for k in d})


def _gravar(w: PdfWriter) -> bytes:
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _giro(pagina) -> int:
    valor = _cru(pagina, "/Rotate")
    try:
        return int(valor.get_object()) % 360 if valor is not None else 0
    except (TypeError, ValueError):
        return 0


def _caixa(pagina) -> tuple[float, float, float, float]:
    a, b, c, d = (float(v.get_object()) for v in _cru(pagina, "/MediaBox").get_object())
    return min(a, c), min(b, d), max(a, c), max(b, d)


# ---------------------------------------------------------------------------- anotações
def _anotacoes(pagina) -> list[tuple[PdfObject, DictionaryObject]]:
    lista = pagina.get("/Annots")
    lista = lista.get_object() if lista is not None else None
    return [(a, a.get_object()) for a in (list(lista) if isinstance(lista, ArrayObject) else []) if isinstance(a.get_object(), DictionaryObject)]


def _desenhada(a: DictionaryObject) -> bool:
    """Tem aparência própria e aparece na página: quem transforma a página em imagem a desenha."""
    return "/N" in _dic(a.get("/AP")) and not oculta(a) and a.get("/Subtype") != "/Popup"


def oculta(a: DictionaryObject) -> bool:
    try:
        return bool(int(a.get("/F", 0)) & _OCULTA)
    except (TypeError, ValueError):
        return False


def _so_aparencia(a: DictionaryObject, w: PdfWriter, sem_desenho: bool = False) -> DictionaryObject:
    """Sem destino, ação, campo nem página: qualquer um deles traria o documento inteiro para dentro do bloco."""
    tipo = str(a["/Subtype"]) if sem_desenho or a.get("/Subtype") == "/Link" else "/Stamp"
    nova = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject(tipo)})
    for chave in _DO_COMENTARIO if sem_desenho and tipo != "/Link" else _DA_ANOTACAO:
        valor = _cru(a, chave)
        if valor is not None:
            nova[NameObject(chave)] = valor.clone(w)
    return nova


def _sonda(pagina) -> DictionaryObject:
    x0, y0, x1, y1 = _caixa(pagina)
    larg, alt = x1 - x0, y1 - y0
    return DictionaryObject({
        NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Link"), NameObject(_SONDA): NumberObject(1),
        NameObject("/Border"): ArrayObject([NumberObject(0)] * 3),
        NameObject("/Rect"): ArrayObject([FloatObject(v) for v in (x0 + .2 * larg, y0 + .05 * alt, x0 + .3 * larg, y0 + .15 * alt)])})


def _mapa(antes, depois):
    """Leva um ponto da página original para a imagem que a substituiu."""
    x0, y0, x1, y1 = _caixa(antes)
    larg, alt = x1 - x0, y1 - y0
    nx0, ny0, nx1, ny1 = _caixa(depois)
    giros = {0: lambda u, v: (u, v), 90: lambda u, v: (v, 1 - u), 180: lambda u, v: (1 - u, 1 - v), 270: lambda u, v: (1 - v, u)}
    giro = _giro(antes) if _giro(antes) in giros else 0
    for _, a in _anotacoes(depois):
        if _SONDA in a:
            r = [float(v.get_object()) for v in a["/Rect"].get_object()]
            centro = ((r[0] + r[2]) / 2 - nx0) / (nx1 - nx0), ((r[1] + r[3]) / 2 - ny0) / (ny1 - ny0)
            giro = min(giros, key=lambda g: sum(abs(p - q) for p, q in zip(giros[g](.25, .10), centro)))
    girar = giros[giro]

    def mapa(x: float, y: float) -> tuple[float, float]:
        u, v = girar((x - x0) / larg, (y - y0) / alt)
        return nx0 + u * (nx1 - nx0), ny0 + v * (ny1 - ny0)
    return mapa


def _mudar_de_lugar(a: DictionaryObject, mapa) -> None:
    a.pop("/StructParent", None)
    for chave in ("/Rect", "/QuadPoints"):
        try:
            n = [float(v.get_object()) for v in a[chave].get_object()]
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        pontos = [mapa(x, y) for x, y in zip(n[::2], n[1::2])]
        if chave == "/Rect" and len(pontos) == 2:
            (xa, ya), (xb, yb) = pontos
            pontos = [(min(xa, xb), min(ya, yb)), (max(xa, xb), max(ya, yb))]
        a[NameObject(chave)] = ArrayObject([FloatObject(round(v, 3)) for p in pontos for v in p])
    if a.get("/Subtype") == "/Link":   # a imagem já mostra a borda e o desenho dele
        for chave in ("/AP", "/AS", "/BS"):
            a.pop(chave, None)
        a[NameObject("/Border")] = ArrayObject([NumberObject(0)] * 3)
