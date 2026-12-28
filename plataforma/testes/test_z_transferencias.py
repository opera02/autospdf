"""Arquivos maiores que um pedido entram do Nextcloud, do Google Drive e do Microsoft e saem para eles fora do pedido, sem passar
inteiros pela memória (ADR 83)."""

from __future__ import annotations

import dataclasses
import gc
import hashlib
import threading
import time
import uuid
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from autospdf import manutencao, transferencias
from autospdf.adaptadores import nextcloud as nc_mod, nuvem
from autospdf.app import criar_app
from conftest import SENHA_ADMIN, Usuario
from nuvem_simulada import GoogleSimulado, MicrosoftSimulado, transporte
from test_c_nextcloud_auditoria import SENHA_APP, URL_NC, WebDavSimulado
from test_w_nuvens import _conectar
from test_z_auditoria_acesso import _chave, _conta
from test_z_memoria import _pdf_grande, _pico

MB = 1024 * 1024
PARTE = 1280 * 1024   # múltiplo do que o Google (256 KiB) e o Microsoft (320 KiB) exigem
PROVEDORES = ("nextcloud", "google", "microsoft")


@pytest.fixture(scope="module")
def cfg(config):
    return dataclasses.replace(config, max_upload_mb=2, max_arquivo_mb=12)


@pytest.fixture(scope="module")
def app_nuvens(cfg):
    a = criar_app(cfg, iniciar_trabalhadores=False)
    with TestClient(a):
        yield a


@pytest.fixture(scope="module")
def e(app_nuvens):
    return app_nuvens.state.st["e"]


@pytest.fixture(scope="module")
def chefe(app_nuvens):
    return Usuario(app_nuvens, "admin@teste.local", SENHA_ADMIN)


@pytest.fixture(scope="module")
def grande() -> bytes:
    return _pdf_grande(9 * MB)


@pytest.fixture(autouse=True)
def _ritmo(monkeypatch):
    for m in (nuvem, nc_mod):
        monkeypatch.setattr(m, "PARTE_ENVIO", PARTE)
        monkeypatch.setattr(m, "ESPERA_S", 0.01)
    monkeypatch.setattr(transferencias, "CONFERIR_S", 0.0)


class Nuvem:
    """Uma conta conectada a um provedor simulado, com as mesmas perguntas para os três."""

    def __init__(self, u: Usuario, provedor: str, sim, grande: bytes) -> None:
        self.u, self.provedor, self.sim = u, provedor, sim
        if provedor == "nextcloud":
            sim.arquivos["/Processos/Autos.pdf"] = grande
        elif provedor == "google":
            sim._add("arq-autos", "Autos.pdf", "application/pdf", "pasta-proc", grande)
        else:
            sim._add("me", "it-autos", "Autos.pdf", "it-proc", grande)

    def importar(self, cliente=None, nome="autos", **opcoes):
        corpo = {"caminho": f"/Processos/{nome.title()}.pdf"} if self.provedor == "nextcloud" else {
            "arquivo": ("arq-" if self.provedor == "google" else "it-") + nome}
        return (cliente or self.u).post(f"/api/v1/integracoes/{self.provedor}/importar", json=corpo | opcoes)

    def enviar(self, doc_id: str, cliente=None):
        if self.provedor == "nextcloud":
            return (cliente or self.u).post(f"/api/v1/arquivos/{doc_id}/nextcloud", json={"pasta": "/Saída", "confirmar": True})
        pasta = "pasta-proc" if self.provedor == "google" else "it-proc"
        return (cliente or self.u).post(f"/api/v1/arquivos/{doc_id}/nuvem/{self.provedor}", json={"pasta": pasta, "confirmar": True})

    def enviados(self) -> dict[str, bytes]:
        if self.provedor == "nextcloud":
            return {k.rsplit("/", 1)[1]: v for k, v in self.sim.arquivos.items() if k.startswith("/Saída/")}
        itens = self.sim.arquivos if self.provedor == "google" else self.sim.itens
        return {i["name"]: i["conteudo"] for k, i in itens.items() if "novo-" in k}

    def restos(self) -> int:
        """Sessões de envio que ficaram abertas no provedor."""
        return len({"nextcloud": lambda: self.sim.envios, "google": lambda: self.sim.sessoes_envio, "microsoft": lambda: self.sim.sessoes}[self.provedor]())


