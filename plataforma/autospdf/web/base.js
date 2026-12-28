// Utilitários compartilhados: estado, criação de elementos, chamadas à API, avisos e diálogos.
// Regra de segurança: todo texto vindo do servidor (nomes de arquivo, mensagens) entra no DOM via textContent.

import { icone } from "./icones.js";
import { tamanho } from "./partes.js";
export { tamanho };

/** Motivo para não usar as áreas desenhadas no arquivo selecionado, ou "" se elas são dele e da mesma versão. */
export function recusaDasAreas(areas, selecionado, quais) {
  if (!selecionado) return "";
  if (areas.regioesDoc && areas.regioesDoc !== selecionado.documento_id) return `${quais} foram desenhados em outro arquivo. Desenhe no arquivo selecionado.`;
  if (areas.regioesVersao && areas.regioesVersao !== selecionado.versao_id) return `${quais} foram desenhados em outra versão deste arquivo. Desenhe na versão atual.`;
  return "";
}

export const estado = {
  eu: null,
  operacoes: [],
  arquivos: [],        // itens já carregados da consulta atual (escopo, pasta, dono e nome), na ordem do servidor
  listaDe: null,       // consulta a que `arquivos` responde (null = nenhuma)
  total: 0,            // quantos arquivos a consulta tem no servidor, carregados ou não
  proximo: null,       // cursor da página seguinte (null = veio tudo)
  resumo: { meus: 0, compartilhados: 0, pastas: [], donos: [] }, // contagens do acervo inteiro
  disponiveis: new Map(), // documento_id -> registro que o servidor confirmou, dentro ou fora da lista atual
  conhecidos: new Map(), // documento_id -> último registro visto (para nomes em resultados)
  escopo: "todos",
  ordem: "recentes",   // ordem da lista (bancada.js)
  modo: "grade",       // lista em grade ou em linhas
  pasta: null,         // filtro de pasta (null = todas)
  dono: null,          // filtro de dono ({ id, nome }) em "Compartilhados comigo"
  filtroNome: "",
  selecao: [],         // [{ versao_id, documento_id, nome, assinado, paginas }] na ordem escolhida
  ativo: null,         // documento_id do arquivo aberto no visualizador / editor de páginas
  secao: "ferramentas",
  vista: "arquivos",   // arquivos | visualizador | paginas | nextcloud | nuvem-google | nuvem-microsoft
  ferramenta: null,    // id da operação aberta no painel
  regioes: [],         // regiões desenhadas para "tarjar_regioes"
  gaveta: null,        // documento_id aberto na gaveta de detalhes
  diretorio: null,
  recursos: {},        // detecção de recursos do servidor: nome -> true | false
  nextcloud: null,
  nuvens: [],          // Google Drive e Microsoft habilitados neste servidor (nuvens.js)
};

/** Registro de funções públicas entre módulos (evita dependências circulares). */
export const app = {};

export const $ = (s, raiz = document) => raiz.querySelector(s);

export function el(tag, props = {}, ...filhos) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === false || v == null) continue;
    if (k === "class") e.className = v;
    else if (k === "texto") e.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") e.addEventListener(k.slice(2), v);
    else if (k === "dados") for (const [dk, dv] of Object.entries(v)) e.dataset[dk] = dv;
    else if (v === true) e.setAttribute(k, "");
    else e.setAttribute(k, v);
  }
  for (const f of filhos.flat()) if (f != null && f !== false) e.append(f);
  return e;
}

/** Botão com ícone. `rotulo` vira texto visível (ou só aria-label, se `soIcone`). */
export function botao(rotulo, { icone: ic, classe = "", soIcone = false, onclick, tipo = "button", desativado = false, titulo, ...resto } = {}) {
  const b = el("button", { type: tipo, class: ("botao " + classe + (soIcone ? " so-icone" : "")).trim(), onclick, disabled: desativado,
    title: titulo || (soIcone ? rotulo : null), "aria-label": soIcone ? rotulo : null, ...resto });
  if (ic) b.append(icone(ic, soIcone ? 18 : 16));
  if (!soIcone) b.append(el("span", { texto: rotulo }));
  return b;
}

/** Religa o botão que ficou desativado durante um pedido. Desativado, ele larga o foco do teclado: volta a ele, se a pessoa não foi para outro lugar. */
export function reativar(b) {
  b.disabled = false;
  if (document.activeElement === document.body) b.focus();
}

export function cookie(nome) {
  const m = document.cookie.split("; ").find((c) => c.startsWith(nome + "="));
  return m ? decodeURIComponent(m.slice(nome.length + 1)) : "";
}

export function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

