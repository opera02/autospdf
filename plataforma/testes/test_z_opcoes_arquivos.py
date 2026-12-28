"""O que se faz com vários arquivos de Meus arquivos de uma vez: baixar num ZIP, ordenar, duplicar, mover, excluir e compartilhar."""

from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from autospdf.config import Config
from tela_simulada import executar
from test_n_listagem import _conta, _percorrer, _semear

ZIP = "/api/v1/versoes-zip"


# ------------------------------------------------------------------ apoio
def _enviar(u, nome: str, dados: bytes) -> dict:
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def _versao(u, nome: str, dados: bytes) -> str:
    return _enviar(u, nome, dados)["versao_atual"]["id"]


def _zip(u, versoes: list[str], conferir: bool = False):
    return u.get(ZIP, params={"versao": versoes, **({"conferir": "true"} if conferir else {})})


def _registros(estado, acao: str, objeto_id: str | None = None) -> int:
    return estado.banco.um("SELECT count(*) AS n FROM auditoria WHERE acao = %s AND resultado = 'sucesso' AND (%s::text IS NULL OR objeto_id = %s)",
                           (acao, objeto_id, objeto_id))["n"]


def _compartilhar(dono, documento_id: str, com, papel: str = "leitor") -> str:
    r = dono.post(f"/api/v1/arquivos/{documento_id}/compartilhamentos",
                  json={"tipo": "usuario", "alvo_id": com.id, "papel": papel, "confirmar_sem_verificacao": True})
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ------------------------------------------------------------------ baixar vários num ZIP
def test_zip_leva_os_escolhidos_inteiros_com_nomes_sem_repetir(contas, pdfs, estado, monkeypatch):
    ana = contas["ana"]
    conteudos = [pdfs["peticao.pdf"], pdfs["anexo.pdf"], pdfs["peticao.pdf"]]
    versoes = [_versao(ana, nome, dados) for nome, dados in zip(("Contrato.pdf", "Contrato.pdf", "contrato.pdf"), conteudos)]
    antes = _registros(estado, "versao.baixar_zip")

    r = _zip(ana, versoes, conferir=True)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "tamanho": sum(map(len, conteudos))}
    assert _registros(estado, "versao.baixar_zip") == antes, "perguntar não é baixar"

    monkeypatch.setattr(estado.arm, "carregar", lambda *_a, **_k: pytest.fail("um arquivo inteiro foi para a memória"))
    r = _zip(ana, versoes)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip" and r.headers["cache-control"] == "no-store"
    assert 'filename="Arquivos.zip"' in r.headers["content-disposition"] and "sandbox" in r.headers["content-security-policy"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.testzip() is None
        assert z.namelist() == ["Contrato.pdf", "Contrato (2).pdf", "contrato (3).pdf"]
        assert [z.read(i) for i in z.infolist()] == conteudos
        assert {i.compress_type for i in z.infolist()} == {zipfile.ZIP_STORED}
    assert _registros(estado, "versao.baixar_zip") == antes + 3
    assert all(_registros(estado, "versao.baixar_zip", v) == 1 for v in versoes)


def test_um_arquivo_so_sai_como_pdf_sem_zip(contas, pdfs, estado):
    ana = contas["ana"]
    vid = _versao(ana, "Sozinho.pdf", pdfs["peticao.pdf"])
    r = _zip(ana, [vid, vid])
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content == pdfs["peticao.pdf"]
    assert "Sozinho.pdf" in r.headers["content-disposition"]
    assert _registros(estado, "versao.baixar", vid) == 1


def test_um_que_a_conta_nao_le_recusa_o_zip_inteiro(contas, pdfs, estado):
    ana, bruno = contas["ana"], contas["bruno"]
    meu = _versao(ana, "Meu.pdf", pdfs["peticao.pdf"])
    dele = _enviar(bruno, "Dele.pdf", pdfs["anexo.pdf"])
    alheio = dele["versao_atual"]["id"]
    antes = _registros(estado, "versao.baixar_zip")
    for conferir in (True, False):
        for versoes in ([meu, alheio], [alheio, meu], [meu, "nao-e-um-id"]):
            r = _zip(ana, versoes, conferir)
            assert r.status_code == 404, r.text
    assert _registros(estado, "versao.baixar_zip") == antes, "nada saiu"

    compartilhado = _compartilhar(bruno, dele["id"], ana)
    assert _zip(ana, [meu, alheio]).status_code == 200
    assert bruno.delete(f"/api/v1/compartilhamentos/{compartilhado}").status_code == 200
    assert _zip(ana, [meu, alheio], conferir=True).status_code == 404, "o compartilhamento revogado vale na hora"
    assert _zip(ana, [meu, alheio]).status_code == 404


def test_zip_tem_limite_de_quantidade_e_de_tamanho(contas, pdfs, monkeypatch):
    ana = contas["ana"]
    a, b = _versao(ana, "A.pdf", pdfs["peticao.pdf"]), _versao(ana, "B.pdf", pdfs["anexo.pdf"])
    r = _zip(ana, [f"00000000-0000-0000-0000-{i:012d}" for i in range(51)])
    assert r.status_code == 422 and "50" in r.json()["erro"]["mensagem"], r.text
    assert ana.get(ZIP).status_code == 422
    assert _zip(ana, [a, b] + [a] * 60, conferir=True).status_code == 200, "o mesmo arquivo repetido conta uma vez"

    monkeypatch.setattr(Config, "max_resultado_bytes", property(lambda _: len(pdfs["peticao.pdf"])))
    for conferir in (True, False):
        r = _zip(ana, [a, b], conferir)
        assert r.status_code == 413 and r.json()["erro"]["codigo"] == "zip_grande", r.text
        assert "partes menores" in r.json()["erro"]["mensagem"]


class _Falso:
    """Um conteúdo do armazenamento de mentira: três blocos, e anota quando foi aberto e fechado."""

    def __init__(self, nome: str, historia: list[str]) -> None:
        self.nome, self.historia, self.tamanho = nome, historia, 3 * 256 * 1024

    def __enter__(self):
        self.historia.append("abre " + self.nome)
        return self

    def __exit__(self, *_):
        self.historia.append("fecha " + self.nome)

    def blocos(self):
        for _ in range(3):
            yield bytes(256 * 1024)


def test_o_zip_sai_aos_pedacos_e_abre_um_arquivo_de_cada_vez():
    from autospdf import pacote

    historia: list[str] = []
    itens = [(n, None, lambda n=n: _Falso(n, historia)) for n in ("a.pdf", "b.pdf")]
    fluxo = pacote.blocos_de_zip(itens)
    primeiro = next(fluxo)
    assert historia == ["abre a.pdf"] and len(primeiro) < 300 * 1024
    resto = list(fluxo)
    assert historia == ["abre a.pdf", "fecha a.pdf", "abre b.pdf", "fecha b.pdf"]
    assert max(map(len, resto)) < 300 * 1024
    with zipfile.ZipFile(io.BytesIO(primeiro + b"".join(resto))) as z:
        assert z.testzip() is None and [i.file_size for i in z.infolist()] == [3 * 256 * 1024] * 2


def test_a_hora_no_zip_e_a_de_brasilia():
    """O ZIP não guarda o fuso: quem extrai lê a hora como a do próprio computador."""
    from autospdf import pacote

    quando = datetime(2026, 12, 27, 1, 30, tzinfo=timezone.utc)
    dados = b"".join(pacote.blocos_de_zip([("a.pdf", quando, lambda: _Falso("a.pdf", []))]))
    with zipfile.ZipFile(io.BytesIO(dados)) as z:
        assert z.infolist()[0].date_time == (2026, 12, 26, 22, 30, 0)


def test_nomes_no_zip_nao_se_repetem_nem_atrapalham_quem_extrai():
    from autospdf import pacote

    nomes = pacote.nomes_sem_repetir(["CON.pdf", "a.pdf", "A.pdf", "a (2).pdf", "nul.txt.pdf", "x" * 196 + ".pdf", "x" * 196 + ".pdf"])
    assert nomes[:5] == ["_CON.pdf", "a.pdf", "A (2).pdf", "a (2) (2).pdf", "_nul.txt.pdf"]
    assert nomes[5] == "x" * 196 + ".pdf" and nomes[6] == "x" * 192 + " (2).pdf"
    assert len({n.casefold() for n in nomes}) == len(nomes)


# ------------------------------------------------------------------ ordenar a lista
LISTAR = "/api/v1/arquivos/listar"
NOMES = ["Doc. 10.pdf", "Doc. 2.pdf", "doc. 2.pdf", "Doc. 1.pdf", "Árvore.pdf", "abelha.pdf", "Zebra.pdf", "Doc. 2.pdf",
         "Processo 0001234-56.2023.pdf", "Processo 0000999-11.2024.pdf"]


def _natural(nome: str) -> str:
    """A mesma ideia de ordem do servidor, escrita de outro jeito: sem acento nem maiúscula, e número vale pelo valor."""
    simples = "".join(x for x in unicodedata.normalize("NFD", nome) if not unicodedata.combining(x)).lower()
    return re.sub(r"\d+", lambda m: str(int(m.group())).rjust(15, "0"), simples)


@pytest.fixture(scope="module")
def ordenados(app, admin, pdfs, estado):
    """Uma conta só para as ordens: três conteúdos de tamanhos diferentes e, para cada um, nomes e datas iguais (empates)."""
    ivo = _conta(app, admin, "Ivo Ordem", "ivo-ordem@teste.local")
    for i, nome in enumerate(("peticao.pdf", "anexo.pdf", "anexo-tarja-falsa.pdf")):
        modelo = _enviar(ivo, f"Modelo {i}.pdf", pdfs[nome])
        _semear(estado, modelo, [(n, "/") for n in NOMES])
    return ivo


def _em_ordem(u, ordem: str, limite: int) -> list[dict]:
    def pagina(cursor):
        r = u.post(LISTAR, json={"ordem": ordem, "limite": limite, "cursor": cursor})
        assert r.status_code == 200, r.text
        return r.json()

    return _percorrer(pagina)


@pytest.mark.parametrize("limite", [1, 3, 500])
def test_cada_ordem_pagina_sem_repetir_nem_pular(ordenados, limite):
    recentes = _em_ordem(ordenados, "recentes", 500)
    ids = [a["id"] for a in recentes]
    assert len(ids) == len(set(ids)) == 3 * (len(NOMES) + 1)
    antigos = [a["id"] for a in _em_ordem(ordenados, "antigos", limite)]
    assert antigos == ids[::-1]
    nome = _em_ordem(ordenados, "nome", limite)
    assert sorted(a["id"] for a in nome) == sorted(ids)
    assert [_natural(a["nome"]) for a in nome] == sorted(_natural(a["nome"]) for a in nome)
    assert [a["id"] for a in _em_ordem(ordenados, "nome_desc", limite)] == [a["id"] for a in nome][::-1]
    tamanho = _em_ordem(ordenados, "tamanho", limite)
    assert sorted(a["id"] for a in tamanho) == sorted(ids)
    tamanhos = [a["versao_atual"]["tamanho"] for a in tamanho]
    assert tamanhos == sorted(tamanhos, reverse=True) and len(set(tamanhos)) == 3


def test_a_ordem_por_nome_poe_doc_2_antes_de_doc_10(ordenados):
    nomes = [a["nome"] for a in _em_ordem(ordenados, "nome", 500)]
    vistos = list(dict.fromkeys(n.lower() for n in nomes))
    assert vistos[:4] == ["abelha.pdf", "árvore.pdf", "doc. 1.pdf", "doc. 2.pdf"]
    assert vistos.index("doc. 2.pdf") < vistos.index("doc. 10.pdf") < vistos.index("modelo 0.pdf") < vistos.index("zebra.pdf")
    assert vistos.index("processo 0000999-11.2024.pdf") < vistos.index("processo 0001234-56.2023.pdf")


def test_a_chave_da_ordem_por_nome_fica_gravada_e_e_a_mesma_do_cursor(app, admin, pdfs, estado):
    """Refazer duas expressões regulares por arquivo a cada página levava segundos num acervo de dez mil."""
    from autospdf import servicos

    esquisitos = ["Ação nº 7.pdf", "ac\u0327a\u0303o 07.PDF", "Straße.pdf", "İstanbul 3.pdf", "Ω 0003.pdf", "１２.pdf", "000.pdf", "9" * 40 + ".pdf",
                  "a'b\\1 \\0.pdf", "%s %(x)s.pdf", "  2  .pdf", "😀 10.pdf"]
    modelo = _enviar(_conta(app, admin, "Ze Chave", "ze-chave@teste.local"), "modelo.pdf", pdfs["peticao.pdf"])
    _semear(estado, modelo, [(n, "/") for n in esquisitos])
    assert "regexp" not in servicos.ORDENS["nome"][0] + servicos.ORDENS["nome_desc"][0]
    diferentes = estado.banco.um(f"SELECT array_agg(d.nome) AS x FROM documentos d WHERE {servicos.ORDENS['nome'][0]} IS DISTINCT FROM {servicos._chave_do_nome('d.nome')}",
                                 {"acentos": servicos._ACENTOS})["x"]
    assert diferentes is None
    estado.banco.executar("UPDATE documentos SET nome = 'Zé 2.pdf' WHERE id = %s", (modelo["id"],))   # renomear refaz a chave
    assert estado.banco.um("SELECT nome_ordem AS x FROM documentos WHERE id = %s", (modelo["id"],))["x"] == "ze 000000000000002.pdf"


def test_excluir_o_ultimo_da_pagina_nao_desloca_a_seguinte(app, admin, pdfs, estado):
    lu = _conta(app, admin, "Lu Cursor", "lu-cursor@teste.local")
    modelo = _enviar(lu, "m.pdf", pdfs["peticao.pdf"])
    _semear(estado, modelo, [(f"{n}.pdf", "/") for n in "abcdefgh"])
    for ordem in ("nome", "nome_desc", "tamanho", "antigos"):
        antes = [a["id"] for a in _em_ordem(lu, ordem, 500)]
        r = lu.post(LISTAR, json={"ordem": ordem, "limite": 3}).json()
        ancora = r["arquivos"][-1]["id"]
        estado.banco.executar("UPDATE documentos SET excluido_em = now() WHERE id = %s", (ancora,))
        try:
            resto = lu.post(LISTAR, json={"ordem": ordem, "limite": 500, "cursor": r["proximo"]}).json()["arquivos"]
            assert [a["id"] for a in resto] == antes[3:], ordem
        finally:
            estado.banco.executar("UPDATE documentos SET excluido_em = NULL WHERE id = %s", (ancora,))


def test_o_tamanho_que_vale_e_o_da_versao_atual(app, admin, pdfs):
    ru = _conta(app, admin, "Ru Tamanho", "ru-tamanho@teste.local")
    pequeno, grande = sorted((pdfs["peticao.pdf"], pdfs["anexo.pdf"]), key=len)
    a, b = _enviar(ru, "a.pdf", pequeno), _enviar(ru, "b.pdf", grande)
    assert [x["id"] for x in _em_ordem(ru, "tamanho", 1)] == [b["id"], a["id"]]
    r = ru.post(f"/api/v1/arquivos/{a['id']}/versoes", files={"arquivo": ("a.pdf", grande + b"\n%" + b"x" * 5000, "application/pdf")})
    assert r.status_code == 201, r.text
    assert [x["id"] for x in _em_ordem(ru, "tamanho", 1)] == [a["id"], b["id"]]


def test_cursor_de_uma_ordem_nao_vale_em_outra_e_o_nome_longo_cabe(app, admin, pdfs):
    bo = _conta(app, admin, "Bo Longo", "bo-longo@teste.local")
    for nome in ("é" * 196 + ".pdf", "é" * 195 + "a.pdf", "curto.pdf"):
        assert _enviar(bo, nome, pdfs["peticao.pdf"])["nome"] == nome
    assert [a["nome"] for a in _em_ordem(bo, "nome", 1)] == ["curto.pdf", "é" * 195 + "a.pdf", "é" * 196 + ".pdf"]
    proximo = bo.post(LISTAR, json={"ordem": "nome", "limite": 1}).json()["proximo"]
    for corpo in ({"cursor": proximo}, {"cursor": proximo, "ordem": "tamanho"}, {"cursor": proximo, "ordem": "nome_desc"}):
        r = bo.post(LISTAR, json=corpo)
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "cursor_invalido", r.text
    assert bo.get("/api/v1/arquivos", params={"cursor": proximo[:200]}).status_code == 422
    antigo = bo.post(LISTAR, json={"limite": 1}).json()["proximo"]
    assert bo.post(LISTAR, json={"cursor": antigo, "ordem": "nome"}).status_code == 422
    assert bo.post(LISTAR, json={"ordem": "outra"}).status_code == 422


# ------------------------------------------------------------------ duplicar
def _duplicar(u, documento_id: str):
    return u.post(f"/api/v1/arquivos/{documento_id}/duplicar")


def test_a_copia_leva_so_a_versao_atual_e_fica_na_mesma_pasta(contas, pdfs, estado):
    ana, bruno = contas["ana"], contas["bruno"]
    d = _enviar(ana, "Contrato.pdf", pdfs["peticao.pdf"])
    assert ana.patch(f"/api/v1/arquivos/{d['id']}", json={"pasta": "/Clientes"}).status_code == 200
    r = ana.post(f"/api/v1/arquivos/{d['id']}/versoes", files={"arquivo": ("v2.pdf", pdfs["anexo.pdf"], "application/pdf")})
    assert r.status_code == 201, r.text
    atual = r.json()
    assert ana.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "Rever a cláusula."}).status_code == 201
    _compartilhar(ana, d["id"], bruno)

    r = _duplicar(ana, d["id"])
    assert r.status_code == 201, r.text
    copia = r.json()
    assert (copia["nome"], copia["pasta"], copia["versao_atual"]["sha256"]) == ("Contrato (cópia).pdf", "/Clientes", atual["sha256"])
    assert copia["id"] != d["id"]
    vista = ana.get(f"/api/v1/arquivos/{copia['id']}").json()
    assert [v["numero"] for v in vista["versoes"]] == [1] and vista["sou_dono"] and vista["compartilhamentos"] == []
    assert ana.get(f"/api/v1/arquivos/{copia['id']}/comentarios").json()["comentarios"] == []
    assert ana.get(f"/api/v1/versoes/{copia['versao_atual']['id']}/conteudo").content == pdfs["anexo.pdf"]
    assert len(ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 2
    assert _registros(estado, "documento.duplicar", d["id"]) == 1
    assert bruno.get(f"/api/v1/arquivos/{copia['id']}").status_code == 404
    blobs = estado.banco.um("SELECT count(DISTINCT blob_id) AS n FROM versoes WHERE documento_id::text = ANY(%s)", ([d["id"], copia["id"]],))
    assert blobs["n"] == 3, "a cópia tem conteúdo próprio, que conta na cota"


@pytest.mark.parametrize(("nome", "copia"), [("Contrato.PDF", "Contrato (cópia).pdf"), ("Digitalizado.Pdf", "Digitalizado (cópia).pdf")])
def test_a_copia_nao_guarda_a_extensao_no_meio_do_nome(contas, pdfs, nome, copia):
    """Há scanner que grava .PDF."""
    assert _duplicar(contas["ana"], _enviar(contas["ana"], nome, pdfs["peticao.pdf"])["id"]).json()["nome"] == copia


def test_quem_le_duplica_para_si_na_raiz_e_quem_nao_le_recebe_404(contas, pdfs, estado):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    d = _enviar(ana, "Parecer.pdf", pdfs["peticao.pdf"])
    assert ana.patch(f"/api/v1/arquivos/{d['id']}", json={"pasta": "/Sigilosa"}).status_code == 200
    compartilhado = _compartilhar(ana, d["id"], bruno)
    copia = _duplicar(bruno, d["id"]).json()
    assert copia["pasta"] == "/" and bruno.get(f"/api/v1/arquivos/{copia['id']}").json()["sou_dono"]
    assert ana.get(f"/api/v1/arquivos/{copia['id']}").status_code == 404
    assert _duplicar(carla, d["id"]).status_code == 404
    assert ana.delete(f"/api/v1/compartilhamentos/{compartilhado}").status_code == 200
    assert _duplicar(bruno, d["id"]).status_code == 404
    assert _registros(estado, "documento.duplicar", d["id"]) == 1


def test_duplicar_respeita_a_cota_e_o_tamanho_do_nome(contas, pdfs, estado):
    ana = contas["ana"]
    d = _enviar(ana, "n" * 196 + ".pdf", pdfs["peticao.pdf"])
    nome = _duplicar(ana, d["id"]).json()["nome"]
    assert len(nome) == 200 and nome.endswith(" (cópia).pdf")
    org = estado.banco.um("SELECT organizacao_id AS id FROM usuarios WHERE id::text = %s", (ana.id,))["id"]
    uso = estado.banco.um("SELECT coalesce(sum(tamanho), 0) AS n FROM blobs WHERE organizacao_id = %s", (org,))["n"]
    total = estado.banco.um("SELECT count(*) AS n FROM documentos")["n"]
    estado.banco.executar("UPDATE organizacoes SET cota_bytes = %s WHERE id = %s", (int(uso) + 10, org))
    try:
        r = _duplicar(ana, d["id"])
    finally:
        estado.banco.executar("UPDATE organizacoes SET cota_bytes = NULL WHERE id = %s", (org,))
    assert r.status_code == 507 and r.json()["erro"]["codigo"] == "cota_excedida", r.text
    assert estado.banco.um("SELECT count(*) AS n FROM documentos")["n"] == total


# ------------------------------------------------------------------ acessos do link externo
def test_a_linha_do_link_diz_quantas_vezes_foi_baixado(contas, pdfs, executor):
    ana = contas["ana"]
    d = _enviar(ana, "Publico.pdf", pdfs["peticao.pdf"])
    r, t = ana.operar("verificar_tarjas", [d["versao_atual"]["id"]], executor)
    assert t["resultado"]["estado"] == "sem_indicios", t
    criados = [ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "link"}).json() for _ in range(2)]

    def linhas():
        r = ana.get(f"/api/v1/arquivos/{d['id']}/compartilhamentos")
        assert r.status_code == 200, r.text
        return {x["id"]: x for x in r.json()["compartilhamentos"]}

    assert [(x["baixado"], x["ultimo_download"]) for x in linhas().values()] == [(0, None)] * 2
    usado, parado = criados[0], criados[1]
    for _ in range(3):
        assert ana.c.get(usado["url"]).status_code == 200
    vistas = linhas()
    assert vistas[usado["id"]]["baixado"] == 3 and vistas[usado["id"]]["ultimo_download"].startswith("20")
    assert (vistas[parado["id"]]["baixado"], vistas[parado["id"]]["ultimo_download"]) == (0, None)
    assert ana.get(f"/api/v1/arquivos/{d['id']}").json()["compartilhamentos"][0].keys() >= {"baixado", "ultimo_download"}


