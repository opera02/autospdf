"""Login único por OpenID Connect (SSO-01), contra o provedor simulado de sso_simulado.py.

O teste com um provedor real (Keycloak local) fica em test_z_keycloak_real.py.
"""

from __future__ import annotations

import html
import re
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from autospdf import seguranca
from sso_simulado import OIDCSimulado

CAMPOS = ("oidc_emissor", "oidc_client_id", "oidc_client_secret", "oidc_nome", "oidc_exigir_email_verificado",
          "sso_criar_contas", "sso_dominios", "sso_exclusivo")


@pytest.fixture()
def oidc(estado):
    sim = OIDCSimulado()
    cfg = estado.config
    antes = {k: getattr(cfg, k) for k in CAMPOS}
    cfg.oidc_emissor, cfg.oidc_client_id, cfg.oidc_client_secret = sim.emissor, sim.client_id, sim.client_secret
    cfg.oidc_nome = "Keycloak do escritório"
    estado.transporte_sso = sim.transporte()
    estado.cache_sso.limpar()
    try:
        yield sim
    finally:
        for k, v in antes.items():
            setattr(cfg, k, v)
        estado.transporte_sso = None
        estado.cache_sso.limpar()
        with estado.banco.conexao() as c:
            c.execute("DELETE FROM identidades_sso")
            c.execute("DELETE FROM fluxos_sso")


def _email(prefixo: str = "pessoa") -> str:
    return f"{prefixo}.{uuid.uuid4().hex[:8]}@teste.local"


def _conta(admin, email: str, nome: str = "Pessoa Teste") -> dict:
    r = admin.post("/api/v1/usuarios", json={"nome": nome, "email": email})
    assert r.status_code == 201, r.text
    return r.json()


def _iniciar(nav: TestClient) -> str:
    r = nav.get("/api/v1/sso/oidc/entrar", follow_redirects=False)
    assert r.status_code == 302, r.text
    return r.headers["location"]


def _entrar(nav: TestClient, sim: OIDCSimulado, login: str, **adulteracoes) -> httpx.Response:
    volta = sim.consentir(_iniciar(nav), login, **adulteracoes)
    return nav.get("/api/v1/sso/oidc/retorno", params=volta, follow_redirects=False)


def _destino(r: httpx.Response) -> str:
    m = re.search(r'http-equiv="refresh" content="0;url=([^"]+)"', r.text)
    assert m, r.text
    return html.unescape(m.group(1))


def _motivo(r: httpx.Response) -> str | None:
    m = re.search(r"[?&]motivo=([a-z_]+)", _destino(r))
    return m.group(1) if m else None


def _auditoria(estado, acao: str) -> list[dict]:
    with estado.banco.conexao() as c:
        return c.execute("SELECT * FROM auditoria WHERE acao = %s ORDER BY id DESC", (acao,)).fetchall()


def test_login_unico_desligado_por_padrao(app):
    nav = TestClient(app)
    r = nav.get("/api/v1/sso/provedores")
    assert r.status_code == 200
    assert r.json() == {"provedores": [], "senha": "todos"}
    r = nav.get("/api/v1/sso/oidc/entrar", follow_redirects=False)
    assert r.status_code == 404 and r.json()["erro"]["codigo"] == "sso_desativado"


def test_provedores_mostra_so_o_que_a_tela_de_login_precisa(app, oidc):
    r = TestClient(app).get("/api/v1/sso/provedores")
    assert r.status_code == 200
    assert r.json() == {"provedores": [{"id": "oidc", "nome": "Keycloak do escritório", "url": "/api/v1/sso/oidc/entrar"}],
                        "senha": "todos"}
    assert oidc.client_secret not in r.text and oidc.emissor not in r.text


