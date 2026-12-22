# Análise técnica — núcleo Stirling-PDF (MIT) e PdfCraft

| | Stirling-PDF | PdfCraft |
|---|---|---|
| Versão | 3.6.2 | 0.23.1 |
| Commit | [`504c5dc`][st] | [`191fa21`][pc] |
| Data do commit | 2026-12-17 22:45 UTC | 2026-12-18 01:08 UTC |
| Parte analisada | Somente a licenciada sob MIT. `app/proprietary`, `app/saas`, `engine` e `frontend/src/{editor/proprietary,editor/desktop,editor/saas,editor/cloud,processor}` **não foram lidos** | Tudo (MIT OR Apache-2.0) |

Análise feita em 2026-12-18. Os links apontam para o arquivo e a linha **no commit fixado**.

**Como ler as marcas:**

| Marca | Significado |
|---|---|
| **[código]** | Lido diretamente no fonte do commit fixado. Diz o que o código faz, não que foi executado |
| **[testado]** | Comportamento reproduzido contra o núcleo compilado dessa fonte (`127.0.0.1:8180`). Comando e resultado em [`relatorios/investigacao/nucleo-comportamentos.json`](../relatorios/investigacao/nucleo-comportamentos.json), gerado por `scripts/investigar_nucleo.py`, ou na suíte `plataforma/testes` |
| **[inferência]** | Conclusão que depende de algo fora do repositório (Spring/Jetty, sistema operacional) ou que não foi executada |

---

## 1. Componentes

### 1.1 Núcleo Stirling, como está no commit

```mermaid
flowchart LR
  subgraph Navegador
    T["Ferramenta React<br/>Merge.tsx, OCR.tsx, Redact.tsx…"] --> H["Hook da operação<br/>useMergeOperation…"]
    H --> TO["useToolOperation<br/>(POST multipart, resposta blob)"]
  end
  TO -->|HTTP| A
  subgraph "Servidor (Spring Boot, Jetty embutido)"
    A["@AutoJobPostMapping<br/>AutoJobAspect"] --> J["JobExecutorService<br/>threads virtuais, timeout"]
    J --> C["Controller<br/>MergeController, OCRController…"]
    C --> F["CustomPDFDocumentFactory<br/>(PDFBox)"]
    C --> JP["JPDFium<br/>(PDFium nativo)"]
    C --> PE["ProcessExecutor<br/>semáforo por tipo"]
    PE --> X["ocrmypdf / tesseract /<br/>ghostscript / python"]
    C --> TF["TempFileManager<br/>TempFile / TempDirectory"]
    J -. "?async=true" .-> TM["TaskManager<br/>(mapa em memória)"]
    TM --> FS["FileStorage → LocalDiskFileStore<br/>/tmp/stirling-files"]
    TC["TempFileCleanupService<br/>varredura agendada"] --> TF
  end
```

### 1.2 Como a AutosPDF usa o núcleo

```mermaid
flowchart LR
  U["Navegador<br/>(interface pt-BR da AutosPDF)"] -->|HTTPS| P[Proxy Caddy]
  P --> W["Plataforma FastAPI<br/>autorização, versões, auditoria"]
  W --> B[(PostgreSQL<br/>fila, metadados, auditoria)]
  W --> D[("Armazenamento cifrado<br/>AES-256-GCM")]
  T["Trabalhador<br/>(fila durável)"] --> B
  T --> D
  T -->|"POST síncrono, nomes genéricos<br/>rede interna"| N["Núcleo Stirling MIT<br/>sem login, sem porta publicada"]
  T -->|"somente os bytes autorizados<br/>rede isolada, token"| V["Verificador PdfCraft<br/>(pdfcraft-cli, sem MCP)"]
```

O núcleo e o verificador **não** têm acesso ao banco, aos volumes nem à internet. A arquitetura completa e as decisões estão em [`arquitetura.md`](arquitetura.md).

---

## 2. União de PDFs: rastreamento ponta a ponta

**Caminho:** `Merge.tsx` → `useMergeOperation.ts` → `POST /api/v1/general/merge-pdfs` → `AutoJobPostMapping` → `MergeController.mergePdfs`. **[código]**

