// Seções de página inteira: Atividade (trabalhos e histórico), Conta (perfil, senha, chaves de API,
// aparência, sobre) e Administração (usuários, equipes, auditoria, configurações).

import { api, app, avisar, baixarComo, baixarResultado, botao, resultadoDisponivel, confirmarExplicito, copiar, el, esqueleto, abrirMenu, estado, nomeOperacao, pedeAtencao, plural, quando, resumoLote, resumoTrabalho as resumoResultado, ROTULO_VERIF, SITUACAO, tamanho, vazio } from "./base.js";
import { icone } from "./icones.js";
import { instrucoesApi } from "./ajuda_api.js";
import { paginaIcp } from "./icp.js";
import { cartaoConsultas } from "./verificacao.js";

const subpagina = { atividade: "trabalhos", conta: "perfil", admin: "usuarios" };
/** A página aberta em cada seção; com `novas`, abre as que estavam abertas antes de recarregar. */
app.subpaginas = (novas) => Object.assign(subpagina, novas);
let temporizador = null;

function navegacao(painel, titulo, itens, secao, aoEscolher, rodape) {
  painel.replaceChildren();
  if (!itens.some(([id]) => id === subpagina[secao])) subpagina[secao] = itens[0][0]; // esta conta não tem, ou não tem mais, essa página
  const nav = el("nav", { class: "lista-nav", "aria-label": titulo });
  for (const [id, rotulo, ic] of itens) {
    const ativo = subpagina[secao] === id;
    nav.append(el("button", { type: "button", class: "nav-item" + (ativo ? " ativo" : ""), "aria-current": ativo ? "page" : null,
      onclick: () => { subpagina[secao] = id; aoEscolher(); } }, icone(ic, 16), el("span", { class: "nav-rotulo", texto: rotulo })));
  }
  painel.append(el("div", { class: "painel-cabecalho" }, el("h2", { class: "painel-titulo", texto: titulo })), el("div", { class: "painel-rolagem" }, nav));
  if (rodape) painel.append(el("div", { class: "painel-rodape" }, rodape));
}

function barraTitulo(barra, titulo, ...acoes) {
  barra.replaceChildren(el("h1", { class: "titulo-barra", texto: titulo }), el("div", { class: "barra-meio" }), el("div", { class: "barra-fim" }, ...acoes));
}

function pagina(conteudo, ...partes) {
  conteudo.dataset.vista = "pagina";
  conteudo.replaceChildren(el("div", { class: "pagina-config" }, ...partes));
}

const cartao = (titulo, ...filhos) => el("section", { class: "cartao-config" }, titulo ? el("h2", { texto: titulo }) : null, ...filhos);

function tabela(colunas, linhas, { legenda, numericas = [] } = {}) {
  const t = el("table", { class: "tabela empilhavel", role: "table" }); // papéis explícitos: no celular as linhas viram blocos (estilo.css)
  if (legenda) t.append(el("caption", { class: "sr-only", texto: legenda }));
  t.append(el("thead", { role: "rowgroup" }, el("tr", { role: "row" }, ...colunas.map((c, i) => el("th", { scope: "col", role: "columnheader", texto: c, class: numericas.includes(i) ? "numero" : null })))));
  const tb = el("tbody", { role: "rowgroup" });
  for (const l of linhas) {
    l.setAttribute("role", "row");
    [...l.children].forEach((c, i) => { c.setAttribute("role", "cell"); c.dataset.rotulo = colunas[i] || ""; });
    tb.append(l);
  }
  t.append(tb);
  return el("div", { class: "tabela-rolagem" }, t);
}

const td = (texto, extra = {}) => el("td", { texto: texto == null ? "" : String(texto), ...extra });


// ================================================================== ATIVIDADE
app.secaoAtividade = (painel, barra, conteudo) => {
  const redesenhar = () => app.secaoAtividade(painel, barra, conteudo);
  navegacao(painel, "Atividade", [["trabalhos", "Trabalhos", "lista"], ["assinaturas", "Assinaturas", "assinatura"], ["historico", "Meu histórico", "atividade"]],
    "atividade", redesenhar);
  clearTimeout(temporizador);
  if (subpagina.atividade === "trabalhos") paginaTrabalhos(barra, conteudo);
  else if (subpagina.atividade === "assinaturas") {
    barraTitulo(barra, "Pedidos de assinatura", botao("Atualizar", { icone: "atualizar", classe: "secundario", onclick: redesenhar }));
    app.paginaAssinaturas(conteudo, { pagina, cartao, vazio });
  } else paginaHistorico(barra, conteudo);
};

async function paginaTrabalhos(barra, conteudo) {
  const carregar = () => paginaTrabalhos(barra, conteudo);
  barraTitulo(barra, "Trabalhos", botao("Atualizar", { icone: "atualizar", classe: "secundario", onclick: carregar }));
  let r;
  try { r = await api("GET", "/api/v1/trabalhos"); }
  catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  await app.garantirArquivos(app.documentosGerados(...r.trabalhos)).catch(() => {}); // sem eles, só falta o botão "Abrir resultado"
  if (estado.secao !== "atividade") return;
  const linhaTrabalho = (t, filha = false) => {
    const ativo = ["pendente", "executando"].includes(t.estado);
    const saida = t.resultado && t.resultado.saidas && t.resultado.saidas[0];
    return el("tr", { class: filha ? "linha-filha" : null }, td(quando(t.criado_em)), td(t.nome),
      el("td", {}, el("span", { class: "selo selo-trabalho-" + t.estado, texto: SITUACAO[t.estado] || t.estado })),
      td((t.entradas || []).length ? plural(t.entradas.length, "arquivo", "arquivos") : "—"), el("td", { class: pedeAtencao(t) ? "erro" : null, texto: resumoResultado(t) }),
      el("td", { class: "acoes-celula" },
        ativo ? botao("Cancelar", { classe: "fantasma pequeno", onclick: async () => {
          try { await api("POST", `/api/v1/trabalhos/${t.id}/cancelar`); carregar(); } catch (e) { avisar(e.message, "erro"); }
        } }) : null,
        saida && app.arquivo(saida.documento_id) ? botao("Abrir resultado", { classe: "fantasma pequeno", onclick: () => {
          estado.ativo = saida.documento_id; app.ir("ferramentas", { vista: "visualizador" });
        } }) : null,
        resultadoDisponivel(t) && t.resultado.comparacao && app.abrirRelatorio ? botao("Ver relatório", { classe: "fantasma pequeno", onclick: () => app.abrirRelatorio(t) }) : null,
        app.temAssinaturas(t) ? botao("Ver conferência", { classe: "fantasma pequeno", onclick: () => app.abrirAssinaturas(t) }) : null,
        resultadoDisponivel(t) && t.resultado.ocr && t.resultado.relatorio && app.abrirRevisaoOcr
          ? botao("Revisar palavras", { classe: "fantasma pequeno", onclick: () => app.abrirRevisaoOcr(t) }) : null,
        resultadoDisponivel(t) && t.resultado.edicao_texto && t.resultado.relatorio && app.abrirEditorTexto
          ? botao("Editar parágrafos", { classe: "fantasma pequeno", onclick: () => app.abrirEditorTexto(t) }) : null,
        resultadoDisponivel(t) && t.resultado.inspecao && t.resultado.relatorio && app.abrirRelatorioInspecao
          ? botao("Ver relatório", { classe: "fantasma pequeno", onclick: () => app.abrirRelatorioInspecao(t) }) : null,
        resultadoDisponivel(t) && t.resultado.verificacao_ia && t.resultado.relatorio && app.abrirRelatorioVerificacao
          ? botao("Ver relatório", { classe: "fantasma pequeno", onclick: () => app.abrirRelatorioVerificacao(t) }) : null,
        resultadoDisponivel(t) && t.resultado.arquivo ? botaoBaixarResultado(t) : null));
  };
  // Trabalhos do mesmo lote ficam juntos: uma linha de resumo que abre/fecha as linhas de cada arquivo.
  const linhas = [];
  const lotes = new Map();
  for (const t of r.trabalhos) if (t.lote_id) { if (!lotes.has(t.lote_id)) lotes.set(t.lote_id, []); lotes.get(t.lote_id).push(t); }
  const vistos = new Set();
  for (const t of r.trabalhos) {
    if (!t.lote_id || lotes.get(t.lote_id).length < 2) { linhas.push(linhaTrabalho(t)); continue; }
    if (vistos.has(t.lote_id)) continue;
    vistos.add(t.lote_id);
    const grupo = lotes.get(t.lote_id);
    const filhas = grupo.map((x) => { const tr = linhaTrabalho(x, true); tr.hidden = !lotesAbertos.has(t.lote_id); return tr; });
    linhas.push(linhaLote(t.lote_id, grupo, filhas), ...filhas);
  }
  pagina(conteudo, cartao(null, el("p", { class: "ajuda", texto: "Os 100 trabalhos mais recentes que você solicitou (pela interface, pela API ou pelo MCP)." }),
    linhas.length ? tabela(["Quando", "Operação", "Situação", "Entradas", "Resultado", ""], linhas, { legenda: "Trabalhos" }) : vazio("Nenhum trabalho ainda.", "lista")));
  if (r.trabalhos.some((t) => ["pendente", "executando"].includes(t.estado)))
    temporizador = setTimeout(() => { if (estado.secao === "atividade" && subpagina.atividade === "trabalhos") carregar(); }, 3000);
}

const lotesAbertos = new Set();
function linhaLote(id, grupo, filhas) {
  const r = resumoLote({ trabalhos: grupo }), atencao = grupo.filter(pedeAtencao).length;
  const situacao = r.fim ? (r.falhas || r.cancelados ? "falhou" : "concluido") : "executando";
  const rotuloSit = r.fim ? (r.falhas || r.cancelados ? "Com falhas" : "Concluído") : "Processando";
  const aberto = lotesAbertos.has(id);
  const alternar = botao(aberto ? "Ocultar arquivos" : `Mostrar ${grupo.length} arquivos`, { icone: aberto ? "cima" : "baixo", classe: "fantasma pequeno",
    "aria-expanded": aberto ? "true" : "false", onclick: () => {
      const abrir = !lotesAbertos.has(id);
      if (abrir) lotesAbertos.add(id); else lotesAbertos.delete(id);
      for (const f of filhas) f.hidden = !abrir;
      alternar.setAttribute("aria-expanded", abrir ? "true" : "false");
      alternar.querySelector("span").textContent = abrir ? "Ocultar arquivos" : `Mostrar ${grupo.length} arquivos`;
      alternar.querySelector("svg").replaceWith(icone(abrir ? "cima" : "baixo", 16));
    } });
  const datas = grupo.map((t) => t.criado_em).filter(Boolean).sort();
  return el("tr", { class: "linha-lote" }, td(quando(datas[0])),
    el("td", {}, el("span", { class: "rotulo-lote" }, icone("lote", 14), el("span", { texto: `Lote · ${grupo[0].nome}` }))),
    el("td", {}, el("span", { class: "selo selo-trabalho-" + situacao, texto: rotuloSit })),
    td(plural(grupo.length, "arquivo", "arquivos")),
    el("td", { class: atencao ? "erro" : null, texto: [`${r.concluidos} de ${r.total} concluídos`, atencao ? `${atencao} com problema` : null, r.falhas ? plural(r.falhas, "falhou", "falharam") : null, r.cancelados ? plural(r.cancelados, "cancelado", "cancelados") : null].filter(Boolean).join(" · ") }),
    el("td", { class: "acoes-celula" }, alternar));
}

function botaoBaixarResultado(t) {
  const nome = t.resultado.arquivo.nome || "arquivo";
  const b = botao("Baixar", { icone: "baixar", classe: "secundario pequeno", title: `Baixar ${nome}`, "aria-label": `Baixar ${nome}`, onclick: async () => {
    b.disabled = true;
    try { await baixarResultado(t); } catch (e) { avisar(e.message, "erro"); } finally { b.disabled = false; }
  } });
  return b;
}

