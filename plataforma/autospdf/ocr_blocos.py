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
import json
from pathlib import Path
import subprocess
import sys

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, NullObject, NumberObject, PdfObject

PAGINAS_POR_BLOCO = 20
PRAZO_SEM_TEXTO_S = 20   # por bloco; medido: menos de 1 s em 20 páginas cheias
MEMORIA_SEM_TEXTO_MB = 256
FOLGA_ENCERRAR_S = 2

_MARCA = "/AutosPDFPagina"   # some quando o OCRmyPDF troca a página inteira
_SONDA = "/AutosPDFSonda"    # link invisível: a posição em que ele volta diz como a página foi girada
_CAIXAS = ("/MediaBox", "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox")
_DA_PAGINA = (*_CAIXAS, "/Rotate", "/UserUnit", "/Group", "/Resources", "/Contents")
_DA_ANOTACAO = ("/Rect", "/F", "/AP", "/AS", "/Border", "/BS", "/C", "/CA", "/QuadPoints", "/OC")
_OCULTA = 2 | 32   # Hidden, NoView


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
    """Páginas sem texto depois do OCR. A leitura é só um aviso e roda isolada porque o PDF não é confiável."""
    raiz = str(Path(__file__).resolve().parent.parent)
    comando = ("import sys; sys.path.insert(0, sys.argv[1]); "
               "from autospdf.ocr_varredura import main; main()")
    kwargs: dict = {}
    if sys.platform == "linux":
        kwargs["start_new_session"] = True
    elif sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run(
            [sys.executable, "-I", "-c", comando, raiz, str(PRAZO_SEM_TEXTO_S), str(MEMORIA_SEM_TEXTO_MB)], input=pdf,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=PRAZO_SEM_TEXTO_S + FOLGA_ENCERRAR_S, **kwargs,
        )
        paginas = json.loads(r.stdout) if r.returncode == 0 else None
        if not isinstance(paginas, list) or any(type(n) is not int or n < 1 for n in paginas):
            return None
        return paginas
    except (OSError, subprocess.SubprocessError, TypeError, ValueError):
        # É só um aviso: prazo, memória esgotada ou PDF ilegível não invalidam o resultado do OCR.
        return None


class Blocos:
    """Separa o documento e recebe de volta as páginas lidas. `sem_texto`: as que voltaram sem nenhum texto."""

    @_so_nao_separa
    def __init__(self, dados: bytes) -> None:
        self._leitor = PdfReader(io.BytesIO(dados), strict=False)
        if self._leitor.is_encrypted:
            raise ValueError("PDF protegido")
        self._escritor = PdfWriter(clone_from=self._leitor)
        self.total = len(self._leitor.pages)
        self._trocadas = 0
        self.sem_texto: list[int] = []
        self._idioma: PdfObject | None = None

    @_so_nao_separa
    def bloco(self, inicio: int) -> bytes:
        w = PdfWriter()
        camadas = _cru(self._leitor.root_object, "/OCProperties")
        if camadas is not None:   # sem elas o que está oculto apareceria
            w.root_object[NameObject("/OCProperties")] = camadas.clone(w)
        for n in range(inicio, min(inicio + PAGINAS_POR_BLOCO, self.total)):
            origem, nova = self._leitor.pages[n], w.add_blank_page(1, 1)
            for chave in _DA_PAGINA:
                valor = _cru(origem, chave)
                if valor is not None:
                    nova[NameObject(chave)] = valor.clone(w)
            nova[NameObject(_MARCA)] = NumberObject(n + 1)
            nova[NameObject("/Annots")] = ArrayObject(
                [w._add_object(_so_aparencia(a, w)) for _, a in _anotacoes(origem) if _desenhada(a) or a.get("/Subtype") == "/Link"]
                + [w._add_object(_sonda(origem))])
        return _gravar(w)

    @_so_nao_separa
    def receber(self, inicio: int, resultado: bytes) -> None:
        r = PdfReader(io.BytesIO(resultado), strict=False)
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
        if len(PdfReader(io.BytesIO(novo), strict=False).pages) != self.total:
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
    try:
        bandeiras = int(a.get("/F", 0))
    except (TypeError, ValueError):
        bandeiras = 0
    return "/N" in _dic(a.get("/AP")) and not bandeiras & _OCULTA and a.get("/Subtype") != "/Popup"


def _so_aparencia(a: DictionaryObject, w: PdfWriter) -> DictionaryObject:
    """Sem destino, ação, campo nem página: qualquer um deles traria o documento inteiro para dentro do bloco."""
    tipo = "/Link" if a.get("/Subtype") == "/Link" else "/Stamp"
    nova = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject(tipo)})
    for chave in _DA_ANOTACAO:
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
