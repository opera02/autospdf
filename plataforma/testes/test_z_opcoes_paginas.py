"""Opções das ferramentas de páginas: ordenar a seleção, índice no unir, modos de reorganizar, páginas em branco guardadas,
seções em páginas escolhidas, grade livre, livreto de um lado, recorte por medidas e o que o endireitar fez."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, NumberObject, TextStringObject

from autospdf import automacoes, blocos, catalogo, sinteticos
from autospdf.catalogo import ParametroInvalido, validar_parametros
from imagem_png import caixa_escura
from tela_simulada import executar

P = sinteticos.Pagina
OPS = catalogo.OPERACOES


def _pdf(n: int, rotulo: str = "Folha", titulo: str = "Autos") -> bytes:
    return sinteticos.montar_pdf([P().texto(72, 760, f"{rotulo} {i}", 24) for i in range(1, n + 1)], titulo)


def _ler(dados: bytes) -> PdfReader:
    return PdfReader(io.BytesIO(dados))


def _textos(dados: bytes) -> list[str]:
    return [" ".join((p.extract_text() or "").split()) for p in _ler(dados).pages]


def _tamanhos(dados: bytes) -> list[tuple[int, int]]:
    return [(round(float(p.cropbox.width)), round(float(p.cropbox.height))) for p in _ler(dados).pages]


def _girar(dados: bytes, pagina: int, angulo: int) -> bytes:
    w = PdfWriter(clone_from=io.BytesIO(dados))
    w.pages[pagina - 1].rotate(angulo)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _operar(usuario, executor, op, dados, nome="Autos.pdf", **params):
    vid = usuario.enviar(nome, dados).json()["versao_atual"]["id"]
    r, t = usuario.operar(op, [vid], executor, **params)
    assert r.status_code == 202, r.text
    return t


def _saidas(usuario, t) -> list[tuple[str, bytes]]:
    assert t["estado"] == "concluido", t["erro"]
    nomes = {d["id"]: d["nome"] for d in usuario.get("/api/v1/arquivos").json()["arquivos"]}
    return [(nomes[s["documento_id"]], usuario.get(f"/api/v1/versoes/{s['versao_id']}/conteudo").content) for s in t["resultado"]["saidas"]]


def _recusa(usuario, op, params, trecho: str):
    vid = usuario.enviar("Recusa.pdf", _pdf(3)).json()["versao_atual"]["id"]
    r = usuario.post(f"/api/v1/operacoes/{op}", json={"entradas": [vid], "parametros": params})
    assert r.status_code == 422 and trecho in r.json()["erro"]["mensagem"], (r.status_code, r.text)


# ---------------------------------------------------------------- 1. ordenar a seleção
SELECAO = """
      const q = document.querySelector, fixos = { "#envio": new No("input"), "#conteudo": new No("div") };
      document.querySelector = (s) => fixos[s] || q(s);
      await import(new URL("bancada.js", web));
      const { app, estado } = base;
      let desenhos = 0;
      app.aoMudarSelecao = () => { desenhos++; };
      const item = (nome, data) => ({ documento_id: nome, versao_id: "v" + nome, nome, criado_em: data });
      estado.selecao = JSON.parse(process.argv[2]).map(([n, d]) => item(n, d));
      const nomes = () => estado.selecao.map((s) => s.nome);
      const lista = () => app.listaSelecao();
      const clicar = async (texto) => { const b = botaoDe(lista(), texto); assert.ok(b, texto); await b.disparar("click"); await esperar(); };
"""


def test_paginas_tela_ordena_a_selecao_por_nome_por_data_e_inverte():
    itens = [["Doc. 10.pdf", "2026-03-01T10:00:00"], ["doc. 2.pdf", "2026-01-05T10:00:00"], ["Ata.pdf", "2026-02-01T10:00:00"],
             ["Árvore.pdf", "2026-01-01T10:00:00"]]
    executar(SELECAO + """
      await clicar("Ordenar por nome");
      assert.deepEqual(nomes(), ["Árvore.pdf", "Ata.pdf", "doc. 2.pdf", "Doc. 10.pdf"]);
      await clicar("Ordenar por data");
      assert.deepEqual(nomes(), ["Árvore.pdf", "doc. 2.pdf", "Ata.pdf", "Doc. 10.pdf"]);
      await clicar("Inverter ordem");
      assert.deepEqual(nomes(), ["Doc. 10.pdf", "Ata.pdf", "doc. 2.pdf", "Árvore.pdf"]);
      assert.equal(desenhos, 3);
      assert.equal(lista().querySelectorAll(".item-selecao").length, 4);   // a lista continua lá, com mover à mão""", itens)


def test_paginas_tela_so_oferece_ordenar_com_dois_ou_mais():
    executar(SELECAO + """
      for (const t of ["Ordenar por nome", "Ordenar por data", "Inverter ordem"]) assert.equal(botaoDe(lista(), t), undefined, t);""",
             [["Só um.pdf", "2026-01-01T10:00:00"]])


# ---------------------------------------------------------------- 2. unir com página de índice
def _unir(usuario, executor, arquivos, **params):
    vids = [usuario.enviar(n, d).json()["versao_atual"]["id"] for n, d in arquivos]
    r, t = usuario.operar("unir", vids, executor, **params)
    assert r.status_code == 202, r.text
    return t


