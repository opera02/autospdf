"""Desenhos por cima da página (PDF-32, ADR 68): o que a pessoa traçou no visualizador, em frações da página exibida.

`validar` é a porta de entrada (tela, API): conjunto fechado de formas, com limite de desenhos e de pontos. `pedido` converte
em pontos da página exibida, o que o componente espera; o contrato com o componente é conferido de novo em pdfcraft.py.
"""
from __future__ import annotations

import datetime as dt
import re

from . import carimbos
from .adaptadores.pdfcraft import FORMAS_PREENCHIVEIS
from .cabecalhos import BRASILIA

MAX_DESENHOS = 200
MAX_PONTOS_TRACO = 5000
MAX_PONTOS = 40_000
MAX_COMENTARIO = 2000
_COR = re.compile(r"^#[0-9a-fA-F]{6}$")
TRACO = ("tinta", "marca_texto")
#          forma      mínimo e máximo de pontos
PONTOS = {"linha": (2, 2), "seta": (2, 2), "elipse": (2, 2), "retangulo": (2, 2), "poligono": (3, 500), "nuvem": (3, 500),
          "linha_quebrada": (2, 500)}
FORMAS = {"tinta": "Caneta", "marca_texto": "Marca-texto livre", "linha": "Linha", "seta": "Seta", "poligono": "Polígono", "nuvem": "Nuvem",
          "elipse": "Elipse", "retangulo": "Retângulo", "linha_quebrada": "Linha quebrada", "carimbo": "Carimbo"}


class DesenhoInvalido(ValueError):
    pass


def _fracao(v, minimo: float = 0) -> float:
    if type(v) not in (int, float) or not minimo <= v <= 1:      # a comparação também recusa NaN e infinito
        raise DesenhoInvalido("cada ponto precisa de x e y entre 0 e 1.")
    return round(float(v), 5)


def _pontos(v, minimo: int, maximo: int) -> list[list[float]]:
    if not isinstance(v, list) or not minimo <= len(v) <= maximo:
        raise DesenhoInvalido(f"um dos desenhos tem pontos de menos ou de mais (de {minimo} a {maximo}).")
    if any(not isinstance(p, list) or len(p) != 2 for p in v):
        raise DesenhoInvalido("cada ponto precisa de x e y entre 0 e 1.")
    return [[_fracao(x), _fracao(y)] for x, y in v]


def _validar_um(d) -> dict:
    if not isinstance(d, dict) or not isinstance(d.get("tipo"), str) or d["tipo"] not in FORMAS:
        raise DesenhoInvalido("forma desconhecida.")
    tipo, pagina = d["tipo"], d.get("pagina")
    if type(pagina) is not int or not 1 <= pagina <= 100_000:
        raise DesenhoInvalido("página inválida.")
    if tipo == "carimbo":
        if set(d) - {"tipo", "pagina", "modelo", "x", "y", "largura", "assinar"} or not isinstance(d.get("modelo"), str) \
                or d["modelo"] not in carimbos.MODELOS \
                or type(d.get("assinar", False)) is not bool:
            raise DesenhoInvalido("carimbo desconhecido ou incompleto.")
        return {"tipo": tipo, "pagina": pagina, "modelo": d["modelo"], "x": _fracao(d.get("x")), "y": _fracao(d.get("y")),
                "largura": _fracao(d.get("largura"), 0.02), "assinar": d.get("assinar", False)}
    geometria = "tracos" if tipo in TRACO else "pontos"
    preenchivel = {"preenchimento"} if tipo in FORMAS_PREENCHIVEIS else set()
    if set(d) - {"tipo", "pagina", geometria, "cor", "espessura", "comentario", "opacidade"} - preenchivel:
        raise DesenhoInvalido("há um campo que esta forma não usa.")
    cor, espessura, comentario = d.get("cor"), d.get("espessura", 2), d.get("comentario", "")
    if not isinstance(cor, str) or not _COR.match(cor):
        raise DesenhoInvalido("cor inválida.")
    if type(espessura) not in (int, float) or not 0.25 <= espessura <= 40:
        raise DesenhoInvalido("a espessura vai de 0,25 a 40 pontos.")
    if not isinstance(comentario, str) or len(comentario) > MAX_COMENTARIO or any(ord(c) < 32 and c not in "\n\t" for c in comentario):
        raise DesenhoInvalido(f"o comentário tem até {MAX_COMENTARIO} caracteres.")
    saida = {"tipo": tipo, "pagina": pagina, "cor": cor.upper(), "espessura": float(espessura), "comentario": comentario}
    if "opacidade" in d:
        if type(d["opacidade"]) not in (int, float) or not 0.05 <= d["opacidade"] <= 1:
            raise DesenhoInvalido("a opacidade vai de 0,05 a 1.")
        saida["opacidade"] = float(d["opacidade"])
    if "preenchimento" in d:
        if not isinstance(d["preenchimento"], str) or not _COR.match(d["preenchimento"]):
            raise DesenhoInvalido("cor de preenchimento inválida.")
        saida["preenchimento"] = d["preenchimento"].upper()
    if tipo in TRACO:
        tracos = d.get("tracos")
        if not isinstance(tracos, list) or not 1 <= len(tracos) <= 500:
            raise DesenhoInvalido("faça ao menos um traço.")
        saida["tracos"] = [_pontos(t, 1, MAX_PONTOS_TRACO) for t in tracos]
    else:
        saida["pontos"] = _pontos(d.get("pontos"), *PONTOS[tipo])
    return saida


