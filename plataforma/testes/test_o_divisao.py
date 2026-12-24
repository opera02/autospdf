"""Divisão avançada (PDF-27): por tamanho ou quantidade, por capítulos, em seções e por folha separadora com QR Code."""

from __future__ import annotations

import io
import os

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject, NumberObject

from autospdf import sinteticos
from imagem_png import caixa_escura

P = sinteticos.Pagina


def _doc(*textos: str) -> bytes:
    return sinteticos.montar_pdf([P().texto(72, 760, t, 20) if t else P() for t in textos], "Autos")


def _gravar(w: PdfWriter) -> bytes:
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _com_imagens(kbytes: list[int], compartilhada: bool = False) -> bytes:
    """Uma página para cada valor, com uma imagem que não comprime, mais ou menos desse tamanho."""
    w = PdfWriter(clone_from=io.BytesIO(_doc(*(f"Folha {i}" for i in range(1, len(kbytes) + 1)))))
    ref = None
    for p, kb in zip(w.pages, kbytes):
        if ref is None or not compartilhada:
            img = DecodedStreamObject()
            img.set_data(os.urandom(kb * 1000))
            img.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"), NameObject("/Width"): NumberObject(1000),
                        NameObject("/Height"): NumberObject(kb), NameObject("/ColorSpace"): NameObject("/DeviceGray"), NameObject("/BitsPerComponent"): NumberObject(8)})
            ref = w._add_object(img)
        from pypdf.generic import DictionaryObject
        p["/Resources"][NameObject("/XObject")] = DictionaryObject({NameObject("/Im"): ref})
        desenho = DecodedStreamObject()   # a página usa a imagem: a que ninguém usa sai do resultado (ADR 91)
        desenho.set_data(p.get_contents().get_data() + b"\nq 9 0 0 9 0 0 cm /Im Do Q")
        p[NameObject("/Contents")] = w._add_object(desenho)
    return _gravar(w)


def _com_marcadores(dados: bytes, *itens) -> bytes:
    """itens: (título, página, pai) — o pai é a posição de um item anterior."""
    w, refs = PdfWriter(clone_from=io.BytesIO(dados)), []
    for titulo, pagina, *pai in itens:
        refs.append(w.add_outline_item(titulo, pagina - 1, parent=refs[pai[0]] if pai else None))
    return _gravar(w)


def _rodar(usuario, executor, op, dados, nome="Autos.pdf", **params):
    vid = usuario.enviar(nome, dados).json()["versao_atual"]["id"]
    r, t = usuario.operar(op, [vid], executor, **params)
    assert r.status_code == 202, r.text
    return t


def _partes(usuario, t) -> list[tuple[str, bytes]]:
    assert t["estado"] == "concluido", t["erro"]
    nomes = {d["id"]: d["nome"] for d in usuario.get("/api/v1/arquivos").json()["arquivos"]}
    return [(nomes[s["documento_id"]], usuario.get(f"/api/v1/versoes/{s['versao_id']}/conteudo").content) for s in t["resultado"]["saidas"]]


def _textos(dados: bytes) -> list[str]:
    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(dados)).pages]


# ---------------------------------------------------------------------------- tamanho e quantidade
def test_nenhuma_parte_passa_do_tamanho_pedido(contas, executor):
    """O corte por tamanho do núcleo mede a cada cinco páginas e devolve partes acima do limite."""
    ana = contas["ana"]
    partes = _partes(ana, t := _rodar(ana, executor, "dividir_tamanho", _com_imagens([300] * 12), criterio="tamanho", valor=1))
    assert [len(d) <= 1_000_000 for _, d in partes] == [True] * 4
    assert [_textos(d) for _, d in partes] == [[f"Folha {i}" for i in range(k, k + 3)] for k in (1, 4, 7, 10)]
    assert [n for n, _ in partes] == [f"Autos parte {i}.pdf" for i in (1, 2, 3, 4)]
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["paginas"] == 12 and not conf.get("acima_do_limite")


def test_pagina_maior_que_o_limite_sai_sozinha_e_e_avisada(contas, executor):
    ana = contas["ana"]
    partes = _partes(ana, t := _rodar(ana, executor, "dividir_tamanho", _com_imagens([300, 300, 1500, 300]), criterio="tamanho", valor=1))
    assert [_textos(d) for _, d in partes] == [["Folha 1", "Folha 2"], ["Folha 3"], ["Folha 4"]]
    assert t["resultado"]["conferencia"]["acima_do_limite"] == [2]