const ROTULO_ACAO = {
  "sessao.entrar": "Entrada no sistema", "sessao.sair": "Saída do sistema", "documento.enviar": "Envio de arquivo",
  "documento.ler": "Consulta de arquivo", "documento.excluir": "Exclusão de arquivo", "documento.nova_versao": "Nova versão enviada",
  "documento.listar": "Listagem de arquivos", "versao.baixar": "Download", "versao.baixar_zip": "Download dentro de um ZIP", "versao.imprimir": "Impressão",
  "versao.buscar": "Procura no texto", "versao.copiar_texto": "Cópia de texto", "versao.ler_texto": "Texto aberto para selecionar",
    "versao.protecao": "Consulta da proteção", "versao.miniatura": "Miniatura",
  "versao.verificacoes": "Consulta de verificações",
  "trabalho.criar": "Operação solicitada", "trabalho.cancelar": "Operação cancelada", "trabalho.concluir": "Operação concluída",
  "compartilhamento.criar": "Compartilhamento criado", "compartilhamento.revogar": "Compartilhamento revogado", "compartilhamento.listar": "Consulta de compartilhamentos",
  "link.baixar": "Download por link externo", "chave_api.criar": "Chave de API criada", "chave_api.revogar": "Chave de API revogada", "chave_api.metricas": "Chave de métricas usada fora do permitido",
  "usuario.criar": "Usuário criado", "usuario.criar_admin_inicial": "Administrador inicial criado", "usuario.alterar": "Usuário alterado", "usuario.redefinir_senha": "Senha redefinida pela administração",
  "equipe.criar": "Equipe criada", "equipe.adicionar_membro": "Membro adicionado à equipe", "equipe.remover_membro": "Membro removido da equipe",
  "conta.trocar_senha": "Troca de senha", "conta.gerir": "Gestão da conta", "auditoria.exportar": "Exportação da auditoria",
  "armazenamento.copiar": "Cópia dos objetos cifrados entre armazenamentos",
  "armazenamento.mover_organizacao": "Arquivos de organização levados a outro destino", "backup.criar": "Cópia de segurança criada",
  "backup.restaurar": "Cópia de segurança restaurada", "chaves.rotacionar": "Rotação da chave mestra",
  "verificacao.tarjas": "Verificação de tarjas", "verificacao.registrar": "Verificação de tarjas", "nextcloud.conectar": "Nextcloud conectado",
  "nextcloud.desconectar": "Nextcloud desconectado", "nextcloud.importar": "Importação do Nextcloud", "nextcloud.exportar": "Envio ao Nextcloud",
  "google.conectar": "Google Drive conectado", "google.desconectar": "Google Drive desconectado", "google.importar": "Importação do Google Drive",
  "google.exportar": "Envio ao Google Drive", "microsoft.conectar": "OneDrive e SharePoint conectados",
  "microsoft.desconectar": "OneDrive e SharePoint desconectados", "microsoft.importar": "Importação do OneDrive ou SharePoint",
  "microsoft.exportar": "Envio ao OneDrive ou SharePoint",
  "nextcloud.listar": "Consulta ao Nextcloud", "google.listar": "Consulta ao Google Drive", "microsoft.listar": "Consulta ao OneDrive ou SharePoint",
  "certificado.cadastrar": "Certificado cadastrado", "certificado.criar": "Certificado cadastrado", "certificado.remover": "Certificado removido",
  "token.cadastrar": "Certificado do token cadastrado", "token.remover": "Certificado do token tirado do cadastro",
  "token.autorizar": "Autorização para assinar com o token", "token.revogar": "Autorização do token revogada",
  "token.usar": "Assinatura com o token pedida", "token.liberar_tentativa": "Tentativa de PIN do token liberada",
  "certificado.excluir": "Certificado removido", "documento.renomear": "Arquivo renomeado", "documento.mover": "Arquivo movido",
  "comentario.criar": "Comentário escrito", "comentario.resolver": "Comentário resolvido ou reaberto", "comentario.excluir": "Comentário excluído",
  "comentario.listar": "Consulta de comentários", "uso.consultar": "Consulta do painel de uso", "documento.converter_imagens": "Imagens convertidas em PDF", "documento.converter_pagina": "Página da web convertida em PDF",
  "documento.converter": "Documento convertido em PDF", "documento.converter_office": "Documento do Office convertido em PDF", "risco.aceitar": "Risco aceito",
  "ia.campos": "Campos de formulário propostos pela IA",
  "documento.alterar": "Arquivo renomeado ou movido", "documento.duplicar": "Cópia de arquivo criada", "trabalho.baixar": "Download de arquivo exportado",
  "trabalho.relatorio": "Consulta de relatório de operação", "compartilhamento.alterar": "Papel de compartilhamento alterado",
  "icp.propor_raizes": "Pacote de raízes ICP-Brasil conferido", "icp.aceitar_raizes": "Raízes de confiança aceitas", "icp.recusar_raizes": "Pacote de raízes recusado",
  "icp.situacao_raiz": "Confiança de uma raiz alterada", "icp.importar_lcr": "Lista de revogados importada", "icp.remover_lcr": "Lista de revogados removida",
  "icp.configurar": "Busca ICP-Brasil pela internet alterada", "consultas.configurar": "Consulta a jurisprudência e leis na internet alterada",
  "pedido_assinatura.criar": "Pedido de assinatura enviado", "politica.alterar": "Políticas alteradas",
  "politica.entrada": "Entrada recusada por política", "politica.verificar_entrada": "Verificação de entrada (política)",
  "envio_celular.criar": "Envio pelo celular aberto", "envio_celular.receber": "Arquivo recebido do celular",
  "envio_celular.assinatura": "Assinatura recebida do celular",
  "envio_celular.encerrar": "Envio pelo celular encerrado", "pedido_assinatura.assinar": "Assinatura de pedido",
  "pedido_assinatura.recusar": "Pedido de assinatura recusado", "pedido_assinatura.cancelar": "Pedido de assinatura cancelado",
  "sessao.entrar_sso": "Tentativa de login único", "usuario.ligar_identidade": "Login único ligado à conta",
  "usuario.desligar_identidade": "Login único desfeito pela administração",
  "scim.token_criar": "Token SCIM gerado", "scim.token_revogar": "Token SCIM revogado",
  "organizacao.criar": "Organização criada", "organizacao.alterar": "Organização alterada (nome ou cota)",
  "organizacao.novo_admin": "Administração da organização recuperada",
  "scim.usuario_criar": "Conta criada pelo provedor (SCIM)", "scim.usuario_alterar": "Conta alterada pelo provedor (SCIM)",
  "scim.usuario_excluir": "Conta excluída pelo provedor (SCIM)", "scim.equipe_criar": "Equipe criada pelo provedor (SCIM)",
  "auditoria.podar": "Registros antigos retirados depois de exportados", "auditoria.ler": "Consulta da auditoria",
  "email.testar": "Teste do envio de e-mails", "pasta.criar": "Pasta criada", "pasta.excluir": "Pasta excluída", "pasta.renomear": "Pasta renomeada",
  "automacao.criar": "Automação criada", "automacao.alterar": "Automação alterada", "automacao.remover": "Automação excluída",
  "automacao.disparar": "Automação disparada por envio na pasta", "automacao.executar": "Automação executada", "automacao.ler": "Consulta de automação", "automacao.listar": "Consulta de automações",
  "certificado.importar": "Certificado cadastrado", "certificado.usar": "Uso de certificado", "certificado.listar": "Consulta de certificados",
  "ia.propor": "Ação proposta pela IA", "ia.executar": "Proposta da IA autorizada", "ia.perguntar": "Pergunta à IA sobre um arquivo", "ia.classificar": "Classificação pela IA",
  "manutencao.limpar_resultados": "Resultados vencidos apagados", "mcp.listar_arquivos": "Listagem de arquivos (MCP)", "metricas.ler": "Consulta de métricas",
  "token.confirmar": "Certificado do token confirmado", "trabalho.arquivo": "Download de resultado", "trabalho.falhou": "Operação com falha",
  "trabalho.ler": "Consulta de operação", "trabalho.listar": "Listagem de operações", "lote.ler": "Consulta de lote", "mcp.consultar_trabalho": "Consulta de operação (MCP)", "trabalho.executar": "Operação executada", "trabalho.publicar": "Resultado gravado",
  "usuario.criar_admin": "Administrador criado", "versao.ler": "Consulta de versão", "versao.baixar_anexo": "Download de anexo do PDF",
  "versao.campos": "Consulta de campos do formulário", "versao.campos_sugeridos": "Detecção de campos", "envio_celular.ler": "Consulta de envio pelo celular",
  "pedido_assinatura.ler": "Consulta de pedido de assinatura", "pedido_assinatura.listar": "Consulta de pedidos de assinatura",
  "scim.equipe_alterar": "Equipe alterada pelo provedor (SCIM)", "scim.equipe_excluir": "Equipe removida pelo provedor (SCIM)",
};
const ROTULO_AUTOR = { usuario: "Usuário", anonimo: "Sem login", sistema: "Sistema", scim: "Provedor (SCIM)" };
const ROTULO_OBJETO = {
  documento: "Arquivo", versao: "Versão", trabalho: "Trabalho", usuario: "Usuário", equipe: "Equipe", organizacao: "Organização",
  compartilhamento: "Compartilhamento", chave_api: "Chave de API", certificado: "Certificado", token_certificado: "Certificado do token", token_scim: "Token SCIM",
  automacao: "Automação", pasta: "Pasta", envio_celular: "Envio pelo celular", pedido_assinatura: "Pedido de assinatura", ia_proposta: "Proposta da IA",
  comentario: "Comentário", politica: "Política", auditoria: "Auditoria", icp_proposta: "Pacote de raízes", icp_raiz: "Raiz ICP-Brasil", icp_lcr: "Lista de revogados",
};
const CANAL = { web: "Interface web", api: "API", mcp: "MCP", sistema: "Sistema", celular: "Celular", link: "Link externo", scim: "SCIM", cli: "Servidor (comando)" };
const ROTULO_RESULTADO = { sucesso: "Sucesso", negado: "Negado", falha: "Falha" };
// O motivo de uma recusa, quando o registro o traz e ele ajuda a pessoa a resolver.
const MOTIVO_RECUSA = {
  "automacao.disparar:pdf_assinado": "O PDF tem assinatura digital, e a alteração a invalidaria. Execute a automação à mão neste arquivo, confirmando, ou ligue nela a opção de processar PDFs assinados.",
  "automacao.disparar:sem_permissao": "A chave de API que enviou o arquivo não tem permissão para executar operações.",
  "automacao.disparar:fila_cheia": "Você tinha trabalhos demais em andamento quando o arquivo chegou. Execute a automação à mão neste arquivo.",
  "automacao.disparar:entradas_grandes": "O arquivo é grande demais para esta automação.",
};
// As integrações são registradas como "integracao.<provedor>.<ação>".
const rotuloAcao = (a) => ROTULO_ACAO[a] || ROTULO_ACAO[a.replace(/^integracao\./, "")] || (a.startsWith("operacao.") ? "Operação: " + nomeOperacao(a.slice(9)) : a);

const nomeAutor = (a, nomes) => (a.ator_tipo === "usuario" && a.ator_id && (nomes.get(a.ator_id) || a.ator_id.slice(0, 8))) || ROTULO_AUTOR[a.ator_tipo] || a.ator_tipo;
const nomeObjeto = (a) => (a.objeto_tipo ? ROTULO_OBJETO[a.objeto_tipo] || a.objeto_tipo : "");

const motivoRecusa = (a) => (a.resultado !== "sucesso" && a.detalhe && MOTIVO_RECUSA[`${a.acao}:${a.detalhe.motivo}`]) || "";

function linhaAuditoria(a, nomes) {
  const objeto = el("td", { texto: nomeObjeto(a) });
  const pessoa = a.objeto_tipo === "usuario" && nomes && nomes.get(a.objeto_id);
  if (pessoa) objeto.append(` ${pessoa}`);
  else if (a.objeto_tipo && a.objeto_id) objeto.append(" ", el("span", { class: "mono sutil", texto: String(a.objeto_id).slice(0, 8), title: String(a.objeto_id) }));
  return el("tr", {}, td(quando(a.em)), el("td", { title: a.acao, texto: rotuloAcao(a.acao) }),
    nomes ? td(nomeAutor(a, nomes)) : null, td(CANAL[a.canal] || a.canal), objeto,
    el("td", {}, el("span", { class: "selo selo-resultado-" + a.resultado, texto: a.acao === "automacao.disparar" && a.resultado === "negado" ? "Não executada" : ROTULO_RESULTADO[a.resultado] || a.resultado }),
      motivoRecusa(a) ? el("p", { class: "ajuda motivo-recusa", texto: motivoRecusa(a) }) : null));
}

async function paginaHistorico(barra, conteudo) {
  barraTitulo(barra, "Meu histórico", botao("Atualizar", { icone: "atualizar", classe: "secundario", onclick: () => paginaHistorico(barra, conteudo) }));
  let r;
  try { r = await api("GET", "/api/v1/auditoria?limite=200"); }
  catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  const meus = r.registros.filter((a) => estado.eu.papel !== "admin" || a.ator_id === estado.eu.id);
  pagina(conteudo, cartao(null, el("p", { class: "ajuda", texto: "Registro de auditoria das suas ações (mais recentes primeiro)." }),
    meus.length ? tabela(["Quando", "Ação", "Canal", "Objeto", "Resultado"], meus.map((a) => linhaAuditoria(a, null)), { legenda: "Histórico" }) : vazio("Nada registrado ainda.", "atividade")));
}

// ================================================================== CONTA
app.secaoConta = (painel, barra, conteudo) => {
  const redesenhar = () => app.secaoConta(painel, barra, conteudo);
  navegacao(painel, "Conta", [["perfil", "Perfil", "usuario"], ["senha", "Senha", "cadeado"], ["certificados", "Certificados", "certificado"],
    ["notificacoes", "Notificações", "sino"], ["chaves", "Chaves de API", "chave"], ["aparencia", "Aparência", "sol"], ["sobre", "Sobre", "info"]], "conta", redesenhar,
  botao("Sair", { icone: "sair", classe: "secundario largo", onclick: app.sair }));
  app.aoMudarTema = () => { if (estado.secao === "conta" && subpagina.conta === "aparencia") redesenhar(); };
  ({ perfil: paginaPerfil, senha: paginaSenha, certificados: paginaCertificados, notificacoes: paginaNotificacoes, chaves: paginaChaves, aparencia: paginaAparencia, sobre: paginaSobre })[subpagina.conta](barra, conteudo);
};

/** Abre Atividade numa subpágina (ex.: "assinaturas"). */
app.abrirAtividade = (sub) => { subpagina.atividade = sub; app.ir("atividade"); };
/** Abre Conta numa subpágina (ex.: "certificados", a partir da ferramenta de assinatura). */
app.abrirConta = (sub) => { subpagina.conta = sub; app.ir("conta"); };

