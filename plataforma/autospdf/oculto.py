"""Informação oculta e revisões anteriores do PDF (PDF-35), com o PdfCraft (doc_hidden_info, doc_revisions,
doc_remove_hidden).

- O relatório traz só contagens por categoria e as revisões salvas (posição, tamanho, campos de assinatura que cobrem
  cada uma); nada do conteúdo.
- Recuperar uma revisão é cortar o arquivo no fim dela: uma atualização incremental só acrescenta bytes, então o
  arquivo daquela época é exatamente o começo do atual. O resultado é lido de novo antes de ser aceito.
- A remoção é conferida de duas formas: o PdfCraft conta de novo, num processo novo, e o pypdf confere à parte as
  categorias que sabe ler (metadados, anexos, comentários, campos, marcadores, links e scripts, dados particulares).
"""

from __future__ import annotations


from pypdf import PdfReader
from pypdf.generic import DictionaryObject

from . import inspecao, pdf_util
from .ferramentas_pdf import ErroPdf

CATEGORIAS = (
    ("metadata", "Metadados (autor, título, programa, datas e XMP)"),
    ("attachments", "Arquivos anexados"),
    ("comments", "Comentários e marcações"),
    ("form-fields", "Campos de formulário (os valores viram texto fixo)"),
    ("hidden-text", "Texto invisível (inclui a camada de texto do OCR)"),
    ("hidden-layers", "Camadas ocultas"),
    ("bookmarks", "Marcadores"),
    ("links-actions-scripts", "Links, ações e JavaScript"),
    ("private-data", "Dados particulares de outros programas e miniaturas"),
)
NOMES = dict(CATEGORIAS)
# Fora do padrão: o texto invisível de páginas digitalizadas é a camada do OCR (tirá-la acaba com a pesquisa), os
# campos de formulário perdem a edição e os marcadores ajudam a navegar.
SO_DATA = {"/ModDate", "/Producer"}
PADRAO_REMOVER = ["metadata", "attachments", "comments", "hidden-layers", "links-actions-scripts", "private-data"]


def versoes_anteriores(n: int) -> str:
    return "1 versão anterior" if n == 1 else f"{n} versões anteriores"


def relatorio(info: dict) -> tuple[dict, dict]:
    cats, revs = info["categorias"], info["revisoes"]
    total = sum(cats.values())
    anteriores = len(revs) - 1
    alertas = []
    if total:
        alertas.append(f"Há informação oculta em {sum(1 for v in cats.values() if v)} categoria(s). Confira antes de enviar o "
                       "arquivo para fora.")
    if anteriores:
        alertas.append(f"O arquivo guarda {anteriores} versão(ões) anterior(es) dentro dele. Quem recebe o arquivo pode recuperá-las.")
    resumo = {"resumo": [["Itens ocultos", total], ["Categorias com itens", sum(1 for v in cats.values() if v)],
                         ["Versões anteriores dentro do arquivo", anteriores]], "alertas": alertas}
    linhas_rev = [[r["revisao"], r["bytes"], ", ".join(r["assinada_por"]) or "—",
                   "atual" if r["revisao"] == len(revs) else "anterior"] for r in revs]
    rel = {
        "tipo": "inspecao", "titulo": "Informação oculta e versões anteriores",
        "aviso": "Contagens feitas pelo PdfCraft. Uma página que não pôde ser lida por inteiro conta como item de texto invisível "
                 "e de camada oculta.",
        "secoes": [
            {"titulo": "Informação oculta por categoria",
             "tabela": {"colunas": ["Categoria", "Itens"], "linhas": [[NOMES[c], cats[c]] for c, _ in CATEGORIAS]}},
            {"titulo": "Versões salvas dentro do arquivo",
             "tabela": {"colunas": ["Versão", "Tamanho (bytes)", "Assinada por (campo)", "Situação"], "linhas": linhas_rev}},
        ],
    }
    if anteriores:
        rel["secoes"].append({"titulo": "Como recuperar", "itens": [
            ["Versão anterior", "Use “Recuperar versão anterior do arquivo” com o número da versão; o resultado vira um arquivo novo."],
            ["Apagar as anteriores", "“Remover informação oculta” regrava o arquivo inteiro e as versões anteriores somem."]]})
    return resumo, rel