def _marcadores(dados: bytes) -> list[tuple[str, int]]:
    leitor = _ler(dados)
    return [(o.title, o.page if isinstance(o.page, int) else leitor.get_destination_page_number(o)) for o in leitor.outline]


TRES = [("Petição inicial.pdf", _pdf(1, "Pet", "Título da petição")), ("Procuração.pdf", _pdf(2, "Proc")), ("Comprovante.pdf", _pdf(1, "Comp"))]


def test_paginas_unir_com_indice_diz_onde_cada_arquivo_comeca(contas, executor):
    ana = contas["ana"]
    t = _unir(ana, executor, TRES, pagina_indice=True, marcadores=True)
    (_, dados), = _saidas(ana, t)
    paginas = _textos(dados)
    assert len(paginas) == 5 and paginas[1:] == ["Pet 1", "Proc 1", "Proc 2", "Comp 1"]
    assert paginas[0].startswith("Índice") and "Petição inicial 2 Procuração 3 Comprovante 5" in paginas[0], paginas[0]
    assert _marcadores(dados) == [("Índice", 0), ("Petição inicial", 1), ("Procuração", 2), ("Comprovante", 4)]
    assert _ler(dados).metadata.title == "Título da petição"   # as propriedades continuam sendo as do primeiro arquivo
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and "1 página de índice" in conf["resumo"], conf


def _com_catalogo(rotulo: str) -> bytes:
    """Três páginas com o que fica fora delas: anexo, idioma, camada escondida, rótulos, link para um destino e marcador."""
    w = PdfWriter(clone_from=io.BytesIO(_pdf(3, rotulo)))
    w.add_attachment(f"{rotulo}.csv", b"a;b")
    n, raiz = NameObject, w.root_object
    camada = w._add_object(DictionaryObject({n("/Type"): n("/OCG"), n("/Name"): TextStringObject(rotulo)}))
    raiz[n("/OCProperties")] = DictionaryObject({n("/OCGs"): ArrayObject([camada]), n("/D"): DictionaryObject({n("/OFF"): ArrayObject([camada])})})
    raiz[n("/Lang")] = TextStringObject("pt-BR")
    raiz[n("/PageLabels")] = DictionaryObject({n("/Nums"): ArrayObject([NumberObject(0), DictionaryObject({n("/S"): n("/r")}), NumberObject(2),
                                                                        DictionaryObject({n("/S"): n("/D")})])})
    raiz[n("/OpenAction")] = ArrayObject([w.pages[1].indirect_reference, n("/Fit")])
    w.add_named_destination(f"alvo {rotulo}", 2)
    w.add_outline_item(f"Capítulo {rotulo}", 1)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_paginas_indice_nao_tira_do_primeiro_arquivo_o_que_a_uniao_mantem(contas, executor):
    """Com o índice como primeiro arquivo da união, sumiam os anexos, o idioma, as camadas e os destinos dos links do verdadeiro primeiro."""
    ana, arquivos = contas["ana"], [("Um.pdf", _com_catalogo("um")), ("Dois.pdf", _pdf(1, "dois"))]
    (_, sem_indice), = _saidas(ana, _unir(ana, executor, arquivos))
    t = _unir(ana, executor, arquivos, pagina_indice=True, marcadores=True)
    (_, dados), = _saidas(ana, t)
    r = _ler(dados)
    raiz = r.trailer["/Root"]
    assert list(r.attachments) == ["um.csv"] and raiz["/Lang"] == "pt-BR" and "/OCProperties" in raiz
    assert r.get_destination_page_number(r.named_destinations["alvo um"]) == 3
    assert r.page_labels == ["1", *_ler(sem_indice).page_labels] and r.page_labels[1:4] == ["i", "ii", "1"]
    assert _marcadores(dados) == [("Índice", 0), ("Um", 1), ("Dois", 4), ("Capítulo um", 2)]
    assert "/OpenAction" not in raiz, "o arquivo abre no índice"
    assert not t["resultado"]["conferencia"].get("avisos")


@pytest.mark.parametrize("com_indice", [False, True])
def test_paginas_unir_avisa_os_anexos_que_nao_vao(com_indice, contas, executor):
    ana = contas["ana"]
    t = _unir(ana, executor, [("Um.pdf", _pdf(1)), ("Dois.pdf", _com_catalogo("dois")), ("Tres.pdf", _com_catalogo("tres"))], pagina_indice=com_indice)
    aviso, = t["resultado"]["conferencia"]["avisos"]
    assert "2 e 3" in aviso and "Extrair anexos" in aviso and _ler(_saidas(ana, t)[0][1]).attachments == {}


def test_paginas_indice_num_pedido_grande_demais_diz_o_que_fazer(contas, executor, monkeypatch):
    from autospdf import capacidade
    monkeypatch.setattr(capacidade, "indice_mb", lambda config: 0.001)
    t = _unir(contas["ana"], executor, TRES, pagina_indice=True)
    assert t["estado"] == "falhou" and "índice" in t["erro"]["mensagem"], t
    assert _unir(contas["ana"], executor, TRES)["estado"] == "concluido"


def test_paginas_unir_sem_pedir_indice_continua_igual(contas, executor):
    ana = contas["ana"]
    t = _unir(ana, executor, TRES)
    (_, dados), = _saidas(ana, t)
    assert _textos(dados) == ["Pet 1", "Proc 1", "Proc 2", "Comp 1"] and "resumo" not in t["resultado"]["conferencia"]


