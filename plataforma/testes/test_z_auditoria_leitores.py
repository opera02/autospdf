"""Correções da auditoria de segurança nos leitores de PDF: ciclos, repetições e descompressão com limite.

Os PDFs são sintéticos e pequenos; os tetos são reduzidos em cada teste. O que poderia não terminar roda num processo à parte,
com prazo e encerramento forçado.
"""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import textwrap
import time
import tracemalloc
import zlib
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject, EncodedStreamObject, FloatObject, NameObject,
                           NumberObject, TextStringObject)

from autospdf import anexos, divisao, inspecao, layout, politicas, revisao_ocr
from autospdf.ferramentas_pdf import ErroPdf

RAIZ = Path(__file__).resolve().parents[1]
PRAZO = 20  # segundos, com a partida do processo


# ---------------------------------------------------------------------------- montagem
def _n(v: str) -> NameObject:
    return NameObject(v)


def _dic(**campos) -> DictionaryObject:
    return DictionaryObject({_n("/" + k): v for k, v in campos.items()})


def _gravar(w: PdfWriter) -> bytes:
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _novo(paginas: int = 1) -> PdfWriter:
    w = PdfWriter()
    for _ in range(paginas):
        w.add_blank_page(200, 200)
    return w


def _js(codigo: str = "app.alert(1)") -> DictionaryObject:
    return _dic(S=_n("/JavaScript"), JS=TextStringObject(codigo))


def _comprimido(dados: bytes, **campos) -> EncodedStreamObject:
    s = EncodedStreamObject()
    s._data = zlib.compress(dados, 9)
    s.update(_dic(Filter=_n("/FlateDecode"), **campos))
    return s


def _no_prazo(funcao: str, dados: bytes, tmp_path) -> str:
    """Roda `inspecao.<funcao>(dados)` num processo à parte; se passar do prazo ou da memória, o processo é encerrado."""
    arq = tmp_path / "entrada.pdf"
    arq.write_bytes(dados)
    codigo = textwrap.dedent("""
        import os, sys, threading, time, tracemalloc
        from autospdf import inspecao
        def vigiar():
            while True:
                time.sleep(0.2)
                if tracemalloc.get_traced_memory()[0] > 150_000_000:
                    os._exit(9)
        tracemalloc.start()
        threading.Thread(target=vigiar, daemon=True).start()
        try:
            r = getattr(inspecao, sys.argv[1])(open(sys.argv[2], "rb").read())
            print(ascii(r))
        except inspecao.ErroPdf as e:
            print("ErroPdf", e.codigo)
    """)
    try:
        r = subprocess.run([sys.executable, "-c", codigo, funcao, str(arq)], cwd=RAIZ, capture_output=True, text=True, timeout=PRAZO)
    except subprocess.TimeoutExpired:
        pytest.fail(f"{funcao} não terminou em {PRAZO} s")
    assert r.returncode == 0, "memória esgotada" if r.returncode == 9 else r.stderr[-800:]
    return r.stdout.strip()


# ---------------------------------------------------------------------------- JavaScript
def _campo_em_ciclo() -> bytes:
    w = _novo()
    campo = _dic(T=TextStringObject("a"), AA=_dic(K=_js()))
    ref = w._add_object(campo)
    campo[_n("/Kids")] = ArrayObject([ref, ref])
    w._root_object[_n("/AcroForm")] = _dic(Fields=ArrayObject([ref]))
    return _gravar(w)


def _next_em_ciclo() -> bytes:
    w = _novo()
    seguintes = ArrayObject()
    ref = w._add_object(seguintes)
    seguintes.extend(_dic(S=_n("/Named"), Next=ref) for _ in range(2))
    w._root_object[_n("/OpenAction")] = _dic(S=_n("/JavaScript"), JS=TextStringObject("app.alert(1)"), Next=ref)
    return _gravar(w)


def _nomes_em_ciclo() -> bytes:
    w = _novo()
    no = _dic(Names=ArrayObject([TextStringObject("a"), _js()]))
    ref = w._add_object(no)
    no[_n("/Kids")] = ArrayObject([ref, ref, ref])
    del no["/Names"]
    folha = w._add_object(_dic(Names=ArrayObject([TextStringObject("a"), _js()])))
    no["/Kids"].append(folha)
    w._root_object[_n("/Names")] = _dic(JavaScript=ref)
    return _gravar(w)


@pytest.mark.parametrize("montar", [_campo_em_ciclo, _next_em_ciclo, _nomes_em_ciclo])
def test_varredura_de_javascript_termina_com_ciclos(montar, tmp_path):
    saida = _no_prazo("varrer_javascript", montar(), tmp_path)
    assert saida.count("app.alert(1)") == 1


