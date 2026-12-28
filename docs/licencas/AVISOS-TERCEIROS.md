# Avisos de terceiros — AutosPDF

O código próprio do AutosPDF (`plataforma/`, `scripts/`, `nucleo/`, `implantacao/`) é software livre sob a [GNU AGPL versão 3](../../LICENSE) (`AGPL-3.0-only`). Ele inclui ou executa os componentes abaixo, cada um sob a própria licença. O inventário completo, com 762 componentes, fica em [`inventario.csv`](inventario.csv); o SBOM CycloneDX, em `relatorios/sbom/autospdf.cdx.json`. Ambos são gerados por `scripts/gerar_sbom.py`.

## Componentes principais

| Componente | Revisão | Licença | Texto |
|---|---|---|---|
| Stirling-PDF: somente a parte MIT, compilada da fonte | 3.6.2 / `504c5dc` | MIT | [`terceiros/Stirling-PDF-LICENSE.txt`](terceiros/Stirling-PDF-LICENSE.txt) |
| PdfCraft: `pdfcraft-cli`, sem MCP | 0.23.1 / `191fa21` | MIT OR Apache-2.0 | [`terceiros/PdfCraft-LICENSE-MIT.txt`](terceiros/PdfCraft-LICENSE-MIT.txt), [`terceiros/PdfCraft-LICENSE-APACHE.txt`](terceiros/PdfCraft-LICENSE-APACHE.txt), [`terceiros/PdfCraft-NOTICE.txt`](terceiros/PdfCraft-NOTICE.txt) |
| JPDFium (ponte PDFium do núcleo) e bibliotecas nativas | 1.3.3 | MIT, mais as licenças das bibliotecas embutidas | [`terceiros/jpdfium-natives-linux-x64/`](terceiros/jpdfium-natives-linux-x64/) |
| Interface: tokens de tema copiados do Stirling-PDF (`frontend/src/editor/core/theme/*.css`, `core/tokens/tokens.css`) em `plataforma/autospdf/web/tokens.css` | 3.6.2 / `504c5dc` | MIT | [`terceiros/Stirling-PDF-LICENSE.txt`](terceiros/Stirling-PDF-LICENSE.txt); aviso também no cabeçalho do arquivo |
| Conversor para preto e branco: `autospdf-traco`, código próprio em `plataforma/traco/`, sobre a leitura de PDF do PdfCraft e a `zune-jpeg` (ADR 93) | 1.0.0; zune-jpeg 0.5.15 | AGPL-3.0-only; PdfCraft: MIT OR Apache-2.0; zune-jpeg: MIT OR Apache-2.0 OR Zlib | os do PdfCraft, acima; [`terceiros/zune-jpeg/LICENSE-MIT`](terceiros/zune-jpeg/LICENSE-MIT) |
| SDK oficial da Anthropic (`anthropic`), extra opcional `ia` da plataforma, carregado só quando a administração liga o assistente com provedor externo (ADR 47) | 2.23.0 | Apache-2.0 (versões anteriores à 2.0.0 e contribuições antigas: MIT); inclui cópia de httpx-aiohttp 0.2.0 (BSD-3-Clause) | [`terceiros/anthropic-sdk-python/`](terceiros/anthropic-sdk-python/) |
| `segno` (gera no servidor o QR Code do envio pelo celular, ADR 54) | 1.6.6 | BSD-3-Clause | [`terceiros/segno/LICENSE.txt`](terceiros/segno/LICENSE.txt) |
| `PyJWT` (confere o ID token do login único OIDC, ADR 58) | 2.15.1 | MIT | [`terceiros/pyjwt/LICENSE`](terceiros/pyjwt/LICENSE) |
| `signxml` (confere a assinatura das respostas SAML e assina os pedidos, ADR 58) | 5.6.1 | Apache-2.0 | [`terceiros/signxml/LICENSE`](terceiros/signxml/LICENSE), [`terceiros/signxml/NOTICE`](terceiros/signxml/NOTICE) |
| Dependências do `signxml`: `lxml` (rodas com zlib, libiconv, libxml2, libxslt e libexslt embutidas), `tsp-client`, `requests`, `urllib3`, `charset-normalizer` | 6.2.1; 1.3.0; 2.34.2; 2.8.1; 3.5.3 | BSD-3-Clause (lxml; bibliotecas embutidas: zlib, LGPL-2.1, MIT); Apache-2.0; Apache-2.0; MIT; MIT | [`terceiros/lxml/`](terceiros/lxml/), [`terceiros/tsp-client/`](terceiros/tsp-client/), [`terceiros/requests/`](terceiros/requests/), [`terceiros/urllib3/`](terceiros/urllib3/), [`terceiros/charset-normalizer/`](terceiros/charset-normalizer/) |
| `pyHanko` e `pyhanko-certvalidator` (montam a assinatura PAdES com o token A3, ADR 65), extra `token` da plataforma | 0.38.2; 0.33.1 | MIT; o pyHanko inclui código do PyPDF2 (BSD-3-Clause) | [`terceiros/pyhanko/`](terceiros/pyhanko/), [`terceiros/pyhanko-certvalidator/`](terceiros/pyhanko-certvalidator/) |
| `httpcloak` (abre a conexão com o TJMSP como um navegador, ADR 110), extra `navegador` da plataforma | 1.7.4 | MIT | [`terceiros/httpcloak/LICENSE.txt`](terceiros/httpcloak/LICENSE.txt) |
| `python-pkcs11` (fala com a biblioteca do fabricante do token no serviço `assinador`, ADR 65), extra `token` | 0.10.1 | MIT | [`terceiros/python-pkcs11/LICENSE`](terceiros/python-pkcs11/LICENSE) |
| Dependências dos dois: `asn1crypto`, `oscrypto`, `uritools`, `tzlocal`, `attrs`; `aiohttp`, `aiosignal`, `frozenlist`, `multidict`, `propcache`, `yarl`; `aiohappyeyeballs` | no inventário | MIT; Apache-2.0 (aiohttp: também MIT); PSF-2.0 | uma pasta por pacote em [`terceiros/`](terceiros/) |
| Interface: desenhos de ícones copiados do Stirling-PDF (`frontend/src/editor/core/icons/svg/stirling/*.svg`) em `plataforma/autospdf/web/icones.js`, marcados `[Stirling]` | 3.6.2 / `504c5dc` | MIT; parte da geometria vem do Lucide (ISC) | [`terceiros/Stirling-PDF-LICENSE.txt`](terceiros/Stirling-PDF-LICENSE.txt), [`terceiros/Lucide-LICENSE-ISC.txt`](terceiros/Lucide-LICENSE-ISC.txt) |

