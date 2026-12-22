#!/usr/bin/env python3
"""Confere os limites de memória, CPU, processos, disco temporário e tempo dos contêineres e dos conversores (PRO-03).

Duas partes:
  1. Leitura: em cada serviço em execução, compara o que o Docker aplicou (docker inspect) e o que o kernel impõe
     (cgroup v2 lido de dentro do contêiner) com o compose.yaml resolvido (variáveis do .env incluídas).
  2. Estouro: cada sonda roda num contêiner avulso ("docker compose run --rm --no-deps"), criado com a mesma definição
     do serviço (raiz só leitura, sem capacidades, mesmos limites de CPU e de processos) e removido no fim. Os serviços
     em execução não são tocados e nenhum documento é usado. Nas sondas de memória e de disco o limite é reduzido pela
     própria variável do compose (--memoria-sonda, --tmp-sonda), para não pressionar a máquina; o valor real foi
     conferido na parte 1. Também confere, no Linux, os limites que o adaptador impõe ao processo do PdfCraft
     (memória, CPU, tamanho de arquivo, arquivos abertos) e o encerramento do grupo de processos quando o prazo acaba.

Roda na máquina do Docker, na pasta do projeto, com a pilha no ar ("docker compose up -d"). Requer só Python.

  python scripts/verificar_limites.py

Relatório: relatorios/testes/verificacao-limites-<data>.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts"))
from verificar_implantacao import etapa, etapas  # noqa: E402

SERVICOS = ("proxy", "plataforma", "trabalhador", "verificador", "banco", "nucleo")
VARIAVEL_MEMORIA = {"plataforma": "AUTOSPDF_MEMORIA_PLATAFORMA", "trabalhador": "AUTOSPDF_MEMORIA_TRABALHADOR",
                    "verificador": "AUTOSPDF_MEMORIA_VERIFICADOR", "nucleo": "AUTOSPDF_MEMORIA_NUCLEO"}
VARIAVEL_TMP = {"plataforma": "AUTOSPDF_TMP_PLATAFORMA", "verificador": "AUTOSPDF_TMP_VERIFICADOR", "nucleo": "AUTOSPDF_TMP_NUCLEO"}
MIB = 1 << 20


def docker(*args: str, tempo: int = 300, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], cwd=RAIZ, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=tempo, env={**os.environ, "MSYS_NO_PATHCONV": "1", **(env or {})})


def sonda(servico: str, programa: str, *args: str, env: dict | None = None, tempo: int = 300) -> tuple[int, str]:
    """Contêiner avulso do serviço; o programa é "python" (imagens da plataforma) ou "bash" (núcleo)."""
    r = docker("compose", "run", "--rm", "--no-deps", "-T", "--entrypoint", programa, servico, *args, env=env, tempo=tempo)
    return r.returncode, (r.stdout + r.stderr).strip()


def bytes_de(texto: str) -> int:
    m = re.fullmatch(r"(\d+)([kmg]?)b?", texto.strip().lower())
    if not m:
        raise ValueError(texto)
    return int(m.group(1)) * {"": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30}[m.group(2)]


def tamanho_tmp(tmpfs: list[str] | None) -> int | None:
    for t in tmpfs or []:
        caminho, _, opcoes = t.partition(":")
        if caminho == "/tmp":
            m = re.search(r"size=(\w+)", opcoes)
            return bytes_de(m.group(1)) if m else None
    return None


def ultima(saida: str, prefixo: str) -> str:
    linhas = [l for l in saida.splitlines() if l.startswith(prefixo)]
    return linhas[-1][len(prefixo):].strip() if linhas else ""


# ------------------------------------------------------------------ sondas (código que roda no contêiner)
PY_MEMORIA = r"""
import sys
blocos, mb = [], 0
while mb < int(sys.argv[1]):
    blocos.append(b"\x01" * (16 << 20))   # páginas escritas de fato
    mb += 16
    print("mb", mb, flush=True)
print("fim sem limite", flush=True)
"""

PY_PROCESSOS = r"""
import threading
ev, n = threading.Event(), 0
try:
    while n < 100000:
        threading.Thread(target=ev.wait, daemon=True).start()
        n += 1
