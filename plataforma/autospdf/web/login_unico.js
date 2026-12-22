// Login único (OIDC/SAML) na tela de entrada: botões dos provedores ligados no servidor e a mensagem deixada pela
// página de retorno quando o login não termina (?sso=erro&motivo=...). Sem provedor ligado, a tela fica como antes.

import { $, api, el } from "./base.js";

// Os mesmos textos da página de retorno do servidor (MENSAGENS_SSO em app.py).
export const MOTIVOS_SSO = {
  recusada: "O login foi cancelado na página do provedor.",
  invalida: "O login não pôde ser concluído. Comece de novo por aqui, neste mesmo navegador.",
  falha: "O provedor de login não respondeu como esperado. Tente de novo em instantes.",
  conta_inexistente: "Não há conta no AutosPDF para o seu e-mail. Peça acesso à administração.",
  conta_inativa: "Sua conta no AutosPDF está desativada. Fale com a administração.",
  email_nao_verificado: "O provedor não confirmou o seu e-mail, ou você ainda não tem conta aqui. Peça o acesso à administração.",
  sem_email: "O provedor não informou o seu e-mail. Fale com a administração.",
  sem_identificador: "O provedor não informou o seu identificador. Fale com a administração.",
  dominio_nao_aceito: "O domínio do seu e-mail não é aceito nesta instalação.",
  conta_ja_ligada: "Esta conta do AutosPDF já está ligada a outra pessoa no provedor. Fale com a administração.",
};

/** Mostra o motivo deixado pela página de retorno e tira o parâmetro do endereço (não fica no histórico). */
export function lerRetornoSSO() {
  const q = new URLSearchParams(location.search);
  if (q.get("sso") !== "erro") return;
  const motivo = q.get("motivo") || "";
  history.replaceState(null, "", location.pathname + location.hash);
  $("#erro-sso").textContent = Object.hasOwn(MOTIVOS_SSO, motivo) ? MOTIVOS_SSO[motivo] : "O login único não pôde ser concluído.";
}

/** Botões "Entrar com ..." e, se a senha só vale para a administração, o formulário recolhido. */
export async function prepararLoginUnico() {
  let r;
  try { r = await api("GET", "/api/v1/sso/provedores"); } catch { return; }
  // só caminhos do próprio servidor: o botão nunca leva a um endereço vindo de fora
  const provedores = (r.provedores || []).filter((p) => typeof p.url === "string" && p.url.startsWith("/api/v1/sso/"));
  if (!provedores.length) return;
  const caixa = $("#login-unico");
  caixa.replaceChildren(...provedores.map((p) => el("a", { class: "botao primario largo", href: p.url, texto: `Entrar com ${p.nome}` })));
  caixa.hidden = false;
  const form = $("#form-login");
  form.querySelector("button[type=submit]").className = "botao secundario largo";
  if (r.senha === "admin") {
    $("#instrucao-login").textContent = "Entre com a conta do escritório.";
    const recolhido = el("details", { class: "acesso-senha" }, el("summary", { texto: "Acesso da administração com senha" }));
    form.before(recolhido);
    recolhido.append(el("p", { class: "ajuda", texto: "Com o login único ligado, a senha vale só para contas de administração (acesso de emergência)." }), form);
  } else {
    $("#instrucao-login").textContent = "Entre com a conta do escritório ou com o e-mail e a senha fornecidos pela administração.";
    form.before(el("p", { class: "separador-ou", texto: "ou" }));
  }
}
