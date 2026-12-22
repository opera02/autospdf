"""Manutenção: retenção da auditoria (REG-03) e limpeza dos resultados guardados de exportações e relatórios.

A poda da auditoria só remove o começo da trilha que já saiu por inteiro numa exportação e deixa uma âncora com o
hash do último registro removido, para a cadeia continuar verificável. A limpeza dos resultados apaga só os objetos
de trabalhos concluídos há mais tempo que o prazo; as versões dos documentos nunca são tocadas.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from autospdf import auditoria, manutencao, sinteticos

DIA = timedelta(days=1)


def _doc(u, nome, dados):
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def _exportar_tudo(admin) -> list[dict]:
    r = admin.get("/api/v1/auditoria/exportar")
    assert r.status_code == 200
    return [json.loads(x) for x in r.text.splitlines()]


def test_limpeza_dos_resultados_antigos_preserva_os_documentos(contas, executor, estado):
    ana = contas["ana"]
    a = _doc(ana, "Limpeza A.pdf", sinteticos.peticao())
    b = _doc(ana, "Limpeza B.pdf", sinteticos.anexo())
    _, cmp = ana.operar("comparar", [a["versao_atual"]["id"], b["versao_atual"]["id"]], executor)
    _, txt = ana.operar("pdf_para_texto", [a["versao_atual"]["id"]], executor)
    assert cmp["estado"] == "concluido" and txt["estado"] == "concluido", (cmp, txt)
    assert ana.get(f"/api/v1/trabalhos/{cmp['id']}/relatorio").status_code == 200
    assert ana.get(f"/api/v1/trabalhos/{txt['id']}/arquivo").status_code == 200
    with estado.banco.conexao() as c:
        blobs = [c.execute("SELECT resultado FROM trabalhos WHERE id = %s", (t["id"],)).fetchone()["resultado"] for t in (cmp, txt)]
    oids = [blobs[0]["_relatorio_blob"], blobs[1]["_arquivo_blob"]]

    # desligada ou dentro do prazo: nada sai
    assert manutencao.limpar_resultados(estado.banco, estado.arm, 0)["estado"] == "desligada"
    assert manutencao.limpar_resultados(estado.banco, estado.arm, 30)["trabalhos"] == 0
    assert ana.get(f"/api/v1/trabalhos/{txt['id']}/arquivo").status_code == 200

    r = manutencao.limpar_resultados(estado.banco, estado.arm, 30, agora=datetime.now(timezone.utc) + 31 * DIA)
    assert r["estado"] == "concluida" and r["trabalhos"] >= 2 and r["objetos"] >= 2 and r["bytes"] > 0
    with estado.banco.conexao() as c:
        assert c.execute("SELECT count(*) AS n FROM blobs WHERE id = ANY(%s::uuid[])", (oids,)).fetchone()["n"] == 0
        restantes = c.execute("SELECT count(*) AS n FROM trabalhos WHERE resultado ? '_arquivo_blob' OR resultado ? '_relatorio_blob'"
                              ).fetchone()["n"]
    assert restantes == 0
    for oid in oids:
        assert not estado.arm.existe(__import__("uuid").UUID(oid))

    # o trabalho continua na Atividade, marcado como expirado; baixar responde 410 com motivo claro
    t = ana.get(f"/api/v1/trabalhos/{txt['id']}").json()
    assert t["estado"] == "concluido" and t["resultado"]["expirado_em"] and t["resultado"]["arquivo"]["nome"]
    for url in (f"/api/v1/trabalhos/{txt['id']}/arquivo", f"/api/v1/trabalhos/{cmp['id']}/relatorio"):
        r = ana.get(url)
        assert r.status_code == 410 and r.json()["erro"]["codigo"] == "resultado_expirado", r.text
    # os documentos de origem ficam intactos
    assert ana.get(f"/api/v1/versoes/{a['versao_atual']['id']}/conteudo").content == sinteticos.peticao()
    assert ana.get(f"/api/v1/versoes/{b['versao_atual']['id']}/conteudo").content == sinteticos.anexo()
    # nada a limpar numa segunda passada
    assert manutencao.limpar_resultados(estado.banco, estado.arm, 30, agora=datetime.now(timezone.utc) + 31 * DIA)["trabalhos"] == 0


def test_retencao_da_auditoria_so_remove_o_que_ja_foi_exportado(admin, contas, estado):
    agora = datetime.now(timezone.utc)
    with estado.banco.conexao() as c:
        assert auditoria.podar(c, 0)["estado"] == "desligada"
        assert auditoria.podar(c, 365, agora=agora)["removidos"] == 0  # nada tem um ano

    exportados = _exportar_tudo(admin)  # a exportação concluída marca até onde a trilha está guardada fora
    ate = exportados[-1]["id"]
    for i in range(3):  # registros novos, ainda não exportados
        _doc(contas["ana"], f"Depois da exportação {i}.pdf", sinteticos.anexo())
    with estado.banco.conexao() as c:
        r = auditoria.podar(c, 365, agora=agora + 400 * DIA, canal="teste")
    assert r["estado"] == "concluida" and r["ate_id"] == ate and r["removidos"] >= len(exportados) - 1, r

    with estado.banco.conexao() as c:
        primeiro = c.execute("SELECT min(id) AS m FROM auditoria").fetchone()["m"]
        ancora = c.execute("SELECT * FROM auditoria_ancoras ORDER BY id DESC LIMIT 1").fetchone()
        v = auditoria.verificar_cadeia(c)
    assert primeiro == ate + 1  # o que não foi exportado continua, mesmo antigo
    assert ancora["ate_id"] == ate and ancora["hash"] == exportados[-1]["hash"]
    assert v["integra"] is True and v["ancora"]["ate_id"] == ate
    assert admin.get("/api/v1/auditoria/verificar").json()["integra"] is True

    # a nova exportação começa na âncora: o primeiro registro aponta para o hash do último removido
    novos = _exportar_tudo(admin)
    assert novos[0]["id"] == ate + 1 and novos[0]["hash_anterior"] == exportados[-1]["hash"]
    poda = [x for x in novos if x["acao"] == "auditoria.podar"]
    assert poda and poda[-1]["detalhe"]["ate_id"] == ate and poda[-1]["detalhe"]["removidos"] == r["removidos"]

    # a situação aparece para o administrador; a pessoa comum não vê
    s = admin.get("/api/v1/auditoria/retencao").json()
    assert s["ancora"]["ate_id"] == ate and s["exportado_ate"] >= novos[-1]["id"] and "dias" in s
    assert contas["ana"].get("/api/v1/auditoria/retencao").status_code in (403, 404)

    # a trilha continua somente inserção fora da poda
    with pytest.raises(Exception, match="somente inserção"):
        with estado.banco.conexao() as c:
            c.execute("DELETE FROM auditoria WHERE id = %s", (primeiro,))


def test_poda_recusa_cadeia_alterada(admin, estado):
    """Se alguém forjar um registro, a poda não apaga nada: a prova da alteração fica guardada."""
    _exportar_tudo(admin)

    class Desfazer(Exception):
        pass

    with pytest.raises(Desfazer):
        with estado.banco.conexao() as c:
            ultimo = c.execute("SELECT id, hash FROM auditoria ORDER BY id DESC LIMIT 1").fetchone()
            c.execute("""INSERT INTO auditoria (em, ator_tipo, canal, acao, resultado, detalhe, hash_anterior, hash)
                         VALUES (now(), 'sistema', 'teste', 'forjado', 'sucesso', '{}', %s, %s)""", (ultimo["hash"], "0" * 64))
            antes = c.execute("SELECT count(*) AS n FROM auditoria").fetchone()["n"]
            with pytest.raises(auditoria.CadeiaAlterada):
                auditoria.podar(c, 1, agora=datetime.now(timezone.utc) + 30 * DIA)
            assert c.execute("SELECT count(*) AS n FROM auditoria").fetchone()["n"] == antes
            raise Desfazer  # desfaz a transação: o registro forjado não fica no banco dos demais testes
    with estado.banco.conexao() as c:
        assert auditoria.verificar_cadeia(c)["integra"] is True


def test_cobertura_da_exportacao_nao_pula_buracos(admin, estado):
    """Só exportações que chegaram ao fim contam, e a cobertura precisa ser contínua desde o começo da trilha."""
    class Desfazer(Exception):
        pass

    with pytest.raises(Desfazer):
        with estado.banco.conexao() as c:
            antes = auditoria.limite_exportado(c)
            maximo = c.execute("SELECT max(id) AS m FROM auditoria").fetchone()["m"]
            auditoria.registrar_exportacao(c, de_id=maximo + 5, ate_id=maximo + 50, hash_ate="f" * 64, por=None)
            assert auditoria.limite_exportado(c) == antes  # começa depois de um buraco: não estende
            auditoria.registrar_exportacao(c, de_id=antes, ate_id=maximo + 5, hash_ate="e" * 64, por=None)
            assert auditoria.limite_exportado(c) == maximo + 50  # o buraco foi coberto: as duas se juntam
            raise Desfazer
