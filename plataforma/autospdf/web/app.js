// AutosPDF — ponto de entrada da interface web: sessão, trilho de navegação e troca de seções.
// Layout inspirado no Stirling-PDF v2 (MIT): trilho de acesso rápido, painel de ferramentas e bancada.

import { $, api, app, avisar, el, estado, fecharMenu } from "./base.js";
import { icone } from "./icones.js";
import "./bancada.js";
import "./varios.js";
import "./ferramentas.js";
import "./assinatura.js";
import "./campos.js";
import "./automacoes.js";
import "./visualizador.js";
import "./desenho.js";
import "./revisao_ocr.js";
import "./editor_texto.js";
import "./detalhes.js";
import "./comentarios.js";
import "./pedidos.js";
import "./envio_celular.js";
import "./assistente.js";
import "./paineis.js";
import "./nextcloud.js";
import "./nuvens.js";
import { lerRetornoSSO, prepararLoginUnico } from "./login_unico.js";

// ------------------------------------------------------------------ tema
function aplicarTema(t) {
  document.documentElement.setAttribute("data-theme", t === "dark" ? "dark" : "light");
  try { localStorage.setItem("autospdf.tema", t === "dark" ? "dark" : "light"); } catch { /* modo privado */ }
}
app.temaAtual = () => document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
app.definirTema = (t) => {
  aplicarTema(t);
  desenharTrilho();
  api("PATCH", "/api/v1/eu/preferencias", { tema: t }).catch(() => {}); // melhor esforço
  if (app.aoMudarTema) app.aoMudarTema();
};

// ------------------------------------------------------------------ sessão
function mostrarTela(id) {
  for (const t of ["tela-login", "tela-troca-senha"]) $("#" + t).hidden = t !== id;
  $("#app").hidden = id !== "app";
  // Os avisos ficam fora de #app e citam nomes de arquivos: não podem aparecer sobre as telas de entrada.
  const avisos = $("#avisos");
  if (id !== "app") avisos.replaceChildren();
  avisos.hidden = id !== "app";
  if (id !== "app") app.esquecerImpressao();
}

app.mostrarLogin = () => {
  // Diálogos e menus ficam acima de qualquer tela.
  fecharMenu(false);
  for (const d of document.querySelectorAll("dialog[open]")) d.close();
  mostrarTela("tela-login");
  setTimeout(() => {
    const unico = $("#login-unico");
    const alvo = unico && !unico.hidden ? unico.querySelector("a") : $("#form-login input[name=email]");
    if (alvo) alvo.focus();
  }, 0);
};

const MOTIVO_TROCA = "Por segurança, defina uma nova senha antes de continuar.";

app.exigirTrocaSenha = (motivo) => {
  const jaVisivel = !$("#tela-troca-senha").hidden;
  $("#motivo-troca").textContent = motivo || MOTIVO_TROCA;
  if (jaVisivel) return;
  if (estado.gaveta && app.fecharDetalhes) app.fecharDetalhes();
  for (const d of document.querySelectorAll("dialog[open]")) d.close();
  mostrarTela("tela-troca-senha");
  setTimeout(() => $("#form-troca-obrigatoria input[name=atual]").focus(), 0);
};

// Contrato: `usuario.deve_trocar_senha` na resposta do login e `deve_trocar_senha` em GET /api/v1/eu.
const precisaTrocar = (o) => !!(o && o.deve_trocar_senha === true);

// ------------------------------------------------------------------ posição da tela (F5)
// Recarregar a página volta para onde a pessoa estava. Fica no sessionStorage, que é só desta aba, nunca no endereço. Nomes são
// sigilosos e não saem da memória: vão os identificadores e, da pasta, um resumo de 32 bits. O texto da busca não é guardado.
const POSICAO = "autospdf.posicao";
let posicaoLida = false; // antes disso, ou de saída, a tela não tem nada que valha a pena guardar

const resumoDoNome = (nome) => [...nome].reduce((h, c) => Math.imul(h ^ c.codePointAt(0), 0x01000193) >>> 0, 0x811c9dc5);

function guardarPosicao() {
  if (!posicaoLida || !estado.eu) return;
  const p = { conta: estado.eu.id, secao: estado.secao, subpaginas: app.subpaginas(), vista: estado.vista, ferramenta: estado.ferramenta,
    pasta: estado.pasta && resumoDoNome(estado.pasta), dono: estado.dono && estado.dono.id, selecao: estado.selecao.map((s) => s.documento_id),
    ativo: estado.ativo, leitura: app.leitura(), area: $("#app").dataset.area };
  try { sessionStorage.setItem(POSICAO, JSON.stringify(p)); } catch { /* modo privado ou sem espaço */ }
}
window.addEventListener("pagehide", guardarPosicao);

