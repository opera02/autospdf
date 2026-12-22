"""Assinatura com o token A3 ligado ao servidor (SIG-06, ADR 65), com o token simulado (testes/token_simulado.py) atrás
do assinador de verdade (autospdf/assinador.py) e a conferência pelo validador do núcleo.

Regras conferidas:
- a administração da instalação vê o token e propõe o titular de cada certificado, numa organização;
- a proposta só vale depois que o titular confirma na conta dele; quem propõe a si mesmo, ou leva para outra conta um
  certificado que já foi de alguém, depende de quem opera o servidor (`autospdf confirmar-token`);
- só o titular autoriza outras contas (da mesma organização) a assinar em nome dele, e pode revogar;
- assinar exige sessão na interface (nem chave de API, nem MCP); quem não é titular nem autorizado recebe 404, com
  registro na auditoria;
- o PDF é montado pela plataforma (PAdES) e só o DigestInfo vai ao token; o resultado é conferido antes de publicar;
- token retirado ou PIN recusado: o trabalho falha sem publicar nada.
Nada disso afirma validade jurídica ou ICP-Brasil: os certificados são autoassinados e gerados aqui.
"""

from __future__ import annotations

import hashlib
import threading
import uuid
from pathlib import Path

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient

from autospdf import assinador, catalogo, db, sinteticos, token_a3
from conftest import Usuario
from token_simulado import BibliotecaSimulada, TokenSimulado, gerar_certificado

PIN = "pin-token-teste"
SEGREDO = "segredo-compartilhado-do-assinador-de-teste"


def _sha(cert) -> str:
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


@pytest.fixture(scope="module")
def token_hw():
    cert, chave = gerar_certificado("Ana Teste")
    ac, _ = gerar_certificado("AC Teste Raiz", ac=True)
    vencido, chave_v = gerar_certificado("Ana Teste", dias=-1, inicio_dias=-30)
    return {"cert": cert, "ac": ac, "vencido": vencido,
            "token": TokenSimulado(PIN, [(cert, chave, b"\x01"), (ac, None, b"\x02"), (vencido, chave_v, b"\x03")])}


@pytest.fixture()
def assinador_no_ar(estado, token_hw, tmp_path):
    t = token_hw["token"]
    t.presente, t.restantes, t.falhar_proximas = True, t.maximo, 0
    linhas: list[str] = []
    srv = assinador.TokenServidor(lambda: BibliotecaSimulada(t), lambda: PIN, segredo=SEGREDO.encode(), dir_estado=tmp_path,
                                  registrar=linhas.append)
    http = assinador.criar_servidor(srv, SEGREDO, "127.0.0.1", 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    estado.config.url_assinador = f"http://127.0.0.1:{http.server_address[1]}"
    estado.config.extras["token_assinador"] = SEGREDO
    try:
        yield {"servidor": srv, "linhas": linhas, "token": t}
    finally:
        estado.config.url_assinador = ""
        estado.config.extras.pop("token_assinador", None)
        http.shutdown()
        http.server_close()
        srv.fechar()


@pytest.fixture()
def cadastrado(admin, contas, token_hw, assinador_no_ar):
    """Certificado do token cadastrado na organização principal, com a Ana como titular."""
    r = admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["cert"]), "titular_id": contas["ana"].id,
                                                             "apelido": "Token do escritório"})
    assert r.status_code in (201, 409), r.text   # 409: já cadastrado por um teste anterior deste módulo
    cad = next(c for c in admin.get("/api/v1/admin/token").json()["cadastrados"] if c["sha256"] == _sha(token_hw["cert"]))
    if not cad["confirmado"]:
        assert _confirmar(contas["ana"], cad).status_code == 200
    return cad


def _confirmar(u, cad, sha=None):
    return u.post(f"/api/v1/token/certificados/{cad['id']}/confirmar", json={"sha256": sha or cad["sha256"]})


@pytest.fixture()
def outro_certificado(token_hw, assinador_no_ar):
    """Mais um certificado com chave no token, só para um teste."""
    cert, chave = gerar_certificado("Bruno Teste")
    token_hw["token"].objetos.append((cert, chave, b"\x0a"))
    assinador_no_ar["servidor"].fechar()   # relê os objetos do token
    yield cert
    token_hw["token"].objetos.pop()
    assinador_no_ar["servidor"].fechar()


