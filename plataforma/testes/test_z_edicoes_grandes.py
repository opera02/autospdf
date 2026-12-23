"""Edições do PdfCraft em PDF grande: só as páginas do pedido vão para ele, e só o que mudou nelas volta ao original (ADR 83).

O PdfCraft é o de verdade. O “arquivo grande” passa do limite reduzido destes testes (2 MB); o motor abaixo recusa, como o serviço,
o que passar dele, e guarda o que recebeu."""

from __future__ import annotations

import dataclasses
import hashlib
import io
import os
import re

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link, Text
from pypdf.generic import ArrayObject, DictionaryObject, Fit, FloatObject, IndirectObject, NameObject, NumberObject, StreamObject, TextStringObject

from autospdf import capacidade, catalogo, recorte, sinteticos, trabalhos
from autospdf.adaptadores.pdfcraft import PdfCraft
from autospdf.app import criar_app
from conftest import PDFCRAFT, SENHA_ADMIN, TESSERACT, Usuario
from test_v_revisao_ocr import _digitalizar, _posicao, requer_tesseract
from test_z_auditoria_acesso import _conta
from test_z_envio_em_partes import _cap, _concluir, _mandar_tudo

MB = 1024 * 1024
N = NameObject
DAS_SETE = ("ler_ocr", "aplicar_revisao_ocr", "ler_paragrafos", "editar_paragrafos", "anotar", "desenhar", "substituir_texto")
PICOS = [(150, 829), (302, 1305)]   # MB do arquivo e do pico do trabalho inteiro, com 90 MB nas páginas do pedido
FIXAS = {"nota": {"tipo": "nota", "texto": "Conferir"}, "caixa": {"tipo": "caixa_texto", "texto": "Ver folha 3"}}


# ---------------------------------------------------------------------- os PDFs
def _nums(*v):
    return ArrayObject([FloatObject(x) for x in v])


def _fluxo(dados: bytes, **chaves) -> StreamObject:
    s = StreamObject()
    s.set_data(dados)
    s.update({N("/" + k): v for k, v in chaves.items()})
    return s


def _imagem(w, bytes_: int):
    lado = int(bytes_ ** 0.5)
    return w._add_object(_fluxo(os.urandom(lado * lado), Type=N("/XObject"), Subtype=N("/Image"), Width=NumberObject(lado), Height=NumberObject(lado),
                                ColorSpace=N("/DeviceGray"), BitsPerComponent=NumberObject(8)))


