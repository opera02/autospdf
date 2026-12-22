"""O que precisa deixar de valer quando o login único é desfeito ou a senha é redefinida, inclusive com pedidos ao mesmo
tempo (ADR 72). Desfazer a ligação é a resposta a "a pessoa errada entrou nesta conta": o que ela deixou aberto para
voltar, para fora ou em nome da conta não pode continuar valendo.
"""

from __future__ import annotations

import threading
import uuid

import pytest
from fastapi.testclient import TestClient

from autospdf import contas as regras_contas
from autospdf import seguranca, sso
from test_y_scim import ClienteSCIM, scim  # noqa: F401  (fixture)
from test_y_sso_oidc import _entrar as _entrar_oidc
from test_y_sso_oidc import oidc  # noqa: F401  (fixture)
from test_y_sso_saml import _acs, _conta as _conta_sso, _destino, _email, _entrar as _entrar_saml, _motivo, saml  # noqa: F401
from test_w_nuvens import _conectar, provedores  # noqa: F401  (fixture)
from test_z_auditoria_acesso import _conta, _doc


def _ligar(estado, u) -> None:
    with estado.banco.conexao() as c:
        c.execute("""INSERT INTO identidades_sso (usuario_id, protocolo, emissor, sujeito, criado_em)
                     VALUES (%s, 'oidc', 'https://provedor.teste', %s, now() - interval '1 hour')""", (u.id, "sub-" + str(u.id)))


def _link(u, documento_id: str) -> str:
    r = u.post(f"/api/v1/arquivos/{documento_id}/compartilhamentos", json={"tipo": "link", "expira_em_horas": 24})
    assert r.status_code == 201, r.text
    return "/l/" + r.json()["url"].rsplit("/l/", 1)[1]


def _desfazer(admin, uid) -> dict:
    r = admin.delete(f"/api/v1/usuarios/{uid}/login-unico")
    assert r.status_code == 200, r.text
    return r.json()


def test_desfazer_login_unico_revoga_os_tokens_scim_da_conta(app, admin, estado, scim):  # noqa: F811
    chefe = _conta(app, admin, "chefia-sso", papel="admin")
    _ligar(estado, chefe)
    r = chefe.post("/api/v1/scim/tokens", json={"descricao": "Provedor da identidade errada"})
    assert r.status_code == 201, r.text
    dele = ClienteSCIM(app, r.json()["token"])
    assert dele.get("/Users").status_code == 200
    assert _desfazer(admin, chefe.id) == {"removidas": 1, "tokens_scim_revogados": 1}
    assert dele.get("/Users").status_code == 401
    assert scim.get("/Users").status_code == 200   # o token criado por outra conta continua valendo


def test_desfazer_login_unico_revoga_os_links_externos_da_conta(app, admin, estado, monkeypatch):
    monkeypatch.setattr(estado.config, "exigir_verificacao_link", False)
    u, outra, fora = _conta(app, admin, "ligada-link"), _conta(app, admin, "outra-link"), TestClient(app)
    _ligar(estado, u)
    dela, alheio = _link(u, _doc(u)["id"]), _link(outra, _doc(outra)["id"])
    assert fora.get(dela).status_code == 200 and fora.get(alheio).status_code == 200
    assert _desfazer(admin, u.id) == {"removidas": 1, "links_revogados": 1}
    assert fora.get(dela).status_code == 404 and fora.get(alheio).status_code == 200
    reg = estado.banco.um("SELECT detalhe FROM auditoria WHERE acao = 'usuario.desligar_identidade' ORDER BY id DESC LIMIT 1")
    assert reg["detalhe"] == {"removidas": 1, "links_revogados": 1}
    # a ligação já não existe, mas o que sobrou da conta ainda é encerrado
    u2 = _conta(app, admin, "sem-ligacao")
    link = _link(u2, _doc(u2)["id"])
    assert _desfazer(admin, u2.id) == {"removidas": 0, "links_revogados": 1}
    assert fora.get(link).status_code == 404 and u2.get("/api/v1/eu").status_code == 401


