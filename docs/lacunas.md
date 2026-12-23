# O que o Stirling e o PdfCraft têm e o AutosPDF ainda não tem

Levantamento de 2026-12-20. Fontes: rotas do núcleo MIT compilado (Stirling 3.6.2), lista pública de ferramentas do editor aberto, documentação pública de planos da Stirling e as 233 ferramentas do `pdfcraft-cli 0.23.1`. O código restrito do Stirling não foi lido.

"Testado" quer dizer que a função respondeu com um arquivo válido no nosso contêiner, com arquivo sintético ([`scripts/sondar_nucleo.py`](../scripts/sondar_nucleo.py), [resultado](../relatorios/testes/sondagem-nucleo-20261220T160059Z.txt): 54 de 57 chamadas). Não mede a fidelidade da conversão.

Atualizado no mesmo dia, depois dos três lotes de integração: saíram desta lista Office para PDF, layout de páginas, formulários (com detecção de campos), anexos, portfólio, numeração Bates contínua, cabeçalho e rodapé, divisão avançada, as demais conversões, imagem e cor e a inspeção avançada; depois, a revisão de OCR palavra a palavra (PdfCraft com o Tesseract).

Atualizado em 2026-12-21, ao fechar as etapas 1 e 2 e o AUT-03: saíram informação oculta e revisões anteriores (PDF-35), acessibilidade (PDF-33), limites dos conversores (PRO-03), papéis no compartilhamento (DOC-09), carimbo de tempo (SIG-05), pedidos de assinatura (SIG-04), envio pelo celular (INT-04) e políticas obrigatórias (AUT-03). O Nextcloud (INT-01) passou a ser testado também contra um Nextcloud 31 real de teste. Do editor na página (PDF-32) entraram substituir texto e anotar; o editor livre de parágrafos continua na lista.

Atualizado em 2026-12-21, com o editor livre de parágrafos: PDF-32 saiu da lista (clicar num parágrafo e mudar texto, fonte, estilo, tamanho, cor, alinhamento, posição e largura, ou apagar, pelo PdfCraft). Fica de fora só o desenho à mão livre e as formas especiais de anotação.

Atualizado em 2026-12-21, ao fechar a etapa 4: saíram da lista o rastreamento distribuído com painel e alertas (OBS-03), o isolamento entre organizações (CLU-03), a residência dos dados por organização (ARM-05) e a instalação sem internet (OFF-02). Os limites de cada um estão na seção 5.

Atualizado em 2026-12-21, com o token A3 no servidor: SIG-06 deixou de ser bloqueado e passou a parcial. Continua fora só o token ligado ao computador de cada pessoa.

Atualizado em 2026-12-22: saíram da lista o Office no formato antigo e os arquivos com macro (PDF-19), o desenho à mão livre, as formas e os carimbos em português (PDF-32), a detecção de campos por IA (IA-02, parcial até ser testada com um modelo real), a página da web para PDF (PDF-36) e a execução do JavaScript do PDF (PDF-37). Correção: esta lista dizia que o núcleo recusava DOC, XLS e PPT; ele os converte, e quem os recusava era a plataforma.

## 1. Stirling: o núcleo já faz, falta integrar

Nada fica nesta seção: o lote 3 integrou imagem e cor (PDF-30) e a inspeção avançada (PDF-31), com tela, API, limites e testes, conferidos também no Docker em 2026-12-20. "Substituir e inverter cores" depende do Ghostscript, que só existe na imagem Docker do núcleo.

## 2. Stirling: exige algo além de integrar

| Função | Motivo | ID |
|---|---|---|
| Assinar com o token A3 ligado ao computador da pessoa | O servidor não o alcança; exigiria um programa em cada computador, fora do escopo. Com o token no USB do **servidor**, a assinatura pelo navegador existe (parcial, ver seção 3) | SIG-06 |
| PDF para CBR | Precisa do programa `rar`, que não é livre; CBZ cobre o mesmo uso | — |

## 3. Stirling: funções de conta, servidor e equipe

