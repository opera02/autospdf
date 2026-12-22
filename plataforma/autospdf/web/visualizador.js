// Visualizador (páginas do arquivo, marcadores, destaques de achados e desenho de áreas a tarjar)
// e editor de páginas (reordenar, girar, excluir e aplicar como nova versão).

import { $, api, app, avisar, botao, confirmarExplicito, el, estado, executarOperacao, imagemPreguicosa, operacao, plural, SITUACAO, vazio } from "./base.js";
import { icone } from "./icones.js";

const A4 = [595.28, 841.89];
const infoCache = new Map();

// ------------------------------------------------------------------ informações de página
/** { paginas, tamanhos: [[l,a]...] | null, real } — usa GET …/paginas quando o servidor oferece. */
export function infoPaginas(versao) {
  if (infoCache.has(versao.id)) return infoCache.get(versao.id);
  const p = (async () => {
    const reserva = { paginas: versao.paginas || 1, tamanhos: null, real: false };
    if (estado.recursos.paginas === false) return reserva;
    try {
      const r = await api("GET", `/api/v1/versoes/${versao.id}/paginas`);
      estado.recursos.paginas = true;
      return { paginas: r.paginas, tamanhos: Array.isArray(r.tamanhos) ? r.tamanhos : null, real: true };
    } catch (e) {
      if (e.indisponivel) estado.recursos.paginas = false;
      infoCache.delete(versao.id);
      return reserva;
    }
  })();
  infoCache.set(versao.id, p);
  return p;
}

const larguraPedida = (px) => Math.max(80, Math.min(1200, Math.ceil((px * (window.devicePixelRatio || 1)) / 100) * 100));

function caminhoPagina(versaoId, n, larguraPx) {
  if (estado.recursos.paginas) return `/api/v1/versoes/${versaoId}/paginas/${n}/miniatura?largura=${larguraPedida(larguraPx)}`;
  return n === 1 ? `/api/v1/versoes/${versaoId}/miniatura` : null;
}

function tamanhoPagina(info, n) {
  const t = info.tamanhos && info.tamanhos[n - 1];
  return t && t[0] > 0 && t[1] > 0 ? t : null;
}

/** Estima o tamanho em pontos a partir da proporção da imagem (quando o servidor não informa). */
function estimarTamanho(img) {
  const prop = img.naturalHeight / img.naturalWidth;
  if (!prop || !isFinite(prop)) return A4;
  const largura = Math.abs(prop - 1.294) < 0.03 ? 612 : Math.abs(1 / prop - 1.294) < 0.03 ? 792 : Math.abs(prop - 1 / 1.414) < 0.03 ? 841.89 : 595.28;
  return [largura, largura * prop];
}

/** Página (imagem) com camada de sobreposição posicionada em frações da página. */
function caixaPagina(versaoId, n, info, larguraPx, { classe = "" } = {}) {
  const tam = tamanhoPagina(info, n);
  const caixa = el("div", { class: ("pagina-caixa " + classe).trim(), dados: { pagina: String(n) } });
  caixa.style.aspectRatio = tam ? `${tam[0]} / ${tam[1]}` : `${A4[0]} / ${A4[1]}`;
  caixa.dataset.largura = String(tam ? tam[0] : A4[0]);
  caixa.dataset.altura = String(tam ? tam[1] : A4[1]);
  caixa.dataset.estimado = tam ? "" : "1";
  const caminho = caminhoPagina(versaoId, n, larguraPx);
  if (caminho) {
    const img = imagemPreguicosa(caminho, `Página ${n}`, "pagina-img");
    img.addEventListener("carregou", () => {
      if (!tam) {
        const [l, a] = estimarTamanho(img);
        caixa.style.aspectRatio = `${l} / ${a}`;
        caixa.dataset.largura = String(l); caixa.dataset.altura = String(a);
        caixa.dispatchEvent(new Event("redimensionou"));
      }
    });
    img.addEventListener("falhou", () => caixa.append(el("span", { class: "pagina-indisponivel", texto: "Imagem indisponível" })));
    caixa.append(img);
  } else {
    caixa.append(el("span", { class: "pagina-indisponivel" }, icone("pdf", 26), el("span", { texto: `Página ${n}` }),
      el("span", { class: "sutil", texto: "Pré-visualização indisponível neste servidor" })));
  }
  caixa.append(el("div", { class: "camada" }));
  return caixa;
}

/** Retângulo de achado: [x0, y0, x1, y1] em pontos, origem no canto superior esquerdo da página. */
function posicionarAchado(caixa, ret, elemento) {
  const L = Number(caixa.dataset.largura), A = Number(caixa.dataset.altura);
  const [x0, y0, x1, y1] = ret;
  elemento.style.left = `${(Math.min(x0, x1) / L) * 100}%`;
  elemento.style.top = `${(Math.min(y0, y1) / A) * 100}%`;
  elemento.style.width = `${(Math.abs(x1 - x0) / L) * 100}%`;
  elemento.style.height = `${(Math.abs(y1 - y0) / A) * 100}%`;
}

