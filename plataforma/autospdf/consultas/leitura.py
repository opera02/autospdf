"""O que as pesquisas dos tribunais têm em comum: abrir a resposta, achar um campo, tirar só a ementa e montar o item (VER-01, ADR 92 e 110).

As fontes devolvem muito mais do que o que se quer conferir (partes, advogados, a decisão inteira). O que não está em `montar_item` não passa.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
from typing import Any

from lxml import etree
from lxml import html as lh

from ..cabecalhos import hoje
from .stj import data_iso, formato, limpo, sem_acento

NUMERO = re.compile(r"(\d{7})-(\d\d)\.(\d{4})\.(\d)\.(\d\d)\.(\d{4})", re.A)
_BRASILIA = dt.timezone(dt.timedelta(hours=-3))
_PRIMEIRO_GRAU = re.compile(r"\b(?:varas?|juizados?|juizo|upj|foro)\b")
_COLEGIADO = re.compile(r"\b(?:turmas?|camaras?|secao|pleno|recursa(?:l|is))\b")
_TITULO = re.compile(r"^(?:Desembargador|Des|Ju[ií]z|Juíza|Juiza|Min(?:istr[oa])?)(?:a|\(a\))?\.?(?: Federal)?(?: Convocad[oa])?(?: do Trabalho)? ", re.I)
# A ementa vem no meio do acórdão: depois do cabeçalho, que tem o nome das partes, e antes do julgamento, que também tem.
_EMENTA = re.compile(r"\bE ?M ?E ?N ?T ?A\b[\s:.–-]*|\bEmenta(?: ?:\s*|\s+(?=[A-ZÀ-Ú]{3}))")
_SEM_TITULO = re.compile(r"\bACÓRDÃO\s+(?!E ?M ?E ?N ?T ?A\b)(?=[A-ZÀ-Ú]{3}[^a-z]{20})(.{40,20000}?)(?=\bVistos, relatados)", re.S)       # o TJBA não põe o título
_FIM_DA_EMENTA = re.compile(r"\bA ?C ?[ÓO] ?R ?D ?[ÃA] ?O\b(?=[\s:.–-]*(?:(?i:vistos|acordam|acorda|decide|relatados|por unanimidade|[aà] unanimidade|os? desembargador|"
                            r"os? ju[ií]z|(?:[ao]s? )?(?:egr[ée]gi[ao] )?(?:\d{1,2}ª )?(?:\w{4,9} )?(?:turma|c[âa]mara|se[çc][ãa]o|tribunal))\b|$))"
                            r"|\bA ?C ?O ?R ?D ?A ?M\b|\bR ?E ?L ?A ?T ?[ÓO] ?R ?I ?O\b|\bV ?O ?T ?O\b(?=\s+[A-ZÀ-Ú]|$)|(?i:\bvistos,? (?:e )?relatados|\bvistos etc)")


def montar_item(numero: str, tribunal: str, **campos: str) -> dict:
    return dict.fromkeys(("classe", "orgao", "relator", "julgado_em", "publicado_em", "ementa", "grau", "link"), "") \
        | {"numero": numero, "tribunal": tribunal} | campos


def em_segredo(item: dict) -> dict:
    return item | {"ementa": "", "orgao": ""}


def fala_de_segredo(texto: str) -> bool:
    return "segredo de justica" in sem_acento(texto)


def so_algarismos(numero: str) -> str:
    return re.sub(r"[^0-9]", "", numero)


def do_primeiro_grau(orgao: str) -> bool:
    """A "5ª Turma Recursal dos Juizados Especiais" julga recurso: não é o juizado."""
    nome = sem_acento(orgao)
    return bool(_PRIMEIRO_GRAU.search(nome) and not _COLEGIADO.search(nome))


def sem_titulo(nome: str) -> str:
    return _TITULO.sub("", nome)


def distintos(itens: list[dict]) -> list[dict]:
    """O mesmo julgado publicado duas vezes sai uma vez só."""
    return [x for i, x in enumerate(itens) if x not in itens[:i]]


def grau(orgao: str) -> str:
    """"2º grau" para câmara ou turma do tribunal; vazio para turma recursal, que não é nem uma coisa nem outra."""
    if do_primeiro_grau(orgao):
        return "1º grau"
    return "" if not orgao or "recursa" in sem_acento(orgao) or "uniformiza" in sem_acento(orgao) else "2º grau"


def passada(iso: str) -> str:
    """A data, se já chegou. Há acórdão publicado em 2026 com julgamento em 2028: a data que a fonte errou não serve para desmentir o documento."""
    return iso if iso and iso <= hoje().isoformat() else ""


def ler_objeto(dados: bytes, fonte: str) -> dict:
    try:
        d = json.loads(dados)
    except (ValueError, RecursionError):
        d = None
    if not isinstance(d, dict):
        raise formato(fonte)
    return d


def ler_pagina(dados: bytes, fonte: str) -> Any:
    """A codificação declarada não vale: o TJPR diz ISO-8859-1 e manda UTF-8."""
    try:
        texto = dados.decode("utf-8")
    except UnicodeDecodeError:
        texto = dados.decode("cp1252", "replace")
    try:
        return lh.document_fromstring(texto.replace("\0", "").encode("utf-8"), parser=lh.HTMLParser(encoding="utf-8", no_network=True))
    except (etree.ParserError, etree.XMLSyntaxError, ValueError, AssertionError):
        raise formato(fonte) from None


def texto_do_html(bruto: Any) -> str:
    """O texto que se vê num pedaço de HTML: os acórdãos trazem estilos do Word e comentários no meio."""
    if not isinstance(bruto, str) or not bruto.strip():
        return ""
    try:
        no = lh.fragment_fromstring(bruto.replace("\0", ""), create_parent="div", parser=lh.HTMLParser(no_network=True))
    except (etree.ParserError, etree.XMLSyntaxError, ValueError, AssertionError):
        return ""
    etree.strip_elements(no, "style", "script", etree.Comment, with_tail=False)
    return " ".join(" ".join(no.itertext()).split())


def so_a_ementa(texto: str) -> str:
    """O pedaço entre o título "EMENTA" e o que vem depois dela. Quando não se sabe onde ela está, não sai nada."""
    titulo, sem_titulo_nenhum = _EMENTA.search(texto), _SEM_TITULO.search(texto)
    if sem_titulo_nenhum and not (titulo and titulo.start() < sem_titulo_nenhum.start()):       # a palavra "ementa" também aparece dentro delas
        return limpo(sem_titulo_nenhum[1])
    if not titulo:
        return ""
    resto = texto[titulo.end():]
    fim = _FIM_DA_EMENTA.search(resto)
    return limpo(resto[:fim.start()] if fim else resto).strip()


def _sem_enfeite(texto: str) -> str:
    """Minúsculas e sem acento, letra por letra: o que está na posição 10 continua na posição 10."""
    return "".join(unicodedata.normalize("NFD", c)[0].lower()[0] for c in texto)


def sem_nomes(texto: str, nomes: list) -> str:
    """O texto com o nome de cada pessoa ou empresa da lista trocado por […]."""
    baixo = _sem_enfeite(texto)
    for nome in sorted({" ".join(_sem_enfeite(n).split()) for n in nomes if isinstance(n, str)}, key=len, reverse=True):
        if " " in nome:
            for m in reversed(list(re.finditer(rf"(?<!\w){re.escape(nome)}(?!\w)", baixo))):
                texto, baixo = f"{texto[:m.start()]}[…]{texto[m.end():]}", f"{baixo[:m.start()]}[…]{baixo[m.end():]}"
    return texto


def da_classe(no: Any, classe: str) -> list:
    return no.xpath(".//*[contains(concat(' ', normalize-space(@class), ' '), $c)]", c=f" {classe} ")


def campo(no: Any, rotulo: str) -> str:
    """O texto que vem depois de `rotulo` (sem acento, em minúsculas): no mesmo pedaço de texto ou no seguinte."""
    pedacos = [t for t in (" ".join(str(p).split()) for p in no.itertext()) if t]
    for i, t in enumerate(pedacos):
        nome, dois_pontos, valor = t.partition(":")
        if dois_pontos and sem_acento(nome).strip() == rotulo:
            return limpo(valor or "".join(pedacos[i + 1:i + 2]), 200)
    return ""


def dia_em_brasilia(texto: Any) -> str:
    try:
        return dt.datetime.fromisoformat(texto).astimezone(_BRASILIA).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return ""


def dia_de_ms(instante: Any) -> str:
    """O dia de Brasília de um instante em milissegundos."""
    try:
        return dt.datetime.fromtimestamp(instante / 1000, _BRASILIA).date().isoformat() if type(instante) is int else ""
    except (OSError, OverflowError, ValueError):
        return ""


def data(texto: Any) -> str:
    """`data_iso`, sem a que ainda não chegou."""
    return passada(data_iso(texto))
