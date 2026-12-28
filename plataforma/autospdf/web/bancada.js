// Bancada (workbench): barra com troca de vistas, grade de arquivos, envio por arrastar e soltar,
// seleção ordenada e o painel "Biblioteca" (pastas, donos, fontes).

import { $, abrirMenu, acompanharTrabalho, api, app, avisar, botao, comAceiteDeRiscos, dialogo, el, esqueleto, estado, imagemPreguicosa, MAX_LOTE, plural, quando,
  seloAssinado, seloVerificacao, SITUACAO, tamanho, vazio } from "./base.js";
import { ehImagemDoNavegador, paraPngOuJpeg } from "./converter_imagem.js";
import { cartao, enviarImagens, enviarOffice, enviarPdf, passaDoLimite, vaiEmPartes } from "./envio_partes.js";
import { abrirZip, avisarFalhas, ehZip } from "./envio_zip.js";
import { icone } from "./icones.js";
import { saidasDoArquivo } from "./imprimir.js";
import { rotuloNuvem } from "./nuvens.js";

const VISTAS = [
  { id: "arquivos", rotulo: "Arquivos", icone: "arquivos" },
  { id: "visualizador", rotulo: "Visualizador", icone: "olho" },
  { id: "paginas", rotulo: "Páginas", icone: "paginas" },
];

// ------------------------------------------------------------------ dados
// O servidor filtra, conta e pagina. Aqui ficam só as páginas já carregadas da consulta atual; a seleção, o arquivo
// aberto e os resultados podem estar fora delas e são conferidos à parte, por id.
const POR_PAGINA = 100;
const MAX_POR_PEDIDO = 500; // limite do servidor por resposta
const ORDENS = [["recentes", "Mais recentes"], ["antigos", "Mais antigos"], ["nome", "Nome, de A a Z"], ["nome_desc", "Nome, de Z a A"],
  ["tamanho", "Maiores primeiro"]];
/** Escolha de tela guardada no navegador; o primeiro valor é o padrão. */
const lembrado = (chave, validos) => {
  let v = null;
  try { v = localStorage.getItem(chave); } catch { /* modo privado */ }
  return validos.includes(v) ? v : validos[0];
};
const lembrar = (chave, v) => { try { localStorage.setItem(chave, v); } catch { /* modo privado */ } };
estado.ordem = lembrado("autospdf.ordem", ORDENS.map(([v]) => v));
estado.modo = lembrado("autospdf.lista", ["grade", "lista"]);
let pedidoLista = 0;        // só a resposta do pedido mais recente altera a lista
let carregandoDe = null;    // consulta que está a caminho
let erroLista = null;       // { consulta, mensagem } da última consulta que falhou

/** Filtros da lista à vista. Vão no corpo do pedido: nome e pasta são sigilosos e não podem aparecer em URLs. */
function consultaAtual() {
  const q = { escopo: estado.escopo };
  const nome = estado.filtroNome.trim();
  if (nome) q.nome = nome;
  if (estado.escopo === "meus" && estado.pasta) q.pasta = estado.pasta;
  if (estado.escopo === "compartilhados" && estado.dono) q.dono_id = estado.dono.id;
  if (estado.ordem !== "recentes") q.ordem = estado.ordem;
  return q;
}
const chaveAtual = () => JSON.stringify(consultaAtual());

/** Lê páginas da consulta, a partir do cursor, até juntar `quantos` itens ou a lista acabar. */
async function buscarPaginas(q, quantos, cursor = null) {
  const itens = [];
  let r;
  do {
    r = await api("POST", "/api/v1/arquivos/listar", { ...q, cursor, limite: Math.min(MAX_POR_PEDIDO, quantos - itens.length) });
    itens.push(...r.arquivos);
    cursor = r.proximo;
  } while (cursor && itens.length < quantos);
  return { itens: itens.filter((a) => a.versao_atual), total: r.total, proximo: cursor };
}

async function buscarPorIds(campo, ids) {
  const itens = [];
  for (let i = 0; i < ids.length; i += MAX_POR_PEDIDO) itens.push(...(await buscarPaginas({ [campo]: ids.slice(i, i + MAX_POR_PEDIDO) }, MAX_POR_PEDIDO)).itens);
  return itens;
}

function registrar(itens) {
  for (const a of itens) { estado.disponiveis.set(a.id, a); estado.conhecidos.set(a.id, a); }
}

function guardarLista(q, r, { juntar = false } = {}) {
  registrar(r.itens);
  estado.arquivos = juntar ? [...estado.arquivos, ...r.itens] : r.itens;
  estado.listaDe = JSON.stringify(q);
  estado.total = r.total;
  estado.proximo = r.proximo;
  carregandoDe = null;
  erroLista = null;
}

const itemSelecao = (a) => ({ versao_id: a.versao_atual.id, documento_id: a.id, nome: a.nome, assinado: a.versao_atual.assinado, paginas: a.versao_atual.paginas,
  criado_em: a.criado_em });

/**
 * Atualiza a lista (mantendo quantos itens já estavam carregados), as contagens e os arquivos em uso.
 * `documentos`: outros ids que a tela vai precisar em seguida, como os resultados de uma operação.
 */
app.carregarArquivos = async (documentos = []) => {
  const q = consultaAtual();
  const meu = ++pedidoLista;
  const quantos = JSON.stringify(q) === estado.listaDe ? Math.max(POR_PAGINA, estado.arquivos.length) : POR_PAGINA;
  const antes = [...estado.disponiveis.keys()];
  const emUso = [...new Set([...estado.selecao.map((s) => s.documento_id), estado.ativo, ...documentos].filter(Boolean))];
  let lista, achados;
  try {
    [lista, achados, estado.resumo] = await Promise.all([buscarPaginas(q, quantos), buscarPorIds("documentos", emUso), api("GET", "/api/v1/arquivos/resumo")]);
  } catch (e) {
    // Uma troca de consulta que este pedido substituiu não pode ficar esperando para sempre.
    if (meu === pedidoLista && carregandoDe) { carregandoDe = null; desenharGrade($("#conteudo")); }
    throw e;
  }
  const confirmados = new Map([...lista.itens, ...achados].map((a) => [a.id, a]));
  // A seleção é de documentos: acompanha a versão atual (uma operação pode ter criado versão nova) e perde só o que o
  // servidor não devolveu, por exclusão ou fim do compartilhamento. Estar fora da página carregada não tira ninguém dela.
  const perdido = (id) => emUso.includes(id) && !confirmados.has(id);
  estado.selecao = estado.selecao.filter((s) => !perdido(s.documento_id))
    .map((s) => (confirmados.has(s.documento_id) ? itemSelecao(confirmados.get(s.documento_id)) : s));
  for (const id of antes) if (!confirmados.has(id) && app.posicaoSelecao(id) < 0) estado.disponiveis.delete(id);
  registrar(achados);
  if (meu === pedidoLista) guardarLista(q, lista); else registrar(lista.itens);
  if (estado.ativo && perdido(estado.ativo)) estado.ativo = null;
};

/** Traz a primeira página da consulta atual (mudou a seção, a pasta, o dono ou o nome procurado) e redesenha a grade. */
async function trocarLista() {
  const q = consultaAtual();
  const meu = ++pedidoLista;
  carregandoDe = JSON.stringify(q);
  try {
    const r = await buscarPaginas(q, POR_PAGINA);
    if (meu !== pedidoLista) return;
    guardarLista(q, r);
  } catch (e) {
    if (meu !== pedidoLista) return;
    carregandoDe = null;
    esvaziarLista();
    erroLista = { consulta: JSON.stringify(q), mensagem: e.message };
  }
  desenharGrade($("#conteudo"));
}

function esvaziarLista() {
  estado.arquivos = []; estado.listaDe = null; estado.total = 0; estado.proximo = null;
}

let esperaBusca = null;
/** Busca enquanto se digita: espera uma pausa e mantém a lista anterior à vista até a resposta chegar. */
function agendarBusca() {
  clearTimeout(esperaBusca);
  esperaBusca = setTimeout(() => {
    if (chaveAtual() === estado.listaDe) { pedidoLista++; carregandoDe = null; desenharGrade($("#conteudo")); return; } // voltou ao que já está carregado
    if (chaveAtual() === carregandoDe) return;
    const conta = $("#conta-arquivos"), grade = $("#grade-arquivos");
    if (conta) conta.textContent = "Procurando…";
    if (grade) grade.setAttribute("aria-busy", "true");
    trocarLista();
  }, 250);
}

/** Registro de um arquivo que a conta pode ler e que a tela já carregou (na lista ou à parte). */
app.arquivo = (docId) => estado.disponiveis.get(docId) || null;
app.arquivoDaVersao = (versaoId) => [...estado.disponiveis.values()].find((a) => a.versao_atual.id === versaoId) || null;

/** Busca os que ainda não foram carregados. Quem não existe mais ou não é acessível continua ausente. */
app.garantirArquivos = async (ids) => {
  const faltam = [...new Set(ids)].filter((id) => id && !estado.disponiveis.has(id));
  if (faltam.length) registrar(await buscarPorIds("documentos", faltam));
};
app.garantirVersoes = async (ids) => {
  const faltam = [...new Set(ids)].filter((id) => id && !app.arquivoDaVersao(id));
  if (faltam.length) registrar(await buscarPorIds("versoes", faltam));
};

/** Ids dos documentos gerados por trabalhos concluídos. */
app.documentosGerados = (...trabalhos) => trabalhos.flatMap((t) => ((t && t.resultado && t.resultado.saidas) || []).map((s) => s.documento_id));

// ------------------------------------------------------------------ seleção ordenada
app.posicaoSelecao = (docId) => estado.selecao.findIndex((s) => s.documento_id === docId);

app.alternarSelecao = (a) => {
  const i = app.posicaoSelecao(a.id);
  if (i >= 0) estado.selecao.splice(i, 1);
  else {
    estado.selecao.push(itemSelecao(a));
    estado.ativo = a.id;
  }
  app.aoMudarSelecao();
};

app.moverSelecao = (i, j) => {
  if (j < 0 || j >= estado.selecao.length || i === j) return;
  const [x] = estado.selecao.splice(i, 1);
  estado.selecao.splice(j, 0, x);
  app.aoMudarSelecao();
};

