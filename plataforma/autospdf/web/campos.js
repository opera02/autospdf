// Campos de ferramentas que dependem do conteúdo do PDF escolhido: formulários (preencher, criar e editar campos)
// e anexos (adicionar, escolher). Cada função devolve { campo, ler, sincronizar }, usada por ferramentas.js.
// Nomes, rótulos e valores vêm do documento: entram na tela só como texto.

import { $, api, app, avisar, baixarComo, botao, confirmarExplicito, el, estado, plural, reativar, recusaDasAreas, tamanho } from "./base.js";
import { icone } from "./icones.js";
import { avisosDoDocumento, comAvisoDeOrdemEscondida } from "./verificacao.js";

const ajuda = (texto) => el("p", { class: "ajuda", texto });
const TIPO_CAMPO = { texto: "Texto", caixa: "Caixa de marcar", lista: "Lista suspensa", opcoes: "Opção única", lista_multipla: "Lista múltipla",
  assinatura: "Assinatura", botao: "Botão", outro: "Outro" };
const COM_OPCOES = ["lista", "opcoes", "lista_multipla"];

/** Lê `recurso` da versão selecionada e redesenha `area` quando a seleção muda. `desenhar(dados, selecao)` recebe null sem arquivo. */
function ligadoAoArquivo(area, recurso, desenhar) {
  let versao, pedido = 0;
  return async (forcar = false) => {
    const s = estado.selecao.length === 1 ? estado.selecao[0] : null;
    const nova = s ? s.versao_id : null;
    if (!forcar && versao === nova) return;
    versao = nova;
    const meu = ++pedido;
    area.style.minHeight = `${area.offsetHeight}px`; // sem salto: o resultado logo abaixo continua à vista durante a releitura
    desenhar(null, null);
    if (!s) { area.replaceChildren(ajuda("Selecione um arquivo para ver o que ele contém.")); return; }
    area.replaceChildren(ajuda("Lendo o arquivo…"));
    try {
      const r = await api("GET", `/api/v1/versoes/${s.versao_id}/${recurso}`);
      if (meu !== pedido) return;
      area.replaceChildren();
      desenhar(r, s);
    } catch (e) {
      if (meu === pedido) area.replaceChildren(el("p", { class: "erro", texto: e.message }));
    } finally {
      if (meu === pedido) area.style.minHeight = "";
    }
  };
}

const moldura = (p, id, classe = "") => {
  const area = el("div", { class: ("editor-campos " + classe).trim(), id, role: "group", "aria-labelledby": `${id}-rotulo` });
  return { area, campo: el("div", { class: "campo" }, el("span", { class: "rotulo", id: `${id}-rotulo`, texto: p.rotulo }), area,
    p.ajuda ? el("span", { class: "ajuda", texto: p.ajuda }) : null) };
};

// ------------------------------------------------------------------ marcas dos campos no visualizador
let marcas = null; // { versao, doc, campos, ativo, aoClicar }

function definirMarcas(dados, s, aoClicar) {
  marcas = dados && s ? { versao: s.versao_id, doc: s.documento_id, campos: dados.campos, ativo: null, aoClicar } : null;
  if (app.desenharSobreposicoes) app.desenharSobreposicoes();
}

/** Campos existentes a destacar na página `n` da versão aberta no visualizador (só com uma ferramenta de campos aberta). */
app.marcasDeCampos = (versao, n) => {
  if (!marcas || marcas.versao !== versao || !app.ferramentaDeCampos()) return [];
  return marcas.campos.flatMap((c) => c.posicoes.filter((p) => p.pagina === n).map((p) => {
    const m = el(marcas.aoClicar ? "button" : "div", { class: "area-campo" + (marcas.ativo === c.nome ? " ativo" : ""), title: c.rotulo,
      type: marcas.aoClicar ? "button" : null, "aria-label": marcas.aoClicar ? `Ir para o campo “${c.rotulo}” no painel` : null,
      onclick: marcas.aoClicar ? () => marcas.aoClicar(c.nome) : null });
    posicionar(m, p);
    return m;
  }));
};

