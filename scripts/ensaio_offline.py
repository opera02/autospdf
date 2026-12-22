#!/usr/bin/env python3
"""Ensaio da instalação sem internet (OFF-02, ADR 64): a pilha sobe a partir do pacote numa rede sem saída.

  python scripts/pacote_offline.py criar         # antes: gera build/pacote-offline
  python scripts/ensaio_offline.py               # ensaio completo: sobe, confere e remove tudo
  python scripts/ensaio_offline.py --manter      # deixa a máquina isolada no ar para inspeção
  python scripts/ensaio_offline.py descer        # remove a máquina isolada, o volume dela e a rede

Uma máquina Docker isolada (docker:dind, fixada por digest) roda numa rede do Docker criada com --internal, sem rota
para fora. O pacote entra só para leitura; lá dentro seguem-se os passos do guia (docs/instalacao.md, seção 2, "Instalação sem internet"):
o bootstrap confiável externo ao pacote autentica MANIFESTO.autenticado, confere tipos, carrega as imagens e copia o
projeto; depois seguem gerar-segredos.sh, .env do modelo e
docker compose up --no-build --pull never. Antes, o ensaio prova que não há saída (DNS, HTTPS por IP e docker pull
falham); no fim, roda verificar_implantacao.py com a imagem da própria plataforma, também dentro da máquina isolada, e
confere que nenhum contêiner da pilha alcança a internet.

A máquina isolada roda a pilha inteira: com a VM do Docker abaixo de 12 GiB, pare antes a pilha de desenvolvimento
(docker compose stop). Relatório: relatorios/testes/ensaio-offline-<data>.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts"))
import pacote_offline  # noqa: E402

NOME = "autospdf-ensaio-offline"
REDE = "autospdf-sem-saida"
IMAGEM_DIND = os.environ.get("AUTOSPDF_TESTE_IMAGEM_DIND",
                             "docker:29.10.2-dind@sha256:2e5afaf0dca61bfd7da2939d4d446772b9fdcd2f9da0d18a4613d4a454dfb30c")
INSTALACAO = "/opt/autospdf"
ADMIN = "admin@exemplo.local"
etapas: list[dict] = []


def docker(*args: str, verificar: bool = True, tempo: int = 600) -> subprocess.CompletedProcess:
    r = subprocess.run(["docker", *args], capture_output=True, timeout=tempo, env={**os.environ, "MSYS_NO_PATHCONV": "1"})
    if verificar and r.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:4])}: {r.stderr.decode('utf-8', 'replace').strip()[-800:]}")
    return r


def dentro(comando: str, verificar: bool = True, tempo: int = 600) -> subprocess.CompletedProcess:
    """Comando de shell dentro da máquina isolada."""
    return docker("exec", NOME, "sh", "-c", comando, verificar=verificar, tempo=tempo)


def texto(r: subprocess.CompletedProcess) -> str:
    return (r.stdout + r.stderr).decode("utf-8", "replace").strip()


def etapa(nome: str, ok: bool, **det) -> None:
    etapas.append({"etapa": nome, "ok": bool(ok), **det})
    print(f"[{'ok' if ok else 'FALHOU'}] {nome}" + (f"  {json.dumps(det, ensure_ascii=False)[:300]}" if det else ""), flush=True)


def esperar(cond, prazo: float, passo: float = 3.0):
    fim = time.monotonic() + prazo
    while True:
        v = cond()
        if v or time.monotonic() > fim:
            return v
        time.sleep(passo)


def descer(silencioso: bool = False) -> None:
    docker("rm", "-f", "-v", NOME, verificar=False)
    docker("network", "rm", REDE, verificar=False)
    if not silencioso:
        print("máquina isolada, volume e rede removidos")


def _servicos() -> list[dict]:
    r = dentro(f"cd {INSTALACAO} && docker compose ps -a --format json", verificar=False)
    linhas = [ln for ln in texto(r).splitlines() if ln.startswith("{")]
    return [json.loads(ln) for ln in linhas]


def ensaiar(pacote: Path, manter: bool) -> int:
    pacote = pacote.resolve()
    etapa("pacote íntegro na origem (inventário, tipos, somas e manifesto)", pacote_offline.conferir(pacote) == 0,
          pacote=str(pacote.name))
    digest_confiavel = "sha256:" + pacote_offline.sha256(pacote / pacote_offline.MANIFESTO_AUTENTICADO)
    bootstrap = (RAIZ / "scripts" / "instalar-offline.sh").resolve()
    manifesto = json.loads((pacote / "manifesto.json").read_text(encoding="utf-8"))
    refs = [im["referencia"] for im in manifesto["imagens"]]
    img_plataforma = next(im["referencia"] for im in manifesto["imagens"] if "plataforma" in im["servicos"])
    descer(silencioso=True)
    try:
        docker("network", "create", "--internal", REDE)
        interna = texto(docker("network", "inspect", REDE, "--format", "{{.Internal}}")) == "true"
        docker("run", "-d", "--privileged", "--name", NOME, "--hostname", "servidor-sem-internet", "--network", REDE,
               "-v", f"{pacote.as_posix()}:/pacote:ro", "-v", f"{bootstrap.as_posix()}:/bootstrap/instalar-offline.sh:ro",
               IMAGEM_DIND)
        pronto = esperar(lambda: docker("exec", NOME, "docker", "info", verificar=False).returncode == 0, 90)
        versao = texto(dentro("docker version --format '{{.Server.Version}}'", verificar=False))
        etapa("máquina isolada no ar, numa rede sem rota para fora", interna and pronto, rede_interna=interna, docker=versao,
              imagem=IMAGEM_DIND)

        # sem saída: nome, IP e registro de imagens
        dns = dentro("nslookup registry-1.docker.io", verificar=False, tempo=60)
        ip = dentro("wget -q -T 5 -O /dev/null https://1.1.1.1/", verificar=False, tempo=60)
        pull = dentro("docker pull hello-world", verificar=False, tempo=120)
        etapa("sem internet: DNS, HTTPS por IP e docker pull falham", dns.returncode != 0 and ip.returncode != 0 and pull.returncode != 0,
              dns=texto(dns)[-120:], https=texto(ip)[-120:], pull=texto(pull)[-160:])
        antes = texto(dentro("docker image ls -q | wc -l"))
        etapa("máquina isolada começa sem imagens", antes == "0", imagens=antes)

        # passos do guia (docs/instalacao.md, seção 2, "Instalação sem internet")
        inst = dentro(f"sh /bootstrap/instalar-offline.sh /pacote {INSTALACAO} {digest_confiavel}", verificar=False, tempo=1800)
        carregadas = [ln.split()[-1] for ln in texto(inst).splitlines() if ln.strip().startswith("ok ")]
        etapa("bootstrap externo: manifesto autenticado, entradas conferidas e imagens com o digest esperado",
              inst.returncode == 0 and sorted(carregadas) == sorted(refs), carregadas=carregadas, saida=texto(inst)[-300:])
        if inst.returncode != 0:
            return relatorio(2)
        seg = dentro(f"cd {INSTALACAO} && sh scripts/gerar-segredos.sh && cp .env.example .env", verificar=False)
        etapa("segredos gerados e .env do modelo", seg.returncode == 0, saida=texto(seg)[-200:])
        up = dentro(f"cd {INSTALACAO} && docker compose up -d --no-build --pull never", verificar=False, tempo=1200)
        etapa("docker compose up --no-build --pull never", up.returncode == 0, saida=texto(up)[-400:])

        def saudaveis():
            s = _servicos()
            return s if s and all(x.get("Health") in ("healthy", "") and x.get("State") == "running" for x in s) else None
        servicos = esperar(saudaveis, 900, passo=10)
        estado = {x["Service"]: f"{x.get('State')}/{x.get('Health') or '-'}" for x in _servicos()}
        etapa("todos os serviços no ar e saudáveis", bool(servicos), servicos=estado)
        if not servicos:
            for s in estado:
                print(f"--- {s}\n" + texto(dentro(f"cd {INSTALACAO} && docker compose logs --tail 25 {s}", verificar=False))[-2500:])
            return relatorio(2)
        ids = sorted(set(texto(dentro("docker image ls -q --no-trunc")).split()))
        esperados = sorted({im["id"] for im in manifesto["imagens"]})
        etapa("nenhuma imagem além das do pacote", ids == esperados, imagens=len(ids), do_pacote=len(esperados))

        # conferência da implantação, com a imagem da plataforma e de dentro da máquina isolada
        ca = esperar(lambda: dentro(f"cd {INSTALACAO} && mkdir -p build && docker compose exec -T proxy "
                                    "cat /data/caddy/pki/authorities/local/root.crt > build/caddy-raiz.crt && test -s build/caddy-raiz.crt",
                                    verificar=False).returncode == 0, 120)
        verif = dentro(f"docker run --rm --network host --user 0:0 -v {INSTALACAO}:{INSTALACAO} --entrypoint python {img_plataforma} "
                       f"{INSTALACAO}/scripts/verificar_implantacao.py --url https://localhost:8443 --ca {INSTALACAO}/build/caddy-raiz.crt "
                       f"--admin-email {ADMIN} --admin-senha-arquivo {INSTALACAO}/segredos/admin_senha.txt", verificar=False, tempo=900)
        resumo = {}
        with tempfile.TemporaryDirectory() as tmp:
            if docker("cp", f"{NOME}:{INSTALACAO}/relatorios/testes/.", tmp, verificar=False).returncode == 0:
                for arq in Path(tmp).glob("verificacao-implantacao-*.json"):
                    dados = json.loads(arq.read_text(encoding="utf-8"))
                    resumo = {"resultado": dados.get("resultado"), "etapas": len(dados.get("etapas", [])),
                              "aprovadas": sum(bool(e.get("ok")) for e in dados.get("etapas", [])),
                              "falhas": [e.get("etapa") for e in dados.get("etapas", []) if not e.get("ok")]}
        etapa("verificar_implantacao.py sem internet", bool(ca) and verif.returncode == 0 and resumo.get("resultado") == "ok",
              saida=texto(verif)[-300:], relatorio=resumo)

        # depois de tudo, nenhum contêiner da pilha alcança a internet
        fuga = dentro(f"cd {INSTALACAO} && docker compose exec -T plataforma python -c "
                      "\"import socket; socket.create_connection(('1.1.1.1', 443), 5)\"", verificar=False, tempo=60)
        etapa("a plataforma em execução não alcança a internet", fuga.returncode != 0, saida=texto(fuga)[-160:])
        return relatorio(0 if all(e["ok"] for e in etapas) else 2)
    except Exception as e:  # registra a falha no relatório em vez de perder o que já foi conferido
        etapa("ensaio interrompido", False, erro=str(e)[-600:])
        return relatorio(2)
    finally:
        if not manter:
            descer(silencioso=True)


def relatorio(codigo: int) -> int:
    quando = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rel = RAIZ / "relatorios" / "testes" / f"ensaio-offline-{quando}.json"
    rel.parent.mkdir(parents=True, exist_ok=True)
    rel.write_text(json.dumps({"ensaio": "instalação sem internet (OFF-02, ADR 64)", "quando": quando, "ok": codigo == 0,
                               "aprovadas": sum(e["ok"] for e in etapas), "total": len(etapas), "etapas": etapas},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{sum(e['ok'] for e in etapas)}/{len(etapas)} etapas; relatório em {rel.relative_to(RAIZ)}")
    return codigo


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("acao", nargs="?", choices=["ensaiar", "descer"], default="ensaiar")
    ap.add_argument("--pacote", type=Path, default=RAIZ / "build" / "pacote-offline")
    ap.add_argument("--manter", action="store_true", help="não remove a máquina isolada no fim")
    args = ap.parse_args()
    if args.acao == "descer":
        descer()
        return 0
    if not (args.pacote / "manifesto.json").is_file():
        print(f"erro: pacote não encontrado em {args.pacote}; gere com: python scripts/pacote_offline.py criar", file=sys.stderr)
        return 2
    return ensaiar(args.pacote, args.manter)


if __name__ == "__main__":
    sys.exit(main())
