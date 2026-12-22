// Google Drive e Microsoft (OneDrive e SharePoint): conectar pela página do provedor, navegar por unidades e pastas,
// importar para "Meus arquivos" e enviar cópias (com confirmação). Os tokens ficam no servidor; o navegador só guarda a
// posição da navegação. Cada provedor só aparece quando o administrador o habilitou.

import { api, app, avisar, botao, confirmarExplicito, dialogo, el, estado, quando, tamanho, vazio } from "./base.js";
import { icone } from "./icones.js";

const ROTULO_CURTO = { google: "Google Drive", microsoft: "OneDrive" };
const AJUDA = {
  google: "Navegue pelo Meu Drive, pelos arquivos compartilhados com você e pelos drives compartilhados, e importe PDFs. Arquivos do Documentos, Planilhas e Apresentações Google chegam convertidos em PDF.",
  microsoft: "Navegue pelo OneDrive e pelas bibliotecas dos sites do SharePoint que você segue, e importe PDFs. Arquivos do Word, Excel e PowerPoint chegam convertidos em PDF.",
};
const MOTIVOS = {
  invalida: "Não foi possível concluir a conexão. Comece de novo por aqui, neste mesmo navegador.",
  escopo: "A conexão precisa da permissão de leitura dos arquivos. Conecte de novo e mantenha essa permissão marcada.",
  falha: "O provedor não concluiu a conexão. Tente de novo em instantes.",
};
const navegacao = {}; // id do provedor -> { unidades, unidade, pilha: [{ id, nome }] }

export const rotuloNuvem = (id) => ROTULO_CURTO[id] || id;
app.nuvem = (id) => (estado.nuvens || []).find((p) => p.id === id) || null;
app.vistaExterna = (v = estado.vista) => v === "nextcloud" || String(v).startsWith("nuvem-");

app.detectarNuvens = async () => {
  try {
    const r = await api("GET", "/api/v1/integracoes/nuvens");
    estado.nuvens = (r.provedores || []).filter((p) => p.habilitado);
  } catch {
    estado.nuvens = [];
  }
  if (String(estado.vista).startsWith("nuvem-") && !app.nuvem(estado.vista.slice(6))) estado.vista = "arquivos";
  if (estado.secao === "arquivos" && app.atualizarTudo) app.atualizarTudo();
};

/** Volta da página do provedor: /?nuvem=<id>&conexao=ok|recusada|erro[&motivo=...]. */
app.retornoNuvem = async () => {
  const q = new URLSearchParams(location.search);
  const id = q.get("nuvem");
  if (!id) return;
  history.replaceState(null, "", "/");
  await app.detectarNuvens();
  const p = app.nuvem(id);
  if (!p) return;
  delete navegacao[id];
  app.ir("arquivos", { vista: "nuvem-" + id });
  const conexao = q.get("conexao");
  if (conexao === "ok") avisar(`Conta do ${p.nome} conectada${p.conta ? ` (${p.conta})` : ""}.`, "ok");
  else if (conexao === "recusada") avisar(`A autorização foi recusada na tela do ${p.nome}. Nada foi conectado.`, "info");
  else avisar(MOTIVOS[q.get("motivo")] || MOTIVOS.falha, "erro", { duracao: 10000 });
};

async function conectar(p, b) {
  if (b) b.disabled = true;
  try {
    const r = await api("POST", `/api/v1/integracoes/${p.id}/autorizar`);
    location.assign(r.url); // página de login do provedor; ela volta para /api/v1/integracoes/<id>/retorno
  } catch (e) { avisar(e.message, "erro"); if (b) b.disabled = false; }
}

async function desconectar(p, conteudo) {
  const ok = await confirmarExplicito({ titulo: `Desconectar o ${p.nome}`,
    mensagem: `A plataforma deixará de acessar sua conta${p.conta ? ` ${p.conta}` : ""}${p.id === "google" ? " e pedirá ao Google que revogue a autorização" : ""}. Os arquivos já importados continuam em Meus arquivos.`
      + (p.id === "microsoft" ? " Para remover também a autorização do lado da Microsoft, use a página de aplicativos da sua conta Microsoft." : ""),
    caixa: "Quero desconectar minha conta.", acao: "Desconectar" });
  if (!ok) return;
  try { await api("DELETE", `/api/v1/integracoes/${p.id}/conexao`); avisar(`Conta desconectada do ${p.nome}.`, "ok"); }
  catch (e) { avisar(e.message, "erro"); return; }
  delete navegacao[p.id];
  await app.detectarNuvens();
  app.vistaNuvem(conteudo, p.id);
}

