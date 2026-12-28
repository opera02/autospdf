"""Rubricas: a letra cursiva de “Digitar” e a assinatura feita no celular (desenho com o dedo ou foto do papel)."""

from __future__ import annotations

import base64
import logging
import re
from pathlib import Path

from fastapi.testclient import TestClient

from autospdf import backup, celular, sinteticos
from imagem_png import png
from tela_simulada import executar

WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"

# ---------------------------------------------------------------------------- a tela: a letra cursiva

# Canvas de mentira: uma fonte “instalada” mede diferente da de controle; o resultado diz em que letra e com que texto foi desenhado.
# `papel` é o que getImageData devolve: branco com um risco preto no meio, para o tratamento de foto achar o traço.
CANVAS = """
      const esperarDeVerdade = setTimeout, dormir = () => new Promise((r) => esperarDeVerdade(r, 60));
      globalThis.setTimeout = (f, ms) => esperarDeVerdade(f, Math.min(ms || 0, 1));
      let escrito = "traco";
      const instaladas = JSON.parse(process.argv[2]);
      const papel = (l, a) => { const data = new Uint8ClampedArray(l * a * 4).fill(255);
        for (let y = Math.floor(a * 0.45); y < Math.ceil(a * 0.55); y++) for (let x = Math.floor(l * 0.2); x < l * 0.8; x++) data.set([0, 0, 0, 255], (y * l + x) * 4);
        return data; };
      const criar = document.createElement;
      document.createElement = (t) => {
        const n = criar(t);
        if (t !== "canvas") return n;
        const ctx = new Proxy({ font: "", measureText: () => ({ width: instaladas.includes(/"([^"]+)"/.exec(ctx.font)?.[1]) ? 500 : 400 }),
          fillText: (x) => { escrito = `${ctx.font}|${x}`; }, getImageData: () => ({ data: papel(n.width, n.height) }) },
          { get: (o, k) => (k in o ? o[k] : () => {}), set: (o, k, v) => { o[k] = v; return true; } });
        Object.assign(n, { getContext: () => ctx, toDataURL: (tipo = "image/png") => `data:${tipo};base64,` + Buffer.from(escrito).toString("base64"),
          setPointerCapture() {}, getBoundingClientRect: () => ({ left: 0, top: 0, width: 600, height: 200 }) });
        return n;
      };
      globalThis.ImageData = class {};
      globalThis.Image = class { addEventListener(t, f) { if (t === "load") this.pronta = f; }
        set src(v) { this.naturalWidth = 300; this.naturalHeight = 100; esperarDeVerdade(() => this.pronta(), 0); } };
      const { app } = await import(new URL("assinatura.js", web)).then(() => base);
      const novo = (extra) => app.campoImagemAssinatura({ nome: "imagem", rotulo: "Assinatura", obrigatorio: true }, "x", extra);
      const escondido = (no) => { for (let x = no; x; x = x.pai) if (x.hidden ?? x.getAttribute("hidden") !== null) return true; return false; };
      const texto = (v) => Buffer.from(v.split(",")[1], "base64").toString();
"""

LETRAS = """
      const c = novo(), aba = (t) => botaoDe(c.campo, t);
      await aba("Digitar").disparar("click");
      const nome = c.campo.todos("input").find((i) => i.id.startsWith("nome-assinatura-"));
      const letras = () => c.campo.todos("input").filter((i) => i.getAttribute("name")?.startsWith("letra-") && !escondido(i));
      const digitar = async (t) => { nome.value = t; await nome.disparar("input"); await dormir(); };
"""


def test_tela_so_entram_as_letras_que_o_aparelho_desenha():
    executar("""
      const r = await import(new URL("rubrica.js", web));
      const medir = (tem) => (fonte) => (tem.includes(/"([^"]+)"/.exec(fonte)?.[1]) ? 500 : fonte.endsWith("monospace") ? 300 : 400);
      assert.deepEqual(r.letrasDoAparelho(medir([])), []);
      assert.deepEqual(r.letrasDoAparelho(medir(["Caveat", "Brush Script MT", "Ink Free"])), ["Brush Script MT", "Ink Free", "Caveat"]);
      assert.equal(r.letrasDoAparelho(medir(r.LETRAS)).length, 6);
      assert.deepEqual(r.letrasDoAparelho(medir(r.LETRAS)).slice(0, 4), ["Segoe Script", "Lucida Handwriting", "Brush Script MT", "Apple Chancery"]);""")


