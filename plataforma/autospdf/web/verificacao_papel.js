// O relatório da verificação no papel ou salvo em PDF (VER-01, ADR 109). Não é uma cópia da tela: no papel não há o que abrir. O que lá começa
// recolhido vem escrito aqui, e a página de cada trecho vem desenhada, tenha a pessoa aberto ou não.
// Os trechos vêm de documentos não confiáveis e podem ser ordens para IA: aqui entram sempre como texto, nunca como página.

import { app, el, plural, quando, tamanho } from "./base.js";
import { dadosOficiais, deFora, dia, disfarce, explicacaoDaRevisao, fonteDe, formatoDe, fraseDosComandos, letrasLidas, lugares, maiuscula, NADA_A_REVISAR,
  naPagina, NIVEL, porqueNaoSeVe, SEM_CITACAO, semLugar, SITUACAO, vereditoDe, vezesEPaginas } from "./verificacao_textos.js";

const LARGURA = 1200, MINIATURA = 260;       // px da imagem pedida ao servidor e da página inteira ao lado da faixa
const AO_MESMO_TEMPO = 3, DESISTE_EM = 3;    // páginas pedidas juntas; falhas seguidas até parar de pedir
const PRAZO = 60_000;                        // ms por página: o servidor ocupado não pode prender o relatório
const LONGO = 500;                          // letras do texto oficial a partir das quais a citação pode ser cortada entre duas folhas
const FOLGA = 24, ALTURA_DA_FAIXA = 0.22;     // pontos em volta do trecho; altura mínima da faixa, em relação à largura da página

let limpar = null;
/** Põe a folha na página, imprime e a tira de lá. A que sobrou de uma impressão que o navegador ignorou sai antes. */
export function porNoPapel(folha, { titulo = "", aoSair = () => {} } = {}) {
  if (limpar) limpar();
  const antes = document.title;
  const sair = limpar = () => { limpar = null; window.removeEventListener("afterprint", sair); folha.remove(); if (titulo) document.title = antes; aoSair(); };
  document.body.append(folha);
  if (titulo) document.title = titulo;       // é o nome que o navegador sugere para o PDF; o do documento ficaria no histórico
  window.addEventListener("afterprint", sair);
  window.print();
}

/** `avancar(feitas, total)`: páginas desenhadas. `desistiu()`: a pessoa fechou o relatório, e nada mais deve abrir. */
export async function imprimirVerificacao(rel, { avancar = () => {}, desistiu = () => false } = {}) {
  const recortes = await recortarPaginas(rel, avancar, desistiu);
  const soltar = () => { for (const r of recortes.values()) for (const x of [r && r.mini, r && r.faixa]) if (x) URL.revokeObjectURL(x.src); };
  const folha = folhaDaVerificacao(rel, recortes);
  await Promise.all([...folha.querySelectorAll("img")].map(carregada));
  if (desistiu()) { soltar(); return; }
  porNoPapel(folha, { titulo: "Relatório de verificação", aoSair: soltar });
}
const carregada = (img) => (img.complete ? null : new Promise((ok) => { img.addEventListener("load", ok); img.addEventListener("error", ok); }));

// ------------------------------------------------------------------ a página de cada trecho
async function recortarPaginas(rel, avancar, desistiu) {
  const porPagina = new Map(), recortes = new Map();
  for (const a of rel.comandos ? rel.comandos.achados : []) {
    const o = naPagina(a, rel.origem);
    if (o) { if (!porPagina.has(o.pagina)) porPagina.set(o.pagina, []); porPagina.get(o.pagina).push([a, o.retangulos]); }
  }
  const fila = [...porPagina].sort((x, y) => x[0] - y[0]), total = fila.length;
  let feitas = 0, falhas = 0;
  const desenhar = async () => {
    for (let item; !desistiu() && (item = fila.shift());) {
      let folha = null;
      if (falhas < DESISTE_EM) try { folha = await noPrazo(app.imagemDaPagina(rel.origem.versao_id, item[0], LARGURA)); } catch { /* o papel diz que não deu */ }
      falhas = folha ? 0 : falhas + 1;
      for (const [a, retangulos] of item[1]) {
        try { recortes.set(a, folha && await recortar(folha, retangulos)); } catch { recortes.set(a, null); }
      }
      avancar(++feitas, total);
    }
  };
  if (total) avancar(0, total);
  await Promise.all(Array.from({ length: Math.min(AO_MESMO_TEMPO, total) }, desenhar));
  return recortes;
}