function cabecalho(titulo, ...acoes) {
  return el("div", { class: "cabecalho-vista" }, el("div", { class: "cabecalho-vista-titulo" }, icone("nuvem", 20), el("h2", { texto: titulo })),
    el("div", { class: "linha-botoes" }, ...acoes));
}

app.vistaNuvem = (conteudo, id) => {
  const p = app.nuvem(id);
  if (!p) { conteudo.replaceChildren(vazio("Esta integração não está disponível.", "nuvem")); return; }
  if (!p.conectado || p.reconectar) desenharConexao(conteudo, p);
  else desenharNavegador(conteudo, p);
};

function desenharConexao(conteudo, p) {
  const entrar = botao(p.reconectar ? "Conectar de novo" : `Conectar ao ${ROTULO_CURTO[p.id]}`, { icone: "link", classe: "primario" });
  entrar.addEventListener("click", () => conectar(p, entrar));
  const cartao = el("section", { class: "cartao-config" }, cabecalho(p.reconectar ? `Reconectar o ${p.nome}` : `Conectar ao ${p.nome}`),
    el("div", { class: "formulario estreito" },
      p.reconectar ? el("div", { class: "alerta alerta-aviso", role: "alert" },
        el("p", { texto: `A autorização da conta${p.conta ? ` ${p.conta}` : ""} expirou ou foi revogada no ${p.nome}. Conecte de novo para continuar.` })) : null,
      el("p", { class: "ajuda", texto: AJUDA[p.id] }),
      el("p", { class: "ajuda", texto: "Você vai para a página de login do provedor e volta para cá. A autorização fica guardada cifrada no servidor da plataforma, não neste navegador, e pode ser desfeita a qualquer momento." }),
      el("div", { class: "linha-botoes" }, entrar,
        p.reconectar ? botao("Desconectar", { icone: "sair", classe: "fantasma", onclick: () => desconectar(p, conteudo) }) : null)));
  conteudo.replaceChildren(el("div", { class: "pagina-config" }, cartao));
}

function estadoNav(id) {
  if (!navegacao[id]) navegacao[id] = { unidades: null, unidade: null, pilha: [] };
  return navegacao[id];
}

async function carregarUnidades(p, nav) {
  if (!nav.unidades) nav.unidades = (await api("POST", `/api/v1/integracoes/${p.id}/unidades`)).unidades || [];
  return nav.unidades;
}

function nomeUnidade(nav) {
  const u = (nav.unidades || []).find((x) => x.id === nav.unidade);
  return u ? u.nome : "";
}

function seletorUnidade(nav, unidades, aoMudar) {
  const sel = el("select", { class: "seletor-unidade", "aria-label": "Unidade" });
  unidades.forEach((u, i) => sel.append(el("option", { value: String(i), texto: u.nome, selected: u.id === nav.unidade })));
  sel.addEventListener("change", () => { nav.unidade = unidades[Number(sel.value)].id; nav.pilha = []; aoMudar(); });
  return sel;
}

function migalhas(nav, aoMudar) {
  const ol = el("ol");
  const raiz = nomeUnidade(nav) || "Início";
  ol.append(el("li", {}, nav.pilha.length ? botao(raiz, { classe: "link", onclick: () => { nav.pilha = []; aoMudar(); } }) : el("span", { "aria-current": "location", texto: raiz })));
  nav.pilha.forEach((pasta, i) => {
    const atual = i === nav.pilha.length - 1;
    ol.append(el("li", {}, atual ? el("span", { "aria-current": "location", texto: pasta.nome })
      : botao(pasta.nome, { classe: "link", onclick: () => { nav.pilha = nav.pilha.slice(0, i + 1); aoMudar(); } })));
  });
  return el("nav", { class: "migalhas", "aria-label": "Pasta atual" }, ol);
}

const pastaAtual = (nav) => (nav.pilha.length ? nav.pilha[nav.pilha.length - 1].id : null);

async function tratarErro(e, p, lista, conteudo) {
  if (e.codigo === "nuvem_reconectar" || e.codigo === "nuvem_desconectada") {
    await app.detectarNuvens();
    if (conteudo) { app.vistaNuvem(conteudo, p.id); return; }
  }
  lista.replaceChildren(el("p", { class: "erro", role: "alert", texto: e.message }));
}

