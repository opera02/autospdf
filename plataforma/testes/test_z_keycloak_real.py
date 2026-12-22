"""Login único contra um Keycloak real (SSO-01 OIDC e SSO-02 SAML).

A instância é criada por `python scripts/keycloak_teste.py subir` (imagem oficial, banco interno vazio, só em
127.0.0.1) e removida por `... descer`. Sem ela no ar, os testes são pulados. O teste faz o papel do navegador no
Keycloak (abre a página de login e envia usuário e senha das contas de teste); do lado do AutosPDF, tudo passa pelas
rotas de verdade, e a troca do código, as chaves e a descoberta vão ao Keycloak pela rede, sem simulação.
"""

from __future__ import annotations

import html
import json
import re
import ssl
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

AMBIENTE = Path(__file__).resolve().parents[2] / "build" / "dev" / "keycloak-teste" / "ambiente.json"
CAMPOS = ("oidc_emissor", "oidc_client_id", "oidc_client_secret", "oidc_nome", "saml_idp_entidade", "saml_idp_url", "saml_idp_cert",
          "saml_sp_entidade", "saml_sp_chave", "saml_sp_cert", "saml_nome", "sso_criar_contas", "sso_dominios", "sso_exclusivo",
          "sso_ca", "saml_email_confiavel", "saml_atributo_id")


def _ambiente() -> dict | None:
    try:
        amb = json.loads(AMBIENTE.read_text(encoding="utf-8"))
        amb["segredo"] = Path(amb["oidc"]["segredo_arquivo"]).read_text(encoding="utf-8").strip()
        amb["senhas"] = json.loads(Path(amb["senhas_arquivo"]).read_text(encoding="utf-8"))
        for k in ("idp_cert", "sp_chave", "sp_cert"):
            amb["saml"][k] = Path(amb["saml"][f"{k}_arquivo"]).read_text(encoding="utf-8")
        httpx.get(f"{amb['oidc']['emissor']}/.well-known/openid-configuration", timeout=5).raise_for_status()
        return amb
    except (OSError, ValueError, KeyError, httpx.HTTPError):
        return None


AMB = _ambiente()
pytestmark = pytest.mark.skipif(AMB is None, reason="Keycloak de teste fora do ar (scripts/keycloak_teste.py subir)")


@pytest.fixture()
def kc(estado, admin):
    cfg = estado.config
    antes = {k: getattr(cfg, k) for k in CAMPOS}
    cfg.oidc_emissor, cfg.oidc_client_id, cfg.oidc_client_secret = AMB["oidc"]["emissor"], AMB["oidc"]["client_id"], AMB["segredo"]
    cfg.oidc_nome, cfg.saml_nome = "Keycloak", "Keycloak (SAML)"
    cfg.saml_email_confiavel = True   # o realm de teste não deixa a pessoa trocar o próprio e-mail
    s = AMB["saml"]
    cfg.saml_idp_entidade, cfg.saml_idp_url, cfg.saml_idp_cert = s["idp_entidade"], s["idp_url"], s["idp_cert"]
    cfg.saml_sp_entidade, cfg.saml_sp_chave, cfg.saml_sp_cert = s["sp_entidade"], s["sp_chave"], s["sp_cert"]
    cfg.sso_criar_contas, cfg.sso_dominios, cfg.sso_exclusivo, cfg.sso_ca = False, "", False, ""
    estado.transporte_sso = None   # rede de verdade
    estado.cache_sso.limpar()
    existentes = {u["email"] for u in admin.get("/api/v1/usuarios").json()["usuarios"]}
    for conta in AMB["contas"].values():
        if conta["email"] not in existentes:
            assert admin.post("/api/v1/usuarios", json={"nome": conta["login"], "email": conta["email"]}).status_code == 201
    try:
        yield AMB
    finally:
        for k, v in antes.items():
            setattr(cfg, k, v)
        estado.cache_sso.limpar()
        with estado.banco.conexao() as c:
            for t in ("identidades_sso", "fluxos_sso", "bilhetes_sso", "assercoes_sso"):
                c.execute(f"DELETE FROM {t}")


def _relativo(url: str) -> str:
    u = urlparse(url)
    assert u.netloc == "testserver", url
    return u.path + (f"?{u.query}" if u.query else "")


def _destino(r: httpx.Response) -> str:
    m = re.search(r'http-equiv="refresh" content="0;url=([^"]+)"', r.text)
    assert m, r.text[:500]
    return html.unescape(m.group(1))


def _motivo(r: httpx.Response) -> str | None:
    m = re.search(r"[?&]motivo=([a-z_]+)", _destino(r))
    return m.group(1) if m else None


def _keycloak(url: str, conta: str, *, verify=True) -> httpx.Response:
    """Faz o papel do navegador no Keycloak: abre a página de login e envia usuário e senha da conta de teste."""
    with httpx.Client(timeout=30, follow_redirects=False, verify=verify) as nav:
        r = nav.get(url)
        assert r.status_code == 200, r.text[:500]
        for cookie in nav.cookies.jar:   # como os navegadores: 127.0.0.1 conta como origem segura para cookies Secure
            if cookie.domain in ("127.0.0.1", "localhost", "localhost.local"):
                cookie.secure = False
        acao = re.search(r'<form id="kc-form-login"[^>]*action="([^"]+)"', r.text)
        assert acao, "página de login do Keycloak não reconhecida"
        login = AMB["contas"][conta]["login"]
        return nav.post(html.unescape(acao.group(1)), data={"username": login, "password": AMB["senhas"][login], "credentialId": ""})


