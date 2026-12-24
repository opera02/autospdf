"""A pasta criada na tela existe de verdade, mesmo vazia (ADR 87). Antes, sumia ao recarregar e o editor de automações não tinha o que oferecer."""

from __future__ import annotations

import uuid

import pytest

from autospdf import riscos, sinteticos

P = sinteticos.Pagina
PASSOS = [{"operacao": "numerar_paginas", "parametros": {}}]


def _doc(u, nome="Peça.pdf", pasta="/", dados=None):
    dados = dados or sinteticos.montar_pdf([P().texto(72, 760, nome, 20)], nome)
    r = u.c.post("/api/v1/arquivos", files={"arquivo": (nome, dados, "application/pdf")}, data={"pasta": pasta},
                 headers={"X-CSRF-Token": u.c.cookies["autospdf_csrf"]})
    assert r.status_code == 201, r.text
    return r.json()


def _pastas(u) -> dict[str, int]:
    return {x["pasta"]: x["arquivos"] for x in u.get("/api/v1/arquivos/resumo").json()["pastas"]}


@pytest.fixture()
def raiz(contas):
    """As contas são da sessão de testes inteira: cada teste usa a própria pasta e não deixa automação para os outros."""
    ana = contas["ana"]
    antes = {a["id"] for a in ana.get("/api/v1/automacoes").json()["automacoes"]}
    yield f"/Pastas {uuid.uuid4().hex[:8]}"
    for a in ana.get("/api/v1/automacoes").json()["automacoes"]:
        if a["id"] not in antes:
            ana.c.delete(f"/api/v1/automacoes/{a['id']}", headers={"X-CSRF-Token": ana.c.cookies["autospdf_csrf"]})


def test_pasta_criada_vazia_continua_na_lista(contas, raiz):
    ana, bruno = contas["ana"], contas["bruno"]
    r = ana.post("/api/v1/pastas", json={"caminho": f"{raiz}/Entrada/"})
    assert r.status_code == 201 and r.json() == {"pasta": f"{raiz}/Entrada"}, r.text
    assert _pastas(ana)[f"{raiz}/Entrada"] == 0
    assert ana.post("/api/v1/pastas", json={"caminho": f"{raiz}/Entrada"}).status_code == 201   # repetir não é erro
    assert f"{raiz}/Entrada" not in _pastas(bruno)


@pytest.mark.parametrize("caminho", ["/", "", "  ", "/..", "x" * 3000])
def test_caminho_que_nao_e_pasta_e_recusado(contas, caminho):
    assert contas["ana"].post("/api/v1/pastas", json={"caminho": caminho}).status_code == 422


def test_pasta_que_ficou_sem_arquivos_nao_some(contas, raiz):
    ana = contas["ana"]
    d, outro = _doc(ana, pasta=f"{raiz}/A"), _doc(ana, pasta=raiz)
    assert ana.patch(f"/api/v1/arquivos/{d['id']}", json={"pasta": f"{raiz}/B"}).status_code == 200
    assert ana.c.delete(f"/api/v1/arquivos/{outro['id']}?confirmar=true", headers={"X-CSRF-Token": ana.c.cookies["autospdf_csrf"]}).status_code == 200
    p = _pastas(ana)
    assert (p[f"{raiz}/A"], p[f"{raiz}/B"], p[raiz]) == (0, 1, 0)


def test_pasta_da_automacao_passa_a_existir(contas, raiz):
    ana = contas["ana"]
    a = ana.post("/api/v1/automacoes", json={"nome": "Nova", "pasta_monitorada": f"{raiz}/Um", "passos": PASSOS}).json()
    assert ana.patch(f"/api/v1/automacoes/{a['id']}", json={"pasta_monitorada": f"{raiz}/Dois"}).status_code == 200
    p = _pastas(ana)
    assert p[f"{raiz}/Um"] == p[f"{raiz}/Dois"] == 0


