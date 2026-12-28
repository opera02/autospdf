// Ações sobre os arquivos selecionados, de uma vez (baixar, mover, excluir e compartilhar), e os atalhos da lista.

import { abrirMenu, api, app, avisar, baixarComo, confirmarExplicito, dialogo, el, estado, plural } from "./base.js";
import { baixarPdf } from "./imprimir.js";

const MAX_ZIP = 50; // o mesmo limite do servidor

app.baixarSelecionados = async () => {
  const sel = estado.selecao;
  if (!sel.length) return;
  if (sel.length === 1) return baixarPdf(sel[0].versao_id, sel[0].nome);
  if (sel.length > MAX_ZIP) {
    avisar(`O ZIP leva até ${MAX_ZIP} arquivos. Há ${sel.length} selecionados: desmarque ${sel.length - MAX_ZIP}.`, "erro", { duracao: 10000 });
    return;
  }
  // Os ids não são sigilosos e vão no endereço, para o navegador gravar o ZIP direto no disco.
  try { await baixarComo("/api/v1/versoes-zip?" + sel.map((s) => "versao=" + encodeURIComponent(s.versao_id)).join("&"), "Arquivos.zip"); }
  catch (e) {
    avisar(e.status === 404 ? "Um dos arquivos selecionados não está mais disponível para você. Nada foi baixado." : e.message, "erro", { duracao: 10000 });
    if (e.status === 404) await atualizar();
  }
};

app.menuSelecao = (ancora) => abrirMenu(ancora, [
  { rotulo: "Mover para pasta…", icone: "mover", acao: () => app.moverSelecionados() },
  { rotulo: "Compartilhar selecionados…", icone: "compartilhado", acao: () => app.compartilharSelecionados() },
  "-",
  { rotulo: "Excluir…", icone: "lixeira", perigo: true, acao: () => app.excluirSelecionados() },
], { rotulo: "Ações dos selecionados" });

async function atualizar() {
  try { await app.carregarArquivos(); app.atualizarTudo(); }
  catch (e) { avisar(`A lista não foi atualizada: ${e.message}`, "erro"); }
  if (estado.gaveta && app.recarregarDetalhes) app.recarregarDetalhes();
}

/** Os selecionados que são da pessoa (só neles ela pode agir) e a frase sobre os que ficam de fora. Null se nada há a fazer. */
async function meusSelecionados(semNenhum) {
  const ids = estado.selecao.map((s) => s.documento_id);
  if (!ids.length) return null;
  try { await app.garantirArquivos(ids); }
  catch (e) { avisar(e.message, "erro"); return null; }
  const meus = ids.map((id) => app.arquivo(id)).filter((a) => a && a.sou_dono);
  if (!meus.length) { avisar(`${semNenhum} Nenhum dos selecionados é seu.`, "erro"); return null; }
  const fora = ids.length - meus.length;
  return { meus, fora: fora ? ` ${plural(fora, "selecionado não é seu e fica como está", "selecionados não são seus e ficam como estão")}.` : "" };
}

/** Um pedido por arquivo. Uma falha não para os demais. */
async function emCada(arquivos, pedir) {
  const feitos = [], falhas = [];
  for (const a of arquivos) {
    try { await pedir(a); feitos.push(a); }
    catch (e) { falhas.push({ a, motivo: e.message }); }
  }
  return { feitos, falhas };
}

const listaDeNomes = (linhas) => el("ul", { class: "lista-nomes" }, linhas.map((texto) => el("li", { texto })));

/** Diz o que foi feito. Se algo falhou, uma caixa lista o que foi e o que não foi. */
async function relatar({ feitos, falhas }, um, varios, depois = "") {
  if (!falhas.length) { avisar(`${plural(feitos.length, um, varios)}${depois}.`, "ok"); return; }
  await dialogo("Nem tudo foi feito", (corpo) => {
    if (feitos.length) corpo.append(el("p", { class: "texto-dialogo", texto: `${plural(feitos.length, um, varios)}${depois}:` }), listaDeNomes(feitos.map((a) => a.nome)));
    corpo.append(el("p", { class: "texto-dialogo", texto: `${plural(falhas.length, "arquivo ficou como estava", "arquivos ficaram como estavam")}:` }),
      listaDeNomes(falhas.map(({ a, motivo }) => `${a.nome}: ${motivo}`)));
  });
}

