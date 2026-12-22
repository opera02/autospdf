"""Inspeção (PDF-31): propriedades do PDF, verificação de PDF/A, JavaScript embutido, incorporação de fontes, remoção
da assinatura digital, renomear pelo título e gravar os comentários da plataforma como notas no PDF.

Relatórios guardam o conteúdo do documento (título, código, falhas) só no relatório cifrado; o resultado do trabalho,
que aparece nas listas, leva apenas contagens."""

from __future__ import annotations

import io
import json

from pypdf import PdfReader

from autospdf import catalogo, sinteticos
from test_e_assinatura import gerar_p12, importar


def _doc(u, nome, dados):
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


com_javascript = sinteticos.peticao_com_javascript


def _relatorio(u, t) -> dict:
    r = u.get(f"/api/v1/trabalhos/{t['id']}/relatorio")
    assert r.status_code == 200, r.text
    return r.json()


def _resumo(t) -> dict:
    assert t["estado"] == "concluido", t
    return dict(t["resultado"]["inspecao"]["resumo"])


def _secao(rel, titulo) -> dict:
    return next(s for s in rel["secoes"] if s["titulo"] == titulo)


def test_catalogo_inspecao():
    ops = catalogo.OPERACOES
    for i in ("informacoes_pdf", "verificar_pdfa", "javascript_pdf"):
        assert ops[i].saida == "relatorio" and not ops[i].altera_conteudo, i
    for i in ("incorporar_fontes", "remover_assinatura_digital", "gravar_comentarios"):
        assert ops[i].saida == "pdf" and ops[i].altera_conteudo, i
        assert "confirmar_alteracao_assinado" in {p.nome for p in ops[i].parametros}, i
    assert "assinatura" in ops["remover_assinatura_digital"].observacao and "preservad" in ops["remover_assinatura_digital"].observacao
    assert "mcp" not in ops["remover_assinatura_digital"].canais  # no MCP a “confirmação” viria do agente, não de uma pessoa
    assert ops["renomear_pelo_titulo"].saida == "relatorio" and not ops["renomear_pelo_titulo"].altera_conteudo
    assert "nunca é executado" in ops["javascript_pdf"].observacao


