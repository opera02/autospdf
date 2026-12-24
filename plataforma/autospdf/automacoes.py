"""Automações: sequências salvas de operações de PDF, executadas como um único trabalho (AUT-01), por lote (PRO-02)
ou ao enviar um PDF a uma pasta monitorada (AUT-02).

Regras:
- só entram operações automatizáveis, de uma entrada, que devolvem PDF; assinaturas nunca (exigem ato do usuário);
- uma operação que devolve vários arquivos (dividir) só pode ser o último passo;
- os parâmetros de cada passo são validados pelo catálogo na criação e de novo na execução;
- parâmetros sigilosos (termos de tarja, senhas) ficam selados no chaveiro, com contexto próprio de cada passo, e
  nunca voltam na listagem;
- a automação é do dono; outra pessoa recebe 404, como em qualquer objeto;
- a pasta monitorada só processa PDF com assinatura digital depois do aceite de riscos do dono, dado na tela (ADR 90).
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from . import catalogo, riscos, servicos

MAX_PASSOS = 10
MASCARA = "••••"
_PROIBIDAS = {"executar_automacao", "remover_assinatura_digital", "gravar_comentarios"}  # exigem decisão a cada documento


class ErroAutomacao(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int = 422) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem, self.status = codigo, mensagem, status


def operacoes_permitidas() -> list[str]:
    return [o.id for o in catalogo.OPERACOES.values() if _permitida(o)]


def _permitida(op: catalogo.Operacao) -> bool:
    return (op.automatizavel and op.saida == "pdf" and op.entradas_max == 1 and op.id not in _PROIBIDAS
            and "web" in op.canais and "mcp" in op.canais)


def validar_passos(passos: Any) -> list[dict]:
    """Normaliza os passos. Destino e confirmação de PDF assinado são da execução inteira, não de cada passo."""
    if not isinstance(passos, list) or not 1 <= len(passos) <= MAX_PASSOS:
        raise ErroAutomacao("passos_invalidos", f"Informe de 1 a {MAX_PASSOS} passos.")
    saida = []
    for i, passo in enumerate(passos, 1):
        if not isinstance(passo, dict) or set(passo) - {"operacao", "parametros"}:
            raise ErroAutomacao("passos_invalidos", f"Passo {i}: use os campos “operacao” e “parametros”.")
        op = catalogo.OPERACOES.get(str(passo.get("operacao")))
        if op is None or not _permitida(op):
            raise ErroAutomacao("operacao_nao_automatizavel",
                                f"Passo {i}: esta operação não pode fazer parte de uma automação (assinaturas, comparações, "
                                "verificações e exportações ficam de fora).")
        bruto = dict(passo.get("parametros") or {})
        bruto.pop("destino", None)
        bruto.pop("confirmar_alteracao_assinado", None)
        try:
            params = catalogo.validar_parametros(op, bruto)
        except catalogo.ParametroInvalido as e:
            raise ErroAutomacao("parametro_invalido", f"Passo {i} ({op.nome}): {e.mensagem}") from None
        if op.gera_varios and (op.gera_varios == "sempre" or params.get(op.gera_varios)) and i != len(passos):
            raise ErroAutomacao("passo_fora_de_ordem", f"Passo {i}: “{op.nome}” gera vários arquivos e só pode ser o último passo.")
        params.pop("destino", None)
        params.pop("confirmar_alteracao_assinado", None)
        saida.append({"operacao": op.id, "parametros": params})
    return saida


def _contexto(aid: uuid.UUID | str, i: int, nome: str) -> str:
    return f"automacao:{aid}:{i}:{nome}"


def selar(chaveiro, aid: uuid.UUID, passos: list[dict]) -> list[dict]:
    selados = []
    for i, passo in enumerate(passos):
        params = dict(passo["parametros"])
        for nome in catalogo.sigilosos(catalogo.OPERACOES[passo["operacao"]]):
            if params.get(nome) not in (None, ""):
                params[nome] = chaveiro.selar(json.dumps(params[nome], ensure_ascii=False), _contexto(aid, i, nome))
        selados.append({"operacao": passo["operacao"], "parametros": params})
    return selados


def abrir(chaveiro, aid: uuid.UUID, passos: list[dict]) -> list[dict]:
    abertos = []
    for i, passo in enumerate(passos):
        params = dict(passo["parametros"])
        for nome in catalogo.sigilosos(catalogo.OPERACOES[passo["operacao"]]):
            if params.get(nome) not in (None, ""):
                params[nome] = json.loads(chaveiro.abrir(params[nome], _contexto(aid, i, nome)))
        abertos.append({"operacao": passo["operacao"], "parametros": params})
    return abertos


def publico(r: dict) -> dict:
    passos = []
    for passo in r["passos"]:
        op = catalogo.OPERACOES.get(passo["operacao"])
        params = dict(passo["parametros"])
        for nome in catalogo.sigilosos(op) if op else ():
            if params.get(nome) not in (None, ""):
                params[nome] = MASCARA
        passos.append({"operacao": passo["operacao"], "nome": op.nome if op else passo["operacao"], "parametros": params})
    return {"id": str(r["id"]), "nome": r["nome"], "passos": passos, "pasta_monitorada": r["pasta_monitorada"],
            "destino": r["destino"], "ativa": r["ativa"], "execucoes": r["execucoes"], "processar_assinados": processa_assinados(r),
            "criado_em": r["criado_em"].isoformat(), "atualizado_em": r["atualizado_em"].isoformat()}


def _pasta(pasta: str | None) -> str | None:
    if pasta is None or str(pasta).strip() == "":
        return None
    return servicos.pasta_segura(pasta)


def processa_assinados(r: dict) -> bool:
    """O aceite vale enquanto o texto dos riscos for o que a pessoa leu."""
    return r["pasta_monitorada"] is not None and r["aceite_assinados"] == riscos.RISCOS["pasta_pdf_assinado"].aceite


def _aceite_assinados(pasta: str | None, pedido: bool, aceite: str, canal: str) -> str | None:
    if not pedido:
        return None
    if pasta is None:
        raise ErroAutomacao("sem_pasta_monitorada", "Escolha a pasta monitorada antes de aceitar o processamento de PDFs assinados.")
    return riscos.exigir("pasta_pdf_assinado", aceite, permitido=True, canal=canal).aceite


def criar(c, chaveiro, dono_id: uuid.UUID, nome: str, passos: Any, pasta: str | None, destino: str, *, processar_assinados: bool,
          aceite: str, canal: str) -> dict:
    normalizados = validar_passos(passos)
    aceito = _aceite_assinados(_pasta(pasta), processar_assinados, aceite, canal)
    aid = uuid.uuid4()
    servicos.guardar_pasta(c, dono_id, _pasta(pasta))
    try:
        return c.execute(
            """INSERT INTO automacoes (id, dono_id, nome, passos, pasta_monitorada, destino, aceite_assinados)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
            (aid, dono_id, nome.strip(), json.dumps(selar(chaveiro, aid, normalizados), ensure_ascii=False), _pasta(pasta), destino, aceito),
        ).fetchone()
    except Exception as e:  # noqa: BLE001
        if "automacoes_pasta_unica" in str(e):
            raise ErroAutomacao("pasta_ja_monitorada", "Outra automação sua já monitora esta pasta.", 409) from None
        raise


