-- Organizações (inquilinos) acima das equipes (CLU-03, ADR 62).
-- Cada conta, equipe, documento, objeto cifrado e token SCIM pertence a uma organização, que não muda depois de criada.
-- A instalação começa com a "organização principal": tudo o que já existia fica nela, e a administração dela é a
-- administração da instalação (políticas, servidores, métricas, auditoria completa e as outras organizações).
-- A plataforma confere a organização em cada objeto e ação; os gatilhos abaixo são a segunda barreira: mesmo um erro
-- no código não consegue compartilhar, pôr numa equipe, pedir assinatura ou guardar versão entre organizações.

CREATE TABLE organizacoes (
    id         uuid PRIMARY KEY,
    nome       text NOT NULL CHECK (length(nome) BETWEEN 1 AND 120),
    principal  boolean NOT NULL DEFAULT false,
    cota_bytes bigint CHECK (cota_bytes IS NULL OR cota_bytes > 0),   -- nulo: sem cota
    criado_em  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX organizacoes_nome ON organizacoes (lower(nome));
CREATE UNIQUE INDEX organizacoes_uma_principal ON organizacoes (principal) WHERE principal;

INSERT INTO organizacoes (id, nome, principal) VALUES (gen_random_uuid(), 'Organização principal', true);

CREATE FUNCTION autospdf_organizacao_principal() RETURNS uuid LANGUAGE sql STABLE AS
$$ SELECT id FROM organizacoes WHERE principal $$;

-- Contas, equipes e tokens SCIM: o padrão é a organização principal (login único e conta inicial entram nela).
ALTER TABLE usuarios ADD COLUMN organizacao_id uuid REFERENCES organizacoes(id);
UPDATE usuarios SET organizacao_id = autospdf_organizacao_principal();
ALTER TABLE usuarios ALTER COLUMN organizacao_id SET NOT NULL,
                     ALTER COLUMN organizacao_id SET DEFAULT autospdf_organizacao_principal();
CREATE INDEX usuarios_organizacao ON usuarios (organizacao_id);

ALTER TABLE equipes ADD COLUMN organizacao_id uuid REFERENCES organizacoes(id);
UPDATE equipes SET organizacao_id = autospdf_organizacao_principal();
ALTER TABLE equipes ALTER COLUMN organizacao_id SET NOT NULL,
                    ALTER COLUMN organizacao_id SET DEFAULT autospdf_organizacao_principal();
ALTER TABLE equipes DROP CONSTRAINT equipes_nome_key;              -- o nome da equipe passa a ser único por organização
CREATE UNIQUE INDEX equipes_nome_organizacao ON equipes (organizacao_id, nome);

ALTER TABLE tokens_scim ADD COLUMN organizacao_id uuid REFERENCES organizacoes(id);
UPDATE tokens_scim SET organizacao_id = autospdf_organizacao_principal();
ALTER TABLE tokens_scim ALTER COLUMN organizacao_id SET NOT NULL,
                        ALTER COLUMN organizacao_id SET DEFAULT autospdf_organizacao_principal();

-- Documentos: a organização é a do dono (preenchida pelo gatilho).
ALTER TABLE documentos ADD COLUMN organizacao_id uuid REFERENCES organizacoes(id);
UPDATE documentos d SET organizacao_id = u.organizacao_id FROM usuarios u WHERE u.id = d.dono_id;
ALTER TABLE documentos ALTER COLUMN organizacao_id SET NOT NULL;
CREATE INDEX documentos_organizacao ON documentos (organizacao_id);

-- Objetos cifrados: organização (para a cota e a chave), se a chave de dados está embrulhada pela chave da organização
-- (derivada da chave mestra; os objetos anteriores continuam com a chave mestra até a próxima recifragem) e o prefixo
-- do objeto dentro do destino ('' = layout de sempre; outras organizações usam organizacoes/<id>/).
ALTER TABLE blobs ADD COLUMN organizacao_id uuid REFERENCES organizacoes(id);
UPDATE blobs SET organizacao_id = autospdf_organizacao_principal();
-- (o padrão só serve à restauração de cópias anteriores a esta migração; a plataforma sempre informa a organização)
ALTER TABLE blobs ALTER COLUMN organizacao_id SET NOT NULL,
                  ALTER COLUMN organizacao_id SET DEFAULT autospdf_organizacao_principal();
ALTER TABLE blobs ADD COLUMN chave_por_organizacao boolean NOT NULL DEFAULT false;
ALTER TABLE blobs ADD COLUMN prefixo text NOT NULL DEFAULT '' CHECK (prefixo = '' OR prefixo ~ '^organizacoes/[0-9a-f]{32}/$');
CREATE INDEX blobs_organizacao ON blobs (organizacao_id) INCLUDE (tamanho);

-- ---------------------------------------------------------------- invariantes
CREATE FUNCTION autospdf_organizacao_fixa() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.organizacao_id IS DISTINCT FROM OLD.organizacao_id THEN
        RAISE EXCEPTION 'organizacao_fixa: a organização de um registro de % não muda', TG_TABLE_NAME
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER usuarios_organizacao_fixa BEFORE UPDATE OF organizacao_id ON usuarios
    FOR EACH ROW EXECUTE FUNCTION autospdf_organizacao_fixa();
CREATE TRIGGER equipes_organizacao_fixa BEFORE UPDATE OF organizacao_id ON equipes
    FOR EACH ROW EXECUTE FUNCTION autospdf_organizacao_fixa();
CREATE TRIGGER tokens_scim_organizacao_fixa BEFORE UPDATE OF organizacao_id ON tokens_scim
    FOR EACH ROW EXECUTE FUNCTION autospdf_organizacao_fixa();
CREATE TRIGGER blobs_organizacao_fixa BEFORE UPDATE OF organizacao_id ON blobs
    FOR EACH ROW EXECUTE FUNCTION autospdf_organizacao_fixa();

CREATE FUNCTION autospdf_documento_organizacao() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE o uuid;
BEGIN
    SELECT organizacao_id INTO o FROM usuarios WHERE id = NEW.dono_id;
    IF NEW.organizacao_id IS NULL THEN
        NEW.organizacao_id := o;
    END IF;
    IF NEW.organizacao_id IS DISTINCT FROM o THEN
        RAISE EXCEPTION 'organizacao_divergente: documento e dono em organizações diferentes' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER documentos_organizacao BEFORE INSERT OR UPDATE OF dono_id, organizacao_id ON documentos
    FOR EACH ROW EXECUTE FUNCTION autospdf_documento_organizacao();

CREATE FUNCTION autospdf_membro_organizacao() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT organizacao_id FROM usuarios WHERE id = NEW.usuario_id)
       IS DISTINCT FROM (SELECT organizacao_id FROM equipes WHERE id = NEW.equipe_id) THEN
        RAISE EXCEPTION 'organizacao_divergente: equipe e membro em organizações diferentes' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER membros_equipe_organizacao BEFORE INSERT OR UPDATE ON membros_equipe
    FOR EACH ROW EXECUTE FUNCTION autospdf_membro_organizacao();