function desenharAchados(caixa, achados) {
  const camada = caixa.querySelector(".camada");
  const marcar = () => {
    for (const x of camada.querySelectorAll(".destaque-achado")) x.remove();
    for (const a of achados) {
      if (!Array.isArray(a.retangulo) || a.retangulo.length !== 4) continue;
      const d = el("div", { class: "destaque-achado", title: `${a.descricao} (página ${a.pagina})` });
      posicionarAchado(caixa, a.retangulo, d);
      camada.append(d);
    }
  };
  marcar();
  caixa.addEventListener("redimensionou", marcar);
}

/** Lista de achados agrupados por página, cada página com a miniatura e as regiões destacadas. */
app.listaAchados = (versaoId, achados) => {
  const lista = el("div", { class: "lista-achados" });
  const porPagina = new Map();
  for (const a of achados) { if (!porPagina.has(a.pagina)) porPagina.set(a.pagina, []); porPagina.get(a.pagina).push(a); }
  for (const [pagina, itens] of [...porPagina.entries()].sort((x, y) => x[0] - y[0])) {
    const bloco = el("div", { class: "achado-pagina" });
    const miniatura = el("div", { class: "achado-miniatura" });
    const textos = el("ul", { class: "achado-textos" });
    for (const a of itens) {
      const r = (a.retangulo || []).map((x) => Math.round(x));
      textos.append(el("li", {}, el("strong", { texto: `Página ${a.pagina}: ` }), a.descricao,
        r.length === 4 ? el("span", { class: "sutil bloco", texto: `Região de (${r[0]}, ${r[1]}) a (${r[2]}, ${r[3]}) pt, a partir do canto superior esquerdo.` }) : null,
        a.texto_extraivel ? el("span", { class: "sutil bloco", texto: "O texto sob a tarja ainda pode ser extraído." }) : null));
    }
    bloco.append(miniatura, textos);
    lista.append(bloco);
    infoPaginas({ id: versaoId, paginas: null }).then((info) => {
      const caixa = caixaPagina(versaoId, pagina, info, 180, { classe: "pequena" });
      miniatura.append(caixa);
      desenharAchados(caixa, itens);
      if (caixa.dataset.estimado) miniatura.append(el("span", { class: "sutil bloco", texto: "Posição aproximada." }));
    });
  }
  return lista;
};

// ------------------------------------------------------------------ escolha do arquivo ativo
function arquivoAtivo() {
  let a = estado.ativo && app.arquivo(estado.ativo);
  if (!a && estado.selecao.length) { a = app.arquivo(estado.selecao[0].documento_id); if (a) estado.ativo = a.id; }
  return a || null;
}

function seletorArquivo(atual, aoTrocar) {
  const ids = new Set([...estado.selecao.map((s) => s.documento_id)]);
  if (atual) ids.add(atual.id);
  const s = el("select", { class: "seletor-arquivo", "aria-label": "Arquivo exibido" });
  const grupoSel = el("optgroup", { label: "Selecionados" });
  for (const id of ids) { const a = app.arquivo(id); if (a) grupoSel.append(el("option", { value: a.id, texto: a.nome })); }
  const carregados = [...estado.disponiveis.values()].sort((x, y) => (x.criado_em < y.criado_em ? 1 : -1));
  const faltam = estado.resumo.meus + estado.resumo.compartilhados > carregados.length;
  const outros = el("optgroup", { label: faltam ? "Outros arquivos (só os já carregados; busque os demais em Arquivos)" : "Outros arquivos" });
  for (const a of carregados) if (!ids.has(a.id)) outros.append(el("option", { value: a.id, texto: a.nome }));
  s.append(grupoSel, outros);
  if (atual) s.value = atual.id;
  s.addEventListener("change", () => { estado.ativo = s.value; aoTrocar(); });
  return s;
}

function semArquivo(conteudo, texto) {
  conteudo.replaceChildren(el("div", { class: "vazio-grande" }, icone("olho", 32), el("h2", { texto: "Nenhum arquivo aberto" }), el("p", { texto }),
    estado.disponiveis.size ? seletorArquivo(null, () => app.desenharVista(conteudo)) : null,
    botao("Ir para Arquivos", { icone: "arquivos", classe: "secundario", onclick: () => { estado.vista = "arquivos"; app.desenharBarra($("#barra-bancada")); app.desenharVista(conteudo); } })));
}

// ------------------------------------------------------------------ visualizador
let zoom = 1;
let paginaPendente = null; // página a mostrar assim que o visualizador terminar de abrir
let vis = null; // { doc, versao, info, rolagem, caixas: Map(n -> caixa) }