# ------------------------------------------------------------------ na tela
# Um servidor de mentira com quatro arquivos (o quarto é de outra pessoa) e o que falta ao DOM simulado.
TELA = r"""
const teclas = [], pedidos = [], cliques = [], guardado = {};
document.addEventListener = (tipo, f) => { if (tipo === "keydown") teclas.push(f); };
No.prototype.click = function () { cliques.push(this); };
No.prototype.dispatchEvent = () => true;
const atributo = No.prototype.getAttribute;
No.prototype.getAttribute = function (k) { return k.startsWith("data-") ? this.dataset[k.slice(5)] ?? null : atributo.call(this, k); };
document.removeEventListener = window.removeEventListener = () => {};
No.prototype.getBoundingClientRect = () => ({ top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 });
globalThis.localStorage = { getItem: (k) => guardado[k] ?? null, setItem: (k, v) => { guardado[k] = v; } };
const sala = new No("main");
sala.setAttribute("id", "conteudo");
const envio = new No("input");
envio.setAttribute("id", "envio");
corpo.append(sala, envio);
const no = (s) => corpo.querySelector(s);
document.querySelector = (s) => (s === "#avisos" ? avisos : no(s.replace("dialog[open]", "dialog")));
document.querySelectorAll = (s) => corpo.querySelectorAll(s.replace("[data-doc]", ""));
const disparar = (x, tipo, extra = {}) => Promise.all((x.ouvintes[tipo] || []).map((f) => f({ target: x, preventDefault() {}, stopPropagation() {}, ...extra })));
const tecla = (key, extra = {}) => teclas.forEach((f) => f({ key, target: corpo, preventDefault() {}, ...extra }));
const assentar = async () => { for (let i = 0; i < 4; i++) await esperar(); };
const arquivo = (id, mais = {}) => ({ id, nome: id + ".pdf", pasta: "/", dono: "Ana", dono_id: "u1", sou_dono: true, meu_papel: "dono",
  criado_em: "2026-01-02T10:00:00+00:00", ...mais,
  versao_atual: { id: "v-" + id, numero: 1, paginas: 2, tamanho: 2048, assinado: false, verificacao: { estado: mais.verificacao || "sem_indicios" } } });
let acervo = [arquivo("a"), arquivo("b", { verificacao: "nao_verificada" }), arquivo("c"), arquivo("d", { sou_dono: false, dono: "Bruno" })];
let falha = () => null;
function responder(metodo, caminho, dados) {
  if (caminho === "/api/v1/arquivos/listar") {
    const itens = dados.documentos ? acervo.filter((a) => dados.documentos.includes(a.id)) : acervo;
    return [200, { arquivos: itens, total: itens.length, proximo: null }];
  }
  if (caminho === "/api/v1/arquivos/resumo") return [200, { meus: 3, compartilhados: 1, pastas: [], donos: [] }];
  if (caminho === "/api/v1/diretorio") return [200, { usuarios: [{ id: "u2", nome: "Beatriz" }], equipes: [] }];
  if (caminho.endsWith("?conferir=true") || caminho.endsWith("&conferir=true")) return [200, { ok: true, tamanho: 10 }];
  if (caminho.endsWith("/duplicar")) return [201, { id: "e", nome: "a (cópia).pdf", pasta: "/", automacao: null }];
  if (metodo === "DELETE") { acervo = acervo.filter((a) => !caminho.startsWith(`/api/v1/arquivos/${a.id}?`)); return [200, { ok: true }]; }
  if (metodo === "PATCH") return [200, { ok: true }];
  if (caminho.endsWith("/compartilhamentos")) return [201, { id: "s1", papel: "comentarista", compartilhamentos: [] }];
  return [404, null];
}
globalThis.fetch = async (caminho, opcoes = {}) => {
  const metodo = opcoes.method || "GET", dados = opcoes.body ? JSON.parse(opcoes.body) : null;
  pedidos.push([metodo, caminho, dados]);
  const [status, resposta] = falha(metodo, caminho, dados) || responder(metodo, caminho, dados);
  return { ok: status < 300, status, json: async () => resposta };
};
await import(new URL("bancada.js", web));
await import(new URL("varios.js", web));
await import(new URL("detalhes.js", web));
const { app, estado } = base;
Object.assign(estado, { secao: "arquivos", escopo: "meus", vista: "arquivos", eu: { recursos: {} } });
app.atualizarTudo = () => app.desenharVista(sala);
app.desenharVista(sala);
await assentar();
const caixas = () => sala.querySelectorAll(".caixa-cartao");
const marcar = async (i, extra) => { await disparar(caixas()[i], "click", extra); };
const marcados = () => estado.selecao.map((s) => s.documento_id).join("");
const dialogoAberto = () => corpo.todos("dialog").at(-1);
const menu = async (ancora, rotulo) => {
  await disparar(ancora, "click", { currentTarget: ancora });
  const item = corpo.querySelector(".menu-suspenso").todos("button").find((b) => b.textContent === rotulo);
  assert.ok(item, rotulo);
  await disparar(item, "click");
  await assentar();
};
const mudam = () => pedidos.filter(([m, c]) => m !== "GET" && !c.endsWith("/listar")).map(([m, c]) => `${m} ${c}`);
"""