def test_paginas_indice_de_muitos_arquivos_ocupa_o_que_precisar_e_conta_a_si_mesmo(contas, executor):
    ana = contas["ana"]
    nomes = [f"Documento {i:02d} " + "comprovante_de_pagamento_das_custas_processuais_recursais_e_do_preparo_" * 2 for i in range(1, 51)]
    t = _unir(ana, executor, [(f"{n}.pdf", _pdf(1, f"arq{i}")) for i, n in enumerate(nomes, 1)], pagina_indice=True, marcadores=True)
    (_, dados), = _saidas(ana, t)
    paginas = _textos(dados)
    n_indice = len(paginas) - 50
    assert n_indice >= 3 and paginas[n_indice:] == [f"arq{i} 1" for i in range(1, 51)]
    indice = " ".join(paginas[:n_indice]).replace(" ", "")
    for i, nome in enumerate(nomes, 1):
        limpo = nome.strip().replace(" ", "")
        assert f"{limpo[:40]}" in indice, nome
    # o número de cada entrada é a página em que o arquivo começa: logo depois do nome, mesmo quebrado em várias linhas
    for p in paginas[:n_indice]:
        assert p.startswith("Índice"), p[:60]
    numeros = [int(x.text) for x in _numeros_do_indice(dados, n_indice)]
    assert numeros == list(range(n_indice + 1, n_indice + 51))
    assert [p for _, p in _marcadores(dados)][1:] == [n - 1 for n in numeros]


def _numeros_do_indice(dados: bytes, n_indice: int) -> list[SimpleNamespace]:
    """Os textos da coluna de páginas, na ordem: ficam encostados à direita."""
    achados: list[SimpleNamespace] = []
    for p in _ler(dados).pages[:n_indice]:
        p.extract_text(visitor_text=lambda t, cm, tm, *_: achados.append(SimpleNamespace(text=t.strip()))
                       if t.strip().isdigit() and tm[4] > 480 else None)
    return achados


def test_paginas_indice_troca_o_que_a_fonte_nao_escreve(contas, executor):
    ana = contas["ana"]
    t = _unir(ana, executor, [("Contrato Ștefan 中.pdf", _pdf(1, "a")), ("Anexo (1) final.pdf", _pdf(1, "b"))], pagina_indice=True)
    (_, dados), = _saidas(ana, t)
    indice = _textos(dados)[0]
    assert "Contrato Stefan ?" in indice and "Anexo (1)" in indice and "中" not in indice, indice
    assert any("?" in x for x in t["resultado"]["conferencia"]["observacoes"])


# ---------------------------------------------------------------- 3. reorganizar
@pytest.mark.parametrize("modo, n, ordem", [("DUPLEX_SORT", 6, [1, 6, 2, 5, 3, 4]), ("ODD_EVEN_MERGE", 6, [1, 4, 2, 5, 3, 6]),
                                            ("REMOVE_FIRST_AND_LAST", 5, [2, 3, 4])])
def test_paginas_reorganizar_modos_novos(modo, n, ordem, contas, executor):
    t = _operar(contas["ana"], executor, "reorganizar_paginas", _pdf(n), modo=modo)
    (_, dados), = _saidas(contas["ana"], t)
    assert _textos(dados) == [f"Folha {i}" for i in ordem]
    assert not t["resultado"]["conferencia"].get("avisos")


@pytest.mark.parametrize("modo, ordem", [("DUPLEX_SORT", [1, 5, 2, 4, 3]), ("ODD_EVEN_MERGE", [1, 4, 2, 5, 3])])
def test_paginas_reorganizar_frente_e_verso_avisa_total_impar(modo, ordem, contas, executor):
    t = _operar(contas["ana"], executor, "reorganizar_paginas", _pdf(5), modo=modo)
    (_, dados), = _saidas(contas["ana"], t)
    assert _textos(dados) == [f"Folha {i}" for i in ordem]
    assert any("ímpar" in a for a in t["resultado"]["conferencia"]["avisos"])


def test_paginas_reorganizar_recusa_tirar_as_duas_de_um_pdf_de_duas(contas, executor):
    t = _operar(contas["ana"], executor, "reorganizar_paginas", _pdf(2), modo="REMOVE_FIRST_AND_LAST")
    assert t["estado"] == "falhou" and "não sobraria" in t["erro"]["mensagem"], t["erro"]


@pytest.mark.parametrize("params, copias", [({"copias": 3}, 3), ({}, 2), ({"paginas": "4"}, 4), ({"paginas": "1"}, 1), ({"paginas": "all"}, 2),
                                            ({"paginas": "4", "copias": 2}, 2)])
def test_paginas_reorganizar_copias_inclusive_no_pedido_antigo(params, copias, contas, executor):
    t = _operar(contas["ana"], executor, "reorganizar_paginas", _pdf(2), modo="DUPLICATE", **params)
    (_, dados), = _saidas(contas["ana"], t)
    assert _textos(dados) == [f"Folha {i}" for i in (1, 2) for _ in range(copias)]


def test_paginas_reorganizar_copias_demais_diz_o_motivo(contas, executor):
    t = _operar(contas["ana"], executor, "reorganizar_paginas", _pdf(3), modo="DUPLICATE", paginas="500")
    assert t["estado"] == "falhou" and "cópias" in t["erro"]["mensagem"], t["erro"]


