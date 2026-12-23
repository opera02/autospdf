"""Integração Nextcloud (contra um servidor WebDAV simulado, no contrato de /remote.php/dav/files/<usuário>)
e exportação da trilha de auditoria."""

from __future__ import annotations

import base64
import csv
import io
import json
from urllib.parse import quote, unquote

import httpx
import pytest

from autospdf import sinteticos
from nuvem_simulada import aos_poucos

URL_NC = "https://nuvem.teste"
SENHA_APP = "senha-de-aplicativo-de-teste"


class WebDavSimulado:
    """Subconjunto do WebDAV do Nextcloud: PROPFIND (Depth 0/1), GET, PUT com If-None-Match e o envio em partes (uploads/)."""

    def __init__(self, usuario: str):
        self.usuario = usuario
        self.pastas = {"/", "/Processos", "/Saída"}
        self.arquivos = {"/Processos/Petição inicial.pdf": sinteticos.peticao(), "/Processos/notas.txt": b"texto simples"}
        self.pedidos: list[tuple[str, str]] = []
        self.envios: dict[str, dict[str, bytes]] = {}
        self.antes = lambda req: None   # pode responder no lugar do servidor
        self.depois = lambda req: None  # o servidor fez, e a resposta se perdeu
        self.andar = None               # chamado a cada pedaço de um download

    def _envio(self, req: httpx.Request, rel: str) -> httpx.Response:
        """Envio em partes: MKCOL da pasta, PUT de cada parte e MOVE do `.file` para o destino."""
        pasta, _, parte = rel.partition("/")
        destino = unquote(httpx.URL(req.headers["destination"]).path) if "destination" in req.headers else ""
        if req.method == "MKCOL" and destino:
            self.envios[pasta] = {}
            return httpx.Response(201)
        if pasta not in self.envios:
            return httpx.Response(404)
        if req.method == "PUT":
            assert parte.isdigit() and 1 <= int(parte) <= 10000 and destino
            self.envios[pasta][parte] = req.content
            return httpx.Response(201)
        if req.method == "DELETE":
            del self.envios[pasta]
            return httpx.Response(204)
        if req.method == "MOVE" and parte == ".file":
            alvo = destino[len(f"/remote.php/dav/files/{self.usuario}"):]
            if alvo in self.arquivos and req.headers.get("overwrite") == "F":
                return httpx.Response(412)
            dados = b"".join(v for _, v in sorted(self.envios.pop(pasta).items()))
            assert len(dados) == int(req.headers["oc-total-length"])
            self.arquivos[alvo] = dados
            return httpx.Response(201)
        return httpx.Response(405)

    def _auth_ok(self, req: httpx.Request) -> bool:
        esperado = "Basic " + base64.b64encode(f"{self.usuario}:{SENHA_APP}".encode()).decode()
        return req.headers.get("authorization") == esperado

    def _href(self, rel: str, pasta: bool) -> str:
        return quote(f"/remote.php/dav/files/{self.usuario}{rel if rel != '/' else ''}{'/' if pasta else ''}")

    def _resposta(self, rel: str) -> str:
        pasta = rel in self.pastas
        props = "<d:resourcetype><d:collection/></d:resourcetype>" if pasta else (
            f"<d:resourcetype/><d:getcontentlength>{len(self.arquivos[rel])}</d:getcontentlength>"
            f"<d:getcontenttype>{'application/pdf' if rel.endswith('.pdf') else 'text/plain'}</d:getcontenttype>")
        return (f"<d:response><d:href>{self._href(rel, pasta)}</d:href><d:propstat><d:prop>{props}"
                "<d:getlastmodified>Fri, 18 Dec 2026 10:00:00 GMT</d:getlastmodified></d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")

    def __call__(self, req: httpx.Request) -> httpx.Response:
        assert req.url.host == "nuvem.teste"
        if not self._auth_ok(req):
            return httpx.Response(401)
        prefixo = f"/remote.php/dav/files/{self.usuario}"
        caminho = unquote(req.url.path)
        if caminho.startswith(f"/remote.php/dav/uploads/{self.usuario}/"):
            self.pedidos.append((req.method, "uploads"))
            return self.antes(req) or (lambda r: self.depois(req) or r)(self._envio(req, caminho.split("/", 5)[5]))
        assert caminho.startswith(prefixo)
        rel = caminho[len(prefixo):].rstrip("/") or "/"
        self.pedidos.append((req.method, rel))
        if req.method == "PROPFIND":
            if rel in self.pastas:
                filhos = [] if req.headers.get("depth") == "0" else sorted(
                    x for x in self.pastas | set(self.arquivos) if x != rel and x.rsplit("/", 1)[0] == (rel if rel != "/" else ""))
                corpo = "".join(self._resposta(x) for x in [rel, *filhos])
            elif rel in self.arquivos:
                corpo = self._resposta(rel)
            else:
                return httpx.Response(404)
            return httpx.Response(207, content=f'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">{corpo}</d:multistatus>'.encode())
        if req.method == "GET":
            return aos_poucos(self.arquivos[rel], self.andar) if rel in self.arquivos else httpx.Response(404)
        if req.method == "PUT":
            if (rel.rsplit("/", 1)[0] or "/") not in self.pastas:
                return httpx.Response(409)
            if rel in self.arquivos and req.headers.get("if-none-match") == "*":
                return httpx.Response(412)
            self.arquivos[rel] = req.content
            return httpx.Response(201)
        return httpx.Response(405)


