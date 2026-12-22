// Integração opcional com o Nextcloud do escritório: conectar (senha de aplicativo, nunca guardada no
// navegador), navegar pelas pastas, importar PDFs para "Meus arquivos" e desconectar. Fica oculta quando
// o servidor não oferece a integração ou ela está desabilitada.

import { api, app, avisar, botao, confirmarExplicito, el, estado, quando, tamanho, vazio } from "./base.js";
import { icone } from "./icones.js";

let caminho = "/";

app.detectarNextcloud = async () => {
  try {
    const r = await api("GET", "/api/v1/integracoes/nextcloud");
    estado.nextcloud = r && r.habilitado ? r : null;
  } catch {
    estado.nextcloud = null;
  }
  if (!estado.nextcloud && estado.vista === "nextcloud") estado.vista = "arquivos";
  if (estado.secao === "arquivos" && app.atualizarTudo) app.atualizarTudo();
};

function cabecalho(titulo, ...acoes) {
  return el("div", { class: "cabecalho-vista" }, el("div", { class: "cabecalho-vista-titulo" }, icone("nuvem", 20), el("h2", { texto: titulo })),
    el("div", { class: "linha-botoes" }, ...acoes));
}

app.vistaNextcloud = (conteudo) => {
  const nc = estado.nextcloud;
  if (!nc) { conteudo.replaceChildren(vazio("A integração com o Nextcloud não está disponível.", "nuvem")); return; }
  if (!nc.conectado) desenharConexao(conteudo, nc);
  else desenharNavegador(conteudo, nc);
};

function desenharConexao(conteudo, nc) {
  const erro = el("p", { class: "erro", role: "alert" });
  const usuario = el("input", { name: "usuario", autocomplete: "off", required: true, maxlength: "200", value: nc.usuario || "" });
  const senha = el("input", { name: "senha_app", type: "password", autocomplete: "new-password", required: true, maxlength: "500" });
  const enviar = botao("Conectar", { icone: "link", classe: "primario", tipo: "submit" });
  const form = el("form", { class: "formulario estreito", novalidate: true },
    el("p", { class: "ajuda", texto: `Conecte sua conta do Nextcloud${nc.url ? ` (${nc.url})` : ""} para importar PDFs de lá. Use uma senha de aplicativo criada em Configurações › Segurança do Nextcloud, não a sua senha principal.` }),
    el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Usuário do Nextcloud" }), usuario),
    el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Senha de aplicativo" }), senha,
      el("span", { class: "ajuda", texto: "Ela é enviada ao servidor da plataforma e não fica guardada neste navegador." })),
    erro, enviar);
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    erro.textContent = "";
    if (!usuario.value.trim() || !senha.value) { erro.textContent = "Informe o usuário e a senha de aplicativo."; return; }
    enviar.disabled = true;
    try {
      await api("PUT", "/api/v1/integracoes/nextcloud/conexao", { usuario: usuario.value.trim(), senha_app: senha.value });
      senha.value = "";
      avisar("Nextcloud conectado.", "ok");
      await app.detectarNextcloud();
      caminho = "/";
      app.vistaNextcloud(conteudo);
    } catch (e) { erro.textContent = e.message; senha.value = ""; }
    finally { enviar.disabled = false; }
  });
  conteudo.replaceChildren(el("div", { class: "pagina-config" }, el("section", { class: "cartao-config" }, cabecalho("Conectar ao Nextcloud"), form)));
  usuario.focus();
}

function migalhas(aoIr) {
  const nav = el("nav", { class: "migalhas", "aria-label": "Pasta atual no Nextcloud" });
  const partes = caminho.split("/").filter(Boolean);
  const ol = el("ol");
  ol.append(el("li", {}, botao("Início", { classe: "link", onclick: () => aoIr("/"), "aria-current": partes.length ? null : "location" })));
  partes.forEach((p, i) => {
    const alvo = "/" + partes.slice(0, i + 1).join("/");
    const atual = i === partes.length - 1;
    ol.append(el("li", {}, atual ? el("span", { "aria-current": "location", texto: p }) : botao(p, { classe: "link", onclick: () => aoIr(alvo) })));
  });
  nav.append(ol);
  return nav;
}

