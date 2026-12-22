"""TLS entre os servidores do conjunto (ADR 60).

Uma autoridade interna, própria da instalação, assina os certificados do banco e das plataformas. Cada certificado
serve para os dois lados (servidor e cliente): o proxy do primeiro servidor se apresenta às plataformas com o seu, e
uma plataforma com AUTOSPDF_TLS_CA só aceita conexões de quem tem certificado dessa autoridade (TLS mútuo). A chave
da autoridade fica no diretório de geração, fora dos contêineres: guarde-a à parte, como o chaveiro.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import re
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_NOME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DIAS_AUTORIDADE = 3650
DIAS_CERTIFICADO = 825


def _gravar_chave(caminho: Path, chave) -> None:
    dados = chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(dados)


def _autoridade(destino: Path):
    ca_pem, ca_chave = destino / "ca.pem", destino / "ca-chave.pem"
    if ca_pem.exists() and ca_chave.exists():
        return (x509.load_pem_x509_certificate(ca_pem.read_bytes()),
                serialization.load_pem_private_key(ca_chave.read_bytes(), password=None))
    chave = ec.generate_private_key(ec.SECP256R1())
    nome = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "AutosPDF"),
                      x509.NameAttribute(NameOID.COMMON_NAME, "AutosPDF - autoridade interna do conjunto")])
    agora = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(agora - dt.timedelta(minutes=5))
            .not_valid_after(agora + dt.timedelta(days=DIAS_AUTORIDADE))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False, key_agreement=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(chave.public_key()), critical=False)
            .sign(chave, hashes.SHA256()))
    _gravar_chave(ca_chave, chave)
    ca_pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert, chave


def gerar(destino: Path, servidores: dict[str, list[str]], dias: int = DIAS_CERTIFICADO) -> list[Path]:
    """Gera (ou reaproveita) a autoridade e um certificado por nome: <nome>.pem e <nome>-chave.pem. Cada certificado
    vale para os nomes e endereços dados, mais localhost e 127.0.0.1 (healthcheck do próprio contêiner)."""
    for nome in servidores:
        if not _NOME.match(nome):
            raise ValueError(f"nome de certificado inválido: {nome!r} (letras minúsculas, números e hífen)")
    destino.mkdir(parents=True, exist_ok=True)
    ca, ca_chave = _autoridade(destino)
    feitos: list[Path] = []
    agora = dt.datetime.now(dt.timezone.utc)
    for nome, enderecos in servidores.items():
        alternativos: list[x509.GeneralName] = []
        for item in dict.fromkeys([*enderecos, "localhost", "127.0.0.1"]):
            item = item.strip()
            if not item:
                continue
            try:
                alternativos.append(x509.IPAddress(ipaddress.ip_address(item)))
            except ValueError:
                alternativos.append(x509.DNSName(item))
        chave = ec.generate_private_key(ec.SECP256R1())
        cert = (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "AutosPDF"),
                                         x509.NameAttribute(NameOID.COMMON_NAME, nome)]))
                .issuer_name(ca.subject).public_key(chave.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(agora - dt.timedelta(minutes=5)).not_valid_after(agora + dt.timedelta(days=dias))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=False, content_commitment=False,
                                             data_encipherment=False, key_agreement=True, key_cert_sign=False, crl_sign=False,
                                             encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
                .add_extension(x509.SubjectAlternativeName(alternativos), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_chave.public_key()), critical=False)
                .sign(ca_chave, hashes.SHA256()))
        _gravar_chave(destino / f"{nome}-chave.pem", chave)
        (destino / f"{nome}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        feitos += [destino / f"{nome}.pem", destino / f"{nome}-chave.pem"]
    return feitos


def _arquivo(nome: str) -> str:
    """Caminho de AUTOSPDF_<NOME>; arquivo vazio (segredo do compose sem conteúdo) conta como ausente."""
    caminho = (os.environ.get(f"AUTOSPDF_{nome}") or "").strip()
    if caminho and Path(caminho).is_file() and Path(caminho).stat().st_size == 0:
        return ""
    return caminho


def opcoes_servidor() -> dict:
    """Parâmetros de TLS para o uvicorn: AUTOSPDF_TLS_CERTIFICADO e AUTOSPDF_TLS_CHAVE ligam o HTTPS; com
    AUTOSPDF_TLS_CA, só clientes com certificado dessa autoridade conectam (o proxy do conjunto)."""
    cert, chave, ca = _arquivo("TLS_CERTIFICADO"), _arquivo("TLS_CHAVE"), _arquivo("TLS_CA")
    if not cert:
        return {}
    if not chave:
        raise ValueError("AUTOSPDF_TLS_CERTIFICADO exige AUTOSPDF_TLS_CHAVE (a chave privada do certificado)")
    op: dict = {"ssl_certfile": cert, "ssl_keyfile": chave}
    if ca:
        op.update(ssl_ca_certs=ca, ssl_cert_reqs=ssl.CERT_REQUIRED)
    return op


def contexto_cliente() -> ssl.SSLContext:
    """Contexto do healthcheck do próprio contêiner (https://127.0.0.1): confere a autoridade interna quando houver e
    se apresenta com o certificado do servidor, que também vale como cliente. Sem a CA configurada, a conexão é só
    com o próprio processo pela interface local e o certificado não é conferido."""
    op = opcoes_servidor()
    if op.get("ssl_ca_certs"):
        ctx = ssl.create_default_context(cafile=op["ssl_ca_certs"])
    else:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    if op:
        ctx.load_cert_chain(op["ssl_certfile"], op["ssl_keyfile"])
    return ctx
