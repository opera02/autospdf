// Campo de parâmetro do tipo "imagem" (assinatura visual), à moda da ferramenta de assinatura do Stirling-PDF:
// abas "Desenhar" (tela de desenho), "Enviar imagem" (PNG/JPEG) e "Digitar" (nome em letra cursiva).
// O valor é um data URL PNG/JPEG. É sigiloso: fica só na memória desta página (nunca em localStorage)
// e é apagado depois do envio. Tudo com addEventListener (sem handlers inline, compatível com a CSP).

import { app, botao, el } from "./base.js";
import { icone } from "./icones.js";

const MAX_BYTES = 512 * 1024;
const MAX_PX = 2000;
const TIPOS = ["image/png", "image/jpeg"];
const LARGURA = 600, ALTURA = 200;
const TINTAS = [["#1d1d22", "Preta"], ["#1d3f8f", "Azul"]];
const FONTE_CURSIVA = '"Segoe Script", "Lucida Handwriting", "Brush Script MT", "Apple Chancery", cursive';

let contador = 0;

/** Tamanho aproximado, em bytes, do conteúdo de um data URL base64. */
function bytesDe(url) {
  const b64 = url.slice(url.indexOf(",") + 1);
  return Math.floor((b64.length * 3) / 4) - (b64.endsWith("==") ? 2 : b64.endsWith("=") ? 1 : 0);
}

function medirImagem(url) {
  return new Promise((resolver, rejeitar) => {
    const img = new Image();
    img.addEventListener("load", () => resolver({ largura: img.naturalWidth, altura: img.naturalHeight }), { once: true });
    img.addEventListener("error", () => rejeitar(new Error("Não foi possível ler a imagem.")), { once: true });
    img.src = url;
  });
}

/** Recorta a área desenhada (pixels não transparentes) com uma margem e exporta em PNG. */
function exportarRecortado(canvas, margem = 8) {
  const ctx = canvas.getContext("2d");
  const { width: w, height: h } = canvas;
  const dados = ctx.getImageData(0, 0, w, h).data;
  let x0 = w, y0 = h, x1 = -1, y1 = -1;
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      if (dados[(y * w + x) * 4 + 3] > 8) {
        if (x < x0) x0 = x; if (x > x1) x1 = x;
        if (y < y0) y0 = y; if (y > y1) y1 = y;
      }
    }
  }
  if (x1 < 0) return "";
  x0 = Math.max(0, x0 - margem); y0 = Math.max(0, y0 - margem);
  x1 = Math.min(w - 1, x1 + margem); y1 = Math.min(h - 1, y1 + margem);
  const corte = document.createElement("canvas");
  corte.width = x1 - x0 + 1; corte.height = y1 - y0 + 1;
  corte.getContext("2d").drawImage(canvas, x0, y0, corte.width, corte.height, 0, 0, corte.width, corte.height);
  return corte.toDataURL("image/png");
}

