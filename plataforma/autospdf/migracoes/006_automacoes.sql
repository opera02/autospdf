-- Automações (AUT-01/AUT-02) e lotes (PRO-02).
-- Uma automação é uma sequência de operações de PDF salva pelo usuário; parâmetros sigilosos dos passos (termos de
-- tarja, senhas) ficam selados no chaveiro. Opcionalmente monitora uma pasta lógica do próprio dono.
CREATE TABLE automacoes (
    id               uuid PRIMARY KEY,
    dono_id          uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    nome             text NOT NULL CHECK (char_length(nome) BETWEEN 1 AND 120),
    passos           jsonb NOT NULL CHECK (jsonb_typeof(passos) = 'array'),
    pasta_monitorada text CHECK (pasta_monitorada IS NULL OR pasta_monitorada LIKE '/%'),
    destino          text NOT NULL DEFAULT 'nova_versao' CHECK (destino IN ('nova_versao', 'novo_documento')),
    ativa            boolean NOT NULL DEFAULT true,
    execucoes        integer NOT NULL DEFAULT 0,
    criado_em        timestamptz NOT NULL DEFAULT now(),
    atualizado_em    timestamptz NOT NULL DEFAULT now(),
    removido_em      timestamptz
);
CREATE INDEX automacoes_dono ON automacoes(dono_id) WHERE removido_em IS NULL;
CREATE UNIQUE INDEX automacoes_pasta_unica ON automacoes(dono_id, pasta_monitorada)
    WHERE removido_em IS NULL AND pasta_monitorada IS NOT NULL;

ALTER TABLE trabalhos ADD COLUMN lote_id uuid;
CREATE INDEX trabalhos_lote ON trabalhos(lote_id) WHERE lote_id IS NOT NULL;
