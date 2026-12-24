// Ferramenta "Automatizar" (à moda do Automate do Stirling-PDF v2): automações salvas como cartões
// (passos em chips, pasta monitorada, execuções, ativa/inativa), editor de passos montado a partir do
// catálogo de operações e execução nos arquivos selecionados (1 arquivo = um trabalho; 2+ = lote).
// Parâmetros sigilosos salvos voltam do servidor como "••••": nunca são exibidos nem reenviados assim.

import { $, abrirMenu, api, app, avisar, botao, comAceiteDeRiscos, confirmarExplicito, el, esqueleto, estado, executarLote, executarOperacao, MAX_LOTE,
  nomeDocumento, nomeOperacao, operacao, plural, resumoLote, SITUACAO, revelarFase } from "./base.js";
import { icone, iconeOperacao } from "./icones.js";

const MAX_PASSOS = 10;
const OCULTOS_NO_PASSO = new Set(["destino", "confirmar_alteracao_assinado"]);
// Tipos de parâmetro que fazem sentido numa automação (os demais dependem de um arquivo específico).
const TIPOS_SUPORTADOS = new Set(["booleano", "opcao", "multiplas", "inteiro", "numero", "cor", "paginas", "texto", "texto_longo", "imagem"]);
const DESTINOS = [["nova_versao", "Nova versão"], ["novo_documento", "Novo arquivo"]];
const OCUPADO = ["enviando", "pendente", "executando", "lote"];

let dados = null;      // { automacoes, operacoes_permitidas } | { indisponivel } | { erro }
let carregando = null;
let vista = "lista";   // "lista" | "editor"
let editor = null;
let execucao = null;   // { automacao, fase, trabalho, lote, erro, confirmacao, nomes, emLote, sinal }

const ocupada = () => !!(execucao && OCUPADO.includes(execucao.fase));

/** GET /automacoes (memorizado); também atualiza o mapa de pastas monitoradas usado pela Biblioteca. */
export function carregarAutomacoes(forcar = false) {
  if (carregando && !forcar) return carregando;
  carregando = (async () => {
    try { dados = await api("GET", "/api/v1/automacoes"); dados.automacoes = dados.automacoes || []; }
    catch (e) { dados = e.indisponivel ? { indisponivel: true, automacoes: [] } : { erro: e.message, automacoes: [] }; }
    estado.pastasMonitoradas = new Map(dados.automacoes.filter((a) => a.pasta_monitorada).map((a) => [a.pasta_monitorada, a]));
    if (dados.erro) carregando = null; // tenta de novo na próxima vez
    return dados;
  })();
  return carregando;
}
app.carregarAutomacoes = carregarAutomacoes;

/** A operação pode ser um passo? (uma entrada e nenhum parâmetro obrigatório de tipo que dependa de um arquivo) */
function passoSuportado(op) {
  return op && op.entradas.minimo <= 1 &&
    !op.parametros.some((p) => p.obrigatorio && !OCULTOS_NO_PASSO.has(p.nome) && !TIPOS_SUPORTADOS.has(p.tipo));
}
function operacoesPermitidas() {
  const ids = new Set((dados && dados.operacoes_permitidas) || []);
  return estado.operacoes.filter((op) => ids.has(op.id) && passoSuportado(op));
}

function cabecalho(titulo, rotuloVoltar, aoVoltar, id) {
  return el("div", { class: "painel-cabecalho com-voltar" },
    botao(rotuloVoltar, { icone: "voltar", soIcone: true, classe: "fantasma", id, onclick: aoVoltar }),
    el("span", { class: "icone-ferramenta" }, icone("automacao", 18)),
    el("h2", { class: "painel-titulo", texto: titulo }));
}

app.painelAutomacao = (painel) => {
  painel.replaceChildren();
  if (vista === "editor" && editor) desenharEditor(painel);
  else { vista = "lista"; desenharLista(painel); }
};

const redesenharPainel = () => { if (estado.ferramenta === "automatizar") app.painelFerramentas($("#painel")); };

