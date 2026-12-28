"""O visualizador: procurar e copiar o texto do PDF, o que a proteção bloqueia, a imagem grande para o zoom e a tela que usa tudo isso."""

from __future__ import annotations

import io
import json
import threading
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.constants import UserAccessPermissions as Pode
from pypdf.generic import DecodedStreamObject, FloatObject, NameObject, RectangleObject

from autospdf import app as aplicacao
from autospdf import ferramentas_pdf, sinteticos
from autospdf import verificador as servico_verificador
from autospdf.adaptadores import pdfcraft
from autospdf.adaptadores.pdfcraft import FalhaExecucao
from autospdf.sinteticos import Pagina, montar_pdf
from tela_simulada import executar
from test_verificador_http import verificador  # noqa: F401  (fixture)
from test_z_auditoria_adaptadores import _ComponenteParado, _servico
from test_z_envio_em_partes import app_partes, ana, cfg, chefe, e  # noqa: F401  (fixtures)
from test_z_ia_grande import _autos, _subir, sem_inteiro  # noqa: F401

TUDO = Pode.all()
SEM_COPIA = TUDO & ~Pode.EXTRACT & ~Pode.EXTRACT_TEXT_AND_GRAPHICS
WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"


def _gravar(w: PdfWriter) -> bytes:
    s = io.BytesIO()
    w.write(s)
    return s.getvalue()


def _protegido(pdf: bytes, abrir: str = "", permissoes: Pode = TUDO) -> bytes:
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    w.encrypt(abrir, "senha-de-permissoes", permissions_flag=permissoes, algorithm="AES-256")
    return _gravar(w)


def _versao(quem, nome: str, dados: bytes) -> dict:
    r = quem.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def _id(quem, nome: str, dados: bytes) -> str:
    return _versao(quem, nome, dados)["versao_atual"]["id"]


def _registros(admin, versao_id: str) -> list[dict]:
    return [x for x in admin.get("/api/v1/auditoria", params={"limite": 200}).json()["registros"] if x["objeto_id"] == versao_id]


def _buscar(quem, versao_id: str, termo: str, **mais):
    return quem.post(f"/api/v1/versoes/{versao_id}/buscar", json={"termo": termo, **mais})


def _copiar(quem, versao_id: str, pagina: int, area=None):
    return quem.post(f"/api/v1/versoes/{versao_id}/texto", json={"pagina": pagina, "area": area})


def _varias(*textos: str) -> bytes:
    return montar_pdf([Pagina().texto(72, 700, t) if t else Pagina(retangulos_depois=[(72, 600, 100, 100, 0.5)]) for t in textos])


def _com_mapa(texto: str, trocas: dict[str, str]) -> bytes:
    """Um PDF em que a própria fonte diz que letra é cada código (ToUnicode); `trocas` muda a de alguns."""
    letras = {chr(n): chr(n) for n in range(32, 127)} | trocas
    linhas = "\n".join(f"<{ord(c):02X}> <{s.encode('utf-16-be').hex()}>" for c, s in letras.items())
    mapa = DecodedStreamObject()
    mapa.set_data(("/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def /CMapType 2 def\n1 begincodespacerange <00> <FF> endcodespacerange\n"
                   f"{len(letras)} beginbfchar\n{linhas}\nendbfchar endcmap CMapName currentdict /CMap defineresource pop end end").encode())
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(_varias(texto))))
    w.pages[0]["/Resources"]["/Font"]["/F1"][NameObject("/ToUnicode")] = w._add_object(mapa)
    return _gravar(w)


def _achadas_em(r) -> list[tuple[int, int]]:
    """(página, quantos retângulos) de cada ocorrência."""
    assert r.status_code == 200, r.text
    return [(o["pagina"], len(o["retangulos"])) for o in r.json()["ocorrencias"]]


# ---------------------------------------------------------------------- procurar: o que acha
def test_a_procura_acha_sem_diferenca_de_maiusculas_nem_de_acentos(contas):
    v = _id(contas["ana"], "acentos.pdf", _varias("Petição inicial", "nada aqui", "A PETICAO e a petição"))
    for termo in ("petição", "PETICAO", "peticao", " Petição "):
        r = _buscar(contas["ana"], v, termo)
        assert r.status_code == 200, r.text
        assert [o["pagina"] for o in r.json()["ocorrencias"]] == [1, 3, 3], termo
        assert r.json()["completa"] and r.json()["acentos"] and r.json()["proxima"] is None
    dados = r.json()
    primeira, segunda = (o["retangulos"][0] for o in dados["ocorrencias"][1:])
    assert primeira[0] < segunda[0]   # na ordem de leitura, ainda que sejam grafias procuradas em separado
    assert "etição" not in r.text and "PETICAO" not in r.text   # só as posições: o texto do documento não volta


def test_a_procura_acha_o_acento_guardado_a_parte_da_letra(contas):
    """Há PDFs que guardam o "ç" como um "c" seguido da cedilha. Para quem lê, a palavra é a mesma."""
    v = _id(contas["ana"], "decomposto.pdf", _com_mapa("a pet@#o inicial", {"@": "ic\u0327", "#": "a\u0303"}))
    assert _copiar(contas["ana"], v, 1).json()["texto"].strip() == "a petic\u0327a\u0303o inicial"
    for termo in ("petição", "PETIÇÃO", "peticao", "petic\u0327a\u0303o", "çã", "ca"):
        r = _buscar(contas["ana"], v, termo)
        assert _achadas_em(r) == [(1, 1)] and r.json()["completa"], termo


def test_grafia_que_nao_foi_procurada_volta_so_com_a_pagina(contas, monkeypatch):
    """Cada jeito de escrever é uma procura a mais. Passando do limite, a ocorrência não some: vem sem o lugar na página."""
    monkeypatch.setattr(pdfcraft, "MAX_GRAFIAS", 1)
    v = _id(contas["ana"], "grafias.pdf", _varias("acao acao", "ação", "açao", "acão", "acao"))
    r = _buscar(contas["ana"], v, "ação")
    assert _achadas_em(r) == [(1, 1), (1, 1), (2, 1), (3, 0), (4, 0), (5, 1)] and r.json()["completa"]


def test_muitas_grafias_nao_param_a_procura_de_um_pdf_longo(contas, monkeypatch):
    monkeypatch.setattr(aplicacao, "PAGINAS_BUSCA", 4)
    monkeypatch.setattr(pdfcraft, "MAX_GRAFIAS", 1)
    v = _id(contas["ana"], "ocr-ruim.pdf", _varias("ação", "açao", "acão", "acao", "áção", "acao"))
    primeira = _buscar(contas["ana"], v, "acao")
    assert [p for p, _ in _achadas_em(primeira)] == [1, 2, 3, 4] and primeira.json()["completa"] and primeira.json()["proxima"] == 5
    assert [p for p, _ in _achadas_em(_buscar(contas["ana"], v, "acao", a_partir_de=5))] == [5, 6]


def test_se_o_prazo_das_grafias_acaba_a_pagina_ainda_volta(contas, monkeypatch):
    original = pdfcraft.PdfCraft._roteiro

    def roteiro(self, dados, passos, *a, **k):
        if all(p["tool"] == "text_find" for p in passos):
            raise FalhaExecucao("tempo_excedido", "demorou")
        return original(self, dados, passos, *a, **k)

    monkeypatch.setattr(pdfcraft.PdfCraft, "_roteiro", roteiro)
    v = _id(contas["ana"], "demorada.pdf", _varias("petição", "peticao"))
    r = _buscar(contas["ana"], v, "petição")
    assert _achadas_em(r) == [(1, 1), (2, 0)] and r.json()["completa"]


def test_a_procura_aceita_o_termo_partido_entre_linhas(contas):
    pdf = montar_pdf([Pagina().texto(72, 700, "O juízo deferiu a tutela de").texto(72, 684, "urgência antecipada")])
    v = _id(contas["ana"], "linhas.pdf", pdf)
    r = _buscar(contas["ana"], v, "tutela de urgencia").json()
    assert len(r["ocorrencias"]) == 1 and len(r["ocorrencias"][0]["retangulos"]) == 2   # um retângulo em cada linha


