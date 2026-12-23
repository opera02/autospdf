-- Cópias entre a plataforma e as nuvens da pessoa (Nextcloud, Google Drive, Microsoft), fora do pedido que as começou (ADR 83).
-- A linha mostra o andamento e serve para cancelar: apagada, a cópia para. O nome do arquivo sai junto com ela.
CREATE TABLE transferencias (
    id            uuid PRIMARY KEY,
    usuario_id    uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    chave_id      uuid,                                  -- a chave de API que pediu; ela só vê as cópias dela
    sentido       text NOT NULL CHECK (sentido IN ('importar', 'enviar')),
    provedor      text NOT NULL,
    nome          text,
    tamanho       bigint,                                -- nulo: o provedor não informou
    feito         bigint NOT NULL DEFAULT 0,
    estado        text NOT NULL DEFAULT 'andando' CHECK (estado IN ('andando', 'concluida', 'falhou')),
    resultado     jsonb,
    erro          jsonb,                                 -- {status, codigo, mensagem}
    criado_em     timestamptz NOT NULL DEFAULT now(),
    atualizado_em timestamptz NOT NULL DEFAULT now()     -- sinal de vida: parado, o servidor que copiava caiu
);
CREATE INDEX transferencias_usuario ON transferencias (usuario_id, estado);

-- Envios em partes que a fila converte em PDF (Office e imagens) e os que vêm do celular.
ALTER TABLE envios ADD COLUMN tipo text NOT NULL DEFAULT 'pdf' CHECK (tipo IN ('pdf', 'office', 'imagens'));
ALTER TABLE envios ADD COLUMN opcoes jsonb NOT NULL DEFAULT '{}';                     -- imagens: o tamanho de cada uma, o ajuste e as cores
ALTER TABLE envios ADD COLUMN trabalho_id uuid REFERENCES trabalhos(id) ON DELETE SET NULL;
ALTER TABLE envios ADD COLUMN celular_id uuid REFERENCES envios_celular(id);          -- a sessão do QR Code que mandou
CREATE INDEX envios_celular_abertos ON envios (celular_id) WHERE celular_id IS NOT NULL;