| # | Salto | Onde | O que acontece |
|---|---|---|---|
| 1 | Botão "Unir" | [`Merge.tsx#L27-L31`][merge-tsx], [`#L179`][merge-tsx-btn] | `useBaseTool` liga parâmetros e operação; `onClick: base.handleExecute` |
| 2 | Hook | [`useMergeOperation.ts#L17`][merge-op-ep], [`#L22-L30`][merge-op-params], [`#L44-L58`][merge-op-form] | Endpoint fixo; `sortType:"orderProvided"`, `removeCertSign`; monta `fileInput[]` e `clientFileIds` |
| 3 | Envio | [`useToolOperation.ts#L448-L464`][tool-op-multi] | Um único `POST` multipart com todos os arquivos, `responseType: "blob"`. A interface nunca envia `?async=true` (busca em `frontend/src/editor/core`) |
| 4 | Anotação | [`AutoJobPostMapping.java#L31-L86`][ajpm] | Meta-anotada com `@RequestMapping(POST)`, multipart; `timeout=-1`, `retryCount=1`, `queueable=false` |
| 5 | Aspecto | [`AutoJobAspect.java#L49-L129`][aspect] | Lê `?async` ([`#L54`][aspect-async]), reescreve argumentos ([`#L262-L318`][aspect-args]) e chama `runJobGeneric` |
| 6 | Executor | [`JobExecutorService.java#L105-L269`][exec] | Executa em thread virtual com timeout (padrão: mínimo entre 20 min e o tempo de sessão, [`#L67-L76`][exec-timeout]) |
| 7 | Controller | [`MergeController.java#L224-L395`][merge-ctrl] | `mergePdfs(@ModelAttribute MergePdfsRequest, fileOrder)`; ordena ou reordena ([`#L260-L266`][merge-sort]), converte imagens, une com JPDFium e, se pedido, achata assinaturas |

### 2.1 Ciclo de vida do PDF na união **[código]**

| Etapa | Onde |
|---|---|
| **Lido** | `MultipartFile[]` ligado pelo Spring ([`#L244`][merge-l244], [`#L255`][merge-l255]); os comparadores de ordenação reabrem cada arquivo com `pdfDocumentFactory.load` ([`#L168-L214`][merge-cmp]) |
| **Copiado** | Cada upload vira arquivo temporário via `tempFileManager.convertMultipartFileToFile` ([`#L282-L285`][merge-copy]), em `STIRLING_TEMPFILES_DIRECTORY` ou `java.io.tmpdir/stirling-pdf` ([`GeneralUtils.java#L74-L112`][genutils]); imagens são convertidas em memória e gravadas em temporário ([`#L571-L587`][merge-img]) |
| **Transformado** | Pré-validação com `PdfDocument.open` ([`#L290-L294`][merge-prevalid]); `mergeWithJpdfium` ([`#L589-L643`][merge-jp]); achatamento de assinatura em PDFBox ([`#L340-L361`][merge-flat]) |
| **Guardado** | `outputTempFile` ([`#L353-L368`][merge-out]), devolvido por `WebResponseUtils.pdfFileToWebResponse` ([`#L394`][merge-resp]). O núcleo **não persiste** o resultado; ele vai para quem chamou |
| **Excluído** | `finally` apaga os temporários de entrada ([`#L385-L389`][merge-finally]); a saída é apagada quando o fluxo da resposta fecha ([`WebResponseUtils.java#L185+`][webresp-managed]) ou no erro ([`#L375-L378`][merge-err]). Rede de segurança: `TempFileCleanupService` (idade máxima 24 h, varredura a cada 30 min, [`settings.yml.template#L266-L267`][settings-tmp]) |

### 2.2 Sequência manual (síncrona), a usada pela interface do Stirling e pela AutosPDF

```mermaid
sequenceDiagram
  actor Ana
  participant UI as Merge.tsx
  participant Hook as useMergeOperation /<br/>useToolOperation
  participant Asp as AutoJobAspect
  participant Exe as JobExecutorService
  participant Ctl as MergeController
  participant Tmp as TempFileManager
  participant JP as JPDFium
  Ana->>UI: clica "Unir"
  UI->>Hook: handleExecute → executeOperation
  Hook->>Asp: POST /api/v1/general/merge-pdfs<br/>fileInput[], sortType=orderProvided, removeCertSign=false
  Asp->>Exe: runJobGeneric(async=false)
  Exe->>Ctl: mergePdfs(request) em thread virtual, com timeout
  Ctl->>Tmp: copia cada upload para um temporário
  Ctl->>JP: PdfDocument.open (pré-validação) e união
  JP-->>Ctl: arquivo de saída temporário
  Ctl-->>Exe: ResponseEntity(ManagedTempFileResource)
  Exe-->>Hook: 200 application/pdf (fluxo)
  Note over Ctl,Tmp: finally apaga as entradas;<br/>a saída é apagada ao fechar o fluxo
  Hook-->>UI: Blob do resultado no navegador
```

### 2.3 Sequência assíncrona (`?async=true`)

