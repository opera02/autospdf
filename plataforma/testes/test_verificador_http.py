"""Modo "servico": o PdfCraft roda num processo separado atrás de HTTP (como no contêiner verificador)."""

from __future__ import annotations

import io
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from pypdf import PdfReader

from autospdf import sinteticos
from autospdf.adaptadores.pdfcraft import FalhaExecucao
from autospdf.verificador import ClienteVerificador
from conftest import PDFCRAFT, RAIZ, TESSERACT


def _porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def verificador(tmp_path_factory):
    if not Path(PDFCRAFT).exists():
        pytest.skip("pdfcraft-cli ausente")
    token = secrets.token_urlsafe(32)
    porta = _porta_livre()
    tmp = tmp_path_factory.mktemp("verificador-tmp")
    env = {**os.environ, "AUTOSPDF_VERIFICADOR_TOKEN": token, "AUTOSPDF_PDFCRAFT_CLI": PDFCRAFT,
           "AUTOSPDF_DIR_TEMP": str(tmp), "AUTOSPDF_MAX_UPLOAD_MB": "2", "AUTOSPDF_MAX_ARQUIVO_MB": "6", "AUTOSPDF_VERIFICADOR_HOST": "127.0.0.1", "AUTOSPDF_TESSERACT": TESSERACT,
           "PYTHONPATH": str(RAIZ / "plataforma")}
    # Registros em arquivo: num PIPE que ninguém lê, o serviço trava quando o canal enche.
    registros = open(tmp_path_factory.mktemp("verificador-registros") / "stderr.txt", "w+b")
    proc = subprocess.Popen([sys.executable, "-m", "autospdf", "verificador", "--porta", str(porta)], env=env,
                            stdout=subprocess.DEVNULL, stderr=registros)
    proc.registros = registros
    url = f"http://127.0.0.1:{porta}"
    for _ in range(100):
        try:
            if httpx.get(url + "/saude", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("verificador não subiu")
    yield url, token, tmp, proc
    proc.terminate()
    proc.wait(timeout=10)
    registros.close()


def _grande() -> bytes:
    """Uma petição com 3 MB a mais: acima de um pedido (2 MB, neste serviço), dentro do limite do arquivo (6 MB)."""
    from pypdf import PdfWriter
    from pypdf.generic import NameObject, StreamObject

    w = PdfWriter(clone_from=io.BytesIO(sinteticos.peticao()))
    s = StreamObject()
    s.set_data(secrets.token_bytes(3 * 1024 * 1024))
    w.root_object[NameObject("/PieceInfo")] = w._add_object(s)
    saida = io.BytesIO()
    w.write(saida)
    return saida.getvalue()


def test_operacoes_do_documento_inteiro_aceitam_arquivo_maior_que_um_pedido(verificador):
    """O arquivo fica no disco do serviço, e a memória dada ao PdfCraft cresce com ele (ADR 83)."""
    url, token, tmp, _ = verificador
    cli, pdf = ClienteVerificador(url, token, timeout_s=30), _grande()
    paginas = len(PdfReader(io.BytesIO(pdf)).pages)
    assert len(cli.informacao_oculta(pdf)["revisoes"]) == 1
    assert cli.verificar_acessibilidade(pdf)["regras"]
    assert len(PdfReader(io.BytesIO(cli.remover_oculto(pdf, ["metadata"]))).pages) == paginas
    novo, feito = cli.corrigir_acessibilidade(pdf, titulo="Autos", idioma="pt-BR", ordem_tabulacao=True, marcar_texto=True)
    assert PdfReader(io.BytesIO(novo)).metadata.title == "Autos" and feito["regras"]["title"] == "passed"
    novo = cli.cabecalho_rodape(pdf, textos={"footer_center": "Folha <<1>>"}, fonte="Helvetica", tamanho=9, cor="#000000", encolher=False, substituir=False,
                                passos=[{"paginas": [[1, paginas]], "numero": 1}])
    assert f"Folha {paginas}" in PdfReader(io.BytesIO(novo)).pages[-1].extract_text()
    (r,) = _bates(url, token, [pdf], prefixo="G-")
    assert (r.primeiro, r.ultimo) == (7, 6 + paginas) and "G-0007" in PdfReader(io.BytesIO(r.dados)).pages[0].extract_text()
    novo, feito = cli.executar_javascript(pdf, None, abertura=[], botao="")
    assert len(PdfReader(io.BytesIO(novo)).pages) == paginas
    assert list(tmp.iterdir()) == []


def test_edicoes_por_paginas_continuam_no_limite_de_um_pedido(verificador):
    """Quem manda só as páginas do pedido é a plataforma (recorte.py); a verificação só lê (ADR 79)."""
    url, token, _, _ = verificador
    cab = {"X-Verificador-Token": token}
    corpo = sinteticos.anexo() + b"\n%" + b"x" * (4 * 1024 * 1024)
    assert httpx.post(f"{url}/auditar", content=corpo, headers=cab, timeout=60).status_code == 200
    for rota, tamanho in (("/auditar", 7 * 1024 * 1024), ("/campos", 4 * 1024 * 1024)):
        with socket.create_connection(("127.0.0.1", int(url.rsplit(":", 1)[1])), timeout=10) as s:   # a recusa vem antes do corpo
            s.sendall(f"POST {rota} HTTP/1.1\r\nHost: x\r\nX-Verificador-Token: {token}\r\nContent-Length: {tamanho}\r\n\r\n".encode())
            assert b" 413 " in s.recv(200).split(b"\r\n")[0] + b" "


def test_quatro_cenarios_via_http(verificador):
    url, token, tmp, _ = verificador
    cli = ClienteVerificador(url, token, timeout_s=30)
    assert cli.saude()
    r = cli.auditar(sinteticos.anexo_tarja_falsa())
    assert r.estado == "indicios" and r.achados[0].pagina == 1 and r.achados[0].texto_extraivel
    assert cli.auditar(sinteticos.anexo_marca_pendente()).estado == "indicios"
    assert cli.auditar(sinteticos.anexo_tarja_aplicada()).estado == "sem_indicios"
    assert cli.auditar(sinteticos.anexo()).estado == "sem_indicios"
    falha = cli.auditar(sinteticos.pdf_corrompido())
    assert falha.estado == "inconclusiva" and falha.codigo == "arquivo_ilegivel"
    assert list(tmp.iterdir()) == []  # temporários removidos no serviço


def test_resposta_http_sem_dados_sigilosos(verificador):
    url, token, _, _ = verificador
    bruto = httpx.post(url + "/auditar", content=sinteticos.anexo_tarja_falsa(), headers={"X-Verificador-Token": token}).text
    assert sinteticos.TRECHO_SIGILOSO not in bruto and "000.111.222-33" not in bruto and "entrada.pdf" not in bruto
    assert set(json.loads(bruto)) >= {"estado", "achados"}


def test_token_e_limites(verificador):
    url, token, _, _ = verificador
    pdf = sinteticos.anexo()
    assert httpx.post(url + "/auditar", content=pdf).status_code == 401
    assert httpx.post(url + "/auditar", content=pdf, headers={"X-Verificador-Token": token[:-1] + "x"}).status_code == 401
    try:  # acima do limite: 413 e conexão encerrada sem ler o corpo (o cliente pode ver só o encerramento)
        assert httpx.post(url + "/auditar", content=b"x" * (7 * 1024 * 1024), headers={"X-Verificador-Token": token}).status_code == 413
    except httpx.ReadError:
        pass
    assert httpx.get(url + "/saude").status_code == 200  # o serviço continua de pé
    assert httpx.get(url + "/qualquer").status_code == 404
    # Cliente com token errado não "passa": vira inconclusiva.
    assert ClienteVerificador(url, "errado" * 5).auditar(pdf).estado == "inconclusiva"


def test_servico_fora_do_ar_e_inconclusiva():
    r = ClienteVerificador(f"http://127.0.0.1:{_porta_livre()}", "x" * 30, timeout_s=2).auditar(sinteticos.anexo())
    assert r.estado == "inconclusiva" and r.codigo == "verificador_indisponivel"


def test_plataforma_em_modo_servico(verificador, estado, contas, config):
    """Fluxo completo: a plataforma enfileira, o executor envia só os bytes autorizados ao serviço e grava o resultado."""
    import dataclasses

    from autospdf.trabalhos import Executor

    url, token, _, proc = verificador
    if proc.poll() is not None:
        pytest.skip("serviço encerrado por teste anterior")
    ex = Executor(estado.banco, estado.arm, estado.stirling, None, dataclasses.replace(config, pdfcraft_modo="servico"),
                  verificador=ClienteVerificador(url, token, timeout_s=30))
    ana = contas["ana"]
    d = ana.enviar("Via serviço.pdf", sinteticos.anexo_tarja_falsa()).json()
    r, t = ana.operar("verificar_tarjas", [d["versao_atual"]["id"]], ex)
    assert t["estado"] == "concluido" and t["resultado"]["estado"] == "indicios", t
    v = ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/verificacoes").json()["verificacoes"][0]
    assert v["estado"] == "indicios" and v["achados"][0]["pagina"] == 1
    ids = [ana.enviar(n, sinteticos.anexo()).json()["versao_atual"]["id"] for n in ("S1.pdf", "S2.pdf")]
    r, t = ana.operar("bates_varios", ids, ex, prefixo="SV-", digitos=3)
    assert t["estado"] == "concluido" and [i["primeiro"] for i in t["resultado"]["conferencia"]["intervalos"]] == ["SV-001", "SV-002"], t


def _bates(url, token, documentos, **k):
    return ClienteVerificador(url, token, timeout_s=30).numerar_bates(
        documentos, prefixo=k.get("prefixo", "DOC-"), sufixo=k.get("sufixo", ""), digitos=k.get("digitos", 4), inicio=k.get("inicio", 7))


def test_bates_via_http(verificador):
    url, token, tmp, _ = verificador
    um, dois = sinteticos.anexo(), sinteticos.anexo_tarja_aplicada()
    r = _bates(url, token, [um, dois], prefixo="Ação ")
    assert [(a.primeiro, a.ultimo, a.paginas) for a in r] == [(7, 7, 1), (8, 8, 1)]
    textos = [PdfReader(io.BytesIO(a.dados)).pages[0].extract_text() for a in r]
    assert "Ação 0007" in textos[0] and "Ação 0008" in textos[1] and "Trecho sigiloso removido" in textos[1]
    assert list(tmp.iterdir()) == []


def test_bates_via_http_recusa_e_falha_fechada(verificador):
    url, token, tmp, _ = verificador
    with pytest.raises(FalhaExecucao) as e:
        _bates(url, "x" * 40, [sinteticos.anexo()])
    assert e.value.codigo == "verificador_indisponivel"
    with pytest.raises(FalhaExecucao) as e:
        _bates(url, token, [sinteticos.anexo(), sinteticos.pdf_corrompido()])
    assert e.value.codigo == "arquivo_ilegivel"
    with pytest.raises(FalhaExecucao) as e:
        _bates("http://127.0.0.1:1", token, [sinteticos.anexo()])
    assert e.value.codigo == "verificador_indisponivel"
    for corpo in (b"", b"\x00", b"\xff\xff\xff\xff{}", b"\x00\x00\x00\x02{}", b"\x00\x00\x00\x05[1,2]", b"\x00\x00\x00\x11{\"tamanhos\":[999]}"):
        r = httpx.post(url + "/bates", content=corpo, headers={"X-Verificador-Token": token}, timeout=10)
        assert r.status_code in (400, 413), (corpo, r.status_code)
    assert httpx.post(url + "/bates", content=b"x", timeout=10).status_code == 401
    assert list(tmp.iterdir()) == []


def test_cabecalho_e_campos_via_http(verificador):
    url, token, tmp, _ = verificador
    cli = ClienteVerificador(url, token, timeout_s=30)
    pedido = {"textos": {"footer_center": "Réu <<1>>/<<n>>"}, "fonte": "Times", "tamanho": 9, "cor": "#112233", "encolher": False, "substituir": False}
    novo = cli.cabecalho_rodape(sinteticos.anexo(), passos=[{"paginas": [[1, 1]], "numero": 12}], **pedido)
    assert "Réu 12/1" in PdfReader(io.BytesIO(novo)).pages[0].extract_text()
    ficha = sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 700, "Nome: ______________________________", 12)], "F")
    (campo,) = cli.detectar_campos(ficha)
    assert campo["nome"] == "Nome" and campo["tipo"] == "texto" and campo["pagina"] == 1 and len(campo["retangulo"]) == 4
    for chamada in (lambda c: c.cabecalho_rodape(sinteticos.pdf_corrompido(), passos=[{"paginas": [[1, 1]], "numero": 1}], **pedido), lambda c: c.detectar_campos(sinteticos.pdf_corrompido())):
        with pytest.raises(FalhaExecucao) as e:
            chamada(cli)
        assert e.value.codigo == "arquivo_ilegivel"
        with pytest.raises(FalhaExecucao) as e:
            chamada(ClienteVerificador(url, "x" * 40))
        assert e.value.codigo == "verificador_indisponivel"
    assert list(tmp.iterdir()) == []


