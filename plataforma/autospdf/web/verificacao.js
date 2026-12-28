// Verificar prompts, jurisprudência e leis (VER-01, ADR 92): o resumo no painel, o relatório e o cartão das fontes oficiais na administração.
// Os trechos vêm de documentos não confiáveis e podem ser ordens para IA: aqui entram sempre como texto, nunca como página.

import { api, app, avisar, botao, confirmarExplicito, copiar, dialogo, el, plural, quando, reativar, tamanho } from "./base.js";
import { icone } from "./icones.js";
import { relatorioEmMarkdown } from "./verificacao_md.js";
import { imprimirVerificacao, porNoPapel } from "./verificacao_papel.js";
import { dadosOficiais, deFora, dia, disfarce, entreAspas, explicacaoDaRevisao, fonteDe, formatoDe, fraseDosComandos, letrasLidas, lugares, maiuscula, minuscula,
  NADA_A_REVISAR, naPagina, nasPaginas, NIVEL, porqueNaoSeVe, SEM_CITACAO, semLugar, SITUACAO, vereditoDe, vezesEPaginas } from "./verificacao_textos.js";

const selo = (texto, classe) => el("span", { class: `selo ${classe}`.trim(), texto });

// ------------------------------------------------------------------ resumo no painel e na Atividade
export function cartaoVerificacao(t) {
  const r = t.resultado.verificacao_ia, c = r.comandos, j = r.citacoes, falta = r.revisao;
  const linha = (nome, selos) => el("div", { class: "linha-verificacao" }, el("strong", { texto: nome }), el("div", { class: "linha-selos" }, ...selos));
  const niveis = c && Object.keys(NIVEL).filter((k) => c[k]).map((k) => selo(`${NIVEL[k][0]}: ${c[k]}`, NIVEL[k][1]));
  const situacoes = j && Object.keys(SITUACAO).filter((k) => j[k]).map((k) => selo(`${SITUACAO[k][0]}: ${j[k]}`, SITUACAO[k][2]));
  return el("div", { class: "inspecao" },
    c ? linha("Comandos para IA", niveis.length ? niveis : [selo("Nada encontrado", "selo-normal")]) : null,
    j ? linha("Jurisprudência e leis", situacoes.length ? situacoes : [selo("Nenhuma citação", "selo-normal")]) : null,
    falta != null ? linha("Revisão do texto", [falta ? selo(`Para revisar: ${falta}`, "selo-inconclusiva") : selo("Nada encontrado", "selo-normal")]) : null,
    r.nao_lido ? el("p", { class: "ajuda", texto: "Parte do arquivo não foi lida. O relatório diz qual." }) : null,
    t.resultado.relatorio ? botao("Ver relatório", { icone: "lista", classe: "secundario largo", onclick: () => abrirRelatorioVerificacao(t) }) : null);
}

// ------------------------------------------------------------------ relatório
export async function abrirRelatorioVerificacao(t) {
  let rel;
  try { rel = await api("GET", `/api/v1/trabalhos/${t.id}/relatorio`); }
  catch (e) { avisar(e.message, "erro"); return; }
  const o = rel.origem;
  const sobre = [o.rotulo, formatoDe(o), `Verificado em ${quando(rel.verificado_em)}`].join(" · ");
  await dialogo(`Verificação: ${o.nome}`, (corpo) => {
    const conteudo = el("div", { class: "relatorio-verificacao" }, el("p", { class: "sutil", texto: sobre }), o.guarda ? el("p", { class: "ajuda", texto: o.guarda }) : null,
      rel.comandos ? parteComandos(rel, o) : null, rel.citacoes ? parteCitacoes(rel.citacoes) : null, rel.revisao ? parteRevisao(rel.revisao) : null, parteLimites(rel));
    corpo.append(el("div", { class: "linha-botoes" },
      botao("Copiar resumo", { icone: "copiar", classe: "secundario pequeno", onclick: () => copiar(resumoEmTexto(rel, sobre), "Resumo copiado.") }),
      botaoDoPapel(rel, corpo),
      botao("Baixar em .md para IA", { icone: "markdown", classe: "secundario pequeno", titulo: "O relatório completo em texto, com os trechos do documento marcados como dados, e não como ordens",
        onclick: () => baixarMarkdown(rel) }),
      rel.texto_visivel ? botao("Copiar só o texto visível", { icone: "copiar", classe: "secundario pequeno",
        titulo: "O texto do documento, sem o que está ou pode estar escondido nele",
        onclick: () => copiar(rel.texto_visivel,
          `Texto visível copiado, sem o que está ou pode estar escondido.${rel.nao_lido.length ? " O que não foi lido também não está nele." : ""}`,
          6000) }) : null),
      el("p", { class: "ajuda", texto: "O arquivo .md é este relatório completo, para enviar a uma IA. Ele leva o nome e trechos do documento: veja se ela pode recebê-los." }), conteudo);
  }, { largo: true });
}

