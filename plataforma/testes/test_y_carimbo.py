"""Carimbo de tempo RFC 3161 (SIG-05) com autoridade SIMULADA (testes/tsa_simulada.py), pelo núcleo de verdade.

O núcleo só aceita autoridades da lista do administrador (security.timestamp.customTsaUrls); o núcleo local de testes
(scripts/nucleo-local.sh) libera http://127.0.0.1:18318/tsr, onde a autoridade simulada atende. A conferência do
resultado é independente do núcleo (autospdf/carimbo.py)."""

from __future__ import annotations

import io

import pytest
from pypdf import PdfReader

from autospdf import carimbo, catalogo, sinteticos
from test_e_assinatura import gerar_p12, importar
from tsa_simulada import TsaSimulada

PORTA_TSA = 18318


@pytest.fixture()
def tsa(estado):
    t = TsaSimulada(porta=PORTA_TSA).iniciar()
    estado.config.tsa_url = t.url
    try:
        yield t
    finally:
        estado.config.tsa_url = ""
        t.parar()


def _doc(u, nome, dados):
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def test_catalogo_e_desligado_sem_autoridade(contas):
    op = catalogo.OPERACOES["carimbo_tempo"]
    assert op.saida == "pdf" and not op.altera_conteudo and "ICP-Brasil" in op.observacao
    ana = contas["ana"]
    assert next(o for o in ana.get("/api/v1/operacoes").json()["operacoes"] if o["id"] == "carimbo_tempo")["disponivel"] is False
    d = _doc(ana, "Sem autoridade.pdf", sinteticos.peticao())
    r, _ = ana.operar("carimbo_tempo", [d["versao_atual"]["id"]], None)
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "funcao_desativada", r.text


def test_carimbo_de_tempo_conferido(contas, executor, tsa):
    ana = contas["ana"]
    assert next(o for o in ana.get("/api/v1/operacoes").json()["operacoes"] if o["id"] == "carimbo_tempo")["disponivel"] is True
    original = sinteticos.peticao()
    d = _doc(ana, "Petição para carimbar.pdf", original)
    _, t = ana.operar("carimbo_tempo", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t.get("erro")
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["original_intacto"] and c["autoridade"] == "Autoridade de Tempo SIMULADA (teste)", c
    assert tsa.pedidos == 1
    novo = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    assert novo.startswith(original)  # incremental: o original continua inteiro dentro do resultado
    (k,) = carimbo.carimbos(novo)
    assert k["estado"] == "integro" and k["hash_confere"] and k["assinatura_confere"] and k["cobre_ate_o_fim"], k
    assert k["certificado_sha256"] == tsa.cert.fingerprint(carimbo.hashes.SHA256()).hex()
    assert [p.extract_text().split("\n")[0] for p in PdfReader(io.BytesIO(novo)).pages] == ["Petição 1", "Petição 2"]

    # Qualquer alteração depois do carimbo é percebida: um byte trocado dentro da parte coberta.
    i = 100  # dentro do primeiro intervalo coberto pelo /ByteRange
    adulterado = novo[:i] + bytes([novo[i] ^ 0x01]) + novo[i + 1:]
    assert carimbo.carimbos(adulterado)[0]["hash_confere"] is False


def test_carimbo_preserva_assinatura_anterior(contas, executor, tsa):
    ana = contas["ana"]
    cert = importar(ana, gerar_p12("Ana Carimbo", "senha-cert-7"), "senha-cert-7").json()
    try:
        _carimbo_sobre_assinatura(ana, executor, cert)
    finally:
        assert ana.delete(f"/api/v1/certificados/{cert['id']}").status_code in (200, 204)


def _carimbo_sobre_assinatura(ana, executor, cert):
    d = _doc(ana, "Contrato assinado.pdf", sinteticos.peticao())
    _, t = ana.operar("assinar_certificado", [d["versao_atual"]["id"]], executor, certificado=cert["id"],
                      senha_certificado="senha-cert-7", pagina=0, posicao="inferior_direito")
    assinada = t["resultado"]["saidas"][0]["versao_id"]
    dados_assinados = ana.get(f"/api/v1/versoes/{assinada}/conteudo").content
    # o carimbo não altera o conteúdo assinado: não pede a confirmação de alteração de PDF assinado
    _, t = ana.operar("carimbo_tempo", [assinada], executor)
    assert t["estado"] == "concluido", t.get("erro")
    novo = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    assert novo.startswith(dados_assinados)
    _, v = ana.operar("validar_assinaturas", [t["resultado"]["saidas"][0]["versao_id"]], executor)
    assert v["estado"] == "concluido", v.get("erro")
    # o validador do núcleo concorda: a assinatura anterior continua válida e o carimbo aparece como carimbo de documento
    res = v["resultado"]
    assert res["total"] == 2, res
    anterior, k = res["assinaturas"]
    assert anterior["signatario"] == "Ana Carimbo" and anterior["valida"] is True and anterior["cobre_documento_inteiro"] is True
    assert k["tipo"] == "Carimbo de tempo do documento (RFC 3161)" and anterior["tipo"] == "Assinatura digital"
    assert k["referencia_de_tempo"] == "carimbo de tempo do próprio documento" and k["valida"] is True and k["cobre_documento_inteiro"] is True
    assert k["confiavel"] is False  # autoridade simulada: ninguém confia nela, e o relatório diz isso


def test_autoridade_fora_do_ar_nao_altera_nada(contas, executor, tsa):
    ana = contas["ana"]
    tsa.recusar = True
    d = _doc(ana, "Autoridade fora.pdf", sinteticos.peticao())
    _, t = ana.operar("carimbo_tempo", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "carimbo_falhou", t
    assert len(ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1
