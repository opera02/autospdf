"""Opções das ferramentas de conversão: PDF/A conferido, limpeza no OCR, imagens, tabelas, e-mail do Outlook, HTML e anexos.

O núcleo é o de verdade, salvo onde o teste diz: a reprovação no validador de PDF/A, o idioma que este núcleo não tem e a limpeza
(o programa que limpa só existe na imagem do núcleo) são simulados."""

from __future__ import annotations

import base64
import io
import json
import re
import struct
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject

from autospdf import anexos as regras_de_anexo, blocos, msg, ocr_blocos, politicas, sinteticos
from autospdf.adaptadores.stirling import ErroNucleo, Resposta, Stirling
from autospdf.pdf_util import chave_natural
from imagem_png import png
from tela_simulada import executar
from test_p_entradas import _email
from test_q_exportacoes import LINHAS, _tabela
from test_z_envio_em_partes import _mandar_tudo
from test_z_ocr_blocos import _digitalizado, _ocr_falso


def _rodar(conta, executor, op, pdf=None, **params):
    d = conta.enviar("Peça.pdf", pdf or sinteticos.peticao()).json()
    r, t = conta.operar(op, [d["versao_atual"]["id"]], executor, **params)
    assert r.status_code == 202, r.text
    return d, t


def _resultado(conta, t) -> bytes:
    return conta.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content


def _versoes(conta, documento) -> int:
    return len(conta.get(f"/api/v1/arquivos/{documento['id']}").json()["versoes"])


# ---------------------------------------------------------------------------- PDF/A
def _validador(monkeypatch, *, conforme=False, falhas=3, padrao="2b", erro=None):
    """O validador do núcleo responde o que o teste mandar; o resto é o núcleo de verdade."""
    original = Stirling.chamar

    def chamar(self, endpoint, *a, **k):
        if not endpoint.endswith("/verify-pdf"):
            return original(self, endpoint, *a, **k)
        if erro:
            raise erro
        corpo = [{"standard": padrao, "declaredPdfa": True, "compliant": conforme, "totalFailures": falhas}]
        return Resposta(json.dumps(corpo).encode(), "application/json", 1, None)

    monkeypatch.setattr(Stirling, "chamar", chamar)


@pytest.mark.parametrize("formato, nome", [("pdfa-1", "PDF/A-1b"), ("pdfa-2b", "PDF/A-2b"), ("pdfa-3b", "PDF/A-3b")])
def test_pdfa_diz_que_o_resultado_passou_na_conferencia(contas, executor, formato, nome):
    _, t = _rodar(contas["ana"], executor, "converter_pdfa", formato=formato, exigir_conformidade=True)
    assert t["estado"] == "concluido", t
    c = t["resultado"]["conferencia"]
    assert nome in c["resumo"] and "passou na conferência" in c["resumo"] and "não passou" not in c["resumo"] and not c.get("avisos")


@pytest.mark.parametrize("formato, ficam", [("pdfa-1", False), ("pdfa-2b", False), ("pdfa-3b", True)])
def test_pdfa_avisa_quando_os_anexos_ficam_de_fora(contas, executor, formato, ficam):
    w = PdfWriter(clone_from=io.BytesIO(sinteticos.peticao()))
    w.add_attachment("planilha.csv", b"a;b")
    b = io.BytesIO()
    w.write(b)
    _, t = _rodar(contas["ana"], executor, "converter_pdfa", b.getvalue(), formato=formato)
    avisos = " ".join(t["resultado"]["conferencia"].get("avisos") or [])
    assert (list(PdfReader(io.BytesIO(_resultado(contas["ana"], t))).attachments) == ["planilha.csv"]) is ficam
    assert ("PDF/A-3b" in avisos and "anexo" in avisos) is not ficam, avisos


def test_pdfa_reprovado_e_entregue_com_o_aviso(contas, executor, monkeypatch):
    _validador(monkeypatch)
    _, t = _rodar(contas["ana"], executor, "converter_pdfa")
    assert t["estado"] == "concluido", t
    c = t["resultado"]["conferencia"]
    assert "não passou na conferência" in c["resumo"] and "Verificar PDF/A" in " ".join(c["avisos"])


def test_pdfa_que_so_entrega_conforme_falha_explicando(contas, executor, monkeypatch):
    ana = contas["ana"]
    _validador(monkeypatch)
    d, t = _rodar(ana, executor, "converter_pdfa", exigir_conformidade=True)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pdfa_nao_conforme", t
    assert "PDF/A-2b" in t["erro"]["mensagem"] and "PDF válido" not in t["erro"]["mensagem"]
    assert _versoes(ana, d) == 1


def test_pdfa_de_outro_padrao_nao_conta_como_aprovado(contas, executor, monkeypatch):
    _validador(monkeypatch, conforme=True, falhas=0, padrao="1b")
    _, t = _rodar(contas["ana"], executor, "converter_pdfa", exigir_conformidade=True)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pdfa_nao_conforme", t


def test_pdfa_sem_conferencia_nao_se_diz_conferido(contas, executor, monkeypatch):
    _validador(monkeypatch, erro=ErroNucleo("falha_nucleo", "O núcleo de processamento não concluiu a operação.", 500))
    _, t = _rodar(contas["ana"], executor, "converter_pdfa")
    assert t["estado"] == "concluido", t
    c = t["resultado"]["conferencia"]
    assert "passou" not in c["resumo"] and "Não foi possível conferir" in " ".join(c["avisos"])
    _, t = _rodar(contas["ana"], executor, "converter_pdfa", exigir_conformidade=True)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pdfa_nao_conferido", t


# ---------------------------------------------------------------------------- OCR
_DE_SEMPRE = [("ocrRenderType", "hocr"), ("sidecar", "false"), ("languages", "por"), ("ocrType", "skip-text"), ("deskew", "false"), ("rotatePages", "false")]


def _ocr_de_mentira(monkeypatch, *, tecnico: str = ""):
    """Devolve o que recebeu, como o OCRmyPDF: com a limpeza no arquivo, cada página volta trocada por uma imagem. `pedidos`: os campos."""
    pedidos: list[list[tuple[str, str]]] = []
    original = Stirling.chamar

    def chamar(self, endpoint, arquivos, campos=None, *a, **k):
        if not endpoint.endswith("/ocr-pdf"):
            return original(self, endpoint, arquivos, campos, *a, **k)
        pedidos.append(list(campos))
        if tecnico:
            raise ErroNucleo("falha_nucleo", "O núcleo de processamento não concluiu a operação.", 500, tecnico)
        return Resposta(_ocr_falso(arquivos[0][1], forcar=("cleanFinal", "true") in campos), "application/pdf", 1, None)

    monkeypatch.setattr(Stirling, "chamar", chamar)
    return pedidos