let ocupado = false; // Delete repetido não abre duas confirmações
async function umDeCadaVez(acao) {
  if (ocupado) return;
  ocupado = true;
  try { await acao(); } finally { ocupado = false; }
}

app.excluirSelecionados = () => umDeCadaVez(async () => {
  const s = await meusSelecionados("Só quem é dono exclui um arquivo.");
  if (!s) return;
  const n = s.meus.length;
  const ok = await confirmarExplicito({
    titulo: n === 1 ? "Excluir arquivo" : "Excluir arquivos",
    mensagem: `${plural(n, "arquivo vai", "arquivos vão")} para a lixeira e todos os compartilhamentos ${n === 1 ? "dele" : "deles"} ` +
      `(inclusive links externos) serão revogados.${s.fora}`,
    extra: listaDeNomes(s.meus.map((a) => a.nome)), caixa: `Confirmo que quero excluir ${plural(n, "arquivo", "arquivos")}.`, acao: "Excluir", perigo: true,
  });
  if (!ok) return;
  const r = await emCada(s.meus, (a) => api("DELETE", `/api/v1/arquivos/${a.id}?confirmar=true`));
  const sairam = new Set(r.feitos.map((a) => a.id));
  estado.selecao = estado.selecao.filter((x) => !sairam.has(x.documento_id));
  if (sairam.has(estado.gaveta)) app.fecharDetalhes();
  await atualizar();
  await relatar(r, "arquivo excluído", "arquivos excluídos");
});

app.moverSelecionados = () => umDeCadaVez(async () => {
  const s = await meusSelecionados("Só quem é dono move um arquivo.");
  if (!s) return;
  const r = await app.pedirPasta({
    id: "varios", atual: null, texto: `${plural(s.meus.length, "arquivo vai", "arquivos vão")} para a pasta escolhida.${s.fora}`,
    enviar: async (pasta) => {
      const mudam = s.meus.filter((a) => (a.pasta || "/") !== pasta);
      return { ...await emCada(mudam, (a) => api("PATCH", `/api/v1/arquivos/${a.id}`, { pasta })), pasta, jaEstavam: s.meus.length - mudam.length };
    },
  });
  if (!r) return;
  await atualizar();
  if (r.jaEstavam) avisar(`${plural(r.jaEstavam, "arquivo já estava nessa pasta", "arquivos já estavam nessa pasta")}.`, "info");
  if (r.feitos.length || r.falhas.length) await relatar(r, "arquivo movido", "arquivos movidos", ` para ${r.pasta === "/" ? "a raiz de Meus arquivos" : r.pasta}`);
});

app.compartilharSelecionados = () => umDeCadaVez(async () => {
  const s = await meusSelecionados("Só quem é dono compartilha um arquivo.");
  if (s) await app.compartilharVarios(s.meus, s.fora);
});

// Atalhos da lista de arquivos: Ctrl+A seleciona todos e Delete exclui os selecionados, com a confirmação.
document.addEventListener("keydown", (ev) => {
  const todos = (ev.ctrlKey || ev.metaKey) && !ev.shiftKey && !ev.altKey && ev.key.toLowerCase() === "a";
  if ((!todos && ev.key !== "Delete") || ev.repeat || estado.vista !== "arquivos") return;
  if (!["arquivos", "compartilhados", "ferramentas"].includes(estado.secao) || document.querySelector("dialog[open], .menu-suspenso")) return;
  const alvo = ev.target, conteudo = document.getElementById("conteudo");
  if (alvo !== document.body && !(conteudo && (conteudo.contains(alvo) || alvo.contains(conteudo)))) return; // só com o foco na lista, na moldura dela ou em nada
  if (/^(input|select|textarea)$/i.test(alvo.tagName) && alvo.type !== "checkbox") return;
  if (todos) { ev.preventDefault(); app.selecionarTodos(); }
  else if (estado.selecao.length) { ev.preventDefault(); app.excluirSelecionados(); }
});
