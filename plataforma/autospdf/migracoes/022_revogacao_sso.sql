-- Bilhetes SAML pendentes acompanham a geração de autenticação da conta. Revogar todos os acessos avança a geração,
-- portanto até uma cópia de um bilhete antigo deixa de poder criar uma sessão.
ALTER TABLE usuarios ADD COLUMN geracao_autenticacao bigint NOT NULL DEFAULT 0 CHECK (geracao_autenticacao >= 0);
ALTER TABLE bilhetes_sso ADD COLUMN geracao_autenticacao bigint NOT NULL DEFAULT 0 CHECK (geracao_autenticacao >= 0);
CREATE INDEX bilhetes_sso_usuario ON bilhetes_sso(usuario_id);
