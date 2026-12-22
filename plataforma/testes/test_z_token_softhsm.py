"""SIG-06 com uma biblioteca PKCS#11 de verdade: SoftHSM2 num contêiner, atrás do assinador da imagem da plataforma
(python-pkcs11, Linux). Pulado sem `python scripts/token_teste.py subir`.

Cobre o que o token simulado não cobre: carregar a biblioteca, achar o token entre os espaços do SoftHSM, login,
certificados e chaves pelo CKA_ID e a operação CKM_RSA_PKCS do próprio módulo. O PIN de teste fica num arquivo fora do
git; nenhum PIN ou chave real é usado aqui."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed

from autospdf import assinador, sinteticos
from conftest import RAIZ

AMB_ARQ = RAIZ / "build" / "dev" / "token-teste" / "ambiente.json"
AMB = json.loads(AMB_ARQ.read_text(encoding="utf-8")) if AMB_ARQ.is_file() else None
pytestmark = pytest.mark.skipif(AMB is None, reason="token de teste fora do ar (scripts/token_teste.py subir)")


def _segredo() -> str:
    return Path(AMB["segredo_arquivo"]).read_text(encoding="utf-8").strip()


def _der(chave: str) -> bytes:
    return Path(AMB[chave]).read_bytes()


def _h() -> dict:
    return {assinador.CABECALHO: _segredo()}


def test_estado_le_certificados_e_chaves_pelo_cka_id():
    e = httpx.get(AMB["url"] + "/estado", headers=_h(), timeout=30).json()
    assert e["estado"] == "pronto", e
    por_sha = {c["sha256"]: c for c in e["certificados"]}
    titular, ac = hashlib.sha256(_der("titular_der")).hexdigest(), hashlib.sha256(_der("ac_der")).hexdigest()
    assert set(por_sha) == {titular, ac}
    assert por_sha[titular]["com_chave"] is True and por_sha[ac]["com_chave"] is False
    assert httpx.get(AMB["url"] + "/estado", timeout=10).status_code == 401
    assert httpx.get(AMB["url"] + "/saude", timeout=10).json() == {"ok": True}


def test_assinatura_rsa_pkcs1_do_modulo_confere_com_o_certificado():
    cert = x509.load_der_x509_certificate(_der("titular_der"))
    for alg, h in (("sha256", hashes.SHA256()), ("sha512", hashes.SHA512())):
        resumo = hashlib.new(alg, b"atributos assinados de teste").digest()
        r = httpx.post(AMB["url"] + "/assinar", headers=_h(), timeout=30,
                       json={"certificado_sha256": hashlib.sha256(_der("titular_der")).hexdigest(),
                             "digest_info": (assinador.PREFIXOS_DIGEST_INFO[alg] + resumo).hex(), "quem": "teste"})
        assert r.status_code == 200, r.text
        cert.public_key().verify(bytes.fromhex(r.json()["assinatura"]), resumo, padding.PKCS1v15(), Prehashed(h))
    # o certificado de autoridade não tem chave no token
    r = httpx.post(AMB["url"] + "/assinar", headers=_h(), timeout=30,
                   json={"certificado_sha256": hashlib.sha256(_der("ac_der")).hexdigest(),
                         "digest_info": (assinador.PREFIXOS_DIGEST_INFO["sha256"] + bytes(32)).hex()})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "certificado_sem_chave"


def test_pdf_assinado_pela_plataforma_com_o_softhsm(app, admin, contas, executor, estado):
    """De ponta a ponta: cadastro, autorização, trabalho na fila, assinatura PAdES e conferência pelo núcleo."""
    estado.config.url_assinador = AMB["url"]
    estado.config.extras["token_assinador"] = _segredo()
    try:
        sha = hashlib.sha256(_der("titular_der")).hexdigest()
        v = admin.get("/api/v1/admin/token").json()
        assert v["assinador"]["estado"] == "pronto"
        assert {c["sha256"] for c in v["assinador"]["certificados"]} >= {sha}
        ana, carla = contas["ana"], contas["carla"]
        r = admin.post("/api/v1/admin/token/certificados", json={"sha256": sha, "titular_id": ana.id, "apelido": "SoftHSM"})
        assert r.status_code in (201, 409), r.text
        cid = next(c["id"] for c in admin.get("/api/v1/admin/token").json()["cadastrados"] if c["sha256"] == sha)
        cad = next(c for c in admin.get("/api/v1/admin/token").json()["cadastrados"] if c["sha256"] == sha)
        assert cad["titular"] == "Titular Token Teste" and cad["no_token"] is True
        if not cad["confirmado"]:
            assert ana.post(f"/api/v1/token/certificados/{cid}/confirmar", json={"sha256": sha}).status_code == 200
        assert ana.post(f"/api/v1/token/certificados/{cid}/autorizacoes", json={"usuario_id": carla.id}).status_code in (201, 409)
        d = carla.enviar("Contrato SoftHSM.pdf", sinteticos.peticao()).json()
        r, t = carla.operar("assinar_token", [d["versao_atual"]["id"]], executor, certificado_token=cid, motivo="Teste SoftHSM")
        assert r.status_code == 202, r.text
        assert t["estado"] == "concluido", t.get("erro")
        c = t["resultado"]["conferencia"]
        assert c["estado"] == "conferida" and c["titular"] == "Titular Token Teste" and c["em_nome_de"] == "Titular Token Teste"
        assert "AC Teste AutosPDF" in c["assinatura"]["emissor"] and c["assinatura"]["cobre_documento_inteiro"] is True, c
    finally:
        estado.config.url_assinador = ""
        estado.config.extras.pop("token_assinador", None)
