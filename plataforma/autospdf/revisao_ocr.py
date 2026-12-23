"""Revisão de OCR (PDF-21): a leitura com a confiança de cada palavra, as correções da pessoa e a conferência do resultado.

A leitura vem do PdfCraft com o Tesseract (`ocr_words`) e já chega aqui no formato da plataforma (ver
adaptadores.pdfcraft.validar_leitura): {"palavras", "suspeitas", "paginas": [{"pagina", "palavras": [{"texto", "caixa",
"confianca", "faixa", "suspeita"}], "media", "ja_na_pagina", "pulada"?}]}. Caixa = [x, y, largura, altura] em pontos, a
partir do canto superior esquerdo da página como é exibida.

As correções só dizem página, posição da palavra (1 em diante, na ordem da leitura) e texto; texto vazio remove a
palavra. A geometria nunca vem de fora: ao aplicar, o PdfCraft relê a página e usa as caixas da releitura, que precisa
coincidir com a leitura revisada (`coincidem`). Este módulo não importa o catálogo (o catálogo o importa).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

from pypdf import PdfReader
from pypdf.errors import LimitReachedError
from pypdf.generic import IndirectObject, StreamObject

from . import pdf_util
from .adaptadores.pdfcraft import PULADA_JA_TEM_TEXTO as JA_TEM_TEXTO, PULADA_SEM_IDIOMA as SEM_IDIOMA

MAX_CORRECOES = 65_536  # o mesmo teto do ocr_review_apply
MAX_TEXTO = 200
MAX_PAGINAS = 50  # páginas lidas por revisão: o OCR é lento e a tela mostra uma página por vez
MAX_OBJETOS = 5_000_000  # imagens e formulários percorridos na conferência, somados nos dois arquivos
MAX_BYTES_IMAGENS = 2_000_000_000  # imagens descomprimidas uma a uma na conferência, somadas nos dois arquivos
TOLERANCIA_PT = 0.5
IDIOMAS = (("pt", "Português"), ("pt+en", "Português e inglês"), ("en", "Inglês"), ("es", "Espanhol"))


class CorrecaoInvalida(ValueError):
    pass


def validar_correcoes(v) -> list[dict]:
    """Lista de {pagina, palavra, texto}: inteiros a partir de 1, texto curto e imprimível, cada palavra uma vez."""
    formato = CorrecaoInvalida("use uma lista de {pagina, palavra, texto}, com página e palavra a partir de 1.")
    if not isinstance(v, list) or len(v) > MAX_CORRECOES:
        raise formato
    vistos: set[tuple[int, int]] = set()
    saida = []
    for c in v:
        if not isinstance(c, dict) or set(c) != {"pagina", "palavra", "texto"}:
            raise formato
        pagina, palavra, texto = c["pagina"], c["palavra"], c["texto"]
        if type(pagina) is not int or type(palavra) is not int or not 1 <= pagina <= 100_000 or not 1 <= palavra <= MAX_CORRECOES \
                or not isinstance(texto, str):
            raise formato
        texto = unicodedata.normalize("NFC", texto.strip())
        if len(texto) > MAX_TEXTO or not texto.isprintable():
            raise CorrecaoInvalida(f"cada palavra corrigida tem até {MAX_TEXTO} caracteres, sem quebra de linha nem caracteres de controle.")
        if (pagina, palavra) in vistos:
            raise CorrecaoInvalida(f"a palavra {palavra} da página {pagina} aparece mais de uma vez.")
        vistos.add((pagina, palavra))
        saida.append({"pagina": pagina, "palavra": palavra, "texto": texto})
    return sorted(saida, key=lambda c: (c["pagina"], c["palavra"]))


def conferir_posicoes(leitura: dict, correcoes: list[dict]) -> None:
    """Cada correção precisa apontar para uma palavra que existe na leitura revisada."""
    por_pagina = {p["pagina"]: len(p["palavras"]) for p in leitura["paginas"] if not p.get("pulada")}
    for c in correcoes:
        n = por_pagina.get(c["pagina"])
        if n is None:
            raise CorrecaoInvalida(f"a página {c['pagina']} não foi lida nesta revisão.")
        if c["palavra"] > n:
            raise CorrecaoInvalida(f"a página {c['pagina']} tem {n} palavra(s) na leitura; não existe a palavra {c['palavra']}.")


def lidas(leitura: dict) -> list[dict]:
    return [p for p in leitura["paginas"] if not p.get("pulada")]


def resumo(leitura: dict, idioma: str) -> dict:
    """O que vai para o resultado do trabalho (visível nas listas): só contagens, nunca o texto lido."""
    confiancas = [w["confianca"] for p in lidas(leitura) for w in p["palavras"] if w["confianca"] is not None]
    return {"palavras": leitura["palavras"], "suspeitas": leitura["suspeitas"], "paginas_lidas": len(lidas(leitura)),
            "paginas_puladas": len(leitura["paginas"]) - len(lidas(leitura)), "idioma": idioma,
            "media": round(sum(confiancas) / len(confiancas), 1) if confiancas else None}


def relatorio(leitura: dict, *, versao_id: str, idioma: str, paginas: str, ferramenta: str) -> dict:
    """O relatório cifrado: a leitura inteira, servida só a quem pediu, e a base da aplicação."""
    return {"tipo": "revisao_ocr", "versao_id": str(versao_id), "idioma": idioma, "paginas_pedidas": paginas or "",
            "ferramenta": ferramenta, "palavras": leitura["palavras"], "suspeitas": leitura["suspeitas"],
            "paginas": leitura["paginas"]}


def leitura_do_relatorio(rel: dict) -> dict:
    return {"palavras": rel["palavras"], "suspeitas": rel["suspeitas"], "paginas": rel["paginas"]}


def coincidem(revisada: dict, releitura: dict, tolerancia: float = TOLERANCIA_PT) -> bool:
    """A releitura feita ao aplicar tem as mesmas páginas, palavras, textos e caixas (dentro da tolerância)?"""
    a = {p["pagina"]: p for p in revisada["paginas"]}
    b = {p["pagina"]: p for p in releitura["paginas"]}
    if set(a) != set(b):
        return False
    for n, p in a.items():
        q = b[n]
        if bool(p.get("pulada")) != bool(q.get("pulada")) or len(p["palavras"]) != len(q["palavras"]):
            return False
        for w, x in zip(p["palavras"], q["palavras"]):
            if w["texto"] != x["texto"] or any(abs(i - j) > tolerancia for i, j in zip(w["caixa"], x["caixa"])):
                return False
    return True


def _sem_espacos(texto: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", texto or ""))


class _Incompleta(Exception):
    """A conferência das imagens passou dos limites."""


class _Imagens:
    """Imagens desenhadas em cada página de um PDF, inclusive dentro de formulários XObject. Cada imagem é resumida uma vez
    e o leitor não fica com a cópia descomprimida."""

    def __init__(self, gastos: dict[str, int]) -> None:
        self._gastos = gastos  # somados nos dois arquivos comparados
        self._por_recursos: dict[int, tuple[object, list]] = {}
        self._resumos: dict[tuple[int, bool], str] = {}

    def _gastar(self, tipo: str, n: int, teto: int) -> None:
        self._gastos[tipo] = self._gastos.get(tipo, 0) + n
        if self._gastos[tipo] > teto:
            raise _Incompleta

    def da_pagina(self, pagina) -> list:
        recursos = pagina.get("/Resources")
        recursos = recursos.get_object() if recursos is not None else None
        xobjs = recursos.get("/XObject") if recursos is not None else None
        xobjs = xobjs.get_object() if xobjs is not None else None
        if xobjs is None:
            return []
        if id(xobjs) not in self._por_recursos:  # páginas digitalizadas costumam compartilhar o mesmo dicionário
            self._por_recursos[id(xobjs)] = (xobjs, self._percorrer(xobjs))
        return self._por_recursos[id(xobjs)][1]

    def _percorrer(self, xobjs) -> list:
        vistos: set[int] = set()
        saida, pilha = [], [xobjs]
        while pilha:
            atual = pilha.pop()
            self._gastar("objetos", len(atual), MAX_OBJETOS)
            for ref in atual.values():
                chave = ref.idnum if isinstance(ref, IndirectObject) else id(ref)
                if chave in vistos:
                    continue
                vistos.add(chave)
                o = ref.get_object()
                if o.get("/Subtype") == "/Image":
                    saida.append(o)
                elif o.get("/Subtype") == "/Form":
                    recursos = o.get("/Resources")
                    recursos = recursos.get_object() if recursos is not None else None
                    internos = recursos.get("/XObject") if recursos is not None else None
                    if internos is not None:
                        pilha.append(internos.get_object())
        return saida

    def resumos(self, imagens: list, *, descomprimir: bool) -> list[str]:
        saida = []
        for o in imagens:
            chave = (id(o), descomprimir)
            if chave not in self._resumos:
                self._resumos[chave] = self._descomprimida(o) if descomprimir else _gravada(o)
            saida.append(self._resumos[chave])
        return sorted(saida)

    def _descomprimida(self, o) -> str:
        try:
            dados = o.get_data()
        except LimitReachedError:
            raise _Incompleta from None
        o.decoded_self = None
        self._gastar("bytes", len(dados), MAX_BYTES_IMAGENS)
        return hashlib.sha256(dados).hexdigest()


def _gravada(o) -> str:
    """Resumo da imagem como está no arquivo: dados ainda comprimidos e a forma de descomprimi-los. Iguais aqui, são iguais
    depois de abertas; a tabela à parte do JBIG2 entra pelo conteúdo, porque o número do objeto muda ao salvar."""
    h = hashlib.sha256()

    def somar(v, nivel: int = 0) -> None:
        v = v.get_object() if v is not None else None
        if nivel > 4:
            raise _Incompleta
        if isinstance(v, StreamObject):
            h.update(b"fluxo %d " % len(v._data) + v._data)
        elif isinstance(v, dict):
            h.update(b"dic %d " % len(v))
            for k in sorted(v):
                h.update(repr(str(k)).encode())
                somar(v[k], nivel + 1)
        elif isinstance(v, list):
            h.update(b"lista %d " % len(v))
            for x in v:
                somar(x, nivel + 1)
        else:
            h.update(repr(v).encode())

    somar(o.get("/Filter"))
    somar(o.get("/DecodeParms"))
    h.update(o._data)
    return h.hexdigest()


def _pagina_com_imagem_trocada(a: PdfReader, b: PdfReader) -> int | None:
    """Número da primeira página cujas imagens mudaram. Só descomprime o que foi gravado de outra forma."""
    gastos: dict[str, int] = {}
    de_a, de_b = _Imagens(gastos), _Imagens(gastos)
    iguais: set[tuple[int, int]] = set()
    for i, (pa, pb) in enumerate(zip(a.pages, b.pages), 1):
        ia, ib = de_a.da_pagina(pa), de_b.da_pagina(pb)
        if (id(ia), id(ib)) in iguais or not (ia or ib):
            continue
        if len(ia) != len(ib) or (de_a.resumos(ia, descomprimir=False) != de_b.resumos(ib, descomprimir=False)
                                  and de_a.resumos(ia, descomprimir=True) != de_b.resumos(ib, descomprimir=True)):
            return i
        iguais.add((id(ia), id(ib)))
    return None


def conferir(original: bytes, novo: bytes, leitura: dict, correcoes: list[dict]) -> dict:
    """Conferência independente do PDF revisado, feita com pypdf (outro leitor, não o PdfCraft):
    mesmas páginas, imagens das páginas intactas (a camada de texto não muda a aparência), texto nas páginas lidas
    e cada palavra corrigida presente no texto extraído da sua página."""
    a, b = PdfReader(pdf_util.como_arquivo(original)), PdfReader(pdf_util.como_arquivo(novo))
    if len(a.pages) != len(b.pages):
        return {"estado": "divergente", "motivo": "o número de páginas mudou."}
    try:
        trocada = _pagina_com_imagem_trocada(a, b)
    except _Incompleta:
        return {"estado": "incompleta", "motivo": "o PDF tem imagens demais, ou grandes demais, para a conferência terminar."}
    if trocada:
        return {"estado": "divergente", "motivo": f"a imagem da página {trocada} mudou."}
    removidas = {(c["pagina"], c["palavra"]) for c in correcoes if not c["texto"]}
    textos: dict[int, str] = {}
    for p in lidas(leitura):
        restantes = len(p["palavras"]) - sum(1 for (pg, _) in removidas if pg == p["pagina"])
        textos[p["pagina"]] = _sem_espacos(b.pages[p["pagina"] - 1].extract_text())
        if restantes > 0 and not textos[p["pagina"]]:
            return {"estado": "divergente", "motivo": f"a página {p['pagina']} ficou sem texto pesquisável."}
    for c in correcoes:
        if c["texto"] and _sem_espacos(c["texto"]) not in textos.get(c["pagina"], ""):
            return {"estado": "divergente", "motivo": f"uma correção da página {c['pagina']} não aparece no texto do PDF."}
    return {"estado": "conferida", "paginas": len(b.pages), "paginas_com_texto": len(textos),
            "corrigidas": sum(1 for c in correcoes if c["texto"]), "removidas": len(removidas)}
