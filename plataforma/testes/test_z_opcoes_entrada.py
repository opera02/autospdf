"""Entrada de arquivos: ZIP aberto no navegador e imagens WebP, GIF e BMP convertidas antes do envio.

Os módulos da tela rodam no Node, com o descompactador de verdade dele. Os ZIP são montados byte a byte, para dar controle do que um arquivo
hostil declara."""

from __future__ import annotations

import base64
import re
import struct
import zlib

import pytest

from autospdf.ajuda import AJUDA
from tela_simulada import WEB, executar

MB = 1024 * 1024


def montar(*entradas: dict, comentario: bytes = b"") -> str:
    """Um ZIP em base64. Cada entrada: nome (str vai em UTF-8 com a marca; bytes vai cru, sem ela) e, para mentir, metodo, marcas, extra,
    comprimido, tamanho, crc e desloc."""
    corpo, central = bytearray(), bytearray()
    for e in entradas:
        nome, dados, metodo = e["nome"], e.get("dados", b"conteudo"), e.get("metodo", 8)
        marcas = e.get("marcas", 0x800 if isinstance(nome, str) else 0)
        nome = nome.encode("utf-8") if isinstance(nome, str) else nome
        if "comprimido" in e:
            comprimido = e["comprimido"]
        elif metodo == 8:
            c = zlib.compressobj(9, zlib.DEFLATED, -15)
            comprimido = c.compress(dados) + c.flush()
        else:
            comprimido = dados
        crc, tamanho, extra = e.get("crc", zlib.crc32(dados)), e.get("tamanho", len(dados)), e.get("extra", b"")
        desloc = e.get("desloc", len(corpo))
        if "desloc" not in e:
            corpo += struct.pack("<IHHHIIIIHH", 0x04034B50, 20, marcas, metodo, 0, crc, len(comprimido), tamanho, len(nome), 0) + nome + comprimido
        central += struct.pack("<IHHHHIIIIHHHHHII", 0x02014B50, 20, 20, marcas, metodo, 0, crc, e.get("comp_declarado", len(comprimido)), tamanho,
                               len(nome), len(extra), 0, 0, 0, 0, desloc) + nome + extra
    fim = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entradas), len(entradas), len(central), len(corpo), len(comentario)) + comentario
    return base64.b64encode(bytes(corpo + central) + fim).decode("ascii")


def campo_unicode(nome_cru: bytes, nome: str, *, crc: int | None = None) -> bytes:
    dados = struct.pack("<BI", 1, zlib.crc32(nome_cru) if crc is None else crc) + nome.encode("utf-8")
    return struct.pack("<HH", 0x7075, len(dados)) + dados


def b64(dados: bytes) -> str:
    return base64.b64encode(dados).decode("ascii")


BYTES = r"""
const deB64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
const zip = (s, nome = "x.zip") => new File([deB64(s)], nome);
"""

MODULO = BYTES + r"""
const { listarZip, extrairDoZip, LIMITES_ZIP, ZipRecusado } = await import(new URL("abrir_zip.js", web));
const listar = (s, limites = {}) => listarZip(zip(s), { ...LIMITES_ZIP, ...limites });
"""


def no_modulo(roteiro: str, *dados) -> None:
    executar(MODULO + roteiro, *dados)


# ---------------------------------------------------------------------------- nomes
def test_os_nomes_vem_certos_de_utf8_cp850_e_do_campo_unicode():
    cru = b"replica.pdf"
    arquivo = montar({"nome": "Petição inicial.pdf"},
                     {"nome": "Procuração e Declaração.pdf".encode("cp850")},
                     {"nome": cru, "extra": campo_unicode(cru, "Réplica.pdf")},
                     {"nome": b"outro.pdf", "extra": campo_unicode(b"outro.pdf", "Trocado.pdf", crc=1)})   # CRC de outro nome: não vale
    no_modulo("""
      const { itens } = await listar(JSON.parse(process.argv[2]));
      assert.deepEqual(itens.map((i) => i.caminho), ["Petição inicial.pdf", "Procuração e Declaração.pdf", "Réplica.pdf", "outro.pdf"]);
      assert.deepEqual(itens.map((i) => i.motivo), ["", "", "", ""]);""", arquivo)


def test_a_tabela_de_acentos_sem_marca_e_a_cp850_inteira():
    nomes = [bytes(range(i, i + 32)) + b".pdf" for i in range(0x80, 0x100, 32)]
    no_modulo("""
      const { itens } = await listar(JSON.parse(process.argv[2]));
      assert.deepEqual(itens.map((i) => i.caminho), JSON.parse(process.argv[3]));""",
              montar(*({"nome": n} for n in nomes)), [n.decode("cp850") for n in nomes])


def test_o_zip_feito_no_mac_tem_utf8_sem_marca():
    arquivo = montar({"nome": "Ação.pdf".encode(), "dados": b"a"}, {"nome": b"__MACOSX/._x.pdf"})
    no_modulo("""
      const { itens } = await listar(JSON.parse(process.argv[2]));
      assert.deepEqual(itens.map((i) => i.caminho), ["Ação.pdf"]);""", arquivo)


