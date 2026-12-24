"""“Organizar páginas” guarda os marcadores, na posição nova das páginas, e os anexos. Só PDFs sintéticos."""

from __future__ import annotations

import io

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, DictionaryObject, FloatObject, IndirectObject, NameObject, NullObject, NumberObject, StreamObject,
                           TextStringObject, TreeObject)

from autospdf import ferramentas_pdf, sinteticos

N, D, A, T = NameObject, DictionaryObject, ArrayObject, TextStringObject


def _escritor(paginas: int = 5) -> PdfWriter:
    folhas = [sinteticos.Pagina().texto(72, 760, f"Folha {i}", 24) for i in range(1, paginas + 1)]
    return PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf(folhas, "Autos sintéticos")))


def _gravar(w: PdfWriter) -> bytes:
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _autos() -> PdfWriter:
    """Petição (1) > Pedidos (2); Anexos (3) > Contrato (4) > Assinaturas (5)."""
    w = _escritor()
    peticao = w.add_outline_item(title="Petição", page_number=0)
    w.add_outline_item(title="Pedidos", page_number=1, parent=peticao)
    anexos = w.add_outline_item(title="Anexos", page_number=2)
    contrato = w.add_outline_item(title="Contrato", page_number=3, parent=anexos)
    w.add_outline_item(title="Assinaturas", page_number=4, parent=contrato)
    return w


def _plano(*paginas: int | tuple[int, int]) -> list[dict]:
    return [{"pagina": p[0], "rotacao": p[1]} if isinstance(p, tuple) else {"pagina": p, "rotacao": 0} for p in paginas]


def _organizar(w: PdfWriter, *paginas: int | tuple[int, int]) -> bytes:
    return ferramentas_pdf.organizar(_gravar(w), _plano(*paginas))


def _arvore(dados: bytes) -> list:
    """[(título, página, [filhos])], pelo leitor que alimenta a tela."""
    def ramo(lista: list[dict]) -> list:
        return [(m["titulo"], m["pagina"], ramo(m["filhos"])) for m in lista]
    return ramo(ferramentas_pdf.marcadores(dados))


def _folhas(dados: bytes) -> list[str]:
    return [p.extract_text().strip() for p in PdfReader(io.BytesIO(dados)).pages]


def _textos_no_arquivo(dados: bytes) -> set[str]:
    """Folhas cujo conteúdo está em algum objeto do arquivo, mesmo fora da lista de páginas."""
    r = PdfReader(io.BytesIO(dados))
    objetos = [r.get_object(IndirectObject(n, 0, r)) for n in range(1, r.trailer["/Size"])]
    conteudo = b"\n".join(o.get_data() for o in objetos if isinstance(o, StreamObject))
    return {f"Folha {i}" for i in range(1, 10) if b"(Folha %d)" % i in conteudo}


# ---------------------------------------------------------------------------- marcadores
def test_marcadores_aninhados_apontam_para_a_posicao_nova():
    dados = _organizar(_autos(), 5, 3, 4, 1, 2)
    assert _folhas(dados) == ["Folha 5", "Folha 3", "Folha 4", "Folha 1", "Folha 2"]
    assert _arvore(dados) == [("Petição", 4, [("Pedidos", 5, [])]), ("Anexos", 2, [("Contrato", 3, [("Assinaturas", 1, [])])])]


def test_marcador_de_pagina_excluida_sai_e_a_pagina_nao_fica_no_arquivo():
    dados = _organizar(_autos(), 1, 3, 4)
    assert _arvore(dados) == [("Petição", 1, []), ("Anexos", 2, [("Contrato", 3, [])])]
    assert _textos_no_arquivo(dados) == {"Folha 1", "Folha 3", "Folha 4"}


