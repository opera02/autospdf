"""Automações: exportar para um arquivo, importar no editor e modelos prontos.

A tela roda no Node (tela_simulada); a prova de que cada modelo faz o que diz passa pelo servidor e pelo núcleo de verdade."""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
import uuid
from pathlib import Path

import httpx
import pytest
from pypdf import PdfReader

from autospdf import automacoes, catalogo, sinteticos
from conftest import URL_NUCLEO
from tela_simulada import executar

P = sinteticos.Pagina
IMAGEM = base64.b64encode(bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                                        "1f15c4890000000a49444154789c6300010000000500010d0a2db40000000049454e44ae426082")).decode()


def _linha(nome: str, passos: list[dict], *, destino: str = "nova_versao", pasta: str | None = None) -> dict:
    """O que o servidor responderia na listagem para uma automação salva com estes passos."""
    agora = dt.datetime(2026, 12, 27, tzinfo=dt.timezone.utc)
    return automacoes.publico({"id": uuid.uuid4(), "nome": nome, "passos": automacoes.validar_passos(passos), "pasta_monitorada": pasta,
                               "destino": destino, "ativa": True, "execucoes": 7, "aceite_assinados": None, "criado_em": agora,
                               "atualizado_em": agora})


# ------------------------------------------------------------------ modelos prontos (catálogo, sem banco)
def test_cada_modelo_passa_pela_validacao_do_servidor():
    modelos = automacoes.modelos(lambda op: True)
    assert 4 <= len(modelos) <= 6
    assert len({m["id"] for m in modelos}) == len(modelos) == len({m["nome"] for m in modelos})
    for m in modelos:
        assert m["descricao"].endswith(".") and len(m["descricao"]) <= 200, m["nome"]
        assert m["falta"] == []
        normalizados = automacoes.validar_passos(m["passos"])
        assert [x["operacao"] for x in normalizados] == [x["operacao"] for x in m["passos"]]
        assert not catalogo.sigilosos(catalogo.OPERACOES[m["passos"][0]["operacao"]]) & set(m["passos"][0]["parametros"])


def test_o_modelo_diz_o_que_falta_nesta_instalacao():
    modelos = automacoes.modelos(lambda op: catalogo.OPERACOES[op].componente != "pdfcraft")
    faltando = {m["id"]: m["falta"] for m in modelos if m["falta"]}
    nome = catalogo.OPERACOES["remover_informacao_oculta"].nome
    assert faltando == {"copia_cliente": [nome], "arquivar": [nome]}


def test_o_modelo_diz_o_que_se_perde_e_o_que_sai():
    d = {m["id"]: m["descricao"].lower() for m in automacoes.modelos(lambda op: True)}
    assert all(x in d["protocolo"] for x in ("links", "marcadores", "comentários", "anexos")), d["protocolo"]
    assert all(x in d["copia_cliente"] for x in ("metadados", "comentários", "anexos", "camadas ocultas")), d["copia_cliente"]


def test_parametros_que_nao_sao_um_objeto_sao_recusados_sem_derrubar_o_servidor():
    for ruim in ([1], "abc", 5):
        with pytest.raises(automacoes.ErroAutomacao):
            automacoes.validar_passos([{"operacao": "girar", "parametros": ruim}])


