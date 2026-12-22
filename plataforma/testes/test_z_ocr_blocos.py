"""OCR de arquivos grandes em blocos de páginas (ADR 77).

Um PDF digitalizado de 400 páginas numa chamada só derrubava o núcleo: os arquivos de trabalho de todas as páginas ficam no
/tmp dele, que é memória. Aqui o núcleo é simulado e faz com cada página o que o OCRmyPDF faz: põe a camada de texto por cima
dela, ou troca a página por uma imagem (forçar OCR e endireitar). O OCR de verdade é conferido por scripts/verificar_funcoes.py."""

from __future__ import annotations

import io
import re
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, NumberObject, StreamObject, TextStringObject

from autospdf import ocr_blocos, trabalhos
from autospdf.adaptadores.stirling import ErroNucleo, Resposta, Stirling
from test_z_auditoria_acesso import _conta
from test_z_auditoria_limites import fila_limpa  # noqa: F401 (fixture)

RAIZ = Path(__file__).resolve().parents[2]
N = NameObject


def _nums(*v):
    return ArrayObject([FloatObject(x) for x in v])


def _fluxo(dados: bytes, **chaves) -> StreamObject:
    s = StreamObject()
    s.set_data(dados)
    s.update({N("/" + k): v for k, v in chaves.items()})
    return s


