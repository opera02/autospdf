# Threat model: AutosPDF
<!-- threat-model-format: 1 -->

Os títulos e códigos em inglês seguem o formato lido pela ferramenta de auditoria; o conteúdo está em português.

## System
Plataforma web de PDF hospedada pelo próprio escritório (Docker Compose, Linux). Um proxy Caddy publica uma única porta com
TLS; atrás dele ficam a plataforma (FastAPI), o trabalhador (fila no PostgreSQL), o núcleo Stirling-PDF (parte MIT, sem
login), o verificador (PdfCraft) e, opcionalmente, o assinador do token A3, o coletor de páginas da web, o buscador da ICP-Brasil e o serviço de consultas às fontes oficiais. Pode ficar exposta à internet ou só na rede
interna. Uma instalação pode ter várias organizações isoladas. Os documentos são sigilosos (advocacia).
Não são implantados: `plataforma/testes/**`, `scripts/*_teste.py`, `scripts/dev_local.py`, `scripts/ensaio_*.py`, `relatorios/**`.

## Principals
- P1 Anônimo na rede: alcança o proxy. Controla: qualquer requisição HTTP, links externos, respostas de SSO. Trusted for: nothing.
- P2 Portador de link externo ou de QR Code: Controla: o token e os arquivos enviados. Trusted for: baixar aquela versão ou
  enviar para aquela pasta, dentro do prazo e da quantidade.
- P3 Usuário comum: conta ativa numa organização. Controla: arquivos, nomes, parâmetros, automações. Trusted for: os próprios
  arquivos, os da sua equipe e os compartilhados com ele, conforme o papel (ler, comentar, editar).
- P4 Chave de API, cliente MCP ou automação: age em nome de P3, só com os escopos da chave.
- P5 Autor de um arquivo recebido (PDF, Word, e-mail, SVG, EPUB, imagem): controla todos os bytes. Trusted for: nothing.
- P6 Provedor de identidade (OIDC, SAML) e cliente SCIM: Trusted for: identificar pessoas e criar contas comuns da organização
  a que está ligado; nunca para dar papel de administração.
- P7 Administração da organização: contas, equipes, uso e auditoria da própria organização. Não lê o conteúdo dos arquivos dos outros.
- P8 Administração da instalação (organização principal): políticas, servidores, organizações, token A3. Não lê arquivos de
  outra organização pela interface. Recupera a administração só de uma organização sem ninguém ativo nela.
- P9 Operador do servidor: controla `.env`, `segredos/`, volumes e o Docker. Trusted for: tudo.
- P10 Modelo de IA (local ou externo): devolve texto e propostas. Trusted for: nothing; suas ações dependem da confirmação da pessoa.
- P11 Site aberto pelo coletor: controla a página, os redirecionamentos, as folhas de estilo e as imagens. Trusted for: nothing.

- P12 Autor de um certificado que vem num PDF, e quem responde pelos endereços de LCR: controla os endereços, as listas e os redirecionamentos. Trusted for: nothing; a lista só vale se assinada por uma autoridade de cadeia aceita.

## Assets
- A1 Conteúdo dos documentos, nomes de arquivos e comentários: sigilo profissional.
- A2 Certificados A1 e senhas, PIN e uso do token A3: assinatura em nome de outra pessoa.
- A3 Sessões, chaves de API, tokens de nuvem e de SCIM: agir como outra pessoa.
- A4 Chaves de dados e senha do banco: leitura de todos os arquivos.
- A5 Trilha de auditoria: prova de quem fez o quê.
- A6 Disponibilidade do serviço para as demais pessoas.

## Wanted
- W1 Uma pessoa ou organização lê, altera ou apaga dados de outra sem permissão. Where: S1, S2, S4, S6. Why: A1.
- W2 Entrar como outra pessoa, manter o acesso depois de encerrado ou ganhar papel de administração. Where: S1, S3. Why: A3.
- W3 Um arquivo malicioso executa código, lê arquivos do servidor ou faz a plataforma acessar a rede (SSRF). Where: S5, S6, S11, S12. Why: A1, A4.
- W4 Script de um arquivo ou nome de arquivo roda no navegador de outra pessoa. Where: S7, S2. Why: A3.
- W5 Assinar em nome de outra pessoa, ou gastar tentativas do PIN do token. Where: S8, S2. Why: A2.
- W6 Segredos, senhas ou texto de documentos em log, métrica, erro, URL ou relatório. Where: S1, S4, S9. Why: A1, A3.
- W7 Uma requisição ou um arquivo de P1, P2 ou P5 derruba o serviço para todos. Where: S1, S5, S6. Why: A6.
- W8 Uma tarja dada como conferida quando o texto continua recuperável. Where: S5, S6. Why: A1.

