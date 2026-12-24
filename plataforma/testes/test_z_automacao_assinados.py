"""Pasta monitorada que também processa PDF com assinatura digital, só depois do aceite de quem criou a automação (ADR 90)."""

from __future__ import annotations

import hashlib
import io
import uuid

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from autospdf import riscos, sinteticos

ACEITE = riscos.RISCOS["pasta_pdf_assinado"].aceite
PASSOS = [{"operacao": "numerar_paginas", "parametros": {}}]


def _doc(u, pasta, dados, nome="Peça.pdf"):
    r = u.c.post("/api/v1/arquivos", files={"arquivo": (nome, dados, "application/pdf")}, data={"pasta": pasta},
                 headers={"X-CSRF-Token": u.c.cookies["autospdf_csrf"]})
    assert r.status_code == 201, r.text
    return r.json()


def _criar(u, pasta, **mais):
    return u.post("/api/v1/automacoes", json={"nome": "Entrada", "pasta_monitorada": pasta, "passos": PASSOS, **mais})


def _aceita(u, pasta, **mais):
    r = _criar(u, pasta, processar_assinados=True, aceite_riscos=ACEITE, **mais)
    assert r.status_code == 201, r.text
    return r.json()


def _codigo(r):
    return r.status_code, r.json().get("erro", {}).get("codigo")


@pytest.fixture()
def ana(contas):
    u = contas["ana"]
    antes = {a["id"] for a in u.get("/api/v1/automacoes").json()["automacoes"]}
    yield u
    for a in u.get("/api/v1/automacoes").json()["automacoes"]:
        if a["id"] not in antes:
            u.delete(f"/api/v1/automacoes/{a['id']}")


@pytest.fixture()
def pasta():
    return f"/Assinados {uuid.uuid4().hex[:8]}"


def test_desligada_por_padrao(ana, pasta):
    assert _criar(ana, pasta).json()["processar_assinados"] is False
    assert _doc(ana, pasta, sinteticos.peticao_assinada())["automacao"]["estado"] == "nao_executada"


@pytest.mark.parametrize("aceite", ["", "pasta_pdf_assinado:0", "office_macro:1"])
def test_ligar_exige_ler_e_aceitar_os_riscos(ana, pasta, aceite):
    r = _criar(ana, pasta, processar_assinados=True, aceite_riscos=aceite)
    assert _codigo(r) == (409, "risco_requer_aceite")
    risco = r.json()["erro"]["risco"]
    assert risco["aceite"] == ACEITE and risco["pontos"] and risco["declaracao"]
    assert pasta not in {a["pasta_monitorada"] for a in ana.get("/api/v1/automacoes").json()["automacoes"]}


def test_com_o_aceite_o_assinado_e_processado_e_o_original_nao_muda(ana, executor, pasta):
    a = _aceita(ana, pasta, destino="nova_versao")   # mesmo assim, o resultado do assinado sai em arquivo à parte
    assert a["processar_assinados"] is True
    dados = sinteticos.peticao_assinada()
    d = _doc(ana, pasta, dados)
    assert d["automacao"]["estado"] == "enfileirada", d["automacao"]
    executor.executar_pendentes()
    t = ana.get(f"/api/v1/trabalhos/{d['automacao']['trabalho_id']}").json()
    assert t["estado"] == "concluido", t
    novo = t["resultado"]["saidas"][0]
    assert novo["documento_id"] != d["id"]
    assert len(PdfReader(io.BytesIO(ana.get(f"/api/v1/versoes/{novo['versao_id']}/conteudo").content)).pages) == len(PdfReader(io.BytesIO(dados)).pages)
    versoes = ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]
    assert [(v["id"], v["assinado"]) for v in versoes] == [(d["versao_atual"]["id"], True)]
    guardado = ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content
    assert hashlib.sha256(guardado).digest() == hashlib.sha256(dados).digest()


def test_o_pdf_comum_segue_o_destino_escolhido(ana, executor, pasta):
    _aceita(ana, pasta, destino="nova_versao")
    d = _doc(ana, pasta, sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 760, "Comum", 20)], "Comum"))
    executor.executar_pendentes()
    t = ana.get(f"/api/v1/trabalhos/{d['automacao']['trabalho_id']}").json()
    assert t["resultado"]["saidas"][0]["documento_id"] == d["id"]


