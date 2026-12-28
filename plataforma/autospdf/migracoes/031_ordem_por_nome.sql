-- A ordem por nome da lista de arquivos, já calculada: sem acento nem maiúscula e com cada número em quinze casas, para "Doc. 2" vir antes de
-- "Doc. 10". É a mesma expressão de servicos._chave_do_nome. COLLATE "C": a mesma ordem em qualquer instalação.
ALTER TABLE documentos ADD COLUMN nome_ordem text COLLATE "C" GENERATED ALWAYS AS (
    regexp_replace(regexp_replace(lower(regexp_replace(normalize(nome, NFD), E'[\u0300-\u036f]', '', 'g')),
                                  '([0-9]+)', '000000000000000\1', 'g'), '0*([0-9]{15})', '\1', 'g')) STORED;