// Enquanto a conta tiver `deve_trocar_senha`, o servidor responde 403 com este código em quase todas as rotas.
const CODIGO_TROCA_SENHA = "troca_senha_obrigatoria";

/**
 * Chamada à API. Envia X-CSRF-Token em todo método que não seja GET. Lança Error com
 * .status, .codigo, .dados e .indisponivel (rota inexistente no servidor: recurso ainda não implantado).
 */
export async function api(metodo, caminho, corpo) {
  const opcoes = { method: metodo, headers: {}, credentials: "same-origin" };
  if (metodo !== "GET") opcoes.headers["X-CSRF-Token"] = cookie("autospdf_csrf");
  if (corpo instanceof FormData) opcoes.body = corpo;
  else if (corpo !== undefined) { opcoes.body = JSON.stringify(corpo); opcoes.headers["Content-Type"] = "application/json"; }
  let r;
  try { r = await fetch(caminho, opcoes); }
  catch { const e = new Error("Sem conexão com o servidor. Verifique a rede e tente de novo."); e.status = 0; throw e; }
  let dados = null;
  try { dados = await r.json(); } catch { dados = null; }
  if (!r.ok) {
    const info = dados && dados.erro;
    const erro = new Error((info && info.mensagem) || (r.status === 404 || r.status === 405 ? "Recurso indisponível neste servidor." : `Falha (${r.status}).`));
    erro.status = r.status; erro.codigo = info && info.codigo; erro.dados = info || null;
    erro.indisponivel = (r.status === 404 || r.status === 405) && !info;
    if (r.status === 401 && caminho !== "/api/v1/sessao" && app.mostrarLogin) app.mostrarLogin();
    if (erro.codigo === CODIGO_TROCA_SENHA && app.exigirTrocaSenha) app.exigirTrocaSenha(erro.message);
    throw erro;
  }
  return dados;
}

/** Detecta se um recurso opcional do servidor existe (memoriza o resultado). */
export async function recurso(nome, testar) {
  if (nome in estado.recursos) return estado.recursos[nome];
  try { await testar(); estado.recursos[nome] = true; }
  catch (e) { if (e.indisponivel) estado.recursos[nome] = false; else return null; }
  return estado.recursos[nome];
}

