"""Autoridade de carimbo de tempo SIMULADA (RFC 3161), só para testes e demonstração local.

Responde a TimeStampReq por HTTP com um TimeStampResp assinado por um certificado autogerado (uso estendido
timeStamping), no formato que o núcleo (BouncyCastle) aceita. Não é uma autoridade de verdade: a hora é a da máquina e
ninguém confia no certificado. Em produção o administrador configura uma autoridade real (AUTOSPDF_TSA_URL).
"""
from __future__ import annotations

import hashlib
import http.server
import threading
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from autospdf.carimbo import filhos, tlv


def _der(tag: int, conteudo: bytes) -> bytes:
    n = len(conteudo)
    if n < 0x80:
        return bytes([tag, n]) + conteudo
    k = (n.bit_length() + 7) // 8
    return bytes([tag, 0x80 | k]) + n.to_bytes(k, "big") + conteudo


def seq(*xs: bytes) -> bytes:
    return _der(0x30, b"".join(xs))


def set_of(*xs: bytes) -> bytes:
    return _der(0x31, b"".join(sorted(xs)))


def inteiro(n: int) -> bytes:
    b = n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big", signed=False)
    return _der(0x02, b)


def oid(s: str) -> bytes:
    p = [int(x) for x in s.split(".")]
    corpo = bytes([40 * p[0] + p[1]])
    for v in p[2:]:
        bloco = [v & 0x7F]
        v >>= 7
        while v:
            bloco.insert(0, 0x80 | (v & 0x7F))
            v >>= 7
        corpo += bytes(bloco)
    return _der(0x06, corpo)


def octet(b: bytes) -> bytes:
    return _der(0x04, b)


def explicito(n: int, x: bytes) -> bytes:
    return _der(0xA0 + n, x)


SHA256 = seq(oid("2.16.840.1.101.3.4.2.1"))


class TsaSimulada:
    def __init__(self, nome: str = "Autoridade de Tempo SIMULADA (teste)", porta: int = 0) -> None:
        self.chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        agora = datetime.now(timezone.utc)
        sujeito = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nome), x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Teste AutosPDF")])
        self.cert = (x509.CertificateBuilder().subject_name(sujeito).issuer_name(sujeito).public_key(self.chave.public_key())
                     .serial_number(x509.random_serial_number()).not_valid_before(agora - timedelta(days=1))
                     .not_valid_after(agora + timedelta(days=30))
                     .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.TIME_STAMPING]), critical=True)
                     .sign(self.chave, hashes.SHA256()))
        self.cert_der = self.cert.public_bytes(serialization.Encoding.DER)
        self.serie = 0
        self.pedidos = 0
        self.recusar = False
        tsa = self

        class Manipulador(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                corpo = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                tsa.pedidos += 1
                if tsa.recusar:
                    self.send_response(503)
                    self.end_headers()
                    return
                resposta = tsa.responder(corpo)
                self.send_response(200)
                self.send_header("Content-Type", "application/timestamp-reply")
                self.send_header("Content-Length", str(len(resposta)))
                self.end_headers()
                self.wfile.write(resposta)

            def log_message(self, *a):
                pass

        class Servidor(http.server.ThreadingHTTPServer):
            allow_reuse_address = False  # no Windows, reusar o endereço deixaria dois servidores na mesma porta

        self.servidor = Servidor(("127.0.0.1", porta), Manipulador)
        self.url = f"http://127.0.0.1:{self.servidor.server_address[1]}/tsr"

    def iniciar(self) -> "TsaSimulada":
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        return self

    def parar(self) -> None:
        self.servidor.shutdown()
        self.servidor.server_close()

    def responder(self, pedido: bytes) -> bytes:
        _, c, f = tlv(pedido, 0)
        campos = filhos(pedido, c, f)
        imprint = pedido[campos[1][3]:campos[1][2]]  # MessageImprint como veio
        nonce = next((pedido[e:fim] for tag, _, fim, e in campos[2:] if tag == 0x02), b"")
        self.serie += 1
        hora = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%SZ").encode()
        tstinfo = seq(inteiro(1), oid("1.3.6.1.4.1.99999.1"), imprint, inteiro(self.serie), _der(0x18, hora), nonce)
        attrs = [
            seq(oid("1.2.840.113549.1.9.3"), set_of(oid("1.2.840.113549.1.9.16.1.4"))),
            seq(oid("1.2.840.113549.1.9.4"), set_of(octet(hashlib.sha256(tstinfo).digest()))),
            seq(oid("1.2.840.113549.1.9.16.2.47"), set_of(seq(seq(seq(octet(hashlib.sha256(self.cert_der).digest())))))),
        ]
        assinados = set_of(*attrs)
        assinatura = self.chave.sign(assinados, padding.PKCS1v15(), hashes.SHA256())
        emissor = self.cert.issuer.public_bytes()
        signer = seq(inteiro(1), seq(emissor, inteiro(self.cert.serial_number)), SHA256,
                     _der(0xA0, assinados[2:] if assinados[1] < 0x80 else assinados[2 + (assinados[1] & 0x7F):]),
                     seq(oid("1.2.840.113549.1.1.11"), b"\x05\x00"), octet(assinatura))
        signed_data = seq(inteiro(3), set_of(SHA256), seq(oid("1.2.840.113549.1.9.16.1.4"), explicito(0, octet(tstinfo))),
                          _der(0xA0, self.cert_der), set_of(signer))
        token = seq(oid("1.2.840.113549.1.7.2"), explicito(0, signed_data))
        return seq(seq(inteiro(0)), token)
