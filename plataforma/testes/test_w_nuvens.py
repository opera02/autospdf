"""Conectores do Google Drive e do Microsoft (OneDrive e SharePoint), contra os contratos simulados em nuvem_simulada.py."""

from __future__ import annotations

import hashlib
import io
from urllib.parse import parse_qs, urlparse

import pytest

from autospdf import sinteticos
from autospdf.adaptadores import nuvem
from nuvem_simulada import DRIVE_FILE, DRIVE_RO, GoogleSimulado, MicrosoftSimulado, transporte


@pytest.fixture()
def provedores(estado):
    g, m = GoogleSimulado(), MicrosoftSimulado()
    cfg = estado.config
    antes = {k: getattr(cfg, k) for k in ("google_client_id", "google_client_secret", "google_exportar", "microsoft_client_id",
                                          "microsoft_client_secret", "microsoft_locatario", "microsoft_exportar")}
    cfg.google_client_id, cfg.google_client_secret, cfg.google_exportar = g.client_id, g.client_secret, True
    cfg.microsoft_client_id, cfg.microsoft_client_secret, cfg.microsoft_exportar = m.client_id, m.client_secret, True
    cfg.microsoft_locatario = m.locatario
    estado.transporte_nuvem = transporte(g, m)
    try:
        yield {"google": g, "microsoft": m}
    finally:
        for k, v in antes.items():
            setattr(cfg, k, v)
        estado.transporte_nuvem = None
        with estado.banco.conexao() as c:
            c.execute("DELETE FROM conexoes_nuvem")
            c.execute("DELETE FROM autorizacoes_nuvem")


def _provedor(u, nome):
    return next(p for p in u.get("/api/v1/integracoes/nuvens").json()["provedores"] if p["id"] == nome)


def _conectar(u, sim, provedor, conta, conceder=None):
    r = u.post(f"/api/v1/integracoes/{provedor}/autorizar")
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    volta = sim.consentir(url, conta, conceder)
    return url, volta, u.get(f"/api/v1/integracoes/{provedor}/retorno", params=volta)


def _auditoria(estado, acao):
    with estado.banco.conexao() as c:
        return c.execute("SELECT * FROM auditoria WHERE acao = %s ORDER BY id DESC", (acao,)).fetchall()


def test_nuvens_desligadas_por_padrao(contas):
    ana = contas["ana"]
    r = ana.get("/api/v1/integracoes/nuvens")
    assert r.status_code == 200
    assert {p["id"]: (p["habilitado"], p["conectado"], p["exportar"]) for p in r.json()["provedores"]} == {
        "google": (False, False, False), "microsoft": (False, False, False)}
    for p in ("google", "microsoft"):
        r = ana.post(f"/api/v1/integracoes/{p}/autorizar")
        assert r.status_code == 404 and r.json()["erro"]["codigo"] == "integracao_desativada"
    assert ana.post("/api/v1/integracoes/dropbox/autorizar").status_code == 404