def test_propriedades_do_pdf(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Petição para inspecionar.pdf", sinteticos.peticao())
    _, t = ana.operar("informacoes_pdf", [d["versao_atual"]["id"]], executor)
    resumo = _resumo(t)
    assert resumo["Páginas"] == 2 and resumo["Protegido por senha"] == "Não" and resumo["Scripts (JavaScript)"] == 0
    assert resumo["Versão do PDF"] == "1.7" and resumo["Tamanho das páginas"] == "A4"
    assert "Petição sintética" not in json.dumps(t["resultado"], ensure_ascii=False)  # o título fica só no relatório cifrado
    rel = _relatorio(ana, t)
    assert rel["tipo"] == "inspecao" and dict(_secao(rel, "Documento")["itens"])["Título"] == "Petição sintética"
    assert dict(_secao(rel, "Permissões")["itens"])["Imprimir"] == "Permitido"
    assert dict(_secao(rel, "Documento")["itens"])["Modo de exibição inicial"] == "Normal"  # e não USE_NONE
    paginas = _secao(rel, "Páginas")["tabela"]
    assert paginas["colunas"][0] == "Página" and len(paginas["linhas"]) == 2

    js = _doc(ana, "Com script.pdf", com_javascript())
    _, t = ana.operar("informacoes_pdf", [js["versao_atual"]["id"]], executor)
    assert _resumo(t)["Scripts (JavaScript)"] == 3  # mesma contagem de “Mostrar JavaScript” (o núcleo só vê a árvore de nomes)
    assert any("JavaScript" in a for a in t["resultado"]["inspecao"]["alertas"])


def test_verificar_pdfa(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Sem PDF-A.pdf", sinteticos.peticao())
    _, t = ana.operar("verificar_pdfa", [d["versao_atual"]["id"]], executor)
    resumo = _resumo(t)
    assert resumo["Declara PDF/A"] == "Não" and resumo["Conforme"] == "Não" and resumo["Falhas"] == 1
    rel = _relatorio(ana, t)
    falhas = rel["secoes"][0]["tabela"]
    assert falhas["colunas"] == ["Regra", "Cláusula", "Mensagem do validador", "Onde"]
    assert "PDF/A" in falhas["linhas"][0][2]


def test_javascript_e_mostrado_sem_executar(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Formulário com script.pdf", com_javascript())
    _, t = ana.operar("javascript_pdf", [d["versao_atual"]["id"]], executor)
    resumo = _resumo(t)
    assert resumo["Scripts encontrados"] == 3 and resumo["Executam ao abrir o documento"] == 2  # o script do documento também roda na abertura
    assert "this.print" not in json.dumps(t["resultado"])  # o código fica só no relatório
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["nucleo"] == c["arvore_de_nomes"] == 1, c
    rel = _relatorio(ana, t)
    scripts = {s["titulo"]: s["codigo"] for s in rel["secoes"]}
    assert scripts["Ao abrir o documento"] == "this.print({bUI: false});"
    assert scripts["Script do documento “boasvindas”"] == "app.alert('boas-vindas');"
    assert scripts["Página 2, link 1"] == "this.submitForm('x');"

    sem = _doc(ana, "Sem script.pdf", sinteticos.peticao())
    _, t = ana.operar("javascript_pdf", [sem["versao_atual"]["id"]], executor)
    assert _resumo(t)["Scripts encontrados"] == 0 and t["resultado"]["inspecao"]["alertas"] == []


def test_incorporar_fontes(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Fontes do sistema.pdf", sinteticos.peticao())
    _, t = ana.operar("incorporar_fontes", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["sem_incorporar_antes"] == ["Helvetica"] and c["sem_incorporar_depois"] == [], c
    nova = t["resultado"]["saidas"][0]["versao_id"]
    r = PdfReader(io.BytesIO(ana.get(f"/api/v1/versoes/{nova}/conteudo").content))
    assert r.pages[0].extract_text().split("\n")[0] == "Petição 1"
    _, t = ana.operar("incorporar_fontes", [nova], executor)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "fontes_ja_incorporadas", t


def test_remover_assinatura_digital(contas, executor):
    ana = contas["ana"]
    cert = importar(ana, gerar_p12("Ana Remoção", "senha-cert-9"), "senha-cert-9").json()
    d = _doc(ana, "Acordo assinado.pdf", sinteticos.peticao())
    _, t = ana.operar("assinar_certificado", [d["versao_atual"]["id"]], executor, certificado=cert["id"],
                      senha_certificado="senha-cert-9", pagina=0, posicao="inferior_direito")
    assinada = t["resultado"]["saidas"][0]["versao_id"]

    r, _ = ana.operar("remover_assinatura_digital", [assinada], executor)  # sem a confirmação explícita: recusa no pedido
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao", r.text

    _, t = ana.operar("remover_assinatura_digital", [assinada], executor, confirmar_alteracao_assinado=True)
    assert t["estado"] == "concluido", t.get("erro")
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["assinaturas_antes"] == 1 and c["assinaturas_depois"] == 0, c
    sem = t["resultado"]["saidas"][0]["versao_id"]
    r = PdfReader(io.BytesIO(ana.get(f"/api/v1/versoes/{sem}/conteudo").content))
    assert not [f for f in (r.get_fields() or {}).values() if f.get("/FT") == "/Sig"]
    assert r.pages[1].extract_text().split("\n")[0] == "Petição 2"
    versoes = ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]
    assert {v["id"]: v["assinado"] for v in versoes}[sem] is False
    assert {v["id"]: v["assinado"] for v in versoes}[assinada] is True  # o original assinado continua lá

    nunca = _doc(ana, "Nunca assinado.pdf", sinteticos.peticao())
    _, t = ana.operar("remover_assinatura_digital", [nunca["versao_atual"]["id"]], executor)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "sem_assinatura", t


def test_renomear_pelo_titulo(contas, executor):
    ana, bruno = contas["ana"], contas["bruno"]
    d = _doc(ana, "digitalizacao-0042.pdf", sinteticos.peticao())
    _, t = ana.operar("renomear_pelo_titulo", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t
    assert t["resultado"]["renomeado"] == {"documento_id": d["id"], "de": "digitalizacao-0042.pdf", "para": "Petição 1.pdf"}
    doc = ana.get(f"/api/v1/arquivos/{d['id']}").json()
    assert doc["nome"] == "Petição 1.pdf" and [v["numero"] for v in doc["versoes"]] == [1]  # nenhuma versão nova

    sh = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos",
                  json={"tipo": "usuario", "alvo_id": bruno.id, "confirmar_sem_verificacao": True})
    assert sh.status_code == 201, sh.text
    _, t = bruno.operar("renomear_pelo_titulo", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "falhou", t  # só quem é dono renomeia
    assert ana.get(f"/api/v1/arquivos/{d['id']}").json()["nome"] == "Petição 1.pdf"


def test_gravar_comentarios_como_notas(contas, executor):
    ana, bruno = contas["ana"], contas["bruno"]
    d = _doc(ana, "Minuta revisada.pdf", sinteticos.peticao())
    vid = d["versao_atual"]["id"]
    _, t = ana.operar("gravar_comentarios", [vid], executor)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "sem_comentarios", t

    url = f"/api/v1/arquivos/{d['id']}/comentarios"
    k1 = ana.post(url, json={"texto": "Conferir o número do processo.", "versao_id": vid, "pagina": 1}).json()
    k2 = ana.post(url, json={"texto": "Incluir o rol de documentos.", "versao_id": vid, "pagina": 2}).json()
    ana.post(url, json={"texto": "Prazo combinado com o cliente.", "versao_id": vid}).json()
    ana.patch(f"/api/v1/comentarios/{k2['id']}", json={"resolvido": True})
    sh = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos",
                  json={"tipo": "usuario", "alvo_id": bruno.id, "confirmar_sem_verificacao": True})
    assert sh.status_code == 201, sh.text
    assert bruno.post(url, json={"texto": "Número conferido.", "resposta_a": k1["id"]}).status_code == 201

    _, t = ana.operar("gravar_comentarios", [vid], executor)
    assert t["estado"] == "concluido", t
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["notas"] == 2 and c["resolvidos_fora"] == 1, c
    nova = t["resultado"]["saidas"][0]["versao_id"]
    r = PdfReader(io.BytesIO(ana.get(f"/api/v1/versoes/{nova}/conteudo").content))
    notas = [(i, a.get_object()) for i, p in enumerate(r.pages, 1) for a in p.get("/Annots", []) if a.get_object()["/Subtype"] == "/Text"]
    textos = {i: str(a["/Contents"]) for i, a in notas}
    assert set(textos) == {1}  # o comentário sem página também vai para a página 1
    conteudos = [str(a["/Contents"]) for _, a in notas]
    assert any(x.startswith("Conferir o número do processo.") and "Bruno" in x and "Número conferido." in x for x in conteudos)
    assert any(x == "Prazo combinado com o cliente." for x in conteudos)
    assert all(str(a["/T"]) for _, a in notas)  # autor preenchido

    _, t = ana.operar("gravar_comentarios", [vid], executor, incluir_resolvidos=True)
    assert t["resultado"]["conferencia"]["notas"] == 3