def test_titulo_de_pagina_excluida_leva_ao_primeiro_filho_que_ficou():
    """Sem a folha de rosto dos anexos, o título continua agrupando os que ficaram. O editor de marcadores recusa item sem página."""
    assert _arvore(_organizar(_autos(), 1, 2, 5)) == [("Petição", 1, [("Pedidos", 2, [])]), ("Anexos", 3, [("Contrato", 3, [("Assinaturas", 3, [])])])]


def test_pagina_repetida_e_girada_o_marcador_leva_a_primeira_copia():
    dados = _organizar(_autos(), 2, (1, 90), 1, (2, 270))
    assert _folhas(dados) == ["Folha 2", "Folha 1", "Folha 1", "Folha 2"]
    assert [int(p.get("/Rotate", 0)) for p in PdfReader(io.BytesIO(dados)).pages] == [0, 90, 0, 270]
    assert _arvore(dados) == [("Petição", 2, [("Pedidos", 1, [])])]


def test_marcador_guarda_o_ponto_da_pagina_a_aparencia_e_se_esta_fechado():
    w = _escritor()
    pagina = w.pages[3].indirect_reference
    pai = w.add_outline_item_dict(TreeObject(D({N("/Title"): T("Contrato"), N("/Dest"): A([pagina, N("/XYZ"), NumberObject(72), NumberObject(500), NumberObject(2)]),
                                                N("/C"): A([FloatObject(1), FloatObject(0), FloatObject(0)]), N("/F"): NumberObject(2)})), is_open=False)
    w.add_outline_item(title="Cláusula", page_number=4, parent=pai)
    leitor = PdfReader(io.BytesIO(_organizar(w, 4, 5)))
    item = leitor.outline[0]
    assert item.dest_array[1:] == ["/XYZ", 72, 500, 2] and leitor.get_destination_page_number(item) == 0
    assert item["/C"] == [1, 0, 0] and item["/F"] == 2 and item["/Count"] == -1


def _por_nome(w: PdfWriter) -> D:
    w.add_named_destination(title="contrato", page_number=3)
    return D({N("/A"): D({N("/S"): N("/GoTo"), N("/D"): T("contrato")})})


@pytest.mark.parametrize("alvo", [_por_nome, lambda w: D({N("/Dest"): A([NumberObject(3), N("/Fit")])})], ids=["pelo nome", "pelo número da página"])
def test_marcador_que_indica_a_pagina_de_outro_jeito(alvo):
    w = _escritor()
    w.add_outline_item_dict(TreeObject(D({N("/Title"): T("Contrato"), **alvo(w)})))
    assert _arvore(_organizar(w, 5, 4)) == [("Contrato", 2, [])]
    assert _arvore(_organizar(w, 5, 1)) == []


def test_marcador_que_nunca_apontou_para_uma_pagina_continua():
    w = _escritor()
    depois = D({N("/S"): N("/GoTo"), N("/D"): A([w.pages[2].indirect_reference, N("/Fit")])})   # uma segunda ação, que leva a uma página excluída
    site = D({N("/S"): N("/URI"), N("/URI"): T("https://exemplo.invalid/"), N("/Next"): depois})
    w.add_outline_item_dict(TreeObject(D({N("/Title"): T("Consulta"), N("/A"): site})))
    w.add_outline_item_dict(TreeObject(D({N("/Title"): T("Só um título")})))
    dados = _organizar(w, 2)
    assert _arvore(dados) == [("Consulta", None, []), ("Só um título", None, [])]
    assert PdfReader(io.BytesIO(dados)).outline[0].node["/A"]["/URI"] == "https://exemplo.invalid/"
    assert _textos_no_arquivo(dados) == {"Folha 2"}


def _niveis_demais(w: PdfWriter) -> None:
    item = None
    for i in range(150):   # o leitor aceita 100
        item = w.add_outline_item(title=f"Nível {i}", page_number=0, parent=item)


