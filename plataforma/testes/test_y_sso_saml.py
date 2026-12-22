"""Login único por SAML 2.0 (SSO-02), contra o provedor simulado de sso_simulado.py.

O teste com um provedor real (Keycloak local) fica em test_z_keycloak_real.py.
"""

from __future__ import annotations

import html
import re
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from lxml import etree

from sso_simulado import PERSISTENTE_FMT, TRANSIENTE_FMT, SAMLSimulado, certificado_autoassinado, _pem_chave

CAMPOS = ("saml_idp_entidade", "saml_idp_url", "saml_idp_cert", "saml_sp_entidade", "saml_sp_chave", "saml_sp_cert",
          "saml_nome", "sso_criar_contas", "sso_dominios", "sso_exclusivo", "saml_email_confiavel", "saml_atributo_id")
ACS = "http://testserver/api/v1/sso/saml/acs"
SP = "http://testserver/api/v1/sso/saml/metadados"


@pytest.fixture()
def saml(estado):
    sim = SAMLSimulado()
    chave_sp, cert_sp = certificado_autoassinado("autospdf-sp-teste")
    cfg = estado.config
    antes = {k: getattr(cfg, k) for k in CAMPOS}
    cfg.saml_idp_entidade, cfg.saml_idp_url, cfg.saml_idp_cert = sim.entidade, sim.url, sim.cert_pem
    cfg.saml_sp_chave, cfg.saml_sp_cert = _pem_chave(chave_sp), cert_sp
    cfg.saml_nome = "Entra ID do escritório"
    cfg.saml_email_confiavel = True   # o provedor de teste só emite e-mails conferidos
    sim.cert_sp = cert_sp
    try:
        yield sim
    finally:
        for k, v in antes.items():
            setattr(cfg, k, v)
        with estado.banco.conexao() as c:
            for t in ("identidades_sso", "fluxos_sso", "bilhetes_sso", "assercoes_sso"):
                c.execute(f"DELETE FROM {t}")


def _email(prefixo: str) -> str:
    return f"{prefixo}.{uuid.uuid4().hex[:8]}@teste.local"


def _conta(admin, email: str) -> dict:
    r = admin.post("/api/v1/usuarios", json={"nome": "Pessoa SAML", "email": email})
    assert r.status_code == 201, r.text
    return r.json()


def _destino(r: httpx.Response) -> str:
    m = re.search(r'http-equiv="refresh" content="0;url=([^"]+)"', r.text)
    assert m, r.text
    return html.unescape(m.group(1))


def _motivo(r: httpx.Response) -> str | None:
    m = re.search(r"[?&]motivo=([a-z_]+)", _destino(r))
    return m.group(1) if m else None


def _iniciar(nav: TestClient) -> str:
    r = nav.get("/api/v1/sso/saml/entrar", follow_redirects=False)
    assert r.status_code == 302, r.text
    return r.headers["location"]


def _acs(nav: TestClient, sim: SAMLSimulado, login: str, **ad) -> httpx.Response:
    return nav.post("/api/v1/sso/saml/acs", data=sim.responder(_iniciar(nav), login, **ad), follow_redirects=False)


def _entrar(nav: TestClient, sim: SAMLSimulado, login: str, **ad) -> httpx.Response:
    r = _acs(nav, sim, login, **ad)
    if r.status_code != 200:
        return r
    destino = _destino(r)
    assert destino.startswith("/api/v1/sso/saml/concluir?bilhete="), destino
    return nav.get(destino, follow_redirects=False)


def _auditoria(estado, acao: str) -> list[dict]:
    with estado.banco.conexao() as c:
        return c.execute("SELECT * FROM auditoria WHERE acao = %s ORDER BY id DESC", (acao,)).fetchall()


def test_saml_desligado_por_padrao(app):
    nav = TestClient(app)
    r = nav.get("/api/v1/sso/saml/entrar", follow_redirects=False)
    assert r.status_code == 404 and r.json()["erro"]["codigo"] == "sso_desativado"
    assert nav.get("/api/v1/sso/saml/metadados").status_code == 404
    assert nav.post("/api/v1/sso/saml/acs", data={"SAMLResponse": "eA=="}, follow_redirects=False).status_code == 400


def test_metadados_do_aplicativo(app, saml, estado):
    r = TestClient(app).get("/api/v1/sso/saml/metadados")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/samlmetadata+xml")
    raiz = etree.fromstring(r.content)
    md = "urn:oasis:names:tc:SAML:2.0:metadata"
    assert raiz.get("entityID") == SP
    sp = raiz.find(f"{{{md}}}SPSSODescriptor")
    assert sp.get("AuthnRequestsSigned") == "true" and sp.get("WantAssertionsSigned") == "true"
    acs = sp.find(f"{{{md}}}AssertionConsumerService")
    assert acs.get("Location") == ACS and acs.get("Binding") == "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
    cert = raiz.findtext(".//{http://www.w3.org/2000/09/xmldsig#}X509Certificate")
    assert cert and cert.strip() in estado.config.saml_sp_cert.replace("\n", "")
    assert "PRIVATE" not in r.text