def _propor(admin, cert, titular_id) -> dict:
    r = admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(cert), "titular_id": str(titular_id), "apelido": "Proposta"})
    assert r.status_code == 201, r.text
    return r.json()


def _tirar(admin, cad) -> None:
    assert admin.delete(f"/api/v1/admin/token/certificados/{cad['id']}").status_code == 200


def _da_conta(u) -> tuple[list[str], list[str]]:
    v = u.get("/api/v1/token/certificados").json()
    return [c["id"] for c in v["certificados"]], [c["id"] for c in v["pendentes"]]


def _doc(u, nome="Contrato para o token.pdf"):
    r = u.enviar(nome, sinteticos.peticao())
    assert r.status_code == 201, r.text
    return r.json()


def _negados(estado, ator_id, acao) -> int:
    with estado.banco.conexao() as c:
        return c.execute("SELECT count(*) AS n FROM auditoria WHERE resultado = 'negado' AND ator_id::text = %s AND acao = %s",
                         (str(ator_id), acao)).fetchone()["n"]


def test_catalogo_e_desligado_sem_assinador(contas):
    op = catalogo.OPERACOES["assinar_token"]
    assert op.canais == ("web",) and not op.automatizavel and op.tentativas == 1 and "ICP-Brasil" in op.observacao
    ana = contas["ana"]
    assert next(o for o in ana.get("/api/v1/operacoes").json()["operacoes"] if o["id"] == "assinar_token")["disponivel"] is False
    d = _doc(ana)
    r, _ = ana.operar("assinar_token", [d["versao_atual"]["id"]], None, certificado_token="00000000-0000-0000-0000-000000000000")
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "funcao_desativada", r.text


def test_administracao_ve_o_token_e_cadastra_com_titular(admin, contas, token_hw, assinador_no_ar, estado):
    ana = contas["ana"]
    assert ana.get("/api/v1/admin/token").status_code == 403
    r = admin.get("/api/v1/admin/token")
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["assinador"]["estado"] == "pronto"
    notoken = {c["sha256"]: c for c in v["assinador"]["certificados"]}
    assert set(notoken) == {_sha(token_hw["cert"]), _sha(token_hw["ac"]), _sha(token_hw["vencido"])}
    c = notoken[_sha(token_hw["cert"])]
    assert c["titular"] == "Ana Teste" and c["com_chave"] is True and c["expirado"] is False and c["cadastrado_id"] is None
    assert notoken[_sha(token_hw["ac"])]["com_chave"] is False
    assert notoken[_sha(token_hw["vencido"])]["expirado"] is True
    assert "der" not in c and PIN not in r.text
    # sem chave no token, vencido ou titular inexistente: recusados
    r = admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["ac"]), "titular_id": ana.id})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "certificado_sem_chave"
    r = admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["vencido"]), "titular_id": ana.id})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "certificado_expirado"
    r = admin.post("/api/v1/admin/token/certificados", json={"sha256": "0" * 64, "titular_id": ana.id})
    assert r.status_code == 404
    r = admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["cert"]), "titular_id": "00000000-0000-0000-0000-000000000000"})
    assert r.status_code == 404
    assert ana.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["cert"]), "titular_id": ana.id}).status_code == 403
    r = admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["cert"]), "titular_id": ana.id, "apelido": "Token"})
    assert r.status_code == 201, r.text
    cad = r.json()
    assert cad["titular"] == "Ana Teste" and cad["titular_conta"]["id"] == ana.id and cad["autorizados"] == []
    assert cad["confirmado"] is False and cad["exige_operador"] is False
    assert admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["cert"]), "titular_id": ana.id}).status_code == 409
    v = admin.get("/api/v1/admin/token").json()
    assert next(x for x in v["assinador"]["certificados"] if x["sha256"] == _sha(token_hw["cert"]))["cadastrado_id"] == cad["id"]
    with estado.banco.conexao() as cx:
        acoes = {r["acao"] for r in cx.execute("SELECT acao FROM auditoria WHERE objeto_id::text = %s", (cad["id"],)).fetchall()}
    assert "token.cadastrar" in acoes