# ------------------------------------------------------------------ a tela
TELA = r"""
const fs = await import("node:fs");
const dados = JSON.parse(fs.readFileSync(JSON.parse(process.argv[2]), "utf-8"));
const { app, estado } = base;
await import(new URL("ferramentas.js", web));
await import(new URL("automacoes.js", web));
No.prototype.disparar = function (tipo) {
  const ev = { target: this, currentTarget: this, preventDefault() {}, stopPropagation() {} };
  return Promise.all((this.ouvintes[tipo] || []).map((f) => f(ev)));
};
const baixados = [], blobs = [];
No.prototype.click = function () { if (this.disabled) return; if (this.tag === "a") baixados.push(this); return this.disparar("click"); };
No.prototype.scrollIntoView = () => {};
No.prototype.insertBefore = function (n, ref) { const i = this.filhos.indexOf(ref); n.pai = this; this.filhos.splice(i < 0 ? this.filhos.length : i, 0, n); };
No.prototype.getBoundingClientRect = () => ({ top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 });
Object.defineProperty(No.prototype, "isConnected", { get: () => true });
document.removeEventListener = () => {}; window.removeEventListener = () => {};
document.querySelector = (s) => (s === "#avisos" ? avisos : corpo.querySelector(s));
URL.createObjectURL = (b) => { blobs.push(b); return "blob:" + blobs.length; };
URL.revokeObjectURL = () => {};
const pedidos = [];
globalThis.fetch = async (caminho, o = {}) => {
  const metodo = o.method || "GET";
  pedidos.push({ metodo, caminho, corpo: o.body ? JSON.parse(o.body) : null });
  return { ok: true, status: 200, json: async () => (metodo === "GET" && caminho === "/api/v1/automacoes" ? structuredClone(dados.lista) : { id: "novo" }) };
};
const imagemEscolhida = { valor: "" };
app.campoImagemAssinatura = (p) => {
  const campo = new No("div"); campo.append(new No("canvas"));
  return { campo, ler: () => { if (!imagemEscolhida.valor) throw new Error("Escolha uma imagem PNG ou JPEG."); return imagemEscolhida.valor; } };
};
app.carregarArquivos = async () => {};
estado.operacoes = dados.operacoes;
estado.ferramenta = "automatizar";
const painel = new No("div"); painel.setAttribute("id", "painel"); corpo.append(painel);
app.painelFerramentas = () => app.painelAutomacao(painel);
app.painelAutomacao(painel); await esperar();

const porId = (id) => corpo.todos().find((x) => x.id === id);
const passos = () => corpo.todos("li").filter((x) => x.className === "passo-editor");
const texto = () => painel.textContent;
const botaoRotulo = (rotulo, no = corpo) => no.todos("button").find((b) => b.textContent === rotulo || b.getAttribute("aria-label") === rotulo);
const campoDe = (passo, rotulo) => passo.todos("label").find((l) => l.textContent.startsWith(rotulo));
let lidas = 0;
const importar = async (conteudo, tamanho) => {
  const t = typeof conteudo === "string" ? conteudo : JSON.stringify(conteudo);
  const entrada = porId("arquivo-automacao");
  entrada.files = [{ name: "a.json", size: tamanho ?? Buffer.byteLength(t), text: async () => { lidas++; return t; } }];
  await entrada.disparar("change"); await esperar();
};
const salvar = async () => { await porId("form-automacao").disparar("submit"); await esperar(); };
const enviados = () => pedidos.filter((p) => p.metodo === "POST");
const voltar = async () => { await porId("voltar-automacoes").click(); await esperar(); };
const exportar = async (nome) => {
  await botaoRotulo(`Ações da automação “${nome}”`).click();
  await botaoRotulo("Exportar…").click(); await esperar();
  return corpo.todos("dialog").at(-1);
};
const arquivo = (etapas, extra = {}) => ({ formato: "autospdf-automacao", versao: 1, nome: "Vinda de fora", descricao: "", resultado: "nova_versao", etapas, ...extra });
const etapa = (operacao, parametros = {}) => ({ operacao, parametros });
"""


def _na_tela(tmp_path: Path, roteiro: str, lista: list[dict] = (), *, ops: list[str] | None = None, desligadas: tuple = (), modelos=None) -> Path:
    """Roda o roteiro na tela de automações. Devolve a pasta onde ele pode gravar o que o teste vai conferir."""
    modelos = automacoes.modelos(lambda op: op not in desligadas) if modelos is None else modelos
    usadas = set(ops or []) | {x["operacao"] for a in lista for x in a["passos"]} | {x["operacao"] for m in modelos for x in m["passos"]}
    operacoes = [o | {"disponivel": o["id"] not in desligadas} for o in catalogo.catalogo_publico() if o["id"] in usadas | {"executar_automacao"}]
    dados = tmp_path / "dados.json"
    dados.write_text(json.dumps({"operacoes": operacoes, "lista": {"automacoes": list(lista), "modelos": modelos,
                                 "operacoes_permitidas": automacoes.operacoes_permitidas()}}), encoding="utf-8")
    executar(TELA + f"const saida = {json.dumps(tmp_path.as_posix())};\n" + roteiro, dados.as_posix())
    return tmp_path


PROTEGIDA = [{"operacao": "tarjar_texto", "parametros": {"termos": "Fulano de Tal", "rasterizar": False}},
             {"operacao": "proteger_senha", "parametros": {"senha": "segredo-123", "senha_proprietario": "dono-456", "impedir_copia": True}}]


