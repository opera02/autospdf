"""Arquivos grandes ao mesmo tempo não derrubam a plataforma (ADR 73): o que só passa por ela sai em blocos, e o que precisa
do arquivo inteiro na memória divide um orçamento."""

from __future__ import annotations

import io
import os
import threading
import time
import tracemalloc
import uuid

import pytest
from fastapi.testclient import TestClient

from autospdf import armazenamento, memoria, sinteticos
from test_z_auditoria_acesso import _conta, _doc

MB = 1024 * 1024


def _pdf_grande(tamanho: int) -> bytes:
    """PDF válido com um fluxo que não comprime e que nenhuma página usa."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject, StreamObject
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(sinteticos.peticao())))
    s = StreamObject()
    s._data = os.urandom(tamanho)
    w._root_object[NameObject("/Enchimento")] = w._add_object(s)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


@pytest.fixture(scope="module")
def grande() -> bytes:
    return _pdf_grande(12 * MB)


def _pico(fn) -> int:
    tracemalloc.start()
    try:
        fn()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def _juntos(n: int, fn) -> tuple[list, float]:
    """`fn(i)` em n linhas ao mesmo tempo: as respostas e quanto demorou a última."""
    saidas: list = []
    ts = [threading.Thread(target=lambda i=i: saidas.append(fn(i)), daemon=True) for i in range(n)]
    inicio = time.monotonic()
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    return saidas, time.monotonic() - inicio


# ---------------------------------------------------------------------- orçamento
def test_orcamento_soma_espera_e_devolve():
    o = memoria.Orcamento(100 * MB, espera_s=0.3)
    a = o.reservar(60 * MB, "ana")
    assert o.usado == 60 * MB
    with pytest.raises(memoria.Ocupado):
        o.reservar(60 * MB, "bruno")
    threading.Timer(0.1, a.soltar).start()
    with o.reservar(60 * MB, "bruno"):
        assert o.usado == 60 * MB
    a.soltar()   # soltar de novo não devolve em dobro
    assert o.usado == 0


def test_uma_conta_nao_ocupa_mais_que_a_metade():
    o = memoria.Orcamento(100 * MB, espera_s=0.05)
    with o.reservar(30 * MB, "ana"):
        with pytest.raises(memoria.Ocupado):
            o.reservar(30 * MB, "ana")
        with o.reservar(30 * MB, "bruno"):
            assert o.usado == 60 * MB


def test_pedido_maior_que_o_orcamento_passa_sozinho():
    o = memoria.Orcamento(100 * MB, espera_s=0.05)
    with o.reservar(900 * MB, "ana"):
        with pytest.raises(memoria.Ocupado):
            o.reservar(2 * MB, "bruno")
    with o.reservar(2 * MB, "bruno"), pytest.raises(memoria.Ocupado):
        o.reservar(900 * MB, "ana")
    assert o.usado == 0


def test_arquivo_pequeno_nao_entra_na_conta_e_a_fila_tem_fim():
    o = memoria.Orcamento(10 * MB, espera_s=5, fila=memoria.Fila(2, 1))
    with o.reservar(10 * MB, "ana"):
        with o.reservar(memoria.ISENTO, "bruno"):
            assert o.usado == 10 * MB
        esperando = [threading.Thread(target=lambda d=d: o.reservar(5 * MB, d).soltar()) for d in ("bruno", "carla")]
        [t.start() for t in esperando]
        time.sleep(0.2)
        for dono in ("bruno", "davi"):   # um por conta e dois no total já esperam: o resto é recusado na hora
            inicio = time.monotonic()
            with pytest.raises(memoria.Ocupado):
                o.reservar(5 * MB, dono)
            assert time.monotonic() - inicio < 1
    [t.join(5) for t in esperando]
    assert o.usado == 0


# ---------------------------------------------------------------------- armazenamento em blocos
def _guardar(estado, dados):
    with estado.banco.conexao() as c:
        return estado.arm.registro(c, estado.arm.gravar(c, dados).id)


def test_ler_e_gravar_nao_multiplicam_a_memoria(estado):
    dados = os.urandom(12 * MB)
    regs = []
    assert _pico(lambda: regs.append(_guardar(estado, dados))) < 2 * MB
    lido = []
    assert _pico(lambda: lido.append(estado.arm.carregar(regs[0]))) < 1.35 * len(dados)
    assert lido == [dados]
    soma = [0]

    def em_blocos():
        with estado.arm.abrir(regs[0]) as conteudo:
            for b in conteudo.blocos():
                soma[0] += len(b)

    assert _pico(em_blocos) < 2 * MB and soma[0] == len(dados)


@pytest.mark.parametrize("onde", [0, 5 * MB, -1, None], ids=["nonce", "meio", "etiqueta", "truncado"])
def test_conteudo_alterado_no_disco_nao_entrega_nenhum_byte(estado, onde):
    reg = _guardar(estado, os.urandom(6 * MB))
    caminho = estado.arm.destino.caminho(reg["prefixo"] + armazenamento.rel_objeto(reg["id"]))
    bruto = bytearray(caminho.read_bytes())
    if onde is None:
        del bruto[-100:]
    else:
        bruto[onde] ^= 1
    caminho.write_bytes(bruto)
    for ler in (estado.arm.abrir, estado.arm.carregar):
        with pytest.raises(armazenamento.ErroIntegridade):
            ler(reg)


def test_objeto_gravado_antes_continua_abrindo(estado):
    """O formato no disco não mudou: nonce, conteúdo cifrado e etiqueta, como o AESGCM grava de uma vez."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    dados = os.urandom(700_000)
    reg = _guardar(estado, dados)
    caminho = estado.arm.destino.caminho(reg["prefixo"] + armazenamento.rel_objeto(reg["id"]))
    dek = estado.arm._desembrulhar(reg["id"], bytes(reg["dek_cifrada"]), reg["kek_id"], reg["organizacao_id"])
    bruto = caminho.read_bytes()
    assert AESGCM(dek).decrypt(bruto[:12], bruto[12:], reg["id"].bytes) == dados
    nonce = os.urandom(12)
    caminho.write_bytes(nonce + AESGCM(dek).encrypt(nonce, dados, reg["id"].bytes))
    assert estado.arm.carregar(reg) == dados


