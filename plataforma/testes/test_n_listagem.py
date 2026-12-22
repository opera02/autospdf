"""Listagem de arquivos com mais itens do que cabem numa página: total, paginação estável, busca por nome e filtro por
pasta no servidor, sempre dentro da autorização por objeto, e o aviso equivalente no MCP. Só contas e PDFs sintéticos."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from conftest import Usuario

LISTAR = "/api/v1/arquivos/listar"
PAGINA = 500   # máximo por resposta na API
PAGINA_MCP = 200
ANTIGA = "Procuração antiga 100%_final.pdf"


def _conta(app, admin, nome: str, email: str) -> Usuario:
    r = admin.post("/api/v1/usuarios", json={"nome": nome, "email": email})
    assert r.status_code == 201, r.text
    return Usuario(app, email, r.json()["senha_inicial"])


def _semear(estado, modelo: dict, linhas: list[tuple[str, str]]) -> list[str]:
    """Cria documentos do mesmo dono reaproveitando o conteúdo do modelo, do mais novo para o mais antigo.
    De 50 em 50 a data é idêntica, como em arquivos criados na mesma transação: só o id desempata."""
    base = datetime.now(timezone.utc) - timedelta(days=1)
    ids = []
    with estado.banco.conexao() as c:
        for i, (nome, pasta) in enumerate(linhas):
            did = uuid.uuid4()
            em = base - timedelta(minutes=i // 50)
            c.execute("INSERT INTO documentos (id, dono_id, pasta, nome, criado_em) SELECT %s, dono_id, %s, %s, %s FROM documentos WHERE id = %s",
                      (did, pasta, nome, em, modelo["id"]))
            c.execute("""INSERT INTO versoes (id, documento_id, numero, blob_id, sha256, tamanho, paginas, assinado, origem, criado_por, criado_em)
                         SELECT %s, %s, 1, blob_id, sha256, tamanho, paginas, assinado, origem, criado_por, %s FROM versoes WHERE id = %s""",
                      (uuid.uuid4(), did, em, modelo["versao_atual"]["id"]))
            ids.append(str(did))
    return ids


@pytest.fixture(scope="module")
def acervo(app, admin, estado, pdfs):
    """Lia tem 620 arquivos: 1 recente e 619 antigos, o último deles numa pasta própria."""
    lia = _conta(app, admin, "Lia Volume", "lia@teste.local")
    modelo = lia.enviar("Mais recente.pdf", pdfs["anexo.pdf"]).json()
    linhas = [(f"Peça {i:03d}.pdf", "/Processos/2026" if i % 10 == 0 else "/Processos antigos" if i % 10 == 1 else "/")
              for i in range(618)]
    ids = _semear(estado, modelo, [*linhas, (ANTIGA, "/Processos")])
    return {"lia": lia, "modelo": modelo, "ids": [modelo["id"], *ids], "antiga": ids[-1], "total": 620}


def _percorrer(buscar) -> list[dict]:
    """Segue `proximo` até o fim; `buscar(cursor)` devolve a resposta em JSON."""
    itens, cursor = [], None
    for _ in range(100):
        r = buscar(cursor)
        itens += r["arquivos"]
        cursor = r["proximo"]
        if cursor is None:
            return itens
    raise AssertionError("a paginação não termina")


def _listar(u: Usuario, **pedido) -> dict:
    r = u.post(LISTAR, json=pedido)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ o defeito
def test_lista_maior_que_a_pagina_avisa_e_da_acesso_a_todos(acervo):
    lia = acervo["lia"]
    r = lia.get("/api/v1/arquivos").json()
    faltam = set(acervo["ids"]) - {a["id"] for a in r["arquivos"]}
    assert len(r["arquivos"]) == PAGINA and len(faltam) == 120
    assert r.get("total") == acervo["total"], f"faltam {len(faltam)} arquivos na resposta e nada avisa"
    assert r["proximo"]
    itens = _percorrer(lambda cur: lia.get("/api/v1/arquivos", params={"cursor": cur} if cur else {}).json())
    assert len(itens) == acervo["total"] and {a["id"] for a in itens} == set(acervo["ids"])


# ------------------------------------------------------------------ paginação
def test_paginas_nao_repetem_nem_pulam_com_datas_iguais(acervo):
    itens = _percorrer(lambda cur: _listar(acervo["lia"], limite=37, cursor=cur))
    ids = [a["id"] for a in itens]
    assert len(ids) == len(set(ids)) == acervo["total"]
    datas = [a["criado_em"] for a in itens]
    assert datas == sorted(datas, reverse=True)


def test_ultima_pagina_exata_nao_promete_mais(acervo):
    r = _listar(acervo["lia"], pasta="/Processos", limite=63)
    assert len(r["arquivos"]) == r["total"] == 63 and r["proximo"] is None


def test_arquivo_novo_ou_excluido_entre_paginas_nao_desloca_a_lista(app, admin, estado, pdfs):
    nina = _conta(app, admin, "Nina Teste", "nina@teste.local")
    modelo = nina.enviar("Nota 00.pdf", pdfs["anexo.pdf"]).json()
    _semear(estado, modelo, [(f"Nota {i:02d}.pdf", "/") for i in range(1, 12)])
    antes = [a["id"] for a in _listar(nina)["arquivos"]]
    p1 = _listar(nina, limite=5)
    nina.enviar("Chegou depois.pdf", pdfs["anexo.pdf"])
    assert nina.delete(f"/api/v1/arquivos/{p1['arquivos'][2]['id']}", params={"confirmar": "true"}).status_code == 200
    p2 = _listar(nina, limite=5, cursor=p1["proximo"])
    assert [a["id"] for a in p2["arquivos"]] == antes[5:10]


@pytest.mark.parametrize("cursor", ["x", "!!!!", "MjAyNi0wMS0wMQ", "MjAyNi0wMS0wMVQwMDowMDowMHx4", "A" * 200])
def test_cursor_adulterado_e_recusado(acervo, cursor):
    for r in (acervo["lia"].post(LISTAR, json={"cursor": cursor}), acervo["lia"].get("/api/v1/arquivos", params={"cursor": cursor})):
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "cursor_invalido"


@pytest.mark.parametrize("pedido", [{"limite": 0}, {"limite": PAGINA + 1}, {"escopo": "de-outros"}, {"nome": "x" * 201}, {"nome": "a\x00b"},
                                    {"dono_id": "ana"}, {"documentos": ["1"]}])
def test_pedido_invalido_e_recusado_sem_repetir_o_valor(acervo, pedido):
    r = acervo["lia"].post(LISTAR, json=pedido)
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "requisicao_invalida"
    assert str(next(iter(pedido.values()))) not in r.text


# ------------------------------------------------------------------ busca e pasta no servidor
@pytest.mark.parametrize("termo", ["procuração ANTIGA", "PROCURAÇÃO", "100%_final", "  antiga  ", "procurac\u0327a\u0303o"])
def test_busca_acha_o_arquivo_que_nao_veio_na_primeira_pagina(acervo, termo):
    assert acervo["antiga"] not in {a["id"] for a in acervo["lia"].get("/api/v1/arquivos").json()["arquivos"]}
    r = _listar(acervo["lia"], nome=termo)
    assert [a["id"] for a in r["arquivos"]] == [acervo["antiga"]] and r["total"] == 1 and r["proximo"] is None


@pytest.mark.parametrize("termo, total", [("procuracao", 1), ("PROCURACAO ANTIGA", 1), ("peca 1", 100), ("mais recénte", 1), ("pêca 1", 100)])
def test_busca_nao_diferencia_acentos_nem_cedilha(acervo, termo, total):
    """Quem digita sem acento acha o nome acentuado, e o contrário também."""
    assert _listar(acervo["lia"], nome=termo)["total"] == total


@pytest.mark.parametrize("nome, termo", [("Ação de Cobrança.pdf", "acao de cobranca"), ("ÓRGÃO JULGADOR.pdf", "orgao"), ("Acordo nº 3.pdf", "nº 3")])
def test_busca_sem_acentos_vale_para_maiusculas_e_preserva_os_outros_sinais(estado, acervo, nome, termo):
    ids = _semear(estado, acervo["modelo"], [(nome, "/")])
    try:
        assert [a["id"] for a in _listar(acervo["lia"], nome=termo)["arquivos"]] == ids
    finally:
        with estado.banco.conexao() as c:
            c.execute("DELETE FROM versoes WHERE documento_id = %s", (ids[0],))
            c.execute("DELETE FROM documentos WHERE id = %s", (ids[0],))


def test_curingas_do_sql_valem_como_texto(acervo):
    assert _listar(acervo["lia"], nome="%")["total"] == 1
    assert _listar(acervo["lia"], nome="_")["total"] == 1
    assert _listar(acervo["lia"], nome="Pe%0")["total"] == 0


def test_busca_pagina_so_os_resultados(acervo):
    itens = _percorrer(lambda cur: _listar(acervo["lia"], nome="peça 1", limite=40, cursor=cur))
    assert sorted(a["nome"] for a in itens) == [f"Peça {i:03d}.pdf" for i in range(100, 200)]
    assert _listar(acervo["lia"], nome="peça 1", limite=40)["total"] == 100


def test_filtro_de_pasta_inclui_subpastas_e_nao_as_vizinhas(acervo):
    r = _listar(acervo["lia"], pasta="/Processos")
    assert {a["pasta"] for a in r["arquivos"]} == {"/Processos", "/Processos/2026"} and r["total"] == 63
    assert _listar(acervo["lia"], pasta="Processos/2026/")["total"] == 62
    assert _listar(acervo["lia"], pasta="/")["total"] == acervo["total"]
    assert _listar(acervo["lia"], pasta="/Processos", nome="peça 61")["total"] == 1


def test_resumo_conta_o_acervo_inteiro(acervo):
    r = acervo["lia"].get("/api/v1/arquivos/resumo").json()
    assert r["meus"] == acervo["total"] and r["compartilhados"] == 0 and r["donos"] == []
    assert {x["pasta"]: x["arquivos"] for x in r["pastas"]} == {"/": 495, "/Processos": 1, "/Processos/2026": 62, "/Processos antigos": 62}


def test_consulta_por_ids_acompanha_a_versao_atual(acervo, pdfs):
    """É o que mantém a seleção da tela quando o arquivo está fora da página carregada."""
    lia, doc = acervo["lia"], acervo["antiga"]
    assert lia.post(f"/api/v1/arquivos/{doc}/versoes", files={"arquivo": ("x.pdf", pdfs["peticao.pdf"], "application/pdf")}).status_code == 201
    r = _listar(lia, documentos=[doc, acervo["ids"][0], str(uuid.uuid4())])
    assert {a["id"]: a["versao_atual"]["numero"] for a in r["arquivos"]} == {doc: 2, acervo["ids"][0]: 1}
    assert _listar(lia, documentos=[])["total"] == 0


def test_consulta_por_versao_acha_o_documento(acervo, contas):
    """O relatório de comparação só conhece as versões de entrada; a tela precisa do nome dos arquivos."""
    lia, antiga = acervo["lia"], acervo["antiga"]
    v = _listar(lia, documentos=[antiga])["arquivos"][0]["versao_atual"]["id"]
    assert [a["id"] for a in _listar(lia, versoes=[v, str(uuid.uuid4())])["arquivos"]] == [antiga]
    assert _listar(contas["bruno"], versoes=[v])["total"] == 0


# ------------------------------------------------------------------ autorização e sigilo
def test_listagem_so_enxerga_o_que_a_conta_pode_ler(acervo, contas):
    lia, bruno, doc = acervo["lia"], contas["bruno"], acervo["antiga"]
    pedidos = [{"nome": "Procuração antiga"}, {"documentos": [doc]}, {"dono_id": lia.id}, {"pasta": "/Processos"},
               {"escopo": "compartilhados", "nome": "Procuração antiga"}]

    def visto() -> list[bool]:
        return [doc in {a["id"] for a in _listar(bruno, **x)["arquivos"]} for x in pedidos]

    def donos() -> dict:
        return {x["id"]: x["arquivos"] for x in bruno.get("/api/v1/arquivos/resumo").json()["donos"]}

    assert not any(visto()) and lia.id not in donos()
    assert _listar(bruno, documentos=[doc])["total"] == 0  # nem o total revela que o arquivo existe
    r = lia.post(f"/api/v1/arquivos/{doc}/compartilhamentos", json={"tipo": "usuario", "alvo_id": bruno.id, "confirmar_sem_verificacao": True})
    assert r.status_code == 201, r.text
    assert all(visto()) and donos()[lia.id] == 1
    assert _listar(bruno, dono_id=lia.id)["total"] == 1  # só o compartilhado, não o acervo da Lia
    assert _listar(bruno, escopo="meus", nome="Procuração antiga")["total"] == 0
    assert "/Processos" not in {x["pasta"] for x in bruno.get("/api/v1/arquivos/resumo").json()["pastas"]}  # pastas são do dono
    assert lia.delete(f"/api/v1/compartilhamentos/{r.json()['id']}").status_code == 200
    assert not any(visto()) and lia.id not in donos()


def test_chave_precisa_do_escopo_de_leitura(app, acervo):
    chaves = {e: acervo["lia"].post("/api/v1/chaves-api", json={"nome": e, "escopos": [e]}).json()["chave"]
              for e in ("arquivos:ler", "operacoes:executar")}
    c = TestClient(app)
    for escopo, esperado in (("arquivos:ler", 200), ("operacoes:executar", 403)):
        h = {"Authorization": "Bearer " + chaves[escopo]}
        assert c.post(LISTAR, headers=h, json={}).status_code == esperado
        assert c.get("/api/v1/arquivos/resumo", headers=h).status_code == esperado
    assert c.post(LISTAR, json={}).status_code == 401


def test_nome_e_pasta_procurados_nao_vao_para_url_nem_registros(app, acervo, estado, caplog):
    termo, pasta = "Sigiloso-Fulano-de-Tal", "/Cliente-Beltrano"
    with caplog.at_level(logging.DEBUG):
        assert _listar(acervo["lia"], nome=termo, pasta=pasta)["total"] == 0
        assert acervo["lia"].post(LISTAR, json={"nome": termo, "pasta": pasta, "limite": 0}).status_code == 422
    assert termo not in caplog.text and pasta not in caplog.text
    with estado.banco.conexao() as c:
        auditoria = json.dumps(c.execute("SELECT * FROM auditoria").fetchall(), default=str, ensure_ascii=False)
    assert termo not in auditoria and pasta not in auditoria
    # O GET, cujos parâmetros iriam para registros de acesso, não oferece esses filtros.
    rotas = app.openapi()["paths"]
    assert {p["name"] for p in rotas["/api/v1/arquivos"]["get"].get("parameters", [])} == {"escopo", "cursor", "limite"}


# ------------------------------------------------------------------ MCP
def _mcp(app, chave: str, **argumentos) -> list[dict]:
    r = TestClient(app).post("/mcp", headers={"Authorization": "Bearer " + chave}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "listar_arquivos", "arguments": argumentos}})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_mcp_informa_que_ha_mais_e_continua_pelo_cursor(app, acervo, contas):
    chave = acervo["lia"].post("/api/v1/chaves-api", json={"nome": "mcp", "escopos": ["arquivos:ler"]}).json()["chave"]
    vistos, cursor = [], None
    for esperado in (200, 200, 200, 20):
        conteudo = _mcp(app, chave, **({"cursor": cursor} if cursor else {}))["content"]
        itens = json.loads(conteudo[0]["text"])
        assert len(itens) == esperado and set(itens[0]) == {"documento_id", "nome", "versao_id"}
        vistos += [x["documento_id"] for x in itens]
        if esperado < PAGINA_MCP:
            assert len(conteudo) == 1
            break
        aviso = json.loads(conteudo[1]["text"])
        assert aviso["total"] == acervo["total"] and "200 de 620" in aviso["aviso"]
        cursor = aviso["cursor"]
    assert len(vistos) == len(set(vistos)) == acervo["total"] and set(vistos) == set(acervo["ids"])


def test_mcp_lista_completa_nao_traz_aviso(app, admin, pdfs):
    otto = _conta(app, admin, "Otto Teste", "otto@teste.local")
    otto.enviar("Único.pdf", pdfs["anexo.pdf"])
    chave = otto.post("/api/v1/chaves-api", json={"nome": "mcp", "escopos": ["arquivos:ler"]}).json()["chave"]
    conteudo = _mcp(app, chave)["content"]
    assert len(conteudo) == 1 and [x["nome"] for x in json.loads(conteudo[0]["text"])] == ["Único.pdf"]


def test_mcp_recusa_cursor_adulterado(app, acervo):
    chave = acervo["lia"].post("/api/v1/chaves-api", json={"nome": "mcp2", "escopos": ["arquivos:ler"]}).json()["chave"]
    r = _mcp(app, chave, cursor="x")
    assert r["isError"] is True and json.loads(r["content"][0]["text"])["erro"] == "cursor_invalido"


def test_mcp_descreve_a_continuacao(app, acervo):
    chave = acervo["lia"].post("/api/v1/chaves-api", json={"nome": "mcp3", "escopos": ["arquivos:ler"]}).json()["chave"]
    r = TestClient(app).post("/mcp", headers={"Authorization": "Bearer " + chave}, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()
    f = next(t for t in r["result"]["tools"] if t["name"] == "listar_arquivos")
    assert f["inputSchema"]["properties"]["cursor"]["type"] == "string" and "cursor" in f["description"]
