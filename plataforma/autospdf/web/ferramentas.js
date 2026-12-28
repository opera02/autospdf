// Painel de ferramentas (à moda do ToolPanel/ToolPicker do Stirling-PDF v2): busca, categorias e,
// ao escolher uma ferramenta, o formulário de opções gerado a partir do catálogo do servidor.

import { $, api, app, avisar, avisosDe, baixarComo, baixarResultado, botao, comAceiteDeRiscos, resultadoDisponivel, dialogo, el, estado, executarLote,
  executarOperacao, MAX_LOTE, nomeDocumento, nomeOperacao, operacao, pedeAtencao, plural, quando, recusaDasAreas, resumoLote, resumoTrabalho, ROTULO_VERIF,
  SITUACAO, seloVerificacao, tamanho, TERMINAIS, tipoArquivo, vazio, versaoEntrada, revelarFase } from "./base.js";
import { icone, iconeOperacao } from "./icones.js";
import { avisoIcp, cartaoIcp } from "./icp.js";
import { abrirRelatorioVerificacao, cartaoVerificacao, imprimir } from "./verificacao.js";

const ORDEM_GRUPOS = ["Organizar", "Layout da página", "Editar", "Formulários", "Anexos", "Segurança", "Revisão", "Assinatura", "Otimizar", "Converter", "Automação", "Avançado"];
// Atalhos do topo da lista, como as recomendadas do Stirling. O que a pessoa favoritar sai daqui e vai para "Favoritas".
const RECOMENDADAS = ["unir", "dividir", "organizar_paginas", "comprimir", "ocr", "pdf_para_word", "tarjar_texto", "assinar_certificado"];
const CHAVE_GRUPOS = "autospdf.grupos";
// Ferramenta "Automatizar" (como o Automate do Stirling): não é uma operação do catálogo; a execução usa executar_automacao.
export const ID_AUTOMATIZAR = "automatizar";
const AUTOMATIZAR = { id: ID_AUTOMATIZAR, nome: "Automatizar", grupo: "Automação",
  descricao: "Encadeia ferramentas e aplica todas de uma vez, ou automaticamente aos PDFs enviados a uma pasta." };
// aplicar_revisao_ocr só sai da tela de revisão (revisao_ocr.js), a partir do resultado de ler_ocr; editar_paragrafos,
// do editor de texto (editor_texto.js), a partir do resultado de ler_paragrafos.
const OCULTAS_NA_LISTA = new Set(["executar_automacao", "aplicar_revisao_ocr", "editar_paragrafos"]);
// Parâmetros que dependem de um arquivo específico: a ferramenta não roda em lote.
const TIPOS_SEM_LOTE = new Set(["regioes", "marcadores", "plano_paginas", "campos_valores", "campos_novos", "campos_alteracoes", "anexo", "anexos", "desenhos"]);
// Ferramentas em que se desenha ou se aponta na página: abrem o Visualizador.
const TIPOS_NA_PAGINA = new Set(["regioes", "campos_valores", "campos_novos", "campos_alteracoes", "desenhos"]);
const OCUPADO = ["enviando", "pendente", "executando", "lote"];
const ocupada = (x) => !!(x && OCUPADO.includes(x.fase));
// Igual ao do servidor (catalogo.py): 3 | 3-5 | 8- | pares | ímpares, separados por vírgula, ou todas ("all" na API e no que já estava salvo).
const TRECHO = "(?:\\d+(?:\\s*-(?:\\s*\\d+)?)?|pares|[ií]mpares)";
const PAGINAS_RE = new RegExp(`^\\s*(?:all|todas|${TRECHO}(?:\\s*,\\s*${TRECHO})*)\\s*$`, "i");
const PARAM_OCULTO = "confirmar_alteracao_assinado";

// Erros do servidor que pertencem a um campo específico do formulário (mostrados junto ao campo).
const CAMPO_DO_ERRO = { senha_certificado_incorreta: "senha_certificado", certificado_expirado: "certificado", certificado_bloqueado: "certificado",
  certificado_ainda_nao_valido: "certificado", area_pequena: "area_carimbo", campo_ja_assinado: "campo_assinatura", campo_sem_lugar: "campo_assinatura",
    digitos_insuficientes: "digitos", anexo_repetido: "novo_nome" };
/** Ferramentas só aparecem na interface se o catálogo disser que valem para o canal "web". */
const naWeb = (op) => !Array.isArray(op.canais) || op.canais.includes("web");

let busca = "";
let gruposAbertos = lerGruposAbertos(); // nomes dos grupos abertos neste navegador; começam recolhidos
let execucao = null;   // { opId, fase, trabalho, erro, confirmacao, sinal, params }
let leitores = [];     // [{ nome, ler }] do formulário aberto
let marcadores = { doc: null, itens: [], carregado: false, origem: "" };

// ------------------------------------------------------------------ favoritas e grupos
function lerGruposAbertos() {
  try { const g = JSON.parse(localStorage.getItem(CHAVE_GRUPOS)); return new Set(Array.isArray(g) ? g : []); }
  catch { return new Set(); }
}
function guardarGruposAbertos() {
  try { localStorage.setItem(CHAVE_GRUPOS, JSON.stringify([...gruposAbertos])); } catch { /* modo privado */ }
}

/** Ferramentas que a pessoa vê na lista (fora as internas e as de outros canais). */
const naLista = () => (estado.operacoes.length ? [...estado.operacoes, AUTOMATIZAR].filter((op) => naWeb(op) && !OCULTAS_NA_LISTA.has(op.id)) : []);
const favoritas = () => ((estado.eu && estado.eu.preferencias && estado.eu.preferencias.favoritas) || []);

/** Estrela que põe ou tira a ferramenta das favoritas da conta. `aoMudar` redesenha quem a mostra. */
function botaoFavorita(op, aoMudar) {
  const marcada = favoritas().includes(op.id);
  return botao(`Favoritar ${op.nome}`, { icone: "estrela", soIcone: true, classe: "fantasma pequeno favoritar", "aria-pressed": marcada ? "true" : "false",
    titulo: marcada ? "Tirar das favoritas" : "Pôr nas favoritas", onclick: async () => {
      const antes = favoritas();
      const existentes = new Set(naLista().map((x) => x.id)); // uma ferramenta que saiu do catálogo não volta para o servidor
      const depois = marcada ? antes.filter((x) => x !== op.id) : [...antes, op.id];
      const gravar = (lista) => { estado.eu.preferencias = { ...estado.eu.preferencias, favoritas: lista }; aoMudar(); };
      gravar(depois);
      try { await api("PATCH", "/api/v1/eu/preferencias", { favoritas: depois.filter((x) => existentes.has(x)) }); }
      catch (e) { gravar(antes); avisar(e.message, "erro"); }
    } });
}

// ------------------------------------------------------------------ painel
app.painelFerramentas = (painel) => {
  painel.replaceChildren();
  if (estado.ferramenta === ID_AUTOMATIZAR && app.painelAutomacao) { app.painelAutomacao(painel); return; }
  const op = estado.ferramenta && operacao(estado.ferramenta);
  if (op && naWeb(op)) desenharOpcoes(painel, op);
  else { estado.ferramenta = null; desenharLista(painel); }
};

const semAcento = (x) => (x || "").toLocaleLowerCase("pt-BR").normalize("NFD").replace(/\p{Diacritic}/gu, "");
const correspondem = (op, termo) => !termo || [op.nome, op.descricao, op.grupo, op.id].some((x) => semAcento(x).includes(semAcento(termo)));

function desenharLista(painel) {
  const cab = el("div", { class: "painel-cabecalho" }, el("h2", { class: "painel-titulo", texto: "Ferramentas" }));
  const entrada = el("input", { type: "search", id: "busca-ferramentas", placeholder: "Buscar ferramenta…", "aria-label": "Buscar ferramenta", value: busca, autocomplete: "off" });
  const lista = el("div", { class: "painel-rolagem lista-ferramentas", id: "lista-ferramentas" });
  entrada.addEventListener("input", () => { busca = entrada.value; preencherLista(lista); });
  entrada.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      const primeiro = busca.trim() && lista.querySelector(".item-ferramenta:not([aria-disabled=true])");
      if (primeiro) { ev.preventDefault(); primeiro.click(); }
    } else if (ev.key === "ArrowDown") {
      const primeiro = lista.querySelector(".item-ferramenta"); if (primeiro) { ev.preventDefault(); primeiro.focus(); }
    }
  });
  lista.addEventListener("keydown", (ev) => {
    if (!["ArrowDown", "ArrowUp"].includes(ev.key)) return;
    const itens = [...lista.querySelectorAll(".item-ferramenta, .grupo-cabeca")].filter((x) => x.offsetParent); // sem os grupos fechados
    const i = itens.indexOf(document.activeElement);
    if (i < 0) return;
    ev.preventDefault();
    if (ev.key === "ArrowUp" && i === 0) entrada.focus();
    else (itens[ev.key === "ArrowDown" ? Math.min(i + 1, itens.length - 1) : i - 1]).focus();
  });
  const rodape = el("div", { class: "painel-rodape" }, el("p", { class: "sutil", id: "resumo-selecao-lista" }));
  painel.append(cab, el("div", { class: "painel-busca" }, el("div", { class: "campo-busca" }, icone("busca", 16), entrada)), lista, rodape);
  preencherLista(lista);
  atualizarResumoLista();
}

function preencherLista(lista) {
  lista.replaceChildren();
  const grupos = new Map();
  const todas = naLista();
  const procurando = !!busca.trim();
  for (const op of todas) {
    if (!correspondem(op, busca.trim())) continue;
    if (!grupos.has(op.grupo)) grupos.set(op.grupo, []);
    grupos.get(op.grupo).push(op);
  }
  const nomes = [...grupos.keys()].sort((a, b) => {
    const ia = ORDEM_GRUPOS.indexOf(a), ib = ORDEM_GRUPOS.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b, "pt-BR");
  });
  if (!nomes.length) { lista.append(vazio(estado.operacoes.length ? "Nenhuma ferramenta encontrada." : "O catálogo de operações não pôde ser carregado.", "busca")); return; }
  const linhas = (id, ops, detalhada) => el("ul", { class: "grupo-ferramentas", id: "lista-" + id, "aria-labelledby": id }, ops.map((op) => linhaFerramenta(op, id, detalhada)));
  const idGrupo = (g) => "grupo-" + g.normalize("NFD").replace(/[^\w]/g, "");
  if (procurando) {   // primeiro as que têm o termo no nome; as que só falam dele vêm depois
    const noNome = (op) => semAcento(op.nome).includes(semAcento(busca.trim()));
    const outras = nomes.flatMap((g) => grupos.get(g)).filter((op) => !noNome(op));
    const separar = todas.some(noNome);
    for (const g of nomes) {
      const ops = separar ? grupos.get(g).filter(noNome) : grupos.get(g);
      if (ops.length) lista.append(el("h3", { class: "secao-painel", id: idGrupo(g), texto: g }), linhas(idGrupo(g), ops, true));
    }
    if (separar && outras.length) lista.append(el("h3", { class: "secao-painel", id: "grupo-outras", texto: "Na descrição" }), linhas("grupo-outras", outras, true));
    return;
  }
  // Sem busca: primeiro os atalhos, depois todas as ferramentas em grupos recolhíveis.
  const porId = new Map(todas.map((op) => [op.id, op]));
  const minhas = favoritas().filter((id) => porId.has(id));
  const sugeridas = RECOMENDADAS.filter((id) => porId.has(id) && !minhas.includes(id));
  for (const [id, titulo, ids] of [["atalhos-favoritas", "Favoritas", minhas], ["atalhos-recomendadas", "Recomendadas", sugeridas]])
    if (ids.length) lista.append(el("h3", { class: "secao-painel", id, texto: titulo }), linhas(id, ids.map((x) => porId.get(x))));
  const tudoAberto = nomes.every((g) => gruposAbertos.has(g));
  lista.append(el("div", { class: "secao-painel-linha" }, el("h3", { class: "secao-painel", texto: "Todas as ferramentas" }),
    botao(tudoAberto ? "Fechar todos" : "Abrir todos", { classe: "fantasma mini", id: "abrir-grupos", onclick: () => {
      gruposAbertos = new Set(tudoAberto ? [] : nomes);
      guardarGruposAbertos(); preencherLista(lista);
      $("#abrir-grupos").focus();
    } })));
  for (const g of nomes) {
    const id = idGrupo(g);
    const ul = linhas(id, grupos.get(g));
    ul.hidden = !gruposAbertos.has(g);
    const cabeca = el("button", { type: "button", class: "grupo-cabeca", id, "aria-expanded": String(!ul.hidden), "aria-controls": ul.id, onclick: () => {
      ul.hidden = !ul.hidden;
      cabeca.setAttribute("aria-expanded", String(!ul.hidden));
      if (ul.hidden) gruposAbertos.delete(g); else gruposAbertos.add(g);
      guardarGruposAbertos();
      $("#abrir-grupos span").textContent = nomes.every((x) => gruposAbertos.has(x)) ? "Fechar todos" : "Abrir todos";
    } }, icone("direita", 14), el("span", { texto: g }), el("span", { class: "nav-contagem", texto: String(grupos.get(g).length) }));
    lista.append(el("h4", { class: "titulo-grupo" }, cabeca), ul);
  }
}

/** Linha da lista: a ferramenta e, ao lado (nunca dentro do botão), a estrela. */
function linhaFerramenta(op, lugar, detalhada) {
  const li = el("li", { class: "linha-ferramenta", dados: { op: op.id, lugar } }, itemFerramenta(op, detalhada));
  li.append(botaoFavorita(op, () => {
    const lista = $("#lista-ferramentas");
    if (!lista) return; // já abriu outra tela
    const rolagem = lista.scrollTop, tinhaFoco = lista.contains(document.activeElement);
    preencherLista(lista);
    lista.scrollTop = rolagem;
    if (!tinhaFoco) return;
    const alvo = lista.querySelector(`[data-op="${op.id}"][data-lugar="${lugar}"] .favoritar`) || lista.querySelector(`[data-op="${op.id}"] .favoritar`);
    (alvo && alvo.offsetParent ? alvo : $("#busca-ferramentas")).focus({ preventScroll: true });
  }));
  return li;
}

function itemFerramenta(op, detalhada) {
  const indisponivel = op.disponivel === false;
  const b = el("button", { type: "button", class: "item-ferramenta", "aria-disabled": indisponivel ? "true" : null,
    title: indisponivel ? "Indisponível neste servidor (componente desativado)." : op.descricao,
    onclick: () => {
      if (indisponivel) { avisar(`“${op.nome}” está indisponível neste servidor.`, "erro"); return; }
      abrirFerramenta(op.id);
    } });
  b.append(el("span", { class: "icone-ferramenta" }, icone(iconeOperacao(op.id), 18)),
    el("span", { class: "texto-ferramenta" }, el("span", { class: "nome-ferramenta", texto: op.nome }),
      detalhada || indisponivel ? el("span", { class: "descricao-ferramenta", texto: indisponivel ? "Indisponível neste servidor" : op.descricao }) : null));
  return b;
}

function atualizarResumoLista() {
  const r = $("#resumo-selecao-lista");
  if (!r) return;
  r.textContent = estado.selecao.length ? `${plural(estado.selecao.length, "arquivo selecionado", "arquivos selecionados")} na bancada.`
    : "Selecione arquivos na bancada e escolha uma ferramenta.";
}

/** Cada ferramenta tem as suas áreas: as de uma não viram as de outra que também desenhe na página. */
function tomarAreas(id) {
  if (app.modoDesenho() && estado.regioesDe !== id) { estado.regioes = []; estado.regioesDe = id; }
}