def test_paginas_reorganizar_validacao_repetida_nao_muda_o_pedido_e_o_campo_so_vale_no_modo_dele():
    op = OPS["reorganizar_paginas"]
    for pedido in ({"modo": "DUPLICATE", "paginas": "7"}, {"modo": "DUPLICATE", "copias": 7}, {"paginas": "3,1,2"}, {"modo": "DUPLEX_SORT", "paginas": "x"}):
        um = validar_parametros(op, pedido)
        assert validar_parametros(op, um) == um, pedido
    assert "paginas" not in validar_parametros(op, {"modo": "REVERSE_ORDER"})
    assert catalogo.campos_nucleo(op, validar_parametros(op, {"modo": "DUPLICATE", "copias": 7})).count(("pageNumbers", "7")) == 1
    assert ("pageNumbers", "3,1,2") in catalogo.campos_nucleo(op, validar_parametros(op, {"paginas": "3,1,2"}))
    for v in (1, 101):
        with pytest.raises(ParametroInvalido):
            validar_parametros(op, {"modo": "DUPLICATE", "copias": v})


def test_paginas_reorganizar_salvo_em_automacao_antes_de_haver_copias(contas, executor):
    ana = contas["ana"]
    a = ana.post("/api/v1/automacoes", json={"nome": "Triplicar", "passos": [
        {"operacao": "reorganizar_paginas", "parametros": {"modo": "DUPLICATE", "paginas": "3"}}]}).json()
    vid = ana.enviar("Copiar.pdf", _pdf(2)).json()["versao_atual"]["id"]
    _, t = ana.operar("executar_automacao", [vid], executor, automacao=a["id"])
    (_, dados), = _saidas(ana, t)
    assert _textos(dados) == [f"Folha {i}" for i in (1, 2) for _ in range(3)]


def test_paginas_copias_de_automacao_antiga_aparecem_no_editor(contas, executor):
    """O editor mostrava 2 no lugar do número gravado, e salvar qualquer mudança trocava um pelo outro."""
    ana = contas["ana"]
    a = ana.post("/api/v1/automacoes", json={"nome": "Cinco", "passos": [
        {"operacao": "reorganizar_paginas", "parametros": {"modo": "DUPLICATE", "paginas": "5"}}]}).json()
    lida = next(x for x in ana.get("/api/v1/automacoes").json()["automacoes"] if x["id"] == a["id"])
    parametros = lida["passos"][0]["parametros"]
    assert parametros["copias"] == 5 and "paginas" not in parametros, parametros
    r = ana.patch(f"/api/v1/automacoes/{a['id']}", json={"passos": [{"operacao": "reorganizar_paginas", "parametros": parametros}]})
    assert r.status_code == 200 and r.json()["passos"][0]["parametros"]["copias"] == 5, r.text


# ---------------------------------------------------------------- 4. páginas em branco
def _com_brancas() -> bytes:
    desenho = P()
    desenho.retangulos_depois.append((100, 500, 200, 200, 0.0))   # o núcleo considera em branco: não tem texto nem imagem
    return sinteticos.montar_pdf([P().texto(72, 760, "Conteúdo A", 24), P(), P().texto(72, 760, "Conteúdo B", 24), desenho,
                                  P().texto(72, 760, "Conteúdo C", 24)], "Misto")


def test_paginas_em_branco_o_resumo_diz_quais_sairam(contas, executor):
    ana = contas["ana"]
    t = _operar(ana, executor, "remover_em_branco", _com_brancas())
    (_, dados), = _saidas(ana, t)
    assert _textos(dados) == ["Conteúdo A", "Conteúdo B", "Conteúdo C"]
    conf = t["resultado"]["conferencia"]
    assert conf["resumo"] == "Saíram 2 páginas sem texto nem imagem: 2 e 4."
    assert len(conf["avisos"]) == 1 and "página 4 tem desenho" in conf["avisos"][0], conf


def test_paginas_em_branco_anotacao_e_avisada_e_fundo_branco_nao(contas, executor):
    ana = contas["ana"]
    fundo = P()
    fundo.retangulos_depois.append((0, 0, 595, 842, 1.0))
    w = PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf([P().texto(72, 760, "Conteúdo", 24), fundo, P(), P()], "Misto")))
    n = NameObject
    caixa = lambda *v: ArrayObject(map(FloatObject, v))
    w.add_annotation(2, DictionaryObject({n("/Type"): n("/Annot"), n("/Subtype"): n("/FreeText"), n("/Rect"): caixa(100, 100, 300, 140),
                                          n("/Contents"): TextStringObject("Assinado por Fulano"), n("/DA"): TextStringObject("/Helv 12 Tf 0 g")}))
    w.add_annotation(3, DictionaryObject({n("/Type"): n("/Annot"), n("/Subtype"): n("/Link"), n("/Rect"): caixa(1, 1, 9, 9)}))
    b = io.BytesIO()
    w.write(b)
    conf = _operar(ana, executor, "remover_em_branco", b.getvalue())["resultado"]["conferencia"]
    assert "2, 3 e 4" in conf["resumo"] and len(conf["avisos"]) == 1 and "página 3 tem desenho ou anotação" in conf["avisos"][0], conf


