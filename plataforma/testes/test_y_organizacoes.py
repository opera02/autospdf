"""Isolamento entre organizações (CLU-03, ADR 62).

Cada conta, equipe, documento, objeto cifrado e token SCIM pertence a uma organização. A administração de uma
organização só alcança as contas, equipes, tokens e registros dela; acesso cruzado a qualquer objeto responde 404 e
fica na auditoria, como no resto do sistema. Os objetos de cada organização têm chave de embrulho própria (derivada da
chave mestra), prefixo próprio no destino e cota opcional. O banco recusa, por gatilho, ligações entre organizações
mesmo que o código erre."""

from __future__ import annotations

import json
import uuid

import psycopg
import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from autospdf import sinteticos
from autospdf.armazenamento import ErroIntegridade, rel_objeto
from conftest import Usuario


def _negados(estado, ator_id, acao: str | None = None) -> int:
    with estado.banco.conexao() as c:
        return c.execute("""SELECT count(*) AS n FROM auditoria WHERE resultado = 'negado' AND ator_id::text = %s
                             AND (%s::text IS NULL OR acao = %s)""", (str(ator_id), acao, acao)).fetchone()["n"]


def _negar_404(estado, quem, metodo: str, url: str, acao: str | None = None, **kw):
    antes = _negados(estado, quem.id, acao)
    r = getattr(quem, metodo)(url, **kw)
    assert r.status_code == 404, (url, r.status_code, r.text)
    assert r.json()["erro"]["codigo"] == "nao_encontrado"
    assert _negados(estado, quem.id, acao) == antes + 1, f"negação sem registro na auditoria: {url}"
    return r


@pytest.fixture(scope="module")
def beta(app, admin, contas):
    r = admin.post("/api/v1/organizacoes", json={"nome": "Escritório Beta", "admin_email": "chefe@beta.local", "admin_nome": "Chefe Beta"})
    assert r.status_code == 201, r.text
    org = r.json()
    assert org["admin"]["email"] == "chefe@beta.local" and org["admin"]["senha_inicial"]
    chefe = Usuario(app, "chefe@beta.local", org["admin"]["senha_inicial"])
    r = chefe.post("/api/v1/usuarios", json={"nome": "Dora Beta", "email": "dora@beta.local"})
    assert r.status_code == 201, r.text
    dora = Usuario(app, "dora@beta.local", r.json()["senha_inicial"])
    r = chefe.post("/api/v1/equipes", json={"nome": "Contencioso"})   # o mesmo nome de uma equipe da organização principal
    assert r.status_code == 201, r.text
    equipe = r.json()["id"]
    assert chefe.post(f"/api/v1/equipes/{equipe}/membros", json={"usuario_id": dora.id}).status_code == 201
    doc = dora.enviar("Inicial Beta.pdf", sinteticos.peticao()).json()
    return {"id": org["id"], "chefe": chefe, "dora": dora, "equipe": equipe, "doc": doc}


@pytest.fixture(scope="module")
def doc_ana(contas):
    return contas["ana"].enviar("Contrato Principal.pdf", sinteticos.peticao()).json()


# ------------------------------------------------------------------ organizações
def test_so_a_administracao_da_instalacao_gere_organizacoes(app, admin, contas, beta, estado):
    ana, chefe = contas["ana"], beta["chefe"]
    assert ana.post("/api/v1/organizacoes", json={"nome": "Gama", "admin_email": "x@gama.local", "admin_nome": "X"}).status_code == 403
    # administração de outra organização não é a da instalação
    assert chefe.post("/api/v1/organizacoes", json={"nome": "Gama", "admin_email": "x@gama.local", "admin_nome": "X"}).status_code == 403
    assert chefe.get("/api/v1/organizacoes").status_code == 403
    assert chefe.patch(f"/api/v1/organizacoes/{beta['id']}", json={"cota_bytes": 10 ** 9}).status_code == 403
    # nome repetido (sem diferença de maiúsculas) e e-mail em uso: recusados
    r = admin.post("/api/v1/organizacoes", json={"nome": "escritório beta", "admin_email": "outro@beta.local", "admin_nome": "Outro"})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "organizacao_existente"
    r = admin.post("/api/v1/organizacoes", json={"nome": "Delta", "admin_email": "ana@teste.local", "admin_nome": "Ana"})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "email_em_uso"
    orgs = {o["nome"]: o for o in admin.get("/api/v1/organizacoes").json()["organizacoes"]}
    assert orgs["Organização principal"]["principal"] is True
    b = orgs["Escritório Beta"]
    assert b["principal"] is False and b["usuarios"] == 2 and b["documentos"] >= 1 and b["uso_bytes"] > 0 and b["cota_bytes"] is None
    # quem está em cada organização vê a própria em /eu
    assert beta["dora"].get("/api/v1/eu").json()["organizacao"] == {"id": beta["id"], "nome": "Escritório Beta", "principal": False}
    assert ana.get("/api/v1/eu").json()["organizacao"]["principal"] is True