def test_o_arquivo_exportado_leva_as_etapas_e_nada_do_que_e_desta_instalacao(tmp_path):
    a = _linha("Preparar: <b>cliente</b> / 2026?", PROTEGIDA, destino="novo_documento", pasta="/Clientes/Fulano")
    saida = _na_tela(tmp_path, """
      const d = await exportar(dados.lista.automacoes[0].nome);
      for (const x of ["Ficam de fora", "pasta monitorada", "••••", "Termos", "Senha para abrir", "Confira"]) assert.ok(d.textContent.includes(x), x + " em " + d.textContent);
      assert.equal(blobs.length, 0, "nada é baixado antes de a pessoa mandar");
      await botaoRotulo("Baixar arquivo", d).click(); await esperar();
      assert.equal(baixados.length, 1);
      assert.equal(baixados[0].getAttribute("download"), "Preparar_ _b_cliente__b_ _ 2026_.json");
      fs.writeFileSync(saida + "/exportado.json", await blobs[0].text());
      assert.equal(pedidos.filter((p) => p.metodo !== "GET").length, 0);""", [a])
    bruto = (saida / "exportado.json").read_text(encoding="utf-8")
    for proibido in ("Fulano", "segredo-123", "dono-456", "/Clientes", a["id"], "execucoes", "pasta", "aceite", "assinados", "criado_em", "ativa"):
        assert proibido not in bruto, proibido
    d = json.loads(bruto)
    assert set(d) == {"formato", "versao", "nome", "descricao", "resultado", "etapas"}
    assert (d["formato"], d["versao"], d["nome"], d["resultado"]) == ("autospdf-automacao", 1, a["nome"], "novo_documento")
    assert d["descricao"] == "Etapas: Tarjar texto; Proteger com senha."
    assert [set(e) for e in d["etapas"]] == [{"operacao", "parametros"}] * 2
    assert d["etapas"][0]["parametros"]["termos"] == "••••" and d["etapas"][1]["parametros"]["senha"] == "••••"
    assert d["etapas"][1]["parametros"]["impedir_copia"] is True


def test_a_exportacao_mascara_por_conta_propria_e_nao_leva_etapa_desconhecida_com_opcoes(tmp_path):
    a = _linha("Antiga", PROTEGIDA)
    a["passos"][0]["parametros"]["termos"] = "veio sem máscara"
    a["passos"].append({"operacao": "ferramenta_que_saiu", "nome": "ferramenta_que_saiu", "parametros": {"senha": "selado:abc"}})
    saida = _na_tela(tmp_path, """
      const d = await exportar("Antiga");
      assert.ok(d.textContent.includes("ferramenta_que_saiu"), d.textContent);
      await botaoRotulo("Baixar arquivo", d).click(); await esperar();
      fs.writeFileSync(saida + "/exportado.json", await blobs[0].text());""", [a])
    bruto = (saida / "exportado.json").read_text(encoding="utf-8")
    assert "veio sem máscara" not in bruto and "selado:" not in bruto
    assert json.loads(bruto)["etapas"][-1] == {"operacao": "ferramenta_que_saiu", "parametros": {}}


def test_o_arquivo_recusado_diz_por_que_e_nao_abre_o_editor(tmp_path):
    _na_tela(tmp_path, """
      const recusa = async (conteudo, motivo, tamanho) => {
        await importar(conteudo, tamanho);
        assert.equal(porId("form-automacao"), undefined, "abriu o editor: " + motivo);
        const aviso = porId("erro-importar").textContent;
        assert.ok(aviso.includes(motivo), `esperava “${motivo}” em “${aviso}”`);
      };
      await recusa("%PDF-1.7", "não é um arquivo de automação");
      await recusa("[1,2]", "não é um arquivo de automação");
      await recusa("null", "não é um arquivo de automação");
      await recusa({ formato: "outro", versao: 1 }, "não é um arquivo de automação");
      await recusa(arquivo([etapa("girar")], { versao: 2 }), "versão mais nova");
      await recusa(arquivo([etapa("girar")], { versao: "1" }), "não é um arquivo de automação");
      await recusa(arquivo([]), "1 a 10 etapas");
      await recusa(arquivo(Array(11).fill(etapa("girar"))), "1 a 10 etapas");
      await recusa(arquivo({ length: 1 }), "1 a 10 etapas");
      await recusa(arquivo([null]), "Etapa 1");
      await recusa(arquivo([etapa("girar"), { operacao: 7, parametros: {} }]), "Etapa 2");
      await recusa(arquivo([etapa("<img src=x>")]), "Etapa 1");
      await recusa(arquivo([etapa("girar", [1])]), "Etapa 1");
      await recusa(arquivo([etapa("girar")], { nome: { a: 1 } }), "nome");
      const antes = lidas;
      await recusa(arquivo([etapa("girar")]), "grande demais", 50 * 1024 * 1024);
      assert.equal(lidas, antes, "o arquivo grande não chega a ser lido");
      assert.equal(enviados().length, 0);""", ops=["girar"])


