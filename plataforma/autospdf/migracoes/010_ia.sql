-- Etapa 3: propostas de ações do assistente de IA (ADR 47).
-- Transitórias: presas à pessoa e à versão, uso único, 30 minutos. Os passos ficam selados pelo chaveiro (contexto
-- "ia:proposta:<id>"). Nada da conversa é guardado. A tabela fica fora do backup.

CREATE TABLE ia_propostas (
    id            uuid PRIMARY KEY,
    usuario_id    uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    versao_id     uuid NOT NULL REFERENCES versoes(id) ON DELETE CASCADE,
    passos_selado text NOT NULL,
    criado_em     timestamptz NOT NULL DEFAULT now(),
    expira_em     timestamptz NOT NULL,
    usada_em      timestamptz,
    trabalho_id   uuid
);
CREATE INDEX ia_propostas_usuario ON ia_propostas (usuario_id, criado_em);
