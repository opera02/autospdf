"""Provisionamento de contas e equipes por SCIM 2.0 (SSO-03; RFC 7643 e 7644).

As requisições imitam as do Microsoft Entra ID (PATCH com "Replace" e "False" em texto, filtro por userName e por
externalId, remoção de membro por `members[value eq "..."]`) e as do Okta (PATCH sem path, com objeto de valores).
"""

from __future__ import annotations

import json
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from autospdf import scim as scim_do_app
from conftest import Usuario

USUARIO = "urn:ietf:params:scim:schemas:core:2.0:User"
GRUPO = "urn:ietf:params:scim:schemas:core:2.0:Group"
PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
LISTA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
ERRO = "urn:ietf:params:scim:api:messages:2.0:Error"


class ClienteSCIM:
    def __init__(self, app, token: str | None):
        self.c = TestClient(app)
        self.h = {"Content-Type": "application/scim+json"}
        if token:
            self.h["Authorization"] = f"Bearer {token}"

    def get(self, url, **kw):
        return self.c.get("/scim/v2" + url, headers=self.h, **kw)

    def post(self, url, corpo):
        return self.c.post("/scim/v2" + url, headers=self.h, content=json.dumps(corpo) if not isinstance(corpo, bytes) else corpo)

    def put(self, url, corpo):
        return self.c.put("/scim/v2" + url, headers=self.h, content=json.dumps(corpo))

    def patch(self, url, *operacoes):
        return self.c.patch("/scim/v2" + url, headers=self.h, content=json.dumps({"schemas": [PATCH], "Operations": list(operacoes)}))

    def delete(self, url):
        return self.c.delete("/scim/v2" + url, headers=self.h)


@pytest.fixture()
def scim(app, estado, admin):
    estado.config.scim_ligado = True
    r = admin.post("/api/v1/scim/tokens", json={"descricao": "Entra ID de teste"})
    assert r.status_code == 201, r.text
    try:
        yield ClienteSCIM(app, r.json()["token"])
    finally:
        estado.config.scim_ligado = False
        with estado.banco.conexao() as c:
            c.execute("UPDATE tokens_scim SET revogado_em = now() WHERE revogado_em IS NULL")


def _email(prefixo: str) -> str:
    return f"{prefixo}.{uuid.uuid4().hex[:8]}@teste.local"


def _novo(email: str, nome: str = "Pessoa SCIM", **extra) -> dict:
    dado, _, sobrenome = nome.partition(" ")
    return {"schemas": [USUARIO], "userName": email, "externalId": "ext-" + uuid.uuid4().hex[:8],
            "name": {"givenName": dado, "familyName": sobrenome, "formatted": nome}, "displayName": nome,
            "emails": [{"value": email, "type": "work", "primary": True}], "active": True, **extra}


def _auditoria(estado, acao: str) -> list[dict]:
    with estado.banco.conexao() as c:
        return c.execute("SELECT * FROM auditoria WHERE acao = %s ORDER BY id DESC", (acao,)).fetchall()


def _erro(r, status: int, tipo: str | None = None) -> None:
    assert r.status_code == status, r.text
    corpo = r.json()
    assert corpo["schemas"] == [ERRO] and corpo["status"] == str(status)
    if tipo:
        assert corpo["scimType"] == tipo


# ------------------------------------------------------------------ ligar e autenticar
def test_scim_desligado_por_padrao(app, admin):
    r = admin.post("/api/v1/scim/tokens", json={"descricao": "x"})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "scim_desligado"
    assert ClienteSCIM(app, "scim_qualquer.coisa").get("/Users").status_code == 404


def test_token_so_da_administracao_e_mostrado_uma_vez(app, estado, admin, contas, scim):
    r = admin.post("/api/v1/scim/tokens", json={"descricao": "Okta de teste"})
    assert r.status_code == 201
    corpo = r.json()
    assert corpo["token"].startswith("scim_") and "aviso" in corpo
    lista = admin.get("/api/v1/scim/tokens").json()["tokens"]
    item = next(t for t in lista if t["id"] == corpo["id"])
    assert item["descricao"] == "Okta de teste" and item["revogado"] is False
    assert corpo["token"] not in json.dumps(lista) and corpo["token"].split(".")[1] not in json.dumps(lista)
    assert contas["ana"].post("/api/v1/scim/tokens", json={"descricao": "x"}).status_code == 403
    assert ClienteSCIM(app, corpo["token"]).get("/Users").status_code == 200
    assert admin.delete(f"/api/v1/scim/tokens/{corpo['id']}").status_code == 200
    assert ClienteSCIM(app, corpo["token"]).get("/Users").status_code == 401
    assert _auditoria(estado, "scim.token_revogar")[0]["resultado"] == "sucesso"