**Partes do Stirling sob a "Stirling PDF User License"** (`app/proprietary`, `app/saas`, `engine`, `frontend/src/editor/{proprietary,desktop,saas,cloud}`, `frontend/src/processor`):

- não são compiladas nem distribuídas;
- o build remove esses diretórios e falha se sobrar qualquer arquivo com o texto dessa licença;
- `test_procedencia.py` confere a fonte preparada e o JAR.

**Mudanças feitas na fonte antes de compilar** (ADR 85), sem tocar nos avisos nem nas licenças:

- PdfCraft: o teto de tamanho do arquivo passa de 512 para 2048 MiB, em três arquivos (`plataforma/ajustar-pdfcraft.sh`);
- Stirling-PDF: o limite de expansão dos documentos do Office passa a somar o tamanho do arquivo, numa linha (`nucleo/Dockerfile` e `scripts/preparar_nucleo.py`), e o módulo `:proprietary` sai dos arquivos de compilação.

## Pontos de atenção

Fato observado nos metadados; a interpretação jurídica fica com o escritório.

- **psycopg / psycopg-pool / psycopg-binary (LGPL-3.0-only):**
  - bibliotecas importadas dinamicamente pela plataforma, sem modificação;
  - quem recebe a imagem pode substituí-las (pacotes Python comuns no ambiente da imagem).
