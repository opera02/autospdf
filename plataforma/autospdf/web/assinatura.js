// Campo de parâmetro do tipo "imagem" (assinatura visual), à moda da ferramenta de assinatura do Stirling-PDF:
// abas "Desenhar" (tela de desenho), "Enviar imagem" (PNG/JPEG), "Digitar" (nome em letra cursiva) e "Pelo celular".
// O valor é um data URL PNG/JPEG. É sigiloso: fica só na memória desta página (nunca em localStorage)
// e é apagado depois do envio. Tudo com addEventListener (sem handlers inline, compatível com a CSP).

import { app, botao, el } from "./base.js";
import { icone } from "./icones.js";
import { MAX_BYTES, TINTAS, bytesDe, exportarNoLimite, exportarRecortado, pontosDe, quadroDeDesenho, telaCom } from "./quadro.js";
import { iniciais, letrasDoAparelho, preparar } from "./rubrica.js";
import { abaDoCelular } from "./rubrica_celular.js";

const MAX_PX = 2000;
const MAX_FOTO = 20 * 1024 * 1024, MAX_PONTOS = 60e6, LADO_FOTO = 1600;   // a foto do celular é lida e diminuída aqui mesmo; ao servidor só vai o resultado
const TIPOS = ["image/png", "image/jpeg"];
const LARGURA = 600, ALTURA = 200;
const ESPESSURAS = [[1.8, "Fina"], [2.6, "Média"], [3.8, "Grossa"]];
const CORES_DA_FOTO = [["", "Original"], ...TINTAS];
const FONTE_CURSIVA = '"Segoe Script", "Lucida Handwriting", "Brush Script MT", "Apple Chancery", cursive';

let contador = 0;

function medirImagem(url) {
  return new Promise((resolver, rejeitar) => {
    const img = new Image();
    img.addEventListener("load", () => resolver({ largura: img.naturalWidth, altura: img.naturalHeight, img }), { once: true });
    img.addEventListener("error", () => rejeitar(new Error("Não foi possível ler a imagem.")), { once: true });
    img.src = url;
  });
}

