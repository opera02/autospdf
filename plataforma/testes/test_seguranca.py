"""Controles de segurança: CSRF, bloqueio de login, chaves de API, escopos, MCP, assinatura, sigilo e cifra."""

from __future__ import annotations

import io
import json
import os
import threading

from fastapi.testclient import TestClient
from pypdf import PdfReader


def _doc(usuario, nome, dados):
    r = usuario.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def test_csrf_obrigatorio_em_sessao(contas, pdfs):
    ana = contas["ana"]
    r = ana.c.post("/api/v1/arquivos", files={"arquivo": ("x.pdf", pdfs["anexo.pdf"], "application/pdf")})  # sem cabeçalho
    assert r.status_code == 403 and r.json()["erro"]["codigo"] == "csrf"
    r = ana.c.post("/api/v1/arquivos", files={"arquivo": ("x.pdf", pdfs["anexo.pdf"], "application/pdf")},
                   headers={"X-CSRF-Token": "forjado"})
    assert r.status_code == 403


def test_bloqueio_apos_falhas_de_login(app, admin):
    r = admin.post("/api/v1/usuarios", json={"nome": "Dora Teste", "email": "dora@teste.local"})
    senha = r.json()["senha_inicial"]
    c = TestClient(app)
    for _ in range(5):
        assert c.post("/api/v1/sessao", json={"email": "dora@teste.local", "senha": "errada-errada"}).status_code == 401
    r = c.post("/api/v1/sessao", json={"email": "dora@teste.local", "senha": senha})
    assert r.status_code == 401 and r.json()["erro"]["codigo"] == "credenciais_invalidas"   # nem a senha certa entra
    contas = {u["email"]: u["bloqueado"] for u in admin.get("/api/v1/usuarios").json()["usuarios"]}
    assert contas["dora@teste.local"] is True   # quem administra vê o bloqueio
    # Conta inexistente responde igual a senha errada e a conta bloqueada.
    r = c.post("/api/v1/sessao", json={"email": "ninguem@teste.local", "senha": "qualquer-coisa"})
    assert r.status_code == 401 and r.json()["erro"]["codigo"] == "credenciais_invalidas"


def test_chave_api_escopos_e_revogacao(app, contas, pdfs):
    ana = contas["ana"]
    r = ana.post("/api/v1/chaves-api", json={"nome": "somente leitura", "escopos": ["arquivos:ler"]})
    assert r.status_code == 201
    chave, kid = r.json()["chave"], r.json()["id"]
    c = TestClient(app)
    h = {"Authorization": "Bearer " + chave}
    assert c.get("/api/v1/arquivos", headers=h).status_code == 200
    r = c.post("/api/v1/arquivos", headers=h, files={"arquivo": ("x.pdf", pdfs["anexo.pdf"], "application/pdf")})
    assert r.status_code == 403 and r.json()["erro"]["codigo"] == "sem_permissao"
    # Chave não cria chave nem usa rotas de conta.
    assert c.post("/api/v1/chaves-api", headers=h, json={"nome": "x", "escopos": ["arquivos:ler"]}).status_code == 403
    # Usuário comum não obtém escopo admin.
    assert ana.post("/api/v1/chaves-api", json={"nome": "x", "escopos": ["admin"]}).status_code == 422
    assert ana.delete(f"/api/v1/chaves-api/{kid}").status_code == 200
    assert c.get("/api/v1/arquivos", headers=h).status_code == 401
    assert c.get("/api/v1/arquivos", headers={"Authorization": "Bearer apk_000000000000.invalido"}).status_code == 401
    # O segredo nunca fica no banco em claro.
    with app.state.st["e"].banco.conexao() as cx:
        assert chave.split(".", 1)[1] not in json.dumps(cx.execute("SELECT * FROM chaves_api").fetchall(), default=str)


