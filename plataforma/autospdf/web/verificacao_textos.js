// O que o relatório da verificação de prompts, jurisprudência e leis diz (VER-01, ADR 92). A tela (verificacao.js), o papel
// (verificacao_papel.js) e o Markdown (verificacao_md.js) usam as mesmas palavras.

import { plural } from "./base.js";

export const NIVEL = { alto: ["Alto", "selo-indicios"], medio: ["Médio", "selo-inconclusiva"], baixo: ["Baixo", ""] };
export const VEREDITO = {
  risco: ["alerta-erro", "alerta", "Há ordem para IA neste documento", "Confira os trechos abaixo antes de usar resumo ou resposta automática sobre ele."],
  atencao: ["alerta-aviso", "alerta", "Há trechos para conferir", "Não está claro que sejam ordens para IA. Olhe antes de usar um resumo automático."],
  nada: ["", "check", "Nenhum comando encontrado no que foi lido", ""],
};
export const vereditoDe = (c) => VEREDITO[c.veredito] || VEREDITO.atencao;
// Na ordem em que pedem atenção: rótulo do grupo, do selo, cor, e se o grupo começa aberto.
export const SITUACAO = {
  erro: ["Não podem existir", "não pode existir", "selo-indicios", true], atencao: ["Pedem atenção", "atenção", "selo-inconclusiva", true],
  nao_encontrada: ["Não encontradas", "não encontrada", "selo-inconclusiva", true], nao_conferida: ["Não conferidas", "não conferida", "", false],
  confere: ["Conferem", "confere", "selo-sem_indicios", false],
};
const CAMPO_OFICIAL = { nome: "Nome", tribunal: "Tribunal", classe: "Classe", orgao: "Órgão", relator: "Relator", julgado_em: "Julgado em",
  afetado_em: "Afetado em", publicado_em: "Publicado em",
  data: "Data", situacao: "Situação", nota: "Nota", processo: "Processo paradigma", questao: "Questão", tese: "Tese", ementa: "Ementa", texto: "Texto",
  revogada_por: "Revogada por", ultimo_artigo: "Último artigo", grau: "Grau" };
const FORMATO = { pdf: "PDF", docx: "Word", html: "HTML", markdown: "Markdown", json: "JSON", texto: "Texto" };

export const dia = (v) => (/^\d{4}-\d\d-\d\d$/.test(v) ? v.split("-").reverse().join("/") : String(v));
export const minuscula = (s) => s.charAt(0).toLocaleLowerCase("pt-BR") + s.slice(1);
export const maiuscula = (s) => s.charAt(0).toLocaleUpperCase("pt-BR") + s.slice(1);
const vazias = (o) => !o || !Object.keys(o).length;

/** “PDF, 4 páginas”; no que não tem página, “Word, 1.200 letras”. */
export const formatoDe = (o) => `${FORMATO[o.formato] || o.formato}, ${o.paginas ? plural(o.paginas, "página", "páginas") : plural(o.letras, "letra", "letras")}`;

// ------------------------------------------------------------------ onde está
/** “Página 2, rodapé”; no Word e no texto colado, só o nome da parte. */
function lugar(o) {
  const parte = o.camada === "corpo" ? "" : o.local || "";
  return o.pagina ? `Página ${o.pagina}${parte ? `, ${minuscula(parte)}` : ""}` : parte || "No texto";
}
export function lugares(onde, maximo = 6) {
  const nomes = [...new Set((onde || []).map(lugar))];
  return nomes.slice(0, maximo).join("; ") + (nomes.length > maximo ? ` e mais ${plural(nomes.length - maximo, "lugar", "lugares")}` : "");
}
function intervalos(paginas) {
  const partes = [];
  for (const n of [...paginas].sort((a, b) => a - b)) { const u = partes[partes.length - 1]; if (u && u[1] === n - 1) u[1] = n; else partes.push([n, n]); }
  return partes.map(([a, b]) => (a === b ? `${a}` : `${a}-${b}`)).join(", ");
}
const nomePaginas = (p) => `${p.length === 1 ? "página" : "páginas"} ${intervalos(p)}`;
export const nasPaginas = (p) => (p.length ? ` (${nomePaginas(p)})` : "");
/** O primeiro lugar que dá para mostrar na página: só arquivo da plataforma tem página para mostrar. */
export const naPagina = (a, origem) => (origem.versao_id && a.onde.find((x) => x.pagina && x.retangulos.length)) || null;

