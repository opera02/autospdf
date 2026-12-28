"""Arquivos maiores que o limite de um pedido entram em partes, sem passar inteiros pela memória da plataforma (ADR 79)."""

from __future__ import annotations

import dataclasses
import gc
import hashlib
import io
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from autospdf import armazenamento, capacidade, catalogo, envios, manutencao, memoria, ocr_blocos, pdf_util, sinteticos, trabalhos
from autospdf import config as configuracao
from autospdf.adaptadores.stirling import Stirling
from autospdf.app import criar_app
from conftest import SENHA_ADMIN, Usuario
from test_z_auditoria_acesso import _chave, _conta
from test_z_memoria import _pdf_grande, _pico

MB = 1024 * 1024


@pytest.fixture(scope="module")
def cfg(config):
    return dataclasses.replace(config, max_upload_mb=2, max_arquivo_mb=12)


@pytest.fixture(scope="module")
def app_partes(cfg):
    a = criar_app(cfg, iniciar_trabalhadores=False)   # sem o núcleo: receber e montar não dependem dele
    with TestClient(a):
        yield a


@pytest.fixture(scope="module")
def e(app_partes):
    return app_partes.state.st["e"]


@pytest.fixture(scope="module")
def chefe(app_partes):
    return Usuario(app_partes, "admin@teste.local", SENHA_ADMIN)


@pytest.fixture()
def ana(app_partes, chefe):
    return _conta(app_partes, chefe, "ana")


@pytest.fixture(scope="module")
def grande() -> bytes:
    return _pdf_grande(9 * MB)


def _abrir(u, dados: bytes, nome="Autos.pdf", **extra) -> dict:
    r = u.post("/api/v1/envios", json={"nome": nome, "tamanho": len(dados), **extra})
    assert r.status_code == 201, r.text
    return r.json()


def _parte(u, envio: dict, dados: bytes, n: int, *, conteudo: bytes | None = None, sha: str | None = None):
    t = envio["parte_bytes"]
    pedaco = dados[(n - 1) * t:n * t] if conteudo is None else conteudo
    return u.post(f"/api/v1/envios/{envio['id']}/partes/{n}", files={"parte": ("parte", pedaco, "application/octet-stream")},
                  data={"sha256": sha or hashlib.sha256(pedaco).hexdigest()})


def _mandar_tudo(u, dados: bytes, **extra) -> dict:
    envio = _abrir(u, dados, **extra)
    for n in range(1, envio["partes"] + 1):
        r = _parte(u, envio, dados, n)
        assert r.status_code == 200, r.text
    return envio


def _concluir(u, envio: dict, **corpo) -> dict:
    r = u.post(f"/api/v1/envios/{envio['id']}/concluir", json=corpo)
    fim = time.monotonic() + 60
    while r.status_code == 202 and time.monotonic() < fim:
        time.sleep(0.1)
        r = u.get(f"/api/v1/envios/{envio['id']}")
        if r.json()["estado"] == "montando":
            r.status_code = 202
    assert r.status_code == 200, r.text
    return r.json()


def _objetos(e) -> int:
    return e.banco.um("SELECT count(*) AS n FROM blobs")["n"]


# ---------------------------------------------------------------------- o caminho feliz
def test_arquivo_grande_entra_em_partes_e_sai_igual(ana, grande, e):
    antes = _objetos(e)
    envio = _mandar_tudo(ana, grande, pasta="/Autos")
    assert (envio["parte_bytes"], envio["partes"], envio["estado"]) == (2 * MB, 5, "recebendo")
    r = _concluir(ana, envio, sha256=hashlib.sha256(grande).hexdigest())
    assert r["estado"] == "concluido"
    doc = r["resultado"]
    v = doc["versao_atual"]
    assert (doc["nome"], doc["pasta"], v["tamanho"], v["sha256"]) == ("Autos.pdf", "/Autos", len(grande), hashlib.sha256(grande).hexdigest())
    assert v["paginas"] == pdf_util.contar_paginas(grande) and v["assinado"] is False
    assert ana.get(f"/api/v1/versoes/{v['id']}/conteudo").content == grande
    assert _objetos(e) == antes + 1   # as partes saíram
    assert ana.get(f"/api/v1/versoes/{v['id']}/paginas").json()["paginas"] == v["paginas"]


