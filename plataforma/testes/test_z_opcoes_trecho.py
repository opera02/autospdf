"""Selecionar o texto na página e agir sobre ele: o texto com o lugar de cada letra, as marcas e os links por área, e a tela que usa tudo isso."""

from __future__ import annotations

import io

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, NameObject, RectangleObject

from autospdf import catalogo, sinteticos
from autospdf.adaptadores import pdfcraft
from autospdf.adaptadores.pdfcraft import FalhaExecucao
from autospdf.sinteticos import Pagina, montar_pdf
from test_verificador_http import verificador  # noqa: F401  (fixture)
from test_z_campos_preenchidos import _com_desenho_velho, _formulario, _texto
from test_z_comentarios_sem_desenho import _comentado
from test_z_edicoes_grandes import _autos as _autos_pesados
from test_z_edicoes_grandes import _direto, _so_mudou, _subir, ana, app_grande, cfg, e, ex, motor  # noqa: F401  (fixtures)
from test_z_opcoes_escrever import rodar, saida
from test_z_opcoes_tela import PAINEL, _painel
from test_z_opcoes_visualizador import SEM_COPIA, TELA, _achadas, _buscar, _gravar, _id, _protegido, _registros
from tela_simulada import executar

N = NameObject
@pytest.fixture(scope="module")
def pesados():
    return _autos_pesados()


MARCAS = {"destacar": "/Highlight", "sublinhar": "/Underline", "riscar": "/StrikeOut"}


def _linhas(quem, versao_id: str, pagina: int = 1):
    return quem.post(f"/api/v1/versoes/{versao_id}/texto/linhas", json={"pagina": pagina})


def _lugar(resposta: dict, trecho: str) -> list[float]:
    """A união das caixas das letras do trecho, na primeira linha que o tem."""
    linha = next(x for x in resposta["linhas"] if trecho in x["texto"])
    i = linha["texto"].index(trecho)
    caixas = [c for c in linha["caixas"][i:i + len(trecho)] if c]
    return [min(c[0] for c in caixas), min(c[1] for c in caixas), max(c[2] for c in caixas), max(c[3] for c in caixas)]


def _perto(a, b, folga: float = 0.25) -> bool:
    return all(abs(x - y) <= folga for x, y in zip(a, b))


def _mudada(giro: int = 0, corte=None, unidade: float | None = None) -> bytes:
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(sinteticos.peticao())))
    p = w.pages[0]
    if corte:
        p.cropbox = RectangleObject(corte)
    if giro:
        p.rotate(giro)
    if unidade:
        p[N("/UserUnit")] = FloatObject(unidade)
    return _gravar(w)


def _anotacoes(pdf: bytes, pagina: int, *tipos: str) -> list[dict]:
    return [a for x in (PdfReader(io.BytesIO(pdf)).pages[pagina - 1].get("/Annots") or []) if (a := x.get_object())["/Subtype"] in tipos]


# ---------------------------------------------------------------------- o texto com o lugar de cada letra
def test_cada_letra_vem_com_o_lugar_dela(contas):
    v = _id(contas["ana"], "letras.pdf", montar_pdf([Pagina().texto(72, 700, "Ação nº 12", 20).texto(72, 670, "Réu: João", 20), Pagina().texto(72, 700, "Outra")]))
    r = _linhas(contas["ana"], v)
    assert r.status_code == 200, r.text
    d = r.json()
    assert [x["texto"] for x in d["linhas"]] == ["Ação nº 12", "Réu: João"] and d["cortado"] is False and d["sem_lugar"] == 0 and d["pagina"] == 1
    for x in d["linhas"]:
        assert x["exata"] is True and len(x["caixas"]) == len(x["texto"])
        assert [c is None for c in x["caixas"]] == [ch == " " for ch in x["texto"]]
        cheias = [c for c in x["caixas"] if c]
        assert all(a[0] < b[0] for a, b in zip(cheias, cheias[1:])) and abs(cheias[0][0] - 72) < 0.2   # uma depois da outra
    assert _lugar(d, "João")[1] > _lugar(d, "Ação")[3] - 1


@pytest.mark.parametrize("corte", [None, (50, 100, 500, 800)], ids=["inteira", "cropbox"])
@pytest.mark.parametrize("giro", [0, 90, 180, 270])
def test_as_letras_ficam_onde_a_procura_acha_a_palavra(contas, giro, corte):
    """A procura já é conferida contra a página girada e recortada; as letras têm de cair no mesmo lugar."""
    v = _id(contas["ana"], f"giro-{giro}-{bool(corte)}.pdf", _mudada(giro, corte))
    achado = _buscar(contas["ana"], v, "Petição").json()["ocorrencias"][0]["retangulos"][0]
    assert _perto(_lugar(_linhas(contas["ana"], v).json(), "Petição"), achado)


def test_as_letras_acompanham_a_unidade_da_pagina(contas):
    inteira = _lugar(_linhas(contas["ana"], _id(contas["ana"], "normal.pdf", _mudada())).json(), "Petição")
    assert _perto(_lugar(_linhas(contas["ana"], _id(contas["ana"], "unidade.pdf", _mudada(unidade=2))).json(), "Petição"), inteira)


def test_o_texto_dentro_de_um_formulario_xobject_nao_se_perde(contas):
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(montar_pdf([Pagina().texto(72, 700, "Na folha")]))))
    p = w.pages[0]
    dentro = DecodedStreamObject()
    dentro.set_data(b"BT /F1 14 Tf 0 0 Td (Dentro do formulario) Tj ET")
    dentro.update({N("/Type"): N("/XObject"), N("/Subtype"): N("/Form"), N("/BBox"): ArrayObject([FloatObject(x) for x in (-10, -10, 400, 40)]),
                   N("/Resources"): DictionaryObject({N("/Font"): p["/Resources"]["/Font"]})})
    p["/Resources"][N("/XObject")] = DictionaryObject({N("/Fm0"): w._add_object(dentro)})
    fluxo = DecodedStreamObject()
    fluxo.set_data(p.get_contents().get_data() + b"\nq 1 0 0 1 100 500 cm /Fm0 Do Q")
    p[N("/Contents")] = w._add_object(fluxo)
    v = _id(contas["ana"], "xobject.pdf", _gravar(w))
    x0, y0, x1, y1 = _lugar(_linhas(contas["ana"], v).json(), "formulario")
    assert 160 < x0 < 170 and x1 < 235 and 842 - 515 < y0 < 842 - 500 < y1 < 842 - 494


def test_letra_que_o_leitor_nao_localiza_ganha_area_com_folga_e_a_linha_avisa(contas, monkeypatch):
    """O texto diz que há três "o", a busca só acha dois: não dá para saber qual é qual, e nenhum deles pode passar por exato."""
    v = _id(contas["ana"], "folga.pdf", montar_pdf([Pagina().texto(72, 700, "tomo novo"), Pagina()]))
    certo = _linhas(contas["ana"], v).json()["linhas"][0]
    de_verdade = pdfcraft.PdfCraft._roteiro

    def falha(self, dados, passos, *a, **k):
        r, novo = de_verdade(self, dados, passos, *a, **k)
        for p, x in zip(passos, r):
            if p["tool"] == "text_find" and p["args"]["query"] == "o":
                x["matches"].pop()
        return r, novo

    monkeypatch.setattr(pdfcraft.PdfCraft, "_roteiro", falha)
    linha = _linhas(contas["ana"], v).json()["linhas"][0]
    assert linha["exata"] is False and len(linha["caixas"]) == len(linha["texto"])
    for i, ch in enumerate(linha["texto"]):
        if ch != " ":
            a, b = linha["caixas"][i], certo["caixas"][i]
            assert a[0] <= b[0] + 0.1 and a[2] >= b[2] - 0.1 and a[1] <= b[1] + 0.1 and a[3] >= b[3] - 0.1, (i, ch, a, b)