let marcado = null; // o último marcado à mão: de onde o Shift parte
/** Marca ou desmarca um arquivo da lista. Com Shift, marca todos entre o último marcado e este. */
app.marcarArquivo = (a, comShift) => {
  const ids = estado.arquivos.map((x) => x.id);
  const de = ids.indexOf(marcado), ate = ids.indexOf(a.id);
  if (comShift && de >= 0 && ate >= 0) {
    for (const x of estado.arquivos.slice(Math.min(de, ate), Math.max(de, ate) + 1)) if (app.posicaoSelecao(x.id) < 0) estado.selecao.push(itemSelecao(x));
    estado.ativo = a.id;
    app.aoMudarSelecao();
    return;
  }
  marcado = a.id;
  app.alternarSelecao(a);
};

app.removerDaSelecao = (i) => { estado.selecao.splice(i, 1); app.aoMudarSelecao(); };
app.limparSelecao = () => { estado.selecao = []; app.aoMudarSelecao(); };

let selecionandoTodos = false;
/** Acrescenta à seleção todos os arquivos da consulta atual (seção, pasta, pessoa e busca), na ordem da lista, inclusive
 * os que a grade ainda não carregou. A grade continua como está: só os registros deles são buscados. */
app.selecionarTodos = async () => {
  if (selecionandoTodos) return;
  const q = consultaAtual();
  const chave = JSON.stringify(q);
  let itens = [];
  let cursor = null;
  const pronta = chave === estado.listaDe;
  if (pronta) { itens = estado.arquivos; cursor = estado.proximo; }
  if (!pronta || cursor) {
    selecionandoTodos = true;
    atualizarContadorBarra();
    try {
      const r = await buscarPaginas(q, Infinity, cursor);
      if (chave !== chaveAtual()) return; // a pessoa já foi para outra lista: nada é marcado às escondidas
      registrar(r.itens);
      itens = [...itens, ...r.itens];
    } catch (e) { avisar(`Não foi possível selecionar todos: ${e.message}`, "erro"); return; }
    finally { selecionandoTodos = false; atualizarContadorBarra(); }
  }
  const ja = new Set(estado.selecao.map((s) => s.documento_id));
  estado.selecao.push(...itens.filter((a) => !ja.has(a.id)).map(itemSelecao));
  app.aoMudarSelecao();
  const n = estado.selecao.length;
  if (n > MAX_LOTE) avisar(`${plural(n, "arquivo selecionado", "arquivos selecionados")}. Cada execução aceita até ${MAX_LOTE}; para usar uma ferramenta, reduza a seleção.`);
};

app.aoMudarSelecao = () => {
  atualizarCartoes();
  if (estado.secao === "ferramentas") app.atualizarSelecaoFerramenta();
  else if (estado.secao === "arquivos" || estado.secao === "compartilhados") desenharSelecaoBiblioteca();
  atualizarContadorBarra();
  if (estado.vista === "visualizador" || estado.vista === "paginas") app.aoMudarArquivoAtivo && app.aoMudarArquivoAtivo();
};

/** Lista ordenada e reordenável da seleção (usada no painel de ferramentas e na biblioteca). */
app.listaSelecao = ({ compacta = false } = {}) => {
  const ol = el("ol", { class: "lista-selecao" + (compacta ? " compacta" : ""), "aria-label": "Arquivos selecionados, na ordem de uso" });
  // Nenhuma ferramenta aceita mais que MAX_LOTE arquivos: desenhar além disso só deixaria a página lenta.
  estado.selecao.slice(0, MAX_LOTE).forEach((s, i) => {
    const li = el("li", { class: "item-selecao", draggable: "true", dados: { indice: String(i) } });
    li.append(
      el("span", { class: "alca", title: "Arraste para reordenar", "aria-hidden": "true" }, icone("arrastar", 16)),
      el("span", { class: "numero-ordem", texto: String(i + 1), "aria-hidden": "true" }),
      el("span", { class: "nome-selecao", texto: s.nome, title: s.nome }),
      s.assinado ? el("span", { class: "marca-assinado", title: "Parece assinado digitalmente" }, icone("assinatura", 14)) : "",
      el("span", { class: "acoes-selecao" },
        botao(`Mover “${s.nome}” para cima`, { icone: "cima", soIcone: true, classe: "fantasma mini", desativado: i === 0, onclick: () => { app.moverSelecao(i, i - 1); focarItem(i - 1, "cima"); } }),
        botao(`Mover “${s.nome}” para baixo`, { icone: "baixo", soIcone: true, classe: "fantasma mini", desativado: i === estado.selecao.length - 1, onclick: () => { app.moverSelecao(i, i + 1); focarItem(i + 1, "baixo"); } }),
        botao(`Tirar “${s.nome}” da seleção`, { icone: "fechar", soIcone: true, classe: "fantasma mini", onclick: () => app.removerDaSelecao(i) })));
    li.addEventListener("dragstart", (ev) => { ev.dataTransfer.setData("application/x-autospdf-selecao", String(i)); ev.dataTransfer.effectAllowed = "move"; li.classList.add("arrastando"); });
    li.addEventListener("dragend", () => li.classList.remove("arrastando"));
    li.addEventListener("dragover", (ev) => { if (ev.dataTransfer.types.includes("application/x-autospdf-selecao")) { ev.preventDefault(); li.classList.add("alvo-soltar"); } });
    li.addEventListener("dragleave", () => li.classList.remove("alvo-soltar"));
    li.addEventListener("drop", (ev) => {
      ev.preventDefault(); li.classList.remove("alvo-soltar");
      const de = Number(ev.dataTransfer.getData("application/x-autospdf-selecao"));
      if (!Number.isNaN(de)) app.moverSelecao(de, i);
    });
    ol.append(li);
  });
  const resto = estado.selecao.length - MAX_LOTE;
  if (resto > 0) ol.append(el("li", { class: "selecao-resto", texto: `E mais ${plural(resto, "arquivo", "arquivos")}. Cada execução aceita até ${MAX_LOTE}.` }));
  if (estado.selecao.length < 2) return ol;
  return el("div", {},
    el("div", { class: "linha-botoes ordenar-selecao", role: "group", "aria-label": "Ordenar os selecionados" },
      ...ORDENS_SELECAO.map(([chave, rotulo, titulo, ordenar]) => botao(rotulo, { classe: "fantasma mini", titulo, dados: { ordenar: chave },
        onclick: () => { ordenar(estado.selecao); app.aoMudarSelecao(); setTimeout(() => document.querySelector(`[data-ordenar="${chave}"]`)?.focus(), 0); } }))),
    ol);
};

const porNome = (a, b) => a.nome.localeCompare(b.nome, "pt-BR", { numeric: true, sensitivity: "base" });   // "Doc. 2" antes de "Doc. 10"
/** [chave, rótulo, o que o botão faz, como ele reordena a seleção]. A data é a da entrada do arquivo na plataforma, do mais antigo ao mais novo. */
const ORDENS_SELECAO = [
  ["nome", "Ordenar por nome", "Ordem alfabética, com os números na ordem em que se contam.", (l) => l.sort(porNome)],
  ["data", "Ordenar por data", "Do mais antigo para o mais novo, pela data em que o arquivo entrou na plataforma.",
    (l) => l.sort((a, b) => String(a.criado_em).localeCompare(String(b.criado_em)) || porNome(a, b))],
  ["inverter", "Inverter ordem", "O último passa a ser o primeiro.", (l) => l.reverse()],
];

function focarItem(i, direcao) {
  setTimeout(() => {
    const itens = document.querySelectorAll(".lista-selecao .item-selecao");
    const alvo = itens[i];
    if (!alvo) return;
    const b = alvo.querySelector(`button[aria-label^="Mover"][aria-label$="${direcao === "cima" ? "para cima" : "para baixo"}"]`);
    (b && !b.disabled ? b : alvo.querySelector("button:not([disabled])") || alvo).focus();
  }, 0);
}

// ------------------------------------------------------------------ barra da bancada
app.desenharBarra = (barra) => {
  barra.replaceChildren();
  const vistas = el("div", { class: "vistas", role: "tablist", "aria-label": "Vista da bancada" });
  const lista = [...VISTAS];
  // Nextcloud, Google Drive e Microsoft se escolhem em "Fontes", no painel; aqui só aparece a que está aberta.
  if (estado.vista === "nextcloud") lista.push({ id: "nextcloud", rotulo: "Nextcloud", icone: "nuvem" });
  if (String(estado.vista).startsWith("nuvem-")) lista.push({ id: estado.vista, rotulo: rotuloNuvem(estado.vista.slice(6)), icone: "nuvem" });
  for (const v of lista) {
    const ativo = estado.vista === v.id;
    const b = el("button", { type: "button", role: "tab", class: "vista-botao" + (ativo ? " ativo" : ""), "aria-selected": ativo ? "true" : "false", title: v.rotulo,
      onclick: () => {
        const fonteMudou = app.vistaExterna(estado.vista) || app.vistaExterna(v.id); // o painel destaca a fonte aberta
        estado.vista = v.id; app.desenharBarra(barra); app.desenharVista($("#conteudo"));
        if (fonteMudou && estado.secao !== "ferramentas") app.painelBiblioteca($("#painel"));
      } }, icone(v.icone, 16), el("span", { texto: v.rotulo }));
    vistas.append(b);
  }
  const meio = el("div", { class: "barra-meio" });
  if (estado.vista === "arquivos") {
    const busca = el("input", { type: "search", class: "busca-arquivos", placeholder: "Buscar por nome", "aria-label": "Buscar arquivos por nome", maxlength: "200", value: estado.filtroNome });
    busca.addEventListener("input", () => { estado.filtroNome = busca.value; agendarBusca(); });
    meio.append(el("div", { class: "campo-busca" }, icone("busca", 16), busca));
  }
  const fim = el("div", { class: "barra-fim" });
  if (estado.vista !== "arquivos") fim.append(contadorSelecao()); // na lista de arquivos ele fica junto do título (desenharGrade)
  if (estado.escopo !== "compartilhados") {
    if (estado.eu && estado.eu.recursos && estado.eu.recursos.pagina_web) fim.append(botao("Página da web em PDF", { icone: "link", soIcone: true, classe: "fantasma", onclick: paginaDaWeb }));
    fim.append(botao("Enviar do celular", { icone: "celular", soIcone: true, classe: "fantasma", onclick: () => app.enviarDoCelular() }),
      botao("Enviar arquivos", { icone: "enviar", titulo: "Enviar arquivos", classe: "primario", onclick: () => $("#envio").click() }));
  }
  barra.append(vistas, meio, fim);
  atualizarContadorBarra();
  ajustarBarra(barra);
  if (!observadorBarra && window.ResizeObserver) { observadorBarra = new ResizeObserver(() => ajustarBarra(barra)); observadorBarra.observe(barra); }
};

