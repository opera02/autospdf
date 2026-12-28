"""Desenhar na página (PDF-32): tinta à mão livre, marca-texto livre, linha, seta, polígono, nuvem, elipse e carimbos em
português, pelo PdfCraft, com conferência independente e o original preservado (ADR 68)."""

from __future__ import annotations

import io

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import FloatObject, NameObject

from autospdf import carimbos, catalogo, desenhos, sinteticos
from autospdf.adaptadores.pdfcraft import conferir_desenhos

P = sinteticos.Pagina
PG = {"cor": "#1565C0", "espessura": 2}


def _doc(girar_segunda: bool = False) -> bytes:
    d = sinteticos.montar_pdf([P().texto(72, 760, "Peticao inicial", 20), P().texto(72, 760, "Pedidos", 20)], "Peticao")
    if not girar_segunda:
        return d
    w, b = PdfWriter(clone_from=io.BytesIO(d)), io.BytesIO()
    w.pages[1].rotate(90)
    w.write(b)
    return b.getvalue()


def _anots(pdf: bytes) -> list[list[dict]]:
    return [[a.get_object() for a in (pg.get("/Annots") or []) if a.get_object().get("/Subtype") != "/Popup"] for pg in PdfReader(io.BytesIO(pdf)).pages]


def _saida(u, t) -> bytes:
    assert t["estado"] == "concluido", t["erro"]
    return u.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content


def _versao(u, dados: bytes) -> str:
    return u.enviar("Peticao.pdf", dados).json()["versao_atual"]["id"]


def test_cada_forma_vira_a_anotacao_certa_no_lugar_certo(contas, executor):
    ana, original = contas["ana"], _doc()
    vid = _versao(ana, original)
    formas = [
        {"tipo": "tinta", "pagina": 1, "tracos": [[[0.1, 0.2], [0.15, 0.25], [0.2, 0.2]], [[0.3, 0.2], [0.35, 0.25]]], **PG},
        {"tipo": "marca_texto", "pagina": 1, "tracos": [[[0.1, 0.1], [0.4, 0.1]]], "cor": "#FFD400", "espessura": 14},
        {"tipo": "linha", "pagina": 1, "pontos": [[0.1, 0.4], [0.5, 0.4]], **PG},
        {"tipo": "seta", "pagina": 1, "pontos": [[0.1, 0.5], [0.5, 0.5]], **PG},
        {"tipo": "poligono", "pagina": 1, "pontos": [[0.6, 0.2], [0.8, 0.2], [0.7, 0.3]], "comentario": "Ver aqui", **PG},
        {"tipo": "nuvem", "pagina": 2, "pontos": [[0.2, 0.2], [0.6, 0.2], [0.6, 0.4], [0.2, 0.4]], **PG},
        {"tipo": "elipse", "pagina": 2, "pontos": [[0.2, 0.5], [0.6, 0.6]], **PG},
    ]
    r, t = ana.operar("desenhar", [vid], executor, desenhos=formas)
    assert r.status_code == 202, r.text
    novo = _saida(ana, t)
    um, dois = _anots(novo)
    assert [a["/Subtype"] for a in um] == ["/Ink", "/Ink", "/Line", "/Line", "/Polygon"]
    assert [a["/Subtype"] for a in dois] == ["/Polygon", "/Circle"]
    assert len(um[0]["/InkList"]) == 2 and um[3]["/LE"][1] == "/OpenArrow" and um[4]["/Contents"] == "Ver aqui"
    assert dois[0]["/BE"]["/S"] == "/C" and "/BE" not in um[4]          # só a nuvem tem a borda ondulada
    assert {str(a["/T"]) for a in um + dois} == {"Ana Teste"}
    w, h = (float(v) for v in PdfReader(io.BytesIO(novo)).pages[0].mediabox[2:])
    x0, y0, x1, y1 = (float(v) for v in um[2]["/L"])                     # origem do PDF: canto inferior esquerdo
    assert abs(x0 - 0.1 * w) < 1 and abs(x1 - 0.5 * w) < 1 and abs(y0 - 0.6 * h) < 1 and abs(y1 - 0.6 * h) < 1
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["anotacoes_novas"] == 7 and conf["paginas"] == [1, 2], conf
    assert ana.get(f"/api/v1/versoes/{vid}/conteudo").content == original


