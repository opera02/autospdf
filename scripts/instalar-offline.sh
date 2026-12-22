#!/bin/sh
# Bootstrap confiável para instalar o pacote de scripts/pacote_offline.py (OFF-02, ADR 64).
#
# Este arquivo NÃO vai dentro do pacote. Obtenha-o de uma revisão confiável do AutosPDF e receba, por outro canal
# autenticado, o SHA-256 de MANIFESTO.autenticado impresso na montagem do pacote:
#
#   sh instalar-offline.sh PACOTE DESTINO sha256:<digest-publicado>
#
# Use "-" como DESTINO para apenas carregar as imagens. Nada do pacote é executado. Antes de chamar o Docker, este
# bootstrap autentica o inventário e confere o conjunto exato, tipo, modo, tamanho e SHA-256 de cada entrada. Links
# simbólicos, hard links, dispositivos, sockets, FIFOs, modos especiais e caminhos não normalizados são recusados.
set -eu

PACOTE_ARG="${1:-}"
DESTINO="${2:-}"
ESPERADO="${3:-${AUTOSPDF_MANIFESTO_SHA256:-}}"
if [ -z "$PACOTE_ARG" ] || [ -z "$ESPERADO" ]; then
  echo "uso: sh instalar-offline.sh PACOTE DESTINO sha256:<digest-publicado-por-canal-independente>" >&2
  exit 2
fi
[ "$DESTINO" != "-" ] || DESTINO=""
PACOTE=$(cd "$PACOTE_ARG" 2>/dev/null && pwd -P) || { echo "erro: pacote não encontrado: $PACOTE_ARG" >&2; exit 2; }
MANIFESTO_NOME="MANIFESTO.autenticado"
FORMATO_MANIFESTO="autospdf-manifesto-autenticado/1"

case "$ESPERADO" in
  sha256:*) ESPERADO_HEX=${ESPERADO#sha256:} ;;
  *) echo "erro: informe o digest confiável no formato sha256:<64 caracteres hexadecimais>" >&2; exit 2 ;;
esac
if [ "${#ESPERADO_HEX}" -ne 64 ]; then
  echo "erro: o digest confiável precisa ter 64 caracteres hexadecimais" >&2
  exit 2
fi
case "$ESPERADO_HEX" in
  *[!0-9a-f]*) echo "erro: o digest confiável precisa usar hexadecimal minúsculo" >&2; exit 2 ;;
esac

command -v docker >/dev/null 2>&1 || { echo "erro: Docker não encontrado nesta máquina" >&2; exit 2; }
command -v stat >/dev/null 2>&1 || { echo "erro: stat não encontrado nesta máquina" >&2; exit 2; }
command -v find >/dev/null 2>&1 || { echo "erro: find não encontrado nesta máquina" >&2; exit 2; }
command -v awk >/dev/null 2>&1 || { echo "erro: awk não encontrado nesta máquina" >&2; exit 2; }

sha256_arquivo() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    echo "erro: sha256sum ou shasum não encontrado nesta máquina" >&2
    exit 2
  fi
}

caminho_seguro() {
  case "$1" in
    ""|/*|./*|../*|*/./*|*/../*|*/.|*/..|*//*|*\\*|-*|*/-*|*[!A-Za-z0-9._@+:/-]*) return 1 ;;
    .|..) return 1 ;;
  esac
  return 0
}

cd "$PACOTE"
if [ -L "$MANIFESTO_NOME" ] || [ ! -f "$MANIFESTO_NOME" ] || [ "$(stat -c %h "$MANIFESTO_NOME")" -ne 1 ]; then
  echo "erro: $MANIFESTO_NOME precisa ser um arquivo regular sem links" >&2
  exit 2
fi

echo "1/4 autenticando o manifesto por um valor recebido fora do pacote..."
OBTIDO=$(sha256_arquivo "$MANIFESTO_NOME")
if [ "$OBTIDO" != "$ESPERADO_HEX" ]; then
  echo "erro: o digest de $MANIFESTO_NOME não corresponde ao valor confiável" >&2
  echo "      esperado: sha256:$ESPERADO_HEX" >&2
  echo "      obtido:   sha256:$OBTIDO" >&2
  exit 2
fi

# Recusa campos extras, linhas repetidas e inventário vazio antes de interpretar caminhos no shell.
if ! awk -F '\t' -v formato="$FORMATO_MANIFESTO" '
  NR == 1 { if ($0 != formato) exit 1; next }
  NF != 5 || visto[$5]++ { exit 1 }
  END { if (NR < 2) exit 1 }
' "$MANIFESTO_NOME"; then
  echo "erro: estrutura inválida em $MANIFESTO_NOME" >&2
  exit 2
fi