// ================================================================== lista de automações
function desenharLista(painel) {
  const corpo = el("div", { class: "painel-rolagem" });
  corpo.append(el("p", { class: "descricao-op", texto: "Monte uma sequência de ferramentas e aplique tudo de uma vez aos arquivos selecionados. Uma automação também pode monitorar uma pasta: cada PDF enviado a ela passa pela sequência." }));
  corpo.append(el("section", { class: "bloco-op", "aria-labelledby": "titulo-arquivos-auto" },
    el("div", { class: "secao-painel-linha" }, el("h3", { class: "secao-painel", id: "titulo-arquivos-auto", texto: "Arquivos" }),
      el("span", { class: "sutil", id: "conta-arquivos-auto" })),
    el("div", { id: "arquivos-auto" })));
  const lista = el("div", { class: "lista-automacoes", id: "lista-automacoes" });
  corpo.append(el("section", { class: "bloco-op", "aria-labelledby": "titulo-automacoes" },
    el("div", { class: "secao-painel-linha" }, el("h3", { class: "secao-painel", id: "titulo-automacoes", texto: "Automações salvas" }),
      botao("Nova automação", { icone: "mais", classe: "fantasma pequeno", id: "nova-automacao", onclick: () => abrirEditor(null) })),
    lista));
  corpo.append(el("div", { id: "confirmacao-auto" }), el("div", { id: "execucao-auto", class: "execucao", "aria-live": "polite" }));
  painel.append(cabecalho("Automatizar", "Voltar às ferramentas", () => app.fecharFerramenta(), "voltar-ferramentas"), corpo,
    el("div", { class: "painel-rodape" }, el("p", { class: "ajuda", id: "requisito-auto" })));
  app.atualizarSelecaoAutomacao();
  desenharExecucao();
}

app.atualizarSelecaoAutomacao = () => {
  const alvo = $("#arquivos-auto");
  if (!alvo) return;
  const n = estado.selecao.length;
  alvo.replaceChildren(n ? app.listaSelecao() : el("p", { class: "ajuda", texto: "Nenhum arquivo selecionado. Marque arquivos na bancada para executar uma automação neles." }));
  $("#conta-arquivos-auto").textContent = plural(n, "selecionado", "selecionados");
  $("#requisito-auto").textContent = n > MAX_LOTE ? `Em lote cabem até ${MAX_LOTE} arquivos.`
    : n >= 2 ? `${n} arquivos: cada um passa pela automação em um trabalho separado (lote).`
    : n === 1 ? "" : "Selecione arquivos na bancada e clique em Executar numa automação.";
  preencherAutomacoes($("#lista-automacoes"));
};

async function preencherAutomacoes(lista) {
  if (!lista) return;
  if (!dados) {
    lista.replaceChildren(esqueleto("linhas", 3));
    await carregarAutomacoes();
    if (!lista.isConnected) return;
  }
  lista.replaceChildren();
  const nova = $("#nova-automacao");
  if (nova) nova.disabled = !!(dados.indisponivel || dados.erro);
  if (dados.indisponivel) { lista.append(el("p", { class: "ajuda", texto: "Automações ainda não estão disponíveis neste servidor." })); return; }
  if (dados.erro) {
    lista.append(el("p", { class: "erro", texto: dados.erro }),
      botao("Tentar de novo", { icone: "atualizar", classe: "secundario pequeno", onclick: async () => { await carregarAutomacoes(true); preencherAutomacoes(lista); } }));
    return;
  }
  if (!dados.automacoes.length) {
    lista.append(el("div", { class: "vazio-automacoes" }, icone("automacao", 22),
      el("p", { texto: "Nenhuma automação salva." }),
      el("p", { class: "ajuda", texto: "Ex.: “Preparar para protocolo” = remover páginas em branco → OCR → comprimir → converter para PDF/A." })));
    return;
  }
  for (const a of dados.automacoes) lista.append(cartaoAutomacao(a));
}