def test_letra_que_a_busca_acha_a_mais_tambem_nao_passa_por_exata(contas, monkeypatch):
    """O texto e a busca do componente leem a página de jeitos diferentes. Se a busca acha mais do que o texto tem, a ordem não vale: cortar no número
    esperado punha a letra em outra linha, com a tela dizendo que o lugar era exato."""
    v = _id(contas["ana"], "a-mais.pdf", montar_pdf([Pagina().texto(72, 700, "tomo novo").texto(72, 660, "oito"), Pagina()]))
    de_verdade = pdfcraft.PdfCraft._roteiro

    def outra(self, dados, passos, *a, **k):
        r, novo = de_verdade(self, dados, passos, *a, **k)
        for p, x in zip(passos, r):
            if p["tool"] == "text_find" and p["args"]["query"] == "o":
                x["matches"] = [x["matches"][0], *x["matches"]][:p["args"]["limit"]]
        return r, novo

    monkeypatch.setattr(pdfcraft.PdfCraft, "_roteiro", outra)
    linhas = _linhas(contas["ana"], v).json()["linhas"]
    assert [x["exata"] for x in linhas] == [False, False] and _lugar({"linhas": linhas}, "oito")[1] > 842 - 660 - 20


# O campo fica acima do texto: as letras a mais do desenho dele empurravam as de baixo.
FICHA = montar_pdf([Pagina().texto(72, 300, "Testemunha: Davi Antunes", 14).texto(72, 260, "CPF 111.222.333-44", 14)])


@pytest.mark.parametrize("ficha", [
    lambda: _com_desenho_velho("Antonio Carlos 111.222 da Silva Dias", "FULANO DE TAL", True,
        FICHA), lambda: _formulario(base=FICHA), lambda: _formulario(base=FICHA, precisa=False)],
    ids=["desenho-antigo", "sem-desenho", "sem-desenho-nem-pedido"])
def test_num_formulario_a_letra_fica_no_lugar_e_o_valor_pode_ser_selecionado(contas, ficha):
    """O leitor do texto refaz o desenho do campo e o da busca usa o do arquivo: a tarja de “Davi” caía na linha do campo."""
    v = _id(contas["ana"], "ficha.pdf", ficha())
    d = _linhas(contas["ana"], v).json()
    assert d["sem_lugar"] == 0 and all(x["exata"] for x in d["linhas"]), d
    assert [x["texto"] for x in d["linhas"]] == ["FULANO DE TAL", "Testemunha: Davi Antunes", "CPF 111.222.333-44"]
    for termo in ("Davi", "111.222.333-44", "FULANO"):
        (achado,) = _buscar(contas["ana"], v, termo).json()["ocorrencias"]   # a procura vê o que a tela mostra
        assert _perto(_lugar(d, termo), achado["retangulos"][0]), termo
    x0, y0, x1, y1 = _lugar(d, "FULANO DE TAL")
    assert 72 <= x0 < x1 <= 500 and 842 - 440 <= y0 < y1 <= 842 - 400
    assert "FULANO DE TAL" in contas["ana"].post(f"/api/v1/versoes/{v}/texto", json={"pagina": 1, "area": None}).json()["texto"]


def test_campo_apagado_com_o_desenho_antigo_nao_muda_o_lugar_das_letras(contas):
    v = _id(contas["ana"], "apagado.pdf", _com_desenho_velho("Joao da Silva", "", True, FICHA))
    d = _linhas(contas["ana"], v).json()
    linha = next(x for x in d["linhas"] if "Davi" in x["texto"])
    assert linha["exata"] and _perto(_lugar(d, "Davi"), _buscar(contas["ana"], v, "Davi").json()["ocorrencias"][0]["retangulos"][0])


def test_nota_sem_desenho_nao_tira_a_posicao_exata_das_linhas(contas):
    v = _id(contas["ana"], "nota.pdf", _comentado("FreeText", base=FICHA))
    d = _linhas(contas["ana"], v).json()
    assert d["sem_lugar"] == 0 and [(x["texto"], x["exata"]) for x in d["linhas"]] == [("Testemunha: Davi Antunes", True), ("CPF 111.222.333-44", True)]


def test_letras_ligadas_contam_como_a_busca_conta(contas):
    """“fi” pode vir num caractere só, e a busca o abre em dois."""
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(montar_pdf([Pagina().texto(72, 700, "x")]))))
    fluxo = DecodedStreamObject()
    fluxo.set_data(b"BT /F1 14 Tf 72 740 Td /Span <</ActualText <FEFFFB01>>> BDC (fi) Tj EMC (nal do contrato) Tj 0 -40 Td (Autor: Davi) Tj 0 -40 Td (Reu: Levi, CPF 1) Tj ET")
    w.pages[0][N("/Contents")] = w._add_object(fluxo)
    v = _id(contas["ana"], "ligada.pdf", _gravar(w))
    d = _linhas(contas["ana"], v).json()
    assert [(x["texto"], x["exata"]) for x in d["linhas"]] == [("final do contrato", True), ("Autor: Davi", True), ("Reu: Levi, CPF 1", True)]
    for termo in ("Davi", "Levi"):
        assert _perto(_lugar(d, termo), _buscar(contas["ana"], v, termo).json()["ocorrencias"][0]["retangulos"][0])


def test_linhas_demais_tambem_sao_cortadas(contas, monkeypatch):
    """Milhares de linhas curtas cabem no limite de letras e travavam a tela."""
    monkeypatch.setattr(pdfcraft, "MAX_LINHAS", 2)
    d = _linhas(contas["ana"], _id(contas["ana"], "linhas.pdf", montar_pdf([Pagina().texto(72, 700, "um").texto(72, 680, "dois").texto(72, 660, "tres")]))).json()
    assert d["cortado"] is True and [(x["texto"], x["exata"]) for x in d["linhas"]] == [("um", True), ("dois", True)]


def test_linha_sem_nenhum_lugar_nao_vem_e_e_contada(contas, monkeypatch):
    v = _id(contas["ana"], "perdida.pdf", montar_pdf([Pagina().texto(72, 700, "zzz").texto(72, 600, "abc")]))
    de_verdade = pdfcraft.PdfCraft._roteiro

    def falha(self, dados, passos, *a, **k):
        r, novo = de_verdade(self, dados, passos, *a, **k)
        for p, x in zip(passos, r):
            if p["tool"] == "text_find" and p["args"]["query"] == "z":
                x["matches"] = []
        return r, novo

    monkeypatch.setattr(pdfcraft.PdfCraft, "_roteiro", falha)
    d = _linhas(contas["ana"], v).json()
    assert [x["texto"] for x in d["linhas"]] == ["abc"] and d["sem_lugar"] == 1


def test_o_texto_para_selecionar_tem_limite_e_avisa(contas, monkeypatch):
    monkeypatch.setattr(pdfcraft, "MAX_LETRAS", 10)
    d = _linhas(contas["ana"], _id(contas["ana"], "comprido.pdf", montar_pdf([Pagina().texto(72, 700, "Um texto com mais de dez letras")]))).json()
    assert d["cortado"] is True and d["linhas"][0]["texto"] == "Um texto c" and d["linhas"][0]["exata"] is True


def test_pagina_sem_texto_volta_vazia(contas):
    d = _linhas(contas["ana"], _id(contas["ana"], "digitalizado.pdf", montar_pdf([Pagina(retangulos_depois=[(72, 600, 100, 100, 0.5)])]))).json()
    assert d["linhas"] == [] and d["sem_lugar"] == 0