```mermaid
sequenceDiagram
  participant Cli as Cliente da API
  participant Asp as AutoJobAspect
  participant Exe as JobExecutorService
  participant TM as TaskManager (memória)
  participant Ctl as MergeController
  participant FS as FileStorage (disco)
  participant JC as JobController
  Cli->>Asp: POST …/merge-pdfs?async=true (multipart)
  Asp->>Asp: processArgsInPlace: copia para o FileStorage<br/>somente PDFFile.fileInput (MultiplePDFFiles fica de fora)
  Asp->>Exe: runJobGeneric(async=true)
  Exe->>TM: createTask(jobId) + registerPendingInputFiles
  Exe-->>Cli: 200 {"async":true,"jobId":…}
  Note over Cli,Exe: a requisição HTTP termina; o servidor<br/>descarta os uploads multipart [inferência]
  Exe->>Ctl: mergePdfs(request original) em outra thread
  Ctl--xExe: NoSuchFileException ou Path nulo (A-07)
  Exe->>TM: registra erro ou resultado (processJobResult → FileStorage)
  loop consulta
    Cli->>JC: GET /api/v1/general/job/{id}
  end
  Cli->>JC: GET /job/{id}/result
  Note over TM,FS: cleanupOldJobs a cada 10 min; concluídos expiram em 30 min,<br/>pendentes em 1440 min; apaga resultados e cópias de entrada
```

Referências: aspecto [`#L272-L313`][aspect-copy] e [`#L340-L356`][aspect-attr]; executor [`#L111-L118`][exec-id], [`#L187-L221`][exec-async]; resultado [`#L271-L425`][exec-result]; estado em [`TaskManager.java#L47`][tm-map]; disco em [`LocalDiskFileStore.java#L46-L99`][ldfs]; consultas em [`JobController.java#L64-L161`][jobctl]; limpeza em [`TaskManager.java#L70`][tm-clean] e [`#L599-L615`][tm-del]. **[código]**

---

## 3. OCR **[código]**

**Caminho:** `OCR.tsx` ([`#L57-L59`][ocr-tsx]) → `useOCROperation.ts` → `POST /api/v1/misc/ocr-pdf` ([`#L22`][ocr-ep]) → [`OCRController.processPdfWithOCR#L105-L248`][ocr-ctrl] (`resourceWeight=LARGE`).

| Etapa | Onde |
|---|---|
| **Lido / copiado** | `inputFile.transferTo(tempInputFile)` ([`#L158-L161`][ocr-copy]) |
| **Transformado** | Com o grupo OCRmyPDF habilitado: `ocrmypdf --output-type pdf --pdf-renderer {hocr\|sandwich}` mais opções ([`#L297-L342`][ocr-cmd]), via `ProcessExecutor(OCR_MY_PDF)` ([`#L385-L402`][ocr-exec]). Em erro de multiprocessamento, repete com `--jobs 1` ([`#L347-L353`][ocr-retry]); o código de saída 6 vira 400 pedindo `skip-text`/`force-ocr` ([`#L398-L415`][ocr-6]). Sem OCRmyPDF: Tesseract página a página a 300 dpi ([`#L417-L557`][ocr-tess]). Ghostscript só com `removeImagesAfter` ([`#L360-L380`][ocr-gs]) |
| **Guardado** | PDF temporário, ou ZIP com `sidecar` ([`#L200-L239`][ocr-out]) |
| **Excluído** | try-with-resources nas entradas; `TempDirectory` do Tesseract ([`#L422`][ocr-tdir]); `finally` ([`#L240-L247`][ocr-finally]) |
| **Limites** | 30 min por processo ([`ApplicationProperties.java#L2173-L2199`][ap-timeouts]); sessões simultâneas: Tesseract 1, Ghostscript 8, OCRmyPDF 2 ([`#L2132-L2150`][ap-sessions]) |

**[testado]** `test_catalogo_nucleo.py::test_ocr_no_nucleo_pagina_digitalizada` gera uma página só de imagem (200 dpi), passa pelo OCR do núcleo e exige o texto "PROCURA" na saída. Passou, sem `xfail`.

## 4. Conversão **[código]**

`Convert.tsx` ([`#L107-L109`][conv-tsx]) → `useConvertOperation.ts` ([`#L266-L371`][conv-op]): um POST por arquivo, ou um POST em lote quando imagens são combinadas. Mapa de endpoints em [`convertConstants.ts#L26-L29`][conv-map].