function posicionar(e, p) {
  e.style.left = `${p.x * 100}%`; e.style.top = `${p.y * 100}%`; e.style.width = `${p.largura * 100}%`; e.style.height = `${p.altura * 100}%`;
}

/** O campo em edição no painel fica destacado na página (se o arquivo estiver aberto no visualizador). */
function acompanhar(c) {
  if (!marcas || marcas.ativo === c.nome) return;
  marcas.ativo = c.nome;
  const n = app.paginaVisualizada ? app.paginaVisualizada(marcas.doc) : null;
  if (n && c.posicoes.length && !c.posicoes.some((p) => p.pagina === n)) app.irParaPagina({ id: marcas.doc }, { id: marcas.versao }, c.posicoes[0].pagina);
  if (app.desenharSobreposicoes) app.desenharSobreposicoes();
}

function avisosDoFormulario(dados) {
  const avisos = [];
  if (dados.xfa) avisos.push(el("div", { class: "alerta alerta-aviso" }, el("p", { texto: "Este PDF também tem um formulário XFA, que só alguns leitores mostram. Ao salvar, vale o formulário comum e a camada XFA é retirada." })));
  return avisos;
}

const irPara = (itens, nome) => {
  const i = itens.find((x) => x.c.nome === nome);
  if (!i) return;
  app.mostrarArea("painel"); // no celular, painel e documento não aparecem juntos
  if (i.caixa.tagName === "DETAILS") i.caixa.open = true;
  const alvo = i.caixa.querySelector("input:not(:disabled), select:not(:disabled), textarea:not(:disabled)");
  i.caixa.scrollIntoView({ block: "nearest" });
  if (alvo) alvo.focus();
};

// ------------------------------------------------------------------ preencher
function entradaDeValor(c, id) {
  const opcao = (valor, rotulo) => el("option", { value: valor, texto: rotulo });
  if (c.tipo === "caixa") {
    const cx = el("input", { type: "checkbox", id, disabled: c.somente_leitura });
    cx.checked = !!c.valor;
    return { no: cx, ler: () => cx.checked };
  }
  if (c.tipo === "lista" || c.tipo === "opcoes") {
    const s = el("select", { id, disabled: c.somente_leitura }, opcao("", "(nenhum)"));
    for (const o of c.opcoes) s.append(opcao(o.valor, o.rotulo));
    if (c.valor && !c.opcoes.some((o) => o.valor === c.valor)) s.append(opcao(c.valor, c.valor));
    s.value = c.valor || "";
    return { no: s, ler: () => s.value };
  }
  if (c.tipo === "lista_multipla") {
    const g = el("div", { class: "opcoes-campo", id });
    for (const o of c.opcoes) {
      const cx = el("input", { type: "checkbox", value: o.valor, disabled: c.somente_leitura });
      cx.checked = (c.valor || []).includes(o.valor);
      g.append(el("label", { class: "caixa" }, cx, el("span", { texto: o.rotulo })));
    }
    return { no: g, ler: () => [...g.querySelectorAll("input:checked")].map((x) => x.value) };
  }
  const t = c.multilinha ? el("textarea", { id, rows: "3", disabled: c.somente_leitura, maxlength: c.maximo })
    : el("input", { type: "text", id, disabled: c.somente_leitura, maxlength: c.maximo, autocomplete: "off" });
  t.value = c.valor || "";
  return { no: t, ler: () => t.value };
}

