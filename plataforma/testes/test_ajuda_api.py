"""As instruções da página Chaves de API funcionam: cada exemplo é executado como está escrito, com uma chave que só tem as
permissões que o texto manda marcar."""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import Usuario
from fastapi.testclient import TestClient

from autospdf import sinteticos
from autospdf.adaptadores.stirling import Resposta

WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"
ENDERECO = "http://testserver"


@pytest.fixture(scope="module")
def exemplos() -> dict[str, str]:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node não encontrado")
    roteiro = """
import { registerHooks } from "node:module";
globalThis.window = {};
registerHooks({ load: (url, contexto, seguir) => ({ ...seguir(url, contexto), format: "module" }) });
const { exemplos } = await import(process.argv[1]);
console.log(JSON.stringify(exemplos(process.argv[2])));
"""
    r = subprocess.run([node, "--input-type=module", "-e", roteiro, (WEB / "ajuda_api.js").as_uri(), ENDERECO],
                       capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.fixture()
def chave(app, admin) -> str:
    texto = (WEB / "ajuda_api.js").read_text(encoding="utf-8")
    pedidos = re.search(r"Para os exemplos: ([\w:]+), ([\w:]+) e ([\w:]+)\.", texto).groups()
    email = f"ajuda-api-{uuid.uuid4().hex[:8]}@teste.local"
    u = Usuario(app, email, admin.post("/api/v1/usuarios", json={"nome": "Ajuda API", "email": email}).json()["senha_inicial"])
    return u.post("/api/v1/chaves-api", json={"nome": "ajuda", "escopos": list(pedidos)}).json()["chave"]


@pytest.fixture()
def trabalhar(estado, monkeypatch):
    """Roda a fila com um núcleo que devolve o próprio PDF: aqui se confere o caminho, não o OCR."""
    ex = estado.executor()
    monkeypatch.setattr(ex, "stirling", SimpleNamespace(chamar=lambda endpoint, arquivos, *a, **k: Resposta(arquivos[0][1], "application/pdf", 1)))

    def rodar(*_):
        while ex.executar_um():
            pass
    return rodar


def _curl(cliente: TestClient, comando: str, chave: str, pasta: Path):
    """O bastante do curl para os exemplos: opção desconhecida falha."""
    palavras = shlex.split(comando.replace("\\\n", " ").replace("$AUTOSPDF_CHAVE", chave))
    assert palavras.pop(0) == "curl"
    url, saida, pedido = None, None, {"headers": {}, "data": None, "files": {}}
    while palavras:
        p = palavras.pop(0)
        if p == "-H":
            nome, valor = palavras.pop(0).split(": ", 1)
            pedido["headers"][nome] = valor
        elif p == "-d":
            pedido["content"] = palavras.pop(0)
        elif p == "-o":
            saida = palavras.pop(0)
        elif p == "-F":
            nome, valor = palavras.pop(0).split("=", 1)
            if valor.startswith("@"):
                arquivo, tipo = valor[1:].split(";type=")
                pedido["files"][nome] = (arquivo, (pasta / arquivo).read_bytes(), tipo)
            else:
                pedido["data"] = {**(pedido["data"] or {}), nome: valor}
        elif not p.startswith("-"):
            url = p
        else:
            assert p in ("-sS", "-f"), p
    metodo = "POST" if "content" in pedido or pedido["files"] else "GET"
    r = cliente.request(metodo, url, **{k: v for k, v in pedido.items() if v})
    assert r.status_code < 400, (comando, r.text)
    if saida:
        (pasta / saida).write_bytes(r.content)
        return None
    return r.json()


def test_passo_a_passo_com_curl(app, exemplos, chave, trabalhar, tmp_path):
    c = TestClient(app)
    (tmp_path / "digitalizado.pdf").write_bytes(sinteticos.peticao())
    assert _curl(c, exemplos["listar"], chave, tmp_path)["total"] >= 0
    enviado = _curl(c, exemplos["enviar"], chave, tmp_path)
    assert enviado["pasta"] == "/Entrada"
    trabalho = _curl(c, exemplos["executar"].replace("ID_DA_VERSAO", enviado["versao_atual"]["id"]), chave, tmp_path)
    acompanhar = exemplos["acompanhar"].replace("ID_DO_TRABALHO", trabalho["id"])
    assert _curl(c, acompanhar, chave, tmp_path)["estado"] == "pendente"
    trabalhar()
    pronto = _curl(c, acompanhar, chave, tmp_path)
    assert pronto["estado"] == "concluido", pronto
    _curl(c, exemplos["baixar"].replace("ID_DA_VERSAO_NOVA", pronto["resultado"]["saidas"][0]["versao_id"]), chave, tmp_path)
    assert (tmp_path / "resultado.pdf").read_bytes().startswith(b"%PDF-")


def test_script_em_python(app, exemplos, chave, trabalhar, tmp_path, monkeypatch):
    c = TestClient(app)
    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(request=lambda metodo, url, timeout, **k: c.request(metodo, url, **k)))
    monkeypatch.setitem(sys.modules, "time", SimpleNamespace(sleep=trabalhar))
    monkeypatch.setenv("AUTOSPDF_CHAVE", chave)
    monkeypatch.chdir(tmp_path)
    Path("digitalizado.pdf").write_bytes(sinteticos.peticao())
    codigo = compile(exemplos["python"], "exemplo.py", "exec")
    with monkeypatch.context() as m:
        m.setenv("AUTOSPDF_CHAVE", chave[:-1] + ("a" if chave[-1] != "a" else "b"))
        with pytest.raises(SystemExit, match="Erro 401"):
            exec(codigo, {})
    exec(codigo, {})
    assert Path("resultado-1.pdf").read_bytes().startswith(b"%PDF-")


def test_configuracao_do_mcp(app, exemplos, chave):
    servidor = json.loads(exemplos["mcp"])["mcpServers"]["autospdf"]
    c = TestClient(app)
    cabecalho = {"Authorization": servidor["headers"]["Authorization"].replace("SUA_CHAVE", chave)}

    def chamar(metodo, **params):
        r = c.post(servidor["url"], headers=cabecalho, json={"jsonrpc": "2.0", "id": 1, "method": metodo, "params": params})
        assert r.status_code == 200, r.text
        return r.json()["result"]

    assert chamar("initialize")["serverInfo"]["name"] == "autospdf"
    ferramentas = {f["name"] for f in chamar("tools/list")["tools"]}
    assert ferramentas == {"listar_arquivos", "listar_operacoes", "executar_operacao", "consultar_trabalho", "situacao_tarjas"}, \
        "mudou o que o assistente pode fazer: atualize o texto de ajuda_api.js"
    assert not chamar("tools/call", name="listar_arquivos", arguments={})["isError"]


def test_instrucoes_nao_mostram_chave_de_verdade(exemplos):
    texto = (WEB / "ajuda_api.js").read_text(encoding="utf-8")
    assert "apk_" not in texto and "chave_api" not in texto
    assert all(ENDERECO in e for n, e in exemplos.items() if n != "chave")
    assert "instrucoesApi({ cartao, tabela })" in (WEB / "paineis.js").read_text(encoding="utf-8")
