// Envio de PDF pela tela. O que passa do limite de um pedido vai em partes (ADR 79): cada parte leva o SHA-256 dela, só a que
// falhou é repetida, e quem perde a conexão continua de onde parou.

import { $, api, botao, cookie, el, estado, tamanho } from "./base.js";
import { icone } from "./icones.js";

const TENTATIVAS = 5;
const esperar = (ms) => new Promise((ok) => setTimeout(ok, ms));
const limites = () => (estado.eu && estado.eu.envio) || { max_pedido_bytes: Infinity, max_arquivo_bytes: Infinity };
export const vaiEmPartes = (arq) => arq.size > limites().max_pedido_bytes;

/** Mensagem de recusa para o que não cabe, ou null. Só PDF pode ir em partes. */
export function passaDoLimite(bytes, emPartes) {
  const { max_pedido_bytes: pedido, max_arquivo_bytes: arquivo } = limites();
  if (bytes <= (emPartes ? arquivo : pedido)) return null;
  return `tem ${tamanho(bytes)}, e o limite é ${tamanho(emPartes ? arquivo : pedido)}${!emPartes && arquivo > pedido ? ` (só PDF pode ter até ${tamanho(arquivo)})` : ""}.`;
}

class Desistiu extends Error {}

/** Aviso com o andamento, fora da região viva: o leitor de tela consulta a barra em vez de ouvir cada porcentagem. */
function cartao(nome) {
  const texto = el("p", { "aria-live": "off" });
  const barra = el("div", { class: "barra-progresso", role: "progressbar", "aria-label": `Envio de ${nome}`, "aria-valuemin": "0", "aria-valuemax": "100" }, el("span", { class: "barra-progresso-valor" }));
  const acoes = el("div", { class: "envio-acoes" });
  const c = el("div", { class: "aviso-flutuante aviso-info envio-partes" }, icone("enviar", 16), el("div", { class: "envio-corpo" }, texto, barra, acoes));
  $("#avisos").append(c);
  return {
    remover: () => c.remove(),
    andamento: (feito, frase) => {
      const pct = Math.floor(feito * 100);
      texto.textContent = frase;
      barra.firstChild.style.width = pct + "%";
      barra.setAttribute("aria-valuenow", String(pct)); barra.setAttribute("aria-valuetext", frase);
    },
    botoes: (...b) => acoes.replaceChildren(...b),
    perguntar: (frase) => new Promise((resposta) => {
      texto.textContent = frase;
      texto.setAttribute("role", "alert");
      const responder = (v) => { texto.removeAttribute("role"); resposta(v); };
      const denovo = botao("Continuar o envio", { classe: "primario pequeno", onclick: () => responder(true) });
      acoes.replaceChildren(denovo, botao("Desistir", { classe: "fantasma pequeno", onclick: () => responder(false) }));
      denovo.focus();
    }),
  };
}

/** Uma parte. XMLHttpRequest porque o fetch não informa quanto já saiu. */
function mandarParte(envio, numero, dados, sha256, controle, aoAndar) {
  return new Promise((ok, falha) => {
    const x = new XMLHttpRequest();
    const erro = (mensagem, status, codigo) => { const e = new Error(mensagem); e.status = status; e.codigo = codigo; falha(e); };
    x.open("POST", `/api/v1/envios/${envio.id}/partes/${numero}`);
    x.setRequestHeader("X-CSRF-Token", cookie("autospdf_csrf"));
    x.upload.addEventListener("progress", (ev) => aoAndar(Math.min(ev.loaded, dados.size)));
    x.addEventListener("load", () => {
      if (x.status < 300) return ok();
      let info = null;
      try { info = JSON.parse(x.responseText).erro; } catch { /* resposta de um proxy no caminho */ }
      return erro((info && info.mensagem) || `Falha (${x.status}).`, x.status, info && info.codigo);
    });
    x.addEventListener("error", () => erro("Sem conexão com o servidor.", 0));
    x.addEventListener("abort", () => falha(new Desistiu()));
    controle.parar = () => x.abort();
    const f = new FormData(); f.append("sha256", sha256); f.append("parte", dados, "parte");
    x.send(f);
  });
}

const PASSAGEIROS = new Set(["parte_corrompida", "parte_tamanho", "servidor_ocupado"]);
const passageiro = (e) => !e.status || e.status === 408 || e.status === 429 || e.status >= 500 && e.status !== 507 || PASSAGEIROS.has(e.codigo);