function paginaPerfil(barra, conteudo) {
  barraTitulo(barra, "Perfil");
  const eu = estado.eu;
  const dl = el("dl", { class: "lista-dados larga" });
  const l = (k, v) => dl.append(el("dt", { texto: k }), el("dd", { texto: v }));
  l("Nome", eu.nome); l("E-mail", eu.email); l("Papel", eu.papel === "admin" ? "Administrador" : "Usuário");
  l("Equipes", eu.equipes.length ? eu.equipes.map((e) => e.nome + (e.papel === "gestor" ? " (gestor)" : "")).join(", ") : "Nenhuma");
  l("Permissões da sessão", eu.escopos.join(", "));
  pagina(conteudo, cartao("Seus dados", dl, el("p", { class: "ajuda", texto: "Para alterar nome ou e-mail, fale com o administrador." })));
}

function paginaSenha(barra, conteudo) {
  barraTitulo(barra, "Senha");
  const erro = el("p", { class: "erro", role: "alert" });
  const form = el("form", { class: "formulario estreito", novalidate: true },
    el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Senha atual" }), el("input", { type: "password", name: "atual", autocomplete: "current-password", required: true })),
    el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Nova senha (mínimo de 12 caracteres)" }), el("input", { type: "password", name: "nova", autocomplete: "new-password", minlength: "12", required: true })),
    el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Repita a nova senha" }), el("input", { type: "password", name: "repetir", autocomplete: "new-password", minlength: "12", required: true })),
    el("label", { class: "caixa" }, el("input", { type: "checkbox", name: "chaves" }), el("span", { texto: "Revogar também as minhas chaves de API" })),
    el("p", { class: "ajuda", texto: "Marque se a senha pode ter vazado: as chaves continuam funcionando depois da troca." }),
    erro, botao("Trocar senha", { classe: "primario", tipo: "submit" }));
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = form.elements;
    erro.textContent = "";
    if (!f.atual.value) { erro.textContent = "Informe a senha atual."; return; }
    if (f.nova.value.length < 12) { erro.textContent = "A nova senha precisa ter pelo menos 12 caracteres."; return; }
    if (f.nova.value === f.atual.value) { erro.textContent = "A nova senha precisa ser diferente da atual."; return; }
    if (f.nova.value !== f.repetir.value) { erro.textContent = "As duas senhas novas não são iguais."; return; }
    try {
      const r = await api("POST", "/api/v1/eu/senha", { atual: f.atual.value, nova: f.nova.value, revogar_chaves: f.chaves.checked });
      form.reset();
      const chaves = r.chaves_revogadas ? ` ${plural(r.chaves_revogadas, "chave de API revogada", "chaves de API revogadas")}.`
        : r.chaves_ativas ? ` ${plural(r.chaves_ativas, "chave de API continua valendo", "chaves de API continuam valendo")}.` : "";
      avisar("Senha alterada. As outras sessões abertas desta conta foram encerradas." + chaves, "ok");
    }
    catch (e) { erro.textContent = e.message; }
  });
  pagina(conteudo, cartao("Trocar senha", form));
}

/** Notificações por e-mail (ADR 89): cada escolha vale na hora. */
async function paginaNotificacoes(barra, conteudo) {
  barraTitulo(barra, "Notificações");
  let n;
  try { n = await api("GET", "/api/v1/eu/notificacoes"); }
  catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  const status = el("p", { class: "ajuda", role: "status" });
  const opcao = (c) => {
    const cx = el("input", { type: "checkbox", id: "not-" + c.id, checked: c.ligada, "aria-describedby": "not-ajuda-" + c.id });
    cx.addEventListener("change", async () => {
      cx.disabled = true;
      try { await api("PATCH", "/api/v1/eu/notificacoes", { [c.id]: cx.checked }); status.textContent = `${c.nome}: ${cx.checked ? "você vai receber" : "você não vai mais receber"}.`; }
      catch (e) { cx.checked = !cx.checked; status.textContent = e.message; }
      cx.disabled = false; cx.focus();
    });
    return el("div", { class: "politica" }, el("label", { class: "caixa-confirmacao", for: cx.id }, cx, el("span", { texto: c.nome })),
      el("p", { class: "ajuda", id: "not-ajuda-" + c.id, texto: c.descricao }));
  };
  pagina(conteudo, cartao("Avisos por e-mail",
    n.ligado ? el("p", { class: "ajuda", texto: `Os avisos vão para ${n.email}.` })
      : el("div", { class: "alerta alerta-aviso" }, el("div", { class: "alerta-titulo" }, icone("info", 16), el("strong", { texto: "O envio de e-mails está desligado neste servidor" })),
        el("p", { texto: "As escolhas abaixo ficam guardadas e passam a valer quando a administração ligar o envio." })),
    ...n.categorias.map(opcao), status,
    el("p", { class: "ajuda", texto: "O que acontece em poucos minutos vai junto em um e-mail só. Ele diz o que aconteceu e onde olhar, sem nomes de arquivos, pastas ou pessoas." })));
}

// ------------------------------------------------------------------ certificados digitais (PKCS#12)
const ERROS_CERT_ARQUIVO = new Set(["certificado_invalido", "certificado_sem_chave", "chave_fraca"]);

function selosCertificado(c) {
  const selos = el("div", { class: "linha-selos" });
  const bloqueadoAte = c.bloqueado_ate && new Date(c.bloqueado_ate) > new Date() ? c.bloqueado_ate : null;
  if (c.expirado) selos.append(el("span", { class: "selo selo-indicios", texto: "Expirado" }));
  else if (c.ainda_nao_valido) selos.append(el("span", { class: "selo selo-inconclusiva", texto: "Ainda não válido" }));
  else selos.append(el("span", { class: "selo selo-normal", texto: "Dentro da validade" }));
  if (c.autoassinado) selos.append(el("span", { class: "selo selo-inconclusiva", texto: "Autoassinado",
    title: "Não foi emitido por uma autoridade certificadora: não identifica o titular perante terceiros." }));
  if (bloqueadoAte) selos.append(el("span", { class: "selo selo-indicios", texto: `Bloqueado até ${quando(bloqueadoAte)}`,
    title: "Bloqueado temporariamente após tentativas de senha incorreta." }));
  return selos;
}

function cartaoCertificado(c, aoRemover) {
  const nome = c.apelido || c.titular || "Certificado";
  const dl = el("dl", { class: "lista-dados" });
  const l = (k, v, classe) => { if (v != null && v !== "") dl.append(el("dt", { texto: k }), el("dd", { texto: String(v), class: classe || null, title: String(v) })); };
  l("Titular", c.titular); l("Emissor", c.emissor);
  l("Validade", [c.valido_de ? `de ${quando(c.valido_de)}` : null, c.valido_ate ? `até ${quando(c.valido_ate)}` : null].filter(Boolean).join(" "));
  l("Número de série", c.numero_serie, "mono"); l("Algoritmo", c.algoritmo);
  l("Impressão digital (SHA-256)", c.sha256, "mono");
  l("Cadastrado em", quando(c.criado_em)); l("Último uso", c.usado_em ? quando(c.usado_em) : "Nunca usado");
  const atencao = c.expirado || (c.bloqueado_ate && new Date(c.bloqueado_ate) > new Date());
  return el("section", { class: "cartao-certificado" + (atencao ? " problema" : c.autoassinado || c.ainda_nao_valido ? " ressalva" : "") },
    el("div", { class: "cartao-certificado-topo" }, icone("certificado", 18), el("strong", { texto: nome, title: nome }),
      botao("Remover", { icone: "lixeira", classe: "fantasma pequeno perigo-texto", "aria-label": `Remover o certificado “${nome}”`, onclick: () => aoRemover(c, nome) })),
    selosCertificado(c), dl);
}

async function paginaCertificados(barra, conteudo) {
  barraTitulo(barra, "Certificados digitais");
  let r;
  try { r = await api("GET", "/api/v1/certificados"); }
  catch (e) {
    pagina(conteudo, cartao(null, el("p", { class: e.indisponivel ? "ajuda" : "erro", texto: e.indisponivel ? "Certificados digitais ainda não estão disponíveis neste servidor." : e.message })));
    return;
  }
  if (estado.secao !== "conta" || subpagina.conta !== "certificados") return;
  const lista = el("div", { class: "lista-certificados", "aria-live": "polite" });
  const desenharLista = (certs) => {
    lista.replaceChildren();
    if (!certs.length) { lista.append(el("p", { class: "ajuda", texto: "Nenhum certificado cadastrado." })); return; }
    for (const c of certs) lista.append(cartaoCertificado(c, remover));
  };
  const recarregar = async () => {
    try { desenharLista((await api("GET", "/api/v1/certificados")).certificados || []); } catch (e) { avisar(e.message, "erro"); }
  };
  async function remover(c, nome) {
    const ok = await confirmarExplicito({ titulo: "Remover certificado",
      mensagem: `O certificado “${nome}” será apagado da plataforma e não poderá mais ser usado para assinar. Assinaturas já feitas com ele continuam nos arquivos.`,
      caixa: "Confirmo a remoção deste certificado.", acao: "Remover", perigo: true });
    if (!ok) return;
    try { await api("DELETE", "/api/v1/certificados/" + c.id); avisar(`Certificado “${nome}” removido.`, "ok"); recarregar(); }
    catch (e) { avisar(e.message, "erro"); }
  }

  // Formulário de cadastro: a senha só confere o arquivo agora; é apagada do campo logo após o envio.
  const arquivo = el("input", { type: "file", id: "cert-arquivo", accept: ".p12,.pfx,application/x-pkcs12", required: true, "aria-describedby": "cert-arquivo-erro" });
  const senha = el("input", { type: "password", id: "cert-senha", maxlength: "200", autocomplete: "new-password", required: true, "aria-describedby": "cert-senha-erro" });
  const apelido = el("input", { type: "text", id: "cert-apelido", maxlength: "100", autocomplete: "off", placeholder: "ex.: Certificado A1 do escritório" });
  const erroArquivo = el("span", { class: "erro erro-campo", id: "cert-arquivo-erro", role: "alert" });
  const erroSenha = el("span", { class: "erro erro-campo", id: "cert-senha-erro", role: "alert" });
  const erroGeral = el("p", { class: "erro", role: "alert" });
  const enviar = botao("Cadastrar certificado", { icone: "enviar", classe: "primario", tipo: "submit" });
  const marcar = (entrada, alvo, msg) => { alvo.textContent = msg; if (msg) entrada.setAttribute("aria-invalid", "true"); else entrada.removeAttribute("aria-invalid"); };
  const form = el("form", { class: "formulario", novalidate: true },
    el("label", { class: "campo campo-arquivo-cert", for: arquivo.id }, el("span", { class: "rotulo", texto: "Arquivo do certificado (.p12 ou .pfx)" }), arquivo, erroArquivo),
    el("div", { class: "linha-campos" },
      el("label", { class: "campo", for: senha.id }, el("span", { class: "rotulo", texto: "Senha do certificado" }), senha, erroSenha),
      el("label", { class: "campo", for: apelido.id }, el("span", { class: "rotulo", texto: "Apelido (opcional)" }), apelido)),
    el("p", { class: "ajuda", texto: "Até 64 KB. A senha serve só para conferir o arquivo agora e não fica guardada: ela é pedida de novo a cada assinatura." }),
    erroGeral, enviar);
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    marcar(arquivo, erroArquivo, ""); marcar(senha, erroSenha, ""); erroGeral.textContent = "";
    const f = arquivo.files[0];
    if (!f) { marcar(arquivo, erroArquivo, "Escolha o arquivo do certificado."); arquivo.focus(); return; }
    if (!/\.(p12|pfx)$/i.test(f.name)) { marcar(arquivo, erroArquivo, "Use um arquivo PKCS#12 (.p12 ou .pfx)."); arquivo.focus(); return; }
    if (f.size > 64 * 1024) { marcar(arquivo, erroArquivo, "O arquivo passa de 64 KB. Confira se é mesmo o certificado (.p12/.pfx)."); arquivo.focus(); return; }
    if (!senha.value) { marcar(senha, erroSenha, "Informe a senha do certificado."); senha.focus(); return; }
    const dados = new FormData();
    dados.append("arquivo", f);
    dados.append("senha", senha.value);
    dados.append("apelido", apelido.value.trim());
    senha.value = ""; // a senha não fica no campo depois do envio
    enviar.disabled = true;
    try {
      const c = await api("POST", "/api/v1/certificados", dados);
      form.reset();
      avisar(`Certificado “${c.apelido || c.titular || "novo"}” cadastrado.`, "ok");
      recarregar();
    } catch (e) {
      if (e.codigo === "senha_certificado_incorreta") { marcar(senha, erroSenha, e.message); senha.focus(); }
      else if (ERROS_CERT_ARQUIVO.has(e.codigo)) { marcar(arquivo, erroArquivo, e.message); arquivo.focus(); }
      else erroGeral.textContent = e.message;
    } finally { enviar.disabled = false; }
  });

  pagina(conteudo,
    r.aviso ? el("div", { class: "alerta alerta-aviso" }, el("div", { class: "alerta-titulo" }, icone("info", 16), el("strong", { texto: "Importante" })), el("p", { texto: r.aviso })) : null,
    cartao("Cadastrar certificado", el("p", { class: "ajuda", texto: "Cadastre o seu certificado digital (arquivo PKCS#12) para assinar PDFs com a ferramenta “Assinar com certificado”." }), form),
    cartao("Seus certificados", lista),
    cartaoTokenDaConta());
  desenharLista(r.certificados || []);
}

