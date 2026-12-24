"""O que uma página retirada deixaria dentro do arquivo (ADR 91).

Tirar a página da lista não a tira do PDF: um link, um artigo, a árvore de acessibilidade ou um campo de outra página ainda apontam para ela, e
quem grava o arquivo leva junto tudo o que é apontado. A página não aparece, mas o conteúdo é recuperável. O mesmo vale para as imagens, quando
as páginas usam uma lista só (é como o LibreOffice grava)."""

from __future__ import annotations

import re
from collections.abc import Iterator

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject, NullObject, PdfObject, StreamObject

_NOME = re.compile(rb"/([^\x00\t\n\x0c\r ()<>\[\]{}/%]+)")
_CODIGO = re.compile(rb"#([0-9A-Fa-f]{2})")
_TEXTOS = ("/ActualText", "/Alt", "/E", "/T")   # o que a árvore de acessibilidade diz do conteúdo
_NIVEIS = 64


def _valor(d: DictionaryObject, chave: str):
    v = d.get(chave)
    return v.get_object() if v is not None else None


def _refs(lista) -> set[int]:
    return {x.idnum for x in lista if isinstance(x, IndirectObject)} if isinstance(lista, ArrayObject) else set()


class _Ficam:
    """As páginas da lista e as anotações delas, pelo número do objeto."""

    def __init__(self, doc: PdfReader | PdfWriter) -> None:
        self.paginas: set[int] = set()
        self.anotacoes: set[int] = set()
        for p in doc.pages:
            self.paginas.add(p.indirect_reference.idnum)
            self.anotacoes |= _refs(_valor(p, "/Annots"))

    def sobra(self, numero: int, o: PdfObject | None) -> bool:
        """Página fora da lista, ou anotação (link, comentário, caixa de formulário) que não está em nenhuma página da lista."""
        if not isinstance(o, DictionaryObject) or isinstance(o, StreamObject):
            return False
        tipo = _valor(o, "/Type")
        # sem /Type, o que diz que é página é o /Contents: nela é um fluxo ou uma lista, e numa anotação é um texto
        if tipo == "/Page" or (tipo is None and isinstance(_valor(o, "/Contents"), (StreamObject, ArrayObject))):
            return numero not in self.paginas
        return "/Rect" in o and _valor(o, "/Subtype") not in (None, "/Popup") and numero not in self.anotacoes and not _de_assinatura(o)


def _de_assinatura(campo: DictionaryObject) -> bool:
    """A assinatura invisível não precisa estar numa página."""
    for _ in range(_NIVEIS):
        tipo = _valor(campo, "/FT")
        if tipo is not None:
            return tipo == "/Sig"
        campo = _valor(campo, "/Parent")
        if not isinstance(campo, DictionaryObject):
            break
    return False


def _imagens_sem_uso(doc: PdfReader | PdfWriter) -> Iterator[tuple[DictionaryObject, list[str]]]:
    """De cada lista de imagens, os nomes que nenhuma página da lista usa. Na dúvida, a lista não aparece aqui."""
    listas: dict[int, tuple[DictionaryObject, set[str]]] = {}
    for p in doc.pages:
        recursos = _valor(p, "/Resources")
        imagens = _valor(recursos, "/XObject") if isinstance(recursos, DictionaryObject) else None
        if not isinstance(imagens, DictionaryObject) or not imagens:
            continue
        _, usados = listas.setdefault(id(imagens), (imagens, set()))
        try:
            conteudo = p.get_contents()
            nomes = set(_NOME.findall(conteudo.get_data())) if conteudo is not None else set()
        except Exception:   # conteúdo ilegível ou grande demais: não dá para saber o que ele usa
            usados.update(imagens)
            continue
        usados.update("/" + _CODIGO.sub(lambda m: bytes([int(m[1], 16)]), nome).decode("utf-8", "replace") for nome in nomes)
        if any(_usa_a_da_pagina(recursos, chave) for chave in ("/XObject", "/Pattern", "/Font")) or _anotacao_sem_lista(p):
            usados.update(imagens)
    for imagens, usados in listas.values():
        if fora := [nome for nome in imagens if nome not in usados]:
            yield imagens, fora


def _usa_a_da_pagina(recursos: DictionaryObject, chave: str) -> bool:
    """Formulário, padrão ou fonte desenhada sem lista própria usa a da página, e o que ele pede não está no conteúdo dela."""
    itens = _valor(recursos, chave)
    for item in (_valor(itens, nome) for nome in itens) if isinstance(itens, DictionaryObject) else ():
        if isinstance(item, DictionaryObject) and "/Resources" not in item and (
                _valor(item, "/Subtype") in ("/Form", "/Type3") or _valor(item, "/PatternType") == 1):
            return True
    return False


