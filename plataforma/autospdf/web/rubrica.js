// A imagem da assinatura, ponto a ponto: tirar o papel do fundo, recortar as sobras, trocar a cor da tinta e girar.
// Contas puras, sem tela: `img` é { dados, largura, altura }, com `dados` em RGBA, como o canvas entrega. Nada sai do navegador.

const CLARO = 0.86;        // acima disso, em relação ao papel em volta, é papel
const LIGACAO = 40;        // tinta mais fraca que isto não liga um traço no outro
const BRANCO = 250;        // papel de foto não chega a tanto: metade da imagem assim já veio limpa, ou sem fundo

/** O tom que deixa `parte` dos pontos abaixo dele, num histograma de 256 tons. */
function percentil(hist, total, parte) {
  let soma = 0;
  for (let v = 0; v < 256; v++) { soma += hist[v]; if (soma >= total * parte) return v; }
  return 255;
}

/** O maior (sinal 1) ou o menor (sinal -1) valor em volta de cada ponto, numa direção: `passo` anda na linha ou na coluna. */
function extremo(v, linhas, saltoLinha, n, passo, raio, sinal) {
  const saida = new Float32Array(v.length), fila = new Int32Array(n);
  for (let l = 0; l < linhas; l++) {
    const base = l * saltoLinha;
    let ini = 0, fim = 0;
    for (let k = 0; k < n + raio; k++) {
      if (k < n) {
        while (fim > ini && sinal * v[base + fila[fim - 1] * passo] <= sinal * v[base + k * passo]) fim--;
        fila[fim++] = k;
      }
      const c = k - raio;
      if (c < 0) continue;
      if (fila[ini] < c - raio) ini++;
      saida[base + c * passo] = v[base + fila[ini] * passo];
    }
  }
  return saida;
}

/** O papel sem os traços: tudo o que é escuro e mais fino que `raio` some, e sombra, mancha e amarelado ficam como estão. */
function papel(v, largura, altura, raio) {
  for (const sinal of [1, -1]) {
    v = extremo(v, altura, largura, largura, 1, raio, sinal);
    v = extremo(v, largura, 1, altura, largura, raio, sinal);
  }
  return v;
}

/** Média de cada ponto com os oito em volta, para o grão do papel não virar tinta. */
function suave(v, largura, altura) {
  const saida = new Float32Array(v.length);
  for (let y = 0; y < altura; y++) for (let x = 0; x < largura; x++) {
    let soma = 0, n = 0;
    for (let b = Math.max(0, y - 1); b <= Math.min(altura - 1, y + 1); b++)
      for (let a = Math.max(0, x - 1); a <= Math.min(largura - 1, x + 1); a++) { soma += v[b * largura + a]; n++; }
    saida[y * largura + x] = soma / n;
  }
  return saida;
}

/** Quanto de tinta há em cada ponto, de 0 (papel) a 255. O que já é transparente conta como papel branco. */
export function tinta({ dados, largura, altura }) {
  const brilho = new Float32Array(largura * altura), hist = new Uint32Array(256);
  let brancos = 0;
  for (let p = 0; p < brilho.length; p++) {
    const i = p * 4, a = dados[i + 3] / 255;
    brilho[p] = Math.max(1, (0.299 * dados[i] + 0.587 * dados[i + 1] + 0.114 * dados[i + 2]) * a + 255 * (1 - a));
    if (brilho[p] >= BRANCO) brancos++;
  }
  const liso = suave(brilho, largura, altura), fundo = papel(liso, largura, altura, Math.max(10, Math.round(Math.max(largura, altura) / 28)));
  for (let p = 0; p < brilho.length; p++) hist[Math.round(Math.min(1, liso[p] / fundo[p]) * 255)]++;
  // A caneta clara também precisa sair firme: cheio é o tom do traço desta imagem, não o preto.
  let escuros = 0;
  for (let t = 0; t < CLARO * 255; t++) escuros += hist[t];
  const cheio = Math.min(CLARO - 0.15, percentil(hist, escuros, 0.4) / 255 + 0.05), forca = (x) => Math.max(0, ((CLARO - x) / (CLARO - cheio)) * 255);
  const mapa = new Uint8ClampedArray(largura * altura);
  // O ponto sozinho dá a borda nítida; a média em volta confirma que ali passou a caneta, e não um grão ou a beira de uma sombra.
  for (let p = 0; p < mapa.length; p++) mapa[p] = Math.min(dados[p * 4 + 3], forca(brilho[p] / fundo[p]), 2 * forca(liso[p] / fundo[p]));
  return semSujeira(mapa, largura, altura, brancos < brilho.length / 2);
}

