// Revisão de OCR (PDF-21): a leitura de cada página sobre a imagem, com a confiança de cada palavra. A pessoa corrige
// ou remove palavras e aplica. Daqui só saem a posição (página, palavra) e o texto: a geometria vem sempre da releitura
// feita no servidor, que precisa coincidir com a leitura revisada.

import { $, api, app, avisar, botao, dialogo, el, executarOperacao, imagemPreguicosa, operacao, plural, SITUACAO } from "./base.js";
import { icone } from "./icones.js";
import { infoPaginas } from "./visualizador.js";

const A4 = [595.28, 841.89];
const MAX_TEXTO = 200;
const FAIXA = { alta: "confiança alta", media: "confiança média", baixa: "confiança baixa, confira", desconhecida: "confiança desconhecida, confira" };
const ZOOM = [["1", "Página inteira"], ["1.5", "Ampliar 150%"], ["2", "Ampliar 200%"]];
// Alterações por leitura: sobrevivem a fechar e reabrir a revisão (não a recarregar a página). Chave "página:palavra".
const edicoes = new Map();
// Leituras já aplicadas: a revisão fica só para consulta (para revisar de novo, leia a versão nova).
const aplicadas = new Set();

const chave = (pagina, palavra) => `${pagina}:${palavra}`;
const porcento = (c) => (c == null ? "—" : `${Math.round(c)}%`);