def test_leitura_como_arquivo_volta_ao_inicio(estado):
    dados = os.urandom(600_000)
    with estado.arm.abrir(_guardar(estado, dados)) as conteudo:
        f = conteudo.arquivo()
        assert f.seek(0, io.SEEK_END) == len(dados) and f.seek(0) == 0
        assert f.read(10) == dados[:10] and f.tell() == 10 and f.read() == dados[10:] and f.read(5) == b""
        assert f.seek(0) == 0 and f.read() == dados


# ---------------------------------------------------------------------- rotas
def test_downloads_e_miniaturas_nao_carregam_o_arquivo(app, admin, estado, grande, monkeypatch):
    monkeypatch.setattr(estado.config, "exigir_verificacao_link", False)
    u = _conta(app, admin, "baixa")
    r = u.enviar("Grande.pdf", grande)
    assert r.status_code == 201, r.text
    d = r.json()
    vid = d["versao_atual"]["id"]
    link = u.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "link", "expira_em_horas": 24}).json()["url"]
    assert u.get(f"/api/v1/versoes/{vid}/paginas").status_code == 200   # a contagem de páginas fica guardada

    def nunca(*a, **k):
        raise AssertionError("o arquivo inteiro foi para a memória")

    monkeypatch.setattr(estado.arm, "carregar", nunca)
    for pedir in (lambda: u.get(f"/api/v1/versoes/{vid}/conteudo"), lambda: TestClient(app).get("/l/" + link.rsplit("/l/", 1)[1])):
        r = pedir()
        assert r.status_code == 200 and r.content == grande and r.headers["content-length"] == str(len(grande))
        assert r.headers["content-type"] == "application/pdf" and "attachment" in r.headers["content-disposition"]
        assert r.headers["cache-control"] == "no-store"
    assert u.get(f"/api/v1/versoes/{vid}/miniatura").content.startswith(b"\x89PNG")
    assert u.get(f"/api/v1/versoes/{vid}/paginas/1/miniatura").content.startswith(b"\x89PNG")
    assert estado.memoria.usado == 0 and estado.arm.disco.usado == 0


