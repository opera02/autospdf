"""Conexões de cada usuário com o Google Drive e o Microsoft (OneDrive e SharePoint).

Fluxo de autorização: `iniciar` grava o estado (só o hash), o verificador PKCE selado e o hash de um segredo do navegador,
que vai num cookie próprio; `concluir` consome o estado uma única vez, confere o navegador, troca o código e guarda os
tokens selados pelo chaveiro. `executar` entrega um cliente da API com token válido: renova antes de vencer e, se o
provedor recusar o token, renova uma vez e repete. Se o provedor recusar a renovação, a conexão fica marcada para ser
refeita. Ver ADR 46 em docs/arquitetura.md.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Callable, TypeVar

from . import contas
from .adaptadores import nuvem
from .adaptadores.nuvem import ErroNuvem

PROVEDORES = {"google": "Google Drive", "microsoft": "OneDrive e SharePoint"}
VALIDADE_FLUXO = timedelta(minutes=10)
MARGEM_TOKEN = timedelta(seconds=90)
T = TypeVar("T")


def _hash(valor: str) -> str:
    return hashlib.sha256(valor.encode()).hexdigest()


def _contexto(provedor: str, usuario_id, tipo: str) -> str:
    return f"nuvem:{provedor}:{usuario_id}:{tipo}"


def habilitado(config, provedor: str) -> bool:
    return bool(getattr(config, f"{provedor}_client_id", "") and getattr(config, f"{provedor}_client_secret", ""))


def exportar_ligado(config, provedor: str) -> bool:
    return habilitado(config, provedor) and bool(getattr(config, f"{provedor}_exportar", False))


def redirect_uri(config, provedor: str) -> str:
    return f"{config.url_publica}/api/v1/integracoes/{provedor}/retorno"


def oauth(config, provedor: str, transporte) -> nuvem.OAuth:
    return nuvem.OAuth(provedor, getattr(config, f"{provedor}_client_id"), getattr(config, f"{provedor}_client_secret"),
                       locatario=config.microsoft_locatario, timeout_s=config.nuvem_timeout_s, transporte=transporte)


def cliente(config, provedor: str, acesso: str, transporte):
    if provedor == "google":
        return nuvem.Google(acesso, transporte=transporte, timeout_s=config.nuvem_timeout_s)
    extras = tuple(d for d in (config.microsoft_dominios or "").split(",") if d.strip())
    return nuvem.Microsoft(acesso, transporte=transporte, timeout_s=config.nuvem_timeout_s,
                           dominios=nuvem.DOMINIOS_MICROSOFT + extras)


def estado_conexao(linha: dict | None, config, provedor: str) -> dict:
    hab = habilitado(config, provedor)
    conectado = hab and linha is not None
    escopos = frozenset((linha or {}).get("escopos", "").split())
    return {"id": provedor, "nome": PROVEDORES[provedor], "habilitado": hab, "conectado": conectado,
            "conta": linha["conta"] if conectado else None,
            "reconectar": bool(conectado and linha["invalida_em"]),
            "exportar": bool(conectado and exportar_ligado(config, provedor) and nuvem.escrita_concedida(provedor, escopos))}


# ------------------------------------------------------------------ fluxo de autorização
def iniciar(c, chaveiro, config, transporte, provedor: str, usuario_id) -> tuple[str, str]:
    """Devolve a URL de autorização do provedor e o segredo do navegador (para o cookie do fluxo)."""
    estado = secrets.token_urlsafe(32)
    verificador = secrets.token_urlsafe(48)
    desafio = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode()
    navegador = secrets.token_urlsafe(32)
    eh = _hash(estado)
    c.execute("DELETE FROM autorizacoes_nuvem WHERE expira_em < now() OR (usuario_id = %s AND provedor = %s)", (usuario_id, provedor))
    c.execute("""INSERT INTO autorizacoes_nuvem (estado_hash, usuario_id, provedor, navegador_hash, verificador_selado, expira_em)
                 VALUES (%s, %s, %s, %s, %s, %s)""",
              (eh, usuario_id, provedor, _hash(navegador), chaveiro.selar(verificador, f"oauth:{eh}"),
               datetime.now(timezone.utc) + VALIDADE_FLUXO))
    escopos = nuvem.OAuth.escopos(provedor, exportar_ligado(config, provedor))
    return oauth(config, provedor, transporte).url_autorizacao(estado, desafio, redirect_uri(config, provedor), escopos), navegador


def consumir(c, provedor: str, estado: str | None) -> dict | None:
    """Usa o estado (uma vez só) e devolve o fluxo, se ainda valia. A linha fica, com outra chave, até `concluir` ou
    `abandonar`: encerrar os acessos da conta a apaga, e assim a conexão em andamento não chega a ser gravada."""
    if not estado or len(estado) > 200:
        return None
    em_uso = "em-uso:" + secrets.token_urlsafe(32)
    lin = c.execute("""UPDATE autorizacoes_nuvem SET estado_hash = %s, expira_em = %s
                        WHERE estado_hash = %s AND provedor = %s AND expira_em > now() RETURNING *""",
                    (em_uso, datetime.now(timezone.utc) + VALIDADE_FLUXO, _hash(estado), provedor)).fetchone()
    return None if lin is None else {**lin, "estado_hash": _hash(estado), "em_uso": em_uso}


def abandonar(c, fluxo: dict) -> bool:
    """Apaga o fluxo em uso. False: ele já não existe, porque a conta foi encerrada ou a pessoa começou outra conexão."""
    return c.execute("DELETE FROM autorizacoes_nuvem WHERE estado_hash = %s", (fluxo["em_uso"],)).rowcount == 1


def concluir(banco, chaveiro, config, transporte, provedor: str, fluxo: dict, navegador: str | None, codigo: str) -> tuple:
    """Troca o código pelos tokens e guarda a conexão. Devolve (usuario_id, conta)."""
    if not navegador or not hmac.compare_digest(_hash(navegador), fluxo["navegador_hash"]):
        raise ErroNuvem("navegador_diferente", "O retorno não veio do navegador que começou a conexão.")
    with banco.conexao() as c:
        u = c.execute("SELECT ativo FROM usuarios WHERE id = %s", (fluxo["usuario_id"],)).fetchone()
    if u is None or not u["ativo"]:
        raise ErroNuvem("estado_invalido", "Conta inativa.")
    verificador = chaveiro.abrir(fluxo["verificador_selado"], f"oauth:{fluxo['estado_hash']}")
    escopos = nuvem.OAuth.escopos(provedor, exportar_ligado(config, provedor))
    tokens = oauth(config, provedor, transporte).trocar_codigo(codigo, verificador, redirect_uri(config, provedor), escopos)
    if not nuvem.leitura_concedida(provedor, tokens.escopos):
        raise ErroNuvem("escopo_insuficiente", "A permissão de leitura dos arquivos não foi concedida.")
    if not tokens.refresh:
        raise ErroNuvem("falha_nuvem", "O provedor não devolveu a autorização duradoura (refresh token).")
    with cliente(config, provedor, tokens.acesso, transporte) as api:
        conta = api.conta()
    uid = fluxo["usuario_id"]
    with banco.conexao() as c:
        contas.travar(c, uid)   # a conversa com o provedor demorou: a conta ainda está ativa e a conexão ainda é esperada?
        u = c.execute("SELECT ativo FROM usuarios WHERE id = %s", (uid,)).fetchone()
        if not abandonar(c, fluxo) or u is None or not u["ativo"]:
            raise ErroNuvem("estado_invalido", "A conexão foi cancelada enquanto era feita.")
        c.execute("""INSERT INTO conexoes_nuvem (usuario_id, provedor, conta, escopos, refresh_selado, acesso_selado, acesso_expira_em)
                     VALUES (%s, %s, %s, %s, %s, %s, %s)
                     ON CONFLICT (usuario_id, provedor) DO UPDATE SET conta = EXCLUDED.conta, escopos = EXCLUDED.escopos,
                         refresh_selado = EXCLUDED.refresh_selado, acesso_selado = EXCLUDED.acesso_selado,
                         acesso_expira_em = EXCLUDED.acesso_expira_em, criado_em = now(), renovado_em = NULL, invalida_em = NULL""",
                  (uid, provedor, conta, " ".join(sorted(tokens.escopos)),
                   chaveiro.selar(tokens.refresh, _contexto(provedor, uid, "refresh")),
                   chaveiro.selar(tokens.acesso, _contexto(provedor, uid, "acesso")),
                   datetime.now(timezone.utc) + timedelta(seconds=tokens.expira_s)))
    return uid, conta


def desconectar(banco, chaveiro, config, transporte, provedor: str, usuario_id) -> bool:
    with banco.conexao() as c:
        lin = c.execute("DELETE FROM conexoes_nuvem WHERE usuario_id = %s AND provedor = %s RETURNING *", (usuario_id, provedor)).fetchone()
    if lin is None:
        return False
    if habilitado(config, provedor):
        try:
            oauth(config, provedor, transporte).revogar(chaveiro.abrir(lin["refresh_selado"], _contexto(provedor, usuario_id, "refresh")))
        except Exception:  # noqa: BLE001 — a conexão já foi apagada; revogar é melhor esforço
            pass
    return True


# ------------------------------------------------------------------ uso da API
def _escopos_renovacao(provedor: str, lin: dict) -> list[str]:
    concedidos = lin["escopos"].split()
    return sorted({*concedidos, "offline_access"}) if provedor == "microsoft" else concedidos


def _renovar(banco, chaveiro, config, transporte, provedor: str, usuario_id, visto_em) -> str:
    """Renova o token de acesso sob trava da linha; se outra requisição já renovou, usa o token dela."""
    with banco.conexao() as c:
        lin = c.execute("SELECT * FROM conexoes_nuvem WHERE usuario_id = %s AND provedor = %s FOR UPDATE",
                        (usuario_id, provedor)).fetchone()
        if lin is None:
            raise ErroNuvem("nuvem_desconectada", "Conecte sua conta primeiro.")
        if lin["invalida_em"]:
            raise ErroNuvem("nuvem_reconectar", "A autorização expirou ou foi revogada. Conecte a conta de novo.")
        agora = datetime.now(timezone.utc)
        if lin["renovado_em"] != visto_em and lin["acesso_selado"] and lin["acesso_expira_em"] and lin["acesso_expira_em"] > agora + MARGEM_TOKEN:
            return chaveiro.abrir(lin["acesso_selado"], _contexto(provedor, usuario_id, "acesso"))
        refresh = chaveiro.abrir(lin["refresh_selado"], _contexto(provedor, usuario_id, "refresh"))
        try:
            t = oauth(config, provedor, transporte).renovar(refresh, _escopos_renovacao(provedor, lin))
        except ErroNuvem as e:
            if e.codigo == "nuvem_reconectar":
                c.execute("UPDATE conexoes_nuvem SET invalida_em = now(), acesso_selado = NULL WHERE usuario_id = %s AND provedor = %s",
                          (usuario_id, provedor))
                c.commit()
            raise
        novo_refresh = chaveiro.selar(t.refresh, _contexto(provedor, usuario_id, "refresh")) if t.refresh else lin["refresh_selado"]
        c.execute("""UPDATE conexoes_nuvem SET acesso_selado = %s, acesso_expira_em = %s, refresh_selado = %s, renovado_em = now()
                     WHERE usuario_id = %s AND provedor = %s""",
                  (chaveiro.selar(t.acesso, _contexto(provedor, usuario_id, "acesso")), agora + timedelta(seconds=t.expira_s),
                   novo_refresh, usuario_id, provedor))
        return t.acesso


def executar(banco, chaveiro, config, transporte, provedor: str, usuario_id, fn: Callable[[object], T]) -> T:
    if not habilitado(config, provedor):
        raise ErroNuvem("integracao_desativada", "Esta integração não está habilitada neste servidor.")
    with banco.conexao() as c:
        lin = c.execute("SELECT * FROM conexoes_nuvem WHERE usuario_id = %s AND provedor = %s", (usuario_id, provedor)).fetchone()
    if lin is None:
        raise ErroNuvem("nuvem_desconectada", f"Conecte sua conta do {PROVEDORES[provedor]} primeiro.")
    if lin["invalida_em"]:
        raise ErroNuvem("nuvem_reconectar", "A autorização expirou ou foi revogada. Conecte a conta de novo.")
    agora = datetime.now(timezone.utc)
    if lin["acesso_selado"] and lin["acesso_expira_em"] and lin["acesso_expira_em"] > agora + MARGEM_TOKEN:
        acesso = chaveiro.abrir(lin["acesso_selado"], _contexto(provedor, usuario_id, "acesso"))
    else:
        acesso = _renovar(banco, chaveiro, config, transporte, provedor, usuario_id, lin["renovado_em"])
    try:
        with cliente(config, provedor, acesso, transporte) as api:
            return fn(api)
    except ErroNuvem as e:
        if e.codigo != "nuvem_token":
            raise
    acesso = _renovar(banco, chaveiro, config, transporte, provedor, usuario_id, lin["renovado_em"])
    with cliente(config, provedor, acesso, transporte) as api:
        try:
            return fn(api)
        except ErroNuvem as e:
            if e.codigo == "nuvem_token":
                raise ErroNuvem("nuvem_reconectar", "O provedor recusou o acesso. Conecte a conta de novo.") from None
            raise


def escrita(banco, provedor: str, usuario_id) -> bool | None:
    """A conexão permite enviar arquivos? None quando não há conexão."""
    with banco.conexao() as c:
        lin = c.execute("SELECT escopos FROM conexoes_nuvem WHERE usuario_id = %s AND provedor = %s", (usuario_id, provedor)).fetchone()
    return None if lin is None else nuvem.escrita_concedida(provedor, frozenset(lin["escopos"].split()))