def test_provedores_lista_o_saml(app, saml):
    assert TestClient(app).get("/api/v1/sso/provedores").json()["provedores"] == [
        {"id": "saml", "nome": "Entra ID do escritório", "url": "/api/v1/sso/saml/entrar"}]


def test_login_saml_liga_a_conta_e_entra(app, estado, admin, saml):
    email = _email("sara")
    conta = _conta(admin, email)
    saml.pessoa("sara", email=email, nome="Sara SAML")
    nav = TestClient(app)
    url = _iniciar(nav)
    pedido = saml.ler_pedido(url)
    assert pedido["acs"] == ACS and pedido["emissor"] == SP and pedido["destino"] == saml.url and pedido["assinado"]
    assert pedido["binding"] == "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
    r = nav.post("/api/v1/sso/saml/acs", data=saml.responder(url, "sara"), follow_redirects=False)
    assert r.status_code == 200, r.text
    assert "autospdf_sessao" not in r.cookies   # a sessão só sai na navegação do próprio site
    assert email not in r.text.lower()
    r = nav.get(_destino(r), follow_redirects=False)
    assert r.status_code == 200 and _destino(r) == "/"
    eu = nav.get("/api/v1/eu").json()
    assert eu["id"] == conta["id"] and eu["deve_trocar_senha"] is False
    lig = _auditoria(estado, "usuario.ligar_identidade")[0]
    assert lig["detalhe"]["protocolo"] == "saml" and str(lig["objeto_id"]) == conta["id"]
    ent = next(a for a in _auditoria(estado, "sessao.entrar") if a["resultado"] == "sucesso")
    assert ent["detalhe"] == {"metodo": "saml"} and str(ent["objeto_id"]) == conta["id"]
    # segunda vez: pela identidade já ligada
    nav2 = TestClient(app)
    assert _entrar(nav2, saml, "sara").status_code == 200
    assert nav2.get("/api/v1/eu").json()["id"] == conta["id"]


@pytest.mark.parametrize("assinar", ["resposta", "ambos"])
def test_resposta_assinada_por_inteiro_tambem_vale(app, admin, saml, assinar):
    email = _email("tina")
    _conta(admin, email)
    saml.pessoa("tina", email=email)
    nav = TestClient(app)
    assert _entrar(nav, saml, "tina", assinar=assinar).status_code == 200
    assert nav.get("/api/v1/eu").status_code == 200


@pytest.mark.parametrize("ad", [
    {"assinar": "nenhum"},
    {"outra_chave": True},
    {"trocar_nameid": "outra.pessoa@teste.local"},
    {"audiencia": "https://outro-aplicativo.local"},
    {"destinatario": "https://outro-aplicativo.local/acs"},
    {"em_resposta_a": "_pedido_que_nao_existe"},
    {"validade": -300},
    {"inicio": 600},
    {"emissor": "https://sso.atacante.local/realms/escritorio"},
    {"cifrada": True},
    {"sem_assercao": True},
    {"doctype": True},
], ids=["sem-assinatura", "outra-chave", "nameid-alterado", "audiencia", "destinatario", "pedido-alheio", "expirada",
        "ainda-nao-valida", "emissor", "cifrada", "sem-assercao", "doctype"])
def test_resposta_adulterada_e_recusada(app, estado, admin, saml, ad):
    email = _email("ugo")
    _conta(admin, email)
    saml.pessoa("ugo", email=email)
    nav = TestClient(app)
    r = _acs(nav, saml, "ugo", **ad)
    assert r.status_code == 400 and _motivo(r) == "invalida", r.text
    assert nav.get("/api/v1/eu").status_code == 401
    assert _auditoria(estado, "sessao.entrar_sso")[0]["resultado"] == "falha"


@pytest.mark.parametrize("local", ["advice", "extensoes"])
def test_assercao_embrulhada_nao_entra_na_conta_da_vitima(app, admin, saml, local):
    vitima = _email("vitima")
    _conta(admin, vitima)
    atacante = _email("atacante")
    _conta(admin, atacante)
    saml.pessoa("atacante", email=atacante)
    nav = TestClient(app)
    r = _acs(nav, saml, "atacante", xsw=vitima, xsw_local=local)
    assert r.status_code == 400 and _motivo(r) == "invalida"
    assert nav.get("/api/v1/eu").status_code == 401