function abrirFerramenta(id) {
  estado.ferramenta = id;
  leitores = [];   // os campos na tela ainda são os da ferramenta anterior
  if (!execucao || execucao.opId !== id || !ocupada(execucao)) execucao = null;
  tomarAreas(id);
  const op = operacao(id);
  if (op && op.parametros.some((p) => TIPOS_NA_PAGINA.has(p.tipo) && emUso(op, p)) && estado.selecao.length && estado.vista === "arquivos") {
    estado.vista = "visualizador";
    estado.ativo = estado.selecao[0].documento_id;
    app.desenharBarra($("#barra-bancada"));
    app.desenharVista($("#conteudo"));
  } else if (app.aoMudarFerramenta) app.aoMudarFerramenta();
  app.painelFerramentas($("#painel"));
  const voltar = $("#voltar-ferramentas");
  if (voltar) voltar.focus();
}
app.abrirFerramenta = abrirFerramenta;

app.valorNaFerramenta = (nome) => leitor(nome)?.foco?.value;
/** Preenche campos da ferramenta aberta, como se a pessoa os tivesse escolhido. Nada é executado. */
app.preencherFerramenta = (valores) => {
  for (const [nome, valor] of Object.entries(valores)) {
    const l = leitor(nome);
    if (!l?.foco || l.foco.value === valor) continue;
    l.foco.value = valor; l.erro("");
    l.foco.dispatchEvent(new Event("change", { bubbles: true }));
  }
};

const usaTipo = (op, tipos) => !!op && op.parametros.some((p) => tipos.has(p.tipo));
/** O campo vale com as escolhas de agora? O formulário esconde o que não vale (ver `ligarDependentes`); antes dele, contam as escolhas do catálogo. */
function emUso(op, p) {
  if (!p.so_com) return true;
  const campo = leitor(p.nome);
  return campo ? !campo.oculto : p.so_com.valores.includes(op.parametros.find((x) => x.nome === p.so_com.parametro).padrao);
}
app.operacaoAberta = () => operacao(estado.ferramenta);
/** Ferramenta aberta que trabalha com os campos de formulário do PDF (o visualizador contorna os campos). */
app.ferramentaDeCampos = () => usaTipo(operacao(estado.ferramenta), new Set(["campos_valores", "campos_novos", "campos_alteracoes"]));

/** O que o arrastar do mouse marca na página com a ferramenta aberta; null = não se desenha. */
app.modoDesenho = () => {
  const op = operacao(estado.ferramenta);
  const p = op && op.parametros.find((x) => ["regioes", "campos_novos"].includes(x.tipo) && emUso(op, x));
  if (!p) return null;
  if (p.tipo === "campos_novos") return { classe: "area-campo-novo", icone: "campo-novo", texto: "Arraste sobre a página para desenhar cada campo, ou use “Detectar campos” no painel da ferramenta." };
  if (p.nome === "area_carimbo") return { classe: "area-carimbo", icone: "certificado", unica: true,
    texto: "Arraste sobre a página para marcar onde vai o carimbo da assinatura. Um novo desenho substitui o anterior." };
  if (p.maximo === 1) return { classe: "area-recorte", icone: "recortar", unica: true, texto: "Arraste sobre a página para marcar a área que fica. Um novo desenho substitui o anterior." };
  if (p.nome === "areas") return { classe: "area-anotacao", icone: "destaque",
    texto: "Arraste sobre a página para marcar cada área: da caixa de texto, do retângulo, da nota, do link ou do texto a destacar." };
  return { classe: "area-tarja", icone: "tarjar-area", texto: "Modo de marcação: arraste sobre a página para marcar áreas a tarjar. As áreas aparecem no painel da ferramenta." };
};

app.botaoAbrirVisualizador = (rotulo) => botao(rotulo, { icone: "olho", classe: "secundario pequeno", onclick: () => {
  if (estado.selecao[0]) estado.ativo = estado.selecao[0].documento_id;
  estado.vista = "visualizador"; app.desenharBarra($("#barra-bancada")); app.desenharVista($("#conteudo"));
} });
app.fecharFerramenta = () => fecharFerramenta();

function fecharFerramenta() {
  estado.ferramenta = null;
  entendaAgora = { id: null, aberta: false };
  app.painelFerramentas($("#painel"));
  if (app.aoMudarFerramenta) app.aoMudarFerramenta();
  const b = $("#busca-ferramentas"); if (b) b.focus();
}

// ------------------------------------------------------------------ explicação da ferramenta
const CHAVE_ENTENDA = "autospdf.entendidas";
let entendaAgora = { id: null, aberta: false };

/** Aberta na primeira vez que a pessoa entra em cada ferramenta e recolhida depois, para as opções ficarem à vista de quem já conhece. */
function entendaAberta(id) {
  if (entendaAgora.id === id) return entendaAgora.aberta;   // a mesma visita, redesenhada
  let vistas = [];
  try { const v = JSON.parse(localStorage.getItem(CHAVE_ENTENDA)); if (Array.isArray(v)) vistas = v; } catch { /* nada guardado */ }
  const aberta = !vistas.includes(id);
  if (aberta) try { localStorage.setItem(CHAVE_ENTENDA, JSON.stringify([...vistas, id])); } catch { /* modo privado */ }
  entendaAgora = { id, aberta };
  return aberta;
}

/** O que muda e onde ver, um exemplo e as ferramentas parecidas. Os cuidados ficam fora da caixa, sempre à vista. */
function entenda(op) {
  const a = op.ajuda;
  const parecidas = (a.veja || []).map(operacao).filter((o) => o && o.disponivel !== false);
  const caixa = el("details", { class: "dobra entenda", open: entendaAberta(op.id) },
    el("summary", {}, icone("baixo", 16), el("span", { texto: "Entenda esta ferramenta" })),
    el("div", { class: "dobra-corpo" },
      el("dl", { class: "lista-entenda" },
        el("dt", { texto: "O que acontece" }), el("dd", { texto: a.resultado }),
        el("dt", { texto: "Quando usar" }), el("dd", { texto: a.quando })),
      parecidas.length ? el("div", { class: "entenda-veja" }, el("p", { class: "ajuda", texto: "Talvez você procure:" }),
        el("div", { class: "linha-botoes" }, parecidas.map((o) => botao(o.nome, { classe: "secundario pequeno", onclick: () => abrirFerramenta(o.id) })))) : null));
  caixa.addEventListener("toggle", () => { entendaAgora = { id: op.id, aberta: caixa.open }; });
  return caixa;
}

// ------------------------------------------------------------------ opções da ferramenta
function desenharOpcoes(painel, op) {
  const cab = el("div", { class: "painel-cabecalho com-voltar" },
    botao("Voltar às ferramentas", { icone: "voltar", soIcone: true, classe: "fantasma", id: "voltar-ferramentas", onclick: fecharFerramenta }),
    el("span", { class: "icone-ferramenta" }, icone(iconeOperacao(op.id), 18)),
    el("h2", { class: "painel-titulo", texto: op.nome }));
  const estrela = (focar) => {
    const nova = botaoFavorita(op, () => estrela(true));
    const velha = cab.querySelector(".favoritar");
    if (velha) velha.replaceWith(nova); else cab.append(nova);
    if (focar) nova.focus();
  };
  estrela(false);
  const corpo = el("div", { class: "painel-rolagem" });
  corpo.append(el("p", { class: "descricao-op", texto: op.descricao }));
  if (op.ajuda) corpo.append(entenda(op));
  const cuidado = op.ajuda?.atencao || op.observacao;
  if (cuidado) corpo.append(el("p", { class: "ajuda cuidado-op" }, el("strong", { texto: "Atenção: " }), cuidado));
  if (op.verificar_apos) corpo.append(el("p", { class: "nota-op" }, icone("escudo-check", 16),
    el("span", { texto: "O resultado passa automaticamente pela verificação de tarjas." })));
  if (op.saida === "arquivo") corpo.append(el("p", { class: "nota-op nota-neutra" }, icone("baixar", 16),
    el("span", { texto: "Gera um arquivo para baixar. Nada é criado nem alterado em Meus arquivos." })));

  if (op.id === "dividir_qr") corpo.append(el("div", { class: "linha-botoes" }, botao("Baixar folha separadora", { icone: "qr-code", classe: "secundario pequeno",
    title: "Imprima uma folha para cada divisão e ponha entre os documentos antes de digitalizar", onclick: () => baixarComo("/api/v1/modelos/folha-separadora", "Folha separadora.pdf").catch((e) => avisar(e.message, "erro")) })));

  corpo.append(el("section", { class: "bloco-op", "aria-labelledby": "titulo-arquivos-op" },
    el("div", { class: "secao-painel-linha" }, el("h3", { class: "secao-painel", id: "titulo-arquivos-op", texto: "Arquivos" }),
      el("span", { class: "sutil", id: "conta-arquivos-op" })),
    el("div", { id: "arquivos-op" })));

  const form = el("form", { id: "form-ferramenta", class: "formulario", novalidate: true });
  leitores = [];
  const visiveis = op.parametros.filter((p) => p.nome !== PARAM_OCULTO);
  if (visiveis.length) {
    const sec = el("section", { class: "bloco-op", "aria-labelledby": "titulo-param-op" }, el("h3", { class: "secao-painel", id: "titulo-param-op", texto: "Opções" }));
    for (const p of visiveis) sec.append(campoParametro(p, op));
    form.append(sec);
  }
  form.addEventListener("submit", (ev) => { ev.preventDefault(); enviar(op); });
  ligarPosicaoPersonalizada(op, form);
  ligarDependentes(visiveis, leitores, form);
  if (visiveis.some((p) => p.so_com && TIPOS_NA_PAGINA.has(p.tipo))) {   // a escolha que manda no desenho liga e desliga o arrastar no visualizador
    let marcando = !!app.modoDesenho();
    form.addEventListener("change", () => {
      if (marcando === !!app.modoDesenho()) return;
      marcando = !marcando;
      tomarAreas(op.id);
      if (marcando) app.aoMudarRegioes();
      if (app.aoMudarFerramenta) app.aoMudarFerramenta();
    });
  }
  if (op.id === "metadados") $("#titulo-param-op", form).after(ligarMetadados(leitores));
  if (leitor("origem")) form.addEventListener("change", () => app.atualizarSelecaoFerramenta());
  corpo.append(form, el("div", { id: "confirmacao-op" }), el("div", { id: "execucao-op", class: "execucao", "aria-live": "polite" }));

  const executarB = botao("Executar", { icone: "check", classe: "primario largo", tipo: "submit", id: "botao-executar", form: "form-ferramenta" });
  const rodape = el("div", { class: "painel-rodape" }, el("p", { class: "ajuda", id: "requisito-op" }), executarB);
  painel.append(cab, corpo, rodape);
  app.atualizarSelecaoFerramenta();
  desenharExecucao();
}

/** Quantos arquivos da bancada a ferramenta pede agora. A verificação também aceita um arquivo do computador ou um texto, e aí a seleção não conta. */
function entradasDe(op) {
  const deFora = ["arquivo", "texto"].includes(leitor("origem") && lerSemErro("origem"));
  return deFora ? { minimo: 0, maximo: 0 } : { minimo: Math.max(1, op.entradas.minimo), maximo: op.entradas.maximo };
}

/** Mesma ferramenta de um arquivo aplicada a 2+ arquivos selecionados: cada um vira um trabalho do lote. */
function modoLote(op, n = estado.selecao.length) {
  return n >= 2 && n <= MAX_LOTE && entradasDe(op).maximo === 1 && !op.parametros.some((p) => TIPOS_SEM_LOTE.has(p.tipo));
}

function rotuloExecutar(op) {
  if (execucao && execucao.opId === op.id && ocupada(execucao)) return "Processando…";
  return modoLote(op) ? "Aplicar a todos (lote)" : "Executar";
}

/** O aviso de arquivo assinado que está na tela é de outra seleção, ou de outra versão do arquivo: não vale para a de agora. */
function avisoVencido() {
  if (!execucao || execucao.fase !== "confirmar") return false;
  return execucao.entradas.length > 0 && String(estado.selecao.map((s) => s.versao_id)) !== String(execucao.entradas);
}

function largarAviso() {
  execucao = null;
  limparSigilosos(false);
  desenharExecucao();
}

app.atualizarSelecaoFerramenta = () => {
  atualizarResumoLista();
  if (estado.ferramenta === ID_AUTOMATIZAR) { if (app.atualizarSelecaoAutomacao) app.atualizarSelecaoAutomacao(); return; }
  const alvo = $("#arquivos-op");
  const op = estado.ferramenta && operacao(estado.ferramenta);
  if (!alvo || !op) return;
  if (avisoVencido()) largarAviso();
  const { minimo, maximo } = entradasDe(op);
  const n = maximo ? estado.selecao.length : 0;
  alvo.closest("section").hidden = !maximo;
  alvo.replaceChildren();
  const faixa = minimo === maximo ? plural(minimo, "arquivo", "arquivos") : `de ${minimo} a ${maximo} arquivos`;
  if (n) alvo.append(app.listaSelecao());
  else alvo.append(el("p", { class: "ajuda", texto: "Nenhum arquivo selecionado. Marque arquivos na bancada (vista Arquivos)." }));
  if (maximo > 1) alvo.append(el("p", { class: "ajuda", texto: "A ordem acima é a ordem usada pela ferramenta. Arraste ou use as setas para mudar." }));
  $("#conta-arquivos-op").textContent = minimo === maximo ? `${n} de ${faixa}` : `${n} (${faixa})`;
  const lote = modoLote(op, n);
  const ok = (n >= minimo && n <= maximo) || lote;
  const req = $("#requisito-op");
  if (req) req.textContent = lote ? `${n} arquivos: a ferramenta roda uma vez para cada um (um trabalho por arquivo).`
    : ok ? "" : n < minimo ? `Selecione ${faixa} para executar.`
    : maximo === 1 && n > MAX_LOTE ? `Em lote cabem até ${MAX_LOTE} arquivos.`
    : maximo === 1 ? "Esta ferramenta depende de marcações feitas em um arquivo; selecione só um."
    : `Esta ferramenta aceita no máximo ${plural(maximo, "arquivo", "arquivos")}.`;
  const b = $("#botao-executar");
  if (b) { b.disabled = !ok || ocupada(execucao); b.querySelector("span").textContent = rotuloExecutar(op); }
  if (op.parametros.some((p) => p.tipo === "marcadores")) sincronizarMarcadores();
  for (const l of leitores) if (l.sincronizar) l.sincronizar();
  if (app.modoDesenho()) app.aoMudarRegioes();
};

// ------------------------------------------------------------------ campos dinâmicos
let contadorCampo = 0;

