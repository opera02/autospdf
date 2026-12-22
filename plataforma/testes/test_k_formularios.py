"""Formulários (PDF-28): ler, preencher, criar, editar, desbloquear e exportar campos."""

from __future__ import annotations

import io
import json
import struct
import zipfile

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, NameObject, TextStringObject

from autospdf import sinteticos
from imagem_png import caixa_escura

P = sinteticos.Pagina
DUAS = sinteticos.montar_pdf([P().texto(72, 780, f"Ficha {i}", 20) for i in (1, 2)], "Ficha")
CAMPOS = [
    {"tipo": "texto", "nome": "nome", "rotulo": "Nome completo", "pagina": 1, "x": 0.1, "y": 0.2, "largura": 0.4, "altura": 0.03, "obrigatorio": True, "maximo": 30},
    {"tipo": "texto", "nome": "obs", "pagina": 1, "x": 0.1, "y": 0.3, "largura": 0.6, "altura": 0.1, "multilinha": True},
    {"tipo": "caixa", "nome": "aceite", "pagina": 1, "x": 0.1, "y": 0.45, "largura": 0.03, "altura": 0.02},
    {"tipo": "lista", "nome": "estado", "pagina": 1, "x": 0.1, "y": 0.5, "largura": 0.2, "altura": 0.03, "opcoes": ["SP", "RJ", "MG"]},
    {"tipo": "opcoes", "nome": "regime", "pagina": 2, "x": 0.1, "y": 0.3, "largura": 0.2, "altura": 0.1, "opcoes": ["CLT", "PJ"]},
    {"tipo": "lista_multipla", "nome": "pedidos", "pagina": 2, "x": 0.1, "y": 0.5, "largura": 0.3, "altura": 0.1, "opcoes": ["A", "B", "C"]},
    {"tipo": "assinatura", "nome": "assinatura_cliente", "pagina": 2, "x": 0.1, "y": 0.7, "largura": 0.3, "altura": 0.08},
]
VALORES = {"nome": "José da Conceição", "obs": "linha 1\nlinha 2", "aceite": True, "estado": "RJ", "regime": "PJ", "pedidos": ["A", "C"]}


def _ler(dados: bytes) -> PdfReader:
    return PdfReader(io.BytesIO(dados))


def _texto(dados: bytes) -> str:
    return " ".join(" ".join((p.extract_text() or "").split()) for p in _ler(dados).pages)


def _gravar(w: PdfWriter) -> bytes:
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _rodar(usuario, executor, op, vid, **params):
    r, t = usuario.operar(op, [vid], executor, **params)
    assert r.status_code == 202, r.text
    return t


def _saida(usuario, t) -> tuple[str, bytes]:
    assert t["estado"] == "concluido", t["erro"]
    vid = t["resultado"]["saidas"][0]["versao_id"]
    return vid, usuario.get(f"/api/v1/versoes/{vid}/conteudo").content


def _campos(usuario, vid) -> dict[str, dict]:
    r = usuario.get(f"/api/v1/versoes/{vid}/campos")
    assert r.status_code == 200, r.text
    return {c["nome"]: c for c in r.json()["campos"]}


def _com_campos(usuario, executor, campos=CAMPOS, dados=DUAS) -> str:
    vid = usuario.enviar("Ficha.pdf", dados).json()["versao_atual"]["id"]
    return _saida(usuario, _rodar(usuario, executor, "criar_campos", vid, campos=campos))[0]


# ---------------------------------------------------------------- criar e ler
def test_criar_e_ler_campos(contas, executor):
    ana = contas["ana"]
    c = _campos(ana, _com_campos(ana, executor))
    assert {n: x["tipo"] for n, x in c.items()} == {x["nome"]: x["tipo"] for x in CAMPOS}
    assert c["nome"]["rotulo"] == "Nome completo" and c["nome"]["obrigatorio"] and c["nome"]["maximo"] == 30
    assert c["obs"]["multilinha"] and [o["valor"] for o in c["estado"]["opcoes"]] == ["SP", "RJ", "MG"]
    assert c["pedidos"]["multipla"] and c["aceite"]["valor"] is False
    pos = c["nome"]["posicoes"][0]
    assert pos["pagina"] == 1 and all(abs(pos[k] - CAMPOS[0][k]) < 0.002 for k in ("x", "y", "largura", "altura"))