def _formulario_saml(r: httpx.Response) -> tuple[str, dict]:
    assert r.status_code == 200, r.text[:500]
    acao = re.search(r'<form[^>]*action="([^"]+)"', r.text)
    valor = re.search(r'name="SAMLResponse" value="([^"]+)"', r.text)
    assert acao and valor, r.text[:500]
    return html.unescape(acao.group(1)), {"SAMLResponse": html.unescape(valor.group(1))}


def _identidades(estado, email: str) -> list[dict]:
    with estado.banco.conexao() as c:
        return c.execute("""SELECT i.protocolo, i.emissor, i.sujeito FROM identidades_sso i JOIN usuarios u ON u.id = i.usuario_id
                            WHERE u.email = %s ORDER BY i.protocolo""", (email,)).fetchall()


# ------------------------------------------------------------------ OIDC
def _entrar_oidc(app, conta: str, *, verify=True) -> tuple[TestClient, httpx.Response]:
    nav = TestClient(app)
    r = nav.get("/api/v1/sso/oidc/entrar", follow_redirects=False)
    assert r.status_code == 302, r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["client_id"] == [AMB["oidc"]["client_id"]] and q["nonce"]
    kc = _keycloak(r.headers["location"], conta, verify=verify)
    assert kc.status_code == 302, kc.text[:500]
    return nav, nav.get(_relativo(kc.headers["location"]), follow_redirects=False)


def test_oidc_com_keycloak_real(app, estado, kc):
    email = AMB["contas"]["verificado"]["email"]
    nav, r = _entrar_oidc(app, "verificado")
    assert r.status_code == 200 and _destino(r) == "/", r.text[:500]
    assert nav.get("/api/v1/eu").json()["email"] == email
    ident = _identidades(estado, email)
    assert [(i["protocolo"], i["emissor"]) for i in ident] == [("oidc", AMB["oidc"]["emissor"])]
    # segundo login: a mesma conta, pela identidade já ligada (sujeito estável do Keycloak)
    nav2, r = _entrar_oidc(app, "verificado")
    assert nav2.get("/api/v1/eu").json()["email"] == email and _identidades(estado, email) == ident


def test_oidc_keycloak_email_nao_verificado(app, kc):
    nav, r = _entrar_oidc(app, "nao_verificado")
    assert r.status_code == 403 and _motivo(r) == "email_nao_verificado"
    assert nav.get("/api/v1/eu").status_code == 401


def test_oidc_keycloak_por_https_com_a_ca_do_escritorio(app, estado, kc):
    estado.config.oidc_emissor = AMB["oidc"]["emissor_https"]
    # sem a CA configurada, o TLS do provedor não é aceito e o login nem começa
    r = TestClient(app).get("/api/v1/sso/oidc/entrar", follow_redirects=False)
    assert r.status_code != 302 and _motivo(r) == "falha"
    estado.config.sso_ca = AMB["oidc"]["ca"]
    estado.cache_sso.limpar()
    nav, r = _entrar_oidc(app, "verificado", verify=ssl.create_default_context(cafile=AMB["oidc"]["ca"]))
    assert r.status_code == 200 and _destino(r) == "/", r.text[:500]
    assert nav.get("/api/v1/eu").json()["email"] == AMB["contas"]["verificado"]["email"]


# ------------------------------------------------------------------ SAML
def _pedido_saml(app) -> tuple[TestClient, str]:
    nav = TestClient(app)
    r = nav.get("/api/v1/sso/saml/entrar", follow_redirects=False)
    assert r.status_code == 302, r.text
    return nav, r.headers["location"]


def test_saml_com_keycloak_real(app, estado, kc):
    email = AMB["contas"]["verificado"]["email"]
    nav, url = _pedido_saml(app)
    q = parse_qs(urlparse(url).query)
    assert "Signature" in q and q["SigAlg"] == ["http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"]
    acs, form = _formulario_saml(_keycloak(url, "verificado"))
    r = nav.post(_relativo(acs), data=form, follow_redirects=False)
    assert r.status_code == 200, r.text[:500]
    r = nav.get(_destino(r), follow_redirects=False)
    assert r.status_code == 200 and _destino(r) == "/"
    assert nav.get("/api/v1/eu").json()["email"] == email
    assert [(i["protocolo"], i["emissor"], i["sujeito"]) for i in _identidades(estado, email)] == [("saml", AMB["saml"]["idp_entidade"], email)]
    # a mesma resposta não abre outra sessão
    outro, _ = _pedido_saml(app)
    r = outro.post(_relativo(acs), data=form, follow_redirects=False)
    assert r.status_code == 400 and _motivo(r) == "invalida"
    assert outro.get("/api/v1/eu").status_code == 401


def test_keycloak_recusa_pedido_saml_sem_assinatura(app, estado, kc):
    """O cliente SAML do realm exige o pedido assinado: confirma que o login acima passou pela assinatura do AutosPDF."""
    estado.config.saml_sp_chave = ""
    _, url = _pedido_saml(app)
    assert "Signature=" not in url
    r = httpx.get(url, timeout=30)
    assert r.status_code == 400 and 'id="kc-form-login"' not in r.text
