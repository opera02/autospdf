// Gaveta de detalhes do arquivo (lado direito): resumo, verificação de tarjas, versões, metadados,
// compartilhamento e ações (baixar, nova versão, Nextcloud, excluir com confirmação explícita).

import { $, api, app, avisar, botao, confirmarExplicito, copiar, dialogo, el, esqueleto, estado, executarOperacao, imagemPreguicosa, plural, quando, seloAssinado,
  seloVerificacao, tamanho, uuid } from "./base.js";
import { enviarPdf } from "./envio_partes.js";
import { enviarANuvem } from "./transferencias.js";
import { icone } from "./icones.js";
import { baixarPdf, saidasDoArquivo } from "./imprimir.js";

let atual = null; // resposta de GET /arquivos/{id}

app.abrirDetalhes = async (docId) => {
  const g = $("#gaveta");
  const mesma = estado.gaveta === docId && !g.hidden; // ao recarregar, o que está na tela fica até a resposta chegar
  estado.gaveta = docId;
  g.hidden = false;
  $("#app").classList.add("com-gaveta");
  if (!mesma) g.replaceChildren(cabecalho("Detalhes"), el("div", { class: "gaveta-rolagem" }, esqueleto("linhas", 8)));
  app.atualizarCartoes && app.atualizarCartoes();
  try { [atual] = await Promise.all([api("GET", "/api/v1/arquivos/" + docId), app.garantirArquivos([docId]).catch(() => {})]); }
  catch (e) { g.replaceChildren(cabecalho("Detalhes"), el("p", { class: "erro gaveta-erro", texto: e.message })); return; }
  if (estado.gaveta !== docId) return;
  desenhar();
  const f = g.querySelector(".gaveta-cabecalho button"); if (f) f.focus();
};

app.fecharDetalhes = () => {
  const g = $("#gaveta");
  const doc = estado.gaveta;
  estado.gaveta = null; atual = null;
  g.hidden = true; g.replaceChildren();
  $("#app").classList.remove("com-gaveta");
  app.atualizarCartoes && app.atualizarCartoes();
  const c = doc && document.querySelector(`.item-arquivo[data-doc="${doc}"] .cartao-nome`);
  if (c) c.focus();
};

app.recarregarDetalhes = () => { if (estado.gaveta) app.abrirDetalhes(estado.gaveta); };

function cabecalho(titulo) {
  return el("div", { class: "gaveta-cabecalho" }, el("h2", { texto: titulo, title: titulo }),
    botao("Fechar detalhes", { icone: "fechar", soIcone: true, classe: "fantasma", onclick: app.fecharDetalhes }));
}

function secao(titulo, conteudo, { aberta = true, id } = {}) {
  const d = el("details", { class: "secao-gaveta", open: aberta, id });
  d.append(el("summary", {}, el("span", { texto: titulo }), icone("baixo", 14)), el("div", { class: "secao-gaveta-corpo" }, conteudo));
  return d;
}