def test_imagem_repetida_em_todas_as_paginas_conta_uma_vez_por_parte(contas, executor):
    """Um timbre de 400 KB usado em todas as páginas não pode render uma parte por página."""
    ana = contas["ana"]
    dados = _com_imagens([400] * 6, compartilhada=True)
    t = _rodar(ana, executor, "dividir_tamanho", dados, criterio="tamanho", valor=0.3)
    assert len(_partes(ana, t)) == 6 and t["resultado"]["conferencia"]["acima_do_limite"] == [1, 2, 3, 4, 5, 6]
    t = _rodar(ana, executor, "dividir_tamanho", dados, criterio="tamanho", valor=1)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "nada_a_dividir" and "já cabe" in t["erro"]["mensagem"]


@pytest.mark.parametrize("criterio, valor, esperado", [("paginas", 3, [3, 3, 1]), ("partes", 3, [3, 2, 2]), ("partes", 7, [1] * 7)])
def test_divisao_por_numero_de_paginas_ou_de_partes(contas, executor, criterio, valor, esperado):
    ana = contas["ana"]
    folhas = [f"Folha {i}" for i in range(1, 8)]
    partes = [_textos(d) for _, d in _partes(ana, _rodar(ana, executor, "dividir_tamanho", _doc(*folhas), criterio=criterio, valor=valor))]
    assert [len(p) for p in partes] == esperado and sum(partes, []) == folhas


@pytest.mark.parametrize("criterio, valor, codigo", [("paginas", 7, "nada_a_dividir"), ("partes", 8, "paginas_insuficientes"), ("partes", 1, None),
                                                     ("paginas", 1.5, None), ("partes", 201, None), ("tamanho", 0, None)])
def test_divisao_impossivel_ou_sem_efeito_tem_aviso_claro(contas, executor, criterio, valor, codigo):
    ana = contas["ana"]
    vid = ana.enviar("Autos.pdf", _doc(*"abcdefg")).json()["versao_atual"]["id"]
    r, t = ana.operar("dividir_tamanho", [vid], executor, criterio=criterio, valor=valor)
    if codigo is None:
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "parametro_invalido", r.text
    else:
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == codigo


def test_mais_de_200_partes_e_recusado_antes_de_dividir(contas, executor):
    ana = contas["ana"]
    t = _rodar(ana, executor, "dividir_tamanho", _doc(*(str(i) for i in range(201))), criterio="paginas", valor=1)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "partes_demais" and "200" in t["erro"]["mensagem"]


# ---------------------------------------------------------------------------- capítulos
def test_capitulos_viram_arquivos_com_o_titulo_e_o_inicio_nao_se_perde(contas, executor):
    """O corte por capítulos do núcleo descarta as páginas que vêm antes do primeiro marcador."""
    ana = contas["ana"]
    dados = _com_marcadores(_doc("Capa", "Inicial", "Pedidos", "Defesa", "Anexo da defesa"), ("Petição inicial", 2), ("Contestação: réu/autor", 4))
    partes = _partes(ana, t := _rodar(ana, executor, "dividir_capitulos", dados))
    assert [(n, _textos(d)) for n, d in partes] == [
        ("Autos - 01 Início.pdf", ["Capa"]), ("Autos - 02 Petição inicial.pdf", ["Inicial", "Pedidos"]),
        ("Autos - 03 Contestação_ réu_autor.pdf", ["Defesa", "Anexo da defesa"])]
    assert t["resultado"]["conferencia"]["estado"] == "conferida"


def test_capitulos_por_nivel_fora_de_ordem_e_na_mesma_pagina(contas, executor):
    ana = contas["ana"]
    dados = _com_marcadores(_doc("A", "A1", "B", "C"), ("Parte B", 3), ("Parte A", 1), ("Documento A1", 2, 1), ("Também na B", 3), ("Parte C", 4))
    nomes = lambda nivel: [n for n, _ in _partes(ana, _rodar(ana, executor, "dividir_capitulos", dados, nivel=nivel))]
    assert nomes(1) == ["Autos - 01 Parte A.pdf", "Autos - 02 Parte B.pdf", "Autos - 03 Parte C.pdf"]
    assert nomes(2) == ["Autos - 01 Parte A.pdf", "Autos - 02 Documento A1.pdf", "Autos - 03 Parte B.pdf", "Autos - 04 Parte C.pdf"]


@pytest.mark.parametrize("itens, codigo", [((), "sem_marcadores"), ((("Tudo", 1),), "nada_a_dividir")])
def test_pdf_sem_capitulos_tem_aviso_claro(contas, executor, itens, codigo):
    t = _rodar(contas["ana"], executor, "dividir_capitulos", _com_marcadores(_doc("A", "B"), *itens))
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == codigo


# ---------------------------------------------------------------------------- seções
def _tinta(usuario, vid, pagina) -> tuple | None:
    return caixa_escura(usuario.get(f"/api/v1/versoes/{vid}/paginas/{pagina}/miniatura?largura=800").content)