except RuntimeError:
    pass
print("threads", n, flush=True)
print("eventos", open("/sys/fs/cgroup/pids.events").read().split(), flush=True)
ev.set()
"""

PY_DISCO = r"""
import os
total, bloco = 0, b"\x00" * (4 << 20)
try:
    with open("/tmp/enche.bin", "wb", buffering=0) as f:
        while total < (64 << 30):
            total += f.write(bloco)
    print("erro nenhum", total, flush=True)
except OSError as e:
    print("erro", e.errno, total, flush=True)
"""

PY_CPU = r"""
import multiprocessing as mp, os, time
def gira(fim):
    while time.time() < fim:
        pass
def stat():
    d = dict(l.split() for l in open("/sys/fs/cgroup/cpu.stat"))
    return int(d["usage_usec"]), int(d.get("nr_throttled", 0))
n = os.cpu_count()
u0, t0 = stat(); w0 = time.time()
ps = [mp.Process(target=gira, args=(w0 + 4,)) for _ in range(n)]
[p.start() for p in ps]; [p.join() for p in ps]
u1, t1 = stat(); w1 = time.time()
print("cpu", n, round((u1 - u0) / 1e6 / (w1 - w0), 2), t1 - t0, open("/sys/fs/cgroup/cpu.max").read().strip(), flush=True)
"""

PY_RAIZ = r"""
for caminho in ("/usr/local/lib/sonda.txt", "/sonda.txt"):
    try:
        open(caminho, "w").close()
        print("gravou", caminho)
    except OSError as e:
        print("erro", e.errno, caminho)
"""

PY_PDFCRAFT = r"""
import json, os, subprocess, sys, time
from pathlib import Path
from autospdf.adaptadores.pdfcraft import FalhaExecucao, PdfCraft, _limites_linux
r, base = {}, Path("/tmp/sonda")
# 1. memória do processo: com 128 MB, alocar 300 MB falha dentro do filho (MemoryError), sem afetar o serviço
pc = PdfCraft(sys.executable, base, timeout_s=30, memoria_mb=128)
cod, out, err = pc._rodar(["-c", "x = bytearray(300 << 20); print('alocou')"], None)
r["memoria"] = {"codigo": cod, "memory_error": b"MemoryError" in err, "alocou": b"alocou" in out, "pasta_removida": not pc.ultimo_dir_tarefa.exists()}
# 2. CPU: com 1 s de CPU, um laço infinito é encerrado pelo kernel (SIGXCPU) antes de 20 s de relógio
t = time.monotonic()
p = subprocess.run([sys.executable, "-c", "while True: pass"], preexec_fn=_limites_linux(256, 1), timeout=20)
r["cpu"] = {"codigo": p.returncode, "segundos": round(time.monotonic() - t, 1)}
# 3. tamanho de arquivo: com 8 MB, gravar 32 MB falha (EFBIG)
base.mkdir(exist_ok=True)
p = subprocess.run([sys.executable, "-c", "import errno\ntry:\n open('/tmp/sonda/f.bin','wb').write(b'0'*(32<<20)); print('gravou')\nexcept OSError as e: print('errno', e.errno)"],
                   preexec_fn=_limites_linux(256, 10, arquivo_mb=8), capture_output=True, text=True, timeout=20)
r["arquivo"] = {"saida": p.stdout.strip(), "tamanho": os.path.getsize("/tmp/sonda/f.bin")}
# 4. arquivos abertos: com 64, abrir 200 falha (EMFILE)
p = subprocess.run([sys.executable, "-c", "fs=[]\ntry:\n [fs.append(open('/dev/null')) for _ in range(200)]; print('abriu', len(fs))\nexcept OSError as e: print('errno', e.errno, len(fs))"],
                   preexec_fn=_limites_linux(256, 10), capture_output=True, text=True, timeout=20)
r["abertos"] = p.stdout.strip()
# 5. prazo: o processo e o neto que ele deixa em segundo plano são encerrados juntos, e a pasta da tarefa é removida
pc = PdfCraft("/bin/sh", base, timeout_s=2)
t = time.monotonic()
try:
    pc._rodar(["-c", "sleep 300 & sleep 300"], None)
    r["prazo"] = {"falha": None}
