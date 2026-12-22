#!/usr/bin/env python3
"""Ensaio de vários servidores em conjunto no Docker (CLU-02, ADR 60), numa máquina só.

  python scripts/ensaio_conjunto.py subir       # MinIO de teste, servidor 1 (banco + proxy) e servidor 2
  python scripts/ensaio_conjunto.py verificar   # conferências, distribuição, queda de servidor e rotação de chave
  python scripts/ensaio_conjunto.py descer      # remove os dois servidores (com volumes) e o MinIO

Cada servidor é um projeto Compose próprio, com volumes novos e vazios: "autospdf-c1" (compose.servidores.yaml, banco
publicado em 127.0.0.1:55432 e proxy em https://localhost:9443) e "autospdf-c2" (compose.servidor-adicional.yaml,
plataforma publicada em 127.0.0.1:58443). O servidor 2 só alcança o 1 pelas portas publicadas (host.docker.internal),
como entre duas máquinas: banco por TLS com conferência do nome, plataforma por TLS mútuo. Os objetos ficam no MinIO
de teste (scripts/minio_teste.py). A pilha "autospdf" de desenvolvimento não é tocada.

Relatório: relatorios/testes/verificacao-conjunto-<data>.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

RAIZ = Path(__file__).resolve().parents[1]
DIR = RAIZ / "build" / "conjunto"
TLS = DIR / "tls"
CHAVES_C2 = DIR / "chaves-c2"
CA_PROXY = DIR / "caddy-raiz.crt"
MINIO_S3 = RAIZ / "build" / "dev" / "minio-teste" / "compose.s3.yaml"
URL = "https://localhost:9443"
ADMIN = "admin@exemplo.local"
SENHA_ADMIN = RAIZ / "segredos" / "admin_senha.txt"
PY = sys.executable

C1 = {"AUTOSPDF_PROJETO": "autospdf-c1", "AUTOSPDF_PORTA_HTTPS": "9443", "AUTOSPDF_SERVIDOR_NOME": "servidor-1",
      "AUTOSPDF_BANCO_PUBLICAR": "127.0.0.1:55432", "AUTOSPDF_PLATAFORMAS_ADICIONAIS": "host.docker.internal:58443",
      "AUTOSPDF_TLS_NOME": "plataforma-1"}
C2 = {"AUTOSPDF_PROJETO": "autospdf-c2", "AUTOSPDF_SERVIDOR_NOME": "servidor-2", "AUTOSPDF_DB_HOST_PRINCIPAL": "host.docker.internal",
      "AUTOSPDF_DB_PORTA_PRINCIPAL": "55432", "AUTOSPDF_PLATAFORMA_PUBLICAR": "127.0.0.1:58443", "AUTOSPDF_TLS_NOME": "plataforma-2"}
ARQ_C1 = ["compose.yaml", "compose.servidores.yaml"]
ARQ_C2 = ["compose.yaml", "compose.servidor-adicional.yaml"]


def _env(extra: dict) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOSPDF_") and k != "COMPOSE_FILE"}
    env.update(AUTOSPDF_DIR_TLS=str(TLS), AUTOSPDF_ARMAZENAMENTO="s3", **extra)
    if extra["AUTOSPDF_PROJETO"] == C2["AUTOSPDF_PROJETO"]:
        env["AUTOSPDF_VOLUME_CHAVES"] = str(CHAVES_C2)     # cópia do chaveiro do servidor 1, como o administrador faria
    return env


def compose(proj: dict, arquivos: list[str], *args: str, s3: bool = True, verificar: bool = True, tempo: int = 900):
    cmd = ["docker", "compose"]
    for a in arquivos + ([str(MINIO_S3)] if s3 else []):
        cmd += ["-f", a]
    r = subprocess.run(cmd + list(args), cwd=RAIZ, env=_env(proj), capture_output=True, timeout=tempo)
    if verificar and r.returncode != 0:
        raise SystemExit(f"falhou: {' '.join(cmd + list(args))}\n{r.stderr.decode('utf-8', 'replace')[-1500:]}")
    return r


def docker(*args: str, verificar: bool = True, tempo: int = 300) -> subprocess.CompletedProcess:
    r = subprocess.run(["docker", *args], capture_output=True, timeout=tempo)
    if verificar and r.returncode != 0:
        raise SystemExit(f"falhou: docker {' '.join(args)}\n{r.stderr.decode('utf-8', 'replace')[-1500:]}")
    return r


def minio(*args: str, rede: str | None = None) -> None:
    env = dict(os.environ)
    if rede:
        env["AUTOSPDF_TESTE_REDE_PILHA"] = rede
    subprocess.run([PY, str(RAIZ / "scripts" / "minio_teste.py"), *args], cwd=RAIZ, env=env, check=True, timeout=900)


def esperar(cond, prazo: float, passo: float = 2.0, rotulo: str = ""):
    fim = time.monotonic() + prazo
    while time.monotonic() < fim:
        try:
            v = cond()
            if v:
                return v
        except Exception:
            pass
        time.sleep(passo)
    raise SystemExit(f"tempo esgotado esperando {rotulo}")


def saudavel(nome: str) -> bool:
    r = docker("inspect", "-f", "{{.State.Health.Status}}", nome, verificar=False)
    return r.stdout.decode().strip() == "healthy"


# ------------------------------------------------------------------ subir
def subir() -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    if not (TLS / "ca.pem").exists():
        subprocess.run([PY, str(RAIZ / "scripts" / "gerar_tls_interno.py"), "--destino", str(TLS), "banco=banco,host.docker.internal",
                        "plataforma-1=plataforma", "plataforma-2=host.docker.internal", "proxy=proxy"], check=True)
    if docker("inspect", "autospdf-teste-minio", verificar=False).returncode != 0:
        minio("subir")
    print("servidor 1: criando os contêineres e as redes")
    compose(C1, ARQ_C1, "create", s3=False)
    minio("conectar", rede="autospdf-c1_interna")
    compose(C1, ARQ_C1, "up", "-d", "--wait", "--wait-timeout", "600")
    print("servidor 1 no ar; copiando o chaveiro para o servidor 2")
    CHAVES_C2.mkdir(parents=True, exist_ok=True)
    docker("cp", "autospdf-c1-plataforma-1:/chaves/chaves.json", str(CHAVES_C2 / "chaves.json"))
    print("servidor 2: criando os contêineres e as redes")
    compose(C2, ARQ_C2, "create", s3=False)
    minio("conectar", rede="autospdf-c2_interna")
    compose(C2, ARQ_C2, "up", "-d", "--wait", "--wait-timeout", "600")
    CA_PROXY.write_bytes(docker("exec", "autospdf-c1-proxy-1", "cat", "/data/caddy/pki/authorities/local/root.crt").stdout)
    print(f"conjunto no ar: {URL} (CA do proxy em {CA_PROXY.relative_to(RAIZ)})")


# ------------------------------------------------------------------ verificar
etapas: list[dict] = []


def etapa(nome: str, ok: bool, **det) -> None:
    etapas.append({"etapa": nome, "ok": bool(ok), **det})
    print("OK   " if ok else "FALHA", nome, det or "")


class Admin:
    def __init__(self) -> None:
        self.c = httpx.Client(base_url=URL, verify=str(CA_PROXY), timeout=120)
        r = self.c.post("/api/v1/sessao", json={"email": ADMIN, "senha": SENHA_ADMIN.read_text(encoding="utf-8").strip()})
        r.raise_for_status()
        self.c.headers["X-CSRF-Token"] = self.c.cookies["autospdf_csrf"]

    def servidores(self) -> dict:
        return self.c.get("/api/v1/admin/servidores").json()


def _resumo(lista: dict) -> list[str]:
    return sorted(f"{n['servidor']}/{n['papel']}/{n['estado']}/{'apto' if not any(p['nivel'] == 'erro' for p in n['problemas']) else 'fora'}"
                  for n in lista["servidores"] if n["estado"] != "encerrado")


def _script(nome: str, *extra: str) -> tuple[bool, str]:
    r = subprocess.run([PY, str(RAIZ / "scripts" / nome), "--url", URL, "--ca", str(CA_PROXY), "--admin-email", ADMIN,
                        "--admin-senha-arquivo", str(SENHA_ADMIN), *extra], cwd=RAIZ, capture_output=True, timeout=1800)
    saida = r.stdout.decode("utf-8", "replace")
    linhas = [ln for ln in saida.splitlines() if ln.startswith(("OK", "FALHA"))]
    falhas = [ln for ln in linhas if ln.startswith("FALHA")]
    return r.returncode == 0 and not falhas, f"{len(linhas) - len(falhas)}/{len(linhas)}" + (f"; {falhas[:3]}" if falhas else "")


def _sql(sql: str) -> str:
    r = docker("exec", "autospdf-c1-banco-1", "psql", "-U", "autospdf", "-d", "autospdf", "-At", "-c", sql)
    return r.stdout.decode("utf-8", "replace").strip()


def verificar() -> int:
    inicio = time.monotonic()
    adm = esperar(Admin, 120, rotulo="login no proxy do servidor 1")
    esperado = ["servidor-1/trabalhador/ativo/apto", "servidor-1/web/ativo/apto", "servidor-2/trabalhador/ativo/apto", "servidor-2/web/ativo/apto"]
    lista = esperar(lambda: (lambda l: l if _resumo(l) == esperado else None)(adm.servidores()), 90, rotulo="os 4 processos aptos")
    etapa("4 processos registrados e aptos (web e fila em cada servidor)", _resumo(lista) == esperado, processos=_resumo(lista))
    prim = {n["primaria"] for n in lista["servidores"] if n["estado"] == "ativo"}
    etapa("mesma chave primária em todos", len(prim) == 1, chaves=sorted(prim))
    dest = {json.dumps(n["armazenamento"], sort_keys=True) for n in lista["servidores"] if n["estado"] == "ativo"}
    etapa("mesmo destino S3 em todos", len(dest) == 1 and '"s3"' in next(iter(dest)), destino=sorted(dest))

    # TLS entre os servidores
    ssl_db = _sql("SELECT count(*) FILTER (WHERE ssl) || '/' || count(*) FROM pg_stat_ssl s JOIN pg_stat_activity a USING (pid) "
                  "WHERE a.datname = 'autospdf' AND a.client_addr IS NOT NULL")
    com, total = (int(x) for x in ssl_db.split("/"))
    etapa("todas as conexões de rede ao banco usam TLS", total > 0 and com == total, conexoes=ssl_db)
    imagem_banco = docker("inspect", "-f", "{{.Image}}", "autospdf-c1-banco-1").stdout.decode().strip()   # já local: nada é baixado
    sem_tls = subprocess.run(["docker", "run", "--rm", "--network", "autospdf-c2_borda", "-e", "PGPASSWORD=x", imagem_banco, "psql",
                              "postgresql://autospdf@host.docker.internal:55432/autospdf?sslmode=disable", "-c", "select 1"],
                             capture_output=True, timeout=120)
    etapa("banco recusa conexão sem TLS", sem_tls.returncode != 0 and b"no encryption" in sem_tls.stderr,
          erro=sem_tls.stderr.decode("utf-8", "replace").strip()[-120:])
    try:
        httpx.get("https://127.0.0.1:58443/saude", verify=str(TLS / "ca.pem"), timeout=10)
        sem_cert = "respondeu"
    except httpx.HTTPError as e:
        sem_cert = type(e).__name__
    etapa("plataforma do servidor 2 recusa quem não tem certificado da autoridade interna", sem_cert != "respondeu", resultado=sem_cert)

    # funções pelo proxy, com os dois servidores atendendo
    ok, res = _script("verificar_implantacao.py")
    etapa("verificação de implantação com os dois servidores", ok, resultado=res)
    ok, res = _script("verificar_funcoes.py")
    etapa("verificação de funções com os dois servidores", ok, resultado=res)
    por_maquina = _sql("SELECT n.servidor || '=' || count(*) FROM trabalhos t JOIN nos n ON n.processo = split_part(t.executor, ':', 1) || ':' "
                       "|| split_part(t.executor, ':', 2) AND n.papel <> 'web' WHERE t.estado = 'concluido' GROUP BY n.servidor ORDER BY 1")
    contagem = dict(x.split("=") for x in por_maquina.splitlines() if "=" in x)
    etapa("a fila foi atendida pelos trabalhadores dos dois servidores", set(contagem) == {"servidor-1", "servidor-2"} and
          all(int(v) > 0 for v in contagem.values()), trabalhos=contagem)

    # queda do servidor 1: o proxy passa tudo para o 2 e a fila continua
    docker("stop", "autospdf-c1-plataforma-1", "autospdf-c1-trabalhador-1", tempo=120)
    time.sleep(12)                                              # health_interval do proxy
    adm = esperar(Admin, 60, rotulo="login com o servidor 1 parado")
    lista = adm.servidores()
    etapa("servidor 1 parado: só os processos do servidor 2 seguem no conjunto",
          _resumo(lista) == ["servidor-2/trabalhador/ativo/apto", "servidor-2/web/ativo/apto"], processos=_resumo(lista))
    ok, res = _script("verificar_implantacao.py")
    etapa("verificação de implantação só com o servidor 2", ok, resultado=res)
    docker("start", "autospdf-c1-plataforma-1", "autospdf-c1-trabalhador-1", tempo=120)
    esperar(lambda: saudavel("autospdf-c1-plataforma-1") and saudavel("autospdf-c1-trabalhador-1"), 180, rotulo="servidor 1 de volta")

    # rotação da chave mestra em duas fases
    antes = docker("exec", "autospdf-c1-plataforma-1", "autospdf", "rotacionar-chave", "--esperar", "40", verificar=False, tempo=120)
    saida = antes.stdout.decode("utf-8", "replace")
    nova = next((ln.split()[2] for ln in saida.splitlines() if ln.startswith("chave nova ")), "")
    etapa("rotação para enquanto o servidor 2 não tem a chave nova", antes.returncode == 3 and "servidor-2" in saida and bool(nova),
          saida=saida.strip().splitlines()[-3:])
    docker("cp", "autospdf-c1-plataforma-1:/chaves/chaves.json", str(CHAVES_C2 / "chaves.json"))
    fim = docker("exec", "autospdf-c1-plataforma-1", "autospdf", "rotacionar-chave", "--ativar", nova, "--esperar", "90", verificar=False, tempo=180)
    etapa("rotação concluída depois que o servidor 2 relê o arquivo", fim.returncode == 0, saida=fim.stdout.decode("utf-8", "replace").strip()[-200:])
    lista = esperar(lambda: (lambda l: l if {n["primaria"] for n in l["servidores"] if n["estado"] == "ativo"} == {nova} else None)(adm.servidores()),
                    90, rotulo="todos adotarem a chave nova")
    etapa("todos os processos gravam com a chave nova", True, processos=_resumo(lista))
    antigas = _sql(f"SELECT count(*) FROM blobs WHERE kek_id <> '{nova}'")
    etapa("nenhuma chave de dados embrulhada com a chave antiga", antigas == "0", restantes=antigas)
    ok, res = _script("verificar_implantacao.py")
    etapa("verificação de implantação depois da rotação", ok, resultado=res)

    quando = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rel = RAIZ / "relatorios" / "testes" / f"verificacao-conjunto-{quando}.json"
    rel.write_text(json.dumps({"quando": quando, "url": URL, "duracao_s": round(time.monotonic() - inicio),
                               "ok": all(e["ok"] for e in etapas), "etapas": etapas}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{sum(e['ok'] for e in etapas)}/{len(etapas)} etapas; relatório {rel.relative_to(RAIZ)}")
    return 0 if all(e["ok"] for e in etapas) else 1


# ------------------------------------------------------------------ descer
def descer() -> None:
    minio("descer")                                    # antes: o MinIO ligado às redes impede o compose de removê-las
    for proj, arq in ((C2, ARQ_C2), (C1, ARQ_C1)):
        if (TLS / "ca.pem").exists():
            compose(proj, arq, "down", "-v", "--remove-orphans", s3=False, verificar=False)
    shutil.rmtree(CHAVES_C2, ignore_errors=True)
    print("conjunto removido (volumes inclusive); certificados de teste ficam em build/conjunto/tls")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("acao", choices=["subir", "verificar", "descer"])
    a = ap.parse_args()
    if a.acao == "subir":
        subir()
    elif a.acao == "verificar":
        sys.exit(verificar())
    else:
        descer()
