"""Automações (AUT-01), lotes (PRO-02) e pastas monitoradas (AUT-02), com PDFs sintéticos e o núcleo real."""
from __future__ import annotations

import io

from fastapi.testclient import TestClient
from pypdf import PdfReader

from autospdf import sinteticos

P = sinteticos.Pagina


def _pdf(n: int, rotulo: str) -> bytes:
    return sinteticos.montar_pdf([P().texto(72, 760, f"{rotulo} folha {i}", 20).texto(72, 600, "CPF 123.456.789-00", 12)
                                  for i in range(1, n + 1)], rotulo)


def _doc(u, nome, dados, pasta="/"):
    r = u.c.post("/api/v1/arquivos", files={"arquivo": (nome, dados, "application/pdf")}, data={"pasta": pasta},
                 headers={"X-CSRF-Token": u.c.cookies["autospdf_csrf"]})
    assert r.status_code == 201, r.text
    return r.json()


def _ler(u, versao_id) -> PdfReader:
    r = u.get(f"/api/v1/versoes/{versao_id}/conteudo")
    assert r.status_code == 200
    return PdfReader(io.BytesIO(r.content))


PASSOS = [
    {"operacao": "remover_paginas", "parametros": {"paginas": "2"}},
    {"operacao": "girar", "parametros": {"angulo": "90"}},
    {"operacao": "tarjar_texto", "parametros": {"termos": "123.456.789-00", "rasterizar": False}},
    {"operacao": "numerar_paginas", "parametros": {}},
]


def test_automacao_encadeia_passos_e_protege_termos(app, contas, executor, estado):
    ana, bruno = contas["ana"], contas["bruno"]
    r = ana.post("/api/v1/automacoes", json={"nome": "Preparar para protocolo", "passos": PASSOS})
    assert r.status_code == 201, r.text
    a = r.json()
    assert [x["operacao"] for x in a["passos"]] == [x["operacao"] for x in PASSOS]
    assert a["passos"][2]["parametros"]["termos"] == "••••"  # termo de tarja nunca volta
    with estado.banco.conexao() as c:
        bruto = c.execute("SELECT passos::text AS t FROM automacoes WHERE id = %s", (a["id"],)).fetchone()["t"]
    assert "123.456.789-00" not in bruto and "selado:" in bruto  # selado no chaveiro, não em claro no banco

    d = _doc(ana, "Petição longa.pdf", _pdf(3, "Peticao"))
    _, t = ana.operar("executar_automacao", [d["versao_atual"]["id"]], executor, automacao=a["id"])
    assert t["estado"] == "concluido", t
    conf = t["resultado"]["conferencia"]
    assert conf["automacao"]["nome"] == "Preparar para protocolo" and [x["passo"] for x in conf["passos"]] == [1, 2, 3, 4]
    leitor = _ler(ana, t["resultado"]["saidas"][0]["versao_id"])
    assert len(leitor.pages) == 2  # página 2 removida
    assert all(int(pg.get("/Rotate", 0)) % 360 == 90 for pg in leitor.pages)
    texto = "\n".join(pg.extract_text() for pg in leitor.pages)
    assert "Peticao folha 1" in texto and "Peticao folha 3" in texto and "folha 2" not in texto
    assert "123.456.789-00" not in texto  # tarjado de fato
    assert t["resultado"].get("verificacoes"), t["resultado"]  # tarja ⇒ verificação PdfCraft no resultado final
    assert next(x for x in ana.get("/api/v1/automacoes").json()["automacoes"] if x["id"] == a["id"])["execucoes"] == 1

    # isolamento: Bruno não vê, não executa, não altera
    vb = _doc(bruno, "Do Bruno.pdf", _pdf(1, "Bruno"))["versao_atual"]["id"]
    assert bruno.get(f"/api/v1/automacoes/{a['id']}").status_code == 404
    assert bruno.post("/api/v1/operacoes/executar_automacao", json={"entradas": [vb], "parametros": {"automacao": a["id"]}}).status_code == 404
    assert bruno.patch(f"/api/v1/automacoes/{a['id']}", json={"ativa": False}).status_code == 404
    assert a["id"] not in {x["id"] for x in bruno.get("/api/v1/automacoes").json()["automacoes"]}


