// O arquivo de uma automação (exportar e importar) e a conferência do que vem de fora, seja um arquivo ou um modelo pronto. Nada aqui toca na tela.
// O arquivo é dado hostil: os tipos são conferidos, o que esta instalação não tem é dito etapa por etapa, e quem valida de verdade é o servidor, ao salvar.

export const FORMATO = "autospdf-automacao";
export const VERSAO = 1;
export const MAX_BYTES = 2 * 1024 * 1024;
export const MASCARA = "••••";
const MAX_ETAPAS = 10, MAX_NOTAS = 20;
const DA_EXECUCAO = new Set(["destino", "confirmar_alteracao_assinado"]);
const RESULTADOS = ["nova_versao", "novo_documento"];
const DO_ARQUIVO = new Set(["formato", "versao", "nome", "descricao", "resultado", "etapas"]);
const DA_ETAPA = new Set(["operacao", "parametros"]);

const objeto = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const curto = (t) => (t.length > 60 ? t.slice(0, 60) + "…" : t);

export function nomeDoArquivo(nome) {
  const limpo = Array.from(String(nome).replace(/[\\/:*?"<>|\u0000-\u001f\u007f]/g, "_")).slice(0, 80).join("").replace(/^[.\s]+|[.\s]+$/g, "");
  return `${limpo || "automacao"}.json`;
}

/** O que vai no arquivo de uma automação da lista, os valores sigilosos que ficam de fora e as ferramentas cujas opções não dá para levar. */
export function paraArquivo(a, operacao) {
  const sigilos = [], semOpcoes = [], nomes = [];
  const etapas = (a.passos || []).map((ps, i) => {
    const op = operacao(ps.operacao), parametros = {};
    nomes.push(op ? op.nome : ps.operacao);
    if (!op) { semOpcoes.push(ps.operacao); return { operacao: ps.operacao, parametros }; }   // sem o catálogo não se sabe o que é sigiloso
    for (const [nome, v] of Object.entries(ps.parametros || {})) {
      if (DA_EXECUCAO.has(nome)) continue;
      const p = op.parametros.find((x) => x.nome === nome);
      if (p && p.sigiloso && v !== "" && v != null) {
        parametros[nome] = MASCARA;
        sigilos.push(`${p.rotulo} (etapa ${i + 1})`);
      } else parametros[nome] = v;
    }
    return { operacao: ps.operacao, parametros };
  });
  const conteudo = { formato: FORMATO, versao: VERSAO, nome: a.nome, descricao: `Etapas: ${nomes.join("; ")}.`,
    resultado: RESULTADOS.includes(a.destino) ? a.destino : RESULTADOS[0], etapas };
  return { conteudo, sigilos, semOpcoes };
}

/** O texto de um arquivo vira um rascunho para o editor. O que não tem o formato esperado é recusado por inteiro, com o motivo. */
export function lerArquivo(texto) {
  const recusar = (motivo) => { throw new Error(motivo); };
  const estranho = "Este não é um arquivo de automação do AutosPDF.";
  let d;
  try { d = JSON.parse(texto.replace(/^\uFEFF/, "")); } catch { recusar(estranho); }
  if (!objeto(d) || d.formato !== FORMATO || !Number.isInteger(d.versao) || d.versao < 1) recusar(estranho);
  if (d.versao > VERSAO) recusar("Este arquivo foi feito por uma versão mais nova do AutosPDF e não pode ser aberto aqui.");
  if (typeof d.nome !== "string") recusar("O nome da automação está em formato errado neste arquivo.");
  if (!Array.isArray(d.etapas) || d.etapas.length < 1 || d.etapas.length > MAX_ETAPAS) recusar(`A automação precisa ter de 1 a ${MAX_ETAPAS} etapas.`);
  const passos = d.etapas.map((e, i) => {
    if (!objeto(e) || typeof e.operacao !== "string" || !/^[a-z0-9_]{1,60}$/.test(e.operacao) || (e.parametros !== undefined && !objeto(e.parametros)))
      recusar(`Etapa ${i + 1}: o arquivo está em formato errado.`);
    return { operacao: e.operacao, parametros: e.parametros || {} };
  });
  const notas = [];
  if (d.resultado !== undefined && !RESULTADOS.includes(d.resultado)) notas.push("O destino do resultado não é aceito aqui: ficou “Nova versão”.");
  if (Object.keys(d).some((k) => !DO_ARQUIVO.has(k)) || d.etapas.some((e) => Object.keys(e).some((k) => !DA_ETAPA.has(k))))
    notas.push("O arquivo traz outras informações, que foram ignoradas.");
  return { nome: Array.from(d.nome.trim()).slice(0, 100).join(""), destino: RESULTADOS.includes(d.resultado) ? d.resultado : RESULTADOS[0], passos, notas };
}

/** O valor, se o campo o aceita; senão `undefined`. */
function aceito(p, v) {
  if (p.tipo === "booleano") return typeof v === "boolean" ? v : undefined;
  if (p.tipo === "inteiro" || p.tipo === "numero") {
    const numero = typeof v === "number" && Number.isFinite(v) && (p.tipo === "numero" || Number.isInteger(v));
    return numero && !(v < p.minimo) && !(v > p.maximo) ? v : undefined;
  }
  if (p.tipo === "opcao") {
    if (typeof v !== "string" && typeof v !== "number") return undefined;
    const x = String(p.apelidos && Object.hasOwn(p.apelidos, v) ? p.apelidos[v] : v);
    return p.opcoes.some((o) => String(o.valor) === x) ? x : undefined;
  }
  if (p.tipo === "cor") return typeof v === "string" && /^#[0-9a-f]{6}$/i.test(v) ? v : undefined;
  const cabe = typeof v === "string" && v.length <= (p.maximo ?? (p.tipo === "paginas" ? 500 : 20000)) && !v.includes("\u0000");
  return cabe && (p.tipo === "texto_longo" || !/[\r\n]/.test(v)) ? v : undefined;   // o campo de uma linha engoliria a quebra sem avisar
}

/**
 * As opções de uma etapa que veio de fora, contra o que esta tela tem. `visiveis`: os parâmetros que um passo mostra; `fixos`: os que a automação
 * trava; `tipos`: os que o editor sabe mostrar. Devolve o que o editor preenche (`salvos`), o que ele leva sem mostrar (`extras`) e o que dizer.
 */
export function conferirEtapa(parametros, op, visiveis, fixos, tipos) {
  const salvos = {}, extras = {}, notas = [];
  for (const [nome, v] of Object.entries(parametros)) {
    if (DA_EXECUCAO.has(nome) || v === null) continue;
    const qualquer = op.parametros.find((x) => x.nome === nome);
    if (!qualquer) {   // uma opção desligada (false) que falta aqui não muda nada
      if (v !== false) notas.push(`a opção “${curto(nome)}” não existe nesta instalação e ficou de fora.`);
      continue;
    }
    if (Object.hasOwn(fixos, nome)) {
      if (v !== fixos[nome]) notas.push(`“${qualquer.rotulo}” não muda numa automação. Ficou o valor que ela usa.`);
      continue;
    }
    const p = visiveis.find((x) => x.nome === nome);
    if (!p) continue;   // só vale com uma escolha que a automação não tem
    if (p.sigiloso) {
      if (v === "") continue;
      salvos[nome] = MASCARA;
      notas.push(`“${p.rotulo}” não vem no arquivo. ${p.tipo === "imagem" ? "Escolha a imagem de novo." : "Digite de novo."}`);
      continue;
    }
    const recusado = `o valor de “${p.rotulo}” não é aceito aqui. Confira o que ficou.`;
    if (!tipos.has(p.tipo)) {
      if (!Array.isArray(v)) { notas.push(recusado); continue; }
      extras[nome] = v;
      notas.push(`“${p.rotulo}” não aparece no editor e fica como está no arquivo.`);
    } else if (p.tipo === "multiplas") {
      if (!Array.isArray(v)) { notas.push(recusado); continue; }
      const tem = v.filter((x) => p.opcoes.some((o) => o.valor === x));
      for (const x of v.filter((y) => !tem.includes(y))) notas.push(`“${p.rotulo}”: “${curto(String(x))}” não existe nesta instalação e ficou de fora.`);
      salvos[nome] = tem;   // vazio fica vazio: deixar o padrão marcaria o que o arquivo não pedia
    } else {
      const bom = aceito(p, v);
      if (bom === undefined) notas.push(recusado);
      else salvos[nome] = bom;
    }
  }
  if (notas.length > MAX_NOTAS) notas.splice(MAX_NOTAS, Infinity, `mais ${(notas.length - MAX_NOTAS).toLocaleString("pt-BR")} avisos desta etapa.`);
  return { salvos, extras, notas };
}