@pytest.fixture()
def nextcloud(estado, contas):
    davs = {"ana@teste.local": WebDavSimulado("ana@teste.local")}

    def transporte(req: httpx.Request) -> httpx.Response:
        usuario = unquote(req.url.path).split("/", 5)[4]
        return davs.setdefault(usuario, WebDavSimulado(usuario))(req)

    estado.config.nextcloud_url = URL_NC
    estado.transporte_nextcloud = httpx.MockTransport(transporte)
    try:
        yield davs
    finally:
        estado.config.nextcloud_url = ""
        estado.transporte_nextcloud = None


def test_nextcloud_desligado_por_padrao(contas):
    ana = contas["ana"]
    assert ana.get("/api/v1/integracoes/nextcloud").json() == {"habilitado": False, "conectado": False, "url": None, "usuario": None,
                                                               "exportar": False}
    r = ana.c.put("/api/v1/integracoes/nextcloud/conexao", json={"usuario": "ana@teste.local", "senha_app": SENHA_APP}, headers=ana._h())
    assert r.status_code == 404 and r.json()["erro"]["codigo"] == "integracao_desativada"


def test_nextcloud_conectar_listar_importar_exportar(contas, nextcloud, estado, admin):
    ana, bruno = contas["ana"], contas["bruno"]
    put = lambda u, corpo: u.c.put("/api/v1/integracoes/nextcloud/conexao", json=corpo, headers=u._h())  # noqa: E731

    r = put(ana, {"usuario": "ana@teste.local", "senha_app": "senha-errada"})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "nextcloud_credenciais"
    assert ana.get("/api/v1/integracoes/nextcloud").json()["conectado"] is False

    r = put(ana, {"usuario": "ana@teste.local", "senha_app": SENHA_APP})
    assert r.status_code == 200 and r.json()["conectado"] is True
    with estado.banco.conexao() as c:
        selada = c.execute("SELECT senha_app_selada FROM conexoes_nextcloud").fetchone()["senha_app_selada"]
    assert SENHA_APP not in selada

    raiz = ana.post("/api/v1/integracoes/nextcloud/itens", json={"caminho": "/"}).json()["itens"]
    assert [(i["nome"], i["tipo"]) for i in raiz] == [("Processos", "pasta"), ("Saída", "pasta")]
    itens = ana.post("/api/v1/integracoes/nextcloud/itens", json={"caminho": "/Processos"}).json()["itens"]
    assert {i["nome"]: i["pdf"] for i in itens} == {"notas.txt": False, "Petição inicial.pdf": True}
    assert ana.post("/api/v1/integracoes/nextcloud/itens", json={"caminho": "/../outro"}).status_code == 422
    assert ana.post("/api/v1/integracoes/nextcloud/itens", json={"caminho": "/Inexistente"}).status_code == 404

    r = ana.post("/api/v1/integracoes/nextcloud/importar", json={"caminho": "/Processos/Petição inicial.pdf", "pasta": "/Nuvem"})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["nome"] == "Petição inicial.pdf" and doc["versao_atual"]["origem"] == "nextcloud"
    assert ana.get(f"/api/v1/versoes/{doc['versao_atual']['id']}/conteudo").content == sinteticos.peticao()
    antes = len(ana.get("/api/v1/arquivos?escopo=meus").json()["arquivos"])
    r = ana.post("/api/v1/integracoes/nextcloud/importar", json={"caminho": "/Processos/notas.txt"})
    assert r.status_code == 422 and len(ana.get("/api/v1/arquivos?escopo=meus").json()["arquivos"]) == antes

    # Exportar exige confirmação explícita, só o dono exporta e o nome nunca sobrescreve.
    r = ana.post(f"/api/v1/arquivos/{doc['id']}/nextcloud", json={"pasta": "/Saída"})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "confirmacao_exigida"
    r = ana.post(f"/api/v1/arquivos/{doc['id']}/nextcloud", json={"pasta": "/Saída", "confirmar": True})
    assert r.status_code == 200 and r.json()["caminho"] == "/Saída/Petição inicial.pdf"
    r = ana.post(f"/api/v1/arquivos/{doc['id']}/nextcloud", json={"pasta": "/Saída", "confirmar": True})
    assert r.json()["caminho"] == "/Saída/Petição inicial (2).pdf"
    assert nextcloud["ana@teste.local"].arquivos["/Saída/Petição inicial (2).pdf"] == sinteticos.peticao()
    assert ana.post(f"/api/v1/arquivos/{doc['id']}/nextcloud", json={"pasta": "/Nao existe", "confirmar": True}).status_code == 404

    # Bruno: sem conexão própria e sem acesso ao arquivo da Ana.
    assert bruno.post("/api/v1/integracoes/nextcloud/itens", json={"caminho": "/"}).json()["erro"]["codigo"] == "nextcloud_desconectado"
    assert put(bruno, {"usuario": "bruno@teste.local", "senha_app": SENHA_APP}).status_code == 200
    assert bruno.post(f"/api/v1/arquivos/{doc['id']}/nextcloud", json={"pasta": "/", "confirmar": True}).status_code == 404

    # A auditoria registra as ações sem caminhos, nomes de arquivo nem a senha.
    registros = admin.get("/api/v1/auditoria?limite=60").json()["registros"]
    nc = [r for r in registros if r["acao"].startswith("integracao.nextcloud")]
    assert {"integracao.nextcloud.conectar", "integracao.nextcloud.importar", "integracao.nextcloud.exportar"} <= {r["acao"] for r in nc}
    texto = json.dumps(nc, ensure_ascii=False)
    assert "Petição" not in texto and "Processos" not in texto and "Saída" not in texto and SENHA_APP not in texto

    assert ana.delete("/api/v1/integracoes/nextcloud/conexao").status_code == 200
    assert ana.get("/api/v1/integracoes/nextcloud").json()["conectado"] is False


