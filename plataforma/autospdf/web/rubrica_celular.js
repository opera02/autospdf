// A aba "Pelo celular" da assinatura visual: abre uma sessão curta que só recebe assinatura (ADR 54), mostra o QR Code e busca a
// imagem assim que ela chega. Buscar apaga a imagem do servidor; receber não assina nada.

import { api, botao, copiar, el } from "./base.js";

const hora = (iso) => new Date(iso).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
const INTERVALO = 2000;

/** `aoReceber(dataUrl)` recebe a imagem; `aoRecomecar()` avisa que a de antes deixou de valer. */
export function abaDoCelular({ aoReceber, aoRecomecar }) {
  const situacao = el("p", { class: "ajuda", "aria-live": "polite" });
  const caixa = el("div", { class: "assinatura-celular" });
  const no = el("div", {}, caixa, situacao);
  let sessao = null, temporizador = null, vez = 0;

  const largar = () => {
    vez++;
    clearTimeout(temporizador);
    const s = sessao;
    sessao = null;
    if (s) api("DELETE", `/api/v1/envios-celular/${s.id}`).catch(() => { /* expira sozinha */ });
  };
  // O botão que tinha o foco sai da tela: ele vai para o que entra no lugar, e não para o corpo da página.
  let comFoco = false;
  const trocar = (destino, ...nos) => {
    comFoco ||= caixa.contains(document.activeElement);
    caixa.replaceChildren(...nos);
    if (!destino) return;
    const a = document.activeElement;
    if (comFoco && (!a || a === document.body || !a.isConnected)) destino.focus();
    comFoco = false;
  };
  const parado = (mensagem) => {
    situacao.textContent = mensagem;
    const mostrar = botao("Mostrar QR Code", { icone: "celular", classe: "secundario pequeno", onclick: abrir });
    trocar(mostrar, mostrar);
  };

  async function acompanhar(minha) {
    if (minha !== vez) return;
    if (no.isConnected === false) { largar(); return parado(""); }      // a pessoa saiu da ferramenta: o QR Code não fica valendo
    let agora;
    try {
      agora = await api("GET", `/api/v1/envios-celular/${sessao.id}`);
      if (minha !== vez) return;
      if (agora.chegou) {
        const { imagem } = await api("POST", `/api/v1/envios-celular/${sessao.id}/assinatura`);
        if (minha !== vez) return;
        sessao = null;                                    // buscada, a sessão já está encerrada no servidor
        parado("Chegou do celular. Confira a prévia antes de executar.");
        aoReceber(imagem);
        return;
      }
    } catch (e) {
      if (minha !== vez) return;
      if (e.status === 404) { sessao = null; return parado("Este QR Code não vale mais. Mostre outro."); }
      // Sem login, cada pergunta reabre a tela de entrada, que puxa o foco para o e-mail enquanto a pessoa digita a senha.
      if (e.status === 401 || e.status === 403) { sessao = null; return parado("A sua entrada na conta terminou. Entre de novo e mostre outro QR Code."); }
      if (Date.now() >= Date.parse(sessao.expira_em)) { largar(); return parado("Este QR Code expirou. Mostre outro."); }
      agora = null;                                       // falha momentânea: tenta de novo
    }
    if (agora && agora.estado !== "aberto") {
      sessao = null;
      return parado(agora.estado === "expirado" ? "Este QR Code expirou. Mostre outro." : "Este QR Code foi encerrado. Se você abriu outro, use o mais novo.");
    }
    temporizador = setTimeout(() => acompanhar(minha), INTERVALO);
  }

  async function abrir() {
    largar();
    const minha = vez;
    situacao.textContent = "Gerando o QR Code…";
    trocar(null);
    let s;
    try { s = await api("POST", "/api/v1/envios-celular", { finalidade: "assinatura", minutos: 10 }); }
    catch (e) { if (minha === vez) parado(e.message); return; }
    if (minha !== vez) { api("DELETE", `/api/v1/envios-celular/${s.id}`).catch(() => {}); return; }
    aoRecomecar();                                        // só agora: se o código novo não abrir, a assinatura que já chegou continua valendo
    sessao = s;
    situacao.textContent = `Aguardando o celular. O QR Code vale até ${hora(s.expira_em)}.`;
    const cancelar = botao("Cancelar", { classe: "fantasma pequeno", onclick: () => { largar(); parado(""); } });
    trocar(cancelar,
      el("img", { class: "qr-celular", src: s.qr, alt: "QR Code para assinar pelo celular", width: "220", height: "220" }),
      el("p", { class: "ajuda", texto: "Aponte a câmera do celular para o QR Code e toque no endereço. A assinatura aparece aqui." }),
      s.endereco_local ? el("p", { class: "alerta alerta-aviso", role: "note",
        texto: "Este servidor está configurado com um endereço local, que o celular não alcança. O administrador precisa definir AUTOSPDF_URL_PUBLICA com o endereço da rede do escritório." }) : "",
      el("div", { class: "linha-botoes" }, botao("Copiar endereço", { icone: "copiar", classe: "fantasma pequeno",
        onclick: () => copiar(s.url, "Endereço copiado. Ele só envia uma assinatura, até expirar.") }),
        cancelar));
    temporizador = setTimeout(() => acompanhar(minha), INTERVALO);
  }

  parado("");
  return { no, encerrar() { largar(); parado(""); } };
}