app.campoValores = (p, id) => {
  const { area, campo } = moldura(p, id);
  let itens = [];
  const sincronizar = ligadoAoArquivo(area, "campos", (dados, s) => {
    itens = [];
    definirMarcas(dados, s, (nome) => irPara(itens, nome));
    if (!dados) return;
    const usaveis = dados.campos.filter((c) => c.tipo in TIPO_CAMPO && !["assinatura", "botao", "outro"].includes(c.tipo));
    if (!usaveis.length) {
      area.append(ajuda(dados.campos.length ? "Este PDF só tem campos que não se preenchem aqui (assinatura ou botão)." : "Este PDF não tem campos de formulário. Para acrescentar, use “Criar campos”."));
      return;
    }
    area.append(...avisosDoFormulario(dados));
    usaveis.forEach((c, i) => {
      const idCampo = `${id}-c${i}`;
      const { no, ler } = entradaDeValor(c, idCampo);
      const rotulo = [el("span", { texto: c.rotulo }), c.obrigatorio ? el("span", { class: "obrigatorio", texto: " *", title: "Obrigatório" }) : null];
      const caixa = c.tipo === "caixa" ? el("label", { class: "caixa item-campo", for: idCampo }, no, ...rotulo)
        : el(c.tipo === "lista_multipla" ? "div" : "label", { class: "item-campo", for: c.tipo === "lista_multipla" ? null : idCampo }, el("span", { class: "rotulo" }, ...rotulo), no);
      if (c.somente_leitura) caixa.append(el("span", { class: "sutil", texto: "Bloqueado neste PDF" }));
      caixa.addEventListener("focusin", () => acompanhar(c));
      itens.push({ c, ler, caixa });
      area.append(caixa);
    });
  });
  const ler = () => {
    const valores = {};
    for (const { c, ler: l } of itens) {
      const v = l();
      if (!c.somente_leitura && JSON.stringify(v) !== JSON.stringify(c.tipo === "lista_multipla" ? c.valor || [] : c.valor)) valores[c.nome] = v;
    }
    if (!Object.keys(valores).length) throw new Error("Preencha ou mude ao menos um campo. Para só fixar os valores na página, use “Achatar”.");
    return valores;
  };
  campo.limparSigilo = () => {}; // os valores são o próprio documento: se o pedido falhar, o que foi digitado continua na tela
  return { campo, ler, sincronizar };
};

// ------------------------------------------------------------------ editar campos existentes
app.campoAlteracoes = (p, id) => {
  const { area, campo } = moldura(p, id);
  let itens = [];
  const sincronizar = ligadoAoArquivo(area, "campos", (dados, s) => {
    itens = [];
    definirMarcas(dados, s, (nome) => irPara(itens, nome));
    if (!dados) return;
    if (!dados.campos.length) { area.append(ajuda("Este PDF não tem campos de formulário.")); return; }
    area.append(...avisosDoFormulario(dados));
    for (const c of dados.campos) {
      const texto = (rotulo, valor, maximo) => {
        const i = el("input", { type: "text", value: valor, maxlength: maximo, autocomplete: "off", spellcheck: "false" });
        return [i, el("label", { class: "campo" }, el("span", { class: "rotulo", texto: rotulo }), i)];
      };
      const marcar = (rotulo, valor, classe = "") => {
        const i = el("input", { type: "checkbox" }); i.checked = valor;
        return [i, el("label", { class: ("caixa " + classe).trim() }, i, el("span", { texto: rotulo }))];
      };
      const [nome, cNome] = texto("Nome do campo", c.nome, 100);
      const [rotulo, cRotulo] = texto("Rótulo", c.rotulo, 200);
      const [obrigatorio, cObrigatorio] = marcar("Obrigatório", c.obrigatorio);
      const [bloqueado, cBloqueado] = marcar("Somente leitura", c.somente_leitura);
      const [excluir, cExcluir] = marcar("Excluir este campo", false, "perigo-texto");
      const situacao = el("span", { class: "selo" });
      const corpo = el("div", { class: "corpo-campo" }, cNome, cRotulo, cObrigatorio, cBloqueado);
      const caixa = el("details", { class: "item-campo-editar" },
        el("summary", {}, el("span", { class: "nome-campo", texto: c.rotulo, title: c.nome }), el("span", { class: "sutil", texto: TIPO_CAMPO[c.tipo] || "Campo" }), situacao), corpo, cExcluir);
      const ler = () => {
        if (excluir.checked) return { campo: c.nome, excluir: true };
        const a = { campo: c.nome };
        if (nome.value.trim() && nome.value.trim() !== c.nome) a.novo_nome = nome.value.trim();
        if (rotulo.value.trim() && rotulo.value.trim() !== c.rotulo) a.rotulo = rotulo.value.trim();
        if (obrigatorio.checked !== c.obrigatorio) a.obrigatorio = obrigatorio.checked;
        if (bloqueado.checked !== c.somente_leitura) a.somente_leitura = bloqueado.checked;
        return Object.keys(a).length > 1 ? a : null;
      };
      const atualizar = () => {
        const a = ler();
        situacao.hidden = !a;
        situacao.textContent = a ? (a.excluir ? "Excluir" : "Alterado") : "";
        corpo.hidden = excluir.checked;
      };
      caixa.addEventListener("input", atualizar);
      caixa.addEventListener("focusin", () => acompanhar(c));
      atualizar();
      itens.push({ c, ler, caixa });
      area.append(caixa);
    }
  });
  const ler = () => {
    const alteracoes = itens.map((i) => i.ler()).filter(Boolean);
    if (!alteracoes.length) throw new Error("Mude ou exclua ao menos um campo.");
    return alteracoes;
  };
  return { campo, ler, sincronizar };
};