// ------------------------------------------------------------------ token A3 do servidor (SIG-06): titular e autorizados
function cartaoTokenDaConta() {
  const corpo = el("div", { "aria-live": "polite" }, esqueleto("linhas", 3));
  const carregar = async () => {
    let r, dir = { usuarios: [] };
    try { r = await api("GET", "/api/v1/token/certificados"); } catch (e) { corpo.replaceChildren(el("p", { class: "erro", texto: e.message })); return; }
    const certs = r.certificados || [], pendentes = r.pendentes || [];
    if (!certs.length && !pendentes.length) {
      corpo.replaceChildren(el("p", { class: "ajuda", texto: r.disponivel
        ? "Nenhum certificado do token do servidor está em seu nome ou liberado para você."
        : "Este servidor não tem token A3 ligado." }));
      return;
    }
    if (certs.some((c) => c.papel === "titular")) { try { dir = await api("GET", "/api/v1/diretorio"); } catch { /* lista de pessoas indisponível */ } }
    corpo.replaceChildren(el("p", { class: "ajuda", texto: r.aviso }), ...pendentes.map((c) => cartaoTokenPendente(c, carregar)));
    for (const c of certs) {
      const dl = el("dl", { class: "lista-dados" });
      for (const [k, v] of [["Titular", c.titular], ["Emissor", c.emissor], ["Validade", `até ${quando(c.valido_ate)}`], ["Último uso", c.usado_em ? quando(c.usado_em) : "Nunca usado"]])
        dl.append(el("dt", { texto: k }), el("dd", { texto: v }));
      const sec = el("section", { class: "cartao-certificado" + (c.expirado ? " problema" : "") },
        el("div", { class: "cartao-certificado-topo" }, icone("certificado", 18), el("strong", { texto: c.apelido }),
          el("span", { class: "selo " + (c.papel === "titular" ? "selo-sem_indicios" : "selo-inconclusiva"), texto: c.papel === "titular" ? "Você é o titular" : "Autorizado pelo titular" })),
        dl);
      if (c.papel === "titular") {
        const lista = el("ul", { class: "lista-simples" });
        for (const a of c.autorizados || []) {
          lista.append(el("li", {}, el("span", { texto: `${a.nome} · desde ${quando(a.concedido_em)} ` }),
            botao("Revogar", { classe: "fantasma pequeno perigo-texto", "aria-label": `Revogar a autorização de ${a.nome}`, onclick: async () => {
              const ok = await confirmarExplicito({ titulo: "Revogar autorização", mensagem: `${a.nome} deixa de poder assinar em seu nome com “${c.apelido}”. Trabalhos ainda na fila também são recusados.`,
                caixa: "Confirmo a revogação.", acao: "Revogar", perigo: true });
              if (!ok) return;
              try { await api("DELETE", `/api/v1/token/certificados/${c.id}/autorizacoes/${a.id}`); avisar("Autorização revogada.", "ok"); carregar(); } catch (e) { avisar(e.message, "erro"); }
            } })));
        }
        if (!(c.autorizados || []).length) lista.append(el("li", { class: "sutil", texto: "Ninguém além de você." }));
        const ja = new Set((c.autorizados || []).map((a) => a.id));
        const pessoa = el("select", { "aria-label": "Pessoa a autorizar" }, el("option", { value: "", texto: "Escolha uma pessoa…" }),
          ...(dir.usuarios || []).filter((u) => !ja.has(u.id)).map((u) => el("option", { value: u.id, texto: u.nome })));
        const autorizar = botao("Autorizar", { icone: "check", classe: "secundario pequeno", onclick: async () => {
          if (!pessoa.value) { avisar("Escolha a pessoa.", "erro"); return; }
          const nome = pessoa.selectedOptions[0].textContent;
          const ok = await confirmarExplicito({ titulo: "Autorizar a assinar em seu nome",
            mensagem: `${nome} poderá assinar PDFs com o certificado “${c.apelido}”, em seu nome, sem digitar o PIN. Cada assinatura fica registrada na auditoria com quem pediu. Você pode revogar quando quiser.`,
            caixa: "Autorizo esta pessoa a assinar em meu nome.", acao: "Autorizar" });
          if (!ok) return;
          try { await api("POST", `/api/v1/token/certificados/${c.id}/autorizacoes`, { usuario_id: pessoa.value }); avisar(`Autorização dada a ${nome}.`, "ok"); carregar(); } catch (e) { avisar(e.message, "erro"); }
        } });
        sec.append(el("h3", { texto: "Quem mais pode assinar em seu nome" }), lista, el("div", { class: "linha-botoes" }, pessoa, autorizar));
      }
      corpo.append(sec);
    }
  };
  carregar();
  return cartao("Token do servidor (A3)", corpo);
}

/** Certificado que a administração cadastrou em nome desta conta: não vale nada até a pessoa conferir e confirmar (ADR 74). */
function cartaoTokenPendente(c, carregar) {
  const dl = el("dl", { class: "lista-dados" });
  for (const [k, v] of [["Titular", c.titular], ["Emissor", c.emissor], ["Número de série", c.numero_serie], ["Validade", `até ${quando(c.valido_ate)}`], ["Impressão digital (SHA-256)", c.sha256]])
    dl.append(el("dt", { texto: k }), el("dd", { texto: v }));
  const nomes = (c.autorizados || []).map((a) => a.nome).join(", ");
  const sec = el("section", { class: "cartao-certificado ressalva" },
    el("div", { class: "cartao-certificado-topo" }, icone("certificado", 18), el("strong", { texto: c.apelido }), el("span", { class: "selo selo-inconclusiva", texto: "Falta confirmar" })),
    el("p", { texto: "A administração cadastrou este certificado do token do servidor em seu nome. Ninguém assina com ele enquanto você não confirmar. Se ele não for seu, não confirme e avise a administração." }), dl);
  if (nomes) sec.append(el("p", { class: "ajuda", texto: `Autorizações que voltam a valer com a confirmação: ${nomes}.` }));
  if (c.exige_operador) {
    sec.append(el("p", { class: "ajuda", texto: "Este cadastro precisa ser confirmado por quem opera o servidor, porque foi você quem o fez ou porque o certificado já esteve em nome de outra conta. Peça a confirmação, informando a impressão digital acima." }));
    return sec;
  }
  sec.append(el("div", { class: "linha-botoes" }, botao("Conferir e confirmar", { icone: "check", classe: "secundario pequeno", onclick: async () => {
    const ok = await confirmarExplicito({ titulo: "Confirmar o seu certificado",
      mensagem: `O certificado de ${c.titular}, emitido por ${c.emissor}, passa a poder assinar pela plataforma: por você e por quem você autorizar.${nomes ? ` Já estão autorizadas: ${nomes}.` : ""}`,
      caixa: "Este certificado é meu e concordo que ele fique em meu nome.", acao: "Confirmar" });
    if (!ok) return;
    try { await api("POST", `/api/v1/token/certificados/${c.id}/confirmar`, { sha256: c.sha256 }); avisar("Certificado confirmado.", "ok"); carregar(); } catch (e) { avisar(e.message, "erro"); }
  } })));
  return sec;
}

async function paginaChaves(barra, conteudo) {
  barraTitulo(barra, "Chaves de API");
  let r;
  try { r = await api("GET", "/api/v1/chaves-api"); }
  catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  const escopos = el("fieldset", { class: "grupo-caixas" }, el("legend", { class: "rotulo", texto: "Permissões" }));
  for (const [k, desc] of Object.entries(r.escopos_disponiveis)) {
    if ((k === "admin" || k === "metricas") && estado.eu.papel !== "admin") continue;
    const id = "escopo-" + k.replace(/\W/g, "-");
    escopos.append(el("label", { class: "caixa", for: id }, el("input", { type: "checkbox", name: "escopo", value: k, id }), el("span", { texto: `${desc} (${k})` })));
  }
  const validade = el("select", { name: "validade" });
  for (const [v, rot] of [["30", "30 dias"], ["90", "90 dias"], ["180", "180 dias"], ["365", "1 ano"]]) validade.append(el("option", { value: v, texto: rot }));
  validade.value = "90";
  const criada = el("div", { "aria-live": "polite" });
  const erro = el("p", { class: "erro", role: "alert" });
  const form = el("form", { class: "formulario", novalidate: true },
    el("div", { class: "linha-campos" },
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Nome da chave" }), el("input", { name: "nome", required: true, maxlength: "100", placeholder: "ex.: Integração do sistema de prazos" })),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Validade" }), validade)),
    escopos, erro, botao("Criar chave", { icone: "chave", classe: "primario", tipo: "submit" }));
  const lista = el("div", {}, esqueleto());
  const listar = async () => {
    const d = await api("GET", "/api/v1/chaves-api").catch((e) => { avisar(e.message, "erro"); return null; });
    if (!d) return;
    lista.replaceChildren(d.chaves.length ? tabela(["Nome", "Prefixo", "Permissões", "Expira", "Último uso", ""], d.chaves.map((k) => el("tr", { class: k.revogada ? "inativa" : "" },
      td(k.nome), td(k.prefixo, { class: "mono" }), td(k.escopos.join(", ")), td(k.revogada ? "revogada" : (quando(k.expira_em) || "sem prazo")),
      td(quando(k.ultimo_uso) || "nunca"),
      el("td", { class: "acoes-celula" }, k.revogada ? null : botao("Revogar", { icone: "fechar", classe: "fantasma pequeno perigo-texto", "aria-label": `Revogar a chave “${k.nome}”`, onclick: async () => {
        const ok = await confirmarExplicito({ titulo: "Revogar chave de API", mensagem: `A chave “${k.nome}” deixará de funcionar imediatamente para todas as integrações que a usam.`,
          caixa: "Confirmo a revogação desta chave.", acao: "Revogar", perigo: true });
        if (!ok) return;
        try { await api("DELETE", "/api/v1/chaves-api/" + k.id); avisar("Chave revogada.", "ok"); listar(); } catch (e) { avisar(e.message, "erro"); }
      } })))), { legenda: "Chaves de API" }) : el("p", { class: "ajuda", texto: "Nenhuma chave criada." }));
  };
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    erro.textContent = "";
    const marcados = [...form.querySelectorAll("input[name=escopo]:checked")].map((i) => i.value);
    if (!form.elements.nome.value.trim()) { erro.textContent = "Dê um nome à chave."; return; }
    if (!marcados.length) { erro.textContent = "Escolha ao menos uma permissão."; return; }
    try {
      const n = await api("POST", "/api/v1/chaves-api", { nome: form.elements.nome.value.trim(), escopos: marcados, expira_em_dias: Number(validade.value) });
      criada.replaceChildren(el("div", { class: "segredo" }, el("p", { class: "segredo-titulo", texto: "Chave criada" }), el("code", { texto: n.chave }),
        el("p", { class: "ajuda", texto: n.aviso }), botao("Copiar chave", { icone: "copiar", classe: "secundario pequeno", onclick: () => copiar(n.chave, "Chave copiada.") })));
      form.reset(); validade.value = "90";
      listar();
    } catch (e) { erro.textContent = e.message; }
  });
  pagina(conteudo, cartao("Nova chave", el("p", { class: "ajuda", texto: "Chaves permitem que outros sistemas usem a API e o MCP em seu nome, com as permissões escolhidas. A chave só é exibida uma vez. As instruções estão em “Como usar”, no fim da página." }), form, criada),
    cartao("Suas chaves", lista), instrucoesApi({ cartao, tabela }));
  listar();
}

function paginaAparencia(barra, conteudo) {
  barraTitulo(barra, "Aparência");
  const seg = el("div", { class: "segmentado grande", role: "radiogroup", "aria-label": "Tema" });
  for (const [v, rot, ic] of [["light", "Claro", "sol"], ["dark", "Escuro", "lua"]]) {
    const r = el("input", { type: "radio", name: "tema", value: v, id: "tema-" + v });
    r.checked = app.temaAtual() === v;
    r.addEventListener("change", () => app.definirTema(v));
    seg.append(el("label", { class: "segmento", for: r.id }, r, icone(ic, 16), el("span", { texto: rot })));
  }
  pagina(conteudo, cartao("Tema", el("p", { class: "ajuda", texto: "A escolha fica salva neste navegador. No computador, o botão “Tema” do trilho lateral alterna rapidamente." }), seg));
}

function paginaSobre(barra, conteudo) {
  barraTitulo(barra, "Sobre");
  pagina(conteudo, cartao("AutosPDF", el("div", { class: "sobre" }, el("img", { src: "/web/icone.svg", alt: "", width: "56", height: "56" }),
    el("div", {}, el("p", { texto: `Versão ${estado.eu.versao || "?"}` }),
      el("p", { class: "ajuda", texto: "Plataforma própria de PDFs, sobre o núcleo do Stirling-PDF (MIT) e a verificação de tarjas do PdfCraft." }),
      el("p", { class: "ajuda" }, "Software livre, licença AGPL-3.0. ", el("a", { href: "/codigo-fonte", target: "_blank", rel: "noopener noreferrer", texto: "Código-fonte desta versão" })),
      el("p", { class: "ajuda", texto: "Visual inspirado no Stirling-PDF (MIT). Tokens de cor e alguns ícones derivam do projeto Stirling-PDF, Copyright Stirling-Tools." }),
      el("p", { class: "ajuda", texto: "A conferência de assinaturas é técnica. Ela não garante validade jurídica nem substitui o VALIDAR, do ITI." })))));
}