def test_download_de_conteudo_alterado_nao_conta_como_baixado(app, admin, estado):
    u = _conta(app, admin, "alterado")
    vid = _doc(u)["versao_atual"]["id"]
    with estado.banco.conexao() as c:
        reg = estado.arm.registro(c, c.execute("SELECT blob_id FROM versoes WHERE id::text = %s", (vid,)).fetchone()["blob_id"])
        marco = c.execute("SELECT max(id) AS n FROM auditoria").fetchone()["n"]
    caminho = estado.arm.destino.caminho(reg["prefixo"] + armazenamento.rel_objeto(reg["id"]))
    bruto = bytearray(caminho.read_bytes())
    bruto[40] ^= 1
    caminho.write_bytes(bruto)
    r = u.get(f"/api/v1/versoes/{vid}/conteudo")
    assert r.status_code >= 500 and b"%PDF" not in r.content
    assert not estado.banco.consultar("SELECT 1 FROM auditoria WHERE acao = 'versao.baixar' AND id > %s", (marco,))


def test_quem_espera_o_mesmo_arquivo_recebe_a_mesma_recusa():
    """Sem lugar na memória, os pedidos iguais não podem esperar um depois do outro: cada um ocuparia um atendente."""
    vez, fila = memoria.UmPorVez(espera_s=5), []

    def pedir(i):
        try:
            with vez.fazendo("x", i):
                fila.append(i)
                time.sleep(0.4)
                raise memoria.Ocupado
        except memoria.Ocupado:
            return "ocupado"

    saidas, demora = _juntos(6, pedir)
    assert saidas == ["ocupado"] * 6 and len(fila) == 1 and demora < 1.5
    with vez.fazendo("x", 0):   # a recusa não fica guardada para quem chega depois
        pass
    assert not vez._chaves


def test_espera_pelo_mesmo_arquivo_tem_prazo_e_fila():
    vez = memoria.UmPorVez(memoria.Fila(3, 2), espera_s=0.3)
    with vez.fazendo("x", "ana"):
        def pedir(dono):
            inicio = time.monotonic()
            with pytest.raises(memoria.Ocupado):
                with vez.fazendo("x", dono):
                    pass
            return time.monotonic() - inicio
        esperas, _ = _juntos(6, lambda i: pedir("ana"))
        assert sum(e >= 0.25 for e in esperas) == 2 and max(esperas) < 1.5   # duas esperas por conta; as outras, recusa na hora
        with vez.fazendo("y", "ana"):   # outro arquivo não espera
            pass
    assert not vez._chaves


def test_a_fila_de_espera_e_uma_so_para_todos_os_limites():
    """Cada espera segura um dos atendentes do servidor, seja pela memória, pelo disco ou pelo núcleo."""
    fila = memoria.Fila(2, 2)
    a, b = memoria.Orcamento(10 * MB, espera_s=0.5, fila=fila), memoria.Orcamento(10 * MB, espera_s=0.5, fila=fila)

    def pedir(i):
        inicio = time.monotonic()
        with pytest.raises(memoria.Ocupado):
            (a if i % 2 else b).reservar(5 * MB, f"conta {i}")
        return time.monotonic() - inicio

    with a.reservar(10 * MB, "x"), b.reservar(10 * MB, "x"):
        esperas, _ = _juntos(6, pedir)
    assert sum(e >= 0.45 for e in esperas) == 2
    assert estado_das_filas(a) == estado_das_filas(b) == 0


def estado_das_filas(o) -> int:
    return len(o._fila._esperando)