function campoParametro(p, op, destino = leitores) {
  const id = "param-" + p.nome + "-" + (++contadorCampo);
  const rotulo = el("span", { class: "rotulo" }, p.rotulo, p.obrigatorio ? el("span", { class: "obrigatorio", texto: " *", title: "Obrigatório" }) : null);
  const ajuda = p.ajuda ? el("span", { class: "ajuda", id: id + "-ajuda", texto: p.ajuda }) : null;
  const descr = ajuda ? id + "-ajuda" : null;
  let campo, ler, sincronizar = null;

  switch (p.tipo) {
    case "booleano": {
      const cx = el("input", { type: "checkbox", role: "switch", id, "aria-describedby": descr });
      cx.checked = !!p.padrao;
      ler = () => cx.checked;
      campo = el("div", { class: "campo campo-interruptor" },
        el("label", { class: "interruptor", for: id }, cx, el("span", { class: "interruptor-trilho", "aria-hidden": "true" }), el("span", { class: "rotulo", texto: p.rotulo })), ajuda);
      break;
    }
    case "opcao": {
      const padrao = (p.apelidos && p.apelidos[String(p.padrao)]) ?? p.padrao; // uma automação antiga guarda o valor de antes
      const curtas = p.opcoes.length <= 3 && p.opcoes.every((o) => o.rotulo.length <= 14);
      if (curtas) {
        const grupo = el("div", { class: "segmentado", role: "radiogroup", "aria-labelledby": id + "-r" });
        for (const o of p.opcoes) {
          const r = el("input", { type: "radio", name: id, value: o.valor, id: id + "-" + o.valor });
          r.checked = String(padrao ?? p.opcoes[0].valor) === String(o.valor);
          grupo.append(el("label", { class: "segmento", for: r.id }, r, el("span", { texto: o.rotulo })));
        }
        ler = () => { const m = grupo.querySelector("input:checked"); return m ? m.value : undefined; };
        campo = el("div", { class: "campo" }, el("span", { class: "rotulo", id: id + "-r", texto: p.rotulo }), grupo, ajuda);
      } else {
        const s = el("select", { id, "aria-describedby": descr });
        for (const o of p.opcoes) s.append(el("option", { value: o.valor, texto: o.rotulo }));
        if (padrao != null) s.value = String(padrao);
        ler = () => s.value;
        campo = el("label", { class: "campo", for: id }, rotulo, s, ajuda);
      }
      break;
    }
    case "multiplas": {
      // No editor de automações o padrão é o que foi salvo: o que vale para exigir é o do catálogo.
      const exige = p.obrigatorio || !!((op.parametros || []).find((x) => x.nome === p.nome) || p).padrao;
      const fs = el("fieldset", { class: "campo grupo-caixas" }, el("legend", { class: "rotulo", texto: p.rotulo }));
      for (const o of p.opcoes) {
        const cx = el("input", { type: "checkbox", value: o.valor, id: id + "-" + o.valor });
        cx.checked = (p.padrao || []).includes(o.valor);
        fs.append(el("label", { class: "caixa", for: cx.id }, cx, el("span", { texto: o.rotulo })));
      }
      if (ajuda) fs.append(ajuda);
      ler = () => {
        const v = [...fs.querySelectorAll("input:checked")].map((i) => i.value);
        if (!v.length && !exige) return undefined;
        if (!v.length) throw new Error(`Escolha ao menos uma opção em “${p.rotulo}”.`);
        return v;
      };
      campo = fs;
      break;
    }
    case "inteiro":
    case "numero": {
      if (p.faixas) { ({ campo, ler } = campoRegua(p, id, ajuda)); break; }
      const i = el("input", { type: "number", id, inputmode: p.tipo === "inteiro" ? "numeric" : "decimal", step: p.tipo === "inteiro" ? "1" : "any",
        min: p.minimo, max: p.maximo, value: p.padrao ?? "", "aria-describedby": descr, required: p.obrigatorio });
      ler = () => {
        if (i.value === "") { if (p.obrigatorio) throw new Error(`Informe “${p.rotulo}”.`); return undefined; }
        const n = Number(i.value);
        if (!Number.isFinite(n) || (p.tipo === "inteiro" && !Number.isInteger(n))) throw new Error(`Valor inválido em “${p.rotulo}”.`);
        if ((p.minimo != null && n < p.minimo) || (p.maximo != null && n > p.maximo)) throw new Error(`“${p.rotulo}” deve ficar entre ${p.minimo ?? "−∞"} e ${p.maximo ?? "∞"}.`);
        return n;
      };
      campo = el("label", { class: "campo", for: id }, rotulo, i, ajuda);
      break;
    }
    case "cor": {
      const i = el("input", { type: "color", id, value: p.padrao || "#000000", "aria-describedby": descr });
      ler = () => i.value;
      campo = el("label", { class: "campo", for: id }, rotulo, i, ajuda);
      break;
    }
    case "paginas": {
      const i = el("input", { type: "text", id, value: p.padrao === "all" ? "todas" : p.padrao ?? "", placeholder: "ex.: 1,3-5", autocomplete: "off",
        spellcheck: "false", "aria-describedby": id + "-dica" });
      ler = () => {
        const v = i.value.trim();
        if (!v) { if (p.obrigatorio) throw new Error(`Informe “${p.rotulo}”.`); return undefined; }
        if (!PAGINAS_RE.test(v)) throw new Error(`“${p.rotulo}”: use números e intervalos, como 1,3-5, ou 8- (da 8 até o fim), pares, ímpares e todas.`);
        return v;
      };
      campo = el("label", { class: "campo", for: id }, rotulo, i, el("span", { class: "ajuda", id: id + "-dica",
        texto: p.ajuda || "Números e intervalos separados por vírgula, como 1,3-5. Também valem 8- (da 8 até o fim), pares, ímpares e todas." }));
      break;
    }
    case "texto_longo": {
      const t = el("textarea", { id, rows: "4", maxlength: p.maximo, required: p.obrigatorio, spellcheck: p.sigiloso ? "false" : null,
        autocomplete: "off", class: p.sigiloso ? "sigiloso" : null, "aria-describedby": descr });
      t.value = p.padrao ?? "";
      ler = () => { if (p.obrigatorio && !t.value.trim()) throw new Error(`Informe “${p.rotulo}”.`); return t.value; };
      if (p.modelos) { // fora de um <label>: clicar num botão dentro dele levaria o foco para o texto
        const prontos = el("div", { class: "linha-botoes", role: "group", "aria-label": "Textos prontos" },
          p.modelos.map((m) => botao(m, { classe: "secundario pequeno", onclick: () => {
          t.value = m;
          t.dispatchEvent?.(new Event("input", { bubbles: true }));
        } })));
        campo = el("div", { class: "campo" }, el("label", { class: "rotulo", for: id }, p.rotulo,
          p.obrigatorio ? el("span", { class: "obrigatorio", texto: " *", title: "Obrigatório" }) : null), prontos, t, ajuda);
      } else campo = el("label", { class: "campo", for: id }, rotulo, t, ajuda);
      campo.limparSigilo = (concluido = true) => { if (concluido) t.value = ""; }; // se o pedido falhar, a pessoa não digita nem cola tudo de novo
      break;
    }
    case "marcadores": {
      ({ campo, ler } = campoMarcadores(p, id));
      break;
    }
    case "regioes": {
      ({ campo, ler } = campoRegioes(p, id));
      break;
    }
    case "plano_paginas": {
      ({ campo, ler } = campoPlano(p, id));
      break;
    }
    case "certificado": {
      ({ campo, ler } = campoCertificado(p, id));
      break;
    }
    case "certificado_token": {
      ({ campo, ler } = campoCertificadoToken(p, id));
      break;
    }
    case "imagem": {
      ({ campo, ler } = app.campoImagemAssinatura(p, id, { soEnviar: !["assinatura_visual", "assinar_certificado"].includes(op.id) }));
      break;
    }
    case "desenhos": {
      ({ campo, ler, sincronizar } = app.campoDesenhos(p, id));
      break;
    }
    case "campos_valores": {
      ({ campo, ler, sincronizar } = app.campoValores(p, id));
      break;
    }
    case "campos_novos": {
      ({ campo, ler, sincronizar } = app.campoNovos(p, id));
      break;
    }
    case "campos_alteracoes": {
      ({ campo, ler, sincronizar } = app.campoAlteracoes(p, id));
      break;
    }
    case "campo_assinatura": {
      ({ campo, ler, sincronizar } = app.campoDeAssinatura(p, id));
      break;
    }
    case "arquivos": {
      ({ campo, ler } = app.campoArquivos(p, id));
      break;
    }
    case "arquivo_avulso": {
      ({ campo, ler } = app.campoArquivoAvulso(p, id));
      break;
    }
    case "anexo":
    case "anexos": {
      ({ campo, ler, sincronizar } = app.campoEscolherAnexos(p, id, p.tipo === "anexos"));
      break;
    }
    case "texto":
    case "nome_arquivo":
    default: { // texto e qualquer tipo desconhecido; campos sigilosos nunca vêm preenchidos nem são guardados
      // Só as senhas ficam mascaradas: um trecho a procurar ou substituir precisa ser lido por quem digita.
      const senha = p.sigiloso && /senha/.test(p.nome);
      const i = el("input", { type: senha ? "password" : "text", id, maxlength: p.maximo, value: p.sigiloso ? "" : (p.padrao ?? ""), required: p.obrigatorio,
        autocomplete: senha ? "new-password" : "off", spellcheck: p.sigiloso ? "false" : null, "aria-describedby": descr });
      ler = () => {
        if (p.obrigatorio && !i.value.trim()) throw new Error(`Informe “${p.rotulo}”.`);
        if (p.tipo !== "texto" && i.value === "") return undefined;
        return i.value;
      };
      campo = el("label", { class: "campo", for: id }, rotulo, i, ajuda);
    }
  }
  // Mensagem de erro junto ao campo (validação local ou erro do servidor ligado a este parâmetro).
  const erroEl = el("span", { class: "erro erro-campo", id: id + "-erro", role: "alert" });
  campo.append(erroEl);
  const foco = campo.querySelector("input:not([type=radio]):not([type=file]), select, textarea, canvas") || campo.querySelector("input");
  const erro = (msg) => {
    erroEl.textContent = msg || "";
    if (!foco) return;
    if (msg) foco.setAttribute("aria-invalid", "true"); else foco.removeAttribute("aria-invalid");
  };
  destino.push({ nome: p.nome, ler, sigiloso: !!p.sigiloso, obrigatorio: !!p.obrigatorio, rotulo: p.rotulo, foco, erro, campo, sincronizar, oculto: false, limpar: campo.limparSigilo || null });
  return campo;
}
/** Usado também pelo editor de automações, com uma lista de leitores por passo. */
app.campoParametro = campoParametro;

/** Inteiro numa régua, com o que cada trecho dela faz (`faixas`, do catálogo). */
function campoRegua(p, id, ajuda) {
  const regua = el("input", { type: "range", id, min: p.minimo, max: p.maximo, step: "1", value: p.padrao, "aria-describedby": id + "-faixa" });
  const valor = el("output", { for: id }), faixa = el("span", { class: "ajuda", id: id + "-faixa" });
  const ler = () => Number(regua.value);
  const dizer = () => {
    valor.textContent = `${ler()} de ${p.maximo}`;
    faixa.textContent = (p.faixas.find((f) => ler() >= f.de && ler() <= f.ate) || {}).texto || "";
  };
  regua.addEventListener("input", dizer);
  dizer();
  return { campo: el("label", { class: "campo", for: id }, el("span", { class: "rotulo rotulo-regua" }, p.rotulo, valor), regua, faixa, ajuda), ler };
}

// ---- posição personalizada (assinatura visual): x/y só valem com posicao = "personalizada" ----------
const leitor = (nome) => leitores.find((l) => l.nome === nome);
const lerSemErro = (nome) => { const l = leitor(nome); if (!l) return undefined; try { return l.ler(); } catch { return undefined; } };

function ligarPosicaoPersonalizada(op, form) {
  const pos = op.parametros.find((p) => p.nome === "posicao");
  if (!pos || !(pos.opcoes || []).some((o) => o.valor === "personalizada") || !leitor("x") || !leitor("y")) return;
  const dica = el("div", { class: "dica-posicao" },
    el("p", { class: "ajuda", texto: "x e y em pontos, a partir do canto inferior esquerdo da página. Ou clique na página, no Visualizador, para posicionar." }),
    app.botaoAbrirVisualizador("Posicionar no visualizador"));
  leitor("y").campo.after(dica);
  const aplicar = (redesenharVisualizador) => {
    const on = lerSemErro("posicao") === "personalizada";
    for (const n of ["x", "y"]) { const l = leitor(n); l.oculto = !on; l.campo.hidden = !on; if (!on) l.erro(""); }
    dica.hidden = !on;
    if (redesenharVisualizador && app.aoMudarFerramenta) app.aoMudarFerramenta();
  };
  form.addEventListener("change", (ev) => { if (leitor("posicao").campo.contains(ev.target)) aplicar(true); });
  form.addEventListener("input", (ev) => {
    if (["x", "y", "pagina", "paginas", "altura", "texto", "tamanho"].some((n) => leitor(n) && leitor(n).campo.contains(ev.target))
      && app.desenharSobreposicoes) app.desenharSobreposicoes();
  });
  aplicar(false);
}

/** Mostra o campo que depende de outro (`so_com`, do catálogo) só com a escolha dele. O escondido não é lido nem enviado.
 *  Quem manda vem antes no catálogo: se ele some, some junto quem depende dele. */
function ligarDependentes(parametros, campos, onde) {
  const achar = (nome) => campos.find((l) => l.nome === nome);
  const pares = parametros.filter((p) => p.so_com && achar(p.nome)).map((p) => [achar(p.nome), achar(p.so_com.parametro), p.so_com.valores]);
  const aplicar = () => {
    for (const [l, manda, valores] of pares) {
      l.oculto = !manda || manda.oculto || !valores.includes(String(manda.ler()));
      l.campo.hidden = l.oculto;
      if (l.oculto) l.erro("");
    }
  };
  onde.addEventListener("change", aplicar);
  aplicar();
}
app.ligarDependentes = ligarDependentes;

// Parâmetro do catálogo e o nome dele em GET /versoes/{id}/metadados.
const FICHA = { titulo: "titulo", autor: "autor", assunto: "assunto", palavras_chave: "palavras_chave", programa_origem: "criador", gerador_pdf: "produtor" };

/** Editar metadados: com um arquivo só, os campos abrem com o que ele tem; vai ao servidor só o que mudou, e o que ficou vazio é apagado.
 *  Em lote (ou se a leitura falhar) o campo vazio mantém o valor de cada arquivo, e as caixas de `apagar` aparecem. Devolve o texto que explica isso. */
function ligarMetadados(campos) {
  const nota = el("p", { class: "ajuda", role: "status" }), achar = (nome) => campos.find((l) => l.nome === nome);
  const fichas = Object.keys(FICHA).map(achar), apagar = achar("apagar"), lerCaixas = apagar.ler;
  let versao = null, atuais = null, pedido = 0;   // atuais: o valor de cada campo no arquivo, ou null se não se sabe
  const digitado = (l) => l.foco.value.trim();
  const mudou = (l) => !atuais || digitado(l) !== atuais[l.nome];
  for (const l of fichas) l.ler = () => (digitado(l) && mudou(l) ? digitado(l) : undefined);
  apagar.ler = () => {
    if (!apagar.campo.hidden) return lerCaixas();
    const nomes = atuais ? fichas.filter((l) => !digitado(l) && atuais[l.nome]).map((l) => l.nome) : [];
    return nomes.length ? nomes : undefined;
  };
  const mostrar = (texto, caixas) => { nota.textContent = texto; apagar.campo.hidden = !caixas; };
  fichas[0].sincronizar = async () => {
    const s = estado.selecao.length === 1 ? estado.selecao[0] : null, nova = s ? s.versao_id : null;
    if (nova && nova === versao) return;
    if (atuais) for (const l of fichas) l.foco.value = "";   // eram os valores do outro arquivo
    versao = nova; atuais = null;
    const meu = ++pedido;
    if (!s) { mostrar("Um campo vazio mantém o valor que cada arquivo já tem. Com um arquivo só, os campos abrem com os valores dele.", true); return; }
    mostrar("Lendo os valores atuais…", false);
    let r;
    try { r = await api("GET", `/api/v1/versoes/${nova}/metadados`); }
    catch {
      if (meu === pedido) mostrar("Não foi possível ler os valores atuais. Um campo vazio mantém o valor que o arquivo já tem.", true);
      return;
    }
    if (meu !== pedido) return;
    atuais = {};
    const cortados = fichas.filter((l) => (r.cortados || []).includes(FICHA[l.nome]));
    for (const l of fichas) {
      const antes = l.foco.value;
      l.foco.value = cortados.includes(l) ? "" : r[FICHA[l.nome]] || "";
      atuais[l.nome] = digitado(l);   // como o campo o mostra: sem quebra de linha
      if (antes.trim()) l.foco.value = antes;   // a pessoa já tinha digitado
    }
    mostrar("Os campos mostram os valores do arquivo. Apague o texto de um campo para apagá-lo no PDF."
      + (cortados.length ? ` O valor de ${cortados.map((l) => `“${l.rotulo}”`).join(" e ")} é longo demais para caber aqui: `
        + "vazio, o campo o mantém; o que você escrever entra no lugar dele." : ""), false);
  };
  return nota;
}
app.ligarMetadados = ligarMetadados;