| Conversão | Controller | Lido / copiado | Transformado | Guardado / excluído |
|---|---|---|---|---|
| PDF → imagem | [`ConvertImgPDFController#L81-L262`][cimg] | Em memória (`ByteArrayOutputStream`, [`#L440-L470`][cimg-mem]) | `PdfUtils.convertFromPdf` (recusa dpi acima de `maxDPI`); WebP via script Python ([`#L190-L192`][cimg-webp]) | Em memória; o ramo WebP usa `Files.createTempFile` **fora** do `TempFileManager` ([`#L157-L182`][cimg-raw]) e limpa no `finally` ([`#L246-L261`][cimg-fin]) |
| Imagem → PDF | [`#L264-L298`][img2pdf] | Em memória | `PdfUtils.imageToPdf` ([`#L503-L521`][pu-img]) | `byte[]` na resposta |
| Office → PDF | [`ConvertOfficeController#L141-L180`][office] | Diretório temporário `office2pdf_` ([`#L80-L113`][office-dir]) | **Sem LibreOffice**: biblioteca `com.stirling:stirling-office-convert` executada no próprio processo ([`build.gradle#L51-L55`][gradle-office]; [`OfficeToPdfService#L104-L157`][office-svc]); a fonte dessa biblioteca não está no repositório | `TempFile` gerenciado ([`#L160-L169`][office-out]); diretório apagado no `finally` ([`#L175-L178`][office-fin]) |

## 5. Tarja (redação)

`Redact.tsx` → `useRedactOperation.ts`: **só o modo automático chama o servidor** (`/api/v1/security/auto-redact`, [`#L18-L20`][red-op]). A tarja manual é aplicada no navegador pelo EmbedPDF ([`RedactionAPIBridge.tsx#L117-L118`][red-bridge]). **[código]**

| Caminho | O que o código faz | Comportamento testado |
|---|---|---|
| `/auto-redact`, via JPDFium ([`RedactController#L140-L310`][red-auto]) | `PdfRedactor.redact` com `removeContent(true)` e `redactMetadata(true)` ([`#L222-L253`][red-jp]); exige verificação ([`TextRedactionService#L42-L64`][red-verify]). Lê o arquivo duas vezes: `load` e `transferTo` para um temporário ([`#L208-L220`][red-copy]) | **[testado]** O CPF pesquisado sumiu do texto extraível. O rótulo "CPF", que não estava na lista e ficava sob um retângulo preexistente, continua extraível, e o PdfCraft o aponta |
| `/auto-redact`, alternativa após erro do JPDFium ([`#L278-L301`][red-fallback]) | `finalizeRedaction(…, isTextRemovalMode=false)` → só **acrescenta retângulos** ao conteúdo (`AppendMode.APPEND`, [`ManualRedactionService#L146-L212`][mrs-found]); o texto continua no arquivo, salvo com `convertPDFToImage=true` | Não reproduzido: o erro do JPDFium não foi provocado **[inferência sobre o efeito]** |
| `/redact`, por área ([`RedactController#L92-L138`][red-manual]) | `redactAreas`/`redactPages` desenham retângulos em `APPEND` e não removem nada ([`ManualRedactionService#L58-L140`][mrs-areas]). O resumo da operação promete "Remove content under selected areas" ([`#L98-L105`][red-summary]) | **[testado]** Com a área cobrindo a página inteira e `convertPDFToImage=false`, o CPF **continua extraível** por pypdf e pdftotext, e o PdfCraft acusa 2 achados `covered-text`. Com `convertPDFToImage=true`, a página vira imagem e o texto deixa de ser extraível |

Os temporários da tarja automática são fechados por try-with-resources ([`#L215`][red-copy]); a saída é apagada ao fechar o fluxo. **[código]**

## 6. Assinatura

| Caminho | Fatos **[código]** |
|---|---|
| Certificado: `CertSign.tsx` → `useCertSignOperation.ts` ([`#L21`][cs-ep]) → [`CertSignController.signPDFWithCert#L482-L710`][cs-ctrl] | PEM, PKCS12 e JKS são lidos com `getBytes()` e ficam só em memória ([`#L562-L594`][cs-ks], [`#L724-L744`][cs-load]); o PIN é zerado ao final ([`#L698-L706`][cs-pin]). PDF aberto com `pdfDocumentFactory.load` ([`#L259`][cs-load-pdf]) e salvo **incrementalmente** num `TempFile` ([`#L679-L693`][cs-save]) |
| Tipo `SERVER` | `ServerCertificateServiceInterface` ([`#L11-L42`][cs-iface]) é injetada como opcional e **não tem implementação MIT**. **Parada no contrato público** |
| Repositórios do sistema (`WINDOWS_STORE`, `MACOS_KEYCHAIN`, `PKCS11`) | `HardwareKeyStoreService` só aceita requisições de loopback ([`#L121-L146`][hks]) |
| Assinatura visual | Sem servidor: `endpoint: null`, aplicada no navegador ([`useSignOperation.ts#L53-L63`][sign-op]). Assinaturas salvas vão para `localStorage` ou para `/api/v1/proprietary/signatures` ([`signatureStorageService.ts#L45`][sign-store]), que fica do lado restrito. **Parada no contrato público** |
| Persistido | Só o logotipo: `customFiles/signature/logo.png` ([`SignatureLogoStore.java#L41-L42`][logo]) |

