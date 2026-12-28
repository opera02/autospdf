"""Operações que transformam a página em imagem, em blocos de poucas páginas (ADR 83).

O núcleo guarda na memória a imagem de cada página, sem perda e a 300 pontos por polegada, até o fim do arquivo: 264 páginas
digitalizadas (100 MB) derrubavam um núcleo de 1,4 GB. Contra o núcleo de verdade; o que se conta é o que ele recebe."""

from __future__ import annotations

import base64
import io
import struct
import zipfile

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, BooleanObject, DictionaryObject, NameObject, NumberObject, StreamObject, TextStringObject

from autospdf import blocos, imagem_cor, sinteticos
from autospdf.adaptadores.stirling import Resposta
from imagem_png import png
from test_j_layout import _caixa_escura

P, N = sinteticos.Pagina, NameObject


def _folhas(n: int) -> bytes:
    return sinteticos.montar_pdf([P().texto(72, 760, f"Folha {i} sigilosa", 18).texto(72, 700, "O segredo e 4321", 14) for i in range(1, n + 1)])


def _com_marcadores_e_anexo(pdf: bytes) -> bytes:
    w = PdfWriter(clone_from=io.BytesIO(pdf))
    w.add_outline_item("O segredo da folha 2", 1)
    w.add_attachment("segredo.txt", b"4321")
    w.add_metadata({"/Title": "O segredo"})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


@pytest.fixture()
def recebidos(executor, monkeypatch):
    """Quantas páginas foram ao núcleo em cada chamada que pode virar imagem."""
    executor.executar_pendentes()   # o que outro teste deixou na fila não entra na conta
    lista, original = [], executor.stirling.chamar

    def chamar(endpoint, arquivos, *a, **k):
        if any(x in endpoint for x in ("redact", "flatten", "watermark", "scanner-effect", "replace-invert", "pdf/img", "pdf/cbz", "extract-image")):
            lista.append(len(PdfReader(io.BytesIO(arquivos[0][1])).pages))
        if "replace-invert" in endpoint:
            return Resposta(_inverte(arquivos[0][1]), "application/pdf", 1)
        return original(endpoint, arquivos, *a, **k)

    monkeypatch.setattr(executor.stirling, "chamar", chamar)
    monkeypatch.setattr(blocos, "PAGINAS", 2)
    monkeypatch.setattr(blocos, "PAGINAS_TEXTO", 2)
    return lista


def test_efeito_de_digitalizacao_vai_de_duas_em_duas_paginas(contas, executor, monkeypatch):
    """O núcleo faz até o dobro de páginas que tem de processadores ao mesmo tempo, com várias imagens da folha para cada uma: oito
    páginas digitalizadas esgotavam um Java de 700 MB."""
    foram, ana, original = [], contas["ana"], executor.stirling.chamar
    executor.executar_pendentes()   # o que outro teste deixou na fila não entra na conta
    monkeypatch.setattr(executor.stirling, "chamar", lambda endpoint, arquivos, *a, **k: (
        foram.append(len(PdfReader(io.BytesIO(arquivos[0][1])).pages)), original(endpoint, arquivos, *a, **k))[1])
    vid = ana.enviar("Autos.pdf", _folhas(5)).json()["versao_atual"]["id"]
    _, t = ana.operar("efeito_digitalizacao", [vid], executor)
    assert t["estado"] == "concluido", t["erro"]
    assert foram == [2, 2, 1]


def _pedido_pequeno(executor, monkeypatch) -> None:
    """Daqui em diante o PDF já guardado conta como maior que um pedido."""
    maximo = executor.config.max_resultado_bytes
    monkeypatch.setattr(type(executor.config), "max_upload_bytes", property(lambda _c: 1000))
    monkeypatch.setattr(type(executor.config), "max_resultado_bytes", property(lambda _c: maximo))