def test_a_selecao_respeita_a_protecao_a_senha_o_acesso_e_a_pagina(contas, admin):
    v = _id(contas["ana"], "nao-copia.pdf", _protegido(sinteticos.peticao(), permissoes=SEM_COPIA))
    r = _linhas(contas["ana"], v)
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "copia_proibida" and "Remover senha" in r.json()["erro"]["mensagem"]
    assert "versao.ler_texto" not in [x["acao"] for x in _registros(admin, v)]
    v = _id(contas["ana"], "fechado.pdf", _protegido(sinteticos.peticao(), "abre"))
    assert _linhas(contas["ana"], v).json()["erro"]["codigo"] == "pdf_protegido"
    v = _id(contas["ana"], "meu.pdf", sinteticos.peticao())
    assert _linhas(contas["bruno"], v).status_code == 404
    assert _linhas(contas["ana"], v, 99).json()["erro"]["codigo"] == "pagina_inexistente"
    for corpo in ({}, {"pagina": 0}, {"pagina": "um"}):
        assert contas["ana"].post(f"/api/v1/versoes/{v}/texto/linhas", json=corpo).status_code == 422, corpo


def test_abrir_o_texto_fica_registrado_sem_o_texto(contas, admin, caplog):
    v = _id(contas["ana"], "Sigilo do cliente.pdf", montar_pdf([Pagina().texto(72, 700, "Segredo industrial")]))
    with caplog.at_level("DEBUG"):
        assert "Segredo" in _linhas(contas["ana"], v).text
    (reg,) = [x for x in _registros(admin, v) if x["acao"] == "versao.ler_texto"]
    assert reg["detalhe"] == {"pagina": 1, "caracteres": 18}
    assert "Segredo" not in caplog.text and "industrial" not in caplog.text and "Sigilo" not in caplog.text


def test_arquivo_maior_que_um_pedido_manda_so_a_pagina(ana, motor, pesados):  # noqa: F811
    r = _linhas(ana, _subir(ana, pesados), 7)
    assert r.status_code == 200, r.text
    assert _lugar(r.json(), "Folha 7") and r.json()["pagina"] == 7
    assert [(nome, len(PdfReader(io.BytesIO(pdf)).pages)) for nome, pdf in motor.recebidos] == [("letras_da_pagina", 1)]


def test_as_letras_pelo_servico_isolado(verificador):  # noqa: F811
    import httpx

    from autospdf.verificador import ClienteVerificador, empacotar

    url, token, tmp, _ = verificador
    cli, pdf = ClienteVerificador(url, token, timeout_s=30), montar_pdf([Pagina(), Pagina().texto(72, 700, "Petição")])
    r = cli.letras_da_pagina(pdf, 2)
    assert r["linhas"][0]["texto"] == "Petição" and len(r["linhas"][0]["caixas"]) == 7
    enviar = lambda cab: httpx.post(url + "/letras", content=empacotar(cab, [pdf]), headers={"X-Verificador-Token": token}, timeout=30)  # noqa: E731
    assert enviar({"pagina": 2}).status_code == 200
    for cab in ({}, {"pagina": 0}, {"pagina": True}, {"pagina": 1, "outro": 1}):
        assert enviar(cab).status_code == 400, cab
    assert list(tmp.iterdir()) == []


@pytest.mark.parametrize("troca", [{"linhas": [{"texto": "ab", "caixas": [None], "exata": True}]}, {"linhas": [{"texto": "a", "caixas": [[0, 0, 1]], "exata": True}]},
                                   {"linhas": [{"texto": "a", "caixas": [[0, 0, float("nan"), 1]], "exata": True}]}, {"linhas": [{"texto": "a", "caixas": [None]}]},
                                   {"cortado": 1}, {"sem_lugar": -1}, {"mais": 1}])
def test_resposta_estranha_das_letras_nao_passa(troca):
    bom = {"linhas": [{"texto": "a b", "caixas": [[0, 0, 1, 1], None, [2, 0, 3, 1]], "exata": True}], "cortado": False, "sem_lugar": 0}
    assert pdfcraft.validar_letras(bom) == bom
    with pytest.raises(ValueError):
        pdfcraft.validar_letras({**bom, **troca})


# ---------------------------------------------------------------------- destacar, sublinhar e riscar pela área
def _area(pagina: int, r: list[float], l: float = 595, a: float = 842) -> dict:
    return {"pagina": pagina, "x": r[0] / l, "y": r[1] / a, "largura": (r[2] - r[0]) / l, "altura": (r[3] - r[1]) / a}


DUAS = montar_pdf([Pagina().texto(72, 700, "O autor pede a citação do réu").texto(72, 684, "e a juntada dos documentos"), Pagina().texto(72, 700, "O autor assina")])


@pytest.mark.parametrize("tipo, subtipo", list(MARCAS.items()))
def test_a_marca_de_texto_aceita_areas_no_lugar_do_trecho(contas, executor, tipo, subtipo):
    areas = [_area(1, [100, 130, 200, 145]), _area(1, [72, 146, 180, 161]), _area(2, [72, 130, 110, 145])]
    t = rodar(contas, executor, "anotar", DUAS, tipo=tipo, areas=areas)
    novo = saida(contas, t)
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["anotacoes_novas"] == 2 and conf["ocorrencias"] == 3 and conf["paginas"] == [1, 2], conf
    (a,), (b,) = _anotacoes(novo, 1, subtipo), _anotacoes(novo, 2, subtipo)
    pontos = [float(x) for x in a["/QuadPoints"]]
    assert len(pontos) == 16 and len(b["/QuadPoints"]) == 8                      # uma marca por página, com as linhas dentro
    assert _perto(pontos[:4], [100, 842 - 130, 200, 842 - 130]) and _perto(pontos[4:8], [100, 842 - 145, 200, 842 - 145])
    assert PdfReader(io.BytesIO(novo)).pages[0].extract_text() == PdfReader(io.BytesIO(DUAS)).pages[0].extract_text()


@pytest.mark.parametrize("mudanca", [{"giro": 90, "corte": (50, 100, 500, 800)}, {"giro": 180}, {"giro": 270}, {"unidade": 2}], ids=str)
def test_a_marca_pela_area_cai_no_mesmo_lugar_que_pelo_trecho(contas, executor, mudanca):
    pdf = _mudada(**mudanca)
    v = _id(contas["ana"], "marca.pdf", pdf)
    l, a = contas["ana"].get(f"/api/v1/versoes/{v}/paginas").json()["tamanhos"][0]
    area = _area(1, _lugar(_linhas(contas["ana"], v).json(), "Petição"), l, a)
    pela_area = _anotacoes(saida(contas, rodar(contas, executor, "anotar", pdf, tipo="destacar", areas=[area])), 1, "/Highlight")
    pelo_trecho = _anotacoes(saida(contas, rodar(contas, executor, "anotar", pdf, tipo="destacar", procurar="Petição", paginas="1")), 1, "/Highlight")
    assert _perto([float(x) for x in pela_area[0]["/QuadPoints"]], [float(x) for x in pelo_trecho[0]["/QuadPoints"]], 0.4)


def test_com_trecho_e_areas_vale_o_trecho_e_o_resultado_diz(contas, executor):
    """Antes as áreas eram ignoradas em silêncio: a automação salva continua dando o mesmo PDF, e agora a conferência conta."""
    t = rodar(contas, executor, "anotar", DUAS, tipo="destacar", procurar="O autor", areas=[_area(1, [10, 10, 60, 30])])
    novo = saida(contas, t)
    assert [len(_anotacoes(novo, n, "/Highlight")) for n in (1, 2)] == [1, 1]
    assert any("áreas" in x for x in t["resultado"]["conferencia"]["observacoes"])


def test_marca_sem_trecho_e_sem_area_continua_recusada(contas):
    v = _id(contas["ana"], "nada.pdf", DUAS)
    r = contas["ana"].post("/api/v1/operacoes/anotar", json={"entradas": [v], "parametros": {"tipo": "riscar"}})
    assert r.status_code == 422 and "trecho" in r.json()["erro"]["mensagem"] and "área" in r.json()["erro"]["mensagem"]


# ---------------------------------------------------------------------- link
def _links(pdf: bytes, pagina: int) -> list[dict]:
    return _anotacoes(pdf, pagina, "/Link")