def test_na_pagina_com_escala_propria_o_desenho_fica_onde_foi_feito(contas, executor):
    """UserUnit: o componente mede em pontos já multiplicados por ela, e o desenho saía na metade do caminho e do tamanho."""
    ana, w, b = contas["ana"], PdfWriter(clone_from=io.BytesIO(_doc())), io.BytesIO()
    w.pages[0][NameObject("/UserUnit")] = FloatObject(2)
    w.write(b)
    r, t = ana.operar("desenhar", [_versao(ana, b.getvalue())], executor, desenhos=[
        {"tipo": "retangulo", "pagina": 1, "pontos": [[0.1, 0.1], [0.5, 0.2]], **PG}, {"tipo": "carimbo", "pagina": 1, "modelo": "confidencial", "x": 0.5, "y": 0.5,
            "largura": 0.3}])
    assert r.status_code == 202, r.text
    forma, carimbo = _anots(_saida(ana, t))[0]
    assert [float(v) for v in forma["/Rect"]] == pytest.approx([59.5, 673.6, 297.5, 757.8], abs=2)
    x0, _, x1, y1 = (float(v) for v in carimbo["/Rect"])
    assert [x0, x1, y1] == pytest.approx([297.5, 476, 421], abs=2)


def test_carimbo_em_portugues_com_nome_e_data(contas, executor):
    ana = contas["ana"]
    vid = _versao(ana, _doc(girar_segunda=True))
    base = {"tipo": "carimbo", "x": 0.5, "y": 0.1, "largura": 0.3}
    r, t = ana.operar("desenhar", [vid], executor, desenhos=[{**base, "pagina": 1, "modelo": "nao_aprovado", "assinar": True},
                                                             {**base, "pagina": 2, "modelo": "confidencial"}])
    assert r.status_code == 202, r.text
    novo = _saida(ana, t)
    (um,), (dois,) = _anots(novo)
    assert um["/Subtype"] == dois["/Subtype"] == "/Stamp"
    assert um["/Contents"].startswith("Não aprovado") and dois["/Contents"].startswith("Confidencial")
    paginas = [p.extract_text() for p in PdfReader(io.BytesIO(novo)).pages]
    assert "APROVADO" not in " ".join(paginas)  # é anotação: o texto da página não muda
    x0, y0, x1, y1 = (float(v) for v in um["/Rect"])
    w, h = (float(v) for v in PdfReader(io.BytesIO(novo)).pages[0].mediabox[2:])
    assert abs(x0 - 0.5 * w) < 2 and abs(x1 - 0.8 * w) < 2 and abs(y1 - 0.9 * h) < 2


def test_desenho_do_carimbo_traz_o_texto_em_portugues():
    assert {"aprovado", "rascunho", "minuta", "confidencial", "urgente", "copia", "sem_efeito", "assine_aqui"} <= set(carimbos.MODELOS)
    for modelo, m in carimbos.MODELOS.items():
        pdf = carimbos.desenhar(modelo, "por Ana Conceição em 21/12/2026 10:30")
        texto = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
        assert m.texto in texto and "Ana Conceição" in texto, modelo
        sem = PdfReader(io.BytesIO(carimbos.desenhar(modelo, ""))).pages[0]
        assert sem.extract_text().strip() == m.texto
        assert abs(float(sem.mediabox.width) / float(sem.mediabox.height) - carimbos.proporcao(modelo, False)) < 0.01
    with pytest.raises(KeyError):
        carimbos.desenhar("inexistente", "")


def test_catalogo_leva_a_aparencia_do_carimbo_para_a_previa():
    """A prévia da tela usa a cor e a proporção do carimbo que o servidor desenha."""
    p = next(p for p in catalogo.OPERACOES["desenhar"].parametros if p.tipo == "desenhos").esquema()
    por_valor = {o["valor"]: o for o in p["opcoes"]}
    assert set(por_valor) == set(carimbos.MODELOS)
    assert por_valor["aprovado"]["cor"] == "#0d7333" and por_valor["urgente"]["cor"] == "#bf1a1a"
    for modelo, o in por_valor.items():
        assert o["proporcao"] == round(carimbos.proporcao(modelo, False), 4) and o["proporcao_assinado"] == round(carimbos.proporcao(modelo, True), 4)


BOM = {"tipo": "tinta", "pagina": 1, "tracos": [[[0.1, 0.1], [0.2, 0.2]]], "cor": "#112233", "espessura": 2}