def test_plataforma_usa_uma_fila_menor_que_o_numero_de_atendentes(estado):
    filas = {id(x._fila) for x in (estado.memoria, estado.arm.disco, estado.nucleo, estado.um_por_vez)}
    assert len(filas) == 1
    assert estado.memoria._fila.maximo + estado.vagas_senha._lugares < 40   # atendentes do Starlette (anyio)


@pytest.mark.parametrize("rota", ["miniatura", "paginas/1/miniatura"])
def test_miniatura_pedida_por_varias_pessoas_vai_uma_vez_ao_nucleo(app, admin, estado, monkeypatch, rota):
    """Achado no teste de carga: 12 pedidos da mesma miniatura mandavam 12 cópias do arquivo ao núcleo, que caía."""
    u = _conta(app, admin, "miniatura-junta")
    vid = u.enviar("Medio.pdf", _pdf_grande(2 * MB)).json()["versao_atual"]["id"]
    vezes = []

    def desenhar(*_a, **_k):
        vezes.append(estado.nucleo.usado)
        time.sleep(0.4)
        return b"png" if rota == "miniatura" else [b"png"] * _paginas(u, vid)

    monkeypatch.setattr(estado.stirling, "miniatura", desenhar)
    monkeypatch.setattr(estado.stirling, "imagens_paginas", desenhar)
    saidas, _ = _juntos(6, lambda i: u.get(f"/api/v1/versoes/{vid}/{rota}").status_code)
    assert saidas == [200] * 6 and len(vezes) == 1 and vezes[0] > 2 * MB and estado.nucleo.usado == 0


def _paginas(u, vid) -> int:
    return min(8, u.get(f"/api/v1/versoes/{vid}/paginas").json()["paginas"])


def test_arquivos_grandes_vao_ao_nucleo_dentro_de_um_limite(app, admin, estado, monkeypatch):
    donos = [_conta(app, admin, f"nucleo-{i}") for i in range(3)]
    vids = [d.enviar("Medio.pdf", _pdf_grande(3 * MB)).json()["versao_atual"]["id"] for d in donos]
    monkeypatch.setattr(estado, "nucleo", memoria.Orcamento(7 * MB, espera_s=10))
    dentro, pico, trava = [0], [0], threading.Lock()

    def desenhar(_arquivo, *_a, **_k):
        with trava:
            dentro[0] += 1
            pico[0] = max(pico[0], dentro[0])
        time.sleep(0.3)
        with trava:
            dentro[0] -= 1
        return b"png"

    monkeypatch.setattr(estado.stirling, "miniatura", desenhar)
    saidas, _ = _juntos(3, lambda i: donos[i].get(f"/api/v1/versoes/{vids[i]}/miniatura").status_code)
    assert saidas == [200] * 3 and pico[0] == 2
    monkeypatch.setattr(estado, "nucleo", memoria.Orcamento(7 * MB, espera_s=0.1))
    with estado.nucleo.reservar(7 * MB, "outra pessoa"):
        estado.miniaturas.clear()
        r = donos[0].get(f"/api/v1/versoes/{vids[0]}/miniatura")
    assert r.status_code == 503 and r.json()["erro"]["codigo"] == "servidor_ocupado" and int(r.headers["retry-after"]) > 0


def test_mcp_explica_que_o_servidor_esta_ocupado(app, admin, estado, monkeypatch):
    from autospdf import servicos
    u = _conta(app, admin, "mcp-ocupado")
    chave = u.post("/api/v1/chaves-api", json={"nome": "mcp", "escopos": ["arquivos:ler"]}).json()["chave"]

    vid = _doc(u)["versao_atual"]["id"]

    def cheio(*_a, **_k):
        raise memoria.Ocupado

    monkeypatch.setattr(servicos, "verificacao_vigente", cheio)
    r = TestClient(app).post("/mcp", headers={"Authorization": "Bearer " + chave}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "situacao_tarjas", "arguments": {"versao_id": vid}}})
    texto = r.json()["result"]["content"][0]["text"]
    assert r.json()["result"]["isError"] and "servidor_ocupado" in texto and "de novo" in texto