app.vistaVisualizador = async (conteudo) => {
  const a = arquivoAtivo();
  if (!a) { vis = null; semArquivo(conteudo, "Selecione um arquivo na vista Arquivos ou escolha abaixo."); return; }
  const versao = (estado.versaoVisualizada && estado.versaoVisualizada.doc === a.id) ? estado.versaoVisualizada.versao : a.versao_atual;
  conteudo.replaceChildren(el("div", { class: "carregando" }, el("span", { class: "girando" }), el("span", { texto: "Abrindo…" })));
  const info = await infoPaginas(versao);
  if (conteudo.dataset.vista !== "visualizador") return;
  const anterior = vis && vis.doc === a.id && vis.versao.id === versao.id ? vis.rolagemTopo : 0;
  vis = { doc: a.id, versao, info, caixas: new Map(), rolagemTopo: anterior };

  const indicador = el("span", { class: "indicador-pagina", "aria-live": "polite", texto: `Página 1 de ${info.paginas}` });
  const irPara = el("input", { type: "number", min: "1", max: String(info.paginas), value: "1", class: "ir-para", "aria-label": "Ir para a página" });
  irPara.addEventListener("change", () => rolarPara(Number(irPara.value)));
  const barra = el("div", { class: "visualizador-barra" },
    seletorArquivo(a, () => { estado.versaoVisualizada = null; app.vistaVisualizador(conteudo); }),
    versao.id !== a.versao_atual.id ? el("span", { class: "selo selo-nao_verificada" }, `Versão v${versao.numero} (anterior) `,
      botao("Voltar para a versão atual", { classe: "link", onclick: () => { estado.versaoVisualizada = null; app.vistaVisualizador(conteudo); } })) : null,
    el("span", { class: "separador" }),
    botao("Página anterior", { icone: "cima", soIcone: true, classe: "fantasma", onclick: () => rolarPara(paginaAtual() - 1) }),
    irPara, el("span", { class: "sutil", texto: `de ${info.paginas}` }),
    botao("Próxima página", { icone: "baixo", soIcone: true, classe: "fantasma", onclick: () => rolarPara(paginaAtual() + 1) }),
    el("span", { class: "separador" }),
    botao("Diminuir zoom", { icone: "zoom-menos", soIcone: true, classe: "fantasma", onclick: () => mudarZoom(-0.25) }),
    el("span", { class: "zoom-valor", texto: `${Math.round(zoom * 100)}%` }),
    botao("Aumentar zoom", { icone: "zoom-mais", soIcone: true, classe: "fantasma", onclick: () => mudarZoom(0.25) }),
    operacao("ler_paragrafos") && app.editarTextoDaPagina
      ? botao("Editar texto desta página", { icone: "texto", soIcone: true, classe: "fantasma", onclick: () => app.editarTextoDaPagina(versao.id, paginaAtual()) }) : null,
    botao("Comentários", { icone: "comentario", soIcone: true, classe: "fantasma", onclick: () => app.abrirComentarios(a.id) }),
    estado.ia && estado.ia.habilitado ? botao("Assistente de IA", { icone: "assistente", soIcone: true, classe: "fantasma", onclick: () => app.abrirAssistente(a.id) }) : null,
    botao("Detalhes do arquivo", { icone: "painel", soIcone: true, classe: "fantasma", onclick: () => app.abrirDetalhes(a.id) }));
  const livre = app.modoDesenhoLivre();
  const desenhando = livre || app.modoDesenho();
  const posicionando = !desenhando && !!(app.posicaoAssinatura && app.posicaoAssinatura());
  const aviso = desenhando ? el("div", { class: "faixa-desenho", role: "status" }, icone(desenhando.icone, 16), el("span", { texto: desenhando.texto }))
    : posicionando ? el("div", { class: "faixa-desenho", role: "status" }, icone("assinatura", 16),
      el("span", { texto: "Clique na página onde a assinatura deve ficar. Página, x e y são preenchidos no painel da ferramenta (a prévia é aproximada)." })) : null;
  if (!info.real) indicador.title = "O servidor ainda não informa o tamanho de cada página; a visualização é aproximada.";

  const lateral = el("aside", { class: "visualizador-lateral", "aria-label": "Navegação do documento" });
  const rolagem = el("div", { class: "visualizador-paginas", tabindex: "0", "aria-label": `Páginas de ${a.nome}` });
  const largura = Math.round(760 * zoom);
  for (let n = 1; n <= info.paginas; n++) {
    const caixa = caixaPagina(versao.id, n, info, largura, { classe: desenhando ? "desenhavel" : posicionando ? "posicionavel" : "" });
    caixa.style.width = `${largura}px`;
    vis.caixas.set(n, caixa);
    rolagem.append(el("div", { class: "pagina-vis" }, caixa, el("span", { class: "numero-pagina", texto: String(n) })));
    if (livre) app.habilitarDesenhoLivre(caixa, n, a.id, vis.versao.id);
    else if (desenhando) habilitarDesenho(caixa, n, a.id, vis.versao.id);
    if (posicionando) habilitarPosicao(caixa, n, a.id);
  }
  rolagem.addEventListener("scroll", () => {
    vis.rolagemTopo = rolagem.scrollTop;
    const n = paginaAtual();
    indicador.textContent = `Página ${n} de ${info.paginas}`;
    if (document.activeElement !== irPara) irPara.value = String(n);
    for (const b of lateral.querySelectorAll(".miniatura-nav")) b.classList.toggle("ativo", Number(b.dataset.pagina) === n);
  }, { passive: true });
  vis.rolagem = rolagem;

  conteudo.replaceChildren(el("div", { class: "visualizador" }, barra, aviso, el("div", { class: "visualizador-corpo" }, lateral, rolagem), el("div", { class: "sr-only" }, indicador)));
  desenharLateral(lateral, a, versao, info);
  app.desenharSobreposicoes();
  if (anterior) rolagem.scrollTop = anterior;
  if (paginaPendente) { const n = paginaPendente; paginaPendente = null; rolarPara(n, "instant"); }
};

