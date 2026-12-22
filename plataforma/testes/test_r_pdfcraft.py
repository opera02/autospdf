"""Cabeçalho e rodapé (PDF-34) e detecção de campos de formulário (PDF-28), feitos pelo PdfCraft em processo isolado."""

from __future__ import annotations

import datetime as dt
import io
import time

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject

from autospdf import sinteticos
from imagem_png import caixa_escura

P = sinteticos.Pagina


def _doc(n: int) -> bytes:
    return sinteticos.montar_pdf([P().texto(72, 600, f"Folha {i}.", 14) for i in range(1, n + 1)], "T")


def _editado(dados: bytes, acao) -> bytes:
    w = PdfWriter(clone_from=io.BytesIO(dados))
    acao(w)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _rodar(usuario, executor, dados, **params):
    vid = usuario.enviar("Autos.pdf", dados).json()["versao_atual"]["id"]
    r, t = usuario.operar("cabecalho_rodape", [vid], executor, **params)
    assert r.status_code == 202, r.text
    return t


def _bytes(usuario, t) -> bytes:
    assert t["estado"] == "concluido", t["erro"]
    return usuario.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content


def _textos(usuario, t) -> list[str]:
    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(_bytes(usuario, t))).pages]


# ---------------------------------------------------------------------------- cabeçalho e rodapé
def test_textos_numeros_e_data_nas_seis_posicoes(contas, executor):
    ana = contas["ana"]
    t = _rodar(ana, executor, _doc(2), cabecalho_esquerda="Ação nº 1 — “réu”", cabecalho_centro="Centro", cabecalho_direita="{data}",
               rodape_esquerda="Escritório", rodape_centro="{pagina} de {total}", rodape_direita="{outro}")
    hoje = dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).strftime("%d/%m/%Y")
    for i, texto in enumerate(_textos(ana, t), 1):
        for trecho in (f"Folha {i}.", "Ação nº 1 — “réu”", "Centro", hoje, "Escritório", f"{i} de 2", "{outro}"):
            assert trecho in texto, (trecho, texto)
    assert t["resultado"]["conferencia"] == {"estado": "conferida", "leitor": "pypdf", "paginas": 2}


def test_numero_acompanha_a_pagina_mesmo_com_intervalos_separados(contas, executor):
    ana = contas["ana"]
    t = _rodar(ana, executor, _doc(6), rodape_centro="fl. {pagina}", paginas="2-3,5")
    assert _textos(ana, t) == ["Folha 1.", "Folha 2. fl. 2", "Folha 3. fl. 3", "Folha 4.", "Folha 5. fl. 5", "Folha 6."]
    t = _rodar(ana, executor, _doc(6), rodape_centro="fl. {pagina}", paginas="2-3,5", inicio=98)
    assert _textos(ana, t) == ["Folha 1.", "Folha 2. fl. 98", "Folha 3. fl. 99", "Folha 4.", "Folha 5. fl. 100", "Folha 6."]


def test_substituir_troca_o_anterior_e_sem_substituir_acumula(contas, executor):
    ana = contas["ana"]
    uma = _bytes(ana, _rodar(ana, executor, _doc(1), rodape_esquerda="Primeiro"))
    assert _textos(ana, _rodar(ana, executor, uma, rodape_direita="Segundo", substituir=True)) == ["Folha 1. Segundo"]
    acumulado = _textos(ana, _rodar(ana, executor, uma, rodape_direita="Segundo"))[0]
    assert "Primeiro" in acumulado and "Segundo" in acumulado


@pytest.mark.parametrize("angulo", [0, 90, 180, 270])
def test_cabecalho_fica_no_alto_da_pagina_exibida(contas, executor, angulo):
    """Página girada e com recorte deslocado: o texto segue o que a pessoa vê."""
    ana = contas["ana"]

    def acao(w):
        w.pages[0].cropbox = RectangleObject((50, 100, 550, 800))
        w.pages[0].rotate(angulo)

    t = _rodar(ana, executor, _editado(sinteticos.montar_pdf([P()], "T"), acao), cabecalho_centro="Centro do alto")
    png = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/paginas/1/miniatura?largura=800").content
    x0, y0, x1, y1 = caixa_escura(png)
    assert y1 < 80 and abs((x0 + x1) / 2 - 400) < 25 and x1 - x0 > 3 * (y1 - y0)


