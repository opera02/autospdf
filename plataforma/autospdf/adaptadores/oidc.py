"""Cliente OpenID Connect para o login único (SSO-01, ADR 58): fluxo de código com PKCE S256 e cliente confidencial.

Só fala com o emissor configurado e com os endereços que a descoberta dele declarar. A descoberta
(`/.well-known/openid-configuration`) precisa repetir exatamente o emissor configurado. As chaves públicas (JWKS) ficam
em cache e são relidas quando aparece um `kid` desconhecido (rotação), no máximo uma vez a cada 30 segundos.

O ID token é validado por completo antes de qualquer dado dele ser usado: assinatura com algoritmo assimétrico da lista
(nunca `none` nem HMAC), chave do emissor, `iss`, `aud` (e `azp` quando há vários destinos), `exp`, `iat`, `nonce` do
próprio login e `sub`. O e-mail vem do ID token ou, se faltar, do userinfo do mesmo `sub`.
"""

from __future__ import annotations

import hmac
import logging
import ssl
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote_plus, urlencode, urlsplit

import httpx
import jwt

log = logging.getLogger("autospdf.oidc")

ALGORITMOS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")
TOLERANCIA_S = 60
VALIDADE_CACHE_S = 3600
INTERVALO_RELEITURA_S = 30
INTERVALO_FALHA_S = 20  # depois de uma descoberta que falhou, os pedidos falham na hora, sem esperar o provedor de novo
ESPERA_DESCOBERTA_S = 2  # quanto os demais pedidos esperam a leitura em andamento, contado do começo dela
PRAZO_CONEXAO_S = 5
MAX_RESPOSTA = 1024 * 1024
LOOPBACK = ("localhost", "127.0.0.1", "::1")