@pytest.mark.parametrize("angulo", [90, 180, 270])
def test_campo_em_pagina_girada_fica_onde_foi_desenhado_e_em_pe(contas, executor, angulo):
    ana = contas["ana"]
    w = PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf([P()], "Em branco")))
    w.pages[0].rotate(angulo)
    vid = _com_campos(ana, executor, CAMPOS[:1], _gravar(w))
    pos = _campos(ana, vid)["nome"]["posicoes"][0]
    assert all(abs(pos[k] - CAMPOS[0][k]) < 0.002 for k in ("x", "y", "largura", "altura")), pos
    novo, _ = _saida(ana, _rodar(ana, executor, "preencher_formulario", vid, valores={"nome": "Maria Exemplo"}))
    png = ana.get(f"/api/v1/versoes/{novo}/paginas/1/miniatura?largura=800").content
    larg, alt = struct.unpack(">II", png[16:24])
    x0, y0, x1, y1 = caixa_escura(png)
    assert x1 - x0 > 3 * (y1 - y0)  # o texto corre na horizontal de quem lê
    assert 0.1 <= x0 / larg < 0.12 and 0.2 <= y0 / alt and y1 / alt <= 0.235, (x0 / larg, y0 / alt, y1 / alt)


def test_nomes_repetidos_ou_invalidos_sao_recusados(contas, executor):
    ana = contas["ana"]
    vid = _com_campos(ana, executor, CAMPOS[:1])
    for ruim in ([CAMPOS[0], CAMPOS[0]], [{**CAMPOS[0], "nome": "a.b"}], [{**CAMPOS[0], "nome": ""}], [{**CAMPOS[0], "tipo": "botao"}],
                 [{**CAMPOS[3], "opcoes": []}], [{**CAMPOS[0], "x": 0.9}], [{**CAMPOS[0], "acao": "uri:http://x"}], []):
        r = ana.post("/api/v1/operacoes/criar_campos", json={"entradas": [vid], "parametros": {"campos": ruim}})
        assert r.status_code == 422, (ruim, r.text)
    t = _rodar(ana, executor, "criar_campos", vid, campos=CAMPOS[:1])
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "campo_repetido", t


# ---------------------------------------------------------------- preencher
def test_preencher_confere_os_valores_e_preserva_o_formulario(contas, executor):
    ana = contas["ana"]
    vid = _com_campos(ana, executor)
    t = _rodar(ana, executor, "preencher_formulario", vid, valores=VALORES)
    novo, dados = _saida(ana, t)
    c = _campos(ana, novo)
    assert {n: c[n]["valor"] for n in VALORES} == VALORES
    assert t["resultado"]["conferencia"]["estado"] == "conferida" and t["resultado"]["conferencia"]["campos"] == 6
    assert _campos(ana, vid)["nome"]["valor"] == ""  # a versão anterior continua em branco


def test_preencher_e_achatar(contas, executor):
    ana = contas["ana"]
    novo, dados = _saida(ana, _rodar(ana, executor, "preencher_formulario", _com_campos(ana, executor), valores=VALORES, achatar=True))
    assert "José da Conceição" in _texto(dados) and "linha 2" in _texto(dados)
    assert _campos(ana, novo) == {}


def test_limite_de_caracteres_nao_espaca_as_letras(contas, executor):
    """O núcleo liga o modo "pente" (uma letra por casa) em todo campo com limite; aqui o limite é só limite."""
    ana = contas["ana"]
    dados = ana.get(f"/api/v1/versoes/{_com_campos(ana, executor, CAMPOS[:1])}/conteudo").content
    campo = _ler(dados).pages[0]["/Annots"][0].get_object()
    assert campo["/MaxLen"] == 30 and not int(campo.get("/Ff", 0)) & (1 << 24)


