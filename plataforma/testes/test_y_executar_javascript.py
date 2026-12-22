"""Executar o JavaScript do PDF (PDF-37, ADR 71): recusado por padrão; só a própria pessoa libera, um arquivo de cada vez, na
interface. O código roda no PdfCraft, isolado; o que ele tenta fazer fora do documento só aparece no relatório."""

from __future__ import annotations

import io
import json

import pytest
from pypdf import PdfReader

from autospdf import catalogo, execucao_js, riscos, sinteticos
from autospdf.adaptadores.pdfcraft import FalhaExecucao

ACEITE = "javascript_pdf:1"
ABRIR = ('var g=(typeof g=="undefined")?1:g+1; this.getField("quantidade").value=Number(this.getField("quantidade").value)+1;'
         'app.alert("Bem-vindo "+g); console.println("aberto"); app.launchURL("http://exemplo.invalid/");')
BOTAO = 'this.getField("valor").value=10; this.submitForm("http://exemplo.invalid/x"); app.alert("feito");'


def _versao(u, dados: bytes, nome="Planilha.pdf") -> str:
    return u.enviar(nome, dados).json()["versao_atual"]["id"]


def _rodar(u, vid, executor, aceite=ACEITE, **parametros):
    r = u.post("/api/v1/operacoes/executar_javascript", json={"entradas": [vid], "parametros": parametros, **({"aceite_riscos": aceite} if aceite else {})})
    if r.status_code != 202:
        return r, None
    executor.executar_pendentes()
    return r, u.get(f"/api/v1/trabalhos/{r.json()['id']}").json()


def _campos(u, versao_id: str) -> dict:
    dados = u.get(f"/api/v1/versoes/{versao_id}/conteudo").content
    return {k: str(v.get("/V") or "") for k, v in PdfReader(io.BytesIO(dados)).get_fields().items()}


def test_sem_o_aceite_nada_roda(contas, executor, estado):
    ana = contas["ana"]
    vid = _versao(ana, sinteticos.formulario_com_javascript(ABRIR, BOTAO))
    for aceite in ("", "sim", "javascript_pdf:0", "office_macro:1"):
        r, _ = _rodar(ana, vid, executor, aceite=aceite)
        assert r.status_code == 409 and r.json()["erro"]["codigo"] == "risco_requer_aceite", r.text
        assert r.json()["erro"]["risco"]["aceite"] == ACEITE and len(r.json()["erro"]["risco"]["pontos"]) >= 3
    r = ana.post("/api/v1/lotes", json={"operacao": "executar_javascript", "entradas": [vid], "parametros": {}})
    assert r.status_code >= 400
    with estado.banco.conexao() as c:
        assert c.execute("SELECT count(*) AS n FROM trabalhos WHERE operacao = 'executar_javascript' AND %s = ANY(entradas::text[])", (vid,)).fetchone()["n"] == 0


def test_abre_calcula_e_relata_o_que_o_codigo_tentou(contas, executor, estado):
    ana = contas["ana"]
    vid = _versao(ana, sinteticos.formulario_com_javascript(ABRIR, BOTAO))
    _, t = _rodar(ana, vid, executor)
    assert t["estado"] == "concluido", t["erro"]
    novo = t["resultado"]["saidas"][0]
    assert _campos(ana, novo["versao_id"])["total"] == "600" and _campos(ana, novo["versao_id"])["quantidade"] == "4"   # rodou uma vez só
    assert _campos(ana, vid)["total"] == "0"                                                                             # o original fica
    assert t["resultado"]["conferencia"]["estado"] == "conferida" and t["resultado"]["relatorio"] is True
    rel = ana.get(f"/api/v1/trabalhos/{t['id']}/relatorio").json()
    texto = json.dumps(rel, ensure_ascii=False)
    for parte in ("quantidade", "3 → 4", "0 → 600", "Bem-vindo 1", "aberto", "http://exemplo.invalid/"):
        assert parte in texto, parte
    # o que o documento e o código dizem não fica nos dados abertos do trabalho nem na trilha
    assert "Bem-vindo" not in json.dumps(t["resultado"]) and "exemplo.invalid" not in json.dumps(t["resultado"])
    with estado.banco.conexao() as c:
        a = c.execute("SELECT * FROM auditoria WHERE acao = 'risco.aceitar' ORDER BY id DESC LIMIT 1").fetchone()
    assert a["detalhe"]["aceite"] == ACEITE and str(a["ator_id"]) == ana.id


def test_aciona_o_botao_pedido(contas, executor):
    ana = contas["ana"]
    vid = _versao(ana, sinteticos.formulario_com_javascript(ABRIR, BOTAO))
    _, t = _rodar(ana, vid, executor, botao="botao")
    assert t["estado"] == "concluido", t["erro"]
    assert _campos(ana, t["resultado"]["saidas"][0]["versao_id"])["total"] == "40"
    texto = json.dumps(ana.get(f"/api/v1/trabalhos/{t['id']}/relatorio").json(), ensure_ascii=False)
    assert "feito" in texto and "http://exemplo.invalid/x" in texto
    _, t = _rodar(ana, vid, executor, botao="quantidade")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "botao_inexistente"


def test_codigo_que_nao_muda_nada_so_gera_relatorio(contas, executor):
    ana = contas["ana"]
    vid = _versao(ana, sinteticos.peticao_com_javascript())
    _, t = _rodar(ana, vid, executor)
    assert t["estado"] == "concluido", t["erro"]
    assert "saidas" not in t["resultado"] and "boas-vindas" in ana.get(f"/api/v1/trabalhos/{t['id']}/relatorio").text
    _, t = _rodar(ana, _versao(ana, sinteticos.peticao()), executor)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "sem_javascript"


