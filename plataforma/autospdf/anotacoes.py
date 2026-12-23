"""Edição na página (PDF-32): substituir texto e anotar, feitos pelo PdfCraft e conferidos aqui com o pypdf.

A plataforma monta o pedido (áreas desenhadas viram pontos da página exibida), o componente executa e a conferência
independente lê o original e o resultado: páginas fora do pedido não podem mudar, e as anotações não podem mexer no texto.
"""

from __future__ import annotations

import re
import unicodedata

from pypdf import PdfReader

from . import layout, pdf_util
from .adaptadores.pdfcraft import MARCAS_DE_TEXTO, MOTIVOS_IGNORADOS
from .ferramentas_pdf import ErroPdf, paginas_so_texto

_ESPACOS = re.compile(r"\s+")


class PedidoInvalido(Exception):
    def __init__(self, mensagem: str) -> None:
        super().__init__(mensagem)
        self.mensagem = mensagem


def _paginas(params: dict, total: int) -> list[int]:
    """Vazio = todas (lista vazia para o componente)."""
    if not (params.get("paginas") or "").strip():
        return []
    try:
        return layout.lista_paginas(params["paginas"], total)
    except ErroPdf as e:
        raise PedidoInvalido(e.mensagem) from None


def pedido_substituicao(params: dict, total: int) -> dict:
    return {"procurar": params["procurar"], "substituir": params.get("substituir", ""), "paginas": _paginas(params, total),
            "maiusculas": bool(params.get("maiusculas")), "palavras": bool(params.get("palavras_inteiras"))}


def pedido_anotacao(params: dict, info: dict, autor: str) -> dict:
    tipo, total = params["tipo"], info["paginas"]
    pedido = {"tipo": tipo, "procurar": "", "paginas": [], "areas": [], "texto": params.get("texto", "") or "",
              "cor": params.get("cor") or "#FFD400", "autor": (autor or "")[:120]}
    if tipo in MARCAS_DE_TEXTO:
        if not (params.get("procurar") or "").strip():
            raise PedidoInvalido("Informe o trecho a destacar, sublinhar ou riscar.")
        pedido["procurar"], pedido["paginas"] = params["procurar"].strip(), _paginas(params, total)
        return pedido
    areas = params.get("areas") or []
    if not areas:
        raise PedidoInvalido("Desenhe no visualizador as áreas da caixa de texto, do retângulo ou da nota.")
    if tipo == "caixa_texto" and not pedido["texto"].strip():
        raise PedidoInvalido("Escreva o texto da caixa.")
    for a in areas:
        if a["pagina"] > total:
            raise PedidoInvalido(f"O documento tem {total} página(s); a área marcada na página {a['pagina']} não existe.")
        w, h = info["tamanhos"][a["pagina"] - 1]
        x0, y0 = a["x"] * w, a["y"] * h
        pedido["areas"].append({"pagina": a["pagina"], "retangulo": [round(x0, 2), round(y0, 2),
                                                                     round(max(x0 + 1, (a["x"] + a["largura"]) * w), 2),
                                                                     round(max(y0 + 1, (a["y"] + a["altura"]) * h), 2)]})
    return pedido


def mensagem_nada_substituido(feito: dict) -> str:
    if not feito.get("ignorados"):
        return "O texto procurado não foi encontrado nas páginas escolhidas. Nada foi alterado."
    motivos = "; ".join(f"{n} ocorrência(s): {MOTIVOS_IGNORADOS[k]}" for k, n in feito["ignorados"].items())
    return f"Nenhuma ocorrência pôde ser substituída ({motivos}). Nada foi alterado."


# ---- conferência independente (pypdf)
def _normal(t: str, maiusculas: bool = True) -> str:
    t = _ESPACOS.sub(" ", unicodedata.normalize("NFC", t or "")).strip()
    return t if maiusculas else t.casefold()


def _textos(dados: bytes) -> list[str]:
    return [_normal(p.extract_text() or "") for p in paginas_so_texto(PdfReader(pdf_util.como_arquivo(dados)))]