@pytest.fixture()
def nuvens_(app_nuvens, e, chefe, grande):
    ana = _conta(app_nuvens, chefe, "ana")
    dav, g, m = WebDavSimulado("ana.nc"), GoogleSimulado(), MicrosoftSimulado()
    c = e.config
    novos = {"nextcloud_url": URL_NC, "nextcloud_exportar": True, "google_client_id": g.client_id, "google_client_secret": g.client_secret, "google_exportar": True,
             "microsoft_client_id": m.client_id, "microsoft_client_secret": m.client_secret, "microsoft_locatario": m.locatario, "microsoft_exportar": True}
    antes = {k: getattr(c, k) for k in novos}
    for k, v in novos.items():
        setattr(c, k, v)
    e.transporte_nextcloud, e.transporte_nuvem = httpx.MockTransport(dav), transporte(g, m)
    try:
        r = ana.c.put("/api/v1/integracoes/nextcloud/conexao", json={"usuario": "ana.nc", "senha_app": SENHA_APP}, headers=ana._h())
        assert r.status_code == 200, r.text
        assert _conectar(ana, g, "google", "ana@exemplo.com")[2].status_code == 200
        assert _conectar(ana, m, "microsoft", "ana@contoso.com")[2].status_code == 200
        yield {"nextcloud": Nuvem(ana, "nextcloud", dav, grande), "google": Nuvem(ana, "google", g, grande), "microsoft": Nuvem(ana, "microsoft", m, grande)}
    finally:
        for k, v in antes.items():
            setattr(c, k, v)
        e.transporte_nextcloud = e.transporte_nuvem = None


@pytest.fixture(params=PROVEDORES)
def nuvem_(request, nuvens_):
    return nuvens_[request.param]


class Porta:
    """Segura a cópia no meio até o teste mandar seguir."""

    def __init__(self, a_partir_de: int = MB) -> None:
        self.chegou, self.abrir, self._de = threading.Event(), threading.Event(), a_partir_de

    def __call__(self, feito: int) -> None:
        if feito >= self._de:
            self.chegou.set()
            assert self.abrir.wait(30)


def _ate(fn, prazo=30.0):
    fim = time.monotonic() + prazo
    while time.monotonic() < fim:
        v = fn()
        if v:
            return v
        time.sleep(0.03)
    raise AssertionError("não aconteceu a tempo")


def _ver(u, tid):
    r = u.get(f"/api/v1/transferencias/{tid}")
    assert r.status_code == 200, r.text
    return r.json()


def _fim(u, tid):
    return _ate(lambda: (lambda t: t if t["estado"] != "andando" else None)(_ver(u, tid)))


def _segurar(nuv: Nuvem, monkeypatch) -> Porta:
    """O download para no meio, e o pedido desiste de esperar."""
    monkeypatch.setattr(transferencias, "ESPERA_S", 0.3)
    nuv.sim.andar = porta = Porta()
    return porta


def _segurar_envio(nuv: Nuvem, monkeypatch) -> Porta:
    monkeypatch.setattr(transferencias, "ESPERA_S", 0.3)
    porta, partes = Porta(0), []

    def antes(req):
        if req.method == "PUT":
            partes.append(1)
            if len(partes) == 3:
                porta(0)
    nuv.sim.antes = antes
    return porta


def _objetos(e) -> int:
    return e.banco.um("SELECT count(*) AS n FROM blobs")["n"]