def test_comentario_no_nameid_nao_entra_na_conta_da_vitima(app, estado, admin, saml):
    vitima = _email("vitima")
    vit = _conta(admin, vitima)
    saml.pessoa("atacante", email=None, nameid=vitima + ".atacante.local")
    nav = TestClient(app)
    r = _entrar(nav, saml, "atacante", comentario_nameid=(vitima, ".atacante.local"))
    assert r.status_code in (400, 403)
    eu = nav.get("/api/v1/eu")
    assert eu.status_code == 401 or eu.json()["id"] != vit["id"]


def test_falha_no_provedor_vira_recusa(app, admin, saml):
    email = _email("vera")
    _conta(admin, email)
    saml.pessoa("vera", email=email)
    r = _acs(TestClient(app), saml, "vera", status="urn:oasis:names:tc:SAML:2.0:status:Responder")
    assert r.status_code == 400 and _motivo(r) == "recusada"


def test_resposta_repetida_e_recusada(app, admin, saml):
    email = _email("wagner")
    _conta(admin, email)
    saml.pessoa("wagner", email=email)
    nav = TestClient(app)
    dados = saml.responder(_iniciar(nav), "wagner")
    r = nav.post("/api/v1/sso/saml/acs", data=dados, follow_redirects=False)
    assert r.status_code == 200
    assert nav.get(_destino(r), follow_redirects=False).status_code == 200
    outro = TestClient(app)
    _iniciar(outro)   # um login novo não ressuscita a resposta antiga
    r = outro.post("/api/v1/sso/saml/acs", data=dados, follow_redirects=False)
    assert r.status_code == 400 and _motivo(r) == "invalida"
    assert outro.get("/api/v1/eu").status_code == 401


def test_bilhete_so_vale_no_navegador_que_comecou(app, admin, saml):
    email = _email("xena")
    _conta(admin, email)
    saml.pessoa("xena", email=email)
    nav = TestClient(app)
    r = _acs(nav, saml, "xena")
    assert r.status_code == 200
    destino = _destino(r)
    outro = TestClient(app)   # resposta de login levada a outro navegador (CSRF de login)
    r = outro.get(destino, follow_redirects=False)
    assert r.status_code == 400 and _motivo(r) == "invalida"
    assert outro.get("/api/v1/eu").status_code == 401
    r = nav.get(destino, follow_redirects=False)   # o bilhete já foi gasto
    assert r.status_code == 400 and _motivo(r) == "invalida"


@pytest.mark.parametrize("identidade_ja_ausente", [False, True], ids=["ligada", "ja-ausente"])
def test_desfazer_login_unico_invalida_bilhete_pendente(app, estado, admin, saml, identidade_ja_ausente):
    email = _email("bilhete-revogado")
    conta = _conta(admin, email)
    saml.pessoa("bilhete-revogado", email=email)
    nav = TestClient(app)
    destino = _destino(_acs(nav, saml, "bilhete-revogado"))
    if identidade_ja_ausente:
        with estado.banco.conexao() as c:
            c.execute("DELETE FROM identidades_sso WHERE usuario_id = %s", (conta["id"],))
    r = admin.delete(f"/api/v1/usuarios/{conta['id']}/login-unico")
    assert r.status_code == 200 and r.json() == {"removidas": 0 if identidade_ja_ausente else 1}
    r = nav.get(destino, follow_redirects=False)
    assert r.status_code == 400 and _motivo(r) == "invalida"
    assert nav.get("/api/v1/eu").status_code == 401
    novo = TestClient(app)
    assert _entrar(novo, saml, "bilhete-revogado").status_code == 200
    assert novo.get("/api/v1/eu").json()["id"] == conta["id"]


def test_bilhete_de_geracao_anterior_nao_abre_sessao(app, estado, admin, saml):
    email = _email("bilhete-antigo")
    conta = _conta(admin, email)
    saml.pessoa("bilhete-antigo", email=email)
    nav = TestClient(app)
    destino = _destino(_acs(nav, saml, "bilhete-antigo"))
    with estado.banco.conexao() as c:
        antigo = c.execute("SELECT * FROM bilhetes_sso WHERE usuario_id = %s", (conta["id"],)).fetchone()
    assert admin.delete(f"/api/v1/usuarios/{conta['id']}/login-unico").status_code == 200
    with estado.banco.conexao() as c:
        atual = c.execute("SELECT geracao_autenticacao FROM usuarios WHERE id = %s", (conta["id"],)).fetchone()
        assert atual["geracao_autenticacao"] == antigo["geracao_autenticacao"] + 1
        c.execute("""INSERT INTO bilhetes_sso
                        (bilhete_hash, navegador_hash, usuario_id, protocolo, geracao_autenticacao, expira_em)
                     VALUES (%s, %s, %s, %s, %s, %s)""",
                  tuple(antigo[k] for k in ("bilhete_hash", "navegador_hash", "usuario_id", "protocolo",
                                            "geracao_autenticacao", "expira_em")))
    r = nav.get(destino, follow_redirects=False)
    assert r.status_code == 400 and _motivo(r) == "invalida"
    assert nav.get("/api/v1/eu").status_code == 401