def _anotacoes(dados: bytes) -> list[int]:
    contagem = []
    for p in PdfReader(pdf_util.como_arquivo(dados)).pages:
        anots = p.get("/Annots")
        anots = anots.get_object() if anots is not None else []
        contagem.append(sum(1 for a in anots if a.get_object().get("/Subtype") not in ("/Link", "/Widget", "/Popup")))
    return contagem


def conferir(op_id: str, antes: bytes, depois: bytes, pedido: dict, feito: dict) -> dict:
    try:
        ta, td = _textos(antes), _textos(depois)
    except Exception:  # noqa: BLE001 - leitor independente: falha de leitura é resultado não verificado
        return {"estado": "nao_verificada", "leitor": "pypdf", "motivo": "O leitor independente não conseguiu ler o texto."}
    if len(ta) != len(td):
        return {"estado": "divergente", "leitor": "pypdf", "motivo": "O número de páginas mudou."}
    if op_id in ("anotar", "desenhar"):
        return _conferir_anotacao(ta, td, antes, depois, feito, exato=op_id == "desenhar")
    return _conferir_substituicao(ta, td, pedido, feito)


def _conferir_substituicao(ta: list[str], td: list[str], pedido: dict, feito: dict) -> dict:
    mudadas = set(feito["paginas"])
    fora = [i + 1 for i, (a, d) in enumerate(zip(ta, td)) if a != d and i + 1 not in mudadas]
    if fora:
        return {"estado": "divergente", "leitor": "pypdf", "motivo": f"O texto mudou fora das páginas informadas (página {fora[0]})."}
    m = pedido["maiusculas"]
    alvo, novo = _normal(pedido["procurar"], m), _normal(pedido["substituir"], m)
    antes_n = sum(_normal(ta[p - 1], m).count(alvo) for p in mudadas)
    depois_n = sum(_normal(td[p - 1], m).count(alvo) for p in mudadas)
    ok = (depois_n < antes_n or (alvo in novo and depois_n >= antes_n)) and (not novo or all(novo in _normal(td[p - 1], m) for p in mudadas))
    if not ok:
        return {"estado": "nao_verificada", "leitor": "pypdf", "paginas": sorted(mudadas),
                "motivo": "O leitor independente não reconheceu a troca no texto extraído; confira o resultado no visualizador."}
    return {"estado": "conferida", "leitor": "pypdf", "paginas": sorted(mudadas)}


def _conferir_anotacao(ta: list[str], td: list[str], antes: bytes, depois: bytes, feito: dict, exato: bool = False) -> dict:
    mudou = [i + 1 for i, (a, d) in enumerate(zip(ta, td)) if a != d]
    if mudou:
        return {"estado": "divergente", "leitor": "pypdf", "motivo": f"O texto da página {mudou[0]} mudou; anotações não deveriam mudá-lo."}
    try:
        na, nd = _anotacoes(antes), _anotacoes(depois)
    except Exception:  # noqa: BLE001
        return {"estado": "nao_verificada", "leitor": "pypdf", "motivo": "O leitor independente não conseguiu ler as anotações."}
    alvo = {int(k) for k in feito["paginas"]}
    for i, (a, d) in enumerate(zip(na, nd), 1):
        if i in alvo and d <= a:
            return {"estado": "divergente", "leitor": "pypdf", "motivo": f"A página {i} ficou sem a anotação pedida."}
        if i in alvo and exato and d - a != feito["paginas"][str(i)]:
            return {"estado": "divergente", "leitor": "pypdf", "motivo": f"A página {i} não ficou com a quantidade de desenhos pedida."}
        if i not in alvo and d != a:
            return {"estado": "divergente", "leitor": "pypdf", "motivo": f"A página {i} ganhou anotações fora do pedido."}
    return {"estado": "conferida", "leitor": "pypdf", "anotacoes_novas": sum(nd) - sum(na), "paginas": sorted(alvo)}
