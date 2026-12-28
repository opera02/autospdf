// Abre um ZIP no próprio navegador: a lista vem do fim do arquivo (o diretório central) e cada arquivo só é descomprimido quando pedido.
// O ZIP é dado hostil: nenhum número escrito nele vale sozinho, o que sai é contado e conferido pelo CRC. Sem DOM aqui.

const MB = 1024 * 1024;
/** `itens`: entradas no ZIP; `arquivos`, `porArquivo` e `total`: o que sai dele; `vezes`, acima de `folga`: quanto um arquivo pode expandir. */
export const LIMITES_ZIP = { itens: 2000, arquivos: 200, porArquivo: 500 * MB, total: 500 * MB, vezes: 200, folga: 20 * MB };
const MAX_DIRETORIO = 8 * MB, LEITURA = 2 * MB, PEDACO = 64 * 1024, JUNTAR = 8 * MB, MAX_NOME = 255;

export class ZipRecusado extends Error {}
const recusar = (motivo) => { throw new ZipRecusado(motivo); };
const DANIFICADO = "o ZIP está danificado ou incompleto.";

export function descompacta() {
  try { return !!new DecompressionStream("deflate-raw"); } catch { return false; }
}

const bytesDe = async (blob, de, ate) => new Uint8Array(await blob.slice(de, ate).arrayBuffer());
const vista = (b) => new DataView(b.buffer, b.byteOffset, b.byteLength);