def test_desfazer_login_unico_desliga_nuvens_e_autorizacoes_do_token(app, admin, estado):
    """A pessoa errada pode ter ligado a própria nuvem à conta (o próximo envio iria para ela) ou se autorizado a assinar
    com o token de quem é o titular. Os compartilhamentos internos não são desfeitos, mas a administração vê quantos são."""
    u, cumplice = _conta(app, admin, "titular-sso"), _conta(app, admin, "cumplice")
    _ligar(estado, u)
    d, cert = _doc(u), uuid.uuid4()
    with estado.banco.conexao() as c:
        c.execute("INSERT INTO conexoes_nuvem (usuario_id, provedor, escopos, refresh_selado) VALUES (%s, 'google', 'x', 'selado:teste')", (u.id,))
        c.execute("INSERT INTO conexoes_nextcloud (usuario_id, login, senha_app_selada) VALUES (%s, 'x', 'selado:teste')", (u.id,))
        c.execute("""INSERT INTO autorizacoes_nuvem (estado_hash, usuario_id, provedor, navegador_hash, verificador_selado, expira_em)
                     VALUES (%s, %s, 'microsoft', 'x', 'selado:teste', now() + interval '10 minutes')""", (uuid.uuid4().hex, u.id))
        c.execute("""INSERT INTO token_certificados (id, organizacao_id, titular_id, apelido, titular, emissor, numero_serie, valido_de,
                                                     valido_ate, sha256, algoritmo, certificado_der)
                     SELECT %s, organizacao_id, id, 'x', 'x', 'x', '1', now(), now() + interval '1 year', %s, 'RSA', '' FROM usuarios WHERE id = %s""",
                  (cert, seguranca.hash_token(str(cert)), u.id))
        c.execute("INSERT INTO token_autorizacoes (id, certificado_id, usuario_id, concedido_por) VALUES (%s, %s, %s, %s)",
                  (uuid.uuid4(), cert, cumplice.id, u.id))
    r = u.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos",
               json={"tipo": "usuario", "alvo_id": cumplice.id, "confirmar_sem_verificacao": True})
    assert r.status_code == 201, r.text
    assert _desfazer(admin, u.id) == {"removidas": 1, "conexoes_removidas": 2, "autorizacoes_token_revogadas": 1,
                                      "compartilhamentos_a_conferir": 1}
    with estado.banco.conexao() as c:
        for tabela in ("conexoes_nuvem", "conexoes_nextcloud", "autorizacoes_nuvem"):
            assert c.execute(f"SELECT count(*) AS n FROM {tabela} WHERE usuario_id = %s", (u.id,)).fetchone()["n"] == 0
        assert c.execute("SELECT revogado_em FROM token_autorizacoes WHERE certificado_id = %s", (cert,)).fetchone()["revogado_em"]
        c.execute("DELETE FROM token_certificados WHERE id = %s", (cert,))
    assert cumplice.get(f"/api/v1/arquivos/{d['id']}").status_code == 200


# ---------------------------------------------------------------------- login único e revogação ao mesmo tempo
@pytest.mark.parametrize("ligada", [True, False], ids=["ligada", "ja-desfeita"])
def test_bilhete_saml_pendente_nao_vale_depois_de_desfazer(app, estado, admin, saml, ligada):  # noqa: F811
    email = _email("bilhete")
    conta = _conta_sso(admin, email)
    saml.pessoa("bilhete", email=email)
    nav = TestClient(app)
    destino = _destino(_acs(nav, saml, "bilhete"))
    if not ligada:
        estado.banco.executar("DELETE FROM identidades_sso WHERE usuario_id = %s", (conta["id"],))
    assert _desfazer(admin, conta["id"])["removidas"] == int(ligada)
    r = nav.get(destino, follow_redirects=False)
    assert r.status_code == 400 and _motivo(r) == "invalida" and nav.get("/api/v1/eu").status_code == 401
    novo = TestClient(app)   # um login novo, com o e-mail confirmado, continua funcionando
    assert _entrar_saml(novo, saml, "bilhete").status_code == 200 and novo.get("/api/v1/eu").json()["id"] == conta["id"]


def test_bilhete_saml_pendente_nao_vale_depois_de_desativar_e_reativar(app, admin, saml):  # noqa: F811
    email = _email("reativada")
    conta = _conta_sso(admin, email)
    saml.pessoa("reativada", email=email)
    nav = TestClient(app)
    destino = _destino(_acs(nav, saml, "reativada"))
    for ativo in (False, True):
        assert admin.patch(f"/api/v1/usuarios/{conta['id']}", json={"ativo": ativo}).status_code == 200
    assert nav.get(destino, follow_redirects=False).status_code == 400 and nav.get("/api/v1/eu").status_code == 401


