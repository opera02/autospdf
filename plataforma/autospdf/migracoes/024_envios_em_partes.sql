-- Envio de arquivos maiores que o limite de um pedido, em partes (ADR 79). Cada parte é um objeto cifrado como os outros: conta
-- na cota da organização, sobrevive a um reinício e serve a qualquer servidor do conjunto. Ao concluir, as partes viram um
-- arquivo só e somem; o que foi abandonado sai na manutenção.
CREATE TABLE envios (
    id            uuid PRIMARY KEY,
    usuario_id    uuid NOT NULL REFERENCES usuarios(id),
    documento_id  uuid REFERENCES documentos(id),        -- nova versão deste documento; nulo = documento novo
    nome          text NOT NULL,
    pasta         text NOT NULL,
    tamanho       bigint NOT NULL,
    parte_bytes   bigint NOT NULL,
    estado        text NOT NULL DEFAULT 'recebendo' CHECK (estado IN ('recebendo', 'montando', 'concluido', 'falhou')),
    montagem_ate  timestamptz,                           -- depois disso, a montagem parou no meio e pode recomeçar
    resultado     jsonb,
    erro_codigo   text,
    erro_mensagem text,
    criado_em     timestamptz NOT NULL DEFAULT now(),
    atualizado_em timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX envios_usuario ON envios (usuario_id, estado);

CREATE TABLE envio_partes (
    envio_id uuid NOT NULL REFERENCES envios(id) ON DELETE CASCADE,
    numero   integer NOT NULL,
    blob_id  uuid NOT NULL REFERENCES blobs(id),
    PRIMARY KEY (envio_id, numero)
);