def test_concluir_de_novo_devolve_o_mesmo_arquivo(ana, grande):
    envio = _mandar_tudo(ana, grande)
    a, b = _concluir(ana, envio), _concluir(ana, envio)
    assert a["resultado"]["id"] == b["resultado"]["id"]
    assert ana.get("/api/v1/arquivos").json()["total"] == 1


def test_partes_fora_de_ordem_e_repetidas(ana, grande):
    envio = _abrir(ana, grande)
    for n in (5, 2, 2, 1, 4):
        assert _parte(ana, envio, grande, n).status_code == 200
    assert [x["numero"] for x in ana.get(f"/api/v1/envios/{envio['id']}").json()["recebidas"]] == [1, 2, 4, 5]
    r = ana.post(f"/api/v1/envios/{envio['id']}/concluir", json={})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "faltam_partes" and r.json()["erro"]["faltam"] == [3]
    assert _parte(ana, envio, grande, 3).status_code == 200
    assert _concluir(ana, envio)["resultado"]["versao_atual"]["sha256"] == hashlib.sha256(grande).hexdigest()


def test_nova_versao_de_um_documento_que_ja_existe(ana, grande):
    doc = ana.enviar("Peça.pdf", sinteticos.peticao()).json()
    r = _concluir(ana, _mandar_tudo(ana, grande, documento_id=doc["id"]))
    assert r["resultado"]["id"] == doc["id"] and r["resultado"]["versao_atual"]["numero"] == 2
    assert len(ana.get(f"/api/v1/arquivos/{doc['id']}").json()["versoes"]) == 2


# ---------------------------------------------------------------------- o que é recusado
def test_parte_com_conteudo_ou_tamanho_errado_nao_entra(ana, grande):
    envio = _abrir(ana, grande)
    r = _parte(ana, envio, grande, 1, sha="0" * 64)
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "parte_corrompida"
    r = _parte(ana, envio, grande, 1, conteudo=grande[:MB])
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "parte_tamanho"
    for n in (0, 6):
        assert _parte(ana, envio, grande, n, conteudo=b"x").status_code == 404
    assert ana.get(f"/api/v1/envios/{envio['id']}").json()["recebidas"] == []


def test_limites_de_arquivo_e_de_pedido_sao_separados(ana):
    r = ana.post("/api/v1/envios", json={"nome": "a.pdf", "tamanho": 12 * MB + 1})
    assert r.status_code == 413 and "12 MB" in r.json()["erro"]["mensagem"]
    assert ana.post("/api/v1/envios", json={"nome": "a.pdf", "tamanho": 0}).status_code == 422
    r = ana.enviar("a.pdf", _pdf_grande(4 * MB))   # de uma vez só, vale o limite do pedido
    assert r.status_code == 413 and "2 MB" in r.json()["erro"]["mensagem"]
    assert ana.get("/api/v1/eu").json()["envio"] == {"max_pedido_bytes": 2 * MB, "max_arquivo_bytes": 12 * MB}


@pytest.mark.parametrize("dados, codigo", [(b"PK\x03\x04" + b"x" * (3 * MB), "formato_invalido"), (b"%PDF-1.7\n" + b"x" * (3 * MB), "pdf_incompleto")])
def test_o_que_nao_e_pdf_e_recusado_na_montagem_e_nada_fica(ana, e, dados, codigo):
    antes = _objetos(e)
    arquivos = lambda: {p for d in [e.config.dir_dados / "objetos"] if d.is_dir() for p in d.rglob("*.bin")}   # noqa: E731
    no_disco = arquivos()
    r = _concluir(ana, _mandar_tudo(ana, dados))
    assert r["estado"] == "falhou" and r["erro"]["codigo"] == codigo
    assert _objetos(e) == antes and arquivos() == no_disco
    assert ana.get("/api/v1/arquivos").json()["total"] == 0


