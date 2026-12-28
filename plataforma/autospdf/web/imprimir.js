// O que se faz com um arquivo pronto: baixar, imprimir e compartilhar. As telas mostram as três ações sempre na mesma ordem.

import { api, app, avisar, baixarComo, botao, dialogo, el } from "./base.js";

const DEMORA_A_ABRIR = 20 * 1024 * 1024;
const caminhoDoPdf = (versaoId) => `/api/v1/versoes/${versaoId}/conteudo`;
const caminhoDaImpressao = (versaoId) => `/api/v1/versoes/${versaoId}/impressao`;

/** iPhone e iPad (que se apresenta como Mac): do quadro sairia só a primeira página. */
const doIPhone = () => /iP(hone|ad|od)/.test(navigator.userAgent || "") || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

let quadro = null;

/** Tira da página o PDF que foi impresso: ao imprimir outro e ao voltar para a tela de entrada. */
app.esquecerImpressao = () => { if (quadro) quadro.remove(); quadro = null; };

/**
 * Abre a impressão do navegador com o PDF, que o leitor dele carrega num quadro invisível. O servidor responde antes se o PDF pode ser
 * impresso: o leitor, quando não pode, não diz nada.
 */
export async function imprimirPdf(versaoId, nome) {
  app.esquecerImpressao();
  let pode;
  try { pode = await api("GET", `${caminhoDaImpressao(versaoId)}?conferir=true`); }
  catch (e) { avisar(e.message, "erro", { duracao: 12000 }); return; }
  if (navigator.pdfViewerEnabled === false) { await semLeitor(versaoId, nome); return; }
  if (doIPhone()) { await emOutraAba(versaoId, "Neste aparelho, a impressão sai da aba do PDF: abra, toque em Compartilhar e depois em Imprimir."); return; }
  if (pode.tamanho > DEMORA_A_ABRIR) avisar("Preparando a impressão. A janela dela abre em instantes.");
  const novo = quadro = el("iframe", { class: "quadro-impressao", src: caminhoDaImpressao(versaoId), title: "Impressão", "aria-hidden": "true", tabindex: "-1" });
  novo.addEventListener("load", () => {
    if (quadro !== novo) return;
    try { novo.contentWindow.focus(); novo.contentWindow.print(); }
    catch { app.esquecerImpressao(); emOutraAba(versaoId, "Este navegador não imprime o PDF daqui. Abra em outra aba e imprima por lá."); }
  });
  document.body.append(novo);
}

function semLeitor(versaoId, nome) {
  return dialogo("Imprimir", (corpo, fechar) => corpo.append(
    el("p", { class: "texto-dialogo", texto: "Este navegador não abre PDF, por isso não imprime daqui. Baixe o arquivo e imprima pelo aplicativo que o abrir." }),
    el("div", { class: "dialogo-acoes" }, botao("Baixar", { icone: "baixar", classe: "primario", onclick: () => { fechar(); baixarPdf(versaoId, nome); } }))));
}

/** Um link de verdade, e não uma janela aberta pelo programa, que o navegador bloquearia. */
function emOutraAba(versaoId, texto) {
  return dialogo("Imprimir", (corpo, fechar) => corpo.append(el("p", { class: "texto-dialogo", texto }),
    el("div", { class: "dialogo-acoes" }, el("a", { class: "botao primario", href: caminhoDaImpressao(versaoId), target: "_blank", rel: "noopener noreferrer",
      onclick: () => fechar() },
      "Abrir em outra aba"))));
}

export const baixarPdf = (versaoId, nome) => baixarComo(caminhoDoPdf(versaoId), nome).catch((e) => avisar(e.message, "erro"));

/** As ações de saída de `versao` do arquivo `a`. `janela`: abre outra antes de fazer. Compartilhar é só do dono, e vale para o arquivo, não para a versão. */
export const saidasDoArquivo = (a, versao) => [
  { rotulo: "Baixar", icone: "baixar", acao: () => baixarPdf(versao.id, a.nome) },
  { rotulo: "Imprimir", icone: "imprimir", janela: true, acao: () => imprimirPdf(versao.id, a.nome) },
  ...(a.sou_dono ? [{ rotulo: "Compartilhar", icone: "compartilhado", janela: true, acao: () => app.compartilharArquivo(a.id) }] : []),
];
