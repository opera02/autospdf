#!/usr/bin/env python3
"""Teste do SIG-06 com um token A3 REAL, feito pela própria pessoa titular, no terminal dela.

  .venv/Scripts/python scripts/testar_token_real.py [--biblioteca C:/Windows/System32/aetpkss1.dll] [--manter-pdf]

O que faz, nesta ordem:
  1. lê o token SEM PIN: presença, contador de tentativas e certificados (nada é gravado ainda);
  2. recusa seguir se o contador de tentativas do PIN estiver baixo, na última tentativa ou bloqueado;
  3. explica o que vai acontecer e pede confirmação por escrito;
  4. pede o PIN com getpass (não aparece na tela, não é gravado, não vai para registro nenhum);
  5. abre o token pelo MESMO código do serviço assinador (autospdf/assinador.py), monta uma assinatura PAdES num PDF
     SINTÉTICO (autospdf/sinteticos.py) pelo mesmo código da plataforma (autospdf/token_a3.py) e confere o resultado;
  6. grava em build/token-real/ um relatório sem dados pessoais (sem nome, CPF, série ou hash do certificado).

ATENÇÃO: a assinatura feita aqui é uma assinatura digital real com o seu certificado. Ela fica só no PDF sintético, que
é apagado no fim (a não ser com --manter-pdf; nesse caso ele contém o seu certificado e não deve ser compartilhado).
Um PIN errado consome uma tentativa do token; com cerca de 3 erros seguidos o token bloqueia e só o PUK desbloqueia.
O script tenta o PIN uma única vez e para no primeiro erro.
"""
from __future__ import annotations

import argparse
import getpass
import io
import json
import secrets
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "plataforma"))

import pkcs11  # noqa: E402
from cryptography import x509  # noqa: E402
from pkcs11 import Attribute, ObjectClass, TokenFlag  # noqa: E402

from autospdf import assinador, sinteticos, token_a3  # noqa: E402

PADRAO_WINDOWS = "C:/Windows/System32/aetpkss1.dll"   # SafeSign (A.E.T. Europe); outros fabricantes: --biblioteca
SAIDA = RAIZ / "build" / "token-real"
RISCO = TokenFlag.USER_PIN_COUNT_LOW | TokenFlag.USER_PIN_FINAL_TRY | TokenFlag.USER_PIN_LOCKED


def _flags(f: int) -> list[str]:
    nomes = ("TOKEN_INITIALIZED", "LOGIN_REQUIRED", "USER_PIN_INITIALIZED", "USER_PIN_COUNT_LOW", "USER_PIN_FINAL_TRY",
             "USER_PIN_LOCKED", "PROTECTED_AUTHENTICATION_PATH")
    return [n for n in nomes if int(getattr(TokenFlag, n)) & int(f)]


