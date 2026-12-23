"""Tetos de memória e de fila dos adaptadores: núcleo, PdfCraft, Nextcloud, descoberta OIDC e serviço verificador.

Sem banco, sem a aplicação e sem rede externa: transporte simulado, um processo filho e um servidor em 127.0.0.1.
"""

from __future__ import annotations

import os
import shutil
import socket
import sys
import threading
import time
import tracemalloc
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from autospdf import verificador
from autospdf.adaptadores import nextcloud, oidc, pdfcraft, stirling


def _em_blocos(entregues: list[int], quantos: int, tamanho: int = 1000):
    """Corpo de resposta em pedaços, que registra quantos foram realmente lidos."""
    for i in range(quantos):
        entregues.append(i)
        yield b"x" * tamanho


# ------------------------------------------------------------------ núcleo
def _nucleo(status: int, entregues: list[int], quantos: int = 1000) -> stirling.Stirling:
    st = stirling.Stirling("http://nucleo:8080")
    st._cliente = httpx.Client(transport=httpx.MockTransport(lambda pedido: httpx.Response(status, content=_em_blocos(entregues, quantos))))
    return st


def test_resposta_do_nucleo_para_no_teto(monkeypatch):
    monkeypatch.setattr(stirling, "MAX_RESPOSTA", 10_000, raising=False)
    entregues: list[int] = []
    with pytest.raises(stirling.ErroNucleo) as e:
        _nucleo(200, entregues).chamar("/api/v1/general/rotate-pdf", [("a.pdf", b"%PDF-1.7")])
    assert e.value.codigo == "resultado_excessivo" and len(entregues) <= 12


def test_resposta_de_erro_do_nucleo_tambem_tem_teto(monkeypatch):
    monkeypatch.setattr(stirling, "MAX_CORPO_ERRO", 4_000, raising=False)
    entregues: list[int] = []
    with pytest.raises(stirling.ErroNucleo) as e:
        _nucleo(500, entregues).chamar("/api/v1/general/rotate-pdf", [("a.pdf", b"%PDF-1.7")])
    assert e.value.codigo == "falha_nucleo" and e.value.status == 500 and e.value.tecnico == "x" * 300
    assert len(entregues) <= 6


def test_relatorio_de_assinaturas_para_no_teto_proprio(monkeypatch):
    monkeypatch.setattr(stirling, "MAX_RELATORIO", 10_000, raising=False)
    entregues: list[int] = []
    with pytest.raises(stirling.ErroNucleo) as e:
        _nucleo(200, entregues, 8000).validar_assinaturas(b"%PDF-1.7")
    assert e.value.codigo == "resultado_excessivo" and len(entregues) <= 12


def test_assinaturas_demais_viram_erro_e_nao_lista_cortada():
    """Uma lista cortada em silêncio esconderia assinaturas (talvez inválidas) e informaria um total menor."""
    quantas = [200]
    st = stirling.Stirling("http://nucleo:8080")
    st._cliente = httpx.Client(transport=httpx.MockTransport(lambda pedido: httpx.Response(200, json=[{"valid": True}] * quantas[0])))
    assert len(st.validar_assinaturas(b"%PDF-1.7")) == 200
    quantas[0] = 201
    with pytest.raises(stirling.ErroNucleo) as e:
        st.validar_assinaturas(b"%PDF-1.7")
    assert e.value.codigo == "assinaturas_demais" and "200" in e.value.mensagem


def test_resultado_proporcional_ao_que_foi_enviado_continua_aceito(monkeypatch):
    """A união de muitos arquivos passa do teto fixo sem ser abuso: o teto acompanha o volume enviado."""
    monkeypatch.setattr(stirling, "MAX_RESPOSTA", 1_000, raising=False)
    entregues: list[int] = []
    r = _nucleo(200, entregues, 8).chamar("/api/v1/general/merge-pdfs", [("a.pdf", b"a" * 3000), ("b.pdf", b"b" * 3000)])
    assert len(r.conteudo) == 8000


# ------------------------------------------------------------------ PdfCraft
def _componente(tmp_path, timeout_s: int = 8) -> pdfcraft.PdfCraft:
    # O Python de base, não o lançador do ambiente virtual: no Windows o lançador cria um segundo processo.
    return pdfcraft.PdfCraft(sys._base_executable, tmp_path / "tarefas", timeout_s=timeout_s)