async function comNovaTentativa(fazer, controle) {
  for (let i = 1; ; i++) {
    if (controle.desistiu) throw new Desistiu();
    try { return await fazer(); }
    catch (e) {
      if (e instanceof Desistiu || !passageiro(e) || i >= TENTATIVAS) throw e;
      await esperar(1000 * 2 ** (i - 1));
    }
  }
}

const hex = (b) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");

async function mandarPartes(arq, envio, tela, controle) {
  const { recebidas } = await comNovaTentativa(() => api("GET", `/api/v1/envios/${envio.id}`), controle);
  const prontas = new Set(recebidas.map((r) => r.numero));
  let feito = recebidas.reduce((s, r) => s + r.tamanho, 0);
  const mostrar = (n, parcial) => tela.andamento((feito + parcial) / arq.size, `Enviando “${arq.name}”: ${tamanho(feito + parcial)} de ${tamanho(arq.size)} (parte ${n} de ${envio.partes})`);
  for (let n = 1; n <= envio.partes; n++) {
    if (prontas.has(n)) continue;
    const dados = arq.slice((n - 1) * envio.parte_bytes, n * envio.parte_bytes);
    mostrar(n, 0);
    let sha;
    try { sha = hex(await crypto.subtle.digest("SHA-256", await dados.arrayBuffer())); }
    catch { throw new Error("Não foi possível ler o arquivo no seu computador. Ele foi movido ou alterado?"); }
    await comNovaTentativa(() => mandarParte(envio, n, dados, sha, controle, (b) => mostrar(n, b)), controle);
    feito += dados.size;
  }
}

async function concluir(arq, envio, tela, controle) {
  tela.andamento(1, `Gravando “${arq.name}” no servidor…`);
  tela.botoes();   // a partir daqui o servidor termina sozinho
  let r = await comNovaTentativa(() => api("POST", `/api/v1/envios/${envio.id}/concluir`, {}), controle);
  while (r.estado === "montando") {
    await esperar(2000);
    r = await comNovaTentativa(() => api("GET", `/api/v1/envios/${envio.id}`), controle);
  }
  if (r.estado === "concluido") return r.resultado;
  const e = new Error((r.erro && r.erro.mensagem) || "Não foi possível gravar o arquivo.");
  e.definitivo = r.estado === "falhou";
  throw e;
}

async function enviarEmPartes(arq, { pasta, documentoId }) {
  if (!(window.crypto && crypto.subtle)) throw new Error("Arquivos deste tamanho só podem ser enviados por conexão segura (endereço com https).");
  const envio = await api("POST", "/api/v1/envios", { nome: arq.name, tamanho: arq.size, ...(documentoId ? { documento_id: documentoId } : { pasta }) });
  const tela = cartao(arq.name), controle = { desistiu: false, parar: null };
  const desistir = () => { controle.desistiu = true; if (controle.parar) controle.parar(); };
  const avisarSaida = (ev) => { ev.preventDefault(); };
  window.addEventListener("beforeunload", avisarSaida);
  let terminou = false;
  try {
    for (;;) {
      try {
        tela.botoes(botao("Cancelar envio", { classe: "fantasma pequeno", onclick: desistir }));
        await mandarPartes(arq, envio, tela, controle);
        const r = await concluir(arq, envio, tela, controle);
        terminou = true;
        return r;
      } catch (e) {
        if (e instanceof Desistiu) return null;
        if (e.definitivo || e.status === 401 || e.status === 403 || e.status === 404) throw e;
        if (!(await tela.perguntar(`O envio de “${arq.name}” parou. ${e.message} O que já foi enviado está guardado.`))) return null;
      }
    }
  } finally {
    window.removeEventListener("beforeunload", avisarSaida);
    tela.remover();
    if (!terminou) api("DELETE", `/api/v1/envios/${envio.id}`).catch(() => { /* a limpeza do servidor apaga depois */ });
  }
}

/** Envia um PDF como arquivo novo ou, com `documentoId`, como nova versão. Devolve null se a pessoa desistiu. */
export async function enviarPdf(arq, { pasta = "/", documentoId = null } = {}) {
  const recusa = passaDoLimite(arq.size, true);
  if (recusa) throw new Error(`O arquivo ${recusa}`);
  if (vaiEmPartes(arq)) return enviarEmPartes(arq, { pasta, documentoId });
  const f = new FormData(); f.append("arquivo", arq);
  if (!documentoId) f.append("pasta", pasta);
  return api("POST", documentoId ? `/api/v1/arquivos/${documentoId}/versoes` : "/api/v1/arquivos", f);
}