def test_visualizador_e_imagens_mostram_o_que_foi_preenchido(contas, executor):
    """Sem pedir anotações ao núcleo, campos preenchidos, carimbos e notas somem da tela e das imagens exportadas."""
    ana = contas["ana"]
    em_branco = sinteticos.montar_pdf([P()], "Em branco")
    vid = _com_campos(ana, executor, CAMPOS[:1], em_branco)
    novo, _ = _saida(ana, _rodar(ana, executor, "preencher_formulario", vid, valores={"nome": "Maria"}))
    caixa = caixa_escura(ana.get(f"/api/v1/versoes/{novo}/paginas/1/miniatura?largura=800").content)
    assert caixa and 70 < caixa[0] < 110 and 200 < caixa[1] < 270, caixa
    t = _rodar(ana, executor, "pdf_para_imagens", novo)
    png = ana.get(f"/api/v1/trabalhos/{t['id']}/arquivo").content
    if png[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(png)) as z:
            png = z.read(z.namelist()[0])
    assert caixa_escura(png)


def test_avisa_obrigatorios_que_ficaram_em_branco(contas, executor):
    ana = contas["ana"]
    t = _rodar(ana, executor, "preencher_formulario", _com_campos(ana, executor), valores={"estado": "SP"})
    assert t["resultado"]["conferencia"]["obrigatorios_vazios"] == ["Nome completo"]


@pytest.mark.parametrize("valores, codigo", [
    ({"nao_existe": "x"}, "campo_inexistente"), ({"estado": "ZZ"}, "opcao_invalida"), ({"regime": "Outro"}, "opcao_invalida"),
    ({"pedidos": ["A", "Z"]}, "opcao_invalida"), ({"nome": "x" * 31}, "texto_longo_demais"), ({"assinatura_cliente": "x"}, "campo_nao_preenchivel"),
    ({"nome": "漢字"}, "caracteres_nao_aceitos"), ({"aceite": "talvez"}, "opcao_invalida")])
def test_valor_invalido_falha_em_vez_de_ser_ignorado(contas, executor, valores, codigo):
    """O núcleo ignora em silêncio campos e opções que não existem e aceita texto acima do limite."""
    ana = contas["ana"]
    t = _rodar(ana, executor, "preencher_formulario", _com_campos(ana, executor), valores=valores)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == codigo, t


def test_valores_sao_cifrados_na_fila_e_apagados_depois(contas, executor, estado):
    ana = contas["ana"]
    vid = _com_campos(ana, executor)
    r = ana.post("/api/v1/operacoes/preencher_formulario", json={"entradas": [vid], "parametros": {"valores": {"nome": "Segredo Da Silva"}}})
    tid = r.json()["id"]
    with estado.banco.conexao() as c:
        bruto = json.dumps(c.execute("SELECT parametros FROM trabalhos WHERE id = %s", (tid,)).fetchone()["parametros"])
    assert "Segredo" not in bruto and "valores" in bruto and "Segredo" not in r.text
    executor.executar_pendentes()
    with estado.banco.conexao() as c:
        assert "valores" not in c.execute("SELECT parametros FROM trabalhos WHERE id = %s", (tid,)).fetchone()["parametros"]
        assert c.execute("SELECT count(*) AS n FROM auditoria WHERE detalhe::text LIKE '%%Segredo%%'").fetchone()["n"] == 0


def test_xfa_antigo_nao_esconde_o_que_foi_preenchido(contas, executor):
    """Leitores com suporte a XFA mostrariam os dados antigos; a camada XFA sai quando o formulário é preenchido."""
    ana = contas["ana"]
    base = ana.get(f"/api/v1/versoes/{_com_campos(ana, executor, CAMPOS[:1])}/conteudo").content
    w = PdfWriter(clone_from=io.BytesIO(base))
    x = DecodedStreamObject()
    x.set_data(b"<xdp:xdp xmlns:xdp='http://ns.adobe.com/xdp/'/>")
    w._root_object["/AcroForm"][NameObject("/XFA")] = ArrayObject([TextStringObject("template"), w._add_object(x)])
    vid = ana.enviar("XFA.pdf", _gravar(w)).json()["versao_atual"]["id"]
    assert ana.get(f"/api/v1/versoes/{vid}/campos").json()["xfa"] is True
    _, dados = _saida(ana, _rodar(ana, executor, "preencher_formulario", vid, valores={"nome": "Maria"}))
    assert "/XFA" not in _ler(dados).trailer["/Root"]["/AcroForm"]