// ================================================================== ADMINISTRAÇÃO
// Páginas da instalação inteira: só a administração da organização principal as vê (ADR 62).
const SO_INSTALACAO = new Set(["organizacoes", "politicas", "servidores", "token", "icp", "configuracoes"]);

app.secaoAdmin = (painel, barra, conteudo) => {
  const redesenhar = () => app.secaoAdmin(painel, barra, conteudo);
  const instalacao = !estado.eu.organizacao || estado.eu.organizacao.principal;
  const itens = [["usuarios", "Usuários", "usuario"], ["equipes", "Equipes", "equipe"],
    ["acesso", "Login único e SCIM", "chave"], ["uso", "Uso", "grafico"], ["organizacoes", "Organizações", "painel"], ["politicas", "Políticas", "escudo"],
    ["auditoria", "Auditoria", "escudo-check"], ["servidores", "Servidores", "servidor"], ["token", "Token A3", "certificado"], ["icp", "ICP-Brasil", "escudo-check"], ["configuracoes", "Configurações", "engrenagem"]]
    .filter(([id]) => instalacao || !SO_INSTALACAO.has(id));
  navegacao(painel, instalacao ? "Administração" : `Administração: ${estado.eu.organizacao.nome}`, itens, "admin", redesenhar);
  ({ usuarios: paginaUsuarios, equipes: paginaEquipes, acesso: paginaAcesso, uso: paginaUso, organizacoes: paginaOrganizacoes, politicas: paginaPoliticas,
    auditoria: paginaAuditoria, servidores: paginaServidores, token: paginaToken, configuracoes: paginaConfiguracoes,
    icp: (b, c) => paginaIcp(b, c, { barraTitulo, pagina, cartao, tabela, td, aberta: () => estado.secao === "admin" && subpagina.admin === "icp" }) })[subpagina.admin](barra, conteudo);
};

/** Organizações (CLU-03, ADR 62): criar, ver o espaço usado, definir cota e recuperar a administração de uma organização. */
async function paginaOrganizacoes(barra, conteudo) {
  barraTitulo(barra, "Organizações");
  const MB = 1024 * 1024;
  const criada = el("div", { "aria-live": "polite" });
  const mostrarSenha = (titulo, r) => {
    criada.replaceChildren(el("div", { class: "segredo" }, el("p", { class: "segredo-titulo", texto: titulo }), el("code", { texto: r.senha_inicial }),
      el("p", { class: "ajuda", texto: r.aviso }), botao("Copiar senha", { icone: "copiar", classe: "secundario pequeno", onclick: () => copiar(r.senha_inicial, "Senha copiada.") })));
    criada.scrollIntoView({ block: "nearest" });
  };
  const campo = (rotulo, atributos) => el("label", { class: "campo" }, el("span", { class: "rotulo", texto: rotulo }), el("input", atributos));
  const erro = el("p", { class: "erro", role: "alert" });
  const destinoNovo = el("select", { name: "destino", "aria-label": "Onde guardar os arquivos" });
  const form = el("form", { class: "formulario", novalidate: true },
    el("div", { class: "linha-campos" }, campo("Nome da organização", { name: "nome", required: true, maxlength: "120" }),
      campo("Cota de espaço em MB (opcional)", { name: "cota", type: "number", min: "1", step: "1" }),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Onde guardar os arquivos" }), destinoNovo)),
    el("div", { class: "linha-campos" }, campo("Nome de quem administra", { name: "admin_nome", required: true, maxlength: "200" }),
      campo("E-mail de quem administra", { name: "admin_email", type: "email", required: true, maxlength: "320" })),
    el("p", { class: "ajuda", texto: "Cada organização tem contas, equipes, arquivos, chave de cifragem e pasta próprias no armazenamento. Ninguém de uma organização vê, compartilha ou administra nada de outra. A administração da instalação cria organizações e define cotas, mas não lê arquivos de ninguém." }),
    erro, botao("Criar organização", { icone: "mais", classe: "primario", tipo: "submit" }));
  const erroRec = el("p", { class: "erro", role: "alert" });
  const orgRec = el("select", { name: "organizacao", "aria-label": "Organização" });
  const formRec = el("form", { class: "formulario", novalidate: true },
    el("div", { class: "linha-campos" }, el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Organização" }), orgRec),
      campo("Nome", { name: "nome", required: true, maxlength: "200" }), campo("E-mail", { name: "email", type: "email", required: true, maxlength: "320" })),
    el("p", { class: "ajuda", texto: "Para uma organização sem nenhuma conta de administração ativa: cria outra, com senha provisória. Se só a senha se perdeu, quem opera o servidor gera outra com “autospdf redefinir-senha”." }),
    erroRec, botao("Criar conta de administração", { icone: "mais", classe: "secundario", tipo: "submit" }));
  const lista = el("div", {}, esqueleto());
  // residência dos dados (ADR 63): o destino vem do arquivo de destinos da instalação; segredos e caminhos não chegam aqui
  const rotuloDestino = (d) => d.nome === "padrao" ? "Padrão da instalação" + (d.tipo === "s3" ? ` (S3 ${d.regiao || ""} ${d.balde || ""})` : " (disco)")
    : `${d.nome}: ` + (d.tipo === "s3" ? `S3 ${d.regiao || ""}, balde ${d.balde || ""}${d.prefixo ? ", prefixo " + d.prefixo : ""}` : "disco");
  const opcoesDestino = (destinos, atual) => destinos.map((d) => el("option", { value: d.nome, texto: rotuloDestino(d), selected: d.nome === atual }));
  const listar = async () => {
    let os, destinos;
    try { ({ organizacoes: os, destinos } = await api("GET", "/api/v1/organizacoes")); } catch (e) { lista.replaceChildren(el("p", { class: "erro", texto: e.message })); return; }
    orgRec.replaceChildren(...os.filter((o) => !o.principal).map((o) => el("option", { value: o.id, texto: o.nome })));
    destinoNovo.replaceChildren(...opcoesDestino(destinos, "padrao"));
    lista.replaceChildren(tabela(["Organização", "Contas", "Arquivos", "Espaço usado", "Cota (MB)", "Onde ficam os arquivos", ""], os.map((o) => {
      const cota = el("input", { type: "number", min: "1", step: "1", "aria-label": `Cota de ${o.nome} em MB`, value: o.cota_bytes ? String(Math.ceil(o.cota_bytes / MB)) : "" });
      const destino = el("select", { "aria-label": `Onde ficam os arquivos de ${o.nome}` }, ...opcoesDestino(destinos, o.destino));
      const pendentes = o.objetos_em_outro_destino ? el("p", { class: "ajuda", texto: `${o.objetos_em_outro_destino} objeto(s) ainda no destino anterior: leve-os com autospdf mover-organizacao --organizacao ${o.id}` }) : null;
      return el("tr", {}, td(o.nome + (o.principal ? " (instalação)" : "")), td(o.usuarios), td(o.documentos),
        td(tamanho(o.uso_bytes) + (o.cota_bytes ? ` (${Math.round(100 * o.uso_bytes / o.cota_bytes)}% da cota)` : "")), el("td", {}, cota),
        el("td", {}, destino, pendentes),
        el("td", { class: "acoes-celula" }, botao("Salvar", { classe: "fantasma pequeno", onclick: async () => {
          const v = cota.value.trim();
          const mudanca = { cota_bytes: v ? Math.round(Number(v) * MB) : null };
          if (destino.value !== o.destino) {
            const ok = await confirmarExplicito({ titulo: "Mudar onde ficam os arquivos",
              mensagem: `Os arquivos novos de ${o.nome} passam a ir para “${destino.value}”. Os que já existem continuam onde estão até a administração do servidor rodar autospdf mover-organizacao.`,
              caixa: "Confirmo a mudança de destino dos arquivos novos.", acao: "Mudar destino" });
            if (!ok) return;
            mudanca.destino = destino.value;
          }
          try { await api("PATCH", "/api/v1/organizacoes/" + o.id, mudanca); avisar("Organização salva.", "ok"); listar(); }
          catch (e) { avisar(e.message, "erro"); }
        } })));
    }), { legenda: "Organizações da instalação", numericas: [1, 2] }));
  };
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault(); erro.textContent = "";
    const f = form.elements;
    if (!f.nome.value.trim() || !f.admin_nome.value.trim() || !f.admin_email.value.trim()) { erro.textContent = "Informe o nome da organização e quem a administra."; return; }
    try {
      const r = await api("POST", "/api/v1/organizacoes", { nome: f.nome.value.trim(), admin_nome: f.admin_nome.value.trim(), admin_email: f.admin_email.value.trim(),
        cota_bytes: f.cota.value.trim() ? Math.round(Number(f.cota.value) * MB) : null, destino: destinoNovo.value || "padrao" });
      mostrarSenha(`Senha inicial de ${r.admin.email} (${r.nome})`, { senha_inicial: r.admin.senha_inicial, aviso: r.aviso });
      form.reset(); listar();
    } catch (e) { erro.textContent = e.message; }
  });
  formRec.addEventListener("submit", async (ev) => {
    ev.preventDefault(); erroRec.textContent = "";
    const f = formRec.elements;
    if (!orgRec.value || !f.nome.value.trim() || !f.email.value.trim()) { erroRec.textContent = "Escolha a organização e informe nome e e-mail."; return; }
    try { mostrarSenha(`Senha inicial de ${f.email.value.trim()}`, await api("POST", `/api/v1/organizacoes/${orgRec.value}/administradores`, { nome: f.nome.value.trim(), email: f.email.value.trim() })); formRec.reset(); listar(); }
    catch (e) { erroRec.textContent = e.message; }
  });
  pagina(conteudo, cartao("Nova organização", form, criada), cartao("Organizações", lista), cartao("Recuperar a administração", formRec));
  listar();
}

/** Os tokens SCIM param com quem os gerou: sem o aviso, a sincronização pararia sem ninguém saber por quê. */
function avisarTokensSCIM(r) {
  const n = (r && r.tokens_scim_revogados) || 0;
  if (n) avisar(`${plural(n, "token SCIM gerado por essa pessoa foi revogado", "tokens SCIM gerados por essa pessoa foram revogados")}. Gere outro em Login único e SCIM para a sincronização continuar.`, "info", { duracao: 15000 });
}

