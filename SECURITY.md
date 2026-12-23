# Política de segurança

O AutosPDF guarda documentos sigilosos. Se você encontrou uma falha, avise de forma reservada antes de publicá-la.

## Como relatar

1. Abra a aba **Security** do repositório no GitHub e escolha **Report a vulnerability** (relato privado).
2. Diga a versão ou o commit, quem consegue explorar a falha (alguém sem conta, um usuário comum, o autor de um PDF recebido), os
   passos para reproduzir e o dano.
3. Use só PDFs e contas fictícios. Não envie documentos reais, senhas, chaves, certificados ou dados de clientes.

Não abra uma issue pública com os detalhes. Se a opção de relato privado não aparecer, abra uma issue sem detalhes técnicos,
só pedindo um canal reservado.

Este é um projeto mantido em tempo parcial, sem prazo garantido de resposta e sem programa de recompensa. O autor do relato é
citado na correção, se quiser.

## O que interessa

O [modelo de ameaças](THREAT-MODEL.md) descreve as pessoas envolvidas, o que precisa ser protegido e as garantias que o código
pretende dar. São especialmente úteis relatos sobre:

- uma pessoa ou organização que lê, altera ou apaga arquivos de outra;
- login, sessão, chaves de API, SSO, SCIM e links externos;
- um arquivo malicioso que executa código, lê o servidor, acessa a rede ou derruba o serviço;
- JavaScript de um PDF ou macro que rode sem o aceite da pessoa, ou que alcance algo além do próprio arquivo;
- página da web ou certificado que faça o servidor acessar a rede interna;
- assinatura dada como ICP-Brasil, ou como não revogada, sem ser;
- uma tarja dada como conferida quando o texto continua recuperável;
- uso indevido de certificado A1 ou do token A3.

Falhas do Stirling-PDF, do PdfCraft ou de outra dependência devem ir também ao projeto de origem. Avise aqui quando for possível
alcançá-las pelo AutosPDF.

## Versões

Só a versão mais recente do ramo principal recebe correções.

## Limites conhecidos

- Quem administra o servidor tem acesso às chaves, aos arquivos decifrados e ao PIN do token A3. A plataforma não protege contra essa pessoa.
- A verificação de tarjas reduz o risco, mas não substitui a conferência humana antes de protocolar ou enviar.
- A plataforma não garante validade jurídica de assinaturas nem conformidade com a LGPD. A conferência ICP-Brasil é técnica, depende das raízes e listas guardadas na instalação e não substitui o VALIDAR, do ITI.
- Faça e teste a cópia de segurança dos volumes **e** da pasta `segredos/`. Sem as chaves, os arquivos não podem ser recuperados.
