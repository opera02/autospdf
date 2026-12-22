-- Correções da auditoria de segurança (ADR 66).

-- O trabalho guarda a credencial que o pediu: roda só com os escopos dela e para de valer se a chave for revogada.
-- Trabalhos antigos (escopos nulos) continuam com os da conta.
ALTER TABLE trabalhos ADD COLUMN escopos text[];
ALTER TABLE trabalhos ADD COLUMN chave_id uuid REFERENCES chaves_api(id) ON DELETE SET NULL;
-- Pausa antes de tentar de novo, quando o verificador (PdfCraft) está ocupado com outro trabalho.
ALTER TABLE trabalhos ADD COLUMN esperar_ate timestamptz;
CREATE INDEX trabalhos_abertos_por_pessoa ON trabalhos (solicitante_id) WHERE estado IN ('pendente', 'executando');

-- O envio pelo celular aberto com uma chave de API termina junto com ela.
ALTER TABLE envios_celular ADD COLUMN chave_id uuid REFERENCES chaves_api(id) ON DELETE CASCADE;

-- Falhas de senha por conta e origem: quem erra de um endereço não tranca a conta para a dona dela.
-- A origem é guardada só como hash (com o id da conta), e as linhas antigas são apagadas.
CREATE TABLE falhas_senha (
    usuario_id     uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    origem         text NOT NULL,
    falhas         integer NOT NULL DEFAULT 0,
    desde          timestamptz NOT NULL DEFAULT now(),
    bloqueado_ate  timestamptz,
    PRIMARY KEY (usuario_id, origem)
);

-- Conta desativada pela administração: o provedor de identidade (SCIM) não a reativa. As que já estavam desativadas
-- entram na regra, porque não há como saber quem desativou; a administração reativa quando quiser.
ALTER TABLE usuarios ADD COLUMN desativado_admin_em timestamptz;
UPDATE usuarios SET desativado_admin_em = now() WHERE NOT ativo;