def test_cabecalho_via_http_recusa_pedido_fora_do_contrato(verificador):
    """O serviço não repassa ao componente nada que não esteja na lista: nem caminho, nem ferramenta, nem chave nova."""
    from autospdf.verificador import empacotar

    url, token, tmp, _ = verificador
    bom = {"textos": {"footer_center": "a"}, "fonte": "Times", "tamanho": 9, "cor": "#112233", "encolher": False, "substituir": False, "passos": [{"paginas": [[1, 1]], "numero": 1}]}

    def status(**troca):
        corpo = empacotar({**bom, **troca}, [sinteticos.anexo()])
        return httpx.post(url + "/cabecalho", content=corpo, headers={"X-Verificador-Token": token}, timeout=20).status_code

    assert status() == 200
    for ruim in ({"textos": {"path": "/etc/passwd"}}, {"textos": {}}, {"textos": {"footer_center": 1}}, {"fonte": "/x"}, {"tamanho": "9"}, {"cor": "red"}, {"encolher": 1}, {"passos": []},
                 {"passos": [{"paginas": [[2, 1]], "numero": 1}]}, {"passos": [{"paginas": [[1, 1]], "numero": 0}]}, {"passos": [{"paginas": [[1, 10 ** 9]], "numero": 1}]}, {"passos": 3}):
        assert status(**ruim) == 400, ruim
    for rota in ("/cabecalho", "/campos"):
        assert httpx.post(url + rota, content=b"x", timeout=10).status_code == 401
    assert list(tmp.iterdir()) == []


