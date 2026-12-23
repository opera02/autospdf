// Conferência ICP-Brasil (SIG-07, ADR 84): o cartão de cada assinatura no resultado de "Validar assinaturas" e a página de
// administração das raízes. As frases e os motivos vêm prontos do servidor: tela, API e MCP dizem a mesma coisa.

import { api, avisar, botao, confirmarExplicito, el, plural, quando, RESULTADO_ICP, tamanho, vazio } from "./base.js";
import { icone } from "./icones.js";

const ESTADO_ITEM = { confirmado: ["sim", "check", "Confirmado"], reprovado: ["nao", "fechar", "Reprovado"], nao_conferido: ["pendente", "alerta", "Não conferido"] };

const dia = (iso) => (iso ? new Date(iso).toLocaleDateString("pt-BR", { timeZone: "America/Sao_Paulo" }) : "");

/** O cartão de uma assinatura. `a` traz os campos do núcleo e, em `icp`, a conferência. */
export function cartaoIcp(a, i) {
  const r = a.icp, semCadeia = r.resultado === "govbr" && (r.itens || []).some((x) => x.id === "cadeia" && x.estado !== "confirmado");
  const [rotulo, classe] = semCadeia ? ["gov.br, não conferido", "selo-inconclusiva"] : RESULTADO_ICP[r.resultado] || RESULTADO_ICP.incompleta;
  const nome = (r.titular && r.titular.nome) || a.signatario || a.titular || `Assinatura ${i + 1}`;
  const itens = el("ul", { class: "checagens checagens-icp" }, ...(r.itens || []).map((x) => {
    const [cls, ic, dito] = ESTADO_ITEM[x.estado] || ESTADO_ITEM.nao_conferido;
    return el("li", { class: cls }, icone(ic, 14), el("div", {}, el("strong", { texto: x.nome }), el("span", { class: "sr-only", texto: ` (${dito}): ` }), el("p", { class: "ajuda", texto: x.motivo })));
  }));
  const dl = el("dl", { class: "lista-dados" });
  const t = r.titular || {};
  for (const [k, v] of [["CNPJ", t.cnpj], ["Responsável", t.responsavel], ["CPF", t.cpf], ["Emissor", r.emissor], ["Cadeia", (r.cadeia || []).join(" → ")], ["Motivo", a.motivo], ["Local", a.local],
    ["Algoritmo", a.algoritmo], ["Número de série", a.numero_serie || r.certificado], ["Campo", r.campo]])
    if (v) dl.append(el("dt", { texto: k }), el("dd", { texto: String(v) }));
  return el("section", { class: "cartao-assinatura" + (r.resultado === "com_problema" ? " problema" : "") },
    el("div", { class: "cartao-assinatura-topo" }, icone(r.classe === "carimbo" ? "relogio" : "assinatura", 16), el("strong", { texto: nome, title: nome }), el("span", { class: "selo " + classe, texto: rotulo })),
    el("p", { class: "conclusao-icp", texto: r.conclusao }),
    el("details", { open: r.resultado === "com_problema" || r.resultado === "incompleta" }, el("summary", { texto: "O que foi conferido" }), itens),
    dl.childElementCount ? el("details", {}, el("summary", { texto: "Dados do certificado" }), dl) : null);
}

/** O aviso do relatório. O endereço do VALIDAR vem no texto do servidor e vira link: a tela não abre nada sozinha. */
export function avisoIcp(texto) {
  const url = (texto.match(/\S+validar\.iti\.gov\.br$/) || [])[0];
  if (!url) return el("p", { texto });
  return el("p", {}, texto.slice(0, -url.length), el("a", { href: url, target: "_blank", rel: "noopener noreferrer", texto: "validar.iti.gov.br" }));
}

// ------------------------------------------------------------------ administração
const MUDANCA = { nova: ["Nova", "selo-inconclusiva"], revogada: ["Revogada pelo ITI", "selo-indicios"], sem_mudanca: ["Já guardada", "selo-normal"] };
const CADEIA = { icp: "ICP-Brasil", govbr: "gov.br" };

