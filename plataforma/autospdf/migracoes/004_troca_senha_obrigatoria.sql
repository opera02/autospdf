-- Senha definida por outra pessoa (administrador) é provisória: o usuário precisa trocá-la antes de usar a plataforma.
ALTER TABLE usuarios ADD COLUMN deve_trocar_senha boolean NOT NULL DEFAULT false;