def test_bilhete_trocado_durante_a_revogacao_nao_deixa_sessao(app, admin, saml, monkeypatch):  # noqa: F811
    """O navegador troca o bilhete pela sessão no mesmo instante em que a administração desfaz a ligação."""
    email = _email("corrida")
    conta = _conta_sso(admin, email)
    saml.pessoa("corrida", email=email)
    nav = TestClient(app)
    destino = _destino(_acs(nav, saml, "corrida"))
    abrindo, original = threading.Event(), sso.consumir_bilhete

    def devagar(c, *a):
        lin = original(c, *a)
        abrindo.set()
        threading.Event().wait(1.0)   # o bilhete já foi aceito; a sessão ainda não foi gravada
        return lin

    monkeypatch.setattr(sso, "consumir_bilhete", devagar)
    t = threading.Thread(target=lambda: nav.get(destino, follow_redirects=False), daemon=True)
    t.start()
    assert abrindo.wait(10)
    _desfazer(admin, conta["id"])
    t.join(10)
    assert not t.is_alive() and nav.get("/api/v1/eu").status_code == 401


def test_login_unico_durante_a_revogacao_nao_usa_a_ligacao_apagada(app, admin, oidc, monkeypatch):  # noqa: F811
    """O e-mail mudou no provedor: depois de desfeita, só a ligação apagada levaria a esta conta."""
    email = _email("apagada")
    conta = _conta_sso(admin, email)
    oidc.pessoa("apagada", email=email)
    assert _entrar_oidc(TestClient(app), oidc, "apagada").status_code == 200
    oidc.pessoa("apagada", email=_email("outro"))
    revogando, original = threading.Event(), regras_contas.encerrar_acessos_comprometidos

    def devagar(c, uid, *a, **k):
        revogando.set()
        threading.Event().wait(1.5)   # a conta está travada e a ligação apagada, sem gravar ainda
        return original(c, uid, *a, **k)

    monkeypatch.setattr(regras_contas, "encerrar_acessos_comprometidos", devagar)
    t = threading.Thread(target=lambda: _desfazer(admin, conta["id"]), daemon=True)
    t.start()
    assert revogando.wait(10)
    nav = TestClient(app)
    r = _entrar_oidc(nav, oidc, "apagada")
    t.join(10)
    assert not t.is_alive() and r.status_code != 200 and nav.get("/api/v1/eu").status_code == 401


# ---------------------------------------------------------------------- troca de senha ao mesmo tempo que outra mudança
def _trocar_durante(app, monkeypatch, email: str, atual: str, mudanca) -> int:
    """Começa a troca de senha, faz `mudanca()` enquanto a senha nova é calculada e devolve o status da troca."""
    c = TestClient(app)
    assert c.post("/api/v1/sessao", json={"email": email, "senha": atual}).status_code == 200
    nova, chegou, continuar, original = "senha-de-quem-invadiu", threading.Event(), threading.Event(), seguranca.hash_senha

    def pausada(senha: str) -> str:
        if senha == nova:
            chegou.set()
            assert continuar.wait(15)
        return original(senha)

    monkeypatch.setattr(seguranca, "hash_senha", pausada)
    saida: list[int] = []
    t = threading.Thread(target=lambda: saida.append(c.post("/api/v1/eu/senha", headers={"X-CSRF-Token": c.cookies["autospdf_csrf"]},
                                                            json={"atual": atual, "nova": nova}).status_code), daemon=True)
    t.start()
    assert chegou.wait(15)
    try:
        mudanca()
    finally:
        continuar.set()
    t.join(15)
    assert not t.is_alive()
    assert TestClient(app).post("/api/v1/sessao", json={"email": email, "senha": nova}).status_code == 401
    return saida[0]


