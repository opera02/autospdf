-- Certificados de um token A3 ligado ao servidor (SIG-06, ADR 65).
-- A chave privada nunca sai do token: aqui ficam só os dados públicos do certificado, a organização, o titular e as
-- contas que ele autorizou a assinar em nome dele. O PIN fica no serviço assinador, fora do banco.
CREATE TABLE token_certificados (
    id               uuid PRIMARY KEY,
    organizacao_id   uuid NOT NULL REFERENCES organizacoes(id),
    titular_id       uuid NOT NULL REFERENCES usuarios(id),
    apelido          text NOT NULL CHECK (length(apelido) BETWEEN 1 AND 120),
    titular          text NOT NULL,                -- nome no certificado (CN)
    emissor          text NOT NULL,
    numero_serie     text NOT NULL,
    valido_de        timestamptz NOT NULL,
    valido_ate       timestamptz NOT NULL,
    sha256           text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    algoritmo        text NOT NULL,
    certificado_der  bytea NOT NULL,
    cadeia_der       bytea[] NOT NULL DEFAULT '{}', -- certificados de AC do mesmo token, para ir junto na assinatura
    cadastrado_por   uuid REFERENCES usuarios(id),
    criado_em        timestamptz NOT NULL DEFAULT now(),
    usado_em         timestamptz,
    removido_em      timestamptz
);
-- O mesmo certificado só uma vez na instalação enquanto ativo (o token é um só).
CREATE UNIQUE INDEX token_certificados_ativos ON token_certificados (sha256) WHERE removido_em IS NULL;
CREATE INDEX token_certificados_titular ON token_certificados (titular_id);

CREATE TABLE token_autorizacoes (
    id              uuid PRIMARY KEY,
    certificado_id  uuid NOT NULL REFERENCES token_certificados(id) ON DELETE CASCADE,
    usuario_id      uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    concedido_por   uuid REFERENCES usuarios(id),
    concedido_em    timestamptz NOT NULL DEFAULT now(),
    revogado_por    uuid REFERENCES usuarios(id),
    revogado_em     timestamptz
);
CREATE UNIQUE INDEX token_autorizacoes_ativas ON token_autorizacoes (certificado_id, usuario_id) WHERE revogado_em IS NULL;
CREATE INDEX token_autorizacoes_usuario ON token_autorizacoes (usuario_id) WHERE revogado_em IS NULL;

-- Segunda barreira (ADR 62): titular e autorizados sempre da organização do certificado, mesmo que o código erre.
CREATE FUNCTION autospdf_token_certificado_organizacao() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT organizacao_id FROM usuarios WHERE id = NEW.titular_id) IS DISTINCT FROM NEW.organizacao_id THEN
        RAISE EXCEPTION 'organizacao_divergente: titular do token de outra organização' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.organizacao_id IS DISTINCT FROM OLD.organizacao_id THEN
        RAISE EXCEPTION 'organizacao_fixa: a organização de um certificado do token não muda' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER token_certificados_organizacao BEFORE INSERT OR UPDATE ON token_certificados
    FOR EACH ROW EXECUTE FUNCTION autospdf_token_certificado_organizacao();

CREATE FUNCTION autospdf_token_autorizacao_organizacao() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT organizacao_id FROM usuarios WHERE id = NEW.usuario_id)
       IS DISTINCT FROM (SELECT organizacao_id FROM token_certificados WHERE id = NEW.certificado_id) THEN
        RAISE EXCEPTION 'organizacao_divergente: autorização do token para conta de outra organização' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER token_autorizacoes_organizacao BEFORE INSERT OR UPDATE ON token_autorizacoes
    FOR EACH ROW EXECUTE FUNCTION autospdf_token_autorizacao_organizacao();
