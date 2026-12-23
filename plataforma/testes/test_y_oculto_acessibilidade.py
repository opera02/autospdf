"""Informação oculta e versões anteriores (PDF-35) e acessibilidade (PDF-33), com o PdfCraft.

O relatório de informação oculta só leva contagens: nada do que está escondido (anexos, metadados, scripts) aparece no
resultado nem no relatório. Recuperar uma versão é cortar o arquivo no fim dela; remover a informação oculta é
conferido por recontagem num processo novo e por leitura independente (pypdf). A correção de acessibilidade é
conferida pelo pypdf (idioma, título, tabulação, estrutura e texto das páginas)."""

from __future__ import annotations

import io
import json

from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Text

from autospdf import acessibilidade, catalogo, oculto, sinteticos

SEGREDO = "Fulano Sigiloso da Silva"


def _doc(u, nome, dados):
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def _relatorio(u, t) -> dict:
    r = u.get(f"/api/v1/trabalhos/{t['id']}/relatorio")
    assert r.status_code == 200, r.text
    return r.json()


def _tabela(rel, titulo) -> list[list]:
    return next(s for s in rel["secoes"] if s["titulo"] == titulo)["tabela"]["linhas"]


def _ler(u, versao_id) -> bytes:
    return u.get(f"/api/v1/versoes/{versao_id}/conteudo").content


def com_ocultos() -> tuple[bytes, bytes]:
    """(primeira versão, arquivo com uma atualização incremental). A primeira tem anexo, comentário, script e metadados."""
    w = PdfWriter(clone_from=io.BytesIO(sinteticos.peticao_com_javascript()))  # scripts ao abrir, na árvore de nomes e num link
    w.add_attachment("segredo-cliente.txt", b"dados do cliente")
    w.add_annotation(0, Text(rect=(50, 700, 80, 730), text="nota interna: " + SEGREDO))
    w.add_metadata({"/Author": SEGREDO, "/Subject": "Rascunho interno"})
    b = io.BytesIO()
    w.write(b)
    primeira = b.getvalue()
    w2 = PdfWriter(io.BytesIO(primeira), incremental=True)
    w2.add_metadata({"/Keywords": "versão final"})
    b2 = io.BytesIO()
    w2.write(b2)
    return primeira, b2.getvalue()


def test_catalogo():
    ops = catalogo.OPERACOES
    for i in ("informacao_oculta", "verificar_acessibilidade"):
        assert ops[i].saida == "relatorio" and not ops[i].altera_conteudo and ops[i].componente == "pdfcraft", i
    for i in ("remover_informacao_oculta", "corrigir_acessibilidade"):
        assert ops[i].saida == "pdf" and ops[i].altera_conteudo, i
        assert "confirmar_alteracao_assinado" in {p.nome for p in ops[i].parametros}, i
    padrao = next(p for p in ops["remover_informacao_oculta"].parametros if p.nome == "categorias").padrao
    assert "hidden-text" not in padrao and "form-fields" not in padrao and "bookmarks" not in padrao  # OCR, edição e navegação
    assert "OCR" in next(p for p in ops["remover_informacao_oculta"].parametros if p.nome == "categorias").ajuda
    assert not ops["recuperar_revisao"].altera_conteudo
    assert [o for o, _ in next(p for p in ops["recuperar_revisao"].parametros if p.nome == "destino").opcoes] == ["novo_documento"]
    assert "PDF/UA" in ops["verificar_acessibilidade"].observacao  # não declara conformidade


