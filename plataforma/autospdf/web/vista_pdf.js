// As contas do visualizador: zoom, ajuste à tela, páginas lado a lado, vista girada e o arrastar de um retângulo sobre a página.

import { el } from "./base.js";

export const ZOOM_MINIMO = 0.25, ZOOM_MAXIMO = 4;
const AJUSTE_MINIMO = 0.05;            // para caber, uma planta grande numa tela pequena passa do mínimo de quem escolhe à mão
const PX_POR_PONTO = 96 / 72;          // 100% é o tamanho do papel
const DEGRAUS = [0.25, 0.33, 0.5, 0.67, 0.75, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3, 4];
export const VAO = 12;                 // entre duas páginas lado a lado, como em estilo.css
const LARGURAS = [120, 240, 480, 800, 1200, 1800, 2400];   // as que o servidor desenha

export const limitarZoom = (z) => Math.max(ZOOM_MINIMO, Math.min(ZOOM_MAXIMO, z));

/** "125", "125%" ou "87,5 %"; null se não for uma porcentagem. */
export function lerPorcentagem(texto) {
  const m = /^\s*(\d{1,4}(?:[.,]\d{1,2})?)\s*%?\s*$/.exec(texto);
  return m ? limitarZoom(Number(m[1].replace(",", ".")) / 100) : null;
}

/** O degrau seguinte, para mais (1) ou para menos (-1). */
export function degrauDoZoom(z, sentido) {
  const folga = 0.005;
  return sentido > 0 ? DEGRAUS.find((d) => d > z + folga) ?? ZOOM_MAXIMO : DEGRAUS.findLast((d) => d < z - folga) ?? ZOOM_MINIMO;
}

/**
 * Quanto a página ocupa na tela, sem o giro da vista. `modo`: "livre" usa o zoom; "largura" e "pagina" fazem a página caber;
 * "auto" é o tamanho do papel, ou menos se ele não couber na largura. `area`: { largura, altura } livres, em px.
 */
export function paginaNaTela([largura, altura], { modo, zoom, giro = 0, colunas = 1 }, area) {
  const [l, a] = (giro % 180 ? [altura, largura] : [largura, altura]).map((x) => x * PX_POR_PONTO);
  const naLargura = (area.largura - (colunas - 1) * VAO) / colunas / l;
  let z = zoom;
  if (modo === "auto") z = Math.min(1, naLargura);
  else if (modo === "largura") z = naLargura;
  else if (modo === "pagina") z = Math.min(naLargura, area.altura / a);
  if (modo !== "livre") z = Math.max(AJUSTE_MINIMO, Math.min(ZOOM_MAXIMO, z));
  return { zoom: z, largura: Math.floor(largura * PX_POR_PONTO * z), altura: Math.floor(altura * PX_POR_PONTO * z) };
}

/** [[1], [2, 3], [4, 5]…]: as páginas de cada linha. `capa`: a primeira fica sozinha, como num livro. */
export function linhasDePaginas(total, { dupla, capa }) {
  if (!dupla) return Array.from({ length: total }, (_, i) => [i + 1]);
  const linhas = capa && total ? [[1]] : [];
  for (let n = linhas.length + 1; n <= total; n += 2) linhas.push(n < total ? [n, n + 1] : [n]);
  return linhas;
}

/** Largura da imagem a pedir. Acima de 1.200 px o servidor desenha menos páginas de cada vez: só vale a pena com a página ampliada. */
export function larguraDaImagem(px, densidade = 1) {
  const teto = px > 1000 ? LARGURAS.at(-1) : 1200;
  return Math.min(teto, LARGURAS.find((x) => x >= px * densidade) ?? teto);
}

/** De uma fração da caixa como aparece para a fração da página sem o giro da vista. */
export function semGiro(x, y, giro) {
  return giro === 90 ? { x: y, y: 1 - x } : giro === 180 ? { x: 1 - x, y: 1 - y } : giro === 270 ? { x: 1 - y, y: x } : { x, y };
}

/** Arrastar um retângulo sobre a página. `aoMarcar` recebe { x, y, largura, altura } em frações da página. */
export function arrastarRetangulo(camada, { aceita = () => true, giro = () => 0, aoMarcar }) {
  let inicio = null, rascunho = null;
  const ponto = (ev) => {
    const r = camada.getBoundingClientRect();
    return semGiro(Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)), Math.max(0, Math.min(1, (ev.clientY - r.top) / r.height)), giro());
  };
  const area = (p) => ({ x: Math.min(inicio.x, p.x), y: Math.min(inicio.y, p.y), largura: Math.abs(p.x - inicio.x), altura: Math.abs(p.y - inicio.y) });
  const largar = () => { inicio = null; if (rascunho) rascunho.remove(); rascunho = null; };
  camada.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0 || !aceita(ev)) return;
    ev.preventDefault();
    camada.setPointerCapture(ev.pointerId);
    largar();
    inicio = ponto(ev);
    rascunho = el("div", { class: "area-desenhada rascunho" });
    camada.append(rascunho);
  });
  camada.addEventListener("pointermove", (ev) => {
    if (!inicio) return;
    const a = area(ponto(ev));
    Object.assign(rascunho.style, { left: `${a.x * 100}%`, top: `${a.y * 100}%`, width: `${a.largura * 100}%`, height: `${a.altura * 100}%` });
  });
  camada.addEventListener("pointerup", (ev) => {
    if (!inicio) return;
    const a = area(ponto(ev));
    largar();
    if (a.largura >= 0.005 && a.altura >= 0.003) aoMarcar(a);
  });
  camada.addEventListener("pointercancel", largar);
}