def test_o_que_esta_instalacao_nao_tem_e_dito_etapa_por_etapa(tmp_path):
    _na_tela(tmp_path, """
      await importar('{"formato":"autospdf-automacao","versao":1,"nome":"' + "N".repeat(300) + '","resultado":"apagar_tudo","pasta_monitorada":"/x",'
        + '"etapas":[{"operacao":"girar","parametros":{"angulo":"45","brilho":3,"__proto__":{"x":1},"destino":"novo_documento"}},'
        + '{"operacao":"voar","parametros":{}},{"operacao":"comparar","parametros":{}},{"operacao":"sanitizar","parametros":{"remover_links":"sim"}},'
        + '{"operacao":"ocr","parametros":{"idiomas":["por","klingon"]}}]}');
      assert.equal(passos().length, 5);
      assert.equal(porId("auto-nome").value.length, 100);
      const notas = porId("notas-rascunho").textContent;
      for (const x of ["Etapa 1", "Ângulo", "brilho", "Etapa 2", "voar", "não existe", "Etapa 3", "não pode fazer parte", "Etapa 4", "desligada", "Remover links",
        "Etapa 5", "klingon", "ignoradas"]) assert.ok(notas.includes(x), `falta “${x}” em “${notas}”`);
      assert.ok(!notas.includes("“destino”") && !notas.includes("Etapa 6") && ({}).x === undefined, notas);
      assert.equal(porId("auto-destino-nova_versao").checked, true);
      assert.equal(porId("auto-monitorar").checked, false);
      await salvar();
      assert.equal(enviados().length, 0, "não salva com etapa que a instalação não tem");
      assert.ok(porId("erro-automacao").textContent.includes("Passo 2"), porId("erro-automacao").textContent);
      for (const i of [3, 2, 1]) { await botaoRotulo(passos()[i].todos("button").map((b) => b.getAttribute("aria-label")).find((r) => r.startsWith("Remover o passo")), passos()[i]).click(); }
      await salvar();
      const c = enviados()[0].corpo;
      assert.deepEqual(c.passos.map((p) => p.operacao), ["girar", "ocr"]);
      assert.deepEqual(c.passos[1].parametros.idiomas, ["por"]);
      assert.ok(!("brilho" in c.passos[0].parametros) && !("pasta_monitorada" in c) && c.destino === "nova_versao" && c.processar_assinados === false);""",
             ops=["girar", "comparar", "sanitizar", "ocr"], desligadas=("sanitizar",), modelos=[])


def test_o_valor_sigiloso_nao_vem_do_arquivo_e_precisa_ser_digitado(tmp_path):
    saida = _na_tela(tmp_path, """
      await importar(arquivo([etapa("proteger_senha", { senha: "escrita à mão no arquivo", impedir_copia: true })]));
      assert.ok(porId("notas-rascunho"), porId("erro-importar") && porId("erro-importar").textContent);
      assert.ok(porId("notas-rascunho").textContent.includes("Senha para abrir"));
      const senha = campoDe(passos()[0], "Senha para abrir").querySelector("input");
      assert.equal(senha.value, "");
      await salvar();
      assert.equal(enviados().length, 0);
      assert.ok(porId("erro-automacao").textContent.includes("Senha para abrir"), porId("erro-automacao").textContent);
      senha.value = "nova-senha";
      await salvar();
      assert.equal(enviados()[0].corpo.passos[0].parametros.senha, "nova-senha");""", ops=["proteger_senha"], modelos=[])
    assert saida


def test_etapa_com_imagem_pede_a_imagem_de_novo_e_salva(tmp_path):
    """A imagem é sigilosa: não vai no arquivo. O campo dela não é de texto, e o editor precisa ler a escolha."""
    _na_tela(tmp_path, """
      await importar(arquivo([etapa("adicionar_imagem", { imagem: "••••" })]));
      await salvar();
      assert.equal(enviados().length, 0);
      imagemEscolhida.valor = "data:image/png;base64,AAAA";
      await salvar();
      assert.equal(enviados()[0].corpo.passos[0].parametros.imagem, "data:image/png;base64,AAAA");""", ops=["adicionar_imagem"], modelos=[])