def test_baixar_selecionados_pede_o_zip_por_link_direto():
    executar(TELA + """
      const botao = () => no("#baixar-selecao");
      assert.ok(botao().hidden, "sem seleção não há o que baixar");
      await marcar(0);
      assert.ok(!botao().hidden);
      await disparar(botao(), "click"); await assentar();
      assert.deepEqual([cliques.at(-1).atributos.href, cliques.at(-1).atributos.download], ["/api/v1/versoes/v-a/conteudo", "a.pdf"]);
      await marcar(2);
      await disparar(botao(), "click"); await assentar();
      assert.equal(pedidos.at(-1)[1], "/api/v1/versoes-zip?versao=v-a&versao=v-c&conferir=true");
      assert.equal(cliques.at(-1).atributos.href, "/api/v1/versoes-zip?versao=v-a&versao=v-c");
      const antes = pedidos.length;
      estado.selecao = Array.from({ length: 51 }, (_, i) => ({ documento_id: "x" + i, versao_id: "v" + i, nome: "x.pdf" }));
      await disparar(botao(), "click"); await assentar();
      assert.equal(pedidos.length, antes);
      assert.ok(avisos.textContent.includes("até 50 arquivos. Há 51 selecionados: desmarque 1."), avisos.textContent);""")


def test_excluir_varios_pede_confirmacao_so_dos_seus_e_diz_o_que_falhou():
    executar(TELA + """
      for (const i of [0, 1, 3]) await marcar(i);
      falha = (m, c) => (m === "DELETE" && c.includes("/b?") ? [500, { erro: { codigo: "x", mensagem: "Falhou no servidor." } }] : null);
      await menu(no("#acoes-selecao"), "Excluir…");
      const caixa = dialogoAberto(), ok = botaoDe(caixa, "Excluir");
      assert.ok(caixa.textContent.includes("2 arquivos vão para a lixeira e todos os compartilhamentos deles"), caixa.textContent);
      assert.ok(caixa.textContent.includes("1 selecionado não é seu e fica como está."), caixa.textContent);
      assert.ok(ok.disabled);
      assert.deepEqual(mudam(), []);
      const cx = caixa.todos("input")[0]; cx.checked = true; await disparar(cx, "change");
      await disparar(ok, "click"); await assentar();
      assert.deepEqual(mudam(), ["DELETE /api/v1/arquivos/a?confirmar=true", "DELETE /api/v1/arquivos/b?confirmar=true"]);
      const relato = dialogoAberto().textContent;
      assert.ok(relato.includes("1 arquivo excluído:a.pdf"), relato);
      assert.ok(relato.includes("1 arquivo ficou como estava:b.pdf: Falhou no servidor."), relato);
      assert.equal(marcados(), "bd", "o que não saiu continua marcado, para tentar de novo");""")


