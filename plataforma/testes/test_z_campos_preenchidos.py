"""Formulário preenchido. O valor do campo não faz parte do conteúdo da página, e nem todo programa grava o desenho dele: a pessoa vê o valor no leitor dela, e aqui
ele não pode sumir da página vista, da que vira imagem, do texto exportado nem da comparação."""

from __future__ import annotations

import io
import logging
import zipfile

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, BooleanObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject, RectangleObject, TextStringObject

from autospdf import campos, catalogo, ferramentas_pdf, layout, ocr_blocos, sinteticos
from imagem_png import pontos_escuros
from test_q_exportacoes import _baixar, _exportar, _planilhas
from test_x_ia import local, restaurar  # noqa: F401  (peças)
from test_z_opcoes_protecao import _aplicar, _fazer

P = sinteticos.Pagina
CAIXA = (72, 400, 500, 440)
VALOR = "FULANO DE TAL"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _campo(tipo: str, nome: str, caixa=CAIXA, **mais) -> dict:
    return {"FT": NameObject(tipo), "T": TextStringObject(nome), "Rect": RectangleObject(caixa), "DA": TextStringObject("/Helv 24 Tf 0 g"), "F": NumberObject(4), **mais}


def _texto(valor: str = VALOR, nome: str = "nome", caixa=CAIXA, **mais) -> dict:
    return _campo("/Tx", nome, caixa, V=TextStringObject(valor), **mais)