def test_cadastro_so_vale_depois_que_o_titular_confirma(admin, contas, outro_certificado, executor, estado, assinador_no_ar):
    bruno, carla = contas["bruno"], contas["carla"]
    cad = _propor(admin, outro_certificado, bruno.id)
    cid = cad["id"]
    try:
        assert _da_conta(bruno)[1] == [cid] and cid not in _da_conta(bruno)[0] and cid not in sum(_da_conta(carla), [])
        pendente = bruno.get("/api/v1/token/certificados").json()["pendentes"][0]
        assert pendente["titular"] == "Bruno Teste" and pendente["sha256"] == _sha(outro_certificado)
        assert pendente["numero_serie"] == format(outro_certificado.serial_number, "x")
        # enquanto não confirma, nem o titular assina ou autoriza alguém
        d = _doc(bruno, "Antes de confirmar.pdf")
        r, _ = bruno.operar("assinar_token", [d["versao_atual"]["id"]], None, certificado_token=cid)
        assert r.status_code == 409 and r.json()["erro"]["codigo"] == "certificado_pendente", r.text
        r = bruno.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": carla.id})
        assert r.status_code == 409 and r.json()["erro"]["codigo"] == "certificado_pendente", r.text
        # uma autorização que já existia (cadastro de antes desta regra) também não vale
        with estado.banco.conexao() as c:
            c.execute("""INSERT INTO token_autorizacoes (id, certificado_id, usuario_id, concedido_por)
                         VALUES (gen_random_uuid(), %s, %s, %s)""", (cid, carla.id, bruno.id))
        assert cid not in _da_conta(carla)[0]
        dc = _doc(carla, "Autorização antiga.pdf")
        r, _ = carla.operar("assinar_token", [dc["versao_atual"]["id"]], None, certificado_token=cid)
        assert r.status_code == 404
        # só o titular confirma, com o login dele e conferindo o certificado
        for outro in (admin, carla):
            antes = _negados(estado, outro.id, "token.confirmar")
            assert _confirmar(outro, cad).status_code == 404 and _negados(estado, outro.id, "token.confirmar") == antes + 1
        chave = bruno.post("/api/v1/chaves-api", json={"nome": "tok", "escopos": ["arquivos:ler"]}).json()["chave"]
        r = TestClient(bruno.c.app).post(f"/api/v1/token/certificados/{cid}/confirmar", headers={"Authorization": "Bearer " + chave},
                                         json={"sha256": cad["sha256"]})
        assert r.status_code == 403
        r = _confirmar(bruno, cad, "0" * 64)
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "certificado_diferente"
        r = _confirmar(bruno, cad)
        assert r.status_code == 200 and r.json()["confirmado"] is True, r.text
        assert [a["id"] for a in r.json()["autorizados"]] == [carla.id]
        assert _confirmar(bruno, cad).status_code == 409
        assert _da_conta(bruno) == ([cid], []) and _da_conta(carla)[0].count(cid) == 1
        r, t = bruno.operar("assinar_token", [d["versao_atual"]["id"]], executor, certificado_token=cid)
        assert r.status_code == 202 and t["estado"] == "concluido", t.get("erro")
        with estado.banco.conexao() as c:
            a = c.execute("SELECT * FROM auditoria WHERE acao = 'token.confirmar' AND resultado = 'sucesso' AND objeto_id::text = %s", (cid,)).fetchall()
        assert [str(x["ator_id"]) for x in a] == [bruno.id]
    finally:
        _tirar(admin, cad)


