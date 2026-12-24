"""Manutenção periódica: limpeza dos resultados guardados e retenção da auditoria.

- Resultados: exportações (Word, imagens, texto...) e relatórios (comparação, assinaturas) ficam guardados cifrados
  para quem pediu baixar depois. Passado o prazo (AUTOSPDF_RETENCAO_RESULTADOS_DIAS, padrão 30; 0 desliga), o objeto
  é apagado e o trabalho fica marcado como expirado. Versões de documentos nunca são apagadas aqui.
- Envios em partes abandonados (ADR 79): as partes que chegaram são apagadas.
- Auditoria: com AUTOSPDF_RETENCAO_AUDITORIA_DIAS > 0 (padrão 0, guarda tudo), os registros mais antigos que o prazo
  e que já saíram inteiros numa exportação concluída são removidos, com âncora (ver auditoria.podar).

Roda no trabalhador a cada poucas horas; com várias réplicas, uma trava do banco faz só uma trabalhar por vez.
`autospdf manutencao` roda uma vez (para agendar por fora).
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone

from . import auditoria, envios, icp_guarda, notificacoes, transferencias

log = logging.getLogger("autospdf.manutencao")

_TRAVA = 727_272_010
INTERVALO_S = 6 * 3600
_CHAVES = ("_arquivo_blob", "_relatorio_blob")


def limpar_resultados(banco, arm, dias: int, *, agora: datetime | None = None, lote: int = 200) -> dict:
    """Apaga os objetos de resultados de trabalhos concluídos há mais de `dias` dias."""
    if dias <= 0:
        return {"estado": "desligada", "trabalhos": 0, "objetos": 0, "bytes": 0}
    corte = (agora or datetime.now(timezone.utc)) - timedelta(days=dias)
    total = {"estado": "concluida", "trabalhos": 0, "objetos": 0, "bytes": 0}
    while True:
        apagar: list[uuid.UUID] = []
        with banco.conexao() as c:
            if not c.execute("SELECT pg_try_advisory_xact_lock(%s) AS ok", (_TRAVA,)).fetchone()["ok"]:
                return {**total, "estado": "ocupada"}
            rs = c.execute(
                """SELECT id, resultado FROM trabalhos
                    WHERE estado = 'concluido' AND concluido_em < %s AND (resultado ? '_arquivo_blob' OR resultado ? '_relatorio_blob')
                    ORDER BY concluido_em LIMIT %s FOR UPDATE SKIP LOCKED""", (corte, lote)).fetchall()
            if not rs:
                break
            nbytes = 0
            for t in rs:
                c.execute("""UPDATE trabalhos SET resultado = (resultado - '_arquivo_blob' - '_relatorio_blob')
                                    || jsonb_build_object('expirado_em', now()) WHERE id = %s""", (t["id"],))
                for chave in _CHAVES:
                    oid = (t["resultado"] or {}).get(chave)
                    if not oid:
                        continue
                    # só objetos que nenhuma versão de documento usa (os resultados nunca são versões; é só uma garantia)
                    r = c.execute("""DELETE FROM blobs b WHERE b.id = %s AND NOT EXISTS (SELECT 1 FROM versoes v WHERE v.blob_id = b.id)
                                     RETURNING tamanho, prefixo, destino""", (oid,)).fetchone()
                    if r:
                        apagar.append((uuid.UUID(oid), r["prefixo"], r["destino"]))
                        nbytes += r["tamanho"]
            auditoria.registrar(c, acao="manutencao.limpar_resultados", resultado="sucesso", canal="sistema", ator_tipo="sistema",
                                detalhe={"trabalhos": len(rs), "objetos": len(apagar), "bytes": nbytes, "dias": dias})
        for oid, prefixo, destino in apagar:  # depois do commit: se o arquivo ficar, é só um órfão cifrado, nunca uma referência quebrada
            arm.remover_arquivo(oid, prefixo, destino)
        total["trabalhos"] += len(rs)
        total["objetos"] += len(apagar)
        total["bytes"] += nbytes
        if len(rs) < lote:
            break
    return total


def aplicar_retencao_auditoria(banco, dias: int, *, agora: datetime | None = None) -> dict:
    with banco.conexao() as c:
        try:
            return auditoria.podar(c, dias, agora=agora)
        except auditoria.CadeiaAlterada as e:
            log.error("retenção da auditoria suspensa: %s", e)
            return {"estado": "recusada", "removidos": 0, "motivo": str(e)}


def executar(banco, arm, config, *, agora: datetime | None = None) -> dict:
    with banco.conexao() as c:
        lcrs = icp_guarda.limpar_vencidas(c)
    notificacoes.varrer(banco, config)
    return {
        "lcrs": lcrs,
        "envios": envios.limpar_abandonados(banco, arm),
        "transferencias": transferencias.limpar(banco),
        "notificacoes": notificacoes.limpar(banco),
        "resultados": limpar_resultados(banco, arm, config.retencao_resultados_dias, agora=agora),
        "auditoria": aplicar_retencao_auditoria(banco, config.retencao_auditoria_dias, agora=agora),
    }


def iniciar(banco, arm, config, parar: threading.Event, intervalo_s: int = INTERVALO_S, atraso_s: int = 300) -> threading.Thread:
    """Laço em segundo plano: primeira passada alguns minutos depois de subir, depois a cada `intervalo_s`."""
    def laco() -> None:
        espera = atraso_s
        while not parar.wait(espera):
            try:
                r = executar(banco, arm, config)
                log.info("manutenção: %s", r)
            except Exception:
                log.exception("falha na manutenção periódica")
            espera = intervalo_s

    th = threading.Thread(target=laco, name="manutencao", daemon=True)
    th.start()
    return th