def test_sem_memoria_a_leitura_pede_para_tentar_de_novo(app, admin, estado, monkeypatch):
    u = _conta(app, admin, "ocupada")
    vid = u.enviar("Medio.pdf", _pdf_grande(2 * MB)).json()["versao_atual"]["id"]
    monkeypatch.setattr(estado, "memoria", memoria.Orcamento(50 * MB, espera_s=0.1))
    with estado.memoria.reservar(49 * MB, "outra pessoa"):
        for rota in ("metadados", "anexos/1", "campos"):
            r = u.get(f"/api/v1/versoes/{vid}/{rota}")
            assert r.status_code == 503 and r.json()["erro"]["codigo"] == "servidor_ocupado", (rota, r.text)
            assert int(r.headers["retry-after"]) > 0
        assert estado.banco.pool.get_stats()["pool_size"] == estado.banco.pool.get_stats()["pool_available"]
        assert u.get(f"/api/v1/versoes/{vid}/conteudo").status_code == 200   # baixar não depende do orçamento
    assert u.get(f"/api/v1/versoes/{vid}/metadados").status_code == 200 and estado.memoria.usado == 0


def test_informacao_pedida_varias_vezes_ao_mesmo_tempo_e_calculada_uma(app, admin, estado, monkeypatch):
    from autospdf import ferramentas_pdf
    u = _conta(app, admin, "abre-uma-vez")
    vid = _doc(u)["versao_atual"]["id"]
    with estado.banco.conexao() as c:   # conteúdo só deste teste, para o cache não ter a resposta
        c.execute("UPDATE versoes SET sha256 = %s WHERE id::text = %s", (uuid.uuid4().hex * 2, vid))
    vezes, original = [], ferramentas_pdf.info_paginas

    def devagar(dados):
        vezes.append(1)
        time.sleep(0.3)
        return original(dados)

    monkeypatch.setattr(ferramentas_pdf, "info_paginas", devagar)
    saidas: list[int] = []
    ts = [threading.Thread(target=lambda: saidas.append(u.get(f"/api/v1/versoes/{vid}/paginas").status_code)) for _ in range(6)]
    [t.start() for t in ts]
    [t.join(20) for t in ts]
    assert saidas == [200] * 6 and len(vezes) == 1


# ---------------------------------------------------------------------- envios
def test_envio_espera_no_disco_cifrado_e_reserva_ao_terminar(app, admin, estado, grande, monkeypatch):
    u = _conta(app, admin, "envia")
    vistos, original = [], memoria.EnvioTemporario.read

    def ler(self, n=-1):
        if self._rolled:
            self._arquivo.seek(0)
            vistos.append((self._arquivo.read(4096), estado.memoria.usado, estado.arm.disco.usado))
            self.seek(0)
        return original(self, n)

    monkeypatch.setattr(memoria.EnvioTemporario, "read", ler)
    r = u.enviar("Grande.pdf", grande)
    assert r.status_code == 201, r.text
    (comeco, na_memoria, no_disco), = vistos
    assert b"%PDF" not in comeco and na_memoria >= 2 * len(grande) and no_disco >= len(grande)
    assert estado.memoria.usado == 0 and estado.arm.disco.usado == 0
    monkeypatch.undo()
    assert u.get(f"/api/v1/versoes/{r.json()['versao_atual']['id']}/conteudo").content == grande