def test_mesmas_permissoes_web_api_mcp(app, contas, executor, pdfs):
    ana = contas["ana"]
    d = _doc(ana, "Para MCP.pdf", pdfs["anexo.pdf"])
    chave = ana.post("/api/v1/chaves-api", json={"nome": "mcp", "escopos": ["arquivos:ler", "operacoes:executar"]}).json()["chave"]
    c = TestClient(app)
    h = {"Authorization": "Bearer " + chave}
    web = [a["id"] for a in ana.get("/api/v1/arquivos").json()["arquivos"]]
    api = [a["id"] for a in c.get("/api/v1/arquivos", headers=h).json()["arquivos"]]
    corpo = c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "listar_arquivos", "arguments": {}}}).json()
    mcp = [x["documento_id"] for x in json.loads(corpo["result"]["content"][0]["text"])]
    assert web == api and mcp == web[:200] and d["id"] in mcp  # o MCP lista só os 200 mais recentes
    ferramentas = {t["name"] for t in c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()["result"]["tools"]}
    assert not ferramentas & {"compartilhar", "excluir", "assinar", "enviar"}
    # Operação pedida pelo MCP entra na mesma fila, com canal "mcp", e é auditada.
    r = c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
        "name": "executar_operacao", "arguments": {"operacao": "girar", "entradas": [d["versao_atual"]["id"]], "parametros": {"angulo": "180"}}}}).json()
    t = json.loads(r["result"]["content"][0]["text"])
    assert t["canal"] == "mcp" and t["estado"] == "pendente"
    executor.executar_pendentes()
    assert ana.get(f"/api/v1/trabalhos/{t['id']}").json()["estado"] == "concluido"
    # Sessão web não usa /mcp; compartilhar pelo canal MCP é recusado mesmo com escopo.
    assert ana.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"}).status_code == 401


def test_pdf_assinado_exige_decisao_explicita(contas, executor, pdfs):
    ana = contas["ana"]
    d = _doc(ana, "Petição assinada.pdf", pdfs["peticao-assinada.pdf"])
    assert d["versao_atual"]["assinado"] is True
    outro = _doc(ana, "Anexo extra.pdf", pdfs["anexo.pdf"])
    r = ana.post("/api/v1/operacoes/unir", json={"entradas": [d["versao_atual"]["id"], outro["versao_atual"]["id"]], "parametros": {}})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao"
    assert "não garante validade jurídica" in r.json()["erro"]["mensagem"]
    r, t = ana.operar("unir", [d["versao_atual"]["id"], outro["versao_atual"]["id"]], executor, confirmar_alteracao_assinado=True)
    assert t["estado"] == "concluido"
    original = ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content
    assert original == pdfs["peticao-assinada.pdf"]  # original preservado


def test_parametros_sigilosos_cifrados_e_apagados(app, contas, executor, pdfs, estado):
    ana = contas["ana"]
    d = _doc(ana, "Para proteger.pdf", pdfs["anexo.pdf"])
    senha = "SenhaDeTeste-" + "x" * 8
    r = ana.post("/api/v1/operacoes/proteger_senha", json={"entradas": [d["versao_atual"]["id"]], "parametros": {"senha": senha}})
    assert r.status_code == 202 and r.json()["parametros"]["senha"] == "••••"
    with estado.banco.conexao() as c:
        bruto = json.dumps(c.execute("SELECT parametros FROM trabalhos WHERE id = %s", (r.json()["id"],)).fetchone(), default=str)
    assert senha not in bruto and "selado:" in bruto
    executor.executar_pendentes()
    t = ana.get(f"/api/v1/trabalhos/{r.json()['id']}").json()
    assert t["estado"] == "concluido", t
    with estado.banco.conexao() as c:
        depois = c.execute("SELECT parametros FROM trabalhos WHERE id = %s", (r.json()["id"],)).fetchone()["parametros"]
        audit = json.dumps(c.execute("SELECT detalhe FROM auditoria").fetchall(), default=str)
    assert "senha" not in depois and senha not in audit
    saida = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    leitor = PdfReader(io.BytesIO(saida))
    assert leitor.is_encrypted and leitor.decrypt(senha) != 0


def test_armazenamento_cifrado_em_repouso(estado, config, pdfs):
    # Nenhum objeto gravado contém o conteúdo em claro, no disco ou no S3 (ADR 59): confere como está guardado.
    assert config.armazenamento == ("s3" if os.environ.get("AUTOSPDF_TESTE_S3") == "1" else "local")
    amostra = b"Documento de apoio sint"
    with estado.banco.conexao() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM blobs").fetchall()]
    assert ids
    for oid in ids:
        bruto = estado.arm.ler_cifrado(oid)
        assert amostra not in bruto and b"%PDF-" not in bruto[:64]
    if config.armazenamento == "local":
        for arq in (config.dir_dados / "objetos").rglob("*.bin"):
            assert amostra not in arq.read_bytes() and b"%PDF-" not in arq.read_bytes()[:64]
    else:   # AUTOSPDF_TESTE_S3=1: os objetos estão no balde, e nada foi para o disco
        assert estado.arm.descrever()["tipo"] == "s3" and estado.arm.existe(ids[0])
        assert not list((config.dir_dados / "objetos").rglob("*.bin"))


