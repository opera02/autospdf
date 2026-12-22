"""Contrato do pdfcraft-cli: interpretação falha fechada (não exige núcleo nem banco)."""

from __future__ import annotations

import json

import pytest

from autospdf.adaptadores.pdfcraft import InfoDocumento, interpretar_auditoria, interpretar_info

INFO_OK = InfoDocumento(True, 2)
ACHADO = {"page": 1, "kind": "covered-text", "rect": [1, 2, 3, 4], "covered_text": "SEGREDO-123"}


def saida(**kw):
    base = {"file": "entrada.pdf", "findings": [ACHADO], "count": 1}
    base.update(kw)
    return json.dumps(base).encode()


def test_achado_valido_descarta_texto_coberto():
    r = interpretar_auditoria(1, saida(), INFO_OK)
    assert r.estado == "indicios" and r.achados[0].texto_extraivel is True
    assert "SEGREDO-123" not in json.dumps(r.como_dict()) and "entrada.pdf" not in json.dumps(r.como_dict())


def test_sem_achados_exige_info_legivel():
    vazio = json.dumps({"file": "x", "findings": [], "count": 0}).encode()
    assert interpretar_auditoria(0, vazio, INFO_OK).estado == "sem_indicios"
    assert interpretar_auditoria(0, vazio, None).estado == "inconclusiva"
    assert interpretar_auditoria(0, vazio, InfoDocumento(False)).codigo == "arquivo_ilegivel"
    assert interpretar_auditoria(0, vazio, InfoDocumento(True, 1, cifrado=True)).codigo == "arquivo_cifrado"


@pytest.mark.parametrize("codigo,bruto", [
    (1, b""), (1, b"nao e json"), (0, b"[]"),
    (1, saida(count=2)), (1, saida(findings="x")), (1, saida(count="1")),
    (1, saida(findings=[{**ACHADO, "page": 0}])), (1, saida(findings=[{**ACHADO, "page": True}])),
    (1, saida(findings=[{**ACHADO, "page": 3}])),  # além do total de páginas
    (1, saida(findings=[{**ACHADO, "kind": "outro"}])), (1, saida(findings=[{**ACHADO, "rect": [1, 2, 3]}])),
    (1, saida(findings=[{**ACHADO, "rect": [1, 2, 3, "4"]}])), (1, saida(findings=[{**ACHADO, "covered_text": 5}])),
    (0, saida()),  # código 0 com achados: contraditório
    (1, json.dumps({"file": "x", "findings": [], "count": 0}).encode()),  # código != 0 sem achados: erro de execução
])
def test_desvios_viram_inconclusiva(codigo, bruto):
    r = interpretar_auditoria(codigo, bruto, INFO_OK)
    assert r.estado == "inconclusiva"
    assert "SEGREDO-123" not in json.dumps(r.como_dict())


def test_info():
    assert interpretar_info(1, b"") == InfoDocumento(False)
    assert interpretar_info(0, b'{"pages": 0, "encrypted": false, "repairs": []}').legivel is False
    assert interpretar_info(0, b'{"pages": "2", "encrypted": false, "repairs": []}').legivel is False
    i = interpretar_info(0, b'{"pages": 3, "encrypted": false, "repairs": ["x"]}')
    assert i.legivel and i.paginas == 3 and i.reparos == 1
