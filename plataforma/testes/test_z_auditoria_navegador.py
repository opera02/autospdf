"""Auditoria do front-end: sessão expirada não deixa o conteúdo de uma conta para a próxima na mesma aba, e o F5 mantém a
pessoa onde estava sem gravar nomes no navegador.

Executa app.js e base.js de verdade no Node, com um DOM mínimo simulado; os demais módulos viram cascas vazias."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"

PREPARO = r"""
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
const naJanela = {};
globalThis.window = { addEventListener(tipo, f) { naJanela[tipo] = f; } };
const guardado = new Map(JSON.parse(process.argv[2] || "[]"));
globalThis.sessionStorage = { getItem: (k) => guardado.get(k) ?? null, setItem: (k, v) => guardado.set(k, v), removeItem: (k) => guardado.delete(k) };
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
  const corpo = caminho === "/api/v1/eu" ? { ...conta } : caminho === "/api/v1/operacoes" ? { operacoes: [] }
    : caminho === "/api/v1/arquivos/resumo" ? { meus: 3, compartilhados: 1, pastas: [{ pasta: "/Outra" }, { pasta: "/Cliente Sigiloso" }],
      donos: [{ id: "bia", nome: "Bia Sigilosa" }] } : {};
  return expirada ? { ok: false, status: 401, json: async () => ({ erro: { mensagem: "Sessão expirada." } }) }
    : { ok: true, status: 200, json: async () => corpo };
};

const { app, api, estado } = await import(new URL("base.js", web));
let cargas = 0, naCarga = null, subpaginas = { conta: "perfil" }, leitura = null;
const desenhadas = [];
Object.assign(app, { detectarIA: async () => {}, retomarTransferencias() {}, painelFerramentas() { desenhadas.push("ferramentas"); }, painelBiblioteca() { desenhadas.push("biblioteca"); },
  secaoConta() { desenhadas.push("conta:" + subpaginas.conta); }, secaoAdmin() { desenhadas.push("admin"); },
  carregarArquivos: async () => { cargas++; naCarga = { escopo: estado.escopo, pasta: estado.pasta, dono: estado.dono, selecao: estado.selecao.map((s) => s.documento_id), ativo: estado.ativo }; },
  subpaginas: (novas) => { if (novas) subpaginas = novas; return subpaginas; }, leitura: (nova) => { if (nova) leitura = nova; return leitura; },
  listarPastas: () => estado.resumo.pastas.map((x) => x.pasta), desenharBarra() {}, desenharVista() {}, vistaExterna: () => false });
const esperar = () => new Promise((r) => setTimeout(r, 20));
const guardada = () => guardado.get("autospdf.posicao");
"""

ROTEIRO = PREPARO + r"""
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
naJanela.pagehide();
assert.equal(guardada(), undefined, "a posição de Ana não pode ser gravada como se fosse de Bia");
process.exit(0);
"""

# Primeira carga: a pessoa anda pela tela e aperta F5. O que foi gravado sai na última linha e entra na segunda carga.
ANTES_DO_F5 = PREPARO + r"""
await import(new URL("app.js", web));
await esperar();
app.ir("arquivos");
Object.assign(estado, { pasta: "/Cliente Sigiloso", vista: "visualizador", ativo: "doc-2", filtroNome: "peticao sigilosa",
  selecao: [{ documento_id: "doc-1", nome: "contrato-sigiloso.pdf" }, { documento_id: "doc-2", nome: "b.pdf" }] });
subpaginas = { conta: "chaves" }; leitura = { pagina: 7, zoom: 1.5 };
$("#app").dataset.area = "bancada";
naJanela.pagehide();
assert.ok(guardada(), "nada foi gravado antes de recarregar");
assert.doesNotMatch(guardada(), /sigilos/i, "nome de arquivo, pasta ou busca gravado no navegador");
console.log(JSON.stringify([...guardado]));
process.exit(0);
"""

DEPOIS_DO_F5 = PREPARO + r"""
await import(new URL("app.js", web));
await esperar();
assert.deepEqual(naCarga, { escopo: "meus", pasta: "/Cliente Sigiloso", dono: null, selecao: ["doc-1", "doc-2"], ativo: "doc-2" });
assert.equal(estado.secao, "arquivos");
assert.equal(estado.vista, "visualizador");
assert.deepEqual(leitura, { pagina: 7, zoom: 1.5 });
assert.equal(subpaginas.conta, "chaves");
assert.equal($("#app").dataset.area, "bancada");
assert.equal(desenhadas.at(-1), "biblioteca");
await app.sair();
assert.equal(recargas, 1);
naJanela.pagehide();
assert.equal(guardada(), undefined, "quem sai não deixa a posição para trás");
process.exit(0);
"""

NAO_RESTAURA = PREPARO + r"""
await import(new URL("app.js", web));
await esperar();
assert.equal(estado.secao, "ferramentas");
assert.deepEqual(naCarga, { escopo: "todos", pasta: null, dono: null, selecao: [], ativo: null });
assert.equal(desenhadas.at(-1), "ferramentas");
process.exit(0);
"""


def _node(roteiro: str, guardado: str = "[]") -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node não encontrado")
    r = subprocess.run([node, "--input-type=module", "-e", roteiro, WEB.as_uri() + "/", guardado],
                       capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_sessao_expirada_nao_passa_estado_para_outra_conta():
    _node(ROTEIRO)


def test_f5_mantem_a_pagina_sem_gravar_nomes():
    _node(DEPOIS_DO_F5, _node(ANTES_DO_F5))


@pytest.mark.parametrize("posicao", [
    {"conta": "bia", "secao": "arquivos", "selecao": ["doc-1"], "ativo": "doc-1"},      # a conta anterior nesta aba
    {"conta": "ana", "secao": "admin"},                                                  # deixou de ser administradora
    {"conta": "ana", "secao": "que-nao-existe", "selecao": "x"},                         # gravada por outra versão
])
def test_f5_nao_restaura_o_que_nao_vale_mais(posicao):
    _node(NAO_RESTAURA, json.dumps([["autospdf.posicao", json.dumps(posicao)]]))


def test_posicao_ilegivel_nao_impede_a_entrada():
    _node(NAO_RESTAURA, json.dumps([["autospdf.posicao", "{quebrado"]]))