def test_administracao_da_organizacao_ve_so_a_propria(admin, contas, beta, estado):
    chefe = beta["chefe"]
    emails = {u["email"] for u in chefe.get("/api/v1/usuarios").json()["usuarios"]}
    assert emails == {"chefe@beta.local", "dora@beta.local"}
    assert {e["nome"] for e in chefe.get("/api/v1/equipes").json()["equipes"]} == {"Contencioso"}
    principal = {u["email"] for u in admin.get("/api/v1/usuarios").json()["usuarios"]}
    assert "dora@beta.local" not in principal and "ana@teste.local" in principal
    assert all(e["id"] != beta["equipe"] for e in admin.get("/api/v1/equipes").json()["equipes"])
    # diretório (para compartilhar) também
    dir_dora = beta["dora"].get("/api/v1/diretorio").json()
    assert {u["nome"] for u in dir_dora["usuarios"]} == {"Chefe Beta"}
    assert [e["id"] for e in dir_dora["equipes"]] == [beta["equipe"]]
    dir_ana = contas["ana"].get("/api/v1/diretorio").json()
    assert all(u["id"] not in (beta["dora"].id, chefe.id) for u in dir_ana["usuarios"])
    # painel de uso só com as contas da organização
    assert {u["email"] for u in chefe.get("/api/v1/uso").json()["usuarios"]} == {"chefe@beta.local", "dora@beta.local"}


def test_administracao_de_uma_organizacao_nao_alcanca_contas_da_outra(contas, beta, estado):
    chefe, ana = beta["chefe"], contas["ana"]
    _negar_404(estado, chefe, "patch", f"/api/v1/usuarios/{ana.id}", "usuario.alterar", json={"ativo": False})
    _negar_404(estado, chefe, "post", f"/api/v1/usuarios/{ana.id}/redefinir-senha", "usuario.redefinir_senha")
    _negar_404(estado, chefe, "delete", f"/api/v1/usuarios/{ana.id}/login-unico", "usuario.desligar_identidade")
    equipe_principal = contas["equipes"]["Contencioso"]
    _negar_404(estado, chefe, "post", f"/api/v1/equipes/{equipe_principal}/membros", "equipe.adicionar_membro",
               json={"usuario_id": beta["dora"].id})
    _negar_404(estado, chefe, "post", f"/api/v1/equipes/{beta['equipe']}/membros", "equipe.adicionar_membro", json={"usuario_id": ana.id})
    _negar_404(estado, chefe, "delete", f"/api/v1/equipes/{equipe_principal}/membros/{ana.id}", "equipe.remover_membro")
    # nada mudou: a Ana continua ativa, com a mesma senha e na equipe dela
    assert ana.get("/api/v1/eu").status_code == 200
    assert any(e["id"] == equipe_principal for e in ana.get("/api/v1/eu").json()["equipes"])


def test_acoes_da_instalacao_ficam_com_a_organizacao_principal(admin, beta):
    chefe = beta["chefe"]
    for metodo, url, corpo in (("get", "/api/v1/configuracoes", None), ("get", "/api/v1/admin/servidores", None),
                               ("get", "/api/v1/metricas", None), ("get", "/api/v1/auditoria/verificar", None),
                               ("get", "/api/v1/auditoria/retencao", None), ("get", "/api/v1/auditoria/exportar", None),
                               ("put", "/api/v1/politicas", {"saida_exigir_verificacao": False})):
        kw = {"json": corpo} if corpo is not None else {}
        r = chefe.c.request(metodo.upper(), url, headers=chefe._h(), **kw)
        assert r.status_code == 403, (url, r.status_code, r.text)
    # a chave de API de administração da organização também não lê as métricas da instalação
    k = chefe.post("/api/v1/chaves-api", json={"nome": "painel beta", "escopos": ["admin", "metricas"]})
    assert k.status_code == 201, k.text
    h = {"Authorization": f"Bearer {k.json()['chave']}"}
    assert chefe.c.get("/api/v1/metricas", headers=h).status_code == 403
    assert {u["email"] for u in chefe.c.get("/api/v1/usuarios", headers=h).json()["usuarios"]} == {"chefe@beta.local", "dora@beta.local"}
    assert admin.get("/api/v1/configuracoes").status_code == 200