def test_primeiro_login_liga_a_conta_pelo_email_verificado(app, estado, admin, oidc):
    email = _email("ana")
    conta = _conta(admin, email, "Ana SSO")
    oidc.pessoa("ana", email=email.upper(), nome="Ana do Provedor")
    nav = TestClient(app)
    url = _iniciar(nav)
    assert f"redirect_uri={'http%3A%2F%2Ftestserver%2Fapi%2Fv1%2Fsso%2Foidc%2Fretorno'}" in url
    cookie = next(c for c in nav.cookies.jar if c.name == "autospdf_sso")
    assert cookie.path == "/api/v1/sso/" and cookie.has_nonstandard_attr("HttpOnly")
    volta = oidc.consentir(url, "ana")
    r = nav.get("/api/v1/sso/oidc/retorno", params=volta, follow_redirects=False)
    assert r.status_code == 200, r.text
    assert _destino(r) == "/"
    assert volta["code"] not in r.text and email not in r.text.lower()   # nada do provedor na página
    eu = nav.get("/api/v1/eu").json()
    assert eu["id"] == conta["id"] and eu["deve_trocar_senha"] is False
    # PKCE e autenticação do cliente no pedido do token
    pedido = oidc.pedidos_token[-1]
    assert pedido["code_verifier"] and pedido["redirect_uri"] == "http://testserver/api/v1/sso/oidc/retorno"
    # a senha provisória que a administração viu deixa de valer
    r = TestClient(app).post("/api/v1/sessao", json={"email": email, "senha": conta["senha_inicial"]})
    assert r.status_code == 401
    ligacao = _auditoria(estado, "usuario.ligar_identidade")[0]
    assert str(ligacao["objeto_id"]) == conta["id"] and ligacao["detalhe"]["protocolo"] == "oidc"
    assert ligacao["detalhe"]["senha_provisoria_descartada"] is True
    entrada = next(a for a in _auditoria(estado, "sessao.entrar") if a["resultado"] == "sucesso")
    assert str(entrada["objeto_id"]) == conta["id"] and entrada["detalhe"]["metodo"] == "oidc"
    assert email not in str(ligacao["detalhe"]) and email not in str(entrada["detalhe"])


def test_logins_seguintes_usam_o_sujeito_mesmo_com_email_novo(app, admin, oidc):
    email = _email("bia")
    conta = _conta(admin, email)
    p = oidc.pessoa("bia", email=email)
    assert _entrar(TestClient(app), oidc, "bia").status_code == 200
    p["email"] = _email("bia.nova")
    nav = TestClient(app)
    assert _entrar(nav, oidc, "bia").status_code == 200
    assert nav.get("/api/v1/eu").json()["id"] == conta["id"]


def test_email_reatribuido_no_provedor_nao_toma_a_conta(app, admin, oidc):
    email = _email("caio")
    _conta(admin, email)
    oidc.pessoa("caio", email=email)
    assert _entrar(TestClient(app), oidc, "caio").status_code == 200
    oidc.pessoa("intruso", email=email)   # outra pessoa no provedor recebe o mesmo e-mail
    nav = TestClient(app)
    r = _entrar(nav, oidc, "intruso")
    assert r.status_code == 403 and _motivo(r) == "conta_ja_ligada"
    assert nav.get("/api/v1/eu").status_code == 401


def test_conta_inexistente_nao_e_criada_por_padrao(app, estado, oidc):
    email = _email("desconhecida")
    oidc.pessoa("desconhecida", email=email)
    r = _entrar(TestClient(app), oidc, "desconhecida")
    assert r.status_code == 403 and _motivo(r) == "conta_inexistente"
    with estado.banco.conexao() as c:
        assert c.execute("SELECT 1 FROM usuarios WHERE email = %s", (email,)).fetchone() is None
    falha = _auditoria(estado, "sessao.entrar_sso")[0]
    assert falha["resultado"] == "negado" and falha["detalhe"]["motivo"] == "conta_inexistente"


def test_criar_contas_cria_usuario_comum_sem_senha(app, estado, oidc):
    estado.config.sso_criar_contas = True
    email = _email("nova")
    oidc.pessoa("nova", email=email, nome="Nova Pessoa")
    nav = TestClient(app)
    assert _entrar(nav, oidc, "nova").status_code == 200
    eu = nav.get("/api/v1/eu").json()
    assert eu["email"] == email and eu["nome"] == "Nova Pessoa" and eu["papel"] == "usuario"
    with estado.banco.conexao() as c:
        assert c.execute("SELECT senha_hash FROM usuarios WHERE email = %s", (email,)).fetchone()["senha_hash"] is None
    assert TestClient(app).post("/api/v1/sessao", json={"email": email, "senha": "qualquer-coisa-123"}).status_code == 401
    assert _auditoria(estado, "usuario.criar")[0]["detalhe"] == {"papel": "usuario", "origem": "oidc"}