## Not wanted
- N1 Ações de P9 (quem administra o servidor lê segredos, PIN e volumes). Reason: principal confiável. Source: `docs/instalacao.md`, 4.3.6.
- N2 Falhas do núcleo Stirling, do PdfCraft ou de outra dependência que não sejam alcançáveis pela plataforma. Reason: corrigidas no projeto de origem; aqui interessa o alcance.
- N3 Falhas só em código de teste, ensaio ou demonstração. Reason: não é implantado. Source: seção System.
- N4 Validade jurídica da assinatura. Reason: a plataforma não promete. Já um resultado "ICP-Brasil" ou "não revogado" sem cadeia até uma raiz aceita, ou sem lista conferida, interessa. Source: `README.md`, `docs/arquitetura.md`, ADR 84.
- N5 O login OIDC liga a conta existente pelo e-mail confirmado, inclusive de administração e de outra organização. Reason: decisão documentada; o provedor é confiável para identificar pessoas. Source: `docs/arquitetura.md`, ADR 58 e 62.
- N6 Redefinir a senha não revoga as chaves de API. Reason: a tela avisa, e elas são revogadas à parte. Source: `docs/arquitetura.md`, ADR 66.
- N7 O cadastro e o SCIM respondem que um e-mail já existe na instalação. Reason: o e-mail é único por desenho. Source: `docs/arquitetura.md`, ADR 62.
- N8 O código de um PDF muda os campos daquele mesmo PDF depois que a pessoa aceitou os riscos. Reason: é o que ela pediu; o alcance fora dos campos interessa. Source: `docs/arquitetura.md`, ADR 71.

- N9 A administração que redefine a senha de alguém, ou cria uma conta em nome da pessoa, confirma por ela um certificado A3 nunca confirmado antes. Reason: limite conhecido, registrado na auditoria. Source: `docs/arquitetura.md`, ADR 74.

## Validation
- V1 O achado diz quem envia a requisição ou o arquivo, a rota ou o leitor que o recebe e o caminho até o dano, com arquivo e linha.
- V2 Negação de serviço conta quando um pedido de P1, P2 ou P5, ou poucos pedidos de P3, atinge as outras pessoas apesar dos limites de memória, tempo e tamanho.
- V3 Testes de segurança: `plataforma/testes/test_seguranca.py` e os `test_*` de cada módulo (pytest, sem Docker).

