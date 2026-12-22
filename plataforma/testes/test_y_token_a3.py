"""Assinatura com o token A3 ligado ao servidor (SIG-06, ADR 65), com o token simulado (testes/token_simulado.py) atrás
do assinador de verdade (autospdf/assinador.py) e a conferência pelo validador do núcleo.

Regras conferidas:
- a administração propõe o titular, que confere os dados e confirma em uma sessão nova antes do uso;
- remover e recadastrar não troca o titular conhecido, e quem propõe não pode confirmar o próprio vínculo;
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

import pytest
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient

from autospdf import assinador, catalogo, sinteticos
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
def cadastrado(app, admin, contas, token_hw, assinador_no_ar):
    """Certificado do token confirmado pela Ana depois da proposta da administração."""
    r = admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["cert"]), "titular_id": contas["ana"].id,
                                                             "apelido": "Token do escritório"})
    if r.status_code == 409:  # já cadastrado por um teste anterior deste módulo
        cad = next(c for c in admin.get("/api/v1/admin/token").json()["cadastrados"] if c["sha256"] == _sha(token_hw["cert"]))
    else:
        assert r.status_code == 201, r.text
        cad = r.json()
    if not cad["confirmado"]:
        from conftest import Usuario
        ana_nova = Usuario(app, contas["ana"].email, contas["ana"].senha)
        r = ana_nova.post(f"/api/v1/token/certificados/{cad['id']}/confirmar",
                          json={"sha256": cad["sha256"], "confirmo_titularidade": True})
        assert r.status_code == 200, r.text
        cad = r.json()
    return cad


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


def test_administracao_propoe_e_titular_confirma_em_nova_sessao(app, admin, contas, token_hw, assinador_no_ar, estado):
    from conftest import Usuario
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
    r = admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["cert"]), "titular_id": admin.id})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "duas_pessoas_necessarias"
    r = admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["cert"]), "titular_id": ana.id, "apelido": "Token"})
    assert r.status_code == 201, r.text
    cad = r.json()
    assert cad["titular"] == "Ana Teste" and cad["titular_conta"]["id"] == ana.id and cad["autorizados"] == []
    assert cad["confirmado"] is False and cad["numero_serie"] and cad["sha256"] == _sha(token_hw["cert"])
    lista = ana.get("/api/v1/token/certificados").json()
    assert lista["certificados"] == [] and [p["id"] for p in lista["pendentes"]] == [cad["id"]]
    assert ana.post(f"/api/v1/token/certificados/{cad['id']}/autorizacoes", json={"usuario_id": contas["carla"].id}).status_code == 404
    doc = _doc(ana, "Cadastro pendente.pdf")
    r, _ = ana.operar("assinar_token", [doc["versao_atual"]["id"]], None, certificado_token=cad["id"])
    assert r.status_code == 404
    r = ana.post(f"/api/v1/token/certificados/{cad['id']}/confirmar",
                 json={"sha256": cad["sha256"], "confirmo_titularidade": True})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "nova_sessao_necessaria"
    ana_nova = Usuario(app, ana.email, ana.senha)
    r = ana_nova.post(f"/api/v1/token/certificados/{cad['id']}/confirmar",
                      json={"sha256": cad["sha256"], "confirmo_titularidade": True})
    assert r.status_code == 200, r.text
    cad = r.json()
    assert cad["confirmado"] is True and cad["papel"] == "titular"
    assert admin.post("/api/v1/admin/token/certificados", json={"sha256": _sha(token_hw["cert"]), "titular_id": ana.id}).status_code == 409
    v = admin.get("/api/v1/admin/token").json()
    no_token = next(x for x in v["assinador"]["certificados"] if x["sha256"] == _sha(token_hw["cert"]))
    assert no_token["cadastrado_id"] == cad["id"] and no_token["cadastrado_confirmado"] is True
    with estado.banco.conexao() as cx:
        acoes = {r["acao"] for r in cx.execute("SELECT acao FROM auditoria WHERE objeto_id::text = %s", (cad["id"],)).fetchall()}
    assert {"token.cadastrar", "token.confirmar_titular"} <= acoes


def test_remover_nao_permite_trocar_titular(app, admin, contas, token_hw, assinador_no_ar, executor):
    """O histórico da impressão digital bloqueia a troca; o mesmo titular ainda pode confirmar novo cadastro."""
    from conftest import Usuario
    cert, chave = gerar_certificado("Ana Teste Reposição")
    sha = _sha(cert)
    token_hw["token"].objetos.append((cert, chave, b"\x0a"))
    ativos: list[str] = []
    try:
        assinador_no_ar["servidor"].fechar()
        r = admin.post("/api/v1/admin/token/certificados", json={"sha256": sha, "titular_id": contas["ana"].id})
        assert r.status_code == 201, r.text
        primeiro = r.json()
        ativos.append(primeiro["id"])
        ana_nova = Usuario(app, contas["ana"].email, contas["ana"].senha)
        assert ana_nova.post(f"/api/v1/token/certificados/{primeiro['id']}/confirmar",
                             json={"sha256": sha, "confirmo_titularidade": True}).status_code == 200
        assert admin.delete(f"/api/v1/admin/token/certificados/{primeiro['id']}").status_code == 200
        ativos.remove(primeiro["id"])

        r = admin.post("/api/v1/admin/token/certificados", json={"sha256": sha, "titular_id": contas["bruno"].id})
        assert r.status_code == 409 and r.json()["erro"]["codigo"] == "titular_imutavel"
        r = admin.post("/api/v1/admin/token/certificados", json={"sha256": sha, "titular_id": contas["ana"].id})
        assert r.status_code == 201, r.text
        segundo = r.json()
        ativos.append(segundo["id"])
        vista = contas["ana"].get("/api/v1/token/certificados").json()
        assert segundo["id"] not in {c["id"] for c in vista["certificados"]}
        assert segundo["id"] in {c["id"] for c in vista["pendentes"]}
        ana_outra_sessao = Usuario(app, contas["ana"].email, contas["ana"].senha)
        r = ana_outra_sessao.post(f"/api/v1/token/certificados/{segundo['id']}/confirmar",
                                  json={"sha256": sha, "confirmo_titularidade": True})
        assert r.status_code == 200 and r.json()["confirmado"] is True
        doc = _doc(contas["ana"], "Confirmação retirada na fila.pdf")
        na_fila = contas["ana"].post("/api/v1/operacoes/assinar_token", json={"entradas": [doc["versao_atual"]["id"]],
                                                                              "parametros": {"certificado_token": segundo["id"]}})
        assert na_fila.status_code == 202, na_fila.text
        antes = assinador_no_ar["token"].assinaturas
        assert admin.delete(f"/api/v1/admin/token/certificados/{segundo['id']}").status_code == 200
        ativos.remove(segundo["id"])
        executor.executar_pendentes()
        trabalho = contas["ana"].get(f"/api/v1/trabalhos/{na_fila.json()['id']}").json()
        assert trabalho["estado"] == "falhou" and trabalho["erro"]["codigo"] == "certificado_removido"
        assert assinador_no_ar["token"].assinaturas == antes
    finally:
        for cid in ativos:
            admin.delete(f"/api/v1/admin/token/certificados/{cid}")
        token_hw["token"].objetos.pop()
        assinador_no_ar["servidor"].fechar()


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
        cad = r.json()
        cid = cad["id"]
        chefe_nova = Usuario(app, chefe.email, chefe.senha)
        r = chefe_nova.post(f"/api/v1/token/certificados/{cid}/confirmar",
                            json={"sha256": cad["sha256"], "confirmo_titularidade": True})
        assert r.status_code == 200, r.text
        # o titular da outra organização não autoriza conta da organização principal (404 e, no banco, o gatilho)
        principal = admin.get("/api/v1/eu").json()["id"]
        assert chefe_nova.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": principal}).status_code == 404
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
    assert c.post(f"/api/v1/token/certificados/{cadastrado['id']}/confirmar", headers=h,
                  json={"sha256": cadastrado["sha256"], "confirmo_titularidade": True}).status_code == 403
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
