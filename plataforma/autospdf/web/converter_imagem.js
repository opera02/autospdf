// WebP, GIF e BMP viram PNG ou JPEG aqui no navegador; daí em diante são imagens como as outras.

export const ehImagemDoNavegador = (f) => /\.(webp|gif|bmp)$/i.test(f.name) || ["image/webp", "image/gif", "image/bmp"].includes(f.type);

const MAX_LADO = 12000, MAX_PONTOS = 60e6;   // os mesmos de conversoes.py, conferidos antes de o navegador abrir a imagem
const MAX_BYTES = 300 * 1024 * 1024;

/** Formato, tamanho em pontos, transparência e animação, lidos dos bytes. Null se não for WebP, GIF ou BMP. */
export function lerCabecalho(b) {
  const texto = (i, n) => String.fromCharCode(...b.subarray(i, i + n));
  const v = new DataView(b.buffer, b.byteOffset, b.byteLength);
  const u16 = (i) => v.getUint16(i, true), u24 = (i) => b[i] | (b[i + 1] << 8) | (b[i + 2] << 16);
  const dados = (formato, largura, altura, transparente, animada = false) => ({ formato, largura, altura, transparente, animada });
  if (texto(0, 4) === "RIFF" && texto(8, 4) === "WEBP") {
    const tipo = texto(12, 4);
    if (tipo === "VP8 " && b.length >= 30 && texto(23, 3) === "\x9d\x01\x2a") return dados("webp", u16(26) & 0x3fff, u16(28) & 0x3fff, false);
    if (tipo === "VP8L" && b.length >= 25 && b[20] === 0x2f) {
      const x = v.getUint32(21, true);
      return dados("webp", (x & 0x3fff) + 1, ((x >>> 14) & 0x3fff) + 1, !!((x >>> 28) & 1));
    }
    if (tipo === "VP8X" && b.length >= 30) return dados("webp", u24(24) + 1, u24(27) + 1, !!(b[20] & 0x10), !!(b[20] & 0x02));
    return null;
  }
  if (["GIF87a", "GIF89a"].includes(texto(0, 6)) && b.length >= 13) {
    let largura = u16(6), altura = u16(8), quadros = 0;
    const paleta = (marcas) => (marcas & 0x80 ? 3 << ((marcas & 7) + 1) : 0);
    let p = 13 + paleta(b[10]);
    const pularBlocos = () => { while (p < b.length && b[p]) p += b[p] + 1; p++; };
    while (p < b.length && quadros < 2) {
      if (b[p] === 0x21) { p += 2; pularBlocos(); }
      else if (b[p] === 0x2c && p + 10 <= b.length) {
        quadros++;
        largura = Math.max(largura, u16(p + 1) + u16(p + 5));   // o navegador estica a tela para caber o quadro
        altura = Math.max(altura, u16(p + 3) + u16(p + 7));
        p += 11 + paleta(b[p + 9]);
        pularBlocos();
      } else break;
    }
    return quadros ? dados("gif", largura, altura, true, quadros > 1) : null;
  }
  if (texto(0, 2) === "BM" && b.length >= 26) {
    const antigo = v.getUint32(14, true) === 12;
    return dados("bmp", antigo ? u16(18) : v.getInt32(18, true), antigo ? u16(20) : Math.abs(v.getInt32(22, true)), true);
  }
  return null;
}

function conferirPontos(largura, altura) {
  if (!(largura >= 1 && altura >= 1 && largura <= MAX_LADO && altura <= MAX_LADO && largura * altura <= MAX_PONTOS))
    throw new Error(`ela tem pontos demais ou de menos (${largura} × ${altura}). O máximo é ${MAX_LADO.toLocaleString("pt-BR")} de lado e 60 milhões no total.`);
}

/** Devolve { arquivo, aviso }: o mesmo nome, com o conteúdo em JPEG (WebP sem transparência) ou PNG (o resto). */
export async function paraPngOuJpeg(arquivo) {
  if (arquivo.size > MAX_BYTES) throw new Error("o arquivo é grande demais para converter aqui.");
  const info = lerCabecalho(new Uint8Array(await arquivo.arrayBuffer()));
  if (!info) throw new Error("não é uma imagem WebP, GIF ou BMP de verdade, ou está danificada.");
  conferirPontos(info.largura, info.altura);
  if (typeof createImageBitmap !== "function") throw new Error("este navegador não converte esse formato. Atualize-o ou salve a imagem como PNG ou JPEG.");
  let mapa;
  try { mapa = await createImageBitmap(arquivo); }
  catch { throw new Error("o navegador não conseguiu abrir a imagem. Ela pode estar danificada."); }
  const tela = document.createElement("canvas");
  try {
    conferirPontos(mapa.width, mapa.height);
    tela.width = mapa.width; tela.height = mapa.height;
    const desenho = tela.getContext("2d");
    const jpeg = info.formato === "webp" && !info.transparente;
    if (desenho) desenho.drawImage(mapa, 0, 0);
    const saida = desenho && await new Promise((ok) => tela.toBlob(ok, jpeg ? "image/jpeg" : "image/png", jpeg ? 0.95 : undefined));
    if (!saida) throw new Error("ela é grande demais para este navegador converter.");
    return { arquivo: new File([saida], arquivo.name, { type: saida.type }), aviso: info.animada ? "é uma imagem animada: só o primeiro quadro entra no PDF." : "" };
  } finally {
    mapa.close();
    tela.width = tela.height = 0;   // devolve a memória sem esperar o coletor
  }
}