except FalhaExecucao as e:
    time.sleep(0.5)
    def programa(d):
        try:
            return open(f"/proc/{d}/cmdline", "rb").read().split(b"\0")[0]
        except OSError:
            return b""
    vivos = [d for d in os.listdir("/proc") if d.isdigit() and programa(d).endswith(b"sleep")]
    r["prazo"] = {"falha": e.codigo, "segundos": round(time.monotonic() - t, 1), "sleep_vivos": len(vivos), "pasta_removida": not pc.ultimo_dir_tarefa.exists()}
print("json", json.dumps(r), flush=True)
"""

SH_MEMORIA_NUCLEO = r"""head -c $1 /dev/zero | tail > /dev/null; echo "codigo ${PIPESTATUS[1]}"; echo "pico $(cat /sys/fs/cgroup/memory.peak 2>/dev/null)"; echo "oom $(grep -w oom_kill /sys/fs/cgroup/memory.events)" """

SH_HEAP_NUCLEO = r"""java -XX:+PrintFlagsFinal -version 2>/dev/null | awk '$2=="MaxHeapSize"{print "heap", $4}'"""

# Depois que o limite é atingido nenhum fork funciona, então a leitura usa só comandos internos do bash (read, echo, [).
SH_PROCESSOS_NUCLEO = r"""seq 1300 | xargs -P 1300 -I{} sleep 20 2>/dev/null &
fim=$((SECONDS+15)); ev=0
while [ $SECONDS -lt $fim ] && [ "$ev" = "0" ]; do read -r _ ev < /sys/fs/cgroup/pids.events; done
read -r atual < /sys/fs/cgroup/pids.current; read -r max < /sys/fs/cgroup/pids.max; read -r _ ev < /sys/fs/cgroup/pids.events
echo "atual $atual"; echo "max $max"; echo "eventos max $ev" """

SH_CPU_NUCLEO = r"""read _ u0 < <(grep usage_usec /sys/fs/cgroup/cpu.stat); t0=$EPOCHREALTIME; n=$(nproc)
for i in $(seq $n); do (fim=$((SECONDS+5)); while [ $SECONDS -lt $fim ]; do :; done) & done; wait
read _ u1 < <(grep usage_usec /sys/fs/cgroup/cpu.stat); t1=$EPOCHREALTIME
echo "cpu $n $((u1-u0)) $t0 $t1 $(grep nr_throttled /sys/fs/cgroup/cpu.stat)" """


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--memoria-sonda", default="512m", help="limite de memória dos contêineres avulsos das sondas de estouro")
    ap.add_argument("--tmp-sonda", default="256m", help="tamanho do /tmp dos contêineres avulsos da sonda de disco")
    a = ap.parse_args()
    mem_sonda, tmp_sonda = bytes_de(a.memoria_sonda), bytes_de(a.tmp_sonda)
    try:
        config = json.loads(docker("compose", "config", "--format", "json").stdout)["services"]

        # ---------------- 1. leitura dos limites aplicados
        for s in SERVICOS:
            esperado = config[s]
            mem = int(esperado["mem_limit"])
            swap = int(esperado.get("memswap_limit") or 0)
            cpus = float(esperado.get("cpus") or 0)
            pids = int(esperado.get("pids_limit") or 0)
            cid = docker("compose", "ps", "-q", s).stdout.strip()
            hc = json.loads(docker("inspect", cid).stdout)[0]["HostConfig"]
            cod, cg = 1, ""
            r = docker("compose", "exec", "-T", s, "sh", "-c",
                       "cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.swap.max /sys/fs/cgroup/pids.max /sys/fs/cgroup/cpu.max", tempo=60)
            cod, cg = r.returncode, r.stdout.split("\n")
            kernel = {"memory.max": cg[0], "memory.swap.max": cg[1], "pids.max": cg[2], "cpu.max": cg[3]} if cod == 0 and len(cg) >= 4 else {}
            cota = kernel.get("cpu.max", "").split()
            ok = (hc["Memory"] == mem and hc["MemorySwap"] == swap == mem and hc["NanoCpus"] == int(cpus * 1e9) and hc["PidsLimit"] == pids
                  and kernel.get("memory.max") == str(mem) and kernel.get("memory.swap.max") == "0" and kernel.get("pids.max") == str(pids)
                  and len(cota) == 2 and abs(int(cota[0]) / int(cota[1]) - cpus) < 0.01)
            det = {"memoria_mib": mem // MIB, "troca": "nenhuma" if kernel.get("memory.swap.max") == "0" else kernel.get("memory.swap.max"),
                   "cpus": cpus, "processos": pids, "kernel": kernel}
            tmp = tamanho_tmp(esperado.get("tmpfs"))
            if tmp:
                r = docker("compose", "exec", "-T", s, "sh", "-c", "df -k /tmp | tail -1", tempo=60)
                partes = r.stdout.split()
                det["tmp_mib"] = int(partes[1]) // 1024 if len(partes) > 1 and partes[1].isdigit() else None
                ok = ok and det["tmp_mib"] == tmp // MIB
            etapa(f"{s}: limites aplicados pelo Docker e pelo kernel iguais ao compose (sem troca)", ok, **det)

        # ---------------- 2. estouro nos contêineres avulsos
        for s in ("verificador", "trabalhador"):
            cod, saida = sonda(s, "python", "-c", PY_MEMORIA, str(4 * mem_sonda // MIB), env={VARIAVEL_MEMORIA[s]: str(mem_sonda)})
            alocado = int(ultima(saida, "mb") or 0)
            etapa(f"{s}: memória além do limite encerra o processo (OOM)", cod == 137 and 0 < alocado * MIB <= mem_sonda,
                  limite_mib=mem_sonda // MIB, alocado_antes_mib=alocado, codigo=cod)

        for s in ("verificador", "trabalhador"):
            cod, saida = sonda(s, "python", "-c", PY_PROCESSOS)
            n = int(ultima(saida, "threads") or 0)
            pids = int(config[s]["pids_limit"])
            etapa(f"{s}: processos e threads param no limite", 0 < n < pids, limite=pids, threads_criadas=n, eventos=ultima(saida, "eventos"))

        for s in ("verificador", "plataforma"):
            env = {VARIAVEL_TMP[s]: str(tmp_sonda), VARIAVEL_MEMORIA[s]: str(max(mem_sonda, 2 * tmp_sonda))}
            cod, saida = sonda(s, "python", "-c", PY_DISCO, env=env)
            partes = ultima(saida, "erro").split()
            errno_, total = (int(partes[0]), int(partes[1])) if len(partes) == 2 and partes[0].isdigit() else (None, 0)
            etapa(f"{s}: /tmp cheio devolve 'sem espaço' (ENOSPC) no tamanho configurado", errno_ == 28 and tmp_sonda - 8 * MIB <= total <= tmp_sonda,
                  tmp_mib=tmp_sonda // MIB, gravado_mib=total // MIB, errno=errno_)

        cod, saida = sonda("verificador", "python", "-c", PY_CPU)
        partes = ultima(saida, "cpu").split()
        cpus = float(config["verificador"]["cpus"])
        if len(partes) >= 3:
            n, uso, throttled = int(partes[0]), float(partes[1]), int(partes[2])
            etapa("verificador: uso de CPU fica na cota", uso <= cpus * 1.1 and (n <= cpus or throttled > 0),
                  cpus=cpus, processos_ocupados=n, cpus_usadas=uso, periodos_contidos=throttled)
        else:
            etapa("verificador: uso de CPU fica na cota", False, saida=saida[-300:])

        cod, saida = sonda("verificador", "python", "-c", PY_RAIZ)
        etapa("verificador: raiz só leitura (EROFS)", saida.count("erro 30") == 2,
              saida=[l for l in saida.splitlines() if l.startswith(("erro", "gravou"))])

        cod, saida = sonda("verificador", "python", "-c", PY_PDFCRAFT)
        try:
            r = json.loads(ultima(saida, "json"))
        except ValueError:
            r = {}
        m, c, ar, pz = r.get("memoria", {}), r.get("cpu", {}), r.get("arquivo", {}), r.get("prazo", {})
        etapa("PdfCraft (processo): memória além do limite falha no próprio processo", m.get("memory_error") and not m.get("alocou") and m.get("pasta_removida"), **m)
        etapa("PdfCraft (processo): tempo de CPU esgotado encerra o processo (SIGXCPU)", c.get("codigo") in (-24, -9) and c.get("segundos", 99) < 10, **c)
        etapa("PdfCraft (processo): arquivo maior que o limite falha (EFBIG)", ar.get("saida") == "errno 27" and ar.get("tamanho", 1 << 30) <= 8 * MIB, **ar)
        etapa("PdfCraft (processo): arquivos abertos param no limite (EMFILE)", str(r.get("abertos", "")).startswith("errno 24"), saida=r.get("abertos"))
        etapa("PdfCraft (processo): prazo encerra o grupo de processos e remove a pasta da tarefa",
              pz.get("falha") == "tempo_excedido" and pz.get("segundos", 99) < 6 and pz.get("sleep_vivos") == 0 and pz.get("pasta_removida"), **pz)

        cod, saida = sonda("nucleo", "bash", "-c", SH_MEMORIA_NUCLEO, "sonda", str(4 * mem_sonda), env={VARIAVEL_MEMORIA["nucleo"]: str(mem_sonda)})
        pico = ultima(saida, "pico")
        etapa("núcleo: memória além do limite encerra o processo (OOM)", ultima(saida, "codigo") == "137" and (not pico.isdigit() or int(pico) <= mem_sonda),
              limite_mib=mem_sonda // MIB, pico_mib=int(pico) // MIB if pico.isdigit() else None, eventos=ultima(saida, "oom"))

        cod, saida = sonda("nucleo", "bash", "-c", SH_HEAP_NUCLEO)
        heap = int(ultima(saida, "heap") or 0)
        mem = int(config["nucleo"]["mem_limit"])
        etapa("núcleo: heap máximo do Java em 70% do limite do contêiner", 0.65 * mem <= heap <= 0.72 * mem, heap_mib=heap // MIB, limite_mib=mem // MIB)

        cod, saida = sonda("nucleo", "bash", "-c", SH_PROCESSOS_NUCLEO, tempo=120)
        atual, maximo = ultima(saida, "atual"), ultima(saida, "max")
        etapa("núcleo: processos param no limite", atual.isdigit() and maximo.isdigit() and int(atual) <= int(maximo) == int(config["nucleo"]["pids_limit"])
              and re.search(r"max [1-9]", ultima(saida, "eventos")) is not None, atual=atual, limite=maximo, eventos=ultima(saida, "eventos"))

        cod, saida = sonda("nucleo", "bash", "-c", SH_CPU_NUCLEO, tempo=120)
        partes = ultima(saida, "cpu").split()
        cpus = float(config["nucleo"]["cpus"])
        if len(partes) >= 6:
            n, uso = int(partes[0]), int(partes[1]) / 1e6 / (float(partes[3].replace(",", ".")) - float(partes[2].replace(",", ".")))
            throttled = int(partes[5])
            etapa("núcleo: uso de CPU fica na cota", uso <= cpus * 1.1 and (n <= cpus or throttled > 0),
                  cpus=cpus, processos_ocupados=n, cpus_usadas=round(uso, 2), periodos_contidos=throttled)
        else:
            etapa("núcleo: uso de CPU fica na cota", False, saida=saida[-300:])
    except Exception as e:  # noqa: BLE001
        etapa("execução sem exceção", False, erro=f"{type(e).__name__}: {e}")

    rel = RAIZ / "relatorios" / "testes"
    rel.mkdir(parents=True, exist_ok=True)
    quando = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    resultado = "ok" if etapas and all(x["ok"] for x in etapas) else "falha"
    (rel / f"verificacao-limites-{quando}.json").write_text(json.dumps(
        {"quando": quando, "memoria_sonda_mib": mem_sonda // MIB, "tmp_sonda_mib": tmp_sonda // MIB, "etapas": etapas, "resultado": resultado},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print("resultado:", resultado)
    sys.exit(0 if resultado == "ok" else 1)


if __name__ == "__main__":
    main()