def test_sha256_do_arquivo_inteiro_e_conferido(ana, grande):
    r = _concluir(ana, _mandar_tudo(ana, grande), sha256="ab" * 32)
    assert r["estado"] == "falhou" and r["erro"]["codigo"] == "arquivo_corrompido"


def test_envio_de_outra_pessoa_nao_aparece_nem_aceita_parte(app_partes, chefe, ana, grande):
    envio, bia = _abrir(ana, grande), _conta(app_partes, chefe, "bia")
    assert bia.get(f"/api/v1/envios/{envio['id']}").status_code == 404
    assert _parte(bia, envio, grande, 1).status_code == 404
    assert bia.post(f"/api/v1/envios/{envio['id']}/concluir", json={}).status_code == 404
    assert bia.delete(f"/api/v1/envios/{envio['id']}").status_code == 404
    doc = ana.enviar("Peça.pdf", sinteticos.peticao()).json()
    assert bia.post("/api/v1/envios", json={"nome": "a.pdf", "tamanho": 100, "documento_id": doc["id"]}).status_code == 404


def test_chave_sem_permissao_de_escrita_nao_abre_envio(app_partes, ana):
    _, h = _chave(ana, "arquivos:ler")
    assert TestClient(app_partes).post("/api/v1/envios", headers=h, json={"nome": "a.pdf", "tamanho": 100}).status_code == 403


# ---------------------------------------------------------------------- acesso encerrado antes de o arquivo entrar (ADR 81)
def _no_meio(monkeypatch, e, momento: str, acao) -> None:
    """Roda `acao` uma vez: com a montagem ainda na fila, ou com o arquivo já montado e ainda não gravado como documento."""
    feito = []

    def uma_vez():
        if not feito:
            feito.append(1)
            acao()

    if momento == "na fila":
        submit = e.montador.submit
        monkeypatch.setattr(e.montador, "submit", lambda *a: (uma_vez(), submit(*a))[1])
    else:
        contar = pdf_util.contar_paginas
        monkeypatch.setattr(pdf_util, "contar_paginas", lambda dados: (uma_vez(), contar(dados))[1])


def _fim_do_envio(e, envio: dict) -> dict:
    fim = time.monotonic() + 60
    while time.monotonic() < fim:
        reg = e.banco.um("SELECT estado, erro_codigo FROM envios WHERE id::text = %s", (envio["id"],))
        if reg["estado"] != "montando":
            return reg
        time.sleep(0.1)
    pytest.fail("a montagem não terminou")


@pytest.mark.parametrize("momento", ["na fila", "montado"])
@pytest.mark.parametrize("encerrar", ["chave revogada", "chave vencida", "conta desativada"])
def test_acesso_encerrado_durante_a_montagem_nao_grava_o_arquivo(app_partes, chefe, ana, grande, e, monkeypatch, encerrar, momento):
    kid, h = _chave(ana, "arquivos:escrever")
    api = TestClient(app_partes, headers=h)
    antes = _objetos(e)
    envio = _mandar_tudo(api, grande)

    def acao():
        if encerrar == "chave vencida":
            e.banco.executar("UPDATE chaves_api SET expira_em = now() WHERE id::text = %s", (kid,))   # vence agora, com a montagem já começada
            return
        r = ana.delete(f"/api/v1/chaves-api/{kid}") if encerrar == "chave revogada" else chefe.patch(f"/api/v1/usuarios/{ana.id}", json={"ativo": False})
        assert r.status_code == 200, r.text

    _no_meio(monkeypatch, e, momento, acao)
    api.post(f"/api/v1/envios/{envio['id']}/concluir", json={})
    assert _fim_do_envio(e, envio) == {"estado": "falhou", "erro_codigo": "acesso_revogado"}
    assert e.banco.um("SELECT count(*) AS n FROM documentos WHERE dono_id::text = %s", (ana.id,))["n"] == 0
    assert _objetos(e) == antes   # nem o arquivo montado nem as partes ficam