const TABELA = new Uint32Array(256).map((_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
function somar(crc, b) {
  for (let i = 0; i < b.length; i++) crc = TABELA[(crc ^ b[i]) & 255] ^ (crc >>> 8);
  return crc >>> 0;
}
const fecharCrc = (crc) => (crc ^ 0xffffffff) >>> 0;

// ------------------------------------------------------------------ nomes
// Nome sem a marca de UTF-8: a página de código do Windows em português (bytes 0x80 a 0xFF).
const CP850 = "ÇüéâäàåçêëèïîìÄÅÉæÆôöòûùÿÖÜø£Ø×ƒáíóúñÑªº¿®¬½¼¡«»░▒▓│┤ÁÂÀ©╣║╗╝¢¥┐└┴┬├─┼ãÃ╚╔╩╦╠═╬¤ðÐÊËÈıÍÎÏ┘┌█▄¦Ì▀ÓßÔÒõÕµþÞÚÛÙýÝ¯´"
  + "\u00ad±‗¾¶§÷¸°¨·¹³²■\u00a0";
const cp850 = (b) => Array.from(b, (x) => (x < 128 ? String.fromCharCode(x) : CP850[x - 128])).join("");

function utf8Valido(b) {
  try { return new TextDecoder("utf-8", { fatal: true }).decode(b); } catch { return null; }
}

/** O campo "Unicode Path" (0x7075) só vale se foi escrito para este nome (o CRC dele confere). */
function nomeUnicode(extra, cru) {
  const v = vista(extra);
  for (let p = 0; p + 4 <= extra.length;) {
    const id = v.getUint16(p, true), n = v.getUint16(p + 2, true);
    if (p + 4 + n > extra.length) break;
    if (id === 0x7075 && n > 5 && extra[p + 4] === 1 && v.getUint32(p + 5, true) === fecharCrc(somar(0xffffffff, cru)))
      return new TextDecoder("utf-8").decode(extra.subarray(p + 9, p + 4 + n));
    p += 4 + n;
  }
  return null;
}

// Controle e os que mudam a direção do texto (os mesmos que o servidor troca): "contrato<RLO>fdp.exe" apareceria como "contratoexe.pdf".
const PERIGOSOS = /[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]/;
const PERIGOSOS_TODOS = new RegExp(PERIGOSOS.source, "g");

function recusaDoNome(nome, partes) {
  if (PERIGOSOS.test(nome)) return "o nome tem caractere de controle";
  if (nome.includes("\\")) return "o nome tem barra invertida (\\), que o formato ZIP não usa";
  if (nome.startsWith("/") || /^[a-z]:/i.test(nome)) return "o nome é um caminho absoluto";
  if (partes.includes("..")) return "o caminho tenta sair da pasta (..)";
  if (!partes.length) return "o nome está vazio";
  if (partes.some((x) => x.length > MAX_NOME)) return "o nome é longo demais";
  return "";
}

const DO_SISTEMA = [".ds_store", "thumbs.db", "desktop.ini"];
const doSistema = (partes) => partes.includes("__MACOSX") || DO_SISTEMA.includes((partes.at(-1) || "").toLowerCase());

// ------------------------------------------------------------------ fim do arquivo e diretório central
async function diretorio(blob) {
  const NAO_E = "não é um ZIP, ou está incompleto.";
  const inicio = Math.max(0, blob.size - 22 - 0xffff);
  const b = await bytesDe(blob, inicio, blob.size), v = vista(b);
  let fim = -1;
  for (let i = b.length - 22; i >= 0; i--) {
    if (v.getUint32(i, true) !== 0x06054b50) continue;
    const sobra = b.length - i - 22 - v.getUint16(i + 20, true);
    if (sobra === 0) { fim = i; break; }
    if (sobra > 0 && fim < 0) fim = i;   // há bytes depois do fim: vale se não houver um que feche certo
  }
  if (fim < 0) recusar(NAO_E);
  const itens = v.getUint16(fim + 10, true), tamanho = v.getUint32(fim + 12, true), comeco = v.getUint32(fim + 16, true);
  if (itens === 0xffff || tamanho === 0xffffffff || comeco === 0xffffffff)
    recusar("é um ZIP64 (muito grande ou com itens demais), que esta tela não abre. Extraia no computador e envie os arquivos.");
  if (v.getUint16(fim + 4, true) || v.getUint16(fim + 6, true)) recusar("é um ZIP dividido em partes. Extraia no computador e envie os arquivos.");
  if (comeco + tamanho > inicio + fim) recusar(DANIFICADO);
  if (tamanho > MAX_DIRETORIO) recusar("o ZIP tem itens demais para abrir aqui.");
  return { comeco, bytes: await bytesDe(blob, comeco, comeco + tamanho) };
}

function entradas(bytes, maximo) {
  const v = vista(bytes), lista = [];
  let p = 0, total = 0;
  while (p < bytes.length) {
    if (p + 46 > bytes.length || v.getUint32(p, true) !== 0x02014b50) recusar(DANIFICADO);
    const n = v.getUint16(p + 28, true), e = v.getUint16(p + 30, true), c = v.getUint16(p + 32, true);
    if (p + 46 + n + e + c > bytes.length) recusar(DANIFICADO);
    if (++total <= maximo) lista.push({ marcas: v.getUint16(p + 8, true), metodo: v.getUint16(p + 10, true), crc: v.getUint32(p + 16, true),
      comp: v.getUint32(p + 20, true), tamanho: v.getUint32(p + 24, true), desloc: v.getUint32(p + 42, true),
      cru: bytes.subarray(p + 46, p + 46 + n), extra: bytes.subarray(p + 46 + n, p + 46 + n + e) });
    p += 46 + n + e + c;
  }
  if (total > maximo) recusar(`o ZIP tem ${total.toLocaleString("pt-BR")} itens, e esta tela abre até ${maximo.toLocaleString("pt-BR")}. Extraia no computador.`);
  if (!total) recusar("o ZIP está vazio.");
  return lista;
}

const zip64 = (x) => x.comp === 0xffffffff || x.tamanho === 0xffffffff || x.desloc === 0xffffffff;

/** Dois itens sobre os mesmos bytes é o truque para um ZIP pequeno virar um volume enorme: recusa o arquivo inteiro.
    Anota em cada item até onde os dados dele podem ir. */
function conferirSobreposicao(lista, comecoDoDiretorio) {
  const emOrdem = lista.filter((x) => !zip64(x)).sort((a, b) => a.desloc - b.desloc);
  emOrdem.forEach((x, i) => {
    x.limite = i + 1 < emOrdem.length ? emOrdem[i + 1].desloc : comecoDoDiretorio;
    // o cabeçalho local tem ao menos 30 bytes e o nome; o campo extra dele só é lido na hora de extrair
    if (x.desloc + 30 + x.cru.length + x.comp <= x.limite) return;
    recusar(i + 1 < emOrdem.length ? "o ZIP tem arquivos sobrepostos, um formato usado para travar o computador. Nada foi aberto." : DANIFICADO);
  });
}

/**
 * Lê só o fim e o diretório central. Devolve { itens, ignorados }: cada item tem `caminho`, `nome`, `pastas`, `tamanho` e `motivo`
 * (vazio = pode sair). `recusa(nome, tamanho)` é a regra de quem chama (formato, limite do envio); o que ela recusa não gasta os limites.
 */
export async function listarZip(blob, limites = LIMITES_ZIP, recusa = () => "") {
  const { comeco, bytes } = await diretorio(blob);
  const lista = entradas(bytes, limites.itens);
  conferirSobreposicao(lista, comeco);
  const comDescompactador = descompacta();
  const nomes = lista.map((x) => nomeUnicode(x.extra, x.cru)
    // Mac e Linux gravam UTF-8 sem marcar. Um nome em português gravado em CP850 não forma UTF-8 válido: a letra acentuada fica solta.
    ?? (x.marcas & 0x800 ? new TextDecoder("utf-8").decode(x.cru) : utf8Valido(x.cru) ?? cp850(x.cru)));
  // O Compress-Archive do Windows separa as pastas com "\". Só vale assim quando o ZIP inteiro não tem "/"; misturado, o nome é recusado.
  const doWindows = !nomes.some((n) => n.includes("/"));
  const itens = [];
  let ignorados = 0, quantos = 0, soma = 0;
  for (const [n, x] of lista.entries()) {
    const nome = doWindows ? nomes[n].replaceAll("\\", "/") : nomes[n];
    if (nome.endsWith("/")) continue;   // pasta: só interessa como caminho dos arquivos
    const partes = nome.split("/").filter((s) => s && s !== ".");
    if (doSistema(partes)) { ignorados++; continue; }
    const visivel = partes.map((s) => s.replace(PERIGOSOS_TODOS, "\ufffd"));
    const item = { nome: visivel.at(-1) || "", pastas: visivel.slice(0, -1), caminho: visivel.join("/") || nome.replace(PERIGOSOS_TODOS, "\ufffd"),
      tamanho: x.tamanho, comp: x.comp, crc: x.crc, metodo: x.metodo, desloc: x.desloc, limite: x.limite };
    item.motivo = recusaDoNome(nome, partes)
      || (zip64(x) ? "usa ZIP64, que esta tela não abre"
        : x.marcas & 1 || x.metodo === 99 ? "está protegido por senha"
        : x.metodo !== 0 && x.metodo !== 8 ? `foi compactado de um jeito que esta tela não abre (método ${x.metodo})`
        : /\.zip$/i.test(item.nome) ? "ZIP dentro de ZIP não é aberto"
        : !x.tamanho ? "está vazio"
        : x.metodo === 0 && x.comp !== x.tamanho ? "está danificado"
        : x.metodo === 8 && !comDescompactador ? "este navegador é antigo e não descompacta: atualize-o ou extraia no computador"
        : x.tamanho > limites.porArquivo ? "é grande demais para sair de um ZIP aqui"
        : x.tamanho > Math.max(limites.folga, limites.vezes * x.comp) ? "expande demais ao ser aberto, o que costuma ser um arquivo feito para travar"
        : recusa(item.nome, x.tamanho));
    if (!item.motivo) {
      if (quantos >= limites.arquivos) item.motivo = `saem até ${limites.arquivos} arquivos de um ZIP`;
      else if (soma + x.tamanho > limites.total) item.motivo = `os arquivos somados passam de ${Math.round(limites.total / MB)} MB`;
      else { quantos++; soma += x.tamanho; }
    }
    itens.push(item);
  }
  return { itens, ignorados };
}

/** Pedaços pequenos na entrada: o descompactador nunca tem mais que alguns megabytes por vez para devolver. */
function emPedacos(blob) {
  let pos = 0, lido = new Uint8Array(0), usado = 0;
  return new ReadableStream({ async pull(c) {
    if (usado >= lido.length) {
      if (pos >= blob.size) { c.close(); return; }
      lido = await bytesDe(blob, pos, pos + LEITURA);   // ler do disco de pouco em pouco é lento
      if (!lido.length) throw new Error("leitura vazia");
      pos += lido.length;
      usado = 0;
    }
    c.enqueue(lido.slice(usado, usado + PEDACO));
    usado += PEDACO;
  } });
}

/** Os bytes de um item de `listarZip`, contados um a um e conferidos pelo CRC. */
export async function extrairDoZip(blob, item) {
  const danificado = "o conteúdo está danificado.";
  try {
    const local = await bytesDe(blob, item.desloc, item.desloc + 30);
    if (local.length < 30 || vista(local).getUint32(0, true) !== 0x04034b50) recusar(danificado);
    const inicio = item.desloc + 30 + vista(local).getUint16(26, true) + vista(local).getUint16(28, true);
    if (inicio + item.comp > item.limite) recusar(danificado);
    let fluxo = emPedacos(blob.slice(inicio, inicio + item.comp));
    if (item.metodo === 8) fluxo = fluxo.pipeThrough(new DecompressionStream("deflate-raw"));
    const leitor = fluxo.getReader(), prontos = [];
    let soltos = [], guardado = 0, total = 0, crc = 0xffffffff;
    for (;;) {
      const { done, value } = await leitor.read();
      if (done) break;
      total += value.length;
      if (total > item.tamanho) {   // o tamanho declarado passou pelos limites: o que vem além dele não é aceito
        leitor.cancel().catch(() => {});
        recusar("o conteúdo é maior que o informado no ZIP (tamanho falso).");
      }
      crc = somar(crc, value);
      soltos.push(value);
      guardado += value.length;
      if (guardado >= JUNTAR) { prontos.push(new Blob(soltos)); soltos = []; guardado = 0; }
    }
    if (total !== item.tamanho) recusar("o tamanho não confere com o informado no ZIP.");
    if (fecharCrc(crc) !== item.crc) recusar("o conteúdo está danificado (a conferência não bate).");
    return new Blob([...prontos, ...soltos]);
  } catch (e) {
    if (e instanceof ZipRecusado) throw e;
    throw new ZipRecusado(danificado);
  }
}
