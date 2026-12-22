-- Etapa 1: conexão de cada usuário com o Nextcloud do escritório e novas origens de versão.

CREATE TABLE conexoes_nextcloud (
    usuario_id        uuid PRIMARY KEY REFERENCES usuarios(id) ON DELETE CASCADE,
    login             text NOT NULL,
    senha_app_selada  text NOT NULL,             -- AES-GCM pelo chaveiro; contexto "nextcloud:<usuario_id>"
    criado_em         timestamptz NOT NULL DEFAULT now(),
    verificado_em     timestamptz
);

ALTER TABLE versoes DROP CONSTRAINT IF EXISTS versoes_origem_check;
ALTER TABLE versoes ADD CONSTRAINT versoes_origem_check CHECK (origem IN ('envio', 'operacao', 'nextcloud'));
