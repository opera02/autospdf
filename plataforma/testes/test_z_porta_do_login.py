"""Tentativas de login de quem não tem conta não esgotam a plataforma, e também não trancam quem tem (ADR 72)."""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from autospdf import contas as regras
from autospdf import seguranca
from test_z_auditoria_acesso import _conta

OUTRO = ("198.51.100.7", 40000)


@pytest.fixture()
def porta(estado, monkeypatch):
    """Vagas e contagem novas, para um teste não herdar as tentativas de outro."""
    def montar(**k):
        monkeypatch.setattr(estado, "vagas_senha", regras.VagasSenha(**k))
        monkeypatch.setattr(estado, "falhas_login", regras.Repeticoes())
    montar()
    return montar


def _entrar(app, email, senha="senha-errada-123", cliente=("203.0.113.5", 40000)):
    return TestClient(app, client=cliente).post("/api/v1/sessao", json={"email": email, "senha": senha})


def test_senha_e_conferida_sem_ocupar_conexao_do_banco(app, estado, porta, monkeypatch):
    livres, original = [], seguranca.conferir_senha

    def conferir(h, s):
        d = estado.banco.pool.get_stats()
        livres.append(d["pool_size"] - d["pool_available"])
        return original(h, s)

    monkeypatch.setattr(seguranca, "conferir_senha", conferir)
    assert _entrar(app, "ninguem@teste.local").status_code == 401
    assert livres == [0]


def test_enxurrada_de_um_endereco_nao_passa_das_vagas_nem_fecha_a_porta_para_os_outros(app, admin, porta, monkeypatch):
    u = _conta(app, admin, "trabalhando")
    porta(simultaneas=2, fila=8, por_origem=3, espera_s=5)
    agora, maximo, trava, original = [0], [0], threading.Lock(), seguranca.conferir_senha

    def devagar(h, s):
        with trava:
            agora[0] += 1
            maximo[0] = max(maximo[0], agora[0])
        time.sleep(0.4)
        try:
            return original(h, s)
        finally:
            with trava:
                agora[0] -= 1

    monkeypatch.setattr(seguranca, "conferir_senha", devagar)
    saidas: list = []
    ts = [threading.Thread(target=lambda i=i: saidas.append(_entrar(app, f"ninguem{i}@teste.local"))) for i in range(12)]
    [t.start() for t in ts]
    time.sleep(0.2)
    r = _entrar(app, u.email, u.senha, cliente=OUTRO)   # no meio da enxurrada, de outro endereço
    [t.join(20) for t in ts]
    assert r.status_code == 200, r.text
    assert maximo[0] == 2
    por = [x.status_code for x in saidas]
    assert set(por) == {401, 503} and por.count(401) >= 3
    recusa = next(x for x in saidas if x.status_code == 503).json()["erro"]
    assert recusa["codigo"] == "servidor_ocupado" and "instantes" in recusa["mensagem"]


def test_pessoas_do_mesmo_endereco_entram_juntas(app, admin, porta):
    pessoas = [_conta(app, admin, f"colega{i}") for i in range(5)]
    saidas: list[int] = []
    ts = [threading.Thread(target=lambda u=u: saidas.append(_entrar(app, u.email, u.senha).status_code)) for u in pessoas]
    [t.start() for t in ts]
    [t.join(20) for t in ts]
    assert saidas == [200] * 5


def test_muitas_falhas_nao_trancam_o_endereco_e_somam_na_auditoria(app, admin, estado, porta, monkeypatch):
    u = _conta(app, admin, "mesmo-endereco")
    relogio = [1000.0]
    monkeypatch.setattr(estado, "falhas_login", regras.Repeticoes(por_origem=3, no_total=100, relogio=lambda: relogio[0]))

    def registros():
        return estado.banco.consultar("SELECT objeto_id, detalhe FROM auditoria WHERE acao = 'sessao.entrar' AND id > %s ORDER BY id", (marco,))

    marco = estado.banco.um("SELECT max(id) AS n FROM auditoria")["n"]
    for i in range(10):
        assert _entrar(app, f"ninguem{i}@teste.local").status_code == 401
    # as 3 primeiras uma a uma; a 4ª abre a soma; as outras esperam o próximo minuto
    assert [r["detalhe"].get("tentativas_somadas") for r in registros()] == [None, None, None, 1]
    assert _entrar(app, u.email, u.senha).status_code == 200   # a senha certa continua entrando do mesmo endereço
    relogio[0] += 61
    assert _entrar(app, "ninguem@teste.local").status_code == 401
    assert registros()[-1]["detalhe"] == {"motivo": "credenciais", "tentativas_somadas": 7} and registros()[-1]["objeto_id"] is None