@pytest.mark.parametrize("corte", [None, (50, 100, 500, 800)], ids=["inteira", "cropbox"])
@pytest.mark.parametrize("giro", [0, 90, 180, 270])
def test_a_marca_cai_sobre_a_palavra_em_pagina_girada_e_recortada(contas, giro, corte):
    """A posição tem de estar na página como ela aparece. A cópia da mesma área é a prova: ela devolve a própria palavra."""
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(sinteticos.peticao())))
    for p in w.pages:
        p.rotate(giro)
        if corte:
            p.cropbox = RectangleObject(corte)
    pdf = _gravar(w)
    v = _id(contas["ana"], f"girada-{giro}-{bool(corte)}.pdf", pdf)
    largura, altura = ferramentas_pdf.info_paginas(pdf)["tamanhos"][0]
    (x0, y0, x1, y1), = _buscar(contas["ana"], v, "petição").json()["ocorrencias"][0]["retangulos"]
    assert 0 <= x0 < x1 <= largura and 0 <= y0 < y1 <= altura
    deitada = giro in (90, 270)
    assert (y1 - y0 > x1 - x0) == deitada
    # "Petição" começa a 72 pt da esquerda e está perto do alto da folha de 842 pt
    do_alto = {0: y0, 90: largura - x1, 180: altura - y1, 270: x0}[giro]
    da_esquerda = {0: x0, 90: y0, 180: largura - x1, 270: altura - y1}[giro]
    assert abs(da_esquerda - (72 - (corte[0] if corte else 0))) < 2 and do_alto < 70
    texto = _copiar(contas["ana"], v, 1, [x0, y0, x1, y1]).json()["texto"]
    assert texto.strip() == "Petição"


def test_a_posicao_acompanha_a_unidade_da_pagina(contas):
    """Uma planta com UserUnit: o PdfCraft devolve pontos ampliados, e a tela mede a página sem isso."""
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(sinteticos.peticao())))
    w.pages[0][NameObject("/UserUnit")] = FloatObject(2)
    v = _id(contas["ana"], "planta.pdf", _gravar(w))
    comum = _id(contas["ana"], "comum.pdf", sinteticos.peticao())
    a, b = (_buscar(contas["ana"], x, "petição").json()["ocorrencias"][0]["retangulos"][0] for x in (v, comum))
    assert a == pytest.approx(b, abs=0.1)
    assert _copiar(contas["ana"], v, 1, a).json()["texto"].strip() == "Petição"


def test_pdf_digitalizado_diz_que_nao_tem_texto(contas):
    v = _id(contas["ana"], "digitalizado.pdf", _varias("", ""))
    r = _buscar(contas["ana"], v, "petição").json()
    assert r["ocorrencias"] == [] and r["sem_texto"] == 2 and r["paginas"] == 2
    misto = _id(contas["ana"], "misto.pdf", _varias("Petição", ""))
    r = _buscar(contas["ana"], misto, "petição").json()
    assert len(r["ocorrencias"]) == 1 and r["sem_texto"] == 1


def test_pdf_que_proibe_copiar_ainda_deixa_procurar_e_conta_que_os_acentos_valem(contas):
    v = _id(contas["ana"], "sem-copia.pdf", _protegido(sinteticos.peticao(), permissoes=SEM_COPIA))
    r = _buscar(contas["ana"], v, "Petição").json()
    assert [o["pagina"] for o in r["ocorrencias"]] == [1, 2] and r["acentos"] is False and r["sem_texto"] is None
    assert _buscar(contas["ana"], v, "peticao").json()["ocorrencias"] == []
    digitalizado = _id(contas["ana"], "sem-copia-imagem.pdf", _protegido(_varias("", ""), permissoes=SEM_COPIA))
    assert _buscar(contas["ana"], digitalizado, "Petição").json()["sem_texto"] == 2


# ---------------------------------------------------------------------- procurar: limites
def test_a_procura_corta_e_avisa_quando_ha_ocorrencias_demais(contas, monkeypatch):
    monkeypatch.setattr(pdfcraft, "MAX_ACHADOS_BUSCA", 5)
    v = _id(contas["ana"], "muitas.pdf", _varias(*["autos e autos e autos"] * 4))
    r = _buscar(contas["ana"], v, "autos").json()
    assert len(r["ocorrencias"]) == 5 and r["completa"] is False and [o["pagina"] for o in r["ocorrencias"]] == [1, 1, 1, 2, 2]


def test_pdf_longo_e_procurado_em_partes(contas, monkeypatch):
    """Milhares de páginas não vão num pedido só: cada resposta diz de onde continuar."""
    monkeypatch.setattr(aplicacao, "PAGINAS_BUSCA", 3)
    v = _id(contas["ana"], "longo.pdf", _varias("Petição", "x", "", "Peticao", "x", "x", "petição"))
    achadas, de, pedidos = [], 1, 0
    while de:
        r = _buscar(contas["ana"], v, "petição", a_partir_de=de).json()
        achadas += [o["pagina"] for o in r["ocorrencias"]]
        assert r["de"] == de and r["ate"] == min(de + 2, 7)
        de, pedidos = r["proxima"], pedidos + 1
    assert achadas == [1, 4, 7] and pedidos == 3
    assert _buscar(contas["ana"], v, "petição", a_partir_de=8).status_code == 404


def test_arquivo_maior_que_um_pedido_vai_so_com_as_paginas(ana, sem_inteiro):  # noqa: F811
    v = _subir(ana, _autos(80))
    achadas, de = [], 1
    while de:
        r = _buscar(ana, v, "folha 7", a_partir_de=de)
        assert r.status_code == 200, r.text
        achadas += [o["pagina"] for o in r.json()["ocorrencias"]]
        de = r.json()["proxima"]
    assert sorted(set(achadas)) == [7, *range(70, 80)]
    r = _copiar(ana, v, 71)
    assert r.status_code == 200 and "Autos, folha 71" in r.json()["texto"]


@pytest.mark.parametrize("corpo", [{}, {"termo": ""}, {"termo": "   "}, {"termo": "x" * 201}, {"termo": "a\x00b"}, {"termo": "a", "a_partir_de": 0}, {"termo": 3}])
def test_pedido_de_procura_fora_do_formato_e_recusado(contas, corpo):
    v = _id(contas["ana"], "formato.pdf", sinteticos.peticao())
    assert contas["ana"].post(f"/api/v1/versoes/{v}/buscar", json=corpo).status_code == 422


def test_letras_com_significado_em_expressao_regular_sao_so_letras(contas):
    v = _id(contas["ana"], "simbolos.pdf", _varias("Art. 5 (caput) [a+b]* $1", "Artx 5"))
    for termo, n in (("art. 5", 1), ("(CAPUT)", 1), ("[a+b]*", 1), ("$1", 1), (".*", 0), ("\\", 0)):
        r = _buscar(contas["ana"], v, termo)
        assert r.status_code == 200 and len(r.json()["ocorrencias"]) == n, termo


def test_a_procura_de_grafias_nao_trava_com_texto_hostil():
    """Milhares de quase-ocorrências com hifens e espaços: o tempo cresce com o texto, não com as combinações."""
    import time

    texto = ("a-\n" * 20_000) + ("a " * 20_000) + ("a\u0301" * 20_000) + "b"
    inicio = time.monotonic()
    assert pdfcraft.grafias("a" * 199 + "c", [texto]) == [] and pdfcraft.grafias("a " * 99 + "c", [texto]) == []
    assert time.monotonic() - inicio < 5


def test_falha_no_meio_da_segunda_procura_nao_perde_a_primeira(contas, monkeypatch):
    """Sem o texto (saída grande demais), a procura simples ainda responde, e diz que os acentos contaram."""
    v = _id(contas["ana"], "excessiva.pdf", _varias("Petição"))
    original = pdfcraft.PdfCraft._roteiro

    def roteiro(self, dados, passos, *a, **k):
        if any(p["tool"] == "text_extract" for p in passos):
            raise FalhaExecucao("saida_excessiva", "grande demais")
        return original(self, dados, passos, *a, **k)

    monkeypatch.setattr(pdfcraft.PdfCraft, "_roteiro", roteiro)
    r = _buscar(contas["ana"], v, "petição").json()
    assert len(r["ocorrencias"]) == 1 and r["acentos"] is False