/** Raízes, listas de revogados e a busca pela internet. `t` são as peças de paineis.js. */
export async function paginaIcp(barra, conteudo, t) {
  const carregar = () => paginaIcp(barra, conteudo, t);
  t.barraTitulo(barra, "ICP-Brasil", botao("Atualizar", { icone: "atualizar", classe: "secundario", onclick: carregar }));
  let r;
  try { r = await api("GET", "/api/v1/admin/icp"); } catch (e) { t.pagina(conteudo, t.cartao(null, el("p", { class: "erro", texto: e.message }))); return; }
  if (!t.aberta()) return;
  const agir = async (b, chamar, feito) => {
    b.disabled = true;
    try { await chamar(); avisar(feito, "ok"); carregar(); } catch (e) { avisar(e.message, "erro"); b.disabled = false; }
  };
  t.pagina(conteudo,
    r.proposta ? proposta(r.proposta, t, agir) : null,
    raizes(r, t, agir), atualizar(r, t, agir), internet(r.internet, t, agir), listas(r, t, agir));
}

function proposta(p, t, agir) {
  const novas = p.raizes.filter((x) => x.mudanca === "nova");
  const linhas = p.raizes.map((x) => {
    const [rotulo, classe] = MUDANCA[x.mudanca];
    const id = "raiz-" + x.sha256.slice(0, 16);
    const nome = x.mudanca === "nova"
      ? el("label", { class: "caixa", for: id }, el("input", { type: "checkbox", id, value: x.sha256 }), el("strong", { texto: x.nome }))
      : el("strong", { texto: x.nome });
    return el("li", {}, el("div", { class: "proposta-raiz" }, nome, el("span", { class: "selo " + classe, texto: rotulo })),
      el("p", { class: "ajuda", texto: `Vale de ${dia(x.valida_de)} a ${dia(x.valida_ate)}${x.vencida ? " (vencida: só para assinaturas daquele período)" : ""}.${x.motivo ? ` Foi ${x.motivo}: fica guardada sem confiança.` : ""}` }),
      x.mudanca === "nova" ? el("details", {}, el("summary", { texto: "Impressão digital" }), el("p", { class: "ajuda", texto: "SHA-256" }), el("code", { class: "hash", texto: x.sha256 }), el("p", { class: "ajuda", texto: "SHA-512" }), el("code", { class: "hash", texto: x.sha512 })) : null);
  });
  const lista = el("ul", { class: "lista-proposta" }, ...linhas);
  const marcadas = () => [...lista.querySelectorAll("input:checked")].map((x) => x.value);
  const aceitar = botao("Aceitar o que está marcado", { icone: "check", classe: "primario", onclick: async () => {
    const quais = marcadas();
    if (!quais.length && !p.autoridades_novas) { avisar("Marque ao menos uma raiz.", "erro"); return; }
    const ok = await confirmarExplicito({ titulo: "Aceitar raízes", acao: "Aceitar", caixa: "Conferi a origem e quero confiar nestas raízes.",
      mensagem: quais.length ? `A plataforma passa a confiar em ${plural(quais.length, "raiz nova", "raízes novas")}. Assinaturas que cheguem a ela${quais.length > 1 ? "s" : ""} serão mostradas como ${CADEIA[p.cadeia]}.`
        : "Nenhuma raiz nova foi marcada. Entram só as autoridades que chegam às raízes já guardadas." });
    if (ok) agir(aceitar, () => api("POST", `/api/v1/admin/icp/propostas/${p.id}/aceitar`, { raizes: quais }), "Raízes atualizadas.");
  } });
  const recusar = botao("Recusar", { classe: "secundario", onclick: () => agir(recusar, () => api("POST", `/api/v1/admin/icp/propostas/${p.id}/recusar`, {}), "Proposta recusada. Nada mudou.") });
  const fora = p.fora_do_pacote || [];
  return t.cartao("Atualização à espera da sua decisão",
    el("p", { texto: `Pacote ${p.origem === "internet" ? "buscado no site do ITI" : "enviado por arquivo"} em ${quando(p.criada_em)}, cadeia ${CADEIA[p.cadeia]}. Nada passa a valer até você aceitar.` }),
    el("p", { class: "ajuda", texto: p.sha512_conferido ? "O SHA-512 do pacote confere com o informado." : "O SHA-512 deste pacote não foi conferido. Compare a impressão digital da raiz com a publicada antes de aceitar." }),
    novas.length ? null : el("p", { texto: "Não há raiz nova neste pacote." }), lista,
    el("p", { class: "ajuda", texto: `${plural(p.autoridades_novas, "autoridade nova", "autoridades novas")}, sem confiança própria: só ajudam a montar o caminho até a raiz.` }),
    deFora(p),
    fora.length ? el("p", { class: "ajuda", texto: `Guardadas aqui e ausentes do pacote: ${fora.map((x) => x.nome + (x.vencida ? " (vencida)" : "")).join(", ")}. Elas continuam valendo; se o ITI revogou alguma, retire a confiança abaixo.` }) : null,
    el("div", { class: "linha-botoes acoes-proposta" }, aceitar, recusar));
}

