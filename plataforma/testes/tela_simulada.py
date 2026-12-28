"""Navegador de mentira para os testes da tela: executa o JavaScript de verdade no Node, com um DOM mínimo.

A aparência é conferida no navegador; aqui, o que a tela diz e o que ela manda ao servidor."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"

PREPARO = r"""
import assert from "node:assert/strict";
const web = process.argv[1];
/** Seletores simples: marca, #id, .classe, [atributo="valor"], :checked, :not(...) e um dentro do outro. */
const PEDACO = /:not\(([^)]*)\)|:checked|\[([\w-]+)="?([^\]"]*)"?\]|([#.]?)([\w-]+)/g;
const eh = (no, s) => [...s.matchAll(PEDACO)].every(([tudo, menos, atributo, valor, tipo, nome]) => (menos != null ? !eh(no, menos)
  : tudo === ":checked" ? !!no.checked : atributo ? no.getAttribute(atributo) === valor
  : tipo === "#" ? no.id === nome : tipo === "." ? no.className.split(" ").includes(nome) : no.tag === nome));
function casa(no, partes) {
  if (!eh(no, partes.at(-1))) return false;
  if (partes.length === 1) return true;
  for (let x = no.pai; x; x = x.pai) if (casa(x, partes.slice(0, -1))) return true;
  return false;
}
class No {
  constructor(tag, texto) { Object.assign(this, { tag, t: texto, filhos: [], atributos: {}, dataset: {}, style: {}, ouvintes: {}, className: "", value: "" });
    this.classList = { add() {}, remove() {}, toggle() {} }; }
  append(...xs) { for (const x of xs) { const n = typeof x === "string" ? new No("#texto", x) : x; n.remove(); n.pai = this; this.filhos.push(n); } }
  prepend(...xs) { const antes = this.filhos; this.filhos = []; this.append(...xs); this.filhos.push(...antes); }
  replaceChildren(...xs) { this.filhos = []; this.append(...xs); }
  set textContent(v) { this.replaceChildren(String(v)); }
  get textContent() { return this.t ?? this.filhos.map((x) => x.textContent).join(""); }
  get childElementCount() { return this.filhos.length; }
  get options() { return this.todos("option"); }
  get selectedOptions() { return this.options.filter((o) => o.value === this.value); }
  setAttribute(k, v) { this.atributos[k] = String(v); if (["id", "value", "type", "min", "max"].includes(k)) this[k] = String(v); if (k === "disabled") this.disabled = true; }
  getAttribute(k) { return this.atributos[k] ?? null; }
  removeAttribute(k) { delete this.atributos[k]; }
  addEventListener(tipo, f) { (this.ouvintes[tipo] ||= []).push(f); }
  disparar(tipo) { return Promise.all((this.ouvintes[tipo] || []).map((f) => f({ target: this }))); }
  todos(tag) { return this.filhos.flatMap((x) => [x, ...x.todos()]).filter((x) => !tag || x.tag === tag); }
  querySelector(s) { return this.querySelectorAll(s)[0] || null; }
  querySelectorAll(s) { return this.todos().filter((x) => x.tag !== "#texto" && s.split(",").some((um) => casa(x, um.trim().split(/\s+/)))); }
  contains(x) { return x === this || this.todos().includes(x); }
  remove() { if (this.pai) this.pai.filhos = this.pai.filhos.filter((x) => x !== this); }
  showModal() { this.open = true; }
  focus() { document.activeElement = this; }
  close() { this.open = false; this.disparar("close"); }
}
const avisos = new No("div"), corpo = new No("body");
globalThis.document = { createElement: (t) => new No(t), createElementNS: (_, t) => new No(t), querySelector: (s) => (s === "#avisos" ? avisos : null), querySelectorAll: (s) => (s === "dialog[open]" ? corpo.todos("dialog").filter((d) => d.open) : []),
  getElementById: (id) => corpo.todos().find((x) => x.id === id) || null,
  documentElement: new No("html"), body: corpo, cookie: "", addEventListener() {} };
globalThis.window = { addEventListener() {}, removeEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }), devicePixelRatio: 1 };
globalThis.localStorage = { getItem: () => null, setItem() {} };
let copiado = "";
Object.defineProperty(globalThis, "navigator", { value: { clipboard: { writeText: async (t) => { copiado = t; } } }, configurable: true });
const respostas = {};
globalThis.fetch = async (caminho) => (caminho in respostas ? { ok: true, status: 200, json: async () => respostas[caminho] } : { ok: false, status: 404, json: async () => null });
const esperar = () => new Promise((r) => setTimeout(r, 10));
const base = await import(new URL("base.js", web));
const botaoDe = (no, texto) => no.todos("button").find((b) => b.textContent === texto);
"""


def executar(roteiro: str, *dados) -> None:
    """Roda o roteiro no Node. Os dados chegam em `process.argv[2]` em diante, em JSON."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node não encontrado")
    r = subprocess.run([node, "--input-type=module", "-e", PREPARO + roteiro + "\nprocess.exit(0);", WEB.as_uri() + "/", *map(json.dumps, dados)],
                       capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, r.stderr