function esquecerPosicao() {
  posicaoLida = false;
  try { sessionStorage.removeItem(POSICAO); } catch { /* sem armazenamento */ }
}

/** Põe no estado o que estava aberto antes de recarregar e devolve a posição; `carregarArquivos` tira o que não existe mais. */
async function lerPosicao() {
  if (posicaoLida) return null; // a sessão expirou com a página aberta: está tudo na memória
  posicaoLida = true;
  let p = null;
  try { p = JSON.parse(sessionStorage.getItem(POSICAO)); } catch { /* sem armazenamento, ou gravada por outra versão */ }
  if (!p || p.conta !== estado.eu.id || !(p.secao === "conta" || SECOES.some((s) => s.id === p.secao && (!s.admin || estado.eu.papel === "admin")))) return null;
  if (ESCOPO[p.secao]) estado.escopo = ESCOPO[p.secao];
  if (["visualizador", "paginas"].includes(p.vista) || app.vistaExterna(p.vista)) estado.vista = p.vista;
  if (p.pasta || p.dono) {
    try { estado.resumo = await api("GET", "/api/v1/arquivos/resumo"); } catch { /* fica sem o filtro */ }
    estado.pasta = app.listarPastas().find((c) => resumoDoNome(c) === p.pasta) || null;
    estado.dono = estado.resumo.donos.find((d) => d.id === p.dono) || null;
  }
  estado.selecao = (Array.isArray(p.selecao) ? p.selecao : []).map((id) => ({ documento_id: id }));
  estado.ativo = p.ativo || null;
  estado.ferramenta = estado.regioesDe = p.ferramenta || null;
  app.subpaginas(p.subpaginas || {});
  if (p.leitura) app.leitura(p.leitura);
  return p;
}

async function iniciar(respostaLogin) {
  const contaAnterior = estado.eu && estado.eu.id; // preenchida quando a sessão expirou com a página aberta
  try { estado.eu = await api("GET", "/api/v1/eu"); }
  catch (e) {
    if (e.status === 401 || e.status === 0) app.mostrarLogin();
    else if (e.codigo !== "troca_senha_obrigatoria") { app.mostrarLogin(); $("#erro-login").textContent = e.message; }
    return;
  }
  // Outra conta na mesma aba: recarrega para não sobrar nada da anterior na memória dos módulos nem na página.
  if (contaAnterior && estado.eu.id !== contaAnterior) { esquecerPosicao(); location.reload(); return; }
  if (precisaTrocar(respostaLogin) || precisaTrocar(respostaLogin && respostaLogin.usuario) || precisaTrocar(estado.eu)) {
    app.exigirTrocaSenha(); return;
  }
  let temaSalvo = null;
  try { temaSalvo = localStorage.getItem("autospdf.tema"); } catch { /* sem armazenamento */ }
  if (!temaSalvo && estado.eu.preferencias && estado.eu.preferencias.tema) aplicarTema(estado.eu.preferencias.tema);
  try { estado.operacoes = (await api("GET", "/api/v1/operacoes")).operacoes; }
  catch (e) { estado.operacoes = []; }
  const posicao = await lerPosicao();
  mostrarTela("app");
  if (app.detectarNextcloud) app.detectarNextcloud();
  if (app.detectarNuvens) app.detectarNuvens();
  await app.detectarIA();
  await app.carregarArquivos();
  if (posicao) estado.secao = posicao.secao;
  ir(estado.secao || "ferramentas");
  if (posicao && ["painel", "bancada"].includes(posicao.area)) mostrarArea(posicao.area);
  app.retomarTransferencias();
  if (app.retornoNuvem) app.retornoNuvem(); // voltando da página de login do Google ou do Microsoft
}

$("#form-login").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = new FormData(ev.target);
  const erro = $("#erro-login");
  erro.textContent = "";
  $("#erro-sso").textContent = "";
  if (!f.get("email") || !f.get("senha")) { erro.textContent = "Informe e-mail e senha."; return; }
  const b = ev.target.querySelector("button[type=submit]");
  b.disabled = true;
  try {
    const r = await api("POST", "/api/v1/sessao", { email: f.get("email"), senha: f.get("senha") });
    ev.target.reset();
    await iniciar(r);
  } catch (e) { erro.textContent = e.message; }
  finally { b.disabled = false; }
});