def _com_heranca(*textos: str) -> bytes:
    """Medida, giro e fonte no grupo de páginas, e não em cada uma: forma válida e comum."""
    w = PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf([P().texto(72, 400, x, 24) if x else P() for x in textos], "Herdado")))
    n, grupo = NameObject, w.root_object["/Pages"].get_object()
    recursos = w.pages[0].raw_get("/Resources")
    for p in w.pages:
        for chave in ("/MediaBox", "/CropBox", "/Rotate", "/Resources"):
            p.pop(chave, None)
    grupo[n("/MediaBox")] = ArrayObject(map(NumberObject, (0, 0, 300, 500)))
    grupo[n("/Rotate")], grupo[n("/Resources")] = NumberObject(90), recursos
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_paginas_em_branco_num_pdf_que_guarda_a_medida_no_grupo(contas, executor):
    """O núcleo muda a página de arquivo sem levar o que ela herdava: o resultado saía sem tamanho e sem giro, e o resumo derrubava o trabalho."""
    ana, dados = contas["ana"], _com_heranca("Um", "", "Dois")
    assert dados.count(b"/MediaBox") == 1
    t = _operar(ana, executor, "remover_em_branco", dados)
    (_, saida), = _saidas(ana, t)
    assert _textos(saida) == ["Um", "Dois"] and _tamanhos(saida) == [(300, 500)] * 2 and [p.rotation for p in _ler(saida).pages] == [90, 90]
    assert t["resultado"]["conferencia"]["resumo"] == "Saiu 1 página em branco: 2."


def test_paginas_separar_por_folha_de_qr_leva_a_medida_do_grupo(contas, executor):
    from autospdf import divisao
    ana, w = contas["ana"], PdfWriter(clone_from=io.BytesIO(_com_heranca("Um", "Dois")))
    for p in w.pages:   # o pypdf copia para cada página o que ela herda
        for chave in ("/MediaBox", "/Rotate", "/Resources"):
            p.pop(chave, None)
    folha = w.insert_page(_ler(divisao.folha_separadora()).pages[0], 1)
    folha[NameObject("/Rotate")] = NumberObject(0)
    b = io.BytesIO()
    w.write(b)
    partes = _saidas(ana, _operar(ana, executor, "dividir_qr", b.getvalue()))
    assert [_textos(d) for _, d in partes] == [["Um"], ["Dois"]]
    assert all(_tamanhos(d) == [(300, 500)] and _ler(d).pages[0].rotation == 90 for _, d in partes)


def test_paginas_ocr_manda_ao_nucleo_a_medida_de_cada_pagina(contas, executor, monkeypatch):
    """Sem o OCRmyPDF, o núcleo grava cada página num arquivo só dela, e a medida herdada do grupo se perdia."""
    from autospdf.adaptadores.stirling import Resposta
    enviados, original = [], executor.stirling.chamar

    def chamar(endpoint, arquivos, *a, **k):
        if "ocr-pdf" not in endpoint:
            return original(endpoint, arquivos, *a, **k)
        enviados.append(arquivos[0][1])
        return Resposta(arquivos[0][1], "application/pdf", 1)

    monkeypatch.setattr(executor.stirling, "chamar", chamar)
    dados = _com_heranca("Um", "Dois")
    _operar(contas["ana"], executor, "ocr", dados)
    for crua in _ler(enviados[0]).trailer["/Root"]["/Pages"]["/Kids"]:
        assert {"/MediaBox", "/Rotate", "/Resources"} <= set(crua.get_object()) and dados.count(b"/MediaBox") == 1


def test_paginas_em_branco_guardadas_em_arquivo_a_parte(contas, executor):
    ana = contas["ana"]
    d = ana.enviar("Autos.pdf", _com_brancas()).json()
    r, t = ana.operar("remover_em_branco", [d["versao_atual"]["id"]], executor, guardar_removidas=True)
    assert r.status_code == 202, r.text
    saidas = _saidas(ana, t)
    primeira, segunda = t["resultado"]["saidas"]
    assert primeira["documento_id"] == d["id"] and primeira["numero"] == 2          # o que ficou: versão nova do mesmo arquivo
    assert segunda["documento_id"] != d["id"] and saidas[1][0] == "Autos (páginas retiradas).pdf"
    assert _textos(saidas[0][1]) == ["Conteúdo A", "Conteúdo B", "Conteúdo C"]
    assert _textos(saidas[1][1]) == ["", ""] and b"re f" in _ler(saidas[1][1]).pages[1].get_contents().get_data()


def test_paginas_em_branco_distingue_paginas_de_imagem(contas, executor):
    ana = contas["ana"]

    def imagem(cor):
        p = P()
        p.imagens.append((0, 0, 595, 842, cor))
        return p

    dados = sinteticos.montar_pdf([imagem((0, 0, 0)), imagem((255, 255, 255)), imagem((10, 10, 10)), imagem((255, 255, 255))], "Digitalizado")
    t = _operar(ana, executor, "remover_em_branco", dados)
    (_, saida), = _saidas(ana, t)
    conf = t["resultado"]["conferencia"]
    assert len(_ler(saida).pages) == 2 and conf["resumo"] == "Saíram 2 páginas em branco: 2 e 4." and not conf.get("avisos")