IDA_E_VOLTA = [
    {"operacao": "reorganizar_paginas", "parametros": {"modo": "DUPLICATE", "copias": 3}},
    {"operacao": "numerar_paginas", "parametros": {"texto": "Fls. {n}", "posicao": "superior_direito", "inicio": 4, "cor": "#102030"}},
    {"operacao": "metadados", "parametros": {"autor": "Escritório", "apagar": ["titulo"]}},
    {"operacao": "editar_marcadores", "parametros": {"marcadores": [{"titulo": "Início", "pagina": 1, "filhos": []}]}},
    {"operacao": "marca_dagua", "parametros": {"texto": "CÓPIA", "opacidade": 0.5}},
    {"operacao": "recortar", "parametros": {"como": "medidas", "cortar_cima": 10}},
    {"operacao": "comprimir", "parametros": {"metodo": "tamanho", "tamanho": 2.5, "unidade": "MB"}},
    {"operacao": "tarjar_texto", "parametros": {"tipos": ["cpf"], "termos": "segredo"}},
    {"operacao": "ocr", "parametros": {"idiomas": ["por", "eng"], "endireitar": True}},
    {"operacao": "dividir", "parametros": {"paginas": "2"}},
]


def test_o_arquivo_exportado_volta_igual(tmp_path):
    a = _linha("Ida e volta", IDA_E_VOLTA, destino="novo_documento")
    saida = _na_tela(tmp_path, """
      const d = await exportar("Ida e volta");
      await botaoRotulo("Baixar arquivo", d).click(); await esperar();
      const exportado = await blobs[0].text();
      await importar(exportado);
      assert.ok(porId("notas-rascunho").textContent.includes("Marcadores"), porId("notas-rascunho").textContent);
      campoDe(passos()[7], "Termos").querySelector("textarea").value = "outro segredo";
      await salvar();
      assert.equal(enviados().length, 1, porId("erro-automacao") && porId("erro-automacao").textContent);
      fs.writeFileSync(saida + "/voltou.json", JSON.stringify(enviados()[0].corpo));""", [a], modelos=[])
    voltou = json.loads((saida / "voltou.json").read_text(encoding="utf-8"))
    assert voltou["destino"] == "novo_documento" and voltou["nome"] == "Ida e volta"
    de_novo = _linha(voltou["nome"], voltou["passos"], destino=voltou["destino"])
    assert de_novo["passos"] == a["passos"]


def test_editar_uma_automacao_guarda_o_que_o_editor_nao_mostra(tmp_path):
    a = _linha("Com marcadores", IDA_E_VOLTA[3:5])
    _na_tela(tmp_path, """
      await botaoRotulo("Ações da automação “Com marcadores”").click();
      await botaoRotulo("Editar…").click(); await esperar();
      await porId("passos-editor").disparar("change");
      await salvar();
      const c = pedidos.filter((p) => p.metodo === "PATCH")[0].corpo;
      assert.deepEqual(c.passos[0].parametros.marcadores, [{ titulo: "Início", pagina: 1, filhos: [] }]);""", [a], modelos=[])


def test_o_modelo_abre_o_editor_preenchido_pela_lista_vazia_e_ao_criar(tmp_path):
    saida = _na_tela(tmp_path, """
      assert.ok(texto().includes("Começar de um modelo"));
      const m = dados.lista.modelos.find((x) => x.id === "protocolo");
      assert.ok(porId("modelo-protocolo").textContent.includes(m.descricao));
      await porId("modelo-protocolo").click(); await esperar();
      assert.equal(porId("auto-nome").value, m.nome);
      assert.deepEqual(passos().length, 2);
      assert.ok(porId("notas-rascunho").textContent.includes(m.descricao));
      assert.equal(enviados().length, 0, "abrir o modelo não salva nada");
      await salvar();
      fs.writeFileSync(saida + "/protocolo.json", JSON.stringify(enviados()[0].corpo.passos));
      // ao criar do zero, os modelos ficam à mão até haver um passo
      await porId("nova-automacao").click(); await esperar();
      const bloco = porId("modelos-editor");
      assert.ok(bloco && !bloco.hidden);
      porId("auto-nome").value = "Meu nome"; await porId("auto-nome").disparar("input");
      await porId("modelo-numerar").click(); await esperar();
      assert.equal(porId("auto-nome").value, "Meu nome");
      assert.equal(passos().length, 1);
      assert.ok(porId("modelos-editor").hidden);""")
    enviado = json.loads((saida / "protocolo.json").read_text(encoding="utf-8"))
    modelo = next(m for m in automacoes.modelos(lambda op: True) if m["id"] == "protocolo")
    assert automacoes.validar_passos(enviado) == automacoes.validar_passos(modelo["passos"])