def test_sem_token_ou_com_outra_credencial(app, admin, scim):
    r = ClienteSCIM(app, None).get("/Users")
    _erro(r, 401)
    assert r.headers["www-authenticate"].startswith("Bearer")
    _erro(ClienteSCIM(app, "scim_000000000000.errado").get("/Users"), 401)
    chave = admin.post("/api/v1/chaves-api", json={"nome": "admin api", "escopos": ["admin", "arquivos:ler"]})
    assert chave.status_code == 201, chave.text
    _erro(ClienteSCIM(app, chave.json()["chave"]).get("/Users"), 401)   # chave de API não serve para SCIM


def test_configuracao_do_provedor_de_servico(scim):
    r = scim.get("/ServiceProviderConfig")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/scim+json")
    c = r.json()
    assert c["patch"]["supported"] is True and c["filter"]["supported"] is True and c["bulk"]["supported"] is False
    assert c["changePassword"]["supported"] is False
    assert c["authenticationSchemes"][0]["type"] == "oauthbearertoken"
    tipos = {t["name"]: t["endpoint"] for t in scim.get("/ResourceTypes").json()["Resources"]}
    assert tipos == {"User": "/Users", "Group": "/Groups"}
    assert {s["id"] for s in scim.get("/Schemas").json()["Resources"]} >= {USUARIO, GRUPO}


# ------------------------------------------------------------------ contas
def test_criar_conta(app, estado, scim):
    email = _email("ana.scim")
    r = scim.post("/Users", _novo(email.upper(), "Ana Scim"))
    assert r.status_code == 201, r.text
    u = r.json()
    assert u["schemas"] == [USUARIO] and u["userName"] == email and u["active"] is True
    assert u["emails"] == [{"value": email, "primary": True, "type": "work"}] and u["displayName"] == "Ana Scim"
    assert u["meta"]["resourceType"] == "User" and u["meta"]["location"] == f"http://testserver/scim/v2/Users/{u['id']}"
    assert r.headers["location"] == u["meta"]["location"]
    with estado.banco.conexao() as c:
        lin = c.execute("SELECT * FROM usuarios WHERE id = %s", (u["id"],)).fetchone()
    assert lin["email"] == email and lin["papel"] == "usuario" and lin["senha_hash"] is None and lin["ativo"]
    assert lin["deve_trocar_senha"] is False and lin["nome"] == "Ana Scim"
    a = _auditoria(estado, "scim.usuario_criar")[0]
    assert a["ator_tipo"] == "scim" and str(a["objeto_id"]) == u["id"] and email not in json.dumps(a["detalhe"])
    assert scim.get(f"/Users/{u['id']}").json()["userName"] == email


def test_criar_repetido_e_recusado(app, admin, scim):
    email = _email("bia.scim")
    assert scim.post("/Users", _novo(email)).status_code == 201
    _erro(scim.post("/Users", _novo(email)), 409, "uniqueness")
    _erro(scim.post("/Users", _novo("admin@teste.local")), 409, "uniqueness")   # administração não é gerida pelo SCIM


@pytest.mark.parametrize("corpo,status,tipo", [
    (b"isto nao e json", 400, "invalidSyntax"),
    ({"schemas": [USUARIO]}, 400, "invalidValue"),
    ({"schemas": [USUARIO], "userName": "sem-arroba"}, 400, "invalidValue"),
    ({"schemas": [USUARIO], "userName": "x@teste.local", "active": "talvez"}, 400, "invalidValue"),
])
def test_corpo_invalido(scim, corpo, status, tipo):
    _erro(scim.post("/Users", corpo), status, tipo)


def test_filtros_e_paginacao(app, admin, scim):
    emails = [_email(f"filtro{i}") for i in range(3)]
    ids = [scim.post("/Users", _novo(e)).json()["id"] for e in emails]
    r = scim.get("/Users", params={"filter": f'userName eq "{emails[1].upper()}"'})
    assert r.status_code == 200
    lista = r.json()
    assert lista["schemas"] == [LISTA] and lista["totalResults"] == 1 and lista["Resources"][0]["id"] == ids[1]
    ext = scim.get(f"/Users/{ids[2]}").json()["externalId"]
    assert scim.get("/Users", params={"filter": f'externalId eq "{ext}"'}).json()["Resources"][0]["id"] == ids[2]
    assert scim.get("/Users", params={"filter": 'userName eq "ninguem@teste.local"'}).json()["totalResults"] == 0
    _erro(scim.get("/Users", params={"filter": 'userName co "a"'}), 400, "invalidFilter")
    todos = scim.get("/Users", params={"count": 2, "startIndex": 1}).json()
    assert todos["itemsPerPage"] == 2 and todos["startIndex"] == 1 and todos["totalResults"] >= 3
    seguinte = scim.get("/Users", params={"count": 2, "startIndex": 3}).json()
    assert {u["id"] for u in todos["Resources"]}.isdisjoint({u["id"] for u in seguinte["Resources"]})
    assert all(u["userName"] != "admin@teste.local" for u in scim.get("/Users", params={"count": 200}).json()["Resources"])