def test_paginas_em_branco_nenhuma_e_todas(contas, executor):
    ana = contas["ana"]
    t = _operar(ana, executor, "remover_em_branco", _pdf(2), guardar_removidas=True)
    assert len(_saidas(ana, t)) == 1 and t["resultado"]["conferencia"]["resumo"] == "Nenhuma página em branco foi encontrada."
    t = _operar(ana, executor, "remover_em_branco", sinteticos.montar_pdf([P(), P()], "Vazio"), guardar_removidas=True)
    assert len(_saidas(ana, t)) == 1
    assert any("Todas as páginas" in a for a in t["resultado"]["conferencia"]["avisos"])


def test_paginas_em_branco_guardar_so_no_ultimo_passo_da_automacao(contas, executor):
    ana = contas["ana"]
    passo = {"operacao": "remover_em_branco", "parametros": {"guardar_removidas": True}}
    r = ana.post("/api/v1/automacoes", json={"nome": "Errada", "passos": [passo, {"operacao": "girar", "parametros": {}}]})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "passo_fora_de_ordem", r.text
    a = ana.post("/api/v1/automacoes", json={"nome": "Limpar", "passos": [passo]}).json()
    d = ana.enviar("Autos.pdf", _com_brancas()).json()
    _, t = ana.operar("executar_automacao", [d["versao_atual"]["id"]], executor, automacao=a["id"])
    assert [n for n, _ in _saidas(ana, t)] == ["Autos.pdf", "Autos (Limpar) (páginas retiradas).pdf"]
    assert t["resultado"]["saidas"][0]["documento_id"] == d["id"]


# ---------------------------------------------------------------- 5. dividir em seções
def _larguras(dados: bytes) -> list[int]:
    return [round(float(p.mediabox.width)) for p in _ler(dados).pages]


@pytest.mark.parametrize("aplicar_em, extra, larguras", [
    ("SPLIT_ALL", {}, [298] * 8),
    ("SPLIT_ALL_EXCEPT_FIRST", {}, [595] + [298] * 6),
    ("SPLIT_ALL_EXCEPT_LAST", {}, [298] * 6 + [595]),
    ("SPLIT_ALL_EXCEPT_FIRST_AND_LAST", {}, [595] + [298] * 4 + [595]),
    ("CUSTOM", {"paginas": "2,4-"}, [595, 298, 298, 595, 298, 298]),
    ("CUSTOM", {"paginas": "pares"}, [595, 298, 298, 595, 298, 298]),
])
def test_paginas_secoes_so_nas_paginas_escolhidas(aplicar_em, extra, larguras, contas, executor):
    ana = contas["ana"]
    t = _operar(ana, executor, "dividir_secoes", _pdf(4), aplicar_em=aplicar_em, colunas=2, **extra)
    (_, dados), = _saidas(ana, t)
    assert _larguras(dados) == larguras


def test_paginas_secoes_separadas_contam_as_inteiras(contas, executor, monkeypatch):
    ana = contas["ana"]
    t = _operar(ana, executor, "dividir_secoes", _pdf(3), aplicar_em="SPLIT_ALL_EXCEPT_FIRST", colunas=2, separar=True)
    assert [_larguras(d) for _, d in _saidas(ana, t)] == [[595], [298], [298], [298], [298]]
    assert t["resultado"]["conferencia"]["resumo"] == "2 páginas foram divididas e 1 ficou inteira."
    monkeypatch.setattr(blocos, "PAGINAS", 2)   # o resultado passa do bloco: a opção de eliminar vale nos blocos todos
    t = _operar(ana, executor, "dividir_secoes", _pdf(5), aplicar_em="CUSTOM", paginas="5", colunas=2, eliminar_fora=True)
    (_, dados), = _saidas(ana, t)
    assert len(_ler(dados).pages) == 6 and not any(_textos(dados))


def test_paginas_secoes_recusas(contas, executor):
    ana = contas["ana"]
    _recusa(ana, "dividir_secoes", {"aplicar_em": "CUSTOM"}, "Informe")
    t = _operar(ana, executor, "dividir_secoes", _pdf(2), aplicar_em="SPLIT_ALL_EXCEPT_FIRST_AND_LAST", colunas=2)
    assert t["estado"] == "falhou" and "Nenhuma página seria dividida" in t["erro"]["mensagem"], t["erro"]
    t = _operar(ana, executor, "dividir_secoes", _pdf(2), aplicar_em="CUSTOM", paginas="7", colunas=2)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pagina_inexistente", t["erro"]


# ---------------------------------------------------------------- 6. várias páginas por folha
def test_paginas_grade_livre_e_margem_da_folha(contas, executor):
    ana = contas["ana"]
    t = _operar(ana, executor, "varias_por_folha", _pdf(7), por_folha="personalizado", linhas=3, colunas=1)
    (_, dados), = _saidas(ana, t)
    assert _textos(dados) == ["Folha 1 Folha 2 Folha 3", "Folha 4 Folha 5 Folha 6", "Folha 7"] and _tamanhos(dados)[0] == (595, 842)
    t = _operar(ana, executor, "varias_por_folha", _pdf(2), por_folha="personalizado", linhas=1, colunas=2)
    assert _tamanhos(_saidas(ana, t)[0][1])[0] == (842, 595)   # mais colunas que linhas: folha deitada
    esquerda = []
    for extra in ({}, {"margem_folha": 30}):
        t = _operar(ana, executor, "varias_por_folha", _pdf(2), **extra)
        _saidas(ana, t)
        png = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/paginas/1/miniatura?largura=800").content
        esquerda.append(caixa_escura(png)[0])
    assert esquerda[1] > esquerda[0] + 20, esquerda   # 30 mm de margem empurram o conteúdo para dentro


