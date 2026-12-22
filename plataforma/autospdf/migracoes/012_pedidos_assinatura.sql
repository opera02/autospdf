-- SIG-04: pedir assinatura a várias pessoas e acompanhar (ADR 53).
-- Uma pessoa por vez, na ordem escolhida pelo dono: cada assinatura é uma versão nova (incremental, conferida) que
-- vira a base da seguinte. A mensagem e o motivo de recusa ficam selados pelo chaveiro.
CREATE TABLE pedidos_assinatura (
    id                uuid PRIMARY KEY,
    documento_id      uuid NOT NULL REFERENCES documentos(id),
    versao_inicial_id uuid NOT NULL REFERENCES versoes(id),
    versao_atual_id   uuid NOT NULL REFERENCES versoes(id),
    criado_por        uuid NOT NULL REFERENCES usuarios(id),
    mensagem_selada   text,
    prazo             timestamptz,
    estado            text NOT NULL DEFAULT 'aberto' CHECK (estado IN ('aberto', 'concluido', 'recusado', 'cancelado')),
    criado_em         timestamptz NOT NULL DEFAULT now(),
    encerrado_em      timestamptz
);
CREATE INDEX pedidos_assinatura_doc ON pedidos_assinatura (documento_id);
CREATE INDEX pedidos_assinatura_criador ON pedidos_assinatura (criado_por, criado_em);

CREATE TABLE pedido_signatarios (
    pedido_id     uuid NOT NULL REFERENCES pedidos_assinatura(id) ON DELETE CASCADE,
    ordem         integer NOT NULL CHECK (ordem >= 1),
    usuario_id    uuid NOT NULL REFERENCES usuarios(id),
    estado        text NOT NULL CHECK (estado IN ('aguardando', 'pendente', 'assinado', 'recusado')),
    versao_id     uuid REFERENCES versoes(id),
    trabalho_id   uuid,
    recusa_selada text,
    atualizado_em timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (pedido_id, ordem),
    UNIQUE (pedido_id, usuario_id)
);
CREATE INDEX pedido_signatarios_usuario ON pedido_signatarios (usuario_id, estado);