@pytest.mark.skipif(not TESSERACT, reason="Tesseract não instalado nesta máquina")
def test_revisao_ocr_via_http(verificador):
    """Leitura e aplicação no serviço; a leitura volta conferida, e o serviço recusa pedido fora do contrato."""
    from autospdf import revisao_ocr
    from autospdf.verificador import empacotar
    from test_v_revisao_ocr import _digitalizar

    url, token, tmp, _ = verificador
    cli = ClienteVerificador(url, token, timeout_s=30, timeout_ocr_s=120)
    dig = _digitalizar(sinteticos.peticao())
    leitura = cli.ler_ocr(dig, "pt", [1])
    (p1,) = leitura["paginas"]
    n = next(i for i, w in enumerate(p1["palavras"], 1) if "0000000" in w["texto"])
    novo, releitura = cli.aplicar_revisao_ocr(dig, "pt", [1], [{"pagina": 1, "palavra": n, "texto": "1234567-89.2026.8.26.0100"}])
    assert "1234567-89.2026.8.26.0100" in PdfReader(io.BytesIO(novo)).pages[0].extract_text()
    assert revisao_ocr.coincidem(leitura, releitura)

    def status(rota, cab):
        return httpx.post(url + rota, content=empacotar(cab, [dig]), headers={"X-Verificador-Token": token}, timeout=60).status_code

    for ruim in ({"idioma": "por"}, {"idioma": "pt", "paginas": ["1"]}, {"idioma": "pt", "paginas": [0]}, {"idioma": "pt", "paginas": list(range(1, 60))},
                 {"idioma": "pt", "caminho": "/etc/passwd"}):
        assert status("/ocr/ler", ruim) == 400, ruim
    for ruim in ({"idioma": "pt", "paginas": None}, {"idioma": "pt", "paginas": None, "correcoes": [{"pagina": 1, "palavra": 1, "texto": "a", "caixa": [0, 0, 1, 1]}]},
                 {"idioma": "pt", "paginas": None, "correcoes": "x"}):
        assert status("/ocr/aplicar", ruim) == 400, ruim
    for rota in ("/ocr/ler", "/ocr/aplicar"):
        assert httpx.post(url + rota, content=b"x", timeout=10).status_code == 401
    assert list(tmp.iterdir()) == []