def _e_ac(c: x509.Certificate) -> bool:
    try:
        return bool(c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound:
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description="Teste do token A3 real (SIG-06), feito pela pessoa titular.")
    ap.add_argument("--biblioteca", default=PADRAO_WINDOWS, help=f"biblioteca PKCS#11 do fabricante (padrão {PADRAO_WINDOWS})")
    ap.add_argument("--manter-pdf", action="store_true", help="guarda o PDF assinado em build/token-real/ (contém o seu certificado)")
    a = ap.parse_args()
    rel: dict = {"quando_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "etapas": []}
    SAIDA.mkdir(parents=True, exist_ok=True)

    def fim(codigo: int, motivo: str) -> int:
        rel["resultado"], rel["motivo"] = ("ok" if codigo == 0 else "interrompido"), motivo
        arq = SAIDA / f"relatorio-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
        arq.write_text(json.dumps(rel, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n{motivo}\nRelatório sem dados pessoais: {arq}")
        return codigo

    # 1. leitura sem PIN
    t0 = time.monotonic()
    try:
        lib = pkcs11.lib(a.biblioteca)
    except Exception as e:  # noqa: BLE001
        return fim(1, f"Não foi possível carregar a biblioteca do token ({type(e).__name__}). Confira o caminho em --biblioteca.")
    rel["biblioteca"] = {"fabricante": lib.manufacturer_id.strip(), "cryptoki": str(lib.cryptoki_version)}
    tokens = [s.get_token() for s in lib.get_slots(token_present=True)]
    tokens = [t for t in tokens if int(t.flags) & int(TokenFlag.TOKEN_INITIALIZED)]
    rel["tokens_presentes"] = len(tokens)
    if len(tokens) != 1:
        return fim(1, "Ligue exatamente um token A3 e rode de novo." if tokens else "Nenhum token encontrado.")
    token = tokens[0]
    rel["flags_antes"] = _flags(token.flags)
    if int(token.flags) & int(RISCO):
        return fim(1, "O contador de tentativas do PIN está baixo ou bloqueado. Por segurança, este teste não tenta o PIN. "
                      "Use o PIN certo uma vez no programa do fabricante (o contador volta ao normal) e rode de novo.")
    agora = datetime.now(timezone.utc)
    with token.open() as sessao:
        certs = [x509.load_der_x509_certificate(bytes(o[Attribute.VALUE]))
                 for o in sessao.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE})]
    usuarios = [c for c in certs if not _e_ac(c) and c.not_valid_before_utc <= agora <= c.not_valid_after_utc]
    rel["certificados"] = {"total": len(certs), "de_autoridade": sum(map(_e_ac, certs)), "do_titular_vigentes": len(usuarios)}
    rel["etapas"].append({"leitura_sem_pin_s": round(time.monotonic() - t0, 2)})
    if not usuarios:
        return fim(1, "Não há certificado do titular dentro da validade no token.")
    print(f"Token encontrado: {len(certs)} certificado(s), {len(usuarios)} do titular dentro da validade.")
    print("Contador de tentativas do PIN: normal.\n")
    print("O que vai acontecer agora:")
    print("  - você digita o PIN uma vez (não aparece na tela e não é gravado);")
    print("  - o token assina um PDF SINTÉTICO de teste, criado aqui, com o seu certificado (assinatura digital real);")
    print("  - o resultado é conferido e o PDF é apagado no fim (a não ser com --manter-pdf);")
    print("  - se o PIN estiver errado, o token perde uma tentativa (com cerca de 3 erros seguidos ele bloqueia) e o teste para.")
    if input("\nDigite SIM para continuar: ").strip().upper() != "SIM":
        return fim(1, "Cancelado por você. Nada foi assinado e o PIN não foi pedido.")

    # 2. login e assinatura pelo código do serviço
    pin = getpass.getpass("PIN do token (não aparece na tela): ")
    if not pin:
        return fim(1, "PIN vazio: nada foi tentado.")
    with tempfile.TemporaryDirectory() as tmp:
        srv = assinador.TokenServidor(lambda: lib, lambda: pin, segredo=secrets.token_bytes(32), dir_estado=Path(tmp),
                                      registrar=lambda _linha: None)
        try:
            t1 = time.monotonic()
            e = srv.estado()
            rel["etapas"].append({"abrir_e_login_s": round(time.monotonic() - t1, 2), "estado": e["estado"]})
            if e["estado"] != "pronto":
                return fim(1, f"O serviço não abriu o token: {e['mensagem']}")
            vigentes = {token_a3.descrever(bytes.fromhex(c["der"]))["sha256"]: c for c in e["certificados"] if c["com_chave"]}
            escolhido = None
            for sha, c in vigentes.items():
                d = token_a3.descrever(bytes.fromhex(c["der"]))
                if not d["expirado"] and not d["autoridade"] and not d["ainda_nao_valido"]:
                    escolhido = (sha, bytes.fromhex(c["der"]), d)
                    break
            rel["certificados"]["com_chave_apos_login"] = len(vigentes)
            if escolhido is None:
                return fim(1, "Nenhum certificado vigente do titular tem chave privada no token.")
            sha, der, d = escolhido
            outros = [bytes.fromhex(c["der"]) for c in e["certificados"] if c["sha256"] != sha]
            registro = {"titular": d["titular"], "sha256": sha, "certificado_der": der, "cadeia_der": token_a3.cadeia(der, outros)}
            rel["algoritmo"] = d["algoritmo"]
            rel["cadeia_no_token"] = len(registro["cadeia_der"])
            original = sinteticos.peticao()
            t2 = time.monotonic()
            assinado = token_a3.assinar_pdf(original, registro, lambda di: srv.assinar(sha, di, quem="teste-token-real"),
                                            motivo="Teste do AutosPDF (documento sintético)", local="",
                                            caixa=(0, (339.0, 36.0, 559.0, 106.0)))
            rel["etapas"].append({"assinar_pdf_s": round(time.monotonic() - t2, 2)})
            # segunda assinatura seguida: a sessão continua aberta (sem novo login)
            t3 = time.monotonic()
            srv.assinar(sha, assinador.PREFIXOS_DIGEST_INFO["sha256"] + bytes(32), quem="teste-token-real")
            rel["etapas"].append({"segunda_assinatura_s": round(time.monotonic() - t3, 2)})
        finally:
            srv.fechar()
            pin = ""  # noqa: F841 — não fica na memória do script além do necessário
    rel["flags_depois"] = _flags(token.flags)

    # 3. conferência independente (pyHanko): integridade e alcance; a confiança na ICP-Brasil não é conferida aqui
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext
    sig = PdfFileReader(io.BytesIO(assinado)).embedded_signatures
    st = validate_pdf_signature(sig[-1], ValidationContext(allow_fetching=False)) if sig else None
    rel["conferencia"] = {
        "assinaturas_no_pdf": len(sig), "original_intacto": assinado.startswith(original),
        "integra": bool(st and st.intact), "assinatura_matematica_valida": bool(st and st.valid),
        "cobertura": str(st.coverage) if st else None, "mecanismo": "CKM_RSA_PKCS sobre DigestInfo SHA-256",
        "aviso": "Conferência técnica. A confiança na cadeia ICP-Brasil não foi verificada (sem internet nem raízes).",
    }
    if a.manter_pdf:
        destino = SAIDA / f"teste-assinado-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.pdf"
        destino.write_bytes(assinado)
        print(f"PDF assinado guardado em {destino} (contém o seu certificado: não compartilhe).")
    ok = rel["conferencia"]["integra"] and rel["conferencia"]["assinatura_matematica_valida"] and rel["conferencia"]["original_intacto"]
    return fim(0 if ok else 1, "Assinatura com o token real feita e conferida." if ok else "A conferência da assinatura falhou.")


if __name__ == "__main__":
    sys.exit(main())