def _gravado(w) -> bytes:
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _autos(paginas: int = 8, imagem: int = 420_000) -> bytes:
    """Cada página tem texto e uma imagem que não comprime. A 2 é girada, a 3 tem a caixa deslocada, a 4 herda os recursos do nó
    Pages, a 5 tem um campo, um comentário e um link, e a 6 tem uma camada desligada. Em volta: marcadores, campos, anexo,
    rótulos, destino com nome, camadas e dados do arquivo."""
    w = PdfWriter()
    w.pdf_header = "%PDF-1.6"
    fonte = w._add_object(DictionaryObject({N("/Type"): N("/Font"), N("/Subtype"): N("/Type1"), N("/BaseFont"): N("/Helvetica"),
                                            N("/Encoding"): N("/WinAnsiEncoding")}))
    fontes = w._add_object(DictionaryObject({N("/F1"): fonte}))
    camada = w._add_object(DictionaryObject({N("/Type"): N("/OCG"), N("/Name"): TextStringObject("Rascunho")}))
    for n in range(1, paginas + 1):
        p = w.add_blank_page(595, 842)
        x, y = (100, -50) if n == 3 else (0, 0)
        p[N("/MediaBox")] = _nums(x, y, x + 595, y + 842)
        if n == 2:
            p[N("/Rotate")] = NumberObject(90)
        desenho = f"BT /F1 14 Tf {x + 72} {y + 700} Td (Folha {n} dos autos) Tj 0 -60 Td (O reu alfa mora na rua {n}) Tj ET"
        recursos = {N("/Font"): fontes}
        if n == 4:
            p.pop("/Resources")
        else:
            recursos[N("/XObject")] = DictionaryObject({N("/Im0"): _imagem(w, imagem)})
            desenho += f" q 100 0 0 100 {x + 300} {y + 100} cm /Im0 Do Q"
            if n == 6:
                recursos[N("/Properties")] = DictionaryObject({N("/oc1"): camada})
                desenho += " /OC /oc1 BDC BT /F1 14 Tf 72 500 Td (texto da camada) Tj ET EMC"
            p[N("/Resources")] = DictionaryObject(recursos)
        p[N("/Contents")] = w._add_object(_fluxo(desenho.encode()))
    w._pages.get_object()[N("/Resources")] = DictionaryObject({N("/Font"): fontes})
    if paginas >= 6:
        cinco = w.pages[4]
        visto = _fluxo(b"BT /F1 12 Tf 2 5 Td (campo alfa) Tj ET", Type=N("/XObject"), Subtype=N("/Form"), BBox=_nums(0, 0, 200, 20),
                       Resources=DictionaryObject({N("/Font"): fontes}))
        campo = w._add_object(DictionaryObject({
            N("/Type"): N("/Annot"), N("/Subtype"): N("/Widget"), N("/FT"): N("/Tx"), N("/T"): TextStringObject("nome"), N("/F"): NumberObject(4),
            N("/V"): TextStringObject("campo alfa"), N("/Rect"): _nums(72, 300, 272, 320), N("/P"): cinco.indirect_reference,
            N("/AP"): DictionaryObject({N("/N"): w._add_object(visto)})}))
        cinco[N("/Annots")] = ArrayObject([campo])
        w.root_object[N("/AcroForm")] = DictionaryObject({N("/Fields"): ArrayObject([campo]), N("/DR"): DictionaryObject({N("/Font"): fontes})})
        w.add_annotation(4, Text(rect=(400, 700, 420, 720), text="Comentário antigo"))
        w.add_annotation(4, Link(rect=(10, 10, 60, 30), target_page_index=1))
        w.root_object[N("/OCProperties")] = DictionaryObject({N("/OCGs"): ArrayObject([camada]),
                                                              N("/D"): DictionaryObject({N("/OFF"): ArrayObject([camada])})})
    mae = w.add_outline_item("Inicial", 0)
    w.add_outline_item("Rua", 1, parent=mae, fit=Fit.xyz(10, 700, 1))
    w.add_outline_item("Fim", paginas - 1)
    w.add_named_destination("decisao", 1)
    w.set_page_label(0, 1, style="/r")
    w.add_attachment("prova.bin", os.urandom(900_000))
    w.add_metadata({"/Title": "Autos fictícios", "/Author": "Ana"})
    w.generate_file_identifiers()
    return _gravado(w)


@pytest.fixture(scope="module")
def autos() -> bytes:
    return _autos()


def _retrato(pdf: bytes) -> dict:
    """Tudo o que há no arquivo, por página e fora delas, sem os números dos objetos. Escrito à parte da conferência da plataforma."""
    leitor = PdfReader(io.BytesIO(pdf))
    das_paginas = {p.indirect_reference.idnum: n for n, p in enumerate(leitor.pages, 1)}

    def forma(v, vistos: dict):
        if isinstance(v, IndirectObject):
            if v.idnum in das_paginas:
                return f"página {das_paginas[v.idnum]}"
            if v.idnum in vistos:
                return f"objeto {vistos[v.idnum]}"
            vistos[v.idnum] = len(vistos)
            v = v.get_object()
        if isinstance(v, dict):
            corpo = tuple((k, forma(v.raw_get(k), vistos)) for k in sorted(v) if k != "/Length")
            return (corpo, hashlib.sha256(v._data).hexdigest()) if isinstance(v, StreamObject) else corpo
        if isinstance(v, list):
            return [forma(x, vistos) for x in list.__iter__(v)]
        return round(float(v), 4) if isinstance(v, (int, float)) and not isinstance(v, bool) else repr(v)

    raiz = leitor.trailer["/Root"]
    return {"versao": pdf[:8], "raiz": {k: forma(raiz.raw_get(k), {}) for k in raiz if k != "/Pages"},
            "info": forma(leitor.trailer.raw_get("/Info"), {}), "id": forma(leitor.trailer.raw_get("/ID"), {}),
            "paginas": [{k: forma(p.raw_get(k), {}) for k in p if k != "/Parent"} for p in leitor.pages]}


def _so_mudou(antes: bytes, depois: bytes, paginas, chaves: set[str]) -> None:
    a, d = _retrato(antes), _retrato(depois)
    for parte in ("versao", "raiz", "info", "id"):
        assert a[parte] == d[parte], parte
    assert len(a["paginas"]) == len(d["paginas"])
    for n, (x, y) in enumerate(zip(a["paginas"], d["paginas"]), 1):
        mudaram = {k for k in set(x) | set(y) if x.get(k) != y.get(k)}
        assert mudaram <= (chaves if n in paginas else set()), (n, mudaram)
        assert bool(mudaram) == (n in paginas), n