## Surfaces
### S1 API HTTP e sessão
- paths: `plataforma/autospdf/app.py`, `plataforma/autospdf/autorizacao.py`, `plataforma/autospdf/seguranca.py`, `plataforma/autospdf/contas.py`, `plataforma/autospdf/celular.py`, `plataforma/autospdf/mcp.py`, `plataforma/autospdf/limites.py`
- reached by: P1, P2, P3, P4, P7, P8
- input: caminho, cabeçalhos, cookies, corpo JSON, multipart, tokens de link
- invariants:
  - I1 Toda rota de dados passa por `principal` (ou por token próprio de link, celular, SCIM ou SSO). Enforced: `plataforma/autospdf/app.py` `principal`.
  - I2 Todo acesso a documento ou versão usa uma função `documento_para_*`, `documento_do_dono` ou `versao_para_leitura`, e a negação responde 404. Enforced: `plataforma/autospdf/autorizacao.py`.
  - I3 Método que altera, com cookie de sessão, exige o token CSRF. Enforced: `plataforma/autospdf/app.py` `_principal`.
  - I4 Rotas de conta, certificado e token A3 só aceitam sessão web, nunca chave de API. Enforced: `plataforma/autospdf/app.py` `so_sessao`.
  - I5 Administração só alcança a própria organização. Enforced: `plataforma/autospdf/app.py` `_conta_da_organizacao`, `_equipe_da_organizacao`.
  - I21 Sem credencial válida, só 1 MB do corpo é lido. Enforced: `plataforma/autospdf/limites.py` `LimiteDeCorpo`.
  - I28 Conferir senha tem limite de cálculos ao mesmo tempo, não ocupa conexão do banco e responde no mesmo tempo com ou sem a conta. Enforced: `plataforma/autospdf/contas.py` `VagasSenha`, `plataforma/autospdf/app.py` `_com_vaga`.
  - I29 Abrir e encerrar acesso de uma conta passam pela mesma trava, e o que foi conferido antes dela é conferido de novo, inclusive para gravar uma credencial nova. Enforced: `plataforma/autospdf/contas.py` `travar`, `acesso_vigente`, `encerrar_acessos`, `plataforma/autospdf/nuvens.py` `concluir`.
  - I30 Documento acima de 1 MB só fica inteiro na memória com reserva; download e miniatura não o carregam, o envio espera em disco, e o núcleo recebe um tanto por vez. Enforced: `plataforma/autospdf/memoria.py` `Orcamento`, `Fila`, `compose.yaml` `AUTOSPDF_DIR_ENVIOS`, `plataforma/autospdf/armazenamento.py` `Conteudo`.
  - I52 Baixar vários arquivos num ZIP é tudo ou nada: um sem autorização recusa o pedido inteiro. Na URL vão só os códigos das versões, nunca os nomes. Enforced: `plataforma/autospdf/app.py` `baixar_zip`.
  - I53 O termo procurado e o texto copiado ou selecionado no visualizador vão no corpo do pedido e não entram em URL, registro nem auditoria, que guarda o ato, as páginas e as quantidades. Enforced: `plataforma/autospdf/app.py` `buscar_no_texto`, `copiar_texto`, `texto_para_selecionar`.
  - I54 O QR Code de assinatura não lê nem cria nada na conta e recebe uma imagem só, que fica cifrada até o computador a buscar e fora da cópia de segurança. Receber não assina. Enforced: `plataforma/autospdf/celular.py` `por_token`, `guardar_assinatura`, `retirar_assinatura`, `limpar_assinaturas`.
- sinks: consultas SQL, leitura de objetos decifrados, criação de trabalhos

### S2 Regras de negócio dos documentos
- paths: `plataforma/autospdf/servicos.py`, `plataforma/autospdf/comentarios.py`, `plataforma/autospdf/pedidos_assinatura.py`, `plataforma/autospdf/politicas.py`, `plataforma/autospdf/automacoes.py`, `plataforma/autospdf/certificados.py`, `plataforma/autospdf/catalogo.py`, `plataforma/autospdf/auditoria.py`, `plataforma/autospdf/manutencao.py`
- reached by: P3, P4, P7, P8
- input: parâmetros de operações, nomes, automações, certificados A1
- invariants:
  - I6 Parâmetros passam pelo catálogo antes de chegar à fila, e os sigilosos são selados. Enforced: `plataforma/autospdf/catalogo.py`.
  - I7 O original nunca é alterado; cada transformação cria uma versão nova. Enforced: `plataforma/autospdf/servicos.py` `nova_versao`.
  - I44 A pasta monitorada só processa PDF assinado com o aceite do dono, dado na tela para aquela pasta, e o resultado sai em arquivo novo. Enforced: `plataforma/autospdf/automacoes.py` `_aceite_assinados`, `plataforma/autospdf/chegada.py` `disparar_pasta`.
  - I45 O conteúdo de uma página retirada não fica dentro do resultado. Enforced: `plataforma/autospdf/sobras.py` `tirar`, `plataforma/autospdf/ferramentas_pdf.py` `sem_paginas_retiradas`.
  - I55 A confirmação para alterar um PDF assinado vale só para o arquivo e a versão que estavam no aviso. Enforced: `plataforma/autospdf/app.py` (`versoes_assinadas` no 409), `plataforma/autospdf/web/ferramentas.js`.
  - I56 O arquivo de uma automação não leva valor sigiloso, pasta monitorada nem aceite de risco, e importar só preenche o editor. Enforced: `plataforma/autospdf/automacoes.py` `publico`, `validar_passos`, `plataforma/autospdf/web/automacao_arquivo.js` `paraArquivo`, `lerArquivo`.

