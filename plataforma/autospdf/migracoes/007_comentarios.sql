-- Colaboração (DOC-07): comentários por documento, opcionalmente presos a uma versão e página, com respostas.
-- O texto fica selado no chaveiro (pode conter dados do cliente); o banco guarda só metadados.
CREATE TABLE comentarios (
    id            uuid PRIMARY KEY,
    documento_id  uuid NOT NULL REFERENCES documentos(id),
    versao_id     uuid REFERENCES versoes(id),
    pagina        integer CHECK (pagina IS NULL OR pagina >= 1),
    resposta_a    uuid REFERENCES comentarios(id),
    autor_id      uuid NOT NULL REFERENCES usuarios(id),
    texto_selado  text NOT NULL,
    criado_em     timestamptz NOT NULL DEFAULT now(),
    resolvido_em  timestamptz,
    resolvido_por uuid REFERENCES usuarios(id),
    excluido_em   timestamptz
);
CREATE INDEX comentarios_documento ON comentarios(documento_id, criado_em) WHERE excluido_em IS NULL;