def _folha_aberta() -> bytes:
    return sinteticos.montar_pdf([P().texto(60, 700, "ESQUERDA", 24).texto(360, 100, "DIREITA", 24), P().texto(360, 700, "SO DIREITA", 24)], "Autos")


def test_secoes_separam_as_colunas_de_cada_pagina(contas, executor):
    ana = contas["ana"]
    t = _rodar(ana, executor, "dividir_secoes", _folha_aberta(), colunas=2, linhas=1, destino="novo_documento")
    (nome, dados), = _partes(ana, t)
    leitor = PdfReader(io.BytesIO(dados))
    assert nome == "Autos (seções).pdf" and [round(float(p.mediabox.width)) for p in leitor.pages] == [298] * 4
    vid = t["resultado"]["saidas"][0]["versao_id"]
    tinta = [_tinta(ana, vid, n) for n in (1, 2, 3, 4)]
    assert tinta[2] is None and all(tinta[i] for i in (0, 1, 3))  # a segunda página só tem texto na coluna da direita
    assert tinta[0][1] < 400 < tinta[1][1]  # em cima à esquerda, embaixo à direita


def test_secoes_podem_eliminar_o_que_ficou_fora(contas, executor):
    ana = contas["ana"]
    escondido = _partes(ana, _rodar(ana, executor, "dividir_secoes", _folha_aberta(), destino="novo_documento"))[0][1]
    assert "DIREITA" in _textos(escondido)[0]  # o corte só esconde: por isso existe a opção e o aviso na tela
    t = _rodar(ana, executor, "dividir_secoes", _folha_aberta(), eliminar_fora=True, destino="novo_documento")
    assert all("DIREITA" not in x and "ESQUERDA" not in x for x in _textos(_partes(ana, t)[0][1]))
    assert _tinta(ana, t["resultado"]["saidas"][0]["versao_id"], 1) is not None


def test_secoes_de_pagina_girada_seguem_o_que_aparece_na_tela(contas, executor):
    ana = contas["ana"]
    w = PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf([P().texto(60, 60, "CANTO", 30)], "Autos")))
    w.pages[0].rotate(90)  # na tela: folha deitada, texto no alto à esquerda
    t = _rodar(ana, executor, "dividir_secoes", _gravar(w), colunas=2, linhas=1, destino="novo_documento")
    vid = t["resultado"]["saidas"][0]["versao_id"]
    assert _tinta(ana, vid, 1) is not None and _tinta(ana, vid, 2) is None
    assert [round(float(v)) for v in PdfReader(io.BytesIO(_partes(ana, t)[0][1])).pages[0].mediabox[2:]] == [421, 595]


def test_secoes_em_arquivos_separados(contas, executor):
    ana = contas["ana"]
    t = _rodar(ana, executor, "dividir_secoes", _folha_aberta(), colunas=2, linhas=2, separar=True)
    partes = _partes(ana, t)
    assert len(partes) == 8 and partes[7][0] == "Autos (seções) parte 8.pdf" and all(len(_textos(d)) == 1 for _, d in partes)
    vid = ana.enviar("A.pdf", _doc("a")).json()["versao_atual"]["id"]
    r, _ = ana.operar("dividir_secoes", [vid], executor, colunas=1, linhas=1)
    assert r.status_code == 422 and "ao menos" in r.json()["erro"]["mensagem"]


# ---------------------------------------------------------------------------- folha separadora
@pytest.fixture(scope="module")
def folha(contas) -> bytes:
    r = contas["ana"].get("/api/v1/modelos/folha-separadora")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and "attachment" in r.headers["content-disposition"]
    return r.content


def _lote(folha: bytes, *itens: str) -> bytes:
    """"Q" é a folha separadora; "" é página em branco; o resto é texto de uma página."""
    w = PdfWriter()
    for i in itens:
        w.append(io.BytesIO(folha if i == "Q" else _doc(i)))
    return _gravar(w)


def test_folha_separadora_tem_instrucao_em_portugues(folha):
    texto = " ".join(_textos(folha))
    assert "Folha separadora" in texto and "entre um documento e outro" in texto and len(PdfReader(io.BytesIO(folha)).pages) == 1


def test_folha_separadora_exige_sessao(app):
    from fastapi.testclient import TestClient
    assert TestClient(app).get("/api/v1/modelos/folha-separadora").status_code == 401


