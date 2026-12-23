# Conferência ICP-Brasil das assinaturas: estudo de viabilidade

Estudo de 2026-12-22, anterior ao código. **Depois foi implementado:** ADR 84 em [`arquitetura.md`](arquitetura.md), uso em [`instalacao.md`](instalacao.md), seções 4.3.8 e 4.3.9, e o que falta provar em [`progresso.md`](progresso.md), seção 3.25. O texto abaixo fica como registro do estudo.

## Resposta curta

- **Conformidade técnica com a ICP-Brasil: viável**, sem biblioteca nova. O pyHanko e o pyhanko-certvalidator, que a plataforma já usa para assinar com o token A3, fazem a parte criptográfica.
- **Validade jurídica: nenhuma ferramenta conclui isso.** A assinatura com certificado ICP-Brasil tem presunção de veracidade em relação a quem assinou (MP 2.200-2/2001, art. 10, § 1º). Poderes de representação, vício de vontade, forma exigida em lei e conteúdo ficam fora do alcance do programa.
- O que a tela pode dizer com honestidade: *“Assinatura íntegra, feita com certificado ICP-Brasil do tipo A3, válido e não revogado em 10/12/2026”*, ou *“Não foi possível confirmar”*, com o motivo.
- O serviço oficial é o [VALIDAR](https://validar.iti.gov.br), do ITI. Não encontramos API pública documentada dele. A conferência daqui seria uma triagem, com indicação do VALIDAR quando o resultado precisar ser oficial.

## O que dá para conferir

| Item | Como | Depende de |
|---|---|---|
| O documento não mudou depois da assinatura | Resumo e assinatura criptográfica | Nada |
| O certificado vem da ICP-Brasil | Cadeia até uma raiz do ITI | Raízes guardadas na instalação e atualizadas pela administração |
| Tipo do certificado (A1 a A4) | Identificador da política, `2.16.76.1.2.{1,2,3,4}.n` | Nada |
| Nome, CPF ou CNPJ do titular | Campos `2.16.76.1.3.1` e `2.16.76.1.3.3` do certificado | Nada. São dados pessoais: só para quem já pode ler o arquivo |
| Não estava revogado | Lista de revogados (LCR) da autoridade | **Saída de rede** para os endereços das autoridades, hoje desligada |
| Era válido na data da assinatura | Carimbo de tempo, se houver | Sem carimbo, a data é só a declarada por quem assinou |
| Segue uma política de assinatura do ITI (AD-RB, AD-RT, AD-RC, AD-RA) | Atributos da assinatura e lista de políticas aprovadas | Código próprio: a biblioteca não traz as regras da ICP-Brasil |

Cada item precisa de três respostas possíveis: confirmado, reprovado e **não foi possível conferir**. A assinatura do gov.br usa outra cadeia, que não é a ICP-Brasil, e deve aparecer com o próprio nome, não como inválida.

## O que o protótipo mostrou

Raiz, autoridade e titular sintéticos no formato da ICP-Brasil, sem rede, com as versões já instaladas (pyHanko 0.38.2, pyhanko-certvalidator 0.33.1).

| Caso | Resultado |
|---|---|
| Assinatura boa, com LCR | Confirmada. Tipo A3 e CPF lidos do certificado |
| Conteúdo adulterado | Reprovada: não está íntegra |
| Raiz de fora da lista | Íntegra, sem cadeia confiável |
| Certificado revogado na véspera | Revogado |
| Certificado vencido, conferido hoje | Não confirmado |
| O mesmo, conferido na data em que valia | Confirmado |
| Chaves P-256, P-521, brainpool de 512 bits e Ed448 | Confirmadas |
| **Sem nenhuma LCR** | **A biblioteca responde “confiável” do mesmo jeito.** A plataforma teria de dizer “revogação não conferida” |

Não foi testado: um documento assinado com certificado ICP-Brasil de verdade, a LCR real de uma autoridade e a comparação com o VALIDAR.

## Se for implementar

1. **Sem rede:** raízes do ITI instaladas pela administração, com o resumo SHA-512 conferido. Integridade, cadeia, tipo e titular, com “revogação não conferida”.
2. **Revogação:** saída de rede só para os endereços liberados, por um serviço à parte, com as listas guardadas até vencerem. O ITI admite até 6 horas entre uma lista e outra, então a resposta vale para a última lista publicada.
3. **Data e política:** carimbo de tempo, validação na data da assinatura e políticas PAdES.
4. **Prova:** comparar com o VALIDAR um conjunto de documentos de teste assinados com A1, A3, gov.br, vencido e revogado.

O passo 1 já responde à pergunta mais comum: “este certificado é mesmo ICP-Brasil?”. O passo 2 é o que permite dizer “válido”, e depende de a administração aceitar a saída de rede.

**Decisões da administração:** liberar ou não a saída para as autoridades certificadoras; quem atualiza as raízes (as v12 e v13 são de 2024 e 2025, e a troca continua); fornecer documentos de teste assinados de verdade, sem dado de cliente.

**Riscos:** raiz antiga demais reprova assinatura boa; raiz revogada (v3, v8 e v9) que fique na lista aprova assinatura ruim; algoritmo que a biblioteca não conhece tem de sair como “não conferido”, e a norma já admite os pós-quânticos (ML-DSA).

## Fontes

- [MP 2.200-2/2001](https://www.planalto.gov.br/ccivil_03/mpv/antigas_2001/2200-2.htm) e [Lei 14.063/2020](https://www.planalto.gov.br/ccivil_03/_ato2019-2022/2020/lei/l14063.htm), cujas regras de assinatura não se aplicam a processos judiciais (art. 2º, parágrafo único, I); para eles, a [Lei 11.419/2006](https://www.planalto.gov.br/ccivil_03/_ato2004-2006/2006/lei/l11419.htm).
- [Repositório da AC Raiz](https://www.gov.br/iti/pt-br/assuntos/repositorio/repositorio-ac-raiz) e [certificados das autoridades, com resumo SHA-512](https://acraiz.icpbrasil.gov.br/credenciadas/CertificadosAC-ICP-Brasil/).
- DOC-ICP-01.01 (algoritmos), DOC-ICP-04 (certificados) e DOC-ICP-15.03 (políticas de assinatura), publicados pelo ITI.