def _pagina_trocada(pagina) -> bool:
    """A página que o OCR de mentira trocou tem uma imagem toda branca no lugar da original."""
    return pagina["/Resources"]["/XObject"]["/Im0"].get_object()._data == bytes([255]) * 64


@pytest.mark.parametrize("limpeza, a_mais", [(None, []), ("nao", []), ("leitura", [("clean", "true")]), ("arquivo", [("clean", "true"), ("cleanFinal", "true")])])
def test_ocr_pede_ao_nucleo_a_limpeza_escolhida(contas, executor, monkeypatch, limpeza, a_mais):
    pedidos = _ocr_de_mentira(monkeypatch)
    _, t = _rodar(contas["ana"], executor, "ocr", _digitalizado(2), **({} if limpeza is None else {"limpeza": limpeza}))
    assert t["estado"] == "concluido", t
    assert pedidos == [_DE_SEMPRE + a_mais]
    assert bool(t["resultado"]["conferencia"].get("avisos")) is (limpeza == "arquivo")


@pytest.mark.parametrize("limpeza", ["leitura", "arquivo"])
def test_ocr_em_blocos_nao_perde_a_limpeza(contas, executor, monkeypatch, limpeza):
    ana, total = contas["ana"], ocr_blocos.PAGINAS_POR_BLOCO * 2 + 5
    pedidos = _ocr_de_mentira(monkeypatch)
    _, t = _rodar(ana, executor, "ocr", _digitalizado(total), limpeza=limpeza)
    assert t["estado"] == "concluido", t
    assert len(pedidos) == 3 and all(("clean", "true") in p for p in pedidos)
    paginas = PdfReader(io.BytesIO(_resultado(ana, t))).pages
    assert len(paginas) == total and [_pagina_trocada(p) for p in paginas] == [limpeza == "arquivo"] * total


@pytest.mark.parametrize("paginas", [2, ocr_blocos.PAGINAS_POR_BLOCO + 2])
def test_ocr_com_limpeza_sem_o_programa_dela_explica(contas, executor, monkeypatch, paginas):
    _ocr_de_mentira(monkeypatch, tecnico="Running: ['unpaper', '--version'] ... could not be executed")
    _, t = _rodar(contas["ana"], executor, "ocr", _digitalizado(paginas), limpeza="leitura")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "limpeza_indisponivel", t
    assert "limpeza" in t["erro"]["mensagem"]


def test_ocr_com_limpeza_no_nucleo_deste_servidor(contas, executor):
    """Sem simulação: onde o programa de limpeza não existe, a pessoa fica sabendo; onde existe, sai o PDF."""
    _, t = _rodar(contas["ana"], executor, "ocr", limpeza="leitura", modo="force-ocr")
    assert t["estado"] == "concluido" or t["erro"]["codigo"] == "limpeza_indisponivel", t


def _idiomas(monkeypatch, *codigos):
    monkeypatch.setattr(Stirling, "idiomas_ocr", lambda self: frozenset(codigos) if codigos else None)


def _opcoes_de_idioma(conta) -> list[str]:
    ocr = next(o for o in conta.get("/api/v1/operacoes").json()["operacoes"] if o["id"] == "ocr")
    return [o["valor"] for o in next(p for p in ocr["parametros"] if p["nome"] == "idiomas")["opcoes"]]


def test_espanhol_so_aparece_onde_o_nucleo_tem(contas, monkeypatch):
    _idiomas(monkeypatch, "por", "eng")
    assert _opcoes_de_idioma(contas["ana"]) == ["por", "eng"]
    _idiomas(monkeypatch, "por", "eng", "spa")
    assert _opcoes_de_idioma(contas["ana"]) == ["por", "eng", "spa"]


def test_o_nucleo_diz_os_idiomas_que_tem(estado):
    assert {"por", "eng"} <= estado.stirling.idiomas_ocr()


@pytest.mark.parametrize("paginas", [2, ocr_blocos.PAGINAS_POR_BLOCO + 2])
def test_idioma_que_o_nucleo_nao_tem_e_recusado_e_nao_ignorado(contas, executor, monkeypatch, paginas):
    _idiomas(monkeypatch, "por", "eng")
    pedidos = _ocr_de_mentira(monkeypatch)
    _, t = _rodar(contas["ana"], executor, "ocr", _digitalizado(paginas), idiomas=["por", "spa"])
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "idioma_nao_instalado", t
    assert "Espanhol" in t["erro"]["mensagem"] and pedidos == []


def test_espanhol_instalado_vai_ao_nucleo(contas, executor, monkeypatch):
    _idiomas(monkeypatch, "por", "eng", "spa")
    pedidos = _ocr_de_mentira(monkeypatch)
    _, t = _rodar(contas["ana"], executor, "ocr", _digitalizado(2), idiomas=["spa"])
    assert t["estado"] == "concluido" and ("languages", "spa") in pedidos[0], t


def test_o_modo_normal_continua_aceito_e_diz_o_que_faz(contas, executor, monkeypatch):
    pedidos = _ocr_de_mentira(monkeypatch)
    _, t = _rodar(contas["ana"], executor, "ocr", _digitalizado(2, com_texto=(1,)), modo="Normal")
    assert t["estado"] == "concluido" and ("ocrType", "Normal") in pedidos[0], t
    ocr = next(o for o in contas["ana"].get("/api/v1/operacoes").json()["operacoes"] if o["id"] == "ocr")
    rotulos = {o["valor"]: o["rotulo"] for o in next(p for p in ocr["parametros"] if p["nome"] == "modo")["opcoes"]}
    assert "pular" in rotulos["Normal"].lower()


def test_a_imagem_do_nucleo_instala_o_espanhol():
    assert "tesseract-ocr-spa" in (Path(__file__).resolve().parents[2] / "nucleo" / "Dockerfile").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------- PDF para imagens
def _folhas(n: int, largura: int = 595, altura: int = 842) -> bytes:
    """n páginas com o número escrito, do tamanho pedido em pontos."""
    w = PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 100, f"Folha {i}", 24) for i in range(1, n + 1)])))
    for p in w.pages:
        p.mediabox = RectangleObject([0, 0, largura, altura])
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _exportar(conta, executor, pdf, **params):
    _, t = _rodar(conta, executor, "pdf_para_imagens", pdf, **params)
    return t


def _arquivo(conta, t) -> tuple[str, bytes]:
    assert t["estado"] == "concluido", t
    r = conta.get(f"/api/v1/trabalhos/{t['id']}/arquivo")
    assert r.status_code == 200, r.text
    return r.headers["content-type"], r.content


