"""Senhas (Argon2id), tokens de sessão, chaves de API e links de compartilhamento."""

from __future__ import annotations

import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_ph = PasswordHasher()  # parâmetros padrão da biblioteca (Argon2id, RFC 9106)

ESCOPOS = {
    "arquivos:ler": "Listar e baixar arquivos autorizados",
    "arquivos:escrever": "Enviar arquivos e criar versões",
    "operacoes:executar": "Executar operações do catálogo",
    "compartilhar": "Criar e revogar compartilhamentos",
    "comentar": "Comentar e responder em arquivos autorizados",
    "admin": "Administração (somente contas de administrador)",
    "metricas": "Ler as métricas para o Prometheus, sem outro acesso (somente contas de administrador)",
}
ESCOPOS_DE_ADMINISTRACAO = frozenset({"admin", "metricas"})

SENHA_MINIMA = 12


def hash_senha(senha: str) -> str:
    if len(senha) < SENHA_MINIMA:
        raise ValueError(f"a senha precisa ter pelo menos {SENHA_MINIMA} caracteres")
    return _ph.hash(senha)


def conferir_senha(hash_: str | None, senha: str) -> bool:
    if not hash_:
        # Custo equivalente para não revelar se a conta existe.
        _ph.hash("tempo-constante-" + secrets.token_hex(4))
        return False
    try:
        return _ph.verify(hash_, senha)
    except (VerificationError, InvalidHashError):
        return False


def gerar_senha() -> str:
    return secrets.token_urlsafe(18)


def novo_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def nova_chave_api() -> tuple[str, str, str]:
    """Retorna (chave_completa, prefixo, hash_do_segredo). A chave completa é mostrada uma única vez."""
    prefixo = "apk_" + secrets.token_hex(6)
    segredo = secrets.token_urlsafe(32)
    return f"{prefixo}.{segredo}", prefixo, hash_token(segredo)


def separar_chave_api(chave: str) -> tuple[str, str] | None:
    if not chave.startswith("apk_") or "." not in chave:
        return None
    prefixo, segredo = chave.split(".", 1)
    return prefixo, segredo


def iguais(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())
