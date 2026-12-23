#!/usr/bin/env python3
"""Nextcloud de teste, novo e isolado, para validar a integração (INT-01) contra uma instância real.

  python scripts/nextcloud_teste.py subir     # cria a instância (vazia), a conta de teste e a senha de aplicativo
  python scripts/nextcloud_teste.py descer    # remove contêineres, volume e rede da instância de teste

Cria só recursos com o prefixo "autospdf-teste-nc": a imagem oficial do Nextcloud (SQLite, volume próprio e vazio) e,
na frente dela, um Caddy com certificado da CA interna dele, para que o teste use TLS verificado como em produção.
Publica apenas em 127.0.0.1. A senha do administrador da instância e a senha de aplicativo da conta de teste ficam em
build/dev/nextcloud-teste/ (fora do git) e não são impressas. O teste que usa a instância é
plataforma/testes/test_c_nextcloud_real.py (pulado se a instância não estiver no ar).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx

RAIZ = Path(__file__).resolve().parents[1]
DIR = RAIZ / "build" / "dev" / "nextcloud-teste"
REDE = "autospdf-teste-nc"
NC = "autospdf-teste-nc-nextcloud"
TLS = "autospdf-teste-nc-tls"
VOLUME = "autospdf-teste-nc-dados"
IMAGEM_NC = os.environ.get("AUTOSPDF_TESTE_IMAGEM_NEXTCLOUD", "nextcloud:31-apache")
IMAGEM_CADDY = os.environ.get("AUTOSPDF_TESTE_IMAGEM_CADDY", "caddy:2.10-alpine")
PORTA = int(os.environ.get("AUTOSPDF_TESTE_NC_PORTA", "18443"))
USUARIO = "ana.teste"


def docker(*args: str, tempo: int = 600, verificar: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=tempo,
                       env={**os.environ, "MSYS_NO_PATHCONV": "1", **(env or {})})
    if verificar and r.returncode != 0:
        raise SystemExit(f"docker {args[0]} falhou: {r.stderr.strip()[-400:]}")
    return r


def occ(*args: str, env: dict | None = None) -> str:
    extra = [x for k in (env or {}) for x in ("-e", k)]
    for _ in range(20):   # "instalado" aparece antes de a instalação soltar o banco SQLite
        r = docker("exec", "-u", "www-data", *extra, NC, "php", "occ", *args, env=env, verificar=False)
        if r.returncode == 0:
            return r.stdout
        if "database is locked" not in r.stdout + r.stderr:
            break
        time.sleep(3)
    raise SystemExit(f"o comando {args[0]} do Nextcloud falhou: {(r.stderr or r.stdout).strip()[-400:]}")


def subir() -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    if (DIR / "ambiente.json").exists() and docker("ps", "-q", "-f", f"name=^{NC}$").stdout.strip():
        print("instância já no ar:", json.loads((DIR / "ambiente.json").read_text(encoding="utf-8"))["url"])
        return
    descer(silencioso=True)
    senha_admin = secrets.token_urlsafe(24)
    (DIR / "admin_senha.txt").write_text(senha_admin, encoding="utf-8")
    docker("network", "create", REDE)
    docker("volume", "create", VOLUME)
    docker("run", "-d", "--name", NC, "--network", REDE, "-v", f"{VOLUME}:/var/www/html",
           "-e", "SQLITE_DATABASE=nextcloud", "-e", "NEXTCLOUD_ADMIN_USER=admin", "-e", "NEXTCLOUD_ADMIN_PASSWORD",
           "-e", f"NEXTCLOUD_TRUSTED_DOMAINS=localhost localhost:{PORTA}", "-e", "OVERWRITEPROTOCOL=https",
           "--memory", "1g", "--pids-limit", "256", IMAGEM_NC, env={"NEXTCLOUD_ADMIN_PASSWORD": senha_admin})
    docker("run", "-d", "--name", TLS, "--network", REDE, "-p", f"127.0.0.1:{PORTA}:443", "--memory", "128m", IMAGEM_CADDY,
           "caddy", "reverse-proxy", "--from", "https://localhost", "--to", f"http://{NC}:80", "--internal-certs")

    print("aguardando a instalação do Nextcloud (1 a 3 minutos)…")
    for _ in range(120):
        r = docker("exec", "-u", "www-data", NC, "php", "occ", "status", "--output=json", verificar=False, tempo=60)
        try:
            if r.returncode == 0 and json.loads(r.stdout[r.stdout.index("{"):])["installed"]:
                break
        except (ValueError, KeyError):
            pass
        time.sleep(3)
    else:
        raise SystemExit("o Nextcloud não terminou a instalação")

    senha_usuario = secrets.token_urlsafe(24)
    occ("user:add", "--password-from-env", "--display-name", "Ana Teste", USUARIO, env={"OC_PASS": senha_usuario})
    for _ in range(60):  # a CA interna do Caddy é criada quando ele emite o certificado de localhost
        r = docker("exec", TLS, "cat", "/data/caddy/pki/authorities/local/root.crt", verificar=False)
        if r.returncode == 0 and "BEGIN CERTIFICATE" in r.stdout:
            (DIR / "raiz.crt").write_text(r.stdout, encoding="utf-8")
            break
        time.sleep(1)
    else:
        raise SystemExit("a CA do Caddy não apareceu")
    url = f"https://localhost:{PORTA}"
    ca = str(DIR / "raiz.crt")
    for _ in range(60):
        try:
            if httpx.get(f"{url}/status.php", verify=ca, timeout=10).json().get("installed"):
                break
        except (httpx.HTTPError, ValueError):
            time.sleep(1)
    r = httpx.get(f"{url}/ocs/v2.php/core/getapppassword", auth=(USUARIO, senha_usuario), verify=ca, timeout=30,
                  headers={"OCS-APIRequest": "true", "Accept": "application/json"})
    r.raise_for_status()
    senha_app = r.json()["ocs"]["data"]["apppassword"]
    (DIR / "senha_app.txt").write_text(senha_app, encoding="utf-8")
    versao = httpx.get(f"{url}/status.php", verify=ca, timeout=10).json()["versionstring"]
    (DIR / "ambiente.json").write_text(json.dumps({"url": url, "ca": ca, "usuario": USUARIO, "senha_app_arquivo": str(DIR / "senha_app.txt"),
                                                   "versao": versao, "imagem": IMAGEM_NC}, indent=2), encoding="utf-8")
    print(f"Nextcloud {versao} no ar em {url} (CA em {ca}); conta de teste {USUARIO}")


def descer(silencioso: bool = False) -> None:
    for c in (TLS, NC):
        docker("rm", "-f", "-v", c, verificar=False)
    docker("volume", "rm", VOLUME, verificar=False)
    docker("network", "rm", REDE, verificar=False)
    for nome in ("ambiente.json", "senha_app.txt", "admin_senha.txt", "raiz.crt"):
        (DIR / nome).unlink(missing_ok=True)
    if not silencioso:
        print("instância de teste removida")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("acao", choices=("subir", "descer"))
    {"subir": subir, "descer": descer}[ap.parse_args().acao]()
    sys.exit(0)