def test_excluir_so_pasta_vazia_e_livre(contas, raiz):
    ana, bruno = contas["ana"], contas["bruno"]
    for x in ("Vazia", "Mãe/Filha", "Monitorada"):
        ana.post("/api/v1/pastas", json={"caminho": f"{raiz}/{x}"})
    _doc(ana, pasta=f"{raiz}/Com arquivo")
    a = ana.post("/api/v1/automacoes", json={"nome": "Nova", "pasta_monitorada": f"{raiz}/Monitorada", "passos": PASSOS}).json()

    def excluir(u, x):
        r = u.post("/api/v1/pastas/excluir", json={"caminho": f"{raiz}/{x}"})
        return r.status_code, r.json().get("erro", {}).get("codigo")

    assert excluir(ana, "Com arquivo") == (409, "pasta_com_arquivos")
    assert excluir(ana, "Mãe") == (409, "pasta_com_subpastas")
    assert excluir(ana, "Monitorada") == (409, "pasta_monitorada")
    assert excluir(bruno, "Vazia") == (404, "nao_encontrado")
    assert excluir(ana, "Vazia") == (200, None) and f"{raiz}/Vazia" not in _pastas(ana)
    ana.c.delete(f"/api/v1/automacoes/{a['id']}", headers={"X-CSRF-Token": ana.c.cookies["autospdf_csrf"]})
    assert excluir(ana, "Monitorada") == (200, None)


def test_curinga_no_nome_nao_confunde_subpastas(contas, raiz):
    ana = contas["ana"]
    ana.post("/api/v1/pastas", json={"caminho": f"{raiz}/A_"})
    ana.post("/api/v1/pastas", json={"caminho": f"{raiz}/AB/x"})
    assert ana.post("/api/v1/pastas/excluir", json={"caminho": f"{raiz}/A_"}).status_code == 200


def test_o_nome_da_pasta_nao_vai_para_a_auditoria(contas, estado, raiz):
    ana = contas["ana"]
    ana.post("/api/v1/pastas", json={"caminho": f"{raiz}/Sigilosa"})
    ana.post("/api/v1/pastas/excluir", json={"caminho": f"{raiz}/Sigilosa"})
    with estado.banco.conexao() as c:
        rs = c.execute("SELECT acao, objeto_id, detalhe::text AS t FROM auditoria WHERE acao LIKE 'pasta.%%' ORDER BY id DESC LIMIT 2", ()).fetchall()
    assert [r["acao"] for r in rs] == ["pasta.excluir", "pasta.criar"]
    assert not any("Sigilosa" in f"{r['objeto_id']}{r['t']}" for r in rs)


def test_o_disparo_recusado_diz_o_motivo_no_historico(contas, raiz):
    ana = contas["ana"]
    ana.post("/api/v1/automacoes", json={"nome": "Entrada", "pasta_monitorada": raiz, "passos": PASSOS})
    d = _doc(ana, "Assinada.pdf", raiz, sinteticos.peticao_assinada())
    assert d["automacao"]["estado"] == "nao_executada" and "assinatura digital" in d["automacao"]["motivo"]
    r = next(x for x in ana.get("/api/v1/auditoria?limite=20").json()["registros"] if x["acao"] == "automacao.disparar")
    assert r["resultado"] == "negado" and r["detalhe"]["motivo"] == "pdf_assinado"


# ---------------------------------------------------------------------------- renomear
def _renomear(u, caminho, nome):
    r = u.post("/api/v1/pastas/renomear", json={"caminho": caminho, "nome": nome})
    return r.status_code, r.json().get("pasta") or r.json()["erro"]["codigo"]


def test_renomear_leva_junto_arquivos_e_subpastas(contas, raiz):
    ana = contas["ana"]
    a, b = _doc(ana, pasta=f"{raiz}/Cliente"), _doc(ana, pasta=f"{raiz}/Cliente/Contratos")
    ana.post("/api/v1/pastas", json={"caminho": f"{raiz}/Cliente/Vazia"})
    parecida = _doc(ana, pasta=f"{raiz}/Cliente 2")   # o mesmo começo de nome, mas é outra pasta
    assert _renomear(ana, f"{raiz}/Cliente", "Cliente antigo") == (200, f"{raiz}/Cliente antigo")
    assert {k[len(raiz):]: n for k, n in _pastas(ana).items() if k.startswith(raiz)} == {
        "/Cliente antigo": 1, "/Cliente antigo/Contratos": 1, "/Cliente antigo/Vazia": 0, "/Cliente 2": 1}
    assert [ana.get(f"/api/v1/arquivos/{d['id']}").json()["pasta"][len(raiz):] for d in (a, b, parecida)] == [
        "/Cliente antigo", "/Cliente antigo/Contratos", "/Cliente 2"]
    assert len(ana.get(f"/api/v1/arquivos/{a['id']}").json()["versoes"]) == 1   # o conteúdo não muda


