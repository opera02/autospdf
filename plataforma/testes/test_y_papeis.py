"""Papéis no compartilhamento (DOC-09): leitor, comentarista e editor, decididos no servidor a cada requisição."""

from __future__ import annotations

import hashlib

from autospdf import sinteticos


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _doc(u, nome: str) -> dict:
    r = u.enviar(nome, sinteticos.peticao())
    assert r.status_code == 201, r.text
    return r.json()


def _compartilhar(dono, doc_id: str, tipo: str, alvo_id: str | None, papel: str | None = None):
    corpo = {"tipo": tipo, "alvo_id": alvo_id, "confirmar_sem_verificacao": True}
    if papel:
        corpo["papel"] = papel
    return dono.post(f"/api/v1/arquivos/{doc_id}/compartilhamentos", json=corpo)


def _comentar(u, doc_id: str):
    return u.post(f"/api/v1/arquivos/{doc_id}/comentarios", json={"texto": "Conferir a página 2."})


def _nova_versao(u, doc_id: str):
    return u.post(f"/api/v1/arquivos/{doc_id}/versoes", files={"arquivo": ("v.pdf", sinteticos.anexo(), "application/pdf")})


def _versoes(u, doc_id: str) -> list[dict]:
    return u.get(f"/api/v1/arquivos/{doc_id}").json()["versoes"]


def test_leitor_comentarista_editor(contas, executor):
    ana, bruno = contas["ana"], contas["bruno"]
    d = _doc(ana, "Contrato com papéis.pdf")
    original = ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content
    r = _compartilhar(ana, d["id"], "usuario", bruno.id, "leitor")
    assert r.status_code == 201 and r.json()["papel"] == "leitor", r.text
    comp = r.json()["id"]

    # Leitor: lê e baixa; não comenta nem cria versões; operação com "nova versão" vira arquivo novo dele.
    det = bruno.get(f"/api/v1/arquivos/{d['id']}").json()
    assert det["meu_papel"] == "leitor" and det["sou_dono"] is False and "compartilhamentos" not in det
    assert bruno.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content == original
    assert next(a for a in bruno.get("/api/v1/arquivos?escopo=compartilhados").json()["arquivos"] if a["id"] == d["id"])["meu_papel"] == "leitor"
    r = _comentar(bruno, d["id"])
    assert r.status_code == 403 and "leitor" in r.json()["erro"]["mensagem"], r.text
    assert bruno.get(f"/api/v1/arquivos/{d['id']}/comentarios").status_code == 200  # ler comentários continua
    assert _nova_versao(bruno, d["id"]).status_code == 403
    _, t = bruno.operar("girar", [d["versao_atual"]["id"]], executor, angulo=90)
    assert t["estado"] == "concluido", t.get("erro")
    assert t["resultado"]["saidas"][0]["documento_id"] != d["id"] and len(_versoes(ana, d["id"])) == 1

    # Comentarista: comenta; ainda não cria versões.
    r = ana.patch(f"/api/v1/compartilhamentos/{comp}", json={"papel": "comentarista"})
    assert r.status_code == 200 and r.json()["papel"] == "comentarista", r.text
    assert _comentar(bruno, d["id"]).status_code == 201
    assert _nova_versao(bruno, d["id"]).status_code == 403

    # Editor: cria versões (a anterior fica intacta) e aplica operações como nova versão do mesmo arquivo.
    assert ana.patch(f"/api/v1/compartilhamentos/{comp}", json={"papel": "editor"}).status_code == 200
    assert bruno.get(f"/api/v1/arquivos/{d['id']}").json()["meu_papel"] == "editor"
    r = _nova_versao(bruno, d["id"])
    assert r.status_code == 201, r.text
    _, t = bruno.operar("girar", [r.json()["id"]], executor, angulo=90)
    assert t["estado"] == "concluido" and t["resultado"]["saidas"][0]["documento_id"] == d["id"], t
    vs = _versoes(ana, d["id"])
    assert [v["numero"] for v in vs] == [3, 2, 1]
    assert ana.get(f"/api/v1/versoes/{vs[-1]['id']}/conteudo").content == original  # o original continua preservado
    # O que continua só do dono: compartilhar, mudar papéis, renomear, excluir.
    assert _compartilhar(bruno, d["id"], "usuario", contas["carla"].id).status_code == 404
    assert bruno.patch(f"/api/v1/compartilhamentos/{comp}", json={"papel": "editor"}).status_code == 404
    assert bruno.patch(f"/api/v1/arquivos/{d['id']}", json={"nome": "Outro nome.pdf"}).status_code == 404
    assert bruno.delete(f"/api/v1/arquivos/{d['id']}?confirmar=true").status_code == 404

    # Revogado: nem lê; e não se muda o papel de um acesso revogado.
    assert ana.delete(f"/api/v1/compartilhamentos/{comp}").status_code == 200
    assert bruno.get(f"/api/v1/arquivos/{d['id']}").status_code == 404
    r = ana.patch(f"/api/v1/compartilhamentos/{comp}", json={"papel": "leitor"})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "compartilhamento_inativo"
    assert ana.patch(f"/api/v1/compartilhamentos/{comp}", json={"papel": "dono"}).status_code == 422

    # Auditoria registra a troca de papel (de/para), sem conteúdo do arquivo.
    eventos = [e for e in ana.get("/api/v1/auditoria?limite=200").json()["registros"] if e["acao"] == "compartilhamento.alterar"]
    assert {(e["detalhe"]["de"], e["detalhe"]["para"]) for e in eventos} >= {("leitor", "comentarista"), ("comentarista", "editor")}


def test_vale_o_papel_mais_amplo_e_padrao_comentarista(contas):
    ana, carla = contas["ana"], contas["carla"]
    d = _doc(ana, "Equipe e pessoa.pdf")
    # Pela equipe (Carla é do Contencioso), como leitora; sem papel informado, o padrão é comentarista.
    r = _compartilhar(ana, d["id"], "equipe", contas["equipes"]["Contencioso"], "leitor")
    assert r.status_code == 201
    assert carla.get(f"/api/v1/arquivos/{d['id']}").json()["meu_papel"] == "leitor"
    r = _compartilhar(ana, d["id"], "usuario", carla.id)
    assert r.status_code == 201 and r.json()["papel"] == "comentarista"
    assert carla.get(f"/api/v1/arquivos/{d['id']}").json()["meu_papel"] == "comentarista"
    assert _comentar(carla, d["id"]).status_code == 201
    lista = {s["tipo"]: s["papel"] for s in ana.get(f"/api/v1/arquivos/{d['id']}/compartilhamentos").json()["compartilhamentos"]}
    assert lista == {"equipe": "leitor", "usuario": "comentarista"}


def test_link_externo_e_sempre_leitor(contas):
    ana = contas["ana"]
    d = _doc(ana, "Para link.pdf")
    r = _compartilhar(ana, d["id"], "link", None, "editor")
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "papel_invalido", r.text