function cartaoAutomacao(a) {
  const n = estado.selecao.length;
  const tituloId = "automacao-" + a.id;
  const ativa = el("input", { type: "checkbox", role: "switch", id: "ativa-" + a.id });
  ativa.checked = a.ativa !== false;
  ativa.addEventListener("change", async () => {
    const valor = ativa.checked;
    ativa.disabled = true;
    try {
      const r = await api("PATCH", `/api/v1/automacoes/${a.id}`, { ativa: valor });
      Object.assign(a, r && r.id ? r : { ativa: valor });
      avisar(`Automação “${a.nome}” ${valor ? "ativada" : "desativada"}.`, "ok");
      await carregarAutomacoes(true);
    } catch (e) { ativa.checked = !valor; avisar(e.message, "erro"); }
    ativa.disabled = false;
    preencherAutomacoes($("#lista-automacoes"));
    const de_novo = document.getElementById("ativa-" + a.id); if (de_novo) de_novo.focus();
  });
  const chips = el("ol", { class: "chips-passos", "aria-label": "Passos" });
  (a.passos || []).forEach((ps, i) => {
    const nome = ps.nome || nomeOperacao(ps.operacao);
    chips.append(el("li", { class: "chip-passo", title: nome }, el("span", { class: "chip-num", texto: String(i + 1) }),
      icone(iconeOperacao(ps.operacao), 13), el("span", { class: "chip-nome", texto: nome })));
  });
  const meta = el("div", { class: "meta-automacao" },
    a.pasta_monitorada ? el("span", { class: "selo selo-pasta", title: "Pasta monitorada: cada PDF enviado a ela passa por esta automação." },
      icone("pasta", 12), el("span", { texto: a.pasta_monitorada })) : null,
    a.processar_assinados ? el("span", { class: "selo", title: "Processa também os PDFs com assinatura digital. O resultado sai em arquivo novo, sem assinatura válida." },
      icone("assinatura", 12), el("span", { texto: "inclui assinados" })) : null,
    el("span", { class: "sutil", texto: plural(a.execucoes || 0, "execução", "execuções") }),
    el("span", { class: "sutil", texto: a.destino === "novo_documento" ? "gera arquivo novo" : "gera nova versão" }));
  const mais = botao(`Ações da automação “${a.nome}”`, { icone: "mais-opcoes", soIcone: true, classe: "fantasma mini", "aria-haspopup": "menu", "aria-expanded": "false",
    onclick: (ev) => abrirMenu(ev.currentTarget, [
      { rotulo: "Editar…", icone: "editar", acao: () => abrirEditor(a) },
      { rotulo: "Duplicar…", icone: "copiar", acao: () => abrirEditor(a, { copia: true }) },
      "-",
      { rotulo: "Excluir…", icone: "lixeira", perigo: true, acao: () => excluir(a) },
    ], { rotulo: `Ações de “${a.nome}”` }) });
  const motivo = a.ativa === false ? "Ative a automação para executá-la." : !n ? "Selecione arquivos na bancada." : n > MAX_LOTE ? `Em lote cabem até ${MAX_LOTE} arquivos.` : null;
  const executar = botao(n >= 2 ? `Executar em ${n} arquivos (lote)` : "Executar", { icone: "automacao", classe: "primario pequeno",
    desativado: !!motivo || ocupada(), titulo: motivo || `Executar “${a.nome}” nos arquivos selecionados`, onclick: () => executarAutomacao(a) });
  return el("article", { class: "cartao-automacao" + (a.ativa === false ? " inativa" : ""), "aria-labelledby": tituloId },
    el("div", { class: "cartao-automacao-topo" },
      el("strong", { class: "nome-automacao", id: tituloId, texto: a.nome, title: a.nome }),
      el("label", { class: "interruptor interruptor-mini", for: ativa.id, title: "Ativa: executa manualmente e na pasta monitorada" },
        ativa, el("span", { class: "interruptor-trilho", "aria-hidden": "true" }), el("span", { class: "rotulo-mini", texto: "Ativa" })),
      mais),
    chips, meta, executar);
}

async function excluir(a) {
  const ok = await confirmarExplicito({ titulo: "Excluir automação",
    mensagem: `A automação “${a.nome}” será excluída.${a.pasta_monitorada ? ` A pasta ${a.pasta_monitorada} deixa de ser monitorada.` : ""} Os arquivos já processados não mudam.`,
    caixa: "Confirmo a exclusão desta automação.", acao: "Excluir", perigo: true });
  if (!ok) return;
  try {
    await api("DELETE", `/api/v1/automacoes/${a.id}`);
    avisar(`Automação “${a.nome}” excluída.`, "ok");
    if (execucao && execucao.automacao.id === a.id && !ocupada()) execucao = null;
  } catch (e) { avisar(e.message, "erro"); }
  await carregarAutomacoes(true);
  redesenharPainel();
}

// ================================================================== execução
async function executarAutomacao(a, confirmado = false) {
  if (ocupada()) return;
  const sel = [...estado.selecao];
  const n = sel.length;
  if (!n || n > MAX_LOTE) return;
  const parametros = { automacao: a.id };
  if (confirmado) parametros.confirmar_alteracao_assinado = true;
  const entradas = sel.map((s) => s.versao_id);
  const nomes = new Map(sel.map((s) => [s.versao_id, (app.arquivo(s.documento_id) || {}).nome || nomeDocumento(s.documento_id)]));
  execucao = { automacao: a, fase: "enviando", trabalho: null, lote: null, erro: null, confirmacao: null, nomes, emLote: n >= 2, sinal: { parar: false } };
  const minha = execucao;
  const atual = () => { if (execucao === minha) desenharExecucao(); };
  atual();
  preencherAutomacoes($("#lista-automacoes"));
  try {
    if (minha.emLote) {
      minha.lote = await executarLote("executar_automacao", parametros, entradas, { sinal: minha.sinal,
        aoMudar: (l) => { minha.lote = l; minha.fase = resumoLote(l).fim ? "lote_fim" : "lote"; atual(); } });
      minha.fase = "lote_fim";
    } else {
      const t = await executarOperacao("executar_automacao", parametros, entradas, { sinal: minha.sinal,
        aoMudar: (t) => { minha.trabalho = t; minha.fase = t.estado; atual(); } });
      minha.trabalho = t; minha.fase = t.estado;
      if (t.estado === "falhou") minha.erro = (t.erro && t.erro.mensagem) || "A automação falhou.";
    }
    await app.carregarArquivos(app.documentosGerados(minha.trabalho, ...((minha.lote && minha.lote.trabalhos) || [])));
    app.desenharVista($("#conteudo"));
    app.desenharBarra($("#barra-bancada"));
    if (estado.ferramenta !== "automatizar") avisar(`Automação “${a.nome}” terminou.`, minha.fase === "falhou" ? "erro" : "ok");
    await carregarAutomacoes(true); // contagem de execuções
  } catch (e) {
    if (e.codigo === "assinatura_requer_confirmacao") { minha.fase = "confirmar"; minha.confirmacao = e.message; }
    else { minha.fase = "erro"; minha.erro = e.indisponivel ? "Executar automações ainda não está disponível neste servidor." : e.message; }
  }
  if (execucao === minha) { desenharExecucao(); preencherAutomacoes($("#lista-automacoes")); }
}