async function paginaUsuarios(barra, conteudo) {
  barraTitulo(barra, "Usuários");
  const criada = el("div", { "aria-live": "polite" });
  const erro = el("p", { class: "erro", role: "alert" });
  const papel = el("select", { name: "papel" }, el("option", { value: "usuario", texto: "Usuário" }), el("option", { value: "admin", texto: "Administrador" }));
  const form = el("form", { class: "formulario", novalidate: true },
    el("div", { class: "linha-campos" },
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Nome" }), el("input", { name: "nome", required: true, maxlength: "200" })),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "E-mail" }), el("input", { name: "email", type: "email", required: true, maxlength: "320" })),
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Papel" }), papel)),
    erro, botao("Criar usuário", { icone: "mais", classe: "primario", tipo: "submit" }));
  const lista = el("div", {}, esqueleto());
  const mostrarSenha = (titulo, r) => {
    criada.replaceChildren(el("div", { class: "segredo" }, el("p", { class: "segredo-titulo", texto: titulo }), el("code", { texto: r.senha_inicial }),
      el("p", { class: "ajuda", texto: r.aviso }), botao("Copiar senha", { icone: "copiar", classe: "secundario pequeno", onclick: () => copiar(r.senha_inicial, "Senha copiada.") })));
    criada.scrollIntoView({ block: "nearest" });
  };
  const redefinirSenha = async (u) => {
    const ok = await confirmarExplicito({ titulo: "Redefinir senha",
      mensagem: `A senha atual de ${u.nome} deixará de valer e as sessões abertas serão encerradas. Uma senha provisória será mostrada uma única vez. As chaves de API da conta continuam valendo.`,
      caixa: "Confirmo a redefinição da senha desta conta.", acao: "Redefinir senha", perigo: true });
    if (!ok) return;
    try { mostrarSenha(`Senha provisória de ${u.nome}`, await api("POST", `/api/v1/usuarios/${u.id}/redefinir-senha`)); listar(); }
    catch (e) { avisar(e.message, "erro"); }
  };
  const resumoLoginUnico = (r) => {
    const partes = [["tokens_scim_revogados", "token SCIM revogado", "tokens SCIM revogados"], ["links_revogados", "link externo revogado", "links externos revogados"],
      ["conexoes_removidas", "nuvem desligada", "nuvens desligadas"], ["autorizacoes_token_revogadas", "autorização do token A3 revogada", "autorizações do token A3 revogadas"],
      ["confirmacoes_token_desfeitas", "certificado do token A3 à espera do operador do servidor", "certificados do token A3 à espera do operador do servidor"]]
      .filter(([k]) => r[k]).map(([k, um, varios]) => `${r[k]} ${r[k] === 1 ? um : varios}`);
    const n = r.compartilhamentos_a_conferir;
    return "Ligação com o provedor desfeita." + (partes.length ? ` Também: ${partes.join(", ")}.` : "")
      + (n ? ` Confira ${n === 1 ? "o compartilhamento interno que esta conta fez" : `os ${n} compartilhamentos internos que esta conta fez`} desde a ligação.` : "");
  };
  const desfazerLoginUnico = async (u) => {
    const ok = await confirmarExplicito({ titulo: "Desfazer login único",
      mensagem: `A ligação de ${u.nome} com o provedor de login será desfeita. Deixa de valer tudo o que a pessoa errada pode ter deixado aberto: sessões, chaves de API, tokens SCIM, links externos, nuvens e Nextcloud ligados e autorizações para assinar com o token A3 desta conta. Os compartilhamentos com pessoas do escritório continuam. No próximo login único, a conta é ligada de novo pelo e-mail confirmado pelo provedor. Use quando a pessoa errada foi ligada ou quando o provedor mudou.`,
      caixa: "Confirmo que a ligação desta conta com o provedor deve ser desfeita.", acao: "Desfazer", perigo: true });
    if (!ok) return;
    try { avisar(resumoLoginUnico(await api("DELETE", `/api/v1/usuarios/${u.id}/login-unico`)), "ok"); listar(); }
    catch (e) { avisar(e.message, "erro"); }
  };
  const acesso = (u) => {
    const unico = u.login_unico && u.login_unico.length;
    const texto = unico ? (u.tem_senha ? "Login único e senha" : "Login único") : (u.tem_senha ? "Senha" : "Sem senha");
    const dica = unico ? `Ligada ao provedor por ${u.login_unico.map((p) => p.toUpperCase()).join(" e ")}.`
      : (u.tem_senha ? null : "Ainda não entrou pelo login único e não tem senha: entra quando o provedor confirmar o e-mail.");
    return td(texto, { title: dica });
  };
  const mudarPapel = async (u) => {
    try { avisarTokensSCIM(await api("PATCH", "/api/v1/usuarios/" + u.id, { papel: u.papel === "admin" ? "usuario" : "admin" })); listar(); } catch (e) { avisar(e.message, "erro"); }
  };
  const mudarSituacao = async (u) => {
    if (u.ativo) {
      const ok = await confirmarExplicito({ titulo: "Desativar usuário", mensagem: `${u.nome} perderá o acesso: sessões abertas e chaves de API serão revogadas, os links externos dos arquivos dessa pessoa param de abrir`
          + `${u.papel === "admin" ? " e os tokens SCIM que ela gerou deixam de valer" : ""}.`,
        caixa: "Confirmo a desativação desta conta.", acao: "Desativar", perigo: true });
      if (!ok) return;
    }
    try { avisarTokensSCIM(await api("PATCH", "/api/v1/usuarios/" + u.id, { ativo: !u.ativo })); estado.diretorio = null; listar(); } catch (e) { avisar(e.message, "erro"); }
  };
  /** Ações de uma conta num menu "⋮". Na própria conta só cabe desfazer o login único. */
  const menuDaConta = (u, eu) => {
    const itens = [];
    if (u.login_unico && u.login_unico.length) itens.push({ rotulo: "Desfazer login único…", icone: "link", acao: () => desfazerLoginUnico(u) });
    if (!eu) {
      itens.push({ rotulo: u.papel === "admin" ? "Tornar usuário comum" : "Tornar administrador", icone: u.papel === "admin" ? "usuario" : "escudo", acao: () => mudarPapel(u) });
      if (u.ativo) itens.push({ rotulo: "Redefinir senha…", icone: "cadeado", acao: () => redefinirSenha(u) });
      itens.push("-", { rotulo: u.ativo ? "Desativar…" : "Reativar", icone: u.ativo ? "fechar" : "check", perigo: u.ativo, acao: () => mudarSituacao(u) });
    }
    return itens.length ? botao(`Ações da conta de ${u.nome}`, { icone: "mais-opcoes", soIcone: true, classe: "fantasma pequeno", "aria-haspopup": "menu", "aria-expanded": "false",
      onclick: (ev) => abrirMenu(ev.currentTarget, itens, { rotulo: `Ações da conta de ${u.nome}` }) }) : null;
  };
  const listar = async () => {
    let us;
    try { us = (await api("GET", "/api/v1/usuarios")).usuarios; } catch (e) { lista.replaceChildren(el("p", { class: "erro", texto: e.message })); return; }
    lista.replaceChildren(tabela(["Nome", "E-mail", "Papel", "Acesso", "Situação", ""], us.map((u) => {
      const eu = u.id === estado.eu.id;
      return el("tr", { class: u.ativo ? "" : "inativa" }, td(u.nome + (eu ? " (você)" : "")), td(u.email),
        td(u.papel === "admin" ? "Administrador" : "Usuário"), acesso(u),
        el("td", {}, el("span", { class: "selo " + (u.ativo ? (u.bloqueado ? "selo-inconclusiva" : "selo-normal") : "selo-nao_verificada"),
          texto: u.ativo ? (u.bloqueado ? "Bloqueado temporariamente" : "Ativo") : "Desativado" })),
        el("td", { class: "acoes-celula" }, menuDaConta(u, eu)));
    }), { legenda: "Usuários" }));
  };
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    erro.textContent = "";
    const f = form.elements;
    if (!f.nome.value.trim() || !f.email.value.trim()) { erro.textContent = "Informe nome e e-mail."; return; }
    try {
      const r = await api("POST", "/api/v1/usuarios", { nome: f.nome.value.trim(), email: f.email.value.trim(), papel: papel.value });
      if (r.senha_inicial) mostrarSenha(`Senha inicial de ${f.nome.value.trim()}`, r); else criada.replaceChildren(el("p", { texto: "Usuário criado." }));
      form.reset(); estado.diretorio = null; listar();
    } catch (e) { erro.textContent = e.message; }
  });
  pagina(conteudo, cartao("Novo usuário", form, criada), cartao("Contas", lista));
  listar();
}

async function paginaAcesso(barra, conteudo) {
  barraTitulo(barra, "Login único e SCIM");
  let prov, sc;
  try { [prov, sc] = await Promise.all([api("GET", "/api/v1/sso/provedores"), api("GET", "/api/v1/scim/tokens")]); }
  catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  if (estado.secao !== "admin" || subpagina.admin !== "acesso") return;
  const provedores = prov.provedores.length
    ? el("ul", { class: "lista-simples" }, prov.provedores.map((p) => el("li", {}, el("strong", { texto: p.nome }),
      el("span", { class: "sutil", texto: p.id === "saml" ? " · SAML 2.0" : " · OpenID Connect" }))))
    : el("p", { class: "ajuda", texto: "Nenhum provedor ligado: todos entram com e-mail e senha." });
  const politica = prov.provedores.length ? el("p", { class: "ajuda", texto: prov.senha === "admin"
    ? "Senha: vale só para contas de administração (acesso de emergência)." : "Senha: continua valendo para todas as contas." }) : null;
  const metadados = prov.provedores.some((p) => p.id === "saml") ? el("p", { class: "ajuda" }, "Metadados do AutosPDF para cadastrar no provedor SAML: ",
    el("a", { href: "/api/v1/sso/saml/metadados", target: "_blank", rel: "noopener", texto: "/api/v1/sso/saml/metadados" })) : null;

  const criado = el("div", { "aria-live": "polite" });
  const lista = el("div", {}, esqueleto());
  const listar = async () => {
    const d = await api("GET", "/api/v1/scim/tokens").catch((e) => { avisar(e.message, "erro"); return null; });
    if (!d) return;
    lista.replaceChildren(d.tokens.length ? tabela(["Descrição", "Prefixo", "Gerado", "Último uso", "Situação", ""], d.tokens.map((t) => el("tr", { class: t.revogado ? "inativa" : "" },
      td(t.descricao), td(t.prefixo, { class: "mono" }), td(quando(t.criado_em)), td(quando(t.ultimo_uso) || "nunca"), td(t.revogado ? "revogado" : "ativo"),
      el("td", { class: "acoes-celula" }, t.revogado ? null : botao("Revogar", { icone: "fechar", classe: "fantasma pequeno perigo-texto",
        "aria-label": `Revogar o token “${t.descricao}”`, onclick: async () => {
          const ok = await confirmarExplicito({ titulo: "Revogar token SCIM", mensagem: `O provedor que usa o token “${t.descricao}” deixará de criar e alterar contas imediatamente.`,
            caixa: "Confirmo a revogação deste token.", acao: "Revogar", perigo: true });
          if (!ok) return;
          try { await api("DELETE", "/api/v1/scim/tokens/" + t.id); avisar("Token revogado.", "ok"); criado.replaceChildren(); listar(); } catch (e) { avisar(e.message, "erro"); }
        } })))), { legenda: "Tokens SCIM" }) : el("p", { class: "ajuda", texto: "Nenhum token gerado." }));
  };
  let form = null;
  if (sc.ligado) {
    const erro = el("p", { class: "erro", role: "alert" });
    form = el("form", { class: "formulario", novalidate: true }, el("div", { class: "linha-campos" },
      el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Descrição do token" }),
        el("input", { name: "descricao", required: true, maxlength: "100", placeholder: "ex.: Entra ID do escritório" }))),
    erro, botao("Gerar token", { icone: "chave", classe: "primario", tipo: "submit" }));
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      erro.textContent = "";
      const descricao = form.elements.descricao.value.trim();
      if (!descricao) { erro.textContent = "Descreva onde o token será usado."; return; }
      try {
        const n = await api("POST", "/api/v1/scim/tokens", { descricao });
        criado.replaceChildren(el("div", { class: "segredo" }, el("p", { class: "segredo-titulo", texto: "Token gerado" }), el("code", { texto: n.token }),
          el("p", { class: "ajuda", texto: n.aviso }), botao("Copiar token", { icone: "copiar", classe: "secundario pequeno", onclick: () => copiar(n.token, "Token copiado.") })));
        form.reset();
        listar();
      } catch (e) { erro.textContent = e.message; }
    });
  }
  const situacao = sc.ligado
    ? el("p", { class: "ajuda" }, "Endereço para o provedor: ", el("code", { texto: sc.endereco }), " ",
      botao("Copiar endereço", { icone: "copiar", classe: "fantasma pequeno", onclick: () => copiar(sc.endereco, "Endereço copiado.") }))
    : el("div", { class: "alerta alerta-aviso" }, el("p", { texto: "O provisionamento por SCIM está desligado. Para ligá-lo, defina AUTOSPDF_SCIM=1 no servidor e reinicie a plataforma." }));
  pagina(conteudo,
    cartao("Login único", el("p", { class: "ajuda", texto: "Os provedores são configurados no servidor (variáveis AUTOSPDF_OIDC_* e AUTOSPDF_SAML_*, descritas no guia de instalação). Contas, papéis e equipes continuam definidos aqui." }),
      provedores, politica, metadados),
    cartao("Provisionamento (SCIM 2.0)", el("p", { class: "ajuda", texto: "Com o SCIM, o provedor de identidade cria, altera e desativa contas e equipes. Contas de administração ficam fora do alcance dele, e ele nunca dá o papel de administração. O token só é exibido uma vez." }),
      situacao, form, criado, lista));
  listar();
}

async function paginaEquipes(barra, conteudo) {
  barraTitulo(barra, "Equipes");
  const erro = el("p", { class: "erro", role: "alert" });
  const form = el("form", { class: "formulario", novalidate: true }, el("div", { class: "linha-campos" },
    el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Nome da equipe" }), el("input", { name: "nome", required: true, maxlength: "200" }))),
  erro, botao("Criar equipe", { icone: "mais", classe: "primario", tipo: "submit" }));
  const lista = el("div", { class: "grade-equipes" });
  const listar = async () => {
    let us, eqs;
    try { [us, eqs] = await Promise.all([api("GET", "/api/v1/usuarios"), api("GET", "/api/v1/equipes")]); }
    catch (e) { lista.replaceChildren(el("p", { class: "erro", texto: e.message })); return; }
    lista.replaceChildren();
    if (!eqs.equipes.length) lista.append(el("p", { class: "ajuda", texto: "Nenhuma equipe criada." }));
    for (const e of eqs.equipes) {
      const membros = new Set(e.membros.map((m) => m.id));
      const sel = el("select", { "aria-label": `Pessoa a adicionar em ${e.nome}` });
      for (const u of us.usuarios.filter((u) => u.ativo && !membros.has(u.id))) sel.append(el("option", { value: u.id, texto: u.nome }));
      const ul = el("ul", { class: "membros" });
      for (const m of e.membros) ul.append(el("li", {}, icone("usuario", 14), el("span", { texto: m.nome + (m.papel === "gestor" ? " (gestor)" : "") }),
        botao(`Remover ${m.nome} de ${e.nome}`, { icone: "fechar", soIcone: true, classe: "fantasma mini perigo-texto", onclick: async () => {
          try { await api("DELETE", `/api/v1/equipes/${e.id}/membros/${m.id}`); listar(); } catch (x) { avisar(x.message, "erro"); }
        } })));
      if (!e.membros.length) ul.append(el("li", { class: "ajuda", texto: "Sem membros." }));
      lista.append(el("section", { class: "cartao-equipe" }, el("h3", {}, icone("equipe", 16), el("span", { texto: e.nome }), el("span", { class: "sutil", texto: plural(e.membros.length, "membro", "membros") })), ul,
        sel.options.length ? el("div", { class: "linha-botoes" }, sel, botao("Adicionar", { icone: "mais", classe: "secundario pequeno", onclick: async () => {
          try { await api("POST", `/api/v1/equipes/${e.id}/membros`, { usuario_id: sel.value }); listar(); } catch (x) { avisar(x.message, "erro"); }
        } })) : null));
    }
  };
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault(); erro.textContent = "";
    const nome = form.elements.nome.value.trim();
    if (!nome) { erro.textContent = "Informe o nome."; return; }
    try { await api("POST", "/api/v1/equipes", { nome }); form.reset(); estado.diretorio = null; listar(); } catch (e) { erro.textContent = e.message; }
  });
  pagina(conteudo, cartao("Nova equipe", form), cartao("Equipes e membros", lista));
  listar();
}

