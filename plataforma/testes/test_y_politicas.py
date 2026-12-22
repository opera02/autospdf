"""Políticas obrigatórias na entrada e na saída (AUT-03): só a administração altera; valem para todos os caminhos."""

from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from autospdf import politicas, sinteticos
from test_w_nuvens import _conectar, provedores  # noqa: F401 - fixture reaproveitada


@pytest.fixture()
def pol(admin):
    def ligar(**valores):
        r = admin.c.put("/api/v1/politicas", json=valores, headers=admin._h())
        assert r.status_code == 200, r.text
        return r.json()
    yield ligar
    desligar = {k: v for k, v in politicas.PADRAO.items()}
    assert admin.c.put("/api/v1/politicas", json=desligar, headers=admin._h()).status_code == 200


def _texto(pdf: bytes) -> str:
    return " ".join(pg.extract_text() or "" for pg in PdfReader(io.BytesIO(pdf)).pages)


def _verificar(u, executor, versao_id):
    _, t = u.operar("verificar_tarjas", [versao_id], executor)
    assert t["estado"] == "concluido", t


def test_so_a_administracao_altera_e_tudo_fica_na_auditoria(contas, admin, pol):
    ana = contas["ana"]
    atual = ana.get("/api/v1/politicas").json()
    assert all(atual[k] is False for k in ("entrada_verificar_tarjas", "entrada_recusar_javascript", "saida_exigir_verificacao", "saida_marca_dagua"))
    r = ana.c.put("/api/v1/politicas", json={"entrada_recusar_javascript": True}, headers=ana._h())
    assert r.status_code == 403
    r = admin.c.put("/api/v1/politicas", json={"saida_marca_dagua": True, "saida_marca_dagua_texto": "  "}, headers=admin._h())
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "politica_invalida"
    pol(entrada_recusar_javascript=True)
    assert ana.get("/api/v1/politicas").json()["entrada_recusar_javascript"] is True
    reg = next(x for x in admin.get("/api/v1/auditoria?limite=50").json()["registros"] if x["acao"] == "politica.alterar")
    assert reg["detalhe"]["alteradas"] == ["entrada_recusar_javascript"]
    assert reg["detalhe"]["entrada_recusar_javascript"] is True and reg["detalhe"]["entrada_recusar_javascript_antes"] is False


def test_entrada_recusa_javascript_em_todos_os_caminhos_e_verifica_tarjas(app, contas, executor, pol):
    ana = contas["ana"]
    pol(entrada_recusar_javascript=True, entrada_verificar_tarjas=True)
    r = ana.enviar("Com script.pdf", sinteticos.peticao_com_javascript())
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "politica_entrada"
    assert "JavaScript" in r.json()["erro"]["mensagem"]
    # nova versão de um documento existente também passa pela regra
    d = ana.enviar("Limpo.pdf", sinteticos.peticao()).json()
    r = ana.post(f"/api/v1/arquivos/{d['id']}/versoes", files={"arquivo": ("v2.pdf", sinteticos.peticao_com_javascript(), "application/pdf")})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "politica_entrada"
    # e o envio pelo celular
    s = ana.post("/api/v1/envios-celular", json={}).json()
    token = s["url"].rsplit("/m/", 1)[1]
    cel = TestClient(app)
    r = cel.post(f"/api/v1/celular/{token}/arquivos", files=[("arquivos", ("x.pdf", sinteticos.peticao_com_javascript(), "application/pdf"))])
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "politica_entrada"
    ana.delete(f"/api/v1/envios-celular/{s['id']}")

    # o arquivo aceito ganhou a verificação de tarjas na fila, em nome de quem enviou
    trabalhos = ana.get("/api/v1/trabalhos?limite=20").json()["trabalhos"]
    assert any(t["operacao"] == "verificar_tarjas" and d["versao_atual"]["id"] in t["entradas"] for t in trabalhos)
    executor.executar_pendentes()
    v = ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"][0]
    assert v["verificacao"]["estado"] == "sem_indicios"


def test_saida_marca_dagua_no_link_e_preserva_assinado(app, contas, admin, executor, pol):
    ana = contas["ana"]
    externo = TestClient(app)
    comum = ana.enviar("Parecer.pdf", sinteticos.peticao()).json()
    assinado = ana.enviar("Contrato assinado.pdf", sinteticos.peticao_assinada()).json()
    links = {}
    for d in (comum, assinado):
        _verificar(ana, executor, d["versao_atual"]["id"])
        r = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "link"})
        assert r.status_code == 201, r.text
        links[d["id"]] = "/l/" + r.json()["url"].rsplit("/l/", 1)[1]
    original = ana.get(f"/api/v1/versoes/{comum['versao_atual']['id']}/conteudo").content
    original_ass = ana.get(f"/api/v1/versoes/{assinado['versao_atual']['id']}/conteudo").content

    pol(saida_marca_dagua=True, saida_marca_dagua_texto="Copia controlada {data}")
    saiu = externo.get(links[comum["id"]])
    assert saiu.status_code == 200 and saiu.content != original
    assert "Copia controlada" in _texto(saiu.content)
    saiu_ass = externo.get(links[assinado["id"]])
    assert saiu_ass.status_code == 200 and saiu_ass.content == original_ass  # assinatura preservada
    baixados = [x for x in admin.get("/api/v1/auditoria?limite=30").json()["registros"] if x["acao"] == "link.baixar"][:2]
    assert {x["detalhe"].get("marca_dagua") for x in baixados} == {"aplicada", "nao_aplicada_assinado"}

    pol(saida_marca_dagua=False)
    assert externo.get(links[comum["id"]]).content == original
    # o original guardado na plataforma nunca muda
    assert ana.get(f"/api/v1/versoes/{comum['versao_atual']['id']}/conteudo").content == original


def test_saida_exige_verificacao_e_marca_no_envio_a_nuvem(contas, provedores, pol, executor):  # noqa: F811
    ana, g = contas["ana"], provedores["google"]
    _conectar(ana, g, "google", "ana@exemplo.com")
    d = ana.enviar("Para a nuvem.pdf", sinteticos.peticao()).json()
    base = f"/api/v1/arquivos/{d['id']}/nuvem/google"
    pol(saida_exigir_verificacao=True, saida_marca_dagua=True)
    r = ana.post(base, json={"pasta": "pasta-proc", "confirmar": True})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "verificacao_exigida"
    _verificar(ana, executor, d["versao_atual"]["id"])
    r = ana.post(base, json={"pasta": "pasta-proc", "confirmar": True})
    assert r.status_code == 200, r.text
    enviado = g.arquivos[r.json()["id"]]["conteudo"]
    assert "controlada" in _texto(enviado)
    assert enviado != ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content
