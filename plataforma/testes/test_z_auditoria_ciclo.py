"""Correções da auditoria de segurança no ciclo de vida: o que continua valendo depois que uma conta, um trabalho ou uma
administração termina (ADR 66)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from autospdf import servicos
from conftest import Usuario
from test_y_scim import ClienteSCIM, _novo, scim  # noqa: F401  (fixture)
from test_z_auditoria_acesso import _conta, _doc


def _link(u: Usuario) -> str:
    d = _doc(u)
    r = u.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos",
               json={"tipo": "link", "expira_em_horas": 24})
    assert r.status_code == 201, r.text
    return "/l/" + r.json()["url"].rsplit("/l/", 1)[1]


def test_link_externo_para_com_a_conta_desativada(app, admin, monkeypatch):
    monkeypatch.setattr(servicos, "verificacao_vigente", lambda c, v: {"id": uuid.uuid4(), "estado": "sem_indicios", "criado_em": datetime.now(timezone.utc), "motivo": None, "achados": [], "ferramenta": "teste"})
    u = _conta(app, admin, "saiu")
    link, fora = _link(u), TestClient(app)
    assert fora.get(link).status_code == 200
    assert admin.patch(f"/api/v1/usuarios/{u.id}", json={"ativo": False}).status_code == 200
    r = fora.get(link)
    assert r.status_code == 404 and r.json()["erro"]["codigo"] == "nao_encontrado"
    # quem reativa a conta devolve o que era dela, dentro do prazo do link
    assert admin.patch(f"/api/v1/usuarios/{u.id}", json={"ativo": True}).status_code == 200
    assert fora.get(link).status_code == 200


def _org(admin) -> tuple[str, str, str]:
    s = uuid.uuid4().hex[:8]
    email = f"chefe.{s}@teste.local"
    r = admin.post("/api/v1/organizacoes", json={"nome": f"Org {s}", "admin_email": email, "admin_nome": "Chefe"})
    assert r.status_code == 201, r.text
    return r.json()["id"], email, r.json()["admin"]["senha_inicial"]


def test_recuperacao_da_administracao_so_sem_administracao_ativa(app, admin, estado):
    """Com uma conta de administração criada à vontade, a instalação redefiniria senhas e leria os arquivos da organização."""
    oid, email, senha = _org(admin)
    novo = {"nome": "Intrusa", "email": f"i.{uuid.uuid4().hex[:8]}@teste.local"}
    r = admin.post(f"/api/v1/organizacoes/{oid}/administradores", json=novo)
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "administracao_ativa", r.text
    assert "redefinir-senha" in r.json()["erro"]["mensagem"]
    assert estado.banco.um("SELECT count(*) AS n FROM usuarios WHERE email = %s", (novo["email"],))["n"] == 0

    with estado.banco.conexao() as c:
        c.execute("UPDATE usuarios SET ativo = false WHERE email = %s", (email,))
    r = admin.post(f"/api/v1/organizacoes/{oid}/administradores", json=novo)
    assert r.status_code == 201, r.text
    # a organização vê na própria auditoria que a instalação criou uma conta de administração nela
    chefe = Usuario(app, novo["email"], r.json()["senha_inicial"])
    acoes = [x["acao"] for x in chefe.get("/api/v1/auditoria").json()["registros"]]
    assert "organizacao.novo_admin" in acoes


def test_trabalho_interrompido_ate_o_fim_perde_as_senhas(app, admin, estado):
    u = _conta(app, admin, "senhas")
    v = _doc(u)["versao_atual"]["id"]
    r = u.post("/api/v1/operacoes/proteger_senha", json={"entradas": [v], "parametros": {"senha": "senha-do-pdf-1"}})
    assert r.status_code == 202, r.text
    t = r.json()["id"]
    with estado.banco.conexao() as c:
        antes = c.execute("""UPDATE trabalhos SET estado = 'executando', tentativas = max_tentativas, lease_ate = now() - interval '1 minute'
                              WHERE id = %s RETURNING parametros""", (t,)).fetchone()["parametros"]
    assert "senha" in antes
    ex = estado.executor()
    outro = ex.reivindicar()
    assert outro is None or str(outro["id"]) != t
    depois = estado.banco.um("SELECT estado, erro_codigo, parametros FROM trabalhos WHERE id = %s", (t,))
    assert (depois["estado"], depois["erro_codigo"]) == ("falhou", "tentativas_esgotadas")
    assert "senha" not in depois["parametros"]


@pytest.mark.parametrize("metodo", ["patch", "put"])
def test_provedor_nao_reativa_conta_que_a_administracao_desativou(app, admin, scim, metodo):  # noqa: F811
    corpo = _novo(f"scim.{uuid.uuid4().hex[:8]}@teste.local")
    uid = scim.post("/Users", corpo).json()["id"]

    def ativar():
        if metodo == "patch":
            return scim.patch(f"/Users/{uid}", {"op": "replace", "path": "active", "value": True})
        return scim.put(f"/Users/{uid}", corpo)

    # desativada pelo próprio provedor: ele pode reativar
    assert scim.patch(f"/Users/{uid}", {"op": "replace", "path": "active", "value": False}).status_code == 200
    assert ativar().json()["active"] is True
    # desativada pela administração: só ela reativa
    assert admin.patch(f"/api/v1/usuarios/{uid}", json={"ativo": False}).status_code == 200
    r = ativar()
    assert r.status_code == 409 and "administração" in r.json()["detail"], r.text
    assert scim.get(f"/Users/{uid}").json()["active"] is False
    # os outros dados continuam sincronizando
    assert scim.patch(f"/Users/{uid}", {"op": "replace", "path": "displayName", "value": "Nome Novo"}).status_code == 200
    assert admin.patch(f"/api/v1/usuarios/{uid}", json={"ativo": True}).status_code == 200
    assert scim.patch(f"/Users/{uid}", {"op": "replace", "path": "active", "value": False}).status_code == 200
    assert ativar().status_code == 200


@pytest.mark.parametrize("mudanca", [{"ativo": False}, {"papel": "usuario"}])
def test_token_scim_termina_com_a_administracao_de_quem_o_criou(app, admin, estado, scim, mudanca):  # noqa: F811
    chefe = _conta(app, admin, "chefia", papel="admin")
    r = chefe.post("/api/v1/scim/tokens", json={"descricao": "Provedor"})
    assert r.status_code == 201, r.text
    dele = ClienteSCIM(app, r.json()["token"])
    assert dele.get("/Users").status_code == 200
    r = admin.patch(f"/api/v1/usuarios/{chefe.id}", json=mudanca)
    assert r.status_code == 200 and r.json()["tokens_scim_revogados"] == 1, r.text
    assert dele.get("/Users").status_code == 401
    assert scim.get("/Users").status_code == 200   # o token de quem continua na administração segue valendo
    reg = estado.banco.um("SELECT detalhe FROM auditoria WHERE acao = 'usuario.alterar' ORDER BY id DESC LIMIT 1")
    assert reg["detalhe"]["tokens_scim_revogados"] == 1


def test_token_scim_termina_quando_a_identidade_sso_e_desligada(app, admin, estado, scim):  # noqa: F811
    chefe = _conta(app, admin, "chefia-sso", papel="admin")
    with estado.banco.conexao() as c:
        c.execute("""INSERT INTO identidades_sso (usuario_id, protocolo, emissor, sujeito)
                     VALUES (%s, 'oidc', 'https://provedor.teste', %s)""", (chefe.id, "sub-" + str(chefe.id)))
    r = chefe.post("/api/v1/scim/tokens", json={"descricao": "Provedor da identidade comprometida"})
    assert r.status_code == 201, r.text
    comprometido = ClienteSCIM(app, r.json()["token"])
    assert comprometido.get("/Users").status_code == 200 and scim.get("/Users").status_code == 200

    r = admin.delete(f"/api/v1/usuarios/{chefe.id}/login-unico")
    assert r.status_code == 200 and r.json() == {"removidas": 1}, r.text
    assert comprometido.get("/Users").status_code == 401
    assert scim.get("/Users").status_code == 200   # o token criado por outra conta continua valendo