// O que veio no pacote e não entra, para ninguém pensar que entrou.
function deFora(p) {
  const nao = p.nao_conferidas || [];
  const resto = [p.autoridades_sem_raiz ? `${plural(p.autoridades_sem_raiz, "autoridade ficou de fora, porque a raiz dela não está", "autoridades ficaram de fora, porque a raiz delas não está")} entre as que podem ser conferidas` : "",
    p.ilegiveis ? `${plural(p.ilegiveis, "arquivo não pôde ser lido", "arquivos não puderam ser lidos")}` : ""].filter(Boolean).join("; ");
  if (!nao.length && !resto) return null;
  return el("div", {}, nao.length ? el("p", { class: "ajuda", texto: "Raízes do pacote que esta versão não confere. Assinaturas que cheguem a elas saem como não conferidas:" }) : null,
    nao.length ? el("ul", { class: "ajuda" }, ...nao.map((x) => el("li", { texto: `${x.nome}: ${x.motivo} (${x.vencida ? "vencida" : "vale até"} ${x.vencida ? "em " : ""}${dia(x.valida_ate)})` }))) : null,
    resto ? el("p", { class: "ajuda", texto: resto.charAt(0).toUpperCase() + resto.slice(1) + "." }) : null);
}

function raizes(r, t, agir) {
  const linhas = r.raizes.map((x) => {
    const selo = x.situacao === "revogada" ? ["Revogada", "selo-indicios"] : x.situacao === "retirada" ? ["Sem confiança", "selo-inconclusiva"] : x.vencida ? ["Vencida", "selo-normal"] : ["Em uso", "selo-sem_indicios"];
    const retirar = x.situacao === "confiavel";
    const b = x.situacao === "revogada" ? null : botao(retirar ? "Retirar" : "Devolver", { classe: "fantasma pequeno" + (retirar ? " perigo-texto" : ""), "aria-label": `${retirar ? "Retirar" : "Devolver"} a confiança: ${x.nome}`, onclick: async () => {
      const ok = await confirmarExplicito({ titulo: retirar ? "Retirar a confiança" : "Devolver a confiança", perigo: retirar, caixa: "Confirmo.", acao: retirar ? "Retirar" : "Devolver",
        mensagem: retirar ? `Assinaturas que chegam a “${x.nome}” deixam de ser confirmadas nesta instalação.` : `A plataforma volta a confiar em “${x.nome}”.` });
      if (ok) agir(b, () => api("POST", `/api/v1/admin/icp/raizes/${x.id}/situacao`, { situacao: retirar ? "retirada" : "confiavel" }), retirar ? "Confiança retirada." : "Confiança devolvida.");
    } });
    return el("tr", {}, el("td", {}, el("div", {}, x.nome, el("span", { class: "sutil bloco", texto: CADEIA[x.cadeia] + (x.motivo ? `, ${x.motivo}` : "") }))), t.td(`${dia(x.valida_de)} a ${dia(x.valida_ate)}`),
      el("td", {}, el("span", { class: "selo " + selo[1], texto: selo[0] })), el("td", {}, b));
  });
  return t.cartao("Raízes de confiança", linhas.length ? t.tabela(["Raiz", "Validade", "Situação", ""], linhas, { legenda: "Raízes guardadas nesta instalação" })
    : vazio("Nenhuma raiz guardada. Sem elas, nenhuma assinatura é confirmada como ICP-Brasil.", "certificado"),
  el("p", { class: "ajuda", texto: `${plural(r.autoridades, "autoridade intermediária guardada", "autoridades intermediárias guardadas")}. As raízes vencidas ficam porque conferem assinaturas daquele período.` }));
}

