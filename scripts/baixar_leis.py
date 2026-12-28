"""Baixa do normas.leg.br (Congresso Nacional, CC BY 4.0) o texto das leis que vão nas tabelas da verificação de citações.

Usa a mesma saída para a internet do serviço de consultas: identificação honesta, só os endereços liberados e pausa entre pedidos. Deixa na pasta
o arquivo oficial de cada lei, sem mexer nele; quem o lê é `scripts/tabelas_juridicas.py --leis PASTA`. Da lei que não tem texto ali fica o
registro dos dados abertos do Senado, que confirma número e data. O que já está na pasta não é pedido de novo.

Uso: python scripts/baixar_leis.py PASTA [LEI-10406 DEL-2848 …]        (sem nomes, todas as da lista de `tabelas_juridicas.py`)

Guarda também a relação das leis do ano, do Senado: dela sai o número da última, que mostra quando uma lei citada ainda não pode existir.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import date
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(RAIZ / "plataforma"), str(RAIZ / "scripts")]

from autospdf.consultas import leis  # noqa: E402
from autospdf.consultas.guarda import Guarda  # noqa: E402
from autospdf.consultas.rede import ErroConsulta, Rede  # noqa: E402
from tabelas_juridicas import LEIS, SEQUENCIA_UNICA, URN  # noqa: E402

PAUSA_S = 2.5


class _Gravador:
    def __init__(self, rede: Rede, base: Path) -> None:
        self.rede, self.base = rede, base

    def pedir(self, metodo: str, url: str, **opcoes):
        r = self.rede.pedir(metodo, url, **opcoes)
        self.base.with_suffix(".json" if "/normas?" in url else ".html" if "/binario/" in url else ".senado.json").write_bytes(r.dados)
        return r


def ultimas(rede: Rede, pasta: Path) -> None:
    for tipo in SEQUENCIA_UNICA:
        for ano in (date.today().year, date.today().year - 1):        # em janeiro, o ano pode ainda não ter nenhuma
            r = rede.pedir("GET", f"{leis.SENADO}lista?tipo={tipo}&ano={ano}", aceita="application/json", maximo=4 * 1024 * 1024)
            time.sleep(PAUSA_S)
            if leis._documentos(json.loads(r.dados), "ListaDocumento"):
                (pasta / f"ultimas-{tipo}.senado.json").write_bytes(r.dados)
                break


def main() -> None:
    pasta, nomes = Path(sys.argv[1]), set(sys.argv[2:])
    pasta.mkdir(parents=True, exist_ok=True)
    rede = Rede(leis.ENDERECOS)
    if not nomes:
        ultimas(rede, pasta)
    for tipo, numero, data, *_ in LEIS:
        nome = f"{tipo}-{numero}"
        if tipo == "ADCT" or nomes and nome not in nomes or (pasta / f"{nome}.json").exists():
            continue
        try:
            gravador = _Gravador(rede, pasta / nome)
            n = leis._norma(gravador, Guarda(None), f"urn:lex:br:federal:{URN[tipo]}:{data};{numero}")
            if n:
                print(nome, f"{len(n['linhas'])} dispositivos, último artigo {n['ultimo'] or '?'}, texto de {n['versao']}", "original" * n["original"], flush=True)
            else:
                achadas = leis._candidatas(gravador, Guarda(None), {"tipo": tipo, "numero": numero, "ano": None})["itens"]
                print(nome, "sem texto; no Senado:", [i["data"] for i in achadas], flush=True)
        except ErroConsulta as e:
            for sobra in pasta.glob(f"{nome}.*"):
                sobra.unlink()
            print(nome, "FALHOU:", e.codigo, e.mensagem, flush=True)
            if e.codigo == "bloqueado":        # o site pediu para parar
                break
        time.sleep(PAUSA_S)


if __name__ == "__main__":
    main()