def test_envios_podem_esperar_em_outra_pasta_que_nao_a_dos_conversores(monkeypatch, tmp_path, config):
    """No Docker, /tmp é memória do contêiner: os envios (cifrados) esperam no volume, e os conversores continuam em /tmp."""
    import dataclasses

    from autospdf import config as configuracao
    monkeypatch.setenv("AUTOSPDF_DIR_TEMP", str(tmp_path / "tmp"))
    monkeypatch.setenv("AUTOSPDF_URL_BANCO", "postgresql://x/y")
    assert configuracao.carregar().dir_envios == tmp_path / "tmp"
    monkeypatch.setenv("AUTOSPDF_DIR_ENVIOS", str(tmp_path / "disco"))
    cfg = configuracao.carregar()
    assert cfg.dir_envios == tmp_path / "disco" and cfg.dir_temp == tmp_path / "tmp"
    arm = armazenamento.Armazenamento.da_config(dataclasses.replace(config, dir_envios=tmp_path / "disco"), None)
    assert arm.dir_temp == tmp_path / "disco" and (tmp_path / "disco").is_dir()


def test_envio_sem_memoria_e_recusado_sem_gravar(app, admin, estado, grande, monkeypatch):
    u = _conta(app, admin, "envia-ocupado")
    monkeypatch.setattr(estado, "memoria", memoria.Orcamento(30 * MB, espera_s=0.1))
    with estado.memoria.reservar(29 * MB, "outra pessoa"):
        r = u.enviar("Grande.pdf", grande)
        assert r.status_code == 503 and r.json()["erro"]["codigo"] == "servidor_ocupado", r.text
        assert u.enviar("Pequeno.pdf", sinteticos.peticao()).status_code == 201
    assert [a["nome"] for a in u.get("/api/v1/arquivos").json()["arquivos"]] == ["Pequeno.pdf"]
    assert u.enviar("Grande.pdf", grande).status_code == 201 and estado.memoria.usado == 0


def test_temporario_do_envio_confere_e_descarta(tmp_path):
    dados = os.urandom(3 * MB)
    t = memoria.EnvioTemporario(MB, tmp_path)
    for i in range(0, len(dados), 100_000):
        t.write(dados[i:i + 100_000])
    assert t._rolled and t.tell() == len(dados)
    t.seek(0)
    assert t.read(len(dados) + 1) == dados and t.read(1) == b""
    t.seek(0)
    assert t.read(7) == dados[:7]
    t._arquivo.seek(2 * MB)
    t._arquivo.write(b"alterado")
    t._arquivo.flush()
    t.seek(0)
    with pytest.raises(armazenamento.ErroIntegridade):
        t.read()
    t.close()
    assert t.closed and list(tmp_path.iterdir()) == []
    pequeno = memoria.EnvioTemporario(MB, tmp_path)
    pequeno.write(b"abc")
    pequeno.seek(0)
    assert not pequeno._rolled and pequeno.read() == b"abc"