def _png(dados: bytes) -> tuple[int, int]:
    assert dados.startswith(b"\x89PNG\r\n\x1a\n")
    return struct.unpack(">II", dados[16:24])


def _paginas_tiff(dados: bytes) -> int:
    ordem = {b"II": "<", b"MM": ">"}[dados[:2]]
    total, onde = 0, struct.unpack(ordem + "I", dados[4:8])[0]
    while onde:
        total += 1
        n = struct.unpack(ordem + "H", dados[onde:onde + 2])[0]
        onde = struct.unpack(ordem + "I", dados[onde + 2 + 12 * n:onde + 6 + 12 * n])[0]
    return total


def _zip(dados: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(dados)) as z:
        return {n: z.read(n) for n in z.namelist()}


def test_imagens_a_500_pontos_por_polegada(contas, executor):
    ana = contas["ana"]
    tipo, dados = _arquivo(ana, _exportar(ana, executor, _folhas(1), dpi=500))
    largura, altura = _png(_zip(dados)["entrada_1.png"])
    assert tipo == "application/zip" and abs(largura - 595 * 500 / 72) <= 2 and abs(altura - 842 * 500 / 72) <= 2
    d = ana.enviar("x.pdf", _folhas(1)).json()
    r, _ = ana.operar("pdf_para_imagens", [d["versao_atual"]["id"]], executor, dpi=501)
    assert r.status_code == 422, r.text


@pytest.mark.parametrize("paginas", [1, 3, blocos.PAGINAS * 2 + 3])
def test_imagens_em_tiff(contas, executor, paginas):
    ana = contas["ana"]
    tipo, dados = _arquivo(ana, _exportar(ana, executor, _folhas(paginas), formato_imagem="tiff", dpi=50))
    partes = _zip(dados)
    assert tipo == "application/zip" and sorted(partes, key=chave_natural) == [f"entrada_{n}.tiff" for n in range(1, paginas + 1)]
    assert all(_paginas_tiff(d) == 1 for d in partes.values())


@pytest.mark.parametrize("formato", ["png", "jpg", "tiff"])
def test_uma_imagem_so_com_as_paginas_em_sequencia(contas, executor, formato):
    ana, total = contas["ana"], blocos.PAGINAS + 4
    tipo, dados = _arquivo(ana, _exportar(ana, executor, _folhas(total, 300, 200), arranjo="single", formato_imagem=formato, dpi=72))
    assert tipo == {"png": "image/png", "jpg": "image/jpeg", "tiff": "image/tiff"}[formato]
    if formato == "tiff":
        assert _paginas_tiff(dados) == total
    if formato == "png":
        assert _png(dados) == (300, 200 * total)


def test_uma_imagem_so_respeita_o_intervalo(contas, executor):
    ana = contas["ana"]
    _, dados = _arquivo(ana, _exportar(ana, executor, _folhas(12, 300, 200), arranjo="single", paginas="2,5-6", dpi=72))
    assert _png(dados) == (300, 600)


@pytest.mark.parametrize("paginas, params", [(101, {"dpi": 50}), (60, {"dpi": 150}), (40, {"dpi": 150, "formato_imagem": "jpg", "paginas": "1-38"}),
                                             (30, {"dpi": 300, "formato_imagem": "tiff"})])
def test_uma_imagem_so_tem_limite_e_o_diz_antes_de_chamar_o_nucleo(contas, executor, monkeypatch, paginas, params):
    chamadas = []
    original = Stirling.chamar
    monkeypatch.setattr(Stirling, "chamar", lambda self, endpoint, *a, **k: chamadas.append(endpoint) or original(self, endpoint, *a, **k))
    t = _exportar(contas["ana"], executor, _folhas(paginas), arranjo="single", **params)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "imagem_grande_demais", t
    assert "página" in t["erro"]["mensagem"] and not [c for c in chamadas if c.endswith("/pdf/img")]


@pytest.mark.parametrize("arranjo", ["multiple", "single"])
def test_pagina_grande_demais_para_o_dpi_e_explicada(contas, executor, arranjo):
    """Quem recusa é o núcleo de verdade; a mensagem não pode ser “PDF inválido”."""
    t = _exportar(contas["ana"], executor, _folhas(1, 3000, 3000), dpi=500, arranjo=arranjo, formato_imagem="tiff")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "imagem_grande_demais", t
    assert "500" in t["erro"]["mensagem"]


# ---------------------------------------------------------------------------- tabelas em CSV
def _csv(conta, executor, pdf, **params) -> tuple[str, bytes, dict]:
    _, t = _rodar(conta, executor, "pdf_para_csv", pdf, **params)
    tipo, dados = _arquivo(conta, t)
    return tipo, dados, t["resultado"]["conferencia"]


def test_as_tabelas_num_arquivo_so(contas, executor):
    outra = [["Nome", "Idade"], ["Ana", "41"], ["Caio", "7"]]
    pdf = sinteticos.montar_pdf([_tabela(sinteticos.Pagina(), 700, LINHAS), _tabela(sinteticos.Pagina(), 700, outra)])
    tipo, soltas, _ = _csv(contas["ana"], executor, pdf)
    partes = _zip(soltas)
    assert tipo == "application/zip" and list(partes) == ["tabela-01.csv", "tabela-02.csv"]
    tipo, junto, conferencia = _csv(contas["ana"], executor, pdf, juntar=True)
    assert tipo == "text/csv; charset=utf-8" and conferencia["estado"] == "conferida" and conferencia["tabelas"] == 2
    bom = b"\xef\xbb\xbf"
    assert junto == (bom + "Tabela 1 de 2\r\n".encode() + partes["tabela-01.csv"].removeprefix(bom)
                     + "\r\nTabela 2 de 2\r\n".encode() + partes["tabela-02.csv"].removeprefix(bom))


def test_com_uma_tabela_so_juntar_nao_muda_nada(contas, executor):
    pdf = sinteticos.montar_pdf([_tabela(sinteticos.Pagina(), 700, LINHAS)])
    assert _csv(contas["ana"], executor, pdf, juntar=True)[:2] == _csv(contas["ana"], executor, pdf)[:2]


# ---------------------------------------------------------------------------- anexos em PDF/A-3b
def _anexar(conta, executor, arquivos, pdf=None, **params):
    itens = [{"nome": n, "conteudo": base64.b64encode(d).decode()} for n, d in arquivos]
    return _rodar(conta, executor, "adicionar_anexos", pdf, arquivos=itens, **params)


def _anexos(pdf: bytes) -> dict[str, bytes]:
    return {a.name: a.content for a in PdfReader(io.BytesIO(pdf)).attachment_list}