def _digitalizado(n: int, com_texto=(), girada: int | None = None) -> bytes:
    """n páginas; cada uma é uma imagem cujos dois primeiros pixels guardam o número dela. As de `com_texto` já têm texto."""
    w = PdfWriter()
    fonte = w._add_object(DictionaryObject({N("/Type"): N("/Font"), N("/Subtype"): N("/Type1"), N("/BaseFont"): N("/Helvetica")}))
    for i in range(1, n + 1):
        p = w.add_blank_page(600, 800)
        if i in com_texto:
            p[N("/Resources")] = DictionaryObject({N("/Font"): DictionaryObject({N("/F1"): fonte})})
            p[N("/Contents")] = w._add_object(_fluxo(b"BT /F1 12 Tf 50 700 Td (nativa %d) Tj ET" % i))
            continue
        im = _fluxo(bytes([i // 256, i % 256]) + bytes(62), Type=N("/XObject"), Subtype=N("/Image"), Width=NumberObject(8), Height=NumberObject(8),
                    ColorSpace=N("/DeviceGray"), BitsPerComponent=NumberObject(8))
        p[N("/Resources")] = DictionaryObject({N("/XObject"): DictionaryObject({N("/Im0"): w._add_object(im)})})
        p[N("/Contents")] = w._add_object(_fluxo(b"q 600 0 0 800 0 0 cm /Im0 Do Q"))
        if i == girada:
            p[N("/Rotate")] = NumberObject(90)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _camada(w: PdfWriter, texto: str):
    fonte = DictionaryObject({N("/Type"): N("/Font"), N("/Subtype"): N("/Type1"), N("/BaseFont"): N("/Helvetica")})
    return w._add_object(_fluxo(f"BT 3 Tr /F1 12 Tf 50 700 Td ({texto}) Tj ET".encode(), Type=N("/XObject"), Subtype=N("/Form"), BBox=_nums(0, 0, 800, 800),
                                Resources=DictionaryObject({N("/Font"): DictionaryObject({N("/F1"): fonte})})))


def _numero(pagina) -> int:
    d = pagina["/Resources"]["/XObject"]["/Im0"].get_object()._data
    return d[0] * 256 + d[1]


def _ocr_falso(dados: bytes, forcar: bool = False, ilegiveis=()) -> bytes:
    w = PdfWriter(clone_from=io.BytesIO(dados))
    for i, p in enumerate(w.pages):
        nativa = "/Font" in p["/Resources"]
        if nativa and not forcar:
            continue
        nome, numero = f"/OCR-{i}abc", 0 if nativa else _numero(p)
        if numero in ilegiveis:
            continue
        if not forcar:
            p["/Resources"]["/XObject"][N(nome)] = _camada(w, f"lida {numero}")
            p[N("/Contents")] = w._add_object(_fluxo(b"q " + nome.encode() + b" Do Q " + p.get_contents().get_data()))
            continue
        # como o Page.emplace do OCRmyPDF: some tudo o que era da página, menos o pai; os links são recolocados na posição nova
        giro, larg, alt = int(p.get("/Rotate", 0)), 600.0, 800.0
        links = [a.get_object() for a in p.get("/Annots", []) if a.get_object()["/Subtype"] == "/Link"]
        for k in [k for k in p if k != "/Parent"]:
            del p[k]
        p.update({N("/Type"): N("/Page"), N("/MediaBox"): _nums(0, 0, *((alt, larg) if giro else (larg, alt))), N("/Rotate"): NumberObject(0)})
        im = w._add_object(_fluxo(bytes([255]) * 64, Type=N("/XObject"), Subtype=N("/Image"), Width=NumberObject(8), Height=NumberObject(8),
                                  ColorSpace=N("/DeviceGray"), BitsPerComponent=NumberObject(8)))
        p[N("/Resources")] = DictionaryObject({N("/XObject"): DictionaryObject({N("/Im0"): im, N(nome): _camada(w, f"lida {numero}")})})
        p[N("/Contents")] = w._add_object(_fluxo(b"q " + nome.encode() + b" Do Q q 600 0 0 800 0 0 cm /Im0 Do Q"))
        for a in links:
            x0, y0, x1, y1 = (float(v) for v in a["/Rect"])
            a[N("/Rect")] = _nums(y0, larg - x1, y1, larg - x0) if giro else _nums(x0, y0, x1, y1)
        if links:
            p[N("/Annots")] = ArrayObject([w._add_object(a) if a.indirect_reference is None else a.indirect_reference for a in links])
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


class NucleoFalso:
    def __init__(self, forcar=False, ao_chamar=None, ilegiveis=()):
        self.enviados, self.forcar, self.ao_chamar, self.ilegiveis = [], forcar, ao_chamar, ilegiveis

    def chamar(self, endpoint, arquivos, campos=None, timeout_s=None, **_):
        assert endpoint == "/api/v1/misc/ocr-pdf"
        self.enviados.append(arquivos[0][1])
        if self.ao_chamar:
            self.ao_chamar(len(self.enviados))
        return Resposta(_ocr_falso(arquivos[0][1], self.forcar, self.ilegiveis), "application/pdf", 1)

    def paginas(self):
        return [len(PdfReader(io.BytesIO(d)).pages) for d in self.enviados]


def _em_blocos(dados: bytes, **k) -> tuple[PdfReader, NucleoFalso]:
    nucleo, b = NucleoFalso(**k), ocr_blocos.Blocos(dados)
    for inicio in range(0, b.total, ocr_blocos.PAGINAS_POR_BLOCO):
        b.receber(inicio, nucleo.chamar("/api/v1/misc/ocr-pdf", [("e.pdf", b.bloco(inicio))]).conteudo)
    return PdfReader(io.BytesIO(b.terminar())), nucleo


def _anotada(dados: bytes) -> bytes:
    """Na página 2: carimbo visível, link para a página 45, nota oculta e campo de formulário. Mais marcadores, anexo e título."""
    w = PdfWriter(clone_from=io.BytesIO(dados))
    ap = w._add_object(_fluxo(b"1 0 0 rg 0 0 100 40 re f", Type=N("/XObject"), Subtype=N("/Form"), BBox=_nums(0, 0, 100, 40)))

    def anotacao(tipo, rect, bandeiras=4, **extra):
        return DictionaryObject({N("/Type"): N("/Annot"), N("/Subtype"): N(tipo), N("/Rect"): _nums(*rect), N("/F"): NumberObject(bandeiras),
                                 N("/AP"): DictionaryObject({N("/N"): ap}), **{N("/" + k): v for k, v in extra.items()}})

    w.add_annotation(1, anotacao("/Stamp", (300, 700, 400, 740)))
    w.add_annotation(1, Link(rect=(50, 60, 200, 100), target_page_index=44))
    w.add_annotation(1, anotacao("/Text", (10, 20, 30, 50), bandeiras=2))
    campo = w.add_annotation(1, anotacao("/Widget", (300, 100, 400, 120), FT=N("/Tx"), T=TextStringObject("nome"), V=TextStringObject("Ana")))
    w._root_object[N("/AcroForm")] = DictionaryObject({N("/Fields"): ArrayObject([campo.indirect_reference])})
    w.add_outline_item(title="Sentença", page_number=44)
    w.add_attachment("prova.txt", b"conteudo do anexo")
    w.add_metadata({"/Title": "Autos"})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


# ------------------------------------------------------------------ separar e juntar
def test_cada_pagina_volta_para_o_seu_lugar_com_o_texto_lido():
    original = _digitalizado(45, com_texto=(3, 41))
    r, nucleo = _em_blocos(original)
    assert nucleo.paginas() == [20, 20, 5]
    textos = [p.extract_text().strip() for p in r.pages]
    assert textos == [f"nativa {i}" if i in (3, 41) else f"lida {i}" for i in range(1, 46)]
    assert [_numero(p) for i, p in enumerate(r.pages, 1) if i not in (3, 41)] == [i for i in range(1, 46) if i not in (3, 41)]


def test_marcadores_anexos_campos_e_links_continuam():
    r, _ = _em_blocos(_anotada(_digitalizado(45)))
    assert [(o.title, r.get_destination_page_number(o)) for o in r.outline] == [("Sentença", 44)]
    assert r.attachments["prova.txt"] == [b"conteudo do anexo"] and r.metadata.title == "Autos"
    assert r.get_fields()["nome"].value == "Ana"
    anots = [a.get_object() for a in r.pages[1]["/Annots"]]
    assert [a["/Subtype"] for a in anots] == ["/Stamp", "/Link", "/Text", "/Widget"]
    assert anots[1]["/Dest"][0].get_object() == r.pages[44].get_object() and not r.pages[0].get("/Annots")


def test_o_bloco_leva_so_as_paginas_dele():
    """Um link ou um campo não pode arrastar o documento inteiro para dentro do bloco."""
    b = ocr_blocos.Blocos(_anotada(_digitalizado(45)))
    r = PdfReader(io.BytesIO(b.bloco(0)))
    assert len(r.pages) == 20 and "/AcroForm" not in r.root_object and "/Names" not in r.root_object
    imagens = {o.idnum for p in r.pages for o in [p["/Resources"]["/XObject"].raw_get("/Im0")]}
    tudo = [r.get_object(i) for i in range(1, r.trailer["/Size"]) if i in r.xref.get(0, {}) or i in r.xref_objStm]
    assert len(imagens) == 20 and sum(1 for o in tudo if isinstance(o, StreamObject) and o.get("/Subtype") == "/Image") == 20
    assert not [a for p in r.pages for a in p.get("/Annots", []) if "/Dest" in a.get_object() or "/A" in a.get_object() or "/Parent" in a.get_object()]


def test_pagina_trocada_por_imagem_acompanha_o_giro_e_nao_repete_o_que_ja_foi_desenhado():
    """Forçar OCR e endireitar trocam a página por uma imagem que já mostra o carimbo; o link continua no lugar certo."""
    r, _ = _em_blocos(_anotada(_digitalizado(45, girada=2)), forcar=True)
    p = r.pages[1]
    assert p.get("/Rotate", 0) == 0 and [float(v) for v in p.mediabox] == [0, 0, 800, 600]
    assert p.extract_text().strip() == "lida 2" and [q.extract_text().strip() for q in r.pages][44] == "lida 45"
    anots = {a.get_object()["/Subtype"]: [float(v) for v in a.get_object()["/Rect"]] for a in p["/Annots"]}
    assert anots == {"/Link": [60, 400, 100, 550], "/Text": [20, 570, 50, 590]}   # a nota oculta não foi desenhada: fica
    assert p["/Annots"][0].get_object()["/Dest"][0].get_object() == r.pages[44].get_object()
    assert [(o.title, r.get_destination_page_number(o)) for o in r.outline] == [("Sentença", 44)]


def test_medidas_e_giro_herdados_do_documento_nao_voltam_na_pagina_trocada():
    w = PdfWriter(clone_from=io.BytesIO(_digitalizado(21)))
    raiz = w._root_object["/Pages"]
    raiz[N("/Rotate")], raiz[N("/CropBox")] = NumberObject(90), _nums(0, 0, 100, 100)
    b = io.BytesIO()
    w.write(b)
    r, _ = _em_blocos(b.getvalue(), forcar=True)
    assert {(int(p.get("/Rotate", 0)), float(p.cropbox.width), float(p.cropbox.height)) for p in r.pages} == {(0, 800.0, 600.0)}


def test_o_que_a_pagina_herda_do_documento_vai_com_ela():
    w = PdfWriter(clone_from=io.BytesIO(_digitalizado(21)))
    raiz = w._root_object["/Pages"]
    raiz[N("/Resources")], raiz[N("/MediaBox")], raiz[N("/Rotate")] = w._add_object(w.pages[0]["/Resources"]), _nums(0, 0, 600, 800), NumberObject(90)
    for p in w.pages:
        del p["/Resources"], p["/MediaBox"]
    b = io.BytesIO()
    w.write(b)
    r, nucleo = _em_blocos(b.getvalue())
    assert {(p.extract_text().strip(), p["/Rotate"], float(p.mediabox.width), len(p["/Resources"]["/XObject"])) for p in r.pages} == {("lida 1", 90, 600.0, 2)}


def test_nao_sobra_tabela_de_um_bloco_para_o_outro():
    """O pypdf guarda o que já copiou pelo endereço do leitor na memória: outro bloco no mesmo endereço receberia as páginas dele."""
    b = ocr_blocos.Blocos(_digitalizado(21))
    antes = set(b._escritor._id_translated)
    b.receber(0, _ocr_falso(b.bloco(0)))
    assert set(b._escritor._id_translated) == antes


def test_camada_desligada_continua_desligada():
    """As camadas (OCG) ficam no catálogo do documento: sem elas, o bloco mostraria o que está oculto e o OCR leria."""
    w = PdfWriter(clone_from=io.BytesIO(_digitalizado(21)))
    ocg = w._add_object(DictionaryObject({N("/Type"): N("/OCG"), N("/Name"): TextStringObject("Rascunho")}))
    w._root_object[N("/OCProperties")] = DictionaryObject({N("/OCGs"): ArrayObject([ocg]), N("/D"): DictionaryObject({N("/OFF"): ArrayObject([ocg])})})
    w.pages[0]["/Resources"][N("/Properties")] = DictionaryObject({N("/C1"): ocg})
    b = io.BytesIO()
    w.write(b)
    bloco = PdfReader(io.BytesIO(ocr_blocos.Blocos(b.getvalue()).bloco(0)))
    r, _ = _em_blocos(b.getvalue())
    for lido in (bloco, r):
        desligadas = [x.idnum for x in lido.root_object["/OCProperties"]["/D"]["/OFF"]]
        assert desligadas == [lido.pages[0]["/Resources"]["/Properties"].raw_get("/C1").idnum]


def test_resultado_nao_guarda_as_paginas_trocadas():
    original = _digitalizado(60)
    r, _ = _em_blocos(original, forcar=True)
    usadas = [r.get_object(i) for i in range(1, r.trailer["/Size"]) if i in r.xref.get(0, {}) or i in r.xref_objStm]
    assert sum(1 for o in usadas if isinstance(o, StreamObject) and o.get("/Subtype") == "/Image") == 60


# ------------------------------------------------------------------ na fila
def _pedir(u, dados: bytes, op="ocr", **parametros):
    d = u.enviar("Autos.pdf", dados)
    assert d.status_code == 201, d.text
    r = u.post(f"/api/v1/operacoes/{op}", json={"entradas": [d.json()["versao_atual"]["id"]], "parametros": parametros})
    assert r.status_code == 202, r.text
    return r.json()["id"]


def _trabalho(u, tid):
    return u.get(f"/api/v1/trabalhos/{tid}").json()


def _saida(u, t) -> PdfReader:
    return PdfReader(io.BytesIO(u.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content))


def test_ocr_grande_vai_em_blocos_e_mostra_quantas_paginas_faltam(app, admin, estado, fila_limpa):
    u, vistos = _conta(app, admin, "ocrgrande"), []
    ex = estado.executor()
    ex.stirling = nucleo = NucleoFalso(ao_chamar=lambda n: vistos.append(_trabalho(u, tid)["progresso"]))
    tid = _pedir(u, _digitalizado(45), idiomas=["por"])
    assert _trabalho(u, tid)["progresso"] is None
    ex.executar_um()
    t = _trabalho(u, tid)
    assert t["estado"] == "concluido" and t["progresso"] is None, t
    assert nucleo.paginas() == [20, 20, 5] and vistos == [{"feitas": n, "total": 45} for n in (0, 20, 40)]
    assert [p.extract_text().strip() for p in _saida(u, t).pages] == [f"lida {i}" for i in range(1, 46)]


def test_ocr_de_poucas_paginas_continua_numa_chamada_so(app, admin, estado, fila_limpa):
    u, dados = _conta(app, admin, "ocrpequeno"), _digitalizado(20)
    ex = estado.executor()
    ex.stirling = nucleo = NucleoFalso()
    tid = _pedir(u, dados)
    ex.executar_um()
    assert _trabalho(u, tid)["estado"] == "concluido" and nucleo.enviados == [dados]


@pytest.mark.parametrize("paginas, ilegiveis", [(45, [3, 21, 45]), (10, [4]), (10, [])])
def test_o_resultado_diz_quais_paginas_ficaram_sem_texto(app, admin, estado, fila_limpa, paginas, ilegiveis):
    """Uma certidão ilegível no meio dos autos não aparece na busca: a pessoa precisa saber qual é."""
    u = _conta(app, admin, f"ocrvazia{paginas}{len(ilegiveis)}")
    ex = estado.executor()
    ex.stirling = NucleoFalso(ilegiveis=ilegiveis)
    tid = _pedir(u, _digitalizado(paginas))
    ex.executar_um()
    t = _trabalho(u, tid)
    assert t["estado"] == "concluido" and t["resultado"]["conferencia"].get("paginas_sem_texto") == ilegiveis, t


def test_procurar_paginas_sem_texto_nao_prende_a_fila(monkeypatch):
    """Desenhos que se chamam em cadeia: poucos KB viram milhões de comandos. Sem prazo, a leitura prendia quem faz o OCR."""
    import time

    w = PdfWriter()
    p = w.add_blank_page(600, 800)
    fonte = w._add_object(DictionaryObject({N("/Type"): N("/Font"), N("/Subtype"): N("/Type1"), N("/BaseFont"): N("/Helvetica")}))
    desenho = w._add_object(_fluxo(b"BT /F1 9 Tf (a) Tj ET " + b"1 2 m 3 4 l S " * 2000, Type=N("/XObject"), Subtype=N("/Form"), BBox=_nums(0, 0, 600, 800),
                                   Resources=DictionaryObject({N("/Font"): DictionaryObject({N("/F1"): fonte})})))
    p[N("/Resources")] = DictionaryObject({N("/Font"): DictionaryObject({N("/F1"): fonte}), N("/XObject"): DictionaryObject({N("/X"): desenho})})
    p[N("/Contents")] = w._add_object(_fluxo(b"/X Do " * 4000))
    b = io.BytesIO()
    w.write(b)
    monkeypatch.setattr(ocr_blocos, "PRAZO_SEM_TEXTO_S", 1)
    antes = time.monotonic()
    assert ocr_blocos.paginas_sem_texto(b.getvalue()) is None and time.monotonic() - antes < 10


def test_procurar_paginas_sem_texto_roda_com_limites_fora_do_worker(monkeypatch):
    chamada = {}
    monkeypatch.setattr(ocr_blocos.sys, "platform", "linux")

    def executar(args, **kwargs):
        chamada.update(args=args, **kwargs)
        return subprocess.CompletedProcess(args, 0, stdout=b"[2]")

    monkeypatch.setattr(ocr_blocos.subprocess, "run", executar)
    assert ocr_blocos.paginas_sem_texto(b"%PDF-resultado") == [2]
    assert chamada["args"][:3] == [sys.executable, "-I", "-c"]
    assert "autospdf.ocr_varredura" in chamada["args"][3]
    assert chamada["args"][-2:] == [str(ocr_blocos.PRAZO_SEM_TEXTO_S), str(ocr_blocos.MEMORIA_SEM_TEXTO_MB)]
    assert chamada["input"] == b"%PDF-resultado" and chamada["start_new_session"] is True
    assert chamada["timeout"] == ocr_blocos.PRAZO_SEM_TEXTO_S + ocr_blocos.FOLGA_ENCERRAR_S
    assert chamada["stdout"] is subprocess.PIPE and chamada["stderr"] is subprocess.DEVNULL


def test_procurar_paginas_sem_texto_ignora_filho_que_excede_o_prazo(monkeypatch):
    def demora(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(ocr_blocos.subprocess, "run", demora)
    assert ocr_blocos.paginas_sem_texto(b"%PDF-hostil") is None


def test_procurar_paginas_sem_texto_ignora_filho_sem_memoria(monkeypatch):
    monkeypatch.setattr(ocr_blocos.subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, -9, stdout=b""))
    assert ocr_blocos.paginas_sem_texto(b"%PDF-comprimido") is None


def test_cancelar_para_o_ocr_no_bloco_seguinte(app, admin, estado, fila_limpa):
    u = _conta(app, admin, "ocrcancela")
    ex = estado.executor()
    ex.stirling = nucleo = NucleoFalso(ao_chamar=lambda n: n == 2 and u.post(f"/api/v1/trabalhos/{tid}/cancelar"))
    tid = _pedir(u, _digitalizado(100))
    ex.executar_um()
    assert _trabalho(u, tid)["estado"] == "cancelado" and len(nucleo.enviados) == 2


def test_o_prazo_conta_do_ultimo_bloco_pronto(app, admin, estado, fila_limpa, monkeypatch):
    """Mil páginas passam do prazo de uma operação comum sem estarem paradas: o que estoura é ficar sem avançar."""
    import time

    u = _conta(app, admin, "ocrlento")
    monkeypatch.setattr(trabalhos, "prazo_total", lambda op: 1.5)
    ex = estado.executor()
    ex.stirling = NucleoFalso(ao_chamar=lambda n: time.sleep(0.8))
    tid = _pedir(u, _digitalizado(65))
    ex.executar_um()
    assert _trabalho(u, tid)["estado"] == "concluido" and not ex.estourado


def test_ocr_numa_sequencia_tambem_vai_em_blocos(estado):
    ex = estado.executor()
    ex.stirling = nucleo = NucleoFalso(ilegiveis=[22])
    ex._avancar = lambda feitas, total: None
    saidas, passos, _ = ex._em_sequencia({"documento_nome": "Autos.pdf"}, _digitalizado(30), [{"operacao": "ocr", "parametros": {}}], {"ocr"}, "a automação")
    assert passos[0]["paginas_sem_texto"] == [22]
    assert nucleo.paginas() == [20, 10] and len(PdfReader(io.BytesIO(saidas[0].dados)).pages) == 30


def test_pdf_que_nao_da_para_separar_vai_inteiro(app, admin, estado, fila_limpa, monkeypatch):
    """O leitor do núcleo conserta mais do que o pypdf: o que ele não separa continua como era antes, numa chamada só."""
    def quebra(*a):
        raise ValueError("página estranha")

    monkeypatch.setattr(ocr_blocos, "_sonda", quebra)
    u, dados = _conta(app, admin, "ocrestranho"), _digitalizado(30)
    ex = estado.executor()
    ex.stirling = nucleo = NucleoFalso()
    tid = _pedir(u, dados)
    ex.executar_um()
    assert _trabalho(u, tid)["estado"] == "concluido" and nucleo.enviados == [dados]


# ------------------------------------------------------------------ o núcleo cai no meio
@pytest.mark.parametrize("erro, codigo", [(httpx.ConnectError("recusada"), "nucleo_indisponivel"), (httpx.ReadError("cortada"), "nucleo_interrompido"),
                                          (httpx.RemoteProtocolError("sem resposta"), "nucleo_interrompido")])
def test_nucleo_que_cai_no_meio_nao_e_nucleo_fora_do_ar(erro, codigo):
    def responder(pedido):
        raise erro

    s = Stirling("http://nucleo:8080")
    s._cliente = httpx.Client(transport=httpx.MockTransport(responder))
    with pytest.raises(ErroNucleo) as e:
        s.chamar("/api/v1/misc/ocr-pdf", [("a.pdf", b"%PDF-1.4")])
    assert e.value.codigo == codigo
    assert ("parte" in e.value.mensagem) == (codigo == "nucleo_interrompido")


def test_nucleo_que_cai_no_meio_e_tentado_de_novo(app, admin, estado, fila_limpa):
    def cair(n):
        raise ErroNucleo("nucleo_interrompido", "caiu")

    u = _conta(app, admin, "ocrcai")
    ex = estado.executor()
    ex.stirling = NucleoFalso(ao_chamar=cair)
    tid = _pedir(u, _digitalizado(3))
    ex.executar_um()
    assert _trabalho(u, tid)["estado"] == "pendente"
    ex.executar_um()
    t = _trabalho(u, tid)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "nucleo_interrompido"


# ------------------------------------------------------------------ configuração e tela
def _mb(texto: str) -> int:
    n, u = re.fullmatch(r"(\d+)([mg])", texto).groups()
    return int(n) * (1024 if u == "g" else 1)


def test_o_tmp_do_nucleo_deixa_memoria_para_o_java():
    """O /tmp do contêiner é memória: se couber nele tanto quanto o limite do contêiner, encher o /tmp mata o Java."""
    env, compose = (RAIZ / ".env.example").read_text("utf-8"), (RAIZ / "compose.yaml").read_text("utf-8")
    for texto, padrao in ((env, r"^{}=(\w+)"), (compose, r"\$\{{{}:-(\w+)\}}")):
        tmp, memoria = (_mb(re.search(padrao.format(v), texto, re.M).group(1)) for v in ("AUTOSPDF_TMP_NUCLEO", "AUTOSPDF_MEMORIA_NUCLEO"))
        assert tmp <= memoria - 1536, (tmp, memoria)


def test_o_java_do_nucleo_deixa_espaco_e_devolve_a_memoria():
    """Com 70% do contêiner e sem devolver, o Java ficava com 2,3 dos 3 GB depois de uma operação pesada, e 20 páginas de OCR
    bastavam para o sistema matar o núcleo. O G1 só devolve quando faz uma coleta, e parado ele não faz: daí a periódica."""
    for arquivo in ("compose.yaml", "nucleo/Dockerfile"):
        opcoes = re.search(r'JAVA_TOOL_OPTIONS[:=] ?"([^"]+)"', (RAIZ / arquivo).read_text("utf-8")).group(1)
        assert int(re.search(r"MaxRAMPercentage=(\d+)", opcoes).group(1)) <= 50, arquivo
        assert "-XX:+UseG1GC" in opcoes and re.search(r"G1PeriodicGCInterval=[1-9]\d+", opcoes), arquivo


def test_as_duas_imagens_leem_a_pagina_com_borda_escura_de_scanner():
    """O método padrão do Tesseract faz da borda cinza uma moldura preta e perde o texto de dentro, sem erro nenhum. O Stirling e o
    PdfCraft não têm opção para isso, mas os dois aceitam o caminho do programa: é por ele que a opção entra (ADR 78)."""
    nucleo, plataforma = ((RAIZ / p / "Dockerfile").read_text("utf-8") for p in ("nucleo", "plataforma"))
    caminho = re.search(r"SYSTEM_CUSTOMPATHS_OPERATIONS_OCRMYPDF=(\S+)", nucleo).group(1)
    assert re.search(r'exec /opt/venv/bin/ocrmypdf --tesseract-thresholding sauvola "\$@".*> ' + re.escape(caminho), nucleo)
    caminho = re.search(r"AUTOSPDF_TESSERACT=(\S+)", plataforma).group(1)
    assert re.search(r'exec /usr/bin/tesseract -c thresholding_method=2 "\$@".*> ' + re.escape(caminho), plataforma)


def test_a_tela_avisa_das_paginas_sem_texto():
    js = (RAIZ / "plataforma/autospdf/web/ferramentas.js").read_text("utf-8")
    assert js.count("avisoSemTexto(") == 3 and "sem texto" in js   # a função, o resultado do OCR e o passo de uma automação


def test_a_tela_mostra_o_andamento_por_paginas():
    js = (RAIZ / "plataforma/autospdf/web/ferramentas.js").read_text("utf-8")
    assert re.search(r"\.progresso\b.*feitas", js) and 'role: "progressbar"' in js