// ------------------------------------------------------------------ formatação
export const quando = (iso) => (iso ? new Date(iso).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" }) : "");
/** A página `n` está em “1,3-5”, “8-”, “pares”, “ímpares” ou “todas” (“all”, no servidor)? O texto pela metade, enquanto a pessoa digita, não marca nada. */
export function paginaPedida(texto, n) {
  return String(texto).toLowerCase().split(",").some((x) => {
    const p = x.trim();
    if (p === "all" || p === "todas") return true;
    if (p === "pares") return n % 2 === 0;
    if (/^[ií]mpares$/.test(p)) return n % 2 === 1;
    const m = p.match(/^(\d+)\s*(-\s*(\d+)?)?$/);
    return !!m && n >= Number(m[1]) && n <= (m[3] ? Number(m[3]) : m[2] ? Infinity : Number(m[1]));
  });
}

export const plural = (n, um, varios) => `${Number(n).toLocaleString("pt-BR")} ${n === 1 ? um : varios}`;

export const ROTULO_VERIF = { sem_indicios: "Sem indícios", indicios: "Indícios de falha", inconclusiva: "Inconclusiva", nao_verificada: "Não verificada" };
export const DESCRICAO_VERIF = {
  sem_indicios: "Verificação de tarjas concluída sem indícios de falha.",
  indicios: "Foram encontrados possíveis problemas de tarja. Revise antes de compartilhar.",
  inconclusiva: "A verificação não pôde concluir; a liberação automática fica bloqueada.",
  nao_verificada: "A versão atual ainda não passou pela verificação de tarjas.",
};

export function seloVerificacao(v, curto = false) {
  const e = v ? v.estado : "nao_verificada";
  const s = el("span", { class: "selo selo-" + e, title: (v && v.motivo) || DESCRICAO_VERIF[e] || "" });
  s.append(icone(e === "sem_indicios" ? "escudo-check" : e === "nao_verificada" ? "escudo" : "alerta", 12),
    el("span", { texto: curto ? ({ sem_indicios: "Verificado", indicios: "Indícios", inconclusiva: "Inconclusiva", nao_verificada: "Não verificado" }[e] || e) : (ROTULO_VERIF[e] || e) }));
  return s;
}
export function seloAssinado() {
  const s = el("span", { class: "selo selo-assinado", title: "Parece ter assinatura digital. Operações que alteram o conteúdo invalidam a assinatura." });
  s.append(icone("assinatura", 12), el("span", { texto: "Assinado" }));
  return s;
}

// ------------------------------------------------------------------ carregando
/** Espaço reservado com o formato do que vem ("cartoes" ou "linhas"). Só aparece se a resposta demorar (estilo.css). */
export function esqueleto(tipo = "linhas", quantos = tipo === "cartoes" ? 8 : 5) {
  const traco = () => el("span", { class: "esqueleto-traco" });
  const itens = Array.from({ length: quantos }, () => (tipo === "cartoes" ? el("div", { class: "esqueleto-cartao" }, traco(), traco(), traco()) : traco()));
  return el("div", { class: "esqueleto", "aria-busy": "true" }, el("span", { class: "sr-only", texto: "Carregando…" }),
    el("div", { class: "esqueleto-" + tipo, "aria-hidden": "true" }, itens));
}

// ------------------------------------------------------------------ avisos (toasts)
export function avisar(texto, tipo = "info", { duracao = 6000 } = {}) {
  const area = $("#avisos");
  const t = el("div", { class: "aviso-flutuante aviso-" + tipo, role: tipo === "erro" ? "alert" : null });
  t.append(icone(tipo === "erro" ? "alerta" : tipo === "ok" ? "check" : "info", 16), el("p", { texto }),
    botao("Fechar aviso", { icone: "fechar", soIcone: true, classe: "fantasma pequeno", onclick: () => t.remove() }));
  area.append(t);
  if (duracao) setTimeout(() => t.remove(), duracao);
}

/** A janela aberta fica acima de tudo no navegador, e o que está fora dela não recebe clique: os avisos vão para dentro da última que abriu. */
function levarAvisos() { ([...document.querySelectorAll("dialog[open]")].at(-1) || document.body).append($("#avisos")); }

// ------------------------------------------------------------------ diálogos
/**
 * Abre um <dialog> modal genérico. `montar(corpo, fechar)` preenche o conteúdo.
 * Retorna uma Promise resolvida com o valor passado a `fechar(valor)` (ou null ao cancelar).
 */
export function dialogo(titulo, montarCorpo, { largo = false, rotuloFechar = "Fechar" } = {}) {
  return new Promise((resolver) => {
    const d = el("dialog", { class: "dialogo" + (largo ? " dialogo-largo" : ""), "aria-labelledby": "dlg-t-" + Date.now() });
    const h = el("h2", { id: d.getAttribute("aria-labelledby"), texto: titulo });
    let valor = null;
    const fechar = (v = null) => { valor = v; d.close(); };
    const corpo = el("div", { class: "dialogo-corpo" });
    d.append(el("div", { class: "dialogo-cabecalho" }, h, botao(rotuloFechar, { icone: "fechar", soIcone: true, classe: "fantasma", onclick: () => fechar(null) })), corpo);
    d.addEventListener("close", () => { levarAvisos(); d.remove(); resolver(valor); });
    document.body.append(d);
    montarCorpo(corpo, fechar);
    d.showModal();
    levarAvisos();
  });
}

/** Confirmação explícita: exige marcar a caixa antes de liberar o botão de ação. */
export function confirmarExplicito({ titulo, mensagem, caixa, acao, perigo = false, extra }) {
  return dialogo(titulo, (corpo, fechar) => {
    const marcado = el("input", { type: "checkbox", id: "conf-" + Date.now() });
    const ok = botao(acao, { classe: perigo ? "perigo" : "primario", desativado: true, onclick: () => fechar(true) });
    marcado.addEventListener("change", () => { ok.disabled = !marcado.checked; });
    corpo.append(el("p", { class: "texto-dialogo", texto: mensagem }));
    if (extra) corpo.append(extra);
    corpo.append(el("label", { class: "caixa-confirmacao", for: marcado.id }, marcado, el("span", { texto: caixa })),
      el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(false) }), ok));
  });
}

/** Mostra os riscos e a declaração que o servidor mandou. Devolve o aceite da pessoa, ou null. */
export async function pedirAceite(nome, risco, mensagem = `“${nome}” foi recusado por segurança. Leia antes de decidir:`) {
  const aceitou = await confirmarExplicito({ titulo: risco.titulo, mensagem,
    extra: el("ul", { class: "lista-riscos" }, risco.pontos.map((p) => el("li", { texto: p }))), caixa: risco.declaracao, acao: risco.acao, perigo: true });
  return aceitou ? risco.aceite : null;
}

/**
 * Chama `enviar()`; se o servidor recusar por risco (409 risco_requer_aceite), mostra os riscos e a declaração que ele mandou
 * e só repete com o aceite da pessoa. Vale para um arquivo por vez: nada fica guardado. Devolve null se a pessoa desistir.
 */