/** Página e zoom do visualizador aberto; com `nova`, é onde ele vai abrir (depois de recarregar a página). */
app.leitura = (nova) => {
  if (nova) { paginaPendente = Number(nova.pagina) || null; zoom = Math.max(0.5, Math.min(2, Number(nova.zoom) || 1)); }
  return estado.vista === "visualizador" && vis ? { pagina: paginaAtual(), zoom } : null;
};

/** Página em exibição se `docId` estiver aberto no visualizador; senão, null. */
app.paginaVisualizada = (docId) => (estado.vista === "visualizador" && vis && vis.doc === docId && vis.rolagem && vis.rolagem.isConnected ? paginaAtual() : null);

/** Abre `versao` do documento `d` no visualizador, já na página `n`. */
app.irParaPagina = (d, versao, n) => {
  if (app.paginaVisualizada(d.id) && vis.versao.id === versao.id) { rolarPara(n); return; }
  paginaPendente = n;
  estado.ativo = d.id; estado.versaoVisualizada = { doc: d.id, versao }; estado.vista = "visualizador";
  app.desenharBarra($("#barra-bancada"));
  app.desenharVista($("#conteudo"));
};

function paginaAtual() {
  if (!vis || !vis.rolagem) return 1;
  const topo = vis.rolagem.getBoundingClientRect().top + vis.rolagem.clientHeight / 3;
  let atual = 1;
  for (const [n, c] of vis.caixas) { if (c.getBoundingClientRect().top <= topo) atual = n; else break; }
  return atual;
}

/** Perto, a rolagem mostra o caminho; longe, passar por centenas de páginas só atrasaria a que foi pedida. */
function rolarPara(n, behavior) {
  if (!vis) return;
  n = Math.max(1, Math.min(vis.info.paginas, n || 1));
  behavior ||= Math.abs(n - paginaAtual()) > 3 ? "instant" : "smooth";
  const c = vis.caixas.get(n);
  if (c) c.parentElement.scrollIntoView({ block: "start", behavior });
}

function mudarZoom(d) {
  zoom = Math.max(0.5, Math.min(2, Math.round((zoom + d) * 100) / 100));
  app.vistaVisualizador($("#conteudo"));
}

async function desenharLateral(lateral, a, versao, info) {
  const abas = el("div", { class: "abas-laterais", role: "tablist", "aria-label": "Navegação" });
  const corpo = el("div", { class: "lateral-corpo" });
  lateral.append(abas, corpo);
  let marcadores = null;
  try {
    const r = await api("GET", `/api/v1/versoes/${versao.id}/marcadores`);
    estado.recursos.marcadores = true;
    marcadores = r.marcadores || [];
  } catch (e) { if (e.indisponivel) estado.recursos.marcadores = false; }
  const mostrar = (qual) => {
    for (const b of abas.children) { const on = b.dataset.aba === qual; b.classList.toggle("ativo", on); b.setAttribute("aria-selected", on ? "true" : "false"); }
    corpo.replaceChildren();
    if (qual === "marcadores") {
      if (!marcadores.length) corpo.append(el("p", { class: "ajuda", texto: "Este arquivo não tem marcadores." }));
      else corpo.append(arvoreMarcadores(marcadores));
    } else {
      const lista = el("div", { class: "lista-miniaturas" });
      for (let n = 1; n <= info.paginas; n++) {
        const b = el("button", { type: "button", class: "miniatura-nav" + (n === paginaAtual() ? " ativo" : ""), dados: { pagina: String(n) }, "aria-label": `Ir para a página ${n}`, onclick: () => rolarPara(n) });
        const caminho = caminhoPagina(versao.id, n, 110);
        if (caminho) b.append(imagemPreguicosa(caminho, "", "miniatura-nav-img"));
        else b.append(el("span", { class: "miniatura-nav-vazia" }, icone("pdf", 18)));
        b.append(el("span", { class: "sutil", texto: String(n) }));
        lista.append(b);
      }
      corpo.append(lista);
    }
  };
  const aba = (id, rotulo) => el("button", { type: "button", role: "tab", class: "aba-lateral", dados: { aba: id }, onclick: () => mostrar(id) }, el("span", { texto: rotulo }));
  abas.append(aba("paginas", "Páginas"));
  if (marcadores && marcadores.length) abas.append(aba("marcadores", "Marcadores"));
  mostrar(marcadores && marcadores.length ? "marcadores" : "paginas");
}