class ErroOIDC(Exception):
    """codigo: falha_provedor (provedor fora do ar ou resposta inesperada) | id_token_invalido."""

    def __init__(self, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.codigo = codigo


@dataclass(frozen=True)
class Identidade:
    emissor: str
    sujeito: str
    email: str | None
    email_verificado: bool
    nome: str


def endereco_aceito(url: str) -> bool:
    """https, ou http só na própria máquina (para testes). Sem usuário/senha, consulta ou fragmento."""
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    if not u.hostname or u.username or u.password or u.fragment:
        return False
    return u.scheme == "https" or (u.scheme == "http" and u.hostname in LOOPBACK)


def emissor_aceito(emissor: str) -> bool:
    return endereco_aceito(emissor) and not urlsplit(emissor).query


class Cache:
    """Descoberta e chaves por emissor, compartilhadas entre pedidos."""

    def __init__(self) -> None:
        self.trava = threading.Lock()
        self.descobertas: dict[str, tuple[float, dict]] = {}
        self.chaves: dict[str, tuple[float, dict]] = {}
        self.releituras: dict[str, float] = {}
        self.falhas: dict[str, tuple[float, str]] = {}
        self.leituras: dict[str, threading.Lock] = {}  # uma descoberta por vez, por emissor
        self.inicios: dict[str, float] = {}

    def limpar(self) -> None:
        with self.trava:
            self.descobertas.clear()
            self.chaves.clear()
            self.releituras.clear()
            self.falhas.clear()


class ClienteOIDC:
    def __init__(self, emissor: str, client_id: str, client_secret: str, *, cache: Cache, transporte=None, ca: str = "",
                 timeout_s: int = 20):
        self.emissor = emissor.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.cache = cache
        self.transporte = transporte
        self.ca = ca
        self.timeout_s = timeout_s

    # ------------------------------------------------------------------ HTTP
    def _http(self) -> httpx.Client:
        verificar = ssl.create_default_context(cafile=self.ca) if self.ca else True   # o TLS é sempre verificado
        prazos = httpx.Timeout(self.timeout_s, connect=PRAZO_CONEXAO_S)
        return httpx.Client(transport=self.transporte, verify=verificar, timeout=prazos, follow_redirects=False,
                            headers={"Accept": "application/json", "User-Agent": "AutosPDF"})

    @staticmethod
    def _corpo_json(r: httpx.Response, o_que: str) -> dict:
        if len(r.content) > MAX_RESPOSTA:
            raise ErroOIDC("falha_provedor", f"{o_que}: resposta grande demais")
        try:
            dados = r.json()
        except ValueError:
            raise ErroOIDC("falha_provedor", f"{o_que}: resposta não é JSON") from None
        if not isinstance(dados, dict):
            raise ErroOIDC("falha_provedor", f"{o_que}: resposta inesperada")
        return dados

    def _get(self, url: str, o_que: str, **kw) -> dict:
        try:
            with self._http() as http:
                r = http.get(url, **kw)
        except httpx.HTTPError as erro:
            raise ErroOIDC("falha_provedor", f"{o_que}: {type(erro).__name__}") from None
        if r.status_code != 200:
            raise ErroOIDC("falha_provedor", f"{o_que}: HTTP {r.status_code}")
        return self._corpo_json(r, o_que)

    # ------------------------------------------------------------------ descoberta e chaves
    def descoberta(self) -> dict:
        """Do cache ou do provedor, numa leitura por vez: um provedor lento não prende um fio de execução por pedido."""
        if (d := self._descoberta_guardada()) is not None:
            return d
        with self.cache.trava:
            leitura = self.cache.leituras.setdefault(self.emissor, threading.Lock())
        if not leitura.acquire(blocking=False):
            with self.cache.trava:
                vencida = self.cache.descobertas.get(self.emissor)
                inicio = self.cache.inicios.get(self.emissor)
            if vencida:  # enquanto a nova não chega, vale a anterior
                return vencida[1]
            espera = ESPERA_DESCOBERTA_S - (time.monotonic() - inicio if inicio is not None else 0)
            if espera <= 0 or not leitura.acquire(timeout=espera):
                raise ErroOIDC("falha_provedor", "descoberta: o provedor está demorando a responder")
        try:
            if (d := self._descoberta_guardada()) is not None:  # a leitura que se esperava já resolveu
                return d
            with self.cache.trava:
                self.cache.inicios[self.emissor] = time.monotonic()
            try:
                d = self._ler_descoberta()
            except ErroOIDC as erro:
                with self.cache.trava:
                    self.cache.falhas[self.emissor] = (time.monotonic(), str(erro))
                raise
            with self.cache.trava:
                self.cache.descobertas[self.emissor] = (time.monotonic(), d)
                self.cache.falhas.pop(self.emissor, None)
            return d
        finally:
            with self.cache.trava:
                self.cache.inicios.pop(self.emissor, None)
            leitura.release()

    def _descoberta_guardada(self) -> dict | None:
        """A descoberta ainda válida, ou None se é preciso ler. Falha recente é repetida sem ir ao provedor."""
        agora = time.monotonic()
        with self.cache.trava:
            guardada = self.cache.descobertas.get(self.emissor)
            falha = self.cache.falhas.get(self.emissor)
        if guardada and agora - guardada[0] < VALIDADE_CACHE_S:
            return guardada[1]
        if falha and agora - falha[0] < INTERVALO_FALHA_S:
            raise ErroOIDC("falha_provedor", falha[1])
        return None

    def _ler_descoberta(self) -> dict:
        d = self._get(f"{self.emissor}/.well-known/openid-configuration", "descoberta")
        if d.get("issuer") != self.emissor:
            raise ErroOIDC("falha_provedor", "a descoberta declara outro emissor")
        for campo in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not isinstance(d.get(campo), str) or not endereco_aceito(d[campo]):
                raise ErroOIDC("falha_provedor", f"descoberta sem {campo} válido")
        if d.get("userinfo_endpoint") is not None and not (isinstance(d["userinfo_endpoint"], str) and endereco_aceito(d["userinfo_endpoint"])):
            raise ErroOIDC("falha_provedor", "descoberta com userinfo_endpoint inválido")
        return d

    def _jwks(self, forcar: bool) -> dict | None:
        """Devolve as chaves; com `forcar`, relê do provedor se a última releitura forçada foi há mais de 30 s."""
        agora = time.monotonic()
        with self.cache.trava:
            guardadas = self.cache.chaves.get(self.emissor)
            if forcar:
                if agora - self.cache.releituras.get(self.emissor, -1e9) < INTERVALO_RELEITURA_S:
                    return None
                self.cache.releituras[self.emissor] = agora
            elif guardadas and agora - guardadas[0] < VALIDADE_CACHE_S:
                return guardadas[1]
        jwks = self._get(self.descoberta()["jwks_uri"], "chaves")
        if not isinstance(jwks.get("keys"), list):
            raise ErroOIDC("falha_provedor", "chaves: formato inesperado")
        with self.cache.trava:
            self.cache.chaves[self.emissor] = (agora, jwks)
        return jwks

    def _chave(self, kid: str | None, alg: str):
        for forcar in (False, True):
            jwks = self._jwks(forcar)
            if jwks is None:
                break
            candidatas = [k for k in jwks["keys"] if isinstance(k, dict) and k.get("use", "sig") == "sig"
                          and (kid is None or k.get("kid") == kid)]
            if len(candidatas) == 1:
                jwk = candidatas[0]
                if jwk.get("alg") not in (None, alg):
                    raise ErroOIDC("id_token_invalido", "a chave não é deste algoritmo")
                try:
                    return jwt.PyJWK(jwk, algorithm=alg).key
                except jwt.PyJWTError:
                    raise ErroOIDC("id_token_invalido", "a chave não serve para este algoritmo") from None
        raise ErroOIDC("id_token_invalido", "chave de assinatura desconhecida")

    # ------------------------------------------------------------------ fluxo
    def url_autorizacao(self, *, estado: str, nonce: str, desafio: str, redirect_uri: str, escopos: str) -> str:
        d = self.descoberta()
        lista = [e for e in escopos.split() if e]
        if "openid" not in lista:
            lista.insert(0, "openid")
        q = urlencode({"response_type": "code", "client_id": self.client_id, "redirect_uri": redirect_uri,
                       "scope": " ".join(lista), "state": estado, "nonce": nonce, "code_challenge": desafio,
                       "code_challenge_method": "S256"})
        separador = "&" if urlsplit(d["authorization_endpoint"]).query else "?"
        return d["authorization_endpoint"] + separador + q

    def trocar_codigo(self, codigo: str, verificador: str, redirect_uri: str) -> dict:
        d = self.descoberta()
        dados = {"grant_type": "authorization_code", "code": codigo, "redirect_uri": redirect_uri, "code_verifier": verificador}
        metodos = d.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        auth = None
        if "client_secret_basic" in metodos:   # RFC 6749 2.3.1: id e segredo codificados como formulário antes do Basic
            auth = (quote_plus(self.client_id), quote_plus(self.client_secret))
        else:
            dados.update(client_id=self.client_id, client_secret=self.client_secret)
        try:
            with self._http() as http:
                r = http.post(d["token_endpoint"], data=dados, auth=auth)
        except httpx.HTTPError as erro:
            raise ErroOIDC("falha_provedor", f"token: {type(erro).__name__}") from None
        corpo = self._corpo_json(r, "token") if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code != 200:
            raise ErroOIDC("falha_provedor", f"token: HTTP {r.status_code} {str(corpo.get('error', ''))[:60]}".strip())
        if not isinstance(corpo.get("id_token"), str):
            raise ErroOIDC("falha_provedor", "token: resposta sem id_token")
        return corpo

    def validar_id_token(self, token: str, nonce: str) -> dict:
        try:
            cab = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise ErroOIDC("id_token_invalido", "cabeçalho ilegível") from None
        alg = cab.get("alg")
        if alg not in ALGORITMOS:
            raise ErroOIDC("id_token_invalido", f"algoritmo não aceito: {str(alg)[:20]}")
        kid = cab.get("kid")
        if kid is not None and not isinstance(kid, str):
            raise ErroOIDC("id_token_invalido", "kid inválido")
        chave = self._chave(kid, alg)
        try:
            claims = jwt.decode(token, chave, algorithms=[alg], audience=self.client_id, issuer=self.emissor,
                                leeway=TOLERANCIA_S, options={"require": ["iss", "sub", "aud", "exp", "iat"]})
        except jwt.PyJWTError as erro:
            raise ErroOIDC("id_token_invalido", type(erro).__name__) from None
        aud = claims["aud"]
        if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != self.client_id:
            raise ErroOIDC("id_token_invalido", "vários destinos sem azp deste aplicativo")
        if "azp" in claims and claims["azp"] != self.client_id:
            raise ErroOIDC("id_token_invalido", "azp de outro aplicativo")
        if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(claims["nonce"], nonce):
            raise ErroOIDC("id_token_invalido", "nonce de outro login")
        if not isinstance(claims.get("sub"), str) or not 0 < len(claims["sub"]) <= 255:
            raise ErroOIDC("id_token_invalido", "sub inválido")
        return claims

    def _userinfo(self, acesso: str, sujeito: str) -> dict:
        url = self.descoberta().get("userinfo_endpoint")
        if not url or not acesso:
            return {}
        try:
            ui = self._get(url, "userinfo", headers={"Authorization": f"Bearer {acesso}"})
        except ErroOIDC as erro:
            log.warning("userinfo indisponível: %s", erro)
            return {}
        return ui if ui.get("sub") == sujeito else {}

    def identidade(self, codigo: str, verificador: str, redirect_uri: str, nonce: str) -> Identidade:
        tokens = self.trocar_codigo(codigo, verificador, redirect_uri)
        claims = self.validar_id_token(tokens["id_token"], nonce)
        fonte = claims
        if not claims.get("email"):
            ui = self._userinfo(str(tokens.get("access_token", "")), claims["sub"])
            if ui.get("email"):
                fonte = {**claims, **{k: ui[k] for k in ("email", "email_verified", "name", "given_name", "family_name") if k in ui}}
        email = fonte.get("email") if isinstance(fonte.get("email"), str) else None
        verificado = fonte.get("email_verified") is True or str(fonte.get("email_verified")).lower() == "true"
        nome = fonte.get("name") or " ".join(x for x in (fonte.get("given_name"), fonte.get("family_name")) if isinstance(x, str)) \
            or fonte.get("preferred_username") or ""
        return Identidade(self.emissor, claims["sub"], email.strip() if email else None, verificado,
                          str(nome).strip()[:200])