function desenhar() {
  const g = $("#gaveta");
  const d = atual;
  const v = d.versoes[0];
  const lista = app.arquivo(d.id);
  g.replaceChildren(cabecalho(d.nome));
  const rolagem = el("div", { class: "gaveta-rolagem" });

  // Resumo
  const mini = el("div", { class: "gaveta-miniatura" }, imagemPreguicosa(`/api/v1/versoes/${v.id}/miniatura`, "Primeira página", "gaveta-img"));
  const dados = el("dl", { class: "lista-dados" });
  const linha = (k, val) => { if (val != null && val !== "") dados.append(el("dt", { texto: k }), el("dd", { texto: String(val) })); };
  linha("Versão atual", `v${v.numero} (${v.origem === "envio" ? "enviada" : "gerada por operação"})`);
  linha("Páginas", v.paginas ?? "?");
  linha("Tamanho", tamanho(v.tamanho));
  linha("Pasta", d.pasta);
  linha("Dono", d.sou_dono ? "Você" : (lista && lista.dono) || "Outra pessoa");
  if (!d.sou_dono && d.meu_papel) linha("Seu acesso", `${PAPEL[d.meu_papel] || d.meu_papel}: ${AJUDA_PAPEL[d.meu_papel] || ""}`);
  linha("Criado em", quando(d.criado_em));
  // "Não verificada" já aparece na seção logo abaixo, com o botão de verificar.
  const verificada = v.verificacao && v.verificacao.estado !== "nao_verificada";
  const selos = el("div", { class: "linha-selos" }, verificada ? seloVerificacao(v.verificacao) : null, v.assinado ? seloAssinado() : null);
  const acoes = el("div", { class: "linha-botoes" },
    botao("Visualizar", { icone: "olho", classe: "secundario pequeno", onclick: () => {
      estado.ativo = d.id; estado.versaoVisualizada = null; estado.vista = "visualizador";
      app.desenharBarra($("#barra-bancada")); app.desenharVista($("#conteudo"));
    } }),
    saidasDoArquivo(d, v).map((s) => botao(s.rotulo, { icone: s.icone, classe: "secundario pequeno", onclick: s.acao })),
    botao(app.posicaoSelecao(d.id) >= 0 ? "Tirar da seleção" : "Selecionar", { icone: "selecionar-todos", classe: "secundario pequeno", onclick: () => {
      const a = app.arquivo(d.id); if (a) { app.alternarSelecao(a); desenhar(); }
    } }));
  rolagem.append(el("div", { class: "gaveta-resumo" }, mini, el("div", {}, selos, dados)), acoes);
  rolagem.append(el("p", { class: "sutil hash", texto: "SHA-256: " + v.sha256, title: v.sha256 }));

  // Verificação de tarjas
  rolagem.append(secao("Verificação de tarjas", conteudoVerificacao(v), { aberta: true }));
  // Comentários
  const areaComentarios = el("div", { class: "comentarios" });
  const secComentarios = secao("Comentários", areaComentarios, { aberta: true, id: "secao-comentarios" });
  rolagem.append(secComentarios);
  app.montarComentarios(d, areaComentarios, (n) => { secComentarios.querySelector("summary > span").textContent = n ? `Comentários (${n})` : "Comentários"; });
  // Assistente de IA (só quando ligado neste servidor)
  if (estado.ia && estado.ia.habilitado) {
    const areaIA = el("div", { class: "assistente" });
    const secIA = secao("Assistente de IA", areaIA, { aberta: !!estado.iaAberto, id: "secao-assistente" });
    secIA.addEventListener("toggle", () => { estado.iaAberto = secIA.open; });
    rolagem.append(secIA);
    app.montarAssistente(d, areaIA);
  }
  // Versões
  rolagem.append(secao(`Versões (${d.versoes.length})`, conteudoVersoes(d), { aberta: d.versoes.length > 1 }));
  // Metadados
  const meta = el("div", { class: "metadados" }, esqueleto("linhas", 3));
  const secMeta = secao("Metadados do PDF", meta, { aberta: false });
  rolagem.append(secMeta);
  carregarMetadados(v, meta, secMeta);
  // Anexos (a seção só aparece se o PDF tiver algum)
  const areaAnexos = el("div", {});
  const secAnexos = secao("Anexos", areaAnexos, { aberta: true });
  secAnexos.hidden = true;
  rolagem.append(secAnexos);
  app.montarAnexos(v, areaAnexos, secAnexos);
  // Pedidos de assinatura (SIG-04)
  const areaPedidos = el("div", { class: "pedidos-arquivo" }, esqueleto("linhas", 2));
  rolagem.append(secao("Pedidos de assinatura", areaPedidos, { aberta: false, id: "secao-pedidos" }));
  app.montarPedidos(d, areaPedidos);
  // Compartilhamento
  if (d.sou_dono) rolagem.append(secao("Compartilhamento", conteudoCompartilhamento(d), { aberta: true, id: "secao-compartilhamento" }));
  else rolagem.append(secao("Compartilhamento", el("p", { class: "ajuda", texto: "Este arquivo foi compartilhado com você. Só o dono pode gerenciar o compartilhamento." }), { aberta: false }));
  // Ações
  rolagem.append(secao("Ações", conteudoAcoes(d), { aberta: d.sou_dono }));
  rolagem.append(el("div", { class: "gaveta-espaco" }));
  g.append(rolagem);
}

