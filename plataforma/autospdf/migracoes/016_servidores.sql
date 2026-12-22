-- Vários servidores em conjunto (CLU-02, ADR 60). Cada processo de longa duração (web ou trabalhador) se registra e
-- manda um sinal periódico. As chaves aparecem só pela impressão (HMAC da chave sobre um texto fixo), nunca o material.
CREATE TABLE nos (
    id            uuid PRIMARY KEY,
    servidor      text NOT NULL,                 -- AUTOSPDF_SERVIDOR_NOME (ou o nome da máquina)
    papel         text NOT NULL CHECK (papel IN ('web', 'trabalhador', 'web+trabalhador')),
    versao        text NOT NULL,                 -- versão do AutosPDF / última migração conhecida
    processo      text NOT NULL,                 -- máquina:pid
    linhas        integer NOT NULL DEFAULT 0,    -- linhas de trabalho do processo
    iniciado_em   timestamptz NOT NULL DEFAULT now(),
    visto_em      timestamptz NOT NULL DEFAULT now(),
    encerrado_em  timestamptz,
    primaria      text NOT NULL,
    chaves        jsonb NOT NULL DEFAULT '{}'::jsonb,   -- {kid: impressão}
    armazenamento jsonb NOT NULL DEFAULT '{}'::jsonb,
    problemas     jsonb NOT NULL DEFAULT '[]'::jsonb
);
CREATE INDEX nos_visto_em ON nos (visto_em);

-- Leitura rápida das chaves mestras em uso (varredura por índice, sem percorrer a tabela).
CREATE INDEX blobs_kek_id ON blobs (kek_id);

-- Valores combinados do conjunto. "kek_primaria": a chave mestra que todos os servidores usam para gravar; cada nó a
-- adota no sinal seguinte, se já tiver a chave (a rotação só a define depois que todos os nós vivos a anunciam).
CREATE TABLE conjunto (
    nome        text PRIMARY KEY,
    valor       text NOT NULL,
    alterado_em timestamptz NOT NULL DEFAULT now()
);
