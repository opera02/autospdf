"""Pedidos de assinatura a várias pessoas (SIG-04, ADR 53).

O dono escolhe as pessoas e a ordem. Uma por vez assina com o próprio certificado: a assinatura é acrescentada de forma
incremental (as anteriores continuam íntegras, o que a conferência do trabalho de assinatura confirma) e vira uma
versão nova do documento, base da pessoa seguinte. Quem está na vez pode recusar (encerra o pedido); o dono pode
cancelar. Nada é enviado para fora: quem precisa assinar vê o pedido na própria tela. Mensagem e motivo de recusa ficam
selados pelo chaveiro; a auditoria registra quem e quando, nunca os textos.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from . import autorizacao

MAX_SIGNATARIOS = 10
MAX_MENSAGEM = 1000
ROTULO_ESTADO = {"aberto": "Em andamento", "concluido": "Concluído", "recusado": "Recusado", "cancelado": "Cancelado"}
ROTULO_SIGNATARIO = {"aguardando": "Aguardando a vez", "pendente": "Na vez de assinar", "assinado": "Assinou", "recusado": "Recusou"}


class ErroPedido(Exception):
    def __init__(self, status: int, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.status, self.codigo, self.mensagem = status, codigo, mensagem


def criar(c, chaveiro, *, documento_id, versao_id, criado_por, signatarios: list[uuid.UUID], mensagem: str,
          prazo_dias: int | None) -> uuid.UUID:
    pid = uuid.uuid4()
    selada = chaveiro.selar(mensagem, f"pedido_assinatura:{pid}:mensagem") if mensagem else None
    prazo = datetime.now(timezone.utc) + timedelta(days=prazo_dias) if prazo_dias else None
    c.execute("""INSERT INTO pedidos_assinatura (id, documento_id, versao_inicial_id, versao_atual_id, criado_por, mensagem_selada, prazo)
                 VALUES (%s, %s, %s, %s, %s, %s, %s)""", (pid, documento_id, versao_id, versao_id, criado_por, selada, prazo))
    for ordem, u in enumerate(signatarios, 1):
        c.execute("INSERT INTO pedido_signatarios (pedido_id, ordem, usuario_id, estado) VALUES (%s, %s, %s, %s)",
                  (pid, ordem, u, "pendente" if ordem == 1 else "aguardando"))
    return pid


def obter(c, pedido_id, *, travar: bool = False) -> dict | None:
    try:
        uuid.UUID(str(pedido_id))
    except ValueError:
        return None
    return c.execute("SELECT * FROM pedidos_assinatura WHERE id = %s" + (" FOR UPDATE" if travar else ""), (str(pedido_id),)).fetchone()


def signatarios(c, pedido_id) -> list[dict]:
    return c.execute("""SELECT s.*, u.nome FROM pedido_signatarios s JOIN usuarios u ON u.id = s.usuario_id
                         WHERE s.pedido_id = %s ORDER BY s.ordem""", (pedido_id,)).fetchall()


def participa(c, pedido: dict, usuario_id) -> bool:
    if pedido["criado_por"] == usuario_id:
        return True
    return c.execute("SELECT 1 FROM pedido_signatarios WHERE pedido_id = %s AND usuario_id = %s", (pedido["id"], usuario_id)).fetchone() is not None


def na_vez(c, pedido_id) -> dict | None:
    return c.execute("SELECT * FROM pedido_signatarios WHERE pedido_id = %s AND estado = 'pendente'", (pedido_id,)).fetchone()


def conferir_vez(c, pedido_id, usuario_id, versao_id, *, travar: bool = True) -> dict:
    """O pedido está aberto, é a vez de `usuario_id` e a base é a versão atual do pedido (ninguém assinou no meio)."""
    pedido = obter(c, pedido_id, travar=travar)
    if pedido is None:
        raise ErroPedido(404, "pedido_inexistente", "Pedido de assinatura inexistente.")
    if pedido["estado"] != "aberto":
        raise ErroPedido(409, "pedido_encerrado", f"Este pedido de assinatura já foi encerrado ({ROTULO_ESTADO[pedido['estado']].lower()}).")
    vez = na_vez(c, pedido["id"])
    if vez is None or vez["usuario_id"] != usuario_id:
        raise ErroPedido(409, "fora_da_vez", "Ainda não é a sua vez de assinar este documento (ou você já assinou).")
    if str(pedido["versao_atual_id"]) != str(versao_id):
        raise ErroPedido(409, "pedido_mudou", "O documento do pedido mudou enquanto a assinatura era preparada. Nada foi gravado; tente de novo.")
    return pedido


def registrar_assinatura(c, pedido: dict, usuario_id, versao_id, trabalho_id) -> str:
    """Marca a assinatura, passa a vez e devolve o novo estado do pedido."""
    c.execute("""UPDATE pedido_signatarios SET estado = 'assinado', versao_id = %s, trabalho_id = %s, atualizado_em = now()
                  WHERE pedido_id = %s AND usuario_id = %s""", (versao_id, trabalho_id, pedido["id"], usuario_id))
    proximo = c.execute("""SELECT ordem FROM pedido_signatarios WHERE pedido_id = %s AND estado = 'aguardando'
                            ORDER BY ordem LIMIT 1""", (pedido["id"],)).fetchone()
    if proximo:
        c.execute("UPDATE pedido_signatarios SET estado = 'pendente', atualizado_em = now() WHERE pedido_id = %s AND ordem = %s",
                  (pedido["id"], proximo["ordem"]))
        c.execute("UPDATE pedidos_assinatura SET versao_atual_id = %s WHERE id = %s", (versao_id, pedido["id"]))
        return "aberto"
    c.execute("UPDATE pedidos_assinatura SET versao_atual_id = %s, estado = 'concluido', encerrado_em = now() WHERE id = %s",
              (versao_id, pedido["id"]))
    return "concluido"


def recusar(c, chaveiro, pedido: dict, usuario_id, motivo: str) -> None:
    selado = chaveiro.selar(motivo, f"pedido_assinatura:{pedido['id']}:recusa") if motivo else None
    c.execute("""UPDATE pedido_signatarios SET estado = 'recusado', recusa_selada = %s, atualizado_em = now()
                  WHERE pedido_id = %s AND usuario_id = %s""", (selado, pedido["id"], usuario_id))
    c.execute("UPDATE pedidos_assinatura SET estado = 'recusado', encerrado_em = now() WHERE id = %s", (pedido["id"],))


def cancelar(c, pedido_id) -> None:
    c.execute("UPDATE pedidos_assinatura SET estado = 'cancelado', encerrado_em = now() WHERE id = %s AND estado = 'aberto'", (pedido_id,))


def cancelar_do_documento(c, documento_id) -> None:
    c.execute("UPDATE pedidos_assinatura SET estado = 'cancelado', encerrado_em = now() WHERE documento_id = %s AND estado = 'aberto'",
              (documento_id,))


def listar(c, usuario_id, *, tipo: str = "todos", documento_id=None) -> list[dict]:
    cond, params = [], {"u": usuario_id}
    if tipo == "enviados":
        cond.append("p.criado_por = %(u)s")
    elif tipo == "recebidos":
        cond.append("EXISTS (SELECT 1 FROM pedido_signatarios s WHERE s.pedido_id = p.id AND s.usuario_id = %(u)s)")
    else:
        cond.append("(p.criado_por = %(u)s OR EXISTS (SELECT 1 FROM pedido_signatarios s WHERE s.pedido_id = p.id AND s.usuario_id = %(u)s))")
    if documento_id is not None:
        cond.append("p.documento_id = %(d)s")
        params["d"] = documento_id
    return c.execute(f"""SELECT p.*, d.nome AS documento_nome, d.excluido_em AS documento_excluido_em, u.nome AS criador_nome
                           FROM pedidos_assinatura p JOIN documentos d ON d.id = p.documento_id JOIN usuarios u ON u.id = p.criado_por
                          WHERE {' AND '.join(cond)} ORDER BY p.criado_em DESC LIMIT 200""", params).fetchall()


def _ve_o_documento(c, p: dict, usuario_id) -> bool:
    """Quem pediu e quem assina podem ter perdido o acesso ao arquivo depois do pedido."""
    return c.execute(f"SELECT 1 FROM documentos d WHERE d.id = %(d)s AND {autorizacao.PODE_LER}",
                     {"d": p["documento_id"], "u": usuario_id}).fetchone() is not None


def publico(c, chaveiro, p: dict, usuario_id) -> dict:
    """Sem acesso ao arquivo, a pessoa continua vendo que participou do pedido, mas não o nome atual nem a mensagem."""
    sigs = signatarios(c, p["id"])
    vez = next((s for s in sigs if s["estado"] == "pendente"), None)
    agora = datetime.now(timezone.utc)
    ve = p["criado_por"] == usuario_id or _ve_o_documento(c, p, usuario_id)
    mensagem = chaveiro.abrir(p["mensagem_selada"], f"pedido_assinatura:{p['id']}:mensagem") if p["mensagem_selada"] and ve else ""
    itens = []
    for s in sigs:
        item = {"ordem": s["ordem"], "usuario_id": str(s["usuario_id"]), "nome": s["nome"], "estado": s["estado"],
                "rotulo": ROTULO_SIGNATARIO[s["estado"]], "atualizado_em": s["atualizado_em"].isoformat(),
                "versao_id": str(s["versao_id"]) if s["versao_id"] else None}
        if s["recusa_selada"] and (p["criado_por"] == usuario_id or s["usuario_id"] == usuario_id):
            item["motivo_recusa"] = chaveiro.abrir(s["recusa_selada"], f"pedido_assinatura:{p['id']}:recusa")
        itens.append(item)
    return {"id": str(p["id"]), "documento_id": str(p["documento_id"]), "documento_nome": p.get("documento_nome") if ve else None,
            "documento_excluido": bool(p.get("documento_excluido_em")), "criado_por": str(p["criado_por"]),
            "criador_nome": p.get("criador_nome"), "sou_criador": p["criado_por"] == usuario_id,
            "estado": p["estado"], "rotulo": ROTULO_ESTADO[p["estado"]], "mensagem": mensagem,
            "criado_em": p["criado_em"].isoformat(), "encerrado_em": p["encerrado_em"].isoformat() if p["encerrado_em"] else None,
            "prazo": p["prazo"].isoformat() if p["prazo"] else None,
            "atrasado": bool(p["estado"] == "aberto" and p["prazo"] and p["prazo"] < agora),
            "versao_inicial_id": str(p["versao_inicial_id"]), "versao_atual_id": str(p["versao_atual_id"]),
            "minha_vez": bool(p["estado"] == "aberto" and vez is not None and vez["usuario_id"] == usuario_id),
            "assinaturas": sum(1 for s in sigs if s["estado"] == "assinado"), "signatarios": itens}