function desenharExecucao() {
  pintarExecucao();
  revelarFase(execucao, $("#confirmacao-auto"), $("#execucao-auto"));
}

function pintarExecucao() {
  const alvo = $("#execucao-auto"), conf = $("#confirmacao-auto");
  if (!alvo || !conf) return;
  alvo.replaceChildren(); conf.replaceChildren();
  if (!execucao) return;
  const a = execucao.automacao;
  const opExec = { ...(operacao("executar_automacao") || { parametros: [], entradas: { minimo: 1, maximo: 1 } }), nome: `Automação “${a.nome}”` };
  switch (execucao.fase) {
    case "confirmar": {
      const cx = el("input", { type: "checkbox", id: "confirma-assinado-auto" });
      const seguir = botao("Executar mesmo assim", { classe: "perigo", desativado: true, onclick: () => executarAutomacao(a, true) });
      cx.addEventListener("change", () => { seguir.disabled = !cx.checked; });
      conf.append(el("div", { class: "alerta alerta-aviso", role: "alert" },
        el("div", { class: "alerta-titulo" }, icone("assinatura", 16), el("strong", { texto: "Arquivo com assinatura digital" })),
        el("p", { texto: execucao.confirmacao }),
        el("label", { class: "caixa-confirmacao", for: cx.id }, cx,
          el("span", { texto: "Estou ciente de que o resultado não manterá a assinatura digital válida (o original continua preservado)." })),
        el("div", { class: "linha-botoes" }, botao("Cancelar", { classe: "secundario pequeno", onclick: () => { execucao = null; desenharExecucao(); preencherAutomacoes($("#lista-automacoes")); } }), seguir)));
      return;
    }
    case "enviando": case "pendente": case "executando": {
      const t = execucao.trabalho;
      const texto = execucao.fase === "enviando" ? "Enviando pedido…" : `${SITUACAO[execucao.fase]}: ${a.nome}…`;
      alvo.append(el("div", { class: "progresso" },
        el("div", { class: "progresso-linha" }, el("span", { class: "girando", "aria-hidden": "true" }), el("span", { texto })),
        el("div", { class: "barra-progresso indeterminada", role: "progressbar", "aria-label": texto }, el("span")),
        t ? botao("Cancelar trabalho", { icone: "fechar", classe: "fantasma pequeno", onclick: async () => {
          try { await api("POST", `/api/v1/trabalhos/${t.id}/cancelar`); execucao.sinal.parar = true; execucao.fase = "cancelado"; desenharExecucao(); preencherAutomacoes($("#lista-automacoes")); }
          catch (e) { avisar(e.message, "erro"); }
        } }) : null));
      return;
    }
    case "lote": alvo.append(app.progressoLote(execucao.lote, { aoCancelar: () => app.cancelarLote(execucao) })); return;
    case "lote_fim": alvo.append(app.resultadoLote(opExec, execucao.lote, execucao.nomes)); return;
    case "erro": case "falhou":
      alvo.append(el("div", { class: "alerta alerta-erro", role: "alert" }, el("div", { class: "alerta-titulo" }, icone("alerta", 16), el("strong", { texto: "Não foi possível concluir" })),
        el("p", { texto: execucao.erro || "A automação falhou." })));
      return;
    case "cancelado": alvo.append(el("div", { class: "alerta" }, el("p", { texto: "Trabalho cancelado." }))); return;
    case "concluido": alvo.append(app.resultadoTrabalho(opExec, execucao.trabalho)); return;
    default:
  }
}

// ================================================================== editor
function abrirEditor(a, { copia = false } = {}) {
  if (!dados || dados.indisponivel || dados.erro) return;
  editor = {
    id: a && !copia ? a.id : null,
    original: a && !copia ? a : null,
    nome: a ? (copia ? `Cópia de ${a.nome}` : a.nome) : "",
    passos: a ? (a.passos || []).map((ps) => ({ operacao: ps.operacao, salvos: ps.parametros || {} })) : [],
    // Uma pasta só pode ter uma automação: a cópia não herda a pasta monitorada.
    pasta: a && !copia ? a.pasta_monitorada || null : null,
    destino: (a && a.destino) || "nova_versao",
    assinados: !!(a && !copia && a.processar_assinados),
    // Automação nova ou cópia: os passos são enviados (e os valores sigilosos precisam ser digitados de novo).
    alterouPassos: !a || copia,
  };
  vista = "editor";
  redesenharPainel();
  const nome = $("#auto-nome");
  if (nome) { nome.focus(); if (copia) nome.select(); }
}