def test_arquivos_do_sistema_e_pastas_nao_contam():
    arquivo = montar({"nome": "docs/", "dados": b"", "metodo": 0}, {"nome": "docs/a.pdf"}, {"nome": "__MACOSX/docs/._a.pdf"},
                     {"nome": "docs/.DS_Store"}, {"nome": "Thumbs.db"}, {"nome": "docs/desktop.ini"}, {"nome": "vazia/", "dados": b"", "metodo": 0})
    no_modulo("""
      const r = await listar(JSON.parse(process.argv[2]));
      assert.deepEqual(r.itens.map((i) => i.caminho), ["docs/a.pdf"]);
      assert.deepEqual([r.itens[0].nome, r.itens[0].pastas], ["a.pdf", ["docs"]]);
      assert.equal(r.ignorados, 4);""", arquivo)


# ---------------------------------------------------------------------------- conteúdo
def test_o_que_sai_e_igual_ao_que_entrou_compactado_ou_nao():
    grande = bytes(range(256)) * 9000   # várias fatias de leitura
    arquivo = montar({"nome": "a.pdf", "dados": grande}, {"nome": "b.pdf", "dados": b"sem compactar", "metodo": 0})
    no_modulo("""
      const z = zip(JSON.parse(process.argv[2])), { itens } = await listarZip(z);
      const bytes = async (i) => new Uint8Array(await (await extrairDoZip(z, itens[i])).arrayBuffer());
      assert.deepEqual(await bytes(0), Uint8Array.from({ length: 256 * 9000 }, (_, i) => i % 256));
      assert.equal(new TextDecoder().decode(await bytes(1)), "sem compactar");""", arquivo)


@pytest.mark.parametrize("entrada, motivo", [
    ({"nome": "../fora.pdf"}, r"sair da pasta"),
    ({"nome": "a/../../fora.pdf"}, r"sair da pasta"),
    ({"nome": "pasta\\a.pdf"}, r"barra invertida"),
    ({"nome": "a\x07b.pdf"}, r"caractere de controle"),
    ({"nome": "contrato‮fdp.exe"}, r"caractere de controle"),
    ({"nome": "/etc/a.pdf"}, r"caminho absoluto"),
    ({"nome": "C:/a.pdf"}, r"caminho absoluto"),
    ({"nome": "a.pdf", "marcas": 0x801}, r"senha"),
    ({"nome": "a.pdf", "metodo": 99, "comprimido": b"xx"}, r"senha"),
    ({"nome": "a.pdf", "metodo": 12, "comprimido": b"xx"}, r"compactado de um jeito"),
    ({"nome": "dentro.ZIP"}, r"ZIP dentro de ZIP"),
    ({"nome": "a.pdf", "dados": b""}, r"está vazio"),
    ({"nome": "a.pdf", "tamanho": 0xFFFFFFFF}, r"ZIP64"),
])
def test_entrada_hostil_fica_de_fora_com_o_motivo_e_as_outras_entram(entrada, motivo):
    arquivo = montar(entrada, {"nome": "ok/boa.pdf"})
    no_modulo("""
      const { itens } = await listar(JSON.parse(process.argv[2]));
      assert.equal(itens.length, 2);
      assert.match(itens[0].motivo, new RegExp(JSON.parse(process.argv[3])));
      assert.ok(!/[\\u0000-\\u001f\\u202e]/.test(itens[0].caminho), "o nome mostrado não leva o caractere perigoso");
      assert.equal(itens[1].motivo, "");""", arquivo, motivo)


def test_o_zip_do_powershell_separa_as_pastas_com_barra_invertida():
    """O Compress-Archive do Windows grava assim. Vale só quando o ZIP inteiro não tem nenhuma barra normal; o resto das conferências não muda."""
    arquivo = montar({"nome": "Docs\\a.pdf"}, {"nome": "Docs\\Provas\\b.pdf"}, {"nome": "Docs\\vazia\\", "dados": b"", "metodo": 0},
                     {"nome": "..\\fora.pdf"}, {"nome": "\\raiz.pdf"})
    no_modulo("""
      const { itens } = await listar(JSON.parse(process.argv[2]));
      assert.deepEqual(itens.slice(0, 2).map((i) => [i.pastas.join("/"), i.nome, i.motivo]), [["Docs", "a.pdf", ""], ["Docs/Provas", "b.pdf", ""]]);
      assert.equal(itens.length, 4);
      assert.match(itens[2].motivo, /sair da pasta/); assert.match(itens[3].motivo, /caminho absoluto/);""", arquivo)


def _zip64() -> str:
    d = bytearray(base64.b64decode(montar({"nome": "a.pdf"})))
    d[-12:-6] = b"\xff\xff\xff\xff\xff\xff"   # contagem e tamanho do diretório: valores que mandam procurar o registro ZIP64
    return b64(bytes(d))


