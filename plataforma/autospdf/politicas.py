"""Políticas obrigatórias do escritório, na entrada e na saída (AUT-03, ADR 55).

O contrato público do Stirling (núcleo MIT: `usePoliciesEnabled`, `policyRunStore`, categorias ingestion/security/
compliance) descreve regras do servidor que rodam sozinhas sobre os arquivos, para todos. Aqui elas são definidas pela
administração, valem para todas as contas e são aplicadas no servidor, em todos os caminhos de entrada (envio pela tela
ou pela API, conversões, celular, Nextcloud, Google Drive e Microsoft) e de saída externa (link público e envio ao
Nextcloud, ao Google Drive e ao OneDrive). Downloads de quem já tem acesso não mudam.

PDF assinado nunca é alterado por política: a marca d'água de saída não é aplicada nele, e a auditoria registra isso.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import inspecao

CHAVE = "politicas"
MAX_TEXTO = 120
PADRAO = {
    "entrada_verificar_tarjas": False,       # toda entrada ganha uma verificação de tarjas na fila
    "entrada_recusar_javascript": False,     # PDF com JavaScript não entra
    "saida_exigir_verificacao": False,       # só sai versão verificada "sem indícios"
    "saida_marca_dagua": False,              # a cópia que sai leva marca d'água de texto
    "saida_marca_dagua_texto": "Cópia controlada · {data}",
}
DESCRICOES = {
    "entrada_verificar_tarjas": "Verificar tarjas de todo arquivo que entra",
    "entrada_recusar_javascript": "Recusar PDF com JavaScript na entrada",
    "saida_exigir_verificacao": "Só deixar sair versão verificada “sem indícios”",
    "saida_marca_dagua": "Marca d'água na cópia que sai",
}


class ViolacaoPolitica(Exception):
    def __init__(self, politica: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.politica, self.mensagem = politica, mensagem


def ler(c) -> dict:
    linha = c.execute("SELECT valor FROM configuracoes WHERE chave = %s", (CHAVE,)).fetchone()
    valores = dict(PADRAO)
    if linha:
        valores.update({k: v for k, v in linha["valor"].items() if k in PADRAO and isinstance(v, type(PADRAO[k]))})
    return valores


def gravar(c, novos: dict, admin_id) -> tuple[dict, dict]:
    antes = ler(c)
    depois = dict(antes)
    for k, v in novos.items():
        if k in PADRAO and v is not None:
            depois[k] = v
    texto = depois["saida_marca_dagua_texto"].strip()
    if depois["saida_marca_dagua"] and not texto:
        raise ValueError("Escreva o texto da marca d'água ou desligue a marca d'água de saída.")
    depois["saida_marca_dagua_texto"] = texto[:MAX_TEXTO]
    c.execute("""INSERT INTO configuracoes (chave, valor, atualizado_por, atualizado_em) VALUES (%s, %s, %s, now())
                 ON CONFLICT (chave) DO UPDATE SET valor = EXCLUDED.valor, atualizado_por = EXCLUDED.atualizado_por,
                                                   atualizado_em = now()""", (CHAVE, json.dumps(depois), admin_id))
    return antes, depois


def conferir_entrada(pol: dict, dados) -> None:
    """Regras de conteúdo da entrada, antes de gravar (`dados`: bytes ou arquivo de acesso direto). Falha fechada: o que não dá para conferir não entra."""
    if not pol["entrada_recusar_javascript"]:
        return
    try:
        scripts, _ = inspecao.varrer_javascript(dados)
    except Exception:  # noqa: BLE001 - arquivo que o leitor não entende não passa por uma regra obrigatória
        raise ViolacaoPolitica("entrada_recusar_javascript",
                               "A política do escritório exige conferir JavaScript na entrada, e este PDF não pôde ser conferido.") from None
    if scripts:
        raise ViolacaoPolitica("entrada_recusar_javascript",
                               f"A política do escritório não aceita PDF com JavaScript ({len(scripts)} script(s) encontrado(s)). "
                               "Remova os scripts antes de enviar (há a ferramenta “JavaScript do PDF” para isso).")


def texto_marca(pol: dict, fuso: str = "America/Sao_Paulo") -> str:
    try:
        agora = datetime.now(ZoneInfo(fuso))
    except Exception:  # noqa: BLE001 - imagem sem base de fusos: usa o horário de Brasília fixo
        agora = datetime.now(timezone(timedelta(hours=-3)))
    hoje = agora.strftime("%d/%m/%Y")
    return pol["saida_marca_dagua_texto"].replace("{data}", hoje)


def publico(pol: dict) -> dict:
    return {**pol, "descricoes": DESCRICOES}
