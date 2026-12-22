"""Numeração Bates contínua em vários PDFs (PDF-34), feita pelo PdfCraft em processo isolado."""

from __future__ import annotations

import io
import struct

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject

from autospdf import sinteticos
from imagem_png import caixa_escura

P = sinteticos.Pagina


def _doc(titulo: str, paginas: int) -> bytes:
    return sinteticos.montar_pdf([P().texto(72, 760, f"{titulo} {i}", 20) for i in range(1, paginas + 1)], titulo)


def _editado(dados: bytes, acao) -> bytes:
    w = PdfWriter(clone_from=io.BytesIO(dados))
    acao(w)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _enviar(usuario, *documentos: tuple[str, bytes]) -> list[str]:
    return [usuario.enviar(n, d).json()["versao_atual"]["id"] for n, d in documentos]


def _rodar(usuario, executor, entradas, **params):
    r, t = usuario.operar("bates_varios", entradas, executor, **params)
    assert r.status_code == 202, r.text
    return t


def _baixar(usuario, vid) -> PdfReader:
    return PdfReader(io.BytesIO(usuario.get(f"/api/v1/versoes/{vid}/conteudo").content))


def _textos(usuario, vid) -> list[str]:
    return [" ".join(p.extract_text().split()) for p in _baixar(usuario, vid).pages]


def test_numeracao_continua_de_um_documento_para_o_outro(contas, executor, estado):
    ana = contas["ana"]
    ids = _enviar(ana, ("Contrato.pdf", _doc("Contrato", 2)), ("Laudo.pdf", _doc("Laudo", 3)), ("Recibo.pdf", _doc("Recibo", 1)))
    t = _rodar(ana, executor, ids, prefixo="DOC-", inicio=98, digitos=4)
    assert t["estado"] == "concluido", t["erro"]
    saidas = [s["versao_id"] for s in t["resultado"]["saidas"]]
    assert [_textos(ana, v) for v in saidas] == [
        ["Contrato 1 DOC-0098", "Contrato 2 DOC-0099"], ["Laudo 1 DOC-0100", "Laudo 2 DOC-0101", "Laudo 3 DOC-0102"], ["Recibo 1 DOC-0103"]]
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["proximo"] == 104
    assert conf["intervalos"] == [{"primeiro": "DOC-0098", "ultimo": "DOC-0099", "paginas": 2}, {"primeiro": "DOC-0100", "ultimo": "DOC-0102", "paginas": 3},
                                  {"primeiro": "DOC-0103", "ultimo": "DOC-0103", "paginas": 1}]
    with estado.banco.conexao() as c:  # cada resultado deriva só do seu documento
        origem = {str(r["versao_id"]): str(r["origem_versao_id"]) for r in
                  c.execute("SELECT versao_id, origem_versao_id FROM derivacoes WHERE versao_id = ANY(%s::uuid[])", (saidas,)).fetchall()}
        assert c.execute("SELECT count(*) AS n FROM derivacoes WHERE versao_id = ANY(%s::uuid[])", (saidas,)).fetchone()["n"] == 3
    assert origem == dict(zip(saidas, ids))
    assert _textos(ana, ids[0]) == ["Contrato 1", "Contrato 2"]  # os originais continuam sem número
    nomes = {d["nome"] for d in ana.get("/api/v1/arquivos").json()["arquivos"]}
    assert {"Contrato (Bates).pdf", "Laudo (Bates).pdf", "Recibo (Bates).pdf"} <= nomes


@pytest.mark.parametrize("prefixo, sufixo, esperado", [
    ("2026", "", "2026001"), ("Ação nº ", " – José", "Ação nº 001 – José"), ("", "", "001"), ('"x" ', "", '"x" 001'), ("true", "", "true001")])