**[testado]** `scripts/investigar_nucleo.py` cria um PKCS12 autoassinado de teste, chama `cert-sign` (HTTP 200, 1 campo `/Sig` e `/ByteRange` na saída) e usa o PDF assinado no achado A-05. Nenhum certificado real foi usado.

---

## 7. Achados

| ID | Achado | Evidência | Consequência na AutosPDF |
|---|---|---|---|
| A-01 | A tarja por área (`/redact`) **só cobre**: o texto continua extraível, ao contrário do que diz o resumo da operação | **[código]** [`ManualRedactionService#L58-L140`][mrs-areas], [`RedactController#L98-L105`][red-summary]. **[testado]** CPF extraível por pypdf e pdftotext; PdfCraft com 2 achados | A AutosPDF não oferece essa operação como "remoção". A tarja usa `auto-redact`, e todo resultado passa por **Verificar tarjas** antes de liberar links |
| A-02 | A alternativa da tarja automática, após erro do JPDFium, também só cobre | **[código]** [`#L278-L301`][red-fallback]. Efeito sobre o arquivo: **[inferência]**, não provocado | Mesma resposta: a verificação PdfCraft é obrigatória e falha fechado |
| A-03 | A tarja automática remove o termo pesquisado, mas não trata tarjas falsas que já existiam no arquivo | **[testado]** CPF removido; rótulo sob retângulo preexistente segue extraível | Demonstrado na interface ([`03-indicio-tarja-falsa.jpg`](../relatorios/interface/03-indicio-tarja-falsa.jpg)) e em `test_tarjar_texto_e_verificar` |
| A-04 | O núcleo MIT **não verifica** tarjas de PDFs que recebe; não há endpoint para isso no OpenAPI compilado (143 caminhos) | **[código]** `build/openapi/nucleo-openapi.json` | É a melhoria que o PdfCraft traz (seção 8) |
| A-05 | `removeCertSign`: padrão `true` na API, `false` na interface | **[código]** [`MergePdfsRequest.java#L27-L34`][mpr], [`useMergeParameters.ts#L13-L17`][merge-params], [`useMergeOperation.ts#L27`][merge-op-rcs]. **[testado]** PDF assinado de teste unido sem o campo ou com `true`: 0 campos `/Sig`; com `false`: 1 campo e `/ByteRange` | A plataforma **sempre envia o valor explicitamente** e, antes de alterar um PDF assinado, exige confirmação (HTTP 409 sem ela; `test_seguranca.py`) |
| A-06 | `invalidIndexes` e `pageCounts` são calculados e nunca usados em `mergePdfs` | **[código]** [`MergeController#L271`][merge-inv], [`#L293`][merge-inv2], [`#L305-L313`][merge-pc] | Nenhuma: a AutosPDF valida cada entrada antes de enviar e confere a ordem depois, com leitor independente |
| **A-07** | No modo `?async=true`, campos com **vários arquivos** (`MultiplePDFFiles`, `MultipartFile[]`) não são copiados; o trabalho roda depois da resposta e encontra o upload já descartado | **[código]** [`AutoJobAspect#L272`][aspect-copy] (só `PDFFile`), [`MultiplePDFFiles.java#L12-L14`][mpf], [`JobExecutorService#L194-L221`][exec-async]. **[testado]** 33 tentativas em 4 rodadas, **2 concluídas**; as demais falharam com `NoSuchFileException` ou `Path` nulo. Com 4 arquivos de 192 KiB, falhou. Efeito equivalente esperado em `/img/pdf`, `/file/pdf` e nos arquivos secundários de `/cert-sign`: **[inferência]**, não testado | A plataforma **nunca usa `?async=true`**: chama o núcleo de forma síncrona a partir do trabalhador e faz a assincronia na fila durável própria (`adaptadores/stirling.py`) |
| A-08 | O estado dos trabalhos assíncronos fica em memória (`ConcurrentHashMap`; `InProcessJobStore` também em memória) | **[código]** [`TaskManager.java#L47`][tm-map], [`InProcessJobStore.java#L18-L26`][ipjs]. Perda no reinício e falta de compartilhamento entre instâncias: **[inferência]** | Fila, estado e resultados ficam no PostgreSQL e no armazenamento cifrado da plataforma; `test_04_reinicio_persistencia_e_auditoria` confirma a persistência |
| A-09 | Erros técnicos em inglês, com HTTP 500 para entrada inválida; no modo assíncrono, o erro **expõe o caminho absoluto** de arquivos do servidor | **[código]** [`JobExecutorService#L259-L264`][exec-err], [`ExceptionUtils#L157-L171`][exu] (idioma do servidor, não da requisição), [`ProcessExecutor#L267-L280`][pexec-err]. **[testado]** Arquivo não-PDF na união devolve HTTP 500 com `"Job failed: java.io.IOException: JPDFium merge failed"`; o trabalho assíncrono traz o caminho do servidor, que o relatório mascara | A plataforma valida o formato antes do núcleo e **nunca repassa** texto do núcleo: traduz para mensagens pt-BR com código estável (`test_07…`, `formato_invalido`) |
| A-10 | O caminho síncrono também aplica timeout, embora o Javadoc diga "só com async" | **[código]** [`JobExecutorService#L227`][exec-sync-timeout], [`AutoJobPostMapping#L47-L52`][ajpm-doc] | O trabalhador usa o próprio timeout por operação (`timeout_s`), menor que o do núcleo |
| A-11 | `queueable=false` por padrão; a união nunca entra na fila de recursos do núcleo | **[código]** [`AutoJobPostMapping#L75`][ajpm-q] | A concorrência é limitada pelo número de trabalhadores da plataforma |
| A-12 | O comentário do aspecto cita `@Order(0)`, mas a anotação é `@Order(20)` | **[código]** [`AutoJobAspect#L35`][aspect-order], [`#L52`][aspect-comment] | Nenhuma (documental) |
| A-13 | Temporários fora do `TempFileManager` no ramo WebP | **[código]** [`ConvertImgPDFController#L157-L182`][cimg-raw] | O núcleo roda com sistema de arquivos somente leitura e `/tmp` em `tmpfs` (`compose.yaml`), e esse espaço some quando o contêiner reinicia |
| A-14 | A conversão Office usa uma biblioteca externa (`stirling-office-convert`) cuja fonte não está no repositório | **[código]** [`build.gradle#L51-L55`][gradle-office]. A licença declarada no POM (MIT) está no [inventário](licencas/inventario.csv) | A conversão Office fica **pendente** na matriz até ser testada com arquivos sintéticos e com a licença conferida no projeto de origem |
| A-15 | Certificado do servidor e assinaturas salvas no servidor dependem de código restrito | **[código]** [`ServerCertificateServiceInterface#L11-L42`][cs-iface], [`signatureStorageService.ts#L150-L266`][sign-store2] | Parada no contrato público; implementação própria na etapa 2 (SIG/CER na [matriz](paridade.csv)) |