# ---------------------------------------------------------------------- quem pode, e o que fica registrado
def test_so_quem_tem_acesso_procura_copia_e_ve_a_protecao(contas, admin):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    d = _versao(ana, "dividido.pdf", sinteticos.peticao())
    v = d["versao_atual"]["id"]
    tentar = lambda quem: [_buscar(quem, v, "petição").status_code, _copiar(quem, v, 1).status_code,  # noqa: E731
                           quem.get(f"/api/v1/versoes/{v}/protecao").status_code]
    assert tentar(ana) == [200] * 3 and tentar(bruno) == [404] * 3
    s = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", 
                 json={"tipo": "usuario", "alvo_id": bruno.id, "papel": "leitor", "confirmar_sem_verificacao": True}).json()
    assert tentar(bruno) == [200] * 3 and tentar(carla) == [404] * 3
    assert ana.delete(f"/api/v1/compartilhamentos/{s['id']}").status_code == 200
    assert tentar(bruno) == [404] * 3   # revogado: nem o que já estava lido volta


def test_o_que_se_procura_e_o_que_se_copia_nao_ficam_registrados(contas, admin, caplog):
    v = _id(contas["ana"], "Fulana contra Beltrano.pdf", _varias("Segredo industrial de Fulana"))
    with caplog.at_level("DEBUG"):
        assert _buscar(contas["ana"], v, "segredo industrial").status_code == 200
        assert "Segredo" in _copiar(contas["ana"], v, 1).json()["texto"]
    registros = [x for x in _registros(admin, v) if x["acao"] in ("versao.buscar", "versao.copiar_texto")]
    assert sorted(x["acao"] for x in registros) == ["versao.buscar", "versao.copiar_texto"]
    assert all(x["objeto_tipo"] == "versao" for x in registros)
    tudo = (json.dumps(registros, ensure_ascii=False) + caplog.text).lower()
    assert "segredo" not in tudo and "fulana" not in tudo


def test_toda_procura_fica_registrada_com_as_paginas_lidas(contas, admin, monkeypatch):
    """Também a que começa do meio: num PDF curto o servidor lê todas as páginas, seja qual for a pedida."""
    lidas = lambda v: sorted((x["detalhe"]["de"], x["detalhe"]["ate"]) for x in _registros(admin, v) if x["acao"] == "versao.buscar")  # noqa: E731
    curto = _id(contas["ana"], "curto.pdf", _varias("a", "b", "c", "d"))
    assert _buscar(contas["ana"], curto, "b", a_partir_de=2).status_code == 200
    assert lidas(curto) == [(1, 4)]
    monkeypatch.setattr(aplicacao, "PAGINAS_BUSCA", 2)
    longo = _id(contas["ana"], "conta.pdf", _varias("a", "b", "c"))
    for de in (1, 3):
        assert _buscar(contas["ana"], longo, "b", a_partir_de=de).status_code == 200
    assert lidas(longo) == [(1, 2), (3, 3)]


# ---------------------------------------------------------------------- copiar o texto
def test_copia_a_pagina_ou_so_a_area(contas):
    pdf = montar_pdf([Pagina().texto(72, 780, "No alto").texto(72, 100, "Embaixo"), Pagina().texto(72, 700, "Outra")])
    v = _id(contas["ana"], "areas.pdf", pdf)
    r = _copiar(contas["ana"], v, 1).json()
    assert "No alto" in r["texto"] and "Embaixo" in r["texto"] and "Outra" not in r["texto"] and r["cortado"] is False
    assert _copiar(contas["ana"], v, 1, [0, 0, 595, 200]).json()["texto"].strip() == "No alto"
    assert _copiar(contas["ana"], v, 1, [0, 300, 595, 500]).json()["texto"] == ""
    assert _copiar(contas["ana"], v, 3).status_code == 404


@pytest.mark.parametrize("area", [[0, 0, 10], [10, 10, 10, 20], [20, 0, 10, 5], [0, 0, 10, "x"], [0, 0, 1e9, 10], [-1e9, 0, 10, 10]])
def test_area_fora_do_formato_e_recusada(contas, area):
    v = _id(contas["ana"], "area-ruim.pdf", sinteticos.peticao())
    assert _copiar(contas["ana"], v, 1, area).status_code == 422


def test_pdf_que_proibe_copiar_recusa_e_explica(contas, admin):
    v = _id(contas["ana"], "nao-copia.pdf", _protegido(sinteticos.peticao(), permissoes=SEM_COPIA))
    r = _copiar(contas["ana"], v, 1)
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "copia_proibida" and "Remover senha" in r.json()["erro"]["mensagem"]
    assert "versao.copiar_texto" not in [x["acao"] for x in _registros(admin, v)]


def test_o_texto_copiado_tem_limite_e_avisa(contas, monkeypatch):
    monkeypatch.setattr(pdfcraft, "MAX_TEXTO_COPIADO", 10)
    v = _id(contas["ana"], "comprido.pdf", _varias("Um texto com mais de dez letras"))
    r = _copiar(contas["ana"], v, 1).json()
    assert r["texto"] == "Um texto c" and r["cortado"] is True


# ---------------------------------------------------------------------- proteção
@pytest.mark.parametrize("abrir, permissoes, esperado", [
    ("", TUDO, (False, True, True, True)), ("", TUDO & ~Pode.PRINT, (False, False, True, True)), ("", SEM_COPIA, (False, True, False, True)),
    ("", TUDO & ~Pode.MODIFY, (False, True, True, False)), ("abre", TUDO, (True, False, False, False))])
def test_a_protecao_diz_o_que_esta_bloqueado(contas, abrir, permissoes, esperado):
    pdf = _protegido(sinteticos.peticao(), abrir, permissoes)
    chaves = ("pede_senha", "imprimir", "copiar", "alterar")
    assert ferramentas_pdf.protecao(pdf) == dict(zip(chaves, esperado))
    v = _id(contas["ana"], "protecao.pdf", pdf)
    r = contas["ana"].get(f"/api/v1/versoes/{v}/protecao").json()
    assert tuple(r[k] for k in chaves) == esperado and set(r) == {"versao_id", *chaves}


def test_miniatura_de_pdf_com_senha_nao_conta_como_falha_do_servidor(contas):
    """Era 502: a cada abertura da lista, a monitoração via um servidor com defeito."""
    v = _id(contas["ana"], "fechado na lista.pdf", _protegido(sinteticos.anexo(), "abre-1"))
    r = contas["ana"].get(f"/api/v1/versoes/{v}/miniatura")
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "pdf_invalido", r.text


def test_pdf_com_senha_para_abrir_explica_em_todas_as_rotas(contas):
    v = _id(contas["ana"], "fechado.pdf", _protegido(sinteticos.peticao(), "abre"))
    for r in (_buscar(contas["ana"], v, "petição"), _copiar(contas["ana"], v, 1), contas["ana"].get(f"/api/v1/versoes/{v}/paginas")):
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "pdf_protegido"


# ---------------------------------------------------------------------- pelo serviço isolado
def test_procura_e_copia_pelo_servico_isolado(verificador):  # noqa: F811
    import httpx

    from autospdf.verificador import ClienteVerificador, empacotar

    url, token, tmp, _ = verificador
    cli, pdf = ClienteVerificador(url, token, timeout_s=30), _varias("Petição", "peticao")
    local = cli.buscar(pdf, "PETIÇÃO")
    assert [o["pagina"] for o in local["ocorrencias"]] == [1, 2] and local["completa"] and local["acentos"] and local["sem_texto"] == 0
    assert cli.texto_da_pagina(pdf, 2, None) == {"texto": "peticao", "cortado": False}
    assert cli.texto_da_pagina(pdf, 1, [0, 700, 500, 800])["texto"] == ""
    enviar = lambda rota, cab: httpx.post(url + rota, content=empacotar(cab, [pdf]), headers={"X-Verificador-Token": token}, timeout=30)  # noqa: E731
    assert enviar("/buscar", {"termo": "x"}).status_code == 200
    for rota, cab in (("/buscar", {}), ("/buscar", {"termo": ""}), ("/buscar", {"termo": "x", "outro": 1}), ("/texto", {"pagina": 0, "area": None}),
                      ("/texto", {"pagina": 1}), ("/texto", {"pagina": 1, "area": [0, 0, 0, 0]})):
        assert enviar(rota, cab).status_code == 400, (rota, cab)
    assert list(tmp.iterdir()) == []


