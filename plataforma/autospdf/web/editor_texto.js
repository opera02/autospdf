// Editor livre de parágrafos (PDF-32): a página com os parágrafos marcados. Um clique seleciona o parágrafo e o painel
// muda texto, fonte, estilo, tamanho, cor, alinhamento, posição e largura; a prévia sobre a página é aproximada.
// Daqui só saem a página, o número do parágrafo e o que muda: a posição original vem da leitura guardada no servidor,
// e o PdfCraft lê a página de novo antes de editar (se não coincidir com a leitura, nada é gravado).

import { $, api, app, avisar, botao, dialogo, el, executarOperacao, imagemPreguicosa, operacao, plural, SITUACAO } from "./base.js";
import { icone } from "./icones.js";

const TAMANHO = [4, 144];
const LARGURA = [10, 2000];
const DESLOCAMENTO = 2000;
const MAX_TEXTO = 5000;
const FOLGA = 1;
const FONTES = [["", "Manter a fonte"], ["helvetica", "Helvetica (sem serifa)"], ["times", "Times (com serifa)"], ["courier", "Courier (monoespaçada)"]];
const ALINHAMENTOS = [["", "Manter"], ["esquerda", "À esquerda"], ["centro", "Centralizado"], ["direita", "À direita"], ["justificado", "Justificado"]];
const CSS_FONTE = { helvetica: "Helvetica, Arial, sans-serif", times: "'Times New Roman', Times, serif", courier: "'Courier New', Courier, monospace" };
const CSS_ALINHAMENTO = { esquerda: "left", centro: "center", direita: "right", justificado: "justify" };
const ZOOM = [["1", "Página inteira"], ["1.5", "Ampliar 150%"], ["2", "Ampliar 200%"]];
// Alterações por leitura: sobrevivem a fechar e reabrir o editor (não a recarregar a página). Chave "página:parágrafo".
const alteracoesPorLeitura = new Map();
// Leituras já aplicadas: o editor fica só para consulta (para editar de novo, leia a versão nova).
const aplicadas = new Set();

const chave = (pagina, n) => `${pagina}:${n}`;
// Para comparar com o texto lido: espaços repetidos não contam, mas a quebra de linha (Enter) conta como mudança.
const normalizar = (s) => String(s || "").replace(/\r\n?/g, "\n").replace(/[^\S\n]+/g, " ").replace(/ *\n */g, "\n").trim();
const arred = (v) => Math.round(v * 100) / 100;
const familia = (fonte) => (/times/i.test(fonte) ? "times" : /courier/i.test(fonte) ? "courier" : "helvetica");
const deitada = (pg) => pg.rotacao === 90 || pg.rotacao === 270;
const numero = (v) => (v === "" || v == null || !Number.isFinite(Number(v)) ? null : Number(v));

/** Como o parágrafo está na leitura (o estilo vem do nome da fonte; o sublinhado e a cor não são conhecidos). */
function original(pg, par) {
  const [, , w, h] = par.caixa;
  return { fonte: familia(par.fonte), negrito: /bold|black|heavy/i.test(par.fonte), italico: /italic|oblique/i.test(par.fonte),
    sublinhado: false, tamanho: par.tamanho, largura: arred(deitada(pg) ? h : w) };
}

/** O pedido de um parágrafo: só o que mudou em relação à leitura; null se nada mudou. */
function pedidoDe(pg, par, alt) {
  if (!alt) return null;
  const base = { pagina: pg.pagina, paragrafo: par.numero };
  if (alt.apagar || (alt.texto != null && !alt.texto.trim())) return { ...base, texto: "" };
  const o = original(pg, par);
  const e = { ...base };
  if (alt.texto != null && normalizar(alt.texto) !== normalizar(par.texto)) e.texto = alt.texto.replace(/\r\n?/g, "\n").trim();
  if (alt.fonte && alt.fonte !== o.fonte) e.fonte = alt.fonte;
  for (const k of ["negrito", "italico", "sublinhado"]) if (alt[k] != null && alt[k] !== o[k]) e[k] = alt[k];
  if (alt.tamanho != null && Math.abs(alt.tamanho - o.tamanho) >= 0.01) e.tamanho = arred(alt.tamanho);
  if (alt.cor) e.cor = alt.cor.toUpperCase();
  if (alt.alinhamento) e.alinhamento = alt.alinhamento;
  if (alt.dx && Math.abs(alt.dx) >= 0.01) e.dx = arred(alt.dx);
  if (alt.dy && Math.abs(alt.dy) >= 0.01) e.dy = arred(alt.dy);
  if (alt.largura != null && Math.abs(alt.largura - o.largura) >= 0.5) e.largura = arred(alt.largura);
  return Object.keys(e).length > 2 ? e : null;
}