def test_auditoria_da_organizacao_mostra_so_quem_e_dela(admin, contas, beta, doc_ana, estado):
    chefe, dora = beta["chefe"], beta["dora"]
    _negar_404(estado, dora, "get", f"/api/v1/arquivos/{doc_ana['id']}", "documento.ler")
    regs = chefe.get("/api/v1/auditoria?limite=500").json()["registros"]
    # da instalação, só aparece o que ela fez com esta organização (criar, mudar cota, recuperar a administração)
    da_instalacao = [r for r in regs if r["ator_id"] not in {chefe.id, dora.id}]
    assert all(r["objeto_tipo"] == "organizacao" and r["objeto_id"] == beta["id"] for r in da_instalacao), da_instalacao
    assert "organizacao.criar" in {r["acao"] for r in da_instalacao}
    assert any(r["ator_id"] == dora.id and r["resultado"] == "negado" for r in regs)
    # a instalação vê tudo, inclusive a tentativa da Dora
    todos = admin.get("/api/v1/auditoria?limite=500").json()["registros"]
    assert any(r["ator_id"] == dora.id for r in todos) and any(r["ator_id"] == contas["ana"].id for r in todos)


# ------------------------------------------------------------------ documentos
def test_documento_de_outra_organizacao_responde_404_e_fica_na_auditoria(contas, beta, doc_ana, estado, executor):
    dora, ana = beta["dora"], contas["ana"]
    vid = doc_ana["versao_atual"]["id"]
    _negar_404(estado, dora, "get", f"/api/v1/arquivos/{doc_ana['id']}")
    _negar_404(estado, dora, "get", f"/api/v1/versoes/{vid}/conteudo")
    _negar_404(estado, dora, "get", f"/api/v1/arquivos/{doc_ana['id']}/comentarios")
    _negar_404(estado, dora, "post", f"/api/v1/arquivos/{doc_ana['id']}/compartilhamentos", json={"tipo": "link"})
    r, t = dora.operar("girar", [vid], executor, angulo=90)
    assert r.status_code == 404 and _negados(estado, dora.id) > 0
    # e no sentido contrário
    _negar_404(estado, ana, "get", f"/api/v1/arquivos/{beta['doc']['id']}")
    _negar_404(estado, ana, "get", f"/api/v1/versoes/{beta['doc']['versao_atual']['id']}/conteudo")
    # listagens: nada da outra organização
    assert all(a["id"] != doc_ana["id"] for a in dora.get("/api/v1/arquivos").json()["arquivos"])
    assert all(a["id"] != beta["doc"]["id"] for a in ana.get("/api/v1/arquivos").json()["arquivos"])


def test_compartilhar_com_conta_ou_equipe_de_outra_organizacao_e_recusado(contas, beta, doc_ana, estado):
    ana, dora = contas["ana"], beta["dora"]
    _negar_404(estado, ana, "post", f"/api/v1/arquivos/{doc_ana['id']}/compartilhamentos", "compartilhamento.criar",
               json={"tipo": "usuario", "alvo_id": dora.id, "confirmar_sem_verificacao": True})
    _negar_404(estado, ana, "post", f"/api/v1/arquivos/{doc_ana['id']}/compartilhamentos", "compartilhamento.criar",
               json={"tipo": "equipe", "alvo_id": beta["equipe"], "confirmar_sem_verificacao": True})
    _negar_404(estado, ana, "post", f"/api/v1/arquivos/{doc_ana['id']}/pedidos-assinatura", "pedido_assinatura.criar",
               json={"signatarios": [dora.id], "confirmar_sem_verificacao": True})
    _negar_404(estado, dora, "post", f"/api/v1/arquivos/{beta['doc']['id']}/compartilhamentos", "compartilhamento.criar",
               json={"tipo": "usuario", "alvo_id": ana.id, "confirmar_sem_verificacao": True})
    # a Dora continua sem acesso
    assert dora.get(f"/api/v1/arquivos/{doc_ana['id']}").status_code == 404
    # dentro da organização, compartilhar continua funcionando
    r = dora.post(f"/api/v1/arquivos/{beta['doc']['id']}/compartilhamentos",
                  json={"tipo": "usuario", "alvo_id": beta["chefe"].id, "confirmar_sem_verificacao": True})
    assert r.status_code == 201, r.text
    assert beta["chefe"].get(f"/api/v1/arquivos/{beta['doc']['id']}").status_code == 200


