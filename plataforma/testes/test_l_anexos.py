"""Anexos e portfólio (PDF-29): listar, baixar, acrescentar, renomear, excluir, extrair, reunir e desfazer o portfólio."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject

from autospdf import sinteticos

P = sinteticos.Pagina
BASE = sinteticos.montar_pdf([P().texto(72, 760, "Petição inicial", 24)], "Petição")
OUTRO = sinteticos.montar_pdf([P().texto(72, 760, "Contrato social", 24)], "Contrato")
PROCURACAO = "Procuração nº 1.txt"
ARQUIVOS = {PROCURACAO: "conteúdo da procuração".encode(), "dados.csv": b"a;b\n1;2\n"}


def _ler(dados: bytes) -> PdfReader:
    return PdfReader(io.BytesIO(dados))


def _pedido(arquivos: dict[str, bytes]) -> list[dict]:
    return [{"nome": n, "conteudo": base64.b64encode(d).decode()} for n, d in arquivos.items()]


def _rodar(usuario, executor, op, entradas, **params):
    r, t = usuario.operar(op, entradas if isinstance(entradas, list) else [entradas], executor, **params)
    assert r.status_code == 202, r.text
    return t


def _saida(usuario, t) -> tuple[str, bytes]:
    assert t["estado"] == "concluido", t["erro"]
    vid = t["resultado"]["saidas"][0]["versao_id"]
    return vid, usuario.get(f"/api/v1/versoes/{vid}/conteudo").content


def _anexos(usuario, vid) -> list[dict]:
    r = usuario.get(f"/api/v1/versoes/{vid}/anexos")
    assert r.status_code == 200, r.text
    return r.json()["anexos"]


def _conteudos(usuario, vid) -> dict[str, bytes]:
    return {a["nome"]: usuario.get(f"/api/v1/versoes/{vid}/anexos/{a['numero']}").content for a in _anexos(usuario, vid)}


def _com_anexos(usuario, executor, arquivos=ARQUIVOS, dados=BASE) -> str:
    vid = usuario.enviar("Petição.pdf", dados).json()["versao_atual"]["id"]
    return _saida(usuario, _rodar(usuario, executor, "adicionar_anexos", vid, arquivos=_pedido(arquivos)))[0]


def _tudo(dados: bytes) -> bytes:
    """Todos os textos e fluxos do PDF, descomprimidos, para procurar restos."""
    leitor, partes = _ler(dados), []

    def andar(o):
        if isinstance(o, DictionaryObject):
            for v in o.values():
                andar(v)
            if hasattr(o, "get_data"):
                partes.append(o.get_data())
        elif isinstance(o, ArrayObject):
            for v in o:
                andar(v)
        elif isinstance(o, str):
            partes.append(o.encode("utf-8", "replace"))

    for geracao in leitor.xref.values():
        for n in geracao:
            andar(leitor.get_object(n))
    for n in leitor.xref_objStm:
        andar(leitor.get_object(n))
    return b"\n".join(partes)


# ---------------------------------------------------------------- listar, baixar e acrescentar
def test_acrescentar_listar_e_baixar(contas, executor):
    ana = contas["ana"]
    vid = _com_anexos(ana, executor)
    lista = {a["nome"]: a for a in _anexos(ana, vid)}
    assert set(lista) == set(ARQUIVOS) and lista["dados.csv"]["tamanho"] == 8
    assert sorted(a["numero"] for a in lista.values()) == [1, 2]
    assert _conteudos(ana, vid) == ARQUIVOS
    r = ana.get(f"/api/v1/versoes/{vid}/anexos/{lista[PROCURACAO]['numero']}")
    assert r.headers["content-type"] == "application/octet-stream" and r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff" and "sandbox" in r.headers["content-security-policy"]
    assert "Petição inicial" in _ler(ana.get(f"/api/v1/versoes/{vid}/conteudo").content).pages[0].extract_text()


def test_documento_sem_anexos(contas, executor):
    ana = contas["ana"]
    vid = ana.enviar("Simples.pdf", BASE).json()["versao_atual"]["id"]
    assert ana.get(f"/api/v1/versoes/{vid}/anexos").json() == {"versao_id": vid, "anexos": [], "portfolio": False}
    for op, params in (("extrair_anexos", {}), ("excluir_anexos", {"anexos": [1]}), ("renomear_anexo", {"anexo": 1, "novo_nome": "x.txt"})):
        t = _rodar(ana, executor, op, vid, **params)
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == "sem_anexos", (op, t)


def test_anexos_de_documento_alheio_ou_inexistentes(contas, executor):
    vid = _com_anexos(contas["ana"], executor)
    for rota in (f"/api/v1/versoes/{vid}/anexos", f"/api/v1/versoes/{vid}/anexos/1"):
        assert contas["bruno"].get(rota).status_code == 404
    assert contas["ana"].get(f"/api/v1/versoes/{vid}/anexos/3").status_code == 404
    assert contas["ana"].get(f"/api/v1/versoes/{vid}/anexos/0").status_code == 404


def test_nome_ja_usado_nao_substitui_o_anexo(contas, executor):
    """O núcleo troca em silêncio o anexo que tiver o mesmo nome."""
    ana = contas["ana"]
    t = _rodar(ana, executor, "adicionar_anexos", _com_anexos(ana, executor), arquivos=_pedido({"Dados.csv": b"outro"}))
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "anexo_repetido", t


def test_acrescentar_preserva_anexos_guardados_em_arvore(contas, executor):
    """Arquivos com muitos anexos guardam os nomes em galhos (/Kids)."""
    ana = contas["ana"]
    w = PdfWriter(clone_from=io.BytesIO(BASE))
    for n in ("a.txt", "b.txt"):
        w.add_attachment(n, n.encode())
    arvore = w._root_object["/Names"]["/EmbeddedFiles"].get_object()
    nomes = arvore.pop("/Names")
    galhos = [w._add_object(DictionaryObject({NameObject("/Names"): ArrayObject(nomes[i:i + 2]),
                                              NameObject("/Limits"): ArrayObject([TextStringObject(nomes[i])] * 2)})) for i in (0, 2)]
    arvore[NameObject("/Kids")] = ArrayObject(galhos)
    b = io.BytesIO()
    w.write(b)
    vid = _com_anexos(ana, executor, {"c.txt": b"c"}, b.getvalue())
    assert _conteudos(ana, vid) == {"a.txt": b"a.txt", "b.txt": b"b.txt", "c.txt": b"c"}
    raiz = _ler(ana.get(f"/api/v1/versoes/{vid}/conteudo").content).trailer["/Root"]["/Names"]["/EmbeddedFiles"]
    assert ("/Kids" in raiz) != ("/Names" in raiz)  # com os dois no mesmo nó, há leitores que mostram só uma parte


@pytest.mark.parametrize("arquivos", [
    [], [{"nome": "a.txt"}], [{"nome": "a.txt", "conteudo": "não é base64"}], [{"nome": "", "conteudo": "YQ=="}],
    [{"nome": "../a.txt", "conteudo": "YQ=="}], [{"nome": "a\n.txt", "conteudo": "YQ=="}], [{"nome": "vírus.exe", "conteudo": "YQ=="}],
    [{"nome": "planilha.pdf.JS", "conteudo": "YQ=="}], [{"nome": "a.txt", "conteudo": ""}],
    [{"nome": "a.txt", "conteudo": "YQ=="}, {"nome": "A.TXT", "conteudo": "YQ=="}], [{"nome": "a.txt", "conteudo": "YQ==", "caminho": "/etc"}],
    [{"nome": f"{i}.txt", "conteudo": "YQ=="} for i in range(21)],
    [{"nome": "grande.bin", "conteudo": base64.b64encode(b"x" * (15 * 1024 * 1024 + 1)).decode()}]],
    ids=["vazio", "sem_conteudo", "base64", "sem_nome", "caminho", "controle", "exe", "js", "vazio2", "repetido", "chave", "muitos", "grande"])
def test_pedidos_invalidos(contas, arquivos):
    ana = contas["ana"]
    vid = ana.enviar("Simples.pdf", BASE).json()["versao_atual"]["id"]
    r = ana.post("/api/v1/operacoes/adicionar_anexos", json={"entradas": [vid], "parametros": {"arquivos": arquivos}})
    assert r.status_code == 422, r.text[:300]


def test_conteudo_cifrado_na_fila_e_apagado_depois(contas, executor, estado):
    ana = contas["ana"]
    vid = ana.enviar("Simples.pdf", BASE).json()["versao_atual"]["id"]
    pedido = _pedido({"Laudo sigiloso.txt": b"segredo"})
    r = ana.post("/api/v1/operacoes/adicionar_anexos", json={"entradas": [vid], "parametros": {"arquivos": pedido}})
    assert r.status_code == 202 and "Laudo" not in r.text and pedido[0]["conteudo"] not in r.text
    with estado.banco.conexao() as c:
        bruto = json.dumps(c.execute("SELECT parametros FROM trabalhos WHERE id = %s", (r.json()["id"],)).fetchone()["parametros"], ensure_ascii=False)
    assert "arquivos" in bruto and "Laudo" not in bruto and pedido[0]["conteudo"] not in bruto
    executor.executar_pendentes()
    with estado.banco.conexao() as c:
        assert "arquivos" not in c.execute("SELECT parametros FROM trabalhos WHERE id = %s", (r.json()["id"],)).fetchone()["parametros"]
        assert c.execute("SELECT count(*) AS n FROM auditoria WHERE detalhe::text LIKE '%%Laudo%%'").fetchone()["n"] == 0


# ---------------------------------------------------------------- renomear, excluir e extrair
def test_renomear_nao_deixa_o_nome_antigo_no_pdf(contas, executor):
    """O núcleo mantém o nome antigo na descrição do anexo."""
    ana = contas["ana"]
    vid = _com_anexos(ana, executor)
    n = next(a["numero"] for a in _anexos(ana, vid) if a["nome"] == PROCURACAO)
    novo, dados = _saida(ana, _rodar(ana, executor, "renomear_anexo", vid, anexo=n, novo_nome="Instrumento.txt"))
    assert _conteudos(ana, novo) == {"Instrumento.txt": ARQUIVOS[PROCURACAO], "dados.csv": ARQUIVOS["dados.csv"]}
    assert "Procuração".encode() not in _tudo(dados) and b"Embedded attachment" not in _tudo(dados)


def test_renomear_para_nome_usado_ou_numero_inexistente(contas, executor):
    ana = contas["ana"]
    vid = _com_anexos(ana, executor)
    n = next(a["numero"] for a in _anexos(ana, vid) if a["nome"] == PROCURACAO)
    for params, codigo in (({"anexo": n, "novo_nome": "DADOS.csv"}, "anexo_repetido"), ({"anexo": 9, "novo_nome": "x.txt"}, "anexo_inexistente")):
        t = _rodar(ana, executor, "renomear_anexo", vid, **params)
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == codigo, t
    r = ana.post("/api/v1/operacoes/renomear_anexo", json={"entradas": [vid], "parametros": {"anexo": n, "novo_nome": "a/b.txt"}})
    assert r.status_code == 422


def test_excluir_remove_o_conteudo_do_arquivo(contas, executor):
    ana = contas["ana"]
    vid = _com_anexos(ana, executor, {**ARQUIVOS, "foto.txt": b"foto"})
    ns = [a["numero"] for a in _anexos(ana, vid) if a["nome"] in (PROCURACAO, "foto.txt")]
    novo, dados = _saida(ana, _rodar(ana, executor, "excluir_anexos", vid, anexos=ns))
    assert _conteudos(ana, novo) == {"dados.csv": ARQUIVOS["dados.csv"]}
    assert ARQUIVOS[PROCURACAO] not in _tudo(dados) and "Procuração".encode() not in _tudo(dados)
    assert _conteudos(ana, vid)[PROCURACAO] == ARQUIVOS[PROCURACAO]  # a versão anterior continua completa


def test_extrair_todos(contas, executor):
    ana = contas["ana"]
    t = _rodar(ana, executor, "extrair_anexos", _com_anexos(ana, executor))
    assert t["estado"] == "concluido" and t["resultado"]["arquivo"]["tipo"] == "application/zip", t
    with zipfile.ZipFile(io.BytesIO(ana.get(f"/api/v1/trabalhos/{t['id']}/arquivo").content)) as z:
        assert {n: z.read(n) for n in z.namelist()} == ARQUIVOS


# ---------------------------------------------------------------- portfólio
def test_criar_portfolio_guarda_os_originais_intactos(contas, executor):
    ana = contas["ana"]
    entradas = [("Petição inicial.pdf", BASE), ("Contrato.pdf", OUTRO), ("Contrato.pdf", sinteticos.peticao_assinada())]
    ids = [ana.enviar(n, d).json()["versao_atual"]["id"] for n, d in entradas]
    t = _rodar(ana, executor, "criar_portfolio", ids, titulo="Autos 123 – Ação")
    vid, dados = _saida(ana, t)
    info = ana.get(f"/api/v1/versoes/{vid}/anexos").json()
    assert info["portfolio"] is True and len(info["anexos"]) == 3
    assert {hashlib.sha256(d).hexdigest() for d in _conteudos(ana, vid).values()} == {hashlib.sha256(d).hexdigest() for _, d in entradas}
    capa = " ".join(_ler(dados).pages[0].extract_text().split())
    assert "Autos 123 – Ação" in capa and "3 documentos" in capa and "Petição inicial.pdf" in capa and "This document" not in capa
    esquema = _ler(dados).trailer["/Root"]["/Collection"]["/Schema"]
    assert {str(v["/N"]) for k, v in esquema.items() if k != "/Type"} == {"Nome", "Descrição", "Tamanho", "Modificado em"}
    assert b"Portfolio item" not in _tudo(dados)


def test_portfolio_com_documento_alheio(contas, executor):
    a = contas["ana"].enviar("A.pdf", BASE).json()["versao_atual"]["id"]
    b = contas["bruno"].enviar("B.pdf", OUTRO).json()["versao_atual"]["id"]
    r = contas["ana"].post("/api/v1/operacoes/criar_portfolio", json={"entradas": [a, b], "parametros": {}})
    assert r.status_code == 404 and r.json()["erro"]["codigo"] != "operacao_desconhecida"


def test_desfazer_portfolio(contas, executor):
    ana = contas["ana"]
    ids = [ana.enviar(n, d).json()["versao_atual"]["id"] for n, d in (("X1.pdf", BASE), ("X2.pdf", OUTRO))]
    vid, _ = _saida(ana, _rodar(ana, executor, "criar_portfolio", ids))
    novo, _ = _saida(ana, _rodar(ana, executor, "achatar_portfolio", vid))
    info = ana.get(f"/api/v1/versoes/{novo}/anexos").json()
    assert info["portfolio"] is False and {a["nome"] for a in info["anexos"]} == {"X1.pdf", "X2.pdf"}
    t = _rodar(ana, executor, "achatar_portfolio", ids[0])
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "nao_e_portfolio", t
