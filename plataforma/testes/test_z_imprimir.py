"""Imprimir, baixar e compartilhar à vista: a rota que entrega o PDF ao leitor do navegador e os botões que levam a ela."""

from __future__ import annotations

import io

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.constants import UserAccessPermissions as Pode

from autospdf import ferramentas_pdf
from tela_simulada import executar

TUDO = Pode.all()


def _protegido(pdf: bytes, abrir: str = "", permissoes: Pode = TUDO, algoritmo: str = "AES-256") -> bytes:
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    w.encrypt(abrir, "senha-de-permissoes", permissions_flag=permissoes, algorithm=algoritmo)
    s = io.BytesIO()
    w.write(s)
    return s.getvalue()


def _versao(quem, nome: str, dados: bytes) -> dict:
    r = quem.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def _acoes(admin, versao_id: str) -> list[str]:
    return [x["acao"] for x in admin.get("/api/v1/auditoria", params={"limite": 200}).json()["registros"] if x["objeto_id"] == versao_id]


# ---------------------------------------------------------------------- a rota
def test_o_pdf_vai_para_o_quadro_da_plataforma_e_fica_na_auditoria(contas, admin, pdfs):
    pdf = pdfs["peticao.pdf"]
    v = _versao(contas["ana"], "Contrato de Fulana.pdf", pdf)["versao_atual"]
    r = contas["ana"].get(f"/api/v1/versoes/{v['id']}/impressao")
    assert r.status_code == 200 and r.content == pdf and r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"] == "inline"      # sem o nome: o Firefox o guardaria no histórico, como título da aba
    assert r.headers["x-frame-options"] == "SAMEORIGIN" and r.headers["content-security-policy"] == "frame-ancestors 'self'"
    assert r.headers["cache-control"] == "no-store"
    assert _acoes(admin, v["id"]).count("versao.imprimir") == 1 and "versao.baixar" not in _acoes(admin, v["id"])


def test_as_outras_respostas_continuam_fora_de_quadros(contas, pdfs):
    v = _versao(contas["ana"], "outra.pdf", pdfs["peticao.pdf"])["versao_atual"]
    for caminho in (f"/api/v1/versoes/{v['id']}/conteudo", f"/api/v1/versoes/{v['id']}/impressao?conferir=true", "/"):
        r = contas["ana"].get(caminho)
        assert r.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in r.headers["content-security-policy"], caminho


def test_a_pergunta_antes_diz_o_tamanho_e_nao_conta_como_impressao(contas, admin, pdfs):
    v = _versao(contas["ana"], "pergunta.pdf", pdfs["peticao.pdf"])["versao_atual"]
    r = contas["ana"].get(f"/api/v1/versoes/{v['id']}/impressao", params={"conferir": True})
    assert r.json() == {"ok": True, "tamanho": len(pdfs["peticao.pdf"])}
    assert "versao.imprimir" not in _acoes(admin, v["id"])


def test_so_imprime_quem_pode_ler(contas, pdfs):
    ana, bruno = contas["ana"], contas["bruno"]
    d = _versao(ana, "reservado.pdf", pdfs["peticao.pdf"])
    rota = f"/api/v1/versoes/{d['versao_atual']['id']}/impressao"
    assert bruno.get(rota).status_code == bruno.get(rota, params={"conferir": True}).status_code == 404
    c = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos",
                 json={"tipo": "usuario", "alvo_id": bruno.id, "papel": "leitor", "confirmar_sem_verificacao": True}).json()
    assert bruno.get(rota).status_code == 200
    assert ana.delete(f"/api/v1/compartilhamentos/{c['id']}").status_code == 200
    assert bruno.get(rota).status_code == 404


@pytest.mark.parametrize("algoritmo", ["RC4-128", "AES-128", "AES-256"])
@pytest.mark.parametrize("abrir, permissoes, codigo", [
    ("segredo", TUDO, "pdf_protegido"),
    ("", TUDO & ~Pode.PRINT & ~Pode.PRINT_TO_REPRESENTATION, "impressao_proibida"),
    ("", TUDO & ~Pode.PRINT_TO_REPRESENTATION, None),       # deixa imprimir, só que em baixa qualidade
    ("", TUDO & ~Pode.EXTRACT & ~Pode.MODIFY, None)])
def test_o_leitor_do_navegador_nao_diz_por_que_nao_imprimiu_e_a_plataforma_diz(contas, admin, pdfs, algoritmo, abrir, permissoes, codigo):
    v = _versao(contas["ana"], "protegido.pdf", _protegido(pdfs["peticao.pdf"], abrir, permissoes, algoritmo))["versao_atual"]
    for conferir in (True, False):
        r = contas["ana"].get(f"/api/v1/versoes/{v['id']}/impressao", params={"conferir": conferir})
        assert r.status_code == (422 if codigo else 200), r.text
        if codigo:
            assert r.json()["erro"]["codigo"] == codigo and "Remover senha" in r.json()["erro"]["mensagem"]
    assert ("versao.imprimir" in _acoes(admin, v["id"])) is (codigo is None)


def test_pdf_que_a_plataforma_nao_le_fica_para_o_navegador_tentar():
    assert ferramentas_pdf.protecao(b"%PDF-1.7\nisto nao e um pdf\n%%EOF") == {"pede_senha": False, "imprimir": True, "copiar": True, "alterar": True}


