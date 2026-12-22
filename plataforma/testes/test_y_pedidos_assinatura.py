"""Pedidos de assinatura a várias pessoas (SIG-04): ordem, vez, assinatura incremental conferida, recusa e cancelamento."""

from __future__ import annotations

import pytest

from autospdf import sinteticos
from test_e_assinatura import gerar_p12, importar

SENHA = "senha-pedido-9"


@pytest.fixture()
def certs(contas):
    ids = {}
    for nome in ("bruno", "carla"):
        r = importar(contas[nome], gerar_p12(f"{nome.title()} Signatário", SENHA), SENHA, "Para pedidos")
        assert r.status_code == 201, r.text
        ids[nome] = r.json()["id"]
    yield ids
    for nome, cid in ids.items():
        contas[nome].delete(f"/api/v1/certificados/{cid}")


def _assinar(u, pedido_id: str, cert: str, executor, **extra):
    r = u.post(f"/api/v1/pedidos-assinatura/{pedido_id}/assinar",
               json={"parametros": {"certificado": cert, "senha_certificado": SENHA, "pagina": 0, "posicao": "inferior_direito", **extra}})
    if r.status_code != 202:
        return r, None
    executor.executar_pendentes()
    return r, u.get(f"/api/v1/trabalhos/{r.json()['id']}").json()


def _pedir(ana, doc_id: str, *pessoas, **extra):
    return ana.post(f"/api/v1/arquivos/{doc_id}/pedidos-assinatura",
                    json={"signatarios": [p.id for p in pessoas], "confirmar_sem_verificacao": True, **extra})


def test_pedido_em_ordem_ate_concluir(contas, admin, executor, certs):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    d = ana.enviar("Contrato para assinaturas.pdf", sinteticos.peticao()).json()
    original = ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content

    # sem verificação de tarjas, quem ganha acesso para assinar exige confirmação explícita
    r = ana.post(f"/api/v1/arquivos/{d['id']}/pedidos-assinatura", json={"signatarios": [bruno.id, carla.id]})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "verificacao_recomendada"
    assert ana.post(f"/api/v1/arquivos/{d['id']}/pedidos-assinatura", json={"signatarios": [bruno.id, bruno.id]}).status_code == 422
    r = _pedir(ana, d["id"], bruno, carla, mensagem="Assinar até sexta, por favor.", prazo_dias=7)
    assert r.status_code == 201, r.text
    pd = r.json()
    assert pd["estado"] == "aberto" and pd["prazo"] and not pd["atrasado"]
    assert [(s["nome"].split()[0], s["estado"]) for s in pd["signatarios"]] == [("Bruno", "pendente"), ("Carla", "aguardando")]
    # quem não lia o arquivo ganhou acesso de leitor, visível ao dono
    acessos = ana.get(f"/api/v1/arquivos/{d['id']}/compartilhamentos").json()["compartilhamentos"]
    assert sorted(s["papel"] for s in acessos) == ["leitor", "leitor"]
    assert _pedir(ana, d["id"], carla).json()["erro"]["codigo"] == "pedido_em_andamento"

    # visão de cada um: Bruno na vez (com a mensagem), Carla aguardando, administração sem acesso
    rb = bruno.get("/api/v1/pedidos-assinatura?tipo=recebidos").json()
    meu = next(x for x in rb["pedidos"] if x["id"] == pd["id"])
    assert meu["minha_vez"] and rb["na_minha_vez"] >= 1 and meu["mensagem"] == "Assinar até sexta, por favor."
    assert not next(x for x in carla.get("/api/v1/pedidos-assinatura").json()["pedidos"] if x["id"] == pd["id"])["minha_vez"]
    assert admin.get(f"/api/v1/pedidos-assinatura/{pd['id']}").status_code == 404
    r, _ = _assinar(carla, pd["id"], certs["carla"], executor)
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "fora_da_vez"

    # Bruno assina: versão 2 do documento da Ana, criada por ele; a vez passa para Carla
    _, t = _assinar(bruno, pd["id"], certs["bruno"], executor)
    assert t["estado"] == "concluido", t.get("erro")
    assert t["resultado"]["pedido_assinatura"]["estado"] == "aberto" and t["resultado"]["saidas"][0]["documento_id"] == d["id"]
    pd = ana.get(f"/api/v1/pedidos-assinatura/{pd['id']}").json()
    assert [s["estado"] for s in pd["signatarios"]] == ["assinado", "pendente"] and pd["assinaturas"] == 1
    assert bruno.post(f"/api/v1/pedidos-assinatura/{pd['id']}/assinar", json={"parametros": {
        "certificado": certs["bruno"], "senha_certificado": SENHA, "confirmar_alteracao_assinado": True}}).json()["erro"]["codigo"] == "fora_da_vez"

    # Carla: o documento já tem assinatura, então a confirmação explícita é exigida
    r, _ = _assinar(carla, pd["id"], certs["carla"], executor)
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao"
    _, t = _assinar(carla, pd["id"], certs["carla"], executor, confirmar_alteracao_assinado=True)
    assert t["estado"] == "concluido", t.get("erro")
    assert t["resultado"]["pedido_assinatura"]["estado"] == "concluido"
    pd = ana.get(f"/api/v1/pedidos-assinatura/{pd['id']}").json()
    assert pd["estado"] == "concluido" and pd["encerrado_em"] and pd["assinaturas"] == 2

    vs = ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]
    assert [v["numero"] for v in vs] == [3, 2, 1] and vs[0]["assinado"]
    assert ana.get(f"/api/v1/versoes/{vs[-1]['id']}/conteudo").content == original
    _, v = ana.operar("validar_assinaturas", [vs[0]["id"]], executor)
    nomes = [(a["signatario"], a["valida"]) for a in v["resultado"]["assinaturas"]]
    assert nomes == [("Bruno Signatário", True), ("Carla Signatário", True)], nomes

    # auditoria: quem e quando, sem a mensagem
    regs = [x for x in admin.get("/api/v1/auditoria?limite=300").json()["registros"] if x["acao"].startswith("pedido_assinatura.")]
    assert {x["acao"] for x in regs} >= {"pedido_assinatura.criar", "pedido_assinatura.assinar"}
    assert not any("sexta" in str(x["detalhe"]) for x in regs)