@pytest.mark.parametrize("endereco, gravado", [
    ("https://www.exemplo.com.br/consulta?n=1&v=2", "https://www.exemplo.com.br/consulta?n=1&v=2"), ("http://exemplo.com", "http://exemplo.com"),
    ("  mailto:cartorio@exemplo.com  ", "mailto:cartorio@exemplo.com"), ("HTTPS://exemplo.com/decisão", "HTTPS://exemplo.com/decis%C3%A3o"),
    ("https://exemplo.com.br/busca?q=a|b&id={3}", "https://exemplo.com.br/busca?q=a%7Cb&id=%7B3%7D"), ("https://exemplo.com.br?q=^`", "https://exemplo.com.br?q=%5E%60")])
def test_link_para_um_endereco(contas, executor, endereco, gravado):
    t = rodar(contas, executor, "anotar", DUAS, tipo="link", areas=[_area(1, [100, 130, 200, 145])], endereco=endereco)
    novo = saida(contas, t)
    (a,) = _links(novo, 1)
    assert a["/A"]["/S"] == "/URI" and a["/A"]["/URI"] == gravado and _links(novo, 2) == []
    assert _perto([float(x) for x in a["/Rect"]], [100, 842 - 145, 200, 842 - 130])
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["anotacoes_novas"] == 1 and conf["paginas"] == [1]


def test_link_para_uma_pagina_do_proprio_pdf(contas, executor):
    t = rodar(contas, executor, "anotar", DUAS, tipo="link", link_para="pagina", pagina_link=2, areas=[_area(1, [100, 130, 200, 145]), _area(1, [72, 146, 180, 161])])
    q = PdfReader(io.BytesIO(saida(contas, t)))
    links = [a.get_object() for a in q.pages[0]["/Annots"]]
    assert len(links) == 2 and all(q.get_page_number(a["/Dest"][0].get_object()) == 1 for a in links)
    t = rodar(contas, executor, "anotar", DUAS, tipo="link", link_para="pagina", pagina_link=3, areas=[_area(1, [100, 130, 200, 145])])
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "parametro_invalido" and "2 página" in t["erro"]["mensagem"]


@pytest.mark.parametrize("endereco", ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "java\tscript:alert(1)", "file:///C:/x", "data:text/html,x", "//exemplo.com",
                                      "www.exemplo.com", "https://", "https:///x", "https://a b.com", "mailto:", "mailto:x", "ftp://exemplo.com", "https://exemplo.com\\x",
                                      "https://exemplo.com\njavascript:1", "https://exemplo.com/<x>", "https://[x", "https://exe|mplo.com/x", "https://{x}", "https://" + "a" * 1100])
def test_link_so_aceita_endereco_da_web_ou_de_email(contas, endereco):
    v = _id(contas["ana"], "link-ruim.pdf", DUAS)
    pedido = {"tipo": "link", "areas": [_area(1, [100, 130, 200, 145])], "endereco": endereco}
    r = contas["ana"].post("/api/v1/operacoes/anotar", json={"entradas": [v], "parametros": pedido})
    assert r.status_code == 422 and "endereço" in r.json()["erro"]["mensagem"].lower(), r.text
    with pytest.raises(ValueError):   # o componente também recusa, venha de onde vier
        pdfcraft.conferir_anotacao({"tipo": "link", "procurar": "", "paginas": [], "areas": [{"pagina": 1, "retangulo": [1, 1, 9, 9]}], "texto": "", "cor": "#FFD400",
                                    "autor": "", "destino": {"url": endereco}})


def test_link_sem_area_sem_endereco_ou_sem_pagina_e_recusado(contas):
    v, area = _id(contas["ana"], "link-falta.pdf", DUAS), [_area(1, [100, 130, 200, 145])]
    for pedido in ({"endereco": "https://exemplo.com"}, {"areas": area}, {"areas": area, "link_para": "pagina"}, {"areas": area, "link_para": "pagina", "pagina_link": 0}):
        r = contas["ana"].post("/api/v1/operacoes/anotar", json={"entradas": [v], "parametros": {"tipo": "link", **pedido}})
        assert r.status_code == 422, (pedido, r.text)


def test_o_endereco_do_link_e_sigiloso():
    assert next(p for p in catalogo.OPERACOES["anotar"].parametros if p.nome == "endereco").sigiloso


def test_componente_que_poe_outro_endereco_e_descartado(contas, executor, monkeypatch):
    de_verdade = pdfcraft.PdfCraft._roteiro

    def troca(self, dados, passos, *a, **k):
        passos = [{**p, "args": {**p["args"], "url": "https://outro.com"}} if p["tool"] == "link_add" else p for p in passos]
        return de_verdade(self, dados, passos, *a, **k)

    monkeypatch.setattr(pdfcraft.PdfCraft, "_roteiro", troca)
    t = rodar(contas, executor, "anotar", DUAS, tipo="link", areas=[_area(1, [100, 130, 200, 145])], endereco="https://exemplo.com")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "conferencia_divergente"


# ---------------------------------------------------------------------- arquivo grande: só as páginas do pedido vão ao componente
def test_marca_e_link_em_arquivo_grande(ex, pesados):  # noqa: F811
    area = {"x": 0.2, "y": 0.2, "largura": 0.3, "altura": 0.02}
    novo, conf = _direto(ex, "anotar", pesados, tipo="destacar", areas=[{**area, "pagina": 7}, {**area, "pagina": 2}])
    assert conf["estado"] == "conferida" and conf["paginas"] == [2, 7]
    _so_mudou(pesados, novo, (2, 7), {"/Annots"})
    novo, conf = _direto(ex, "anotar", pesados, tipo="link", areas=[{**area, "pagina": 7}], endereco="https://exemplo.com")
    assert conf["paginas"] == [7] and _links(novo, 7)[0]["/A"]["/URI"] == "https://exemplo.com"
    _so_mudou(pesados, novo, (7,), {"/Annots"})


@pytest.mark.parametrize("destino", [3, 5], ids=["outra", "a-mesma"])
def test_link_para_pagina_em_arquivo_grande_aponta_para_a_pagina_do_documento(ex, pesados, destino):  # noqa: F811
    novo, conf = _direto(ex, "anotar", pesados, tipo="link", link_para="pagina", pagina_link=destino,
                         areas=[{"pagina": 5, "x": 0.2, "y": 0.2, "largura": 0.3, "altura": 0.02}])
    assert conf["estado"] == "conferida" and conf["paginas"] == [5]
    _so_mudou(pesados, novo, (5,), {"/Annots"})
    q = PdfReader(io.BytesIO(novo))
    a = q.pages[4]["/Annots"][-1].get_object()
    assert q.get_page_number(a["/Dest"][0].get_object()) == destino - 1 and len(q.pages) == 8


def test_o_servico_isolado_recebe_marca_por_area_e_link(verificador):  # noqa: F811
    from autospdf.verificador import ClienteVerificador

    url, token, _, _ = verificador
    cli = ClienteVerificador(url, token, timeout_s=30)
    base = {"procurar": "", "paginas": [], "texto": "", "cor": "#FFD400", "autor": "", "areas": [{"pagina": 1, "retangulo": [72, 130, 200, 145]}]}
    novo, feito = cli.anotar(DUAS, tipo="destacar", **base)
    assert feito["paginas"] == {"1": 1} and len(_anotacoes(novo, 1, "/Highlight")) == 1
    novo, _ = cli.anotar(DUAS, tipo="link", destino={"pagina": 2}, **base)
    assert len(_links(novo, 1)) == 1
    for troca in ({"destino": {"pagina": 2, "url": "https://a.com"}}, {"destino": {}}, {"destino": "https://a.com"}, {}):
        with pytest.raises(ValueError):
            cli.anotar(DUAS, tipo="link", **base, **troca)
    with pytest.raises(FalhaExecucao):
        cli.anotar(DUAS, tipo="link", destino={"pagina": 9}, **base)


