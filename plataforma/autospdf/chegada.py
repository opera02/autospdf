"""O que acontece com todo arquivo que entra numa pasta, venha de um pedido ou da fila: a verificação que a política da instalação exige
(AUT-03) e a automação da pasta (AUT-02)."""

from __future__ import annotations

import dataclasses

from . import auditoria, automacoes, catalogo, politicas, trabalhos
from .autorizacao import Principal


def politica(c, config, chaveiro, p: Principal, v: dict) -> None:
    """Toda entrada ganha a verificação de tarjas na fila, se a política estiver ligada."""
    if not politicas.ler(c)["entrada_verificar_tarjas"] or config.pdfcraft_modo == "desligado":
        return
    # A verificação é da instalação, não do pedido: não depende do que a credencial de envio pode ler nem de ela continuar ativa.
    da_politica = dataclasses.replace(p, tipo="sistema", escopos=frozenset({"arquivos:ler", "operacoes:executar"}), chave_id=None)
    t, _ = trabalhos.pedir(c, config, chaveiro, da_politica, catalogo.OPERACOES["verificar_tarjas"], {}, [v["id"]])
    auditoria.de(c, p, "politica.verificar_entrada", "versao", v["id"], detalhe={"trabalho": str(t["id"])})


def disparar_pasta(c, config, chaveiro, p: Principal, d: dict, v: dict) -> dict | None:
    """Pasta monitorada: a automação ativa do dono para esta pasta roda sobre o arquivo recém-chegado. Antes, a política da entrada,
    que vale para todas as credenciais."""
    politica(c, config, chaveiro, p, v)
    a = automacoes.da_pasta(c, p.usuario_id, d["pasta"])
    if a is None:
        return None
    base = {"id": str(a["id"]), "nome": a["nome"]}
    if v["assinado"]:
        auditoria.de(c, p, "automacao.disparar", "automacao", a["id"], "negado", detalhe={"motivo": "pdf_assinado", "documento": str(d["id"])})
        return {**base, "estado": "nao_executada",
                "motivo": "O arquivo tem assinatura digital; execute a automação manualmente, confirmando a alteração."}
    if "operacoes:executar" not in p.escopos:
        return {**base, "estado": "nao_executada", "motivo": "Esta credencial não tem permissão para executar operações."}
    # A automação da pasta foi criada pelo dono: age sobre o arquivo recém-enviado com o que ela precisa, mesmo que a
    # credencial de envio não leia arquivos.
    do_dono = dataclasses.replace(p, escopos=p.escopos | {"arquivos:ler", "arquivos:escrever"})
    try:
        t, _ = trabalhos.pedir(c, config, chaveiro, do_dono, catalogo.OPERACOES["executar_automacao"], {"automacao": str(a["id"]), "destino": a["destino"]},
                               [v["id"]])
    except trabalhos.ErroTrabalho as ex:   # fila cheia: o arquivo entra do mesmo jeito
        return {**base, "estado": "nao_executada", "motivo": ex.mensagem}
    auditoria.de(c, p, "automacao.disparar", "automacao", a["id"], detalhe={"documento": str(d["id"]), "trabalho": str(t["id"])})
    return {**base, "estado": "enfileirada", "trabalho_id": str(t["id"])}