def test_administracao_nao_fica_com_o_certificado_de_outra_pessoa(admin, contas, outro_certificado, estado, config, monkeypatch, capsys):
    """O ataque do relatório: quem administra tira o certificado do titular e o cadastra em nome de outra conta que controla."""
    from autospdf import __main__ as cli
    monkeypatch.setattr("autospdf.config.carregar", lambda: config)
    bruno, carla, sha = contas["bruno"], contas["carla"], _sha(outro_certificado)
    # em nome próprio, a administração não confirma sozinha, nem se o código errar
    cad = _propor(admin, outro_certificado, admin.id)
    assert cad["exige_operador"] is True
    r = _confirmar(admin, cad)
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "confirmacao_do_operador", r.text
    assert "autospdf confirmar-token" in r.json()["erro"]["mensagem"]
    for valores in ("confirmado_por = titular_id", "confirmado_por = titular_id, exige_operador = false"):
        with pytest.raises(psycopg.errors.CheckViolation), estado.banco.conexao() as c:
            c.execute(f"UPDATE token_certificados SET confirmado_em = now(), confirmado_via = 'titular', {valores} WHERE id = %s", (cad["id"],))
    assert _da_conta(admin)[1] == [cad["id"]]
    _tirar(admin, cad)
    # uma proposta errada, ainda não confirmada, pode ser refeita sem o operador
    cad = _propor(admin, outro_certificado, bruno.id)
    assert cad["exige_operador"] is False and _confirmar(bruno, cad).status_code == 200
    _tirar(admin, cad)
    # depois de confirmado para o Bruno, levar para outra conta depende do operador do servidor
    cad = _propor(admin, outro_certificado, carla.id)
    assert cad["exige_operador"] is True and _confirmar(carla, cad).status_code == 409
    assert cli.main(["confirmar-token", "--certificado", sha, "--titular", "bruno@teste.local"]) == 3   # não é o titular proposto
    assert cli.main(["confirmar-token", "--certificado", "f" * 64, "--titular", "carla@teste.local"]) == 3
    assert _da_conta(carla)[0].count(cad["id"]) == 0
    capsys.readouterr()
    assert cli.main(["confirmar-token", "--certificado", sha.upper(), "--titular", "Carla@teste.local"]) == 0
    assert "Bruno Teste" in capsys.readouterr().out and cad["id"] in _da_conta(carla)[0]
    with estado.banco.conexao() as c:
        a = c.execute("SELECT * FROM auditoria WHERE acao = 'token.confirmar' AND canal = 'cli' AND objeto_id::text = %s", (cad["id"],)).fetchall()
        assert len(a) == 1 and a[0]["detalhe"]["titular_id"] == carla.id
    assert cli.main(["confirmar-token", "--certificado", sha, "--titular", "carla@teste.local"]) == 3   # já confirmado
    _tirar(admin, cad)
    # de volta para quem já tinha confirmado: basta a confirmação da própria pessoa, a menos que outra a tenha tido depois
    cad = _propor(admin, outro_certificado, bruno.id)
    assert cad["exige_operador"] is True
    _tirar(admin, cad)


def test_comando_do_operador_nao_leva_nada_para_o_shell(app, admin, outro_certificado, estado):
    """O comando é copiado da tela para o terminal do servidor, e quem administra escolhe o e-mail da conta."""
    import shlex
    email = "a;{curl,fora.example};$(id)`id`'x@teste.local"
    r = admin.post("/api/v1/usuarios", json={"nome": "Isca", "email": email})
    assert r.status_code == 201, r.text
    with estado.banco.conexao() as c:
        c.execute("UPDATE token_certificados SET removido_em = now() WHERE sha256 = %s AND removido_em IS NULL", (_sha(outro_certificado),))
    cad = _propor(admin, outro_certificado, r.json()["id"])
    try:
        assert "comando_do_operador" not in cad   # só aparece quando é o operador quem confirma
        with estado.banco.conexao() as c:
            c.execute("UPDATE token_certificados SET exige_operador = true WHERE id = %s", (cad["id"],))
        cad = next(x for x in admin.get("/api/v1/admin/token").json()["cadastrados"] if x["id"] == cad["id"])
        assert shlex.split(cad["comando_do_operador"]) == ["docker", "compose", "exec", "plataforma", "autospdf", "confirmar-token",
                                                           "--certificado", cad["sha256"], "--titular", email]
        isca = Usuario(app, email, r.json()["senha_inicial"])
        m = _confirmar(isca, cad).json()["erro"]["mensagem"]
        assert m.endswith(cad["comando_do_operador"])
        assert "comando_do_operador" not in isca.get("/api/v1/token/certificados").json()["pendentes"][0]
    finally:
        _tirar(admin, cad)
    js = (Path(token_a3.__file__).parent / "web" / "paineis.js").read_text(encoding="utf-8")
    assert "confirmar-token" not in js, "o comando vem pronto do servidor, que sabe protegê-lo"


