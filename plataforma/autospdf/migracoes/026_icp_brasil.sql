-- Conferência ICP-Brasil (ADR 84): raízes de confiança desta instalação, autoridades intermediárias, listas de revogados (LCR)
-- e a proposta de atualização das raízes que espera a confirmação de quem administra. São dados públicos: nada aqui é de documento.
CREATE TABLE icp_raizes (
    id         uuid PRIMARY KEY,
    sha256     text NOT NULL UNIQUE,
    der        bytea NOT NULL,
    nome       text NOT NULL,
    cadeia     text NOT NULL CHECK (cadeia IN ('icp', 'govbr')),
    situacao   text NOT NULL CHECK (situacao IN ('confiavel', 'revogada', 'retirada')),
    motivo     text NOT NULL DEFAULT '',
    valida_de  timestamptz NOT NULL,
    valida_ate timestamptz NOT NULL,
    aceita_por uuid REFERENCES usuarios(id),
    aceita_em  timestamptz NOT NULL DEFAULT now()
);

-- Não têm confiança própria: só ajudam a montar o caminho até uma raiz.
CREATE TABLE icp_autoridades (
    sha256      text PRIMARY KEY,
    der         bytea NOT NULL,
    nome        text NOT NULL,
    valida_ate  timestamptz NOT NULL,
    guardada_em timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE icp_lcrs (
    id           uuid PRIMARY KEY,
    sha256       text NOT NULL UNIQUE,
    emissor      text NOT NULL,                  -- SHA-256 do nome de quem emitiu, como está no certificado
    emissor_nome text NOT NULL,
    der          bytea NOT NULL,
    emitida_em   timestamptz NOT NULL,
    vence_em     timestamptz NOT NULL,
    origem       text NOT NULL CHECK (origem IN ('internet', 'arquivo')),
    url          text NOT NULL DEFAULT '',
    guardada_em  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX icp_lcrs_emissor ON icp_lcrs (emissor, emitida_em DESC);

CREATE TABLE icp_propostas (
    id           uuid PRIMARY KEY,
    cadeia       text NOT NULL CHECK (cadeia IN ('icp', 'govbr')),
    origem       text NOT NULL CHECK (origem IN ('internet', 'arquivo')),
    sha512       text NOT NULL,
    pacote       bytea,                          -- apagado quando a proposta é decidida
    resumo       jsonb NOT NULL,
    estado       text NOT NULL DEFAULT 'aberta' CHECK (estado IN ('aberta', 'aceita', 'recusada', 'substituida')),
    criada_por   uuid REFERENCES usuarios(id),
    criada_em    timestamptz NOT NULL DEFAULT now(),
    decidida_por uuid REFERENCES usuarios(id),
    decidida_em  timestamptz
);
CREATE UNIQUE INDEX icp_propostas_aberta ON icp_propostas ((true)) WHERE estado = 'aberta';
