"""Filho isolado que procura páginas sem texto no resultado do OCR."""

from __future__ import annotations

import json
import sys


def main() -> None:
    prazo_s = float(sys.argv[2])
    if sys.platform == "linux":
        import resource

        memoria = int(sys.argv[3]) * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memoria, memoria))
        cpu = max(1, int(prazo_s) + 1)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024, 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    # Só importa o parser e lê o PDF depois de os limites do filho estarem ativos.
    from . import ferramentas_pdf

    textos = ferramentas_pdf.texto_por_pagina(sys.stdin.buffer.read(), prazo_s=prazo_s)
    json.dump([n for n, texto in enumerate(textos, 1) if not texto.strip()], sys.stdout)


if __name__ == "__main__":
    main()
