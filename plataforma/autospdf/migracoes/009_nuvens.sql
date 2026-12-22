-- Etapa 2: conexões de cada usuário com o Google Drive e o Microsoft (OneDrive e SharePoint).

CREATE TABLE conexoes_nuvem (
    usuario_id        uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    provedor          text NOT NULL CHECK (provedor IN ('google', 'microsoft')),
    conta             text,                     -- e-mail da conta no provedor, mostrado à própria pessoa
    escopos           text NOT NULL,            -- escopos concedidos, separados por espaço
    refresh_selado    text NOT NULL,            -- AES-GCM pelo chaveiro; contexto "nuvem:<provedor>:<usuario_id>:refresh"
    acesso_selado     text,                     -- idem, ":acesso"
    acesso_expira_em  timestamptz,
    criado_em         timestamptz NOT NULL DEFAULT now(),
    renovado_em       timestamptz,
    invalida_em       timestamptz,              -- o provedor recusou a renovação: é preciso conectar de novo
    PRIMARY KEY (usuario_id, provedor)
);

-- Fluxos de autorização em andamento: uso único, 10 minutos; só hashes e o verificador PKCE selado.
CREATE TABLE autorizacoes_nuvem (
    estado_hash        text PRIMARY KEY,
    usuario_id         uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    provedor           text NOT NULL,
    navegador_hash     text NOT NULL,
    verificador_selado text NOT NULL,
    expira_em          timestamptz NOT NULL
);
CREATE INDEX autorizacoes_nuvem_usuario ON autorizacoes_nuvem (usuario_id, provedor);

ALTER TABLE versoes DROP CONSTRAINT IF EXISTS versoes_origem_check;
ALTER TABLE versoes ADD CONSTRAINT versoes_origem_check CHECK (origem IN ('envio', 'operacao', 'nextcloud', 'google', 'microsoft'));