@pytest.mark.parametrize("como", ["revogado", "vencido"])
def test_quem_deixou_de_ser_editor_durante_a_montagem_nao_grava_versao(app_partes, chefe, ana, grande, e, monkeypatch, como):
    bia = _conta(app_partes, chefe, "bia")
    doc = bia.enviar("Peça.pdf", sinteticos.peticao()).json()
    r = bia.post(f"/api/v1/arquivos/{doc['id']}/compartilhamentos", json={"tipo": "usuario", "alvo_id": ana.id, "papel": "editor", "confirmar_sem_verificacao": True})
    assert r.status_code == 201, r.text
    envio = _mandar_tudo(ana, grande, documento_id=doc["id"])
    cid = r.json()["id"]
    _no_meio(monkeypatch, e, "montado", (lambda: bia.delete(f"/api/v1/compartilhamentos/{cid}").raise_for_status()) if como == "revogado" else
             lambda: e.banco.executar("UPDATE compartilhamentos SET expira_em = now() WHERE id::text = %s", (cid,)))
    ana.post(f"/api/v1/envios/{envio['id']}/concluir", json={})
    assert _fim_do_envio(e, envio) == {"estado": "falhou", "erro_codigo": "nao_encontrado"}
    assert len(bia.get(f"/api/v1/arquivos/{doc['id']}").json()["versoes"]) == 1


def test_sair_da_conta_nao_interrompe_o_envio(ana, grande, e, monkeypatch):
    envio = _mandar_tudo(ana, grande)
    _no_meio(monkeypatch, e, "na fila", lambda: ana.delete("/api/v1/sessao").raise_for_status())
    ana.post(f"/api/v1/envios/{envio['id']}/concluir", json={})
    assert _fim_do_envio(e, envio)["estado"] == "concluido"   # como na fila de operações: sair não cancela o que foi pedido


def test_envio_por_chave_fica_na_auditoria_com_a_chave(app_partes, ana, grande, e):
    kid, h = _chave(ana, "arquivos:escrever")
    api = TestClient(app_partes, headers=h)
    doc = _concluir(api, _mandar_tudo(api, grande))["resultado"]
    reg = e.banco.um("SELECT canal, ator_tipo, detalhe FROM auditoria WHERE acao = 'documento.enviar' AND objeto_id = %s", (doc["id"],))
    assert (reg["canal"], reg["ator_tipo"], reg["detalhe"]["chave"]) == ("api", "chave_api", kid)


# ---------------------------------------------------------------------- limite por pessoa, cota e limpeza
def test_limite_de_envios_abertos_por_pessoa(ana, grande, e):
    abertos = [_abrir(ana, grande) for _ in range(envios.MAX_ABERTOS)]
    r = ana.post("/api/v1/envios", json={"nome": "a.pdf", "tamanho": 100})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "envios_abertos"
    assert ana.delete(f"/api/v1/envios/{abertos[0]['id']}").status_code == 200
    _abrir(ana, grande)
    # parado há horas não segura a pessoa: sai para dar lugar
    e.banco.executar("UPDATE envios SET atualizado_em = now() - interval '3 hours' WHERE id = %s", (abertos[1]["id"],))
    _abrir(ana, grande)
    assert ana.get(f"/api/v1/envios/{abertos[1]['id']}").status_code == 404


def test_desistir_apaga_as_partes(ana, grande, e):
    antes, envio = _objetos(e), _abrir(ana, grande)
    _parte(ana, envio, grande, 1), _parte(ana, envio, grande, 2)
    assert _objetos(e) == antes + 2
    assert ana.delete(f"/api/v1/envios/{envio['id']}").status_code == 200
    assert _objetos(e) == antes and ana.get(f"/api/v1/envios/{envio['id']}").status_code == 404