def test_lote_digitalizado_e_separado_nas_folhas(contas, executor, folha):
    """No núcleo, a folha na primeira página continuaria dentro do primeiro documento."""
    ana = contas["ana"]
    lote = _lote(folha, "Q", "Procuração 1", "Procuração 2", "Q", "Q", "Contrato", "Q")
    partes = _partes(ana, t := _rodar(ana, executor, "dividir_qr", lote, "Lote.pdf"))
    assert [(n, _textos(d)) for n, d in partes] == [("Lote parte 1.pdf", ["Procuração 1", "Procuração 2"]), ("Lote parte 2.pdf", ["Contrato"])]
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["paginas_retiradas"] == [1, 4, 5, 7]


def test_lote_frente_e_verso_descarta_o_verso_da_folha(contas, executor, folha):
    ana = contas["ana"]
    lote = _lote(folha, "Q", "", "Laudo", "", "Q", "", "Recibo", "Verso do recibo")
    partes = _partes(ana, t := _rodar(ana, executor, "dividir_qr", lote, "Lote.pdf", frente_verso=True))
    assert [_textos(d) for _, d in partes] == [["Laudo", ""], ["Recibo", "Verso do recibo"]]
    assert t["resultado"]["conferencia"]["paginas_retiradas"] == [1, 2, 5, 6]


def test_lote_sem_folha_separadora_tem_aviso_claro(contas, executor, folha):
    ana = contas["ana"]
    for itens, codigo in ((("A", "B"), "sem_folha_separadora"), (("Q", "Q"), "sem_conteudo")):
        t = _rodar(ana, executor, "dividir_qr", _lote(folha, *itens))
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == codigo


# ---------------------------------------------------------------------------- automações
def test_divisao_fecha_a_automacao_e_mantem_o_nome_do_capitulo(contas, executor):
    ana = contas["ana"]
    passo = {"operacao": "dividir_capitulos", "parametros": {}}
    girar = {"operacao": "girar", "parametros": {"angulo": "180"}}
    for op, params in (("dividir_capitulos", {}), ("dividir_tamanho", {"criterio": "paginas", "valor": 1}), ("dividir_qr", {}), ("dividir_secoes", {"separar": True})):
        r = ana.post("/api/v1/automacoes", json={"nome": "Fora de ordem", "passos": [{"operacao": op, "parametros": params}, girar]})
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "passo_fora_de_ordem", (op, r.text)
    assert ana.post("/api/v1/automacoes", json={"nome": "Seções e giro", "passos": [{"operacao": "dividir_secoes", "parametros": {}}, girar]}).status_code == 201
    r = ana.post("/api/v1/automacoes", json={"nome": "Capítulos", "passos": [girar, passo]})
    t = _rodar(ana, executor, "executar_automacao", _com_marcadores(_doc("A", "B"), ("Um", 1), ("Dois", 2)), automacao=r.json()["id"])
    assert [n for n, _ in _partes(ana, t)] == ["Autos (Capítulos) - 01 Um.pdf", "Autos (Capítulos) - 02 Dois.pdf"]


def test_folha_impressa_e_digitalizada_continua_reconhecida(contas, executor, estado, folha):
    """O lote real chega como imagem: aqui ele passa pela rasterização em tons de cinza antes da divisão."""
    ana = contas["ana"]
    r = estado.stirling.chamar("/api/v1/convert/pdf/img", [("a.pdf", _lote(folha, "Laudo", "Q", "Recibo"))],
                               [("imageFormat", "jpg"), ("singleOrMultiple", "multiple"), ("dpi", "150"), ("colorType", "greyscale")])
    import zipfile
    with zipfile.ZipFile(io.BytesIO(r.conteudo)) as z:
        imagens = [("fileInput", f"{i}.jpg", z.read(n), "image/jpeg") for i, n in enumerate(sorted(z.namelist()))]
    lote = estado.stirling.chamar("/api/v1/convert/img/pdf", [], [("fitOption", "maintainAspectRatio"), ("colorType", "color"), ("autoRotate", "true")], anexos=imagens)
    partes = _partes(ana, t := _rodar(ana, executor, "dividir_qr", lote.conteudo, "Lote.pdf"))
    assert len(partes) == 2 and t["resultado"]["conferencia"]["paginas_retiradas"] == [2]


def test_autos_longos_sao_medidos_em_poucas_chamadas_ao_nucleo():
    from autospdf import divisao
    dados, chamadas = _com_imagens([40] * 300), []

    def cortar(cortes):
        chamadas.append(cortes)
        leitor, partes = PdfReader(io.BytesIO(dados)), []
        for a, b in divisao.faixas(cortes, 300):
            w = PdfWriter()
            for p in leitor.pages[a - 1:b]:
                w.add_page(p)
            partes.append(_gravar(w))
        return partes

    partes, cortes, acima = divisao.por_tamanho(dados, 1_000_000, cortar)
    assert len(chamadas) <= 2 and not acima and max(map(len, partes)) <= 1_000_000 and len(partes) <= 14