O servidor embutido observado nos testes é **Jetty**: os temporários de upload ficam em `jetty-127_0_0_1-8180-…/MultiPart…`. O descarte desses arquivos ao fim da requisição é comportamento do framework, não do repositório. **[inferência]**

---

## 8. PdfCraft: o que se usa e por quê

**O que é usado:** só o comando `audit` do `pdfcraft-cli` ([`check.rs#L9-L38`][pc-audit]), compilado com `--no-default-features`, sem MCP. Ele procura três classes de problema ([`audit/src/lib.rs#L47-L71`][pc-kinds]) **[código]**:

| `kind` | Significado | Cenário da entrega |
|---|---|---|
| `covered-text` | Cobertura escura opaca (retângulo, traço grosso, destaque) sobre texto ainda extraível | "retângulo opaco sobre texto extraível: apontar página e região" |
| `unapplied-mark` | Anotação `/Redact` colocada e nunca aplicada | "marcação pendente: avisar" |
| `hidden-under-white` | Retângulo branco sobre texto ainda extraível | Tratado como indício |

**Vantagem demonstrada:** o núcleo MIT não verifica tarjas (A-04), e as próprias tarjas do núcleo podem só cobrir (A-01, A-02). Num mesmo arquivo, o PdfCraft apontou o texto que continuava sob a tarja manual do núcleo. **[testado]** Por isso, ele entra como **verificador**, não como transformador: une, tarja e OCR continuam no Stirling (regra "Stirling por padrão").

**Divergências do PdfCraft e como a AutosPDF as trata:**