def test_cancelamento_impede_publicacao(contas, executor, pdfs, estado):
    ana = contas["ana"]
    d = _doc(ana, "Cancelar.pdf", pdfs["anexo.pdf"])
    r = ana.post("/api/v1/operacoes/girar", json={"entradas": [d["versao_atual"]["id"]], "parametros": {}})
    assert ana.post(f"/api/v1/trabalhos/{r.json()['id']}/cancelar").status_code == 200
    executor.executar_pendentes()
    assert ana.get(f"/api/v1/trabalhos/{r.json()['id']}").json()["estado"] == "cancelado"
    assert len(ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1


def test_revogacao_entre_pedido_e_execucao(contas, executor, pdfs):
    ana, carla = contas["ana"], contas["carla"]
    d = _doc(ana, "Revogar antes.pdf", pdfs["anexo.pdf"])
    comp = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos",
                    json={"tipo": "usuario", "alvo_id": carla.id, "confirmar_sem_verificacao": True}).json()
    r = carla.post("/api/v1/operacoes/girar", json={"entradas": [d["versao_atual"]["id"]], "parametros": {}})
    assert r.status_code == 202
    ana.delete(f"/api/v1/compartilhamentos/{comp['id']}")
    executor.executar_pendentes()
    t = carla.get(f"/api/v1/trabalhos/{r.json()['id']}").json()
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "acesso_revogado"


def test_compartilhamento_interno_sem_verificacao_exige_confirmacao(contas, pdfs):
    ana, carla = contas["ana"], contas["carla"]
    d = _doc(ana, "Sem verificar.pdf", pdfs["anexo.pdf"])
    r = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "usuario", "alvo_id": carla.id})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "verificacao_recomendada"
    r = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "usuario", "alvo_id": carla.id, "confirmar_sem_verificacao": True})
    assert r.status_code == 201


def test_cabecalhos_de_seguranca(app):
    r = TestClient(app).get("/")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
    assert TestClient(app).get("/api/v1/eu").headers["cache-control"] == "no-store"


def test_rotacao_de_chave_mestra(estado, contas, pdfs, config):
    from autospdf.armazenamento import Armazenamento, Chaveiro

    ana = contas["ana"]
    d = _doc(ana, "Antes da rotação.pdf", pdfs["anexo.pdf"])
    ch = Chaveiro.carregar(config.arquivo_chaves)
    antiga = ch.primaria
    nova = ch.rotacionar(config.arquivo_chaves)
    with estado.banco.conexao() as c:
        n = Armazenamento(config.dir_dados, ch).recifrar_deks(c)
        assert n >= 1
        assert c.execute("SELECT count(*) AS n FROM blobs WHERE kek_id <> %s", (nova,)).fetchone()["n"] == 0
    estado.chaveiro.chaves.update(ch.chaves)
    estado.chaveiro.primaria = nova
    assert antiga != nova
    assert ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content == pdfs["anexo.pdf"]


def test_senha_provisoria_exige_troca_no_primeiro_acesso(app, admin):
    r = admin.post("/api/v1/usuarios", json={"nome": "Edu Teste", "email": "edu@teste.local"})
    provisoria = r.json()["senha_inicial"]
    c = TestClient(app)
    r = c.post("/api/v1/sessao", json={"email": "edu@teste.local", "senha": provisoria})
    assert r.status_code == 200 and r.json()["usuario"]["deve_trocar_senha"] is True
    h = {"X-CSRF-Token": c.cookies["autospdf_csrf"]}
    assert c.get("/api/v1/eu").json()["deve_trocar_senha"] is True  # a conta pode ser consultada...
    for metodo, url in (("get", "/api/v1/arquivos"), ("get", "/api/v1/operacoes"), ("post", "/api/v1/chaves-api")):
        r = getattr(c, metodo)(url, headers=h, **({"json": {"nome": "x", "escopos": ["arquivos:ler"]}} if metodo == "post" else {}))
        assert r.status_code == 403 and r.json()["erro"]["codigo"] == "troca_senha_obrigatoria", (url, r.text)  # ...e nada mais
    r = c.post("/api/v1/eu/senha", headers=h, json={"atual": provisoria, "nova": provisoria})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "senha_repetida"
    assert c.post("/api/v1/eu/senha", headers=h, json={"atual": provisoria, "nova": "senha-definitiva-do-edu"}).status_code == 200
    assert c.get("/api/v1/arquivos").status_code == 200
    assert c.get("/api/v1/eu").json()["deve_trocar_senha"] is False