function campoArquivo(id, rotulo, aceita) {
  const entrada = el("input", { type: "file", id, accept: aceita, required: true });
  return [entrada, el("label", { class: "campo", for: id }, el("span", { class: "rotulo", texto: rotulo }), entrada)];
}

function atualizar(r, t, agir) {
  const [arquivo, campo] = campoArquivo("icp-pacote", "Pacote de certificados (.zip, .p7b, .crt ou .cer)", ".zip,.p7b,.p7c,.crt,.cer,.pem,.der");
  const sha = el("input", { type: "text", id: "icp-sha512", maxlength: "1000", autocomplete: "off", spellcheck: "false" });
  const cadeia = el("select", { id: "icp-cadeia" }, el("option", { value: "icp", texto: "ICP-Brasil" }), el("option", { value: "govbr", texto: "gov.br" }));
  const erro = el("p", { class: "erro", role: "alert" });
  const enviar = botao("Conferir o pacote", { icone: "enviar", classe: "primario", tipo: "submit" });
  const form = el("form", { class: "formulario", novalidate: true }, campo,
    el("div", { class: "linha-campos" }, el("label", { class: "campo", for: sha.id }, el("span", { class: "rotulo", texto: "SHA-512 publicado pelo ITI" }), sha),
      el("label", { class: "campo", for: cadeia.id }, el("span", { class: "rotulo", texto: "Cadeia" }), cadeia)),
    el("p", { class: "ajuda", texto: "O ITI publica o pacote e o SHA-512 no repositório da AC Raiz. Cole o conteúdo do arquivo de hash. No gov.br, se não houver hash publicado, deixe em branco e confira a impressão digital da raiz antes de aceitar." }), erro, enviar);
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    erro.textContent = "";
    if (!arquivo.files[0]) { erro.textContent = "Escolha o arquivo do pacote."; arquivo.focus(); return; }
    if (cadeia.value === "icp" && !sha.value.trim()) { erro.textContent = "Cole o SHA-512 publicado."; sha.focus(); return; }
    const dados = new FormData();
    dados.append("arquivo", arquivo.files[0]); dados.append("sha512", sha.value.trim()); dados.append("cadeia", cadeia.value);
    agir(enviar, () => api("POST", "/api/v1/admin/icp/propostas", dados), "Pacote conferido. Veja a proposta no alto da página.");
  });
  const buscar = (pacote, rotulo) => { const b = botao(rotulo, { icone: "baixar", classe: "secundario", desativado: !r.internet.ligada, onclick: () => agir(b, () => api("POST", "/api/v1/admin/icp/propostas/buscar", { pacote }), "Pacote conferido. Veja a proposta no alto da página.") }); return b; };
  return t.cartao("Atualizar as raízes", el("p", { class: "ajuda", texto: "O pacote conferido vira uma proposta: você vê o que mudaria e decide." }), form,
    el("h3", { texto: "Pela internet" }), el("div", { class: "linha-botoes" }, buscar("vigente", "Buscar cadeias vigentes"), buscar("completa", "Buscar também as vencidas")),
    r.internet.ligada ? null : el("p", { class: "ajuda", texto: "Disponível com a busca pela internet ligada." }));
}

