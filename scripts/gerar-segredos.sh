#!/bin/sh
# Gera os segredos da implantação em ./segredos (ou no diretório indicado), sem sobrescrever os existentes.
# O diretório fica com permissão 700 (só o dono no servidor); os arquivos ficam legíveis dentro dos
# contêineres, que rodam com usuários sem privilégios (Compose monta cada segredo como arquivo).
set -eu
DIR="${1:-./segredos}"
umask 077
mkdir -p "$DIR"
chmod 700 "$DIR"
gerar() {  # $1 = arquivo, $2 = bytes aleatórios
  if [ -s "$DIR/$1" ]; then echo "mantido: $DIR/$1"; return; fi
  head -c "$2" /dev/urandom | base64 | tr -d '\n=+/' | cut -c1-40 > "$DIR/$1"
  chmod 644 "$DIR/$1"
  echo "criado:  $DIR/$1"
}
gerar db_senha.txt 48
gerar admin_senha.txt 36
gerar verificador_token.txt 48
gerar grafana_admin.txt 36        # painel de compose.observabilidade.yaml (opcional)
gerar coletor_token.txt 48        # plataforma <-> coletor de páginas da web (compose.pagina-web.yaml, opcional)
gerar icp_token.txt 48            # plataforma <-> serviço que busca LCRs e raízes da ICP-Brasil (compose.icp-brasil.yaml, opcional)
gerar consultas_token.txt 48      # plataforma <-> serviço que consulta leis e jurisprudência (compose.consultas-oficiais.yaml, opcional)
gerar assinador_token.txt 48      # plataforma <-> assinador do token A3 (compose.token.yaml, opcional)
vazio() {  # $1 = arquivo que a administração preenche depois; vazio = integração desligada
  if [ -e "$DIR/$1" ]; then echo "mantido: $DIR/$1"; return; fi
  : > "$DIR/$1"
  chmod 644 "$DIR/$1"
  echo "criado:  $DIR/$1 (vazio: integração desligada)"
}
vazio google_client_secret.txt
vazio microsoft_client_secret.txt
vazio ia_chave.txt
vazio oidc_client_secret.txt
vazio saml_idp_cert.pem
vazio saml_sp_chave.pem
vazio saml_sp_cert.pem
vazio sso_ca.pem
vazio s3_segredo.txt
vazio s3_ca.pem
vazio smtp_senha.txt              # senha do e-mail que manda as notificações (compose.email.yaml, opcional)
vazio smtp_ca.pem
vazio token_pin.txt               # PIN do token A3 do servidor (compose.token.yaml); vazio = o assinador não tenta
vazio prometheus_chave.txt        # chave de API só com o escopo "metricas" (compose.observabilidade.yaml)
# Destinos nomeados por organização (ADR 63): destinos.json e os segredos de cada destino S3, montados em /run/destinos.
if [ ! -d "$DIR/destinos" ]; then
  mkdir -p "$DIR/destinos"
  chmod 755 "$DIR/destinos"      # o diretório de cima segue 700; aqui só o contêiner precisa entrar
  echo "criado:  $DIR/destinos/ (vazio: residência por organização desligada)"
fi
echo
echo "Senha inicial do administrador: arquivo $DIR/admin_senha.txt (troque após o primeiro acesso)."
echo "Faça backup de $DIR e do volume de chaves em local separado dos dados."
