// Assistente de IA (IA-01, ADR 47): perguntar, resumir, pedir uma ação e sugerir nome e pasta, na gaveta de detalhes.
// O assistente responde e propõe; quem age é a pessoa. Tudo o que vem do modelo entra na página como texto (textContent).

import { $, SITUACAO, acompanharTrabalho, api, app, avisar, botao, confirmarExplicito, copiar, el, estado, plural, reativar } from "./base.js";
import { icone } from "./icones.js";
import { avisosDoDocumento, comAvisoDeOrdemEscondida } from "./verificacao.js";

const MODOS = [["pergunta", "Perguntar"], ["resumo", "Resumir"], ["acao", "Pedir uma ação"], ["classificar", "Nome e pasta"]];
const DESTINOS = [["nova_versao", "Nova versão"], ["novo_documento", "Novo arquivo"]];
const memoria = { modo: "pergunta", textos: new Map() }; // rascunhos por arquivo e modo, só na memória desta página
let sequencia = 0;

/** Pergunta ao servidor se o assistente está ligado (GET /api/v1/ia). */
app.detectarIA = async () => {
  try { estado.ia = await api("GET", "/api/v1/ia"); } catch { estado.ia = { habilitado: false }; }
  return estado.ia;
};

/** Abre a gaveta de detalhes já na seção do assistente. */
app.abrirAssistente = async (docId) => {
  await app.abrirDetalhes(docId);
  const s = $("#secao-assistente");
  if (!s) return;
  s.open = true;
  s.scrollIntoView({ block: "start" });
  const t = s.querySelector("textarea, .assistente-form button");
  if (t) t.focus({ preventScroll: true });
};