@pytest.mark.parametrize("muda", [
    {"tipo": "foguete"}, {"pagina": 0}, {"pagina": True}, {"tracos": []}, {"tracos": [[]]}, {"tracos": [[[0.1, 1.5]]]}, {"tracos": [[[0.1, "a"]]]},
    {"tracos": [[[float("nan"), 0.1], [0.2, 0.2]]]}, {"cor": "vermelho"}, {"espessura": 0}, {"espessura": 500}, {"extra": 1},
    {"tracos": [[[0.1, 0.1]] * 5001]}, {"comentario": "x" * 2001}, {"tipo": "poligono", "pontos": [[0.1, 0.1], [0.2, 0.2]]},
    {"tipo": "seta", "pontos": [[0.1, 0.1]]}, {"tipo": "carimbo", "modelo": "aprovado"},
])
def test_pedido_fora_do_contrato_e_recusado_antes_da_fila(contas, muda):
    ana = contas["ana"]
    vid = test_pedido_fora_do_contrato_e_recusado_antes_da_fila.__dict__.setdefault("vid", None) or _versao(ana, _doc())
    test_pedido_fora_do_contrato_e_recusado_antes_da_fila.__dict__["vid"] = vid
    corpo = {**BOM, **muda}
    if any(isinstance(x, float) and x != x for tr in corpo.get("tracos", []) for pt in tr for x in pt):
        with pytest.raises(desenhos.DesenhoInvalido):
            desenhos.validar([corpo])
        return
    r = ana.post("/api/v1/operacoes/desenhar", json={"entradas": [vid], "parametros": {"desenhos": [corpo]}})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "parametro_invalido", r.text


@pytest.mark.parametrize("muda", [{"tracos": [[[10**400, 0.1], [0.2, 0.2]]]}, {"tipo": ["tinta"]}, {"tipo": {}}, {"tipo": "carimbo", "modelo": ["aprovado"]}],
                         ids=["numero-enorme", "tipo-lista", "tipo-objeto", "modelo-lista"])
def test_valor_de_outro_tipo_e_recusado_e_nao_vira_erro_interno(muda):
    corpo = {**BOM, **muda}
    if "modelo" in muda:
        corpo = {"tipo": "carimbo", "pagina": 1, "x": 0.1, "y": 0.1, "largura": 0.2, **muda}
    with pytest.raises(desenhos.DesenhoInvalido):
        desenhos.validar([corpo])


def test_limites_do_conjunto():
    desenhos.validar([BOM] * desenhos.MAX_DESENHOS)
    with pytest.raises(desenhos.DesenhoInvalido, match="desenhos"):
        desenhos.validar([BOM] * (desenhos.MAX_DESENHOS + 1))
    longo = {**BOM, "tracos": [[[0.1, 0.1]] * 5000]}
    with pytest.raises(desenhos.DesenhoInvalido, match="pontos"):
        desenhos.validar([longo] * 9)


def test_pagina_que_nao_existe_falha_com_mensagem_clara(contas, executor):
    ana = contas["ana"]
    r, t = ana.operar("desenhar", [_versao(ana, _doc())], executor, desenhos=[{**BOM, "pagina": 9}])
    assert t["estado"] == "falhou" and "2 página" in t["erro"]["mensagem"], t


def test_o_componente_so_recebe_o_que_o_contrato_preve():
    ok = {"tipo": "seta", "pagina": 1, "pontos": [[10, 10], [50, 60]], "cor": "#112233", "espessura": 2.0, "opacidade": 1.0, "comentario": ""}
    assert conferir_desenhos({"desenhos": [ok], "autor": "Ana"})["desenhos"] == [ok]
    for ruim in ({**ok, "path": "/etc/passwd"}, {**ok, "tipo": "attachment"}, {**ok, "pontos": [[10, 10], [50, 30_000]]},
                 {"tipo": "carimbo", "pagina": 1, "modelo": "../x", "linha": "", "retangulo": [0, 0, 10, 10]}):
        with pytest.raises(ValueError):
            conferir_desenhos({"desenhos": [ruim], "autor": ""})


def test_desenhar_exige_editor_e_nao_mexe_em_pdf_assinado_sem_decisao(contas, executor):
    ana, bruno = contas["ana"], contas["bruno"]
    vid = _versao(ana, _doc())
    r, _ = bruno.operar("desenhar", [vid], executor, desenhos=[BOM])
    assert r.status_code == 404
    assinado = ana.enviar("Assinado.pdf", sinteticos.peticao_assinada()).json()["versao_atual"]["id"]
    r, _ = ana.operar("desenhar", [assinado], executor, desenhos=[BOM])
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao"
