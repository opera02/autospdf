"""O conteúdo de uma página retirada sai mesmo do arquivo (ADR 91), nas ferramentas do núcleo e nas da plataforma. Só PDFs sintéticos."""

from __future__ import annotations

import io

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, BooleanObject, DecodedStreamObject, DictionaryObject, IndirectObject, NameObject, NumberObject, StreamObject,
                           TextStringObject)

from autospdf import ferramentas_pdf, sinteticos
from test_o_divisao import _partes, _rodar

A, D, I, N, T = ArrayObject, DictionaryObject, NumberObject, NameObject, TextStringObject
FORA = 3   # a página retirada, de quatro


# ---------------------------------------------------------------------------- PDFs em que uma página que fica aponta para a retirada
def _anotar(w: PdfWriter, indice: int, **chaves):
    ref = w._add_object(D({N("/Type"): N("/Annot"), N("/Rect"): A([I(10), I(10), I(100), I(40)]), **{N(f"/{k}"): v for k, v in chaves.items()}}))
    w.pages[indice][N("/Annots")] = A([*w.pages[indice].get("/Annots", A()), ref])
    return ref


def _pagina(w: PdfWriter, indice: int = FORA - 1):
    return w.pages[indice].indirect_reference


def _link(w):
    _anotar(w, 0, Subtype=N("/Link"), Dest=A([_pagina(w), N("/Fit")]))


def _acao(w):
    _anotar(w, 0, Subtype=N("/Link"), A=D({N("/S"): N("/GoTo"), N("/D"): A([_pagina(w), N("/Fit")])}))


def _destino_com_nome(w):
    w.add_named_destination("alvo", FORA - 1)
    _anotar(w, 0, Subtype=N("/Link"), Dest=T("alvo"))


def _marcador(w):
    w.add_outline_item("Laudo", FORA - 1)


def _artigo(w):
    fios = [D({N("/R"): A([I(0), I(0), I(9), I(9)]), N("/P"): _pagina(w, i)}) for i in (0, FORA - 1)]
    a, b = (w._add_object(f) for f in fios)
    for fio, outro in zip(fios, (b, a)):
        fio[N("/N")] = fio[N("/V")] = outro
    w.pages[0][N("/B")], w.pages[FORA - 1][N("/B")] = A([a]), A([b])


def _formulario(w):
    pai = D({N("/T"): T("partes"), N("/Kids"): A()})
    ref = w._add_object(pai)
    for i, valor in ((0, "autor"), (FORA - 1, "SEGREDO do campo")):
        pai["/Kids"].append(_anotar(w, i, Subtype=N("/Widget"), FT=N("/Tx"), T=T(f"c{i}"), V=T(valor), Parent=ref, P=_pagina(w, i)))
    w.root_object[N("/AcroForm")] = w._add_object(D({N("/Fields"): A([ref])}))


def _estrutura(w):
    raiz = D({N("/Type"): N("/StructTreeRoot")})
    ref = w._add_object(raiz)
    raiz[N("/K")] = A([w._add_object(D({N("/S"): N("/Figure"), N("/P"): ref, N("/Pg"): _pagina(w, i), N("/K"): I(0), N("/Alt"): T(alt)}))
                       for i, alt in ((0, "brasão"), (FORA - 1, "SEGREDO da figura"))])
    w.root_object[N("/StructTreeRoot")] = ref


def _comentario_na_estrutura(w):
    nota = _anotar(w, FORA - 1, Subtype=N("/Text"), Contents=T("SEGREDO do comentário"))
    raiz = D({N("/Type"): N("/StructTreeRoot")})
    ref = w._add_object(raiz)
    raiz[N("/K")] = w._add_object(D({N("/S"): N("/Annot"), N("/P"): ref, N("/K"): D({N("/Type"): N("/OBJR"), N("/Obj"): nota})}))
    w.root_object[N("/StructTreeRoot")] = ref


