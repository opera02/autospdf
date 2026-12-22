"""Ensaio da topologia do compose.yaml sem Docker: mesmos comandos e variáveis, um processo por serviço.

  banco        PostgreSQL novo e vazio (pgserver), papel/banco "autospdf" com senha em arquivo
  nucleo       Stirling já em execução (AUTOSPDF_URL_NUCLEO, padrão http://127.0.0.1:8180)
  verificador  `autospdf verificador`         (token em arquivo)
  plataforma   `autospdf servidor`            (AUTOSPDF_TRABALHADORES=0, admin inicial por segredo)
  trabalhador  `autospdf trabalhador`         (PDFCRAFT_MODO=servico -> verificador)

Roda o fluxo da primeira entrega pela API, confere healthchecks, reinicia plataforma e trabalhador e
confere persistência e cadeia de auditoria. Relatório: relatorios/testes/ensaio-topologia.json.
Uso: .venv/Scripts/python scripts/ensaio_topologia.py
"""

from __future__ import annotations

import io
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import psycopg

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "plataforma"))
from autospdf import sinteticos  # noqa: E402

BASE = RAIZ / "build" / "ensaio-topologia"
EXE = "pdfcraft-cli.exe" if sys.platform == "win32" else "pdfcraft-cli"
etapas: list[dict] = []


def etapa(nome: str, ok: bool, **detalhe) -> None:
    etapas.append({"etapa": nome, "ok": bool(ok), **detalhe})
    print(("OK   " if ok else "FALHA"), nome, detalhe or "")
    if not ok:
        raise SystemExit(f"falhou: {nome}")


def porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def esperar(url: str, segundos: float = 60) -> bool:
    fim = time.monotonic() + segundos
    while time.monotonic() < fim:
        try:
            if httpx.get(url, timeout=2).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    return False