### S3 Identidade externa
- paths: `plataforma/autospdf/sso.py`, `plataforma/autospdf/scim.py`, `plataforma/autospdf/adaptadores/oidc.py`, `plataforma/autospdf/adaptadores/saml.py`
- reached by: P1, P6
- input: respostas OIDC e SAML, corpo e filtros SCIM
- invariants:
  - I8 Fluxo, asserção e bilhete de SSO são de uso único e presos ao navegador que começou. Enforced: `plataforma/autospdf/sso.py` `consumir_fluxo`, `registrar_assercao`, `consumir_bilhete`.
  - I31 Desfazer o login único revoga também tokens SCIM, links externos, nuvens ligadas, autorizações do token A3 e confirmações dele feitas pela tela desde a ligação. Enforced: `plataforma/autospdf/contas.py` `encerrar_acessos_comprometidos`.
  - I9 O SCIM não vê, altera nem cria contas de administração. Enforced: `plataforma/autospdf/scim.py`.

### S4 Armazenamento, cópia e servidores
- paths: `plataforma/autospdf/armazenamento.py`, `plataforma/autospdf/backup.py`, `plataforma/autospdf/servidores.py`, `plataforma/autospdf/tls_interno.py`, `plataforma/autospdf/db.py`, `plataforma/autospdf/adaptadores/s3.py`, `plataforma/autospdf/migracoes/**`
- reached by: P8, P9
- input: objetos cifrados, manifesto de backup, respostas do S3
- invariants:
  - I10 Todo objeto é cifrado com autenticação e preso à organização e ao identificador. Enforced: `plataforma/autospdf/armazenamento.py` `Chaveiro`, `Armazenamento`.

### S5 Leitura e conversão de arquivos
- paths: `plataforma/autospdf/entradas.py`, `plataforma/autospdf/pdf_util.py`, `plataforma/autospdf/office.py`, `plataforma/autospdf/ole2.py`, `plataforma/autospdf/riscos.py`, `plataforma/autospdf/imagens.py`, `plataforma/autospdf/exportacao.py`, `plataforma/autospdf/inspecao.py`, `plataforma/autospdf/anexos.py`, `plataforma/autospdf/formularios.py`, `plataforma/autospdf/campos.py`, `plataforma/autospdf/msg.py`, `plataforma/autospdf/conversoes.py`, `plataforma/autospdf/ferramentas_pdf.py`
- reached by: P5 por meio de P2, P3 ou P4
- input: bytes de PDF, Office, HTML, e-mail, SVG, EPUB, CBZ, imagens, ZIP
- invariants:
  - I11 O formato é conferido pelo conteúdo, e a expansão tem limite. Enforced: `plataforma/autospdf/entradas.py` `preparar`, `plataforma/autospdf/pdf_util.py` `validar_pdf`.
  - I12 HTML, e-mail, SVG e EPUB são convertidos sem script e sem buscar nada fora do arquivo. Enforced: `plataforma/autospdf/entradas.py`.
  - I23 Arquivo com macro só entra com o aceite da própria pessoa, numa sessão web, e a macro nunca é executada. A macro é reconhecida pelo tipo declarado no pacote, não só pelo nome da parte. Em OpenDocument e nos formatos de 97-2003 ela chega ao núcleo dentro do arquivo; a execução é impedida pela falta de um motor de macro na imagem, conferida em `test_i_office_antigo.py`. Enforced: `plataforma/autospdf/riscos.py` `exigir`, `plataforma/autospdf/office.py`.
  - I57 O valor de um campo de formulário não vai para o registro, e a dica do campo, que a pessoa não vê na página, não vai para o assistente de IA. Enforced: `plataforma/autospdf/campos.py` `Formulario.linhas`.

