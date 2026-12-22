#!/usr/bin/env python3
"""Token PKCS#11 de teste (SoftHSM2) atrás do assinador de verdade, para validar o SIG-06 (ADR 65) com uma biblioteca
PKCS#11 real, sem token físico.

  python scripts/token_teste.py subir     # constrói a imagem de teste, cria o token e sobe o assinador
  python scripts/token_teste.py descer    # remove o contêiner e os arquivos gerados

A imagem de teste é a da plataforma (AUTOSPDF_IMAGEM_PLATAFORMA, padrão autospdf/plataforma:0.1.0) com o SoftHSM2
(BSD-2-Clause) e o pkcs11-tool do OpenSC (LGPL-2.1) acrescentados. É só ferramenta de teste: não entra na imagem do
produto. Na partida, o contêiner cria um token "autospdf-teste" em tmpfs, importa uma chave RSA 2048 com o certificado
do titular (CKA_ID 01) e um certificado de autoridade sem chave (CKA_ID 02), e só então roda `autospdf assinador` com a
biblioteca do SoftHSM. O contêiner "autospdf-teste-token" é publicado apenas em 127.0.0.1:18095, sem rede para fora
além dessa porta, com a raiz só de leitura e sem privilégios.

PIN, segredo do assinador, chave e certificados de teste ficam em build/dev/token-teste/ (fora do git) e não são
impressos. Os testes que usam a instância (plataforma/testes/test_z_token_softhsm.py) são pulados sem ela.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

RAIZ = Path(__file__).resolve().parents[1]
DIR = RAIZ / "build" / "dev" / "token-teste"
NOME = "autospdf-teste-token"
IMAGEM_BASE = os.environ.get("AUTOSPDF_IMAGEM_PLATAFORMA", "autospdf/plataforma:0.1.0")
IMAGEM = "autospdf/token-teste:local"
PORTA = int(os.environ.get("AUTOSPDF_TESTE_TOKEN_PORTA", "18095"))
LIB = "/usr/lib/softhsm/libsofthsm2.so"

DOCKERFILE = f"""FROM {IMAGEM_BASE}
USER root
RUN set -eux; apt-get update; apt-get install -y --no-install-recommends softhsm2 opensc; rm -rf /var/lib/apt/lists/*
COPY iniciar.sh /usr/local/bin/iniciar-token-teste
RUN chmod 0755 /usr/local/bin/iniciar-token-teste
USER 10001:10001
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8095/saude', timeout=3)"]
ENTRYPOINT ["/usr/local/bin/iniciar-token-teste"]
"""

# Roda como 10001, com / só de leitura: o token vive em /tmp (tmpfs) e some quando o contêiner para.
INICIAR = f"""#!/bin/sh
set -eu
export SOFTHSM2_CONF=/tmp/softhsm2.conf
mkdir -p /tmp/tokens /tmp/estado
printf 'directories.tokendir = /tmp/tokens\\nobjectstore.backend = file\\nlog.level = ERROR\\nslots.removable = false\\n' > "$SOFTHSM2_CONF"
PIN="$(cat /run/secrets/token_pin)"
SO="$(cat /run/teste/so_pin)"
softhsm2-util --init-token --free --label autospdf-teste --pin "$PIN" --so-pin "$SO" > /dev/null
softhsm2-util --import /run/teste/chave.pem --token autospdf-teste --label titular --id 01 --pin "$PIN" > /dev/null
pkcs11-tool --module {LIB} --token-label autospdf-teste --login --pin "$PIN" --write-object /run/teste/titular.der --type cert --id 01 --label titular > /dev/null
pkcs11-tool --module {LIB} --token-label autospdf-teste --login --pin "$PIN" --write-object /run/teste/ac.der --type cert --id 02 --label ac > /dev/null
unset PIN SO
echo "token de teste pronto" >&2
exec autospdf assinador --porta 8095
"""


def _docker(*args: str, entrada: bytes | None = None, verificar: bool = True, timeout: int = 900) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], input=entrada, capture_output=True, check=verificar, timeout=timeout)


def _certificado(cn: str, chave, emissor_nome: x509.Name | None = None, chave_emissor=None, ac: bool = False) -> x509.Certificate:
    agora = dt.datetime.now(dt.timezone.utc)
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn), x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Teste AutosPDF")])
    return (x509.CertificateBuilder().subject_name(nome).issuer_name(emissor_nome or nome).public_key(chave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(agora - dt.timedelta(days=1))
            .not_valid_after(agora + dt.timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=ac, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=not ac, content_commitment=not ac, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=ac, crl_sign=ac,
                                         encipher_only=False, decipher_only=False), critical=True)
            .sign(chave_emissor or chave, hashes.SHA256()))


def _gravar(caminho: Path, dados: bytes) -> None:
    caminho.write_bytes(dados)
    os.chmod(caminho, 0o644)   # o contêiner roda como 10001: precisa ler (a pasta de cima fica fora do git)


def subir() -> int:
    descer(silencioso=True)
    (DIR / "contexto").mkdir(parents=True, exist_ok=True)
    (DIR / "montado").mkdir(parents=True, exist_ok=True)
    (DIR / "contexto" / "Dockerfile").write_text(DOCKERFILE, encoding="utf-8", newline="\n")
    (DIR / "contexto" / "iniciar.sh").write_text(INICIAR, encoding="utf-8", newline="\n")
    print(f"construindo {IMAGEM} a partir de {IMAGEM_BASE}…", flush=True)
    r = _docker("build", "-t", IMAGEM, str(DIR / "contexto"), verificar=False)
    if r.returncode != 0:
        print(r.stderr.decode(errors="replace")[-3000:], file=sys.stderr)
        return 1

    chave_ac = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ac = _certificado("AC Teste AutosPDF", chave_ac, ac=True)
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    titular = _certificado("Titular Token Teste", chave, emissor_nome=ac.subject, chave_emissor=chave_ac)
    m = DIR / "montado"
    _gravar(m / "chave.pem", chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                 serialization.NoEncryption()))
    _gravar(m / "titular.der", titular.public_bytes(serialization.Encoding.DER))
    _gravar(m / "ac.der", ac.public_bytes(serialization.Encoding.DER))
    _gravar(m / "so_pin", secrets.token_hex(8).encode())
    pin = secrets.token_hex(6)
    segredo = secrets.token_urlsafe(36)
    _gravar(DIR / "token_pin", pin.encode())
    _gravar(DIR / "assinador_token", segredo.encode())

    r = _docker("run", "-d", "--name", NOME, "--read-only", "--tmpfs", "/tmp:size=32m,mode=1777",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--memory", "256m", "--pids-limit", "64",
                "-p", f"127.0.0.1:{PORTA}:8095",
                "-v", f"{m.as_posix()}:/run/teste:ro",
                "-v", f"{(DIR / 'token_pin').as_posix()}:/run/secrets/token_pin:ro",
                "-v", f"{(DIR / 'assinador_token').as_posix()}:/run/secrets/assinador_token:ro",
                "-e", f"AUTOSPDF_TOKEN_BIBLIOTECA={LIB}", "-e", "SOFTHSM2_CONF=/tmp/softhsm2.conf",
                "-e", "AUTOSPDF_TOKEN_ESTADO=/tmp/estado", IMAGEM, verificar=False)
    if r.returncode != 0:
        print(r.stderr.decode(errors="replace")[-2000:], file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{PORTA}"
    estado = None
    for _ in range(60):
        try:
            estado = httpx.get(url + "/estado", headers={"X-Assinador-Token": segredo}, timeout=5).json()
            if estado.get("estado") == "pronto":
                break
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(1)
    if not estado or estado.get("estado") != "pronto":
        logs = _docker("logs", "--tail", "40", NOME, verificar=False)
        print("o assinador de teste não ficou pronto:", (estado or {}).get("estado"), file=sys.stderr)
        print(logs.stdout.decode(errors="replace")[-2000:], logs.stderr.decode(errors="replace")[-2000:], file=sys.stderr)
        return 1
    (DIR / "ambiente.json").write_text(json.dumps({
        "url": url, "segredo_arquivo": str(DIR / "assinador_token"), "pin_arquivo": str(DIR / "token_pin"),
        "titular_der": str(m / "titular.der"), "ac_der": str(m / "ac.der"), "contêiner": NOME,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"assinador de teste pronto em {url} com {len(estado['certificados'])} certificado(s) no token SoftHSM")
    return 0


def descer(silencioso: bool = False) -> int:
    _docker("rm", "-f", NOME, verificar=False)
    if DIR.exists():
        shutil.rmtree(DIR)
    if not silencioso:
        print(f"contêiner {NOME} removido e {DIR} apagado")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("acao", choices=["subir", "descer"])
    a = ap.parse_args()
    return subir() if a.acao == "subir" else descer()


if __name__ == "__main__":
    sys.exit(main())