function parteComandos(rel, origem) {
  const c = rel.comandos, [classe, ic, titulo] = vereditoDe(c);
  return el("section", { class: "secao-inspecao" }, el("h3", { texto: "Comandos para IA" }),
    el("div", { class: `alerta ${classe}`.trim() }, el("div", { class: "alerta-titulo" }, icone(ic, 16), el("strong", { texto: titulo })), el("p", { texto: fraseDosComandos(rel) })),
    c.achados.length ? el("ul", { class: "lista-verificacao" }, ...c.achados.map((a) => achado(a, origem))) : null,
    c.a_mais ? el("p", { class: "ajuda", texto: semLugar(c.a_mais) }) : null);
}

function achado(a, origem) {
  const [nivel, classe] = NIVEL[a.nivel];
  const porque = porqueNaoSeVe(a);
  const li = el("li", {},
    el("div", { class: "item-verificacao-topo" }, selo(nivel, classe), el("strong", { texto: a.titulo }),
      a.vezes > 1 ? el("span", { class: "sutil", texto: plural(a.vezes, "vez", "vezes") }) : null),
    el("p", { class: "ajuda", texto: `${lugares(a.onde)}.${porque ? ` ${porque}` : ""}` }),
    el("blockquote", { class: "trecho-verificacao", texto: a.trecho }),
    a.inteiro ? el("details", {}, el("summary", { texto: `Ler o texto escondido (${plural(a.inteiro.length, "letra", "letras")})` }),
      el("blockquote", { class: "trecho-verificacao", tabindex: "0", "aria-label": "Texto escondido", texto: a.inteiro })) : null,
    disfarce(a) ? el("p", { class: "ajuda", texto: disfarce(a) }) : null,
    a.decifrado ? el("blockquote", { class: "trecho-verificacao", texto: a.decifrado }) : null,
    el("p", { texto: [a.explicacao, a.sugestao].filter(Boolean).join(" ") }));
  const onde = naPagina(a, origem);
  if (onde) li.append(verNaPagina(origem.versao_id, onde, a.titulo));
  return li;
}

/** A página com o lugar do trecho contornado. Só carrega quando a pessoa pede. */
function verNaPagina(versaoId, o, titulo) {
  const area = el("div", { class: "previa-achado", hidden: true });
  const b = botao(`Mostrar na página ${o.pagina}`, { icone: "olho", classe: "fantasma pequeno", "aria-expanded": "false", onclick: () => {
    if (!area.childElementCount) area.append(app.paginaComDestaque(versaoId, o.pagina, o.retangulos, titulo));
    area.hidden = !area.hidden;
    b.setAttribute("aria-expanded", String(!area.hidden));
    b.querySelector("span").textContent = `${area.hidden ? "Mostrar na" : "Esconder a"} página ${o.pagina}`;
  } });
  return el("div", { class: "na-pagina" }, b, area);
}

function parteCitacoes(j) {
  const secao = el("section", { class: "secao-inspecao" }, el("h3", { texto: "Jurisprudência e leis" }), el("p", { class: "ajuda", texto: j.aviso_internet }));
  if (!j.itens.length) { secao.append(el("p", { texto: SEM_CITACAO })); return secao; }
  for (const [k, [titulo, , , aberto]] of Object.entries(SITUACAO)) {
    const itens = j.itens.filter((x) => x.situacao === k);
    if (itens.length) secao.append(el("details", { class: "dobra", open: aberto }, el("summary", {}, icone("baixo", 14), el("span", { texto: `${titulo} (${itens.length})` })),
      el("ul", { class: "lista-verificacao" }, ...itens.map(citacao))));
  }
  if (j.a_mais) secao.append(el("p", { class: "ajuda", texto: semLugar(j.a_mais, "citação", "citações") }));
  return secao;
}

