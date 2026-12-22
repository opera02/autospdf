"""Etapa 1: dividir, organizar páginas, marcadores, tarja por área, comparação, validação de assinaturas,
leitura de páginas, metadados e marcadores. Executado contra o núcleo Stirling real; conferência por pypdf."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import httpx
import pytest
from pypdf import PdfReader

from autospdf import catalogo, ferramentas_pdf, sinteticos

from conftest import URL_NUCLEO

P = sinteticos.Pagina
PAGINAS_3 = sinteticos.montar_pdf([P().texto(72, 760, f"Página {i}", 24) for i in (1, 2, 3)], "Três páginas")
PAGINAS_5 = sinteticos.montar_pdf([P().texto(72, 760, f"Folha {i}", 24) for i in range(1, 6)], "Cinco páginas")
COM_CPF = sinteticos.montar_pdf([P().texto(72, 760, "Anexo 1", 28).texto(72, 700, sinteticos.TRECHO_SIGILOSO, 16)], "Com CPF")


def textos(dados: bytes) -> list[str]:
    return [(p.extract_text() or "").strip() for p in PdfReader(io.BytesIO(dados)).pages]


def baixar(u, versao_id: str) -> bytes:
    r = u.get(f"/api/v1/versoes/{versao_id}/conteudo")
    assert r.status_code == 200, r.text
    return r.content


def enviar(u, nome: str, dados: bytes) -> dict:
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------- leitura de páginas
def test_paginas_metadados_marcadores_e_isolamento(contas):
    ana, bruno = contas["ana"], contas["bruno"]
    d = enviar(ana, "Leitura.pdf", PAGINAS_3)
    vid = d["versao_atual"]["id"]

    r = ana.get(f"/api/v1/versoes/{vid}/paginas")
    assert r.status_code == 200 and r.json()["paginas"] == 3 and r.json()["tamanhos"][0] == [595.0, 842.0]
    meta = ana.get(f"/api/v1/versoes/{vid}/metadados").json()
    assert meta["paginas"] == 3 and meta["sha256"] == d["versao_atual"]["sha256"] and meta["assinaturas"] == 0
    assert meta["javascript"] is False
    assert ana.get(f"/api/v1/versoes/{vid}/marcadores").json()["marcadores"] == []

    png = ana.get(f"/api/v1/versoes/{vid}/paginas/2/miniatura?largura=200")
    assert png.status_code == 200 and png.content.startswith(b"\x89PNG") and "no-store" in png.headers["cache-control"]
    assert ana.get(f"/api/v1/versoes/{vid}/paginas/4/miniatura").status_code == 404

    # Bruno (outra equipe) não alcança nada, nem pelo cache já preenchido pela Ana.
    for rota in ("paginas", "metadados", "marcadores", "paginas/2/miniatura?largura=200"):
        assert bruno.get(f"/api/v1/versoes/{vid}/{rota}").status_code == 404, rota


# ---------------------------------------------------------------------------- organizar, dividir, marcadores
def test_organizar_paginas_ordem_rotacao_e_exclusao(contas, executor):
    ana = contas["ana"]
    d = enviar(ana, "Organizar.pdf", PAGINAS_3)
    plano = [{"pagina": 3, "rotacao": 0}, {"pagina": 1, "rotacao": 90}]
    _, t = ana.operar("organizar_paginas", [d["versao_atual"]["id"]], executor, plano=plano)
    assert t["estado"] == "concluido", t
    assert t["resultado"]["conferencia"]["estado"] == "conferida"
    saida = t["resultado"]["saidas"][0]
    assert saida["documento_id"] == d["id"] and saida["numero"] == 2  # nova versão; a original continua
    dados = baixar(ana, saida["versao_id"])
    assert textos(dados) == ["Página 3", "Página 1"]
    assert [int(p.get("/Rotate", 0)) % 360 for p in PdfReader(io.BytesIO(dados)).pages] == [0, 90]
    assert textos(baixar(ana, d["versao_atual"]["id"])) == ["Página 1", "Página 2", "Página 3"]

    _, t = ana.operar("organizar_paginas", [d["versao_atual"]["id"]], executor, plano=[{"pagina": 7, "rotacao": 0}])
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pagina_inexistente"
    r = ana.post(f"/api/v1/operacoes/organizar_paginas", json={"entradas": [d["versao_atual"]["id"]],
                                                                "parametros": {"plano": [{"pagina": 1, "rotacao": 45}]}})
    assert r.status_code == 422


def test_dividir_cria_um_arquivo_por_parte_na_ordem(contas, executor):
    ana = contas["ana"]
    d = enviar(ana, "Dividir.pdf", PAGINAS_5)
    _, t = ana.operar("dividir", [d["versao_atual"]["id"]], executor, paginas="1,3")
    assert t["estado"] == "concluido", t
    saidas = t["resultado"]["saidas"]
    assert [s["paginas"] for s in saidas] == [1, 2, 2]
    assert [textos(baixar(ana, s["versao_id"])) for s in saidas] == [["Folha 1"], ["Folha 2", "Folha 3"], ["Folha 4", "Folha 5"]]
    nomes = {a["id"]: a["nome"] for a in ana.get("/api/v1/arquivos").json()["arquivos"]}
    assert nomes[saidas[0]["documento_id"]] == "Dividir parte 1.pdf"
    assert len({s["documento_id"] for s in saidas} | {d["id"]}) == 4  # o original não muda


def test_editar_marcadores(contas, executor):
    ana = contas["ana"]
    d = enviar(ana, "Marcadores.pdf", PAGINAS_3)
    arvore = [{"titulo": "Petição", "pagina": 1, "filhos": [{"titulo": "Pedidos", "pagina": 2}]}, {"titulo": "Anexo", "pagina": 3}]
    _, t = ana.operar("editar_marcadores", [d["versao_atual"]["id"]], executor, marcadores=arvore)
    assert t["estado"] == "concluido", t
    lidos = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/marcadores").json()["marcadores"]
    assert lidos == [{"titulo": "Petição", "pagina": 1, "filhos": [{"titulo": "Pedidos", "pagina": 2, "filhos": []}]},
                     {"titulo": "Anexo", "pagina": 3, "filhos": []}]
    r = ana.post("/api/v1/operacoes/editar_marcadores", json={"entradas": [d["versao_atual"]["id"]],
                                                               "parametros": {"marcadores": [{"titulo": "", "pagina": 1}]}})
    assert r.status_code == 422


# ---------------------------------------------------------------------------- tarja por área
def test_tarja_por_area_remove_texto_e_verifica(contas, executor):
    ana = contas["ana"]
    d = enviar(ana, "Tarja area.pdf", COM_CPF)
    assert sinteticos.TRECHO_SIGILOSO in textos(baixar(ana, d["versao_atual"]["id"]))[0]
    area = {"pagina": 1, "x": 66 / 595, "y": (842 - 718) / 842, "largura": 220 / 595, "altura": 26 / 842}
    _, t = ana.operar("tarjar_regioes", [d["versao_atual"]["id"]], executor, regioes=[area])
    assert t["estado"] == "concluido", t
    nova = t["resultado"]["saidas"][0]["versao_id"]
    assert all(sinteticos.TRECHO_SIGILOSO not in x for x in textos(baixar(ana, nova)))
    ver = t["resultado"]["verificacoes"][0]
    assert ver["versao_id"] == nova and ver["estado"] in ("sem_indicios", "indicios", "inconclusiva")
    lista = ana.get(f"/api/v1/versoes/{nova}/verificacoes").json()["verificacoes"]
    assert lista and lista[0]["vigente"] and lista[0]["estado"] == ver["estado"]
    assert "covered_text" not in json.dumps(t)
    # área fora da página é recusada no servidor
    r = ana.post("/api/v1/operacoes/tarjar_regioes", json={"entradas": [d["versao_atual"]["id"]], "parametros": {
        "regioes": [{"pagina": 1, "x": 0.9, "y": 0.1, "largura": 0.5, "altura": 0.1}]}})
    assert r.status_code == 422


def test_conversao_de_areas_para_pontos_do_nucleo():
    area = {"pagina": 1, "x": 0.1, "y": 0.2, "largura": 0.3, "altura": 0.05}
    campos = dict(ferramentas_pdf.campos_tarja(PAGINAS_3, [area]))
    assert campos["redactions[0].page"] == "1"
    assert float(campos["redactions[0].x"]) == pytest.approx(59.5)
    assert float(campos["redactions[0].y"]) == pytest.approx(168.4)
    assert float(campos["redactions[0].width"]) == pytest.approx(178.5)
    assert float(campos["redactions[0].height"]) == pytest.approx(42.1)
    # página exibida com rotação de 90°: a área exibida no topo à esquerda corresponde à base à esquerda sem rotação
    assert ferramentas_pdf._para_pagina_sem_rotacao(90, 0.0, 0.0, 0.2, 0.1) == pytest.approx((0.0, 0.8, 0.1, 0.2))
    assert ferramentas_pdf._para_pagina_sem_rotacao(180, 0.0, 0.0, 0.2, 0.1) == pytest.approx((0.8, 0.9, 0.2, 0.1))
    assert ferramentas_pdf._para_pagina_sem_rotacao(270, 0.0, 0.0, 0.2, 0.1) == pytest.approx((0.9, 0.0, 0.1, 0.2))


# ---------------------------------------------------------------------------- comparação
def test_comparar_e_relatorio_restrito(contas, executor):
    ana, bruno = contas["ana"], contas["bruno"]
    a = sinteticos.montar_pdf([P().texto(72, 760, "Cláusula primeira: prazo de 10 dias", 14), P().texto(72, 760, "Assinaturas", 14)], "A")
    b = sinteticos.montar_pdf([P().texto(72, 760, "Cláusula primeira: prazo de 15 dias", 14), P().texto(72, 760, "Novo anexo", 14),
                               P().texto(72, 760, "Assinaturas", 14)], "B")
    da, db = enviar(ana, "Contrato v1.pdf", a), enviar(ana, "Contrato v2.pdf", b)
    _, t = ana.operar("comparar", [da["versao_atual"]["id"], db["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t
    assert t["resultado"]["comparacao"]["resumo"] == {"paginas_a": 2, "paginas_b": 3, "iguais": 1, "alteradas": 2, "sem_texto": 0}
    assert "_relatorio_blob" not in t["resultado"]
    rel = ana.get(f"/api/v1/trabalhos/{t['id']}/relatorio")
    assert rel.status_code == 200 and rel.headers["cache-control"] == "no-store"
    paginas = rel.json()["paginas"]
    assert [p["estado"] for p in paginas] == ["alterada", "somente_b", "igual"]
    trechos = paginas[0]["trechos"]
    assert {"tipo": "removido", "texto": "10"} in trechos and {"tipo": "adicionado", "texto": "15"} in trechos
    assert bruno.get(f"/api/v1/trabalhos/{t['id']}/relatorio").status_code == 404
    # depois que a Ana perde acesso a uma entrada (exclusão), o relatório deixa de ser servido
    assert ana.delete(f"/api/v1/arquivos/{db['id']}?confirmar=true").status_code == 200
    assert ana.get(f"/api/v1/trabalhos/{t['id']}/relatorio").status_code == 404


# ---------------------------------------------------------------------------- assinaturas
def _pdf_assinado_no_nucleo() -> bytes:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Teste AutosPDF (sintético)")])
    agora = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(agora).not_valid_after(agora.replace(year=agora.year + 1))
            .sign(chave, hashes.SHA256()))
    senha = "teste-sintetico"
    p12 = pkcs12.serialize_key_and_certificates(b"teste", chave, cert, None, serialization.BestAvailableEncryption(senha.encode()))
    r = httpx.post(URL_NUCLEO + "/api/v1/security/cert-sign",
                   files={"fileInput": ("p.pdf", sinteticos.peticao(), "application/pdf"), "p12File": ("t.p12", p12, "application/x-pkcs12")},
                   data={"certType": "PKCS12", "password": senha, "showSignature": "false", "reason": "teste", "location": "local",
                         "name": "teste"}, timeout=120)
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    return r.content


def test_validar_assinaturas(contas, executor):
    ana = contas["ana"]
    assinado = enviar(ana, "Assinado.pdf", _pdf_assinado_no_nucleo())
    assert assinado["versao_atual"]["assinado"] is True
    _, t = ana.operar("validar_assinaturas", [assinado["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t
    res = t["resultado"]
    assert res["total"] == 1 and "ICP-Brasil" in res["aviso"]
    a = res["assinaturas"][0]
    assert a["autoassinado"] is True and a["confiavel"] is False and "valida" in a and a["cobre_documento_inteiro"] is True
    assert ana.get(f"/api/v1/versoes/{assinado['versao_atual']['id']}/metadados").json()["assinaturas"] == 1
    # validar não altera o documento e não exige a confirmação de assinatura
    assert [v["numero"] for v in ana.get(f"/api/v1/arquivos/{assinado['id']}").json()["versoes"]] == [1]

    sem = enviar(ana, "Sem assinatura.pdf", PAGINAS_3)
    _, t = ana.operar("validar_assinaturas", [sem["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido" and t["resultado"]["total"] == 0


def test_catalogo_expoe_tipos_novos(contas):
    ops = {o["id"]: o for o in contas["ana"].get("/api/v1/operacoes").json()["operacoes"]}
    def tipo(op, nome):
        return next(p["tipo"] for p in ops[op]["parametros"] if p["nome"] == nome)
    assert tipo("organizar_paginas", "plano") == "plano_paginas" and tipo("tarjar_regioes", "regioes") == "regioes"
    assert tipo("editar_marcadores", "marcadores") == "marcadores"
    assert ops["comparar"]["entradas"] == {"minimo": 2, "maximo": 2, "formatos": ["application/pdf"]}
    assert ops["tarjar_regioes"]["verificar_apos"] is True and ops["tarjar_texto"]["verificar_apos"] is True
    assert set(catalogo.OPERACOES) >= {"dividir", "organizar_paginas", "editar_marcadores", "tarjar_regioes", "comparar",
                                       "validar_assinaturas"}


# ---------------------------------------------------------------------------- proteção
def test_proteger_e_remover_senha(contas, executor, estado):
    ana = contas["ana"]
    d = enviar(ana, "Senha.pdf", PAGINAS_3)
    _, t = ana.operar("proteger_senha", [d["versao_atual"]["id"]], executor, senha="segredo-teste-1")
    assert t["estado"] == "concluido", t
    assert t["parametros"].get("senha", "••••") == "••••"  # mascarada e apagada ao concluir
    protegido = t["resultado"]["saidas"][0]["versao_id"]
    assert PdfReader(io.BytesIO(baixar(ana, protegido))).is_encrypted

    _, errada = ana.operar("remover_senha", [protegido], executor, senha="senha-errada")
    assert errada["estado"] == "falhou" and errada["erro"]["mensagem"] and "Exception" not in errada["erro"]["mensagem"]
    _, t = ana.operar("remover_senha", [protegido], executor, senha="segredo-teste-1")
    assert t["estado"] == "concluido", t
    livre = baixar(ana, t["resultado"]["saidas"][0]["versao_id"])
    assert not PdfReader(io.BytesIO(livre)).is_encrypted and textos(livre) == ["Página 1", "Página 2", "Página 3"]
    # as senhas não ficam guardadas depois do trabalho
    with estado.banco.conexao() as c:
        for tid in (t["id"], errada["id"]):
            assert "senha" not in (c.execute("SELECT parametros FROM trabalhos WHERE id = %s", (tid,)).fetchone()["parametros"] or {})


# ---------------------------------------------------------------------------- exportações (não PDF)
def test_exportar_imagens_word_texto_markdown(contas, executor, estado):
    import zipfile
    ana, bruno = contas["ana"], contas["bruno"]
    doc = sinteticos.montar_pdf([P().texto(72, 760, f"Página {i}", 24).texto(72, 640, f"Corpo da folha {i}", 12) for i in (1, 2, 3)],
                                "Exportação")
    d = enviar(ana, "Exportar.pdf", doc)
    vid = d["versao_atual"]["id"]
    casos = {
        "pdf_para_imagens": ({"dpi": 72}, "application/zip", ".zip"),
        "pdf_para_word": ({}, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
        "pdf_para_texto": ({}, "text/plain; charset=utf-8", ".txt"),
        "pdf_para_markdown": ({}, "text/markdown; charset=utf-8", ".md"),
    }
    for op, (params, tipo, ext) in casos.items():
        _, t = ana.operar(op, [vid], executor, **params)
        assert t["estado"] == "concluido", (op, t)
        info = t["resultado"]["arquivo"]
        assert info["tipo"] == tipo and info["nome"] == f"Exportar{catalogo.OPERACOES[op].sufixo}{ext}", info
        assert not any(k.startswith("_") for k in t["resultado"])  # referência interna ao blob não sai na API
        r = ana.get(f"/api/v1/trabalhos/{t['id']}/arquivo")
        assert r.status_code == 200 and r.headers["content-type"] == tipo, (op, r.status_code, r.headers.get("content-type"))
        assert r.headers["content-disposition"].startswith("attachment;")
        assert "sandbox" in r.headers["content-security-policy"] and r.headers["x-content-type-options"] == "nosniff"
        assert len(r.content) == info["tamanho_bytes"]
        if op == "pdf_para_imagens":
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                nomes = z.namelist()
                assert len(nomes) == 3 and all(z.read(n).startswith(b"\x89PNG") for n in nomes), nomes
        elif op == "pdf_para_word":
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                import re
                corpo = re.sub(r"<[^>]+>", "", z.read("word/document.xml").decode("utf-8"))
                # o conversor do núcleo transforma o título repetido no topo em cabeçalho; o corpo fica no documento
                assert all(f"Corpo da folha {i}" in corpo for i in (1, 2, 3)), corpo[:300]
        else:
            texto = r.content.decode("utf-8")
            assert all(f"Corpo da folha {i}" in texto for i in (1, 2, 3)), texto
        # Bruno (outra equipe) não alcança o arquivo, nem pelo ID do trabalho.
        assert bruno.get(f"/api/v1/trabalhos/{t['id']}/arquivo").status_code == 404
    # O documento não ganhou versão nova: exportar não altera o PDF.
    assert len(ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1
    with estado.banco.conexao() as c:
        acoes = {r["acao"] for r in c.execute("SELECT acao FROM auditoria WHERE acao LIKE 'operacao.pdf_para_%' OR acao = 'trabalho.arquivo'")}
    assert {"operacao.pdf_para_imagens", "operacao.pdf_para_word", "trabalho.arquivo"} <= acoes


def test_exportar_paginas_escolhidas_e_texto_sem_conteudo(contas, executor):
    ana = contas["ana"]
    d = enviar(ana, "Intervalo.pdf", PAGINAS_5)
    _, t = ana.operar("pdf_para_imagens", [d["versao_atual"]["id"]], executor, paginas="2-3", formato_imagem="jpg", dpi=60)
    assert t["estado"] == "concluido", t
    import zipfile
    with zipfile.ZipFile(io.BytesIO(ana.get(f"/api/v1/trabalhos/{t['id']}/arquivo").content)) as z:
        assert len(z.namelist()) == 2 and all(z.read(n).startswith(b"\xff\xd8\xff") for n in z.namelist())
    # PDF sem texto: erro legível, sem arquivo.
    branco = sinteticos.montar_pdf([P()], "Sem texto")
    d2 = enviar(ana, "Branco.pdf", branco)
    _, t2 = ana.operar("pdf_para_texto", [d2["versao_atual"]["id"]], executor)
    if t2["estado"] == "falhou":
        assert t2["erro"]["codigo"] in ("sem_conteudo", "resposta_invalida") and "Exception" not in t2["erro"]["mensagem"]
    else:  # o núcleo pode devolver um texto só com quebras de linha
        assert ana.get(f"/api/v1/trabalhos/{t2['id']}/arquivo").content.strip() == b""


def test_imagens_viram_pdf_novo(contas):
    import struct
    import zlib

    def png(w, h, ihdr=None):
        bruto = b"".join(b"\x00" + bytes([200, 30, 30]) * w for _ in range(h))

        def bloco(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        ww, hh = ihdr or (w, h)
        return (b"\x89PNG\r\n\x1a\n" + bloco(b"IHDR", struct.pack(">IIBBBBB", ww, hh, 8, 2, 0, 0, 0))
                + bloco(b"IDAT", zlib.compress(bruto)) + bloco(b"IEND", b""))
    ana, bruno = contas["ana"], contas["bruno"]
    h = {"X-CSRF-Token": ana.c.cookies["autospdf_csrf"]}
    r = ana.c.post("/api/v1/arquivos/de-imagens", headers=h, data={"nome": "Digitalização", "pasta": "/Digitalizados"},
                   files=[("arquivos", ("foto 1.png", png(400, 300), "image/png")), ("arquivos", ("foto 2.png", png(300, 400), "image/png"))])
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["nome"] == "Digitalização.pdf" and d["pasta"] == "/Digitalizados" and d["versao_atual"]["paginas"] == 2
    pdf = ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content
    assert len(PdfReader(io.BytesIO(pdf)).pages) == 2
    assert bruno.get(f"/api/v1/arquivos/{d['id']}").status_code == 404
    for nome, dados in (("gif", b"GIF89a" + b"\0" * 64), ("bomba", png(4, 4, ihdr=(20_000, 20_000)))):
        r = ana.c.post("/api/v1/arquivos/de-imagens", headers=h, files=[("arquivos", (f"{nome}.png", dados, "image/png"))])
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "formato_invalido", (nome, r.text)
