"""Edição na página (PDF-32): substituir texto e anotar, feitos pelo PdfCraft e conferidos aqui com o pypdf.

A plataforma monta o pedido (áreas desenhadas viram pontos da página exibida), o componente executa e a conferência
independente lê o original e o resultado: páginas fora do pedido não podem mudar, e as anotações não podem mexer no texto.
"""

from __future__ import annotations

import re
import unicodedata

from pypdf import PdfReader
from pypdf.generic import ContentStream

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
    areas = params.get("areas") or []
    if tipo in MARCAS_DE_TEXTO and (params.get("procurar") or "").strip():
        pedido["procurar"], pedido["paginas"] = params["procurar"].strip(), _paginas(params, total)
        return pedido
    if not areas:
        raise PedidoInvalido("Informe o trecho a destacar, sublinhar ou riscar, ou marque a área dele no visualizador." if tipo in MARCAS_DE_TEXTO
                             else "Desenhe no visualizador as áreas da caixa de texto, do retângulo, da nota ou do link.")
    if tipo == "link":
        if params.get("link_para") == "pagina" and params["pagina_link"] > total:
            raise PedidoInvalido(f"O documento tem {total} página(s); o link não pode abrir a página {params['pagina_link']}.")
        pedido["destino"] = {"pagina": params["pagina_link"]} if params.get("link_para") == "pagina" else {"url": params["endereco"]}
    if tipo == "caixa_texto" and not pedido["texto"].strip():
        raise PedidoInvalido("Escreva o texto da caixa.")
    if tipo == "caixa_texto" and params.get("tamanho_letra"):
        pedido["tamanho"] = float(params["tamanho_letra"])
    for a in areas:
        if a["pagina"] > total:
            raise PedidoInvalido(f"O documento tem {total} página(s); a área marcada na página {a['pagina']} não existe.")
        w, h = (v * info.get("unidades", {}).get(a["pagina"], 1) for v in info["tamanhos"][a["pagina"] - 1])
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


def _destinos(dados: bytes) -> list[list]:
    """O que cada link de cada página abre: o endereço, ou o número da página."""
    leitor = PdfReader(pdf_util.como_arquivo(dados))
    numeros = {p.indirect_reference.idnum: n for n, p in enumerate(leitor.pages, 1)}
    saida = []
    for p in leitor.pages:
        anots = p.get("/Annots")
        links = [a for x in (anots.get_object() if anots is not None else []) if (a := x.get_object()).get("/Subtype") == "/Link"]
        saida.append([_destino(a, numeros) for a in links])
    return saida


def _destino(link, numeros: dict[int, int]):
    try:
        if "/AA" in link or "/Dest" in link and "/A" in link or "/Next" in link.get("/A", {}):
            return None
        if "/Dest" in link:
            return numeros.get(list.__getitem__(link["/Dest"], 0).idnum)
        return str(link["/A"]["/URI"]) if link["/A"]["/S"] == "/URI" else None
    except Exception:  # noqa: BLE001 - link antigo de outra forma: só interessa que ele continue como estava
        return None


def _conferir_links(antes: bytes, depois: bytes, pedido: dict) -> str:
    """O motivo de os links não serem os pedidos; vazio se são."""
    quer = pedido["destino"].get("url") or pedido["destino"]["pagina"]
    for n, (a, d) in enumerate(zip(_destinos(antes), _destinos(depois)), 1):
        if d != a + [quer] * sum(x["pagina"] == n for x in pedido["areas"]):
            return f"Os links da página {n} não ficaram como o pedido."
    return ""