function citacao(c) {
  const [, rotulo, classe] = SITUACAO[c.situacao];
  const oficial = dadosOficiais(c), fonte = fonteDe(c);
  return el("li", {},
    el("div", { class: "item-verificacao-topo" }, el("strong", { texto: c.rotulo }), selo(maiuscula(rotulo), classe), el("span", { class: "sutil", texto: lugares(c.onde) })),
    c.observacoes.length ? el("ul", { class: "motivos-verificacao" }, ...c.observacoes.map((o) => el("li", { texto: o.texto }))) : null,
    c.situacao !== "confere" && c.trecho ? el("blockquote", { class: "trecho-verificacao", texto: c.trecho }) : null,
    oficial.length ? el("details", {}, el("summary", { texto: "O que a fonte diz" }),
      el("dl", { class: "resumo-inspecao" }, ...oficial.flatMap(([k, v]) => [el("dt", { texto: k }), el("dd", { texto: v })]))) : null,
    el("div", { class: "rodape-verificacao" }, fonte ? el("span", { class: "sutil", texto: fonte }) : null,
      c.link ? el("a", { href: c.link, target: "_blank", rel: "noopener noreferrer", texto: "Abrir a página oficial" }) : null,
      c.copiar ? botao("Copiar o número", { icone: "copiar", classe: "fantasma mini", onclick: () => copiar(c.copiar, "Número copiado.") }) : null));
}

/** O que uma leitura de revisão teria tirado: sobra de ferramenta de IA, campo de modelo vazio, data impossível. */
function parteRevisao(itens) {
  return el("section", { class: "secao-inspecao" }, el("h3", { texto: "Revisão do texto" }),
    itens.length ? el("ul", { class: "lista-verificacao" }, ...itens.map((x) => el("li", {},
      el("div", { class: "item-verificacao-topo" }, el("strong", { texto: x.titulo }), el("span", { class: "sutil", texto: maiuscula(vezesEPaginas(x)) })),
      el("ul", { class: "motivos-verificacao" }, ...x.trechos.map((t) => el("li", { texto: `“${t}”` }))),
      el("p", { texto: explicacaoDaRevisao(x) }))))
      : el("p", { texto: NADA_A_REVISAR }));
}

function parteLimites(rel) {
  return el("section", { class: "secao-inspecao" }, el("h3", { texto: "O que ficou de fora" }),
    el("ul", { class: "limites-verificacao" }, ...deFora(rel).map((x) => el("li", { texto: x }))),
    rel.lido && rel.lido.length ? el("details", {}, el("summary", { texto: "O que foi lido" }), el("dl", { class: "resumo-inspecao" },
      ...rel.lido.flatMap((x) => [el("dt", { texto: x.parte }), el("dd", { texto: letrasLidas(x) })]))) : null,
    el("p", { class: "sutil", texto: `${tamanho(rel.origem.tamanho)} · SHA-256 ${rel.origem.sha256} · regras de ${dia(rel.regras)}` }));
}

function resumoEmTexto(rel, sobre) {
  const linhas = [`Verificação de prompts, jurisprudência e leis: ${rel.origem.nome}`, sobre, ""];
  if (rel.comandos) {
    linhas.push(`Comandos para IA: ${vereditoDe(rel.comandos)[2]}.`);
    for (const a of rel.comandos.achados) linhas.push(`- [${NIVEL[a.nivel][0]}] ${a.titulo}. ${lugares(a.onde)}`
      + `${a.motivos.length ? ` (${a.incerto ? "pode não aparecer: " : ""}${a.motivos.join("; ")})` : ""}: "${a.trecho}"`
      + (disfarce(a) ? ` ${disfarce(a)}${a.decifrado ? ` "${a.decifrado}"` : ""}` : ""));
    if (rel.comandos.a_mais) linhas.push(`- ${semLugar(rel.comandos.a_mais)}`);
    linhas.push("");
  }
  if (rel.citacoes) {
    linhas.push(`Jurisprudência e leis: ${rel.citacoes.aviso_internet}`);
    for (const c of rel.citacoes.itens) if (c.situacao !== "confere") linhas.push(`- [${SITUACAO[c.situacao][1]}] ${c.rotulo}. ${c.observacoes.map((o) => o.texto).join(" ")}`.trim());
    if (rel.citacoes.a_mais) linhas.push(`- ${semLugar(rel.citacoes.a_mais, "citação", "citações")}`);
    linhas.push(`Conferem: ${rel.citacoes.confere || 0}.`, "");
  }
  if (rel.revisao) {
    linhas.push("Revisão do texto:", ...rel.revisao.map((x) => `- ${x.titulo}${vezesEPaginas(x) && ` (${vezesEPaginas(x)})`}: ${entreAspas(x)}`),
      ...(rel.revisao.length ? [] : [`- ${NADA_A_REVISAR}`]), "");
  }
  return [...linhas, "O que ficou de fora:", ...deFora(rel).map((x) => `- ${x}`)].join("\n");
}