export async function comAceiteDeRiscos(nome, enviar, mensagem) {
  try { return await enviar(); }
  catch (e) {
    const risco = e.codigo === "risco_requer_aceite" && e.dados && e.dados.risco;
    if (!risco) throw e;
    const aceite = await pedirAceite(nome, risco, mensagem);
    return aceite ? enviar(aceite) : null;
  }
}

export async function copiar(texto, rotulo = "Copiado.", duracao = 2500) {
  try { await navigator.clipboard.writeText(texto); avisar(rotulo, "ok", { duracao }); }
  catch { avisar("Não foi possível copiar automaticamente. Selecione o texto e copie manualmente.", "erro"); }
}

const DEMORA_A_COMECAR = 100 * 1024 * 1024;   // o servidor confere o arquivo inteiro antes do primeiro byte

/**
 * Baixa uma resposta da API como arquivo, só com o ID na URL. Quem grava é o navegador, direto no disco e com o andamento dele:
 * o arquivo não passa pela memória da página. A pergunta antes traz a recusa como mensagem. O nome que vale é o do servidor.
 */
export async function baixarComo(caminho, nomePadrao) {
  const pode = await api("GET", `${caminho}${caminho.includes("?") ? "&" : "?"}conferir=true`);
  const a = el("a", { href: caminho, download: nomePadrao, class: "oculto" });
  document.body.append(a); a.click(); a.remove();
  if (pode.tamanho > DEMORA_A_COMECAR) avisar("Preparando o arquivo. O download começa em instantes, e o andamento aparece no navegador.", "info");
}

/** O resultado guardado (arquivo exportado ou relatório) ainda pode ser baixado? Depois do prazo de retenção, não. */
export const resultadoDisponivel = (t) => !!(t && t.estado === "concluido" && t.resultado && !t.resultado.expirado_em);

/** Baixa o arquivo exportado por um trabalho (saída "arquivo"); só quem pediu o trabalho pode baixar. */
export function baixarResultado(t) {
  const arq = (t.resultado && t.resultado.arquivo) || {};
  return baixarComo(`/api/v1/trabalhos/${t.id}/arquivo`, arq.nome || "resultado");
}

const TIPOS_ARQUIVO = {
  "application/zip": ["ZIP", "zip"], "application/x-zip-compressed": ["ZIP", "zip"],
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ["Word (DOCX)", "documento-word"],
  "application/vnd.oasis.opendocument.text": ["OpenDocument (ODT)", "documento-word"],
  "text/plain": ["Texto", "texto"], "application/rtf": ["RTF", "texto"], "text/rtf": ["RTF", "texto"],
  "text/markdown": ["Markdown", "markdown"], "image/png": ["Imagem PNG", "imagem"], "image/jpeg": ["Imagem JPEG", "imagem"], "image/tiff": ["Imagem TIFF", "imagem"],
  "application/pdf": ["PDF", "pdf"], "text/csv": ["Planilha (CSV)", "planilha"],
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ["Excel (XLSX)", "planilha"],
  "application/vnd.openxmlformats-officedocument.presentationml.presentation": ["PowerPoint (PPTX)", "apresentacao"],
  "text/html": ["Página HTML", "codigo"], "application/xml": ["XML", "codigo-arquivo"], "application/epub+zip": ["Livro digital (EPUB)", "livro"],
  "application/vnd.comicbook+zip": ["Imagens em CBZ", "quadrinhos"],
};
/** [rótulo legível, ícone] para um tipo MIME. */
export function tipoArquivo(mime) {
  const base = String(mime || "").split(";")[0].trim().toLowerCase();
  return TIPOS_ARQUIVO[base] || [base || "Arquivo", "arquivos"];
}

// ------------------------------------------------------------------ menu suspenso (popover)
let menuAberto = null;

function fecharMenu(devolverFoco = true) {
  if (!menuAberto) return;
  const { menu, ancora, limpar } = menuAberto;
  menuAberto = null;
  limpar();
  menu.remove();
  ancora.setAttribute("aria-expanded", "false");
  if (devolverFoco && ancora.isConnected) ancora.focus();
}
export { fecharMenu };

/**
 * Abre um menu de ações junto a `ancora` (botão com aria-haspopup="menu").
 * `itens`: [{ rotulo, icone, acao, perigo }] ou "-" para separador. Teclado: setas, Home/End, Esc, Tab.
 */