def test_tela_cada_letra_mostra_o_nome_e_a_escolhida_vai_para_a_assinatura():
    executar(CANVAS + LETRAS + """
      await digitar("Maria Souza");
      assert.deepEqual(letras().map((i) => i.getAttribute("aria-label")), ["Segoe Script", "Ink Free"]);
      for (const i of letras()) {
        assert.ok(i.pai.textContent.includes("Maria Souza"), i.pai.textContent);
        const amostra = i.pai.todos("span")[0];
        assert.ok(amostra.style.fontFamily.startsWith(`"${i.getAttribute("aria-label")}"`), amostra.style.fontFamily);
      }
      assert.ok(letras()[0].checked);
      assert.match(texto(c.ler()), /56px "Segoe Script".*\\|Maria Souza/);
      const [primeira, segunda] = letras();
      primeira.checked = false; segunda.checked = true; await segunda.disparar("change"); await dormir();
      assert.match(texto(c.ler()), /56px "Ink Free".*\\|Maria Souza/);
      c.campo.limparSigilo();
      assert.ok(letras().every((i) => !i.pai.textContent.includes("Maria")), "o nome não fica nas amostras");""", ["Ink Free", "Segoe Script"])


def test_tela_sem_letra_para_escolher_a_escolha_nao_aparece():
    for instaladas, letra in (([], "cursive"), (["Ink Free"], '"Ink Free"')):
        executar(CANVAS + LETRAS + """
          await digitar("Maria");
          assert.deepEqual(letras(), []);
          assert.ok(texto(c.ler()).includes(JSON.parse(process.argv[3])), texto(c.ler()));""", instaladas, letra)


# ---------------------------------------------------------------------------- a tela: pelo celular, no computador

COMPUTADOR = """
      const pedidos = [];
      let chegou = false, estadoSessao = "aberto", imagem = "data:image/png;base64,QUJD";
      globalThis.fetch = async (caminho, o = {}) => {
        pedidos.push([o.method, caminho, o.body ? JSON.parse(o.body) : null]);
        const r = (d) => ({ ok: true, status: 200, json: async () => d });
        if (o.method === "POST" && caminho === "/api/v1/envios-celular")
          return r({ id: "s1", url: "http://x/m/tok", qr: "data:image/svg+xml,q", estado: "aberto", expira_em: "2026-01-01T10:00:00Z", chegou: false });
        if (o.method === "GET") return r({ estado: estadoSessao, chegou });
        if (caminho.endsWith("/assinatura")) return r({ imagem });
        return r({});
      };
      const c = novo(), aba = (t) => botaoDe(c.campo, t);
      await aba("Pelo celular").disparar("click");
      assert.deepEqual(pedidos, [], "abrir a aba não abre sessão sozinho");
      const abrir = async () => { await botaoDe(c.campo, "Mostrar QR Code").disparar("click"); await dormir(); };
"""


def test_tela_o_celular_so_aparece_onde_se_assina():
    executar(CANVAS + """
      assert.ok(botaoDe(novo().campo, "Pelo celular"));
      assert.ok(!botaoDe(novo({ soEnviar: true }).campo, "Pelo celular"));""", [])