def _entrar(app, email, senha):
    c = TestClient(app)
    r = c.post("/api/v1/sessao", json={"email": email, "senha": senha})
    return c, r


def test_trocar_a_propria_senha_encerra_as_outras_sessoes(app, admin):
    prov = admin.post("/api/v1/usuarios", json={"nome": "Gil Teste", "email": "gil@teste.local"}).json()["senha_inicial"]
    c1, _ = _entrar(app, "gil@teste.local", prov)
    c2, _ = _entrar(app, "gil@teste.local", prov)
    assert c2.get("/api/v1/eu").status_code == 200
    r = c1.post("/api/v1/eu/senha", headers={"X-CSRF-Token": c1.cookies["autospdf_csrf"]}, json={"atual": prov, "nova": "senha-definitiva-do-gil"})
    assert r.status_code == 200 and r.json()["sessoes_encerradas"] == 1
    assert c1.get("/api/v1/eu").status_code == 200  # quem trocou continua conectado
    assert c2.get("/api/v1/eu").status_code == 401  # a outra sessão cai


def test_redefinicao_concorrente_nao_e_sobrescrita_por_troca_de_senha(app, admin, monkeypatch):
    from autospdf import seguranca

    conta = admin.post("/api/v1/usuarios", json={"nome": "Race Reset", "email": "race-reset@teste.local"}).json()
    comprometida, _ = _entrar(app, "race-reset@teste.local", conta["senha_inicial"])
    nova_do_atacante = "senha-race-do-invasor"
    chegou_no_hash, continuar = threading.Event(), threading.Event()
    hash_original = seguranca.hash_senha

    def hash_pausado(senha: str) -> str:
        if senha == nova_do_atacante:
            chegou_no_hash.set()
            assert continuar.wait(10)
        return hash_original(senha)

    monkeypatch.setattr(seguranca, "hash_senha", hash_pausado)
    resultado: dict = {}
    troca = threading.Thread(target=lambda: resultado.setdefault("resposta", comprometida.post(
        "/api/v1/eu/senha", headers={"X-CSRF-Token": comprometida.cookies["autospdf_csrf"]},
        json={"atual": conta["senha_inicial"], "nova": nova_do_atacante})), daemon=True)
    troca.start()
    assert chegou_no_hash.wait(10)
    try:
        redefinida = admin.post(f"/api/v1/usuarios/{conta['id']}/redefinir-senha")
        assert redefinida.status_code == 200
    finally:
        continuar.set()
    troca.join(10)

    assert not troca.is_alive()
    assert resultado["resposta"].status_code == 401
    assert _entrar(app, "race-reset@teste.local", nova_do_atacante)[1].status_code == 401
    _, entrada = _entrar(app, "race-reset@teste.local", redefinida.json()["senha_inicial"])
    assert entrada.status_code == 200 and entrada.json()["usuario"]["deve_trocar_senha"] is True


