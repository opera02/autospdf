"""Correções da auditoria de segurança, achados de menor gravidade: exportação, registros, escopos e documentação da API.

Cada teste reproduz um achado confirmado; o número do achado fica no relatório da auditoria, fora do repositório.
"""

from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from autospdf import sinteticos
from test_z_auditoria_acesso import _chave, _conta, _doc

RAIZ = Path(__file__).resolve().parents[2]
WEB = RAIZ / "plataforma" / "autospdf" / "web"


def test_exportacao_csv_nao_carrega_formula(app, admin):
    """O identificador vem do endereço pedido: uma planilha executaria o que começa com = + - @."""
    u = _conta(app, admin, "formula")
    assert u.get("/api/v1/arquivos/=HYPERLINK(1)").status_code == 404
    r = admin.get("/api/v1/auditoria/exportar?formato=csv")
    linhas = list(csv.DictReader(io.StringIO(r.text)))
    achadas = [x for x in linhas if "HYPERLINK" in x["objeto_id"]]
    assert achadas and all(x["objeto_id"] == "'=HYPERLINK(1)" for x in achadas)
    assert not [v for x in linhas for v in x.values() if v and v[0] in "=+-@\t\r"]


def test_recusa_do_assistente_entra_na_auditoria(app, admin):
    u = _conta(app, admin, "recusa")
    _, h = _chave(u, "comentar")
    r = TestClient(app).post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                      "params": {"name": "listar_arquivos", "arguments": {}}})
    assert "sem_permissao" in r.text
    regs = [x for x in admin.get("/api/v1/auditoria?limite=50").json()["registros"] if x["acao"] == "mcp.listar_arquivos"]
    assert regs and regs[0]["resultado"] == "negado" and regs[0]["canal"] == "mcp"


@pytest.mark.parametrize("metodo,caminho", [
    ("GET", "/api/v1/trabalhos"), ("GET", "/api/v1/trabalhos/00000000-0000-0000-0000-000000000000"),
    ("GET", "/api/v1/lotes/00000000-0000-0000-0000-000000000000"),
    ("POST", "/api/v1/trabalhos/00000000-0000-0000-0000-000000000000/cancelar"),
    ("DELETE", "/api/v1/integracoes/nextcloud/conexao"), ("DELETE", "/api/v1/integracoes/google/conexao"),
    ("DELETE", "/api/v1/envios-celular/00000000-0000-0000-0000-000000000000"),
    ("GET", "/api/v1/envios-celular/00000000-0000-0000-0000-000000000000"),
    ("GET", "/api/v1/certificados"), ("GET", "/api/v1/auditoria")])
def test_chave_so_de_comentar_nao_alcanca_o_resto_da_conta(app, admin, metodo, caminho):
    u = _conta(app, admin, "estreita")
    _, h = _chave(u, "comentar")
    r = TestClient(app).request(metodo, caminho, headers=h)
    assert r.status_code == 403, (r.status_code, r.text)


def test_nome_do_documento_some_do_pedido_quando_o_acesso_acaba(app, admin, estado):
    dono, sig = _conta(app, admin, "dono"), _conta(app, admin, "assina")
    d = _doc(dono, "Contrato reservado.pdf")
    comp = dono.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos",
                     json={"tipo": "usuario", "alvo_id": sig.id, "papel": "leitor", "confirmar_sem_verificacao": True})
    assert comp.status_code == 201, comp.text
    pd = dono.post(f"/api/v1/arquivos/{d['id']}/pedidos-assinatura", json={"signatarios": [sig.id], "mensagem": "Assine, por favor."})
    assert pd.status_code == 201, pd.text
    pid = pd.json()["id"]
    assert sig.get(f"/api/v1/pedidos-assinatura/{pid}").json()["documento_nome"] == "Contrato reservado.pdf"
    with estado.banco.conexao() as c:
        c.execute("UPDATE compartilhamentos SET revogado_em = now() WHERE documento_id::text = %s", (d["id"],))
    for resposta in (sig.get(f"/api/v1/pedidos-assinatura/{pid}").json(), sig.get("/api/v1/pedidos-assinatura").json()["pedidos"][0]):
        assert resposta["documento_nome"] is None and resposta["mensagem"] == "", resposta
    assert dono.get(f"/api/v1/pedidos-assinatura/{pid}").json()["documento_nome"] == "Contrato reservado.pdf"