function arvoreMarcadores(itens) {
  const ul = el("ul", { class: "arvore-nav" });
  for (const m of itens) {
    const li = el("li", {}, el("button", { type: "button", class: "marcador-nav", title: `${m.titulo} — página ${m.pagina}`, onclick: () => rolarPara(Number(m.pagina)) },
      el("span", { class: "marcador-titulo", texto: m.titulo || "(sem título)" }), el("span", { class: "sutil", texto: String(m.pagina ?? "") })));
    if (m.filhos && m.filhos.length) li.append(arvoreMarcadores(m.filhos));
    ul.append(li);
  }
  return ul;
}

/** Redesenha destaques de achados e áreas a tarjar no visualizador aberto. */
app.desenharSobreposicoes = () => {
  if (!vis || !document.body.contains(vis.rolagem || document.createElement("i"))) return;
  const a = app.arquivo(vis.doc);
  const modo = app.modoDesenho();
  const verif = vis.versao.verificacao || (a && a.versao_atual.id === vis.versao.id ? a.versao_atual.verificacao : null);
  const achados = (verif && verif.achados) || [];
  for (const [n, caixa] of vis.caixas) {
    const camada = caixa.querySelector(".camada");
    for (const x of camada.querySelectorAll(".area-desenhada, .area-campo")) x.remove();
    camada.append(...app.marcasDeCampos(vis.versao.id, n));
    const desta = achados.filter((x) => x.pagina === n);
    if (desta.length && !caixa.dataset.achados) { caixa.dataset.achados = "1"; desenharAchados(caixa, desta); }
    for (const x of camada.querySelectorAll(".area-assinatura")) x.remove();
    const pos = app.posicaoAssinatura && app.posicaoAssinatura();
    if (pos && pos.x != null && pos.y != null && (pos.pagina || vis.info.paginas) === n) camada.append(caixaAssinatura(caixa, pos));
    if (modo && estado.regioesDoc === vis.doc && estado.regioesVersao === vis.versao.id) {
      estado.regioes.forEach((r, i) => {
        if (r.pagina !== n) return;
        const d = el("div", { class: "area-desenhada " + modo.classe }, r.campo ? el("span", { class: "nome-area", texto: r.campo.nome }) : null, botao(`Remover área ${i + 1}`, { icone: "fechar", soIcone: true, classe: "remover-area", onclick: (ev) => {
          ev.stopPropagation(); estado.regioes.splice(i, 1); app.aoMudarRegioes();
        } }));
        d.style.left = `${r.x * 100}%`; d.style.top = `${r.y * 100}%`; d.style.width = `${r.largura * 100}%`; d.style.height = `${r.altura * 100}%`;
        camada.append(d);
      });
    }
  }
  app.desenharQuadro(vis);
};

/** Retângulo da assinatura visual: x/y em pontos a partir do canto inferior esquerdo da página. */
function caixaAssinatura(caixa, pos) {
  const L = Number(caixa.dataset.largura), A = Number(caixa.dataset.altura);
  const altura = Math.min(pos.altura || 50, A);
  const largura = Math.min(altura * ((pos.previa && pos.previa.proporcao) || 3), L);
  const d = el("div", { class: "area-assinatura", title: `Assinatura: x ${Math.round(pos.x)} pt, y ${Math.round(pos.y)} pt` });
  if (pos.previa && pos.previa.url) d.append(el("img", { src: pos.previa.url, alt: "" }));
  d.style.left = `${(pos.x / L) * 100}%`;
  d.style.top = `${((A - pos.y - altura) / A) * 100}%`;
  d.style.width = `${(largura / L) * 100}%`;
  d.style.height = `${(altura / A) * 100}%`;
  return d;
}

/** Clique na página = centro da assinatura; converte para pontos com origem no canto inferior esquerdo. */
function habilitarPosicao(caixa, n, docId) {
  const camada = caixa.querySelector(".camada");
  camada.addEventListener("click", (ev) => {
    const pos = app.posicaoAssinatura && app.posicaoAssinatura();
    if (!pos) return;
    const r = camada.getBoundingClientRect();
    const fx = Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width));
    const fy = Math.max(0, Math.min(1, (ev.clientY - r.top) / r.height));
    const L = Number(caixa.dataset.largura), A = Number(caixa.dataset.altura);
    const altura = Math.min(pos.altura || 50, A);
    const largura = Math.min(altura * ((pos.previa && pos.previa.proporcao) || 3), L);
    const x = Math.max(0, Math.min(L - largura, fx * L - largura / 2));
    const topo = Math.max(0, Math.min(A - altura, fy * A - altura / 2));
    const sel = estado.selecao;
    if (!(sel.length === 1 && sel[0].documento_id === docId)) {
      const a = app.arquivo(docId);
      if (a) { estado.selecao = []; app.alternarSelecao(a); }
    }
    app.definirPosicaoAssinatura({ pagina: n, x, y: A - topo - altura });
  });
}