def test_mover_varios_leva_so_os_seus_para_a_pasta_escolhida():
    executar(TELA + """
      for (const i of [0, 2, 3]) await marcar(i);
      await menu(no("#acoes-selecao"), "Mover para pasta…");
      const caixa = dialogoAberto();
      assert.ok(caixa.textContent.includes("2 arquivos vão para a pasta escolhida. 1 selecionado não é seu"), caixa.textContent);
      const nova = caixa.todos("input")[0]; nova.value = "Novos"; await disparar(nova, "input");
      await disparar(caixa.todos("form")[0], "submit"); await assentar();
      assert.deepEqual(pedidos.filter(([m]) => m === "PATCH").map(([, c, d]) => [c, d.pasta]), [["/api/v1/arquivos/a", "/Novos"], ["/api/v1/arquivos/c", "/Novos"]]);
      assert.ok(avisos.textContent.includes("2 arquivos movidos para /Novos."), avisos.textContent);""")


def test_compartilhar_varios_avisa_uma_vez_quem_esta_sem_verificacao():
    executar(TELA + """
      for (const i of [0, 1, 2, 3]) await marcar(i);
      await menu(no("#acoes-selecao"), "Compartilhar selecionados…");
      const caixa = dialogoAberto(), alvo = caixa.todos("select")[0];
      assert.ok(!caixa.textContent.includes("Link externo ("), "o link é por arquivo");
      assert.ok(!caixa.textContent.includes("Acessos"));
      alvo.value = "usuario:u2";
      await botaoDe(caixa, "Compartilhar").disparar("click"); await assentar();
      assert.deepEqual(mudam(), [], "nada sai antes de a pessoa confirmar");
      const avisosDeTarja = caixa.querySelectorAll(".alerta-aviso");
      assert.equal(avisosDeTarja.length, 1);
      assert.deepEqual(avisosDeTarja[0].todos("li").map((li) => li.textContent), ["b.pdf"]);
      const cx = avisosDeTarja[0].todos("input")[0]; cx.checked = true; await disparar(cx, "change");
      await botaoDe(caixa, "Compartilhar mesmo assim").disparar("click"); await assentar();
      const feitos = pedidos.filter(([m, c]) => m === "POST" && c.endsWith("/compartilhamentos"));
      assert.deepEqual(feitos.map(([, c, d]) => [c.split("/")[4], d.confirmar_sem_verificacao]), [["a", false], ["b", true], ["c", false]]);
      assert.ok(caixa.textContent.includes("Compartilhado com Beatriz como comentarista: 3 arquivos."), caixa.textContent);""")