/** O que o servidor usa quando o campo fica vazio. */
const padraoDe = (op, nome) => (op.parametros.find((p) => p.nome === nome) || {}).padrao || "";

/** Posição escolhida para a assinatura visual, a imagem ou o carimbo (ou null fora do modo "personalizada"). */
app.posicaoAssinatura = () => {
  const op = estado.ferramenta && operacao(estado.ferramenta);
  if (!op || !leitor("x") || lerSemErro("posicao") !== "personalizada") return null;
  const onde = { pagina: lerSemErro("pagina") ?? 0, paginas: lerSemErro("paginas") || padraoDe(op, "paginas"), x: lerSemErro("x"), y: lerSemErro("y"),
    altura: lerSemErro("altura") ?? 50, previa: app.previaAssinatura || null };
  if (!leitor("texto")) return onde;
  // Carimbo de texto: a caixa é estimada pelo tamanho da letra e pelas linhas (quem mede de verdade é o servidor).
  const linhas = (lerSemErro("texto") || "Carimbo").split("\n"), corpo = lerSemErro("tamanho") ?? 24;
  const altura = corpo * 1.36 * linhas.length;
  return { ...onde, altura, previa: { proporcao: (corpo * 0.55 * Math.max(...linhas.map((l) => l.length))) / altura }, carimbo: true };
};

/** Preenche página, x e y a partir de um clique no visualizador (valores em pontos, origem inferior esquerda). */
app.definirPosicaoAssinatura = ({ pagina, x, y }) => {
  const valores = [["pagina", pagina], ["x", Math.round(x * 10) / 10], ["y", Math.round(y * 10) / 10]];
  for (const [nome, valor] of valores) {
    const l = leitor(nome);
    if (l && l.foco) { l.foco.value = String(valor); l.erro(""); }
  }
  if (app.desenharSobreposicoes) app.desenharSobreposicoes();
};

// ---- certificado digital (lista de GET /api/v1/certificados) -------------------------------------
function campoCertificado(p, id) {
  const s = el("select", { id, required: p.obrigatorio, disabled: true, "aria-describedby": id + "-info" });
  s.append(el("option", { value: "", texto: "Carregando certificados…" }));
  const info = el("div", { class: "info-certificado", id: id + "-info" });
  const campo = el("div", { class: "campo" },
    el("label", { class: "rotulo", for: id }, p.rotulo, p.obrigatorio ? el("span", { class: "obrigatorio", texto: " *", title: "Obrigatório" }) : null), s, info);
  let lista = [];
  const mostrarInfo = () => {
    info.replaceChildren();
    const c = lista.find((x) => x.id === s.value);
    if (!c) return;
    const partes = [c.titular ? `Titular: ${c.titular}` : null, c.emissor ? `Emissor: ${c.emissor}` : null, c.valido_ate ? `Válido até ${quando(c.valido_ate)}` : null];
    info.append(el("p", { class: "ajuda", texto: partes.filter(Boolean).join(" · ") }));
    const selos = el("div", { class: "linha-selos" });
    if (c.autoassinado) selos.append(el("span", { class: "selo selo-inconclusiva", texto: "Autoassinado", title: "Não foi emitido por uma autoridade certificadora." }));
    if (c.ainda_nao_valido) selos.append(el("span", { class: "selo selo-inconclusiva", texto: "Ainda não válido" }));
    if (bloqueado(c)) selos.append(el("span", { class: "selo selo-indicios", texto: `Bloqueado até ${quando(c.bloqueado_ate)}`, title: "Muitas tentativas de senha incorreta." }));
    if (selos.childElementCount) info.append(selos);
  };
  s.addEventListener("change", mostrarInfo);
  (async () => {
    let r;
    try { r = await api("GET", "/api/v1/certificados"); }
    catch (e) { s.replaceChildren(el("option", { value: "", texto: "Lista indisponível" })); info.replaceChildren(el("p", { class: "erro", texto: e.message })); return; }
    const todos = r.certificados || [];
    lista = todos.filter((c) => !c.expirado);
    s.replaceChildren();
    if (!lista.length) {
      s.append(el("option", { value: "", texto: "Nenhum certificado disponível" }));
      const expirados = todos.length - lista.length;
      info.replaceChildren(el("div", { class: "alerta" },
        el("p", { texto: expirados ? `${expirados === 1 ? "Seu certificado está expirado" : `Seus ${expirados} certificados estão expirados`}. Cadastre um certificado válido para assinar.`
          : "Você ainda não cadastrou um certificado digital." }),
        botao("Cadastrar em Conta → Certificados", { icone: "certificado", classe: "secundario pequeno", onclick: () => app.abrirConta("certificados") })));
      return;
    }
    // O usado mais recentemente vem primeiro e já selecionado.
    lista.sort((a, b) => String(b.usado_em || b.criado_em || "").localeCompare(String(a.usado_em || a.criado_em || "")));
    for (const c of lista) {
      const extra = [c.autoassinado ? "autoassinado" : null, c.ainda_nao_valido ? "ainda não válido" : null, bloqueado(c) ? "bloqueado" : null].filter(Boolean);
      s.append(el("option", { value: c.id, texto: `${c.apelido || c.titular || "Certificado"}${extra.length ? ` (${extra.join(", ")})` : ""}` }));
    }
    s.disabled = false;
    mostrarInfo();
  })();
  const ler = () => {
    if (!s.value) throw new Error(lista.length ? "Escolha um certificado." : "Cadastre um certificado em Conta → Certificados para assinar.");
    return s.value;
  };
  return { campo, ler };
}

const bloqueado = (c) => !!(c.bloqueado_ate && new Date(c.bloqueado_ate) > new Date());

// ---- certificado do token A3 do servidor (lista de GET /api/v1/token/certificados) --------------
function campoCertificadoToken(p, id) {
  const s = el("select", { id, required: p.obrigatorio, disabled: true, "aria-describedby": id + "-info" });
  s.append(el("option", { value: "", texto: "Carregando certificados do token…" }));
  const info = el("div", { class: "info-certificado", id: id + "-info" });
  const campo = el("div", { class: "campo" },
    el("label", { class: "rotulo", for: id }, p.rotulo, p.obrigatorio ? el("span", { class: "obrigatorio", texto: " *", title: "Obrigatório" }) : null), s, info);
  let lista = [];
  const mostrarInfo = () => {
    info.replaceChildren();
    const c = lista.find((x) => x.id === s.value);
    if (!c) return;
    const partes = [`Em nome de ${c.titular}`, c.emissor ? `Emissor: ${c.emissor}` : null, `Válido até ${quando(c.valido_ate)}`,
      c.papel === "autorizado" ? "você está autorizado pelo titular" : "você é o titular"];
    info.append(el("p", { class: "ajuda", texto: partes.filter(Boolean).join(" · ") }));
  };
  s.addEventListener("change", mostrarInfo);
  (async () => {
    let r;
    try { r = await api("GET", "/api/v1/token/certificados"); }
    catch (e) { s.replaceChildren(el("option", { value: "", texto: "Lista indisponível" })); info.replaceChildren(el("p", { class: "erro", texto: e.message })); return; }
    lista = (r.certificados || []).filter((c) => !c.expirado);
    s.replaceChildren();
    if (!lista.length) {
      s.append(el("option", { value: "", texto: "Nenhum certificado do token disponível" }));
      info.replaceChildren(el("div", { class: "alerta" }, el("p", {
        texto: "Nenhum certificado do token está liberado para você. O titular do certificado autoriza outras pessoas em Conta → Certificados." })));
      return;
    }
    for (const c of lista) s.append(el("option", { value: c.id, texto: `${c.apelido} (${c.titular})` }));
    s.disabled = false;
    mostrarInfo();
  })();
  const ler = () => {
    if (!s.value) throw new Error("Escolha um certificado do token.");
    return s.value;
  };
  return { campo, ler };
}

// ---- editor de marcadores (árvore) ---------------------------------------------------------------
function campoMarcadores(p, id) {
  const area = el("div", { class: "editor-marcadores", id });
  const campo = el("div", { class: "campo" }, el("span", { class: "rotulo", texto: p.rotulo }), area,
    p.ajuda ? el("span", { class: "ajuda", texto: p.ajuda }) : null);
  area.dataset.editor = "marcadores";
  setTimeout(() => sincronizarMarcadores(true), 0);
  const ler = () => {
    const limpar = (itens) => itens.map((m) => {
      if (!m.titulo.trim()) throw new Error("Todo marcador precisa de um título.");
      if (!Number.isInteger(m.pagina) || m.pagina < 1) throw new Error(`Página inválida no marcador “${m.titulo}”.`);
      return { titulo: m.titulo.trim(), pagina: m.pagina, filhos: limpar(m.filhos || []) };
    });
    return limpar(marcadores.itens);
  };
  return { campo, ler };
}

async function sincronizarMarcadores(forcar = false) {
  const area = document.querySelector("[data-editor=marcadores]");
  if (!area) return;
  const s = estado.selecao[0];
  const doc = s ? s.documento_id : null;
  if (!forcar && marcadores.doc === doc && marcadores.carregado) { desenharMarcadores(area); return; }
  marcadores = { doc, itens: [], carregado: false, origem: "" };
  if (!s) { desenharMarcadores(area); return; }
  area.replaceChildren(el("p", { class: "ajuda", texto: "Carregando marcadores do arquivo…" }));
  try {
    const r = await api("GET", `/api/v1/versoes/${s.versao_id}/marcadores`);
    const normalizar = (l) => (l || []).map((m) => ({ titulo: String(m.titulo ?? ""), pagina: Number(m.pagina) || 1, filhos: normalizar(m.filhos) }));
    marcadores.itens = normalizar(r.marcadores);
    marcadores.origem = marcadores.itens.length ? "Marcadores atuais do arquivo carregados." : "O arquivo ainda não tem marcadores.";
  } catch (e) {
    marcadores.origem = e.indisponivel ? "Não foi possível ler os marcadores atuais (recurso ainda não disponível no servidor). Comece do zero." : e.message;
  }
  marcadores.carregado = true;
  if (marcadores.doc === doc) desenharMarcadores(area);
}

function desenharMarcadores(area) {
  area.replaceChildren();
  if (marcadores.origem) area.append(el("p", { class: "ajuda", texto: marcadores.origem }));
  const total = (estado.selecao[0] && estado.selecao[0].paginas) || null;
  const lista = (itens, nivel) => {
    const ul = el("ul", { class: "arvore-marcadores" + (nivel ? " filhos" : "") });
    itens.forEach((m, i) => {
      const titulo = el("input", { type: "text", value: m.titulo, "aria-label": `Título do marcador ${i + 1}${nivel ? " (nível " + (nivel + 1) + ")" : ""}`, placeholder: "Título" });
      titulo.addEventListener("input", () => { m.titulo = titulo.value; });
      const pag = el("input", { type: "number", min: "1", max: total, value: String(m.pagina), class: "pagina-marcador", "aria-label": `Página do marcador “${m.titulo || i + 1}”` });
      pag.addEventListener("input", () => { m.pagina = Math.max(1, parseInt(pag.value, 10) || 1); });
      const redesenhar = () => desenharMarcadores(area);
      const li = el("li", { class: "no-marcador" },
        el("div", { class: "linha-marcador" }, icone("marcador", 14), titulo, el("span", { class: "sutil", texto: "pág." }), pag,
          botao("Subir", { icone: "cima", soIcone: true, classe: "fantasma mini", desativado: i === 0, onclick: () => { [itens[i - 1], itens[i]] = [itens[i], itens[i - 1]]; redesenhar(); } }),
          botao("Descer", { icone: "baixo", soIcone: true, classe: "fantasma mini", desativado: i === itens.length - 1, onclick: () => { [itens[i + 1], itens[i]] = [itens[i], itens[i + 1]]; redesenhar(); } }),
          botao("Adicionar submarcador", { icone: "mais", soIcone: true, classe: "fantasma mini", onclick: () => { m.filhos.push({ titulo: "", pagina: m.pagina, filhos: [] }); redesenhar(); } }),
          botao("Excluir marcador", { icone: "lixeira", soIcone: true, classe: "fantasma mini perigo-texto", onclick: () => { itens.splice(i, 1); redesenhar(); } })));
      if (m.filhos && m.filhos.length) li.append(lista(m.filhos, nivel + 1));
      ul.append(li);
    });
    return ul;
  };
  if (marcadores.itens.length) area.append(lista(marcadores.itens, 0));
  area.append(el("div", { class: "linha-botoes" },
    botao("Adicionar marcador", { icone: "mais", classe: "secundario pequeno", onclick: () => { marcadores.itens.push({ titulo: "", pagina: 1, filhos: [] }); desenharMarcadores(area); } }),
    estado.selecao[0] ? botao("Recarregar do arquivo", { icone: "atualizar", classe: "fantasma pequeno", onclick: () => sincronizarMarcadores(true) }) : null));
}

// ---- regiões desenhadas no visualizador ----------------------------------------------------------
function campoRegioes(p, id) {
  const area = el("div", { class: "editor-regioes", id, "data-editor": "regioes" });
  const campo = el("div", { class: "campo" }, el("span", { class: "rotulo", texto: p.rotulo }), area,
    el("span", { class: "ajuda", texto: p.ajuda || (p.maximo === 1 ? "Abra o Visualizador e arraste o mouse sobre a página para marcar a área."
      : "Abra o Visualizador e arraste o mouse sobre a página para marcar cada área a tarjar.") }));
  setTimeout(() => app.aoMudarRegioes(), 0);
  const ler = () => {
    if (!estado.regioes.length && !p.obrigatorio) return null;  // opcional: o servidor diz se a escolha feita precisa de áreas
    if (!estado.regioes.length) throw new Error("Desenhe ao menos uma área sobre as páginas no Visualizador.");
    const s = estado.selecao[0];
    const recusa = recusaDasAreas(estado, s, "Os trechos marcados");
    if (recusa) throw new Error(recusa);
    const r4 = (x) => Math.round(x * 10000) / 10000;
    return estado.regioes.map((r) => ({ pagina: r.pagina, x: r4(r.x), y: r4(r.y), largura: r4(r.largura), altura: r4(r.altura) }));
  };
  return { campo, ler };
}

app.aoMudarRegioes = () => {
  const area = document.querySelector("[data-editor=regioes]");
  if (app.aoMudarCamposNovos) app.aoMudarCamposNovos();
  if (area) {
    area.replaceChildren();
    const doc = estado.regioesDoc && app.arquivo(estado.regioesDoc);
    if (!estado.regioes.length) area.append(el("p", { class: "ajuda", texto: "Nenhuma área marcada." }));
    else {
      if (doc) area.append(el("p", { class: "sutil", texto: `Áreas em “${doc.nome}”:` }));
      const ul = el("ul", { class: "lista-regioes" });
      estado.regioes.forEach((r, i) => {
        const pct = (x) => `${Math.round(x * 100)}%`;
        ul.append(el("li", {}, el("span", { texto: `Página ${r.pagina}: ${pct(r.largura)} × ${pct(r.altura)}, a ${pct(r.x)} da esquerda e ${pct(r.y)} do topo` }),
          botao(`Remover área ${i + 1}`, { icone: "fechar", soIcone: true, classe: "fantasma mini", onclick: () => { estado.regioes.splice(i, 1); app.aoMudarRegioes(); } })));
      });
      area.append(ul, botao("Limpar todas", { icone: "lixeira", classe: "fantasma pequeno", onclick: () => { estado.regioes = []; app.aoMudarRegioes(); } }));
    }
    if (estado.vista !== "visualizador") area.append(app.botaoAbrirVisualizador("Abrir visualizador para desenhar"));
  }
  if (app.desenharSobreposicoes) app.desenharSobreposicoes();
};