// Com Nextcloud, Google Drive e Microsoft as abas podem não caber ao lado da busca: os rótulos viram só ícones (com dica).
// Se ainda faltar lugar, "Enviar arquivos" também fica só com o ícone.
let observadorBarra = null;
function ajustarBarra(barra) {
  barra.classList.remove("barra-compacta", "barra-apertada");
  const meio = barra.querySelector(".barra-meio");
  const campo = meio && meio.firstElementChild;
  for (const aperto of ["barra-compacta", "barra-apertada"]) {
    if (barra.scrollWidth <= barra.clientWidth + 1 && !(campo && campo.getBoundingClientRect().width > meio.clientWidth + 1)) return;
    barra.classList.add(aperto);
  }
}

const contadorSelecao = () => el("span", { class: "contador-selecao", id: "contador-selecao", "aria-live": "polite" });

function atualizarContadorBarra() {
  const c = $("#contador-selecao");
  if (c) c.textContent = selecionandoTodos ? "Selecionando…" : estado.selecao.length ? plural(estado.selecao.length, "selecionado", "selecionados") : "";
  for (const id of ["#baixar-selecao", "#acoes-selecao", "#limpar-selecao"]) {
    const b = $(id);
    if (b) b.hidden = !estado.selecao.length;
  }
}

// ------------------------------------------------------------------ vistas
app.desenharVista = (conteudo) => {
  conteudo.dataset.vista = estado.vista;
  if (estado.vista === "visualizador") return app.vistaVisualizador(conteudo);
  if (estado.vista === "paginas") return app.vistaPaginas(conteudo);
  if (estado.vista === "nextcloud") return app.vistaNextcloud(conteudo);
  if (String(estado.vista).startsWith("nuvem-")) return app.vistaNuvem(conteudo, estado.vista.slice(6));
  desenharGrade(conteudo);
};

const TITULO_ESCOPO = { todos: "Todos os arquivos", meus: "Meus arquivos", compartilhados: "Compartilhados comigo" };

function desenharGrade(conteudo) {
  if (conteudo.dataset.vista !== "arquivos") return;
  conteudo.replaceChildren();
  let titulo = TITULO_ESCOPO[estado.escopo];
  if (estado.escopo === "meus" && estado.pasta) titulo += " · " + estado.pasta;
  if (estado.escopo === "compartilhados" && estado.dono) titulo += " · de " + estado.dono.nome;
  const acoes = el("div", { class: "acoes-grade", role: "group", "aria-label": "Seleção" }, contadorSelecao(),
    botao("Baixar", { icone: "baixar", classe: "secundario pequeno", id: "baixar-selecao", titulo: "Baixar os selecionados", onclick: () => app.baixarSelecionados() }),
    botao("Ações", { icone: "mais-opcoes", classe: "secundario pequeno", id: "acoes-selecao", titulo: "Ações dos selecionados", "aria-haspopup": "menu",
      "aria-expanded": "false", onclick: (ev) => app.menuSelecao(ev.currentTarget) }),
    botao("Limpar", { icone: "limpar-selecao", classe: "fantasma pequeno", id: "limpar-selecao", titulo: "Limpar a seleção",
      onclick: () => { app.limparSelecao(); const t = $("#selecionar-todos"); if (t) t.focus(); } }));
  const barra = el("div", { class: "barra-lista" }, acoes);
  conteudo.append(el("div", { class: "topo-lista" },
    el("div", { class: "cabecalho-vista" }, el("h1", { texto: titulo }), el("span", { class: "sutil", id: "conta-arquivos", role: "status" })), barra));
  atualizarContadorBarra();
  const chave = chaveAtual();
  if (chave !== estado.listaDe) { // a lista em memória é de outra seção, pasta, dono ou busca
    if (erroLista && erroLista.consulta === chave) {
      conteudo.append(el("div", { class: "vazio" }, icone("alerta", 28), el("p", { role: "alert", texto: erroLista.mensagem }),
        botao("Tentar de novo", { icone: "atualizar", classe: "secundario", onclick: () => { erroLista = null; desenharGrade(conteudo); } })));
      return;
    }
    esvaziarLista();
    conteudo.append(esqueleto(estado.modo === "lista" ? "linhas" : "cartoes"));
    if (carregandoDe !== chave) trocarLista();
    return;
  }
  atualizarContagem();
  const acervo = (estado.escopo !== "compartilhados" ? estado.resumo.meus : 0) + (estado.escopo !== "meus" ? estado.resumo.compartilhados : 0);
  const procurando = !!estado.filtroNome.trim();
  if (!estado.arquivos.length) {
    if (estado.escopo === "compartilhados") conteudo.append(vazio(acervo ? procurando ? "Nenhum arquivo corresponde à busca." : "Esta pasta está vazia." : "Ninguém compartilhou arquivos com você ainda.", "compartilhado"));
    else if (acervo && (procurando || estado.pasta)) conteudo.append(vazio(procurando ? "Nenhum arquivo corresponde à busca." : "Esta pasta está vazia.", "busca"),
      !procurando && estado.pasta ? el("div", { class: "acoes-pasta-vazia" }, botao("Excluir esta pasta", { icone: "lixeira", classe: "fantasma pequeno", onclick: () => excluirPasta(estado.pasta) })) : "",
      areaSoltar(true));
    else conteudo.append(areaSoltar(false));
    return;
  }
  acoes.prepend(botao("Selecionar todos", { icone: "selecionar-todos", classe: "fantasma pequeno", id: "selecionar-todos",
    titulo: "Selecionar todos os arquivos da lista", onclick: app.selecionarTodos }));
  barra.append(opcoesDaLista(conteudo));
  let lista;
  if (estado.modo === "lista") lista = tabelaArquivos(titulo);
  else {
    lista = el("div", { class: "grade-arquivos", id: "grade-arquivos", role: "list", "aria-label": titulo });
    if (estado.escopo !== "compartilhados") lista.append(cartaoAdicionar());
    for (const a of estado.arquivos) lista.append(cartaoArquivo(a));
  }
  conteudo.append(lista, el("div", { class: "rodape-grade", id: "rodape-grade" }));
  desenharRodapeGrade();
}

function atualizarContagem() {
  const n = estado.arquivos.length;
  $("#conta-arquivos").textContent = estado.proximo ? `Mostrando ${n.toLocaleString("pt-BR")} de ${plural(estado.total, "arquivo", "arquivos")}` : plural(n, "arquivo", "arquivos");
}

function desenharRodapeGrade() {
  const r = $("#rodape-grade");
  r.hidden = !estado.proximo;
  r.replaceChildren();
  if (!estado.proximo) return;
  r.append(el("p", { class: "sutil", texto: `Há mais ${(estado.total - estado.arquivos.length).toLocaleString("pt-BR")}. A busca por nome também procura neles.` }),
    botao("Carregar mais", { icone: "baixo", classe: "secundario", id: "carregar-mais", onclick: carregarMais }));
}

/** Acrescenta a página seguinte no fim da grade, sem redesenhar o que já está na tela (rolagem, foco e miniaturas). */
async function carregarMais(ev) {
  const b = ev.currentTarget;
  const q = JSON.parse(estado.listaDe);
  const meu = ++pedidoLista;
  b.disabled = true;
  b.querySelector("span").textContent = "Carregando…";
  let r;
  try { r = await buscarPaginas(q, POR_PAGINA, estado.proximo); }
  catch (e) {
    avisar(e.message, "erro");
    if (meu === pedidoLista && b.isConnected) desenharRodapeGrade();
    return;
  }
  if (meu !== pedidoLista) return;
  guardarLista(q, r, { juntar: true });
  const grade = $("#linhas-arquivos") || $("#grade-arquivos");
  if (!grade || !b.isConnected) return; // saiu da vista: a grade se redesenha ao voltar
  const novos = r.itens.map(estado.modo === "lista" ? linhaArquivo : cartaoArquivo);
  grade.append(...novos);
  atualizarContagem();
  desenharRodapeGrade();
  if (novos[0]) novos[0].querySelector(".caixa-cartao").focus({ preventScroll: true }); // a leitura continua do primeiro novo
}

function areaSoltar(pequena) {
  return el("div", { class: "area-soltar" + (pequena ? " pequena" : "") },
    el("span", { class: "area-soltar-icone" }, icone("enviar", 28)),
    el("p", { class: "area-soltar-titulo", texto: "Arraste PDFs, imagens, documentos do Office ou um ZIP para cá" }),
    el("p", { class: "sutil", texto: estado.escopo === "meus" && estado.pasta ? `Eles serão salvos em Meus arquivos, na pasta ${estado.pasta}.` : "Eles serão salvos em Meus arquivos." }),
    monitorada(pastaDeEnvio()) ? el("p", { class: "nota-op nota-neutra" }, icone("automacao", 14),
      el("span", { texto: `Esta pasta é monitorada pela automação “${monitorada(pastaDeEnvio()).nome}”: cada PDF enviado passa por ela.` })) : null,
    botao("Escolher arquivos", { icone: "enviar", classe: "primario", onclick: () => $("#envio").click() }));
}

function cartaoAdicionar() {
  const c = el("div", { class: "cartao-arquivo cartao-adicionar", role: "listitem" });
  c.append(el("button", { type: "button", class: "adicionar-botao", onclick: () => $("#envio").click() },
    el("span", { class: "area-soltar-icone" }, icone("mais", 26)), el("span", { class: "adicionar-titulo", texto: "Adicionar arquivos" }),
    el("span", { class: "sutil", texto: "ou arraste para esta área" })));
  return c;
}

/** Só o que muda uma decisão: assinatura e resultado da verificação. "Não verificada" é o normal e fica nos detalhes. */
function selosDoCartao(v) {
  const verificada = v.verificacao && v.verificacao.estado !== "nao_verificada";
  return el("div", { class: "cartao-selos" }, verificada ? seloVerificacao(v.verificacao, true) : null, v.assinado ? seloAssinado() : null);
}

const visualizar = (a) => { estado.ativo = a.id; estado.vista = "visualizador"; app.atualizarTudo(); };
const emControle = (ev) => !!(ev.target.closest && ev.target.closest("button, input, label"));

