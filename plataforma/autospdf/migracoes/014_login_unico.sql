-- Login único (ADR 58): OpenID Connect e SAML 2.0.

-- Identidade no provedor (emissor + sujeito) ligada a uma conta. O sujeito é o identificador estável do provedor
-- ("sub" no OIDC, NameID no SAML); o e-mail só serve para a primeira ligação.
CREATE TABLE identidades_sso (
    protocolo     text NOT NULL CHECK (protocolo IN ('oidc', 'saml')),
    emissor       text NOT NULL,
    sujeito       text NOT NULL,
    usuario_id    uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    criado_em     timestamptz NOT NULL DEFAULT now(),
    ultimo_acesso timestamptz,
    PRIMARY KEY (protocolo, emissor, sujeito)
);
CREATE INDEX identidades_sso_usuario ON identidades_sso(usuario_id);

-- Login começado e ainda não concluído (uso único, 10 minutos). Guarda só hashes e dados selados pelo chaveiro.
CREATE TABLE fluxos_sso (
    estado_hash    text PRIMARY KEY,   -- OIDC: hash do state; SAML: hash do ID do AuthnRequest
    protocolo      text NOT NULL CHECK (protocolo IN ('oidc', 'saml')),
    navegador_hash text NOT NULL,      -- hash do segredo do cookie autospdf_sso do navegador que começou
    dados_selados  text NOT NULL,      -- OIDC: verificador PKCE e nonce
    expira_em      timestamptz NOT NULL
);
CREATE INDEX fluxos_sso_expira ON fluxos_sso(expira_em);

-- SAML: a resposta chega por um POST de outro site, que não leva o cookie do navegador. A resposta validada vira um
-- bilhete de 1 minuto, trocado pela sessão numa navegação do próprio site, que leva o cookie e prova o navegador.
CREATE TABLE bilhetes_sso (
    bilhete_hash   text PRIMARY KEY,
    navegador_hash text NOT NULL,
    usuario_id     uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    protocolo      text NOT NULL,
    expira_em      timestamptz NOT NULL
);

-- SAML: ID de cada asserção aceita, até ela vencer, para que não seja usada de novo.
CREATE TABLE assercoes_sso (
    id_hash   text PRIMARY KEY,
    expira_em timestamptz NOT NULL
);

-- Como a sessão foi aberta (senha, oidc ou saml).
ALTER TABLE sessoes ADD COLUMN metodo text NOT NULL DEFAULT 'senha';