// ------------------------------------------------------------------ verificação
function conteudoVerificacao(v) {
  const c = el("div", {});
  const ver = v.verificacao;
  c.append(el("div", { class: "linha" }, seloVerificacao(ver), ver ? el("span", { class: "sutil", texto: `em ${quando(ver.em)}` }) : null));
  if (ver && ver.motivo) c.append(el("p", { class: ver.estado === "sem_indicios" ? "ajuda" : "erro", texto: ver.motivo }));
  if (ver && ver.achados && ver.achados.length) c.append(app.listaAchados(v.id, ver.achados));
  if (!ver) c.append(el("p", { class: "ajuda", texto: "Verifique antes de compartilhar: links externos só são liberados para versões “sem indícios”." }));
  const status = el("p", { class: "ajuda", "aria-live": "polite" });
  const b = botao(ver ? "Verificar novamente" : "Verificar tarjas agora", { icone: "escudo-check", classe: "secundario pequeno", onclick: async () => {
    b.disabled = true; status.textContent = "Verificando…";
    try {
      const t = await executarOperacao("verificar_tarjas", {}, [v.id], { aoMudar: (t) => { status.textContent = t.estado === "pendente" ? "Na fila…" : "Verificando…"; } });
      if (t.estado !== "concluido") throw new Error((t.erro && t.erro.mensagem) || "A verificação não terminou.");
      await app.carregarArquivos();
      app.atualizarTudo();
      app.recarregarDetalhes();
    } catch (e) { status.textContent = e.message; b.disabled = false; }
  } });
  if (!estado.operacoes.some((o) => o.id === "verificar_tarjas" && o.disponivel !== false)) b.disabled = true;
  c.append(b, status);
  return c;
}

// ------------------------------------------------------------------ versões
function conteudoVersoes(d) {
  const ul = el("ol", { class: "lista-versoes", reversed: true });
  for (const v of d.versoes) {
    ul.append(el("li", { class: "versao" },
      el("div", { class: "versao-topo" }, el("strong", { texto: `v${v.numero}` }), el("span", { class: "sutil", texto: `${v.origem === "envio" ? "Envio" : "Operação"} · ${quando(v.criado_em)}` })),
      el("div", { class: "versao-meta" }, el("span", { class: "sutil", texto: [v.paginas != null ? plural(v.paginas, "página", "páginas") : null, tamanho(v.tamanho)].filter(Boolean).join(" · ") }),
        seloVerificacao(v.verificacao, true), v.assinado ? seloAssinado() : null),
      el("div", { class: "linha-botoes" },
        botao(`Visualizar v${v.numero}`, { icone: "olho", soIcone: true, classe: "fantasma mini", onclick: () => {
          estado.ativo = d.id; estado.versaoVisualizada = { doc: d.id, versao: v }; estado.vista = "visualizador";
          if (!["ferramentas", "arquivos", "compartilhados"].includes(estado.secao)) app.ir("ferramentas", { foco: false });
          app.desenharBarra($("#barra-bancada")); app.desenharVista($("#conteudo"));
        } }),
        botao(`Baixar v${v.numero}`, { icone: "baixar", soIcone: true, classe: "fantasma mini", onclick: () => baixarPdf(v.id, d.nome) }))));
  }
  const c = el("div", {}, ul);
  if (d.sou_dono || d.meu_papel === "editor") {
    const entrada = el("input", { type: "file", accept: "application/pdf,.pdf", class: "oculto", "aria-label": "Arquivo da nova versão" });
    entrada.addEventListener("change", async () => {
      const arq = entrada.files[0]; entrada.value = "";
      if (!arq) return;
      try { if (!(await enviarPdf(arq, { documentoId: d.id }))) return; avisar("Nova versão enviada.", "ok"); await app.carregarArquivos(); app.atualizarTudo(); app.recarregarDetalhes(); }
      catch (e) { avisar(e.message, "erro"); }
    });
    c.append(entrada, botao("Enviar nova versão", { icone: "enviar", classe: "secundario pequeno", onclick: () => entrada.click() }));
  }
  return c;
}