def test_importacao_para_pasta_monitorada_dispara_a_automacao(contas, nextcloud, executor):
    """O arquivo que chega do Nextcloud numa pasta monitorada segue o mesmo caminho de um envio comum (AUT-02)."""
    ana = contas["ana"]
    put = ana.c.put("/api/v1/integracoes/nextcloud/conexao", json={"usuario": "ana@teste.local", "senha_app": SENHA_APP}, headers=ana._h())
    assert put.status_code == 200
    a = ana.post("/api/v1/automacoes", json={"nome": "Entrada da nuvem", "pasta_monitorada": "/Nuvem/Entrada", "destino": "novo_documento",
                                             "passos": [{"operacao": "numerar_paginas", "parametros": {}}]}).json()
    try:
        fora = ana.post("/api/v1/integracoes/nextcloud/importar", json={"caminho": "/Processos/Petição inicial.pdf", "pasta": "/Nuvem"}).json()
        assert fora["automacao"] is None
        r = ana.post("/api/v1/integracoes/nextcloud/importar", json={"caminho": "/Processos/Petição inicial.pdf", "pasta": "/Nuvem/Entrada"})
        assert r.status_code == 201, r.text
        d = r.json()
        assert d["pasta"] == "/Nuvem/Entrada" and d["automacao"]["estado"] == "enfileirada" and d["automacao"]["nome"] == "Entrada da nuvem"
        executor.executar_pendentes()
        t = ana.get(f"/api/v1/trabalhos/{d['automacao']['trabalho_id']}").json()
        assert t["estado"] == "concluido", t
        assert t["resultado"]["saidas"][0]["documento_id"] != d["id"]  # o importado fica como veio
        assert ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content == sinteticos.peticao()
    finally:
        ana.delete(f"/api/v1/automacoes/{a['id']}")
        ana.delete("/api/v1/integracoes/nextcloud/conexao")


def test_nextcloud_exportacao_desativada(contas, nextcloud, estado):
    ana = contas["ana"]
    d = ana.enviar("Bloqueado.pdf", sinteticos.anexo()).json()
    estado.config.nextcloud_exportar = False
    try:
        r = ana.post(f"/api/v1/arquivos/{d['id']}/nextcloud", json={"pasta": "/", "confirmar": True})
        assert r.status_code == 403 and r.json()["erro"]["codigo"] == "exportacao_desativada"
    finally:
        estado.config.nextcloud_exportar = True


def test_exportar_auditoria_jsonl_e_csv(admin, contas):
    r = admin.get("/api/v1/auditoria/exportar")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    assert "attachment" in r.headers["content-disposition"]
    linhas = [json.loads(x) for x in r.text.splitlines()]
    ancora = admin.get("/api/v1/auditoria/retencao").json()["ancora"]  # depois de uma poda da retenção, começa na âncora
    primeiro = ancora["ate_id"] + 1 if ancora else 1
    assert len(linhas) > 10 and linhas[0]["id"] == primeiro
    for anterior, atual in zip(linhas, linhas[1:]):
        assert atual["hash_anterior"] == anterior["hash"]
    assert any(x["acao"] == "auditoria.exportar" for x in linhas)
    r = admin.get(f"/api/v1/auditoria/exportar?formato=csv&desde_id={primeiro + 4}")
    tabela = list(csv.reader(io.StringIO(r.text)))
    assert tabela[0][:3] == ["id", "em", "ator_tipo"] and tabela[1][0] == str(primeiro + 5)
    assert contas["ana"].get("/api/v1/auditoria/exportar").status_code in (403, 404)
    assert admin.get("/api/v1/auditoria/exportar?formato=xml").status_code == 422