def test_pagina_da_documentacao_nao_roda_com_a_sessao(app):
    """O Swagger vem de um CDN: roda numa origem isolada, sem cookies nem acesso à API, com a versão e o hash fixados."""
    r = TestClient(app).get("/api/docs")
    politica = r.headers["content-security-policy"]
    sandbox = next(x for x in politica.split(";") if x.strip().startswith("sandbox"))
    assert "allow-same-origin" not in sandbox and "connect-src" not in politica and "default-src 'none'" in politica
    for marca in re.findall(r"<(?:script|link)[^>]+cdn[^>]+>", r.text):
        assert 'integrity="sha' in marca and re.search(r"@\d+\.\d+\.\d+/", marca), marca
    assert "/api/v1/arquivos" in r.text and "</script><script>alert" not in r.text


@pytest.mark.parametrize("arquivo", ["Caddyfile", "Caddyfile.conjunto"])
@pytest.mark.parametrize("uri,limpa", [
    ("/l/segredo123", "/l/***"), ("/m/segredo123", "/m/***"), ("/api/v1/celular/segredo123", "/api/v1/celular/***"),
    ("/api/v1/celular/segredo123/arquivos?x=1", "/api/v1/celular/***"), ("/api/v1/arquivos?nome=Maria", "/api/v1/arquivos?***"),
    ("/api/v1/arquivos", "/api/v1/arquivos")])
def test_registro_do_proxy_esconde_os_tokens_do_endereco(arquivo, uri, limpa):
    linha = next(x for x in (RAIZ / "implantacao" / arquivo).read_text(encoding="utf-8").splitlines() if "request>uri regexp" in x)
    _, _, padrao, troca = linha.split()
    assert re.sub(padrao, re.sub(r"\$\{(\d)\}", r"\\g<\1>", troca), uri) == limpa