def conferir(op_id: str, antes: bytes, depois: bytes, pedido: dict, feito: dict) -> dict:
    try:
        ta, td = _textos(antes), _textos(depois)
    except Exception:  # noqa: BLE001 - leitor independente: falha de leitura é resultado não verificado
        return {"estado": "nao_verificada", "leitor": "pypdf", "motivo": "O leitor independente não conseguiu ler o texto."}
    if len(ta) != len(td):
        return {"estado": "divergente", "leitor": "pypdf", "motivo": "O número de páginas mudou."}
    if op_id in ("anotar", "desenhar"):
        if pedido.get("tipo") == "link":
            r = _conferir_anotacao(ta, td, antes, depois, {"paginas": {}})
            if r["estado"] == "conferida":
                if motivo := _conferir_links(antes, depois, pedido):
                    return {"estado": "divergente", "leitor": "pypdf", "motivo": motivo}
                r |= {"anotacoes_novas": len(pedido["areas"]), "paginas": sorted({a["pagina"] for a in pedido["areas"]})}
            return r
        r = _conferir_anotacao(ta, td, antes, depois, feito, exato=op_id == "desenhar")
        if r["estado"] == "conferida" and pedido.get("tipo") in MARCAS_DE_TEXTO and pedido["areas"] and not _marcou_as_areas(antes, depois, pedido):
            return {"estado": "divergente", "leitor": "pypdf", "motivo": "As marcas não ficaram com as áreas pedidas."}
        if pedido.get("tipo") == "caixa_texto" and r["estado"] == "conferida" and (cortadas := _texto_cortado(depois, pedido["texto"], r["paginas"])):
            onde = "; ".join(f"página {n}" for n in cortadas)   # "página N" é o que o recorte sabe traduzir
            r["avisos"] = [f"O texto não coube inteiro na caixa de texto ({onde}). Marque uma área maior ou diminua o tamanho da letra."]
        return r
    return _conferir_substituicao(ta, td, pedido, feito)


def _marcou_as_areas(antes: bytes, depois: bytes, pedido: dict) -> bool:
    """Cada página ganhou, nas marcas de texto, uma linha para cada área dela."""
    def linhas(dados: bytes) -> list[int]:
        saida = []
        for p in PdfReader(pdf_util.como_arquivo(dados)).pages:
            anots = p.get("/Annots")
            saida.append(sum(len(a.get("/QuadPoints") or []) // 8 for x in (anots.get_object() if anots is not None else [])
                             if (a := x.get_object()).get("/Subtype") in ("/Highlight", "/Underline", "/StrikeOut")))
        return saida
    return all(d - a == sum(x["pagina"] == n for x in pedido["areas"]) for n, (a, d) in enumerate(zip(linhas(antes), linhas(depois)), 1))


def _letras(t: str) -> int:
    return len("".join(t.split()))


_DESCE = 0.21   # quanto a letra da caixa (Helvetica) desce abaixo da linha de base, em vezes o tamanho dela


def _texto_cortado(dados: bytes, texto: str, paginas: list[int]) -> list[int]:
    """Páginas em que uma caixa de texto mostra menos letras do que o texto tem. O componente não avisa: deixa de escrever o que não cabe, ou
    escreve a última linha abaixo da borda, onde o recorte da caixa a esconde."""
    leitor, cortadas = PdfReader(pdf_util.como_arquivo(dados)), []
    for n in paginas:
        anots = leitor.pages[n - 1].get("/Annots")
        for anotacao in (anots.get_object() if anots is not None else []):
            anotacao = anotacao.get_object()
            if anotacao.get("/Subtype") != "/FreeText" or _letras(str(anotacao.get("/Contents", ""))) != _letras(texto):
                continue
            try:
                aparencia = anotacao["/AP"]["/N"].get_object()
                _, a, _, b = (float(v) for v in aparencia["/BBox"])
                desenho = ContentStream(aparencia, leitor).operations
            except Exception:  # noqa: BLE001 - sem a aparência não há o que medir
                continue
            borda = linha = min(a, b)
            visiveis, tamanho = 0, 0.0
            for o, operador in desenho:
                if operador == b"Tf":
                    tamanho = float(o[1])
                elif operador == b"Tm":
                    linha = float(o[5])
                elif operador == b"Tj" and linha - _DESCE * tamanho >= borda - 0.5:
                    visiveis += _letras(bytes(o[0].original_bytes).decode("cp1252", "replace"))
            if visiveis < _letras(texto):
                cortadas.append(n)
                break
    return cortadas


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
