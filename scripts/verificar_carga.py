#!/usr/bin/env python3
"""Arquivos grandes e logins demais ao mesmo tempo, numa instalação isolada de teste (ADR 72 e 73).

Cria uma conta e um PDF sintético perto do limite de envio e pede, ao mesmo tempo, downloads lentos, miniaturas, envios e
logins errados. Enquanto isso, confere que a plataforma continua respondendo, que todo download chega inteiro e que nem ela
nem o núcleo caíram por falta de memória. Rode na raiz do projeto, com o Compose apontando para a instalação de teste: ela
fica ocupada por cerca de um minuto. Requer: httpx e pypdf.

  python scripts/verificar_carga.py --url https://localhost:8443 --ca build/caddy-raiz.crt \\
      --admin-email admin@exemplo.local --admin-senha-arquivo segredos/admin_senha.txt

Relatório: relatorios/testes/verificacao-carga-<data>.json
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import io
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx
from pypdf import PdfWriter

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts"))
from verificar_implantacao import Sessao, etapa, etapas  # noqa: E402


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], cwd=RAIZ, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=60, env={**os.environ, "MSYS_NO_PATHCONV": "1"}).stdout.strip()


def estado_dos_conteineres(servicos: tuple[str, ...] = ("plataforma", "nucleo")) -> dict:
    """O que muda se o processo for morto por falta de memória: a partida, o número de reinícios e o contador do kernel."""
    saida = {}
    for servico in servicos:
        i = json.loads(docker("inspect", docker("compose", "ps", "-q", servico)))[0]
        eventos = docker("compose", "exec", "-T", servico, "cat", "/sys/fs/cgroup/memory.events")
        mortes = next((int(ln.split()[1]) for ln in eventos.splitlines() if ln.startswith("oom_kill ")), None)
        saida[servico] = {"partida": i["State"]["StartedAt"], "reinicios": i["RestartCount"], "mortes_por_memoria": mortes}
    return saida


def conferir_conteineres(antes: dict, depois: dict) -> tuple[bool, dict]:
    """Se ninguém caiu, e o estado para o relatório. O contador do kernel recomeça do zero com o contêiner: depois de um reinício, zero não diz nada."""
    certo = depois == antes and not any(d["mortes_por_memoria"] for d in depois.values())
    return certo, {s: d if d["partida"] == antes[s]["partida"] else {**d, "mortes_por_memoria": "não se sabe: o contêiner reiniciou e o contador zerou"}
                   for s, d in depois.items()}


def pdf_grande(mb: int) -> bytes:
    """Uma página e um anexo aleatório, que não comprime: o tamanho do arquivo é o tamanho na memória."""
    w = PdfWriter()
    w.add_blank_page(595, 842)
    w.add_attachment("dados.bin", os.urandom(mb * 1024 * 1024))
    saida = io.BytesIO()
    w.write(saida)
    return saida.getvalue()


class Vigia:
    """Pergunta a cada meio segundo se a plataforma responde e guarda a pior espera."""

    def __init__(self, url: str, verify) -> None:
        self.falhas, self.pior, self._fim = [], 0.0, threading.Event()
        self._c = httpx.Client(base_url=url, verify=verify, timeout=20)
        self._t = threading.Thread(target=self._rodar, daemon=True)

    def _rodar(self) -> None:
        while not self._fim.wait(0.5):
            t0 = time.monotonic()
            try:
                r = self._c.get("/saude")
                if r.status_code != 200:
                    self.falhas.append(r.status_code)
            except httpx.HTTPError as e:
                self.falhas.append(type(e).__name__)
            self.pior = max(self.pior, time.monotonic() - t0)

    def __enter__(self) -> "Vigia":
        self._t.start()
        return self

    def __exit__(self, *_) -> None:
        self._fim.set()
        self._t.join(30)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True)
    ap.add_argument("--ca")
    ap.add_argument("--admin-email", required=True)
    ap.add_argument("--admin-senha-arquivo", required=True, type=Path)
    ap.add_argument("--mb", type=int, default=90, help="tamanho do PDF (abaixo do limite de envio)")
    ap.add_argument("--downloads", type=int, default=12)
    ap.add_argument("--envios", type=int, default=6)
    ap.add_argument("--logins", type=int, default=60)
    a = ap.parse_args()
    verify = a.ca or True
    sufixo = secrets.token_hex(3)
    try:
        adm = Sessao(a.url, verify, a.admin_email, a.admin_senha_arquivo.read_text(encoding="utf-8").strip())
        email = f"carga-{sufixo}@verificacao.local"
        r = adm.c.post("/api/v1/usuarios", json={"nome": f"Carga {sufixo}", "email": email}).json()
        ana = Sessao(a.url, verify, email, r["senha_inicial"])
        dados = pdf_grande(a.mb)
        soma = hashlib.sha256(dados).hexdigest()
        vid = ana.enviar("Grande.pdf", dados)["versao_atual"]["id"]
        antes = estado_dos_conteineres()
        enviados: list[str] = []

        def tentar(f, *args) -> str:
            try:
                return str(f(*args))
            except httpx.HTTPError as e:
                return type(e).__name__

        def baixar(_) -> str:
            h = hashlib.sha256()
            with ana.c.stream("GET", f"/api/v1/versoes/{vid}/conteudo") as r:
                for i, bloco in enumerate(r.iter_raw(1024 * 1024)):
                    h.update(bloco)
                    if i < 20:
                        time.sleep(0.2)   # quem baixa devagar é quem segura a memória do servidor
            return "inteiro" if r.status_code == 200 and h.hexdigest() == soma else f"incompleto ({r.status_code})"

        def enviar(i) -> str:
            unico = dados + f"\n% envio {i}\n".encode()   # conteúdo diferente: a miniatura de um não serve para o outro
            r = ana.c.post("/api/v1/arquivos", files={"arquivo": (f"Envio {i}.pdf", io.BytesIO(unico), "application/pdf")})
            if r.status_code == 201:
                enviados.append(r.json()["versao_atual"]["id"])
            return r.status_code

        def mostrar(i) -> str:
            """Como a tela: se o servidor está ocupado, espera o que ele pediu e tenta de novo, até três vezes."""
            for _ in range(4):
                r = ana.c.get(f"/api/v1/versoes/{enviados[i]}/miniatura")
                if r.status_code != 503:
                    break
                time.sleep(int(r.headers.get("Retry-After", 5)))
            return r.status_code

        def errar(i) -> str:
            with httpx.Client(base_url=a.url, verify=verify, timeout=60) as c:
                return c.post("/api/v1/sessao", json={"email": f"ninguem-{i}@verificacao.local", "senha": "errada"}).status_code

        def em_paralelo(f, n: int) -> dict:
            with ThreadPoolExecutor(n) as ex:
                return dict(collections.Counter(ex.map(lambda i: tentar(f, i), range(n))))

        ana.c = httpx.Client(base_url=a.url, verify=verify, timeout=180, headers=ana.c.headers, cookies=ana.c.cookies,
                             limits=httpx.Limits(max_connections=None))
        with Vigia(a.url, verify) as v:
            r = em_paralelo(baixar, a.downloads)
            etapa(f"{a.downloads} downloads de {a.mb} MB ao mesmo tempo chegam inteiros", r == {"inteiro": a.downloads}, resultados=r)
            r = em_paralelo(lambda _: ana.c.get(f"/api/v1/versoes/{vid}/miniatura").status_code, a.downloads)
            etapa("miniaturas ao mesmo tempo: servidas ou com pedido para tentar de novo", set(r) <= {"200", "503"} and "200" in r, resultados=r)
            r = em_paralelo(enviar, a.envios)
            etapa(f"{a.envios} envios de {a.mb} MB ao mesmo tempo: aceitos ou com pedido para tentar de novo",
                  set(r) <= {"201", "503"} and "201" in r, resultados=r)
            for i in range(a.envios, a.envios + 6):   # os recusados entram um a um, como na tela: a próxima etapa precisa de vários
                if len(enviados) < 4:
                    enviar(i)
            r = em_paralelo(mostrar, len(enviados))
            etapa("miniaturas de arquivos grandes diferentes ao mesmo tempo aparecem todas", r == {"200": len(enviados)} and len(enviados) >= 4,
                  resultados=r)
            r = em_paralelo(errar, a.logins)
            etapa(f"{a.logins} logins errados ao mesmo tempo: recusados sem derrubar", set(r) <= {"401", "503"} and "401" in r, resultados=r)
        etapa("a plataforma respondeu o tempo todo", not v.falhas, falhas=v.falhas[:10], pior_espera_s=round(v.pior, 1))
        etapa("depois da carga, a pessoa entra normalmente", Sessao(a.url, verify, a.admin_email,
              a.admin_senha_arquivo.read_text(encoding="utf-8").strip()).c.get("/api/v1/eu").status_code == 200)
        certo, estado = conferir_conteineres(antes, estado_dos_conteineres())
        etapa("nem a plataforma nem o núcleo caíram ou perderam processo por falta de memória", certo, **estado)
    except Exception as e:  # noqa: BLE001
        etapa("execução sem exceção", False, erro=f"{type(e).__name__}: {e}")

    rel = RAIZ / "relatorios" / "testes"
    rel.mkdir(parents=True, exist_ok=True)
    quando = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    resultado = "ok" if etapas and all(x["ok"] for x in etapas) else "falha"
    (rel / f"verificacao-carga-{quando}.json").write_text(json.dumps(
        {"quando": quando, "url": a.url, "etapas": etapas, "resultado": resultado}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("resultado:", resultado)
    sys.exit(0 if resultado == "ok" else 1)


if __name__ == "__main__":
    main()