function habilitarDesenho(caixa, n, docId, versaoId) {
  const camada = caixa.querySelector(".camada");
  let inicio = null, rascunho = null;
  const ponto = (ev) => {
    const r = camada.getBoundingClientRect();
    return { x: Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)), y: Math.max(0, Math.min(1, (ev.clientY - r.top) / r.height)) };
  };
  camada.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0 || ev.target.closest(".remover-area")) return;
    ev.preventDefault();
    camada.setPointerCapture(ev.pointerId);
    inicio = ponto(ev);
    rascunho = el("div", { class: "area-desenhada rascunho" });
    camada.append(rascunho);
  });
  camada.addEventListener("pointermove", (ev) => {
    if (!inicio) return;
    const p = ponto(ev);
    rascunho.style.left = `${Math.min(inicio.x, p.x) * 100}%`; rascunho.style.top = `${Math.min(inicio.y, p.y) * 100}%`;
    rascunho.style.width = `${Math.abs(p.x - inicio.x) * 100}%`; rascunho.style.height = `${Math.abs(p.y - inicio.y) * 100}%`;
  });
  const terminar = (ev) => {
    if (!inicio) return;
    const p = ponto(ev);
    const r = { pagina: n, x: Math.min(inicio.x, p.x), y: Math.min(inicio.y, p.y), largura: Math.abs(p.x - inicio.x), altura: Math.abs(p.y - inicio.y) };
    inicio = null; rascunho.remove(); rascunho = null;
    if (r.largura < 0.005 || r.altura < 0.003) return;
    const outras = estado.regioesDoc !== docId || estado.regioesVersao !== versaoId; // a posição só vale na versão em que foi marcada
    if (outras && estado.regioes.length) avisar("As áreas marcadas em outro arquivo ou em outra versão foram descartadas.", "info");
    if (outras || (app.modoDesenho() || {}).unica) estado.regioes = [];
    estado.regioesDoc = docId; estado.regioesVersao = versaoId;
    estado.regioes.push(r);
    const sel = estado.selecao;
    if (!(sel.length === 1 && sel[0].documento_id === docId)) {
      const a = app.arquivo(docId);
      if (a) { estado.selecao = []; app.alternarSelecao(a); }
    }
    app.aoMudarRegioes();
  };
  camada.addEventListener("pointerup", terminar);
  camada.addEventListener("pointercancel", () => { inicio = null; if (rascunho) rascunho.remove(); rascunho = null; });
}

app.aoMudarFerramenta = () => { if (estado.vista === "visualizador") app.vistaVisualizador($("#conteudo")); };
app.aoMudarArquivoAtivo = () => {
  if (estado.vista === "visualizador" && vis && estado.ativo && vis.doc !== estado.ativo) app.vistaVisualizador($("#conteudo"));
  if (estado.vista === "paginas" && pag && estado.ativo && pag.doc !== estado.ativo) app.vistaPaginas($("#conteudo"));
};

// ------------------------------------------------------------------ editor de páginas
const planos = new Map(); // documento_id -> { versaoId, itens: [{ pagina, rotacao, removida, chave }] }
let pag = null;           // { doc, versao, info }
let arrastando = null;

app.planoPaginas = (docId) => {
  const p = planos.get(docId);
  const a = app.arquivo(docId);
  if (!p || !a || p.versaoId !== a.versao_atual.id) return null;
  return p.itens.filter((i) => !i.removida).map((i) => ({ pagina: i.pagina, rotacao: i.rotacao }));
};

function planoDe(a, info) {
  let p = planos.get(a.id);
  if (!p || p.versaoId !== a.versao_atual.id || p.itens.length !== info.paginas) {
    p = { versaoId: a.versao_atual.id, itens: Array.from({ length: info.paginas }, (_, i) => ({ pagina: i + 1, rotacao: 0, removida: false, chave: i + 1 })) };
    planos.set(a.id, p);
  }
  return p;
}

const alterado = (p) => p.itens.some((i, k) => i.removida || i.rotacao || i.pagina !== k + 1);

app.vistaPaginas = async (conteudo) => {
  const a = arquivoAtivo();
  if (!a) { pag = null; semArquivo(conteudo, "Escolha um arquivo para reorganizar as páginas."); return; }
  conteudo.replaceChildren(el("div", { class: "carregando" }, el("span", { class: "girando" }), el("span", { texto: "Abrindo…" })));
  const info = await infoPaginas(a.versao_atual);
  if (conteudo.dataset.vista !== "paginas") return;
  pag = { doc: a.id, versao: a.versao_atual, info };
  desenharEditor(conteudo, a, info);
};