def _textos(pdf: bytes) -> list[str]:
    return [" ".join(p.extract_text().split()) for p in PdfReader(io.BytesIO(pdf)).pages]


def _em_algum_lugar(pdf: bytes, trecho: bytes) -> bool:
    """O trecho está em algum objeto do arquivo, alcançável ou não?"""
    leitor = PdfReader(io.BytesIO(pdf))
    for numero in {n for tabela in leitor.xref.values() for n in tabela} | set(leitor.xref_objStm):
        o = leitor.get_object(numero)
        if isinstance(o, StreamObject) and o.get("/Subtype") != "/Image" and trecho in o.get_data():
            return True
    return trecho in pdf


def _anotacoes(pdf: bytes, pagina: int) -> list[dict]:
    return [a.get_object() for a in PdfReader(io.BytesIO(pdf)).pages[pagina - 1].get("/Annots", [])]


# ---------------------------------------------------------------------- a plataforma, com o limite reduzido
class Motor:
    """O PdfCraft no lugar do serviço: guarda o que recebeu e recusa o que o serviço recusaria."""

    def __init__(self, pdfcraft: PdfCraft, maximo: int) -> None:
        self._pdfcraft, self._maximo, self.recebidos, self.estragar = pdfcraft, maximo, [], None

    def __getattr__(self, nome):
        def chamar(dados, *a, **k):
            assert len(dados) <= self._maximo, f"{nome} mandou {len(dados)} bytes ao serviço"
            self.recebidos.append((nome, dados))
            r = getattr(self._pdfcraft, nome)(dados, *a, **k)
            return self.estragar(r) if self.estragar else r
        return chamar


@pytest.fixture(scope="module")
def cfg(config):
    return dataclasses.replace(config, max_upload_mb=2, max_arquivo_mb=12, pdfcraft_modo="servico")


@pytest.fixture(scope="module")
def app_grande(cfg):
    a = criar_app(cfg, iniciar_trabalhadores=False)
    with TestClient(a):
        yield a


@pytest.fixture(scope="module")
def e(app_grande):
    return app_grande.state.st["e"]


@pytest.fixture()
def motor(e, cfg, monkeypatch):
    m = Motor(PdfCraft(PDFCRAFT, cfg.dir_temp, 60, 1024, tesseract=TESSERACT), 2 * MB)
    monkeypatch.setattr(e, "verificador", m)
    return m


@pytest.fixture()
def ex(e, motor):
    return e.executor()


@pytest.fixture(scope="module")
def ana(app_grande):
    return _conta(app_grande, Usuario(app_grande, "admin@teste.local", SENHA_ADMIN), "ana")


def _subir(u, dados: bytes) -> str:
    assert len(dados) > 2 * MB
    return _concluir(u, _mandar_tudo(u, dados))["resultado"]["versao_atual"]["id"]


def _operar(u, ex, op: str, vid: str, **p) -> dict:
    r, t = u.operar(op, [vid], ex, **p)
    assert r.status_code == 202, r.text
    return t


def _saida(u, t) -> bytes:
    assert t["estado"] == "concluido", t["erro"]
    return u.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content


def _relatorio(u, t) -> dict:
    assert t["estado"] == "concluido", t["erro"]
    return u.get(f"/api/v1/trabalhos/{t['id']}/relatorio").json()


def _direto(ex, op: str, dados: bytes, **params):
    """A operação sem a fila: só o que interessa quando a pergunta é sobre o PDF."""
    saidas, conf = ex._editar_pagina(catalogo.OPERACOES[op], {"documento_nome": "Autos.pdf"}, dados,
                                     catalogo.validar_parametros(catalogo.OPERACOES[op], params))
    return saidas[0].dados, conf


# ---------------------------------------------------------------------- o que cabe
def test_as_sete_aceitam_arquivo_grande_com_a_memoria_recomendada(config):
    c = _cap(config, pdfcraft_modo="servico")
    for op in DAS_SETE:
        assert capacidade.maximo_mb(c, op) == 600, op
        assert capacidade.inteiro_mb(c, op) == 95, op   # até aqui o arquivo vai inteiro, como antes


