"""A segunda chave da consulta às fontes oficiais (ADR 92): subir o serviço não basta, a administração também a liga na tela."""
from __future__ import annotations

import json

CHAVE = "consultas_oficiais"


def ligada(c) -> bool:
    linha = c.execute("SELECT valor FROM configuracoes WHERE chave = %s", (CHAVE,)).fetchone()
    return bool(linha and linha["valor"].get("internet") is True)


def configurar(c, internet: bool, usuario_id) -> bool:
    """Grava e devolve como estava antes."""
    antes = ligada(c)
    c.execute("""INSERT INTO configuracoes (chave, valor, atualizado_por, atualizado_em) VALUES (%s, %s, %s, now())
                 ON CONFLICT (chave) DO UPDATE SET valor = EXCLUDED.valor, atualizado_por = EXCLUDED.atualizado_por, atualizado_em = now()""",
              (CHAVE, json.dumps({"internet": internet}), usuario_id))
    return antes