export function abrirMenu(ancora, itens, { rotulo = "Ações" } = {}) {
  if (menuAberto && menuAberto.ancora === ancora) { fecharMenu(); return; }
  fecharMenu(false);
  const menu = el("div", { class: "menu-suspenso", role: "menu", "aria-label": rotulo, tabindex: "-1" });
  const botoes = [];
  for (const it of itens) {
    if (it === "-") { menu.append(el("div", { class: "menu-separador", role: "separator" })); continue; }
    if (!it) continue;
    const b = el("button", { type: "button", role: "menuitem", tabindex: "-1", class: "menu-item" + (it.perigo ? " perigo" : ""),
      onclick: () => { fecharMenu(false); it.acao(); } }, icone(it.icone || "arquivos", 16), el("span", { texto: it.rotulo }));
    botoes.push(b); menu.append(b);
  }
  document.body.append(menu);
  // Posição: abaixo da âncora, alinhado à direita; sobe ou desloca se faltar espaço na janela.
  const r = ancora.getBoundingClientRect();
  const m = menu.getBoundingClientRect();
  let top = r.bottom + 4, left = r.right - m.width;
  if (top + m.height > window.innerHeight - 8) top = Math.max(8, r.top - m.height - 4);
  left = Math.min(Math.max(8, left), window.innerWidth - m.width - 8);
  menu.style.top = `${Math.round(top)}px`;
  menu.style.left = `${Math.round(left)}px`;
  ancora.setAttribute("aria-expanded", "true");

  const mover = (delta) => {
    const i = botoes.indexOf(document.activeElement);
    botoes[(i + delta + botoes.length) % botoes.length].focus();
  };
  menu.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowDown") { ev.preventDefault(); mover(1); }
    else if (ev.key === "ArrowUp") { ev.preventDefault(); mover(-1); }
    else if (ev.key === "Home") { ev.preventDefault(); botoes[0].focus(); }
    else if (ev.key === "End") { ev.preventDefault(); botoes[botoes.length - 1].focus(); }
    else if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); fecharMenu(); }
    else if (ev.key === "Tab") { fecharMenu(false); }
  });
  const fora = (ev) => { if (!menu.contains(ev.target) && !ancora.contains(ev.target)) fecharMenu(false); };
  const rolar = (ev) => { if (!menu.contains(ev.target)) fecharMenu(false); };
  const redimensionar = () => fecharMenu(false);
  document.addEventListener("pointerdown", fora, true);
  document.addEventListener("scroll", rolar, true);
  window.addEventListener("resize", redimensionar);
  menuAberto = { menu, ancora, limpar: () => {
    document.removeEventListener("pointerdown", fora, true);
    document.removeEventListener("scroll", rolar, true);
    window.removeEventListener("resize", redimensionar);
  } };
  if (botoes[0]) botoes[0].focus();
}

// ------------------------------------------------------------------ operações e trabalhos
export const operacao = (id) => estado.operacoes.find((o) => o.id === id);
export const nomeOperacao = (id) => (operacao(id) || {}).nome || id;
export const SITUACAO = { pendente: "Na fila", executando: "Processando", concluido: "Concluído", falhou: "Falhou", cancelado: "Cancelado" };

/** Envia a operação e acompanha o trabalho até terminar. `aoMudar(trabalho)` recebe cada atualização. */
export async function executarOperacao(opId, parametros, entradas, { aoMudar, sinal, aceite } = {}) {
  const t = await api("POST", "/api/v1/operacoes/" + opId, { entradas, parametros, chave_idempotencia: uuid(), ...(aceite ? { aceite_riscos: aceite } : {}) });
  if (aoMudar) aoMudar(t);
  return acompanharTrabalho(t.id, { aoMudar, sinal });
}

export async function acompanharTrabalho(id, { aoMudar, sinal } = {}) {
  for (let i = 0; i < 9000; i++) {   // cerca de 6 horas: o OCR de um processo de mil páginas leva quase uma
    const t = await api("GET", "/api/v1/trabalhos/" + id);
    if (aoMudar) aoMudar(t);
    if (["concluido", "falhou", "cancelado"].includes(t.estado)) return t;
    if (sinal && sinal.parar) return t;
    await new Promise((r) => setTimeout(r, i < 10 ? 400 : i < 60 ? 1000 : 2500));
  }
  const e = new Error("O trabalho continua em processamento; acompanhe em Atividade.");
  e.codigo = "demorado"; throw e;
}

/** A cada mudança de fase, traz para a área visível do painel o andamento, a confirmação pedida ou o resultado. */
export function revelarFase(execucao, ...areas) {
  if (!execucao || execucao.faseRevelada === execucao.fase) return;
  execucao.faseRevelada = execucao.fase;
  const alvo = areas.map((a) => a && a.firstElementChild).find(Boolean);
  if (alvo) requestAnimationFrame(() => alvo.scrollIntoView({ block: "nearest" }));
}