// ---- plano de páginas (editor de páginas) ---------------------------------------------------------
function campoPlano(p, id) {
  const area = el("div", { class: "campo", id },
    el("span", { class: "rotulo", texto: p.rotulo }),
    el("p", { class: "ajuda", texto: "Reordene, gire e exclua páginas na vista Páginas; o plano montado lá é enviado ao executar." }),
    botao("Abrir editor de páginas", { icone: "paginas", classe: "secundario pequeno", onclick: () => {
      if (estado.selecao[0]) estado.ativo = estado.selecao[0].documento_id;
      estado.vista = "paginas"; app.desenharBarra($("#barra-bancada")); app.desenharVista($("#conteudo"));
    } }));
  const ler = () => {
    const s = estado.selecao[0];
    const plano = s && app.planoPaginas ? app.planoPaginas(s.documento_id) : null;
    if (plano) return plano;
    if (s && s.paginas) return Array.from({ length: s.paginas }, (_, i) => ({ pagina: i + 1, rotacao: 0 }));
    throw new Error("Abra o editor de páginas para montar o plano.");
  };
  return { campo: area, ler };
}

// ------------------------------------------------------------------ execução
function lerParametros() {
  const params = {};
  for (const l of leitores) l.erro("");
  for (const l of leitores) {
    if (l.oculto) continue; // campo que não se aplica às escolhas atuais (ex.: x/y fora da posição personalizada)
    let v;
    try { v = l.ler(); }
    catch (e) { l.erro(e.message); if (l.foco) l.foco.focus(); throw e; }
    if (v !== undefined) params[l.nome] = v;
  }
  return params;
}

/** Cópia dos parâmetros sem os valores sigilosos (senhas e imagens de assinatura não ficam guardadas no estado). */
function semSigilo(params) {
  const c = { ...params };
  for (const l of leitores) if (l.sigiloso) delete c[l.nome];
  return c;
}

function limparSigilosos(concluido = true) {
  for (const l of leitores) {
    if (!l.sigiloso) continue;
    if (l.limpar) l.limpar(concluido);
    else if (l.foco && "value" in l.foco) l.foco.value = "";
  }
}

/** Erro do servidor que pertence a um campo: mostra junto ao campo e devolve true. */
function erroNoCampo(codigo, mensagem) {
  const nome = CAMPO_DO_ERRO[codigo];
  const l = nome && leitores.find((x) => x.nome === nome);
  if (!l) return false;
  l.erro(mensagem);
  if (l.foco && !l.foco.disabled) l.foco.focus();
  return true;
}

async function enviar(op, confirmado = false) {
  if (ocupada(execucao)) return;
  if (confirmado && (!execucao || avisoVencido())) {   // `carregarArquivos` troca a versão da seleção sem ninguém clicar
    if (execucao) largarAviso();
    mostrarErroForm("O arquivo selecionado mudou desde o aviso. Confira as opções e clique em Executar de novo.");
    return;
  }
  const aceite = confirmado ? execucao.aceite : undefined;   // riscos já aceitos neste mesmo pedido
  let params;
  try {
    if (confirmado && execucao && execucao.params) {
      // Reenvio após a confirmação: usa os parâmetros já conferidos e relê só os campos sigilosos.
      params = { ...execucao.params };
      for (const l of leitores) if (l.sigiloso && !l.oculto) {
        let v;
        try { v = l.ler(); }
        catch (e) { const msg = `${e.message} (necessário de novo para continuar)`; l.erro(msg); if (l.foco) l.foco.focus(); throw new Error(msg); }
        if (v !== undefined && v !== "") params[l.nome] = v;
      }
    } else params = lerParametros();
  }
  catch (e) { mostrarErroForm(e.message); return; }
  mostrarErroForm("");
  const { minimo, maximo } = entradasDe(op);
  const selecao = maximo ? estado.selecao : [];
  const n = selecao.length;
  const emLote = modoLote(op, n);
  if (!emLote && (n < minimo || n > maximo)) { mostrarErroForm("Ajuste a seleção de arquivos."); return; }
  if (confirmado) params[PARAM_OCULTO] = true;
  const entradas = selecao.map((s) => s.versao_id);
  const docsEntrada = selecao.map((s) => s.documento_id);
  const nomes = new Map(selecao.map((s) => [s.versao_id, (app.arquivo(s.documento_id) || {}).nome || nomeDocumento(s.documento_id)]));
  execucao = { opId: op.id, fase: "enviando", trabalho: null, erro: null, confirmacao: null, sinal: { parar: false }, params: semSigilo(params), entradas,
    docsEntrada, emLote, nomes, lote: null };
  const minha = execucao;
  minha.aceite = aceite;
  desenharExecucao();
  app.atualizarSelecaoFerramenta();
  try {
    if (emLote) {
      const lote = await executarLote(op.id, params, entradas, {
        sinal: minha.sinal,
        aoMudar: (l) => { minha.lote = l; minha.fase = resumoLote(l).fim ? "lote_fim" : "lote"; if (execucao === minha) desenharExecucao(); },
      });
      minha.lote = lote; minha.fase = "lote_fim";
      await app.carregarArquivos(app.documentosGerados(...(lote.trabalhos || [])));
      app.desenharVista($("#conteudo"));
      app.desenharBarra($("#barra-bancada"));
      const r = resumoLote(lote);
      if (estado.ferramenta !== op.id) avisar(`Lote de “${op.nome}”: ${r.concluidos} de ${r.total} concluídos.`, r.falhas ? "erro" : "ok");
    } else {
      const pedir = (dado = minha.aceite) => executarOperacao(op.id, params, entradas, {
        sinal: minha.sinal, aceite: (minha.aceite = dado),
        aoMudar: (t) => { minha.trabalho = t; minha.fase = t.estado; if (execucao === minha) desenharExecucao(); },
      });
      // Operação de risco (ADR 71): o servidor recusa o primeiro pedido com o texto dos riscos, e só segue com o aceite da pessoa.
      const t = op.risco ? await comAceiteDeRiscos(nomes.get(entradas[0]), pedir) : await pedir();
      if (!t) {   // a pessoa leu os riscos e desistiu
        if (execucao === minha) { execucao = null; desenharExecucao(); app.atualizarSelecaoFerramenta(); }
        return;
      }
      minha.trabalho = t; minha.fase = t.estado;
      if (t.estado === "concluido") {
        await app.carregarArquivos(app.documentosGerados(t));
        app.desenharVista($("#conteudo"));
        app.desenharBarra($("#barra-bancada"));
        if (estado.ferramenta !== op.id) avisar(`“${op.nome}” concluído.`, "ok");
        if (estado.regioesDe === op.id) estado.regioes = [];
        if (usaTipo(op, new Set(["desenhos"]))) app.limparDesenhos();
      } else if (t.estado === "falhou") {
        minha.erro = (t.erro && t.erro.mensagem) || "A operação falhou.";
        if (estado.ferramenta === op.id && t.erro && erroNoCampo(t.erro.codigo, minha.erro)) minha.noCampo = true;
        if (estado.ferramenta !== op.id) avisar(`“${op.nome}”: ${minha.erro}`, "erro");
      }
    }
  } catch (e) {
    if (e.codigo === "assinatura_requer_confirmacao") {
      minha.fase = "confirmar";
      minha.confirmacao = e.message;
      minha.podeConfirmar = op.parametros.some((p) => p.nome === PARAM_OCULTO);
    } else {
      minha.fase = "erro";
      minha.erro = emLote && e.indisponivel ? "O processamento em lote ainda não está disponível neste servidor." : e.message;
      if (estado.ferramenta === op.id && erroNoCampo(e.codigo, e.message)) minha.noCampo = true;
    }
  }
  // Valores sigilosos não ficam na tela depois do pedido (exceto enquanto aguardam a confirmação acima).
  if (minha.fase !== "confirmar" && estado.ferramenta === op.id) limparSigilosos(["concluido", "lote_fim"].includes(minha.fase));
  if (execucao === minha) { desenharExecucao(); app.atualizarSelecaoFerramenta(); }
}

function mostrarErroForm(msg) {
  let e = $("#erro-form-op");
  const form = $("#form-ferramenta");
  if (!e && form) { e = el("p", { class: "erro", id: "erro-form-op", role: "alert" }); form.append(e); }
  if (e) e.textContent = msg;
}

function desenharExecucao() {
  pintarExecucao();
  revelarFase(execucao, $("#confirmacao-op"), $("#execucao-op"));
}

function pintarExecucao() {
  const alvo = $("#execucao-op");
  const conf = $("#confirmacao-op");
  const b = $("#botao-executar");
  if (!alvo || !conf) return;
  alvo.replaceChildren(); conf.replaceChildren();
  const op = operacao(estado.ferramenta);
  if (!execucao || !op || execucao.opId !== op.id) { if (b && op) b.querySelector("span").textContent = rotuloExecutar(op); return; }
  const ocupado = ocupada(execucao);
  if (b) { b.disabled = ocupado || b.disabled; b.querySelector("span").textContent = rotuloExecutar(op); }

  if (execucao.fase === "confirmar") {
    // Assinar com certificado um arquivo já assinado acrescenta uma assinatura (as anteriores são mantidas e
    // reconferidas); nas demais ferramentas, alterar o conteúdo invalida as assinaturas existentes.
    const assinando = op.id === "assinar_certificado" || op.id === "assinar_token";
    const cx = el("input", { type: "checkbox", id: "confirma-assinado" });
    const seguir = botao(assinando ? "Assinar mesmo assim" : "Executar mesmo assim", { classe: assinando ? "primario" : "perigo", desativado: true, onclick: () => enviar(op, true) });
    cx.addEventListener("change", () => { seguir.disabled = !cx.checked; });
    const caixa = el("div", { class: "alerta alerta-aviso", role: "alert" },
      el("div", { class: "alerta-titulo" }, icone("assinatura", 16), el("strong", { texto: assinando ? "Arquivo já assinado" : "Arquivo com assinatura digital" })),
      el("p", { texto: execucao.confirmacao }));
    if (execucao.podeConfirmar) caixa.append(el("label", { class: "caixa-confirmacao", for: cx.id }, cx,
      el("span", { texto: assinando ? "Estou ciente e quero acrescentar a minha assinatura a este arquivo."
        : "Estou ciente de que o resultado não manterá a assinatura digital válida (o original continua preservado)." })),
    el("div", { class: "linha-botoes" }, botao("Cancelar", { classe: "secundario pequeno", onclick: () => { execucao = null; limparSigilosos(); desenharExecucao(); app.atualizarSelecaoFerramenta(); } }), seguir));
    else caixa.append(el("p", { class: "erro", texto: "Esta ferramenta não aceita confirmação para arquivos assinados. Escolha outro arquivo." }));
    conf.append(caixa);
    return;
  }
  if (execucao.fase === "lote") {
    alvo.append(progressoLote(execucao.lote, { aoCancelar: () => cancelarLote(execucao) }));
    return;
  }
  if (execucao.fase === "lote_fim") { alvo.append(resultadoLote(op, execucao.lote, execucao.nomes)); return; }
  if (ocupado) {
    const t = execucao.trabalho;
    const partes = t && t.progresso;   // trabalho longo feito em partes (OCR de arquivo grande): {feitas, total} em páginas
    const texto = execucao.fase === "enviando" ? "Enviando pedido…"
      : partes ? `${SITUACAO[execucao.fase]}: ${partes.feitas} de ${plural(partes.total, "página pronta", "páginas prontas")}` : SITUACAO[execucao.fase] + "…";
    alvo.append(el("div", { class: "progresso" },
      el("div", { class: "progresso-linha" }, el("span", { class: "girando", "aria-hidden": "true" }), el("span", { texto })),
      partes ? barraDeterminada("Progresso do trabalho", partes.feitas, partes.total, texto)
        : el("div", { class: "barra-progresso indeterminada", role: "progressbar", "aria-label": texto }, el("span")),
      t ? botao("Cancelar trabalho", { icone: "fechar", classe: "fantasma pequeno", onclick: async () => {
        try { await api("POST", `/api/v1/trabalhos/${t.id}/cancelar`); execucao.sinal.parar = true; execucao.fase = "cancelado"; desenharExecucao(); app.atualizarSelecaoFerramenta(); }
        catch (e) { avisar(e.message, "erro"); }
      } }) : null));
    return;
  }
  if (execucao.fase === "erro" || execucao.fase === "falhou") {
    if (execucao.noCampo) return; // a mensagem já está junto ao campo
    alvo.append(el("div", { class: "alerta alerta-erro", role: "alert" }, el("div", { class: "alerta-titulo" }, icone("alerta", 16), el("strong", { texto: "Não foi possível concluir" })),
      el("p", { texto: execucao.erro || "A operação falhou." })));
    return;
  }
  if (execucao.fase === "cancelado") { alvo.append(el("div", { class: "alerta" }, el("p", { texto: "Trabalho cancelado." }))); return; }
  if (execucao.fase === "concluido") alvo.append(resultadoTrabalho(op, execucao.trabalho));
}

// ------------------------------------------------------------------ lotes
async function cancelarLote(ex) {
  const pendentes = ((ex.lote && ex.lote.trabalhos) || []).filter((t) => !TERMINAIS.includes(t.estado));
  if (!pendentes.length) return;
  let falhas = 0;
  for (const t of pendentes) { try { await api("POST", `/api/v1/trabalhos/${t.id}/cancelar`); } catch { falhas++; } }
  avisar(falhas ? `${falhas} trabalho(s) não puderam ser cancelados (talvez já tenham terminado).` : "Trabalhos pendentes do lote cancelados.", falhas ? "erro" : "info");
}

/** Barra de progresso determinada do lote (exportada para a ferramenta Automatizar). */
function barraDeterminada(rotulo, feitas, total, texto) {
  const barra = el("div", { class: "barra-progresso", role: "progressbar", "aria-label": rotulo, "aria-valuemin": "0",
    "aria-valuemax": String(total), "aria-valuenow": String(feitas), "aria-valuetext": texto }, el("span", { class: "barra-progresso-valor" }));
  barra.firstChild.style.width = (total ? Math.round((feitas * 100) / total) : 0) + "%";
  return barra;
}

function progressoLote(lote, { aoCancelar } = {}) {
  const r = resumoLote(lote || {});
  const texto = `Lote: ${r.terminados} de ${r.total} ${r.total === 1 ? "terminado" : "terminados"}` + (r.falhas ? ` · ${plural(r.falhas, "falha", "falhas")}` : "");
  return el("div", { class: "progresso" },
    el("div", { class: "progresso-linha" }, el("span", { class: "girando", "aria-hidden": "true" }), el("span", { texto })),
    barraDeterminada("Progresso do lote", r.terminados, r.total || 0, texto),
    aoCancelar ? botao("Cancelar pendentes", { icone: "fechar", classe: "fantasma pequeno", onclick: aoCancelar }) : null);
}
app.progressoLote = progressoLote;
app.cancelarLote = cancelarLote;

