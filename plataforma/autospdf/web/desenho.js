// Desenhar e carimbar (PDF-32, ADR 68): caneta, marca-texto livre, linha, linha quebrada, seta, retângulo, polígono, nuvem,
// elipse e carimbos em português sobre a página do Visualizador. O traçado é uma prévia: quem grava no PDF é o servidor, ao executar.

import { app, avisar, botao, el, estado, plural, recusaDasAreas } from "./base.js";
import { icone } from "./icones.js";

const NS = "http://www.w3.org/2000/svg";
const FORMAS = [
  { id: "tinta", rotulo: "Caneta", icone: "caneta", dica: "Arraste para desenhar à mão livre." },
  { id: "marca_texto", rotulo: "Marca-texto", icone: "destaque", dica: "Arraste sobre o texto para marcar." },
  { id: "linha", rotulo: "Linha", icone: "linha", dica: "Arraste do começo ao fim da linha." },
  { id: "linha_quebrada", rotulo: "Linha quebrada", icone: "linha-quebrada", dica: "Clique em cada ponto. Dê dois cliques ou tecle Enter para terminar; Esc desiste." },
  { id: "seta", rotulo: "Seta", icone: "seta", dica: "Arraste do começo até a ponta da seta." },
  { id: "retangulo", rotulo: "Retângulo", icone: "retangulo", dica: "Arraste de um canto ao outro." },
  { id: "elipse", rotulo: "Elipse", icone: "elipse", dica: "Arraste de um canto ao outro." },
  { id: "poligono", rotulo: "Polígono", icone: "poligono", dica: "Clique em cada canto. Dê dois cliques ou tecle Enter para fechar; Esc desiste." },
  { id: "nuvem", rotulo: "Nuvem", icone: "nuvem-revisao", dica: "Clique em cada canto. Dê dois cliques ou tecle Enter para fechar; Esc desiste." },
  { id: "carimbo", rotulo: "Carimbo", icone: "carimbo", dica: "Escolha o carimbo e clique onde ele deve ficar." },
];
const POR_CLIQUE = new Set(["poligono", "nuvem", "linha_quebrada"]);
const PREENCHIVEIS = new Set(["retangulo", "elipse", "poligono", "nuvem"]);
const MAX_PONTOS_TRACO = 5000;
const PASSO = 0.0012; // distância mínima entre pontos do traço, em fração da página

// O que está marcado agora. Vale para uma versão de um arquivo; some ao executar ou ao mudar de versão.
const quadro = { doc: null, versao: null, itens: [], forma: "tinta", cor: "#D32F2F", corMarca: "#FFD400", espessura: 2, opacidade: 1, preencher: false,
  corFundo: "#FFF59D", modelo: null, assinar: true, comentario: "", aberto: null };
let modelos = [];

const ativa = () => { const op = app.operacaoAberta(); return !!op && op.parametros.some((p) => p.tipo === "desenhos"); };
const formaAtual = () => FORMAS.find((f) => f.id === quadro.forma);
const ehMarca = (tipo) => tipo === "marca_texto";

/** Faixa de instrução do Visualizador; null quando a ferramenta aberta não desenha. */
app.modoDesenhoLivre = () => (ativa() ? { icone: formaAtual().icone, texto: formaAtual().dica } : null);

function svg(tag, atributos) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(atributos)) e.setAttribute(k, v);
  return e;
}

