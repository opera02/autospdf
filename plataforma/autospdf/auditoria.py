"""Auditoria somente-inserção com encadeamento de hashes.

Registra quem, quando, canal, ação, ID opaco do objeto e resultado. Não registra textos de
PDF, nomes de arquivos, senhas, tokens nem o campo covered_text do verificador de tarjas.
A tabela tem gatilho que proíbe UPDATE/DELETE/TRUNCATE; o encadeamento de hashes permite
detectar inserções forjadas ou remoções feitas por fora da aplicação.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

_TRAVA = 727_272_002
_PROIBIDAS = {"senha", "password", "token", "segredo", "covered_text", "texto", "nome", "nome_arquivo", "arquivo", "caminho", "path", "email"}
GENESIS = "0" * 64


def _limpar(detalhe: dict[str, Any] | None) -> dict[str, Any]:
    limpo: dict[str, Any] = {}
    for k, v in (detalhe or {}).items():
        if k.lower() in _PROIBIDAS:
            continue
        if isinstance(v, str) and len(v) > 200:
            v = v[:200]
        if isinstance(v, (str, int, float, bool)) or v is None:
            limpo[k] = v
        elif isinstance(v, list) and all(isinstance(i, (str, int, float, bool)) for i in v):
            limpo[k] = v[:50]
    return limpo


def _digest(anterior: str, campos: dict[str, Any]) -> str:
    canonico = json.dumps(campos, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256((anterior + "|" + canonico).encode("utf-8")).hexdigest()


def de(conexao, p, acao: str, objeto_tipo: str | None = None, objeto_id: uuid.UUID | str | None = None, resultado: str = "sucesso",
       detalhe: dict[str, Any] | None = None, canal: str | None = None) -> None:
    """Registra em nome de quem fez (um Principal, ou None para quem não se identificou), com a chave de API usada, se foi uma."""
    registrar(conexao, acao=acao, resultado=resultado, canal=canal or (p.canal if p else "web"), ator_tipo=p.ator_tipo if p else "anonimo",
              ator_id=p.usuario_id if p else None, objeto_tipo=objeto_tipo, objeto_id=objeto_id,
              detalhe={**(detalhe or {}), **({"chave": str(p.chave_id)} if p and p.chave_id else {})})


def registrar(
    conexao,
    *,
    acao: str,
    resultado: str,
    canal: str,
    ator_tipo: str,
    ator_id: uuid.UUID | str | None = None,
    objeto_tipo: str | None = None,
    objeto_id: uuid.UUID | str | None = None,
    detalhe: dict[str, Any] | None = None,
) -> None:
    conexao.execute("SELECT pg_advisory_xact_lock(%s)", (_TRAVA,))
    ultimo = conexao.execute("SELECT hash FROM auditoria ORDER BY id DESC LIMIT 1").fetchone()
    anterior = ultimo["hash"] if ultimo else GENESIS
    em = datetime.now(timezone.utc)
    campos = {
        "em": em.isoformat(),
        "ator_tipo": ator_tipo,
        "ator_id": str(ator_id) if ator_id else None,
        "canal": canal,
        "acao": acao,
        "objeto_tipo": objeto_tipo,
        "objeto_id": str(objeto_id) if objeto_id else None,
        "resultado": resultado,
        "detalhe": _limpar(detalhe),
    }
    conexao.execute(
        """INSERT INTO auditoria (em, ator_tipo, ator_id, canal, acao, objeto_tipo, objeto_id, resultado, detalhe, hash_anterior, hash)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (em, ator_tipo, campos["ator_id"], canal, acao, objeto_tipo, campos["objeto_id"], resultado,
         json.dumps(campos["detalhe"]), anterior, _digest(anterior, campos)),
    )


class CadeiaAlterada(Exception):
    """A cadeia de hashes não confere: nada é removido, para preservar a prova da alteração."""


def ancora(conexao) -> dict | None:
    """Última poda da retenção: até que registro a trilha foi removida e o hash dele."""
    return conexao.execute("SELECT ate_id, hash, removidos, em FROM auditoria_ancoras ORDER BY id DESC LIMIT 1").fetchone()