function resultadoLote(op, lote, nomes = new Map()) {
  const r = resumoLote(lote || {});
  const atencao = ((lote && lote.trabalhos) || []).filter(pedeAtencao).length;
  const tudoOk = r.concluidos === r.total && !atencao;
  const caixa = el("div", { class: "resultado resultado-lote" });
  caixa.append(el("div", { class: "resultado-titulo" + (tudoOk ? "" : " com-falhas") },
    el("span", { class: "resultado-icone" }, icone(tudoOk ? "check" : "alerta", 16)),
    el("strong", { texto: `${op.nome}: lote ${tudoOk ? "concluído" : "terminado"}` })));
  caixa.append(el("p", { class: "ajuda", texto: [`${r.concluidos} de ${r.total} concluídos`, atencao ? `${atencao} com problema` : null, r.falhas ? plural(r.falhas, "falhou", "falharam") : null,
    r.cancelados ? plural(r.cancelados, "cancelado", "cancelados") : null].filter(Boolean).join(" · ") + "." }));
  const ul = el("ul", { class: "lista-lote" });
  const trabalhos = [...((lote && lote.trabalhos) || [])].sort((a, b) => (nomes.get(versaoEntrada(a)) || "").localeCompare(nomes.get(versaoEntrada(b)) || "", "pt-BR"));
  for (const t of trabalhos) {
    const nome = nomes.get(versaoEntrada(t)) || "Arquivo";
    const saida = t.resultado && Array.isArray(t.resultado.saidas) && t.resultado.saidas[0];
    const resumo = (t.erro && t.erro.mensagem) || resumoTrabalho(t), avisosDele = t.erro ? [] : avisosDe(t);
    const detalhe = avisosDele.length ? [resumo, ...avisosDele].filter(Boolean).map((f) => (/[.!?…]$/.test(f) ? f : f + ".")).join(" ") : resumo;
    ul.append(el("li", { class: "item-lote" },
      el("span", { class: "selo selo-trabalho-" + t.estado, texto: SITUACAO[t.estado] || t.estado }),
      el("span", { class: "item-lote-texto" }, el("span", { class: "saida-nome", texto: nome, title: nome }), detalhe ? el("span", { class: t.erro || pedeAtencao(t) ? "erro" : "sutil", texto: detalhe, title: detalhe }) : null),
      el("span", { class: "saida-acoes" },
        temAssinaturas(t) ? botao(`Ver a conferência de “${nome}”`, { icone: "olho", soIcone: true, classe: "fantasma mini", onclick: () => abrirAssinaturas(t, nome) }) : null,
        resultadoDisponivel(t) && t.resultado.arquivo ? botaoBaixarTrabalho(t) : null,
        saida && app.arquivo(saida.documento_id) ? botao(`Abrir o resultado de “${nome}”`, { icone: "olho", soIcone: true, classe: "fantasma mini", onclick: () => {
          estado.ativo = saida.documento_id; estado.vista = "visualizador"; app.desenharBarra($("#barra-bancada")); app.desenharVista($("#conteudo"));
        } }) : null)));
  }
  if (trabalhos.length) caixa.append(ul);
  caixa.append(el("p", { class: "ajuda", texto: "Os trabalhos do lote também aparecem em Atividade, agrupados." }));
  return caixa;
}
app.resultadoLote = resultadoLote;

function botaoBaixarTrabalho(t) {
  const nome = t.resultado.arquivo.nome || "arquivo";
  const b = botao(`Baixar ${nome}`, { icone: "baixar", soIcone: true, classe: "fantasma mini", onclick: async () => {
    b.disabled = true;
    try { await baixarResultado(t); } catch (e) { avisar(e.message, "erro"); } finally { b.disabled = false; }
  } });
  return b;
}

// ------------------------------------------------------------------ resultados
function resultadoTrabalho(op, t) {
  const r = t.resultado || {};
  const caixa = el("div", { class: "resultado" });
  caixa.append(el("div", { class: "resultado-titulo" }, el("span", { class: "resultado-icone" }, icone("check", 16)), el("strong", { texto: `${op.nome}: concluído` })));
  const { resumo, avisos } = r.conferencia || {};
  if (resumo) caixa.append(el("p", { class: "resultado-resumo", texto: resumo }));
  if (Array.isArray(avisos) && avisos.length) caixa.append(blocoAviso(...avisos));

  if (Array.isArray(r.saidas) && r.saidas.length) {
    const ul = el("ul", { class: "lista-saidas" });
    const intervalos = conferenciaBates(r.conferencia) ? r.conferencia.intervalos : [];
    r.saidas.forEach((s, i) => ul.append(itemSaida(s, intervalos[i])));
    caixa.append(ul);
    const CONFERENCIA = { conferida: !r.conferencia || "comparadas" in r.conferencia ? "Ordem das páginas conferida por leitor independente." : "Resultado conferido por leitor independente.", divergente: "Atenção: a conferência independente encontrou divergência na ordem das páginas.",
      falhou: "Não foi possível conferir a ordem das páginas de forma independente.",
      nao_verificada: "O leitor independente não conseguiu confirmar o resultado por inteiro. Confira as páginas antes de usar." };
    if (r.conferencia && !conferenciaEspecial(r.conferencia) && r.conferencia.estado !== "nao_aplicavel") caixa.append(el("p", { class: r.conferencia.estado === "divergente" ? "erro" : "ajuda",
      texto: CONFERENCIA[r.conferencia.estado] || `Conferência da ordem: ${r.conferencia.estado}.` }));
    if (op.altera_conteudo !== false && !Array.isArray(r.verificacoes) && !conferenciaEspecial(r.conferencia))
      caixa.append(el("p", { class: "ajuda", texto: "Lembre-se de verificar as tarjas do resultado antes de compartilhar." }));
  }
  if (r.conferencia && r.conferencia.acima_do_limite) caixa.append(blocoAviso(`Ficou acima do limite, por ter uma página só que já é maior que ele: ${r.conferencia.acima_do_limite.map((n) => `parte ${n}`).join(", ")}. Use “Comprimir” nela.`));
  if (r.conferencia && r.conferencia.paginas_retiradas && r.conferencia.paginas_retiradas.length) caixa.append(el("p", { class: "ajuda",
    texto: `Páginas retiradas, por serem folhas separadoras: ${r.conferencia.paginas_retiradas.join(", ")}. O original continua inteiro.` }));
  if (conferenciaAutomacao(r.conferencia)) caixa.append(resultadoAutomacao(r.conferencia));
  if (conferenciaBates(r.conferencia)) caixa.append(resultadoBates(op, r.conferencia));
  if (conferenciaDeItens(r.conferencia)) caixa.append(...resultadoDeItens(r.conferencia));
  if (conferenciaDeAssinatura(r.conferencia)) caixa.append(resultadoAssinaturaAplicada(r.conferencia));
  else if (conferenciaVisual(r.conferencia)) caixa.append(resultadoAssinaturaVisual(r.conferencia));
  if (r.arquivo && r.expirado_em) caixa.append(avisoExpirado());
  else if (r.arquivo) caixa.append(arquivoExportado(t), ...conferenciaDoArquivo(r.conferencia));
  if (Array.isArray(r.verificacoes)) for (const v of r.verificacoes) caixa.append(resultadoVerificacao({ ...v, apos: true, total: r.verificacoes.length }));
  if (r.verificacao_id || op.saida === "verificacao") caixa.append(resultadoVerificacao(r));
  if (r.comparacao && r.expirado_em) caixa.append(avisoExpirado());
  else if (r.comparacao) caixa.append(resultadoComparacao(t));
  if (Array.isArray(r.assinaturas)) caixa.append(resultadoAssinaturas(t));
  if (r.inspecao && r.expirado_em) caixa.append(avisoExpirado());
  else if (r.inspecao) caixa.append(resultadoInspecao(t));
  if (r.verificacao_ia && r.expirado_em) caixa.append(avisoExpirado());
  else if (r.verificacao_ia) caixa.append(cartaoVerificacao(t));
  if (r.ocr && r.expirado_em) caixa.append(avisoExpirado());
  else if (r.ocr) caixa.append(resultadoOcr(t));
  if (r.edicao_texto && r.expirado_em) caixa.append(avisoExpirado());
  else if (r.edicao_texto) caixa.append(resultadoEdicaoTexto(t));
  if (r.renomeado) caixa.append(resultadoRenomeado(r.renomeado));
  if (r.conferencia && Array.isArray(r.saidas)) caixa.append(...notasDaConferencia(r.conferencia));
  return caixa;
}

/** Depois do OCR: páginas em branco ou que não puderam ser lidas. A busca não as encontra. */
function avisoSemTexto(paginas) {
  const mostradas = paginas.slice(0, 30).join(", ") + (paginas.length > 30 ? ` e mais ${paginas.length - 30}` : "");
  return paginas.length === 1 ? `A página ${mostradas} ficou sem texto: está em branco ou não pôde ser lida. A busca não a encontra.`
    : `As páginas ${mostradas} ficaram sem texto: estão em branco ou não puderam ser lidas. A busca não as encontra.`;
}

/** Imagem e cor, fontes e notas: o que a conferência independente encontrou além de “conferido”. */
function notasDaConferencia(c) {
  const itens = (c.observacoes || []).map((texto) => el("p", { class: "ajuda", texto }));
  if (c.imagens_removidas != null) itens.push(el("p", { class: "ajuda", texto: `${plural(c.imagens_removidas, "imagem removida", "imagens removidas")}`
    + (c.imagens_restantes ? `; ${plural(c.imagens_restantes, "imagem ficou", "imagens ficaram")} (dentro de anotações ou desenhos agrupados).` : ".") }));
  if (Array.isArray(c.paginas_em_branco) && c.paginas_em_branco.length) itens.push(blocoAviso(`${c.paginas_em_branco.length === 1 ? "A página" : "As páginas"} `
    + `${c.paginas_em_branco.join(", ")} ${c.paginas_em_branco.length === 1 ? "ficou" : "ficaram"} em branco: eram só imagem (digitalização). O original continua preservado.`));
  if (Array.isArray(c.paginas_sem_texto) && c.paginas_sem_texto.length) itens.push(blocoAviso(avisoSemTexto(c.paginas_sem_texto)));
  if (c.texto_pesquisavel === false) itens.push(blocoAviso(c.aviso || "O resultado é só imagem: o texto deixou de ser selecionável e pesquisável."));
  if (Array.isArray(c.sem_incorporar_antes)) {
    const feitas = c.sem_incorporar_antes.filter((f) => !(c.sem_incorporar_depois || []).includes(f));
    itens.push(el("p", { class: "ajuda", texto: `Fontes incorporadas: ${feitas.join(", ") || "nenhuma"}.` }));
    if ((c.sem_incorporar_depois || []).length) itens.push(blocoAviso(`Continuam sem incorporar: ${c.sem_incorporar_depois.join(", ")}.`));
  }
  if (c.corrigidas != null) itens.push(el("p", { class: "ajuda", texto: `${plural(c.corrigidas, "palavra corrigida", "palavras corrigidas")}, `
    + `${plural(c.removidas, "removida", "removidas")}; texto pesquisável em ${c.paginas_com_texto} de ${plural(c.paginas, "página", "páginas")}. As imagens das páginas não mudaram.` }));
  if (c.notas != null) itens.push(el("p", { class: "ajuda", texto: `${plural(c.notas, "comentário gravado", "comentários gravados")} como nota no PDF`
    + (c.resolvidos_fora ? `; ${plural(c.resolvidos_fora, "comentário resolvido ficou", "comentários resolvidos ficaram")} de fora.` : ".") }));
  if (c.editados != null) {
    // "editados" conta todas as edições, inclusive os parágrafos apagados e os movidos.
    const detalhe = [c.removidos ? plural(c.removidos, "apagado", "apagados") : "", c.movidos ? plural(c.movidos, "movido", "movidos") : ""].filter(Boolean);
    itens.push(el("p", { class: "ajuda", texto: plural(c.editados, "parágrafo editado", "parágrafos editados")
      + (detalhe.length ? ` (${detalhe.join(", ")})` : "")
      + (Array.isArray(c.fontes) && c.fontes.length ? `; texto redesenhado com ${c.fontes.join(", ")}.` : ".") }));
  }
  if (Array.isArray(c.sobreposicoes) && c.sobreposicoes.length) itens.push(blocoAviso(`${c.sobreposicoes.length === 1 ? "Na página" : "Nas páginas"} `
    + `${c.sobreposicoes.join(", ")}, um parágrafo editado encosta em outro texto ou passou por cima dele. Confira no visualizador.`));
  return itens;
}

/** Leitura do OCR para revisão: o resumo vem no trabalho; as palavras, do relatório cifrado (tela em revisao_ocr.js). */
function resultadoOcr(t) {
  const o = t.resultado.ocr;
  const itens = [["Palavras lidas", o.palavras], ["Para conferir", o.suspeitas], ["Confiança média", o.media == null ? "—" : `${Math.round(o.media)}%`],
    ["Páginas lidas", o.paginas_lidas]];
  if (o.paginas_puladas) itens.push(["Páginas de fora", o.paginas_puladas]);
  const caixa = el("div", { class: "inspecao" }, listaDefinicoes(itens));
  if (o.paginas_puladas) caixa.append(el("p", { class: "ajuda", texto: "Páginas que já tinham texto ficam de fora: o OCR só vale para páginas digitalizadas." }));
  caixa.append(botao("Revisar palavras", { icone: "editar", classe: "primario largo", onclick: () => app.abrirRevisaoOcr(t) }));
  return caixa;
}

/** Leitura dos parágrafos para edição: as contagens vêm no trabalho; o texto e as posições, do relatório cifrado (editor_texto.js). */
function resultadoEdicaoTexto(t) {
  const r = t.resultado.edicao_texto;
  const itens = [["Páginas lidas", r.paginas], ["Parágrafos", r.paragrafos]];
  if (r.recortados) itens.push(["Não editáveis (recorte)", r.recortados]);
  const caixa = el("div", { class: "inspecao" }, listaDefinicoes(itens));
  caixa.append(botao("Editar parágrafos", { icone: "editar", classe: "primario largo", onclick: () => app.abrirEditorTexto(t) }));
  return caixa;
}

/** O relatório que está em `conteudo`, no papel ou salvo em PDF pelo navegador. O papel anda sozinho: leva o nome do arquivo, a data e o que ele não é. */
const botaoImprimir = (titulo, conteudo, t) => el("div", { class: "linha-botoes nao-imprimir" },
  botao("Imprimir ou salvar em PDF", { icone: "arquivo", classe: "secundario pequeno", onclick: () => {
  const nomes = (t.entradas || []).map((v) => (app.arquivoDaVersao(v) || {}).nome).filter(Boolean);
  imprimir(titulo, conteudo, [...(nomes.length ? [`Arquivo: ${nomes.join(", ")}`] : []), `Impresso em ${new Date().toLocaleString("pt-BR")}.`,
    "Conferência técnica feita por programa. Não é parecer nem substitui a conferência nos canais oficiais."]);
} }));

/** Relatórios de inspeção (propriedades, PDF/A, JavaScript): o resumo vem no trabalho; o detalhe, do relatório cifrado. */
function resultadoInspecao(t) {
  const r = t.resultado.inspecao;
  const dl = el("dl", { class: "resumo-inspecao" });
  for (const [k, v] of r.resumo || []) dl.append(el("dt", { texto: k }), el("dd", { texto: String(v ?? "—") }));
  const caixa = el("div", { class: "inspecao" }, dl);
  for (const a of r.alertas || []) caixa.append(el("div", { class: "alerta alerta-aviso" },
    el("div", { class: "alerta-titulo" }, icone("alerta", 16), el("strong", { texto: "Atenção" })), el("p", { texto: a })));
  if (t.resultado.relatorio) caixa.append(botao("Ver relatório completo", { icone: "lista", classe: "secundario largo", onclick: () => abrirRelatorioInspecao(t) }));
  return caixa;
}

