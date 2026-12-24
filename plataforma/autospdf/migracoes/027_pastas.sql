-- Pastas de "Meus arquivos" (ADR 87). Antes, uma pasta só existia enquanto tinha arquivo dentro: criada vazia, sumia ao recarregar a página.
CREATE TABLE pastas (
    dono_id   uuid NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    caminho   text NOT NULL CHECK (caminho LIKE '/_%'),   -- a raiz existe sempre e não é gravada
    criado_em timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (dono_id, caminho)
);
INSERT INTO pastas (dono_id, caminho)
    SELECT dono_id, pasta FROM documentos WHERE excluido_em IS NULL AND pasta LIKE '/_%'
    UNION SELECT dono_id, pasta_monitorada FROM automacoes WHERE removido_em IS NULL AND pasta_monitorada LIKE '/_%';