def _com_js_no_fim_dos_campos(n: int) -> bytes:
    """`n` campos com ação inofensiva e, só no último visitado, um script."""
    w = _novo()
    inofensiva = [w._add_object(_dic(T=TextStringObject("c"), AA=_dic(K=w._add_object(_dic(S=_n("/Named")))))) for _ in range(n)]
    ruim = w._add_object(_dic(T=TextStringObject("x"), AA=_dic(K=_js())))
    w._root_object[_n("/AcroForm")] = _dic(Fields=ArrayObject([ruim, *inofensiva]))
    return _gravar(w)


def test_muitos_campos_nao_escondem_o_script():
    assert len(inspecao.varrer_javascript(_com_js_no_fim_dos_campos(10_050))[0]) == 1


def test_muitos_nomes_ou_galhos_fundos_nao_escondem_o_script():
    w = _novo()
    nada = w._add_object(_dic(S=_n("/Named")))
    folhas = [w._add_object(_dic(Names=ArrayObject(x for i in range(250) for x in (TextStringObject(f"n{i}"), nada)))),
              w._add_object(_dic(Names=ArrayObject([TextStringObject("z"), _js()])))]
    w._root_object[_n("/Names")] = _dic(JavaScript=w._add_object(_dic(Kids=ArrayObject(folhas))))
    assert len(inspecao.varrer_javascript(_gravar(w))[0]) == 1

    w = _novo()
    no = w._add_object(_dic(Names=ArrayObject([TextStringObject("z"), _js()])))
    for _ in range(25):
        no = w._add_object(_dic(Kids=ArrayObject([no])))
    w._root_object[_n("/Names")] = _dic(JavaScript=no)
    assert len(inspecao.varrer_javascript(_gravar(w))[0]) == 1


def test_varredura_incompleta_nunca_vale_como_limpa(monkeypatch):
    dados = _com_js_no_fim_dos_campos(100)
    monkeypatch.setattr(inspecao, "MAX_PASSOS", 50, raising=False)
    with pytest.raises(ErroPdf) as e:
        inspecao.varrer_javascript(dados)
    assert e.value.codigo == "pdf_complexo"
    with pytest.raises(politicas.ViolacaoPolitica):
        politicas.conferir_entrada({"entrada_recusar_javascript": True}, dados)

    class Nucleo:
        def chamar(self, *a, **k):
            return type("R", (), {"conteudo": b'{"BasicInfo": {"Number of pages": 1}}'})()

    r, _ = inspecao.informacoes(Nucleo(), type("Op", (), {"endpoint": "/x", "timeout_s": 1}), dados)
    assert dict(r["resumo"])["Scripts (JavaScript)"] == "Não conferido" and any("JavaScript" in a for a in r["alertas"])


def test_repeticoes_do_mesmo_vetor_contam_no_limite(monkeypatch):
    """Nós diferentes com o mesmo vetor de filhos: o arquivo é pequeno e o trabalho é o produto dos dois."""
    w = _novo()
    filhos = w._add_object(ArrayObject([w._add_object(_dic(T=TextStringObject("f"))) for _ in range(300)]))
    w._root_object[_n("/AcroForm")] = _dic(Fields=ArrayObject([w._add_object(_dic(Kids=filhos)) for _ in range(300)]))
    monkeypatch.setattr(inspecao, "MAX_PASSOS", 20_000, raising=False)
    with pytest.raises(ErroPdf):
        inspecao.varrer_javascript(_gravar(w))


def test_scripts_comprimidos_nao_se_acumulam_na_memoria(monkeypatch):
    w = _novo()
    acoes = [_dic(S=_n("/JavaScript"), JS=w._add_object(_comprimido(b"/" * 1_000_000 + b"%d" % i))) for i in range(30)]
    w._root_object[_n("/Names")] = _dic(JavaScript=_dic(Names=ArrayObject(x for i, a in enumerate(acoes)
                                                                       for x in (TextStringObject(f"s{i:02}"), a))))
    dados = _gravar(w)
    tracemalloc.start()
    try:
        scripts, _ = inspecao.varrer_javascript(dados)
        pico = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(scripts) == 30 and all(len(s["codigo"]) == inspecao.MAX_CODIGO for s in scripts) and pico < 12_000_000
    monkeypatch.setattr(inspecao, "MAX_BYTES_SCRIPTS", 5_000_000)
    scripts, _ = inspecao.varrer_javascript(dados)
    assert len(scripts) == 30 and scripts[0]["codigo"].startswith("//") and scripts[-1]["codigo"].startswith("(não foi possível")


