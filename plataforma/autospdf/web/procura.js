// Procurar no texto do PDF aberto: a faixa com o campo, "3 de 17", anterior, próxima e fechar. O termo é sigiloso: vai no corpo do
// pedido e fica só na memória desta página.

import { api, botao, el, plural } from "./base.js";
import { icone } from "./icones.js";

export const MAXIMO = 1000;
const mil = (n) => n.toLocaleString("pt-BR");

/**
 * `paginaAtual()`: por onde começar. `aoMarcar()`: as ocorrências mudaram. `aoIr(o)`: levar a pessoa a esta. `ocr`: abre o OCR deste
 * arquivo, ou null se ele não está disponível. `acoes`: [{ rotulo, icone, umaSo, agir(ocorrência ou termo, ignorouAcentos) }]: o que fazer com o que
 * foi achado; `agir` devolve o que dizer. É também o caminho de quem usa só o teclado.
 */
export function criarProcura({ versaoId, paginaAtual, aoMarcar, aoIr, aoFechar, ocr, acoes = [] }) {
  const eu = { ocorrencias: [], atual: -1, no: null, focar, fechar, andar };
  let termo = "", vez = 0, andando = false, semAcentos = true;

  const campo = el("input", { type: "text", maxlength: "200", autocomplete: "off", spellcheck: "false", enterkeyhint: "search", placeholder: "Procurar no texto",
    "aria-label": "Procurar no texto do arquivo" });
  const conta = el("span", { class: "procura-conta", role: "status" });
  const nota = el("p", { class: "procura-nota", role: "status", hidden: true });
  const setas = [botao("Ocorrência anterior", { icone: "cima", soIcone: true, classe: "fantasma", desativado: true, titulo: "Ocorrência anterior (Shift+Enter)",
    onclick: () => andar(-1) }),
    botao("Próxima ocorrência", { icone: "baixo", soIcone: true, classe: "fantasma", desativado: true, titulo: "Próxima ocorrência (Enter)", onclick: () => andar(1) })];
  const recado = el("p", { class: "procura-nota", role: "status", hidden: true });
  const botoes = acoes.map((a) => botao(a.rotulo, { icone: a.icone, classe: "secundario pequeno", onclick: () => {
    const o = eu.ocorrencias[eu.atual];
    if (o) contar(a.umaSo && !o.retangulos.length ? "O lugar desta ocorrência na página não foi achado, e não dá para marcar só ela." : a.agir(a.umaSo ? o : termo, semAcentos));
  } }));
  const usar = el("div", { class: "faixa-linha acoes-trecho", role: "group", "aria-label": "O que fazer com o que foi achado", hidden: true }, botoes);
  eu.no = el("div", { class: "faixa-procura", role: "search" }, el("div", { class: "campo-busca" }, icone("busca", 16), campo),
    botao("Procurar", { classe: "secundario", onclick: () => enviar(1) }), conta, setas,
    botao("Fechar a procura", { icone: "fechar", soIcone: true, classe: "fantasma", titulo: "Fechar a procura (Esc)", onclick: () => fechar() }), nota, usar, recado);
  campo.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter" || ev.isComposing) return;
    ev.preventDefault();
    enviar(ev.shiftKey ? -1 : 1);
  });

  const limpo = () => campo.value.trim().replace(/\s+/g, " ");
  function enviar(sentido) {
    const novo = limpo();
    if (!novo) { limpar(); campo.focus(); return null; }
    if (novo !== termo) return procurar(novo);
    andar(sentido);
    return null;
  }

  function mostrar() {
    const n = eu.ocorrencias.length;
    conta.textContent = n ? `${mil(eu.atual + 1)} de ${mil(n)}${andando ? "…" : ""}` : "";
    for (const b of setas) b.disabled = !n;
    usar.hidden = !n || !acoes.length;
  }
  function contar(texto) { recado.hidden = !texto; recado.replaceChildren(texto || ""); }
  function dizer(texto, comOcr = false) {
    nota.hidden = !texto;
    nota.replaceChildren(texto);
    if (texto && comOcr && ocr) nota.append(" ", botao("Fazer o OCR", { classe: "secundario pequeno", onclick: ocr }));
  }
  function limpar() {
    vez++; andando = false; termo = "";
    eu.ocorrencias = []; eu.atual = -1;
    mostrar(); dizer(""); contar(""); aoMarcar();
  }
  function irPara(i) { eu.atual = i; mostrar(); contar(""); aoMarcar(); aoIr(eu.ocorrencias[i]); }

  async function procurar(novo) {
    limpar();
    termo = novo; andando = true;
    const minha = vez, inicio = paginaAtual();
    let de = 1, semTexto = 0, lidas = 0, acentos = true, cortou = false, erro = null;
    dizer("Procurando…");
    while (de) {
      let r;
      try { r = await api("POST", `/api/v1/versoes/${versaoId}/buscar`, { termo, a_partir_de: de }); }
      catch (e) { if (minha === vez) erro = e; break; }
      if (minha !== vez) return;   // outra procura, ou a faixa fechou
      eu.ocorrencias.push(...r.ocorrencias);
      lidas += r.ate - r.de + 1; semTexto += r.sem_texto || 0; acentos &&= r.acentos;
      cortou = !r.completa || eu.ocorrencias.length > MAXIMO;
      eu.ocorrencias.length = Math.min(eu.ocorrencias.length, MAXIMO);
      de = cortou ? null : r.proxima;
      if (eu.atual < 0) { const i = eu.ocorrencias.findIndex((o) => o.pagina >= inicio); if (i >= 0) irPara(i); }
      aoMarcar(); mostrar();
      if (de) dizer(`Procurando… página ${mil(de)} de ${mil(r.paginas)}.`);
    }
    if (minha !== vez) return;
    andando = false; semAcentos = acentos;
    if (eu.atual < 0 && eu.ocorrencias.length) irPara(0);
    mostrar();
    if (erro) { const onde = lidas ? `A procura parou na página ${mil(lidas)}. ` : ""; termo = ""; dizer(onde + erro.message); return; }   // Enter tenta de novo
    const avisos = [];
    if (!eu.ocorrencias.length) avisos.push(semTexto && semTexto === lidas ? "Este PDF não tem texto para procurar: as páginas são só imagem." : "Nada encontrado.");
    if (cortou) avisos.push(`Há mais ocorrências. Aqui estão as primeiras ${mil(eu.ocorrencias.length)}.`);
    const semMarca = eu.ocorrencias.filter((o) => !o.retangulos.length).length;
    if (semMarca) avisos.push(`${plural(semMarca, "ocorrência está", "ocorrências estão")} sem marca: a página é a certa, mas o lugar nela não foi achado.`);
    if (semTexto && semTexto !== lidas) avisos.push(`${plural(semTexto, "página só com imagem ficou", "páginas só com imagem ficaram")} de fora.`);
    if (!acentos && !(semTexto && semTexto === lidas)) avisos.push("Neste arquivo a procura diferencia os acentos.");
    dizer(avisos.join(" "), !!semTexto);
  }

  function andar(d) {
    const n = eu.ocorrencias.length;
    if (n) irPara((eu.atual + d + n) % n);
  }
  function focar() { campo.focus(); if (campo.select) campo.select(); }
  function fechar() { limpar(); aoFechar(); }
  return eu;
}