function listaDefinicoes(itens) {
  const dl = el("dl", { class: "resumo-inspecao" });
  for (const [k, v] of itens) dl.append(el("dt", { texto: k }), el("dd", { texto: String(v ?? "—") }));
  return dl;
}

async function abrirRelatorioInspecao(t) {
  let rel;
  try { rel = await api("GET", `/api/v1/trabalhos/${t.id}/relatorio`); }
  catch (e) { avisar(e.message, "erro"); return; }
  await app.garantirVersoes(t.entradas || []).catch(() => {}); // sem o nome do arquivo, o relatório ainda abre
  await dialogo(rel.titulo || "Relatório", (corpo) => {
    corpo.append(botaoImprimir(rel.titulo || "Relatório", corpo, t));
    if (rel.aviso) corpo.append(el("p", { class: "sutil", texto: rel.aviso }));
    if (!(rel.secoes || []).length) corpo.append(vazio("Nada a mostrar.", "check"));
    for (const s of rel.secoes || []) {
      const sec = el("section", { class: "secao-inspecao" }, el("h3", { texto: s.titulo }));
      if (s.nota) sec.append(el("p", { class: "ajuda", texto: s.nota }));
      if (s.itens && s.itens.length) sec.append(listaDefinicoes(s.itens));
      if (s.tabela && (s.tabela.linhas || []).length) {
        const corpoTabela = el("tbody", {}, ...s.tabela.linhas.map((l) => el("tr", {}, ...l.map((v) => el("td", { texto: String(v ?? "—") })))));
        sec.append(el("div", { class: "tabela-rolagem" }, el("table", { class: "tabela tabela-inspecao" },
          el("thead", {}, el("tr", {}, ...s.tabela.colunas.map((c) => el("th", { scope: "col", texto: c })))), corpoTabela)));
      } else if (s.tabela) sec.append(el("p", { class: "sutil", texto: "Nenhum item." }));
      // código de script: só texto (textContent), nunca interpretado
      if (s.codigo != null) sec.append(el("pre", { class: "codigo-inspecao", texto: s.codigo }));
      corpo.append(sec);
    }
  }, { largo: true });
}
app.abrirRelatorioInspecao = abrirRelatorioInspecao;
app.abrirRelatorioVerificacao = abrirRelatorioVerificacao;
app.resultadoTrabalho = resultadoTrabalho;

/** Renomear pelo título: mostra o nome anterior e permite voltar a ele. */
function resultadoRenomeado(rn) {
  const frase = el("p", { texto: `O documento “${rn.de}” agora se chama “${rn.para}”. O conteúdo e as versões não mudaram.` });
  const caixa = el("div", { class: "renomeado" }, frase);
  const desfazer = botao("Desfazer", { icone: "voltar", classe: "fantasma pequeno", onclick: async () => {
    desfazer.disabled = true;
    try {
      await api("PATCH", `/api/v1/arquivos/${rn.documento_id}`, { nome: rn.de });
    } catch (e) { avisar(e.message, "erro"); desfazer.disabled = false; return; }
    frase.textContent = `O nome voltou a ser “${rn.de}”.`;
    desfazer.remove();
    avisar(`O nome voltou a ser “${rn.de}”.`, "ok");
    await app.carregarArquivos();
    app.atualizarTudo(); // a grade e a bancada mostram o nome de volta
  } });
  caixa.append(desfazer);
  return caixa;
}
app.resultadoTrabalho = resultadoTrabalho;

// Formas de `resultado.conferencia`: ordem de páginas (padrão), assinatura digital ou assinatura visual (carimbo).
const conferenciaDeAssinatura = (c) => !!(c && (c.assinatura || "assinaturas_depois" in c));
const conferenciaVisual = (c) => !!(c && c.posicao && typeof c.posicao === "object");
const conferenciaAutomacao = (c) => !!(c && c.automacao && Array.isArray(c.passos));
const conferenciaBates = (c) => !!(c && Array.isArray(c.intervalos));
const conferenciaDeItens = (c) => !!(c && ("campos" in c || "anexos" in c));
const conferenciaEspecial = (c) => conferenciaDeAssinatura(c) || conferenciaVisual(c) || conferenciaAutomacao(c) || conferenciaBates(c) || conferenciaDeItens(c);

/** Numeração Bates: conferência e ponto de partida do próximo lote (o intervalo de cada documento vai junto do arquivo gerado). */
function resultadoBates(op, c) {
  const caixa = el("div", { class: "resultado-bates" }, el("p", { class: "ajuda", texto: c.estado === "conferida" ? "Numeração conferida página a página por leitor independente."
    : "A numeração está em todas as páginas, mas o texto original não pôde ser comparado por inteiro. Confira o resultado." }));
  if (leitor("inicio") && estado.ferramenta === op.id) caixa.append(botao(`Continuar a partir de ${c.proximo}`, { icone: "bates", classe: "secundario pequeno", onclick: () => {
    const l = leitor("inicio"); l.foco.value = String(c.proximo); l.foco.focus();
  } }));
  else caixa.append(el("p", { class: "ajuda", texto: `Próximo número livre: ${c.proximo}.` }));
  return caixa;
}

/** Formulários e anexos: quantos itens foram relidos no resultado e o que ainda falta preencher. */
function resultadoDeItens(c) {
  const texto = "campos" in c ? `${plural(c.campos, "campo conferido", "campos conferidos")} no resultado.`
    : c.anexos ? `${plural(c.anexos, "anexo conferido", "anexos conferidos")} no resultado (nome e conteúdo).` : "O PDF ficou sem anexos.";
  const vazios = c.obrigatorios_vazios || [];
  return [el("p", { class: "ajuda", texto }),
    c.anexos ? el("p", { class: "ajuda", texto: "Os anexos ficam guardados dentro do PDF e não viram páginas. Para ver, use “Extrair anexos” ou clique no ícone de clipe do seu leitor de PDF." }) : null,
    vazios.length ? el("div", { class: "alerta alerta-aviso" }, el("div", { class: "alerta-titulo" }, icone("alerta", 16), el("strong", { texto: "Campos obrigatórios vazios" })), el("p", { texto: vazios.join(", ") + "." })) : null].filter(Boolean);
}

const ROTULO_CONFERENCIA = { conferida: "conferida", concluida: "concluída", divergente: "divergente", falhou: "falhou", sem_mudanca: "sem mudança" };
/** Resultado de executar_automacao: os passos como lista de conferência. */
function resultadoAutomacao(c) {
  const ok = c.estado === "concluida";
  const ol = el("ol", { class: "lista-checklist" });
  for (const ps of c.passos) {
    const est = ps.conferencia && typeof ps.conferencia === "object" ? ps.conferencia.estado : ps.conferencia;
    const atencao = ["divergente", "falhou", "indicios"].includes(est) || !!ps.avisos;
    const arquivos = Array.isArray(ps.arquivos) ? ps.arquivos.length : ps.arquivos;
    const detalhes = [arquivos != null ? plural(arquivos, "arquivo", "arquivos") : null, ps.tamanho_bytes != null ? tamanho(ps.tamanho_bytes) : null,
      est && est !== "nao_aplicavel" ? `conferência: ${ROTULO_VERIF[est] || ROTULO_CONFERENCIA[est] || String(est).replace(/_/g, " ")}` : null].filter(Boolean).join(" · ");
    ol.append(el("li", { class: "item-checklist" + (atencao ? " atencao" : "") },
      el("span", { class: "marca-checklist", "aria-hidden": "true" }, icone(atencao ? "alerta" : "check", 13)),
      el("span", { class: "texto-checklist" }, el("span", { class: "nome-passo", texto: `${ps.passo ?? ""}${ps.passo != null ? ". " : ""}${ps.nome || nomeOperacao(ps.operacao)}` }),
        detalhes ? el("span", { class: "sutil", texto: detalhes }) : null,
        ...[ps.resumo, ...(ps.avisos || []), ...(ps.observacoes || [])].filter(Boolean).map((texto) => el("span", { class: "sutil", texto })),
        ps.paginas_sem_texto ? el("span", { class: "sutil", texto: avisoSemTexto(ps.paginas_sem_texto) }) : null)));
  }
  return el("div", { class: "checklist-automacao" },
    el("p", { class: "checklist-titulo" }, icone("automacao", 15), el("strong", { texto: `Automação “${(c.automacao && c.automacao.nome) || "sem nome"}”` }),
      el("span", { class: ok ? "sutil" : "erro", texto: ok ? plural(c.passos.length, "passo concluído", "passos concluídos") : `situação: ${c.estado}` })),
    ol);
}

function blocoAviso(...textos) {
  return el("div", { class: "alerta alerta-aviso" }, el("div", { class: "alerta-titulo" }, icone("info", 16), el("strong", { texto: "Importante" })),
    textos.map((texto) => el("p", { texto })));
}

function resultadoAssinaturaAplicada(c) {
  const caixa = el("div", { class: "assinaturas" });
  const ok = c.estado === "conferida";
  const contagem = c.assinaturas_antes != null && c.assinaturas_depois != null
    ? `O arquivo tinha ${plural(c.assinaturas_antes, "assinatura", "assinaturas")} e agora tem ${c.assinaturas_depois}.` : null;
  caixa.append(el("div", { class: "alerta " + (ok ? "alerta-ok" : "alerta-erro"), role: ok ? null : "alert" },
    el("div", { class: "alerta-titulo" }, icone(ok ? "check" : "alerta", 16),
      el("strong", { texto: ok ? (c.removida ? "Assinatura digital removida e conferida" : "Assinatura aplicada e conferida") : `A conferência da assinatura não confirmou o resultado (${c.estado}).` })),
    contagem ? el("p", { texto: contagem }) : null,
    c.titular ? el("p", { texto: `Titular do certificado: ${c.titular}` }) : null));
  if (c.assinatura) caixa.append(cartaoAssinatura(c.assinatura, 0));
  if (c.aviso) caixa.append(blocoAviso(c.aviso));
  return caixa;
}

function resultadoAssinaturaVisual(c) {
  const caixa = el("div", { class: "assinaturas" });
  const ok = c.estado === "conferida";
  const pos = c.posicao || {};
  const n = (x) => (x == null ? "?" : Math.round(Number(x)));
  caixa.append(el("div", { class: "alerta " + (ok ? "alerta-ok" : "alerta-erro"), role: ok ? null : "alert" },
    el("div", { class: "alerta-titulo" }, icone(ok ? "check" : "alerta", 16),
      el("strong", { texto: ok ? "Imagem da assinatura aplicada e conferida" : `A conferência não confirmou o resultado (${c.estado}).` })),
    el("p", { texto: (c.paginas_assinadas ? `Na página ${c.pagina}, área` : `Página ${c.pagina ?? "?"}${c.paginas ? ` de ${c.paginas}` : ""}; área`)
      + ` de ${n(pos.largura)} × ${n(pos.altura)} pt a (${n(pos.x)}, ${n(pos.y)}) pt do canto inferior esquerdo.` })));
  caixa.append(blocoAviso(c.aviso || "Uma assinatura visual é só uma imagem na página: não é assinatura digital e não garante autoria nem integridade."));
  return caixa;
}

/** Exportações: o que outro leitor encontrou no PDF e também está no arquivo gerado. */
function conferenciaDoArquivo(c) {
  if (!c) return [];
  const notas = (c.observacoes || []).map((texto) => el("p", { class: "ajuda", texto }));
  if (!c.estado) return notas;
  if (c.estado === "nao_aplicavel") return [blocoAviso("O PDF não tem texto para comparar com o arquivo. Se ele for digitalizado, use o OCR antes de converter."), ...notas];
  const texto = "imagens" in c ? `${plural(c.imagens, "imagem extraída", "imagens extraídas")}.`
    : "fotos" in c ? `${plural(c.fotos, "foto separada", "fotos separadas")}.` + (c.descartadas
      ? ` ${plural(c.descartadas, "recorte estreito, como uma linha de texto, ficou", "recortes estreitos, como linhas de texto, ficaram")} de fora.` : "")
    : "palavras" in c ? `${c.encontradas} de ${plural(c.palavras, "palavra diferente", "palavras diferentes")} do PDF estão no arquivo.`
    : "tabelas" in c ? `${plural(c.tabelas, "tabela encontrada", "tabelas encontradas")}, com ${plural(c.celulas, "célula preenchida", "células preenchidas")}.`
    : "paginas" in c ? `${plural(c.paginas, "página conferida", "páginas conferidas")} no arquivo.` : "";
  if (c.estado === "conferida") return [el("p", { class: "ajuda", texto: `Conteúdo conferido. ${texto}`.trim() }), ...notas];
  return [el("div", { class: "alerta alerta-aviso" }, el("div", { class: "alerta-titulo" }, icone("alerta", 16), el("strong", { texto: "Confira o arquivo" })),
    el("p", { texto: `A conferência encontrou diferenças. ${texto} Compare com o PDF antes de usar.` })), ...notas];
}

const avisoExpirado = () => el("p", { class: "ajuda", texto: "Este resultado expirou: arquivos exportados e relatórios ficam guardados por um prazo definido pela administração. Execute a ferramenta de novo para gerar outro." });

/** Saída "arquivo" (exportações): não vira versão; baixa-se de GET /trabalhos/{id}/arquivo. */
function arquivoExportado(t) {
  const arq = t.resultado.arquivo;
  const nome = arq.nome || "arquivo";
  const [tipo, ic] = tipoArquivo(arq.tipo);
  const baixar = botao(`Baixar ${nome}`, { icone: "baixar", classe: "primario largo botao-baixar-arquivo", title: `Baixar ${nome}`, onclick: async () => {
    baixar.disabled = true;
    try { await baixarResultado(t); } catch (e) { avisar(e.message, "erro"); } finally { baixar.disabled = false; }
  } });
  return el("div", { class: "arquivo-exportado" },
    el("div", { class: "saida" }, el("span", { class: "saida-icone" }, icone(ic, 18)),
      el("span", { class: "saida-texto" }, el("span", { class: "saida-nome", texto: nome, title: nome }),
        el("span", { class: "sutil", texto: [tipo, tamanho(arq.tamanho_bytes)].filter(Boolean).join(" · ") }))),
    baixar,
    arq.sha256 ? el("p", { class: "sutil hash", texto: `SHA-256: ${arq.sha256}`, title: arq.sha256 }) : null,
    el("p", { class: "ajuda", texto: "O arquivo não fica em Meus arquivos. Você pode baixá-lo de novo em Atividade." }));
}

function itemSaida(s, intervalo = null) {
  const doc = estado.conhecidos.get(s.documento_id);
  const nome = doc ? doc.nome : nomeDocumento(s.documento_id);
  const li = el("li", { class: "saida" });
  li.append(el("span", { class: "saida-icone" }, icone("pdf", 18)),
    el("span", { class: "saida-texto" }, el("span", { class: "saida-nome", texto: nome, title: nome }),
      el("span", { class: "sutil", texto: [s.numero ? `v${s.numero}` : null, s.paginas != null ? plural(s.paginas, "página", "páginas") : null, doc && doc.sou_dono ? "em Meus arquivos" : null].filter(Boolean).join(" · ") }),
      intervalo ? el("strong", { class: "saida-intervalo", texto: intervalo.primeiro === intervalo.ultimo ? intervalo.primeiro : `${intervalo.primeiro} a ${intervalo.ultimo}` }) : null),
    el("span", { class: "saida-acoes" },
      botao(`Visualizar “${nome}”`, { icone: "olho", soIcone: true, classe: "fantasma mini", onclick: () => { estado.ativo = s.documento_id; estado.vista = "visualizador"; app.desenharBarra($("#barra-bancada")); app.desenharVista($("#conteudo")); } }),
      botao(`Detalhes de “${nome}”`, { icone: "info", soIcone: true, classe: "fantasma mini", onclick: () => app.abrirDetalhes(s.documento_id) }),
      botao(`Baixar “${nome}”`, { icone: "baixar", soIcone: true, classe: "fantasma mini", onclick: () => baixarComo(`/api/v1/versoes/${s.versao_id}/conteudo`, nome).catch((e) => avisar(e.message, "erro")) }),
      botao(`Selecionar somente “${nome}”`, { icone: "selecionar-todos", soIcone: true, classe: "fantasma mini", onclick: () => {
        const a = app.arquivo(s.documento_id); if (!a) return;
        estado.selecao = []; app.alternarSelecao(a);
      } })));
  return li;
}

