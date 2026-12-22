#!/usr/bin/env python3
"""Confere que endereço a plataforma enxerga quando o Caddy do AutosPDF fica atrás de outro proxy (ADR 76).

O bloqueio por senhas erradas é por endereço. Se a plataforma vir o endereço do proxy de fora, uma pessoa trava o login de
todas; se ela aceitar o que o navegador declara, qualquer um escolhe o próprio endereço e escapa do bloqueio.

Usa o implantacao/Caddyfile de verdade e o mesmo uvicorn da plataforma, com as opções dela, em contêineres descartáveis numa
rede interna sem saída e sem porta publicada. Não toca na instalação em uso. Requer o Docker e as imagens já compiladas.

  python scripts/ensaio_proxy_externo.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
NOME = f"autospdf-ensaio-proxy-{os.getpid()}"
PLATAFORMA = os.environ.get("AUTOSPDF_IMAGEM_PLATAFORMA", "autospdf/plataforma:0.1.0")
CADDY = os.environ.get("AUTOSPDF_IMAGEM_CADDY") or re.search(
    r"AUTOSPDF_IMAGEM_CADDY:-([^}]+)\}", (RAIZ / "compose.yaml").read_text(encoding="utf-8")).group(1)

ECO = """
import uvicorn
async def app(scope, receive, send):
    if scope["type"] != "http": return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": scope["client"][0].encode()})
uvicorn.run(app, host="0.0.0.0", port=8000, access_log=False, proxy_headers=True, forwarded_allow_ips="*")
"""
CLIENTE = """
import socket, sys, time, httpx
cab = {"Host": "localhost"}
if len(sys.argv) > 1: cab["X-Forwarded-For"] = sys.argv[1]
c = httpx.Client(verify=False)   # certificado descartável do ensaio
for _ in range(40):
    try:
        r = c.get("https://proxy/", headers=cab, extensions={"sni_hostname": "localhost"})
        if r.status_code == 200: break
    except httpx.HTTPError: pass
    time.sleep(0.5)
print(socket.gethostbyname(socket.gethostname()), r.text)
"""
CASOS = [   # AUTOSPDF_PROXY_EXTERNO, X-Forwarded-For recebido, endereço esperado (None = o de quem conectou)
    ("", None, None),
    ("", "198.51.100.66", None),
    ("private_ranges", "203.0.113.9", "203.0.113.9"),
    ("private_ranges", "198.51.100.66, 203.0.113.9", "203.0.113.9"),
    ("private_ranges", None, None),
]


def docker(*args: str, falhar: bool = True) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
                       env={**os.environ, "MSYS_NO_PATHCONV": "1"})
    if falhar and r.returncode:
        raise SystemExit(f"docker {args[0]} falhou: {r.stderr.strip()[-600:]}")
    return r.stdout.strip()


def main() -> int:
    falhas = 0
    docker("network", "create", "--internal", NOME)
    try:
        docker("run", "-d", "--name", f"{NOME}-eco", "--network", NOME, "--network-alias", "plataforma", "--entrypoint", "python",
               PLATAFORMA, "-c", ECO)
        for externo in dict.fromkeys(c[0] for c in CASOS):
            docker("run", "-d", "--name", f"{NOME}-caddy", "--network", NOME, "--network-alias", "proxy", "--cap-drop", "ALL",
                   "--cap-add", "NET_BIND_SERVICE", "-e", "AUTOSPDF_DOMINIO=localhost", "-e", "AUTOSPDF_TLS=internal",
                   "-e", f"AUTOSPDF_PROXY_EXTERNO={externo}",
                   "-v", f"{RAIZ / 'implantacao' / 'Caddyfile'}:/etc/caddy/Caddyfile:ro", CADDY)
            time.sleep(1)
            for _, recebido, esperado in (c for c in CASOS if c[0] == externo):
                saida = docker("run", "--rm", "--network", NOME, "--entrypoint", "python", PLATAFORMA, "-c", CLIENTE,
                               *([recebido] if recebido else []))
                conectou, visto = saida.split()
                ok = visto == (esperado or conectou)
                falhas += not ok
                print("OK   " if ok else "FALHA", f"AUTOSPDF_PROXY_EXTERNO={externo or '(vazio)'}; recebido: {recebido or '(nada)'};"
                      f" a plataforma viu {'o endereço de quem conectou' if visto == conectou else visto}", flush=True)
            docker("rm", "-f", f"{NOME}-caddy")
    finally:
        docker("rm", "-f", f"{NOME}-caddy", f"{NOME}-eco", falhar=False)
        docker("network", "rm", NOME, falhar=False)
    print(f"{len(CASOS) - falhas}/{len(CASOS)} OK")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