def _dividido() -> str:
    d = bytearray(base64.b64decode(montar({"nome": "a.pdf"})))
    d[-18] = 1
    return b64(bytes(d))


@pytest.mark.parametrize("arquivo, motivo", [
    (b64(base64.b64decode(montar({"nome": "a.pdf"}))[:-9]), r"incompleto|não é um ZIP"),
    (b64(b"isto nao e um zip" * 40), r"não é um ZIP"),
    (b64(b""), r"não é um ZIP"),
    (_zip64(), r"ZIP64"),
    (_dividido(), r"dividido"),
    (montar({"nome": "a.pdf"}, {"nome": "b.pdf", "desloc": 0}), r"sobrepostos"),
    (montar({"nome": "a.pdf", "comp_declarado": 400}, {"nome": "b.pdf"}), r"sobrepostos"),
    (montar({"nome": "a.pdf", "comp_declarado": 10**6}), r"sobrepostos|danificado"),
    (montar(), r"está vazio"),
])
def test_zip_que_nao_da_para_abrir_e_recusado_inteiro(arquivo, motivo):
    no_modulo("""
      await assert.rejects(listar(JSON.parse(process.argv[2])), (e) => e instanceof ZipRecusado && new RegExp(JSON.parse(process.argv[3])).test(e.message));""",
              arquivo, motivo)


def test_o_diretorio_que_aponta_para_fora_e_recusado():
    d = base64.b64decode(montar({"nome": "a.pdf"}))
    no_modulo("""
      const d = deB64(JSON.parse(process.argv[2])), fim = d.length - 22;
      new DataView(d.buffer).setUint32(fim + 16, 9999, true);
      await assert.rejects(listarZip(new File([d], "x.zip")), /danificado|incompleto/);""", b64(d))


def test_o_comentario_no_fim_nao_atrapalha():
    no_modulo("""
      assert.equal((await listar(JSON.parse(process.argv[2]))).itens.length, 1);""", montar({"nome": "a.pdf"}, comentario=b"PK\x05\x06 enviado pelo cliente" * 20))


def test_limites_de_quantidade_de_tamanho_de_total_e_de_expansao():
    arquivo = montar({"nome": "a.pdf", "dados": b"a" * 100, "metodo": 0}, {"nome": "grande.pdf", "dados": bytes(2000), "metodo": 0},
                     {"nome": "b.pdf", "dados": b"b" * 100, "metodo": 0}, {"nome": "c.pdf", "dados": b"c" * 100, "metodo": 0})
    bomba = montar({"nome": "bomba.pdf", "dados": bytes(3 * MB)})
    no_modulo("""
      const z = JSON.parse(process.argv[2]), motivos = async (limites) => (await listar(z, limites)).itens.map((i) => i.motivo);
      let m = await motivos({ porArquivo: 1000 });
      assert.match(m[1], /grande demais/); assert.deepEqual([m[0], m[2], m[3]], ["", "", ""]);
      m = await motivos({ porArquivo: 1000, total: 250 });
      assert.deepEqual([m[0], m[2]], ["", ""]); assert.match(m[3], /somados/);
      m = await motivos({ porArquivo: 5000, arquivos: 2 });
      assert.deepEqual([m[0], m[1]], ["", ""]); assert.match(m[2], /até 2 arquivos/); assert.match(m[3], /até 2 arquivos/);
      await assert.rejects(listar(z, { itens: 3 }), /4 itens/);
      const b = (await listar(JSON.parse(process.argv[3]), { folga: 1024 * 1024 })).itens[0];
      assert.match(b.motivo, /expande demais/);""", arquivo, bomba)


def test_o_tamanho_declarado_nao_vale_conta_o_que_sai():
    zeros = bytes(3 * MB)
    casos = [montar({"nome": "a.pdf", "dados": zeros, "tamanho": 10}),                          # declara menos: para no que passou
             montar({"nome": "a.pdf", "dados": b"abc" * 100, "tamanho": 5000}),                  # declara mais
             montar({"nome": "a.pdf", "dados": b"abc", "crc": 1}),
             montar({"nome": "a.pdf", "dados": b"abc" * 100, "comprimido": b"\x07\x07\x07\x07"}),
             montar({"nome": "a.pdf", "dados": b"abcdef", "metodo": 0, "tamanho": 3})]
    no_modulo("""
      for (const s of JSON.parse(process.argv[2])) {
        const z = zip(s), [item] = (await listarZip(z)).itens;
        if (item.motivo) { assert.match(item.motivo, /danificado/); continue; }
        await assert.rejects(extrairDoZip(z, item), (e) => e instanceof ZipRecusado && /tamanho|danificado/.test(e.message));
      }
      const z = zip(JSON.parse(process.argv[2])[0]), [item] = (await listarZip(z)).itens;
      let saiu = 0;   // para assim que passa do declarado, sem descomprimir o resto
      const Original = DecompressionStream;
      globalThis.DecompressionStream = class { constructor(f) { const d = new Original(f);
        const conta = new TransformStream({ transform(x, c) { saiu += x.length; c.enqueue(x); } });
        this.writable = d.writable; this.readable = d.readable.pipeThrough(conta); } };
      await assert.rejects(extrairDoZip(z, item), /maior que o informado/);
      assert.ok(saiu < 1024 * 1024, "saíram " + saiu);""", casos)