// Com `soEnviar` (adicionar imagem, marca d'água com imagem) fica só a aba de envio: desenhar ou digitar não faz sentido.
app.campoImagemAssinatura = (p, id, { soEnviar = false } = {}) => {
  const n = ++contador;
  const valores = { desenhar: "", enviar: "", digitar: "", celular: "" };
  let abaAtiva = soEnviar ? "enviar" : "desenhar";
  const status = el("p", { class: "erro", role: "alert" });
  const previaImg = el("img", { class: "previa-assinatura-img", alt: "Prévia da assinatura" });
  const previaInfo = el("span", { class: "sutil" });
  const previa = el("div", { class: "previa-assinatura", hidden: true }, el("span", { class: "rotulo-previa", texto: "Prévia" }), previaImg, previaInfo);

  const atualizarPrevia = async () => {
    const v = valores[abaAtiva];
    if (!v) { previa.hidden = true; previaImg.removeAttribute("src"); app.previaAssinatura = null; avisarMudanca(); return; }
    previaImg.src = v;
    previa.hidden = false;
    try {
      const m = await medirImagem(v);
      if (valores[abaAtiva] !== v) return;
      previaInfo.textContent = `${m.largura} × ${m.altura} px · ${Math.max(1, Math.round(bytesDe(v) / 1024))} KB`;
      app.previaAssinatura = { url: v, proporcao: m.largura / m.altura };
    } catch { previaInfo.textContent = ""; app.previaAssinatura = { url: v, proporcao: 3 }; }
    avisarMudanca();
  };
  const avisarMudanca = () => { if (app.desenharSobreposicoes) app.desenharSobreposicoes(); };

  // ---- aba Desenhar
  const canvas = el("canvas", { class: "tela-assinatura", tabindex: "0", role: "img",
    "aria-label": "Área de desenho da assinatura. Use o mouse, a caneta ou o dedo. Sem mouse, use as abas Enviar ou Digitar." });
  let tinta = TINTAS[0][0], espessura = ESPESSURAS[1][0];
  const quadro = quadroDeDesenho(canvas, { largura: LARGURA, altura: ALTURA, traco: () => ({ tinta, espessura }), aoMudar: () => {
    valores.desenhar = quadro.vazio() ? "" : exportarRecortado(canvas);
    desfazer.disabled = quadro.vazio();
    status.textContent = "";
    atualizarPrevia();
  } });
  const desfazer = botao("Desfazer traço", { icone: "girar-anti", classe: "fantasma pequeno", desativado: true, onclick: () => {
    if (quadro.desfazer() && desfazer.disabled) canvas.focus();
  } });
  canvas.addEventListener("keydown", (ev) => { if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z") { ev.preventDefault(); desfazer.click(); } });
  const limparTela = () => { quadro.limpar(); desfazer.disabled = true; valores.desenhar = ""; };

  /** Botões de escolha única; com `cor`, cada um mostra a amostra dela. */
  const escolhas = (nome, titulo, opcoes, padrao, aoEscolher, cor = true) => {
    const grupo = el("div", { class: "segmentado", role: "radiogroup", "aria-label": titulo });
    opcoes.forEach(([valor, rotulo], i) => {
      const r = el("input", { type: "radio", name: `${nome}-${n}`, value: String(valor), id: `${nome}-${n}-${i}` });
      r.checked = valor === padrao;
      r.addEventListener("change", () => aoEscolher(valor));
      const amostra = cor && valor ? el("span", { class: "amostra-tinta", "aria-hidden": "true" }) : null;
      if (amostra) amostra.style.background = valor;
      grupo.append(el("label", { class: "segmento", for: r.id }, r, amostra, el("span", { texto: rotulo })));
    });
    return grupo;
  };
  const cores = escolhas("tinta", "Cor da tinta", TINTAS, tinta, (v) => { tinta = v; });
  const espessuras = escolhas("espessura", "Espessura do traço", ESPESSURAS, espessura, (v) => { espessura = v; }, false);
  const painelDesenhar = el("div", { class: "aba-painel", role: "tabpanel", id: `aba-desenhar-${n}`, "aria-labelledby": `tab-desenhar-${n}` },
    canvas,
    el("div", { class: "linha-botoes" }, cores, espessuras),
    el("div", { class: "linha-botoes" }, desfazer,
      botao("Limpar", { icone: "lixeira", classe: "fantasma pequeno", onclick: () => { limparTela(); atualizarPrevia(); canvas.focus(); } })),
    el("p", { class: "ajuda", texto: "Desenhe com o mouse, a caneta ou o dedo. A área vazia em volta é recortada." }));

  // ---- aba Enviar imagem
  const arquivo = el("input", { type: "file", accept: "image/png,image/jpeg", id: `imagem-assinatura-${n}` });
  /** Os acertos de uma foto (fundo, sobras, cor, giro). `aba` diz onde vai o resultado, refeito a cada escolha. */
  const tratamento = (aba, sufixo) => {
    const ajustes = { fundo: true, recortar: true, cor: "", voltas: 0 };
    let escolhida = null;      // { url, cabe, pontos }: a imagem como veio e os pontos dela
    const refazer = () => {
      if (!escolhida) { valores[aba] = ""; atualizarPrevia(); return; }
      status.textContent = "";
      const intacta = !ajustes.fundo && !ajustes.recortar && !ajustes.cor && !ajustes.voltas;
      if (intacta && escolhida.cabe) valores[aba] = escolhida.url;
      else {
        const pronta = preparar(escolhida.pontos, ajustes);
        valores[aba] = pronta ? exportarNoLimite(telaCom(pronta)) : "";
        if (!pronta) status.textContent = "Não achei o traço da assinatura nesta imagem. Tente uma foto mais perto e com mais luz, ou desmarque “Tirar o fundo branco” e “Recortar sobras”.";
      }
      atualizarPrevia();
    };
    const marcar = (chave, rotulo, ajudaTexto) => {
      const cx = el("input", { type: "checkbox", role: "switch", id: `${chave}-${sufixo}-${n}` });
      cx.checked = ajustes[chave];
      cx.addEventListener("change", () => { ajustes[chave] = cx.checked; refazer(); });
      return el("div", { class: "campo campo-interruptor" }, el("label", { class: "interruptor", for: cx.id }, cx,
        el("span", { class: "interruptor-trilho", "aria-hidden": "true" }), el("span", { class: "rotulo", texto: rotulo })), el("span", { class: "ajuda", texto: ajudaTexto }));
    };
    const no = el("div", { class: "aba-painel" },
      marcar("fundo", "Tirar o fundo branco", "Deixa só o traço. Serve também para foto de papel amarelado ou com sombra."),
      marcar("recortar", "Recortar sobras", "Tira a parte vazia em volta da assinatura."),
      el("span", { class: "rotulo", texto: "Cor da tinta" }), escolhas(`cor-${sufixo}`, "Cor da tinta da imagem", CORES_DA_FOTO, "", (v) => { ajustes.cor = v; refazer(); }),
      el("div", { class: "linha-botoes" }, botao("Girar a imagem", { icone: "girar", classe: "secundario pequeno",
        onclick: () => { ajustes.voltas = (ajustes.voltas + 1) % 4; refazer(); } })));
    const esquecer = () => { escolhida = null; ajustes.voltas = 0; };
    /** Lê os pontos da imagem, já diminuída, e aplica os acertos; `m` é o que `medirImagem` devolveu. */
    const usar = (url, m, cabe) => {
      const escala = Math.min(1, LADO_FOTO / Math.max(m.largura, m.altura)), c = document.createElement("canvas");
      c.width = Math.max(1, Math.round(m.largura * escala)); c.height = Math.max(1, Math.round(m.altura * escala));
      c.getContext("2d").drawImage(m.img, 0, 0, c.width, c.height);
      escolhida = { url, cabe, pontos: pontosDe(c) };
      refazer();
    };
    return { no, usar, esquecer };
  };
  const foto = tratamento("enviar", "foto");
  foto.no.hidden = soEnviar;
  let vez = 0;
  arquivo.addEventListener("change", async () => {
    status.textContent = "";
    valores.enviar = ""; foto.esquecer();
    const f = arquivo.files[0], minha = ++vez;
    if (!f) { atualizarPrevia(); return; }
    const falhar = (msg) => { if (minha !== vez) return; status.textContent = msg; arquivo.value = ""; atualizarPrevia(); };
    if (!TIPOS.includes(f.type)) return falhar("Use uma imagem PNG ou JPEG.");
    if (soEnviar && f.size > MAX_BYTES) return falhar("A imagem passa de 512 KB. Reduza o tamanho e tente de novo.");
    if (f.size > MAX_FOTO) return falhar("A imagem passa de 20 MB. Use uma foto menor.");
    let url;
    try {
      url = await new Promise((resolver, rejeitar) => {
        const leitor = new FileReader();
        leitor.addEventListener("load", () => resolver(String(leitor.result)), { once: true });
        leitor.addEventListener("error", () => rejeitar(new Error("Não foi possível ler o arquivo.")), { once: true });
        leitor.readAsDataURL(f);
      });
      const m = await medirImagem(url);
      const cabe = f.size <= MAX_BYTES && m.largura <= MAX_PX && m.altura <= MAX_PX;
      if (soEnviar && !cabe) return falhar(`A imagem tem ${m.largura} × ${m.altura} px; o máximo é ${MAX_PX} × ${MAX_PX} px.`);
      if (minha !== vez) return;
      if (soEnviar) { valores.enviar = url; atualizarPrevia(); return; }
      if (m.largura * m.altura > MAX_PONTOS) return falhar("A imagem é grande demais para ser tratada aqui. Use uma foto menor.");
      foto.usar(url, m, cabe);
    } catch (e) { return falhar(e.message); }
  });
  const painelEnviar = el("div", { class: "aba-painel", role: "tabpanel", id: `aba-enviar-${n}`, "aria-labelledby": `tab-enviar-${n}`, hidden: true },
    el("label", { class: "campo", for: arquivo.id }, el("span", { class: "rotulo", texto: soEnviar ? "Arquivo da imagem (PNG ou JPEG)" : "Imagem da assinatura (PNG ou JPEG)" }), arquivo),
    el("p", { class: "ajuda", hidden: soEnviar,
      texto: "Pode ser uma foto da assinatura no papel, de até 20 MB. Ela é tratada aqui no navegador, e só o resultado abaixo é enviado." }),
    foto.no);

  // ---- aba Digitar (alternativa acessível ao desenho)
  const texto = el("input", { type: "text", id: `nome-assinatura-${n}`, maxlength: "60", autocomplete: "off", spellcheck: "false", placeholder: "Seu nome" });
  let espera = null, familia = FONTE_CURSIVA, amostras = null;
  const desenharNome = () => {
    const t = texto.value.trim();
    for (const a of amostras || []) a.textContent = t || "Seu nome";
    if (!t) { valores.digitar = ""; atualizarPrevia(); return; }
    const c = document.createElement("canvas");
    const cx = c.getContext("2d");
    // Folga dos lados e em cima para os arabescos de algumas letras; o recorte tira o que sobrar. Nome longo diminui em vez de sair cortado.
    let corpo = 56;
    cx.font = `italic ${corpo}px ${familia}`;
    let medida = Math.ceil(cx.measureText(t).width);
    if (medida + 80 > MAX_PX) { corpo = Math.floor((corpo * (MAX_PX - 80)) / medida); medida = MAX_PX - 80; }
    c.width = medida + 80; c.height = 160;
    cx.font = `italic ${corpo}px ${familia}`; cx.fillStyle = tinta; cx.textBaseline = "middle";
    cx.fillText(t, 40, 80);
    valores.digitar = exportarRecortado(c, 6);
    atualizarPrevia();
  };
  texto.addEventListener("input", () => {
    clearTimeout(espera);
    espera = setTimeout(desenharNome, 200);
  });
  const letras = el("div", { class: "letras-cursivas", role: "radiogroup", "aria-label": "Letra da assinatura", hidden: true });
  /** Só quando a aba abre: descobre as letras do aparelho. Com uma só, não há o que escolher. */
  const prepararLetras = () => {
    if (amostras) return;
    amostras = [];
    const cx = document.createElement("canvas").getContext("2d");
    const nomes = letrasDoAparelho((fonte) => { cx.font = fonte; return cx.measureText("Assinatura mmmwwwlli 0123").width; });
    if (nomes.length) familia = `"${nomes[0]}", cursive`;
    if (nomes.length < 2) return;
    letras.hidden = false;
    nomes.forEach((nome, i) => {
      const r = el("input", { type: "radio", name: `letra-${n}`, id: `letra-${n}-${i}`, value: nome, "aria-label": nome });
      r.checked = i === 0;
      r.addEventListener("change", () => { familia = `"${nome}", cursive`; desenharNome(); });
      const amostra = el("span", { class: "amostra-letra", "aria-hidden": "true", texto: texto.value.trim() || "Seu nome" });
      amostra.style.fontFamily = `"${nome}", cursive`;
      amostras.push(amostra);
      letras.append(el("label", { class: "letra-cursiva", for: r.id, title: nome }, r, amostra));
    });
  };
  const painelDigitar = el("div", { class: "aba-painel", role: "tabpanel", id: `aba-digitar-${n}`, "aria-labelledby": `tab-digitar-${n}`, hidden: true },
    el("label", { class: "campo", for: texto.id }, el("span", { class: "rotulo", texto: "Nome como assinatura" }), texto),
    el("div", { class: "linha-botoes" }, botao("Usar só as iniciais", { icone: "texto", classe: "secundario pequeno",
      titulo: "Troca o nome pelas iniciais, como numa rubrica", onclick: () => {
      const i = iniciais(texto.value);
      if (!i) { status.textContent = "Digite o nome para tirar as iniciais dele."; texto.focus(); return; }
      status.textContent = "";
      texto.value = i;
      texto.dispatchEvent(new Event("input"));
    } })),
    letras,
    el("p", { class: "ajuda", texto: "O nome é desenhado em letra cursiva, na cor da tinta escolhida na aba Desenhar." }));

  // ---- aba Pelo celular: o desenho chega em PNG, já limpo; a foto do papel chega em JPEG e ganha os mesmos acertos da aba Enviar
  const doCelular = tratamento("celular", "celular");
  doCelular.no.hidden = true;
  const esquecerDoCelular = () => { valores.celular = ""; doCelular.esquecer(); doCelular.no.hidden = true; atualizarPrevia(); };
  let recebida = 0;
  const celular = soEnviar ? null : abaDoCelular({
    aoRecomecar: () => { recebida++; status.textContent = ""; esquecerDoCelular(); },
    aoReceber: async (url) => {
      const minha = ++recebida;
      if (!url.startsWith("data:image/jpeg")) { valores.celular = url; atualizarPrevia(); return; }
      try {
        const m = await medirImagem(url);
        if (minha !== recebida) return;
        doCelular.no.hidden = false;
        doCelular.usar(url, m, bytesDe(url) <= MAX_BYTES && m.largura <= MAX_PX && m.altura <= MAX_PX);
      } catch (e) { status.textContent = e.message; }
    },
  });
  const painelCelular = el("div", { class: "aba-painel", role: "tabpanel", id: `aba-celular-${n}`, "aria-labelledby": `tab-celular-${n}`, hidden: true },
    el("p", { class: "ajuda", texto: "Assine com o dedo na tela do celular, ou fotografe a assinatura feita no papel. A imagem é apagada do servidor assim que chega aqui." }),
    celular && celular.no, doCelular.no);

  // ---- abas
  const paineis = { desenhar: painelDesenhar, enviar: painelEnviar, digitar: painelDigitar, celular: painelCelular };
  const abas = el("div", { class: "abas-assinatura", role: "tablist", "aria-label": p.rotulo });
  const ordem = soEnviar ? [["enviar", "Enviar", "enviar"]] : [["desenhar", "Desenhar", "editar"], ["enviar", "Enviar", "enviar"],
    ["digitar", "Digitar", "renomear"], ["celular", "Pelo celular", "celular"]];
  if (soEnviar) abas.hidden = true;
  const botoesAba = ordem.map(([chave, rotulo, ic]) => {
    const b = el("button", { type: "button", role: "tab", class: "aba-assinatura", id: `tab-${chave}-${n}`, "aria-controls": `aba-${chave}-${n}`,
      "aria-selected": chave === abaAtiva ? "true" : "false", tabindex: chave === abaAtiva ? "0" : "-1" }, icone(ic, 15), el("span", { texto: rotulo }));
    b.addEventListener("click", () => ativar(chave));
    return b;
  });
  const ativar = (chave, focar = false) => {
    abaAtiva = chave;
    botoesAba.forEach((b, i) => {
      const on = ordem[i][0] === chave;
      b.setAttribute("aria-selected", on ? "true" : "false"); b.tabIndex = on ? 0 : -1;
      if (on && focar) b.focus();
    });
    for (const [k, painel] of Object.entries(paineis)) painel.hidden = k !== chave;
    status.textContent = "";
    if (chave === "digitar") prepararLetras();
    atualizarPrevia();
  };
  abas.addEventListener("keydown", (ev) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(ev.key)) return;
    ev.preventDefault();
    const i = ordem.findIndex(([k]) => k === abaAtiva);
    const j = ev.key === "Home" ? 0 : ev.key === "End" ? ordem.length - 1 : (i + (ev.key === "ArrowRight" ? 1 : -1) + ordem.length) % ordem.length;
    ativar(ordem[j][0], true);
  });
  abas.append(...botoesAba);
  if (soEnviar) ativar("enviar");

  const campo = el("div", { class: "campo campo-assinatura" },
    el("span", { class: "rotulo" }, p.rotulo, p.obrigatorio ? el("span", { class: "obrigatorio", texto: " *", title: "Obrigatório" }) : null),
    abas, painelDesenhar, painelEnviar, painelDigitar, painelCelular, status, previa,
    p.ajuda ? el("span", { class: "ajuda", texto: p.ajuda }) : null);

  campo.limparSigilo = (concluido = true) => {
    if (!concluido) return;   // o pedido falhou: a que veio do celular já saiu do servidor, e a desenhada teria de ser feita de novo
    limparTela();
    arquivo.value = ""; foto.esquecer(); vez++;
    texto.value = "";
    for (const a of amostras || []) a.textContent = "Seu nome";
    valores.enviar = ""; valores.digitar = "";
    celular?.encerrar(); recebida++;
    status.textContent = "";
    esquecerDoCelular();
  };

  const ler = () => {
    const v = valores[abaAtiva];
    if (!v) {
      if (p.obrigatorio) throw new Error(soEnviar ? "Escolha uma imagem PNG ou JPEG." : "Desenhe a assinatura, envie uma imagem, digite o nome ou assine pelo celular.");
      return undefined;
    }
    if (bytesDe(v) > MAX_BYTES) throw new Error(soEnviar ? "A imagem passa de 512 KB." : "A imagem da assinatura passa de 512 KB.");
    return v;
  };
  return { campo, ler };
};