@pytest.mark.parametrize("ajuste,motivo", [
    ({"verificado": False}, "email_nao_verificado"),
    ({"email": None}, "sem_email"),
    ({"dominio": "outro.local"}, "dominio_nao_aceito"),
])
def test_email_precisa_ser_confiavel(app, estado, admin, oidc, ajuste, motivo):
    email = _email("duda")
    _conta(admin, email)
    if "dominio" in ajuste:
        estado.config.sso_dominios = ajuste["dominio"]
    oidc.pessoa("duda", email=ajuste.get("email", email), verificado=ajuste.get("verificado", True))
    nav = TestClient(app)
    r = _entrar(nav, oidc, "duda")
    assert r.status_code == 403 and _motivo(r) == motivo
    assert nav.get("/api/v1/eu").status_code == 401


def test_dominio_aceito_liga_normalmente(app, estado, admin, oidc):
    estado.config.sso_dominios = "exemplo.local, TESTE.local"
    email = _email("eva")
    _conta(admin, email)
    oidc.pessoa("eva", email=email)
    assert _entrar(TestClient(app), oidc, "eva").status_code == 200


def test_conta_desativada_nao_entra(app, admin, oidc):
    email = _email("fabio")
    conta = _conta(admin, email)
    oidc.pessoa("fabio", email=email)
    assert _entrar(TestClient(app), oidc, "fabio").status_code == 200
    assert admin.patch(f"/api/v1/usuarios/{conta['id']}", json={"ativo": False}).status_code == 200
    r = _entrar(TestClient(app), oidc, "fabio")
    assert r.status_code == 403 and _motivo(r) == "conta_inativa"


@pytest.mark.parametrize("adulteracao", [
    {"nonce": "nonce-de-outro-login-" + "x" * 20},
    {"aud": "outro-aplicativo"},
    {"aud": ["outro-aplicativo", "mais-um"]},
    {"iss": "https://sso.atacante.local/realms/escritorio"},
    {"exp": -600},
    {"iat": 3600},
    {"alg": "none"},
    {"alg": "HS256"},
    {"outra_chave": True},
    {"kid": "chave-que-nao-existe"},
    {"sem": ["nonce"]},
    {"sem": ["sub"]},
], ids=["nonce", "aud", "aud-lista", "iss", "expirado", "iat-futuro", "alg-none", "alg-hs256", "outra-chave", "kid",
        "sem-nonce", "sem-sub"])
def test_id_token_adulterado_e_recusado(app, estado, admin, oidc, adulteracao):
    email = _email("gil")
    _conta(admin, email)
    oidc.pessoa("gil", email=email)
    nav = TestClient(app)
    r = _entrar(nav, oidc, "gil", **adulteracao)
    assert r.status_code == 400 and _motivo(r) == "invalida", r.text
    assert "autospdf_sessao" not in r.cookies
    assert nav.get("/api/v1/eu").status_code == 401
    falha = _auditoria(estado, "sessao.entrar_sso")[0]
    assert falha["resultado"] == "falha" and falha["detalhe"]["motivo"] == "id_token_invalido"


def test_aud_com_varios_destinos_exige_azp(app, admin, oidc):
    email = _email("hugo")
    _conta(admin, email)
    oidc.pessoa("hugo", email=email)
    r = _entrar(TestClient(app), oidc, "hugo", aud=[oidc.client_id, "outro"], azp="outro")
    assert r.status_code == 400 and _motivo(r) == "invalida"
    assert _entrar(TestClient(app), oidc, "hugo", aud=[oidc.client_id, "outro"]).status_code == 200


def test_estado_e_de_uso_unico_e_do_mesmo_navegador(app, admin, oidc):
    email = _email("iris")
    _conta(admin, email)
    oidc.pessoa("iris", email=email)
    nav = TestClient(app)
    volta = oidc.consentir(_iniciar(nav), "iris")
    outro = TestClient(app)   # o retorno chega a um navegador que não começou o login (CSRF de login)
    r = outro.get("/api/v1/sso/oidc/retorno", params=volta, follow_redirects=False)
    assert r.status_code == 400 and _motivo(r) == "invalida"
    assert outro.get("/api/v1/eu").status_code == 401
    r = nav.get("/api/v1/sso/oidc/retorno", params=volta, follow_redirects=False)   # o estado já foi gasto
    assert r.status_code == 400 and _motivo(r) == "invalida"
    nav2 = TestClient(app)
    volta = oidc.consentir(_iniciar(nav2), "iris")
    assert nav2.get("/api/v1/sso/oidc/retorno", params=volta, follow_redirects=False).status_code == 200
    r = nav2.get("/api/v1/sso/oidc/retorno", params=volta, follow_redirects=False)
    assert r.status_code == 400 and _motivo(r) == "invalida"


