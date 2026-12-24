-- Notificações por e-mail (ADR 89). A fila guarda só o tipo do aviso e quem recebe: nada de arquivo, pasta, cliente ou endereço.
CREATE TABLE notificacoes (
    id          bigserial PRIMARY KEY,
    usuario_id  uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    tipo        text NOT NULL,
    chave       text UNIQUE,                         -- avisos que não podem se repetir (certificado que vence, prazo de assinatura)
    estado      text NOT NULL DEFAULT 'pendente' CHECK (estado IN ('pendente', 'enviado', 'descartado', 'falhou')),
    criado_em   timestamptz NOT NULL DEFAULT now(),
    enviar_apos timestamptz NOT NULL DEFAULT now(),
    tentativas  integer NOT NULL DEFAULT 0,
    tentado_em  timestamptz,
    enviado_em  timestamptz,
    erro        text                                 -- código curto da última falha, sem o texto do servidor de e-mail
);
CREATE INDEX notificacoes_pendentes ON notificacoes (enviar_apos) WHERE estado = 'pendente';
CREATE INDEX notificacoes_pessoa ON notificacoes (usuario_id, enviado_em);

-- De onde veio o trabalho: pedido por alguém, automação de pasta monitorada ou política da instalação. Decide quem é avisado.
ALTER TABLE trabalhos ADD COLUMN origem text NOT NULL DEFAULT 'pessoa' CHECK (origem IN ('pessoa', 'pasta', 'politica'));