def test_quem_le_o_texto_nao_espera_quem_edita(monkeypatch, tmp_path):
    """Uma procura longa também não segura as edições: cada uma tem a sua vaga."""
    class Componente(_ComponenteParado):
        def buscar(self, dados, termo):
            return {"ocorrencias": [], "completa": True, "acentos": True, "sem_texto": 0}

        def texto_da_pagina(self, dados, pagina, area):
            return {"texto": "x", "cortado": False}

    monkeypatch.setattr(servico_verificador, "ESPERA_VAGA_S", 1.0)
    with _servico(monkeypatch, Componente, AUTOSPDF_DIR_TEMP=str(tmp_path)) as (url, token):
        cli = servico_verificador.ClienteVerificador(url, token, timeout_s=20)
        editando = threading.Thread(target=cli.detectar_campos, args=(sinteticos.peticao(),), daemon=True)
        editando.start()
        try:
            assert _ComponenteParado.chegou.wait(5)
            assert cli.buscar(sinteticos.peticao(), "petição")["completa"]
            assert cli.texto_da_pagina(sinteticos.peticao(), 1, None)["texto"] == "x"
        finally:
            _ComponenteParado.soltar.set()
            editando.join(15)


@pytest.mark.parametrize("troca", [{"ocorrencias": [{"pagina": 0, "retangulos": [[0, 0, 1, 1]]}]}, {"ocorrencias": [{"pagina": 1, "retangulos": [[0, 0, 1]]}]},
                                   {"ocorrencias": [{"pagina": 1, "retangulos": [[0, 0, 1, float("inf")]]}]}, {"acentos": "sim"}, {"sem_texto": -2}, {"texto": "x"},
                                   {"ocorrencias": [{"pagina": 1, "retangulos": [], "texto": "x"}]}])
def test_resposta_estranha_do_servico_nao_passa(troca):
    bom = {"ocorrencias": [{"pagina": 1, "retangulos": [[0, 0, 1, 1]]}], "completa": True, "acentos": True, "sem_texto": None}
    assert pdfcraft.validar_busca(bom) == bom
    with pytest.raises(ValueError):
        pdfcraft.validar_busca({**bom, **troca})


# ---------------------------------------------------------------------- a tela: contas
CONTAS = """
const v = await import(new URL("vista_pdf.js", web));
const A4 = [595.28, 841.89], area = { largura: 1000, altura: 700 };
"""


def test_o_zoom_vai_de_25_a_400_e_aceita_a_porcentagem_digitada():
    executar(CONTAS + """
      assert.deepEqual(["125", " 87,5 % ", "10%", "9999"].map(v.lerPorcentagem), [1.25, 0.875, 0.25, 4]);
      assert.deepEqual(["", "abc", "-5", "1e3", "12345"].map(v.lerPorcentagem), [null, null, null, null, null]);
      const passos = []; for (let z = 0.25; ; z = v.degrauDoZoom(z, 1)) { passos.push(z); if (z >= 4) break; }
      assert.ok(passos.length > 10 && passos.includes(1), passos);
      assert.equal(v.degrauDoZoom(4, 1), 4); assert.equal(v.degrauDoZoom(0.25, -1), 0.25);
      assert.equal(v.degrauDoZoom(1.04, 1), 1.1); assert.equal(v.degrauDoZoom(1.04, -1), 1);   // vindo de um ajuste
    """)


def test_os_ajustes_cabem_na_tela_com_giro_e_com_duas_paginas():
    executar(CONTAS + """
      const t = (o, a = area) => v.paginaNaTela(A4, { modo: "livre", zoom: 1, ...o }, a);
      assert.equal(t({}).largura, 793);                                  // 100% é o tamanho do papel: 595 pt a 96 px por polegada
      assert.equal(t({ zoom: 2 }).largura, 1587);
      assert.ok(Math.abs(t({ modo: "largura" }).largura - 1000) <= 1);
      const inteira = t({ modo: "pagina" });
      assert.ok(inteira.altura <= 700 && inteira.altura > 690 && inteira.largura < 1000);
      const deitada = t({ modo: "largura", giro: 90 });                  // girada, a altura do papel é que ocupa a largura da tela
      assert.ok(Math.abs(deitada.altura - 1000) <= 1);
      const dupla = t({ modo: "largura", colunas: 2 });
      assert.ok(2 * dupla.largura + v.VAO <= 1000 && dupla.largura > 490);
      assert.equal(t({ modo: "auto" }).zoom, 1);                         // sobra espaço: não amplia
      assert.ok(Math.abs(t({ modo: "auto" }, { largura: 350, altura: 700 }).largura - 350) <= 1);
      assert.equal(v.paginaNaTela([1, 1], { modo: "largura", zoom: 1 }, area).zoom, 4);
    """)


def test_linhas_de_paginas_e_a_imagem_certa_para_o_tamanho():
    executar(CONTAS + """
      assert.deepEqual(v.linhasDePaginas(3, { dupla: false }), [[1], [2], [3]]);
      assert.deepEqual(v.linhasDePaginas(5, { dupla: true, capa: true }), [[1], [2, 3], [4, 5]]);
      assert.deepEqual(v.linhasDePaginas(4, { dupla: true, capa: true }), [[1], [2, 3], [4]]);
      assert.deepEqual(v.linhasDePaginas(5, { dupla: true, capa: false }), [[1, 2], [3, 4], [5]]);
      assert.deepEqual(v.linhasDePaginas(1, { dupla: true, capa: true }), [[1]]);
      assert.deepEqual([110, 793, 1190, 1587, 3170].map((x) => v.larguraDaImagem(x)), [120, 800, 1200, 1800, 2400]);
      assert.equal(v.larguraDaImagem(793, 2), 1200);   // a tela de alta densidade não pede a imagem grande sem zoom
    """)


def test_o_ponto_tocado_na_vista_girada_volta_para_a_pagina():
    executar(CONTAS + """
      // o canto de cima à esquerda da página aparece, em cada giro, num canto diferente da tela
      const canto = { 0: [0, 0], 90: [1, 0], 180: [1, 1], 270: [0, 1] };
      for (const g of [0, 90, 180, 270]) {
        const p = v.semGiro(...canto[g], g);
        assert.ok(p.x === 0 && p.y === 0, JSON.stringify([g, p]));
      }
      assert.deepEqual(v.semGiro(0.25, 0.1, 90), { x: 0.1, y: 0.75 });""")


def test_as_larguras_da_tela_sao_as_que_o_servidor_desenha():
    do_js = (WEB / "vista_pdf.js").read_text("utf-8").split("const LARGURAS = [")[1].split("]")[0]
    assert [int(x) for x in do_js.split(",")] == list(aplicacao.LARGURAS_PAGINA)