def test_areas_desenhadas_valem_so_para_a_mesma_versao():
    """Área a tarjar marcada na versão 1 e aplicada na versão 2 cobriria o lugar errado."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node não encontrado")
    roteiro = """
      globalThis.window = {}; globalThis.document = { cookie: "", querySelector: () => null, addEventListener() {} };
      const { recusaDasAreas } = await import(process.argv[1] + "base.js");
      const areas = { regioesDoc: "d1", regioesVersao: "v1" };
      const caso = (s) => recusaDasAreas(areas, s, "As áreas") ? "recusa" : "aceita";
      console.log([caso({ documento_id: "d1", versao_id: "v1" }), caso({ documento_id: "d1", versao_id: "v2" }),
                   caso({ documento_id: "d2", versao_id: "v1" }), caso(undefined)].join(" "));
      process.exit(0);"""
    r = subprocess.run([node, "--input-type=module", "-e", roteiro, WEB.as_uri() + "/"], capture_output=True, encoding="utf-8", timeout=60)
    assert r.stdout.split() == ["aceita", "recusa", "recusa", "aceita"], r.stderr
    assert sinteticos is not None


def test_desfazer_login_unico_encerra_o_que_a_pessoa_errada_abriu(app, admin, estado):
    u = _conta(app, admin, "ligada")
    _, h = _chave(u, "arquivos:ler")
    with estado.banco.conexao() as c:
        c.execute("""INSERT INTO identidades_sso (usuario_id, protocolo, emissor, sujeito)
                     VALUES (%s, 'oidc', 'https://provedor.teste', %s)""", (u.id, "sub-" + str(u.id)))
    assert u.get("/api/v1/eu").status_code == 200 and TestClient(app).get("/api/v1/arquivos", headers=h).status_code == 200
    r = admin.delete(f"/api/v1/usuarios/{u.id}/login-unico")
    assert r.status_code == 200 and r.json()["removidas"] == 1, r.text
    assert u.get("/api/v1/eu").status_code == 401
    assert TestClient(app).get("/api/v1/arquivos", headers=h).status_code == 401


def test_cabecalho_host_nao_muda_a_rota_conferida(app, admin):
    """A senha provisória só abre as rotas de troca; a chave de métricas, só as métricas. O Host é escolhido por quem chama."""
    nova = admin.post("/api/v1/usuarios", json={"nome": "Provisória", "email": "provisoria.host@teste.local"}).json()
    c = TestClient(app)
    assert c.post("/api/v1/sessao", json={"email": "provisoria.host@teste.local", "senha": nova["senha_inicial"]}).status_code == 200
    assert c.get("/api/v1/arquivos").status_code == 403
    for host in ("h/api/v1/eu?", "h/api/v1/eu/senha?", "h/api/v1/sessao?"):
        assert c.get("/api/v1/arquivos", headers={"Host": host}).status_code in (400, 403), host
    r = admin.post("/api/v1/chaves-api", json={"nome": "monitor", "escopos": ["metricas"]})
    h = {"Authorization": "Bearer " + r.json()["chave"]}
    assert TestClient(app).get("/api/v1/eu", headers={**h, "Host": "h/api/v1/metricas?"}).status_code in (400, 403)


@pytest.mark.parametrize("nome", ["contrato\u202efdp.exe", "a\u2066b\u2069.pdf", "x\u200fy.pdf", "linha\u2028nova.pdf"])
def test_nomes_nao_levam_controles_de_direcao(nome):
    from autospdf import servicos
    for limpo in (servicos.nome_seguro(nome), servicos.nome_seguro_arquivo(nome)):
        assert not re.search("[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069\u2028\u2029]", limpo), ascii(limpo)
    assert servicos.nome_seguro("Petição 👩\u200d⚖️.pdf") == "Petição 👩\u200d⚖️.pdf"


def test_nome_de_anexo_na_lista_nao_leva_controles_de_direcao():
    from types import SimpleNamespace
    from autospdf import anexos
    a = SimpleNamespace(alternative_name="nota\u202efdp.exe", name="n")
    assert anexos._nome(a) == "notafdp.exe"


def test_sugestao_de_campos_nao_procura_o_nome_livre_do_zero():
    """1.500 campos com o mesmo nome de base e 300 lacunas: antes, 300 x 1.500 tentativas."""
    from autospdf import formularios


    nomes = {"Campo"} | {f"Campo {i}" for i in range(2, 1501)}
    consultas = []

    class Nomes(set):
        def __contains__(self, x):
            consultas.append(x)
            return super().__contains__(x)

    livres = formularios.NomesLivres(Nomes(nomes))
    saida = [livres.novo("Campo") for _ in range(300)]
    assert saida[0] == "Campo 1501" and len(set(saida)) == 300 and len(consultas) < 3000


def test_bloqueio_de_login_nao_revela_se_a_conta_existe(app, admin, monkeypatch):
    """Conta bloqueada, senha errada e conta inexistente respondem igual e fazem o mesmo trabalho com a senha."""
    from autospdf import contas, seguranca
    u = _conta(app, admin, "existe")
    c, vistas = TestClient(app), []
    monkeypatch.setattr(app.state.st["e"], "limite_login", contas.LimiteLogin(maximo_origem=100, maximo_global=100))
    original = seguranca.conferir_senha
    monkeypatch.setattr(seguranca, "conferir_senha", lambda h, s: vistas.append(1) or original(h, s))

    def tentar(email, senha):
        r = c.post("/api/v1/sessao", json={"email": email, "senha": senha})
        return r.status_code, r.json()

    da_conta = [tentar(u.email, "senha-errada-123") for _ in range(7)] + [tentar(u.email, u.senha)]
    de_ninguem = [tentar("nao.existe@teste.local", "senha-errada-123") for _ in range(8)]
    assert da_conta == de_ninguem and da_conta[0][0] == 401 and len(vistas) == 16
    assert "15 minutos" in da_conta[0][1]["erro"]["mensagem"]
    assert admin.get("/api/v1/auditoria?limite=30").json()["registros"][0]["acao"]   # o motivo real fica só na auditoria


def test_login_inexistente_para_antes_do_banco_argon2_e_auditoria(app, estado, monkeypatch):
    """As janelas por origem e global recusam cedo e mantêm a resposta uniforme sem crescer a auditoria."""
    from autospdf import contas, seguranca
    monkeypatch.setattr(estado, "limite_login", contas.LimiteLogin(maximo_origem=2, maximo_global=4))
    conferidas = []
    monkeypatch.setattr(seguranca, "conferir_senha", lambda h, s: conferidas.append(h) or False)

    def auditorias():
        with estado.banco.conexao() as c:
            return c.execute("SELECT count(*) AS n FROM auditoria WHERE acao = 'sessao.entrar'").fetchone()["n"]

    antes = auditorias()
    c = TestClient(app)
    respostas = [c.post("/api/v1/sessao", json={"email": "ninguem@teste.local", "senha": "errada-errada"}) for _ in range(6)]
    assert all(r.status_code == 401 and r.json() == respostas[0].json() for r in respostas)
    assert len(conferidas) == 2 and auditorias() - antes == 2   # as quatro recusas excedentes não chegam aos três recursos

    global_ = contas.LimiteLogin(maximo_origem=2, maximo_global=3)
    permitidas = []
    for endereco in ("198.51.100.1", "198.51.100.2", "198.51.100.3", "198.51.100.4"):
        with global_.tentativa(endereco) as tentativa:
            permitidas.append(bool(tentativa))
    assert permitidas == [True, True, True, False]   # trocar a origem não contorna o teto global


def test_login_valido_nao_gasta_franquia(app, estado, admin, monkeypatch):
    """O sucesso libera a reserva para logins legítimos seguintes da mesma origem."""
    from autospdf import contas
    u = _conta(app, admin, "login-valido")
    monkeypatch.setattr(estado, "limite_login", contas.LimiteLogin(maximo_origem=1, maximo_global=1))
    for _ in range(2):
        r = TestClient(app).post("/api/v1/sessao", json={"email": u.email, "senha": u.senha})
        assert r.status_code == 200


def test_login_concorrente_deixa_conexao_para_pedido_autenticado(app, estado, admin, monkeypatch):
    """Só uma conferência de senha ocupa recursos; outra origem é recusada antes do banco."""
    from autospdf import contas, seguranca
    monkeypatch.setattr(estado, "limite_login", contas.LimiteLogin(maximo_origem=100, maximo_global=100, simultaneos=1))
    entrou, soltar, conferidas = threading.Event(), threading.Event(), []

    def conferir(hash_, senha):
        conferidas.append(hash_)
        entrou.set()
        assert soltar.wait(5)
        return False

    monkeypatch.setattr(seguranca, "conferir_senha", conferir)
    primeira = []
    abuso = TestClient(app)
    fio = threading.Thread(target=lambda: primeira.append(abuso.post(
        "/api/v1/sessao", json={"email": "ninguem-lento@teste.local", "senha": "errada-errada"})), daemon=True)
    fio.start()
    assert entrou.wait(5)
    try:
        recusada = TestClient(app).post(
            "/api/v1/sessao", json={"email": "ninguem-2@teste.local", "senha": "errada-errada"})
        assert recusada.status_code == 401
        assert admin.get("/api/v1/usuarios").status_code == 200   # usa o banco enquanto o Argon2 simulado está preso
    finally:
        soltar.set()
        fio.join(5)
    assert primeira[0].status_code == 401 and len(conferidas) == 1