# ---------------------------------------------------------------------- conferências
def _digitalizado() -> bytes:
    """Quatro folhas, cada uma com uma imagem de 3 MB que não comprime."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject, StreamObject
    folhas = [sinteticos.Pagina(linhas=[(100, 700, 14, f"Folha {i}")], imagens=[(100, 100, 50, 50, (10 * i, 0, 0))]) for i in range(1, 5)]
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(sinteticos.montar_pdf(folhas))))
    for p in w.pages:
        desenhos = p["/Resources"]["/XObject"]
        for nome in list(desenhos):
            s = StreamObject()
            s.update({k: v for k, v in desenhos[nome].items() if k not in ("/Length", "/Filter")})
            s._data = os.urandom(3 * MB)
            desenhos[NameObject(nome)] = w._add_object(s)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_conferir_o_texto_nao_traz_as_imagens_a_memoria(caplog):
    """Num processo digitalizado o arquivo é quase todo imagem: conferir o antes e o depois guardava as duas versões outra vez."""
    from pypdf import PdfReader

    from autospdf import imagem_cor, inspecao
    pdf = _digitalizado()
    assert len(pdf) > 12 * MB and inspecao.palavras_por_pagina(pdf) == [["folha", str(i)] for i in range(1, 5)]
    assert not caplog.records, "um aviso por página no registro"
    assert _pico(lambda: inspecao.palavras_por_pagina(pdf)) < 2 * MB
    assert _pico(lambda: imagem_cor._textos(PdfReader(io.BytesIO(pdf)))) < 2 * MB
    assert _pico(lambda: inspecao.texto_preservado(pdf, pdf)) < 3 * MB


def _zip_de_imagens(nomes: list[str], tamanho: int) -> bytes:
    import zipfile

    from autospdf.imagem_cor import PNG
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n in nomes:
            z.writestr(n, PNG + b"\0\0\0\rIHDR" + (400).to_bytes(4, "big") * 2 + os.urandom(tamanho))
    return b.getvalue()


def test_juntar_imagens_num_zip_guarda_uma_copia_so():
    """As imagens de um processo inteiro passam de 1 GB: a resposta do núcleo, a lista e o ZIP pronto não podem ser três cópias."""
    from autospdf import blocos, imagem_cor
    pdf = sinteticos.montar_pdf([sinteticos.Pagina(imagens=[(100, 100, 50, 50, (10 * i, 0, 0))]) for i in range(1, 13)])
    todas = _zip_de_imagens([f"entrada_page_{i}_1.png" for i in range(1, 13)], MB)
    fotos = _zip_de_imagens([f"entrada_processed_{i}.png" for i in range(1, 13)], MB)
    # além da resposta, que já estava na memória: o ZIP novo e uma imagem de cada vez
    assert _pico(lambda: imagem_cor._imagens_extraidas(pdf, todas, "png", 50 * MB)) < 18 * MB
    assert _pico(lambda: imagem_cor._fotos(fotos, 50 * MB)) < 18 * MB
    tres = [_zip_de_imagens([f"entrada_{i}.png" for i in range(1, 5)], MB) for _ in range(3)]

    def juntar():
        folhas = blocos.Imagens(pdf, 50 * MB, "pdf_para_imagens", None)
        for i, r in enumerate(tres):
            folhas.receber(list(range(4 * i + 1, 4 * i + 5)), r)
        return folhas.terminar()

    assert _pico(juntar) < 18 * MB


def test_ler_o_zip_do_nucleo_guarda_so_o_resultado():
    """O núcleo devolve o resultado comprimido num ZIP: lido de uma vez, o zipfile guarda também o comprimido e mais uma cópia."""
    import zipfile

    from autospdf import imagem_cor, trabalhos
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("entrada.pdf", b"%PDF-1.7\n" + os.urandom(12 * MB))
        z.writestr("2.png", os.urandom(1000))
    dados = b.getvalue()
    assert _pico(lambda: trabalhos.extrair_pdfs_zip(dados, 50 * MB)) < 18 * MB
    assert _pico(lambda: imagem_cor.membros_zip(dados, 50 * MB)[0][1]()) < 18 * MB


def test_uma_etapa_nao_carrega_o_que_a_anterior_deixou(monkeypatch):
    """Os leitores de PDF têm ciclos de referências: sem recolher, cada etapa deixa uma cópia do arquivo presa até o Python passar."""
    import gc

    from autospdf import layout, pdf_util
    from autospdf.adaptadores.stirling import Stirling
    pdf = _digitalizado()
    assert pdf_util.RECOLHER <= 50 * MB
    monkeypatch.setattr(pdf_util, "RECOLHER", 5 * MB)
    gc.disable()
    try:
        # o que a primeira devolveu, o que a segunda leu e o que ela devolve
        assert _pico(lambda: layout.girar(layout.girar(pdf, [1], 90), [1], 90)) < 3.3 * len(pdf)

        def etapa():
            novo = layout.girar(pdf, [1], 90)
            antes = tracemalloc.get_traced_memory()[0]
            with pytest.raises(Exception):
                Stirling("http://127.0.0.1:9", 1).chamar("/api/v1/misc/flatten", [("entrada.pdf", novo)], [])
            assert tracemalloc.get_traced_memory()[0] < antes - 0.8 * len(pdf), "o pedido ao núcleo é onde se espera mais"

        _pico(etapa)
    finally:
        gc.enable()