def test_paginas_grade_pedido_antigo_e_recusas(contas):
    ana, op = contas["ana"], OPS["varias_por_folha"]
    campos = catalogo.campos_nucleo(op, validar_parametros(op, {"por_folha": "4"}))
    assert ("pagesPerSheet", "4") in campos and not any(c in ("rows", "cols", "topMargin") for c, _ in campos)
    for params, trecho in (({"por_folha": "personalizado", "linhas": 11}, "Linhas"), ({"margem_folha": 31}, "Margem da folha"),
                           ({"por_folha": "personalizado", "linhas": 10, "colunas": 10, "espaco": 72}, "Sobra pouco")):
        _recusa(ana, "varias_por_folha", params, trecho)


# ---------------------------------------------------------------- 7. livreto de um lado só
@pytest.mark.parametrize("impressora, folhas, sufixo", [("FIRST", ["p8 p1", "p6 p3"], "frentes"), ("SECOND", ["p2 p7", "p4 p5"], "versos")])
def test_paginas_livreto_um_lado_de_cada_vez(impressora, folhas, sufixo, contas, executor):
    ana = contas["ana"]
    d = ana.enviar("Estatuto.pdf", sinteticos.montar_pdf([P().texto(72, 700, f"p{i}", 24) for i in range(1, 9)], "Oito")).json()
    r, t = ana.operar("livreto", [d["versao_atual"]["id"]], executor, impressora=impressora, destino="nova_versao")
    assert r.status_code == 202, r.text
    (nome, dados), = _saidas(ana, t)
    assert _textos(dados) == folhas and nome == f"Estatuto (livreto, {sufixo}).pdf"
    assert t["resultado"]["saidas"][0]["documento_id"] != d["id"]   # o original continua à mão para o outro lado
    assert sufixo in t["resultado"]["conferencia"]["resumo"]


def test_paginas_livreto_frente_e_verso_continua_o_padrao_e_um_lado_nao_entra_em_automacao(contas):
    op = OPS["livreto"]
    params = validar_parametros(op, {})
    assert ("duplexPass", "BOTH") in catalogo.campos_nucleo(op, params) and params["destino"] == "nova_versao"
    assert "girar_versos" not in validar_parametros(op, {"impressora": "FIRST", "girar_versos": True})
    with pytest.raises(automacoes.ErroAutomacao, match="um lado de cada vez"):
        automacoes.validar_passos([{"operacao": "livreto", "parametros": {"impressora": "FIRST"}}])
    assert automacoes.validar_passos([{"operacao": "livreto", "parametros": {}}])


@pytest.mark.parametrize("girar, giros", [(False, [0, 0, 0, 0]), (True, [0, 180, 0, 180])])
def test_paginas_livreto_para_a_impressora_que_vira_pela_borda_longa(girar, giros, contas, executor):
    """Folha deitada. Virada pela borda curta, a metade esquerda do verso cai atrás da direita da frente (p2 atrás de p1), com o alto
    no alto. Virada pela longa, cai atrás da esquerda e de cabeça para baixo: girar o verso inteiro acerta as duas coisas. Trocar só
    as metades, como faz a opção do núcleo, não serve em nenhum dos casos."""
    ana = contas["ana"]
    d = ana.enviar("Estatuto.pdf", sinteticos.montar_pdf([P().texto(72, 700, f"p{i}", 24) for i in range(1, 9)], "Oito")).json()
    r, t = ana.operar("livreto", [d["versao_atual"]["id"]], executor, girar_versos=girar)
    assert r.status_code == 202, r.text
    (_, dados), = _saidas(ana, t)
    assert _textos(dados) == ["p8 p1", "p2 p7", "p6 p3", "p4 p5"]
    assert [int(p.get("/Rotate", 0)) % 360 for p in _ler(dados).pages] == giros


def test_paginas_livreto_pedido_antigo_com_a_opcao_da_borda_curta_continua_valendo():
    op = OPS["livreto"]
    params = validar_parametros(op, {"virar_borda_curta": True})
    assert "flipOnShortEdge" not in dict(catalogo.campos_nucleo(op, params)) and params["girar_versos"] is False
    assert "virar_borda_curta" not in params and validar_parametros(op, params) == params
    passos = automacoes.validar_passos([{"operacao": "livreto", "parametros": {"virar_borda_curta": True}}])
    assert "virar_borda_curta" not in passos[0]["parametros"]


# ---------------------------------------------------------------- 8. recortar por medidas
MM = 72 / 25.4


def test_paginas_recortar_por_medidas_vale_para_o_que_se_ve(contas, executor):
    ana = contas["ana"]
    dados = _girar(_pdf(2), 2, 90)   # a página 2 aparece deitada: 842 x 595
    t = _operar(ana, executor, "recortar", dados, como="medidas", cortar_cima=50, cortar_esquerda=10)
    (_, saida), = _saidas(ana, t)
    leitor = _ler(saida)
    primeira, segunda = (p.cropbox for p in leitor.pages)
    assert [round(float(v)) for v in (primeira.left, primeira.bottom, primeira.right, primeira.top)] == [round(10 * MM), 0, 595, round(842 - 50 * MM)]
    # girada 90 graus: o "em cima" que a pessoa vê é o lado esquerdo da página sem girar, e a "esquerda" é o de baixo
    assert [round(float(v)) for v in (segunda.left, segunda.bottom, segunda.right, segunda.top)] == [round(50 * MM), round(10 * MM), 595, 842]