def _inverte(pdf: bytes) -> bytes:
    """O que o InvertFullColorStrategy do núcleo faz (nas instalações de verdade; aqui ele não tem o Ghostscript): troca só o conteúdo
    da página, e os recursos de antes continuam nela."""
    w = PdfWriter(clone_from=io.BytesIO(pdf))
    for p in w.pages:
        s = StreamObject()
        s.set_data(bytes(64))
        s.update({N("/Type"): N("/XObject"), N("/Subtype"): N("/Image"), N("/Width"): NumberObject(8), N("/Height"): NumberObject(8),
                  N("/ColorSpace"): N("/DeviceGray"), N("/BitsPerComponent"): NumberObject(8)})
        p["/Resources"][N("/XObject")] = DictionaryObject({N("/Antiga"): w._add_object(s.clone(w, force_duplicate=True)), N("/Im1"): w._add_object(s)})
        c = StreamObject()
        c.set_data(b"q 595 0 0 842 0 0 cm /Im1 Do Q")
        p[N("/Contents")] = w._add_object(c)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _fazer(ana, executor, op: str, pdf: bytes, **parametros) -> tuple[bytes, dict]:
    vid = ana.enviar("Autos.pdf", pdf).json()["versao_atual"]["id"]
    _, t = ana.operar(op, [vid], executor, **parametros)
    assert t["estado"] == "concluido", t["erro"]
    return ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content, t["resultado"]


def _com_tarja(pdf: bytes) -> list[int]:
    """As páginas em que há algo escuro além de onde o texto acaba, até onde a tarja dos testes vai."""
    achadas = []
    for n in range(1, len(PdfReader(io.BytesIO(pdf)).pages) + 1):
        if _caixa_escura(pdf, n)[2] / 595 > 0.58:
            achadas.append(n)
    return achadas


@pytest.mark.parametrize("op, parametros", [
    ("achatar", {"somente_formularios": False}), ("efeito_digitalizacao", {"qualidade": "baixa", "rotacao": "nenhuma"}), ("cores", {"modo": "inverter_tudo"}),
    ("marca_dagua", {"texto": "MINUTA", "rasterizar": True}), ("tarjar_texto", {"termos": "segredo", "rasterizar": True}),
    ("tarjar_regioes", {"regioes": [{"pagina": 4, "x": 0.1, "y": 0.1, "largura": 0.5, "altura": 0.1}]})])
def test_o_nucleo_recebe_poucas_paginas_de_cada_vez(contas, executor, recebidos, op, parametros):
    pdf, _ = _fazer(contas["ana"], executor, op, _folhas(5), **parametros)
    leitor = PdfReader(io.BytesIO(pdf))
    antes = [5] if op == "tarjar_texto" else []   # o texto é tarjado primeiro, no arquivo inteiro: isso não desenha página nenhuma
    assert recebidos == antes + [2, 2, 1] and len(leitor.pages) == 5
    assert all(imagem_cor.imagens_da_pagina(p) == 1 and not p.extract_text().strip() for p in leitor.pages)


def test_inverter_as_cores_mantem_os_marcadores_e_larga_a_pagina_antiga(contas, executor, recebidos):
    pdf, _ = _fazer(contas["ana"], executor, "cores", _com_marcadores_e_anexo(_folhas(5)), modo="inverter_tudo")
    leitor = PdfReader(io.BytesIO(pdf))
    assert [m.title for m in leitor.outline] == ["O segredo da folha 2"] and list(leitor.attachments) == ["segredo.txt"]
    assert leitor.get_destination_page_number(leitor.outline[0]) == 1
    assert all("/Font" not in p["/Resources"] and len(p["/Resources"]["/XObject"]) == 1 for p in leitor.pages)


def test_a_marca_dagua_com_imagem_tambem(contas, executor, recebidos):
    pdf, _ = _fazer(contas["ana"], executor, "marca_dagua_imagem", _folhas(3), imagem="data:image/png;base64," + base64.b64encode(png(80, 40)).decode(), rasterizar=True)
    assert recebidos == [2, 1] and len(PdfReader(io.BytesIO(pdf)).pages) == 3


def _baixar(ana, executor, op: str, pdf: bytes, **parametros) -> tuple[zipfile.ZipFile, dict]:
    vid = ana.enviar("Autos.pdf", pdf).json()["versao_atual"]["id"]
    _, t = ana.operar(op, [vid], executor, **parametros)
    assert t["estado"] == "concluido", t["erro"]
    return zipfile.ZipFile(io.BytesIO(ana.get(f"/api/v1/trabalhos/{t['id']}/arquivo").content)), t["resultado"]


