// Página aberta pelo QR Code no celular (INT-04): sem login; o token do endereço é a credencial e só permite enviar o que a
// sessão aberta no computador pediu: arquivos ou uma assinatura. Nada de terceiros é carregado.

import { enviarEmPartes, podeIrEmPartes } from "./partes.js";
import { MAX_BYTES, TINTAS, bytesDe, exportarRecortado, quadroDeDesenho } from "./quadro.js";

const token = decodeURIComponent(location.pathname.split("/")[2] || "");
const base = `/api/v1/celular/${encodeURIComponent(token)}`;
const $ = (s) => document.querySelector(s);
const ENVIANDO = "Enviando… mantenha esta página aberta.";
const fila = [];
let limites = null;

function texto(el, t) { el.textContent = t; }
function situacao(t, erro = false) { const s = $("#situacao"); texto(s, t); s.className = erro ? "erro" : "ajuda"; }

async function chamar(metodo, caminho, corpo) {
  const json = corpo && !(corpo instanceof FormData);
  const r = await fetch(caminho, { method: metodo, body: json ? JSON.stringify(corpo) : corpo, credentials: "omit", cache: "no-store",
    headers: json ? { "Content-Type": "application/json" } : {} });
  let dados = null;
  try { dados = await r.json(); } catch { dados = null; }
  if (!r.ok) {
    const info = dados && dados.erro, e = new Error((info && info.mensagem) || "Não foi possível falar com o servidor.");
    e.status = r.status; e.codigo = info && info.codigo;
    throw e;
  }
  return dados;
}

const soma = (arquivos) => arquivos.reduce((s, f) => s + f.size, 0);
const pedidoCabe = (arquivos) => soma(arquivos) <= limites.max_mb * 1024 * 1024;

/** O que passa de um pedido vai em partes, com o andamento na tela. Devolve null se a pessoa desistiu. */
async function emPartes(arq, pedido) {
  const caixa = $("#andamento"), barra = $("#andamento-barra"), frase = $("#andamento-texto"), acoes = $("#andamento-acoes");
  const opcao = (rotulo, aoTocar, primario = false) => {
    const b = document.createElement("button");
    b.type = "button"; b.className = `botao-grande ${primario ? "primario" : "secundario"}`; texto(b, rotulo); b.addEventListener("click", aoTocar);
    return b;
  };
  caixa.hidden = false; $("#envio").hidden = true;   // na tela pequena, o andamento e a pergunta ficam à vista
  try {
    return await enviarEmPartes(arq, pedido, { rota: `${base}/envios`, pedir: chamar, tela: {
      andamento: (feito, t) => { texto(frase, t); if (feito === null) barra.removeAttribute("value"); else barra.value = feito; },
      cancelar: (aoCancelar) => acoes.replaceChildren(...(aoCancelar ? [opcao("Cancelar envio", aoCancelar)] : [])),
      perguntar: (t) => new Promise((resposta) => {
        situacao(t, true); texto(frase, "Envio parado.");
        acoes.replaceChildren(opcao("Continuar o envio", () => { situacao(ENVIANDO); resposta(true); }, true), opcao("Desistir", () => resposta(false)));
      }) } });
  } finally { caixa.hidden = true; $("#envio").hidden = false; }
}

function horario(iso) {
  return new Date(iso).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
}

function nomeDasFotos() {
  const d = new Date(), p = (n) => String(n).padStart(2, "0");
  return `Fotos do celular ${p(d.getDate())}-${p(d.getMonth() + 1)}-${d.getFullYear()} ${p(d.getHours())}h${p(d.getMinutes())}`;
}

function desenharFila() {
  const ol = $("#fila");
  ol.replaceChildren();
  fila.forEach((f, i) => {
    const li = document.createElement("li");
    const img = document.createElement("img");
    img.src = URL.createObjectURL(f); img.alt = `Foto ${i + 1}`;
    img.addEventListener("load", () => URL.revokeObjectURL(img.src), { once: true });
    const tirar = document.createElement("button");
    tirar.type = "button"; tirar.className = "tirar"; tirar.setAttribute("aria-label", `Tirar a foto ${i + 1}`); tirar.textContent = "×";
    tirar.addEventListener("click", () => { fila.splice(i, 1); desenharFila(); });
    li.append(img, tirar);
    ol.append(li);
  });
  $("#acoes-fotos").hidden = !fila.length;
  texto($("#enviar-fotos"), fila.length > 1 ? `Enviar ${fila.length} fotos como um PDF` : "Enviar a foto como PDF");
}