# ---------------------------------------------------------------------- a tela: o visualizador inteiro
TELA = r"""
const teclas = [], guardado = {};
document.addEventListener = (tipo, f) => { if (tipo === "keydown") teclas.push(f); };
globalThis.localStorage = { getItem: (k) => guardado[k] ?? null, setItem: (k, v) => { guardado[k] = v; } };
let topo = 0, lado = 0, larguraTela = 1000, fim = 1e6;   // `fim`: a altura de todas as páginas
const ate = (v) => Math.max(0, Math.min(v, fim - 740));
const roladas = [];
const pais = (no) => { const l = []; for (let x = no; x; x = x.pai) l.push(x); return l; };
const num = (s) => parseFloat(s) || 0;
Object.defineProperties(No.prototype, {
  clientWidth: { get: () => larguraTela }, clientHeight: { get: () => 740 }, scrollHeight: { get: () => fim },
  scrollTop: { get: () => topo, set: (v) => { topo = ate(v); } }, scrollLeft: { get: () => lado, set: (v) => { lado = v; } },
  children: { get() { return this.filhos; } }, firstChild: { get() { return this.filhos[0] || null; } }, parentElement: { get() { return this.pai; } }, isConnected: { get() { return pais(this).includes(corpo); } },
  classList: { set() {}, get() { const no = this, tem = () => no.className.split(" ").filter(Boolean);
    return { add: (c) => { if (!tem().includes(c)) no.className = [...tem(), c].join(" "); }, remove: (c) => { no.className = tem().filter((x) => x !== c).join(" "); },
      toggle: (c, sim) => { no.className = [...tem().filter((x) => x !== c), ...(sim ? [c] : [])].join(" "); } }; } },
});
Object.assign(No.prototype, {
  closest(s) { return pais(this).find((x) => s.split(",").some((um) => { um = um.trim(); return um === "[contenteditable]" ? false : casa(x, [um]); })) || null; },
  after(x) { x.pai = this.pai; this.pai.filhos.splice(this.pai.filhos.indexOf(this) + 1, 0, x); },
  dispatchEvent(e) { for (const f of this.ouvintes[e.type] || []) f(e); },
  select() {}, setPointerCapture() {}, removeEventListener(tipo, f) { this.ouvintes[tipo] = (this.ouvintes[tipo] || []).filter((x) => x !== f); },
  scrollIntoView() { const r = this.getBoundingClientRect(); topo = ate(topo + r.top); roladas.push(Number(this.filhos[0].dataset.pagina)); },
  scrollBy({ top = 0, left = 0 }) { topo = ate(topo + top); lado += left; },
  /** Uma coluna de linhas, cada uma com a altura da folha mais alta: basta para saber em que página se está. */
  getBoundingClientRect() {
    const folha = pais(this).find((x) => x.className.startsWith("folha-vista"));
    if (!folha) return { top: 0, left: 0, width: larguraTela, height: 700 };
    let y = -topo;
    for (const linha of rolagem().filhos) {
      const folhas = linha.filhos.map((x) => x.filhos[0]);
      if (folhas.includes(folha)) {
        const w = num(folha.style.width), h = num(folha.style.height), l = -lado, m = this.style;
        return this === folha || !m.top || !m.top.endsWith("%") ? { top: y, left: l, width: w, height: h, bottom: y + h, right: l + w }
          : { top: y + h * num(m.top) / 100, left: l + w * num(m.left) / 100, width: w * num(m.width) / 100, height: h * num(m.height) / 100,
              bottom: y + h * (num(m.top) + num(m.height)) / 100, right: l + w * (num(m.left) + num(m.width)) / 100 };
      }
      y += Math.max(...folhas.map((x) => num(x.style.height))) + 20;
    }
    return { top: y, left: 0, width: 0, height: 0 };
  },
});
const conteudo = new No("main"), moldura = new No("div");
conteudo.id = "conteudo"; moldura.id = "app"; corpo.append(moldura); moldura.append(conteudo);
conteudo.dataset.vista = "visualizador";
document.querySelector = (s) => (s === "#avisos" ? avisos : corpo.querySelector(s.replace("dialog[open]", "dialog")));
const rolagem = () => conteudo.querySelector(".visualizador-paginas");
const pedidos = [];
let n = 7, protegido = { pede_senha: false, imprimir: true, copiar: true, alterar: true }, anexos = [], fechado = false, buscar = () => ({}), texto = () => ({ texto: "Um trecho", cortado: false });
globalThis.fetch = async (caminho, o = {}) => {
  const corpoPedido = o.body ? JSON.parse(o.body) : null, fim = caminho.split("/").pop();
  pedidos.push([o.method || "GET", caminho, corpoPedido]);
  const ok = (d) => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => d, blob: async () => ({ size: 10 }) });
  const erro = (status, codigo, mensagem) => ({ ok: false, status, headers: { get: () => null }, json: async () => ({ erro: { codigo, mensagem } }) });
  if (fim === "paginas") return fechado ? erro(422, "pdf_protegido", "Pede senha.") : ok({ paginas: n, tamanhos: Array.from({ length: n }, () => [600, 800]) });
  if (fim === "protecao") return ok(protegido);
  if (fim === "marcadores") return ok({ marcadores: [] });
  if (fim === "anexos") return ok({ portfolio: false, anexos });
  if (fim === "buscar") { const r = await buscar(corpoPedido); return r.falha ? erro(...r.falha) : ok(r); }
  if (fim === "texto") { const r = await texto(corpoPedido); return r.falha ? erro(...r.falha) : ok(r); }
  return ok({});
};
URL.createObjectURL = (x) => "blob:x"; URL.revokeObjectURL = () => {};
const { app, estado } = base;
await import(new URL("campos.js", web));
await import(new URL("visualizador.js", web));
const versao = { id: "v1", numero: 1, paginas: 7 }, doc = { id: "d1", nome: "Autos.pdf", sou_dono: true, versao_atual: versao };
const abertas = [];
let marcando = null;
Object.assign(app, { arquivo: (id) => (id === "d1" ? doc : null), modoDesenhoLivre: () => null, modoDesenho: () => marcando, desenharQuadro() {}, marcasDeCampos: () => [], desenharBarra() {},
  desenharVista: (c) => app.vistaVisualizador(c), alternarSelecao: (a) => { estado.selecao.push({ documento_id: a.id }); }, ir: (s) => { estado.secao = s; }, mostrarArea() {},
  abrirFerramenta: (id) => abertas.push(id), abrirDetalhes() {}, abrirComentarios() {}, fecharDetalhes() {}, posicaoAssinatura: () => null });
Object.assign(estado, { ativo: "d1", vista: "visualizador", operacoes: [{ id: "ocr", parametros: [] }, { id: "remover_senha", parametros: [] }] });
const abrir = async () => { await app.vistaVisualizador(conteudo); await esperar(); };
const folha = (i) => conteudo.querySelectorAll(".folha-vista")[i - 1];
const icone = (nome, no = conteudo) => no.todos("button").find((b) => b.getAttribute("aria-label") === nome);
const clicar = async (b) => { assert.ok(b, "botão que não existe"); await b.disparar("click"); await esperar(); };
const tecla = async (key, mais = {}) => {
  let comida = false;
  const ev = { key, target: document.activeElement || corpo, preventDefault() { comida = true; this.defaultPrevented = true; }, stopImmediatePropagation() {}, ...mais };
  for (const f of ev.target === corpo ? [] : ev.target.ouvintes.keydown || []) f(ev);
  if (!comida) for (const f of teclas) { if (comida) break; f(ev); }
  await esperar();
  return comida;
};
const menu = async () => { await clicar(icone("Mais ações")); return corpo.querySelector(".menu-suspenso"); };
const noMenu = async (rotulo) => { const m = await menu(); await clicar(botaoDe(m, rotulo)); };
globalThis.window.innerWidth = 1000; globalThis.window.innerHeight = 800; globalThis.window.removeEventListener = document.removeEventListener = () => {};
await abrir();
"""


def _achadas(*paginas: int, **mais) -> str:
    return json.dumps({"ocorrencias": [{"pagina": p, "retangulos": [[60, 80, 120, 100]]} for p in paginas], "de": 1, "ate": 7, "paginas": 7, "proxima": None, "completa": True,
                       "acentos": True, "sem_texto": 0, **mais})


def test_procurar_pela_tela_marca_e_anda_pelas_ocorrencias():
    executar(TELA + "buscar = () => (" + _achadas(1, 4, 4) + r""");
      assert.ok(await tecla("f", { ctrlKey: true }));
      const faixa = conteudo.querySelector(".faixa-procura"), campo = faixa.todos("input")[0], conta = faixa.querySelector(".procura-conta");
      assert.equal(document.activeElement, campo);
      campo.value = "petição";
      await tecla("Enter");
      const ultimo = pedidos.at(-1);
      assert.deepEqual(ultimo.slice(0, 2), ["POST", "/api/v1/versoes/v1/buscar"]);
      assert.deepEqual(ultimo[2], { termo: "petição", a_partir_de: 1 });
      assert.ok(pedidos.every((p) => !decodeURIComponent(p[1]).includes("peti")), "o termo foi para a URL");
      const marcas = () => conteudo.querySelectorAll(".marca-procura"), atual = () => marcas().map((m) => (m.className.includes("atual") ? 1 : 0)).join("");
      assert.equal(conta.textContent, "1 de 3"); assert.equal(marcas().length, 3); assert.equal(atual(), "100");
      assert.deepEqual([marcas()[0].style.left, marcas()[0].style.top, marcas()[0].style.width], ["10%", "10%", "10%"]);
      await tecla("Enter"); assert.equal(conta.textContent, "2 de 3"); assert.equal(atual(), "010");
      assert.equal(app.paginaVisualizada("d1"), 4);
      await tecla("Enter", { shiftKey: true }); await tecla("Enter", { shiftKey: true });
      assert.equal(conta.textContent, "3 de 3");                       // dá a volta
      await clicar(icone("Próxima ocorrência")); assert.equal(conta.textContent, "1 de 3");
      await app.vistaVisualizador(conteudo);                            // outra parte da tela mandou redesenhar
      assert.equal(marcas().length, 3); assert.equal(conteudo.querySelector(".procura-conta").textContent, "1 de 3");
      await tecla("Escape");
      assert.equal(marcas().length, 0); assert.equal(conteudo.querySelector(".faixa-procura"), null);""")


