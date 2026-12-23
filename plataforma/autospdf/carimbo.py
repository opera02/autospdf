"""Carimbo de tempo RFC 3161 (SIG-05): leitura e conferência independentes do núcleo.

O núcleo (Stirling, TimestampController) pede o carimbo à autoridade de tempo configurada pelo administrador e o grava
como assinatura /DocTimeStamp numa atualização incremental. Aqui, sem depender do núcleo nem de bibliotecas novas, o
carimbo é lido do PDF e conferido:
  - o resumo (hash) que a autoridade carimbou é o dos bytes cobertos pelo /ByteRange;
  - o atributo messageDigest confere com o TSTInfo;
  - a assinatura da autoridade confere com o certificado que veio no próprio carimbo.
Isso mostra que o carimbo é íntegro e corresponde ao arquivo. Não mostra que a autoridade é confiável (isso depende da
cadeia de certificados e de quem a administra) e não é validação jurídica nem ICP-Brasil.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from pypdf import PdfReader

from . import pdf_util

OID_SIGNED_DATA = "1.2.840.113549.1.7.2"
OID_TSTINFO = "1.2.840.113549.1.9.16.1.4"
OID_MESSAGE_DIGEST = "1.2.840.113549.1.9.4"
RESUMOS = {"2.16.840.1.101.3.4.2.1": ("sha256", hashes.SHA256), "2.16.840.1.101.3.4.2.2": ("sha384", hashes.SHA384),
           "2.16.840.1.101.3.4.2.3": ("sha512", hashes.SHA512)}
ASSINATURAS_RSA = {"1.2.840.113549.1.1.1", "1.2.840.113549.1.1.11", "1.2.840.113549.1.1.12", "1.2.840.113549.1.1.13"}
ASSINATURAS_EC = {"1.2.840.10045.4.3.2", "1.2.840.10045.4.3.3", "1.2.840.10045.4.3.4"}
MAX_TOKEN = 64 * 1024


class ErroCarimbo(ValueError):
    pass


# ------------------------------------------------------------------ DER mínimo (só leitura)
def tlv(b: bytes, i: int) -> tuple[int, int, int]:
    """(tag, início do conteúdo, fim) do elemento que começa em i."""
    if i + 2 > len(b):
        raise ErroCarimbo("DER truncado")
    tag, n = b[i], b[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        if not 1 <= k <= 4:
            raise ErroCarimbo("comprimento DER inválido")
        n = int.from_bytes(b[i:i + k], "big")
        i += k
    if i + n > len(b):
        raise ErroCarimbo("DER truncado")
    return tag, i, i + n


def filhos(b: bytes, ini: int, fim: int) -> list[tuple[int, int, int, int]]:
    """Elementos dentro de [ini, fim): (tag, início do conteúdo, fim, início do elemento)."""
    out, i = [], ini
    while i < fim:
        tag, c, f = tlv(b, i)
        out.append((tag, c, f, i))
        i = f
    if i != fim:
        raise ErroCarimbo("DER inconsistente")
    return out


def oid(b: bytes) -> str:
    if not b:
        raise ErroCarimbo("OID vazio")
    partes = [b[0] // 40, b[0] % 40] if b[0] < 80 else [2, b[0] - 80]
    v = 0
    for x in b[1:]:
        v = (v << 7) | (x & 0x7F)
        if not x & 0x80:
            partes.append(v)
            v = 0
    return ".".join(map(str, partes))


def _gentime(b: bytes) -> datetime:
    s = b.decode("ascii").rstrip("Z")
    principal, _, fracao = s.partition(".")
    dt = datetime.strptime(principal, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    return dt.replace(microsecond=int((fracao + "000000")[:6])) if fracao else dt


# ------------------------------------------------------------------ token
def ler_token(token: bytes) -> dict:
    """Decompõe o TimeStampToken (CMS SignedData com TSTInfo) e confere a assinatura da autoridade."""
    t, c, f = tlv(token, 0)
    ci = filhos(token, c, f)
    if len(ci) != 2 or ci[0][0] != 0x06 or oid(token[ci[0][1]:ci[0][2]]) != OID_SIGNED_DATA or ci[1][0] != 0xA0:
        raise ErroCarimbo("não é um CMS SignedData")
    _, sc, sf, _ = filhos(token, ci[1][1], ci[1][2])[0]
    sd = filhos(token, sc, sf)
    encap = filhos(token, sd[2][1], sd[2][2])
    if oid(token[encap[0][1]:encap[0][2]]) != OID_TSTINFO:
        raise ErroCarimbo("o conteúdo não é um carimbo de tempo")
    _, oc, of_, _ = filhos(token, encap[1][1], encap[1][2])[0]
    tstinfo = token[oc:of_]
    certs = []
    for tag, cc, cf, _ in sd[3:]:
        if tag == 0xA0:
            certs = [x509.load_der_x509_certificate(token[ei:ef]) for _, _, ef, ei in filhos(token, cc, cf)]
    signer_set = [x for x in sd[3:] if x[0] == 0x31][-1]
    signers = filhos(token, signer_set[1], signer_set[2])
    if len(signers) != 1:
        raise ErroCarimbo("o carimbo deve ter um só assinante")
    si = filhos(token, signers[0][1], signers[0][2])
    sid, alg_resumo = si[1], si[2]
    attrs = next((x for x in si if x[0] == 0xA0), None)
    alg_assin = si[si.index(attrs) + 1] if attrs else si[3]
    assinatura = token[si[si.index(alg_assin) + 1][1]:si[si.index(alg_assin) + 1][2]]
    nome_resumo, classe_resumo = RESUMOS.get(oid(token[filhos(token, alg_resumo[1], alg_resumo[2])[0][1]:filhos(token, alg_resumo[1], alg_resumo[2])[0][2]]),
                                             (None, None))
    if classe_resumo is None:
        raise ErroCarimbo("algoritmo de resumo não suportado")

    # TSTInfo: version, policy, messageImprint, serialNumber, genTime, ...
    _, tc, tf = tlv(tstinfo, 0)
    ti = filhos(tstinfo, tc, tf)
    mi = filhos(tstinfo, ti[2][1], ti[2][2])
    alg_mi = filhos(tstinfo, mi[0][1], mi[0][2])[0]
    imprint_alg = RESUMOS.get(oid(tstinfo[alg_mi[1]:alg_mi[2]]), (None, None))[0]
    imprint = tstinfo[mi[1][1]:mi[1][2]]
    hora = _gentime(tstinfo[ti[4][1]:ti[4][2]])
    serie = int.from_bytes(tstinfo[ti[3][1]:ti[3][2]], "big")

    # assinante: certificado pelo número de série (IssuerAndSerialNumber) ou pelo identificador da chave
    cert = None
    if sid[0] == 0x30:
        num = filhos(token, sid[1], sid[2])[1]
        serie_cert = int.from_bytes(token[num[1]:num[2]], "big")
        cert = next((x for x in certs if x.serial_number == serie_cert), None)
    elif sid[0] == 0x80:
        ski = token[sid[1]:sid[2]]
        for x in certs:
            try:
                if x.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest == ski:
                    cert = x
            except x509.ExtensionNotFound:
                pass

    resumo_confere = assinatura_confere = False
    if attrs:
        digest = None
        for _, ac, af, _ in filhos(token, attrs[1], attrs[2]):
            a = filhos(token, ac, af)
            if oid(token[a[0][1]:a[0][2]]) == OID_MESSAGE_DIGEST:
                v = filhos(token, a[1][1], a[1][2])[0]
                digest = token[v[1]:v[2]]
        h = hashes.Hash(classe_resumo())
        h.update(tstinfo)
        resumo_confere = digest == h.finalize()
        assinado = b"\x31" + token[attrs[3] + 1:attrs[2]]  # [0] IMPLICIT → SET OF, como foi assinado
    else:
        resumo_confere, assinado = True, tstinfo
    if cert is not None:
        alg = oid(token[filhos(token, alg_assin[1], alg_assin[2])[0][1]:filhos(token, alg_assin[1], alg_assin[2])[0][2]])
        chave = cert.public_key()
        try:
            if alg in ASSINATURAS_RSA and isinstance(chave, rsa.RSAPublicKey):
                chave.verify(assinatura, assinado, padding.PKCS1v15(), classe_resumo())
                assinatura_confere = True
            elif alg in ASSINATURAS_EC and isinstance(chave, ec.EllipticCurvePublicKey):
                chave.verify(assinatura, assinado, ec.ECDSA(classe_resumo()))
                assinatura_confere = True
        except InvalidSignature:
            assinatura_confere = False
    autoridade = None
    if cert is not None:
        cn = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
        autoridade = cn[0].value if cn else cert.subject.rfc4514_string()
    return {"hora": hora, "serie": serie, "imprint_alg": imprint_alg, "imprint": imprint, "autoridade": autoridade,
            "certificado_sha256": cert.fingerprint(hashes.SHA256()).hex() if cert is not None else None,
            "resumo_confere": resumo_confere, "assinatura_confere": assinatura_confere}


# ------------------------------------------------------------------ PDF
def _assinaturas(reader: PdfReader):
    acro = reader.trailer["/Root"].get("/AcroForm")
    if acro is None:
        return
    pilha = list(acro.get_object().get("/Fields") or [])
    vistos = set()
    while pilha:
        ref = pilha.pop()
        chave = getattr(ref, "idnum", None)
        if chave in vistos:
            continue
        vistos.add(chave)
        campo = ref.get_object()
        pilha.extend(campo.get("/Kids") or [])
        if campo.get("/FT") == "/Sig" and campo.get("/V") is not None:
            yield campo["/V"].get_object()


def carimbos(pdf: bytes) -> list[dict]:
    """Carimbos de tempo de documento (/DocTimeStamp) do PDF, na ordem em que aparecem no arquivo."""
    reader = PdfReader(pdf_util.como_arquivo(pdf))
    out = []
    for v in _assinaturas(reader):
        if v.get("/Type") != "/DocTimeStamp" and v.get("/SubFilter") != "/ETSI.RFC3161":
            continue
        a, b, c, d = (int(x) for x in v["/ByteRange"])
        if a != 0 or b < 0 or c < a + b or c + d > len(pdf):
            out.append({"estado": "divergente", "motivo": "intervalo de bytes inválido"})
            continue
        bruto = bytes(v["/Contents"])
        _, _, fim = tlv(bruto, 0)
        if fim > MAX_TOKEN:
            raise ErroCarimbo("carimbo grande demais")
        info = ler_token(bruto[:fim])
        coberto = pdf[a:a + b] + pdf[c:c + d]
        nome = info["imprint_alg"] or "sha256"
        hash_confere = info["imprint"] == hashlib.new(nome, coberto).digest()
        ok = hash_confere and info["resumo_confere"] and info["assinatura_confere"]
        out.append({"estado": "integro" if ok else "divergente", "hora": info["hora"].isoformat(), "autoridade": info["autoridade"],
                    "serie": info["serie"], "certificado_sha256": info["certificado_sha256"], "hash_confere": hash_confere,
                    "assinatura_confere": info["assinatura_confere"], "cobre_ate_o_fim": c + d == len(pdf), "fim_coberto": c + d})
    return out