/** Desenha um item na tela da página. `px` = tela em pontos do PDF: a espessura aparece na proporção certa. */
function figura(d, L, A) {
  const P = (p) => `${(p[0] * L).toFixed(2)},${(p[1] * A).toFixed(2)}`;
  const traco = { fill: d.preenchimento || "none", stroke: d.cor, "stroke-width": d.espessura, "stroke-linecap": "round", "stroke-linejoin": "round" };
  const g = svg("g", d.opacidade ? { opacity: d.opacidade } : {});
  if (d.tracos) {
    if (ehMarca(d.tipo)) traco["stroke-opacity"] = "0.4";
    for (const t of d.tracos) g.append(svg("polyline", { ...traco, points: (t.length > 1 ? t : [t[0], t[0]]).map(P).join(" ") }));
  } else if (d.tipo === "retangulo") {
    const [[x0, y0], [x1, y1]] = d.pontos;
    g.append(svg("rect", { ...traco, x: Math.min(x0, x1) * L, y: Math.min(y0, y1) * A, width: Math.abs(x1 - x0) * L, height: Math.abs(y1 - y0) * A }));
  } else if (d.tipo === "elipse") {
    const [[x0, y0], [x1, y1]] = d.pontos;
    g.append(svg("ellipse", { ...traco, cx: ((x0 + x1) / 2) * L, cy: ((y0 + y1) / 2) * A, rx: (Math.abs(x1 - x0) / 2) * L, ry: (Math.abs(y1 - y0) / 2) * A }));
  } else if (d.tipo === "carimbo") {
    const m = modelos.find((x) => x.valor === d.modelo);
    const w = d.largura * L, h = alturaCarimbo(d) * L;
    g.append(svg("rect", { x: d.x * L, y: d.y * A, width: w, height: h, fill: "#fff", "fill-opacity": "0.7", stroke: m.cor, "stroke-width": "1.5" }));
    const t = svg("text", { x: d.x * L + w / 2, y: d.y * A + h * (d.assinar ? 0.52 : 0.7), "text-anchor": "middle", "font-size": h * (d.assinar ? 0.407 : 0.55), "font-weight": "700", fill: m.cor });
    t.textContent = m.rotulo;
    g.append(t);
    if (d.assinar) {
      const s = svg("text", { x: d.x * L + w / 2, y: d.y * A + h * 0.8, "text-anchor": "middle", "font-size": h * 0.15, fill: m.cor });
      s.textContent = "seu nome, data e hora";
      g.append(s);
    }
  } else {
    const pontos = d.pontos.map(P).join(" ");
    const fechada = (d.tipo === "poligono" || d.tipo === "nuvem") && !d.aberta;
    if (d.tipo === "nuvem") traco["stroke-dasharray"] = `${d.espessura * 3} ${d.espessura * 2}`;
    g.append(svg(fechada ? "polygon" : "polyline", { ...traco, points: pontos }));
    if (d.tipo === "seta" && d.pontos.length === 2) {
      const [a, b] = d.pontos.map((p) => [p[0] * L, p[1] * A]);
      const ang = Math.atan2(b[1] - a[1], b[0] - a[0]), c = 6 + d.espessura * 3;
      const asa = (s) => `${(b[0] - c * Math.cos(ang + s)).toFixed(2)},${(b[1] - c * Math.sin(ang + s)).toFixed(2)}`;
      g.append(svg("polyline", { ...traco, points: `${asa(0.5)} ${b[0].toFixed(2)},${b[1].toFixed(2)} ${asa(-0.5)}` }));
    }
  }
  return g;
}

/** Altura do carimbo como fração da LARGURA da página; cor e proporção vêm do servidor, que desenha o carimbo. */
const alturaCarimbo = (d) => d.largura / modelos.find((x) => x.valor === d.modelo)[d.assinar ? "proporcao_assinado" : "proporcao"];

function telaDa(caixa) {
  const camada = caixa.querySelector(".camada");
  let t = camada.querySelector("svg.tela-desenho");
  if (!t) {
    t = svg("svg", { class: "tela-desenho", viewBox: `0 0 ${caixa.dataset.largura} ${caixa.dataset.altura}`, preserveAspectRatio: "none", "aria-hidden": "true" });
    camada.append(t);
  }
  return t;
}

/** Redesenha os itens marcados nas páginas abertas (chamado junto com as demais sobreposições). */
app.desenharQuadro = (vis) => {
  const ligado = ativa() && quadro.doc === vis.doc && quadro.versao === vis.versao.id;
  for (const [n, caixa] of vis.caixas) {
    const itens = ligado ? quadro.itens.filter((d) => d.pagina === n) : [];
    if (!itens.length && !caixa.querySelector("svg.tela-desenho")) continue;
    telaDa(caixa).replaceChildren(...itens.map((d) => figura(d, Number(caixa.dataset.largura), Number(caixa.dataset.altura))));
  }
};