let primeiroClique = { a: null, em: 0 };
/** Um clique marca o arquivo e o clique duplo o abre. O segundo clique da dupla vale para o arquivo do primeiro, mesmo que a tela tenha mudado. */
function ligarCliques(no, a) {
  const alvo = (ev) => {
    if (!(ev.detail > 1 && Date.now() - primeiroClique.em < 1000)) primeiroClique = { a, em: Date.now() };
    return primeiroClique.a;
  };
  no.addEventListener("click", (ev) => { if (!emControle(ev)) app.marcarArquivo(alvo(ev), ev.shiftKey); });
  no.addEventListener("dblclick", (ev) => { if (!emControle(ev)) { ev.preventDefault(); visualizar(alvo(ev)); } });
}
const classeDoItem = (a, classe) => classe + " item-arquivo" + (app.posicaoSelecao(a.id) >= 0 ? " selecionado" : "") + (estado.gaveta === a.id ? " aberto" : "");

/** A caixa de marcar, com o número da ordem. Vale no cartão e na linha; Shift marca o trecho (também com Shift+Espaço). */
function marcaDoArquivo(a) {
  const pos = app.posicaoSelecao(a.id);
  const caixa = el("input", { type: "checkbox", class: "caixa-cartao", "aria-label": `Selecionar “${a.nome}”` });
  caixa.checked = pos >= 0;
  caixa.addEventListener("click", (ev) => app.marcarArquivo(a, ev.shiftKey));
  return el("label", { class: "marcar-cartao" }, caixa, el("span", { class: "ordem-cartao", "aria-hidden": "true", texto: pos >= 0 ? String(pos + 1) : "" }));
}

const botaoMais = (a) => botao(`Ações de “${a.nome}”`, { icone: "mais-opcoes", soIcone: true, classe: "fantasma mini cartao-mais", "aria-haspopup": "menu",
  "aria-expanded": "false", onclick: (ev) => menuArquivo(a, ev.currentTarget) });
const botaoNome = (a) => el("button", { type: "button", class: "cartao-nome", title: a.nome, onclick: () => app.abrirDetalhes(a.id) }, el("span", { texto: a.nome }));

function cartaoArquivo(a) {
  const v = a.versao_atual;
  const c = el("div", { class: classeDoItem(a, "cartao-arquivo"), role: "listitem", dados: { doc: a.id } });
  const mini = el("div", { class: "cartao-miniatura", title: "Clique para selecionar; clique duplo para visualizar" });
  const img = imagemPreguicosa(`/api/v1/versoes/${v.id}/miniatura`, "", "cartao-img");
  const reserva = el("span", { class: "cartao-reserva" }, icone("pdf", 40));
  img.addEventListener("carregou", () => mini.classList.add("com-imagem"));
  mini.append(reserva, img);
  ligarCliques(mini, a);
  const meta = [`v${v.numero}`, v.paginas != null ? plural(v.paginas, "pág.", "pág.") : null, a.sou_dono ? (a.pasta && a.pasta !== "/" ? a.pasta : null) : "de " + a.dono]
    .filter(Boolean).join(" · ");
  c.append(
    el("div", { class: "cartao-cabeca" }, marcaDoArquivo(a), botaoMais(a)),
    mini,
    el("div", { class: "cartao-texto" }, botaoNome(a), el("span", { class: "cartao-meta", texto: meta, title: `Criado em ${quando(a.criado_em)}` })),
    selosDoCartao(v));
  return c;
}

const COLUNAS = [["col-marcar", "Selecionar"], ["col-nome", "Nome"], ["col-extra", "Pasta ou dono"], ["col-extra col-numero", "Páginas"],
  ["col-extra col-numero", "Tamanho"], ["col-extra", "Data"], ["col-extra", "Situação"], ["col-acoes", "Ações"]];

/** A lista em linhas. Em lugar estreito, as colunas extras somem e o essencial aparece embaixo do nome (estilo.css). */
function tabelaArquivos(titulo) {
  const cabecalho = el("tr", {}, COLUNAS.map(([classe, nome]) => el("th", { class: classe, scope: "col" },
    el("span", { class: classe === "col-marcar" || classe === "col-acoes" ? "sr-only" : "", texto: nome }))));
  return el("div", { class: "lista-rolagem", id: "grade-arquivos" }, el("table", { class: "tabela lista-arquivos", "aria-label": titulo },
    el("thead", {}, cabecalho), el("tbody", { id: "linhas-arquivos" }, estado.arquivos.map(linhaArquivo))));
}

function linhaArquivo(a) {
  const v = a.versao_atual;
  const paginas = v.paginas != null ? plural(v.paginas, "pág.", "pág.") : null;
  const data = new Date(a.criado_em).toLocaleDateString("pt-BR");
  const onde = a.sou_dono ? (a.pasta && a.pasta !== "/" ? a.pasta : "Meus arquivos") : "de " + a.dono;
  const tr = el("tr", { class: classeDoItem(a, "linha-arquivo"), dados: { doc: a.id } },
    el("td", { class: "col-marcar" }, marcaDoArquivo(a)),
    el("td", { class: "col-nome" }, botaoNome(a), el("div", { class: "linha-resumo" },
      el("span", { class: "cartao-meta", texto: [paginas, tamanho(v.tamanho), data].filter(Boolean).join(" · ") }), selosDoCartao(v))),
    el("td", { class: "col-extra", texto: onde }),
    el("td", { class: "col-extra col-numero", texto: v.paginas != null ? String(v.paginas) : "" }),
    el("td", { class: "col-extra col-numero", texto: tamanho(v.tamanho) }),
    el("td", { class: "col-extra", texto: data, title: `Criado em ${quando(a.criado_em)}` }),
    el("td", { class: "col-extra" }, selosDoCartao(v)),
    el("td", { class: "col-acoes" }, botaoMais(a)));
  ligarCliques(tr, a);
  return tr;
}

/** Ordem e formato da lista. A escolha fica guardada neste navegador. */
function opcoesDaLista(conteudo) {
  const ordem = el("select", { class: "ordem-arquivos", id: "ordem-arquivos", "aria-label": "Ordenar por", title: "Ordenar por" },
    ORDENS.map(([valor, texto]) => el("option", { value: valor, texto })));
  ordem.value = estado.ordem;
  ordem.addEventListener("change", async () => {
    estado.ordem = ordem.value;
    lembrar("autospdf.ordem", estado.ordem);
    const lista = $("#grade-arquivos");
    if (lista) lista.setAttribute("aria-busy", "true");
    await trocarLista();
    const novo = $("#ordem-arquivos"); if (novo) novo.focus();
  });
  const formatos = el("div", { class: "vistas formatos", role: "group", "aria-label": "Formato da lista" },
    [["grade", "Grade"], ["lista", "Lista"]].map(([modo, texto]) => el("button", { type: "button", id: "formato-" + modo,
      class: "vista-botao" + (estado.modo === modo ? " ativo" : ""), "aria-pressed": estado.modo === modo ? "true" : "false", texto,
      onclick: () => {
        estado.modo = modo;
        lembrar("autospdf.lista", modo);
        desenharGrade(conteudo);
        const novo = $("#formato-" + modo); if (novo) novo.focus();
      } })));
  return el("div", { class: "opcoes-lista" }, ordem, formatos);
}

/** Menu "⋮" do cartão: ações rápidas sobre o arquivo. Renomear, mover e excluir só para o dono. */
function menuArquivo(a, ancora) {
  const v = a.versao_atual;
  abrirMenu(ancora, [
    { rotulo: "Visualizar", icone: "olho", acao: () => visualizar(a) },
    { rotulo: "Detalhes", icone: "info", acao: () => app.abrirDetalhes(a.id) },
    ...saidasDoArquivo(a, v).map((s) => ({ ...s, rotulo: s.rotulo + (s.janela ? "…" : "") })),
    { rotulo: "Duplicar", icone: "copiar", acao: () => app.duplicarArquivo(a) },
    { rotulo: app.posicaoSelecao(a.id) >= 0 ? "Tirar da seleção" : "Selecionar", icone: "selecionar-todos", acao: () => app.alternarSelecao(a) },
    ...(a.sou_dono ? ["-",
      { rotulo: "Renomear…", icone: "renomear", acao: () => app.renomearArquivo(a) },
      { rotulo: "Mover para pasta…", icone: "mover", acao: () => app.moverArquivo(a) },
      "-",
      { rotulo: "Excluir…", icone: "lixeira", perigo: true, acao: () => app.excluirArquivo(a) }] : []),
  ], { rotulo: `Ações de “${a.nome}”` });
}

function atualizarCartoes() {
  for (const c of document.querySelectorAll(".item-arquivo[data-doc]")) {
    const pos = app.posicaoSelecao(c.dataset.doc);
    c.classList.toggle("selecionado", pos >= 0);
    c.classList.toggle("aberto", estado.gaveta === c.dataset.doc);
    const cx = c.querySelector(".caixa-cartao"); if (cx) cx.checked = pos >= 0;
    const o = c.querySelector(".ordem-cartao"); if (o) o.textContent = pos >= 0 ? String(pos + 1) : "";
  }
}
app.atualizarCartoes = atualizarCartoes;

// ------------------------------------------------------------------ envio de arquivos
/** Pasta que recebe os envios: a pasta aberta em Meus arquivos (ou a raiz). */
const pastaDeEnvio = () => (estado.escopo === "meus" && estado.pasta ? estado.pasta : "/");
/** Automação que monitora a pasta (cache de GET /automacoes; vazio se o recurso não existir). */
const monitorada = (pasta) => (estado.pastasMonitoradas && estado.pastasMonitoradas.get(pasta)) || null;