def test_manutencao_apaga_o_que_foi_abandonado(ana, grande, e, cfg):
    antes, velho, novo = _objetos(e), _abrir(ana, grande), _abrir(ana, grande)
    _parte(ana, velho, grande, 1), _parte(ana, novo, grande, 1)
    e.banco.executar("UPDATE envios SET atualizado_em = now() - interval '3 hours' WHERE id = %s", (velho["id"],))
    r = manutencao.executar(e.banco, e.arm, cfg)
    assert r["envios"]["envios"] >= 1 and r["envios"]["objetos"] >= 1
    assert _objetos(e) == antes + 1 and ana.get(f"/api/v1/envios/{novo['id']}").status_code == 200


def test_partes_contam_na_cota_e_a_montagem_nao_conta_em_dobro(app_partes, chefe, e, grande):
    org = chefe.post("/api/v1/organizacoes", json={
        "nome": f"Org {uuid.uuid4().hex[:6]}", "admin_nome": "Admin", "admin_email": f"o{uuid.uuid4().hex[:8]}@teste.local", "cota_bytes": 12 * MB})
    assert org.status_code == 201, org.text
    d = org.json()
    u = Usuario(app_partes, d["admin"]["email"], d["admin"]["senha_inicial"])
    assert _concluir(u, _mandar_tudo(u, grande))["estado"] == "concluido"   # 9 MB em 12: em dobro não caberia
    r = u.post("/api/v1/envios", json={"nome": "b.pdf", "tamanho": len(grande)})
    assert r.status_code == 507 and r.json()["erro"]["codigo"] == "cota_excedida"


def test_montagem_interrompida_recomeca(ana, grande, e):
    envio = _mandar_tudo(ana, grande)
    e.banco.executar("UPDATE envios SET estado = 'montando', montagem_ate = now() - interval '1 second' WHERE id = %s", (envio["id"],))
    assert _concluir(ana, envio)["estado"] == "concluido"


def test_politica_contra_javascript_vale_para_o_arquivo_em_partes(ana, chefe):
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(sinteticos.peticao_com_javascript())))
    w.add_attachment("anexo.bin", os.urandom(3 * MB))
    b = io.BytesIO()
    w.write(b)
    try:
        assert chefe.c.put("/api/v1/politicas", json={"entrada_recusar_javascript": True}, headers=chefe._h()).status_code == 200
        r = _concluir(ana, _mandar_tudo(ana, b.getvalue()))
        assert r["estado"] == "falhou" and r["erro"]["codigo"] == "politica_entrada"
    finally:
        chefe.c.put("/api/v1/politicas", json={"entrada_recusar_javascript": False}, headers=chefe._h())


# ---------------------------------------------------------------------- memória
def test_montar_e_abrir_nao_carrega_o_arquivo(ana, grande):
    envio = _mandar_tudo(ana, grande)
    pico = _pico(lambda: _concluir(ana, envio))
    assert pico < 5 * MB, f"{pico / MB:.1f} MB"   # o maior pedaço em claro é uma parte, de 2 MB
    v = ana.get(f"/api/v1/envios/{envio['id']}").json()["resultado"]["versao_atual"]["id"]
    for rota in ("paginas", "metadados", "marcadores", "anexos"):
        pico = _pico(lambda: ana.get(f"/api/v1/versoes/{v}/{rota}").raise_for_status())
        assert pico < 4 * MB, f"{rota}: {pico / MB:.1f} MB"


def test_leitura_direta_devolve_os_mesmos_bytes_e_percebe_adulteracao(e, grande, tmp_path):
    with e.arm.reter(grande) as c:
        f = c.direto()
        for pos, n in ((0, 5), (len(grande) - 300, 300), (256 * 1024 - 7, 20), (5 * MB + 3, 700_000), (len(grande), 10)):
            f.seek(pos)
            assert f.read(n) == grande[pos:pos + n]
        assert f.seek(-10, 2) == len(grande) - 10 and f.read() == grande[-10:]
        c._arquivo.seek(12 + 3 * MB)
        c._arquivo.write(b"adulterado")
        c._arquivo.flush()
        f.seek(3 * MB)
        with pytest.raises(armazenamento.ErroIntegridade):
            f.read(10)


