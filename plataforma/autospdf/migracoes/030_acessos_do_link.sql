-- A lista de acessos de um arquivo conta, na auditoria, quantas vezes cada link externo foi baixado.
CREATE INDEX auditoria_link_baixar ON auditoria (objeto_id) WHERE acao = 'link.baixar';