def test_todo_modelo_salvo_pela_tela_e_o_que_o_modelo_diz(tmp_path):
    saida = _na_tela(tmp_path, """
      const tudo = [];
      for (const m of dados.lista.modelos) {
        await porId("modelo-" + m.id).click(); await esperar();
        await salvar();
        tudo.push(enviados().at(-1).corpo);
      }
      fs.writeFileSync(saida + "/modelos.json", JSON.stringify(tudo));""")
    enviados = json.loads((saida / "modelos.json").read_text(encoding="utf-8"))
    for m, corpo in zip(automacoes.modelos(lambda op: True), enviados, strict=True):
        assert corpo["nome"] == m["nome"] and corpo["destino"] == "nova_versao"
        assert automacoes.validar_passos(corpo["passos"]) == automacoes.validar_passos(m["passos"]), m["id"]


def test_modelo_com_funcao_desligada_diz_o_que_falta(tmp_path):
    _na_tela(tmp_path, """
      const b = porId("modelo-arquivar");
      assert.ok(b.disabled && b.textContent.includes("Falta nesta instalação: Remover informação oculta."), b.textContent);
      await b.click(); await esperar();
      assert.equal(porId("form-automacao"), undefined);""", desligadas=("remover_informacao_oculta",))


REMOVER = """const remover = (i) => passos()[i].todos("button").find((b) => (b.getAttribute("aria-label") || "").startsWith("Remover o passo")).click();
"""


def test_as_notas_acompanham_a_numeracao_das_etapas(tmp_path):
    """Tirada a etapa que não existe aqui, a nota da seguinte apontava para uma etapa certa, e a errada ficava sem nota."""
    _na_tela(tmp_path, REMOVER + """
      await importar(arquivo([etapa("voar"), etapa("marca_dagua", { texto: "A", opacidade: 7 }), etapa("marca_dagua", { texto: "B" })]));
      await remover(0);
      const n = porId("notas-rascunho").textContent;
      assert.ok(n.includes("Etapa 1 (Marca d'água): o valor") && !n.includes("voar"), n);""", ops=["marca_dagua"], modelos=[])


@pytest.mark.parametrize("categorias", [["categoria-nova"], []])
def test_escolhas_desconhecidas_nao_viram_as_de_sempre(tmp_path, categorias):
    """Sem nenhuma escolha conhecida, o editor marcava todas as de sempre, e a automação passava a apagar o que o arquivo não pedia."""
    _na_tela(tmp_path, """
      await importar(arquivo([etapa("remover_informacao_oculta", { categorias: %s })]));
      await salvar();
      assert.equal(enviados().length, 0, JSON.stringify(enviados()[0]?.corpo.passos));""" % json.dumps(categorias), ops=["remover_informacao_oculta"], modelos=[])


def test_arquivo_com_opcoes_demais_nao_trava_nem_some(tmp_path):
    _na_tela(tmp_path, """
      const p = {}; for (let i = 0; i < 180000; i++) p["a" + i.toString(36)] = 1;
      await importar(arquivo([etapa("girar", p)])).catch(() => {});
      const notas = porId("notas-rascunho");
      assert.ok(notas, "a tela não disse nada");
      assert.ok(notas.todos("li").length <= 40 && notas.textContent.includes("179.980"), notas.textContent.slice(-200));""", ops=["girar"], modelos=[])


def test_o_leitor_de_tela_ouve_as_notas(tmp_path):
    _na_tela(tmp_path, """
      await importar(arquivo([etapa("girar", { angulo: "45" })]));
      assert.ok((porId("auto-nome").getAttribute("aria-describedby") || "").includes("notas-rascunho"));""", ops=["girar"], modelos=[])