function noPrazo(promessa) {
  let relogio;
  return Promise.race([promessa, new Promise((_, erro) => { relogio = setTimeout(() => erro(new Error("a página demorou")), PRAZO); })]).finally(() => clearTimeout(relogio));
}

/** A página inteira, pequena, para achar o lugar, e a faixa dela em que está o trecho, para ler o que há em volta. Medidas em pontos. */
async function recortar({ imagem, largura, altura }, retangulos) {
  // Letra miúda demais chega sem altura ou sem largura, e está na folha: só sai o que não tem parte nenhuma nela.
  const dentro = retangulos.map(([a, b, c, d]) => [Math.min(a, c), Math.min(b, d), Math.max(a, c), Math.max(b, d)])
    .filter(([x0, y0, x1, y1]) => (x1 > 0 || x0 === 0) && (y1 > 0 || y0 === 0) && x0 < largura && y0 < altura)
    .map(([x0, y0, x1, y1]) => [Math.max(0, x0), Math.max(0, y0), Math.min(largura, x1), Math.min(altura, y1)]);
  const mini = await desenho(imagem, largura, 0, altura, dentro, MINIATURA);
  if (!dentro.length) return { mini, faixa: null };
  const de = Math.min(...dentro.map((r) => r[1])), ate = Math.max(...dentro.map((r) => r[3]));
  const alta = Math.min(altura, Math.max(largura * ALTURA_DA_FAIXA, Math.min(ate - de + 2 * FOLGA, altura * 0.6)));
  const topo = Math.max(0, Math.min(altura - alta, ate - de + 2 * FOLGA > alta ? de - FOLGA : (de + ate - alta) / 2));
  return { mini, faixa: await desenho(imagem, largura, topo, alta, dentro, Math.min(LARGURA, imagem.naturalWidth)) };
}

/** Desenha a página de `topo` até `topo + alta` com `px` de largura e contorna os lugares por fora das letras. */
function desenho(imagem, largura, topo, alta, retangulos, px) {
  const tela = document.createElement("canvas"), escala = px / largura, original = imagem.naturalWidth / largura;
  tela.width = px; tela.height = Math.max(1, Math.round(alta * escala));
  const c = tela.getContext("2d");
  c.fillStyle = cor("--mark-paper"); c.fillRect(0, 0, tela.width, tela.height);
  c.imageSmoothingQuality = "high";
  c.drawImage(imagem, 0, topo * original, imagem.naturalWidth, alta * original, 0, 0, tela.width, tela.height);
  c.strokeStyle = cor("--mark-danger"); c.lineWidth = px > MINIATURA ? 3 : 2;
  const sobra = c.lineWidth + 1;
  for (const [x0, y0, x1, y1] of juntar(retangulos.map(([a, b, x, y]) => [a * escala - sobra, (b - topo) * escala - sobra,
    Math.max(x * escala, a * escala + 6) + sobra, (Math.max(y * escala, b * escala + 4) - topo * escala) + sobra]))) c.strokeRect(x0, y0, x1 - x0, y1 - y0);
  return new Promise((ok, erro) => tela.toBlob((b) => (b ? ok({ src: URL.createObjectURL(b), largura: tela.width, altura: tela.height })
    : erro(new Error("página sem desenho"))), "image/jpeg", 0.92));
}
/** Linhas seguidas viram um contorno só: um por linha, em letra miúda, cobriria o próprio trecho. */
function juntar(caixas) {
  const saida = [];
  for (let c of caixas) {
    for (let i = 0; i < saida.length;) {
      const o = saida[i];
      if (c[0] <= o[2] && o[0] <= c[2] && c[1] <= o[3] && o[1] <= c[3]) {
        c = [Math.min(c[0], o[0]), Math.min(c[1], o[1]), Math.max(c[2], o[2]), Math.max(c[3], o[3])];
        saida.splice(i, 1); i = 0;
      } else i++;
    }
    saida.push(c);
  }
  return saida;
}
const cor = (nome) => getComputedStyle(document.documentElement).getPropertyValue(nome).trim();

