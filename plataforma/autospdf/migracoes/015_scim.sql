-- Provisionamento de contas e equipes por SCIM 2.0 (SSO-03, ADR 58).
-- O token é mostrado uma única vez; o banco guarda o prefixo (para achar a linha) e o hash do segredo.
CREATE TABLE tokens_scim (
    id           uuid PRIMARY KEY,
    descricao    text NOT NULL,
    prefixo      text NOT NULL UNIQUE,
    segredo_hash text NOT NULL,
    criado_por   uuid REFERENCES usuarios(id) ON DELETE SET NULL,
    criado_em    timestamptz NOT NULL DEFAULT now(),
    ultimo_uso   timestamptz,
    revogado_em  timestamptz
);

-- externalId e partes do nome vindos do provedor; "excluído pelo SCIM" some das consultas SCIM (RFC 7644, 3.6),
-- mas a conta e o que ela fez continuam no banco (desativada).
ALTER TABLE usuarios ADD COLUMN scim_id_externo text;
ALTER TABLE usuarios ADD COLUMN scim_nome jsonb;
ALTER TABLE usuarios ADD COLUMN scim_excluido_em timestamptz;
CREATE INDEX usuarios_scim_id_externo ON usuarios (scim_id_externo) WHERE scim_id_externo IS NOT NULL;

ALTER TABLE equipes ADD COLUMN scim_id_externo text;
ALTER TABLE equipes ADD COLUMN scim_excluido_em timestamptz;
