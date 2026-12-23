// Página aberta pelo QR Code no celular (INT-04): sem login; o token do endereço é a credencial e só permite enviar
// arquivos para a sessão aberta no computador. Nada de terceiros é carregado.

import { enviarEmPartes, podeIrEmPartes } from "./partes.js";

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

(async () => {
  if (!token) { situacao("Endereço incompleto. Leia o QR Code de novo.", true); return; }
  try {
    limites = await chamar("GET", base);
    situacao(`Pronto. Este QR Code vale até ${horario(limites.expira_em)}. Até ${podeIrEmPartes() ? limites.max_arquivo_mb : limites.max_mb} MB por envio.`);
    $("#envio").hidden = false;
  } catch (e) {
    situacao(e.message, true);
  }
})();
