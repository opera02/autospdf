"""Edições do PdfCraft em arquivo grande, só com as páginas do pedido (ADR 83).

O serviço do PdfCraft guarda várias cópias do que recebe, e por isso não recebe um PDF de centenas de MB. Aqui vão para ele só as
páginas do pedido, num PDF novo. Volta ao original só o que a operação muda nelas: o conteúdo com os recursos, ou as anotações
novas. O arquivo é regravado sem os objetos que ficaram sem uso, para o texto trocado não continuar escondido nele.

`conferir` não confia na montagem: relê os quatro arquivos e compara objeto por objeto. O que não puder ser devolvido com
fidelidade é recusado."""

from __future__ import annotations

import collections
import functools
import math
import re

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject, NullObject, StreamObject

from . import pdf_util
from .ocr_blocos import _DA_PAGINA, _caderno, _cru, _dic, _folha, _gravar as gravar

MB = 1024 * 1024
_CONTEUDO = ("/Contents", "/Resources")
_LIGACOES = ("/P", "/Popup", "/Parent", "/IRT")   # de uma anotação para a página e para as outras
_NUMERO_DE_PAGINA = re.compile(r"(?<=\bpágina )\d+")


class Recusado(Exception):
    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem = codigo, mensagem


def _divergente(motivo: str) -> Recusado:
    return Recusado("conferencia_divergente", f"A conferência independente do resultado falhou: {motivo} O resultado foi descartado.")


def _com_seguranca(f):
    """Um PDF estranho pode dar qualquer exceção no pypdf; para quem pediu todas querem dizer a mesma coisa."""
    @functools.wraps(f)
    def com(*a, **k):
        try:
            return f(*a, **k)
        except Recusado:
            raise
        except Exception as e:
            raise Recusado("paginas_nao_separam", "Este PDF é grande demais para esta operação receber inteiro, e a estrutura dele não deixa "
                                                  "separar as páginas com segurança. Nada foi gravado. Comprima ou divida o arquivo e tente de novo.") from e
    return com


def abrir(dados: bytes, paginas: list[int] | None, maximo: int, *, separar: bool = False) -> Inteiro | Recorte:
    """O que o PdfCraft vai receber. Sem `paginas`, todas. `separar`: as páginas à parte mesmo num arquivo que cabe."""
    return Inteiro(dados) if len(dados) <= maximo and not separar else Recorte(dados, paginas, maximo)


class Inteiro:
    """O arquivo cabe: vai como está, e os números de página são os dele."""
    total = None   # quem confere o arquivo já conta as páginas

    def __init__(self, dados: bytes) -> None:
        self.pdf = dados

    def levar(self, itens: list) -> list:
        return itens

    trazer = levar

    def texto(self, mensagem: str) -> str:
        return mensagem

    def devolver(self, resultado: bytes, *, conteudo: bool) -> bytes:
        return resultado


