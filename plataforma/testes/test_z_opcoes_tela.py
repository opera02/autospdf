"""As opções das ferramentas na tela: o que aparece com cada escolha, o que vai para o servidor e o que o resultado diz."""

from __future__ import annotations

import pytest

from autospdf import catalogo
from tela_simulada import executar

ABRIR = """
      await import(new URL("ferramentas.js", web));
      const { app } = base, parametros = JSON.parse(process.argv[2]), form = new No("form"), campos = [];
      for (const p of parametros) form.append(app.campoParametro(p, { id: "x" }, campos));
      app.ligarDependentes(parametros, campos, form);
      const campo = (nome) => campos.find((l) => l.nome === nome);
      const escolher = (nome, valor) => {
        for (const i of campo(nome).campo.todos("input")) if (i.type === "radio") i.checked = i.value === valor; else i.checked = valor;
        form.disparar("change");
      };
      const vistos = () => campos.filter((l) => !l.oculto && !l.campo.hidden).map((l) => l.nome).join(" ");
"""
OPCOES = [
    {"nome": "modo", "rotulo": "Modo", "tipo": "opcao", "padrao": "nivel", "opcoes": [{"valor": "nivel", "rotulo": "Por nível"}, {"valor": "tamanho", "rotulo": "Por tamanho"}]},
    {"nome": "nivel", "rotulo": "Nível", "tipo": "inteiro", "padrao": 5, "minimo": 1, "maximo": 9, "so_com": {"parametro": "modo", "valores": ["nivel"]},
     "faixas": [{"de": 1, "ate": 3, "texto": "Mexe pouco."}, {"de": 4, "ate": 9, "texto": "Mexe muito."}]},
    {"nome": "tamanho", "rotulo": "Tamanho", "tipo": "numero", "obrigatorio": True, "so_com": {"parametro": "modo", "valores": ["tamanho"]}},
    {"nome": "traco", "rotulo": "Traço", "tipo": "booleano", "padrao": False, "so_com": {"parametro": "modo", "valores": ["tamanho"]}},
    {"nome": "limiar", "rotulo": "Limiar", "tipo": "inteiro", "padrao": 50, "so_com": {"parametro": "traco", "valores": ["true"]}}]


def test_o_campo_so_aparece_com_a_escolha_dele():
    executar(ABRIR + """
      assert.equal(vistos(), "modo nivel");
      escolher("modo", "tamanho");
      assert.equal(vistos(), "modo tamanho traco");
      escolher("traco", true);
      assert.equal(vistos(), "modo tamanho traco limiar");
      escolher("modo", "nivel");                       // quem manda sumiu: quem depende dele some junto
      assert.equal(vistos(), "modo nivel");""", OPCOES)


def test_a_regua_diz_o_que_cada_trecho_dela_faz():
    executar(ABRIR + """
      const nivel = campo("nivel"), regua = nivel.campo.todos("input")[0];
      assert.equal(regua.type, "range");
      assert.equal(nivel.ler(), 5);
      assert.ok(nivel.campo.textContent.includes("5") && nivel.campo.textContent.includes("Mexe muito."), nivel.campo.textContent);
      regua.value = "2"; regua.disparar("input");
      assert.equal(nivel.ler(), 2);
      assert.ok(nivel.campo.textContent.includes("Mexe pouco.") && !nivel.campo.textContent.includes("Mexe muito."), nivel.campo.textContent);""", OPCOES)


@pytest.mark.parametrize("texto, vale", [("pares", True), ("1, Ímpares", True), ("8-", True), ("1,3-5", True), ("all", True), ("Todas", True), ("par", False),
    ("-3", False), ("1,,2", False), ("1-2-3", False)])
def test_a_tela_aceita_as_mesmas_paginas_que_o_servidor(texto, vale):
    assert bool(catalogo._PAGINAS.fullmatch(texto)) is vale
    executar(ABRIR + """
      campo("paginas").foco.value = JSON.parse(process.argv[3]);
      const ler = () => campo("paginas").ler();
      if (JSON.parse(process.argv[4])) ler(); else assert.throws(ler, /como 1,3-5/);""", [{"nome": "paginas", "rotulo": "Páginas", "tipo": "paginas"}], texto, vale)


def test_a_tela_escreve_todas_em_portugues():
    executar(ABRIR + """
      const p = campo("paginas");
      assert.equal(p.foco.value, "todas");
      assert.equal(p.ler(), "todas");
      assert.ok(/pares, ímpares e todas/.test(p.campo.textContent) && !/\\ball\\b/.test(p.campo.textContent), p.campo.textContent);""", [{"nome": "paginas", "rotulo": "Páginas", "tipo": "paginas", "padrao": "all"}])