def test_oculto_e_acessibilidade_via_http(verificador):
    """PDF-35 e PDF-33 pelo serviço: o cliente confere de novo cada resposta e o serviço só aceita o pedido do contrato."""
    from autospdf.verificador import empacotar
    from test_y_oculto_acessibilidade import com_ocultos

    url, token, _, _ = verificador
    cli = ClienteVerificador(url, token, timeout_s=30)
    _, dados = com_ocultos()
    info = cli.informacao_oculta(dados)
    assert len(info["revisoes"]) == 2 and info["categorias"]["attachments"] == 1 and info["categorias"]["hidden-text"] == 0
    limpo = cli.remover_oculto(dados, ["attachments", "comments"])
    depois = cli.informacao_oculta(limpo)
    assert depois["categorias"]["attachments"] == depois["categorias"]["comments"] == 0 and len(depois["revisoes"]) == 1
    acess = cli.verificar_acessibilidade(sinteticos.peticao())
    assert sum(acess["contagem"].values()) == 32 and acess["contagem"]["failed"] >= 3
    novo, feito = cli.corrigir_acessibilidade(sinteticos.peticao(), titulo="Petição", idioma="pt-BR", ordem_tabulacao=True, marcar_texto=True)
    assert feito["marcacao"] == "aplicada" and feito["regras"] == {"title": "passed", "primary-language": "passed", "tab-order": "passed"}
    assert PdfReader(io.BytesIO(novo)).trailer["/Root"]["/Lang"] == "pt-BR"

    def status(rota, cab):
        return httpx.post(url + rota, content=empacotar(cab, [sinteticos.peticao()]), headers={"X-Verificador-Token": token}, timeout=60)

    bom = {"titulo": "T", "idioma": "pt-BR", "ordem_tabulacao": True, "marcar_texto": False}
    assert status("/acessibilidade/corrigir", bom).status_code == 200
    for troca in ({"extra": 1}, {"ordem_tabulacao": "sim"}):
        assert status("/acessibilidade/corrigir", {**bom, **troca}).status_code == 400, troca
    r = status("/acessibilidade/corrigir", {**bom, "idioma": "pt BR; rm"})
    assert r.status_code == 422 and r.json()["erro"] == "parametro_invalido"
    for cab in ({"categorias": ["tudo"]}, {"categorias": []}, {"categorias": ["metadata", "metadata"]}, {"categorias": ["metadata"], "x": 1}):
        assert status("/oculto/remover", cab).status_code == 400, cab
    with pytest.raises(FalhaExecucao):  # cliente recusa resposta fora do formato, mesmo vinda do serviço
        from autospdf.adaptadores.pdfcraft import validar_oculto
        validar_oculto({"categorias": {"metadata": -1}, "revisoes": []}, 10)


