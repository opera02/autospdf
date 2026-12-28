"""Peças das ferramentas de proteção: senha e restrições, páginas cobertas por inteiro e a conferência, por outro leitor, do que saiu do núcleo."""

from __future__ import annotations

import math
import re

from pypdf import PdfReader
from pypdf.constants import UserAccessPermissions as Pode
from pypdf.generic import DecodedStreamObject, NameObject

from . import ferramentas_pdf, layout, ocr_blocos, pdf_util

# A permissão que cada opção tira (ISO 32000-2, tabela 22).
RESTRICOES = {"impedir_impressao": Pode.PRINT, "impedir_impressao_alta": Pode.PRINT_TO_REPRESENTATION, "impedir_copia": Pode.EXTRACT,
              "impedir_leitor_tela": Pode.EXTRACT_TEXT_AND_GRAPHICS, "impedir_edicao": Pode.MODIFY, "impedir_montagem": Pode.ASSEMBLE_DOC,
              "impedir_preenchimento": Pode.FILL_FORM_FIELDS, "impedir_comentarios": Pode.ADD_OR_MODIFY}


def conferir_senha(pdf: bytes, params: dict) -> dict:
    """Abre o resultado como quem o recebe: a senha pedida tem de abrir, e as restrições têm de valer para quem a usa."""
    try:
        leitor = PdfReader(pdf_util.como_arquivo(pdf), strict=False)
        quem = int(leitor.decrypt(params.get("senha") or ""))
        pode = leitor.user_access_permissions
    except Exception as e:   # arquivo que o núcleo abre e o pypdf não
        raise ferramentas_pdf.ErroPdf("conferencia_divergente", "Não foi possível conferir a senha e as restrições no resultado. Ele foi descartado.") from e
    pedidas = [bit for nome, bit in RESTRICOES.items() if params.get(nome)]
    if not leitor.is_encrypted or not quem or (pedidas and (quem != 1 or pode is None or any(pode & bit for bit in pedidas))):
        raise ferramentas_pdf.ErroPdf("conferencia_divergente", "A conferência independente não achou no resultado a senha e as restrições pedidas. "
                                      "Ele foi descartado.")
    return {"estado": "conferida", "leitor": "pypdf"}


# ---------------------------------------------------------------------------- marca d'água
MAX_REPETICOES, MAX_NA_PAGINA = 300_000, 20_000   # no arquivo inteiro e em cada página; o núcleo escreve uns 2.300 textos por segundo


def medidas_da_marca(params: dict) -> tuple[float, float]:
    """Largura e altura de cada repetição do texto, com o espaço em volta."""
    linhas, letra = params["texto"].replace("\\n", "\n").split("\n"), params["tamanho"]
    return (params["espaco_horizontal"] + letra * max(sum(0.26 if c in " .,;:'|!ilj" else 0.55 for c in x) for x in linhas),
            params["espaco_vertical"] + letra * len(linhas))


def conferir_repeticoes(pdf: bytes, largura: float, altura: float, rotacao: float = 0) -> None:
    """O núcleo enche cada página com a marca, sem limite: sem espaço e com letra miúda, um pedido só o prenderia por minutos."""
    giro = math.radians(rotacao)
    passo_x = max(abs(largura * math.cos(giro)) + abs(altura * math.sin(giro)), 0.01)
    passo_y = max(abs(largura * math.sin(giro)) + abs(altura * math.cos(giro)), 0.01)
    vezes = [(min(l / passo_x, 10_000) + 2) * (min(a / passo_y, 10_000) + 2) for l, a in ferramentas_pdf.info_paginas(pdf)["tamanhos"]]
    if sum(vezes) > MAX_REPETICOES or max(vezes, default=0) > MAX_NA_PAGINA:
        raise ferramentas_pdf.ErroPdf("marca_repetida_demais", "Com essas medidas a marca se repetiria vezes demais neste arquivo. Aumente o espaço entre as repetições ou o "
                                      "tamanho dela.")


