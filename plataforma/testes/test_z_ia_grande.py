"""O assistente de IA num PDF maior que um pedido: lê o texto só das páginas de que precisa, sem o arquivo na memória (ADR 83)."""

from __future__ import annotations

import io
import os
import socket

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, NumberObject, StreamObject

from autospdf import ferramentas_pdf, formularios, sinteticos
from ia_simulada import ModeloLocalSimulado
from test_z_envio_em_partes import _concluir, _mandar_tudo, app_partes, ana, cfg, chefe, e  # noqa: F401  (fixtures)
from test_z_paginas_de_pdf_longo import _contar

MB = 1024 * 1024
P = sinteticos.Pagina


def _pesado(pdf: bytes, kb: int = 60) -> bytes:
    """Uma imagem que não comprime nos recursos de cada página, como num PDF digitalizado com camada de texto."""
    w = PdfWriter(clone_from=io.BytesIO(pdf))
    for p in w.pages:
        s = StreamObject()
        s._data = os.urandom(kb * 1024)
        s.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"), NameObject("/Width"): NumberObject(1),
                  NameObject("/Height"): NumberObject(1), NameObject("/BitsPerComponent"): NumberObject(8), NameObject("/ColorSpace"): NameObject("/DeviceGray")})
        recursos = p["/Resources"].get_object()
        x = recursos.setdefault(NameObject("/XObject"), DictionaryObject()).get_object()
        x[NameObject("/Digitalizada")] = w._add_object(s)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _autos(paginas: int = 80, linhas: int = 6) -> bytes:
    def pagina(n: int):
        p = P().texto(72, 780, f"Autos, folha {n}")
        for i in range(linhas):
            p = p.texto(72, 740 - 14 * i, f"Na folha {n}, linha {i}, consta que o valor da causa e de {n} mil reais.")
        return p
    return _pesado(sinteticos.montar_pdf([pagina(n) for n in range(1, paginas + 1)], titulo="Autos"))


@pytest.fixture()
def local(app_partes, e):  # noqa: F811
    sim, c = ModeloLocalSimulado(), app_partes.state.st["e"].config
    c.ia_provedor, c.ia_url, c.ia_modelo, c.ia_chave, c.ia_envio_externo = "local", sim.url, sim.modelo, "", False
    e.transporte_ia, e.resolver_ia = sim.transporte(), lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 0))]
    return sim


@pytest.fixture()
def sem_inteiro(e, monkeypatch):  # noqa: F811
    monkeypatch.setattr(e.arm, "carregar", lambda *_a, **_k: pytest.fail("o PDF inteiro foi para a memória"))
    return _contar(monkeypatch)


def _subir(u, dados: bytes) -> str:
    assert len(dados) > 3 * MB
    return _concluir(u, _mandar_tudo(u, dados))["resultado"]["versao_atual"]["id"]


def _enviado(local) -> str:  # noqa: F811
    return local.pedidos[-1]["corpo"]["messages"][1]["content"]


def test_perguntar_le_so_as_paginas_escolhidas(ana, local, sem_inteiro):  # noqa: F811
    vid = _subir(ana, _autos())
    assert ana.get(f"/api/v1/versoes/{vid}/paginas").json()["paginas"] == 80
    sem_inteiro.clear()
    r = ana.post("/api/v1/ia/perguntar", json={"versao_id": vid, "pergunta": "Qual o valor?", "paginas": "70-71"})
    assert r.status_code == 200, r.text
    assert "Na folha 70, linha 5" in _enviado(local) and "Na folha 71" in _enviado(local) and "folha 69" not in _enviado(local)
    assert r.json()["paginas"] == "70-71" and sum(sem_inteiro) < 1.5 * MB, "leu mais do que as páginas pedidas"
    r = ana.post("/api/v1/ia/perguntar", json={"versao_id": vid, "pergunta": "Qual o valor?", "paginas": "81"})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "paginas_invalidas"


def test_sem_paginas_para_de_ler_quando_ja_nao_cabe_e_sugere_por_onde_comecar(ana, e, local, sem_inteiro):  # noqa: F811
    vid = _subir(ana, _autos())
    ana.get(f"/api/v1/versoes/{vid}/paginas")
    sem_inteiro.clear()
    e.config.ia_max_caracteres = 1000   # duas folhas por vez
    r = ana.post("/api/v1/ia/perguntar", json={"versao_id": vid, "pergunta": "Qual o valor?"})
    erro = r.json()["erro"]
    assert r.status_code == 422 and erro["codigo"] == "documento_longo" and "mais de " in erro["mensagem"] and local.pedidos == []
    assert erro["detalhe"]["paginas"] == 80 and erro["detalhe"]["intervalos"][:2] == ["1-2", "3-4"] and len(erro["detalhe"]["intervalos"]) == 20
    assert sum(sem_inteiro) < 4 * MB, "leu o documento inteiro para dizer que ele não cabe"