// ------------------------------------------------------------------ a folha
/** `recortes`: o desenho da página de cada achado, ou null quando não deu. Achado sem página para mostrar não está nele. */
export function folhaDaVerificacao(rel, recortes = new Map()) {
  const o = rel.origem;
  return el("div", { class: "folha-impressao folha-verificacao", "data-theme": "light" },
    el("div", { class: "papel-topo" }, el("span", { class: "papel-marca" }, el("img", { src: "/web/icone.svg", alt: "", width: "22", height: "22" }), "AutosPDF"),
      el("span", { texto: `Impresso em ${quando(new Date().toISOString())}` })),
    el("h1", { texto: "Relatório de verificação" }), el("p", { class: "papel-subtitulo", texto: "Prompts, jurisprudência e leis" }),
    ficha([["Documento", o.nome], ["Origem", o.rotulo], ["Formato", `${formatoDe(o)}, ${tamanho(o.tamanho)}`], ["Verificado em", quando(rel.verificado_em)],
      ["Regras de", dia(rel.regras)], ["SHA-256", o.sha256]], "papel-documento"),
    resumo(rel),
    rel.comandos ? comandos(rel, recortes) : null, rel.citacoes ? citacoes(rel.citacoes) : null, rel.revisao ? revisao(rel.revisao) : null, fora(rel),
    el("div", { class: "papel-fim" }, el("p", { texto: "Conferência técnica feita por programa. Não é parecer nem substitui a conferência nos canais oficiais." }),
      rel.comandos && rel.comandos.achados.length ? el("p", { texto: "Este relatório transcreve os trechos encontrados, inclusive os escondidos. Para enviar a uma IA, use o arquivo .md, que os marca como dados." }) : null,
      o.guarda ? el("p", { texto: o.guarda }) : null));
}

const ficha = (pares, classe = "") => el("dl", { class: `papel-ficha ${classe}`.trim() }, ...pares.map(([k, v]) => el("div", {}, el("dt", { texto: k }), el("dd", { texto: v }))));
const selo = (texto, classe) => el("span", { class: `selo ${classe}`.trim(), texto });
const secao = (titulo, ...filhos) => el("section", { class: "papel-secao" }, el("h2", { texto: titulo }), ...filhos);
const citado = (rotulo, texto) => el("div", { class: "papel-trecho" }, el("p", { class: "papel-rotulo", texto: rotulo }), el("blockquote", { texto }));
const lista = (classe, linhas) => el("ul", { class: classe }, ...linhas.map((x) => el("li", { texto: x })));

/** As respostas antes dos detalhes: uma caixa para cada parte que foi pedida. */
function resumo({ comandos: c, citacoes: j, revisao: r }) {
  const caixa = (nome, frase, classe, selos) => el("div", { class: `papel-caixa alerta ${classe}`.trim() }, el("p", { class: "papel-rotulo", texto: nome }), el("strong", { texto: frase }),
    selos.length ? el("div", { class: "papel-selos" }, ...selos) : null);
  const niveis = c ? Object.keys(NIVEL).filter((k) => c[k]).map((k) => selo(`${NIVEL[k][0]}: ${c[k]}`, NIVEL[k][1])) : [];
  const situacoes = j ? Object.keys(SITUACAO).filter((k) => j[k]).map((k) => selo(`${SITUACAO[k][0]}: ${j[k]}`, SITUACAO[k][2])) : [];
  const quantos = r ? r.reduce((n, x) => n + x.quantos, 0) : 0;
  return el("div", { class: "papel-resumo" },
    c ? caixa("Comandos para IA", vereditoDe(c)[2], vereditoDe(c)[0], niveis) : null,
    j ? caixa("Jurisprudência e leis", j.itens.length ? plural(j.itens.length + j.a_mais, "citação", "citações") : "Nenhuma citação",
      j.erro ? "alerta-erro" : j.atencao || j.nao_encontrada ? "alerta-aviso" : "", situacoes) : null,
    r ? caixa("Revisão do texto", quantos ? plural(quantos, "ponto para revisar", "pontos para revisar") : "Nada encontrado", quantos ? "alerta-aviso" : "", []) : null);
}

function comandos(rel, recortes) {
  const c = rel.comandos, conselhos = new Set(c.achados.map((a) => a.sugestao));
  const comum = c.achados.length > 1 && conselhos.size === 1 ? [...conselhos][0] : "";     // o mesmo conselho em todos: diz uma vez só
  return secao("Comandos para IA", el("p", { texto: [`${vereditoDe(c)[2]}.`, fraseDosComandos(rel), comum].filter(Boolean).join(" ") }),
    ...c.achados.map((a) => achado(a, comum ? "" : a.sugestao, naPagina(a, rel.origem), recortes.get(a))),
    c.a_mais ? el("p", { texto: semLugar(c.a_mais) }) : null);
}