async function desenharNavegador(conteudo, p) {
  const nav = estadoNav(p.id);
  const redesenhar = () => desenharNavegador(conteudo, p);
  const destino = estado.pasta && estado.pasta !== "/" ? estado.pasta : "/";
  const lista = el("div", { class: "lista-nextcloud", "aria-live": "polite" }, el("div", { class: "carregando" }, el("span", { class: "girando" }), el("span", { texto: "Carregando…" })));
  const topo = el("div", { class: "linha-unidade" });
  conteudo.replaceChildren(el("div", { class: "vista-nextcloud" },
    cabecalho(p.nome, el("span", { class: "sutil", texto: p.conta ? `Conectado como ${p.conta}` : "Conectado" }),
      botao("Atualizar", { icone: "atualizar", soIcone: true, classe: "fantasma", onclick: () => { nav.unidades = null; redesenhar(); } }),
      botao("Desconectar", { icone: "sair", classe: "fantasma", onclick: () => desconectar(p, conteudo) })),
    topo, el("p", { class: "ajuda", texto: `Os arquivos importados vão para Meus arquivos, na pasta ${destino}.` }), lista));
  let unidades, r;
  try {
    unidades = await carregarUnidades(p, nav);
    topo.append(el("label", { class: "campo-linha" }, el("span", { class: "rotulo", texto: "Unidade" }), seletorUnidade(nav, unidades, redesenhar)),
      migalhas(nav, redesenhar));
    r = await api("POST", `/api/v1/integracoes/${p.id}/itens`, { unidade: nav.unidade, pasta: pastaAtual(nav) });
  } catch (e) { await tratarErro(e, p, lista, conteudo); return; }
  const itens = r.itens || [];
  if (!itens.length) { lista.replaceChildren(vazio("Pasta vazia.", "pasta")); return; }
  const ul = el("ul", { class: "itens-nextcloud" });
  for (const it of itens) {
    const meta = [it.tipo === "arquivo" && it.tamanho != null ? tamanho(it.tamanho) : null, it.modificado ? quando(it.modificado) : null].filter(Boolean).join(" · ");
    const li = el("li", { class: "item-nextcloud" + (it.tipo === "pasta" ? " pasta" : "") });
    if (it.tipo === "pasta") {
      li.append(el("button", { type: "button", class: "item-nextcloud-abrir", onclick: () => { nav.pilha.push({ id: it.id, nome: it.nome }); redesenhar(); } },
        icone("pasta", 18), el("span", { class: "item-nextcloud-nome", texto: it.nome }), el("span", { class: "sutil", texto: meta })));
    } else {
      const rotulo = it.converter ? "Importar como PDF" : "Importar";
      const importar = botao(rotulo, { icone: "baixar", classe: "secundario pequeno", desativado: !it.importavel, "aria-label": `${rotulo}: “${it.nome}”`,
        titulo: it.importavel ? (it.converter ? "O provedor converte o arquivo em PDF e a cópia vai para Meus arquivos" : "Copiar para Meus arquivos")
          : "Só PDFs e documentos que o provedor converte em PDF podem ser importados",
        onclick: async () => {
          importar.disabled = true;
          try {
            const d = await api("POST", `/api/v1/integracoes/${p.id}/importar`, { unidade: nav.unidade, arquivo: it.id, pasta: destino });
            avisar(`“${d.nome}” importado para Meus arquivos.`, "ok");
            await app.carregarArquivos();
            app.painelBiblioteca(document.querySelector("#painel")); // contagens de Meus arquivos e das pastas
            const au = d && d.automacao; // pasta monitorada: mesmo aviso do envio comum
            if (au) app.avisarAutomacoes(au.estado === "enfileirada" ? [{ nome: au.nome, trabalho_id: au.trabalho_id, arquivo: d.nome }] : [],
              au.estado === "nao_executada" ? [{ nome: au.nome, motivo: au.motivo, arquivo: d.nome }] : []);
          } catch (e) {
            if (e.codigo === "nuvem_reconectar") { await tratarErro(e, p, lista, conteudo); return; }
            avisar(e.message, "erro", { duracao: 10000 });
          } finally { importar.disabled = !it.importavel; }
        } });
      li.append(el("div", { class: "item-nextcloud-abrir estatico" }, icone(it.importavel && !it.converter ? "pdf" : "arquivos", 18),
        el("span", { class: "item-nextcloud-nome", texto: it.nome }), el("span", { class: "sutil", texto: meta })), importar);
    }
    ul.append(li);
  }
  lista.replaceChildren(ul);
}