async function abrirRevisaoOcr(t) {
  let rel;
  try { rel = await api("GET", `/api/v1/trabalhos/${t.id}/relatorio`); }
  catch (e) { avisar(e.message, "erro"); return; }
  const paginas = (rel.paginas || []).filter((p) => !p.pulada);
  if (!paginas.length) { avisar("Nenhuma página foi lida nesta revisão.", "erro"); return; }
  const info = await infoPaginas({ id: rel.versao_id, paginas: null });
  if (!edicoes.has(t.id)) edicoes.set(t.id, new Map());
  const mudancas = edicoes.get(t.id);
  const puladas = (rel.paginas || []).filter((p) => p.pulada);

  let atual = 0;          // índice em `paginas`
  let selecionada = 0;    // palavra selecionada na página atual (1 em diante; 0 = nenhuma)
  let soSuspeitas = false;
  let zoom = "1";
  let ocupado = false;
  let aplicada = aplicadas.has(t.id);

  await dialogo("Revisar texto reconhecido", (corpo) => {
    corpo.closest("dialog").classList.add("dialogo-revisao");
    const rotuloPagina = el("span", { class: "revisao-posicao", "aria-live": "polite" });
    const anterior = botao("Página anterior", { icone: "esquerda", soIcone: true, classe: "fantasma pequeno", onclick: () => irPara(atual - 1) });
    const proxima = botao("Próxima página", { icone: "direita", soIcone: true, classe: "fantasma pequeno", onclick: () => irPara(atual + 1) });
    const filtro = el("input", { type: "checkbox", id: "ocr-so-suspeitas" });
    filtro.addEventListener("change", () => { soSuspeitas = filtro.checked; desenharPalavras(); });
    const escolhaZoom = el("select", { "aria-label": "Tamanho da página" }, ...ZOOM.map(([v, r]) => el("option", { value: v, texto: r })));
    escolhaZoom.addEventListener("change", () => { zoom = escolhaZoom.value; aplicarZoom(); });
    const barra = el("div", { class: "revisao-barra" },
      anterior, rotuloPagina, proxima,
      botao("Próxima suspeita", { icone: "alerta", classe: "secundario pequeno", onclick: proximaSuspeita }),
      el("label", { class: "revisao-filtro", for: filtro.id }, filtro, el("span", { texto: "Só as suspeitas" })),
      escolhaZoom);
    const legenda = el("p", { class: "legenda-ocr" },
      ...[["alta", "Alta (90% ou mais)"], ["media", "Média (70% a 89%)"], ["baixa", "Baixa (menos de 70%): confira"], ["alterada", "Corrigida"], ["removida", "Removida"]]
        .map(([c, r]) => el("span", {}, el("span", { class: `amostra caixa-ocr ${c === "alterada" || c === "removida" ? c : "faixa-" + c}`, "aria-hidden": "true" }), el("span", { texto: r }))));
    const areaPagina = el("div", { class: "revisao-pagina" });
    const listaPalavras = el("div", { class: "revisao-palavras", role: "list", "aria-label": "Palavras reconhecidas na página" });
    const contador = el("span", { class: "revisao-contador", "aria-live": "polite" });
    const descartar = botao("Descartar alterações", { classe: "fantasma pequeno", onclick: () => { mudancas.clear(); desenharPagina(); } });
    const aplicarBotao = botao("Aplicar revisão", { icone: "check", classe: "primario", onclick: () => aplicar(false) });
    const execucao = el("div", { class: "revisao-execucao", "aria-live": "polite" });
    const avisoPuladas = puladas.length ? el("p", { class: "ajuda", texto: `${plural(puladas.length, "página ficou", "páginas ficaram")} de fora `
      + `(${puladas.map((p) => `${p.pagina}: ${p.pulada}`).join("; ")}).` }) : null;
    corpo.append(el("div", { class: "revisao-ocr" },
      el("p", { class: "ajuda", texto: "Confira as palavras sobre a imagem e corrija o que foi mal lido. Nada é gravado até você aplicar; "
        + "a camada de texto fica invisível, atrás da imagem, e o original continua preservado." }),
      avisoPuladas, barra, legenda,
      el("div", { class: "revisao-area" }, areaPagina, listaPalavras),
      el("div", { class: "revisao-rodape" }, contador, el("div", { class: "linha-botoes" }, descartar, aplicarBotao)),
      execucao));

    function irPara(i) {
      if (i < 0 || i >= paginas.length) return;
      atual = i; selecionada = 0;
      desenharPagina();
      listaPalavras.scrollTop = 0;
    }

    function estadoDa(n) {
      const k = chave(paginas[atual].pagina, n);
      return mudancas.has(k) ? (mudancas.get(k) === "" ? "removida" : "alterada") : "";
    }

    function atualizarContador() {
      const n = mudancas.size;
      const removidas = [...mudancas.values()].filter((v) => v === "").length;
      const feitas = `${plural(n - removidas, "palavra corrigida", "palavras corrigidas")}, ${plural(removidas, "removida", "removidas")}`;
      contador.textContent = aplicada ? `Revisão aplicada (${feitas}). Para revisar de novo, leia a versão nova.`
        : n ? `${feitas}.` : "Nenhuma alteração: aplicar grava o texto como foi lido.";
      descartar.disabled = !n || ocupado || aplicada;
      aplicarBotao.disabled = ocupado || aplicada;
      aplicarBotao.querySelector("span").textContent = aplicada ? "Revisão aplicada" : n ? `Aplicar revisão (${n})` : "Gravar texto como foi lido";
    }

    function desenharPagina() {
      const p = paginas[atual];
      rotuloPagina.textContent = `Página ${p.pagina} (${atual + 1} de ${paginas.length} lidas) · ${plural(p.palavras.length, "palavra", "palavras")}`;
      anterior.disabled = atual === 0; proxima.disabled = atual === paginas.length - 1;
      const tam = (info.tamanhos && info.tamanhos[p.pagina - 1]) || A4;
      const caixa = el("div", { class: "pagina-caixa" });
      caixa.style.aspectRatio = `${tam[0]} / ${tam[1]}`;
      caixa.append(imagemPreguicosa(`/api/v1/versoes/${rel.versao_id}/paginas/${p.pagina}/miniatura?largura=1200`, `Página ${p.pagina}`, "pagina-img"));
      const camada = el("div", { class: "camada" });
      p.palavras.forEach((w, i) => {
        const [x, y, l, a] = w.caixa;
        const b = el("button", { type: "button", tabindex: "-1", "aria-hidden": "true", class: `caixa-ocr faixa-${w.faixa}`, dados: { n: String(i + 1) },
          title: `${w.texto} (${porcento(w.confianca)})`, onclick: () => selecionar(i + 1, true) });
        b.style.left = `${(x / tam[0]) * 100}%`; b.style.top = `${(y / tam[1]) * 100}%`;
        b.style.width = `${(l / tam[0]) * 100}%`; b.style.height = `${(a / tam[1]) * 100}%`;
        camada.append(b);
      });
      caixa.append(camada);
      areaPagina.replaceChildren(caixa);
      aplicarZoom();
      desenharPalavras();
    }

    function aplicarZoom() {
      const caixa = areaPagina.querySelector(".pagina-caixa");
      if (caixa) caixa.style.width = `${Number(zoom) * 100}%`;
    }

    function desenharPalavras() {
      const p = paginas[atual];
      const linhas = [];
      p.palavras.forEach((w, i) => {
        const n = i + 1;
        if (soSuspeitas && !w.suspeita) return;
        const k = chave(p.pagina, n);
        const campo = el("input", { type: "text", maxlength: String(MAX_TEXTO), spellcheck: "false", autocomplete: "off",
          "aria-label": `Palavra ${n}, ${FAIXA[w.faixa] || w.faixa} (${porcento(w.confianca)})` });
        campo.value = mudancas.has(k) && mudancas.get(k) !== "" ? mudancas.get(k) : w.texto;
        campo.disabled = aplicada || mudancas.get(k) === "";
        campo.addEventListener("focus", () => selecionar(n, false));
        campo.addEventListener("input", () => {
          const v = campo.value.trim();  // vazio = remover a palavra (como o botão ao lado)
          if (v === w.texto) mudancas.delete(k); else mudancas.set(k, v);
          marcar(n);
        });
        campo.addEventListener("keydown", (ev) => {
          if (ev.key !== "Enter") return;
          ev.preventDefault();
          const campos = [...listaPalavras.querySelectorAll("input:not(:disabled)")];
          const seguinte = campos[campos.indexOf(campo) + 1];
          if (seguinte) seguinte.focus();
        });
        const remover = botao(mudancas.get(k) === "" ? "Restaurar palavra" : "Remover palavra", {
          icone: mudancas.get(k) === "" ? "voltar" : "lixeira", soIcone: true, classe: "fantasma mini", desativado: aplicada,
          onclick: () => {
            if (mudancas.get(k) === "") mudancas.delete(k); else mudancas.set(k, "");
            desenharPalavras();
            const linha = listaPalavras.querySelector(`[data-n="${n}"]`);
            if (linha) linha.querySelector("button").focus();
          } });
        linhas.push(el("div", { role: "listitem", class: `palavra-ocr faixa-${w.faixa}${w.suspeita ? " suspeita" : ""}`, dados: { n: String(n) } },
          el("span", { class: "palavra-num", texto: String(n) }), campo,
          el("span", { class: "palavra-conf", texto: porcento(w.confianca), title: FAIXA[w.faixa] || "" }),
          remover));
      });
      listaPalavras.replaceChildren(...(linhas.length ? linhas : [el("p", { class: "sutil", texto: soSuspeitas ? "Nenhuma palavra suspeita nesta página." : "Nenhuma palavra lida nesta página." })]));
      for (let n = 1; n <= p.palavras.length; n++) marcar(n);
      if (selecionada) selecionar(selecionada, false);
    }

    function marcar(n) {
      const estado = estadoDa(n);
      const linha = listaPalavras.querySelector(`[data-n="${n}"]`);
      const caixa = areaPagina.querySelector(`.caixa-ocr[data-n="${n}"]`);
      for (const x of [linha, caixa]) if (x) { x.classList.toggle("alterada", estado === "alterada"); x.classList.toggle("removida", estado === "removida"); }
      atualizarContador();
    }

    function selecionar(n, focar) {
      selecionada = n;
      for (const x of corpo.querySelectorAll(".selecionada")) x.classList.remove("selecionada");
      const linha = listaPalavras.querySelector(`[data-n="${n}"]`);
      const caixa = areaPagina.querySelector(`.caixa-ocr[data-n="${n}"]`);
      if (caixa) { caixa.classList.add("selecionada"); caixa.scrollIntoView({ block: "nearest", inline: "nearest" }); }
      if (linha) {
        linha.classList.add("selecionada");
        linha.scrollIntoView({ block: "nearest" });
        if (focar) { const campo = linha.querySelector("input"); if (campo && !campo.disabled) campo.focus(); }
      }
    }

    function proximaSuspeita() {
      for (let passo = 0; passo <= paginas.length; passo++) {
        const i = (atual + passo) % paginas.length;
        const inicio = passo === 0 ? selecionada : 0;
        const w = paginas[i].palavras.findIndex((x, j) => j + 1 > inicio && x.suspeita);
        if (w >= 0) {
          if (i !== atual) irPara(i);
          selecionar(w + 1, true);
          return;
        }
      }
      avisar("Não há palavras suspeitas nesta revisão.", "ok");
    }

    async function aplicar(confirmado) {
      if (ocupado) return;
      ocupado = true; atualizarContador();
      const correcoes = [...mudancas].map(([k, texto]) => { const [pagina, palavra] = k.split(":").map(Number); return { pagina, palavra, texto }; });
      const parametros = { leitura: t.id, correcoes };
      if (confirmado) parametros.confirmar_alteracao_assinado = true;
      const andamento = (texto) => execucao.replaceChildren(el("div", { class: "progresso" },
        el("div", { class: "progresso-linha" }, el("span", { class: "girando", "aria-hidden": "true" }), el("span", { texto })),
        el("p", { class: "ajuda", texto: "As páginas são lidas de novo para conferir as posições; pode levar alguns minutos." })));
      andamento("Enviando pedido…");
      try {
        const r = await executarOperacao("aplicar_revisao_ocr", parametros, [rel.versao_id], { aoMudar: (x) => andamento((SITUACAO[x.estado] || x.estado) + "…") });
        if (r.estado === "concluido") {
          aplicada = true; aplicadas.add(t.id);
          execucao.replaceChildren(app.resultadoTrabalho ? app.resultadoTrabalho(operacao("aplicar_revisao_ocr"), r) : el("p", { texto: "Revisão aplicada." }));
          await app.carregarArquivos(app.documentosGerados(r));
          app.desenharVista($("#conteudo"));
          app.desenharBarra($("#barra-bancada"));
          desenharPalavras();
        } else erro((r.erro && r.erro.mensagem) || "A revisão não foi aplicada.");
      } catch (e) {
        if (e.codigo === "assinatura_requer_confirmacao") confirmar(e.message);
        else erro(e.message);
      } finally {
        ocupado = false; atualizarContador();
      }
    }

    function erro(mensagem) {
      execucao.replaceChildren(el("div", { class: "alerta alerta-erro", role: "alert" },
        el("div", { class: "alerta-titulo" }, icone("alerta", 16), el("strong", { texto: "A revisão não foi aplicada" })), el("p", { texto: mensagem }),
        el("p", { class: "ajuda", texto: "As suas correções continuam nesta tela." })));
    }

    function confirmar(mensagem) {
      const cx = el("input", { type: "checkbox", id: "ocr-confirma-assinado" });
      const seguir = botao("Aplicar mesmo assim", { classe: "perigo", desativado: true, onclick: () => aplicar(true) });
      cx.addEventListener("change", () => { seguir.disabled = !cx.checked; });
      execucao.replaceChildren(el("div", { class: "alerta alerta-aviso", role: "alert" },
        el("div", { class: "alerta-titulo" }, icone("assinatura", 16), el("strong", { texto: "Arquivo com assinatura digital" })),
        el("p", { texto: mensagem }),
        el("label", { class: "caixa-confirmacao", for: cx.id }, cx,
          el("span", { texto: "Estou ciente de que o resultado não manterá a assinatura digital válida (o original continua preservado)." })),
        el("div", { class: "linha-botoes" }, botao("Cancelar", { classe: "secundario pequeno", onclick: () => execucao.replaceChildren() }), seguir)));
    }

    desenharPagina();
    const primeiraSuspeita = paginas[0].palavras.findIndex((w) => w.suspeita);
    if (primeiraSuspeita >= 0) selecionar(primeiraSuspeita + 1, false);
  }, { largo: true });
}
app.abrirRevisaoOcr = abrirRevisaoOcr;