/** Preenche `alvo` com o assistente para o arquivo `d` (resposta de GET /arquivos/{id}), sobre a versão atual. */
app.montarAssistente = (d, alvo) => {
  const info = estado.ia;
  const v = d.versoes[0];
  const id = "ia-" + ++sequencia;
  const corpo = el("div", { class: "assistente-form" });
  const resultado = el("div", { class: "assistente-resultado", "aria-live": "polite" });
  const seg = el("div", { class: "segmentado", role: "radiogroup", "aria-label": "O que pedir ao assistente" });
  for (const [valor, rotulo] of MODOS) {
    const r = el("input", { type: "radio", name: id + "-modo", value: valor, id: `${id}-${valor}` });
    r.checked = memoria.modo === valor;
    r.addEventListener("change", () => { memoria.modo = valor; resultado.replaceChildren(); desenharModo(); });
    seg.append(el("label", { class: "segmento", for: r.id }, r, el("span", { texto: rotulo })));
  }
  alvo.replaceChildren(origem(info), seg, corpo, resultado);
  desenharModo();

  function desenharModo() {
    const modo = memoria.modo;
    const chave = `${d.id}:${modo}`;
    corpo.replaceChildren();
    let texto = null;
    let paginas = null;
    if (modo === "pergunta" || modo === "acao") {
      const max = modo === "pergunta" ? info.max_pergunta : info.max_pedido;
      texto = el("textarea", { id: id + "-texto", rows: 3, maxlength: max,
        placeholder: modo === "pergunta" ? "Ex.: qual é o prazo de vigência do contrato?" : "Ex.: comprima e numere as páginas no rodapé" });
      texto.value = memoria.textos.get(chave) || "";
      texto.addEventListener("input", () => memoria.textos.set(chave, texto.value));
      corpo.append(el("label", { class: "rotulo", for: texto.id, texto: modo === "pergunta" ? "Sua pergunta sobre o arquivo" : "O que fazer com o arquivo" }), texto);
    }
    if (modo === "pergunta" || modo === "resumo") {
      paginas = el("input", { id: id + "-paginas", class: "campo-curto", placeholder: "Todas", maxlength: 200, inputmode: "numeric",
        "aria-describedby": id + "-paginas-ajuda" });
      corpo.append(el("div", { class: "campo-linha" }, el("label", { class: "rotulo", for: paginas.id, texto: "Páginas" }), paginas),
        el("p", { class: "ajuda", id: id + "-paginas-ajuda", texto: `Deixe em branco para o arquivo todo (${plural(v.paginas ?? 0, "página", "páginas")}) ou use intervalos, como 1-5,8.` }));
    }
    if (modo === "acao") corpo.append(el("p", { class: "ajuda", texto: "O assistente não vê o arquivo para montar os passos: ele só escolhe operações do AutosPDF a partir do seu pedido. Nada é feito antes de você conferir e confirmar." }));
    if (modo === "classificar") corpo.append(el("p", { class: "ajuda", texto: "O assistente lê o começo do arquivo e sugere um nome e uma das suas pastas. Nada muda até você aplicar a sugestão." }));
    const rotulo = { pergunta: "Perguntar", resumo: "Resumir", acao: "Propor passos", classificar: "Sugerir nome e pasta" }[modo];
    const enviar = botao(rotulo, { icone: "assistente", classe: "primario pequeno", onclick: () => pedir(modo, texto, paginas, enviar) });
    corpo.append(enviar);
  }

  async function pedir(modo, texto, paginas, b) {
    const corpoPedido = { versao_id: v.id };
    if (modo === "pergunta" || modo === "resumo") {
      corpoPedido.modo = modo;
      if (paginas.value.trim()) corpoPedido.paginas = paginas.value.trim();
    }
    if (modo === "pergunta") {
      if (!texto.value.trim()) { resultado.replaceChildren(el("p", { class: "erro", texto: "Escreva a pergunta." })); texto.focus(); return; }
      corpoPedido.pergunta = texto.value.trim();
    }
    if (modo === "acao") {
      if (!texto.value.trim()) { resultado.replaceChildren(el("p", { class: "erro", texto: "Descreva o que deseja fazer com o arquivo." })); texto.focus(); return; }
      corpoPedido.pedido = texto.value.trim();
    }
    if (info.externo) {
      const ok = await confirmarExplicito({
        titulo: "Enviar a um provedor externo?",
        mensagem: modo === "acao"
          ? "O assistente deste servidor usa a Anthropic, fora do escritório. Só o seu pedido é enviado; o arquivo não."
          : `O assistente deste servidor usa a Anthropic, fora do escritório. O texto ${modo === "classificar" ? "do começo do arquivo e os nomes das suas pastas" : "das páginas escolhidas"} sai do servidor para ser processado.`,
        caixa: "Confirmo o envio deste pedido ao provedor externo.", acao: "Enviar" });
      if (!ok) return;
      corpoPedido.confirmar_envio_externo = true;
    }
    const caminho = { pergunta: "/api/v1/ia/perguntar", resumo: "/api/v1/ia/perguntar", acao: "/api/v1/ia/propor", classificar: "/api/v1/ia/classificar" }[modo];
    b.disabled = true;
    resultado.replaceChildren(el("div", { class: "carregando" }, el("span", { class: "girando" }), el("span", { texto: "O assistente está trabalhando…" })));
    try {
      const r = await comAvisoDeOrdemEscondida((confirmado) => api("POST", caminho, confirmado ? { ...corpoPedido, confirmar_comando_escondido: true } : corpoPedido));
      if (!r) { resultado.replaceChildren(); return; }
      if (modo === "acao") resultado.replaceChildren(proposta(d, v, r));
      else if (modo === "classificar") resultado.replaceChildren(classificacao(d, v, r));
      else resultado.replaceChildren(resposta(d, v, r));
    } catch (e) {
      resultado.replaceChildren(erro(e, paginas));
    } finally { reativar(b); }
  }
};

function origem(info) {
  const texto = info.externo
    ? `Provedor externo: Anthropic (${info.modelo}). Cada pedido pede sua confirmação antes de sair do servidor.`
    : `Modelo do escritório (${info.modelo}). O texto fica na rede do escritório.`;
  return el("p", { class: "ajuda assistente-origem" + (info.externo ? " externo" : "") }, icone(info.externo ? "nuvem" : "cadeado", 14), el("span", { texto }));
}

function erro(e, paginas) {
  const c = el("div", { class: "assistente-erro" }, el("p", { class: "erro", role: "alert", texto: e.message }));
  const intervalos = e.codigo === "documento_longo" && e.dados && e.dados.detalhe && e.dados.detalhe.intervalos;
  if (intervalos && intervalos.length && paginas) {
    c.append(el("p", { class: "ajuda", texto: "Intervalos que cabem no limite:" }),
      el("div", { class: "assistente-intervalos" }, ...intervalos.map((i) => botao(i, { classe: "secundario mini", titulo: `Usar as páginas ${i}`,
        onclick: () => { paginas.value = i; paginas.focus(); } }))));
  }
  return c;
}