def _doc_grande(e, u, grande, nome="Autos do processo.pdf") -> str:
    """O documento entra direto, sem passar pelo envio em partes, que tem os testes dele."""
    from autospdf import servicos
    with e.banco.conexao() as c:
        org = c.execute("SELECT organizacao_id FROM usuarios WHERE id::text = %s", (u.id,)).fetchone()["organizacao_id"]
        obj = e.arm.gravar_blocos(c, iter([grande]), len(grande), org)
        d, _ = servicos.criar_documento(c, e.arm, dono_id=uuid.UUID(u.id), nome=nome, pasta="/", dados=servicos.Gravado(obj, 2, False))
        return str(d["id"])


# ---------------------------------------------------------------------- importar
def test_importa_arquivo_maior_que_um_pedido(nuvem_, grande, e):
    r = nuvem_.importar()
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["nome"], d["versao_atual"]["tamanho"], d["versao_atual"]["sha256"]) == ("Autos.pdf", len(grande), hashlib.sha256(grande).hexdigest())
    assert d["versao_atual"]["paginas"] == 2
    assert nuvem_.u.get("/api/v1/transferencias").json() == {"transferencias": []}   # quem esperou a resposta não deixa registro
    assert e.arm.disco.usado == 0 and e.memoria.usado == 0


def test_quem_pede_escolhe_quanto_esperar(nuvem_, e):
    """A tela espera pouco, para mostrar o andamento cedo; quem não diz nada espera o tempo padrão."""
    nuvem_.sim.andar = porta = Porta()
    r = nuvem_.importar(esperar_s=0)
    assert r.status_code == 202 and r.json()["estado"] == "andando", r.text
    porta.abrir.set()
    assert _fim(nuvem_.u, r.json()["transferencia_id"])["estado"] == "concluida"
    assert nuvem_.importar(esperar_s=16).status_code == 422 and nuvem_.importar(esperar_s=-1).status_code == 422


