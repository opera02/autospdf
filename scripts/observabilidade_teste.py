#!/usr/bin/env python3
"""Ensaio da observabilidade (OBS-03, ADR 61) contra Prometheus, Grafana e Jaeger reais, na pilha Docker de teste.

  python scripts/observabilidade_teste.py subir      [opções de acesso]   # chave "metricas", segredos e sobreposição
  python scripts/observabilidade_teste.py verificar  [opções de acesso]   # tráfego sintético e conferências
  python scripts/observabilidade_teste.py descer     [opções de acesso]   # revoga a chave e volta à pilha sem o painel

Opções de acesso (as mesmas do verificar_implantacao.py): --url https://localhost:8443 --ca build/caddy-raiz.crt
--admin-email admin@exemplo.local --admin-senha-arquivo segredos/admin_senha.txt

"subir" cria, pela API, uma chave de administrador com só o escopo "metricas" e a grava em
segredos/prometheus_chave.txt (sem imprimir); cria segredos/grafana_admin.txt se faltar; e sobe
compose.yaml + compose.observabilidade.yaml com a imagem atual (sem build). "verificar" envia um PDF sintético com um
nome sentinela, gira as páginas pela fila e confere, pelo Grafana (que fala com o Prometheus e o Jaeger pela rede
interna): alvo "autospdf" no ar, regras carregadas sem erro, painel provisionado com todas as consultas aceitas,
séries por processo do conjunto, um rastro ligando a requisição web, o trabalho na fila e a chamada ao núcleo, e o
nome sentinela ausente de rastros e métricas; confere também que o Prometheus não tem saída para a internet.
Relatório em relatorios/testes/observabilidade-<data>.json. Use só em instalação de teste: os dados ficam auditados.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "plataforma"))
from autospdf import sinteticos  # noqa: E402

COMPOSE = ["docker", "compose", "-f", "compose.yaml", "-f", "compose.observabilidade.yaml"]
SENTINELA = "PecaSigilosaCliente4821"
GRAFANA = os.environ.get("AUTOSPDF_TESTE_GRAFANA", "http://127.0.0.1:" + os.environ.get("AUTOSPDF_PORTA_GRAFANA", "3000"))
NOME_CHAVE = "prometheus (observabilidade_teste)"
etapas: list[dict] = []


def etapa(nome: str, ok: bool, **det) -> bool:
    etapas.append({"etapa": nome, "ok": bool(ok), **det})
    print("OK   " if ok else "FALHA", nome, det or "")
    return bool(ok)


def segredos() -> Path:
    return Path(os.environ.get("AUTOSPDF_DIR_SEGREDOS", RAIZ / "segredos"))


def docker(*args: str, verificar: bool = True, **kw) -> subprocess.CompletedProcess:
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    return subprocess.run(list(args), cwd=RAIZ, check=verificar, text=True, capture_output=True, env=env, **kw)


def sessao_admin(a) -> httpx.Client:
    c = httpx.Client(base_url=a.url, verify=a.ca or True, timeout=60)
    r = c.post("/api/v1/sessao", json={"email": a.admin_email, "senha": a.admin_senha_arquivo.read_text(encoding="utf-8").strip()})
    r.raise_for_status()
    if r.json()["usuario"].get("deve_trocar_senha"):
        sys.exit("A conta de administração ainda usa a senha provisória: troque-a pela interface antes do ensaio.")
    c.headers["X-CSRF-Token"] = c.cookies["autospdf_csrf"]
    return c


def grafana() -> httpx.Client:
    senha = (segredos() / "grafana_admin.txt").read_text(encoding="utf-8").strip()
    return httpx.Client(base_url=GRAFANA, timeout=30, trust_env=False,
                        headers={"Authorization": "Basic " + base64.b64encode(f"admin:{senha}".encode()).decode()})


def subir(a) -> None:
    d = segredos()
    g = d / "grafana_admin.txt"
    if not g.exists() or not g.read_text(encoding="utf-8").strip():
        g.write_text(secrets.token_urlsafe(27), encoding="utf-8")
    c = sessao_admin(a)
    for k in c.get("/api/v1/chaves-api").json()["chaves"]:        # uma chave por ensaio: revoga a do anterior
        if k["nome"] == NOME_CHAVE and not k["revogada"]:
            c.delete(f"/api/v1/chaves-api/{k['id']}").raise_for_status()
    r = c.post("/api/v1/chaves-api", json={"nome": NOME_CHAVE, "escopos": ["metricas"], "expira_em_dias": 30})
    r.raise_for_status()
    (d / "prometheus_chave.txt").write_text(r.json()["chave"], encoding="utf-8")
    print("chave com o escopo 'metricas' gravada em", d / "prometheus_chave.txt")
    p = subprocess.run([*COMPOSE, "up", "-d", "--no-build", "--wait", "--wait-timeout", "300"], cwd=RAIZ,
                       env={**os.environ, "MSYS_NO_PATHCONV": "1"})
    if p.returncode:
        sys.exit("docker compose up falhou")
    print("Grafana em", GRAFANA, "(usuário admin, senha em", g, ")")


def descer(a) -> None:
    c = sessao_admin(a)
    for k in c.get("/api/v1/chaves-api").json()["chaves"]:
        if k["nome"] == NOME_CHAVE and not k["revogada"]:
            c.delete(f"/api/v1/chaves-api/{k['id']}").raise_for_status()
    (segredos() / "prometheus_chave.txt").write_text("", encoding="utf-8")
    subprocess.run([*COMPOSE, "rm", "-s", "-f", "grafana", "prometheus", "jaeger"], cwd=RAIZ, check=True)
    # a plataforma e o trabalhador voltam sem o coletor e sem a rede "observabilidade"
    subprocess.run(["docker", "compose", "up", "-d", "--no-build", "--wait", "--wait-timeout", "300"], cwd=RAIZ, check=True)
    projeto = os.environ.get("AUTOSPDF_PROJETO", "autospdf")
    for v in ("prometheus_dados", "grafana_dados"):
        docker("docker", "volume", "rm", f"{projeto}_{v}", verificar=False)
    docker("docker", "network", "rm", f"{projeto}_observabilidade", f"{projeto}_painel", verificar=False)
    print("observabilidade removida; chave revogada")


def _esperar(funcao, prazo: float, passo: float = 3.0):
    fim = time.monotonic() + prazo
    while True:
        r = funcao()
        if r or time.monotonic() > fim:
            return r
        time.sleep(passo)


def _prom(g: httpx.Client, consulta: str) -> dict:
    return g.get("/api/datasources/proxy/uid/prometheus/api/v1/query", params={"query": consulta}).json()


def verificar(a) -> int:
    c = sessao_admin(a)
    g = grafana()
    projeto = os.environ.get("AUTOSPDF_PROJETO", "autospdf")
    etapa("grafana no ar", g.get("/api/health").status_code == 200)

    # 1. Tráfego sintético com um nome sentinela: envio, giro pela fila (núcleo Stirling) e download.
    r = c.post("/api/v1/arquivos", files={"arquivo": (f"{SENTINELA}.pdf", sinteticos.peticao(), "application/pdf")})
    r.raise_for_status()
    doc, vid = r.json()["id"], r.json()["versao_atual"]["id"]
    r = c.post("/api/v1/operacoes/girar", json={"entradas": [vid], "parametros": {"angulo": 90}})
    r.raise_for_status()
    tid = r.json()["id"]
    t = _esperar(lambda: (lambda x: x if x["estado"] in ("concluido", "falhou") else None)(c.get(f"/api/v1/trabalhos/{tid}").json()), 180, 1)
    etapa("giro concluído pela fila", bool(t) and t["estado"] == "concluido", estado=t and t["estado"])

    # 2. Prometheus: alvo no ar (com a chave só de métricas), regras carregadas sem erro.
    def alvo():
        ts = g.get("/api/datasources/proxy/uid/prometheus/api/v1/targets").json()["data"]["activeTargets"]
        a_ = [x for x in ts if x["labels"].get("job") == "autospdf"]
        return a_ if a_ and a_[0]["health"] == "up" else None
    alvos = _esperar(alvo, 120)
    etapa("prometheus coleta /api/v1/metricas com a chave 'metricas'", bool(alvos),
          erro=None if alvos else g.get("/api/datasources/proxy/uid/prometheus/api/v1/targets").json()["data"]["activeTargets"][0].get("lastError"))
    grupos = g.get("/api/datasources/proxy/uid/prometheus/api/v1/rules").json()["data"]["groups"]
    regras = [r_ for gr in grupos for r_ in gr["rules"]]
    alertas = [r_ for r_ in regras if r_["type"] == "alerting"]
    etapa("regras de alerta carregadas e avaliadas sem erro", len(alertas) >= 8 and all(r_["health"] == "ok" for r_ in regras),
          alertas=len(alertas), gravadas=len(regras) - len(alertas), com_erro=[r_["name"] for r_ in regras if r_["health"] != "ok"])
    disparados = [r_["name"] for r_ in alertas if r_["state"] == "firing"]
    etapa("nenhum alerta crítico disparado na pilha saudável", not [r_ for r_ in alertas if r_["state"] == "firing"
                                                                    and r_["labels"].get("severity") == "critico"], disparados=disparados)

    # 3. Séries por processo do conjunto (sinal de vida): servidor web e trabalhador.
    _esperar(lambda: _prom(g, "autospdf_no_trabalhos_total")["data"]["result"], 90)
    papeis = {x["metric"].get("papel") for x in _prom(g, "autospdf_no_apto")["data"]["result"]}
    etapa("séries de cada processo (web e trabalhador)", {"web", "trabalhador"} <= papeis, papeis=sorted(p for p in papeis if p))
    concl = _prom(g, 'sum(autospdf_no_trabalhos_total{resultado="concluido"})')["data"]["result"]
    etapa("execuções contadas no trabalhador", bool(concl) and float(concl[0]["value"][1]) >= 1)

    # 4. Painel provisionado e todas as consultas aceitas pelo Prometheus.
    pd = g.get("/api/dashboards/uid/autospdf")
    etapa("painel AutosPDF provisionado", pd.status_code == 200, titulo=pd.json().get("dashboard", {}).get("title") if pd.status_code == 200 else None)
    painel = json.loads((RAIZ / "implantacao/observabilidade/grafana/paineis/autospdf.json").read_text(encoding="utf-8"))
    erros, vazias = [], []
    for p in painel["panels"]:
        for alvo_ in p.get("targets", []):
            if "expr" not in alvo_:
                continue
            q = _prom(g, alvo_["expr"].replace("$servidor", ".*"))
            if q.get("status") != "success":
                erros.append((p["title"], q.get("error")))
            elif not q["data"]["result"]:
                vazias.append(p["title"])
    etapa("consultas do painel aceitas", not erros, erros=erros, sem_dados=sorted(set(vazias)))

    # 5. Rastros no Jaeger: web -> fila -> trabalhador -> núcleo, no mesmo rastro, sem o nome sentinela.
    def rastro():
        rs = g.get("/api/datasources/proxy/uid/jaeger/api/traces",
                   params={"service": "autospdf", "operation": "trabalho girar", "limit": 20, "lookback": "1h"}).json().get("data") or []
        for tr in rs:
            nomes = {s["operationName"] for s in tr["spans"]}
            if {"POST /api/v1/operacoes/{op_id}", "trabalho girar"} <= nomes and any(n.startswith("POST /api/v1/general/") for n in nomes):
                return tr
        return None
    tr = _esperar(rastro, 60)
    etapa("rastro liga requisição web, trabalho na fila e chamada ao núcleo", bool(tr),
          trechos=sorted({s["operationName"] for s in tr["spans"]}) if tr else None)
    if tr:
        processos = {tr["processes"][s["processID"]]["serviceName"] for s in tr["spans"]}
        papeis_tr = {t_["value"] for p_ in tr["processes"].values() for t_ in p_.get("tags", []) if t_["key"] == "autospdf.papel"}
        etapa("rastro atravessa os processos web e trabalhador", processos == {"autospdf"} and {"web", "trabalhador"} <= papeis_tr,
              papeis=sorted(papeis_tr))
    busca = g.post("/api/ds/query", json={"from": "now-1h", "to": "now", "queries": [
        {"refId": "A", "datasource": {"type": "jaeger", "uid": "jaeger"}, "queryType": "search", "service": "autospdf", "limit": 20}]}).json()
    quadros = busca["results"]["A"].get("frames") or []
    etapa("busca de rastros do painel (Grafana -> Jaeger)", busca["results"]["A"].get("status") == 200 and bool(quadros)
          and bool(quadros[0]["data"]["values"][0]), erro=busca["results"]["A"].get("error"))
    todos = g.get("/api/datasources/proxy/uid/jaeger/api/traces", params={"service": "autospdf", "limit": 200, "lookback": "1h"}).text
    metricas = c.get("/api/v1/metricas").text
    etapa("nome sentinela fora dos rastros e das métricas", SENTINELA not in todos and SENTINELA not in metricas
          and doc not in todos, tamanho_rastros=len(todos))

    # 6. Sem saída para a internet a partir da rede de observabilidade.
    saida = docker("docker", "exec", f"{projeto}-prometheus-1", "wget", "-q", "-T", "5", "-O", "/dev/null", "http://1.1.1.1/",
                   verificar=False)
    etapa("prometheus sem saída para a internet", saida.returncode != 0)
    conf = g.get("/api/admin/settings").json()
    fora = {"analytics.reporting_enabled": conf["analytics"]["reporting_enabled"], "analytics.check_for_updates": conf["analytics"]["check_for_updates"],
            "analytics.check_for_plugin_updates": conf["analytics"]["check_for_plugin_updates"],
            "news.news_feed_enabled": conf["news"]["news_feed_enabled"], "snapshots.external_enabled": conf["snapshots"]["external_enabled"],
            "plugins.preinstall_disabled": conf["plugins"]["preinstall_disabled"], "auth.anonymous": conf["auth.anonymous"]["enabled"]}
    esperado = {k: ("true" if k == "plugins.preinstall_disabled" else "false") for k in fora}
    etapa("grafana sem estatísticas de uso, atualizações, notícias, plugins baixados nem acesso anônimo", fora == esperado,
          diferentes={k: v for k, v in fora.items() if v != esperado[k]})

    c.delete(f"/api/v1/arquivos/{doc}")
    relatorio = RAIZ / "relatorios" / "testes" / f"observabilidade-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    relatorio.parent.mkdir(parents=True, exist_ok=True)
    relatorio.write_text(json.dumps({"em": datetime.now(timezone.utc).isoformat(), "etapas": etapas}, ensure_ascii=False, indent=2),
                         encoding="utf-8")
    falhas = [e["etapa"] for e in etapas if not e["ok"]]
    print(f"\n{len(etapas) - len(falhas)}/{len(etapas)} etapas OK; relatório em {relatorio.relative_to(RAIZ)}")
    return 1 if falhas else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("acao", choices=["subir", "verificar", "descer"])
    ap.add_argument("--url", default="https://localhost:8443")
    ap.add_argument("--ca", default=str(RAIZ / "build" / "caddy-raiz.crt"))
    ap.add_argument("--admin-email", default="admin@exemplo.local")
    ap.add_argument("--admin-senha-arquivo", type=Path, default=RAIZ / "segredos" / "admin_senha.txt")
    a = ap.parse_args()
    if a.acao == "subir":
        subir(a)
        return 0
    if a.acao == "descer":
        descer(a)
        return 0
    return verificar(a)


if __name__ == "__main__":
    sys.exit(main())