def test_tela_a_assinatura_chega_do_celular_e_entra_na_previa():
    executar(CANVAS + COMPUTADOR + """
      await abrir();
      assert.deepEqual(pedidos[0], ["POST", "/api/v1/envios-celular", { finalidade: "assinatura", minutos: 10 }]);
      assert.ok(c.campo.todos("img").some((i) => i.getAttribute("src") === "data:image/svg+xml,q"), "o QR Code aparece");
      assert.throws(c.ler, /Desenhe a assinatura/);
      chegou = true; await dormir();
      assert.equal(c.ler(), imagem);                              // o desenho já vem limpo: entra como veio
      assert.equal(app.previaAssinatura.url, imagem);
      assert.ok(c.campo.textContent.includes("Chegou do celular"), c.campo.textContent);
      const n = pedidos.length; await dormir();
      assert.equal(pedidos.length, n, "depois de buscar, para de perguntar");
      assert.equal(pedidos.filter(([m]) => m === "DELETE").length, 0);
      c.campo.limparSigilo();
      assert.throws(c.ler, /Desenhe a assinatura/);""", [])


def test_tela_sem_login_para_de_perguntar():
    """Cada 401 reabre a tela de entrada, que puxa o foco para o e-mail: a senha que a pessoa digita iria parar nele, à vista."""
    for status in (401, 403):
        executar(CANVAS + COMPUTADOR + """
      await abrir();
      let logins = 0, perguntas = 0;
      const [status] = JSON.parse(process.argv[2]);
      app.mostrarLogin = () => logins++;
      globalThis.fetch = async () => { perguntas++; return { ok: false, status, json: async () => ({ erro: { codigo: "x", mensagem: "Entre na sua conta." } }) }; };
      for (let i = 0; i < 5; i++) await dormir();
      assert.equal(perguntas, 1);
      assert.ok(logins <= 1);
      assert.ok(c.campo.textContent.includes("A sua entrada na conta terminou"), c.campo.textContent);
      assert.ok(botaoDe(c.campo, "Mostrar QR Code"));""", [status])


def test_tela_o_pedido_que_falha_nao_joga_fora_a_assinatura_do_celular():
    """Ela já saiu do servidor: apagada aqui, só assinando de novo."""
    executar(CANVAS + COMPUTADOR + """
      await abrir();
      chegou = true; await dormir();
      c.campo.limparSigilo(false);
      assert.equal(c.ler(), imagem);
      c.campo.limparSigilo(true);
      assert.throws(c.ler, /Desenhe a assinatura/);""", [])


def test_tela_sem_rede_o_qr_vencido_nao_continua_aguardando():
    executar(CANVAS + COMPUTADOR + """
      await abrir();                               // o prazo de mentira é 2026-01-01: já passou
      globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
      await dormir();
      assert.ok(c.campo.textContent.includes("Este QR Code expirou"), c.campo.textContent);
      assert.ok(botaoDe(c.campo, "Mostrar QR Code"));""", [])


def test_tela_o_foco_do_teclado_fica_na_aba_do_celular():
    executar(CANVAS + COMPUTADOR + """
      const b = botaoDe(c.campo, "Mostrar QR Code"); b.focus();
      await b.disparar("click"); await dormir();
      assert.equal(document.activeElement, botaoDe(c.campo, "Cancelar"));
      await botaoDe(c.campo, "Cancelar").disparar("click");
      assert.equal(document.activeElement, botaoDe(c.campo, "Mostrar QR Code"));
      botaoDe(c.campo, "Desenhar").focus();            // o foco que está em outro lugar não é puxado
      await abrir();
      assert.equal(document.activeElement, botaoDe(c.campo, "Desenhar"));""", [])


def test_tela_qr_novo_que_nao_abre_nao_apaga_a_assinatura_que_ja_chegou():
    executar(CANVAS + COMPUTADOR + """
      await abrir();
      chegou = true; await dormir();
      const boa = globalThis.fetch;
      globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
      await abrir();
      assert.equal(c.ler(), imagem);
      chegou = false; globalThis.fetch = boa;
      await abrir();
      assert.throws(c.ler, /Desenhe a assinatura/, "com o código novo na tela, a de antes deixa de valer");""", [])


def test_tela_a_foto_do_papel_passa_pelo_mesmo_tratamento_da_imagem_enviada():
    executar(CANVAS + COMPUTADOR + """
      imagem = "data:image/jpeg;base64,QUJD";
      await abrir();
      chegou = true; await dormir();
      assert.ok(c.ler().startsWith("data:image/png;base64,"), c.ler());
      const chave = c.campo.todos("input").find((i) => i.id.startsWith("fundo-celular-"));
      assert.ok(chave && chave.checked && !escondido(chave));
      chave.checked = false; await chave.disparar("change");""", [])


