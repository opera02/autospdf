// Selecionar o texto do PDF aberto e agir sobre ele. Cada página à vista ganha uma camada de texto transparente sobre a imagem, e a seleção é a
// do navegador. O texto vem do servidor com a caixa de cada letra: a marca que aparece na tela é feita dessas caixas, e são elas que viram a área
// da tarja, do destaque ou do link. O texto fica só na memória desta página.

import { api, botao, el, plural, reativar } from "./base.js";
import { icone } from "./icones.js";
import { semGiro } from "./vista_pdf.js";

const MAX_PAGINAS = 20;        // com o texto na memória; as mais longe da tela saem primeiro
const ESPERA_ROLAGEM = 150;    // ms: quem rola depressa não pede o texto de cada página por que passa
const RESUMO = 60;
const FONTE = "Arial, Helvetica, sans-serif";
// Quanto uma tarja passa da caixa, em vezes a altura dela. A caixa é a da fonte: o acento das maiúsculas sai uns 8% por cima, e a letra
// inclinada, pelo lado. Ao lado de outra letra a folga é menor, para não comer a vizinha.
const FOLGA = 0.15, FOLGA_LADO = 0.03, FOLGA_INEXATA = 0.3;
const VAO = 1.5;               // em alturas: mais que isso entre duas palavras é outra coluna, e a área não cobre o vão

const meio = (c) => [(c[0] + c[2]) / 2, (c[1] + c[3]) / 2];
const unir = (cs) => cs.reduce((r, c) => [Math.min(r[0], c[0]), Math.min(r[1], c[1]), Math.max(r[2], c[2]), Math.max(r[3], c[3])]);

// ------------------------------------------------------------------ as contas, sem tela
/** Para onde o texto da linha corre, em graus; null com uma letra só. */
function direcao(caixas) {
  const cs = caixas.filter(Boolean);
  if (cs.length < 2) return null;
  const a = meio(cs[0]), b = meio(cs.at(-1));
  const g = (Math.atan2(b[1] - a[1], b[0] - a[0]) * 180) / Math.PI, reto = Math.round(g / 90) * 90;
  return ((Math.abs(g - reto) < 4 ? reto : g) + 360) % 360;
}

/** As linhas do servidor com o que a tela precisa: a direção, o canto de onde o texto parte, e onde cada letra começa e acaba ao longo da linha. */
export function montarLinhas(linhas) {
  const giros = linhas.map((l) => direcao(l.caixas)), vezes = new Map();
  for (const g of giros) if (g != null) vezes.set(g, (vezes.get(g) || 0) + 1);
  const comum = [...vezes].sort((a, b) => b[1] - a[1])[0]?.[0] ?? 0;   // a de uma letra só acompanha as outras da página
  return linhas.map((l, i) => {
    const giro = giros[i] ?? comum, cs = l.caixas.filter(Boolean), t = unir(cs), letras = [...l.texto];
    const linha = { texto: l.texto, letras, caixas: l.caixas, exata: l.exata, giro, reta: giro % 90 === 0 };
    let ao;   // [começo, fim] de uma caixa ao longo da linha
    if (linha.reta) {
      linha.origem = [[t[0], t[1]], [t[2], t[1]], [t[2], t[3]], [t[0], t[3]]][giro / 90];
      linha.altura = giro % 180 ? t[2] - t[0] : t[3] - t[1];
      linha.comprimento = giro % 180 ? t[3] - t[1] : t[2] - t[0];
      ao = [(c) => [c[0] - t[0], c[2] - t[0]], (c) => [c[1] - t[1], c[3] - t[1]], (c) => [t[2] - c[2], t[2] - c[0]], (c) => [t[3] - c[3], t[3] - c[1]]][giro / 90];
    } else {
      const r = (giro * Math.PI) / 180, u = [Math.cos(r), Math.sin(r)], v = [-u[1], u[0]], p = meio(cs[0]), torto = Math.abs(u[0]) + Math.abs(u[1]);
      linha.altura = Math.max(...cs.map((c) => (c[2] - c[0] + c[3] - c[1]) / (1.5 * torto)));   // a letra comum tem metade da altura na largura
      const meia = linha.altura / 4, posto = (c) => { const m = meio(c); return (m[0] - p[0]) * u[0] + (m[1] - p[1]) * u[1]; };
      linha.origem = [p[0] - u[0] * meia - v[0] * linha.altura / 2, p[1] - u[1] * meia - v[1] * linha.altura / 2];
      linha.comprimento = posto(cs.at(-1)) + 2 * meia;
      ao = (c) => [posto(c), posto(c) + 2 * meia];
    }
    linha.de = []; linha.ate = [];
    let fim = 0;
    letras.forEach((_, k) => { const [a, b] = l.caixas[k] ? ao(l.caixas[k]) : [fim, null]; linha.de.push(a); linha.ate.push(b); if (b != null) fim = b; });
    let comeco = linha.comprimento;   // o que não se vê vai até a letra seguinte
    for (let k = letras.length - 1; k >= 0; k--) { if (linha.ate[k] == null) linha.ate[k] = Math.max(linha.de[k], comeco); else comeco = linha.de[k]; }
    return linha;
  });
}

