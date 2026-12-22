"""Assinatura com o token A3 ligado ao servidor: o lado da plataforma (SIG-06, ADR 65).

A plataforma monta a assinatura PAdES (pyHanko), calcula o hash dos atributos assinados e manda só o DigestInfo ao
assinador (autospdf/assinador.py), que é o único programa que abre o token. O resultado volta, é encaixado no PDF e
conferido pelo validador do núcleo antes de virar versão nova.

Quem pode assinar: o titular do certificado e as contas da mesma organização que ele autorizou. A administração da
instalação propõe o titular de cada certificado do token, numa organização; a proposta só vale depois de confirmada pelo
titular, com o login dele (ADR 74), e a administração não autoriza ninguém em nome dele.
A plataforma não afirma validade jurídica nem conformidade com a ICP-Brasil.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import shlex
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable

import httpx
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

from .assinador import CABECALHO, PREFIXOS_DIGEST_INFO
from .certificados import _nome

BRASILIA = timezone(timedelta(hours=-3), "horário de Brasília")


class ErroToken(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int = 503) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem, self.status = codigo, mensagem, status


# ---------------------------------------------------------------------- cliente do assinador
class ClienteAssinador:
    def __init__(self, url: str, segredo: str, timeout_s: float = 30.0) -> None:
        if not url:
            raise ErroToken("funcao_desativada", "A assinatura com o token do servidor está desligada (AUTOSPDF_URL_ASSINADOR).", 409)
        self.url, self._h, self._timeout = url.rstrip("/"), {CABECALHO: segredo or ""}, timeout_s

    def _pedir(self, metodo: str, caminho: str, corpo: dict | None = None) -> dict:
        try:
            r = httpx.request(metodo, self.url + caminho, json=corpo, headers=self._h, timeout=self._timeout)
        except httpx.HTTPError:
            raise ErroToken("assinador_indisponivel", "O serviço do token não respondeu.") from None
        try:
            v = r.json()
        except ValueError:
            v = {}
        if r.status_code >= 400:
            e = v.get("erro") or {}
            raise ErroToken(str(e.get("codigo") or "assinador_erro"), str(e.get("mensagem") or "O serviço do token recusou o pedido."),
                            r.status_code if r.status_code in (404, 409, 422, 429) else 503)
        return v

    def estado(self) -> dict:
        return self._pedir("GET", "/estado")

    def liberar_tentativa(self, quem: str) -> dict:
        return self._pedir("POST", "/liberar-tentativa", {"quem": quem})

    def assinar(self, certificado_sha256: str, digest_info: bytes, quem: str) -> bytes:
        v = self._pedir("POST", "/assinar", {"certificado_sha256": certificado_sha256, "digest_info": digest_info.hex(), "quem": quem})
        try:
            return bytes.fromhex(v["assinatura"])
        except (KeyError, ValueError, TypeError):
            raise ErroToken("assinador_erro", "Resposta inválida do serviço do token.") from None


# ---------------------------------------------------------------------- dados públicos
def _algoritmo(c: x509.Certificate) -> str:
    k = c.public_key()
    if isinstance(k, rsa.RSAPublicKey):
        return f"RSA {k.key_size}"
    if isinstance(k, ec.EllipticCurvePublicKey):
        return f"EC {k.curve.name}"
    if isinstance(k, ed25519.Ed25519PublicKey):
        return "Ed25519"
    return type(k).__name__


def descrever(der: bytes) -> dict:
    """Dados públicos de um certificado do token (sem CPF nem outros campos além de nome, emissor e validade)."""
    c = x509.load_der_x509_certificate(der)
    agora = datetime.now(timezone.utc)
    try:
        ac = c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except x509.ExtensionNotFound:
        ac = False
    return {"sha256": hashlib.sha256(der).hexdigest(), "titular": _nome(c.subject), "emissor": _nome(c.issuer),
            "numero_serie": format(c.serial_number, "x"), "valido_de": c.not_valid_before_utc, "valido_ate": c.not_valid_after_utc,
            "expirado": c.not_valid_after_utc < agora, "ainda_nao_valido": c.not_valid_before_utc > agora,
            "algoritmo": _algoritmo(c), "autoridade": bool(ac)}


def cadeia(der: bytes, outros: list[bytes]) -> list[bytes]:
    """Certificados de AC do mesmo token que formam a cadeia do titular (emissor a emissor, sem repetir)."""
    por_sujeito = {}
    for d in outros:
        try:
            por_sujeito.setdefault(x509.load_der_x509_certificate(d).subject.public_bytes(), d)
        except ValueError:
            continue
    atual, vistos, saida = x509.load_der_x509_certificate(der), {der}, []
    for _ in range(8):
        prox = por_sujeito.get(atual.issuer.public_bytes())
        if prox is None or prox in vistos:
            break
        saida.append(prox)
        vistos.add(prox)
        atual = x509.load_der_x509_certificate(prox)
    return saida


def publico(c, r: dict, *, papel: str | None = None, com_autorizados: bool = False) -> dict:
    agora = datetime.now(timezone.utc)
    titular = c.execute("SELECT id, nome, email FROM usuarios WHERE id = %s", (r["titular_id"],)).fetchone()
    v = {"id": str(r["id"]), "apelido": r["apelido"], "titular": r["titular"], "emissor": r["emissor"],
         "valido_de": r["valido_de"].isoformat(), "valido_ate": r["valido_ate"].isoformat(), "sha256": r["sha256"],
         "algoritmo": r["algoritmo"], "expirado": r["valido_ate"] < agora, "ainda_nao_valido": r["valido_de"] > agora,
         "titular_conta": {"id": str(titular["id"]), "nome": titular["nome"]} if titular else None,
         "criado_em": r["criado_em"].isoformat(), "usado_em": r["usado_em"].isoformat() if r["usado_em"] else None,
         "organizacao_id": str(r["organizacao_id"]), "numero_serie": r["numero_serie"],
         "confirmado": r["confirmado_em"] is not None, "confirmado_em": r["confirmado_em"].isoformat() if r["confirmado_em"] else None,
         "exige_operador": r["exige_operador"]}
    if papel:
        v["papel"] = papel
    elif titular:   # tela da administração, que mostra o comando do operador
        v["titular_conta"]["email"] = titular["email"]
        if r["exige_operador"] and r["confirmado_em"] is None:
            v["comando_do_operador"] = comando_do_operador(r["sha256"], titular["email"])
    if com_autorizados:
        v["autorizados"] = [{"id": str(a["id"]), "nome": a["nome"], "concedido_em": a["concedido_em"].isoformat()}
                            for a in c.execute("""SELECT u.id, u.nome, a.concedido_em FROM token_autorizacoes a
                                                    JOIN usuarios u ON u.id = a.usuario_id
                                                   WHERE a.certificado_id = %s AND a.revogado_em IS NULL ORDER BY u.nome""",
                                               (r["id"],)).fetchall()]
    return v


# ---------------------------------------------------------------------- cadastro e autorizações
def cadastrar(c, *, der: bytes, outros: list[bytes], titular: dict, apelido: str, por: uuid.UUID) -> dict:
    """Proposta de titular, ainda sem efeito. A confirmação fica com o operador do servidor quando quem propõe é o próprio
    titular ou quando o certificado já foi confirmado (ou usado, antes dessa regra) por outra conta."""
    d = descrever(der)
    de_outra = c.execute("""SELECT 1 FROM token_certificados WHERE sha256 = %s AND titular_id <> %s
                               AND (confirmado_em IS NOT NULL OR usado_em IS NOT NULL) LIMIT 1""", (d["sha256"], titular["id"])).fetchone()
    r = c.execute("""INSERT INTO token_certificados (id, organizacao_id, titular_id, apelido, titular, emissor, numero_serie,
                       valido_de, valido_ate, sha256, algoritmo, certificado_der, cadeia_der, cadastrado_por, exige_operador)
                     VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                  (uuid.uuid4(), titular["organizacao_id"], titular["id"], (apelido or "").strip()[:120] or d["titular"][:120],
                   d["titular"], d["emissor"], d["numero_serie"], d["valido_de"], d["valido_ate"], d["sha256"], d["algoritmo"],
                   der, cadeia(der, outros), por, titular["id"] == por or de_outra is not None)).fetchone()
    return r