### S6 Fila, núcleo e verificador
- paths: `plataforma/autospdf/trabalhos.py`, `plataforma/autospdf/execucao_js.py`, `plataforma/autospdf/dados_pessoais.py`, `plataforma/autospdf/protecao.py`, `plataforma/autospdf/verificador.py`, `plataforma/autospdf/adaptadores/stirling.py`, `plataforma/autospdf/adaptadores/pdfcraft.py`, `plataforma/traco/**`
- reached by: P3, P4, P5
- input: parâmetros e bytes autorizados; respostas do núcleo, do PdfCraft, do qpdf e do conversor para preto e branco
- invariants:
  - I13 A autorização é conferida de novo na execução, com os escopos e o prazo da chave que pediu o trabalho. Enforced: `plataforma/autospdf/trabalhos.py` `_quem_pediu`.
  - I22 Todo trabalho tem duração máxima, e ninguém ocupa a fila sozinho. Enforced: `plataforma/autospdf/trabalhos.py` `prazo_total`, `conferir_fila`, `reivindicar`.
  - I14 A verificação de tarjas falha fechada e vale só para o SHA-256 daquela versão. Enforced: `plataforma/autospdf/trabalhos.py`, `plataforma/autospdf/servicos.py` `verificacao_vigente`.

  - I24 JavaScript de PDF só roda com o aceite gravado no trabalho, no verificador sem rede, e só pode mudar campos, nunca as ações deles. Enforced: `plataforma/autospdf/app.py` `_enfileirar_pedido`, `plataforma/autospdf/trabalhos.py` `_executar`, `plataforma/autospdf/execucao_js.py` `conferir`.
  - I58 O que a tarja cobriu é procurado de novo no resultado, dentro e fora das páginas. O que sobrou é avisado com o lugar, sem repetir o dado. Enforced: `plataforma/autospdf/trabalhos.py` `_tarjar_texto`, `plataforma/autospdf/dados_pessoais.py` `conferencia`, `fora_do_texto`.
  - I59 Nada desenhado por cima da página fica legível sobre a tarja: carimbo, campo e selo entram na página antes, e o comentário sem desenho fica de fora, com aviso. Enforced: `plataforma/autospdf/dados_pessoais.py` `fundir`, `plataforma/autospdf/layout.py` `fixar_paginas`, `plataforma/autospdf/protecao.py` `sem_desenho`.
  - I60 O link posto num PDF só abre http, https, mailto ou uma página do próprio documento, conferido antes de gravar e de novo no resultado. Enforced: `plataforma/autospdf/adaptadores/pdfcraft.py` `conferir_endereco`, `plataforma/autospdf/anotacoes.py` `conferir`, `plataforma/autospdf/recorte.py`.

### S7 Interface web
- paths: `plataforma/autospdf/web/**`
- reached by: P3, P5, P10
- input: nomes de arquivos, texto de documentos, comentários, respostas da IA
- invariants:
  - I15 A política de conteúdo do navegador proíbe script embutido e de terceiros. Enforced: `plataforma/autospdf/app.py` (cabeçalho Content-Security-Policy).
  - I51 Nenhuma resposta da plataforma abre dentro de um quadro, menos a do PDF para imprimir, e essa só numa página da própria plataforma. Enforced: `plataforma/autospdf/app.py` (cabeçalhos X-Frame-Options e frame-ancestors) `imprimir`.
  - I61 O ZIP enviado é aberto no navegador como dado hostil: itens, tamanho e expansão têm limite, entrada sobreposta recusa o ZIP, e caminho para fora ou nome com caractere de controle fica de fora. Cada arquivo passa pela conferência de um envio comum. Enforced: `plataforma/autospdf/web/abrir_zip.js` `listarZip`, `extrairDoZip`, `plataforma/autospdf/entradas.py` `preparar`.
  - I62 O tamanho em pontos de uma imagem WebP, GIF ou BMP é lido do cabeçalho antes de o navegador a abrir. Enforced: `plataforma/autospdf/web/converter_imagem.js` `lerCabecalho`.

### S8 Token A3
- paths: `plataforma/autospdf/assinador.py`, `plataforma/autospdf/token_a3.py`
- reached by: P3, P8
- input: resumo a assinar, certificado escolhido
- invariants:
  - I16 Só o titular autoriza pessoas, e a autorização é conferida de novo na execução. Enforced: `plataforma/autospdf/token_a3.py` `para_usar`, `do_titular`.
  - I32 O certificado só vale depois da confirmação do titular; se quem cadastra é o titular ou o certificado já foi de outra conta, a confirmação é do operador (P9). Enforced: `plataforma/autospdf/token_a3.py` `cadastrar`, `confirmar`, `para_usar`.
  - I17 Um PIN recusado não é tentado de novo. Enforced: `plataforma/autospdf/assinador.py` `_pin_ja_recusado`.

