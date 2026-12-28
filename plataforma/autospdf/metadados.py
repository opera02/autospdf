"""Editar metadados: o que vai ao núcleo, a conferência do que ficou gravado e a verdade sobre a segunda cópia da ficha.

Um PDF pode guardar a ficha duas vezes: no dicionário de informações, que é o que o núcleo muda, e num bloco XMP, que ele deixa como está. Apagar um
campo é mandá-lo vazio: o que não é mandado fica como estava."""

from __future__ import annotations

import html
import json
import re

from pypdf import PdfReader

from . import ferramentas_pdf, pdf_util

MAX_EXTRAS = 50
MAX_XMP = 4_000_000
# parâmetro: (rótulo, chave no PDF, nomes no XMP)
CAMPOS = {"titulo": ("Título", "/Title", ("dc:title",)), "autor": ("Autor", "/Author", ("dc:creator",)), "assunto": ("Assunto", "/Subject", ("dc:description",)),
          "palavras_chave": ("Palavras-chave", "/Keywords", ("pdf:Keywords", "dc:subject")),
          "programa_origem": ("Programa de origem", "/Creator", ("xmp:CreatorTool",)), "gerador_pdf": ("Gerador do PDF", "/Producer", ("pdf:Producer",))}
# O núcleo pula calado o campo extra com um destes nomes.
_RESERVADOS = {"author", "creationdate", "creator", "keywords", "moddate", "modificationdate", "producer", "subject", "title", "trapped"}
_NOME = re.compile(r"[^\W\d_][\w .\-]{0,59}")
_ESPACOS = re.compile("[\t\u00a0\u2000-\u200a\u202f\u205f\u3000]")   # os que vêm do Word e de páginas da internet


def extras(texto: str) -> list[tuple[str, str]]:
    """As linhas "Nome: valor". ValueError com o motivo, pronto para a tela e sem repetir o que foi digitado."""
    saida: dict[str, str] = {}
    for i, linha in enumerate(texto.split("\n"), 1):
        if not linha.strip():
            continue
        nome, sinal, valor = (x.strip() for x in _ESPACOS.sub(" ", linha).partition(":"))
        if not sinal or not valor or not _NOME.fullmatch(nome):
            raise ValueError(f"linha {i}: use “Nome: valor”. O nome começa com letra e tem até 60 letras, números, espaços, pontos ou hifens.")
        if not valor.isprintable():
            raise ValueError(f"linha {i}: o valor tem um caractere que não aparece e não pode ser gravado. Digite o valor em vez de colar.")
        if nome.lower() in _RESERVADOS:
            raise ValueError(f"linha {i}: esse nome já é de um campo próprio do PDF. Use o campo certo da lista.")
        if nome in saida:
            raise ValueError(f"linha {i}: esse nome apareceu duas vezes.")
        saida[nome] = valor
    if len(saida) > MAX_EXTRAS:
        raise ValueError(f"use no máximo {MAX_EXTRAS} campos.")
    return list(saida.items())


def problema(params: dict) -> str | None:
    try:
        extras(params.get("campos_extras") or "")
    except ValueError as e:
        return f"“Outros campos”, {e}"
    for nome in params.get("apagar") or ():
        if params.get(nome):
            return f"“{CAMPOS[nome][0]}” está preenchido e também marcado para apagar. Escolha um dos dois."
    return None


def campos(params: dict) -> list[tuple[str, str]]:
    """O que o catálogo não manda sozinho: os campos a apagar e os extras."""
    saida = [(_CAMPO_NUCLEO[nome], "") for nome in params.get("apagar") or ()]
    if novos := extras(params.get("campos_extras") or ""):
        saida.append(("allRequestParams", json.dumps({k: v for i, (nome, valor) in enumerate(novos, 1)
                                                      for k, v in ((f"customKey{i}", nome), (f"customValue{i}", valor))}, ensure_ascii=False)))
    return saida


_CAMPO_NUCLEO = {"titulo": "title", "autor": "author", "assunto": "subject", "palavras_chave": "keywords", "programa_origem": "creator", "gerador_pdf": "producer"}