def _imagens_na_mesma_lista(w):
    """Como o LibreOffice grava: todas as páginas usam a mesma lista de imagens."""
    imagens = D()
    for i in range(4):
        img = DecodedStreamObject()
        img.set_data(b"SEGREDO da imagem %d" % (i + 1))
        img.update({N("/Type"): N("/XObject"), N("/Subtype"): N("/Image"), N("/Width"): I(1), N("/Height"): I(1), N("/ColorSpace"): N("/DeviceGray"),
                    N("/BitsPerComponent"): I(8)})
        imagens[N(f"/Im{i + 1}")] = w._add_object(img)
    recursos = w._add_object(D({**w.pages[0]["/Resources"], N("/XObject"): imagens}))
    for i, p in enumerate(w.pages, 1):
        conteudo = DecodedStreamObject()
        conteudo.set_data(p.get_contents().get_data() + b"\nq 9 0 0 9 0 0 cm /Im%d Do Q" % i)
        p[N("/Contents")], p[N("/Resources")] = w._add_object(conteudo), recursos


LIGACOES = {"link": _link, "acao": _acao, "destino_com_nome": _destino_com_nome, "marcador": _marcador, "artigo": _artigo, "formulario": _formulario,
            "comentario_na_estrutura": _comentario_na_estrutura, "estrutura": _estrutura, "imagens_na_mesma_lista": _imagens_na_mesma_lista}


def _autos(*ligacoes) -> bytes:
    folhas = [sinteticos.Pagina().texto(72, 760, f"Folha {i}", 24) for i in range(1, 5)]
    w = PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf(folhas, "Autos sintéticos")))
    for ligar in ligacoes:
        ligar(w)
    return _gravar(w)


def _gravar(w: PdfWriter) -> bytes:
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _objetos(dados: bytes) -> str:
    """Tudo o que alguém acha abrindo o arquivo por dentro: os dicionários e o conteúdo de cada fluxo."""
    r, achado = PdfReader(io.BytesIO(dados)), []
    for n in range(1, r.trailer["/Size"]):
        o = r.get_object(IndirectObject(n, 0, r))
        achado.append(repr(o))
        if isinstance(o, StreamObject):
            achado.append(o.get_data().decode("latin-1"))
    return "\n".join(achado)


def _restos(dados: bytes, retiradas) -> list[str]:
    tudo = _objetos(dados)
    return [x for x in (*(f"(Folha {i})" for i in retiradas), *(f"SEGREDO da imagem {i}" for i in retiradas), "SEGREDO do campo", "SEGREDO do comentário", "SEGREDO da figura")
            if x in tudo]


def _folhas(dados: bytes) -> list[str]:
    return [p.extract_text().strip() for p in PdfReader(io.BytesIO(dados)).pages]


def _saida(usuario, executor, op, dados, **params) -> list[bytes]:
    return [d for _, d in _partes(usuario, _rodar(usuario, executor, op, dados, **params))]


# ---------------------------------------------------------------------------- pela plataforma, do pedido ao arquivo baixado
PLANO = [{"pagina": p, "rotacao": 0} for p in (1, 2, 4)]


@pytest.mark.parametrize("ligacao", LIGACOES)
@pytest.mark.parametrize("op,params", [("remover_paginas", {"paginas": "3"}), ("reorganizar_paginas", {"paginas": "1,2,4"}), ("organizar_paginas", {"plano": PLANO})])
def test_a_pagina_retirada_nao_fica_dentro_do_arquivo(contas, executor, op, params, ligacao):
    [novo] = _saida(contas["ana"], executor, op, _autos(LIGACOES[ligacao]), **params)
    assert _folhas(novo) == ["Folha 1", "Folha 2", "Folha 4"]
    assert _restos(novo, [FORA]) == []


@pytest.mark.parametrize("op,params", [("dividir", {"paginas": "2"}), ("dividir_tamanho", {"criterio": "partes", "valor": 2})])
def test_uma_parte_nao_leva_nada_da_outra(contas, executor, op, params):
    partes = _saida(contas["ana"], executor, op, _autos(*LIGACOES.values()), **params)
    assert [_folhas(p) for p in partes] == [["Folha 1", "Folha 2"], ["Folha 3", "Folha 4"]]
    assert _restos(partes[0], [3, 4]) == []
    assert [x for x in _restos(partes[1], [1, 2]) if "imagem" in x or "Folha" in x] == []