def test_trocar_de_modelo_troca_o_nome_sugerido(tmp_path):
    """Escolhido um modelo e depois outro, ficava salva uma automação com o nome do primeiro e os passos do segundo."""
    _na_tela(tmp_path, REMOVER + """
      await porId("nova-automacao").click(); await esperar();
      await porId("modelo-protocolo").click(); await esperar();
      await remover(1); await remover(0);
      assert.ok(porId("notas-rascunho").hidden, "a nota do modelo tirado continua na tela");
      await porId("modelo-numerar").click(); await esperar();
      assert.equal(porId("auto-nome").value, "Numerar as folhas dos autos");""")


def test_a_importacao_que_demora_nao_apaga_o_que_se_digitava(tmp_path):
    _na_tela(tmp_path, """
      let soltar; const t = JSON.stringify(arquivo([etapa("girar")]));
      const entrada = porId("arquivo-automacao");
      entrada.files = [{ name: "a.json", size: t.length, text: () => new Promise((r) => { soltar = () => r(t); }) }];
      const andando = entrada.disparar("change"); await esperar();
      await porId("nova-automacao").click(); await esperar();
      porId("auto-nome").value = "Rotina nova"; await porId("auto-nome").disparar("input");
      soltar(); await andando; await esperar();
      assert.equal(porId("auto-nome").value, "Rotina nova");""", ops=["girar"], modelos=[])


def test_o_nome_longo_nao_e_cortado_no_meio_de_um_caractere(tmp_path):
    _na_tela(tmp_path, """
      await importar(arquivo([etapa("girar")], { nome: "a".repeat(99) + "\\u{1F4C4} fim" }));
      await salvar();
      assert.ok(enviados()[0].corpo.nome.isWellFormed());""", ops=["girar"], modelos=[])


# ------------------------------------------------------------------ os modelos de verdade, com o núcleo
def _a_executar() -> bytes:
    """Duas folhas em papel carta, com metadados e uma anotação: o que cada modelo promete mudar."""
    from pypdf import PdfWriter
    from pypdf.annotations import Text
    from pypdf.generic import RectangleObject

    w = PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf([P().texto(72, 700, f"Peticao folha {i}", 20) for i in (1, 2)], "Titulo secreto")))
    for pagina in w.pages:
        pagina.mediabox = RectangleObject([0, 0, 612, 792])   # papel carta
    w.add_metadata({"/Author": "Autor secreto", "/Subject": "Assunto secreto"})
    w.add_annotation(0, Text(rect=(100, 100, 120, 120), text="Nota interna"))
    s = io.BytesIO()
    w.write(s)
    return s.getvalue()


def _so_imagem() -> bytes:
    """Uma página digitalizada de mentira: o núcleo desenha a página de texto como figura e a devolve dentro de um PDF."""
    pdf = sinteticos.montar_pdf([P().texto(72, 700, "PROCURACAO PARTICULAR", 32).texto(72, 620, "OUTORGANTE MARIA DA SILVA", 24)])
    figura = httpx.post(f"{URL_NUCLEO}/api/v1/convert/pdf/img", files={"fileInput": ("a.pdf", pdf, "application/pdf")},
                        data={"imageFormat": "png", "singleOrMultiple": "single", "colorType": "greyscale", "dpi": "200", "pageNumbers": "all"}, timeout=60)
    figura.raise_for_status()
    r = httpx.post(f"{URL_NUCLEO}/api/v1/convert/img/pdf", files={"fileInput": ("a.png", figura.content, "image/png")},
                   data={"fitOption": "maintainAspectRatio", "colorType": "greyscale", "autoRotate": "false"}, timeout=60)
    r.raise_for_status()
    return r.content


def _executar(u, executor, modelo_id: str, dados: bytes | None = None) -> tuple[PdfReader, dict, int]:
    modelo = next(m for m in u.get("/api/v1/automacoes").json()["modelos"] if m["id"] == modelo_id)
    assert modelo["falta"] == [], modelo
    r = u.post("/api/v1/automacoes", json={"nome": modelo["nome"], "passos": modelo["passos"]})
    assert r.status_code == 201, r.text
    aid = r.json()["id"]   # pelo nome viria a de outro teste, que pode ter outros passos
    r = u.enviar(f"{modelo_id}.pdf", dados or _a_executar())
    assert r.status_code == 201, r.text
    _, t = u.operar("executar_automacao", [r.json()["versao_atual"]["id"]], executor, automacao=aid)
    assert t["estado"] == "concluido", t
    conteudo = u.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    return PdfReader(io.BytesIO(conteudo)), t["resultado"]["conferencia"], len(conteudo)