def test_acao_direta_de_anotacao_repetida_continua_listada_em_cada_pagina():
    w = _novo(2)
    link = w._add_object(_dic(Subtype=_n("/Link"), A=_js()))
    for p in w.pages:
        p[_n("/Annots")] = ArrayObject([link])
    assert [s["local"] for s in inspecao.varrer_javascript(_gravar(w))[0]] == ["Página 1, link 1", "Página 2, link 1"]


# ---------------------------------------------------------------------------- fontes e assinaturas
def test_fontes_com_formulario_que_se_contem_terminam(tmp_path):
    w = _novo()
    forma = DecodedStreamObject()
    forma.set_data(b"")
    ref = w._add_object(forma)
    fonte = w._add_object(_dic(Type=_n("/Font"), Subtype=_n("/TrueType"), BaseFont=_n("/ABCDEF+Arial")))
    recursos = _dic(Font=_dic(F1=fonte), XObject=_dic(A=ref, B=ref))
    forma.update(_dic(Type=_n("/XObject"), Subtype=_n("/Form"), Resources=recursos))
    w.pages[0][_n("/Resources")] = _dic(XObject=_dic(A=ref))
    assert _no_prazo("fontes_sem_incorporar", _gravar(w), tmp_path) == "['Arial']"


def test_fontes_recusa_pdf_acima_do_limite(monkeypatch):
    w = _novo()
    w.pages[0][_n("/Resources")] = _dic(Font=DictionaryObject(
        {_n(f"/F{i}"): w._add_object(_dic(Subtype=_n("/Type1"), BaseFont=_n("/Arial"))) for i in range(60)}))
    dados = _gravar(w)
    assert inspecao.fontes_sem_incorporar(dados) == ["Arial"]
    monkeypatch.setattr(inspecao, "MAX_PASSOS", 50, raising=False)
    with pytest.raises(ErroPdf):
        inspecao.fontes_sem_incorporar(dados)


def test_assinatura_depois_de_muitos_campos_e_contada():
    w = _novo()
    campos = [w._add_object(_dic(FT=_n("/Sig"), V=_dic(Type=_n("/Sig"))))]
    campos += [w._add_object(_dic(FT=_n("/Tx"))) for _ in range(10_050)]
    w._root_object[_n("/AcroForm")] = _dic(Fields=ArrayObject(campos))
    assert inspecao.assinaturas(_gravar(w)) == 1


# ---------------------------------------------------------------------------- anexos
def _especificacao(w: PdfWriter, nome: str, fluxo) -> object:
    return w._add_object(_dic(Type=_n("/Filespec"), F=TextStringObject(nome), UF=TextStringObject(nome), EF=_dic(F=fluxo)))


def _com_anexos(w: PdfWriter, pares: list) -> bytes:
    w._root_object[_n("/Names")] = _dic(EmbeddedFiles=_dic(Names=ArrayObject(x for nome, ref in pares for x in (TextStringObject(nome), ref))))
    return _gravar(w)


def _anexos_comprimidos(n: int, tamanho: int) -> bytes:
    w = _novo()
    return _com_anexos(w, [(f"a{i:03}.txt", _especificacao(w, f"a{i:03}.txt", w._add_object(_comprimido(b"%03d" % i + b"0" * tamanho))))
                           for i in range(n)])


def test_lista_de_anexos_repetidos_para_no_limite_do_leitor():
    """O pypdf já visita cada nó uma vez e recusa mais de mil anexos; este teste avisa se uma atualização mudar isso."""
    w = _novo()
    um = _especificacao(w, "a.txt", w._add_object(_comprimido(b"x")))
    with pytest.raises(ErroPdf):
        anexos.ler(_com_anexos(w, [("a.txt", um)] * 1001))
    w = _novo()
    um = _especificacao(w, "a.txt", w._add_object(_comprimido(b"x")))
    folha = w._add_object(_dic(Names=ArrayObject([TextStringObject("a.txt"), um])))
    w._root_object[_n("/Names")] = _dic(EmbeddedFiles=_dic(Kids=ArrayObject([folha] * 5000)))
    assert len(anexos.ler(_gravar(w))["anexos"]) == 1


def test_inventario_nao_acumula_e_tem_teto_somado(monkeypatch):
    dados = _anexos_comprimidos(30, 1_000_000)
    tracemalloc.start()
    try:
        itens = anexos._inventario(dados)
        pico = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert itens[1] == ("a001.txt", hashlib.sha256(b"001" + b"0" * 1_000_000).hexdigest()) and len(itens) == 30
    assert pico < 12_000_000
    monkeypatch.setattr(anexos, "MAX_EXPANDIDO", 10_000_000, raising=False)
    with pytest.raises(ErroPdf) as e:
        anexos._inventario(dados)
    assert e.value.codigo == "anexos_grandes"


