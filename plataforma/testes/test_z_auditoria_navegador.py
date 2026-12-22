"""Auditoria do front-end: sessão expirada não deixa o conteúdo de uma conta para a próxima na mesma aba.

Executa app.js e base.js de verdade no Node, com um DOM mínimo simulado; os demais módulos viram cascas vazias."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"

ROTEIRO = r"""
import assert from "node:assert/strict";
import { registerHooks } from "node:module";

const web = process.argv[1];
const cascas = {
  "icones.js": "export const icone = () => '';",
  "login_unico.js": "export const lerRetornoSSO = () => {}; export const prepararLoginUnico = () => {};",
};
registerHooks({
  resolve(pedido, contexto, seguir) {
    const nome = pedido.split("/").pop();
    if (contexto.parentURL?.endsWith("/app.js") && nome !== "base.js") return { url: "casca:" + nome, shortCircuit: true };
    return seguir(pedido, contexto);
  },
  load(url, contexto, seguir) {
    if (url.startsWith("casca:")) return { format: "module", source: cascas[url.slice(6)] || "", shortCircuit: true };
    return { ...seguir(url, contexto), format: "module" };
  },
});

const elementos = new Map();
let dialogos = [];
function elemento() {
  const e = { hidden: false, textContent: "", dataset: {}, children: [], ouvintes: {},
    addEventListener(tipo, f) { this.ouvintes[tipo] = f; }, setAttribute() {}, getAttribute: () => "light",
    append(...f) { this.children.push(...f); }, replaceChildren(...f) { this.children = f; },
    querySelector: (s) => $(s), focus() {}, reset() {}, classList: { toggle() {}, add() {} } };
  return e;
}
const $ = (s) => { if (!elementos.has(s)) elementos.set(s, elemento()); return elementos.get(s); };
let recargas = 0;
globalThis.window = {};
globalThis.document = { documentElement: elemento(), body: elemento(), cookie: "", querySelector: $,
  querySelectorAll: (s) => (s === "dialog[open]" ? dialogos : []), createElement: elemento, addEventListener() {}, removeEventListener() {} };
globalThis.location = { reload: () => { recargas++; } };
globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.MutationObserver = class { observe() {} };
globalThis.FormData = class { get() { return "x"; } };

let conta = { id: "ana", nome: "Ana", papel: "membro" };
let expirada = false;
globalThis.fetch = async (caminho, opcoes) => {
  if (caminho === "/api/v1/sessao") expirada = false;
  const corpo = caminho === "/api/v1/eu" ? { ...conta } : caminho === "/api/v1/operacoes" ? { operacoes: [] } : {};
  return expirada ? { ok: false, status: 401, json: async () => ({ erro: { mensagem: "Sessão expirada." } }) }
    : { ok: true, status: 200, json: async () => corpo };
};

const { app, api } = await import(new URL("base.js", web));
let cargas = 0;
Object.assign(app, { detectarIA: async () => {}, carregarArquivos: async () => { cargas++; }, painelFerramentas() {},
  painelBiblioteca() {}, desenharBarra() {}, desenharVista() {}, vistaExterna: () => false });
const esperar = () => new Promise((r) => setTimeout(r, 20));
await import(new URL("app.js", web));
await esperar();
assert.equal($("#app").hidden, false, "a primeira conta entra direto");

async function expirar() {
  dialogos = [{ fechado: false, close() { this.fechado = true; } }];
  $("#avisos").children = ["Falha ao processar contrato-sigiloso.pdf"];
  expirada = true;
  await assert.rejects(api("GET", "/api/v1/arquivos"));
}
const entrar = () => $("#form-login").ouvintes.submit({ preventDefault() {}, target: $("#form-login") });

await expirar();
assert.equal($("#app").hidden, true);
assert.equal($("#tela-login").hidden, false);
assert.ok(dialogos[0].fechado, "diálogo aberto continua por cima da tela de login");
assert.deepEqual($("#avisos").children, [], "avisos com nomes de arquivo continuam na tela de login");
assert.equal($("#avisos").hidden, true, "aviso atrasado apareceria sobre a tela de login");

await entrar(); // a mesma pessoa continua de onde estava
assert.equal(recargas, 0);
assert.equal($("#app").hidden, false);
assert.equal($("#avisos").hidden, false);

await expirar();
conta = { id: "bia", nome: "Bia", papel: "membro" };
const antes = cargas;
await entrar();
assert.equal(recargas, 1, "outra conta na mesma aba precisa recarregar a página");
assert.equal($("#app").hidden, true, "o estado da conta anterior não pode ser mostrado");
assert.equal(cargas, antes);
process.exit(0);
"""


def test_sessao_expirada_nao_passa_estado_para_outra_conta():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node não encontrado")
    r = subprocess.run([node, "--input-type=module", "-e", ROTEIRO, WEB.as_uri() + "/"],
                       capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, r.stderr