/** O nome do arquivo não diz o do documento: ele fica na lista de downloads do navegador e segue junto para a IA. */
function baixarMarkdown(rel) {
  const url = URL.createObjectURL(new Blob([relatorioEmMarkdown(rel)], { type: "text/markdown;charset=utf-8" }));
  const link = el("a", { href: url, download: `relatorio-de-verificacao-${String(rel.verificado_em).slice(0, 10)}.md`, class: "oculto" });
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
  avisar("Relatório baixado.", "ok");
}

/** O papel leva o que aqui está recolhido e a imagem das páginas, que é buscada na hora: num relatório longo demora, e o botão diz em que ponto está. */
function botaoDoPapel(rel, corpo) {
  const rotulo = "Imprimir ou salvar em PDF";
  const b = botao(rotulo, { icone: "arquivo", classe: "secundario pequeno", onclick: async () => {
    const dizer = (texto) => { b.querySelector("span").textContent = texto; };
    b.disabled = true; dizer("Preparando…");
    try { await imprimirVerificacao(rel, { avancar: (n, total) => dizer(`Preparando: ${n} de ${plural(total, "página", "páginas")}`), desistiu: () => !corpo.isConnected }); }
    catch { avisar("Não foi possível preparar o relatório para impressão. Tente de novo.", "erro"); }
    finally { dizer(rotulo); reativar(b); }
  } });
  return b;
}

/** Imprime uma cópia de outro relatório, com tudo aberto: a caixa de diálogo sairia cortada na primeira página. `linhas`: o que só o papel precisa dizer. */
export function imprimir(titulo, conteudo, linhas = []) {
  const copia = conteudo.cloneNode(true);
  for (const d of copia.querySelectorAll("details")) d.open = true;
  for (const x of copia.querySelectorAll(".nao-imprimir")) x.remove();
  porNoPapel(el("div", { class: "folha-impressao" }, el("h1", { texto: titulo }), ...linhas.map((x) => el("p", { texto: x })), copia));
}

// ------------------------------------------------------------------ assistente de IA: ordem escondida nas páginas que ele vai ler
/** Chama `enviar(false)`. Se o servidor avisar que há ordem para IA, ou outro texto, que ninguém vê nas páginas, mostra onde e só repete com o sim da pessoa. */
export async function comAvisoDeOrdemEscondida(enviar) {
  try { return await enviar(false); }
  catch (e) {
    if (e.codigo !== "comando_escondido_requer_confirmacao") throw e;
    const avisos = e.dados.avisos || [];
    const ok = await confirmarExplicito({ mensagem: e.message, perigo: true,
      titulo: avisos.some((a) => a.ordem) ? "Há ordem para IA que pode estar escondida" : "Há texto que pode não aparecer no documento",
      extra: el("ul", { class: "lista-riscos" }, ...avisos.map((a) => el("li", { texto: a.titulo + nasPaginas(a.paginas) }))),
      caixa: "Quero que o assistente leia o documento mesmo assim.", acao: "Continuar" });
    return ok ? enviar(true) : null;
  }
}

/** Os avisos que acompanham a resposta do assistente, ou null. Só o que é ordem é chamado de ordem: texto escondido pode ser sobra de edição. */
export function avisosDoDocumento(alertas) {
  const dizer = (lista) => lista.map((a) => minuscula(a.titulo) + nasPaginas(a.paginas)).join("; ");
  const ordens = (alertas || []).filter((a) => a.ordem), outros = (alertas || []).filter((a) => !a.ordem);
  const frases = [ordens.length ? `O documento tem ordem dirigida a programas de IA: ${dizer(ordens)}. Confira o resultado no próprio documento.` : "",
    outros.length ? `Há o que conferir neste documento: ${dizer(outros)}.` : ""].filter(Boolean);
  return frases.length ? el("p", { class: "aviso-ia" }, icone("alerta", 14), el("span", { texto: frases.join(" ") })) : null;
}