// ------------------------------------------------------------------ metadados
const ROTULOS_META = {
  titulo: "Título", autor: "Autor", assunto: "Assunto", palavras_chave: "Palavras-chave", criador: "Aplicativo de criação",
  produtor: "Produtor do PDF", criado_em: "Criado em", modificado_em: "Modificado em", paginas: "Páginas", versao_pdf: "Versão do PDF",
  cifrado: "Cifrado", assinado: "Assinado", assinaturas: "Assinaturas", formulario: "Formulário", anexos: "Anexos",
  marcadores: "Marcadores", tamanho_bytes: "Tamanho", sha256: "SHA-256", linearizado: "Otimizado para web", pdfa: "PDF/A", idioma: "Idioma",
  javascript: "Contém JavaScript", versao: "Versão na plataforma",
};
const OCULTAR_META = new Set(["versao_id"]);

async function carregarMetadados(v, alvo, secaoEl) {
  if (estado.recursos.metadados === false) { secaoEl.hidden = true; return; }
  try {
    const m = await api("GET", `/api/v1/versoes/${v.id}/metadados`);
    estado.recursos.metadados = true;
    alvo.replaceChildren();
    const dl = el("dl", { class: "lista-dados" });
    const conhecidos = Object.keys(ROTULOS_META).filter((k) => k in m);
    const outros = Object.keys(m).filter((k) => !(k in ROTULOS_META));
    for (const k of [...conhecidos, ...outros]) {
      let val = m[k];
      if (val == null || val === "" || OCULTAR_META.has(k)) continue;
      if (k === "tamanho_bytes") val = tamanho(val);
      else if (Array.isArray(val)) val = val.length ? (val.every((x) => typeof x !== "object") ? val.join(", ") : plural(val.length, "item", "itens")) : "Nenhum";
      else if (/_em$/.test(k) && typeof val === "string") val = quando(val) || val;
      else val = app.valorLegivel(val);
      dl.append(el("dt", { texto: app.rotuloChave(k, ROTULOS_META) }), el("dd", { texto: String(val), title: String(val) }));
    }
    alvo.append(dl.childElementCount ? dl : el("p", { class: "ajuda", texto: "Nenhum metadado informado." }));
  } catch (e) {
    if (e.indisponivel) { estado.recursos.metadados = false; secaoEl.hidden = true; return; }
    alvo.replaceChildren(el("p", { class: "erro", texto: e.message }));
  }
}

// ------------------------------------------------------------------ compartilhamento
const EXPIRA = [["", "Sem prazo"], ["24", "24 horas"], ["72", "3 dias"], ["168", "7 dias"], ["720", "30 dias"]];
// DOC-09: papéis de quem recebe. O servidor decide; a tela só mostra o que cada um pode fazer.
const PAPEL = { leitor: "Leitor", comentarista: "Comentarista", editor: "Editor", dono: "Dono" };
const AJUDA_PAPEL = { leitor: "lê e baixa", comentarista: "lê, baixa e comenta", editor: "lê, comenta e cria versões novas (as anteriores ficam)",
  dono: "acesso total" };
app.papelRotulo = (p) => PAPEL[p] || p;

/** O compartilhamento de um arquivo numa caixa, a partir de qualquer tela. */
app.compartilharArquivo = async (docId) => {
  let d;
  try { d = await api("GET", "/api/v1/arquivos/" + docId); }
  catch (e) { avisar(e.message, "erro"); return; }
  await dialogo(`Compartilhar “${d.nome}”`, (corpo) => corpo.append(conteudoCompartilhamento(d)));
  if (estado.gaveta === docId) app.recarregarDetalhes();
};