def test_modelo_preparar_para_protocolo_sai_em_a4_e_cabe_no_tamanho(contas, executor):
    pdf, _, tamanho = _executar(contas["ana"], executor, "protocolo")
    assert len(pdf.pages) == 2 and tamanho <= 3_000_000
    for pagina in pdf.pages:
        assert (round(float(pagina.mediabox.width)), round(float(pagina.mediabox.height))) == (595, 842)
    assert "Peticao folha 2" in pdf.pages[1].extract_text()


def test_modelo_numerar_as_folhas_escreve_o_numero_no_alto(contas, executor):
    pdf, _, _ = _executar(contas["ana"], executor, "numerar")
    assert [f"Fls. {i}" in p.extract_text() for i, p in enumerate(pdf.pages, 1)] == [True, True]


def _com_o_que_e_interno() -> bytes:
    from pypdf import PdfWriter
    from pypdf.annotations import Link, Text

    w = PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf([P().texto(72, 700, f"Peticao folha {i}", 20) for i in (1, 2)], "Titulo")))
    w.add_annotation(0, Text(rect=(100, 100, 120, 120), text="NOTA INTERNA: nao mostrar ao cliente"))
    w.add_annotation(0, Link(rect=(72, 690, 300, 720), target_page_index=1))
    w.add_attachment("minuta-interna.txt", b"estrategia sigilosa")
    w.add_outline_item("Dos fatos", 0)
    s = io.BytesIO()
    w.write(s)
    return s.getvalue()


def _anotacoes(pdf: PdfReader) -> list[str]:
    return [a.get_object()["/Subtype"] for p in pdf.pages for a in p.get("/Annots") or []]


def test_a_copia_para_o_cliente_nao_leva_nota_interna_nem_anexo(contas, executor):
    """O modelo só tirava os metadados: a nota interna e a minuta anexada iam junto para o cliente, e nada na tela dizia."""
    pdf, conf, _ = _executar(contas["ana"], executor, "copia_cliente", _com_o_que_e_interno())
    assert _anotacoes(pdf) == ["/Link"] and not list(pdf.attachments) and [o.title for o in pdf.outline] == ["Dos fatos"], conf
    assert all("CÓPIA" in p.extract_text() for p in pdf.pages)


def test_preparar_para_protocolo_nao_apaga_nada_de_quem_ja_esta_em_a4(contas, executor):
    """A ferramenta de tamanho refaz o documento: um PDF em A4 perdia links, marcadores, notas e anexos sem precisar e sem aviso."""
    dados = _com_o_que_e_interno()
    ana, modelo = contas["ana"], next(m for m in contas["ana"].get("/api/v1/automacoes").json()["modelos"] if m["id"] == "protocolo")
    aid = ana.post("/api/v1/automacoes", json={"nome": modelo["nome"], "passos": modelo["passos"]}).json()["id"]
    _, t = ana.operar("executar_automacao", [ana.enviar("Em A4.pdf", dados).json()["versao_atual"]["id"]], executor, automacao=aid)
    assert t["estado"] == "concluido" and not t["resultado"]["saidas"], t
    assert [p["conferencia"] for p in t["resultado"]["conferencia"]["passos"]] == ["sem_mudanca"] * 2, t["resultado"]


def test_modelo_copia_para_o_cliente_marca_e_tira_os_metadados(contas, executor):
    pdf, _, _ = _executar(contas["ana"], executor, "copia_cliente")
    assert all("CÓPIA" in p.extract_text() for p in pdf.pages)
    assert "secreto" not in json.dumps({k: str(v) for k, v in (pdf.metadata or {}).items()})
    assert not set(pdf.metadata or {}) & {"/Title", "/Author", "/Subject", "/Keywords", "/Creator"}
    assert pdf.xmp_metadata is None


def test_modelo_arquivar_sai_sem_o_que_estava_escondido(contas, executor):
    pdf, _, _ = _executar(contas["ana"], executor, "arquivar")
    assert not set(pdf.metadata or {}) & {"/Title", "/Author", "/Subject"}
    assert not any(p.get("/Annots") for p in pdf.pages)
    assert "Peticao folha 1" in pdf.pages[0].extract_text()


def test_modelo_digitalizado_pesquisavel_le_e_comprime(contas, executor):
    digitalizado = _so_imagem()
    assert not PdfReader(io.BytesIO(digitalizado)).pages[0].extract_text().strip()
    pdf, _, _ = _executar(contas["ana"], executor, "pesquisavel", digitalizado)
    assert "PROCURACAO" in pdf.pages[0].extract_text().upper()