def test_encolher_abre_espaco_para_o_cabecalho(contas, executor):
    ana = contas["ana"]
    cheia = sinteticos.montar_pdf([P().texto(72, 820, "Colado no alto", 14)], "T")
    t = _rodar(ana, executor, cheia, cabecalho_esquerda="Novo", encolher=True)
    posicoes = {}
    PdfReader(io.BytesIO(_bytes(ana, t))).pages[0].extract_text(visitor_text=lambda s, cm, tm, *_: posicoes.setdefault(s.strip(), cm[3] * tm[5] + cm[5]) if s.strip() else None)
    assert posicoes["Colado no alto"] < posicoes["Novo"] - 8, posicoes


def test_muitos_intervalos_separados_terminam_em_tempo_razoavel(contas, executor):
    ana, inicio = contas["ana"], time.monotonic()
    t = _rodar(ana, executor, _doc(250), rodape_centro="fl. {pagina}", paginas=",".join(map(str, range(1, 250, 2))))
    textos = _textos(ana, t)
    assert textos[248] == "Folha 249. fl. 249" and textos[249] == "Folha 250." and time.monotonic() - inicio < 40


@pytest.mark.parametrize("params, trecho", [
    ({}, "ao menos um"), ({"rodape_centro": "  "}, "ao menos um"), ({"rodape_centro": "<<1>>"}, "<<"), ({"rodape_centro": "a\nb"}, "uma linha"), ({"rodape_centro": "漢字"}, "漢"),
    ({"rodape_centro": "a", "cor": "#12"}, "Cor"), ({"rodape_centro": "a", "inicio": 0}, "Começar"), ({"rodape_centro": "a" * 201}, "centro")])
def test_pedido_invalido_e_recusado_antes_de_enfileirar(contas, executor, params, trecho):
    ana = contas["ana"]
    vid = ana.enviar("a.pdf", _doc(1)).json()["versao_atual"]["id"]
    r, _ = ana.operar("cabecalho_rodape", [vid], executor, **params)
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "parametro_invalido" and trecho in r.json()["erro"]["mensagem"], r.text


def test_pagina_que_nao_existe(contas, executor):
    t = _rodar(contas["ana"], executor, _doc(2), rodape_centro="a", paginas="3")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pagina_inexistente"


def test_cabecalho_serve_como_passo_de_automacao(contas, executor):
    ana = contas["ana"]
    passos = [{"operacao": "cabecalho_rodape", "parametros": {"rodape_centro": "fl. {pagina}"}}, {"operacao": "dividir", "parametros": {"paginas": "1"}}]
    r = ana.post("/api/v1/automacoes", json={"nome": "Rodapé", "passos": passos})
    assert r.status_code == 201, r.text
    vid = ana.enviar("a.pdf", _doc(2)).json()["versao_atual"]["id"]
    _, t = ana.operar("executar_automacao", [vid], executor, automacao=r.json()["id"])
    assert t["estado"] == "concluido", t["erro"]
    assert "fl. 2" in PdfReader(io.BytesIO(ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][1]['versao_id']}/conteudo").content)).pages[0].extract_text()


# ---------------------------------------------------------------------------- detecção de campos
def _impresso() -> bytes:
    p = P().texto(72, 760, "FICHA DE CADASTRO", 16).texto(72, 700, "Nome: ______________________________", 12).texto(72, 670, "Nome: ____________________", 12)
    return sinteticos.montar_pdf([p, P().texto(72, 700, "Nada a preencher.", 12)], "F")


def _sugeridos(usuario, dados):
    vid = usuario.enviar("Ficha.pdf", dados).json()["versao_atual"]["id"]
    r = usuario.get(f"/api/v1/versoes/{vid}/campos/sugeridos")
    assert r.status_code == 200, r.text
    return vid, r.json()["campos"]


def test_lacunas_impressas_viram_campos_que_podem_ser_criados(contas, executor):
    ana = contas["ana"]
    vid, campos = _sugeridos(ana, _impresso())
    assert [(c["tipo"], c["nome"], c["pagina"]) for c in campos] == [("texto", "Nome", 1), ("texto", "Nome2", 1)]
    _, t = ana.operar("criar_campos", [vid], executor, campos=campos)
    assert t["estado"] == "concluido", t["erro"]
    novo = t["resultado"]["saidas"][0]["versao_id"]
    criados = ana.get(f"/api/v1/versoes/{novo}/campos").json()["campos"]
    assert {c["nome"] for c in criados} == {"Nome", "Nome2"}