/** O ponto da página nas medidas da linha: ao longo dela e atravessado. */
function naLinha(linha, x, y) {
  const r = (linha.giro * Math.PI) / 180, dx = x - linha.origem[0], dy = y - linha.origem[1];
  return [dx * Math.cos(r) + dy * Math.sin(r), dy * Math.cos(r) - dx * Math.sin(r)];
}

/** Onde o ponto (x, y) da página cai no texto: a linha mais perto e a letra antes da qual ele está. */
export function maisPerto(linhas, x, y) {
  let melhor = null, menor = Infinity;
  linhas.forEach((linha, i) => {
    const [p, q] = naLinha(linha, x, y), foraP = Math.max(0, -p, p - linha.comprimento), foraQ = Math.max(0, -q, q - linha.altura);
    const d = foraP * foraP + foraQ * foraQ;
    if (d < menor) { menor = d; melhor = [i, p]; }
  });
  if (!melhor) return null;
  const [i, p] = melhor, k = linhas[i].letras.findIndex((_, n) => p < (linhas[i].de[n] + linhas[i].ate[n]) / 2);
  return { linha: i, letra: k < 0 ? linhas[i].letras.length : k };
}

/** Os retângulos das letras de..ate de uma linha, em pontos da página. `folga`: os de uma tarja, que passam da letra. */
export function areasDaLinha(linha, de, ate, folga = false) {
  const f = linha.altura * (linha.exata ? FOLGA : FOLGA_INEXATA);
  const grupos = [];
  for (let k = de; k < ate; k++) {
    if (!linha.caixas[k]) continue;
    const g = grupos.at(-1);
    if (g && linha.reta && linha.de[k] - linha.ate[g.at(-1)] <= VAO * linha.altura) g.push(k); else grupos.push([k]);
  }
  return grupos.map((g) => {
    const r = unir(g.map((k) => linha.caixas[k]));
    if (!folga) return r;
    if (!linha.reta) return [r[0] - f, r[1] - f, r[2] + f, r[3] + f];
    const colada = (k) => linha.exata && !!linha.caixas[k];
    const antes = colada(g[0] - 1) ? linha.altura * FOLGA_LADO : f, depois = colada(g.at(-1) + 1) ? linha.altura * FOLGA_LADO : f;
    return [[r[0] - antes, r[1] - f, r[2] + depois, r[3] + f], [r[0] - f, r[1] - antes, r[2] + f, r[3] + depois],
      [r[0] - depois, r[1] - f, r[2] + antes, r[3] + f], [r[0] - f, r[1] - depois, r[2] + f, r[3] + antes]][linha.giro / 90];
  });
}

/** O retângulo de uma ocorrência da procura com a folga de uma tarja. */
export function comFolga([x0, y0, x1, y1]) {
  const f = FOLGA * Math.min(x1 - x0, y1 - y0);
  return [x0 - f, y0 - f, x1 + f, y1 + f];
}

