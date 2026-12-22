"""Provedores de login único simulados: OpenID Connect (Core 1.0 e Discovery 1.0) e SAML 2.0 (perfil Web Browser SSO).

Nada aqui fala com a rede: um httpx.MockTransport entrega os pedidos ao provedor OIDC, e o SAML só monta respostas
assinadas para o navegador simulado levar ao AutosPDF. Escrito a partir das especificações públicas (OpenID Connect
Core 1.0, RFC 7636 PKCE, RFC 7517 JWK, SAML 2.0 Core e Bindings). A validação contra um provedor real fica em
testes/test_z_keycloak_real.py, com o Keycloak local de teste (scripts/keycloak_teste.py).

As "adulterações" reproduzem ataques conhecidos (token sem assinatura, troca de algoritmo, chave de outro emissor,
nonce de outro login, asserção embrulhada, comentário dentro do NameID) para provar que o AutosPDF recusa cada um.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import parse_qs, unquote_plus, urlparse

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def _b64url(dados: bytes) -> str:
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode()


def _s256(verificador: str) -> str:
    return _b64url(hashlib.sha256(verificador.encode()).digest())


def _json(status: int, corpo) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(corpo).encode(), headers={"content-type": "application/json"})


def _chave_rsa():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk_publica(chave, kid: str) -> dict:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(chave.public_key()))
    return {**jwk, "kid": kid, "use": "sig", "alg": "RS256"}


class OIDCSimulado:
    """Provedor OpenID Connect com fluxo de código, PKCE S256 obrigatório e códigos de uso único."""

    def __init__(self, emissor: str = "https://sso.teste.local/realms/escritorio", client_id: str = "autospdf"):
        self.emissor = emissor
        self.client_id = client_id
        self.client_secret = secrets.token_urlsafe(24)
        self.chave = _chave_rsa()
        self.kid = "chave-1"
        self.pessoas: dict[str, dict] = {}
        self.codigos: dict[str, dict] = {}
        self.acessos: dict[str, str] = {}
        self.pedidos: list[str] = []          # caminhos pedidos, para conferir o cache da descoberta e das chaves
        self.pedidos_token: list[dict] = []
        self.descoberta_extra: dict = {}
        self.fora_do_ar = False

    def pessoa(self, login: str, *, email: str | None, nome: str = "Pessoa Teste", verificado: bool = True,
               sub: str | None = None) -> dict:
        self.pessoas[login] = {"sub": sub or "sub-" + secrets.token_hex(8), "email": email, "email_verified": verificado,
                               "name": nome, "preferred_username": login}
        return self.pessoas[login]

    def rotacionar(self) -> None:
        """Troca a chave de assinatura (novo kid), como o provedor faz de tempos em tempos."""
        self.chave = _chave_rsa()
        self.kid = "chave-" + secrets.token_hex(4)

    # -------------------------------------------------- documentos públicos
    def descoberta(self) -> dict:
        return {"issuer": self.emissor, "authorization_endpoint": f"{self.emissor}/protocol/openid-connect/auth",
                "token_endpoint": f"{self.emissor}/protocol/openid-connect/token",
                "userinfo_endpoint": f"{self.emissor}/protocol/openid-connect/userinfo",
                "jwks_uri": f"{self.emissor}/protocol/openid-connect/certs",
                "response_types_supported": ["code"], "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256"], "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
                **self.descoberta_extra}

    def jwks(self) -> dict:
        return {"keys": [_jwk_publica(self.chave, self.kid)]}

    # -------------------------------------------------- o que a pessoa faz na página do provedor
    def consentir(self, url: str, login: str, **adulteracoes) -> dict:
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert url.startswith(self.descoberta()["authorization_endpoint"] + "?"), url
        assert q["response_type"] == "code" and q["client_id"] == self.client_id
        assert "openid" in q["scope"].split()
        assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
        assert len(q["state"]) >= 32 and len(q["nonce"]) >= 32
        codigo = secrets.token_urlsafe(24)
        self.codigos[codigo] = {"login": login, "desafio": q["code_challenge"], "redirect_uri": q["redirect_uri"],
                                "nonce": q["nonce"], "adulteracoes": adulteracoes}
        return {"code": codigo, "state": q["state"]}

    def recusar(self, url: str) -> dict:
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        return {"error": "access_denied", "state": q["state"]}

    # -------------------------------------------------- ID token
    def id_token(self, login: str, nonce: str, ad: dict) -> str:
        p = self.pessoas[login]
        agora = int(time.time())
        claims = {"iss": self.emissor, "sub": p["sub"], "aud": self.client_id, "exp": agora + 300, "iat": agora,
                  "auth_time": agora, "nonce": nonce, "azp": self.client_id, "name": p["name"],
                  "preferred_username": p["preferred_username"], "email_verified": p["email_verified"]}
        if p["email"] is not None:
            claims["email"] = p["email"]
        for k in ("iss", "aud", "nonce", "azp", "sub"):
            if k in ad:
                claims[k] = ad[k]
        if "exp" in ad:
            claims["exp"] = agora + ad["exp"]
        if "iat" in ad:
            claims["iat"] = agora + ad["iat"]
        for k in ad.get("sem", ()):
            claims.pop(k, None)
        alg = ad.get("alg", "RS256")
        kid = ad.get("kid", self.kid)
        if alg == "none":
            return _b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode()) + "." + _b64url(json.dumps(claims).encode()) + "."
        if alg == "HS256":  # confusão de algoritmo: o segredo HMAC é a chave pública (que qualquer um obtém)
            publica = self.chave.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            cab = _b64url(json.dumps({"alg": "HS256", "typ": "JWT", "kid": kid}).encode())
            corpo = _b64url(json.dumps(claims).encode())
            sig = hmac.new(publica, f"{cab}.{corpo}".encode(), hashlib.sha256).digest()
            return f"{cab}.{corpo}.{_b64url(sig)}"
        chave = _chave_rsa() if ad.get("outra_chave") else self.chave
        return jwt.encode(claims, chave, algorithm=alg, headers={"kid": kid})

    # -------------------------------------------------- pontos de acesso
    def token(self, req: httpx.Request) -> httpx.Response:
        f = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        self.pedidos_token.append(f)
        auth = req.headers.get("authorization", "")
        if auth.startswith("Basic "):
            cid, seg = (unquote_plus(x) for x in base64.b64decode(auth[6:]).decode().partition(":")[::2])
        else:
            cid, seg = f.get("client_id", ""), f.get("client_secret", "")
        if cid != self.client_id or not hmac.compare_digest(seg, self.client_secret):
            return _json(401, {"error": "invalid_client"})
        if f.get("grant_type") != "authorization_code":
            return _json(400, {"error": "unsupported_grant_type"})
        c = self.codigos.pop(f.get("code", ""), None)
        if c is None:
            return _json(400, {"error": "invalid_grant", "error_description": "código inválido ou já usado"})
        if f.get("redirect_uri") != c["redirect_uri"]:
            return _json(400, {"error": "invalid_grant", "error_description": "redirect_uri diferente"})
        if _s256(f.get("code_verifier", "")) != c["desafio"]:
            return _json(400, {"error": "invalid_grant", "error_description": "PKCE"})
        acesso = "acesso-" + secrets.token_urlsafe(16)
        self.acessos[acesso] = c["login"]
        return _json(200, {"access_token": acesso, "token_type": "Bearer", "expires_in": 300,
                           "id_token": self.id_token(c["login"], c["nonce"], c["adulteracoes"]), "scope": "openid email profile"})

    def userinfo(self, req: httpx.Request) -> httpx.Response:
        login = self.acessos.get(req.headers.get("authorization", "").removeprefix("Bearer "))
        if login is None:
            return _json(401, {"error": "invalid_token"})
        p = self.pessoas[login]
        return _json(200, {k: v for k, v in p.items() if v is not None and k != "preferred_username"})

    def tratar(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        self.pedidos.append(req.url.path)
        if self.fora_do_ar:
            raise httpx.ConnectError("provedor fora do ar", request=req)
        d = self.descoberta()
        if url == f"{self.emissor}/.well-known/openid-configuration":
            return _json(200, d)
        if url == d["jwks_uri"]:
            return _json(200, self.jwks())
        if url == d["token_endpoint"] and req.method == "POST":
            return self.token(req)
        if url == d["userinfo_endpoint"]:
            return self.userinfo(req)
        return _json(404, {"error": "not_found"})

    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.tratar)


# ====================================================================== SAML 2.0
NS_P = "urn:oasis:names:tc:SAML:2.0:protocol"
NS_A = "urn:oasis:names:tc:SAML:2.0:assertion"
NS_DS = "http://www.w3.org/2000/09/xmldsig#"
EMAIL_FMT = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
PERSISTENTE_FMT = "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent"
TRANSIENTE_FMT = "urn:oasis:names:tc:SAML:2.0:nameid-format:transient"


def certificado_autoassinado(nome: str, chave=None):
    """(chave, certificado PEM) de teste, válido por 1 dia."""
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import NameOID

    chave = chave or _chave_rsa()
    sujeito = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nome)])
    agora = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(sujeito).issuer_name(sujeito).public_key(chave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(agora - dt.timedelta(minutes=5))
            .not_valid_after(agora + dt.timedelta(days=1)).sign(chave, hashes.SHA256()))
    return chave, cert.public_bytes(serialization.Encoding.PEM).decode()


def _pem_chave(chave) -> str:
    return chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                               serialization.NoEncryption()).decode()


def _instante(segundos: int = 0) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + segundos))


class SAMLSimulado:
    """Provedor SAML: lê o AuthnRequest do HTTP-Redirect e devolve a resposta assinada que o navegador levaria (HTTP-POST)."""

    def __init__(self, entidade: str = "https://sso.teste.local/realms/escritorio"):
        self.entidade = entidade
        self.url = f"{entidade}/protocol/saml"
        self.chave, self.cert_pem = certificado_autoassinado("idp-teste")
        self.pessoas: dict[str, dict] = {}
        self.cert_sp: str | None = None      # se definido, o pedido precisa vir assinado com esta chave
        self.pedidos: list[dict] = []

    def pessoa(self, login: str, *, email: str | None, nome: str = "Pessoa Teste", nameid: str | None = None,
               formato: str = EMAIL_FMT, matricula: str | None = None) -> dict:
        self.pessoas[login] = {"email": email, "nome": nome, "nameid": nameid or email or login, "formato": formato,
                               "matricula": matricula}
        return self.pessoas[login]

    def ler_pedido(self, url: str) -> dict:
        import zlib

        from lxml import etree
        assert url.startswith(self.url + "?"), url
        consulta = urlparse(url).query
        q = {k: v[0] for k, v in parse_qs(consulta).items()}
        xml = zlib.decompress(base64.b64decode(q["SAMLRequest"]), -15)
        raiz = etree.fromstring(xml)
        assert raiz.tag == f"{{{NS_P}}}AuthnRequest" and raiz.get("Version") == "2.0"
        if self.cert_sp:
            from cryptography import x509
            from cryptography.hazmat.primitives import hashes
            from cryptography.hazmat.primitives.asymmetric import padding
            assert q.get("SigAlg") == "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256", "pedido sem assinatura"
            assinado = consulta.split("&Signature=")[0].encode()
            x509.load_pem_x509_certificate(self.cert_sp.encode()).public_key().verify(
                base64.b64decode(q["Signature"]), assinado, padding.PKCS1v15(), hashes.SHA256())
        pedido = {"id": raiz.get("ID"), "acs": raiz.get("AssertionConsumerServiceURL"), "destino": raiz.get("Destination"),
                  "emissor": raiz.findtext(f"{{{NS_A}}}Issuer"), "assinado": "Signature" in q,
                  "binding": raiz.get("ProtocolBinding")}
        self.pedidos.append(pedido)
        return pedido

    def responder(self, url: str, login: str, **ad) -> dict:
        """Resposta ao pedido da URL. `ad` reproduz erros e ataques; ver os testes de test_y_sso_saml.py."""
        import copy

        from lxml import etree
        from signxml import XMLSigner

        pedido = self.ler_pedido(url)
        p = self.pessoas[login]
        id_resp, id_ass = "_r" + secrets.token_hex(16), "_a" + secrets.token_hex(16)
        em_resposta_a = ad.get("em_resposta_a", pedido["id"])
        acs = ad.get("destinatario", pedido["acs"])
        audiencia = ad.get("audiencia", pedido["emissor"])
        emissor = ad.get("emissor", self.entidade)
        ate = _instante(ad.get("validade", 300))
        status = ad.get("status", "urn:oasis:names:tc:SAML:2.0:status:Success")
        atributos = ""
        if p["email"] is not None:
            atributos += (f'<saml:Attribute Name="email" NameFormat="urn:oasis:names:tc:SAML:2.0:attrname-format:basic">'
                          f'<saml:AttributeValue>{p["email"]}</saml:AttributeValue></saml:Attribute>')
        if p.get("matricula"):
            atributos += f'<saml:Attribute Name="matricula"><saml:AttributeValue>{p["matricula"]}</saml:AttributeValue></saml:Attribute>'
        atributos += (f'<saml:Attribute Name="displayName"><saml:AttributeValue>{p["nome"]}</saml:AttributeValue></saml:Attribute>')
        assercao = (
            f'<saml:Assertion xmlns:saml="{NS_A}" ID="{id_ass}" Version="2.0" IssueInstant="{_instante()}">'
            f'<saml:Issuer>{emissor}</saml:Issuer><ds:Signature xmlns:ds="{NS_DS}" Id="placeholder"></ds:Signature>'
            f'<saml:Subject><saml:NameID Format="{p["formato"]}">{p["nameid"]}</saml:NameID>'
            f'<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">'
            f'<saml:SubjectConfirmationData InResponseTo="{em_resposta_a}" NotOnOrAfter="{ate}" Recipient="{acs}"/>'
            f'</saml:SubjectConfirmation></saml:Subject>'
            f'<saml:Conditions NotBefore="{_instante(ad.get("inicio", -30))}" NotOnOrAfter="{ate}">'
            f'<saml:AudienceRestriction><saml:Audience>{audiencia}</saml:Audience></saml:AudienceRestriction></saml:Conditions>'
            f'<saml:AuthnStatement AuthnInstant="{_instante()}" SessionIndex="{secrets.token_hex(8)}">'
            f'<saml:AuthnContext><saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport'
            f'</saml:AuthnContextClassRef></saml:AuthnContext></saml:AuthnStatement>'
            f'<saml:AttributeStatement>{atributos}</saml:AttributeStatement></saml:Assertion>')
        elem_ass = etree.fromstring(assercao.encode())
        chave, cert = (certificado_autoassinado("idp-atacante") if ad.get("outra_chave") else (self.chave, self.cert_pem))
        assinador = XMLSigner(signature_algorithm="rsa-sha256", digest_algorithm="sha256",
                              c14n_algorithm="http://www.w3.org/2001/10/xml-exc-c14n#")
        assinar = ad.get("assinar", "assercao")
        if assinar in ("assercao", "ambos"):
            elem_ass = assinador.sign(elem_ass, key=_pem_chave(chave), cert=cert)
        else:
            elem_ass.remove(elem_ass.find(f"{{{NS_DS}}}Signature"))
        resposta = etree.fromstring((
            f'<samlp:Response xmlns:samlp="{NS_P}" xmlns:saml="{NS_A}" ID="{id_resp}" Version="2.0" '
            f'IssueInstant="{_instante()}" Destination="{acs}" InResponseTo="{em_resposta_a}">'
            f'<saml:Issuer>{emissor}</saml:Issuer>'
            + ('<ds:Signature xmlns:ds="%s" Id="placeholder"></ds:Signature>' % NS_DS if assinar in ("resposta", "ambos") else "")
            + f'<samlp:Status><samlp:StatusCode Value="{status}"/></samlp:Status></samlp:Response>').encode())
        if ad.get("cifrada"):
            cifrada = etree.SubElement(resposta, f"{{{NS_A}}}EncryptedAssertion")
            etree.SubElement(cifrada, "{http://www.w3.org/2001/04/xmlenc#}EncryptedData").text = "AAAA"
        elif not ad.get("sem_assercao"):
            resposta.append(elem_ass)
        if assinar in ("resposta", "ambos"):
            resposta = assinador.sign(resposta, key=_pem_chave(chave), cert=cert)
        # ---- adulterações depois da assinatura
        ns = {"saml": NS_A, "samlp": NS_P}
        if "trocar_nameid" in ad:
            resposta.find(".//saml:NameID", ns).text = ad["trocar_nameid"]
        if "comentario_nameid" in ad:   # "vitima@x<!---->.atacante": o texto antes do comentário é o da vítima
            n = resposta.find(".//saml:NameID", ns)
            antes, depois = ad["comentario_nameid"]
            n.text = antes
            com = etree.Comment("")
            com.tail = depois
            n.append(com)
        if ad.get("xsw"):   # embrulho: asserção forjada no lugar, a original assinada escondida em outro ponto
            original = resposta.find("saml:Assertion", ns)
            forjada = copy.deepcopy(original)
            forjada.set("ID", "_forjada" + secrets.token_hex(8))
            forjada.remove(forjada.find(f"{{{NS_DS}}}Signature"))
            forjada.find(".//saml:NameID", ns).text = ad["xsw"]
            if ad.get("xsw_local") == "extensoes":
                resposta.remove(original)
                ext = etree.Element(f"{{{NS_P}}}Extensions")
                ext.append(original)
                resposta.insert(1, ext)
                resposta.append(forjada)
            else:   # dentro do Advice da forjada
                resposta.remove(original)
                advice = etree.Element(f"{{{NS_A}}}Advice")
                advice.append(original)
                forjada.find("saml:Conditions", ns).addnext(advice)
                resposta.append(forjada)
        xml = etree.tostring(resposta)
        if ad.get("doctype"):
            xml = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY e "x">]>' + xml
        return {"SAMLResponse": base64.b64encode(xml).decode()}