function registrar(recebidos) {
  $("#titulo-enviados").hidden = false;
  for (const r of recebidos) {
    const li = document.createElement("li");
    li.textContent = `${r.nome} · ${r.paginas} ${r.paginas === 1 ? "página" : "páginas"}`;
    $("#enviados").prepend(li);
  }
}

async function numPedido(arquivos, nome) {
  const corpo = new FormData();
  for (const f of arquivos) corpo.append("arquivos", f, f.name || "foto.jpg");
  if (nome) corpo.append("nome", nome);
  return (await chamar("POST", `${base}/arquivos`, corpo)).recebidos;
}

/** `nome` só nas fotos, que viram um PDF; cada PDF entra com o nome dele. */
async function mandar(arquivos, nome) {
  if (pedidoCabe(arquivos)) { registrar(await numPedido(arquivos, nome)); return true; }
  if (nome) {
    const r = await emPartes(new Blob(arquivos), { nome, tipo: "imagens", arquivos: arquivos.map((f) => ({ nome: f.name, tamanho: f.size })) });
    if (r) registrar([r]);
    return !!r;
  }
  for (const f of arquivos) {
    if (pedidoCabe([f])) { registrar(await numPedido([f], "")); continue; }
    const r = await emPartes(f, { nome: f.name });
    if (!r) return false;
    registrar([r]);
  }
  return true;
}

async function enviar(arquivos, nome) {
  const botoes = document.querySelectorAll("#envio button, #envio label.botao-grande");
  botoes.forEach((b) => b.setAttribute("aria-disabled", "true"));
  situacao(ENVIANDO);
  try {
    if (!(await mandar(arquivos, nome))) { situacao("Envio cancelado."); return false; }
    situacao("Enviado.");
    const agora = await chamar("GET", base).catch(() => null);   // o prazo pode ter acabado durante o envio
    const restantes = agora ? agora.max_envios - agora.envios : 0;
    if (restantes > 0) situacao(`Enviado. Pode mandar mais (${restantes} ${restantes === 1 ? "envio restante" : "envios restantes"} nesta sessão).`);
    else situacao("Enviado. Para mandar mais, gere outro QR Code no computador.");
    return true;
  } catch (e) {
    situacao(e.message, true);
    return false;
  } finally {
    botoes.forEach((b) => b.removeAttribute("aria-disabled"));
  }
}

$("#fotos").addEventListener("change", (ev) => {
  for (const f of ev.target.files) if (fila.length < (limites ? limites.max_fotos : 30)) fila.push(f);
  ev.target.value = "";
  desenharFila();
});
$("#limpar").addEventListener("click", () => { fila.length = 0; desenharFila(); });
$("#enviar-fotos").addEventListener("click", async () => {
  if (!fila.length) return;
  if (await enviar([...fila], nomeDasFotos())) { fila.length = 0; desenharFila(); }
});
$("#pdfs").addEventListener("change", async (ev) => {
  const arquivos = [...ev.target.files];
  ev.target.value = "";
  if (arquivos.length) await enviar(arquivos, "");
});

// ---- assinatura: o desenho com o dedo (PNG) ou a foto do papel (JPEG). O computador busca e a imagem some do servidor.
const MAX_FOTO = 20 * 1024 * 1024, MAX_PONTOS = 60e6, LADO_FOTO = 1600;
const ENVIADA = "Assinatura enviada. Volte ao computador para conferir e executar.";

