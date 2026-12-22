"""Prepara a demonstração numa instalação NOVA: contas de teste (Ana, Bruno), equipes e PDFs sintéticos.

Senhas são geradas e gravadas em <segredos>/<conta>_senha.txt (nunca impressas).
Uso: .venv/Scripts/python scripts/semear_demo.py [--url http://127.0.0.1:8000] [--segredos build/dev/segredos]
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

import httpx

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "plataforma"))
from autospdf import sinteticos  # noqa: E402


def sessao(url: str, email: str, senha: str) -> httpx.Client:
    c = httpx.Client(base_url=url, timeout=60)
    r = c.post("/api/v1/sessao", json={"email": email, "senha": senha})
    r.raise_for_status()
    c.headers["X-CSRF-Token"] = c.cookies["autospdf_csrf"]
    return c


def primeiro_acesso(url: str, email: str, provisoria: str, definitiva: str) -> None:
    """A conta nasce com senha provisória (definida pelo administrador); o "usuário" a troca no primeiro acesso."""
    c = sessao(url, email, provisoria)
    c.post("/api/v1/eu/senha", json={"atual": provisoria, "nova": definitiva}).raise_for_status()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--segredos", type=Path, default=RAIZ / "build" / "dev" / "segredos")
    ap.add_argument("--admin-email", default="admin@exemplo.local")
    a = ap.parse_args()
    adm = sessao(a.url, a.admin_email, (a.segredos / "admin_senha.txt").read_text(encoding="utf-8").strip())
    equipes = {}
    for nome in ("Contencioso", "Tributário"):
        equipes[nome] = adm.post("/api/v1/equipes", json={"nome": nome}).raise_for_status().json()["id"]
    contas = {}
    for chave, nome, email, equipe in (("ana", "Ana (teste)", "ana@exemplo.local", "Contencioso"),
                                       ("bruno", "Bruno (teste)", "bruno@exemplo.local", "Tributário")):
        senha = "demo-" + secrets.token_urlsafe(12)
        criado = adm.post("/api/v1/usuarios", json={"nome": nome, "email": email}).raise_for_status().json()
        uid = criado["id"]
        adm.post(f"/api/v1/equipes/{equipes[equipe]}/membros", json={"usuario_id": uid}).raise_for_status()
        primeiro_acesso(a.url, email, criado["senha_inicial"], senha)
        (a.segredos / f"{chave}_senha.txt").write_text(senha, encoding="utf-8")
        contas[chave] = (email, senha)
    ana = sessao(a.url, *contas["ana"])
    for nome, fabrica in (("Petição.pdf", sinteticos.peticao), ("Anexo 1.pdf", sinteticos.anexo),
                          ("Anexo com tarja falsa.pdf", sinteticos.anexo_tarja_falsa),
                          ("Anexo com marcação pendente.pdf", sinteticos.anexo_marca_pendente),
                          ("Anexo com tarja aplicada.pdf", sinteticos.anexo_tarja_aplicada)):
        ana.post("/api/v1/arquivos", files={"arquivo": (nome, fabrica(), "application/pdf")}).raise_for_status()
    print("demonstração preparada: contas ana/bruno (senhas em", a.segredos, "), 2 equipes, 5 PDFs sintéticos da Ana")


if __name__ == "__main__":
    main()