def _conferido(estado, pdf: bytes) -> list[tuple]:
    """O que o validador do núcleo diz do arquivo."""
    r = estado.stirling.chamar("/api/v1/security/verify-pdf", [("x.pdf", pdf)])
    return [(x["standard"], x["compliant"]) for x in json.loads(r.conteudo)]


def test_anexos_em_pdfa_3b_passam_na_conferencia_e_continuam_la(contas, executor, estado):
    ana = contas["ana"]
    planilha, outro = b"item;valor\n1;2\n", sinteticos.anexo()
    _, t = _anexar(ana, executor, [("planilha.csv", planilha)], pdfa=True)
    assert t["estado"] == "concluido", t
    primeiro = _resultado(ana, t)
    assert _anexos(primeiro) == {"planilha.csv": planilha} and _conferido(estado, primeiro) == [("3b", True)]
    assert "passou na conferência" in t["resultado"]["conferencia"]["resumo"]
    _, t = _anexar(ana, executor, [("Cálculo final (2).pdf", outro)], primeiro, pdfa=True)
    segundo = _resultado(ana, t)
    assert _anexos(segundo) == {"planilha.csv": planilha, "Cálculo final (2).pdf": outro} and _conferido(estado, segundo) == [("3b", True)]


def test_sem_pedir_pdfa_os_anexos_entram_como_antes(contas, executor, estado):
    ana = contas["ana"]
    _, t = _anexar(ana, executor, [("nota.txt", b"abc")])
    saida = _resultado(ana, t)
    assert _anexos(saida) == {"nota.txt": b"abc"} and _conferido(estado, saida) == [("not-pdfa", False)]
    assert "resumo" not in t["resultado"]["conferencia"]


def test_anexos_em_pdfa_que_nao_passa_nao_sao_entregues_como_pdfa(contas, executor, monkeypatch):
    ana = contas["ana"]
    _validador(monkeypatch, padrao="3b")
    d, t = _anexar(ana, executor, [("nota.txt", b"abc")], pdfa=True)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pdfa_nao_conforme", t
    assert "PDF/A-3b" in t["erro"]["mensagem"] and _versoes(ana, d) == 1


# ---------------------------------------------------------------------------- HTML em PDF
_PAGINA = ("<!doctype html><meta charset='utf-8'><title>t</title><body>" + "<p>Linha de texto comum para medir o tamanho.</p>" * 30).encode()


def _de_documento(conta, nome: str, dados: bytes, **campos):
    return conta.post("/api/v1/arquivos/de-documento", files={"arquivo": (nome, dados, "application/octet-stream")}, data=campos)


def _documento(conta, r) -> PdfReader:
    assert r.status_code == 201, r.text
    return PdfReader(io.BytesIO(conta.get(f"/api/v1/versoes/{r.json()['versao_atual']['id']}/conteudo").content))


def _corpo_da_letra(leitor: PdfReader) -> float:
    medidas: list[float] = []
    leitor.pages[0].extract_text(visitor_text=lambda t, cm, tm, fonte, corpo: medidas.append(corpo * abs(tm[0]) * abs(cm[0])) if t.strip() else None)
    return max(medidas)


def test_tamanho_do_conteudo_da_pagina_html(contas):
    ana = contas["ana"]
    normal = _corpo_da_letra(_documento(ana, _de_documento(ana, "p.html", _PAGINA)))
    for tamanho in (10, 50, 200, 300):
        medida = _corpo_da_letra(_documento(ana, _de_documento(ana, "p.htm", _PAGINA, tamanho_conteudo=str(tamanho))))
        assert medida == pytest.approx(normal * tamanho / 100, rel=0.05), tamanho


@pytest.mark.parametrize("nome, dados, tamanho", [("p.html", _PAGINA, "9"), ("p.html", _PAGINA, "301"), ("p.html", _PAGINA, "abc"), ("p.md", b"# Oi", "150")])
def test_tamanho_do_conteudo_que_nao_se_aplica_e_recusado(contas, nome, dados, tamanho):
    r = _de_documento(contas["ana"], nome, dados, tamanho_conteudo=tamanho)
    assert r.status_code == 422, r.text


# ---------------------------------------------------------------------------- imagens em PDF
def _tiff(*quadros: tuple[int, int], declarar: tuple[int, int] | None = None, laco: bool = False, compressao: int = 1, giro: int = 0,
          dpi: tuple[int, int] | None = None, pontos: bytes | None = None) -> bytes:
    """TIFF em tons de cinza, sem compressão, um quadro por página. `declarar`: medidas no cabeçalho diferentes das dos dados;
    `laco`: o último quadro aponta de volta para o primeiro; `giro`: o campo Orientation; `dpi`: a resolução de cada lado."""
    saida, onde_apontar = bytearray(b"II*\x00" + bytes(4)), 4
    primeiro = 0
    for largura, altura in quadros:
        inicio, dados = len(saida), pontos or bytes(largura * altura)
        saida += dados + bytes(len(dados) % 2)
        w, h = declarar or (largura, altura)
        campos = [(256, 4, w), (257, 4, h), (258, 3, 8), (259, 3, compressao), (262, 3, 1), (273, 4, inicio), *([(274, 3, giro)] if giro else []),
                  (277, 3, 1), (278, 4, h), (279, 4, len(dados))]
        if dpi:
            for campo, valor in zip((282, 283), dpi):
                campos.append((campo, 5, len(saida)))
                saida += struct.pack("<II", valor * 10, 10)
            campos.append((296, 3, 2))
        diretorio = len(saida)
        saida[onde_apontar:onde_apontar + 4] = struct.pack("<I", diretorio)
        primeiro = primeiro or diretorio
        saida += struct.pack("<H", len(campos)) + b"".join(struct.pack("<HHII", c, t, 1, v) for c, t, v in campos)
        onde_apontar = len(saida)
        saida += struct.pack("<I", primeiro if laco else 0)
    return bytes(saida)


def _de_imagens(conta, *arquivos: bytes, **campos):
    return conta.post("/api/v1/arquivos/de-imagens",
                      files=[("arquivos", (f"i{n}", d, "application/octet-stream")) for n, d in enumerate(arquivos)], data=campos)


def _medidas(leitor: PdfReader) -> list[tuple[float, float]]:
    return [(round(float(p.mediabox.width)), round(float(p.mediabox.height))) for p in leitor.pages]


def test_tiff_de_varias_paginas_vira_um_pdf_com_todas(contas):
    ana = contas["ana"]
    tiff = _tiff((100, 200), (300, 120), (50, 50))
    r = _de_imagens(ana, tiff, png(80, 40), ajuste="fitDocumentToImage")
    assert _medidas(_documento(ana, r)) == [(100, 200), (300, 120), (50, 50), (80, 40)]