function fecharEditor() {
  vista = "lista"; editor = null;
  redesenharPainel();
  const b = $("#nova-automacao"); if (b) b.focus();
}

function desenharEditor(painel) {
  const ed = editor;
  const corpo = el("div", { class: "painel-rolagem" });
  const form = el("form", { id: "form-automacao", class: "formulario", novalidate: true });

  // ---- nome
  const nome = el("input", { type: "text", id: "auto-nome", maxlength: "100", required: true, autocomplete: "off", value: ed.nome,
    placeholder: "ex.: Preparar para protocolo", "aria-describedby": "auto-nome-erro" });
  const erroNome = el("span", { class: "erro erro-campo", id: "auto-nome-erro", role: "alert" });
  nome.addEventListener("input", () => { ed.nome = nome.value; });
  form.append(el("label", { class: "campo", for: nome.id }, el("span", { class: "rotulo" }, "Nome", el("span", { class: "obrigatorio", texto: " *", title: "Obrigatório" })), nome, erroNome));

  // ---- passos
  const ol = el("ol", { class: "lista-passos-editor", id: "passos-editor" });
  const contaPassos = el("span", { class: "sutil" });
  const semPassos = el("p", { class: "ajuda", texto: "Nenhum passo ainda. Escolha uma ferramenta abaixo e clique em “Adicionar passo”." });
  const dica = el("p", { class: "ajuda" });
  const seletor = el("select", { id: "auto-novo-passo", "aria-label": "Ferramenta do novo passo" });
  const grupos = new Map();
  for (const op of operacoesPermitidas()) {
    if (!grupos.has(op.grupo)) grupos.set(op.grupo, el("optgroup", { label: op.grupo }));
    grupos.get(op.grupo).append(el("option", { value: op.id, texto: op.nome }));
  }
  seletor.append(...grupos.values());
  const adicionar = botao("Adicionar passo", { icone: "mais", classe: "secundario pequeno", onclick: () => {
    if (!seletor.value || ed.passos.length >= MAX_PASSOS) return;
    const ps = { operacao: seletor.value, salvos: null };
    ed.passos.push(ps);
    ed.alterouPassos = true;
    ol.append(criarPasso(ps));
    renumerar();
    ps.li.scrollIntoView({ block: "nearest" });
    const primeiro = ps.li.querySelector(".passo-corpo input, .passo-corpo select, .passo-corpo textarea");
    (primeiro || ps.remover).focus();
  } });
  if (!grupos.size) { seletor.disabled = true; adicionar.disabled = true; }

  function renumerar() {
    ed.passos.forEach((ps, i) => {
      ps.num.textContent = String(i + 1);
      ps.subir.disabled = i === 0;
      ps.descer.disabled = i === ed.passos.length - 1;
    });
    contaPassos.textContent = `${ed.passos.length} de ${MAX_PASSOS}`;
    semPassos.hidden = ed.passos.length > 0;
    const cheio = ed.passos.length >= MAX_PASSOS;
    adicionar.disabled = cheio || !grupos.size;
    const iDiv = ed.passos.findIndex(geraVarios);
    const nomeDiv = iDiv >= 0 ? nomeOperacao(ed.passos[iDiv].operacao) : "";
    dica.textContent = cheio ? `Máximo de ${MAX_PASSOS} passos.`
      : iDiv >= 0 && iDiv !== ed.passos.length - 1 ? `Atenção: “${nomeDiv}” gera vários arquivos e precisa ser o último passo.`
      : iDiv >= 0 ? `“${nomeDiv}” é o último passo: nenhum passo pode vir depois dele.` : "";
    dica.className = iDiv >= 0 && iDiv !== ed.passos.length - 1 ? "erro" : "ajuda";
  }
  function mover(ps, d) {
    const i = ed.passos.indexOf(ps), j = i + d;
    if (j < 0 || j >= ed.passos.length) return;
    [ed.passos[i], ed.passos[j]] = [ed.passos[j], ed.passos[i]];
    ed.alterouPassos = true;
    for (const x of ed.passos) ol.append(x.li);
    renumerar();
    (d < 0 ? (ps.subir.disabled ? ps.descer : ps.subir) : (ps.descer.disabled ? ps.subir : ps.descer)).focus();
  }
  function remover(ps) {
    const i = ed.passos.indexOf(ps);
    ed.passos.splice(i, 1);
    ed.alterouPassos = true;
    ps.li.remove();
    renumerar();
    const prox = ed.passos[Math.min(i, ed.passos.length - 1)];
    (prox ? prox.remover : seletor).focus();
  }
  function criarPasso(ps) {
    const op = operacao(ps.operacao);
    const nomeOp = op ? op.nome : ps.operacao;
    ps.leitores = [];
    ps.num = el("span", { class: "passo-num" });
    ps.subir = botao(`Mover “${nomeOp}” para cima`, { icone: "cima", soIcone: true, classe: "fantasma mini", onclick: () => mover(ps, -1) });
    ps.descer = botao(`Mover “${nomeOp}” para baixo`, { icone: "baixo", soIcone: true, classe: "fantasma mini", onclick: () => mover(ps, 1) });
    ps.remover = botao(`Remover o passo “${nomeOp}”`, { icone: "lixeira", soIcone: true, classe: "fantasma mini", onclick: () => remover(ps) });
    const corpoPasso = el("div", { class: "passo-corpo" });
    if (!op) corpoPasso.append(el("p", { class: "erro", texto: "Ferramenta indisponível neste servidor. Remova este passo." }));
    else {
      const params = op.parametros.filter((p) => !OCULTOS_NO_PASSO.has(p.nome) && TIPOS_SUPORTADOS.has(p.tipo));
      if (!params.length) corpoPasso.append(el("p", { class: "ajuda", texto: "Sem opções." }));
      for (const p of params) {
        const salvo = ps.salvos ? ps.salvos[p.nome] : undefined;
        const p2 = { ...p };
        if (!p.sigiloso && salvo !== undefined && salvo !== null) p2.padrao = salvo;
        corpoPasso.append(app.campoParametro(p2, op, ps.leitores));
        const l = ps.leitores[ps.leitores.length - 1];
        if (p.sigiloso && salvo != null && salvo !== "") {
          // Valor salvo no servidor (vem mascarado): não é exibido; precisa ser digitado de novo se os passos mudarem.
          l.definido = true;
          if (l.foco) l.foco.placeholder = "(definido)";
          l.campo.insertBefore(el("span", { class: "ajuda", texto: "Valor salvo e oculto. Se você mudar os passos, digite-o de novo." }), l.campo.querySelector(".erro-campo"));
        }
      }
    }
    ps.li = el("li", { class: "passo-editor" },
      el("div", { class: "passo-topo" }, el("span", { class: "sr-only", texto: "Passo " }), ps.num,
        el("span", { class: "icone-passo" }, icone(iconeOperacao(ps.operacao), 15)),
        el("strong", { class: "passo-nome", texto: nomeOp, title: nomeOp }),
        el("span", { class: "passo-acoes" }, ps.subir, ps.descer, ps.remover)),
      corpoPasso);
    return ps.li;
  }
  for (const ps of ed.passos) ol.append(criarPasso(ps));
  ol.addEventListener("input", () => { ed.alterouPassos = true; });
  ol.addEventListener("change", () => { ed.alterouPassos = true; renumerar(); }); // uma opção pode fazer o passo gerar vários arquivos
  form.append(el("section", { class: "bloco-op", "aria-labelledby": "titulo-passos" },
    el("div", { class: "secao-painel-linha" }, el("h3", { class: "secao-painel", id: "titulo-passos", texto: "Passos" }), contaPassos),
    semPassos, ol,
    el("div", { class: "linha-adicionar-passo" }, seletor, adicionar), dica,
    ed.id && ed.passos.some((ps) => Object.values(ps.salvos || {}).includes("••••"))
      ? el("p", { class: "ajuda", texto: "Para alterar só o nome, a pasta ou o destino, não é preciso redigitar valores sigilosos." }) : null));

  // ---- pasta monitorada
  const monitorar = el("input", { type: "checkbox", role: "switch", id: "auto-monitorar" });
  monitorar.checked = !!ed.pasta;
  const pastas = new Set((app.listarPastas ? app.listarPastas() : []).filter((c) => c !== "/"));
  if (ed.pasta) pastas.add(ed.pasta);
  const selPasta = el("select", { id: "auto-pasta", disabled: !pastas.size },
    el("option", { value: "", texto: pastas.size ? "Escolha uma pasta…" : "Você ainda não tem pastas" }));
  for (const c of [...pastas].sort((x, y) => x.localeCompare(y, "pt-BR"))) {
    const outra = estado.pastasMonitoradas && estado.pastasMonitoradas.get(c);
    const deOutra = outra && outra.id !== ed.id;
    selPasta.append(el("option", { value: c, texto: c + (deOutra ? ` (já usada por “${outra.nome}”)` : ""), disabled: deOutra }));
  }
  if (ed.pasta) selPasta.value = ed.pasta;
  const novaPasta = el("input", { type: "text", id: "auto-pasta-nova", autocomplete: "off", spellcheck: "false", placeholder: "ex.: /Entrada/Protocolo" });
  const erroPasta = el("span", { class: "erro erro-campo", id: "auto-pasta-erro", role: "alert" });
  const assinados = el("input", { type: "checkbox", role: "switch", id: "auto-assinados", "aria-describedby": "auto-assinados-ajuda" });
  assinados.checked = ed.assinados;
  const blocoPasta = el("div", { class: "bloco-pasta-monitorada" },
    el("label", { class: "campo", for: selPasta.id }, el("span", { class: "rotulo", texto: "Pasta" }), selPasta),
    el("label", { class: "campo", for: novaPasta.id }, el("span", { class: "rotulo", texto: pastas.size ? "Ou crie uma pasta nova" : "Crie uma pasta" }), novaPasta),
    erroPasta,
    el("p", { class: "ajuda", texto: "São as pastas de Meus arquivos, aqui no AutosPDF, e não as do Nextcloud ou das nuvens. Uma pasta nova é criada ao salvar." }),
    el("p", { class: "ajuda", texto: "Cada PDF enviado a essa pasta passa por esta automação. Uma pasta só pode ter uma automação." }),
    el("div", { class: "campo campo-interruptor" }, el("label", { class: "interruptor", for: assinados.id }, assinados,
      el("span", { class: "interruptor-trilho", "aria-hidden": "true" }), el("span", { class: "rotulo", texto: "Processar também PDFs com assinatura digital" }))),
    el("p", { class: "ajuda", id: "auto-assinados-ajuda", texto: "Desligado, o PDF assinado entra na pasta sem mudanças, e você pode executar a automação nele à mão. "
      + "Ligado, o resultado sai em um arquivo novo, sem assinatura válida, e o original não muda. Você lê e aceita os riscos ao salvar." }));
  blocoPasta.hidden = !monitorar.checked;
  monitorar.addEventListener("change", () => { blocoPasta.hidden = !monitorar.checked; erroPasta.textContent = ""; if (monitorar.checked) (selPasta.disabled ? novaPasta : selPasta).focus(); });
  const lerPasta = () => {
    if (!monitorar.checked) return null;
    const t = novaPasta.value.trim();
    const caminho = t ? app.normalizarPasta(t) : selPasta.value;
    if (!caminho) throw new Error("Escolha a pasta a monitorar.");
    if (caminho === "/") throw new Error("A raiz de Meus arquivos não pode ser monitorada: escolha ou crie uma pasta.");
    return caminho;
  };
  form.append(el("section", { class: "bloco-op", "aria-labelledby": "titulo-monitorar" },
    el("h3", { class: "secao-painel", id: "titulo-monitorar", texto: "Pasta monitorada" }),
    el("div", { class: "campo campo-interruptor" }, el("label", { class: "interruptor", for: monitorar.id }, monitorar,
      el("span", { class: "interruptor-trilho", "aria-hidden": "true" }), el("span", { class: "rotulo", texto: "Monitorar pasta" }))),
    blocoPasta));

  // ---- destino do resultado
  const destinos = el("div", { class: "segmentado", role: "radiogroup", "aria-labelledby": "titulo-destino-auto" });
  for (const [valor, rotulo] of DESTINOS) {
    const r = el("input", { type: "radio", name: "auto-destino", value: valor, id: "auto-destino-" + valor });
    r.checked = ed.destino === valor;
    r.addEventListener("change", () => { ed.destino = valor; });
    destinos.append(el("label", { class: "segmento", for: r.id }, r, el("span", { texto: rotulo })));
  }
  form.append(el("section", { class: "bloco-op" },
    el("h3", { class: "secao-painel", id: "titulo-destino-auto", texto: "Resultado" }), destinos,
    el("p", { class: "ajuda", texto: "Nova versão: o resultado vira a versão atual do mesmo arquivo (as anteriores continuam no histórico). Novo arquivo: o original fica como está e o resultado é salvo à parte." })));

  const erroGeral = el("p", { class: "erro", role: "alert", id: "erro-automacao" });
  form.append(erroGeral);
  const mostrarErro = (texto) => { erroGeral.textContent = texto; erroGeral.scrollIntoView({ block: "nearest" }); };   // o formulário rola, e o aviso fica no fim
  const salvar = botao(ed.id ? "Salvar alterações" : "Salvar automação", { icone: "check", classe: "primario", tipo: "submit", form: "form-automacao" });

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    erroGeral.textContent = ""; erroNome.textContent = ""; erroPasta.textContent = "";
    nome.removeAttribute("aria-invalid");
    const n = nome.value.trim();
    if (!n) { erroNome.textContent = "Dê um nome à automação."; nome.setAttribute("aria-invalid", "true"); nome.focus(); return; }
    const corpoPedido = { nome: n, destino: ed.destino };
    let pasta;
    try { pasta = lerPasta(); } catch (e) { erroPasta.textContent = e.message; (novaPasta.value || selPasta.disabled ? novaPasta : selPasta).focus(); return; }
    if (!ed.id) { if (pasta) corpoPedido.pasta_monitorada = pasta; }
    else if (pasta !== (ed.original.pasta_monitorada || null)) corpoPedido.pasta_monitorada = pasta; // null = deixa de monitorar
    if (!ed.id || ed.alterouPassos) {
      if (!ed.passos.length) { mostrarErro("Acrescente ao menos um passo."); return; }
      if (ed.passos.length > MAX_PASSOS) { mostrarErro(`Use no máximo ${MAX_PASSOS} passos.`); return; }
      const iDiv = ed.passos.findIndex(geraVarios);
      if (iDiv >= 0 && iDiv !== ed.passos.length - 1) { erroGeral.textContent = `“${nomeOperacao(ed.passos[iDiv].operacao)}” só pode ser o último passo.`; ed.passos[iDiv].descer.focus(); return; }
      try { corpoPedido.passos = ed.passos.map((ps, i) => ({ operacao: ps.operacao, parametros: lerPasso(ps, i) })); }
      catch (e) { mostrarErro(e.message); return; }
    }
    corpoPedido.processar_assinados = !!pasta && assinados.checked;
    salvar.disabled = true;
    try {
      // Processar PDF assinado: o servidor recusa o primeiro pedido com o texto dos riscos e só salva com o aceite da pessoa (ADR 90).
      const pedir = (aceite) => api(ed.id ? "PATCH" : "POST", "/api/v1/automacoes" + (ed.id ? `/${ed.id}` : ""), aceite ? { ...corpoPedido, aceite_riscos: aceite } : corpoPedido);
      if (!await comAceiteDeRiscos(n, pedir, `Leia antes de ligar esta opção em “${n}”:`)) {
        mostrarErro("Nada foi salvo. Para salvar sem aceitar os riscos, desligue “Processar também PDFs com assinatura digital”.");
        salvar.disabled = false;
        return;
      }
      avisar(`Automação “${n}” salva.`, "ok");
      await Promise.all([carregarAutomacoes(true), app.carregarArquivos()]); // a pasta digitada acabou de ser criada
      fecharEditor();
      return;
    } catch (e) {
      if (e.codigo === "pasta_ja_monitorada") { erroPasta.textContent = e.message; selPasta.focus(); }
      else mostrarErro(e.indisponivel ? "Automações ainda não estão disponíveis neste servidor." : e.message);
    }
    salvar.disabled = false;
  });

  corpo.append(form);
  painel.append(cabecalho(ed.id ? "Editar automação" : "Nova automação", "Voltar à lista de automações", fecharEditor, "voltar-automacoes"), corpo,
    el("div", { class: "painel-rodape" }, el("div", { class: "linha-botoes linha-botoes-fim" },
      botao("Cancelar", { classe: "secundario", onclick: fecharEditor }), salvar)));
  renumerar();
}

