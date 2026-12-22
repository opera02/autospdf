"""Colaboração por comentários (DOC-07): acesso pelo compartilhamento, texto selado, moderação e revogação."""
from __future__ import annotations

from fastapi.testclient import TestClient


def _doc(u, nome, dados):
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def test_comentarios_seguem_o_acesso_ao_documento(app, contas, pdfs, estado):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    d = _doc(ana, "Contrato em revisão.pdf", pdfs["peticao.pdf"])
    vid = d["versao_atual"]["id"]
    r = ana.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "Conferir a cláusula 3 com o cliente Silva.",
                                                                  "versao_id": vid, "pagina": 1})
    assert r.status_code == 201, r.text
    k1 = r.json()
    assert k1["autor"]["id"] == ana.id and k1["pagina"] == 1 and k1["pode_resolver"] and k1["pode_excluir"]
    with estado.banco.conexao() as c:
        bruto = c.execute("SELECT texto_selado FROM comentarios WHERE id = %s", (k1["id"],)).fetchone()["texto_selado"]
        trilha = c.execute("SELECT detalhe::text AS d FROM auditoria WHERE acao = 'comentario.criar'").fetchall()
    assert "Silva" not in bruto and bruto.startswith("selado:")  # texto cifrado no banco
    assert all("Silva" not in t["d"] for t in trilha)  # e fora da auditoria

    # sem compartilhamento, Bruno não vê nem comenta (404, como se não existisse)
    assert bruno.get(f"/api/v1/arquivos/{d['id']}/comentarios").status_code == 404
    assert bruno.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "oi"}).status_code == 404
    assert bruno.patch(f"/api/v1/comentarios/{k1['id']}", json={"resolvido": True}).status_code == 404

    sh = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos",
                  json={"tipo": "usuario", "alvo_id": bruno.id, "confirmar_sem_verificacao": True}).json()
    lista = bruno.get(f"/api/v1/arquivos/{d['id']}/comentarios").json()["comentarios"]
    assert [k["texto"] for k in lista] == ["Conferir a cláusula 3 com o cliente Silva."]
    assert lista[0]["pode_resolver"] is False and lista[0]["pode_excluir"] is False
    r = bruno.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "Conferido, pode seguir.", "resposta_a": k1["id"]})
    assert r.status_code == 201, r.text
    resp = r.json()
    # resposta de resposta fica presa ao comentário original (um nível)
    r2 = ana.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "Obrigada.", "resposta_a": resp["id"]})
    assert r2.json()["resposta_a"] == k1["id"]
    assert bruno.delete(f"/api/v1/comentarios/{k1['id']}").status_code == 403  # não exclui o da Ana
    assert bruno.patch(f"/api/v1/comentarios/{k1['id']}", json={"resolvido": True}).status_code == 403
    assert ana.patch(f"/api/v1/comentarios/{resp['id']}", json={"resolvido": True}).status_code == 422
    assert ana.patch(f"/api/v1/comentarios/{k1['id']}", json={"resolvido": True}).status_code == 200
    lista = ana.get(f"/api/v1/arquivos/{d['id']}/comentarios").json()["comentarios"]
    assert lista[0]["resolvido_por"] and len(lista) == 3

    # validações
    assert ana.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "x", "pagina": 99, "versao_id": vid}).status_code == 422
    outro = _doc(ana, "Outro.pdf", pdfs["anexo.pdf"])
    assert ana.post(f"/api/v1/arquivos/{d['id']}/comentarios",
                    json={"texto": "x", "versao_id": outro["versao_atual"]["id"]}).status_code == 422
    assert carla.get(f"/api/v1/arquivos/{d['id']}/comentarios").status_code == 404

    # chave de API sem o escopo "comentar" lê, mas não comenta
    chave = bruno.post("/api/v1/chaves-api", json={"nome": "leitura", "escopos": ["arquivos:ler"]}).json()["chave"]
    api = TestClient(app)
    api.headers["Authorization"] = "Bearer " + chave
    assert api.get(f"/api/v1/arquivos/{d['id']}/comentarios").status_code == 200
    assert api.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "via chave"}).status_code == 403

    # revogado o compartilhamento, Bruno perde o acesso; o comentário dele continua para a Ana
    assert ana.delete(f"/api/v1/compartilhamentos/{sh['id']}").status_code == 200
    assert bruno.get(f"/api/v1/arquivos/{d['id']}/comentarios").status_code == 404
    assert bruno.delete(f"/api/v1/comentarios/{resp['id']}").status_code == 404
    textos = [k["texto"] for k in ana.get(f"/api/v1/arquivos/{d['id']}/comentarios").json()["comentarios"]]
    assert "Conferido, pode seguir." in textos
    # a dona modera: excluir o original leva as respostas junto
    assert ana.delete(f"/api/v1/comentarios/{k1['id']}").status_code == 200
    assert ana.get(f"/api/v1/arquivos/{d['id']}/comentarios").json()["comentarios"] == []