### S9 Serviços externos, IA e métricas
- paths: `plataforma/autospdf/ia.py`, `plataforma/autospdf/campos_ia.py`, `plataforma/autospdf/nuvens.py`, `plataforma/autospdf/adaptadores/nuvem.py`, `plataforma/autospdf/adaptadores/nextcloud.py`, `plataforma/autospdf/adaptadores/modelo.py`, `plataforma/autospdf/observabilidade.py`
- reached by: P3, P5, P8, P10
- input: endereços configurados, arquivos remotos, respostas do modelo
- invariants:
  - I18 O envio para fora vem desligado e exige a confirmação de quem usa. Enforced: `plataforma/autospdf/nuvens.py` `exportar_ligado`, `plataforma/autospdf/app.py`.
  - I19 Uma proposta da IA só roda depois de confirmada e revalidada. Enforced: `plataforma/autospdf/ia.py` `revalidar`, `abrir_passos`.
  - I33 O corpo da resposta do modelo é lido até um tamanho e um prazo totais, sem compressão. Enforced: `plataforma/autospdf/adaptadores/modelo.py` `_limitar_resposta`.

### S10 Implantação e instalação
- paths: `compose*.yaml`, `implantacao/**`, `nucleo/Dockerfile`, `plataforma/Dockerfile`, `scripts/gerar-segredos.sh`, `scripts/obter-upstream.sh`, `scripts/instalar-offline.sh`, `scripts/pacote_offline.py`, `plataforma/autospdf/config.py`, `plataforma/autospdf/__main__.py`
- reached by: P1, P9; quem alcança a mídia do pacote sem internet
- input: variáveis, imagens, fontes baixadas, pacote de instalação
- invariants:
  - I20 Só o proxy publica porta; núcleo, verificador e assinador ficam em redes internas. Enforced: `compose.yaml` `networks`.
  - I34 O instalador sem internet só roda com a soma do pacote recebida por outro caminho, e o guia o confere antes de executar. Enforced: `scripts/instalar-offline.sh`, `docs/instalacao.md`, seção 2.

### S11 Coletor de páginas da web (opcional)
- paths: `plataforma/autospdf/coletor.py`, `plataforma/autospdf/folhas_estilo.py`, `compose.pagina-web.yaml`
- reached by: P3, P11
- input: endereço digitado, respostas do site, folhas de estilo e imagens
- invariants:
  - I25 Só endereço público, conferido depois da resolução do nome e a cada redirecionamento, com a conexão presa ao IP conferido. Enforced: `plataforma/autospdf/coletor.py` `Buscador`.
  - I26 O coletor não tem banco, volumes nem segredos de outros serviços; fica fora das redes do banco, do núcleo e do verificador, e é o único que abre o endereço digitado. Enforced: `compose.pagina-web.yaml`.
  - I27 Estilo e texto da página não buscam recurso por fora do coletor nem cobrem o endereço e a data do topo do PDF. Enforced: `plataforma/autospdf/folhas_estilo.py` `_so_aparencia`, `plataforma/autospdf/coletor.py` `_arrumar_estilos`.

### S12 Conferência ICP-Brasil
- paths: `plataforma/autospdf/icp_brasil.py`, `plataforma/autospdf/icp_guarda.py`, `plataforma/autospdf/icp_rede.py`, `plataforma/autospdf/icp_rotas.py`, `compose.icp-brasil.yaml`
- reached by: P3, P4, P5, P8, P12
- input: assinaturas e certificados do PDF, pacote de raízes, listas de revogados, respostas das autoridades
- invariants:
  - I35 Uma raiz só passa a valer depois de aceita por P8, com login; pacote da ICP-Brasil sem o SHA-512 publicado, ou com raiz revogada (v3, v8, v9), não dá confiança. Enforced: `plataforma/autospdf/icp_guarda.py`, `plataforma/autospdf/icp_rotas.py`.
  - I36 Sem lista de revogados conferida, o resultado nunca diz "válido" nem "não revogado". Enforced: `plataforma/autospdf/icp_brasil.py`.
  - I37 O endereço indicado num certificado só é aberto depois de a cadeia fechar numa raiz aceita, se estiver na lista liberada e for público, conferido a cada redirecionamento e com a conexão presa ao IP. Enforced: `plataforma/autospdf/icp_brasil.py`, `plataforma/autospdf/icp_rede.py` `BuscadorICP`.
  - I38 O serviço de busca não tem banco, volumes nem segredos de outros serviços, e nada do documento chega a ele. Enforced: `compose.icp-brasil.yaml`, `plataforma/autospdf/icp_rede.py` `ClienteICP`.
  - I39 Resposta OCSP só vale se quem a assinou for a própria autoridade, ou um respondente dela que valha hoje e não esteja revogado; as datas da resposta não servem de prova. Enforced: `plataforma/autospdf/icp_brasil.py` `_delegado`.