def test_tela_cancelar_ou_sair_da_ferramenta_encerra_a_sessao():
    executar(CANVAS + COMPUTADOR + """
      let ligado = true;
      Object.defineProperty(Object.getPrototypeOf(c.campo), "isConnected", { get: () => ligado, configurable: true });
      await abrir();
      await botaoDe(c.campo, "Cancelar").disparar("click"); await dormir();
      const apagou = () => pedidos.filter(([m, u]) => m === "DELETE" && u === "/api/v1/envios-celular/s1").length;
      assert.equal(apagou(), 1);
      let n = pedidos.length; await dormir();
      assert.equal(pedidos.length, n);
      await abrir();
      ligado = false; await dormir();                               // a pessoa abriu outra ferramenta
      assert.equal(apagou(), 2);
      n = pedidos.length; await dormir();
      assert.equal(pedidos.length, n);
      ligado = true;
      await abrir();
      estadoSessao = "expirado"; await dormir();
      assert.ok(c.campo.textContent.includes("expirou"), c.campo.textContent);
      assert.ok(botaoDe(c.campo, "Mostrar QR Code"));""", [])


# ---------------------------------------------------------------------------- a tela: a página do celular

PAGINA = CANVAS.split("const { app }")[0] + """
      const corpoPagina = document.body;
      for (const [tag, id, resto] of JSON.parse(process.argv[3])) {
        const n = document.createElement(tag); n.id = id; n.hidden = /\\shidden\\b/.test(resto); n.disabled = /\\sdisabled\\b/.test(resto);
        n.checked = /\\schecked\\b/.test(resto); n.width = +(/width="(\\d+)"/.exec(resto)?.[1] || 0); n.height = +(/height="(\\d+)"/.exec(resto)?.[1] || 0);
        corpoPagina.append(n);
      }
      const $ = (s) => corpoPagina.todos().find((x) => x.id === s.slice(1)) || null;
      document.querySelector = $; document.querySelectorAll = () => [];
      globalThis.location = { pathname: "/m/tok" };
      URL.createObjectURL = () => "blob:x"; URL.revokeObjectURL = () => {};
      const pedidos = [], estadoSessao = JSON.parse(process.argv[4]);
      globalThis.fetch = async (caminho, o = {}) => {
        pedidos.push([o.method || "GET", caminho, o.body ? JSON.parse(o.body) : null]);
        return { ok: true, status: 200, json: async () => ((o.method || "GET") === "GET" ? estadoSessao : {}) };
      };
      await import(new URL("celular.js", web)); await dormir();
      const tocar = (no, tipo, x) => (no.ouvintes[tipo] || []).forEach((f) => f({ clientX: x, clientY: 50, pointerId: 1, pointerType: "touch", button: 0, target: no, preventDefault() {} }));
      const riscar = () => { const q = $("#quadro"); tocar(q, "pointerdown", 10); tocar(q, "pointermove", 40); tocar(q, "pointermove", 90); tocar(q, "pointerup", 90); };
"""


def _elementos() -> list[tuple[str, str, str]]:
    html = (WEB / "celular.html").read_text(encoding="utf-8")
    return [(m[1], m[3], m[2] + m[4]) for m in re.finditer(r'<(\w+)([^>]*?)\bid="([^"]+)"([^>]*)>', html)]


