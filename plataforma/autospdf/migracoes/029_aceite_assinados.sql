-- Pasta monitorada que também processa PDF com assinatura digital (ADR 90). Guarda o aceite de riscos com a versão do texto aceito
-- ("pasta_pdf_assinado:1"): se o texto mudar, ou a automação passar a outra pasta, a pessoa precisa aceitar de novo. Nulo: desligado.
ALTER TABLE automacoes ADD COLUMN aceite_assinados text;