/** " a partir da página 3" ou " a partir das páginas 1-5". */
function origemPaginas(p) {
  return /[-,]/.test(p) ? ` a partir das páginas ${p}` : ` a partir da página ${p}`;
}

function rodape(r, extra = "") {
  return el("p", { class: "sutil assistente-rodape", texto: `Gerado por IA (${r.modelo}, ${r.externo ? "provedor externo" : "modelo do escritório"})${extra}. Confira no arquivo antes de usar; não é parecer jurídico.` });
}

function citacoes(d, v, lista) {
  const ul = el("ul", { class: "assistente-citacoes", "aria-label": "Citações" });
  for (const c of lista) {
    ul.append(el("li", { class: c.conferida ? "" : "nao-conferida" },
      el("div", { class: "linha" },
        botao(`Página ${c.pagina}`, { icone: "marcador", classe: "link comentario-pagina", titulo: "Abrir esta página no visualizador",
          desativado: !(c.pagina >= 1 && c.pagina <= (v.paginas ?? 0)), onclick: () => app.irParaPagina(d, v, c.pagina) }),
        c.conferida ? null : el("span", { class: "selo selo-inconclusiva", texto: "Não encontrado no texto" })),
      el("q", { texto: c.trecho })));
  }
  return ul;
}

function resposta(d, v, r) {
  const caixa = el("div", { class: "assistente-resposta" }, avisosDoDocumento(r.alertas_documento));
  if (r.citacoes_nao_conferidas) caixa.append(el("p", { class: "aviso-ia" }, icone("alerta", 14),
    el("span", { texto: `${plural(r.citacoes_nao_conferidas, "citação não foi encontrada", "citações não foram encontradas")} no texto do arquivo. Trate a resposta com cautela.` })));
  caixa.append(el("p", { class: "assistente-texto", texto: r.resposta }));
  if (r.citacoes.length) caixa.append(citacoes(d, v, r.citacoes));
  else if (r.encontrado) caixa.append(el("p", { class: "aviso-ia" }, icone("alerta", 14), el("span", { texto: "A resposta não indica de onde veio no arquivo." })));
  caixa.append(el("div", { class: "linha-botoes" }, botao("Copiar resposta", { icone: "copiar", classe: "fantasma mini", onclick: () => copiar(r.resposta) })),
    rodape(r, origemPaginas(r.paginas)));
  return caixa;
}

function valorLegivel(x) {
  if (x === "all") return "todas";   // páginas
  if (x === true) return "sim";
  if (x === false) return "não";
  return Array.isArray(x) ? x.join(", ") : String(x);
}

