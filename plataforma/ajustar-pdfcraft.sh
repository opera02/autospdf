#!/bin/sh
# Uso: ajustar-pdfcraft.sh <pasta com uma cópia do código do PdfCraft>
# O PdfCraft recusa arquivo acima de 512 MiB. Aqui o teto passa para 2048 MiB, o mesmo de MAX_ARQUIVO_MB em adaptadores/pdfcraft.py: quem
# limita o arquivo é a plataforma, pela memória de cada instalação (capacidade.py). É a única mudança feita no código dele (ADR 85).
set -eu
cd "$1"
for f in apps/pdfcraft-cli/src/commands.rs crates/automation/src/paths.rs crates/automation/src/bates.rs; do
  sed -i 's/= 512 \* 1024 \* 1024;/= 2048 * 1024 * 1024;/; s/512 MiB/2048 MiB/g' "$f"
  grep -q '= 2048 \* 1024 \* 1024;' "$f" || { echo "ERRO: o teto de tamanho mudou de lugar em $f" >&2; exit 1; }
done
