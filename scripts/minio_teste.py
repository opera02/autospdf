#!/usr/bin/env python3
"""MinIO de teste, novo e isolado, para validar o armazenamento S3 (ARM-04, ADR 59) contra um serviço real.

  python scripts/minio_teste.py subir         # cria o contêiner, os baldes, a conta da plataforma e a política
  python scripts/minio_teste.py conectar      # liga o contêiner à rede interna da pilha Docker e gera o compose.s3.yaml
  python scripts/minio_teste.py desconectar   # tira o contêiner da rede da pilha
  python scripts/minio_teste.py descer        # remove o contêiner e os arquivos gerados

O MinIO parou de publicar imagens oficiais (o repositório foi arquivado), então o teste usa a compilação da fonte feita
pela Chainguard, fixada pelo digest. É só ferramenta de teste (AGPL-3.0, não distribuída com o AutosPDF).

Cria só o contêiner "autospdf-teste-minio" (dados em tmpfs, sem volume), publicado apenas em 127.0.0.1:19000, com TLS
por uma CA gerada aqui. Baldes "autospdf-teste" e "autospdf-outro". A plataforma usa a conta "autospdf-plataforma", com
a política mínima documentada em docs/instalacao.md: ler, gravar e apagar só sob autospdf/ do primeiro balde e listar
esse balde (exigido para o HEAD no balde e para distinguir objeto ausente de acesso negado). A conta raiz só prepara o
ambiente. Segredos, chave e certificados ficam em build/dev/minio-teste/ (fora do git) e não são impressos. Os testes
que usam a instância (plataforma/testes/test_z_minio_real.py e a suíte com AUTOSPDF_TESTE_S3=1) são pulados sem ela.
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import ipaddress
import json
import os
import secrets
import ssl
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "plataforma"))
from autospdf.adaptadores.s3 import ClienteS3, ConfigS3  # noqa: E402

DIR = RAIZ / "build" / "dev" / "minio-teste"
NOME = "autospdf-teste-minio"
IMAGEM = os.environ.get("AUTOSPDF_TESTE_IMAGEM_MINIO",
                        "cgr.dev/chainguard/minio@sha256:c20251e189233dc49ed79646784d8ffa01ce5571f9a77754d2a53af0447ab904")
IMAGEM_MC = os.environ.get("AUTOSPDF_TESTE_IMAGEM_MC",
                           "cgr.dev/chainguard/minio-client@sha256:42e12600bb3c827e81f6d65edd19d1f627f781963c614061b8b00d4453b02a86")
PORTA = int(os.environ.get("AUTOSPDF_TESTE_MINIO_PORTA", "19000"))
BALDE, OUTRO = "autospdf-teste", "autospdf-outro"
CONTA = "autospdf-plataforma"
CONTA_B = "autospdf-regiao-b"   # residência por organização (ADR 63): outro balde, outra conta, outra política
PREFIXO = "autospdf/"
REDE_PILHA = os.environ.get("AUTOSPDF_TESTE_REDE_PILHA", "autospdf_interna")
UID = 65532   # usuário sem privilégios da imagem


def politica(balde: str = BALDE, prefixo: str = PREFIXO) -> dict:
    """A política mínima da conta da plataforma (a mesma de docs/instalacao.md)."""
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": [f"arn:aws:s3:::{balde}"]},
        {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], "Resource": [f"arn:aws:s3:::{balde}/{prefixo}*"]},
    ]}


def docker(*args: str, tempo: int = 600, verificar: bool = True, entrada: bytes | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(["docker", *args], capture_output=True, input=entrada, timeout=tempo, env={**os.environ, "MSYS_NO_PATHCONV": "1"})
    if verificar and r.returncode != 0:
        raise SystemExit(f"docker {args[0]} falhou: {r.stderr.decode('utf-8', 'replace').strip()[-400:]}")
    return r


def _certificado(nome: str, chave, emissor_nome=None, emissor_chave=None, *, ca: bool = False, san: list | None = None):
    agora = dt.datetime.now(dt.timezone.utc)
    sujeito = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nome)])
    b = (x509.CertificateBuilder().subject_name(sujeito).issuer_name(emissor_nome or sujeito).public_key(chave.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(agora - dt.timedelta(minutes=5))
         .not_valid_after(agora + dt.timedelta(days=30)).add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if ca:
        b = b.add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                                          key_encipherment=False, data_encipherment=False, key_agreement=False,
                                          encipher_only=False, decipher_only=False), critical=True)
    if san:
        b = b.add_extension(x509.SubjectAlternativeName(san), critical=False)
        b = b.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    return b.sign(emissor_chave or chave, hashes.SHA256())


def _pem(obj) -> bytes:
    if isinstance(obj, x509.Certificate):
        return obj.public_bytes(serialization.Encoding.PEM)
    return obj.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _tar(arquivos: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        pastas = sorted({p for n in arquivos for p in [n.rsplit("/", i)[0] for i in range(1, n.count("/") + 1)]}, key=len)
        for pasta in pastas:
            info = tarfile.TarInfo(pasta)
            info.type, info.mode, info.uid, info.gid = tarfile.DIRTYPE, 0o755, UID, UID
            t.addfile(info)
        for nome, dados in arquivos.items():
            info = tarfile.TarInfo(nome)
            info.size, info.mode, info.uid, info.gid = len(dados), 0o600 if nome.endswith(".key") else 0o644, UID, UID
            t.addfile(info, io.BytesIO(dados))
    return buf.getvalue()


def _mc(*args: str, entrada: bytes | None = None, raiz: dict) -> None:
    """Cliente de administração do MinIO dentro da rede do próprio contêiner. As credenciais vão por arquivo de ambiente
    (não aparecem na linha de comando); --insecure só porque o mc fala com o servidor pelo loopback do contêiner."""
    env = DIR / "mc.env"
    env.write_text(f"MC_HOST_teste=https://{raiz['chave']}:{raiz['segredo']}@localhost:9000\n", encoding="utf-8")
    try:
        docker("run", "--rm", "-i", "--network", f"container:{NOME}", "--env-file", str(env), IMAGEM_MC, "--insecure", *args,
               entrada=entrada)
    finally:
        env.unlink(missing_ok=True)


def _ambiente() -> dict:
    return json.loads((DIR / "ambiente.json").read_text(encoding="utf-8"))


def subir() -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    if docker("ps", "-q", "-f", f"name=^{NOME}$").stdout.strip() and (DIR / "ambiente.json").exists():
        print("instância já no ar:", _ambiente()["endpoint"])
        return
    descer(silencioso=True)
    DIR.mkdir(parents=True, exist_ok=True)

    ca_chave = ec.generate_private_key(ec.SECP256R1())
    ca = _certificado("AutosPDF CA de teste do MinIO", ca_chave, ca=True)
    srv_chave = ec.generate_private_key(ec.SECP256R1())
    srv = _certificado("localhost", srv_chave, ca.subject, ca_chave,
                       san=[x509.DNSName("localhost"), x509.DNSName(NOME), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    (DIR / "ca.crt").write_bytes(_pem(ca))
    raiz = {"chave": "raiz-" + secrets.token_hex(4), "segredo": secrets.token_urlsafe(24)}
    conta = {"chave": CONTA, "segredo": secrets.token_urlsafe(24)}
    conta_b = {"chave": CONTA_B, "segredo": secrets.token_urlsafe(24)}
    (DIR / "raiz_segredo.txt").write_text(raiz["segredo"], encoding="utf-8")
    (DIR / "plataforma_segredo.txt").write_text(conta["segredo"], encoding="utf-8")
    (DIR / "regiao_b_segredo.txt").write_text(conta_b["segredo"], encoding="utf-8")
    env = DIR / "minio.env"
    env.write_text(f"MINIO_ROOT_USER={raiz['chave']}\nMINIO_ROOT_PASSWORD={raiz['segredo']}\nMINIO_BROWSER=off\n", encoding="utf-8")
    try:
        docker("create", "--name", NOME, "-p", f"127.0.0.1:{PORTA}:9000", "--env-file", str(env), "--memory", "1g",
               "--pids-limit", "256", "--mount", "type=tmpfs,destination=/data,tmpfs-mode=1777,tmpfs-size=536870912",
               IMAGEM, "server", "/data", "--address", ":9000", "--certs-dir", "/certs")
    finally:
        env.unlink(missing_ok=True)
    docker("cp", "-", f"{NOME}:/", entrada=_tar({"certs/public.crt": _pem(srv), "certs/private.key": _pem(srv_chave),
                                                  "certs/CAs/ca.crt": _pem(ca)}))
    docker("start", NOME)

    contexto = ssl.create_default_context(cafile=str(DIR / "ca.crt"))
    endpoint = f"https://127.0.0.1:{PORTA}"
    for _ in range(60):
        try:
            if httpx.get(f"{endpoint}/minio/health/live", verify=contexto, timeout=3).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)
    else:
        log = docker("logs", "--tail", "20", NOME, verificar=False).stdout.decode("utf-8", "replace")
        raise SystemExit("o MinIO não respondeu em 60 s:\n" + log)

    admin = ClienteS3(ConfigS3(endpoint=endpoint, balde=BALDE, chave_acesso=raiz["chave"], segredo=raiz["segredo"],
                               enderecos_privados=True, ca=str(DIR / "ca.crt")))
    admin.criar_balde()
    ClienteS3(ConfigS3(endpoint=endpoint, balde=OUTRO, chave_acesso=raiz["chave"], segredo=raiz["segredo"],
                       enderecos_privados=True, ca=str(DIR / "ca.crt"))).criar_balde()
    _mc("admin", "user", "add", "teste", conta["chave"], conta["segredo"], raiz=raiz)
    _mc("admin", "policy", "create", "teste", CONTA, "/dev/stdin", entrada=json.dumps(politica()).encode(), raiz=raiz)
    _mc("admin", "policy", "attach", "teste", CONTA, "--user", conta["chave"], raiz=raiz)
    _mc("admin", "user", "add", "teste", conta_b["chave"], conta_b["segredo"], raiz=raiz)
    _mc("admin", "policy", "create", "teste", CONTA_B, "/dev/stdin", entrada=json.dumps(politica(OUTRO)).encode(), raiz=raiz)
    _mc("admin", "policy", "attach", "teste", CONTA_B, "--user", conta_b["chave"], raiz=raiz)

    versao = docker("exec", NOME, "minio", "--version", verificar=False).stdout.decode("utf-8", "replace").split("\n")[0]
    ambiente = {
        "imagem": IMAGEM, "versao": versao.strip(), "endpoint": endpoint, "endpoint_docker": f"https://{NOME}:9000",
        "regiao": "us-east-1", "balde": BALDE, "outro_balde": OUTRO, "prefixo_permitido": PREFIXO, "ca": str(DIR / "ca.crt"),
        "raiz": {"chave": raiz["chave"], "segredo_arquivo": str(DIR / "raiz_segredo.txt")},
        "plataforma": {"chave": conta["chave"], "segredo_arquivo": str(DIR / "plataforma_segredo.txt")},
        "regiao_b": {"chave": conta_b["chave"], "segredo_arquivo": str(DIR / "regiao_b_segredo.txt"), "balde": OUTRO},
        "politica": politica(),
    }
    (DIR / "ambiente.json").write_text(json.dumps(ambiente, indent=2), encoding="utf-8")
    print(f"MinIO no ar: {endpoint} ({ambiente['versao']}), baldes {BALDE} e {OUTRO}, conta {CONTA} com a política mínima; "
          f"CA em {DIR / 'ca.crt'}")


def conectar() -> None:
    """Liga o MinIO de teste à rede interna da pilha (sem saída para a internet) e gera um compose de sobreposição que
    põe a plataforma e o trabalhador no S3 com a conta de política mínima."""
    amb = _ambiente()
    r = docker("network", "connect", "--alias", NOME, REDE_PILHA, NOME, verificar=False)
    if r.returncode != 0 and b"already exists" not in r.stderr:
        raise SystemExit(f"não foi possível ligar à rede {REDE_PILHA}: {r.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    seg, ca = Path(amb["plataforma"]["segredo_arquivo"]).as_posix(), Path(amb["ca"]).as_posix()
    # ${...:-s3}: AUTOSPDF_ARMAZENAMENTO=local no ambiente permite ensaiar a passagem em duas fases (docs/instalacao.md, 4.10)
    variaveis = {"AUTOSPDF_ARMAZENAMENTO": "${AUTOSPDF_ARMAZENAMENTO:-s3}", "AUTOSPDF_S3_ENDPOINT": amb["endpoint_docker"], "AUTOSPDF_S3_BALDE": amb["balde"],
                 "AUTOSPDF_S3_REGIAO": amb["regiao"], "AUTOSPDF_S3_CHAVE_ACESSO": amb["plataforma"]["chave"],
                 "AUTOSPDF_S3_PREFIXO": amb["prefixo_permitido"], "AUTOSPDF_S3_ENDERECOS_PRIVADOS": "true"}
    linhas = ["# Gerado por scripts/minio_teste.py conectar: pilha Docker com os objetos no MinIO de teste.", "services:"]
    for servico in ("plataforma", "trabalhador"):
        linhas.append(f"  {servico}:")
        linhas.append("    environment:")
        linhas += [f'      {k}: "{v}"' for k, v in variaveis.items()]
    linhas += ["secrets:", f'  s3_segredo: {{ file: "{seg}" }}', f'  s3_ca: {{ file: "{ca}" }}']
    (DIR / "compose.s3.yaml").write_text("\n".join(linhas) + "\n", encoding="utf-8")
    print(f"MinIO ligado à rede {REDE_PILHA} como {NOME}; sobreposição em {DIR / 'compose.s3.yaml'}")


def desconectar() -> None:
    docker("network", "disconnect", REDE_PILHA, NOME, verificar=False)
    (DIR / "compose.s3.yaml").unlink(missing_ok=True)
    print("MinIO desligado da rede da pilha")


def descer(silencioso: bool = False) -> None:
    docker("rm", "-f", "-v", NOME, verificar=False)
    for nome in ("ambiente.json", "raiz_segredo.txt", "plataforma_segredo.txt", "regiao_b_segredo.txt", "ca.crt", "compose.s3.yaml",
                 "minio.env", "mc.env"):
        (DIR / nome).unlink(missing_ok=True)
    if not silencioso:
        print("instância de teste removida")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("acao", choices=("subir", "conectar", "desconectar", "descer"))
    {"subir": subir, "conectar": conectar, "desconectar": desconectar, "descer": descer}[ap.parse_args().acao]()
    sys.exit(0)
