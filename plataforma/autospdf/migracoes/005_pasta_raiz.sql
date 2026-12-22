-- Correção: pasta_segura() trocava "/" por "_" antes de separar os níveis, então a raiz era gravada como "/_".
-- Nenhuma pasta legítima podia virar exatamente "/_" antes desta correção.
UPDATE documentos SET pasta = '/' WHERE pasta = '/_';