def test_atualizacao_reconhece_certificado_que_ja_foi_de_outra_conta(url_banco):
    """Antes desta regra, o certificado foi usado por uma conta e depois passou para outra: quem confirma é o operador."""
    from importlib import resources
    nome, atual = "autospdf_mig_" + uuid.uuid4().hex[:8], url_banco.split("?")[0].rsplit("/", 1)[1]
    base, url = url_banco.replace(f"/{atual}", "/postgres", 1), url_banco.replace(f"/{atual}", f"/{nome}", 1)
    arquivos = sorted((f for f in resources.files("autospdf.migracoes").iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{nome}"')
    try:
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("CREATE TABLE esquema_migracoes (versao text PRIMARY KEY, aplicada_em timestamptz NOT NULL DEFAULT now())")
            for a in arquivos:
                if a.name < "022":
                    c.execute(a.read_text(encoding="utf-8"))
                    c.execute("INSERT INTO esquema_migracoes (versao) VALUES (%s)", (a.name.removesuffix(".sql"),))
            org = c.execute("SELECT id FROM organizacoes WHERE principal").fetchone()[0]
            adm, vera, bia = (c.execute("INSERT INTO usuarios (id, email, nome, papel, organizacao_id) VALUES (gen_random_uuid(), %s, 'x', 'usuario', %s) RETURNING id",
                                        (f"{n}@teste.local", org)).fetchone()[0] for n in ("adm", "vera", "bia"))

            def cadastro(apelido, titular, sha, usado=False, removido=False, por=adm):
                c.execute("""INSERT INTO token_certificados (id, organizacao_id, titular_id, apelido, titular, emissor, numero_serie, valido_de,
                                                             valido_ate, sha256, algoritmo, certificado_der, cadastrado_por, usado_em, removido_em)
                             VALUES (gen_random_uuid(), %s, %s, %s, 'x', 'x', '1', now(), now(), %s, 'RSA', '', %s,
                                     CASE WHEN %s THEN now() END, CASE WHEN %s THEN now() END)""",
                          (org, titular, apelido, sha, por, usado, removido))

            cadastro("usado por outra", vera, "a" * 64, usado=True, removido=True)
            cadastro("passou para outra", bia, "a" * 64)
            cadastro("proposta que ninguém usou", vera, "b" * 64, removido=True)
            cadastro("primeira conta", bia, "b" * 64, usado=True)
            cadastro("em nome próprio", adm, "c" * 64)
        db.migrar(url)
        with psycopg.connect(url) as c:
            assert dict(c.execute("SELECT apelido, exige_operador FROM token_certificados WHERE removido_em IS NULL").fetchall()) == {
                "passou para outra": True, "primeira conta": False, "em nome próprio": True}
    finally:
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)')


def test_so_o_titular_autoriza_e_revoga(contas, cadastrado, estado):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    cid = cadastrado["id"]
    lista = ana.get("/api/v1/token/certificados").json()["certificados"]
    assert [(c["id"], c["papel"]) for c in lista] == [(cid, "titular")]
    assert bruno.get("/api/v1/token/certificados").json()["certificados"] == []
    # quem não é titular não autoriza ninguém, nem a si mesmo
    antes = _negados(estado, bruno.id, "token.autorizar")
    r = bruno.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": bruno.id})
    assert r.status_code == 404 and _negados(estado, bruno.id, "token.autorizar") == antes + 1
    r = ana.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": carla.id})
    assert r.status_code == 201, r.text
    assert ana.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": carla.id}).status_code == 409
    assert ana.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": ana.id}).status_code == 422
    vista = {c["id"]: c for c in carla.get("/api/v1/token/certificados").json()["certificados"]}
    assert vista[cid]["papel"] == "autorizado" and vista[cid]["titular"] == "Ana Teste" and "autorizados" not in vista[cid]
    # a autorizada não repassa a autorização
    r = carla.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": bruno.id})
    assert r.status_code == 404
    assert [a["id"] for a in ana.get("/api/v1/token/certificados").json()["certificados"][0]["autorizados"]] == [carla.id]
    assert ana.delete(f"/api/v1/token/certificados/{cid}/autorizacoes/{carla.id}").status_code == 200
    assert carla.get("/api/v1/token/certificados").json()["certificados"] == []
    # autorização só pela interface
    chave = ana.post("/api/v1/chaves-api", json={"nome": "tok", "escopos": ["arquivos:ler", "operacoes:executar"]}).json()["chave"]
    c = TestClient(ana.c.app)
    r = c.post(f"/api/v1/token/certificados/{cid}/autorizacoes", headers={"Authorization": "Bearer " + chave},
               json={"usuario_id": carla.id})
    assert r.status_code == 403


def test_assinar_com_o_token_confere_o_resultado_e_registra(contas, cadastrado, executor, estado, assinador_no_ar, token_hw):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    cid = cadastrado["id"]
    assert ana.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": carla.id}).status_code in (201, 409)
    assert next(o for o in carla.get("/api/v1/operacoes").json()["operacoes"] if o["id"] == "assinar_token")["disponivel"] is True
    d = _doc(carla)
    antes = assinador_no_ar["token"].assinaturas
    r, t = carla.operar("assinar_token", [d["versao_atual"]["id"]], executor, certificado_token=cid, motivo="Concordo",
                        local="Porto Alegre", visivel=True, destino="nova_versao")
    assert r.status_code == 202, r.text
    assert t["estado"] == "concluido", t.get("erro")
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["titular"] == "Ana Teste" and conf["certificado_sha256"] == _sha(token_hw["cert"])
    assert conf["assinaturas_antes"] == 0 and conf["assinaturas_depois"] == 1 and "ICP-Brasil" in conf["aviso"]
    assert conf["em_nome_de"] == "Ana Teste" and conf["token_do_servidor"] is True
    assert assinador_no_ar["token"].assinaturas == antes + 1
    novo = carla.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    assert b"/ByteRange" in novo and b"ETSI.CAdES.detached" in novo
    # o assinador registra o trabalho, não o documento; a auditoria da plataforma diz quem assinou em nome de quem
    texto = "\n".join(assinador_no_ar["linhas"])
    assert t["id"] in texto and "Contrato" not in texto
    with estado.banco.conexao() as cx:
        a = cx.execute("SELECT * FROM auditoria WHERE acao = 'token.usar' AND ator_id::text = %s ORDER BY id DESC LIMIT 1",
                       (carla.id,)).fetchone()
    assert a is not None and a["detalhe"]["titular_id"] == ana.id and a["detalhe"]["papel"] == "autorizado"
    # quem não foi autorizado: 404 e auditoria, sem chegar ao token
    d2 = _doc(bruno)
    antes_neg = _negados(estado, bruno.id, "token.usar")
    r, _ = bruno.operar("assinar_token", [d2["versao_atual"]["id"]], executor, certificado_token=cid)
    assert r.status_code == 404 and _negados(estado, bruno.id, "token.usar") == antes_neg + 1
    # nem por chave de API
    chave = carla.post("/api/v1/chaves-api", json={"nome": "t", "escopos": ["arquivos:ler", "operacoes:executar"]}).json()["chave"]
    c = TestClient(carla.c.app)
    r = c.post("/api/v1/operacoes/assinar_token", headers={"Authorization": "Bearer " + chave},
               json={"entradas": [d["versao_atual"]["id"]], "parametros": {"certificado_token": cid}})
    assert r.status_code == 403
    # assinar de novo um arquivo já assinado pede confirmação; confirmado, as duas assinaturas ficam íntegras
    v2 = t["resultado"]["saidas"][0]["versao_id"]
    r, _ = carla.operar("assinar_token", [v2], executor, certificado_token=cid)
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao"
    r, t2 = carla.operar("assinar_token", [v2], executor, certificado_token=cid, confirmar_alteracao_assinado=True, visivel=False)
    assert t2["estado"] == "concluido", t2.get("erro")
    assert t2["resultado"]["conferencia"]["assinaturas_antes"] == 1 and t2["resultado"]["conferencia"]["assinaturas_depois"] == 2


def test_autorizacao_revogada_na_fila_nao_assina(contas, cadastrado, executor, assinador_no_ar):
    """A permissão vale na hora de assinar, não só na hora do pedido: revogada com o trabalho na fila, nada é assinado."""
    ana, carla = contas["ana"], contas["carla"]
    cid = cadastrado["id"]
    assert ana.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": carla.id}).status_code in (201, 409)
    d = _doc(carla, "Revogada na fila.pdf")
    antes = assinador_no_ar["token"].assinaturas
    r = carla.post("/api/v1/operacoes/assinar_token", json={"entradas": [d["versao_atual"]["id"]],
                                                            "parametros": {"certificado_token": cid}})
    assert r.status_code == 202, r.text
    assert ana.delete(f"/api/v1/token/certificados/{cid}/autorizacoes/{carla.id}").status_code == 200
    executor.executar_pendentes()
    t = carla.get(f"/api/v1/trabalhos/{r.json()['id']}").json()
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "certificado_removido", t
    assert assinador_no_ar["token"].assinaturas == antes
    assert len(carla.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1


def test_token_retirado_falha_sem_publicar(contas, cadastrado, executor, assinador_no_ar):
    ana = contas["ana"]
    d = _doc(ana, "Sem token.pdf")
    assinador_no_ar["token"].retirar()
    r, t = ana.operar("assinar_token", [d["versao_atual"]["id"]], executor, certificado_token=cadastrado["id"])
    assert r.status_code == 202, r.text
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "token_ausente", t
    versoes = ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]
    assert len(versoes) == 1


def test_titular_de_outra_organizacao_nao_e_aceito(admin, app, token_hw, assinador_no_ar, estado):
    from conftest import Usuario
    r = admin.post("/api/v1/organizacoes", json={"nome": "Escritório Token", "admin_email": "chefe@token.local", "admin_nome": "Chefe Token"})
    assert r.status_code == 201, r.text
    org = r.json()
    chefe = Usuario(app, "chefe@token.local", org["admin"]["senha_inicial"])
    # a administração de outra organização não vê nem cadastra o token do servidor
    assert chefe.get("/api/v1/admin/token").status_code == 403
    c2, k2 = gerar_certificado("Chefe Token")
    token_hw["token"].objetos.append((c2, k2, b"\x09"))
    try:
        assinador_no_ar["servidor"].fechar()   # relê os objetos do token
        r = admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(c2), "titular_id": chefe.id})
        assert r.status_code == 201, r.text
        cid = r.json()["id"]
        assert _confirmar(chefe, r.json()).status_code == 200
        # o titular da outra organização não autoriza conta da organização principal (404 e, no banco, o gatilho)
        principal = admin.get("/api/v1/eu").json()["id"]
        assert chefe.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": principal}).status_code == 404
        import psycopg
        with pytest.raises(psycopg.errors.CheckViolation):
            with estado.banco.conexao() as cx:
                cx.execute("INSERT INTO token_autorizacoes (id, certificado_id, usuario_id, concedido_por) VALUES (gen_random_uuid(), %s, %s, %s)",
                           (cid, principal, chefe.id))
    finally:
        token_hw["token"].objetos.pop()
        assinador_no_ar["servidor"].fechar()


