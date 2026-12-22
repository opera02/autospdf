// Página aberta pelo QR Code no celular (INT-04): sem login; o token do endereço é a credencial e só permite enviar
// arquivos para a sessão aberta no computador. Nada de terceiros é carregado.

const token = decodeURIComponent(location.pathname.split("/")[2] || "");
const $ = (s) => document.querySelector(s);
const fila = [];
let limites = null;

function texto(el, t) { el.textContent = t; }
function situacao(t, erro = false) { const s = $("#situacao"); texto(s, t); s.className = erro ? "erro" : "ajuda"; }

async function chamar(metodo, caminho, corpo) {
  const r = await fetch(caminho, { method: metodo, body: corpo, credentials: "omit", cache: "no-store" });
  let dados = null;
  try { dados = await r.json(); } catch { dados = null; }
  if (!r.ok) throw new Error((dados && dados.erro && dados.erro.mensagem) || "Não foi possível falar com o servidor.");
  return dados;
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

async function enviar(arquivos, nome) {
  const corpo = new FormData();
  for (const f of arquivos) corpo.append("arquivos", f, f.name || "foto.jpg");
  if (nome) corpo.append("nome", nome);
  const botoes = document.querySelectorAll("button, label.botao-grande");
  botoes.forEach((b) => b.setAttribute("aria-disabled", "true"));
  situacao("Enviando… mantenha esta página aberta.");
  try {
    const r = await chamar("POST", `/api/v1/celular/${encodeURIComponent(token)}/arquivos`, corpo);
    registrar(r.recebidos);
    situacao(r.restantes > 0 ? `Enviado. Pode mandar mais (${r.restantes} envios restantes nesta sessão).` : "Enviado. Esta sessão chegou ao limite.");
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
  if (await enviar(fila, nomeDasFotos())) { fila.length = 0; desenharFila(); }
});
$("#pdfs").addEventListener("change", async (ev) => {
  const arquivos = [...ev.target.files];
  ev.target.value = "";
  if (arquivos.length) await enviar(arquivos, "");
});

(async () => {
  if (!token) { situacao("Endereço incompleto. Leia o QR Code de novo.", true); return; }
  try {
    limites = await chamar("GET", `/api/v1/celular/${encodeURIComponent(token)}`);
    situacao(`Pronto. Este QR Code vale até ${horario(limites.expira_em)}. Até ${limites.max_mb} MB por envio.`);
    $("#envio").hidden = false;
  } catch (e) {
    situacao(e.message, true);
  }
})();