def test_ocorrencia_sem_marca_leva_a_pagina_e_a_faixa_avisa():
    executar(TELA + "buscar = () => (" + _achadas(2) + r""");
      const inteira = buscar; buscar = () => { const r = inteira(); r.ocorrencias.push({ pagina: 5, retangulos: [] }); return r; };
      await tecla("f", { ctrlKey: true });
      const faixa = conteudo.querySelector(".faixa-procura"), conta = () => faixa.querySelector(".procura-conta").textContent;
      faixa.todos("input")[0].value = "petição"; await tecla("Enter");
      assert.equal(conta(), "1 de 2"); assert.match(faixa.querySelector(".procura-nota").textContent, /1 ocorrência está sem marca/);
      await tecla("Enter"); assert.equal(conta(), "2 de 2"); assert.equal(app.paginaVisualizada("d1"), 5);""")


def test_a_procura_diz_a_verdade_quando_nao_acha_corta_ou_falha():
    executar(TELA + r"""
      const um = { ocorrencias: [], de: 1, ate: 7, paginas: 7, proxima: null, completa: true, acentos: true, sem_texto: 0 };
      await clicar(icone("Procurar no texto"));
      const faixa = conteudo.querySelector(".faixa-procura"), campo = faixa.todos("input")[0], nota = () => faixa.querySelector(".procura-nota").textContent;
      const pedir = async (t, r) => { buscar = r; campo.value = t; await clicar(botaoDe(faixa, "Procurar")); };
      await pedir("a", () => um); assert.equal(nota(), "Nada encontrado.");
      await pedir("b", () => ({ ...um, sem_texto: 7 })); assert.match(nota(), /não tem texto/); assert.doesNotMatch(nota(), /Nada encontrado/);
      await clicar(botaoDe(faixa, "Fazer o OCR")); assert.deepEqual(abertas, ["ocr"]); assert.equal(estado.selecao[0].documento_id, "d1");
      await pedir("c", () => ({ ...um, sem_texto: 2 })); assert.match(nota(), /2 páginas só com imagem ficaram de fora/);
      await pedir("d", () => ({ ...um, acentos: false, sem_texto: null })); assert.match(nota(), /diferencia os acentos/);
      await pedir("e", () => ({ ...um, completa: false, ocorrencias: [{ pagina: 1, retangulos: [[0, 0, 1, 1]] }] })); assert.match(nota(), /Há mais ocorrências/);
      await pedir("f", () => ({ falha: [503, "servidor_ocupado", "Tente de novo em instantes."] })); assert.match(nota(), /Tente de novo/);
      const antes = pedidos.length; await clicar(botaoDe(faixa, "Procurar")); assert.equal(pedidos.length, antes + 1);   // o mesmo termo, de novo""")


def test_pdf_longo_continua_a_procura_e_para_quando_a_faixa_fecha():
    executar(TELA + r"""
      const parte = (de) => ({ ocorrencias: [{ pagina: de, retangulos: [[0, 0, 1, 1]] }], de, ate: de + 1, paginas: 7, proxima: de + 2 < 8 ? de + 2 : null, completa: true, acentos: true, sem_texto: 0 });
      buscar = (p) => parte(p.a_partir_de);
      await clicar(icone("Procurar no texto"));
      let faixa = conteudo.querySelector(".faixa-procura"), campo = faixa.todos("input")[0];
      campo.value = "x"; await clicar(botaoDe(faixa, "Procurar"));
      assert.deepEqual(pedidos.filter((p) => p[1].endsWith("buscar")).map((p) => p[2].a_partir_de), [1, 3, 5, 7]);
      assert.equal(faixa.querySelector(".procura-conta").textContent, "1 de 4");
      let soltar; buscar = (p) => new Promise((ok) => { soltar = () => ok(parte(p.a_partir_de)); });
      campo.value = "y"; const clique = botaoDe(faixa, "Procurar").disparar("click"); await esperar();
      const feitos = pedidos.length;
      await tecla("Escape"); soltar(); await clique; await esperar();
      assert.equal(pedidos.length, feitos, "continuou procurando com a faixa fechada");
      assert.equal(conteudo.querySelectorAll(".marca-procura").length, 0);""")


def test_copiar_a_pagina_inteira_pela_tela():
    executar(TELA + r"""
      await clicar(icone("Selecionar texto"));
      const faixa = conteudo.querySelector(".faixa-copia"), aviso = () => faixa.textContent;
      await clicar(botaoDe(faixa, "Copiar a página inteira"));
      assert.deepEqual(pedidos.at(-1), ["POST", "/api/v1/versoes/v1/texto", { pagina: 1, area: null }]);
      assert.equal(copiado, "Um trecho"); assert.match(aviso(), /Copiado da página 1: 9 letras/);
      const n1 = pedidos.length;
      texto = () => ({ texto: "  ", cortado: false });
      await clicar(botaoDe(faixa, "Copiar a página inteira"));
      assert.equal(pedidos.length, n1 + 1); assert.deepEqual(pedidos.at(-1)[2], { pagina: 1, area: null }); assert.match(aviso(), /não tem texto/);
      navigator.clipboard.writeText = async () => { throw new Error("não deixou"); };
      texto = () => ({ texto: "Outro", cortado: true });
      await clicar(botaoDe(faixa, "Copiar a página inteira")); assert.match(aviso(), /Ctrl\+C/); assert.match(aviso(), /cortado/);
      assert.equal(faixa.todos("textarea")[0].value, "Outro");
      await tecla("Escape"); assert.equal(conteudo.querySelector(".faixa-copia"), null);""")


def test_a_vista_girada_avisa_que_o_arquivo_nao_muda():
    executar(TELA + r"""
      await clicar(icone("Girar a vista"));
      const f = folha(1).getBoundingClientRect();
      assert.ok(f.width > f.height && folha(1).className.includes("vista-90"));
      assert.match(conteudo.textContent, /O arquivo não muda/);
      await clicar(botaoDe(conteudo, "Voltar ao normal")); assert.equal(folha(1).className, "folha-vista");""")


def test_o_que_a_protecao_bloqueia_aparece_e_a_copia_e_recusada():
    executar(TELA.replace("let n = 7, protegido = { pede_senha: false, imprimir: true, copiar: true, alterar: true }",
                          "let n = 7, protegido = { pede_senha: false, imprimir: false, copiar: false, alterar: true }") + r"""
      const faixa = conteudo.querySelector(".faixa-vista");
      assert.match(faixa.textContent, /não deixa imprimir nem copiar o texto\./);
      await clicar(icone("Selecionar texto")); assert.match(avisos.textContent, /bloqueou a cópia/); assert.equal(conteudo.querySelector(".faixa-copia"), null);
      await clicar(botaoDe(faixa, "Remover senha")); assert.deepEqual(abertas, ["remover_senha"]);
      await clicar(icone("Fechar o aviso")); await abrir(); assert.equal(conteudo.querySelector(".faixa-vista"), null);""")


def test_pdf_que_pede_senha_explica_no_lugar_das_paginas():
    executar(TELA.replace("fechado = false", "fechado = true") + r"""
      assert.equal(rolagem(), null);
      assert.match(conteudo.textContent, /pede senha para abrir/);
      await clicar(botaoDe(conteudo, "Remover senha")); assert.deepEqual(abertas, ["remover_senha"]);
      assert.equal(app.paginaVisualizada("d1"), null); assert.equal(await tecla("f", { ctrlKey: true }), false);""")


