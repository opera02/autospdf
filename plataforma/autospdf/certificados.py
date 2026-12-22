"""Certificados digitais do usuário (PKCS#12) para assinatura de PDFs.

Regras:
- o arquivo é lido localmente (cryptography), num processo à parte e com prazo, só para conferir senha, chave e validade e extrair dados públicos;
- a senha não é guardada; cada assinatura a exige de novo (é a autorização explícita do usuário);
- o material fica selado no chaveiro, separado dos dados; remover apaga o material e mantém só os dados públicos;
- tentativas de senha erradas bloqueiam o certificado por um tempo, contra adivinhação.
A plataforma não afirma validade jurídica nem conformidade com a ICP-Brasil.
"""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import NameOID

MAX_BYTES = 64 * 1024
MAX_FALHAS = 5
BLOQUEIO = timedelta(minutes=15)
PRAZO_LEITURA_S = 10  # quem fez o arquivo escolhe quantas iterações a senha custa; 1 milhão leva perto de 1 s

# Processo à parte: a derivação da chave não pode ser interrompida e pararia a API inteira. Só saem dados públicos.
_LEITOR = """
import base64, json, sys
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, pkcs12
pedido = json.load(sys.stdin)
try:
    chave, cert, _ = pkcs12.load_key_and_certificates(base64.b64decode(pedido["p12"]), pedido["senha"].encode("utf-8"))
    b64 = lambda b: base64.b64encode(b).decode("ascii")
    r = {"cert": cert and b64(cert.public_bytes(Encoding.DER)),
         "chave": chave and b64(chave.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo))}
except ValueError as e:
    r = {"erro": "valor", "texto": str(e)}
except Exception:
    r = {"erro": "outro"}
print(json.dumps(r))
"""


class ErroCertificado(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int = 422) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem, self.status = codigo, mensagem, status


@dataclass(frozen=True)
class InfoCertificado:
    titular: str
    emissor: str
    numero_serie: str
    valido_de: datetime
    valido_ate: datetime
    sha256: str
    autoassinado: bool
    algoritmo: str


def _nome(n: x509.Name) -> str:
    for oid in (NameOID.COMMON_NAME, NameOID.ORGANIZATION_NAME):
        v = n.get_attributes_for_oid(oid)
        if v:
            return str(v[0].value)[:300]
    return n.rfc4514_string()[:300]