/**
 * Tira os pontinhos soltos do papel e, na foto, o que não é da caneta e encosta na borda: a mancha cheia e grossa (a mesa, o dedo) e o bico
 * de uma sombra. Na imagem que já veio limpa, o que encosta na borda é traço, porque a assinatura foi recortada rente.
 */
function semSujeira(mapa, largura, altura, foto) {
  const grupo = new Int32Array(mapa.length), fila = new Int32Array(mapa.length), grupos = [];
  for (let p = 0; p < mapa.length; p++) {
    if (mapa[p] < LIGACAO || grupo[p]) continue;
    const g = grupos.length + 1;
    let ini = 0, fim = 0, x0 = largura, x1 = 0, y0 = altura, y1 = 0;
    fila[fim++] = p; grupo[p] = g;
    while (ini < fim) {
      const q = fila[ini++], x = q % largura, y = (q - x) / largura;
      if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
      for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
        const a = x + dx, b = y + dy;
        if (a < 0 || b < 0 || a >= largura || b >= altura) continue;
        const r = b * largura + a;
        if (mapa[r] >= LIGACAO && !grupo[r]) { grupo[r] = g; fila[fim++] = r; }
      }
    }
    const area = (x1 - x0 + 1) * (y1 - y0 + 1), borda = foto && (x0 === 0 || y0 === 0 || x1 === largura - 1 || y1 === altura - 1);
    let contorno = 0;
    for (let k = 0; k < fim; k++) {
      const q = fila[k], x = q % largura;
      if (x === 0 || x === largura - 1 || grupo[q - 1] !== g || grupo[q + 1] !== g || grupo[q - largura] !== g || grupo[q + largura] !== g) contorno++;
    }
    grupos.push({ pontos: fim, espessura: (2 * fim) / contorno, cheio: borda && fim > 0.45 * area && fim > 0.004 * mapa.length, ponta: borda && fim > 0.3 * area });
  }
  const traco = grupos.filter((g) => !g.cheio).reduce((m, g) => (g.pontos > m.pontos ? g : m), { pontos: 0, espessura: 0 });
  const maior = traco.pontos, minimo = Math.max(4, maior * 0.002);
  const mancha = (g) => g.cheio && maior >= 30 && g.espessura > 1.5 * traco.espessura, bico = (g) => g.ponta && !g.cheio && g.pontos < 0.2 * maior;
  const fora = grupos.map((g) => mancha(g) || bico(g) || g.pontos < minimo);
  for (let p = 0; p < mapa.length; p++) if (grupo[p] ? fora[grupo[p] - 1] : mapa[p] > 0 && !pertoDeTraco(p)) mapa[p] = 0;
  return mapa;
  function pertoDeTraco(p) {      // a borda macia do traço fica; o cinza solto no papel sai
    const x = p % largura, y = (p - x) / largura;
    for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
      const a = x + dx, b = y + dy;
      if (a >= 0 && b >= 0 && a < largura && b < altura) { const g = grupo[b * largura + a]; if (g && !fora[g - 1]) return true; }
    }
    return false;
  }
}