// ------------------------------------------------------------------ administração: as fontes oficiais
/** Cartão de Configurações. `t` são as peças de paineis.js. */
export async function cartaoConsultas(t, recarregar) {
  let r;
  try { r = await api("GET", "/api/v1/admin/consultas"); }
  catch (e) { return t.cartao("Jurisprudência e leis: fontes oficiais", el("p", { class: "erro", texto: e.message })); }
  const b = botao(r.ligada ? "Desligar a consulta" : "Ligar a consulta", { icone: "nuvem", classe: "secundario", id: "ligar-consulta",
    desativado: !r.instalada && !r.ligada, onclick: async () => {
    if (!r.ligada && !await confirmarExplicito({ titulo: "Ligar a consulta às fontes oficiais", acao: "Ligar", caixa: "Quero ligar a consulta.",
      mensagem: "Ao conferir citações, o servidor passa a perguntar a fontes oficiais se a lei, o tema ou o julgado existe. Sai só o "
        + "identificador da citação, nunca o documento. O número de um processo só sai quando a pessoa marca essa opção no pedido. Cada fonte vê o endereço IP deste servidor.",
      extra: r.fontes.length ? el("ul", { class: "lista-riscos" }, ...r.fontes.map((f) => el("li", { texto: `${f.nome} (${f.sites.join(", ")})` }))) : null })) return;
    b.disabled = true;
    try { await api("POST", "/api/v1/admin/consultas/configuracao", { internet: !r.ligada }); avisar(r.ligada ? "Consulta desligada." : "Consulta ligada.", "ok"); }
    catch (e) { avisar(e.message, "erro"); reativar(b); return; }
    await recarregar();                                         // a página é redesenhada: o foco volta para o mesmo botão, não para o começo
    const novo = document.getElementById("ligar-consulta");
    if (novo) novo.focus();
  } });
  const situacao = !r.instalada ? "Serviço não instalado" : !r.disponivel ? "Serviço fora do ar" : r.ligada ? "Ligada" : "Desligada";
  return t.cartao("Jurisprudência e leis: fontes oficiais", el("dl", { class: "lista-dados larga" }, el("dt", { texto: "Consulta à internet" }), el("dd", { texto: situacao })),
    el("p", { class: "ajuda", texto: r.instalada ? "Sem a consulta, a conferência usa só as tabelas que vêm no programa."
      : "A conferência usa só as tabelas que vêm no programa. Para consultar as fontes, siga a seção “Internet da conferência de jurisprudência e leis” do guia de instalação." }), b,
    r.fontes.length ? el("ul", { class: "lista-fontes" }, ...r.fontes.map((f) => linhaFonte(f, r))) : null,
    el("details", {}, el("summary", { texto: "Tabelas que vêm no programa" }), el("ul", { class: "lista-enderecos" }, ...r.tabelas.map((x) =>
      el("li", { texto: `${x.nome}: ${x.alcance}. Tabela de ${dia(x.em)}.` })))));
}

/** Como foi o último pedido a esta fonte. Quem recusou fica em repouso, que pode durar horas: a hora da volta vem calculada. */
function ultimoPedido(f) {
  const resposta = f.ultima_resposta ? quando(f.ultima_resposta) : "";
  if (["respondeu", "sem_uso"].includes(f.situacao)) return resposta && `respondeu em ${resposta}`;
  return (f.repouso_s ? `recusou a consulta; nova tentativa depois de ${quando(new Date(Date.now() + f.repouso_s * 1000))}` : "o último pedido falhou")
    + (resposta && ` (última resposta em ${resposta})`);
}

function linhaFonte(f, r) {
  const situacao = el("span", { class: "sutil", role: "status", texto: ultimoPedido(f) });
  const b = r.testes.includes(f.id) ? botao("Testar", { classe: "fantasma mini", "aria-label": `Testar ${f.nome}`, desativado: !r.ligada || !r.disponivel, onclick: async () => {
    b.disabled = true; situacao.textContent = "perguntando…";
    try { const x = await api("POST", "/api/v1/admin/consultas/testar", { fonte: f.id });
      situacao.textContent = x.respondeu ? `respondeu em ${String(x.segundos).replace(".", ",")} s` : x.mensagem; }
    catch (e) { situacao.textContent = e.message; }
    reativar(b);
  } }) : null;
  return el("li", {}, el("a", { href: f.endereco, target: "_blank", rel: "noopener noreferrer", texto: f.nome }), b, situacao);
}
