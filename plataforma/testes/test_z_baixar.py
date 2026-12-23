"""Baixar arquivos grandes: o navegador grava direto no disco, e o anexo de um PDF grande sai em blocos (ADR 83)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import zlib
from pathlib import Path

import pytest
from pypdf import PdfWriter

from autospdf import anexos, armazenamento
from test_z_envio_em_partes import _concluir, _mandar_tudo, app_partes, ana, cfg, chefe, e  # noqa: F401  (fixtures)
from test_z_memoria import _pico
from test_z_paginas_de_pdf_longo import _contar

MB = 1024 * 1024
WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"


def _com_anexos(itens: list[tuple[str, bytes, bytes]], enchimento: int = 0) -> bytes:
    """Um PDF de uma página com os anexos dados: nome, o que está gravado e o resto do dicionário do fluxo. O enchimento é uma
    imagem que não comprime, para o PDF passar do limite de um pedido mesmo com anexos pequenos."""
    f, pos = io.BytesIO(), []

    def obj(corpo: bytes) -> None:
        pos.append(f.tell())
        f.write(b"%d 0 obj\n" % len(pos) + corpo + b"\nendobj\n")

    f.write(b"%PDF-1.7\n")
    nomes = b" ".join(b"(%s) %d 0 R" % (nome.encode(), 5 + 2 * i) for i, (nome, _, _) in enumerate(itens))
    obj(b"<</Type/Catalog/Pages 2 0 R/Names<</EmbeddedFiles<</Names[%s]>>>>>>" % nomes)
    obj(b"<</Type/Pages/Count 1/Kids[3 0 R]>>")
    obj(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 400]/Resources<</XObject<</I 4 0 R>>>>>>")
    lixo = os.urandom(enchimento)
    obj(b"<</Type/XObject/Subtype/Image/Width 1/Height 1/BitsPerComponent 8/ColorSpace/DeviceGray/Length %d>>stream\n%s\nendstream" % (len(lixo), lixo))
    for i, (nome, gravado, resto) in enumerate(itens):
        obj(b"<</Type/Filespec/F(%s)/UF(%s)/EF<</F %d 0 R>>>>" % (nome.encode(), nome.encode(), 6 + 2 * i))
        tamanho = b"" if b"/Length" in resto else b"/Length %d" % len(gravado)
        obj(b"<</Type/EmbeddedFile/Subtype/application#2Foctet-stream%s%s>>stream\r\n%s\nendstream" % (tamanho, resto, gravado))
    inicio = f.tell()
    f.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(pos) + 1) + b"".join(b"%010d 00000 n \n" % p for p in pos))
    f.write(b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(pos) + 1, inicio))
    return f.getvalue()


def _flate(dados: bytes, tamanho: int | None = None) -> tuple[bytes, bytes]:
    return zlib.compress(dados, 1), b"/Filter/FlateDecode/Params<</Size %d/ModDate(D:20260102030405Z)>>" % (len(dados) if tamanho is None else tamanho)


def _enviar(u, dados: bytes) -> str:
    return _concluir(u, _mandar_tudo(u, dados))["resultado"]["versao_atual"]["id"]


# ---------------------------------------------------------------------- anexo de um PDF grande
def test_anexos_de_pdf_grande_saem_iguais_e_sem_o_arquivo_na_memoria(ana, e, monkeypatch):  # noqa: F811
    cru, texto = os.urandom(3 * MB), b"linha do processo\n" * 200_000
    vid = _enviar(ana, _com_anexos([("video.mp4", cru, b"/Params<</Size %d>>" % len(cru)), ("planilha.csv", *_flate(texto))], 2 * MB))
    monkeypatch.setattr(e.arm, "carregar", lambda *_a, **_k: pytest.fail("o PDF inteiro foi para a memória"))
    lidos = _contar(monkeypatch)
    lista = ana.get(f"/api/v1/versoes/{vid}/anexos").json()["anexos"]
    assert [(a["numero"], a["nome"], a["tamanho"]) for a in lista] == [(1, "video.mp4", len(cru)), (2, "planilha.csv", len(texto))]
    assert lista[1]["criado_em"].startswith("2026-01-02")
    assert sum(lidos) < MB, "listar não lê o conteúdo dos anexos"
    for numero, nome, esperado in ((1, "video.mp4", cru), (2, "planilha.csv", texto)):
        r = ana.get(f"/api/v1/versoes/{vid}/anexos/{numero}")
        assert r.status_code == 200 and hashlib.sha256(r.content).digest() == hashlib.sha256(esperado).digest()
        assert int(r.headers["content-length"]) == len(esperado) and nome in r.headers["content-disposition"]
        assert r.headers["content-type"] == "application/octet-stream" and "sandbox" in r.headers["content-security-policy"]
    assert ana.get(f"/api/v1/versoes/{vid}/anexos/3").status_code == 404


def test_anexo_que_cresce_muito_sai_em_blocos(e):  # noqa: F811
    """20 MB que comprimem para quase nada: o pico é o de um bloco, não o do anexo."""
    pdf = _com_anexos([("zeros.bin", *_flate(bytes(20 * MB)))])
    with e.arm.reter(pdf) as c:
        achado = anexos.localizar(c.direto(), 1)
        assert achado.nome == "zeros.bin"

        def baixar():
            assert achado.medir(30 * MB) == sum(len(b) for b in achado.blocos()) == 20 * MB

        assert _pico(baixar) < 6 * MB


@pytest.mark.parametrize("gravado, resto, codigo", [
    (*_flate(bytes(40 * MB)), "anexo_grande"),                                     # descomprimido, passa do limite
    (zlib.compress(b"abc" * 1000)[:-20], b"/Filter/FlateDecode", "anexo_ilegivel"),  # termina antes da hora
    (b"isto nao e flate" * 10, b"/Filter/FlateDecode", "anexo_ilegivel"),
    (b"abc" * 1000, b"/Length 200", "anexo_ilegivel"),                               # o tamanho escrito não é o do conteúdo
    (b"abc" * 1000, b"/Length 99999999", "anexo_ilegivel"),
])
def test_anexo_defeituoso_e_recusado_antes_do_primeiro_byte(ana, monkeypatch, gravado, resto, codigo):  # noqa: F811
    monkeypatch.setattr(anexos, "MAX_EXPANDIDO", 30 * MB)
    vid = _enviar(ana, _com_anexos([("a.bin", gravado, resto)], 3 * MB))
    assert ana.get(f"/api/v1/versoes/{vid}/anexos").status_code == 200
    r = ana.get(f"/api/v1/versoes/{vid}/anexos/1")
    assert (r.status_code, r.json()["erro"]["codigo"]) == (422, codigo), r.text


def test_compactacao_fora_do_comum_ainda_e_lida(ana):  # noqa: F811
    vid = _enviar(ana, _com_anexos([("a.txt", b"6F6C61>", b"/Filter/ASCIIHexDecode"), ("b.txt", zlib.compress(b"ola"), b"/Filter[/FlateDecode]/DecodeParms[null]")], 3 * MB))
    assert [ana.get(f"/api/v1/versoes/{vid}/anexos/{n}").content for n in (1, 2)] == [b"ola", b"ola"]


def test_anexo_de_pdf_grande_com_restricoes_ainda_abre(ana):  # noqa: F811
    """Cifrado só com a senha do proprietário: abre sem senha, e o anexo está cifrado no arquivo."""
    w = PdfWriter(clone_from=io.BytesIO(_com_anexos([("a.txt", b"conteudo do anexo", b"")], 3 * MB)))
    w.encrypt("", "dono", algorithm="AES-256")
    saida = io.BytesIO()
    w.write(saida)
    with armazenamento_aberto(saida.getvalue()) as f:
        achado = anexos.localizar(f, 1)
        assert not achado.em_blocos and achado.inteiro() == b"conteudo do anexo"


def armazenamento_aberto(dados: bytes):
    return io.BufferedReader(io.BytesIO(dados))


def test_anexo_grande_fecha_o_arquivo_mesmo_se_quem_baixa_desiste(ana, e, monkeypatch):  # noqa: F811
    vid = _enviar(ana, _com_anexos([("a.bin", os.urandom(3 * MB), b"")]))
    fechados, original = [], armazenamento.Conteudo.fechar
    monkeypatch.setattr(armazenamento.Conteudo, "fechar", lambda self: (fechados.append(1), original(self))[1])
    assert ana.get(f"/api/v1/versoes/{vid}/anexos/1").status_code == 200 and fechados
    fechados.clear()
    assert ana.get(f"/api/v1/versoes/{vid}/anexos/9").status_code == 404 and fechados
    with e.banco.conexao() as c:
        reg = e.arm.registro(c, c.execute("SELECT blob_id FROM versoes WHERE id::text = %s", (vid,)).fetchone()["blob_id"])
    aberto = e.arm.abrir_direto(reg)
    saida = anexos.Saida(aberto, anexos.localizar(aberto.direto(), 1), 10 * MB)
    blocos = saida.entregar()
    next(blocos)
    blocos.close()
    assert aberto._arquivo.closed


# ---------------------------------------------------------------------- "pode baixar?" antes do link direto
def _acoes(e, acao: str) -> int:  # noqa: F811
    return e.banco.um("SELECT count(*) AS n FROM auditoria WHERE acao = %s", (acao,))["n"]


def test_conferir_diz_se_pode_baixar_sem_registrar_o_download(ana, chefe, app_partes, e):  # noqa: F811
    from test_z_auditoria_acesso import _conta
    pdf = _com_anexos([("a.bin", b"abc", b"")], 3 * MB)
    vid = _enviar(ana, pdf)
    bia = _conta(app_partes, chefe, "bia-baixar")
    antes = {a: _acoes(e, a) for a in ("versao.baixar", "versao.baixar_anexo", "auditoria.exportar")}
    r = ana.get(f"/api/v1/versoes/{vid}/conteudo?conferir=true")
    assert r.status_code == 200 and r.json() == {"ok": True, "tamanho": len(pdf)}
    r = ana.get(f"/api/v1/versoes/{vid}/anexos/1?conferir=true")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert chefe.get("/api/v1/auditoria/exportar?formato=csv&conferir=true").json()["ok"] is True
    assert ana.get("/api/v1/modelos/folha-separadora?conferir=true").json()["ok"] is True
    assert {a: _acoes(e, a) for a in antes} == antes, "perguntar não é baixar"
    assert ana.get(f"/api/v1/versoes/{vid}/anexos/2?conferir=true").status_code == 404
    assert ana.get("/api/v1/auditoria/exportar?conferir=true").status_code == 403
    for rota in ("conteudo", "anexos/1"):
        assert bia.get(f"/api/v1/versoes/{vid}/{rota}?conferir=true").status_code == 404   # recusa registrada, como a de baixar
    assert _acoes(e, "versao.baixar") == antes["versao.baixar"] + 1


ROTEIRO = r"""
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
registerHooks({ load: (url, contexto, seguir) => ({ ...seguir(url, contexto), format: "module" }) });
const web = process.argv[1], cliques = [], pedidos = [], avisos = [];
function elemento(tag) {
  return { tag, children: [], dataset: {}, style: {}, append(...f) { this.children.push(...f); }, remove() { this.fora = true; }, addEventListener() {},
    setAttribute(k, v) { this[k] = v; }, getAttribute() { return null; }, classList: { add() {}, toggle() {} }, click() { cliques.push(this); } };
}
const area = elemento("div"); area.append = (t) => avisos.push(t);
globalThis.window = { addEventListener() {} };
globalThis.document = { documentElement: elemento(), body: elemento(), cookie: "", querySelector: () => area, querySelectorAll: () => [],
  createElement: elemento, createElementNS: (_n, t) => elemento(t), addEventListener() {} };