def test_leitura_direta_recusa_trazer_tudo(e, grande, monkeypatch):
    """O pypdf lê o arquivo inteiro quando o índice está quebrado: com 600 MB isso derrubaria a plataforma."""
    monkeypatch.setattr(armazenamento, "MAX_LEITURA_INTEIRA", MB)
    with e.arm.reter(grande) as c:
        with pytest.raises(OSError):
            c.direto().read()


def test_recorte_leva_so_as_paginas_pedidas():
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link
    w = PdfWriter()
    for i in range(12):
        w.add_blank_page(200 + i, 300)
    w.add_annotation(4, Link(rect=(10, 10, 50, 50), target_page_index=11))   # um link não pode trazer a página de destino
    b = io.BytesIO()
    w.write(b)
    recorte = ocr_blocos.recortar_paginas(io.BytesIO(b.getvalue()), range(5, 8))
    assert [float(p.mediabox.width) for p in PdfReader(io.BytesIO(recorte)).pages] == [204, 205, 206]
    assert b"/MediaBox [ 0 0 211 300 ]" not in recorte and b"211" not in recorte


# ---------------------------------------------------------------------- o que cabe em cada operação
def _cap(config, **extra):
    """Os valores da tabela de docs/instalacao.md para PDFs de até 600 MB."""
    base = dict(max_upload_mb=95, max_arquivo_mb=600, max_entradas_mb=300, memoria_nucleo_mb=8192, tmp_nucleo_mb=3072, memoria_trabalhador_mb=4096,
                memoria_verificador_mb=3072)
    return dataclasses.replace(config, **{**base, **extra})


def test_operacoes_grandes_cabem_com_a_memoria_recomendada(config):
    """As medidas de cada operação estão em test_z_operacoes_grandes.py."""
    c = _cap(config)
    for op in ("dividir", "dividir_tamanho", "comprimir", "girar", "unir", "ocr", "assinar_token", "validar_assinaturas", "verificar_tarjas"):
        assert capacidade.maximo_mb(c, op) == 600, op


def test_valores_recomendados_sao_os_do_guia():
    guia = (Path(__file__).resolve().parents[2] / "docs" / "instalacao.md").read_text(encoding="utf-8")
    trecho = guia[guia.index("### Arquivos acima de 100 MB"):]
    for linha in ("AUTOSPDF_MAX_ARQUIVO_MB=600", "AUTOSPDF_MEMORIA_NUCLEO=8g", "AUTOSPDF_TMP_NUCLEO=3g", "AUTOSPDF_MEMORIA_TRABALHADOR=4g",
                  "AUTOSPDF_MEMORIA_VERIFICADOR=4g", "AUTOSPDF_TMP_VERIFICADOR=2g"):
        assert linha in trecho, linha


def test_pouca_memoria_reduz_o_limite_em_vez_de_derrubar(config):
    c = _cap(config, memoria_nucleo_mb=3072, tmp_nucleo_mb=1536)
    assert 240 <= capacidade.maximo_mb(c, "dividir") < 300
    assert capacidade.maximo_mb(_cap(config, memoria_trabalhador_mb=2048), "ocr") < 600


@pytest.mark.parametrize("memoria_mb, cabe", [(2300, False), (2700, False), (3072, False), (4096, True)])
def test_nucleo_so_recebe_300_mb_com_folga_sobre_a_medida(config, memoria_mb, cabe):
    """Com 2,3 e 2,7 GB o sistema matou o núcleo ao dividir 302 MB. Com 3 GB, passou com 2.953 MB de pico, mas recém-ligado: depois de muitas
    operações ele ocupa bem mais fora do teto do Java, e foi assim que caiu com 589 MB em 6 GB."""
    assert (capacidade.maximo_mb(_cap(config, memoria_nucleo_mb=memoria_mb), "dividir") >= 300) is cabe