def test_vale_tambem_dentro_de_uma_automacao(contas, executor):
    ana = contas["ana"]
    a = ana.post("/api/v1/automacoes", json={"nome": "Sem a folha 3", "passos": [{"operacao": "remover_paginas", "parametros": {"paginas": "3"}}]}).json()
    [novo] = _saida(ana, executor, "executar_automacao", _autos(_link), automacao=a["id"])
    assert _folhas(novo) == ["Folha 1", "Folha 2", "Folha 4"] and _restos(novo, [FORA]) == []


# ---------------------------------------------------------------------------- o que tem de ficar
def _sem_a_tres(*ligacoes) -> tuple[PdfReader, bytes]:
    """O arquivo como o núcleo o devolve: a página sai da lista, e o que aponta para ela continua."""
    w = PdfWriter(clone_from=io.BytesIO(_autos(*ligacoes)))
    _tirar_da_lista(w)
    dados = ferramentas_pdf.sem_paginas_retiradas(_gravar(w))
    return PdfReader(io.BytesIO(dados)), dados


def _tirar_da_lista(w):
    del w.root_object["/Pages"]["/Kids"][FORA - 1]
    w.root_object["/Pages"][N("/Count")] = I(3)


def test_sem_nada_a_tirar_devolve_os_mesmos_bytes():
    dados = _autos(*LIGACOES.values())
    assert ferramentas_pdf.sem_paginas_retiradas(dados) is dados


def test_o_que_e_das_paginas_que_ficam_continua():
    r, dados = _sem_a_tres(*LIGACOES.values())
    assert _folhas(dados) == ["Folha 1", "Folha 2", "Folha 4"] and _restos(dados, [FORA]) == []
    tudo = _objetos(dados)
    assert all(f"SEGREDO da imagem {i}" in tudo for i in (1, 2, 4)) and "brasão" in tudo
    [campo] = r.trailer["/Root"]["/AcroForm"]["/Fields"][0]["/Kids"]
    assert campo.get_object()["/V"] == "autor"
    assert [a.get_object()["/Subtype"] for a in r.pages[0]["/Annots"]] == ["/Link", "/Link", "/Link", "/Widget"]


def _sem_tipo_e_com_recursos_do_pai(w):
    """Fora do padrão, mas os leitores aceitam: a página não diz que é página, e as fontes dela estão no nó de cima."""
    _link(w)
    pagina = w.pages[FORA - 1]
    w.root_object["/Pages"][N("/Resources")] = pagina.pop("/Resources")
    del pagina["/Type"]


@pytest.mark.parametrize("retirar", [lambda: ferramentas_pdf.sem_paginas_retiradas(_autos(_sem_tipo_e_com_recursos_do_pai, _tirar_da_lista)),
                                     lambda: ferramentas_pdf.organizar(_autos(_sem_tipo_e_com_recursos_do_pai), PLANO)], ids=["limpeza", "organizar"])
def test_pagina_retirada_fora_do_padrao_tambem_sai(retirar):
    """Sem _sem_a_tres: abrir o arquivo de novo para gravar já conserta a página."""
    dados = retirar()
    assert _folhas(dados) == ["Folha 1", "Folha 2", "Folha 4"] and _restos(dados, [FORA]) == []


def test_comentario_sem_tipo_de_uma_pagina_que_fica_continua():
    """O comentário também tem /Contents, mas nele é um texto: não é uma página fora da lista."""
    def comentario(w):
        _link(w)
        del _anotar(w, 0, Subtype=N("/Text"), Contents=T("conferir a data")).get_object()["/Type"]
    r, dados = _sem_a_tres(comentario)
    assert r.pages[0]["/Annots"][1].get_object()["/Contents"] == "conferir a data" and _restos(dados, [FORA]) == []


