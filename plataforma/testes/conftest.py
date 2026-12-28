"""Infraestrutura de teste: PostgreSQL real (pgserver), núcleo Stirling compilado e pdfcraft-cli compilado.

Variáveis:
  AUTOSPDF_TESTE_NUCLEO    URL do núcleo (padrão http://127.0.0.1:8180)
  AUTOSPDF_TESTE_PDFCRAFT  caminho do pdfcraft-cli (padrão build/pdfcraft-target/release/pdfcraft-cli[.exe])
  AUTOSPDF_TESTE_PGDIR     diretório de dados do PostgreSQL de teste (padrão build/pgdata-teste)
  AUTOSPDF_TESTE_TESSERACT programa tesseract da revisão de OCR (padrão: o do PATH ou C:/Program Files/Tesseract-OCR)
  AUTOSPDF_TESTE_QPDF      programa qpdf da abertura rápida (padrão: o do PATH; sem ele, os testes com o de verdade são pulados)
  AUTOSPDF_TESTE_GS        Ghostscript da conversão para CMYK (padrão: o do PATH; sem ele, o teste com o de verdade é pulado)
  AUTOSPDF_TESTE_TRACO     conversor para preto e branco (padrão build/traco-target/release/autospdf-traco[.exe])
  AUTOSPDF_TESTE_S3=1      a sessão inteira guarda os objetos no MinIO de teste (scripts/minio_teste.py subir), com a
                           conta de política mínima e um prefixo novo por sessão (ADR 59)
Cada sessão de testes cria um banco NOVO e vazio e um diretório de dados novo.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sys
import uuid
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ / "plataforma"))

from autospdf import sinteticos  # noqa: E402
from autospdf.app import criar_app  # noqa: E402
from autospdf.config import Config  # noqa: E402

URL_NUCLEO = os.environ.get("AUTOSPDF_TESTE_NUCLEO", "http://127.0.0.1:8180")
PDFCRAFT = os.environ.get("AUTOSPDF_TESTE_PDFCRAFT", str(RAIZ / "build" / "pdfcraft-target" / "release" /
                                                         ("pdfcraft-cli.exe" if sys.platform == "win32" else "pdfcraft-cli")))
SENHA_ADMIN = "admin-" + secrets.token_urlsafe(16)
MINIO = RAIZ / "build" / "dev" / "minio-teste" / "ambiente.json"
SESSAO_S3 = f"sessao-{uuid.uuid4().hex[:10]}/"     # prefixo novo por sessão, dentro do permitido à conta da plataforma


def minio_ambiente() -> dict | None:
    """Dados do MinIO de teste (scripts/minio_teste.py subir), ou None se não estiver no ar."""
    return json.loads(MINIO.read_text(encoding="utf-8")) if MINIO.is_file() else None


def _armazenamento_da_sessao() -> dict:
    if os.environ.get("AUTOSPDF_TESTE_S3") != "1":
        return {}
    amb = minio_ambiente()
    if amb is None:
        pytest.exit("AUTOSPDF_TESTE_S3=1 exige o MinIO de teste no ar: python scripts/minio_teste.py subir", returncode=4)
    prefixo = amb["prefixo_permitido"] + SESSAO_S3
    segredo = Path(amb["plataforma"]["segredo_arquivo"])
    # também no ambiente, para os testes que passam pela linha de comando (backup, restaurar, copiar-objetos)
    os.environ.update({"AUTOSPDF_ARMAZENAMENTO": "s3", "AUTOSPDF_S3_ENDPOINT": amb["endpoint"], "AUTOSPDF_S3_BALDE": amb["balde"],
                       "AUTOSPDF_S3_REGIAO": amb["regiao"], "AUTOSPDF_S3_CHAVE_ACESSO": amb["plataforma"]["chave"],
                       "AUTOSPDF_S3_SEGREDO_ARQUIVO": str(segredo), "AUTOSPDF_S3_PREFIXO": prefixo,
                       "AUTOSPDF_S3_ENDERECOS_PRIVADOS": "true", "AUTOSPDF_S3_CA": amb["ca"]})
    return dict(armazenamento="s3", s3_endpoint=amb["endpoint"], s3_balde=amb["balde"], s3_regiao=amb["regiao"],
                s3_chave_acesso=amb["plataforma"]["chave"], s3_segredo=segredo.read_text(encoding="utf-8").strip(), s3_prefixo=prefixo,
                s3_enderecos_privados=True, s3_ca=amb["ca"])


def _tesseract() -> str:
    for c in (os.environ.get("AUTOSPDF_TESTE_TESSERACT"), shutil.which("tesseract"), r"C:\Program Files\Tesseract-OCR\tesseract.exe"):
        if c and Path(c).is_file():
            return str(Path(c).resolve())
    return ""


TESSERACT = _tesseract()
QPDF = os.environ.get("AUTOSPDF_TESTE_QPDF") or shutil.which("qpdf") or ""
TRACO = next((c for c in (os.environ.get("AUTOSPDF_TESTE_TRACO"), str(RAIZ / "build" / "traco-target" / "release" / ("autospdf-traco" + ".exe" * (sys.platform == "win32"))))
              if c and Path(c).is_file()), "")


def nucleo_ativo() -> bool:
    try:
        return httpx.get(URL_NUCLEO + "/api/v1/info/status", timeout=3).status_code == 200
    except Exception:
        return False


@pytest.fixture(scope="session")
def url_banco():
    import pgserver

    pgdir = Path(os.environ.get("AUTOSPDF_TESTE_PGDIR", RAIZ / "build" / "pgdata-teste"))
    srv = pgserver.get_server(pgdir, cleanup_mode="stop")
    base = srv.get_uri()
    nome = "autospdf_teste_" + uuid.uuid4().hex[:10]
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{nome}"')
    url = base.replace("/postgres?", f"/{nome}?") if "/postgres?" in base else base.rsplit("/", 1)[0] + "/" + nome
    yield url
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)')


@pytest.fixture(scope="session")
def config(url_banco, tmp_path_factory) -> Config:
    dados = tmp_path_factory.mktemp("dados")
    return Config(
        url_banco=url_banco, dir_dados=dados, arquivo_chaves=tmp_path_factory.mktemp("chaves") / "chaves.json",
        url_nucleo=URL_NUCLEO, pdfcraft_modo="processo", pdfcraft_cli=PDFCRAFT, url_verificador="http://127.0.0.1:1",
        url_publica="http://testserver", cookie_seguro=False, max_upload_mb=20, timeout_nucleo_s=120, timeout_pdfcraft_s=30,
        memoria_pdfcraft_mb=1024, trabalhadores=0, lease_s=60, sessao_horas=2, exigir_verificacao_link=True,
        dir_temp=dados / "tmp", tesseract=TESSERACT, qpdf=QPDF, traco=TRACO, extras={"admin_email": "admin@teste.local", "admin_senha": SENHA_ADMIN, "token_verificador": ""},
        **_armazenamento_da_sessao(),
    )


def pytest_report_header(config):
    if os.environ.get("AUTOSPDF_TESTE_S3") == "1":
        amb = minio_ambiente() or {}
        return f"armazenamento dos objetos: S3 no MinIO de teste {amb.get('endpoint', '(fora do ar)')}, balde {amb.get('balde')}, " \
               f"prefixo {amb.get('prefixo_permitido', '')}{SESSAO_S3}"
    return "armazenamento dos objetos: disco local"


@pytest.fixture()
def banco_vazio(url_banco):
    """Banco novo e vazio, com o esquema aplicado, apagado no fim do teste: (url, db.Banco)."""
    from autospdf import db

    nome = "autospdf_vazio_" + uuid.uuid4().hex[:8]
    atual = url_banco.split("?")[0].rsplit("/", 1)[1]
    base = url_banco.replace(f"/{atual}", "/postgres", 1)
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{nome}"')
    url = url_banco.replace(f"/{atual}", f"/{nome}", 1)
    db.migrar(url)
    b = db.Banco(url)
    try:
        yield url, b
    finally:
        b.fechar()
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)')


@pytest.fixture(scope="session")
def app(config):
    if not nucleo_ativo():
        pytest.skip(f"núcleo Stirling indisponível em {URL_NUCLEO}")
    if not Path(PDFCRAFT).exists():
        pytest.skip(f"pdfcraft-cli não encontrado em {PDFCRAFT}")
    a = criar_app(config, iniciar_trabalhadores=False)
    with TestClient(a) as principal:  # executa o ciclo de vida (migração, chaveiro, admin inicial)
        a.state.cliente_principal = principal
        yield a


@pytest.fixture(scope="session")
def estado(app):
    return app.state.st["e"]


@pytest.fixture(scope="session")
def executor(estado):
    return estado.executor()


class Usuario:
    """Cliente HTTP com cookie jar próprio; envia o cabeçalho CSRF como o navegador."""

    def __init__(self, app, email: str, senha: str):
        self.c = TestClient(app)
        self.email = email
        r = self.c.post("/api/v1/sessao", json={"email": email, "senha": senha})
        assert r.status_code == 200, r.text
        self.id = r.json()["usuario"]["id"]
        self.senha = senha
        if r.json()["usuario"].get("deve_trocar_senha"):  # primeiro acesso: troca a senha provisória, como na interface
            nova = "nova-" + senha
            t = self.post("/api/v1/eu/senha", json={"atual": senha, "nova": nova})
            assert t.status_code == 200, t.text
            self.senha = nova

    def _h(self, extra=None):
        h = {"X-CSRF-Token": self.c.cookies.get("autospdf_csrf", "")}
        h.update(extra or {})
        return h

    def get(self, url, **kw):
        return self.c.get(url, **kw)

    def post(self, url, **kw):
        return self.c.post(url, headers=self._h(kw.pop("headers", None)), **kw)

    def patch(self, url, **kw):
        return self.c.patch(url, headers=self._h(kw.pop("headers", None)), **kw)

    def delete(self, url, **kw):
        return self.c.delete(url, headers=self._h(kw.pop("headers", None)), **kw)

    def enviar(self, nome: str, dados: bytes):
        r = self.post("/api/v1/arquivos", files={"arquivo": (nome, dados, "application/pdf")})
        return r

    def operar(self, op: str, entradas: list[str], executor, **parametros):
        r = self.post(f"/api/v1/operacoes/{op}", json={"entradas": entradas, "parametros": parametros})
        if r.status_code != 202:
            return r, None
        executor.executar_pendentes()
        t = self.get(f"/api/v1/trabalhos/{r.json()['id']}").json()
        return r, t


@pytest.fixture(scope="session")
def admin(app):
    return Usuario(app, "admin@teste.local", SENHA_ADMIN)


@pytest.fixture(scope="session")
def contas(app, admin):
    """Ana (equipe Contencioso) e Bruno (equipe Tributário), criadas pelo administrador."""
    senhas = {}
    ids = {}
    for nome, email in (("Ana Teste", "ana@teste.local"), ("Bruno Teste", "bruno@teste.local"), ("Carla Teste", "carla@teste.local")):
        r = admin.post("/api/v1/usuarios", json={"nome": nome, "email": email})
        assert r.status_code == 201, r.text
        senhas[email] = r.json()["senha_inicial"]
        ids[email] = r.json()["id"]
    equipes = {}
    for nome in ("Contencioso", "Tributário"):
        r = admin.post("/api/v1/equipes", json={"nome": nome})
        assert r.status_code == 201, r.text
        equipes[nome] = r.json()["id"]
    for email, eq in (("ana@teste.local", "Contencioso"), ("carla@teste.local", "Contencioso"), ("bruno@teste.local", "Tributário")):
        assert admin.post(f"/api/v1/equipes/{equipes[eq]}/membros", json={"usuario_id": ids[email]}).status_code == 201
    us = {k: Usuario(app, f"{k}@teste.local", senhas[f"{k}@teste.local"]) for k in ("ana", "bruno", "carla")}
    return {**us, "equipes": equipes, "senhas": {u.email: u.senha for u in us.values()}}


@pytest.fixture(scope="session")
def pdfs():
    return {nome: f() for nome, f in sinteticos.CONJUNTO.items()}
