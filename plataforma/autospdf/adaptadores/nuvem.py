"""Clientes do Google Drive (API v3) e do Microsoft Graph (v1.0, OneDrive e SharePoint), e o OAuth 2.0 dos dois provedores.

Os endereços dos provedores são fixos; a pessoa escolhe unidades, pastas e arquivos por identificador, nunca por endereço.
Redirecionamentos não são seguidos com o token. Os links pré-autenticados do Microsoft (download e sessão de envio) só são
usados em HTTPS, nos domínios permitidos e sem o cabeçalho Authorization. Respostas têm tamanho máximo; a listagem para em
2000 itens. O arquivo sobe em partes, e depois de uma falha continua de onde o provedor parou (ADR 83).

Validado contra contratos simulados (testes/nuvem_simulada.py), feitos pela documentação pública dos provedores. Falta
validar com contas reais (ver docs/progresso.md).
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from urllib.parse import quote, urlencode, urlparse

import httpx

MAX_JSON = 8 * 1024 * 1024
MAX_ITENS = 2000
MAX_PAGINAS = 20
MAX_SITES = 20
PARTE_ENVIO = 10 * 1024 * 1024  # múltiplo de 320 KiB, como o Graph exige nas sessões de envio, e de 256 KiB, como o Google
TENTATIVAS = 4                  # falhas seguidas, sem o provedor receber nada, até desistir do envio
ESPERA_S = 2.0
DOMINIOS_MICROSOFT = ("sharepoint.com", "1drv.com", "onedrive.com", "livefilestore.com")  # e seus subdomínios

PASTA_GOOGLE = "application/vnd.google-apps.folder"
NATIVOS_GOOGLE = {"application/vnd.google-apps.document", "application/vnd.google-apps.spreadsheet",
                  "application/vnd.google-apps.presentation", "application/vnd.google-apps.drawing"}
# Formatos que o Graph converte em PDF (GET .../content?format=pdf), pela documentação pública.
CONVERTIVEIS_MICROSOFT = {"csv", "doc", "docx", "odp", "ods", "odt", "pot", "potm", "potx", "pps", "ppsx", "ppsxm", "ppt",
                          "pptm", "pptx", "rtf", "xls", "xlsx"}

GOOGLE_LEITURA = "https://www.googleapis.com/auth/drive.readonly"
GOOGLE_ESCRITA = "https://www.googleapis.com/auth/drive.file"
GOOGLE_TOTAL = "https://www.googleapis.com/auth/drive"

_ID_GOOGLE = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
_ID_MICROSOFT = re.compile(r"^[A-Za-z0-9_!.,-]{1,300}$")
_LOCATARIO = re.compile(r"^[A-Za-z0-9.-]{1,100}$")


class ErroNuvem(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int | None = None) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem
        self.status = status


def validar_id(valor: str | None, provedor: str, *, opcional: bool = True) -> str | None:
    if valor is None and opcional:
        return None
    padrao = _ID_GOOGLE if provedor == "google" else _ID_MICROSOFT
    if not isinstance(valor, str) or not padrao.fullmatch(valor):
        raise ErroNuvem("id_invalido", "Identificador de pasta ou arquivo inválido.")
    return valor


def _ext(nome: str) -> str:
    return nome.rsplit(".", 1)[-1].lower() if "." in nome else ""


def _passageiro(e: ErroNuvem) -> bool:
    return e.codigo in ("tempo_excedido", "nuvem_indisponivel", "nuvem_ocupado") or (e.codigo == "falha_nuvem" and (e.status or 0) >= 500)


def _texto(v, limite: int = 300) -> str | None:
    return v[:limite] if isinstance(v, str) else None


# ====================================================================== OAuth
@dataclass(frozen=True)
class Tokens:
    acesso: str
    refresh: str | None
    expira_s: int
    escopos: frozenset[str]


class OAuth:
    """Fluxo de código com PKCE (S256) e cliente confidencial."""

    def __init__(self, provedor: str, client_id: str, client_secret: str, *, locatario: str = "organizations", timeout_s: int = 60,
                 transporte: httpx.BaseTransport | None = None) -> None:
        self.provedor = provedor
        self.client_id = client_id
        self.client_secret = client_secret
        if provedor == "google":
            self.url_autorizar = "https://accounts.google.com/o/oauth2/v2/auth"
            self.url_token = "https://oauth2.googleapis.com/token"
            self.url_revogar = "https://oauth2.googleapis.com/revoke"
        elif provedor == "microsoft":
            if not _LOCATARIO.fullmatch(locatario or ""):
                raise ErroNuvem("nuvem_configuracao", "Locatário do Microsoft inválido na configuração.")
            base = f"https://login.microsoftonline.com/{locatario}/oauth2/v2.0"
            self.url_autorizar, self.url_token, self.url_revogar = f"{base}/authorize", f"{base}/token", None
        else:
            raise ValueError(provedor)
        self._timeout = httpx.Timeout(timeout_s, connect=10.0)
        self._transporte = transporte

    @staticmethod
    def escopos(provedor: str, exportar: bool) -> list[str]:
        if provedor == "google":
            return [GOOGLE_LEITURA, GOOGLE_ESCRITA] if exportar else [GOOGLE_LEITURA]
        return ["offline_access", "User.Read", "Files.ReadWrite.All" if exportar else "Files.Read.All", "Sites.Read.All"]

    def url_autorizacao(self, estado: str, desafio: str, redirect_uri: str, escopos: list[str]) -> str:
        p = {"response_type": "code", "client_id": self.client_id, "redirect_uri": redirect_uri, "scope": " ".join(escopos),
             "state": estado, "code_challenge": desafio, "code_challenge_method": "S256"}
        if self.provedor == "google":
            p.update(access_type="offline", prompt="consent", include_granted_scopes="false")
        else:
            p.update(response_mode="query", prompt="select_account")
        return f"{self.url_autorizar}?{urlencode(p)}"

    def _token(self, dados: dict) -> Tokens:
        dados = {**dados, "client_id": self.client_id, "client_secret": self.client_secret}
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transporte, follow_redirects=False,
                              headers={"User-Agent": "AutosPDF", "Accept": "application/json"}) as c:
                r = c.post(self.url_token, data=dados)
        except httpx.TimeoutException:
            raise ErroNuvem("tempo_excedido", "O provedor não respondeu a tempo.") from None
        except httpx.TransportError:
            raise ErroNuvem("nuvem_indisponivel", "Não foi possível falar com o provedor.") from None
        try:
            corpo = r.json() if len(r.content) <= 64 * 1024 else {}
        except ValueError:
            corpo = {}
        if r.status_code == 400 and corpo.get("error") in ("invalid_grant", "interaction_required", "consent_required"):
            raise ErroNuvem("nuvem_reconectar", "A autorização expirou ou foi revogada. Conecte a conta de novo.")
        if r.status_code == 401 or corpo.get("error") in ("invalid_client", "unauthorized_client"):
            raise ErroNuvem("nuvem_configuracao", "O provedor recusou o aplicativo configurado neste servidor. Avise o administrador.")
        acesso = corpo.get("access_token") if r.status_code == 200 else None
        if not isinstance(acesso, str) or not acesso:
            raise ErroNuvem("falha_nuvem", "O provedor não concluiu a autorização.")
        escopos = corpo.get("scope")
        conjunto = frozenset(s.removeprefix("https://graph.microsoft.com/") for s in escopos.split()) if isinstance(escopos, str) \
            else frozenset(dados.get("scope", "").split())
        refresh = corpo.get("refresh_token")
        try:
            expira = max(60, min(int(corpo.get("expires_in", 3600)), 24 * 3600))
        except (TypeError, ValueError):
            expira = 3600
        return Tokens(acesso, refresh if isinstance(refresh, str) and refresh else None, expira, conjunto)

    def trocar_codigo(self, codigo: str, verificador: str, redirect_uri: str, escopos: list[str]) -> Tokens:
        dados = {"grant_type": "authorization_code", "code": codigo, "redirect_uri": redirect_uri, "code_verifier": verificador}
        if self.provedor == "microsoft":
            dados["scope"] = " ".join(escopos)
        return self._token(dados)

    def renovar(self, refresh: str, escopos: list[str]) -> Tokens:
        dados = {"grant_type": "refresh_token", "refresh_token": refresh}
        if self.provedor == "microsoft":
            dados["scope"] = " ".join(escopos)
        return self._token(dados)

    def revogar(self, token: str) -> None:
        """Melhor esforço: o Google revoga o refresh token; o Microsoft não oferece revogação por token."""
        if not self.url_revogar:
            return
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transporte, follow_redirects=False) as c:
                c.post(self.url_revogar, data={"token": token})
        except httpx.HTTPError:
            pass


def leitura_concedida(provedor: str, escopos: frozenset[str]) -> bool:
    if provedor == "google":
        return bool(escopos & {GOOGLE_LEITURA, GOOGLE_TOTAL})
    return bool({e.lower() for e in escopos} & {"files.read.all", "files.readwrite.all"})


def escrita_concedida(provedor: str, escopos: frozenset[str]) -> bool:
    if provedor == "google":
        return bool(escopos & {GOOGLE_ESCRITA, GOOGLE_TOTAL})
    return "files.readwrite.all" in {e.lower() for e in escopos}


# ====================================================================== base das APIs
class _Api:
    API = ""

    def __init__(self, acesso: str, *, transporte: httpx.BaseTransport | None = None, timeout_s: int = 60) -> None:
        tempo = httpx.Timeout(timeout_s, connect=10.0)
        self._c = httpx.Client(timeout=tempo, transport=transporte, follow_redirects=False,
                               headers={"User-Agent": "AutosPDF", "Authorization": f"Bearer {acesso}"})
        self._demorado = httpx.Timeout(timeout_s, connect=10.0, read=max(timeout_s, 300))   # na última parte, o provedor junta o arquivo
        # Para os links pré-autenticados: sem o token.
        self._livre = httpx.Client(timeout=tempo, transport=transporte, follow_redirects=False, headers={"User-Agent": "AutosPDF"})

    def fechar(self) -> None:
        self._c.close()
        self._livre.close()

    def __enter__(self):
        return self

    def __exit__(self, *_) -> None:
        self.fechar()

    @staticmethod
    def _conferir(r: httpx.Response) -> None:
        s = r.status_code
        if s < 300:
            return
        if s == 401:
            raise ErroNuvem("nuvem_token", "O provedor recusou o token de acesso.", 401)
        if s == 403:
            raise ErroNuvem("nuvem_sem_permissao", "O provedor negou acesso a este item.", 403)
        if s == 404:
            raise ErroNuvem("nuvem_nao_encontrado", "Pasta ou arquivo não encontrado no provedor.", 404)
        if s in (429, 503):
            raise ErroNuvem("nuvem_ocupado", "O provedor pediu para aguardar. Tente de novo em instantes.", s)
        if s == 507:
            raise ErroNuvem("nuvem_sem_espaco", "Sem espaço disponível na conta do provedor.", 507)
        if 300 <= s < 400:
            raise ErroNuvem("nuvem_resposta_invalida", "O provedor respondeu com um redirecionamento inesperado.", s)
        raise ErroNuvem("falha_nuvem", "O provedor não concluiu a operação.", s)

    @staticmethod
    def _ler(r: httpx.Response, maximo: int, codigo: str = "resultado_excessivo", saida=None) -> bytes:
        """`saida`: arquivo que recebe o conteúdo conforme ele chega (memoria.EnvioTemporario), em vez de devolvê-lo."""
        partes, total = [], 0
        if saida is not None:
            saida.reiniciar()   # o pedido pode ser repetido com um acesso renovado
        for bloco in r.iter_bytes():
            total += len(bloco)
            if total > maximo:
                raise ErroNuvem(codigo, "O arquivo excede o tamanho máximo permitido." if codigo == "arquivo_grande"
                                else "O provedor devolveu uma resposta grande demais.")
            partes.append(bloco) if saida is None else saida.write(bloco)
        return b"".join(partes)

    def _rede(self, func):
        try:
            return func()
        except httpx.TimeoutException:
            raise ErroNuvem("tempo_excedido", "O provedor não respondeu a tempo.") from None
        except httpx.TransportError:
            raise ErroNuvem("nuvem_indisponivel", "Não foi possível falar com o provedor.") from None

    def _json(self, metodo: str, url: str, **kw) -> dict:
        def pedir():
            with self._c.stream(metodo, url, **kw) as r:
                self._conferir(r)
                return self._objeto(r)
        return self._rede(pedir)

    def _objeto(self, r: httpx.Response) -> dict:
        try:
            dados = json.loads(self._ler(r, MAX_JSON) or b"{}")
        except ValueError:
            raise ErroNuvem("nuvem_resposta_invalida", "O provedor devolveu uma resposta inválida.") from None
        if not isinstance(dados, dict):
            raise ErroNuvem("nuvem_resposta_invalida", "O provedor devolveu uma resposta inválida.")
        return dados

    def _baixar(self, cliente: httpx.Client, url: str, max_bytes: int, saida) -> None:
        def pedir():
            with cliente.stream("GET", url) as r:
                self._conferir(r)
                self._ler(r, max_bytes, "arquivo_grande", saida)
        self._rede(pedir)

    def _enviar_partes(self, cliente: httpx.Client, sessao: str, arquivo, total: int, andar, situacao, pergunta: dict) -> dict:
        """Manda o arquivo pela sessão de envio. `situacao(resposta, enviado)` devolve (o arquivo criado ou None, quanto o provedor já
        tem); `pergunta` é o pedido que consulta a sessão depois de uma falha: a parte pode ter chegado, e a resposta não."""
        def pedir(enviado: int, metodo: str, **kw):
            def ir():
                with cliente.stream(metodo, sessao, timeout=self._demorado, **kw) as r:
                    return situacao(r, enviado)
            return self._rede(ir)

        pos, falhas, perguntar = 0, 0, False
        erro = ErroNuvem("nuvem_resposta_invalida", "O provedor não confirmou o envio. Confira a pasta de destino antes de enviar de novo.")
        try:
            while falhas < TENTATIVAS:
                andar(pos)
                perguntou = perguntar or pos == total
                try:
                    if perguntou:
                        time.sleep(ESPERA_S * max(falhas, 1))
                        criado, novo = pedir(pos, **pergunta)
                    else:
                        arquivo.seek(pos)
                        parte = arquivo.read(min(PARTE_ENVIO, total - pos))
                        fim = pos + len(parte)
                        criado, novo = pedir(fim, "PUT", content=parte, headers={"Content-Range": f"bytes {pos}-{fim - 1}/{total}"})
                except ErroNuvem as e:
                    if not _passageiro(e):
                        raise
                    erro, falhas, perguntar = e, falhas + 1, True
                    continue
                if criado is not None:
                    return criado
                if not pos <= novo <= total:
                    break
                if novo > pos:
                    falhas = 0
                elif not perguntou or pos == total:
                    falhas += 1
                pos, perguntar = novo, False
            raise erro
        except BaseException:
            try:
                cliente.delete(sessao)   # cancela a sessão incompleta
            except httpx.HTTPError:
                pass
            raise

    @staticmethod
    def _ordenar(itens: list[dict]) -> list[dict]:
        itens.sort(key=lambda i: (i["tipo"] != "pasta", (i["nome"] or "").casefold()))
        return itens[:MAX_ITENS]


# ====================================================================== Google Drive
class Google(_Api):
    API = "https://www.googleapis.com"
    _CAMPOS = "nextPageToken,files(id,name,mimeType,size,modifiedTime)"

    def conta(self) -> str:
        d = self._json("GET", f"{self.API}/drive/v3/about", params={"fields": "user(displayName,emailAddress)"})
        return _texto((d.get("user") or {}).get("emailAddress")) or ""

    def unidades(self) -> list[dict]:
        u = [{"id": None, "nome": "Meu Drive", "tipo": "pessoal"}, {"id": "compartilhados", "nome": "Compartilhados comigo", "tipo": "compartilhados"}]
        token = None
        for _ in range(MAX_PAGINAS):
            p = {"pageSize": "100", "fields": "nextPageToken,drives(id,name)", **({"pageToken": token} if token else {})}
            d = self._json("GET", f"{self.API}/drive/v3/drives", params=p)
            for dr in d.get("drives") or []:
                if isinstance(dr, dict) and isinstance(dr.get("id"), str) and _ID_GOOGLE.fullmatch(dr["id"]):
                    u.append({"id": dr["id"], "nome": _texto(dr.get("name")) or "Drive compartilhado", "tipo": "equipe"})
            token = d.get("nextPageToken")
            if not isinstance(token, str) or not token:
                break
        return u

    def listar(self, unidade: str | None, pasta: str | None) -> list[dict]:
        unidade, pasta = validar_id(unidade, "google"), validar_id(pasta, "google")
        p = {"pageSize": "200", "fields": self._CAMPOS, "orderBy": "folder,name", "supportsAllDrives": "true",
             "includeItemsFromAllDrives": "true"}
        if unidade == "compartilhados" and pasta is None:
            p["q"] = "sharedWithMe = true and trashed = false"
        else:
            pai = pasta or (unidade if unidade not in (None, "compartilhados") else "root")
            p["q"] = f"'{pai}' in parents and trashed = false"
        if unidade not in (None, "compartilhados"):
            p.update(corpora="drive", driveId=unidade)
        itens: list[dict] = []
        token = None
        for _ in range(MAX_PAGINAS):
            d = self._json("GET", f"{self.API}/drive/v3/files", params={**p, **({"pageToken": token} if token else {})})
            for f in d.get("files") or []:
                item = self._item(f)
                if item:
                    itens.append(item)
            token = d.get("nextPageToken")
            if not isinstance(token, str) or not token or len(itens) >= MAX_ITENS:
                break
        return self._ordenar(itens)

    @staticmethod
    def _item(f) -> dict | None:
        if not isinstance(f, dict) or not isinstance(f.get("id"), str) or not _ID_GOOGLE.fullmatch(f["id"]):
            return None
        tipo = f.get("mimeType") or ""
        nome = _texto(f.get("name")) or "(sem nome)"
        if tipo == "application/vnd.google-apps.shortcut":
            return None
        pasta = tipo == PASTA_GOOGLE
        pdf = not pasta and (tipo == "application/pdf" or _ext(nome) == "pdf")
        nativo = tipo in NATIVOS_GOOGLE
        tamanho = f.get("size")
        return {"id": f["id"], "nome": nome, "tipo": "pasta" if pasta else "arquivo",
                "tamanho": int(tamanho) if isinstance(tamanho, str) and tamanho.isdigit() else None,
                "modificado": _texto(f.get("modifiedTime"), 40), "importavel": pdf or nativo, "converter": nativo}

    def baixar(self, unidade: str | None, arquivo: str, max_bytes: int, saida) -> str:
        validar_id(unidade, "google")
        arquivo = validar_id(arquivo, "google", opcional=False)
        meta = self._json("GET", f"{self.API}/drive/v3/files/{arquivo}", params={"fields": "id,name,mimeType,size", "supportsAllDrives": "true"})
        item = self._item({**meta, "id": arquivo})
        if item is None or item["tipo"] != "arquivo" or not item["importavel"]:
            raise ErroNuvem("formato_nao_suportado", "Só PDFs e arquivos do Documentos, Planilhas e Apresentações Google podem ser importados.")
        if item["tamanho"] is not None and item["tamanho"] > max_bytes:
            raise ErroNuvem("arquivo_grande", "O arquivo excede o tamanho máximo permitido.")
        if item["converter"]:
            url = f"{self.API}/drive/v3/files/{arquivo}/export?{urlencode({'mimeType': 'application/pdf'})}"
            nome = item["nome"]
        else:
            url = f"{self.API}/drive/v3/files/{arquivo}?{urlencode({'alt': 'media', 'supportsAllDrives': 'true'})}"
            nome = item["nome"]
        saida.comecar(None if item["converter"] else item["tamanho"], nome)
        self._baixar(self._c, url, max_bytes, saida)
        return nome

    def enviar(self, unidade: str | None, pasta: str | None, nome: str, arquivo, total: int, andar=lambda feito: None) -> dict:
        """`arquivo`: de acesso direto, com `total` bytes. `andar(feito)` é chamado antes de cada parte e pode interromper o envio."""
        unidade, pasta = validar_id(unidade, "google"), validar_id(pasta, "google")
        if unidade == "compartilhados" and pasta is None:
            raise ErroNuvem("destino_invalido", "Escolha uma pasta dentro de “Compartilhados comigo”.")
        pai = pasta or (unidade if unidade not in (None, "compartilhados") else "root")

        def iniciar():
            with self._c.stream("POST", f"{self.API}/upload/drive/v3/files",
                                params={"uploadType": "resumable", "supportsAllDrives": "true", "fields": "id,name"},
                                json={"name": nome, "mimeType": "application/pdf", "parents": [pai]},
                                headers={"X-Upload-Content-Type": "application/pdf", "X-Upload-Content-Length": str(total)}) as r:
                self._conferir(r)
                return r.headers.get("location", "")
        sessao = self._rede(iniciar)
        u = urlparse(sessao)
        if u.scheme != "https" or u.hostname != "www.googleapis.com" or not u.path.startswith("/upload/drive/v3/files"):
            raise ErroNuvem("nuvem_resposta_invalida", "O provedor indicou um endereço de envio inesperado.")

        def situacao(r: httpx.Response, enviado: int):
            if r.status_code == 308:   # falta arquivo; sem o cabeçalho, ainda não chegou nada
                m = re.fullmatch(r"bytes=0-(\d{1,15})", r.headers.get("range", ""))
                return None, int(m.group(1)) + 1 if m else 0
            self._conferir(r)
            d = self._objeto(r)
            return {"id": _texto(d.get("id")), "nome": _texto(d.get("name")) or nome}, total

        return self._enviar_partes(self._c, sessao, arquivo, total, andar, situacao,
                                   {"metodo": "PUT", "content": b"", "headers": {"Content-Range": f"bytes */{total}"}})


# ====================================================================== Microsoft Graph
class Microsoft(_Api):
    API = "https://graph.microsoft.com/v1.0"

    def __init__(self, acesso: str, *, transporte: httpx.BaseTransport | None = None, timeout_s: int = 60,
                 dominios: tuple[str, ...] = DOMINIOS_MICROSOFT) -> None:
        super().__init__(acesso, transporte=transporte, timeout_s=timeout_s)
        self.dominios = tuple(d.strip().lower().lstrip(".") for d in dominios if d.strip())

    def conta(self) -> str:
        d = self._json("GET", f"{self.API}/me", params={"$select": "displayName,mail,userPrincipalName"})
        return _texto(d.get("mail")) or _texto(d.get("userPrincipalName")) or ""

    def unidades(self) -> list[dict]:
        u = [{"id": None, "nome": "OneDrive", "tipo": "pessoal"}]
        try:
            sites = self._json("GET", f"{self.API}/me/followedSites", params={"$select": "id,displayName"}).get("value") or []
        except ErroNuvem as e:
            if e.codigo in ("nuvem_sem_permissao", "nuvem_nao_encontrado"):
                return u
            raise
        for s in sites[:MAX_SITES]:
            if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not _ID_MICROSOFT.fullmatch(s["id"]):
                continue
            libs = self._json("GET", f"{self.API}/sites/{quote(s['id'], safe=',.')}/drives", params={"$select": "id,name"}).get("value") or []
            for lib in libs:
                if isinstance(lib, dict) and isinstance(lib.get("id"), str) and _ID_MICROSOFT.fullmatch(lib["id"]):
                    u.append({"id": lib["id"], "nome": f"{_texto(s.get('displayName')) or 'Site'} › {_texto(lib.get('name')) or 'Documentos'}",
                              "tipo": "site"})
        return u

    @staticmethod
    def _base(unidade: str | None) -> str:
        return "/me/drive" if unidade is None else f"/drives/{quote(unidade, safe='!')}"

    def listar(self, unidade: str | None, pasta: str | None) -> list[dict]:
        unidade, pasta = validar_id(unidade, "microsoft"), validar_id(pasta, "microsoft")
        alvo = "/root" if pasta is None else f"/items/{quote(pasta, safe='!')}"
        url = f"{self.API}{self._base(unidade)}{alvo}/children?" + urlencode(
            {"$top": "200", "$select": "id,name,size,file,folder,lastModifiedDateTime"})
        itens: list[dict] = []
        for _ in range(MAX_PAGINAS):
            d = self._json("GET", url)
            for i in d.get("value") or []:
                item = self._item(i)
                if item:
                    itens.append(item)
            prox = d.get("@odata.nextLink")
            if not isinstance(prox, str) or len(itens) >= MAX_ITENS:
                break
            if not prox.startswith(self.API + "/"):
                raise ErroNuvem("nuvem_resposta_invalida", "O provedor indicou uma página seguinte fora da API.")
            url = prox
        return self._ordenar(itens)

    @staticmethod
    def _item(i) -> dict | None:
        if not isinstance(i, dict) or not isinstance(i.get("id"), str) or not _ID_MICROSOFT.fullmatch(i["id"]):
            return None
        nome = _texto(i.get("name")) or "(sem nome)"
        if isinstance(i.get("folder"), dict):
            tipo = "pasta"
        elif isinstance(i.get("file"), dict):
            tipo = "arquivo"
        else:
            return None
        ext = _ext(nome)
        pdf = tipo == "arquivo" and ext == "pdf"
        converter = tipo == "arquivo" and ext in CONVERTIVEIS_MICROSOFT
        tamanho = i.get("size")
        return {"id": i["id"], "nome": nome, "tipo": tipo, "tamanho": tamanho if isinstance(tamanho, int) else None,
                "modificado": _texto(i.get("lastModifiedDateTime"), 40), "importavel": pdf or converter, "converter": converter}

    def _permitido(self, url: str) -> str:
        u = urlparse(url)
        host = (u.hostname or "").lower()
        if u.scheme != "https" or not any(host == d or host.endswith("." + d) for d in self.dominios):
            raise ErroNuvem("nuvem_resposta_invalida", "O provedor indicou um endereço fora dos domínios permitidos.")
        return url

    def baixar(self, unidade: str | None, arquivo: str, max_bytes: int, saida) -> str:
        unidade = validar_id(unidade, "microsoft")
        arquivo = validar_id(arquivo, "microsoft", opcional=False)
        base = f"{self.API}{self._base(unidade)}/items/{quote(arquivo, safe='!')}"
        item = self._item({**self._json("GET", base, params={"$select": "id,name,size,file,folder"}), "id": arquivo})
        if item is None or item["tipo"] != "arquivo" or not item["importavel"]:
            raise ErroNuvem("formato_nao_suportado", "Só PDFs e documentos do Office podem ser importados.")
        if item["tamanho"] is not None and item["tamanho"] > max_bytes:
            raise ErroNuvem("arquivo_grande", "O arquivo excede o tamanho máximo permitido.")
        url = f"{base}/content" + ("?format=pdf" if item["converter"] else "")
        nome = item["nome"].rsplit(".", 1)[0] + ".pdf" if item["converter"] else item["nome"]
        saida.comecar(None if item["converter"] else item["tamanho"], nome)

        def pedir():
            with self._c.stream("GET", url) as r:
                if r.status_code in (301, 302, 303, 307, 308):
                    return self._permitido(r.headers.get("location", ""))
                self._conferir(r)
                self._ler(r, max_bytes, "arquivo_grande", saida)
        destino = self._rede(pedir)
        if destino is not None:
            self._baixar(self._livre, destino, max_bytes, saida)
        return nome

    def enviar(self, unidade: str | None, pasta: str | None, nome: str, arquivo, total: int, andar=lambda feito: None) -> dict:
        unidade, pasta = validar_id(unidade, "microsoft"), validar_id(pasta, "microsoft")
        pai = "/root" if pasta is None else f"/items/{quote(pasta, safe='!')}"
        url = f"{self.API}{self._base(unidade)}{pai}:/{quote(nome, safe='')}:/createUploadSession"
        sessao = self._json("POST", url, json={"item": {"@microsoft.graph.conflictBehavior": "rename"}}).get("uploadUrl")
        if not isinstance(sessao, str):
            raise ErroNuvem("nuvem_resposta_invalida", "O provedor não abriu a sessão de envio.")
        self._permitido(sessao)

        def situacao(r: httpx.Response, enviado: int):
            self._conferir(r)
            d = self._objeto(r)
            faltam = d.get("nextExpectedRanges")
            if r.status_code == 202 or isinstance(faltam, list):
                m = re.match(r"\d{1,15}", faltam[0]) if isinstance(faltam, list) and faltam and isinstance(faltam[0], str) else None
                return None, int(m.group()) if m else enviado
            return {"id": _texto(d.get("id")), "nome": _texto(d.get("name")) or nome}, total

        return self._enviar_partes(self._livre, sessao, arquivo, total, andar, situacao, {"metodo": "GET"})
