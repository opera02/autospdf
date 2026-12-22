#!/bin/sh
# Instala o AutosPDF numa máquina sem internet, a partir do pacote de scripts/pacote_offline.py (OFF-02, ADR 64).
#
#   sh instalar-offline.sh <pasta-do-pacote> <pasta-de-instalação> <soma>      ("" no lugar da pasta: só as imagens)
#
# <soma> é o SHA-256 do arquivo SHA256SUMS, que quem montou o pacote recebeu no fim da montagem e entregou por outro caminho
# (nunca junto do pacote). As somas de dentro do pacote só provam que ele chegou inteiro: quem o trocasse as refaria. Este
# instalador também vem no pacote, por isso o guia manda conferi-lo antes de executar (docs/instalacao.md, seção 2).
#
# 1. confere a soma recebida e, com ela, as somas SHA-256 de todos os arquivos do pacote (SHA256SUMS);
# 2. carrega cada imagem (docker load) e confere que a referência usada pelo Compose aponta para o digest do manifesto;
# 3. copia o projeto (compose, configuração, scripts, guia e licenças) para a pasta de instalação, se for informada.
# Não usa a rede: nada é baixado. Funciona com o sh do BusyBox (Alpine) e com o de outras distribuições.
set -eu

PACOTE=$(cd "${1:-$(dirname "$0")}" && pwd)
DESTINO="${2:-}"
SOMA=$(printf %s "${3:-}" | tr 'A-F' 'a-f')
case "$DESTINO" in ''|/*|[A-Za-z]:*) ;; *) DESTINO="$PWD/$DESTINO" ;; esac   # a pasta vale a partir de onde o comando foi dado
cd "$PACOTE"

if [ ! -f SHA256SUMS ] || [ ! -f imagens.txt ]; then
  echo "erro: $PACOTE não parece um pacote do AutosPDF (faltam SHA256SUMS ou imagens.txt)" >&2
  exit 2
fi
command -v docker >/dev/null 2>&1 || { echo "erro: Docker não encontrado nesta máquina" >&2; exit 2; }

if [ "${#SOMA}" -ne 64 ] || [ -n "$(printf %s "$SOMA" | tr -d '0-9a-f')" ]; then
  echo "erro: falta a soma do pacote: sh instalar-offline.sh <pasta-do-pacote> <pasta-de-instalação> <soma>" >&2
  echo "      São os 64 caracteres que apareceram no fim da montagem. Peça a quem montou o pacote, por outro caminho." >&2
  exit 2
fi

echo "1/3 conferindo as somas SHA-256..."
# só arquivos e pastas: uma ligação simbólica levaria a conferência (e a cópia) para fora do pacote
ESTRANHOS=$(find . ! -type f ! -type d)
if [ -n "$ESTRANHOS" ]; then
  echo "erro: o pacote tem ligações simbólicas ou arquivos especiais:" >&2
  echo "$ESTRANHOS" >&2
  exit 2
fi
if command -v sha256sum >/dev/null 2>&1; then OBTIDA=$(sha256sum < SHA256SUMS); else OBTIDA=$(shasum -a 256 < SHA256SUMS); fi
if [ "${OBTIDA%% *}" != "$SOMA" ]; then
  echo "erro: este não é o pacote que foi montado: a soma recebida não confere. Não instale; fale com quem o montou." >&2
  exit 2
fi
if command -v sha256sum >/dev/null 2>&1; then
  ERROS=$(mktemp)
  sha256sum -c SHA256SUMS >/dev/null 2>"$ERROS" || { cat "$ERROS" >&2; rm -f "$ERROS"; echo "erro: o pacote foi alterado ou está incompleto" >&2; exit 2; }
  rm -f "$ERROS"
else
  shasum -a 256 -c SHA256SUMS >/dev/null || { echo "erro: o pacote foi alterado ou está incompleto" >&2; exit 2; }
fi
# nenhum arquivo além dos listados (um arquivo a mais seria um arquivo não conferido)
ESPERADOS=$(wc -l < SHA256SUMS)
PRESENTES=$(find . -type f ! -path ./SHA256SUMS | wc -l)
if [ "$ESPERADOS" -ne "$PRESENTES" ]; then
  echo "erro: o pacote tem $PRESENTES arquivos, mas SHA256SUMS lista $ESPERADOS" >&2
  exit 2
fi

# imagens.txt é lido pelo shell: um \r no fim da linha viraria parte do nome do arquivo
if [ "$(tr -d '\r' < imagens.txt | wc -c)" -ne "$(wc -c < imagens.txt)" ]; then
  echo "erro: imagens.txt com fim de linha do Windows; gere o pacote de novo com scripts/pacote_offline.py" >&2
  exit 2
fi

echo "2/3 carregando as imagens..."
while read -r REF ID ARQUIVO; do
  [ -n "$REF" ] || continue
  docker load -i "$ARQUIVO" >/dev/null
  OBTIDO=$(docker image inspect --format '{{.Id}}' "$REF" 2>/dev/null || true)
  if [ "$OBTIDO" != "$ID" ]; then
    echo "erro: a imagem $REF não ficou com o digest esperado ($ID; obtido: ${OBTIDO:-nenhum})." >&2
    echo "      Use o Docker Engine 29+ ou ative o armazenamento de imagens do containerd, que preserva o digest no docker load." >&2
    exit 3
  fi
  echo "   ok  $REF"
done < imagens.txt

if [ -n "$DESTINO" ]; then
  echo "3/3 copiando o projeto para $DESTINO..."
  if [ -e "$DESTINO" ] && [ -n "$(ls -A "$DESTINO" 2>/dev/null)" ]; then
    echo "   $DESTINO já existe e não está vazio: nada foi copiado (atualização: copie só os arquivos novos do projeto)."
  else
    mkdir -p "$DESTINO"
    cp -R projeto/. "$DESTINO/"
  fi
  echo
  echo "Próximos passos (docs/instalacao.md, seção 2, Instalação sem internet):"
  echo "  cd $DESTINO"
  echo "  sh scripts/gerar-segredos.sh"
  echo "  cp .env.example .env    # ajuste domínio, porta e certificado"
  echo "  docker compose up -d --no-build --pull never"
else
  echo "3/3 imagens prontas; copie a pasta projeto/ para onde a pilha vai rodar."
fi