def test_classificar_le_so_o_comeco_e_diz_ate_onde(ana, local, sem_inteiro):  # noqa: F811
    vid = _subir(ana, _autos(linhas=20))
    ana.get(f"/api/v1/versoes/{vid}/paginas")
    sem_inteiro.clear()
    r = ana.post("/api/v1/ia/classificar", json={"versao_id": vid})
    assert r.status_code == 200, r.text
    ultima = int(r.json()["paginas"].split("-")[1])
    assert 3 < ultima < 20 and f"páginas 1-{ultima} (de 80)" in _enviado(local) and sum(sem_inteiro) < 2.5 * MB


def _com_formulario() -> bytes:
    folhas = [P().texto(72, 780, f"Folha {n}") for n in range(1, 61)]
    folhas[39] = (P().texto(72, 780, "PROCURACAO", 16).texto(72, 740, "Nome completo:", 11).texto(72, 700, "CPF:", 11)
                  .texto(72, 665, "Endereco: ______________________________", 11))
    return _pesado(sinteticos.montar_pdf(folhas, titulo="Autos com procuração"))


def test_campos_da_pagina_escolhida_e_so_ela_vai_ao_pdfcraft(ana, e, local, sem_inteiro, monkeypatch):  # noqa: F811
    motor, recebidos = e.pdfcraft, []
    for nome in ("ler_linhas", "detectar_campos"):
        original = getattr(motor, nome)
        monkeypatch.setattr(motor, nome, lambda dados, *a, _o=original: (recebidos.append(len(PdfReader(io.BytesIO(dados)).pages)), _o(dados, *a))[1])
    vid = _subir(ana, _com_formulario())
    r = ana.post("/api/v1/ia/campos", json={"versao_id": vid, "paginas": "40"})
    assert r.status_code == 200, r.text
    assert {c["nome"] for c in r.json()["campos"]} == {"Nome completo", "CPF", "Endereco"} and {c["pagina"] for c in r.json()["campos"]} == {40}
    assert recebidos == [1, 1] and "[página 40]" in _enviado(local)


def test_paginas_que_nao_cabem_no_pdfcraft_sao_recusadas_com_o_que_fazer(ana, local):  # noqa: F811
    vid = _subir(ana, _pesado(sinteticos.montar_pdf([P().texto(72, 780, f"Folha {n}") for n in range(1, 7)]), kb=900))
    r = ana.post("/api/v1/ia/campos", json={"versao_id": vid, "paginas": "1-4"})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "paginas_grandes" and "menos páginas" in r.json()["erro"]["mensagem"]


def test_campo_que_ja_existe_na_pagina_continua_sendo_visto():
    from pypdf.generic import ArrayObject, FloatObject, TextStringObject
    N = NameObject
    w = PdfWriter(clone_from=io.BytesIO(_com_formulario()))
    campo = w._add_object(DictionaryObject({N("/Type"): N("/Annot"), N("/Subtype"): N("/Widget"), N("/FT"): N("/Tx"), N("/T"): TextStringObject("CPF"),
                                            N("/Rect"): ArrayObject([FloatObject(v) for v in (100, 695, 250, 712)])}))
    w.pages[39][N("/Annots")] = ArrayObject([campo])
    w.root_object[N("/AcroForm")] = DictionaryObject({N("/Fields"): ArrayObject([campo])})
    b = io.BytesIO()
    w.write(b)
    arquivo = io.BufferedReader(io.BytesIO(b.getvalue()))
    nomes, posicoes = formularios.existentes(arquivo, [40], ferramentas_pdf.info_paginas(arquivo)["onde"])
    assert (nomes, posicoes) == formularios.existentes(b.getvalue()) and nomes == {"CPF"} and list(posicoes) == [40]


@pytest.mark.parametrize("estragar", [False, True])
def test_texto_por_pagina_e_o_mesmo_nas_duas_leituras(estragar):
    dados = _autos(5)
    if estragar:   # índice errado: só a leitura tolerante abre
        dados = dados.replace(b"startxref\n", b"startxref\n9", 1)
    esperado = ferramentas_pdf.texto_por_pagina(dados)
    arquivo = io.BufferedReader(io.BytesIO(dados))
    direto = ferramentas_pdf.Textos(arquivo, onde=None if estragar else ferramentas_pdf.info_paginas(arquivo)["onde"])
    assert len(direto) == 5 and [direto[i] for i in range(5)] == esperado and "folha 5, linha 5" in esperado[4]
