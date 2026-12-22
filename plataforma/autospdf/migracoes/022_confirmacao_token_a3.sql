-- Confirmação do titular para certificados do token A3 (SIG-06, ADR 65).
-- A administração só propõe o vínculo. Uma sessão nova do titular precisa confirmá-lo antes de qualquer assinatura ou
-- autorização, e retirar o cadastro não permite trocar o titular conhecido para o mesmo certificado.
ALTER TABLE token_certificados ADD COLUMN confirmacao_solicitada_em timestamptz NOT NULL DEFAULT now();
ALTER TABLE token_certificados ADD COLUMN confirmado_em timestamptz;
ALTER TABLE token_certificados ADD COLUMN confirmado_por uuid REFERENCES usuarios(id);
ALTER TABLE token_certificados ADD COLUMN confirmado_sessao uuid;

-- Cadastros anteriores voltam a ficar pendentes. Autorizações antigas também precisam ser concedidas novamente depois
-- que o titular confirmar os dados públicos do certificado.
UPDATE token_autorizacoes a
   SET revogado_em = now()
  FROM token_certificados t
 WHERE a.certificado_id = t.id AND t.removido_em IS NULL AND a.revogado_em IS NULL;

-- Segunda barreira: nem outro caminho da aplicação pode confirmar pelo titular, reutilizar a sessão em que a proposta
-- foi criada, ou remover e cadastrar a mesma impressão digital para outra conta.
CREATE FUNCTION autospdf_token_confirmacao() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM pg_advisory_xact_lock(1414482757, hashtext(NEW.sha256)); -- mesmo namespace de token_a3.travar_cadastro
        IF NEW.cadastrado_por IS NULL OR NEW.cadastrado_por = NEW.titular_id THEN
            RAISE EXCEPTION 'duas_pessoas_necessarias: quem propõe o vínculo não pode ser o titular'
                USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM token_certificados t
                    WHERE t.sha256 = NEW.sha256 AND t.titular_id IS DISTINCT FROM NEW.titular_id) THEN
            RAISE EXCEPTION 'titular_imutavel: certificado já pertenceu a outra conta'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.confirmado_em IS NOT NULL OR NEW.confirmado_por IS NOT NULL OR NEW.confirmado_sessao IS NOT NULL THEN
            RAISE EXCEPTION 'confirmacao_invalida: cadastro novo precisa começar pendente'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF NEW.sha256 IS DISTINCT FROM OLD.sha256 OR NEW.titular_id IS DISTINCT FROM OLD.titular_id
       OR NEW.cadastrado_por IS DISTINCT FROM OLD.cadastrado_por
       OR NEW.confirmacao_solicitada_em IS DISTINCT FROM OLD.confirmacao_solicitada_em THEN
        RAISE EXCEPTION 'vinculo_imutavel: certificado, titular, proponente e solicitação não mudam'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.confirmado_em IS DISTINCT FROM OLD.confirmado_em
       OR NEW.confirmado_por IS DISTINCT FROM OLD.confirmado_por
       OR NEW.confirmado_sessao IS DISTINCT FROM OLD.confirmado_sessao THEN
        IF OLD.confirmado_em IS NOT NULL OR NEW.confirmado_em IS NULL
           OR NEW.confirmado_por IS DISTINCT FROM NEW.titular_id
           OR NEW.cadastrado_por IS NULL
           OR NEW.confirmado_por IS NOT DISTINCT FROM NEW.cadastrado_por
           OR EXISTS (SELECT 1 FROM token_certificados t
                       WHERE t.sha256 = NEW.sha256 AND t.id <> NEW.id
                         AND t.titular_id IS DISTINCT FROM NEW.titular_id)
           OR NOT EXISTS (SELECT 1 FROM sessoes s
                           WHERE s.id = NEW.confirmado_sessao AND s.usuario_id = NEW.confirmado_por
                             AND s.criado_em > NEW.confirmacao_solicitada_em
                             AND s.revogada_em IS NULL AND s.expira_em > now()) THEN
            RAISE EXCEPTION 'confirmacao_invalida: exige o titular em uma sessão nova e ativa'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER token_certificados_confirmacao
    BEFORE INSERT OR UPDATE OF sha256, titular_id, cadastrado_por, confirmacao_solicitada_em, confirmado_em, confirmado_por, confirmado_sessao
    ON token_certificados FOR EACH ROW EXECUTE FUNCTION autospdf_token_confirmacao();