def test_troca_de_senha_nao_desfaz_a_redefinicao_pela_administracao(app, admin, monkeypatch):
    email = _email("redefinida")
    conta = _conta_sso(admin, email)
    nova: dict = {}

    def redefinir():
        nova.update(admin.post(f"/api/v1/usuarios/{conta['id']}/redefinir-senha").json())

    assert _trocar_durante(app, monkeypatch, email, conta["senha_inicial"], redefinir) == 401
    r = TestClient(app).post("/api/v1/sessao", json={"email": email, "senha": nova["senha_inicial"]})
    assert r.status_code == 200 and r.json()["usuario"]["deve_trocar_senha"] is True


def test_troca_de_senha_nao_devolve_a_senha_descartada_pelo_login_unico(app, admin, estado, oidc, monkeypatch):  # noqa: F811
    email = _email("descartada")
    conta = _conta_sso(admin, email)
    oidc.pessoa("descartada", email=email)
    nav = TestClient(app)

    def entrar():
        assert _entrar_oidc(nav, oidc, "descartada").status_code == 200

    assert _trocar_durante(app, monkeypatch, email, conta["senha_inicial"], entrar) == 401
    assert nav.get("/api/v1/eu").status_code == 200
    assert estado.banco.um("SELECT senha_hash FROM usuarios WHERE id = %s", (conta["id"],))["senha_hash"] is None


def test_duas_trocas_de_senha_ao_mesmo_tempo_so_uma_vale(app, admin, monkeypatch):
    email = _email("duas-trocas")
    conta = _conta_sso(admin, email)
    outra = TestClient(app)
    assert outra.post("/api/v1/sessao", json={"email": email, "senha": conta["senha_inicial"]}).status_code == 200

    def trocar():
        r = outra.post("/api/v1/eu/senha", headers={"X-CSRF-Token": outra.cookies["autospdf_csrf"]},
                       json={"atual": conta["senha_inicial"], "nova": "a-troca-que-chegou-antes"})
        assert r.status_code == 200, r.text

    assert _trocar_durante(app, monkeypatch, email, conta["senha_inicial"], trocar) in (401, 409)
    assert TestClient(app).post("/api/v1/sessao", json={"email": email, "senha": "a-troca-que-chegou-antes"}).status_code == 200


# ---------------------------------------------------------------------- credencial criada enquanto o acesso é encerrado
@pytest.fixture()
def revogar_no_meio(estado, monkeypatch):
    """O pedido já passou pela porta quando a administração desfaz o login único; só depois ele grava a credencial."""
    from autospdf import app as aplicacao
    original = aplicacao.Principal

    def armar(u):
        def principal(*a, **k):
            p = original(*a, **k)
            if str(p.usuario_id) == str(u.id):
                monkeypatch.setattr(aplicacao, "Principal", original)
                with estado.banco.conexao() as c:
                    regras_contas.encerrar_acessos_comprometidos(c, p.usuario_id)
            return p
        monkeypatch.setattr(aplicacao, "Principal", principal)
    return armar


def _credenciais(estado, uid) -> dict[str, int]:
    consultas = {
        "chaves": "SELECT count(*) AS n FROM chaves_api WHERE usuario_id = %s AND revogada_em IS NULL",
        "scim": "SELECT count(*) AS n FROM tokens_scim WHERE criado_por = %s AND revogado_em IS NULL",
        "links": "SELECT count(*) AS n FROM compartilhamentos WHERE criado_por = %s AND revogado_em IS NULL",
        "celular": "SELECT count(*) AS n FROM envios_celular WHERE usuario_id = %s AND encerrado_em IS NULL",
        "fluxos": "SELECT count(*) AS n FROM autorizacoes_nuvem WHERE usuario_id = %s",
        "nuvens": "SELECT count(*) AS n FROM conexoes_nuvem WHERE usuario_id = %s",
        "nextcloud": "SELECT count(*) AS n FROM conexoes_nextcloud WHERE usuario_id = %s",
    }
    with estado.banco.conexao() as c:
        return {k: n for k, s in consultas.items() if (n := c.execute(s, (uid,)).fetchone()["n"])}