// ------------------------------------------------------------------ lotes (mesma operação em vários arquivos)
export const TERMINAIS = ["concluido", "falhou", "cancelado"];
export const MAX_LOTE = 100;

/** Resumo de um lote: contagem por situação (usa `por_estado` do servidor ou conta os trabalhos). */
export function resumoLote(l) {
  const por = { ...(l.por_estado || {}) };
  if (!l.por_estado && Array.isArray(l.trabalhos)) for (const t of l.trabalhos) por[t.estado] = (por[t.estado] || 0) + 1;
  const total = l.total ?? (l.trabalhos || []).length;
  const terminados = TERMINAIS.reduce((n, k) => n + (por[k] || 0), 0);
  return { total, por, terminados, concluidos: por.concluido || 0, falhas: por.falhou || 0, cancelados: por.cancelado || 0, fim: total > 0 && terminados >= total };
}

/**
 * Cria um lote (POST /lotes: tudo ou nada) e acompanha até todos os trabalhos terminarem.
 * `aoMudar(lote)` recebe cada atualização ({lote_id, total, por_estado, trabalhos}).
 */
export async function executarLote(opId, parametros, entradas, { aoMudar, sinal } = {}) {
  const criado = await api("POST", "/api/v1/lotes", { operacao: opId, entradas, parametros });
  let lote = { ...criado, total: criado.total ?? entradas.length };
  if (aoMudar) aoMudar(lote);
  for (let i = 0; i < 2400; i++) {
    if (resumoLote(lote).fim || (sinal && sinal.parar)) return lote;
    await new Promise((r) => setTimeout(r, i < 10 ? 600 : i < 60 ? 1200 : 2500));
    lote = { ...lote, ...(await api("GET", "/api/v1/lotes/" + criado.lote_id)), lote_id: criado.lote_id };
    if (aoMudar) aoMudar(lote);
  }
  const e = new Error("O lote continua em processamento; acompanhe em Atividade.");
  e.codigo = "demorado"; throw e;
}

/** Resultados da conferência ICP-Brasil (ADR 84): rótulo e cor do selo. O problema vem primeiro no resumo. */
export const RESULTADO_ICP = { com_problema: ["Com problema", "selo-indicios"], incompleta: ["Incompleta", "selo-inconclusiva"], outra_cadeia: ["Fora da ICP-Brasil", "selo-inconclusiva"],
  govbr: ["gov.br", "selo-assinado"], icp_brasil: ["ICP-Brasil", "selo-sem_indicios"] };

/** O que a pessoa precisa conferir num resultado, contando os passos de uma automação. */
export function avisosDe(t) {
  const c = (t.resultado || {}).conferencia || {};
  return [c, ...(Array.isArray(c.passos) ? c.passos : [])].flatMap((x) => x.avisos || []);
}

/** Trabalho concluído cujo resultado pede atenção: “Concluído” sozinho pareceria um bom resultado. */
export function pedeAtencao(t) {
  const r = t.resultado || {};
  const v = r.verificacao_ia || {};
  return r.estado === "indicios" || avisosDe(t).length > 0 || (r.assinaturas || []).some((a) => a.icp && a.icp.resultado === "com_problema")
    || !!v.nao_lido || !!v.revisao || !!(v.comandos && v.comandos.veredito !== "nada") || !!(v.citacoes && (v.citacoes.erro || v.citacoes.atencao || v.citacoes.nao_encontrada));
}