def main() -> None:
    import pgserver

    if BASE.exists():
        shutil.rmtree(BASE)
    seg = BASE / "segredos"
    seg.mkdir(parents=True)
    for nome in ("db_senha", "admin_senha", "verificador_token"):
        (seg / f"{nome}.txt").write_text(secrets.token_urlsafe(30), encoding="utf-8")
    srv = pgserver.get_server(BASE / "pgdata", cleanup_mode="stop")
    uri = srv.get_uri()
    with psycopg.connect(uri, autocommit=True) as c:
        senha_db = (seg / "db_senha.txt").read_text().strip()
        c.execute(f"CREATE ROLE autospdf LOGIN PASSWORD '{senha_db}'")
        c.execute("CREATE DATABASE autospdf OWNER autospdf")
    porta_pg = psycopg.conninfo.conninfo_to_dict(uri).get("port") or "5432"
    host_pg = psycopg.conninfo.conninfo_to_dict(uri).get("host") or "127.0.0.1"
    p_plat, p_ver = porta_livre(), porta_livre()
    comum = {
        **{k: v for k, v in os.environ.items() if not k.startswith("AUTOSPDF_")},
        "PYTHONPATH": str(RAIZ / "plataforma"),
        "AUTOSPDF_DB_HOST": host_pg, "AUTOSPDF_DB_PORTA": str(porta_pg), "AUTOSPDF_DB_NOME": "autospdf",
        "AUTOSPDF_DB_USUARIO": "autospdf", "AUTOSPDF_DB_SENHA_ARQUIVO": str(seg / "db_senha.txt"),
        "AUTOSPDF_URL_NUCLEO": os.environ.get("AUTOSPDF_URL_NUCLEO", "http://127.0.0.1:8180"),
        "AUTOSPDF_PDFCRAFT_MODO": "servico", "AUTOSPDF_URL_VERIFICADOR": f"http://127.0.0.1:{p_ver}",
        "AUTOSPDF_VERIFICADOR_TOKEN_ARQUIVO": str(seg / "verificador_token.txt"),
        "AUTOSPDF_DIR_DADOS": str(BASE / "dados"), "AUTOSPDF_ARQUIVO_CHAVES": str(BASE / "chaves" / "chaves.json"),
        "AUTOSPDF_DIR_TEMP": str(BASE / "tmp"), "AUTOSPDF_URL_PUBLICA": f"http://127.0.0.1:{p_plat}",
        "AUTOSPDF_COOKIE_SEGURO": "false", "AUTOSPDF_LOG": "WARNING",
    }
    py = [sys.executable, "-m", "autospdf"]
    logs = BASE / "logs"
    logs.mkdir()
    procs: dict[str, subprocess.Popen] = {}

    def subir(nome: str, args: list[str], extra: dict) -> None:
        procs[nome] = subprocess.Popen(py + args, env={**comum, **extra}, stdout=open(logs / f"{nome}.log", "ab"),
                                       stderr=subprocess.STDOUT)

    def parar(nome: str) -> None:
        p = procs.pop(nome)
        p.terminate()
        p.wait(timeout=30)

    try:
        subir("verificador", ["verificador", "--porta", str(p_ver)],
              {"AUTOSPDF_VERIFICADOR_HOST": "127.0.0.1", "AUTOSPDF_PDFCRAFT_CLI": str(RAIZ / "build" / "pdfcraft-target" / "release" / EXE),
               "AUTOSPDF_DIR_TEMP": str(BASE / "tmp-verificador")})
        plat_env = {"AUTOSPDF_TRABALHADORES": "0", "AUTOSPDF_PORTA": str(p_plat), "AUTOSPDF_ADMIN_EMAIL": "admin@exemplo.local",
                    "AUTOSPDF_ADMIN_SENHA_ARQUIVO": str(seg / "admin_senha.txt")}
        subir("plataforma", ["servidor", "--host", "127.0.0.1", "--porta", str(p_plat)], plat_env)
        url = f"http://127.0.0.1:{p_plat}"
        etapa("verificador e plataforma sobem", esperar(f"http://127.0.0.1:{p_ver}/saude") and esperar(url + "/saude"))
        pronto = httpx.get(url + "/pronto").json()
        etapa("prontidão com banco, núcleo e verificador", pronto.get("estado") == "pronto", componentes=pronto.get("componentes"))
        vida = BASE / "tmp" / "trabalhador.vivo"
        subir("trabalhador", ["trabalhador"], {"AUTOSPDF_TRABALHADORES": "2", "AUTOSPDF_ARQUIVO_VIDA": str(vida)})

        def saude(*args: str) -> int:
            return subprocess.run(py + ["saude", *args], env={**comum, "AUTOSPDF_PORTA": str(p_plat)}, timeout=30).returncode

        etapa("healthcheck da plataforma (autospdf saude)", saude() == 0)
        etapa("healthcheck do verificador (saude --url)", saude("--url", f"http://127.0.0.1:{p_ver}/saude") == 0)
        fim = time.monotonic() + 40
        while not vida.exists() and time.monotonic() < fim:
            time.sleep(1)
        etapa("healthcheck do trabalhador (saude --arquivo)", saude("--arquivo", str(vida), "--idade", "60") == 0)
        etapa("healthcheck falha sem sinal de vida", saude("--arquivo", str(BASE / "inexistente"), "--idade", "60") == 1)

        adm = httpx.Client(base_url=url, timeout=60)
        r = adm.post("/api/v1/sessao", json={"email": "admin@exemplo.local", "senha": (seg / "admin_senha.txt").read_text().strip()})
        etapa("admin inicial entra com a senha do segredo", r.status_code == 200)
        adm.headers["X-CSRF-Token"] = adm.cookies["autospdf_csrf"]
        r = adm.post("/api/v1/usuarios", json={"nome": "Ana (ensaio)", "email": "ana@exemplo.local"})
        ana = httpx.Client(base_url=url, timeout=60)
        ana.post("/api/v1/sessao", json={"email": "ana@exemplo.local", "senha": r.json()["senha_inicial"]}).raise_for_status()
        ana.headers["X-CSRF-Token"] = ana.cookies["autospdf_csrf"]
        ana.post("/api/v1/eu/senha", json={"atual": r.json()["senha_inicial"], "nova": "ensaio-" + secrets.token_urlsafe(12)}).raise_for_status()
        pet = ana.post("/api/v1/arquivos", files={"arquivo": ("Petição.pdf", sinteticos.peticao(), "application/pdf")}).json()
        anx = ana.post("/api/v1/arquivos", files={"arquivo": ("Anexo 1.pdf", sinteticos.anexo(), "application/pdf")}).json()

        def operar(op: str, entradas: list[str], **params) -> dict:
            t = ana.post(f"/api/v1/operacoes/{op}", json={"entradas": entradas, "parametros": params}).json()
            fim = time.monotonic() + 120
            while time.monotonic() < fim:
                t = ana.get(f"/api/v1/trabalhos/{t['id']}").json()
                if t["estado"] in ("concluido", "falhou", "cancelado"):
                    return t
                time.sleep(0.3)
            raise TimeoutError(op)

        t = operar("unir", [pet["versao_atual"]["id"], anx["versao_atual"]["id"]])
        etapa("união processada pelo trabalhador separado", t["estado"] == "concluido",
              conferencia=t["resultado"].get("conferencia", {}).get("estado"))
        vid = t["resultado"]["saidas"][0]["versao_id"]
        from pypdf import PdfReader

        paginas = [(p.extract_text() or "").split("\n")[0] for p in PdfReader(io.BytesIO(ana.get(f"/api/v1/versoes/{vid}/conteudo").content)).pages]
        etapa("ordem das 3 páginas (leitor independente)", len(paginas) == 3 and paginas[0].startswith("Petição") and "Anexo" in paginas[2], paginas=paginas)
        v = operar("verificar_tarjas", [vid])
        etapa("verificação de tarjas via contêiner verificador (modo servico)", v["resultado"]["estado"] == "sem_indicios")
        falsa = ana.post("/api/v1/arquivos", files={"arquivo": ("Anexo tarja.pdf", sinteticos.anexo_tarja_falsa(), "application/pdf")}).json()
        v2 = operar("verificar_tarjas", [falsa["versao_atual"]["id"]])
        etapa("tarja falsa apontada via serviço", v2["resultado"]["estado"] == "indicios", achados=v2["resultado"]["achados"])
        restos = [p for p in (BASE / "tmp-verificador").rglob("*") if p.is_file()] if (BASE / "tmp-verificador").exists() else []
        etapa("verificador sem temporários", restos == [])

        # Reinício: plataforma e trabalhador caem e voltam; nada se perde.
        parar("trabalhador")
        parar("plataforma")
        subir("plataforma", ["servidor", "--host", "127.0.0.1", "--porta", str(p_plat)], plat_env)
        etapa("plataforma volta após reinício", esperar(url + "/saude"))
        lista = ana.get("/api/v1/arquivos")  # a sessão persiste no banco
        nomes = sorted(a["nome"] for a in lista.json()["arquivos"]) if lista.status_code == 200 else []
        etapa("sessão e arquivos persistem após reinício", lista.status_code == 200 and len(nomes) == 4, arquivos=len(nomes))
        aud = subprocess.run(py + ["verificar-auditoria"], env=comum, capture_output=True, text=True, timeout=60)
        etapa("cadeia de auditoria íntegra (autospdf verificar-auditoria)", aud.returncode == 0, saida=aud.stdout.strip()[-200:])
        info = psycopg.conninfo.conninfo_to_dict(uri)
        info["dbname"] = "autospdf"
        with psycopg.connect(psycopg.conninfo.make_conninfo(**info), autocommit=True) as c:
            n_tab = c.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='public'").fetchone()[0]
        etapa("banco próprio criado do zero pela migração", n_tab > 5, tabelas=n_tab)
    finally:
        for nome in list(procs):
            try:
                parar(nome)
            except Exception:
                procs.get(nome) and procs[nome].kill()
        rel = RAIZ / "relatorios" / "testes"
        rel.mkdir(parents=True, exist_ok=True)
        (rel / "ensaio-topologia.json").write_text(json.dumps({
            "quando": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "ambiente": {"so": platform.platform(), "python": platform.python_version()},
            "comando": ".venv/Scripts/python scripts/ensaio_topologia.py",
            "etapas": etapas, "resultado": "ok" if etapas and all(e["ok"] for e in etapas) else "falha",
        }, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