class Recorte:
    """Só as páginas do pedido. Dentro dele elas são 1, 2, 3…: `levar` e `trazer` trocam os números."""

    @_com_seguranca
    def __init__(self, dados: bytes, paginas: list[int] | None, maximo: int) -> None:
        self._dados = dados
        self._leitor = leitor = PdfReader(pdf_util.como_arquivo(dados), strict=False)
        if leitor.is_encrypted:
            raise Recusado("arquivo_cifrado", "O documento está protegido por senha. Remova a senha antes.")
        self.total = len(leitor.pages)
        self.paginas = sorted(set(paginas or range(1, self.total + 1)))
        vezes = collections.Counter(p.indirect_reference.idnum for p in leitor.pages)
        w, tamanho, vistos = _caderno(leitor), 0, 0
        for n in self.paginas:
            pagina = leitor.pages[n - 1]
            if vezes[pagina.indirect_reference.idnum] > 1:
                raise Recusado("paginas_nao_separam", f"A página {n} aparece mais de uma vez neste PDF como uma página só: mudar uma mudaria a outra. "
                                                      "Nada foi gravado. Divida o arquivo e use a parte com esta página.")
            _folha(w, pagina)
            tamanho += sum(len(o._data) for o in w._objects[vistos:] if isinstance(o, StreamObject))
            vistos = len(w._objects)
            if tamanho > maximo:
                raise _grande(self.paginas, n, maximo)
        self.pdf = gravar(w)
        if len(self.pdf) > maximo:
            raise _grande(self.paginas, self.paginas[-1], maximo)
        self._la = dict(enumerate(self.paginas, 1))
        self._ca = {n: k for k, n in self._la.items()}

    def levar(self, itens: list) -> list:
        """Páginas, ou itens que têm “pagina”, com os números do recorte."""
        return [_numerado(x, self._ca) for x in itens]

    def trazer(self, itens: list) -> list:
        """O contrário: com os números do documento."""
        return [_numerado(x, self._la) for x in itens]

    def texto(self, mensagem: str) -> str:
        return _NUMERO_DE_PAGINA.sub(lambda m: str(self._la.get(int(m[0]), m[0])), mensagem)

    @_com_seguranca
    def devolver(self, resultado: bytes, *, conteudo: bool) -> bytes:
        """O documento inteiro com o que mudou nas páginas do recorte. `conteudo`: texto e recursos; senão, só anotações novas."""
        r = PdfReader(pdf_util.como_arquivo(resultado), strict=False)
        if len(r.pages) != len(self.paginas):
            raise _divergente("o número de páginas mudou.")
        ja_tinham = [len(_lista(p)) for p in PdfReader(pdf_util.como_arquivo(self.pdf)).pages]
        w = PdfWriter(clone_from=self._leitor, keep_initial_header=True)
        alvos = {p.indirect_reference.idnum: w.pages[n - 1].indirect_reference for n, p in zip(self.paginas, r.pages)}
        for n, nova, tinha in zip(self.paginas, r.pages, ja_tinham):
            if conteudo:
                _por_conteudo(w, w.pages[n - 1], nova, n)
            else:
                _por_anotacoes(w, w.pages[n - 1], nova, tinha, alvos)
        w.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
        novo = gravar(w)
        self._leitor = r = w = None   # a conferência precisa da memória que eles ocupam
        conferir(self._dados, self.pdf, resultado, novo, self.paginas, conteudo=conteudo)
        return novo


def _grande(paginas: list[int], n: int, maximo: int) -> Recusado:
    limite = f"{maximo / MB:.0f} MB, o máximo que esta operação recebe por vez neste servidor"
    if n == paginas[0]:
        return Recusado("paginas_grandes", f"A página {n} sozinha passa de {limite}. Comprima o PDF e tente de novo.")
    return Recusado("paginas_grandes", f"As páginas do pedido somam mais de {limite}. Informe menos páginas de cada vez.")


def _numerado(x, numeros: dict[int, int]):
    try:
        return {**x, "pagina": numeros[x["pagina"]]} if isinstance(x, dict) else numeros[x]
    except KeyError:
        raise _divergente("o componente respondeu sobre uma página que não estava no pedido.") from None


# ---------------------------------------------------------------------------- montagem
def _lista(pagina) -> list:
    """As anotações da página como estão escritas: a referência, se for uma."""
    lista = _cru(pagina, "/Annots")
    return list(list.__iter__(lista.get_object())) if lista is not None else []


def _por_conteudo(w: PdfWriter, pagina, nova, n: int) -> None:
    """Do que a página já usava, fica o do original, para imagens e fontes não irem em dobro e a camada ligada ou desligada continuar
    sendo a mesma. O PdfCraft só acrescenta recursos ou deixa de usar os dele; se um dos que já existiam mudou, não é o esperado."""
    atuais, lidos = _dic(_cru(pagina, "/Resources")), _dic(_cru(nova, "/Resources"))
    recursos = DictionaryObject()
    for grupo in lidos:
        de_la, daqui = lidos.raw_get(grupo), _cru(atuais, grupo)
        if daqui is None or not isinstance(de_la.get_object(), DictionaryObject):
            recursos[NameObject(grupo)] = _aproveitar(w, daqui, de_la)
            continue
        de_la, daqui = de_la.get_object(), _dic(daqui)
        recursos[NameObject(grupo)] = juntos = DictionaryObject()
        for nome in de_la:
            if nome in daqui and not Comparacao().iguais(daqui.raw_get(nome), de_la.raw_get(nome)) or nome not in daqui and grupo == "/Properties":
                raise _divergente(f"um recurso que a página {n} já usava mudou.")
            juntos[NameObject(nome)] = daqui.raw_get(nome) if nome in daqui else de_la.raw_get(nome).clone(w)
    escrito = _cru(nova, "/Contents")
    pagina[NameObject("/Contents")] = NullObject() if escrito is None else _aproveitar(w, _cru(pagina, "/Contents"), escrito)
    if not Comparacao().iguais(_cru(pagina, "/Resources"), recursos):
        pagina[NameObject("/Resources")] = recursos


