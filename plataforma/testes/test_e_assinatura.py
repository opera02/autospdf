"""Etapa 2: certificados do usuário (PKCS#12) e assinatura digital pelo núcleo (cert-sign), conferida pelo validador.

Os certificados são autoassinados e gerados aqui, só para teste. Nada disso afirma validade jurídica ou ICP-Brasil.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from pypdf import PdfReader

from autospdf import sinteticos

P = sinteticos.Pagina
DOC = sinteticos.montar_pdf([P().texto(72, 760, f"Folha {i}", 24).texto(72, 640, f"Conteúdo {i}", 12) for i in (1, 2)], "Para assinar")


def gerar_p12(cn: str, senha: str, *, inicio_dias: int = -1, fim_dias: int = 365) -> bytes:
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn), x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Teste AutosPDF")])
    agora = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(agora + timedelta(days=inicio_dias))
            .not_valid_after(agora + timedelta(days=fim_dias))
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .sign(chave, hashes.SHA256()))
    return pkcs12.serialize_key_and_certificates(cn.encode(), chave, cert, None,
                                                 serialization.BestAvailableEncryption(senha.encode()))


def importar(u, p12: bytes, senha: str, apelido: str = "Meu certificado"):
    return u.post("/api/v1/certificados", files={"arquivo": ("cert.p12", p12, "application/x-pkcs12")},
                  data={"senha": senha, "apelido": apelido})


def enviar(u, nome: str, dados: bytes) -> dict:
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def test_certificado_importar_listar_remover(app, contas, estado):
    ana, bruno = contas["ana"], contas["bruno"]
    p12 = gerar_p12("Ana Teste", "senha-cert-1")
    r = importar(ana, p12, "errada")
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "senha_certificado_incorreta"
    assert importar(ana, b"isto nao e um p12", "x").json()["erro"]["codigo"] == "certificado_invalido"
    r = importar(ana, p12, "senha-cert-1", "Certificado da Ana")
    assert r.status_code == 201, r.text
    cert = r.json()
    assert cert["titular"] == "Ana Teste" and cert["autoassinado"] is True and cert["expirado"] is False
    assert cert["algoritmo"] == "RSA 2048" and len(cert["sha256"]) == 64
    assert not ({"p12", "p12_selado", "senha", "material"} & set(cert))
    assert importar(ana, p12, "senha-cert-1").status_code == 409  # duplicado
    lista = ana.get("/api/v1/certificados").json()
    assert [c["id"] for c in lista["certificados"]] == [cert["id"]] and "ICP-Brasil" in lista["aviso"]
    assert bruno.get("/api/v1/certificados").json()["certificados"] == []
    assert bruno.delete(f"/api/v1/certificados/{cert['id']}").status_code == 404
    # chave de API não cadastra nem remove certificado (só a interface, com login do próprio usuário)
    chave = ana.post("/api/v1/chaves-api", json={"nome": "cert", "escopos": ["arquivos:ler", "operacoes:executar"]}).json()["chave"]
    c = TestClient(app)
    h = {"Authorization": "Bearer " + chave}
    r = c.post("/api/v1/certificados", headers=h, files={"arquivo": ("c.p12", p12, "application/x-pkcs12")}, data={"senha": "senha-cert-1"})
    assert r.status_code == 403
    assert c.delete(f"/api/v1/certificados/{cert['id']}", headers=h).status_code == 403
    # material selado: nem a senha nem o PKCS#12 aparecem em claro no banco
    with estado.banco.conexao() as cx:
        linha = cx.execute("SELECT * FROM certificados WHERE id = %s", (cert["id"],)).fetchone()
    assert linha["p12_selado"].startswith("selado:") and "senha-cert-1" not in json.dumps(linha, default=str)
    assert ana.delete(f"/api/v1/certificados/{cert['id']}").json() == {"removido": True}
    assert ana.get("/api/v1/certificados").json()["certificados"] == []
    with estado.banco.conexao() as cx:
        linha = cx.execute("SELECT p12_selado, removido_em FROM certificados WHERE id = %s", (cert["id"],)).fetchone()
        acoes = [r["acao"] for r in cx.execute("SELECT acao FROM auditoria WHERE objeto_id = %s ORDER BY id", (cert["id"],))]
    assert linha["p12_selado"] is None and linha["removido_em"] is not None
    assert acoes[0] == "certificado.importar" and acoes[-1] == "certificado.remover"


def test_assinar_conferir_e_isolamento(app, contas, executor, estado):
    ana, bruno = contas["ana"], contas["bruno"]
    cert = importar(ana, gerar_p12("Ana Signatária", "senha-cert-2"), "senha-cert-2").json()
    d = enviar(ana, "Contrato.pdf", DOC)
    vid = d["versao_atual"]["id"]
    _, t = ana.operar("assinar_certificado", [vid], executor, certificado=cert["id"], senha_certificado="senha-cert-2",
                      motivo="Concordo com os termos", local="São Paulo", pagina=0, posicao="inferior_direito")
    assert t["estado"] == "concluido", t
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["assinaturas_antes"] == 0 and conf["assinaturas_depois"] == 1
    assert conf["titular"] == "Ana Signatária" and "ICP-Brasil" in conf["aviso"]
    assert conf["assinatura"]["motivo"] == "Concordo com os termos" and conf["assinatura"]["local"] == "São Paulo"
    assert "senha_certificado" not in t["parametros"]
    saida = t["resultado"]["saidas"][0]
    assert saida["documento_id"] == d["id"] and saida["numero"] == 2
    assinado = ana.get(f"/api/v1/versoes/{saida['versao_id']}/conteudo").content
    leitor = PdfReader(io.BytesIO(assinado))
    assert [p.extract_text().split("\n")[0] for p in leitor.pages][:2] == ["Folha 1", "Folha 2"]
    campos = [f for f in leitor.get_fields().values() if f.get("/FT") == "/Sig"]
    assert len(campos) == 1
    assert ana.get(f"/api/v1/versoes/{vid}/conteudo").content == DOC  # original preservado
    # o validador independente da plataforma vê a assinatura
    _, v = ana.operar("validar_assinaturas", [saida["versao_id"]], executor)
    assert v["resultado"]["total"] == 1 and v["resultado"]["assinaturas"][0]["signatario"] == "Ana Signatária"
    assert ana.get("/api/v1/certificados").json()["certificados"][0]["usado_em"] is not None

    # Bruno não usa o certificado da Ana, nem sabendo a senha
    db = enviar(bruno, "Do Bruno.pdf", DOC)
    r = bruno.post("/api/v1/operacoes/assinar_certificado", json={"entradas": [db["versao_atual"]["id"]], "parametros": {
        "certificado": cert["id"], "senha_certificado": "senha-cert-2"}})
    assert r.status_code == 404

    # assistente de IA (MCP) não assina, mesmo com chave e escopo; a API (integração do próprio usuário) pode
    chave = ana.post("/api/v1/chaves-api", json={"nome": "assina", "escopos": ["arquivos:ler", "operacoes:executar"]}).json()["chave"]
    c = TestClient(app)
    h = {"Authorization": "Bearer " + chave}
    corpo = c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "executar_operacao", "arguments": {"operacao": "assinar_certificado", "entradas": [vid],
                                                   "parametros": {"certificado": cert["id"], "senha_certificado": "senha-cert-2"}}}}).json()
    assert "error" in corpo or corpo["result"].get("isError") is True, corpo
    r = c.post("/api/v1/operacoes/assinar_certificado", headers=h, json={"entradas": [vid], "parametros": {
        "certificado": cert["id"], "senha_certificado": "senha-cert-2", "visivel": False}})
    assert r.status_code == 202, r.text
    executor.executar_pendentes()
    assert ana.get(f"/api/v1/trabalhos/{r.json()['id']}").json()["estado"] == "concluido"
    with estado.banco.conexao() as cx:
        canais = {x["canal"] for x in cx.execute("SELECT canal FROM trabalhos WHERE operacao = 'assinar_certificado'")}
    assert canais == {"web", "api"}


def test_senha_errada_bloqueia_e_expirado_recusa(contas, executor, estado):
    ana = contas["ana"]
    cert = importar(ana, gerar_p12("Ana Bloqueio", "senha-cert-3"), "senha-cert-3").json()
    vid = enviar(ana, "Bloqueio.pdf", DOC)["versao_atual"]["id"]
    pedido = {"entradas": [vid], "parametros": {"certificado": cert["id"], "senha_certificado": "errada"}}
    codigos = [ana.post("/api/v1/operacoes/assinar_certificado", json=pedido).json()["erro"]["codigo"] for _ in range(5)]
    assert codigos == ["senha_certificado_incorreta"] * 5
    pedido["parametros"]["senha_certificado"] = "senha-cert-3"  # mesmo a senha certa fica bloqueada por um tempo
    r = ana.post("/api/v1/operacoes/assinar_certificado", json=pedido)
    assert r.status_code == 429 and r.json()["erro"]["codigo"] == "certificado_bloqueado"
    assert ana.get("/api/v1/certificados").json()["certificados"][0]["bloqueado_ate"] is not None
    with estado.banco.conexao() as cx:
        negados = cx.execute("SELECT count(*) AS n FROM auditoria WHERE acao = 'certificado.usar' AND resultado = 'negado' "
                             "AND objeto_id = %s", (cert["id"],)).fetchone()["n"]
        assert cx.execute("SELECT count(*) AS n FROM trabalhos WHERE operacao = 'assinar_certificado' AND entradas = %s",
                          ([vid],)).fetchone()["n"] == 0
    assert negados == 6

    vencido = importar(ana, gerar_p12("Ana Vencida", "senha-cert-4", inicio_dias=-400, fim_dias=-1), "senha-cert-4").json()
    assert vencido["expirado"] is True
    r = ana.post("/api/v1/operacoes/assinar_certificado", json={"entradas": [vid], "parametros": {
        "certificado": vencido["id"], "senha_certificado": "senha-cert-4"}})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "certificado_expirado"


def test_segunda_assinatura_preserva_a_primeira(contas, executor):
    ana, admin = contas["ana"], None
    c1 = importar(ana, gerar_p12("Ana Primeira", "s1-cert"), "s1-cert").json()
    c2 = importar(ana, gerar_p12("Ana Segunda", "s2-cert"), "s2-cert").json()
    d = enviar(ana, "Duas assinaturas.pdf", DOC)
    _, t1 = ana.operar("assinar_certificado", [d["versao_atual"]["id"]], executor, certificado=c1["id"], senha_certificado="s1-cert")
    assert t1["estado"] == "concluido", t1
    v2 = t1["resultado"]["saidas"][0]["versao_id"]
    r = ana.post("/api/v1/operacoes/assinar_certificado", json={"entradas": [v2], "parametros": {
        "certificado": c2["id"], "senha_certificado": "s2-cert"}})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao"
    assert "assinaturas anteriores continuam íntegras" in r.json()["erro"]["mensagem"]
    _, t2 = ana.operar("assinar_certificado", [v2], executor, certificado=c2["id"], senha_certificado="s2-cert",
                       posicao="inferior_esquerdo", confirmar_alteracao_assinado=True)
    assert t2["estado"] == "concluido", t2
    conf = t2["resultado"]["conferencia"]
    assert conf["assinaturas_antes"] == 1 and conf["assinaturas_depois"] == 2 and conf["titular"] == "Ana Segunda"
    _, v = ana.operar("validar_assinaturas", [t2["resultado"]["saidas"][0]["versao_id"]], executor)
    nomes = [a["signatario"] for a in v["resultado"]["assinaturas"]]
    assert nomes == ["Ana Primeira", "Ana Segunda"]
    assert all(a["valida"] for a in v["resultado"]["assinaturas"])


# ------------------------------------------------------------------ assinatura visual (SIG-01)
def png(largura: int, altura: int, *, ihdr: tuple[int, int] | None = None) -> bytes:
    import struct
    import zlib
    bruto = b"".join(b"\x00" + bytes([20, 20, 120, 255]) * largura for _ in range(altura))

    def bloco(tipo: bytes, dados: bytes) -> bytes:
        return struct.pack(">I", len(dados)) + tipo + dados + struct.pack(">I", zlib.crc32(tipo + dados) & 0xFFFFFFFF)
    w, h = ihdr or (largura, altura)
    return (b"\x89PNG\r\n\x1a\n" + bloco(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + bloco(b"IDAT", zlib.compress(bruto)) + bloco(b"IEND", b""))


def data_url(dados: bytes) -> str:
    import base64
    return "data:image/png;base64," + base64.b64encode(dados).decode()


def _imagens(pagina) -> list[tuple[int, int]]:
    xo = pagina["/Resources"].get("/XObject") or {}
    return [(int(v.get_object()["/Width"]), int(v.get_object()["/Height"])) for v in xo.values()
            if v.get_object().get("/Subtype") == "/Image"]


def test_assinatura_visual_posicionada_e_conferida(app, contas, executor):
    ana = contas["ana"]
    d = enviar(ana, "Procuração.pdf", DOC)
    vid = d["versao_atual"]["id"]
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png(300, 100)), pagina=0,
                      posicao="inferior_direito", altura=60)
    assert t["estado"] == "concluido", t
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["pagina"] == 2 and conf["paginas"] == 2
    largura_pagina = float(PdfReader(io.BytesIO(DOC)).pages[1].mediabox.width)
    assert conf["posicao"] == {"x": largura_pagina - 36 - 180, "y": 36, "largura": 180, "altura": 60}
    assert "não identifica o signatário" in conf["aviso"]
    assert "imagem" not in t["parametros"]  # a rubrica não fica guardada no trabalho
    leitor = PdfReader(io.BytesIO(ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content))
    assert _imagens(leitor.pages[0]) == [] and _imagens(leitor.pages[1]) == [(300, 100)]
    assert [p.extract_text().split("\n")[0] for p in leitor.pages] == ["Folha 1", "Folha 2"]
    assert ana.get(f"/api/v1/versoes/{vid}/conteudo").content == DOC

    # coordenadas personalizadas, a partir do canto inferior esquerdo, e página 1
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png(100, 100)), pagina=1, posicao="personalizada",
                      x=100, y=200, altura=50, destino="novo_documento")
    assert t["estado"] == "concluido", t
    assert t["resultado"]["conferencia"]["posicao"] == {"x": 100, "y": 200, "largura": 50, "altura": 50}
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png(10, 10)), posicao="personalizada")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "posicao_incompleta", t


def test_assinatura_visual_recusa_imagens_suspeitas_e_mcp(app, contas, executor):
    import base64
    ana = contas["ana"]
    vid = enviar(ana, "Recibo.pdf", DOC)["versao_atual"]["id"]
    casos = {
        "GIF": "data:image/png;base64," + base64.b64encode(b"GIF89a" + b"\0" * 40).decode(),
        "dimensões enormes declaradas": data_url(png(4, 4, ihdr=(40_000, 40_000))),
        "maior que 512 KB": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * (600 * 1024)).decode(),
        "base64 quebrado": "data:image/png;base64,@@@",
    }
    for caso, valor in casos.items():
        r = ana.post("/api/v1/operacoes/assinatura_visual", json={"entradas": [vid], "parametros": {"imagem": valor}})
        assert r.status_code == 422, (caso, r.text)
        assert "Imagem da assinatura" in r.json()["erro"]["mensagem"], (caso, r.text)
    chave = ana.post("/api/v1/chaves-api", json={"nome": "ia", "escopos": ["arquivos:ler", "operacoes:executar"]}).json()["chave"]
    corpo = TestClient(app).post("/mcp", headers={"Authorization": "Bearer " + chave}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "executar_operacao", "arguments": {
            "operacao": "assinatura_visual", "entradas": [vid], "parametros": {"imagem": data_url(png(10, 10))}}}}).json()
    assert "error" in corpo or corpo["result"].get("isError") is True, corpo


def test_assinatura_visual_em_pdf_assinado_pede_confirmacao(contas, executor):
    ana = contas["ana"]
    cert = importar(ana, gerar_p12("Ana Visual", "vis-cert"), "vis-cert").json()
    d = enviar(ana, "Assinado.pdf", DOC)
    _, t = ana.operar("assinar_certificado", [d["versao_atual"]["id"]], executor, certificado=cert["id"], senha_certificado="vis-cert")
    v2 = t["resultado"]["saidas"][0]["versao_id"]
    r = ana.post("/api/v1/operacoes/assinatura_visual", json={"entradas": [v2], "parametros": {"imagem": data_url(png(20, 10))}})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "assinatura_requer_confirmacao"