def test_o_banco_recusa_ligacoes_entre_organizacoes(contas, beta, doc_ana, estado):
    """Segunda barreira: mesmo um erro no código não liga objetos de organizações diferentes."""
    ana, dora = contas["ana"], beta["dora"]
    with psycopg.connect(estado.config.url_banco) as c:
        tentativas = [
            ("INSERT INTO compartilhamentos (id, documento_id, tipo, alvo_usuario_id, criado_por, papel) "
             "VALUES (gen_random_uuid(), %s, 'usuario', %s, %s, 'leitor')", (doc_ana["id"], dora.id, ana.id)),
            ("INSERT INTO compartilhamentos (id, documento_id, tipo, alvo_equipe_id, criado_por, papel) "
             "VALUES (gen_random_uuid(), %s, 'equipe', %s, %s, 'leitor')", (doc_ana["id"], beta["equipe"], ana.id)),
            ("INSERT INTO membros_equipe (equipe_id, usuario_id, papel) VALUES (%s, %s, 'membro')", (beta["equipe"], ana.id)),
            ("UPDATE usuarios SET organizacao_id = %s WHERE id = %s", (beta["id"], ana.id)),
            ("UPDATE documentos SET dono_id = %s WHERE id = %s", (dora.id, doc_ana["id"])),
            ("UPDATE versoes SET blob_id = (SELECT blob_id FROM versoes WHERE documento_id = %s LIMIT 1) WHERE documento_id = %s",
             (beta["doc"]["id"], doc_ana["id"])),
            ("UPDATE blobs SET organizacao_id = %s WHERE id = (SELECT blob_id FROM versoes WHERE documento_id = %s LIMIT 1)",
             (beta["id"], doc_ana["id"])),
        ]
        for sql, params in tentativas:
            with pytest.raises(psycopg.errors.CheckViolation, match="organiza"):
                with c.transaction():
                    c.execute(sql, params)


def test_leitura_confere_a_organizacao_mesmo_com_ligacao_forcada_no_banco(contas, beta, doc_ana, estado):
    """Terceira barreira: um compartilhamento entre organizações gravado à força (gatilhos desligados, como faria uma
    restauração adulterada) não abre o documento, nem pela API nem pela listagem."""
    dora = beta["dora"]
    with psycopg.connect(estado.config.url_banco) as c:
        c.execute("SET session_replication_role = replica")   # desliga os gatilhos só nesta conexão
        c.execute("""INSERT INTO compartilhamentos (id, documento_id, tipo, alvo_usuario_id, criado_por, papel)
                     VALUES (gen_random_uuid(), %s, 'usuario', %s, %s, 'leitor') RETURNING id""",
                  (doc_ana["id"], dora.id, contas["ana"].id))
        c.commit()
    try:
        _negar_404(estado, dora, "get", f"/api/v1/arquivos/{doc_ana['id']}")
        _negar_404(estado, dora, "get", f"/api/v1/versoes/{doc_ana['versao_atual']['id']}/conteudo")
        assert all(a["id"] != doc_ana["id"] for a in dora.post("/api/v1/arquivos/listar", json={"escopo": "compartilhados"})
                   .json()["arquivos"])
    finally:
        with psycopg.connect(estado.config.url_banco) as c:
            c.execute("DELETE FROM compartilhamentos WHERE documento_id = %s AND alvo_usuario_id = %s", (doc_ana["id"], dora.id))