def test_informacao_oculta_so_contagens(contas, executor):
    ana = contas["ana"]
    _, dados = com_ocultos()
    d = _doc(ana, "Com ocultos.pdf", dados)
    _, t = ana.operar("informacao_oculta", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t.get("erro")
    resumo = dict(t["resultado"]["inspecao"]["resumo"])
    assert resumo["Versões anteriores dentro do arquivo"] == 1 and resumo["Itens ocultos"] >= 4, resumo
    assert any("versão(ões) anterior" in a for a in t["resultado"]["inspecao"]["alertas"])
    rel = _relatorio(ana, t)
    cats = dict(_tabela(rel, "Informação oculta por categoria"))
    for c in ("metadata", "attachments", "comments", "links-actions-scripts"):
        assert cats[oculto.NOMES[c]] >= 1, (c, cats)
    assert cats[oculto.NOMES["hidden-text"]] == 0
    revs = _tabela(rel, "Versões salvas dentro do arquivo")
    assert [r[0] for r in revs] == [1, 2] and revs[-1][3] == "atual" and sum(r[1] for r in revs) == len(dados)
    tudo = json.dumps([t["resultado"], rel], ensure_ascii=False)
    assert SEGREDO not in tudo and "segredo-cliente" not in tudo and "app.alert" not in tudo  # só contagens


def test_recuperar_versao_anterior(contas, executor):
    ana = contas["ana"]
    primeira, dados = com_ocultos()
    d = _doc(ana, "Duas versões.pdf", dados)
    _, t = ana.operar("recuperar_revisao", [d["versao_atual"]["id"]], executor, revisao=1)
    assert t["estado"] == "concluido", t.get("erro")
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["revisao"] == 1 and c["de"] == 2 and c["prefixo_do_atual"] is True, c
    saida = t["resultado"]["saidas"][0]
    assert saida["documento_id"] != d["id"]  # sempre arquivo novo
    recuperado = _ler(ana, saida["versao_id"])
    assert recuperado == primeira  # exatamente o arquivo antes da atualização
    assert "/Keywords" not in (PdfReader(io.BytesIO(recuperado)).metadata or {})
    assert any(x["nome"] == "Duas versões (versão 1 de 2).pdf" for x in ana.get("/api/v1/arquivos").json()["arquivos"])

    _, t = ana.operar("recuperar_revisao", [d["versao_atual"]["id"]], executor, revisao=2)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "revisao_atual", t
    _, t = ana.operar("recuperar_revisao", [d["versao_atual"]["id"]], executor, revisao=5)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "revisao_inexistente", t
    r, _ = ana.operar("recuperar_revisao", [d["versao_atual"]["id"]], executor, revisao=0)
    assert r.status_code == 422, r.text


def test_remover_informacao_oculta(contas, executor):
    ana = contas["ana"]
    _, dados = com_ocultos()
    d = _doc(ana, "Para limpar.pdf", dados)
    _, t = ana.operar("remover_informacao_oculta", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t.get("erro")
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["categorias_removidas"] == len(oculto.PADRAO_REMOVER) and c["paginas"] == 2, c
    assert c["restante"] == "data de modificação gravada ao salvar", c
    limpo = _ler(ana, t["resultado"]["saidas"][0]["versao_id"])
    r = PdfReader(io.BytesIO(limpo))
    raiz = r.trailer["/Root"].get_object()
    assert "/Names" not in raiz or "/EmbeddedFiles" not in raiz["/Names"].get_object()
    assert "/OpenAction" not in raiz and not [a for pg in r.pages for a in (pg.get("/Annots") or [])]
    assert SEGREDO.encode() not in limpo and b"segredo-cliente" not in limpo and b"app.alert" not in limpo and b"submitForm" not in limpo
    assert limpo.count(b"%%EOF") == 1  # regravado inteiro: as versões anteriores não estão mais no arquivo
    info = r.trailer.get("/Info")
    assert set(info.get_object() if info else {}) <= {"/ModDate"} and "/Metadata" not in raiz  # sem autor, assunto ou XMP
    assert [p.extract_text().split("\n")[0] for p in r.pages] == ["Petição 1", "Petição 2"]

    # depois de limpo não há o que remover nessas categorias: nada é gravado, e a mensagem não diz que o componente falhou
    _, t2 = ana.operar("remover_informacao_oculta", [t["resultado"]["saidas"][0]["versao_id"]], executor, categorias=["attachments"])
    assert t2["estado"] == "falhou" and t2["erro"]["codigo"] == "nada_a_remover", t2
    assert t2["erro"]["mensagem"] == "Este PDF não tem nada das categorias escolhidas. Não há o que remover.", t2


def test_sem_nada_nas_categorias_mas_com_versoes_anteriores(contas, executor):
    """As versões anteriores podem ser recuperadas por quem recebe o arquivo: dizer só “não há o que remover” esconderia isso."""
    ana = contas["ana"]
    w = PdfWriter(clone_from=io.BytesIO(sinteticos.peticao()))
    w.write(b := io.BytesIO())
    w2 = PdfWriter(io.BytesIO(b.getvalue()), incremental=True)
    w2.pages[0].rotate(90)
    w2.write(b2 := io.BytesIO())
    d = _doc(ana, "Com versão anterior.pdf", b2.getvalue())
    _, t = ana.operar("remover_informacao_oculta", [d["versao_atual"]["id"]], executor, categorias=["attachments"])
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "nada_a_remover", t
    assert "guarda 1 versão anterior" in t["erro"]["mensagem"] and "“Reparar”" in t["erro"]["mensagem"], t
    _, t2 = ana.operar("reparar", [d["versao_atual"]["id"]], executor)   # o caminho que a mensagem indica
    assert t2["estado"] == "concluido", t2.get("erro")
    assert _ler(ana, t2["resultado"]["saidas"][0]["versao_id"]).count(b"%%EOF") == 1


def test_conferencia_da_remocao_pega_sobras():
    _, dados = com_ocultos()
    zerado = {"categorias": {c: 0 for c, _ in oculto.CATEGORIAS}, "revisoes": [{"revisao": 1}]}
    c = oculto.conferir_remocao(dados, dados, ["metadata", "attachments"], zerado)  # recontagem "zerada", mas o arquivo não mudou
    assert c["estado"] == "divergente" and "Metadados" in c["motivo"] and "anexados" in c["motivo"], c
    sobra = {"categorias": {**zerado["categorias"], "comments": 1}, "revisoes": [{"revisao": 1}]}
    assert oculto.conferir_remocao(dados, dados, ["comments"], sobra)["estado"] == "divergente"
    duas = {**zerado, "revisoes": [{"revisao": 1}, {"revisao": 2}]}
    assert "versões anteriores" in oculto.conferir_remocao(dados, dados, ["private-data"], duas)["motivo"]


def test_verificar_e_corrigir_acessibilidade(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Petição acessível.pdf", sinteticos.peticao())
    _, t = ana.operar("verificar_acessibilidade", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t.get("erro")
    resumo = dict(t["resultado"]["inspecao"]["resumo"])
    assert resumo["Reprovadas"] >= 3 and sum(resumo.values()) == 32, resumo
    rel = _relatorio(ana, t)
    regras = {linha[1]: linha[2] for linha in _tabela(rel, "Regras verificadas")}
    assert regras["Título"] == regras["Idioma principal"] == regras["PDF marcado (com estrutura)"] == "Reprovada", regras
    assert "PDF/UA" in rel["aviso"]

    _, t = ana.operar("corrigir_acessibilidade", [d["versao_atual"]["id"]], executor, titulo="Petição inicial")
    assert t["estado"] == "concluido", t.get("erro")
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["marcacao"] == "aplicada" and c["depois"]["reprovadas"] == 0, c
    novo = _ler(ana, t["resultado"]["saidas"][0]["versao_id"])
    r = PdfReader(io.BytesIO(novo))
    raiz = r.trailer["/Root"].get_object()
    assert raiz["/Lang"] == "pt-BR" and r.metadata["/Title"] == "Petição inicial" and "/StructTreeRoot" in raiz
    assert all(pg["/Tabs"] == "/S" for pg in r.pages)

    # PDF com comentário: a marcação automática é recusada, mas título, idioma e tabulação entram
    _, comentado = com_ocultos()
    d2 = _doc(ana, "Comentado.pdf", comentado)
    _, t = ana.operar("corrigir_acessibilidade", [d2["versao_atual"]["id"]], executor, titulo="Comentado", idioma="en-US")
    assert t["estado"] == "concluido", t.get("erro")
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["marcacao"].startswith("não aplicada"), c
    raiz = PdfReader(io.BytesIO(_ler(ana, t["resultado"]["saidas"][0]["versao_id"]))).trailer["/Root"].get_object()
    assert raiz["/Lang"] == "en-US" and "/StructTreeRoot" not in raiz

    r, _ = ana.operar("corrigir_acessibilidade", [d["versao_atual"]["id"]], executor, titulo="x", idioma="klingon")
    assert r.status_code == 422, r.text


def test_conferencia_da_correcao_pega_falta():
    dados = sinteticos.peticao()
    recheck = {"contagem": {"passed": 0, "failed": 0, "manual": 0, "skipped": 0}, "regras": []}
    feito = {"marcacao": "nao_pedida", "marcados": 0, "regras": {}}
    c = acessibilidade.conferir_correcao(dados, dados, titulo="T", idioma="pt-BR", ordem_tabulacao=True, feito=feito, recheck=recheck)
    assert c["estado"] == "divergente" and "idioma" in c["motivo"], c