_CANTO = bytes([0, 255, 255] + [255] * 3)   # 3 colunas e 2 linhas: só o canto de cima, à esquerda, é preto


def _canto_escuro(pagina) -> tuple[str, str]:
    """Em que canto da página fica o único ponto preto da imagem: vai do ponto da imagem à página pela matriz do desenho."""
    matriz = [float(x) for x in re.search(rb"((?:[-\d.]+\s+){6})cm\s*/\S+\s+Do", pagina.get_contents().get_data()).group(1).split()]
    a, b, c, d, e, f = matriz
    u, v = 1 / 6, 3 / 4
    x, y = a * u + c * v + e, b * u + d * v + f
    return ("esquerda" if x < float(pagina.mediabox.width) / 2 else "direita", "baixo" if y < float(pagina.mediabox.height) / 2 else "cima")


@pytest.mark.parametrize("giro, medida, canto", [
    (1, (3, 2), ("esquerda", "cima")), (2, (3, 2), ("direita", "cima")), (3, (3, 2), ("direita", "baixo")), (4, (3, 2), ("esquerda", "baixo")),
    (5, (2, 3), ("esquerda", "cima")), (6, (2, 3), ("direita", "cima")), (7, (2, 3), ("direita", "baixo")), (8, (2, 3), ("esquerda", "baixo"))])
def test_tiff_marcado_como_girado_ou_espelhado_sai_como_deve_ser_visto(contas, giro, medida, canto):
    ana = contas["ana"]
    pagina, = _documento(ana, _de_imagens(ana, _tiff((3, 2), giro=giro, pontos=_CANTO), ajuste="fitDocumentToImage")).pages
    assert (round(float(pagina.mediabox.width)), round(float(pagina.mediabox.height))) == medida and _canto_escuro(pagina) == canto


def test_tiff_girado_no_meio_de_outras_imagens_e_no_papel_a4(contas):
    ana = contas["ana"]
    leitor = _documento(ana, _de_imagens(ana, png(400, 100), _tiff((400, 100), giro=6), _tiff((400, 100))))
    assert _medidas(leitor) == [(842, 595), (595, 842), (842, 595)]
    a, b, c, d, e, f = [float(x) for x in re.search(rb"((?:[-\d.]+\s+){6})cm\s*/\S+\s+Do", leitor.pages[1].get_contents().get_data()).group(1).split()]
    assert (a, d) == (0, 0) and abs(b) == pytest.approx(842, abs=1) and abs(c) == pytest.approx(842 / 4, abs=1), "em pé, inteira e sem deformar"
    assert e == pytest.approx((595 - 842 / 4) / 2, abs=1)


@pytest.mark.parametrize("dpi, medida", [((204, 98), (170, 223)), ((98, 204), (107, 82)), ((300, 300), (170, 107)), ((300, 1), (170, 107)), ((0, 98), (170, 107))])
def test_fax_com_resolucao_diferente_em_cada_lado_nao_sai_achatado(contas, dpi, medida):
    ana = contas["ana"]
    quadro = (170, 107) if dpi != (98, 204) else (107, 170)
    leitor = _documento(ana, _de_imagens(ana, _tiff(quadro, dpi=dpi), ajuste="fitDocumentToImage"))
    assert _medidas(leitor) == [medida]


@pytest.mark.parametrize("arquivo, trecho", [(_tiff((8, 8), compressao=34712), "Imagem 2"), (_tiff((8, 8), compressao=8), "TIFF")])
def test_tiff_que_o_nucleo_nao_le_nao_parece_queda_do_servidor(contas, arquivo, trecho):
    r = _de_imagens(contas["ana"], png(8, 8), arquivo)
    assert r.status_code == 422 and trecho in r.json()["erro"]["mensagem"] and "compressão" in r.json()["erro"]["mensagem"], r.text


@pytest.mark.parametrize("arquivo, trecho", [
    (_tiff((10, 10), declarar=(60_000, 60_000)), "pixels"), (_tiff((10, 10), (10, 10), laco=True), "TIFF"),
    (_tiff(*[(2, 2)] * 201), "páginas"), (b"II+\x00" + bytes(64), "PNG"), (b"II*\x00" + struct.pack("<I", 4000) + bytes(64), "TIFF")])
def test_tiff_hostil_e_recusado_antes_do_nucleo(contas, monkeypatch, arquivo, trecho):
    chamadas = []
    monkeypatch.setattr(Stirling, "chamar", lambda self, endpoint, *a, **k: chamadas.append(endpoint))
    r = _de_imagens(contas["ana"], arquivo)
    assert r.status_code == 422 and trecho in r.json()["erro"]["mensagem"] and not chamadas, r.text


def test_varios_tiffs_somam_no_limite_de_paginas(contas, monkeypatch):
    monkeypatch.setattr(Stirling, "chamar", lambda self, endpoint, *a, **k: pytest.fail("não devia chegar ao núcleo"))
    r = _de_imagens(contas["ana"], _tiff(*[(2, 2)] * 150), _tiff(*[(2, 2)] * 60))
    assert r.status_code == 422 and "páginas" in r.json()["erro"]["mensagem"], r.text


def test_deitar_a_pagina_quando_a_imagem_e_larga(contas):
    ana, larga = contas["ana"], png(400, 100)
    assert _medidas(_documento(ana, _de_imagens(ana, larga))) == [(842, 595)]          # o de sempre
    assert _medidas(_documento(ana, _de_imagens(ana, larga, deitar="false"))) == [(595, 842)]


def test_deitar_vale_no_envio_em_partes(contas, executor):
    ana, larga = contas["ana"], png(400, 100)
    for extra, esperado in (({}, (842, 595)), ({"deitar": False}, (595, 842))):
        envio = _mandar_tudo(ana, larga, tipo="imagens", nome="Larga", arquivos=[{"nome": "a.png", "tamanho": len(larga)}], **extra)
        assert ana.post(f"/api/v1/envios/{envio['id']}/concluir", json={}).status_code == 202
        executor.executar_pendentes()
        r = ana.get(f"/api/v1/envios/{envio['id']}").json()
        assert r["estado"] == "concluido", r
        dados = ana.get(f"/api/v1/versoes/{r['resultado']['versao_atual']['id']}/conteudo").content
        assert _medidas(PdfReader(io.BytesIO(dados))) == [esperado]