def test_editar_pagina_via_http(verificador):
    """PDF-32 pelo serviço: substituir texto e anotar; o serviço só aceita o pedido do contrato."""
    from autospdf.verificador import empacotar
    from test_y_editar_pagina import _anots, _doc

    url, token, tmp, _ = verificador
    cli = ClienteVerificador(url, token, timeout_s=30)
    novo, feito = cli.substituir_texto(_doc(), procurar="juntada", substituir="inclusao", paginas=[], maiusculas=False, palavras=True)
    assert feito["substituidos"] == 2 and feito["paginas"] == [1, 2]
    assert "inclusao" in PdfReader(io.BytesIO(novo)).pages[0].extract_text()
    novo, feito = cli.anotar(_doc(), tipo="destacar", procurar="juntada", paginas=[2], areas=[], texto="", cor="#FFD400", autor="Teste")
    assert feito["paginas"] == {"2": 1} and [len(a) for a in _anots(novo)] == [0, 1, 0]
    with pytest.raises(ValueError):  # o cliente já recusa o que está fora do contrato
        cli.anotar(_doc(), tipo="carimbo", procurar="", paginas=[], areas=[], texto="", cor="#FFD400", autor="")

    def status(rota, cab):
        return httpx.post(url + rota, content=empacotar(cab, [_doc()]), headers={"X-Verificador-Token": token}, timeout=60)

    bom = {"procurar": "juntada", "substituir": "x", "paginas": [], "maiusculas": False, "palavras": True}
    assert status("/texto/substituir", bom).status_code == 200
    for troca in ({"extra": 1}, {"maiusculas": "sim"}, {"procurar": ""}, {"paginas": [0]}, {"substituir": "a\x01"}):
        assert status("/texto/substituir", {**bom, **troca}).status_code == 400, troca
    area = {"tipo": "retangulo", "procurar": "", "paginas": [], "areas": [{"pagina": 1, "retangulo": [10, 10, 100, 60]}], "texto": "",
            "cor": "#D32F2F", "autor": ""}
    assert status("/anotar", area).status_code == 200
    for troca in ({"cor": "red"}, {"areas": []}, {"areas": [{"pagina": 1, "retangulo": [10, 10, 10, 10]}]}, {"procurar": "x"}):
        assert status("/anotar", {**area, **troca}).status_code == 400, troca
    assert list(tmp.iterdir()) == []