def recortar_revisao(dados: bytes, info: dict, numero: int) -> bytes:
    """O arquivo como era ao fim da revisão `numero` (1 = a mais antiga)."""
    revs = info["revisoes"]
    if not 1 <= numero <= len(revs):
        raise ErroPdf("revisao_inexistente", f"Este arquivo tem {len(revs)} versão(ões) salva(s); escolha um número de 1 a {len(revs)}.")
    if numero == len(revs):
        raise ErroPdf("revisao_atual", "Essa é a versão atual do arquivo. Escolha uma versão anterior.")
    recorte = dados[:revs[numero - 1]["fim"]]
    try:
        paginas = len(PdfReader(pdf_util.como_arquivo(recorte)).pages)
    except Exception:  # noqa: BLE001
        paginas = 0
    if not paginas:
        raise ErroPdf("revisao_ilegivel", "A versão anterior não pôde ser lida como PDF.")
    return recorte


def _anotacoes(r: PdfReader) -> list[str]:
    tipos = []
    for pg in r.pages:
        for a in pg.get("/Annots") or []:
            try:
                tipos.append(str(a.get_object().get("/Subtype")))
            except Exception:  # noqa: BLE001
                tipos.append("?")
    return tipos


def _tem_anexos(r: PdfReader, raiz: DictionaryObject) -> bool:
    nomes = raiz.get("/Names")
    nomes = nomes.get_object() if nomes is not None else {}
    return "/EmbeddedFiles" in nomes or "/AF" in raiz or "/FileAttachment" in _anotacoes(r)


def _dados_particulares(r: PdfReader, raiz: DictionaryObject) -> bool:
    return "/PieceInfo" in raiz or any("/PieceInfo" in pg or "/Thumb" in pg for pg in r.pages)


def _acoes(r: PdfReader, raiz: DictionaryObject, dados: bytes) -> bool:
    scripts, _ = inspecao.varrer_javascript(dados)
    return bool(scripts) or "/OpenAction" in raiz or "/AA" in raiz or any("/AA" in pg for pg in r.pages) or "/Link" in _anotacoes(r)


def conferir_remocao(antes: bytes, depois: bytes, categorias: list[str], recontagem: dict) -> dict:
    """Conferência do resultado: recontagem do componente (todas as categorias pedidas zeradas, uma só revisão) e leitura
    independente com o pypdf das categorias que ele sabe ler. As páginas continuam as mesmas."""
    try:
        r_antes, r = PdfReader(pdf_util.como_arquivo(antes)), PdfReader(pdf_util.como_arquivo(depois))
        raiz = r.trailer["/Root"].get_object()
    except Exception:  # noqa: BLE001
        return {"estado": "divergente", "motivo": "o resultado não pôde ser lido."}
    if len(r.pages) != len(r_antes.pages):
        return {"estado": "divergente", "motivo": "a quantidade de páginas mudou."}
    info = r.trailer.get("/Info")
    info = info.get_object() if info is not None else {}
    # Ao salvar, o PdfCraft grava a data de modificação (a de hoje): é o único metadado aceito no resultado.
    so_data = "/Metadata" not in raiz and set(info) <= SO_DATA
    restantes = [NOMES[c] for c in categorias if recontagem["categorias"].get(c)
                 and not (c == "metadata" and recontagem["categorias"][c] == 1 and so_data and "/ModDate" in info)]
    if restantes:
        return {"estado": "divergente", "motivo": "ainda há itens em: " + ", ".join(restantes) + "."}
    if len(recontagem["revisoes"]) != 1:
        return {"estado": "divergente", "motivo": "o arquivo ainda guarda versões anteriores."}
    falhas = []
    checagens = {
        "metadata": lambda: not so_data,
        "attachments": lambda: _tem_anexos(r, raiz),
        "comments": lambda: any(t not in ("/Link", "/Widget", "/Popup") for t in _anotacoes(r)),
        "form-fields": lambda: "/Widget" in _anotacoes(r) or bool((raiz.get("/AcroForm") or DictionaryObject()).get_object().get("/Fields")),
        "bookmarks": lambda: bool(r.outline),
        "links-actions-scripts": lambda: _acoes(r, raiz, depois),
        "private-data": lambda: _dados_particulares(r, raiz),
    }
    for c in categorias:
        if c in checagens:
            try:
                if checagens[c]():
                    falhas.append(NOMES[c])
            except Exception:  # noqa: BLE001
                falhas.append(NOMES[c])
    if falhas:
        return {"estado": "divergente", "motivo": "a leitura independente ainda encontrou: " + ", ".join(falhas) + "."}
    conferidas = [c for c in categorias if c in checagens]
    conferencia = {"estado": "conferida", "ferramenta": "PdfCraft (recontagem) e pypdf (leitura independente)",
                   "categorias_removidas": len(categorias), "conferidas_pelo_pypdf": len(conferidas), "paginas": len(r.pages)}
    if "metadata" in categorias and "/ModDate" in info:
        conferencia["restante"] = "data de modificação gravada ao salvar"
    return conferencia