def test_google_conectar_navegar_importar_enviar(contas, provedores, estado):
    g = provedores["google"]
    ana, bruno = contas["ana"], contas["bruno"]
    url, volta, r = _conectar(ana, g, "google", "ana@exemplo.com")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert q["redirect_uri"] == "http://testserver/api/v1/integracoes/google/retorno"
    assert q["access_type"] == "offline" and q["code_challenge_method"] == "S256" and len(q["state"]) >= 40
    assert set(q["scope"].split()) == {DRIVE_RO, DRIVE_FILE}
    assert r.status_code == 200 and "conectada" in r.text
    assert 'content="0;url=/?nuvem=google&amp;conexao=ok"' in r.text
    assert "ana@exemplo.com" not in r.text and volta["code"] not in r.text  # a página não ecoa nada do provedor

    # Os tokens ficam selados no banco e o estado é de uso único.
    with estado.banco.conexao() as c:
        lin = c.execute("SELECT * FROM conexoes_nuvem WHERE provedor = 'google'").fetchone()
        assert c.execute("SELECT count(*) AS n FROM autorizacoes_nuvem").fetchone()["n"] == 0
    refresh = next(iter(g.refreshes))
    assert refresh not in lin["refresh_selado"] and lin["conta"] == "ana@exemplo.com"
    assert g.pedidos_token[-1] == {"grant_type": "authorization_code", "redirect_uri": q["redirect_uri"], "scope": None}
    assert ana.get("/api/v1/integracoes/google/retorno", params=volta).status_code == 400
    assert len(_auditoria(estado, "integracao.google.conectar")) == 1

    p = _provedor(ana, "google")
    assert (p["habilitado"], p["conectado"], p["conta"], p["exportar"], p["reconectar"]) == (True, True, "ana@exemplo.com", True, False)
    assert _provedor(bruno, "google")["conectado"] is False

    # Unidades e pastas (com paginação do provedor).
    r = ana.post("/api/v1/integracoes/google/unidades")
    assert [(u["id"], u["nome"]) for u in r.json()["unidades"]] == [
        (None, "Meu Drive"), ("compartilhados", "Compartilhados comigo"), ("drv-contencioso", "Contencioso")]
    raiz = ana.post("/api/v1/integracoes/google/itens", json={}).json()["itens"]
    assert [(i["nome"], i["tipo"]) for i in raiz] == [("Processos", "pasta"), ("Procuração.pdf", "arquivo")]
    itens = {i["nome"]: i for i in ana.post("/api/v1/integracoes/google/itens", json={"pasta": "pasta-proc"}).json()["itens"]}
    assert set(itens) == {"Anexo.pdf", "fotos.zip", "Minuta de acordo", "Petição inicial.pdf"}
    assert (itens["Petição inicial.pdf"]["importavel"], itens["Petição inicial.pdf"]["converter"]) == (True, False)
    assert (itens["Minuta de acordo"]["importavel"], itens["Minuta de acordo"]["converter"]) == (True, True)
    assert itens["fotos.zip"]["importavel"] is False
    comp = ana.post("/api/v1/integracoes/google/itens", json={"unidade": "compartilhados"}).json()["itens"]
    assert [i["nome"] for i in comp] == ["Parecer recebido.pdf"]
    eq = ana.post("/api/v1/integracoes/google/itens", json={"unidade": "drv-contencioso"}).json()["itens"]
    assert [i["nome"] for i in eq] == ["Modelos"]
    r = ana.post("/api/v1/integracoes/google/itens", json={"pasta": "x' in parents or name contains 'a"})
    assert r.status_code == 422

    # Importar: PDF como está; Documento do Google convertido em PDF pelo provedor; outros formatos recusados.
    r = ana.post("/api/v1/integracoes/google/importar", json={"arquivo": "arq-peticao", "pasta": "/"})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["nome"] == "Petição inicial.pdf"
    assert doc["versao_atual"]["sha256"] == hashlib.sha256(g.arquivos["arq-peticao"]["conteudo"]).hexdigest()
    r = ana.post("/api/v1/integracoes/google/importar", json={"arquivo": "arq-minuta"})
    assert r.status_code == 201 and r.json()["nome"] == "Minuta de acordo.pdf"
    r = ana.post("/api/v1/integracoes/google/importar", json={"arquivo": "arq-zip"})
    assert r.status_code == 415 and r.json()["erro"]["codigo"] == "formato_nao_suportado"
    assert len(_auditoria(estado, "integracao.google.importar")) == 2

    # Enviar: só com confirmação, cria arquivo novo na pasta escolhida; só o dono do documento.
    base = f"/api/v1/arquivos/{doc['id']}/nuvem/google"
    r = ana.post(base, json={"pasta": "pasta-proc"})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "confirmacao_exigida"
    r = ana.post(base, json={"pasta": "pasta-proc", "confirmar": True})
    assert r.status_code == 200, r.text
    novo = g.arquivos[r.json()["id"]]
    assert novo["parents"] == ["pasta-proc"] and novo["name"] == "Petição inicial.pdf"
    assert novo["conteudo"] == g.arquivos["arq-peticao"]["conteudo"]
    assert bruno.post(base, json={"confirmar": True}).status_code in (403, 404)
    r = bruno.post("/api/v1/integracoes/google/itens", json={})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "nuvem_desconectada"

    # Token de acesso vencido: renova com o refresh token e segue.
    g.expirar_acessos()
    assert ana.post("/api/v1/integracoes/google/itens", json={}).status_code == 200
    assert g.pedidos_token[-1]["grant_type"] == "refresh_token"
    # Autorização revogada no provedor: pede para conectar de novo.
    g.revogar_tudo()
    r = ana.post("/api/v1/integracoes/google/itens", json={})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "nuvem_reconectar"
    assert _provedor(ana, "google")["reconectar"] is True

    # Desconectar revoga no provedor e apaga os tokens.
    _conectar(ana, g, "google", "ana@exemplo.com")
    refresh = next(iter(g.refreshes))
    assert ana.delete("/api/v1/integracoes/google/conexao").status_code == 200
    assert g.revogados == [refresh]
    assert _provedor(ana, "google")["conectado"] is False
    assert len(_auditoria(estado, "integracao.google.desconectar")) == 1