def test_tela_no_celular_a_pessoa_desenha_e_envia():
    executar(PAGINA + """
      assert.ok(!$("#assinatura").hidden && $("#envio").hidden);
      assert.ok($("#enviar-assinatura").disabled);
      riscar();
      assert.ok(!$("#enviar-assinatura").disabled);
      await $("#limpar-quadro").disparar("click");
      assert.ok($("#enviar-assinatura").disabled);
      riscar(); riscar();
      await $("#desfazer").disparar("click");
      assert.ok(!$("#enviar-assinatura").disabled);
      await $("#enviar-assinatura").disparar("click"); await dormir();
      const [metodo, caminho, enviado] = pedidos.at(-1);
      assert.deepEqual([metodo, caminho, Object.keys(enviado)], ["POST", "/api/v1/celular/tok/assinatura", ["imagem"]]);
      assert.ok(enviado.imagem.startsWith("data:image/png;base64,"));
      assert.ok($("#assinatura").hidden);
      assert.ok($("#situacao").textContent.includes("computador"), $("#situacao").textContent);""",
             [], _elementos(), {"finalidade": "assinatura", "expira_em": "2026-01-01T10:00:00Z", "enviada": False})


def test_tela_no_celular_a_foto_e_mostrada_antes_e_vai_em_jpeg():
    executar(PAGINA + """
      const foto = $("#foto-assinatura");
      foto.files = [{ size: 1000, type: "image/jpeg" }];
      await foto.disparar("change"); await dormir();
      assert.ok(!$("#conferir-foto").hidden);
      assert.equal(pedidos.length, 1, "nada sobe antes de a pessoa conferir");
      await $("#enviar-foto").disparar("click"); await dormir();
      assert.ok(pedidos.at(-1)[2].imagem.startsWith("data:image/jpeg;base64,"));""",
             [], _elementos(), {"finalidade": "assinatura", "expira_em": "2026-01-01T10:00:00Z", "enviada": False})


def test_tela_o_celular_diz_quando_a_assinatura_ja_foi_e_o_envio_de_arquivos_continua():
    executar(PAGINA + """
      assert.ok($("#assinatura").hidden && $("#envio").hidden);
      assert.ok($("#situacao").textContent.includes("já foi enviada"));""",
             [], _elementos(), {"finalidade": "assinatura", "expira_em": "2026-01-01T10:00:00Z", "enviada": True})
    executar(PAGINA + """
      assert.ok($("#assinatura").hidden && !$("#envio").hidden);""",
             [], _elementos(), {"finalidade": "arquivos", "expira_em": "2026-01-01T10:00:00Z", "envios": 0, "max_envios": 30,
                                "max_fotos": 30, "max_mb": 20, "max_arquivo_mb": 500})


def test_tela_a_pagina_nao_rola_enquanto_se_desenha():
    css = (WEB / "celular.css").read_text(encoding="utf-8")
    assert re.search(r"\.quadro-assinatura\s*\{[^}]*touch-action:\s*none", css)
    assert "orientation: landscape" in css


# ---------------------------------------------------------------------------- o servidor

IMAGEM = png(300, 100, (20, 20, 20))
DATA_URL = "data:image/png;base64," + base64.b64encode(IMAGEM).decode()


def _abrir(u, **corpo):
    r = u.post("/api/v1/envios-celular", json={"finalidade": "assinatura", "minutos": 10, **corpo})
    assert r.status_code == 201, r.text
    s = r.json()
    return s, s["url"].rsplit("/m/", 1)[1]


def _mandar(app, token, imagem=DATA_URL):
    return TestClient(app).post(f"/api/v1/celular/{token}/assinatura", json={"imagem": imagem})


def _guardadas(estado, sessao) -> list[str]:
    return [r["imagem"] for r in estado.banco.consultar("SELECT imagem FROM assinaturas_do_celular WHERE envio_id = %s", (sessao["id"],))]


def _buscar(u, s):
    return u.post(f"/api/v1/envios-celular/{s['id']}/assinatura")