function resultadoVerificacao(r) {
  const bloco = el("div", { class: "verificacao-resultado" });
  const nAchados = Array.isArray(r.achados) ? r.achados.length : r.achados;
  if (r.apos) {
    const doc = r.versao_id && app.arquivoDaVersao(r.versao_id);
    bloco.append(el("p", { class: "rotulo", texto: r.total > 1 && doc ? `Verificação de tarjas de “${doc.nome}”` : "Verificação de tarjas do resultado" }));
  }
  bloco.append(el("div", { class: "linha" }, seloVerificacao({ estado: r.estado }), nAchados ? el("span", { class: "sutil", texto: plural(nAchados, "achado", "achados") }) : null));
  const paginas = (r.paginas || []).join(", ");
  const texto = { sem_indicios: "Nenhum indício de tarja falsa, marcação pendente ou texto oculto.",
    indicios: `Possível(is) falha(s) de tarja${paginas ? ` na(s) página(s) ${paginas}` : ""}. Veja as regiões destacadas.`,
    inconclusiva: "Verificação inconclusiva: a liberação automática (link externo) fica bloqueada." }[r.estado];
  if (texto) bloco.append(el("p", { texto }));
  const detalhes = el("div", { class: "achados" });
  bloco.append(detalhes);
  if (Array.isArray(r.achados) && r.achados.length && r.versao_id) detalhes.append(app.listaAchados(r.versao_id, r.achados));
  else if (r.versao_id && (nAchados || r.estado !== "sem_indicios")) carregarAchados(r.versao_id, r.verificacao_id, detalhes);
  return bloco;
}

async function carregarAchados(versaoId, verificacaoId, alvo) {
  try {
    const d = await api("GET", `/api/v1/versoes/${versaoId}/verificacoes`);
    const v = d.verificacoes.find((x) => x.id === verificacaoId) || d.verificacoes[0];
    if (!v) return;
    if (v.estado === "inconclusiva" && v.motivo) alvo.append(el("p", { class: "erro", texto: v.motivo }));
    if (v.achados && v.achados.length) alvo.append(app.listaAchados(versaoId, v.achados));
  } catch (e) { alvo.append(el("p", { class: "erro", texto: e.message })); }
}

function resultadoComparacao(t) {
  const res = (t.resultado.comparacao && t.resultado.comparacao.resumo) || {};
  const item = (rotulo, valor, classe = "") => el("div", { class: "estatistica " + classe }, el("span", { class: "estatistica-valor", texto: String(valor ?? "–") }), el("span", { class: "estatistica-rotulo", texto: rotulo }));
  return el("div", { class: "comparacao-resumo" },
    el("div", { class: "estatisticas" }, item("Páginas em A", res.paginas_a), item("Páginas em B", res.paginas_b),
      item("Alteradas", res.alteradas, res.alteradas ? "destaque" : ""), item("Iguais", res.iguais)),
    res.aviso ? blocoAviso(res.aviso) : null,
    botao("Ver relatório de diferenças", { icone: "comparar", classe: "secundario largo", onclick: () => abrirRelatorio(t) }));
}

const ROTULO_ASSINATURA = { tipo: "Tipo", signatario: "Signatário", titular: "Titular do certificado", emissor: "Emissor", data: "Data da assinatura",
  motivo: "Motivo", local: "Local", valido_de: "Certificado válido de", valido_ate: "Certificado válido até", algoritmo: "Algoritmo",
  campo: "Campo", referencia_de_tempo: "Referência de tempo", revogacao: "Revogação", erro_cadeia: "Problema na cadeia",
  numero_serie: "Número de série", tamanho_chave: "Tamanho da chave (bits)", erro: "Erro", mensagem: "Mensagem" };
const VERIFICACOES_ASSINATURA = [["valida", "Assinatura íntegra"], ["cadeia_valida", "Cadeia de certificados válida"], ["confiavel", "Emissor confiável"],
  ["dentro_da_validade", "Certificado dentro da validade"], ["cobre_documento_inteiro", "Cobre o documento inteiro"]];

function valorLegivel(v) {
  if (v === true) return "Sim";
  if (v === false) return "Não";
  if (v == null) return "–";
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}T/.test(v)) return new Date(v).toLocaleString("pt-BR");
  if (Array.isArray(v)) return v.map(valorLegivel).join(", ");
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}
app.valorLegivel = valorLegivel;
app.rotuloChave = (k, mapa = {}) => mapa[k] || (k.charAt(0).toUpperCase() + k.slice(1)).replace(/_/g, " ");

function resultadoAssinaturas(t) {
  const r = t.resultado, lista = r.assinaturas;
  const caixa = el("div", { class: "assinaturas" });
  if (r.aviso) caixa.append(el("div", { class: "alerta alerta-aviso" }, el("div", { class: "alerta-titulo" }, icone("info", 16), el("strong", { texto: "Importante" })), avisoIcp(r.aviso)));
  if (!lista.length) { caixa.append(el("p", { class: "ajuda", texto: "Nenhuma assinatura digital encontrada no arquivo." }),
    botaoImprimir("Conferência de assinaturas", caixa, t)); return caixa; }
  caixa.append(el("p", { class: "sutil", texto: plural(r.total ?? lista.length, "assinatura encontrada", "assinaturas encontradas") }));
  lista.forEach((a, i) => caixa.append(a && a.icp ? cartaoIcp(a, i) : cartaoAssinatura(a, i)));   // sem `icp`: relatório de antes da ADR 84
  caixa.append(botaoImprimir("Conferência de assinaturas", caixa, t));
  return caixa;
}

const temAssinaturas = (t) => t.estado === "concluido" && !!t.resultado && Array.isArray(t.resultado.assinaturas);

/** O mesmo resultado da ferramenta, para quem validou em lote ou volta depois pela Atividade. */
function abrirAssinaturas(t, nome = "") {
  return dialogo(nome ? `Assinaturas de “${nome}”` : "Assinaturas", (corpo) => { corpo.append(resultadoAssinaturas(t)); }, { largo: true });
}
app.temAssinaturas = temAssinaturas;
app.abrirAssinaturas = abrirAssinaturas;

function cartaoAssinatura(a, i) {
  {
    a = a || {};
    const conhecidas = VERIFICACOES_ASSINATURA.filter(([k]) => k in a);
    const ok = conhecidas.length ? conhecidas.every(([k]) => a[k] === true) && !a.erro : a.valida === true;
    const cartaoA = el("section", { class: "cartao-assinatura" + (ok ? " ok" : " problema") });
    cartaoA.append(el("div", { class: "cartao-assinatura-topo" }, icone("assinatura", 16),
      el("strong", { texto: a.signatario || a.titular || `Assinatura ${i + 1}` }),
      el("span", { class: "selo " + (ok ? "selo-sem_indicios" : a.valida === false || a.erro ? "selo-indicios" : "selo-inconclusiva"),
        texto: ok ? "Válida" : a.valida === false || a.erro ? "Com problema" : "Com ressalvas" })));
    if (conhecidas.length || "autoassinado" in a) {
      const ul = el("ul", { class: "checagens" });
      for (const [k, rot] of conhecidas) ul.append(el("li", { class: a[k] ? "sim" : "nao" }, icone(a[k] ? "check" : "fechar", 14), el("span", { texto: rot })));
      if (a.autoassinado) ul.append(el("li", { class: "nao" }, icone("alerta", 14), el("span", { texto: "Certificado autoassinado" })));
      cartaoA.append(ul);
    }
    const dl = el("dl", { class: "lista-dados" });
    const ignorar = new Set([...VERIFICACOES_ASSINATURA.map(([k]) => k), "autoassinado", "signatario"]);
    const chaves = [...Object.keys(ROTULO_ASSINATURA).filter((k) => k in a), ...Object.keys(a).filter((k) => !(k in ROTULO_ASSINATURA))];
    for (const k of chaves) {
      if (ignorar.has(k) || a[k] == null || a[k] === "") continue;
      dl.append(el("dt", { texto: app.rotuloChave(k, ROTULO_ASSINATURA) }), el("dd", { class: k === "erro" ? "erro" : "", texto: valorLegivel(a[k]) }));
    }
    if (dl.childElementCount) cartaoA.append(dl);
    return cartaoA;
  }
}

// ---- relatório de comparação -------------------------------------------------------------------
const ROTULO_PAGINA_CMP = { igual: "Igual", alterada: "Alterada", somente_a: "Só no arquivo A", somente_b: "Só no arquivo B" };

const milimetros = ([l, a]) => `${Math.round((l * 25.4) / 72)} × ${Math.round((a * 25.4) / 72)} mm`;

function oQueMudouNaPagina(p) {
  const frases = [];
  if (p.tamanhos) frases.push(`A página mudou de tamanho: de ${milimetros(p.tamanhos[0])} para ${milimetros(p.tamanhos[1])}. O conteúdo dela não foi comparado.`);
  else if (p.estado === "alterada") {
    const lugares = p.areas.length + (p.areas_a_mais || 0), parte = p.parte < 0.01 ? "menos de 1%" : `perto de ${Math.round(p.parte * 100)}%`;
    frases.push(`Mudou ${parte} da página, em ${plural(lugares, "lugar", "lugares")}.${p.areas_a_mais ? ` Estão marcados os ${p.areas.length} maiores.` : ""}`);
  }
  if (p.fora_do_lugar) frases.push("O conteúdo inteiro saiu um pouco do lugar: uma troca pequena, como a de um número, pode escapar.");
  return frases.join(" ");
}

/** Comparação da aparência: as duas páginas lado a lado, com o que mudou contornado. */
function relatorioAparencia(corpo, rel, t, legenda) {
  const [versaoA, versaoB] = t.entradas || [], area = el("div", { class: "relatorio" });
  const cx = el("input", { type: "checkbox", id: "so-alteradas" }); cx.checked = true;
  const coluna = (nome, versao, pagina, p) => el("div", { class: "coluna-" + nome.toLowerCase() }, el("h4", { texto: pagina ? `${nome}, página ${pagina}` : nome }),
    pagina ? app.paginaComDestaque(versao, pagina, p.areas, "Mudou aqui") : el("p", { class: "sutil", texto: "Esta página não existe neste arquivo." }));
  const desenhar = () => {
    const paginas = rel.paginas.filter((p) => !cx.checked || p.estado !== "igual");
    area.replaceChildren(...(paginas.length ? paginas.map((p) => el("section", { class: "pagina-relatorio estado-" + p.estado },
      el("h3", {}, `Página ${p.pagina} `, el("span", { class: "selo selo-cmp-" + p.estado, texto: ROTULO_PAGINA_CMP[p.estado] || p.estado })),
      oQueMudouNaPagina(p) ? el("p", { class: "sutil", texto: oQueMudouNaPagina(p) }) : null,
      el("div", { class: "lado-a-lado" }, coluna("A", versaoA, p.pagina_a, p), coluna("B", versaoB, p.pagina_b, p))))
      : [vazio("Nenhuma diferença de aparência encontrada.", "check")]));
  };
  cx.addEventListener("change", desenhar);
  if (rel.resumo.aviso) corpo.append(blocoAviso(rel.resumo.aviso));
  corpo.append(legenda, el("p", { class: "ajuda", texto: "As páginas foram comparadas como desenho, em tons de cinza: uma mudança só de cor pode não aparecer." }),
    el("label", { class: "caixa", for: cx.id }, cx, el("span", { texto: "Mostrar só páginas com diferenças" })), area);
  desenhar();
}

async function abrirRelatorio(t) {
  if (!t.resultado) t.resultado = {};
  let rel;
  try { rel = await api("GET", `/api/v1/trabalhos/${t.id}/relatorio`); }
  catch (e) { avisar(e.indisponivel ? "O relatório detalhado ainda não está disponível neste servidor." : e.message, "erro"); return; }
  await app.garantirVersoes(t.entradas || []).catch(() => {}); // sem os nomes, o relatório ainda abre
  const [a, b] = (t.entradas || []).map((vid) => (app.arquivoDaVersao(vid) || {}).nome);
  await dialogo("Relatório de comparação", (corpo) => {
    const legenda = el("p", { class: "sutil", texto: `A: ${a || "primeiro arquivo"} · B: ${b || "segundo arquivo"}` });
    if (rel.modo === "aparencia") { relatorioAparencia(corpo, rel, t, legenda); return; }
    let modo = "lado";
    let soAlteradas = true;
    const area = el("div", { class: "relatorio" });
    const cx = el("input", { type: "checkbox", id: "so-alteradas" }); cx.checked = true;
    cx.addEventListener("change", () => { soAlteradas = cx.checked; desenhar(); });
    const seg = el("div", { class: "segmentado", role: "radiogroup", "aria-label": "Modo de exibição" });
    for (const [v, r] of [["lado", "Lado a lado"], ["linha", "Em linha"]]) {
      const rd = el("input", { type: "radio", name: "modo-rel", value: v, id: "modo-" + v }); rd.checked = v === modo;
      rd.addEventListener("change", () => { modo = v; desenhar(); });
      seg.append(el("label", { class: "segmento", for: rd.id }, rd, el("span", { texto: r })));
    }
    if (rel.resumo && rel.resumo.aviso) corpo.append(blocoAviso(rel.resumo.aviso));
    corpo.append(legenda,
      el("div", { class: "linha-botoes" }, seg, el("label", { class: "caixa", for: cx.id }, cx, el("span", { texto: "Mostrar só páginas com diferenças" }))), area);
    function trechos(lista, filtro) {
      const p = el("p", { class: "trechos" });
      for (const tr of lista || []) {
        if (filtro && !filtro.includes(tr.tipo)) continue;
        p.append(el(tr.tipo === "removido" ? "del" : tr.tipo === "adicionado" ? "ins" : "span", { class: "trecho trecho-" + tr.tipo, texto: tr.texto }), " ");
      }
      return p;
    }
    function desenhar() {
      area.replaceChildren();
      const paginas = (rel.paginas || []).filter((p) => !soAlteradas || p.estado !== "igual");
      if (!paginas.length) { area.append(vazio("Nenhuma diferença de texto encontrada.", "check")); return; }
      for (const p of paginas) {
        const sec = el("section", { class: "pagina-relatorio estado-" + p.estado },
          el("h3", {}, `Página ${p.pagina} `, el("span", { class: "selo selo-cmp-" + p.estado, texto: ROTULO_PAGINA_CMP[p.estado] || p.estado }),
            p.detalhada === false ? el("span", { class: "selo", texto: "Sem detalhe por palavra" }) : null));
        if (modo === "lado") sec.append(el("div", { class: "lado-a-lado" },
          el("div", { class: "coluna-a" }, el("h4", { texto: "A" }), trechos(p.trechos, ["igual", "removido"])),
          el("div", { class: "coluna-b" }, el("h4", { texto: "B" }), trechos(p.trechos, ["igual", "adicionado"]))));
        else sec.append(trechos(p.trechos));
        area.append(sec);
      }
    }
    desenhar();
  }, { largo: true });
}

app.rotuloVerificacao = (e) => ROTULO_VERIF[e] || e;
app.abrirRelatorio = abrirRelatorio;