def test_automacao_recusa_passos_invalidos_e_mcp_nao_cria(app, contas):
    ana = contas["ana"]
    casos = [
        ([{"operacao": "assinar_certificado", "parametros": {}}], "operacao_nao_automatizavel"),
        ([{"operacao": "comparar", "parametros": {}}], "operacao_nao_automatizavel"),
        ([{"operacao": "dividir", "parametros": {"paginas": "1"}}, {"operacao": "girar", "parametros": {}}], "passo_fora_de_ordem"),
        ([{"operacao": "girar", "parametros": {"angulo": "45"}}], "parametro_invalido"),
        ([{"operacao": "girar", "parametros": {"inexistente": 1}}], "parametro_invalido"),
        ([{"operacao": "girar"}] * 11, None),  # mais de 10 passos: recusado pelo modelo do pedido
    ]
    for passos, codigo in casos:
        r = ana.post("/api/v1/automacoes", json={"nome": "x", "passos": passos})
        assert r.status_code == 422, (passos, r.text)
        if codigo:
            assert r.json()["erro"]["codigo"] == codigo, r.text
    chave = ana.post("/api/v1/chaves-api", json={"nome": "ia", "escopos": ["arquivos:ler", "operacoes:executar"]}).json()["chave"]
    c = TestClient(app)
    corpo = c.post("/mcp", headers={"Authorization": "Bearer " + chave}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()
    nomes = {x["name"] for x in corpo["result"]["tools"]}
    assert not any("automac" in n for n in nomes)  # o MCP não ganhou ferramenta de criar regra permanente
    # pela API (integração do próprio usuário) pode criar; o canal MCP não chega às rotas REST
    r = c.post("/api/v1/automacoes", headers={"Authorization": "Bearer " + chave},
               json={"nome": "Via API", "passos": [{"operacao": "comprimir", "parametros": {}}]})
    assert r.status_code == 201, r.text


def test_lote_aplica_a_varios_arquivos_tudo_ou_nada(contas, executor, estado):
    ana, bruno = contas["ana"], contas["bruno"]
    vs = [_doc(ana, f"Lote {i}.pdf", _pdf(2, f"Lote{i}"))["versao_atual"]["id"] for i in range(3)]
    alheia = _doc(bruno, "Alheio.pdf", _pdf(1, "Alheio"))["versao_atual"]["id"]
    r = ana.post("/api/v1/lotes", json={"operacao": "girar", "entradas": vs + [alheia], "parametros": {"angulo": "180"}})
    assert r.status_code == 404  # tudo ou nada: um arquivo inacessível recusa o lote inteiro
    with estado.banco.conexao() as c:
        assert c.execute("SELECT count(*) AS n FROM trabalhos WHERE lote_id IS NOT NULL AND solicitante_id = %s",
                         (ana.id,)).fetchone()["n"] == 0
    assert ana.post("/api/v1/lotes", json={"operacao": "unir", "entradas": vs}).status_code == 422
    assert ana.post("/api/v1/lotes", json={"operacao": "girar", "entradas": [vs[0], vs[0]]}).status_code == 422
    r = ana.post("/api/v1/lotes", json={"operacao": "girar", "entradas": vs, "parametros": {"angulo": "180"}})
    assert r.status_code == 202, r.text
    lote = r.json()
    assert lote["total"] == 3 and len({t["id"] for t in lote["trabalhos"]}) == 3
    executor.executar_pendentes()
    st = ana.get(f"/api/v1/lotes/{lote['lote_id']}").json()
    assert st["por_estado"] == {"concluido": 3}, st
    for t in st["trabalhos"]:
        assert all(int(pg.get("/Rotate", 0)) == 180 for pg in _ler(ana, t["resultado"]["saidas"][0]["versao_id"]).pages)
    assert bruno.get(f"/api/v1/lotes/{lote['lote_id']}").status_code == 404

    # lote de uma automação
    a = ana.post("/api/v1/automacoes", json={"nome": "Só comprimir", "passos": [{"operacao": "comprimir", "parametros": {}}]}).json()
    r = ana.post("/api/v1/lotes", json={"operacao": "executar_automacao", "entradas": vs[:2], "parametros": {"automacao": a["id"]}})
    assert r.status_code == 202, r.text
    executor.executar_pendentes()
    assert ana.get(f"/api/v1/lotes/{r.json()['lote_id']}").json()["por_estado"] == {"concluido": 2}


def test_pasta_monitorada_dispara_automacao(contas, executor):
    ana, bruno = contas["ana"], contas["bruno"]
    r = ana.post("/api/v1/automacoes", json={"nome": "Entrada do protocolo", "pasta_monitorada": "/Protocolo/Entrada",
                                             "destino": "novo_documento",
                                             "passos": [{"operacao": "numerar_paginas", "parametros": {}}]})
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["pasta_monitorada"] == "/Protocolo/Entrada"
    dup = ana.post("/api/v1/automacoes", json={"nome": "Outra", "pasta_monitorada": "/Protocolo/Entrada",
                                               "passos": [{"operacao": "comprimir", "parametros": {}}]})
    assert dup.status_code == 409 and dup.json()["erro"]["codigo"] == "pasta_ja_monitorada"

    fora = _doc(ana, "Fora da pasta.pdf", _pdf(1, "Fora"), pasta="/Outros")
    assert fora["automacao"] is None
    d = _doc(ana, "Recebido.pdf", _pdf(2, "Recebido"), pasta="/Protocolo/Entrada")
    assert d["automacao"]["estado"] == "enfileirada" and d["automacao"]["nome"] == "Entrada do protocolo"
    # a pasta de Bruno com o mesmo nome não dispara a automação da Ana
    assert _doc(bruno, "Do Bruno.pdf", _pdf(1, "B"), pasta="/Protocolo/Entrada")["automacao"] is None
    executor.executar_pendentes()
    t = ana.get(f"/api/v1/trabalhos/{d['automacao']['trabalho_id']}").json()
    assert t["estado"] == "concluido", t
    novo = t["resultado"]["saidas"][0]
    assert novo["documento_id"] != d["id"]  # destino: novo documento; o original continua intacto
    assert ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content == _pdf(2, "Recebido")
    texto = "\n".join(pg.extract_text() for pg in _ler(ana, novo["versao_id"]).pages)
    assert "Recebido folha 1" in texto

    # desativada: não dispara; removida: some
    assert ana.patch(f"/api/v1/automacoes/{a['id']}", json={"ativa": False}).status_code == 200
    assert _doc(ana, "Depois.pdf", _pdf(1, "Depois"), pasta="/Protocolo/Entrada")["automacao"] is None
    assert ana.delete(f"/api/v1/automacoes/{a['id']}").status_code == 200
    assert ana.get(f"/api/v1/automacoes/{a['id']}").status_code == 404
