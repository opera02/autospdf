"""Testes de comportamento do núcleo Stirling (MIT, compilado da fonte) que sustentam docs/analise.md.

Cada caso chama o núcleo em execução com PDFs sintéticos e confere o resultado com leitores independentes
(pypdf e pdftotext). Saída: relatorios/investigacao/nucleo-comportamentos.json
Uso: .venv/Scripts/python scripts/investigar_nucleo.py [--nucleo http://127.0.0.1:8180]
"""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from pypdf import PdfReader

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "plataforma"))
from autospdf import sinteticos  # noqa: E402

CPF = "000.111.222-33"
_CAMINHO = re.compile(r"([A-Za-z]:\\|/)(?:[^\s\"'\\/]+[\\/])+[^\s\"']*")


def mascarar(texto: str | None) -> str | None:
    """Os erros do núcleo trazem caminhos absolutos do servidor; o relatório guarda só o fato."""
    return _CAMINHO.sub("<caminho-do-servidor>", texto) if texto else texto


def texto_pypdf(dados: bytes) -> str:
    return " ".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(dados)).pages)


def texto_pdftotext(dados: bytes) -> str | None:
    exe = shutil.which("pdftotext")
    if not exe:
        return None
    with tempfile.TemporaryDirectory() as d:
        arq = Path(d) / "x.pdf"
        arq.write_bytes(dados)
        return subprocess.run([exe, "-enc", "UTF-8", str(arq), "-"], capture_output=True).stdout.decode("utf-8", "replace")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nucleo", default="http://127.0.0.1:8180")
    a = ap.parse_args()
    n = a.nucleo.rstrip("/")
    st = httpx.get(n + "/api/v1/info/status", timeout=10).json()
    casos = []

    # 1. Tarja manual por área cobrindo a página inteira, sem rasterizar.
    pdf = sinteticos.anexo_tarja_falsa()
    campos = {"redactions[0].x": "0", "redactions[0].y": "0", "redactions[0].width": "612", "redactions[0].height": "842",
              "redactions[0].page": "1", "convertPDFToImage": "false", "pageNumbers": ""}
    r = httpx.post(n + "/api/v1/security/redact", files={"fileInput": ("e.pdf", pdf, "application/pdf")}, data=campos, timeout=120)
    t1, t2 = (texto_pypdf(r.content), texto_pdftotext(r.content)) if r.status_code == 200 else ("", None)
    casos.append({"caso": "tarja manual (/api/v1/security/redact), área = página inteira, convertPDFToImage=false",
                  "status": r.status_code, "cpf_extraivel_pypdf": CPF in t1, "cpf_extraivel_pdftotext": (CPF in t2) if t2 is not None else None,
                  "conclusao": ("texto continua extraível sob a tarja (só cobertura)" if (CPF in t1 or (t2 and CPF in t2))
                                else "texto removido") if r.status_code == 200 else "erro"})

    # 1b. O retângulo foi desenhado? Auditoria independente do PdfCraft sobre a saída da tarja manual.
    cli = RAIZ / "build" / "pdfcraft-target" / "release" / ("pdfcraft-cli.exe" if sys.platform == "win32" else "pdfcraft-cli")
    if r.status_code == 200 and cli.exists():
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "s.pdf").write_bytes(r.content)
            au = subprocess.run([str(cli), "audit", str(Path(d) / "s.pdf")], capture_output=True)
        try:
            achados = json.loads(au.stdout).get("findings", [])
        except ValueError:
            achados = []
        casos.append({"caso": "PdfCraft audit na saída da tarja manual", "codigo_saida": au.returncode,
                      "achados_covered_text": sum(1 for f in achados if f.get("kind") == "covered-text"),
                      "conclusao": "retângulo opaco sobre texto extraível detectado" if any(f.get("kind") == "covered-text" for f in achados) else "sem achados"})

    # 2. Mesma tarja manual com convertPDFToImage=true.
    campos["convertPDFToImage"] = "true"
    r = httpx.post(n + "/api/v1/security/redact", files={"fileInput": ("e.pdf", pdf, "application/pdf")}, data=campos, timeout=180)
    t1 = texto_pypdf(r.content) if r.status_code == 200 else ""
    casos.append({"caso": "tarja manual com convertPDFToImage=true", "status": r.status_code, "cpf_extraivel_pypdf": CPF in t1,
                  "conclusao": "rasterizado; texto não extraível" if r.status_code == 200 and CPF not in t1 else "ver status"})

    # 3. Tarja automática por texto (caminho JPDFium).
    r = httpx.post(n + "/api/v1/security/auto-redact", files={"fileInput": ("e.pdf", pdf, "application/pdf")},
                   data={"listOfText": CPF, "useRegex": "false", "wholeWordSearch": "false", "convertPDFToImage": "false",
                         "redactColor": "#000000", "customPadding": "0"}, timeout=120)
    t1 = texto_pypdf(r.content) if r.status_code == 200 else ""
    casos.append({"caso": "tarja automática (/api/v1/security/auto-redact) do CPF", "status": r.status_code,
                  "cpf_extraivel_pypdf": CPF in t1, "rotulo_CPF_restante": "CPF" in t1,
                  "conclusao": "termo removido do texto" if r.status_code == 200 and CPF not in t1 else "ver status"})

    # 4. União assíncrona (?async=true) com MultiplePDFFiles, repetida para medir a frequência.
    contagem: dict[str, int] = {}
    for _ in range(10):
        arquivos = [("fileInput", ("a.pdf", sinteticos.peticao(), "application/pdf")), ("fileInput", ("b.pdf", sinteticos.anexo(), "application/pdf"))]
        r = httpx.post(n + "/api/v1/general/merge-pdfs?async=true", files=arquivos,
                       data={"sortType": "orderProvided", "removeCertSign": "false"}, timeout=60)
        jid = r.json().get("jobId")
        chave = "sem jobId"
        for _ in range(60):
            corpo = httpx.get(f"{n}/api/v1/general/job/{jid}", timeout=10).json()
            if corpo.get("complete") or corpo.get("error"):
                if corpo.get("error"):
                    erro = str(corpo["error"])
                    chave = "erro: " + ("Path nulo (NullPointerException)" if "path\" is null" in erro
                                        else "arquivo temporário já removido (NoSuchFileException, expõe caminho do servidor)"
                                        if "NoSuchFileException" in erro else erro[:80])
                else:
                    res = httpx.get(f"{n}/api/v1/general/job/{jid}/result", timeout=30)
                    chave = (f"concluído ({len(PdfReader(io.BytesIO(res.content)).pages)} páginas)"
                             if res.content.startswith(b"%PDF") else f"concluído, resultado HTTP {res.status_code}")
                break
            time.sleep(0.3)
        contagem[chave] = contagem.get(chave, 0) + 1
    casos.append({"caso": "união assíncrona (merge-pdfs?async=true), 10 tentativas", "resultados": contagem})

    # 4b. União assíncrona com arquivos grandes (o trabalho dura mais que a requisição).
    grande = sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 760, f"Página {i}", 20).texto(72, 720, "Texto sintético. " * 20, 9)
                                    for i in range(1, 301)], titulo="Documento grande sintético")
    r = httpx.post(n + "/api/v1/general/merge-pdfs?async=true", files=[("fileInput", (f"g{i}.pdf", grande, "application/pdf")) for i in range(4)],
                   data={"sortType": "orderProvided", "removeCertSign": "false", "generateToc": "false"}, timeout=120)
    job = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    estado, detalhe = None, None
    if job.get("jobId"):
        for _ in range(240):
            s2 = httpx.get(f"{n}/api/v1/general/job/{job['jobId']}", timeout=10).json()
            if s2.get("complete") or s2.get("error"):
                estado = "erro" if s2.get("error") else "concluido"
                detalhe = mascarar(str(s2.get("error"))[:200]) if s2.get("error") else None
                break
            time.sleep(0.5)
        if estado == "concluido":
            res = httpx.get(f"{n}/api/v1/general/job/{job['jobId']}/result", timeout=60)
            detalhe = f"{len(PdfReader(io.BytesIO(res.content)).pages)} páginas" if res.content.startswith(b"%PDF") else f"HTTP {res.status_code}"
    casos.append({"caso": f"união assíncrona com 4 arquivos grandes ({len(grande)//1024} KiB cada)", "status": r.status_code,
                  "estado_job": estado, "detalhe": detalhe, "paginas_esperadas": 4 * len(PdfReader(io.BytesIO(grande)).pages)})

    # 5. removeCertSign: assina um PDF de verdade no núcleo (certificado de teste autoassinado) e une
    #    sem o campo (padrão da API) e com removeCertSign=false (o que a interface envia).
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
    senha_teste = "teste-sintetico"
    p12 = pkcs12.serialize_key_and_certificates(b"teste", chave, cert, None, serialization.BestAvailableEncryption(senha_teste.encode()))
    r = httpx.post(n + "/api/v1/security/cert-sign", files={"fileInput": ("p.pdf", sinteticos.peticao(), "application/pdf"),
                                                            "p12File": ("t.p12", p12, "application/x-pkcs12")},
                   data={"certType": "PKCS12", "password": senha_teste, "showSignature": "false", "reason": "teste",
                         "location": "local", "name": "teste"}, timeout=120)
    assinado = r.content if r.status_code == 200 else b""
    campos_assin = len([f for f in (PdfReader(io.BytesIO(assinado)).get_fields() or {}).values() if f.get("/FT") == "/Sig"]) if assinado else None
    casos.append({"caso": "assinatura de teste no núcleo (/api/v1/security/cert-sign, PKCS12 autoassinado)", "status": r.status_code,
                  "campos_de_assinatura": campos_assin, "byterange": b"/ByteRange" in assinado})
    for rotulo, extra in (("sem o campo (padrão da API)", {}), ("removeCertSign=false (padrão da interface)", {"removeCertSign": "false"}),
                          ("removeCertSign=true", {"removeCertSign": "true"})):
        if not assinado:
            break
        r = httpx.post(n + "/api/v1/general/merge-pdfs", files=[("fileInput", ("s.pdf", assinado, "application/pdf")),
                                                                ("fileInput", ("b.pdf", sinteticos.anexo(), "application/pdf"))],
                       data={"sortType": "orderProvided", **extra}, timeout=60)
        campos = (PdfReader(io.BytesIO(r.content)).get_fields() or {}) if r.status_code == 200 else {}
        casos.append({"caso": f"união de PDF assinado, {rotulo}", "status": r.status_code,
                      "campos_de_assinatura_na_saida": len([f for f in campos.values() if f.get("/FT") == "/Sig"]),
                      "byterange_na_saida": b"/ByteRange" in r.content})

    # 6. Erro para arquivo inválido: idioma e conteúdo técnico.
    r = httpx.post(n + "/api/v1/general/merge-pdfs", files=[("fileInput", ("x.pdf", b"isto nao e pdf", "application/pdf")),
                                                            ("fileInput", ("y.pdf", sinteticos.anexo(), "application/pdf"))],
                   data={"sortType": "orderProvided", "removeCertSign": "false"}, timeout=60)
    casos.append({"caso": "erro de arquivo inválido devolvido pelo núcleo", "status": r.status_code,
                  "content_type": r.headers.get("content-type"), "corpo": mascarar(r.text[:400])})

    destino = RAIZ / "relatorios" / "investigacao"
    destino.mkdir(parents=True, exist_ok=True)
    (destino / "nucleo-comportamentos.json").write_text(json.dumps({
        "quando": datetime.now(timezone.utc).isoformat(timespec="seconds"), "nucleo": st,
        "comando": ".venv/Scripts/python scripts/investigar_nucleo.py", "casos": casos}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(casos, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
