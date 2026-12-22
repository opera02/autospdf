-- Residência dos dados por organização (ARM-05, ADR 63).
-- Cada organização escolhe um destino nomeado para os objetos novos ('padrao' = AUTOSPDF_ARMAZENAMENTO; os outros vêm de
-- AUTOSPDF_DESTINOS_ARQUIVO: disco ou S3 com região, balde e prefixo). Cada objeto guarda o destino onde está, para ser
-- lido de lá mesmo depois que a organização mudar de destino e até `autospdf mover-organizacao` levá-lo.
ALTER TABLE organizacoes ADD COLUMN destino text NOT NULL DEFAULT 'padrao' CHECK (destino ~ '^[a-z0-9][a-z0-9_-]{0,39}$');
ALTER TABLE blobs ADD COLUMN destino text NOT NULL DEFAULT 'padrao' CHECK (destino ~ '^[a-z0-9][a-z0-9_-]{0,39}$');
-- leitura rápida dos destinos em uso e da amostra de cada um (só os que não são o padrão)
CREATE INDEX blobs_destino ON blobs (destino, id) WHERE destino <> 'padrao';