$("#form-troca-obrigatoria").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target.elements;
  const erro = $("#erro-troca");
  erro.textContent = "";
  const falhar = (msg, campo) => { erro.textContent = msg; if (campo) campo.focus(); };
  if (!f.atual.value) return falhar("Informe a senha atual.", f.atual);
  if (f.nova.value.length < 12) return falhar("A nova senha precisa ter pelo menos 12 caracteres.", f.nova);
  if (f.nova.value === f.atual.value) return falhar("A nova senha precisa ser diferente da atual.", f.nova);
  if (f.nova.value !== f.repetir.value) return falhar("As duas senhas novas não são iguais.", f.repetir);
  const b = ev.target.querySelector("button[type=submit]");
  b.disabled = true;
  try {
    await api("POST", "/api/v1/eu/senha", { atual: f.atual.value, nova: f.nova.value });
    ev.target.reset();
    $("#motivo-troca").textContent = MOTIVO_TROCA;
    await iniciar();
    avisar("Senha alterada. Bem-vindo(a) ao AutosPDF.", "ok");
  } catch (e) {
    falhar(e.message);
    if (e.codigo === "senha_repetida") { f.nova.value = ""; f.repetir.value = ""; f.nova.focus(); }
  } finally { b.disabled = false; }
});
$("#sair-troca").addEventListener("click", () => app.sair());

app.sair = async () => {
  try { await api("DELETE", "/api/v1/sessao"); } catch { /* a sessão pode já ter expirado */ }
  esquecerPosicao();
  location.reload();
};

// ------------------------------------------------------------------ trilho (quick access bar)
const SECOES = [
  { id: "ferramentas", rotulo: "Ferra\u00admentas", icone: "ferramentas", titulo: "Ferramentas de PDF" },
  { id: "arquivos", rotulo: "Arquivos", icone: "pasta", titulo: "Meus arquivos" },
  { id: "compartilhados", rotulo: "Compar\u00adtilhados", icone: "compartilhado", titulo: "Compartilhados comigo" },
  { id: "atividade", rotulo: "Atividade", icone: "atividade", titulo: "Trabalhos e histórico" },
  { id: "admin", rotulo: "Admin", icone: "escudo", titulo: "Administração", admin: true },
];

function itemTrilho(s) {
  const ativo = estado.secao === s.id;
  const b = el("button", { type: "button", class: "trilho-item", "aria-current": ativo ? "page" : null, title: s.titulo,
    "aria-label": s.titulo, onclick: () => ir(s.id) });
  b.append(el("span", { class: "trilho-icone" }, icone(s.icone, 20)), el("span", { class: "trilho-rotulo", texto: s.rotulo, "aria-hidden": "true" }));
  return b;
}

function desenharTrilho() {
  const t = $("#trilho");
  if (!t || !estado.eu) return;
  t.replaceChildren();
  const marca = el("button", { type: "button", class: "trilho-marca", title: "AutosPDF — início", "aria-label": "AutosPDF — ir para Ferramentas",
    onclick: () => ir("ferramentas") }, el("img", { src: "/web/icone.svg", alt: "", width: "30", height: "30" }));
  const grupo = el("div", { class: "trilho-grupo" });
  for (const s of SECOES) if (!s.admin || estado.eu.papel === "admin") grupo.append(itemTrilho(s));
  const escuro = app.temaAtual() === "dark";
  const tema = el("button", { type: "button", class: "trilho-item so-no-computador", "aria-pressed": escuro ? "true" : "false",
    title: escuro ? "Usar tema claro" : "Usar tema escuro", "aria-label": "Tema escuro", onclick: () => app.definirTema(escuro ? "light" : "dark") },
  el("span", { class: "trilho-icone" }, icone(escuro ? "sol" : "lua", 20)), el("span", { class: "trilho-rotulo", texto: "Tema", "aria-hidden": "true" }));
  const iniciais = (estado.eu.nome || "?").split(/\s+/).filter((x) => /\p{L}/u.test(x[0] || "")).slice(0, 2).map((x) => x[0].toUpperCase()).join("") || "?";
  const conta = el("button", { type: "button", class: "trilho-item", "aria-current": estado.secao === "conta" ? "page" : null,
    title: "Conta: " + estado.eu.nome, "aria-label": "Minha conta", onclick: () => ir("conta") },
  el("span", { class: "trilho-avatar", texto: iniciais, "aria-hidden": "true" }), el("span", { class: "trilho-rotulo", texto: "Conta", "aria-hidden": "true" }));
  t.append(marca, grupo, el("div", { class: "trilho-rodape" }, tema, conta));
}

