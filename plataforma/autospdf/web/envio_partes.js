// Envio de arquivos pela tela: num pedido só ou, acima do limite dele, em partes (partes.js).

import { $, api, botao, cookie, el, estado, pedirAceite, tamanho } from "./base.js";
import { icone } from "./icones.js";
import { enviarEmPartes } from "./partes.js";

const limites = () => (estado.eu && estado.eu.envio) || { max_pedido_bytes: Infinity, max_arquivo_bytes: Infinity };
export const vaiEmPartes = (arq) => arq.size > limites().max_pedido_bytes;

/** Mensagem de recusa para o que não cabe, ou null. */
export function passaDoLimite(bytes, emPartes) {
  const { max_pedido_bytes: pedido, max_arquivo_bytes: arquivo } = limites();
  if (bytes <= (emPartes ? arquivo : pedido)) return null;
  return `tem ${tamanho(bytes)}, e o limite é ${tamanho(emPartes ? arquivo : pedido)}${!emPartes && arquivo > pedido ? ` (um PDF pode ter até ${tamanho(arquivo)}; documentos do Office e imagens também podem passar de ${tamanho(pedido)})` : ""}.`;
}

/** Aviso com o andamento, fora da região viva: o leitor de tela consulta a barra em vez de ouvir cada porcentagem. */
export function cartao(rotulo) {
  const texto = el("p", { "aria-live": "off" });
  const barra = el("div", { class: "barra-progresso", role: "progressbar", "aria-label": rotulo, "aria-valuemin": "0", "aria-valuemax": "100" }, el("span", { class: "barra-progresso-valor" }));
  const acoes = el("div", { class: "envio-acoes" });
  const c = el("div", { class: "aviso-flutuante aviso-info envio-partes" }, icone("enviar", 16), el("div", { class: "envio-corpo" }, texto, barra, acoes));
  $("#avisos").append(c);
  return {
    remover: () => c.remove(),
    /** `feito`: de 0 a 1, ou null quando não se sabe o total. */
    andamento: (feito, frase) => {
      texto.textContent = frase;
      barra.classList.toggle("indeterminada", feito === null);
      if (feito === null) {
        barra.firstChild.style.width = "";
        barra.removeAttribute("aria-valuenow"); barra.setAttribute("aria-valuetext", frase);
        return;
      }
      const pct = Math.floor(feito * 100);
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

async function emPartes(arq, pedido) {
  const c = cartao(`Envio de ${pedido.nome}`);
  const cancelar = (aoCancelar) => c.botoes(...(aoCancelar ? [botao("Cancelar envio", { classe: "fantasma pequeno", onclick: aoCancelar })] : []));
  try {
    return await enviarEmPartes(arq, pedido, { rota: "/api/v1/envios", pedir: api, cabecalhos: () => ({ "X-CSRF-Token": cookie("autospdf_csrf") }),
      tela: { andamento: c.andamento, perguntar: c.perguntar, cancelar, aceitar: (risco) => pedirAceite(pedido.nome, risco) } });
  } finally { c.remover(); }
}

function recusarGrande(bytes, oque) {
  const recusa = passaDoLimite(bytes, true);
  if (recusa) throw new Error(`${oque} ${recusa}`);
}

/** Envia um PDF como arquivo novo ou, com `documentoId`, como nova versão. Devolve null se a pessoa desistiu. */
export async function enviarPdf(arq, { pasta = "/", documentoId = null } = {}) {
  recusarGrande(arq.size, "O arquivo");
  if (vaiEmPartes(arq)) return emPartes(arq, { nome: arq.name, ...(documentoId ? { documento_id: documentoId } : { pasta }) });
  const f = new FormData(); f.append("arquivo", arq);
  if (!documentoId) f.append("pasta", pasta);
  return api("POST", documentoId ? `/api/v1/arquivos/${documentoId}/versoes` : "/api/v1/arquivos", f);
}

/** Documento do Office → PDF novo. O que vai em partes já pede ele mesmo o aceite de riscos. */
export async function enviarOffice(arq, { pasta = "/", aceite = "" } = {}) {
  recusarGrande(arq.size, "O arquivo");
  if (vaiEmPartes(arq)) return emPartes(arq, { nome: arq.name, tipo: "office", pasta });
  const f = new FormData(); f.append("arquivo", arq); f.append("pasta", pasta);
  if (aceite) f.append("aceite_riscos", aceite);
  return api("POST", "/api/v1/arquivos/de-office", f);
}

/** Imagens, na ordem → um PDF novo. `opcoes`: nome, pasta, ajuste, cores e deitar. */
export async function enviarImagens(imagens, opcoes) {
  const todas = new Blob(imagens);
  recusarGrande(todas.size, "A soma das imagens");
  if (vaiEmPartes(todas)) return emPartes(todas, { ...opcoes, tipo: "imagens", arquivos: imagens.map((f) => ({ nome: f.name, tamanho: f.size })) });
  const f = new FormData();
  for (const x of imagens) f.append("arquivos", x);
  for (const [k, v] of Object.entries(opcoes)) f.append(k, v);
  return api("POST", "/api/v1/arquivos/de-imagens", f);
}