// ------------------------------------------------------------------ enviar uma cópia
/** Botões "Enviar ao …" da gaveta de detalhes, para cada provedor conectado com envio liberado. */
app.botoesEnvioNuvem = (d) => (estado.nuvens || []).filter((p) => p.conectado && !p.reconectar && p.exportar)
  .map((p) => botao(`Enviar ao ${ROTULO_CURTO[p.id]}`, { icone: "nuvem", classe: "secundario pequeno", onclick: () => exportar(d, p) }));

async function exportar(d, p) {
  const nav = { unidades: null, unidade: null, pilha: [] };
  const escolha = await dialogo(`Enviar ao ${p.nome}`, (corpo, fechar) => {
    const lista = el("div", { class: "lista-pastas-destino", "aria-live": "polite" });
    const topo = el("div", { class: "linha-unidade" });
    const local = el("p", { class: "ajuda" });
    const cx = el("input", { type: "checkbox", id: "conf-nuvem-" + d.id });
    const enviar = botao("Enviar", { classe: "primario", desativado: true, tipo: "submit" });
    const podeEnviar = () => !(p.id === "google" && nav.unidade === "compartilhados" && !nav.pilha.length);
    const atualizarBotao = () => { enviar.disabled = !cx.checked || !podeEnviar(); };
    cx.addEventListener("change", atualizarBotao);
    const desenhar = async () => {
      topo.replaceChildren();
      lista.replaceChildren(el("div", { class: "carregando" }, el("span", { class: "girando" }), el("span", { texto: "Carregando…" })));
      try {
        const unidades = await carregarUnidades(p, nav);
        topo.append(el("label", { class: "campo-linha" }, el("span", { class: "rotulo", texto: "Unidade" }), seletorUnidade(nav, unidades, desenhar)),
          migalhas(nav, desenhar));
        local.textContent = podeEnviar() ? `Destino: ${[nomeUnidade(nav), ...nav.pilha.map((x) => x.nome)].join(" › ")}`
          : "Escolha uma pasta dentro de “Compartilhados comigo”.";
        atualizarBotao();
        const r = await api("POST", `/api/v1/integracoes/${p.id}/itens`, { unidade: nav.unidade, pasta: pastaAtual(nav) });
        const pastas = (r.itens || []).filter((i) => i.tipo === "pasta");
        if (!pastas.length) { lista.replaceChildren(el("p", { class: "sutil", texto: "Nenhuma subpasta aqui." })); return; }
        lista.replaceChildren(el("ul", { class: "itens-nextcloud" }, ...pastas.map((it) => el("li", { class: "item-nextcloud pasta" },
          el("button", { type: "button", class: "item-nextcloud-abrir", onclick: () => { nav.pilha.push({ id: it.id, nome: it.nome }); desenhar(); } },
            icone("pasta", 18), el("span", { class: "item-nextcloud-nome", texto: it.nome }))))));
      } catch (e) { lista.replaceChildren(el("p", { class: "erro", role: "alert", texto: e.message })); }
    };
    const form = el("form", { class: "formulario" },
      el("p", { class: "texto-dialogo", texto: `Uma cópia da versão atual de “${d.nome}” será gravada na sua conta${p.conta ? ` ${p.conta}` : ""}, como um arquivo novo (nada é sobrescrito).` }),
      el("div", { class: "alerta alerta-aviso" }, el("p", { texto: `A cópia sai do controle de acesso da plataforma e vai para o ${p.nome}: compartilhamentos, revogações e auditoria daqui não valem para ela.` })),
      topo, lista, local,
      el("label", { class: "caixa-confirmacao", for: cx.id }, cx, el("span", { texto: "Confirmo o envio desta cópia para fora da plataforma." })),
      el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }), enviar));
    form.addEventListener("submit", (ev) => { ev.preventDefault(); if (cx.checked && podeEnviar()) fechar({ unidade: nav.unidade, pasta: pastaAtual(nav) }); });
    corpo.append(form);
    desenhar();
  }, { largo: true });
  if (!escolha) return;
  try {
    const r = await api("POST", `/api/v1/arquivos/${d.id}/nuvem/${p.id}`, { ...escolha, confirmar: true });
    avisar(`Cópia enviada ao ${p.nome}${r.nome ? ` como “${r.nome}”` : ""}.`, "ok");
  } catch (e) {
    if (e.codigo === "nuvem_reconectar") await app.detectarNuvens();
    avisar(e.message, "erro", { duracao: 10000 });
  }
}