class _NucleoQueExclui:
    """Tira um anexo por chamada, como o núcleo, e guarda os prazos pedidos."""
    timeout_s = 300

    def __init__(self, demora: float = 0) -> None:
        self.prazos, self.demora = [], demora

    def chamar(self, endpoint, arquivos, campos, timeout_s=None):
        self.prazos.append(timeout_s)
        w = PdfWriter(clone_from=PdfReader(io.BytesIO(arquivos[0][1])))
        next(a for a in w.attachment_list if a.name == dict(campos)["attachmentName"]).delete()
        time.sleep(self.demora)
        return type("R", (), {"conteudo": _gravar(w)})()


def test_excluir_anexos_tem_prazo_total_e_quantidade_por_vez(monkeypatch):
    dados = _anexos_comprimidos(6, 10)
    nucleo = _NucleoQueExclui()
    novo, conferencia = anexos.excluir(nucleo, dados, [1, 2, 4])
    assert [a["nome"] for a in anexos.ler(novo)["anexos"]] == ["a002.txt", "a004.txt", "a005.txt"] and conferencia["anexos"] == 3
    monkeypatch.setattr(anexos, "MAX_SEGUNDOS_EXCLUSAO", 0.3, raising=False)
    nucleo = _NucleoQueExclui(demora=0.2)
    with pytest.raises(ErroPdf) as e:
        anexos.excluir(nucleo, dados, [1, 2, 3, 4, 5, 6])
    assert e.value.codigo == "tempo_excedido" and len(nucleo.prazos) < 6 and all(p is not None and p <= 1 for p in nucleo.prazos)
    assert anexos.validar_numeros(list(range(1, 101)))
    with pytest.raises(anexos.PedidoInvalido):
        anexos.validar_numeros(list(range(1, 102)))


# ---------------------------------------------------------------------------- páginas fixadas
def _anotacoes_compartilhadas(paginas: int, anotacoes: int) -> bytes:
    w = _novo(paginas)
    desenho = DecodedStreamObject()
    desenho.set_data(b"0 0 5 5 re f")
    desenho.update(_dic(BBox=ArrayObject(NumberObject(v) for v in (0, 0, 5, 5))))
    ref = w._add_object(desenho)
    vetor = w._add_object(ArrayObject([w._add_object(_dic(Subtype=_n("/Stamp"), AP=_dic(N=ref), Rect=ArrayObject(
        FloatObject(v) for v in (10, 10, 20, 20)))) for _ in range(anotacoes)]))
    for p in w.pages:
        p[_n("/Annots")] = vetor
    return _gravar(w)


def test_fixar_paginas_limita_as_anotacoes_somadas(monkeypatch):
    dados = _anotacoes_compartilhadas(20, 50)
    novo, _ = layout.fixar_paginas(dados)
    assert b"".join(p.get_contents().get_data() for p in PdfReader(io.BytesIO(novo)).pages).count(b" Do Q") == 1000
    monkeypatch.setattr(layout, "MAX_ANOTACOES", 999, raising=False)
    with pytest.raises(ErroPdf) as e:
        layout.fixar_paginas(dados)
    assert e.value.codigo == "anotacoes_demais"


def test_fixar_paginas_limita_as_copias_de_recursos_compartilhados(monkeypatch):
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(_anotacoes_compartilhadas(20, 1))))
    vazio = w._add_object(_dic())
    recursos = w._add_object(_dic(XObject=w._add_object(DictionaryObject({_n(f"/X{i}"): vazio for i in range(100)}))))
    for p in w.pages:
        p[_n("/Resources")] = recursos
    dados = _gravar(w)
    layout.fixar_paginas(dados)
    monkeypatch.setattr(layout, "MAX_COPIAS", 1000, raising=False)
    with pytest.raises(ErroPdf) as e:
        layout.fixar_paginas(dados)
    assert e.value.codigo == "pdf_complexo"


# ---------------------------------------------------------------------------- conferência do OCR
def _com_figuras(n: int, tamanho: int = 1_000_000, nivel: int = 9, trocar: int | None = None) -> bytes:
    w = _novo(n)
    for i, p in enumerate(w.pages):
        s = _comprimido(b"%03d" % (999 if i == trocar else i) + b"\0" * tamanho, Subtype=_n("/Image"))
        s._data = zlib.compress(zlib.decompress(s._data), nivel)
        p[_n("/Resources")] = _dic(XObject=_dic(Im=w._add_object(s)))
    return _gravar(w)