# ------------------------------------------------------------------ chaves, prefixos e cota
def test_objetos_de_cada_organizacao_tem_chave_e_prefixo_proprios(contas, beta, doc_ana, estado):
    arm = estado.arm
    with estado.banco.conexao() as c:
        b = c.execute("""SELECT b.* FROM blobs b JOIN versoes v ON v.blob_id = b.id WHERE v.id = %s""",
                      (beta["doc"]["versao_atual"]["id"],)).fetchone()
        a = c.execute("""SELECT b.* FROM blobs b JOIN versoes v ON v.blob_id = b.id WHERE v.id = %s""",
                      (doc_ana["versao_atual"]["id"],)).fetchone()
        principal = c.execute("SELECT id FROM organizacoes WHERE principal").fetchone()["id"]
    assert str(b["organizacao_id"]) == beta["id"] and b["chave_por_organizacao"]
    assert b["prefixo"] == f"organizacoes/{uuid.UUID(beta['id']).hex}/"
    assert arm.destino.existe(b["prefixo"] + rel_objeto(b["id"])) and not arm.destino.existe(rel_objeto(b["id"]))
    assert a["organizacao_id"] == principal and a["prefixo"] == "" and a["chave_por_organizacao"]
    # a chave de dados só abre com a chave da organização dona: nem a mestra direta nem a de outra organização
    dek = bytes(b["dek_cifrada"])
    assert arm._desembrulhar(b["id"], dek, b["kek_id"], b["organizacao_id"])
    for outra in (None, principal, uuid.uuid4()):
        with pytest.raises(ErroIntegridade):
            arm._desembrulhar(b["id"], dek, b["kek_id"], outra)
    # chaves de embrulho separadas de fato (não só a AAD): a de outra organização não abre nem com a AAD certa
    aad = b["id"].bytes + b["organizacao_id"].bytes + b["kek_id"].encode()
    for outra in (principal, uuid.uuid4()):
        assert arm._chave_da_organizacao(b["kek_id"], outra) != arm._chave_da_organizacao(b["kek_id"], b["organizacao_id"])
        with pytest.raises(InvalidTag):
            AESGCM(arm._chave_da_organizacao(b["kek_id"], outra)).decrypt(dek[:12], dek[12:], aad)
    assert arm._chave_da_organizacao(b["kek_id"], b["organizacao_id"]) != arm.chaveiro.chaves[b["kek_id"]]
    # e o conteúdo confere
    assert beta["dora"].get(f"/api/v1/versoes/{beta['doc']['versao_atual']['id']}/conteudo").status_code == 200


def test_objetos_anteriores_as_organizacoes_passam_a_chave_da_organizacao_na_recifragem(contas, doc_ana, estado):
    """Objetos gravados antes da migração 018 têm a DEK embrulhada pela chave mestra; continuam legíveis e a recifragem
    os passa à chave da organização sem reescrever o conteúdo."""
    arm = estado.arm
    with estado.banco.conexao() as c:
        b = c.execute("SELECT b.* FROM blobs b JOIN versoes v ON v.blob_id = b.id WHERE v.id = %s",
                      (doc_ana["versao_atual"]["id"],)).fetchone()
        dek = arm._desembrulhar(b["id"], bytes(b["dek_cifrada"]), b["kek_id"], b["organizacao_id"])
        c.execute("UPDATE blobs SET dek_cifrada = %s, chave_por_organizacao = false WHERE id = %s",
                  (arm._embrulhar(b["id"], dek, b["kek_id"]), b["id"]))
    with estado.banco.conexao() as c:
        original = arm.ler(c, b["id"])
        assert arm.recifrar_deks(c) >= 1
    with estado.banco.conexao() as c:
        depois = c.execute("SELECT chave_por_organizacao, dek_cifrada FROM blobs WHERE id = %s", (b["id"],)).fetchone()
        assert depois["chave_por_organizacao"] and arm.ler(c, b["id"]) == original
        with pytest.raises(ErroIntegridade):
            arm._desembrulhar(b["id"], bytes(depois["dek_cifrada"]), b["kek_id"])


