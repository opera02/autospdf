// Comentários por arquivo (DOC-07): seção na gaveta de detalhes, com página opcional e respostas num só nível.
// Quem tem acesso ao arquivo lê os comentários; dono, editor e comentarista também comentam (DOC-09). O servidor decide o que
// cada pessoa pode resolver ou excluir.

import { $, api, app, avisar, botao, confirmarExplicito, el, plural, quando } from "./base.js";
import { icone } from "./icones.js";

const MAX_TEXTO = 4000;
const rascunhos = new Map(); // documento_id -> texto ainda não enviado (só na memória desta página)
let mostrarResolvidos = false;
let podeResponder = true;

/** Preenche `alvo` com os comentários de `d` (resposta de GET /arquivos/{id}); `aoContar(n)` recebe os que estão em aberto. */
app.montarComentarios = async (d, alvo, aoContar = () => {}) => {
  alvo.replaceChildren(el("p", { class: "ajuda", texto: "Carregando…" }));
  let itens;
  try { itens = (await api("GET", `/api/v1/arquivos/${d.id}/comentarios`)).comentarios; }
  catch (e) { alvo.replaceChildren(el("p", { class: "erro", texto: e.message })); return; }
  const recarregar = () => app.montarComentarios(d, alvo, aoContar);
  const raizes = itens.filter((k) => !k.resposta_a);
  const respostas = (id) => itens.filter((k) => k.resposta_a === id);
  const abertos = raizes.filter((k) => !k.resolvido_em);
  const resolvidos = raizes.filter((k) => k.resolvido_em);
  aoContar(abertos.length);
  podeResponder = d.sou_dono || ["editor", "comentarista"].includes(d.meu_papel);

  const lista = el("ul", { class: "lista-comentarios", "aria-label": "Comentários" });
  for (const k of mostrarResolvidos ? raizes : abertos) lista.append(conversa(d, k, respostas(k.id), recarregar));
  alvo.replaceChildren();
  if (lista.childElementCount) alvo.append(lista);
  else alvo.append(el("p", { class: "ajuda", texto: raizes.length ? "Nenhum comentário em aberto." : "Ainda não há comentários neste arquivo." }));
  if (resolvidos.length) alvo.append(botao(mostrarResolvidos ? "Ocultar resolvidos" : `Mostrar ${plural(resolvidos.length, "resolvido", "resolvidos")}`,
    { classe: "fantasma pequeno", onclick: () => { mostrarResolvidos = !mostrarResolvidos; recarregar(); } }));
  if (podeResponder) alvo.append(novoComentario(d, recarregar));
  else alvo.append(el("p", { class: "ajuda", texto: "Você recebeu este arquivo como leitor: pode ler os comentários, mas não comentar." }));
  alvo.append(el("p", { class: "ajuda", texto: "Todas as pessoas com acesso ao arquivo veem os comentários. Eles não entram no PDF." }));
};

/** Abre a gaveta de detalhes já na seção de comentários. */
app.abrirComentarios = async (docId) => {
  await app.abrirDetalhes(docId);
  const s = $("#secao-comentarios");
  if (!s) return;
  s.open = true;
  s.scrollIntoView({ block: "start" });
  const t = s.querySelector("textarea");
  if (t) t.focus({ preventScroll: true });
};

function conversa(d, raiz, respostas, recarregar) {
  const li = el("li", { class: "comentario" + (raiz.resolvido_em ? " resolvido" : "") }, mensagem(d, raiz, recarregar, respostas.length));
  if (respostas.length) li.append(el("ul", { class: "respostas-comentario", "aria-label": "Respostas" },
    ...respostas.map((r) => el("li", {}, mensagem(d, r, recarregar, 0)))));
  return li;
}