def test_renomear_pasta_que_so_existe_pelas_de_dentro(contas, raiz):
    ana = contas["ana"]
    _doc(ana, pasta=f"{raiz}/Mãe/Filha")
    assert _renomear(ana, f"{raiz}/Mãe", "Nova mãe") == (200, f"{raiz}/Nova mãe")
    assert _pastas(ana)[f"{raiz}/Nova mãe/Filha"] == 1


def test_a_automacao_continua_na_pasta_renomeada(contas, raiz):
    """É a mesma pasta com outro nome: o monitoramento e o aceite de PDF assinado continuam."""
    ana = contas["ana"]
    aceite = riscos.RISCOS["pasta_pdf_assinado"].aceite
    a = ana.post("/api/v1/automacoes", json={"nome": "Entrada", "pasta_monitorada": f"{raiz}/Mãe/Entrada", "passos": PASSOS,
                                             "processar_assinados": True, "aceite_riscos": aceite}).json()
    assert _renomear(ana, f"{raiz}/Mãe", "Protocolo")[0] == 200
    depois = ana.get(f"/api/v1/automacoes/{a['id']}").json()
    assert (depois["pasta_monitorada"], depois["processar_assinados"]) == (f"{raiz}/Protocolo/Entrada", True)
    assert _doc(ana, pasta=f"{raiz}/Protocolo/Entrada")["automacao"]["estado"] == "enfileirada"


def test_envio_que_ainda_nao_terminou_vai_para_o_nome_novo(contas, estado, raiz):
    ana = contas["ana"]
    ana.post("/api/v1/pastas", json={"caminho": f"{raiz}/Entrada"})
    r = ana.post("/api/v1/envios-celular", json={"pasta": f"{raiz}/Entrada"})
    assert r.status_code == 201, r.text
    assert _renomear(ana, f"{raiz}/Entrada", "Recebidos")[0] == 200
    with estado.banco.conexao() as c:
        assert c.execute("SELECT pasta FROM envios_celular WHERE id = %s", (r.json()["id"],)).fetchone()["pasta"] == f"{raiz}/Recebidos"


def test_renomear_recusa_o_que_nao_da(contas, raiz):
    ana, bruno = contas["ana"], contas["bruno"]
    for x in ("Um", "Dois", "Três/Dentro"):
        ana.post("/api/v1/pastas", json={"caminho": f"{raiz}/{x}"})
    assert _renomear(ana, f"{raiz}/Um", "Dois") == (409, "pasta_ja_existe")
    assert _renomear(ana, f"{raiz}/Um", "Três") == (409, "pasta_ja_existe")   # existe só pela de dentro
    for ruim in ("a/b", "a\\b", "..", " . "):
        assert _renomear(ana, f"{raiz}/Um", ruim) == (422, "pasta_invalida"), ruim
    assert _renomear(ana, "/", "Raiz") == (422, "pasta_invalida")
    assert _renomear(ana, f"{raiz}/Não existe", "X") == (404, "nao_encontrado")
    assert _renomear(bruno, f"{raiz}/Um", "Do Bruno") == (404, "nao_encontrado")
    assert _renomear(ana, f"{raiz}/Um", "Um") == (200, f"{raiz}/Um")
    assert _renomear(ana, f"{raiz}/Um", "um") == (200, f"{raiz}/um")   # só a caixa das letras


def test_renomear_nao_corta_caminho_comprido(contas, raiz):
    ana = contas["ana"]
    fundo = "/".join([raiz, "A", *("n" * 90 for _ in range(5))])[:495]
    ana.post("/api/v1/pastas", json={"caminho": fundo})
    assert _renomear(ana, f"{raiz}/A", "B" * 60) == (422, "caminho_longo")
    assert fundo in _pastas(ana)
    no_limite = raiz + ("/" + "m" * 99) * 4 + "/x"
    ana.post("/api/v1/pastas", json={"caminho": no_limite})
    assert _renomear(ana, no_limite, "C" * 100) == (422, "caminho_longo")   # o próprio nome não cabe
    assert no_limite in _pastas(ana)