# ---------------------------------------------------------------------------- tarja de texto
_TARJA = re.compile(rb"(/Artifact BMC\s+q 0 0 0 rg 0 G )(-?[0-9.]{1,20}) (-?[0-9.]{1,20}) (-?[0-9.]{1,20}) (-?[0-9.]{1,20}) (re f\* Q)")


def alargar_tarjas(pdf: bytes, original: bytes, margem: float) -> tuple[bytes, set[int]]:
    """Aumenta os retângulos que o núcleo acabou de desenhar e diz em que páginas: a margem que ele aceita no pedido não muda nada na versão 3.6.2.
    Os de uma tarja anterior, que já estavam no original, ficam como estão."""
    paginas, antigas = set(), ferramentas_pdf._leitor(original).pages

    def conteudo(p) -> bytes:
        c = p.get_contents()
        return c.get_data() if c is not None else b""

    def maior(m: re.Match, velhas: set[bytes]) -> bytes:
        if m[0] in velhas:
            return m[0]
        x, y, w, h = (float(v) for v in m.group(2, 3, 4, 5))
        return m[1] + f"{x - margem:.3f} {y - margem:.3f} {w + 2 * margem:.3f} {h + 2 * margem:.3f} ".encode() + m[6]

    def acao(w) -> None:
        for n, p in enumerate(w.pages, 1):
            velhas = {m[0] for m in _TARJA.finditer(conteudo(antigas[n - 1]))}
            atual = conteudo(p)
            novo = _TARJA.sub(lambda m: maior(m, velhas), atual)
            if novo != atual:
                fluxo = DecodedStreamObject()
                fluxo.set_data(novo)
                p[NameObject("/Contents")] = w._add_object(fluxo.flate_encode())
                paginas.add(n)

    return layout._editar(pdf, acao, "Não foi possível aumentar a margem da tarja neste PDF."), paginas


# ---------------------------------------------------------------------------- tarja de áreas
AREAS_POR_PEDIDO = 150   # cada área são seis campos do formulário, e o servidor do núcleo recusa pedidos com mais de mil
PAGINA_INTEIRA = {"x": -0.01, "y": -0.01, "largura": 1.02, "altura": 1.02}   # com sobra: o arredondamento deixaria um fio da página na borda


def por_extenso(paginas: list[int], maximo: int = 20) -> str:
    """[1, 3, 4, 5, 8, 9] → "1, 3 a 5, 8 e 9". Passando de `maximo` trechos, diz quantas páginas ficaram fora da lista."""
    trechos: list[list[int]] = []
    for n in paginas:
        if trechos and trechos[-1][-1] == n - 1:
            trechos[-1].append(n)
        else:
            trechos.append([n])
    partes = [x for t in trechos[:maximo] for x in ([f"{t[0]} a {t[-1]}"] if len(t) > 2 else map(str, t))]
    if resto := sum(map(len, trechos[maximo:])):
        partes.append(f"mais {resto}")
    return partes[0] if len(partes) == 1 else ", ".join(partes[:-1]) + " e " + partes[-1]


def tem_anotacoes(pdf: bytes) -> bool:
    return any(ocr_blocos._anotacoes(p) for p in ferramentas_pdf._leitor(pdf).pages)


def sem_desenho(pdf: bytes, paginas: list[int] | None = None) -> str | None:
    """Notas à vista que não trazem o próprio desenho: cada leitor inventa o seu, e na página que vira imagem elas não entram. É o que dizer delas."""
    leitor = ferramentas_pdf._leitor(pdf)
    quantas = sum(1 for n in (paginas or range(1, len(leitor.pages) + 1)) for _, a in ocr_blocos._anotacoes(leitor.pages[n - 1])
               if a.get("/Subtype") not in ("/Link", "/Popup", "/Widget") and "/N" not in ocr_blocos._dic(a.get("/AP")) and not ocr_blocos.oculta(a))
    if not quantas:
        return None
    return f"{quantas} {'anotação' if quantas == 1 else 'anotações'} do original sem desenho próprio não {'aparece' if quantas == 1 else 'aparecem'} no resultado."
