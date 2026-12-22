"""Revisão de OCR (PDF-21): leitura com a confiança de cada palavra, correção pela pessoa e aplicação conferida.

A leitura (palavras, caixas e confiança) é conteúdo do documento: fica só no relatório cifrado, e o resultado do trabalho
leva contagens. A aplicação recebe o número da leitura e as correções (página, posição, texto); a geometria vem sempre da
releitura feita no servidor, que precisa coincidir com a leitura revisada."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from autospdf import catalogo, sinteticos
from autospdf.adaptadores import pdfcraft
from autospdf.adaptadores.pdfcraft import FalhaExecucao
from conftest import PDFCRAFT, TESSERACT

requer_tesseract = pytest.mark.skipif(not TESSERACT, reason="Tesseract não instalado nesta máquina (AUTOSPDF_TESTE_TESSERACT)")


def _digitalizar(pdf: bytes) -> bytes:
    """“Imprime como imagem” com o PdfCraft: as páginas viram só figura, como uma digitalização, sem texto."""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "a.pdf").write_bytes(pdf)
        (Path(d) / "p.json").write_text(json.dumps([
            {"tool": "doc_open", "args": {"path": "a.pdf"}},
            {"tool": "doc_print", "args": {"doc": 1, "as_image": True, "grayscale": True, "dpi": 200, "path": "b.pdf"}}]))
        subprocess.run([PDFCRAFT, "run", "--script", "p.json", "--root", ".", "--report"], cwd=d, check=True, capture_output=True)
        return (Path(d) / "b.pdf").read_bytes()


@pytest.fixture(scope="module")
def digitalizada() -> bytes:
    return _digitalizar(sinteticos.peticao())


def _doc(u, nome, dados):
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def _relatorio(u, t) -> dict:
    r = u.get(f"/api/v1/trabalhos/{t['id']}/relatorio")
    assert r.status_code == 200, r.text
    return r.json()


def _ler(u, executor, versao_id, **p):
    r, t = u.operar("ler_ocr", [versao_id], executor, **p)
    assert r.status_code == 202, r.text
    return t


def _posicao(pagina: dict, contendo: str) -> int:
    """Posição (1 em diante) da palavra que contém o trecho."""
    return next(i for i, w in enumerate(pagina["palavras"], 1) if contendo in w["texto"])


def _imagens(dados: bytes) -> list[list[str]]:
    """Resumo das imagens de cada página, entrando nos formulários XObject (a digitalização desenha a imagem dentro de um)."""
    def coletar(recursos, nivel=0):
        xo = (recursos.get_object() if recursos is not None else {}).get("/XObject") or {}
        for o in xo.get_object().values() if xo else ():
            o = o.get_object()
            if o.get("/Subtype") == "/Image":
                yield hashlib.sha256(o.get_data()).hexdigest()
            elif o.get("/Subtype") == "/Form" and nivel < 4:
                yield from coletar(o.get("/Resources"), nivel + 1)

    return [sorted(coletar(pg.get("/Resources"))) for pg in PdfReader(io.BytesIO(dados)).pages]


def _baixar_versao(u, versao_id) -> bytes:
    r = u.get(f"/api/v1/versoes/{versao_id}/conteudo")
    assert r.status_code == 200, r.text
    return r.content


def test_catalogo_revisao_ocr():
    ler, aplicar = catalogo.OPERACOES["ler_ocr"], catalogo.OPERACOES["aplicar_revisao_ocr"]
    assert ler.saida == "relatorio" and not ler.altera_conteudo and ler.componente == "pdfcraft"
    assert aplicar.saida == "pdf" and aplicar.altera_conteudo and aplicar.componente == "pdfcraft"
    assert "confirmar_alteracao_assinado" in {p.nome for p in aplicar.parametros}
    for op in (ler, aplicar):  # a revisão é olhar a imagem e decidir: não entra em automações nem no MCP
        assert not op.automatizavel and "mcp" not in op.canais, op.id
    assert {p.nome: p for p in aplicar.parametros}["correcoes"].sigiloso  # o texto corrigido é conteúdo do documento


def test_correcoes_sao_validadas():
    op = catalogo.OPERACOES["aplicar_revisao_ocr"]
    leitura = str(uuid.uuid4())
    ok = catalogo.validar_parametros(op, {"leitura": leitura, "correcoes": [{"pagina": 1, "palavra": 3, "texto": " nº 12 "}, {"pagina": 2, "palavra": 1, "texto": ""}]})
    assert ok["leitura"] == leitura and ok["correcoes"] == [{"pagina": 1, "palavra": 3, "texto": "nº 12"}, {"pagina": 2, "palavra": 1, "texto": ""}]
    ruins = [
        [{"pagina": 1, "palavra": 3, "texto": "a"}, {"pagina": 1, "palavra": 3, "texto": "b"}],  # a mesma palavra duas vezes
        [{"pagina": 0, "palavra": 1, "texto": "a"}],
        [{"pagina": 1, "palavra": 0, "texto": "a"}],
        [{"pagina": 1, "palavra": 1, "texto": "a\x00b"}],
        [{"pagina": 1, "palavra": 1, "texto": "x" * 201}],
        [{"pagina": 1, "palavra": 1, "texto": "a", "caixa": [0, 0, 1, 1]}],  # a geometria nunca vem de fora
        [{"pagina": "1", "palavra": 1, "texto": "a"}],
        {"pagina": 1},
    ]
    for c in ruins:
        with pytest.raises(catalogo.ParametroInvalido):
            catalogo.validar_parametros(op, {"leitura": leitura, "correcoes": c})
    with pytest.raises(catalogo.ParametroInvalido):
        catalogo.validar_parametros(op, {"leitura": "não é um número", "correcoes": []})


def test_interpretar_leitura_do_componente():
    bruto = {"words": 3, "suspects": 1, "pages": [
        {"page": 1, "already_on_page": 0, "mean_confidence": 80.0, "words": [
            {"text": "Petic\u0327a\u0303o", "box": [106.2, 73.04, 81.5, 24.0], "confidence": 91.3, "band": "high", "suspect": False, "source": "tesseract"},
            {"text": "0000", "box": [175, 119, 157, 9], "confidence": 52.0, "band": "low", "suspect": True, "source": "tesseract"},
            {"text": "x", "box": [1, 2, 3, 4], "confidence": None, "band": None, "suspect": False, "source": "tesseract"}]},
        {"page": 2, "already_on_page": 0, "words": [], "mean_confidence": None, "skipped": "the page already contains text"},
        {"page": 3, "words": [], "skipped": "tesseract failed: C:\\x\\tesseract.exe exited with 1: Error opening data file "
                                            "C:\\dados/spa.traineddata\r\nFailed loading language 'spa'"},
        {"page": 4, "words": [], "skipped": "tesseract failed: C:\\x\\tesseract.exe exited with 1: algo"}]}
    leitura = pdfcraft.interpretar_ocr(bruto)
    p1, p2, p3, p4 = leitura["paginas"]
    assert p3["pulada"] == "idioma não instalado" and p4["pulada"] == "não pôde ser lida"  # o motivo bruto (com caminhos) não sai
    assert "tesseract" not in json.dumps(leitura)
    assert [w["texto"] for w in p1["palavras"]] == ["Petição", "0000", "x"]  # normalizado (NFC)
    assert [w["faixa"] for w in p1["palavras"]] == ["alta", "baixa", "desconhecida"]
    assert p1["palavras"][1]["suspeita"] and p1["palavras"][0]["caixa"] == [106.2, 73.04, 81.5, 24.0]
    assert p2["palavras"] == [] and p2["pulada"] == "já tem texto"
    assert leitura["palavras"] == 3 and leitura["suspeitas"] == 1
    hostis = [
        {"pages": "x"},
        {"pages": [{"page": 1, "words": [{"text": 5, "box": [0, 0, 1, 1], "confidence": 1}]}]},
        {"pages": [{"page": 1, "words": [{"text": "a", "box": [0, 0, 1], "confidence": 1}]}]},
        {"pages": [{"page": 1, "words": [{"text": "a", "box": [0, 0, float("nan"), 1], "confidence": 1}]}]},
        {"pages": [{"page": 0, "words": []}]},
        {"pages": [{"page": 1, "words": [{"text": "a" * 2000, "box": [0, 0, 1, 1], "confidence": 1}]}]},
    ]
    for h in hostis:
        with pytest.raises(FalhaExecucao):
            pdfcraft.interpretar_ocr(h)


@requer_tesseract
def test_ler_e_aplicar_a_revisao(contas, executor, digitalizada):
    ana = contas["ana"]
    d = _doc(ana, "Petição digitalizada.pdf", digitalizada)
    vid = d["versao_atual"]["id"]
    t = _ler(ana, executor, vid)
    assert t["estado"] == "concluido", t
    ocr = t["resultado"]["ocr"]
    assert ocr["palavras"] > 10 and ocr["paginas_lidas"] == 2 and ocr["paginas_puladas"] == 0 and ocr["idioma"] == "pt"
    assert "Processo" not in json.dumps(t["resultado"], ensure_ascii=False)  # o texto lido fica só no relatório

    rel = _relatorio(ana, t)
    p1 = rel["paginas"][0]
    assert rel["versao_id"] == vid and p1["pagina"] == 1 and "Processo" in [w["texto"] for w in p1["palavras"]]
    for w in p1["palavras"]:
        x, y, l, a = w["caixa"]
        assert 0 <= x < 595.3 and 0 <= y < 841.9 and l > 0 and a > 0, w
        assert w["faixa"] in ("alta", "media", "baixa") and 0 <= w["confianca"] <= 100

    numero, ficticio = _posicao(p1, "0000000"), _posicao(p1, "fict")
    r, t2 = ana.operar("aplicar_revisao_ocr", [vid], executor, leitura=t["id"], correcoes=[
        {"pagina": 1, "palavra": numero, "texto": "1234567-89.2026.8.26.0100"}, {"pagina": 1, "palavra": ficticio, "texto": ""}])
    assert r.status_code == 202, r.text
    assert t2["estado"] == "concluido", t2
    conf = t2["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["corrigidas"] == 1 and conf["removidas"] == 1 and conf["paginas"] == 2, conf

    nova = t2["resultado"]["saidas"][0]["versao_id"]
    dados = _baixar_versao(ana, nova)
    textos = [pg.extract_text() for pg in PdfReader(io.BytesIO(dados)).pages]
    assert "1234567-89.2026.8.26.0100" in textos[0] and "fict" not in textos[0] and "juntada" in textos[1]
    assert all(_imagens(digitalizada)) and _imagens(dados) == _imagens(digitalizada)  # a aparência das páginas não muda

    # a leitura vale para a versão lida: a versão nova não pode usá-la
    r = ana.post("/api/v1/operacoes/aplicar_revisao_ocr", json={"entradas": [nova], "parametros": {"leitura": t["id"], "correcoes": []}})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "leitura_de_outra_versao", r.text


@requer_tesseract
def test_a_leitura_e_de_quem_pediu_e_as_posicoes_existem(contas, executor, digitalizada):
    ana, bruno = contas["ana"], contas["bruno"]
    d = _doc(ana, "Recibo digitalizado.pdf", digitalizada)
    vid = d["versao_atual"]["id"]
    t = _ler(ana, executor, vid, paginas="1")
    assert t["estado"] == "concluido" and t["resultado"]["ocr"]["paginas_lidas"] == 1, t
    p1 = _relatorio(ana, t)["paginas"][0]

    def pedir(u, versao, correcoes):
        return u.post("/api/v1/operacoes/aplicar_revisao_ocr", json={"entradas": [versao], "parametros": {"leitura": t["id"], "correcoes": correcoes}})

    # outra pessoa não usa a leitura de Ana, nem sobre um arquivo dela mesma
    db = _doc(bruno, "Do Bruno.pdf", digitalizada)
    r = pedir(bruno, db["versao_atual"]["id"], [])
    assert r.status_code == 404, r.text
    # nem sobre outra versão
    outro = _doc(ana, "Outro digitalizado.pdf", digitalizada)
    r = pedir(ana, outro["versao_atual"]["id"], [])
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "leitura_de_outra_versao", r.text
    # a posição precisa existir na leitura (a página 2 não foi lida)
    for c in ([{"pagina": 1, "palavra": len(p1["palavras"]) + 1, "texto": "a"}], [{"pagina": 2, "palavra": 1, "texto": "a"}]):
        r = pedir(ana, vid, c)
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "parametro_invalido", r.text
    assert pedir(ana, vid, [{"pagina": 1, "palavra": 1, "texto": "Petição"}]).status_code == 202


@requer_tesseract
def test_paginas_que_ja_tem_texto_ficam_de_fora(contas, executor, digitalizada):
    ana = contas["ana"]
    nativo = _doc(ana, "Petição com texto.pdf", sinteticos.peticao())
    t = _ler(ana, executor, nativo["versao_atual"]["id"])
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "sem_paginas_digitalizadas", t
    assert "já têm texto" in t["erro"]["mensagem"]

    w = PdfWriter()
    w.add_page(PdfReader(io.BytesIO(digitalizada)).pages[0])
    w.add_page(PdfReader(io.BytesIO(sinteticos.peticao())).pages[1])
    buf = io.BytesIO()
    w.write(buf)
    misto = _doc(ana, "Misto.pdf", buf.getvalue())
    t = _ler(ana, executor, misto["versao_atual"]["id"])
    assert t["estado"] == "concluido" and t["resultado"]["ocr"]["paginas_lidas"] == 1 and t["resultado"]["ocr"]["paginas_puladas"] == 1, t
    assert _relatorio(ana, t)["paginas"][1]["pulada"] == "já tem texto"


def test_releitura_diferente_descarta_o_resultado(contas, executor, digitalizada, monkeypatch):
    """Se a releitura no momento de aplicar não coincidir com a leitura revisada, as posições não valem mais."""
    ana = contas["ana"]
    d = _doc(ana, "Releitura.pdf", digitalizada)
    vid = d["versao_atual"]["id"]
    leitura = {"palavras": 2, "suspeitas": 0, "paginas": [
        {"pagina": 1, "media": 90.0, "ja_na_pagina": 0, "palavras": [
            {"texto": "Petição", "caixa": [106.0, 73.0, 81.0, 24.0], "confianca": 91.0, "faixa": "alta", "suspeita": False},
            {"texto": "1", "caixa": [197.0, 74.0, 6.0, 18.0], "confianca": 96.0, "faixa": "alta", "suspeita": False}]}]}
    monkeypatch.setattr(pdfcraft.PdfCraft, "ler_ocr", lambda self, dados, idioma, paginas: leitura)
    t = _ler(ana, executor, vid)
    assert t["estado"] == "concluido", t

    outra = json.loads(json.dumps(leitura))
    outra["paginas"][0]["palavras"][1]["caixa"] = [190.0, 74.0, 6.0, 18.0]
    chamadas = []

    def aplicar(self, dados, idioma, paginas, correcoes):
        chamadas.append(correcoes)
        return dados, outra
    monkeypatch.setattr(pdfcraft.PdfCraft, "aplicar_revisao_ocr", aplicar)
    r, t2 = ana.operar("aplicar_revisao_ocr", [vid], executor, leitura=t["id"], correcoes=[{"pagina": 1, "palavra": 2, "texto": "2"}])
    assert t2["estado"] == "falhou" and t2["erro"]["codigo"] == "leitura_divergente", t2
    assert chamadas == [[{"pagina": 1, "palavra": 2, "texto": "2"}]]
    assert len(ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1  # nada foi gravado


def test_idioma_nao_instalado_a_falha_e_clara(contas, executor, digitalizada, monkeypatch):
    ana = contas["ana"]
    d = _doc(ana, "Sem idioma.pdf", digitalizada)
    sem = {"palavras": 0, "suspeitas": 0, "paginas": [{"pagina": n, "palavras": [], "media": None, "ja_na_pagina": 0,
                                                       "pulada": "idioma não instalado"} for n in (1, 2)]}
    monkeypatch.setattr(pdfcraft.PdfCraft, "ler_ocr", lambda self, dados, idioma, paginas: sem)
    t = _ler(ana, executor, d["versao_atual"]["id"], idioma="es")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "idioma_indisponivel" and "idioma" in t["erro"]["mensagem"], t


def test_sem_tesseract_a_falha_e_clara(contas, executor, digitalizada, monkeypatch):
    ana = contas["ana"]
    d = _doc(ana, "Sem motor.pdf", digitalizada)
    monkeypatch.setattr(executor.pdfcraft, "tesseract", str(Path(tempfile.gettempdir()) / "nao-existe" / "tesseract.exe"))
    t = _ler(ana, executor, d["versao_atual"]["id"])
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "ocr_indisponivel" and "Tesseract" in t["erro"]["mensagem"], t