def test_chave_de_api_nao_aceita_pela_pessoa(app, ana, pasta):
    r = ana.post("/api/v1/chaves-api", json={"nome": "Integração", "escopos": ["operacoes:executar", "arquivos:ler", "arquivos:escrever"]})
    assert r.status_code == 201, r.text
    api = TestClient(app, headers={"Authorization": f"Bearer {r.json()['chave']}"})
    corpo = {"nome": "Entrada", "passos": PASSOS, "pasta_monitorada": pasta, "processar_assinados": True, "aceite_riscos": ACEITE}
    assert _codigo(api.post("/api/v1/automacoes", json=corpo)) == (403, "risco_exige_pessoa")
    a = _criar(ana, pasta).json()
    assert _codigo(api.patch(f"/api/v1/automacoes/{a['id']}", json={"processar_assinados": True, "aceite_riscos": ACEITE})) == (403, "risco_exige_pessoa")
    # desligar é sempre permitido
    assert ana.patch(f"/api/v1/automacoes/{a['id']}", json={"processar_assinados": True, "aceite_riscos": ACEITE}).json()["processar_assinados"] is True
    assert api.patch(f"/api/v1/automacoes/{a['id']}", json={"processar_assinados": False}).json()["processar_assinados"] is False


def test_o_aceite_vale_para_aquela_pasta(ana, pasta):
    a = _aceita(ana, pasta)
    url = f"/api/v1/automacoes/{a['id']}"
    assert ana.patch(url, json={"nome": "Outro nome", "processar_assinados": True}).json()["processar_assinados"] is True   # já aceito
    assert ana.patch(url, json={"nome": "De novo", "pasta_monitorada": pasta}).json()["processar_assinados"] is True          # a mesma pasta
    assert _codigo(ana.patch(url, json={"pasta_monitorada": pasta + "/B", "processar_assinados": True})) == (409, "risco_requer_aceite")
    assert ana.get(url).json()["pasta_monitorada"] == pasta
    assert ana.patch(url, json={"pasta_monitorada": pasta + "/B"}).json()["processar_assinados"] is False
    r = ana.patch(url, json={"pasta_monitorada": pasta + "/C", "processar_assinados": True, "aceite_riscos": ACEITE})
    assert r.json()["processar_assinados"] is True
    assert ana.patch(url, json={"pasta_monitorada": None}).json()["processar_assinados"] is False


def test_sem_pasta_nao_ha_o_que_aceitar(ana):
    r = ana.post("/api/v1/automacoes", json={"nome": "Sem pasta", "passos": PASSOS, "processar_assinados": True, "aceite_riscos": ACEITE})
    assert _codigo(r) == (422, "sem_pasta_monitorada")


def test_mudar_o_texto_dos_riscos_invalida_o_aceite_antigo(ana, estado, pasta):
    a = _aceita(ana, pasta)
    with estado.banco.conexao() as c:
        c.execute("UPDATE automacoes SET aceite_assinados = 'pasta_pdf_assinado:0' WHERE id = %s", (a["id"],))
    assert ana.get(f"/api/v1/automacoes/{a['id']}").json()["processar_assinados"] is False
    assert _doc(ana, pasta, sinteticos.peticao_assinada())["automacao"]["estado"] == "nao_executada"


def test_o_aceite_e_o_disparo_ficam_na_auditoria(ana, pasta):
    a = _aceita(ana, pasta)
    _doc(ana, pasta, sinteticos.peticao_assinada())
    rs = [x for x in ana.get("/api/v1/auditoria?limite=30").json()["registros"] if x["objeto_id"] == a["id"]]
    aceito = next(x for x in rs if x["acao"] == "risco.aceitar")
    assert aceito["objeto_tipo"] == "automacao" and aceito["detalhe"]["aceite"] == ACEITE
    disparo = next(x for x in rs if x["acao"] == "automacao.disparar")
    assert disparo["resultado"] == "sucesso" and disparo["detalhe"]["assinado"] is True
    # salvar de novo sem mudar o aceite não registra outro
    ana.patch(f"/api/v1/automacoes/{a['id']}", json={"processar_assinados": True})
    rs = [x for x in ana.get("/api/v1/auditoria?limite=30").json()["registros"] if x["objeto_id"] == a["id"] and x["acao"] == "risco.aceitar"]
    assert len(rs) == 1