def test_compartilhar_varios_lista_cada_falha_uma_vez():
    executar(TELA + """
      falha = (m, c) => (m !== "POST" ? null : c === "/api/v1/arquivos/a/compartilhamentos" ? [500, { erro: { codigo: "x", mensagem: "Falhou." } }] :
        c === "/api/v1/arquivos/c/compartilhamentos" && !pedidos.at(-1)[2].confirmar_sem_verificacao ?
          [409, { erro: { codigo: "verificacao_recomendada", mensagem: "Mudou." } }] : null);
      for (const i of [0, 2]) await marcar(i);
      await menu(no("#acoes-selecao"), "Compartilhar selecionados…");
      const caixa = dialogoAberto();
      caixa.todos("select")[0].value = "usuario:u2";
      await botaoDe(caixa, "Compartilhar").disparar("click"); await assentar();
      const cx = caixa.querySelector(".alerta-aviso").todos("input")[0]; cx.checked = true; await disparar(cx, "change");
      await botaoDe(caixa, "Compartilhar mesmo assim").disparar("click"); await assentar();
      assert.deepEqual(caixa.querySelector(".alerta-erro").todos("li").map((li) => li.textContent), ["a.pdf: Falhou."]);
      assert.ok(caixa.textContent.includes("como comentarista: 1 arquivo."), caixa.textContent);""")