def test_recusa_na_pagina_do_provedor(app, oidc):
    nav = TestClient(app)
    r = nav.get("/api/v1/sso/oidc/retorno", params=oidc.recusar(_iniciar(nav)), follow_redirects=False)
    assert r.status_code == 400 and _motivo(r) == "recusada"


def test_provedor_fora_do_ar(app, estado, admin, oidc):
    email = _email("joao")
    _conta(admin, email)
    oidc.pessoa("joao", email=email)
    nav = TestClient(app)
    url = _iniciar(nav)
    volta = oidc.consentir(url, "joao")
    oidc.fora_do_ar = True
    r = nav.get("/api/v1/sso/oidc/retorno", params=volta, follow_redirects=False)
    assert r.status_code == 502 and _motivo(r) == "falha"


def test_provedor_fora_do_ar_ao_comecar(app, oidc):
    oidc.fora_do_ar = True
    r = TestClient(app).get("/api/v1/sso/oidc/entrar", follow_redirects=False)
    assert r.status_code == 502 and _motivo(r) == "falha"


def test_rotacao_de_chaves_do_provedor(app, admin, oidc):
    email = _email("lia")
    _conta(admin, email)
    oidc.pessoa("lia", email=email)
    assert _entrar(TestClient(app), oidc, "lia").status_code == 200
    antes = oidc.pedidos.count("/realms/escritorio/protocol/openid-connect/certs")
    oidc.rotacionar()
    assert _entrar(TestClient(app), oidc, "lia").status_code == 200
    assert oidc.pedidos.count("/realms/escritorio/protocol/openid-connect/certs") == antes + 1
    assert oidc.pedidos.count("/realms/escritorio/.well-known/openid-configuration") == 1   # descoberta em cache


def test_descoberta_de_outro_emissor_e_recusada(app, oidc):
    oidc.descoberta_extra = {"issuer": "https://sso.atacante.local/realms/escritorio"}
    r = TestClient(app).get("/api/v1/sso/oidc/entrar", follow_redirects=False)
    assert r.status_code == 502 and _motivo(r) == "falha"


def test_emissor_sem_https_fica_desligado(app, estado, oidc):
    estado.config.oidc_emissor = "http://sso.teste.local/realms/escritorio"
    assert TestClient(app).get("/api/v1/sso/provedores").json()["provedores"] == []
    estado.config.oidc_emissor = "http://localhost:18080/realms/autospdf"   # na própria máquina, aceito para testes
    assert [p["id"] for p in TestClient(app).get("/api/v1/sso/provedores").json()["provedores"]] == ["oidc"]


def test_login_com_senha_so_para_administracao_quando_exclusivo(app, estado, admin, oidc):
    email = _email("mara")
    conta = _conta(admin, email)
    usuario = TestClient(app)
    r = usuario.post("/api/v1/sessao", json={"email": email, "senha": conta["senha_inicial"]})
    assert r.status_code == 200
    estado.config.sso_exclusivo = True
    assert TestClient(app).get("/api/v1/sso/provedores").json()["senha"] == "admin"
    r = TestClient(app).post("/api/v1/sessao", json={"email": email, "senha": conta["senha_inicial"]})
    assert r.status_code == 403 and r.json()["erro"]["codigo"] == "login_senha_desativado"
    r = TestClient(app).post("/api/v1/sessao", json={"email": email, "senha": "senha-errada-123"})
    assert r.status_code == 401   # sem a senha certa, nada revela o tipo da conta
    r = TestClient(app).post("/api/v1/sessao", json={"email": "admin@teste.local", "senha": admin.senha})
    assert r.status_code == 200   # acesso de emergência da administração


