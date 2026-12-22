// Pedidos de assinatura a várias pessoas (SIG-04): o dono escolhe quem assina e em que ordem; cada pessoa assina na sua
// vez, com o próprio certificado. O servidor decide quem pode o quê; esta tela só mostra e pede.

import { api, app, avisar, acompanharTrabalho, botao, dialogo, el, estado, plural, quando } from "./base.js";
import { icone } from "./icones.js";

const PRAZOS = [["", "Sem prazo"], ["3", "3 dias"], ["7", "7 dias"], ["15", "15 dias"], ["30", "30 dias"]];
const POSICOES = [["inferior_direito", "Inferior direito"], ["inferior_esquerdo", "Inferior esquerdo"], ["superior_direito", "Superior direito"],
  ["superior_esquerdo", "Superior esquerdo"]];
const AVISO = "A assinatura é acrescentada sem reescrever o conteúdo, e a plataforma confere se as anteriores continuam íntegras. "
  + "Esta plataforma não garante validade jurídica nem ICP-Brasil.";

/** Cartão de um pedido: situação, pessoas na ordem e ações possíveis para quem está vendo. */
export function cartaoPedido(pd, aoMudar, { comArquivo = false } = {}) {
  const c = el("section", { class: "cartao-pedido" + (pd.minha_vez ? " minha-vez" : "") });
  c.append(el("div", { class: "cartao-pedido-topo" }, icone("assinatura", 16),
    el("strong", { texto: comArquivo ? pd.documento_nome || "Arquivo a que você não tem mais acesso" : `Pedido de ${quando(pd.criado_em)}` }),
    el("span", { class: "selo selo-pedido-" + pd.estado, texto: pd.atrasado ? "Atrasado" : pd.rotulo })));
  const meta = [comArquivo ? `de ${pd.sou_criador ? "você" : pd.criador_nome}, ${quando(pd.criado_em)}` : `por ${pd.sou_criador ? "você" : pd.criador_nome}`,
    pd.prazo ? `prazo ${quando(pd.prazo)}` : null, `${pd.assinaturas} de ${plural(pd.signatarios.length, "assinatura", "assinaturas")}`];
  c.append(el("p", { class: "sutil", texto: meta.filter(Boolean).join(" · ") }));
  if (pd.mensagem) c.append(el("blockquote", { class: "mensagem-pedido", texto: pd.mensagem }));
  const ol = el("ol", { class: "lista-signatarios" });
  for (const s of pd.signatarios) {
    const ic = s.estado === "assinado" ? "check" : s.estado === "recusado" ? "fechar" : s.estado === "pendente" ? "assinatura" : "relogio";
    ol.append(el("li", { class: "signatario signatario-" + s.estado }, icone(ic, 14),
      el("span", { texto: s.usuario_id === (estado.eu && estado.eu.id) ? `${s.nome} (você)` : s.nome }),
      el("span", { class: "sutil", texto: s.estado === "aguardando" ? s.rotulo : `${s.rotulo} · ${quando(s.atualizado_em)}` }),
      s.motivo_recusa ? el("span", { class: "motivo-recusa", texto: `Motivo: ${s.motivo_recusa}` }) : null));
  }
  c.append(ol);
  const acoes = el("div", { class: "linha-botoes" });
  if (pd.minha_vez && !pd.documento_excluido) {
    acoes.append(botao("Assinar", { icone: "certificado", classe: "primario pequeno", onclick: () => assinar(pd, aoMudar) }),
      botao("Recusar", { icone: "fechar", classe: "secundario pequeno", onclick: () => recusar(pd, aoMudar) }));
  }
  if (comArquivo && !pd.documento_excluido && app.abrirDetalhes)
    acoes.append(botao("Abrir arquivo", { icone: "olho", classe: "fantasma pequeno", onclick: () => app.abrirDetalhes(pd.documento_id) }));
  if (pd.sou_criador && pd.estado === "aberto") acoes.append(botao("Cancelar pedido", { classe: "fantasma pequeno perigo-texto", onclick: async () => {
    try { await api("POST", `/api/v1/pedidos-assinatura/${pd.id}/cancelar`); avisar("Pedido cancelado.", "ok"); aoMudar(); }
    catch (e) { avisar(e.message, "erro"); }
  } }));
  if (acoes.childElementCount) c.append(acoes);
  return c;
}

/** Seção da gaveta de detalhes: pedidos deste arquivo e, para o dono, o botão de pedir. */
app.montarPedidos = async (d, alvo) => {
  const recarregar = () => app.montarPedidos(d, alvo);
  let r;
  try { r = await api("GET", `/api/v1/arquivos/${d.id}/pedidos-assinatura`); }
  catch (e) { alvo.replaceChildren(el("p", { class: "erro", texto: e.message })); return; }
  alvo.replaceChildren();
  for (const pd of r.pedidos.slice(0, 5)) alvo.append(cartaoPedido(pd, () => { recarregar(); app.recarregarDetalhes && app.recarregarDetalhes(); }));
  if (!r.pedidos.length) alvo.append(el("p", { class: "ajuda", texto: d.sou_dono ? "Nenhum pedido ainda. Peça para uma ou mais pessoas assinarem, na ordem que escolher." : "Nenhum pedido de assinatura para você neste arquivo." }));
  if (d.sou_dono && !r.pedidos.some((x) => x.estado === "aberto"))
    alvo.append(botao("Pedir assinaturas", { icone: "assinatura", classe: "secundario pequeno", onclick: () => pedir(d, recarregar) }));
};