Motivo comum: a versão do fornecedor usa código restrito, que não pode ser copiado. Precisam de implementação própria, pelo contrato público. Planos conforme a documentação pública lida em 2026-12-20.

| Função | Plano do fornecedor | Motivo | ID |
|---|---|---|---|
| IA: criar PDF a partir de texto e comentar pelo assistente | por créditos | O assistente próprio (IA-01, parcial) já responde perguntas com citações, resume, sugere nome e pasta e propõe passos. Criar e comentar ficaram de fora de propósito: o assistente só propõe operações sobre o arquivo que a pessoa confere e confirma. Falta também validar com um modelo real (local ou a chave da Anthropic); os testes usam modelos simulados | IA-01 |
| Aplicativo desktop | — | Excluído do escopo pelo usuário | DES-01 |
| Créditos, cobrança e licenças | — | Não se aplicam a uma instalação própria | USO-01 |

Parciais: assinatura com o token A3 no servidor (SIG-06), testada com token simulado, com o SoftHSM2 e, no Windows, com um token físico, mas ainda não num servidor Linux com o token no USB; provisionamento SCIM (SSO-03), testado com pedidos no formato do RFC 7644, do Entra ID e do Okta, mas não com um provedor real (o Keycloak só provisiona por SCIM com extensão); Google Drive (INT-02) e OneDrive/SharePoint (INT-03) testados só contra simulações locais dos contratos (falta validar com contas reais, que dependem do aplicativo OAuth criado pela administração do escritório); cadastro do certificado e assinatura pela tela não conferidos no navegador, porque a ferramenta de automação recusou enviar o arquivo .p12 de teste (CER-01, SIG-02; a API está validada); assistente de IA testado só contra modelos simulados (IA-01).

## 4. PdfCraft

São usados a verificação de tarjas, a numeração Bates contínua, o cabeçalho e rodapé, a detecção de campos de formulário, a revisão de OCR (com o Tesseract instalado na imagem da plataforma), a informação oculta e as revisões anteriores, a acessibilidade, a substituição de texto, as anotações, os desenhos e carimbos, o editor de parágrafos (`text_paragraphs` e `text_edit`), a leitura das linhas para a detecção de campos por IA e a execução do JavaScript do PDF. Regra do projeto: quando os dois atendem, vale o Stirling; o PdfCraft entra onde o teste provar vantagem.

| Função | Motivo de não estar incorporada | ID |
|---|---|---|
| Comparação com relatório em PDF | Testado; a comparação própria já atende | PDF-23 |
| Unir, dividir, girar, senha, marcadores, metadados, PDF/A, Word, compactar, assinar | Já atendidos pelo núcleo Stirling | — |
| Medição, camadas, 3D, pré-impressão, XFA, modelos de página | Uso especializado; sem demanda identificada no escritório | — |
| Impressão, certificados do Windows ou macOS, controle da janela | Só fazem sentido no programa instalado no computador | — |
| Servidor MCP próprio | Proibido pelo requisito do projeto (um único MCP, com as nossas permissões) | — |

## 5. Limites conhecidos do que já existe

