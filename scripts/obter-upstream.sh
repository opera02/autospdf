#!/bin/sh
# Baixa o Stirling-PDF e o PdfCraft exatamente nas revisões de upstream.lock (clone raso por commit).
# Uso (na raiz do repositório): ./scripts/obter-upstream.sh
set -eu
. ./upstream.lock
obter() {  # $1 url  $2 revisão  $3 diretório
  if [ ! -d "$3/.git" ]; then
    mkdir -p "$3"; git -C "$3" init -q; git -C "$3" remote add origin "$1"
  fi
  git -C "$3" fetch -q --depth 1 origin "$2"
  git -C "$3" checkout -q --detach FETCH_HEAD
  atual=$(git -C "$3" rev-parse HEAD)
  [ "$atual" = "$2" ] || { echo "ERRO: $3 está em $atual, esperado $2" >&2; exit 1; }
  echo "ok: $3 @ $2"
}
obter "$STIRLING_URL" "$STIRLING_REV" upstream/stirling-pdf
obter "$PDFCRAFT_URL" "$PDFCRAFT_REV" upstream/pdfcraft
# Prova de procedência do núcleo: diretórios sob licença restrita existem no upstream,
# mas o build (nucleo/Dockerfile) os remove e falha se sobrar texto da licença restrita.