def _aproveitar(w: PdfWriter, daqui, de_la):
    return daqui if daqui is not None and Comparacao().iguais(daqui, de_la) else de_la.clone(w)


def _por_anotacoes(w: PdfWriter, pagina, nova, tinha: int, alvos: dict[int, IndirectObject]) -> None:
    """As novas vêm depois das que já estavam. Elas apontam para a página e umas para as outras, e um link, para a página que ele abre: as
    pontas são refeitas aqui, porque copiar a referência traria a página do recorte junto. `alvos`: página do recorte → a do documento."""
    novas, refs = [a.get_object() for a in _lista(nova)[tinha:]], {}
    for a in novas:
        refs[a.indirect_reference.idnum] = w._add_object(
            DictionaryObject({NameObject(k): a.raw_get(k).clone(w) for k in a if k not in (*_LIGACOES, "/Dest")}))
    for a in novas:
        copia = refs[a.indirect_reference.idnum].get_object()
        for k in _LIGACOES:
            if k in a:
                copia[NameObject(k)] = pagina.indirect_reference if k == "/P" else refs[a.raw_get(k).idnum]
        if "/Dest" in a:
            if a.get("/Subtype") != "/Link":
                raise _divergente("uma anotação nova abre uma página, e só o link pode.")
            pg, *vista = list.__iter__(a["/Dest"])
            copia[NameObject("/Dest")] = ArrayObject([alvos[pg.idnum], *(v.clone(w) for v in vista)])
    if refs:
        pagina[NameObject("/Annots")] = ArrayObject([*_lista(pagina), *refs.values()])


# ---------------------------------------------------------------------------- conferência
def conferir(original: bytes, recorte: bytes, resultado: bytes, novo: bytes, paginas: list[int], *, conteudo: bool) -> None:
    """O arquivo novo é o original, menos o que a operação muda nas páginas dela; e isso é o que o PdfCraft devolveu para a página que
    ele recebeu, que era a do original."""
    o, c, r, n = (PdfReader(pdf_util.como_arquivo(x), strict=False) for x in (original, recorte, resultado, novo))
    if len(n.pages) != len(o.pages):
        raise _divergente("o número de páginas mudou.")
    mudam = _CONTEUDO if conteudo else ("/Annots",)

    do_componente = Comparacao(zip(c.pages, r.pages))
    if not do_componente.iguais(_sem(c.root_object, "/Pages"), _sem(r.root_object, "/Pages")):
        raise _divergente("o componente mudou algo fora das páginas.")
    enxerto, doadas = Comparacao(zip(r.pages, (n.pages[p - 1] for p in paginas))), Comparacao()
    for p, pc, pr in zip(paginas, c.pages, r.pages):
        po, pn, tinha, tinha_no_original = o.pages[p - 1], n.pages[p - 1], len(_lista(pc)), len(_lista(o.pages[p - 1]))
        if not all(doadas.iguais(_cru(po, k), _cru(pc, k)) for k in _DA_PAGINA):
            raise _divergente(f"a página {p} não foi copiada como estava.")
        if not do_componente.iguais(_sem(pc, "/Parent", *mudam), _sem(pr, "/Parent", *mudam)) \
                or not conteudo and not do_componente.iguais(ArrayObject(_lista(pc)), ArrayObject(_lista(pr)[:tinha])):
            raise _divergente(f"o componente mudou na página {p} algo que não foi pedido.")
        certo = all(enxerto.iguais(_cru(pr, k), _cru(pn, k)) for k in _CONTEUDO) if conteudo \
            else enxerto.iguais(ArrayObject(_lista(pr)[tinha:]), ArrayObject(_lista(pn)[tinha_no_original:]))
        if not certo:
            raise _divergente(f"a página {p} do arquivo não ficou como o componente devolveu.")

    resto = Comparacao(zip(o.pages, n.pages), estrita=True)
    for p, (po, pn) in enumerate(zip(o.pages, n.pages), 1):
        fora = mudam if p in paginas else ()
        if not resto.iguais(_sem(po, "/Parent", *fora), _sem(pn, "/Parent", *fora)) \
                or p in paginas and not conteudo and not resto.iguais(ArrayObject(_lista(po)), ArrayObject(_lista(pn)[:len(_lista(po))])):
            raise _divergente(f"a página {p} mudou onde não devia.")
    if not resto.iguais(_sem(o.root_object, "/Pages"), _sem(n.root_object, "/Pages")) \
            or not all(resto.iguais(_cru(o.trailer, k), _cru(n.trailer, k)) for k in ("/Info", "/ID")):
        raise _divergente("algo fora das páginas mudou no arquivo.")