def test_a_linha_do_link_na_tela_diz_os_downloads():
    executar(TELA + """
      falha = (m, c) => (c === "/api/v1/arquivos/a" ? [200, { id: "a", nome: "a.pdf", sou_dono: true, versoes: [{ id: "v-a", numero: 1 }], compartilhamentos: [
        { id: "l1", tipo: "link", alvo: "link", ativo: true, expira_em: null, baixado: 3, ultimo_download: "2026-01-02T10:00:00+00:00" },
        { id: "l2", tipo: "link", alvo: "link", ativo: true, expira_em: null, baixado: 0, ultimo_download: null }] }] : null);
      app.compartilharArquivo("a"); await assentar();
      const linhas = dialogoAberto().querySelectorAll(".compartilhamento-item").map((li) => li.textContent);
      assert.match(linhas[0], /sem prazo · baixado 3 vezes, a última em 02\\/01\\/2026/);
      assert.match(linhas[1], /sem prazo · ainda não baixado/);""")


def test_o_clique_duplo_abre_o_arquivo_do_primeiro_clique():
    """O primeiro clique marca. Se a tela mudar com isso, o segundo pode cair no arquivo vizinho."""
    executar(TELA + """
      app.vistaVisualizador = () => {};
      for (const [modo, classe] of [["grade", ".cartao-miniatura"], ["lista", ".linha-arquivo"]]) {
        estado.vista = "arquivos"; estado.modo = modo; estado.ativo = null; app.desenharVista(sala); await assentar();
        const [a, b] = sala.querySelectorAll(classe);
        await disparar(a, "click", { detail: 1 }); await disparar(b, "click", { detail: 2 }); await disparar(b, "dblclick", { detail: 2 }); await assentar();
        assert.deepEqual([estado.vista, estado.ativo, marcados()], ["visualizador", "a", ""], modo);
      }""")