// ------------------------------------------------------------------ telas estreitas
// No celular só cabe uma área por vez: o painel (ferramentas, pastas, menus) ou a bancada. O CSS decide pela largura;
// aqui fica só qual das duas está à vista. Em telas largas o atributo não tem efeito.
function mostrarArea(area) {
  $("#app").dataset.area = area;
  for (const b of $("#alternador").children) {
    b.classList.toggle("ativo", b.dataset.area === area);
    b.setAttribute("aria-pressed", b.dataset.area === area ? "true" : "false");
    if (b.dataset.area === "bancada") b.textContent = ESCOPO[estado.secao] ? "Documentos" : "Conteúdo";
  }
}
app.mostrarArea = mostrarArea;
$("#alternador").addEventListener("click", (ev) => { const b = ev.target.closest("[data-area]"); if (b) mostrarArea(b.dataset.area); });
$("#painel").addEventListener("click", (ev) => { if (ev.target.closest(".nav-item")) mostrarArea("bancada"); });
// Abrir um documento, as páginas ou os detalhes a partir do painel leva à área em que eles aparecem.
new MutationObserver((mudancas) => {
  for (const m of mudancas) {
    const abriu = m.target.id === "gaveta" ? !m.target.hidden
      : m.oldValue !== m.target.dataset.vista && ["visualizador", "paginas"].includes(m.target.dataset.vista);
    if (abriu) mostrarArea("bancada");
  }
}).observe($("#principal"), { subtree: true, attributes: true, attributeOldValue: true, attributeFilter: ["data-vista", "hidden"] });

// ------------------------------------------------------------------ seções
const ESCOPO = { ferramentas: "todos", arquivos: "meus", compartilhados: "compartilhados" };

function ir(secao, opcoes = {}) {
  if (secao === "admin" && (!estado.eu || estado.eu.papel !== "admin")) secao = "ferramentas";
  const mudou = estado.secao !== secao;
  estado.secao = secao;
  if (ESCOPO[secao]) {
    estado.escopo = ESCOPO[secao];
    if (mudou) { estado.pasta = null; estado.dono = null; }
    if (opcoes.vista) estado.vista = opcoes.vista;
    if (app.vistaExterna(estado.vista) && secao !== "arquivos") estado.vista = "arquivos";
  }
  desenharTrilho();
  desenharSecao();
  mostrarArea(["arquivos", "compartilhados"].includes(secao) ? "bancada" : "painel");
  if (mudou && opcoes.foco !== false) {
    const alvo = secao === "ferramentas" ? $("#busca-ferramentas") : $("#principal");
    if (alvo) alvo.focus();
  }
}
app.ir = ir;

function desenharSecao() {
  const painel = $("#painel");
  const barra = $("#barra-bancada");
  const conteudo = $("#conteudo");
  const moldura = $("#app");
  moldura.dataset.secao = estado.secao;
  if (ESCOPO[estado.secao]) {
    painel.hidden = false;
    if (estado.secao === "ferramentas") app.painelFerramentas(painel);
    else app.painelBiblioteca(painel);
    app.desenharBarra(barra);
    app.desenharVista(conteudo);
  } else {
    if (estado.gaveta) app.fecharDetalhes();
    painel.hidden = false;
    ({ atividade: app.secaoAtividade, admin: app.secaoAdmin, conta: app.secaoConta })[estado.secao](painel, barra, conteudo);
  }
}
app.desenharSecao = desenharSecao;

/** Redesenha o que depende da lista de arquivos ou da seleção, sem trocar de seção. */
app.atualizarTudo = () => {
  if (!ESCOPO[estado.secao]) return;
  if (estado.secao === "ferramentas") app.atualizarSelecaoFerramenta();
  else app.painelBiblioteca($("#painel"));
  app.desenharBarra($("#barra-bancada"));
  app.desenharVista($("#conteudo"));
};

// Atalho: Esc fecha a gaveta de detalhes.
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && estado.gaveta && !document.querySelector("dialog[open]")) app.fecharDetalhes();
});

lerRetornoSSO();
prepararLoginUnico();
iniciar();