@pytest.mark.parametrize("caso", ["chaves", "scim", "links", "celular", "fluxos", "nextcloud"])
def test_credencial_pedida_antes_da_revogacao_nao_nasce_depois_dela(app, admin, estado, scim, provedores, monkeypatch,  # noqa: F811
                                                                     revogar_no_meio, caso):
    from autospdf import app as aplicacao
    monkeypatch.setattr(estado.config, "exigir_verificacao_link", False)
    u = _conta(app, admin, "corrida-credencial", papel="admin")
    doc = _doc(u)["id"]
    rota, corpo = {
        "chaves": ("/api/v1/chaves-api", {"nome": "x", "escopos": ["arquivos:ler"]}),
        "scim": ("/api/v1/scim/tokens", {"descricao": "x"}),
        "links": (f"/api/v1/arquivos/{doc}/compartilhamentos", {"tipo": "link", "expira_em_horas": 24}),
        "celular": ("/api/v1/envios-celular", {}),
        "fluxos": ("/api/v1/integracoes/google/autorizar", None),
        "nextcloud": ("/api/v1/integracoes/nextcloud/conexao", {"usuario": "x", "senha_app": "y"}),
    }[caso]
    if caso == "nextcloud":
        class Servidor:
            def __init__(self, *_a): pass
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def verificar(self): pass
        monkeypatch.setattr(aplicacao, "Nextcloud", Servidor)
        monkeypatch.setattr(estado.config, "nextcloud_url", "https://nuvem.teste")

    def pedir(quem):
        return (quem.c.put if caso == "nextcloud" else quem.c.post)(rota, json=corpo, headers=quem._h())

    r = pedir(u)
    assert r.status_code in (200, 201) and _credenciais(estado, u.id) == {caso: 1}, r.text   # sem revogação, funciona
    u2 = _conta(app, admin, "corrida-credencial2", papel="admin")
    if caso == "links":
        rota = f"/api/v1/arquivos/{_doc(u2)['id']}/compartilhamentos"
    revogar_no_meio(u2)
    r = pedir(u2)
    assert r.status_code == 401 and r.json()["erro"]["codigo"] == "nao_autenticado", r.text
    assert _credenciais(estado, u2.id) == {}


def test_chave_de_api_revogada_no_meio_do_pedido_nao_deixa_credencial(app, admin, estado, monkeypatch, revogar_no_meio):
    monkeypatch.setattr(estado.config, "exigir_verificacao_link", False)
    u = _conta(app, admin, "corrida-chave")
    doc = _doc(u)["id"]
    chave = u.post("/api/v1/chaves-api", json={"nome": "x", "escopos": ["arquivos:ler", "compartilhar"]}).json()["chave"]
    revogar_no_meio(u)
    r = TestClient(app).post(f"/api/v1/arquivos/{doc}/compartilhamentos", headers={"Authorization": "Bearer " + chave},
                             json={"tipo": "link", "expira_em_horas": 24})
    assert r.status_code == 401 and _credenciais(estado, u.id) == {}, r.text


@pytest.mark.parametrize("como", ["comprometida", "desativada", "outro_fluxo"])
def test_nuvem_autorizada_durante_a_revogacao_nao_fica_ligada(app, admin, estado, provedores, monkeypatch, como):  # noqa: F811
    """O retorno do provedor não usa a sessão e fala com ele pela rede: a conta pode ser encerrada nesse intervalo."""
    from autospdf import nuvens
    from autospdf.adaptadores import nuvem
    u = _conta(app, admin, "corrida-nuvem")
    original = nuvem.OAuth.trocar_codigo

    def trocar(self, *a, **k):
        tokens = original(self, *a, **k)
        with estado.banco.conexao() as c:
            if como == "comprometida":
                regras_contas.encerrar_acessos_comprometidos(c, uuid.UUID(str(u.id)))
            elif como == "desativada":
                c.execute("UPDATE usuarios SET ativo = false WHERE id = %s", (u.id,))
                regras_contas.encerrar_acessos(c, uuid.UUID(str(u.id)))
            else:   # a pessoa recomeçou a conexão em outra aba: vale a mais nova
                nuvens.iniciar(c, estado.chaveiro, estado.config, estado.transporte_nuvem, "google", uuid.UUID(str(u.id)))
        return tokens

    monkeypatch.setattr(nuvem.OAuth, "trocar_codigo", trocar)
    _, _, r = _conectar(u, provedores["google"], "google", "errada@exemplo.com")
    assert r.status_code == 400, r.text
    assert "nuvens" not in _credenciais(estado, u.id)
    reg = estado.banco.um("SELECT resultado, detalhe FROM auditoria WHERE acao = 'integracao.google.conectar' ORDER BY id DESC LIMIT 1")
    assert reg["resultado"] == "negado" and reg["detalhe"] == {"motivo": "estado_invalido"}