@pytest.mark.parametrize("codigo", ["while(true){}", "function f(){f()} f();", "throw new Error('proposital')"])
def test_codigo_com_defeito_nao_trava_a_fila(contas, executor, codigo):
    ana = contas["ana"]
    _, t = _rodar(ana, _versao(ana, sinteticos.formulario_com_javascript(codigo, "")), executor)
    assert t["estado"] == "concluido", t["erro"]          # o cálculo dos campos ainda roda; o defeito vai para o relatório
    assert any(k == "Erros no código" and v >= 1 for k, v in t["resultado"]["inspecao"]["resumo"])


def test_codigo_que_estoura_o_limite_nao_altera_nada(contas, executor, monkeypatch):
    ana = contas["ana"]
    vid = _versao(ana, sinteticos.formulario_com_javascript(ABRIR, ""))

    def estourou(*a, **k):
        raise FalhaExecucao("falha_tecnica", "script worker did not complete within its limit")

    monkeypatch.setattr(executor.pdfcraft, "executar_javascript", estourou)
    _, t = _rodar(ana, vid, executor)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "javascript_interrompido" and "Nada foi alterado" in t["erro"]["mensagem"]


def test_exige_acesso_e_decisao_sobre_pdf_assinado(contas, executor):
    ana, bruno = contas["ana"], contas["bruno"]
    assert _rodar(bruno, _versao(ana, sinteticos.formulario_com_javascript(ABRIR, "")), executor)[0].status_code == 404
    r, _ = _rodar(ana, _versao(ana, sinteticos.peticao_assinada(), "Assinado.pdf"), executor)
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao"


def test_administracao_pode_proibir(contas, executor, estado, monkeypatch):
    ana = contas["ana"]
    vid = _versao(ana, sinteticos.formulario_com_javascript(ABRIR, BOTAO))
    r = ana.post("/api/v1/operacoes/executar_javascript", json={"entradas": [vid], "parametros": {}, "aceite_riscos": ACEITE})
    assert r.status_code == 202
    object.__setattr__(estado.config, "permitir_javascript_pdf", False)
    try:
        assert _rodar(ana, vid, executor)[0].json()["erro"]["codigo"] == "risco_proibido"
        assert not next(o for o in ana.get("/api/v1/operacoes").json()["operacoes"] if o["id"] == "executar_javascript")["disponivel"]
        executor.executar_pendentes()                      # proibido depois do pedido: o que estava na fila também não roda
        t = ana.get(f"/api/v1/trabalhos/{r.json()['id']}").json()
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == "risco_proibido"
    finally:
        object.__setattr__(estado.config, "permitir_javascript_pdf", True)


def test_so_pela_interface():
    op = catalogo.OPERACOES["executar_javascript"]
    assert op.canais == ("web",) and not op.automatizavel and op.risco == "javascript_pdf" and op.tentativas == 1
    with pytest.raises(riscos.RiscoRecusado):
        riscos.exigir("javascript_pdf", ACEITE, permitido=True, canal="mcp")


def _mexer(dados: bytes, acao) -> bytes:
    from pypdf import PdfWriter

    w = PdfWriter(clone_from=io.BytesIO(dados))
    acao(w, {a.get_object()["/T"]: a.get_object() for a in w.pages[0]["/Annots"]})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_campo_escondido_ou_mudado_de_lugar_aparece_na_conferencia():
    from pypdf.generic import ArrayObject, NameObject, NumberObject

    a = sinteticos.formulario_com_javascript("", "app.beep();")
    assert execucao_js.conferir(a, _mexer(a, lambda w, c: None))["propriedades"] == 0        # regravar o arquivo não é mudança
    b = _mexer(a, lambda w, c: (c["valor"].update({NameObject("/F"): NumberObject(2)}),
                                c["total"].update({NameObject("/Rect"): ArrayObject([NumberObject(v) for v in (10, 10, 90, 30)])})))
    r = execucao_js.conferir(a, b)
    assert r["estado"] == "conferida" and r["propriedades"] == 2 and not r["mudancas"]


@pytest.mark.parametrize("chave", ["/A", "/AA"])
def test_acao_trocada_e_recusada(chave):
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject

    a = sinteticos.formulario_com_javascript("", "app.beep();")
    nova = DictionaryObject({NameObject("/S"): NameObject("/URI"), NameObject("/URI"): TextStringObject("http://exemplo.invalid/")})
    r = execucao_js.conferir(a, _mexer(a, lambda w, c: c["botao"].update({NameObject(chave): nova if chave == "/A" else DictionaryObject({NameObject("/U"): nova})})))
    assert r["estado"] == "divergente" and "páginas" in r["motivo"]


def test_codigo_que_esconde_um_campo_e_relatado(contas, executor):
    ana = contas["ana"]
    _, t = _rodar(ana, _versao(ana, sinteticos.formulario_com_javascript('this.getField("valor").display = display.hidden;', "")), executor)
    assert t["estado"] == "concluido", t["erro"]
    assert ["Campos com outra configuração", 1] in t["resultado"]["inspecao"]["resumo"] and t["resultado"]["saidas"]


def test_mudanca_fora_dos_campos_e_recusada():
    a = sinteticos.formulario_com_javascript("", "")
    assert execucao_js.conferir(a, a)["estado"] == "conferida" and not execucao_js.conferir(a, a)["mudancas"]
    assert execucao_js.conferir(a, sinteticos.peticao())["estado"] == "divergente"
