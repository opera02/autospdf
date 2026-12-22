#!/usr/bin/env python3
"""Confere, nos contêineres em execução, o isolamento prometido no compose.yaml e a permanência dos dados.

Roda na máquina do Docker, na pasta do projeto (usa "docker compose exec"). Cria uma conta de teste e um PDF sintético.
Com --recriar, recria todos os contêineres e confere que conta, arquivo e trilha de auditoria continuam lá (há alguns
segundos de indisponibilidade: use em homologação). Requer: httpx, pypdf.

  python scripts/verificar_isolamento.py --url https://localhost:8443 --ca build/caddy-raiz.crt \\
      --admin-email admin@exemplo.local --admin-senha-arquivo segredos/admin_senha.txt --recriar

Relatório: relatorios/testes/verificacao-isolamento-<data>.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts"))
sys.path.insert(0, str(RAIZ / "plataforma"))
from autospdf import sinteticos  # noqa: E402
from verificar_implantacao import Sessao, etapa, etapas  # noqa: E402

SERVICOS = ("proxy", "plataforma", "trabalhador", "verificador", "banco", "nucleo")


def docker(*args: str, tempo: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], cwd=RAIZ, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=tempo, env={**os.environ, "MSYS_NO_PATHCONV": "1"})


def no(servico: str, comando: str) -> tuple[int, str]:
    r = docker("compose", "exec", "-T", servico, "sh", "-c", comando, tempo=60)
    return r.returncode, (r.stdout + r.stderr).strip()


def alcanca(servico: str, destino: str, porta: int) -> bool:
    """Abre (e fecha) uma conexão TCP a partir do contêiner; não envia nada."""
    if servico == "nucleo":  # imagem Java, com bash e sem Python
        cod, _ = no(servico, f"timeout 5 bash -c 'exec 3<>/dev/tcp/{destino}/{porta}'")
    else:
        cod, _ = no(servico, f"python -c \"import socket; socket.create_connection(('{destino}', {porta}), 5)\"")
    return cod == 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--ca")
    ap.add_argument("--admin-email", required=True)
    ap.add_argument("--admin-senha-arquivo", required=True, type=Path)
    ap.add_argument("--recriar", action="store_true", help="recria os contêineres e confere a permanência dos dados")
    a = ap.parse_args()
    verify = a.ca or True
    try:
        infos = {}
        for s in SERVICOS:
            cid = docker("compose", "ps", "-q", s).stdout.strip()
            infos[s] = json.loads(docker("inspect", cid).stdout)[0]
        publicadas = {s: sorted(p for p, v in (i["NetworkSettings"]["Ports"] or {}).items() if v) for s, i in infos.items()}
        etapa("só o proxy publica portas", all(not p for s, p in publicadas.items() if s != "proxy"), proxy=publicadas["proxy"])
        proprios = ("plataforma", "trabalhador", "verificador", "nucleo")
        etapa("serviços próprios sem root, raiz só leitura, sem capacidades nem novos privilégios", all(
            infos[s]["Config"]["User"].split(":")[0] not in ("", "0", "root") and infos[s]["HostConfig"]["ReadonlyRootfs"]
            and infos[s]["HostConfig"]["CapDrop"] == ["ALL"] and not infos[s]["HostConfig"]["CapAdd"]
            and any("no-new-privileges" in o for o in infos[s]["HostConfig"]["SecurityOpt"] or []) for s in proprios))
        etapa("todos com limite de memória e de processos", all(
            i["HostConfig"]["Memory"] > 0 and (i["HostConfig"]["PidsLimit"] or 0) > 0 for i in infos.values()),
            sem_limite=[s for s, i in infos.items() if not (i["HostConfig"]["Memory"] > 0 and (i["HostConfig"]["PidsLimit"] or 0) > 0)])

        le, _ = no("trabalhador", "test -r /chaves/chaves.json")
        cria, _ = no("trabalhador", "touch /chaves/.teste")
        altera, _ = no("trabalhador", "python -c \"open('/chaves/chaves.json', 'r+b')\"")
        etapa("trabalhador lê o chaveiro, mas não cria nem altera nada nele", le == 0 and cria != 0 and altera != 0)
        _, dados = no("plataforma", "find /dados -name '*chave*' | head -3")
        etapa("chaveiro fora do volume de dados", dados == "", achados=dados)
        expostos = {}
        for s in ("nucleo", "verificador"):  # a imagem da plataforma traz as pastas vazias; o que importa é o que está montado nelas
            montagens = [m["Destination"] for m in infos[s]["Mounts"] if m["Destination"] != "/run/secrets/verificador_token"]
            arquivos = no(s, "find /dados /chaves /backups -type f 2>/dev/null | head -3")[1].splitlines()
            if montagens or arquivos:
                expostos[s] = montagens + arquivos
        etapa("núcleo e verificador sem arquivos de usuários, chaves nem senha do banco", not expostos, achados=expostos)

        internet = [s for s in ("nucleo", "verificador", "trabalhador") if alcanca(s, "1.1.1.1", 443)]
        etapa("núcleo, verificador e trabalhador sem saída para a internet", not internet, com_saida=internet)
        etapa("controle: o teste de conexão funciona (trabalhador alcança banco e núcleo)",
              alcanca("trabalhador", "banco", 5432) and alcanca("trabalhador", "nucleo", 8080))
        banco = [s for s in ("nucleo", "verificador") if alcanca(s, "banco", 5432)]
        etapa("núcleo e verificador não alcançam o banco", not banco, alcancam=banco)

        senha_adm = a.admin_senha_arquivo.read_text(encoding="utf-8").strip()
        adm = Sessao(a.url, verify, a.admin_email, senha_adm)
        email = f"eva-{secrets.token_hex(3)}@verificacao.local"
        r = adm.c.post("/api/v1/usuarios", json={"nome": "Eva (isolamento)", "email": email}).json()
        eva = Sessao(a.url, verify, email, r["senha_inicial"])
        saida = docker("compose", "exec", "-T", "plataforma", "autospdf", "redefinir-senha", "--email", email)
        achada = [x for x in re.findall(r"\S{12,}", saida.stdout) if "@" not in x]
        caiu = eva.c.get("/api/v1/eu").status_code == 401
        entrou = None
        for s in achada:  # a senha provisória é impressa uma única vez; nunca vai para o relatório
            try:
                entrou = Sessao(a.url, verify, email, s)
                break
            except httpx.HTTPStatusError:
                continue
        etapa("senha redefinida pela linha de comando do contêiner", saida.returncode == 0 and caiu and bool(entrou and entrou.troca_exigida))

        if a.recriar and entrou:
            pdf = sinteticos.anexo()
            vid = entrou.enviar("Permanência.pdf", pdf)["versao_atual"]["id"]
            antes = {s: i["Id"] for s, i in infos.items()}
            r = docker("compose", "up", "-d", "--force-recreate", "--wait", tempo=600)
            depois = {s: docker("compose", "ps", "-q", s).stdout.strip() for s in SERVICOS}
            etapa("contêineres recriados e saudáveis", r.returncode == 0 and all(depois[s] and depois[s] != antes[s] for s in SERVICOS))
            for _ in range(30):
                try:
                    if httpx.get(a.url + "/pronto", verify=verify, timeout=10).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(2)
            lido = entrou.c.get(f"/api/v1/versoes/{vid}/conteudo")
            etapa("arquivo e sessão continuam após recriar os contêineres", lido.status_code == 200
                  and hashlib.sha256(lido.content).digest() == hashlib.sha256(pdf).digest(), status=lido.status_code)
            aud = docker("compose", "exec", "-T", "plataforma", "autospdf", "verificar-auditoria")
            etapa("cadeia de auditoria íntegra após recriar", aud.returncode == 0)
    except Exception as e:  # noqa: BLE001
        etapa("execução sem exceção", False, erro=f"{type(e).__name__}: {e}")

    rel = RAIZ / "relatorios" / "testes"
    rel.mkdir(parents=True, exist_ok=True)
    quando = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    resultado = "ok" if etapas and all(x["ok"] for x in etapas) else "falha"
    (rel / f"verificacao-isolamento-{quando}.json").write_text(json.dumps(
        {"quando": quando, "url": a.url, "etapas": etapas, "resultado": resultado}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("resultado:", resultado)
    sys.exit(0 if resultado == "ok" else 1)


if __name__ == "__main__":
    main()
