# Créditos e franquia do fornecedor (USO-01) — só como referência

O AutosPDF **não usa** conta, licença, vinculação nem créditos da Stirling. Este documento registra a regra do
fornecedor apenas para comparação, como pede o escopo. Nenhuma franquia real foi consumida para escrevê-lo.

## Fonte

Documentação pública do Stirling-PDF que vem no próprio repositório, na revisão fixada em `upstream.lock`
(`504c5dcb0b158356baaacbe57f36be1817730341`). Ela está no índice da documentação
`frontend/src/editor/core/generated/docsManifest.json`, que é uma pasta permitida, e foi consultada em 2026-12-21.
As páginas usadas foram:

- **Account linking** (`docs/Stirling-Account-Link.md` do repositório Stirling-Tools.github.io);
- **Modes** (`docs/Modes-and-Licensing.md`).

O texto abaixo é um resumo nosso, não uma cópia. Vale para essa revisão: o fornecedor pode mudar a regra.

## A regra, resumida

- **Quem consome.** Automação (pipelines, fluxos e políticas), ferramentas de IA e chamadas diretas de API com chave
  consomem unidades de processamento. As ferramentas manuais e interativas sem IA não consomem. Pedidos de informação,
  de configuração e de download também não.
- **Unidade de documento.** Cada arquivo usa 1 unidade a cada 25 páginas ou 5 MB, valendo o que der mais.
  Exemplos: 30 páginas usam 2 unidades; 12 MB usam 3.
- **Servidor próprio não vinculado.** Tem uma franquia mensal padrão de 1.000 unidades.
- **Servidor vinculado.** A vinculação liga o servidor à conta de uma equipe na nuvem do fornecedor. O servidor passa a
  usar a franquia e os créditos pagos da equipe. A cada 24 horas, ele envia a contagem de usuários, os totais de uso e
  a identificação da instância. Recebe de volta o plano, a franquia e os créditos disponíveis. A documentação diz que
  PDFs, nomes de arquivo e listas de usuários não são enviados.
- **Licenças.** A licença Team cobre as chamadas diretas de API. Automação e IA continuam consumindo a franquia
  aplicável. A licença Enterprise dispensa a vinculação.

## Como fica no AutosPDF

| Ponto | AutosPDF |
|---|---|
| Módulo de medição e cobrança | Fica em pastas que não podem ser usadas (`app/proprietary`, `app/saas`). O núcleo é compilado sem ele (`nucleo/Dockerfile`), e `/api/v1/account-link/*` responde 404. |
| Vinculação à nuvem | Desligada na configuração do núcleo (`stirling.billing.account-link.enabled=false`, em `compose.yaml` e `scripts/nucleo-local.sh`). O núcleo também não tem saída para a internet (rede `motor`, conferida por `scripts/verificar_isolamento.py`). |
| Telemetria do fornecedor | Desligada (`SYSTEM_ENABLEANALYTICS`, `SYSTEM_ENABLEPOSTHOG`, `SYSTEM_ENABLESCARF`, `SYSTEM_SHOWUPDATE`). |
| Limite de uso | Não existe franquia nem crédito. Os limites são técnicos e configurados pelo administrador: tamanho de envio, tempo, memória, CPU e fila (PRO-03). |
| Automação, IA e API | As três são da própria plataforma. A IA é opcional e desligada por padrão. Nenhuma delas consome unidades de terceiros. |

## Teste reproduzível

O teste fica em `plataforma/testes/test_y_franquia.py`:

- `test_nucleo_sem_conta_licenca_nem_vinculacao` confere no núcleo que `accountLinkAvailable`, `premiumEnabled`,
  `runningEE`, as estatísticas e o aviso de atualização estão desligados, e que a rota de vinculação não existe.
- `test_franquia_do_fornecedor_nao_se_aplica` faz 1.001 chamadas de API seguidas ao núcleo. Elas passam da franquia de
  1.000 unidades de um servidor não vinculado, e todas são concluídas. O teste leva uns 3 minutos.