/** "Compartilhar selecionados": o mesmo formulário, só com os arquivos da pessoa. `fora` diz quantos ficaram de fora. */
app.compartilharVarios = async (arquivos, fora = "") => {
  await dialogo(`Compartilhar ${plural(arquivos.length, "arquivo", "arquivos")}`, (corpo) => {
    if (fora) corpo.append(el("p", { class: "nota-op nota-neutra", texto: fora.trim() }));
    corpo.append(el("ul", { class: "lista-nomes" }, arquivos.map((a) => el("li", { texto: a.nome }))), conteudoCompartilhamento(null, arquivos));
  });
  if (arquivos.some((a) => a.id === estado.gaveta)) app.recarregarDetalhes();
};

/** Um arquivo (`d`, com a lista de acessos) ou, com `varios`, todos eles de uma vez: sem o link externo, que é de um arquivo só. */
function conteudoCompartilhamento(d, varios = null) {
  const c = el("div", { class: "compartilhamento" });
  const alvo = el("select", { "aria-label": "Compartilhar com" });
  const expira = el("select", { "aria-label": "Prazo do acesso" });
  for (const [v, r] of EXPIRA) expira.append(el("option", { value: v, texto: r }));
  const papel = el("select", { "aria-label": "Papel de quem recebe" });
  for (const p of ["leitor", "comentarista", "editor"]) papel.append(el("option", { value: p, texto: `${PAPEL[p]} (${AJUDA_PAPEL[p]})` }));
  papel.value = "comentarista";
  const msg = el("div", { class: "msg-compartilhar", "aria-live": "polite" });
  const botaoC = botao("Compartilhar", { icone: "compartilhado", classe: "primario pequeno" });
  const carregarAlvos = async () => {
    try { estado.diretorio = estado.diretorio || await api("GET", "/api/v1/diretorio"); }
    catch (e) { msg.replaceChildren(el("p", { class: "erro", texto: e.message })); return; }
    const gp = el("optgroup", { label: "Pessoas" }), ge = el("optgroup", { label: "Equipes" }), gl = el("optgroup", { label: "Fora do escritório" });
    for (const u of estado.diretorio.usuarios) gp.append(el("option", { value: "usuario:" + u.id, texto: u.nome }));
    for (const e of estado.diretorio.equipes) ge.append(el("option", { value: "equipe:" + e.id, texto: e.nome }));
    gl.append(el("option", { value: "link:", texto: "Link externo (exige verificação “sem indícios”)" }));
    alvo.replaceChildren(el("option", { value: "", texto: varios ? "Escolha a pessoa ou a equipe" : "Escolha a pessoa, a equipe ou o link" }),
      ...(varios ? [gp, ge] : [gp, ge, gl]));
    ajustarPrazo();
  };
  const ajustarPrazo = () => {
    const link = alvo.value.startsWith("link:");
    expira.options[0].disabled = link;
    if (link && expira.value === "") expira.value = "72";
    for (const o of papel.options) o.disabled = link && o.value !== "leitor";  // link externo: só leitura
    if (link) papel.value = "leitor";
  };
  alvo.addEventListener("change", ajustarPrazo);
  const corpoDoPedido = (confirmar) => {
    const [tipo, id] = alvo.value.split(":");
    const corpo = { tipo, alvo_id: id || null, papel: papel.value, confirmar_sem_verificacao: !!confirmar };
    if (expira.value) corpo.expira_em_horas = Number(expira.value);
    return corpo;
  };
  /** A confirmação de compartilhar sem verificação: só com a caixa marcada o botão libera. */
  const pedirConfirmacao = (mensagem, seguirAssim, extra = null) => {
    const cx = el("input", { type: "checkbox", id: "conf-comp-" + uuid() });
    const seguir = botao("Compartilhar mesmo assim", { classe: "perigo pequeno", desativado: true, onclick: seguirAssim });
    cx.addEventListener("change", () => { seguir.disabled = !cx.checked; });
    msg.append(el("div", { class: "alerta alerta-aviso", role: "alert" }, el("p", { texto: mensagem }), extra,
      el("label", { class: "caixa-confirmacao", for: cx.id }, cx, el("span", { texto: extra ? "Entendo o risco e quero compartilhar estas versões assim mesmo." :
        "Entendo o risco e quero compartilhar esta versão assim mesmo." })), seguir));
  };
  // Vários: o aviso de tarja aparece uma vez, com a lista, antes de qualquer envio. `aceitos` são os que a pessoa já confirmou.
  const feitos = [], falhas = [];
  const semVerificacao = (arquivos, aceitos, mensagem) => pedirConfirmacao(mensagem, () => enviarVarios(new Set([...aceitos, ...arquivos.map((a) => a.id)])),
    el("ul", { class: "lista-nomes" }, arquivos.map((a) => el("li", { texto: a.nome }))));
  const enviarVarios = async (aceitos) => {
    const com = alvo.selectedOptions[0].textContent, pedido = corpoDoPedido(false);   // lidos uma vez: valem para todos
    msg.replaceChildren();
    botaoC.disabled = true;
    falhas.length = 0;   // quem falhou é tentado de novo: entra uma vez só
    const recusados = [];
    for (const a of varios.filter((x) => !feitos.includes(x))) {
      try { await api("POST", `/api/v1/arquivos/${a.id}/compartilhamentos`, { ...pedido, confirmar_sem_verificacao: aceitos.has(a.id) }); feitos.push(a); }
      catch (e) {
        if (e.codigo === "verificacao_recomendada") recusados.push(a);
        else falhas.push({ a, motivo: e.message });
      }
    }
    botaoC.disabled = false;
    if (feitos.length) msg.append(el("div", { class: "alerta alerta-ok" },
      el("p", { texto: `Compartilhado com ${com} como ${PAPEL[pedido.papel].toLowerCase()}: ${plural(feitos.length, "arquivo", "arquivos")}.` })));
    if (falhas.length) msg.append(el("div", { class: "alerta alerta-erro", role: "alert" }, el("p", { texto: "Não compartilhados:" }),
      el("ul", { class: "lista-nomes" }, falhas.map(({ a, motivo }) => el("li", { texto: `${a.nome}: ${motivo}` })))));
    if (recusados.length) semVerificacao(recusados, aceitos, "A verificação de tarjas destes mudou e não está “sem indícios”. Verifique antes ou confirme.");
  };
  const comecar = () => {
    msg.replaceChildren();
    feitos.length = 0;
    const pendentes = varios.filter((a) => ((a.versao_atual && a.versao_atual.verificacao) || {}).estado !== "sem_indicios");
    if (pendentes.length) semVerificacao(pendentes, [], `${plural(pendentes.length, "arquivo não tem", "arquivos não têm")} verificação de tarjas ` +
      "“sem indícios”. Trechos que parecem cobertos podem continuar no conteúdo. Verifique antes de compartilhar ou confirme.");
    else enviarVarios(new Set());
  };
  const enviar = async (confirmar) => {
    const [tipo] = alvo.value.split(":");
    msg.replaceChildren();
    if (!tipo) { msg.append(el("p", { class: "erro", texto: "Escolha com quem compartilhar." })); alvo.focus(); return; }
    if (varios) { comecar(); return; }
    botaoC.disabled = true;
    try {
      const r = await api("POST", `/api/v1/arquivos/${d.id}/compartilhamentos`, corpoDoPedido(confirmar));
      if (r.url) {
        msg.append(el("div", { class: "segredo" }, el("p", { class: "segredo-titulo", texto: "Link criado" }),
          el("code", { texto: r.url }), el("p", { class: "ajuda", texto: r.aviso || "" }),
          botao("Copiar link", { icone: "copiar", classe: "secundario pequeno", onclick: () => copiar(r.url, "Link copiado.") })));
        await recarregarLista(d, lista);
      } else {
        msg.append(el("div", { class: "alerta alerta-ok" },
          el("p", { texto: `Compartilhado com ${alvo.selectedOptions[0].textContent} como ${PAPEL[r.papel || papel.value].toLowerCase()}.` })));
        await recarregarLista(d, lista);
      }
    } catch (e) {
      if (e.codigo === "verificacao_recomendada") pedirConfirmacao(e.message, () => enviar(true));
      else msg.append(el("div", { class: "alerta alerta-erro", role: "alert" }, el("p", { texto: e.message })));
    } finally { botaoC.disabled = false; }
  };
  botaoC.addEventListener("click", () => enviar(false));
  // Vários: mudar a escolha desfaz o aviso pendente, para ninguém confirmar uma coisa e mandar outra.
  if (varios) for (const x of [alvo, papel, expira]) x.addEventListener("change", () => msg.replaceChildren());
  const lista = el("ul", { class: "lista-compartilhamentos" });
  c.append(el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Com quem" }), alvo),
    el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Pode" }), papel),
    el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Prazo do acesso" }), expira),
    botaoC, msg);
  if (varios) c.append(el("p", { class: "ajuda", texto: "Link externo é criado um arquivo por vez, no menu do arquivo." }));
  else c.append(el("h4", { class: "secao-painel", texto: "Acessos" }), lista);
  carregarAlvos();
  if (!varios) desenharLista(d, d.compartilhamentos || [], lista);
  return c;
}