| ID | Fato | Evidência | Tratamento |
|---|---|---|---|
| P-01 | `audit` sai com **código 0 e 0 achados** em arquivo ilegível ou corrompido; `info` sai com código 1 | **[testado]** dois PDFs corrompidos sintéticos | A plataforma roda `info` antes de `audit`; falha de `info` → **"Verificação inconclusiva"** e bloqueio da liberação (`test_05d`, `test_interpretacao_pdfcraft.py`) |
| P-02 | A saída traz `file` (caminho) e `covered_text` (o próprio texto sigiloso) | **[código]** [`check.rs#L27-L36`][pc-out] | O arquivo é passado como `entrada.pdf` num diretório temporário; a plataforma guarda só página, classe e região, nunca `covered_text` nem a saída bruta (`test_05e`, `test_verificador_http.py`) |
| P-03 | Código de saída 1 significa "achados" e também "erro" | **[código]** [`check.rs#L37`][pc-exit] | O contrato de interpretação exige JSON válido com `count` igual ao número de `findings`; qualquer desvio vira "inconclusiva" (15 casos parametrizados) |

---

## 9. O que não foi verificado

- Comportamento sob carga e com arquivos grandes de verdade (centenas de MB). Os limites da plataforma foram testados; os do núcleo, não.
- Conversão Office → PDF (A-14) e a tarja automática pelo caminho alternativo (A-02).
- Efeito de A-07 em `/img/pdf`, `/file/pdf` e `/cert-sign`.
- Execução em Linux: os testes de comportamento rodaram no Windows, com o núcleo compilado da mesma fonte. A imagem Linux só é construída no servidor (ver [`progresso.md`](progresso.md)).