def test_o_numero_de_marcados_aparece_na_lista_em_qualquer_largura():
    """Até 1100 px ele sumia, e a pessoa baixava ou excluía sem ver quantos eram."""
    css = (Path(__file__).parents[1] / "autospdf" / "web" / "estilo.css").read_text(encoding="utf-8")
    some = [r.strip() for r in re.findall(r"([^{}]*\.contador-selecao[^{}]*)\{[^{}]*display:\s*none", css)]
    assert some and all(r.endswith(":empty") or r.endswith(".barra-bancada .contador-selecao") for r in some), some


def test_shift_ctrl_a_e_delete_na_lista():
    executar(TELA + """
      await marcar(0);
      await marcar(2, { shiftKey: true });
      assert.equal(marcados(), "abc");
      assert.ok(caixas()[1].checked);
      await marcar(1);
      assert.equal(marcados(), "ac");
      tecla("a", { ctrlKey: true }); await assentar();
      assert.equal(marcados(), "acbd");
      const busca = new No("input"); busca.tagName = "INPUT"; busca.type = "search"; sala.append(busca);
      tecla("Delete", { target: busca }); await assentar();
      tecla("Delete", { target: avisos }); await assentar();
      assert.equal(corpo.todos("dialog").length, 0, "digitando, ou fora da lista, Delete não exclui");
      // clicar num arquivo põe o foco na moldura em volta da lista: visto no navegador
      const moldura = new No("main"); moldura.tagName = "MAIN"; moldura.contains = (x) => x === moldura || x === sala || sala.contains(x);
      await marcar(1); assert.equal(marcados(), "acd");
      tecla("a", { ctrlKey: true, target: moldura }); await assentar();
      assert.equal(marcados(), "acdb");
      tecla("Delete", { target: moldura }); tecla("Delete"); await assentar();
      assert.equal(corpo.todos("dialog").length, 1);
      assert.ok(dialogoAberto().textContent.includes("3 arquivos vão para a lixeira"), dialogoAberto().textContent);
      assert.deepEqual(mudam(), []);""")