def _formulario(*campos: dict, paginas: int = 2, precisa: bool = True, giro: int = 0, base: bytes | None = None) -> bytes:
    """Os campos ficam na primeira página, sem desenho próprio. `precisa`: o arquivo pede ao leitor que desenhe."""
    w = PdfWriter(clone_from=io.BytesIO(base or sinteticos.montar_pdf([P().texto(72, 700, f"Folha {n}") for n in range(1, paginas + 1)], "Ficha")))
    helv = w._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
                                           NameObject("/Encoding"): NameObject("/WinAnsiEncoding")}))
    lista = ArrayObject([w._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Widget"),
                                                         **{NameObject("/" + k): v for k, v in c.items()}})) for c in campos or (_texto(),)])
    w.pages[0][NameObject("/Annots")] = lista
    if giro:
        w.pages[0][NameObject("/Rotate")] = NumberObject(giro)
    w.root_object[NameObject("/AcroForm")] = w._add_object(DictionaryObject({
        NameObject("/Fields"): ArrayObject(lista), NameObject("/DA"): TextStringObject("/Helv 12 Tf 0 g"), NameObject("/NeedAppearances"): BooleanObject(precisa),
        NameObject("/DR"): DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/Helv"): helv})})}))
    s = io.BytesIO()
    w.write(s)
    return s.getvalue()


def _com_desenho_velho(texto: str, valor: str, precisa: bool, base: bytes | None = None) -> bytes:
    """O programa mudou o valor e deixou o desenho antigo."""
    w = PdfWriter(clone_from=io.BytesIO(_formulario(_texto(valor), precisa=precisa, base=base)))
    desenho = DecodedStreamObject()
    desenho.set_data(b"BT /Helv 24 Tf 2 10 Td (" + texto.encode("cp1252") + b") Tj ET")
    desenho.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"), NameObject("/BBox"): RectangleObject((0, 0, 428, 40)),
                    NameObject("/Resources"): w.root_object["/AcroForm"]["/DR"]})
    w.pages[0]["/Annots"][0].get_object()[NameObject("/AP")] = DictionaryObject({NameObject("/N"): w._add_object(desenho)})
    s = io.BytesIO()
    w.write(s)
    return s.getvalue()


def _no_papel(pdf: bytes, pagina: int = 1) -> str:
    """O que se lê na página depois que os desenhos dos campos passam a fazer parte dela."""
    return PdfReader(io.BytesIO(layout.fixar_paginas(layout.com_desenho(pdf))[0])).pages[pagina - 1].extract_text()


def _na_caixa(ana, versao: str, caixa=CAIXA, folha=(595, 842), pagina: int = 1) -> int:
    """Pontos escuros na área do campo, na imagem que o visualizador mostra."""
    png = ana.get(f"/api/v1/versoes/{versao}/paginas/{pagina}/miniatura?largura=480").content
    (x0, y0, x1, y1), (largura, altura) = caixa, folha
    return pontos_escuros(png, (x0 / largura, 1 - y1 / altura, x1 / largura, 1 - y0 / altura))


def _enviar(ana, pdf: bytes) -> str:
    return ana.enviar("Ficha.pdf", pdf).json()["versao_atual"]["id"]


# ---------------------------------------------------------------------------- na tela e nas imagens
@pytest.mark.parametrize("precisa", [True, False])
def test_o_visualizador_mostra_o_valor_que_o_arquivo_nao_desenhou(contas, precisa):
    ana = contas["ana"]
    assert _na_caixa(ana, _enviar(ana, _formulario(precisa=precisa))) > 200
    assert _na_caixa(ana, _enviar(ana, _formulario(_texto(""), precisa=precisa))) == 0


def test_o_visualizador_mostra_o_valor_novo_e_nao_o_desenho_velho(contas):
    ana = contas["ana"]
    novo, velho = (_na_caixa(ana, _enviar(ana, _com_desenho_velho("I", "MMMMMMMMMM", precisa))) for precisa in (True, False))
    assert novo > 5 * velho > 0   # sem o pedido de desenhar, vale o desenho que está no arquivo, como nos outros leitores


def test_campo_em_pagina_girada_sai_legivel(contas):
    """Na página girada o campo é gravado deitado, com o giro anotado nele."""
    ana = contas["ana"]
    pdf = _formulario(_texto("MMMMMMMMMMMM", caixa=(400, 72, 440, 500), MK=DictionaryObject({NameObject("/R"): NumberObject(90)})), giro=90)
    versao = _enviar(ana, pdf)
    png = ana.get(f"/api/v1/versoes/{versao}/paginas/1/miniatura?largura=480").content
    area = lambda x0, y0, x1, y1: pontos_escuros(png, (x0 / 842, y0 / 595, x1 / 842, y1 / 595))   # noqa: E731
    assert area(72, 400, 200, 440) > 100 and area(72, 400, 500, 440) > 300   # escrito ao longo da linha, e não espremido
    assert area(505, 380, 842, 595) == 0


OPERACOES = [("achatar", {"somente_formularios": False}), ("efeito_digitalizacao", {}), ("marca_dagua", {"texto": "MINUTA", "rasterizar": True}),
             ("tarjar_texto", {"termos": "Folha", "rasterizar": True}), ("tarjar_regioes", {"regioes": [{"pagina": 2, "x": 0.1, "y": 0.1, "largura": 0.2, "altura": 0.1}]})]


@pytest.mark.parametrize("op, parametros", OPERACOES, ids=[o for o, _ in OPERACOES])
@pytest.mark.parametrize("paginas, precisa", [(2, True), (2, False), (9, True)])   # nove páginas vão ao núcleo em blocos
def test_o_valor_continua_quando_a_pagina_vira_imagem(contas, executor, op, parametros, paginas, precisa):
    ana = contas["ana"]
    novo, _ = _fazer(ana, executor, op, _formulario(paginas=paginas, precisa=precisa), **parametros)
    assert _na_caixa(ana, _enviar(ana, novo)) > 200


@pytest.mark.parametrize("op", ["achatar", "redimensionar_paginas"])
def test_o_valor_sem_pedido_de_desenho_nao_some_ao_virar_conteudo(contas, executor, op):
    ana = contas["ana"]
    novo, _ = _fazer(ana, executor, op, _formulario(precisa=False), **({"tamanho": "A3"} if op != "achatar" else {}))
    assert VALOR in PdfReader(io.BytesIO(novo)).pages[0].extract_text()


def test_as_imagens_exportadas_trazem_o_valor(contas, executor):
    ana = contas["ana"]
    t = _exportar(ana, executor, "pdf_para_imagens", _formulario(precisa=False), paginas="1", dpi=72)
    with zipfile.ZipFile(io.BytesIO(_baixar(ana, t, "application/zip"))) as z:
        png = z.read(z.namelist()[0])
    assert pontos_escuros(png, (72 / 595, 1 - 440 / 842, 500 / 595, 1 - 400 / 842)) > 200


def test_comparar_pela_aparencia_ve_o_valor_sem_desenho(contas, executor):
    ana = contas["ana"]
    a, b = (_enviar(ana, _formulario(_texto(v))) for v in ("SOLTEIRO", "CASADO"))
    _, t = ana.operar("comparar", [a, b], executor, modo="aparencia")
    assert t["resultado"]["comparacao"]["resumo"]["alteradas"] == 1


# ---------------------------------------------------------------------------- no texto
def _comparar(a: bytes, b: bytes) -> tuple[dict, list]:
    r = ferramentas_pdf.comparar(a, b)
    return r["resumo"], [(x["tipo"], x["texto"]) for x in r["paginas"][0]["trechos"] if x["tipo"] != "igual"]


def test_comparar_o_texto_ve_o_que_mudou_nos_campos():
    a, b = _formulario(_texto("solteiro", "estado_civil")), _formulario(_texto("casado", "estado_civil"))
    resumo, trechos = _comparar(a, b)
    assert resumo["alteradas"] == 1 and trechos == [("removido", "solteiro"), ("adicionado", "casado")]
    assert _comparar(a, a) == ({**resumo, "alteradas": 0, "iguais": 2}, [])


def test_comparar_o_texto_ve_a_caixa_marcada_e_a_opcao_escolhida():
    def ficha(marcada: bool, sexo: str) -> bytes:
        estado = NameObject("/Sim" if marcada else "/Off")
        return _formulario(_campo("/Btn", "aceito", TU=TextStringObject("Aceito o contrato"), V=estado, AS=estado),
                           _campo("/Btn", "tipo", (72, 300, 90, 318), Ff=NumberObject(1 << 15), V=NameObject("/" + sexo), AS=NameObject("/" + sexo)))
    assert _comparar(ficha(False, "Fisica"), ficha(True, "Fisica"))[1] == [("adicionado", "Aceito o contrato: marcado")]
    assert _comparar(ficha(True, "Fisica"), ficha(True, "Juridica"))[1] == [("removido", "Fisica"), ("adicionado", "Juridica")]


def test_o_texto_dos_campos_e_o_que_a_pessoa_ve():
    lista = ArrayObject([ArrayObject([TextStringObject("SP"), TextStringObject("São Paulo")]), ArrayObject([TextStringObject("RJ"), TextStringObject("Rio de Janeiro")])])
    pai = _campo("/Ch", "uf", Ff=NumberObject(1 << 17), Opt=lista, V=TextStringObject("SP"))
    pdf = _formulario(pai, _texto("segredo", "senha", Ff=NumberObject(1 << 13)), _texto("escondido", "oculto", F=NumberObject(2)), _texto("", "vazio"),
                      _campo("/Btn", "enviar", Ff=NumberObject(1 << 16)), _texto("linha um\r\nlinha dois", "endereco"))
    pagina = ferramentas_pdf.texto_por_pagina(pdf, campos=True)[0]
    assert pagina.split("\n")[1:] == ["uf: São Paulo", "endereco: linha um linha dois"]
    assert ferramentas_pdf.texto_por_pagina(pdf)[0] == "Folha 1"   # quem confere o conteúdo da página continua a ler só ela


@pytest.mark.parametrize("op, tipo", [("pdf_para_texto", "text/plain; charset=utf-8"), ("pdf_para_markdown", "text/markdown; charset=utf-8")])
@pytest.mark.parametrize("precisa", [True, False])
def test_o_texto_exportado_traz_o_valor_dos_campos(contas, executor, op, tipo, precisa):
    ana = contas["ana"]
    texto = _baixar(ana, _exportar(ana, executor, op, _formulario(precisa=precisa)), tipo).decode()
    assert "Folha 1" in texto and VALOR in texto and "Folha 2" in texto


def test_a_planilha_traz_o_valor_dos_campos_da_tabela(contas, executor):
    """Na tabela de uma ficha, a célula preenchida é um campo."""
    ana = contas["ana"]
    p = P()
    for i, linha in enumerate([("Parcela", "Valor", "Pago em"), ("001", "", "01/02/2027"), ("002", "2.500", "15/03/2027"), ("003", "3.500", "15/04/2027")]):
        for j, c in enumerate(linha):
            if c:
                p.texto(72 + 130 * j, 700 - 20 * i, c, 12)
    pdf = _formulario(_texto("1.234", "valor", (202, 676, 300, 692), DA=TextStringObject("/Helv 12 Tf 0 g")), base=sinteticos.montar_pdf([p], "Parcelas"))
    (linhas,) = _planilhas(_baixar(ana, _exportar(ana, executor, "pdf_para_excel", pdf, deteccao="LENIENT"), XLSX)).values()
    assert linhas[1] == ["001", 1234.0, 46419.0]   # a data é o número de dias da planilha: 01/02/2027


def test_o_assistente_le_o_que_esta_preenchido(contas, local):  # noqa: F811
    ana = contas["ana"]
    r = ana.post("/api/v1/ia/perguntar", json={"versao_id": _enviar(ana, _formulario(_texto("Comarca de Guaratuba", "comarca"))), "pergunta": "Qual a comarca?"})
    assert r.status_code == 200, r.text
    assert "Guaratuba" in r.json()["resposta"] and r.json()["citacoes"][0]["pagina"] == 1


# ---------------------------------------------------------------------------- o desenho
def test_quem_ja_traz_o_desenho_continua_com_os_mesmos_bytes():
    for pdf in (sinteticos.montar_pdf([P().texto(72, 700, "Sem formulário")]), _com_desenho_velho(VALOR, VALOR, True), _com_desenho_velho("ANTIGO", VALOR, False),
        _formulario(_texto(""))):
        assert layout.com_desenho(pdf) is pdf


@pytest.mark.parametrize("campo, esperado", [
    (_texto("Rua das Flores, 10\nCuritiba", Ff=NumberObject(1 << 12), DA=TextStringObject("/Helv 0 Tf 0 g")), ["Rua das Flores, 10", "Curitiba"]),
    (_texto("12345678", Ff=NumberObject(1 << 24), MaxLen=NumberObject(8)), ["12345678"]),
    (_texto("ação à vista"), ["ação à vista"]),
    (_campo("/Ch", "uf", Ff=NumberObject(1 << 17), V=TextStringObject("SP"),
        Opt=ArrayObject([ArrayObject([TextStringObject("SP"), TextStringObject("São Paulo")])])), ["São Paulo"]),
    (_texto("sem fonte declarada", DA=TextStringObject("/Outra 12 Tf 0 g")), ["sem fonte declarada"]),
    (_texto("sem tamanho", DA=TextStringObject("0 g")), ["sem tamanho"]),
], ids=["varias_linhas", "pente", "acentos", "lista", "fonte_ausente", "sem_tamanho"])
def test_o_desenho_mostra_o_valor(campo, esperado):
    texto = _no_papel(_formulario(campo))
    juntos = "".join(texto.split())
    assert all("".join(e.split()) in juntos for e in esperado), texto


def test_caixa_marcada_sem_desenho_ganha_o_sinal(contas):
    ana = contas["ana"]
    caixa = (72, 400, 92, 420)
    marcada, vazia = (_na_caixa(ana, _enviar(ana, _formulario(_campo("/Btn", "aceito", caixa, V=NameObject(v), AS=NameObject(v)))), caixa) for v in ("/Sim", "/Off"))
    assert marcada > 15 and vazia == 0


def test_o_que_o_leitor_esconde_continua_escondido():
    texto = _no_papel(_formulario(_texto("ESCONDIDO", F=NumberObject(2)), _texto("MINHASENHA", "senha", (72, 300, 500, 340), Ff=NumberObject(1 << 13))))
    assert "ESCONDIDO" not in texto and "MINHASENHA" not in texto


def test_o_recorte_das_paginas_leva_o_valor_desenhado():
    recorte = ocr_blocos.recortar_paginas(_formulario(paginas=3), [1])
    assert VALOR in PdfReader(io.BytesIO(layout.fixar_paginas(recorte)[0])).pages[0].extract_text()


def test_o_valor_nao_vai_para_o_registro(caplog):
    """O pypdf avisa, com o texto inteiro, quando a fonte do campo não tem uma das letras."""
    with caplog.at_level(logging.DEBUG):
        texto = _no_papel(_formulario(_texto("SEGREDO ☃ Ω")))
    assert "SEGREDO" in texto and "SEGREDO" not in caplog.text


def test_formulario_estragado_nao_derruba_quem_le():
    for estrago in ({"DA": NumberObject(3)}, {"Rect": ArrayObject([NumberObject(1)])}, {"MK": NumberObject(1), "Q": TextStringObject("x")},
        {"Opt": NumberObject(1), "FT": NameObject("/Ch")},
                    {"V": DictionaryObject()}, {"Ff": TextStringObject("?")}):
        pdf = _formulario({**_texto(), **estrago}, _texto("INTEIRO", "outro", (72, 300, 500, 340)))
        assert "INTEIRO" in _no_papel(pdf) and "outro: INTEIRO" in ferramentas_pdf.texto_por_pagina(pdf, campos=True)[0]


def test_a_ajuda_diz_que_os_campos_entram_na_comparacao():
    from autospdf import ajuda
    assert "campos" in ajuda.AJUDA["comparar"]["resultado"] and "comparar" in catalogo.OPERACOES


# ---------------------------------------------------------------------------- campos demais
@pytest.mark.parametrize("precisa", [True, False])
def test_com_campos_demais_o_pdf_continua_abrindo(contas, executor, monkeypatch, precisa):
    """O valor pode não aparecer, mas a página aparece, e o texto dela pode ser procurado e selecionado. O que daria um resultado sem os valores é recusado."""
    monkeypatch.setattr(campos, "MAX_DESENHOS", 3)
    ana = contas["ana"]
    pdf = _formulario(*[_texto(f"VALOR{i}", f"c{i}", (72, 100 + 30 * i, 500, 125 + 30 * i)) for i in range(6)], precisa=precisa)
    v = _enviar(ana, pdf)
    assert ana.get(f"/api/v1/versoes/{v}/paginas").json()["paginas"] == 2
    assert ana.get(f"/api/v1/versoes/{v}/paginas/1/miniatura?largura=240").status_code == 200
    assert ana.post(f"/api/v1/versoes/{v}/buscar", json={"termo": "Folha 1"}).json()["ocorrencias"]
    assert "Folha 1" in [x["texto"] for x in ana.post(f"/api/v1/versoes/{v}/texto/linhas", json={"pagina": 1}).json()["linhas"]]
    t = _aplicar(ana, executor, "achatar", pdf)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "campos_demais" and "Divida o arquivo" in t["erro"]["mensagem"], t


def test_conferir_desenhos_demais_nao_impede_de_ler_as_paginas(monkeypatch):
    """O arquivo pede para desenhar e traz os desenhos certos: conferir cada um também conta para o limite."""
    monkeypatch.setattr(campos, "MAX_DESENHOS", 0)
    info = ferramentas_pdf.info_paginas(_com_desenho_velho(VALOR, VALOR, True))
    assert info["paginas"] == 2 and info["desenhar_campos"] is True
