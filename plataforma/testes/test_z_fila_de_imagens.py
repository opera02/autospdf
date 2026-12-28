"""Ir direto a uma página distante de um PDF longo mostra essa página, sem esperar pelas centenas que ficaram no caminho.

Executa base.js e visualizador.js de verdade no Node, com um DOM mínimo simulado."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"

PREPARO = r"""
import assert from "node:assert/strict";
const web = process.argv[1];

let topo = 0, roladas = [];
class Elemento {
  constructor(tag) { this.tag = tag; this.dataset = {}; this.style = {}; this.children = []; this.ouvintes = {}; this.atributos = {}; this.value = ""; this.className = "";
    this.classList = { add() {}, toggle() {}, remove() {} }; this.isConnected = true; this.clientHeight = 900; }
  addEventListener(tipo, f) { (this.ouvintes[tipo] ||= []).push(f); }
  dispatchEvent(e) { for (const f of this.ouvintes[e.type] || []) f(e); }
  setAttribute(k, v) { this.atributos[k] = v; if (k === "value") this.value = v; }
  append(...f) { for (const x of f) { if (x instanceof Elemento) x.parentElement = this; this.children.push(x); } }
  replaceChildren(...f) { this.children = []; this.append(...f); }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  getBoundingClientRect() { return { top: this.dataset.pagina ? (Number(this.dataset.pagina) - 1) * 1000 - topo : 0 }; }
  scrollIntoView(o) { const n = Number(this.children[0].dataset.pagina); roladas.push([n, o.behavior]); topo = (n - 1) * 1000; }
}
globalThis.document = { createElement: (t) => new Elemento(t), createElementNS: (_, t) => new Elemento(t), querySelector: () => null, querySelectorAll: () => [],
  documentElement: new Elemento("html"), body: new Elemento("body"), cookie: "", addEventListener() {} };
globalThis.localStorage = { getItem: () => null, setItem() {} };
let observar;
const observados = new Set();
globalThis.IntersectionObserver = class { constructor(f) { observar = f; } observe(x) { observados.add(x); } unobserve(x) { observados.delete(x); } };
globalThis.window = { IntersectionObserver, addEventListener() {}, devicePixelRatio: 1 };
URL.createObjectURL = () => "blob:x"; URL.revokeObjectURL = () => {};

const pedidas = [], abertas = [];
let paginas = { paginas: 800, tamanhos: null };
globalThis.fetch = (caminho) => {
  if (!caminho.includes("miniatura")) return Promise.resolve({ ok: true, status: 200, json: async () => (caminho.endsWith("/paginas") ? paginas : { marcadores: [] }) });
  pedidas.push(Number(caminho.match(/paginas\/(\d+)\//)[1]));
  return new Promise((ok) => abertas.push(() => ok({ ok: true, status: 200, blob: async () => ({}) })));
};
const esperar = () => new Promise((r) => setTimeout(r, 10));
const responder = async (n) => { for (const f of abertas.splice(0, n)) f(); await esperar(); };
const naTela = (imgs, sim) => observar(imgs.filter((x) => observados.has(x)).map((target) => ({ target, isIntersecting: sim })));
const base = await import(new URL("base.js", web));
const pagina = (n) => base.imagemPreguicosa(`/api/v1/versoes/v/paginas/${n}/miniatura?largura=800`);
"""

FILA = PREPARO + r"""
const p = {};
for (let n = 1; n <= 30; n++) p[n] = pagina(n);
const faixa = (a, b) => Object.keys(p).map(Number).filter((n) => n >= a && n <= b).map((n) => p[n]);
naTela(faixa(1, 20), true);                 // a rolagem passou por vinte páginas
await esperar();
assert.deepEqual(pedidas, [1, 2, 3, 4]);
naTela(faixa(1, 20), false);
naTela(faixa(29, 30), true);                // e parou nas duas últimas
await responder(4);
assert.deepEqual(pedidas, [1, 2, 3, 4, 29, 30], "o que saiu da tela sem ter começado sai da fila");
assert.ok(p[1].src && p[4].src, "o que já tinha começado é aproveitado");
naTela(faixa(5, 6), true);                  // quem volta é atendido
await responder(9);
assert.deepEqual(pedidas.slice(6), [5, 6]);
await responder(9);
assert.ok(p[5].src && p[29].src);
naTela(faixa(1, 6), false); naTela(faixa(1, 6), true);
await esperar();
assert.equal(pedidas.length, 8, "a que já carregou não é pedida de novo");

// a mesma imagem em dois lugares: só sai da fila quando sai dos dois; e a pedida sem ser pela tela não sai nunca
for (let n = 101; n <= 107; n++) p[n] = pagina(n);
const outra = pagina(105);
naTela(faixa(101, 106), true); naTela([outra], true);
const direta = base.urlImagem("/api/v1/versoes/v/paginas/107/miniatura?largura=800");
naTela([p[107]], true);
naTela(faixa(101, 107), false);
await responder(9);
assert.deepEqual(pedidas.slice(8), [101, 102, 103, 104, 105, 107]);
await responder(9);
assert.ok(outra.src && await direta);
process.exit(0);
"""

SALTO = PREPARO + r"""
const { app, estado } = base;
await import(new URL("visualizador.js", web));
const versao = { id: "v", numero: 1, paginas: 800 }, doc = { id: "d", nome: "Autos.pdf", versao_atual: versao };
Object.assign(app, { arquivo: () => doc, modoDesenhoLivre: () => null, modoDesenho: () => null, desenharSobreposicoes() {}, desenharBarra() {}, desenharVista() {} });
Object.assign(estado, { ativo: "d", vista: "visualizador" });
const conteudo = new Elemento("main");
conteudo.dataset.vista = "visualizador";
await app.vistaVisualizador(conteudo);
for (const n of [2, 5, 799, 800, 1]) app.irParaPagina(doc, versao, n);
assert.deepEqual(roladas, [[2, "smooth"], [5, "smooth"], [799, "instant"], [800, "smooth"], [1, "instant"]]);
process.exit(0);
"""

IMPRESSA = PREPARO + r"""
const { app } = base;
await import(new URL("visualizador.js", web));
globalThis.Image = class { decode() { return Promise.resolve(); } };
paginas = { paginas: 2, tamanhos: null };
assert.equal(await app.imagemDaPagina("sem-medida", 1, 1200), null);
assert.deepEqual(pedidas, [], "a imagem que não vai ser usada não é pedida");
paginas = { paginas: 2, tamanhos: [[842, 1191], [595, 842]] };
const vem = app.imagemDaPagina("a3", 1, 1200);
await esperar(); await responder(1);
const r = await vem;
assert.deepEqual([r.largura, r.altura], [842, 1191]);
process.exit(0);
"""


def _node(roteiro: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node não encontrado")
    r = subprocess.run([node, "--input-type=module", "-e", roteiro, WEB.as_uri() + "/"], capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, r.stderr


def test_imagem_que_saiu_da_tela_sai_da_fila():
    _node(FILA)


def test_salto_longo_nao_passa_pelas_paginas_do_meio():
    _node(SALTO)


def test_pagina_sem_medida_nao_vai_para_o_relatorio_impresso():
    """Com o tamanho estimado, o contorno sairia no lugar errado, e o trecho de uma folha A3 seria dado como fora dela."""
    _node(IMPRESSA)