def test_desenhos_linhas_e_javascript_via_http(verificador):
    """ADR 68, 69 e 71 pelo serviço: ele só aceita o pedido do contrato, e o que o código do PDF diz volta só como dado."""
    from autospdf import execucao_js
    from autospdf.verificador import empacotar
    from test_y_executar_javascript import ABRIR, BOTAO

    url, token, tmp, _ = verificador
    cli = ClienteVerificador(url, token, timeout_s=30)
    peticao, planilha = sinteticos.peticao(), sinteticos.formulario_com_javascript(ABRIR, BOTAO)
    traco = {"tipo": "tinta", "pagina": 1, "tracos": [[[100, 100], [160, 140]]], "cor": "#112233", "espessura": 2.0, "opacidade": 1.0, "comentario": ""}
    novo, _ = cli.desenhar(peticao, desenhos=[traco], autor="Ana")
    assert [a.get_object()["/Subtype"] for a in PdfReader(io.BytesIO(novo)).pages[0]["/Annots"]] == ["/Ink"]
    assert cli.ler_linhas(peticao, [1])
    pedido, copia = execucao_js.preparar(planilha, "botao")
    novo, feito = cli.executar_javascript(planilha, copia, **pedido)
    assert PdfReader(io.BytesIO(novo)).get_fields()["total"]["/V"] == "40"
    assert feito["abertura"]["avisos"] == ["Bem-vindo 1"] and feito["acao"]["pedidos"] == [{"tipo": "submit", "alvo": "http://exemplo.invalid/x"}]

    def status(rota, cab, docs):
        return httpx.post(url + rota, content=empacotar(cab, docs), headers={"X-Verificador-Token": token}, timeout=60).status_code

    for ruim in ({}, {"abertura": []}, {"abertura": "x", "botao": ""}, {"abertura": [], "botao": 1}, {"abertura": [], "botao": "", "extra": 1},
                 {"abertura": [], "botao": "x" * 201}):
        assert status("/javascript", ruim, [planilha]) == 400, ruim
    assert status("/javascript", {"abertura": [], "botao": ""}, [planilha] * 3) == 400
    assert status("/desenhar", {"desenhos": [{**traco, "path": "/etc/passwd"}], "autor": ""}, [peticao]) == 400
    assert list(tmp.iterdir()) == []


