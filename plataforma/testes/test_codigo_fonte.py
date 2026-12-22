"""Oferta do código-fonte a quem usa a plataforma pela rede (AGPL-3.0, seção 13)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from autospdf import config as configuracao
from autospdf.app import criar_app

RAIZ = Path(__file__).resolve().parents[2]
WEB = RAIZ / "plataforma" / "autospdf" / "web"


def test_codigo_fonte_sem_login_leva_ao_endereco_configurado(config):
    cfg = replace(config, url_codigo_fonte="https://git.exemplo.org/minha-versao")
    a = criar_app(cfg, iniciar_trabalhadores=False)
    # só a rota, sem banco nem núcleo: o endereço sai da configuração e nunca do pedido
    a.state.st["e"] = SimpleNamespace(config=cfg, rastreador=SimpleNamespace(ligado=False), medidor=SimpleNamespace(http=lambda *_: None))
    r = TestClient(a).get("/codigo-fonte?url=https://outro.exemplo", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://git.exemplo.org/minha-versao"


def test_endereco_padrao_e_recusa_de_outro_esquema(monkeypatch):
    monkeypatch.delenv("AUTOSPDF_URL_CODIGO_FONTE", raising=False)
    assert configuracao.endereco_codigo_fonte() == "https://github.com/opera02/autospdf"
    monkeypatch.setenv("AUTOSPDF_URL_CODIGO_FONTE", " https://git.exemplo.org/x ")
    assert configuracao.endereco_codigo_fonte() == "https://git.exemplo.org/x"
    for ruim in ("javascript:alert(1)", "ftp://exemplo.org/x", "//exemplo.org", "https://", "https://a.b/\nSet-Cookie: x"):
        monkeypatch.setenv("AUTOSPDF_URL_CODIGO_FONTE", ruim)
        with pytest.raises(ValueError, match="AUTOSPDF_URL_CODIGO_FONTE"):
            configuracao.endereco_codigo_fonte()


def test_telas_oferecem_o_codigo_fonte():
    # entrada (sem login), envio pelo celular (sem conta) e a área da conta de quem já entrou
    assert (WEB / "index.html").read_text(encoding="utf-8").count('href="/codigo-fonte"') == 1
    assert (WEB / "celular.html").read_text(encoding="utf-8").count('href="/codigo-fonte"') == 1
    assert '"/codigo-fonte"' in (WEB / "paineis.js").read_text(encoding="utf-8")


def test_licenca_do_projeto_e_agpl():
    texto = (RAIZ / "LICENSE").read_text(encoding="utf-8")
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in texto and "Version 3, 19 November 2007" in texto
    assert 'license = { text = "AGPL-3.0-only" }' in (RAIZ / "plataforma" / "pyproject.toml").read_text(encoding="utf-8")
