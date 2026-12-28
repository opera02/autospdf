// Visualizador (páginas do arquivo, marcadores, destaques de achados e desenho de áreas a tarjar)
// e editor de páginas (reordenar, girar, excluir e aplicar como nova versão).

import { $, abrirMenu, api, app, avisar, botao, confirmarExplicito, dialogo, el, estado, executarOperacao, imagemPreguicosa, operacao, paginaPedida, plural, SITUACAO,
  trocarCaminho, urlImagem, vazio } from "./base.js";
import { icone } from "./icones.js";
import { imprimirPdf, saidasDoArquivo } from "./imprimir.js";
import { criarProcura } from "./procura.js";
import { comFolga, criarSelecao, emFracoes } from "./selecao_texto.js";
import { arrastarRetangulo, degrauDoZoom, larguraDaImagem, lerPorcentagem, limitarZoom, linhasDePaginas, paginaNaTela } from "./vista_pdf.js";

const A4 = [595.28, 841.89];
const infoCache = new Map();

// ------------------------------------------------------------------ informações de página
/** { paginas, tamanhos: [[l,a]...] | null, real, fechado } — usa GET …/paginas quando o servidor oferece. `fechado`: o PDF pede senha. */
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
      if (e.codigo === "pdf_protegido") return { ...reserva, fechado: true };
      if (e.indisponivel) estado.recursos.paginas = false;
      infoCache.delete(versao.id);
      return reserva;
    }
  })();
  infoCache.set(versao.id, p);
  return p;
}

const larguraPedida = (px) => larguraDaImagem(px, window.devicePixelRatio || 1);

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
    caixa.imagem = img; caixa.dataset.imagem = String(larguraPedida(larguraPx));
  } else {
    caixa.append(el("span", { class: "pagina-indisponivel" }, icone("pdf", 26), el("span", { texto: `Página ${n}` }),
      el("span", { class: "sutil", texto: "Pré-visualização indisponível neste servidor" })));
  }
  caixa.append(el("div", { class: "camada" }));
  return caixa;
}