/** Envios para uma pasta monitorada disparam a automação dela: avisa e acompanha os trabalhos em segundo plano. */
/** Também usado pela importação do Nextcloud (nextcloud.js), que não importa este módulo. */
app.avisarAutomacoes = avisarAutomacoes;
function avisarAutomacoes(iniciadas, naoExecutadas) {
  const porNome = new Map();
  for (const j of iniciadas) porNome.set(j.nome, (porNome.get(j.nome) || 0) + 1);
  for (const [nome, qtd] of porNome) avisar(qtd > 1 ? `Automação “${nome}” iniciada para ${qtd} arquivos.` : `Automação “${nome}” iniciada.`, "info");
  for (const j of naoExecutadas) avisar(`Automação “${j.nome}” não executada para “${j.arquivo}”: ${j.motivo || "motivo não informado"}.`, "erro", { duracao: 12000 });
  const seguir = iniciadas.filter((j) => j.trabalho_id).slice(0, 20);
  if (!seguir.length) return;
  Promise.allSettled(seguir.map((j) => acompanharTrabalho(j.trabalho_id))).then(async (rs) => {
    const concluidos = rs.filter((r) => r.status === "fulfilled" && r.value.estado === "concluido").length;
    await app.carregarArquivos();
    app.atualizarTudo();
    if (seguir.length === 1) {
      const t = rs[0].status === "fulfilled" ? rs[0].value : null;
      avisar(t && t.estado === "concluido" ? `Automação “${seguir[0].nome}” concluída para “${seguir[0].arquivo}”.`
        : `Automação “${seguir[0].nome}” para “${seguir[0].arquivo}”: ${t ? (SITUACAO[t.estado] || t.estado) + (t.erro ? ` — ${t.erro.mensagem}` : "") : "acompanhe em Atividade"}.`,
      t && t.estado === "concluido" ? "ok" : "erro", { duracao: 10000 });
    } else avisar(`Automações concluídas: ${concluidos} de ${seguir.length}.${concluidos < seguir.length ? " Veja os detalhes em Atividade." : ""}`, concluidos === seguir.length ? "ok" : "erro", { duracao: 10000 });
  });
}

const MAX_IMAGENS = 50;
const FORMATOS_OFFICE = ["docx", "xlsx", "pptx", "doc", "dot", "xls", "xlt", "ppt", "pps", "pot", "odt", "ods", "odp", "rtf", "csv", "txt"];
// Os arquivos com macro também vão ao servidor, que só os converte com o aceite de riscos da pessoa (ADR 67).
const ehOffice = (f) => FORMATOS_OFFICE.some((x) => f.name.toLowerCase().endsWith("." + x)) || /\.(docm|dotm|xlsm|xltm|xlsb|pptm|ppsm|potm)$/i.test(f.name);
// Convertidos pela plataforma, que nunca busca nada fora do arquivo (imagens externas, scripts e folhas de estilo ficam de fora).
const FORMATOS_DOCUMENTO = ["html", "htm", "md", "markdown", "eml", "msg", "svg", "epub", "cbz"];
const ehEmail = (f) => /\.(eml|msg)$/i.test(f.name);
const ehHtml = (f) => /\.html?$/i.test(f.name);
const ehDocumento = (f) => FORMATOS_DOCUMENTO.some((x) => f.name.toLowerCase().endsWith("." + x));
const ehPdf = (f) => f.type === "application/pdf" || /\.pdf$/i.test(f.name);
const ehImagem = (f) => ["image/png", "image/jpeg", "image/tiff"].includes(f.type) || /\.(png|jpe?g|tiff?)$/i.test(f.name);
const ehFoto = (f) => ehImagem(f) || ehImagemDoNavegador(f);   // as que viram PDF juntas; WebP, GIF e BMP são convertidas antes
const aceito = (f) => ehPdf(f) || ehFoto(f) || ehOffice(f) || ehDocumento(f);

/** WebP, GIF e BMP viram PNG ou JPEG, na mesma posição da lista. O nome da que não der entra em `fora`, e o que a pessoa precisa saber, em `notas`. */
async function prepararImagens(imagens, destinos, fora, notas) {
  const prontas = [], falhas = [], total = imagens.filter((f) => !ehImagem(f)).length;
  const andamento = total ? cartao("Preparo das imagens") : null;
  let n = 0;
  try {
    for (const f of imagens) {
      if (ehImagem(f)) { prontas.push(f); continue; }
      andamento.andamento(n / total, `Convertendo a imagem ${++n} de ${total}…`);
      try {
        const { arquivo, aviso } = await paraPngOuJpeg(f);
        if (aviso) notas.push(`“${f.name}” ${aviso}`);
        destinos.set(arquivo, destinos.get(f));
        prontas.push(arquivo);
      } catch (e) { fora.push(`“${f.name}”`); falhas.push(`“${f.name}” não foi convertida: ${e.message}`); }
    }
  } finally { andamento?.remover(); }
  avisarFalhas(falhas, (outras) => `Outras ${outras} imagens também não foram convertidas.`);
  return prontas;
}

/** O limite é de cada PDF, e com pastas sai um por pasta: só a pasta que passa dele fica de fora. */
function semAsPastasGrandes(imagens, destinos, fora) {
  const somas = new Map(), recusadas = new Set();
  for (const f of imagens) somas.set(destinos.get(f), (somas.get(destinos.get(f)) || 0) + f.size);
  for (const [pasta, soma] of somas) {
    const recusa = passaDoLimite(soma, true);
    if (!recusa) continue;
    recusadas.add(pasta);
    fora.push(`a pasta ${pasta}`);
    avisar(`A soma das imagens${somas.size > 1 ? ` da pasta ${pasta}` : ""} ${recusa}`, "erro", { duracao: 0 });
  }
  return imagens.filter((f) => !recusadas.has(destinos.get(f)));
}

/**
 * Imagens (fotos, digitalizações) → um PDF novo na ordem escolhida no diálogo, ou um PDF por arquivo (POST /arquivos/de-imagens).
 * `destinos`: arquivo -> pasta; com mais de uma pasta (a do ZIP), sai um PDF por pasta. `fora` e `notas`: o que dizer antes de converter.
 */
async function converterImagens(imagens, destinos, fora, notas) {
  const aberta = pastaDeEnvio();
  const pastaDe = (f) => destinos.get(f);
  const pasta = pastaDe(imagens[0]);
  const porPasta = new Set(imagens.map(pastaDe)).size > 1;
  const grande = vaiEmPartes(new Blob(imagens));   // o andamento aparece fora do diálogo, que fecha
  let separados = null;   // "um PDF para cada arquivo": o que repetir em cada envio
  let r = await dialogo(`Converter ${plural(imagens.length, "imagem", "imagens")} em PDF`, (corpo, fechar) => {
    const ordem = [...imagens];
    const lista = el("ol", { class: "lista-imagens", "aria-label": "Ordem das páginas" });
    const mover = (i, delta) => {
      const [x] = ordem.splice(i, 1); ordem.splice(i + delta, 0, x); desenhar();
      const alvo = lista.children[i + delta].querySelector(`button[data-dir="${delta}"]`);
      (alvo.disabled ? lista.children[i + delta].querySelector("button:not(:disabled)") : alvo)?.focus();
    };
    const chamar = (f) => (porPasta ? `${f.name} (pasta ${pastaDe(f)})` : f.name);   // o nome primeiro: o corte da linha come o fim
    const desenhar = () => lista.replaceChildren(...ordem.map((f, i) => el("li", {}, icone("imagem", 16),
      el("span", { class: "imagem-nome", texto: chamar(f), title: chamar(f) }),
      el("span", { class: "sutil", texto: tamanho(f.size) }),
      botao(`Subir ${chamar(f)}`, { icone: "cima", soIcone: true, classe: "fantasma mini", desativado: i === 0, "data-dir": "-1", onclick: () => mover(i, -1) }),
      botao(`Descer ${chamar(f)}`, { icone: "baixo", soIcone: true, classe: "fantasma mini", desativado: i === ordem.length - 1, "data-dir": "1", onclick: () => mover(i, 1) }))));
    desenhar();
    const nome = el("input", { type: "text", value: imagens.length === 1 ? imagens[0].name.replace(/\.[^.]+$/, "") + ".pdf" : "Imagens.pdf", autocomplete: "off", maxlength: "200" });
    const escolha = (opcoes) => el("select", {}, ...opcoes.map(([v, t]) => el("option", { value: v, texto: t })));
    const ajuste = escolha([["maintainAspectRatio", "Página A4, sem distorcer a imagem"], ["fitDocumentToImage", "Página do tamanho da imagem"], ["fillPage", "Preencher a página A4 (pode distorcer)"]]);
    const cores = escolha([["color", "Coloridas"], ["greyscale", "Tons de cinza"], ["blackwhite", "Preto e branco"]]);
    const deitar = el("input", { type: "checkbox", id: "img-deitar", checked: true, "aria-describedby": "img-deitar-ajuda" });
    const saida = escolha([["um", porPasta ? "Um PDF para cada pasta" : "Juntar tudo num PDF só"], ["varios", "Um PDF para cada arquivo"]]);
    const erro = el("p", { class: "erro", role: "alert" });
    const ok = botao("Converter", { classe: "primario", tipo: "submit" });
    const campo = (rotulo, c) => el("label", { class: "campo" }, el("span", { class: "rotulo", texto: rotulo }), c);
    const campoNome = campo("Nome do PDF", nome);
    campoNome.hidden = porPasta;   // um por pasta: o nome vem da pasta
    saida.addEventListener("change", () => { campoNome.hidden = porPasta || saida.value === "varios"; });
    const form = el("form", { class: "formulario", novalidate: true },
      fora.length ? el("p", { class: "erro", role: "alert",
        texto: `${fora.length > 1 ? "Ficam" : "Fica"} de fora do PDF: ${fora.slice(0, 5).join(", ")}${fora.length > 5 ? ` e mais ${fora.length - 5}` : ""}.` }) : null,
      ...notas.slice(0, 5).map((texto) => el("p", { class: "ajuda", texto })),
      lista, imagens.length > 1 ? campo("O que gerar", saida) : null, campoNome,
      campo("Tamanho da página", ajuste), campo("Cores", cores),
      el("label", { class: "caixa", for: deitar.id }, deitar, el("span", { texto: "Deitar a página quando a imagem for larga" })),
      el("p", { class: "ajuda", id: "img-deitar-ajuda", texto: "Não muda nada quando a página tem o tamanho da imagem." }),
      el("p", { class: "ajuda", texto: porPasta ? "Os PDFs serão salvos em Meus arquivos, nas pastas do ZIP."
        : `O PDF será salvo em Meus arquivos${pasta !== "/" ? `, na pasta ${pasta}` : ""}.` }), erro,
      el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }), ok));
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault(); erro.textContent = ""; ok.disabled = true;
      const comum = { ajuste: ajuste.value, cores: cores.value, deitar: deitar.checked };
      if (saida.value === "varios" || porPasta) { separados = { ordem, comum, porArquivo: saida.value === "varios" }; fechar(null); return; }
      const enviar = () => enviarImagens(ordem, { nome: nome.value.trim() || "Imagens.pdf", pasta, ...comum });
      if (grande) { fechar(enviar); return; }
      try { fechar(await enviar()); }
      catch (e) { erro.textContent = e.message; ok.disabled = false; }
    });
    corpo.append(form);
  });
  if (separados) {
    const { ordem, comum, porArquivo } = separados;
    const rotulos = { gerundio: "Convertendo em PDF:", um: "PDF criado", varios: "PDFs criados" };
    if (porArquivo) {
      const um = (f, { pasta }) => enviarImagens([f], { nome: f.name.replace(/\.[^.]+$/, "") + ".pdf", pasta, ...comum });
      await enviarUmAUm(ordem, um, rotulos, pastaDe);
    } else {
      const pdfs = [...new Set(ordem.map(pastaDe))].map((destino) => {
        const dela = ordem.filter((f) => pastaDe(f) === destino);
        return { name: `${(destino !== aberta && destino.split("/").pop()) || "Imagens"}.pdf`, size: dela.reduce((s, f) => s + f.size, 0), dela, destino };
      });
      await enviarUmAUm(pdfs, (p, { pasta }) => enviarImagens(p.dela, { nome: p.name, pasta, ...comum }), rotulos, (p) => p.destino);
    }
    return;
  }
  if (r && grande) {
    try { r = await r(); }
    catch (e) { avisar(e.message, "erro", { duracao: 10000 }); return; }
  }
  if (!r) return;
  avisar(`“${r.nome}” criado em Meus arquivos${r.pasta !== "/" ? ` (pasta ${r.pasta})` : ""}.`, "ok");
  const au = r.automacao;
  avisarAutomacoes(au && au.estado === "enfileirada" ? [{ nome: au.nome, trabalho_id: au.trabalho_id, arquivo: r.nome }] : [],
    au && au.estado === "nao_executada" ? [{ nome: au.nome, motivo: au.motivo, arquivo: r.nome }] : []);
  await app.carregarArquivos();
  app.atualizarTudo();
}