RESULTADO = """
      await import(new URL("ferramentas.js", web));
      base.estado.operacoes = [{ id: "comprimir", nome: "Comprimir", altera_conteudo: true, parametros: [] }];
      const t = { id: "1", operacao: "comprimir", estado: "concluido", resultado: JSON.parse(process.argv[2]) };
      const texto = base.app.resultadoTrabalho(base.estado.operacoes[0], t).textContent;
"""


def test_o_resultado_diz_o_que_aconteceu_e_o_que_conferir():
    conferencia = {"estado": "nao_aplicavel", "resumo": "De 4 MB para 3 MB (25% menor).", "observacoes": ["Imagens convertidas: 2."], "avisos": ["Não coube em 1 MB."]}
    executar(RESULTADO + """
      for (const x of ["De 4 MB para 3 MB (25% menor).", "Imagens convertidas: 2.", "Não coube em 1 MB."]) assert.ok(texto.includes(x), texto);
      assert.equal(base.resumoTrabalho(t), "De 4 MB para 3 MB (25% menor).");
      assert.equal(base.pedeAtencao(t), true);
      delete t.resultado.conferencia.avisos;
      assert.equal(base.pedeAtencao(t), false);""", {"saidas": [{"documento_id": "d", "versao_id": "v", "numero": 2, "paginas": 1}], "conferencia": conferencia})


@pytest.mark.parametrize("conferencia, texto", [({}, ""), ({"estado": "conferida", "paginas": 3}, "Conteúdo conferido. 3 páginas conferidas no arquivo."),
                                                ({"estado": "nao_aplicavel"}, "O PDF não tem texto para comparar"), ({"estado": "divergente", "paginas": 1},
                                                    "encontrou diferenças")])
def test_o_arquivo_exportado_mostra_as_observacoes(conferencia, texto):
    executar(RESULTADO + """
      const esperado = JSON.parse(process.argv[3]);
      assert.ok(texto.includes("saiu sem as restrições") && texto.includes(esperado), texto);
      if (!esperado) assert.ok(!texto.includes("Confira o arquivo"), texto);""",
             {"arquivo": {"nome": "a.txt", "tipo": "text/plain", "tamanho_bytes": 3}, "conferencia": {**conferencia, "observacoes": ["O arquivo saiu sem as restrições."]}}, texto)


def test_sem_versao_nova_a_tela_nao_fala_em_arquivo_gerado():
    executar(RESULTADO + """
      assert.ok(texto.includes("Nada mudou.") && !texto.includes("gerado") && !texto.includes("tarjas"), texto);
      assert.equal(base.resumoTrabalho(t), "O PDF já estava no menor tamanho. Nada mudou.");""",
             {"saidas": [], "conferencia": {"estado": "sem_mudanca", "resumo": "O PDF já estava no menor tamanho. Nada mudou."}})


def test_o_lote_diz_o_aviso_de_cada_arquivo():
    """A linha do arquivo ficava em vermelho com "Automação “Diária”: 1 passo", sem dizer o que conferir."""
    passos = [{"passo": 1, "operacao": "comprimir", "nome": "Comprimir", "arquivos": 1, "avisos": ["Não coube em 1 MB."]}]
    executar(RESULTADO + """
      const lote = { trabalhos: [{ ...t, entradas: ["v1"] }] };
      const linha = base.app.resultadoLote(base.estado.operacoes[0], lote, new Map([["v1", "a.pdf"]])).textContent;
      assert.ok(linha.includes("Automação “Diária”: 1 passo. Não coube em 1 MB."), linha);""",
             {"saidas": [], "conferencia": {"estado": "concluida", "automacao": {"id": "a", "nome": "Diária"}, "passos": passos}})


def test_cada_passo_da_automacao_diz_o_que_aconteceu_nele():
    passos = [{"passo": 1, "operacao": "comprimir", "nome": "Comprimir", "arquivos": 1, "resumo": "De 4 MB para 3 MB (25% menor).", "avisos": ["Não coube em 1 MB."]}]
    executar(RESULTADO + """
      assert.ok(texto.includes("De 4 MB para 3 MB (25% menor).") && texto.includes("Não coube em 1 MB."), texto);
      assert.equal(base.pedeAtencao(t), true);""",
             {"saidas": [], "conferencia": {"estado": "concluida", "automacao": {"id": "a", "nome": "Diária"}, "passos": passos}})