def test_editor_de_paragrafos_via_http(verificador):
    """PDF-32 pelo serviço: ler os parágrafos e editar; o serviço só aceita o pedido do contrato e a resposta é conferida."""
    from autospdf.verificador import empacotar
    from test_y_editar_paragrafos import _doc

    url, token, tmp, _ = verificador
    cli = ClienteVerificador(url, token, timeout_s=30)
    leitura = cli.ler_paragrafos(_doc(), [1, 2])
    assert [p["pagina"] for p in leitura["paginas"]] == [1, 2]
    assert leitura["paginas"][0]["paragrafos"][1]["texto"].startswith("O autor requer")
    novo, feito = cli.editar_paragrafos(_doc(), [{"pagina": 1, "paragrafo": 2, "texto": "Trocado pelo servico", "italico": True}])
    assert "Trocado pelo servico" in PdfReader(io.BytesIO(novo)).pages[0].extract_text()
    pg = feito["paginas"][0]
    assert pg["pagina"] == 1 and len(pg["antes"]) == 3 and any(x["texto"] == "Trocado pelo servico" for x in pg["depois"])
    assert feito["fontes"] == ["Helvetica"]  # a família com que o texto foi redesenhado
    with pytest.raises(ValueError):  # o cliente já recusa o que está fora do contrato
        cli.editar_paragrafos(_doc(), [{"pagina": 1, "paragrafo": 2, "font": "times"}])

    def status(rota, cab):
        return httpx.post(url + rota, content=empacotar(cab, [_doc()]), headers={"X-Verificador-Token": token}, timeout=60)

    assert status("/paragrafos/ler", {"paginas": [1]}).status_code == 200
    for ruim in ({"paginas": []}, {"paginas": [0]}, {"paginas": [1], "extra": 1}, {"paginas": "1"}, {}):
        assert status("/paragrafos/ler", ruim).status_code == 400, ruim
    bom = {"edicoes": [{"pagina": 1, "paragrafo": 1, "alinhamento": "center", "dy": -10.0}]}
    assert status("/paragrafos/editar", bom).status_code == 200
    for ruim in ({"edicoes": []}, {"edicoes": [{"pagina": 1, "paragrafo": 1}]}, {"edicoes": [{"pagina": 1, "paragrafo": 1, "alinhamento": "centro"}]},
                 {"edicoes": [{"pagina": 1, "paragrafo": 1, "texto": "a\x01"}]}, {**bom, "extra": 1}):
        assert status("/paragrafos/editar", ruim).status_code == 400, ruim
    assert list(tmp.iterdir()) == []


def test_logs_do_servico_sem_nomes_por_ultimo(verificador):
    url, token, _, proc = verificador
    httpx.post(url + "/auditar", content=sinteticos.anexo_tarja_falsa(), headers={"X-Verificador-Token": token})
    proc.terminate()
    proc.wait(timeout=10)
    proc.registros.seek(0)
    texto = proc.registros.read().decode("utf-8", "replace")
    assert "verificador POST" in texto
    assert "000.111.222-33" not in texto and "entrada.pdf" not in texto