function desenharEditor(conteudo, a, info) {
  const p = planoDe(a, info);
  const ativos = p.itens.filter((i) => !i.removida);
  const removidas = p.itens.filter((i) => i.removida);
  const opNova = operacao("organizar_paginas");
  const usaNova = opNova && opNova.disponivel !== false;
  const opAntiga = operacao("reorganizar_paginas");
  const destinoParam = (usaNova ? opNova : opAntiga || {}).parametros?.find((x) => x.nome === "destino");
  let destino = null;
  if (destinoParam) {
    destino = el("select", { class: "seletor-destino", "aria-label": destinoParam.rotulo });
    for (const o of destinoParam.opcoes || []) destino.append(el("option", { value: o.valor, texto: o.rotulo }));
    if (destinoParam.padrao) destino.value = destinoParam.padrao;
    if (!a.sou_dono && a.meu_papel !== "editor") destino.value = "novo_documento";
  }
  const status = el("span", { class: "status-editor", "aria-live": "polite" });
  const aplicar = botao("Aplicar", { icone: "check", classe: "primario", desativado: !alterado(p), onclick: () => aplicarPlano(a, p, destino, status, aplicar) });
  const redesenhar = () => desenharEditor(conteudo, a, info);
  const barra = el("div", { class: "editor-barra" },
    seletorArquivo(a, () => app.vistaPaginas(conteudo)),
    el("span", { class: "sutil", texto: `${plural(ativos.length, "página", "páginas")}${removidas.length ? ` · ${plural(removidas.length, "excluída", "excluídas")}` : ""}` }),
    el("span", { class: "separador" }),
    botao("Girar todas à esquerda", { icone: "girar-anti", soIcone: true, classe: "fantasma", onclick: () => { for (const i of ativos) i.rotacao = (i.rotacao + 270) % 360; redesenhar(); } }),
    botao("Girar todas à direita", { icone: "girar", soIcone: true, classe: "fantasma", onclick: () => { for (const i of ativos) i.rotacao = (i.rotacao + 90) % 360; redesenhar(); } }),
    botao("Desfazer alterações", { icone: "atualizar", classe: "fantasma", desativado: !alterado(p), onclick: () => { planos.delete(a.id); redesenhar(); } }),
    el("span", { class: "barra-espaco" }), status, destino, aplicar);

  const grade = el("ol", { class: "grade-paginas", "aria-label": `Páginas de ${a.nome}, na nova ordem` });
  ativos.forEach((item, pos) => grade.append(cartaoPagina(a, info, p, item, pos, ativos, redesenhar)));
  const partes = [barra];
  if (!info.real) partes.push(el("p", { class: "faixa-aviso" }, icone("info", 16),
    el("span", { texto: "Este servidor ainda não gera a imagem de cada página: só a primeira é mostrada. Reordenar e excluir funcionam normalmente." })));
  if (!usaNova) partes.push(el("p", { class: "faixa-aviso" }, icone("info", 16),
    el("span", { texto: "Girar páginas individualmente depende da operação “Organizar páginas”, ainda não disponível neste servidor. Reordenar e excluir usam “Extrair ou reordenar páginas”." })));
  partes.push(grade);
  if (removidas.length) {
    const lista = el("ul", { class: "lista-removidas" });
    for (const r of removidas) lista.append(el("li", {}, el("span", { texto: `Página ${r.pagina}` }),
      botao("Restaurar", { classe: "link", onclick: () => { r.removida = false; redesenhar(); } })));
    partes.push(el("section", { class: "removidas" }, el("h3", { class: "secao-painel", texto: "Páginas excluídas" }), lista));
  }
  conteudo.replaceChildren(el("div", { class: "editor-paginas" }, ...partes));
}

