"""Integração Nextcloud contra uma instância real (INT-01), com TLS verificado pela CA da instância de teste.

A instância é criada por `python scripts/nextcloud_teste.py subir` (imagem oficial, volume próprio e vazio, só em
127.0.0.1) e removida por `... descer`. Sem ela no ar, o teste é pulado. Cada execução usa uma pasta nova na conta de
teste, com conteúdo sintético; nada de outras instâncias é usado."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from autospdf import sinteticos
from autospdf.adaptadores import nextcloud

AMBIENTE = Path(__file__).resolve().parents[2] / "build" / "dev" / "nextcloud-teste" / "ambiente.json"


def _ambiente() -> dict | None:
    try:
        amb = json.loads(AMBIENTE.read_text(encoding="utf-8"))
        amb["senha_app"] = Path(amb["senha_app_arquivo"]).read_text(encoding="utf-8").strip()
        httpx.get(f"{amb['url']}/status.php", verify=amb["ca"], timeout=5).raise_for_status()
        return amb
    except (OSError, ValueError, KeyError, httpx.HTTPError):
        return None


AMB = _ambiente()
pytestmark = pytest.mark.skipif(AMB is None, reason="Nextcloud de teste fora do ar (scripts/nextcloud_teste.py subir)")


@pytest.fixture()
def nuvem(estado):
    """Pasta nova na conta de teste, criada direto pelo WebDAV, e a plataforma apontada para a instância."""
    base = f"/AutosPDF-teste-{secrets.token_hex(4)}"
    dav = httpx.Client(base_url=f"{AMB['url']}/remote.php/dav/files/{quote(AMB['usuario'])}", auth=(AMB["usuario"], AMB["senha_app"]),
                       verify=AMB["ca"], timeout=30)

    def url(rel: str) -> str:
        return quote(base + rel)

    for pasta in ("", "/Processos", "/Saída"):
        assert dav.request("MKCOL", url(pasta)).status_code == 201
    arquivos = {"/Processos/Petição inicial.pdf": sinteticos.peticao(), "/Processos/Contestação – réplica.pdf": sinteticos.anexo(),
                "/Processos/notas.txt": b"texto simples"}
    for rel, dados in arquivos.items():
        assert dav.put(url(rel), content=dados).status_code == 201
    estado.config.nextcloud_url, estado.config.nextcloud_ca = AMB["url"], AMB["ca"]
    try:
        yield base, dav, url
    finally:
        estado.config.nextcloud_url, estado.config.nextcloud_ca = "", ""
        dav.request("DELETE", url(""))
        dav.close()


def test_nextcloud_real_conectar_listar_importar_exportar(contas, nuvem, estado):
    base, dav, url = nuvem
    ana = contas["ana"]
    put = lambda corpo: ana.c.put("/api/v1/integracoes/nextcloud/conexao", json=corpo, headers=ana._h())  # noqa: E731

    r = put({"usuario": AMB["usuario"], "senha_app": "senha-errada-" + secrets.token_hex(4)})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "nextcloud_credenciais", r.text
    r = put({"usuario": AMB["usuario"], "senha_app": AMB["senha_app"]})
    assert r.status_code == 200 and r.json()["conectado"] is True, r.text

    itens = ana.post("/api/v1/integracoes/nextcloud/itens", json={"caminho": base}).json()["itens"]
    assert [(i["nome"], i["tipo"]) for i in itens] == [("Processos", "pasta"), ("Saída", "pasta")]
    itens = ana.post("/api/v1/integracoes/nextcloud/itens", json={"caminho": base + "/Processos"}).json()["itens"]
    assert {i["nome"]: i["pdf"] for i in itens} == {"Contestação – réplica.pdf": True, "notas.txt": False, "Petição inicial.pdf": True}
    assert all(i["tamanho"] > 0 for i in itens if i["tipo"] == "arquivo"), itens
    assert ana.post("/api/v1/integracoes/nextcloud/itens", json={"caminho": base + "/Inexistente"}).status_code == 404

    for nome, dados in (("Petição inicial.pdf", sinteticos.peticao()), ("Contestação – réplica.pdf", sinteticos.anexo())):
        r = ana.post("/api/v1/integracoes/nextcloud/importar", json={"caminho": f"{base}/Processos/{nome}", "pasta": "/Nuvem real"})
        assert r.status_code == 201, r.text
        doc = r.json()
        assert doc["nome"] == nome and doc["versao_atual"]["origem"] == "nextcloud"
        assert ana.get(f"/api/v1/versoes/{doc['versao_atual']['id']}/conteudo").content == dados
    r = ana.post("/api/v1/integracoes/nextcloud/importar", json={"caminho": f"{base}/Processos/notas.txt"})
    assert r.status_code == 422, r.text

    # exportar: confirmação a cada envio, nunca sobrescreve (If-None-Match: * no servidor real)
    r = ana.post(f"/api/v1/arquivos/{doc['id']}/nextcloud", json={"pasta": base + "/Saída"})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "confirmacao_exigida"
    r = ana.post(f"/api/v1/arquivos/{doc['id']}/nextcloud", json={"pasta": base + "/Saída", "confirmar": True})
    assert r.status_code == 200 and r.json()["caminho"] == f"{base}/Saída/Contestação – réplica.pdf", r.text
    r = ana.post(f"/api/v1/arquivos/{doc['id']}/nextcloud", json={"pasta": base + "/Saída", "confirmar": True})
    assert r.json()["caminho"] == f"{base}/Saída/Contestação – réplica (2).pdf", r.text
    for nome in ("Contestação – réplica.pdf", "Contestação – réplica (2).pdf"):
        assert dav.get(url(f"/Saída/{nome}")).content == sinteticos.anexo()
    assert ana.post(f"/api/v1/arquivos/{doc['id']}/nextcloud", json={"pasta": base + "/Nao existe", "confirmar": True}).status_code == 404

    # o TLS é verificado: sem a CA da instância, a plataforma recusa falar com ela
    estado.config.nextcloud_ca = ""
    r = ana.post("/api/v1/integracoes/nextcloud/itens", json={"caminho": base})
    assert r.status_code >= 400 and r.json()["erro"]["codigo"] == "nextcloud_indisponivel", r.text
    estado.config.nextcloud_ca = AMB["ca"]

    assert ana.delete("/api/v1/integracoes/nextcloud/conexao").status_code == 200
    assert ana.get("/api/v1/integracoes/nextcloud").json()["conectado"] is False


def test_nextcloud_real_arquivo_maior_que_um_pedido_vai_e_volta_em_partes(contas, nuvem, estado, monkeypatch):
    """O envio em partes (uploads/, MKCOL, PUT e MOVE) contra o servidor de verdade: o arquivo chega igual, não sobrescreve e nada
    sobra na área de envios da conta (ADR 83)."""
    base, dav, url = nuvem
    ana = contas["ana"]
    grande = sinteticos.peticao() + b"\n%" + secrets.token_hex(12_500_000).encode() + b"\n%%EOF\n"   # 25 MB
    monkeypatch.setattr(estado.config, "max_upload_mb", 5)
    monkeypatch.setattr(estado.config, "max_arquivo_mb", 60)
    assert len(grande) > 2 * nextcloud.PARTE_ENVIO and len(grande) > estado.config.max_upload_bytes
    assert dav.put(url("/Processos/Volume único.pdf"), content=grande).status_code == 201
    r = ana.c.put("/api/v1/integracoes/nextcloud/conexao", json={"usuario": AMB["usuario"], "senha_app": AMB["senha_app"]}, headers=ana._h())
    assert r.status_code == 200, r.text

    r = ana.post("/api/v1/integracoes/nextcloud/importar", json={"caminho": f"{base}/Processos/Volume único.pdf"})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert ana.get(f"/api/v1/versoes/{doc['versao_atual']['id']}/conteudo").content == grande

    for nome in ("Volume único.pdf", "Volume único (2).pdf"):
        r = ana.post(f"/api/v1/arquivos/{doc['id']}/nextcloud", json={"pasta": base + "/Saída", "confirmar": True})
        assert r.status_code == 200 and r.json()["caminho"] == f"{base}/Saída/{nome}", r.text
        assert dav.get(url(f"/Saída/{nome}")).content == grande
    sobras = httpx.request("PROPFIND", f"{AMB['url']}/remote.php/dav/uploads/{quote(AMB['usuario'])}/", headers={"Depth": "1"},
                           auth=(AMB["usuario"], AMB["senha_app"]), verify=AMB["ca"], timeout=30)
    assert sobras.status_code == 207 and sobras.text.count("<d:response>") == 1, sobras.text