def confirmar(c, r: dict, *, por: uuid.UUID | None) -> dict:
    """`por`: a conta do titular, ou None quando quem confirma é o operador do servidor, pela linha de comando."""
    return c.execute("""UPDATE token_certificados SET confirmado_em = now(), confirmado_por = %s, confirmado_via = %s
                         WHERE id = %s AND confirmado_em IS NULL RETURNING *""",
                     (por, "titular" if por else "operador", r["id"])).fetchone()


def comando_do_operador(sha256: str, email: str) -> str:
    """Para copiar e colar no terminal do servidor. O e-mail vai protegido: quem o escolhe é a administração, não o operador."""
    return f"docker compose exec plataforma autospdf confirmar-token --certificado {sha256} --titular {shlex.quote(email)}"


def do_titular(c, usuario_id, certificado_id: str, *, travar: bool = False) -> dict | None:
    """O certificado desta conta, confirmado ou não: quem chama confere `confirmado_em`."""
    return c.execute("SELECT * FROM token_certificados WHERE id::text = %s AND titular_id = %s AND removido_em IS NULL"
                     + (" FOR UPDATE" if travar else ""), (certificado_id, usuario_id)).fetchone()


def para_usar(c, usuario_id, certificado_id: str) -> tuple[dict, str] | None:
    """(certificado, papel) se a conta é titular ou está autorizada; senão None (a API responde 404)."""
    # O titular precisa estar ativo: quem saiu do escritório não continua assinando pela mão de quem autorizou.
    r = c.execute("""SELECT t.* FROM token_certificados t JOIN usuarios u ON u.id = t.titular_id AND u.ativo
                      WHERE t.id::text = %s AND t.removido_em IS NULL AND t.confirmado_em IS NOT NULL""", (certificado_id,)).fetchone()
    if r is None:
        return None
    if r["titular_id"] == usuario_id:
        return r, "titular"
    a = c.execute("""SELECT 1 FROM token_autorizacoes WHERE certificado_id = %s AND usuario_id = %s AND revogado_em IS NULL""",
                  (r["id"], usuario_id)).fetchone()
    return (r, "autorizado") if a else None