def test_rotas_de_administracao_do_token_exigem_login_na_interface(app, admin, contas, cadastrado):
    """Uma chave de API não cadastra titular, não retira certificado e não libera tentativa de PIN."""
    chave = admin.post("/api/v1/chaves-api", json={"nome": "integração", "escopos": ["admin"]}).json()["chave"]
    c, h = TestClient(app), {"Authorization": f"Bearer {chave}"}
    assert c.get("/api/v1/admin/token", headers=h).status_code == 403
    assert c.post("/api/v1/admin/token/certificados", headers=h, json={"sha256": "0" * 64, "titular_id": contas["ana"].id,
                                                                        "apelido": "x"}).status_code == 403
    assert c.delete(f"/api/v1/admin/token/certificados/{cadastrado['id']}", headers=h).status_code == 403
    assert c.post("/api/v1/admin/token/liberar-tentativa", headers=h, json={"confirmo_risco": True}).status_code == 403


def test_titular_desativado_suspende_as_autorizacoes(admin, contas, cadastrado, executor, assinador_no_ar):
    """Quem saiu do escritório não continua assinando pela mão de quem tinha autorizado."""
    ana, carla, cid = contas["ana"], contas["carla"], cadastrado["id"]
    assert ana.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": carla.id}).status_code in (201, 409)
    d = _doc(carla, "Titular desativado.pdf")
    pedido = {"entradas": [d["versao_atual"]["id"]], "parametros": {"certificado_token": cid}}
    na_fila = carla.post("/api/v1/operacoes/assinar_token", json=pedido)
    assert na_fila.status_code == 202, na_fila.text
    antes = assinador_no_ar["token"].assinaturas
    with executor.banco.conexao() as c:
        c.execute("UPDATE usuarios SET ativo = false WHERE id::text = %s", (ana.id,))
    try:
        executor.executar_pendentes()
        t = carla.get(f"/api/v1/trabalhos/{na_fila.json()['id']}").json()
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == "certificado_removido", t
        assert carla.post("/api/v1/operacoes/assinar_token", json=pedido).status_code == 404
        assert cid not in {x["id"] for x in carla.get("/api/v1/token/certificados").json()["certificados"]}
        assert assinador_no_ar["token"].assinaturas == antes
    finally:
        with executor.banco.conexao() as c:
            c.execute("UPDATE usuarios SET ativo = true WHERE id::text = %s", (ana.id,))
