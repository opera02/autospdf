"""Servidor de e-mail SIMULADO (SMTP), só para testes e demonstração local. Guarda as mensagens na memória e não entrega nada.

Fala o que a plataforma usa: EHLO, STARTTLS ou TLS desde o começo, AUTH PLAIN/LOGIN, MAIL, RCPT, DATA, RSET e QUIT. O certificado é
autogerado: `ca` é o arquivo que o cliente precisa aceitar. `recusar` liga falhas: "senha", "destinatario", "ocupado" ou "conteudo".
"""

from __future__ import annotations

import base64
import datetime
import email
import email.policy
import ipaddress
import socketserver
import ssl
import tempfile
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def _certificado(pasta: Path) -> tuple[Path, Path]:
    chave = ec.generate_private_key(ec.SECP256R1())
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SMTP simulado")])
    agora = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(agora - datetime.timedelta(days=1)).not_valid_after(agora + datetime.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(chave.public_key()), critical=False)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(chave, hashes.SHA256()))
    c, k = pasta / "smtp.pem", pasta / "smtp.key"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return c, k


class _Conversa(socketserver.StreamRequestHandler):
    def _diz(self, linha: str) -> None:
        self.wfile.write(linha.encode() + b"\r\n")
        self.wfile.flush()

    def handle(self) -> None:
        s: SmtpSimulado = self.server.dono   # type: ignore[attr-defined]
        cifrado = s.seguranca == "tls"
        if cifrado:
            try:
                self.request = s.contexto.wrap_socket(self.request, server_side=True)
            except (ssl.SSLError, OSError):
                return
            self.rfile, self.wfile = self.request.makefile("rb"), self.request.makefile("wb")
        self._diz("220 simulado ESMTP")
        entrou, de, para = None, None, []
        while bruto := self.rfile.readline():
            linha = bruto.decode("utf-8", "replace").rstrip("\r\n")
            verbo = linha[:4].upper()
            if verbo == "EHLO":
                s.saudacoes.append(linha[5:])
                extras = ["250-simulado"] + (["250-STARTTLS"] if s.seguranca == "starttls" and not cifrado else [])
                for x in [*extras, "250-SMTPUTF8", "250-8BITMIME", "250 AUTH PLAIN LOGIN"]:
                    self._diz(x)
            elif linha.upper() == "STARTTLS" and s.seguranca == "starttls":
                self._diz("220 pronto")
                try:
                    self.request = s.contexto.wrap_socket(self.request, server_side=True)
                except (ssl.SSLError, OSError):
                    return
                self.rfile, self.wfile, cifrado = self.request.makefile("rb"), self.request.makefile("wb"), True
            elif verbo == "AUTH":
                partes = linha.split(" ")
                if partes[1].upper() == "PLAIN":
                    _, usuario, senha = base64.b64decode(partes[2]).decode().split("\0")
                else:
                    self._diz("334 " + base64.b64encode(b"Password:").decode())
                    usuario, senha = base64.b64decode(partes[2]).decode(), base64.b64decode(self.rfile.readline()).decode()
                s.logins.append((usuario, senha, cifrado))
                if s.recusar == "senha":
                    self._diz("535 5.7.8 credenciais recusadas")
                else:
                    entrou = usuario
                    self._diz("235 ok")
            elif verbo == "MAIL":
                if s.recusar == "ocupado":
                    self._diz("451 4.3.2 tente mais tarde")
                    continue
                de, para = linha.split("<", 1)[1].split(">")[0], []
                self._diz("250 ok")
            elif verbo == "RCPT":
                if s.recusar == "destinatario":
                    self._diz("550 5.1.1 caixa inexistente")
                    continue
                para.append(linha.split("<", 1)[1].split(">")[0])
                self._diz("250 ok")
            elif verbo == "DATA":
                self._diz("354 manda")
                corpo = b""
                while (x := self.rfile.readline()) not in (b".\r\n", b""):
                    corpo += x[1:] if x.startswith(b"..") else x
                if s.recusar == "conteudo":
                    self._diz("554 5.7.1 mensagem recusada")
                    continue
                s.mensagens.append({"de": de, "para": para, "usuario": entrou, "cifrado": cifrado, "bruto": corpo,
                                    "mensagem": email.message_from_bytes(corpo, policy=email.policy.default)})
                self._diz("250 ok")
            elif verbo == "QUIT":
                self._diz("221 tchau")
                return
            else:
                self._diz("250 ok")


class SmtpSimulado:
    def __init__(self, seguranca: str = "starttls", porta: int = 0) -> None:
        self.seguranca, self.recusar = seguranca, ""
        self.mensagens: list[dict] = []
        self.logins: list[tuple] = []
        self.saudacoes: list[str] = []
        cert, chave = _certificado(Path(tempfile.mkdtemp(prefix="smtp-simulado-")))
        self.ca = str(cert)
        self.contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.contexto.load_cert_chain(cert, chave)
        self._servidor = socketserver.ThreadingTCPServer(("127.0.0.1", porta), _Conversa, bind_and_activate=True)
        self._servidor.daemon_threads = True
        self._servidor.handle_error = lambda *a: None   # type: ignore[method-assign]
        self._servidor.dono = self   # type: ignore[attr-defined]
        self.porta = self._servidor.server_address[1]

    def iniciar(self) -> "SmtpSimulado":
        threading.Thread(target=self._servidor.serve_forever, daemon=True).start()
        return self

    def parar(self) -> None:
        self._servidor.shutdown()
        self._servidor.server_close()

    def configurar(self, config) -> None:
        for k, v in {"smtp_servidor": "127.0.0.1", "smtp_porta": self.porta, "smtp_seguranca": self.seguranca, "smtp_usuario": "autospdf",
                     "smtp_senha": "senha-do-correio", "smtp_remetente": "AutosPDF <avisos@escritorio.test>", "smtp_ca": self.ca}.items():
            setattr(config, k, v)