def visiveis(c, usuario_id) -> list[tuple[dict, str]]:
    rs = c.execute("""SELECT t.*, CASE WHEN t.titular_id = %(u)s THEN 'titular' ELSE 'autorizado' END AS papel
                        FROM token_certificados t JOIN usuarios u ON u.id = t.titular_id AND u.ativo
                       WHERE t.removido_em IS NULL AND t.confirmado_em IS NOT NULL
                         AND (t.titular_id = %(u)s OR EXISTS (SELECT 1 FROM token_autorizacoes a WHERE a.certificado_id = t.id
                                                               AND a.usuario_id = %(u)s AND a.revogado_em IS NULL))
                       ORDER BY t.apelido""", {"u": usuario_id}).fetchall()
    return [(r, r["papel"]) for r in rs]


def pendentes(c, usuario_id) -> list[dict]:
    """Propostas em nome desta conta que ainda esperam confirmação."""
    return c.execute("""SELECT * FROM token_certificados WHERE titular_id = %s AND removido_em IS NULL AND confirmado_em IS NULL
                         ORDER BY criado_em""", (usuario_id,)).fetchall()


def autorizar(c, r: dict, usuario_id, por) -> dict:
    return c.execute("""INSERT INTO token_autorizacoes (id, certificado_id, usuario_id, concedido_por) VALUES (%s, %s, %s, %s)
                        RETURNING *""", (uuid.uuid4(), r["id"], usuario_id, por)).fetchone()