function mensagem(d, k, recarregar, qtdRespostas) {
  const autor = (k.autor && k.autor.nome) || "Pessoa removida";
  const versao = k.versao_id && (d.versoes || []).find((v) => v.id === k.versao_id);
  const bloco = el("article", { class: "comentario-mensagem", "aria-label": `Comentário de ${autor}` });
  const topo = el("div", { class: "comentario-topo" }, el("strong", { texto: autor }), el("time", { class: "sutil", datetime: k.criado_em, texto: quando(k.criado_em) }));
  bloco.append(topo);
  if (k.pagina) bloco.append(versao
    ? botao(`Página ${k.pagina}${versao.id === d.versoes[0].id ? "" : ` da v${versao.numero}`}`, { icone: "marcador", classe: "link comentario-pagina", titulo: "Abrir esta página no visualizador",
      onclick: () => app.irParaPagina(d, versao, k.pagina) })
    : el("span", { class: "sutil", texto: `Página ${k.pagina}` }));
  bloco.append(el("p", { class: "comentario-texto", texto: k.texto }));
  if (k.resolvido_em) bloco.append(el("p", { class: "sutil comentario-resolvido" }, icone("check", 12),
    el("span", { texto: `Resolvido${k.resolvido_por ? ` por ${k.resolvido_por}` : ""} em ${quando(k.resolvido_em)}` })));

  const acoes = el("div", { class: "linha-botoes" });
  const tentar = async (b, f) => {
    b.disabled = true;
    try { await f(); await recarregar(); } catch (e) { avisar(e.message, "erro"); b.disabled = false; }
  };
  if (podeResponder && !k.resposta_a && !k.resolvido_em) acoes.append(botao("Responder", { icone: "responder", classe: "fantasma mini", onclick: (ev) => {
    if (bloco.querySelector(".formulario-comentario")) return;
    const f = formulario({ rotulo: `Resposta a ${autor}`, acao: "Responder", aoCancelar: () => { f.remove(); ev.target.closest("button").focus(); },
      enviar: async (texto) => { await api("POST", `/api/v1/arquivos/${d.id}/comentarios`, { texto, resposta_a: k.id }); await recarregar(); } });
    bloco.append(f);
    f.querySelector("textarea").focus();
  } }));
  if (k.pode_resolver) {
    const b = botao(k.resolvido_em ? "Reabrir" : "Resolver", { icone: k.resolvido_em ? "atualizar" : "check", classe: "fantasma mini",
      onclick: () => tentar(b, () => api("PATCH", "/api/v1/comentarios/" + k.id, { resolvido: !k.resolvido_em })) });
    acoes.append(b);
  }
  if (k.pode_excluir) {
    const b = botao("Excluir", { icone: "lixeira", classe: "fantasma mini perigo-texto", onclick: async () => {
      const ok = await confirmarExplicito({ titulo: "Excluir comentário",
        mensagem: qtdRespostas ? `O comentário de ${autor} e ${plural(qtdRespostas, "resposta", "respostas")} serão excluídos.` : `O comentário de ${autor} será excluído.`,
        caixa: "Confirmo a exclusão.", acao: "Excluir", perigo: true });
      if (ok) tentar(b, () => api("DELETE", "/api/v1/comentarios/" + k.id));
    } });
    acoes.append(b);
  }
  if (acoes.childElementCount) bloco.append(acoes);
  return bloco;
}

function novoComentario(d, recarregar) {
  const v = d.versoes[0];
  const aberta = app.paginaVisualizada && app.paginaVisualizada(d.id);
  const pagina = el("input", { type: "number", min: "1", max: v.paginas ? String(v.paginas) : null, value: aberta ? String(aberta) : "", placeholder: "Todas", class: "campo-curto" });
  return formulario({
    rotulo: "Novo comentário", acao: "Comentar", inicial: rascunhos.get(d.id) || "", aoEscrever: (t) => rascunhos.set(d.id, t),
    extra: el("label", { class: "campo-linha" }, el("span", { class: "rotulo", texto: "Página (opcional)" }), pagina),
    enviar: async (texto) => {
      const corpo = { texto, versao_id: v.id };
      if (pagina.value) corpo.pagina = Number(pagina.value);
      await api("POST", `/api/v1/arquivos/${d.id}/comentarios`, corpo);
      rascunhos.delete(d.id);
      await recarregar();
    },
  });
}

function formulario({ rotulo, acao, enviar, inicial = "", aoEscrever, aoCancelar, extra }) {
  const texto = el("textarea", { rows: "3", maxlength: String(MAX_TEXTO), required: true });
  texto.value = inicial;
  const erro = el("p", { class: "erro", role: "alert" });
  const b = botao(acao, { classe: "primario pequeno", tipo: "submit" });
  if (aoEscrever) texto.addEventListener("input", () => aoEscrever(texto.value));
  const f = el("form", { class: "formulario-comentario", novalidate: true },
    el("label", { class: "campo" }, el("span", { class: "rotulo", texto: rotulo }), texto), extra, erro,
    el("div", { class: "linha-botoes" }, b, aoCancelar ? botao("Cancelar", { classe: "fantasma pequeno", onclick: aoCancelar }) : null));
  f.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    erro.textContent = "";
    if (!texto.value.trim()) { erro.textContent = "Escreva o comentário."; texto.focus(); return; }
    b.disabled = true;
    try { await enviar(texto.value.trim()); } catch (e) { erro.textContent = e.message; b.disabled = false; }
  });
  return f;
}