async function pedir(d, aoMudar) {
  try { estado.diretorio = estado.diretorio || await api("GET", "/api/v1/diretorio"); } catch (e) { avisar(e.message, "erro"); return; }
  await dialogo("Pedir assinaturas", (corpo, fechar) => {
    const escolhidos = [];
    const lista = el("ol", { class: "lista-ordem" });
    const escolha = el("select", { "aria-label": "Pessoa" });
    const desenhar = () => {
      escolha.replaceChildren(el("option", { value: "", texto: "Escolha uma pessoa…" }));
      for (const u of estado.diretorio.usuarios) if (!escolhidos.some((x) => x.id === u.id)) escolha.append(el("option", { value: u.id, texto: u.nome }));
      lista.replaceChildren(...escolhidos.map((u, i) => el("li", {}, el("span", { texto: u.nome }),
        botao("Subir", { icone: "cima", soIcone: true, classe: "fantasma mini", desativado: i === 0, onclick: () => { escolhidos.splice(i - 1, 0, escolhidos.splice(i, 1)[0]); desenhar(); } }),
        botao("Tirar", { icone: "fechar", soIcone: true, classe: "fantasma mini", onclick: () => { escolhidos.splice(i, 1); desenhar(); } }))));
      enviar.disabled = !escolhidos.length;
    };
    escolha.addEventListener("change", () => {
      const u = estado.diretorio.usuarios.find((x) => x.id === escolha.value);
      if (u && escolhidos.length < 10) escolhidos.push(u);
      desenhar();
    });
    const mensagem = el("textarea", { rows: "3", maxlength: "1000", placeholder: "Opcional. Fica guardada cifrada e só aparece para quem participa." });
    const prazo = el("select", { "aria-label": "Prazo" });
    for (const [v, r] of PRAZOS) prazo.append(el("option", { value: v, texto: r }));
    const msg = el("div", { "aria-live": "polite" });
    const enviar = botao("Enviar pedido", { icone: "enviar", classe: "primario", desativado: true });
    const mandar = async (confirmar) => {
      enviar.disabled = true; msg.replaceChildren();
      const corpoPedido = { signatarios: escolhidos.map((u) => u.id), mensagem: mensagem.value, confirmar_sem_verificacao: !!confirmar };
      if (prazo.value) corpoPedido.prazo_dias = Number(prazo.value);
      try {
        await api("POST", `/api/v1/arquivos/${d.id}/pedidos-assinatura`, corpoPedido);
        avisar(`Pedido enviado: ${escolhidos[0].nome} assina primeiro.`, "ok");
        fechar(true); aoMudar(); app.recarregarDetalhes && app.recarregarDetalhes();
      } catch (e) {
        if (e.codigo === "verificacao_recomendada") {
          const cx = el("input", { type: "checkbox", id: "conf-pedido-" + d.id });
          const seguir = botao("Enviar mesmo assim", { classe: "perigo pequeno", desativado: true, onclick: () => mandar(true) });
          cx.addEventListener("change", () => { seguir.disabled = !cx.checked; });
          msg.append(el("div", { class: "alerta alerta-aviso", role: "alert" }, el("p", { texto: e.message }),
            el("label", { class: "caixa-confirmacao", for: cx.id }, cx, el("span", { texto: "Entendo e quero seguir com esta versão." })), seguir));
        } else msg.append(el("div", { class: "alerta alerta-erro", role: "alert" }, el("p", { texto: e.message })));
        enviar.disabled = !escolhidos.length;
      }
    };
    enviar.addEventListener("click", () => mandar(false));
    corpo.append(el("p", { class: "texto-dialogo", texto: "Cada pessoa assina com o próprio certificado, uma de cada vez, na ordem abaixo. Quem ainda não tem acesso ao arquivo passa a lê-lo. Ninguém recebe e-mail: o pedido aparece em Atividade › Assinaturas." }),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Adicionar pessoa" }), escolha),
      el("p", { class: "rotulo", texto: "Ordem de assinatura" }), lista,
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Mensagem" }), mensagem),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Prazo" }), prazo), msg,
      el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }), enviar));
    desenhar();
  });
}