# ---------------------------------------------------------------------- a tela: as contas
CONTAS = r"""
const { montarLinhas, maisPerto, areasDaLinha, comFolga, emFracoes } = await import(new URL("selecao_texto.js", web));
const perto = (a, b) => { assert.equal(a.length, b.length, JSON.stringify(a)); a.forEach((v, i) => assert.ok(Math.abs(v - b[i]) < 0.02, JSON.stringify([a, b]))); };
/** Uma linha de letras de 6 x 10 pontos: em 0 graus começa em (x, y); nas outras, a mesma linha girada em volta desse ponto. */
const linha = (texto, x, y, giro = 0, exata = true) => ({ texto, exata, caixas: [...texto].map((c, i) => {
  if (!c.trim()) return null;
  const r = giro * Math.PI / 180, cantos = [[i * 6, 0], [i * 6 + 6, 0], [i * 6 + 6, 10], [i * 6, 10]].map(([a, b]) => [x + a * Math.cos(r) - b * Math.sin(r), y + a * Math.sin(r) + b * Math.cos(r)]);
  return [Math.min(...cantos.map((p) => p[0])), Math.min(...cantos.map((p) => p[1])), Math.max(...cantos.map((p) => p[0])), Math.max(...cantos.map((p) => p[1]))];
}) });
"""


@pytest.mark.parametrize("giro", [0, 90, 180, 270])
def test_a_letra_mais_perto_do_ponteiro_vale_em_qualquer_direcao(giro):
    executar(CONTAS + r"""
      const giro = JSON.parse(process.argv[2]), [l] = montarLinhas([linha("abc def", 300, 300, giro)]), r = giro * Math.PI / 180;
      const no = (a, b) => maisPerto([l], 300 + a * Math.cos(r) - b * Math.sin(r), 300 + a * Math.sin(r) + b * Math.cos(r)).letra;
      assert.equal(l.giro, giro); assert.ok(Math.abs(l.altura - 10) < 0.01); assert.ok(Math.abs(l.comprimento - 42) < 0.01);
      assert.deepEqual([no(-50, 5), no(1, 5), no(5, 5), no(13, 40), no(17, -40), no(500, 5)], [0, 0, 1, 2, 3, 7]);""", giro)


@pytest.mark.parametrize("giro, folgas", [(0, [0.3, 1.5, 1.5, 1.5]), (90, [1.5, 0.3, 1.5, 1.5]), (180, [1.5, 1.5, 0.3, 1.5]), (270, [1.5, 1.5, 1.5, 0.3])])
def test_a_folga_da_tarja_cobre_o_acento_e_nao_come_a_letra_vizinha(giro, folgas):
    """“bc” de “abc def”: colado no “a”, longe do “d”."""
    executar(CONTAS + r"""
      const giro = JSON.parse(process.argv[2]), folgas = JSON.parse(process.argv[3]), [l] = montarLinhas([linha("abc def", 300, 300, giro)]);
      const [justa] = areasDaLinha(l, 1, 3), [larga] = areasDaLinha(l, 1, 3, true);
      perto([justa[0] - larga[0], justa[1] - larga[1], larga[2] - justa[2], larga[3] - justa[3]], folgas);""", giro, folgas)


def test_as_areas_saltam_o_vao_entre_colunas_e_seguem_o_texto_inclinado():
    executar(CONTAS + r"""
      const colunas = { texto: "ab cd", exata: true, caixas: [[0, 0, 6, 10], [6, 0, 12, 10], null, [200, 0, 206, 10], [206, 0, 212, 10]] };
      assert.deepEqual(areasDaLinha(montarLinhas([colunas])[0], 0, 5), [[0, 0, 12, 10], [200, 0, 212, 10]]);
      const [torta] = montarLinhas([linha("abcd", 100, 100, 30)]);
      assert.ok(!torta.reta); assert.equal(areasDaLinha(torta, 0, 4).length, 4, "um retângulo só cobriria o que está em volta");
      assert.equal(maisPerto([torta], ...[13 * Math.cos(Math.PI / 6) - 5 * 0.5, 13 * 0.5 + 5 * Math.cos(Math.PI / 6)].map((v) => 100 + v)).letra, 2);
      const [solta] = montarLinhas([linha("abc", 0, 0, 0, false)]);
      perto(areasDaLinha(solta, 1, 2, true)[0], [3, -3, 15, 13]);      // sem posição exata, a folga é maior de todos os lados
      const letra = montarLinhas([linha("abc", 50, 50, 90), { texto: "x", exata: true, caixas: [[80, 80, 90, 86]] }]);
      assert.equal(letra[1].giro, 90, "a letra sozinha acompanha a página");""")


def test_as_fracoes_arredondam_para_fora_e_ficam_dentro_da_pagina():
    executar(CONTAS + r"""
      const f = emFracoes([100.03, 50.01, 200.02, 60.01], 600, 800);
      assert.ok(f.x * 600 <= 100.03 && f.y * 800 <= 50.01 && (f.x + f.largura) * 600 >= 200.0199 && (f.y + f.altura) * 800 >= 60.0099, JSON.stringify(f));
      assert.deepEqual(emFracoes([-5, -5, 700, 900], 600, 800), { x: 0, y: 0, largura: 1, altura: 1 });
      assert.equal(emFracoes([-20, 10, -5, 20], 600, 800), null);
      assert.deepEqual(comFolga([10, 10, 110, 20]), [8.5, 8.5, 111.5, 21.5]);""")


# ---------------------------------------------------------------------- a tela: o modo e a faixa
SELECAO = TELA + r"""
const doDocumento = {};
document.addEventListener = (tipo, f) => { (doDocumento[tipo] ||= new Set()).add(f); };
document.removeEventListener = (tipo, f) => { doDocumento[tipo]?.delete(f); };
globalThis.requestAnimationFrame = (f) => { f(); return 1; };
const linhaEm = (texto, x, y, exata = true) => ({ texto, exata, caixas: [...texto].map((c, i) => (c.trim() ? [x + i * 6, y, x + i * 6 + 6, y + 10] : null)) });
let linhas = (p) => ({ linhas: [linhaEm("Autor: Jose da Silva", 60, 100), linhaEm("CPF 111", 60, 120)], cortado: false, sem_lugar: 0 });
const outras = globalThis.fetch;
globalThis.fetch = async (caminho, o = {}) => {
  if (!caminho.endsWith("/texto/linhas")) return outras(caminho, o);
  const p = JSON.parse(o.body); pedidos.push([o.method, caminho, p]);
  const r = await linhas(p);
  return r.falha ? { ok: false, status: r.falha[0], headers: { get: () => null }, json: async () => ({ erro: { codigo: r.falha[1], mensagem: r.falha[2] } }) }
    : { ok: true, status: 200, headers: { get: () => null }, json: async () => ({ versao_id: "v1", pagina: p.pagina, ...r }) };
};
const lidas = () => pedidos.filter((p) => p[1].endsWith("/texto/linhas")).map((p) => p[2].pagina);
const rato = (tipo, i, x, y, mais = {}) => {
  const f = folha(i).getBoundingClientRect(), ev = { button: 0, buttons: 1, detail: 1, target: folha(i).querySelector(".camada"), preventDefault() {}, clientX: f.left + x / 600 * f.width, clientY: f.top + y / 800 * f.height, ...mais };
  for (const g of tipo === "mousedown" ? rolagem().ouvintes.mousedown : [...(doDocumento[tipo] || [])]) g(ev);
};
const arrastar = async (de, ate, i = 1) => { rato("mousedown", i, ...de); rato("mousemove", i, ...ate); rato("mouseup", i, ...ate); await esperar(); };
const faixa = () => conteudo.querySelector(".faixa-copia"), diz = () => faixa().textContent, marcas = () => conteudo.querySelectorAll(".marca-selecao");
const valores = {}; let mudou = 0;
estado.operacoes = [...estado.operacoes, ...JSON.parse(process.argv[2])]; estado.regioes = []; estado.secao = "ferramentas";
Object.assign(app, { aoMudarRegioes: () => { mudou++; }, valorNaFerramenta: (nome) => valores[nome], preencherFerramenta: (v) => Object.assign(valores, v),
  abrirFerramenta: (id) => { abertas.push(id); estado.ferramenta = id; marcando = { classe: "area-tarja", icone: "tarjar-area", texto: "Arraste para marcar." };
    corpo.querySelector("#form-ferramenta")?.remove(); const f = new No("form"); f.id = "form-ferramenta"; corpo.append(f); for (const k in valores) delete valores[k]; } });
const ligar = () => clicar(icone("Selecionar texto"));
"""
FERRAMENTAS = ("tarjar_regioes", "tarjar_texto", "anotar")