def test_o_cabecalho_local_trocado_so_derruba_aquele_arquivo():
    d = bytearray(base64.b64decode(montar({"nome": "a.pdf"}, {"nome": "b.pdf"})))
    d[0] = 0
    no_modulo("""
      const z = zip(JSON.parse(process.argv[2])), { itens } = await listarZip(z);
      await assert.rejects(extrairDoZip(z, itens[0]), /danificado/);
      assert.equal((await extrairDoZip(z, itens[1])).size, 8);""", b64(bytes(d)))


def test_navegador_antigo_abre_o_que_nao_precisa_descompactar_e_diz_o_resto():
    arquivo = montar({"nome": "a.pdf"}, {"nome": "b.pdf", "metodo": 0})
    no_modulo("""
      delete globalThis.DecompressionStream;
      const { itens } = await listar(JSON.parse(process.argv[2]));
      assert.match(itens[0].motivo, /navegador/);
      assert.equal(itens[1].motivo, "");""", arquivo)


# ---------------------------------------------------------------------------- a tela: diálogo do ZIP e caminho de envio
TELA = BYTES + r"""
const fixos = { "#envio": new No("input"), "#conteudo": new No("div"), "#avisos": avisos };
document.querySelector = (s) => fixos[s] || null;
const { app, estado } = base;
Object.defineProperty(No.prototype, "firstChild", { get() { return this.filhos[0]; } });   // a barra de andamento usa
Object.assign(estado, { secao: "arquivos", pasta: null, escopo: "meus", eu: { recursos: {}, envio: { max_pedido_bytes: 1000000, max_arquivo_bytes: 2000000 } } });
app.carregarArquivos = async () => {}; app.atualizarTudo = () => {};
await import(new URL("bancada.js", web));
app.carregarArquivos = async () => {};
const pedidos = [];
globalThis.fetch = async (caminho, o) => {
  const campos = [...o.body.entries()];
  pedidos.push({ caminho, pasta: o.body.get("pasta"), nome: o.body.get("nome"),
    arquivos: campos.filter(([, v]) => typeof v !== "string").map(([, v]) => v.name), corpos: campos.filter(([, v]) => typeof v !== "string").map(([, v]) => v) });
  return { ok: true, status: 201, json: async () => ({ nome: "x.pdf", pasta: "/", avisos: [], anexos_salvos: [] }) };
};
const dialogo = () => corpo.todos("dialog").at(-1);
const enviarForm = () => Promise.all(dialogo().querySelector("form").ouvintes.submit.map((f) => f({ preventDefault() {} })));
const ate = async (f) => { for (let i = 0; i < 300; i++) { const v = f(); if (v) return v; await esperar(); } throw new Error("não aconteceu: " + f + " | " + corpo.textContent); };
const aberto = (titulo) => ate(() => dialogo() && dialogo().textContent.includes(titulo) && dialogo());
"""

_PACOTE = montar({"nome": "a.pdf", "dados": b"%PDF-um"}, {"nome": "Provas/fotos/b.png", "dados": b"png"}, {"nome": "Provas/c.pdf", "dados": b"%PDF-dois"},
                 {"nome": "virus.exe"}, {"nome": "outro.zip"}, {"nome": "__MACOSX/._a.pdf"})


def test_o_dialogo_diz_o_que_vai_e_o_que_fica_e_por_padrao_junta_tudo_na_pasta_aberta():
    executar(TELA + r"""
      estado.pasta = "/Cliente";
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]), "provas.zip")]);
      const d = await aberto("provas.zip"), texto = d.textContent;
      assert.ok(["a.pdf", "Provas/fotos/b.png", "Provas/c.pdf"].every((x) => texto.includes(x)), texto);
      assert.match(texto, /Ficam de fora \(2\)/);
      assert.match(texto, /virus\.exe.*formato não aceito/);
      assert.match(texto, /outro\.zip.*ZIP dentro de ZIP/);
      assert.ok(!texto.includes("__MACOSX"), texto);
      const manter = d.querySelector("#zip-pastas");
      assert.ok(!manter.checked); assert.match(d.textContent, /Manter as pastas do ZIP/);
      assert.ok(botaoDe(d, "Enviar 3 arquivos"), texto);
      assert.equal(pedidos.length, 0, "nada sai antes do botão");
      await enviarForm();
      (await aberto("Converter 1 imagem em PDF"));
      await enviarForm(); await fim;
      assert.deepEqual(pedidos.map((p) => [p.caminho, p.pasta, p.arquivos.join()]), [["/api/v1/arquivos", "/Cliente", "a.pdf"], ["/api/v1/arquivos", "/Cliente", "c.pdf"],
        ["/api/v1/arquivos/de-imagens", "/Cliente", "b.png"]]);
      assert.equal(await pedidos[1].corpos[0].text(), "%PDF-dois");""", _PACOTE)