// Com `soEnviar` (adicionar imagem, marca d'água com imagem) fica só a aba de envio: desenhar ou digitar não faz sentido.
app.campoImagemAssinatura = (p, id, { soEnviar = false } = {}) => {
  const n = ++contador;
  const valores = { desenhar: "", enviar: "", digitar: "" };
  let abaAtiva = soEnviar ? "enviar" : "desenhar";
  const status = el("p", { class: "erro", role: "alert" });
  const previaImg = el("img", { class: "previa-assinatura-img", alt: "Prévia da assinatura" });
  const previaInfo = el("span", { class: "sutil" });
  const previa = el("div", { class: "previa-assinatura", hidden: true }, el("span", { class: "rotulo-previa", texto: "Prévia" }), previaImg, previaInfo);

  const atualizarPrevia = async () => {
    const v = valores[abaAtiva];
    if (!v) { previa.hidden = true; previaImg.removeAttribute("src"); app.previaAssinatura = null; avisarMudanca(); return; }
    previaImg.src = v;
    previa.hidden = false;
    try {
      const m = await medirImagem(v);
      if (valores[abaAtiva] !== v) return;
      previaInfo.textContent = `${m.largura} × ${m.altura} px · ${Math.max(1, Math.round(bytesDe(v) / 1024))} KB`;
      app.previaAssinatura = { url: v, proporcao: m.largura / m.altura };
    } catch { previaInfo.textContent = ""; app.previaAssinatura = { url: v, proporcao: 3 }; }
    avisarMudanca();
  };
  const avisarMudanca = () => { if (app.desenharSobreposicoes) app.desenharSobreposicoes(); };

  // ---- aba Desenhar
  const canvas = el("canvas", { class: "tela-assinatura", tabindex: "0", role: "img",
    "aria-label": "Área de desenho da assinatura. Use o mouse, a caneta ou o dedo. Sem mouse, use as abas Enviar ou Digitar." });
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = LARGURA * dpr; canvas.height = ALTURA * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.lineCap = "round"; ctx.lineJoin = "round"; ctx.lineWidth = 2.6;
  let tinta = TINTAS[0][0];
  let tracando = false, pontos = [];
  const ponto = (ev) => {
    const r = canvas.getBoundingClientRect();
    return { x: ((ev.clientX - r.left) * LARGURA) / r.width, y: ((ev.clientY - r.top) * ALTURA) / r.height };
  };
  const meio = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
  canvas.addEventListener("pointerdown", (ev) => {
    if (ev.pointerType === "mouse" && ev.button !== 0) return;
    ev.preventDefault();
    canvas.setPointerCapture(ev.pointerId);
    tracando = true;
    const p0 = ponto(ev);
    pontos = [p0];
    ctx.strokeStyle = tinta; ctx.fillStyle = tinta;
    ctx.beginPath(); ctx.arc(p0.x, p0.y, ctx.lineWidth / 2, 0, Math.PI * 2); ctx.fill();
  });
  canvas.addEventListener("pointermove", (ev) => {
    if (!tracando) return;
    const pt = ponto(ev);
    pontos.push(pt);
    ctx.beginPath();
    if (pontos.length < 3) { const a = pontos[pontos.length - 2]; ctx.moveTo(a.x, a.y); ctx.lineTo(pt.x, pt.y); }
    else {
      const [a, b, c] = pontos.slice(-3);
      const m1 = meio(a, b), m2 = meio(b, c);
      ctx.moveTo(m1.x, m1.y); ctx.quadraticCurveTo(b.x, b.y, m2.x, m2.y);
    }
    ctx.stroke();
  });
  const terminar = () => {
    if (!tracando) return;
    tracando = false; pontos = [];
    valores.desenhar = exportarRecortado(canvas);
    status.textContent = "";
    atualizarPrevia();
  };
  canvas.addEventListener("pointerup", terminar);
  canvas.addEventListener("pointercancel", terminar);
  const limparTela = () => { ctx.clearRect(0, 0, LARGURA, ALTURA); valores.desenhar = ""; };

  const cores = el("div", { class: "segmentado", role: "radiogroup", "aria-label": "Cor da tinta" });
  TINTAS.forEach(([cor, rotulo], i) => {
    const r = el("input", { type: "radio", name: `tinta-${n}`, value: cor, id: `tinta-${n}-${i}` });
    r.checked = i === 0;
    r.addEventListener("change", () => { tinta = cor; });
    const amostra = el("span", { class: "amostra-tinta", "aria-hidden": "true" });
    amostra.style.background = cor;
    cores.append(el("label", { class: "segmento", for: r.id }, r, amostra, el("span", { texto: rotulo })));
  });
  const painelDesenhar = el("div", { class: "aba-painel", role: "tabpanel", id: `aba-desenhar-${n}`, "aria-labelledby": `tab-desenhar-${n}` },
    canvas,
    el("div", { class: "linha-botoes" }, cores,
      botao("Limpar", { icone: "lixeira", classe: "fantasma pequeno", onclick: () => { limparTela(); atualizarPrevia(); canvas.focus(); } })),
    el("p", { class: "ajuda", texto: "Desenhe com o mouse, a caneta ou o dedo. A área vazia em volta é recortada." }));

  // ---- aba Enviar imagem
  const arquivo = el("input", { type: "file", accept: "image/png,image/jpeg", id: `imagem-assinatura-${n}` });
  arquivo.addEventListener("change", async () => {
    status.textContent = "";
    valores.enviar = "";
    const f = arquivo.files[0];
    if (!f) { atualizarPrevia(); return; }
    const falhar = (msg) => { status.textContent = msg; arquivo.value = ""; atualizarPrevia(); };
    if (!TIPOS.includes(f.type)) return falhar("Use uma imagem PNG ou JPEG.");
    if (f.size > MAX_BYTES) return falhar("A imagem passa de 512 KB. Reduza o tamanho e tente de novo.");
    let url;
    try {
      url = await new Promise((resolver, rejeitar) => {
        const leitor = new FileReader();
        leitor.addEventListener("load", () => resolver(String(leitor.result)), { once: true });
        leitor.addEventListener("error", () => rejeitar(new Error("Não foi possível ler o arquivo.")), { once: true });
        leitor.readAsDataURL(f);
      });
      const m = await medirImagem(url);
      if (m.largura > MAX_PX || m.altura > MAX_PX) return falhar(`A imagem tem ${m.largura} × ${m.altura} px; o máximo é ${MAX_PX} × ${MAX_PX} px.`);
    } catch (e) { return falhar(e.message); }
    valores.enviar = url;
    atualizarPrevia();
  });
  const painelEnviar = el("div", { class: "aba-painel", role: "tabpanel", id: `aba-enviar-${n}`, "aria-labelledby": `tab-enviar-${n}`, hidden: true },
    el("label", { class: "campo", for: arquivo.id }, el("span", { class: "rotulo", texto: soEnviar ? "Arquivo da imagem (PNG ou JPEG)" : "Imagem da assinatura (PNG ou JPEG)" }), arquivo),
    el("p", { class: "ajuda", hidden: soEnviar, texto: "Até 512 KB e 2000 × 2000 px. Prefira PNG com fundo transparente." }));

  // ---- aba Digitar (alternativa acessível ao desenho)
  const texto = el("input", { type: "text", id: `nome-assinatura-${n}`, maxlength: "60", autocomplete: "off", spellcheck: "false", placeholder: "Seu nome" });
  let espera = null;
  texto.addEventListener("input", () => {
    clearTimeout(espera);
    espera = setTimeout(() => {
      const t = texto.value.trim();
      if (!t) { valores.digitar = ""; atualizarPrevia(); return; }
      const c = document.createElement("canvas");
      const cx = c.getContext("2d");
      const fonte = `italic 56px ${FONTE_CURSIVA}`;
      cx.font = fonte;
      const largura = Math.min(MAX_PX, Math.ceil(cx.measureText(t).width) + 24);
      c.width = largura; c.height = 90;
      cx.font = fonte; cx.fillStyle = tinta; cx.textBaseline = "middle";
      cx.fillText(t, 12, 47);
      valores.digitar = exportarRecortado(c, 6);
      atualizarPrevia();
    }, 200);
  });
  const painelDigitar = el("div", { class: "aba-painel", role: "tabpanel", id: `aba-digitar-${n}`, "aria-labelledby": `tab-digitar-${n}`, hidden: true },
    el("label", { class: "campo", for: texto.id }, el("span", { class: "rotulo", texto: "Nome como assinatura" }), texto),
    el("p", { class: "ajuda", texto: "O nome é desenhado em letra cursiva, na cor da tinta escolhida na aba Desenhar." }));

  // ---- abas
  const paineis = { desenhar: painelDesenhar, enviar: painelEnviar, digitar: painelDigitar };
  const abas = el("div", { class: "abas-assinatura", role: "tablist", "aria-label": p.rotulo });
  const ordem = soEnviar ? [["enviar", "Enviar", "enviar"]] : [["desenhar", "Desenhar", "editar"], ["enviar", "Enviar", "enviar"], ["digitar", "Digitar", "renomear"]];
  if (soEnviar) abas.hidden = true;
  const botoesAba = ordem.map(([chave, rotulo, ic]) => {
    const b = el("button", { type: "button", role: "tab", class: "aba-assinatura", id: `tab-${chave}-${n}`, "aria-controls": `aba-${chave}-${n}`,
      "aria-selected": chave === abaAtiva ? "true" : "false", tabindex: chave === abaAtiva ? "0" : "-1" }, icone(ic, 15), el("span", { texto: rotulo }));
    b.addEventListener("click", () => ativar(chave));
    return b;
  });
  const ativar = (chave, focar = false) => {
    abaAtiva = chave;
    botoesAba.forEach((b, i) => {
      const on = ordem[i][0] === chave;
      b.setAttribute("aria-selected", on ? "true" : "false"); b.tabIndex = on ? 0 : -1;
      if (on && focar) b.focus();
    });
    for (const [k, painel] of Object.entries(paineis)) painel.hidden = k !== chave;
    status.textContent = "";
    atualizarPrevia();
  };
  abas.addEventListener("keydown", (ev) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(ev.key)) return;
    ev.preventDefault();
    const i = ordem.findIndex(([k]) => k === abaAtiva);
    const j = ev.key === "Home" ? 0 : ev.key === "End" ? ordem.length - 1 : (i + (ev.key === "ArrowRight" ? 1 : -1) + ordem.length) % ordem.length;
    ativar(ordem[j][0], true);
  });
  abas.append(...botoesAba);
  if (soEnviar) ativar("enviar");

  const campo = el("div", { class: "campo campo-assinatura" },
    el("span", { class: "rotulo" }, p.rotulo, p.obrigatorio ? el("span", { class: "obrigatorio", texto: " *", title: "Obrigatório" }) : null),
    abas, painelDesenhar, painelEnviar, painelDigitar, status, previa,
    p.ajuda ? el("span", { class: "ajuda", texto: p.ajuda }) : null);

  campo.limparSigilo = () => {
    limparTela();
    arquivo.value = "";
    texto.value = "";
    valores.enviar = ""; valores.digitar = "";
    status.textContent = "";
    atualizarPrevia();
  };

  const ler = () => {
    const v = valores[abaAtiva];
    if (!v) {
      if (p.obrigatorio) throw new Error(soEnviar ? "Escolha uma imagem PNG ou JPEG." : "Desenhe a assinatura, envie uma imagem ou digite o nome.");
      return undefined;
    }
    if (bytesDe(v) > MAX_BYTES) throw new Error(soEnviar ? "A imagem passa de 512 KB." : "A imagem da assinatura passa de 512 KB.");
    return v;
  };
  return { campo, ler };
};