def _sem(d: DictionaryObject, *chaves: str) -> DictionaryObject:
    return DictionaryObject({NameObject(k): d.raw_get(k) for k in d if k not in chaves})


class Comparacao:
    """Compara objetos de dois arquivos pelo que eles contêm, seguindo as referências. As `paginas` correspondentes já entram ligadas:
    uma referência a uma delas só é igual à da outra. `estrita`: isso vale para todos os objetos, e o que era um só continua um só."""

    def __init__(self, paginas=(), *, estrita: bool = False) -> None:
        self._estrita, self._ida, self._volta, self._vistos = estrita, {}, {}, set()
        for a, b in paginas:
            self._ligar(_chave(a.indirect_reference), _chave(b.indirect_reference))

    def _ligar(self, a, b) -> None:
        self._ida[a], self._volta[b] = b, a

    def iguais(self, a, b) -> bool:
        pilha = [(a, b)]
        while pilha:
            a, b = pilha.pop()
            ambos = isinstance(a, IndirectObject) and isinstance(b, IndirectObject)
            if ambos:
                ka, kb = _chave(a), _chave(b)
                if ka in self._ida or kb in self._volta:
                    if self._ida.get(ka) != kb:
                        return False
                    continue
                if (ka, kb) in self._vistos:
                    continue
                self._vistos.add((ka, kb))
                if self._estrita:
                    self._ligar(ka, kb)
            x, y = _valor(a), _valor(b)
            if isinstance(x, DictionaryObject) and isinstance(y, DictionaryObject):
                if isinstance(x, StreamObject) != isinstance(y, StreamObject) or isinstance(x, StreamObject) and x._data != y._data:
                    return False
                if any(_cru(x if k in x else y, k) is not None for k in set(x) ^ set(y) if k != "/Length"):   # chave nula é o mesmo que nenhuma
                    return False
                pilha += [(x.raw_get(k), y.raw_get(k)) for k in x if k in y and k != "/Length"]   # /Length é do modo de gravar
            elif isinstance(x, ArrayObject) and isinstance(y, ArrayObject):
                if len(x) != len(y):
                    return False
                pilha += zip(list.__iter__(x), list.__iter__(y))
            elif isinstance(x, (int, float)) and isinstance(y, (int, float)):
                if not math.isclose(x, y, rel_tol=1e-7, abs_tol=1e-7):   # o pypdf grava os números com 8 algarismos
                    return False
            elif type(x) is not type(y) or x != y:
                return False
            if ambos:   # um PDF digitalizado é quase todo imagem: já comparada, ela sai da memória
                _soltar(a, x)
                _soltar(b, y)
        return True


def _chave(ref: IndirectObject) -> tuple[int, int]:
    return ref.idnum, ref.generation


def _valor(v):
    v = v.get_object() if v is not None else None
    return None if isinstance(v, NullObject) else v


def _soltar(ref: IndirectObject, o) -> None:
    if isinstance(o, StreamObject) and isinstance(ref.pdf, PdfReader):
        ref.pdf.resolved_objects.pop((ref.generation, ref.idnum), None)
