"""Provedor de serviço SAML 2.0 para o login único (SSO-02, ADR 58): pedido pelo HTTP-Redirect, resposta pelo HTTP-POST.

A resposta é validada nesta ordem, antes de qualquer dado dela ser usado:

1. tamanho e Base64; XML sem DTD nem entidades, lido sem rede;
2. status Success (outro status vira "recusada");
3. nenhuma asserção cifrada e exatamente uma asserção no documento inteiro (defesa contra o embrulho de assinatura);
4. assinatura da asserção (ou da resposta inteira) verificada com o certificado configurado do provedor, nunca com o
   que vem na mensagem; algoritmos SHA-2 apenas;
5. todos os dados são lidos só do elemento que a assinatura cobre: emissor, público (Audience), janela de validade,
   confirmação bearer com Recipient igual ao ACS e InResponseTo de um pedido nosso, e o NameID sem comentários.

O que falta (documentado no ADR 58): asserções cifradas, logout único (SLO) e login começado pelo provedor.
"""

from __future__ import annotations

import base64
import binascii
import re
import secrets
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from lxml import etree
from signxml import DigestAlgorithm, SignatureConfiguration, SignatureMethod, XMLVerifier
from signxml.exceptions import InvalidInput, InvalidSignature

from .oidc import Identidade

NS_P = "urn:oasis:names:tc:SAML:2.0:protocol"
NS_A = "urn:oasis:names:tc:SAML:2.0:assertion"
NS_MD = "urn:oasis:names:tc:SAML:2.0:metadata"
NS_DS = "http://www.w3.org/2000/09/xmldsig#"
POST = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
SUCESSO = "urn:oasis:names:tc:SAML:2.0:status:Success"
BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
FMT_EMAIL = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
FMT_TRANSIENTE = "urn:oasis:names:tc:SAML:2.0:nameid-format:transient"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
MAX_RESPOSTA = 512 * 1024
TOLERANCIA = timedelta(seconds=120)
ATRIB_EMAIL = ("email", "mail", "emailaddress", "urn:oid:0.9.2342.19200300.100.1.3",
               "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress")
ATRIB_NOME = ("displayname", "name", "cn", "urn:oid:2.16.840.1.113730.3.1.241",
              "http://schemas.microsoft.com/identity/claims/displayname")
