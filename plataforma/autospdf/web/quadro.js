// O quadro onde a assinatura é desenhada, no computador e na página do celular, e a saída dele em PNG.
// Só depende de rubrica.js: a página do celular abre sem login e não leva o resto da interface.

import { cortar, sobras } from "./rubrica.js";

export const MAX_BYTES = 512 * 1024;       // o que o servidor aceita numa imagem de assinatura
export const TINTAS = [["#1d1d22", "Preta"], ["#1d3f8f", "Azul"]];

/** Tamanho aproximado, em bytes, do conteúdo de um data URL base64. */
export function bytesDe(url) {
  const b64 = url.slice(url.indexOf(",") + 1);
  return Math.floor((b64.length * 3) / 4) - (b64.endsWith("==") ? 2 : b64.endsWith("=") ? 1 : 0);
}

export const pontosDe = (canvas) => ({ dados: canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height).data, largura: canvas.width, altura: canvas.height });

export function telaCom({ dados, largura, altura }) {
  const c = document.createElement("canvas");
  c.width = largura; c.height = altura;
  c.getContext("2d").putImageData(new ImageData(dados, largura, altura), 0, 0);
  return c;
}

/** Recorta a área desenhada (pontos não transparentes) com uma margem e exporta em PNG que cabe no limite. */
export function exportarRecortado(canvas, margem = 8) {
  const img = pontosDe(canvas), opacos = new Uint8ClampedArray(img.largura * img.altura);
  for (let p = 0; p < opacos.length; p++) opacos[p] = img.dados[p * 4 + 3];
  const caixa = sobras(opacos, img.largura, img.altura, margem);
  return caixa ? exportarNoLimite(telaCom(cortar(img, caixa))) : "";
}

/** PNG que cabe no limite do servidor: se passar, diminui a imagem até caber. */
export function exportarNoLimite(canvas) {
  let url = canvas.toDataURL("image/png");
  while (bytesDe(url) > MAX_BYTES && canvas.width > 80) {
    const menor = document.createElement("canvas");
    menor.width = Math.max(1, Math.round(canvas.width * 0.8)); menor.height = Math.max(1, Math.round(canvas.height * 0.8));
    menor.getContext("2d").drawImage(canvas, 0, 0, menor.width, menor.height);
    canvas = menor; url = canvas.toDataURL("image/png");
  }
  return url;
}

/**
 * Liga o desenho com mouse, caneta ou dedo num canvas de `largura` por `altura` (o CSS o estica na tela). `traco()` diz a cor e a
 * espessura do traço que começa; `aoMudar()` é chamado quando um traço termina ou é desfeito.
 */
export function quadroDeDesenho(canvas, { largura, altura, traco, aoMudar }) {
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = largura * dpr; canvas.height = altura * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.lineCap = "round"; ctx.lineJoin = "round";
  let atual = null, tracos = [];      // cada traço guarda os pontos, a cor e a espessura: desfazer é redesenhar os que ficam
  const ponto = (ev) => {
    const r = canvas.getBoundingClientRect();
    return { x: ((ev.clientX - r.left) * largura) / r.width, y: ((ev.clientY - r.top) * altura) / r.height };
  };
  const meio = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
  /** Desenha o traço até o ponto `i`: o primeiro é um pingo; os outros ligam no anterior, em curva. */
  const tracar = ({ pontos, tinta, espessura }, i) => {
    const pt = pontos[i];
    ctx.strokeStyle = tinta; ctx.fillStyle = tinta; ctx.lineWidth = espessura;
    ctx.beginPath();
    if (i === 0) { ctx.arc(pt.x, pt.y, espessura / 2, 0, Math.PI * 2); ctx.fill(); return; }
    if (i === 1) { ctx.moveTo(pontos[0].x, pontos[0].y); ctx.lineTo(pt.x, pt.y); }
    else {
      const [a, b] = [pontos[i - 2], pontos[i - 1]], m1 = meio(a, b), m2 = meio(b, pt);
      ctx.moveTo(m1.x, m1.y); ctx.quadraticCurveTo(b.x, b.y, m2.x, m2.y);
    }
    ctx.stroke();
  };
  canvas.addEventListener("pointerdown", (ev) => {
    if (atual || (ev.pointerType === "mouse" && ev.button !== 0)) return;   // um segundo dedo não começa outro traço
    ev.preventDefault();
    canvas.setPointerCapture(ev.pointerId);
    atual = { id: ev.pointerId, pontos: [ponto(ev)], ...traco() };
    tracar(atual, 0);
  });
  canvas.addEventListener("pointermove", (ev) => {
    if (!atual || ev.pointerId !== atual.id) return;
    atual.pontos.push(ponto(ev));
    tracar(atual, atual.pontos.length - 1);
  });
  const terminar = (ev) => {
    if (!atual || ev.pointerId !== atual.id) return;
    tracos.push(atual); atual = null;
    aoMudar();
  };
  canvas.addEventListener("pointerup", terminar);
  canvas.addEventListener("pointercancel", terminar);
  return {
    vazio: () => !tracos.length,
    desfazer() {
      if (!tracos.length || atual) return false;
      tracos.pop();
      ctx.clearRect(0, 0, largura, altura);
      for (const t of tracos) t.pontos.forEach((_, i) => tracar(t, i));
      aoMudar();
      return true;
    },
    limpar() { ctx.clearRect(0, 0, largura, altura); tracos = []; atual = null; },
  };
}