def test_a_assinatura_vai_do_celular_ao_computador_e_some(app, contas, estado, caplog):
    ana, bruno = contas["ana"], contas["bruno"]
    caplog.set_level(logging.DEBUG)
    s, token = _abrir(ana)
    assert s["finalidade"] == "assinatura" and s["chegou"] is False and s["qr"].startswith("data:image/svg+xml")
    cel = TestClient(app)
    info = cel.get(f"/api/v1/celular/{token}").json()
    assert set(info) == {"finalidade", "expira_em", "enviada"} and info["finalidade"] == "assinatura" and info["enviada"] is False
    assert _buscar(ana, s).status_code == 404                     # ainda não chegou

    r = _mandar(app, token)
    assert r.status_code == 201, r.text
    (selada,) = _guardadas(estado, s)
    assert selada.startswith("selado:") and DATA_URL.split(",")[1][:40] not in selada
    assert cel.get(f"/api/v1/celular/{token}").json()["enviada"] is True
    visto = ana.get(f"/api/v1/envios-celular/{s['id']}")
    assert visto.json()["chegou"] is True and "base64" not in visto.text
    assert _mandar(app, token).status_code == 409                 # uma só: a segunda não troca a primeira

    assert _buscar(bruno, s).status_code == 404
    assert _guardadas(estado, s) == [selada]
    r = _buscar(ana, s)
    assert r.status_code == 200, r.text
    assert r.json() == {"imagem": DATA_URL}
    assert _guardadas(estado, s) == []
    assert _buscar(ana, s).status_code == 404
    assert ana.get(f"/api/v1/envios-celular/{s['id']}").json()["estado"] == "encerrado"
    assert cel.get(f"/api/v1/celular/{token}").status_code == 404 and _mandar(app, token).status_code == 404

    linhas = estado.banco.consultar("SELECT * FROM auditoria WHERE acao = 'envio_celular.assinatura' AND objeto_id = %s", (s["id"],))
    assert [x["resultado"] for x in linhas] == ["sucesso"] and linhas[0]["canal"] == "celular"
    assert "base64" not in str(linhas)
    registro = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("autospdf"))   # o do cliente de teste não conta
    assert "/api/v1/celular/***/assinatura" in registro and token not in registro and DATA_URL.split(",")[1][:40] not in registro


def test_o_qr_de_um_fim_nao_serve_para_o_outro(app, contas):
    ana = contas["ana"]
    s, token = _abrir(ana)
    cel = TestClient(app)
    r = cel.post(f"/api/v1/celular/{token}/arquivos", files=[("arquivos", ("x.pdf", sinteticos.peticao(), "application/pdf"))])
    assert r.status_code == 404, r.text
    assert cel.post(f"/api/v1/celular/{token}/envios", json={"nome": "x.pdf", "tamanho": 10}).status_code == 404

    a = ana.post("/api/v1/envios-celular", json={})
    assert a.status_code == 201 and a.json()["finalidade"] == "arquivos"
    token_arquivos = a.json()["url"].rsplit("/m/", 1)[1]
    assert _mandar(app, token_arquivos).status_code == 404
    assert _buscar(ana, a.json()).status_code == 404
    ana.delete(f"/api/v1/envios-celular/{s['id']}")
    ana.delete(f"/api/v1/envios-celular/{a.json()['id']}")


def test_o_servidor_confere_a_imagem_como_no_parametro_da_ferramenta(app, contas, estado):
    s, token = _abrir(contas["ana"])
    grande = "data:image/png;base64," + base64.b64encode(png(2001, 4, (0, 0, 0))).decode()
    for ruim in ("data:image/svg+xml;base64," + base64.b64encode(b"<svg/>").decode(), "data:image/png;base64,!!!", grande, "A" * 800_000, ""):
        r = _mandar(app, token, ruim)
        assert r.status_code in (413, 422), (ruim[:40], r.status_code, r.text)
        assert "base64,!" not in r.text
    r = TestClient(app).post(f"/api/v1/celular/{token}/assinatura", json={"imagem": DATA_URL, "pasta": "/x"})
    assert r.status_code == 422
    assert _guardadas(estado, s) == []
    assert _mandar(app, token, DATA_URL).status_code == 201