def test_trabalho_grande_devolve_a_memoria_ao_sistema(monkeypatch):
    pedidos = []
    biblioteca = type("C", (), {"malloc_trim": staticmethod(pedidos.append)})
    monkeypatch.setattr(memoria.sys, "platform", "linux")
    monkeypatch.setattr(memoria.ctypes, "CDLL", lambda nome: biblioteca)
    memoria.devolver_ao_sistema()
    monkeypatch.setattr(memoria.ctypes, "CDLL", lambda nome: object())   # biblioteca C sem a função
    memoria.devolver_ao_sistema()
    assert pedidos == [0]


def test_configuracao_padrao_nao_perde_nada(config):
    c = dataclasses.replace(config, max_upload_mb=100, max_arquivo_mb=0, max_entradas_mb=300, memoria_nucleo_mb=3072, tmp_nucleo_mb=1536,
                            memoria_trabalhador_mb=2048, memoria_verificador_mb=1536)
    assert c.max_arquivo_bytes == 100 * MB
    for op in ("dividir", "comprimir", "ocr", "unir", "organizar_paginas", "comparar"):   # um arquivo tem até 100 MB; juntos, o núcleo limita
        assert capacidade.maximo_mb(c, op) >= (240 if catalogo.OPERACOES[op].componente == "nucleo-stirling" else 300), op


def test_arquivo_que_nao_cabe_e_recusado_antes_da_fila(ana, grande, e, monkeypatch):
    v = _concluir(ana, _mandar_tudo(ana, grande))["resultado"]["versao_atual"]["id"]
    monkeypatch.setattr(e, "config", dataclasses.replace(e.config, memoria_nucleo_mb=240))
    r = ana.post("/api/v1/operacoes/comprimir", json={"entradas": [v], "parametros": {}})
    assert r.status_code == 413 and r.json()["erro"]["codigo"] == "arquivo_grande_para_operacao"
    assert "Comprimir" in r.json()["erro"]["mensagem"] and "MB" in r.json()["erro"]["mensagem"]
    assert ana.get("/api/v1/trabalhos").json()["trabalhos"] == []


def test_automacao_da_pasta_que_nao_cabe_nao_impede_a_entrada(ana, grande, e, monkeypatch):
    """O limite é o do passo: o núcleo desta instalação não aguenta comprimir um arquivo desse tamanho."""
    monkeypatch.setattr(e, "config", dataclasses.replace(e.config, memoria_nucleo_mb=240))
    r = ana.post("/api/v1/automacoes", json={"nome": "Ao chegar", "pasta_monitorada": "/Entrada", "destino": "novo_documento",
                                             "passos": [{"operacao": "comprimir", "parametros": {}}]})
    assert r.status_code == 201, r.text
    doc = _concluir(ana, _mandar_tudo(ana, grande, pasta="/Entrada"))["resultado"]
    assert doc["automacao"]["estado"] == "nao_executada" and "MB" in doc["automacao"]["motivo"]


def test_funcao_que_precisa_do_arquivo_inteiro_recusa_com_o_limite(ana, grande, e, monkeypatch):
    v = _concluir(ana, _mandar_tudo(ana, grande))["resultado"]["versao_atual"]["id"]
    monkeypatch.setattr(e.memoria, "total", 4 * MB)
    r = ana.get(f"/api/v1/versoes/{v}/campos")
    assert r.status_code == 413 and r.json()["erro"]["codigo"] == "arquivo_grande_para_operacao" and "2 MB" in r.json()["erro"]["mensagem"]
    assert ana.get(f"/api/v1/versoes/{v}/paginas").status_code == 200


def test_eu_informa_os_dois_limites(ana):
    assert ana.get("/api/v1/eu").json()["envio"] == {"max_pedido_bytes": 2 * MB, "max_arquivo_bytes": 12 * MB}