def do_usuario(c, dono_id: uuid.UUID, aid: str, travar: bool = False) -> dict | None:
    try:
        aid_ = uuid.UUID(str(aid))
    except ValueError:
        return None
    return c.execute(
        "SELECT * FROM automacoes WHERE id = %s AND dono_id = %s AND removido_em IS NULL" + (" FOR UPDATE" if travar else ""),
        (aid_, dono_id),
    ).fetchone()


def atualizar(c, chaveiro, r: dict, *, nome: str | None, passos: Any, pasta: Any, destino: str | None, ativa: bool | None,
              mudar_pasta: bool, processar_assinados: bool | None, aceite: str, canal: str) -> dict:
    """`processar_assinados` nulo mantém o que já valia, menos quando a pasta muda: o aceite foi dado para a pasta anterior."""
    destino_pasta = _pasta(pasta) if mudar_pasta else r["pasta_monitorada"]
    if processa_assinados(r) and destino_pasta == r["pasta_monitorada"] and processar_assinados is not False:
        aceito = r["aceite_assinados"]
    else:
        aceito = _aceite_assinados(destino_pasta, bool(processar_assinados), aceite, canal)
    novos_passos = json.dumps(selar(chaveiro, r["id"], validar_passos(passos)), ensure_ascii=False) if passos is not None else None
    if mudar_pasta:
        servicos.guardar_pasta(c, r["dono_id"], _pasta(pasta))
    try:
        return c.execute(
            """UPDATE automacoes SET nome = coalesce(%s, nome), passos = coalesce(%s::jsonb, passos),
                      pasta_monitorada = CASE WHEN %s THEN %s ELSE pasta_monitorada END,
                      destino = coalesce(%s, destino), ativa = coalesce(%s, ativa), aceite_assinados = %s, atualizado_em = now()
                WHERE id = %s RETURNING *""",
            (nome.strip() if nome else None, novos_passos, mudar_pasta, destino_pasta, destino, ativa, aceito, r["id"]),
        ).fetchone()
    except Exception as e:  # noqa: BLE001
        if "automacoes_pasta_unica" in str(e):
            raise ErroAutomacao("pasta_ja_monitorada", "Outra automação sua já monitora esta pasta.", 409) from None
        raise


def da_pasta(c, dono_id: uuid.UUID, pasta: str) -> dict | None:
    return c.execute(
        "SELECT * FROM automacoes WHERE dono_id = %s AND pasta_monitorada = %s AND ativa AND removido_em IS NULL",
        (dono_id, pasta),
    ).fetchone()
