"""AutosPDF atrás de um proxy que já existe (ADR 76). O comportamento é conferido em contêineres por scripts/ensaio_proxy_externo.py;
aqui, que a configuração necessária para ele não se perca."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("arquivo", ["Caddyfile", "Caddyfile.conjunto"])
def test_caddy_manda_um_endereco_so_e_conferido(arquivo):
    """A plataforma usa o primeiro endereço do cabeçalho: ele não pode ser o que o navegador declarou."""
    texto = (RAIZ / "implantacao" / arquivo).read_text(encoding="utf-8")
    assert re.search(r"^\t\ttrusted_proxies static \{\$AUTOSPDF_PROXY_EXTERNO\}$", texto, re.M)
    assert re.search(r"^\t\ttrusted_proxies_strict$", texto, re.M)
    assert re.search(r"^\t\theader_up X-Forwarded-For \{client_ip\}$", texto, re.M)


def test_por_padrao_nenhum_proxy_de_fora_e_aceito():
    compose = yaml.safe_load((RAIZ / "compose.yaml").read_text(encoding="utf-8"))
    assert compose["services"]["proxy"]["environment"]["AUTOSPDF_PROXY_EXTERNO"] == "${AUTOSPDF_PROXY_EXTERNO:-}"
    assert re.search(r"^AUTOSPDF_PROXY_EXTERNO=$", (RAIZ / ".env.example").read_text(encoding="utf-8"), re.M)


def test_guia_mostra_o_proxy_de_fora_sem_abrir_a_porta_para_a_rede():
    guia = (RAIZ / "docs" / "instalacao.md").read_text(encoding="utf-8")
    secao = guia.split("### Atrás de um proxy que já existe")[1].split("\n### ")[0]
    for trecho in ("AUTOSPDF_PROXY_EXTERNO=private_ranges", "AUTOSPDF_ENDERECO_PUBLICO=127.0.0.1", "X-Forwarded-For $remote_addr",
                   "proxy_ssl_verify on", "access_log off"):
        assert trecho in secao, trecho
    assert "$proxy_add_x_forwarded_for;" not in secao
