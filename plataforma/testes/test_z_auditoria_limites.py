"""Correções da auditoria de segurança: tamanho do corpo antes do login, prazo, rodízio e limites da fila.

Cada teste reproduz um achado confirmado; o número do achado fica no relatório da auditoria, fora do repositório.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from fastapi.params import File

from autospdf import app as modulo_app, catalogo, limites, sinteticos, trabalhos
from autospdf.adaptadores.stirling import ErroNucleo
from test_z_auditoria_acesso import _chave, _conta, _doc

MB = 1024 * 1024


MULTIPART = b'--lim\r\nContent-Disposition: form-data; name="%s"; filename="a.pdf"\r\nContent-Type: application/pdf\r\n\r\n'


def _pedir(app, metodo: str, caminho: str, pedacos: int, cabecalhos: dict | None = None, tamanho_declarado: int | None = None,
           tipo: str = "application/json", inicio: bytes = b""):
    """Chama o aplicativo por ASGI, 256 KB por vez, sem Content-Length (salvo pedido). Devolve (status, bytes lidos)."""
    lidos, status = 0, None
    cab = [(b"host", b"testserver"), (b"content-type", tipo.encode())]
    cab += [(k.lower().encode(), v.encode()) for k, v in (cabecalhos or {}).items()]
    if tamanho_declarado is not None:
        cab.append((b"content-length", str(tamanho_declarado).encode()))
    restantes = pedacos

    async def receber():
        nonlocal lidos, restantes
        if restantes == 0:
            return {"type": "http.disconnect"}
        restantes -= 1
        lidos += 256 * 1024
        corpo = (inicio if restantes == pedacos - 1 else b"").ljust(256 * 1024, b"[")
        return {"type": "http.request", "body": corpo, "more_body": restantes > 0}

    async def enviar(m):
        nonlocal status
        if m["type"] == "http.response.start":
            status = m["status"]

    escopo = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": metodo, "path": caminho,
              "raw_path": caminho.encode(), "query_string": b"", "root_path": "", "scheme": "http", "headers": cab,
              "client": ("127.0.0.1", 1), "server": ("testserver", 80)}
    asyncio.run(app(escopo, receber, enviar))
    return status, lidos


# ------------------------------------------------------------------ corpo antes da autenticação
@pytest.mark.parametrize("caminho", ["/api/v1/sessao", "/mcp", "/scim/v2/Users", "/api/v1/operacoes/girar"])
def test_sem_credencial_o_json_grande_para_no_comeco(app, estado, monkeypatch, caminho):
    monkeypatch.setattr(estado.config, "scim_ligado", True)
    status, lidos = _pedir(app, "POST", caminho, 40)   # 10 MB
    assert status == 401, status
    assert lidos <= 2 * MB, f"leu {lidos // MB} MB antes de recusar"


@pytest.mark.parametrize("caminho,campo,esperado", [("/api/v1/arquivos", b"arquivo", 401), ("/api/v1/certificados", b"arquivo", 401),
                                                    ("/api/v1/celular/inventado/arquivos", b"arquivos", 404)])
def test_sem_credencial_o_arquivo_grande_para_no_comeco(app, caminho, campo, esperado):
    status, lidos = _pedir(app, "POST", caminho, 40, tipo="multipart/form-data; boundary=lim", inicio=MULTIPART % campo)
    assert status == esperado, status
    assert lidos <= 2 * MB, f"leu {lidos // MB} MB antes de recusar"


def test_resposta_saml_grande_para_no_comeco(app):
    status, lidos = _pedir(app, "POST", "/api/v1/sso/saml/acs", 40, tipo="application/x-www-form-urlencoded", inicio=b"SAMLResponse=")
    assert status in (401, 413) and lidos <= 2 * MB, (status, lidos)


def test_tamanho_declarado_grande_e_recusado_sem_ler_nada(app):
    status, lidos = _pedir(app, "POST", "/mcp", 40, tamanho_declarado=10 * MB)
    assert status == 413 and lidos == 0


def test_com_credencial_o_json_tem_teto_proprio(app, contas):
    _, h = _chave(contas["ana"], "arquivos:ler", "operacoes:executar")
    status, lidos = _pedir(app, "POST", "/mcp", 60, h)   # 15 MB
    assert status == 413 and lidos <= limites.JSON_AUTENTICADO + MB


def test_envio_de_arquivo_grande_continua_funcionando(app, contas, pdfs):
    dados = pdfs["anexo.pdf"].read_bytes() if hasattr(pdfs["anexo.pdf"], "read_bytes") else pdfs["anexo.pdf"]
    grande = dados + b"\n%" + b"x" * (3 * MB) + b"\n%%EOF\n"
    r = contas["ana"].enviar("Grande.pdf", grande)
    assert r.status_code == 201, r.text


def test_toda_rota_de_envio_esta_na_lista(app):
    """Rota nova que receba arquivo precisa entrar em limites.ENVIOS; sem isso ela só aceitaria corpo pequeno."""
    for rota in app.routes:
        fn = getattr(rota, "endpoint", None)
        if fn is None or not any(isinstance(p.default, File) for p in inspect.signature(fn).parameters.values()):
            continue
        exemplo = rota.path.replace("{token}", "x").replace("{documento_id}", str(uuid.uuid4()))
        assert limites.e_envio("POST", exemplo), rota.path


# ------------------------------------------------------------------ fila
@pytest.fixture()
def fila_limpa(estado):
    def limpar():
        with estado.banco.conexao() as c:
            c.execute("""UPDATE trabalhos SET estado = 'cancelado', concluido_em = now(), lease_ate = NULL
                          WHERE estado IN ('pendente', 'executando')""")
    limpar()
    yield
    limpar()


def _pedir_girar(u, versao: str):
    return u.post("/api/v1/operacoes/girar", json={"entradas": [versao], "parametros": {"angulo": "90"}})


def test_quem_pede_muito_nao_segura_a_vez_dos_outros(app, admin, estado, fila_limpa):
    muito, pouco = _conta(app, admin, "muito"), _conta(app, admin, "pouco")
    vm, vp = _doc(muito)["versao_atual"]["id"], _doc(pouco)["versao_atual"]["id"]
    for _ in range(4):
        assert _pedir_girar(muito, vm).status_code == 202
    assert _pedir_girar(pouco, vp).status_code == 202   # chegou por último
    ex = estado.executor()
    ordem = [str(ex.reivindicar()["solicitante_id"]) for _ in range(5)]
    assert ordem[0] == muito.id
    assert ordem[1] == pouco.id, "o segundo da fila deveria ser o de quem ainda não foi atendido"


def test_cada_pessoa_tem_um_limite_de_trabalhos_abertos(app, admin, estado, fila_limpa, monkeypatch):
    monkeypatch.setattr(estado.config, "max_trabalhos_abertos", 2)
    u, outro = _conta(app, admin, "cheio"), _conta(app, admin, "outro")
    v = _doc(u)["versao_atual"]["id"]
    assert _pedir_girar(u, v).status_code == 202 and _pedir_girar(u, v).status_code == 202
    r = _pedir_girar(u, v)
    assert r.status_code == 429 and r.json()["erro"]["codigo"] == "fila_cheia"
    assert _pedir_girar(outro, _doc(outro)["versao_atual"]["id"]).status_code == 202
    assert _doc(u, "Outra.pdf")["id"]   # enviar arquivo não depende da fila


def test_entradas_somadas_tem_teto(app, admin, estado, fila_limpa, monkeypatch):
    u = _conta(app, admin, "soma")
    v1, v2 = _doc(u, "A.pdf")["versao_atual"], _doc(u, "B.pdf")["versao_atual"]
    monkeypatch.setattr(estado.config, "max_entradas_mb", (v1["tamanho"] * 1.5) / MB)
    r = u.post("/api/v1/operacoes/unir", json={"entradas": [v1["id"], v2["id"]], "parametros": {}})
    assert r.status_code == 413 and r.json()["erro"]["codigo"] == "entradas_grandes"


def test_trabalho_que_passa_do_prazo_falha_e_libera_a_fila(app, admin, estado, fila_limpa, monkeypatch):
    """Comparação ou leitura que não termina: o trabalho vira falha, para de renovar o prazo e avisa o processo."""
    u = _conta(app, admin, "lento")
    v = _doc(u)["versao_atual"]["id"]
    solto, avisos = threading.Event(), []

    def demora(self, t):
        solto.wait(20)

    monkeypatch.setattr(trabalhos.Executor, "_executar", demora)
    monkeypatch.setattr(trabalhos, "prazo_total", lambda op: 1.0)
    ex = estado.executor()
    ex.ao_estourar = lambda t: avisos.append(str(t["id"]))
    tid = _pedir_girar(u, v).json()["id"]
    th = threading.Thread(target=ex.executar_um, daemon=True)
    th.start()
    try:
        fim = time.monotonic() + 10
        while time.monotonic() < fim and u.get(f"/api/v1/trabalhos/{tid}").json()["estado"] != "falhou":
            time.sleep(0.1)
        t = u.get(f"/api/v1/trabalhos/{tid}").json()
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == "tempo_excedido", t
        assert avisos == [tid]
    finally:
        solto.set()
        th.join(10)
    assert u.get(f"/api/v1/trabalhos/{tid}").json()["estado"] == "falhou"


def test_verificador_ocupado_devolve_o_trabalho_a_fila_sem_gastar_tentativa(app, admin, estado, fila_limpa, monkeypatch):
    """O PdfCraft atende um por vez: a segunda leitura de OCR espera a vez, com pausa, em vez de falhar (ela só tem uma tentativa)."""
    u = _conta(app, admin, "ocupado")
    v = _doc(u)["versao_atual"]["id"]

    def ocupado(self, t):
        raise trabalhos.ErroTrabalho("verificador_ocupado", "O serviço do PdfCraft está ocupado.")

    def linha():
        return estado.banco.um("SELECT estado, tentativas, esperar_ate, erro_codigo FROM trabalhos WHERE id = %s", (tid,))

    monkeypatch.setattr(trabalhos.Executor, "_executar", ocupado)
    tid = _pedir_girar(u, v).json()["id"]
    ex = estado.executor()
    ex.executar_um()
    assert (linha()["estado"], linha()["tentativas"]) == ("pendente", 0) and linha()["esperar_ate"] is not None
    assert ex.reivindicar() is None   # ainda na pausa
    with estado.banco.conexao() as c:
        c.execute("UPDATE trabalhos SET esperar_ate = now() - interval '1 second', iniciado_em = now() - interval '1 day' WHERE id = %s", (tid,))
    ex.executar_um()   # não espera para sempre
    assert (linha()["estado"], linha()["erro_codigo"]) == ("falhou", "verificador_ocupado")


def test_nucleo_que_caiu_e_esperado_voltar_sem_gastar_tentativa(app, admin, estado, fila_limpa, monkeypatch):
    """Ele leva quase um minuto para subir. As duas tentativas se gastavam em segundos, e o segundo trabalho grande falhava sem ter rodado."""
    u = _conta(app, admin, "nucleocaiu")
    v = _doc(u)["versao_atual"]["id"]
    codigos = ["nucleo_interrompido", *["nucleo_indisponivel"] * 4]

    def cair(self, t):
        raise ErroNucleo(codigos.pop(0), "O núcleo caiu.")

    def linha():
        return estado.banco.um("SELECT estado, tentativas, erro_codigo, esperar_ate > now() AS espera FROM trabalhos WHERE id = %s", (tid,))

    def passar(tempo: str) -> None:
        with estado.banco.conexao() as c:
            c.execute("UPDATE trabalhos SET esperar_ate = now() - interval '1 second', iniciado_em = iniciado_em - %s::interval WHERE id = %s", (tempo, tid))

    monkeypatch.setattr(trabalhos.Executor, "_executar", cair)
    tid = _pedir_girar(u, v).json()["id"]
    ex = estado.executor()
    ex.executar_um()
    assert (linha()["estado"], linha()["tentativas"]) == ("pendente", 1)   # cair no meio gasta: pode ter sido o próprio arquivo
    passar(f"{trabalhos.prazo_total(catalogo.OPERACOES['girar']) - 60} seconds")   # a primeira tentativa demorou quase o prazo dela
    for _ in range(3):
        ex.executar_um()
        assert (linha()["estado"], linha()["tentativas"], linha()["espera"]) == ("pendente", 1, True)
        assert ex.reivindicar() is None   # ainda na pausa
        passar("60 seconds")
    passar("1 day")
    ex.executar_um()   # não espera para sempre
    assert (linha()["estado"], linha()["erro_codigo"]) == ("falhou", "nucleo_indisponivel")


def test_esvaziar_espera_quem_esta_em_ordem_e_nao_o_trabalho_preso():
    """Antes de o trabalhador reiniciar, os outros trabalhos terminam; o preso não segura a saída."""
    from types import SimpleNamespace
    parar, preso = threading.Event(), threading.Event()
    execs = [SimpleNamespace(estourado=True), SimpleNamespace(estourado=False)]
    threads = [threading.Thread(target=preso.wait, args=(20,), daemon=True), threading.Thread(target=time.sleep, args=(0.8,), daemon=True)]
    for th in threads:
        th.start()
    inicio = time.monotonic()
    trabalhos.esvaziar(execs, threads, parar, limite_s=10)
    assert parar.is_set() and not threads[1].is_alive() and threads[0].is_alive()
    assert 0.5 < time.monotonic() - inicio < 5
    execs[1].estourado, lento = False, threading.Thread(target=preso.wait, args=(20,), daemon=True)
    lento.start()
    inicio = time.monotonic()
    trabalhos.esvaziar(execs, [threads[0], lento], parar, limite_s=0.6)   # nem quem está em ordem espera para sempre
    assert time.monotonic() - inicio < 5
    preso.set()


def test_prazo_total_cobre_as_etapas_de_cada_operacao():
    for op in catalogo.OPERACOES.values():
        assert trabalhos.prazo_total(op) > op.timeout_s


# ------------------------------------------------------------------ conexões do banco
def test_leitura_do_pdf_nao_prende_conexao_do_banco(app, contas, estado, monkeypatch):
    from autospdf import ferramentas_pdf
    vid = _doc(contas["ana"], f"Conexao {uuid.uuid4().hex[:6]}.pdf")["versao_atual"]["id"]
    estado.cache_info.limpar() if hasattr(estado.cache_info, "limpar") else None
    em_uso = []
    original = ferramentas_pdf.info_paginas

    def espiar(dados):
        s = estado.banco.pool.get_stats()
        em_uso.append(s["pool_size"] - s["pool_available"])
        return original(dados)

    monkeypatch.setattr(ferramentas_pdf, "info_paginas", espiar)
    monkeypatch.setattr(estado.cache_info, "obter", lambda chave: None)
    assert contas["ana"].get(f"/api/v1/versoes/{vid}/paginas").status_code == 200
    assert em_uso == [0], "o PDF foi lido com uma conexão do banco presa"


def test_cabecalhos_do_celular_ficam_iguais_com_token_invalido(app):
    r = TestClient(app).post("/api/v1/celular/inventado/arquivos", files=[("arquivos", ("a.pdf", sinteticos.peticao()))])
    assert r.status_code == 404 and r.headers["cache-control"] == "no-store"
    assert modulo_app is not None


def test_anexos_e_imagens_do_tamanho_permitido_cabem_no_corpo(app, admin):
    """Anexos vão em base64 dentro do JSON: até 15 MB de arquivos viram uns 20 MB de corpo."""
    from autospdf import anexos, limites
    assert limites.teto("POST", "/api/v1/operacoes/adicionar_anexos", 100 * MB) >= anexos.MAX_TOTAL * 4 // 3 + MB
    assert limites.teto("POST", "/api/v1/operacoes/comprimir", 100 * MB) == limites.JSON_AUTENTICADO
    assert limites.teto("GET", "/api/v1/operacoes/adicionar_anexos", 100 * MB) == limites.JSON_AUTENTICADO