def test_zoom_pela_tela_guarda_a_preferencia_e_nao_sai_do_lugar():
    executar(TELA + r"""
      const valor = () => conteudo.querySelector(".zoom-valor").value, largura = () => num(folha(1).style.width), imagens = () => pedidos.filter((p) => p[1].includes("miniatura")).length;
      assert.equal(valor(), "100%"); assert.equal(largura(), 800);
      app.irParaPagina(doc, versao, 5); const f = folha(5).getBoundingClientRect(); topo += f.height / 2;      // no meio da página 5
      const antes = pedidos.filter((p) => !p[1].includes("miniatura")).length, no = folha(5);
      await tecla("+", { ctrlKey: true });
      assert.equal(valor(), "110%"); assert.equal(app.paginaVisualizada("d1"), 5);
      const g = folha(5).getBoundingClientRect(); assert.ok(Math.abs(-g.top / g.height - 0.5) < 0.01, "a página saiu do lugar");
      assert.equal(folha(5), no); assert.equal(pedidos.filter((p) => !p[1].includes("miniatura")).length, antes);  // nada foi recarregado
      await clicar(icone("Ajustar à largura")); assert.ok(Math.abs(largura() - 960) <= 1); assert.equal(icone("Ajustar à largura").getAttribute("aria-pressed"), "true");
      await clicar(icone("Ajustar à página")); assert.ok(num(folha(1).style.height) <= 700);
      const campo = conteudo.querySelector(".zoom-valor"); campo.value = "250"; await campo.disparar("change");
      assert.equal(largura(), 2000);
      campo.value = "muito"; document.activeElement = null; await campo.disparar("change"); assert.equal(valor(), "250%");
      assert.deepEqual(JSON.parse(guardado["autospdf.visualizador"]).zoom, 2.5);
      await tecla("0", { ctrlKey: true }); assert.equal(valor(), "100%");""")


def test_o_campo_do_zoom_mostra_o_que_vale_mesmo_com_o_foco_nele():
    executar(TELA + r"""
      const campo = conteudo.querySelector(".zoom-valor"); let marcou = 0; campo.select = () => { marcou++; };
      document.activeElement = campo;
      campo.value = "900"; await campo.disparar("change"); assert.equal(campo.value, "400%"); assert.equal(marcou, 1);
      campo.value = "muito"; await campo.disparar("change"); assert.equal(campo.value, "400%");""")


def test_no_fim_do_documento_vale_a_pagina_pedida_ate_a_pessoa_rolar():
    """Com o zoom baixo cabem várias páginas na tela, e a rolagem para antes de a pedida chegar ao alto."""
    executar(TELA + r"""
      const campo = conteudo.querySelector(".zoom-valor"), ir = conteudo.querySelector(".ir-para"), atual = () => app.paginaVisualizada("d1");
      campo.value = "25"; await campo.disparar("change"); fim = 7 * (num(folha(1).style.height) + 20);
      ir.value = "6"; await ir.disparar("change"); assert.equal(atual(), 6); assert.equal(topo, fim - 740);
      await clicar(icone("Última página")); assert.equal(atual(), 7);
      await clicar(icone("Página anterior")); assert.equal(atual(), 6);
      await rolagem().disparar("wheel"); assert.equal(atual(), 7);          // quem rola manda: no fim, a última
      await clicar(icone("Página anterior")); await clicar(icone("Página anterior")); assert.equal(atual(), 5);
      await tecla("PageDown"); assert.equal(atual(), 7);""")


def test_a_imagem_maior_so_e_pedida_com_zoom_e_a_menor_fica_ate_ela_chegar():
    executar(TELA + r"""
      const larguras = () => pedidos.filter((p) => p[1].includes("paginas/1/miniatura")).map((p) => Number(p[1].split("largura=")[1]));
      const img = () => folha(1).querySelectorAll(".pagina-img");
      for (const x of [120, 800]) assert.ok(larguras().includes(x), larguras());
      assert.ok(Math.max(...larguras()) === 800);
      const primeira = img()[0]; primeira.disparar("load");
      const campo = conteudo.querySelector(".zoom-valor"); campo.value = "200"; await campo.disparar("change"); await esperar();
      assert.ok(larguras().includes(1800)); assert.equal(img().length, 2); assert.equal(img()[0], primeira);
      img()[1].ouvintes.load.forEach((f) => f()); assert.equal(img().length, 1); assert.notEqual(img()[0], primeira);
      const quantas = pedidos.length; campo.value = "100"; await campo.disparar("change"); await esperar(); assert.equal(pedidos.length, quantas);   // a grande serve""")


def test_o_ajuste_acompanha_a_janela_e_o_zoom_escolhido_nao():
    executar("""
      let mudou; globalThis.ResizeObserver = class { constructor(f) { mudou = f; } observe() {} disconnect() {} };
      globalThis.requestAnimationFrame = (f) => { f(); return 1; }; globalThis.cancelAnimationFrame = () => {};
    """ + TELA + r"""
      const largura = () => num(folha(1).style.width);
      await clicar(icone("Ajustar à largura")); app.irParaPagina(doc, versao, 4);
      larguraTela = 640; mudou(); assert.ok(Math.abs(largura() - 600) <= 1); assert.equal(app.paginaVisualizada("d1"), 4);
      await tecla("0", { ctrlKey: true }); assert.equal(largura(), 800);
      larguraTela = 900; mudou(); assert.equal(largura(), 800);
      await clicar(icone("Ajustar à largura")); rolagem().pai = null; conteudo.replaceChildren(); larguraTela = 0; const antes = topo; mudou(); assert.equal(topo, antes);   // saiu da tela""")


def test_na_tela_estreita_a_navegacao_abre_por_cima_e_fecha_sozinha():
    executar(TELA + r"""
      globalThis.window.matchMedia = () => ({ matches: true });
      const aberta = () => conteudo.querySelector(".visualizador").className.includes("com-lateral");
      assert.ok(!aberta());
      await noMenu("Mostrar a navegação lateral"); assert.ok(aberta());
      const mini = conteudo.querySelectorAll(".miniatura-nav")[2]; await clicar(mini); assert.ok(!aberta()); assert.equal(app.paginaVisualizada("d1"), 3);
      await noMenu("Mostrar a navegação lateral"); document.activeElement = null; assert.ok(await tecla("Escape")); assert.ok(!aberta());
      assert.ok(!JSON.parse(guardado["autospdf.visualizador"] || "{}").lateral);   // não vira preferência""")


def test_o_visualizador_de_verdade_fala_com_as_rotas_de_verdade(contas):
    """A tela lê os mesmos nomes que o servidor devolve."""
    v = _id(contas["ana"], "nomes.pdf", montar_pdf([Pagina().texto(72, 700, "alvo")]))
    achou = _buscar(contas["ana"], v, "alvo").json()
    executar(TELA + r"""
      const { achou, copiou, protegeu } = JSON.parse(process.argv[2]);
      buscar = () => achou; texto = () => copiou;
      await clicar(icone("Procurar no texto")); const campo = conteudo.querySelector(".faixa-procura").todos("input")[0]; campo.value = "alvo"; await tecla("Enter");
      assert.equal(conteudo.querySelector(".procura-conta").textContent, "1 de 1"); assert.equal(conteudo.querySelector(".procura-nota").textContent, "");
      await clicar(icone("Selecionar texto")); await clicar(botaoDe(conteudo, "Copiar a página inteira")); assert.equal(copiado.trim(), "alvo");
      assert.deepEqual(Object.keys(protegeu).filter((k) => k !== "versao_id").sort(), Object.keys(protegido).sort());""",
             {"achou": achou, "copiou": _copiar(contas["ana"], v, 1).json(), "protegeu": contas["ana"].get(f"/api/v1/versoes/{v}/protecao").json()})