@pytest.mark.parametrize("canal", ["stdout", "stderr"])
def test_saida_do_componente_para_no_teto(tmp_path, monkeypatch, canal):
    monkeypatch.setattr(pdfcraft, "LIMITE_SAIDA", 100_000)
    pc = _componente(tmp_path)
    # escreve 5 MiB e continua vivo: só termina antes do prazo se for encerrado ao passar do teto
    roteiro = f"import sys, time\nfor _ in range(80): sys.{canal}.buffer.write(b'x' * 65536)\nsys.{canal}.flush()\ntime.sleep(30)"
    inicio = time.monotonic()
    with pytest.raises(pdfcraft.FalhaExecucao) as e:
        pc._rodar(["-c", roteiro], b"%PDF-1.7")
    assert e.value.codigo == "saida_excessiva" and time.monotonic() - inicio < 6
    assert not pc.ultimo_dir_tarefa.exists()


def test_saida_do_componente_abaixo_do_teto_volta_inteira(tmp_path):
    roteiro = "import sys\nsys.stdout.buffer.write(b'a' * 300000)\nsys.stderr.buffer.write(b'b' * 200000)\nsys.exit(3)"
    codigo, saida, erro = _componente(tmp_path)._rodar(["-c", roteiro], None)
    assert codigo == 3 and saida == b"a" * 300000 and erro == b"b" * 200000


def test_prazo_do_componente_continua_valendo(tmp_path):
    pc = _componente(tmp_path, timeout_s=1)
    inicio = time.monotonic()
    with pytest.raises(pdfcraft.FalhaExecucao) as e:
        pc._rodar(["-c", "import time\ntime.sleep(30)"], b"%PDF-1.7")
    assert e.value.codigo == "tempo_excedido" and time.monotonic() - inicio < 6
    assert not pc.ultimo_dir_tarefa.exists()


# ------------------------------------------------------------------ Nextcloud
def test_listagem_do_nextcloud_para_no_teto(monkeypatch):
    monkeypatch.setattr(nextcloud, "MAX_RESPOSTA_LISTAGEM", 10_000)
    entregues: list[int] = []
    transporte = httpx.MockTransport(lambda pedido: httpx.Response(207, content=_em_blocos(entregues, 1000)))
    with nextcloud.Nextcloud("https://nuvem.teste.local", "ana", "senha", transporte=transporte) as nc:
        with pytest.raises(nextcloud.ErroNextcloud) as e:
            nc.listar("/")
    assert e.value.codigo == "resultado_excessivo" and len(entregues) <= 12


# ------------------------------------------------------------------ descoberta OIDC
EMISSOR = "https://sso.teste.local/realms/escritorio"
DESCOBERTA = {"issuer": EMISSOR, "authorization_endpoint": EMISSOR + "/auth", "token_endpoint": EMISSOR + "/token",
              "jwks_uri": EMISSOR + "/certs"}


def _cliente_oidc(cache: oidc.Cache, responder) -> oidc.ClienteOIDC:
    return oidc.ClienteOIDC(EMISSOR, "autospdf", "segredo", cache=cache, transporte=httpx.MockTransport(responder))


def _tentar(cliente: oidc.ClienteOIDC, resultados: list) -> None:
    try:
        resultados.append(cliente.descoberta()["issuer"])
    except oidc.ErroOIDC as erro:
        resultados.append(erro.codigo)


def test_falha_da_descoberta_e_guardada_por_pouco_tempo(monkeypatch):
    monkeypatch.setattr(oidc, "INTERVALO_FALHA_S", 0.3, raising=False)
    cache, pedidos, no_ar = oidc.Cache(), [], [False]

    def responder(pedido):
        pedidos.append(1)
        if not no_ar[0]:
            raise httpx.ConnectError("fora do ar", request=pedido)
        return httpx.Response(200, json=DESCOBERTA)

    for _ in range(5):
        with pytest.raises(oidc.ErroOIDC) as e:
            _cliente_oidc(cache, responder).descoberta()
        assert e.value.codigo == "falha_provedor"
    assert len(pedidos) == 1
    no_ar[0] = True
    time.sleep(0.4)
    assert _cliente_oidc(cache, responder).descoberta()["issuer"] == EMISSOR and len(pedidos) == 2


def test_provedor_lento_prende_uma_so_leitura(monkeypatch):
    monkeypatch.setattr(oidc, "ESPERA_DESCOBERTA_S", 0.2, raising=False)
    cache, pedidos, chegou, soltar = oidc.Cache(), [], threading.Event(), threading.Event()

    def responder(pedido):
        pedidos.append(1)
        chegou.set()
        soltar.wait(5)
        raise httpx.ReadTimeout("lento", request=pedido)

    lider_r, outros_r = [], []
    lider = threading.Thread(target=_tentar, args=(_cliente_oidc(cache, responder), lider_r), daemon=True)
    lider.start()
    assert chegou.wait(2)
    outros = [threading.Thread(target=_tentar, args=(_cliente_oidc(cache, responder), outros_r), daemon=True) for _ in range(8)]
    try:
        for t in outros:
            t.start()
        for t in outros:
            t.join(2)
        assert outros_r == ["falha_provedor"] * 8 and lider.is_alive() and len(pedidos) == 1
    finally:
        soltar.set()
        lider.join(5)
    assert lider_r == ["falha_provedor"]


