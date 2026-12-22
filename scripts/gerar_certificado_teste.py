#!/usr/bin/env python3
"""Gera um certificado PKCS#12 autoassinado, descartável, para conferir na tela o cadastro de certificado, a assinatura
digital e os pedidos de assinatura (CER-01, SIG-02, SIG-04) no ambiente de desenvolvimento.

  .venv/Scripts/python scripts/gerar_certificado_teste.py "Ana Teste"

Grava build/dev/certificados-teste/<nome>.p12 e, ao lado, <nome>.senha.txt com uma senha aleatória (a senha não é
impressa). A pasta build/ fica fora do git. O certificado não tem valor jurídico nem cadeia ICP-Brasil: serve só para
teste, com PDFs sintéticos. Requer só a biblioteca `cryptography`, já instalada com a plataforma.
"""
from __future__ import annotations

import argparse
import re
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

RAIZ = Path(__file__).resolve().parents[1]
DESTINO = RAIZ / "build" / "dev" / "certificados-teste"


def gerar_p12(titular: str, senha: str, dias: int) -> bytes:
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, titular),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Teste AutosPDF")])
    agora = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(agora - timedelta(days=1))
            .not_valid_after(agora + timedelta(days=dias))
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .sign(chave, hashes.SHA256()))
    return pkcs12.serialize_key_and_certificates(titular.encode(), chave, cert, None,
                                                 serialization.BestAvailableEncryption(senha.encode()))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("titular", help='nome do titular de teste, por exemplo "Ana Teste"')
    ap.add_argument("--dias", type=int, default=30, help="validade em dias (padrão 30)")
    a = ap.parse_args()
    if not 1 <= a.dias <= 365:
        ap.error("--dias deve ficar entre 1 e 365")
    base = re.sub(r"[^a-z0-9]+", "-", a.titular.lower()).strip("-") or "teste"
    DESTINO.mkdir(parents=True, exist_ok=True)
    senha = secrets.token_urlsafe(18)
    arq = DESTINO / f"{base}.p12"
    arq.write_bytes(gerar_p12(a.titular, senha, a.dias))
    (DESTINO / f"{base}.senha.txt").write_text(senha + "\n", encoding="utf-8")
    print(f"Certificado de teste: {arq.relative_to(RAIZ)}")
    print(f"Senha (não impressa): {(DESTINO / f'{base}.senha.txt').relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