/** O que fica de fora de um ZIP, com as mesmas regras do envio solto. */
function recusaNoZip() {
  let imagens = 0;
  return (nome, bytes) => {
    const f = { name: nome, type: "" };
    if (!aceito(f)) return "formato não aceito";
    const foto = !ehPdf(f) && ehFoto(f);
    if (foto && imagens >= MAX_IMAGENS) return `a conversão em PDF aceita até ${MAX_IMAGENS} imagens por vez`;
    const grande = passaDoLimite(bytes, !ehDocumento(f));
    if (!grande && foto) imagens++;
    return grande || "";
  };
}

app.enviarArquivos = async (arquivos) => {
  const todos = [...arquivos];
  const soltos = todos.filter((f) => !ehZip(f)), pasta = pastaDeEnvio();
  if (soltos.length) await enviarLote(soltos, new Map(soltos.map((f) => [f, pasta])));   // a pasta de agora: preparar as imagens demora, e a pessoa pode abrir outra
  for (const zip of todos.filter(ehZip)) {
    const aberto = await abrirZip(zip, { pasta, recusa: recusaNoZip(), monitorada: (p) => { const au = monitorada(p); return au && au.ativa !== false ? au : null; } });
    if (aberto) await enviarLote(aberto.arquivos, aberto.destinos, aberto.perdidos);
  }
};

/** `destinos`: arquivo -> pasta. `perdidos`: o que não saiu do ZIP. */
async function enviarLote(todos, destinos, perdidos = []) {
  const pastaDe = (f) => destinos.get(f);
  const pdfs = todos.filter(ehPdf);
  const imagens = todos.filter((f) => !ehPdf(f) && ehFoto(f));
  const office = todos.filter((f) => !ehPdf(f) && !ehFoto(f) && ehOffice(f));
  const documentos = todos.filter((f) => !ehPdf(f) && !ehFoto(f) && !ehOffice(f) && ehDocumento(f));
  const ignorados = todos.length - pdfs.length - imagens.length - office.length - documentos.length;
  if (ignorados) avisar(`${plural(ignorados, "arquivo ignorado", "arquivos ignorados")}: envie PDF, imagem PNG, JPEG, TIFF, WebP, GIF ou BMP, `
    + `documento do Office (${FORMATOS_OFFICE.join(", ")}), ${FORMATOS_DOCUMENTO.join(", ")} ou um ZIP com eles.`, "erro");
  if (pdfs.length) await enviarUmAUm(pdfs, enviarPdf, { gerundio: "Enviando", um: "arquivo enviado", varios: "arquivos enviados" }, pastaDe);
  const conversao = { gerundio: "Convertendo em PDF:", um: "documento convertido em PDF", varios: "documentos convertidos em PDF" };
  if (office.length) await enviarUmAUm(office, enviarOffice, conversao, pastaDe);
  if (documentos.length) {
    const escolhas = documentos.some((f) => ehEmail(f) || ehHtml(f)) ? await perguntarComoConverter(documentos) : {};
    const restam = escolhas ? documentos : documentos.filter((f) => !ehEmail(f) && !ehHtml(f));   // desistiu: só o que tinha escolha
    if (restam.length) await enviarUmAUm(restam, (f, o) => enviarDocumento(f, { ...o, ...escolhas }), conversao, pastaDe);
  }
  if (imagens.length > MAX_IMAGENS) avisar(`Converta até ${MAX_IMAGENS} imagens por vez (foram escolhidas ${imagens.length}).`, "erro");
  else if (imagens.length) {
    const fora = perdidos.filter((nome) => ehFoto({ name: nome, type: "" })).map((nome) => `“${nome}”`), notas = [];
    const cabem = semAsPastasGrandes(await prepararImagens(imagens, destinos, fora, notas), destinos, fora);
    if (cabem.length) await converterImagens(cabem, destinos, fora, notas);
  }
}

// Página da web → PDF (PDF-36, ADR 70). O botão só aparece quando a administração ligou o serviço que abre os endereços.
async function paginaDaWeb() {
  const pasta = estado.escopo === "meus" && estado.pasta ? estado.pasta : "/";
  const novo = await dialogo("Página da web em PDF", (corpo, fechar) => {
    const url = el("input", { type: "text", inputmode: "url", id: "url-pagina", placeholder: "www.exemplo.com.br/noticia", maxlength: "2000", autocomplete: "off", spellcheck: "false" });
    const situacao = el("p", { class: "ajuda", role: "status", "aria-live": "polite" });
    const converter = botao("Converter", { classe: "primario", onclick: async () => {
      const endereco = url.value.trim();
      if (!endereco) { url.focus(); return; }
      converter.disabled = url.disabled = true;
      situacao.className = "ajuda"; situacao.textContent = "Abrindo a página e convertendo. Isso pode levar até um minuto.";
      try { fechar(await api("POST", "/api/v1/arquivos/de-pagina", { url: endereco, pasta })); }
      catch (e) { situacao.className = "erro"; situacao.textContent = e.message; converter.disabled = url.disabled = false; url.focus(); }
    } });
    url.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); converter.click(); } });
    corpo.append(el("label", { class: "campo", for: "url-pagina" }, el("span", { class: "rotulo", texto: "Endereço da página" }), url),
      el("p", { class: "ajuda", texto: "Só páginas públicas, que abrem sem senha. Scripts não são executados: o que o site monta no navegador pode faltar. O PDF leva no alto o endereço e a hora da captura; isso não é certificação de autoria nem de data. O site visitado vê o endereço deste servidor." }),
      situacao, el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }), converter));
    setTimeout(() => url.focus(), 0);
  });
  if (!novo) return;
  await app.carregarArquivos(); app.atualizarTudo();
  avisar(`“${novo.nome}” foi criado.${novo.avisos.length ? ` ${novo.avisos.join(" ")}` : ""}`, novo.avisos.length ? "info" : "ok", { duracao: novo.avisos.length ? 15000 : 6000 });
}

/** E-mail: o que fazer com os anexos. Página HTML: o tamanho do conteúdo. Devolve null se a pessoa desistir. */
function perguntarComoConverter(documentos) {
  const emails = documentos.some(ehEmail), paginas = documentos.some(ehHtml);
  return dialogo("Como converter em PDF", (corpo, fechar) => {
    const anexos = el("select", {}, ...[["listar", "Só listar no fim do PDF"], ["guardar", "Guardar dentro do PDF"], ["salvar", "Salvar cada anexo em PDF como um documento"]]
      .map(([v, t]) => el("option", { value: v, texto: t })));
    const tamanhoDaPagina = el("input", { type: "number", min: "10", max: "300", step: "1", value: "100", inputmode: "numeric" });
    const erro = el("p", { class: "erro", role: "alert" });
    const campo = (id, rotulo, c, ajuda) => {
      c.setAttribute("aria-describedby", id);
      return [el("label", { class: "campo" }, el("span", { class: "rotulo", texto: rotulo }), c), el("p", { class: "ajuda", id, texto: ajuda })];
    };
    const form = el("form", { class: "formulario", novalidate: true },
      emails ? campo("conv-anexos", "Anexos do e-mail", anexos, "Guardar aceita até 20 anexos e 15 MB. O que ficar de fora é dito no fim do PDF.") : null,
      paginas ? campo("conv-tamanho", "Tamanho do conteúdo na folha (%)", tamanhoDaPagina, "De 10 a 300. Menor que 100 cabe mais em cada folha.") : null, erro,
      el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }), botao("Converter", { classe: "primario", tipo: "submit" })));
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const n = Number(tamanhoDaPagina.value);
      if (paginas && !(Number.isInteger(n) && n >= 10 && n <= 300)) { erro.textContent = "Informe um número inteiro de 10 a 300."; tamanhoDaPagina.focus(); return; }
      fechar({ anexos: anexos.value, tamanho: paginas ? n : 100 });
    });
    corpo.append(form);
  });
}

async function enviarDocumento(arq, { pasta, anexos = "listar", tamanho: conteudo = 100 }) {
  const recusa = passaDoLimite(arq.size, false);
  if (recusa) throw new Error(`O arquivo ${recusa}`);
  const f = new FormData(); f.append("arquivo", arq); f.append("pasta", pasta);
  if (ehEmail(arq) && anexos !== "listar") f.append("anexos", anexos);
  if (ehHtml(arq) && conteudo !== 100) f.append("tamanho_conteudo", conteudo);
  return api("POST", "/api/v1/arquivos/de-documento", f);
}