@pytest.mark.parametrize("angulo", [0, 90, 180, 270])
def test_posicao_sugerida_cobre_a_lacuna_na_pagina_exibida(contas, angulo):
    """A lacuna fica onde está a linha, conferida na imagem da página girada e recortada."""
    ana = contas["ana"]
    linha = sinteticos.montar_pdf([P().texto(200, 500, "______________________________", 12)], "F")

    def acao(w):
        w.pages[0].cropbox = RectangleObject((50, 100, 550, 800))
        w.pages[0].rotate(angulo)

    vid, campos = _sugeridos(ana, _editado(linha, acao))
    assert len(campos) == 1
    c = campos[0]
    png = ana.get(f"/api/v1/versoes/{vid}/paginas/1/miniatura?largura=800").content
    alto = 800 * (700 / 500 if angulo in (0, 180) else 500 / 700)
    x0, y0, x1, y1 = caixa_escura(png)
    folga = 8
    assert c["x"] * 800 <= x0 + folga and (c["x"] + c["largura"]) * 800 >= x1 - folga and c["y"] * alto <= y0 + folga and (c["y"] + c["altura"]) * alto >= y1 - folga, (c, (x0, y0, x1, y1))


def test_sugestao_nao_repete_campo_que_ja_existe(contas, executor):
    ana = contas["ana"]
    vid, campos = _sugeridos(ana, _impresso())
    _, t = ana.operar("criar_campos", [vid], executor, campos=campos[:1])
    restantes = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/campos/sugeridos").json()["campos"]
    assert [c["nome"] for c in restantes] == ["Nome2"] and abs(restantes[0]["y"] - campos[1]["y"]) < 0.01


def test_pagina_sem_lacunas_e_documento_de_outra_pessoa(contas):
    ana = contas["ana"]
    vid, campos = _sugeridos(ana, sinteticos.montar_pdf([P().texto(72, 700, "Só texto.", 12)], "F"))
    assert campos == []
    assert contas["bruno"].get(f"/api/v1/versoes/{vid}/campos/sugeridos").status_code == 404


def test_deteccao_desligada_ou_com_falha_tem_mensagem(contas, estado, monkeypatch):
    from autospdf.adaptadores.pdfcraft import FalhaExecucao

    ana = contas["ana"]
    ficha = sinteticos.montar_pdf([P().texto(72, 700, "Sem uso anterior: ____________________", 12)], "F")  # o resultado fica guardado por conteúdo
    vid = ana.enviar("a.pdf", ficha).json()["versao_atual"]["id"]

    def falha(_dados):
        raise FalhaExecucao("tempo_excedido", "A detecção excedeu o tempo limite.")

    monkeypatch.setattr(estado.pdfcraft, "detectar_campos", falha, raising=False)
    r = ana.get(f"/api/v1/versoes/{vid}/campos/sugeridos")
    assert r.status_code == 503 and r.json()["erro"]["codigo"] == "tempo_excedido"
    monkeypatch.setattr(estado, "pdfcraft", None)
    r = ana.get(f"/api/v1/versoes/{vid}/campos/sugeridos")
    assert r.status_code == 503 and r.json()["erro"]["codigo"] == "desativado"


# ---------------------------------------------------------------------------- resposta do componente
def test_resposta_fora_do_contrato_e_falha():
    from autospdf.adaptadores.pdfcraft import FalhaExecucao, interpretar_campos, interpretar_roteiro

    ok = b'{"ok":true,"steps":[{"status":"ok","tool":"doc_open","result":[{"doc":1}]},{"status":"ok","tool":"x","result":[{"fields":%s}]}]}'
    campo = b'{"page":1,"kind":"text","name":"N","rect":[1,2,3,4],"comb":9}'
    assert interpretar_campos(interpretar_roteiro(0, ok % (b"[" + campo + b"]"), b"", 2)) == [
        {"pagina": 1, "tipo": "texto", "nome": "N", "retangulo": [1.0, 2.0, 3.0, 4.0], "casas": 9}]
    for ruim in (b"{}", b"[]", b"nada", ok[:-2] % b"[]"):
        with pytest.raises(FalhaExecucao):
            interpretar_roteiro(0, ruim, b"", 2)
    with pytest.raises(FalhaExecucao):
        interpretar_roteiro(0, ok % b"[]", b"", 3)
    for ruim in (b"1", b'[{"page":0,"kind":"text","name":"N","rect":[1,2,3,4]}]', b'[{"page":1,"kind":"text","name":3,"rect":[1,2,3,4]}]', b'[{"page":1,"kind":"text","name":"N","rect":[1,2,3]}]',
                 b'[{"page":1,"kind":"text","name":"N","rect":[1,2,3,NaN]}]'):
        with pytest.raises(FalhaExecucao):
            interpretar_campos(interpretar_roteiro(0, ok % ruim, b"", 2))
    with pytest.raises(FalhaExecucao) as e:
        interpretar_roteiro(1, b'{"ok":false,"steps":[{"status":"error","error":"the standard fonts can\'t draw \\"x\\" in C:/segredo"}]}', b"", 2)
    assert e.value.codigo == "caracteres_nao_aceitos" and "segredo" not in e.value.mensagem
