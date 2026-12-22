"""Envio pelo celular com QR Code (INT-04, ADR 54).

Contrato público do Stirling (núcleo MIT, `MobileScannerController`): o computador abre uma sessão de envio, mostra um
QR Code e o celular manda fotos ou PDFs sem login, só para aquela sessão, que expira sozinha. Aqui a sessão é uma
capacidade estreita da plataforma: o token (256 bits, guardado só como hash) deixa apenas criar documentos novos numa
pasta da conta de quem o criou, dentro de limites de quantidade e de tamanho. Não lê, não lista e não altera nada.
Fotos de um mesmo envio viram um PDF só (como uma digitalização de várias páginas); cada PDF vira um documento.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import segno

from . import seguranca

MAX_ATIVOS_POR_USUARIO = 3
MAX_ENVIOS = 30          # pedidos de envio por sessão (cada um com 1 PDF ou até MAX_FOTOS fotos)
MAX_FOTOS = 30
MINUTOS_PADRAO = 15
PASTA_PADRAO = "/Do celular"


class ErroEnvio(Exception):
    def __init__(self, status: int, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.status, self.codigo, self.mensagem = status, codigo, mensagem


def criar(c, *, usuario_id, pasta: str, minutos: int, chave_id=None) -> tuple[dict, str]:
    ativos = c.execute("""SELECT count(*) AS n FROM envios_celular WHERE usuario_id = %s AND encerrado_em IS NULL
                           AND expira_em > now()""", (usuario_id,)).fetchone()["n"]
    if ativos >= MAX_ATIVOS_POR_USUARIO:
        raise ErroEnvio(409, "limite_envios", "Você já tem envios pelo celular abertos. Encerre um antes de abrir outro.")
    token = seguranca.novo_token()
    linha = c.execute("""INSERT INTO envios_celular (id, usuario_id, token_hash, pasta, expira_em, chave_id)
                         VALUES (%s, %s, %s, %s, %s, %s) RETURNING *""",
                      (uuid.uuid4(), usuario_id, seguranca.hash_token(token), pasta,
                       datetime.now(timezone.utc) + timedelta(minutes=minutos), chave_id)).fetchone()
    return linha, token


def do_usuario(c, envio_id, usuario_id) -> dict | None:
    try:
        uuid.UUID(str(envio_id))
    except ValueError:
        return None
    return c.execute("SELECT * FROM envios_celular WHERE id = %s AND usuario_id = %s", (str(envio_id), usuario_id)).fetchone()


def por_token(c, token: str, *, travar: bool = False) -> dict | None:
    """Sessão aberta e dentro do prazo, com o dono ativo e a chave de API que a abriu (se foi uma) ainda válida; senão None
    (sem dizer por quê)."""
    linha = c.execute("""SELECT e.*, u.papel, u.ativo, u.nome, k.escopos AS chave_escopos,
                                (k.id IS NULL OR (k.revogada_em IS NULL AND (k.expira_em IS NULL OR k.expira_em > now()))) AS chave_valida
                           FROM envios_celular e JOIN usuarios u ON u.id = e.usuario_id LEFT JOIN chaves_api k ON k.id = e.chave_id
                          WHERE e.token_hash = %s""" + (" FOR UPDATE OF e" if travar else ""),
                      (seguranca.hash_token(token[:200]),)).fetchone()
    if linha is None or linha["encerrado_em"] is not None or linha["expira_em"] <= datetime.now(timezone.utc) or not linha["ativo"] \
            or not linha["chave_valida"]:
        return None
    return linha


def conferir_cota(envio: dict, tamanho: int, limite_bytes: int, quantidade: int = 1) -> None:
    if envio["envios"] + quantidade > MAX_ENVIOS:
        raise ErroEnvio(429, "limite_envios", f"Esta sessão já recebeu {MAX_ENVIOS} envios. Abra outra no computador.")
    if envio["bytes"] + tamanho > limite_bytes:
        raise ErroEnvio(413, "limite_envios", "Esta sessão chegou ao limite de tamanho. Abra outra no computador.")


def registrar(c, envio: dict, documento_id, tamanho: int, imagens: int) -> None:
    c.execute("UPDATE envios_celular SET envios = envios + 1, bytes = bytes + %s WHERE id = %s", (tamanho, envio["id"]))
    c.execute("INSERT INTO envio_celular_documentos (envio_id, documento_id, imagens) VALUES (%s, %s, %s)",
              (envio["id"], documento_id, imagens))


def encerrar(c, envio_id) -> None:
    c.execute("UPDATE envios_celular SET encerrado_em = now() WHERE id = %s AND encerrado_em IS NULL", (envio_id,))


def qr_svg(url: str) -> str:
    """QR Code (correção de erro M) como data URI SVG, desenhado no servidor sem serviço externo."""
    return segno.make(url, error="m", micro=False).svg_data_uri(scale=6, border=3, dark="#111111", light="#ffffff")


def publico(c, envio: dict) -> dict:
    agora = datetime.now(timezone.utc)
    estado = "encerrado" if envio["encerrado_em"] else "expirado" if envio["expira_em"] <= agora else "aberto"
    recebidos = c.execute("""SELECT x.documento_id, x.imagens, x.criado_em, d.nome, d.excluido_em FROM envio_celular_documentos x
                               JOIN documentos d ON d.id = x.documento_id WHERE x.envio_id = %s ORDER BY x.criado_em""",
                          (envio["id"],)).fetchall()
    return {"id": str(envio["id"]), "estado": estado, "pasta": envio["pasta"], "criado_em": envio["criado_em"].isoformat(),
            "expira_em": envio["expira_em"].isoformat(), "envios": envio["envios"], "max_envios": MAX_ENVIOS,
            "recebidos": [{"documento_id": str(r["documento_id"]), "nome": r["nome"], "imagens": r["imagens"],
                           "criado_em": r["criado_em"].isoformat(), "excluido": r["excluido_em"] is not None} for r in recebidos]}
