"""O guia de instalação precisa funcionar como está escrito num servidor Linux limpo.

Cada caso daqui falhou de verdade num contêiner com as permissões do Linux (no Docker Desktop as pastas do Windows
aceitam tudo e o problema não aparece).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
GUIA = RAIZ / "docs" / "instalacao.md"


def _blocos_sh(texto: str) -> list[str]:
    return re.findall(r"```sh\n(.*?)```", texto, flags=re.S)


@pytest.mark.parametrize("arquivo", ["docs/instalacao.md", "docs/progresso.md"])
def test_pasta_build_e_criada_antes_de_receber_o_certificado(arquivo):
    """build/ não vem no clone, e "docker compose cp" não cria a pasta de destino."""
    blocos = [b for b in _blocos_sh((RAIZ / arquivo).read_text(encoding="utf-8")) if re.search(r"compose cp .*\./build/", b)]
    assert blocos, "nenhum bloco copia o certificado para ./build: ajuste este teste"
    for bloco in blocos:
        antes = bloco[: re.search(r"compose cp .*\./build/", bloco).start()]
        assert "mkdir -p build" in antes, bloco


def test_guia_diz_de_quem_sao_as_pastas_do_servidor():
    """Um caminho do servidor nasce do root; a plataforma roda como o usuário da imagem e não conseguiria gravar."""
    usuario = re.search(r"^USER (\d+):\d+", (RAIZ / "plataforma" / "Dockerfile").read_text(encoding="utf-8"), flags=re.M).group(1)
    secao = GUIA.read_text(encoding="utf-8").split("### Caminhos e volumes")[1].split("\n### ")[0]
    assert re.search(rf"install -d -m 700 -o {usuario} -g {usuario} ", secao)


@pytest.mark.parametrize("arquivo", ["docs/instalacao.md", "implantacao/certificados/LEIA-ME.txt"])
def test_guia_diz_de_quem_e_a_chave_do_certificado_proprio(arquivo):
    """O proxy é root sem DAC_OVERRIDE: não lê uma chave 600 que pertença a outro usuário."""
    texto = (RAIZ / arquivo).read_text(encoding="utf-8")
    assert re.search(r"install -m 600 -o root -g root \S+ implantacao/certificados/chave\.pem", texto)


def test_guia_nao_promete_healthy_para_servico_sem_verificacao():
    compose = (RAIZ / "compose.yaml").read_text(encoding="utf-8")
    proxy = compose.split("\n  proxy:\n")[1].split("\n  plataforma:\n")[0]
    assert "healthcheck" not in proxy, "o proxy ganhou verificação de saúde: atualize o guia e este teste"
    linha = next(l for l in GUIA.read_text(encoding="utf-8").splitlines() if l.startswith("docker compose ps"))
    assert "proxy" in linha