<!-- Referências: Stirling-PDF @ 504c5dcb0b158356baaacbe57f36be1817730341 -->
[st]: https://github.com/Stirling-Tools/Stirling-PDF/commit/504c5dcb0b158356baaacbe57f36be1817730341
[pc]: https://github.com/storytold/pdfcraft/commit/191fa21bd3d35fa2d14e20da9a86fcddbd205493
[merge-tsx]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/tools/Merge.tsx#L27-L31
[merge-tsx-btn]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/tools/Merge.tsx#L179
[merge-op-ep]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/merge/useMergeOperation.ts#L17
[merge-op-params]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/merge/useMergeOperation.ts#L22-L30
[merge-op-form]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/merge/useMergeOperation.ts#L44-L58
[merge-op-rcs]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/merge/useMergeOperation.ts#L27
[merge-params]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/merge/useMergeParameters.ts#L13-L17
[tool-op-multi]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/shared/useToolOperation.ts#L448-L464
[ajpm]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/annotations/AutoJobPostMapping.java#L31-L86
[ajpm-doc]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/annotations/AutoJobPostMapping.java#L47-L52
[ajpm-q]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/annotations/AutoJobPostMapping.java#L75
[aspect]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/aop/AutoJobAspect.java#L49-L129
[aspect-async]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/aop/AutoJobAspect.java#L54
[aspect-args]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/aop/AutoJobAspect.java#L262-L318
[aspect-copy]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/aop/AutoJobAspect.java#L272-L313
[aspect-attr]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/aop/AutoJobAspect.java#L340-L356
[aspect-order]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/aop/AutoJobAspect.java#L35
[aspect-comment]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/aop/AutoJobAspect.java#L52
[exec]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/JobExecutorService.java#L105-L269
[exec-timeout]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/JobExecutorService.java#L67-L76
[exec-id]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/JobExecutorService.java#L111-L118
[exec-async]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/JobExecutorService.java#L187-L221
[exec-sync-timeout]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/JobExecutorService.java#L227
[exec-err]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/JobExecutorService.java#L259-L264
[exec-result]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/JobExecutorService.java#L271-L425
[tm-map]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/TaskManager.java#L47
[tm-clean]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/TaskManager.java#L70
[tm-del]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/TaskManager.java#L599-L615
[ipjs]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/cluster/inprocess/InProcessJobStore.java#L18-L26
[ldfs]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/cluster/inprocess/LocalDiskFileStore.java#L46-L99
[jobctl]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/common/controller/JobController.java#L64-L161
[genutils]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/util/GeneralUtils.java#L74-L112
[webresp-managed]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/util/WebResponseUtils.java#L185
[settings-tmp]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/resources/settings.yml.template#L266-L267
[mpr]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/model/api/general/MergePdfsRequest.java#L27-L34
[mpf]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/model/api/MultiplePDFFiles.java#L12-L14
[merge-ctrl]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L224-L395
[merge-sort]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L260-L266
[merge-l244]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L244
[merge-l255]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L255
[merge-cmp]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L168-L214
[merge-copy]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L282-L285
[merge-img]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L571-L587
[merge-prevalid]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L290-L294
[merge-jp]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L589-L643
[merge-flat]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L340-L361
[merge-out]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L353-L368
[merge-resp]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L394
[merge-finally]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L385-L389
[merge-err]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L375-L378
[merge-inv]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L271
[merge-inv2]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L293
[merge-pc]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/MergeController.java#L305-L313
[ocr-tsx]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/tools/OCR.tsx#L57-L59
[ocr-ep]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/ocr/useOCROperation.ts#L22
[ocr-ctrl]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L105-L248
[ocr-copy]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L158-L161
[ocr-cmd]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L297-L342
[ocr-exec]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L385-L402
[ocr-retry]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L347-L353
[ocr-6]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L398-L415
[ocr-tess]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L417-L557
[ocr-gs]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L360-L380
[ocr-out]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L200-L239
[ocr-tdir]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L422
[ocr-finally]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/misc/OCRController.java#L240-L247
[ap-timeouts]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/model/ApplicationProperties.java#L2173-L2199
[ap-sessions]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/model/ApplicationProperties.java#L2132-L2150
[pexec-err]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/util/ProcessExecutor.java#L267-L280
[exu]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/util/ExceptionUtils.java#L157-L171
[conv-tsx]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/tools/Convert.tsx#L107-L109
[conv-op]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/convert/useConvertOperation.ts#L266-L371
[conv-map]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/constants/convertConstants.ts#L26-L29
[cimg]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/ConvertImgPDFController.java#L81-L262
[cimg-mem]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/ConvertImgPDFController.java#L440-L470
[cimg-webp]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/ConvertImgPDFController.java#L190-L192
[cimg-raw]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/ConvertImgPDFController.java#L157-L182
[cimg-fin]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/ConvertImgPDFController.java#L246-L261
[img2pdf]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/ConvertImgPDFController.java#L264-L298
[pu-img]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/util/PdfUtils.java#L503-L521
[office]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/ConvertOfficeController.java#L141-L180
[office-dir]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/ConvertOfficeController.java#L80-L113
[office-out]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/ConvertOfficeController.java#L160-L169
[office-fin]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/converters/ConvertOfficeController.java#L175-L178
[office-svc]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/service/OfficeToPdfService.java#L104-L157
[gradle-office]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/build.gradle#L51-L55
[red-op]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/redact/useRedactOperation.ts#L18-L20
[red-bridge]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/components/viewer/RedactionAPIBridge.tsx#L117-L118
[red-auto]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/RedactController.java#L140-L310
[red-jp]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/RedactController.java#L222-L253
[red-copy]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/RedactController.java#L208-L220
[red-fallback]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/RedactController.java#L278-L301
[red-manual]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/RedactController.java#L92-L138
[red-summary]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/RedactController.java#L98-L105
[red-verify]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/TextRedactionService.java#L42-L64
[mrs-areas]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/ManualRedactionService.java#L58-L140
[mrs-found]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/ManualRedactionService.java#L146-L212
[cs-ep]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/certSign/useCertSignOperation.ts#L21
[cs-ctrl]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/CertSignController.java#L482-L710
[cs-ks]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/CertSignController.java#L562-L594
[cs-load]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/CertSignController.java#L724-L744
[cs-pin]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/CertSignController.java#L698-L706
[cs-load-pdf]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/CertSignController.java#L259
[cs-save]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/controller/api/security/CertSignController.java#L679-L693
[cs-iface]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/ServerCertificateServiceInterface.java#L11-L42
[hks]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/core/src/main/java/stirling/software/SPDF/service/HardwareKeyStoreService.java#L121-L146
[sign-op]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/hooks/tools/sign/useSignOperation.ts#L53-L63
[sign-store]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/services/signatureStorageService.ts#L45
[sign-store2]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/frontend/src/editor/core/services/signatureStorageService.ts#L150-L266
[logo]: https://github.com/Stirling-Tools/Stirling-PDF/blob/504c5dcb0b158356baaacbe57f36be1817730341/app/common/src/main/java/stirling/software/common/service/SignatureLogoStore.java#L41-L42
[pc-audit]: https://github.com/storytold/pdfcraft/blob/191fa21bd3d35fa2d14e20da9a86fcddbd205493/apps/pdfcraft-cli/src/check.rs#L9-L38
[pc-out]: https://github.com/storytold/pdfcraft/blob/191fa21bd3d35fa2d14e20da9a86fcddbd205493/apps/pdfcraft-cli/src/check.rs#L27-L36
[pc-exit]: https://github.com/storytold/pdfcraft/blob/191fa21bd3d35fa2d14e20da9a86fcddbd205493/apps/pdfcraft-cli/src/check.rs#L37
[pc-kinds]: https://github.com/storytold/pdfcraft/blob/191fa21bd3d35fa2d14e20da9a86fcddbd205493/crates/audit/src/lib.rs#L47-L71
