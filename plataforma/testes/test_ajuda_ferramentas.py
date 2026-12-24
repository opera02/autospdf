"""Toda ferramenta explica onde o resultado aparece, com um exemplo e as ferramentas parecidas (ADR 88)."""

from __future__ import annotations

import re

import pytest

from autospdf import catalogo
from autospdf.ajuda import AJUDA

LIMITES = {"resultado": 330, "quando": 190, "atencao": 270}
FERRAMENTAS = {o.nome for o in catalogo.OPERACOES.values()}
TELAS = {"Atividade", "Conta", "Meus arquivos"}


def test_toda_ferramenta_tem_ajuda():
    assert set(AJUDA) == set(catalogo.OPERACOES)


@pytest.mark.parametrize("op", sorted(AJUDA))
def test_o_texto_e_curto_e_aponta_para_o_que_existe(op):
    a = AJUDA[op]
    assert set(a) <= {"resultado", "quando", "atencao", "veja"} and a["resultado"] and a["quando"]
    for campo, maximo in LIMITES.items():
        texto = a.get(campo, "")
        assert len(texto) <= maximo and "—" not in texto and (not texto or texto.endswith(".")), campo
        for nome in re.findall(r"use “([^”]+)”", texto):
            assert nome in FERRAMENTAS or nome == "Baixar folha separadora", nome
    veja = a.get("veja", [])
    assert len(veja) <= 3 and op not in veja and set(veja) <= set(catalogo.OPERACOES)


def test_o_que_nao_muda_a_pagina_diz_onde_ver():
    """O pedido que deu origem a isto: “anexa, mas não aparece no PDF?”"""
    assert "não viram páginas" in AJUDA["adicionar_anexos"]["resultado"] and "clipe" in AJUDA["adicionar_anexos"]["resultado"]
    assert "Unir PDFs" in AJUDA["adicionar_anexos"]["atencao"]
    for op in ("editar_marcadores", "metadados", "renomear_anexo", "excluir_anexos", "carimbo_tempo"):
        assert re.search(r"\bpáginas?\b", AJUDA[op]["resultado"]), op


def test_a_tela_recebe_a_ajuda(admin):
    ops = {o["id"]: o for o in admin.get("/api/v1/operacoes").json()["operacoes"]}
    assert ops["adicionar_anexos"]["ajuda"] == AJUDA["adicionar_anexos"]
    assert all(o["ajuda"]["resultado"] for o in ops.values())