/** Resumo de uma linha do resultado de um trabalho (Atividade e lista do lote). */
export function resumoTrabalho(t) {
  const r = t.resultado || {};
  const c = r.conferencia;
  if (t.erro) return t.erro.mensagem;
  if (r.arquivo) return [r.arquivo.nome, r.expirado_em ? "expirado" : tamanho(r.arquivo.tamanho_bytes)].filter(Boolean).join(" · ");
  if (c && c.resumo) return c.resumo;
  if (c && c.automacao && Array.isArray(c.passos))
    return `Automação “${c.automacao.nome || ""}”: ${plural(c.passos.length, "passo", "passos")}${c.estado === "concluida" ? "" : ` (${c.estado})`}`;
  if (c && (c.assinatura || "assinaturas_depois" in c)) return c.estado === "conferida" ? (c.removida ? "Assinatura digital removida" : "Assinatura aplicada e conferida") : `Assinatura: ${c.estado}`;
  if (c && c.posicao) return c.estado === "conferida" ? "Imagem de assinatura aplicada" : `Assinatura visual: ${c.estado}`;
  if (c && Array.isArray(c.intervalos) && c.intervalos.length) return `Numeração ${c.intervalos[0].primeiro} a ${c.intervalos[c.intervalos.length - 1].ultimo}`;
  if (r.saidas) return plural(r.saidas.length, "arquivo gerado", "arquivos gerados");
  if (r.estado) return "Tarjas: " + (ROTULO_VERIF[r.estado] || r.estado);
  if (r.comparacao && r.comparacao.resumo) return `${plural(r.comparacao.resumo.alteradas ?? 0, "página alterada", "páginas alteradas")}`;
  if (Array.isArray(r.assinaturas) && r.assinaturas.length && r.assinaturas.every((a) => a.icp)) {
    const quantas = (k) => r.assinaturas.filter((a) => a.icp.resultado === k).length;
    return Object.keys(RESULTADO_ICP).filter(quantas).map((k) => `${RESULTADO_ICP[k][0]}: ${quantas(k)}`).join(" · ");
  }
  if (Array.isArray(r.assinaturas)) return plural(r.total ?? r.assinaturas.length, "assinatura analisada", "assinaturas analisadas");
  if (r.ocr) return r.expirado_em ? "leitura expirada" : `${plural(r.ocr.palavras, "palavra lida", "palavras lidas")}, ${plural(r.ocr.suspeitas, "para conferir", "para conferir")}`;
  if (r.edicao_texto) return r.expirado_em ? "leitura expirada" : plural(r.edicao_texto.paragrafos, "parágrafo lido", "parágrafos lidos");
  if (r.inspecao) return r.expirado_em ? "relatório expirado" : (r.inspecao.resumo || []).slice(0, 2).map(([k, v]) => `${k}: ${v}`).join(" · ");
  if (r.verificacao_ia) return r.expirado_em ? "relatório expirado" : resumoVerificacao(r.verificacao_ia);
  if (r.renomeado) return `Renomeado para ${r.renomeado.para}`;
  return "";
}

/** O que não foi lido nem conferido também aparece: sem isso, um PDF digitalizado pareceria limpo. */
function resumoVerificacao({ comandos: c, citacoes: j, nao_lido: semLer, revisao: falta }) {
  const partes = [];
  if (c) partes.push(c.veredito !== "nada" ? `Comandos para IA: ${(c.alto || 0) + (c.medio || 0) + (c.baixo || 0)}` : semLer ? "Nenhum comando no que foi lido" : "Nenhum comando para IA");
  if (j) {
    const conferir = (j.erro || 0) + (j.atencao || 0) + (j.nao_encontrada || 0), certas = j.confere || 0, fora = j.nao_conferida || 0;
    if (conferir) partes.push(plural(conferir, "citação para conferir", "citações para conferir"));
    else if (certas) partes.push(plural(certas, "citação confere", "citações conferem"));
    if (fora) partes.push(conferir || certas ? plural(fora, "não conferida", "não conferidas") : plural(fora, "citação não conferida", "citações não conferidas"));
    else if (!conferir && !certas) partes.push("nenhuma citação");
  }
  if (falta) partes.push(plural(falta, "trecho para revisar", "trechos para revisar"));
  if (semLer) partes.push("parte do arquivo não foi lida");
  return partes.join(" · ");
}

/** Versão de entrada de um trabalho (as entradas podem vir como ids ou objetos). */
export const versaoEntrada = (t) => {
  const e = (t.entradas || [])[0];
  return e && typeof e === "object" ? e.versao_id || e.id : e;
};

export function nomeDocumento(documentoId) {
  const a = estado.conhecidos.get(documentoId);
  return a ? a.nome : "Arquivo gerado";
}

export const vazio = (texto, ic = "info") => el("div", { class: "vazio" }, icone(ic, 28), el("p", { texto }));

// ------------------------------------------------------------------ imagens (miniaturas) com cache e fila
// O servidor responde as miniaturas com "no-store"; guardamos o blob na memória da página para não
// pedir de novo a cada redesenho, e limitamos as requisições simultâneas para não sobrecarregar o núcleo.
const cacheImagens = new Map(); // caminho -> Promise<string objectURL>
const pesos = new Map();        // caminho -> bytes, do que já chegou
const MAX_IMAGENS = 600, MAX_BYTES_IMAGENS = 300 * 1024 * 1024;
const fila = []; // { caminho, querem: Set<img>, ou null se não foi a rolagem que pediu, iniciar, desistir }
const DESISTIU = new Error("a imagem saiu da tela");
let emCurso = 0;
const MAX_SIMULTANEAS = 4;

function proximaDaFila() {
  while (emCurso < MAX_SIMULTANEAS && fila.length) {
    emCurso++;
    fila.shift().iniciar().finally(() => { emCurso--; proximaDaFila(); });
  }
}