function achado(a, conselho, onde, recorte) {
  return el("div", { class: `papel-achado${a.inteiro ? " papel-longo" : ""}` },
    el("div", { class: "papel-achado-topo" }, el("h3", { texto: a.titulo }), selo(NIVEL[a.nivel][0], NIVEL[a.nivel][1]),
      el("span", { class: "papel-lugar", texto: [lugares(a.onde), a.vezes > 1 ? plural(a.vezes, "vez", "vezes") : ""].filter(Boolean).join(" · ") })),
    el("p", { texto: [porqueNaoSeVe(a), a.explicacao, conselho].filter(Boolean).join(" ") }),
    // o trecho de um texto escondido longo é o começo dele: no papel vai o texto todo, uma vez só
    a.inteiro ? citado(`Texto escondido, inteiro (${plural(a.inteiro.length, "letra", "letras")})`, a.inteiro) : citado("Trecho do documento", a.trecho),
    a.decifrado ? citado(disfarce(a), a.decifrado) : a.disfarce ? el("p", { texto: disfarce(a) }) : null,
    onde ? pagina(onde.pagina, recorte) : null);
}

function pagina(n, r) {
  if (!r) return el("p", { class: "papel-lugar", texto: `A imagem da página ${n} não pôde ser carregada.` });
  const imagem = (x, alt, classe) => el("img", { src: x.src, alt, class: classe, width: String(x.largura), height: String(x.altura) });
  return el("div", { class: "papel-pagina" }, el("p", { class: "papel-rotulo", texto: `Na página ${n}` }),
    el("div", { class: "papel-pagina-imagens" }, imagem(r.mini, `Página ${n} inteira`, "papel-mini"),
      r.faixa ? imagem(r.faixa, `Parte da página ${n} com o lugar do trecho contornado`, "papel-faixa")
        : el("p", { texto: "O trecho está fora da folha: quem abre ou imprime o documento não o vê." })));
}

function citacoes(j) {
  if (!j.itens.length) return secao("Jurisprudência e leis", el("p", { texto: j.aviso_internet }), el("p", { texto: SEM_CITACAO }));
  return secao("Jurisprudência e leis", el("p", { texto: j.aviso_internet }),
    ...Object.entries(SITUACAO).flatMap(([k, [titulo]]) => {
      const itens = j.itens.filter((x) => x.situacao === k);
      return itens.length ? [el("h3", { class: "papel-grupo", texto: `${titulo} (${itens.length})` }), ...itens.map(citacao)] : [];
    }),
    j.a_mais ? el("p", { texto: semLugar(j.a_mais, "citação", "citações") }) : null);
}

/** Duas colunas: à esquerda, o que o documento cita e onde; à direita, o que se apurou. */
const linha = (nome, situacao, onde, longa, ...filhos) => el("div", { class: `papel-linha${longa ? " papel-longo" : ""}` },
  el("div", { class: "papel-linha-nome" }, el("strong", { texto: nome }), situacao, el("span", { class: "papel-lugar", texto: onde })), el("div", { class: "papel-linha-corpo" }, ...filhos));

function citacao(c) {
  const [, rotulo, classe] = SITUACAO[c.situacao], oficiais = dadosOficiais(c), fonte = fonteDe(c);
  return linha(c.rotulo, selo(maiuscula(rotulo), classe), lugares(c.onde), oficiais.reduce((n, [, v]) => n + String(v).length, 0) > LONGO,
    c.observacoes.length ? lista("papel-motivos", c.observacoes.map((o) => o.texto)) : null,
    c.situacao !== "confere" && c.trecho ? citado("Trecho do documento", c.trecho) : null,
    oficiais.length ? el("div", {}, el("p", { class: "papel-rotulo", texto: "O que a fonte diz" }), ficha(oficiais)) : null,
    fonte || c.link ? el("p", { class: "papel-lugar" }, fonte, fonte && c.link ? " " : "", c.link ? el("a", { href: c.link, texto: `Página oficial: ${sitio(c.link)}` }) : null) : null);
}
/** No papel o endereço precisa ser lido; inteiro, com a busca, ele não cabe. No PDF, o link leva a ele. */
function sitio(link) { try { return new URL(link).hostname; } catch { return link; } }

const revisao = (itens) => secao("Revisão do texto", ...(itens.length ? itens.map((x) => linha(x.titulo, null, maiuscula(vezesEPaginas(x)), false,
  lista("papel-motivos", x.trechos.map((t) => `“${t}”`)), el("p", { texto: explicacaoDaRevisao(x) }))) : [el("p", { texto: NADA_A_REVISAR })]));

const fora = (rel) => secao("O que ficou de fora", lista("papel-limites", deFora(rel)),
  rel.lido && rel.lido.length ? el("h3", { class: "papel-grupo", texto: "O que foi lido" }) : null,
  rel.lido && rel.lido.length ? ficha(rel.lido.map((x) => [x.parte, letrasLidas(x)]), "papel-lido") : null);