# ---------------------------------------------------------------------- a tela
IMPRIMIR = """
      const { imprimirPdf, saidasDoArquivo } = await import(new URL("imprimir.js", web));
      const rota = "/api/v1/versoes/v1/impressao";
      const quadros = () => corpo.todos("iframe"), dialogos = () => corpo.todos("dialog");
      let impressos = [];
      const abrir = (imprimir = (q) => impressos.push(q)) => { const q = quadros().at(-1); q.contentWindow = { focus() {}, print: () => imprimir(q) }; return q.disparar("load"); };
      const com = (nome, valor) => Object.defineProperty(navigator, nome, { value: valor, configurable: true });
      respostas[rota + "?conferir=true"] = { ok: true, tamanho: 1000 };
"""


def test_imprimir_abre_a_impressao_do_navegador_com_o_pdf():
    executar(IMPRIMIR + """
      await imprimirPdf("v1", "Contrato.pdf");
      assert.equal(quadros().length, 1);
      assert.equal(quadros()[0].getAttribute("src"), rota);
      assert.equal(impressos.length, 0);                 // antes de o PDF chegar, sairia uma folha em branco
      await abrir();
      assert.equal(impressos.length, 1);
      await imprimirPdf("v1", "Contrato.pdf"); await abrir();
      assert.equal(quadros().length, 1);                 // o PDF anterior não fica na memória
      assert.equal(impressos.length, 2);
      assert.equal(dialogos().length, 0);
      base.app.esquecerImpressao();
      assert.equal(quadros().length, 0);""")


def test_a_recusa_do_servidor_aparece_e_nada_e_impresso():
    executar(IMPRIMIR + """
      globalThis.fetch = async () => ({ ok: false, status: 422, json: async () => ({ erro: { codigo: "impressao_proibida", mensagem: "Este PDF não permite impressão." } }) });
      await imprimirPdf("v1", "Contrato.pdf");
      assert.equal(quadros().length, 0);
      assert.ok(avisos.textContent.includes("Este PDF não permite impressão."), avisos.textContent);""")


def test_no_celular_a_tela_explica_o_caminho():
    executar(IMPRIMIR + """
      com("pdfViewerEnabled", false);                    // Android: o navegador só baixa
      imprimirPdf("v1", "Contrato.pdf"); await esperar();
      assert.equal(quadros().length, 0);
      assert.ok(botaoDe(corpo, "Baixar"), corpo.textContent);
      dialogos()[0].close();
      com("pdfViewerEnabled", true); com("userAgent", "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)");
      imprimirPdf("v1", "Contrato.pdf"); await esperar();  // iPhone: do quadro sairia só a primeira página
      assert.equal(quadros().length, 0);
      const a = dialogos()[0].todos("a")[0];
      assert.equal(a.getAttribute("href"), rota);
      assert.equal(a.getAttribute("target"), "_blank");
      assert.ok(a.getAttribute("rel").includes("noopener"));""")


def test_se_o_navegador_nao_imprimir_do_quadro_sobra_abrir_em_outra_aba():
    executar(IMPRIMIR + """
      await imprimirPdf("v1", "Contrato.pdf");
      abrir(() => { throw new Error("Permission denied"); }); await esperar();
      assert.equal(dialogos()[0].todos("a")[0].getAttribute("href"), rota);
      assert.equal(quadros().length, 0);""")


def test_so_o_dono_ve_o_compartilhar():
    executar(IMPRIMIR + """
      const nomes = (a) => saidasDoArquivo(a, { id: "v1" }).map((x) => x.rotulo).join(" ");
      assert.equal(nomes({ id: "d1", nome: "a.pdf", sou_dono: true }), "Baixar Imprimir Compartilhar");
      assert.equal(nomes({ id: "d1", nome: "a.pdf", sou_dono: false }), "Baixar Imprimir");""")


def test_compartilhar_abre_uma_caixa_e_a_confirmacao_aparece_nela():
    """Um aviso flutuante ficaria atrás da caixa, e o leitor de tela não o leria."""
    executar("""
      await import(new URL("detalhes.js", web));
      respostas["/api/v1/arquivos/d1"] = { id: "d1", nome: "Contrato.pdf", sou_dono: true, versoes: [{ id: "v1", numero: 1 }], compartilhamentos: [] };
      respostas["/api/v1/diretorio"] = { usuarios: [{ id: "u2", nome: "Beatriz" }], equipes: [] };
      respostas["/api/v1/arquivos/d1/compartilhamentos"] = { id: "c1", tipo: "usuario", papel: "comentarista", compartilhamentos: [] };
      base.app.compartilharArquivo("d1"); await esperar();
      const caixa = corpo.todos("dialog")[0], alvo = caixa.todos("select")[0];
      assert.ok(caixa.textContent.includes("Contrato.pdf"), caixa.textContent);
      await botaoDe(caixa, "Compartilhar").disparar("click");       // ninguém vem escolhido: o arquivo é sigiloso
      assert.ok(caixa.textContent.includes("Escolha com quem compartilhar."), caixa.textContent);
      alvo.value = "usuario:u2";
      await botaoDe(caixa, "Compartilhar").disparar("click"); await esperar();
      assert.ok(caixa.textContent.includes("Compartilhado com Beatriz como comentarista."), caixa.textContent);
      assert.equal(avisos.textContent, "");""")