/** Onde o parágrafo fica na tela depois da largura nova e do deslocamento (mesma conta do servidor). */
function areaFinal(pg, par, e) {
  let [x, y, w, h] = par.caixa;
  if (e && e.largura != null) {
    const nova = e.largura;
    if (pg.rotacao === 0) w = nova;
    else if (pg.rotacao === 180) { x = x + w - nova; w = nova; }
    else if (pg.rotacao === 90) h = nova;
    else { y = y + h - nova; h = nova; }
  }
  return [x + ((e && e.dx) || 0), y + ((e && e.dy) || 0), w, h];
}

/** O que impede aplicar este parágrafo ("" se nada). O servidor confere de novo. */
function problemaDe(pg, par, e) {
  if (!e) return "";
  if (e.texto != null && e.texto.length > MAX_TEXTO) return `O texto passa de ${MAX_TEXTO} caracteres.`;
  if (e.tamanho != null && !(e.tamanho >= TAMANHO[0] && e.tamanho <= TAMANHO[1])) return `O tamanho vai de ${TAMANHO[0]} a ${TAMANHO[1]} pontos.`;
  if (e.largura != null && !(e.largura >= LARGURA[0] && e.largura <= LARGURA[1])) return `A largura vai de ${LARGURA[0]} a ${LARGURA[1]} pontos.`;
  if (Math.abs(e.dx || 0) > DESLOCAMENTO || Math.abs(e.dy || 0) > DESLOCAMENTO) return `O deslocamento vai até ${DESLOCAMENTO} pontos para cada lado.`;
  if (e.largura != null && e.largura > (deitada(pg) ? pg.altura : pg.largura) + FOLGA) return "O parágrafo ficaria mais largo que a página.";
  if (e.dx != null || e.dy != null || e.largura != null) {
    const [x, y, w, h] = areaFinal(pg, par, e);
    if (x < -FOLGA || y < -FOLGA || x + w > pg.largura + FOLGA || y + h > pg.altura + FOLGA)
      return "O parágrafo sairia da página. Texto fora da área visível continuaria no arquivo sem aparecer.";
  }
  return "";
}