def test_pedidos_simultaneos_aproveitam_a_mesma_leitura():
    cache, pedidos, chegou = oidc.Cache(), [], threading.Event()

    def responder(pedido):
        pedidos.append(1)
        chegou.set()
        time.sleep(0.3)
        return httpx.Response(200, json=DESCOBERTA)

    resultados: list = []
    fios = [threading.Thread(target=_tentar, args=(_cliente_oidc(cache, responder), resultados), daemon=True) for _ in range(6)]
    fios[0].start()
    assert chegou.wait(2)
    for t in fios[1:]:
        t.start()
    for t in fios:
        t.join(5)
    assert resultados == [EMISSOR] * 6 and len(pedidos) == 1


def test_prazo_de_conexao_com_o_provedor_e_curto():
    with _cliente_oidc(oidc.Cache(), lambda pedido: httpx.Response(200))._http() as http:
        assert http.timeout.connect <= 5 and http.timeout.read == 20


# ------------------------------------------------------------------ serviço verificador
class _ComponenteParado(pdfcraft.PdfCraft):
    """No lugar do PdfCraft: cada leitura de campos fica presa até o teste soltar."""

    def __init__(self, *a, **k):
        _ComponenteParado.chegou, _ComponenteParado.soltar = threading.Event(), threading.Event()

    def detectar_campos(self, dados):
        self.chegou.set()
        self.soltar.wait(10)
        return []


@contextmanager
def _servico(monkeypatch, componente, **ambiente):
    """O serviço verificador neste processo, com `componente` no lugar do PdfCraft."""
    token, servidores = "t" * 32, []

    class _Servidor(verificador.ThreadingHTTPServer):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            servidores.append(self)

    monkeypatch.setenv("AUTOSPDF_VERIFICADOR_TOKEN", token)
    monkeypatch.delenv("AUTOSPDF_VERIFICADOR_TOKEN_ARQUIVO", raising=False)
    for nome, valor in ambiente.items():
        monkeypatch.setenv(nome, valor)
    monkeypatch.setattr(verificador, "ThreadingHTTPServer", _Servidor)
    monkeypatch.setattr(verificador, "PdfCraft", componente)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
    url = f"http://127.0.0.1:{porta}"
    threading.Thread(target=verificador.servir, args=(porta, "127.0.0.1"), daemon=True).start()
    for _ in range(100):
        if servidores:
            break
        time.sleep(0.02)
    try:
        yield url, token
    finally:
        servidores[0].shutdown()
        servidores[0].server_close()


class _ComponenteDeDisco(pdfcraft.PdfCraft):
    """No lugar do PdfCraft: devolve o que recebeu. Os arquivos chegam e saem pelo disco."""

    def __init__(self, executavel, dir_temp, *a, **k):
        _ComponenteDeDisco.pasta = dir_temp
        dir_temp.mkdir(parents=True, exist_ok=True)

    def remover_oculto(self, dados, categorias):
        assert isinstance(dados, Path)
        saida = dados.with_name("saida.pdf")
        shutil.copyfile(dados, saida)
        return saida

    def corrigir_acessibilidade(self, dados, **pedido):
        return self.remover_oculto(dados, []), {"marcacao": "nao_pedida", "marcados": 0, "regras": {"title": "passed"}}

    def numerar_bates(self, documentos, **pedido):
        return [pdfcraft.DocumentoNumerado(d, i, i, 1) for i, d in enumerate(documentos, 1)]