function proposta(d, v, r) {
  const caixa = el("div", { class: "assistente-resposta" });
  if (r.recusados.length) {
    caixa.append(el("p", { class: "aviso-ia" }, icone("alerta", 14), el("span", { texto: "O assistente sugeriu algo que ele não pode fazer. Por segurança, nada foi proposto:" })),
      el("ul", { class: "assistente-recusados" }, ...r.recusados.map((x) => el("li", { texto: x.mensagem }))));
  }
  if (r.explicacao) caixa.append(el("p", { class: "assistente-texto", texto: r.explicacao }));
  if (!r.passos.length) {
    if (!r.recusados.length) caixa.append(el("p", { class: "ajuda", texto: "Nenhum passo proposto. Reescreva o pedido ou use as ferramentas diretamente." }));
    caixa.append(rodape(r));
    return caixa;
  }
  caixa.append(el("p", { class: "rotulo", texto: "Passos propostos" }),
    el("ol", { class: "assistente-passos" }, ...r.passos.map((p) => el("li", {}, el("strong", { texto: p.nome }),
      p.parametros.length ? el("span", { class: "sutil", texto: p.parametros.map((x) => `${x.rotulo}: ${valorLegivel(x.valor)}`).join(" · ") } ) : null))));
  let destino = "nova_versao";
  const nome = "ia-destino-" + ++sequencia;
  const seg = el("div", { class: "segmentado", role: "radiogroup", "aria-label": "Onde salvar o resultado" });
  for (const [valor, rotulo] of DESTINOS) {
    const r2 = el("input", { type: "radio", name: nome, value: valor, id: `${nome}-${valor}` });
    r2.checked = valor === destino;
    r2.addEventListener("change", () => { destino = valor; });
    seg.append(el("label", { class: "segmento", for: r2.id }, r2, el("span", { texto: rotulo })));
  }
  caixa.append(seg);
  const status = el("p", { class: "ajuda", "aria-live": "polite" });
  let ciente = null;
  const executar = botao("Executar estes passos", { icone: "check", classe: "primario pequeno", desativado: !!v.assinado, onclick: async () => {
    executar.disabled = true; status.textContent = "Enviando…";
    try {
      let t = await api("POST", `/api/v1/ia/propostas/${r.proposta_id}/executar`,
        { confirmar: true, destino, confirmar_alteracao_assinado: !!(ciente && ciente.checked) });
      t = await acompanharTrabalho(t.id, { aoMudar: (x) => { status.textContent = SITUACAO[x.estado] || x.estado; } });
      if (t.estado !== "concluido") throw new Error((t.erro && t.erro.mensagem) || "Os passos não terminaram.");
      avisar("Passos aplicados.", "ok");
      await app.carregarArquivos();
      app.atualizarTudo();
      app.recarregarDetalhes();
    } catch (e) {
      status.textContent = e.message;
      executar.disabled = ["proposta_usada", "proposta_expirada", "nao_encontrado"].includes(e.codigo);
    }
  } });
  if (v.assinado) {
    ciente = el("input", { type: "checkbox", id: nome + "-assinado" });
    ciente.addEventListener("change", () => { executar.disabled = !ciente.checked; });
    caixa.append(el("label", { class: "caixa-confirmacao", for: ciente.id }, ciente,
      el("span", { texto: "Este arquivo parece ter assinatura digital. Estou ciente de que o resultado não a manterá válida (o original fica preservado). Esta plataforma não garante validade jurídica nem ICP-Brasil." })));
  }
  caixa.append(el("div", { class: "linha-botoes" }, executar), status,
    el("p", { class: "ajuda", texto: "A proposta vale por 30 minutos e uma vez só." }), rodape(r));
  return caixa;
}

function classificacao(d, v, r) {
  const caixa = el("div", { class: "assistente-resposta" }, avisosDoDocumento(r.alertas_documento));
  const dados = el("dl", { class: "lista-dados" });
  const linha = (k, val) => dados.append(el("dt", { texto: k }), el("dd", { texto: val }));
  linha("Tipo", r.tipo);
  linha("Nome sugerido", r.nome);
  linha("Pasta sugerida", r.pasta + (r.pasta_existente ? "" : " (nova)"));
  if (r.motivo) linha("Motivo", r.motivo);
  caixa.append(dados);
  if (r.citacoes.length) caixa.append(citacoes(d, v, r.citacoes));
  if (r.sou_dono) {
    const status = el("p", { class: "ajuda", "aria-live": "polite" });
    const aplicar = (mudanca, rotulo) => {
      const b = botao(rotulo, { classe: "secundario mini", onclick: async () => {
        b.disabled = true;
        try {
          await api("PATCH", "/api/v1/arquivos/" + d.id, mudanca);
          avisar("Arquivo atualizado.", "ok");
          await app.carregarArquivos();
          app.atualizarTudo();
          app.recarregarDetalhes();
        } catch (e) { status.textContent = e.message; reativar(b); }
      } });
      return b;
    };
    caixa.append(el("div", { class: "linha-botoes" },
      r.nome !== d.nome ? aplicar({ nome: r.nome }, "Usar o nome") : null,
      r.pasta !== d.pasta ? aplicar({ pasta: r.pasta }, "Mover para a pasta") : null,
      r.nome !== d.nome && r.pasta !== d.pasta ? aplicar({ nome: r.nome, pasta: r.pasta }, "Usar os dois") : null), status);
  } else caixa.append(el("p", { class: "ajuda", texto: "Só o dono do arquivo pode renomeá-lo ou movê-lo." }));
  caixa.append(rodape(r, origemPaginas(r.paginas)));
  return caixa;
}
