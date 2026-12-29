# Guia de instalação — AutosPDF

Implantação de referência: **servidor Linux + Docker Compose**. Tudo roda no seu servidor: não há contas, licenças, créditos nem serviços do fornecedor do Stirling envolvidos.

> Estado: a instalação foi validada no Docker Desktop (motor Linux). Falta repetir num servidor Linux nativo: é o item 1 de [`progresso.md`](progresso.md#4-pendências-em-ordem-o-primeiro-teste-pendente-é-o-1). Use uma instalação de homologação primeiro.

## 1. Requisitos

| Item | Mínimo sugerido |
|---|---|
| Sistema | Linux x86_64 (Debian 12+/Ubuntu 22.04+ ou equivalente) |
| Docker | Engine 24+ com Compose v2 e BuildKit |
| CPU / memória | 4 vCPU / 8 GB (núcleo 3 GB, trabalhador 2 GB, verificador 1,5 GB, banco 1 GB) |
| Disco | 20 GB para imagens e build, mais o volume de documentos |
| Rede no build | Acesso a GitHub, Docker Hub, crates.io, PyPI, Maven Central e Debian (só durante o `--build`) |
| Rede em execução | Somente a porta HTTPS publicada (padrão 8443). Núcleo, verificador e banco ficam em redes internas, sem saída para a internet |

## 2. Instalação

```sh
git clone <seu-repositório-autospdf> autospdf && cd autospdf
./scripts/obter-upstream.sh          # Stirling-PDF e PdfCraft nas revisões de upstream.lock
./scripts/gerar-segredos.sh          # segredos/ (700): senha do banco, senha inicial do admin, token do verificador
cp .env.example .env                 # ajuste domínio, porta, caminhos, limites
docker compose up -d --build         # primeira vez: compila o núcleo (Java), o pdfcraft-cli (Rust) e a plataforma
docker compose ps                    # todos "healthy", menos o proxy, que aparece só como "Up"
```

Acesse `https://<AUTOSPDF_DOMINIO>:<AUTOSPDF_PORTA_HTTPS>`. Entre com `AUTOSPDF_ADMIN_EMAIL` e a senha guardada em `segredos/admin_senha.txt`. Depois troque a senha em **Conta**.

O administrador inicial só é criado se o banco estiver vazio. Ele administra contas e equipes, mas **não** lê arquivos privados de outras pessoas.

### TLS

| `AUTOSPDF_TLS` | Uso |
|---|---|
| `internal` (padrão) | CA local do Caddy. Distribua `docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt .` aos computadores do escritório |
| `"/certs/cert.pem /certs/chave.pem"` | Certificado próprio, colocado em `implantacao/certificados/` (montado somente leitura) |
| `voce@dominio` | ACME/Let's Encrypt. Exige DNS público e porta acessível |

Certificado próprio: a chave precisa ser do `root`. O proxy roda sem o privilégio de ler arquivos de outros usuários e não abre uma chave `600` que pertença à sua conta.

```sh
sudo install -m 644 -o root -g root cert.pem implantacao/certificados/cert.pem
sudo install -m 600 -o root -g root chave.pem implantacao/certificados/chave.pem
```

### Atrás de um proxy que já existe

Se o servidor já tem um nginx (ou outro proxy) atendendo a porta 443, deixe-o repassar para o Caddy do AutosPDF, e não direto para a plataforma: é o Caddy que limita o tamanho do envio e tira dos registros os tokens dos links e as buscas. Decisão em [`arquitetura.md`](arquitetura.md), ADR 76.

No `.env`:

```sh
AUTOSPDF_DOMINIO=pdf.exemplo.com.br              # o mesmo nome do nginx
AUTOSPDF_URL_PUBLICA=https://pdf.exemplo.com.br  # sem a porta 8443
AUTOSPDF_ENDERECO_PUBLICO=127.0.0.1              # só o nginx deste servidor alcança o Caddy
AUTOSPDF_PROXY_EXTERNO=private_ranges            # aceita do nginx o endereço de quem acessa
```

`AUTOSPDF_PROXY_EXTERNO` diz de quem o Caddy aceita o `X-Forwarded-For`. Sem ele, todos chegam à plataforma com o endereço do nginx, e cinco senhas erradas de uma pessoa bloqueiam o login por senha de todas. `private_ranges` só é seguro com a porta presa em `127.0.0.1`. Mais restrito ainda é informar só o endereço por onde o nginx chega ao Caddy, o gateway da rede `borda` (`docker network inspect autospdf_borda`, campo `Gateway`), se você fixar a sub-rede. Se o outro proxy fica em outra máquina, informe só o endereço dele (por exemplo, `10.0.0.5`) e libere a porta 8443 apenas para ela.

Com `AUTOSPDF_TLS=internal`, copie a raiz do Caddy para o nginx conferir (`docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt .`) e grave-a como `/etc/nginx/autospdf-caddy-raiz.crt`. Exemplo de site:

```nginx
server {
    listen 443 ssl;
    server_name pdf.exemplo.com.br;
    ssl_certificate     /caminho/cert.pem;
    ssl_certificate_key /caminho/chave.pem;

    # Os endereços trazem tokens de links e buscas. O Caddy já registra os acessos sem eles.
    access_log off;
    error_log /var/log/nginx/autospdf-erro.log crit;

    client_max_body_size 120m;                       # o mesmo de AUTOSPDF_PROXY_MAX_CORPO

    location / {
        proxy_pass https://127.0.0.1:8443;
        proxy_http_version 1.1;
        proxy_set_header Host $host;                 # precisa ser igual a AUTOSPDF_DOMINIO
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_ssl_server_name on;
        proxy_ssl_name $host;
        proxy_ssl_verify on;
        proxy_ssl_verify_depth 2;
        proxy_ssl_trusted_certificate /etc/nginx/autospdf-caddy-raiz.crt;
        proxy_request_buffering off;
        proxy_buffering off;                         # os documentos não passam pelo disco do nginx
        proxy_read_timeout 600s;
    }
}
```

Para conferir, erre a senha de uma conta de teste cinco vezes num computador: ele fica bloqueado, e outro continua entrando. O caminho Caddy → plataforma é conferido por `python3 scripts/ensaio_proxy_externo.py`, em contêineres descartáveis. O exemplo do nginx já foi usado numa instalação real, com envio de 92 MB e o bloqueio por endereço; a conferência do certificado (`proxy_ssl_verify`) ainda não foi testada.

**Com um túnel da Cloudflare na frente do nginx**

- O nginx vê todo mundo como `127.0.0.1`. Troque a linha do endereço por `proxy_set_header X-Forwarded-For $http_cf_connecting_ip;`. Só faça isso se o site for acessível apenas pelo túnel: fora dele, qualquer um pode mandar esse cabeçalho com o endereço que quiser.
- Nos planos Free e Pro, a Cloudflare recusa envios acima de 100 MB antes de chegarem aqui. Use `AUTOSPDF_MAX_UPLOAD_MB=95` e, para PDFs maiores, `AUTOSPDF_MAX_ARQUIVO_MB`, que envia em partes (veja abaixo).
- O túnel abre o TLS na Cloudflare: os documentos passam por ela. Decida isso antes, com quem responde pelo sigilo.
- A Cloudflare faz o navegador guardar os arquivos `.js` e `.css` por horas, mesmo que o AutosPDF peça para conferir a cada visita. Não é preciso mudar nada: o endereço desses arquivos muda a cada versão, e quem recarrega a página depois de uma atualização recebe todos os novos. Uma regra sua de cache não deve incluir a página inicial (`/`).

### Arquivos acima de 100 MB

Há dois limites. `AUTOSPDF_MAX_UPLOAD_MB` é o maior tamanho de **um pedido** e precisa caber no proxy da frente. `AUTOSPDF_MAX_ARQUIVO_MB` é o maior **arquivo** aceito: acima do primeiro limite, a tela envia em partes de até 50 MB, repete só a parte que falhar e continua depois de uma queda. Vem desligado. Vale para PDF, documentos do Office, imagens, envio pelo celular e cópias de e para o Nextcloud, o Google e o Microsoft. Decisões em [`arquitetura.md`](arquitetura.md), ADRs 79 e 83.

A maior parte das operações precisa do PDF inteiro na memória. Antes de aumentar o limite, dê memória aos contêineres. Para arquivos de até 600 MB:

```sh
AUTOSPDF_MAX_ARQUIVO_MB=600
AUTOSPDF_MEMORIA_NUCLEO=8g          # com menos, o limite do núcleo cai: 6g dá cerca de 510 MB, 4g, 330 MB, e 3g, 245 MB
AUTOSPDF_TMP_NUCLEO=3g              # é memória e conta nos 8g do núcleo
AUTOSPDF_MEMORIA_TRABALHADOR=4g
AUTOSPDF_MEMORIA_VERIFICADOR=4g     # com 3g, as que gravam pelo PdfCraft param em cerca de 490 MB
AUTOSPDF_TMP_VERIFICADOR=2g         # é memória e conta nos 4g do verificador
```

Com o resto nos padrões, os limites somam cerca de 18,5 GB. São tetos: a memória só é usada durante o trabalho. No disco, deixe livre no volume `dados` pelo menos três vezes o maior arquivo, além do que já está guardado: as partes e o arquivo montado existem ao mesmo tempo.

| Com esses valores | Até |
|---|---|
| Enviar (pelo computador ou pelo celular), ver as páginas, baixar e enviar nova versão | 600 MB |
| Importar do Nextcloud, do Google e do Microsoft, e enviar para eles | 600 MB |
| Imagens para PDF | 600 MB, na soma das 50 |
| Office para PDF | 500 MB, o limite do conversor; mais memória não muda. O Word também não abre arquivo acima de 512 MB |
| Baixar um anexo de dentro do PDF; perguntar ao assistente de IA | 600 MB |
| Todas as operações, menos as das linhas abaixo; quando há mais de um arquivo, a soma deles | 600 MB |
| Editar parágrafos, trocar texto, anotar, desenhar e revisar o OCR | 600 MB, com até `AUTOSPDF_MAX_UPLOAD_MB` nas páginas do pedido: só elas vão ao PdfCraft |
| Pôster | 540 MB |
| Sobrepor | 555 MB |
| PDF para HTML e para XML | 510 MB |
| Montar um portfólio | 100 MB, qualquer que seja a memória |
| Baixar, compartilhar ou enviar às nuvens **com a marca d'água obrigatória ligada** | 200 MB, a metade de `AUTOSPDF_MEMORIA_DOCUMENTOS_MB`; sem ela, 600 MB |

Numa automação vale o menor limite entre os passos, e o pedido é recusado antes de começar, dizendo qual passo não aceita o arquivo.

Nas operações que transformam páginas em imagem, o que limita é o **resultado**, que pesa mais que o PDF: 100 MB de páginas digitalizadas viraram 398 MB em “PDF para imagens”, a 150 pontos por polegada, e 50 MB viraram 395 MB no “Efeito de digitalização” com qualidade alta. Com 4 GB no trabalhador, o resultado pode ter cerca de 1 GB. Acima disso, a operação para e avisa; use menos pontos por polegada ou qualidade menor, ou divida o arquivo.

O que passa do limite é recusado antes de começar, e a mensagem diz o tamanho aceito. Com menos memória, a plataforma calcula sozinha um limite menor para cada operação; não é preciso ajustar nada além das variáveis acima. Dois trabalhos grandes que juntos não cabem na memória rodam um depois do outro.

**O que foi medido e o que é projeção.** Num servidor, com esses valores e um PDF de 589 MB, passaram enviar, ver as páginas, baixar, a conversão de imagens, 76 operações, cada uma sozinha, e dois trabalhos grandes pedidos juntos, sem reinício. O núcleo chegou a 6 GB: com esse limite, o sistema o matou num ensaio anterior, e por isso a tabela pede 8. Passaram também Office com 496 MB e, com 509 MB, pôster, sobrepor, PDF para HTML e para XML. São projeção sobre medidas menores: pôster e sobrepor daí até o limite de cada um; o envio pelo celular, as nuvens e o assistente de IA; e as operações que o ensaio não prepara, como executar o JavaScript do PDF, recuperar versão anterior e editar parágrafos. Numa instalação de teste, confira com um arquivo do tamanho do seu maior processo antes de liberar o uso. O ambiente Python e o certificado são os da verificação (seção 3):

```sh
.venv-verif/bin/python scripts/verificar_arquivo_grande.py --mb 600 --url https://localhost:8443 --ca ./build/caddy-raiz.crt \
  --admin-email admin@exemplo.local --admin-senha-arquivo segredos/admin_senha.txt
```

O script cria uma conta e um PDF sintético, envia em partes, confere páginas e download, roda nove operações, duas delas também ao mesmo tempo, e confere que nenhum contêiner reiniciou nem perdeu processo por falta de memória. Com `--operacoes tudo`, passa também pelas outras e pela conversão de Office e de imagens; dá para dividir em rodadas, com os nomes separados por vírgula. Com `--mb 520 --operacoes poster,sobrepor,pdf_para_html,pdf_para_xml,converter_office`, passa pelas que não chegam a 600 MB perto do limite de cada uma. Precisa de disco livre: o dobro do tamanho onde roda e, no servidor, cerca de 15 vezes para as nove e 60 para todas. Os arquivos vão para a lixeira da conta de teste e continuam ocupando espaço: use uma instalação que você possa apagar.

### Caminhos e volumes

Em `AUTOSPDF_VOLUME_DADOS`, `AUTOSPDF_VOLUME_CHAVES`, `AUTOSPDF_VOLUME_BANCO` e `AUTOSPDF_VOLUME_BACKUPS`, use o nome de um volume Docker (padrão) ou um caminho absoluto no servidor.

Com caminhos do servidor, crie as pastas antes do primeiro `docker compose up`. A plataforma roda como o usuário 10001 e não grava numa pasta do `root`, que é como o Docker a criaria. A do banco não precisa: o PostgreSQL acerta o dono sozinho.

```sh
sudo install -d -m 700 -o 10001 -g 10001 /srv/autospdf/dados /srv/autospdf/chaves /srv/autospdf/backups
```

- **Mantenha as chaves em disco ou backup diferente dos dados.** Sem o chaveiro, os documentos cifrados não podem ser lidos.
- Para trocar a chave mestra: `docker compose exec plataforma autospdf rotacionar-chave`.
- Para conferir a trilha de auditoria: `docker compose exec plataforma autospdf verificar-auditoria`.

### Instalação sem internet

Para um servidor sem acesso à internet, monte um **pacote** numa máquina com o Docker e as imagens já compiladas e leve-o por mídia ou rede interna. O pacote traz as imagens em `docker save` (cada uma fixada pelo digest), o projeto (compose, `implantacao/`, `.env.example`, scripts de segredos e de verificação, este guia e as licenças), um `manifesto.json` e as somas SHA-256 de todos os arquivos. Não leva segredos, `.env`, chaves nem dados: eles são gerados no servidor.

**Na máquina de montagem** (com as imagens compiladas, `docker compose build`):

```sh
python3 scripts/pacote_offline.py criar                          # build/pacote-offline (cerca de 750 MB)
python3 scripts/pacote_offline.py criar --com-observabilidade    # inclui Prometheus, Grafana e Jaeger (seção 4.12)
python3 scripts/pacote_offline.py conferir build/pacote-offline  # somas, arquivos a mais ou a menos, segredos, digests
```

No fim, o `criar` mostra a **soma do pacote** (64 caracteres), que é o SHA-256 do arquivo `SHA256SUMS`. Entregue-a a quem vai instalar **por outro caminho** (telefone, mensagem, papel), nunca na mesma mídia. As somas que vão dentro do pacote só provam que ele chegou inteiro: quem trocasse o pacote no caminho as refaria. A soma do pacote é o que prova que ele é o que você montou.

O script recusa montar o pacote se uma imagem de terceiros não estiver fixada por digest, se a imagem local não tiver o digest esperado ou se a etiqueta local (por exemplo, `caddy:2.10-alpine`) apontar para outro digest; nesse caso, rode `docker pull` com a referência do `.env.example` e `docker tag` para a etiqueta. As imagens são salvas pela etiqueta e sem `--platform`, para que o `docker load` no servidor reproduza o mesmo digest; a conferência confere isso em cada arquivo salvo. Exige o Docker com o armazenamento de imagens do containerd (padrão do Docker Desktop e do Docker Engine 29), porque só nele o identificador da imagem é o digest que o `docker load` reproduz no destino.

**No servidor sem internet** (Docker Engine 29+ com o mesmo armazenamento; `sh`, `sha256sum` e o Docker bastam):

```sh
COPIA=$(mktemp -d /var/tmp/autospdf.XXXXXX)                      # pasta nova, em que só esta conta escreve
cp -R /midia/pacote-offline/. "$COPIA" && cd "$COPIA"            # confere e instala a cópia local, não a mídia
SOMA=                                                            # os 64 caracteres recebidos de quem montou o pacote
echo "$SOMA  SHA256SUMS" | sha256sum -c - && sha256sum -c SHA256SUMS >/dev/null && sh instalar-offline.sh . /opt/autospdf "$SOMA"
cd /opt/autospdf
./scripts/gerar-segredos.sh
cp .env.example .env                                             # ajuste domínio, porta, caminhos, limites
docker compose up -d --no-build --pull never
```

A terceira linha confere o pacote com as ferramentas do próprio servidor antes de executar qualquer arquivo dele, porque o instalador também vem no pacote. Se aparecer erro nela, não instale: fale com quem montou o pacote.

O instalador não roda sem a soma. Ele a confere de novo, recusa ligações simbólicas e confere as somas de todos os arquivos (e que não sobrou nenhum fora da lista) antes de carregar qualquer imagem, carrega as imagens e confere que cada uma ficou com o digest do manifesto; em qualquer divergência para sem copiar nada. O `--no-build --pull never` garante que o Compose não tente buscar nada na rede.

Para conferir a instalação sem instalar Python no servidor, use a própria imagem da plataforma, que já tem o que o `verificar_implantacao.py` precisa:

```sh
mkdir -p build
docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt ./build/caddy-raiz.crt
docker run --rm --network host --user 0:0 -v "$PWD:/opt/autospdf" --entrypoint python autospdf/plataforma:0.1.0 \
    /opt/autospdf/scripts/verificar_implantacao.py --url https://localhost:8443 --ca /opt/autospdf/build/caddy-raiz.crt \
    --admin-email admin@exemplo.local --admin-senha-arquivo /opt/autospdf/segredos/admin_senha.txt
```

O ensaio completo (`scripts/ensaio_offline.py`, depois de `pacote_offline.py criar`) faz isso num Docker separado, dentro de uma rede sem saída: prova que não há internet, instala pelo pacote, sobe a pilha e roda a verificação (ADR 64). Com a memória do Docker curta, pare antes a pilha de desenvolvimento (`docker compose stop`).

## 3. Verificação pós-instalação

Rode numa instalação nova ou de homologação. O script cria contas e PDFs sintéticos de teste.

```sh
mkdir -p build
docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt ./build/caddy-raiz.crt
python3 -m venv .venv-verif && .venv-verif/bin/pip install httpx pypdf
.venv-verif/bin/python scripts/verificar_implantacao.py --url https://localhost:8443 --ca ./build/caddy-raiz.crt \
    --admin-email admin@exemplo.local --admin-senha-arquivo ./segredos/admin_senha.txt
```

O script confere:

- prontidão dos componentes e cabeçalhos de segurança;
- união pelo núcleo, com a ordem conferida pelo pypdf;
- integridade dos originais;
- os quatro cenários de verificação de tarjas;
- isolamento entre equipes;
- compartilhar, ler e revogar, duas vezes;
- erro legível para arquivo inválido;
- troca obrigatória da senha provisória;
- cadeia de auditoria.

O relatório fica em `relatorios/testes/verificacao-implantacao-*.json`.

Para conferir também as funções das etapas 1 a 3, rode o verificador complementar (precisa também de `cryptography`): ele cria uma conta de teste e confere a exportação para Word, um certificado de teste descartável, a assinatura digital e a visual, uma automação com tarja, um lote, um comentário, o painel de uso, a conversão do Office e dos demais formatos (inclusive os de 97-2003 e que nada é buscado fora do arquivo), a recusa e o aceite de riscos de macro e de JavaScript, os desenhos na página, as exportações, as divisões, o layout de páginas, os formulários, os anexos, a numeração Bates e o cabeçalho e rodapé. Com `--registros`, na máquina do Docker, confere também que nomes de arquivos, campos e anexos não aparecem nos registros dos contêineres.

```sh
.venv-verif/bin/pip install cryptography
.venv-verif/bin/python scripts/verificar_funcoes.py --url https://localhost:8443 --ca ./build/caddy-raiz.crt \
    --admin-email admin@exemplo.local --admin-senha-arquivo ./segredos/admin_senha.txt --registros
```

São 119 checagens com a página da web desligada (o padrão). Com ela ligada e `--pagina-publica` (seção 4.8.1), são 120. Sem `--registros` é uma a menos; com `--testar-email`, uma a mais. O relatório fica em `relatorios/testes/verificacao-funcoes-*.json`.

Por fim, confira o isolamento entre os contêineres (portas, privilégios, limites, chaveiro só leitura, sem internet, núcleo sem acesso ao banco). Rode na própria máquina do Docker. Com `--recriar`, todos os contêineres são recriados para provar que os dados permanecem, o que deixa o serviço fora do ar por alguns segundos:

```sh
.venv-verif/bin/python scripts/verificar_isolamento.py --url https://localhost:8443 --ca ./build/caddy-raiz.crt \
    --admin-email admin@exemplo.local --admin-senha-arquivo ./segredos/admin_senha.txt --recriar
```

Para ver como a máquina se comporta com muitos arquivos de 90 MB e logins ao mesmo tempo, use `scripts/verificar_carga.py` com os mesmos parâmetros (sem `--recriar`). Rode só numa instalação de teste: ela fica ocupada por alguns minutos, e o script cria uma conta e arquivos grandes.

## 4. Operação

| Tarefa | Comando |
|---|---|
| Logs | `docker compose logs -f plataforma trabalhador` (sem nomes de arquivos nem conteúdo) |
| Parar / subir | `docker compose stop` / `docker compose up -d` |
| Atualizar | Ajuste `upstream.lock` (depois de testar), `./scripts/obter-upstream.sh`, `docker compose up -d --build` |
| Abertura rápida, preto e branco ou espanhol no OCR não aparecem na tela | **Instalação feita até 2026-12-27:** esses programas entraram depois nas imagens da plataforma e do núcleo, que têm a mesma etiqueta. Compile de novo com `docker compose build nucleo plataforma` e suba com `docker compose up -d`. A opção que depende de um programa que falta não aparece |
| Mais capacidade | Aumente `AUTOSPDF_TRABALHADORES` ou rode `docker compose up -d --scale trabalhador=2` |
| Limites de uso | `AUTOSPDF_MAX_TRABALHOS_ABERTOS` (trabalhos por pessoa, 300) e `AUTOSPDF_MAX_ENTRADAS_MB` (soma dos arquivos de um trabalho, 300). Ao aumentar o segundo, aumente também a memória do trabalhador e do núcleo (seção “Arquivos acima de 100 MB”). `AUTOSPDF_MEMORIA_DOCUMENTOS_MB` (400) é quanto de documento a plataforma mantém na memória ao mesmo tempo: ao aumentar esse valor ou `AUTOSPDF_MAX_UPLOAD_MB`, aumente também `AUTOSPDF_MEMORIA_PLATAFORMA`. `AUTOSPDF_DISCO_TEMPORARIO_MB` (4096) limita os envios em andamento e as cópias temporárias, que ficam cifrados no volume `dados`. Sem lugar, o pedido espera alguns segundos e depois responde "O servidor está ocupado com outros arquivos". Os demais estão em [`arquitetura.md`](arquitetura.md), seção 5 |
| Memória do núcleo | O `/tmp` do núcleo é memória e conta em `AUTOSPDF_MEMORIA_NUCLEO` (3g). Deixe `AUTOSPDF_TMP_NUCLEO` pelo menos 1,5 GB abaixo dele. Com 3 GB, ele recebe até cerca de 245 MB de uma vez, contando todos os arquivos do pedido. **Instalação feita até 2026-12-22:** o `.env` traz `AUTOSPDF_TMP_NUCLEO=4g`; troque por `1536m`. O OCR de arquivos grandes vai em blocos de 20 páginas e não cresce com o arquivo (ADR 77) |
| Página digitalizada que volta do OCR sem texto | O resultado do OCR diz quais são. **Instalação feita até 2026-12-22:** a borda escura do scanner escondia o texto, sem aviso (ADR 78). A correção está nas duas imagens, com a mesma etiqueta: compile de novo com `docker compose build nucleo plataforma` e suba com `docker compose up -d`. Para conferir: `docker compose exec nucleo cat /usr/local/bin/ocrmypdf-autospdf` mostra `sauvola`. **OCR feito antes disso pode ter perdido texto, e o arquivo não se corrige sozinho.** Refaça a partir do original, sem OCR: em Detalhes → Versões, baixe a versão anterior ao OCR, use "Enviar nova versão" com ela e rode o OCR no modo padrão. Rodar de novo no arquivo já lido só recupera as páginas que ficaram vazias, porque as que já têm algum texto são puladas. Sem o original, use "Refazer tudo (rasteriza)", que transforma todas as páginas em imagem |
| Comandos agendados (cron) | Entre na pasta do projeto antes: `cd /srv/autospdf && docker compose …`. Os caminhos de `COMPOSE_FILE` no `.env` são relativos à pasta de onde o comando roda, e só `--project-directory` não basta |
| "Pool overlaps" ao subir | A sub-rede que você fixou já é usada por outra rede do Docker, que por padrão ocupa de 172.17 a 172.31. Escolha uma faixa fora dela |
| Backup | `docker compose exec plataforma autospdf backup --destino /backups/copia-AAAAMMDD` (ver seção 4.1) |
| Restaurar | `docker compose exec plataforma autospdf restaurar --origem /backups/copia-AAAAMMDD` numa instalação vazia (seção 4.1) |
| Exportar auditoria | `GET /api/v1/auditoria/exportar?formato=jsonl` ou `csv` (administrador), com `hash` e `hash_anterior` para conferência externa. Para conferir os hashes, use `jsonl`: no `csv`, textos que uma planilha leria como fórmula começam com um apóstrofo |
| Manutenção agora | `docker compose exec trabalhador autospdf manutencao` (o trabalhador já roda sozinho a cada 6 horas; ver seção 4.6) |

### 4.1 Backup e restauração

- **O que entra:** o banco inteiro (menos as sessões e outros registros de vida curta, como logins em andamento), copiado num instantâneo consistente, mais os objetos ainda cifrados, lidos de onde estiverem (volume `dados` ou S3, seção 4.10). Um `manifesto.json` traz o SHA-256 de cada arquivo.
- **O que não entra:** o **chaveiro**. Sem ele a cópia é ilegível. Guarde-o à parte, em outro disco ou cofre: `docker compose cp plataforma:/chaves/chaves.json ./chaveiro-AAAAMMDD.json`, e proteja esse arquivo.
- **Onde fica:** no volume `backups` (`AUTOSPDF_VOLUME_BACKUPS`). Leve as cópias para fora do servidor (`docker compose cp plataforma:/backups/... .`).
- **Restaurar:**
  1. Suba uma instalação nova, com o **mesmo chaveiro** no volume `chaves`.
  2. Copie a cópia para o volume `backups`.
  3. Rode `autospdf restaurar --origem /backups/<cópia> --limpar-instalacao-nova`. A opção só é aceita se o banco tiver apenas o administrador inicial e nenhum documento.
  4. O comando confere o manifesto, decifra todos os objetos e verifica a cadeia de auditoria; uma cópia adulterada é recusada.
- **Testado:** `plataforma/testes/test_d_backup.py` (restauração em banco novo, chaveiro errado recusado, cópia adulterada recusada) e backup dentro do contêiner em 2026-12-18.

### 4.2 Nextcloud (opcional)

- No `.env`, defina `AUTOSPDF_NEXTCLOUD_URL=https://nuvem.seu-escritorio` (só o administrador do servidor escolhe o endereço). `AUTOSPDF_NEXTCLOUD_EXPORTAR=false` desliga o envio de arquivos ao Nextcloud e mantém só a importação.
- Cada usuário conecta a própria conta na interface (Conta → Nextcloud) com uma **senha de aplicativo** criada no Nextcloud (Configurações pessoais → Segurança). A senha fica selada no chaveiro; desconectar a apaga.
- Exportar exige confirmação a cada envio: a cópia passa a seguir as permissões do Nextcloud, não as da plataforma.
- **Validado** contra um servidor WebDAV simulado com o contrato do Nextcloud (`test_c_nextcloud_auditoria.py`) e contra um Nextcloud 31 real de teste, novo e vazio, com TLS verificado (`test_c_nextcloud_real.py`). Para repetir: `python scripts/nextcloud_teste.py subir`, rode o teste e depois `python scripts/nextcloud_teste.py descer` (só cria e remove recursos com o prefixo `autospdf-teste-nc`). A instância do escritório não foi usada.

### 4.3 Certificados e assinatura digital

- Cada usuário cadastra o próprio certificado PKCS#12 (`.p12`/`.pfx`, tipo A1) em Conta → Certificados. A senha confere o arquivo e é descartada; o arquivo fica selado no chaveiro.
- Cada assinatura pede a senha de novo. Cinco senhas erradas seguidas bloqueiam o certificado por 15 minutos. Assistentes de IA (MCP) não podem assinar.
- O resultado é conferido pelo validador do núcleo antes de ser salvo. A plataforma **não afirma validade jurídica**. A ferramenta Validar assinaturas confere se o certificado é da ICP-Brasil (seção 4.3.8); para um resultado oficial, use o [VALIDAR](https://validar.iti.gov.br), do ITI.
- Certificado A3: o token precisa estar ligado ao **servidor** (seção 4.3.6). O token ligado ao computador de cada pessoa não é alcançado pela plataforma.
- **Pedidos de assinatura:** o dono do arquivo escolhe até 10 pessoas da plataforma e a ordem (detalhes do arquivo → seção Pedidos de assinatura → Pedir assinaturas). Cada uma vê o pedido em Atividade → Assinaturas e assina com o próprio certificado, na sua vez. Ninguém é avisado por e-mail. Recusar encerra o pedido; o dono pode cancelar.

### 4.3.1 Carimbo de tempo (opcional)

- No `.env`, `AUTOSPDF_TSA_URL=` com o endereço RFC 3161 de uma autoridade de tempo. Vazio (padrão) deixa a operação “Carimbo de tempo” desligada.
- Quem pede o carimbo é o serviço `nucleo`, que **não tem saída para a internet**. Use uma autoridade dentro da rede do escritório ou libere a saída do núcleo só para ela. Só o resumo (hash) do documento vai para a autoridade, nunca o documento.
- A plataforma confere cada carimbo à parte (resumo coberto, `messageDigest` e assinatura da autoridade) e descarta o resultado se algo não conferir. Isso não avalia se a autoridade é confiável e não é validação jurídica nem ICP-Brasil.
- **Validado só com autoridade simulada** (`test_y_carimbo.py`). Depois de configurar a real, carimbe um PDF sintético e confira em Atividade.

### 4.3.2 Papéis no compartilhamento

Ao compartilhar com uma pessoa ou equipe, o dono escolhe o papel: **leitor** (lê e baixa), **comentarista** (padrão; também comenta) ou **editor** (também cria versões novas; nunca apaga as anteriores). Vale o papel mais amplo quando a pessoa recebe o arquivo por mais de um caminho. Link externo é sempre leitura. Compartilhar, renomear, mover, excluir e pedir assinaturas continuam só do dono.

### 4.3.3 Envio pelo celular

- Na barra da lista de arquivos, o botão **Enviar do celular** (ícone de celular) abre um QR Code para a pasta aberta (ou “/Do celular”). O celular lê o código e abre uma página só de envio: tira fotos (viram um PDF) ou escolhe PDFs. Nada é listado nem lido pelo celular.
- O QR Code leva a `AUTOSPDF_URL_PUBLICA`. **Esse endereço precisa abrir no celular**, em geral pela rede Wi-Fi do escritório, com um certificado que o celular aceite. Com `AUTOSPDF_TLS=internal`, o celular não confia na CA interna do Caddy: use um certificado próprio do escritório ou instale a CA nos aparelhos.
- O envio vale 15 minutos (até 60), 30 envios de até 30 fotos, e cada pessoa tem até 3 abertos. Encerrar na tela invalida o código na hora.
- **Assinatura feita no celular:** nas ferramentas que pedem a imagem da assinatura, a aba “Pelo celular” mostra um QR Code do mesmo tipo, que depende do mesmo endereço. A pessoa desenha com o dedo ou fotografa o papel, e a imagem aparece no computador, que ainda precisa executar a ferramenta. Vale 10 minutos e uma imagem.

### 4.3.4 Políticas obrigatórias

Em Administração → **Políticas**, só a administração liga regras que valem para todas as contas:

- **Na entrada** (tela, API, conversões, celular, Nextcloud, Google Drive e Microsoft): recusar PDF com JavaScript; verificar tarjas de todo arquivo que entra (a verificação vai para a fila em nome de quem enviou; não altera o arquivo).
- **Na saída externa** (links públicos e envios ao Nextcloud, ao Google Drive e ao OneDrive): só deixar sair versão verificada “sem indícios”; aplicar marca d'água na cópia que sai (`{data}` vira a data do dia). PDF assinado sai sem marca, para não invalidar a assinatura, e a auditoria registra.

Toda alteração fica na auditoria com o valor anterior e o novo. Downloads de quem já tem acesso não mudam. Todas começam desligadas.

### 4.3.5 Editor de texto do PDF

- No visualizador, o botão **Editar texto desta página** (ícone de texto) lê os parágrafos da página aberta; a ferramenta “Editar texto do PDF” lê até 50 páginas de uma vez. A leitura roda no PdfCraft do serviço `verificador`, sem rede, e o texto lido fica num relatório cifrado (o histórico mostra só contagens).
- Clique num parágrafo para mudar texto, fonte, negrito, itálico, sublinhado, tamanho, cor, alinhamento, posição (ou arrastar) e largura, ou para apagá-lo. Nada é gravado até **Aplicar alterações**; o resultado é uma versão nova e o original continua preservado.
- O texto editado é redesenhado com Helvetica, Times ou Courier, não com a fonte embutida original. Caracteres sem fonte disponível (emojis, por exemplo) fazem o pedido falhar sem gravar nada.
- Texto de OCR e parágrafos desenhados como recorte não são editáveis; para PDF digitalizado, use a revisão de OCR. PDF assinado exige confirmação explícita, porque a assinatura deixa de valer na versão nova.
- Se um parágrafo editado encostar em outro texto, o resultado avisa a página para conferência no visualizador. A leitura vale só para a versão lida e expira com os demais relatórios (seção 4.6).

### 4.3.6 Token A3 no servidor (opcional)

Com o token no USB do servidor, as pessoas autorizadas assinam pelo navegador, de qualquer computador, sem instalar nada nem digitar o PIN. Só o serviço `assinador` abre o token; ele recebe o resumo do que vai ser assinado, nunca o documento.

**Antes de ligar, decida com o titular do certificado.** O PIN fica num arquivo do servidor, e quem administra o servidor consegue lê-lo. Quem o titular autorizar assina **em nome dele**. Confira as regras da autoridade certificadora e a orientação jurídica do escritório sobre a guarda do PIN e o uso por outras pessoas. A plataforma não afirma validade jurídica nem conformidade com a ICP-Brasil.

**1. No servidor (Ubuntu ou Debian), o leitor de cartões:**

```sh
sudo apt install pcscd libccid
sudo systemctl enable --now pcscd.socket
```

**2. A pasta com as bibliotecas.** Copie para `/opt/autospdf-token` a biblioteca PKCS#11 do fabricante do token (no SafeSign, `libaetpkss.so`), que é proprietária e não vem na imagem, e a `libpcsclite` do próprio servidor:

```sh
sudo mkdir -p /opt/autospdf-token
sudo cp -L <biblioteca do fabricante> /opt/autospdf-token/libaetpkss.so
sudo cp -L /usr/lib/x86_64-linux-gnu/libpcsclite*.so.1 /opt/autospdf-token/
```

A biblioteca precisa ser para Linux x86-64 e funcionar com o OpenSSL 3; as antigas, que pedem o OpenSSL 1.0, não carregam. Repita a cópia da `libpcsclite` quando o servidor mudar de versão do sistema.

**3. A permissão do usuário do contêiner.** O serviço roda como o usuário 10001, e o polkit do servidor só deixa usar o token quem ele conhece:

```sh
sudo useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin autospdf-token
sudo tee /etc/polkit-1/rules.d/50-autospdf-token.rules >/dev/null <<'FIM'
polkit.addRule(function(action, subject) {
  if ((action.id == "org.debian.pcsc-lite.access_pcsc" || action.id == "org.debian.pcsc-lite.access_card") &&
      subject.user == "autospdf-token") { return polkit.Result.YES; }
});
FIM
```

O `useradd` avisa que o número passa do limite dos usuários de sistema; pode ignorar.

**4. Os segredos e o diagnóstico.** `./scripts/gerar-segredos.sh` cria `segredos/assinador_token.txt` e um `segredos/token_pin.txt` vazio (vazio, o serviço não tenta nada). Confira a instalação **antes** de gravar o PIN:

```sh
docker compose -f compose.yaml -f compose.token.yaml run --rm assinador assinador --diagnostico
```

O diagnóstico não usa o PIN e não mostra titular nem número de série. Ele para na primeira falha; com tudo certo e o PIN ainda por gravar, a única falha é "O arquivo do PIN do token está vazio".

| Mensagem | O que fazer |
|---|---|
| o pcscd não atende `[0x8010001D]` | Passo 1; confira se `/run/pcscd/pcscd.comm` existe no servidor |
| o pcscd do servidor é de outra versão `[0x8010001E]` | Falta a `libpcsclite` do servidor na pasta (passo 2) |
| o polkit do servidor recusou o usuário 10001 `[0x8010006A]` | Passo 3 |
| o pcscd responde, mas não vê leitora nem token | USB, `libccid` ou token fora da porta |
| a biblioteca do fabricante não carregou | Nome do arquivo (`AUTOSPDF_TOKEN_BIBLIOTECA_NOME`) ou a dependência citada na mensagem |
| a pasta de estado do assinador não aceita gravação | O volume `token_estado` precisa ser do usuário 10001 |

**5. O PIN.** Grave-o pelo terminal do servidor, sem deixá-lo no histórico, e suba (no `bash`):

```sh
read -rsp 'PIN do token: ' P && printf %s "$P" > segredos/token_pin.txt; unset P
docker compose -f compose.yaml -f compose.token.yaml up -d
```

**6. Na plataforma.** Administração → **Token A3** mostra a situação e os certificados. Cadastre o que tem chave, com a conta do **titular**. O cadastro só vale depois que o titular entra com a conta dele, compara os dados em Conta → Certificados e **confirma**. Depois, só ele autoriza e revoga pessoas, na mesma tela. Quem está autorizado usa a ferramenta **Assinar com o token do servidor**; a ferramenta não existe para chaves de API, MCP nem automações. Cada uso fica na auditoria com quem pediu e em nome de quem.

Quando quem cadastra é o próprio titular, ou quando o certificado já foi de outra conta, a tela não basta: Administração → Token A3 mostra o comando, e quem opera o servidor confere com o titular e o executa:

```sh
docker compose exec plataforma autospdf confirmar-token --certificado <impressão SHA-256> --titular '<e-mail da conta>'
```

**Ao atualizar de uma versão anterior:** os certificados já cadastrados voltam a ficar pendentes, e ninguém assina com o token até a confirmação. As autorizações dadas pelo titular continuam e voltam a valer com ela.

**No dia a dia:**

- **Token retirado:** o serviço percebe, avisa "Token ausente" e reabre sozinho quando o token volta. Depois de reiniciar o servidor, a primeira abertura pode demorar mais de um minuto em alguns tokens.
- **PIN recusado:** o serviço tenta **uma vez só** e não repete, nem depois de reiniciado, até o arquivo do PIN mudar. Corrija o arquivo e recrie o serviço (`docker compose ... up -d --force-recreate assinador`).
- **Contador do PIN baixo** (alguém errou o PIN, aqui ou em outro computador): o serviço não tenta. Confira o PIN e, em Administração → Token A3, libere uma única tentativa. Na última tentativa ele nunca tenta: use o programa do fabricante.
- **Um programa por vez:** não deixe outro serviço usando o mesmo token no servidor ao mesmo tempo. Se outro serviço já depende dele, há dois caminhos: escolher qual dos dois fica com o token ou, se esse serviço oferecer um módulo PKCS#11 que encaminhe os pedidos a ele, usar esse módulo no lugar da biblioteca do fabricante (`AUTOSPDF_TOKEN_BIBLIOTECA_NOME`). O segundo caminho já abriu um token físico e leu os certificados numa instalação em Linux; a assinatura por ele ainda não foi testada.
- **Dois tokens ligados:** informe a série do que vale em `AUTOSPDF_TOKEN_SERIE`.
- **Vários servidores (seção 4.11):** ainda não funciona junto. A fila é comum, e o servidor sem o token recusaria a assinatura que pegasse. Use o token numa instalação de um servidor só.

**O que foi validado:** token simulado, SoftHSM2 (biblioteca PKCS#11 real, sem hardware) na imagem Linux da plataforma, o `pcscd` e o polkit de verdade em contêineres, sem leitora, e uma assinatura com um token físico no Windows, direto pelo código do assinador. **Falta** a assinatura com o token no USB de um servidor Linux: faça a primeira numa instância de homologação, com um PDF sintético.

### 4.3.7 Arquivos com macro e JavaScript do PDF

Os dois são recusados por padrão. Quem usa pode liberar **um arquivo de cada vez**, na interface: a tela mostra os riscos, a pessoa marca que os aceita, e a declaração fica na auditoria ("Risco aceito", com a versão do texto). Chaves de API, MCP, lotes e automações não podem liberar.

- **Office com macro:** a macro nunca é executada; o arquivo é só convertido em PDF.
- **JavaScript do PDF** (ferramenta "Executar JavaScript"): roda no verificador, sem rede, e só pode mudar os campos do formulário.

Para proibir em toda a instalação, no `.env`: `AUTOSPDF_PERMITIR_MACRO_OFFICE=false` ou `AUTOSPDF_PERMITIR_JAVASCRIPT_PDF=false`, e `docker compose up -d`. O que já estiver na fila também deixa de rodar.

### 4.3.8 Conferência ICP-Brasil

A ferramenta **Validar assinaturas** confere a integridade, a cadeia até uma raiz ICP-Brasil, o tipo do certificado, o titular, a data, a revogação e a política de assinatura. Cada item sai como confirmado, reprovado ou não conferido, com o motivo. É uma conferência técnica: não conclui pela validade jurídica nem substitui o [VALIDAR](https://validar.iti.gov.br), do ITI.

**Antes de usar, instale as raízes.** Nenhuma vem com o AutosPDF. Sem elas, o resultado é "não foi possível confirmar".

1. Na [página do ITI](https://www.gov.br/iti/pt-br/assuntos/repositorio/certificados-das-acs-da-icp-brasil-arquivo-unico-compactado), baixe um pacote e o resumo SHA-512 dele:

   | Pacote | Arquivo | Resumo |
   |---|---|---|
   | Completo, com as vencidas (confere também assinaturas antigas) | `ACcompactadox.zip` (cerca de 630 KB) | `hashsha512x.txt` |
   | Só as vigentes | `ACcompactado.zip` (cerca de 360 KB) | `hashsha512.txt` |

2. Em **Administração → ICP-Brasil**, envie o pacote e cole o SHA-512 publicado. Se não conferir, o pacote é recusado.
3. A tela mostra o que mudaria. Compare a impressão digital de cada raiz nova com a do [repositório da AC Raiz](https://www.gov.br/iti/pt-br/assuntos/repositorio/repositorio-ac-raiz), marque as que aceita e confirme. As v3, v8 e v9 foram revogadas e não podem ser aceitas. Três raízes do pacote completo ficam de fora, e a tela diz por quê: a primeira e a v1, em SHA-1 e vencidas, e a v7, de um algoritmo que esta versão não conhece. Assinaturas que cheguem a elas saem como não conferidas.

Repita quando o ITI publicar uma raiz nova. Só a administração da instalação, com login, faz isso; chave de API não faz. Tudo fica na auditoria.

**gov.br (opcional):** a assinatura do gov.br não é ICP-Brasil e aparece com o próprio nome. Para conferir também a cadeia dela, envie `http://repo.iti.br/docs/Cadeia_GovBr-der.p7b` escolhendo a cadeia gov.br. Não encontramos SHA-512 publicado para esse arquivo: a tela avisa.

**Revogação.** Saber se o certificado foi revogado exige a lista de revogados (LCR) da autoridade que o emitiu. Sem ela, a tela diz "revogação não conferida". Há dois caminhos:

- **Sem internet:** baixe a LCR em outro computador e importe em Administração → ICP-Brasil. Ela vale até a data de vencimento. Só entra lista assinada por uma autoridade já conhecida.
- **Pela internet:** seção abaixo.

### 4.3.9 Internet da conferência ICP-Brasil (opcional)

Desligada por padrão. Quem acessa a internet é um contêiner separado, o `icp`, sem banco, arquivos nem os segredos dos outros serviços.

1. Numa instalação que já existia, crie o segredo que falta: `./scripts/gerar-segredos.sh` (os existentes são mantidos).
2. Suba com a sobreposição, junto das que você já usa:

   ```sh
   docker compose -f compose.yaml -f compose.icp-brasil.yaml up -d
   ```

3. Em Administração → ICP-Brasil, ligue a busca. Subir o serviço não basta. Para desligar, desligue na tela ou suba sem a sobreposição, com `--remove-orphans`.

**No firewall**, o serviço `icp` só precisa de DNS e das portas 80 e 443 para estes endereços (muitas autoridades publicam a LCR só em `http`; por isso a assinatura da lista é sempre conferida). Bloqueie ali também as redes internas, como segunda barreira.

| Autoridade | Endereços |
|---|---|
| AC Raiz (ITI) | `acraiz.icpbrasil.gov.br` |
| Certisign | `icp-brasil.certisign.com.br`, `icp-brasil.outralcr.com.br` |
| Soluti | `ccd.acsoluti.com.br`, `ccd2.acsoluti.com.br` |
| Safeweb | `repositorio.acsafeweb.com.br`, `repositorio2.acsafeweb.com.br` |
| Serpro | `repositorio.serpro.gov.br`, `certificados2.serpro.gov.br` |
| Valid | `icp-brasil.validcertificadora.com.br`, `icp-brasil2.validcertificadora.com.br` |
| Receita Federal | `www.receita.fazenda.gov.br` |
| AC-JUS | `www.acjus.jus.br`, `lcr.acjus.jus.br` |
| Serasa | `www.certificadodigital.com.br`, `lcr.certificados.com.br` |
| SyngularID | `syngularid.com.br`, `icp-brasil.syngularid.com.br` |
| Digitalsign | `www.digitalsigncertificadora.com.br` |
| AC Digital | `repositorio.acdigital.com.br`, `repositorio2.acdigital.com.br` |
| Prodesp | `lcr1.prodesp.sp.gov.br`, `lcr2.prodesp.sp.gov.br` |

São os endereços que aparecem nas autoridades em vigor do pacote do ITI de 12/2026. Os até a Receita Federal, mais `www.acjus.jus.br`, responderam em 2026-12-22; os outros não foram testados. A Caixa não tem autoridade em vigor nesse pacote. Quando faltar um endereço, o resultado diz qual: confira se é mesmo de uma autoridade credenciada e acrescente-o em `AUTOSPDF_ICP_ENDERECOS`. Preencher essa variável troca a lista inteira, então copie também os acima.

O que saber antes de ligar:

- **O que sai:** o pedido da lista de revogados. Nome, conteúdo e CPF não saem. A autoridade vê o endereço IP do servidor. Quando nenhuma LCR serve e o certificado indica consulta OCSP, a consulta leva o número de série dele.
- A lista é guardada até vencer. Um certificado revogado há poucas horas pode ainda não constar dela.
- O pacote de raízes também pode ser buscado daqui, e continua dependendo da sua confirmação.

### 4.4 Métricas (Prometheus)

Crie, com uma conta de administrador da organização principal, uma chave de API só com o escopo `metricas` (lê as métricas e nada mais) e use-a como *bearer token*. O painel pronto, com Prometheus, Grafana e alertas, está na seção 4.12:

```yaml
scrape_configs:
  - job_name: autospdf
    scheme: https
    metrics_path: /api/v1/metricas
    authorization: { type: Bearer, credentials_file: /etc/prometheus/autospdf.token }
    static_configs: [{ targets: ["pdf.seu-escritorio:443"] }]
```

As métricas trazem só contagens (trabalhos por operação e estado, durações, fila, documentos, armazenamento, contas, auditoria e negações de acesso), sem nomes de arquivos ou pessoas.

### 4.5 Primeiro acesso

Contas criadas pelo administrador recebem senha provisória. No primeiro acesso, a pessoa precisa trocá-la antes de usar qualquer outra função.

**Senha esquecida:** em Administração → Usuários, **Redefinir senha** gera outra senha provisória (mostrada uma única vez), desbloqueia a conta e encerra as sessões abertas. As chaves de API continuam valendo; para cortar tudo, desative a conta. Se quem administra perder a própria senha, use o contêiner:

```sh
docker compose exec plataforma autospdf redefinir-senha --email admin@exemplo.local
```

### 4.6 Retenção

- **Resultados guardados** (arquivos exportados, como Word e imagens, e relatórios, como comparação, propriedades e JavaScript) ficam disponíveis por `AUTOSPDF_RETENCAO_RESULTADOS_DIAS` dias (padrão 30; `0` guarda sempre). Depois disso, o objeto cifrado é apagado e a tela mostra que o resultado expirou. Versões de documentos nunca são apagadas pela manutenção.
- **Auditoria:** com `AUTOSPDF_RETENCAO_AUDITORIA_DIAS=0` (padrão), a trilha inteira fica guardada. Com um número maior, a manutenção remove só os registros mais antigos que esse prazo **e** que já saíram inteiros numa exportação concluída (`GET /api/v1/auditoria/exportar`). Antes de remover, ela confere a cadeia; se algo foi alterado, não remove nada. Fica uma âncora com o último registro removido e o hash dele, de modo que `autospdf verificar-auditoria` continua conferindo o resto.
- **Para ver a situação:** `GET /api/v1/auditoria/retencao` (administrador): prazos, até onde a trilha foi exportada e a última poda.
- **Testado:** `plataforma/testes/test_t_manutencao.py`.

### 4.7 Google Drive e Microsoft OneDrive/SharePoint (opcional)

Ficam desligados até a administração cadastrar um aplicativo OAuth em cada provedor. Cada usuário conecta a própria conta na interface (Arquivos → Google Drive ou OneDrive e SharePoint) e a plataforma só vê o que essa conta vê. O endereço público (`AUTOSPDF_URL_PUBLICA`) precisa ser o mesmo que os usuários abrem, em HTTPS.

**Google Drive**

1. No Google Cloud Console, crie um projeto (de preferência dentro da organização do Google Workspace do escritório) e ative a **Google Drive API**.
2. Na tela de consentimento OAuth, escolha o público **Interno** (só contas do Workspace). Para contas de fora, o escopo `drive.readonly` é "restrito" e o Google exige verificação do aplicativo.
3. Crie uma credencial **ID do cliente OAuth**, tipo **Aplicativo da Web**, com a URI de redirecionamento autorizada `https://<endereço público>/api/v1/integracoes/google/retorno`.
4. No `.env`: `AUTOSPDF_GOOGLE_CLIENT_ID=<id>.apps.googleusercontent.com`. Grave o **segredo do cliente** em `segredos/google_client_secret.txt` (o `gerar-segredos.sh` cria o arquivo vazio; nunca o coloque no `.env`).
5. Para liberar o envio de cópias: `AUTOSPDF_GOOGLE_EXPORTAR=true`. Isso pede também o escopo `drive.file`; quem já estava conectado precisa conectar de novo.

**Microsoft (OneDrive e SharePoint)**

1. No centro de administração do Microsoft Entra, em **Registros de aplicativo**, crie um registro para contas **somente deste diretório organizacional**, com URI de redirecionamento do tipo **Web**: `https://<endereço público>/api/v1/integracoes/microsoft/retorno`.
2. Em **Permissões de API**, acrescente as permissões **delegadas** do Microsoft Graph `User.Read`, `Files.Read.All` (ou `Files.ReadWrite.All`, se o envio for liberado), `Sites.Read.All` e `offline_access`. Se a política do locatário exigir, conceda o consentimento do administrador.
3. Em **Certificados e segredos**, crie um segredo do cliente e grave o **valor** em `segredos/microsoft_client_secret.txt`. Anote a validade: quando vencer, as conexões param e a tela pede para conectar de novo depois que um segredo novo for gravado.
4. No `.env`: `AUTOSPDF_MICROSOFT_CLIENT_ID=<id do aplicativo>` e `AUTOSPDF_MICROSOFT_TENANT=<id do locatário>` (recomendado; `organizations` aceita qualquer conta corporativa). `AUTOSPDF_MICROSOFT_EXPORTAR=true` libera o envio.

**Depois de mudar o `.env` ou os segredos:** `docker compose up -d plataforma`.

- **Rede:** só o serviço `plataforma` fala com os provedores, pela rede `borda`. Num firewall de saída, libere `accounts.google.com`, `oauth2.googleapis.com` e `www.googleapis.com`; `login.microsoftonline.com`, `graph.microsoft.com` e os domínios de arquivos do Microsoft (`*.sharepoint.com`, `*.1drv.com`, `*.onedrive.com`, `*.livefilestore.com`; outros em `AUTOSPDF_MICROSOFT_DOMINIOS`).
- **O que fica guardado:** os tokens de cada usuário, selados pelo chaveiro (o backup os leva cifrados). Desconectar apaga os tokens; no Google, também pede a revogação. No Microsoft, a pessoa remove a autorização na página de aplicativos da própria conta.
- **Envio:** cria sempre um arquivo novo (nunca sobrescreve), só pelo dono do documento, com confirmação a cada vez; nunca pelo MCP.
- **Registros:** o proxy não grava query strings (onde vão o código e o estado do OAuth) e a plataforma não registra as URLs que chama.
- **Validado só contra simulações locais** dos contratos públicos (`plataforma/testes/test_w_nuvens.py`); falta validar com os aplicativos reais do escritório. Limites em [`lacunas.md`](lacunas.md), seção 5.

### 4.8 Assistente de IA (opcional)

Desligado numa instalação nova. Quando ligado, aparece em Detalhes do arquivo → **Assistente de IA** e no botão de brilho da barra do visualizador, com quatro modos:

- **Perguntar** e **Resumir:** a resposta cita página e trecho; o servidor procura cada trecho no texto da página e marca o que não encontrou ("Não encontrado no texto").
- **Pedir uma ação:** o assistente monta passos com as operações do AutosPDF a partir do pedido, **sem ver o arquivo**. Nada acontece antes de a pessoa conferir os passos e clicar em Executar. A proposta vale 30 minutos e uma vez só; em PDF assinado, pede a mesma ciência das outras ferramentas.
- **Nome e pasta:** sugere um nome e uma das pastas da pessoa; só muda algo se ela aplicar.

O assistente não guarda conversas. A auditoria registra só metadados: documento, provedor, quantidade de caracteres e citações conferidas. O texto vai ao modelo delimitado como dado; instruções escritas dentro do PDF não autorizam nada.

**Modelo na rede do escritório (recomendado para documentos sigilosos)**

1. Instale um servidor de modelo com API compatível com a da OpenAI (`/v1/chat/completions`), por exemplo Ollama, llama.cpp ou vLLM, numa máquina da rede interna. Prefira um modelo que aceite saída em JSON com esquema (`response_format`).
2. No `.env`:
   - `AUTOSPDF_IA_PROVEDOR=local`;
   - `AUTOSPDF_IA_URL=http://<máquina>:<porta>/v1`;
   - `AUTOSPDF_IA_MODELO=<nome do modelo instalado>`.
3. Se o servidor de modelo exigir chave, grave-a em `segredos/ia_chave.txt`.
4. O endereço precisa resolver para IP privado ou de loopback. Um endereço público é recusado, para o texto não sair por engano. Redirecionamentos não são seguidos e o proxy do sistema é ignorado.

**Anthropic (fora do escritório)**

1. A administração decide se pode haver envio externo e cria uma chave de API na conta da Anthropic do escritório.
2. Grave a chave em `segredos/ia_chave.txt`, nunca no `.env`.
3. No `.env`:
   - `AUTOSPDF_IA_PROVEDOR=anthropic`;
   - `AUTOSPDF_IA_ENVIO_EXTERNO=true`;
   - `AUTOSPDF_IA_MODELO` vazio, que usa `claude-opus-5-5`.
4. Cada pedido pede a confirmação de quem usa antes de sair do servidor. A tela informa o que vai junto: o texto das páginas escolhidas, ou só o pedido, no caso das ações.
5. A plataforma liga o recurso de *fallback* do lado do servidor da Anthropic (beta `server-side-fallback-2026-07-01`). Se o modelo principal recusar o pedido, a própria Anthropic tenta outro modelo dela, e o texto não sai para outro fornecedor. Uma recusa que persistir aparece como "O modelo recusou o pedido".
6. Num firewall de saída, libere `api.anthropic.com` só para o serviço `plataforma`.

**Limites** (variáveis no `.env.example`):

- `AUTOSPDF_IA_MAX_CARACTERES` (padrão 60.000): acima disso, a tela pede um intervalo de páginas e sugere intervalos que cabem; nada é cortado em silêncio;
- `AUTOSPDF_IA_TIMEOUT_S` (padrão 180 s, para a resposta começar e, depois, para ela terminar);
- `AUTOSPDF_IA_MAX_RESPOSTA_BYTES` (padrão 1 MiB; de 64 KiB a 16 MiB): uma resposta maior é interrompida e descartada, e quem pediu recebe um aviso. O pedido vai sem compressão, e uma resposta comprimida é recusada. Um servidor local que comprima sempre precisa ter isso desligado;
- `AUTOSPDF_IA_SIMULTANEAS` (padrão 2 no servidor, e uma por pessoa de cada vez).

PDF digitalizado sem texto precisa passar antes pelo OCR.

**Depois de mudar o `.env` ou a chave:** `docker compose up -d plataforma`. Instalações anteriores precisam rodar `./scripts/gerar-segredos.sh` antes, para criar o `segredos/ia_chave.txt` vazio; os segredos existentes são mantidos.

**Validado só contra modelos simulados** (`plataforma/testes/test_x_ia.py`). Falta conferir com o modelo real do escritório e com a chave real. Limites em [`lacunas.md`](lacunas.md).

### 4.8.1 Página da web para PDF (opcional)

Desligada por padrão, porque faz o servidor abrir endereços escolhidos por quem usa. Quem os abre é um contêiner separado, o `coletor`: ele não tem banco, arquivos nem os segredos dos outros serviços, e recusa qualquer endereço que não seja público.

1. Numa instalação que já existia, crie o segredo que falta: `./scripts/gerar-segredos.sh` (os existentes são mantidos).
2. Suba com a sobreposição, junto das que você já usa:

   ```sh
   docker compose -f compose.yaml -f compose.pagina-web.yaml up -d
   ```

3. Em Meus arquivos aparece o botão **Página da web em PDF**. Para desligar, suba de novo sem a sobreposição, com `--remove-orphans`.

O que saber antes de ligar:

- O `coletor` é o único serviço que abre os endereços digitados. No firewall do servidor, a saída dele só precisa de DNS e das portas 80 e 443; bloqueie ali também as redes internas, como segunda barreira.
- O site visitado vê o endereço IP do servidor.
- A página é montada sem executar JavaScript e sem login. Páginas que dependem disso saem incompletas, e a tela avisa.
- A auditoria guarda só o nome do site, não o endereço completo.

Para conferir, rode `scripts/verificar_funcoes.py` (seção 3) com a sobreposição ligada: ele tenta alcançar os outros contêineres, a própria máquina e o endereço de metadados das nuvens, e todos precisam ser recusados. Com `--pagina-publica https://example.com/`, converte também uma página de verdade, saindo para a internet.

### 4.8.2 Notificações por e-mail (opcional)

Desligadas por padrão. A plataforma avisa por e-mail quando chega a vez de alguém assinar, quando um arquivo é compartilhado ou comentado, quando a automação de uma pasta não roda ou falha, quando um trabalho demorado termina e quando um certificado está para vencer.

1. Numa instalação que já existia, crie os arquivos que faltam: `./scripts/gerar-segredos.sh` (os existentes são mantidos).
2. Preencha no `.env`:

   ```sh
   AUTOSPDF_SMTP_SERVIDOR=smtp.seudominio.com.br
   AUTOSPDF_SMTP_REMETENTE="AutosPDF <avisos@seudominio.com.br>"
   AUTOSPDF_SMTP_USUARIO=avisos@seudominio.com.br
   ```

   Grave a senha em `segredos/smtp_senha.txt`, nunca no `.env`. O padrão é STARTTLS na porta 587. Se o provedor pedir a porta 465, acrescente `AUTOSPDF_SMTP_SEGURANCA=tls`.
3. Suba com a sobreposição, junto das que você já usa:

   ```sh
   docker compose -f compose.yaml -f compose.email.yaml up -d
   ```

4. Em Administração → Configurações, clique em **Enviar e-mail de teste**. Ele vai para o endereço da sua conta. Se falhar, a tela diz o motivo: conexão, certificado, senha, remetente ou destinatário.

O que saber antes de ligar:

- **O que sai do servidor:** o nome e o e-mail de quem recebe, o tipo do aviso e o endereço da plataforma. Nome de arquivo, de pasta, de cliente e de quem fez a ação não vão no e-mail.
- Muitos provedores não aceitam a senha normal da conta: crie uma senha de aplicativo. Use uma conta só para isso e confira o SPF e o DKIM do domínio, para as mensagens não caírem no spam.
- Os avisos de alguns minutos vão juntos, em no máximo um e-mail a cada 10 minutos por pessoa. Cada pessoa escolhe o que recebe em Conta → Notificações.
- Servidor de e-mail da própria rede, com certificado próprio: grave o certificado da autoridade em `segredos/smtp_ca.pem` (PEM). `AUTOSPDF_SMTP_SEGURANCA=nenhuma` só funciona sem usuário e senha.
- O endereço que vai no e-mail é o de `AUTOSPDF_URL_PUBLICA`: confira se ele abre no computador de quem recebe.
- Com vários servidores, use a sobreposição e os mesmos valores em todos.
- **Depois de mudar o `.env` ou a senha:** repita o passo 3 com `--force-recreate plataforma trabalhador` no fim. Para desligar, suba sem a sobreposição.

### 4.8.3 Internet da conferência de jurisprudência e leis (opcional)

A ferramenta **Verificar prompts, jurisprudência e leis** funciona sem internet: procura ordens escondidas para IA, compara as citações com tabelas oficiais que vêm no programa (súmulas e temas do STF, do STJ e do TST, incidentes e súmulas de outros tribunais, leis federais) e aponta sobras de rascunho, como campo por preencher, data que não existe e resposta de IA colada no texto. Com a internet ligada, também pergunta às fontes oficiais se a lei, o artigo, a súmula, o tema, o acórdão do STJ ou o processo existe, e mostra o que elas dizem.

Desligada por padrão. Quem acessa a internet é um contêiner separado, o `consultas`, sem banco, arquivos nem os segredos dos outros serviços.

1. Numa instalação que já existia, crie o segredo que falta: `./scripts/gerar-segredos.sh` (os existentes são mantidos).
2. Suba com a sobreposição, junto das que você já usa:

   ```sh
   docker compose -f compose.yaml -f compose.consultas-oficiais.yaml up -d
   ```

3. Em Administração → Configurações, ligue a consulta e use **Testar** nas fontes que têm o botão. Subir o serviço não basta. Para desligar, desligue na tela: dali em diante nada mais sai, e as verificações em andamento terminam só com as tabelas do programa. Outra forma é subir sem a sobreposição, com `--remove-orphans`.

**No firewall**, o serviço `consultas` só precisa de DNS e da porta 443 para estes endereços. Bloqueie ali também as redes internas, como segunda barreira.

| Fonte | Endereço | O que confere |
|---|---|---|
| Senado Federal, dados abertos | `legis.senado.leg.br` | Se a lei federal existe, a data, a ementa e se foi revogada |
| Normas.leg.br, Congresso Nacional | `normas.leg.br` | O texto do artigo citado |
| STJ, dados abertos | `dadosabertos.web.stj.jus.br` | Temas repetitivos e acórdãos com espelho publicado (os anteriores a maio de 2022 vêm num arquivo único) |
| STF, pesquisa de jurisprudência | `jurisprudencia.stf.jus.br` | Acórdãos e decisões do STF, por classe e número: relator, órgão, datas e ementa. Só com a opção dos números de processo, salvo nas ações de controle concentrado e nos paradigmas de tema |
| CNJ, atos normativos | `atos.cnj.jus.br` | Resoluções, provimentos, portarias e recomendações do CNJ, e se foram revogados |
| Banco Central | `www.bcb.gov.br` | Resoluções do CMN e do Banco Central, circulares e instruções normativas, e se foram revogadas |
| ANS | `componentes-portal.ans.gov.br` | Resoluções normativas, instruções normativas e portarias da ANS, e se foram revogadas |
| Diário Oficial da União, seção 1 | `www.in.gov.br` | Portarias de ministérios e atos de agências e conselhos federais (ANVISA, ANEEL, CVM, CONTRAN, INSS, CFM e outros), pelo número e pelo ano. Mostra a publicação, e não se o ato foi revogado. Os mais antigos não estão lá, e saem como “não conferida” |
| LexML, do Senado | `www.lexml.gov.br` | Leis, leis complementares e decretos dos estados e instruções normativas da Receita. Não tem todos: o que falta sai como “não conferida” |
| CNJ, Banco Nacional de Precedentes (Pangea) | `pangeabnp.pdpj.jus.br` | Súmulas e temas do STF, temas do TST e da TNU, IRDR, IAC e súmulas que cada tribunal mandou ao banco, e as ações de controle concentrado do STF que estão nele |
| TJDFT | `jurisdf.tjdft.jus.br` | Processo, pelo número |
| TJPR | `portal.tjpr.jus.br` | Processo, pelo número |
| TJSP: sentenças do 1º grau e o eproc, este com decisões dos dois graus | `esaj.tjsp.jus.br`, `eproc1g.tjsp.jus.br` | Processo, pelo número |
| TST | `jurisprudencia-backend.tst.jus.br` | Acórdãos e decisões do processo, pelo número, sem a cota do Falcão |
| Falcão: TST, CSJT e os 24 TRTs | `jurisprudencia.jt.jus.br` | Acórdãos do processo, pelo número. Umas 20 consultas por dia |
| STM | `jurisprudencia.stm.jus.br` | Processo, pelo número |
| CJF, pesquisa unificada: TRF1 e as turmas recursais dele | `jurisprudencia.cjf.jus.br` | Processo, pelo número. Faltam nela processos recentes |
| TNU (perguntada junto com cada TRF) | `eproctnu.cjf.jus.br` | Processo, pelo número |
| TRF2, TRF3, TRF4, TRF5 e TRF6 | `eproc.trf2.jus.br`, `web.trf3.jus.br`, `jurisprudencia.trf4.jus.br`, `juliapesquisa.trf5.jus.br`, `eproc2g.trf6.jus.br` | Processo, pelo número |
| TJSC: eproc e a pesquisa antiga | `eprocwebcon.tjsc.jus.br`, `busca.tjsc.jus.br` | Processo, pelo número |
| TJMS: acórdãos e sentenças | `esaj.tjms.jus.br` | Processo, pelo número |
| TJAC, TJAM | `esaj.tjac.jus.br`, `consultasaj.tjam.jus.br` | Processo, pelo número |
| TJAP | `jurisprudencia.tjap.jus.br` | Processo, pelo número |
| TJMSP | `api-jurisprudencia.tjmsp.jus.br` | Processo, pelo número |
| TJBA, TJES, TJPA | `jurisprudenciaws.tjba.jus.br`, `sistemas.tjes.jus.br`, `jurisprudencia.tjpa.jus.br` | Processo, pelo número |
| TJPB | `pje-jurisprudencia.tjpb.jus.br` | Se o processo existe e a classe dele |
| TJPE, TJRO, TJRS | `www.tjpe.jus.br`, `juris-back.tjro.jus.br`, `www.tjrs.jus.br` | Processo, pelo número |
| TJRJ: só o eproc | `eproc2g.tjrj.jus.br` | Processo, pelo número |
| TJRN, TJRR, TJTO | `jurisprudencia.tjrn.jus.br`, `jurisprudencia.tjrr.jus.br`, `jurisprudencia.tjto.jus.br` | Processo, pelo número |
| CNJ, Diário de Justiça Eletrônico Nacional | `comunicaapi.pje.jus.br` | Processo, pelo número, em todos os tribunais, e a ementa do acórdão publicado ali |
| CNJ, DataJud (só com chave) | `api-publica.datajud.cnj.jus.br` | Processo, pelo número |

O que saber antes de ligar:

- **O que sai:** o número da lei, do artigo, do ato, da súmula, do tema ou do acórdão. As ações de controle concentrado e os paradigmas de tema são públicos, e o número deles vai ao STF. O documento, os nomes e os trechos não saem. Cada site vê o endereço IP do servidor.
- **Número de processo só sai quando a pessoa marca essa opção no pedido**, porque diz em que causas o escritório trabalha. Vale também para o julgado do STF citado pela classe, como um habeas corpus ou uma reclamação. O serviço não guarda esse número nem o registra.
- **O programa se identifica como programa**, com um nome genérico que não diz qual sistema ou escritório pergunta. As exceções são o TJRO e o TJMSP, que recusam programas: a eles se apresenta como um navegador. Para o TJMSP isso pede a biblioteca `httpcloak`, que vem na imagem e só o serviço de consultas carrega. O STJ pede 10 segundos entre um pedido e outro: um documento com muitos acórdãos demora.
- **Uma fonte pode recusar o seu servidor.** Há sites que bloqueiam faixas inteiras de endereços IP, e a saída por VPN costuma estar entre elas. O programa não insiste: deixa a fonte em repouso por pelo menos 15 minutos, confere com o que tem e diz no relatório quem não respondeu.
- **Tempo:** as consultas de um documento somam no máximo 10 minutos. O relatório diz quantas ficaram para depois. Verificar de novo continua de onde parou nas leis, nos temas e nos acórdãos; os processos são perguntados outra vez, porque o número deles não fica guardado.
- **O Falcão tem cota:** a Justiça do Trabalho aceita umas 20 consultas por dia de cada endereço de internet, somando o programa e quem usa o site no escritório. Passada a cota, ela diz quanto falta (costuma ser até a meia-noite), o programa espera esse tempo, e os processos seguintes são procurados só no diário do CNJ. O botão **Testar** gasta uma.
- **O TJTO e o TJRO aceitam poucas consultas seguidas:** depois delas o TJTO pede um desafio contra robôs, e o TJRO bloqueia o endereço de internet. A fonte entra em repouso.
- **O tribunal cuja pesquisa pede captcha é conferido pelo diário do CNJ.** Quando o acórdão foi publicado ali, o relatório mostra a ementa e a compara com o texto citado, já sem o nome dos envolvidos que o diário lista. O diário não tem acórdãos antigos, e o publicado pode não ser o citado: por isso, relator, órgão e datas não são comparados.
- **Cinco sites e uma API pedem, no robots.txt, que programas não os consultem:** STM, TST, TJPE, TJRS, o Diário Oficial da União e a API da pesquisa do CJF. O programa consulta assim mesmo, por decisão de quem mantém o projeto (28/12/2026), um processo de cada vez, só com a opção marcada no pedido ou no botão **Testar**. O CJF autoriza a reutilização dos mesmos dados na página “Dados abertos”. Para não consultar algum deles, tire o tribunal de `PROPRIAS`, em `consultas/pesquisas.py` (o processo passa a ser procurado só no diário do CNJ), ou os órgãos de `NO_DIARIO`, em `consultas/atos.py`.
- **Ficam de fora** as pesquisas que pedem prova de que há uma pessoa ou que não respondem. O processo desses tribunais ainda é procurado no diário do CNJ, e o relatório traz o endereço da pesquisa, para a pessoa conferir:

  | Por quê | Tribunais e fontes (conferido em 28/12/2026) |
  |---|---|
  | Pede captcha a cada busca | TSE e TREs (hCaptcha); 2º grau do TJSP no e-SAJ, TJAL e TJRJ fora do eproc (reCAPTCHA); TJGO, TJMA e TJSE (Turnstile); TJCE (reCAPTCHA); TJMG (números na imagem); TJMMG e TJMRS; a pesquisa do STJ (os dados abertos dele são usados) |
  | Não tem acórdão no diário do CNJ (conferido por amostra) | TSE, TREs e TJMRS: sem captcha, só o DataJud diz se o processo existe |
  | Não funciona | TJMT (em manutenção) e TJPI (dá erro quando o número existe) |
- **O Banco Nacional de Precedentes tem o que cada tribunal mandou**, e nem todos mandam tudo ou mantêm em dia. Quando a lista de um tribunal está incompleta, o relatório diz “não conferida”, e não “não encontrada”.
- **DataJud** é opcional. A chave é pública, mas os termos de uso do CNJ têm condições. Leia-os e, se o seu uso couber neles, preencha `AUTOSPDF_DATAJUD_CHAVE` no `.env`.
- O volume `consultas_dados` guarda o que já foi baixado das fontes, só dado público. Não entra no backup e pode ser apagado sem perda.

### 4.9 Login único (OIDC ou SAML) e provisionamento SCIM (opcional)

Desligados numa instalação nova. O provedor de identidade do escritório (Entra ID, Google Workspace, Keycloak, Authentik, Okta...) só confirma quem é a pessoa. Contas, papéis e equipes continuam definidos em Administração. Decisões em [`arquitetura.md`](arquitetura.md), ADR 58.

**OIDC (recomendado quando o provedor oferece)**

1. No provedor, crie um cliente **confidencial** com o fluxo de código (*authorization code*) e a URI de retorno `https://<endereço público>/api/v1/sso/oidc/retorno`. Escopos: `openid email profile`.
2. No `.env`:
   - `AUTOSPDF_OIDC_EMISSOR=<emissor>`, exatamente como o provedor o declara em `/.well-known/openid-configuration` (precisa ser `https`);
   - `AUTOSPDF_OIDC_CLIENT_ID=<id do cliente>`;
   - `AUTOSPDF_OIDC_NOME=<texto do botão>`, por exemplo `Microsoft 365 do escritório`.
3. Grave o segredo do cliente em `segredos/oidc_client_secret.txt`, nunca no `.env`.
4. Se o provedor usar certificado de uma CA própria da rede, grave essa CA (PEM) em `segredos/sso_ca.pem`. O TLS é sempre conferido.

**Provedor que não confirma o e-mail (Nextcloud, por exemplo)**

O aplicativo `oidc` do Nextcloud manda `email_verified=false` para contas criadas pela administração, e a primeira entrada é recusada com "O provedor não confirmou o seu e-mail, ou você ainda não tem conta aqui". Não desligue `AUTOSPDF_OIDC_EXIGIR_EMAIL_VERIFICADO`: no Nextcloud a pessoa pode trocar o próprio e-mail e, com isso, entrar na conta de outra. Em vez disso, cadastre a conta em Administração → Usuários e ligue-a uma vez pelo servidor:

```sh
docker compose exec plataforma autospdf vincular-login-unico --email ana@exemplo.com.br --identificador ana
```

- O identificador é o `sub` do provedor. No Nextcloud, é o nome de usuário interno da pessoa, com as mesmas maiúsculas, espaços e acentos.
- No primeiro acesso, o Nextcloud mostra uma tela dele pedindo para permitir o AutosPDF. É esperado, e ele volta a perguntar depois de um tempo.
- O comando pode ser repetido e recusa um identificador que já seja de outra conta. A ligação entra na auditoria.
- Quando alguém sair, desative a conta também no AutosPDF. Se o Nextcloud apagar a conta e criar outra com o mesmo nome de usuário, o identificador será igual.

**SAML 2.0**

1. No provedor, cadastre o AutosPDF pelos metadados de `https://<endereço público>/api/v1/sso/saml/metadados`. Se o provedor pedir os dados à mão:
   - entityID: o mesmo endereço dos metadados;
   - ACS (POST): `https://<endereço público>/api/v1/sso/saml/acs`;
   - NameID: e-mail, ou um atributo `email`.
   O provedor precisa assinar a asserção ou a resposta e não cifrar a asserção.
2. No `.env`: `AUTOSPDF_SAML_IDP_ENTIDADE=<entityID do provedor>` e `AUTOSPDF_SAML_IDP_URL=<endereço de login, binding HTTP-Redirect>`.
3. Grave o certificado de assinatura do provedor (PEM) em `segredos/saml_idp_cert.pem`.
4. **E-mail.** O SAML não informa se o provedor conferiu o e-mail. Confirme que, no provedor, a pessoa não pode mudar o próprio e-mail e só então defina `AUTOSPDF_SAML_EMAIL_CONFIAVEL=true`. Sem isso, nenhuma conta é ligada pelo e-mail no primeiro login por SAML, porque bastaria declarar o e-mail de outra pessoa para entrar na conta dela.
5. **Identificador.** Se o NameID for o e-mail, envie também um atributo que nunca muda nem é reaproveitado (matrícula, `objectidentifier`) e informe o nome dele em `AUTOSPDF_SAML_ATRIBUTO_ID`. Sem ele, quem receber no provedor o e-mail de outra pessoa entra na conta que era dela. Defina antes do primeiro login: mudar depois exige **Desfazer login único** em cada conta.
6. Para assinar os pedidos de login (recomendado; alguns provedores exigem), gere uma chave e um certificado próprios do AutosPDF e grave-os em `segredos/saml_sp_chave.pem` e `segredos/saml_sp_cert.pem`. Os metadados passam a publicar esse certificado.

**Quem pode entrar**

- Por padrão, só entram contas já cadastradas em Administração → Usuários. A primeira entrada liga a conta pelo **e-mail confirmado pelo provedor**. Depois disso, vale a identidade do provedor; se o provedor passar o mesmo e-mail a outra pessoa, ela não entra nessa conta (no SAML com NameID de e-mail, isso depende de `AUTOSPDF_SAML_ATRIBUTO_ID`).
- `AUTOSPDF_SSO_CRIAR_CONTAS=true` cria a conta no primeiro login, sempre com o papel usuário e sem senha. `AUTOSPDF_SSO_DOMINIOS=escritorio.com.br` limita os e-mails aceitos na primeira ligação.
- `AUTOSPDF_SSO_EXCLUSIVO=true`: a senha passa a valer só para contas de administração (acesso de emergência, se o provedor cair). A tela de entrada recolhe o formulário de senha.
- A senha provisória que a pessoa ainda não trocou é descartada na primeira entrada pelo login único.
- Em Administração → Usuários, a coluna **Acesso** mostra como cada conta entra, e **Desfazer login único** desliga a conta do provedor, por exemplo quando a pessoa errada foi ligada. Como outra pessoa pode ter usado a conta, isso também encerra as sessões e revoga chaves de API, tokens SCIM, links externos, nuvens ligadas e autorizações para assinar com o token A3; o certificado A3 confirmado pela tela desde a ligação volta a esperar o operador do servidor. A tela mostra o que saiu e quantos compartilhamentos internos há para conferir.

**SCIM 2.0 (o provedor cria, altera e desativa contas e equipes)**

1. No `.env`: `AUTOSPDF_SCIM=true`, depois `docker compose up -d plataforma`.
2. Em Administração → **Login único e SCIM**, gere um token. Ele é exibido uma única vez.
3. No provedor, configure o provisionamento com o endereço `https://<endereço público>/scim/v2` e o token (autenticação *Bearer*).
4. O provedor cria contas (papel usuário), altera nome, e-mail e situação, e mantém os grupos como equipes. Contas de administração ficam fora do alcance dele, e ele nunca dá o papel de administração.
5. Excluir uma conta pelo provedor a desativa, encerra as sessões e chaves de API e a tira das equipes. Os documentos ficam. Reativá-la é decisão da administração, que também é a única a reativar uma conta que ela mesma desativou (o provedor recebe o erro 409). Excluir um grupo esvazia a equipe e a mantém, renomeada.
6. Revogue o token na mesma tela quando trocar de provedor. Se quem gerou o token for desativado ou deixar a administração, ele é revogado sozinho, e a sincronização para até outra pessoa gerar um novo. Cada ação do provedor entra na auditoria com quem fez = "Provedor (SCIM)".

**Depois de mudar o `.env` ou os arquivos:** `docker compose up -d plataforma`. Instalações anteriores rodam `./scripts/gerar-segredos.sh` antes, para criar os arquivos vazios (`oidc_client_secret.txt`, `saml_idp_cert.pem`, `saml_sp_chave.pem`, `saml_sp_cert.pem` e `sso_ca.pem`); os existentes são mantidos.

- **Rede:** só o serviço `plataforma` fala com o provedor OIDC (descoberta, chaves e troca do código). No SAML, o AutosPDF não chama o provedor: o navegador leva os pedidos e as respostas.
- **Registros:** o proxy não grava query strings nem o cabeçalho `Authorization`. A resposta SAML vai no corpo do POST e não é registrada.
- **Sair** do AutosPDF não encerra a sessão no provedor.
- **Validado contra um Keycloak local** (`scripts/keycloak_teste.py`, `plataforma/testes/test_z_keycloak_real.py`), por OIDC e por SAML. O SCIM foi validado com pedidos nos formatos do RFC 7644, do Entra ID e do Okta. Falta conferir com o provedor real do escritório. Limites em [`lacunas.md`](lacunas.md).

### 4.10 Armazenamento S3 (opcional)

Os objetos cifrados podem ficar num serviço compatível com S3 em vez do volume `dados`: AWS S3, Cloudflare R2, Backblaze B2, Wasabi ou um MinIO, Garage ou SeaweedFS do próprio escritório. O AutosPDF cifra cada objeto **antes** de enviar (AES-256-GCM, uma chave por objeto). A chave mestra continua no volume `chaves` e nunca vai ao S3, então o provedor guarda só conteúdo cifrado. Um objeto alterado ou trocado no balde é recusado na leitura.

**1. No provedor**

1. Crie um balde só para o AutosPDF, privado, sem acesso público. Ligue o versionamento, se o provedor tiver, para ter onde voltar caso algo seja apagado por engano.
2. Crie uma conta (chave de acesso) só para o AutosPDF, com esta política mínima (troque `meu-balde` e o prefixo):

   ```json
   {"Version": "2012-10-17", "Statement": [
     {"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": ["arn:aws:s3:::meu-balde"]},
     {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], "Resource": ["arn:aws:s3:::meu-balde/autospdf/*"]}
   ]}
   ```

   O `ListBucket` é exigido para conferir o balde na partida e para distinguir objeto ausente de acesso negado; ele lista nomes, que são identificadores aleatórios, nunca nomes de documentos. O AutosPDF não cria baldes nem usa as credenciais da máquina (perfil ou metadados da instância): só a chave informada.

**2. No servidor**

1. No `.env`, preencha `AUTOSPDF_S3_ENDPOINT` (vazio na AWS), `AUTOSPDF_S3_BALDE`, `AUTOSPDF_S3_REGIAO`, `AUTOSPDF_S3_CHAVE_ACESSO` e, se quiser, `AUTOSPDF_S3_PREFIXO`. O segredo vai em `segredos/s3_segredo.txt`. Se o serviço usar certificado de CA própria, coloque a CA em `segredos/s3_ca.pem`. Rode antes `./scripts/gerar-segredos.sh`, em instalações anteriores, para criar esses arquivos vazios.
2. MinIO ou outro serviço **na rede interna ou nesta máquina**: `AUTOSPDF_S3_ENDERECOS_PRIVADOS=true`. Sem isso, endereço privado é recusado. O http só é aceito nesse caso; prefira https.
3. S3 **fora desta máquina**: suba com a sobreposição que dá ao trabalhador a saída para o provedor:
   `docker compose -f compose.yaml -f compose.s3-externo.yaml up -d`.
4. **Instalação nova:** `AUTOSPDF_ARMAZENAMENTO=s3` e suba.
5. **Instalação em uso:** mantenha `AUTOSPDF_ARMAZENAMENTO=local`, aplique as variáveis (`docker compose up -d plataforma trabalhador`) e faça a cópia em duas passadas:
   1. Com o sistema no ar (copia o grosso): `docker compose exec plataforma autospdf copiar-objetos --de local --para s3`.
   2. Pare a plataforma e o trabalhador (`docker compose stop plataforma trabalhador`) e copie o que chegou nesse meio-tempo: `docker compose run --rm plataforma copiar-objetos --de local --para s3`.
   3. Troque para `AUTOSPDF_ARMAZENAMENTO=s3` e suba: `docker compose up -d plataforma trabalhador`.

   O comando copia só o que falta, confere cada objeto decifrando no S3, não apaga nada do volume `dados` e entra na auditoria. Para voltar ao disco, o caminho é o mesmo com `--de s3 --para local`. Os arquivos antigos do volume `dados` podem ser apagados depois de um backup feito já com o S3.
6. Confira: `GET /pronto` mostra `armazenamento: ok`, e `autospdf_armazenamento_info{tipo="s3"}` aparece nas métricas.

- **Backup:** `autospdf backup` lê os objetos do S3 e grava a cópia no volume `backups`, como antes. O versionamento do balde não substitui essa cópia nem a do chaveiro.
- **Falha do S3:** a plataforma continua no ar, mas `/pronto` fica `degradado` e as operações que leem ou gravam documentos falham com erro claro até o serviço voltar.
- **Testado** contra um MinIO local com TLS e a política mínima acima (`scripts/minio_teste.py`, `plataforma/testes/test_z_minio_real.py`), com a suíte inteira guardando os objetos nele (`AUTOSPDF_TESTE_S3=1`) e com a pilha Docker. Falta conferir com o provedor que o escritório escolher.

### 4.11 Vários servidores (opcional)

Dois ou mais servidores atendem juntos: o proxy do **servidor principal** distribui os pedidos entre as plataformas de todos, e os trabalhadores de todos pegam serviço da mesma fila. O banco continua sendo um só (o do principal) e os objetos ficam num S3 que todos alcançam. Não há serviço novo (Valkey, Redis): o próprio PostgreSQL faz o papel de ponto de encontro (ADR 60). O banco e o proxy continuam únicos; alta disponibilidade deles fica fora desta versão.

**O que cada servidor confere sozinho, a cada 15 s** (Administração → Servidores mostra o resultado):

- todas as chaves mestras usadas pelo banco, e a de quem está gravando, estão no `chaves.json` local, com o mesmo conteúdo;
- o destino dos objetos é o mesmo balde e prefixo, e uma amostra de objetos registrados no banco existe nele.

Um servidor que falha numa conferência sai do rodízio do proxy (`/pronto` responde 503) e não pega trabalho da fila, sem reiniciar. Quando o problema é resolvido (por exemplo, o `chaves.json` certo copiado para ele), volta sozinho. Um servidor mal configurado que chega depois não derruba os que já estavam.

**1. Preparação (uma vez)**

1. Ponha os objetos num S3 que todos os servidores alcancem (seção 4.10). Disco local não serve: cada servidor teria o seu.
2. Gere os certificados internos num lugar seguro (a chave da autoridade, `ca-chave.pem`, fica só ali; guarde-a como o chaveiro). Cada servidor precisa estar no certificado com o nome ou IP pelo qual os outros o alcançam:

   ```bash
   python scripts/gerar_tls_interno.py --destino segredos/tls \
       banco=banco,10.0.0.5 plataforma-1=plataforma proxy=proxy plataforma-2=10.0.0.6
   # sem Python no servidor: docker run --rm -u "$(id -u)" -v "$PWD/segredos/tls:/saida" autospdf/plataforma:0.1.0 \
   #     gerar-tls-interno --destino /saida banco=banco,10.0.0.5 plataforma-1=plataforma proxy=proxy plataforma-2=10.0.0.6
   ```

   Para acrescentar um servidor depois, rode de novo só com o nome novo (`plataforma-3=10.0.0.7`): a autoridade é reaproveitada.

**2. Servidor principal** (o que tem o banco e o proxy; endereço 10.0.0.5 no exemplo)

1. No `.env`: `AUTOSPDF_SERVIDOR_NOME=servidor-1`, `AUTOSPDF_BANCO_PUBLICAR=10.0.0.5:5432` e `AUTOSPDF_PLATAFORMAS_ADICIONAIS=10.0.0.6:8443` (vários separados por espaço).
2. Suba: `docker compose -f compose.yaml -f compose.s3-externo.yaml -f compose.servidores.yaml up -d`.
3. No firewall, libere a porta do banco **só** para os outros servidores. O banco passa a recusar qualquer conexão pela rede sem TLS, inclusive dos contêineres do próprio principal, e confere a senha por SCRAM.

**3. Cada servidor adicional** (10.0.0.6 no exemplo)

1. Copie do principal: o `segredos/db_senha.txt` (a mesma senha), `segredos/tls/ca.pem`, `segredos/tls/plataforma-2.pem` e `segredos/tls/plataforma-2-chave.pem`, e o `chaves.json` (por canal seguro: é a chave de tudo). Os demais segredos podem ser gerados com `./scripts/gerar-segredos.sh`.
2. Ponha o `chaves.json` numa pasta só dele, legível pelo usuário 10001 do contêiner (`sudo install -d -m 700 -o 10001 /srv/autospdf/chaves && sudo install -m 600 -o 10001 chaves.json /srv/autospdf/chaves/`). Sem o arquivo a plataforma **não sobe**: criar um chaveiro novo deixaria tudo ilegível neste servidor.
3. No `.env`: `AUTOSPDF_SERVIDOR_NOME=servidor-2`, `AUTOSPDF_DB_HOST_PRINCIPAL=10.0.0.5`, `AUTOSPDF_DB_PORTA_PRINCIPAL=5432`, `AUTOSPDF_PLATAFORMA_PUBLICAR=10.0.0.6:8443`, `AUTOSPDF_VOLUME_CHAVES=/srv/autospdf/chaves` e as mesmas variáveis `AUTOSPDF_S3_*` do principal.
4. Suba: `docker compose -f compose.yaml -f compose.s3-externo.yaml -f compose.servidor-adicional.yaml up -d`. Sobem o núcleo, a plataforma, o trabalhador e o verificador deste servidor; banco e proxy são os do principal. A plataforma só aceita conexões com certificado da autoridade interna (TLS mútuo): na prática, só o proxy do principal. Libere a porta dela só para o principal.
5. Confira em Administração → Servidores: os dois servidores, cada um com "Web" e "Fila", na situação "No ar".

**Rotação da chave mestra com vários servidores.** É feita em duas fases para nenhum servidor ficar sem conseguir ler:

1. No principal: `docker compose exec plataforma autospdf rotacionar-chave`. A chave nova entra no `chaves.json` sem uso. Se algum servidor ainda não a tem, o comando lista quais e para.
2. Copie o `chaves.json` novo para esses servidores (cada um relê o arquivo sozinho em até 15 s; não precisa reiniciar).
3. Conclua: `docker compose exec plataforma autospdf rotacionar-chave --ativar <chave>`. Ela vira a primária do conjunto, todos os servidores passam a gravar com ela e as chaves de dados existentes são re-embrulhadas.

Com um servidor só, o comando faz as duas fases de uma vez, como antes. O arquivo só aceita acréscimos: uma chave alterada ou removida é recusada, e o servidor sai do rodízio até o arquivo certo voltar.

- **Situações na tela:** "No ar"; "Fora do conjunto" (falhou numa conferência; o problema aparece ao lado); "Sem sinal" (o processo parou de responder há mais de 45 s sem avisar; o trabalho dele volta à fila); "Encerrado" (desligado normalmente, ou substituído por outro processo do mesmo servidor depois de um reinício, com o aviso "parou sem avisar"). Os encerrados saem da lista depois de 24 h.
- **Vagas do assistente de IA** (`AUTOSPDF_IA_SIMULTANEAS` e uma por pessoa) valem para o conjunto, não por servidor.
- **Métricas:** `autospdf_servidores{estado="ativo|inapto|sem_sinal"}` e `autospdf_servidor_apto` (do processo que respondeu).
- **Testado** numa máquina só, com dois projetos Compose que se enxergam apenas pelas portas publicadas, como duas máquinas (`scripts/ensaio_conjunto.py`), e com processos separados nos testes (`plataforma/testes/test_z_servidores_processos.py`). Falta conferir entre duas máquinas de verdade.

### 4.12 Observabilidade: painel, alertas e rastros (opcional)

O AutosPDF publica as métricas de todos os servidores do conjunto em `/api/v1/metricas` e pode enviar rastros no formato do OpenTelemetry (OTLP/HTTP). Os dois levam só rotas, códigos de erro, contagens e tempos: nunca nomes de arquivos, pessoas, equipes, organizações ou segredos. O envio de rastros vem desligado.

**Painel pronto nesta máquina** (Prometheus, Grafana e Jaeger, numa rede interna sem saída para a internet):

1. `./scripts/gerar-segredos.sh` (cria `segredos/grafana_admin.txt` e `segredos/prometheus_chave.txt` vazio).
2. Com uma conta de administrador da organização principal, crie em **Conta → Chaves de API** uma chave **só com o escopo `metricas`** e grave-a em `segredos/prometheus_chave.txt`. Essa chave lê as métricas e nada mais.
3. `docker compose -f compose.yaml -f compose.observabilidade.yaml up -d`. A sobreposição já liga os rastros para o Jaeger daqui; para guardar só parte deles, ponha `AUTOSPDF_OTEL_AMOSTRA=0.2` no `.env`.
4. Abra `http://127.0.0.1:3000` (usuário `admin`, senha em `segredos/grafana_admin.txt`). O painel **AutosPDF** traz o conjunto, a fila, as requisições, os erros, a latência, o armazenamento e os rastros recentes. A porta fica só em 127.0.0.1: para abrir de outra máquina, use um túnel SSH ou um proxy com TLS.

**Alertas** (`implantacao/observabilidade/prometheus/regras-alerta.yml`, 11 regras): AutosPDF sem responder, componente falhando no `/pronto`, servidor fora do conjunto ou sem sinal, fila parada, trabalhos falhando, erros internos acima de 5%, lentidão, acessos negados em excesso, cota de organização acima de 90% e rastros descartados. Aparecem no Prometheus e no Grafana; o aviso por e-mail interno fica para a administração configurar no Grafana.

**Coletor próprio do escritório**: aponte `AUTOSPDF_OTEL_ENDPOINT` para ele. Endereço público é recusado até `AUTOSPDF_OTEL_ENVIO_EXTERNO=true`, e então só com https (CA própria em `AUTOSPDF_OTEL_CA`). Com o coletor fora do ar, quem usa o sistema não espera: os rastros são descartados e contados (`autospdf_rastros_descartados_total`).

- **Vários servidores**: a coleta é pelo proxy do principal; as séries de cada processo vêm com os rótulos `servidor`, `papel` e `no`.
- **Testado** com Prometheus, Grafana e Jaeger reais sobre a pilha de teste (`scripts/observabilidade_teste.py subir|verificar|descer`): rastro da página ao trabalhador e ao núcleo, painel com todas as consultas aceitas e nome sentinela ausente de rastros e métricas.

### 4.13 Organizações e residência dos dados (opcional)

**Organizações (inquilinos).** Uma instalação pode atender organizações separadas: cada uma com as próprias contas, equipes, arquivos, tokens SCIM e cota. A instalação começa com a **organização principal**, onde fica tudo o que já existia e quem entra pelo login único. A administração da principal é a da instalação: em **Administração → Organizações** ela cria uma organização (com a primeira conta de administração dela, que recebe uma senha provisória), define a cota e o destino dos arquivos e recupera a administração de uma organização que ficou sem ninguém ativo nela. Se a conta existe e só a senha se perdeu, gere outra no servidor: `docker compose exec plataforma autospdf redefinir-senha --email <e-mail>`.

- Uma conta, equipe ou arquivo de outra organização se comporta como inexistente: a resposta é 404 e a tentativa fica na auditoria. A administração da instalação **não** lê arquivos de outra organização nem altera as contas dela.
- Cada organização tem a própria chave de dados (derivada da chave mestra; não há arquivo novo para guardar) e os objetos dela ficam sob `organizacoes/<id>/` no disco ou no balde, o que permite política, ciclo de vida ou volume por organização.
- **Cota**: ao passar dela, o envio responde 507 e a operação falha com `cota_excedida`. O uso aparece nas métricas `autospdf_organizacao_uso_bytes` e `autospdf_organizacao_uso_razao` (só com o id, sem nome) e no alerta da seção 4.12.
- O e-mail de cada conta é único na instalação: uma pessoa pertence a uma organização só.

**Residência dos dados.** Por padrão todos os objetos vão para o destino de `AUTOSPDF_ARMAZENAMENTO` (disco ou S3, seção 4.10). Para guardar os arquivos de uma organização em outro lugar (outro balde, outra região, outro provedor, outro disco), declare destinos nomeados e escolha o de cada organização. O conteúdo continua saindo cifrado do servidor; o provedor nunca recebe chaves.

1. Crie `segredos/destinos/destinos.json` (a pasta é montada em `/run/destinos`, só leitura) e, no `.env`, `AUTOSPDF_DESTINOS_ARQUIVO=/run/destinos/destinos.json`:

   ```json
   {"destinos": {
     "sp": {"tipo": "s3", "regiao": "sa-east-1", "balde": "autospdf-sp", "prefixo": "autospdf/",
            "chave_acesso_arquivo": "/run/destinos/sp_chave.txt", "segredo_arquivo": "/run/destinos/sp_segredo.txt"},
     "ue": {"tipo": "s3", "endpoint": "https://s3.eu-central-1.wasabisys.com", "regiao": "eu-central-1",
            "balde": "autospdf-ue", "segredo_arquivo": "/run/destinos/ue_segredo.txt", "chave_acesso": "AKIA..."}
   }}
   ```

   Cada destino S3 aceita os mesmos ajustes da seção 4.10 (`estilo_caminho`, `enderecos_privados`, `ca`, `timeout_s`) e deve ter a própria conta com a política mínima no próprio balde. O segredo só entra por arquivo; o arquivo é recusado com o campo `segredo`, campos desconhecidos, caminhos relativos ou o nome `padrao` (reservado para o destino de `AUTOSPDF_ARMAZENAMENTO`), e a plataforma não sobe com ele inválido. Um destino em disco (`{"tipo": "local", "diretorio": "/dados-ue"}`) precisa de um volume montado na plataforma e no trabalhador por uma sobreposição do compose.
2. Destino fora desta máquina: suba com `compose.s3-externo.yaml`, como na seção 4.10.
3. `docker compose up -d plataforma trabalhador`. Em **Administração → Organizações**, escolha o destino de cada organização (ou ao criar uma). Os arquivos novos já vão para lá.
4. Leve os arquivos que a organização já tinha: `docker compose exec plataforma autospdf mover-organizacao --organizacao <nome ou id>`. O comando copia cada objeto como está (cifrado), confere decifrando a partir do destino novo, só então aponta o banco para lá e apaga a cópia antiga (`--manter-origem` a preserva). Pode ser interrompido e repetido; entra na auditoria. A lista de organizações mostra quantos objetos ainda faltam.

- **Sem o destino**: se o destino da organização não estiver configurado ou acessível neste servidor, a gravação **não** cai no padrão: o envio responde 503 (`destino_indisponivel`) e o trabalho volta à fila. Os objetos já gravados continuam sendo lidos de onde estão.
- **Vários servidores** (seção 4.11): todos precisam do mesmo arquivo de destinos. Cada servidor confere, a cada sinal, que tem todos os destinos em uso, que uma amostra de objetos existe em cada um e que balde, região e prefixo são iguais aos dos outros; se não, sai do rodízio.
- **Backup e restauração**: a cópia de segurança lê cada objeto do destino dele e guarda tudo junto no volume `backups`; a restauração exige os mesmos destinos configurados e devolve cada objeto ao destino e ao prefixo dele. Guarde as cópias de segurança onde a residência exigir.
- **Fora do alcance**: os arquivos temporários de processamento e as miniaturas ficam no servidor que processa; a regra é por organização, não por equipe; a chave mestra fica no servidor.

## 5. Segurança aplicada

- **Arquivos e conversores**
  - Arquivos tratados como dados não confiáveis: o formato real é validado e há limites de tamanho, tempo, memória e expansão de ZIP.
  - Temporários removidos inclusive após falha.
  - Conversores sem privilégios: `cap_drop: ALL`, `read_only`, `no-new-privileges`, `tmpfs`.
  - Limites de memória (sem swap), CPU e processos em cada contêiner, conferidos por `python scripts/verificar_limites.py` na máquina do Docker. O `/tmp` de cada serviço é memória e conta no limite do contêiner: encher o `/tmp` pode derrubar aquele contêiner. Ao mudar `AUTOSPDF_TMP_*`, mantenha-o compatível com `AUTOSPDF_MEMORIA_*`.
  - Núcleo e verificador sem rede externa nem volumes de usuários.
  - Office com macro e JavaScript do PDF recusados; liberados um a um, por quem usa, com aceite de riscos auditado (seção 4.3.7).
  - Leitores de PDF, imagens e outros formatos com teto de passos, de saída e de tempo. Ao bater no teto, a operação recusa o arquivo ou avisa que a conferência ficou incompleta.
  - Fila com duração máxima por trabalho, limite por pessoa e rodízio, para que ninguém segure a vez dos outros.
- **Acesso**
  - Autorização no servidor por objeto e ação: conteúdo, miniatura, versões, resultados, trabalhos e links. A negação responde 404 e é auditada.
  - Sessão em cookie `Secure`/`HttpOnly`/`SameSite=Strict`, com CSRF de dupla submissão.
  - Senhas com Argon2id. Chaves de API guardadas só como hash. Um trabalho pedido por chave roda só com os escopos dela e para se ela for revogada.
  - Cinco senhas erradas de um mesmo endereço fazem esse endereço esperar 15 minutos; 50 erros na conta, de qualquer endereço, bloqueiam a conta pelo mesmo tempo. A tela responde sempre "E-mail ou senha incorretos"; o bloqueio aparece em Administração → Usuários e na auditoria.
  - Trocar ou redefinir a senha encerra as sessões, mas **não** revoga as chaves de API: marque a opção na troca, ou revogue-as em Conta, se a senha pode ter vazado.
- **Criptografia**
  - Documentos cifrados com AES-256-GCM (uma chave por objeto, embrulhada pela chave mestra).
  - Parâmetros sigilosos (senhas, termos de tarja) cifrados na fila e apagados ao concluir.
- **Rede e terceiros**
  - Cabeçalhos CSP estrita, HSTS, `nosniff`, `DENY` e `no-referrer`.
  - Telemetria do núcleo desligada. Envio a serviços externos desligado.
  - Página da web para PDF desligada; quando ligada, roda num serviço isolado que só abre endereços públicos (seção 4.8.1).
  - Consulta a fontes oficiais de leis e jurisprudência desligada; quando ligada, roda num serviço isolado que recebe só o identificador da citação (seção 4.8.3).
  - Busca de listas de revogados e raízes da ICP-Brasil desligada; quando ligada, roda num serviço isolado que só abre os endereços liberados das autoridades (seção 4.3.9).
  - Assistente de IA desligado por padrão. Com provedor externo, cada envio pede a confirmação de quem usa. As ações propostas pelo modelo são validadas no servidor e só rodam depois de confirmadas.

Esse conjunto segue as recomendações OWASP aplicáveis. Isso **não** é declaração de conformidade com a LGPD.

## 6. Desenvolvimento sem Docker

Para trabalhar no código sem Docker (Windows ou Linux), com Python 3.12, JDK 25 e Rust 1.95+:

```sh
python -m venv .venv && .venv/Scripts/pip install -e "plataforma[teste]" -c plataforma/restricoes.txt   # no Linux: .venv/bin/pip
./scripts/nucleo-local.sh compilar && ./scripts/nucleo-local.sh executar            # núcleo em 127.0.0.1:8180
mkdir -p build && cp -r upstream/pdfcraft build/pdfcraft-src && sh plataforma/ajustar-pdfcraft.sh build/pdfcraft-src
(cd build/pdfcraft-src && cargo build --release --locked -p pdfcraft-cli --no-default-features --target-dir ../pdfcraft-target)
(cd plataforma/traco && cargo build --release --locked --target-dir ../../build/traco-target)   # preto e branco do “Comprimir”; os testes dele: cargo test --locked
# abertura rápida do “Comprimir”: qpdf 11 ou mais novo no PATH, ou o caminho em AUTOSPDF_QPDF (nos testes, AUTOSPDF_TESTE_QPDF).
# cores para gráfica (CMYK): Ghostscript no PATH do núcleo; nos testes, no PATH ou em AUTOSPDF_TESTE_GS.
# Sem o qpdf, a tela não mostra a abertura rápida. Sem o Ghostscript, a opção CMYK aparece, mas a conversão falha e avisa que a função está desligada no núcleo.
.venv/Scripts/python scripts/dev_local.py --novo       # plataforma em http://127.0.0.1:8000 (PostgreSQL embutido)
#   --nuvem-simulada liga o Google Drive e o Microsoft com os simuladores dos testes (página de consentimento local)
#   --ia-simulada [local|externo] liga o assistente de IA com os modelos simulados dos testes (nada sai para a rede)
#   --pagina-simulada liga a página da web em PDF com um site sintético local (http://site.teste/)
#   --icp-simulada liga a busca da ICP-Brasil com autoridades sintéticas e grava PDFs e o pacote de raízes de teste em build/dev/icp-simulada/
#   --consultas-simuladas sobe a consulta de jurisprudência e leis com sites oficiais sintéticos (nada sai para a rede); ligue-a em Configurações
#   --tsa-simulada liga o carimbo de tempo com a autoridade simulada dos testes (porta 18318; pare o dev_local antes da suíte)
#   --keycloak-teste liga OIDC, SAML e SCIM com o Keycloak de teste (antes: scripts/keycloak_teste.py subir; --sso-exclusivo opcional)
# login único contra um Keycloak real, local e descartável (contêiner autospdf-teste-kc, portas 18080/18444 só em 127.0.0.1):
#   .venv/Scripts/python scripts/keycloak_teste.py subir     # gera realm, contas, certificados e build/dev/keycloak-teste/
#   (com ele no ar, plataforma/testes/test_z_keycloak_real.py deixa de ser pulado)
#   .venv/Scripts/python scripts/keycloak_teste.py descer    # remove o contêiner e os arquivos gerados
#   --minio-teste guarda os objetos no MinIO de teste (antes: scripts/minio_teste.py subir; use com --novo)
#   .venv/Scripts/python scripts/minio_teste.py subir        # MinIO com TLS, baldes, conta de política mínima, build/dev/minio-teste/
#   (com ele no ar, plataforma/testes/test_z_minio_real.py deixa de ser pulado; AUTOSPDF_TESTE_S3=1 põe a suíte inteira no S3)
#   .venv/Scripts/python scripts/minio_teste.py descer       # remove o contêiner e os arquivos gerados
#   --token-teste liga o token A3 de teste (antes: scripts/token_teste.py subir; não junte com --novo, que apaga build/dev)
#   .venv/Scripts/python scripts/token_teste.py subir        # SoftHSM2 atrás do assinador, em 127.0.0.1:18095; exige a imagem da plataforma
#   (com ele no ar, plataforma/testes/test_z_token_softhsm.py deixa de ser pulado)
#   .venv/Scripts/python scripts/token_teste.py descer       # remove o contêiner e os arquivos gerados
# token A3 de verdade ligado a esta máquina: só o titular roda, no terminal dele. Pede o PIN, tenta uma vez e assina um PDF
# sintético (é uma assinatura de verdade, com o certificado do token); recusa se o contador do PIN estiver baixo:
#   .venv/Scripts/python scripts/testar_token_real.py
# revisão de OCR fora do Docker: Tesseract 5 com os dados por/eng (e spa, se quiser), antes de iniciar o dev_local e os testes:
#   export AUTOSPDF_TESSERACT="C:/Program Files/Tesseract-OCR/tesseract.exe" TESSDATA_PREFIX=<pasta com por.traineddata>
#   (nos testes, AUTOSPDF_TESTE_TESSERACT; sem Tesseract, os testes que leem de fato são pulados)
.venv/Scripts/python scripts/semear_demo.py            # contas de teste Ana/Bruno e PDFs sintéticos
.venv/Scripts/python scripts/gerar_certificado_teste.py "Ana Teste"   # .p12 autoassinado descartável (build/dev/certificados-teste/)
cd plataforma && ../.venv/Scripts/python -m pytest testes -q -p no:cacheprovider -W ignore::DeprecationWarning
```