def test_pouca_memoria_reduz_o_limite_das_sete(config):
    c = _cap(config, pdfcraft_modo="servico", memoria_trabalhador_mb=2048)
    for op in DAS_SETE:
        assert 300 <= capacidade.maximo_mb(c, op) < 600, op
        assert capacidade.maximo_mb(dataclasses.replace(c, memoria_trabalhador_mb=512), op) < 95, op
        # quem aceita páginas de até 300 MB não tem, com a mesma memória, lugar para um arquivo maior que isso em volta delas
        assert capacidade.maximo_mb(dataclasses.replace(c, max_upload_mb=300), op) == 300, op


def test_o_lugar_na_memoria_conta_as_copias_do_caminho_por_paginas(config):
    c, op = _cap(config, pdfcraft_modo="servico"), catalogo.OPERACOES["editar_paragrafos"]
    menor, maior = (capacidade.parte_da_memoria(c, op, mb * MB) for mb in (95, 96))
    assert maior > menor * 1.1
    for arquivo_mb, pico_mb in PICOS:
        assert pico_mb / 4096 < capacidade.parte_da_memoria(c, op, arquivo_mb * MB) < 1


@pytest.mark.parametrize("arquivo_mb, pico_mb", PICOS)
def test_a_conta_tem_folga_sobre_o_pico_medido(config, arquivo_mb, pico_mb):
    c = _cap(config, pdfcraft_modo="servico", memoria_trabalhador_mb=int(pico_mb * 1.15))
    for op in DAS_SETE:
        assert capacidade.maximo_mb(c, op) < arquivo_mb, op


# ---------------------------------------------------------------------- editar parágrafos
def test_editar_paragrafos_de_paginas_separadas(ana, ex, motor, autos):
    """Primeira, última, girada, deslocada e a que herda os recursos: cada uma muda sozinha, e o resto fica como estava."""
    vid = _subir(ana, autos)
    t = _operar(ana, ex, "ler_paragrafos", vid, paginas="1-4,8")
    lida = _relatorio(ana, t)
    assert [p["pagina"] for p in lida["paginas"]] == [1, 2, 3, 4, 8] and lida["paginas_pedidas"] == "1-4,8"
    assert [p["paragrafos"][0]["texto"] for p in lida["paginas"]] == [f"Folha {n} dos autos" for n in (1, 2, 3, 4, 8)]
    assert [(p["largura"], p["altura"], p["rotacao"]) for p in lida["paginas"][:3]] == [(595, 842, 0), (842, 595, 90), (595, 842, 0)]
    edicoes = [{"pagina": 1, "paragrafo": 2, "texto": "Texto novo da primeira"}, {"pagina": 2, "paragrafo": 1, "dx": 20, "dy": 10},
               {"pagina": 3, "paragrafo": 2, "texto": ""}, {"pagina": 4, "paragrafo": 1, "texto": "Folha quatro", "fonte": "times", "negrito": True},
               {"pagina": 8, "paragrafo": 2, "texto": "Texto novo da última"}]
    t = _operar(ana, ex, "editar_paragrafos", vid, leitura=t["id"], edicoes=edicoes)
    novo = _saida(ana, t)
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["paginas_editadas"] == [1, 2, 3, 4, 8] and conf["paginas"] == 8, conf
    _so_mudou(autos, novo, (1, 2, 3, 4, 8), {"/Contents", "/Resources"})
    textos = _textos(novo)
    assert textos[0] == "Folha 1 dos autos Texto novo da primeira" and textos[2] == "Folha 3 dos autos"
    assert textos[3] == "Folha quatro O reu alfa mora na rua 4" and textos[7] == "Folha 8 dos autos Texto novo da última"
    for apagado in (b"rua 1)", b"rua 3)", b"rua 8)"):   # o texto trocado não fica escondido no arquivo
        assert _em_algum_lugar(autos, apagado) and not _em_algum_lugar(novo, apagado), apagado
    assert len(novo) < len(autos) + 20_000   # imagens e fontes não foram duplicadas
    assert [nome for nome, _ in motor.recebidos] == ["ler_paragrafos", "editar_paragrafos"]
    assert len(motor._pdfcraft.texto_por_pagina(novo)) == 8   # abre no PdfCraft