async function enviarUmAUm(arquivos, enviar, rotulos, pastaDe = null) {
  const aberta = pastaDeEnvio();
  const usadas = new Set();
  let ok = 0;
  const iniciadas = [], naoExecutadas = [];
  const progresso = el("div", { class: "aviso-flutuante aviso-info" }, icone("enviar", 16), el("p", { texto: `${rotulos.gerundio}…` }));
  $("#avisos").append(progresso);
  for (const [i, arq] of arquivos.entries()) {
    progresso.querySelector("p").textContent = `${rotulos.gerundio} ${i + 1} de ${arquivos.length}…`;
    progresso.hidden = vaiEmPartes(arq) && arquivos.length === 1; // o envio em partes tem o próprio andamento
    const pasta = pastaDe ? pastaDe(arq) : aberta;
    try {
      const r = await comAceiteDeRiscos(arq.name, (aceite) => enviar(arq, { pasta, aceite }));
      if (!r) continue; // a pessoa desistiu deste arquivo
      ok++;
      usadas.add(pasta);
      if (r && r.avisos && r.avisos.length) avisar(`“${arq.name}”: ${r.avisos.join(" ")}`, "info", { duracao: 15000 });
      const salvos = (r && r.anexos_salvos) || [];
      if (salvos.length) avisar(`“${arq.name}”: ${plural(salvos.length, "anexo salvo como documento", "anexos salvos como documentos")}.`, "ok");
      for (const x of [r, ...salvos]) {
        const au = x && x.automacao, arquivo = x === r ? arq.name : x.nome;
        if (au && au.estado === "enfileirada") iniciadas.push({ nome: au.nome, trabalho_id: au.trabalho_id, arquivo });
        else if (au && au.estado === "nao_executada") naoExecutadas.push({ nome: au.nome, motivo: au.motivo, arquivo });
      }
    }
    catch (e) { avisar(`“${arq.name}”: ${e.message}`, "erro", { duracao: 10000 }); }
  }
  progresso.remove();
  const [unica] = usadas;
  const onde = usadas.size > 1 ? " (nas pastas do ZIP)" : unica && unica !== "/" ? ` (pasta ${unica})` : "";
  if (ok) avisar(`${plural(ok, rotulos.um, rotulos.varios)} em Meus arquivos${onde}.`, "ok");
  avisarAutomacoes(iniciadas, naoExecutadas);
  await app.carregarArquivos();
  app.atualizarTudo();
}

$("#envio").addEventListener("change", (ev) => { const l = [...ev.target.files]; ev.target.value = ""; app.enviarArquivos(l); });

// Arrastar arquivos do computador para a bancada (somente na vista Arquivos).
(() => {
  const alvo = $("#conteudo");
  let profundidade = 0;
  const temArquivos = (ev) => ev.dataTransfer && [...ev.dataTransfer.types].includes("Files");
  const podeSoltar = () => alvo.dataset.vista === "arquivos" && estado.escopo !== "compartilhados";
  const sobrepor = (on) => {
    let s = $("#sobreposicao-soltar");
    if (on && !s) {
      s = el("div", { id: "sobreposicao-soltar", class: "sobreposicao-soltar" }, el("span", { class: "area-soltar-icone" }, icone("enviar", 30)),
        el("span", { texto: "Solte para enviar a Meus arquivos" }));
      alvo.append(s);
    } else if (!on && s) s.remove();
  };
  alvo.addEventListener("dragenter", (ev) => { if (!temArquivos(ev) || !podeSoltar()) return; ev.preventDefault(); profundidade++; sobrepor(true); });
  alvo.addEventListener("dragover", (ev) => { if (!temArquivos(ev) || !podeSoltar()) return; ev.preventDefault(); ev.dataTransfer.dropEffect = "copy"; });
  alvo.addEventListener("dragleave", (ev) => { if (!temArquivos(ev)) return; profundidade = Math.max(0, profundidade - 1); if (!profundidade) sobrepor(false); });
  alvo.addEventListener("drop", (ev) => {
    if (!temArquivos(ev) || !podeSoltar()) return;
    ev.preventDefault(); profundidade = 0; sobrepor(false);
    app.enviarArquivos(ev.dataTransfer.files);
  });
})();

// ------------------------------------------------------------------ painel "Biblioteca" (seções Arquivos e Compartilhados)
function arvorePastas() {
  const contagem = new Map();
  for (const x of estado.resumo.pastas) {
    let cam = "";
    for (const p of x.pasta.split("/").filter(Boolean)) { cam += "/" + p; contagem.set(cam, (contagem.get(cam) || 0) + x.arquivos); }
  }
  return [...contagem.entries()].sort((x, y) => x[0].localeCompare(y[0], "pt-BR"));
}

app.listarPastas = () => arvorePastas().map(([c]) => c);

app.painelBiblioteca = (painel) => {
  painel.replaceChildren();
  // Pastas monitoradas por automações: carrega uma vez e redesenha o painel para mostrar as marcas.
  if (!estado.pastasMonitoradas && app.carregarAutomacoes && !estado.carregandoMonitoradas) {
    estado.carregandoMonitoradas = true;
    app.carregarAutomacoes().then(() => { if (["arquivos", "compartilhados"].includes(estado.secao) && painel.isConnected) app.painelBiblioteca(painel); });
  }
  const { meus, compartilhados: deOutros, donos } = estado.resumo;
  const cab = el("div", { class: "painel-cabecalho" }, el("h2", { class: "painel-titulo", texto: estado.secao === "arquivos" ? "Meus arquivos" : "Compartilhados comigo" }));
  const corpo = el("div", { class: "painel-rolagem" });

  const fontes = el("nav", { class: "lista-nav", "aria-label": "Fontes de arquivos" });
  const itemFonte = (rotulo, ic, ativo, n, onclick) => el("button", { type: "button", class: "nav-item" + (ativo ? " ativo" : ""), "aria-current": ativo ? "true" : null, onclick },
    icone(ic, 16), el("span", { class: "nav-rotulo", texto: rotulo }), n != null ? el("span", { class: "nav-contagem", texto: String(n) }) : null);
  fontes.append(
    itemFonte("Meus arquivos", "pasta", estado.secao === "arquivos" && !app.vistaExterna(), meus, () => { app.ir("arquivos"); if (app.vistaExterna()) { estado.vista = "arquivos"; app.atualizarTudo(); } }),
    itemFonte("Compartilhados comigo", "compartilhado", estado.secao === "compartilhados", deOutros, () => app.ir("compartilhados")));
  if (estado.nextcloud && estado.nextcloud.habilitado)
    fontes.append(itemFonte("Nextcloud", "nuvem", estado.vista === "nextcloud", null, () => { app.ir("arquivos", { vista: "nextcloud" }); }));
  for (const n of estado.nuvens || [])
    fontes.append(itemFonte(n.nome, "nuvem", estado.vista === "nuvem-" + n.id, null, () => { app.ir("arquivos", { vista: "nuvem-" + n.id }); }));
  corpo.append(el("h3", { class: "secao-painel", texto: "Fontes" }), fontes);

  if (estado.secao === "arquivos") {
    const pastas = el("nav", { class: "lista-nav", "aria-label": "Pastas" });
    pastas.append(itemFonte("Todas as pastas", "pasta", !estado.pasta, meus, () => { estado.pasta = null; app.atualizarTudo(); }));
    for (const [cam, n] of arvorePastas()) {
      const nivel = cam.split("/").length - 2;
      const b = itemFonte(cam.split("/").pop(), "pasta", estado.pasta === cam, n, () => { estado.pasta = cam; if (app.vistaExterna()) estado.vista = "arquivos"; app.atualizarTudo(); });
      b.classList.add("recuo-" + Math.min(nivel, 4));
      b.title = cam;
      const au = monitorada(cam);
      if (au) {
        b.title = `${cam} — monitorada pela automação “${au.nome}”${au.ativa === false ? " (inativa)" : ""}`;
        b.querySelector(".nav-rotulo").after(el("span", { class: "marca-monitorada" + (au.ativa === false ? " inativa" : ""), "aria-label": "monitorada por automação" }, icone("automacao", 12)));
      }
      const acoes = botao(`Ações da pasta ${cam}`, { icone: "mais-opcoes", soIcone: true, classe: "fantasma mini", "aria-haspopup": "menu", "aria-expanded": "false",
        onclick: (ev) => abrirMenu(ev.currentTarget, [
          { rotulo: "Nova pasta aqui dentro…", icone: "mais", acao: () => pedirNovaPasta(cam) },
          { rotulo: "Renomear…", icone: "editar", acao: () => renomearPasta(cam) },
          "-",
          { rotulo: "Excluir pasta", icone: "lixeira", perigo: true, acao: () => excluirPasta(cam) },
        ], { rotulo: `Ações da pasta ${cam}` }) });
      pastas.append(el("div", { class: "nav-linha" }, b, acoes));
    }
    const novaPasta = botao("Nova pasta", { icone: "mais", classe: "fantasma pequeno", onclick: () => pedirNovaPasta() });
    corpo.append(el("div", { class: "secao-painel-linha" }, el("h3", { class: "secao-painel", texto: "Pastas" }), novaPasta), pastas,
      el("p", { class: "ajuda", texto: "Os envios vão para a pasta escolhida acima." }));
  } else {
    const nav = el("nav", { class: "lista-nav", "aria-label": "Quem compartilhou" });
    nav.append(itemFonte("Todas as pessoas", "equipe", !estado.dono, deOutros, () => { estado.dono = null; app.atualizarTudo(); }));
    for (const d of [...donos].sort((x, y) => x.nome.localeCompare(y.nome, "pt-BR")))
      nav.append(itemFonte(d.nome, "usuario", !!estado.dono && estado.dono.id === d.id, d.arquivos, () => { estado.dono = { id: d.id, nome: d.nome }; app.atualizarTudo(); }));
    corpo.append(el("h3", { class: "secao-painel", texto: "Compartilhado por" }), nav);
  }

  corpo.append(el("div", { class: "secao-painel-linha" }, el("h3", { class: "secao-painel", texto: "Seleção" }),
    el("span", { class: "sutil", id: "conta-selecao-biblioteca" })), el("div", { id: "selecao-biblioteca" }));
  painel.append(cab, corpo);
  desenharSelecaoBiblioteca();
};