def _abrir(dados: bytes, senha: str) -> dict:
    """Resposta do processo de leitura: certificado e chave pública em DER, ou o erro da biblioteca."""
    pedido = json.dumps({"p12": base64.b64encode(dados).decode("ascii"), "senha": senha}).encode("ascii")
    try:
        r = subprocess.run([sys.executable, "-I", "-c", _LEITOR], input=pedido, capture_output=True, timeout=PRAZO_LEITURA_S,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise ErroCertificado("certificado_demorado", "A proteção por senha deste certificado leva tempo demais para abrir. "
                                                      "Exporte-o de novo em PKCS#12, com as opções comuns.") from None
    except OSError:
        r = None
    try:
        if r is not None and r.returncode == 0:
            return json.loads(r.stdout)
    except ValueError:
        pass
    raise ErroCertificado("leitura_indisponivel", "Não foi possível ler o certificado agora. Tente de novo em instantes.", 503)


def ler_pkcs12(dados: bytes, senha: str) -> InfoCertificado:
    """Abre o PKCS#12 com a senha e devolve só dados públicos. Erros com mensagens legíveis e sem detalhes internos."""
    if not dados or len(dados) > MAX_BYTES:
        raise ErroCertificado("certificado_invalido", "Envie um arquivo de certificado PKCS#12 (.p12 ou .pfx) de até 64 KB.")
    if dados[:1] != b"\x30":  # PKCS#12 é DER: começa por SEQUENCE
        raise ErroCertificado("certificado_invalido", "O arquivo não é um certificado PKCS#12 (.p12 ou .pfx).")
    lido = _abrir(dados, senha)
    if lido.get("erro") == "valor":
        texto = lido["texto"].lower()
        if "password" in texto or "mac" in texto or "decrypt" in texto:
            raise ErroCertificado("senha_certificado_incorreta", "Senha do certificado incorreta.")
        raise ErroCertificado("certificado_invalido", "Não foi possível ler o certificado. Exporte-o de novo em PKCS#12.")
    if lido.get("erro"):  # formatos/algoritmos não suportados
        raise ErroCertificado("certificado_invalido",
                              "Formato de certificado não suportado. Exporte-o de novo em PKCS#12 (de preferência com AES).")
    if not lido["chave"] or not lido["cert"]:
        raise ErroCertificado("certificado_sem_chave", "O arquivo precisa conter o certificado e a chave privada correspondente.")
    cert = x509.load_der_x509_certificate(base64.b64decode(lido["cert"]))
    chave = cert.public_key()
    pub_cert = chave.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if pub_cert != base64.b64decode(lido["chave"]):
        raise ErroCertificado("certificado_sem_chave", "A chave privada do arquivo não corresponde ao certificado.")
    if isinstance(chave, rsa.RSAPublicKey):
        if chave.key_size < 2048:
            raise ErroCertificado("chave_fraca", "Chave RSA menor que 2048 bits não é aceita.")
        algoritmo = f"RSA {chave.key_size}"
    elif isinstance(chave, ec.EllipticCurvePublicKey):
        algoritmo = f"EC {chave.curve.name}"
    elif isinstance(chave, ed25519.Ed25519PublicKey):
        raise ErroCertificado("algoritmo_nao_suportado", "Chaves Ed25519 não são aceitas pelo assinador de PDF.")
    else:
        raise ErroCertificado("algoritmo_nao_suportado", "Tipo de chave não suportado.")
    return InfoCertificado(
        titular=_nome(cert.subject), emissor=_nome(cert.issuer), numero_serie=format(cert.serial_number, "x"),
        valido_de=cert.not_valid_before_utc, valido_ate=cert.not_valid_after_utc,
        sha256=hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest(),
        autoassinado=cert.issuer == cert.subject, algoritmo=algoritmo)


def publico(r: dict) -> dict:
    agora = datetime.now(timezone.utc)
    return {
        "id": str(r["id"]), "apelido": r["apelido"], "titular": r["titular"], "emissor": r["emissor"],
        "numero_serie": r["numero_serie"], "valido_de": r["valido_de"].isoformat(), "valido_ate": r["valido_ate"].isoformat(),
        "sha256": r["sha256"], "autoassinado": r["autoassinado"], "algoritmo": r["algoritmo"],
        "expirado": r["valido_ate"] < agora, "ainda_nao_valido": r["valido_de"] > agora,
        "bloqueado_ate": r["bloqueado_ate"].isoformat() if r["bloqueado_ate"] and r["bloqueado_ate"] > agora else None,
        "criado_em": r["criado_em"].isoformat(), "usado_em": r["usado_em"].isoformat() if r["usado_em"] else None,
    }


def importar(c, chaveiro, *, usuario_id, apelido: str, dados: bytes, info: InfoCertificado) -> dict:
    """Guarda o certificado já lido por `ler_pkcs12`, que pode levar segundos e por isso roda antes, sem conexão do banco."""
    if c.execute("SELECT 1 FROM certificados WHERE usuario_id = %s AND sha256 = %s AND removido_em IS NULL",
                 (usuario_id, info.sha256)).fetchone():
        raise ErroCertificado("certificado_duplicado", "Este certificado já está cadastrado.", 409)
    cid = uuid.uuid4()
    selado = chaveiro.selar(base64.b64encode(dados).decode("ascii"), f"certificado:{cid}")
    return c.execute(
        """INSERT INTO certificados (id, usuario_id, apelido, titular, emissor, numero_serie, valido_de, valido_ate, sha256,
                                     autoassinado, algoritmo, p12_selado)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (cid, usuario_id, apelido.strip()[:120] or info.titular[:120], info.titular, info.emissor, info.numero_serie,
         info.valido_de, info.valido_ate, info.sha256, info.autoassinado, info.algoritmo, selado),
    ).fetchone()


def do_usuario(c, usuario_id, certificado_id: str, *, travar: bool = False) -> dict | None:
    try:
        uuid.UUID(str(certificado_id))
    except ValueError:
        return None
    return c.execute(
        "SELECT * FROM certificados WHERE id = %s AND usuario_id = %s AND removido_em IS NULL" + (" FOR UPDATE" if travar else ""),
        (certificado_id, usuario_id)).fetchone()


def reservar_uso(c, chaveiro, r: dict) -> bytes:
    """Confere validade e bloqueio e devolve o PKCS#12 aberto do chaveiro, com a linha `r` travada. A tentativa é contada aqui,
    como se a senha estivesse errada: a conferência dela é lenta e roda depois, sem conexão do banco, e pedidos simultâneos não
    podem ganhar tentativas. `concluir_uso` desfaz a conta. Bloqueia depois de MAX_FALHAS seguidas."""
    agora = datetime.now(timezone.utc)
    if r["bloqueado_ate"] and r["bloqueado_ate"] > agora:
        raise ErroCertificado("certificado_bloqueado", "Muitas tentativas com senha errada. Tente de novo em alguns minutos.", 429)
    if r["valido_ate"] < agora:
        raise ErroCertificado("certificado_expirado", "O certificado está expirado e não pode assinar.")
    if r["valido_de"] > agora:
        raise ErroCertificado("certificado_ainda_nao_valido", "O certificado ainda não está no período de validade.")
    dados = abrir_material(chaveiro, r)
    falhas = r["falhas_senha"] + 1
    bloqueio = agora + BLOQUEIO if falhas >= MAX_FALHAS else None
    c.execute("UPDATE certificados SET falhas_senha = %s, bloqueado_ate = %s WHERE id = %s", (0 if bloqueio else falhas, bloqueio, r["id"]))
    return dados


def conferir_senha(r: dict, dados: bytes, senha: str) -> None:
    """Abre o PKCS#12 com a senha. Pode levar segundos: chame sem conexão do banco aberta."""
    if ler_pkcs12(dados, senha).sha256 != r["sha256"]:  # material trocado: nunca deveria acontecer
        raise ErroCertificado("certificado_invalido", "O material do certificado não confere com o cadastro.", 409)


def concluir_uso(c, r: dict, codigo: str | None) -> None:
    """`codigo` é o erro de `conferir_senha`, ou None se a senha está certa. Só a senha errada mantém a tentativa contada."""
    if codigo is None:
        c.execute("UPDATE certificados SET falhas_senha = 0, bloqueado_ate = NULL WHERE id = %s", (r["id"],))
    elif codigo != "senha_certificado_incorreta":
        c.execute("UPDATE certificados SET falhas_senha = greatest(falhas_senha - 1, 0) WHERE id = %s", (r["id"],))


def abrir_material(chaveiro, r: dict) -> bytes:
    if not r["p12_selado"]:
        raise ErroCertificado("certificado_removido", "O certificado foi removido.", 404)
    return base64.b64decode(chaveiro.abrir(r["p12_selado"], f"certificado:{r['id']}"))