def test_manter_as_pastas_poe_cada_arquivo_na_subpasta_dele():
    executar(TELA + r"""
      for (const [aberta, base] of [[null, ""], ["/Cliente", "/Cliente"]]) {
        pedidos.length = 0; estado.pasta = aberta;
        const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]), "provas.zip")]);
        const d = await aberto("provas.zip"); d.querySelector("#zip-pastas").checked = true;
        await enviarForm();
        await aberto("Converter 1 imagem em PDF"); await enviarForm(); await fim;
        assert.deepEqual(pedidos.map((p) => [p.pasta, p.arquivos.join()]), [[base || "/", "a.pdf"], [base + "/Provas", "c.pdf"], [base + "/Provas/fotos", "b.png"]]);
      }""", _PACOTE)


def test_imagens_de_varias_pastas_viram_um_pdf_por_pasta():
    arquivo = montar({"nome": "frente.png", "dados": b"1"}, {"nome": "RG/1.png", "dados": b"2"}, {"nome": "RG/2.jpg", "dados": b"3"})
    executar(TELA + r"""
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]))]);
      (await aberto("x.zip")).querySelector("#zip-pastas").checked = true;
      await enviarForm();
      const d = await aberto("Converter 3 imagens em PDF");
      assert.match(d.textContent, /Um PDF para cada pasta/);
      for (const s of d.todos("select")) s.value = s.filhos[0].value;
      await enviarForm(); await fim;
      assert.deepEqual(pedidos.map((p) => [p.pasta, p.nome, p.arquivos.join()]), [["/", "Imagens.pdf", "frente.png"], ["/RG", "RG.pdf", "1.png,2.jpg"]]);""", arquivo)


def test_cancelar_nao_manda_nada_e_o_que_veio_junto_segue():
    executar(TELA + r"""
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2])), new File(["x"], "solto.pdf")]);
      botaoDe(await aberto("x.zip"), "Cancelar").disparar("click"); await fim;
      assert.deepEqual(pedidos.map((p) => p.arquivos.join()), ["solto.pdf"]);
      assert.ok(!/ignorado/.test(avisos.textContent), avisos.textContent);""", montar({"nome": "a.pdf"}))


def test_o_que_falha_ao_sair_do_zip_e_dito_pelo_nome_e_o_resto_vai():
    arquivo = montar({"nome": "ruim.pdf", "dados": b"abc", "crc": 1}, {"nome": "bom.pdf"})
    executar(TELA + r"""
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]))]);
      await aberto("x.zip"); await enviarForm(); await fim;
      assert.match(avisos.textContent, /“ruim\.pdf” não saiu do ZIP: .*danificado/);
      assert.deepEqual(pedidos.map((p) => p.arquivos.join()), ["bom.pdf"]);""", arquivo)


def test_zip_estragado_e_zip_sem_nada_aproveitavel():
    nada = montar({"nome": "virus.exe"}, {"nome": "a.pdf", "marcas": 0x801})
    executar(TELA + r"""
      await app.enviarArquivos([new File(["nada disso"], "quebrado.zip")]);
      assert.match(avisos.textContent, /“quebrado\.zip” não foi aberto: .*não é um ZIP/);
      assert.equal(corpo.todos("dialog").length, 0);
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]))]);
      const d = await aberto("x.zip");
      assert.match(d.textContent, /Nada deste ZIP pode ser enviado/);
      assert.match(d.textContent, /senha/);
      assert.ok(!d.todos("button").some((b) => /^Enviar/.test(b.textContent)), d.textContent);
      botaoDe(d, "Cancelar").disparar("click"); await fim;
      assert.equal(pedidos.length, 0);""", nada)


def test_o_limite_da_plataforma_e_o_de_imagens_aparecem_antes_de_enviar():
    muitas = montar(*({"nome": f"f{i:02d}.png"} for i in range(52)), {"nome": "enorme.pdf", "dados": bytes(3 * MB)})
    executar(TELA + r"""
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]))]);
      const d = await aberto("x.zip");
      assert.match(d.textContent, /enorme\.pdf.*limite/);
      assert.match(d.textContent, /f50\.png.*até 50 imagens/);
      assert.ok(botaoDe(d, "Enviar 50 arquivos"), d.textContent);
      botaoDe(d, "Cancelar").disparar("click"); await fim;""", muitas)


