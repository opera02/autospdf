"""Correções da auditoria de segurança: credenciais, permissões dos trabalhos e bloqueio de login.

Cada teste reproduz um achado confirmado; o número do achado fica no relatório da auditoria, fora do repositório.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from autospdf import sinteticos
from conftest import Usuario


def _conta(app, admin, prefixo: str, **extra) -> Usuario:
    email = f"{prefixo}.{uuid.uuid4().hex[:8]}@teste.local"
    r = admin.post("/api/v1/usuarios", json={"nome": prefixo.title(), "email": email, **extra})
    assert r.status_code == 201, r.text
    return Usuario(app, email, r.json()["senha_inicial"])


def _chave(u: Usuario, *escopos: str) -> tuple[str, dict]:
    r = u.post("/api/v1/chaves-api", json={"nome": "teste", "escopos": list(escopos)})
    assert r.status_code == 201, r.text
    return r.json()["id"], {"Authorization": f"Bearer {r.json()['chave']}"}


def _doc(u: Usuario, nome: str = "Peça.pdf") -> dict:
    r = u.enviar(nome, sinteticos.peticao())
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------------ administração só com login na interface
def test_chave_de_api_nao_cria_nem_altera_contas(app, admin):
    alvo = _conta(app, admin, "alvo")
    _, h = _chave(admin, "admin")
    c = TestClient(app)
    r = c.post("/api/v1/usuarios", headers=h, json={"nome": "Intrusa", "email": f"i{uuid.uuid4().hex[:6]}@teste.local", "papel": "admin",
                                                    "senha": "senha-escolhida-por-quem-tem-a-chave"})
    assert r.status_code == 403, r.text
    assert c.patch(f"/api/v1/usuarios/{alvo.id}", headers=h, json={"papel": "admin"}).status_code == 403
    assert c.get("/api/v1/usuarios", headers=h).status_code == 200   # a leitura continua


# ------------------------------------------------------------------ senha, sessões e chaves
def test_trocar_a_senha_avisa_e_pode_revogar_as_chaves(app, admin):
    u = _conta(app, admin, "troca")
    _, h = _chave(u, "arquivos:ler")
    c = TestClient(app)
    r = u.post("/api/v1/eu/senha", json={"atual": u.senha, "nova": "primeira-senha-nova-1"})
    assert r.status_code == 200 and r.json()["chaves_ativas"] == 1 and r.json()["chaves_revogadas"] == 0
    assert c.get("/api/v1/arquivos", headers=h).status_code == 200
    r = u.post("/api/v1/eu/senha", json={"atual": "primeira-senha-nova-1", "nova": "segunda-senha-nova-2", "revogar_chaves": True})
    assert r.status_code == 200 and r.json()["chaves_ativas"] == 0 and r.json()["chaves_revogadas"] == 1
    assert c.get("/api/v1/arquivos", headers=h).status_code == 401


def test_senha_atual_tem_limite_de_tentativas(app, admin):
    """Uma sessão aberta esquecida não vira meio de descobrir a senha."""
    u = _conta(app, admin, "adivinha")
    for _ in range(5):
        assert u.post("/api/v1/eu/senha", json={"atual": "errada-errada-errada", "nova": "senha-nova-qualquer"}).status_code == 400
    r = u.post("/api/v1/eu/senha", json={"atual": u.senha, "nova": "senha-nova-qualquer"})
    assert r.status_code == 429 and r.json()["erro"]["codigo"] == "muitas_tentativas"


def _tentar(app, email: str, senha: str, origem: str) -> int:
    return TestClient(app, client=(origem, 50000)).post("/api/v1/sessao", json={"email": email, "senha": senha}).status_code


def test_quem_erra_a_senha_de_outro_endereco_nao_tranca_a_conta(app, admin):
    u = _conta(app, admin, "vitima")
    for _ in range(5):
        assert _tentar(app, u.email, "errada-errada-errada", "203.0.113.7") == 401
    assert _tentar(app, u.email, u.senha, "203.0.113.7") == 401     # a origem que errou espera, mesmo acertando
    assert _tentar(app, u.email, u.senha, "198.51.100.20") == 200   # a dona da conta entra normalmente
    assert _tentar(app, u.email, u.senha, "203.0.113.7") == 401     # e isso não libera quem estava errando


def test_tentativas_espalhadas_por_muitos_enderecos_ainda_param(app, admin, estado):
    u = _conta(app, admin, "espalhada")
    for n in range(60):
        assert _tentar(app, u.email, "errada-errada-errada", f"203.0.113.{n // 4 + 1}") == 401
    with estado.banco.conexao() as c:   # a resposta é sempre a mesma; o motivo fica na auditoria
        motivos = [r["m"] for r in c.execute("SELECT detalhe->>'motivo' AS m FROM auditoria WHERE acao = 'sessao.entrar' AND objeto_id = %s ORDER BY id", (str(u.id),))]
    assert motivos[-60:] == ["credenciais"] * 50 + ["bloqueado"] * 10
    assert _tentar(app, u.email, u.senha, "198.51.100.20") == 401
    lista = {x["id"]: x for x in admin.get("/api/v1/usuarios").json()["usuarios"]}
    assert lista[u.id]["bloqueado"] is True


# ------------------------------------------------------------------ o trabalho roda com a permissão de quem o pediu
def test_chave_sem_escrita_nao_renomeia_o_arquivo(app, admin):
    u = _conta(app, admin, "leitora")
    d = _doc(u)
    _, h = _chave(u, "arquivos:ler", "operacoes:executar")
    r = TestClient(app).post("/api/v1/operacoes/renomear_pelo_titulo", headers=h, json={"entradas": [d["versao_atual"]["id"]], "parametros": {}})
    assert r.status_code == 403, r.text


def test_chave_revogada_com_trabalho_na_fila(app, admin, executor):
    u = _conta(app, admin, "revoga")
    d = _doc(u)
    kid, h = _chave(u, "arquivos:ler", "arquivos:escrever", "operacoes:executar")
    r = TestClient(app).post("/api/v1/operacoes/girar", headers=h, json={"entradas": [d["versao_atual"]["id"]], "parametros": {}})
    assert r.status_code == 202, r.text
    assert u.delete(f"/api/v1/chaves-api/{kid}").status_code == 200
    executor.executar_pendentes()
    t = u.get(f"/api/v1/trabalhos/{r.json()['id']}").json()
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "acesso_revogado", t
    assert len(u.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1


def test_chave_expirada_com_trabalho_na_fila(app, admin, executor, estado):
    u = _conta(app, admin, "expira")
    d = _doc(u)
    kid, h = _chave(u, "arquivos:ler", "arquivos:escrever", "operacoes:executar")
    r = TestClient(app).post("/api/v1/operacoes/girar", headers=h, json={"entradas": [d["versao_atual"]["id"]], "parametros": {}})
    assert r.status_code == 202, r.text
    with estado.banco.conexao() as c:
        c.execute("UPDATE chaves_api SET expira_em = now() - interval '1 second' WHERE id::text = %s", (kid,))
    executor.executar_pendentes()
    t = u.get(f"/api/v1/trabalhos/{r.json()['id']}").json()
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "acesso_revogado", t
    assert len(u.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1


def test_chave_expirada_durante_o_processamento_nao_publica(app, admin, executor, estado, monkeypatch):
    u = _conta(app, admin, "expira-meio")
    d = _doc(u)
    kid, h = _chave(u, "arquivos:ler", "arquivos:escrever", "operacoes:executar")
    r = TestClient(app).post("/api/v1/operacoes/girar", headers=h, json={"entradas": [d["versao_atual"]["id"]], "parametros": {}})
    assert r.status_code == 202, r.text
    original = executor._passo

    def expira_no_meio(*a, **kw):
        saida = original(*a, **kw)
        with estado.banco.conexao() as c:
            c.execute("UPDATE chaves_api SET expira_em = now() - interval '1 second' WHERE id::text = %s", (kid,))
        return saida
    monkeypatch.setattr(executor, "_passo", expira_no_meio)
    executor.executar_pendentes()
    t = u.get(f"/api/v1/trabalhos/{r.json()['id']}").json()
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "acesso_revogado", t
    assert len(u.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1


def test_editor_rebaixado_durante_o_processamento_nao_publica_versao(app, admin, executor, monkeypatch):
    dona, editor = _conta(app, admin, "dona"), _conta(app, admin, "editor")
    d = _doc(dona)
    comp = dona.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "usuario", "alvo_id": editor.id, "papel": "editor",
                                                                              "confirmar_sem_verificacao": True})
    assert comp.status_code == 201, comp.text
    r = editor.post("/api/v1/operacoes/girar", json={"entradas": [d["versao_atual"]["id"]], "parametros": {"destino": "nova_versao"}})
    original = executor._passo

    def revoga_no_meio(*a, **kw):
        saida = original(*a, **kw)
        assert dona.delete(f"/api/v1/compartilhamentos/{comp.json()['id']}").status_code == 200
        return saida
    monkeypatch.setattr(executor, "_passo", revoga_no_meio)
    executor.executar_pendentes()
    t = editor.get(f"/api/v1/trabalhos/{r.json()['id']}").json()
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "acesso_revogado", t
    assert len(dona.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1


# ------------------------------------------------------------------ credencial que só envia
@pytest.fixture()
def politica_de_entrada(estado, admin):
    assert admin.c.put("/api/v1/politicas", headers=admin._h(), json={"entrada_verificar_tarjas": True}).status_code == 200
    yield
    admin.c.put("/api/v1/politicas", headers=admin._h(), json={"entrada_verificar_tarjas": False})


def test_chave_que_so_envia_funciona_com_a_politica_de_entrada(app, admin, politica_de_entrada, estado):
    """A verificação obrigatória é da instalação: não depende do que a credencial de envio pode ler."""
    u = _conta(app, admin, "scanner")
    _, h = _chave(u, "arquivos:escrever")
    r = TestClient(app).post("/api/v1/arquivos", headers=h, files={"arquivo": ("Digitalizado.pdf", sinteticos.peticao(), "application/pdf")})
    assert r.status_code == 201, r.text
    with estado.banco.conexao() as c:
        n = c.execute("SELECT count(*) AS n FROM trabalhos WHERE solicitante_id::text = %s AND operacao = 'verificar_tarjas'", (u.id,)).fetchone()["n"]
    assert n == 1


# ------------------------------------------------------------------ envio pelo celular
def test_envio_do_celular_dispara_a_pasta_monitorada(app, admin, executor):
    u = _conta(app, admin, "celular")
    r = u.post("/api/v1/automacoes", json={"nome": "Girar o que chega", "pasta_monitorada": "/Do celular", "destino": "novo_documento",
                                           "passos": [{"operacao": "girar", "parametros": {}}]})
    assert r.status_code == 201, r.text
    token = u.post("/api/v1/envios-celular", json={}).json()["url"].rsplit("/", 1)[1]
    r = TestClient(app).post(f"/api/v1/celular/{token}/arquivos", files=[("arquivos", ("Foto.pdf", sinteticos.peticao(), "application/pdf"))])
    assert r.status_code == 201, r.text
    executor.executar_pendentes()
    assert len(u.get("/api/v1/arquivos").json()["arquivos"]) == 2


def test_envio_do_celular_acaba_com_a_chave_ou_a_senha_que_o_abriu(app, admin):
    u = _conta(app, admin, "qr")
    c = TestClient(app)
    kid, h = _chave(u, "arquivos:escrever")
    pela_chave = c.post("/api/v1/envios-celular", headers=h, json={}).json()["url"].rsplit("/", 1)[1]
    pela_tela = u.post("/api/v1/envios-celular", json={}).json()["url"].rsplit("/", 1)[1]
    assert c.get(f"/api/v1/celular/{pela_chave}").status_code == 200
    assert u.delete(f"/api/v1/chaves-api/{kid}").status_code == 200
    assert c.get(f"/api/v1/celular/{pela_chave}").status_code == 404
    assert c.get(f"/api/v1/celular/{pela_tela}").status_code == 200
    assert u.post("/api/v1/eu/senha", json={"atual": u.senha, "nova": "depois-do-celular-perdido"}).status_code == 200
    assert c.get(f"/api/v1/celular/{pela_tela}").status_code == 404