function assinar() {
  const canvas = $("#quadro");
  let tinta = TINTAS[0][0], foto = "", mandando = false, vez = 0;
  const arrumar = () => {
    const vazio = quadro.vazio();
    for (const id of ["#enviar-assinatura", "#desfazer", "#limpar-quadro"]) $(id).disabled = vazio;
  };
  const quadro = quadroDeDesenho(canvas, { largura: 600, altura: 300, traco: () => ({ tinta, espessura: 3.2 }), aoMudar: arrumar });
  const largarFoto = () => { vez++; foto = ""; $("#conferir-foto").hidden = true; $("#foto-previa").removeAttribute("src"); };
  async function mandar(imagem) {
    if (mandando || !imagem) return;
    mandando = true;
    situacao(ENVIANDO);
    try {
      await chamar("POST", `${base}/assinatura`, { imagem });
      quadro.limpar(); arrumar(); largarFoto();
      $("#assinatura").hidden = true;
      situacao(ENVIADA);
    } catch (e) {
      situacao(e.message, true);
      if (e.status === 404 || e.status === 409) $("#assinatura").hidden = true;
    } finally { mandando = false; }
  }
  $("#tinta-preta").addEventListener("change", () => { tinta = TINTAS[0][0]; });
  $("#tinta-azul").addEventListener("change", () => { tinta = TINTAS[1][0]; });
  $("#desfazer").addEventListener("click", () => quadro.desfazer());
  $("#limpar-quadro").addEventListener("click", () => { quadro.limpar(); arrumar(); });
  $("#enviar-assinatura").addEventListener("click", () => mandar(quadro.vazio() ? "" : exportarRecortado(canvas)));
  $("#foto-assinatura").addEventListener("change", async (ev) => {
    const arquivo = ev.target.files[0];
    ev.target.value = "";
    if (!arquivo) return;
    largarFoto();
    const minha = vez;
    if (arquivo.size > MAX_FOTO) return situacao("A foto passa de 20 MB. Use uma foto menor.", true);
    try {
      const reduzida = await reduzir(arquivo);
      if (minha !== vez) return;
      foto = reduzida;
      $("#foto-previa").src = foto;
      $("#conferir-foto").hidden = false;
      situacao("Confira a foto e envie.");
    } catch (e) { situacao(e.message, true); }
  });
  $("#enviar-foto").addEventListener("click", () => mandar(foto));
  $("#descartar-foto").addEventListener("click", largarFoto);
  arrumar();
  $("#assinatura").hidden = false;
}

/** A foto é diminuída aqui, antes de subir: JPEG de no máximo 1600 pontos de lado e do tamanho que o servidor aceita. */
async function reduzir(arquivo) {
  const endereco = URL.createObjectURL(arquivo);
  try {
    const img = await new Promise((resolver, rejeitar) => {
      const i = new Image();
      i.addEventListener("load", () => resolver(i), { once: true });
      i.addEventListener("error", () => rejeitar(new Error("Não foi possível ler a foto. Use JPEG ou PNG.")), { once: true });
      i.src = endereco;
    });
    if (img.naturalWidth * img.naturalHeight > MAX_PONTOS) throw new Error("A foto é grande demais para este celular. Use uma foto menor.");
    for (let lado = LADO_FOTO; ; lado = Math.round(lado * 0.8)) {
      const escala = Math.min(1, lado / Math.max(img.naturalWidth, img.naturalHeight)), c = document.createElement("canvas");
      c.width = Math.max(1, Math.round(img.naturalWidth * escala)); c.height = Math.max(1, Math.round(img.naturalHeight * escala));
      const ctx = c.getContext("2d");
      ctx.fillStyle = "white"; ctx.fillRect(0, 0, c.width, c.height);   // o que era transparente viraria preto no JPEG
      ctx.drawImage(img, 0, 0, c.width, c.height);
      const url = c.toDataURL("image/jpeg", 0.85);
      if (bytesDe(url) <= MAX_BYTES || lado < 200) return url;
    }
  } finally { URL.revokeObjectURL(endereco); }
}

(async () => {
  if (!token) { situacao("Endereço incompleto. Leia o QR Code de novo.", true); return; }
  try {
    limites = await chamar("GET", base);
    if (limites.finalidade === "assinatura") {
      texto($("#titulo"), "Assinar pelo celular");
      document.title = "Assinar pelo celular · AutosPDF";
      document.body.classList.add("assinando");
      $("#secao-enviados").hidden = true;
      if (limites.enviada) return situacao("Esta assinatura já foi enviada. Volte ao computador.");
      situacao(`Este QR Code vale até ${horario(limites.expira_em)} e envia uma assinatura só.`);
      return assinar();
    }
    situacao(`Pronto. Este QR Code vale até ${horario(limites.expira_em)}. Até ${podeIrEmPartes() ? limites.max_arquivo_mb : limites.max_mb} MB por envio.`);
    $("#envio").hidden = false;
  } catch (e) {
    situacao(e.message, true);
  }
})();