/** Lê os parâmetros de um passo. Sigilosos: só o que foi digitado agora (o servidor guarda e mascara). */
/** O passo devolve vários arquivos? `gera_varios` do catálogo é "sempre" ou o nome da opção que decide. */
function geraVarios(ps) {
  const regra = (operacao(ps.operacao) || {}).gera_varios;
  if (!regra || regra === "sempre") return !!regra;
  const l = (ps.leitores || []).find((x) => x.nome === regra);
  return !!(l && l.ler());
}

function lerPasso(ps, i) {
  const op = operacao(ps.operacao);
  const rotuloPasso = `Passo ${i + 1}${op ? ` (${op.nome})` : ""}`;
  if (!op) throw new Error(`${rotuloPasso}: ferramenta indisponível neste servidor.`);
  const params = {};
  for (const l of ps.leitores) l.erro("");
  for (const l of ps.leitores) {
    if (l.sigiloso) {
      const v = l.foco && "value" in l.foco ? l.foco.value : "";
      if (!v) {
        const msg = l.definido ? `digite de novo “${l.rotulo}” (valores sigilosos salvos não são exibidos)` : l.obrigatorio ? `informe “${l.rotulo}”` : null;
        if (msg) { l.erro(msg.charAt(0).toUpperCase() + msg.slice(1) + "."); if (l.foco) l.foco.focus(); throw new Error(`${rotuloPasso}: ${msg}.`); }
        continue;
      }
      params[l.nome] = v;
      continue;
    }
    let v;
    try { v = l.ler(); }
    catch (e) { l.erro(e.message); if (l.foco) l.foco.focus(); throw new Error(`${rotuloPasso}: ${e.message}`); }
    if (v !== undefined) params[l.nome] = v;
  }
  return params;
}