# ---------------------------------------------------------------------------- WebP, GIF e BMP
def webp(tipo: str, largura=4, altura=3, *, alfa=False, animado=False) -> bytes:
    if tipo == "VP8 ":
        dados = b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", largura, altura)
    elif tipo == "VP8L":
        dados = b"\x2f" + struct.pack("<I", (largura - 1) | (altura - 1) << 14 | (1 << 28 if alfa else 0))
    else:
        dados = bytes([(0x10 if alfa else 0) | (0x02 if animado else 0), 0, 0, 0]) + (largura - 1).to_bytes(3, "little") + (altura - 1).to_bytes(3, "little")
    bloco = tipo.encode() + struct.pack("<I", len(dados)) + dados
    return b"RIFF" + struct.pack("<I", 4 + len(bloco)) + b"WEBP" + bloco


def gif(quadros: int, largura=4, altura=3) -> bytes:
    quadro = b"\x21\xf9\x04\x00\x00\x00\x00\x00" + b"\x2c" + struct.pack("<HHHHB", 0, 0, largura, altura, 0) + b"\x02\x02\x4c\x01\x00"
    return b"GIF89a" + struct.pack("<HHBBB", largura, altura, 0x80, 0, 0) + bytes(6) + quadro * quadros + b"\x3b"


def bmp(largura=4, altura=3, *, antigo=False) -> bytes:
    cabecalho = struct.pack("<IHHHH", 12, largura, altura, 1, 24) if antigo else struct.pack("<IiiHH", 40, largura, -altura, 1, 24) + bytes(24)
    return b"BM" + bytes(12) + cabecalho


NAVEGADOR = r"""
const decodificados = [];
let pontos = null;   // o que o navegador diria do tamanho, quando difere do cabeçalho
globalThis.createImageBitmap = async (f) => {
  const d = new Uint8Array(await f.arrayBuffer());
  if (f.name.startsWith("estragada")) throw new Error("InvalidStateError");
  decodificados.push(f.name);
  return { width: pontos ? pontos[0] : 4, height: pontos ? pontos[1] : 3, close() {} };
};
const criar = document.createElement;
document.createElement = (t) => {
  const no = criar(t);
  if (t === "canvas") { no.getContext = () => ({ drawImage() {} }); no.toBlob = (ok, tipo, q) => ok(new Blob([`${tipo} ${q ?? ""}`], { type: tipo })); }
  return no;
};
"""


def test_o_cabecalho_diz_o_tamanho_a_transparencia_e_a_animacao():
    casos = [(webp("VP8 ", 640, 480), ["webp", 640, 480, False, False]), (webp("VP8L", 300, 200, alfa=True), ["webp", 300, 200, True, False]),
             (webp("VP8L", 300, 200), ["webp", 300, 200, False, False]), (webp("VP8X", 70000, 5, alfa=True, animado=True), ["webp", 70000, 5, True, True]),
             (gif(1, 9, 7), ["gif", 9, 7, True, False]), (gif(3), ["gif", 4, 3, True, True]), (bmp(12, 8), ["bmp", 12, 8, True, False]),
             (bmp(12, 8, antigo=True), ["bmp", 12, 8, True, False])]
    executar(BYTES + """
      const { lerCabecalho } = await import(new URL("converter_imagem.js", web));
      for (const [s, esperado] of JSON.parse(process.argv[2])) {
        const c = lerCabecalho(deB64(s));
        assert.deepEqual([c.formato, c.largura, c.altura, c.transparente, c.animada], esperado);
      }
      for (const s of ["", "GIF89a", "BM", "RIFF\\0\\0\\0\\0WAVEfmt ", "\\x89PNG\\r\\n\\x1a\\n"]) assert.equal(lerCabecalho(new TextEncoder().encode(s)), null);""",
             [(b64(d), e) for d, e in casos])


def test_so_o_webp_sem_transparencia_vira_jpeg_o_resto_png():
    arquivos = [("foto.webp", webp("VP8 ")), ("logo.webp", webp("VP8L", alfa=True)), ("anim.gif", gif(2)), ("um.gif", gif(1)), ("scan.bmp", bmp())]
    executar(BYTES + NAVEGADOR + r"""
      const { paraPngOuJpeg } = await import(new URL("converter_imagem.js", web));
      const saidas = [];
      for (const [nome, s] of JSON.parse(process.argv[2])) {
        const { arquivo, aviso } = await paraPngOuJpeg(new File([deB64(s)], nome));
        saidas.push([arquivo.name, arquivo.type, await arquivo.text(), /primeiro quadro/.test(aviso)]);
      }
      assert.deepEqual(saidas, [["foto.webp", "image/jpeg", "image/jpeg 0.95", false], ["logo.webp", "image/png", "image/png ", false],
        ["anim.gif", "image/png", "image/png ", true], ["um.gif", "image/png", "image/png ", false], ["scan.bmp", "image/png", "image/png ", false]]);""",
             [(n, b64(d)) for n, d in arquivos])


