// Cópias entre as nuvens e a plataforma (ADR 83). Quem copia é o servidor: a tela só acompanha, e fechar ou recarregar a página não
// interrompe. O que terminou com a página fechada é avisado quando ela volta.

import { $, api, app, avisar, botao, estado, tamanho } from "./base.js";
import { cartao } from "./envio_partes.js";

const ESPERAR_S = 2;   // o que é pequeno termina no próprio pedido, sem cartão de andamento
const CONSULTA_MS = 2000;
const NOMES = { nextcloud: "Nextcloud", google: "Google Drive", microsoft: "OneDrive" };
const acompanhadas = new Set();
const pausa = (ms) => new Promise((ok) => setTimeout(ok, ms));

function frase(t) {
  const nome = `“${t.nome || "arquivo"}”`, onde = NOMES[t.provedor] || t.provedor, importar = t.sentido === "importar";
  if (!t.feito) return importar ? `Buscando ${nome} no ${onde}…` : `Preparando o envio de ${nome} ao ${onde}…`;
  if (t.tamanho && t.feito >= t.tamanho) return importar ? `Gravando ${nome} em Meus arquivos…` : `O ${onde} está gravando ${nome}…`;
  return `${importar ? "Importando" : "Enviando"} ${nome} ${importar ? "do" : "ao"} ${onde}: ${tamanho(t.feito)}${t.tamanho ? ` de ${tamanho(t.tamanho)}` : ""}`;
}

/** Acompanha até terminar. Devolve o resultado, ou null se a cópia foi cancelada. */
async function acompanhar(t) {
  const caminho = `/api/v1/transferencias/${t.transferencia_id}`;
  const tela = cartao(`${t.sentido === "importar" ? "Importação" : "Envio"} de ${t.nome || "arquivo"}`);
  let cancelada = false;
  tela.botoes(botao("Cancelar cópia", { classe: "fantasma pequeno", onclick: async () => {
    tela.botoes();
    try { cancelada = (await api("DELETE", caminho)).estado === "andando"; }
    catch (e) { if (e.status !== 404) avisar(e.message, "erro"); }
  } }));
  acompanhadas.add(t.transferencia_id);
  try {
    while (t.estado === "andando" && !cancelada) {
      tela.andamento(t.tamanho ? Math.min(1, t.feito / t.tamanho) : null, frase(t));
      await pausa(CONSULTA_MS);
      try { t = await api("GET", caminho); }
      catch (e) {
        if (e.status === 404) return null;   // cancelada aqui ou em outra aba
        if (e.status && e.status < 500) throw e;   // sem rede por um momento: a cópia continua no servidor
      }
    }
    if (cancelada) return null;
    api("DELETE", caminho).catch(() => { /* a limpeza do servidor apaga depois */ });
    if (t.estado === "concluida") return t.resultado;
    const e = new Error((t.erro && t.erro.mensagem) || "Não foi possível concluir a cópia.");
    e.codigo = t.erro && t.erro.codigo;
    throw e;
  } finally {
    tela.remover();
    acompanhadas.delete(t.transferencia_id);
  }
}

async function copiar(caminho, corpo) {
  const r = await api("POST", caminho, { ...corpo, esperar_s: ESPERAR_S });
  return r.transferencia_id ? acompanhar(r) : r;
}

async function depoisDeImportar(d) {
  avisar(`“${d.nome}” importado para Meus arquivos.`, "ok");
  await app.carregarArquivos();
  // Quem está com um arquivo aberto ou navegando na nuvem continua onde está; só as contagens do painel mudam.
  if (estado.vista === "arquivos") app.atualizarTudo();
  else if (["arquivos", "compartilhados"].includes(estado.secao)) app.painelBiblioteca($("#painel"));
  const au = d.automacao; // pasta monitorada: mesmo aviso do envio comum
  if (au) app.avisarAutomacoes(au.estado === "enfileirada" ? [{ nome: au.nome, trabalho_id: au.trabalho_id, arquivo: d.nome }] : [],
    au.estado === "nao_executada" ? [{ nome: au.nome, motivo: au.motivo, arquivo: d.nome }] : []);
}

function depoisDeEnviar(r, provedor) {
  const nome = r.nome || (r.caminho || "").split("/").pop();
  avisar(`Cópia enviada ao ${NOMES[provedor]}${nome ? ` como “${nome}”` : ""}.`, "ok");
}

/** Importa e atualiza a lista. */
export async function importarDaNuvem(provedor, corpo) {
  const d = await copiar(`/api/v1/integracoes/${provedor}/importar`, corpo);
  if (d) await depoisDeImportar(d);
}

/** Envia uma cópia já confirmada pela pessoa. */
export async function enviarANuvem(provedor, documentoId, corpo) {
  const r = await copiar(`/api/v1/arquivos/${documentoId}/${provedor === "nextcloud" ? "nextcloud" : `nuvem/${provedor}`}`, { ...corpo, confirmar: true });
  if (r) depoisDeEnviar(r, provedor);
}

/** Ao abrir a página: volta a mostrar o que ainda anda e avisa o que terminou sem ninguém olhando. */
app.retomarTransferencias = async () => {
  let lista;
  try { lista = (await api("GET", "/api/v1/transferencias")).transferencias; }
  catch { return; }
  for (const t of lista) {
    if (acompanhadas.has(t.transferencia_id)) continue;
    acompanhar(t).then((r) => r && (t.sentido === "importar" ? depoisDeImportar(r) : depoisDeEnviar(r, t.provedor)))
      .catch((e) => avisar(`“${t.nome || "arquivo"}”: ${e.message}`, "erro", { duracao: 10000 }));
  }
};