def test_arquivo_grande_nao_e_copiado_na_memoria_nem_no_servico_nem_na_plataforma(monkeypatch, tmp_path):
    """Serviço e cliente juntos, neste processo: além do que já existia, só o resultado, uma vez."""
    pdf = b"%PDF-1.7" + os.urandom(30 * 1024 * 1024)
    with _servico(monkeypatch, _ComponenteDeDisco, AUTOSPDF_DIR_TEMP=str(tmp_path / "v"), AUTOSPDF_MAX_UPLOAD_MB="2", AUTOSPDF_MAX_ARQUIVO_MB="60") as (url, token):
        cli = verificador.ClienteVerificador(url, token, timeout_s=30)
        for pedir in (lambda: cli.remover_oculto(pdf, ["metadata"]), lambda: cli.numerar_bates([pdf], prefixo="", sufixo="", digitos=4, inicio=1)[0].dados,
                      lambda: cli.corrigir_acessibilidade(pdf, titulo="T", idioma="pt-BR", ordem_tabulacao=True, marcar_texto=False)[0]):
            tracemalloc.start()
            try:
                igual = pedir() == pdf
                pico = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            assert igual and pico < 1.4 * len(pdf), pico / len(pdf)
            assert list(_ComponenteDeDisco.pasta.iterdir()) == []   # a resposta só termina depois de o serviço apagar tudo


def test_pedido_fora_do_contrato_nao_deixa_arquivo_no_servico(monkeypatch, tmp_path):
    with _servico(monkeypatch, _ComponenteDeDisco, AUTOSPDF_DIR_TEMP=str(tmp_path / "v")) as (url, token):
        bom = verificador.empacotar({"categorias": ["metadata"]}, [b"%PDF-1.7 um", b"%PDF-1.7 dois"])
        for corpo in (b"", b"abc", b"\xff\xff\xff\xff" + b"0" * 100, b"\0\0\0\x05[1,2]" + b"0" * 5000, bom, bom[:-3], bom + b"sobra"):
            r = httpx.post(url + "/oculto/remover", content=corpo, headers={"X-Verificador-Token": token}, timeout=10)
            assert r.status_code in (400, 413), corpo[:20]
            assert list(_ComponenteDeDisco.pasta.iterdir()) == []


def test_prazo_e_memoria_do_pdfcraft_crescem_com_o_arquivo(tmp_path):
    pc = pdfcraft.PdfCraft("nada", tmp_path, 60, 1024)
    mb = 1024 * 1024
    assert (pc.memoria_para(10 * mb), pc.memoria_para(140 * mb)) == (1024, 1024)   # o JavaScript de um PDF comum continua no limite de antes
    assert 3000 < pc.memoria_para(600 * mb) < 3800   # gravar 91 MB pediu 468 MB de memória virtual
    assert (pdfcraft.prazo_para(60, 100 * mb), pdfcraft.prazo_para(60, 600 * mb)) == (60, 360)


def test_fila_cheia_do_verificador_responde_503(monkeypatch, tmp_path):
    monkeypatch.setattr(verificador, "ESPERA_VAGA_S", 3.0, raising=False)
    monkeypatch.setattr(verificador, "MAX_FILA", 1, raising=False)
    with _servico(monkeypatch, _ComponenteParado, AUTOSPDF_DIR_TEMP=str(tmp_path)) as (url, token):
        _fila_cheia(url, token)


def _fila_cheia(url: str, token: str) -> None:
    pdf = b"%PDF-1.7" + b"0" * (2 * 1024 * 1024)

    http = httpx.Client(timeout=30)  # criado antes: montar o cliente não entra nos tempos medidos; a folga é para máquina carregada

    def pedir(destino: list):
        inicio = time.monotonic()
        try:
            r = http.post(url + "/campos", content=pdf, headers={"X-Verificador-Token": token})
            destino.append((r.status_code, r.json(), time.monotonic() - inicio))
        except httpx.HTTPError as erro:
            destino.append((type(erro).__name__, None, time.monotonic() - inicio))

    primeiro, segundo, terceiro = [], [], []
    a = threading.Thread(target=pedir, args=(primeiro,), daemon=True)
    b = threading.Thread(target=pedir, args=(segundo,), daemon=True)
    try:
        a.start()
        assert _ComponenteParado.chegou.wait(5)
        b.start()
        time.sleep(0.3)  # o segundo já está esperando a vaga
        pedir(terceiro)
        assert terceiro[0][0] == 503 and terceiro[0][1]["erro"] == "verificador_ocupado" and terceiro[0][2] < 2.5   # sem esperar a vaga
        b.join(15)
        assert segundo[0][0] == 503 and segundo[0][2] >= 2.9
        with pytest.raises(pdfcraft.FalhaExecucao) as e:  # o código que a fila da plataforma repete
            verificador.ClienteVerificador(url, token, timeout_s=5).detectar_campos(pdf)
        assert e.value.codigo == "verificador_ocupado" and "ocupado" in e.value.mensagem
        _ComponenteParado.soltar.set()
        a.join(30)
        assert primeiro[0][0] == 200
        depois: list = []
        pedir(depois)  # a vaga foi devolvida
        assert depois[0][0] == 200
    finally:
        _ComponenteParado.soltar.set()
        http.close()
