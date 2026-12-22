#!/usr/bin/env python3
"""Keycloak de teste, novo e isolado, para validar o login único (SSO-01 OIDC e SSO-02 SAML) contra um provedor real.

  python scripts/keycloak_teste.py subir     # cria o contêiner, o realm "autospdf", os clientes e as contas de teste
  python scripts/keycloak_teste.py descer    # remove o contêiner e os arquivos gerados

Cria só o contêiner "autospdf-teste-kc" (imagem oficial, modo de desenvolvimento, banco interno vazio, sem volume) e
publica apenas em 127.0.0.1: HTTP na porta 18080 e HTTPS na 18444, com certificado de uma CA gerada aqui. O realm é
importado de um JSON gerado na hora:

- cliente OIDC confidencial "autospdf", com PKCE S256 obrigatório;
- cliente SAML "urn:autospdf:teste", que exige o pedido de login assinado com a chave do AutosPDF e assina a
  resposta e a asserção; NameID no formato e-mail;
- contas "ana.kc" (e-mail verificado) e "beto.kc" (e-mail não verificado).

Senhas, segredo do cliente, chaves e certificados ficam em build/dev/keycloak-teste/ (fora do git) e não são
impressos. Os testes que usam a instância (plataforma/testes/test_z_keycloak_real.py) são pulados sem ela no ar.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import io
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

RAIZ = Path(__file__).resolve().parents[1]
DIR = RAIZ / "build" / "dev" / "keycloak-teste"
NOME = "autospdf-teste-kc"
IMAGEM = os.environ.get("AUTOSPDF_TESTE_IMAGEM_KEYCLOAK", "quay.io/keycloak/keycloak:26.8.3")
PORTA_HTTP = int(os.environ.get("AUTOSPDF_TESTE_KC_PORTA", "18080"))
PORTA_HTTPS = int(os.environ.get("AUTOSPDF_TESTE_KC_PORTA_TLS", "18444"))
REALM = "autospdf"
CLIENTE_OIDC = "autospdf"
SP_ENTIDADE = "urn:autospdf:teste"
# Endereços do AutosPDF que podem receber o retorno: testes (TestClient), dev_local e a pilha Docker.
BASES = ("http://testserver", "http://127.0.0.1:8000", "http://localhost:8000", "https://localhost:8443")
CONTAS = {"verificado": ("ana.kc", "Ana", "Keycloak", True), "nao_verificado": ("beto.kc", "Beto", "Keycloak", False)}


def docker(*args: str, tempo: int = 600, verificar: bool = True, env: dict | None = None,
           entrada: bytes | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(["docker", *args], capture_output=True, input=entrada, timeout=tempo,
                       env={**os.environ, "MSYS_NO_PATHCONV": "1", **(env or {})})
    if verificar and r.returncode != 0:
        raise SystemExit(f"docker {args[0]} falhou: {r.stderr.decode('utf-8', 'replace').strip()[-400:]}")
    return r


def _chave() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _pem_chave(k) -> bytes:
    return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _pem_cert(c: x509.Certificate) -> bytes:
    return c.public_bytes(serialization.Encoding.PEM)


def _certificado(nome: str, chave, emissor_nome=None, emissor_chave=None, *, ca: bool = False, san: list | None = None) -> x509.Certificate:
    agora = dt.datetime.now(dt.timezone.utc)
    sujeito = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nome)])
    b = (x509.CertificateBuilder().subject_name(sujeito).issuer_name(emissor_nome or sujeito).public_key(chave.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(agora - dt.timedelta(minutes=5))
         .not_valid_after(agora + dt.timedelta(days=30))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if ca:
        b = b.add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                                          key_encipherment=False, data_encipherment=False, key_agreement=False,
                                          encipher_only=False, decipher_only=False), critical=True)
    if san:
        b = b.add_extension(x509.SubjectAlternativeName(san), critical=False)
        b = b.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    return b.sign(emissor_chave or chave, hashes.SHA256())


def _realm(segredo: str, senhas: dict, cert_sp_der_b64: str) -> dict:
    usuarios = [{"username": login, "email": f"{login}@teste.local", "emailVerified": verificado, "enabled": True,
                 "firstName": nome, "lastName": sobrenome, "requiredActions": [],
                 "credentials": [{"type": "password", "value": senhas[login], "temporary": False}]}
                for login, nome, sobrenome, verificado in CONTAS.values()]
    return {
        "realm": REALM, "enabled": True, "displayName": "AutosPDF (teste)",
        "sslRequired": "none",          # só em 127.0.0.1; o pedido chega ao contêiner pela rede do Docker
        "registrationAllowed": False, "loginWithEmailAllowed": True, "duplicateEmailsAllowed": False, "verifyEmail": False,
        "clients": [
            {"clientId": CLIENTE_OIDC, "name": "AutosPDF OIDC (teste)", "enabled": True, "protocol": "openid-connect",
             "publicClient": False, "clientAuthenticatorType": "client-secret", "secret": segredo,
             "standardFlowEnabled": True, "implicitFlowEnabled": False, "directAccessGrantsEnabled": False,
             "serviceAccountsEnabled": False, "redirectUris": [f"{b}/api/v1/sso/oidc/retorno" for b in BASES],
             "attributes": {"pkce.code.challenge.method": "S256"}},
            {"clientId": SP_ENTIDADE, "name": "AutosPDF SAML (teste)", "enabled": True, "protocol": "saml",
             "redirectUris": [f"{b}/api/v1/sso/saml/acs" for b in BASES],
             "attributes": {"saml.assertion.signature": "true", "saml.server.signature": "true",
                            "saml.client.signature": "true", "saml.signing.certificate": cert_sp_der_b64,
                            "saml.signature.algorithm": "RSA_SHA256",
                            "saml_signature_canonicalization_method": "http://www.w3.org/2001/10/xml-exc-c14n#",
                            "saml_force_name_id_format": "true", "saml_name_id_format": "email",
                            "saml.encrypt": "false", "saml.authnstatement": "true"},
             "protocolMappers": [
                 {"name": "email", "protocol": "saml", "protocolMapper": "saml-user-property-mapper", "consentRequired": False,
                  "config": {"user.attribute": "email", "attribute.name": "email", "attribute.nameformat": "Basic"}},
                 {"name": "nome", "protocol": "saml", "protocolMapper": "saml-user-property-mapper", "consentRequired": False,
                  "config": {"user.attribute": "firstName", "attribute.name": "givenName", "attribute.nameformat": "Basic"}},
                 {"name": "sobrenome", "protocol": "saml", "protocolMapper": "saml-user-property-mapper", "consentRequired": False,
                  "config": {"user.attribute": "lastName", "attribute.name": "sn", "attribute.nameformat": "Basic"}}]},
        ],
        "users": usuarios,
    }


def _tar(arquivos: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        # só as pastas novas: data/ e conf/ já existem na imagem e não devem ter dono nem permissão trocados
        for pasta in sorted({n.rsplit("/", 1)[0] for n in arquivos}):
            info = tarfile.TarInfo(pasta)
            info.type, info.mode, info.uid, info.gid = tarfile.DIRTYPE, 0o755, 1000, 0
            t.addfile(info)
        for nome, dados in arquivos.items():
            info = tarfile.TarInfo(nome)
            info.size, info.mode, info.uid, info.gid = len(dados), 0o644, 1000, 0   # chave só de teste, dentro do contêiner
            t.addfile(info, io.BytesIO(dados))
    return buf.getvalue()


def subir() -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    if docker("ps", "-q", "-f", f"name=^{NOME}$").stdout.strip():
        print("instância já no ar:", json.loads((DIR / "ambiente.json").read_text(encoding="utf-8"))["oidc"]["emissor"])
        return
    descer(silencioso=True)
    DIR.mkdir(parents=True, exist_ok=True)

    # CA e certificado do servidor (HTTPS), chave e certificado do AutosPDF como provedor de serviço SAML
    ca_chave = _chave()
    ca = _certificado("AutosPDF CA de teste do Keycloak", ca_chave, ca=True)
    srv_chave = _chave()
    srv = _certificado("localhost", srv_chave, ca.subject, ca_chave,
                       san=[x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    sp_chave = _chave()
    sp = _certificado("autospdf-sp-teste", sp_chave)
    (DIR / "ca.crt").write_bytes(_pem_cert(ca))
    (DIR / "sp.key").write_bytes(_pem_chave(sp_chave))
    (DIR / "sp.crt").write_bytes(_pem_cert(sp))

    segredo = secrets.token_urlsafe(32)
    senhas = {login: secrets.token_urlsafe(18) for login, *_ in CONTAS.values()}
    senha_admin = secrets.token_urlsafe(24)
    (DIR / "cliente_segredo.txt").write_text(segredo, encoding="utf-8")
    (DIR / "senhas.json").write_text(json.dumps(senhas), encoding="utf-8")
    (DIR / "admin_senha.txt").write_text(senha_admin, encoding="utf-8")
    realm = _realm(segredo, senhas, base64.b64encode(sp.public_bytes(serialization.Encoding.DER)).decode())

    docker("create", "--name", NOME, "-p", f"127.0.0.1:{PORTA_HTTP}:8080", "-p", f"127.0.0.1:{PORTA_HTTPS}:8443",
           "--memory", "1g", "--pids-limit", "512",
           "-e", "KC_BOOTSTRAP_ADMIN_USERNAME=admin", "-e", "KC_BOOTSTRAP_ADMIN_PASSWORD",
           IMAGEM, "start-dev", "--import-realm",
           "--https-certificate-file=/opt/keycloak/conf/tls/servidor.crt",
           "--https-certificate-key-file=/opt/keycloak/conf/tls/servidor.key",
           env={"KC_BOOTSTRAP_ADMIN_PASSWORD": senha_admin})
    docker("cp", "-", f"{NOME}:/opt/keycloak", entrada=_tar({
        "data/import/autospdf-realm.json": json.dumps(realm).encode(),
        "conf/tls/servidor.crt": _pem_cert(srv) + _pem_cert(ca),
        "conf/tls/servidor.key": _pem_chave(srv_chave),
    }))
    docker("start", NOME)

    emissor = f"http://127.0.0.1:{PORTA_HTTP}/realms/{REALM}"
    print("aguardando o Keycloak (30 s a 2 minutos)…")
    for _ in range(120):
        try:
            if httpx.get(f"{emissor}/.well-known/openid-configuration", timeout=5).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if not docker("ps", "-q", "-f", f"name=^{NOME}$").stdout.strip():
            raise SystemExit("o contêiner do Keycloak parou; veja: docker logs " + NOME)
        time.sleep(2)
    else:
        raise SystemExit("o Keycloak não respondeu a tempo; veja: docker logs " + NOME)

    # certificado de assinatura do provedor SAML, lido dos metadados públicos do realm
    descritor = httpx.get(f"{emissor}/protocol/saml/descriptor", timeout=10).text
    cert_b64 = re.search(r"<(?:\w+:)?X509Certificate>([^<]+)</", descritor).group(1).strip()
    pem = "-----BEGIN CERTIFICATE-----\n" + "\n".join(cert_b64[i:i + 64] for i in range(0, len(cert_b64), 64)) + "\n-----END CERTIFICATE-----\n"
    (DIR / "idp.crt").write_text(pem, encoding="utf-8")
    https = f"https://localhost:{PORTA_HTTPS}/realms/{REALM}"
    httpx.get(f"{https}/.well-known/openid-configuration", verify=str(DIR / "ca.crt"), timeout=10).raise_for_status()

    ambiente = {
        "imagem": IMAGEM,
        "oidc": {"emissor": emissor, "emissor_https": https, "ca": str(DIR / "ca.crt"), "client_id": CLIENTE_OIDC,
                 "segredo_arquivo": str(DIR / "cliente_segredo.txt")},
        "saml": {"idp_entidade": emissor, "idp_url": f"{emissor}/protocol/saml", "idp_cert_arquivo": str(DIR / "idp.crt"),
                 "sp_entidade": SP_ENTIDADE, "sp_chave_arquivo": str(DIR / "sp.key"), "sp_cert_arquivo": str(DIR / "sp.crt")},
        "contas": {k: {"login": login, "email": f"{login}@teste.local", "email_verificado": verif}
                   for k, (login, _n, _s, verif) in CONTAS.items()},
        "senhas_arquivo": str(DIR / "senhas.json"),
    }
    (DIR / "ambiente.json").write_text(json.dumps(ambiente, indent=2), encoding="utf-8")
    print(f"Keycloak no ar: {emissor} (HTTPS em {https}, CA em {DIR / 'ca.crt'}); contas de teste: "
          + ", ".join(c[0] for c in CONTAS.values()))


def descer(silencioso: bool = False) -> None:
    docker("rm", "-f", "-v", NOME, verificar=False)
    for nome in ("ambiente.json", "cliente_segredo.txt", "senhas.json", "admin_senha.txt", "ca.crt", "sp.key", "sp.crt", "idp.crt"):
        (DIR / nome).unlink(missing_ok=True)
    if not silencioso:
        print("instância de teste removida")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("acao", choices=("subir", "descer"))
    {"subir": subir, "descer": descer}[ap.parse_args().acao]()
    sys.exit(0)