def test_passo_que_nao_mudou_nada_e_dito_com_todas_as_letras():
    passos = [{"passo": 1, "operacao": "comprimir", "nome": "Comprimir", "arquivos": 1, "conferencia": "sem_mudanca", "resumo": "Nada foi alterado."}]
    executar(RESULTADO + """
      assert.ok(texto.includes("sem mudança") && !texto.includes("mudanca"), texto);""",
             {"saidas": [], "conferencia": {"estado": "concluida", "automacao": {"id": "a", "nome": "Diária"}, "passos": passos}})


# ------------------------------------------------------------------ o painel inteiro da ferramenta, com o formulário de verdade
PAINEL = """
      const comum = No.prototype;
      comum.closest = function (s) { for (let x = this; x; x = x.pai) if (eh(x, s)) return x; return null; };
      comum.after = function (...xs) { const p = this.pai, depois = p.filhos.splice(p.filhos.indexOf(this) + 1); p.append(...xs, ...depois); };
      Object.defineProperty(comum, "isConnected", { get() { return corpo.contains(this); } });
      const criar = document.createElement;
      document.createElement = (t) => { const n = criar(t); n.getContext = () => new Proxy({}, { get: () => () => {}, set: () => true }); n.offsetHeight = 0; return n; };
      for (const arquivo of ["assinatura.js", "campos.js", "ferramentas.js", "automacoes.js"]) await import(new URL(arquivo, web));
      const { app, estado } = base, painel = new No("div");
      painel.id = "painel"; corpo.append(painel);
      document.querySelector = (s) => (s === "#avisos" ? avisos : corpo.querySelector(s));
      globalThis.requestAnimationFrame = (f) => f();
      Object.assign(app, { arquivo: (id) => ({ id, nome: id + ".pdf" }), listaSelecao: () => new No("ol") });
      Object.assign(estado, { secao: "ferramentas", vista: "visualizador", operacoes: JSON.parse(process.argv[2]), selecao: [{ documento_id: "d1", versao_id: "v1" }] });
      const pedidos = [];
      globalThis.fetch = async (caminho, o = {}) => {
        const resposta = (status, d) => ({ ok: status < 400, status, headers: { get: () => null }, json: async () => d });
        if (caminho in respostas) return resposta(200, respostas[caminho]);
        if (!caminho.startsWith("/api/v1/operacoes/")) return resposta(200, { certificados: [] });
        pedidos.push(JSON.parse(o.body));
        return resposta(409, { erro: { codigo: "assinatura_requer_confirmacao", mensagem: "O arquivo tem assinatura digital." } });
      };
      const selecionar = (d, v) => { estado.selecao = [{ documento_id: d, versao_id: v }]; app.atualizarSelecaoFerramenta(); };
      const marcar = () => Object.assign(estado, { regioes: [{ pagina: 1, x: 0.1, y: 0.2, largura: 0.3, altura: 0.04 }], regioesDoc: "d1", regioesVersao: "v1" });
      const form = () => painel.querySelector("#form-ferramenta");
      const enviar = async () => { for (const f of form().ouvintes.submit) f({ preventDefault() {} }); await esperar(); };
      const escolher = (opcao) => { const s = form().todos("select").find((x) => x.todos("option").some((o) => o.getAttribute("value") === opcao));
        s.value = opcao; for (const f of form().ouvintes.change) f({ target: s }); };
"""


def _painel(*ids: str) -> list[dict]:
    return [{**catalogo.OPERACOES[i].esquema(), "disponivel": True} for i in ids]


def test_a_confirmacao_de_um_arquivo_assinado_nao_vale_para_outro():
    """A caixa continuava na tela depois de trocar o arquivo, e confirmar tarjava o outro nas posições desenhadas no primeiro."""
    executar(PAINEL + """
      app.abrirFerramenta("tarjar_regioes");
      marcar();
      await enviar();
      const seguir = botaoDe(painel, "Executar mesmo assim");
      assert.ok(seguir, painel.textContent);
      selecionar("d2", "v2");
      assert.ok(!botaoDe(painel, "Executar mesmo assim"), "o aviso era do outro arquivo");
      await seguir.disparar("click"); await esperar();
      assert.deepEqual(pedidos.map((p) => p.entradas), [["v1"]]);
      selecionar("d1", "v1");
      marcar();
      await enviar();
      estado.selecao[0].versao_id = "v1b";                 // a lista recarregou e o arquivo já tem outra versão
      await botaoDe(painel, "Executar mesmo assim").disparar("click"); await esperar();
      assert.deepEqual(pedidos.map((p) => p.entradas), [["v1"], ["v1"]]);
      assert.ok(painel.textContent.includes("clique em Executar de novo"), painel.textContent);""", _painel("tarjar_regioes"))