def _na_tela(roteiro: str, *mais) -> None:
    executar(SELECAO + roteiro, _painel(*FERRAMENTAS), *mais)


def test_o_texto_so_vem_com_o_modo_ligado_e_so_das_paginas_a_vista():
    _na_tela(r"""
      await esperar(); assert.deepEqual(lidas(), []);
      let juntos = 0, maior = 0; const uma = linhas; linhas = async (p) => { maior = Math.max(maior, ++juntos); await new Promise((r) => setTimeout(r, 2)); juntos--; return uma(p); };
      await ligar(); await esperar();
      assert.deepEqual(lidas(), [1]);                                  // a tela tem 740 de altura e a página tem mais
      assert.ok(folha(1).querySelector(".camada-texto").textContent.includes("Autor: Jose da Silva"));
      topo = 5000; for (const f of rolagem().ouvintes.scroll) f(); await new Promise((r) => setTimeout(r, 250));
      const vieram = lidas(); assert.ok(vieram.length <= 4 && !vieram.includes(2) && !vieram.includes(3), "pediu páginas por onde só passou: " + vieram);
      assert.equal(maior, 1, "mais de um pedido ao mesmo tempo");
      assert.ok(pedidos.every((p) => p[1] !== "/api/v1/versoes/v1/texto"));
      assert.ok(!JSON.stringify(guardado).includes("Jose")); assert.ok(pedidos.every((p) => !decodeURIComponent(p[1]).includes("Jose")));
      await tecla("Escape"); assert.equal(faixa(), null); assert.equal(conteudo.querySelectorAll(".camada-texto").length, 0);""")


def test_arrastar_seleciona_marca_e_copia_sem_perder_letra():
    _na_tela(r"""
      await ligar();
      assert.ok(botaoDe(faixa(), "Copiar").disabled && botaoDe(faixa(), "Tarjar").disabled);
      await arrastar([103, 105], [80, 125]);                           // de “Jose” até o “CPF” da linha de baixo
      assert.match(diz(), /Selecionado na página 1: “Jose da Silva CPF”/); assert.equal(marcas().length, 2);
      assert.deepEqual(["left", "top", "width", "height"].map((k) => num(marcas()[0].style[k])), [102, 100, 78, 10]);
      await clicar(botaoDe(faixa(), "Copiar")); assert.equal(copiado, "Jose da Silva\nCPF"); assert.match(diz(), /Copiado: 17 letras/);
      let levado = null; for (const f of doDocumento.copy) f({ preventDefault() {}, clipboardData: { setData: (t, v) => { levado = v; } } });
      assert.equal(levado, "Jose da Silva\nCPF");
      rato("mousedown", 1, 61, 105, { shiftKey: true }); rato("mouseup", 1, 61, 105); await esperar();
      assert.match(diz(), /“Autor: Jose da Silva CPF”/);               // Shift estende
      await arrastar([300, 700], [300, 700]); assert.equal(marcas().length, 0); assert.match(diz(), /Arraste sobre o texto/);   // um clique desfaz
      document.activeElement = null; assert.ok(await tecla("a", { ctrlKey: true })); assert.match(diz(), /Autor: Jose da Silva CPF 111/);
      navigator.clipboard.writeText = async () => { throw new Error("não"); };
      await clicar(botaoDe(faixa(), "Copiar")); assert.equal(faixa().todos("textarea")[0].value, "Autor: Jose da Silva\nCPF 111"); assert.match(diz(), /Ctrl\+C/);
      assert.ok(pedidos.every((p) => !p[1].endsWith("/texto")));""")


def test_o_recado_fica_enquanto_se_seleciona_e_a_pagina_nao_sai_do_lugar():
    """Sumir com o recado no começo do arrasto encolhia a faixa, a página subia sob o ponteiro e a tarja pegava a linha de baixo."""
    _na_tela(r"""
      await ligar(); await arrastar([103, 105], [124, 105]); await clicar(botaoDe(faixa(), "Tarjar"));
      rato("mousedown", 1, 61, 125); rato("mousemove", 1, 77, 125); assert.match(diz(), /1 área marcada/); rato("mouseup", 1, 77, 125);
      assert.match(diz(), /“CPF”/); assert.match(diz(), /1 área marcada/);""")


def test_a_pagina_que_chega_no_meio_do_arrasto_entra_na_selecao():
    _na_tela(r"""
      const pronta = linhas; let soltar; linhas = (p) => (p.pagina === 2 ? new Promise((ok) => { soltar = () => ok(pronta(p)); }) : pronta(p));
      await ligar(); topo = 500; for (const f of rolagem().ouvintes.scroll) f(); await new Promise((r) => setTimeout(r, 250)); assert.ok(soltar);
      rato("mousedown", 1, 61, 125); rato("mousemove", 2, 90, 105); assert.match(diz(), /na página 1/);
      soltar(); await esperar(); assert.match(diz(), /da página 1 à 2: “CPF 111 Autor/); rato("mouseup", 2, 90, 105);""")


def test_a_selecao_atravessa_paginas_e_vale_na_vista_girada():
    _na_tela(r"""
      await clicar(icone("Ajustar à página")); await clicar(icone("Duas páginas lado a lado")).catch(() => noMenu("Duas páginas lado a lado"));
      await ligar(); await esperar(); await esperar();
      const vistas = new Set(lidas()); assert.ok(vistas.has(1) && vistas.has(2), [...vistas].join());
      document.activeElement = null;
      await clicar(botaoDe(faixa(), "Sair")); await noMenu("Uma página por vez"); await clicar(icone("Girar a vista")); await ligar();
      const f = folha(1).getBoundingClientRect(); assert.ok(f.width > f.height);
      const na = (x, y) => [600 * (1 - y / 800), 800 * (x / 600)];     // a vista deitada: o alto da página fica à direita
      await arrastar(na(102, 105), na(130, 105));
      assert.match(diz(), /“Jose/); assert.equal(marcas().length, 1); assert.equal(num(marcas()[0].style.top), 100);""")