/** Prepara uma página do Visualizador para receber o traço. */
app.habilitarDesenhoLivre = (caixa, n, docId, versaoId) => {
  const camada = caixa.querySelector(".camada");
  const L = Number(caixa.dataset.largura), A = Number(caixa.dataset.altura);
  let atual = null, previa = null;
  const ponto = (ev) => {
    const r = camada.getBoundingClientRect();
    const f = (v) => Math.round(Math.max(0, Math.min(1, v)) * 1e5) / 1e5;
    return [f((ev.clientX - r.left) / r.width), f((ev.clientY - r.top) / r.height)];
  };
  const mostrar = () => { const g = figura(atual, L, A); if (previa) previa.replaceWith(g); else telaDa(caixa).append(g); previa = g; };
  const desistir = () => { if (previa) previa.remove(); atual = previa = null; quadro.aberto = null; };
  const guardar = (d) => {
    desistir();
    if (quadro.doc !== docId || quadro.versao !== versaoId) {
      if (quadro.itens.length) avisar("Os desenhos feitos em outro arquivo ou em outra versão foram descartados.", "info");
      Object.assign(quadro, { doc: docId, versao: versaoId, itens: [] });
    }
    quadro.itens.push(d);
    if (!(estado.selecao.length === 1 && estado.selecao[0].documento_id === docId)) {
      const a = app.arquivo(docId);
      if (a) { estado.selecao = []; app.alternarSelecao(a); }
    }
    aoMudar();
  };
  const novo = (geometria) => {
    const marca = ehMarca(quadro.forma);
    const d = { tipo: quadro.forma, pagina: n, cor: marca ? quadro.corMarca : quadro.cor, espessura: marca ? Math.max(8, quadro.espessura * 5) : quadro.espessura, ...geometria };
    if (quadro.comentario.trim()) d.comentario = quadro.comentario.trim();
    if (quadro.opacidade < 1) d.opacidade = quadro.opacidade;
    if (quadro.preencher && PREENCHIVEIS.has(d.tipo)) d.preenchimento = quadro.corFundo;
    return d;
  };
  const fechar = () => {
    if (!atual || !POR_CLIQUE.has(atual.tipo)) return;
    const pontos = atual.pontos.slice(0, -1).filter((p, i, l) => !i || Math.hypot(p[0] - l[i - 1][0], p[1] - l[i - 1][1]) > 0.004); // o último acompanha o ponteiro
    if (atual.tipo === "linha_quebrada") { if (pontos.length < 2) { avisar("Marque ao menos dois pontos.", "info"); return; } }
    else if (pontos.length < 3) { avisar("Marque ao menos três cantos.", "info"); return; }
    const { aberta, ...d } = { ...atual, pontos };
    guardar(d);
  };

  camada.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    const p = ponto(ev);
    if (quadro.forma === "carimbo") {
      const largura = quadro.assinar ? 0.32 : 0.26;
      const d = { tipo: "carimbo", pagina: n, modelo: quadro.modelo, largura, assinar: quadro.assinar };
      d.x = Math.max(0, Math.min(1 - largura, p[0] - largura / 2));
      d.y = Math.max(0, Math.min(1, p[1] - (alturaCarimbo(d) * L) / A / 2));
      guardar(d);
      return;
    }
    if (POR_CLIQUE.has(quadro.forma)) {
      if (quadro.aberto && quadro.aberto !== desistir) quadro.aberto(); // começou em outra página
      if (!atual) { atual = { ...novo({ pontos: [p] }), aberta: true }; quadro.aberto = desistir; app.fecharFormaAberta = fechar; }
      else atual.pontos.splice(-1, 1, p);
      atual.pontos.push(p);
      mostrar();
      return;
    }
    camada.setPointerCapture(ev.pointerId);
    atual = novo(["tinta", "marca_texto"].includes(quadro.forma) ? { tracos: [[p]] } : { pontos: [p, p] });
    mostrar();
  });
  camada.addEventListener("pointermove", (ev) => {
    if (!atual) return;
    if (atual.tracos) {
      const t = atual.tracos[0];
      for (const e of ev.getCoalescedEvents ? ev.getCoalescedEvents() : [ev]) {
        const p = ponto(e), u = t[t.length - 1];
        if (t.length < MAX_PONTOS_TRACO && Math.hypot(p[0] - u[0], p[1] - u[1]) >= PASSO) t.push(p);
      }
    } else atual.pontos[atual.pontos.length - 1] = ponto(ev);
    mostrar();
  });
  camada.addEventListener("pointerup", () => {
    if (!atual || POR_CLIQUE.has(atual.tipo)) return;
    if (atual.pontos && Math.hypot(atual.pontos[1][0] - atual.pontos[0][0], atual.pontos[1][1] - atual.pontos[0][1]) < 0.006) { desistir(); return; }
    guardar(atual);
  });
  camada.addEventListener("pointercancel", desistir);
  camada.addEventListener("dblclick", fechar);
};

