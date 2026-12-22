-- Observabilidade (OBS-03, ADR 61).
-- O rastro W3C (traceparent: só identificadores aleatórios) de quem pediu o trabalho, para o trabalhador continuar o
-- mesmo rastro; nulo com o rastreamento desligado.
ALTER TABLE trabalhos ADD COLUMN rastro text CHECK (rastro IS NULL OR rastro ~ '^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$');
-- Fotografia dos contadores de cada processo (requisições, durações, trabalhos, rastros), gravada no sinal de vida:
-- qualquer servidor publica as séries de todos em /api/v1/metricas. Só contagens, sem nomes.
ALTER TABLE nos ADD COLUMN metricas jsonb NOT NULL DEFAULT '{}'::jsonb;
