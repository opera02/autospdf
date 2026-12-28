"""Cabeçalho e rodapé (PDF-34): do pedido da pessoa ao pedido do PdfCraft, e a conferência do resultado."""
from __future__ import annotations

import datetime as dt
import unicodedata

from .ferramentas_pdf import ErroPdf, texto_por_pagina

CAMPOS = {"cabecalho_esquerda": "header_left", "cabecalho_centro": "header_center", "cabecalho_direita": "header_right",
          "rodape_esquerda": "footer_left", "rodape_centro": "footer_center", "rodape_direita": "footer_right"}
BRASILIA = dt.timezone(dt.timedelta(hours=-3))  # sem horário de verão desde 2019


def hoje(agora: dt.datetime | None = None) -> dt.date:
    """O dia em Brasília. O contêiner anda em UTC: das 21h à meia-noite, ele já está no dia seguinte."""
    return (agora or dt.datetime.now(dt.timezone.utc)).astimezone(BRASILIA).date()


def problema(params: dict) -> str | None:
    """Motivo para recusar os textos do pedido, ou None."""
    textos = [params.get(c, "") for c in CAMPOS]
    if not any(t.strip() for t in textos):
        return "Escreva ao menos um dos textos do cabeçalho ou do rodapé."
    for t in textos:
        if "\n" in t or "\r" in t or not t.isprintable():
            return "Cada texto precisa caber em uma linha, sem quebras nem caracteres de controle."
        if "<<" in t or "<{" in t:
            return "Os textos não podem ter “<<” nem “<” antes de uma chave."
        for c in t:
            try:
                c.encode("cp1252")
            except UnicodeEncodeError:
                return f"A fonte do cabeçalho não tem o caractere “{c}”."
    return None


def _faixas(paginas: list[int]) -> list[list[int]]:
    faixas: list[list[int]] = []
    for p in paginas:
        if faixas and faixas[-1][1] == p - 1:
            faixas[-1][1] = p
        else:
            faixas.append([p, p])
    return faixas


def montar(params: dict, paginas: list[int], total: int, dia: dt.date | None = None) -> tuple[dict, dict[int, list[str]]]:
    """(argumentos de `cabecalho_rodape` do PdfCraft, textos esperados em cada página). Sem número inicial, {pagina} é o número
    real da página; como o componente conta só as páginas marcadas, cada trecho contínuo vira um passo."""
    data = (dia or hoje()).strftime("%d/%m/%Y")
    originais = {CAMPOS[c]: params[c].strip().replace("{data}", data) for c in CAMPOS if params.get(c, "").strip()}
    faixas, inicio = _faixas(paginas), params.get("inicio")
    numerado = any("{pagina}" in t for t in originais.values())
    if numerado and inicio is None:
        passos = [{"paginas": [f], "numero": f[0]} for f in faixas]
    else:
        passos = [{"paginas": faixas, "numero": inicio or 1}]
    esperado = {p: [t.replace("{pagina}", str(p if inicio is None else inicio + i)).replace("{total}", str(total)) for t in originais.values()]
                for i, p in enumerate(paginas)}
    pedido = {"textos": {k: t.replace("{pagina}", "<<1>>").replace("{total}", "<<n>>") for k, t in originais.items()}, "passos": passos,
              "fonte": params["fonte"], "tamanho": params["tamanho"], "cor": params["cor"], "encolher": params["encolher"], "substituir": params["substituir"]}
    return pedido, esperado


def conferir(antes: bytes, depois: bytes, esperado: dict[int, list[str]]) -> dict:
    """Leitor independente: cada página escolhida tem os textos, e as outras não mudaram."""
    def junto(texto: str) -> str:
        return "".join(unicodedata.normalize("NFKC", texto).split())

    try:
        a, d = ([junto(t) for t in texto_por_pagina(x)] for x in (antes, depois))
    except ErroPdf as e:
        if e.codigo != "texto_extenso":
            raise
        return {"estado": "nao_verificada", "motivo": "texto_extenso"}   # não deu para conferir: a tela pede para olhar as páginas
    if len(a) != len(d) or any(x != y for p, (x, y) in enumerate(zip(a, d), 1) if p not in esperado):
        raise ErroPdf("conferencia_divergente", "A conferência independente encontrou mudança em página que não foi pedida. O resultado foi descartado.")
    achados = all(junto(t) in d[p - 1] for p, textos in esperado.items() for t in textos)
    return {"estado": "conferida" if achados else "nao_verificada", "leitor": "pypdf", "paginas": len(esperado)}