/** Um polígono ou uma nuvem começados: Esc e Enter são deles. */
app.desenhoAberto = () => !!quadro.aberto && ativa();
document.addEventListener("keydown", (ev) => {
  if (!app.desenhoAberto()) return;
  if (ev.key === "Escape") { ev.preventDefault(); quadro.aberto(); }
  else if (ev.key === "Enter") { ev.preventDefault(); app.fecharFormaAberta(); }
});

let aoMudarPainel = null;
function aoMudar() {
  if (aoMudarPainel) aoMudarPainel();
  app.desenharSobreposicoes();
}

/** Descarta o que foi marcado (depois de gravar no PDF). */
app.limparDesenhos = () => { if (quadro.aberto) quadro.aberto(); quadro.itens = []; aoMudar(); };

/** Editor do parâmetro "desenhos": escolha da forma, cor, espessura, carimbo e a lista do que já foi marcado. */
app.campoDesenhos = (p, id) => {
  modelos = p.opcoes || [];
  quadro.modelo ||= modelos[0] && modelos[0].valor;
  const barra = el("div", { class: "formas-desenho", role: "radiogroup", "aria-label": "O que desenhar" });
  const cor = el("input", { type: "color", id: id + "-cor", value: quadro.cor });
  const espessura = el("select", { id: id + "-esp" }, [[1, "Fina"], [2, "Média"], [4, "Grossa"], [7, "Muito grossa"]].map(([v, t]) => el("option", { value: v, texto: t })));
  espessura.value = String(quadro.espessura);
  const opacidade = el("select", { id: id + "-opa" }, [[1, "Cheia"], [0.75, "75%"], [0.5, "50%"], [0.25, "25%"]].map(([v, t]) => el("option", { value: v, texto: t })));
  opacidade.value = String(quadro.opacidade);
  const preencher = el("input", { type: "checkbox", id: id + "-pre" });
  preencher.checked = quadro.preencher;
  const corFundo = el("input", { type: "color", id: id + "-fundo", value: quadro.corFundo });
  const comentario = el("input", { type: "text", id: id + "-com", maxlength: "2000", autocomplete: "off", value: quadro.comentario });
  const modelo = el("select", { id: id + "-mod" }, modelos.map((m) => el("option", { value: m.valor, texto: m.rotulo })));
  modelo.value = quadro.modelo;
  const assinar = el("input", { type: "checkbox", id: id + "-ass" });
  assinar.checked = quadro.assinar;
  const campo = (rotulo, c, ajuda) => el("label", { class: "campo", for: c.id }, el("span", { class: "rotulo", texto: rotulo }), c, ajuda ? el("span", { class: "ajuda", texto: ajuda }) : null);
  const campoFundo = campo("Cor do preenchimento", corFundo);
  const doFundo = el("div", { class: "campos-desenho" }, el("label", { class: "caixa", for: preencher.id }, preencher, el("span", { texto: "Preencher por dentro" })), campoFundo);
  const doTraco = el("div", { class: "campos-desenho" }, campo("Cor", cor), campo("Espessura", espessura), campo("Opacidade", opacidade), doFundo,
    campo("Comentário (opcional)", comentario, "Aparece ao passar o mouse sobre o desenho."));
  const doCarimbo = el("div", { class: "campos-desenho" }, campo("Carimbo", modelo),
    el("label", { class: "caixa", for: assinar.id }, assinar, el("span", { texto: "Incluir meu nome, a data e a hora" })),
    el("p", { class: "ajuda", texto: "O carimbo é só uma marca visual: não é assinatura." }));
  const dica = el("p", { class: "ajuda", "aria-live": "polite" });
  const lista = el("div", { class: "editor-regioes" });

  const escolher = (f) => {
    if (quadro.aberto) quadro.aberto();
    quadro.forma = f;
    for (const b of barra.children) b.setAttribute("aria-checked", String(b.dataset.forma === f));
    doTraco.hidden = f === "carimbo"; doCarimbo.hidden = f !== "carimbo";
    doFundo.hidden = !PREENCHIVEIS.has(f); campoFundo.hidden = !quadro.preencher;
    cor.value = ehMarca(f) ? quadro.corMarca : quadro.cor;
    dica.textContent = formaAtual().dica;
    const faixa = document.querySelector(".faixa-desenho span");
    if (faixa) faixa.textContent = formaAtual().dica;
  };
  for (const f of FORMAS) {
    barra.append(el("button", { type: "button", role: "radio", class: "forma-desenho", dados: { forma: f.id }, title: f.rotulo, onclick: () => escolher(f.id) },
      icone(f.icone, 18), el("span", { texto: f.rotulo })));
  }
  cor.addEventListener("input", () => { quadro[ehMarca(quadro.forma) ? "corMarca" : "cor"] = cor.value; });
  espessura.addEventListener("change", () => { quadro.espessura = Number(espessura.value); });
  opacidade.addEventListener("change", () => { quadro.opacidade = Number(opacidade.value); });
  preencher.addEventListener("change", () => { quadro.preencher = preencher.checked; campoFundo.hidden = !quadro.preencher; });
  corFundo.addEventListener("input", () => { quadro.corFundo = corFundo.value; });
  comentario.addEventListener("input", () => { quadro.comentario = comentario.value; });
  modelo.addEventListener("change", () => { quadro.modelo = modelo.value; });
  assinar.addEventListener("change", () => { quadro.assinar = assinar.checked; });

  const redesenhar = () => {
    lista.replaceChildren();
    if (!quadro.itens.length) lista.append(el("p", { class: "ajuda", texto: "Nada desenhado ainda." }));
    else {
      const ul = el("ul", { class: "lista-regioes" });
      quadro.itens.forEach((d, i) => {
        const nome = d.tipo === "carimbo" ? `Carimbo ${modelos.find((m) => m.valor === d.modelo).rotulo}` : FORMAS.find((f) => f.id === d.tipo).rotulo;
        ul.append(el("li", {}, el("span", { texto: `Página ${d.pagina}: ${nome}` }),
          botao(`Remover ${nome} da página ${d.pagina}`, { icone: "fechar", soIcone: true, classe: "fantasma mini", onclick: () => { quadro.itens.splice(i, 1); aoMudar(); } })));
      });
      lista.append(el("p", { class: "sutil", texto: plural(quadro.itens.length, "desenho", "desenhos") }), ul,
        botao("Desfazer o último", { icone: "voltar", classe: "fantasma pequeno", onclick: () => { quadro.itens.pop(); aoMudar(); } }),
        botao("Limpar tudo", { icone: "lixeira", classe: "fantasma pequeno", onclick: () => app.limparDesenhos() }));
    }
    if (estado.vista !== "visualizador") lista.append(app.botaoAbrirVisualizador("Abrir visualizador para desenhar"));
  };
  aoMudarPainel = redesenhar;
  escolher(quadro.forma);
  redesenhar();

  const ler = () => {
    if (quadro.aberto) throw new Error("Há uma forma aberta. Dê dois cliques ou tecle Enter para fechar, ou Esc para desistir.");
    if (!quadro.itens.length) throw new Error("Desenhe ou carimbe ao menos uma vez sobre a página, no Visualizador.");
    const recusa = recusaDasAreas({ regioesDoc: quadro.doc, regioesVersao: quadro.versao }, estado.selecao[0], "Os desenhos");
    if (recusa) throw new Error(recusa);
    return quadro.itens;
  };
  return { ler, sincronizar: redesenhar, campo: el("div", { class: "campo", id }, el("span", { class: "rotulo", texto: "O que desenhar" }), barra, dica, doTraco, doCarimbo, lista) };
};