globalThis.localStorage = globalThis.sessionStorage = { getItem: () => null, setItem() {} };
URL.createObjectURL = () => assert.fail("o arquivo não pode passar pela memória da página");
let resposta = { status: 200, corpo: { ok: true, tamanho: 1000 } };
globalThis.fetch = async (c) => { pedidos.push(c); return { ok: resposta.status < 300, status: resposta.status, json: async () => resposta.corpo }; };
const { baixarComo, baixarResultado } = await import(new URL("base.js", web));

await baixarComo("/api/v1/versoes/1/conteudo", "Autos.pdf");
assert.deepEqual(pedidos, ["/api/v1/versoes/1/conteudo?conferir=true"]);
assert.deepEqual([cliques[0].tag, cliques[0].href, cliques[0].download], ["a", "/api/v1/versoes/1/conteudo", "Autos.pdf"]);
assert.ok(cliques[0].fora);
assert.equal(avisos.length, 0, "arquivo pequeno começa na hora");

resposta.corpo.tamanho = 600 * 1024 * 1024;
await baixarComo("/api/v1/auditoria/exportar?formato=csv", "a.csv");
assert.equal(pedidos[1], "/api/v1/auditoria/exportar?formato=csv&conferir=true");
assert.equal(cliques[1].href, "/api/v1/auditoria/exportar?formato=csv");
assert.equal(avisos.length, 1, "arquivo grande demora a começar: a pessoa é avisada");

await baixarResultado({ id: "t1", resultado: { arquivo: { nome: "Paginas.zip" } } });
assert.equal(cliques[2].href, "/api/v1/trabalhos/t1/arquivo");

resposta = { status: 404, corpo: { erro: { codigo: "nao_encontrado", mensagem: "Não encontrado." } } };
await assert.rejects(baixarComo("/api/v1/versoes/2/conteudo", "x.pdf"), /Não encontrado/);
assert.equal(cliques.length, 3, "o que foi recusado não vira download");
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="precisa do Node")
def test_a_tela_baixa_por_link_direto():
    r = subprocess.run(["node", "--input-type=module", "-e", ROTEIRO, WEB.as_uri() + "/"], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr


def test_resultado_de_trabalho_tambem_pode_ser_conferido(ana, e):  # noqa: F811
    """Sem trabalho nem arquivo, a pergunta recebe a mesma recusa do download."""
    r = ana.get("/api/v1/trabalhos/nao-existe/arquivo?conferir=true")
    assert r.status_code == 404 and json.loads(r.text)["erro"]["codigo"]