echo "2/4 conferindo caminhos, tipos, modos, tamanhos e somas..."
TAB=$(printf '\t')
NUMERO=0
while IFS="$TAB" read -r TIPO MODO TAMANHO SOMA CAMINHO EXTRA; do
  NUMERO=$((NUMERO + 1))
  if [ "$NUMERO" -eq 1 ]; then
    [ "$TIPO" = "$FORMATO_MANIFESTO" ] || { echo "erro: formato de manifesto desconhecido" >&2; exit 2; }
    continue
  fi
  if [ -n "$EXTRA" ] || ! caminho_seguro "$CAMINHO"; then
    echo "erro: caminho inválido na linha $NUMERO de $MANIFESTO_NOME" >&2
    exit 2
  fi
  case "$MODO" in
    [0-7][0-7][0-7]) ;;
    *) echo "erro: modo inválido para $CAMINHO" >&2; exit 2 ;;
  esac
  if [ -L "$CAMINHO" ]; then
    echo "erro: link simbólico não permitido: $CAMINHO" >&2
    exit 2
  fi
  case "$TIPO" in
    f)
      if [ ! -f "$CAMINHO" ] || [ "$(stat -c %h "$CAMINHO")" -ne 1 ]; then
        echo "erro: $CAMINHO precisa ser arquivo regular sem hard links" >&2
        exit 2
      fi
      case "$TAMANHO:$SOMA" in
        *[!0-9]:*|*:*[!0-9a-f]*) echo "erro: metadados inválidos para $CAMINHO" >&2; exit 2 ;;
      esac
      if [ "${#SOMA}" -ne 64 ] || [ "$(stat -c %a "$CAMINHO")" != "$MODO" ] \
          || [ "$(stat -c %s "$CAMINHO")" != "$TAMANHO" ] || [ "$(sha256_arquivo "$CAMINHO")" != "$SOMA" ]; then
        echo "erro: metadados ou conteúdo não conferem: $CAMINHO" >&2
        exit 2
      fi
      ;;
    d)
      if [ ! -d "$CAMINHO" ] || [ "$TAMANHO" != "-" ] || [ "$SOMA" != "-" ] \
          || [ "$(stat -c %a "$CAMINHO")" != "$MODO" ]; then
        echo "erro: diretório ou modo não confere: $CAMINHO" >&2
        exit 2
      fi
      ;;
    *) echo "erro: tipo de entrada não permitido para $CAMINHO" >&2; exit 2 ;;
  esac
done < "$MANIFESTO_NOME"

# Cada entrada real, inclusive diretórios, precisa ocorrer exatamente uma vez no inventário autenticado. `find -exec`
# passa o nome como argumento, sem reinterpretar quebras de linha ou curingas de um nome hostil.
if ! find . -mindepth 1 ! -path "./$MANIFESTO_NOME" -exec sh -c '
  manifesto=$1
  shift
  for encontrado do
    relativo=${encontrado#./}
    case "$relativo" in
      ""|/*|./*|../*|*/./*|*/../*|*/.|*/..|*//*|*\\*|-*|*/-*|*[!A-Za-z0-9._@+:/-]*|.|..)
        echo "erro: entrada com caminho não normalizado: $relativo" >&2
        exit 1
        ;;
    esac
    quantidade=$(awk -F "\t" -v caminho="$relativo" "NR > 1 && \$5 == caminho { n++ } END { print n + 0 }" "$manifesto")
    if [ "$quantidade" -ne 1 ]; then
      echo "erro: entrada fora do manifesto autenticado: $relativo" >&2
      exit 1
    fi
  done
' sh "$MANIFESTO_NOME" {} +; then
  exit 2
fi

if [ ! -f imagens.txt ]; then
  echo "erro: imagens.txt ausente do pacote autenticado" >&2
  exit 2
fi
echo "3/4 carregando as imagens autenticadas..."
while read -r REF ID ARQUIVO EXTRA; do
  [ -n "$REF" ] || continue
  if [ -n "$EXTRA" ]; then
    echo "erro: linha inválida em imagens.txt" >&2
    exit 2
  fi
  case "$ARQUIVO" in
    imagens/*) ;;
    *) echo "erro: caminho de imagem inválido: $ARQUIVO" >&2; exit 2 ;;
  esac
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
  echo "4/4 copiando somente as entradas autenticadas do projeto para $DESTINO..."
  if [ -e "$DESTINO" ] && [ -n "$(ls -A "$DESTINO" 2>/dev/null)" ]; then
    echo "   $DESTINO já existe e não está vazio: nada foi copiado (atualização: copie só os arquivos novos do projeto)."
  else
    mkdir -p "$DESTINO"
    while IFS="$TAB" read -r TIPO MODO TAMANHO SOMA CAMINHO EXTRA; do
      case "$CAMINHO" in
        projeto) chmod "$MODO" "$DESTINO" ;;
        projeto/*)
          RELATIVO=${CAMINHO#projeto/}
          ALVO="$DESTINO/$RELATIVO"
          if [ "$TIPO" = "d" ]; then
            mkdir -p "$ALVO"
            chmod "$MODO" "$ALVO"
          else
            mkdir -p "$(dirname "$ALVO")"
            cp -p "$CAMINHO" "$ALVO"
          fi
          ;;
      esac
    done < "$MANIFESTO_NOME"
  fi
  echo
  echo "Próximos passos (docs/instalacao.md, seção 2, Instalação sem internet):"
  echo "  cd $DESTINO"
  echo "  sh scripts/gerar-segredos.sh"
  echo "  cp .env.example .env    # ajuste domínio, porta e certificado"
  echo "  docker compose up -d --no-build --pull never"
else
  echo "4/4 imagens prontas; o pacote autenticado não foi copiado (DESTINO = -)."
fi