async function assinar(pd, aoMudar) {
  let certs;
  try { certs = (await api("GET", "/api/v1/certificados")).certificados; } catch (e) { avisar(e.message, "erro"); return; }
  await dialogo(`Assinar “${pd.documento_nome || "documento"}”`, (corpo, fechar) => {
    if (!certs.length) {
      corpo.append(el("p", { class: "texto-dialogo", texto: "Você ainda não cadastrou um certificado digital. Cadastre o seu em Conta › Certificados e volte aqui." }),
        el("div", { class: "dialogo-acoes" }, botao("Ir para Certificados", { classe: "primario", onclick: () => { fechar(null); app.abrirConta && app.abrirConta("certificados"); } })));
      return;
    }
    const cert = el("select", { "aria-label": "Certificado" });
    for (const k of certs) cert.append(el("option", { value: k.id, texto: `${k.apelido || k.titular} (até ${quando(k.valido_ate)})` }));
    const senha = el("input", { type: "password", autocomplete: "off", maxlength: "200" });
    const posicao = el("select", { "aria-label": "Posição do carimbo" });
    for (const [v, r] of POSICOES) posicao.append(el("option", { value: v, texto: r }));
    const jaAssinado = pd.assinaturas > 0;
    const conf = el("input", { type: "checkbox", id: "conf-ass-" + pd.id });
    const status = el("p", { class: "ajuda", "aria-live": "polite" });
    const ok = botao("Assinar", { icone: "certificado", classe: "primario", desativado: jaAssinado });
    conf.addEventListener("change", () => { ok.disabled = !conf.checked; });
    ok.addEventListener("click", async () => {
      ok.disabled = true; status.textContent = "Enviando…";
      const parametros = { certificado: cert.value, senha_certificado: senha.value, pagina: 0, posicao: posicao.value };
      if (jaAssinado) parametros.confirmar_alteracao_assinado = true;
      senha.value = "";  // a senha só vai no pedido; não fica na tela
      try {
        const t0 = await api("POST", `/api/v1/pedidos-assinatura/${pd.id}/assinar`, { parametros });
        const t = await acompanharTrabalho(t0.id, { aoMudar: (x) => { status.textContent = x.estado === "pendente" ? "Na fila…" : "Assinando e conferindo…"; } });
        if (t.estado !== "concluido") throw new Error((t.erro && t.erro.mensagem) || "A assinatura não terminou.");
        avisar(t.resultado.pedido_assinatura && t.resultado.pedido_assinatura.estado === "concluido" ? "Assinado. Todas as assinaturas do pedido foram feitas." : "Assinado. A vez passou para a próxima pessoa.", "ok");
        fechar(true); aoMudar();
      } catch (e) { status.textContent = e.message; ok.disabled = jaAssinado && !conf.checked; }
    });
    corpo.append(el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Certificado" }), cert),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Senha do certificado" }), senha),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Posição do carimbo (última página)" }), posicao),
      el("p", { class: "ajuda", texto: AVISO }),
      ...(jaAssinado ? [el("label", { class: "caixa-confirmacao", for: conf.id }, conf, el("span", { texto: `O documento já tem ${plural(pd.assinaturas, "assinatura", "assinaturas")}. Confirmo que quero acrescentar a minha.` }))] : []),
      status, el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }), ok));
    senha.focus();
  });
}

async function recusar(pd, aoMudar) {
  await dialogo("Recusar assinatura", (corpo, fechar) => {
    const motivo = el("textarea", { rows: "3", maxlength: "500", placeholder: "Opcional. Só você e quem pediu veem o motivo." });
    const ok = botao("Recusar", { classe: "perigo", onclick: async () => {
      ok.disabled = true;
      try { await api("POST", `/api/v1/pedidos-assinatura/${pd.id}/recusar`, { motivo: motivo.value }); avisar("Assinatura recusada. O pedido foi encerrado.", "ok"); fechar(true); aoMudar(); }
      catch (e) { avisar(e.message, "erro"); ok.disabled = false; }
    } });
    corpo.append(el("p", { class: "texto-dialogo", texto: "Recusar encerra o pedido para todas as pessoas. Quem pediu vê a recusa e o motivo." }),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Motivo" }), motivo),
      el("div", { class: "dialogo-acoes" }, botao("Voltar", { classe: "secundario", onclick: () => fechar(null) }), ok));
  });
}

/** Página Atividade › Assinaturas: pedidos para você assinar e os que você enviou. */
app.paginaAssinaturas = async (conteudo, { pagina, cartao, vazio }) => {
  const recarregar = () => app.paginaAssinaturas(conteudo, { pagina, cartao, vazio });
  let r;
  try { r = await api("GET", "/api/v1/pedidos-assinatura"); }
  catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  const vez = r.pedidos.filter((x) => x.minha_vez);
  const recebidos = r.pedidos.filter((x) => !x.minha_vez && !x.sou_criador);
  const enviados = r.pedidos.filter((x) => x.sou_criador && !x.minha_vez);
  const grupo = (titulo, itens, textoVazio) => cartao(titulo, ...(itens.length ? itens.map((pd) => cartaoPedido(pd, recarregar, { comArquivo: true })) : [el("p", { class: "ajuda", texto: textoVazio })]));
  pagina(conteudo, grupo(`Na sua vez (${vez.length})`, vez, "Nenhuma assinatura esperando por você."),
    grupo("Enviados por você", enviados, "Você ainda não pediu assinaturas. Abra um arquivo e use “Pedir assinaturas”."),
    grupo("Outros em que você participa", recebidos, "Nenhum."));
};