def _faixas(n: int, *repetidas: int) -> bytes:
    """Na folha i, uma imagem de 40 + i pontos de altura; nas `repetidas`, a mesma de 300."""
    return sinteticos.montar_pdf([P(imagens=[(100, 100, 200, 300 if i in repetidas else 40 + i, (10 * i, 0, 0))]) for i in range(1, n + 1)])


def _altura(png_: bytes) -> int:
    return struct.unpack(">I", png_[20:24])[0]


@pytest.mark.parametrize("op, parametros, nomes", [
    ("pdf_para_imagens", {"dpi": 50}, [f"entrada_{i}.png" for i in range(1, 6)]), ("pdf_para_cbz", {"dpi": 50}, [f"page_{i:03d}.png" for i in range(1, 6)])])
def test_as_imagens_das_paginas_saem_com_os_mesmos_nomes(contas, executor, recebidos, monkeypatch, op, parametros, nomes):
    folhas = _folhas(5)
    z, _ = _baixar(contas["ana"], executor, op, folhas, **parametros)
    assert recebidos == [2, 2, 1] and z.namelist() == nomes
    monkeypatch.setattr(blocos, "PAGINAS", 100)
    inteiro, _ = _baixar(contas["ana"], executor, op, folhas, **parametros)
    assert inteiro.namelist() == nomes and [z.read(n) for n in nomes] == [inteiro.read(n) for n in nomes], "cada imagem é a da mesma página"


def test_so_as_paginas_pedidas_viram_imagem(contas, executor, recebidos, monkeypatch):
    folhas = _folhas(9)
    z, _ = _baixar(contas["ana"], executor, "pdf_para_imagens", folhas, dpi=50, paginas="2,5-8")
    assert recebidos == [2, 2, 1]
    monkeypatch.setattr(blocos, "PAGINAS", 100)
    inteiro, _ = _baixar(contas["ana"], executor, "pdf_para_imagens", folhas, dpi=50, paginas="2,5-8")
    assert z.namelist() == inteiro.namelist() and [z.read(n) for n in z.namelist()] == [inteiro.read(n) for n in inteiro.namelist()]


def test_imagens_extraidas_guardam_a_pagina_do_documento_e_nao_se_repetem(contas, executor, recebidos, monkeypatch):
    pdf = _faixas(5, 1, 4)
    z, r = _baixar(contas["ana"], executor, "extrair_imagens", pdf, formato="png")
    assert recebidos == [2, 2, 1] and r["conferencia"]["estado"] == "conferida"
    monkeypatch.setattr(blocos, "PAGINAS", 100)
    inteiro, _ = _baixar(contas["ana"], executor, "extrair_imagens", pdf, formato="png")
    assert z.namelist() == inteiro.namelist() and [z.read(n) for n in z.namelist()] == [inteiro.read(n) for n in inteiro.namelist()]


def test_blocos_sem_imagem_nao_param_a_extracao(contas, executor, recebidos):
    w = PdfWriter()
    for parte in (_folhas(4), _faixas(1)):
        w.append(io.BytesIO(parte))
    b = io.BytesIO()
    w.write(b)
    z, _ = _baixar(contas["ana"], executor, "extrair_imagens", b.getvalue(), formato="png")
    assert recebidos == [2, 2, 1] and z.namelist() == ["pagina-005-imagem-01.png"]


def test_poucas_paginas_continuam_numa_chamada_so(contas, executor, recebidos):
    _fazer(contas["ana"], executor, "achatar", _folhas(2), somente_formularios=False)
    assert recebidos == [2]


def test_a_tarja_cai_na_pagina_certa_do_documento(contas, executor, recebidos):
    area = {"x": 0.1, "y": 0.1, "largura": 0.5, "altura": 0.1}
    pdf, _ = _fazer(contas["ana"], executor, "tarjar_regioes", _folhas(5), regioes=[{"pagina": 1, **area}, {"pagina": 4, **area}])
    assert _com_tarja(pdf) == [1, 4]