def test_o_celular_continua_so_com_foto(contas, app):
    s = contas["ana"].post("/api/v1/envios-celular", json={}).json()
    token = s["url"].rsplit("/m/", 1)[1]
    r = TestClient(app).post(f"/api/v1/celular/{token}/arquivos", files=[("arquivos", ("a.tif", _tiff((10, 10)), "image/tiff"))])
    assert r.status_code == 422, r.text
    contas["ana"].delete(f"/api/v1/envios-celular/{s['id']}")


# ---------------------------------------------------------------------------- mensagem do Outlook e anexos de e-mail
_ENVIADA = 134_100_000_000_000_000   # 2025-12-12 08:00 UTC, em FILETIME
_DE = ("João Ávila", "joao@exemplo.com.br")
_PARA = ((1, "Ana Souza", "ana@exemplo.com.br"), (2, "Bruno", "bruno@exemplo.com.br"), (3, "Carla", "carla@exemplo.com.br"))


def _texto_de(conta, r) -> str:
    return " ".join(" ".join(p.extract_text() for p in _documento(conta, r).pages).split())


def test_mensagem_do_outlook_vira_pdf_com_o_cabecalho_em_portugues(contas):
    ana = contas["ana"]
    m = sinteticos.msg("Proposta de acordo — ação", html="<p>Prezada, segue a <b>proposta</b>.</p>", remetente=_DE, destinatarios=_PARA, enviada=_ENVIADA,
                       identificador="<abc@exemplo.com.br>", anexos=({"nome": "Cálculo.xlsx", "dados": b"x" * 5000},))
    r = _de_documento(ana, "Proposta.msg", m)
    texto = _texto_de(ana, r)
    for trecho in ("Proposta de acordo — ação", "De: João Ávila <joao@exemplo.com.br>", "Para: Ana Souza <ana@exemplo.com.br>", "Cc: Bruno <bruno@exemplo.com.br>",
                   "Cco: Carla <carla@exemplo.com.br>", "Data: 12/12/2025 08:00:00 (UTC+00:00)", "Identificador: <abc@exemplo.com.br>",
                   "Prezada, segue a proposta.", "Anexos (1)", "Cálculo.xlsx (5 KB)", "Os anexos não fazem parte deste PDF."):
        assert trecho in texto, (trecho, texto)
    assert r.json()["nome"] == "Proposta.pdf" and "anexos_salvos" not in r.json()


def test_mensagem_do_outlook_usa_os_cabecalhos_do_transporte_e_a_imagem_colada(contas):
    ana = contas["ana"]
    cabecalhos = ("Microsoft Mail Internet Headers Version 2.0\r\nReceived: from x\r\nFrom: =?utf-8?q?Jo=C3=A3o?= <joao@fora.com.br>\r\n"
                  "To: ana@exemplo.com.br\r\nSubject: outro\r\nDate: Mon, 07 Dec 2026 23:30:00 -0300\r\n\r\n")
    m = sinteticos.msg(cabecalhos=cabecalhos, html='<p>Veja:</p><img src="cid:print1">', enviada=_ENVIADA,
                       anexos=({"nome": "print.png", "dados": png(40, 40), "cid": "print1", "tipo": "image/png"},))
    r = _de_documento(ana, "a.msg", m)
    texto = _texto_de(ana, r)
    assert "De: João <joao@fora.com.br>" in texto and "Data: 07/12/2026 23:30:00 (UTC−03:00)" in texto and "Proposta" in texto, texto
    assert "Anexos" not in texto and len(_documento(ana, r).pages[0].images) == 1


_INTIMACAO = "Intimação da sessão: não há prazo."


@pytest.mark.parametrize("codigos, codificacao, meta", [
    ({}, "utf-8", True), ({}, "utf-8", False), ({0x3FFD: 1252}, "utf-8", True), ({0x3FDE: 1252}, "utf-8", True), ({0x3FDE: 65001}, "utf-8", False),
    ({0x3FDE: 1252}, "cp1252", False), ({0x3FDE: 28591}, "cp1252", True), ({}, "cp1252", True), ({0x3FFD: 1252}, "cp1252", False), ({0x3FDE: 65001}, "cp1252", True)])
def test_acentos_da_mensagem_do_outlook_seja_qual_for_o_codigo_gravado(contas, codigos, codificacao, meta):
    """O Outlook nem sempre grava o código do HTML, ou grava o do Windows num HTML que está em UTF-8."""
    declara = f'<meta http-equiv="Content-Type" content="text/html; charset={"utf-8" if codificacao == "utf-8" else "windows-1252"}">' if meta else ""
    m = sinteticos.msg(html=(declara + f"<p>{_INTIMACAO}</p>").encode(codificacao), codigos=codigos)
    assert _INTIMACAO in _texto_de(contas["ana"], _de_documento(contas["ana"], "a.msg", m))


def test_mensagem_so_de_texto_e_mensagem_anexada(contas):
    ana = contas["ana"]
    r = _de_documento(ana, "a.msg", sinteticos.msg(texto="Linha um\r\n    recuada", anexos=({"mensagem": "Re: audiência"},)))
    texto = _texto_de(ana, r)
    assert "Linha um" in texto and "E-mail anexado: Re: audiência" in texto and r.json()["avisos"] == []


def test_formatacao_que_nao_e_lida_e_avisada_ou_recusada(contas):
    ana = contas["ana"]
    r = _de_documento(ana, "a.msg", sinteticos.msg(texto="Só o texto.", rtf=b"\x00" * 32))
    assert r.status_code == 201 and "formatação" in r.json()["avisos"][0], r.text
    r = _de_documento(ana, "a.msg", sinteticos.msg(texto=None, rtf=b"\x00" * 32))
    assert r.status_code == 422 and "Outlook" in r.json()["erro"]["mensagem"], r.text


@pytest.mark.parametrize("dados", [b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(3000), sinteticos.doc_antigo("Um Word renomeado"),
                                   sinteticos.msg()[:2000], b"texto qualquer"])
def test_o_que_nao_e_mensagem_do_outlook_e_recusado(contas, dados):
    r = _de_documento(contas["ana"], "a.msg", dados)
    assert r.status_code == 422 and "Outlook" in r.json()["erro"]["mensagem"], r.text


def test_mensagem_com_anexos_que_repetem_o_mesmo_conteudo_para_no_limite():
    """Centenas de entradas apontando para a mesma cadeia grande fariam o servidor lê-la centenas de vezes."""
    anexos = tuple({"nome": f"a{i}.bin", "dados": bytes(8)} for i in range(60))
    m = bytearray(sinteticos.msg(anexos=({"nome": "grande.bin", "dados": b"g" * 300_000}, *anexos)))
    marca = "__substg1.0_37010102\0".encode("utf-16-le")
    posicoes = [i for i in range(0, len(m) - 128, 128) if m[i:i + len(marca)] == marca]
    grande = max(posicoes, key=lambda i: struct.unpack_from("<Q", m, i + 120)[0])
    for i in posicoes:
        m[i + 116:i + 128] = m[grande + 116:grande + 128]
    with pytest.raises(msg.MsgInvalida):
        msg.ler(bytes(m))


