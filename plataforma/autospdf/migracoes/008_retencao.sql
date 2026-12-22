-- Retenção da auditoria (REG-03).
-- A trilha continua somente inserção. A única exceção é a poda da retenção, feita pela própria plataforma dentro de
-- uma transação que liga a marca autospdf.poda_auditoria. Ela só remove o começo da trilha que já saiu inteiro
-- numa exportação concluída e grava uma âncora com o hash do último registro removido, para que a cadeia de
-- hashes continue verificável a partir dali.

CREATE TABLE auditoria_exportacoes (
    id           bigserial PRIMARY KEY,
    de_id        bigint NOT NULL,         -- exclusivo: a exportação começou depois deste registro
    ate_id       bigint NOT NULL,         -- inclusivo: último registro enviado
    hash_ate     text NOT NULL,
    por          uuid REFERENCES usuarios(id),
    concluida_em timestamptz NOT NULL DEFAULT now(),
    CHECK (ate_id > de_id)
);

CREATE TABLE auditoria_ancoras (
    id        bigserial PRIMARY KEY,
    ate_id    bigint NOT NULL,            -- último registro removido
    hash      text NOT NULL,              -- hash desse registro: o hash_anterior do primeiro que ficou
    removidos bigint NOT NULL,
    em        timestamptz NOT NULL DEFAULT now()
);

CREATE FUNCTION somente_insercao() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% é somente inserção', TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER auditoria_exportacoes_imutavel
    BEFORE UPDATE OR DELETE OR TRUNCATE ON auditoria_exportacoes
    FOR EACH STATEMENT EXECUTE FUNCTION somente_insercao();

CREATE TRIGGER auditoria_ancoras_imutavel
    BEFORE UPDATE OR DELETE OR TRUNCATE ON auditoria_ancoras
    FOR EACH STATEMENT EXECUTE FUNCTION somente_insercao();

CREATE OR REPLACE FUNCTION auditoria_somente_insercao() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' AND coalesce(current_setting('autospdf.poda_auditoria', true), '') = 'sim' THEN
        RETURN NULL;
    END IF;
    RAISE EXCEPTION 'auditoria é somente inserção';
END;
$$ LANGUAGE plpgsql;