export function urlImagem(caminho, img = null) {
  if (cacheImagens.has(caminho)) {
    const p = cacheImagens.get(caminho), espera = fila.find((t) => t.caminho === caminho);
    if (espera && espera.querem) { if (img) espera.querem.add(img); else espera.querem = null; }
    cacheImagens.delete(caminho); cacheImagens.set(caminho, p); // LRU simples
    return p;
  }
  const p = new Promise((resolver, rejeitar) => {
    fila.push({ caminho, querem: img && new Set([img]), desistir: () => rejeitar(DESISTIU), iniciar: async () => {
      try {
        let r = await fetch(caminho, { credentials: "same-origin" });
        // servidor ocupado com arquivos grandes: tenta de novo algumas vezes antes de mostrar "Imagem indisponível"
        for (let vez = 0; r.status === 503 && vez < 3; vez++) {
          await new Promise((ok) => setTimeout(ok, 1000 * Math.min(Number(r.headers.get("Retry-After")) || 5, 30)));
          r = await fetch(caminho, { credentials: "same-origin" });
        }
        if (!r.ok) { const e = new Error("miniatura indisponível"); e.status = r.status; throw e; }
        const imagem = await r.blob();
        pesos.set(caminho, imagem.size || 0);
        resolver(URL.createObjectURL(imagem));
        esvaziarCache(caminho);
      } catch (e) { cacheImagens.delete(caminho); rejeitar(e); }
    } });
    proximaDaFila();
  });
  cacheImagens.set(caminho, p);
  esvaziarCache();
  return p;
}

/** As páginas ampliadas têm vários MB cada uma: o limite é também de tamanho. As mais antigas saem primeiro. */
function esvaziarCache(recente = null) {
  let total = 0;
  for (const n of pesos.values()) total += n;
  for (const [k, antiga] of cacheImagens) {
    const demais = cacheImagens.size > MAX_IMAGENS;
    if (!demais && total <= MAX_BYTES_IMAGENS) break;
    if (!demais && (!pesos.has(k) || k === recente)) continue;   // ainda vai para a tela
    cacheImagens.delete(k);
    total -= pesos.get(k) || 0; pesos.delete(k);
    antiga.then((u) => URL.revokeObjectURL(u), () => {});
  }
}

// Quem rola um PDF longo passa por centenas de páginas: a que saiu da tela sem ter começado sai também da fila, senão a página em
// que a pessoa parou espera por todas as do caminho.
const naTela = new WeakSet(), pedidas = new WeakSet();
const observador = "IntersectionObserver" in window ? new IntersectionObserver((itens) => {
  for (const it of itens) {
    if (it.isIntersecting) { naTela.add(it.target); carregarImagem(it.target); }
    else { naTela.delete(it.target); tirarDaFila(it.target); }
  }
}, { rootMargin: "300px 0px" }) : null;

function tirarDaFila(img) {
  const i = fila.findIndex((t) => t.caminho === img.dataset.caminho);
  if (i < 0 || !fila[i].querem) return;
  fila[i].querem.delete(img);
  if (fila[i].querem.size) return;
  cacheImagens.delete(fila[i].caminho);
  fila.splice(i, 1)[0].desistir();
}

function carregarImagem(img) {
  const caminho = img.dataset.caminho;
  if (!caminho || pedidas.has(img)) return;
  pedidas.add(img);
  urlImagem(caminho, observador && img).then((u) => {
    if (observador) observador.unobserve(img);
    if (img.dataset.caminho !== caminho) return;
    img.addEventListener("load", () => { img.classList.add("carregada"); img.dispatchEvent(new Event("carregou")); }, { once: true });
    img.addEventListener("error", () => { img.classList.add("falhou"); img.dispatchEvent(new Event("falhou")); }, { once: true });
    img.src = u;
  }, (e) => {
    if (e === DESISTIU) { pedidas.delete(img); if (naTela.has(img)) carregarImagem(img); return; }
    if (observador) observador.unobserve(img);
    img.classList.add("falhou"); img.dispatchEvent(new Event("falhou"));
  });
}

/** Troca o que a imagem vai carregar. false se ela já começou: aí é preciso outra. */
export function trocarCaminho(img, caminho) {
  if (pedidas.has(img)) return false;
  img.dataset.caminho = caminho;
  return true;
}

/** <img> carregada só quando aparece na tela. */
export function imagemPreguicosa(caminho, alt = "", classe = "") {
  const img = el("img", { alt, class: ("preguicosa " + classe).trim(), decoding: "async", draggable: "false" });
  img.dataset.caminho = caminho;
  if (observador) observador.observe(img); else carregarImagem(img);
  return img;
}