def test_importar_nao_poe_o_arquivo_inteiro_na_memoria(nuvem_, grande):
    nuvem_.importar(nome="anexo") if nuvem_.provedor != "nextcloud" else None   # o que se carrega uma vez só fica de fora da conta
    picos = []
    while len(picos) < 3 and (not picos or picos[-1] >= len(grande) // 2):   # a conta pega também o que outra linha do processo aloca na hora
        gc.collect()
        picos.append(_pico(lambda: nuvem_.importar()))
    assert min(picos) < len(grande) // 2, picos


def test_acima_do_limite_por_arquivo_e_recusado_antes_de_baixar(nuvem_, monkeypatch, e):
    monkeypatch.setattr(e.config, "max_arquivo_mb", 5)
    baixou = []
    nuvem_.sim.andar = baixou.append
    r = nuvem_.importar()
    assert r.status_code == 413 and r.json()["erro"]["codigo"] == "arquivo_grande" and not baixou


def test_cota_e_conferida_antes_de_baixar(nuvem_, chefe, e):
    org = e.banco.um("SELECT organizacao_id AS id FROM usuarios WHERE id::text = %s", (nuvem_.u.id,))["id"]
    uso = e.banco.um("SELECT coalesce(sum(tamanho), 0) AS n FROM blobs WHERE organizacao_id = %s", (org,))["n"]
    baixou = []
    nuvem_.sim.andar = baixou.append
    e.banco.executar("UPDATE organizacoes SET cota_bytes = %s WHERE id = %s", (int(uso) + 5 * MB, org))
    try:
        r = nuvem_.importar()
    finally:
        e.banco.executar("UPDATE organizacoes SET cota_bytes = NULL WHERE id = %s", (org,))
    assert r.status_code == 507 and r.json()["erro"]["codigo"] == "cota_excedida" and not baixou


def test_o_que_demora_continua_depois_da_resposta(nuvem_, grande, monkeypatch):
    porta = _segurar(nuvem_, monkeypatch)
    r = nuvem_.importar()
    assert r.status_code == 202, r.text
    t = r.json()
    assert (t["sentido"], t["provedor"], t["nome"], t["estado"], t["tamanho"]) == ("importar", nuvem_.provedor, "Autos.pdf", "andando", len(grande))
    assert 0 < _ver(nuvem_.u, t["transferencia_id"])["feito"] < len(grande)
    assert [x["transferencia_id"] for x in nuvem_.u.get("/api/v1/transferencias").json()["transferencias"]] == [t["transferencia_id"]]
    porta.abrir.set()
    fim = _fim(nuvem_.u, t["transferencia_id"])
    assert fim["estado"] == "concluida" and fim["feito"] == len(grande) and fim["erro"] is None
    assert fim["resultado"]["versao_atual"]["sha256"] == hashlib.sha256(grande).hexdigest()
    assert nuvem_.u.get(f"/api/v1/arquivos/{fim['resultado']['id']}").status_code == 200
    # quem viu o resultado apaga o registro
    assert nuvem_.u.delete(f"/api/v1/transferencias/{t['transferencia_id']}").json() == {"ok": True, "estado": "concluida"}
    assert nuvem_.u.get("/api/v1/transferencias").json() == {"transferencias": []}


def test_cancelar_a_importacao_nao_deixa_nada(nuvem_, monkeypatch, e):
    antes = _objetos(e)
    porta = _segurar(nuvem_, monkeypatch)
    tid = nuvem_.importar().json()["transferencia_id"]
    assert nuvem_.u.delete(f"/api/v1/transferencias/{tid}").json() == {"ok": True, "estado": "andando"}
    porta.abrir.set()
    _ate(lambda: e.arm.disco.usado == 0 and not e.transferencias._aqui)
    assert _objetos(e) == antes and nuvem_.u.get(f"/api/v1/transferencias/{tid}").status_code == 404
    assert e.banco.um("SELECT count(*) AS n FROM documentos WHERE dono_id::text = %s", (nuvem_.u.id,))["n"] == 0


def test_cancelar_no_fim_vale_se_o_documento_ainda_nao_foi_gravado(nuvens_, monkeypatch, e):
    """O cancelamento e a gravação disputam a mesma linha: ou o documento existe, ou a cópia foi cancelada."""
    n, antes = nuvens_["nextcloud"], _objetos(e)
    monkeypatch.setattr(transferencias, "ESPERA_S", 0.3)
    original, porta = e.arm.gravar_blocos, Porta(0)

    def gravar(*a, **kw):
        obj = original(*a, **kw)
        porta(0)
        return obj
    monkeypatch.setattr(e.arm, "gravar_blocos", gravar)
    tid = n.importar().json()["transferencia_id"]
    assert porta.chegou.wait(10)
    n.u.delete(f"/api/v1/transferencias/{tid}")
    porta.abrir.set()
    _ate(lambda: not e.transferencias._aqui)
    assert _objetos(e) == antes
    assert e.banco.um("SELECT count(*) AS n FROM documentos WHERE dono_id::text = %s", (n.u.id,))["n"] == 0


@pytest.mark.parametrize("encerrar", ["chave revogada", "conta desativada"])
def test_quem_perdeu_o_acesso_no_meio_nao_importa(nuvens_, encerrar, app_nuvens, chefe, monkeypatch, e):
    n, antes = nuvens_["nextcloud"], _objetos(e)
    kid, h = _chave(n.u, "arquivos:escrever")
    porta = _segurar(n, monkeypatch)
    tid = n.importar(TestClient(app_nuvens, headers=h)).json()["transferencia_id"]
    r = n.u.delete(f"/api/v1/chaves-api/{kid}") if encerrar == "chave revogada" else chefe.patch(f"/api/v1/usuarios/{n.u.id}", json={"ativo": False})
    assert r.status_code == 200, r.text
    porta.abrir.set()
    fim = _ate(lambda: e.banco.um("SELECT estado, erro FROM transferencias WHERE id::text = %s AND estado <> 'andando'", (tid,)))
    assert fim["estado"] == "falhou" and fim["erro"]["codigo"] == "acesso_revogado"
    assert _objetos(e) == antes and e.arm.disco.usado == 0
    assert e.banco.um("SELECT count(*) AS n FROM documentos WHERE dono_id::text = %s", (n.u.id,))["n"] == 0


def test_queda_do_provedor_no_meio(nuvem_, monkeypatch):
    monkeypatch.setattr(transferencias, "ESPERA_S", 0.3)
    porta = Porta()

    def andar(feito):
        porta(feito)
        if feito >= MB:
            raise httpx.ReadError("conexão caiu")
    nuvem_.sim.andar = andar
    tid = nuvem_.importar().json()["transferencia_id"]
    porta.abrir.set()
    fim = _fim(nuvem_.u, tid)
    codigo = "nextcloud_indisponivel" if nuvem_.provedor == "nextcloud" else "nuvem_indisponivel"
    assert fim["estado"] == "falhou" and (fim["erro"]["status"], fim["erro"]["codigo"]) == (502, codigo) and fim["erro"]["mensagem"]


# ---------------------------------------------------------------------- de quem é, limite, servidor que caiu
def test_so_quem_pediu_ve_e_cancela(nuvens_, app_nuvens, chefe, monkeypatch):
    n = nuvens_["google"]
    bruno = _conta(app_nuvens, chefe, "bruno")
    _, h1 = _chave(n.u, "arquivos:escrever")
    _, h2 = _chave(n.u, "arquivos:escrever")
    da_chave, outra = TestClient(app_nuvens, headers=h1), TestClient(app_nuvens, headers=h2)
    porta = _segurar(n, monkeypatch)
    tid = n.importar(da_chave).json()["transferencia_id"]
    for c in (bruno, outra):   # uma chave não vê o que foi pedido por outra
        assert c.get(f"/api/v1/transferencias/{tid}").status_code == 404
        assert c.get("/api/v1/transferencias").json() == {"transferencias": []}
        assert c.delete(f"/api/v1/transferencias/{tid}").status_code in (403, 404)
    assert da_chave.get(f"/api/v1/transferencias/{tid}").status_code == 200
    assert n.u.get(f"/api/v1/transferencias/{tid}").status_code == 200   # na interface, a pessoa vê todas as dela
    porta.abrir.set()
    assert _fim(n.u, tid)["estado"] == "concluida"


def test_limite_por_pessoa_e_copia_de_servidor_que_caiu(nuvens_, monkeypatch, e, cfg):
    n = nuvens_["nextcloud"]
    porta = _segurar(n, monkeypatch)
    ids = [n.importar().json()["transferencia_id"] for _ in range(transferencias.POR_PESSOA)]
    r = n.importar()
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "transferencias_abertas"
    # sem sinal de vida, a cópia não anda mais: aparece como interrompida e não ocupa a vaga
    e.banco.executar("UPDATE transferencias SET atualizado_em = now() - interval '10 minutes' WHERE id::text = %s", (ids[0],))
    t = _ver(n.u, ids[0])
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "interrompida"
    assert n.importar().status_code == 202
    e.transferencias.sinal()   # o servidor que ainda copia dá sinal pelas dele
    assert _ver(n.u, ids[0])["estado"] == "andando"
    porta.abrir.set()
    _ate(lambda: not e.transferencias._aqui)
    e.banco.executar("UPDATE transferencias SET atualizado_em = now() - interval '2 days' WHERE id::text = %s", (ids[1],))
    assert manutencao.executar(e.banco, e.arm, cfg)["transferencias"] == 1
    assert n.u.get(f"/api/v1/transferencias/{ids[1]}").status_code == 404


def test_servidor_que_para_no_meio_avisa(cfg, chefe):
    parada = transferencias.Transferencias(None)
    parada.parar()
    with pytest.raises(transferencias.Interrompida):
        transferencias.Andamento(parada, uuid.uuid4(), lambda c: None)(0)


# ---------------------------------------------------------------------- enviar
def test_envia_em_partes_sem_sobrescrever(nuvem_, grande, e):
    did = _doc_grande(e, nuvem_.u, grande)
    for _ in range(2):
        r = nuvem_.enviar(did)
        assert r.status_code == 200, r.text
    enviados = nuvem_.enviados()
    assert all(v == grande for v in enviados.values())
    assert set(enviados) == {"nextcloud": {"Autos do processo.pdf", "Autos do processo (2).pdf"}, "google": {"Autos do processo.pdf"},
                             "microsoft": {"Autos do processo.pdf", "Autos do processo 1.pdf"}}[nuvem_.provedor]
    if nuvem_.provedor == "nextcloud":
        assert r.json()["caminho"] == "/Saída/Autos do processo (2).pdf"
        assert not any(m == "PUT" and c != "uploads" for m, c in nuvem_.sim.pedidos)
    n = e.banco.um("SELECT count(*) AS n FROM auditoria WHERE acao = %s AND objeto_id = %s", (f"integracao.{nuvem_.provedor}.exportar", r.json()["versao_id"]))
    assert n["n"] == 2


def test_enviar_nao_poe_o_arquivo_inteiro_na_memoria(nuvem_, grande, e, monkeypatch):
    did = _doc_grande(e, nuvem_.u, grande)
    maior = []

    class Leitor:
        def __init__(self, f):
            self._f = f

        def read(self, n=-1):
            maior.append(n)
            return self._f.read(n)

        def __getattr__(self, nome):
            return getattr(self._f, nome)
    direto = e.arm.direto

    @contextmanager
    def com_leitor(reg, **kw):
        with direto(reg, **kw) as f:
            yield Leitor(f)
    monkeypatch.setattr(e.arm, "direto", com_leitor)
    monkeypatch.setattr(e.arm, "carregar", lambda reg: pytest.fail("leu o arquivo inteiro"))
    assert nuvem_.enviar(did).status_code == 200
    assert maior and 0 < max(maior) <= PARTE


@pytest.mark.parametrize("quando", ["antes", "depois"])
def test_parte_que_falhou_e_repetida(nuvem_, grande, e, quando):
    """Com a parte perdida no caminho ou recebida sem a resposta voltar, o arquivo chega igual e só uma vez."""
    did, puts = _doc_grande(e, nuvem_.u, grande), []

    def falhar(req):
        if req.method == "PUT" and req.content:
            puts.append(1)
            if len(puts) in (2, 4):
                raise httpx.ReadTimeout("sem resposta")
            if len(puts) == 5:
                return httpx.Response(503)
    setattr(nuvem_.sim, quando, falhar)
    r = nuvem_.enviar(did)
    assert r.status_code == 200, r.text
    assert list(nuvem_.enviados().values()) == [grande]


def test_resposta_final_perdida_nao_duplica(nuvens_, grande, e):
    """O provedor terminou, mas um proxy cortou a espera: o Nextcloud é conferido pela pasta, e o Google pela sessão."""
    for nome, metodo in (("nextcloud", "MOVE"), ("google", "PUT")):
        n = nuvens_[nome]
        did = _doc_grande(e, n.u, grande)

        def perder(req, n=n, metodo=metodo):
            if req.method == metodo and n.enviados() and not perdidas:
                perdidas.append(1)
                return httpx.Response(504)
        perdidas: list = []
        n.sim.depois = perder
        assert n.enviar(did).status_code == 200
        assert perdidas and list(n.enviados().values()) == [grande]


def test_provedor_que_nao_volta_encerra_o_envio(nuvem_, grande, e):
    did = _doc_grande(e, nuvem_.u, grande)

    def fora(req):
        return httpx.Response(503) if req.method in ("PUT", "GET") else None
    nuvem_.sim.antes = fora
    r = nuvem_.enviar(did)
    assert r.status_code in (502, 503) and r.json()["erro"]["mensagem"]
    assert not nuvem_.enviados() and nuvem_.restos() == 0


def test_cancelar_o_envio_desfaz_a_sessao_no_provedor(nuvem_, grande, e, monkeypatch):
    did = _doc_grande(e, nuvem_.u, grande)
    porta = _segurar_envio(nuvem_, monkeypatch)
    r = nuvem_.enviar(did)
    assert r.status_code == 202, r.text
    t = r.json()
    assert (t["sentido"], t["nome"], t["tamanho"]) == ("enviar", "Autos do processo.pdf", len(grande)) and t["feito"] > 0
    assert nuvem_.u.delete(f"/api/v1/transferencias/{t['transferencia_id']}").status_code == 200
    porta.abrir.set()
    _ate(lambda: not e.transferencias._aqui)
    assert not nuvem_.enviados() and nuvem_.restos() == 0


def test_conta_desativada_no_meio_do_envio_para_o_envio(nuvens_, grande, chefe, e, monkeypatch):
    n = nuvens_["microsoft"]
    did = _doc_grande(e, n.u, grande)
    porta = _segurar_envio(n, monkeypatch)
    tid = n.enviar(did).json()["transferencia_id"]
    assert chefe.patch(f"/api/v1/usuarios/{n.u.id}", json={"ativo": False}).status_code == 200
    porta.abrir.set()
    fim = _ate(lambda: e.banco.um("SELECT estado, erro FROM transferencias WHERE id::text = %s AND estado <> 'andando'", (tid,)))
    assert fim["erro"]["codigo"] == "acesso_revogado" and not n.enviados() and n.restos() == 0


def test_envio_que_demora_termina_com_a_auditoria(nuvem_, grande, e, monkeypatch):
    did = _doc_grande(e, nuvem_.u, grande)
    porta = _segurar_envio(nuvem_, monkeypatch)
    tid = nuvem_.enviar(did).json()["transferencia_id"]
    porta.abrir.set()
    fim = _fim(nuvem_.u, tid)
    assert fim["estado"] == "concluida" and list(nuvem_.enviados().values()) == [grande]
    assert e.banco.um("SELECT count(*) AS n FROM auditoria WHERE acao = %s AND objeto_id = %s",
                      (f"integracao.{nuvem_.provedor}.exportar", fim["resultado"]["versao_id"]))["n"] == 1


def test_pasta_de_destino_que_nao_existe(nuvens_, grande, e):
    n = nuvens_["nextcloud"]
    did = _doc_grande(e, n.u, grande)
    r = n.u.post(f"/api/v1/arquivos/{did}/nextcloud", json={"pasta": "/Não existe", "confirmar": True})
    assert r.status_code == 404 and r.json()["erro"]["codigo"] == "nextcloud_nao_encontrado" and n.restos() == 0


def test_marca_dagua_na_saida_continua_valendo(nuvens_, grande, chefe, e, monkeypatch):
    """Com a marca obrigatória, o PDF passa inteiro pelo núcleo: vale o limite da memória, dito antes de começar."""
    n = nuvens_["google"]
    did = _doc_grande(e, n.u, grande)
    monkeypatch.setattr(e.memoria, "total", 8 * MB)
    try:
        assert chefe.c.put("/api/v1/politicas", json={"saida_marca_dagua": True}, headers=chefe._h()).status_code == 200
        r = n.enviar(did)
        assert r.status_code == 413 and r.json()["erro"]["codigo"] == "arquivo_grande_para_operacao" and not n.enviados()
    finally:
        chefe.c.put("/api/v1/politicas", json={"saida_marca_dagua": False}, headers=chefe._h())


def test_registro_de_copias_fica_fora_do_backup():
    from autospdf import backup
    assert "transferencias" in backup.FORA_DA_COPIA