ATRIB_PRENOME = ("givenname", "firstname", "urn:oid:2.5.4.42", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname")
ATRIB_SOBRENOME = ("sn", "surname", "lastname", "urn:oid:2.5.4.4", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/surname")

CONFIG_ASSINATURA = SignatureConfiguration(
    location="./", expect_references=1,
    signature_methods=frozenset({SignatureMethod.RSA_SHA256, SignatureMethod.RSA_SHA384, SignatureMethod.RSA_SHA512,
                                 SignatureMethod.ECDSA_SHA256, SignatureMethod.ECDSA_SHA384, SignatureMethod.ECDSA_SHA512,
                                 SignatureMethod.SHA256_RSA_MGF1, SignatureMethod.SHA384_RSA_MGF1, SignatureMethod.SHA512_RSA_MGF1}),
    digest_algorithms=frozenset({DigestAlgorithm.SHA256, DigestAlgorithm.SHA384, DigestAlgorithm.SHA512}))


class ErroSAML(Exception):
    """codigo: resposta_invalida | recusada_no_provedor | assercao_cifrada."""

    def __init__(self, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.codigo = codigo


@dataclass(frozen=True)
class Resultado:
    id_pedido: str
    id_assercao: str
    expira: datetime
    identidade: Identidade


def _invalida(mensagem: str) -> ErroSAML:
    return ErroSAML("resposta_invalida", mensagem)


def _agora() -> datetime:
    return datetime.now(timezone.utc)


def _instante(valor: str | None) -> datetime | None:
    if valor is None:
        return None
    try:
        t = datetime.fromisoformat(valor.strip())
    except ValueError:
        raise _invalida("data em formato inesperado") from None
    if t.tzinfo is None:
        raise _invalida("data sem fuso")
    return t.astimezone(timezone.utc)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _der_base64(cert_pem: str) -> str:
    cert = x509.load_pem_x509_certificate(cert_pem.encode())
    return base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode()


# ------------------------------------------------------------------ pedido de login (HTTP-Redirect)
def pedido_login(*, idp_url: str, sp_entidade: str, acs: str, chave_pem: str | None = None) -> tuple[str, str]:
    """Devolve (URL do provedor com o AuthnRequest, ID do pedido). Assina o pedido se houver chave (RSA-SHA256)."""
    id_pedido = "_" + secrets.token_hex(20)
    req = etree.Element(f"{{{NS_P}}}AuthnRequest", nsmap={"samlp": NS_P, "saml": NS_A})
    req.set("ID", id_pedido)
    req.set("Version", "2.0")
    req.set("IssueInstant", _iso(_agora()))
    req.set("Destination", idp_url)
    req.set("AssertionConsumerServiceURL", acs)
    req.set("ProtocolBinding", POST)
    etree.SubElement(req, f"{{{NS_A}}}Issuer").text = sp_entidade
    pol = etree.SubElement(req, f"{{{NS_P}}}NameIDPolicy")
    pol.set("Format", FMT_EMAIL)
    pol.set("AllowCreate", "true")
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    deflate = comp.compress(etree.tostring(req)) + comp.flush()
    params = [("SAMLRequest", base64.b64encode(deflate).decode())]
    if chave_pem:
        chave = serialization.load_pem_private_key(chave_pem.encode(), password=None)
        if not isinstance(chave, rsa.RSAPrivateKey):
            raise ValueError("a chave do AutosPDF para o SAML precisa ser RSA")
        params.append(("SigAlg", RSA_SHA256))
        assinado = urlencode(params)   # a assinatura cobre os valores como aparecem na URL (SAML Bindings 3.4.4.1)
        sig = chave.sign(assinado.encode(), padding.PKCS1v15(), hashes.SHA256())
        consulta = assinado + "&" + urlencode([("Signature", base64.b64encode(sig).decode())])
    else:
        consulta = urlencode(params)
    return idp_url + ("&" if urlsplit(idp_url).query else "?") + consulta, id_pedido


# ------------------------------------------------------------------ metadados do AutosPDF
def metadados_sp(*, sp_entidade: str, acs: str, cert_pem: str | None) -> bytes:
    raiz = etree.Element(f"{{{NS_MD}}}EntityDescriptor", nsmap={"md": NS_MD, "ds": NS_DS})
    raiz.set("entityID", sp_entidade)
    sp = etree.SubElement(raiz, f"{{{NS_MD}}}SPSSODescriptor")
    sp.set("AuthnRequestsSigned", "true" if cert_pem else "false")
    sp.set("WantAssertionsSigned", "true")
    sp.set("protocolSupportEnumeration", NS_P)
    if cert_pem:
        kd = etree.SubElement(sp, f"{{{NS_MD}}}KeyDescriptor")
        kd.set("use", "signing")
        xd = etree.SubElement(etree.SubElement(kd, f"{{{NS_DS}}}KeyInfo"), f"{{{NS_DS}}}X509Data")
        etree.SubElement(xd, f"{{{NS_DS}}}X509Certificate").text = _der_base64(cert_pem)
    etree.SubElement(sp, f"{{{NS_MD}}}NameIDFormat").text = FMT_EMAIL
    a = etree.SubElement(sp, f"{{{NS_MD}}}AssertionConsumerService")
    a.set("Binding", POST)
    a.set("Location", acs)
    a.set("index", "0")
    a.set("isDefault", "true")
    return etree.tostring(raiz, xml_declaration=True, encoding="UTF-8")


# ------------------------------------------------------------------ resposta (HTTP-POST)
def _ler_xml(resposta_b64: str | None) -> etree._Element:
    if not resposta_b64 or len(resposta_b64) > MAX_RESPOSTA * 4 // 3 + 4:
        raise _invalida("resposta ausente ou grande demais")
    try:
        dados = base64.b64decode(re.sub(r"\s+", "", resposta_b64), validate=True)
    except (binascii.Error, ValueError):
        raise _invalida("Base64 inválido") from None
    if len(dados) > MAX_RESPOSTA:
        raise _invalida("resposta grande demais")
    if re.search(rb"<!\s*(DOCTYPE|ENTITY)", dados, re.IGNORECASE):
        raise _invalida("DTD não é aceita")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, dtd_validation=False, huge_tree=False)
    try:
        raiz = etree.fromstring(dados, parser)
    except etree.XMLSyntaxError:
        raise _invalida("XML malformado") from None
    if raiz.getroottree().docinfo.doctype:
        raise _invalida("DTD não é aceita")
    return raiz


def _verificar(elemento: etree._Element, cert_pem: str) -> etree._Element:
    """Verifica a assinatura que é filha direta de `elemento` e devolve o elemento assinado (o próprio, com o mesmo ID)."""
    try:
        r = XMLVerifier().verify(etree.tostring(elemento), x509_cert=cert_pem, expect_config=CONFIG_ASSINATURA)
    except (InvalidSignature, InvalidInput) as erro:
        raise _invalida(f"assinatura: {type(erro).__name__}") from None
    assinado = r.signed_xml
    if assinado is None or assinado.tag != elemento.tag or assinado.get("ID") != elemento.get("ID") or not elemento.get("ID"):
        raise _invalida("a assinatura não cobre o elemento inteiro")
    return assinado


def _texto_limpo(el: etree._Element | None) -> str | None:
    """Texto do elemento; recusa comentários e instruções no meio (ataque do comentário no NameID)."""
    if el is None:
        return None
    if any(not isinstance(f.tag, str) for f in el.iter() if f is not el) or len(el):
        raise _invalida("conteúdo inesperado dentro de um valor")
    return (el.text or "").strip()


def _atributos(assercao: etree._Element) -> dict[str, list[str]]:
    saida: dict[str, list[str]] = {}
    for at in assercao.iterfind(f"{{{NS_A}}}AttributeStatement/{{{NS_A}}}Attribute"):
        nome = (at.get("Name") or "").strip().lower()
        valores = [(x.text or "").strip() for x in at.iterfind(f"{{{NS_A}}}AttributeValue") if not len(x)]   # só texto simples
        valores = [v for v in valores if v]
        if nome and valores:
            saida.setdefault(nome, []).extend(valores)
    return saida


def _primeiro(attrs: dict[str, list[str]], nomes: tuple[str, ...]) -> str | None:
    for n in nomes:
        if attrs.get(n):
            return attrs[n][0]
    return None


def validar_resposta(resposta_b64: str | None, *, idp_entidade: str, idp_cert_pem: str, sp_entidade: str, acs: str,
                     atributo_id: str = "", email_confiavel: bool = False, agora: datetime | None = None) -> Resultado:
    """`atributo_id` é o atributo que identifica a pessoa para sempre; sem ele vale o NameID. O SAML não diz se o e-mail foi
    conferido: `email_confiavel` é a declaração da administração sobre o provedor."""
    agora = agora or _agora()
    raiz = _ler_xml(resposta_b64)
    if raiz.tag != f"{{{NS_P}}}Response":
        raise _invalida("não é uma resposta SAML")
    status = raiz.find(f"{{{NS_P}}}Status/{{{NS_P}}}StatusCode")
    if status is None or status.get("Value") != SUCESSO:
        raise ErroSAML("recusada_no_provedor", "o provedor não concluiu o login")
    if next(raiz.iter(f"{{{NS_A}}}EncryptedAssertion"), None) is not None:
        raise ErroSAML("assercao_cifrada", "asserções cifradas não são aceitas")
    assercoes = list(raiz.iter(f"{{{NS_A}}}Assertion"))
    if len(assercoes) != 1:
        raise _invalida("a resposta precisa ter exatamente uma asserção")
    original = assercoes[0]
    if original.getparent() is not raiz:
        raise _invalida("asserção fora do lugar")
    if original.find(f"{{{NS_DS}}}Signature") is not None:
        assercao = _verificar(original, idp_cert_pem)
    elif raiz.find(f"{{{NS_DS}}}Signature") is not None:
        resposta = _verificar(raiz, idp_cert_pem)
        dentro = list(resposta.iter(f"{{{NS_A}}}Assertion"))
        if len(dentro) != 1:
            raise _invalida("a resposta assinada precisa ter exatamente uma asserção")
        assercao = dentro[0]
    else:
        raise _invalida("resposta sem assinatura")

    # ---- daqui em diante, só o elemento assinado
    if _texto_limpo(assercao.find(f"{{{NS_A}}}Issuer")) != idp_entidade:
        raise _invalida("emissor diferente do configurado")
    cond = assercao.find(f"{{{NS_A}}}Conditions")
    if cond is None:
        raise _invalida("asserção sem condições")
    antes, depois = _instante(cond.get("NotBefore")), _instante(cond.get("NotOnOrAfter"))
    if antes and agora + TOLERANCIA < antes:
        raise _invalida("asserção ainda não vale")
    if depois and agora - TOLERANCIA >= depois:
        raise _invalida("asserção vencida")
    publicos = [_texto_limpo(a) for a in cond.iterfind(f"{{{NS_A}}}AudienceRestriction/{{{NS_A}}}Audience")]
    if sp_entidade not in publicos:
        raise _invalida("asserção para outro aplicativo")
    sujeito = assercao.find(f"{{{NS_A}}}Subject")
    if sujeito is None:
        raise _invalida("asserção sem sujeito")
    confirmacao = None
    for sc in sujeito.iterfind(f"{{{NS_A}}}SubjectConfirmation"):
        d = sc.find(f"{{{NS_A}}}SubjectConfirmationData")
        if sc.get("Method") == BEARER and d is not None and d.get("Recipient") == acs and d.get("InResponseTo") \
                and d.get("NotOnOrAfter") and agora - TOLERANCIA < _instante(d.get("NotOnOrAfter")) \
                and not (d.get("NotBefore") and agora + TOLERANCIA < _instante(d.get("NotBefore"))):
            confirmacao = d
            break
    if confirmacao is None:
        raise _invalida("confirmação do sujeito ausente, para outro endereço ou vencida")
    nameid = sujeito.find(f"{{{NS_A}}}NameID")
    valor = _texto_limpo(nameid)
    if not valor or len(valor) > 500:
        raise _invalida("NameID ausente")
    formato = nameid.get("Format") or ""
    attrs = _atributos(assercao)
    email = _primeiro(attrs, ATRIB_EMAIL) or (valor if formato == FMT_EMAIL or "@" in valor else None)
    nome = _primeiro(attrs, ATRIB_NOME) or " ".join(x for x in (_primeiro(attrs, ATRIB_PRENOME), _primeiro(attrs, ATRIB_SOBRENOME)) if x)
    if atributo_id:
        ident = _primeiro(attrs, (atributo_id.lower(),))
        if not ident or len(ident) > 450:
            raise ErroSAML("sem_identificador", "a resposta não traz o atributo de AUTOSPDF_SAML_ATRIBUTO_ID")
        sujeito_estavel = f"atributo:{ident}"
    elif formato == FMT_TRANSIENTE:   # muda a cada login: a identidade estável é o e-mail
        sujeito_estavel = f"email:{email.strip().lower()}" if email else ""
    else:
        sujeito_estavel = valor
    expira = _instante(confirmacao.get("NotOnOrAfter"))
    if depois and depois < expira:
        expira = depois
    return Resultado(id_pedido=confirmacao.get("InResponseTo"), id_assercao=assercao.get("ID") or "",
                     expira=expira + TOLERANCIA,
                     identidade=Identidade(idp_entidade, sujeito_estavel, email, email_confiavel, (nome or "").strip()[:200]))