def _com_anexos(extensao: str, anexos: list[tuple[str, bytes]]) -> bytes:
    if extensao == "msg":
        return sinteticos.msg("Com anexos", anexos=tuple({"nome": n, "dados": d} for n, d in anexos))
    return _email(anexos=anexos, Subject="Com anexos")


@pytest.mark.parametrize("extensao", ["eml", "msg"])
def test_anexos_guardados_dentro_do_pdf(contas, extensao):
    ana = contas["ana"]
    contrato, planilha = sinteticos.anexo(), "item;valor\n1;2\n".encode()
    anexos = [("Contrato.pdf", contrato), ("cálculo.csv", planilha), ("contrato.PDF", b"outro"), ("instalar.exe.", b"MZ"), ("vazio.txt", b"")]
    r = _de_documento(ana, f"a.{extensao}", _com_anexos(extensao, anexos), anexos="guardar")
    leitor = _documento(ana, r)
    assert {a.name: a.content for a in leitor.attachment_list} == {"Contrato.pdf": contrato, "cálculo.csv": planilha, "contrato (2).PDF": b"outro"}
    texto = " ".join(" ".join(p.extract_text() for p in leitor.pages).split())
    assert texto.count("guardado dentro deste PDF") == 3 and "programas, scripts" in texto and "está vazio" in texto, texto
    assert "não fazem parte" not in texto and r.json()["avisos"] == ["2 anexos não foram guardados. O motivo está na lista no fim do PDF."]


def test_anexos_demais_ou_grandes_demais_ficam_de_fora_e_sao_ditos(contas, monkeypatch):
    ana = contas["ana"]
    monkeypatch.setattr(regras_de_anexo, "MAX_TOTAL", 1000)
    monkeypatch.setattr(regras_de_anexo, "MAX_ARQUIVOS", 2)
    r = _de_documento(ana, "a.eml", _com_anexos("eml", [("a.txt", b"a" * 600), ("b.txt", b"b" * 600), ("c.txt", b"c"), ("d.txt", b"d")]), anexos="guardar")
    assert sorted(a.name for a in _documento(ana, r).attachment_list) == ["a.txt", "c.txt"]
    assert r.json()["avisos"] == ["2 anexos não foram guardados. O motivo está na lista no fim do PDF."]


@pytest.mark.parametrize("extensao", ["eml", "msg"])
def test_cada_pdf_anexado_vira_um_documento_ao_lado(contas, extensao):
    ana = contas["ana"]
    contrato = sinteticos.anexo()
    anexos = [("Contrato.pdf", contrato), ("nota.txt", b"abc"), ("falso.pdf", b"isto nao e um pdf"), ("../../Recibo", contrato)]
    r = _de_documento(ana, f"Caso.{extensao}", _com_anexos(extensao, anexos), anexos="salvar", pasta="/Caso")
    assert r.status_code == 201, r.text
    salvos = r.json()["anexos_salvos"]
    assert [(s["nome"], s["pasta"]) for s in salvos] == [("Contrato.pdf", "/Caso"), ("_.._Recibo.pdf", "/Caso")], salvos
    assert ana.get(f"/api/v1/versoes/{salvos[0]['versao_atual']['id']}/conteudo").content == contrato
    texto = _texto_de(ana, r)
    assert texto.count("salvo como documento à parte") == 2 and "não é PDF" in texto and not list(_documento(ana, r).attachment_list), texto
    assert r.json()["avisos"] == ["2 anexos não foram salvos como documentos. O motivo está na lista no fim do PDF."]


def test_anexo_que_a_politica_recusa_nao_vira_documento(contas, monkeypatch):
    ana = contas["ana"]

    def recusar(_pol, dados):
        raise politicas.ViolacaoPolitica("teste", "Arquivo recusado pela regra do escritório.")

    monkeypatch.setattr(politicas, "conferir_entrada", recusar)
    r = _de_documento(ana, "a.eml", _com_anexos("eml", [("Contrato.pdf", sinteticos.anexo())]), anexos="salvar")
    assert r.status_code == 201 and "anexos_salvos" not in r.json(), r.text
    assert "regra do escritório" in _texto_de(ana, r)


def test_email_sem_anexos_avisa_e_outro_formato_recusa_a_escolha(contas):
    ana = contas["ana"]
    r = _de_documento(ana, "a.eml", _email(), anexos="salvar")
    assert r.status_code == 201 and r.json()["avisos"] == ["O e-mail não tem anexos."], r.text
    assert _de_documento(ana, "p.html", _PAGINA, anexos="guardar").status_code == 422
    assert _de_documento(ana, "a.eml", _email(), anexos="apagar").status_code == 422


# ---------------------------------------------------------------------------- tela
_TELA = r"""
const fixos = { "#envio": new No("input"), "#conteudo": new No("div"), "#avisos": avisos };
document.querySelector = (s) => fixos[s] || null;
const { app, estado } = base;
estado.secao = "arquivos"; estado.pasta = null; estado.escopo = "meus";
app.carregarArquivos = async () => {}; app.atualizarTudo = () => {};
await import(new URL("bancada.js", web));
app.carregarArquivos = async () => {};
const pedidos = [];
globalThis.fetch = async (caminho, o) => {
  pedidos.push([caminho, Object.fromEntries([...o.body.entries()].map(([k, v]) => [k, typeof v === "string" ? v : v.name]))]);
  return { ok: true, status: 201, json: async () => ({ nome: "x.pdf", pasta: "/", avisos: [], anexos_salvos: caminho.endsWith("de-documento") ? [{ nome: "Contrato.pdf" }] : undefined }) };
};
const arquivo = (nome, tipo = "") => new File(["x"], nome, { type: tipo });
const dialogo = () => corpo.todos("dialog").at(-1);
const enviar = () => Promise.all(dialogo().querySelector("form").ouvintes.submit.map((f) => f({ preventDefault() {} })));
const selects = () => dialogo().todos("select");
const primeiras = () => { for (const s of selects()) s.value = s.filhos[0].value; };
"""


