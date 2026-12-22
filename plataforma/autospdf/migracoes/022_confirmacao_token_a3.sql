-- Titular do certificado do token A3 confirmado (ADR 74).
-- O cadastro feito pela administração é só uma proposta: vale depois que o titular confirma, com o login dele. Quando ele é
-- a própria pessoa que propôs, ou quando o certificado já foi de outra conta, quem confirma é o operador do servidor
-- (autospdf confirmar-token). Os cadastros que já existiam voltam a ficar pendentes: não há como saber se o titular concordou.
ALTER TABLE token_certificados ADD COLUMN exige_operador boolean NOT NULL DEFAULT false;
ALTER TABLE token_certificados ADD COLUMN confirmado_em timestamptz;
ALTER TABLE token_certificados ADD COLUMN confirmado_por uuid REFERENCES usuarios(id);
ALTER TABLE token_certificados ADD COLUMN confirmado_via text;

UPDATE token_certificados t SET exige_operador = true
 WHERE cadastrado_por IS NULL OR cadastrado_por = titular_id
    OR EXISTS (SELECT 1 FROM token_certificados o WHERE o.sha256 = t.sha256 AND o.titular_id <> t.titular_id AND o.usado_em IS NOT NULL);

-- Segunda barreira, mesmo que o código erre.
ALTER TABLE token_certificados ADD CONSTRAINT token_certificados_confirmacao CHECK (
    CASE COALESCE(confirmado_via, '')
        WHEN ''         THEN confirmado_em IS NULL AND confirmado_por IS NULL
        WHEN 'operador' THEN confirmado_em IS NOT NULL AND confirmado_por IS NULL
        WHEN 'titular'  THEN confirmado_em IS NOT NULL AND NOT exige_operador
                             AND confirmado_por IS NOT NULL AND confirmado_por = titular_id
                             AND cadastrado_por IS NOT NULL AND cadastrado_por <> titular_id
        ELSE false
    END);
CREATE INDEX token_certificados_historico ON token_certificados (sha256);