def revogar(c, r: dict, usuario_id, por) -> bool:
    x = c.execute("""UPDATE token_autorizacoes SET revogado_em = now(), revogado_por = %s
                      WHERE certificado_id = %s AND usuario_id::text = %s AND revogado_em IS NULL RETURNING id""",
                  (por, r["id"], str(usuario_id))).fetchone()
    return x is not None


# ---------------------------------------------------------------------- PAdES com o token remoto
def assinar_pdf(dados: bytes, r: dict, assinar_digest: Callable[[bytes], bytes], *, motivo: str = "", local: str = "",
                caixa: tuple[int, tuple[float, float, float, float]] | None = None, agora: datetime | None = None) -> bytes:
    """Acrescenta uma assinatura PAdES (B-B) por atualização incremental: o conteúdo anterior fica intacto.
    `assinar_digest` recebe o DigestInfo SHA-256 dos atributos assinados e devolve a assinatura RSA do token."""
    from asn1crypto import algos
    from asn1crypto import x509 as ax
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import fields, signers
    from pyhanko.sign.signers.pdf_cms import Signer
    from pyhanko.stamp import TextStampStyle
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    cert = ax.Certificate.load(bytes(r["certificado_der"]))
    outros = [ax.Certificate.load(bytes(d)) for d in (r.get("cadeia_der") or [])]
    tamanho = (cert.public_key.bit_size + 7) // 8

    class _Token(Signer):
        def __init__(self) -> None:
            super().__init__(signing_cert=cert, signature_mechanism=algos.SignedDigestAlgorithm({"algorithm": "sha256_rsa"}),
                             cert_registry=SimpleCertificateStore.from_certs([cert, *outros]), embed_roots=False)

        async def async_sign_raw(self, data: bytes, digest_algorithm: str, dry_run: bool = False) -> bytes:
            if digest_algorithm not in PREFIXOS_DIGEST_INFO:
                raise ErroToken("dado_invalido", f"Hash não aceito: {digest_algorithm}.", 422)
            if dry_run:
                return bytes(tamanho)
            return assinar_digest(PREFIXOS_DIGEST_INFO[digest_algorithm] + hashlib.new(digest_algorithm, data).digest())

    nome_campo = "AssinaturaToken" + uuid.uuid4().hex[:8]
    meta = signers.PdfSignatureMetadata(field_name=nome_campo, md_algorithm="sha256", reason=motivo or None,
                                        location=local or None, subfilter=fields.SigSeedSubFilter.PADES)
    quando = (agora or datetime.now(timezone.utc)).astimezone(BRASILIA)
    linhas = [f"Assinado digitalmente por {r['titular']}", f"Data: {quando:%d/%m/%Y %H:%M} (horário de Brasília)"]
    linhas += [f"Motivo: {motivo}"] if motivo else []
    linhas += [f"Local: {local}"] if local else []
    estilo = TextStampStyle(stamp_text="\n".join(x.replace("%", "%%") for x in linhas), border_width=1)
    if caixa is not None:
        pagina, (x1, y1, x2, y2) = caixa
        spec = fields.SigFieldSpec(nome_campo, on_page=pagina, box=(int(x1), int(y1), int(x2), int(y2)))
    else:
        spec = fields.SigFieldSpec(nome_campo)
    w = IncrementalPdfFileWriter(io.BytesIO(dados), strict=False)
    pdf_signer = signers.PdfSigner(meta, _Token(), stamp_style=estilo, new_field_spec=spec)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return pdf_signer.sign_pdf(w).getvalue()
    # dentro de um laço de eventos (não acontece no trabalhador): roda numa linha de execução própria
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(1) as ex:
        return ex.submit(lambda: pdf_signer.sign_pdf(w).getvalue()).result()