_LEITURA = {"palavras": 0, "suspeitas": 0, "paginas": []}


def test_conferencia_do_ocr_nao_acumula_imagens_descomprimidas(monkeypatch):
    a, b, c = _com_figuras(20), _com_figuras(20, nivel=1), _com_figuras(20, trocar=7)
    for outro in (a, b):  # as mesmas imagens, com a mesma compressão e com outra
        tracemalloc.start()
        try:
            r = revisao_ocr.conferir(a, outro, _LEITURA, [])
            pico = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert r["estado"] == "conferida" and pico < 12_000_000
    assert revisao_ocr.conferir(a, c, _LEITURA, []) == {"estado": "divergente", "motivo": "a imagem da página 8 mudou."}
    monkeypatch.setattr(revisao_ocr, "MAX_BYTES_IMAGENS", 5_000_000, raising=False)
    assert revisao_ocr.conferir(a, a, _LEITURA, [])["estado"] == "conferida"  # iguais ainda comprimidas: nada a expandir
    assert revisao_ocr.conferir(a, b, _LEITURA, [])["estado"] == "incompleta"


def test_conferencia_do_ocr_nao_ignora_imagens_fundas_nem_passa_do_limite(monkeypatch):
    def fundo(conteudo: bytes) -> bytes:
        w = _novo()
        ref = w._add_object(_comprimido(conteudo, Subtype=_n("/Image")))
        for _ in range(12):
            f = DecodedStreamObject()
            f.set_data(b"")
            f.update(_dic(Subtype=_n("/Form"), Resources=_dic(XObject=_dic(X=ref))))
            ref = w._add_object(f)
        w.pages[0][_n("/Resources")] = _dic(XObject=_dic(X=ref))
        return _gravar(w)

    assert revisao_ocr.conferir(fundo(b"a"), fundo(b"b"), _LEITURA, [])["estado"] == "divergente"
    monkeypatch.setattr(revisao_ocr, "MAX_OBJETOS", 5, raising=False)
    assert revisao_ocr.conferir(fundo(b"a"), fundo(b"a"), _LEITURA, [])["estado"] == "incompleta"


# ---------------------------------------------------------------------------- divisão por tamanho
def _recursos_compartilhados(paginas: int, objetos: int) -> bytes:
    w = _novo(paginas)
    recursos = w._add_object(_dic(Properties=DictionaryObject(
        {_n(f"/P{i}"): w._add_object(_dic(N=NumberObject(i))) for i in range(objetos)})))
    for p in w.pages:
        p[_n("/Resources")] = recursos
    return _gravar(w)


def test_medida_das_paginas_limita_objetos_repetidos(monkeypatch):
    dados = _recursos_compartilhados(30, 200)
    objetos, pesos = divisao._objetos_por_pagina(dados)
    assert len(objetos) == 30 and all(len(o) == 202 for o in objetos) and len(pesos) == 30 + 201
    monkeypatch.setattr(divisao, "MAX_VINCULOS", 5000, raising=False)
    with pytest.raises(ErroPdf) as e:
        divisao.por_tamanho(dados, 1000, lambda c: pytest.fail("não deveria cortar"))
    assert e.value.codigo == "pdf_complexo"


def test_medida_das_paginas_guarda_pouca_memoria():
    dados = _recursos_compartilhados(100, 2000)
    tracemalloc.start()
    try:
        divisao._objetos_por_pagina(dados)
        pico = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert pico < 12_000_000  # 200 mil vínculos: conjuntos por página passariam de 13 MB


# ------------------------------------------------------------------ sobreposição: conteúdo compartilhado por muitas páginas
def test_sobreposicao_tem_teto_de_conteudo_descomprimido(monkeypatch):
    """O mesmo conteúdo grande em muitas páginas é copiado, descomprimido, uma vez por página."""
    w = _novo(6)
    ref = w._add_object(_comprimido(b"q Q\n" * 50_000))   # 200 KB por página
    for p in w.pages:
        p[_n("/Contents")] = ref
    sobre, base = _gravar(w), _gravar(_novo(2))
    assert layout.folhas_de_sobreposicao(base, sobre, True)
    monkeypatch.setattr(layout, "MAX_CONTEUDO", 1_000_000)
    with pytest.raises(ErroPdf) as e:
        layout.folhas_de_sobreposicao(base, sobre, True)
    assert e.value.codigo == "pdf_complexo"
