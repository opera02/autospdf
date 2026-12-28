"""Baixa do Banco Nacional de Precedentes (Pangea, do CNJ) as listas que vão nas tabelas da verificação de citações.

Usa a consulta pública e o código do serviço de consultas: identificação honesta, só o endereço liberado e pausa entre pedidos. Deixa na pasta um
arquivo por espécie, com os registros como vieram; quem os lê é `scripts/tabelas_juridicas.py --bnp PASTA`. São cerca de 70 pedidos. A espécie que
já está na pasta não é pedida de novo.

Uso: python scripts/baixar_precedentes.py PASTA [SUM RG …]        (sem nomes, todas)
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "plataforma"))

from autospdf.consultas import pangea  # noqa: E402
from autospdf.consultas.rede import Rede  # noqa: E402

PAUSA_S, POR_PAGINA = 2.0, 100


def orgaos(especie: str) -> list[str]:
    """As siglas dos tribunais que têm a espécie. As súmulas do STJ ficam de fora: as tabelas usam o arquivo dele, mais novo do que o banco."""
    return [sigla for sigla, tribunal in pangea.TRIBUNAIS.items() if pangea.tem(tribunal, especie) and (tribunal, especie) != ("STJ", "SUM")]


def lista(rede: Rede, especie: str) -> list[dict]:
    itens, pagina, total = [], 0, 1
    while pagina * POR_PAGINA < total:
        pagina += 1
        total, vieram = pangea.buscar(rede, orgaos(especie), especie, ordem="Nume-Asc", pagina=pagina, tamanho=POR_PAGINA)
        itens += vieram
        time.sleep(PAUSA_S)
    if len(itens) != total or len({(x["orgao"], x["nr"]) for x in itens}) != total:
        raise SystemExit(f"{especie}: vieram {len(itens)} de {total}. A lista mudou durante a leitura; rode de novo.")
    return itens


def main() -> None:
    pasta, nomes = Path(sys.argv[1]), sys.argv[2:] or [e for e in pangea.ESPECIES if e not in pangea.ACOES]
    pasta.mkdir(parents=True, exist_ok=True)
    rede = Rede(pangea.ENDERECOS)
    for especie in nomes:
        if (destino := pasta / f"{especie}.json").exists():
            continue
        itens = lista(rede, especie)
        destino.write_text(json.dumps(itens, ensure_ascii=False), encoding="utf-8")
        print(especie, len(itens), "de", len({x["orgao"] for x in itens}), "tribunais", flush=True)


if __name__ == "__main__":
    main()
