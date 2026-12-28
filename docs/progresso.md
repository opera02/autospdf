# Progresso — AutosPDF

> **Para retomar:** confira o repositório (`git status`) e este arquivo, depois siga do **primeiro teste pendente** (seção 4).
> Estados válidos: pendente · em implementação · parcial · bloqueado · validado. "Validado" só com teste reproduzível.
> A paridade com as funções pagas do Stirling **não** é integral; a matriz em [`paridade.csv`](paridade.csv) registra item a item.

Última atualização: 2026-12-28 (jurisprudência dos tribunais e atos oficiais, seção 3.33; relatório da verificação em PDF e em `.md`, seção 3.32; as opções de cada ferramenta, imprimir e compartilhar, seção 3.31; verificação de prompts, jurisprudência e leis, seção 3.30).

## 1. Revisões fixadas

| Projeto | Versão | Commit | Data do commit | Licença usada |
|---|---|---|---|---|
| Stirling-PDF | 3.6.2 | [`504c5dc`](https://github.com/Stirling-Tools/Stirling-PDF/commit/504c5dcb0b158356baaacbe57f36be1817730341) | 2026-12-17 | MIT (sem `app/proprietary`, `app/saas`, `engine`, `frontend/src/editor/{proprietary,desktop,saas,cloud}`, `frontend/src/processor`) |
| PdfCraft | 0.23.1 | [`191fa21`](https://github.com/storytold/pdfcraft/commit/191fa21bd3d35fa2d14e20da9a86fcddbd205493) | 2026-12-18 | MIT OR Apache-2.0 (`pdfcraft-cli` sem MCP) |

Fonte única: [`upstream.lock`](../upstream.lock). Para baixar: `./scripts/obter-upstream.sh`.

## 2. Primeira entrega — estado

| # | Requisito | Estado | Evidência |
|---|---|---|---|
| 1 | `docker compose up --build` com interface, API, banco, armazenamento persistente, healthcheck e primeiro admin seguro | **validado** | Docker Desktop 29.6.2 (motor Linux, WSL2, kernel 6.6.87), volumes novos criados em 2026-12-18 14:21 UTC; 6 serviços `healthy`; verificador pós-implantação via HTTPS (CA interna do Caddy) com 16 de 16 OK antes e depois de `docker compose restart`: [`verificacao-implantacao-20261218T143039Z.json`](../relatorios/testes/verificacao-implantacao-20261218T143039Z.json), [`…143154Z.json`](../relatorios/testes/verificacao-implantacao-20261218T143154Z.json) |
| 2 | Petição + anexo sintéticos; anexo selecionado antes, petição movida para o 1º lugar; união pelo núcleo Stirling; salva em Meus arquivos | **validado** | `test_02_ana_une_peticao_e_anexo`; feito também pela interface: [`relatorios/interface/01…02`](../relatorios/interface/); e no Docker (verificador) |
| 3 | Saída reaberta por leitor independente (pypdf e pdftotext): 3 páginas em ordem; SHA-256 dos originais intactos; reinício com persistência e auditoria | **validado** | `test_03…`, `test_04…`, `test_04b…`; no Docker: 9 documentos e 55 registros iguais antes e depois do restart, `autospdf verificar-auditoria` íntegra |
| 4 | "Verificar tarjas" (PdfCraft) na mesma tela, em 4 cenários | **validado** | `test_05a…test_05f`, `test_verificador_http.py`, `test_interpretacao_pdfcraft.py`; no Docker pelo serviço `verificador` isolado |
| 5 | Bruno (outra equipe) sem acesso por URL direta, API, MCP ou miniatura; compartilhar, ler, revogar e repetir | **validado** | `test_06…`, `test_seguranca.py::test_mesmas_permissoes_web_api_mcp`; no Docker (2 rodadas) |
| 6 | Arquivo inválido gera erro legível e remove temporários | **validado** | `test_07…`; no Docker (`formato_invalido`) |
| — | Portabilidade em servidor Linux nativo (sem Docker Desktop) | **validado** | Provas completas em `6acc85a`, `e2e97af` (seção 3.20) e `4649b5a`, esta com o OCR de 400 páginas (seção 3.21), atrás de um nginx, informadas pela sessão do servidor |

## 3. Última verificação

- **Relatório da verificação em PDF e em `.md`** (seção 3.32): suíte completa **7.920 passed, 1 failed, 18 skipped, 1 xfailed**, em 2026-12-28, das 18h27 às 18h53 UTC, com o núcleo local (`pytest-20261228T182700Z-*`). O que falhou foi o teste da impressão da conferência de assinaturas: faltava `removeEventListener` no navegador simulado (`tela_simulada.py`), e o código do programa não mudou. Com o simulador completo, os 15 arquivos que o usam passaram inteiros, **1.173 passed** (`-repeticao*de3`).
- **Opções das ferramentas, imprimir e compartilhar, e verificação de prompts e jurisprudência** (seções 3.31 e 3.30): suíte completa **7.893 passed, 0 failed, 18 skipped, 1 xfailed**, em 2026-12-28, das 04h13 às 04h41 UTC, com o núcleo local (`pytest-20261228T041329Z-*`).
- **Notificações por e-mail, explicação das ferramentas e pastas da automação** (seção 3.29): suíte completa **2.315 passed, 0 failed, 18 skipped, 1 xfailed**, em 2026-12-24 02:43–02:54 UTC, com o núcleo local (`pytest-20261224T024338Z-*`).
- **Versão no endereço dos arquivos da tela, e DOC-10 validado** (seção 3.28): suíte completa **2.079 passed, 0 failed, 18 skipped, 1 xfailed**, em 2026-12-23 19:10–19:22 UTC, com o núcleo local (`pytest-20261223T191051Z-*`).
- **Teto do Office em 500 MB e mensagem certa** (seção 3.28): suíte completa **2.065 passed, 0 failed, 18 skipped, 1 xfailed**, em 2026-12-23 18:10–18:19 UTC, com o núcleo local (`pytest-20261223T181025Z-*`).
- **Correções do ensaio de 600 MB em todas as operações** (seção 3.28): suíte completa **2.059 passed, 1 failed, 18 skipped, 1 xfailed**, em 2026-12-23 09:37–09:50 UTC, com o núcleo local (`pytest-20261223T093736Z-*`). O que falhou mede tempo na tela de entrada, que não mudou: deu 0,343 s para um mínimo de 0,35, com a máquina cheia, e o arquivo dele passou inteiro em três repetições.
- **Raízes verdadeiras do ITI, respostas OCSP e "Remover informação oculta"** (seção 3.27): suíte completa **2.047 passed, 0 failed, 18 skipped, 1 xfailed**, em 2026-12-23 05:58–06:10 UTC, com o núcleo local (`pytest-20261223T055802Z-*`).
- **Arquivos de até 600 MB em todas as funções e conferência ICP-Brasil** (seções 3.26 e 3.25), em 2026-12-23 00:53–01:16 UTC: suíte completa **2.033 passed, 2 failed, 16 skipped, 1 xfailed**; os dois, de tempo, passaram depois de acertados (`pytest-20261223T005318Z-*`).
- **Página mantida ao recarregar, instruções da API e PRs 11 a 13** (seção 3.23), em 2026-12-22 20:43–20:56 UTC: suíte completa **1.636 passed, 0 failed, 17 skipped, 1 xfailed** (`pytest-20261222T204317Z-*`).
- **PDFs de centenas de MB** (seção 3.22), em 2026-12-22: `verificar_arquivo_grande.py` **ok** com 302 MB, com os contêineres no limite calculado, e com 600 MB só no envio, nas páginas e no download; suíte completa **1.609 passed, 1 failed, 16 skipped, 1 xfailed**, e o que falhou passou contra a imagem do núcleo (`pytest-20261222T193339Z-*`).
- **OCR de páginas com borda escura e aviso das páginas sem texto** (seção 3.21), em 2026-12-22: no servidor, em `4649b5a`, **20/20**, **79/79**, **13/13** e 400 páginas em 380 s; aqui, 15:42–16:00 UTC, suíte completa **1.556 passed, 0 failed, 16 skipped** (`pytest-20261222T154238Z-*`), contando 3 testes repetidos depois de acertar a configuração do contêiner de teste, e OCR de verdade nas imagens novas do núcleo e da plataforma.
- **Macro de OpenDocument com o nome disfarçado** (PR 10, seção 3.20), em 2026-12-22 14:20–14:31 UTC: suíte completa **1.548 passed, 0 failed, 16 skipped, 1 xfailed** (`pytest-20261222T142021Z-*`). Depois dela mudou só uma frase do guia sobre o token A3, e os testes do guia, de procedência e do Office antigo foram repetidos (82 passed).
- **OCR de arquivos grandes em blocos** (seção 3.21), em 2026-12-22: suíte completa **1.545 passed, 0 failed, 16 skipped, 1 xfailed** e OCR de verdade em contêiner limitado a 1,3 GB, onde 130 páginas derrubavam o núcleo e agora terminam.
- **Primeira instalação num servidor Linux** (seção 3.20), em 2026-12-22: no servidor, em `6acc85a`, **20/20**, **78/78** e **13/13**; aqui, com as correções, suíte completa **1.523 passed, 0 failed, 16 skipped, 1 xfailed**.

- **Revisão da interface** (seção 3.19), em 2026-12-22 11:22–11:34 UTC: suíte completa **1.506 passed, 0 failed, 16 skipped, 1 xfailed** e medição das telas sem problemas. A imagem do Docker ainda não foi recompilada com ela.

- **Correções da revisão automática externa** (seção 3.18), em 2026-12-22 07:30–07:55 UTC: suíte completa **1.471 passed, 0 failed, 8 skipped, 1 xfailed**; no Docker, com a imagem final e a atualização a partir da versão anterior, `verificar_implantacao.py` **20/20**, `verificar_funcoes.py --registros` **79/79**, `verificar_isolamento.py --recriar` **13/13** e `verificar_carga.py` **8/8**. Relatórios e limites na seção 3.18.

- **Lacunas declaradas no Docker** (seção 3.17), em 2026-12-22 05:14–05:27 UTC, já com as correções da revisão, no Docker Desktop, num projeto Compose à parte, com porta, segredos, volumes e imagem próprios, e a sobreposição `compose.pagina-web.yaml`: `verificar_implantacao.py` **20/20** ([`relatório`](../relatorios/testes/verificacao-implantacao-20261222T051946Z.json)); `verificar_funcoes.py --registros --pagina-publica https://example.com/` **79/79** ([`relatório`](../relatorios/testes/verificacao-funcoes-20261222T052216Z.json)), com 8 checagens novas (Office antigo com arquivo quebrado, macro e JavaScript recusados e com aceite, desenhos, endereços internos recusados e uma página pública convertida); `verificar_isolamento.py --recriar` **13/13** ([`relatório`](../relatorios/testes/verificacao-isolamento-20261222T052431Z.json)). Conferido à mão num ensaio anterior do mesmo dia, sem relatório: o `coletor` não alcança o banco, o núcleo nem o verificador, roda sem privilégios e só recebe o segredo dele; sem a sobreposição, a função responde 404. A imagem do núcleo já existia e não foi recompilada. A pilha do ensaio foi removida.

- **Suíte completa**, em 2026-12-22 04:46–05:13 UTC, com o lote das lacunas e as correções da revisão (seção 3.17), no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 em `127.0.0.1:8180` e `pdfcraft-cli 0.23.1`: **1.380 passed, 1 failed, 14 skipped, 1 xfailed**. Rodada em 2 partes paralelas (1.472 s), mais o fluxo principal sozinho (`pytest-20261222T044632Z-*` em [`relatorios/testes/`](../relatorios/testes/)). A falha, `test_carimbo_preserva_assinatura_anterior`, foi de tempo: com a máquina quase sem memória livre, abrir o certificado de teste passou do limite de 10 s. Repetido sozinho, o arquivo inteiro passou ([`pytest-20261222T044632Z-carimbo-js.txt`](../relatorios/testes/pytest-20261222T044632Z-carimbo-js.txt)). Pulados, porque os serviços de teste estavam desligados: 5 do Keycloak, 5 do MinIO, 3 do token de teste e 1 do Nextcloud.
- **Suíte completa anterior**, em 2026-12-22 01:15 UTC, com as correções da auditoria (seção 3.16), no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 em `127.0.0.1:8180`, `pdfcraft-cli 0.23.1`, o MinIO de teste e o token de teste (SoftHSM2) no ar: **1.189 passed, 1 failed, 6 skipped, 1 xfailed**. Rodada em 3 partes paralelas (768 s), mais o fluxo principal sozinho (`pytest-20261222T011524Z-*` em [`relatorios/testes/`](../relatorios/testes/)). A falha era uma expectativa antiga de `test_administrador_redefine_senha_esquecida`: conta bloqueada agora responde 401, e não 429. Com o teste ajustado, o arquivo inteiro passou: **19 passed** ([`pytest-20261222T013141Z-seguranca.txt`](../relatorios/testes/pytest-20261222T013141Z-seguranca.txt)). Pulados: 5 do Keycloak real e 1 do Nextcloud real, que estavam desligados.
- **Instalação limpa seguindo o README**, em 2026-12-22 01:37–01:46 UTC, no Docker Desktop: cópia nova dos arquivos, projeto Compose, porta, segredos e volumes próprios, imagem da plataforma compilada com as correções. `verificar_implantacao.py` **20/20** ([`relatório`](../relatorios/testes/verificacao-implantacao-20261222T013925Z.json)), `verificar_funcoes.py --registros` **71/71** ([`relatório`](../relatorios/testes/verificacao-funcoes-20261222T014210Z.json)) e `verificar_isolamento.py --recriar` **13/13** ([`relatório`](../relatorios/testes/verificacao-isolamento-20261222T014504Z.json)). O código do PdfCraft veio da cópia local e a imagem do núcleo já existia: `obter-upstream.sh` e a compilação do núcleo não foram repetidos. A pilha do ensaio foi removida.

- **Suíte completa**, em 2026-12-21 22:57 UTC, com o token A3 no servidor (seção 3.15), no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 compilado da fonte MIT em `127.0.0.1:8180`, `pdfcraft-cli 0.23.1`, o MinIO de teste e o token de teste (SoftHSM2) no ar: **819 passed, 0 failed, 6 skipped, 1 xfailed em 480 s**. Rodada em 3 partes paralelas, cada uma com o próprio PostgreSQL, e o fluxo da primeira entrega sozinho depois delas ([`parte 1`](../relatorios/testes/pytest-20261221T225717Z-parte1de3.txt), [`parte 2`](../relatorios/testes/pytest-20261221T225717Z-parte2de3.txt), [`parte 3`](../relatorios/testes/pytest-20261221T225717Z-parte3de3.txt), [`fluxo`](../relatorios/testes/pytest-20261221T225717Z-fluxo.txt); JUnit `.xml` ao lado). Pulados: 5 do Keycloak real e 1 do Nextcloud real (instâncias de teste fora do ar); xfail: OCR no núcleo local sem Tesseract. A rodada anterior, em 6 partes às 22:31 UTC (`pytest-20261221T223154Z-parte*de6`), teve 2 falhas, as duas do teste e não do produto: a lista de operações esperada pela interface ainda não tinha a do token, e o fluxo da primeira entrega, que conta os temporários do núcleo, rodou ao mesmo tempo que outras partes; por isso ele agora roda sozinho.
- **Token A3 com uma biblioteca PKCS#11 real (SoftHSM2), na imagem final da plataforma**, em 2026-12-21 22:55 UTC: `test_z_token_softhsm.py`, **3 passed** (a instância sobe com `scripts/token_teste.py subir`); volume de estado novo com dono 10001 e gravável, com a raiz só de leitura e sem privilégios.
- **Assinatura com um token A3 físico**, em 2026-12-21 23:28 UTC, feita pelo titular no terminal dele com `scripts/testar_token_real.py`, no Windows, com a biblioteca do fabricante: **ok** ([`relatório`](../relatorios/testes/token-real-20261221T232817Z.json), sem dados pessoais). Token com chave RSA 2048; abertura em 0,4 s; PDF sintético assinado em 3,1 s e uma segunda operação em 0,2 s sem novo PIN; original intacto, assinatura íntegra e cobrindo o arquivo todo, conferida pelo pyHanko; contador do PIN normal antes e depois. **O que esse teste não cobre:** ele usa o código do assinador e da montagem da assinatura, mas não passa pelo serviço HTTP, pela fila, pela tela nem pelo validador do núcleo, e não verificou a confiança na cadeia ICP-Brasil.
- **Sobreposição `compose.token.yaml` no ar**, em 2026-12-21, num projeto Compose à parte, com segredos novos e sem token: o `assinador` ficou `healthy`; a partir do contêiner do trabalhador, `/estado` respondeu 401 sem o segredo e `sem_biblioteca` com ele (não havia biblioteca do fabricante, como esperado); o PIN não aparece no trabalhador; o `assinador` não alcança a internet, grava no volume de estado como usuário 10001 e só recebe os segredos `assinador_token` e `token_pin`. Conferência manual, sem relatório gravado; não subiu a pilha inteira nem assinou por ela.
- **`pcscd` e polkit de verdade, em contêineres sem leitora**, em 2026-12-21: o cliente da imagem (libpcsclite 2.3.3) é recusado pelo `pcscd` do Ubuntu 24.04 (2.0.3) e do Debian 12 (1.9.9) com `0x8010001E`; com a `libpcsclite` do próprio servidor na pasta da biblioteca, conecta no Ubuntu 24.04, no Debian 12 e no Debian 13. No polkit do Ubuntu 24.04, a regra só vale com o usuário 10001 criado no servidor (sem ele, `0x8010006A`). `autospdf assinador --diagnostico` separou os quatro casos. Conferência manual, sem relatório gravado.

- **Suíte completa**, em 2026-12-21 21:13 UTC, com a etapa 4 fechada (seção 3.14), no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 compilado da fonte MIT em `127.0.0.1:8180`, `pdfcraft-cli 0.23.1` e o MinIO de teste no ar: **791 passed, 0 failed, 6 skipped, 1 xfailed** em 553 s ([`pytest-20261221T211344Z.txt`](../relatorios/testes/pytest-20261221T211344Z.txt), JUnit `.xml` ao lado). Pulados: 5 do Keycloak real e 1 do Nextcloud real (instâncias de teste fora do ar); xfail: OCR no núcleo local sem Tesseract. Os 5 testes do MinIO real (inclusive a residência em dois baldes com contas separadas) rodaram. As duas rodadas anteriores tiveram 1 falha cada, ambas corrigidas: às 19:55 UTC ([`pytest-20261221T195504Z.txt`](../relatorios/testes/pytest-20261221T195504Z.txt)), o alerta de cota usava uma série que só aparece quando alguma organização tem cota, e o teste do painel contava só as séries com amostra (agora conta também as declaradas, e o teste de cota confere a série); às 20:42 UTC ([`pytest-20261221T204240Z.txt`](../relatorios/testes/pytest-20261221T204240Z.txt)), um trecho filho saiu terminando 0,5 ms depois do pai, porque o relógio de parede do Windows anda em saltos de ~15 ms (agora só o trecho de fora lê esse relógio, e um teste simula os saltos).
- **Instalação sem internet, em 2026-12-21 21:12 UTC, com a imagem final** ([`scripts/ensaio_offline.py`](../scripts/ensaio_offline.py)): pacote de 721 MiB com 4 imagens e 109 arquivos; um Docker 29.10.2 isolado numa rede `--internal` (sem DNS, sem HTTPS por IP, sem `docker pull`) e sem nenhuma imagem; `instalar-offline.sh` conferiu as somas e carregou as 4 imagens com o digest do manifesto; `docker compose up -d --no-build --pull never` deixou os 6 serviços saudáveis, sem nenhuma imagem além das do pacote; `verificar_implantacao.py` pela imagem da plataforma **20/20**; a plataforma em execução não alcança a internet. **11/11 etapas** ([`ensaio-offline-20261221T211226Z.json`](../relatorios/testes/ensaio-offline-20261221T211226Z.json)). Às 20:35 UTC, com a imagem anterior à correção do relógio dos rastros, o mesmo ensaio já tinha dado 11/11; os três ensaios antes dele falharam no instalador, antes de subir qualquer coisa, e cada um mostrou um defeito do pacote (seção 3.14).
- **Pilha de desenvolvimento com as migrações 017, 018 e 019 sobre o banco em uso**, com a imagem final, em 2026-12-21 21:01–21:07 UTC (a primeira rodada, às 20:14–20:19, com a imagem anterior à correção do relógio dos rastros, deu os mesmos resultados; depois da migração, 1 organização, a principal, e 1884 objetos no destino padrão): `verificar_implantacao.py` **20/20** ([`verificacao-implantacao-20261221T210137Z.json`](../relatorios/testes/verificacao-implantacao-20261221T210137Z.json)); `verificar_funcoes.py --registros` **71/71** ([`verificacao-funcoes-20261221T210334Z.json`](../relatorios/testes/verificacao-funcoes-20261221T210334Z.json)); `verificar_isolamento.py --recriar` **13/13** ([`verificacao-isolamento-20261221T210525Z.json`](../relatorios/testes/verificacao-isolamento-20261221T210525Z.json)); `verificar_limites.py` **23/23** ([`verificacao-limites-20261221T210619Z.json`](../relatorios/testes/verificacao-limites-20261221T210619Z.json)).
- **Observabilidade com Prometheus, Grafana e Jaeger reais**, em 2026-12-21 19:11 UTC (`scripts/observabilidade_teste.py subir`, `verificar`, `descer`, com `AUTOSPDF_PORTA_GRAFANA=13000`): **15/15 etapas** ([`observabilidade-20261221T191121Z.json`](../relatorios/testes/observabilidade-20261221T191121Z.json)), com o rastro da requisição web à fila, ao trabalhador e ao núcleo, o painel com todas as consultas aceitas e o nome sentinela ausente de rastros e métricas.
- **Residência dos dados contra o MinIO real**, em 2026-12-21 19:46 UTC: `test_z_minio_real.py` e `test_y_residencia.py`, **13 passed** ([`residencia-minio-20261221T194655Z.xml`](../relatorios/testes/residencia-minio-20261221T194655Z.xml)), com a organização gravando num segundo balde por uma conta própria e a conta do destino padrão recebendo 403 nele.

- **Suíte completa**, em 2026-12-21 17:47 UTC, com os vários servidores (seção 3.13), no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 compilado da fonte MIT em `127.0.0.1:8180` e `pdfcraft-cli 0.23.1`: **744 passed, 0 failed, 10 skipped, 1 xfailed** em 655 s ([`pytest-20261221T174757Z.txt`](../relatorios/testes/pytest-20261221T174757Z.txt), JUnit `.xml` ao lado). Pulados: 5 do Keycloak real, 4 do MinIO real e 1 do Nextcloud real (instâncias de teste fora do ar); xfail: OCR no núcleo local sem Tesseract. Os 2 testes com processos reais (`test_z_servidores_processos.py`) rodam na suíte.
- **Dois servidores no Docker, em 2026-12-21 18:00–18:10 UTC**, com a imagem final ([`scripts/ensaio_conjunto.py`](../scripts/ensaio_conjunto.py) `subir`, `verificar` e `descer`): projeto `autospdf-c1` (banco, proxy em 9443, `compose.servidores.yaml`) e `autospdf-c2` (`compose.servidor-adicional.yaml`, sem banco nem proxy), volumes novos, objetos no MinIO de teste e o servidor 2 alcançando o 1 só pelas portas publicadas. **16/16 etapas** ([`verificacao-conjunto-20261221T180810Z.json`](../relatorios/testes/verificacao-conjunto-20261221T180810Z.json)):
  - 4 processos aptos (web e fila em cada servidor), mesma chave primária e mesmo destino S3;
  - 7 de 7 conexões ao banco pela rede com TLS; o banco recusa conexão sem TLS (`no pg_hba.conf entry ... no encryption`) e a plataforma do servidor 2 recusa quem não tem certificado da autoridade interna;
  - pelo proxy do servidor 1, com os dois atendendo: `verificar_implantacao.py` **20/20** e `verificar_funcoes.py` **70/70** ([`verificacao-funcoes-20261221T180538Z.json`](../relatorios/testes/verificacao-funcoes-20261221T180538Z.json)); a fila foi atendida pelos dois (35 e 40 trabalhos);
  - com a plataforma e o trabalhador do servidor 1 parados, só os do servidor 2 seguem no conjunto e `verificar_implantacao.py` dá **20/20** pelo mesmo endereço;
  - rotação da chave mestra: o comando para e aponta o servidor 2 enquanto ele não tem o arquivo; copiado o `chaves.json`, `--ativar` conclui, os 4 processos passam a gravar com a chave nova, 132 chaves de dados re-embrulhadas e nenhuma com a antiga; `verificar_implantacao.py` **20/20** depois;
  - métricas pelo proxy (no primeiro ensaio, 17:16–17:26 UTC, também 16/16: [`verificacao-conjunto-20261221T172638Z.json`](../relatorios/testes/verificacao-conjunto-20261221T172638Z.json)): `autospdf_servidores` com 4 ativos, 0 sem sinal e 0 inaptos;
  - na tela, a página Servidores não foi aberta: o navegador embutido recusa o certificado da autoridade interna do Caddy; ela é coberta pelos testes de interface e pela rota que o ensaio usa.
- **Pilha de desenvolvimento (servidor único) com a migração 016**, em 2026-12-21 16:53–16:58 UTC: `verificar_implantacao.py` **20/20**, com `servidores: ok` no `/pronto` ([`verificacao-implantacao-20261221T165322Z.json`](../relatorios/testes/verificacao-implantacao-20261221T165322Z.json)); `verificar_funcoes.py --registros` **71/71** ([`verificacao-funcoes-20261221T165522Z.json`](../relatorios/testes/verificacao-funcoes-20261221T165522Z.json)); `verificar_isolamento.py --recriar` **13/13** ([`verificacao-isolamento-20261221T165718Z.json`](../relatorios/testes/verificacao-isolamento-20261221T165718Z.json)); `verificar_limites.py` **23/23** ([`verificacao-limites-20261221T165818Z.json`](../relatorios/testes/verificacao-limites-20261221T165818Z.json)). Com a imagem final: `docker compose up -d --force-recreate` deixou 0 processos "sem sinal" (os antigos como substituídos), e `verificar_implantacao.py` **20/20** ([`verificacao-implantacao-20261221T181306Z.json`](../relatorios/testes/verificacao-implantacao-20261221T181306Z.json)).
- **Suíte completa com os objetos no MinIO** (`AUTOSPDF_TESTE_S3=1`), em 2026-12-21 15:24 UTC, com o armazenamento S3 (seção 3.12), no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 compilado da fonte MIT em `127.0.0.1:8180`, `pdfcraft-cli 0.23.1` e o MinIO RELEASE.2026-12-21T00-09-29Z de teste no ar: **722 passed, 0 failed, 6 skipped, 1 xfailed** em 416 s ([`pytest-s3-20261221T152420Z.txt`](../relatorios/testes/pytest-s3-20261221T152420Z.txt), JUnit `.xml` ao lado). O cabeçalho do relatório mostra o balde e o prefixo da sessão, e `test_armazenamento_cifrado_em_repouso` confere que o modo pedido é o modo em uso e que nada foi para o disco.
- **Suíte completa com os objetos no disco**, em 2026-12-21 15:31 UTC, mesmo ambiente: **722 passed, 0 failed, 6 skipped, 1 xfailed** em 405 s ([`pytest-20261221T153122Z.txt`](../relatorios/testes/pytest-20261221T153122Z.txt), JUnit `.xml` ao lado). Pulados nas duas: 5 do Keycloak real e 1 do Nextcloud real (instâncias de teste fora do ar); xfail: OCR no núcleo local sem Tesseract.
- **Docker com os objetos no MinIO, em 2026-12-21 15:16–15:25 UTC** (imagem da plataforma recompilada; MinIO ligado à rede `interna` por `scripts/minio_teste.py conectar`; sobreposição `build/dev/minio-teste/compose.s3.yaml`):
  - passagem como em [`instalacao.md`](instalacao.md), seção 4.10: com o sistema no ar e ainda em `local`, `copiar-objetos --de local --para s3` copiou e conferiu **1604 de 1604** objetos em 35 s; com a plataforma e o trabalhador parados, a segunda passada copiou **0** (1604 já existiam, todos conferidos); depois, `AUTOSPDF_ARMAZENAMENTO=s3`;
  - `verificar_implantacao.py`: **20/20 OK**, `/pronto` com `armazenamento: ok` ([`verificacao-implantacao-20261221T151835Z.json`](../relatorios/testes/verificacao-implantacao-20261221T151835Z.json));
  - `verificar_funcoes.py --registros`: **71/71 OK** ([`verificacao-funcoes-20261221T152016Z.json`](../relatorios/testes/verificacao-funcoes-20261221T152016Z.json));
  - `verificar_isolamento.py --recriar`: **13/13 OK**, com o trabalhador ainda sem saída para a internet e o arquivo lido do MinIO depois de recriar os contêineres ([`verificacao-isolamento-20261221T152218Z.json`](../relatorios/testes/verificacao-isolamento-20261221T152218Z.json));
  - prova de que os novos foram para o S3: o banco passou a ter 1730 objetos e o disco continuou com 1604; com a plataforma parada, `copiar-objetos --de s3 --para local` trouxe exatamente os **126** novos e conferiu os 1730;
  - de volta ao disco (compose normal, MinIO desligado da rede): `verificar_implantacao.py` **20/20 OK** ([`verificacao-implantacao-20261221T152400Z.json`](../relatorios/testes/verificacao-implantacao-20261221T152400Z.json)).
- **Suíte completa**, em 2026-12-21 08:41 UTC, com o login único e o SCIM (seção 3.11), no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 compilado da fonte MIT em `127.0.0.1:8180`, `pdfcraft-cli 0.23.1` e o Keycloak 26.8.3 de teste no ar: **709 passed, 0 failed, 1 skipped, 1 xfailed** em 447 s (pulado: o teste com Nextcloud real, instância de teste fora do ar; xfail: OCR no núcleo local sem Tesseract). Depois dos últimos ajustes (tela e CA vazia), `test_y_sso_oidc`, `test_y_sso_saml`, `test_y_scim`, `test_z_keycloak_real` e `test_interface_estatica`: **148 passed**.
- **Docker com o login único e o SCIM, em 2026-12-21 08:43–08:51 UTC:**
  - imagem da plataforma recompilada (`docker compose build plataforma`) com as dependências novas; migrações 014 e 015 aplicadas no banco existente;
  - `verificar_implantacao.py`: **20/20 OK**, com a etapa nova: nenhum provedor, senha para todos, metadados SAML 404 e `/scim/v2` 404 em formato SCIM pelo Caddy ([`verificacao-implantacao-20261221T084346Z.json`](../relatorios/testes/verificacao-implantacao-20261221T084346Z.json));
  - `verificar_funcoes.py --registros`: **71/71 OK** ([`verificacao-funcoes-20261221T084910Z.json`](../relatorios/testes/verificacao-funcoes-20261221T084910Z.json));
  - `verificar_isolamento.py --recriar`: **13/13 OK** ([`verificacao-isolamento-20261221T085035Z.json`](../relatorios/testes/verificacao-isolamento-20261221T085035Z.json)).
- **Suíte completa**, em 2026-12-21 07:08 UTC, com o editor livre de parágrafos (seção 3.10), no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 compilado da fonte MIT em `127.0.0.1:8180`, `pdfcraft-cli 0.23.1`, Tesseract 5.4.0 e o Nextcloud 31 de teste no ar: **619 passed, 0 failed, 1 xfailed** em 576 s ([`pytest-20261221T070822Z.txt`](../relatorios/testes/pytest-20261221T070822Z.txt), JUnit `.xml` ao lado). O xfail é o de sempre (`test_girar_automatico`: o núcleo local não tem Tesseract).
- **Docker com o editor livre de parágrafos, em 2026-12-21 07:29 UTC:**
  - imagens recompiladas com `docker compose up -d --build` (o Docker Desktop fechou logo depois; a pessoa usuária o reabriu e a pilha voltou com as imagens novas, conferidas pelo código do editor dentro da imagem);
  - `verificar_implantacao.py`: **19/19 OK** ([`verificacao-implantacao-20261221T072942Z.json`](../relatorios/testes/verificacao-implantacao-20261221T072942Z.json));
  - `verificar_funcoes.py --registros`: **71/71 OK**, com 4 checagens novas do editor: leitura só com contagens no trabalho, parágrafo inexistente recusado antes da fila (422), tamanho, negrito, cor, centro, texto e um apagado conferidos pelo pypdf, e a leitura recusada na versão nova (422); registros dos contêineres sem nomes nem conteúdo ([`verificacao-funcoes-20261221T073143Z.json`](../relatorios/testes/verificacao-funcoes-20261221T073143Z.json));
  - `verificar_isolamento.py --recriar`: **13/13 OK** ([`verificacao-isolamento-20261221T073322Z.json`](../relatorios/testes/verificacao-isolamento-20261221T073322Z.json));
  - `verificar_limites.py`: **23/23 OK** ([`verificacao-limites-20261221T073419Z.json`](../relatorios/testes/verificacao-limites-20261221T073419Z.json)).
- **Suíte completa**, em 2026-12-21 05:15 UTC, com o fechamento das etapas 1 e 2 e o AUT-03 (seção 3.9), no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 compilado da fonte MIT em `127.0.0.1:8180`, `pdfcraft-cli 0.23.1`, Tesseract 5.4.0 e o Nextcloud 31 de teste no ar: **601 passed, 0 failed, 1 xfailed** em 509 s ([`pytest-20261221T051557Z.txt`](../relatorios/testes/pytest-20261221T051557Z.txt), JUnit `.xml` ao lado). O `xfailed` é "endireitar páginas", que precisa do Tesseract **do núcleo** e só roda na imagem Docker. A rodada anterior, do mesmo código, teve 1 falha real, corrigida com teste (seção 3.9).
- **Suíte com o assistente de IA**, em 2026-12-21 01:25 UTC (seção 3.8): 562 passed, 0 failed, 1 xfailed com Python 3.12.10, núcleo Stirling 3.6.2 compilado da fonte MIT em `127.0.0.1:8180`, `pdfcraft-cli 0.23.1` e Tesseract 5.4.0 (dados por e eng): **562 passed, 0 failed, 1 xfailed** em 258 s ([`pytest-20261221T012530Z.txt`](../relatorios/testes/pytest-20261221T012530Z.txt), JUnit `.xml` ao lado). O `xfailed` é "endireitar páginas", que precisa do Tesseract **do núcleo** e só roda na imagem Docker.
  ```
  cd plataforma && ../.venv/Scripts/python -m pytest testes -v -p no:cacheprovider -W ignore::DeprecationWarning -rxXs
  ```
- **Docker com o fechamento das etapas 1 e 2 e o AUT-03, em 2026-12-21 05:29 UTC:**
  - imagens recompiladas com `docker compose up -d --build` (migrações 011 a 013 aplicadas no banco existente; `segno` na imagem da plataforma);
  - `verificar_implantacao.py`: **19/19 OK** ([`verificacao-implantacao-20261221T052900Z.json`](../relatorios/testes/verificacao-implantacao-20261221T052900Z.json));
  - `verificar_funcoes.py --registros`: **67/67 OK**, com 7 checagens novas: informação oculta (só contagens), acessibilidade verificada e corrigida, texto substituído só na página pedida, destaque com autor, caixa de texto e políticas desligadas numa instalação nova, só a administração altera ([`verificacao-funcoes-20261221T053036Z.json`](../relatorios/testes/verificacao-funcoes-20261221T053036Z.json));
  - `verificar_isolamento.py --recriar`: **13/13 OK** ([`verificacao-isolamento-20261221T053236Z.json`](../relatorios/testes/verificacao-isolamento-20261221T053236Z.json));
  - `verificar_limites.py`: **23/23 OK**, sondas com 512 MiB de memória e 256 MiB de `/tmp` ([`verificacao-limites-20261221T053327Z.json`](../relatorios/testes/verificacao-limites-20261221T053327Z.json)).
- **Docker com o assistente de IA, em 2026-12-21 03:13 UTC:**
  - imagens recompiladas com `docker compose up -d --build`; a da plataforma traz o SDK `anthropic` 2.23.0, e o assistente sobe desligado, com o *secret* `ia_chave` vazio montado;
  - `verificar_implantacao.py`: **19/19 OK**, inclusive a checagem nova (o assistente responde 404 `ia_desativada`);
  - `verificar_funcoes.py --registros`: **60/60 OK**;
  - `verificar_isolamento.py --recriar`: **13/13 OK**.
- **Suíte anterior**, em 2026-12-20 23:46 UTC: 535 passed, 0 failed, 1 xfailed ([`pytest-20261220T234602Z.txt`](../relatorios/testes/pytest-20261220T234602Z.txt)). Uma rodada pouco antes teve 2 falhas que não se repetiram (`test_rotacao_de_chave_mestra` e `test_token_e_limites`, WinError 10053); causa não identificada.
- **Docker anterior, conectores Google e Microsoft, em 2026-12-20** (imagens recompiladas com o código da seção 3.7; integrações sem aplicativo OAuth, como numa instalação nova):
  - pós-implantação **18 de 18**, com a checagem nova: Google Drive e Microsoft desligados e autorização recusada (404) ([`verificacao-implantacao-20261220T233918Z.json`](../relatorios/testes/verificacao-implantacao-20261220T233918Z.json));
  - funções **60 de 60** ([`verificacao-funcoes-20261220T234056Z.json`](../relatorios/testes/verificacao-funcoes-20261220T234056Z.json));
  - isolamento **13 de 13**, com os contêineres recriados ([`verificacao-isolamento-20261220T234230Z.json`](../relatorios/testes/verificacao-isolamento-20261220T234230Z.json));
  - registro do proxy conferido à mão: um retorno OAuth com `code` e `state` aparece como `/api/v1/integracoes/google/retorno?***` e um link externo como `/l/***`; nem o proxy nem a plataforma gravaram os valores.
- **Docker, revisão de OCR, em 2026-12-20** (imagens recompiladas com o código da seção 3.6; Tesseract 5.5.0 com por, eng e spa na imagem da plataforma):
  - pós-implantação **17 de 17** ([`verificacao-implantacao-20261220T223930Z.json`](../relatorios/testes/verificacao-implantacao-20261220T223930Z.json));
  - funções **60 de 60**, com as 3 checagens novas do OCR: leitura de uma página digitalizada (6 palavras, confiança média de 95%, sem o texto no resultado), recusa da leitura em outra versão e revisão aplicada com a correção pesquisável e a palavra removida, conferidas; registros dos contêineres sem nomes nem conteúdo ([`verificacao-funcoes-20261220T224111Z.json`](../relatorios/testes/verificacao-funcoes-20261220T224111Z.json));
  - isolamento **13 de 13**, com os contêineres recriados ([`verificacao-isolamento-20261220T224252Z.json`](../relatorios/testes/verificacao-isolamento-20261220T224252Z.json)).
- **Docker, lote 3, em 2026-12-20** (imagens recompiladas com o código da seção 3.5):
  - pós-implantação **ok** ([`verificacao-implantacao-20261220T213704Z.json`](../relatorios/testes/verificacao-implantacao-20261220T213704Z.json));
  - funções **57 de 57**, com as 17 checagens novas: cores com o texto mantido, inverter tudo, efeito de digitalização, remover, extrair e acrescentar imagens, separar fotos, carimbo, marca d'água com imagem, propriedades, PDF/A de ida e volta, JavaScript, fontes, renomear, comentários e remover assinatura digital ([`verificacao-funcoes-20261220T214545Z.json`](../relatorios/testes/verificacao-funcoes-20261220T214545Z.json)). A primeira rodada deu 56 de 57 ([`verificacao-funcoes-20261220T213830Z.json`](../relatorios/testes/verificacao-funcoes-20261220T213830Z.json)): o núcleo do Docker recortava a linha de texto da página como uma terceira "foto" (524 × 29 px), o que o núcleo local não faz. Corrigido com teste (seção 3.5);
  - isolamento **13 de 13**, com os contêineres recriados ([`verificacao-isolamento-20261220T214725Z.json`](../relatorios/testes/verificacao-isolamento-20261220T214725Z.json)).
- **Docker Compose, em 2026-12-20** (Docker Desktop, motor Linux), com as imagens recompiladas do código da seção 3.3 e os seis serviços no ar:
  - pós-implantação **17 de 17** ([`verificacao-implantacao-20261220T190811Z.json`](../relatorios/testes/verificacao-implantacao-20261220T190811Z.json));
  - funções **40 de 40**, agora com as divisões, as conversões para PDF (com iscas para arquivo do sistema, serviço interno e script em cada formato), as exportações, o cabeçalho e rodapé e a detecção de campos, além do que já conferia, inclusive os registros dos contêineres ([`verificacao-funcoes-20261220T190922Z.json`](../relatorios/testes/verificacao-funcoes-20261220T190922Z.json));
  - isolamento **13 de 13**, com todos os contêineres recriados e os dados intactos ([`verificacao-isolamento-20261220T191056Z.json`](../relatorios/testes/verificacao-isolamento-20261220T191056Z.json)).
- **Interface, no navegador (2026-12-20)**, com contas sintéticas em `scripts/dev_local.py`. Conferência manual, sem teste automatizado de navegador:

| Tela | Resultado |
|---|---|
| Marcadores (editor em árvore e navegação), tarja por área com o mouse e verificação automática, comparação, organizar páginas arrastando, metadados | OK |
| Comentários, assinatura visual desenhada, imagens → PDF, exportação para Word (arquivo gerado; botão de baixar não acionado) | OK |
| Automatizar (editor, execução), lote em 2 arquivos, pasta monitorada | OK |
| Renomear, mover, painel de uso, troca obrigatória de senha, redefinir senha | OK |
| Tema escuro (Administração) e largura de celular (390 px: ferramentas, arquivos, uso) | OK |
| Lote 1: preencher, criar e editar campos, recortar, tamanho personalizado, anexar, renomear, excluir e extrair anexos, portfólio, Bates, envio de TXT e CSV, recusa de DOC; tema escuro; preencher em 375 px | OK |
| Lista de arquivos com 751 itens: carregar mais, total, busca no servidor, pastas, filtro por quem compartilhou; seleção mantida ao buscar, trocar de pasta, renomear, mover, excluir, enviar e unir; resultado fora da página carregada abre pelo painel e pela Atividade; falha de rede; tema escuro e 375 px | OK |
| Lote 2: envio de e-mail com aviso de imagem externa, detectar e criar campos, cabeçalho e rodapé com cor e data, folha separadora, PDF para Excel, aviso de passo que gera vários arquivos no editor de automações, aviso do SVG com texto; tema escuro, tema claro e 375 px | OK |
| Lote 2, conferência final: dividir por número de páginas, por capítulos e em seções; PDF para Excel, CSV, PowerPoint, HTML, XML, EPUB e CBZ (arquivos gerados; botão de baixar não acionado); envio de HTML, Markdown e CBZ, com aviso de imagem externa e recusa de EPUB falso; tema escuro | OK |
| Revisão de OCR: leitura de PDF digitalizado, página com as caixas por confiança, corrigir clicando na caixa, remover e restaurar, aplicar (versão nova conferida), revisão só para consulta depois de aplicar, reabrir pela Atividade, página 2; tema escuro e 375 px | OK, depois da correção da seção 3.6 |
| Lote 3: adicionar imagem (envio, prévia, só na página 1, conferido), mostrar JavaScript e propriedades com o relatório completo, renomear pelo título e Desfazer, substituir cores (campos conforme o modo e aviso de função desativada no núcleo local), extrair imagens em ZIP | OK, depois das correções da seção 3.5 |
| Conectores (com `dev_local.py --nuvem-simulada`): Google Drive e OneDrive nas Fontes e nas abas, conectar pela página de consentimento simulada e voltar logado, recusar (nada conectado), navegar por pastas e pela biblioteca do SharePoint, importar PDF, Documento Google e `.docx` como PDF (origem gravada), arquivo não suportado desativado, enviar cópia com seletor de pasta e confirmação, desconectar, rótulos no histórico; 1280 px e 375 px | OK, depois de 4 ajustes de tela (seção 3.7) |
| Assistente de IA (com `dev_local.py --ia-simulada local` e `externo`): perguntar com citação conferida e clique que leva à página, documento longo com intervalos sugeridos que preenchem o campo, confirmação a cada envio externo, propor e executar passos (versão nova), proposta em PDF assinado com o botão travado até marcar a ciência, sugerir nome e pasta e aplicar os dois, botão na barra do visualizador; 1280 px | OK, depois de 5 ajustes (seção 3.8) |
| Cadastrar certificado e assinar com ele; tabela de assinaturas de um PDF assinado | **não conferido**: a ferramenta de navegador recusou enviar o `.p12` de teste. A API está coberta por `test_e_assinatura.py` |

  Capturas em [`relatorios/interface/`](../relatorios/interface/) (10 a 36).

### 3.1 Lote 1 de integração (2026-12-20)

- **Incorporado:** Office → PDF (PDF-19), layout de páginas (PDF-26), formulários (PDF-28, falta detectar campos), anexos e portfólio (PDF-29) e Bates contínua pelo PdfCraft (PDF-34, falta cabeçalho e rodapé). De 31 para 52 operações no catálogo, todas na tela, na API e, quando cabe, nas automações.
- **Corrigido no sigilo:** o proxy gravava no registro de acesso o nome de cada arquivo baixado. O defeito era anterior ao lote e apareceu no verificador novo ([`…165445Z.json`](../relatorios/testes/verificacao-funcoes-20261220T165445Z.json)). Quem já tem o ambiente no ar precisa recriar o proxy: `docker compose up -d --force-recreate proxy`. Registros antigos continuam com os nomes até serem descartados, o que acontece quando o contêiner é recriado.
- **Achado no lote e corrigido em seguida:** a lista de arquivos mostrava só os 500 mais recentes e não avisava (seção 3.2).

### 3.2 Lista de arquivos em páginas (2026-12-20)

- **Defeito:** com mais de 500 arquivos, os mais antigos sumiam da lista sem aviso, o número mostrado parecia o total e a busca não os encontrava. O teste novo, com uma conta de 620 arquivos, falhou antes da correção ("faltam 120 arquivos na resposta e nada avisa").
- **Servidor:** `GET /api/v1/arquivos` informa `total` e `proximo`. `POST /api/v1/arquivos/listar` procura por nome, pasta e dono, com os filtros no corpo, e `GET /api/v1/arquivos/resumo` dá as contagens por pasta e por pessoa. A permissão é conferida na própria consulta, inclusive para os totais (ADR 36).
- **Tela:** 100 por vez, com "Mostrando 100 de 620 arquivos" e "Carregar mais"; busca e pastas valem para todos os arquivos.
- **Busca sem acentos:** "peticao" acha "Petição", e o contrário também. Usa funções nativas do PostgreSQL, sem extensão; em 100 mil nomes de teste levou 0,6 s.
- **"Selecionar todos":** marca a lista inteira da busca, pasta ou pessoa em vista, inclusive o que a grade não carregou. Conferido na tela com 669 arquivos: troca de busca no meio, queda de rede e lote com arquivos fora da grade. Acima de 100, a tela avisa o limite por execução e o painel mostra os 100 primeiros.
- **MCP:** `listar_arquivos` avisa quando a lista é parcial e aceita `cursor` para continuar.
- **Testes:** [`test_n_listagem.py`](../plataforma/testes/test_n_listagem.py) (42) e um em `test_interface_estatica.py`, que impede filtros na URL.

### 3.3 Lote 2 de integração (2026-12-20)

- **Incorporado:** divisão avançada (PDF-27), demais conversões (PDF-25), detectar campos (fecha PDF-28) e cabeçalho e rodapé (fecha PDF-34). De 52 para 64 operações no catálogo, mais o envio de HTML, Markdown, e-mail, SVG, EPUB e CBZ.
- **Entradas não confiáveis:** os testes sobem um servidor-armadilha e um arquivo local, e provam que nenhum formato busca recurso externo, lê o disco ou roda script. No Docker, o verificador repete com iscas para `/etc/passwd` e para o serviço interno do núcleo.
- **O que o núcleo fazia mal e a plataforma contorna** (ADRs 37 a 39): divisão por tamanho acima do limite, capítulos sem as páginas iniciais, valores trocados na planilha, e-mail sem endereços e com a hora em outro fuso.
- **Achado no Docker:** no SVG, o núcleo desenha as letras como traços. O texto aparece, mas a busca e a tarja por termo não o encontram até passar pelo OCR. Agora a tela avisa, e o verificador confere pelo OCR ([`verificacao-funcoes-20261220T184328Z.json`](../relatorios/testes/verificacao-funcoes-20261220T184328Z.json), antes do ajuste).
- **Achado na conferência final:** ao gerar EPUB, o núcleo retira os cabeçalhos e rodapés que se repetem nas páginas. O corpo fica inteiro e a conferência apontava as palavras que faltavam, mas a ferramenta não avisava antes. Agora avisa. Nas outras conversões para texto e documento, nada some.
- **Testes:** [`test_o_divisao.py`](../plataforma/testes/test_o_divisao.py), [`test_p_entradas.py`](../plataforma/testes/test_p_entradas.py), [`test_q_exportacoes.py`](../plataforma/testes/test_q_exportacoes.py) e [`test_r_pdfcraft.py`](../plataforma/testes/test_r_pdfcraft.py). Limites em [`lacunas.md`](lacunas.md), seção 5.

### 3.33 Jurisprudência dos tribunais e atos oficiais (2026-12-28)

Amplia a seção 3.30 (VER-01, ADR 110; endereços e motivos em [`instalacao.md`](instalacao.md), seção 4.8.3). O pedido era conferir nos sites dos tribunais que têm captcha ou Cloudflare.

- **O que mudou para quem usa:** com a internet ligada, o relatório passa a conferir as ações de controle concentrado e os paradigmas de tema na pesquisa do STF, as resoluções e os provimentos do CNJ, as normas do Banco Central e do CMN e leis estaduais. Com a opção de processos marcada, confere os outros julgados do STF pela classe e pelo número e procura o número na pesquisa do próprio tribunal em 14 tribunais de justiça (eram 3), nos TRFs da 2ª à 6ª Região, na TNU, no TST e nos TRTs. Quando o site não serve a um programa, o relatório leva à página da pesquisa de cada tribunal, e não mais à página inicial dele.
- **Nenhum captcha é contornado.** Os sites foram perguntados com a identificação do programa. Os que pedem captcha, proíbem robôs ou recusam o programa ficaram de fora, e o diário do CNJ responde por eles.
- **Sites de verdade**, em 2026-12-28, pela rede do próprio serviço, com processos públicos: as pesquisas de 18 tribunais, com até três processos que existem e um que não existe em cada uma. Acharam os que existem e não acharam os outros. No TJTO, depois de algumas consultas seguidas, o site pediu um desafio e o programa parou; após o intervalo, o leitor final achou o acórdão. Também o STF (6 perguntas), o CNJ, o Banco Central e o LexML (16). A prova achou e corrigiu: ementa de processo em segredo que saía (TJRR), processo só com decisão de um relator dado como inexistente (TJRR e TJTO), turma recursal lida como 1º grau e conexão instável no TJAC.
- **O teste achou um vazamento antes da entrega:** numa ementa que contém a palavra "ementa", o corte passava do ponto e levava o nome da parte.
- **Testes** em `test_z_verificacao_tribunais.py`, com respostas inventadas na forma de cada site. Suíte completa sem o núcleo local: 6.381 passed, 1.715 skipped e 35 failed; as mesmas 35 falham no `main` sem esta mudança, porque nesta máquina faltam o núcleo Stirling e o PdfCraft.
- **Falta:** rodar o leitor do Falcão no site, depois que a cota do dia voltar (pendência 25), e as fontes novas no servidor.

### 3.32 O relatório da verificação em PDF e em `.md` (2026-12-28)

O usuário pediu um visual melhor para o relatório em PDF de “Verificar prompts, jurisprudência e leis”, com todos os campos que na tela ficam recolhidos, e depois um arquivo `.md` do mesmo relatório, para enviar a uma IA (ADR 109).

- **A falha, reproduzida:** com um documento fictício de 4 páginas, o PDF trazia as citações e o que a fonte diz, mas não o texto escondido inteiro nem a imagem da página de cada trecho. Essas duas partes só existem na tela depois de um clique.
- **PDF:** a folha agora é feita para o papel. Traz a identificação do documento, um quadro com as respostas, cada achado com o texto inteiro e a página com o lugar contornado, cada citação com o que a fonte diz, a revisão, o que ficou de fora e o que foi lido. O título da impressão não leva o nome do documento.
- **`.md`:** botão “Baixar em .md para IA”, no relatório. Tem o mesmo conteúdo, menos as imagens. O relatório transcreve ordens para IA, e por isso todo texto que veio do documento vai marcado como dado.
- **Conferido no navegador** (Chrome e Firefox, sem janela): temas claro e escuro, documento sem achados, texto colado, servidor sem as imagens, e um relatório de 300 achados, 5.000 citações e 500.000 letras escondidas, que deu 1.418 páginas e ficou pronto para imprimir em 13 segundos. Captura: [`69-relatorio-da-verificacao-em-pdf.jpg`](../relatorios/interface/69-relatorio-da-verificacao-em-pdf.jpg).
- **Revisão independente do código:** oito falhas, corrigidas com teste. No `.md`, o nome da citação e a observação do programa podem repetir palavras do documento e estavam fora da parte marcada como dado; um trecho com mais de cem mil crases impedia o arquivo, sem aviso; alguns caracteres invisíveis passavam sem marca; e faltava dizer quantos trechos não couberam na lista. No papel, letra miúda demais era dada como fora da folha, e uma página sem medida conhecida podia receber o contorno no lugar errado. Nos dois, faltava a leitura do trecho escrito com letras de outro alfabeto. Uma segunda revisão montou oito documentos hostis (texto, Markdown, HTML, JSON, Word e PDF) e quarenta aleatórios: nada escrito neles saiu da parte marcada. Ela achou só que o texto da fonte oficial ficava fora, e uma ementa pode transcrever uma ordem dessas; agora ele vai dentro.

### 3.31 As opções de cada ferramenta, imprimir e compartilhar (2026-12-27)

O usuário comparou as duas telas e perguntou por que o “Comprimir” não tinha as opções do Stirling, a começar pelo tamanho desejado, e onde estavam imprimir e compartilhar. A resposta: a matriz de paridade media ferramentas, e não opções. “Comprimir” estava validado com dois dos campos do núcleo, imprimir não existia e compartilhar ficava no fim da gaveta de detalhes. A comparação foi refeita opção por opção. De 196 opções, 107 já existiam ou entraram na primeira leva, 7 entraram depois da conferência, e as outras 82 ficaram de fora, com o motivo na seção 6 de [`lacunas.md`](lacunas.md). Decisões: ADRs 93 a 108.

**O que entrou**

- **Comprimir** (ADR 93): por qualidade, com o que cada nível faz, ou até caber num tamanho em MB ou KB; tons de cinza; preto e branco puro, em que a folha digitalizada continua nítida e pesa pouco; abertura mais rápida pela internet. Se não reduzir, nada é gravado.
- **Imprimir, compartilhar e baixar** (ADR 94): no menu do arquivo, no alto dos detalhes, em cada versão e na barra do visualizador. Ctrl+P imprime o PDF aberto.
- **Lista de arquivos** (ADR 96): baixar vários num ZIP, mover, compartilhar e excluir vários, duplicar, cinco ordens, vista em lista, Shift+clique, Ctrl+A e Delete; quantas vezes cada link externo foi baixado.
- **Visualizador** (ADRs 97 e 103): procurar no texto; selecionar o texto na página e, dali, copiar, tarjar, destacar, sublinhar, riscar ou pôr um link; ajustar à largura ou à página, zoom de 25% a 400%, girar a vista, duas páginas lado a lado, anexos, modo leitura e atalhos de teclado.
- **Páginas** (ADR 98): índice e ordem na união, cópias, livreto em frente e verso ou de um lado, grade livre e margem nas várias por folha, seções só nas páginas escolhidas, recorte por medidas, páginas em branco guardadas à parte.
- **Proteção** (ADR 99): tarjar CPF, CNPJ, e-mail, telefone, processo, CEP e cartão; tarjar páginas inteiras; cinco restrições a mais na senha; metadados já preenchidos, com apagar campo a campo; cor e espaço da marca d'água.
- **Escrever na página** (ADR 100): fonte, cor, margem e páginas na numeração; posição, fonte, tamanho e margem na Bates; carimbo com data, hora, página e nome do arquivo, textos prontos e o lugar marcado com um clique; carimbo de QR Code; imagem girada; remover comentários; cores para gráfica (CMYK).
- **Conversões** (ADR 101): PDF/A conferido; imagens de até 500 pontos por polegada, em TIFF ou numa só; CSV único; mensagem do Outlook (.msg) e anexos de e-mail; TIFF na entrada e um PDF para cada imagem; limpeza e espanhol no OCR.
- **Assinaturas e comparação** (ADRs 102 e 104): a imagem da assinatura em várias páginas, com fundo tirado da foto, espessura, desfazer, iniciais e letra cursiva; assinar no celular, por QR Code, e receber a imagem no computador; certificado com rubrica no carimbo, área desenhada ou campo que o PDF já tem; comparação pela aparência das páginas; clarear ou escurecer uma digitalização.
- **Automações** (ADR 105): levar uma automação para outra instalação num arquivo, sem senhas nem termos de tarja, e cinco modelos prontos.
- **Envio** (ADR 106): abrir um ZIP e escolher se as pastas dele são mantidas; imagens WebP, GIF e BMP.
- **Formulário e comentário sem desenho próprio** (ADR 107): os valores de um formulário preenchido e os comentários aparecem mesmo quando o programa que os gravou não fez o desenho.

**Defeitos antigos achados no caminho, e corrigidos**

- comentário, carimbo, campo e selo continuavam legíveis por cima da tarja, e o dado podia continuar nas propriedades, no formulário e na descrição de figuras: **resultados antigos de “Tarjar áreas” e “Tarjar texto” devem ser verificados de novo**;
- “Tarjar texto” por termo não dizia se achou nem se sobrou, e um termo com acento, guardado de outro jeito no arquivo, ficava legível;
- “Proteger com senha” aceitava restrição sem senha de permissões, e nenhum leitor a respeitava;
- em PDF que tem só senha de permissões, “Metadados” e “Sanitizar” falhavam, e “Remover senha” deixava as restrições, com uma senha nova que ninguém conhecia;
- em página girada ou recortada, tarja, carimbo, imagem e assinatura visual saíam espremidos, deitados ou fora do lugar; em página com escala própria (UserUnit), também o desenho à mão, o parágrafo editado e o campo detectado por IA;
- “Remover páginas em branco”, e outras que copiam páginas, perdiam a medida e o giro guardados no grupo de páginas; ela também podia tirar página que só tem desenho;
- “Redimensionar páginas” apagava links, marcadores e anexos sem dizer, mesmo de um PDF que já estava no tamanho pedido;
- formulário preenchido sem o desenho dos campos: o visualizador não mostrava os valores, “Comparar” dizia “iguais” com valores diferentes, e “PDF para texto” saía sem eles;
- a confirmação para mexer num arquivo assinado valia também para outro arquivo, escolhido depois dela;
- uma chave de API, ou um compartilhamento, que vencia enquanto o servidor juntava as partes de um arquivo grande ainda deixava gravar: a validade era conferida pela hora em que a gravação começou;
- duas conferências não comparavam nada e davam o resultado como certo;
- “Endireitar páginas” não acertava folha digitalizada, só a imagem limpa dos testes: a que estava de lado ficava como estava, a que estava de cabeça para baixo no meio de folhas certas era dada como certa, e uma folha certa com carimbo do tribunal na margem era deitada. Agora a folha digitalizada é lida para saber o lado (ADR 108). Medido no Docker com 20 folhas sintéticas de 105 e 160 DPI, cada uma nas quatro posições: 76 certas, 4 em dúvida (letra miúda, 105 DPI) e nenhuma errada; outras 5 a 84 DPI ficaram todas em dúvida, com aviso;
- das 21h à meia-noite, algumas datas saíam com o dia seguinte, porque os contêineres andam em UTC: “Criado em” e “Modificado em”, em “Propriedades do PDF”, e o nome da equipe excluída pelo provedor de login. Agora é sempre o dia de Brasília;
- a opção do livreto para virar pela borda curta trocava as metades da folha em vez de girar o verso;
- a biblioteca que o PdfCraft usa para JPEG progressivo leu com erro 355 de 600 fotos boas, 142 delas sem avisar: a conversão para preto e branco usa outra.

**Revisão antes de entregar.** Revisores independentes leram cada parte. A junção foi revista de novo, com outro revisor tentando derrubar cada achado: 17 confirmados e 1 derrubado. As sete opções que entraram depois da conferência passaram pela mesma revisão, com mais 29 achados. A do “Endireitar páginas” teve três rodadas, com 14, 11 e 7 achados, e foi reescrita: um carimbo não prova mais o lado de uma folha, e um teste confere 400 combinações de lado, giro, carimbo e tamanho da imagem. Cada correção tem teste, visto falhar antes.

**Procedência.** Uma busca ampla feita por um dos leitores do código do Stirling alcançou a pasta restrita e mostrou duas linhas (uma importação e o nome de uma classe). O arquivo não foi aberto, e nada dele foi usado.

**Conferido no navegador**, com mouse e teclado de verdade e dados fictícios, em 1440, 1024, 768, 390 e 320 px, claro e escuro: 43 formulários; o visualizador num roteiro de 12 passos, com páginas giradas, recortadas, digitalizadas, um PDF de 1.200 páginas e outro com senha; a lista, as janelas de envio, os desenhos, a assinatura, o relatório de diferenças e o editor de automações; e, depois, a seleção de texto, o ZIP, as imagens novas, os modelos de automação e a assinatura vinda do celular, com o celular imitado. Achado e corrigido ali: Ctrl+A e Delete não respondiam depois de um clique num arquivo; a lista não dizia quantos estavam marcados em tela estreita; títulos cortados; “all” nos campos de páginas; a miniatura de PDF com senha contava como falha do servidor; a faixa da seleção mudava de altura durante o arrasto. Imprimir foi conferido no Chrome, no Edge e no Firefox. Capturas: [`59`](../relatorios/interface/59-comprimir-ate-um-tamanho.jpg) (comprimir), [`60`](../relatorios/interface/60-visualizador-procura.jpg) (procura), [`61`](../relatorios/interface/61-acoes-em-varios-arquivos.jpg) (vários arquivos), [`62`](../relatorios/interface/62-menu-imprimir-e-compartilhar.jpg) (imprimir e compartilhar), [`63`](../relatorios/interface/63-tarjar-por-tipo-de-dado.jpg) (tarja por tipo), [`64`](../relatorios/interface/64-comparar-pela-aparencia.jpg) (comparação), [`65`](../relatorios/interface/65-lista-no-celular.jpg) (lista no celular), [`66`](../relatorios/interface/66-tela-principal.jpg) (tela principal), [`67`](../relatorios/interface/67-selecionar-texto-na-pagina.jpg) (seleção de texto) e [`68`](../relatorios/interface/68-abrir-um-zip.jpg) (ZIP).

- **Suíte completa:** **7.893 passed, 0 failed, 18 skipped, 1 xfailed**, em 2026-12-28, das 04h13 às 04h41 UTC, com o núcleo local, em três partes e o fluxo da primeira entrega à parte (`pytest-20261228T041329Z-*`). A rodada anterior, das 02h51, tinha 2 falhas, as duas nos testes: um guardava a data antes da meia-noite, e o outro esperava a linha antiga do `Dockerfile`. Os pulados pedem serviços à parte (Nextcloud, MinIO, Keycloak e token de teste) ou permissão que o computador não dá.
- **Roteiro do servidor:** `verificar_funcoes.py --registros` tem 119 checagens e passou inteiro em 2026-12-28 no Docker, com as imagens novas, em duas instalações de ensaio: uma atualizada por cima (02h03 UTC) e, já com o código final, outra nova e vazia (04h03 UTC) ([relatório](../relatorios/testes/verificacao-funcoes-20261228T041157Z.json)): OCR em espanhol e com limpeza, CMYK, qpdf e preto e branco incluídos. A primeira tinha sido criada com a versão anterior: 16 versões de arquivo antigas saíram com o mesmo SHA-256, e a auditoria continuou íntegra. Na primeira rodada, uma checagem falhou, a de endireitar uma folha digitalizada: era defeito da função, corrigido no ADR 108. Na segunda, falhou a checagem nova do mesmo assunto, porque o roteiro montava errado o lote de teste; com ele corrigido, a terceira passou inteira.
- **Atualização de uma instalação em uso:** um banco criado e usado pela versão anterior (48 tabelas, 700 versões de arquivo, 8 envios pelo celular, automações, pedidos de assinatura) recebeu as migrações 030 a 032. Nenhuma tabela mudou de conteúdo, a cadeia da auditoria continuou íntegra, 32 arquivos antigos abriram com o mesmo SHA-256 e a assinatura pelo celular funcionou nele. Conferido em 2026-12-27, com o PostgreSQL 16.2 dos testes.
- **Ensaio num servidor Linux**, na versão `a1347c3` pública, informado pela sessão do servidor em 2026-12-28 (instalação de teste, dados sintéticos): implantação 20/20, funções 119/119 e isolamento 13/13; as três migrações entraram num banco da versão anterior com dados, com as contagens iguais antes e depois; a volta para a versão anterior com o banco já migrado passou, 20/20; OCR de 400 páginas certo; PDF de 575 MB e 3.000 páginas, 12/12 (OCR 2.930 s, comprimir 671 s). Com 150 MB, todas as operações: **92 etapas certas e 1 falha**, que era do roteiro: “Remover comentários e marcações” recebia um PDF sem comentário e respondia, com razão, que não havia o que remover. Agora ela recebe o resultado de “Anotar”, e um teste passa uma miniatura do PDF do ensaio por todas as operações da lista. Conferido no Docker com 150 MB ([relatório](../relatorios/testes/verificacao-arquivo-grande-20261228T141022Z.json)).
- **Repetido na versão `6046664`**, informado pela sessão do servidor no mesmo dia, **sem nenhuma falha**: todas as operações com 150 MB (93 etapas, 998 s) e com 600 MB (94 etapas, 3.399 s); PDF de 575 MB e 3.000 páginas, 12/12 (OCR 2.981 s, com as 3.000 páginas certas; comprimir 668 s); implantação 20/20, funções 119/119, isolamento 13/13 e OCR de 400 páginas certo. Medidas com 600 MB pela primeira vez: remover comentários (17 s), carimbo com QR Code (15 s), clarear ou escurecer digitalização (11 s) e verificar prompts, jurisprudência e leis (6 s); o “Comprimir” do roteiro pede um tamanho impossível de alcançar, que é o pior caso. Pico de memória com 600 MB, sem o cache de disco: plataforma 380 MB, trabalhador 2.754, núcleo 6.251 e verificador 150; nenhum reinício nem morte por falta de memória. PDF para HTML e XML e o Office foram recusados antes de começar, como previsto, por passarem do limite menor deles. A versão foi instalada na definitiva em 2026-12-28, com cópia de segurança antes e as contagens do banco iguais antes e depois. **Não medido:** assinatura com certificado num arquivo desse tamanho.
- **Falta conferir:** num aparelho de verdade, imprimir, assinar e selecionar texto com o dedo; o livreto numa impressora; o QR Code com a câmera; uma mensagem .msg gravada pelo Outlook (pendência 24).

### 3.30 Verificar prompts, jurisprudência e leis (2026-12-26)

Uma ferramenta nova, **Verificar prompts, jurisprudência e leis** (VER-01, ADR 92; [`instalacao.md`](instalacao.md), seção 4.8.3). Ela lê um arquivo da plataforma, um arquivo do computador ou um texto colado, e responde a duas perguntas: há ordem para IA neste documento, à vista ou escondida? As súmulas, os temas, as leis e os processos citados existem e dizem o que o documento diz? Não altera nada, e só quem pediu vê o relatório.

- **Ordens para IA:** o leitor de cada formato diz o que a pessoa vê e o que só um programa lê, e por quê (letra branca, modo invisível, letra que a fonte não desenha, atrás de imagem, fora da página, camada desligada, texto oculto do Word e do HTML). Quando não dá para saber, como na fonte que pode mostrar uma letra e gravar outra, o relatório diz isso em vez de acusar. A busca soma sinais na mesma frase, em vez de procurar frases prontas, e lê também o texto sem os disfarces. O texto escondido aparece no relatório mesmo sem ordem reconhecida, e inteiro.
- **Citações:** o programa leva as súmulas do STJ e do TST, os temas repetitivos do STJ, o texto de 147 leis federais e uma cópia do Banco Nacional de Precedentes do CNJ (súmulas e temas do STF, temas do TST e da TNU, IRDR, IAC e súmulas de 11 tribunais: 5.948 precedentes), com a data de cada tabela. O texto citado entre aspas é comparado com o oficial. Só é “não pode existir” o que tem prova: dígito do processo errado, artigo depois do último. A súmula ou o tema que o documento não diz de que tribunal é sai com os que têm aquele número e o texto de cada um.
- **Revisão do texto:** com as citações vão as sobras de rascunho: campo por preencher, data que não existe ou que ainda não chegou, resposta de IA colada, marcação esquecida. São só para revisar e não dizem quem escreveu.
- **Internet, desligada por padrão:** um serviço separado pergunta ao Senado, ao normas.leg.br, aos dados abertos do STJ, ao Banco Nacional de Precedentes do CNJ (Pangea) e, pelo número do processo, ao TJDFT, ao TJPR, ao TJSP e ao diário do CNJ. Só sai o identificador da citação; o número de processo, só com a opção marcada em cada pedido.
- **Assistente de IA:** antes de ler páginas com texto que ninguém vê, com ordem reconhecida ou não, para e pede confirmação. O nome do arquivo passa a ir ao modelo como dado, e não junto das instruções.
- **Busca de ferramentas:** as que têm o termo no nome aparecem primeiro, sugestão do ensaio no servidor.

**Revisão antes de entregar.** Revisores independentes procuraram falhas em cada parte, e outros conferiram cada correção tentando quebrá-la: mais de 260 pontos em oito rodadas, corrigidos com teste visto falhar antes, ou aceitos e escritos em [`lacunas.md`](lacunas.md). Os principais:

- o assistente lia, sem avisar, ordem escrita em caracteres invisíveis, e “Copiar só o texto visível” a levava junto;
- uma chave de API sem permissão de leitura abria o relatório, e com ele o texto do arquivo;
- citação verdadeira saía como “não pode existir”: artigo renumerado, “CC” lido como “c/c”, artigo de lei não reconhecida atribuído à lei dita antes;
- texto escondido passava: fonte com desenho vazio, minúsculo ou fora do lugar das letras, letras empilhadas, forma desenhada por cima no Word, recorte que não é um retângulo, parágrafo fora da folha;
- arquivos de poucos bytes prendiam o leitor: 190 bytes de HTML levavam 28 s, e um PDF de 5 KB passava do prazo;
- frase comum virava alerta: “A presente ação” era lida como “apresente a ação”;
- citação ia para o tribunal errado: tema do TST lido como do STJ, orientação de tribunal regional como do TST, e “o TJSP, aplicando o Tema 1.046” como tema do TJSP.

**Medido:**

| O que se mediu | Antes | Agora |
|---|---|---|
| Ordens disfarçadas que passavam, de 84 (antes: a ferramenta feita fora da plataforma) | 60 | 0 |
| Trechos legítimos acusados, de 64 (idem) | 40 | 0 |
| PDFs com texto à vista ou escondido, de 318: respostas erradas (antes: a primeira versão deste leitor) | 152 | 0 |
| Word e HTML, idem, de 405: respostas erradas | 199 | 0 |
| Leis, súmulas e acórdãos públicos, 22 milhões de letras à vista: alertas altos ou médios | — | 0 |
| As mesmas páginas, se estivessem escondidas: acusadas de dar ordem (o texto escondido em si consta sempre) | 67% | 0,2% (13 de 6.459) |
| Ordem escondida em redação nova, de 160 às cegas: reconhecida como ordem | — | 105 sozinhas; 65 no meio de muito texto escondido. As outras constam como texto escondido, e o assistente para do mesmo jeito |
| PDFs honestos em que o assistente para à toa, de 887 | — | 45, quase todos recortados ou montados para o teste; nenhum dos feitos por Chrome, Edge, Firefox, Cairo e Word |
| Ordem à vista, em redação que o programa nunca tinha visto, de 230: achadas de primeira | — | 154 |
| PDFs feitos com 296 fontes comuns e de enfeite: fontes com aviso à toa de letra trocada | — | 19, todas de enfeite |
| PDFs honestos: 897 de vários programas e de testes públicos, e 6.497 montados com 296 fontes em cada tipo de codificação. Com letra à vista acusada de não ter desenho | — | 0 |
| PDFs montados para enganar pela fonte, 170, contra a página desenhada pelo MuPDF e pelo PDFium, que é o do Chrome: respostas erradas | — | 0, e 14 em dúvida |
| 23.412 citações em 5.746 documentos públicos: tempo de leitura | — | 32 s |
| As mesmas citações, sem internet: confirmadas por causa do banco do CNJ | — | mais 1.099, que antes ficavam “não conferidas” |

Memória do trabalhador, que tem 2 GB: um PDF digitalizado de 99 MB pede 99 MB a mais, um PDF de 3.000 páginas de texto pede 246 MB, e um Word ou HTML com 27 milhões de letras, perto de 500 MB. Esses piores casos levaram de 1 a 2,5 minutos, com a máquina dividida com outros programas; uma peça de 300 páginas, 11 segundos.

**Sites de verdade**, em 2026-12-26, com pedidos espaçados e só citações públicas: 20 citações em 75 s nas primeiras fontes e, com o banco do CNJ, mais 22 citações em 29 s, todas com a resposta certa. Os sites do STF recusaram o programa. O Pangea e o diário do CNJ recusaram a saída por VPN e responderam pela rede comum, com a mesma identificação: a recusa de uma fonte pode ser do endereço de rede, e a mensagem do programa agora diz isso. O DataJud não foi testado com chave real.

**Conferido no navegador** (contas e arquivos sintéticos, fontes simuladas), em 1440, 768 e 390 px, claro e escuro, com mouse e só com teclado: relatório ([`54`](../relatorios/interface/54-verificacao-relatorio.jpg), [`55`](../relatorios/interface/55-verificacao-no-celular.jpg)), parada do assistente diante de uma ordem escondida ([`56`](../relatorios/interface/56-assistente-ordem-escondida.jpg)), fontes oficiais na administração ([`57`](../relatorios/interface/57-fontes-oficiais.jpg)), as três origens, “Mostrar na página” com o núcleo ligado ([`58`](../relatorios/interface/58-verificacao-mostrar-na-pagina.jpg)) e a lista de trabalhos. Achado e corrigido ali: depois de um pedido, o foco do teclado voltava ao começo da página, e a marca vermelha cobria as letras que a pessoa precisa ler para comparar.

- **Suíte completa:** rodada junto com a parte seguinte, seção 3.31.
- **Roteiro do servidor:** `verificar_funcoes.py` ganhou quatro etapas (ordem escondida, citações, Word do computador sem ficar guardado, campo sem preencher e data impossível). Elas passaram na instalação de ensaio no Docker (seção 3.31). Passaram também no servidor, em 2026-12-28 (seção 3.31). **Falta testar lá as fontes** (pendência 23): aqui, o Compose com a sobreposição foi conferido com `docker compose config`.

### 3.29 Notificações por e-mail, explicação das ferramentas, pastas e PDF assinado na automação (2026-12-23)

Seis pedidos de quem usa.

**1. Notificações por e-mail** (ADR 89, [`instalacao.md`](instalacao.md), seção 4.8.2). Desligadas até a administração informar um servidor SMTP.

- **O que avisa:** vez de assinar, prazo de assinatura em menos de um dia, pedido concluído ou recusado, arquivo compartilhado, comentário, automação de pasta que não rodou ou falhou, trabalho de mais de 2 minutos e certificado a vencer (30 e 7 dias).
- O e-mail não traz nome de arquivo, de pasta nem de outra pessoa. Os avisos de alguns minutos vão juntos, e cada pessoa escolhe o que recebe em Conta › Notificações.
- Em Admin › Configurações, a administração vê a fila e a última falha e manda um teste para si. A linha “Envio externo”, que dizia sempre “desativado”, passa a listar o que está ligado.
- Testes em `test_z_notificacoes.py`, contra um servidor SMTP simulado com TLS e login: quem recebe, o que a mensagem não pode dizer, agrupamento, falhas, dois servidores ao mesmo tempo e configuração perigosa recusada. O Compose com a sobreposição foi conferido com `docker compose config`; os contêineres não foram compilados de novo.
- **Falta:** um envio por um servidor de e-mail real (pendência 22). Por isso NOT-01 entra na matriz como **parcial**: 107 itens, 95 validados, 11 parciais e 1 bloqueado.

**2. Explicação das ferramentas** (ADR 88). A dúvida que motivou o pedido: “Anexar arquivos” anexa, mas não aparece no PDF. É o esperado: o arquivo fica guardado dentro do PDF e não vira página. Agora a tela diz isso antes e depois de executar, e as 97 operações têm o que acontece, quando usar e as parecidas. O texto abre sozinho na primeira visita a cada ferramenta; os cuidados ficam sempre à vista.

**3. Defeito na automação: nenhuma pasta para escolher** (ADR 87). Reproduzido: uma pasta criada e ainda vazia sumia ao recarregar a página, e a caixa ficava vazia. As pastas passam a ser guardadas, e a tela da automação também cria uma. O “negado” era a proteção para PDF com assinatura digital, que a alteração invalidaria: o histórico agora diz “Não executada”, com o motivo, e o aviso vai por e-mail.

**4. PDF assinado em pasta monitorada, com aceite** (ADR 90). A automação ganhou a opção “Processar também PDFs com assinatura digital”, desligada por padrão. Para ligar, a pessoa lê os riscos e aceita, na tela; uma chave de API não consegue. O original fica como está e o resultado sai em arquivo novo, sem assinatura válida. O aceite vale para aquela pasta e cai se a pasta mudar, se a opção for desligada ou se o texto dos riscos mudar. Testes em `test_z_automacao_assinados.py`.

**5. Excluir, renomear e criar subpasta** (ADR 87). A exclusão só aparecia com a pasta vazia aberta, e ninguém a achava. Cada pasta tem agora um menu “⋯” com “Nova pasta aqui dentro”, “Renomear” e “Excluir pasta”. Renomear leva junto os arquivos, as pastas de dentro, a automação que monitora a pasta e os envios em andamento. Testes em `test_z_pastas.py`.

**6. “Organizar páginas” guarda os marcadores e os anexos** (defeito achado ao escrever as explicações do item 2). O editor de miniaturas perdia os dois. Os marcadores passam a apontar para a posição nova das páginas; o de uma página excluída sai, mas os filhos dele que ficaram continuam. Testes em `test_z_organizar_paginas.py`.

**7. Página retirada que continuava dentro do arquivo** (ADR 91, defeito de sigilo achado ao corrigir o item 6). “Remover páginas”, “Extrair ou reordenar”, “Organizar páginas” e as divisões tiravam a página da lista, mas, se outra página tivesse um link, um marcador ou um campo ligado a ela, o conteúdo continuava no PDF, sem aparecer, e podia ser recuperado. Valia também para as imagens de um PDF feito pelo LibreOffice. Os resultados passam agora por uma limpeza. Medido: 3.000 páginas de texto em 0,5 s; um digitalizado de 100 MB em 0,5 s, com 2 vezes o arquivo a mais na memória. Testes em `test_z_paginas_retiradas.py`. **Os arquivos feitos antes desta versão não mudam:** para enviar a terceiros um PDF de que se tirou página, refaça a operação a partir do original.

**Conferido no navegador**, com dados sintéticos, no claro, no escuro e em 390 px (os itens 4 e 5, só no claro e na largura de mesa): criar a pasta pela automação, recarregar, editar e encontrar a pasta escolhida; enviar um PDF comum (rodou) e um assinado (não rodou, com o motivo no histórico e no e-mail simulado); excluir pasta vazia; as páginas novas; a explicação antes e depois de anexar; recusar e dar o aceite de PDF assinado, com o original intacto depois de processar; e renomear a pasta que contém a monitorada, com a automação e o aceite mantidos.

- **Suíte completa:** **2.315 passed, 0 failed, 18 skipped, 1 xfailed**, em 2026-12-24 02:43–02:54 UTC, com o núcleo local (`pytest-20261224T024338Z-*`).
- **Depois da suíte** mudaram só o aviso das camadas na explicação de “Organizar páginas” e o roteiro `verificar_funcoes.py`; os testes de cada um foram repetidos.
- **Roteiro do servidor:** `verificar_funcoes.py` ganhou 9 etapas (pastas, PDF assinado em pasta monitorada, páginas retiradas, explicações e notificações) e a opção `--testar-email`, que manda uma mensagem só para a conta de administração. No servidor de desenvolvimento, 80 de 84 passaram; as 4 que faltam pedem Ghostscript ou Tesseract, que este PC não tem e as imagens Linux têm.
- **Limitação conhecida:** “Organizar páginas” não guarda a configuração das camadas do PDF. Uma camada desligada no original pode aparecer no resultado; a explicação da ferramenta avisa.
- **Depois do envio** (2026-12-24): uma página fora do padrão, que não diz que é página, continuava dentro do arquivo depois de retirada (item 7). Passa a ser reconhecida pelo conteúdo. Testes no mesmo `test_z_paginas_retiradas.py`.

**No servidor** (`598a4af`), informado pela sessão do servidor em 2026-12-24. Primeiro um ensaio com uma cópia do banco, depois a instalação definitiva; nos dois, as contagens ficaram iguais antes e depois, a auditoria conferiu, e a versão anterior voltou a subir com o banco já atualizado.

| Ensaio | Certas/falhas |
|---|---|
| Implantação, funções com `--registros` e isolamento | 20/0, 87/0 e 13/0 |
| 150 MB e 600 MB, todas as operações | 89/0 e 90/0 |
| PDF de 575 MB com 3.000 páginas | 12/0; OCR das 3.000 páginas em 3.551 s |
| Chaves de API; envio e leitura na tela | 7/0 e 13/0 |

- **Memória:** o trabalhador chegou a 2.593 MB, de 4.096; o núcleo, a 6.353 MB, de 8.192. Nenhum contêiner reiniciou.
- **Com 590 MB, recusadas antes de começar,** como previsto: sobrepor (até 559), pôster (542), PDF para HTML e XML (514) e Office (500).
- **Não rodaram lá:** o envio pelo celular, as nuvens, o assistente com arquivo grande e o token em arquivo grande.
- **Sugestão que veio do ensaio,** feita na seção 3.30: na busca de ferramentas, as que têm o termo no nome aparecem primeiro.

### 3.28 Ensaio de 600 MB em todas as operações e o que ele mostrou (2026-12-23)

Pedido permanente: corrigir o que falhar na instalação do servidor. A versão `16d3ede` pública rodou lá com 6 GB no núcleo:

| Ensaio | Resultado |
|---|---|
| Implantação, funções e isolamento | 20/20, 79/79 e 13/13 |
| 150 MB, todas as operações | 89 etapas certas, nenhuma falha, 906 s, sem reinício |
| PDF de 3.000 páginas, 575 MB | Lista em 1,7 s; páginas em até 2,5 s; comprimir 260 s; OCR 2.821 s, com as 3.000 páginas certas |
| 600 MB, todas as operações | **80 etapas certas e 9 falhas**, 3.195 s; o núcleo reiniciou uma vez |

Quatro das certas são recusas antes de começar, como previsto: pôster, sobrepor, PDF para HTML e para XML. Mais demoradas com 600 MB: efeito de digitalização 505 s, separar fotos 355, reparar 175, dividir por tamanho 161.

As falhas, cada uma corrigida com teste visto falhar antes (ADR 85):

| O que aconteceu | Causa | Correção |
|---|---|---|
| Seis operações do PdfCraft falharam em 5 s | O programa não abre arquivo acima de 512 MiB | Teto em 2048 MiB na compilação; a plataforma conhece o número e recusa antes |
| "Verificar tarjas" terminou "concluída", mas **inconclusiva**: o ensaio contou como certa | O mesmo teto | A mesma; o `verificar_arquivo_grande.py` agora acusa verificação sem resposta. O resultado de 600 MB dela na seção 3.24 também não vale |
| Office com 598 MB: "pode estar danificado" | O núcleo recusa pacote que passe de 500 MB expandido, ou de 100 MB numa parte | O limite soma o tamanho do arquivo; se ainda assim passar, a mensagem diz que é o tamanho |
| O sistema matou o núcleo, com dois trabalhos grandes pedidos juntos | Com 6 GB não cabia: 3.072 MB do Java, 1.181 fora do teto dele e 1.871 no `/tmp` | A conta de memória cresce com o arquivo, e o recomendado passa a **8 GB** |
| O trabalho seguinte falhou com "núcleo indisponível" | As duas tentativas se gastaram em segundos, enquanto ele subia | O trabalho espera o núcleo voltar, sem gastar tentativa |
| O relatório dizia "mortes por memória: 0" | O contador do sistema zera quando o contêiner reinicia | Depois de um reinício, o relatório diz que não se sabe |

- **Não está provado** por que o núcleo ocupou 1.181 MB fora do teto do Java. Aqui, no Windows, uma operação sozinha gasta de 250 a 330 MB, e dividir 100 MB quase não usou memória nativa. No servidor, o mínimo subiu de cerca de 500 MB no início para 1.500 perto do fim. A suspeita é memória que a biblioteca C do Linux guarda; o Java passa a devolvê-la a cada 15 s, e o próximo ensaio mostra se adianta.
- **Com 3 GB, o padrão,** o núcleo passa a receber até 245 MB de uma vez, e não 300. Com o limite de 100 MB por arquivo, isso só aparece em pedidos com vários arquivos.
- **Conferido aqui com os programas recompilados:** o PdfCraft ajustado lê um arquivo de 530 MB pelos três caminhos que a plataforma usa, e o original recusa nos três; um documento do Office com uma parte de 102 MB vira PDF no núcleo; e os dois pacotes pequenos que crescem para 110 e 540 MB continuam recusados.
- **Suíte completa:** **2.059 passed, 1 failed, 18 skipped, 1 xfailed**, em 2026-12-23 09:37–09:50 UTC, com o núcleo local (`pytest-20261223T093736Z-*`). O que falhou mede tempo na tela de entrada, que não mudou: deu 0,343 s para um mínimo de 0,35, com a máquina cheia, e o arquivo dele passou inteiro em três repetições.

**O mesmo ensaio na versão corrigida** (`52f48fb`, as duas imagens recompiladas no servidor, 8 GB no núcleo), informado pela sessão do servidor em 2026-12-23:

| Ensaio | Resultado |
|---|---|
| Implantação, funções e isolamento | 20/20, 79/79 e 13/13 |
| 150 MB, todas as operações | 89 etapas certas, nenhuma falha, 915 s |
| PDF de 3.000 páginas, 575 MB | 10/10; OCR 2.831 s, com as 3.000 páginas certas |
| 600 MB, todas as operações | **88 etapas certas e 1 falha**, 3.196 s, nenhum contêiner reiniciou |

- Passaram na primeira tentativa as seis do PdfCraft, "Verificar tarjas", com resposta conclusiva, e os dois trabalhos grandes juntos.
- **A falha: Office com 598 MB.** O documento passou pelo limite corrigido e parou no seguinte: a biblioteca que converte (`stirling-office-convert`, MIT) não aceita arquivo acima de 512 MiB. A mensagem voltou a dizer "pode estar danificado". Reproduzido aqui no núcleo com um arquivo de 512 MB e 1 byte. O Office passa a ir até **500 MB**, com recusa antes do envio, e a mensagem diz o motivo. O Word [também não abre](https://learn.microsoft.com/en-us/office/troubleshoot/word/operating-parameter-limitation) arquivo acima de 512 MB.
- **Lacuna do próprio ensaio:** o que é recusado com 589 MB nunca foi testado perto do limite que a mensagem informa. O verificador passa a repetir a conversão recusada no tamanho aceito, e uma rodada com `--mb 520` cobre pôster, sobrepor, HTML e XML.
- **Memória do núcleo:** chegou a 6.011 MB, sem contar o cache, perto dos 6 GB que não bastaram antes. Fora o `/tmp`, tinha 728 MB antes da primeira operação de 600 MB, 1.426 no fim e 1.365 dois minutos depois. A devolução a cada 15 s não o levou de volta ao começo, e continua sem prova se o que fica é do Java ou da biblioteca C.
- **Suíte completa depois desta correção:** **2.065 passed, 0 failed, 18 skipped, 1 xfailed**, em 2026-12-23 18:10–18:19 UTC, com o núcleo local (`pytest-20261223T181025Z-*`).

**Rodada perto dos limites menores** (`f59415a`), informada pela sessão do servidor no mesmo dia: 12 etapas certas, nenhuma falha, 211 s, tudo na primeira tentativa. Verificadores de novo em 20/20, 79/79 e 13/13.

- **Com 509 MB:** pôster 30 s, sobrepor 12, PDF para HTML 21 e para XML 22. **Office:** 519 MB recusado antes do envio, com a mensagem nova; 496 MB convertido em 55 s.
- **Memória do núcleo, agora separada:** parado, dois minutos depois da última operação, tinha 533 MB, 308 deles do heap do Java e 225 fora dele. Não sobrou memória nativa relevante. Foram só cinco operações num núcleo recém-ligado: a rodada não explica os 1.365 MB do fim do ensaio completo.
- **DOC-10 passa a validado**: a matriz fica com 95 validados, 10 parciais e 1 bloqueado. O envio pelo celular, as nuvens e o assistente de IA têm teste local, com limites reduzidos; com centenas de MB, não rodaram no servidor.

**Arquivos da tela depois de uma atualização** (ADR 86). Um proxy ou uma CDN na frente pode trocar o `no-cache` dos `.js` e `.css` por horas de cache, e quem já tinha aberto o site misturaria módulos antigos e novos. O defeito foi visto nos cabeçalhos, não numa tela quebrada.

- A página passa a pedir os arquivos numa pasta com a versão no nome (`/web/<versão>/`), que muda com o conteúdo de qualquer um deles. Conferido no navegador: os 30 arquivos da tela principal e os da tela do celular vêm da mesma pasta.
- Testes novos em `test_z_tela_atualizada.py`, cinco vistos falhar antes. O `verificar_funcoes.py` confere os arquivos pelo endereço com versão.
- **Suíte completa:** **2.079 passed, 0 failed, 18 skipped, 1 xfailed**, em 2026-12-23 19:10–19:22 UTC, com o núcleo local (`pytest-20261223T191051Z-*`).

### 3.27 Raízes verdadeiras do ITI, respostas OCSP e "Remover informação oculta" (2026-12-23)

Pedido: testar aqui o pacote de raízes do ITI, avaliar o PR 14 e corrigir a falha achada no ensaio do servidor. Cada correção tem teste visto falhar antes.

**Pacote do ITI** (`ACcompactadox.zip`, 348 arquivos, SHA-512 igual ao publicado), instalado numa instância de teste:

| Conferido | Resultado |
|---|---|
| SHA-512 com um dígito trocado, ou sem SHA-512 | Recusado; nada muda |
| Proposta | Pronta em 0,3 s: 8 raízes novas (v2, v4, v5, v6, v10 a v13); a v3 sai como revogada e não pode ser marcada |
| Autoridades | 269 chegam a uma raiz, com todas as 189 em vigor, e os 269 caminhos passam nas regras do padrão |
| Certificado forjado em nome da raiz v10 | Reprovado |

Defeitos que só o material verdadeiro mostrou, corrigidos em `icp_brasil.py`, `icp_guarda.py`, `icp_rede.py` e `web/icp.js`:

- **Uma autoridade em vigor, a AC SAFEWEB CD V12, ficava sem raiz.** O nome do emissor está gravado nela em outra codificação, e a biblioteca compara os bytes. Agora os nomes são comparados como manda a RFC 5280, também nas listas de revogados, e a assinatura continua obrigatória. Nos 310 pares do pacote com nomes iguais, o resultado é o da biblioteca, menos nesse.
- **Três raízes sumiam sem aviso:** a primeira e a v1, em SHA-1 e vencidas, e a **v7, que vale até 2038** e usa uma curva que a biblioteca não lê. A tela agora diz quais ficaram de fora e por quê. Nenhuma autoridade do pacote depende da v7.
- **Dez endereços de LCR de autoridades em vigor não vinham liberados** (AC-JUS, Serasa, SyngularID, Digitalsign, AC Digital e Prodesp). Entraram na lista de fábrica; a resposta deles não foi testada.
- **Duas frases enganavam:** cadeia em SHA-1 mandava atualizar as raízes, e certificado forjado em nome de uma autoridade guardada dizia que faltava o certificado dela.

**Respostas OCSP (PR 14 do repositório público).** O problema existe: quem tivesse a chave vencida de um respondente OCSP poderia dizer hoje que um certificado revogado está bom. A correção proposta cobre só parte: com todas as datas da resposta recuadas, a chave vencida e a revogada continuavam aceitas (reproduzido com o patch aplicado). A daqui não usa as datas da resposta: o respondente precisa valer hoje e, se a autoridade não dispensou a consulta sobre ele, constar como não revogado numa LCR. Resposta posterior ao vencimento do certificado também não serve. Na dúvida, "não conferido". O PR não foi mesclado.

**"Remover informação oculta"** num PDF sem nada das categorias escolhidas aparecia como falha do componente. Agora diz que não há o que remover e, se o arquivo guarda versões anteriores, avisa e indica "Reparar". O PDF do `verificar_arquivo_grande.py` passou a ter metadados, para o ensaio remover alguma coisa de verdade.

- **Suíte completa:** **2.047 passed, 0 failed, 18 skipped, 1 xfailed**, em 2026-12-23 05:58–06:10 UTC, com o núcleo local (`pytest-20261223T055802Z-*`).
- **Falta** (seção 4, item 21): documentos assinados com certificado real, LCR real, comparação com o VALIDAR e o serviço no Docker. SIG-07 continua **parcial**. A imagem do Docker não foi recompilada aqui.

### 3.26 Arquivos de até 600 MB em todas as funções (2026-12-22)

Pedido: levar a 600 MB tudo o que ainda parava em 95, 200 ou 300 MB, num só desenvolvimento. ADR 83; a tabela por função e os valores do `.env` estão em [`instalacao.md`](instalacao.md), seção “Arquivos acima de 100 MB”.

| O que parava | Agora | Testes |
|---|---|---|
| Trazer das nuvens e enviar a elas | Em blocos e em segundo plano, com andamento e cancelamento | [`test_z_transferencias.py`](../plataforma/testes/test_z_transferencias.py) |
| Celular, Office e imagens | Envio em partes; a conversão é um trabalho da fila | [`test_z_envio_convertido.py`](../plataforma/testes/test_z_envio_convertido.py) |
| Baixar, e anexo de dentro do PDF | Link direto depois de conferir o acesso, sem passar pela memória da página | [`test_z_baixar.py`](../plataforma/testes/test_z_baixar.py) |
| Edições do PdfCraft e revisão de OCR | Só as páginas do pedido vão ao PdfCraft; o resto é conferido objeto por objeto | [`test_z_edicoes_grandes.py`](../plataforma/testes/test_z_edicoes_grandes.py) |
| Demais operações do núcleo e do PdfCraft | Conta de memória por operação; páginas em imagem saem em blocos | [`test_z_operacoes_grandes.py`](../plataforma/testes/test_z_operacoes_grandes.py), [`test_z_imagem_em_blocos.py`](../plataforma/testes/test_z_imagem_em_blocos.py) |
| Assistente de IA | Lê só as páginas da pergunta | [`test_z_ia_grande.py`](../plataforma/testes/test_z_ia_grande.py) |

- **Não chegam a 600 MB** com a memória recomendada: pôster (cerca de 540), sobrepor (520), PDF para HTML e XML (470), portfólio (100) e a saída com marca d'água obrigatória (200).
- **Medido × projeção:** cada operação foi medida aqui com arquivos de 50 a 302 MB, em contêiner com a memória limitada, e o limite para 600 MB é conta sobre essa medida. O ensaio com 600 MB em todas ainda não foi feito.
- **Defeitos achados e corrigidos com teste:** "Unir" recusava o próprio resultado quando um arquivo grande ia com um pequeno; exportar páginas em imagem com 100 MB derrubava um núcleo de 1,4 GB; a conferência trazia as imagens do PDF à memória; no lote e em Atividade, um PDF com assinatura adulterada aparecia só como "Concluído, 1 assinatura analisada".
- **Tela** conferida em computador e em 375 px, com o limite do servidor de teste em 2 MB por pedido: nuvens, celular, Office, imagens, edições por páginas e o assistente num PDF de 8 MB, que citou a página certa. Não foram vistos na tela a tarja e o anexo num PDF grande: só nos testes.
- `verificar_arquivo_grande.py --operacoes tudo` repete a prova com todas as operações e as conversões. Aqui o roteiro só rodou com arquivos pequenos.
- **Suíte completa** com tudo junto, em 2026-12-23 00:53–01:16 UTC, com o núcleo local e um Nextcloud 31 de teste: **2.033 passed, 2 failed, 16 skipped, 1 xfailed**. Os dois que falharam medem tempo, e a máquina estava sem memória livre: um contava no prazo a carga do Python, o outro comparava com uma espera curta demais. Os testes foram acertados, sem mudar o código do produto, e os dois arquivos passaram inteiros em três rodadas seguidas (138 passed cada) (`pytest-20261223T005318Z-*`).
- **Ensaio no servidor com 150 MB**, na versão `7aa0a43` pública, em 2026-12-23: 88 etapas certas e 1 falha, a de "Remover informação oculta" (seção 3.27). As mais demoradas: efeito de digitalização 118 s, separar fotos 87 s, reparar 40 s; quase todas as outras, de 1 a 8 s. Pico: núcleo 2.996 MB, trabalhador 744 MB, plataforma 349 MB, verificador 133 MB, sem reinício nem morte por falta de memória. Com o PDF de 3.000 páginas, só a lista (2,2 s) e as páginas (até 2,6 s cada) foram medidas nessa versão; o OCR dele e os 600 MB não rodaram.
- **Falta** (seção 4, item 20): o ensaio com 600 MB em todas as operações, num servidor. A imagem do Docker não foi recompilada aqui.

### 3.25 Conferência ICP-Brasil das assinaturas (2026-12-22)

Pedido: implementar a conferência ICP-Brasil, inclusive a parte de internet. ADR 84; uso em [`instalacao.md`](instalacao.md), seções 4.3.8 e 4.3.9. SIG-07 fica **parcial**: tudo foi provado só com autoridades, certificados e listas sintéticos.

- **Validar assinaturas** responde item por item (confirmado, reprovado, não conferido), com o motivo e uma frase de conclusão. Os mesmos dados saem na tela, na API e no MCP. Sem lista de revogados, a frase diz "revogação não conferida", nunca "válido".
- **Administração → ICP-Brasil:** raízes (proposta com SHA-512, o que muda, aceitar uma a uma), listas de revogados por arquivo e a chave da internet. Nenhuma raiz vem no código.
- **Internet:** serviço isolado `icp` (`compose.icp-brasil.yaml`), desligado por padrão, só para os endereços liberados.
- **Testes** ([`test_z_icp_brasil.py`](../plataforma/testes/test_z_icp_brasil.py)), escritos antes do código: 82 falhas e 15 erros com os módulos vazios; todos passam agora. Cobrem as cadeias pedidas (boa, adulterada, de fora, gov.br, revogada, revogada depois do carimbo, vencida, sem LCR, LCR vencida ou falsa), SSRF, redirecionamento interno, lista gigante, várias assinaturas e a troca de raízes.
- **Achados na conferência hostil, corrigidos com teste:** um certificado de carimbo de tempo usado para assinar saía como bom; o titular saía confirmado num documento adulterado; com o núcleo real, a assinatura de um PDF adulterado aparecia duas vezes.
- **Memória a mais**, com duas assinaturas: 5 MB num PDF de 200 MB com poucos objetos; 107 MB num de 15 MB com 300 mil objetos. O que pesa é a quantidade de objetos, não o tamanho. O arquivo não é carregado outra vez.
- **Tela:** computador e 375 px, tema claro e escuro, aceite de raiz só pelo teclado. Os quatro casos principais também passaram com o núcleo real (3.6.2).
- **Falta** (seção 4, item 21): raízes do ITI, documentos assinados com certificados reais, LCR real, comparação com o VALIDAR e o serviço no Docker. Não confirmados: os nomes exatos das autoridades do gov.br e os endereços de LCR da Serasa e da Caixa.

### 3.24 PDF de 600 MB num servidor e páginas de PDF longo (2026-12-22)

- **Ensaio num servidor Linux** com a memória recomendada em [`instalacao.md`](instalacao.md), pela versão `fb75acd` pública: `verificar_arquivo_grande.py` passou em **16 de 16** etapas com 150, 300 e 600 MB, sem reinício nem morte por falta de memória.

  | Operação | 150 MB | 300 MB | 600 MB |
  |---|---|---|---|
  | Montar o arquivo enviado | 3,5 s | 9,5 s | 19 s |
  | Dividir em 3 | 20 s | 38 s | 74 s |
  | Dividir por tamanho | 18 s | 54 s | 168 s |
  | Reordenar | 2 s | 3 s | 7 s |
  | Remover páginas | 4 s | 7 s | 13 s |
  | Girar | 4 s | 6 s | 12 s |
  | Comprimir | 10 s | 15 s | 30 s |
  | Verificar tarjas | 2 s | 3 s | 5 s |
  | Validar assinaturas | 2 s | 4 s | 5 s |
  | OCR (56, 112 e 225 páginas) | 29 s | 55 s | 118 s |

  Pico até o fim dos 600 MB: núcleo 2.900 MB (limite 6 GB), trabalhador 2.790 MB (4 GB), verificador 296 MB, plataforma 248 MB.
- **Autos longos** (575 MB, 3.000 páginas de 200 KB): dividir em 3, 39 s; por tamanho, 53 s; girar, 14 s; comprimir, 271 s. O OCR das 3.000 páginas ainda não tinha terminado.
- **Defeito achado nesse arquivo e corrigido** (ADR 82): a lista de páginas levava 10,5 s e cada página, cerca de 10 s. Medido nesta máquina com 3.000 páginas e 206 MB, oito páginas do meio saem em 0,03 s. Seis testes em [`test_z_paginas_de_pdf_longo.py`](../plataforma/testes/test_z_paginas_de_pdf_longo.py), todos vistos falhar antes.
- **Suíte completa**, 21:19–21:31 UTC, com o núcleo local: **1.642 passed, 0 failed, 17 skipped, 1 xfailed** (`pytest-20261222T211934Z-*`).
- **Medido de novo no servidor**, na versão `8e8c3c9` pública, com o arquivo de 575 MB e 3.000 páginas: lista de páginas em 1,8 s na primeira abertura e 0,04 s depois; a primeira página de cada trecho em cerca de 3 s e as vizinhas em 0,02 s (antes, 10 s cada uma). OCR das 3.000 páginas em 2.793 s, com 3.000 de 3.000 certas e na ordem. Pico em todo o ensaio: núcleo 2.999 MB, trabalhador 2.747 MB, verificador 1.229 MB, plataforma 468 MB, sem reinício. `verificar_arquivo_grande.py` repetiu 16 de 16 com 150, 300 e 600 MB.
- **Outro defeito achado nesse ensaio e corrigido:** num PDF de 800 páginas, "Ir para a página 799" levava 45 s. A rolagem suave passava pelas outras 798, cada uma entrava na fila de imagens, e nenhuma saía. Agora um salto de mais de três páginas é direto, e a imagem que saiu da tela sem ter começado sai da fila (também ao arrastar a barra de rolagem). Dois testes em [`test_z_fila_de_imagens.py`](../plataforma/testes/test_z_fila_de_imagens.py), vistos falhar antes. Rodaram também os testes de tela (101 passed, 20 skipped); a suíte completa, não.
- **Medido no servidor**, na versão `0ea9be9` pública, num navegador (Chromium), com 153 MB e 800 páginas: ir para a página 799 leva 2,7 s (antes, 45 s); depois do F5, 1,2 s, na mesma página e zoom; arrastar a barra até 60% do documento mostra a página em 2,9 s. Com 575 MB e 3.000 páginas: lista de páginas em 3,7 s na primeira abertura e 0,02 s depois; OCR em 3.042 s, com 3.000 de 3.000 certas; sem reinício nem morte por falta de memória.

### 3.23 Página mantida ao recarregar, instruções da API e PRs 11 a 13 (2026-12-22)

- **F5 mantém a página:** a tela voltava ao início porque a posição só existia na memória. Agora voltam a seção, a página do menu, a pasta, a seleção, a ferramenta e o PDF aberto, com página e zoom. Fica no `sessionStorage`, só daquela aba e daquela conta, e some ao sair. Nomes são sigilosos: vão só identificadores, e da pasta um resumo de 32 bits. O texto da busca e o que foi preenchido numa ferramenta não voltam. Conferido no computador e em 375 px.
- **“Como usar” em Conta → Chaves de API** ([`ajuda_api.js`](../plataforma/autospdf/web/ajuda_api.js)): do primeiro pedido ao resultado com curl, o mesmo em Python, a configuração do MCP e o que fazer em cada erro, com o endereço da própria instalação. Os exemplos foram executados com curl e Python contra a plataforma com OCR de verdade, e [`test_ajuda_api.py`](../plataforma/testes/test_ajuda_api.py) executa todos como estão escritos.
- **PRs 11 e 12** (ADR 80): os dois problemas existiam, e as correções são próprias. As propostas interromperiam um OCR legítimo a partir de 650 a 2.300 páginas, conforme a máquina, e protegeriam da falta de memória só o OCR.
- **PR 13** (ADR 81): um envio grande ainda na fila de montagem gravava o arquivo mesmo depois de a chave ou a conta ser encerrada. Reproduzido em seis casos, corrigido com a regra que a fila de operações já usava.
- **ICP-Brasil:** estudo em [`viabilidade-icp-brasil.md`](viabilidade-icp-brasil.md). Implementado depois (seção 3.25).
- **Suíte completa**, 20:43–20:56 UTC, com o núcleo local: **1.636 passed, 0 failed, 17 skipped, 1 xfailed** (`pytest-20261222T204317Z-*`). Os pulados dependem de serviços de teste desligados (Nextcloud, Keycloak, MinIO, token) ou da imagem do núcleo.
- **Falta:** a imagem do Docker não foi recompilada com estas mudanças.

### 3.22 PDFs de centenas de MB (2026-12-22)

Autos digitalizados passam de 100 MB, e um proxy na frente da instalação costuma recusar pedidos desse tamanho. ADR 79.

- **Envio em partes** ([`envios.py`](../plataforma/autospdf/envios.py), [`envio_partes.js`](../plataforma/autospdf/web/envio_partes.js), migração 024): partes de até 50 MB, SHA-256 de cada uma e do arquivo montado, nova tentativa só da parte que falhou, cancelar e continuar depois de uma queda. As partes ficam cifradas, contam na cota e no disco temporário, e as abandonadas saem depois de 2 h.
- **Dois limites:** `AUTOSPDF_MAX_UPLOAD_MB` é o de um pedido; `AUTOSPDF_MAX_ARQUIVO_MB`, novo e desligado por padrão, é o do PDF. Office, imagens, celular e importação de nuvens continuam no primeiro, e a tela diz qual é.
- **Nada demora a começar a responder:** a montagem vai para segundo plano depois de 15 s; o download de 300 MB começa em 0,6 s.
- **O que não cabe é recusado antes de começar** ([`capacidade.py`](../plataforma/autospdf/capacidade.py)), com o tamanho aceito na mensagem. Dois trabalhos grandes que juntos não cabem rodam um depois do outro.
- **Cópia de segurança, restauração e mudança de destino em blocos:** liam cada objeto inteiro e derrubariam a plataforma com um PDF de 600 MB.
- **Tabela de memória e do que funciona em cada tamanho:** [`instalacao.md`](instalacao.md), seção “Arquivos acima de 100 MB”.

**Medido numa pilha Docker à parte**, com um PDF digitalizado sintético de 302 MB e 156 páginas, passando pelo Caddy, e os contêineres no limite da primeira conta para esse tamanho (núcleo 3.100 MB, trabalhador 1.570 MB, verificador 1.170 MB):

| Operação | Tempo | Pico no núcleo | Pico no trabalhador |
|---|---|---|---|
| Enviar (7 partes) e montar | 34 s + 24 s | — | — |
| Dividir em 3 | 98 s | 2.090 MB | 1.135 MB |
| Dividir por tamanho | 66 s | 1.714 MB | 1.521 MB |
| Extrair 100 páginas | 15 s | 1.275 MB | 586 MB |
| Girar | 13 s | 1.404 MB | 695 MB |
| Remover uma página | 26 s | 1.754 MB | 939 MB |
| Comprimir | 82 s | 1.647 MB | 462 MB |
| Verificar tarjas | 6 s | — | 635 MB (verificador, 941 MB) |
| Validar assinaturas | 3 s | 1.436 MB | 394 MB |
| OCR (156 páginas, em blocos) | 494 s | 1.392 MB | 1.128 MB |

- **Achado pelo teste no limite:** a primeira conta do núcleo, feita só com o pico observado, deixava passar 300 MB em 2,3 GB, e o sistema matava o núcleo. O Java ocupa o teto dele antes de limpar, e o `/tmp` soma por cima. A conta agora parte disso.
- **Achado pedindo dois trabalhos juntos:** o segundo esperou o primeiro, como devia, mas o trabalhador caiu no meio dele e o trabalho recomeçou do zero. O pico (1.533 MB) deixava só 2% de folga. A conta agora deixa uns 15% (1.750 MB para 302 MB de PDF), e três sequências iguais passaram nesse limite.
- **Verificador reproduzível:** [`verificar_arquivo_grande.py`](../scripts/verificar_arquivo_grande.py) faz o caminho todo numa instalação de teste. Com 302 MB e o limite novo, **ok** em todas as etapas ([relatório](../relatorios/testes/verificacao-arquivo-grande-20261222T192227Z.json)).
- **Também achado:** no Linux, o trabalhador parado ficava com 860 MB depois de um arquivo grande. Agora devolve, e volta a 50–90 MB.
- **Assinar com o token**, com uma chave de teste e o núcleo de verdade, fora do Docker: 26 s com 302 MB, 677 MB de pico no processo.
- **Com 600 MB** ([relatório](../relatorios/testes/verificacao-arquivo-grande-20261222T193218Z.json)): 12 partes em 37 s, montagem em 19 s, as 224 páginas aparecem em até 2 s cada, download igual ao original com o primeiro byte em 1,2 s. As operações não foram rodadas nesse tamanho.
- **Na tela:** andamento, queda de uma parte (repetiu sozinha), queda longa (“Continuar o envio” mandou só o que faltava), cancelar, desistir, e as mensagens de limite, no computador e em 375 px.
- **Testes:** [`test_z_envio_em_partes.py`](../plataforma/testes/test_z_envio_em_partes.py) (48) e casos novos em [`test_y_armazenamento_s3.py`](../plataforma/testes/test_y_armazenamento_s3.py) e [`test_verificador_http.py`](../plataforma/testes/test_verificador_http.py).
- **Suíte completa**, 19:33–19:47 UTC, com o núcleo local: **1.609 passed, 1 failed, 16 skipped, 1 xfailed** (`pytest-20261222T193339Z-*`). O que falhou é o teste da borda escura de scanner (ADR 78): a correção está na imagem do núcleo, e o núcleo local usa o OCR do Windows, sem ela. Contra a imagem com a correção, ele passou, junto com os testes de OCR em blocos e de envio em partes: **93 passed** (`pytest-20261222T193339Z-imagem`). Agora ele é pulado, com o motivo, quando o núcleo não é o da imagem.
- **Limite da medição:** a pilha à parte usou a imagem do núcleo de 2026-12-18, anterior à correção da borda. O limite de memória do Java vem do `compose.yaml` e era o atual.
- **Falta** (pendência 20): operações com 600 MB num servidor com a memória recomendada (a máquina de desenvolvimento não tem memória para isso) e assinar com o token físico um arquivo desse tamanho.

### 3.21 OCR de arquivos grandes (2026-12-22)

Achado no uso real do servidor: um PDF digitalizado de 400 páginas derrubou o núcleo por volta da 220ª, e a tela dizia só "indisponível, tente novamente". ADR 77.

- **Causa:** o OCRmyPDF guarda os arquivos de trabalho de todas as páginas até o fim, no `/tmp` do núcleo, que é memória e conta no limite do contêiner. Nos padrões, cabiam 4 GB de `/tmp` num contêiner de 3 GB.
- **Reproduzido aqui** com o núcleo limitado a 1,3 GB: 130 páginas derrubavam o contêiner em 64 s.
- **Correção:** acima de 20 páginas, a plataforma manda o OCR em blocos e põe cada página de volta no documento original ([`ocr_blocos.py`](../plataforma/autospdf/ocr_blocos.py)). No mesmo limite, as 130 páginas terminam, com 95 MB de pico no `/tmp`. O `/tmp` do núcleo passou para 1,5 GB.
- **Segunda causa, achada ao medir:** o Java do núcleo usava até 70% do contêiner e não devolvia. Com os 3 GB do padrão, depois de um efeito de digitalização pesado ele ficava com 2,3 GB, e 20 páginas de OCR bastavam para o sistema matar o núcleo (saída 137). Com teto de 50% e coleta a cada 15 s, volta de 1,8 GB para 650 MB; comprimir 75 MB, unir 150 MB e converter 45 páginas em imagens ao mesmo tempo terminam com 2,7 GB de pico.
- **Comparado com o OCRmyPDF no documento inteiro**, no contêiner real: forçar OCR, endireitar, corrigir orientação e só texto, com página girada, recorte, carimbo e link. As imagens das páginas saíram iguais, e os links no mesmo lugar. Única diferença: campo de formulário sem aparência própria continua campo.
- **Também mudou:** o prazo conta do último bloco pronto (antes, 900 s para o arquivo todo, perto de 330 páginas); cancelar para no bloco seguinte; a tela mostra quantas páginas estão prontas; a queda do núcleo no meio tem mensagem própria; a mensagem do login único serve também para quem ainda não tem conta.
- **Testes:** [`test_z_ocr_blocos.py`](../plataforma/testes/test_z_ocr_blocos.py) (22) e uma checagem nova em `verificar_funcoes.py`, com 23 páginas. O total passa a 79, ou 80 com a página da web.
- **Suíte completa:** em 2026-12-22 14:05–14:17 UTC, no Windows 11 com Python 3.12.10 e o núcleo em `127.0.0.1:8180`: **1.545 passed, 0 failed, 16 skipped, 1 xfailed**, em 2 partes paralelas mais o fluxo principal sozinho (`pytest-20261222T140551Z-*` em [`relatorios/testes/`](../relatorios/testes/)). Os pulados são os mesmos da seção 3.20.
- **No servidor**, em `7ddfa24`, com o núcleo em 3 GB (números informados pela sessão do servidor): PDF sintético de 400 páginas e 80 MB concluído em **366 s**, as 400 com texto e no lugar certo, pico de 829 MB, nenhum reinício e auditoria íntegra. Implantação **20/20**, isolamento **13/13** e funções **78/79**: a que falhou foi a checagem nova, por um defeito anterior aos blocos (abaixo).

**Páginas que voltavam sem texto** (ADR 78). A checagem de 23 páginas leu 20, 23, 20 e 22 no servidor, sem erro nenhum.

- **Causa:** o método padrão do Tesseract para passar a página a preto e branco faz da borda cinza do scanner uma moldura preta, e o texto de dentro se perde. Acontece com ou sem blocos, e também em parte: numa página densa de 306 palavras, o OCR do núcleo devolvia 189, 156 delas certas. Agora devolve todas, 264 certas; as outras têm letras trocadas, por causa da baixa resolução.
- **Correção:** o OCR do núcleo e o "Revisar texto reconhecido" usam o limiar de Sauvola. A sugestão inicial, ampliar a imagem, foi medida e descartada: as falhas só mudavam de página.
- **Aviso novo:** o resultado do OCR e o passo de OCR das automações dizem quais páginas ficaram sem texto, em branco ou ilegíveis.
- **Testes:** `test_ocr_no_nucleo_le_pagina_com_borda_escura_de_scanner`, em [`test_catalogo_nucleo.py`](../plataforma/testes/test_catalogo_nucleo.py) (OCR de verdade, com uma página sintética que falhava), e 5 casos em [`test_z_ocr_blocos.py`](../plataforma/testes/test_z_ocr_blocos.py).
- **Provado com as duas imagens novas**, compiladas aqui: a checagem de 23 páginas passou 6 vezes seguidas, com arquivos diferentes, sem queda do núcleo (3 GB de limite, 1,7 GB de pico). No "Revisar texto reconhecido", a página densa foi de 224 para 270 palavras certas. Na tela, um PDF com uma folha em branco mostrou o aviso da página 2.
- **No arquivo do servidor** (informado pela sessão dele): sem a opção, 20 de 23 páginas certas; com ela, 23 de 23.
- **O aviso não prende a fila:** a leitura que procura as páginas sem texto usa os limites e o prazo que já valiam nas outras. Um PDF montado de propósito, de poucos KB, a prendia por mais de um minuto.
- **Suíte completa:** em 2026-12-22 15:42–15:53 UTC, no Windows 11 com Python 3.12.10 e o núcleo em contêiner (a imagem nova, com OCR de verdade): 1.553 passaram, 3 falharam e 16 foram pulados, em 2 partes paralelas mais o fluxo principal sozinho (`pytest-20261222T154238Z-*`). As 3 falhas eram do contêiner de teste, que subiu sem a `SPRING_APPLICATION_JSON` do `compose.yaml` (vinculação de conta desligada e autoridade de tempo liberada). Com a configuração certa, passaram: a da licença na imagem nova e no núcleo local, as duas do carimbo de tempo no núcleo local (`pytest-20261222T154238Z-repetidos`). Total: **1.556 passed, 0 failed, 16 skipped**. O teste de OCR que ficava em `xfail` sem o Tesseract agora roda.
- **No servidor**, em `4649b5a`, com o núcleo em 3 GB (números informados pela sessão do servidor): implantação **20/20**, funções **79/79**, isolamento **13/13**; a checagem de 23 páginas passou nas 5 rodadas; as 400 páginas terminaram em 380 s, todas com texto e no lugar certo, sem reinício. O aviso apontou a folha em branco certa num PDF de 5 páginas e num de 46. A instalação definitiva foi atualizada depois, com a autorização do usuário.
- **Pico de memória de 2,09 GB no servidor** (na rodada anterior, 829 MB): não vem da correção. Aqui, em núcleos recém-criados e com o mesmo arquivo, três blocos de OCR chegaram a 678 MB com o método antigo e a 704 MB com o Sauvola. Quem sobe é o "Efeito de digitalização", que a checagem de 23 páginas usa para fabricar o arquivo dela: sozinho, 1,9 GB.

### 3.20 Primeira instalação num servidor Linux (2026-12-22)

Pedido: provar que tudo funciona num servidor Linux e corrigir o que aparecesse. A instalação foi feita por outra sessão, no próprio servidor, seguindo o guia; daqui não houve acesso a ele. ADR 76.

| Encontrado | Correção |
|---|---|
| Atrás de outro proxy, todos chegavam com o endereço dele, e cinco senhas erradas de uma pessoa bloqueariam o login por senha de todas | `AUTOSPDF_PROXY_EXTERNO` e a seção "Atrás de um proxy que já existe" do guia |
| O Nextcloud manda `email_verified=false` para contas criadas pela administração, e a primeira entrada pelo login único seria recusada | Comando `autospdf vincular-login-unico`, com registro na auditoria |
| `docker compose cp … ./build/` falha sem a pasta `build` | `mkdir -p build` no guia |
| Pasta do servidor criada pelo Docker pertence ao `root`, e a plataforma (usuário 10001) não grava nela | O guia cria as pastas com o dono certo |
| O proxy não lê uma chave de certificado `600` que não seja do `root` | O guia grava a chave como `root` |
| O guia prometia todos os serviços "healthy", mas o proxy não tem essa checagem | Texto corrigido |

- **Provas no servidor**, no commit público `6acc85a` (antes destas correções), Ubuntu 24.04 sem Docker Desktop, numa pilha separada e com volumes vazios: `verificar_implantacao.py` **20/20**, `verificar_funcoes.py --registros` **78/78** (página da web desligada) e `verificar_isolamento.py --recriar` **13/13**; backup e cadeia de auditoria íntegros, nenhum reinício e nenhum erro nos registros. Os números são os informados pela sessão do servidor; os relatórios ficaram lá.
- **Proxy na frente:** [`ensaio_proxy_externo.py`](../scripts/ensaio_proxy_externo.py), em contêineres descartáveis com o `Caddyfile` real: 3 de 5 casos antes da correção, **5 de 5** depois.
- **Testes novos:** [`test_guia_instalacao.py`](../plataforma/testes/test_guia_instalacao.py), [`test_proxy_externo.py`](../plataforma/testes/test_proxy_externo.py) e 7 casos do comando em [`test_y_sso_oidc.py`](../plataforma/testes/test_y_sso_oidc.py).
- **Suíte completa**: em 2026-12-22 12:46–12:59 UTC, no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 em `127.0.0.1:8180` e `pdfcraft-cli 0.23.1`: **1.523 passed, 0 failed, 16 skipped, 1 xfailed**, em 2 partes paralelas mais o fluxo principal sozinho (`pytest-20261222T124634Z-*` em [`relatorios/testes/`](../relatorios/testes/)). Pulados por estarem fora do ar: 5 do Keycloak, 5 do MinIO, 3 do token de teste e 1 do Nextcloud; mais 2 de ligação simbólica. O total esperado do verificador, no guia, e um aviso do pypdf em `verificar_funcoes.py` foram ajustados com a suíte em andamento; os testes do guia e de procedência foram repetidos no fim (27 passed).
- **Revisão automática externa, PR 10** (não incorporado como veio): dizia que a macro de OpenDocument e dos formatos antigos chegava intacta ao LibreOffice e propunha recusar esses arquivos mesmo com o aceite. Conferido:
  - *não procede:* a imagem do núcleo não tem LibreOffice nem motor de macro, e as bibliotecas de conversão não abrem outros programas. A opção com aceite de riscos, pedida pelo usuário, continua;
  - *procede:* um ODT com a pasta `Basic` escrita como `B%61sic` era convertido sem pedir o aceite. Corrigido em [`office.py`](../plataforma/autospdf/office.py), com teste que falhava antes;
  - *procede:* um comentário do código e a ADR 67 descreviam errado o que chega ao núcleo. Corrigidos, e um teste acusa se a imagem passar a ter um programa que execute macro.
- **Limite conhecido:** o núcleo pede o qpdf 12 e a imagem traz o 11.9 do Debian; só afeta o plano B da compressão ([`lacunas.md`](lacunas.md)).
- **Provas no servidor com estas correções**, no commit público `e2e97af`, com um nginx na frente (números informados pela sessão do servidor): **20/20**, **78/78** e **13/13**, nenhum erro nos registros e auditoria íntegra; backup restaurado numa pilha vazia; envio de 92 MB em 5,6 s; bloqueio de senha por endereço, com endereços simulados por cabeçalho; login pelo Nextcloud real com `vincular-login-unico`, e recusa de quem não foi ligado.
- **Falta:** conferir o certificado no exemplo de nginx (`proxy_ssl_verify`), um envio perto de 120 MB e o bloqueio a partir de dois computadores de verdade.


### 3.19 Revisão da interface (2026-12-22)

Pedido: revisar o front-end usando guias de design (impeccable, awesome-design-md e taste-skill) e as bibliotecas Material UI, daisyUI e Chakra UI como referência. ADR 75 e regras em [`design.md`](design.md). A tecnologia não mudou, e nada foi copiado das referências. A organização do Stirling e o azul do AutosPDF continuam.

| Antes | Agora |
|---|---|
| 27 tamanhos de letra, vários abaixo de 12 px | 5 tamanhos, o menor de 12 px |
| 92 ferramentas numa lista só, com 85 descrições cortadas | Favoritas, Recomendadas e grupos recolhíveis; a descrição aparece na busca e na ferramenta aberta |
| "Não verificado" em todos os cartões e verde em toda situação normal | Só a exceção aparece; o normal é neutro |
| Códigos internos na auditoria (ação, autor, canal, objeto) | Tudo em português, inclusive no filtro |
| No celular, a tabela de Usuários mostrava 2 colunas | Cada linha vira um bloco com todas as colunas |
| Alvos de 19 a 22 px | No mínimo 24 px, e maiores em tela de toque |
| Texto "Carregando…" | Esqueleto no formato do que vem |
| Três botões por conta em Usuários e caixa nativa do navegador | Menu "⋮" e confirmação da própria tela |

- **Novo no servidor:** `PATCH /api/v1/eu/preferencias` aceita `favoritas` (até 24, só nomes do catálogo; 422 `favoritas_invalidas` no resto). Sem migração.
- **Testes:** [`test_interface_visual.py`](../plataforma/testes/test_interface_visual.py) (novo) confere letras, cores, contraste nos dois temas, rótulos da auditoria e a lista de ferramentas; `test_favoritas_ficam_na_conta_e_so_aceitam_ferramentas_do_catalogo` cobre a gravação.
- **Na tela** (contas e arquivos sintéticos): capturas [`49`](../relatorios/interface/49-ferramentas-e-selecao.jpg), [`50`](../relatorios/interface/50-ferramenta-e-gaveta-escuro.jpg), [`51`](../relatorios/interface/51-auditoria-em-portugues.jpg), [`52`](../relatorios/interface/52-ferramentas-no-celular.jpg) e [`53`](../relatorios/interface/53-usuarios-no-celular.jpg).
- **Medido na tela**, com um medidor de contraste, tamanho de letra, alvo de clique e estouro horizontal: 25 telas em 1440, 768 e 390 px, nos temas claro e escuro, e o painel das 92 ferramentas em 1440 px (claro e escuro) e em 390 px (claro). Nenhum problema na versão final e nenhum erro no console.
- **Suíte completa**: em 2026-12-22 11:22–11:34 UTC, no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 em `127.0.0.1:8180` e `pdfcraft-cli 0.23.1`: **1.506 passed, 0 failed, 16 skipped, 1 xfailed**, em 2 partes paralelas (679 s) mais o fluxo principal sozinho (`pytest-20261222T112258Z-*` em [`relatorios/testes/`](../relatorios/testes/)). Pulados por estarem fora do ar: 5 do Keycloak, 5 do MinIO, 3 do token de teste e 1 do Nextcloud; mais 2 de ligação simbólica, que o Windows não deixa criar. O xfail é o mesmo de antes. Uma frase de ajuda em `paineis.js` mudou com a suíte em andamento; por isso os testes da interface e do código-fonte foram repetidos no fim (115 passed).
- **Não repetido:** a conferência no Docker. A mudança fica na interface e em um campo de preferência; a imagem precisa ser recompilada para levar a tela nova. A medição não substitui o teste com leitor de tela nem o uso num celular físico.

### 3.18 Problemas apontados por uma revisão automática externa (2026-12-22)

Pedido: corrigir os problemas dos pull requests 1 a 9 do repositório público e um achado à parte, todos de uma revisão automática (Codex Security). ADRs 72 a 74 e ajuste na 64; invariantes I28 a I34 em [`THREAT-MODEL.md`](../THREAT-MODEL.md). Cada problema foi confirmado no código antes de qualquer mudança. Os trechos propostos nos PRs não foram aplicados: a correção foi escrita aqui e, em alguns casos, seguiu outro caminho.

| Origem | Problema confirmado | Como ficou | Testes |
|---|---|---|---|
| PR 1 | Login de conta inexistente não tinha limite e ocupava memória e conexões do banco | Duas senhas conferidas por vez, fila curta, sem ocupar o banco; tempo igual em toda falha; auditoria somada ([`contas.py`](../plataforma/autospdf/contas.py)) | [`test_z_porta_do_login.py`](../plataforma/testes/test_z_porta_do_login.py) |
| PR 2 e 5 | Desfazer o login único deixava valendo tokens SCIM e links externos criados na conta | Saem também nuvens ligadas e autorizações do token A3; a tela mostra o que saiu | [`test_z_acessos_revogados.py`](../plataforma/testes/test_z_acessos_revogados.py) |
| PR 3 | A administração podia se pôr como titular do certificado A3 de outra pessoa | O cadastro só vale depois que o titular confirma; em caso de conflito, só o operador do servidor ([`token_a3.py`](../plataforma/autospdf/token_a3.py), migração 022) | [`test_y_token_a3.py`](../plataforma/testes/test_y_token_a3.py) |
| PR 4 | Troca de senha em andamento podia desfazer uma redefinição feita ao mesmo tempo | A gravação confere de novo a sessão e a senha | [`test_z_acessos_revogados.py`](../plataforma/testes/test_z_acessos_revogados.py) |
| PR 6 | Bilhete SAML pendente abria sessão depois de desfeita a ligação | Bilhetes apagados e uma trava por conta entre abrir e encerrar acesso ([`sso.py`](../plataforma/autospdf/sso.py)) | os mesmos |
| PR 7 | Resposta sem limite do modelo de IA esgotava a memória | Limite de tamanho e de prazo, sem compressão ([`modelo.py`](../plataforma/autospdf/adaptadores/modelo.py)) | [`test_x_ia.py`](../plataforma/testes/test_x_ia.py) |
| PR 8 | O instalador sem internet confiava nas somas que vinham no próprio pacote | Exige a soma do pacote, recebida por outro caminho, e recusa ligações simbólicas ([`instalar-offline.sh`](../scripts/instalar-offline.sh)) | [`test_pacote_offline.py`](../plataforma/testes/test_pacote_offline.py) |
| PR 9 | Chave de API vencida continuava valendo para trabalhos já na fila | O prazo é conferido de novo na execução ([`autorizacao.py`](../plataforma/autospdf/autorizacao.py)) | [`test_z_auditoria_acesso.py`](../plataforma/testes/test_z_auditoria_acesso.py) |
| Achado do link | Downloads simultâneos de arquivos grandes esgotavam a memória da plataforma | Baixar e mostrar miniaturas não carregam o arquivo; o resto reserva memória ([`memoria.py`](../plataforma/autospdf/memoria.py)) | [`test_z_memoria.py`](../plataforma/testes/test_z_memoria.py) |

- **Diferenças em relação aos PRs:** sem bloqueio por endereço no login (um erro de uma pessoa trancaria todos atrás do mesmo roteador); sem conferir permissões dos arquivos do pacote (um pendrive em FAT não as guarda, e o pacote bom seria recusado).
- **Achado durante o trabalho e corrigido:** as tabelas do token A3 não entravam na cópia de segurança. Um teste agora exige que toda tabela do banco esteja na cópia ou na lista do que fica de fora ([`test_d_backup.py`](../plataforma/testes/test_d_backup.py)).
- **O que uma segunda revisão e o teste de carga acharam na própria correção**, e foi corrigido com teste:
  - no Docker, os envios esperavam em `/tmp`, que é memória do contêiner: seis envios de 90 MB enchiam a pasta. Agora esperam cifrados no volume `dados` (`AUTOSPDF_DIR_ENVIOS`);
  - 12 miniaturas simultâneas de um arquivo grande derrubavam o núcleo: cada imagem é desenhada uma vez e o núcleo recebe no máximo 256 MB por vez;
  - um pedido que já tinha passado pela porta podia gravar chave, token, link ou nuvem logo depois da revogação: a credencial nova confere o acesso de novo;
  - o comando do token A3 que a tela mostra levava o e-mail sem proteção para o terminal do operador;
  - revogar o acesso durante um envio pelo celular fazia um esperar o outro, e o banco derrubava um dos dois (já acontecia antes, em menos casos);
  - pedidos iguais recusados por falta de memória esperavam um depois do outro; a sobra da última rajada de logins não ia para a auditoria; a migração 022 não reconhecia certificado que já tinha sido de outra conta.
- **Muda para quem já usa:** os certificados A3 já cadastrados voltam a ficar pendentes até a confirmação; o instalador sem internet pede a soma do pacote; "Desfazer login único" revoga mais coisas; pedidos com arquivos grandes podem receber "tente de novo em instantes"; resposta da IA acima de 1 MB é recusada.
- **Limites:** o do titular do token está na ADR 74 e em [`lacunas.md`](lacunas.md); a contagem que soma tentativas na auditoria fica na memória, e uma queda sem desligamento perde até um minuto dela; muitos arquivos grandes da mesma conta ao mesmo tempo passam um a um, e parte pode receber "tente de novo".
- **No Docker**, em 2026-12-22 07:30–07:38 UTC (a carga, às 07:56, numa instalação nova), com a imagem final, num projeto Compose à parte, com porta, segredos, volumes e imagem próprios. A instalação começou na imagem `0.1.0` anterior (migração 020) e foi atualizada para a nova (022):
  - `verificar_implantacao.py` **20/20** ([relatório](../relatorios/testes/verificacao-implantacao-20261222T073144Z.json)), `verificar_funcoes.py --registros` **79/79** ([relatório](../relatorios/testes/verificacao-funcoes-20261222T073418Z.json)), `verificar_isolamento.py --recriar` **13/13** ([relatório](../relatorios/testes/verificacao-isolamento-20261222T073620Z.json));
  - `verificar_carga.py` **8/8** ([relatório](../relatorios/testes/verificacao-carga-20261222T075612Z.json)): 12 downloads de 90 MB ao mesmo tempo, todos inteiros; miniaturas de 4 arquivos grandes diferentes ao mesmo tempo, todas mostradas; 60 logins errados ao mesmo tempo; `/saude` sem falha, com espera máxima de 2,1 s; nem a plataforma nem o núcleo caíram. Dos 6 envios de 90 MB simultâneos da mesma conta, 2 entraram e 4 receberam "tente de novo" (a tela envia um por vez);
  - a mesma carga **na versão anterior** derrubou a plataforma: downloads, miniaturas, envios e logins falharam, e o contêiner reiniciou ([relatório](../relatorios/testes/verificacao-carga-20261222T064623Z-versao-anterior.json)). A primeira versão da correção ainda falhava em miniaturas e envios ([relatório](../relatorios/testes/verificacao-carga-20261222T065556Z-antes-do-ajuste.json)).
- **Suíte completa**: em 2026-12-22 07:38–07:52 UTC, no Windows 11 com Python 3.12.10, núcleo Stirling 3.6.2 em `127.0.0.1:8180`, `pdfcraft-cli 0.23.1`, o MinIO de teste e o token de teste (SoftHSM2) no ar: **1.471 passed, 0 failed, 8 skipped, 1 xfailed**, em 2 partes paralelas (756 s) mais o fluxo principal sozinho (`pytest-20261222T073855Z-*` em [`relatorios/testes/`](../relatorios/testes/)). Pulados: 5 do Keycloak real e 1 do Nextcloud real (fora do ar) e 2 de ligação simbólica, que o Windows não deixa criar; esses 2 passaram no Linux, com os outros 7 do instalador (9/9), e o instalador também foi conferido no BusyBox. O xfail é o mesmo de antes: girar pela orientação do texto pede o Tesseract no núcleo, que só existe no Docker.
- **Não repetido:** o ensaio completo da instalação sem internet (pendência 15) e a assinatura com o token físico, que não mudou.

### 3.17 Lacunas declaradas (2026-12-22)

Pedido: resolver sete lacunas de [`lacunas.md`](lacunas.md). A matriz passou de 101 para 104 itens: **94 validados, 9 parciais, 1 bloqueado**. ADRs 67 a 71.

| Pedido | Como ficou | Testes |
|---|---|---|
| Word, Excel e PowerPoint 97-2003 | DOC, XLS e PPT entram pelo envio, como os atuais; o formato é confirmado pelo conteúdo e arquivo com senha é recusado ([`ole2.py`](../plataforma/autospdf/ole2.py), [`office.py`](../plataforma/autospdf/office.py)) | [`test_i_office_antigo.py`](../plataforma/testes/test_i_office_antigo.py), [`test_i_office.py`](../plataforma/testes/test_i_office.py) |
| Office com macro | Recusado até a pessoa declarar que aceita os riscos, um arquivo por vez e só na interface; a macro nunca é executada ([`riscos.py`](../plataforma/autospdf/riscos.py)) | os mesmos |
| Mão livre, polígono, nuvem, seta e carimbos | Operação "Desenhar e carimbar": anotações de verdade no PDF, mais marca-texto livre, linha, elipse e 23 carimbos em português ([`desenhos.py`](../plataforma/autospdf/desenhos.py), [`carimbos.py`](../plataforma/autospdf/carimbos.py)) | [`test_y_desenhar.py`](../plataforma/testes/test_y_desenhar.py) |
| Detecção de campos por IA | "Detectar com IA" em Criar campos: o modelo escolhe entre alvos numerados, o servidor calcula a posição e a pessoa revisa ([`campos_ia.py`](../plataforma/autospdf/campos_ia.py)). **IA-02 parcial:** falta um modelo real | [`test_x_ia_campos.py`](../plataforma/testes/test_x_ia_campos.py) |
| Página da web para PDF | Serviço coletor isolado, desligado por padrão ([`coletor.py`](../plataforma/autospdf/coletor.py), [`compose.pagina-web.yaml`](../compose.pagina-web.yaml)); só sites públicos, sem JavaScript | [`test_z_pagina_web.py`](../plataforma/testes/test_z_pagina_web.py) |
| Executar o JavaScript do PDF | Recusado por padrão; com o aceite, roda no verificador isolado e sem rede, e só os campos podem mudar ([`execucao_js.py`](../plataforma/autospdf/execucao_js.py)) | [`test_y_executar_javascript.py`](../plataforma/testes/test_y_executar_javascript.py) |

- **Aceite de riscos:** o servidor devolve o texto dos riscos e a declaração; só a pessoa logada na interface aceita, e o aceite fica na auditoria com a versão do texto. Chave de API, MCP, lote e automação não aceitam por ninguém. A administração pode proibir de vez (`AUTOSPDF_PERMITIR_MACRO_OFFICE` e `AUTOSPDF_PERMITIR_JAVASCRIPT_PDF`).
- **Na tela** (contas e arquivos sintéticos): macro com desistência e aceite ([`40`](../relatorios/interface/40-aceite-de-macro.jpg)), desenho e carimbo ([`41`](../relatorios/interface/41-desenhar-e-carimbar.jpg); no celular, [`42`](../relatorios/interface/42-desenhos-no-celular.jpg)), campos por IA simulada ([`43`](../relatorios/interface/43-campos-por-ia.jpg)), página da web ([`44`](../relatorios/interface/44-pagina-da-web.jpg)) e JavaScript ([`45`](../relatorios/interface/45-aceite-de-javascript.jpg), [`46`](../relatorios/interface/46-javascript-executado.jpg)).
- **Achados e corrigidos durante o lote:** (1) a prévia do carimbo saía sempre vermelha e com altura aproximada; agora usa a cor e a proporção que o servidor grava; (2) o botão novo empurrava "Páginas" para trás da busca em telas médias; (3) o rótulo sugerido pela IA levava a linha de preencher ("Assinatura: ____"); (4) um teste do serviço verificador travava porque ninguém lia a saída de erros dele; (5) o `.gitignore` escondia as amostras `.xls` e `.ppt` dos testes, que faltariam em qualquer cópia nova.
- **Revisão independente do código novo**, por um leitor que não participou da escrita, antes de fechar o lote. Achou 11 defeitos e levantou 2 suspeitas; ao corrigir, apareceram mais 2 (número com centenas de algarismos no estilo e lista de imagens vazia). Todos foram reproduzidos com testes que falhavam e depois corrigidos:
  - *arquivo pequeno que trava o serviço:* tabela de setores em círculo num `.doc` de poucos bytes, folha de estilo com aspas sem fechar, `@import` com milhares de espaços, número com centenas de algarismos e variáveis de CSS copiadas para cada elemento. A leitura agora gasta tempo e memória proporcionais ao arquivo;
  - *aviso de macro que podia ser contornado:* o projeto VBA com outro nome de parte passava sem o aceite. Agora valem também o tipo da ligação e o do conteúdo, e o projeto sai do pacote com qualquer nome;
  - *página da web:* uma variável de CSS podia remontar `url()` depois do filtro; um endereço quebrado derrubava a página inteira; um endereço interno do Azure que parece público era aceito; margem negativa ou altura de linha zero deixavam a página escrever sobre o endereço e a data do topo;
  - *JavaScript do PDF:* a conferência não via campo escondido ou mudado de lugar (agora aparece no resumo) nem ação trocada num botão (agora descarta o resultado);
  - *erro interno em vez de recusa:* `.xls` cortado no meio e números ou tipos fora do contrato em Desenhar e carimbar.
- **Dependências:** nenhuma nova. `lxml` e `certifi` já vinham com outras e agora são declaradas, porque o coletor as usa direto.
- **Falta:** IA-02 com um modelo real (pendência 4); sites reais variados na página da web; na tela, desenhar e executar JavaScript em PDF assinado (a exigência de confirmação é testada só no servidor).

### 3.16 Auditoria de segurança do projeto inteiro e preparo para a abertura (2026-12-21)

Pedido: verificar a segurança do projeto todo com o roteiro público [`cloudflare/security-audit-skill`](https://github.com/cloudflare/security-audit-skill) e, depois, melhorar o README para abrir o projeto à comunidade (ADR 66).

- **Método:** agentes de IA só de leitura, sobre uma cópia do código de 2026-12-21, anterior às correções. Passos: modelo de ameaças ([`THREAT-MODEL.md`](../THREAT-MODEL.md)); 27 blocos de código; segunda conferência de cada achado por outro agente; análise entre blocos; ciclo de vida de contas, sessões, chaves, links e trabalhos; comparação das rotas entre si; busca de variantes das falhas confirmadas. O relatório bruto descreve como explorar cada falha e não é publicado.
- **Resultado da revisão por blocos:** 64 achados; 56 confirmados (9 altos, 23 médios, 24 baixos), 4 refutados, 3 incertos e 1 fora de segurança. Os 3 incertos dependiam de bibliotecas que os agentes não leram e também receberam limite e teste.
- **Análise entre blocos:** 10 achados novos, 8 confirmados. **Ciclo de vida:** 6 novos, 5 procedem. **Rotas:** nenhum novo. **Variantes** (outros pontos com as mesmas causas): 2 novos, corrigidos. No total, 73 achados procedentes ou sem conclusão: 11 altos, 30 médios e 32 baixos, nenhum crítico. Cada um tem correção com teste ou decisão registrada abaixo.
- **O que mudou**, sempre com um teste que falhava antes (`test_z_auditoria_*.py`):
  - *Contas e credenciais:* bloqueio por senha errada que não tranca a dona da conta nem revela quem tem conta; contas e token A3 só com sessão; trabalhos com os escopos da chave que os pediu; SAML só liga pelo e-mail se a administração declarar que o provedor o confere; fim da conta encerra links externos, sessões, chaves e tokens SCIM; recuperar a administração de outra organização só quando ela está sem ninguém ativo.
  - *Serviço para todos:* limite de corpo antes do login, fila com rodízio, duração total e vigia, leituras pesadas fora da conexão do banco, resposta dos motores com teto.
  - *Arquivos hostis:* tetos de passos, memória e tempo nos leitores de PDF, Office, e-mail, HTML, SVG e EPUB, e na comparação, tarja, certificado A1 e Bates. No teto, a operação recusa ou avisa; nunca responde "limpo".
  - *Tarja por área:* páginas com recorte (CropBox) fora do comum punham a tarja no lugar errado; agora vale a interseção, conferida no núcleo real.
  - *Navegador:* nada da conta anterior fica na página depois que a sessão expira; documentação da API numa origem isolada.
- **O que muda para quem usa:** conta bloqueada responde "E-mail ou senha incorretos"; na tarja por expressão regular, `+` e `*` valem em menos lugares (a mensagem diz a linha e o motivo; `\d+-\d{2}` vira `\d{1,20}-\d{2}`); quem usa SAML e quer ligar contas existentes pelo e-mail precisa declarar `AUTOSPDF_SAML_EMAIL_CONFIAVEL=true`.
- **Mantido de propósito** (ADR 66): no OIDC, o primeiro login liga pelo e-mail confirmado também contas de administração e de outras organizações; redefinir a senha não revoga as chaves de API, e a tela avisa; o cadastro responde que um e-mail já existe.
- **Dependências:** 748 pacotes do SBOM consultados no OSV (só nomes e versões). 3 avisos, todos de pacotes Rust do PdfCraft: `rsa` (RUSTSEC-2023-0071, só no módulo de assinatura dele, que o AutosPDF não usa), `proc-macro-error` (RUSTSEC-2024-0370, sem manutenção) e `chrono` (RUSTSEC-2026-0543). A correção depende do projeto de origem.
- **Histórico Git:** sem chaves, tokens, CPFs ou processos reais.
- **Conferido no Linux**, com o código atual na imagem da plataforma, sem rede, raiz só de leitura e sem privilégios: prazo do PdfCraft com o processo neto encerrado, saída sem fim recusada, temporários removidos e certificado lido em processo separado. `caddy validate` aceita os dois arquivos do proxy.
- **Abertura:** código próprio sob AGPL-3.0 ([`LICENSE`](../LICENSE)), com o endereço do código em `/codigo-fonte`; README refeito; [`SECURITY.md`](../SECURITY.md), [`CONTRIBUTING.md`](../CONTRIBUTING.md) e modelo de issue. O repositório público começa com um histórico novo.
- **Lacunas:** a busca de variantes partiu dos 10 grupos mais graves (24 achados menos graves ficaram fora dela), e a leitura do histórico de mudanças não foi feita; a revisão não leu o código do Stirling e do PdfCraft, então 12 perguntas que dependem deles ficaram sem resposta; não houve teste de invasão nem auditoria humana independente; a pilha de desenvolvimento, com dados, ainda não foi atualizada com estas mudanças (a migração 021 foi exercida só nos testes e na instalação limpa). Um envio perto de 100 MB de e-mail ou HTML ainda pode consumir muita memória da plataforma.

### 3.15 Token A3 ligado ao servidor (2026-12-21)

Pedido: assinar com o token A3 espetado no USB do servidor, de qualquer computador, pelo navegador, a partir de uma descrição escrita da ideia; nenhum sistema existente foi copiado ou acessado. **SIG-06 passou de bloqueado a parcial** (ADR 65); a matriz ficou com 92 validados, 8 parciais, 1 bloqueado e nenhum pendente.

- **Assinador** ([`assinador.py`](../plataforma/autospdf/assinador.py), [`compose.token.yaml`](../compose.token.yaml)): contêiner próprio, o único que abre o token e lê o PIN; sem banco, sem dados de usuários e sem internet. Só assina um resumo SHA-2 montado pela plataforma e confere a assinatura antes de devolver. Testes: [`test_assinador.py`](../plataforma/testes/test_assinador.py) (18).
- **Proteção do PIN:** uma tentativa só; PIN recusado não se repete, nem depois de reiniciar; contador baixo só com liberação da administração; última tentativa, nunca; sem lugar gravável para registrar uma recusa, o PIN não é usado.
- **Plataforma** ([`token_a3.py`](../plataforma/autospdf/token_a3.py), migração 020): a administração cadastra o certificado com o titular; só o titular autoriza e revoga pessoas; a operação `assinar_token` só existe na sessão web e é reconferida na hora de assinar; assinatura PAdES incremental, conferida pelo validador do núcleo; auditoria de cada passo. Testes: [`test_y_token_a3.py`](../plataforma/testes/test_y_token_a3.py) (7).
- **Biblioteca PKCS#11 real:** SoftHSM2 atrás do assinador, na imagem da plataforma ([`token_teste.py`](../scripts/token_teste.py), [`test_z_token_softhsm.py`](../plataforma/testes/test_z_token_softhsm.py), 3).
- **Na tela** (dev_local com `--token-teste`): cadastro do certificado com a Ana como titular, autorização do Bruno e da Carla com confirmação, assinatura pelo Bruno sem PIN, carimbo na página, resumo da conferência, revogação (o Bruno deixou de ver o certificado) e auditoria com os seis registros: [`37`](../relatorios/interface/37-token-administracao.jpg), [`38`](../relatorios/interface/38-token-titular-autoriza.jpg), [`39`](../relatorios/interface/39-token-assinado-conferido.jpg).
- **Token físico:** com um token ligado a esta máquina, o titular rodou [`testar_token_real.py`](../scripts/testar_token_real.py), que assinou um PDF sintético no Windows pelo mesmo código do assinador; resultado e limites na seção 3.
- **Achados e corrigidos durante o lote:** (1) as recusas do assinador respondiam antes de ler o corpo, e o cliente via uma queda de conexão em vez do 401; (2) a `libpcsclite` da imagem é mais nova que o `pcscd` do Ubuntu 24.04 e do Debian 12, que recusam a conexão; (3) versão do `pcscd`, polkit e leitora ausente apareciam todos como "token ausente", e o diagnóstico passou a separá-los; (4) o volume de estado nascia do root, a marca do PIN recusado não era gravada e cada reinício gastaria uma tentativa do token; (5) na tela, os dados da assinatura ficavam espremidos no painel estreito e o botão de tirar do cadastro ficava fora da vista.
- **Falta:** a assinatura pela plataforma num servidor Linux com o token no USB (pendência 19). Não funciona junto com vários servidores (ADR 60).

### 3.14 Etapa 4 fechada: observabilidade, organizações, residência dos dados e instalação sem internet (2026-12-21)

Pedido: fechar os quatro itens restantes da etapa 4, em ordem, cada um com a própria ADR. **OBS-03, CLU-03, ARM-05 e OFF-02 passaram a validados**; a matriz ficou com 92 validados, 7 parciais, 2 bloqueados e nenhum pendente. Contrato público lido: `settings.yml.template` do Stirling (`storage.quotas`, equipes e chaves por escopo), além da documentação pública de planos. Nenhum código restrito foi lido.

- **Observabilidade (OBS-03, ADR 61)** ([`observabilidade.py`](../plataforma/autospdf/observabilidade.py), migração 017, [`compose.observabilidade.yaml`](../compose.observabilidade.yaml), [`implantacao/observabilidade/`](../implantacao/observabilidade/)): rastreamento distribuído próprio em OTLP/HTTP, desligado por padrão, da requisição web ao trabalhador (o `traceparent` vai no trabalho) e ao núcleo, verificador e PdfCraft; atributos só de uma lista fechada, sem nomes nem segredos; coletor de fora da rede local recusado sem `AUTOSPDF_OTEL_ENVIO_EXTERNO=true` e https. Métricas de cada processo pelo sinal de vida (ADR 60), escopo de chave `metricas`, painel do Grafana provisionado, 11 alertas do Prometheus e Jaeger, numa rede sem saída. Guia em [`instalacao.md`](instalacao.md), seção 4.12. Testes: [`test_y_observabilidade.py`](../plataforma/testes/test_y_observabilidade.py) (17) e o ensaio real.
- **Organizações (CLU-03, ADR 62)** (migração 018, [`autorizacao.py`](../plataforma/autospdf/autorizacao.py), [`armazenamento.py`](../plataforma/autospdf/armazenamento.py), [`scim.py`](../plataforma/autospdf/scim.py)): a organização fica acima das equipes; a condição de organização entrou em `PODE_LER` e nas buscas de conta e equipe, então todo acesso cruzado responde 404 e fica na auditoria; gatilhos no banco recusam ligações entre organizações; chave de dados por organização (HKDF da chave mestra) e prefixo `organizacoes/<id>/`; cota com trava e alerta; administração da organização separada da administração da instalação; página Organizações. Testes: [`test_y_organizacoes.py`](../plataforma/testes/test_y_organizacoes.py) (13) e 16 mutações, todas detectadas.
- **Residência dos dados (ARM-05, ADR 63)** (migração 019, `carregar_destinos`, `mover_organizacao`, `autospdf mover-organizacao`): destinos nomeados num arquivo JSON (disco ou S3 com endpoint, região, balde, prefixo e conta próprios; segredo só por arquivo); destino por organização; o objeto sai cifrado e o destino fica gravado nele; sem o destino, a gravação falha em vez de ir para o padrão; a mudança copia, confere decifrando, aponta e apaga a origem, e pode ser retomada; os servidores conferem os destinos em uso; backup e restauração por destino. Guia em [`instalacao.md`](instalacao.md), seção 4.13. Testes: [`test_y_residencia.py`](../plataforma/testes/test_y_residencia.py) (8), o teste do MinIO real com dois baldes e duas contas, e 21 mutações (20 detectadas, 1 equivalente).
- **Instalação sem internet (OFF-02, ADR 64)** ([`pacote_offline.py`](../scripts/pacote_offline.py), [`instalar-offline.sh`](../scripts/instalar-offline.sh), [`ensaio_offline.py`](../scripts/ensaio_offline.py)): pacote com as imagens salvas pelo digest, manifesto, somas SHA-256 e o projeto sem segredos; instalador POSIX que confere tudo antes de carregar; `up --no-build --pull never`; conferência com a imagem da plataforma. Guia em [`instalacao.md`](instalacao.md), seção 2, "Instalação sem internet". Testes: [`test_pacote_offline.py`](../plataforma/testes/test_pacote_offline.py) (3), 11 mutações, todas detectadas, e o ensaio numa rede sem saída.
- **Achados e corrigidos durante o lote:** o ensaio sem internet falhou três vezes antes de passar, e em todas o instalador parou antes de subir qualquer coisa: (1) no Windows, o `imagens.txt` saía com `\r\n` e o shell lia o nome do arquivo com um `\r` no fim; (2) o `docker save --platform` grava um índice novo só com o manifesto da plataforma, e o `docker load` registrava outro digest; (3) salva pela referência com digest, a imagem carregada ficava sem nome e o Compose não a encontraria. Agora o pacote é salvo pela etiqueta e sem `--platform`, a montagem e a conferência verificam o digest no `index.json` de cada arquivo e recusam `\r` nos arquivos que o shell lê, e o instalador também recusa `\r`; cada defeito ganhou um caso de teste. Na suíte, o alerta de cota usava uma série que só existe com alguma cota definida, e um trecho de rastro filho podia sair terminando depois do pai no Windows (seção 3); a imagem foi recompilada com a correção e as verificações no Docker e o ensaio sem internet foram repetidos com ela. Na residência: a mudança de destino deixava uma cópia ruim no destino novo quando a conferência falhava, e a amostra do conjunto contava como ausentes os objetos levados a outro destino; ambos corrigidos com teste.

### 3.13 Vários servidores em conjunto (2026-12-21)

Pedido: "pode começar os vários servidores em conjunto". Terceiro lote da etapa 4 (ADR 60). **CLU-02 passou a validado** numa máquina só, com dois servidores que se enxergam apenas pelas portas publicadas; falta conferir entre duas máquinas de verdade. Contrato público lido: as opções `cluster.*` do `settings.yml.template` e as classes `InProcessJobStore` e `LocalDiskFileStore` de `app/common` (MIT). Nenhum código restrito foi lido. O Stirling usa um Valkey para o registro de nós e as travas; aqui o PostgreSQL, que já é compartilhado, faz esse papel, sem serviço novo.

- **Registro e conferências** ([`servidores.py`](../plataforma/autospdf/servidores.py), migração 016): cada processo (web e trabalhador) se registra na tabela `nos` e manda um sinal a cada 15 s com o nome do servidor, o papel, a versão, a impressão de cada chave mestra (HMAC da própria chave; a chave não sai do servidor), a primária e o destino dos objetos. A cada sinal confere: chaves usadas pelo banco e primárias dos outros presentes aqui; material que abre uma chave de dados gravada com ela; mesmo destino e uma amostra de 3 objetos sorteados existindo nele. Um erro tira o nó do rodízio (`/pronto` 503, componente `servidores`) e o trabalhador para de pegar trabalho, sem reiniciar; só nós aptos servem de referência, então quem chega mal configurado sai sozinho sem derrubar os outros.
- **Chaveiro e rotação** ([`armazenamento.py`](../plataforma/autospdf/armazenamento.py), [`__main__.py`](../plataforma/autospdf/__main__.py)): cada nó relê o `chaves.json` quando ele muda e aceita só acréscimos; `rotacionar-chave` acrescenta, espera todos os servidores aptos anunciarem a chave nova e só então a ativa para o conjunto (tabela `conjunto`), re-embrulha as chaves de dados e audita; se falta algum, lista quais e `--ativar` conclui depois. Uma plataforma sem chaveiro só cria um novo se o banco estiver vazio ("copie o chaves.json do primeiro servidor").
- **Entre servidores** ([`tls_interno.py`](../plataforma/autospdf/tls_interno.py)): `autospdf gerar-tls-interno` (e [`scripts/gerar_tls_interno.py`](../scripts/gerar_tls_interno.py)) cria a autoridade interna e os certificados; banco com TLS obrigatório pela rede e conferência do nome (`AUTOSPDF_DB_TLS=verificar`, [`pg_hba-conjunto.conf`](../implantacao/pg_hba-conjunto.conf)); plataformas em TLS mútuo; o Caddy do principal distribui entre elas com verificação no `/pronto` ([`Caddyfile.conjunto`](../implantacao/Caddyfile.conjunto)). Sobreposições [`compose.servidores.yaml`](../compose.servidores.yaml) (principal) e [`compose.servidor-adicional.yaml`](../compose.servidor-adicional.yaml) (os outros); guia em [`instalacao.md`](instalacao.md), seção 4.11.
- **Vagas do assistente de IA** valem para o conjunto (`ia.VagasBanco`, *advisory locks* numa conexão própria por pedido).
- **Tela e métricas:** Administração → Servidores (servidor, papel, situação, versão, último sinal, problemas); `autospdf_servidores{estado}` e `autospdf_servidor_apto`.
- **Testes:** [`test_y_servidores.py`](../plataforma/testes/test_y_servidores.py) (24) e [`test_z_servidores_processos.py`](../plataforma/testes/test_z_servidores_processos.py) (2, com processos `autospdf servidor` de verdade: TLS mútuo recusando quem não tem certificado, servidor com chaveiro de outra instalação fora do rodízio enquanto os outros seguem, rotação em duas fases, servidor morto como "sem sinal" e plataforma sem chaveiro recusada num banco em uso). Mutações conferidas: sem o filtro de aptos caem 3 testes; sem o bloqueio do trabalhador inapto, sem a abertura da chave de dados, com a recarga aceitando chave alterada e sem a espera da rotação, cai 1 em cada.
- **Achados e corrigidos durante o lote:** dois chaveiros criados no mesmo segundo recebiam o mesmo nome de chave (agora com sufixo aleatório); um servidor mal configurado que chegava depois derrubava os que estavam (agora só os aptos servem de referência); o "sem sinal" nunca aparecia porque o `now()` do PostgreSQL fica parado dentro da transação; as conexões guardadas no pool morriam com um reinício do banco e cada uma falhava um pedido (agora o pool confere a conexão antes de entregá-la, com teste que derruba as conexões no PostgreSQL); e, no ensaio no Docker, o `--force-recreate` remove o banco antes de parar a plataforma, de modo que o processo antigo não consegue gravar o fim e ficaria "sem sinal" por 7 dias (o mesmo num reinício da máquina): agora o processo calado que foi substituído por outro do mesmo servidor e papel passa a encerrado, com o aviso `encerrado_sem_aviso`, enquanto uma réplica que morre com a outra rodando continua "sem sinal" (teste e duas mutações; na pilha de desenvolvimento, depois de um `--force-recreate`, 0 processos "sem sinal").

### 3.12 Armazenamento S3 com MinIO (2026-12-21)

Pedido: "pode começar o S3 com MinIO". Segundo lote da etapa 4 (ADR 59). **ARM-04 passou a validado** contra um MinIO local; falta conferir com o provedor que o escritório escolher. Contrato público lido: `storage.provider`, `storage.s3` e `cluster.artifactStore` no `settings.yml.template` do Stirling (S3 marcado como Pro/Enterprise). Nenhum código restrito foi lido.

- **Destinos** ([`armazenamento.py`](../plataforma/autospdf/armazenamento.py)): `DestinoLocal` (o layout de sempre) e `DestinoS3`, com a mesma chave `<prefixo>objetos/aa/bb/<id>.bin`. O envelope AES-256-GCM é feito antes: o S3 só recebe conteúdo cifrado; a chave mestra fica no volume `chaves` e as chaves de dados no banco. Leitura limitada ao tamanho registrado + 28 bytes; objeto alterado, trocado ou maior é recusado.
- **Cliente S3 próprio** ([`adaptadores/s3.py`](../plataforma/autospdf/adaptadores/s3.py)), sobre o httpx, sem SDK nem dependência nova: assinatura AWS v4 conferida com 4 exemplos publicados pela AWS; corpo assinado; TLS sempre verificado (CA própria opcional); sem redirecionamento nem proxy do ambiente; 3 tentativas em 5xx e falha de conexão; endpoint privado ou desta máquina só com `AUTOSPDF_S3_ENDERECOS_PRIVADOS=true`, http só nesse caso; sem DNS na partida, a conferência do endereço fica para o primeiro pedido (a plataforma sobe e o `/pronto` aponta a falha); nunca cria balde nem usa a cadeia de credenciais da AWS.
- **Passagem e cópias:** `autospdf copiar-objetos --de local|s3 --para local|s3` copia o que falta sem decifrar, confere cada objeto decifrando no destino, nunca apaga a origem e registra `armazenamento.copiar` na auditoria (rótulo em português na tela). Backup e restauração leem e gravam pelo destino configurado; a restauração recusa caminho de objeto fora do padrão no manifesto.
- **Implantação:** variáveis `AUTOSPDF_ARMAZENAMENTO` e `AUTOSPDF_S3_*` no `compose.yaml` e no `.env.example`; segredos `s3_segredo.txt` e `s3_ca.pem` criados vazios por `gerar-segredos.sh`; [`compose.s3-externo.yaml`](../compose.s3-externo.yaml) dá ao trabalhador a saída para um S3 fora da máquina; `/pronto` ganhou `armazenamento`, e as métricas, `autospdf_armazenamento_info{tipo}`. Guia em [`instalacao.md`](instalacao.md), seção 4.10, com a política mínima da conta e a passagem em duas fases.
- **MinIO real e local** ([`scripts/minio_teste.py`](../scripts/minio_teste.py)): contêiner `autospdf-teste-minio` (compilação da Chainguard fixada por digest, porque o projeto MinIO deixou de publicar imagens; dados em tmpfs; só em 127.0.0.1:19000), TLS com CA própria, baldes `autospdf-teste` e `autospdf-outro` e a conta `autospdf-plataforma` com a política mínima (só `autospdf/*`). `conectar` liga o MinIO à rede `interna` da pilha e gera a sobreposição do Docker; `dev_local.py --minio-teste` usa o MinIO na interface.
- **Testes:** [`test_y_armazenamento_s3.py`](../plataforma/testes/test_y_armazenamento_s3.py) (12, com o S3 simulado de [`s3_simulado.py`](../plataforma/testes/s3_simulado.py), que confere a assinatura de cada pedido) e [`test_z_minio_real.py`](../plataforma/testes/test_z_minio_real.py) (4, pulado sem o MinIO no ar): política mínima recusando outro prefixo, outro balde e criação de balde (403); segredo errado (403 `SignatureDoesNotMatch`, sem o segredo na mensagem); TLS sem a CA recusado; adulteração, troca e objeto maior detectados no balde real; `copiar-objetos` pela linha de comando nas duas direções; backup a partir do S3 e restauração em outro prefixo. Com `AUTOSPDF_TESTE_S3=1`, a suíte inteira guarda os objetos no MinIO, sob um prefixo novo por sessão. Mutações conferidas: sem a recusa de endereço privado, sem a conferência na cópia, sem a validação de caminho do manifesto, sem o limite de leitura e com o modo S3 ignorado pelo conftest, cai 1 teste em cada.
- **Achados e corrigidos durante o lote:** o DNS do S3 fora do ar na partida derrubava a plataforma em vez de deixá-la degradada (agora confere no primeiro pedido, com teste); a cópia de objetos encerrava com rastreamento de pilha em erro do S3 (agora mensagem e código 2); o MinIO de teste com 512 MiB ficava no limite com a suíte e a pilha juntas (agora 1 GiB, tmpfs incluído).

### 3.11 Login único e SCIM com o Keycloak (2026-12-21)

Pedido: "pode começar o login único com o Keycloak". Primeiro lote da etapa 4 (ADR 58). **SSO-01 (OIDC) e SSO-02 (SAML) passaram a validados**; **SSO-03 (SCIM) ficou parcial** (sem provedor real; o Keycloak só provisiona por SCIM com extensão). Contrato público lido: `settings.yml.template` do Stirling (oauth2/keycloak; SAML marcado como só para clientes Enterprise). Nenhum código restrito foi lido.

- **OIDC** ([`adaptadores/oidc.py`](../plataforma/autospdf/adaptadores/oidc.py), [`sso.py`](../plataforma/autospdf/sso.py)): fluxo de código com PKCE S256, `state` e `nonce` de uso único presos ao navegador (cookie HttpOnly de 10 min), emissor https (http só em loopback) conferido na descoberta, ID token só com chaves assimétricas, releitura das chaves em até 30 s quando surge uma nova.
- **SAML** ([`adaptadores/saml.py`](../plataforma/autospdf/adaptadores/saml.py), `signxml`): pedido HTTP-Redirect assinado; resposta aceita só com uma asserção, filha direta, sem DTD e sem cifra, assinada pelo certificado configurado (SHA-2); tudo lido da parte assinada; asserção de uso único; o POST do provedor vira um bilhete de 1 min que só o navegador que começou o login troca pela sessão. Metadados em `/api/v1/sso/saml/metadados`.
- **Contas:** identidade = protocolo + emissor + sujeito; primeira ligação pelo e-mail confirmado; conta já ligada não troca de dono (`conta_ja_ligada`); `AUTOSPDF_SSO_CRIAR_CONTAS` desligado; senha provisória não trocada é descartada na primeira ligação; `AUTOSPDF_SSO_EXCLUSIVO` deixa a senha só para a administração. Migração 014.
- **SCIM 2.0** ([`scim.py`](../plataforma/autospdf/scim.py), migração 015): `/scim/v2` com Users e Groups (= equipes), filtros `eq`/`and`, PATCH nos formatos do Entra ID e do Okta, token gerado pela administração (guardado como hash). Contas de administração ficam invisíveis e intocáveis; `roles` é ignorado; excluir desativa e encerra acessos; excluir grupo esvazia e preserva a equipe.
- **Tela:** botões "Entrar com …" na entrada ([`login_unico.js`](../plataforma/autospdf/web/login_unico.js)), mensagem de cada recusa (`?sso=erro&motivo=`, retirada do endereço), formulário de senha recolhido em "Acesso da administração com senha" no modo exclusivo; em Administração, coluna **Acesso** e **Desfazer login único** em Usuários, e a página **Login único e SCIM** (provedores, metadados, endereço e tokens SCIM exibidos uma vez); rótulos novos na auditoria (ator "Provedor (SCIM)").
- **Keycloak real e local** ([`scripts/keycloak_teste.py`](../scripts/keycloak_teste.py)): contêiner `autospdf-teste-kc` (Keycloak 26.8.3, 1 GB, portas só em 127.0.0.1), realm com cliente OIDC confidencial (PKCE), cliente SAML que exige pedido assinado, contas com e sem e-mail confirmado e TLS com CA própria. `dev_local.py --keycloak-teste [--sso-exclusivo]` liga tudo na interface.
- **Implantação:** variáveis no `compose.yaml` e no `.env.example`; segredos `oidc_client_secret.txt`, `saml_idp_cert.pem`, `saml_sp_chave.pem`, `saml_sp_cert.pem` e `sso_ca.pem` criados vazios por `gerar-segredos.sh` (vazio = desligado; uma CA vazia não quebra mais o TLS). `verificar_implantacao.py` ganhou a etapa "login único e SCIM desligados por padrão". O Caddy já encaminhava `/scim/*` e apagava query strings e o `Authorization` dos registros.
- **Dependências novas:** PyJWT 2.15.1 (MIT) e signxml 5.6.1 (Apache-2.0), com lxml, tsp-client, requests, urllib3 e charset-normalizer; `restricoes.txt`, inventário, SBOM e [`AVISOS-TERCEIROS.md`](licencas/AVISOS-TERCEIROS.md) atualizados (ponto de atenção: libiconv LGPL-2.1 dentro das rodas do lxml).
- **Testes:** [`test_y_sso_oidc.py`](../plataforma/testes/test_y_sso_oidc.py) (35), [`test_y_sso_saml.py`](../plataforma/testes/test_y_sso_saml.py) (27, com 12 adulterações e XSW em dois lugares), [`test_y_scim.py`](../plataforma/testes/test_y_scim.py) (20), [`test_z_keycloak_real.py`](../plataforma/testes/test_z_keycloak_real.py) (5, pulado sem o Keycloak no ar) e 3 checagens estáticas novas da interface. Mutações conferidas: tirar a conferência de público, de destinatário ou a amarração do bilhete derruba exatamente 3 testes SAML; mostrar admins ao SCIM ou aceitar token revogado derruba 4; não encerrar sessões ao excluir derruba 1.
- **Tela, no navegador (dev_local com o Keycloak):** criar a conta da Ana, entrar por OIDC (login no Keycloak) e por SAML (sessão do Keycloak reaproveitada), mensagem de recusa, gerar e revogar token SCIM, desfazer o login único, modo exclusivo com a senha recolhida e entrada do administrador por ela, rótulos na auditoria.
- **Achados na conferência de tela e corrigidos:** o token SCIM continuava exibido depois de revogado (agora some); a coluna Acesso ocupava quatro linhas (texto curto, protocolos na dica do mouse).

### 3.10 Editor livre de parágrafos (2026-12-21)

Pedido: "pode começar o editor livre de parágrafos". Duas operações novas, de 90 para 92 no catálogo (ADR 57). **PDF-32 passou a validado** (testes em [`paridade.csv`](paridade.csv)).

- **Ler** ("Editar texto do PDF", `ler_paragrafos`, grupo Editar): o PdfCraft (`text_paragraphs`) lê até 50 páginas no verificador isolado; texto, caixa, fonte e tamanho de cada parágrafo vão para um relatório cifrado, e o trabalho leva só contagens. No visualizador, o botão **Editar texto desta página** lê a página aberta e abre o editor.
- **Editar** ([`editor_texto.js`](../plataforma/autospdf/web/editor_texto.js)): a página com os parágrafos marcados; um clique seleciona, e o painel muda texto, fonte (Helvetica, Times, Courier), negrito, itálico, sublinhado, tamanho, cor, alinhamento, posição (campos ou arrastar) e largura, ou apaga. A prévia é aproximada (em página girada, só a posição). O cliente confere os limites, mas quem decide é o servidor.
- **Aplicar** (`editar_paragrafos`, só pelo editor e pela API): recebe o número da leitura e, por parágrafo, página, número e o que muda. A geometria vem da leitura guardada no servidor; ela só vale para a versão lida e para quem a pediu. O PdfCraft relê a página antes de editar (diferença → nada é gravado), edita do último parágrafo para o primeiro e relê depois; o pypdf confere páginas não editadas, texto novo, apagados, tamanho e posição. Sobreposição com outro texto vira aviso por página. PDF assinado exige confirmação.
- **Sondas do PdfCraft 0.23.1 que definiram o desenho** ([`paragrafos.py`](../plataforma/autospdf/paragrafos.py), adaptador): sem listagem prévia, apagar um parágrafo renumera os seguintes; um parágrafo editado pode ser relido junto do vizinho; em página girada, as caixas vêm na orientação exibida e o deslocamento é aplicado na original (conversão conferida nas rotações 90, 180 e 270); emoji falha com "no glyph" (vira `caracteres_nao_aceitos`, sem gravar).
- **Testes:** [`test_y_editar_paragrafos.py`](../plataforma/testes/test_y_editar_paragrafos.py) (14), `test_verificador_http.py::test_editor_de_paragrafos_via_http`, `test_interface_estatica.py::test_editor_de_texto_tem_tela_propria`; checagem nova em `scripts/verificar_funcoes.py` (`verificar_editor_paragrafos`).
- **Tela, no navegador (dev_local):** como administrador, com uma petição sintética: abrir pelo visualizador, mudar o título (texto, 16 pt, negrito, azul, centralizado, largura 451) e arrastar outro parágrafo para cima do de baixo; o resultado saiu conferido, com o aviso de sobreposição na página 1, e o PDF novo bate com a prévia. Depois, "Editar a versão nova", recusa de mover para fora da página (aplicar fica desativado), desfazer, apagar e aplicar (v3), e o botão "Editar parágrafos" no histórico. Console sem erros.
- **Achados na conferência de tela e corrigidos:** o botão "Desfazer alterações deste parágrafo" não acendia depois de mudar um campo (o painel agora se atualiza a cada alteração); o contador dizia "0 parágrafos alterados, 1 apagado" e a nota do resultado contava o apagado como alterado (textos refeitos). Na revisão do código: quebrar uma linha com Enter, sem mudar as palavras, não contava como alteração.
- **Achados nos testes e corrigidos:** a conferência exigia achar o parágrafo editado sozinho na releitura, o que falhava quando o PdfCraft o lia junto do vizinho (agora confere pelo texto e marca a página em `sobreposicoes`); um `replaceChildren(..., cond ? x : null)` escreveria "null" na tela (pego pelo teste estático).

### 3.9 Fechamento das etapas 1 e 2 e políticas obrigatórias (2026-12-21)

Pedido: "fechar os pendentes das etapas 1 e 2 e o AUT-03". Oito operações novas, de 82 para 90 no catálogo. Passaram a **validados** (teste de cada um em [`paridade.csv`](paridade.csv)):

- **PDF-35, informação oculta e revisões anteriores** (ADR 48): procurar (só contagens), remover por categoria e recuperar a versão salva antes de uma atualização incremental. [`test_y_oculto_acessibilidade.py`](../plataforma/testes/test_y_oculto_acessibilidade.py).
- **PDF-33, acessibilidade** (ADR 49): verificar (32 regras do PdfCraft) e corrigir o que é automático, sem declarar PDF/UA. Mesmo arquivo de testes.
- **PRO-03, limites** (ADR 50): `scripts/verificar_limites.py` confere memória, CPU, processos e `/tmp` de cada contêiner e roda sondas de estouro; o prazo do núcleo vira `tempo_excedido` ([`test_y_limites.py`](../plataforma/testes/test_y_limites.py)).
- **INT-01, Nextcloud**: além do contrato simulado, um Nextcloud 31 real, novo e vazio, com TLS verificado ([`scripts/nextcloud_teste.py`](../scripts/nextcloud_teste.py), [`test_c_nextcloud_real.py`](../plataforma/testes/test_c_nextcloud_real.py)).
- **USO-01, créditos do fornecedor**: 1.001 chamadas seguidas ao núcleo, acima da franquia, sem nenhuma recusa ([`test_y_franquia.py`](../plataforma/testes/test_y_franquia.py)).
- **SIG-05, carimbo de tempo** (ADR 51): pelo núcleo, conferido pela plataforma; autoridade simulada local ([`test_y_carimbo.py`](../plataforma/testes/test_y_carimbo.py)).
- **DOC-09, papéis** (ADR 52, migração 011): leitor, comentarista e editor ([`test_y_papeis.py`](../plataforma/testes/test_y_papeis.py)).
- **SIG-04, pedidos de assinatura** (ADR 53, migração 012): em ordem, cada pessoa com o próprio certificado ([`test_y_pedidos_assinatura.py`](../plataforma/testes/test_y_pedidos_assinatura.py)).
- **INT-04, envio pelo celular** (ADR 54, migração 013): QR Code de uso limitado, só envio ([`test_y_celular.py`](../plataforma/testes/test_y_celular.py)). Dependência nova: `segno` 1.6.6 (BSD-3-Clause), no inventário, no SBOM e nos avisos de terceiros.
- **AUT-03, políticas obrigatórias** (ADR 55): na entrada e na saída externa, por todos os caminhos ([`test_y_politicas.py`](../plataforma/testes/test_y_politicas.py)).

**PDF-32 passou a parcial** (ADR 56): "Substituir texto" e "Anotar e destacar" (destaque, sublinhado, risco, caixa de texto, retângulo e nota) pelo PdfCraft, com conferência pelo pypdf ([`test_y_editar_pagina.py`](../plataforma/testes/test_y_editar_pagina.py), `test_verificador_http.py::test_editar_pagina_via_http`). Falta o editor livre de parágrafos (pendência 5).

**Não fecham sem terceiros:** INT-02 e INT-03 (aplicativos OAuth reais do escritório), SIG-06 (na época, token A3 fora do alcance do servidor; ver seção 3.15) e a conferência das telas do certificado (CER-01, SIG-02), porque a ferramenta de automação do navegador recusa enviar arquivos de certificado (pendência 2).

- **Tela, no navegador (dev_local):** como Ana, "Anotar e destacar" com caixa de texto desenhada na página e "Substituir texto" com a troca visível no lugar; o diálogo do QR Code e a página do celular em tamanho de celular; como administrador, Administração › Políticas: ligar, salvar, conferir a auditoria (valor anterior e novo) e voltar ao padrão.
- **Achados na conferência de tela e corrigidos:** a caixa de texto saía com letras na cor escolhida (a cor agora é o fundo, com letras pretas); o campo "Trecho a destacar" aparecia como senha (só parâmetros com "senha" no nome ficam mascarados).
- **Achados nos testes e corrigidos:** a auditoria descartava o detalhe aninhado das políticas (agora campos planos, com o valor anterior); **restaurar uma cópia de backup feita antes da migração 011 falhava quando havia links externos**, porque o papel padrão violava a regra "link é sempre leitor". Achado pela suíte completa (o teste isolado não tinha link); o teste agora cria um link e a restauração aplica o mesmo ajuste da migração.
- **Ferramenta nova para a pendência 2:** [`scripts/gerar_certificado_teste.py`](../scripts/gerar_certificado_teste.py) gera um `.p12` autoassinado descartável, com a senha em arquivo.

### 3.8 Assistente de IA (2026-12-20)

- **Incorporado (IA-01, agora parcial):** em Detalhes do arquivo (e no botão de brilho do visualizador), quatro modos:
  - **Perguntar** e **Resumir**, com citações de página que o servidor procura no texto daquela página. O que não achar aparece como "Não encontrado no texto", e o clique na página abre o visualizador nela;
  - **Pedir uma ação:** propõe passos entre 32 operações. A proposta fica selada no banco, presa à pessoa e à versão, vale 30 minutos e uma vez, e só vira trabalho quando a pessoa clica em Executar;
  - **Nome e pasta:** sugere; só aplica se o dono quiser.
- **Como funciona (ADR 47):**
  - desligado por padrão;
  - modelo local na rede do escritório (API compatível com OpenAI, só em endereço privado) ou Anthropic pelo SDK oficial. A Anthropic exige `AUTOSPDF_IA_ENVIO_EXTERNO=true`, a chave em arquivo e a confirmação de quem usa a cada pedido;
  - quem lê o documento só responde; quem propõe ações não vê o documento. Uma instrução escondida no PDF não chega a virar operação;
  - documento longo não é cortado: a tela sugere intervalos de páginas que cabem no limite;
  - a auditoria guarda só metadados.
  - **Com a Anthropic, o *fallback* do lado do servidor fica ligado:** se o modelo recusar, a própria Anthropic tenta outro modelo dela.
- **Contratos simulados localmente** ([`ia_simulada.py`](../plataforma/testes/ia_simulada.py)): chat completions da OpenAI (o formato do Ollama, do vLLM e do llama.cpp) e Messages API da Anthropic. O simulador confere a chave, a ausência de `temperature` e de `thinking`, o esquema, o esforço, os *fallbacks* e a recusa. `dev_local.py --ia-simulada [local|externo]` liga o assistente na tela.
- **Achados na conferência de tela e corrigidos:**
  - a mensagem de documento longo trocava a vírgula da frase por ponto ("4.080 caracteres. acima do limite"). O teste passou a conferir o texto, falhou com o código antigo e passou depois da correção;
  - a seção fechava ao executar os passos;
  - sobrava espaço vazio na proposta;
  - o rodapé dizia "das páginas 3";
  - os quatro modos quebravam a linha de forma irregular na gaveta.
- **Implantação:**
  - variáveis `AUTOSPDF_IA_*` só no serviço `plataforma`, que é quem chama o modelo;
  - *secret* `ia_chave`, criado vazio pelo `gerar-segredos.sh`. Quem já tem a instalação roda o script de novo antes do `docker compose up`;
  - SDK `anthropic` 2.23.0 (Apache-2.0) e 6 dependências na imagem, pelo extra `ia`;
  - inventário e SBOM regenerados (738 componentes); textos de licença em `docs/licencas/terceiros/anthropic-sdk-python/`;
  - o verificador de implantação ganhou a checagem "desligado por padrão, ou envio externo só com confirmação";
  - conferido no Docker em 2026-12-21: implantação 19/19, funções 60/60 e isolamento 13/13 (início da seção 3).
- **Testes:** [`test_x_ia.py`](../plataforma/testes/test_x_ia.py) (25, com 14 casos da regra de rede). Seis mutações foram conferidas, e cada uma fez algum teste falhar:
  - citação sempre conferida;
  - sem confirmação do envio externo;
  - planejador vendo o documento;
  - sem trava de rede privada;
  - corte silencioso;
  - proposta reutilizável.

### 3.7 Conectores Google Drive e Microsoft (2026-12-20)

- **Incorporado (INT-02 e INT-03, agora parciais):** cada pessoa conecta a própria conta do Google Drive ou do Microsoft (OneDrive e bibliotecas do SharePoint), navega pelas pastas, importa PDFs (Documentos Google e arquivos do Office chegam convertidos em PDF pelo provedor) e, se a administração liberar, envia uma cópia com confirmação. Nada fica ligado sem o aplicativo OAuth do escritório ([`instalacao.md`](instalacao.md), seção 4.7).
- **Como funciona (ADR 46):** OAuth pelo servidor com PKCE; o `state` é de uso único e amarrado ao navegador que começou; os tokens ficam selados pelo chaveiro (migração `009_nuvens.sql`, tabela no backup). Renovação automática, com uma nova tentativa depois de um 401; autorização revogada no provedor vira "conecte de novo" na tela. Links pré-autenticados do Microsoft só em HTTPS e nos domínios permitidos, sem o token. Envio sempre cria arquivo novo, só pelo dono, fora do MCP.
- **Contrato simulado localmente** ([`nuvem_simulada.py`](../plataforma/testes/nuvem_simulada.py)): servidor de autorização (confere PKCE, código de uso único, URI de retorno e segredo), Drive API v3 (paginação, drives compartilhados, exportação, envio em etapas) e Graph v1.0 (refresh rotativo, sites seguidos, download por redirecionamento, envio em partes). `dev_local.py --nuvem-simulada` liga os dois na tela com uma página de consentimento local.
- **Achado e corrigido com teste:** a biblioteca HTTP registrava em INFO a URL de cada chamada de saída, o que gravaria links pré-autenticados do Microsoft e caminhos do Nextcloud no registro da plataforma (`test_logs_nao_registram_urls_de_saida`). O proxy passou a mascarar todas as query strings, não só o token dos links.
- **Achados na conferência de tela e corrigidos:** com cinco abas a 1280 px, a busca cobria a aba do OneDrive (as abas viram ícones com dica quando não cabem); trocar de fonte pela aba não atualizava o destaque do painel (valia também para o Nextcloud); a contagem de Meus arquivos não subia depois de importar (também no Nextcloud); no celular, o nome do arquivo sumia atrás da data. Os rótulos do histórico do Nextcloud nunca apareciam (a ação é registrada como `integracao.nextcloud.*`); agora aparecem, com teste.
- **Implantação:** variáveis novas no `.env.example`; os segredos dos clientes OAuth são *secrets* do Compose só no serviço `plataforma`, criados vazios pelo `gerar-segredos.sh` (quem já tem a instalação roda o script de novo antes do `docker compose up`).
- **Testes:** [`test_w_nuvens.py`](../plataforma/testes/test_w_nuvens.py) (7, com mutações conferidas: sem a checagem do navegador e sem a de domínio, os testes falham), um em `test_interface_estatica.py`, um em `test_procedencia.py` e a checagem nova no verificador de implantação.

### 3.6 Revisão de OCR (2026-12-20)

- **Incorporado (PDF-21):** "Revisar texto reconhecido (OCR)" lê as páginas digitalizadas e guarda cada palavra, com posição e confiança, só no relatório cifrado; "Aplicar revisão do OCR" grava a camada de texto com as correções. De 79 para 81 operações, na tela e na API; fora das automações e do MCP.
- **Como funciona (ADR 45):** o PdfCraft (`ocr_words` e `ocr_review_apply`) chama o Tesseract no verificador isolado, sem rede e com uma pasta temporária por tarefa. Do navegador saem só o número da leitura e as correções (página, palavra, texto); a API confere dono, versão e posições. Ao aplicar, as páginas são lidas de novo e, se a releitura não coincidir com a revisada, nada é gravado. A conferência independente compara as imagens de cada página (inclusive dentro de desenhos agrupados) e procura cada correção no texto extraído.
- **Tela:** a página com uma caixa por palavra (cor e traço por faixa de confiança, não só a cor), a lista de palavras para corrigir ou remover, "Próxima suspeita", "Só as suspeitas", ampliação e, depois de aplicar, a revisão fica só para consulta. Também abre pela Atividade.
- **Imagem Docker:** a imagem da plataforma (que roda o verificador) instala o Tesseract com os dados de português, inglês e espanhol; `AUTOSPDF_TIMEOUT_OCR_S` (padrão 600 s) limita cada leitura.
- **Achado na conferência de tela e corrigido:** depois de aplicar, a revisão voltava a ficar editável, com o botão ativo, e um segundo clique criaria outra versão; agora fica só para consulta.
- **Achados e corrigidos com teste:** com um idioma sem dados instalados, o PdfCraft não falha; pula as páginas e devolve uma mensagem com caminhos do servidor. A plataforma troca isso por "idioma não instalado" e um erro claro. O auxiliar do teste não achava as imagens (ficam dentro de um desenho agrupado) e comparava listas vazias; passou a entrar nesses desenhos.
- **Testes:** [`test_v_revisao_ocr.py`](../plataforma/testes/test_v_revisao_ocr.py) (9, com o Tesseract real), `test_verificador_http.py::test_revisao_ocr_via_http` e um em `test_interface_estatica.py` (o módulo novo da tela também passa pelas checagens de HTML cru e de "null"). O verificador de funções do Docker ganhou 3 checagens.

### 3.5 Lote 3 de integração (2026-12-20)

- **Incorporado:** imagem e cor (PDF-30: remover, extrair e acrescentar imagens, separar fotos digitalizadas, carimbo de texto, marca d'água com imagem, substituir e inverter cores, efeito de digitalização) e inspeção (PDF-31: propriedades, verificação de PDF/A, JavaScript, incorporar fontes, remover assinatura digital, renomear pelo título, gravar comentários no PDF). De 64 para 79 operações, na tela, na API, no MCP e, quando cabe, nas automações.
- **Também:** importar do Nextcloud para uma pasta monitorada dispara a automação (AUT-02); retenção da auditoria e limpeza dos resultados guardados (REG-03, ADR 41; [`instalacao.md`](instalacao.md), seção 4.6).
- **Decisões:** ADRs 41 a 44. Resultados de inspeção guardam só contagens; o conteúdo vai no relatório cifrado. Remover assinatura digital e gravar comentários não entram em automações, e remover assinatura também não entra no MCP: a confirmação tem de vir de uma pessoa.
- **O que o núcleo fazia mal e a plataforma contorna:** listava só os scripts da árvore de nomes e deixava passar o que roda ao abrir; trocava "@date" e semelhantes no carimbo; recusava espaçamento decimal na marca d'água; e, sem o Ghostscript, respondia 403, que agora vira "função desativada" com mensagem clara.
- **Achado na conferência de tela e corrigido:** o resumo do JavaScript não contava o script do documento entre os que rodam ao abrir; as propriedades contavam 1 script onde havia 3; o Desfazer da renomeação voltava o nome no servidor, mas a tela continuava com o novo; o modo de exibição aparecia como `USE_NONE`; a ajuda da imagem saía repetida. Cada correção de comportamento tem teste.
- **Docker:** tudo conferido (seção 3). "Substituir e inverter cores" só funciona lá (Ghostscript). O verificador de funções ganhou 17 checagens (de 40 para 57), inclusive PDF/A de ida e volta. Achado só no Docker: o núcleo de lá recorta linhas de texto como fotos; a plataforma descarta recortes com menos de 100 px no lado menor e conta quantos ficaram de fora.
- **Testes:** [`test_s_imagem_cor.py`](../plataforma/testes/test_s_imagem_cor.py) (11), [`test_u_inspecao.py`](../plataforma/testes/test_u_inspecao.py) (8), [`test_t_manutencao.py`](../plataforma/testes/test_t_manutencao.py) (4) e um em `test_c_nextcloud_auditoria.py`.

### 3.4 O que mudou antes do lote 1, em 2026-12-20

- Telas novas: comentários, painel de uso, imagens → PDF, redefinir senha; layout para celular (navegação embaixo, uma área por vez).
- Corrigido: a palavra "null" aparecia na área de envio de uma conta vazia; pasta monitorada vazia não aparecia na lista; resultado ficava fora da área visível do painel; trocar a senha não encerrava as outras sessões.
- **Corrigido no isolamento:** o núcleo de conversão alcançava a porta do banco, por estarem na mesma rede (achado pelo verificador novo, [`…153952Z.json`](../relatorios/testes/verificacao-isolamento-20261220T153952Z.json)). Agora tem uma rede só dele (`motor`). Proxy e banco ganharam os limites que faltavam.
- Testes novos: `test_interface_estatica.py` (textos "null", HTML cru, execução dinâmica, scripts embutidos) e quatro de senha em `test_seguranca.py`.

### Documentos

| Documento | Estado |
|---|---|
| [`analise.md`](analise.md) | Completo para união, OCR, conversão, tarja, assinatura, modo assíncrono e PdfCraft |
| [`arquitetura.md`](arquitetura.md) | ADRs 1–108 (as opções de cada ferramenta, imprimir e compartilhar, visualizador, verificação de prompts e citações, notificações por e-mail, arquivos de 600 MB, lacunas declaradas, auditoria de segurança, token A3 no servidor, vários servidores, S3, login único e SCIM, observabilidade, organizações, residência dos dados e instalação sem internet entre as últimas; inclui organizar páginas, tarja por área, comparação, Nextcloud, exportações, certificados, senha provisória, backup, assinatura visual, automações, comentários, painel de uso, métricas, lista em páginas, divisões, conversões, cabeçalho e rodapé, retenção, imagem e cor, inspeção, revisão de OCR, Google Drive e Microsoft, assistente de IA, informação oculta, acessibilidade, limites, carimbo de tempo, papéis, pedidos de assinatura, envio pelo celular, políticas obrigatórias, substituir texto e anotar) |
| [`paridade.csv`](paridade.csv) | 113 itens: 101 validados, 11 parciais, 1 bloqueado, nenhum pendente |
| [`lacunas.md`](lacunas.md) | O que o Stirling e o PdfCraft têm e falta aqui, com o motivo: por ferramenta e, na seção 6, opção por opção |
| [`instalacao.md`](instalacao.md), [`../README.md`](../README.md) | Backup/restauração, token A3 no servidor (4.3.6), Nextcloud (com a instância de teste), Google Drive e Microsoft, assistente de IA, certificados, pedidos de assinatura, carimbo de tempo, papéis, envio pelo celular, políticas obrigatórias, limites, retenção, primeiro acesso, S3, vários servidores, observabilidade (4.12), organizações e residência dos dados (4.13) e instalação sem internet (seção 2) documentados |

**No servidor**, em `f50b8ba`, informado pela sessão dele: implantação 20/20, funções 79/79, isolamento 13/13 e o ensaio de 520 MB com 12/12. A página inicial sai com `no-cache`, e os arquivos da tela vêm de uma pasta só, a da versão. Não foram conferidas ali a tela do celular nem as telas depois do login.

## 4. Pendências, em ordem (o primeiro teste pendente é o 2)

1. ~~Servidor Linux nativo~~: passou em `6acc85a` e em `e2e97af` (seção 3.20). Em `4649b5a`, passou em tudo: 20/20, 79/79, 13/13 e o OCR de 400 páginas (seção 3.21). A cada atualização, repita:
   ```sh
   ./scripts/obter-upstream.sh && ./scripts/gerar-segredos.sh && cp .env.example .env
   docker compose up -d --build && docker compose ps
   mkdir -p build
   docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt ./build/caddy-raiz.crt
   python3 -m venv .venv-verif && .venv-verif/bin/pip install httpx pypdf
   .venv-verif/bin/python scripts/verificar_implantacao.py --url https://localhost:8443 --ca ./build/caddy-raiz.crt \
       --admin-email admin@exemplo.local --admin-senha-arquivo ./segredos/admin_senha.txt
   ```
2. **Conferir na tela o certificado digital** (Conta → Certificados, Assinar com certificado, Validar assinaturas, Pedir assinaturas) com um `.p12` de teste; depois, CER-01, CER-02 e SIG-02 passam a validados. Precisa de uma pessoa: a ferramenta de automação do navegador recusa enviar arquivos de certificado. Com o dev_local no ar, gere um certificado descartável com `.venv/Scripts/python scripts/gerar_certificado_teste.py "Ana Teste"` (arquivo e senha em `build/dev/certificados-teste/`), entre como Ana e escolha o arquivo na tela.
3. **Conectores com contas reais** (INT-02 e INT-03 passam a validados): a administração cria os aplicativos OAuth ([`instalacao.md`](instalacao.md), seção 4.7) numa instância de teste e confere conectar, navegar, importar (PDF e documento convertido), enviar e desconectar. Não depende de código novo.
4. **Assistente de IA com modelo real** (IA-01 e IA-02 passam a validados): ligar um modelo da rede do escritório numa instância de teste ([`instalacao.md`](instalacao.md), seção 4.8) e conferir perguntar, resumir, propor, nome e pasta e “Detectar com IA” (Criar campos) com PDFs sintéticos. Com a chave da Anthropic, só se a administração liberar o envio externo. Não depende de código novo.
5. ~~Editor livre de parágrafos~~: feito em 2026-12-21 (seção 3.10); PDF-32 validado.
6. **Carimbo de tempo com autoridade real** (opcional): a administração escolhe a autoridade e libera a saída do núcleo só para ela; carimbar um PDF sintético e conferir.
7. **SBOM do alvo Linux para Rust:** `cargo tree --target x86_64-unknown-linux-gnu` com acesso ao registro.
8. ~~Login único com IdP local~~: feito em 2026-12-21 (seção 3.11); SSO-01 e SSO-02 validados com o Keycloak local, SSO-03 parcial.
9. **Login único com o provedor do escritório** (SSO-03 passa a validado com um provedor SCIM real): numa instância de teste, cadastrar o AutosPDF no provedor ([`instalacao.md`](instalacao.md), seção 4.9), entrar por OIDC ou SAML com uma conta de teste e ligar o provisionamento SCIM.
10. ~~S3 com MinIO local~~: feito em 2026-12-21 (seção 3.12); ARM-04 validado com o MinIO local.
11. **S3 com o provedor escolhido** (opcional): numa instância de teste, criar o balde e a conta com a política mínima ([`instalacao.md`](instalacao.md), seção 4.10), subir com `compose.s3-externo.yaml` se for fora da máquina e fazer a passagem com `copiar-objetos`.
12. ~~Vários servidores numa máquina~~: feito em 2026-12-21 (seção 3.13); CLU-02 validado com dois projetos Compose.
13. **Vários servidores em duas máquinas** (opcional): repetir a seção 4.11 de [`instalacao.md`](instalacao.md) com um segundo servidor de verdade na rede do escritório (instância de teste), conferir Administração → Servidores, a queda de um servidor e a rotação da chave.
14. ~~Etapa 4, demais lotes~~: feito em 2026-12-21 (seção 3.14); OBS-03, CLU-03, ARM-05 e OFF-02 validados.
15. **Instalação sem internet num servidor Linux de verdade** (opcional): levar o pacote (`scripts/pacote_offline.py criar`) a um servidor de homologação sem internet e seguir [`instalacao.md`](instalacao.md), seção 2, até o `verificar_implantacao.py` pela imagem da plataforma. Desde a seção 3.18 o instalador exige a soma do pacote: isso foi testado em `sh` no Linux e no BusyBox, com um Docker simulado, mas o ensaio completo (`scripts/ensaio_offline.py`) ainda não foi repetido.
16. **Residência com os provedores escolhidos** (opcional): numa instância de teste, declarar os destinos reais ([`instalacao.md`](instalacao.md), seção 4.13), mover uma organização sintética e conferir o balde de cada região.
17. **Aviso por e-mail dos alertas** (opcional): a administração configura o envio no Grafana para o e-mail interno do escritório.

18. **Concluída em 2026-12-21: assinar com o token físico** (só o titular, no terminal dele). Para repetir: `.venv/Scripts/python scripts/testar_token_real.py`. Pede o PIN sem mostrá-lo, tenta uma vez e assina um PDF sintético; recusa se o contador do PIN estiver baixo. É uma assinatura de verdade com o certificado do token. O relatório, sem dados pessoais, fica em `build/token-real/`.
19. **Token A3 num servidor Linux** (com ela, SIG-06 passa a validado): numa instância de homologação, seguir [`instalacao.md`](instalacao.md), seção 4.3.6, até o `--diagnostico` sem falhas; assinar um PDF sintético por uma conta autorizada; tirar e recolocar o token; reiniciar o servidor.
20. **PDFs de até 600 MB num servidor com a memória recomendada**: o ensaio passou, com as páginas e o OCR de um PDF de 3.000 páginas (seção 3.24). O salto para uma página distante também passou. Todas as operações do ensaio passaram com 8 GB no núcleo, com 600 MB ou perto do limite menor de cada uma, e **DOC-10 está validado** (seção 3.28). Faltam, com centenas de MB, o envio pelo celular, as nuvens e o assistente de IA. Para repetir o ensaio, numa instância de teste, com os valores de [`instalacao.md`](instalacao.md), seção “Arquivos acima de 100 MB”, e o espaço livre no volume `dados` que a seção indica (com `--operacoes tudo`, cerca de 60 vezes o arquivo):
    ```sh
    .venv-verif/bin/python scripts/verificar_arquivo_grande.py --mb 600 --operacoes tudo --url https://localhost:8443 --ca ./build/caddy-raiz.crt \
        --admin-email admin@exemplo.local --admin-senha-arquivo ./segredos/admin_senha.txt
    ```
    Depois, com o token ligado, assinar um PDF desse tamanho pela tela (só o titular).
21. **Conferência ICP-Brasil com material real** (com ela, SIG-07 passa a validado): numa instância de teste, instalar as raízes do ITI ([`instalacao.md`](instalacao.md), seção 4.3.8; o pacote já foi conferido, seção 3.27), subir `compose.icp-brasil.yaml`, ligar a busca e comparar com o VALIDAR documentos de teste, sem dado de cliente, assinados com A1, A3, gov.br, certificado vencido e revogado.

22. **Notificações por e-mail com um servidor real** (com ela, NOT-01 passa a validado): seguir [`instalacao.md`](instalacao.md), seção 4.8.2, mandar o teste em Admin › Configurações e conferir que a mensagem chega, fora do spam, com o link certo.

23. **Consulta às fontes oficiais no servidor** (opcional): seguir [`instalacao.md`](instalacao.md), seção 4.8.3, ligar em Admin › Configurações e usar **Testar** nas fontes que têm o botão. O que se quer saber é se alguma recusa o endereço do servidor. Com a chave própria do DataJud, conferir também essa fonte, que só foi testada contra simulação.

24. **Num aparelho e numa impressora de verdade** (feita por uma pessoa): imprimir pelo celular; assinar no celular, lendo o QR Code com a câmera; selecionar texto com toque longo; imprimir um livreto em frente e verso e outro em impressora de um lado só; abrir uma mensagem .msg gravada pelo Outlook, sem dado de cliente, e um ZIP feito no macOS.
25. **Falcão no site de verdade:** a cota de consultas do dia acabou durante o desenvolvimento, e a versão final do leitor só foi testada com respostas verdadeiras guardadas. Em Administração › Configurações, use **Testar** na fonte “Tribunais e CNJ” e verifique um documento com um acórdão público de um TRT ou do TST.

## 5. Próximas etapas (ordem definida pelo usuário)

1. Ferramentas restantes (dividir, converter, comparar, tarja manual), navegação e marcadores, revisão de OCR, tarjas, administração, **Nextcloud**, metadados, proteção, **backup**.
2. Assinaturas, certificados, colaboração, conectores Google/Microsoft. Os conectores usam contrato simulado localmente; a validação com o provedor real fica pendente.
3. Automações, processador em lote, documentação da API, MCP, IA (envio externo desligado por padrão). O assistente de IA usa contratos simulados; a validação com um modelo real fica pendente.
4. Cluster, S3 (MinIO local), SAML, SCIM, observabilidade, isolamento, residência de dados, instalação sem internet: **feito** (seções 3.11 a 3.14).

## 6. Próximo comando exato

- **Nesta máquina:** núcleo em `127.0.0.1:8180` (`./scripts/nucleo-local.sh executar`) e, para a interface, `./.venv/Scripts/python scripts/dev_local.py` (http://127.0.0.1:8000). Depois:
  ```
  cd plataforma && ../.venv/Scripts/python -m pytest testes -q -p no:cacheprovider -W ignore::DeprecationWarning
  ```
  Para a revisão de OCR fora do Docker, exporte antes `AUTOSPDF_TESSERACT` e `TESSDATA_PREFIX`; para a abertura rápida e o CMYK nos testes, `AUTOSPDF_TESTE_QPDF` e `AUTOSPDF_TESTE_GS` ([`instalacao.md`](instalacao.md), seção 6).
  Para ver os conectores na tela sem contas reais: `./.venv/Scripts/python scripts/dev_local.py --nuvem-simulada`; para o assistente de IA: `--ia-simulada local` (ou `externo`); para a página da web: `--pagina-simulada` (abra `http://site.teste/`); para as notificações por e-mail: `--email-simulado` (as mensagens ficam em `build/dev/emails`); para as fontes oficiais da conferência de citações: `--consultas-simuladas`; para o carimbo de tempo: `--tsa-simulada` (pare o dev_local antes da suíte: a autoridade simulada usa a porta 18318).
  Para o S3: `./.venv/Scripts/python scripts/minio_teste.py subir` (MinIO com TLS, baldes e a conta de política mínima); com ele no ar, `test_z_minio_real.py` roda na suíte e `AUTOSPDF_TESTE_S3=1` põe a suíte inteira no MinIO; na tela, `dev_local.py --novo --minio-teste`; `minio_teste.py descer` ao terminar. Na pilha Docker: `minio_teste.py conectar` e `docker compose -f compose.yaml -f build/dev/minio-teste/compose.s3.yaml ...` (seção 3, Docker com os objetos no MinIO); `minio_teste.py desconectar` para voltar.
  Para os vários servidores no Docker: `./.venv/Scripts/python scripts/ensaio_conjunto.py subir`, `... verificar` e `... descer` (dois projetos Compose, `autospdf-c1` e `autospdf-c2`, com o MinIO de teste; pare antes a pilha de desenvolvimento se a memória do Docker for curta). Os certificados de teste ficam em `build/conjunto/tls`.
  Para a observabilidade no Docker: `AUTOSPDF_PORTA_GRAFANA=13000 ./.venv/Scripts/python scripts/observabilidade_teste.py subir`, `... verificar` e `... descer` (com os parâmetros da pendência 1 e `--ca build/caddy-raiz.crt`).
  Para a instalação sem internet: `./.venv/Scripts/python scripts/pacote_offline.py criar` e, com a pilha de desenvolvimento parada (`docker compose stop`), `./.venv/Scripts/python scripts/ensaio_offline.py`; depois, `docker compose up -d`.
  Para o login único na tela: `./.venv/Scripts/python scripts/keycloak_teste.py subir` e `dev_local.py --keycloak-teste` (com `--sso-exclusivo`, a senha fica só para a administração); `keycloak_teste.py descer` ao terminar. Com o Keycloak no ar, `test_z_keycloak_real.py` roda na suíte.
  Para o token A3 de teste: `./.venv/Scripts/python scripts/token_teste.py subir` (exige a imagem da plataforma compilada) e `dev_local.py --token-teste`; `token_teste.py descer` ao terminar. Com ele no ar, `test_z_token_softhsm.py` roda na suíte.
  Para o teste com Nextcloud real: `./.venv/Scripts/python scripts/nextcloud_teste.py subir` antes da suíte e `... descer` depois (sem a instância, o teste é pulado).
  Em seguida: a pendência 24 (celular e impressora de verdade) e a 2 (certificado digital na tela, com `scripts/gerar_certificado_teste.py`), as duas feitas por uma pessoa. A 20 (PDF de 600 MB) e a 19 exigem o servidor Linux de homologação, a 19 com o token. A 1 continua no servidor Linux, a 3 os aplicativos OAuth do escritório, a 4 um modelo de IA real e a 6 uma autoridade de tempo escolhida pela administração.
- **Docker nesta máquina:** `sh scripts/gerar-segredos.sh` (cria os arquivos vazios dos conectores e da chave de IA, mantendo os demais), `docker compose up -d --build` (com a página da web ligada: `docker compose -f compose.yaml -f compose.pagina-web.yaml up -d --build`) e, com os parâmetros da pendência 1 (e `--ca build/caddy-raiz.crt`), `scripts/verificar_implantacao.py`, `scripts/verificar_funcoes.py --registros`, `scripts/verificar_isolamento.py --recriar` e `scripts/verificar_limites.py` (este sem parâmetros).