function desenharSelecaoBiblioteca() {
  const alvo = $("#selecao-biblioteca");
  if (!alvo) return;
  alvo.replaceChildren();
  const conta = $("#conta-selecao-biblioteca");
  if (conta) conta.textContent = estado.selecao.length ? String(estado.selecao.length) : "";
  if (!estado.selecao.length) { alvo.append(el("p", { class: "ajuda", texto: "Marque arquivos na grade. A ordem da seleção é a ordem usada pelas ferramentas." })); return; }
  alvo.append(app.listaSelecao({ compacta: true }),
    botao("Usar em uma ferramenta", { icone: "ferramentas", classe: "secundario largo", onclick: () => app.ir("ferramentas") }));
}

/** Pede um nome de pasta e o passa a `gravar`, que devolve o caminho. Devolve null se a pessoa desistir. */
function pedirNomeDePasta(titulo, { valor = "", ajuda, acao, gravar }) {
  return dialogo(titulo, (corpo, fechar) => {
    const entrada = el("input", { type: "text", maxlength: "100", required: true, autocomplete: "off", value: valor });
    const erro = el("p", { class: "erro", role: "alert" });
    const form = el("form", { class: "formulario" },
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Nome da pasta" }), entrada),
      el("p", { class: "ajuda", texto: ajuda }),
      erro, el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }), botao(acao, { classe: "primario", tipo: "submit" })));
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const n = entrada.value.trim().replace(/[\\/]+/g, "-");
      if (!n || n === "." || n === "..") { erro.textContent = "Informe um nome válido."; return; }
      try { fechar((await gravar(n)).pasta); }
      catch (e) { erro.textContent = e.message; entrada.focus(); }
    });
    corpo.append(form);
    setTimeout(() => { entrada.focus(); entrada.select(); }, 0);
  });
}

async function pedirNovaPasta(dentro = estado.pasta || "") {
  const caminho = await pedirNomeDePasta("Nova pasta", { acao: "Criar",
    ajuda: dentro ? `Será criada dentro de ${dentro}.` : "Será criada em Meus arquivos. Para criar dentro de outra pasta, use o menu ao lado dela.",
    gravar: (nome) => api("POST", "/api/v1/pastas", { caminho: `${dentro}/${nome}` }) });
  if (!caminho) return;
  estado.pasta = caminho;
  await app.carregarArquivos();
  app.atualizarTudo();
}

async function renomearPasta(caminho) {
  const novo = await pedirNomeDePasta("Renomear pasta", { valor: caminho.split("/").pop(), acao: "Renomear",
    ajuda: "Os arquivos e as pastas de dentro vão junto. Se uma automação monitora esta pasta, ela continua valendo com o nome novo.",
    gravar: (nome) => api("POST", "/api/v1/pastas/renomear", { caminho, nome }) });
  if (!novo || novo === caminho) return;
  if (estado.pasta === caminho || (estado.pasta || "").startsWith(caminho + "/")) estado.pasta = novo + estado.pasta.slice(caminho.length);
  avisar(`Pasta renomeada para “${novo.split("/").pop()}”.`, "ok");
  await Promise.all([app.carregarArquivos(), app.carregarAutomacoes ? app.carregarAutomacoes(true) : null]);
  app.atualizarTudo();
}

/** O servidor só exclui pasta vazia; se não for o caso, a mensagem dele diz o que fazer antes. */
async function excluirPasta(caminho) {
  try { await api("POST", "/api/v1/pastas/excluir", { caminho }); }
  catch (e) { avisar(e.message, "erro"); return; }
  avisar(`Pasta “${caminho}” excluída.`, "ok");
  if (estado.pasta === caminho) estado.pasta = null;
  await app.carregarArquivos();
  app.atualizarTudo();
}

// ------------------------------------------------------------------ renomear e mover (PATCH /api/v1/arquivos/{id})
/** Normaliza um caminho de pasta digitado ("Processos / 2026/") para "/Processos/2026". */
function normalizarPasta(texto) {
  if (/\\/.test(texto)) throw new Error("Use “/” para separar pastas.");
  const partes = String(texto).split("/").map((x) => x.trim()).filter(Boolean);
  for (const x of partes) {
    if (x === "." || x === "..") throw new Error("Nome de pasta inválido.");
    if (x.length > 120) throw new Error("Nome de pasta longo demais.");
  }
  return "/" + partes.join("/");
}
app.normalizarPasta = normalizarPasta;

async function aposAlterar(docId) {
  await app.carregarArquivos();
  app.atualizarTudo();
  if (estado.gaveta === docId && app.recarregarDetalhes) app.recarregarDetalhes();
}

app.renomearArquivo = async (a) => {
  const r = await dialogo("Renomear arquivo", (corpo, fechar) => {
    const id = "renomear-" + a.id;
    const entrada = el("input", { type: "text", id, maxlength: "255", required: true, autocomplete: "off", spellcheck: "false" });
    entrada.value = a.nome;
    const erro = el("p", { class: "erro", role: "alert" });
    const salvar = botao("Renomear", { classe: "primario", tipo: "submit" });
    const form = el("form", { class: "formulario", novalidate: true },
      el("label", { class: "campo", for: id }, el("span", { class: "rotulo", texto: "Novo nome" }), entrada),
      el("p", { class: "ajuda", texto: "Só o nome muda: versões, verificações e compartilhamentos continuam os mesmos." }),
      erro, el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }), salvar));
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      erro.textContent = "";
      const nome = entrada.value.trim();
      if (!nome) { erro.textContent = "Informe o novo nome."; entrada.focus(); return; }
      if (/[\\/]/.test(nome)) { erro.textContent = "O nome não pode conter barras. Para mudar de pasta, use “Mover para pasta”."; entrada.focus(); return; }
      if (nome === a.nome) { fechar(null); return; }
      salvar.disabled = true;
      try { fechar(await api("PATCH", `/api/v1/arquivos/${a.id}`, { nome })); }
      catch (e) { erro.textContent = e.message; salvar.disabled = false; entrada.focus(); }
    });
    corpo.append(form);
    setTimeout(() => {
      entrada.focus();
      const fim = /\.pdf$/i.test(a.nome) ? a.nome.length - 4 : a.nome.length; // seleciona o nome sem a extensão
      entrada.setSelectionRange(0, fim);
    }, 0);
  });
  if (!r) return;
  avisar(`Arquivo renomeado para “${r.nome}”.`, "ok");
  await aposAlterar(a.id);
};

/** Diálogo da pasta de destino, para um arquivo ou vários. `atual` é a pasta de onde sai (null: de várias). `enviar(pasta)` faz o
 * pedido: o que ela devolver fecha o diálogo, e o erro dela aparece nele. */
app.pedirPasta = ({ id, texto, atual, enviar }) => dialogo("Mover para pasta", (corpo, fechar) => {
  const idSel = "mover-pasta-" + id, idNova = "mover-nova-" + id;
  const pastas = new Set(["/", ...arvorePastas().map(([c]) => c)]);
  if (estado.pasta) pastas.add(estado.pasta);
  const sel = el("select", { id: idSel });
  for (const c of [...pastas].sort((x, y) => x.localeCompare(y, "pt-BR"))) {
    const nivel = c === "/" ? 0 : c.split("/").length - 1;
    sel.append(el("option", { value: c, texto: (c === "/" ? "Meus arquivos (raiz)" : "\u2003".repeat(nivel - 1) + c.split("/").pop()) + (c === atual ? " (atual)" : "") }));
  }
  sel.value = atual ?? "/";
  const nova = el("input", { type: "text", id: idNova, maxlength: "200", autocomplete: "off", placeholder: "opcional — ex.: 2026/Recursos" });
  const previa = el("p", { class: "ajuda previa-destino", "aria-live": "polite" });
  const erro = el("p", { class: "erro", role: "alert" });
  const mover = botao("Mover", { classe: "primario", tipo: "submit" });
  const destino = () => normalizarPasta(`${sel.value}/${nova.value}`);
  const atualizar = () => {
    erro.textContent = "";
    try { const d = destino(); previa.textContent = `Destino: ${d === "/" ? "raiz de Meus arquivos" : d}`; mover.disabled = d === atual; }
    catch (e) { previa.textContent = ""; erro.textContent = e.message; mover.disabled = true; }
  };
  sel.addEventListener("change", atualizar);
  nova.addEventListener("input", atualizar);
  const form = el("form", { class: "formulario", novalidate: true },
    el("p", { class: "texto-dialogo", texto }),
    el("label", { class: "campo", for: idSel }, el("span", { class: "rotulo", texto: "Pasta de destino" }), sel),
    el("label", { class: "campo", for: idNova }, el("span", { class: "rotulo", texto: "Nova subpasta dentro dela" }), nova),
    previa, erro,
    el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }), mover));
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    let pasta;
    try { pasta = destino(); } catch (e) { erro.textContent = e.message; return; }
    if (pasta === atual) { erro.textContent = "O arquivo já está nessa pasta."; return; }
    mover.disabled = true;
    try { fechar(await enviar(pasta)); }
    catch (e) { erro.textContent = e.message; mover.disabled = false; }
  });
  corpo.append(form);
  atualizar();
  setTimeout(() => sel.focus(), 0);
});

app.moverArquivo = async (a) => {
  const atual = a.pasta || "/";
  const r = await app.pedirPasta({ id: a.id, atual, texto: `“${a.nome}” está em ${atual === "/" ? "Meus arquivos (raiz)" : atual}.`,
    enviar: (pasta) => api("PATCH", `/api/v1/arquivos/${a.id}`, { pasta }) });
  if (!r) return;
  avisar(`“${r.nome}” movido para ${r.pasta === "/" ? "a raiz de Meus arquivos" : r.pasta}.`, "ok");
  await aposAlterar(a.id);
};

app.duplicarArquivo = async (a) => {
  let r;
  try { r = await api("POST", `/api/v1/arquivos/${a.id}/duplicar`); }
  catch (e) { avisar(`“${a.nome}” não foi duplicado: ${e.message}`, "erro", { duracao: 10000 }); return; }
  avisar(`Cópia criada em Meus arquivos: “${r.nome}”${r.pasta !== "/" ? ` (pasta ${r.pasta})` : ""}.`, "ok");
  const au = r.automacao;
  avisarAutomacoes(au && au.estado === "enfileirada" ? [{ nome: au.nome, trabalho_id: au.trabalho_id, arquivo: r.nome }] : [],
    au && au.estado === "nao_executada" ? [{ nome: au.nome, motivo: au.motivo, arquivo: r.nome }] : []);
  await app.carregarArquivos([r.id]);
  app.atualizarTudo();
};