def test_administrador_redefine_senha_esquecida(app, admin, contas):
    r = admin.post("/api/v1/usuarios", json={"nome": "Hugo Teste", "email": "hugo@teste.local"})
    uid, prov = r.json()["id"], r.json()["senha_inicial"]
    c, _ = _entrar(app, "hugo@teste.local", prov)
    c.post("/api/v1/eu/senha", headers={"X-CSRF-Token": c.cookies["autospdf_csrf"]}, json={"atual": prov, "nova": "senha-esquecida-do-hugo"})
    for _ in range(5):  # conta bloqueada por tentativas: a redefinição também desbloqueia
        assert _entrar(app, "hugo@teste.local", "errada-errada-errada")[1].status_code == 401
    assert _entrar(app, "hugo@teste.local", "senha-esquecida-do-hugo")[1].status_code == 401  # nem a senha certa entra

    url = f"/api/v1/usuarios/{uid}/redefinir-senha"
    assert contas["ana"].post(url).status_code in (403, 404)  # só a administração
    r = admin.post(url)
    assert r.status_code == 200, r.text
    nova = r.json()["senha_inicial"]
    assert nova not in (prov, "senha-esquecida-do-hugo")
    assert c.get("/api/v1/eu").status_code == 401  # sessões abertas encerradas
    assert _entrar(app, "hugo@teste.local", "senha-esquecida-do-hugo")[1].status_code == 401
    c3, r = _entrar(app, "hugo@teste.local", nova)
    assert r.status_code == 200 and r.json()["usuario"]["deve_trocar_senha"] is True  # e a nova é provisória
    assert c3.get("/api/v1/arquivos").status_code == 403

    eventos = admin.get("/api/v1/auditoria")
    assert any(e["acao"] == "usuario.redefinir_senha" and e["objeto_id"] == uid for e in eventos.json()["registros"])
    assert nova not in eventos.text  # auditado, sem a senha
    assert admin.post(f"/api/v1/usuarios/{admin.id}/redefinir-senha").status_code == 409  # a própria: pela tela Conta
    assert admin.post("/api/v1/usuarios/00000000-0000-0000-0000-000000000000/redefinir-senha").status_code == 404


def test_chave_de_api_da_administracao_nao_redefine_senha(app, admin, contas):
    k = admin.post("/api/v1/chaves-api", json={"nome": "integração", "escopos": ["admin"]}).json()
    segredo = next(v for v in k.values() if isinstance(v, str) and v.startswith("apk_"))
    r = TestClient(app).post(f"/api/v1/usuarios/{contas['ana'].id}/redefinir-senha", headers={"Authorization": f"Bearer {segredo}"})
    assert r.status_code == 403, r.text
    assert contas["ana"].get("/api/v1/eu").status_code == 200  # a sessão da Ana segue aberta


def test_linha_de_comando_redefine_senha_da_administracao(app, admin, config, monkeypatch, capsys):
    """Saída para quando quem administra perde a própria senha: comando no contêiner, sem tela."""
    from autospdf import __main__ as cli
    admin.post("/api/v1/usuarios", json={"nome": "Iara Admin", "email": "iara@teste.local", "papel": "admin"})
    monkeypatch.setattr("autospdf.config.carregar", lambda: config)
    assert cli.main(["redefinir-senha", "--email", "nao-existe@teste.local"]) == 3
    capsys.readouterr()
    assert cli.main(["redefinir-senha", "--email", "Iara@teste.local"]) == 0
    senha = capsys.readouterr().out.split(": ", 1)[1].strip()
    _, r = _entrar(app, "iara@teste.local", senha)
    assert r.status_code == 200 and r.json()["usuario"]["deve_trocar_senha"] is True


def test_renomear_e_mover_so_pelo_dono(contas, pdfs):
    ana, bruno = contas["ana"], contas["bruno"]
    d = _doc(ana, "Rascunho.pdf", pdfs["anexo.pdf"])
    assert ana.get(f"/api/v1/arquivos/{d['id']}").json()["pasta"] == "/"  # raiz é "/" (antes virava "/_")
    r = ana.patch(f"/api/v1/arquivos/{d['id']}", json={"nome": "Contestação final", "pasta": "/Processos/2026/../Cliente X"})
    assert r.status_code == 200, r.text
    assert r.json() == {"id": d["id"], "nome": "Contestação final.pdf", "pasta": "/Processos/2026/Cliente X"}
    assert ana.patch(f"/api/v1/arquivos/{d['id']}", json={}).status_code == 422
    assert bruno.patch(f"/api/v1/arquivos/{d['id']}", json={"nome": "invasão"}).status_code == 404
    det = ana.get(f"/api/v1/arquivos/{d['id']}").json()
    assert det["nome"] == "Contestação final.pdf" and len(det["versoes"]) == 1


def test_remover_senha_de_pdf_assinado_pede_confirmacao(contas):
    from autospdf import catalogo
    assert "confirmar_alteracao_assinado" in {p.nome for p in catalogo.OPERACOES["remover_senha"].parametros}
    sem = [o.id for o in catalogo.OPERACOES.values()
           if o.altera_conteudo and "confirmar_alteracao_assinado" not in {p.nome for p in o.parametros}]
    assert sem == []