def test_leitura_que_mudou_e_erro_do_componente_falam_da_pagina_do_documento(ana, ex, motor, autos):
    vid = _subir(ana, autos)
    lida = _operar(ana, ex, "ler_paragrafos", vid, paginas="7-8")
    motor.estragar = lambda r: (r[0], {**r[1], "paginas": [{**p, "depois": []} for p in r[1]["paginas"]]})
    t = _operar(ana, ex, "editar_paragrafos", vid, leitura=lida["id"], edicoes=[{"pagina": 8, "paragrafo": 1, "texto": "Outra"}])
    assert t["erro"]["codigo"] == "conferencia_divergente" and "página 8" in t["erro"]["mensagem"], t["erro"]
    motor.estragar = None
    t = _operar(ana, ex, "editar_paragrafos", vid, leitura=lida["id"], edicoes=[{"pagina": 8, "paragrafo": 1, "texto": "漢字 sem fonte"}])
    assert t["estado"] == "falhou" and "da página 8" in t["erro"]["mensagem"] and "página 2" not in t["erro"]["mensagem"], t["erro"]


# ---------------------------------------------------------------------- substituir texto
def test_substituir_so_nas_paginas_informadas(ex, motor, autos):
    novo, conf = _direto(ex, "substituir_texto", autos, procurar="alfa", substituir="Bruno", paginas="2-3,5")
    assert conf["estado"] == "conferida" and conf["paginas"] == [2, 3, 5] and conf["substituidos"] == 3
    assert conf["ignorados"] == {"not_editable": 1}   # o do campo de formulário: o mesmo aviso de quando o arquivo vai inteiro
    _so_mudou(autos, novo, (2, 3, 5), {"/Contents"})
    assert ["Bruno" in t for t in _textos(novo)] == [False, True, True, False, True, False, False, False]
    assert not _em_algum_lugar(novo, b"alfa mora na rua 5")


def test_substituir_onde_nada_muda_em_uma_das_paginas(ex, autos):
    novo, conf = _direto(ex, "substituir_texto", autos, procurar="rua 8", substituir="rua oito", paginas="1,8")
    assert conf["paginas"] == [8]
    _so_mudou(autos, novo, (8,), {"/Contents"})


def test_camada_desligada_continua_desligada(ex, autos):
    novo, _ = _direto(ex, "substituir_texto", autos, procurar="alfa", substituir="Bruno", paginas="6")
    _so_mudou(autos, novo, (6,), {"/Contents"})
    q = PdfReader(io.BytesIO(novo))
    assert q.pages[5]["/Resources"]["/Properties"].raw_get("/oc1") == q.trailer["/Root"]["/OCProperties"]["/D"]["/OFF"][0].indirect_reference


@pytest.mark.parametrize("op, params", [("substituir_texto", {"procurar": "alfa", "substituir": "x"}), ("anotar", {"tipo": "destacar", "procurar": "alfa"})])
def test_sem_paginas_o_documento_inteiro_nao_cabe_e_a_recusa_diz_o_que_fazer(ex, motor, autos, op, params):
    with pytest.raises(trabalhos.ErroTrabalho) as erro:
        _direto(ex, op, autos, **params)
    assert erro.value.codigo == "paginas_grandes" and "2 MB" in erro.value.mensagem and "menos páginas" in erro.value.mensagem
    assert motor.recebidos == []


def test_sem_paginas_quando_as_paginas_cabem_vale_para_todas(ex):
    """O peso está no anexo: as páginas todas cabem, então não é preciso informar nada."""
    w = PdfWriter(clone_from=io.BytesIO(_autos(3, 10_000)))
    w.add_attachment("video.bin", os.urandom(2 * MB))
    dados = _gravado(w)
    novo, conf = _direto(ex, "substituir_texto", dados, procurar="alfa", substituir="Bruno")
    assert conf["paginas"] == [1, 2, 3]
    _so_mudou(dados, novo, (1, 2, 3), {"/Contents"})


def test_pagina_que_sozinha_nao_cabe(ex):
    with pytest.raises(trabalhos.ErroTrabalho) as erro:
        _direto(ex, "substituir_texto", _autos(2, 2 * MB + 100_000), procurar="alfa", substituir="x", paginas="2")
    assert erro.value.codigo == "paginas_grandes" and "página 2" in erro.value.mensagem and "Comprim" in erro.value.mensagem