def test_conta_bloqueada_tambem_entra_na_soma_mas_a_falha_que_conta_nao(app, admin, estado, porta, monkeypatch):
    u = _conta(app, admin, "alvo")
    monkeypatch.setattr(estado, "falhas_login", regras.Repeticoes(por_origem=2, no_total=100, relogio=lambda: 1000.0))
    marco = estado.banco.um("SELECT max(id) AS n FROM auditoria")["n"]
    for _ in range(12):
        assert _entrar(app, u.email).status_code == 401
    rs = estado.banco.consultar("SELECT resultado, detalhe FROM auditoria WHERE acao = 'sessao.entrar' AND id > %s ORDER BY id", (marco,))
    assert [r["detalhe"]["motivo"] for r in rs] == ["credenciais"] * 5 + ["bloqueado"] * 3
    assert rs[-1]["detalhe"]["tentativas_somadas"] == 1


def test_a_ultima_rajada_tambem_fica_na_auditoria(app, estado, porta, monkeypatch):
    """Quem para depois de muitas tentativas não pode deixar só um "1": a sobra é gravada sem esperar outra tentativa."""
    relogio = [1000.0]
    for nome in ("falhas_login", "negacoes_anonimas"):
        monkeypatch.setattr(estado, nome, regras.Repeticoes(por_origem=1, no_total=100, relogio=lambda: relogio[0]))
    marco = estado.banco.um("SELECT max(id) AS n FROM auditoria")["n"]
    for i in range(9):
        assert _entrar(app, f"rajada{i}@teste.local").status_code == 401
        assert TestClient(app).get(f"/l/{'y' * 40}{i}").status_code == 404

    def somas():
        return [(r["acao"], r["resultado"], r["ator_tipo"], r["detalhe"]["tentativas_somadas"]) for r in estado.banco.consultar(
            "SELECT * FROM auditoria WHERE id > %s AND detalhe ? 'tentativas_somadas' ORDER BY id", (marco,))]

    antes = somas()
    assert sorted(antes)[0][0] == "link.baixar" and [s[3] for s in antes] == [1, 1]
    estado.registrar_somas()
    assert somas() == antes   # ainda dentro do minuto: espera
    relogio[0] += 61
    estado.registrar_somas()
    assert somas()[2:] == [("sessao.entrar", "falha", "anonimo", 7), ("link.baixar", "negado", "anonimo", 7)]
    relogio[0] += 61
    estado.registrar_somas()
    assert len(somas()) == 4


def test_cada_acao_tem_a_propria_soma():
    f = regras.Repeticoes(por_origem=0, no_total=0, relogio=lambda: 0.0)
    assert [f.anotar("192.0.2.1", a) for a in ("a", "b", "a", "b", "b")] == [{"tentativas_somadas": 1}] * 2 + [None] * 3
    assert f.vencidas() == [] and sorted(f.vencidas(todas=True)) == [("a", 1), ("b", 2)] and f.vencidas(todas=True) == []


def test_o_sinal_de_vida_e_o_desligamento_gravam_as_somas():
    import threading

    from autospdf import servidores

    class No:
        sinal_s, encerrado = 0.01, False

        def sinal(self):
            raise RuntimeError("banco fora do ar")

        def encerrar(self):
            self.encerrado = True

    chamadas, parar, no = [], threading.Event(), No()

    def tarefa(fim):
        chamadas.append(fim)
        if len(chamadas) == 2:
            parar.set()
        raise RuntimeError("uma falha aqui não para o sinal")

    servidores.iniciar(no, parar, tarefa).join(10)
    assert chamadas[:2] == [False, False] and chamadas[-1] is True and no.encerrado