def _anotacao_sem_lista(pagina: DictionaryObject) -> bool:
    """O desenho de uma anotação também é um formulário, e o que não tem lista própria usa a da página."""
    anotacoes = _valor(pagina, "/Annots")
    for a in anotacoes if isinstance(anotacoes, ArrayObject) else ():
        a = a.get_object()
        desenhos = _valor(a, "/AP") if isinstance(a, DictionaryObject) else None
        pilha = [_valor(desenhos, c) for c in desenhos] if isinstance(desenhos, DictionaryObject) else []
        for d in pilha:
            if isinstance(d, StreamObject):
                if "/Resources" not in d:
                    return True
            elif isinstance(d, DictionaryObject) and len(pilha) < 1000:   # um desenho para cada estado, como marcado e desmarcado
                pilha.extend(_valor(d, c) for c in d)
    return False


def ha(leitor: PdfReader) -> bool:
    """Se o arquivo guarda algo de uma página que não está na lista."""
    ficam = _Ficam(leitor)
    for numero in sorted({n for tabela in leitor.xref.values() for n in tabela} | set(leitor.xref_objStm)):
        ref = IndirectObject(numero, 0, leitor)
        try:
            o = leitor.get_object(ref)
        except Exception:   # um número da tabela que não leva a objeto nenhum
            continue
        if isinstance(o, StreamObject):
            leitor.resolved_objects.pop((0, numero), None)   # não guarda na memória as imagens do arquivo inteiro
        elif ficam.sobra(numero, o):
            return True
    return next(_imagens_sem_uso(leitor), None) is not None


def tirar(escritor: PdfWriter) -> None:
    """Tira do documento o que não é das páginas da lista. O que apontava para lá passa a não apontar para nada."""
    ficam, objetos = _Ficam(escritor), escritor._objects
    fora = {n for n, o in enumerate(objetos, 1) if ficam.sobra(n, o)}
    _limpar_estrutura(escritor, ficam)
    for n in list(fora):
        _tirar_do_campo(escritor, n, fora)
    for imagens, nomes in list(_imagens_sem_uso(escritor)):
        for nome in nomes:
            del imagens[nome]
    for n in fora:
        objetos[n - 1] = NullObject()
    alcancados = escritor._find_reachable_objects()
    for n in range(1, len(objetos) + 1):
        if n not in alcancados:
            objetos[n - 1] = None


def _tirar_do_campo(escritor: PdfWriter, numero: int, fora: set[int]) -> None:
    """O valor fica no campo, e não na caixa: o campo que perde todas as caixas sai também."""
    o = escritor._objects[numero - 1]
    for _ in range(_NIVEIS):
        if not isinstance(o, DictionaryObject) or _valor(o, "/Type") == "/Page":
            return
        ref, pai = o.indirect_reference, _valor(o, "/Parent")
        formulario = _valor(escritor.root_object, "/AcroForm")
        dono, chave = (pai, "/Kids") if isinstance(pai, DictionaryObject) else (formulario, "/Fields")
        lista = _valor(dono, chave) if isinstance(dono, DictionaryObject) else None
        if not isinstance(lista, ArrayObject) or ref is None:
            return
        dono[NameObject(chave)] = ArrayObject(x for x in lista if not (isinstance(x, IndirectObject) and x.idnum == ref.idnum))
        if dono is formulario or dono[chave]:
            return
        if dono.indirect_reference is not None:
            fora.add(dono.indirect_reference.idnum)
        o = dono


def _limpar_estrutura(escritor: PdfWriter, ficam: _Ficam) -> None:
    """Na árvore de acessibilidade, tira o texto que descreve só páginas retiradas. O item continua, sem dizer nada."""
    raiz = _valor(escritor.root_object, "/StructTreeRoot")
    if not isinstance(raiz, DictionaryObject):
        return
    paginas: dict[int, set[int]] = {}   # de cada item, as páginas dele e dos que estão dentro
    vistos, pilha = {id(raiz)}, [(raiz, False)]
    while pilha:
        item, voltando = pilha.pop()
        filhos = _valor(item, "/K")
        filhos = [f.get_object() if isinstance(f, IndirectObject) else f for f in filhos] if isinstance(filhos, ArrayObject) else [filhos]
        filhos = [f for f in filhos if isinstance(f, DictionaryObject)]
        if not voltando:
            pilha.append((item, True))
            for f in filhos:
                if id(f) not in vistos:
                    vistos.add(id(f))
                    pilha.append((f, False))
            continue
        delas = paginas.setdefault(id(item), set())
        propria = item.raw_get("/Pg") if "/Pg" in item else None
        if isinstance(propria, IndirectObject):
            delas.add(propria.idnum)
        for f in filhos:
            delas |= paginas.get(id(f), set())
        if delas and not delas & ficam.paginas:
            for chave in _TEXTOS:
                if chave in item:
                    del item[chave]