def test_tela_manda_as_escolhas_das_imagens():
    executar(_TELA + r"""
    let fim = app.enviarArquivos([arquivo("a.tif", "image/tiff"), arquivo("b.png", "image/png")]); await esperar();
    primeiras();
    const deitar = dialogo().querySelector("#img-deitar");
    assert.equal(deitar.getAttribute("checked"), ""); deitar.checked = true;   // já vem marcado, como era
    await enviar(); await fim;
    assert.deepEqual(pedidos.map((p) => p[0]), ["/api/v1/arquivos/de-imagens"]);
    assert.equal(pedidos[0][1].deitar, "true");

    pedidos.length = 0;
    fim = app.enviarArquivos([arquivo("a.tiff", "image/tiff"), arquivo("b.png", "image/png")]); await esperar();
    primeiras();
    selects()[0].value = "varios"; await selects()[0].disparar("change");
    dialogo().querySelector("#img-deitar").checked = false;
    await enviar(); await fim;
    assert.deepEqual(pedidos.map((p) => [p[1].nome, p[1].arquivos, p[1].deitar]), [["a.pdf", "a.tiff", "false"], ["b.pdf", "b.png", "false"]]);
    """)


def test_tela_pergunta_o_que_fazer_com_anexos_e_com_o_tamanho_da_pagina():
    executar(_TELA + r"""
    let fim = app.enviarArquivos([arquivo("a.msg"), arquivo("p.html", "text/html"), arquivo("n.md")]); await esperar();
    assert.equal(selects()[0].filhos.map((o) => o.value).join(), "listar,guardar,salvar");
    selects()[0].value = "salvar";
    const tamanho = dialogo().querySelector("input");
    tamanho.value = "5"; await enviar(); assert.match(dialogo().textContent, /de 10 a 300/); assert.equal(pedidos.length, 0);
    tamanho.value = "150"; await enviar(); await fim;
    assert.deepEqual(pedidos.map((p) => p[1]), [{ arquivo: "a.msg", pasta: "/", anexos: "salvar" }, { arquivo: "p.html", pasta: "/", tamanho_conteudo: "150" },
      { arquivo: "n.md", pasta: "/" }]);
    assert.match(avisos.textContent, /1 anexo salvo como documento/);

    pedidos.length = 0;   // com os padrões, o pedido é o de sempre
    fim = app.enviarArquivos([arquivo("a.eml")]); await esperar(); primeiras(); await enviar(); await fim;
    assert.deepEqual(pedidos.map((p) => p[1]), [{ arquivo: "a.eml", pasta: "/" }]);

    pedidos.length = 0;   // desistir não converte o que tinha escolha; o resto segue
    fim = app.enviarArquivos([arquivo("a.eml"), arquivo("n.md")]); await esperar();
    botaoDe(dialogo(), "Cancelar").disparar("click"); await fim;
    assert.deepEqual(pedidos.map((p) => p[1].arquivo), ["n.md"]);
    """)


def test_anexo_que_a_politica_recusa_tambem_nao_entra_no_pdf(contas, monkeypatch):
    """Guardar dentro do PDF não pode ser o caminho para pôr para dentro o que a regra de entrada recusa."""
    ana = contas["ana"]

    def recusar(_pol, dados):
        raise politicas.ViolacaoPolitica("teste", "Arquivo recusado pela regra do escritório.")

    monkeypatch.setattr(politicas, "conferir_entrada", recusar)
    r = _de_documento(ana, "a.eml", _com_anexos("eml", [("Contrato.pdf", sinteticos.anexo()), ("nota.txt", b"abc"), ("quebrado.pdf", b"%PDF-1.7 pela metade")]),
                      anexos="guardar")
    assert [a.name for a in _documento(ana, r).attachment_list] == ["nota.txt"]
    assert "regra do escritório" in _texto_de(ana, r)


def test_destinatario_com_sinal_de_reenvio_continua_em_cc_e_cco(contas):
    m = sinteticos.msg(texto="Texto.", destinatarios=((1, "Ana", "a@x.com"), (0x80000002, "Bruno", "b@x.com"), (0x10000003, "Carla", "c@x.com")))
    texto = _texto_de(contas["ana"], _de_documento(contas["ana"], "a.msg", m))
    assert "Para: Ana <a@x.com> Cc: Bruno <b@x.com> Cco: Carla <c@x.com>" in texto, texto


def test_mensagem_com_pastas_que_apontam_para_a_mesma_arvore_para_no_limite():
    """Cada destinatário e cada anexo percorria a árvore toda outra vez: 2,5 MB custavam 10 segundos ou mais de servidor."""
    arvore = {"__properties_version1.0": bytes(32), "grande": {f"x{i:04d}": b"" for i in range(2000)}}
    arvore.update({f"__attach_version1.0_#{i:08X}": {} for i in range(100)})
    m = bytearray(sinteticos.composto(arvore))

    def filho(nome: str) -> int:   # onde a entrada do diretório guarda o primeiro dos filhos
        marca = (nome + "\0").encode("utf-16-le").ljust(64, b"\0") + struct.pack("<H", 2 * len(nome) + 2)
        return m.index(marca) + 76

    for i in range(100):
        a = filho(f"__attach_version1.0_#{i:08X}")
        m[a:a + 4] = m[filho("grande"):filho("grande") + 4]
    with pytest.raises(msg.MsgInvalida):
        msg.ler(bytes(m))


@pytest.mark.parametrize("extensao", ["eml", "msg"])
def test_anexo_que_estoura_a_cota_nao_deixa_objeto_no_disco(contas, estado, extensao):
    """O banco desfazia tudo, mas o PDF do e-mail e os anexos já gravados ficavam no disco, sem registro, a cada tentativa."""
    ana = contas["ana"]
    grande = sinteticos.anexo() + b"\n%" + b"x" * 3_000_000
    mensagem = _com_anexos(extensao, [("um.pdf", sinteticos.anexo()), ("dois.pdf", grande)])
    org = estado.banco.um("SELECT organizacao_id AS id FROM usuarios WHERE id::text = %s", (ana.id,))["id"]
    uso = int(estado.banco.um("SELECT coalesce(sum(tamanho), 0) AS n FROM blobs WHERE organizacao_id = %s", (org,))["n"])
    objetos = lambda: {a for a in (Path(estado.config.dir_dados) / "objetos").rglob("*") if a.is_file()}
    antes = objetos()
    estado.banco.executar("UPDATE organizacoes SET cota_bytes = %s WHERE id = %s", (uso + 1_000_000, org))
    try:
        r = _de_documento(ana, f"a.{extensao}", mensagem, anexos="salvar")
    finally:
        estado.banco.executar("UPDATE organizacoes SET cota_bytes = NULL WHERE id = %s", (org,))
    assert r.status_code == 507 and r.json()["erro"]["codigo"] == "cota_excedida", r.text
    assert objetos() == antes
