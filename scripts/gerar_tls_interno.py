#!/usr/bin/env python3
"""Certificados internos do conjunto de servidores (ADR 60), sem subir contêiner.

Exemplo (servidor 1 em 10.0.0.5, servidor 2 em 10.0.0.6):
    python scripts/gerar_tls_interno.py --destino segredos/tls \\
        banco=banco,10.0.0.5 plataforma-1=plataforma,10.0.0.5 plataforma-2=10.0.0.6 proxy=proxy
Equivale a "autospdf gerar-tls-interno" dentro da imagem da plataforma.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plataforma"))

from autospdf.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["gerar-tls-interno", *sys.argv[1:]]))