def test_um_qr_de_assinatura_por_vez_e_ele_nao_gasta_a_vaga_dos_envios(app, contas, estado):
    ana = contas["ana"]
    abertas = [ana.post("/api/v1/envios-celular", json={}).json() for _ in range(celular.MAX_ATIVOS_POR_USUARIO)]
    primeira, token = _abrir(ana)
    assert _mandar(app, token).status_code == 201
    segunda, _ = _abrir(ana)
    assert _guardadas(estado, primeira) == []                      # a nova encerra a anterior e apaga o que ela tinha
    assert ana.get(f"/api/v1/envios-celular/{primeira['id']}").json()["estado"] == "encerrado"
    for s in (*abertas, segunda):
        ana.delete(f"/api/v1/envios-celular/{s['id']}")


def test_encerrar_e_expirar_apagam_a_assinatura(app, contas, estado):
    ana = contas["ana"]
    s, token = _abrir(ana)
    assert _mandar(app, token).status_code == 201
    assert ana.delete(f"/api/v1/envios-celular/{s['id']}").status_code == 200
    assert _guardadas(estado, s) == []

    s, token = _abrir(ana)
    assert _mandar(app, token).status_code == 201
    estado.banco.executar("UPDATE envios_celular SET expira_em = now() - interval '2 minutes' WHERE id = %s", (s["id"],))
    assert _buscar(ana, s).status_code == 404 and _mandar(app, token).status_code == 404
    estado.a_cada_sinal()
    assert _guardadas(estado, s) == []


def test_a_assinatura_que_chegou_no_fim_do_prazo_ainda_e_entregue(app, contas, estado):
    """O celular disse “Assinatura enviada”, e o navegador em segundo plano só pergunta uma vez por minuto."""
    ana = contas["ana"]
    s, token = _abrir(ana)
    assert _mandar(app, token).status_code == 201
    estado.banco.executar("UPDATE envios_celular SET expira_em = now() - interval '1 minute' WHERE id = %s", (s["id"],))
    estado.a_cada_sinal()
    assert ana.get(f"/api/v1/envios-celular/{s['id']}").json()["chegou"] is True
    assert _mandar(app, token).status_code == 404      # a folga é só para buscar
    assert _buscar(ana, s).json()["imagem"]
    assert _buscar(ana, s).status_code == 404 and _guardadas(estado, s) == []


def test_conta_desativada_ou_senha_redefinida_apaga_a_assinatura(app, admin, estado):
    from conftest import Usuario
    r = admin.post("/api/v1/usuarios", json={"nome": "Rubrica", "email": "rubrica@teste.local"}).json()
    u = Usuario(app, "rubrica@teste.local", r["senha_inicial"])
    s, token = _abrir(u)
    assert _mandar(app, token).status_code == 201
    senha = admin.post(f"/api/v1/usuarios/{r['id']}/redefinir-senha").json()["senha_inicial"]
    assert _guardadas(estado, s) == []
    u = Usuario(app, "rubrica@teste.local", senha)
    s, token = _abrir(u)
    assert _mandar(app, token).status_code == 201
    assert admin.patch(f"/api/v1/usuarios/{r['id']}", json={"ativo": False}).status_code == 200
    assert _guardadas(estado, s) == [] and _mandar(app, token).status_code == 404


def test_chave_de_api_nao_abre_nem_busca_assinatura(app, contas, estado):
    ana = contas["ana"]
    r = ana.post("/api/v1/chaves-api", json={"nome": "rubricas", "escopos": ["arquivos:ler", "arquivos:escrever", "operacoes:executar"]})
    assert r.status_code == 201, r.text
    h = {"Authorization": f"Bearer {r.json()['chave']}"}
    cli = TestClient(app)
    assert cli.post("/api/v1/envios-celular", headers=h, json={"finalidade": "assinatura"}).status_code == 403
    s, token = _abrir(ana)
    assert _mandar(app, token).status_code == 201
    assert cli.post(f"/api/v1/envios-celular/{s['id']}/assinatura", headers=h).status_code == 403
    assert _guardadas(estado, s)
    ana.delete(f"/api/v1/envios-celular/{s['id']}")


def test_a_assinatura_em_transito_fica_fora_da_copia_de_seguranca():
    assert "assinaturas_do_celular" in backup.FORA_DA_COPIA and "assinaturas_do_celular" not in backup.TABELAS
