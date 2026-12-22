// Envio pelo celular com QR Code (INT-04): o computador abre uma sessão curta, mostra o QR Code e lista o que chega.
// O endereço do QR só aparece aqui, uma vez; o servidor guarda apenas o hash do token.

import { api, app, avisar, botao, copiar, dialogo, el, estado, plural, quando } from "./base.js";
import { icone } from "./icones.js";

const hora = (iso) => new Date(iso).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });

app.enviarDoCelular = async () => {
  const pasta = estado.escopo === "meus" && estado.pasta ? estado.pasta : "/Do celular";
  let s;
  try { s = await api("POST", "/api/v1/envios-celular", { pasta, minutos: 15 }); }
  catch (e) { avisar(e.message, "erro"); return; }
  let temporizador = null, ultimo = 0, aberto = true;
  await dialogo("Enviar do celular", (corpo, fechar) => {
    const lista = el("ul", { class: "recebidos-celular", "aria-live": "polite" });
    const situacao = el("p", { class: "ajuda", texto: `Vale até ${hora(s.expira_em)}. Os arquivos vão para a pasta ${s.pasta}.` });
    const desenhar = (x) => {
      lista.replaceChildren(...x.recebidos.map((r) => el("li", {}, icone(r.imagens ? "imagem" : "pdf", 14),
        el("span", { texto: r.nome }), el("span", { class: "sutil", texto: r.imagens ? plural(r.imagens, "foto", "fotos") : "PDF" }))));
      if (!x.recebidos.length) lista.append(el("li", { class: "sutil", texto: "Nada recebido ainda." }));
      if (x.estado !== "aberto") situacao.textContent = x.estado === "expirado" ? "Este QR Code expirou. Abra outro para continuar." : "Envio encerrado.";
    };
    const acompanhar = async () => {
      if (!aberto) return;
      try {
        const x = await api("GET", `/api/v1/envios-celular/${s.id}`);
        desenhar(x);
        if (x.recebidos.length > ultimo) {
          ultimo = x.recebidos.length;
          await app.carregarArquivos(); app.atualizarTudo();
        }
        if (x.estado !== "aberto") return;
      } catch { /* falha momentânea: tenta de novo */ }
      if (aberto) temporizador = setTimeout(acompanhar, 3000);
    };
    corpo.append(
      el("div", { class: "envio-celular" },
        el("img", { class: "qr-celular", src: s.qr, alt: "QR Code para abrir a página de envio no celular", width: "220", height: "220" }),
        el("div", { class: "envio-celular-texto" },
          el("p", { class: "texto-dialogo", texto: "Aponte a câmera do celular para o QR Code e toque no endereço. Tire as fotos ou escolha um PDF: os arquivos aparecem aqui em seguida." }),
          situacao,
          s.endereco_local ? el("p", { class: "alerta alerta-aviso", role: "note", texto: "Este servidor está configurado com um endereço local, que o celular não alcança. O administrador precisa definir AUTOSPDF_URL_PUBLICA com o endereço da rede do escritório." }) : null,
          botao("Copiar endereço", { icone: "copiar", classe: "fantasma pequeno", onclick: () => copiar(s.url, "Endereço copiado. Ele dá acesso de envio até expirar.") }))),
      el("h3", { class: "rotulo", texto: "Recebidos" }), lista,
      el("p", { class: "ajuda", texto: "Quem tiver este QR Code pode enviar arquivos para a sua conta até ele expirar, mas não pode ver nem baixar nada. Encerre quando terminar." }),
      el("div", { class: "dialogo-acoes" },
        botao("Encerrar envio", { classe: "secundario", onclick: async () => {
          try { await api("DELETE", `/api/v1/envios-celular/${s.id}`); avisar("Envio pelo celular encerrado.", "ok"); } catch (e) { avisar(e.message, "erro"); }
          fechar(true);
        } }),
        botao("Concluir", { classe: "primario", onclick: () => fechar(null) })));
    desenhar(s);
    temporizador = setTimeout(acompanhar, 3000);
  }, { largo: true });
  aberto = false;
  clearTimeout(temporizador);
};