def test_em_pdf_grande_so_as_paginas_com_tarja_viram_imagem(contas, executor, recebidos, monkeypatch):
    ana = contas["ana"]
    vid = ana.enviar("Autos.pdf", _com_marcadores_e_anexo(_folhas(6))).json()["versao_atual"]["id"]
    _pedido_pequeno(executor, monkeypatch)
    _, t = ana.operar("tarjar_regioes", [vid], executor, regioes=[{"pagina": n, "x": 0.1, "y": 0.1, "largura": 0.5, "altura": 0.1} for n in (2, 5, 6)])
    assert t["estado"] == "concluido", t["erro"]
    pdf = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    leitor = PdfReader(io.BytesIO(pdf))
    assert recebidos == [2, 1] and [bool(p.extract_text().strip()) for p in leitor.pages] == [True, False, True, True, False, False]
    assert not leitor.outline and not leitor.attachments and "Title" not in str(leitor.metadata), "podem repetir o que foi tarjado"
    assert t["resultado"]["conferencia"]["paginas_em_imagem"] == [2, 5, 6] and t["resultado"]["verificacoes"][0]["estado"] == "sem_indicios"
    assert _com_tarja(pdf) == [2, 5, 6]


def test_tarjar_texto_em_pdf_grande_vai_em_blocos_sem_virar_imagem(contas, executor, recebidos, monkeypatch):
    ana = contas["ana"]
    vid = ana.enviar("Autos.pdf", _com_marcadores_e_anexo(_folhas(5))).json()["versao_atual"]["id"]
    _pedido_pequeno(executor, monkeypatch)
    _, t = ana.operar("tarjar_texto", [vid], executor, termos="segredo")
    assert t["estado"] == "concluido", t["erro"]
    pdf = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    leitor = PdfReader(io.BytesIO(pdf))
    textos = [p.extract_text() for p in leitor.pages]
    assert recebidos == [2, 2, 1] and all(f"Folha {i} sigilosa" in x and "segredo" not in x and "4321" in x for i, x in enumerate(textos, 1))
    assert not leitor.outline and not leitor.attachments and b"segredo" not in pdf


def test_camada_desligada_continua_desligada_depois_da_tarja_em_blocos():
    w = PdfWriter(clone_from=io.BytesIO(_folhas(2)))
    camada = w._add_object(DictionaryObject({N("/Type"): N("/OCG"), N("/Name"): TextStringObject("Rascunho")}))
    for p in w.pages:
        p["/Resources"][N("/Properties")] = DictionaryObject({N("/MC0"): camada})
    w.root_object[N("/OCProperties")] = DictionaryObject({N("/OCGs"): ArrayObject([camada]), N("/D"): DictionaryObject({N("/OFF"): ArrayObject([camada])})})
    b = io.BytesIO()
    w.write(b)
    f = blocos.Folhas(b.getvalue(), 10**9)
    for n in (1, 2):
        f.receber([n], f.bloco([n]))
    r = PdfReader(io.BytesIO(f.terminar()))
    oc = r.root_object["/OCProperties"]
    desligadas = {x.idnum for x in oc["/D"]["/OFF"]}
    assert {p["/Resources"]["/Properties"].raw_get("/MC0").idnum for p in r.pages} == desligadas == {x.idnum for x in oc["/OCGs"]}


def test_resultado_grande_demais_para_antes_de_terminar(contas, executor, recebidos, monkeypatch):
    monkeypatch.setattr(type(executor.config), "max_resultado_bytes", property(lambda _c: 60_000))
    ana = contas["ana"]
    vid = ana.enviar("Autos.pdf", _folhas(9)).json()["versao_atual"]["id"]
    _, t = ana.operar("achatar", [vid], executor, somente_formularios=False)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "resultado_grande" and "vira uma imagem" in t["erro"]["mensagem"]
    assert len(recebidos) < 5


def test_formulario_achatado_como_imagem_nao_deixa_campo_para_tras(contas, executor, recebidos):
    w = PdfWriter(clone_from=io.BytesIO(_folhas(3)))
    w.root_object[N("/AcroForm")] = DictionaryObject({N("/Fields"): ArrayObject(), N("/NeedAppearances"): BooleanObject(True)})
    b = io.BytesIO()
    w.write(b)
    pdf, _ = _fazer(contas["ana"], executor, "achatar", b.getvalue(), somente_formularios=False)
    assert "/AcroForm" not in PdfReader(io.BytesIO(pdf)).root_object