def test_campo_que_so_existia_na_pagina_retirada_sai_inteiro():
    """O valor fica no campo, e não na caixa da página: sem nenhuma caixa, o campo também é da página retirada."""
    def campo(w):
        pai = D({N("/T"): T("sigilo"), N("/FT"): N("/Tx"), N("/V"): T("SEGREDO do campo"), N("/Kids"): A()})
        ref = w._add_object(pai)
        pai["/Kids"].append(_anotar(w, FORA - 1, Subtype=N("/Widget"), Parent=ref))
        w.root_object[N("/AcroForm")] = D({N("/Fields"): A([ref]), N("/NeedAppearances"): BooleanObject(True)})
        _link(w)
    r, dados = _sem_a_tres(campo)
    assert _restos(dados, [FORA]) == [] and list(r.trailer["/Root"]["/AcroForm"]["/Fields"]) == []


def test_imagem_fica_quando_o_desenho_de_uma_anotacao_pode_usa_la():
    def carimbo(w):
        _imagens_na_mesma_lista(w)
        f = DecodedStreamObject()
        f.set_data(b"/Im3 Do")
        f.update({N("/Type"): N("/XObject"), N("/Subtype"): N("/Form"), N("/BBox"): A([I(0), I(0), I(9), I(9)])})
        _anotar(w, 0, Subtype=N("/Stamp"), AP=D({N("/N"): D({N("/Sim"): w._add_object(f)})}))
    _, dados = _sem_a_tres(carimbo)
    assert "SEGREDO da imagem 3" in _objetos(dados)


def test_imagem_fica_quando_nao_da_para_saber_se_e_usada():
    """Um formulário sem lista própria usa a da página: na dúvida, a imagem não sai, para não estragar uma página que ficou."""
    def forma(w):
        _imagens_na_mesma_lista(w)
        f = DecodedStreamObject()
        f.set_data(b"/Im3 Do")
        f.update({N("/Type"): N("/XObject"), N("/Subtype"): N("/Form"), N("/BBox"): A([I(0), I(0), I(9), I(9)])})
        w.pages[0]["/Resources"]["/XObject"][N("/F1")] = w._add_object(f)
        p = w.pages[0]
        c = DecodedStreamObject()
        c.set_data(p.get_contents().get_data() + b"\n/F1 Do")
        p[N("/Contents")] = w._add_object(c)
    _, dados = _sem_a_tres(forma)
    assert "SEGREDO da imagem 3" in _objetos(dados)


def test_conteudo_ilegivel_nao_impede_a_operacao_nem_tira_imagem():
    def ilegivel(w):
        _imagens_na_mesma_lista(w)
        c = DecodedStreamObject()
        c.set_data(b"isto nao abre")
        c[N("/Filter")] = N("/FiltroQueNaoExiste")
        w.pages[1][N("/Contents")] = w._add_object(c)
        _link(w)
    w = PdfWriter(clone_from=io.BytesIO(_autos(ilegivel)))
    del w.root_object["/Pages"]["/Kids"][FORA - 1]
    w.root_object["/Pages"][N("/Count")] = I(3)
    r = PdfReader(io.BytesIO(ferramentas_pdf.sem_paginas_retiradas(_gravar(w))))
    assert len(r.pages) == 3 and len(r.pages[0]["/Resources"]["/XObject"]) == 4
    assert all(o.get("/Type") != "/Page" or "/Parent" in o for o in (r.get_object(IndirectObject(n, 0, r)) for n in range(1, r.trailer["/Size"]))
               if isinstance(o, DictionaryObject))


def test_nome_escrito_com_codigo_conta_como_usado():
    def codigo(w):
        _imagens_na_mesma_lista(w)
        c = DecodedStreamObject()
        c.set_data(w.pages[0].get_contents().get_data().replace(b"/Im1", b"/I#6d1"))
        w.pages[0][N("/Contents")] = w._add_object(c)
    _, dados = _sem_a_tres(codigo)
    assert "SEGREDO da imagem 1" in _objetos(dados) and "SEGREDO da imagem 3" not in _objetos(dados)