# ---------------------------------------------------------------------- anotar e desenhar
def test_destacar_em_paginas_separadas(ex, autos):
    novo, conf = _direto(ex, "anotar", autos, tipo="destacar", procurar="alfa", paginas="3,8", texto="Conferir")
    assert conf["estado"] == "conferida" and conf["paginas"] == [3, 8] and conf["anotacoes_novas"] == 2, conf
    _so_mudou(autos, novo, (3, 8), {"/Annots"})
    q = PdfReader(io.BytesIO(novo))
    for n in (3, 8):
        (a,) = [x for x in _anotacoes(novo, n) if x["/Subtype"] == "/Highlight"]
        pg = next(p for p in q.pages if p.indirect_reference.idnum == a.raw_get("/P").idnum)
        assert q.get_page_number(pg) == n - 1
    x0, y0, _, _ = (float(v) for v in _anotacoes(novo, 3)[0]["/Rect"])
    assert x0 > 172 and 580 < y0 < 600   # a caixa da página 3 começa em (100, -50)


@pytest.mark.parametrize("qual", sorted(FIXAS))
def test_nota_e_caixa_na_pagina_que_ja_tem_campo_comentario_e_link(ex, autos, qual):
    area = {"x": 0.2, "y": 0.2, "largura": 0.3, "altura": 0.1}
    novo, conf = _direto(ex, "anotar", autos, areas=[{**area, "pagina": 5}, {**area, "pagina": 1}], **FIXAS[qual])
    assert conf["estado"] == "conferida" and conf["paginas"] == [1, 5]
    _so_mudou(autos, novo, (1, 5), {"/Annots"})
    antes, depois = _anotacoes(autos, 5), _anotacoes(novo, 5)
    assert [a["/Subtype"] for a in depois[:3]] == [a["/Subtype"] for a in antes] == ["/Widget", "/Text", "/Link"]
    assert _retrato(autos)["paginas"][4]["/Annots"] == _retrato(novo)["paginas"][4]["/Annots"][:3]
    q = PdfReader(io.BytesIO(novo))
    lista = q.pages[4]["/Annots"]
    nova = lista[3].get_object()
    assert nova.raw_get("/P").idnum == q.pages[4].indirect_reference.idnum
    if qual == "nota":   # a janela do comentário aponta para ele, e ele para ela
        assert nova.raw_get("/Popup").idnum == list.__getitem__(lista, 4).idnum
        assert nova["/Popup"].raw_get("/Parent").idnum == list.__getitem__(lista, 3).idnum
    campos = q.trailer["/Root"]["/AcroForm"]["/Fields"]
    assert list.__getitem__(campos, 0).idnum == list.__getitem__(lista, 0).idnum   # o campo do formulário é o mesmo da página


def test_desenhar_na_girada_na_ultima_e_carimbo(ex, autos):
    linha = {"tipo": "linha", "cor": "#1565C0", "espessura": 2, "pontos": [[0.1, 0.4], [0.5, 0.4]]}
    novo, conf = _direto(ex, "desenhar", autos, desenhos=[{**linha, "pagina": 2}, {**linha, "pagina": 8, "comentario": "Ver"}, {**linha, "pagina": 8},
                                                          {"tipo": "carimbo", "pagina": 8, "modelo": "confidencial", "x": 0.5, "y": 0.1, "largura": 0.3}])
    assert conf["estado"] == "conferida" and conf["paginas"] == [2, 8] and conf["anotacoes_novas"] == 4, conf
    _so_mudou(autos, novo, (2, 8), {"/Annots"})
    assert [a["/Subtype"] for a in _anotacoes(novo, 8) if a["/Subtype"] != "/Popup"] == ["/Line", "/Line", "/Stamp"]


def test_edicao_em_cima_de_edicao(ex, autos):
    """A saída de uma é a entrada da outra, como numa sequência: nada se acumula nem se perde."""
    um, _ = _direto(ex, "anotar", autos, tipo="destacar", procurar="alfa", paginas="7")
    dois, _ = _direto(ex, "anotar", um, tipo="sublinhar", procurar="mora", paginas="7")
    tres, _ = _direto(ex, "substituir_texto", dois, procurar="Folha", substituir="Fl.", paginas="7")
    assert [a["/Subtype"] for a in _anotacoes(tres, 7)] == ["/Highlight", "/Underline"]
    _so_mudou(autos, tres, (7,), {"/Annots", "/Contents"})