async function recarregarLista(d, lista) {
  try { const r = await api("GET", `/api/v1/arquivos/${d.id}/compartilhamentos`); desenharLista(d, r.compartilhamentos, lista); }
  catch (e) { avisar(e.message, "erro"); }
}

function desenharLista(d, itens, lista) {
  lista.replaceChildren();
  const ativos = itens.filter((s) => s.ativo);
  const inativos = itens.filter((s) => !s.ativo);
  if (!itens.length) { lista.append(el("li", { class: "ajuda", texto: "Ainda não compartilhado." })); return; }
  for (const s of [...ativos, ...inativos]) {
    const nome = s.tipo === "link" ? "Link externo" : s.alvo;
    const ic = s.tipo === "link" ? "link" : s.tipo === "equipe" ? "equipe" : "usuario";
    let detalhe = s.ativo ? (s.expira_em ? `até ${quando(s.expira_em)}` : "sem prazo") : (s.revogado_em ? `revogado em ${quando(s.revogado_em)}` : "expirado");
    if (s.tipo === "link" && s.baixado !== undefined)
      detalhe += s.baixado ? ` · baixado ${plural(s.baixado, "vez", "vezes")}, a última em ${quando(s.ultimo_download)}` : " · ainda não baixado";
    let papelEl = el("span", { class: "sutil", texto: PAPEL[s.papel] || "" });
    if (s.ativo && s.tipo !== "link") {
      papelEl = el("select", { class: "seletor-papel", "aria-label": `Papel de ${nome}` });
      for (const p of ["leitor", "comentarista", "editor"]) papelEl.append(el("option", { value: p, texto: PAPEL[p] }));
      papelEl.value = s.papel || "comentarista";
      papelEl.addEventListener("change", async () => {
        try { await api("PATCH", "/api/v1/compartilhamentos/" + s.id, { papel: papelEl.value }); avisar(`${nome}: agora ${PAPEL[papelEl.value].toLowerCase()}.`, "ok"); }
        catch (e) { avisar(e.message, "erro"); }
        await recarregarLista(d, lista);
      });
    }
    lista.append(el("li", { class: "compartilhamento-item" + (s.ativo ? "" : " inativo") }, icone(ic, 16),
      el("span", { class: "compartilhamento-texto" }, el("span", { texto: nome }), el("span", { class: "sutil", texto: detalhe })),
      papelEl,
      s.ativo ? botao("Revogar", { icone: "fechar", classe: "fantasma pequeno perigo-texto", "aria-label": `Revogar acesso: ${nome}`, onclick: async () => {
        try { await api("DELETE", "/api/v1/compartilhamentos/" + s.id); avisar(`Acesso revogado: ${nome}.`, "ok"); await recarregarLista(d, lista); }
        catch (e) { avisar(e.message, "erro"); }
      } }) : null));
  }
}

