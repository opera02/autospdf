"""Contratos simulados do Google Drive (API v3 e OAuth 2.0) e do Microsoft Graph (v1.0 e plataforma de identidade v2.0),
no subconjunto que a plataforma usa. Nada aqui fala com a rede: um httpx.MockTransport entrega os pedidos a estes objetos.

Feitos a partir da documentação pública dos provedores, consultada em 2026-12-20. A simulação confere o que a plataforma
precisa respeitar (PKCE S256, código de uso único, redirect_uri igual, escopos, token só para a API e nunca para os links
pré-autenticados do Microsoft). Ainda falta validar com contas reais dos provedores (ver docs/progresso.md).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from urllib.parse import parse_qs, quote, unquote, urlparse

import httpx

from autospdf import sinteticos

PASTA_GOOGLE = "application/vnd.google-apps.folder"
DOC_GOOGLE = "application/vnd.google-apps.document"
DRIVE_RO = "https://www.googleapis.com/auth/drive.readonly"
DRIVE_FILE = "https://www.googleapis.com/auth/drive.file"


def aos_poucos(dados: bytes, andar=None, tamanho: int = 64 * 1024, **cab) -> httpx.Response:
    """O conteúdo em pedaços, como numa rede de verdade. `andar(enviado)` roda antes de cada um: os testes seguram ou derrubam ali."""
    def pedacos():
        for i in range(0, len(dados), tamanho):
            if andar is not None:
                andar(i)
            yield dados[i:i + tamanho]
    return httpx.Response(200, content=pedacos(), headers={"content-length": str(len(dados)), **cab})


def _s256(verificador: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode()


def _json(status: int, corpo, **cab) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(corpo).encode(), headers={"content-type": "application/json", **cab})


class OAuthSimulado:
    """Servidor de autorização: códigos de uso único amarrados a client_id, redirect_uri e desafio PKCE."""

    rotaciona_refresh = False

    def __init__(self, client_id: str, client_secret: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.codigos: dict[str, dict] = {}
        self.refreshes: dict[str, dict] = {}
        self.acessos: dict[str, dict] = {}
        self.pedidos_token: list[dict] = []
        self.revogados: list[str] = []

    # -------------------------------------------------- consentimento (o que a pessoa faz no site do provedor)
    def consentir(self, url: str, conta: str, conceder: set[str] | None = None) -> dict:
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert q["response_type"] == "code" and q["client_id"] == self.client_id
        assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
        assert q["state"] and q["redirect_uri"]
        pedidos = set(q["scope"].split())
        escopos = pedidos if conceder is None else pedidos & conceder
        codigo = secrets.token_urlsafe(24)
        self.codigos[codigo] = {"conta": conta, "escopos": escopos, "desafio": q["code_challenge"], "redirect_uri": q["redirect_uri"]}
        return {"code": codigo, "state": q["state"]}

    # -------------------------------------------------- tokens
    def emitir(self, conta: str, escopos: set[str], refresh: str | None = None) -> dict:
        acesso = "acesso-" + secrets.token_urlsafe(24)
        self.acessos[acesso] = {"conta": conta, "escopos": escopos}
        if refresh is None or self.rotaciona_refresh:
            if refresh:
                self.refreshes.pop(refresh, None)
            refresh = "refresh-" + secrets.token_urlsafe(24)
            self.refreshes[refresh] = {"conta": conta, "escopos": escopos}
            devolver_refresh = True
        else:
            devolver_refresh = False
        corpo = {"access_token": acesso, "expires_in": 3599, "token_type": "Bearer", "scope": " ".join(sorted(escopos))}
        if devolver_refresh:
            corpo["refresh_token"] = refresh
        return corpo

    def token(self, req: httpx.Request) -> httpx.Response:
        f = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        self.pedidos_token.append({k: f.get(k) for k in ("grant_type", "redirect_uri", "scope")})
        if f.get("client_id") != self.client_id or f.get("client_secret") != self.client_secret:
            return _json(401, {"error": "invalid_client"})
        if f.get("grant_type") == "authorization_code":
            c = self.codigos.pop(f.get("code", ""), None)
            if c is None or c["redirect_uri"] != f.get("redirect_uri") or _s256(f.get("code_verifier", "")) != c["desafio"]:
                return _json(400, {"error": "invalid_grant"})
            return _json(200, self.emitir(c["conta"], c["escopos"]))
        if f.get("grant_type") == "refresh_token":
            r = self.refreshes.get(f.get("refresh_token", ""))
            if r is None:
                return _json(400, {"error": "invalid_grant"})
            return _json(200, self.emitir(r["conta"], r["escopos"], f["refresh_token"]))
        return _json(400, {"error": "unsupported_grant_type"})

    def expirar_acessos(self) -> None:
        self.acessos.clear()

    def revogar_tudo(self) -> None:
        self.acessos.clear()
        self.refreshes.clear()

    def portador(self, req: httpx.Request) -> dict | None:
        cab = req.headers.get("authorization", "")
        return self.acessos.get(cab[7:]) if cab.startswith("Bearer ") else None


# ====================================================================== Google Drive
class GoogleSimulado(OAuthSimulado):
    """accounts.google.com, oauth2.googleapis.com e www.googleapis.com (Drive v3)."""

    def __init__(self, client_id="cliente-teste.apps.googleusercontent.com", client_secret="segredo-google-de-teste"):
        super().__init__(client_id, client_secret)
        self.tamanho_pagina = 2  # força a paginação (nextPageToken)
        self.arquivos: dict[str, dict] = {}
        self.unidades = {"drv-contencioso": "Contencioso"}
        self.sessoes_envio: dict[str, dict] = {}
        self.canceladas = 0
        self.pedidos: list[tuple[str, str]] = []
        self.antes = lambda req: None   # pode responder no lugar do provedor
        self.depois = lambda req: None  # o provedor recebeu, e a resposta se perdeu
        self.andar = None               # chamado a cada pedaço de um download
        add = self._add
        add("pasta-proc", "Processos", PASTA_GOOGLE, "root")
        add("arq-peticao", "Petição inicial.pdf", "application/pdf", "pasta-proc", sinteticos.peticao())
        add("arq-minuta", "Minuta de acordo", DOC_GOOGLE, "pasta-proc")
        add("arq-zip", "fotos.zip", "application/zip", "pasta-proc", b"PK\x03\x04")
        add("arq-anexo", "Anexo.pdf", "application/pdf", "pasta-proc", sinteticos.anexo())
        add("arq-raiz", "Procuração.pdf", "application/pdf", "root", sinteticos.anexo())
        add("arq-comp", "Parecer recebido.pdf", "application/pdf", "outra-pessoa", sinteticos.anexo(), compartilhado=True)
        add("pasta-eq", "Modelos", PASTA_GOOGLE, "drv-contencioso", unidade="drv-contencioso")

    def _add(self, fid, nome, tipo, pai, conteudo=None, compartilhado=False, unidade=None):
        self.arquivos[fid] = {"id": fid, "name": nome, "mimeType": tipo, "parents": [pai], "conteudo": conteudo,
                              "compartilhado": compartilhado, "driveId": unidade, "modifiedTime": "2026-12-18T10:00:00.000Z"}

    @staticmethod
    def _publico(a: dict) -> dict:
        d = {k: a[k] for k in ("id", "name", "mimeType", "modifiedTime")}
        if a["conteudo"] is not None:
            d["size"] = str(len(a["conteudo"]))
        return d

    def __call__(self, req: httpx.Request) -> httpx.Response:
        host, caminho = req.url.host, req.url.path
        self.pedidos.append((req.method, f"{host}{caminho}"))
        if host == "oauth2.googleapis.com" and caminho == "/token":
            return self.token(req)
        if host == "oauth2.googleapis.com" and caminho == "/revoke":
            tok = parse_qs(req.content.decode()).get("token", [""])[0]
            self.revogados.append(tok)
            self.refreshes.pop(tok, None)
            return httpx.Response(200)
        assert host == "www.googleapis.com", f"host inesperado: {host}"
        cred = self.portador(req)
        if cred is None:
            return _json(401, {"error": {"code": 401, "message": "Invalid Credentials"}})
        q = dict(req.url.params)
        if caminho.startswith("/upload/drive/v3/files"):
            return self.antes(req) or (lambda r: self.depois(req) or r)(self._envio(req, cred, q))
        if not (cred["escopos"] & {DRIVE_RO, "https://www.googleapis.com/auth/drive"}):
            return _json(403, {"error": {"code": 403, "message": "Insufficient Permission"}})
        if caminho == "/drive/v3/about":
            return _json(200, {"user": {"displayName": "Pessoa de Teste", "emailAddress": cred["conta"]}})
        if caminho == "/drive/v3/drives":
            return _json(200, {"drives": [{"id": i, "name": n} for i, n in self.unidades.items()]})
        if caminho == "/drive/v3/files":
            return self._listar(q)
        m = re.fullmatch(r"/drive/v3/files/([A-Za-z0-9_-]+)(/export)?", caminho)
        if m:
            a = self.arquivos.get(m.group(1))
            if a is None:
                return _json(404, {"error": {"code": 404, "message": "File not found"}})
            if m.group(2):
                if a["mimeType"] != DOC_GOOGLE or q.get("mimeType") != "application/pdf":
                    return _json(403, {"error": {"code": 403, "message": "Export only supports Docs Editors files."}})
                return httpx.Response(200, content=sinteticos.peticao(), headers={"content-type": "application/pdf"})
            if q.get("alt") == "media":
                if a["conteudo"] is None:
                    return _json(403, {"error": {"code": 403, "message": "Only files with binary content can be downloaded."}})
                return aos_poucos(a["conteudo"], self.andar, **{"content-type": a["mimeType"]})
            return _json(200, self._publico(a))
        return _json(404, {"error": {"code": 404, "message": "Not Found"}})

    def _listar(self, q: dict) -> httpx.Response:
        consulta = q.get("q", "")
        m = re.fullmatch(r"'([A-Za-z0-9_-]+)' in parents and trashed = false", consulta)
        if m:
            itens = [a for a in self.arquivos.values() if m.group(1) in a["parents"]]
        elif consulta == "sharedWithMe = true and trashed = false":
            itens = [a for a in self.arquivos.values() if a["compartilhado"]]
        else:
            return _json(400, {"error": {"code": 400, "message": "Invalid Value"}})
        if q.get("corpora") == "drive":
            itens = [a for a in itens if a["driveId"] == q.get("driveId")]
        itens.sort(key=lambda a: (a["mimeType"] != PASTA_GOOGLE, a["name"].lower()))
        inicio = int(q.get("pageToken") or 0)
        pagina = itens[inicio:inicio + self.tamanho_pagina]
        corpo = {"files": [self._publico(a) for a in pagina]}
        if inicio + self.tamanho_pagina < len(itens):
            corpo["nextPageToken"] = str(inicio + self.tamanho_pagina)
        return _json(200, corpo)

    def _envio(self, req: httpx.Request, cred: dict, q: dict) -> httpx.Response:
        if not (cred["escopos"] & {DRIVE_FILE, "https://www.googleapis.com/auth/drive"}):
            return _json(403, {"error": {"code": 403, "message": "Insufficient Permission"}})
        if req.method == "POST" and q.get("uploadType") == "resumable":
            meta = json.loads(req.content)
            sid = secrets.token_urlsafe(12)
            self.sessoes_envio[sid] = {"meta": meta, "tamanho": int(req.headers["x-upload-content-length"]), "partes": []}
            return httpx.Response(200, headers={"location": f"https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id={sid}"})
        s = self.sessoes_envio.get(q.get("upload_id", ""))
        if s is not None and req.method == "DELETE":
            del self.sessoes_envio[q["upload_id"]]
            self.canceladas += 1
            return httpx.Response(499)
        if s is not None and req.method == "PUT":
            tem = sum(map(len, s["partes"]))
            faixa = re.fullmatch(r"bytes (?:(\d+)-(\d+)|\*)/(\d+)", req.headers["content-range"])
            assert int(faixa.group(3)) == s["tamanho"]
            if faixa.group(1) is not None:
                ini, fim = int(faixa.group(1)), int(faixa.group(2))
                assert fim - ini + 1 == len(req.content)
                assert fim + 1 == s["tamanho"] or len(req.content) % (256 * 1024) == 0, "o Google exige partes múltiplas de 256 KiB"
                if ini == tem:   # outra posição é ignorada; a resposta diz de onde continuar
                    s["partes"].append(req.content)
                    tem += len(req.content)
            if tem < s["tamanho"]:
                return httpx.Response(308, headers={"range": f"bytes=0-{tem - 1}"} if tem else {})
            if "criado" not in s:
                s["criado"] = "novo-" + secrets.token_hex(4)
                meta = s["meta"]
                self._add(s["criado"], meta["name"], meta["mimeType"], meta["parents"][0], b"".join(s["partes"]))
            return _json(200, {"id": s["criado"], "name": s["meta"]["name"]})
        return _json(400, {"error": {"code": 400, "message": "Bad Request"}})


# ====================================================================== Microsoft Graph
class MicrosoftSimulado(OAuthSimulado):
    """login.microsoftonline.com, graph.microsoft.com (v1.0) e os links pré-autenticados do SharePoint."""

    rotaciona_refresh = True  # a plataforma de identidade devolve um refresh_token novo a cada renovação

    def __init__(self, client_id="00000000-0000-0000-0000-00000000c1e1", client_secret="segredo-microsoft-de-teste", locatario="organizations"):
        super().__init__(client_id, client_secret)
        self.locatario = locatario
        self.tamanho_pagina = 2
        self.host_arquivos = "contoso.sharepoint.com"  # muda nos testes para simular um link fora dos domínios permitidos
        self.itens: dict[str, dict] = {}
        self.downloads: dict[str, bytes] = {}
        self.sessoes: dict[str, dict] = {}
        self.canceladas = 0
        self.antes = lambda req: None
        self.depois = lambda req: None
        self.andar = None
        self.pedidos: list[tuple[str, str, bool]] = []  # (método, host+caminho, levava Authorization?)
        add = self._add
        add("me", "it-proc", "Processos", "root", pasta=True)
        add("me", "it-peticao", "Petição inicial.pdf", "it-proc", sinteticos.peticao())
        add("me", "it-docx", "Contestação.docx", "it-proc", sinteticos.docx("Contestação de teste"))
        add("me", "it-exe", "instalador.exe", "it-proc", b"MZ")
        add("me", "it-anexo", "Anexo.pdf", "it-proc", sinteticos.anexo())
        add("b!lib-juridico", "it-modelos", "Modelos", "root", pasta=True)
        add("b!lib-juridico", "it-modelo", "Modelo de procuração.pdf", "it-modelos", sinteticos.anexo())

    def _add(self, unidade, iid, nome, pai, conteudo=None, pasta=False):
        self.itens[iid] = {"unidade": unidade, "id": iid, "name": nome, "pai": pai, "conteudo": conteudo, "pasta": pasta,
                           "lastModifiedDateTime": "2026-12-18T10:00:00Z"}

    @staticmethod
    def _publico(i: dict) -> dict:
        d = {"id": i["id"], "name": i["name"], "lastModifiedDateTime": i["lastModifiedDateTime"]}
        if i["pasta"]:
            d["folder"] = {"childCount": 0}
        else:
            d["size"] = len(i["conteudo"])
            d["file"] = {"mimeType": "application/pdf" if i["name"].endswith(".pdf") else "application/octet-stream"}
        return d

    def __call__(self, req: httpx.Request) -> httpx.Response:
        host, caminho = req.url.host, unquote(req.url.path)
        self.pedidos.append((req.method, f"{host}{caminho}", "authorization" in req.headers))
        if host == "login.microsoftonline.com":
            assert caminho == f"/{self.locatario}/oauth2/v2.0/token"
            return self.token(req)
        if host != "graph.microsoft.com":
            return self._pre_autenticado(req, host, caminho)
        cred = self.portador(req)
        if cred is None:
            return _json(401, {"error": {"code": "InvalidAuthenticationToken", "message": "Access token has expired."}})
        q = dict(req.url.params)
        if caminho == "/v1.0/me":
            return _json(200, {"displayName": "Pessoa de Teste", "userPrincipalName": cred["conta"], "mail": cred["conta"]})
        if caminho == "/v1.0/me/followedSites":
            return _json(200, {"value": [{"id": "contoso.sharepoint.com,site-1,web-1", "displayName": "Jurídico"}]})
        if caminho == "/v1.0/sites/contoso.sharepoint.com,site-1,web-1/drives":
            return _json(200, {"value": [{"id": "b!lib-juridico", "name": "Documentos"}]})
        m = re.fullmatch(r"/v1\.0/(?:me/drive|drives/([^/]+))/(root|items/([^/:]+))(.*)", caminho)
        if not m:
            return _json(404, {"error": {"code": "itemNotFound"}})
        unidade = m.group(1) or "me"
        alvo = "root" if m.group(2) == "root" else m.group(3)
        resto = m.group(4)
        if resto == "/children":
            filhos = sorted((i for i in self.itens.values() if i["unidade"] == unidade and i["pai"] == alvo), key=lambda i: i["name"].lower())
            inicio = int(q.get("$skiptoken") or 0)
            corpo = {"value": [self._publico(i) for i in filhos[inicio:inicio + self.tamanho_pagina]]}
            if inicio + self.tamanho_pagina < len(filhos):
                corpo["@odata.nextLink"] = f"https://graph.microsoft.com{req.url.path}?$top={q.get('$top')}&$skiptoken={inicio + self.tamanho_pagina}"
            return _json(200, corpo)
        envio = re.fullmatch(r":/(.+):/createUploadSession", resto)
        if envio and req.method == "POST":
            if "Files.ReadWrite.All" not in cred["escopos"]:
                return _json(403, {"error": {"code": "accessDenied"}})
            sid = secrets.token_urlsafe(12)
            corpo = json.loads(req.content)
            self.sessoes[sid] = {"unidade": unidade, "pai": alvo, "nome": envio.group(1), "partes": [],
                                 "conflito": corpo["item"]["@microsoft.graph.conflictBehavior"]}
            return _json(200, {"uploadUrl": f"https://{self.host_arquivos.replace('contoso.', 'contoso-my.')}/upload/sessao/{sid}",
                               "expirationDateTime": "2026-12-21T10:00:00Z"})
        item = self.itens.get(alvo)
        if item is None or item["unidade"] != unidade:
            return _json(404, {"error": {"code": "itemNotFound"}})
        if resto == "/content":
            if q.get("format") == "pdf":
                if not item["name"].endswith(".docx"):
                    return _json(406, {"error": {"code": "notSupported"}})
                dados = sinteticos.peticao()
            else:
                dados = item["conteudo"]
            chave = secrets.token_urlsafe(12)
            self.downloads[chave] = dados
            return httpx.Response(302, headers={"location": f"https://{self.host_arquivos}/_layouts/15/download.aspx?UniqueId={chave}"})
        if resto == "":
            return _json(200, self._publico(item))
        return _json(404, {"error": {"code": "itemNotFound"}})

    def _pre_autenticado(self, req: httpx.Request, host: str, caminho: str) -> httpx.Response:
        assert "authorization" not in req.headers, "o token não pode ir para o link pré-autenticado"
        if caminho == "/_layouts/15/download.aspx":
            dados = self.downloads.pop(req.url.params.get("UniqueId", ""), None)
            return aos_poucos(dados, self.andar) if dados is not None else httpx.Response(404)
        m = re.fullmatch(r"/upload/sessao/(.+)", caminho)
        if m and m.group(1) in self.sessoes:
            return self.antes(req) or (lambda r: self.depois(req) or r)(self._sessao(req, m))
        return httpx.Response(404)

    def _sessao(self, req: httpx.Request, m) -> httpx.Response:
        s = self.sessoes[m.group(1)]
        tem = sum(len(p) for p in s["partes"])
        if req.method == "DELETE":
            del self.sessoes[m.group(1)]
            self.canceladas += 1
            return httpx.Response(204)
        if req.method == "GET":
            return _json(200, {"expirationDateTime": "2026-12-21T10:00:00Z", "nextExpectedRanges": [f"{tem}-"]})
        if req.method == "PUT":
            ini, fim, total = map(int, re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", req.headers["content-range"]).groups())
            assert fim - ini + 1 == len(req.content)
            assert fim + 1 == total or len(req.content) % (320 * 1024) == 0, "o Graph exige partes múltiplas de 320 KiB"
            if ini != tem:
                return _json(416, {"error": {"code": "invalidRange"}})
            s["partes"].append(req.content)
            if fim + 1 < total:
                return _json(202, {"nextExpectedRanges": [f"{fim + 1}-"]})
            del self.sessoes[m.group(1)]
            nome = s["nome"]
            existentes = {i["name"] for i in self.itens.values() if i["unidade"] == s["unidade"] and i["pai"] == s["pai"]}
            if nome in existentes and s["conflito"] == "rename":
                base, _, ext = nome.rpartition(".")
                n = 1
                while f"{base} {n}.{ext}" in existentes:
                    n += 1
                nome = f"{base} {n}.{ext}"
            iid = "it-novo-" + secrets.token_hex(4)
            self._add(s["unidade"], iid, nome, s["pai"], b"".join(s["partes"]))
            return _json(201, self._publico(self.itens[iid]))
        return httpx.Response(404)


def transporte(*simuladores) -> httpx.MockTransport:
    """Um transporte para os dois provedores: cada pedido vai ao simulador que atende aquele host."""
    def rotear(req: httpx.Request) -> httpx.Response:
        host = req.url.host
        for s in simuladores:
            if isinstance(s, GoogleSimulado) and host.endswith(("google.com", "googleapis.com")):
                return s(req)
            if isinstance(s, MicrosoftSimulado) and not host.endswith(("google.com", "googleapis.com")):
                return s(req)
        raise AssertionError(f"pedido para fora dos simuladores: {req.url}")
    return httpx.MockTransport(rotear)


__all__ = ["GoogleSimulado", "MicrosoftSimulado", "transporte", "aos_poucos", "quote", "DRIVE_RO", "DRIVE_FILE"]