def test_prefixo_e_sufixo_literais(contas, executor, prefixo, sufixo, esperado):
    """A linha de comando do PdfCraft leria "2026" e "true" como número e lógico se fossem passados sem aspas."""
    ana = contas["ana"]
    t = _rodar(ana, executor, _enviar(ana, ("A.pdf", _doc("A", 1))), prefixo=prefixo, sufixo=sufixo, digitos=3)
    assert t["estado"] == "concluido", t["erro"]
    assert _textos(ana, t["resultado"]["saidas"][0]["versao_id"]) == [f"A 1 {esperado}"]


def test_numero_em_pe_e_visivel_em_pagina_girada_ou_recortada(contas, executor):
    ana = contas["ana"]
    branco = sinteticos.montar_pdf([P()], "Em branco")
    girada = _editado(branco, lambda w: w.pages[0].rotate(90))

    def recortar(w):
        w.pages[0].cropbox = RectangleObject([50, 300, 400, 800])

    t = _rodar(ana, executor, _enviar(ana, ("G.pdf", girada), ("R.pdf", _editado(branco, recortar))), prefixo="DOC-")
    for s in t["resultado"]["saidas"]:
        png = ana.get(f"/api/v1/versoes/{s['versao_id']}/paginas/1/miniatura?largura=800").content
        larg, alt = struct.unpack(">II", png[16:24])
        x0, y0, x1, y1 = caixa_escura(png)
        assert x1 - x0 > 3 * (y1 - y0) and y0 > alt * 0.85 and abs((x0 + x1) / 2 - larg / 2) < larg * 0.05, (x0, y0, x1, y1, larg, alt)


def test_preserva_marcadores_e_anexos(contas, executor):
    ana = contas["ana"]

    def acao(w):
        w.add_outline_item(title="Capítulo", page_number=0)
        w.add_attachment("a.txt", b"x")

    t = _rodar(ana, executor, _enviar(ana, ("M.pdf", _editado(_doc("M", 1), acao))))
    r = _baixar(ana, t["resultado"]["saidas"][0]["versao_id"])
    assert [m.title for m in r.outline] == ["Capítulo"] and [a.name for a in r.attachment_list] == ["a.txt"]


def test_um_documento_protegido_interrompe_tudo_e_diz_qual(contas, executor):
    ana = contas["ana"]
    cifrado = _editado(_doc("B", 1), lambda w: w.encrypt("segredo"))
    antes = len(ana.get("/api/v1/arquivos").json()["arquivos"])
    t = _rodar(ana, executor, _enviar(ana, ("A.pdf", _doc("A", 1)), ("B.pdf", cifrado)))
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pdf_protegido" and "documento 2" in t["erro"]["mensagem"], t
    assert len(ana.get("/api/v1/arquivos").json()["arquivos"]) <= antes + 2  # só os enviados


def test_numeros_que_nao_cabem_nos_digitos(contas, executor):
    ana = contas["ana"]
    t = _rodar(ana, executor, _enviar(ana, ("A.pdf", _doc("A", 2))), digitos=2, inicio=99)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "digitos_insuficientes", t


@pytest.mark.parametrize("params", [{"prefixo": "a#b"}, {"prefixo": "a>>b"}, {"prefixo": "漢"}, {"sufixo": "x\ny"}, {"prefixo": "x" * 41},
                                    {"digitos": 0}, {"digitos": 13}, {"inicio": 0}])
def test_pedidos_invalidos(contas, params):
    ana = contas["ana"]
    r = ana.post("/api/v1/operacoes/bates_varios", json={"entradas": _enviar(ana, ("A.pdf", _doc("A", 1))), "parametros": params})
    assert r.status_code == 422, r.text


def test_assinado_exige_confirmacao_e_alheio_e_negado(contas, executor):
    ana = contas["ana"]
    ids = _enviar(ana, ("P.pdf", sinteticos.peticao_assinada()))
    r = ana.post("/api/v1/operacoes/bates_varios", json={"entradas": ids, "parametros": {}})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao"
    r = contas["bruno"].post("/api/v1/operacoes/bates_varios", json={"entradas": ids, "parametros": {}})
    assert r.status_code == 404