# ---------------------------------------------------------------- editar, desbloquear, exportar
def test_editar_campos_mantem_valores(contas, executor):
    ana = contas["ana"]
    vid, _ = _saida(ana, _rodar(ana, executor, "preencher_formulario", _com_campos(ana, executor), valores={"nome": "Maria", "estado": "MG"}))
    novo, _ = _saida(ana, _rodar(ana, executor, "editar_campos", vid, alteracoes=[
        {"campo": "nome", "novo_nome": "autor", "rotulo": "Autor", "obrigatorio": False}, {"campo": "obs", "excluir": True},
        {"campo": "estado", "somente_leitura": True}]))
    c = _campos(ana, novo)
    assert "nome" not in c and "obs" not in c
    assert c["autor"]["valor"] == "Maria" and c["autor"]["rotulo"] == "Autor" and not c["autor"]["obrigatorio"]
    assert c["estado"]["somente_leitura"] and c["estado"]["valor"] == "MG"
    t = _rodar(ana, executor, "preencher_formulario", novo, valores={"estado": "SP"})
    assert t["erro"]["codigo"] == "campo_somente_leitura"
    livre, _ = _saida(ana, _rodar(ana, executor, "desbloquear_formulario", novo))
    assert not _campos(ana, livre)["estado"]["somente_leitura"]


def test_editar_campo_inexistente_ou_para_nome_ja_usado_falha(contas, executor):
    ana = contas["ana"]
    vid = _com_campos(ana, executor)
    for alteracao, codigo in (({"campo": "nada", "excluir": True}, "campo_inexistente"), ({"campo": "nome", "novo_nome": "obs"}, "campo_repetido")):
        t = _rodar(ana, executor, "editar_campos", vid, alteracoes=[alteracao])
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == codigo, t
    r = ana.post("/api/v1/operacoes/editar_campos", json={"entradas": [vid], "parametros": {"alteracoes": [{"campo": "nome"}]}})
    assert r.status_code == 422


def test_exportar_campos_sem_formulas_de_planilha(contas, executor):
    ana = contas["ana"]
    vid, _ = _saida(ana, _rodar(ana, executor, "preencher_formulario", _com_campos(ana, executor), valores={"nome": "=HYPERLINK(1)", "pedidos": ["A", "C"]}))
    t = _rodar(ana, executor, "exportar_formulario", vid, formato="csv")
    assert t["estado"] == "concluido" and t["resultado"]["arquivo"]["nome"].endswith(".csv"), t
    texto = ana.get(f"/api/v1/trabalhos/{t['id']}/arquivo").content.decode("utf-8-sig")
    assert texto.splitlines()[0] == "Campo;Rótulo;Tipo;Página;Valor"
    assert "nome;Nome completo;texto;1;'=HYPERLINK(1)" in texto and "pedidos;pedidos;lista_multipla;2;A, C" in texto
    t = _rodar(ana, executor, "exportar_formulario", vid, formato="xlsx")
    with zipfile.ZipFile(io.BytesIO(ana.get(f"/api/v1/trabalhos/{t['id']}/arquivo").content)) as z:
        xml = "".join(z.read(n).decode() for n in z.namelist() if n.startswith("xl/") and n.endswith(".xml"))
    assert "HYPERLINK(1)" in xml and "<f>" not in xml


def test_pdf_sem_formulario(contas, executor):
    ana = contas["ana"]
    vid = ana.enviar("Simples.pdf", DUAS).json()["versao_atual"]["id"]
    assert _campos(ana, vid) == {}
    for op, params in (("preencher_formulario", {"valores": {"a": "b"}}), ("exportar_formulario", {}), ("editar_campos", {"alteracoes": [{"campo": "a", "excluir": True}]})):
        t = _rodar(ana, executor, op, vid, **params)
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == "sem_formulario", (op, t)


def test_campos_de_documento_alheio(contas, executor):
    vid = _com_campos(contas["ana"], executor, CAMPOS[:1])
    assert contas["bruno"].get(f"/api/v1/versoes/{vid}/campos").status_code == 404