def verificar_cadeia(conexao, ate_id: int | None = None) -> dict[str, Any]:
    """Recalcula a cadeia desde a âncora da última poda (ou desde o início). Retorna
    {'integra': bool, 'registros': n, 'primeira_falha': id|None, 'ancora': {...}|None}."""
    anc = ancora(conexao)
    anterior = anc["hash"] if anc else GENESIS
    n = 0
    falha = None
    sql, params = "SELECT * FROM auditoria WHERE id > %s ORDER BY id", [anc["ate_id"] if anc else 0]
    if ate_id is not None:
        sql, params = "SELECT * FROM auditoria WHERE id > %s AND id <= %s ORDER BY id", params + [ate_id]
    for r in conexao.execute(sql, params).fetchall():
        campos = {
            "em": r["em"].astimezone(timezone.utc).isoformat(),
            "ator_tipo": r["ator_tipo"],
            "ator_id": str(r["ator_id"]) if r["ator_id"] else None,
            "canal": r["canal"],
            "acao": r["acao"],
            "objeto_tipo": r["objeto_tipo"],
            "objeto_id": r["objeto_id"],
            "resultado": r["resultado"],
            "detalhe": r["detalhe"],
        }
        if r["hash_anterior"] != anterior or r["hash"] != _digest(anterior, campos):
            falha = r["id"]
            break
        anterior = r["hash"]
        n += 1
    publica = {"ate_id": anc["ate_id"], "removidos": anc["removidos"], "em": anc["em"].isoformat()} if anc else None
    return {"integra": falha is None, "registros": n, "primeira_falha": falha, "ancora": publica}


def registrar_exportacao(conexao, *, de_id: int, ate_id: int, hash_ate: str, por: uuid.UUID | str | None) -> None:
    """Exportação que chegou ao fim: o trecho (de_id, ate_id] está guardado fora da plataforma."""
    if ate_id > de_id:
        conexao.execute("INSERT INTO auditoria_exportacoes (de_id, ate_id, hash_ate, por) VALUES (%s, %s, %s, %s)",
                        (de_id, ate_id, hash_ate, por))


def limite_exportado(conexao) -> int:
    """Último registro coberto, sem buracos, pelas exportações concluídas, a contar do começo da trilha que resta."""
    anc = ancora(conexao)
    limite = anc["ate_id"] if anc else 0
    trechos = conexao.execute("SELECT de_id, ate_id FROM auditoria_exportacoes WHERE ate_id > %s ORDER BY de_id",
                              (limite,)).fetchall()
    for tr in trechos:  # ordenados pelo início: um trecho que começa depois do limite deixa um buraco
        if tr["de_id"] > limite:
            break
        limite = max(limite, tr["ate_id"])
    return limite


def podar(conexao, dias: int, *, agora: datetime | None = None, canal: str = "sistema",
          ator_tipo: str = "sistema", ator_id: uuid.UUID | str | None = None) -> dict[str, Any]:
    """Retenção: remove os registros com mais de `dias` dias que já saíram inteiros numa exportação concluída.
    Remove sempre um começo contínuo da trilha, confere a cadeia antes e deixa a âncora e um registro da poda."""
    if dias <= 0:
        return {"estado": "desligada", "removidos": 0}
    conexao.execute("SELECT pg_advisory_xact_lock(%s)", (_TRAVA,))
    v = verificar_cadeia(conexao)
    if not v["integra"]:
        raise CadeiaAlterada(f"a cadeia da auditoria não confere no registro {v['primeira_falha']}; nada foi removido")
    anc = ancora(conexao)
    inicio = anc["ate_id"] if anc else 0
    corte = (agora or datetime.now(timezone.utc)) - timedelta(days=dias)
    novo = conexao.execute("SELECT min(id) AS m FROM auditoria WHERE id > %s AND em >= %s", (inicio, corte)).fetchone()["m"]
    ultimo = conexao.execute("SELECT max(id) AS m FROM auditoria").fetchone()["m"] or 0
    por_idade = (novo - 1) if novo is not None else ultimo
    ate = min(por_idade, limite_exportado(conexao))
    if ate <= inicio:
        return {"estado": "nada_a_remover", "removidos": 0, "ate_id": inicio}
    h = conexao.execute("SELECT hash FROM auditoria WHERE id = %s", (ate,)).fetchone()["hash"]
    conexao.execute("SET LOCAL autospdf.poda_auditoria = 'sim'")
    try:
        n = conexao.execute("DELETE FROM auditoria WHERE id > %s AND id <= %s", (inicio, ate)).rowcount
    finally:
        conexao.execute("SET LOCAL autospdf.poda_auditoria = 'nao'")
    conexao.execute("INSERT INTO auditoria_ancoras (ate_id, hash, removidos) VALUES (%s, %s, %s)", (ate, h, n))
    registrar(conexao, acao="auditoria.podar", resultado="sucesso", canal=canal, ator_tipo=ator_tipo, ator_id=ator_id,
              objeto_tipo="auditoria", detalhe={"ate_id": ate, "removidos": n, "dias": dias, "hash_ancora": h})
    return {"estado": "concluida", "removidos": n, "ate_id": ate}