// ------------------------------------------------------------------ ações
function conteudoAcoes(d) {
  const c = el("div", { class: "acoes-gaveta" });
  if (estado.nextcloud && estado.nextcloud.habilitado && estado.nextcloud.conectado && estado.nextcloud.exportar)
    c.append(botao("Enviar ao Nextcloud", { icone: "nuvem", classe: "secundario pequeno", onclick: () => exportarNextcloud(d) }));
  if (app.botoesEnvioNuvem) c.append(...app.botoesEnvioNuvem(d));
  if (d.sou_dono) {
    const item = () => app.arquivo(d.id) || { id: d.id, nome: d.nome, pasta: d.pasta };
    c.append(botao("Renomear", { icone: "renomear", classe: "secundario pequeno", onclick: () => app.renomearArquivo(item()) }),
      botao("Mover para pasta", { icone: "mover", classe: "secundario pequeno", onclick: () => app.moverArquivo(item()) }),
      botao("Excluir arquivo", { icone: "lixeira", classe: "perigo pequeno", onclick: () => excluir(d) }));
  }
  if (!c.childElementCount) c.append(el("p", { class: "ajuda", texto: "Nenhuma ação disponível para arquivos compartilhados com você." }));
  return c;
}

async function excluir(d) {
  const ok = await confirmarExplicito({
    titulo: "Excluir arquivo",
    mensagem: `“${d.nome}” vai para a lixeira e todos os compartilhamentos (inclusive links externos) serão revogados.`,
    caixa: "Confirmo que quero excluir este arquivo.", acao: "Excluir", perigo: true,
  });
  if (!ok) return;
  try {
    await api("DELETE", `/api/v1/arquivos/${d.id}?confirmar=true`);
    avisar(`“${d.nome}” foi excluído.`, "ok");
    if (estado.gaveta === d.id) app.fecharDetalhes();
    await app.carregarArquivos();
    app.atualizarTudo();
  } catch (e) { avisar(e.message, "erro"); }
}

