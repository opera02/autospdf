"""Testes dedicados de contas, exclusão, idempotência e documentação da API (USR-04, DOC-06, API-03, API-02)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from conftest import Usuario


def _doc(usuario, nome, dados):
    r = usuario.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def test_desativar_usuario_revoga_sessoes_e_chaves(app, admin):
    r = admin.post("/api/v1/usuarios", json={"nome": "Fábio Teste", "email": "fabio@teste.local"})
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    fabio = Usuario(app, "fabio@teste.local", r.json()["senha_inicial"])
    chave = fabio.post("/api/v1/chaves-api", json={"nome": "integração", "escopos": ["arquivos:ler"]}).json()["chave"]
    api = TestClient(app)
    api.headers["Authorization"] = "Bearer " + chave
    assert fabio.get("/api/v1/arquivos").status_code == 200 and api.get("/api/v1/arquivos").status_code == 200

    assert admin.patch(f"/api/v1/usuarios/{admin.id}", json={"ativo": False}).status_code == 409  # não se desativa
    assert admin.patch(f"/api/v1/usuarios/{uid}", json={"ativo": False}).status_code == 200
    assert fabio.get("/api/v1/arquivos").status_code == 401  # sessão aberta derrubada
    assert api.get("/api/v1/arquivos").status_code == 401  # chave revogada
    r = TestClient(app).post("/api/v1/sessao", json={"email": "fabio@teste.local", "senha": fabio.senha})
    assert r.status_code == 401 and "senha" not in r.text.lower().replace("e-mail ou senha", "")  # mesma resposta genérica

    assert admin.patch(f"/api/v1/usuarios/{uid}", json={"ativo": True}).status_code == 200
    assert TestClient(app).post("/api/v1/sessao", json={"email": "fabio@teste.local", "senha": fabio.senha}).status_code == 200
    assert api.get("/api/v1/arquivos").status_code == 401  # reativar não ressuscita a chave antiga
    acoes = [x["acao"] for x in admin.get("/api/v1/auditoria", params={"alvo_id": uid}).json()["registros"]]
    assert acoes.count("usuario.alterar") == 2


def test_exclusao_exige_confirmacao_e_revoga_compartilhamentos(contas, pdfs, admin):
    ana, bruno = contas["ana"], contas["bruno"]
    d = _doc(ana, "Minuta descartável.pdf", pdfs["anexo.pdf"])
    vid = d["versao_atual"]["id"]
    assert ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "usuario", "alvo_id": bruno.id, "confirmar_sem_verificacao": True}).status_code == 201
    assert bruno.get(f"/api/v1/versoes/{vid}/conteudo").status_code == 200

    assert bruno.delete(f"/api/v1/arquivos/{d['id']}", params={"confirmar": "true"}).status_code == 404  # só o dono exclui
    r = ana.delete(f"/api/v1/arquivos/{d['id']}")
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "confirmacao_exigida"
    assert bruno.get(f"/api/v1/versoes/{vid}/conteudo").status_code == 200  # nada mudou sem confirmação

    assert ana.delete(f"/api/v1/arquivos/{d['id']}", params={"confirmar": "true"}).status_code == 200
    for quem in (ana, bruno):
        assert quem.get(f"/api/v1/arquivos/{d['id']}").status_code == 404
        assert quem.get(f"/api/v1/versoes/{vid}/conteudo").status_code == 404
    assert d["id"] not in {x["id"] for x in ana.get("/api/v1/arquivos").json()["arquivos"]}
    assert d["id"] not in {x["id"] for x in bruno.get("/api/v1/arquivos", params={"escopo": "compartilhados"}).json()["arquivos"]}
    acoes = [x["acao"] for x in admin.get("/api/v1/auditoria", params={"alvo_id": d["id"]}).json()["registros"]]
    assert "documento.excluir" in acoes


def test_idempotencia_de_pedidos(contas, pdfs, estado):
    ana, bruno = contas["ana"], contas["bruno"]
    va = _doc(ana, "Idempotente.pdf", pdfs["anexo.pdf"])["versao_atual"]["id"]
    vb = _doc(bruno, "Idempotente.pdf", pdfs["anexo.pdf"])["versao_atual"]["id"]
    corpo = {"entradas": [va], "parametros": {"angulo": "90"}, "chave_idempotencia": "pedido-123"}
    r1 = ana.post("/api/v1/operacoes/girar", json=corpo)
    r2 = ana.post("/api/v1/operacoes/girar", json=corpo)  # repetição (ex.: rede caiu antes da resposta)
    assert r1.status_code == 202 and r2.status_code == 202 and r1.json()["id"] == r2.json()["id"]
    r3 = bruno.post("/api/v1/operacoes/girar", json={**corpo, "entradas": [vb]})  # a chave é por usuário
    assert r3.status_code == 202 and r3.json()["id"] != r1.json()["id"]
    with estado.banco.conexao() as c:
        n = c.execute("SELECT count(*) AS n FROM trabalhos WHERE chave_idempotencia = 'pedido-123'").fetchone()["n"]
    assert n == 2


def test_openapi_documentado_para_integradores(app):
    c = TestClient(app)
    esquema = c.get("/api/openapi.json")
    assert esquema.status_code == 200
    doc = esquema.json()
    assert doc["info"]["title"] == "AutosPDF"
    caminhos = set(doc["paths"])
    for essencial in ("/api/v1/arquivos", "/api/v1/operacoes", "/api/v1/operacoes/{op_id}", "/api/v1/trabalhos/{trabalho_id}",
                      "/api/v1/versoes/{versao_id}/conteudo", "/api/v1/chaves-api"):
        assert essencial in caminhos, essencial
    pagina = c.get("/api/docs")
    assert pagina.status_code == 200 and "swagger" in pagina.text.lower()


def test_painel_de_uso_por_usuario_equipe_e_operacao(contas, admin, pdfs, executor):
    ana, bruno = contas["ana"], contas["bruno"]
    v = _doc(ana, "Para o painel.pdf", pdfs["anexo.pdf"])["versao_atual"]["id"]
    _, t = ana.operar("girar", [v], executor, angulo="90")
    assert t["estado"] == "concluido"
    assert bruno.get("/api/v1/uso").status_code == 403  # só administração
    assert admin.get("/api/v1/uso", params={"dias": 0}).status_code == 422
    r = admin.get("/api/v1/uso", params={"dias": 7})
    assert r.status_code == 200, r.text
    u = {x["email"]: x for x in r.json()["usuarios"]}["ana@teste.local"]
    assert u["trabalhos"] >= 1 and u["concluidos"] >= 1 and u["documentos"] >= 1 and u["bytes_armazenados"] > 0
    assert any(o["operacao"] == "girar" and o["trabalhos"] >= 1 for o in r.json()["operacoes"])
    equipes = {e["nome"]: e for e in r.json()["equipes"]}
    assert any(e["trabalhos"] >= 1 for e in equipes.values())
    assert "Para o painel" not in r.text  # nenhum nome de documento no painel


def test_fila_com_varios_trabalhadores_executa_cada_trabalho_uma_vez(contas, pdfs, estado):
    """CLU-01: três trabalhadores concorrentes (como três contêineres "trabalhador") disputam a mesma fila."""
    import threading
    ana = contas["ana"]
    ids = []
    for i in range(9):
        v = _doc(ana, f"Fila {i}.pdf", pdfs["anexo.pdf"])["versao_atual"]["id"]
        r = ana.post("/api/v1/operacoes/girar", json={"entradas": [v], "parametros": {"angulo": "90"}})
        assert r.status_code == 202
        ids.append(r.json()["id"])
    feitos: dict[str, list[str]] = {}
    trava, largada = threading.Lock(), threading.Barrier(3)

    def trabalhador(nome: str) -> None:
        ex = estado.executor()
        ex.nome = nome
        original = ex.reivindicar

        def reivindicar():
            t = original()
            if t is not None:
                with trava:
                    feitos.setdefault(str(t["id"]), []).append(nome)
            return t
        ex.reivindicar = reivindicar
        largada.wait()
        while ex.executar_um():
            pass

    threads = [threading.Thread(target=trabalhador, args=(f"no-{k}",)) for k in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=300)
    assert all(len(feitos.get(i, [])) == 1 for i in ids), feitos  # cada trabalho reivindicado uma única vez
    assert len({feitos[i][0] for i in ids}) >= 2, feitos  # o trabalho foi de fato dividido entre nós
    with estado.banco.conexao() as c:
        linhas = c.execute("SELECT estado, tentativas FROM trabalhos WHERE id = ANY(%s::uuid[])", (ids,)).fetchall()
    assert [(x["estado"], x["tentativas"]) for x in linhas] == [("concluido", 1)] * 9


def test_metricas_prometheus_so_para_administracao(app, admin, contas, pdfs, executor):
    ana = contas["ana"]
    v = _doc(ana, "Cliente Secreto Ltda.pdf", pdfs["anexo.pdf"])["versao_atual"]["id"]
    ana.operar("girar", [v], executor, angulo="90")
    assert ana.get("/api/v1/metricas").status_code == 403
    assert TestClient(app).get("/api/v1/metricas").status_code == 401
    chave = admin.post("/api/v1/chaves-api", json={"nome": "prometheus", "escopos": ["admin"]}).json()["chave"]
    r = TestClient(app).get("/api/v1/metricas", headers={"Authorization": "Bearer " + chave})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    texto = r.text
    assert '# TYPE autospdf_trabalhos gauge' in texto
    assert 'autospdf_trabalhos{estado="concluido",operacao="girar"}' in texto
    assert "autospdf_fila_pendentes " in texto and "autospdf_objetos_bytes " in texto
    assert "Cliente Secreto" not in texto and "ana@" not in texto  # sem nomes de arquivos nem pessoas
    for linha in texto.splitlines():  # formato de exposição válido: comentário ou "nome{rótulos} valor"
        assert linha.startswith("#") or len(linha.rsplit(" ", 1)) == 2 and float(linha.rsplit(" ", 1)[1]) >= 0, linha


def test_favoritas_ficam_na_conta_e_so_aceitam_ferramentas_do_catalogo(contas):
    ana, bruno = contas["ana"], contas["bruno"]
    rota = "/api/v1/eu/preferencias"
    r = ana.patch(rota, json={"favoritas": ["unir", "comprimir", "unir"]})
    assert r.status_code == 200 and r.json()["preferencias"]["favoritas"] == ["unir", "comprimir"]  # sem repetir, na ordem dada
    assert ana.get("/api/v1/eu").json()["preferencias"]["favoritas"] == ["unir", "comprimir"]
    assert "favoritas" not in bruno.get("/api/v1/eu").json()["preferencias"]  # é de cada pessoa

    for ruim in ("unir", {"unir": 1}, ["nao_existe"], [["unir"]], [1], ["unir"] * 200):
        assert ana.patch(rota, json={"favoritas": ruim}).status_code == 422, ruim
    assert ana.get("/api/v1/eu").json()["preferencias"]["favoritas"] == ["unir", "comprimir"]  # a recusa não apaga as anteriores

    assert ana.patch(rota, json={"tema": "dark"}).status_code == 200
    guardadas = ana.get("/api/v1/eu").json()["preferencias"]
    assert guardadas["tema"] == "dark" and guardadas["favoritas"] == ["unir", "comprimir"]
    assert ana.patch(rota, json={"favoritas": []}).json()["preferencias"]["favoritas"] == []