def test_dois_trabalhos_grandes_nao_rodam_juntos(e):
    um, outro = e.executor(), e.executor()
    trabalhos.iniciar_trabalhadores([])   # nenhuma linha: só confere que a lista vazia é aceita
    outro.memoria = um.memoria
    um._avancar = outro._avancar = lambda *_: None
    entrou = threading.Event()

    def segundo():
        with outro._lugar_na_memoria(0.6):
            entrou.set()

    with um._lugar_na_memoria(0.6):
        th = threading.Thread(target=segundo, daemon=True)
        th.start()
        assert not entrou.wait(0.5)
    assert entrou.wait(5)
    th.join(5)


def test_dois_trabalhos_pequenos_rodam_juntos(e):
    um, outro = e.executor(), e.executor()
    outro.memoria = um.memoria
    um._avancar = outro._avancar = lambda *_: None
    with um._lugar_na_memoria(0.4), outro._lugar_na_memoria(0.4):
        pass


def test_prazo_cresce_com_o_arquivo():
    op = catalogo.OPERACOES["comprimir"]
    assert capacidade.com_prazo(op, 100 * MB) is op and capacidade.com_prazo(op, 600 * MB).timeout_s == 6 * op.timeout_s
    assert capacidade.com_prazo(catalogo.OPERACOES["ocr"], 600 * MB) is catalogo.OPERACOES["ocr"]   # já conta por bloco de páginas


def test_ocr_sem_blocos_recusa_o_que_o_nucleo_nao_aguenta(e, monkeypatch):
    ex = e.executor()
    monkeypatch.setattr(ex, "config", dataclasses.replace(e.config, tmp_nucleo_mb=4))
    monkeypatch.setattr(ex.stirling, "chamar", lambda *a, **k: pytest.fail("não devia chegar ao núcleo"))
    with pytest.raises(trabalhos.ErroTrabalho) as erro:
        ex._ocr(catalogo.OPERACOES["ocr"], {"documento_nome": "a.pdf"}, b"%PDF-1.7 nao abre" + b"x" * (2 * MB), {})
    assert erro.value.codigo == "arquivo_grande_para_operacao"


@pytest.mark.parametrize("texto, mb", [("3g", 3072), ("1536m", 1536), ("1.5G", 1536), ("2gb", 2048), ("1073741824", 1024), ("", 0), ("muita", 0)])
def test_memoria_como_o_docker_escreve(monkeypatch, texto, mb):
    monkeypatch.setenv("AUTOSPDF_MEMORIA_NUCLEO", texto)
    assert configuracao._mb("MEMORIA_NUCLEO") == mb


def test_o_pedido_ao_nucleo_solta_o_arquivo_ao_terminar():
    """O httpx deixa pedido e resposta num ciclo: sem fechar o corpo, um PDF de 600 MB ficaria na memória até a coleta de lixo."""
    class Nucleo(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", "7")
            self.end_headers()
            self.wfile.write(b"%PDF-ok")

        def log_message(self, *_):
            pass

    servidor = ThreadingHTTPServer(("127.0.0.1", 0), Nucleo)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    dados = b"%PDF-1.7 " + os.urandom(100_000)
    antes = sys.getrefcount(dados)
    gc.disable()
    try:
        assert Stirling(f"http://127.0.0.1:{servidor.server_address[1]}").chamar("/x", [("a.pdf", dados)], {}).conteudo == b"%PDF-ok"
        assert sys.getrefcount(dados) == antes
    finally:
        gc.enable()
        servidor.shutdown()


@pytest.mark.parametrize("op, pico_mb", [("dividir_tamanho", 1533), ("dividir", 1276), ("ocr", 1269)])
def test_conta_do_trabalhador_tem_folga_sobre_o_pico_medido(config, op, pico_mb):
    """Picos com 302 MB. Com 2% de folga, o segundo trabalho grande de uma sequência derrubou o contêiner."""
    assert capacidade.maximo_mb(_cap(config, memoria_trabalhador_mb=int(pico_mb * 1.1)), op) < 302