/** De pontos para as frações da página que as ferramentas recebem, arredondadas para fora; null se está fora da página. */
export function emFracoes([x0, y0, x1, y1], L, A) {
  const baixo = (v) => Math.max(0, Math.floor(v * 1e4) / 1e4), alto = (v) => Math.min(1, Math.ceil(v * 1e4) / 1e4);
  const x = baixo(x0 / L), y = baixo(y0 / A), largura = alto(x1 / L) - x, altura = alto(y1 / A) - y;
  return largura > 0 && altura > 0 ? { x, y, largura, altura } : null;
}

const depois = (a, b) => a.pagina - b.pagina || a.linha - b.linha || a.letra - b.letra;

// ------------------------------------------------------------------ a faixa, a camada e a seleção
/**
 * `pagina()`: a que está na tela. `naVista()`: as que aparecem. `giro()`: o da vista. `ocr`: abre o OCR deste arquivo, ou null.
 * `acoes`: [{ rotulo, icone, folga, agir(areas, trecho), recusa }]: o que se faz com o trecho; `recusa` diz por que não dá.
 */
export function criarSelecao({ versaoId, pagina, naVista, giro, aoSair, ocr, acoes }) {
  const paginas = new Map();   // página -> { linhas, erro, dados, camada, marcas }
  const nos = new WeakMap();   // texto da camada -> { pagina, linha, letra }: onde ele começa
  let caixas = null, rolagem = null, trecho = null, puxando = null, porMedir = false, relogio = 0, lendo = 0, vivo = true, vez = 0, quadro = 0;

  const estadoAtual = el("span", { class: "faixa-texto" });
  // Ao lado dos botões, e o recado fica até o próximo: a altura da faixa não muda com a seleção, e a página não sai de baixo do ponteiro.
  const aviso = el("p", { class: "copia-aviso", role: "status" });
  const recado = el("p", { class: "copia-aviso", role: "status" });
  const texto = el("textarea", { readonly: "", rows: "4", "aria-label": "Texto copiado" });
  const resultado = el("div", { class: "copia-resultado", hidden: true }, texto,
    botao("Copiar de novo", { icone: "copiar", classe: "secundario pequeno", onclick: () => levar(texto.value) }));
  const inteira = botao("Copiar a página inteira", { icone: "copiar", classe: "fantasma pequeno", onclick: () => copiarPagina(pagina()) });
  const copiarB = botao("Copiar", { icone: "copiar", classe: "secundario pequeno", titulo: "Copiar o texto selecionado (Ctrl+C)", onclick: copiarTrecho });
  const botoes = acoes.map((a) => botao(a.rotulo, { icone: a.icone, classe: "secundario pequeno", titulo: a.recusa || a.titulo, onclick: () => usar(a) }));
  const no = el("div", { class: "faixa-copia", role: "group", "aria-label": "Selecionar texto" },
    el("div", { class: "faixa-linha" }, icone("selecionar-texto", 16), estadoAtual, inteira,
      botao("Sair", { classe: "fantasma pequeno", titulo: "Sair da seleção de texto (Esc)", onclick: aoSair })),
    el("div", { class: "faixa-linha acoes-trecho", role: "group", "aria-label": "O que fazer com o trecho selecionado" }, copiarB, botoes,
      el("div", { class: "recados" }, aviso, recado)), resultado);
  no.addEventListener("mousedown", (ev) => { if (!ev.target.closest?.("textarea")) ev.preventDefault(); });   // clicar num botão não desfaz a seleção

  // ---- o texto das páginas à vista
  const dizer = (onde, ...partes) => onde.replaceChildren(...partes.filter(Boolean));

  function contar() {   // o que a página na tela tem a dizer
    const n = pagina(), p = paginas.get(n);
    if (lendo === n) dizer(aviso, `Lendo o texto da página ${n}…`);
    else if (!p) dizer(aviso);
    else if (p.erro) dizer(aviso, p.erro.message + " ", botao("Tentar de novo", { classe: "secundario pequeno",
      onclick: () => { for (const [k, x] of paginas) if (x.erro) paginas.delete(k); ler(); } }));
    else if (!p.linhas.length && !p.dados.sem_lugar) dizer(aviso, `A página ${n} não tem texto. Se ela é digitalizada, faça o OCR antes. `,
      ocr && botao("Fazer o OCR", { classe: "secundario pequeno", onclick: ocr }));
    else dizer(aviso, p.dados.sem_lugar
      ? `${plural(p.dados.sem_lugar, "linha desta página não pôde", "linhas desta página não puderam")} ser localizada${p.dados.sem_lugar > 1 ? "s" : ""}: não dá para selecionar. ` : null,
      p.dados.cortado ? "Esta página tem texto demais: só o começo pode ser selecionado. Use “Copiar a página inteira” para levar o resto." : null);
  }

  /** Uma página por vez, a da tela primeiro. O que já saiu da tela não é pedido. */
  async function ler() {
    if (lendo || !vivo || !caixas) return;
    const falta = [...(trecho ? entre(trecho) : []), pagina(), ...naVista()].find((n) => caixas.has(n) && !paginas.has(n));
    if (!falta) { contar(); return; }
    lendo = falta; contar();
    let p;
    try { const dados = await api("POST", `/api/v1/versoes/${versaoId}/texto/linhas`, { pagina: falta }); p = { dados, linhas: montarLinhas(dados.linhas) }; }
    catch (erro) { p = { erro, linhas: [] }; }
    lendo = 0;
    if (!vivo) return;
    paginas.set(falta, p);
    esquecer();
    desenharCamada(falta);
    if (puxando) puxar(); else if (trecho) pintar();
    ler();
  }

  function esquecer() {
    if (paginas.size <= MAX_PAGINAS) return;
    const guardar = new Set([...naVista(), ...(trecho ? entre(trecho) : [])]), aqui = pagina();
    for (const n of [...paginas.keys()].sort((a, b) => Math.abs(b - aqui) - Math.abs(a - aqui))) {
      if (paginas.size <= MAX_PAGINAS) return;
      if (!guardar.has(n)) { paginas.get(n).camada?.remove(); paginas.delete(n); }
    }
  }

  // ---- a camada
  let pincel;
  function larguraDe(palavra, corpo) {
    if (pincel === undefined) { const t = document.createElement("canvas"); pincel = t.getContext ? t.getContext("2d") : null; }
    if (!pincel) return null;
    pincel.font = `${corpo}px ${FONTE}`;
    if ("fontKerning" in pincel) pincel.fontKerning = "none";
    return pincel.measureText(palavra).width;
  }

  function desenharCamada(n) {
    const caixa = caixas.get(n), p = paginas.get(n);
    if (!caixa || !p || p.erro) return;
    p.camada?.remove();
    p.marcas = el("div", { class: "marcas-selecao", "aria-hidden": "true" });
    p.camada = el("div", { class: "camada-texto" }, p.marcas);
    const L = Number(caixa.dataset.largura), A = Number(caixa.dataset.altura);
    Object.assign(p.camada.style, { width: `${L}px`, height: `${A}px` });
    p.linhas.forEach((linha, i) => {
      const corpo = Math.round(linha.altura * 80) / 100;
      const div = el("div", { class: "linha-texto" });
      Object.assign(div.style, { left: `${linha.origem[0]}px`, top: `${linha.origem[1]}px`, width: `${linha.comprimento}px`, height: `${linha.altura}px`,
        lineHeight: `${linha.altura}px`, fontSize: `${corpo}px`, ...(linha.giro ? { transform: `rotate(${linha.giro}deg)` } : {}) });
      for (let k = 0; k < linha.letras.length;) {   // cada palavra e cada espaço com a largura que têm na página
        const vazio = !linha.letras[k].trim();
        let f = k + 1;
        while (f < linha.letras.length && !linha.letras[f].trim() === vazio) f++;
        const pedaco = linha.letras.slice(k, f).join(""), span = el("span", { texto: pedaco }), natural = larguraDe(pedaco, corpo);
        if (natural != null) span.style.letterSpacing = `${((f < linha.letras.length ? linha.de[f] : linha.ate[f - 1]) - linha.de[k] - natural) / (f - k)}px`;
        nos.set(span.firstChild, { pagina: n, linha: i, letra: k });
        div.append(span);
        k = f;
      }
      p.camada.append(div);
    });
    caixa.append(p.camada);
    medir(n);
  }

  function medir(n) {
    const p = paginas.get(n), caixa = caixas && caixas.get(n);
    if (p?.camada && caixa) p.camada.style.transform = `scale(${parseFloat(caixa.style.width) / Number(caixa.dataset.largura)})`;
  }

  // ---- a seleção
  const entre = (t) => Array.from({ length: t.ate.pagina - t.de.pagina + 1 }, (_, i) => t.de.pagina + i);
  const vazia = (t) => !t || depois(t.de, t.ate) === 0;

  /** [página, linha, de, até]: as letras de cada linha do trecho. */
  function partes(t) {
    const saida = [];
    for (const n of entre(t)) (paginas.get(n)?.linhas || []).forEach((linha, i) => {
      const de = depois({ pagina: n, linha: i, letra: 0 }, t.de) < 0 ? (n === t.de.pagina && i === t.de.linha ? t.de.letra : null) : 0;
      const ate = depois({ pagina: n, linha: i, letra: linha.letras.length }, t.ate) > 0 ? (n === t.ate.pagina && i === t.ate.linha ? t.ate.letra : null) : linha.letras.length;
      if (de != null && ate != null && de < ate) saida.push([n, linha, de, ate]);
    });
    return saida;
  }
  const textoDo = (t) => partes(t).map(([, linha, de, ate]) => linha.letras.slice(de, ate).join("").replace(/\u00ad/g, "")).join("\n");

  function definir(novo) {
    if (novo && novo.ate.pagina - novo.de.pagina >= MAX_PAGINAS) { dizer(recado, `Selecione até ${MAX_PAGINAS} páginas por vez.`); return; }
    trecho = vazia(novo) ? null : novo;
    pintar(); mostrar();
  }

  function pintar() {
    for (const p of paginas.values()) p.marcas?.replaceChildren();
    if (!trecho) return;
    for (const [n, linha, de, ate] of partes(trecho)) {
      for (const [x0, y0, x1, y1] of areasDaLinha(linha, de, ate)) {
        const m = el("div", { class: "marca-selecao" });
        Object.assign(m.style, { left: `${x0}px`, top: `${y0}px`, width: `${x1 - x0}px`, height: `${y1 - y0}px` });
        paginas.get(n).marcas?.append(m);
      }
    }
  }

  function mostrar() {
    const t = trecho ? textoDo(trecho).replace(/\s+/g, " ").trim() : "";
    estadoAtual.textContent = !trecho ? (window.matchMedia("(pointer: coarse)").matches ? "Segure o dedo sobre uma palavra e ajuste as pontas da seleção."
      : "Arraste sobre o texto para selecionar. Dois cliques pegam a palavra; três, a linha.")
      : `Selecionado ${trecho.de.pagina === trecho.ate.pagina ? `na página ${trecho.de.pagina}` : `da página ${trecho.de.pagina} à ${trecho.ate.pagina}`}: `
        + (t.length > RESUMO ? `“${t.slice(0, RESUMO / 2).trim()} … ${t.slice(-RESUMO / 2).trim()}”` : `“${t}”`);
    copiarB.disabled = !t;
    botoes.forEach((b, i) => { b.disabled = !t || !!acoes[i].recusa; });
  }

  const janela = () => (typeof window.getSelection === "function" ? window.getSelection() : null);

  /** O nó e a posição de texto que o navegador entende, para o lugar `p` do trecho. */
  function noDom(p) {
    const div = paginas.get(p.pagina)?.camada?.children[p.linha + 1];
    if (!div) return null;
    let ultimo = null;
    for (const span of div.children) {
      const t = span.firstChild, letras = t ? [...t.data] : [], onde = t && nos.get(t);
      if (!onde) continue;
      if (p.letra < onde.letra + letras.length) return [t, letras.slice(0, p.letra - onde.letra).join("").length];
      ultimo = [t, t.data.length];
    }
    return ultimo;
  }
  function levarAoNavegador(ancora, foco) {
    const s = janela(), a = s && noDom(ancora), b = s && noDom(foco);
    if (a && b) s.setBaseAndExtent(a[0], a[1], b[0], b[1]);
  }

  /** O lugar de uma ponta da seleção do navegador. Nos três cliques ela vem num elemento, e não num texto. */
  function lugar(alvo, i, fim) {
    const posto = (t, k) => { const o = nos.get(t); return o && { ...o, letra: o.letra + [...t.data.slice(0, k)].length }; };
    if (nos.has(alvo)) return posto(alvo, i);
    const w = document.createTreeWalker(rolagem, NodeFilter.SHOW_ALL);
    let x = alvo.childNodes && alvo.childNodes[i];
    if (!x) { x = alvo; while (x && x !== rolagem && !x.nextSibling) x = x.parentNode; x = x === rolagem ? null : x && x.nextSibling; }   // a ponta é o fim do elemento
    if (!x) { if (!fim) return null; x = rolagem; while (x.lastChild) x = x.lastChild; if (nos.has(x)) return posto(x, x.data.length); }
    if (!rolagem.contains(x)) return null;
    w.currentNode = x;
    if (!fim && nos.has(x)) return posto(x, 0);
    let t = fim ? w.previousNode() : w.nextNode();
    while (t && !nos.has(t)) t = fim ? w.previousNode() : w.nextNode();
    return t && posto(t, fim ? t.data.length : 0);
  }

  function doNavegador() {
    quadro = 0;
    const s = janela();
    if (!vivo || puxando || !rolagem || !s || !s.rangeCount || s.isCollapsed) return;
    const r = s.getRangeAt(0);
    if (!r.intersectsNode(rolagem) || !(rolagem.contains(r.startContainer) || rolagem.contains(r.endContainer))) return;   // é de outro lugar da tela
    const de = lugar(r.startContainer, r.startOffset, false), ate = lugar(r.endContainer, r.endOffset, true);
    if (de && ate && depois(de, ate) < 0) definir({ de, ate });
  }
  const aoSelecionar = () => { if (!quadro) quadro = requestAnimationFrame(doNavegador); };

  // ---- o mouse: arrastar é medido pelas caixas das letras, para valer também no vão entre as linhas; dois e três cliques são do navegador
  function noPonto(x, y) {
    let melhor = null, menor = Infinity;
    for (const n of naVista()) {
      const p = paginas.get(n);
      if (!p?.linhas.length) continue;
      const r = caixas.get(n).getBoundingClientRect(), d = Math.max(0, r.left - x, x - r.right) + Math.max(0, r.top - y, y - r.bottom);
      if (d < menor) { menor = d; melhor = [n, r]; }
    }
    if (!melhor) return null;
    const [n, r] = melhor, f = semGiro((x - r.left) / r.width, (y - r.top) / r.height, giro());
    return { pagina: n, ...maisPerto(paginas.get(n).linhas, f.x * Number(caixas.get(n).dataset.largura), f.y * Number(caixas.get(n).dataset.altura)) };
  }

  function apertou(ev) {
    if (ev.button !== 0 || ev.target.closest?.("button, a, input") || !ev.target.closest?.(".pagina-caixa, .pagina-vis")) return;
    if (ev.detail > 1) { soltou(); return; }
    const aqui = noPonto(ev.clientX, ev.clientY);
    if (!aqui) return;
    ev.preventDefault();
    rolagem.focus({ preventScroll: true });
    const ancora = ev.shiftKey && trecho ? (depois(aqui, trecho.de) < 0 ? trecho.ate : trecho.de) : aqui;
    puxando = { ancora, x: ev.clientX, y: ev.clientY };
    janela()?.removeAllRanges();
    puxar();
    document.addEventListener("mousemove", moveu); document.addEventListener("mouseup", soltou);
    relogio = setInterval(rolarNaBorda, 40);
  }
  function moveu(ev) {
    if (!puxando) return;
    if (ev.buttons === 0) { soltou(); return; }   // soltou fora da janela
    puxando.x = ev.clientX; puxando.y = ev.clientY;
    medirNoQuadro();
  }
  /** O mouse avisa várias vezes por quadro da tela, e cada medida refaz as marcas. */
  function medirNoQuadro() {
    if (porMedir) return;
    porMedir = true;
    requestAnimationFrame(() => { if (porMedir && puxando) puxar(); });
  }
  function puxar() {
    porMedir = false;
    const foco = noPonto(puxando.x, puxando.y);
    if (!foco) return;
    puxando.foco = foco;
    definir(depois(puxando.ancora, foco) <= 0 ? { de: puxando.ancora, ate: foco } : { de: foco, ate: puxando.ancora });
  }
  function rolarNaBorda() {
    const t = rolagem.getBoundingClientRect(), passo = (v, a, b) => (v < a + 16 ? Math.max(-40, v - a - 16) : v > b - 16 ? Math.min(40, v - b + 16) : 0);
    const top = passo(puxando.y, t.top, t.top + rolagem.clientHeight), left = passo(puxando.x, t.left, t.left + rolagem.clientWidth);
    if (top || left) { rolagem.scrollBy({ top, left, behavior: "instant" }); medirNoQuadro(); ler(); }
  }
  function soltou() {
    clearInterval(relogio);
    document.removeEventListener("mousemove", moveu); document.removeEventListener("mouseup", soltou);
    if (porMedir && puxando) puxar();
    const p = puxando;
    puxando = null; porMedir = false;
    if (p?.foco && trecho) levarAoNavegador(p.ancora, p.foco);   // Shift com as setas continua daqui
  }

  /** O que o trecho deixou para trás: a linha que não foi localizada não aparece nele, e a pessoa acharia que foi junto. */
  function deFora(t) {
    const ns = partes(t).length > 1 ? entre(t).filter((n) => { const d = paginas.get(n)?.dados; return d && (d.sem_lugar || d.cortado); }) : [];
    return ns.length ? `Atenção: ${ns.length > 1 ? `nas páginas ${ns.slice(0, -1).join(", ")} e ${ns.at(-1)}` : `na página ${ns[0]}`} há texto que não pôde ser localizado e ficou de fora. ` : "";
  }

  // ---- copiar
  const contada = (t) => `Copiado: ${plural([...t].length, "letra", "letras")}. ${deFora(trecho)}`;
  async function levar(t) {
    try { await navigator.clipboard.writeText(t); return true; }
    catch { texto.value = t; resultado.hidden = false; texto.focus(); if (texto.select) texto.select(); return false; }
  }
  async function copiarTrecho() {
    if (!trecho) return;
    resultado.hidden = true;
    const t = textoDo(trecho), dito = contada(t), fora = deFora(trecho);   // antes da espera: o trecho pode mudar nela
    dizer(recado, await levar(t) ? dito : `O navegador não deixou copiar sozinho. O texto está abaixo: use Ctrl+C. ${fora}`);
  }
  function aoCopiar(ev) {
    const foco = document.activeElement;
    if (!trecho || (foco && /^(INPUT|TEXTAREA)$/.test(foco.tagName))) return;
    const s = janela();
    if (s && !s.isCollapsed && !rolagem.contains(s.anchorNode)) return;   // a pessoa selecionou outra coisa na tela
    const t = textoDo(trecho);
    ev.clipboardData.setData("text/plain", t);
    ev.preventDefault();
    dizer(recado, contada(t));
  }

  async function copiarPagina(n) {
    const minha = ++vez;
    inteira.disabled = true; resultado.hidden = true;
    dizer(recado, `Lendo a página ${n}…`);
    let r = null, erro = null;
    try { r = await api("POST", `/api/v1/versoes/${versaoId}/texto`, { pagina: n, area: null }); } catch (e) { erro = e; }
    if (minha !== vez) return;
    reativar(inteira);
    if (erro) { dizer(recado, erro.message); return; }
    if (!r.texto.trim()) { dizer(recado, `A página ${n} não tem texto. Se ela é digitalizada, faça o OCR antes. `,
      ocr && botao("Fazer o OCR", { classe: "secundario pequeno", onclick: ocr })); return; }
    const cortado = r.cortado ? " O texto é muito longo e foi cortado." : "";
    dizer(recado, await levar(r.texto) ? `Copiado da página ${n}: ${plural([...r.texto].length, "letra", "letras")}.${cortado}`
      : `O navegador não deixou copiar sozinho. O texto da página ${n} está abaixo: use Ctrl+C.${cortado}`);
  }

  // ---- agir
  function usar(acao) {
    if (!trecho || acao.recusa) return;
    if (entre(trecho).some((n) => !paginas.get(n) || paginas.get(n).erro)) {
      dizer(recado, "O texto de uma das páginas do trecho ainda não chegou. Espere um instante e tente de novo."); ler(); return; }
    const ps = partes(trecho), areas = [];
    for (const [n, linha, de, ate] of ps) {
      const c = caixas.get(n);
      for (const r of areasDaLinha(linha, de, ate, acao.folga)) {
        const f = emFracoes(r, Number(c.dataset.largura), Number(c.dataset.altura));
        if (f) areas.push({ pagina: n, ...f });
      }
    }
    if (!areas.length) { dizer(recado, "O trecho selecionado está fora da parte visível da página."); return; }
    resultado.hidden = true;
    const resposta = acao.agir(areas);
    if (resposta.recusa) { dizer(recado, resposta.recusa); return; }
    const fora = deFora(trecho);
    limpar();
    dizer(recado, fora, ps.every(([, linha]) => linha.exata) ? null : "Parte do trecho não tem posição exata: a área é aproximada e foi aumentada. ",
      resposta.recado, resposta.botao);
  }

  function limpar() { janela()?.removeAllRanges(); definir(null); }

  // ---- ligar às páginas da tela (elas são refeitas quando uma ferramenta abre)
  const aoRolar = () => { clearTimeout(aoRolar.espera); aoRolar.espera = setTimeout(ler, ESPERA_ROLAGEM); };
  const eventos = [["selectionchange", aoSelecionar], ["copy", aoCopiar]];
  for (const [tipo, f] of eventos) document.addEventListener(tipo, f);
  mostrar();

  return { no, medir, limpar, temTrecho: () => !!trecho,
    /** A página inteira (Ctrl+A). */
    selecionarPagina(n) {
      const l = paginas.get(n)?.linhas || [];
      if (!l.length) return;
      const t = { de: { pagina: n, linha: 0, letra: 0 }, ate: { pagina: n, linha: l.length - 1, letra: l.at(-1).letras.length } };
      levarAoNavegador(t.de, t.ate); definir(t);
    },
    ligar(novas, onde) {
      soltou();
      caixas = novas; rolagem = onde;
      onde.addEventListener("mousedown", apertou);
      onde.addEventListener("scroll", aoRolar, { passive: true });
      for (const n of paginas.keys()) desenharCamada(n);
      if (trecho) pintar();
      ler();
    },
    encerrar() {
      vivo = false; vez++;
      soltou(); clearTimeout(aoRolar.espera);
      for (const [tipo, f] of eventos) document.removeEventListener(tipo, f);
      if (rolagem) { rolagem.removeEventListener("mousedown", apertou); rolagem.removeEventListener("scroll", aoRolar); }
      if (trecho) janela()?.removeAllRanges();
      for (const p of paginas.values()) p.camada?.remove();
      paginas.clear(); trecho = null;
    } };
}