CREATE FUNCTION autospdf_compartilhamento_organizacao() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE o uuid;
BEGIN
    SELECT organizacao_id INTO o FROM documentos WHERE id = NEW.documento_id;
    IF NEW.alvo_usuario_id IS NOT NULL
       AND (SELECT organizacao_id FROM usuarios WHERE id = NEW.alvo_usuario_id) IS DISTINCT FROM o THEN
        RAISE EXCEPTION 'organizacao_divergente: compartilhamento com conta de outra organização' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.alvo_equipe_id IS NOT NULL
       AND (SELECT organizacao_id FROM equipes WHERE id = NEW.alvo_equipe_id) IS DISTINCT FROM o THEN
        RAISE EXCEPTION 'organizacao_divergente: compartilhamento com equipe de outra organização' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER compartilhamentos_organizacao BEFORE INSERT OR UPDATE ON compartilhamentos
    FOR EACH ROW EXECUTE FUNCTION autospdf_compartilhamento_organizacao();

CREATE FUNCTION autospdf_signatario_organizacao() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT organizacao_id FROM usuarios WHERE id = NEW.usuario_id)
       IS DISTINCT FROM (SELECT d.organizacao_id FROM pedidos_assinatura p JOIN documentos d ON d.id = p.documento_id
                          WHERE p.id = NEW.pedido_id) THEN
        RAISE EXCEPTION 'organizacao_divergente: signatário de outra organização' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER pedido_signatarios_organizacao BEFORE INSERT OR UPDATE ON pedido_signatarios
    FOR EACH ROW EXECUTE FUNCTION autospdf_signatario_organizacao();

CREATE FUNCTION autospdf_versao_organizacao() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT organizacao_id FROM blobs WHERE id = NEW.blob_id)
       IS DISTINCT FROM (SELECT organizacao_id FROM documentos WHERE id = NEW.documento_id) THEN
        RAISE EXCEPTION 'organizacao_divergente: objeto cifrado de outra organização' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER versoes_organizacao BEFORE INSERT OR UPDATE OF blob_id, documento_id ON versoes
    FOR EACH ROW EXECUTE FUNCTION autospdf_versao_organizacao();
