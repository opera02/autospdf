"""Comprimir (PDF-02, ADR 93): a ordem das peças e a busca do tamanho pedido. Quem mexe no PDF são o núcleo, o conversor para preto e branco
(plataforma/traco) e o qpdf; aqui só se decide o que chamar e o que contar à pessoa.

O núcleo também recebe um tamanho desejado, mas passa do ponto: pedindo 560 KB de um PDF de 5,6 MB, devolveu 34 KB, com as imagens em 72 pontos por
polegada, quando 258 KB no nível 5 já cabiam. E, se não couber, não avisa (medido em 2026-12-26). Por isso a busca é daqui: o nível mais leve que cabe."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from . import divisao

UNIDADES = {"MB": divisao.MB, "KB": 1_000}   # a menor das duas leituras: o arquivo cabe qualquer que seja a conta de quem recebe
MENOR_LIMITE = 10_000
NIVEIS = (3, 4, 5, 6, 7, 8, 9)   # até o 3 as imagens ficam como estão, e entre esses o 3 é o que mais reduz
POUCO = 0.99   # regravar sempre muda alguns bytes: menos de 1% não é redução
LIMIAR = {1: 20, 2: 35, 3: 50, 4: 65, 5: 80}   # o quanto de traço claro fica, na conta do conversor (0 a 100)


class SemRecurso(Exception):
    """O qpdf não está instalado aqui, não abriu o arquivo ou não tem memória para ele."""


@dataclass
class Resultado:
    pdf: bytes
    resumo: str
    mudou: bool
    avisos: list[str] = field(default_factory=list)
    observacoes: list[str] = field(default_factory=list)


def limite(params: dict) -> int | None:
    return int(params["tamanho"] * UNIDADES[params["unidade"]]) if params["metodo"] == "tamanho" else None


def _numero(v: float) -> str:
    return (f"{math.floor(v * 10 + 0.5) / 10:,.1f}").removesuffix(".0").translate(str.maketrans(",.", ".,"))


def tamanho(n: int) -> str:
    """O mesmo texto que a tela mostra (`tamanho`, em web/partes.js)."""
    return f"{n} B" if n < 1024 else f"{_numero(n / 1024)} KB" if n < 1024 ** 2 else f"{_numero(n / 1024 ** 2)} MB"


def reducao(antes: int, depois: int) -> str:
    parte = 100 * (antes - depois) / antes
    return f"De {tamanho(antes)} para {tamanho(depois)} ({'menos de 1' if parte < 1 else min(99, round(parte))}% menor)."


def abre_rapido(pdf: bytes) -> bool:
    """A primeira página vem no começo do arquivo. Uma gravação posterior por cima desfaz isso: aí o tamanho anotado não é mais o do arquivo."""
    m = re.search(rb"/Linearized\b", comeco := pdf[:1024])
    total = re.search(rb"/L\s+(\d+)", comeco)
    return bool(m and total) and int(total[1]) == len(pdf)


def buscar(maximo: int, tentar: Callable[[int], bytes]) -> tuple[bytes, int]:
    """O resultado do nível mais leve que cabe, e qual foi; se nenhum couber, o menor de todos. São no máximo três tentativas."""
    de, ate, coube, melhor = 0, len(NIVEIS) - 1, False, (b"", 0)
    while de <= ate:
        meio = (de + ate) // 2
        pdf = tentar(NIVEIS[meio])
        if len(pdf) <= maximo:
            coube, ate, melhor = True, meio - 1, (pdf, NIVEIS[meio])
        else:
            de = meio + 1
            if not coube and (not melhor[1] or len(pdf) < len(melhor[0])):
                melhor = pdf, NIVEIS[meio]
        del pdf   # a próxima tentativa não precisa desta na memória
    return melhor


def _do_preto_e_branco(c: dict) -> tuple[list[str], list[str]]:
    """(avisos, observações) sobre as imagens."""
    if not c["imagens"]:
        return ["Este PDF não tem imagens para passar para preto e branco. O texto e os desenhos continuam com as cores deles."], []
    def quantas(n: int, uma: str, varias: str) -> str:
        return f"{n} imagem {uma}" if n == 1 else f"{n} imagens {varias}"

    notas, avisos, ficaram = [], [], sum(c["mantidas"].values())
    if c["convertidas"]:
        notas.append(quantas(c["convertidas"], "passou para preto e branco.", "passaram para preto e branco."))
    if c["ja_eram"]:
        notas.append(quantas(c["ja_eram"], "já estava em preto e branco.", "já estavam em preto e branco."))
    if ficaram:
        porques = {"formato": "formato que o conversor não lê", "grande": "imagem grande demais", "danificada": "imagem danificada"}
        avisos.append(quantas(ficaram, "ficou como estava", "ficaram como estavam") + ": " + ", ".join(t for k, t in porques.items() if c["mantidas"][k]) + ".")
    return avisos, notas


def comprimir(dados: bytes, params: dict, *, nucleo: Callable[[bytes, int], bytes], traco: Callable[[bytes, int], tuple[bytes, dict]],
              qpdf: Callable[..., bytes]) -> Resultado:
    """`nucleo(pdf, nível)`, `traco(pdf, limiar)` e `qpdf(pdf, web=…)` devolvem o PDF novo. O qpdf que não puder trabalhar levanta SemRecurso."""
    antes, maximo, avisos, notas = len(dados), limite(params), [], []
    atual, web, sem_web, cinza = dados, params["web"], "", params["escala_cinza"]
    if params["preto_branco"]:
        atual, contas = traco(dados, LIMIAR[params["detalhe"]])
        avisos, notas = _do_preto_e_branco(contas)

    def pronto(pdf: bytes) -> bytes:   # a abertura rápida acrescenta um pouco, que conta no tamanho pedido
        nonlocal sem_web
        if not web or sem_web or (pdf is dados and abre_rapido(pdf)):
            return pdf
        try:
            return qpdf(pdf, web=True)
        except SemRecurso as e:
            sem_web = str(e)
            return pdf

    def serve(pdf: bytes) -> bool:
        return cinza or len(pdf) <= POUCO * len(atual) or (maximo is not None and len(pdf) <= maximo)

    def tentar(nivel: int) -> bytes:
        nonlocal sem_perda
        novo = nucleo(atual, nivel)
        if serve(novo):
            return novo
        del novo   # não vale uma versão, e na memória atrapalha a próxima tentativa
        if sem_perda:   # há arquivos em que o núcleo não melhora nada e o qpdf, sem perda, melhora muito
            try:
                if serve(novo := qpdf(atual, web=False)):
                    return novo
            except SemRecurso:
                pass
            sem_perda = False
        return atual

    sem_perda = True
    if maximo is None:
        final, nivel = pronto(tentar(params["nivel"])), params["nivel"]
    elif len(atual) <= maximo and not cinza:
        final, nivel = pronto(atual), 0
    else:
        final, nivel = buscar(maximo, tentar)
        coube, final = len(final) <= maximo, pronto(final)
        while coube and len(final) > maximo and nivel < NIVEIS[-1]:   # passou do limite só com o que a abertura rápida acrescentou
            nivel, final = nivel + 1, b""
            final = pronto(tentar(nivel))
    depois, mudou = len(final), final != dados
    if sem_web:
        avisos.append(f"O arquivo não foi preparado para abrir mais rápido. {sem_web}")
    if maximo is not None and depois > maximo:
        avisos.insert(0, f"Não coube em {_pedido(params)}: o menor tamanho a que se chegou foi {tamanho(depois)}. Para enviar em partes, use “Dividir por tamanho ou quantidade”.")
    return Resultado(final, _resumo(params, antes, depois, mudou, nivel, maximo, web and not sem_web), mudou, avisos, notas)


def _pedido(params: dict) -> str:
    return f"{params['tamanho']:g} {params['unidade']}".replace(".", ",")


def _resumo(params: dict, antes: int, depois: int, mudou: bool, nivel: int, maximo: int | None, web: bool) -> str:
    cabe = maximo is not None and depois <= maximo
    if not mudou:
        if cabe:
            frase = f"O arquivo já cabe em {_pedido(params)}: tem {tamanho(antes)}."
        else:
            frase = f"Não deu para reduzir: o arquivo já está compacto ({tamanho(antes)})."
            if maximo is None and nivel <= 3:
                frase += " Os níveis de 4 a 9 reduzem também as imagens."
        return frase + (" Ele já abre rápido." if web else "") + " Nada foi alterado."
    if depois < antes:
        frase = reducao(antes, depois)
    elif params["escala_cinza"]:
        frase = f"O arquivo ficou em tons de cinza, com {tamanho(depois)} (tinha {tamanho(antes)})."
    elif params["preto_branco"]:
        frase = f"O arquivo ficou em preto e branco, com {tamanho(depois)} (tinha {tamanho(antes)})."
    else:
        frase = f"Não deu para reduzir: o arquivo já está compacto. Ele foi preparado para abrir mais rápido ({tamanho(depois)})."
    return frase + (f" Cabe em {_pedido(params)}" + (f", no nível {nivel}." if nivel else ".") if cabe else "")