def test_retorno_amarrado_ao_navegador_que_comecou(contas, provedores, estado):
    g = provedores["google"]
    ana, bruno = contas["ana"], contas["bruno"]
    r = ana.post("/api/v1/integracoes/google/autorizar")
    volta = g.consentir(r.json()["url"], "ana@exemplo.com")
    # Outro navegador (sem o cookie do fluxo) não conclui a conexão, nem para si nem para quem começou.
    r = bruno.get("/api/v1/integracoes/google/retorno", params=volta)
    assert r.status_code == 400 and "não foi possível" in r.text.lower()
    assert _provedor(ana, "google")["conectado"] is False and _provedor(bruno, "google")["conectado"] is False
    # Estado desconhecido, ou recusa na tela do provedor.
    assert ana.get("/api/v1/integracoes/google/retorno", params={"code": "x", "state": "y" * 43}).status_code == 400
    r = ana.post("/api/v1/integracoes/google/autorizar")
    q = parse_qs(urlparse(r.json()["url"]).query)
    r = ana.get("/api/v1/integracoes/google/retorno", params={"error": "access_denied", "state": q["state"][0],
                                                               "error_description": "<script>alert(1)</script>"})
    assert r.status_code == 400 and "<script>" not in r.text and "conexao=recusada" in r.text
    assert _provedor(ana, "google")["conectado"] is False
    # Sem o escopo de leitura, a conexão não é guardada.
    _, _, r = _conectar(ana, g, "google", "ana@exemplo.com", conceder={DRIVE_FILE})
    assert r.status_code == 400 and _provedor(ana, "google")["conectado"] is False
    # Nenhuma das tentativas acima deixou conexão guardada.
    with estado.banco.conexao() as c:
        assert c.execute("SELECT count(*) AS n FROM conexoes_nuvem").fetchone()["n"] == 0


def test_microsoft_conectar_navegar_importar_enviar(contas, provedores, estado):
    m = provedores["microsoft"]
    ana = contas["ana"]
    url, _, r = _conectar(ana, m, "microsoft", "ana@contoso.com")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert url.startswith("https://login.microsoftonline.com/organizations/oauth2/v2.0/authorize?")
    assert set(q["scope"].split()) == {"offline_access", "User.Read", "Files.ReadWrite.All", "Sites.Read.All"}
    assert q["response_mode"] == "query"
    assert r.status_code == 200, r.text
    assert _provedor(ana, "microsoft")["conta"] == "ana@contoso.com"

    r = ana.post("/api/v1/integracoes/microsoft/unidades")
    assert [(u["id"], u["nome"]) for u in r.json()["unidades"]] == [(None, "OneDrive"), ("b!lib-juridico", "Jurídico › Documentos")]
    raiz = ana.post("/api/v1/integracoes/microsoft/itens", json={}).json()["itens"]
    assert [(i["nome"], i["tipo"]) for i in raiz] == [("Processos", "pasta")]
    itens = {i["nome"]: i for i in ana.post("/api/v1/integracoes/microsoft/itens", json={"pasta": "it-proc"}).json()["itens"]}
    assert set(itens) == {"Anexo.pdf", "Contestação.docx", "instalador.exe", "Petição inicial.pdf"}
    assert (itens["Contestação.docx"]["importavel"], itens["Contestação.docx"]["converter"]) == (True, True)
    assert itens["instalador.exe"]["importavel"] is False
    lib = ana.post("/api/v1/integracoes/microsoft/itens", json={"unidade": "b!lib-juridico", "pasta": "it-modelos"}).json()["itens"]
    assert [i["nome"] for i in lib] == ["Modelo de procuração.pdf"]

    # Importar segue o link pré-autenticado sem levar o token; .docx vem convertido em PDF pelo provedor.
    r = ana.post("/api/v1/integracoes/microsoft/importar", json={"arquivo": "it-peticao"})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["versao_atual"]["sha256"] == hashlib.sha256(m.itens["it-peticao"]["conteudo"]).hexdigest()
    baixou = [p for p in m.pedidos if p[1].startswith("contoso.sharepoint.com")]
    assert baixou and not any(p[2] for p in baixou)
    assert all(p[2] for p in m.pedidos if p[1].startswith("graph.microsoft.com"))
    r = ana.post("/api/v1/integracoes/microsoft/importar", json={"arquivo": "it-docx"})
    assert r.status_code == 201 and r.json()["nome"] == "Contestação.pdf"
    r = ana.post("/api/v1/integracoes/microsoft/importar", json={"unidade": "b!lib-juridico", "arquivo": "it-modelo"})
    assert r.status_code == 201

    # Link de download fora dos domínios permitidos: recusado sem fazer o pedido.
    m.host_arquivos = "arquivos.exemplo-malicioso.net"
    r = ana.post("/api/v1/integracoes/microsoft/importar", json={"arquivo": "it-anexo"})
    assert r.status_code == 502 and r.json()["erro"]["codigo"] == "nuvem_resposta_invalida"
    assert not any("exemplo-malicioso" in p[1] for p in m.pedidos)
    m.host_arquivos = "contoso.sharepoint.com"

    # Enviar: sessão de envio, sem sobrescrever (nome repetido vira outro arquivo).
    base = f"/api/v1/arquivos/{doc['id']}/nuvem/microsoft"
    for _ in range(2):
        r = ana.post(base, json={"pasta": "it-proc", "confirmar": True})
        assert r.status_code == 200, r.text
    nomes = sorted(i["name"] for i in m.itens.values() if i["pai"] == "it-proc")
    assert nomes.count("Petição inicial.pdf") == 1 and "Petição inicial 1.pdf" in nomes
    assert len(_auditoria(estado, "integracao.microsoft.exportar")) == 2

    # O refresh token do Microsoft muda a cada renovação: o novo é guardado.
    m.expirar_acessos()
    assert ana.post("/api/v1/integracoes/microsoft/itens", json={}).status_code == 200
    m.expirar_acessos()
    assert ana.post("/api/v1/integracoes/microsoft/itens", json={}).status_code == 200