def test_a_confirmacao_segue_no_mesmo_arquivo():
    executar(PAINEL + """
      app.abrirFerramenta("tarjar_regioes");
      marcar();
      await enviar();
      app.atualizarSelecaoFerramenta();
      await botaoDe(painel, "Executar mesmo assim").disparar("click"); await esperar();
      assert.deepEqual(pedidos.map((p) => [p.entradas[0], !!p.parametros.confirmar_alteracao_assinado]), [["v1", false], ["v1", true]]);""", _painel("tarjar_regioes"))


def test_a_confirmacao_da_automacao_tambem_e_so_do_arquivo_dela():
    executar(PAINEL + """
      respostas["/api/v1/automacoes"] = { operacoes_permitidas: ["girar"], automacoes: [{ id: "a1", nome: "Girar", passos: [{ operacao: "girar", parametros: {} }], ativa: true }] };
      app.abrirFerramenta("automatizar"); await esperar();
      await botaoDe(painel, "Executar").disparar("click"); await esperar();
      const seguir = botaoDe(painel, "Executar mesmo assim");
      assert.ok(seguir, painel.textContent);
      selecionar("d2", "v2");
      assert.ok(!botaoDe(painel, "Executar mesmo assim"));
      await seguir.disparar("click"); await esperar();
      assert.deepEqual(pedidos.map((p) => p.entradas), [["v1"]]);
      await botaoDe(painel, "Executar").disparar("click"); await esperar();
      await botaoDe(painel, "Executar mesmo assim").disparar("click"); await esperar();
      assert.deepEqual(pedidos.map((p) => [p.entradas[0], !!p.parametros.confirmar_alteracao_assinado]), [["v1", false], ["v2", false], ["v2", true]]);""", _painel("girar"))


def test_as_areas_da_tarja_e_o_lugar_do_carimbo_nao_se_misturam():
    """A assinatura abre sem desenho e não assumia as áreas: ao escolher “Onde eu desenhar”, as da tarja viravam o lugar do carimbo, e o contrário."""
    executar(PAINEL + """
      app.abrirFerramenta("tarjar_regioes");
      marcar();
      app.abrirFerramenta("assinar_certificado");
      escolher("area");
      assert.equal(app.modoDesenho().classe, "area-carimbo");
      assert.deepEqual(estado.regioes, []);
      marcar();
      app.abrirFerramenta("tarjar_regioes");
      assert.deepEqual(estado.regioes, []);""", _painel("tarjar_regioes", "assinar_certificado"))


@pytest.mark.parametrize("op, todas", [("carimbo_texto", True), ("adicionar_imagem", True), ("assinatura_visual", False)])
def test_a_previa_com_paginas_vazio_marca_o_que_o_servidor_vai_marcar(op, todas):
    executar(PAINEL + """
      app.abrirFerramenta(JSON.parse(process.argv[3]));
      escolher("personalizada");
      form().todos("input").find((i) => i.id.startsWith("param-paginas-")).value = "";
      assert.equal(base.paginaPedida(app.posicaoAssinatura().paginas, 1), JSON.parse(process.argv[4]));""", _painel(op), op, todas)


def test_o_aviso_vai_para_dentro_da_janela_aberta():
    """A janela fica acima de tudo no navegador: fora dela, o aviso aparecia atrás, sumia no celular e o botão dele não respondia."""
    executar("""
      corpo.append(avisos);
      const fechar = [], abrir = (titulo) => base.dialogo(titulo, (_, f) => fechar.push(f));
      base.avisar("Antes.", "ok", { duracao: 0 });
      abrir("Primeira"); abrir("Segunda");
      const [primeira, segunda] = corpo.todos("dialog");
      assert.equal(avisos.pai, segunda);
      base.avisar("Durante.", "ok", { duracao: 0 });
      fechar[0](); assert.equal(avisos.pai, segunda);      // fechou a de baixo
      abrir("Terceira"); fechar[2](); assert.equal(avisos.pai, segunda);
      fechar[1](); assert.equal(avisos.pai, corpo);
      assert.deepEqual(avisos.filhos.map((x) => x.todos("p")[0].textContent), ["Antes.", "Durante."]);""")