def test_atalhos_nao_roubam_teclas_de_campos_de_caixas_nem_do_desenho():
    executar(TELA + r"""
      const aqui = () => app.paginaVisualizada("d1");
      document.activeElement = null;
      assert.ok(await tecla("End")); assert.equal(aqui(), 7);
      assert.ok(await tecla("Home")); assert.equal(aqui(), 1);
      assert.ok(await tecla("ArrowRight")); assert.equal(aqui(), 2);
      topo += 10; const t = topo; await tecla("PageDown"); assert.ok(topo > t + 600); await tecla("PageUp"); await tecla("ArrowDown"); assert.equal(topo, t + 60);
      const fora = new No("input"); corpo.append(fora); document.activeElement = fora;
      for (const k of ["Home", "?", "ArrowDown", "Escape"]) assert.equal(await tecla(k), false, k);
      for (const k of ["f", "+", "0"]) assert.equal(await tecla(k, { ctrlKey: true }), false, "Ctrl+" + k);
      const painel = new No("aside"), item = new No("button"); painel.append(item); corpo.append(painel); document.activeElement = item;
      assert.equal(await tecla("ArrowDown"), false);                    // a lista de ferramentas usa as setas
      document.activeElement = null;
      await clicar(icone("Procurar no texto")); document.activeElement = null;
      app.desenhoAberto = () => true; assert.equal(await tecla("Escape"), false); app.desenhoAberto = () => false;
      assert.ok(await tecla("Escape")); assert.equal(conteudo.querySelector(".faixa-procura"), null);
      document.activeElement = null;
      assert.ok(await tecla("?")); const caixa = corpo.todos("dialog")[0]; assert.match(caixa.textContent, /Ctrl\+F/);
      for (const k of ["End", "Escape", "?"]) assert.equal(await tecla(k), false, k + " com caixa aberta");
      estado.vista = "arquivos"; caixa.remove(); assert.equal(await tecla("End"), false);""")


def test_duas_paginas_lado_a_lado_e_a_primeira_sozinha():
    executar(TELA + r"""
      const linhas = () => rolagem().filhos.map((l) => l.filhos.map((v) => Number(v.filhos[0].filhos[0].dataset.pagina)));
      await noMenu("Duas páginas lado a lado");
      assert.deepEqual(linhas(), [[1], [2, 3], [4, 5], [6, 7]]);
      assert.ok(2 * num(folha(2).style.width) + 12 <= 960);
      await clicar(icone("Próxima página")); assert.equal(app.paginaVisualizada("d1"), 2);
      await clicar(icone("Próxima página")); assert.equal(app.paginaVisualizada("d1"), 4);
      await clicar(icone("Página anterior")); assert.equal(app.paginaVisualizada("d1"), 2);
      await noMenu("Juntar a primeira página à segunda"); assert.deepEqual(linhas()[0], [1, 2]);
      await clicar(icone("Última página")); assert.equal(app.paginaVisualizada("d1"), 7);
      await clicar(icone("Primeira página")); assert.equal(app.paginaVisualizada("d1"), 1);
      await noMenu("Uma página por vez"); assert.equal(linhas().length, 7);""")


def test_na_marcacao_a_vista_volta_ao_normal_e_a_copia_desliga():
    executar(TELA + r"""
      await clicar(icone("Girar a vista")); await clicar(icone("Selecionar texto"));
      marcando = { classe: "area-tarja", icone: "tarjar-area", texto: "Marque." };
      await abrir();
      assert.equal(folha(1).className, "folha-vista"); assert.equal(conteudo.querySelector(".faixa-copia"), null);
      assert.ok(icone("Girar a vista").disabled || icone("Girar a vista").getAttribute("disabled") !== null);
      app.aoMudarRegioes = () => {};
      const camada = folha(3).querySelector(".camada"), f = folha(3).getBoundingClientRect();
      const ev = (x, y) => ({ button: 0, pointerId: 1, target: camada, preventDefault() {}, clientX: f.left + x * f.width, clientY: f.top + y * f.height });
      camada.ouvintes.pointerdown[0](ev(0.1, 0.1)); camada.ouvintes.pointerup[0](ev(0.5, 0.3));
      const [r] = estado.regioes; assert.equal(r.pagina, 3); assert.ok(Math.abs(r.largura - 0.4) < 1e-6 && Math.abs(r.y - 0.1) < 1e-6);
      assert.ok(pedidos.every((p) => !p[1].endsWith("/texto")));""")


def test_aba_de_anexos_so_quando_ha_e_o_modo_leitura_volta_com_esc():
    executar(TELA.replace("anexos = []", 'anexos = [{ numero: 1, nome: "procuracao.pdf", tamanho: 10, descricao: "" }]') + r"""
      const aba = conteudo.todos("button").find((b) => b.textContent.startsWith("Anexos"));
      assert.equal(aba.textContent, "Anexos (1)"); await clicar(aba);
      assert.match(conteudo.querySelector(".lateral-corpo").textContent, /procuracao\.pdf/); assert.ok(icone("Baixar procuracao.pdf"));
      anexos = []; await abrir(); assert.equal(conteudo.todos("button").find((b) => b.textContent.startsWith("Anexos")), undefined);
      await noMenu("Modo leitura"); assert.equal(moldura.dataset.leitura, "1");
      assert.ok(botaoDe(conteudo, "Sair da leitura"));
      document.activeElement = null; assert.ok(await tecla("Escape")); assert.equal(moldura.dataset.leitura, undefined);
      await noMenu("Modo leitura"); await clicar(botaoDe(conteudo, "Sair da leitura")); assert.equal(moldura.dataset.leitura, undefined);""")


def test_o_que_sai_da_barra_estreita_aparece_no_menu_mais():
    executar(TELA + r"""
      const rotulos = async () => { const m = await menu(); const l = m.todos("button").map((b) => b.textContent); m.remove(); await clicar(icone("Mais ações")); return l; };
      assert.ok(!(await rotulos()).includes("Comentários"));
      for (const b of conteudo.todos("button")) if (/recolhe-/.test(b.className)) b.offsetParent = null;   // a folha de estilos escondeu
      const l = await rotulos();
      for (const r of ["Comentários", "Selecionar texto", "Girar a vista", "Compartilhar", "Detalhes do arquivo", "Ajustar à largura", "Modo leitura", "Atalhos do teclado"]) assert.ok(l.includes(r), r);
      for (const r of ["Procurar no texto", "Diminuir zoom", "Aumentar zoom", "Baixar", "Imprimir"]) {
        assert.ok(!l.includes(r) && !/recolhe-/.test(icone(r).className), r + " fica na barra"); }
      for (const b of conteudo.querySelector(".visualizador-barra").todos("button")) if (!b.textContent) assert.ok(b.getAttribute("aria-label") && b.getAttribute("title"), "botão sem nome");""")


# ---------------------------------------------------------------------- a imagem grande
def test_a_imagem_ampliada_e_desenhada_em_lotes_menores(contas, estado, monkeypatch):
    pedidos = []

    def imagens(dados, inicio, fim, dpi, **_):
        pedidos.append((inicio, fim, dpi))
        return [b"\x89PNG" + bytes([n]) for n in range(inicio, fim + 1)]

    monkeypatch.setattr(estado.stirling, "imagens_paginas", imagens)
    v = _id(contas["ana"], "ampliar.pdf", montar_pdf([Pagina().texto(72, 700, str(n)) for n in range(10)]))
    pedir = lambda n, largura: contas["ana"].get(f"/api/v1/versoes/{v}/paginas/{n}/miniatura", params={"largura": largura})  # noqa: E731
    assert [pedir(3, x).status_code for x in (1200, 1800, 2400, 9999)] == [200] * 4
    assert [(a, b) for a, b, _ in pedidos] == [(1, 8), (1, 4), (3, 4)]   # 2400 é o teto: o último veio do que estava guardado
    assert [d for *_, d in pedidos] == [146, 218, 291]
    assert pedir(3, 1800).content == b"\x89PNG\x03"


def test_pagina_enorme_nao_gera_uma_imagem_enorme():
    """Uma tira de 200 x 14.400 pontos a 300 dpi teria 50 milhões de pontos; a conta limita pela área."""
    assert aplicacao._dpi_da_pagina([[595, 842]] * 8, 1200) == 146
    for tamanhos, largura in (([[200, 14400]] * 2, 2400), ([[200, 14400]] * 4, 1800), ([[14400, 14400]] * 2, 2400)):
        dpi = aplicacao._dpi_da_pagina(tamanhos, largura)
        assert sum(w * h for w, h in tamanhos) * (dpi / 72) ** 2 <= 26_000_000 and dpi >= 10