/** Retângulo { x, y, largura, altura } do que tem tinta, com margem; null se não houver nada. */
export function sobras(mapa, largura, altura, margem = 6) {
  let x0 = largura, y0 = altura, x1 = -1, y1 = -1;
  for (let y = 0; y < altura; y++) for (let x = 0; x < largura; x++) if (mapa[y * largura + x] >= 24) {
    if (x < x0) x0 = x; if (x > x1) x1 = x;
    if (y < y0) y0 = y; if (y > y1) y1 = y;
  }
  if (x1 < 0) return null;
  x0 = Math.max(0, x0 - margem); y0 = Math.max(0, y0 - margem);
  return { x: x0, y: y0, largura: Math.min(largura, x1 + margem + 1) - x0, altura: Math.min(altura, y1 + margem + 1) - y0 };
}

export function cortar({ dados, largura }, r) {
  const novo = new Uint8ClampedArray(r.largura * r.altura * 4);
  for (let y = 0; y < r.altura; y++) novo.set(dados.subarray(((y + r.y) * largura + r.x) * 4, ((y + r.y) * largura + r.x + r.largura) * 4), y * r.largura * 4);
  return { dados: novo, largura: r.largura, altura: r.altura };
}

/** Um quarto de volta para a direita, `voltas` vezes. */
export function girar(img, voltas) {
  for (let v = ((voltas % 4) + 4) % 4; v > 0; v--) {
    const { dados, largura, altura } = img, novo = new Uint8ClampedArray(dados.length);
    for (let y = 0; y < altura; y++) for (let x = 0; x < largura; x++) {
      const de = (y * largura + x) * 4, para = (x * altura + (altura - 1 - y)) * 4;
      for (let c = 0; c < 4; c++) novo[para + c] = dados[de + c];
    }
    img = { dados: novo, largura: altura, altura: largura };
  }
  return img;
}

const rgb = (cor) => [1, 3, 5].map((i) => parseInt(cor.slice(i, i + 2), 16));

/** Aplica o que a pessoa escolheu. `cor`: "#rrggbb", ou "" para a da caneta. Devolve null quando não sobra traço nenhum. */
export function preparar(img, { fundo = true, recortar = true, cor = "", voltas = 0 } = {}) {
  const mapa = fundo || recortar || cor ? tinta(img) : null, nova = cor ? rgb(cor) : null;
  const caixa = mapa && sobras(mapa, img.largura, img.altura);
  if (mapa && !caixa) return null;
  const dados = new Uint8ClampedArray(img.dados);
  if (fundo || nova) for (let p = 0; p < mapa.length; p++) {
    const i = p * 4;
    for (let c = 0; nova && c < 3; c++) dados[i + c] = fundo ? nova[c] : 255 + ((nova[c] - 255) * mapa[p]) / 255;   // com o papel, ele fica branco
    if (fundo) dados[i + 3] = mapa[p];
  }
  let pronta = { dados, largura: img.largura, altura: img.altura };
  if (recortar) pronta = cortar(pronta, caixa);
  return girar(pronta, voltas);
}

// Letras cursivas que os aparelhos costumam trazer. As quatro primeiras, nesta ordem, são a que a plataforma já usava.
export const LETRAS = ["Segoe Script", "Lucida Handwriting", "Brush Script MT", "Apple Chancery", "Ink Free", "Bradley Hand ITC", "Monotype Corsiva",
  "Gabriola", "Snell Roundhand", "Savoye LET", "Dancing Script", "Caveat"];

/** As letras de `LETRAS` que o aparelho tem: a que falta cai na fonte de controle e mede igual a ela. `medir(fonte)` devolve a largura de um texto. */
export function letrasDoAparelho(medir, maximo = 6) {
  const controles = ["monospace", "serif"].map((c) => [c, medir(`72px ${c}`)]);
  return LETRAS.filter((nome) => controles.some(([c, largura]) => medir(`72px "${nome}", ${c}`) !== largura)).slice(0, maximo);
}

/** As iniciais de um nome, para a rubrica: “Maria da Silva e Souza” vira “MSS”. */
export function iniciais(nome) {
  return nome.trim().split(/[\s-]+/).filter((x) => /^\p{L}/u.test(x) && !/^(d[aeo]s?|e|del|di|du|von|van)$/i.test(x)).map((x) => [...x][0].toLocaleUpperCase("pt-BR")).join("");
}