def test_envio_desligado_e_escopo_menor(contas, provedores, estado):
    g = provedores["google"]
    estado.config.google_exportar = False
    estado.config.microsoft_exportar = False
    ana = contas["ana"]
    url, _, r = _conectar(ana, g, "google", "ana@exemplo.com")
    assert set(parse_qs(urlparse(url).query)["scope"][0].split()) == {DRIVE_RO}
    r = ana.post("/api/v1/integracoes/microsoft/autorizar")
    assert "Files.Read.All" in r.json()["url"] and "ReadWrite" not in r.json()["url"]
    assert _provedor(ana, "google")["exportar"] is False
    d = ana.enviar("enviar.pdf", sinteticos.anexo()).json()
    r = ana.post(f"/api/v1/arquivos/{d['id']}/nuvem/google", json={"confirmar": True})
    assert r.status_code == 403 and r.json()["erro"]["codigo"] == "exportacao_desativada"


def test_envio_microsoft_em_partes(provedores, monkeypatch):
    m = provedores["microsoft"]
    # O cliente é usado direto, com um token emitido pelo simulador.
    tok = m.emitir("ana@contoso.com", {"Files.ReadWrite.All"})["access_token"]
    monkeypatch.setattr(nuvem, "PARTE_ENVIO", 320 * 1024)
    cliente = nuvem.Microsoft(tok, transporte=transporte(m), dominios=nuvem.DOMINIOS_MICROSOFT)
    dados = b"%PDF-1.7\n" + b"0" * 700_000
    item = cliente.enviar(None, "it-proc", "grande.pdf", io.BytesIO(dados), len(dados))
    assert m.itens[item["id"]]["conteudo"] == dados
    partes = [p for p in m.pedidos if "/upload/sessao/" in p[1]]
    assert len(partes) == 3 and not any(p[2] for p in partes)


def test_logs_nao_registram_urls_de_saida(caplog):
    """A httpx registra em INFO a URL de cada pedido: links pré-autenticados do Microsoft, caminhos do Nextcloud."""
    import logging

    import httpx

    from autospdf.__main__ import _logs

    _logs()
    with caplog.at_level(logging.INFO):
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as c:
            c.get("https://contoso.sharepoint.com/_layouts/15/download.aspx?tempauth=SEGREDO")
    assert "SEGREDO" not in caplog.text