app.excluirArquivo = (a) => excluir(a);

async function exportarNextcloud(d) {
  const r = await dialogo("Enviar ao Nextcloud", (corpo, fechar) => {
    const pasta = el("input", { type: "text", value: "/", autocomplete: "off", required: true });
    const cx = el("input", { type: "checkbox", id: "conf-nc-" + d.id });
    const enviar = botao("Enviar", { classe: "primario", desativado: true, tipo: "submit" });
    cx.addEventListener("change", () => { enviar.disabled = !cx.checked; });
    const form = el("form", { class: "formulario" },
      el("p", { class: "texto-dialogo", texto: `Uma cópia da versão atual de “${d.nome}” será gravada na sua conta Nextcloud${estado.nextcloud.usuario ? ` (${estado.nextcloud.usuario})` : ""}.` }),
      el("div", { class: "alerta alerta-aviso" }, el("p", { texto: "A cópia sai do controle de acesso da plataforma: compartilhamentos, revogações e auditoria daqui não valem para ela." })),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Pasta de destino no Nextcloud" }), pasta),
      el("label", { class: "caixa-confirmacao", for: cx.id }, cx, el("span", { texto: "Confirmo o envio desta cópia para fora da plataforma." })),
      el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }), enviar));
    form.addEventListener("submit", (ev) => { ev.preventDefault(); if (cx.checked) fechar({ pasta: pasta.value.trim() || "/" }); });
    corpo.append(form);
  });
  if (!r) return;
  try { await enviarANuvem("nextcloud", d.id, { pasta: r.pasta }); }
  catch (e) { avisar(e.message, "erro", { duracao: 10000 }); }
}