def _quantos(d: dict) -> int:
    return sum(map(len, d["tracos"])) if "tracos" in d else len(d.get("pontos", ()))


def validar(v) -> list[dict]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_DESENHOS:
        raise DesenhoInvalido(f"faça de 1 a {MAX_DESENHOS} desenhos por vez.")
    saida = [_validar_um(d) for d in v]
    if sum(map(_quantos, saida)) > MAX_PONTOS:
        raise DesenhoInvalido("os desenhos somam pontos demais. Aplique em partes.")
    return saida


def pedido(desenhos: list[dict], info: dict, autor: str, agora: dt.datetime | None = None) -> dict:
    """Frações → pontos da página exibida. DesenhoInvalido se a página não existir."""
    quando = (agora or dt.datetime.now(dt.timezone.utc)).astimezone(BRASILIA).strftime("%d/%m/%Y %H:%M")
    autor, saida = (autor or "").replace("\n", " ")[:120], []
    for d in desenhos:
        if d["pagina"] > info["paginas"]:
            raise DesenhoInvalido(f"O documento tem {info['paginas']} página(s); o desenho da página {d['pagina']} não tem onde ficar.")
        w, h = (v * info.get("unidades", {}).get(d["pagina"], 1) for v in info["tamanhos"][d["pagina"] - 1])   # o componente mede em pontos

        def pt(p: list[float]) -> list[float]:
            return [round(p[0] * w, 2), round(p[1] * h, 2)]

        if d["tipo"] == "carimbo":
            linha = (f"por {autor} em {quando}" if autor else f"em {quando}") if d["assinar"] else ""
            larg = d["largura"] * w
            alt = larg / carimbos.proporcao(d["modelo"], bool(linha))
            x, y = max(0.0, min(d["x"] * w, w - larg)), max(0.0, min(d["y"] * h, h - alt))
            saida.append({"tipo": "carimbo", "pagina": d["pagina"], "modelo": d["modelo"], "linha": linha,
                          "retangulo": [round(x, 2), round(y, 2), round(x + larg, 2), round(y + alt, 2)]})
            continue
        novo = {k: d[k] for k in ("tipo", "pagina", "cor", "espessura", "comentario")}
        novo["opacidade"] = d.get("opacidade", 1.0)
        if "preenchimento" in d:
            novo["preenchimento"] = d["preenchimento"]
        if d["tipo"] in TRACO:
            novo["tracos"] = [[pt(p) for p in t] for t in d["tracos"]]
        else:
            novo["pontos"] = [pt(p) for p in d["pontos"]]
            if d["tipo"] in ("elipse", "retangulo"):
                (a, b), (c, e) = novo["pontos"]
                novo["pontos"] = [[min(a, c), min(b, e)], [max(a, c, min(a, c) + 1), max(b, e, min(b, e) + 1)]]
        saida.append(novo)
    return {"desenhos": saida, "autor": autor}
