-- DOC-09: papel de quem recebe um compartilhamento (ADR 52).
--   leitor        lê e baixa todas as versões;
--   comentarista  também comenta (era o comportamento de todo compartilhamento até aqui, por isso é o padrão);
--   editor        também cria versões novas (nunca sobrescreve: as anteriores ficam). Compartilhar, renomear,
--                 mover e excluir continuam só do dono.
-- Link externo é sempre leitor. A coluna antiga `permissao` (sempre 'ler') fica sem uso.
ALTER TABLE compartilhamentos ADD COLUMN papel text NOT NULL DEFAULT 'comentarista'
    CHECK (papel IN ('leitor', 'comentarista', 'editor'));
UPDATE compartilhamentos SET papel = 'leitor' WHERE tipo = 'link';
ALTER TABLE compartilhamentos ADD CONSTRAINT compartilhamentos_link_leitor CHECK (tipo <> 'link' OR papel = 'leitor');