def test_administracao_e_invisivel(app, estado, scim):
    with estado.banco.conexao() as c:
        aid = c.execute("SELECT id FROM usuarios WHERE email = 'admin@teste.local'").fetchone()["id"]
    _erro(scim.get(f"/Users/{aid}"), 404)
    _erro(scim.patch(f"/Users/{aid}", {"op": "replace", "path": "active", "value": False}), 404)
    _erro(scim.delete(f"/Users/{aid}"), 404)
    assert scim.get("/Users", params={"filter": 'userName eq "admin@teste.local"'}).json()["totalResults"] == 0


def test_desativar_como_o_entra_id_encerra_as_sessoes(app, estado, admin, scim):
    email = _email("caio.scim")
    r = admin.post("/api/v1/usuarios", json={"nome": "Caio", "email": email})   # conta que já existia
    pessoa = Usuario(app, email, r.json()["senha_inicial"])
    assert pessoa.get("/api/v1/eu").status_code == 200
    achado = scim.get("/Users", params={"filter": f'userName eq "{email}"'}).json()["Resources"][0]
    r = scim.patch(f"/Users/{achado['id']}", {"op": "Replace", "path": "active", "value": "False"})
    assert r.status_code == 200 and r.json()["active"] is False
    assert pessoa.get("/api/v1/eu").status_code == 401
    assert _auditoria(estado, "scim.usuario_alterar")[0]["detalhe"]["ativo"] is False
    r = scim.patch(f"/Users/{achado['id']}", {"op": "Replace", "path": "active", "value": "True"})
    assert r.json()["active"] is True
    assert pessoa.get("/api/v1/eu").status_code == 401   # a sessão antiga continua encerrada
    assert Usuario(app, email, pessoa.senha).get("/api/v1/eu").status_code == 200


def test_patch_sem_path_como_o_okta(app, scim):
    u = scim.post("/Users", _novo(_email("dora"), "Dora Antiga")).json()
    r = scim.patch(f"/Users/{u['id']}", {"op": "replace", "value": {"active": False, "displayName": "Dora Nova",
                                                                     "name.familyName": "Nova"}})
    assert r.status_code == 200, r.text
    assert r.json()["active"] is False and r.json()["displayName"] == "Dora Nova"


def test_patch_troca_email_e_nome(app, estado, scim):
    u = scim.post("/Users", _novo(_email("edu"), "Edu Velho")).json()
    novo = _email("edu.novo")
    r = scim.patch(f"/Users/{u['id']}",
                   {"op": "Replace", "path": "userName", "value": novo},
                   {"op": "Replace", "path": 'emails[type eq "work"].value', "value": novo},
                   {"op": "Replace", "path": "name.formatted", "value": "Edu Novo"})
    assert r.status_code == 200, r.text
    assert r.json()["userName"] == novo and r.json()["emails"][0]["value"] == novo and r.json()["displayName"] == "Edu Novo"
    _erro(scim.patch(f"/Users/{u['id']}", {"op": "Replace", "path": "userName", "value": "admin@teste.local"}), 409, "uniqueness")
    _erro(scim.patch(f"/Users/{u['id']}", {"op": "Replace", "path": "senha", "value": "x"}), 400, "invalidPath")


def test_put_substitui_a_conta(app, scim):
    u = scim.post("/Users", _novo(_email("fia"), "Fia Antes")).json()
    novo = _email("fia.depois")
    r = scim.put(f"/Users/{u['id']}", _novo(novo, "Fia Depois", active=False, externalId="ext-novo"))
    assert r.status_code == 200, r.text
    assert r.json()["userName"] == novo and r.json()["active"] is False and r.json()["externalId"] == "ext-novo"


def test_excluir_desativa_preserva_os_dados_e_some_do_scim(app, estado, scim):
    email = _email("gui")
    u = scim.post("/Users", _novo(email)).json()
    r = scim.delete(f"/Users/{u['id']}")
    assert r.status_code == 204 and r.content == b""
    _erro(scim.get(f"/Users/{u['id']}"), 404)
    _erro(scim.patch(f"/Users/{u['id']}", {"op": "replace", "path": "active", "value": True}), 404)
    assert scim.get("/Users", params={"filter": f'userName eq "{email}"'}).json()["totalResults"] == 0
    with estado.banco.conexao() as c:
        lin = c.execute("SELECT ativo FROM usuarios WHERE id = %s", (u["id"],)).fetchone()
    assert lin is not None and lin["ativo"] is False   # documentos e histórico continuam com o escritório
    _erro(scim.post("/Users", _novo(email)), 409, "uniqueness")   # reativar volta a ser decisão da administração
    assert _auditoria(estado, "scim.usuario_excluir")[0]["objeto_id"] is not None