def test_nuvem_conectada_nao_deixa_fluxo_para_tras(app, admin, estado, provedores):  # noqa: F811
    u = _conta(app, admin, "nuvem-normal")
    _, volta, r = _conectar(u, provedores["google"], "google", "certa@exemplo.com")
    assert r.status_code == 200 and _credenciais(estado, u.id) == {"nuvens": 1}
    assert u.get("/api/v1/integracoes/google/retorno", params=volta).status_code == 400   # o estado só vale uma vez


def test_desfazer_login_unico_desfaz_a_confirmacao_do_token_pela_tela(app, admin, estado):
    """Quem entrou na conta errada pode ter confirmado o certificado do token como se fosse o titular. Daí em diante, quem
    confirma é o operador do servidor. O que o operador confirmou, fora da tela, continua valendo."""
    u = _conta(app, admin, "confirmou-errado")
    _ligar(estado, u)
    adm = estado.banco.um("SELECT id FROM usuarios WHERE email = 'admin@teste.local'")["id"]
    casos = {"antes": ("titular", "2 hours"), "depois": ("titular", "10 minutes"), "operador": ("operador", "10 minutes")}
    ids = {}
    with estado.banco.conexao() as c:
        for nome, (via, ha) in casos.items():
            ids[nome] = uuid.uuid4()
            c.execute("""INSERT INTO token_certificados (id, organizacao_id, titular_id, apelido, titular, emissor, numero_serie, valido_de,
                                                         valido_ate, sha256, algoritmo, certificado_der, cadastrado_por, confirmado_em,
                                                         confirmado_via, confirmado_por)
                         SELECT %s, organizacao_id, id, %s, 'x', 'x', '1', now(), now() + interval '1 year', %s, 'RSA', '', %s,
                                now() - %s::interval, %s, CASE WHEN %s = 'titular' THEN id END FROM usuarios WHERE id = %s""",
                      (ids[nome], nome, seguranca.hash_token(str(ids[nome])), adm, ha, via, via, u.id))
    try:
        assert _desfazer(admin, u.id) == {"removidas": 1, "confirmacoes_token_desfeitas": 1}   # ligada há 1 hora
        situacao = {r["apelido"]: (r["confirmado_em"] is not None, r["exige_operador"]) for r in estado.banco.consultar(
            "SELECT * FROM token_certificados WHERE titular_id = %s", (u.id,))}
        assert situacao == {"antes": (True, False), "depois": (False, True), "operador": (True, False)}
    finally:
        with estado.banco.conexao() as c:
            c.execute("DELETE FROM token_certificados WHERE titular_id = %s", (u.id,))


def test_revogar_o_acesso_nao_cruza_com_um_envio_do_celular(app, admin, estado):
    """O envio segura a linha do QR Code e grava um documento da conta; a revogação segura a conta e encerra o QR Code. Se a
    trava da conta impedisse gravar o documento, cada um esperaria o outro, e o banco derrubaria um dos dois."""
    u = _conta(app, admin, "celular-revogado")
    assert u.post("/api/v1/envios-celular", json={}).status_code == 201
    travado, erros = threading.Event(), []

    def revogar() -> None:
        try:
            with estado.banco.conexao() as c:
                regras_contas.travar(c, u.id)
                travado.set()
                regras_contas.encerrar_acessos(c, u.id)
        except Exception as e:  # noqa: BLE001
            erros.append(type(e).__name__)

    with estado.banco.conexao() as c:
        c.execute("SELECT 1 FROM envios_celular WHERE usuario_id = %s FOR UPDATE", (u.id,))
        outro = threading.Thread(target=revogar)
        outro.start()
        assert travado.wait(10)
        c.execute("SET LOCAL lock_timeout = '3s'")
        c.execute("INSERT INTO documentos (id, dono_id, nome) VALUES (gen_random_uuid(), %s, 'Foto.pdf')", (u.id,))
    outro.join(30)
    assert erros == [] and not outro.is_alive()
    assert estado.banco.um("SELECT count(*) AS n FROM envios_celular WHERE usuario_id = %s AND encerrado_em IS NULL", (u.id,))["n"] == 0