def test_administracao_ve_e_desfaz_a_ligacao(app, estado, admin, oidc, pdfs, monkeypatch):
    email = _email("nina")
    conta = _conta(admin, email)
    oidc.pessoa("nina", email=email)
    nina = TestClient(app)
    assert _entrar(nina, oidc, "nina").status_code == 200
    u = next(x for x in admin.get("/api/v1/usuarios").json()["usuarios"] if x["id"] == conta["id"])
    assert u["login_unico"] == ["oidc"] and u["tem_senha"] is False
    monkeypatch.setattr(estado.config, "exigir_verificacao_link", False)
    h = {"X-CSRF-Token": nina.cookies["autospdf_csrf"]}
    doc = nina.post("/api/v1/arquivos", headers=h, files={"arquivo": ("sso.pdf", pdfs["anexo.pdf"], "application/pdf")})
    assert doc.status_code == 201, doc.text
    link = nina.post(f"/api/v1/arquivos/{doc.json()['id']}/compartilhamentos", headers=h, json={"tipo": "link"})
    assert link.status_code == 201, link.text
    outro_doc = admin.enviar("administracao.pdf", pdfs["anexo.pdf"])
    outro = admin.post(f"/api/v1/arquivos/{outro_doc.json()['id']}/compartilhamentos", json={"tipo": "link"})
    assert outro.status_code == 201, outro.text
    anonimo = TestClient(app)
    assert anonimo.get(link.json()["url"]).status_code == 200
    assert anonimo.get(outro.json()["url"]).status_code == 200
    r = admin.delete(f"/api/v1/usuarios/{conta['id']}/login-unico")
    assert r.status_code == 200 and r.json() == {"removidas": 1}
    assert anonimo.get(link.json()["url"]).status_code == 404
    assert anonimo.get(outro.json()["url"]).status_code == 200
    assert _auditoria(estado, "usuario.desligar_identidade")[0]["detalhe"] == {"removidas": 1, "links_revogados": 1}
    u = next(x for x in admin.get("/api/v1/usuarios").json()["usuarios"] if x["id"] == conta["id"])
    assert u["login_unico"] == []
    token_atrasado = f"atrasado-{uuid.uuid4()}"
    with estado.banco.conexao() as c:
        assert c.execute("SELECT count(*) AS n FROM identidades_sso WHERE usuario_id = %s", (conta["id"],)).fetchone()["n"] == 0
        c.execute("""INSERT INTO compartilhamentos
                     (id, documento_id, tipo, link_hash, versao_id, expira_em, criado_por, papel)
                     VALUES (%s, %s, 'link', %s, %s, now() + interval '1 hour', %s, 'leitor')""",
                  (uuid.uuid4(), doc.json()["id"], seguranca.hash_token(token_atrasado),
                   doc.json()["versao_atual"]["id"], conta["id"]))
    assert anonimo.get(f"/l/{token_atrasado}").status_code == 200
    assert admin.delete(f"/api/v1/usuarios/{conta['id']}/login-unico").json() == {"removidas": 0}
    assert anonimo.get(f"/l/{token_atrasado}").status_code == 404
    assert anonimo.get(outro.json()["url"]).status_code == 200
    assert _auditoria(estado, "usuario.desligar_identidade")[0]["detalhe"] == {"removidas": 0, "links_revogados": 1}


def test_arquivos_vazios_da_implantacao_deixam_o_login_unico_desligado(tmp_path, monkeypatch):
    """No compose cada arquivo do login único é um segredo montado; vazio = desligado (não pode quebrar o TLS)."""
    from autospdf import config as modulo

    vazios = {}
    for nome in ("OIDC_CLIENT_SECRET", "SAML_IDP_CERT", "SAML_SP_CHAVE", "SAML_SP_CERT", "SSO_CA"):
        arq = tmp_path / nome.lower()
        arq.write_text("", encoding="utf-8")
        vazios[nome] = arq
        monkeypatch.setenv(f"AUTOSPDF_{nome}" if nome == "SSO_CA" else f"AUTOSPDF_{nome}_ARQUIVO", str(arq))
    c = modulo.carregar()
    assert (c.oidc_client_secret, c.saml_idp_cert, c.saml_sp_chave, c.saml_sp_cert, c.sso_ca) == ("", "", "", "", "")
    vazios["SSO_CA"].write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    assert modulo.carregar().sso_ca == str(vazios["SSO_CA"])


def test_primeiro_login_unico_encerra_sessao_aberta_com_a_senha_provisoria(app, admin, oidc):
    email = _email("vera")
    conta = _conta(admin, email)
    quem_viu_a_senha = TestClient(app)
    assert quem_viu_a_senha.post("/api/v1/sessao", json={"email": email, "senha": conta["senha_inicial"]}).status_code == 200
    oidc.pessoa("vera", email=email)
    nav = TestClient(app)
    assert _entrar(nav, oidc, "vera").status_code == 200
    assert nav.get("/api/v1/eu").status_code == 200
    assert quem_viu_a_senha.get("/api/v1/eu").status_code == 401