/** Outro tamanho de página pede outra imagem. A que já está na tela fica até a maior chegar, e uma menor nunca é buscada no lugar dela. */
function melhorarImagem(caixa, versaoId, n, larguraPx) {
  const pedir = larguraPedida(larguraPx), tem = Number(caixa.dataset.imagem);
  if (!caixa.imagem || pedir === tem || !estado.recursos.paginas) return;
  const caminho = caminhoPagina(versaoId, n, larguraPx);
  if (trocarCaminho(caixa.nova || caixa.imagem, caminho)) { caixa.dataset.imagem = String(pedir); return; }
  if (pedir < tem) return;
  if (caixa.nova) caixa.nova.remove();
  const nova = imagemPreguicosa(caminho, `Página ${n}`, "pagina-img");
  nova.addEventListener("carregou", () => { if (caixa.nova !== nova) return; caixa.imagem.remove(); caixa.imagem = nova; caixa.nova = null;
    for (const x of caixa.querySelectorAll(".pagina-indisponivel")) x.remove(); });
  nova.addEventListener("falhou", () => { nova.remove(); if (caixa.nova === nova) { caixa.nova = null; caixa.dataset.imagem = String(tem); } });
  caixa.nova = nova; caixa.dataset.imagem = String(pedir);
  caixa.imagem.after(nova);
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

/** Uma página com os lugares de um achado contornados, para mostrar dentro de um relatório. */
app.paginaComDestaque = (versaoId, pagina, retangulos, descricao) => {
  const area = el("div", { class: "pagina-destaque" });
  infoPaginas({ id: versaoId, paginas: null }).then((info) => {
    const caixa = caixaPagina(versaoId, pagina, info, 560);
    area.append(caixa);
    desenharAchados(caixa, retangulos.map((retangulo) => ({ pagina, retangulo, descricao })));
    if (caixa.dataset.estimado) area.append(el("span", { class: "sutil bloco", texto: "Posição aproximada." }));
  });
  return area;
};

/** A imagem de uma página, com `px` de largura, e o tamanho dela em pontos, para desenhar fora daqui. Null se este servidor não mostra a página
    ou não disse o tamanho dela: estimado, ele poria o contorno no lugar errado. */
app.imagemDaPagina = async (versaoId, pagina, px) => {
  const info = await infoPaginas({ id: versaoId, paginas: null });
  const tam = tamanhoPagina(info, pagina);
  if (!estado.recursos.paginas || info.fechado || !tam) return null;
  const imagem = new Image();
  imagem.src = await urlImagem(`/api/v1/versoes/${versaoId}/paginas/${pagina}/miniatura?largura=${px}`);
  await imagem.decode();
  return { imagem, largura: tam[0], altura: tam[1] };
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
const PREFERENCIAS = "autospdf.visualizador";
const MODOS = ["auto", "livre", "largura", "pagina"];
const prefs = { modo: "auto", zoom: 1, dupla: false, capa: true, lateral: true };   // como a pessoa gosta de ver, em qualquer arquivo
try {
  const g = JSON.parse(localStorage.getItem(PREFERENCIAS)) || {};
  if (MODOS.includes(g.modo)) prefs.modo = g.modo;
  if (Number(g.zoom)) prefs.zoom = limitarZoom(Number(g.zoom));
  for (const k of ["dupla", "capa", "lateral"]) if (typeof g[k] === "boolean") prefs[k] = g[k];
} catch { /* nada guardado */ }
function guardarPreferencias() { try { localStorage.setItem(PREFERENCIAS, JSON.stringify(prefs)); } catch { /* modo privado */ } }

let paginaPendente = null; // página a mostrar assim que o visualizador terminar de abrir
// { doc, versao, info, rolagem, caixas: Map(n -> caixa), linhas, giro, pedida, procura, copia, pintar, … }; `rolagem` é null se o PDF não abre
let vis = null;
const protecoes = new Map();       // id da versão -> promessa do que a proteção bloqueia
const avisosFechados = new Set();  // versões com o aviso de proteção já fechado

const reduzido = () => !!window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function protecaoDe(versao) {
  if (!protecoes.has(versao.id)) protecoes.set(versao.id, api("GET", `/api/v1/versoes/${versao.id}/protecao`).catch(() => { protecoes.delete(versao.id); return null; }));
  return protecoes.get(versao.id);
}

/** Abre a ferramenta com este arquivo escolhido. */
function abrirNaFerramenta(a, id, mostrar = true) {
  sairDaLeitura();
  if (!(estado.selecao.length === 1 && estado.selecao[0].documento_id === a.id)) { estado.selecao = []; app.alternarSelecao(a); }
  if (estado.secao !== "ferramentas") app.ir("ferramentas");
  if (estado.ferramenta !== id || !document.querySelector("#form-ferramenta")) app.abrirFerramenta(id);
  if (mostrar) app.mostrarArea("painel");
}

const NA_SELECAO = new Set(["tarjar_regioes", "anotar"]);   // com estas abertas dá para continuar selecionando o texto
const MAX_REGIOES = 500;                                    // por pedido, no servidor

/** Leva áreas da página para uma ferramenta que trabalha com elas, sem executar. Somam-se às que ela já tem neste arquivo, se a escolha é a mesma. */
function levarAreas(a, versao, id, areas, valores = {}) {
  const regioes = estado.regioes || [];
  // Fechada a ferramenta, as áreas dela continuam guardadas; o tipo da anotação, não.
  const daqui = estado.regioesDe === id && estado.regioesDoc === a.id && estado.regioesVersao === versao.id
    && (!valores.tipo || estado.ferramenta === id && app.valorNaFerramenta("tipo") === valores.tipo);
  const chave = (r) => [r.pagina, r.x, r.y, r.largura, r.altura].join(), ja = new Set(daqui ? regioes.map(chave) : []);
  const todas = [...(daqui ? regioes : []), ...areas.filter((r) => !ja.has(chave(r)))];
  const maximo = operacao(id).parametros.find((p) => p.tipo === "regioes").maximo || MAX_REGIOES;
  if (todas.length > maximo) return { recusa: `Cabem até ${maximo} áreas por vez em “${operacao(id).nome}”. Selecione menos texto, ou execute com as que já estão marcadas.` };
  const largou = !daqui && regioes.length && estado.regioesDe === id;
  abrirNaFerramenta(a, id, id !== "tarjar_regioes");
  app.preencherFerramenta(valores);
  Object.assign(estado, { regioes: todas, regioesDe: id, regioesDoc: a.id, regioesVersao: versao.id });
  app.aoMudarRegioes();
  return { quantas: todas.length, largou: largou ? " As áreas marcadas antes eram de outro arquivo, de outra versão ou de outra anotação, e saíram." : "" };
}

const NAO_E_A_ATUAL = "Esta é uma versão anterior do arquivo. Volte para a versão atual para mudar o arquivo.";
/** Tarja o que está nestas áreas: elas entram em “Tarjar áreas”, e a pessoa confere antes de executar. */
function tarjarAreas(a, versao, areas) {
  const r = levarAreas(a, versao, "tarjar_regioes", areas);
  return r.recusa ? r : { recado: `Somado a “Tarjar áreas”: ${plural(r.quantas, "área marcada", "áreas marcadas")}. `
    + `Confira na página se a tarja cobre tudo e clique em Executar. ${r.largou}`,
    botao: estreita() ? botao("Ver a ferramenta", { classe: "secundario pequeno", onclick: () => app.mostrarArea("painel") }) : null };
}

/** Os botões do trecho selecionado. */
function acoesDoTrecho(a, versao) {
  const recusa = versao.id === a.versao_atual.id ? null : NAO_E_A_ATUAL;
  const anotar = (rotulo, ic, tipo, titulo) => operacao("anotar") && { rotulo, icone: ic, titulo, recusa, agir: (areas) => {
    const r = levarAreas(a, versao, "anotar", areas, { tipo, procurar: "" });
    return r.recusa ? r : { recado: `${tipo === "link" ? "Diga no painel o que o link abre" : "Confira no painel"} e clique em Executar: `
      + `${plural(r.quantas, "área marcada", "áreas marcadas")}.${r.largou}` };
  } };
  return [operacao("tarjar_regioes") && { rotulo: "Tarjar", icone: "tarjar", folga: true, recusa, titulo: "Somar às áreas de “Tarjar áreas”",
    agir: (areas) => tarjarAreas(a, versao, areas) },
    anotar("Destacar", "destaque", "destacar"), anotar("Sublinhar", "sublinhar", "sublinhar"), anotar("Riscar", "riscar", "riscar"),
    anotar("Link", "link", "link", "Pôr um link no trecho")].filter(Boolean);
}

/** Os botões da procura. Vendo uma versão anterior, eles não aparecem: as ferramentas mudariam outra. */
function acoesDaProcura(a, versao) {
  if (versao.id !== a.versao_atual.id) return [];
  const acentos = (nome, ignorou) => (ignorou ? ` “${nome}” diferencia os acentos e a procura não: se o termo aparece escrito de outro jeito, trate cada um.` : "");
  return [operacao("tarjar_regioes") && { rotulo: "Tarjar esta", icone: "tarjar-area", umaSo: true, agir: (o) => {
      const [L, A] = medidas(vis.caixas.get(o.pagina));
      const r = tarjarAreas(a, versao, o.retangulos.map((x) => emFracoes(comFolga(x), L, A)).filter(Boolean).map((f) => ({ pagina: o.pagina, ...f })));
      return r.recusa || r.recado;
    } },
    operacao("tarjar_texto") && { rotulo: "Tarjar todas", icone: "tarjar", agir: (termo, ignorou) => {
      const tinha = estado.ferramenta === "tarjar_texto" ? (app.valorNaFerramenta("termos") || "").split("\n").filter((x) => x.trim()) : [];
      abrirNaFerramenta(a, "tarjar_texto");
      app.preencherFerramenta({ termos: [...tinha.filter((x) => x !== termo), termo].join("\n") });
      return `O termo está em “Tarjar texto”. Confira as opções e clique em Executar.${acentos("Tarjar texto", ignorou)}`;
    } },
    operacao("anotar") && { rotulo: "Destacar todas", icone: "destaque", agir: (termo, ignorou) => {
      const tinha = estado.regioesDe === "anotar" && estado.regioes.length > 0;
      abrirNaFerramenta(a, "anotar");
      app.preencherFerramenta({ tipo: "destacar", procurar: termo, paginas: "" });
      if (estado.regioesDe === "anotar" && estado.regioes.length) { estado.regioes = []; app.aoMudarRegioes(); }   // com um trecho a procurar, elas não valem
      return `O termo está em “Anotar e destacar”. Confira as opções e clique em Executar.${acentos("Anotar e destacar", ignorou)}`
        + (tinha ? " As áreas que estavam marcadas nela saíram: ela marca o termo ou as áreas, e não os dois." : "");
    } }].filter(Boolean);
}

/** As ferramentas trabalham na versão atual: vendo uma anterior, elas mudariam outra coisa. */
const ferramentaPara = (a, versao, id) => (operacao(id) && versao.id === a.versao_atual.id ? () => abrirNaFerramenta(a, id) : null);

/** O PDF pede senha para abrir: a explicação fica no lugar das páginas. */
function pdfFechado(a, versao) {
  const remover = ferramentaPara(a, versao, "remover_senha");
  return el("div", { class: "vazio-grande" }, icone("cadeado", 32), el("h2", { texto: "Este PDF pede senha para abrir" }),
    el("p", { texto: "Sem a senha não dá para mostrar as páginas aqui. Se você sabe a senha, retire-a e o arquivo abre. Ou baixe e abra no leitor de PDF do computador." }),
    el("div", { class: "linha-botoes" }, remover ? botao("Remover senha", { icone: "cadeado-aberto", classe: "primario", onclick: remover }) : null,
      saidasDoArquivo(a, versao).filter((s) => s.rotulo === "Baixar").map((s) => botao(s.rotulo, { icone: s.icone, classe: "secundario", onclick: s.acao }))));
}

function faixaProtecao(a, versao, protecao) {
  const nao = [[protecao.imprimir, "imprimir"], [protecao.copiar, "copiar o texto"], [protecao.alterar, "alterar"]].filter(([pode]) => !pode).map(([, x]) => x);
  if (protecao.pede_senha || !nao.length || avisosFechados.has(versao.id)) return null;
  const remover = ferramentaPara(a, versao, "remover_senha");
  const lista = nao.length > 1 ? `${nao.slice(0, -1).join(", ")} nem ${nao.at(-1)}` : nao[0];
  const faixa = el("div", { class: "faixa-vista", role: "status" }, icone("cadeado", 16),
    el("span", { class: "faixa-texto", texto: `Quem protegeu este PDF não deixa ${lista}.${remover ? " Com a senha de permissões, você retira a proteção." : ""}` }),
    remover ? botao("Remover senha", { classe: "secundario pequeno", onclick: remover }) : null,
    botao("Fechar o aviso", { icone: "fechar", soIcone: true, classe: "fantasma pequeno", onclick: () => { avisosFechados.add(versao.id); faixa.remove(); } }));
  return faixa;
}

app.vistaVisualizador = async (conteudo) => {
  const a = arquivoAtivo();
  if (!a) { vis = null; sairDaLeitura(); semArquivo(conteudo, "Selecione um arquivo na vista Arquivos ou escolha abaixo."); return; }
  const versao = (estado.versaoVisualizada && estado.versaoVisualizada.doc === a.id) ? estado.versaoVisualizada.versao : a.versao_atual;
  conteudo.replaceChildren(el("div", { class: "carregando" }, el("span", { class: "girando" }), el("span", { texto: "Abrindo…" })));
  const info = await infoPaginas(versao);
  if (conteudo.dataset.vista !== "visualizador") return;
  const antes = vis && vis.doc === a.id && vis.versao.id === versao.id ? vis : null;
  if (vis && vis.observador) vis.observador.disconnect();
  if (vis && !antes) for (const x of [vis.procura, vis.copia]) if (x) (x.encerrar || x.fechar)();
  vis = { doc: a.id, versao, info, caixas: new Map(), rolagem: null, linhas: [], giro: antes ? antes.giro : 0, rolagemTopo: antes ? antes.rolagemTopo : 0,
    pedida: antes ? antes.pedida : null, procura: antes ? antes.procura : null, copia: antes ? antes.copia : null };
  const eu = vis;
  const anterior = eu.rolagemTopo;
  const trocar = () => { estado.versaoVisualizada = null; app.vistaVisualizador(conteudo); };
  const arquivo = el("div", { class: "grupo-barra grupo-arquivo" }, seletorArquivo(a, trocar));
  const velha = versao.id !== a.versao_atual.id ? el("span", { class: "selo selo-nao_verificada" }, `Versão v${versao.numero} (anterior) `,
    botao("Voltar para a versão atual", { classe: "link", onclick: trocar })) : null;
  if (info.fechado) {
    sairDaLeitura();
    conteudo.replaceChildren(el("div", { class: "visualizador" }, el("div", { class: "visualizador-barra" }, arquivo, velha), pdfFechado(a, versao)));
    return;
  }

  const livre = app.modoDesenhoLivre();
  const desenhando = livre || app.modoDesenho();
  const posicionando = !desenhando && !!(app.posicaoAssinatura && app.posicaoAssinatura());
  eu.marcando = !!(desenhando || posicionando);   // o que se marca vai para o arquivo: a vista fica como a página é, e o arrastar é da ferramenta
  const semSelecao = eu.marcando && !NA_SELECAO.has(estado.ferramenta);
  if (eu.marcando) eu.giro = 0;
  if (semSelecao && eu.copia) { eu.copia.encerrar(); eu.copia = null; }

  const indicador = el("span", { class: "indicador-pagina", "aria-live": "polite", texto: `Página 1 de ${info.paginas}` });
  if (!info.real) indicador.title = "O servidor ainda não informa o tamanho de cada página; a visualização é aproximada.";
  const irPara = el("input", { type: "number", min: "1", max: String(info.paginas), value: "1", class: "ir-para", "aria-label": "Ir para a página" });
  irPara.addEventListener("change", () => rolarPara(Number(irPara.value)));
  const porcentagem = el("input", { type: "text", inputmode: "numeric", class: "zoom-valor", autocomplete: "off", "aria-label": "Zoom em porcentagem",
    title: "Zoom: de 25% a 400%" });
  const escreverZoom = () => { porcentagem.value = `${Math.round(zoomDaPagina(paginaAtual()) * 100)}%`; };
  porcentagem.addEventListener("change", () => {
    const z = lerPorcentagem(porcentagem.value);
    if (z) mudarZoom("livre", z);
    escreverZoom();   // o que vale, que pode não ser o que foi digitado
    if (document.activeElement === porcentagem && porcentagem.select) porcentagem.select();
  });
  porcentagem.addEventListener("focus", () => porcentagem.select && porcentagem.select());

  // `recolhe`: em que largura o botão sai da barra e passa para o menu "Mais" (ver estilo.css); 1 sai antes de 2
  const recolhidos = [];
  const bt = (rotulo, ic, acao, { recolhe, ...resto } = {}) => {
    const b = botao(rotulo, { icone: ic, soIcone: true, classe: "fantasma" + (recolhe ? ` recolhe-${recolhe}` : ""), onclick: acao, ...resto });
    if (recolhe) recolhidos.push({ b, item: { rotulo, icone: ic, acao: () => { if (!b.disabled) acao(); else if (b.title !== rotulo) avisar(b.title, "info"); } } });
    return b;
  };
  const grupo = (rotulo, ...itens) => el("div", { class: "grupo-barra", role: "group", "aria-label": rotulo }, itens);
  const largura = bt("Ajustar à largura", "ajustar-largura", () => mudarZoom("largura"), { recolhe: 2 });
  const inteira = bt("Ajustar à página", "ajustar-pagina", () => mudarZoom("pagina"), { recolhe: 2 });
  const copiarTexto = bt("Selecionar texto", "selecionar-texto", () => alternarCopia(a), { recolhe: 2, desativado: semSelecao,
    titulo: semSelecao ? "Feche a ferramenta de marcação para selecionar o texto." : "Selecionar texto: copiar, tarjar, destacar ou pôr link" });
  const girarVista = bt("Girar a vista", "girar", () => girar(90), { recolhe: 1, desativado: eu.marcando,
    titulo: eu.marcando ? "Feche a ferramenta de marcação para girar a vista." : "Girar a vista (o arquivo não muda)" });
  const barra = el("div", { class: "visualizador-barra" }, arquivo, velha,
    grupo("Páginas", bt("Primeira página", "primeira", () => rolarPara(1), { recolhe: 1 }), bt("Página anterior", "cima", () => passarPagina(-1), { recolhe: 2 }),
      irPara, el("span", { class: "sutil total-paginas", texto: `de ${info.paginas}` }),
      bt("Próxima página", "baixo", () => passarPagina(1), { recolhe: 2 }), bt("Última página", "ultima", () => rolarPara(info.paginas), { recolhe: 1 })),
    grupo("Zoom", bt("Diminuir zoom", "zoom-menos", () => passarZoom(-1)), porcentagem, bt("Aumentar zoom", "zoom-mais", () => passarZoom(1)), largura, inteira),
    grupo("Texto", bt("Procurar no texto", "busca", () => abrirProcura(a), { titulo: "Procurar no texto (Ctrl+F)" }), copiarTexto),
    grupo("Arquivo", ...saidasDoArquivo(a, versao).map((s) => bt(s.rotulo, s.icone, s.acao, { recolhe: ["Baixar", "Imprimir"].includes(s.rotulo) ? 0 : 2 }))),
    grupo("Mais", girarVista,
      operacao("ler_paragrafos") && app.editarTextoDaPagina
        ? bt("Editar texto desta página", "texto", () => app.editarTextoDaPagina(versao.id, paginaAtual()), { recolhe: 1 }) : null,
      bt("Comentários", "comentario", () => app.abrirComentarios(a.id), { recolhe: 2 }),
      estado.ia && estado.ia.habilitado ? bt("Assistente de IA", "assistente", () => app.abrirAssistente(a.id), { recolhe: 1 }) : null,
      bt("Detalhes do arquivo", "painel", () => app.abrirDetalhes(a.id), { recolhe: 2 }),
      botao("Mais ações", { icone: "mais-opcoes", soIcone: true, classe: "fantasma", "aria-haspopup": "menu", "aria-expanded": "false",
        onclick: (ev) => abrirMenu(ev.currentTarget || ev.target, itensDoMenu(recolhidos), { rotulo: "Mais ações do visualizador" }) })));
  eu.avisar = () => aviso.replaceChildren(...(eu.copia ? [icone("selecionar-texto", 16),
    el("span", { texto: "Arrastar está selecionando o texto. Para marcar uma área à mão, use “Desenhar áreas”." }),
    botao("Desenhar áreas", { classe: "secundario pequeno", onclick: fecharCopia })] : [icone(desenhando.icone, 16), el("span", { texto: desenhando.texto })]));
  const aviso = desenhando ? el("div", { class: "faixa-desenho", role: "status" })
    : posicionando ? el("div", { class: "faixa-desenho", role: "status" }, icone("assinatura", 16),
      el("span", { texto: app.posicaoAssinatura().carimbo ? "Clique na página onde o carimbo deve ficar. x e y são preenchidos no painel da ferramenta (a prévia é aproximada)."
        : "Clique na página onde a assinatura deve ficar. Página, x e y são preenchidos no painel da ferramenta (a prévia é aproximada)." })) : null;
  if (desenhando) eu.avisar();
  const lugar = () => el("div", { class: "lugar-faixa" });
  eu.lugares = { protecao: lugar(), giro: lugar(), procura: lugar(), copia: lugar() };

  const lateral = el("aside", { class: "visualizador-lateral", "aria-label": "Navegação do documento" });
  const rolagem = el("div", { class: "visualizador-paginas", tabindex: "0", "aria-label": `Páginas de ${a.nome}` });
  for (let n = 1; n <= info.paginas; n++) {
    const caixa = caixaPagina(versao.id, n, info, 760, { classe: desenhando ? "desenhavel" : posicionando ? "posicionavel" : "" });
    eu.caixas.set(n, caixa);
    const folha = el("div", { class: "folha-vista" }, caixa);
    folha.linha = el("div", { class: "pagina-vis" }, folha, el("span", { class: "numero-pagina", texto: String(n) }));
    caixa.addEventListener("redimensionou", () => { if (vis === eu) medirPagina(n, areaLivre()); });
    if (livre) app.habilitarDesenhoLivre(caixa, n, a.id, versao.id);
    else if (desenhando) habilitarDesenho(caixa, n, a.id, versao.id);
    else if (posicionando) habilitarPosicao(caixa, n, a.id);
  }
  let marcada = 0;
  eu.pintar = () => {
    const n = paginaAtual();
    if (document.activeElement !== irPara) irPara.value = String(n);
    if (document.activeElement !== porcentagem) escreverZoom();
    largura.setAttribute("aria-pressed", String(prefs.modo === "largura")); inteira.setAttribute("aria-pressed", String(prefs.modo === "pagina"));
    copiarTexto.setAttribute("aria-pressed", String(!!eu.copia));
    if (n === marcada) return;
    marcada = n;
    indicador.textContent = `Página ${n} de ${info.paginas}`;
    for (const b of lateral.querySelectorAll(".miniatura-nav")) b.classList.toggle("ativo", Number(b.dataset.pagina) === n);
  };
  rolagem.addEventListener("scroll", () => {
    if (vis !== eu) return;
    eu.rolagemTopo = rolagem.scrollTop;
    if (eu.pedida && Date.now() - eu.pedidaEm > 1000 && !naVista(eu.pedida)) eu.pedida = null;   // saiu da tela por outro caminho
    eu.pintar();
  }, { passive: true });
  for (const tipo of ["wheel", "touchmove"]) rolagem.addEventListener(tipo, soltarPedida, { passive: true });
  rolagem.addEventListener("keydown", (ev) => { if (ev.key === " ") soltarPedida(); });
  rolagem.addEventListener("pointerdown", (ev) => {
    if (ev.target === rolagem) soltarPedida();   // a barra de rolagem
    recolherLateral();   // na tela estreita ela cobre as páginas
  });
  eu.rolagem = rolagem;
  eu.visualizador = el("div", { class: "visualizador" + (prefs.lateral ? "" : " sem-lateral") }, barra, aviso, eu.lugares.protecao, eu.lugares.giro,
    eu.lugares.procura, eu.lugares.copia,
    el("div", { class: "visualizador-corpo" }, lateral, rolagem), el("div", { class: "sr-only" }, indicador),
    botao("Sair da leitura", { icone: "fechar", classe: "secundario sair-leitura", titulo: "Sair da leitura (Esc)", onclick: () => sairDaLeitura() }));

  montarLinhas();
  conteudo.replaceChildren(eu.visualizador);
  ajustarTamanhos();
  if (typeof ResizeObserver === "function") {   // a janela, o painel ou a gaveta mudaram: o ajuste acompanha
    let quadro = 0;
    eu.observador = new ResizeObserver(() => { cancelAnimationFrame(quadro);
      quadro = requestAnimationFrame(() => { if (vis === eu && rolagem.isConnected && prefs.modo !== "livre") manterLugar(ajustarTamanhos); }); });
    eu.observador.observe(rolagem);
  }
  desenharLateral(lateral, a, versao, info);
  app.desenharSobreposicoes();
  desenharFaixaGiro();
  if (eu.procura) { eu.lugares.procura.append(eu.procura.no); desenharProcura(); }
  if (eu.copia) ligarCopia();
  if (anterior) rolagem.scrollTop = anterior;
  if (paginaPendente) { const n = paginaPendente; paginaPendente = null; rolarPara(n, "instant"); }
  eu.pintar();
  const protecao = await protecaoDe(versao);
  if (vis !== eu || !protecao) return;
  eu.protecao = protecao;
  const faixa = faixaProtecao(a, versao, protecao);
  if (faixa) eu.lugares.protecao.append(faixa);
};

function itensDoMenu(recolhidos) {
  const fora = recolhidos.filter((x) => x.b.offsetParent === null).map((x) => x.item);
  return [...fora, fora.length ? "-" : null,
    { rotulo: prefs.dupla ? "Uma página por vez" : "Duas páginas lado a lado", icone: prefs.dupla ? "pagina-unica" : "livreto", acao: () => mudarColunas({ dupla: !prefs.dupla }) },
    prefs.dupla ? { rotulo: prefs.capa ? "Juntar a primeira página à segunda" : "Deixar a primeira página sozinha", icone: "pagina-unica",
      acao: () => mudarColunas({ capa: !prefs.capa }) } : null,
    { rotulo: lateralAberta() ? "Esconder a navegação lateral" : "Mostrar a navegação lateral", icone: "lista", acao: alternarLateral },
    { rotulo: "Modo leitura", icone: "livro", acao: entrarNaLeitura },
    "-", { rotulo: "Atalhos do teclado", icone: "teclado", acao: mostrarAtalhos }];
}

// ---- tamanho das páginas
const giroDaVista = () => (vis ? vis.giro : 0);
const medidas = (caixa) => [Number(caixa.dataset.largura), Number(caixa.dataset.altura)];

function areaLivre() {
  const r = vis.rolagem, e = typeof getComputedStyle === "function" ? getComputedStyle(r) : null;
  const dentro = (total, a, b) => (total || 0) - (e ? parseFloat(e[a]) + parseFloat(e[b]) : 40);
  // sem medida (fora da tela), uma largura comum; na altura, desconta o número embaixo da página
  return { largura: r.clientWidth ? Math.max(80, dentro(r.clientWidth, "paddingLeft", "paddingRight")) : 760,
    altura: r.clientHeight ? Math.max(80, dentro(r.clientHeight, "paddingTop", "paddingBottom") - 24) : 900 };
}

const vistaAtual = () => ({ modo: prefs.modo, zoom: prefs.zoom, giro: vis.giro, colunas: prefs.dupla ? 2 : 1 });
const zoomDaPagina = (n) => paginaNaTela(medidas(vis.caixas.get(n)), vistaAtual(), areaLivre()).zoom;

function medirPagina(n, area) {
  const caixa = vis.caixas.get(n), folha = caixa.parentElement, deitada = vis.giro % 180;
  const t = paginaNaTela(medidas(caixa), vistaAtual(), area);
  folha.className = "folha-vista" + (vis.giro ? ` vista-${vis.giro}` : "");
  folha.style.width = `${deitada ? t.altura : t.largura}px`; folha.style.height = `${deitada ? t.largura : t.altura}px`;
  caixa.style.width = `${t.largura}px`; caixa.style.height = `${t.altura}px`;
  if (vis.copia) vis.copia.medir(n);
  melhorarImagem(caixa, vis.versao.id, n, t.largura);
}

function ajustarTamanhos() {
  const area = areaLivre();
  for (const n of vis.caixas.keys()) medirPagina(n, area);
}

/** Muda o tamanho ou a disposição das páginas sem tirar do lugar o ponto que a pessoa está vendo. */
function manterLugar(mudar) {
  const r = vis.rolagem, n = paginaAtual(), folha = vis.caixas.get(n).parentElement;
  const alto = () => folha.getBoundingClientRect(), tela = r.getBoundingClientRect();
  const antes = alto();
  const fx = antes.width ? (tela.left + r.clientWidth / 2 - antes.left) / antes.width : 0.5, fy = antes.height ? (tela.top - antes.top) / antes.height : 0;
  mudar();
  const depois = alto();
  // acima da página há só um vão, que não cresce com o zoom
  r.scrollTop += depois.top - tela.top + (fy > 0 ? fy * depois.height : fy * (antes.height || 0));
  r.scrollLeft += depois.left - tela.left + fx * depois.width - r.clientWidth / 2;
  vis.rolagemTopo = r.scrollTop;
  vis.pintar();
}

function mudarZoom(modo, zoom) {
  if (!vis || !vis.rolagem) return;
  prefs.modo = modo;
  if (zoom) prefs.zoom = limitarZoom(zoom);
  guardarPreferencias();
  manterLugar(ajustarTamanhos);
}
const passarZoom = (sentido) => mudarZoom("livre", degrauDoZoom(zoomDaPagina(paginaAtual()), sentido));

function montarLinhas() {
  vis.linhas = linhasDePaginas(vis.info.paginas, prefs);
  vis.rolagem.replaceChildren(...vis.linhas.map((ns) => el("div", { class: "linha-paginas" }, ns.map((n) => vis.caixas.get(n).parentElement.linha))));
}

function mudarColunas(novo) {
  Object.assign(prefs, novo);
  guardarPreferencias();
  const n = paginaAtual();
  montarLinhas(); ajustarTamanhos();
  rolarPara(n, "instant");
  vis.pintar();
}

function girar(graus) {
  if (!vis || !vis.rolagem || vis.marcando) return;
  vis.giro = graus ? (vis.giro + graus) % 360 : 0;
  const n = paginaAtual();
  ajustarTamanhos();
  rolarPara(n, "instant");
  desenharFaixaGiro(); vis.pintar();
}

function desenharFaixaGiro() {
  vis.lugares.giro.replaceChildren(...(vis.giro ? [el("div", { class: "faixa-vista", role: "status" }, icone("girar", 16),
    el("span", { class: "faixa-texto", texto: "A vista está girada só na tela. O arquivo não muda. Para girar de verdade, use “Páginas”." }),
    botao("Voltar ao normal", { classe: "secundario pequeno", onclick: () => girar(0) }),
    botao("Abrir Páginas", { classe: "fantasma pequeno", onclick: () => { sairDaLeitura(); estado.vista = "paginas"; app.desenharBarra($("#barra-bancada"));
      app.desenharVista($("#conteudo")); } }))] : []));
}

// ---- navegação lateral e leitura
const estreita = () => !!window.matchMedia && window.matchMedia("(max-width: 960px)").matches;
const lateralAberta = () => (estreita() ? vis.visualizador.className.includes("com-lateral") : prefs.lateral);

/** Na tela estreita a navegação abre por cima das páginas e não fica guardada. */
function alternarLateral() {
  const abrir = !lateralAberta();
  if (!estreita()) { prefs.lateral = abrir; guardarPreferencias(); }
  vis.visualizador.className = "visualizador" + (abrir ? estreita() ? " com-lateral" : "" : " sem-lateral");
}
function recolherLateral() { if (vis && vis.visualizador && estreita() && lateralAberta()) alternarLateral(); }

const lendo = () => { const m = $("#app"); return !!m && m.dataset.leitura === "1"; };
function entrarNaLeitura() {
  if (vis.marcando) { avisar("Feche a ferramenta de marcação para usar o modo leitura.", "info"); return; }
  if (estado.gaveta) app.fecharDetalhes();
  $("#app").dataset.leitura = "1";
  vis.rolagem.focus();
}
function sairDaLeitura() {
  if (!lendo()) return false;
  delete $("#app").dataset.leitura;
  if (vis && vis.rolagem) vis.rolagem.focus();
  return true;
}

// ---- procurar
function abrirProcura(a) {
  const eu = vis;
  if (!eu.procura) {
    eu.procura = criarProcura({ versaoId: eu.versao.id, paginaAtual, aoMarcar: () => { if (vis && vis.procura) desenharProcura(); }, aoIr: irParaOcorrencia,
      acoes: acoesDaProcura(a, eu.versao),
      ocr: ferramentaPara(a, eu.versao, "ocr"), aoFechar: () => { if (!vis || !vis.procura) return; vis.procura.no.remove(); vis.procura = null;
        if (vis.rolagem) vis.rolagem.focus(); } });
    eu.lugares.procura.append(eu.procura.no);
  }
  eu.procura.focar();
}

function desenharProcura() {
  const { ocorrencias, atual } = vis.procura;
  if (vis.marcadas !== ocorrencias || vis.quantas !== ocorrencias.length) {
    for (const x of vis.marcasProcura || []) for (const m of x) m.remove();
    vis.marcasProcura = ocorrencias.map((o) => {
      const caixa = vis.caixas.get(o.pagina);
      return caixa ? o.retangulos.map((r) => { const m = el("div", { class: "marca-procura" }); posicionarAchado(caixa, r, m);
        caixa.querySelector(".camada").append(m); return m; }) : [];
    });
    vis.marcadas = ocorrencias; vis.quantas = ocorrencias.length; vis.atualMarcada = -1;
  }
  for (const [i, classe] of [[vis.atualMarcada, "marca-procura"], [atual, "marca-procura atual"]]) for (const m of vis.marcasProcura[i] || []) m.className = classe;
  vis.atualMarcada = atual;
}

/** Só rola se a ocorrência estiver fora da vista. Sem o lugar dela, vai à página. */
function irParaOcorrencia(o) {
  const m = (vis.marcasProcura[vis.procura.atual] || [])[0];
  if (!m) { rolarPara(o.pagina); return; }
  pedir(o.pagina);
  const r = vis.rolagem, a = m.getBoundingClientRect(), t = r.getBoundingClientRect(), baixo = t.top + r.clientHeight, direita = t.left + r.clientWidth;
  const top = a.top < t.top + 8 || a.bottom > baixo - 8 ? a.top - t.top - r.clientHeight / 3 : 0;
  const left = a.left < t.left + 8 || a.right > direita - 8 ? a.left - t.left - r.clientWidth / 3 : 0;
  if (top || left) r.scrollBy({ top, left, behavior: reduzido() || Math.abs(top) > 3 * r.clientHeight ? "instant" : "smooth" });
}

// ---- selecionar o texto
/** As páginas que aparecem na tela, a partir da atual. */
function paginasNaVista() {
  if (!vis || !vis.rolagem) return [];
  const i = Math.max(0, vis.linhas.findIndex((ns) => ns.includes(paginaAtual()))), visivel = (ns) => ns && ns.some(naVista);
  let de = i, ate = i;
  while (visivel(vis.linhas[de - 1])) de--;
  while (visivel(vis.linhas[ate + 1])) ate++;
  return vis.linhas.slice(de, ate + 1).flat().filter(naVista);
}

function alternarCopia(a) {
  const eu = vis;
  if (eu.marcando && !NA_SELECAO.has(estado.ferramenta)) return;
  if (eu.copia) { fecharCopia(); return; }
  if (eu.protecao && !eu.protecao.copiar) {
    avisar("Quem protegeu este PDF bloqueou a cópia do texto. Se você tem a senha de permissões, retire a proteção na ferramenta “Remover senha”.", "erro");
    return;
  }
  if (!eu.info.tamanhos) { avisar("Não foi possível saber o tamanho das páginas deste PDF, e sem ele não dá para selecionar o texto.", "erro"); return; }
  eu.copia = criarSelecao({ versaoId: eu.versao.id, pagina: paginaAtual, naVista: paginasNaVista, giro: giroDaVista, aoSair: fecharCopia,
    ocr: ferramentaPara(a, eu.versao, "ocr"), acoes: acoesDoTrecho(a, eu.versao) });
  ligarCopia();
  if (!estreita()) eu.rolagem.focus({ preventScroll: true });   // Ctrl+A e Ctrl+C já valem
}
function ligarCopia() {
  vis.lugares.copia.append(vis.copia.no);
  vis.rolagem.classList.add("selecionavel");
  vis.copia.ligar(vis.caixas, vis.rolagem);
  if (vis.avisar && vis.marcando) vis.avisar();
  vis.pintar();
}
function fecharCopia() {
  if (!vis || !vis.copia) return;
  vis.copia.encerrar(); vis.copia.no.remove(); vis.copia = null;
  vis.rolagem.classList.remove("selecionavel");
  if (vis.marcando) vis.avisar();
  vis.pintar(); vis.rolagem.focus();
}

// ---- teclado
const ATALHOS = [["Ctrl+F", "Procurar no texto"], ["Enter e Shift+Enter", "Próxima ocorrência e a anterior, no campo da procura"],
  ["Ctrl e +, Ctrl e -", "Aumentar e diminuir o zoom"],
  ["Ctrl+0", "Tamanho do papel (100%)"], ["Home e End", "Primeira e última página"], ["PageUp e PageDown", "Uma tela para cima ou para baixo"],
  ["Setas para cima e para baixo", "Rolar um pouco"], ["Setas para os lados", "Página anterior e próxima, ou rolar para os lados com zoom grande"],
    ["Ctrl+P", "Imprimir o arquivo"],
  ["Ctrl+A e Ctrl+C", "A página inteira e copiar, com “Selecionar texto” ligado"], ["Esc", "Fechar a procura, a seleção de texto ou o modo leitura"], ["?", "Esta lista"]];
function mostrarAtalhos() {
  dialogo("Atalhos do teclado", (corpo) => corpo.append(el("dl", { class: "lista-atalhos" },
    ATALHOS.map(([t, d]) => el("div", {}, el("dt", {}, el("kbd", { texto: t })), el("dd", { texto: d })))),
    el("p", { class: "ajuda", texto: "No Mac, use Cmd no lugar de Ctrl." })));
}

const CAMPO = "input, textarea, select, [contenteditable]";
/** O que a tecla faz no visualizador, ou null se ela é de outro. Um campo de texto, uma caixa ou um menu aberto ficam com as teclas deles. */
export function acaoDaTecla(ev) {
  if (!vis || !vis.rolagem || app.paginaVisualizada(vis.doc) == null || document.querySelector("dialog[open], .menu-suspenso")) return null;
  const alvo = ev.target && ev.target.closest ? ev.target : null, r = vis.rolagem;
  const noCampo = !!(alvo && alvo.closest(CAMPO)), naFaixa = !!(alvo && alvo.closest(".faixa-procura")), a = app.arquivo(vis.doc);
  if (ev.key === "Escape") {
    if (ev.shiftKey || ev.ctrlKey || ev.altKey || ev.metaKey || (app.desenhoAberto && app.desenhoAberto()) || (noCampo && !alvo.closest(".visualizador"))) return null;
    return naFaixa || (vis.procura && !vis.copia) ? () => vis.procura.fechar() : vis.copia ? fecharCopia : lendo() ? sairDaLeitura
      : estreita() && lateralAberta() ? recolherLateral : null;
  }
  if (ev.altKey) return null;
  if (ev.ctrlKey || ev.metaKey) {
    const tecla = ev.key.toLowerCase();
    if (tecla === "p" && !ev.shiftKey && a) return () => imprimirPdf(vis.versao.id, a.nome);
    if (noCampo && !naFaixa) return null;
    if (tecla === "a" && !ev.shiftKey && !noCampo && vis.copia) return () => vis.copia.selecionarPagina(paginaAtual());
    if (tecla === "f" && !ev.shiftKey) return () => abrirProcura(a);
    if (tecla === "+" || tecla === "=") return () => passarZoom(1);
    if (tecla === "-" || tecla === "_") return () => passarZoom(-1);
    return tecla === "0" ? () => mudarZoom("livre", 1) : null;
  }
  if (noCampo) return null;
  if (ev.key === "?") return mostrarAtalhos;
  if (ev.shiftKey || !(alvo === null || alvo === document.body || alvo.id === "principal" || alvo.closest(".visualizador")) || (alvo && alvo.closest(".visualizador-lateral"))) return null;
  const rolar = (top, left = 0) => () => { soltarPedida(); r.scrollBy({ top, left, behavior: "instant" }); }, sobra = r.scrollWidth > r.clientWidth + 1;
  switch (ev.key) {
    case "Home": return () => rolarPara(1);
    case "End": return () => rolarPara(vis.info.paginas);
    case "PageUp": return rolar(-r.clientHeight * 0.9);
    case "PageDown": return rolar(r.clientHeight * 0.9);
    case "ArrowUp": return rolar(-60);
    case "ArrowDown": return rolar(60);
    case "ArrowLeft": return sobra ? rolar(0, -60) : () => passarPagina(-1);
    case "ArrowRight": return sobra ? rolar(0, 60) : () => passarPagina(1);
    default: return null;
  }
}

// Ctrl+P com o arquivo aberto imprime o arquivo; a página da plataforma, com as miniaturas, não serve para nada no papel.
document.addEventListener("keydown", (ev) => {
  if (ev.defaultPrevented || ev.isComposing) return;
  const acao = acaoDaTecla(ev);
  if (!acao) return;
  ev.preventDefault();
  ev.stopImmediatePropagation();   // o Esc que fecha a procura não fecha também a gaveta
  acao();
});

/** Página e zoom do visualizador aberto; com `nova`, é onde ele vai abrir (depois de recarregar a página). */
app.leitura = (nova) => {
  if (nova) paginaPendente = Number(nova.pagina) || null;   // o zoom é uma preferência, guardada à parte
  return estado.vista === "visualizador" && vis ? { pagina: paginaAtual(), zoom: prefs.zoom } : null;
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

/** A página pedida pela pessoa, até ela rolar: com várias na tela, ou no fim do documento, a posição sozinha diria outra. */
function pedir(n) { vis.pedida = n; vis.pedidaEm = Date.now(); vis.pintar(); }
function soltarPedida() { if (vis && vis.pedida) { vis.pedida = null; vis.pintar(); } }
function naVista(n) {
  const p = vis.caixas.get(n).getBoundingClientRect(), t = vis.rolagem.getBoundingClientRect();
  return p.bottom > t.top && p.top < t.top + vis.rolagem.clientHeight;
}

/** A página pedida ou, depois de rolar, a primeira da linha que está no terço de cima da tela; no fim do documento, a última linha. */
function paginaAtual() {
  if (!vis || !vis.rolagem || !vis.linhas.length) return 1;
  if (vis.pedida) return vis.pedida;
  const r = vis.rolagem, topo = r.getBoundingClientRect().top + r.clientHeight / 3;
  if (r.scrollTop > 0 && r.scrollTop + r.clientHeight >= r.scrollHeight - 2) return vis.linhas.at(-1)[0];
  let de = 0, ate = vis.linhas.length - 1;
  while (de < ate) {
    const meio = Math.ceil((de + ate) / 2);
    if (vis.caixas.get(vis.linhas[meio][0]).getBoundingClientRect().top <= topo) de = meio; else ate = meio - 1;
  }
  return vis.linhas[de][0];
}

function passarPagina(d) {
  const i = vis.linhas.findIndex((ns) => ns.includes(paginaAtual()));
  rolarPara((vis.linhas[i + d] || vis.linhas[i])[0]);
}

/** Perto, a rolagem mostra o caminho; longe, passar por centenas de páginas só atrasaria a que foi pedida. */
function rolarPara(n, behavior) {
  if (!vis || !vis.rolagem) return;
  n = Math.max(1, Math.min(vis.info.paginas, n || 1));
  behavior ||= reduzido() || Math.abs(n - paginaAtual()) > 3 ? "instant" : "smooth";
  pedir(n);
  vis.caixas.get(n).parentElement.scrollIntoView({ block: "start", behavior });
}

async function desenharLateral(lateral, a, versao, info) {
  const abas = el("div", { class: "abas-laterais", role: "tablist", "aria-label": "Navegação" });
  const corpo = el("div", { class: "lateral-corpo" });
  lateral.append(abas, corpo);
  let marcadores = null, anexos = null;
  const lerAnexos = api("GET", `/api/v1/versoes/${versao.id}/anexos`).catch(() => null);
  try {
    const r = await api("GET", `/api/v1/versoes/${versao.id}/marcadores`);
    estado.recursos.marcadores = true;
    marcadores = r.marcadores || [];
  } catch (e) { if (e.indisponivel) estado.recursos.marcadores = false; }
  const mostrar = (qual) => {
    for (const b of abas.children) { const on = b.dataset.aba === qual; b.classList.toggle("ativo", on); b.setAttribute("aria-selected", on ? "true" : "false"); }
    corpo.replaceChildren();
    if (qual === "anexos") corpo.append(...app.listaDeAnexos(versao.id, anexos));
    else if (qual === "marcadores") {
      if (!marcadores.length) corpo.append(el("p", { class: "ajuda", texto: "Este arquivo não tem marcadores." }));
      else corpo.append(arvoreMarcadores(marcadores));
    } else {
      const lista = el("div", { class: "lista-miniaturas" });
      for (let n = 1; n <= info.paginas; n++) {
        const b = el("button", { type: "button", class: "miniatura-nav" + (n === paginaAtual() ? " ativo" : ""), dados: { pagina: String(n) },
          "aria-label": `Ir para a página ${n}`, onclick: () => { recolherLateral(); rolarPara(n); } });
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
  anexos = await lerAnexos;
  if (anexos && anexos.anexos.length) abas.append(aba("anexos", `Anexos (${anexos.anexos.length})`));
}

function arvoreMarcadores(itens) {
  const ul = el("ul", { class: "arvore-nav" });
  for (const m of itens) {
    const li = el("li", {}, el("button", { type: "button", class: "marcador-nav", title: `${m.titulo} — página ${m.pagina}`,
      onclick: () => { recolherLateral(); rolarPara(Number(m.pagina)); } },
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
    if (pos && pos.x != null && pos.y != null && (pos.paginas ? paginaPedida(pos.paginas, n) : (pos.pagina || vis.info.paginas) === n)) camada.append(caixaAssinatura(caixa, pos));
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
  const d = el("div", { class: "area-assinatura", title: `${pos.carimbo ? "Carimbo" : "Assinatura"}: x ${Math.round(pos.x)} pt, y ${Math.round(pos.y)} pt` });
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
  arrastarRetangulo(caixa.querySelector(".camada"), { aceita: (ev) => !(vis && vis.copia) && !ev.target.closest(".remover-area"), aoMarcar: (area) => {
    const outras = estado.regioesDoc !== docId || estado.regioesVersao !== versaoId; // a posição só vale na versão em que foi marcada
    if (outras && estado.regioes.length) avisar("As áreas marcadas em outro arquivo ou em outra versão foram descartadas.", "info");
    if (outras || (app.modoDesenho() || {}).unica) estado.regioes = [];
    estado.regioesDoc = docId; estado.regioesVersao = versaoId;
    estado.regioes.push({ pagina: n, ...area });
    const sel = estado.selecao;
    if (!(sel.length === 1 && sel[0].documento_id === docId)) {
      const a = app.arquivo(docId);
      if (a) { estado.selecao = []; app.alternarSelecao(a); }
    }
    app.aoMudarRegioes();
  } });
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
