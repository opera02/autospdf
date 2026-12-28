-- Assinatura feita no celular (ADR 54 e 25): a sessão do QR Code passa a ter uma finalidade, e a de assinatura só recebe
-- uma imagem. A imagem fica cifrada e só enquanto está em trânsito: sai quando o computador a busca e quando a sessão é
-- encerrada, expira ou a conta perde o acesso. A tabela fica fora da cópia de segurança.
ALTER TABLE envios_celular ADD COLUMN finalidade text NOT NULL DEFAULT 'arquivos' CHECK (finalidade IN ('arquivos', 'assinatura'));

CREATE TABLE assinaturas_do_celular (
    envio_id    uuid PRIMARY KEY REFERENCES envios_celular(id) ON DELETE CASCADE,
    imagem      text NOT NULL,
    recebida_em timestamptz NOT NULL DEFAULT now()
);
