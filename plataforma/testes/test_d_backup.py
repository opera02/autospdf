"""Cópia de segurança e restauração em banco e diretório de dados NOVOS, com conferência por decifração."""

from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from autospdf import __main__ as cli
from autospdf import backup, db, sinteticos
from autospdf.armazenamento import Armazenamento, Chaveiro


def _novo_banco(url_banco: str) -> tuple[str, str, str]:
    nome = "autospdf_restaura_" + uuid.uuid4().hex[:8]
    atual = url_banco.split("?")[0].rsplit("/", 1)[1]
    base = url_banco.replace(f"/{atual}", "/postgres", 1)
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{nome}"')
    return url_banco.replace(f"/{atual}", f"/{nome}", 1), base, nome


def test_toda_tabela_entra_na_copia_ou_fica_de_fora_de_proposito(url_banco, estado):
    with psycopg.connect(url_banco) as c:
        tabelas = {r[0] for r in c.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()}
    assert tabelas == set(backup.TABELAS) | backup.FORA_DA_COPIA and not set(backup.TABELAS) & backup.FORA_DA_COPIA


def test_backup_e_restauracao_completa(url_banco, config, contas, tmp_path, monkeypatch, request):
    ana = contas["ana"]
    d = ana.enviar("Para backup.pdf", sinteticos.peticao()).json()
    # o titular do certificado do token A3 e quem ele autorizou também voltam (ADR 74)
    cert = uuid.uuid4()
    with psycopg.connect(url_banco) as c:
        c.execute("""INSERT INTO token_certificados (id, organizacao_id, titular_id, apelido, titular, emissor, numero_serie, valido_de,
                                                     valido_ate, sha256, algoritmo, certificado_der, confirmado_em, confirmado_via)
                     SELECT %s, organizacao_id, id, 'x', 'x', 'x', '1', now(), now() + interval '1 year', %s, 'RSA', '', now(), 'operador'
                       FROM usuarios WHERE id = %s""", (cert, cert.hex * 2, ana.id))
        c.execute("INSERT INTO token_autorizacoes (id, certificado_id, usuario_id, concedido_por) VALUES (%s, %s, %s, %s)",
                  (uuid.uuid4(), cert, contas["carla"].id, ana.id))

    def tirar():
        with psycopg.connect(url_banco) as c:
            c.execute("DELETE FROM token_certificados WHERE id = %s", (cert,))
    request.addfinalizer(tirar)

    # pela linha de comando, como o administrador faria no contêiner
    monkeypatch.setenv("AUTOSPDF_URL_BANCO", url_banco)
    monkeypatch.setenv("AUTOSPDF_DIR_DADOS", str(config.dir_dados))
    monkeypatch.setenv("AUTOSPDF_ARQUIVO_CHAVES", str(config.arquivo_chaves))
    copia = tmp_path / "copia"
    assert cli.main(["backup", "--destino", str(copia)]) == 0
    manifesto = json.loads((copia / "manifesto.json").read_text(encoding="utf-8"))
    assert manifesto["formato"] == "autospdf-backup/1" and manifesto["objetos"] >= 1 and manifesto["tabelas"]["documentos"] >= 1
    assert manifesto["tabelas"]["token_certificados"] >= 1 and manifesto["tabelas"]["token_autorizacoes"] >= 1
    # o chaveiro não entra: nem o arquivo nem o material das chaves mestras
    assert not any(nome.endswith(".json") for nome in manifesto["arquivos"])
    segredos = [v for v in json.loads(config.arquivo_chaves.read_text(encoding="utf-8")).get("chaves", {}).values() if isinstance(v, str)]
    conteudo = b"".join((copia / n).read_bytes() for n in manifesto["arquivos"])
    assert segredos and not any(s.encode() in conteudo for s in segredos)
    assert cli.main(["backup", "--destino", str(copia)]) == 2  # nunca sobrescreve uma cópia

    url2, base, nome = _novo_banco(url_banco)
    dados2 = tmp_path / "dados2"
    try:
        # instalação nova já iniciada (administrador inicial): exige a opção explícita
        db.migrar(url2)
        with psycopg.connect(url2, autocommit=True) as c:
            c.execute("INSERT INTO usuarios (id, email, nome, senha_hash, papel) VALUES (%s, 'x@teste.local', 'X', 'x', 'admin')",
                      (uuid.uuid4(),))
        with pytest.raises(backup.ErroBackup, match="limpar-instalacao-nova"):
            backup.restaurar(url2, dados2, copia)
        r = backup.restaurar(url2, dados2, copia, limpar_instalacao_nova=True)
        assert r["objetos_copiados"] == manifesto["objetos"]

        banco2 = db.Banco(url2)
        try:
            conf = backup.conferir_restauracao(banco2, Armazenamento(dados2, Chaveiro.carregar(config.arquivo_chaves)))
            assert conf["objetos_conferidos"] == manifesto["objetos"] and conf["auditoria"]["integra"] is True
            with banco2.conexao() as c:
                for t, n in manifesto["tabelas"].items():
                    assert c.execute(f"SELECT count(*) AS n FROM {t}").fetchone()["n"] == n, t
                v = c.execute("SELECT blob_id FROM versoes WHERE id = %s", (d["versao_atual"]["id"],)).fetchone()
                assert Armazenamento(dados2, Chaveiro.carregar(config.arquivo_chaves)).ler(c, v["blob_id"]) == sinteticos.peticao()
            # sem o chaveiro certo, nada se lê
            outro = tmp_path / "outro-chaveiro.json"
            Chaveiro.criar(outro)
            with pytest.raises(Exception):
                backup.conferir_restauracao(banco2, Armazenamento(dados2, Chaveiro.carregar(outro)))
        finally:
            banco2.fechar()

        # banco com documentos: recusa
        with pytest.raises(backup.ErroBackup, match="já tem dados"):
            backup.restaurar(url2, dados2, copia, limpar_instalacao_nova=True)
    finally:
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)')

    # cópia adulterada é recusada antes de tocar no banco
    alvo = next((copia / "banco").glob("documentos.csv"))
    alvo.write_bytes(alvo.read_bytes() + b"\n")
    with pytest.raises(backup.ErroBackup, match="alterado"):
        backup.conferir_copia(copia)


