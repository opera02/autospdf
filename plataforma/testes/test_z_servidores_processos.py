"""Vários servidores em conjunto com processos reais (CLU-02, ADR 60): servidores web separados no mesmo banco, cada um
com a sua cópia do chaveiro; um deles só aceita TLS mútuo; outro tem o chaveiro errado e sai do balanceamento; a
rotação de chave espera todos e cada processo adota a primária nova sozinho."""
from __future__ import annotations

import os
import shutil
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from autospdf import __main__ as cli
from autospdf import tls_interno
from autospdf.armazenamento import Armazenamento, Chaveiro, DestinoLocal

PLATAFORMA = Path(__file__).resolve().parents[1]
SINAL_S = 2


def _porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Servidor:
    def __init__(self, nome: str, url_banco: str, dados: Path, chaves: Path, tmp: Path, tls: dict | None = None) -> None:
        self.nome, self.porta, self.tls = nome, _porta_livre(), tls
        env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOSPDF_")}
        env.update(AUTOSPDF_URL_BANCO=url_banco, AUTOSPDF_DIR_DADOS=str(dados), AUTOSPDF_ARQUIVO_CHAVES=str(chaves),
                   AUTOSPDF_DIR_TEMP=str(tmp / f"tmp-{nome}"), AUTOSPDF_TRABALHADORES="0", AUTOSPDF_PDFCRAFT_MODO="desativado",
                   AUTOSPDF_URL_NUCLEO="http://127.0.0.1:1", AUTOSPDF_COOKIE_SEGURO="false", AUTOSPDF_SERVIDOR_NOME=nome,
                   AUTOSPDF_SINAL_S=str(SINAL_S), AUTOSPDF_LOG="WARNING", AUTOSPDF_PORTA=str(self.porta), PYTHONUTF8="1")
        env.update(tls or {})
        self.log = tmp / f"{nome}.log"
        self.proc = subprocess.Popen([sys.executable, "-m", "autospdf", "servidor", "--host", "127.0.0.1", "--porta", str(self.porta)],
                                     cwd=PLATAFORMA, env=env, stdout=self.log.open("wb"), stderr=subprocess.STDOUT)
        self.env = env

    @property
    def url(self) -> str:
        return f"{'https' if self.tls else 'http'}://127.0.0.1:{self.porta}"

    def esperar(self, cliente: httpx.Client, prazo: float = 90) -> None:
        fim = time.monotonic() + prazo
        while time.monotonic() < fim:
            if self.proc.poll() is not None:
                raise AssertionError(f"{self.nome} saiu: {self.log.read_text(encoding='utf-8', errors='replace')[-2000:]}")
            try:
                if cliente.get(self.url + "/saude", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        raise AssertionError(f"{self.nome} não respondeu: {self.log.read_text(encoding='utf-8', errors='replace')[-2000:]}")

    def parar(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)


def _ate(condicao, prazo: float = 20.0, passo: float = 0.5):
    fim = time.monotonic() + prazo
    while time.monotonic() < fim:
        v = condicao()
        if v:
            return v
        time.sleep(passo)
    return condicao()


def test_servidores_em_processos_separados(banco_vazio, tmp_path, monkeypatch, capsys):
    url, banco = banco_vazio
    dados = tmp_path / "dados"                                  # disco compartilhado entre A e B (como um volume comum)
    arq_a, arq_b, arq_c = tmp_path / "a" / "chaves.json", tmp_path / "b" / "chaves.json", tmp_path / "c" / "chaves.json"
    for a in (arq_a, arq_b, arq_c):
        a.parent.mkdir()
    ch = Chaveiro.criar(arq_a)
    shutil.copy(arq_a, arq_b)
    Chaveiro.criar(arq_c)                                       # chaveiro de outra instalação: não serve aqui
    arm = Armazenamento(DestinoLocal(dados), ch)
    with banco.conexao() as c:
        oid = arm.gravar(c, b"%PDF-1.7 objeto do conjunto").id

    tls_dir = tmp_path / "tls"
    tls_interno.gerar(tls_dir, {"plataforma-b": ["127.0.0.1"], "proxy": ["proxy"]})
    tls_b = {"AUTOSPDF_TLS_CERTIFICADO": str(tls_dir / "plataforma-b.pem"), "AUTOSPDF_TLS_CHAVE": str(tls_dir / "plataforma-b-chave.pem"),
             "AUTOSPDF_TLS_CA": str(tls_dir / "ca.pem")}
    proxy = ssl.create_default_context(cafile=str(tls_dir / "ca.pem"))
    proxy.load_cert_chain(str(tls_dir / "proxy.pem"), str(tls_dir / "proxy-chave.pem"))
    sem_certificado = ssl.create_default_context(cafile=str(tls_dir / "ca.pem"))

    srv = [Servidor("servidor-a", url, dados, arq_a, tmp_path), Servidor("servidor-b", url, dados, arq_b, tmp_path, tls=tls_b),
           Servidor("servidor-c", url, dados, arq_c, tmp_path)]
    a, b, c_ = srv
    try:
        with httpx.Client() as http, httpx.Client(verify=proxy) as http_proxy:
            a.esperar(http), b.esperar(http_proxy), c_.esperar(http)

            # TLS mútuo: sem certificado da autoridade interna, o servidor B nem responde
            with pytest.raises((httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError)):
                with httpx.Client(verify=sem_certificado) as estranho:
                    estranho.get(b.url + "/saude", timeout=5)
            with pytest.raises((httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError)):   # HTTP sem TLS: fecha
                http.get(b.url.replace("https", "http") + "/saude", timeout=5)

            def servidores(cliente, s):
                return cliente.get(s.url + "/pronto", timeout=10).json()["componentes"]["servidores"]
            assert servidores(http, a) == "ok" and servidores(http_proxy, b) == "ok"
            assert _ate(lambda: servidores(http, c_) == "falha")          # chaveiro errado: fora do balanceamento
            with banco.conexao() as c:
                nos = {n["servidor"]: n for n in c.execute("SELECT * FROM nos").fetchall()}
                assert set(nos) == {"servidor-a", "servidor-b", "servidor-c"}
                assert {p["codigo"] for p in nos["servidor-c"]["problemas"]} >= {"chave_ausente"}

            # rotação: a chave nova chega ao A (mesmo arquivo da linha de comando) mas não ao B
            c_.parar()
            for k, v in {"URL_BANCO": url, "DIR_DADOS": str(dados), "ARQUIVO_CHAVES": str(arq_a), "SINAL_S": str(SINAL_S)}.items():
                monkeypatch.setenv(f"AUTOSPDF_{k}", v)
            assert cli.main(["rotacionar-chave", "--esperar", str(4 * SINAL_S)]) == 3
            assert "servidor-b (web)" in capsys.readouterr().out
            nova = next(k for k in Chaveiro.carregar(arq_a).chaves if k != ch.primaria)
            shutil.copy(arq_a, arq_b)                                       # o administrador copia o arquivo; B relê sozinho
            assert cli.main(["rotacionar-chave", "--ativar", nova, "--esperar", str(6 * SINAL_S)]) == 0

            def primarias():
                with banco.conexao() as c:
                    return {n["servidor"]: n["primaria"] for n in c.execute(
                        "SELECT servidor, primaria FROM nos WHERE servidor IN ('servidor-a', 'servidor-b')").fetchall()}
            assert _ate(lambda: primarias() == {"servidor-a": nova, "servidor-b": nova}), primarias()
            assert servidores(http, a) == "ok" and servidores(http_proxy, b) == "ok"
            with banco.conexao() as c:
                assert c.execute("SELECT kek_id FROM blobs WHERE id = %s", (oid,)).fetchone()["kek_id"] == nova

            # um servidor que cai sem avisar vira "sem sinal" em 3 intervalos
            b.parar()
            from autospdf import servidores as srv_mod

            def estado_b():
                with banco.conexao() as c:   # uma transação por consulta: dentro dela o now() do PostgreSQL não anda
                    return next(n for n in srv_mod.listar(c, SINAL_S * 3) if n["servidor"] == "servidor-b")["estado"]
            assert _ate(lambda: estado_b() == "sem_sinal"), estado_b()
    finally:
        for s in srv:
            s.parar()


def test_servidor_sem_chaveiro_nao_cria_outro_num_banco_em_uso(banco_vazio, tmp_path):
    url, banco = banco_vazio
    dados = tmp_path / "dados"
    ch = Chaveiro.criar(tmp_path / "original.json")
    with banco.conexao() as c:
        Armazenamento(DestinoLocal(dados), ch).gravar(c, b"%PDF-1.7 x")
    faltando = tmp_path / "novo" / "chaves.json"
    s = Servidor("servidor-novo", url, dados, faltando, tmp_path)
    try:
        assert s.proc.wait(90) != 0
        assert "copie o chaves.json" in s.log.read_text(encoding="utf-8", errors="replace")
        assert not faltando.exists()
    finally:
        s.parar()
