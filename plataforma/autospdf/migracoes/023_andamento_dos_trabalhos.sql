-- Andamento de um trabalho longo feito em partes (ADR 77): {"feitas": 40, "total": 400}. Só vale enquanto ele roda.
ALTER TABLE trabalhos ADD COLUMN progresso jsonb;