def test_contagem_de_falhas_tem_teto_de_enderecos_e_de_total():
    f = regras.Repeticoes(por_origem=5, no_total=10, max_origens=50, relogio=lambda: 0.0)
    notas = [f.anotar(f"2001:db8:{i:x}::1") for i in range(400)]
    assert [n for n in notas if n == {}] == [{}] * 10   # endereços diferentes a cada tentativa: vale o total
    assert notas[10] == {"tentativas_somadas": 1} and set(map(str, notas[11:])) == {"None"}
    assert len(f._por_origem) <= 50
    g = regras.Repeticoes(por_origem=1, no_total=100, relogio=lambda: 0.0)
    assert g.anotar("2001:db8::1") == {} and g.anotar("2001:db8::ffff") != {}   # a mesma rede /64 é um endereço só


def test_a_hora_da_resposta_nao_depende_do_que_foi_registrado(app, admin, estado, porta, monkeypatch):
    """Conta inexistente depois de muitas tentativas não grava nada; conta que existe grava a falha. A resposta espera igual."""
    from autospdf import app as aplicacao
    u = _conta(app, admin, "mesma-espera")
    monkeypatch.setattr(estado, "falhas_login", regras.Repeticoes(por_origem=0, no_total=0))
    monkeypatch.setattr(aplicacao, "ESPERA_APOS_FALHA_S", 0.6)
    fim, original = [], seguranca.conferir_senha

    def conferir(h, s):
        r = original(h, s)
        fim.append(time.monotonic())
        return r

    monkeypatch.setattr(seguranca, "conferir_senha", conferir)
    for email in ("ninguem@teste.local", "ninguem@teste.local", u.email):
        assert _entrar(app, email).status_code == 401
        assert 0.55 <= time.monotonic() - fim[-1] < 1.5   # o relógio do Windows anda de 15 em 15 ms


def test_a_espera_pelo_banco_nao_consome_a_hora_da_resposta(app, admin, estado, porta, monkeypatch):
    """Com o banco cheio, quem espera uma conexão espera igual; o que se grava depois dela é que não pode aparecer no tempo."""
    from contextlib import contextmanager

    from autospdf import app as aplicacao
    u = _conta(app, admin, "banco-cheio")
    monkeypatch.setattr(aplicacao, "ESPERA_APOS_FALHA_S", 0.4)
    obtida, conferindo, original, conferir = [], [], estado.banco.conexao, seguranca.conferir_senha

    def conferir_e_marcar(h, s):
        conferindo.append(threading.get_ident())
        return conferir(h, s)

    @contextmanager
    def cheio():
        # só a conexão que o pedido de login abre depois do cálculo da senha: o sinal de vida também usa o banco, noutra linha
        do_login = threading.get_ident() in conferindo
        if do_login:
            time.sleep(0.6)
        with original() as c:
            if do_login:
                obtida.append(time.monotonic())
            yield c

    monkeypatch.setattr(seguranca, "conferir_senha", conferir_e_marcar)
    monkeypatch.setattr(estado.banco, "conexao", cheio)
    for email in ("ninguem@teste.local", u.email):
        conferindo.clear()
        obtida.clear()
        assert _entrar(app, email).status_code == 401
        fim = time.monotonic()
        assert len(obtida) == 1 and fim - obtida[0] >= 0.35


def test_links_inexistentes_tambem_somam_na_auditoria(app, estado, monkeypatch):
    monkeypatch.setattr(estado, "negacoes_anonimas", regras.Repeticoes(por_origem=2, no_total=100, relogio=lambda: 1000.0))
    marco = estado.banco.um("SELECT max(id) AS n FROM auditoria")["n"]
    for i in range(8):
        assert TestClient(app).get(f"/l/{'x' * 40}{i}").status_code == 404
    rs = estado.banco.consultar("SELECT detalhe FROM auditoria WHERE ator_tipo = 'anonimo' AND id > %s ORDER BY id", (marco,))
    assert [r["detalhe"].get("tentativas_somadas") for r in rs] == [None, None, 1]


def test_senha_trocada_durante_a_conferencia_nao_abre_sessao(app, admin, porta, monkeypatch):
    """A senha antiga estava certa quando foi lida, mas a administração a redefiniu antes de a sessão ser aberta."""
    u = _conta(app, admin, "redefinida-no-meio")
    original = seguranca.conferir_senha

    def redefinida(h, s):
        certa = original(h, s)
        monkeypatch.setattr(seguranca, "conferir_senha", original)
        assert admin.post(f"/api/v1/usuarios/{u.id}/redefinir-senha").status_code == 200
        return certa

    monkeypatch.setattr(seguranca, "conferir_senha", redefinida)
    assert _entrar(app, u.email, u.senha).status_code == 401