function internet(n, t, agir) {
  const b = botao(n.ligada ? "Desligar a busca" : "Ligar a busca", { icone: "nuvem", classe: "secundario", desativado: !n.instalada && !n.ligada, onclick: async () => {
    if (!n.ligada && !await confirmarExplicito({ titulo: "Ligar a busca pela internet", acao: "Ligar", caixa: "Quero ligar a busca.",
      mensagem: "Ao validar assinaturas, o servidor passa a buscar as listas de revogados nos endereços das autoridades. Nada do documento é enviado. A autoridade vê o endereço IP deste servidor e, só quando não há lista e o certificado indica consulta direta (OCSP), o número de série do certificado." })) return;
    agir(b, () => api("POST", "/api/v1/admin/icp/configuracao", { internet: !n.ligada }), n.ligada ? "Busca desligada." : "Busca ligada.");
  } });
  const situacao = !n.instalada ? "Serviço não instalado" : !n.disponivel ? "Serviço fora do ar" : n.ligada ? "Ligada" : "Desligada";
  return t.cartao("Busca pela internet", el("dl", { class: "lista-dados larga" }, el("dt", { texto: "Situação" }), el("dd", { texto: situacao })),
    el("p", { class: "ajuda", texto: n.instalada ? "Sem a busca, a revogação só é conferida com as listas que vierem no documento ou que você importar abaixo." : "Para instalar, siga a seção “Internet da conferência ICP-Brasil” do guia de instalação. Sem ela, importe as listas por arquivo." }),
    n.enderecos.length ? el("details", {}, el("summary", { texto: `Endereços liberados (${n.enderecos.length})` }), el("ul", { class: "lista-enderecos" }, ...n.enderecos.map((x) => el("li", { texto: x })))) : null, b);
}

function listas(r, t, agir) {
  const [arquivo, campo] = campoArquivo("icp-lcr", "Lista de revogados (.crl)", ".crl,.pem,.der");
  const erro = el("p", { class: "erro", role: "alert" });
  const enviar = botao("Importar lista", { icone: "enviar", classe: "secundario", tipo: "submit" });
  const form = el("form", { class: "formulario", novalidate: true }, campo, erro, enviar);
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    erro.textContent = "";
    if (!arquivo.files[0]) { erro.textContent = "Escolha o arquivo da lista."; arquivo.focus(); return; }
    const dados = new FormData();
    dados.append("arquivo", arquivo.files[0]);
    agir(enviar, () => api("POST", "/api/v1/admin/icp/lcrs", dados), "Lista importada.");
  });
  const linhas = r.lcrs.map((x) => {
    const b = botao("Remover", { classe: "fantasma pequeno perigo-texto", "aria-label": `Remover a lista de ${x.emissor}`, onclick: () => agir(b, () => api("DELETE", "/api/v1/admin/icp/lcrs/" + x.id), "Lista removida.") });
    return el("tr", {}, t.td(x.emissor), t.td(quando(x.emitida_em)), el("td", {}, el("div", {}, quando(x.vence_em), x.vencida ? el("span", { class: "sutil bloco", texto: "vencida" }) : null)),
      t.td(x.origem === "internet" ? "Internet" : "Arquivo"), t.td(tamanho(x.tamanho)), el("td", {}, b));
  });
  return t.cartao("Listas de revogados (LCR)", linhas.length ? t.tabela(["Autoridade", "Emitida em", "Vence em", "Origem", "Tamanho", ""], linhas, { legenda: "Listas de revogados guardadas" })
    : vazio("Nenhuma lista guardada.", "lista"),
  el("p", { class: "ajuda", texto: "As buscadas na internet saem ao vencer. As importadas ficam até você remover. Só entra lista assinada por uma autoridade guardada aqui." }), form);
}
