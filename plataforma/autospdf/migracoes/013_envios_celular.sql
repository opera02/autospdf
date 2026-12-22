-- INT-04: enviar fotos e PDFs pelo celular lendo um QR Code (ADR 54).
-- O QR leva um token de uso curto (guardado só como hash). Ele só deixa enviar arquivos para uma pasta da conta de quem
-- o criou: não lê, não lista e não altera nada. Expira sozinho e pode ser encerrado antes.
CREATE TABLE envios_celular (
    id           uuid PRIMARY KEY,
    usuario_id   uuid NOT NULL REFERENCES usuarios(id),
    token_hash   text NOT NULL UNIQUE,
    pasta        text NOT NULL,
    criado_em    timestamptz NOT NULL DEFAULT now(),
    expira_em    timestamptz NOT NULL,
    encerrado_em timestamptz,
    envios       integer NOT NULL DEFAULT 0,
    bytes        bigint NOT NULL DEFAULT 0
);
CREATE INDEX envios_celular_usuario ON envios_celular (usuario_id, criado_em);

CREATE TABLE envio_celular_documentos (
    envio_id     uuid NOT NULL REFERENCES envios_celular(id) ON DELETE CASCADE,
    documento_id uuid NOT NULL REFERENCES documentos(id),
    imagens      integer NOT NULL DEFAULT 0,
    criado_em    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (envio_id, documento_id)
);