def test_paginas_recortar_por_medidas_recusas(contas, executor):
    ana = contas["ana"]
    _recusa(ana, "recortar", {"como": "medidas"}, "ao menos um dos lados")
    _recusa(ana, "recortar", {}, "Área a manter")
    t = _operar(ana, executor, "recortar", _pdf(2), como="medidas", cortar_cima=150, cortar_baixo=150)
    assert t["estado"] == "falhou" and "página 1" in t["erro"]["mensagem"], t["erro"]


def test_paginas_recortar_em_automacao_so_por_medidas(contas, executor):
    ana = contas["ana"]
    area = [{"pagina": 1, "x": 0, "y": 0, "largura": 1, "altura": 0.5}]
    r = ana.post("/api/v1/automacoes", json={"nome": "R", "passos": [{"operacao": "recortar", "parametros": {"area": area}}]})
    assert r.status_code == 422 and "por medidas" in r.json()["erro"]["mensagem"], r.text
    a = ana.post("/api/v1/automacoes", json={"nome": "Tirar rodapé", "passos": [
        {"operacao": "recortar", "parametros": {"como": "medidas", "cortar_baixo": 30}}]})
    assert a.status_code == 201, a.text
    vid = ana.enviar("Rodapé.pdf", _pdf(2)).json()["versao_atual"]["id"]
    _, t = ana.operar("executar_automacao", [vid], executor, automacao=a.json()["id"])
    (_, dados), = _saidas(ana, t)
    assert _tamanhos(dados) == [(595, round(842 - 30 * MM))] * 2
    # em lote, o recorte desenhado continua de fora, como antes
    r = ana.post("/api/v1/lotes", json={"operacao": "recortar", "entradas": [vid], "parametros": {"area": area}})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "operacao_sem_lote", r.text


def test_paginas_tela_do_recorte_mostra_so_o_campo_do_modo():
    params = OPS["recortar"].esquema()["parametros"]
    executar("""
      await import(new URL("ferramentas.js", web));
      const { app } = base, parametros = JSON.parse(process.argv[2]), form = new No("form"), campos = [];
      for (const p of parametros) form.append(app.campoParametro(p, { id: "x" }, campos));
      app.ligarDependentes(parametros, campos, form);
      const vistos = () => campos.filter((l) => !l.oculto).map((l) => l.nome).join(" ");
      assert.ok(vistos().startsWith("como area paginas"), vistos());
      campos[0].foco.value = "medidas"; form.disparar("change");
      assert.ok(vistos().startsWith("como cortar_cima cortar_baixo cortar_esquerda cortar_direita paginas"), vistos());""", params)


def test_paginas_tela_da_automacao_oferece_o_recorte_por_medidas():
    ops = [OPS["recortar"].esquema(), OPS["livreto"].esquema()]
    executar("""
      await import(new URL("ferramentas.js", web));
      await import(new URL("automacoes.js", web));
      const { app } = base, [recortar, livreto] = JSON.parse(process.argv[2]);
      assert.ok(app.passoSuportado(recortar));
      assert.deepEqual(app.parametrosDoPasso(recortar).map((p) => p.nome),
        ["cortar_cima", "cortar_baixo", "cortar_esquerda", "cortar_direita", "paginas", "eliminar_fora"]);
      assert.ok(app.parametrosDoPasso(recortar).every((p) => !p.so_com));
      const nomes = app.parametrosDoPasso(livreto).map((p) => p.nome);
      assert.ok(!nomes.includes("impressora") && nomes.includes("girar_versos"), nomes.join(" "));""", ops)


def test_paginas_tela_do_recorte_por_medidas_nao_marca_area_na_pagina():
    executar("""
      await import(new URL("ferramentas.js", web));
      const { app, estado } = base;
      estado.operacoes = [JSON.parse(process.argv[2])];
      estado.ferramenta = "recortar";
      const painel = new No("aside");
      corpo.append(painel);
      app.painelFerramentas(painel);
      await esperar();
      assert.ok(app.modoDesenho(), "desenhando na página se marca a área");
      const seletor = painel.todos("select")[0];
      seletor.value = "medidas";
      await painel.querySelector("#form-ferramenta").disparar("change");
      assert.equal(app.modoDesenho(), null);""", OPS["recortar"].esquema())


def test_recortar_por_medidas_respeita_a_unidade_da_pagina(contas, executor):
    w = PdfWriter()
    w.add_blank_page(595, 842)[NameObject("/UserUnit")] = NumberObject(2)
    b = io.BytesIO()
    w.write(b)
    ana = contas["ana"]
    vid = ana.enviar("Planta.pdf", b.getvalue()).json()["versao_atual"]["id"]
    _, t = ana.operar("recortar", [vid], executor, como="medidas", cortar_cima=20, cortar_esquerda=10)
    assert t["estado"] == "concluido", t
    pdf = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    corte = [float(v) for v in PdfReader(io.BytesIO(pdf)).pages[0].cropbox]
    mm = 72 / 25.4 / 2   # nesta página cada unidade vale 2 pontos
    assert (corte[0], 842 - corte[3]) == pytest.approx((10 * mm, 20 * mm), abs=0.1)