def test_ordem_e_lista_ficam_guardadas_e_a_lista_tem_a_mesma_selecao_e_o_mesmo_menu():
    executar(TELA + """
      await marcar(1);
      const ordem = no("#ordem-arquivos");
      assert.equal(ordem.value, "recentes");
      ordem.value = "nome"; await disparar(ordem, "change"); await assentar();
      assert.equal(pedidos.findLast(([, c]) => c.endsWith("/listar"))[2].ordem, "nome");
      assert.equal(guardado["autospdf.ordem"], "nome");
      await disparar(no("#formato-lista"), "click"); await assentar();
      assert.equal(guardado["autospdf.lista"], "lista");
      assert.equal(no("#formato-lista").atributos["aria-pressed"], "true");
      const linhas = sala.querySelectorAll(".linha-arquivo");
      assert.deepEqual(linhas.map((tr) => tr.dataset.doc), ["a", "b", "c", "d"]);
      assert.ok(caixas()[1].checked, "a seleção é a mesma");
      assert.ok(linhas[0].textContent.includes("a.pdf") && linhas[0].textContent.includes("2 pág.") && linhas[0].textContent.includes("KB"), linhas[0].textContent);
      assert.ok(linhas[3].textContent.includes("de Bruno"));
      await menu(linhas[0].querySelector(".cartao-mais"), "Duplicar");
      assert.ok(mudam().includes("POST /api/v1/arquivos/a/duplicar"));
      assert.ok(avisos.textContent.includes("Cópia criada em Meus arquivos: “a (cópia).pdf”."), avisos.textContent);""")