# ---------------------------------------------------------------------- revisão de OCR
@requer_tesseract
def test_revisar_o_ocr_de_paginas_de_um_arquivo_grande(ana, ex, motor):
    w = PdfWriter(clone_from=io.BytesIO(_autos(6)))
    w.append(io.BytesIO(_digitalizar(sinteticos.peticao())))
    dados = _gravado(w)
    vid = _subir(ana, dados)
    t = _operar(ana, ex, "ler_ocr", vid, idioma="pt", paginas="1,7-8")
    lida = _relatorio(ana, t)
    assert [(p["pagina"], bool(p.get("pulada"))) for p in lida["paginas"]] == [(1, True), (7, False), (8, False)]
    oito = lida["paginas"][2]
    onde = _posicao(oito, "juntada")
    t = _operar(ana, ex, "aplicar_revisao_ocr", vid, leitura=t["id"], correcoes=[{"pagina": 8, "palavra": onde, "texto": "JUNTADA-OK"}])
    novo = _saida(ana, t)
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["corrigidas"] == 1 and conf["paginas"] == 8 and conf["paginas_com_texto"] == 2, conf
    _so_mudou(dados, novo, (7, 8), {"/Contents", "/Resources"})
    textos = _textos(novo)
    assert "JUNTADA-OK" in textos[7] and "juntada" not in textos[7] and "fictício" in textos[6] and "JUNTADA" not in textos[6]
    assert len(novo) < len(dados) + 30_000


# ---------------------------------------------------------------------- PDF assinado
def test_pdf_assinado_continua_pedindo_a_confirmacao(ana, ex, autos):
    w = PdfWriter(clone_from=io.BytesIO(autos))
    w.root_object["/AcroForm"]["/Fields"].append(w._add_object(DictionaryObject({
        N("/FT"): N("/Sig"), N("/T"): TextStringObject("Assinatura"), N("/V"): w._add_object(DictionaryObject({
            N("/Type"): N("/Sig"), N("/Filter"): N("/Adobe.PPKLite"), N("/SubFilter"): N("/adbe.pkcs7.detached"),
            N("/ByteRange"): _nums(0, 0, 0, 0), N("/Contents"): TextStringObject("xx")}))})))
    dados = _gravado(w)
    vid = _subir(ana, dados)
    pedido = {"tipo": "destacar", "procurar": "alfa", "paginas": "1"}
    r, _ = ana.operar("anotar", [vid], ex, **pedido)
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao"
    novo = _saida(ana, _operar(ana, ex, "anotar", vid, **pedido, confirmar_alteracao_assinado=True))
    _so_mudou(dados, novo, (1,), {"/Annots"})


def test_pdf_pequeno_com_assinatura_de_verdade_tambem_e_editado_depois_do_aceite(ana, ex, tmp_path):
    """O PdfCraft não regrava um PDF assinado. O aviso promete que a edição será feita: só as páginas vão para ele."""
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers

    from test_e_assinatura import gerar_p12
    (tmp_path / "a.p12").write_bytes(gerar_p12("Teste", "segredo"))
    dados = _autos(3, 60_000)
    assert len(dados) < 2 * 1024 * 1024
    w = IncrementalPdfFileWriter(io.BytesIO(dados), strict=False)
    assinado = signers.sign_pdf(w, signers.PdfSignatureMetadata(field_name="Assinatura"),
                                signer=signers.SimpleSigner.load_pkcs12(tmp_path / "a.p12", passphrase=b"segredo")).getvalue()
    vid = ana.enviar("Autos.pdf", assinado).json()["versao_atual"]["id"]
    for op, pedido, chaves in (("anotar", {"tipo": "destacar", "procurar": "alfa", "paginas": "1"}, {"/Annots"}),
                               ("substituir_texto", {"procurar": "alfa", "substituir": "beta", "paginas": "1"}, {"/Contents", "/Resources"})):
        assert ana.operar(op, [vid], ex, **pedido)[0].status_code == 409
        novo = _saida(ana, _operar(ana, ex, op, vid, **pedido, confirmar_alteracao_assinado=True, destino="novo_documento"))
        _so_mudou(assinado, novo, (1,), chaves)