def test_cota_da_organizacao(admin, beta, estado, executor):
    dora = beta["dora"]
    uso = next(o for o in admin.get("/api/v1/organizacoes").json()["organizacoes"] if o["id"] == beta["id"])["uso_bytes"]
    r = admin.patch(f"/api/v1/organizacoes/{beta['id']}", json={"cota_bytes": uso})
    assert r.status_code == 200 and r.json()["cota_bytes"] == uso
    # envio: recusado com 507 e nada gravado
    r = dora.enviar("Acima da cota.pdf", sinteticos.peticao())
    assert r.status_code == 507 and r.json()["erro"]["codigo"] == "cota_excedida", r.text
    assert all(a["nome"] != "Acima da cota.pdf" for a in dora.get("/api/v1/arquivos").json()["arquivos"])
    # a série do alerta AutosPDFCotaQuaseCheia (regras-alerta.yml) aparece com a cota definida
    texto = admin.get("/api/v1/metricas").text
    assert f'autospdf_organizacao_uso_razao{{organizacao="{beta["id"]}"}} 1\n' in texto
    assert f'autospdf_organizacao_cota_bytes{{organizacao="{beta["id"]}"}} ' in texto
    # operação: o resultado não cabe, o trabalho falha com o mesmo código
    r, t = dora.operar("girar", [beta["doc"]["versao_atual"]["id"]], executor, angulo=90)
    assert r.status_code == 202 and t["estado"] == "falhou" and t["erro"]["codigo"] == "cota_excedida", t
    # a organização principal não é afetada
    assert beta["chefe"].get("/api/v1/eu").status_code == 200
    # sem cota de novo, volta a gravar
    assert admin.patch(f"/api/v1/organizacoes/{beta['id']}", json={"cota_bytes": None}).json()["cota_bytes"] is None
    assert dora.enviar("Depois da cota.pdf", sinteticos.peticao()).status_code == 201
    # a métrica de uso sai por organização, sem nome (só o identificador)
    texto = admin.get("/api/v1/metricas").text
    assert f'autospdf_organizacao_uso_bytes{{organizacao="{beta["id"]}"}}' in texto
    assert "Escritório Beta" not in texto


# ------------------------------------------------------------------ SCIM por organização
def test_token_scim_da_organizacao_so_alcanca_a_propria(app, admin, contas, beta, estado):
    chefe = beta["chefe"]
    estado.config.scim_ligado = True
    try:
        r = chefe.post("/api/v1/scim/tokens", json={"descricao": "Provedor Beta"})
        assert r.status_code == 201, r.text
        h = {"Authorization": f"Bearer {r.json()['token']}", "Content-Type": "application/scim+json"}
        cli = TestClient(app)
        nomes = {u["userName"] for u in cli.get("/scim/v2/Users?count=200", headers=h).json()["Resources"]}
        assert nomes == {"dora@beta.local"}, nomes   # sem contas de administração e sem a organização principal
        assert cli.get(f"/scim/v2/Users/{contas['ana'].id}", headers=h).status_code == 404
        assert cli.get(f"/scim/v2/Groups/{contas['equipes']['Contencioso']}", headers=h).status_code == 404
        novo = {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"], "userName": "eva@beta.local", "displayName": "Eva Beta",
                "name": {"givenName": "Eva", "familyName": "Beta"}, "active": True}
        r = cli.post("/scim/v2/Users", headers=h, content=json.dumps(novo))
        assert r.status_code == 201, r.text
        eva = r.json()["id"]
        # grupo do provedor com alguém da outra organização: recusado como membro inexistente
        g = {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:Group"], "displayName": "Societário Beta",
             "members": [{"value": contas["ana"].id}]}
        assert cli.post("/scim/v2/Groups", headers=h, content=json.dumps(g)).status_code == 400
        with estado.banco.conexao() as c:
            assert str(c.execute("SELECT organizacao_id FROM usuarios WHERE id = %s", (eva,)).fetchone()["organizacao_id"]) == beta["id"]
        assert "eva@beta.local" in {u["email"] for u in chefe.get("/api/v1/usuarios").json()["usuarios"]}
        assert "eva@beta.local" not in {u["email"] for u in admin.get("/api/v1/usuarios").json()["usuarios"]}
        # a lista de tokens é da organização
        assert [t["descricao"] for t in chefe.get("/api/v1/scim/tokens").json()["tokens"]] == ["Provedor Beta"]
        assert all(t["descricao"] != "Provedor Beta" for t in admin.get("/api/v1/scim/tokens").json()["tokens"])
        tid = chefe.get("/api/v1/scim/tokens").json()["tokens"][0]["id"]
        _negar_404(estado, admin, "delete", f"/api/v1/scim/tokens/{tid}", "scim.token_revogar")
    finally:
        estado.config.scim_ligado = False
        with estado.banco.conexao() as c:
            c.execute("UPDATE tokens_scim SET revogado_em = now() WHERE revogado_em IS NULL")
