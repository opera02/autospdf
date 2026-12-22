"""Fluxo da primeira entrega, na ordem pedida (testes dependem dos anteriores do mesmo arquivo).

1. instalação limpa: banco vazio, migração, chaveiro novo, admin inicial por segredo, saúde;
2. Ana une petição + anexo pelo núcleo Stirling, com reordenação, e salva em Meus arquivos;
3. leitores independentes (pypdf e pdftotext) conferem a ordem; hashes dos originais intactos;
4. "reinício": nova instância sobre o mesmo banco e volumes; persistência e auditoria íntegra;
5. Verificar tarjas (PdfCraft) nos quatro cenários e vínculo com a versão exata;
6. Bruno (outra equipe) sem acesso; compartilhamento, leitura, revogação e repetição;
7. arquivo inválido: erro legível e temporários removidos.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from autospdf import sinteticos
from autospdf.app import criar_app
from autospdf.adaptadores.pdfcraft import PdfCraft

CTX: dict = {}
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


def textos_pypdf(dados: bytes) -> list[str]:
    return [(p.extract_text() or "").strip() for p in PdfReader(io.BytesIO(dados)).pages]


def textos_pdftotext(dados: bytes) -> list[str] | None:
    exe = shutil.which("pdftotext")
    if not exe:
        return None
    with tempfile.TemporaryDirectory() as d:
        arq = Path(d) / "x.pdf"
        arq.write_bytes(dados)
        saida = subprocess.run([exe, "-enc", "UTF-8", str(arq), "-"], capture_output=True, timeout=60, check=True).stdout
    paginas = saida.decode("utf-8").split("\f")  # o pdftotext termina cada página com \f
    return [p.strip() for p in paginas[: len(PdfReader(io.BytesIO(dados)).pages)]]


def primeira_linha(t: str) -> str:
    return t.strip().splitlines()[0].strip() if t.strip() else ""


# ---------------------------------------------------------------------------- 1. instalação limpa
def test_01_instalacao_limpa(app, estado, admin, config):
    c = app.state.cliente_principal
    assert c.get("/saude").json()["estado"] == "ok"
    pronto = c.get("/pronto")
    assert pronto.status_code == 200, pronto.text
    assert pronto.json()["componentes"] == {"banco": "ok", "nucleo": "ok", "armazenamento": "ok", "servidores": "ok", "verificador": "ok"}
    with estado.banco.conexao() as cx:
        assert cx.execute("SELECT count(*) AS n FROM usuarios").fetchone()["n"] == 1  # só o admin inicial
        assert cx.execute("SELECT count(*) AS n FROM documentos").fetchone()["n"] == 0
        migr = [r["versao"] for r in cx.execute("SELECT versao FROM esquema_migracoes").fetchall()]
    from importlib import resources
    assert migr == sorted(f.name.removesuffix(".sql") for f in resources.files("autospdf.migracoes").iterdir() if f.name.endswith(".sql"))
    assert config.arquivo_chaves.exists()
    # Sem login não há acesso a nada.
    assert c.get("/api/v1/arquivos").status_code == 401
    # Segunda inicialização não cria outro admin nem altera o existente.
    estado.garantir_admin_inicial()
    with estado.banco.conexao() as cx:
        assert cx.execute("SELECT count(*) AS n FROM usuarios WHERE papel = 'admin'").fetchone()["n"] == 1


# ---------------------------------------------------------------------------- 2-3. união
def test_02_ana_une_peticao_e_anexo(contas, pdfs, executor):
    ana = contas["ana"]
    r_pet = ana.enviar("Petição.pdf", pdfs["peticao.pdf"])
    r_anx = ana.enviar("Anexo 1.pdf", pdfs["anexo.pdf"])
    assert r_pet.status_code == 201 and r_anx.status_code == 201, (r_pet.text, r_anx.text)
    pet, anx = r_pet.json(), r_anx.json()
    CTX.update(pet=pet, anx=anx)
    assert pet["versao_atual"]["paginas"] == 2 and anx["versao_atual"]["paginas"] == 1
    assert pet["versao_atual"]["sha256"] == sha(pdfs["peticao.pdf"])

    # Ana seleciona o anexo ANTES da petição e depois move a petição para a primeira posição
    # (a interface envia a ordem final da seleção; é ela que o servidor usa).
    selecao = [anx["versao_atual"]["id"], pet["versao_atual"]["id"]]
    selecao.insert(0, selecao.pop(1))
    r, t = ana.operar("unir", selecao, executor, nome_saida="Petição com anexo")
    assert r.status_code == 202, r.text
    assert t["estado"] == "concluido", t
    saida = t["resultado"]["saidas"][0]
    assert saida["paginas"] == 3
    assert t["resultado"]["conferencia"]["estado"] == "conferida"
    CTX["unido"] = saida

    lista = ana.get("/api/v1/arquivos?escopo=meus").json()["arquivos"]
    nomes = {a["nome"] for a in lista}
    assert "Petição com anexo.pdf" in nomes


def test_03_ordem_conferida_por_leitores_independentes(contas, pdfs):
    ana = contas["ana"]
    dados = ana.get(f"/api/v1/versoes/{CTX['unido']['versao_id']}/conteudo").content
    CTX["unido_bytes"] = dados
    assert sha(dados) == CTX["unido"]["sha256"]
    linhas = [primeira_linha(t) for t in textos_pypdf(dados)]
    assert linhas == ["Petição 1", "Petição 2", "Anexo 1"], linhas
    pt = textos_pdftotext(dados)
    if pt is not None:
        assert [primeira_linha(t) for t in pt] == ["Petição 1", "Petição 2", "Anexo 1"], pt
    # Originais preservados e inalterados (mesmo hash do envio).
    for chave, nome in (("pet", "peticao.pdf"), ("anx", "anexo.pdf")):
        orig = ana.get(f"/api/v1/versoes/{CTX[chave]['versao_atual']['id']}/conteudo").content
        assert sha(orig) == sha(pdfs[nome])
    # Linhagem registrada na ordem da união.
    det = ana.get(f"/api/v1/arquivos/{CTX['unido']['documento_id']}").json()
    assert det["versoes"][0]["origens"] == [CTX["pet"]["versao_atual"]["id"], CTX["anx"]["versao_atual"]["id"]]


# ---------------------------------------------------------------------------- 4. reinício
def test_04_reinicio_persistencia_e_auditoria(app, config, contas, admin):
    # Nova instância completa (novo pool, novo chaveiro carregado do disco, nova migração idempotente).
    nova = criar_app(config, iniciar_trabalhadores=False)
    with TestClient(nova) as c:
        r = c.post("/api/v1/sessao", json={"email": "ana@teste.local", "senha": contas["senhas"]["ana@teste.local"]})
        assert r.status_code == 200
        lista = c.get("/api/v1/arquivos").json()["arquivos"]
        assert {a["nome"] for a in lista} >= {"Petição.pdf", "Anexo 1.pdf", "Petição com anexo.pdf"}
        dados = c.get(f"/api/v1/versoes/{CTX['unido']['versao_id']}/conteudo").content
        assert sha(dados) == CTX["unido"]["sha256"]
    cadeia = admin.get("/api/v1/auditoria/verificar").json()
    assert cadeia["integra"] is True and cadeia["registros"] > 10
    acoes = {r["acao"] for r in admin.get("/api/v1/auditoria?limite=500").json()["registros"]}
    assert {"documento.enviar", "trabalho.criar", "operacao.unir", "versao.baixar", "sessao.entrar"} <= acoes


def test_04b_auditoria_somente_insercao(estado):
    import psycopg

    with pytest.raises(psycopg.errors.RaiseException):
        with estado.banco.conexao() as c:
            c.execute("UPDATE auditoria SET resultado = 'sucesso' WHERE id = 1")
    with pytest.raises(psycopg.errors.RaiseException):
        with estado.banco.conexao() as c:
            c.execute("DELETE FROM auditoria")


# ---------------------------------------------------------------------------- 5. verificar tarjas
def _verificar(usuario, versao_id, executor):
    r, t = usuario.operar("verificar_tarjas", [versao_id], executor)
    assert r.status_code == 202, r.text
    assert t["estado"] == "concluido", t
    return t["resultado"]


def test_05a_tarja_falsa_aponta_pagina_e_regiao(contas, pdfs, executor):
    ana = contas["ana"]
    d = ana.enviar("Anexo tarja falsa.pdf", pdfs["anexo-tarja-falsa.pdf"]).json()
    res = _verificar(ana, d["versao_atual"]["id"], executor)
    assert res["estado"] == "indicios" and res["paginas"] == [1]
    ver = ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/verificacoes").json()["verificacoes"][0]
    assert ver["vigente"] is True
    achado = ver["achados"][0]
    assert achado["tipo"] == "covered-text" and achado["pagina"] == 1 and achado["texto_extraivel"] is True
    assert achado["retangulo"] == [66.0, 124.0, 286.0, 150.0]  # região na página (pontos PDF, origem no topo)
    CTX["falsa"] = d


def test_05b_marcacao_pendente_avisa(contas, pdfs, executor):
    ana = contas["ana"]
    d = ana.enviar("Anexo marcação pendente.pdf", pdfs["anexo-marca-pendente.pdf"]).json()
    res = _verificar(ana, d["versao_atual"]["id"], executor)
    assert res["estado"] == "indicios"
    ver = ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/verificacoes").json()["verificacoes"][0]
    assert ver["achados"][0]["tipo"] == "unapplied-mark"
    assert "não aplicada" in ver["achados"][0]["descricao"]


def test_05c_tarja_aplicada_sem_indicios_e_leitor_independente(contas, pdfs, executor):
    ana = contas["ana"]
    d = ana.enviar("Anexo tarja aplicada.pdf", pdfs["anexo-tarja-aplicada.pdf"]).json()
    res = _verificar(ana, d["versao_atual"]["id"], executor)
    assert res["estado"] == "sem_indicios"
    dados = ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content
    assert sinteticos.TRECHO_SIGILOSO not in " ".join(textos_pypdf(dados))
    pt = textos_pdftotext(dados)
    if pt is not None:
        assert sinteticos.TRECHO_SIGILOSO not in " ".join(pt)
    # Controle: no arquivo com tarja falsa o leitor independente AINDA extrai o trecho.
    falsa = ana.get(f"/api/v1/versoes/{CTX['falsa']['versao_atual']['id']}/conteudo").content
    assert sinteticos.TRECHO_SIGILOSO in " ".join(textos_pypdf(falsa))


def test_05d_falha_ou_timeout_e_inconclusiva_e_bloqueia_liberacao(contas, pdfs, estado, config, executor):
    ana = contas["ana"]
    d = ana.enviar("Anexo para timeout.pdf", pdfs["anexo.pdf"]).json()
    vid = d["versao_atual"]["id"]
    original = estado.pdfcraft
    try:
        executor.pdfcraft = PdfCraft(config.pdfcraft_cli, config.dir_temp / "pdfcraft", timeout_s=0.001)
        res = _verificar(ana, vid, executor)
        assert res["estado"] == "inconclusiva" and res["codigo"] == "tempo_excedido"
        executor.pdfcraft = PdfCraft(str(Path(config.dir_temp) / "nao-existe" / "pdfcraft-cli"), config.dir_temp / "pdfcraft")
        res = _verificar(ana, vid, executor)
        assert res["estado"] == "inconclusiva" and res["codigo"] == "componente_ausente"
    finally:
        executor.pdfcraft = original
    ver = ana.get(f"/api/v1/versoes/{vid}/verificacoes").json()["verificacoes"][0]
    assert "inconclusiva" in ver["motivo"].lower()
    # Liberação automática (link externo) bloqueada.
    r = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "link"})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "verificacao_exigida"
    # Com indícios também bloqueia.
    r = ana.post(f"/api/v1/arquivos/{CTX['falsa']['id']}/compartilhamentos", json={"tipo": "link"})
    assert r.status_code == 409


def test_05e_nada_sigiloso_em_banco_logs_ou_auditoria(estado, config):
    proibidos = [sinteticos.TRECHO_SIGILOSO, "000.111.222-33", "entrada.pdf", str(config.dir_temp), str(config.dir_dados)]
    with estado.banco.conexao() as c:
        bruto = json.dumps([
            c.execute("SELECT achados, motivo, ferramenta FROM verificacoes_tarja").fetchall(),
            c.execute("SELECT detalhe, objeto_id FROM auditoria").fetchall(),
            c.execute("SELECT parametros, resultado, erro_mensagem FROM trabalhos").fetchall(),
        ], default=str, ensure_ascii=False)
    for p in proibidos:
        assert p not in bruto, p
    assert "covered_text" not in bruto
    import re
    assert not re.search(r"pdfcraft-(?!cli\b)\w+", bruto)  # nomes de diretórios temporários da tarefa
    # Diretório temporário do verificador vazio (inclusive após o timeout).
    restos = list((config.dir_temp / "pdfcraft").glob("*")) if (config.dir_temp / "pdfcraft").exists() else []
    assert restos == []


def test_05f_verificacao_vinculada_a_versao_exata(contas, executor):
    ana = contas["ana"]
    unido = CTX["unido"]
    res = _verificar(ana, unido["versao_id"], executor)
    assert res["estado"] == "sem_indicios"
    # Alteração gera nova versão: a verificação anterior não vale para ela.
    r, t = ana.operar("numerar_paginas", [unido["versao_id"]], executor)
    assert t["estado"] == "concluido", t
    nova = t["resultado"]["saidas"][0]
    assert nova["documento_id"] == unido["documento_id"] and nova["numero"] == 2
    det = ana.get(f"/api/v1/arquivos/{unido['documento_id']}").json()
    assert det["versoes"][0]["verificacao"] is None and det["versoes"][1]["verificacao"]["estado"] == "sem_indicios"
    r = ana.post(f"/api/v1/arquivos/{unido['documento_id']}/compartilhamentos", json={"tipo": "link"})
    assert r.status_code == 409  # exige repetir a verificação
    res = _verificar(ana, nova["versao_id"], executor)
    assert res["estado"] == "sem_indicios"
    CTX["unido_v2"] = nova


# ---------------------------------------------------------------------------- 6. Bruno e compartilhamento
def _bruno_sem_acesso(bruno, doc_id, versao_id):
    assert all(a["id"] != doc_id for a in bruno.get("/api/v1/arquivos").json()["arquivos"])
    for url in (f"/api/v1/arquivos/{doc_id}", f"/api/v1/versoes/{versao_id}/conteudo", f"/api/v1/versoes/{versao_id}/miniatura",
                f"/api/v1/versoes/{versao_id}/verificacoes"):
        r = bruno.get(url)
        assert r.status_code == 404, (url, r.status_code)
        assert r.json()["erro"]["codigo"] == "nao_encontrado"
    r = bruno.post("/api/v1/operacoes/girar", json={"entradas": [versao_id], "parametros": {}})
    assert r.status_code == 404


def test_06_bruno_compartilhamento_e_revogacao(contas, admin, estado, executor):
    ana, bruno = contas["ana"], contas["bruno"]
    doc, vid = CTX["unido"]["documento_id"], CTX["unido_v2"]["versao_id"]
    _bruno_sem_acesso(bruno, doc, vid)
    # Também por API (chave) e por MCP.
    chave = bruno.post("/api/v1/chaves-api", json={"nome": "teste", "escopos": ["arquivos:ler", "operacoes:executar"]}).json()["chave"]
    CTX["chave_bruno"] = chave
    api = TestClient(bruno.c.app)
    h = {"Authorization": "Bearer " + chave}
    assert api.get(f"/api/v1/versoes/{vid}/conteudo", headers=h).status_code == 404
    mcp = api.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                            "params": {"name": "situacao_tarjas", "arguments": {"versao_id": vid}}}).json()
    assert mcp["result"]["isError"] is True
    # Admin não lê arquivos privados de terceiros.
    assert admin.get(f"/api/v1/versoes/{vid}/conteudo").status_code == 404

    # Ana compartilha a versão sem indícios com Bruno.
    r = ana.post(f"/api/v1/arquivos/{doc}/compartilhamentos", json={"tipo": "usuario", "alvo_id": bruno.id})
    assert r.status_code == 201, r.text
    comp_id = r.json()["id"]
    dados = bruno.get(f"/api/v1/versoes/{vid}/conteudo")
    assert dados.status_code == 200 and sha(dados.content) == CTX["unido_v2"]["sha256"]
    assert bruno.get(f"/api/v1/versoes/{vid}/miniatura").headers["content-type"] == "image/png"
    assert api.get(f"/api/v1/versoes/{vid}/conteudo", headers=h).status_code == 200
    lista_mcp = api.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                                  "params": {"name": "listar_arquivos", "arguments": {}}}).json()
    assert doc in lista_mcp["result"]["content"][0]["text"]
    # Bruno, leitor, não pode compartilhar nem excluir.
    assert bruno.post(f"/api/v1/arquivos/{doc}/compartilhamentos", json={"tipo": "link"}).status_code == 404
    assert bruno.delete(f"/api/v1/arquivos/{doc}?confirmar=true").status_code == 404
    # Ana revoga; o teste é repetido em todos os canais.
    assert ana.delete(f"/api/v1/compartilhamentos/{comp_id}").status_code == 200
    _bruno_sem_acesso(bruno, doc, vid)
    assert api.get(f"/api/v1/versoes/{vid}/conteudo", headers=h).status_code == 404
    with estado.banco.conexao() as c:
        negados = c.execute("SELECT count(*) AS n FROM auditoria WHERE resultado = 'negado' AND ator_id = %s", (bruno.id,)).fetchone()["n"]
    assert negados >= 10


def test_06b_equipe_e_link_externo(contas, executor):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    doc, vid = CTX["unido"]["documento_id"], CTX["unido_v2"]["versao_id"]
    r = ana.post(f"/api/v1/arquivos/{doc}/compartilhamentos", json={"tipo": "equipe", "alvo_id": contas["equipes"]["Contencioso"]})
    assert r.status_code == 201
    assert carla.get(f"/api/v1/versoes/{vid}/conteudo").status_code == 200
    assert bruno.get(f"/api/v1/versoes/{vid}/conteudo").status_code == 404  # outra equipe
    ana.delete(f"/api/v1/compartilhamentos/{r.json()['id']}")
    assert carla.get(f"/api/v1/versoes/{vid}/conteudo").status_code == 404
    # Link externo: permitido para a versão sem indícios; revogável.
    r = ana.post(f"/api/v1/arquivos/{doc}/compartilhamentos", json={"tipo": "link", "expira_em_horas": 1})
    assert r.status_code == 201, r.text
    caminho = r.json()["url"].replace("http://testserver", "")
    anonimo = TestClient(ana.c.app)
    baixado = anonimo.get(caminho)
    assert baixado.status_code == 200 and sha(baixado.content) == CTX["unido_v2"]["sha256"]
    ana.delete(f"/api/v1/compartilhamentos/{r.json()['id']}")
    assert anonimo.get(caminho).status_code == 404


# ---------------------------------------------------------------------------- 7. arquivo inválido
def test_07_arquivo_invalido_erro_legivel_e_temporarios(contas, pdfs, executor, config):
    ana = contas["ana"]
    for nome, codigo in (("nao-pdf.pdf", "formato_invalido"), ("corrompido.pdf", "pdf_incompleto")):
        r = ana.enviar(nome, pdfs[nome])
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == codigo
        assert "PDF" in r.json()["erro"]["mensagem"]
    # Passa na triagem, mas o núcleo não consegue ler: erro legível, sem nova tentativa, sem temporários.
    nucleo_tmp = Path(os.environ.get("AUTOSPDF_TESTE_NUCLEO_TMP", Path(__file__).resolve().parents[2] / "build" / "nucleo-run" / "tmp"))
    antes = set(nucleo_tmp.rglob("*")) if nucleo_tmp.exists() else set()
    d = ana.enviar("Quebrado.pdf", pdfs["corrompido-com-fim.pdf"]).json()
    r, t = ana.operar("unir", [d["versao_atual"]["id"], CTX["anx"]["versao_atual"]["id"]], executor)
    assert t["estado"] == "falhou", t
    assert t["erro"]["codigo"] == "pdf_invalido" and t["tentativas"] == 1
    assert "não pôde ser lido" in t["erro"]["mensagem"]
    r, t = ana.operar("verificar_tarjas", [d["versao_atual"]["id"]], executor)
    assert t["resultado"]["estado"] == "inconclusiva" and t["resultado"]["codigo"] == "arquivo_ilegivel"
    assert list((config.dir_temp / "pdfcraft").glob("*")) == []
    if nucleo_tmp.exists():
        novos = {p for p in set(nucleo_tmp.rglob("*")) - antes if p.is_file()}
        assert not novos, f"temporários deixados pelo núcleo: {sorted(str(p) for p in novos)[:5]}"
    # Envio grande demais é recusado antes do processamento.
    grande = b"%PDF-1.7\n" + b"0" * (config.max_upload_bytes + 10) + b"\n%%EOF\n"
    r = ana.enviar("grande.pdf", grande)
    assert r.status_code == 413 or r.json()["erro"]["codigo"] == "arquivo_grande"