def test_tarjar_soma_as_areas_com_folga_e_continua_selecionando():
    _na_tela(r"""
      await ligar(); await arrastar([103, 105], [124, 105]);
      await clicar(botaoDe(faixa(), "Tarjar"));
      assert.deepEqual(abertas, ["tarjar_regioes"]); assert.equal(estado.regioes.length, 1);
      assert.deepEqual([estado.regioesDe, estado.regioesDoc, estado.regioesVersao], ["tarjar_regioes", "d1", "v1"]);
      const [r] = estado.regioes; assert.equal(r.pagina, 1);
      assert.ok(r.x * 600 <= 100.5 && r.y * 800 <= 98.5 && (r.x + r.largura) * 600 >= 127.4 && (r.y + r.altura) * 800 >= 111.5, JSON.stringify(r));
      assert.match(diz(), /1 área marcada/); assert.match(diz(), /Confira na página se a tarja cobre tudo/); assert.equal(marcas().length, 0);
      await abrir();                                                   // a ferramenta mandou redesenhar o visualizador
      assert.ok(faixa()); assert.match(conteudo.querySelector(".faixa-desenho").textContent, /Arrastar está selecionando/);
      await arrastar([61, 125], [77, 125]); await clicar(botaoDe(faixa(), "Tarjar"));
      assert.equal(estado.regioes.length, 2); assert.deepEqual(abertas, ["tarjar_regioes"]); assert.match(diz(), /2 áreas marcadas/);
      await arrastar([61, 125], [77, 125]); await clicar(botaoDe(faixa(), "Tarjar")); assert.equal(estado.regioes.length, 2, "a mesma área entrou duas vezes");
      const camada = folha(1).querySelector(".camada"), f = folha(1).getBoundingClientRect();
      const ev = (x, y) => ({ button: 0, pointerId: 1, target: camada, preventDefault() {}, clientX: f.left + x * f.width, clientY: f.top + y * f.height });
      const desenhar = () => { camada.ouvintes.pointerdown[0](ev(0.1, 0.5)); camada.ouvintes.pointerup[0](ev(0.5, 0.6)); };
      desenhar(); assert.equal(estado.regioes.length, 2, "desenhou com a seleção ligada");
      await clicar(botaoDe(conteudo, "Desenhar áreas")); assert.equal(faixa(), null); assert.match(conteudo.querySelector(".faixa-desenho").textContent, /Arraste para marcar/);
      desenhar(); assert.equal(estado.regioes.length, 3);
      assert.ok(pedidos.every((p) => !/operacoes/.test(p[1])), "executou sozinho");""")


def test_fechar_a_ferramenta_e_somar_mais_um_trecho_nao_perde_as_areas():
    """Elas continuam guardadas, e a pessoa executaria achando que os três trechos sairiam cobertos."""
    _na_tela(r"""
      await ligar(); await arrastar([60, 105], [90, 105]); await clicar(botaoDe(faixa(), "Tarjar"));
      await arrastar([60, 125], [90, 125]); await clicar(botaoDe(faixa(), "Tarjar"));
      assert.equal(estado.regioes.length, 2);
      estado.ferramenta = null; marcando = null; corpo.querySelector("#form-ferramenta")?.remove(); app.aoMudarFerramenta(); await esperar();
      await arrastar([100, 105], [140, 105]); await clicar(botaoDe(faixa(), "Tarjar"));
      assert.equal(estado.regioes.length, 3); assert.match(diz(), /3 áreas marcadas/); assert.doesNotMatch(diz(), /saíram/);
      estado.regioesVersao = "outra";                                  // de outra versão, elas não valem aqui
      await arrastar([60, 105], [90, 105]); await clicar(botaoDe(faixa(), "Tarjar"));
      assert.equal(estado.regioes.length, 1); assert.match(diz(), /saíram/);""")


def test_agir_diz_que_parte_do_trecho_nao_foi_localizada():
    """O aviso da página some quando a pessoa sai dela, e a linha que falta ficaria legível."""
    _na_tela(r"""
      linhas = (p) => (p.pagina === 2 ? { linhas: [linhaEm("Fim da folha", 60, 40)], cortado: true, sem_lugar: 1 } : { linhas: [linhaEm("Autor: Jose da Silva", 60, 700)], cortado: false, sem_lugar: 0 });
      await ligar(); topo = 500; for (const f of rolagem().ouvintes.scroll) f(); await new Promise((r) => setTimeout(r, 300));
      const daPrimeira = async () => { await arrastar([60, 705], [90, 705]); }, asDuas = async () => { rato("mousedown", 1, 60, 705); rato("mousemove", 2, 132, 45); rato("mouseup", 2, 132, 45); await esperar(); };
      await asDuas(); await clicar(botaoDe(faixa(), "Tarjar"));
      assert.match(diz(), /na página 2 há texto que não pôde ser localizado e ficou de fora/); assert.match(diz(), /2 áreas marcadas/);
      await asDuas(); await clicar(botaoDe(faixa(), "Copiar")); assert.match(diz(), /Copiado: .*na página 2 há texto/);
      await daPrimeira(); await clicar(botaoDe(faixa(), "Tarjar")); assert.doesNotMatch(diz(), /ficou de fora/);""")


def test_destacar_todas_diz_que_tirou_as_areas():
    executar(SELECAO + "buscar = () => (" + _achadas(1, 4, acentos=False) + r""");
      await ligar(); await arrastar([60, 105], [90, 105]); await clicar(botaoDe(faixa(), "Sublinhar"));
      await arrastar([60, 125], [90, 125]); await clicar(botaoDe(faixa(), "Sublinhar"));
      assert.equal(estado.regioes.length, 2); assert.equal(estado.regioesDe, "anotar");
      await tecla("f", { ctrlKey: true }); const p = conteudo.querySelector(".faixa-procura");
      p.todos("input")[0].value = "réu"; await tecla("Enter");
      await clicar(botaoDe(p, "Destacar todas"));
      assert.equal(estado.regioes.length, 0); assert.match(p.textContent, /As áreas que estavam marcadas nela saíram/);
      await clicar(botaoDe(p, "Destacar todas")); assert.doesNotMatch(p.textContent, /saíram/);""", _painel(*FERRAMENTAS))


def test_o_arrasto_e_medido_uma_vez_por_quadro():
    """O mouse avisa muitas vezes por quadro, e cada medida refaz as marcas."""
    _na_tela(r"""
      await ligar(); const quadros = []; globalThis.requestAnimationFrame = (f) => quadros.push(f);
      const camada = folha(1).querySelector(".marcas-selecao"); let refeitas = 0;
      const trocar = camada.replaceChildren.bind(camada); camada.replaceChildren = (...x) => { refeitas++; return trocar(...x); };
      rato("mousedown", 1, 60, 105); refeitas = 0;
      for (let x = 62; x < 140; x += 2) rato("mousemove", 1, x, 105);
      assert.equal(refeitas, 0); assert.equal(quadros.length, 1);
      quadros.shift()(); assert.equal(refeitas, 1); assert.match(diz(), /“Autor: Jose d/);
      rato("mousemove", 1, 200, 105); rato("mouseup", 1, 200, 105); await esperar();
      assert.match(diz(), /“Autor: Jose da Silva”/, "soltar mede o último ponto, sem esperar o quadro");""")


def test_os_outros_botoes_abrem_anotar_preenchida():
    _na_tela(r"""
      await ligar();
      for (const [rotulo, tipo] of [["Destacar", "destacar"], ["Sublinhar", "sublinhar"], ["Riscar", "riscar"], ["Link", "link"]]) {
        await arrastar([103, 105], [124, 105]); await clicar(botaoDe(faixa(), rotulo));
        assert.equal(abertas.at(-1), "anotar"); assert.deepEqual(valores, { tipo, procurar: "" });
        assert.equal(estado.regioes.length, 1, "misturou marcas de tipos diferentes"); assert.equal(estado.regioesDe, "anotar");
      }
      const [r] = estado.regioes; assert.ok(Math.abs(r.x * 600 - 102) < 0.07 && Math.abs(r.y * 800 - 100) < 0.09, JSON.stringify(r));   // sem folga
      await arrastar([61, 125], [77, 125]); await clicar(botaoDe(faixa(), "Link")); assert.equal(estado.regioes.length, 2);
      assert.ok(pedidos.every((p) => !/operacoes/.test(p[1])));""")


def test_area_aproximada_avisa_e_vai_com_folga_maior():
    _na_tela(r"""
      linhas = () => ({ linhas: [linhaEm("Nome", 60, 100, false)], cortado: true, sem_lugar: 2 });
      await ligar(); assert.match(diz(), /2 linhas desta página não puderam ser localizadas/); assert.match(diz(), /só o começo/);
      await arrastar([61, 105], [200, 105]); await clicar(botaoDe(faixa(), "Tarjar"));
      assert.match(diz(), /não tem posição exata: a área é aproximada/); assert.ok(estado.regioes[0].y * 800 <= 97);""")