def test_pedido_sem_assinatura_quando_nao_ha_chave(app, estado, admin, saml):
    estado.config.saml_sp_chave = estado.config.saml_sp_cert = ""
    saml.cert_sp = None
    md = TestClient(app).get("/api/v1/sso/saml/metadados")
    assert 'AuthnRequestsSigned="false"' in md.text
    email = _email("yara")
    _conta(admin, email)
    saml.pessoa("yara", email=email)
    nav = TestClient(app)
    url = _iniciar(nav)
    assert "Signature=" not in url and "SigAlg=" not in url
    r = nav.post("/api/v1/sso/saml/acs", data=saml.responder(url, "yara"), follow_redirects=False)
    assert nav.get(_destino(r), follow_redirects=False).status_code == 200


def test_nameid_transiente_usa_o_email_como_sujeito(app, admin, saml):
    email = _email("zeca")
    conta = _conta(admin, email)
    p = saml.pessoa("zeca", email=email, nameid="_t" + uuid.uuid4().hex, formato=TRANSIENTE_FMT)
    assert _entrar(TestClient(app), saml, "zeca").status_code == 200
    p["nameid"] = "_t" + uuid.uuid4().hex   # outro login, outro identificador temporário
    nav = TestClient(app)
    assert _entrar(nav, saml, "zeca").status_code == 200
    assert nav.get("/api/v1/eu").json()["id"] == conta["id"]


def test_sem_email_nao_entra(app, saml):
    saml.pessoa("anon", email=None, nameid="usuario-sem-email")
    r = _entrar(TestClient(app), saml, "anon")
    assert r.status_code == 403 and _motivo(r) == "sem_email"


# ------------------------------------------------------------------ em quem confiar pelo e-mail
def test_email_do_saml_so_liga_conta_se_a_administracao_confirmar(app, estado, admin, saml):
    """O SAML não diz se o e-mail foi conferido: num provedor em que a pessoa edita o próprio e-mail, bastaria declarar o
    de outra para entrar na conta dela. A primeira ligação depende de a administração declarar que confia."""
    estado.config.saml_email_confiavel = False
    email = _email("alvo")
    conta = _conta(admin, email)
    saml.pessoa("intruso", email=email, nameid="intruso-1", formato=PERSISTENTE_FMT)
    nav = TestClient(app)
    r = _entrar(nav, saml, "intruso")
    assert r.status_code == 403 and _motivo(r) == "email_nao_verificado"
    assert nav.get("/api/v1/eu").status_code == 401
    estado.config.sso_criar_contas = True   # também não cria conta com um e-mail que ninguém conferiu
    saml.pessoa("nova", email=_email("nova"), nameid="nova-1", formato=PERSISTENTE_FMT)
    r = _entrar(TestClient(app), saml, "nova")
    assert r.status_code == 403 and _motivo(r) == "email_nao_verificado"
    with estado.banco.conexao() as c:
        assert c.execute("SELECT count(*) AS n FROM identidades_sso WHERE usuario_id::text = %s", (conta["id"],)).fetchone()["n"] == 0


def test_atributo_de_identificacao_separa_quem_herda_o_email(app, estado, admin, saml):
    """NameID de e-mail: com AUTOSPDF_SAML_ATRIBUTO_ID, quem recebe o e-mail de outra pessoa não entra na conta dela."""
    estado.config.saml_atributo_id = "Matricula"
    email = _email("reuso")
    _conta(admin, email)
    saml.pessoa("antiga", email=email, matricula="1001")
    assert _entrar(TestClient(app), saml, "antiga").status_code == 200
    saml.pessoa("herdeira", email=email, matricula="2002")
    nav = TestClient(app)
    r = _entrar(nav, saml, "herdeira")
    assert r.status_code == 403 and _motivo(r) == "conta_ja_ligada"
    assert nav.get("/api/v1/eu").status_code == 401


def test_sem_o_atributo_de_identificacao_configurado_nao_entra(app, estado, admin, saml):
    estado.config.saml_atributo_id = "matricula"
    email = _email("semid")
    _conta(admin, email)
    saml.pessoa("semid", email=email)
    r = _entrar(TestClient(app), saml, "semid")
    assert r.status_code == 403 and _motivo(r) == "sem_identificador"