async function paginaAuditoria(barra, conteudo) {
  const resultado = el("div", { "aria-live": "polite" });
  const verificar = botao("Verificar integridade", { icone: "escudo-check", classe: "secundario", onclick: async () => {
    verificar.disabled = true;
    try {
      const r = await api("GET", "/api/v1/auditoria/verificar");
      const desde = r.ancora ? ` a partir do registro ${r.ancora.ate_id + 1} (os anteriores saíram pela retenção, depois de exportados)` : "";
      resultado.replaceChildren(el("div", { class: "alerta " + (r.integra ? "alerta-ok" : "alerta-erro"), role: r.integra ? null : "alert" },
        el("p", { texto: r.integra ? `Cadeia íntegra: ${r.registros} registros conferidos${desde}.` : `ALTERAÇÃO DETECTADA no registro ${r.primeira_falha}. Preserve o banco e avise o responsável pela segurança.` })));
    } catch (e) { resultado.replaceChildren(el("p", { class: "erro", texto: e.message })); }
    finally { verificar.disabled = false; }
  } });
  const formato = el("select", { "aria-label": "Formato da exportação" }, el("option", { value: "jsonl", texto: "JSON Lines" }), el("option", { value: "csv", texto: "CSV" }));
  const exportar = botao("Exportar", { icone: "baixar", classe: "secundario", onclick: async () => {
    exportar.disabled = true;
    try { await baixarComo(`/api/v1/auditoria/exportar?formato=${formato.value}`, `auditoria-${new Date().toISOString().slice(0, 10)}.${formato.value}`); }
    catch (e) {
      avisar(e.indisponivel ? "A exportação da auditoria ainda não está disponível neste servidor." : e.message, "erro");
      if (e.indisponivel) { exportar.hidden = true; formato.hidden = true; }
    } finally { exportar.disabled = false; }
  } });
  barraTitulo(barra, "Auditoria", verificar, el("span", { class: "grupo-exportar" }, formato, exportar));
  const filtro = el("input", { type: "search", placeholder: "Filtrar por ação, pessoa, canal, resultado…", "aria-label": "Filtrar registros" });
  const corpoTabela = el("div", {}, esqueleto());
  const mais = botao("Carregar mais", { classe: "secundario", onclick: () => carregar() });
  let registros = [];
  let nomes = new Map();
  try { nomes = new Map((await api("GET", "/api/v1/usuarios")).usuarios.map((u) => [u.id, u.nome])); } catch { /* segue sem nomes */ }
  const desenhar = () => {
    const f = filtro.value.trim().toLocaleLowerCase("pt-BR");
    const vis = f ? registros.filter((a) => [a.acao, rotuloAcao(a.acao), a.canal, CANAL[a.canal] || "", ROTULO_RESULTADO[a.resultado] || a.resultado, nomeAutor(a, nomes), nomeObjeto(a), nomes.get(a.objeto_id) || "", a.objeto_id || ""].join(" ").toLocaleLowerCase("pt-BR").includes(f)) : registros;
    corpoTabela.replaceChildren(vis.length ? tabela(["Quando", "Ação", "Quem", "Canal", "Objeto", "Resultado"], vis.map((a) => linhaAuditoria(a, nomes)), { legenda: "Registros de auditoria" })
      : el("p", { class: "ajuda", texto: "Nenhum registro." }));
  };
  const carregar = async () => {
    mais.disabled = true;
    try {
      const antes = registros.length ? `&antes_de=${registros[registros.length - 1].id}` : "";
      const r = await api("GET", `/api/v1/auditoria?limite=200${antes}`);
      registros = registros.concat(r.registros);
      mais.hidden = r.registros.length < 200;
      desenhar();
    } catch (e) { avisar(e.message, "erro"); }
    finally { mais.disabled = false; }
  };
  filtro.addEventListener("input", desenhar);
  const retencao = el("p", { class: "ajuda" });
  api("GET", "/api/v1/auditoria/retencao").then((s) => {
    const partes = [s.dias > 0
      ? `Retenção: registros com mais de ${s.dias} dias saem da trilha, mas só depois de exportados por inteiro.`
      : "Retenção: a trilha inteira é guardada."];
    partes.push(s.exportado_ate ? `Exportada até o registro ${s.exportado_ate}.` : "Ainda não exportada.");
    if (s.ancora) partes.push(`Última remoção em ${quando(s.ancora.em)}: ${plural(s.ancora.removidos, "registro", "registros")}, até o nº ${s.ancora.ate_id}.`);
    retencao.textContent = partes.join(" ");
  }).catch(() => retencao.remove());
  pagina(conteudo, cartao(null, retencao, resultado, el("div", { class: "campo-busca largo" }, icone("busca", 16), filtro), corpoTabela, mais));
  carregar();
}

// Uso (USO-02): só contagens e volumes; não há cota nem crédito.
const PERIODOS = [["7", "Últimos 7 dias"], ["30", "Últimos 30 dias"], ["90", "Últimos 90 dias"], ["366", "Último ano"]];

let periodoUso = "30";

function duracao(s) {
  if (!s) return "0 s";
  if (s < 1) return "menos de 1 s";
  if (s < 60) return `${s.toLocaleString("pt-BR", { maximumFractionDigits: 1 })} s`;
  const min = Math.round(s / 60);
  return min < 60 ? `${min} min` : `${Math.floor(min / 60)} h ${min % 60} min`;
}

async function paginaUso(barra, conteudo) {
  const periodo = el("select", { "aria-label": "Período", class: "seletor-periodo" }, ...PERIODOS.map(([v, r]) => el("option", { value: v, texto: r })));
  periodo.value = periodoUso;
  const carregar = () => paginaUso(barra, conteudo);
  periodo.addEventListener("change", () => { periodoUso = periodo.value; carregar(); });
  barraTitulo(barra, "Uso", periodo, botao("Atualizar", { icone: "atualizar", classe: "secundario", onclick: carregar }));
  let r;
  try { r = await api("GET", "/api/v1/uso?dias=" + periodoUso); }
  catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  if (estado.secao !== "admin" || subpagina.admin !== "uso") return; // trocou de página enquanto carregava
  const soma = (campo) => r.usuarios.reduce((n, u) => n + u[campo], 0);
  const num = (n) => td(n.toLocaleString("pt-BR"), { class: "numero" });
  const resumo = el("dl", { class: "lista-dados larga" });
  for (const [k, v] of [["Trabalhos solicitados", soma("trabalhos").toLocaleString("pt-BR")], ["Falhas", soma("falhas").toLocaleString("pt-BR")],
    ["Tempo de processamento", duracao(soma("segundos_processamento"))], ["Arquivos guardados hoje", soma("documentos").toLocaleString("pt-BR")],
    ["Espaço ocupado hoje", tamanho(soma("bytes_armazenados"))],
    ["Origem dos pedidos", Object.entries(r.canais).map(([c, n]) => `${CANAL[c] || c}: ${n.toLocaleString("pt-BR")}`).join(" · ") || "Nenhum pedido no período"]])
    resumo.append(el("dt", { texto: k }), el("dd", { texto: v }));
  pagina(conteudo,
    cartao("Resumo do período", resumo, el("p", { class: "ajuda", texto: r.observacao })),
    cartao("Por pessoa", tabela(["Pessoa", "Trabalhos", "Falhas", "Processamento", "Arquivos", "Versões", "Espaço"], r.usuarios.map((u) =>
      el("tr", { class: u.ativo ? null : "inativa" }, el("td", {}, el("span", { texto: u.nome }), el("span", { class: "sutil bloco", texto: u.email + (u.ativo ? "" : " (desativada)") })),
        num(u.trabalhos), num(u.falhas), td(duracao(u.segundos_processamento), { class: "numero" }), num(u.documentos), num(u.versoes), td(tamanho(u.bytes_armazenados), { class: "numero" }))),
    { legenda: "Uso por pessoa", numericas: [1, 2, 3, 4, 5, 6] })),
    cartao("Por equipe", r.equipes.length ? tabela(["Equipe", "Pessoas", "Trabalhos"], r.equipes.map((e) => el("tr", {}, td(e.nome), num(e.membros), num(e.trabalhos))),
      { legenda: "Uso por equipe", numericas: [1, 2] }) : vazio("Nenhuma equipe cadastrada.", "equipe"),
    el("p", { class: "ajuda", texto: "Quem participa de mais de uma equipe conta em cada uma delas." })),
    cartao("Por operação", r.operacoes.length ? tabela(["Operação", "Trabalhos", "Falhas", "Duração média"], r.operacoes.map((o) =>
      el("tr", {}, td(nomeOperacao(o.operacao)), num(o.trabalhos), num(o.falhas), td(duracao(o.media_s), { class: "numero" }))),
    { legenda: "Uso por operação", numericas: [1, 2, 3] }) : vazio("Nenhum trabalho no período.", "lista")));
}

const PAPEL_NO = { web: "Web", trabalhador: "Fila", "web+trabalhador": "Web e fila" };

/** Servidores do conjunto (ADR 60): cada processo web ou de fila registrado no banco e o resultado das conferências. */
const ESTADO_TOKEN = { pronto: "Pronto", token_ausente: "Token ausente", varios_tokens: "Vários tokens", pin_incorreto: "PIN recusado",
  pin_em_risco: "Contador do PIN baixo", sem_pin: "PIN não gravado", sem_estado: "Estado sem gravação", sem_biblioteca: "Biblioteca não carregou", erro: "Erro", desligado: "Desligado", indisponivel: "Serviço fora do ar" };

/** Token A3 ligado ao servidor (SIG-06): o que está no token, o cadastro de cada certificado com o titular e a liberação do PIN. */
async function paginaToken(barra, conteudo) {
  const carregar = () => paginaToken(barra, conteudo);
  barraTitulo(barra, "Token A3 do servidor", botao("Atualizar", { icone: "atualizar", classe: "secundario", onclick: carregar }));
  let r, us = { usuarios: [] };
  try { r = await api("GET", "/api/v1/admin/token"); } catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  try { us = await api("GET", "/api/v1/usuarios"); } catch { /* sem lista de contas: o cadastro fica indisponível */ }
  if (estado.secao !== "admin" || subpagina.admin !== "token") return;
  const a = r.assinador;
  const situacao = el("dl", { class: "lista-dados larga" }, el("dt", { texto: "Situação" }), el("dd", { texto: ESTADO_TOKEN[a.estado] || a.estado }),
    el("dt", { texto: "Detalhe" }), el("dd", { texto: a.mensagem || "" }));
  const extra = [];
  if (a.estado === "pin_em_risco" || a.estado === "pin_incorreto") {
    extra.push(el("p", { class: "ajuda", texto: "O serviço não tenta o PIN de novo sozinho, para não bloquear o token. Confira o arquivo do PIN no servidor (segredo token_pin). Com o contador baixo, libere uma única tentativa depois de conferir." }),
      botao("Liberar uma tentativa", { icone: "cadeado", classe: "secundario", onclick: async () => {
        const ok = await confirmarExplicito({ titulo: "Liberar uma tentativa de PIN", perigo: true,
          mensagem: "O serviço vai tentar o PIN que está no arquivo do servidor uma vez. Se ele estiver errado, o token perde mais uma tentativa; quando elas acabam, só o desbloqueio com o PUK (fora desta plataforma) resolve.",
          caixa: "Conferi o PIN no servidor e assumo o risco desta tentativa.", acao: "Liberar" });
        if (!ok) return;
        try { const x = await api("POST", "/api/v1/admin/token/liberar-tentativa", { confirmo_risco: true }); avisar(ESTADO_TOKEN[x.estado] || x.estado, x.estado === "pronto" ? "ok" : "erro"); carregar(); }
        catch (e) { avisar(e.message, "erro"); }
      } }));
  }
  const opcoes = () => el("select", { "aria-label": "Titular" }, el("option", { value: "", texto: "Titular…" }),
    ...(us.usuarios || []).filter((u) => u.ativo !== false).map((u) => el("option", { value: u.id, texto: `${u.nome} (${u.email})` })));
  const linhasToken = (a.certificados || []).map((c) => {
    let acao;
    if (c.cadastrado_id) acao = el("span", { class: "sutil", texto: "Cadastrado" });
    else if (!c.com_chave || c.autoridade) acao = el("span", { class: "sutil", texto: "Sem chave (autoridade ou só guardado)" });
    else if (c.expirado) acao = el("span", { class: "sutil", texto: "Vencido" });
    else {
      const sel = opcoes();
      const apelido = el("input", { type: "text", maxlength: "120", placeholder: "Apelido", "aria-label": "Apelido" });
      acao = el("div", { class: "linha-botoes" }, sel, apelido, botao("Cadastrar", { classe: "secundario pequeno", onclick: async () => {
        if (!sel.value) { avisar("Escolha o titular.", "erro"); return; }
        try { await api("POST", "/api/v1/admin/token/certificados", { sha256: c.sha256, titular_id: sel.value, apelido: apelido.value.trim() }); avisar("Certificado cadastrado. Falta a confirmação.", "ok"); carregar(); }
        catch (e) { avisar(e.message, "erro"); }
      } }));
    }
    return el("tr", {}, td(c.titular), td(c.emissor), td(quando(c.valido_ate)), td(c.algoritmo), el("td", {}, acao));
  });
  const situacaoCad = (c) => c.confirmado ? el("span", { class: "selo selo-normal", texto: "Confirmado" })
    : el("div", {}, el("span", { class: "selo selo-inconclusiva", texto: c.exige_operador ? "Aguarda o operador do servidor" : "Aguarda o titular" }),
      c.exige_operador ? el("details", {}, el("summary", { texto: "Como confirmar" }),
        el("p", { class: "ajuda", texto: "Quem tem acesso ao servidor confere de quem é o certificado e roda:" }),
        el("code", { class: "hash", texto: c.comando_do_operador || "" })) : null);
  const linhasCad = (r.cadastrados || []).map((c) => el("tr", { class: c.no_token ? null : "inativa" },
    td(c.apelido), el("td", {}, el("div", { texto: c.titular_conta ? c.titular_conta.nome : c.titular }), el("div", { class: "ajuda", texto: c.organizacao })), el("td", {}, situacaoCad(c)), td((c.autorizados || []).map((x) => x.nome).join(", ") || "Só o titular"),
    td(c.usado_em ? quando(c.usado_em) : "Nunca"), td(c.no_token ? "Sim" : "Não"),
    el("td", {}, botao("Tirar", { classe: "fantasma pequeno perigo-texto", "aria-label": `Tirar do cadastro: ${c.apelido}`, titulo: "Tirar do cadastro", onclick: async () => {
      const ok = await confirmarExplicito({ titulo: "Tirar certificado do cadastro", perigo: true,
        mensagem: `Ninguém mais assina com “${c.apelido}” pela plataforma e as autorizações são revogadas. O token não muda; assinaturas já feitas continuam nos arquivos.`,
        caixa: "Confirmo.", acao: "Tirar do cadastro" });
      if (!ok) return;
      try { await api("DELETE", "/api/v1/admin/token/certificados/" + c.id); avisar("Certificado tirado do cadastro.", "ok"); carregar(); } catch (e) { avisar(e.message, "erro"); }
    } }))));
  pagina(conteudo,
    el("div", { class: "alerta alerta-aviso" }, el("div", { class: "alerta-titulo" }, icone("info", 16), el("strong", { texto: "Importante" })), el("p", { texto: r.aviso })),
    cartao("Serviço do token", situacao, ...extra),
    cartao("Certificados no token", linhasToken.length ? tabela(["Titular", "Emissor", "Válido até", "Chave", "Cadastro"], linhasToken, { legenda: "Certificados no token" })
      : vazio("Nenhum certificado lido do token agora.", "certificado"),
    el("p", { class: "ajuda", texto: "O cadastro é uma proposta: só vale depois que o titular confere e confirma, em Conta → Certificados. É ele quem autoriza outras pessoas; a administração não autoriza ninguém em nome dele. Se o titular for você, ou se o certificado já esteve em nome de outra conta, a confirmação é de quem opera o servidor. Titular de outra organização: cadastre pela API (POST /api/v1/admin/token/certificados)." })),
    cartao("Cadastrados", linhasCad.length ? tabela(["Apelido", "Titular", "Situação", "Autorizados", "Último uso", "No token", ""], linhasCad, { legenda: "Certificados cadastrados" })
      : vazio("Nenhum certificado cadastrado.", "certificado")));
}