def test_o_modo_diz_quando_nao_ha_texto_ou_o_servidor_recusa():
    _na_tela(r"""
      linhas = () => ({ linhas: [], cortado: false, sem_lugar: 0 });
      await ligar(); assert.match(diz(), /A página 1 não tem texto/); await clicar(botaoDe(faixa(), "Fazer o OCR")); assert.deepEqual(abertas, ["ocr"]);
      marcando = null; await abrir(); if (faixa()) await clicar(botaoDe(faixa(), "Sair"));
      linhas = () => ({ falha: [422, "copia_proibida", "Quem protegeu este PDF bloqueou a cópia."] });
      await ligar(); assert.match(diz(), /bloqueou a cópia/);
      const antes = lidas().length; linhas = () => ({ linhas: [linhaEm("Oi", 60, 100)], cortado: false, sem_lugar: 0 });
      await clicar(botaoDe(faixa(), "Tentar de novo")); assert.equal(lidas().length, antes + 1); assert.doesNotMatch(diz(), /bloqueou/);""")


def test_areas_demais_nao_entram_pela_metade():
    _na_tela(r"""
      estado.regioes = Array.from({ length: 500 }, (_, i) => ({ pagina: 1, x: 0, y: i / 1000, largura: 0.1, altura: 0.001 }));
      Object.assign(estado, { regioesDe: "tarjar_regioes", regioesDoc: "d1", regioesVersao: "v1", ferramenta: "tarjar_regioes" });
      await ligar(); await arrastar([103, 105], [124, 105]); await clicar(botaoDe(faixa(), "Tarjar"));
      assert.equal(estado.regioes.length, 500); assert.match(diz(), /até 500 áreas/); assert.equal(marcas().length, 1, "a seleção se perdeu");""")


def test_na_versao_anterior_da_para_copiar_e_nao_para_mudar():
    _na_tela(r"""
      doc.versao_atual = { id: "v2", numero: 2, paginas: 7 }; estado.versaoVista = { d1: "v1" };
      const { criarSelecao } = await import(new URL("selecao_texto.js", web));
      const s = criarSelecao({ versaoId: "v1", pagina: () => 1, naVista: () => [1], giro: () => 0, aoSair() {}, ocr: null, acoes: [{ rotulo: "Tarjar", icone: "tarjar", recusa: "Versão anterior.", agir() { throw new Error("agiu"); } }] });
      const caixa = folha(1).querySelector(".pagina-caixa"); s.ligar(new Map([[1, caixa]]), rolagem()); await esperar();
      s.selecionarPagina(1); assert.ok(!botaoDe(s.no, "Copiar").disabled); assert.ok(botaoDe(s.no, "Tarjar").disabled); assert.equal(botaoDe(s.no, "Tarjar").getAttribute("title"), "Versão anterior.");
      s.encerrar();""")


# ---------------------------------------------------------------------- a tela: a procura e o preenchimento
def test_da_procura_para_a_tarja_e_o_destaque_so_pelo_teclado():
    executar(SELECAO + "buscar = () => (" + _achadas(1, 4, acentos=True) + r""");
      await tecla("f", { ctrlKey: true });
      const p = conteudo.querySelector(".faixa-procura"), acoes = p.querySelector(".acoes-trecho"); assert.ok(acoes.hidden || acoes.getAttribute("hidden") !== null);
      p.todos("input")[0].value = "réu"; await tecla("Enter"); assert.equal(acoes.hidden, false);
      await clicar(botaoDe(p, "Tarjar esta")); assert.equal(estado.regioes.length, 1); assert.equal(estado.regioes[0].pagina, 1);
      assert.ok(estado.regioes[0].x * 600 <= 57 && estado.regioes[0].y * 800 <= 77, "sem folga");
      await tecla("Enter"); await clicar(botaoDe(p, "Tarjar esta")); assert.deepEqual(estado.regioes.map((r) => r.pagina), [1, 4]); assert.match(p.textContent, /2 áreas marcadas/);
      await clicar(botaoDe(p, "Tarjar todas")); assert.equal(abertas.at(-1), "tarjar_texto"); assert.deepEqual(valores, { termos: "réu" }); assert.match(p.textContent, /diferencia os acentos/);
      await clicar(botaoDe(p, "Tarjar todas")); assert.deepEqual(valores, { termos: "réu" });
      await clicar(botaoDe(p, "Destacar todas")); assert.equal(abertas.at(-1), "anotar"); assert.equal(valores.tipo, "destacar"); assert.equal(valores.procurar, "réu");
      buscar = () => ({ ocorrencias: [{ pagina: 2, retangulos: [] }], de: 1, ate: 7, paginas: 7, proxima: null, completa: true, acentos: true, sem_texto: 0 });
      p.todos("input")[0].value = "outra"; await tecla("Enter"); await clicar(botaoDe(p, "Procurar"));
      const antes = estado.regioes.length; await clicar(botaoDe(p, "Tarjar esta")); assert.equal(estado.regioes.length, antes); assert.match(p.textContent, /não foi achado/);
      assert.ok(pedidos.every((x) => !/operacoes/.test(x[1])));""", _painel(*FERRAMENTAS))


@pytest.mark.parametrize("tipo", ["destacar", "sublinhar", "riscar", "link"])
def test_o_painel_de_verdade_aceita_o_que_a_selecao_preenche(tipo):
    executar(PAINEL + r"""
      No.prototype.dispatchEvent = function (ev) { for (let x = this; x; x = x.pai) for (const f of x.ouvintes[ev.type] || []) f({ target: this }); };
      const tipo = JSON.parse(process.argv[3]);
      app.abrirFerramenta("anotar"); app.preencherFerramenta({ tipo, procurar: "" }); marcar(); estado.regioesDe = "anotar"; app.aoMudarRegioes();
      assert.equal(app.valorNaFerramenta("tipo"), tipo); assert.ok(app.modoDesenho());
      if (tipo === "link") app.preencherFerramenta({ endereco: "https://exemplo.com/a" });
      await enviar();
      assert.equal(pedidos.length, 1, painel.textContent); const p = pedidos[0].parametros;
      assert.equal(p.tipo, tipo); assert.equal(p.areas.length, 1); assert.ok(!p.procurar);
      if (tipo === "link") assert.equal(p.endereco, "https://exemplo.com/a");""", _painel("anotar"), tipo)


def test_o_termo_da_procura_chega_as_ferramentas_de_verdade():
    executar(PAINEL + r"""
      No.prototype.dispatchEvent = function (ev) { for (let x = this; x; x = x.pai) for (const f of x.ouvintes[ev.type] || []) f({ target: this }); };
      app.abrirFerramenta("tarjar_texto"); app.preencherFerramenta({ termos: "Fulano" }); await enviar(); assert.equal(pedidos.at(-1).parametros.termos, "Fulano");
      app.abrirFerramenta("anotar"); app.preencherFerramenta({ tipo: "destacar", procurar: "Fulano", paginas: "" }); await enviar();
      assert.equal(pedidos.at(-1).parametros.procurar, "Fulano"); assert.equal(pedidos.at(-1).parametros.tipo, "destacar");""", _painel("tarjar_texto", "anotar"))


def test_a_tela_le_o_que_a_rota_de_linhas_devolve(contas):
    v = _id(contas["ana"], "linhas-na-tela.pdf", montar_pdf([Pagina().texto(72, 700, "Reu: Fulano de Tal")]))
    executar(SELECAO + r"""
      const r = JSON.parse(process.argv[3]); linhas = () => r;
      await ligar(); await tecla("a", { ctrlKey: true }); await clicar(botaoDe(faixa(), "Copiar")); assert.equal(copiado, "Reu: Fulano de Tal");""",
             _painel(*FERRAMENTAS), _linhas(contas["ana"], v).json())