def test_recusa_cancelamento_e_pedido_que_muda_no_meio(contas, executor, certs):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    d = ana.enviar("Acordo com recusa.pdf", sinteticos.peticao()).json()

    # Carla recusa na vez dela: o pedido se encerra; o motivo é visto por ela e pela dona, não pelos demais
    pd = _pedir(ana, d["id"], carla, bruno).json()
    assert bruno.post(f"/api/v1/pedidos-assinatura/{pd['id']}/recusar", json={"motivo": "x"}).json()["erro"]["codigo"] == "fora_da_vez"
    assert carla.post(f"/api/v1/pedidos-assinatura/{pd['id']}/recusar", json={"motivo": "Cláusula 3 errada."}).status_code == 200
    vista_ana = ana.get(f"/api/v1/pedidos-assinatura/{pd['id']}").json()
    assert vista_ana["estado"] == "recusado" and vista_ana["signatarios"][0]["motivo_recusa"] == "Cláusula 3 errada."
    assert "motivo_recusa" not in bruno.get(f"/api/v1/pedidos-assinatura/{pd['id']}").json()["signatarios"][0]
    r, _ = _assinar(bruno, pd["id"], certs["bruno"], executor)
    assert r.json()["erro"]["codigo"] == "pedido_encerrado"

    # Cancelado pela dona depois que Bruno pediu a assinatura, mas antes do trabalho rodar: nada é gravado
    pd = _pedir(ana, d["id"], bruno).json()
    r = bruno.post(f"/api/v1/pedidos-assinatura/{pd['id']}/assinar",
                   json={"parametros": {"certificado": certs["bruno"], "senha_certificado": SENHA}})
    assert r.status_code == 202, r.text
    assert bruno.post(f"/api/v1/pedidos-assinatura/{pd['id']}/cancelar").status_code == 404  # só quem pediu cancela
    assert ana.post(f"/api/v1/pedidos-assinatura/{pd['id']}/cancelar").status_code == 200
    executor.executar_pendentes()
    t = bruno.get(f"/api/v1/trabalhos/{r.json()['id']}").json()
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pedido_encerrado", t
    assert len(ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1

    # Excluir o arquivo cancela o pedido em andamento
    pd = _pedir(ana, d["id"], bruno).json()
    assert ana.delete(f"/api/v1/arquivos/{d['id']}?confirmar=true").status_code == 200
    assert ana.get(f"/api/v1/pedidos-assinatura/{pd['id']}").json()["estado"] == "cancelado"