async function abrirEditorTexto(t) {
  let rel;
  try { rel = await api("GET", `/api/v1/trabalhos/${t.id}/relatorio`); }
  catch (e) { avisar(e.message, "erro"); return; }
  const paginas = rel.paginas || [];
  if (!paginas.length) { avisar("Nenhuma página foi lida nesta edição.", "erro"); return; }
  if (!alteracoesPorLeitura.has(t.id)) alteracoesPorLeitura.set(t.id, new Map());
  const alteracoes = alteracoesPorLeitura.get(t.id);

  let atual = Math.max(0, paginas.findIndex((p) => p.paragrafos.some((x) => !x.recorte)));
  let selecionado = 0;  // número do parágrafo selecionado na página atual (0 = nenhum: mostra a lista)
  let zoom = "1";
  let ocupado = false;
  let aplicada = aplicadas.has(t.id);

  await dialogo("Editar texto do PDF", (corpo, fechar) => {
    corpo.closest("dialog").classList.add("dialogo-revisao");
    const rotuloPagina = el("span", { class: "revisao-posicao", "aria-live": "polite" });
    const anterior = botao("Página anterior", { icone: "esquerda", soIcone: true, classe: "fantasma pequeno", onclick: () => irPara(atual - 1) });
    const proxima = botao("Próxima página", { icone: "direita", soIcone: true, classe: "fantasma pequeno", onclick: () => irPara(atual + 1) });
    const escolhaZoom = el("select", { "aria-label": "Tamanho da página" }, ...ZOOM.map(([v, r]) => el("option", { value: v, texto: r })));
    escolhaZoom.addEventListener("change", () => { zoom = escolhaZoom.value; aplicarZoom(); });
    const barra = el("div", { class: "revisao-barra" }, anterior, rotuloPagina, proxima, escolhaZoom);
    const legenda = el("p", { class: "legenda-ocr" },
      ...[["", "Parágrafo editável"], ["alterado", "Alterado"], ["apagado", "Apagado"], ["recorte", "Não editável (recorte)"]]
        .map(([c, r]) => el("span", {}, el("span", { class: `amostra marca-paragrafo ${c}`, "aria-hidden": "true" }), el("span", { texto: r }))));
    const areaPagina = el("div", { class: "revisao-pagina" });
    const painel = el("div", { class: "editor-painel" });
    const contador = el("span", { class: "revisao-contador", "aria-live": "polite" });
    const descartar = botao("Descartar alterações", { classe: "fantasma pequeno", onclick: () => { alteracoes.clear(); selecionado = 0; desenharPagina(); } });
    const aplicarBotao = botao("Aplicar alterações", { icone: "check", classe: "primario", onclick: () => aplicar(false) });
    const execucao = el("div", { class: "revisao-execucao", "aria-live": "polite" });
    corpo.append(el("div", { class: "revisao-ocr editor-texto" },
      el("p", { class: "ajuda", texto: "Clique num parágrafo da página para editar. Nada é gravado até você aplicar, e o original continua preservado. "
        + "A prévia é aproximada: o texto editado é redesenhado com Helvetica, Times ou Courier." }),
      barra, legenda,
      el("div", { class: "revisao-area" }, areaPagina, painel),
      el("div", { class: "revisao-rodape" }, contador, el("div", { class: "linha-botoes" }, descartar, aplicarBotao)),
      execucao));

    const pg = () => paginas[atual];
    const paragrafo = (n) => pg().paragrafos[n - 1];
    const alteracao = (n) => alteracoes.get(chave(pg().pagina, n));
    const pedidos = () => {
      const lista = [];
      for (const p of paginas) for (const par of p.paragrafos) {
        const e = pedidoDe(p, par, alteracoes.get(chave(p.pagina, par.numero)));
        if (e) lista.push({ p, par, e });
      }
      return lista;
    };

    function alterar(n, mudanca) {
      const k = chave(pg().pagina, n);
      const alt = { ...(alteracoes.get(k) || {}), ...mudanca };
      for (const [c, v] of Object.entries(alt)) if (v == null || v === false && c === "apagar") delete alt[c];
      if (Object.keys(alt).length) alteracoes.set(k, alt); else alteracoes.delete(k);
      atualizarMarca(n);
      atualizarContador();
      if (painel.aoAlterar) painel.aoAlterar();
    }

    function irPara(i) {
      if (i < 0 || i >= paginas.length) return;
      atual = i; selecionado = 0;
      desenharPagina();
    }

    function atualizarContador() {
      const lista = pedidos();
      const apagados = lista.filter(({ e }) => e.texto === "").length;
      const problemas = lista.filter(({ p, par, e }) => problemaDe(p, par, e)).length;
      contador.textContent = aplicada ? "Alterações aplicadas. Para editar de novo, abra o texto da versão nova."
        : !lista.length ? "Nenhuma alteração."
        : [lista.length > apagados ? plural(lista.length - apagados, "parágrafo alterado", "parágrafos alterados") : "",
          apagados ? plural(apagados, lista.length > apagados ? "apagado" : "parágrafo apagado", lista.length > apagados ? "apagados" : "parágrafos apagados") : ""]
          .filter(Boolean).join(", ") + (problemas ? ` · ${plural(problemas, "precisa de ajuste", "precisam de ajuste")}` : "") + ".";
      descartar.disabled = !lista.length || ocupado || aplicada;
      aplicarBotao.disabled = !lista.length || ocupado || aplicada || problemas > 0;
      aplicarBotao.querySelector("span").textContent = aplicada ? "Alterações aplicadas" : lista.length ? `Aplicar alterações (${lista.length})` : "Aplicar alterações";
    }

    // ---------------------------------------------------------------- página
    function desenharPagina() {
      const p = pg();
      const editaveis = p.paragrafos.filter((x) => !x.recorte).length;
      rotuloPagina.textContent = `Página ${p.pagina} (${atual + 1} de ${paginas.length} lidas) · ${plural(editaveis, "parágrafo editável", "parágrafos editáveis")}`;
      anterior.disabled = atual === 0; proxima.disabled = atual === paginas.length - 1;
      const folha = el("div", { class: "pagina-caixa" });
      folha.style.aspectRatio = `${p.largura} / ${p.altura}`;
      folha.append(imagemPreguicosa(`/api/v1/versoes/${rel.versao_id}/paginas/${p.pagina}/miniatura?largura=1200`, `Página ${p.pagina}`, "pagina-img"));
      const camada = el("div", { class: "camada camada-paragrafos" });
      for (const par of p.paragrafos) {
        const origem = el("div", { class: "origem-paragrafo", "aria-hidden": "true", dados: { n: String(par.numero) } });
        posicionar(origem, par.caixa);
        const marca = el("button", { type: "button", tabindex: "-1", "aria-hidden": "true", class: "marca-paragrafo" + (par.recorte ? " recorte" : ""),
          dados: { n: String(par.numero) }, title: par.recorte ? "Desenhado como recorte: não pode ser editado" : par.texto.slice(0, 120) });
        if (!par.recorte) {
          marca.addEventListener("click", () => { if (!marca.dataset.arrastou) selecionar(par.numero); delete marca.dataset.arrastou; });
          habilitarArrasto(marca, par);
        }
        camada.append(origem, marca);
      }
      folha.append(camada);
      new ResizeObserver(() => folha.style.setProperty("--pt", `${folha.clientWidth / p.largura}px`)).observe(folha);
      areaPagina.replaceChildren(folha);
      aplicarZoom();
      for (const par of p.paragrafos) atualizarMarca(par.numero);
      desenharPainel();
      atualizarContador();
    }

    function posicionar(no, [x, y, w, h]) {
      const p = pg();
      no.style.left = `${(x / p.largura) * 100}%`; no.style.top = `${(y / p.altura) * 100}%`;
      no.style.width = `${(w / p.largura) * 100}%`; no.style.minHeight = `${(h / p.altura) * 100}%`;
    }

    function aplicarZoom() {
      const folha = areaPagina.querySelector(".pagina-caixa");
      if (folha) folha.style.width = `${Number(zoom) * 100}%`;
    }

    /** Marca do parágrafo na posição final, com a prévia do texto (só em página sem giro). */
    function atualizarMarca(n) {
      const p = pg();
      const par = paragrafo(n);
      const marca = areaPagina.querySelector(`.marca-paragrafo[data-n="${n}"]`);
      const origem = areaPagina.querySelector(`.origem-paragrafo[data-n="${n}"]`);
      if (!marca || !par) return;
      const alt = alteracao(n);
      const e = pedidoDe(p, par, alt);
      const apagado = !!e && e.texto === "";
      const alterado = !!e && !apagado;
      const movido = alterado && (e.dx != null || e.dy != null || e.largura != null);
      posicionar(marca, apagado ? par.caixa : areaFinal(p, par, e));
      marca.classList.toggle("alterado", alterado);
      marca.classList.toggle("apagado", apagado);
      marca.classList.toggle("selecionado", n === selecionado);
      marca.classList.toggle("com-problema", !!problemaDe(p, par, e));
      origem.classList.toggle("visivel", movido || apagado);
      marca.replaceChildren();
      if (alterado && p.rotacao === 0) {
        const o = original(p, par);
        const fonte = e.fonte || o.fonte;
        const texto = el("span", { class: "previa-texto", texto: e.texto != null ? e.texto : par.texto });
        texto.style.fontFamily = CSS_FONTE[fonte];
        texto.style.fontSize = `calc(var(--pt, 1px) * ${e.tamanho || o.tamanho})`;
        texto.style.fontWeight = (e.negrito ?? o.negrito) ? "700" : "400";
        texto.style.fontStyle = (e.italico ?? o.italico) ? "italic" : "normal";
        texto.style.textDecoration = e.sublinhado ? "underline" : "none";
        texto.style.textAlign = CSS_ALINHAMENTO[e.alinhamento] || "left";
        texto.style.color = e.cor || "#000";
        marca.classList.add("com-previa");
        marca.append(texto);
      } else marca.classList.remove("com-previa");
    }

    function habilitarArrasto(marca, par) {
      let inicio = null;
      marca.addEventListener("pointerdown", (ev) => {
        if (aplicada || ocupado || par.numero !== selecionado || ev.button !== 0) return;
        const alt = alteracao(par.numero) || {};
        if (alt.apagar) return;
        const folha = areaPagina.querySelector(".pagina-caixa");
        inicio = { x: ev.clientX, y: ev.clientY, dx: alt.dx || 0, dy: alt.dy || 0, escala: folha.clientWidth / pg().largura, mexeu: false };
        marca.setPointerCapture(ev.pointerId);
        ev.preventDefault();
      });
      marca.addEventListener("pointermove", (ev) => {
        if (!inicio) return;
        const ddx = (ev.clientX - inicio.x) / inicio.escala;
        const ddy = (ev.clientY - inicio.y) / inicio.escala;
        if (!inicio.mexeu && Math.hypot(ddx, ddy) < 2) return;
        inicio.mexeu = true;
        alterar(par.numero, { dx: Math.round((inicio.dx + ddx) * 2) / 2 || null, dy: Math.round((inicio.dy + ddy) * 2) / 2 || null });
        sincronizarPosicao();
      });
      const soltar = () => {
        if (inicio && inicio.mexeu) marca.dataset.arrastou = "1";
        inicio = null;
      };
      marca.addEventListener("pointerup", soltar);
      marca.addEventListener("pointercancel", soltar);
    }

    function selecionar(n) {
      selecionado = n;
      for (const par of pg().paragrafos) atualizarMarca(par.numero);
      desenharPainel();
      const marca = areaPagina.querySelector(`.marca-paragrafo[data-n="${n}"]`);
      if (marca) marca.scrollIntoView({ block: "nearest", inline: "nearest" });
      const campo = painel.querySelector("textarea");
      if (campo && !campo.disabled) campo.focus();
    }

    // ---------------------------------------------------------------- painel
    function desenharPainel() {
      if (!selecionado) return desenharLista();
      const p = pg();
      const par = paragrafo(selecionado);
      const n = par.numero;
      const o = original(p, par);
      const alt = alteracao(n) || {};
      const travado = aplicada || ocupado;
      const apagado = !!alt.apagar;
      const id = (s) => `ed-${s}-${p.pagina}-${n}`;
      const campo = (rotulo, controle, ajuda) => el("div", { class: "campo" },
        el("label", { for: controle.id, texto: rotulo }), controle, ajuda ? el("p", { class: "ajuda", texto: ajuda }) : null);

      const texto = el("textarea", { id: id("texto"), rows: "6", maxlength: String(MAX_TEXTO), spellcheck: "true" });
      texto.value = alt.texto != null ? alt.texto : par.texto;
      texto.disabled = travado || apagado;
      texto.addEventListener("input", () => alterar(n, { texto: normalizar(texto.value) === normalizar(par.texto) ? null : texto.value }));

      const fonte = el("select", { id: id("fonte") }, ...FONTES.map(([v, r]) => el("option", { value: v, texto: r })));
      fonte.value = alt.fonte || "";
      fonte.addEventListener("change", () => alterar(n, { fonte: fonte.value || null }));

      const tamanho = el("input", { id: id("tamanho"), type: "number", min: String(TAMANHO[0]), max: String(TAMANHO[1]), step: "0.5", inputmode: "decimal" });
      tamanho.value = String(alt.tamanho ?? o.tamanho);
      tamanho.addEventListener("input", () => { const v = numero(tamanho.value); alterar(n, { tamanho: v == null || v === o.tamanho ? null : v }); });

      const estilo = ["negrito", "italico", "sublinhado"].map((k) => {
        const cx = el("input", { type: "checkbox", id: id(k) });
        cx.checked = alt[k] ?? o[k];
        cx.addEventListener("change", () => alterar(n, { [k]: cx.checked === o[k] ? null : cx.checked }));
        return el("label", { class: "opcao-inline", for: cx.id }, cx, el("span", { texto: { negrito: "Negrito", italico: "Itálico", sublinhado: "Sublinhado" }[k] }));
      });

      const mudarCor = el("input", { type: "checkbox", id: id("mudar-cor") });
      const cor = el("input", { type: "color", id: id("cor"), "aria-label": "Cor do texto" });
      mudarCor.checked = !!alt.cor; cor.value = (alt.cor || "#000000").toLowerCase(); cor.disabled = !alt.cor;
      mudarCor.addEventListener("change", () => { cor.disabled = !mudarCor.checked; alterar(n, { cor: mudarCor.checked ? cor.value : null }); });
      cor.addEventListener("input", () => alterar(n, { cor: cor.value }));

      const alinhamento = el("select", { id: id("alinhamento") }, ...ALINHAMENTOS.map(([v, r]) => el("option", { value: v, texto: r })));
      alinhamento.value = alt.alinhamento || "";
      alinhamento.addEventListener("change", () => alterar(n, { alinhamento: alinhamento.value || null }));

      const dx = el("input", { id: id("dx"), type: "number", step: "0.5", min: String(-DESLOCAMENTO), max: String(DESLOCAMENTO), inputmode: "decimal" });
      const dy = el("input", { id: id("dy"), type: "number", step: "0.5", min: String(-DESLOCAMENTO), max: String(DESLOCAMENTO), inputmode: "decimal" });
      dx.value = String(alt.dx || 0); dy.value = String(alt.dy || 0);
      dx.addEventListener("input", () => alterar(n, { dx: numero(dx.value) || null }));
      dy.addEventListener("input", () => alterar(n, { dy: numero(dy.value) || null }));

      const largura = el("input", { id: id("largura"), type: "number", step: "1", min: String(LARGURA[0]), max: String(LARGURA[1]), inputmode: "decimal" });
      largura.value = String(alt.largura ?? o.largura);
      largura.addEventListener("input", () => { const v = numero(largura.value); alterar(n, { largura: v == null || Math.abs(v - o.largura) < 0.5 ? null : v }); });

      for (const c of [fonte, tamanho, mudarCor, alinhamento, dx, dy, largura, ...estilo.map((l) => l.querySelector("input"))]) c.disabled = travado || apagado;
      if (cor.disabled === false) cor.disabled = travado || apagado;

      const problema = el("div", { class: "editor-problema", role: "alert" });
      const desfazer = botao("Desfazer alterações deste parágrafo", { icone: "voltar", classe: "fantasma pequeno", desativado: travado || !alteracao(n),
        onclick: () => { alteracoes.delete(chave(p.pagina, n)); atualizarMarca(n); atualizarContador(); desenharPainel(); } });
      const apagar = apagado
        ? botao("Restaurar parágrafo", { icone: "voltar", classe: "secundario pequeno", desativado: travado, onclick: () => { alterar(n, { apagar: null }); desenharPainel(); } })
        : botao("Apagar parágrafo", { icone: "lixeira", classe: "perigo pequeno", desativado: travado, onclick: () => { alterar(n, { apagar: true }); desenharPainel(); } });

      painel.replaceChildren(...[
        el("div", { class: "editor-cabecalho" },
          el("h3", { texto: `Parágrafo ${n} · página ${p.pagina}` }),
          botao("Voltar à lista", { icone: "lista", classe: "fantasma pequeno", onclick: () => { selecionado = 0; for (const x of pg().paragrafos) atualizarMarca(x.numero); desenharPainel(); } })),
        el("p", { class: "sutil", texto: `Fonte original: ${par.fonte}, ${par.tamanho} pt` + (par.linhas > 1 ? ` · ${par.linhas} linhas` : "") }),
        apagado ? el("div", { class: "alerta alerta-aviso" }, el("p", { texto: "Este parágrafo será apagado ao aplicar." })) : null,
        campo("Texto", texto, "Enter começa uma nova linha. Apagar todo o texto apaga o parágrafo."),
        el("div", { class: "campos-lado" }, campo("Fonte", fonte), campo("Tamanho (pt)", tamanho)),
        el("fieldset", { class: "grupo-opcoes" }, el("legend", { texto: "Estilo" }), ...estilo),
        el("div", { class: "campos-lado" },
          el("div", { class: "campo" }, el("label", { class: "opcao-inline", for: mudarCor.id }, mudarCor, el("span", { texto: "Mudar a cor" })), cor),
          campo("Alinhamento", alinhamento)),
        el("fieldset", { class: "grupo-opcoes" }, el("legend", { texto: "Posição (pontos)" }),
          el("div", { class: "campos-lado" }, campo("Para a direita", dx), campo("Para baixo", dy)),
          el("p", { class: "ajuda", texto: "Valores negativos movem para a esquerda ou para cima. Você também pode arrastar o parágrafo selecionado na página." })),
        campo("Largura do texto (pt)", largura, `O texto reflui nessa largura. Original: ${o.largura} pt.`),
        p.rotacao ? el("p", { class: "ajuda", texto: `Página girada (${p.rotacao}°): a prévia mostra só a posição; confira o resultado no visualizador.` }) : null,
        problema,
        el("div", { class: "linha-botoes" }, desfazer, apagar)].filter(Boolean));
      // Cada alteração (campo, arrasto) atualiza o aviso e o "Desfazer" sem redesenhar o painel (o foco fica no campo).
      painel.aoAlterar = () => { desfazer.disabled = travado || !alteracao(n); sincronizarProblema(); };
      painel.aoAlterar();

      function sincronizarProblema() {
        const msg = problemaDe(p, par, pedidoDe(p, par, alteracao(n)));
        problema.replaceChildren(...(msg ? [icone("alerta", 16), el("span", { texto: msg })] : []));
      }
    }

    function sincronizarPosicao() {
      const alt = alteracao(selecionado) || {};
      const dx = painel.querySelector(`#ed-dx-${pg().pagina}-${selecionado}`);
      const dy = painel.querySelector(`#ed-dy-${pg().pagina}-${selecionado}`);
      if (dx) dx.value = String(alt.dx || 0);
      if (dy) dy.value = String(alt.dy || 0);
    }

    function desenharLista() {
      painel.aoAlterar = null;
      const p = pg();
      const itens = p.paragrafos.map((par) => {
        const e = pedidoDe(p, par, alteracoes.get(chave(p.pagina, par.numero)));
        const situacao = par.recorte ? "não editável" : !e ? "" : e.texto === "" ? "apagado" : "alterado";
        return el("li", {}, botao(`${par.numero}. ${par.texto.slice(0, 90)}${par.texto.length > 90 ? "…" : ""}`, {
          classe: `item-paragrafo${situacao ? " " + situacao.replace(" ", "-") : ""}`, desativado: par.recorte,
          titulo: situacao ? `Parágrafo ${par.numero} (${situacao})` : `Editar o parágrafo ${par.numero}`, onclick: () => selecionar(par.numero) }),
        situacao ? el("span", { class: "sutil", texto: situacao }) : null);
      });
      painel.replaceChildren(
        el("h3", { texto: "Parágrafos desta página" }),
        el("p", { class: "ajuda", texto: "Clique num parágrafo na página ou escolha abaixo." }),
        itens.length ? el("ol", { class: "lista-paragrafos" }, ...itens) : el("p", { class: "sutil", texto: "Nenhum parágrafo lido nesta página." }));
    }

    // ---------------------------------------------------------------- aplicar
    async function aplicar(confirmado) {
      if (ocupado) return;
      const lista = pedidos();
      const ruim = lista.find(({ p, par, e }) => problemaDe(p, par, e));
      if (ruim) {
        irPara(paginas.indexOf(ruim.p)); selecionar(ruim.par.numero);
        avisar("Ajuste o parágrafo destacado antes de aplicar.", "erro");
        return;
      }
      ocupado = true; atualizarContador(); desenharPainel();
      const parametros = { leitura: t.id, edicoes: lista.map(({ e }) => e) };
      if (confirmado) parametros.confirmar_alteracao_assinado = true;
      const andamento = (texto) => execucao.replaceChildren(el("div", { class: "progresso" },
        el("div", { class: "progresso-linha" }, el("span", { class: "girando", "aria-hidden": "true" }), el("span", { texto })),
        el("p", { class: "ajuda", texto: "A página é lida de novo para conferir os parágrafos antes de gravar." })));
      andamento("Enviando pedido…");
      try {
        const r = await executarOperacao("editar_paragrafos", parametros, [rel.versao_id], { aoMudar: (x) => andamento((SITUACAO[x.estado] || x.estado) + "…") });
        if (r.estado === "concluido") {
          aplicada = true; aplicadas.add(t.id);
          const nova = ((r.resultado || {}).saidas || [])[0];
          const seguir = nova ? [el("div", { class: "linha-botoes" }, botao("Editar a versão nova", { icone: "editar", classe: "secundario pequeno",
            onclick: () => { fechar(null); lerEAbrir(nova.versao_id, rel.paginas_pedidas || paginas.map((x) => x.pagina).join(",")); } }))] : [];
          execucao.replaceChildren(
            app.resultadoTrabalho ? app.resultadoTrabalho(operacao("editar_paragrafos"), r) : el("p", { texto: "Alterações aplicadas." }), ...seguir);
          await app.carregarArquivos(app.documentosGerados(r));
          app.desenharVista($("#conteudo"));
          app.desenharBarra($("#barra-bancada"));
        } else erro((r.erro && r.erro.mensagem) || "As alterações não foram aplicadas.");
      } catch (e) {
        if (e.codigo === "assinatura_requer_confirmacao") confirmar(e.message);
        else erro(e.message);
      } finally {
        ocupado = false; atualizarContador(); desenharPainel();
      }
    }

    function erro(mensagem) {
      execucao.replaceChildren(el("div", { class: "alerta alerta-erro", role: "alert" },
        el("div", { class: "alerta-titulo" }, icone("alerta", 16), el("strong", { texto: "As alterações não foram aplicadas" })), el("p", { texto: mensagem }),
        el("p", { class: "ajuda", texto: "As suas alterações continuam nesta tela." })));
    }

    function confirmar(mensagem) {
      const cx = el("input", { type: "checkbox", id: "ed-confirma-assinado" });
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
  }, { largo: true });
}

/** Lê os parágrafos das páginas (ex.: "3" ou "1-4") da versão e abre o editor quando a leitura terminar. */
async function lerEAbrir(versaoId, paginas) {
  avisar(`Lendo o texto ${/[,-]/.test(paginas) ? "das páginas" : "da página"} ${paginas}…`, "info", { duracao: 4000 });
  try {
    const t = await executarOperacao("ler_paragrafos", { paginas: String(paginas) }, [versaoId]);
    if (t.estado === "concluido") await abrirEditorTexto(t);
    else avisar((t.erro && t.erro.mensagem) || "Não foi possível ler o texto.", "erro");
  } catch (e) { avisar(e.message, "erro"); }
}

app.abrirEditorTexto = abrirEditorTexto;
app.editarTextoDaPagina = (versaoId, n) => lerEAbrir(versaoId, String(n));