| Onde | Limite |
|---|---|
| Lista de arquivos | A tela carrega 100 por vez, informa o total e tem "Carregar mais"; a busca por nome (sem diferenciar maiúsculas nem acentos), as pastas e "Selecionar todos" valem para a lista inteira. Cada execução aceita até 100 arquivos. A API entrega até 500 por pedido e o MCP, 200; os dois informam o total e como pedir o restante |
| Conversão do Office | Conferida pelo texto, com arquivos simples. A aparência de documentos complexos não foi medida. Os formatos de 97-2003 (DOC, XLS, PPT) entram; protegidos por senha, não |
| Office com macro | Recusado até a pessoa declarar que aceita os riscos, um arquivo de cada vez e só na interface. A macro nunca é executada: valores que ela calcularia ficam como estavam no arquivo |
| Desenhar na página | Até 200 desenhos por vez. Ficam como anotações, que outros programas podem mover ou apagar; para fixá-los, use “Achatar” na página inteira, que a converte em imagem. Não entra em automações |
| Detecção de campos por IA | Usa o assistente configurado (desligado por padrão) e só foi testada com modelos simulados. Só páginas com texto; até 50 páginas e 300 campos. É uma sugestão para conferir antes de criar |
| Página da web para PDF | Desligada por padrão (`compose.pagina-web.yaml`). Não executa JavaScript: página montada por script sai vazia ou incompleta, e a tela avisa. Não entra em sites com login. Fontes do site não são usadas; a aparência é próxima, não idêntica. Testada com um site sintético |
| Comprimir | O núcleo pede o qpdf 12 e a imagem traz o 11.9, do Ubuntu 24.04; por isso ele não usa o qpdf. A compressão normal não depende dele. Só falta a segunda tentativa, para quando a principal falha: nesse caso o arquivo sai sem redução |
| Recortar | Esconde, não apaga. Para eliminar o que ficou fora há uma opção, que converte as páginas em imagem |
| Token A3 no servidor | Um token por vez e uma assinatura por vez, um arquivo por pedido; só chaves RSA. O PIN fica num arquivo do servidor, e quem o titular autoriza assina sem digitá-lo. Sem token, a ferramenta avisa e não assina. Carimbo de tempo é outra operação. Não funciona com vários servidores em conjunto (ADR 60): a fila é comum, e o servidor sem o token recusaria o trabalho. O titular confirma o cadastro antes do primeiro uso; quem administra e redefine a senha dele, ou cria uma conta em nome dele, ainda conseguiria confirmar por ele um certificado novo, e isso fica na auditoria (ADR 74) |
| PDFs de centenas de MB | Desligado por padrão (`AUTOSPDF_MAX_ARQUIVO_MB`). Com a memória recomendada para 600 MB, quase tudo vai até esse tamanho; pôster, sobrepor e PDF para HTML e XML param um pouco antes, o portfólio fica em 100 MB, e as saídas com a marca d'água obrigatória, em 200 MB. O ensaio com 600 MB cobriu nove operações; nas outras o limite é projeção de medidas menores ([tabela](instalacao.md#arquivos-acima-de-100-mb)). Editar, anotar, desenhar e revisar o OCR valem para até um pedido de páginas por vez, e trocar texto sem dizer as páginas só cabe se o PDF couber num pedido. Fechar a página interrompe o envio (ADRs 79 e 83) |
| “Tarjar áreas” em PDF grande | Acima do limite de um pedido (`AUTOSPDF_MAX_UPLOAD_MB`), só as páginas com tarja viram imagem; as outras continuam com texto. Marcadores, campos de formulário e anexos não passam para o resultado, e a descrição da ferramenta avisa (ADR 83) |
| Muitos arquivos grandes ao mesmo tempo | A plataforma limita quanto de documento fica na memória. Acima disso, o pedido espera até 20 s e depois a tela pede para tentar de novo (ADR 73) |
| Muitas tentativas de login ao mesmo tempo | O servidor confere duas senhas por vez, com fila curta. Numa enxurrada, quem entra pode receber “tente de novo em instantes”, principalmente se todos saem pelo mesmo endereço (ADR 72) |
| Anexos e portfólio | 20 arquivos e 15 MB por vez; portfólio de até 100 MB |
| Bates contínua | Até 50 PDFs por vez, com a soma dentro do limite de envio; um arquivo com senha interrompe o conjunto |
| Divisão avançada | Até 200 partes. Uma página maior que o limite pedido sai sozinha, e o resultado avisa. As seções só escondem: cada uma ainda guarda a página inteira, a não ser que se marque a opção de eliminar, que converte em imagem |
| Folha separadora | O QR Code contém o endereço do site da Stirling, porque o leitor do núcleo só aceita os textos dele. Nada abre esse endereço, mas quem apontar o celular para a folha cai no site |
| HTML, Markdown, e-mail, SVG e EPUB → PDF | Nada é buscado fora do arquivo: imagens, fontes e estilos externos ficam de fora, e scripts não rodam. A aparência de páginas complexas pode mudar. No SVG, o núcleo desenha as letras como traços: o texto aparece, mas a busca e a tarja por termo só o encontram depois do OCR (a tela avisa). E-mail: anexos são listados, não convertidos; MSG (Outlook) não é aceito |
| PDF → Excel e CSV | Só tabelas com texto. Tabela de duas colunas curtas e sem linhas desenhadas pode não ser reconhecida em nenhum modo; sem tabela, a plataforma avisa em vez de entregar um arquivo vazio |
| PDF → HTML, XML, EPUB, PowerPoint | Servem para reaproveitar o conteúdo; a aparência não é idêntica. PDF digitalizado precisa de OCR antes. O EPUB sai sem os cabeçalhos e rodapés que se repetem nas páginas (a ferramenta avisa, e a conferência aponta as palavras que faltam); no HTML e no XML, a linha repetida aparece uma vez só |
| Cabeçalho e rodapé | Uma linha por posição, com as três fontes padrão do PDF, que só têm o alfabeto ocidental |
| Detectar campos | É uma sugestão, para conferir na tela antes de criar. Reconhece linhas, caixas e quadradinhos; até 500 por documento |
| Remover imagens | Em página digitalizada, a página inteira é uma imagem e fica em branco; a conferência aponta quais |
| Extrair imagens | Imagens repetidas saem uma vez; imagens dentro de desenhos agrupados não saem. Até 2.000 arquivos por ZIP |
| Separar fotos | Precisa de fundo claro e fotos afastadas umas das outras; se nada for achado, a mensagem sugere ajustar a área mínima e a tolerância |
| Inverter todas as cores, efeito de digitalização e marca d'água com a opção de converter em imagem | A página vira imagem: o texto deixa de ser selecionável e pesquisável (a tela e o resultado avisam). Substituir e inverter cores depende do Ghostscript, que o núcleo local de desenvolvimento não tem |
| Carimbo de texto | Texto literal ("@date" sai como escrito), até 300 caracteres, com as fontes padrão do PDF |
| Propriedades e PDF/A | O PDF/A é verificado pelo veraPDF do núcleo: é conformidade de formato, não garante a aceitação por um tribunal específico |
| Mostrar JavaScript | Mostrado como texto, sem executar; até 200 scripts e 20.000 caracteres de cada um no relatório |
| Executar JavaScript | Recusado até a pessoa declarar que aceita os riscos, um arquivo de cada vez e só na interface. Usa o motor do PdfCraft, que não tem todos os recursos do Acrobat. Só os campos podem mudar; o que o código pede fora do documento é relatado, não atendido |
| Incorporar fontes | Usa fontes equivalentes do servidor quando a original não está disponível; a aparência pode mudar levemente |
| Remover assinatura digital | O carimbo visível da assinatura, se houver, continua desenhado, sem valor de assinatura. Não entra em automações nem no MCP |
| Renomear pelo título | Usa o texto da primeira página; página digitalizada precisa de OCR antes. Só o dono renomeia |
| Comentários gravados no PDF | Viram notas na margem direita da página do comentário (na primeira, se ele não indica página); as respostas vão no texto da nota. Os resolvidos ficam de fora, a não ser que se peça. Não entra em automações |
| OCR de arquivos grandes | Vai em blocos de 20 páginas (ADR 77). Leva de 1,5 a 3 segundos por página, conforme o processador: mil páginas, quase uma hora. O PDF com defeito que o pypdf não separa vai inteiro e, se tiver centenas de páginas, pode não caber na memória do núcleo |
| Página que o OCR não consegue ler | O resultado diz quais páginas ficaram sem nenhum texto, mas não separa a que está em branco da ilegível, nem percebe a leitura só parcial. Letra pequena digitalizada em baixa resolução (perto de 100 dpi) sai com letras trocadas: digitalize em 300 dpi (ADR 78) |
| Revisão de OCR | Só páginas digitalizadas: as que já têm texto ficam de fora, e a tela informa. Idiomas: português, português e inglês, inglês, espanhol. Até 50 páginas por leitura. Ao aplicar, as páginas são lidas de novo; se a releitura não coincidir com a revisada, nada é gravado. A camada de texto fica invisível atrás da imagem, que não muda. O verificador faz uma leitura de OCR por vez. Não entra em automações nem no MCP |
| Resultados guardados | Exportações e relatórios ficam disponíveis por 30 dias (configurável); depois, o trabalho mostra que o resultado expirou. Versões de documentos não expiram |
| Google Drive | Validado só contra simulação local do OAuth 2.0 e da Drive API v3. Fora de um Workspace com app **Interno**, o escopo `drive.readonly` é restrito e exige verificação do Google. Importa PDF e converte Documentos, Planilhas, Apresentações e Desenhos Google em PDF (até o limite de envio); outros formatos (Word enviado ao Drive, imagens) não são importados. Atalhos do Drive não aparecem. "Compartilhados comigo" lista o primeiro nível; para enviar para lá, é preciso escolher uma pasta. O seletor do próprio Google (Picker) não é usado: a navegação é da plataforma, pelo servidor |
| OneDrive e SharePoint | Validado só contra simulação local do Microsoft identity platform v2 e do Graph v1.0. Mostra o OneDrive e as bibliotecas dos sites que a pessoa **segue** no SharePoint (até 20 sites); "Compartilhados comigo" não aparece. Converte Word, Excel, PowerPoint, OpenDocument, RTF e CSV em PDF pelo próprio Microsoft. Só nuvem comercial (não as nacionais, como a do governo dos EUA). Os links de download e de envio só são seguidos em HTTPS e nos domínios do Microsoft (configuráveis) |
| Substituir texto | Troca o trecho dentro do próprio parágrafo, com a fonte dele. Não troca em texto digitalizado (OCR), campos de formulário, comentários ou trechos que atravessam dois parágrafos: o resultado conta essas ocorrências e diz o motivo. Um texto maior pode avançar sobre o que vem abaixo; confira no visualizador |
| Anotar e destacar | Destaque, sublinhado e risco marcam todas as ocorrências nas páginas escolhidas (até 5.000), sem diferenciar maiúsculas. Caixa de texto, retângulo e nota: até 50 áreas por vez. As anotações levam o nome de quem pediu |
| Papéis no compartilhamento | Leitor, comentarista e editor. Só o dono compartilha, exclui e pede assinaturas; o editor cria versões. Link externo é sempre leitura |
| Pedidos de assinatura | Até 10 pessoas, em ordem, prazo de 1 a 90 dias; um pedido aberto por documento. Ninguém é avisado por e-mail: o pedido aparece em Atividade › Assinaturas. Cada pessoa usa o próprio certificado (PKCS#12) cadastrado na conta |
| Carimbo de tempo | Desligado até a administração informar a autoridade (`AUTOSPDF_TSA_URL`). Pedir o carimbo envia o resumo (hash) do documento à autoridade, não o documento. A conferência mostra que o carimbo é íntegro e corresponde ao arquivo; não avalia se a autoridade é confiável |
| Envio pelo celular | O QR Code vale 15 minutos (até 60), 30 envios e 30 fotos por envio; três abertos por pessoa. O celular precisa alcançar o endereço público configurado (`AUTOSPDF_URL_PUBLICA`), em geral pela rede do escritório |
| Políticas obrigatórias | Na entrada: JavaScript e verificação de tarjas. Na saída externa: versão “sem indícios” e marca d'água na cópia; PDF assinado sai sem a marca. Downloads de quem já tem acesso não mudam |
| Envio ao Google Drive e ao Microsoft | Desligado por padrão. Cria sempre um arquivo novo (no Microsoft, com nome alternativo se já existir); salvar por cima do arquivo remoto não existe, de propósito. Só o dono do documento envia, com confirmação a cada vez, e nunca pelo MCP. A cópia sai do controle de acesso da plataforma |
| Login único (OIDC e SAML) | Desligado por padrão. Contas, papéis e equipes continuam definidos no AutosPDF; o provedor só confirma quem é a pessoa. Sem `AUTOSPDF_SSO_CRIAR_CONTAS`, só entram contas já cadastradas. Sair do AutosPDF não encerra a sessão no provedor. SAML: sem asserção cifrada, sem logout único (SLO) e sem login iniciado pelo provedor; o pedido sai só pelo HTTP-Redirect e a resposta chega só por POST. Validado contra o Keycloak local; falta conferir com o provedor do escritório |
| Armazenamento S3 | Desligado por padrão (`AUTOSPDF_ARMAZENAMENTO=local`). Só chave de acesso e segredo próprios: sem a cadeia de credenciais da AWS (perfil, metadados da instância, papéis), sem SSE-KMS do provedor (o conteúdo já vai cifrado pelo AutosPDF) e sem criar balde. Cotas por pessoa ou equipe não existem. Os objetos antigos do disco não são apagados pela cópia. Validado contra um MinIO local; falta conferir com o provedor escolhido |
| Vários servidores | Opcional (`compose.servidores.yaml` no principal, `compose.servidor-adicional.yaml` nos outros). O banco e o proxy continuam num servidor só: se o principal cair, os outros param de atender; alta disponibilidade deles não está feita. Exige S3 compartilhado e o mesmo `chaves.json` em todos, copiado à mão (a rotação diz quais servidores faltam). Caches de páginas e miniaturas são de cada servidor. Validado numa máquina só, com dois projetos Compose que se enxergam pelas portas publicadas; falta conferir entre duas máquinas |
| Provisionamento (SCIM) | Desligado por padrão (`AUTOSPDF_SCIM`). Usuários e grupos (= equipes); sem operações em lote (bulk), ordenação e ETag. Guarda o e-mail principal; e-mails extras, telefones e `roles` são ignorados. Contas de administração ficam fora do alcance do provedor; reativar uma conta excluída pelo SCIM ou desativada pela administração é decisão da administração |
| Organizações | A organização fica acima das equipes; uma pessoa pertence a uma organização só (o e-mail é único na instalação). A administração da instalação cria organizações, define cota e destino e recupera a administração de uma que ficou sem ninguém ativo nela, mas não lê arquivos nem altera contas de outra organização. Cota só por organização, não por pessoa ou equipe. Quem entra pelo login único é criado na organização principal; o SCIM atende a organização de quem gerou o token |
| Residência dos dados | A regra é por organização, não por equipe. Os arquivos temporários de processamento, as miniaturas e os caches ficam no servidor que processa; a chave mestra fica no servidor. A cópia de segurança junta todas as organizações no volume `backups`. Mudar o destino leva os arquivos com `autospdf mover-organizacao` (não é automático). Destino em disco precisa de um volume montado por sobreposição do compose. Validado contra o MinIO local com dois baldes e duas contas; falta conferir com os provedores e regiões escolhidos |
| Observabilidade | Rastros e painel opcionais, desligados por padrão. O Jaeger de exemplo guarda os rastros em memória (somem ao reiniciar) e o Prometheus guarda 15 dias. Sem Alertmanager: os alertas aparecem no Prometheus e no Grafana, e o aviso por e-mail fica para a administração configurar. O Grafana só abre em 127.0.0.1 |
| Instalação sem internet | Quem instala precisa receber a soma do pacote por outro caminho; sem ela o instalador não roda. O pacote exige o Docker com o armazenamento de imagens do containerd (Engine 29+ ou Docker Desktop) nos dois lados, para o digest se manter no `docker load`. Imagens só para a plataforma do servidor de montagem (linux/amd64). Atualizar exige um pacote novo; não há atualização incremental. O ensaio roda num Docker separado dentro desta máquina, numa rede sem saída; falta repetir num servidor Linux sem internet de verdade |