# ---------------------------------------------------------------------- o que não dá para fazer com fidelidade é recusado
def test_pagina_repetida_no_arquivo_e_recusada(ex, motor, autos):
    w = PdfWriter(clone_from=io.BytesIO(autos))
    arvore = w._pages.get_object()
    arvore["/Kids"].append(list.__getitem__(arvore["/Kids"], 0))
    arvore[N("/Count")] = NumberObject(9)
    dados = _gravado(w)
    with pytest.raises(trabalhos.ErroTrabalho) as erro:
        _direto(ex, "substituir_texto", dados, procurar="alfa", substituir="x", paginas="1")
    assert erro.value.codigo == "paginas_nao_separam" and "página 1" in erro.value.mensagem
    novo, _ = _direto(ex, "substituir_texto", dados, procurar="alfa", substituir="x", paginas="2")   # a repetição não atrapalha as outras
    _so_mudou(dados, novo, (2,), {"/Contents"})


def test_pdf_protegido_e_recusado(autos):
    w = PdfWriter(clone_from=io.BytesIO(autos))
    w.encrypt("", "dono", algorithm="AES-256")
    with pytest.raises(recorte.Recusado) as erro:
        recorte.Recorte(_gravado(w), [1], 2 * MB)
    assert erro.value.codigo == "arquivo_cifrado"


def _mexer(como):
    """O resultado do componente com um defeito a mais."""
    def f(r):
        w = PdfWriter(clone_from=io.BytesIO(r[0]))
        como(w)
        return _gravado(w), r[1]
    return f


def _trocar_conteudo(w, indice: int) -> None:
    w.pages[indice][N("/Contents")] = w._add_object(_fluxo(b"BT /F1 14 Tf 72 700 Td (Folha 1 dos autos) Tj 0 -60 Td (O reu alfa mora na rua 1) Tj ET"))


@pytest.mark.parametrize("nome, estrago", {
    "conteúdo com o mesmo texto, sem a imagem": lambda w: _trocar_conteudo(w, 0),
    "caixa": lambda w: w.pages[0].__setitem__(N("/CropBox"), _nums(0, 0, 100, 100)),
    "página a mais": lambda w: w.add_blank_page(10, 10),
    "anotação trocada de lugar": lambda w: w.pages[1]["/Annots"].reverse(),
    "programa na raiz": lambda w: w.root_object.__setitem__(N("/OpenAction"), DictionaryObject({N("/S"): N("/JavaScript"), N("/JS"): TextStringObject("x")})),
    "destino escondido na nova": lambda w: w.pages[1]["/Annots"][-1].get_object().__setitem__(N("/Dest"), ArrayObject([w.pages[0].indirect_reference, N("/Fit")])),
}.items(), ids=lambda v: v if isinstance(v, str) else "")
def test_mudanca_que_ninguem_pediu_descarta_o_resultado(ex, motor, autos, nome, estrago):
    motor.estragar = _mexer(estrago)
    with pytest.raises(trabalhos.ErroTrabalho) as erro:
        _direto(ex, "anotar", autos, tipo="destacar", procurar="O reu", paginas="1,5")
    assert erro.value.codigo == "conferencia_divergente", erro.value.mensagem


def test_o_arquivo_montado_e_conferido_contra_o_original(ex, autos, monkeypatch):
    """Se a montagem errar (aqui, some o anexo), a conferência, que relê os dois arquivos, percebe."""
    gravar = recorte.gravar

    def com_defeito(w):
        w.root_object["/Names"].pop("/EmbeddedFiles", None)
        return gravar(w)

    r = recorte.Recorte(autos, [1], 2 * MB)
    monkeypatch.setattr(recorte, "gravar", com_defeito)
    with pytest.raises(recorte.Recusado) as erro:
        r.devolver(r.pdf, conteudo=True)
    assert erro.value.codigo == "conferencia_divergente"


# ---------------------------------------------------------------------- abaixo do limite nada muda
def test_arquivo_que_cabe_inteiro_vai_inteiro(ex, motor):
    dados = _autos(3, 50_000)
    assert len(dados) < 2 * MB
    _direto(ex, "anotar", dados, tipo="destacar", procurar="alfa", paginas="2")
    _direto(ex, "substituir_texto", dados, procurar="alfa", substituir="x")
    assert all(d is dados for _, d in motor.recebidos) and len(motor.recebidos) == 2


def test_o_recorte_e_do_tamanho_do_pedido(ex, motor, autos):
    _direto(ex, "anotar", autos, tipo="destacar", procurar="alfa", paginas="2,7")
    ((_, mandado),) = motor.recebidos
    assert 800_000 < len(mandado) < 900_000 and len(PdfReader(io.BytesIO(mandado)).pages) == 2
    assert not re.search(rb"prova\.bin|Autos fict", mandado)   # anexo e dados do arquivo não saem do trabalhador
