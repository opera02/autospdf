"""ICP-Brasil SIMULADA: raízes, autoridades, certificados, LCRs, OCSP e carimbos de tempo gerados na hora, só para testes e
demonstração local. Os nomes imitam o formato da norma (O=ICP-Brasil) e dizem TESTE; nenhuma chave ou documento é de verdade.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import zipfile
from unittest import mock

from asn1crypto import keys as akeys
from asn1crypto import ocsp as aocsp
from asn1crypto import x509 as ax509
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509 import ocsp
from cryptography.x509.oid import AuthorityInformationAccessOID as AIA
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from cryptography.x509.name import _ASN1Type
from cryptography.x509.oid import ObjectIdentifier as O
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import fields, signers, timestamps
from pyhanko.sign.ades.api import CAdESSignedAttrSpec
from pyhanko.sign.ades.cades_asn1 import SignaturePolicyId, SignaturePolicyIdentifier
from pyhanko.sign.signers import pdf_signer
from pyhanko.sign.validation.dss import DocumentSecurityStore
from pyhanko_certvalidator.registry import SimpleCertificateStore

from autospdf import sinteticos

DIA = dt.timedelta(days=1)
AGORA = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
CPF, CNPJ = "12345678909", "11222333000181"     # números de exemplo, não pertencem a ninguém
DER = serialization.Encoding.DER
A3, A1, CARIMBO_T3 = "2.16.76.1.2.3.99", "2.16.76.1.2.1.99", "2.16.76.1.2.303.99"
AD_RB, AD_RT, AD_RC = "2.16.76.1.7.1.11.1.3", "2.16.76.1.7.1.12.1.3", "2.16.76.1.7.1.13.1.4"


def nome(cn: str, org: str = "ICP-Brasil", ou: str = "Autoridade de TESTE", serie: str | None = None) -> x509.Name:
    partes = [x509.NameAttribute(NameOID.COUNTRY_NAME, "BR"), x509.NameAttribute(NameOID.ORGANIZATION_NAME, org),
              x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, ou), x509.NameAttribute(NameOID.COMMON_NAME, cn)]
    if serie:
        partes.append(x509.NameAttribute(NameOID.SERIAL_NUMBER, serie))
    return x509.Name(partes)


def noutra_escrita(n: x509.Name) -> x509.Name:
    """O mesmo nome em outra codificação, outra caixa e com espaço a mais: para a RFC 5280 (7.1), é o mesmo nome."""
    return x509.Name([x509.NameAttribute(a.oid, a.value if a.oid == NameOID.COUNTRY_NAME else a.value.replace(" ", "  ").swapcase(), _ASN1Type.BMPString
                                         if a.oid != NameOID.COUNTRY_NAME else _ASN1Type.PrintableString) for a in n])


def refeito(e: Emitido, *, algoritmo: str = "", tipo_de_chave: str = "", chave=None) -> Emitido:
    """O certificado de `e` assinado de novo com `chave` (a dele, sem ela): com SHA-1, ou dizendo que a chave é de um tipo que ninguém conhece."""
    a = _a(e.cert)
    if algoritmo:
        a["tbs_certificate"]["signature"] = a["signature_algorithm"] = {"algorithm": algoritmo + "_ecdsa"}
    if tipo_de_chave:
        a = ax509.Certificate.load(a.dump(force=True).replace(bytes.fromhex("06072a8648ce3d0201"), bytes.fromhex(tipo_de_chave)))
    tbs = a["tbs_certificate"].dump(force=bool(algoritmo))
    a["signature_value"] = (chave or e.chave).sign(tbs, ec.ECDSA(hashes.SHA1() if algoritmo == "sha1" else hashes.SHA512()))
    return Emitido(x509.load_der_x509_certificate(a.dump()), e.chave, e.cadeia)


def nova_chave(curva=ec.SECP256R1):
    return ec.generate_private_key(curva())


def _resumo(chave):
    return hashes.SHA512() if isinstance(chave, ec.EllipticCurvePrivateKey) or hasattr(chave, "private_numbers") else None


def pessoa_fisica(cpf: str = CPF) -> bytes:
    return b"01011980" + cpf.encode() + b"0" * 11 + b"0" * 15 + b"SSPSP "


class Emitido:
    def __init__(self, cert: x509.Certificate, chave, cadeia: list[x509.Certificate]) -> None:
        self.cert, self.chave, self.cadeia = cert, chave, cadeia     # cadeia: do emissor até a raiz

    @property
    def der(self) -> bytes:
        return self.cert.public_bytes(DER)


class Autoridade(Emitido):
    def __init__(self, cn: str, emissora: Autoridade | None = None, *, org: str = "ICP-Brasil", de: float = -4000, ate: float = 4000,
                 url: str | None = None, chave=None, url_da_emissora: str | None = None, emissor: x509.Name | None = None) -> None:
        self.url = url or f"http://lcr.icp-teste.com.br/{abs(hash(cn)) % 10**8}.crl"
        chave = chave or nova_chave()
        mae = emissora or None
        chave_mae, sujeito = (mae.chave, emissor or mae.cert.subject) if mae else (chave, nome(cn, org))
        b = (x509.CertificateBuilder().subject_name(nome(cn, org)).issuer_name(sujeito).public_key(chave.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(AGORA + de * DIA).not_valid_after(AGORA + ate * DIA)
             .add_extension(x509.BasicConstraints(True, None), True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(chave.public_key()), False)
             .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True))
        if mae:
            b = b.add_extension(_pontos(url_da_emissora or mae.url), False)
        super().__init__(b.sign(chave_mae, _resumo(chave_mae)), chave, [])
        self.cadeia = [mae.cert, *mae.cadeia] if mae else []

    def emitir(self, cn: str = "FULANA DE TESTE", *, tipo: str | None = A3, cpf: str | None = CPF, cnpj: str | None = None, serie: str | None = None,
               de: float = -300, ate: float = 700, chave=None, urls: list[str] | None = None, url_ocsp: str | None = None,
               uso: str = "assinatura", texto_san: int = 0x04, emissor: x509.Name | None = None, sem_conferir: bool = False) -> Emitido:
        chave = chave or nova_chave()
        b = (x509.CertificateBuilder().subject_name(nome(cn, self.cert.subject.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)[0].value, serie=serie))
             .issuer_name(emissor or self.cert.subject).public_key(chave.public_key()).serial_number(x509.random_serial_number())
             .not_valid_before(AGORA + de * DIA).not_valid_after(AGORA + ate * DIA)
             .add_extension(x509.BasicConstraints(False, None), True)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.chave.public_key()), False)
             .add_extension(x509.KeyUsage(True, True, False, False, False, False, False, False, False), True)
             .add_extension(_pontos(*(urls if urls is not None else [self.url])), False))
        if tipo:
            b = b.add_extension(x509.CertificatePolicies([x509.PolicyInformation(O(tipo), None)]), False)
        outros = [("2.16.76.1.3.1", pessoa_fisica(cpf))] if cpf and not cnpj else []
        if cnpj:
            outros = [("2.16.76.1.3.4", pessoa_fisica(cpf or CPF)), ("2.16.76.1.3.2", b"FULANA RESPONSAVEL"), ("2.16.76.1.3.3", cnpj.encode())]
        if outros:
            b = b.add_extension(x509.SubjectAlternativeName([x509.OtherName(O(o), bytes([texto_san, len(v)]) + v) for o, v in outros]), False)
        if url_ocsp:
            b = b.add_extension(x509.AuthorityInformationAccess([x509.AccessDescription(AIA.OCSP, x509.UniformResourceIdentifier(url_ocsp))]), False)
        if uso == "carimbo":
            b = b.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.TIME_STAMPING]), True)
        if uso == "ocsp":
            b = b.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.OCSP_SIGNING]), False)
        if sem_conferir:
            b = b.add_extension(x509.OCSPNoCheck(), False)
        return Emitido(b.sign(self.chave, _resumo(self.chave)), chave, [self.cert, *self.cadeia])

    def lcr(self, *revogados: tuple[Emitido, dt.datetime], de: float = -1, ate: float = 5, chave=None, numero: int = 1, extra=None, encher: int = 0,
            comprometida_em: dt.datetime | None = None, emissor: x509.Name | None = None) -> bytes:
        b = (x509.CertificateRevocationListBuilder().issuer_name(emissor or self.cert.subject).last_update(AGORA + de * DIA).next_update(AGORA + ate * DIA)
             .add_extension(x509.CRLNumber(numero), False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.chave.public_key()), False))
        if extra is not None:
            b = b.add_extension(extra, True)
        for e, quando in revogados:
            r = x509.RevokedCertificateBuilder().serial_number(e.cert.serial_number).revocation_date(quando)
            if comprometida_em:
                r = r.add_extension(x509.InvalidityDate(comprometida_em.replace(tzinfo=None)), False)
            b = b.add_revoked_certificate(r.build())
        for i in range(encher):
            b = b.add_revoked_certificate(x509.RevokedCertificateBuilder().serial_number(10**30 + i).revocation_date(AGORA - DIA).build())
        k = chave or self.chave
        return b.sign(k, _resumo(k)).public_bytes(DER)

    def ocsp(self, alvo: Emitido, *, revogado_em: dt.datetime | None = None, por: Emitido | None = None, de: float = -0.1, ate: float = 1,
             produzida_em: dt.datetime | None = None) -> bytes:
        quem, chave = (por.cert, por.chave) if por else (self.cert, self.chave)
        b = ocsp.OCSPResponseBuilder().add_response(
            cert=alvo.cert, issuer=self.cert, algorithm=hashes.SHA256(),
            cert_status=ocsp.OCSPCertStatus.REVOKED if revogado_em else ocsp.OCSPCertStatus.GOOD, this_update=AGORA + de * DIA,
            next_update=AGORA + ate * DIA, revocation_time=revogado_em, revocation_reason=None).responder_id(ocsp.OCSPResponderEncoding.HASH, quem)
        if por:
            b = b.certificates([por.cert])
        der = b.sign(chave, hashes.SHA256()).public_bytes(DER)
        if produzida_em is None:
            return der
        r = aocsp.OCSPResponse.load(der)          # a biblioteca só escreve a hora de agora; quem forja escreve a que quiser
        basica = r["response_bytes"]["response"].parsed
        basica["tbs_response_data"]["produced_at"] = produzida_em
        basica["signature"] = chave.sign(basica["tbs_response_data"].dump(force=True), ec.ECDSA(hashes.SHA256()))
        return aocsp.OCSPResponse({"response_status": "successful", "response_bytes": {"response_type": "basic_ocsp_response", "response": basica}}).dump()


def _pontos(*urls: str) -> x509.CRLDistributionPoints:
    return x509.CRLDistributionPoints([x509.DistributionPoint([x509.UniformResourceIdentifier(u)], None, None, None) for u in urls] or
                                      [x509.DistributionPoint([x509.DirectoryName(nome("sem endereço"))], None, None, None)])


class Mundo:
    """Uma ICP completa: raiz, autoridade intermediária, autoridade final, carimbadora e uma cadeia do gov.br simulada."""

    def __init__(self) -> None:
        self.raiz = Autoridade("Autoridade Certificadora Raiz Brasileira v95 TESTE", url="http://lcr.icp-teste.com.br/raiz.crl")
        self.ac1 = Autoridade("AC Intermediaria TESTE", self.raiz, url="http://lcr.icp-teste.com.br/ac1.crl")
        self.ac2 = Autoridade("AC Final TESTE v5", self.ac1, url="http://lcr.icp-teste.com.br/ac2.crl")
        self.tempo = self.ac2.emitir("SERVIDOR DE CARIMBO TESTE", tipo=CARIMBO_T3, cpf=None, uso="carimbo", de=-3000, ate=3000,
                                     chave=rsa.generate_private_key(65537, 2048))   # o carimbador do pyHanko só aceita RSA
        self.gov_raiz = Autoridade("AC Raiz do Governo Federal do Brasil v95 TESTE", org="Gov-Br", url="http://lcr.gov-teste.com.br/raiz.crl")
        self.gov = Autoridade("AC Final do Governo Federal do Brasil v95 TESTE", self.gov_raiz, org="Gov-Br", url="http://lcr.gov-teste.com.br/ac.crl")
        self.estranha = Autoridade("Raiz Estranha TESTE", org="Empresa Qualquer", url="http://lcr.estranha.com.br/raiz.crl")

    def autoridades(self) -> list[bytes]:
        return [self.ac1.der, self.ac2.der]

    def lcrs(self, *revogados, **kw) -> list[bytes]:
        """As três listas em dia, com `revogados` na lista da autoridade final."""
        return [self.raiz.lcr(**kw), self.ac1.lcr(**kw), self.ac2.lcr(*revogados, **kw)]


# ------------------------------------------------------------------ assinatura
def _a(c: x509.Certificate) -> ax509.Certificate:
    return ax509.Certificate.load(c.public_bytes(DER))


def _k(k) -> akeys.PrivateKeyInfo:
    return akeys.PrivateKeyInfo.load(k.private_bytes(DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def carimbadora(e: Emitido, quando: dt.datetime) -> timestamps.DummyTimeStamper:
    return timestamps.DummyTimeStamper(_a(e.cert), _k(e.chave), SimpleCertificateStore.from_certs([_a(c) for c in e.cadeia[:-1]]), fixed_dt=quando)


def _na_data(quando: dt.datetime):
    class Relogio(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return quando.astimezone(tz)
    return mock.patch.object(pdf_signer, "datetime", Relogio)


def assinar(e: Emitido, pdf: bytes | None = None, *, campo: str = "Assinatura1", quando: dt.datetime | None = None, tsa: Emitido | None = None,
            carimbo_em: dt.datetime | None = None, politica: str | None = None, cadeia: bool = True, resumo: str = "sha512",
            pbad: bool | None = None, docmdp=None) -> bytes:
    """`quando` é a data que a assinatura declara; `carimbo_em`, a hora do carimbo de tempo da assinatura (com `tsa`)."""
    s = signers.SimpleSigner(signing_cert=_a(e.cert), signing_key=_k(e.chave),
                             cert_registry=SimpleCertificateStore.from_certs([_a(c) for c in (e.cadeia[:-1] if cadeia else [])]))
    spec = None
    if politica:
        spec = CAdESSignedAttrSpec(signature_policy_identifier=SignaturePolicyIdentifier({"signature_policy_id": SignaturePolicyId(
            {"sig_policy_id": politica, "sig_policy_hash": {"digest_algorithm": {"algorithm": "sha256"}, "digest": hashlib.sha256(b"politica").digest()}})}))
    sub = fields.SigSeedSubFilter.PBAD_PADES if (pbad if pbad is not None else bool(politica)) else fields.SigSeedSubFilter.PADES
    meta = signers.PdfSignatureMetadata(field_name=campo, md_algorithm=resumo, subfilter=sub, cades_signed_attr_spec=spec,
                                        certify=docmdp is not None, docmdp_permissions=docmdp or fields.MDPPerm.FILL_FORMS)
    with _na_data(quando or AGORA):
        return signers.sign_pdf(IncrementalPdfFileWriter(io.BytesIO(pdf or sinteticos.peticao())), meta, signer=s,
                                timestamper=carimbadora(tsa, carimbo_em or AGORA) if tsa else None).getvalue()


def carimbar_documento(pdf: bytes, tsa: Emitido, quando: dt.datetime) -> bytes:
    saida = signers.PdfTimeStamper(carimbadora(tsa, quando)).timestamp_pdf(IncrementalPdfFileWriter(io.BytesIO(pdf)), "sha256")
    return saida.getvalue()


def guardar_no_documento(pdf: bytes, certs: list[Emitido] = (), lcrs: list[bytes] = (), ocsps: list[bytes] = ()) -> bytes:
    """Acrescenta o DSS (certificados e revogação dentro do PDF), como nas assinaturas AD-RC."""
    from asn1crypto import crl
    from pyhanko.pdf_utils.reader import PdfFileReader

    saida = io.BytesIO(pdf)
    conteudo = PdfFileReader(io.BytesIO(pdf)).embedded_signatures[0].pkcs7_content
    DocumentSecurityStore.add_dss(output_stream=saida, sig_contents=conteudo.hex().encode("ascii").upper(), certs=[_a(c.cert) for c in certs],
                                  crls=[crl.CertificateList.load(x) for x in lcrs], ocsps=[aocsp.OCSPResponse.load(x) for x in ocsps])
    return saida.getvalue()


def adulterar(pdf: bytes) -> bytes:
    i, m = pdf.index(b"stream"), bytearray(pdf)
    m[i + 12] ^= 1
    return bytes(m)


# ------------------------------------------------------------------ pacotes de raízes
def pacote_zip(*certs: Emitido, extra: dict[str, bytes] | None = None) -> tuple[bytes, str]:
    """Um pacote no formato do arquivo único do ITI e o texto do arquivo com o SHA-512 dele."""
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for i, c in enumerate(certs):
            z.writestr(f"certificado{i}.crt", c.cert.public_bytes(serialization.Encoding.PEM if i % 2 else DER))
        for n, v in (extra or {}).items():
            z.writestr(n, v)
    return b.getvalue(), f"{hashlib.sha512(b.getvalue()).hexdigest()}  ACcompactado.zip\n"


def pacote_p7b(*certs: Emitido) -> tuple[bytes, str]:
    dados = pkcs7.serialize_certificates([c.cert for c in certs], DER)
    return dados, hashlib.sha512(dados).hexdigest()