def test_restaura_copia_anterior_a_uma_coluna_nova(url_banco, config, contas, executor, estado, tmp_path):
    """Uma cópia feita antes da migração 011 (sem a coluna `papel` dos compartilhamentos) restaura pelas colunas do
    cabeçalho: a coluna nova recebe o valor que a migração daria (comentarista, e leitor nos links externos)."""
    import csv
    import io

    ana, bruno = contas["ana"], contas["bruno"]
    d = ana.enviar("Antes dos papéis.pdf", sinteticos.peticao()).json()
    assert ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos",
                    json={"tipo": "usuario", "alvo_id": bruno.id, "confirmar_sem_verificacao": True}).status_code == 201
    _, t = ana.operar("verificar_tarjas", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t
    assert ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "link"}).status_code == 201
    copia = tmp_path / "copia-antiga"
    backup.fazer_backup(url_banco, estado.arm.destino, copia)
    # simula a cópia antiga: tira a coluna `papel` e refaz o resumo dela no manifesto
    arq = copia / "banco" / "compartilhamentos.csv"
    linhas = list(csv.reader(io.StringIO(arq.read_text(encoding="utf-8"), newline="")))
    i = linhas[0].index("papel")
    saida = io.StringIO(newline="")
    csv.writer(saida, lineterminator="\n").writerows([ln[:i] + ln[i + 1:] for ln in linhas])
    arq.write_text(saida.getvalue(), encoding="utf-8", newline="")
    manifesto = json.loads((copia / "manifesto.json").read_text(encoding="utf-8"))
    manifesto["arquivos"]["banco/compartilhamentos.csv"] = backup._sha256(arq)
    (copia / "manifesto.json").write_text(json.dumps(manifesto), encoding="utf-8")

    url2, base, nome = _novo_banco(url_banco)
    try:
        backup.restaurar(url2, tmp_path / "dados-antiga", copia)
        with psycopg.connect(url2) as c:
            papeis = {r[0] for r in c.execute("SELECT papel FROM compartilhamentos WHERE tipo <> 'link'").fetchall()}
            papeis_link = {r[0] for r in c.execute("SELECT papel FROM compartilhamentos WHERE tipo = 'link'").fetchall()}
            n = c.execute("SELECT count(*) FROM compartilhamentos").fetchone()[0]
        assert n == manifesto["tabelas"]["compartilhamentos"] and papeis <= {"comentarista"} and papeis
        assert papeis_link == {"leitor"}
    finally:
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)')
