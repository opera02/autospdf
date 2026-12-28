# AutosPDF

Plataforma livre de PDF para escritórios de advocacia. Roda no **seu servidor**, com Docker, e é usada pelo **navegador**, em
português do Brasil. Os documentos não saem da sua rede, a menos que você ligue uma integração externa e confirme o envio.

[![Licença: AGPL-3.0](https://img.shields.io/badge/licen%C3%A7a-AGPL--3.0-blue)](LICENSE)

![Tela principal do AutosPDF, com a lista de ferramentas à esquerda e os arquivos à direita](relatorios/interface/66-tela-principal.jpg)

O AutosPDF junta a parte de código aberto do [Stirling-PDF](https://github.com/Stirling-Tools/Stirling-PDF) (MIT), que faz as
operações de PDF, e o [PdfCraft](https://github.com/storytold/pdfcraft) (MIT/Apache-2.0), que verifica tarjas e trata texto. Em
volta dos dois, este projeto acrescenta o que um escritório precisa: contas, equipes, permissões por arquivo, versões, auditoria,
assinaturas e automações.

> **Situação:** versão 0.1, em desenvolvimento. Foi testada com Docker Compose no Docker Desktop e num servidor Linux
> nativo. Comece por um ambiente de teste, com documentos fictícios.

## O que faz

São 98 operações na interface, cada uma com uma explicação de uso; quase todas também na API:

| Área | Recursos |
|---|---|
| **Organizar** | Unir (com índice), dividir, girar, reordenar, recortar e extrair páginas; livreto e várias páginas por folha; marcadores, anexos e portfólios; numeração Bates em sequência por vários arquivos |
| **Comprimir** | Por qualidade ou até caber num tamanho em MB ou KB, em cores, tons de cinza ou preto e branco |
| **Ler e imprimir** | Procurar, selecionar e copiar o texto, zoom, duas páginas lado a lado; imprimir, compartilhar e baixar, do arquivo ou do visualizador |
| **Converter** | De Word, Excel e PowerPoint (também os de 97-2003), OpenDocument, HTML, e-mail (também o .msg do Outlook), imagens, EPUB e páginas da web para PDF; de PDF para PDF/A, Word, Excel, CSV, texto, imagens e outros |
| **OCR** | Reconhecimento de texto, com revisão palavra a palavra sobre a imagem |
| **Tarjar** | Por termo, por tipo de dado (CPF, CNPJ, telefone, processo e outros), por área ou pelo texto selecionado na página, com **verificação automática** de texto que continua recuperável sob a tarja |
| **Editar** | Texto e parágrafos na própria página, anotações, desenho à mão livre, setas, carimbos em português, formulários, cabeçalho e rodapé |
| **Assinar** | Certificado A1, token A3 ligado ao servidor, imagem da assinatura (desenhada, fotografada ou feita no celular), carimbo de tempo e pedidos de assinatura a várias pessoas |
| **Conferir** | Comparar versões pelo texto ou pela aparência, validar assinaturas, achar informação oculta, JavaScript, revisões antigas e problemas de acessibilidade |
| **Conferir o que foi recebido** | Achar **ordens escondidas para IA** (letra branca, camadas, metadados, caracteres invisíveis) em PDF, Word, HTML ou texto colado, e comparar as súmulas, os temas e as leis citados com tabelas oficiais que vêm no programa; com a consulta à internet ligada, também acórdãos do STJ e números de processo |
| **Trabalhar em equipe** | Equipes, papéis por arquivo, comentários, links com prazo, envio de fotos pelo celular com QR Code |
| **Automatizar** | Sequências de operações, com modelos prontos e que podem ser levadas a outra instalação num arquivo, sem senhas; lotes, pastas monitoradas, políticas obrigatórias, API REST e servidor MCP |
| **Administrar** | Auditoria encadeada, login único (OIDC e SAML), SCIM, organizações isoladas, S3, vários servidores, métricas e backup |

Integrações opcionais, todas **desligadas por padrão**: Nextcloud, Google Drive, OneDrive/SharePoint, página da web em PDF,
consulta a fontes oficiais de leis e jurisprudência, notificações por e-mail e assistente de IA (modelo na sua rede ou provedor externo),
que também sugere campos de formulário.

<table>
<tr>
<td width="50%"><img src="relatorios/interface/63-tarjar-por-tipo-de-dado.jpg" alt="Página com CPF, telefone e e-mail tarjados, e o aviso de que a conferência não achou texto recuperável"><br><sub>Tarja por tipo de dado, conferida em seguida</sub></td>
<td width="50%"><img src="relatorios/interface/67-selecionar-texto-na-pagina.jpg" alt="Texto selecionado na página, com os botões de copiar, tarjar, destacar e pôr link"><br><sub>Texto selecionado na página, com o que fazer com ele</sub></td>
</tr>
<tr>
<td width="50%"><img src="relatorios/interface/59-comprimir-ate-um-tamanho.jpg" alt="Compressão que levou um PDF de 886 KB a 131 KB, com o limite de 300 KB"><br><sub>Comprimir até caber num tamanho</sub></td>
<td width="50%"><img src="relatorios/interface/39-token-assinado-conferido.jpg" alt="Documento de teste assinado com token e conferência da assinatura ao lado"><br><sub>Assinatura com token (de teste) e conferência</sub></td>
</tr>
</table>

## Instalar

Você precisa de um servidor Linux x86_64 com Docker Engine 24+ e Compose v2, 4 vCPU, 8 GB de memória e 20 GB livres.

```sh
git clone https://github.com/opera02/autospdf.git && cd autospdf
./scripts/obter-upstream.sh      # baixa o Stirling-PDF e o PdfCraft nas revisões fixadas
./scripts/gerar-segredos.sh      # cria as senhas e chaves desta instalação em segredos/
cp .env.example .env             # ajuste domínio, porta e limites
docker compose up -d --build     # a primeira compilação demora
docker compose ps                # todos os serviços devem ficar "healthy"
```

Abra `https://localhost:8443` (ou o domínio que você definiu no `.env`) e entre com `AUTOSPDF_ADMIN_EMAIL` e a senha de
`segredos/admin_senha.txt`. A troca da senha é pedida no primeiro acesso. Com o certificado local padrão, o navegador mostra um
aviso até você instalar a autoridade do Caddy.

**Guarde uma cópia de `segredos/` e do volume de chaves, separada da cópia dos dados.** Sem as chaves, os documentos não podem ser
recuperados.

O [guia de instalação](docs/instalacao.md) trata de TLS, backup, instalação sem internet, integrações, token A3 e vários servidores.

## Segurança

- A permissão é conferida no servidor, por arquivo e por ação. O original é preservado; cada operação cria uma versão nova.
- Os documentos ficam cifrados em disco, com as chaves separadas dos dados.
- Os conversores rodam em contêineres sem privilégios, sem internet e com limites de memória e tempo.
- Arquivo do Office com macro e JavaScript de PDF são recusados. A pessoa pode liberar um arquivo de cada vez, depois de ler os riscos e
  declarar que os aceita; a macro nunca é executada, e o JavaScript roda isolado. A administração pode proibir.
- O assistente de IA não lê texto escondido sem a pessoa ver o aviso e confirmar, traga ele uma ordem ou não.
- PDF com assinatura digital não é alterado sem a pessoa confirmar. Numa pasta monitorada, ela precisa ligar a opção e aceitar os riscos, e o
  resultado sai em arquivo novo.
- Só o proxy publica porta. Os logs e as métricas não levam nomes de arquivos, pessoas ou conteúdo.

Em dezembro de 2026, o projeto passou por uma revisão de segurança com agentes de IA, e as falhas confirmadas foram corrigidas com
testes ([registro](docs/progresso.md)). Isso não substitui uma auditoria independente, que ainda não foi feita.

O [modelo de ameaças](THREAT-MODEL.md) diz o que o projeto protege e contra quem. Encontrou uma falha? Siga o [SECURITY.md](SECURITY.md) e
não abra uma issue pública.

## O que o projeto não promete

- **Validade jurídica.** A plataforma assina e confere a integridade, mas não garante validade jurídica. A conferência ICP-Brasil é técnica, foi testada com as raízes do ITI, mas só com assinaturas sintéticas, e exige que a administração instale as raízes do ITI ([como](docs/instalacao.md#438-conferência-icp-brasil)). O resultado oficial é o do VALIDAR, do ITI.
- **Conformidade com a LGPD.** Ela depende de como o escritório usa e administra o sistema.
- **Tarja infalível.** A verificação reduz o risco, mas não substitui a conferência humana.
- **Paridade total com os planos pagos do Stirling-PDF.** De 113 itens acompanhados, 101 estão validados por teste, 11 parciais e 1 fora do
  escopo (aplicativo de desktop). As opções de cada ferramenta foram comparadas uma a uma com as da parte aberta. Veja a [matriz](docs/paridade.csv)
  e as [lacunas](docs/lacunas.md), com o que ficou de fora e o motivo.

Entre os itens parciais: Google Drive, Microsoft, IA e notificações por e-mail foram testados só com simuladores; a assinatura com token A3 funcionou com um token
físico no Windows, mas falta repetir num servidor Linux; a conferência ICP-Brasil ainda não viu
um certificado real.

## Como funciona

```mermaid
flowchart LR
  N[Navegador, API ou MCP] -->|HTTPS| P[Proxy]
  P --> A[Plataforma]
  A --> B[(Banco e fila)]
  T[Trabalhador] --> B
  A --> D[(Arquivos cifrados)]
  T --> D
  T --> S[Núcleo Stirling-PDF]
  T --> V[Verificador PdfCraft]
```

| Pasta | Conteúdo |
|---|---|
| `plataforma/` | Aplicação (Python e FastAPI), interface web e testes |
| `nucleo/` | Imagem do núcleo Stirling-PDF, compilada só da parte MIT |
| `implantacao/`, `compose*.yaml` | Proxy, observabilidade e variações da instalação |
| `scripts/` | Instalação, verificação e desenvolvimento |
| `docs/` | [Arquitetura e decisões](docs/arquitetura.md), [análise técnica](docs/analise.md), [sistema visual](docs/design.md), [andamento](docs/progresso.md) |
| `relatorios/` | Resultados dos testes, capturas de tela e SBOM |

## Contribuir

Relatos de erro, ideias, documentação e código são bem-vindos. Leia o [CONTRIBUTING.md](CONTRIBUTING.md) antes de começar e use
**somente dados fictícios**, inclusive em capturas de tela.

## Licença

O código do AutosPDF está sob a [GNU Affero General Public License, versão 3](LICENSE). Você pode usar, estudar, alterar e
distribuir. Se oferecer uma versão alterada a outras pessoas pela rede, ofereça também o código dela: publique a sua versão e
informe o endereço em `AUTOSPDF_URL_CODIGO_FONTE`, que aparece no link "Código-fonte" da interface.

Os componentes de terceiros mantêm as próprias licenças, listadas nos [avisos](docs/licencas/AVISOS-TERCEIROS.md) e no
[inventário](docs/licencas/inventario.csv).

O AutosPDF é um projeto independente, sem vínculo com o Stirling-PDF ou o PdfCraft nem apoio deles. As funções equivalentes às dos
planos pagos foram escritas do zero; nenhum código restrito do Stirling-PDF é usado, e nada aqui exige conta, licença ou crédito do
fornecedor.