// ------------------------------------------------------------------ criar campos nas áreas desenhadas
app.campoNovos = (p, id) => {
  const { area, campo } = moldura(p, id);
  const lista = el("div", { class: "lista-campos-novos" });
  const existentes = el("div", {});
  let nomes = new Set();
  const situacao = el("p", { class: "ajuda", role: "status" });
  const detectar = botao("Detectar campos", { icone: "ocr", classe: "secundario pequeno", title: "Procura linhas, caixas e quadradinhos impressos no documento", onclick: () => sugerir(detectar, "Procurando linhas, caixas e quadradinhos no documento…",
    (s) => api("GET", `/api/v1/versoes/${s.versao_id}/campos/sugeridos`)) });
  const comIA = estado.ia && estado.ia.habilitado ? botao("Detectar com IA", { icone: "assistente", classe: "secundario pequeno",
    title: "O assistente lê o texto e propõe campos também onde não há linha impressa", onclick: () => sugerir(comIA, "O assistente está lendo o documento…", pedirIA) }) : null;
  const limpar = botao("Remover todos", { icone: "lixeira", classe: "fantasma pequeno",
    onclick: () => { estado.regioes = []; situacao.textContent = ""; alerta.replaceChildren(); app.aoMudarRegioes(); detectar.focus(); } });
  const alerta = el("div");
  area.append(existentes, el("div", { class: "linha-botoes" }, detectar, comIA, limpar),
    comIA ? ajuda(estado.ia.externo ? `“Detectar com IA” envia o texto do arquivo à Anthropic (${estado.ia.modelo}), só depois da sua confirmação.`
      : "“Detectar com IA” usa o modelo do escritório: o texto não sai da rede.") : el("span", { hidden: true }), situacao, alerta, lista);
  /** Campos propostos pela IA; null se a pessoa não confirmar o envio externo. Só o texto vai ao modelo; as posições são do servidor. */
  async function pedirIA(s) {
    const corpo = { versao_id: s.versao_id };
    if (estado.ia.externo) {
      const ok = await confirmarExplicito({ titulo: "Enviar a um provedor externo?",
        mensagem: "O assistente deste servidor usa a Anthropic, fora do escritório. O texto de todas as páginas do arquivo sai do servidor para ser processado.",
        caixa: "Confirmo o envio do texto deste arquivo ao provedor externo.", acao: "Enviar" });
      if (!ok) return null;
      corpo.confirmar_envio_externo = true;
    }
    return comAvisoDeOrdemEscondida((confirmado) => api("POST", "/api/v1/ia/campos", confirmado ? { ...corpo, confirmar_comando_escondido: true } : corpo));
  }
  /** Acrescenta às áreas desenhadas os campos achados no documento, pelo PdfCraft ou pela IA. Nada é criado antes de Executar. */
  async function sugerir(b, espera, buscar) {
    const s = estado.selecao.length === 1 ? estado.selecao[0] : null;
    if (!s) { situacao.textContent = "Selecione um arquivo para procurar os campos dele."; return; }
    b.disabled = true; situacao.textContent = espera; alerta.replaceChildren();
    try {
      const achado = await buscar(s);
      if (!achado) { situacao.textContent = ""; return; }
      const { campos } = achado;
      if (!lista.isConnected || estado.selecao.length !== 1 || estado.selecao[0].versao_id !== s.versao_id) { situacao.textContent = ""; return; }
      if (estado.regioesDoc !== s.documento_id || estado.regioesVersao !== s.versao_id) { estado.regioes = []; estado.regioesDoc = s.documento_id; estado.regioesVersao = s.versao_id; }
      const cobre = (r, c) => r.pagina === c.pagina && Math.min(r.x + r.largura, c.x + c.largura) > Math.max(r.x, c.x) && Math.min(r.y + r.altura, c.y + c.altura) > Math.max(r.y, c.y);
      const novos = campos.filter((c) => !estado.regioes.some((r) => cobre(r, c)));
      const usados = new Set(estado.regioes.map((r) => r.campo && r.campo.nome));
      for (const { pagina, x, y, largura, altura, ...dadosCampo } of novos) {
        let nome = dadosCampo.nome;
        for (let n = 2; usados.has(nome); n++) nome = `${dadosCampo.nome} ${n}`;
        usados.add(nome);
        estado.regioes.push({ pagina, x, y, largura, altura, campo: { ...dadosCampo, nome } });
      }
      app.aoMudarRegioes();
      situacao.textContent = novos.length ? `${plural(novos.length, "campo encontrado", "campos encontrados")}. Confira cada um antes de executar.`
        : campos.length ? "Os campos encontrados já estão marcados." : "Nenhuma lacuna encontrada. Desenhe os campos sobre a página.";
      alerta.append(...[avisosDoDocumento(achado.alertas_documento)].filter(Boolean));
    } catch (e) { situacao.textContent = ""; avisar(e.message, "erro"); }
    finally { reativar(b); }
  }
  const sincronizar = ligadoAoArquivo(existentes, "campos", (dados, s) => {
    nomes = new Set(dados ? dados.campos.map((c) => c.nome) : []);
    definirMarcas(dados, s, null);
    if (dados && dados.campos.length) existentes.append(ajuda(`O PDF já tem ${plural(dados.campos.length, "campo", "campos")}; eles aparecem contornados na página.`));
  });

  const nomeLivre = () => {
    const usados = new Set([...nomes, ...estado.regioes.map((r) => r.campo && r.campo.nome)]);
    let n = 1;
    while (usados.has(`campo_${n}`)) n++;
    return `campo_${n}`;
  };
  const cartao = (r, i) => {
    const c = r.campo;
    const texto = (rotulo, chave, atributos = {}) => {
      const e = el("input", { type: "text", value: c[chave] ?? "", autocomplete: "off", ...atributos });
      e.addEventListener("input", () => { c[chave] = e.value; if (chave === "nome" && app.desenharSobreposicoes) app.desenharSobreposicoes(); });
      return el("label", { class: "campo" }, el("span", { class: "rotulo", texto: rotulo }), e);
    };
    const marcar = (rotulo, chave) => {
      const e = el("input", { type: "checkbox" }); e.checked = !!c[chave];
      e.addEventListener("change", () => { c[chave] = e.checked; });
      return el("label", { class: "caixa" }, e, el("span", { texto: rotulo }));
    };
    const tipo = el("select", {}, ...["texto", "caixa", "lista", "opcoes", "lista_multipla", "assinatura"].map((t) => el("option", { value: t, texto: TIPO_CAMPO[t] })));
    tipo.value = c.tipo;
    tipo.addEventListener("change", () => { c.tipo = tipo.value; desenhar(); });
    const extras = [];
    if (c.tipo === "texto") extras.push(marcar("Várias linhas", "multilinha"), texto("Limite de caracteres (opcional)", "maximo", { inputmode: "numeric" }));
    if (COM_OPCOES.includes(c.tipo)) {
      const t = el("textarea", { rows: "3", placeholder: "Uma opção por linha" });
      t.value = c.opcoes || "";
      t.addEventListener("input", () => { c.opcoes = t.value; });
      extras.push(el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Opções (uma por linha)" }), t));
    }
    return el("section", { class: "cartao-campo-novo", "aria-label": `Campo ${i + 1}` },
      el("div", { class: "cartao-campo-topo" }, el("strong", { texto: `Campo ${i + 1}` }), el("span", { class: "sutil", texto: `página ${r.pagina}` }),
        botao(`Remover campo ${i + 1}`, { icone: "fechar", soIcone: true, classe: "fantasma mini", onclick: () => { estado.regioes.splice(i, 1); app.aoMudarRegioes(); } })),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Tipo" }), tipo),
      texto("Nome do campo", "nome", { maxlength: 100, spellcheck: "false" }), texto("Rótulo (opcional)", "rotulo", { maxlength: 200 }), ...extras,
      c.tipo === "assinatura" ? null : marcar("Obrigatório", "obrigatorio"));
  };
  const desenhar = () => {
    for (const r of estado.regioes) r.campo ||= { tipo: "texto", nome: nomeLivre() };
    lista.replaceChildren(...estado.regioes.map(cartao));
    limpar.hidden = !estado.regioes.length;
    if (!estado.regioes.length) lista.append(ajuda("Nenhum campo marcado. Use “Detectar campos” ou desenhe sobre a página."));
    if (estado.vista !== "visualizador") lista.append(app.botaoAbrirVisualizador("Abrir visualizador para desenhar"));
  };
  app.aoMudarCamposNovos = () => { if (lista.isConnected) desenhar(); };
  desenhar();

  const ler = () => {
    if (!estado.regioes.length) throw new Error("Desenhe ao menos um campo sobre a página, no Visualizador.");
    const s = estado.selecao[0];
    const recusa = recusaDasAreas(estado, s, "Os campos");
    if (recusa) throw new Error(recusa);
    const r4 = (x) => Math.round(x * 10000) / 10000;
    return estado.regioes.map((r, i) => {
      const c = r.campo;
      const nome = (c.nome || "").trim();
      if (!nome) throw new Error(`Dê um nome ao campo ${i + 1}.`);
      const f = { tipo: c.tipo, nome, pagina: r.pagina, x: r4(r.x), y: r4(r.y), largura: r4(r.largura), altura: r4(r.altura), obrigatorio: c.tipo !== "assinatura" && !!c.obrigatorio };
      if ((c.rotulo || "").trim()) f.rotulo = c.rotulo.trim();
      if (c.tipo === "texto") {
        f.multilinha = !!c.multilinha;
        if (String(c.maximo || "").trim()) {
          f.maximo = Number(c.maximo);
          if (!Number.isInteger(f.maximo) || f.maximo < 1) throw new Error(`“${nome}”: o limite de caracteres deve ser um número inteiro.`);
        }
      }
      if (COM_OPCOES.includes(c.tipo)) {
        f.opcoes = (c.opcoes || "").split("\n").map((o) => o.trim()).filter(Boolean);
        if (!f.opcoes.length) throw new Error(`“${nome}”: escreva ao menos uma opção.`);
      }
      return f;
    });
  };
  return { campo, ler, sincronizar };
};

// ------------------------------------------------------------------ anexos
const MAX_ANEXOS = 20, MAX_ANEXOS_MB = 15;

const emBase64 = (arquivo) => new Promise((resolver, rejeitar) => {
  const l = new FileReader();
  l.onload = () => resolver(String(l.result).split(",", 2)[1] || "");
  l.onerror = () => rejeitar(new Error(`Não foi possível ler “${arquivo.name}”.`));
  l.readAsDataURL(arquivo);
});

/** Arquivos do computador a guardar dentro do PDF. Ficam só na memória da página, até o envio. */
app.campoArquivos = (p, id) => {
  const { area, campo } = moldura(p, id);
  let itens = []; // [{ nome, tamanho, conteudo }]
  const entrada = el("input", { type: "file", multiple: true, class: "oculto", "aria-label": p.rotulo });
  const lista = el("ul", { class: "lista-imagens" });
  const desenhar = () => {
    lista.hidden = !itens.length;
    lista.replaceChildren(...itens.map((a, i) => el("li", {}, icone("anexo", 15), el("span", { class: "imagem-nome", texto: a.nome, title: a.nome }), el("span", { class: "sutil", texto: tamanho(a.tamanho) }),
      botao(`Tirar ${a.nome}`, { icone: "fechar", soIcone: true, classe: "fantasma mini", onclick: () => { itens.splice(i, 1); desenhar(); } }))));
  };
  entrada.addEventListener("change", async () => {
    const novos = [...entrada.files];
    entrada.value = "";
    if (itens.length + novos.length > MAX_ANEXOS) { avisar(`Anexe até ${MAX_ANEXOS} arquivos por vez.`, "erro"); return; }
    if ([...itens.map((a) => a.tamanho), ...novos.map((f) => f.size)].reduce((a, b) => a + b, 0) > MAX_ANEXOS_MB * 1024 * 1024) { avisar(`Os anexos somam mais de ${MAX_ANEXOS_MB} MB.`, "erro"); return; }
    try { for (const f of novos) itens.push({ nome: f.name, tamanho: f.size, conteudo: await emBase64(f) }); }
    catch (e) { avisar(e.message, "erro"); }
    desenhar();
  });
  area.append(lista, entrada, botao("Escolher arquivos", { icone: "anexo", classe: "secundario pequeno", onclick: () => entrada.click() }));
  desenhar();
  campo.limparSigilo = (concluido = true) => { if (concluido) { itens = []; desenhar(); } };
  return { campo, ler: () => {
    if (!itens.length && !p.obrigatorio) return undefined;
    if (!itens.length) throw new Error("Escolha ao menos um arquivo para anexar.");
    return itens.map(({ nome, conteudo }) => ({ nome, conteudo }));
  } };
};

/** Um arquivo do computador que vai no pedido e não fica guardado na plataforma. */
app.campoArquivoAvulso = (p, id) => {
  const { area, campo } = moldura(p, id);
  let arquivo = null; // { nome, conteudo }
  const entrada = el("input", { type: "file", class: "oculto", accept: ".docx,.pdf,.html,.htm,.md,.txt,.json,.csv,.xml", "aria-label": p.rotulo });
  const escolhido = el("p", { class: "ajuda", role: "status" });
  const desenhar = (texto = "Nenhum arquivo escolhido.") => { escolhido.textContent = texto; };
  entrada.addEventListener("change", async () => {
    const f = entrada.files[0];
    entrada.value = "";
    if (!f) return;
    if (f.size > MAX_ANEXOS_MB * 1024 * 1024) { avisar(`O arquivo passa de ${MAX_ANEXOS_MB} MB. Se for um PDF, envie-o a “Meus arquivos” e verifique por lá.`, "erro"); return; }
    try { arquivo = { nome: f.name, conteudo: await emBase64(f) }; desenhar(`${f.name} (${tamanho(f.size)})`); }
    catch (e) { avisar(e.message, "erro"); }
  });
  area.append(escolhido, entrada, botao("Escolher arquivo", { icone: "anexo", classe: "secundario pequeno", onclick: () => entrada.click() }));
  desenhar();
  campo.limparSigilo = (concluido = true) => { if (concluido) { arquivo = null; desenhar(); } };
  return { campo, ler: () => {
    if (!arquivo) throw new Error("Escolha o arquivo a verificar.");
    return arquivo;
  } };
};

/** Escolha entre os anexos que o PDF já tem: um só (`varios` falso) ou vários. O valor é o número do anexo na lista. */
app.campoEscolherAnexos = (p, id, varios) => {
  const { area, campo } = moldura({ ...p, ajuda: null }, id);
  const sincronizar = ligadoAoArquivo(area, "anexos", (dados) => {
    if (!dados) return;
    if (!dados.anexos.length) { area.append(ajuda("Este PDF não tem anexos.")); return; }
    for (const a of dados.anexos) {
      const i = el("input", { type: varios ? "checkbox" : "radio", name: id, value: a.numero });
      area.append(el("label", { class: "caixa" }, i, el("span", { class: "nome-anexo", texto: a.nome }), el("span", { class: "sutil", texto: tamanho(a.tamanho) })));
    }
  });
  const ler = () => {
    const v = [...area.querySelectorAll("input:checked")].map((i) => Number(i.value));
    if (!v.length) throw new Error(varios ? "Escolha ao menos um anexo." : "Escolha o anexo.");
    return varios ? v : v[0];
  };
  return { campo, ler, sincronizar };
};

/** Os campos de assinatura do PDF que ainda não foram assinados. O nome deles vem do documento. */
app.campoDeAssinatura = (p, id) => {
  const { area, campo } = moldura(p, id);
  let escolha = null;
  const sincronizar = ligadoAoArquivo(area, "campos", (dados) => {
    escolha = null;
    if (!dados) return;
    const todos = dados.campos.filter((c) => c.tipo === "assinatura"), livres = todos.filter((c) => !c.assinado);
    if (!livres.length) {
      area.append(ajuda(todos.length ? "Os campos de assinatura deste PDF já foram assinados. Escolha outra posição para o carimbo."
        : "Este PDF não tem campo de assinatura. Escolha outra posição para o carimbo."));
      return;
    }
    escolha = el("select", { "aria-labelledby": `${id}-rotulo` }, livres.map((c) => el("option", { value: c.nome,
      texto: c.rotulo + (c.posicoes.length ? ` (página ${c.posicoes[0].pagina})` : " (sem lugar na página)") })));
    area.append(escolha);
  });
  const ler = () => {
    if (!escolha) throw new Error("Não há campo de assinatura livre neste arquivo. Escolha outra posição para o carimbo.");
    return escolha.value;
  };
  return { campo, ler, sincronizar };
};

/** Seção "Anexos" da gaveta de detalhes: lista com download de cada arquivo. */
app.montarAnexos = async (v, alvo, secaoEl) => {
  let r;
  try { r = await api("GET", `/api/v1/versoes/${v.id}/anexos`); }
  catch (e) { alvo.replaceChildren(el("p", { class: "erro", texto: e.message })); return; }
  if (!r.anexos.length) { secaoEl.hidden = true; return; }
  secaoEl.hidden = false;
  $("summary > span", secaoEl).textContent = `${r.portfolio ? "Documentos do portfólio" : "Anexos"} (${r.anexos.length})`;
  alvo.replaceChildren(...app.listaDeAnexos(v.id, r));
};

/** Os anexos de GET …/anexos, com o botão de baixar cada um: na gaveta de detalhes e na navegação do visualizador. */
app.listaDeAnexos = (versaoId, r) => [el("ul", { class: "lista-imagens" }, ...r.anexos.map((a) => el("li", {}, icone("anexo", 15),
  el("span", { class: "imagem-nome", texto: a.nome, title: a.descricao ? `${a.nome} — ${a.descricao}` : a.nome }), el("span", { class: "sutil", texto: tamanho(a.tamanho) }),
  botao(`Baixar ${a.nome}`, { icone: "baixar", soIcone: true, classe: "fantasma mini",
    onclick: () => baixarComo(`/api/v1/versoes/${versaoId}/anexos/${a.numero}`, a.nome).catch((e) => avisar(e.message, "erro")) })))),
ajuda("Anexos vêm de quem montou o PDF. Abra só os de origem conhecida.")];