def _primeiro_marcador(w: PdfWriter, **chaves) -> None:
    w.add_outline_item(title="Petição", page_number=0)
    item = w.root_object["/Outlines"]["/First"]
    item.pop("/A")
    item.update({N("/" + k): v for k, v in chaves.items()})


ILEGIVEIS = {"níveis demais": _niveis_demais, "ação nula": lambda w: _primeiro_marcador(w, A=NullObject()),
             "página que é um texto": lambda w: _primeiro_marcador(w, Dest=A([T("x"), N("/Fit")]))}


@pytest.mark.parametrize("estragar", ILEGIVEIS.values(), ids=ILEGIVEIS)
def test_marcadores_ilegiveis_nao_somem_calados_e_a_mensagem_diz_a_saida(estragar):
    w = _escritor()
    estragar(w)
    with pytest.raises(ferramentas_pdf.ErroPdf, match="ler os marcadores.*“Editar marcadores”"):
        _organizar(w, 2, 1)


def test_a_saida_da_mensagem_funciona_pela_plataforma(contas, executor):
    """O PDF que “Organizar páginas” recusa passa, depois de trocar os marcadores em “Editar marcadores”."""
    ana, w = contas["ana"], _escritor()
    _niveis_demais(w)
    vid = ana.enviar("Marcadores ilegíveis.pdf", _gravar(w)).json()["versao_atual"]["id"]
    _, t = ana.operar("organizar_paginas", [vid], executor, plano=_plano(2, 1))
    assert t["estado"] == "falhou" and "“Editar marcadores”" in t["erro"]["mensagem"]
    _, t = ana.operar("editar_marcadores", [vid], executor, marcadores=[{"titulo": "Petição", "pagina": 1}])
    assert t["estado"] == "concluido", t
    _, t = ana.operar("organizar_paginas", [t["resultado"]["saidas"][0]["versao_id"]], executor, plano=_plano(2, 1))
    assert t["estado"] == "concluido", t
    lidos = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/marcadores").json()["marcadores"]
    assert lidos == [{"titulo": "Petição", "pagina": 2, "filhos": []}]


@pytest.mark.parametrize("de, chave", [("pai", "/Next"), ("filho", "/First"), ("filho", "/Next")])
def test_marcadores_em_laco_nao_travam(de, chave):
    """Um item que aponta para si mesmo, ou de volta para o pai. O que o leitor alcança antes do laço continua."""
    w = _autos()
    pai = w.root_object["/Outlines"]["/First"]
    (pai if de == "pai" else pai["/First"])[N(chave)] = pai.indirect_reference
    assert _arvore(_organizar(w, 2, 1))[0] == ("Petição", 2, [("Pedidos", 1, [])])


def test_nenhum_marcador_se_perde_acima_do_que_a_tela_lista():
    """A tela lista até 2.000. O arquivo guarda todos."""
    w, pai = _escritor(), None
    for i in range(3000):
        item = w.add_outline_item(title=f"Peça {i}", page_number=i % 5, parent=pai if i % 50 else None)
        pai = pai if i % 50 else item
    leitor = PdfReader(io.BytesIO(_organizar(w, 5, 4, 3, 2, 1)))
    achatados = [x for m in leitor.outline for x in (m if isinstance(m, list) else [m])]
    assert [m.title for m in achatados] == [f"Peça {i}" for i in range(3000)]
    assert [leitor.get_destination_page_number(m) for m in achatados[:5]] == [4, 3, 2, 1, 0]


# ---------------------------------------------------------------------------- anexos
def _anexos(dados: bytes) -> dict[str, list[bytes]]:
    return {nome: list(conteudos) for nome, conteudos in PdfReader(io.BytesIO(dados)).attachments.items()}