// ------------------------------------------------------------------ comandos para IA
export function fraseDosComandos(rel) {
  const c = rel.comandos;
  return c.veredito !== "nada" ? vereditoDe(c)[3] : rel.nao_lido.length ? "Parte do arquivo não foi lida: veja no fim do relatório."
    : rel.incertos ? "Há texto que pode não aparecer para quem lê: veja no fim do relatório."
    : rel.dificeis ? "Há texto difícil de ver: veja no fim do relatório." : "Isso não garante que o documento seja seguro.";
}
export const semLugar = (n, um = "ponto", varios = "pontos") => `Há mais ${plural(n, `${um}, que não coube`, `${varios}, que não couberam`)} no relatório.`;
/** O que antecede o texto decifrado. Letra de outro alfabeto no lugar da nossa vem decifrada e sem disfarce a nomear. */
export const disfarce = (a) => (a.disfarce ? `Disfarce: ${a.disfarce}.${a.decifrado ? " Sem ele, o trecho diz:" : ""}` : a.decifrado ? "Com as letras certas, o trecho diz:" : "");
export const porqueNaoSeVe = (a) => (a.motivos.length ? `${a.incerto ? "Pode não aparecer" : "Não aparece"} para quem lê: ${a.motivos.join("; ")}.`
  : a.mencao ? "O texto parece falar do assunto, e não mandar." : a.onde.some((o) => o.camada === "ocr") ? "Veja na página se a imagem diz mesmo isso." : "");

// ------------------------------------------------------------------ jurisprudência e leis
export const SEM_CITACAO = "Nenhuma súmula, tema, lei ou processo foi reconhecido no texto.";
/** O que a fonte diz da citação: pares de nome e valor. */
export function dadosOficiais(c) {
  const pares = Object.entries(c.oficial || {}).filter(([k, v]) => CAMPO_OFICIAL[k] && v !== "" && v != null && typeof v !== "object" && typeof v !== "boolean")
    .map(([k, v]) => [CAMPO_OFICIAL[k], ["nota", "situacao"].includes(k) ? maiuscula(v) : dia(v)]);
  for (const x of (c.oficial && c.oficial.candidatos) || []) pares.push([x.tribunal,
    (x.texto || "Sem o texto oficial no programa.") + (["", "vigente"].includes(x.situacao) ? "" : ` (${maiuscula(x.situacao)}.)`)]);
  return pares;
}
export const fonteDe = (c) => (vazias(c.fonte) ? "" : `Fonte: ${c.fonte.nome}, ${c.fonte.internet ? "consultada em" : "tabela de"} ${dia(c.fonte.em || "")}.`);

// ------------------------------------------------------------------ revisão do texto
export const NADA_A_REVISAR = "Nenhuma sobra de ferramenta de IA, campo de modelo vazio ou data impossível.";
export const vezesEPaginas = (x) => [x.quantos > 1 ? plural(x.quantos, "vez", "vezes") : "", x.paginas.length ? nomePaginas(x.paginas) : ""].filter(Boolean).join(", ");
/** “mais 3 trechos diferentes”: os que não couberam na lista. O mesmo trecho repetido não conta. */
export const outros = (x) => (x.diferentes > x.trechos.length ? `mais ${plural(x.diferentes - x.trechos.length, "trecho diferente", "trechos diferentes")}` : "");
export const entreAspas = (x) => [...x.trechos.map((t) => `“${t}”`), outros(x) && `e ${outros(x)}`].filter(Boolean).join("; ");
export const explicacaoDaRevisao = (x) => x.explicacao + (outros(x) && ` Há ${outros(x)}.`);

// ------------------------------------------------------------------ o que ficou de fora
const comPonto = (s) => (/[.!?]”?$/.test(s) ? s : `${s}.`);
export const naoLido = (rel) => rel.nao_lido.map((n) => comPonto(maiuscula(n.texto) + (nasPaginas(n.paginas) || (n.quantos > 1 ? ` (${n.quantos})` : ""))));
/** O que talvez não apareça para quem lê, e o que aparece mas mal se vê: a frase de cada um e o que se achou, com o começo dos trechos. */
export const foraDaVista = (rel) => [[rel.incertos, "Texto que pode não aparecer para quem lê", "Veja se ele está à vista"],
  [rel.dificeis, "Texto difícil de ver, com letra muito pequena ou quase da cor do fundo", "Veja o que ele diz"]]
  .filter(([x]) => x).map(([x, oque, pedido]) => [`${oque}${nasPaginas(x.paginas)}. ${pedido}`, x]);
export const deFora = (rel) => [...foraDaVista(rel).map(([frase, x]) => comPonto(`${frase}: ${entreAspas(x)}`)), ...naoLido(rel), ...rel.limites];
export const letrasLidas = (x) => plural(x.letras, "letra", "letras") + (x.escondidas ? `, ${plural(x.escondidas, "escondida", "escondidas")}` : "");