# ------------------------------------------------------------------ equipes
def test_equipes_como_grupos(app, estado, admin, scim):
    a = scim.post("/Users", _novo(_email("hana"))).json()
    b = scim.post("/Users", _novo(_email("ivo"))).json()
    nome = "Trabalhista " + uuid.uuid4().hex[:6]
    r = scim.post("/Groups", {"schemas": [GRUPO], "displayName": nome, "externalId": "g-1", "members": [{"value": a["id"]}]})
    assert r.status_code == 201, r.text
    g = r.json()
    assert g["displayName"] == nome and [m["value"] for m in g["members"]] == [a["id"]]
    assert g["meta"]["location"].endswith(f"/scim/v2/Groups/{g['id']}")
    equipe = next(e for e in admin.get("/api/v1/equipes").json()["equipes"] if e["id"] == g["id"])
    assert equipe["nome"] == nome
    assert scim.get("/Groups", params={"filter": f'displayName eq "{nome}"'}).json()["Resources"][0]["id"] == g["id"]
    _erro(scim.post("/Groups", {"schemas": [GRUPO], "displayName": nome}), 409, "uniqueness")
    # Entra ID: adicionar e remover membros
    r = scim.patch(f"/Groups/{g['id']}", {"op": "Add", "path": "members", "value": [{"value": b["id"]}]})
    assert r.status_code in (200, 204), r.text
    assert {m["value"] for m in scim.get(f"/Groups/{g['id']}").json()["members"]} == {a["id"], b["id"]}
    r = scim.patch(f"/Groups/{g['id']}", {"op": "Remove", "path": f'members[value eq "{a["id"]}"]'})
    assert r.status_code in (200, 204)
    assert [m["value"] for m in scim.get(f"/Groups/{g['id']}").json()["members"]] == [b["id"]]
    assert "members" not in scim.get(f"/Groups/{g['id']}", params={"excludedAttributes": "members"}).json()
    # renomear
    r = scim.patch(f"/Groups/{g['id']}", {"op": "Replace", "path": "displayName", "value": nome + " II"})
    assert r.status_code in (200, 204)
    assert scim.get(f"/Groups/{g['id']}").json()["displayName"] == nome + " II"
    # PUT troca a lista inteira
    r = scim.put(f"/Groups/{g['id']}", {"schemas": [GRUPO], "displayName": nome + " II", "members": [{"value": a["id"]}]})
    assert r.status_code == 200 and [m["value"] for m in r.json()["members"]] == [a["id"]]
    assert _auditoria(estado, "scim.equipe_alterar")[0]["ator_tipo"] == "scim"


def test_grupo_nao_aceita_administracao_nem_conta_desconhecida(app, estado, scim):
    with estado.banco.conexao() as c:
        aid = str(c.execute("SELECT id FROM usuarios WHERE email = 'admin@teste.local'").fetchone()["id"])
    nome = "Fiscal " + uuid.uuid4().hex[:6]
    _erro(scim.post("/Groups", {"schemas": [GRUPO], "displayName": nome, "members": [{"value": aid}]}), 400, "invalidValue")
    _erro(scim.post("/Groups", {"schemas": [GRUPO], "displayName": nome, "members": [{"value": str(uuid.uuid4())}]}), 400, "invalidValue")


def test_excluir_grupo_tira_os_membros_e_preserva_a_equipe(app, estado, scim, monkeypatch):
    monkeypatch.setattr(scim_do_app, "hoje", lambda: date(2026, 11, 5))   # o dia de Brasília: às 21h o do contêiner já é outro
    u = scim.post("/Users", _novo(_email("joana"))).json()
    nome = "Societário " + uuid.uuid4().hex[:6]
    g = scim.post("/Groups", {"schemas": [GRUPO], "displayName": nome, "members": [{"value": u["id"]}]}).json()
    assert scim.delete(f"/Groups/{g['id']}").status_code == 204
    _erro(scim.get(f"/Groups/{g['id']}"), 404)
    with estado.banco.conexao() as c:
        assert c.execute("SELECT nome FROM equipes WHERE id = %s", (g["id"],)).fetchone()["nome"] == f"{nome} (removida pelo provedor em 2026-11-05, {g['id'][:8]})"
        assert c.execute("SELECT count(*) AS n FROM membros_equipe WHERE equipe_id = %s", (g["id"],)).fetchone()["n"] == 0