def conferir(pdf: bytes, params: dict) -> dict:
    """Lê a ficha do resultado com outro leitor. Campo que não ficou como pedido descarta o resultado."""
    try:
        leitor = PdfReader(pdf_util.como_arquivo(pdf), strict=False)
        info = {k: str(v) for k, v in (leitor.metadata or {}).items()}
        xmp = _xmp(leitor)
    except Exception:   # o núcleo abre arquivos que o pypdf não lê
        return {"estado": "nao_verificada", "observacoes": ["Não foi possível reler a ficha do arquivo para conferir. Veja em “Propriedades do PDF”."]}
    if params.get("remover_todos"):
        if any(v.strip() for v in info.values()) or xmp:
            raise _divergente()
        digitou = any(params.get(n) for n in (*CAMPOS, "campos_extras"))
        return {"estado": "conferida", "leitor": "pypdf", "resumo": "Todos os metadados foram removidos.",
                "avisos": ["O que você digitou nos campos não foi gravado, porque “Remover todos os metadados” estava marcado."] if digitou else []}
    apagados = list(params.get("apagar") or ())
    pedidos = {n: params[n] for n in CAMPOS if params.get(n)}
    novos = extras(params.get("campos_extras") or "")
    if (any(info.get(CAMPOS[n][1], "").strip() != v.strip() for n, v in pedidos.items()) or any(info.get(CAMPOS[n][1], "").strip() for n in apagados)
            or any(info.get("/" + nome, "").strip() != valor for nome, valor in novos)):
        raise _divergente()
    partes = [f"{verbo}: {', '.join(nomes)}." for verbo, nomes in (("Gravado", [CAMPOS[n][0] for n in pedidos] + [nome for nome, _ in novos]),
                                                                  ("Apagado", [CAMPOS[n][0] for n in apagados])) if nomes]
    velhos = [CAMPOS[n][0] for n in (*pedidos, *apagados) if any(v and _limpo(v) != _limpo(pedidos.get(n, "")) for v in _valores(xmp, CAMPOS[n][2]))]
    avisos = [f"O arquivo tem uma segunda cópia da ficha (XMP), que esta ferramenta não muda. Nela continua outro valor em: {', '.join(velhos)}. "
              "Alguns programas mostram essa cópia. Para tirá-la, use “Sanitizar” com “Remover metadados XMP”."] if velhos else []
    return {"estado": "conferida", "leitor": "pypdf", "resumo": " ".join(partes) or "Nenhum campo mudou.", "avisos": avisos}


def _divergente() -> ferramentas_pdf.ErroPdf:
    return ferramentas_pdf.ErroPdf("conferencia_divergente", "A conferência independente achou na ficha do resultado um valor diferente do pedido. Ele foi descartado.")


def _xmp(leitor: PdfReader) -> str:
    bloco = leitor.trailer["/Root"].get_object().get("/Metadata")
    return como_texto(bloco.get_object().get_data()[:MAX_XMP]) if bloco is not None else ""


def como_texto(dados: bytes) -> str:
    if dados[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return dados.decode("utf-16", "replace")
    return dados.decode("utf-8", "replace")


def _limpo(texto: str) -> str:
    return re.sub(r"[\s,;]+", " ", texto).strip().lower()


def _valores(xmp: str, nomes: tuple[str, ...]) -> list[str]:
    """O valor de cada nome, escrito como elemento ou como atributo. Lido como texto: um XML hostil não chega a ser interpretado."""
    saida = []
    for nome in nomes:
        i = xmp.find(f"<{nome}")
        for _ in range(100):   # um bloco hostil repete o nome sem fechar, e cada busca vai até o fim dele
            if i < 0:
                break
            abre, fecha = xmp.find(">", i), xmp.find(f"</{nome}>", i)
            if abre < 0:
                break
            if fecha > abre and xmp[abre - 1] != "/":
                itens = re.split(r"<[^<>]*>", xmp[abre + 1:fecha])
                saida.append(html.unescape(" ".join(x for x in itens if x.strip())).strip())
            i = xmp.find(f"<{nome}", abre)
        for aspas in "\"'":
            i = xmp.find(f"{nome}={aspas}")
            if i >= 0:
                inicio = i + len(nome) + 2
                fim = xmp.find(aspas, inicio)
                saida.append(html.unescape(xmp[inicio:fim]).strip() if fim > 0 else "")
    return saida