### S13 Notificações por e-mail (opcional)
- paths: `plataforma/autospdf/notificacoes.py`, `plataforma/autospdf/notificacoes_rotas.py`, `compose.email.yaml`
- reached by: P3, P4, P8, P9
- input: nome e e-mail da conta, respostas do servidor SMTP
- invariants:
  - I40 O e-mail não leva nome de arquivo, de pasta, de cliente nem de outra pessoa, e o registro do servidor não guarda o endereço de quem recebe. Enforced: `plataforma/autospdf/notificacoes.py` `_mensagem`, `ErroEmail`.
  - I41 A senha do e-mail só sai por conexão cifrada com o certificado conferido, sem recuo para texto claro. Enforced: `plataforma/autospdf/notificacoes.py` `_entregar`, `plataforma/autospdf/config.py` `_smtp`.
  - I42 Só a plataforma recebe a senha, e o teste da administração vai só para o e-mail de quem o pediu. Enforced: `compose.email.yaml`, `plataforma/autospdf/notificacoes_rotas.py` `email_teste`.
  - I43 Só é avisado de um comentário quem ainda pode ler o arquivo. Enforced: `plataforma/autospdf/notificacoes.py` `do_comentario`.

### S14 Verificação de comandos para IA, jurisprudência e leis
- paths: `plataforma/autospdf/verificacao/`, `plataforma/autospdf/consultas/`, `plataforma/autospdf/consultas_rotas.py`, `compose.consultas-oficiais.yaml`
- reached by: P3, P5, P8
- input: arquivo do acervo, arquivo do computador, texto colado, respostas dos sites oficiais
- invariants:
  - I46 Texto que a pessoa não vê, com ordem reconhecida ou não, só chega ao modelo depois de ela ler o aviso e confirmar. Ordem que não se sabe se ela vê também. Texto em dúvida e página que não pôde ser conferida geram aviso. Enforced: `plataforma/autospdf/verificacao/guarda_ia.py` `conferir`, `plataforma/autospdf/app.py` `_sem_ordem_escondida`.
  - I47 Do documento só sai o identificador da citação. Número de processo, e o de julgado do STF que pode ser o do próprio cliente, sai só com a opção marcada naquele pedido, e o serviço não o guarda nem o registra. Desligada a consulta, nada mais sai, nem do trabalho em andamento, que termina com as tabelas do programa. Enforced: `plataforma/autospdf/verificacao/conferencia.py` `conferir`, `plataforma/autospdf/consultas/guarda.py` `gravar`, `plataforma/autospdf/consultas/servico.py` `log_request`.
  - I48 O pedido ao serviço de consultas não leva endereço: ele só abre os sites e caminhos das próprias fontes, em endereço público, e não tem banco, documentos nem segredos de outros serviços. Enforced: `plataforma/autospdf/consultas/rede.py` `Rede`, `compose.consultas-oficiais.yaml`.
  - I49 O arquivo do computador e o texto colado ficam cifrados na fila e saem dela quando o trabalho termina. Enforced: `plataforma/autospdf/catalogo.py` (parâmetros sigilosos), `plataforma/autospdf/trabalhos.py`.
  - I50 O relatório diz o que não foi lido nem conferido e não afirma que o documento é seguro. Só diz que uma citação não pode existir com prova (dígito verificador errado, tribunal que o CNJ não numerou, súmula zero, artigo depois do último, ano que ainda não chegou); não achar a citação é “não encontrada” ou “não conferida”. Enforced: `plataforma/autospdf/verificacao/relatorio.py`, `plataforma/autospdf/verificacao/conferencia.py`.

## Global invariants
- G1 Nenhuma consulta SQL é montada com texto de quem usa. Enforced: `plataforma/autospdf/db.py` e parâmetros `%s` em todas as consultas.
- G2 Senhas, tokens e chaves ficam no banco só como hash ou cifrados. Enforced: `plataforma/autospdf/seguranca.py`, `plataforma/autospdf/armazenamento.py` `Chaveiro`.