def test_o_limite_de_pontos_vale_antes_de_decodificar():
    arquivos = [("lado.webp", webp("VP8X", 12001, 10)), ("area.gif", gif(1, 8000, 8000)), ("zero.bmp", bmp(0, 3)), ("texto.gif", b"nada")]
    executar(BYTES + NAVEGADOR + r"""
      const { paraPngOuJpeg } = await import(new URL("converter_imagem.js", web));
      for (const [nome, s] of JSON.parse(process.argv[2])) await assert.rejects(paraPngOuJpeg(new File([deB64(s)], nome)), /pontos|não é uma imagem/);
      assert.deepEqual(decodificados, []);
      pontos = [12001, 4];   // o cabeçalho mente: vale o que o navegador abriu
      await assert.rejects(paraPngOuJpeg(new File([deB64(JSON.parse(process.argv[3]))], "g.gif")), /pontos/);""",
             [(n, b64(d)) for n, d in arquivos], b64(gif(1)))


def test_webp_gif_e_bmp_seguem_para_converter_imagens_na_ordem_escolhida():
    arquivos = [("a.webp", webp("VP8 ")), ("b.png", b"png"), ("c.gif", gif(2)), ("estragada.bmp", bmp()), ("d.bmp", bmp())]
    executar(TELA + NAVEGADOR + r"""
      const escolhidos = JSON.parse(process.argv[2]).map(([n, s]) => new File([deB64(s)], n, { type: n.endsWith(".webp") ? "image/webp" : "" }));
      const fim = app.enviarArquivos(escolhidos);
      const d = await aberto("Converter 4 imagens em PDF");
      assert.match(avisos.textContent, /“estragada\.bmp” não foi convertida/);
      assert.match(d.textContent, /“c\.gif”.*primeiro quadro/);
      for (const s of dialogo().todos("select")) s.value = s.filhos[0].value;
      await enviarForm(); await fim;
      assert.deepEqual(pedidos.map((p) => [p.caminho, p.arquivos.join()]), [["/api/v1/arquivos/de-imagens", "a.webp,b.png,c.gif,d.bmp"]]);
      assert.deepEqual(await Promise.all(pedidos[0].corpos.map((f) => f.type)), ["image/jpeg", "", "image/png", "image/png"]);""",
             [(n, b64(d)) for n, d in arquivos])


def test_imagem_dentro_do_zip_tambem_e_convertida_e_vai_para_a_pasta_dela():
    arquivo = montar({"nome": "Fotos/a.webp", "dados": webp("VP8 ")})
    executar(TELA + NAVEGADOR + r"""
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]))]);
      (await aberto("x.zip")).querySelector("#zip-pastas").checked = true;
      await enviarForm();
      await aberto("Converter 1 imagem em PDF"); await enviarForm(); await fim;
      assert.deepEqual(pedidos.map((p) => [p.pasta, p.arquivos.join(), p.corpos[0].type]), [["/Fotos", "a.webp", "image/jpeg"]]);""", arquivo)


def test_o_que_a_tela_diz_que_aceita():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    aceitos = set(re.search(r'id="envio" accept="([^"]+)"', html).group(1).split(","))
    assert {".zip", ".webp", ".gif", ".bmp", "image/webp", "image/gif", "image/bmp", "application/zip"} <= aceitos
    bancada = (WEB / "bancada.js").read_text(encoding="utf-8")
    assert "um ZIP" in bancada
    executar(TELA + r"""
      await app.enviarArquivos([new File(["x"], "filme.mp4")]);
      assert.match(avisos.textContent, /PNG, JPEG, TIFF, WebP, GIF ou BMP.*ou um ZIP/);""")
    texto = AJUDA["converter_imagens"]
    assert "WebP, GIF ou BMP" in texto["resultado"] and "ZIP" in texto["resultado"] and "primeiro quadro" in texto["atencao"]


# ------------------------------------------------------------------ o que ficou de fora, a pasta certa e a ordem
def test_o_dialogo_de_conversao_diz_qual_imagem_ficou_de_fora():
    """O aviso ficava atrás do diálogo e sumia sozinho: o PDF saía sem a página, e nada dizia isso."""
    arquivos = [("a.webp", webp("VP8 ")), ("estragada.bmp", bmp()), ("b.png", b"png")]
    executar(TELA + NAVEGADOR + r"""
      const fim = app.enviarArquivos(JSON.parse(process.argv[2]).map(([n, s]) => new File([deB64(s)], n)));
      const d = await aberto("Converter 2 imagens em PDF");
      assert.match(d.textContent, /Fica de fora do PDF: “estragada\.bmp”/, d.textContent);""", [(n, b64(d)) for n, d in arquivos])


def test_o_que_nao_saiu_do_zip_aparece_no_dialogo_de_conversao():
    arquivo = montar({"nome": "1.png", "dados": b"um"}, {"nome": "2.png", "dados": b"dois", "crc": 1}, {"nome": "3.png", "dados": b"tres"},
                     {"nome": "nota.pdf", "dados": b"%PDF", "crc": 1})
    executar(TELA + r"""
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]))]);
      await aberto("x.zip"); await enviarForm();
      const d = (await aberto("Converter 2 imagens em PDF")).querySelector(".dialogo-corpo");
      assert.ok(d.textContent.includes("“2.png”") && !d.textContent.includes("nota.pdf"), d.textContent);   // só as que seriam páginas deste PDF
      assert.ok(avisos.textContent.includes("nota.pdf"), avisos.textContent);                              // o outro sai no aviso, que fica na frente da janela""", arquivo)


