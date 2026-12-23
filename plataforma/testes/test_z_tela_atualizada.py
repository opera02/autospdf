"""Depois de uma atualização, o navegador não mistura arquivos antigos e novos da tela (ADR 86).

Um proxy ou uma CDN na frente pode trocar o no-cache por horas de cache. O endereço de cada arquivo muda com o conteúdo da tela."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from autospdf import app as aplicacao
from conftest import RAIZ

WEB = RAIZ / "plataforma" / "autospdf" / "web"
ARQUIVOS = sorted(f.name for f in WEB.iterdir() if f.suffix in (".js", ".css", ".svg"))


@pytest.fixture()
def anonimo(app):
    return TestClient(app)


def _enderecos(html: str) -> list[str]:
    return re.findall(r'(?:src|href)="(/web/[^"]+)"', html)


def _pasta(html: str) -> str:
    pastas = {e.rpartition("/")[0] for e in _enderecos(html)}
    assert len(pastas) == 1, pastas
    return pastas.pop()


@pytest.mark.parametrize("pagina, arquivos", [("/", {"app.js", "tema.js", "tokens.css", "estilo.css"}), ("/m/qualquer", {"celular.js", "tema.js", "tokens.css", "celular.css"}),
                                              ("/api/v1/integracoes/google/retorno", {"tokens.css", "estilo.css"})])
def test_a_pagina_pede_os_arquivos_pela_versao(anonimo, pagina, arquivos):
    html = anonimo.get(pagina).text
    assert re.fullmatch(r"/web/[0-9a-f]{12}", _pasta(html))
    assert arquivos <= {e.rpartition("/")[2] for e in _enderecos(html)}


def test_todo_arquivo_sai_no_endereco_da_versao(anonimo):
    pasta = _pasta(anonimo.get("/").text)
    for nome in ARQUIVOS:
        r = anonimo.get(f"{pasta}/{nome}")
        assert r.status_code == 200 and r.content == (WEB / nome).read_bytes() and r.headers["cache-control"] == "no-cache", nome


def test_os_modulos_se_importam_por_caminho_relativo():
    """É o que leva a versão da página a todos eles: um caminho absoluto traria um arquivo fora da versão."""
    for f in WEB.glob("*.js"):
        texto = f.read_text("utf-8")
        alvos = re.findall(r'^(?:import|export|\}).*\bfrom ["\']([^"\']+)["\']', texto, re.M) + re.findall(r'^import ["\']([^"\']+)', texto, re.M)
        assert alvos or "import" not in re.findall(r"^\w+", texto, re.M), f.name
        for alvo in alvos:
            assert alvo.startswith("./") and (WEB / alvo[2:]).is_file(), (f.name, alvo)
        assert "import(" not in texto, f.name


def test_a_versao_muda_com_qualquer_arquivo(tmp_path):
    (tmp_path / "app.js").write_text("1")
    (tmp_path / "base.js").write_text("2")
    antes = aplicacao._versao_da_tela(tmp_path)
    assert aplicacao._versao_da_tela(tmp_path) == antes
    (tmp_path / "base.js").write_text("3")
    depois = aplicacao._versao_da_tela(tmp_path)
    (tmp_path / "base.js").rename(tmp_path / "outro.js")
    assert len({antes, depois, aplicacao._versao_da_tela(tmp_path)}) == 3


def test_versao_de_outro_servidor_e_atendida_sem_guardar(anonimo):
    """Durante a atualização de vários servidores, a página pode vir de um e o arquivo de outro: serve, mas não fica no cache com o endereço errado."""
    r = anonimo.get("/web/000000000000/app.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("caminho", ["/web/000000000000/nada.js", "/web/000000000000/index.html", "/web/000000000000/..%2fapp.py", "/web/versao/app.js", "/web/0/app.js",
                                     "/web/000000000000/app.js/x"])
def test_endereco_estranho_nao_existe(anonimo, caminho):
    assert anonimo.get(caminho).status_code == 404


def test_o_endereco_sem_versao_continua(anonimo):
    assert anonimo.get("/web/icone.svg").status_code == 200