- **libiconv (LGPL-2.1) dentro das rodas binárias do `lxml`:**
  - segundo o `LICENSES.txt` do lxml, as rodas oficiais trazem zlib, iconv, libxml2, libxslt e libexslt embutidas no módulo compilado;
  - o AutosPDF usa o lxml sem modificação, só pelo `signxml` (login único SAML);
  - o lxml pode ser recompilado da fonte com outra iconv e trocado na imagem como pacote Python comum.
- **Keycloak (Apache-2.0):** só ferramenta de teste local (`scripts/keycloak_teste.py` baixa a imagem oficial `quay.io/keycloak/keycloak`); não entra nas imagens do AutosPDF.
- **MinIO e cliente `mc` (AGPL-3.0):** só ferramentas de teste local (`scripts/minio_teste.py` baixa as compilações da Chainguard `cgr.dev/chainguard/minio` e `cgr.dev/chainguard/minio-client`, fixadas por digest, porque o projeto MinIO deixou de publicar imagens e arquivou o repositório). Rodam como serviços separados, sem modificação e sem distribuição; o AutosPDF fala com eles só pelo protocolo S3 e não inclui nem liga código deles.
- **Biblioteca PKCS#11 do fabricante do token (por exemplo, o SafeSign):** proprietária. Não vem na imagem, no repositório nem no pacote sem internet; cada escritório instala a sua, com a licença que tiver, e o serviço `assinador` a carrega de uma pasta do servidor (ADR 65).
- **SoftHSM2 (BSD-2-Clause) e OpenSC (LGPL-2.1):** só ferramentas de teste local (`scripts/token_teste.py` os instala numa imagem de teste à parte); não entram nas imagens do AutosPDF.
- **Docker Engine em contêiner (`docker:dind`, Apache-2.0):** só ferramenta de teste local (`scripts/ensaio_offline.py` usa a imagem oficial, fixada por digest, como servidor isolado do ensaio sem internet); não entra no pacote nem nas imagens do AutosPDF.
- **veraPDF (`org.verapdf:*`, GPL-3.0 ou MPL-2.0):**
  - dependência do núcleo Stirling, usada sob a opção MPL-2.0, sem modificação;
  - a licença foi lida do POM pai publicado.
- **Bibliotecas nativas do jpdfium-natives:**
  - incluem componentes LGPL-2.1/3.0 (libvips, glib, libheif, libde265, librsvg, libraw, libexif, libiconv, gettext, util-linux) como bibliotecas compartilhadas dentro do JAR do fornecedor;
  - os textos estão em `terceiros/jpdfium-natives-linux-x64/`;
  - não modificamos essas bibliotecas.
- **Jakarta EE / Jetty / Logback (EPL-2.0, com GPL-2.0 + exceção de classpath como opção):**
  - usadas como bibliotecas, sem modificação.
- **Saxon-HE, Rhino, certifi, option-ext (MPL-2.0):**
  - usados sem modificação.
- **Crates ICU4X e unicode-ident (Unicode-3.0):**
  - licença permissiva com aviso.
- **junrar ("UnRar License"):**
  - permite extrair RAR e proíbe recriar o compressor; o AutosPDF não usa esse recurso diretamente.
- **Sem licença declarada** nos metadados (3): `spring-boot-jarmode-tools` e `xmlresolver`, a conferir nos projetos de origem, mais `common`, módulo do próprio Stirling compilado da fonte MIT.

## Ferramentas do sistema na imagem do núcleo

Instaladas pelos pacotes do Debian/Ubuntu, cada uma com a licença de origem:

- Ghostscript (AGPL-3.0, executado como processo separado);
- qpdf, poppler-utils, unpaper, pngquant;
- Tesseract e seus dados de idioma;
- OCRmyPDF (MPL-2.0).

## Ferramentas do sistema na imagem da plataforma

A imagem `autospdf/plataforma` (que também roda o serviço `verificador`) instala, dos pacotes do Debian 13:

- Tesseract OCR (Apache-2.0), com os dados de idioma português, inglês e espanhol (Apache-2.0);
- qpdf (Apache-2.0), usado por “Comprimir” para a abertura rápida e a compressão sem perda (ADR 93);
- `libpcsclite1` (BSD-3-Clause), o cliente do leitor de cartões usado pelo serviço `assinador` (ADR 65).

O Tesseract (chamado pelo PdfCraft) e o qpdf rodam como processos separados, só no verificador, sem rede e com uma pasta temporária por tarefa.

**Execução como processo separado:** o núcleo chama esses programas por linha de comando; eles não são ligados ao código. O AutosPDF não altera nenhum deles.

## Textos oficiais nas tabelas da conferência de citações

A pasta `plataforma/autospdf/verificacao/dados/` traz tabelas montadas por `scripts/tabelas_juridicas.py` a partir de dados oficiais (ADR 92). O texto não foi mudado, só reorganizado e, na cópia do banco do CNJ, limpo das marcas de página. Cada tabela diz de onde saiu e em que data. O SHA-256 do arquivo de origem vai junto, menos no resumo `leis.json` (o de cada lei está no arquivo dela, em `leis/`) e na cópia do banco do CNJ, que vem de consultas (`scripts/baixar_precedentes.py`), e não de um arquivo.

| Tabela | Origem | Licença |
|---|---|---|
| `leis.json` e `leis/*.json.gz` (152 leis, 147 com o texto) | [Normas.leg.br](https://normas.leg.br/), do Congresso Nacional. Dos dados abertos do Senado Federal vêm o registro do Decreto 57.663/1966 e o número da última lei federal | CC BY 4.0, declarada em cada norma do Normas.leg.br |
| `temas_stj.json.gz` | [Dados abertos do STJ](https://dadosabertos.web.stj.jus.br/dataset/precedentes-qualificados), temas repetitivos | CC BY |
| `sumulas_stj.json.gz` | Enunciados das súmulas, em PDF, no site do STJ | Ato oficial |
| `sumulas_tst.json.gz` | Livro de súmulas, OJs e precedentes normativos, no site do TST | Ato oficial |
| `precedentes_bnp.json.gz` | [Banco Nacional de Precedentes](https://pangeabnp.pdpj.jus.br/), do CNJ, pela pesquisa pública: súmulas e temas do STF, temas do TST e da TNU, IRDR, IAC, orientações e súmulas dos tribunais. O cancelamento da Súmula Vinculante 9 e o texto da 63, que o banco ainda não tinha, foram anotados à mão no código | Ato oficial |

Leis, decisões judiciais e outros atos oficiais não têm proteção de direito autoral (Lei 9.610/1998, art. 8º, IV). As tabelas servem para conferir citações e não substituem a publicação oficial.

## Imagens de terceiros usadas pela pilha

O `compose.yaml` usa, sem modificação e fixadas por digest, as imagens oficiais `postgres:17-alpine` (PostgreSQL License; pacotes do Alpine com as licenças de cada um) e `caddy:2.10-alpine` (Apache-2.0). A sobreposição opcional `compose.observabilidade.yaml` (ADR 61) usa as imagens oficiais do Prometheus (Apache-2.0), do Grafana (AGPL-3.0) e do Jaeger (Apache-2.0), também sem modificação; o AutosPDF fala com elas só por HTTP (métricas, rastros e consultas) e não inclui nem liga código delas.

**Pacote de instalação sem internet (`scripts/pacote_offline.py`, ADR 64):** quem monta o pacote passa a distribuir essas imagens como estão (`docker save`), junto com as imagens próprias. O pacote leva esta pasta `docs/licencas/` inteira, e o `manifesto.json` lista cada imagem pela referência e pelo digest, o que permite obter a fonte correspondente nos projetos de origem. O Grafana (AGPL-3.0) só entra com `--com-observabilidade`. Fato observado; a interpretação jurídica da redistribuição fica com o escritório.
