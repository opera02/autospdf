-- Certificados digitais do usuário (PKCS#12) para assinatura com o núcleo (cert-sign).
-- O arquivo é guardado como enviado (protegido pela senha dele) e ainda selado com o chaveiro (AES-256-GCM, contexto
-- "certificado:<id>"). A senha nunca é guardada: o usuário a informa a cada assinatura.
CREATE TABLE certificados (
    id               uuid PRIMARY KEY,
    usuario_id       uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    apelido          text NOT NULL CHECK (length(apelido) BETWEEN 1 AND 120),
    titular          text NOT NULL,
    emissor          text NOT NULL,
    numero_serie     text NOT NULL,
    valido_de        timestamptz NOT NULL,
    valido_ate       timestamptz NOT NULL,
    sha256           text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    autoassinado     boolean NOT NULL,
    algoritmo        text NOT NULL,
    p12_selado       text,                       -- NULL depois de removido
    falhas_senha     integer NOT NULL DEFAULT 0,
    bloqueado_ate    timestamptz,
    criado_em        timestamptz NOT NULL DEFAULT now(),
    usado_em         timestamptz,
    removido_em      timestamptz,
    CHECK ((removido_em IS NULL) = (p12_selado IS NOT NULL))
);

-- O mesmo certificado só uma vez por usuário enquanto ativo.
CREATE UNIQUE INDEX certificados_ativos ON certificados (usuario_id, sha256) WHERE removido_em IS NULL;
CREATE INDEX certificados_usuario ON certificados (usuario_id);