async function paginaServidores(barra, conteudo) {
  const carregar = () => paginaServidores(barra, conteudo);
  barraTitulo(barra, "Servidores", botao("Atualizar", { icone: "atualizar", classe: "secundario", onclick: carregar }));
  let r;
  try { r = await api("GET", "/api/v1/admin/servidores"); }
  catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  if (estado.secao !== "admin" || subpagina.admin !== "servidores") return; // trocou de página enquanto carregava
  const fora = (n) => (n.problemas || []).some((p) => p.nivel === "erro");
  const situacao = (n) => n.estado === "encerrado" ? "Encerrado" : n.estado === "sem_sinal" ? "Sem sinal" : fora(n) ? "Fora do conjunto" : "No ar";
  const ativos = r.servidores.filter((n) => n.estado === "ativo");
  const resumo = el("dl", { class: "lista-dados larga" });
  for (const [k, v] of [["No ar", ativos.filter((n) => !fora(n)).length], ["Fora do conjunto", ativos.filter(fora).length],
    ["Sem sinal", r.servidores.filter((n) => n.estado === "sem_sinal").length],
    ["Máquinas", new Set(ativos.map((n) => n.servidor)).size], ["Chave primária do conjunto", r.primaria_conjunto || "a do primeiro servidor"]])
    resumo.append(el("dt", { texto: k }), el("dd", { texto: String(v) }));
  const destino = (a) => !a ? "" : a.tipo === "s3" ? `S3 ${a.balde}/${a.prefixo || ""}` : "Disco local";
  const problemas = (n) => (n.problemas || []).length
    ? el("ul", { class: "lista-problemas" }, ...n.problemas.map((p) => el("li", { class: p.nivel === "erro" ? "erro" : "sutil", texto: `${p.nivel === "erro" ? "Erro" : "Aviso"}: ${p.mensagem}` })))
    : el("span", { class: "sutil", texto: "Nenhum" });
  pagina(conteudo,
    cartao("Conjunto", resumo, el("p", { class: "ajuda", texto: `Cada processo manda um sinal a cada ${r.sinal_s} s. Um servidor com erro sai do balanceamento e não pega trabalho da fila até o problema ser resolvido, sem precisar reiniciar.` })),
    cartao("Processos", r.servidores.length ? tabela(["Servidor", "Papel", "Situação", "Último sinal", "Versão", "Chave primária", "Objetos", "Problemas"],
      r.servidores.map((n) => el("tr", { class: n.estado === "ativo" ? null : "inativa" },
        el("td", {}, el("span", { texto: n.servidor }), el("span", { class: "sutil bloco", texto: n.processo + (n.id === r.este ? " (este)" : "") })),
        td(PAPEL_NO[n.papel] || n.papel), td(situacao(n)), td(n.idade_s < 120 ? `há ${n.idade_s} s` : quando(n.visto_em)), td(n.versao),
        td(n.primaria), td(destino(n.armazenamento)), el("td", {}, problemas(n)))),
      { legenda: "Processos registrados no conjunto" }) : vazio("Nenhum processo registrado.", "servidor"),
    el("p", { class: "ajuda", texto: "As chaves aparecem só pelo nome; o conteúdo delas nunca sai do servidor. Para acrescentar um servidor, siga a seção “Vários servidores” do guia de instalação." })));
}

/** Políticas obrigatórias (AUT-03): valem para todas as contas e são aplicadas no servidor. */
async function paginaPoliticas(barra, conteudo) {
  barraTitulo(barra, "Políticas obrigatórias");
  let pol;
  try { pol = await api("GET", "/api/v1/politicas"); }
  catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  const caixas = {};
  const opcao = (chave, ajuda, extra) => {
    const cx = el("input", { type: "checkbox", id: "pol-" + chave, checked: !!pol[chave] });
    caixas[chave] = cx;
    return el("div", { class: "politica" }, el("label", { class: "caixa-confirmacao", for: cx.id }, cx, el("span", { texto: pol.descricoes[chave] })),
      el("p", { class: "ajuda", texto: ajuda }), extra || null);
  };
  const texto = el("input", { type: "text", maxlength: "120", value: pol.saida_marca_dagua_texto, "aria-label": "Texto da marca d'água" });
  const status = el("p", { class: "ajuda", "aria-live": "polite" });
  const salvar = botao("Salvar políticas", { icone: "check", classe: "primario", onclick: async () => {
    salvar.disabled = true; status.textContent = "Salvando…";
    const corpo = { saida_marca_dagua_texto: texto.value };
    for (const [k, cx] of Object.entries(caixas)) corpo[k] = cx.checked;
    try { pol = await api("PUT", "/api/v1/politicas", corpo); status.textContent = "Políticas salvas. Valem a partir de agora, para todas as contas."; avisar("Políticas salvas.", "ok"); }
    catch (e) { status.textContent = e.message; }
    salvar.disabled = false;
  } });
  pagina(conteudo,
    cartao("Na entrada",
      el("p", { class: "ajuda", texto: "Valem para tudo o que entra: envio pela tela ou pela API, conversões, celular, Nextcloud, Google Drive e Microsoft." }),
      opcao("entrada_verificar_tarjas", pol.verificacao_disponivel
        ? "Cada arquivo novo (e cada nova versão enviada) ganha uma verificação de tarjas na fila, em nome de quem enviou. Não altera o arquivo."
        : "O verificador independente está desligado neste servidor; enquanto estiver, esta política não tem efeito."),
      opcao("entrada_recusar_javascript", "PDF com JavaScript não entra. Quem enviou recebe o motivo e pode remover os scripts com a ferramenta “JavaScript do PDF”.")),
    cartao("Na saída externa",
      el("p", { class: "ajuda", texto: "Valem para o que sai da plataforma: links públicos e envios ao Nextcloud, ao Google Drive e ao OneDrive. Downloads de quem já tem acesso não mudam." }),
      opcao("saida_exigir_verificacao", "Só sai a versão verificada “sem indícios” de falha de tarja."),
      opcao("saida_marca_dagua", "A cópia que sai leva este texto como marca d'água em todas as páginas; {data} vira a data do dia. PDF assinado sai sem marca, para não invalidar a assinatura, e a auditoria registra isso.",
        el("label", { class: "campo" }, el("span", { class: "rotulo", texto: "Texto da marca d'água" }), texto))),
    cartao(null, el("p", { class: "ajuda", texto: "Toda alteração fica na auditoria, com o valor anterior e o novo. Nenhuma política dá validade jurídica a um documento." }),
      el("div", { class: "linha-botoes" }, salvar), status));
}

/** Situação do envio de e-mails (ADR 89) e o teste, que vai só para quem está na tela. */
function cartaoEmail(m) {
  if (!m.ligado) return cartao("Notificações por e-mail", el("p", { class: "ajuda", texto: "Desligadas. Para ligar, informe o servidor de e-mail no arquivo .env do servidor e suba a plataforma com o compose.email.yaml. O guia de instalação traz o passo a passo." }));
  const SEGURANCA = { starttls: "STARTTLS", tls: "TLS", nenhuma: "sem cifra" };
  const dl = el("dl", { class: "lista-dados larga" });
  const l = (k, v) => dl.append(el("dt", { texto: k }), el("dd", { texto: v }));
  l("Servidor", `${m.servidor}, porta ${m.porta} (${SEGURANCA[m.seguranca]}${m.com_login ? ", com login" : ", sem login"})`);
  l("Remetente", m.remetente);
  l("Na fila", plural(m.pendentes, "aviso", "avisos"));
  l("Nas últimas 24 horas", `${plural(m.avisos_enviados_24h, "aviso enviado", "avisos enviados")}${m.avisos_perdidos_24h ? `, ${plural(m.avisos_perdidos_24h, "perdido", "perdidos")} depois de várias tentativas` : ""}`);
  l("Último envio", m.ultimo_envio ? quando(m.ultimo_envio) : "nenhum");
  if (m.ultima_falha) l("Última falha", `${quando(m.ultima_falha.em)}: ${m.ultima_falha.mensagem}`);
  const status = el("p", { class: "ajuda", role: "status" });
  const testar = botao("Enviar e-mail de teste", { icone: "enviar", classe: "secundario", onclick: async () => {
    testar.disabled = true; status.className = "ajuda"; status.textContent = "Enviando…";
    try { const r = await api("POST", "/api/v1/admin/email/teste"); status.textContent = `Enviado para ${r.enviado_para}. Confira também a pasta de spam.`; }
    catch (e) { status.className = "erro"; status.textContent = e.message; }
    testar.disabled = false;
  } });
  return cartao("Notificações por e-mail", dl, el("div", { class: "linha-botoes acoes-cartao" }, testar), status);
}

async function paginaConfiguracoes(barra, conteudo) {
  barraTitulo(barra, "Configurações");
  let c, email;
  try { [c, email] = await Promise.all([api("GET", "/api/v1/configuracoes"), api("GET", "/api/v1/admin/email")]); }
  catch (e) { pagina(conteudo, cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  const ROT = { url_nucleo: "Endereço do núcleo", pdfcraft_modo: "Modo do verificador", max_upload_mb: "Tamanho máximo de envio (MB)",
    timeout_nucleo_s: "Tempo limite do núcleo (s)", timeout_pdfcraft_s: "Tempo limite do verificador (s)", trabalhadores: "Trabalhadores",
    sessao_horas: "Duração da sessão (h)", exigir_verificacao_link: "Exigir verificação para link externo", envio_externo: "Envio externo",
    retencao_resultados_dias: "Guarda de arquivos exportados e relatórios (dias; 0 = sempre)",
    retencao_auditoria_dias: "Retenção da auditoria (dias; 0 = guarda tudo)" };
  const dl = el("dl", { class: "lista-dados larga" });
  for (const [k, v] of Object.entries(c)) if (k !== "observacao") dl.append(el("dt", { texto: app.rotuloChave(k, ROT) }), el("dd", { texto: app.valorLegivel(v) }));
  pagina(conteudo, cartaoEmail(email), await cartaoConsultas({ cartao }, () => paginaConfiguracoes(barra, conteudo)),
    cartao("Configuração em vigor", dl, c.observacao ? el("p", { class: "ajuda", texto: c.observacao }) : null));
}
