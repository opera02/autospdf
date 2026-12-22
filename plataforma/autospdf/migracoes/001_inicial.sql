-- AutosPDF — esquema inicial (etapa 1).
-- Banco próprio da plataforma; não reutiliza nenhuma tabela do Stirling-PDF.

CREATE TABLE usuarios (
    id            uuid PRIMARY KEY,
    email         text NOT NULL UNIQUE,
    nome          text NOT NULL,
    senha_hash    text,                       -- nulo para contas só SSO (etapa 4)
    papel         text NOT NULL CHECK (papel IN ('admin', 'usuario')),
    ativo         boolean NOT NULL DEFAULT true,
    preferencias  jsonb NOT NULL DEFAULT '{}'::jsonb,
    falhas_login  integer NOT NULL DEFAULT 0,
    bloqueado_ate timestamptz,
    criado_em     timestamptz NOT NULL DEFAULT now(),
    atualizado_em timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE equipes (
    id        uuid PRIMARY KEY,
    nome      text NOT NULL UNIQUE,
    criado_em timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE membros_equipe (
    equipe_id  uuid NOT NULL REFERENCES equipes(id) ON DELETE CASCADE,
    usuario_id uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    papel      text NOT NULL DEFAULT 'membro' CHECK (papel IN ('membro', 'gestor')),
    PRIMARY KEY (equipe_id, usuario_id)
);

CREATE TABLE sessoes (
    id         uuid PRIMARY KEY,
    usuario_id uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE,
    criado_em  timestamptz NOT NULL DEFAULT now(),
    expira_em  timestamptz NOT NULL,
    revogada_em timestamptz
);
CREATE INDEX sessoes_usuario ON sessoes(usuario_id);

CREATE TABLE chaves_api (
    id          uuid PRIMARY KEY,
    usuario_id  uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    nome        text NOT NULL,
    prefixo     text NOT NULL UNIQUE,
    segredo_hash text NOT NULL,
    escopos     text[] NOT NULL,
    criada_em   timestamptz NOT NULL DEFAULT now(),
    expira_em   timestamptz,
    revogada_em timestamptz,
    ultimo_uso  timestamptz
);

-- Objetos cifrados (envelope: DEK por objeto, cifrada pela chave mestra identificada por kek_id).
CREATE TABLE blobs (
    id          uuid PRIMARY KEY,
    kek_id      text NOT NULL,
    dek_cifrada bytea NOT NULL,
    tamanho     bigint NOT NULL,
    sha256      text NOT NULL,                 -- do conteúdo em claro
    criado_em   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE documentos (
    id          uuid PRIMARY KEY,
    dono_id     uuid NOT NULL REFERENCES usuarios(id),
    pasta       text NOT NULL DEFAULT '/',
    nome        text NOT NULL,
    criado_em   timestamptz NOT NULL DEFAULT now(),
    excluido_em timestamptz
);
CREATE INDEX documentos_dono ON documentos(dono_id) WHERE excluido_em IS NULL;

CREATE TABLE versoes (
    id           uuid PRIMARY KEY,
    documento_id uuid NOT NULL REFERENCES documentos(id),
    numero       integer NOT NULL,
    blob_id      uuid NOT NULL REFERENCES blobs(id),
    sha256       text NOT NULL,
    tamanho      bigint NOT NULL,
    paginas      integer,
    assinado     boolean NOT NULL DEFAULT false,   -- indício de assinatura digital (heurística)
    origem       text NOT NULL CHECK (origem IN ('envio', 'operacao')),
    trabalho_id  uuid,
    criado_por   uuid NOT NULL REFERENCES usuarios(id),
    criado_em    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (documento_id, numero)
);

-- Linhagem: de quais versões uma versão derivada foi produzida, e em que posição.
CREATE TABLE derivacoes (
    versao_id        uuid NOT NULL REFERENCES versoes(id),
    origem_versao_id uuid NOT NULL REFERENCES versoes(id),
    posicao          integer NOT NULL,
    PRIMARY KEY (versao_id, posicao)
);

CREATE TABLE compartilhamentos (
    id             uuid PRIMARY KEY,
    documento_id   uuid NOT NULL REFERENCES documentos(id),
    tipo           text NOT NULL CHECK (tipo IN ('usuario', 'equipe', 'link')),
    alvo_usuario_id uuid REFERENCES usuarios(id),
    alvo_equipe_id  uuid REFERENCES equipes(id),
    link_hash      text UNIQUE,
    senha_hash     text,
    versao_id      uuid REFERENCES versoes(id),    -- link fixa a versão liberada
    permissao      text NOT NULL DEFAULT 'ler' CHECK (permissao IN ('ler')),
    expira_em      timestamptz,
    revogado_em    timestamptz,
    criado_por     uuid NOT NULL REFERENCES usuarios(id),
    criado_em      timestamptz NOT NULL DEFAULT now(),
    CHECK ((tipo = 'usuario') = (alvo_usuario_id IS NOT NULL)),
    CHECK ((tipo = 'equipe') = (alvo_equipe_id IS NOT NULL)),
    CHECK ((tipo = 'link') = (link_hash IS NOT NULL))
);
CREATE INDEX compart_doc ON compartilhamentos(documento_id) WHERE revogado_em IS NULL;

-- Resultado da verificação de tarjas, vinculado ao conteúdo exato (sha256) de uma versão.
-- Nunca guarda o texto coberto (covered_text) nem caminhos de arquivo.
CREATE TABLE verificacoes_tarja (
    id          uuid PRIMARY KEY,
    versao_id   uuid NOT NULL REFERENCES versoes(id),
    sha256      text NOT NULL,
    estado      text NOT NULL CHECK (estado IN ('sem_indicios', 'indicios', 'inconclusiva')),
    achados     jsonb NOT NULL DEFAULT '[]'::jsonb,
    motivo      text,
    ferramenta  text NOT NULL,
    trabalho_id uuid,
    criado_por  uuid NOT NULL REFERENCES usuarios(id),
    criado_em   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX verif_versao ON verificacoes_tarja(versao_id, criado_em DESC);

-- Fila durável de trabalhos (manual, API, automação e MCP usam a mesma fila).
CREATE TABLE trabalhos (
    id             uuid PRIMARY KEY,
    operacao       text NOT NULL,
    parametros     jsonb NOT NULL DEFAULT '{}'::jsonb,
    entradas       uuid[] NOT NULL,              -- versões de entrada, em ordem
    solicitante_id uuid NOT NULL REFERENCES usuarios(id),
    canal          text NOT NULL,                -- web | api | mcp | automacao
    estado         text NOT NULL CHECK (estado IN ('pendente', 'executando', 'concluido', 'falhou', 'cancelado')),
    tentativas     integer NOT NULL DEFAULT 0,
    max_tentativas integer NOT NULL DEFAULT 2,
    executor       text,
    lease_ate      timestamptz,
    resultado      jsonb,
    erro_codigo    text,
    erro_mensagem  text,
    chave_idempotencia text,
    criado_em      timestamptz NOT NULL DEFAULT now(),
    iniciado_em    timestamptz,
    concluido_em   timestamptz,
    UNIQUE (solicitante_id, chave_idempotencia)
);
CREATE INDEX trabalhos_fila ON trabalhos(criado_em) WHERE estado IN ('pendente', 'executando');

CREATE TABLE configuracoes (
    chave         text PRIMARY KEY,
    valor         jsonb NOT NULL,
    atualizado_por uuid REFERENCES usuarios(id),
    atualizado_em timestamptz NOT NULL DEFAULT now()
);

-- Auditoria: somente inserção, com encadeamento de hashes para detectar alteração.
CREATE TABLE auditoria (
    id            bigserial PRIMARY KEY,
    em            timestamptz NOT NULL DEFAULT now(),
    ator_tipo     text NOT NULL,      -- usuario | chave_api | sistema | anonimo
    ator_id       uuid,
    canal         text NOT NULL,
    acao          text NOT NULL,
    objeto_tipo   text,
    objeto_id     text,               -- ID opaco; nunca nomes de arquivos ou textos
    resultado     text NOT NULL,      -- sucesso | negado | falha
    detalhe       jsonb NOT NULL DEFAULT '{}'::jsonb,
    hash_anterior text NOT NULL,
    hash          text NOT NULL
);

CREATE FUNCTION auditoria_somente_insercao() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'auditoria é somente inserção';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER auditoria_imutavel
    BEFORE UPDATE OR DELETE OR TRUNCATE ON auditoria
    FOR EACH STATEMENT EXECUTE FUNCTION auditoria_somente_insercao();
