"""Segunda conferência dos pares antes/depois que `cargo test` deixa na pasta temporária: o pypdf lê o dicionário e o PdfCraft
desenha a página, e cada ponto da figura tem de sair com a mesma cor (preto ou branco) antes e depois.

    python tests/conferencia.py <pasta tmp do cargo> <pdfcraft-cli>
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from pypdf import PdfReader

LARGURA, ALTURA, ESCALA = 43, 40, 10
# Aqui os pontos claros são invisíveis ou meio transparentes de propósito, e o antes não serve de comparação.
SO_DEPOIS = {"mask-por-cor", "smask"}
# Pares que não são da figura.
OUTRAS = {"tons", "grao", "titulo", "larga"}


def preto(x: int, y: int) -> bool:
    return x < 8 or (y < 8 and x < 32) or (16 <= y < 24 and x < 24)


def desenhar(cli: str, pdf: Path) -> list[bool]:
    """Se o centro de cada ponto da imagem aparece escuro na página desenhada."""
    pam = pdf.with_suffix(".pam")
    subprocess.run([cli, "render", str(pdf), "--page", "1", "--dpi", "72", "--out", str(pam)], check=True, capture_output=True)
    cabecalho, dados = pam.read_bytes().split(b"ENDHDR\n", 1)
    campos = dict(linha.split(b" ", 1) for linha in cabecalho.splitlines() if b" " in linha)
    larg, canais = int(campos[b"WIDTH"]), int(campos[b"DEPTH"])
    assert (larg, int(campos[b"HEIGHT"])) == (LARGURA * ESCALA, ALTURA * ESCALA)
    centros = (((y * ESCALA + 5) * larg + x * ESCALA + 5) * canais for y in range(ALTURA) for x in range(LARGURA))
    return [sum(dados[i:i + 3]) < 3 * 128 for i in centros]


def conferir(cli: str, antes: Path, depois: Path) -> str:
    nome = antes.name.removesuffix("-antes.pdf")
    objetos = PdfReader(depois).pages[0]["/Resources"]["/XObject"]
    img = next(iter(objetos.values())).get_object()
    img = img if img["/Subtype"] == "/Image" else next(iter(img["/Resources"]["/XObject"].values())).get_object()
    assert (img["/BitsPerComponent"], img["/ColorSpace"]) == (1, "/DeviceGray"), nome
    if img["/Filter"] == "/CCITTFaxDecode":
        p = img["/DecodeParms"]
        assert (p["/K"], p["/Columns"], p["/Rows"], p["/BlackIs1"].value) == (-1, img["/Width"], img["/Height"], False), nome
    certo = [preto(x, y) for y in range(ALTURA) for x in range(LARGURA)]
    assert desenhar(cli, depois) == certo, f"{nome}: o depois não é a figura"
    if nome not in SO_DEPOIS:
        assert desenhar(cli, antes) == certo, f"{nome}: o antes não é a figura"
    return f"{nome}: {img['/Filter']}"


if __name__ == "__main__":
    pasta, cli = Path(sys.argv[1]), sys.argv[2]
    pares = [(a, a.with_name(a.name.replace("-antes", "-depois"))) for a in sorted(pasta.glob("*-antes.pdf"))]
    feitos = [conferir(cli, a, d) for a, d in pares if d.exists() and a.name.split("-antes")[0] not in OUTRAS]
    assert len(feitos) > 25, feitos
    print("\n".join(feitos), f"{len(feitos)} pares conferidos", sep="\n")