def test_anexos_continuam_no_resultado():
    w = _autos()
    w.add_attachment("planilha.csv", b"a;b\n1;2\n")
    w.add_attachment("nota.txt", b"texto sintetico").description = T("Nota de apoio")
    dados = _organizar(w, 3, 1)
    assert _anexos(dados) == {"planilha.csv": [b"a;b\n1;2\n"], "nota.txt": [b"texto sintetico"]}
    assert {a.name: a.description for a in PdfReader(io.BytesIO(dados)).attachment_list}["nota.txt"] == "Nota de apoio"
    assert _arvore(dados) == [("Petição", 2, []), ("Anexos", 1, [])]


def test_anexos_em_lista_com_galhos_e_link_por_nome():
    """Outros programas guardam a lista em galhos. O link por nome usa a mesma tabela de nomes do arquivo."""
    w = _escritor()
    w.add_attachment("a.txt", b"um")
    w.add_attachment("b.txt", b"dois")
    lista = w._root_object["/Names"]["/EmbeddedFiles"]
    pares = lista.pop("/Names")
    lista[N("/Kids")] = A([w._add_object(D({N("/Limits"): A([pares[i], pares[i]]), N("/Names"): A(pares[i:i + 2])})) for i in (0, 2)])
    w.add_named_destination(title="contrato", page_number=3)
    w.pages[0][N("/Annots")] = A([w._add_object(D({N("/Type"): N("/Annot"), N("/Subtype"): N("/Link"), N("/Dest"): T("contrato"),
                                                   N("/Rect"): A([NumberObject(v) for v in (72, 700, 200, 720)])}))])
    dados = _organizar(w, 4, 1)
    assert _anexos(dados) == {"a.txt": [b"um"], "b.txt": [b"dois"]}
    leitor = PdfReader(io.BytesIO(dados))
    assert leitor.get_destination_page_number(leitor.named_destinations["contrato"]) == 0


def test_portfolio_continua_portfolio():
    w = _escritor(1)
    w.add_attachment("a.txt", b"um")
    ficha = w._root_object["/Names"]["/EmbeddedFiles"]["/Names"][1]
    w._root_object[N("/Collection")] = D({N("/View"): N("/D")})
    w._root_object[N("/AF")] = A([ficha.indirect_reference or ficha])
    raiz = PdfReader(io.BytesIO(_organizar(w, (1, 90)))).root_object
    assert raiz["/Collection"]["/View"] == "/D" and len(raiz["/AF"]) == 1


# ---------------------------------------------------------------------------- sem nada a guardar, e pela plataforma
def test_pdf_sem_marcadores_nem_anexos_nao_ganha_listas_vazias():
    dados = _organizar(_escritor(3), 3, (1, 90))
    raiz = PdfReader(io.BytesIO(dados)).root_object
    assert _folhas(dados) == ["Folha 3", "Folha 1"] and not {"/Outlines", "/Names", "/AF", "/Collection"} & set(raiz)


def test_pela_plataforma_a_versao_nova_tem_os_marcadores_e_os_anexos(contas, executor):
    ana = contas["ana"]
    w = _autos()
    w.add_attachment("nota.txt", b"texto sintetico")
    vid = ana.enviar("Autos com anexo.pdf", _gravar(w)).json()["versao_atual"]["id"]
    _, t = ana.operar("organizar_paginas", [vid], executor, plano=_plano(4, 1, (2, 90)))
    assert t["estado"] == "concluido" and t["resultado"]["conferencia"]["estado"] == "conferida", t
    nova = t["resultado"]["saidas"][0]["versao_id"]
    lidos = ana.get(f"/api/v1/versoes/{nova}/marcadores").json()["marcadores"]
    assert lidos == [{"titulo": "Petição", "pagina": 2, "filhos": [{"titulo": "Pedidos", "pagina": 3, "filhos": []}]},
                     {"titulo": "Anexos", "pagina": 1, "filhos": [{"titulo": "Contrato", "pagina": 1, "filhos": []}]}]
    assert [a["nome"] for a in ana.get(f"/api/v1/versoes/{nova}/anexos").json()["anexos"]] == ["nota.txt"]