async function desenharNavegador(conteudo, nc) {
  const ir = (c) => { caminho = c; desenharNavegador(conteudo, nc); };
  const desconectar = botao("Desconectar", { icone: "sair", classe: "fantasma", onclick: async () => {
    const ok = await confirmarExplicito({ titulo: "Desconectar o Nextcloud", mensagem: "A plataforma deixará de acessar sua conta do Nextcloud. Os arquivos já importados continuam em Meus arquivos.",
      caixa: "Quero desconectar minha conta.", acao: "Desconectar" });
    if (!ok) return;
    try { await api("DELETE", "/api/v1/integracoes/nextcloud/conexao"); avisar("Nextcloud desconectado.", "ok"); await app.detectarNextcloud(); app.vistaNextcloud(conteudo); }
    catch (e) { avisar(e.message, "erro"); }
  } });
  const destino = estado.pasta && estado.pasta !== "/" ? estado.pasta : "/";
  const lista = el("div", { class: "lista-nextcloud", "aria-live": "polite" }, el("div", { class: "carregando" }, el("span", { class: "girando" }), el("span", { texto: "Carregando…" })));
  conteudo.replaceChildren(el("div", { class: "vista-nextcloud" },
    cabecalho("Nextcloud", el("span", { class: "sutil", texto: nc.usuario ? `Conectado como ${nc.usuario}` : "Conectado" }),
      botao("Atualizar", { icone: "atualizar", soIcone: true, classe: "fantasma", onclick: () => ir(caminho) }), desconectar),
    migalhas(ir),
    el("p", { class: "ajuda", texto: `Os PDFs importados vão para Meus arquivos, na pasta ${destino}.` }),
    lista));
  let r;
  try { r = await api("POST", "/api/v1/integracoes/nextcloud/itens", { caminho }); }
  catch (e) {
    if (e.status === 401 || e.codigo === "nextcloud_desconectado") { await app.detectarNextcloud(); }
    lista.replaceChildren(el("p", { class: "erro", texto: e.message }));
    return;
  }
  const itens = (r.itens || []).slice().sort((a, b) => (a.tipo === b.tipo ? a.nome.localeCompare(b.nome, "pt-BR") : a.tipo === "pasta" ? -1 : 1));
  if (!itens.length) { lista.replaceChildren(vazio("Pasta vazia.", "pasta")); return; }
  const ul = el("ul", { class: "itens-nextcloud" });
  for (const it of itens) {
    const pdf = it.tipo === "arquivo" && /\.pdf$/i.test(it.nome);
    const meta = [it.tipo === "arquivo" && it.tamanho != null ? tamanho(it.tamanho) : null, it.modificado ? quando(it.modificado) : null].filter(Boolean).join(" · ");
    const li = el("li", { class: "item-nextcloud" + (it.tipo === "pasta" ? " pasta" : "") });
    if (it.tipo === "pasta") {
      li.append(el("button", { type: "button", class: "item-nextcloud-abrir", onclick: () => ir(it.caminho) }, icone("pasta", 18),
        el("span", { class: "item-nextcloud-nome", texto: it.nome }), el("span", { class: "sutil", texto: meta })));
    } else {
      const importar = botao("Importar", { icone: "baixar", classe: "secundario pequeno", desativado: !pdf, "aria-label": `Importar “${it.nome}”`,
        titulo: pdf ? "Copiar para Meus arquivos" : "Só arquivos PDF podem ser importados", onclick: async () => {
          importar.disabled = true;
          try {
            const r = await api("POST", "/api/v1/integracoes/nextcloud/importar", { caminho: it.caminho, pasta: destino });
            avisar(`“${it.nome}” importado para Meus arquivos.`, "ok");
            await app.carregarArquivos();
            app.painelBiblioteca(document.querySelector("#painel")); // contagens de Meus arquivos e das pastas
            const au = r && r.automacao; // pasta monitorada: mesmo aviso do envio comum
            if (au) app.avisarAutomacoes(au.estado === "enfileirada" ? [{ nome: au.nome, trabalho_id: au.trabalho_id, arquivo: it.nome }] : [],
              au.estado === "nao_executada" ? [{ nome: au.nome, motivo: au.motivo, arquivo: it.nome }] : []);
          } catch (e) { avisar(e.message, "erro"); importar.disabled = false; }
        } });
      li.append(el("div", { class: "item-nextcloud-abrir estatico" }, icone(pdf ? "pdf" : "arquivos", 18),
        el("span", { class: "item-nextcloud-nome", texto: it.nome }), el("span", { class: "sutil", texto: meta })), importar);
    }
    ul.append(li);
  }
  lista.replaceChildren(ul);
}