function cartaoPagina(a, info, p, item, pos, ativos, redesenhar) {
  const mover = (para) => {
    if (para < 0 || para >= ativos.length) return;
    const de = p.itens.indexOf(item), alvo = p.itens.indexOf(ativos[para]);
    p.itens.splice(de, 1); p.itens.splice(alvo, 0, item);
    redesenhar();
    setTimeout(() => { const c = document.querySelector(`.cartao-pagina[data-chave="${item.chave}"] .botao`); if (c) c.focus(); }, 0);
  };
  const li = el("li", { class: "cartao-pagina", draggable: "true", dados: { chave: String(item.chave) } });
  const caixa = caixaPagina(a.versao_atual.id, item.pagina, info, 170, { classe: "pequena" });
  const giro = el("div", { class: "giro giro-" + item.rotacao }, caixa);
  li.append(el("div", { class: "pagina-moldura" }, giro),
    el("div", { class: "pagina-rotulo" }, el("span", { class: "posicao", texto: String(pos + 1) }),
      el("span", { class: "sutil", texto: item.pagina !== pos + 1 ? `(original ${item.pagina})` : "" }),
      item.rotacao ? el("span", { class: "selo selo-nao_verificada", texto: `${item.rotacao}°` }) : null),
    el("div", { class: "pagina-acoes" },
      botao(`Mover página ${item.pagina} para trás`, { icone: "esquerda", soIcone: true, classe: "fantasma mini", desativado: pos === 0, onclick: () => mover(pos - 1) }),
      botao(`Girar página ${item.pagina} à esquerda`, { icone: "girar-anti", soIcone: true, classe: "fantasma mini", onclick: () => { item.rotacao = (item.rotacao + 270) % 360; redesenhar(); } }),
      botao(`Girar página ${item.pagina} à direita`, { icone: "girar", soIcone: true, classe: "fantasma mini", onclick: () => { item.rotacao = (item.rotacao + 90) % 360; redesenhar(); } }),
      botao(`Excluir página ${item.pagina}`, { icone: "lixeira", soIcone: true, classe: "fantasma mini perigo-texto", desativado: ativos.length <= 1, onclick: () => { item.removida = true; redesenhar(); } }),
      botao(`Mover página ${item.pagina} para frente`, { icone: "direita", soIcone: true, classe: "fantasma mini", desativado: pos === ativos.length - 1, onclick: () => mover(pos + 1) })));
  li.addEventListener("dragstart", (ev) => { arrastando = item; ev.dataTransfer.setData("application/x-autospdf-pagina", String(item.chave)); ev.dataTransfer.effectAllowed = "move"; li.classList.add("arrastando"); });
  li.addEventListener("dragend", () => { arrastando = null; li.classList.remove("arrastando"); });
  li.addEventListener("dragover", (ev) => { if (arrastando && arrastando !== item) { ev.preventDefault(); li.classList.add("alvo-soltar"); } });
  li.addEventListener("dragleave", () => li.classList.remove("alvo-soltar"));
  li.addEventListener("drop", (ev) => {
    ev.preventDefault(); li.classList.remove("alvo-soltar");
    if (!arrastando || arrastando === item) return;
    const de = p.itens.indexOf(arrastando);
    p.itens.splice(de, 1);
    p.itens.splice(p.itens.indexOf(item) + (de <= p.itens.indexOf(item) ? 1 : 0), 0, arrastando);
    arrastando = null;
    redesenhar();
  });
  return li;
}

async function aplicarPlano(a, p, destino, status, aplicarB) {
  const ativos = p.itens.filter((i) => !i.removida);
  if (!ativos.length) { avisar("O documento precisa manter ao menos uma página.", "erro"); return; }
  if (!alterado(p)) { avisar("Nenhuma alteração para aplicar.", "info"); return; }
  const opNova = operacao("organizar_paginas");
  let opId, params;
  if (opNova && opNova.disponivel !== false) {
    const campo = (opNova.parametros.find((x) => x.tipo === "plano_paginas") || { nome: "plano" }).nome;
    opId = opNova.id;
    params = { [campo]: ativos.map((i) => ({ pagina: i.pagina, rotacao: i.rotacao })) };
  } else {
    if (ativos.some((i) => i.rotacao)) { avisar("Girar páginas individualmente ainda não é possível neste servidor. Desfaça os giros ou use a ferramenta “Girar páginas”.", "erro"); return; }
    const opAntiga = operacao("reorganizar_paginas");
    if (!opAntiga) { avisar("Nenhuma operação de reorganização disponível neste servidor.", "erro"); return; }
    opId = opAntiga.id;
    params = { paginas: ativos.map((i) => i.pagina).join(","), modo: "CUSTOM" };
  }
  if (destino) params.destino = destino.value;
  const op = operacao(opId);
  const rodar = async (confirmar) => {
    if (confirmar) params.confirmar_alteracao_assinado = true;
    aplicarB.disabled = true;
    status.replaceChildren(el("span", { class: "girando", "aria-hidden": "true" }), el("span", { texto: "Enviando…" }));
    try {
      const t = await executarOperacao(opId, params, [a.versao_atual.id], { aoMudar: (t) => { status.lastChild.textContent = (SITUACAO[t.estado] || t.estado) + "…"; } });
      if (t.estado !== "concluido") throw new Error((t.erro && t.erro.mensagem) || `Trabalho ${SITUACAO[t.estado] || t.estado}.`);
      planos.delete(a.id);
      const saida = t.resultado && t.resultado.saidas && t.resultado.saidas[0];
      await app.carregarArquivos(app.documentosGerados(t));
      if (saida) estado.ativo = saida.documento_id;
      avisar(params.destino === "novo_documento" ? "Páginas reorganizadas: novo arquivo criado em Meus arquivos." : "Páginas reorganizadas: nova versão criada.", "ok");
      app.desenharVista($("#conteudo"));
    } catch (e) {
      if (e.codigo === "assinatura_requer_confirmacao" && !confirmar) {
        status.replaceChildren();
        aplicarB.disabled = false;
        if (!op.parametros.some((x) => x.nome === "confirmar_alteracao_assinado")) { avisar(e.message, "erro"); return; }
        const ok = await confirmarExplicito({ titulo: "Arquivo com assinatura digital", mensagem: e.message, acao: "Aplicar mesmo assim", perigo: true,
          caixa: "Estou ciente de que o resultado não manterá a assinatura digital válida (o original continua preservado)." });
        if (ok) return rodar(true);
        return;
      }
      status.replaceChildren(el("span", { class: "erro", texto: e.message }));
      aplicarB.disabled = false;
    }
  };
  rodar(false);
}
