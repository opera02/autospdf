"""Acessibilidade (PDF-33): relatório do verificador do PdfCraft (32 regras em 7 categorias) e as correções automáticas
que ele oferece (título, idioma principal, ordem de tabulação e marcação de PDF só com texto).

O relatório não declara conformidade com PDF/UA: parte das regras só uma pessoa confere (ordem de leitura, cintilação,
respostas com tempo limite etc.). A declaração PDF/UA fica com a conversão para PDF/A de nível A do núcleo, que só a
grava quando o arquivo passa na validação.
"""

from __future__ import annotations


from pypdf import PdfReader

from . import inspecao, pdf_util

ESTADOS = {"passed": "Aprovada", "failed": "Reprovada", "manual": "Conferir manualmente", "skipped": "Não verificada"}
CATEGORIAS = {"document": "Documento", "page_content": "Conteúdo das páginas", "forms": "Formulários",
              "alternate_text": "Texto alternativo", "tables": "Tabelas", "lists": "Listas", "headings": "Títulos"}
REGRAS = {
    "permission-flag": "Permissão para leitores de tela", "image-only": "PDF só com imagens", "tagged-pdf": "PDF marcado (com estrutura)",
    "logical-reading-order": "Ordem lógica de leitura", "primary-language": "Idioma principal", "title": "Título",
    "bookmarks": "Marcadores", "color-contrast": "Contraste de cores", "tagged-content": "Conteúdo marcado",
    "tagged-annotations": "Anotações marcadas", "tab-order": "Ordem de tabulação", "character-encoding": "Codificação dos caracteres",
    "tagged-multimedia": "Multimídia marcada", "screen-flicker": "Cintilação da tela", "scripts": "Scripts",
    "timed-responses": "Respostas com tempo limite", "navigation-links": "Links de navegação",
    "tagged-form-fields": "Campos de formulário marcados", "field-descriptions": "Descrição dos campos",
    "figures-alt-text": "Texto alternativo das figuras", "nested-alt-text": "Texto alternativo aninhado",
    "alt-text-associated": "Texto alternativo ligado ao conteúdo", "alt-text-hides-annotation": "Texto alternativo que esconde anotação",
    "other-elements-alt-text": "Texto alternativo de outros elementos", "table-rows": "Linhas das tabelas",
    "table-cells": "Células TH e TD", "table-headers": "Cabeçalhos das tabelas", "table-regularity": "Regularidade das tabelas",
    "table-summary": "Resumo das tabelas", "list-items": "Itens de lista", "lbl-lbody": "Rótulo e corpo das listas (Lbl e LBody)",
    "heading-nesting": "Hierarquia dos títulos",
}
CORRIGIVEIS = {"title", "primary-language", "tab-order", "tagged-pdf", "tagged-content"}
IDIOMAS = (("pt-BR", "Português (Brasil)"), ("pt-PT", "Português (Portugal)"), ("en-US", "Inglês"), ("es-ES", "Espanhol"))


def _nome(r: dict) -> str:
    return REGRAS.get(r["regra"], r["nome"])


def relatorio(acess: dict) -> tuple[dict, dict]:
    c, regras = acess["contagem"], acess["regras"]
    reprovadas = [r for r in regras if r["estado"] == "failed"]
    alertas = []
    if reprovadas:
        alertas.append("Reprovadas: " + ", ".join(_nome(r) for r in reprovadas[:8]) + ("…" if len(reprovadas) > 8 else "") + ".")
        if any(r["regra"] in CORRIGIVEIS for r in reprovadas):
            alertas.append("Parte disso tem correção automática em “Corrigir acessibilidade”.")
    if c["manual"]:
        alertas.append(f"{c['manual']} regra(s) precisam de conferência de uma pessoa.")
    resumo = {"resumo": [["Aprovadas", c["passed"]], ["Reprovadas", c["failed"]], ["Conferir manualmente", c["manual"]],
                         ["Não verificadas", c["skipped"]]], "alertas": alertas}
    linhas = [[CATEGORIAS.get(r["categoria"], r["categoria"]), _nome(r), ESTADOS[r["estado"]], r["total_achados"],
               "; ".join(sorted({str(a["pagina"]) for a in r["achados"] if a["pagina"]}, key=int)[:30]) or "—"] for r in regras]
    achados = [[_nome(r), a["pagina"] or "—", a["mensagem"]] for r in regras if r["estado"] == "failed" for a in r["achados"]][:500]
    secoes = [{"titulo": "Regras verificadas", "tabela": {"colunas": ["Categoria", "Regra", "Situação", "Achados", "Páginas"], "linhas": linhas}}]
    if achados:
        secoes.append({"titulo": "Achados das regras reprovadas",
                       "tabela": {"colunas": ["Regra", "Página", "Detalhe (texto do verificador, em inglês)"], "linhas": achados}})
    return resumo, {
        "tipo": "inspecao", "titulo": "Verificação de acessibilidade",
        "aviso": "Verificador automático do PdfCraft. Não é declaração de conformidade com PDF/UA nem com a WCAG: as regras "
                 "“conferir manualmente” dependem de uma pessoa. O contraste de cores não é verificado.",
        "secoes": secoes}


def conferir_correcao(antes: bytes, depois: bytes, *, titulo: str, idioma: str, ordem_tabulacao: bool, feito: dict,
                      recheck: dict) -> dict:
    """Leitura independente com o pypdf: idioma, título mostrado na janela, ordem de tabulação e, se houve marcação,
    a estrutura. O texto de cada página continua o mesmo. A recontagem do verificador vai junto, só como informação."""
    try:
        r = PdfReader(pdf_util.como_arquivo(depois))
        raiz = r.trailer["/Root"].get_object()
        if len(r.pages) != len(PdfReader(pdf_util.como_arquivo(antes)).pages):
            return {"estado": "divergente", "motivo": "a quantidade de páginas mudou."}
        if str(raiz.get("/Lang") or "") != idioma:
            return {"estado": "divergente", "motivo": "o idioma do documento não foi gravado."}
        vp = raiz.get("/ViewerPreferences")
        if (r.metadata or {}).get("/Title") != titulo or not (vp and vp.get_object().get("/DisplayDocTitle")):
            return {"estado": "divergente", "motivo": "o título não foi gravado ou não aparece na janela."}
        if ordem_tabulacao and any(str(pg.get("/Tabs") or "") != "/S" for pg in r.pages):
            return {"estado": "divergente", "motivo": "a ordem de tabulação não foi aplicada em todas as páginas."}
        if feito["marcacao"] == "aplicada" and ("/StructTreeRoot" not in raiz or not (raiz.get("/MarkInfo") or {}).get("/Marked")):
            return {"estado": "divergente", "motivo": "a marcação automática não deixou a estrutura no arquivo."}
        if not inspecao.texto_preservado(antes, depois):
            return {"estado": "divergente", "motivo": "o texto de alguma página mudou."}
    except Exception:  # noqa: BLE001
        return {"estado": "divergente", "motivo": "o resultado não pôde ser lido."}
    c = recheck["contagem"]
    return {"estado": "conferida", "ferramenta": "pypdf (leitura independente) e verificador do PdfCraft",
            "marcacao": {"aplicada": "aplicada", "recusada": "não aplicada: o PDF não é só texto ou já tinha marcação",
                         "nao_pedida": "não pedida"}[feito["marcacao"]],
            "depois": {"aprovadas": c["passed"], "reprovadas": c["failed"], "conferir_manualmente": c["manual"]},
            "reprovadas_depois": [_nome(x) for x in recheck["regras"] if x["estado"] == "failed"][:20]}