def test_o_limite_do_pedido_vale_para_cada_pdf_e_nao_para_a_soma_das_pastas():
    foto = b"\0" * 900_000   # limite da instalação no teste: 2 000 000
    arquivo = montar(*({"nome": f"{p}/rg.png", "dados": foto} for p in ("Ana", "Joao", "Maria")))
    executar(TELA + r"""
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]))]);
      (await aberto("x.zip")).querySelector("#zip-pastas").checked = true;
      await enviarForm();
      for (let i = 0; i < 100 && !dialogo(); i++) await esperar();
      assert.ok(dialogo(), "nada foi enviado: " + avisos.textContent);
      for (const s of dialogo().todos("select")) s.value = s.filhos[0].value;
      await enviarForm(); await fim;
      assert.deepEqual(pedidos.map((p) => [p.pasta, p.nome]), [["/Ana", "Ana.pdf"], ["/Joao", "Joao.pdf"], ["/Maria", "Maria.pdf"]]);""", arquivo)


def test_a_ordem_distingue_imagens_de_mesmo_nome():
    """O caminho vinha antes do nome e o corte o escondia: duas linhas iguais na tela e dois botões "Subir rg.png"."""
    arquivo = montar({"nome": "Ana/rg.png", "dados": b"1"}, {"nome": "Joao/rg.png", "dados": b"2"})
    executar(TELA + r"""
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]))]);
      (await aberto("x.zip")).querySelector("#zip-pastas").checked = true;
      await enviarForm();
      const d = await aberto("Converter 2 imagens em PDF");
      const rotulos = d.todos("button").map((b) => b.getAttribute("aria-label")).filter((r) => r?.startsWith("Subir"));
      assert.deepEqual(rotulos, ["Subir rg.png (pasta /Ana)", "Subir rg.png (pasta /Joao)"]);
      assert.deepEqual(d.querySelectorAll(".imagem-nome").map((n) => [n.textContent, n.getAttribute("title")]),
        [["rg.png (pasta /Ana)", "rg.png (pasta /Ana)"], ["rg.png (pasta /Joao)", "rg.png (pasta /Joao)"]]);""", arquivo)


def test_o_pdf_vai_para_a_pasta_em_que_as_imagens_foram_soltas_e_o_preparo_aparece():
    executar(TELA + NAVEGADOR + r"""
      const antes = globalThis.createImageBitmap;
      globalThis.createImageBitmap = async (f) => { await new Promise((r) => setTimeout(r, 200)); return antes(f); };
      estado.pasta = "/A";
      const fim = app.enviarArquivos([new File([deB64(JSON.parse(process.argv[2]))], "a.webp")]);
      await esperar(); estado.pasta = "/B";
      assert.match(avisos.textContent, /Convertendo a imagem 1 de 1/, "nada na tela diz que a conversão está em andamento");
      await aberto("Converter 1 imagem em PDF");
      assert.doesNotMatch(avisos.textContent, /Convertendo a imagem/);
      await enviarForm(); await fim;
      assert.deepEqual(pedidos.map((p) => p.pasta), ["/A"]);""", b64(webp("VP8 ")))


def test_nome_utf8_sem_marca_sai_certo_sem_depender_de_macosx():
    arquivo = montar({"nome": "Petição inicial.pdf".encode()}, {"nome": "Procuração.pdf".encode("cp850")}, {"nome": "AÇÃO ÀS ÓTICAS.pdf".encode("cp850")})
    executar(TELA + r"""
      const { listarZip } = await import(new URL("abrir_zip.js", web));
      const { itens } = await listarZip(zip(JSON.parse(process.argv[2])));
      assert.deepEqual(itens.map((i) => i.caminho), ["Petição inicial.pdf", "Procuração.pdf", "AÇÃO ÀS ÓTICAS.pdf"]);""", arquivo)


def test_o_dialogo_avisa_que_a_pasta_do_zip_tem_automacao():
    """Um ZIP de terceiro com a pasta "Protocolo" dispararia a automação de /Protocolo sem a tela dizer antes."""
    arquivo = montar({"nome": "Protocolo/c.pdf", "dados": b"%PDF"})
    executar(TELA + r"""
      estado.pastasMonitoradas = new Map([["/Protocolo", { nome: "Carimbar e enviar" }]]);
      const fim = app.enviarArquivos([zip(JSON.parse(process.argv[2]))]);
      const d = await aberto("x.zip"), manter = d.querySelector("#zip-pastas");
      assert.doesNotMatch(d.textContent, /Carimbar e enviar/);
      manter.checked = true; await manter.disparar("change");
      assert.match(d.textContent, /Carimbar e enviar/);
      manter.checked = false; await manter.disparar("change");
      assert.doesNotMatch(d.textContent, /Carimbar e enviar/);""", arquivo)
