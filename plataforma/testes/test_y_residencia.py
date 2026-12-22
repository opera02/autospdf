"""Residência dos dados por organização (ARM-05, ADR 63).

A instalação declara destinos nomeados (disco ou S3 com região, balde e prefixo) num arquivo próprio, com os segredos em
arquivos à parte. Cada organização grava os objetos no destino dela, sempre cifrados antes de sair do servidor; cada
objeto guarda onde está e é lido de lá. A mudança de destino leva os objetos já cifrados, confere cada um decifrando no
destino novo e pode ser repetida até o fim. Os servidores do conjunto (ADR 60) conferem os destinos em uso, e a cópia de
segurança e a restauração percorrem todos eles. O S3 aqui é simulado (testes/s3_simulado.py)."""

from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from autospdf import __main__ as cli
from autospdf import backup, db, servidores, sinteticos
from autospdf.adaptadores.s3 import ClienteS3, ConfigS3
from autospdf.armazenamento import (PADRAO, Armazenamento, Chaveiro, DestinoIndisponivel, DestinoLocal, DestinoS3, ErroDestinos,
                                    ErroIntegridade, carregar_destinos, mover_organizacao, prefixo_da_organizacao, rel_objeto)
from conftest import Usuario
from s3_simulado import S3Simulado, resolver_publico


def _criar_cliente(s3: S3Simulado):
    """O cliente S3 de verdade (assinatura, limites, erros), falando com o S3 simulado."""
    return lambda cfg: ClienteS3(cfg, transporte=s3.transporte(), resolver=resolver_publico, espera=lambda s: None)


def _destino_s3(s3: S3Simulado, prefixo: str) -> DestinoS3:
    cfg = ConfigS3(endpoint="https://s3.sa-east-1.teste.local", balde=s3.balde, regiao=s3.regiao, chave_acesso=s3.chave,
                   segredo=s3.segredo, estilo_caminho="sim")
    return DestinoS3(_criar_cliente(s3)(cfg), prefixo)


def _org(banco, nome: str, destino: str = PADRAO) -> uuid.UUID:
    with banco.conexao() as c:
        return c.execute("INSERT INTO organizacoes (id, nome, destino) VALUES (gen_random_uuid(), %s, %s) RETURNING id",
                         (nome, destino)).fetchone()["id"]


def _destino_de(banco, oid) -> str:
    with banco.conexao() as c:
        return c.execute("SELECT destino FROM blobs WHERE id = %s", (oid,)).fetchone()["destino"]


def _arquivos(pasta) -> list[str]:
    return sorted(p.relative_to(pasta).as_posix() for p in pasta.rglob("*") if p.is_file()) if pasta.exists() else []


@pytest.fixture
def destinos(banco_vazio, tmp_path):
    """Padrão no disco, "sp" num balde S3 (sa-east-1) e "frio" noutro disco."""
    url, banco = banco_vazio
    s3 = S3Simulado(balde="balde-sp", regiao="sa-east-1")
    ch = Chaveiro.criar(tmp_path / "chaves.json")
    arm = Armazenamento(DestinoLocal(tmp_path / "padrao"), ch, {"sp": _destino_s3(s3, "escritorio-sp/"),
                                                                "frio": DestinoLocal(tmp_path / "frio")})
    return url, banco, arm, s3, ch


# ------------------------------------------------------------------ arquivo de destinos
def test_arquivo_de_destinos_confere_nomes_tipos_e_segredos(tmp_path):
    s3 = S3Simulado(balde="balde-sp", regiao="sa-east-1")
    segredo = tmp_path / "s3_segredo.txt"
    segredo.write_text(s3.segredo + "\n", encoding="utf-8")
    sp = {"tipo": "s3", "endpoint": "https://s3.sa-east-1.teste.local/", "regiao": "sa-east-1", "balde": "balde-sp",
          "prefixo": "escritorio-sp", "chave_acesso": s3.chave, "segredo_arquivo": str(segredo), "estilo_caminho": "sim",
          "descricao": "Clientes de São Paulo"}

    def arquivo(conteudo) -> str:
        arq = tmp_path / f"destinos-{uuid.uuid4().hex[:6]}.json"
        arq.write_text(json.dumps(conteudo), encoding="utf-8")
        return str(arq)

    ds = carregar_destinos(arquivo({"destinos": {"sp": sp, "arquivo-frio": {"tipo": "local", "diretorio": str(tmp_path / "frio")}}}),
                           criar_cliente=_criar_cliente(s3))
    assert set(ds) == {"sp", "arquivo-frio"}
    assert isinstance(ds["sp"], DestinoS3) and ds["sp"].prefixo == "escritorio-sp/" and ds["sp"].cliente.cfg.segredo == s3.segredo
    assert isinstance(ds["arquivo-frio"], DestinoLocal)
    assert carregar_destinos("") == {}

    # a descrição publicada no registro do conjunto e na administração não leva segredo nem chave de acesso
    arm = Armazenamento(DestinoLocal(tmp_path / "padrao"), Chaveiro.criar(tmp_path / "chaves.json"), ds)
    desc = arm.descrever()
    assert desc["tipo"] == "local" and desc["destinos"]["sp"] == {"tipo": "s3", "endpoint": "https://s3.sa-east-1.teste.local",
                                                                  "balde": "balde-sp", "prefixo": "escritorio-sp/", "regiao": "sa-east-1"}
    assert s3.segredo not in json.dumps(desc) and s3.chave not in json.dumps(desc)
    with pytest.raises(DestinoIndisponivel):
        arm.no_destino("lua")

    ruins = [
        ({"destinos": []}, '"destinos"'),
        ({"destinos": {"Maiusculo": {"tipo": "local", "diretorio": str(tmp_path)}}}, "nome de destino inválido"),
        ({"destinos": {"padrao": {"tipo": "local", "diretorio": str(tmp_path)}}}, "reservado"),
        ({"destinos": {"x": {"tipo": "ftp"}}}, "tipo deve ser local ou s3"),
        ({"destinos": {"x": {"tipo": "local", "diretorio": "relativo/dados"}}}, "caminho absoluto"),
        ({"destinos": {"x": {**sp, "segredo": "escrito-no-json"}}}, "segredo_arquivo"),
        ({"destinos": {"x": {**sp, "senha": "?"}}}, "campos desconhecidos: senha"),
        ({"destinos": {"x": {**sp, "segredo_arquivo": str(tmp_path / "nao-existe.txt")}}}, "não foi possível ler segredo_arquivo"),
        ({"destinos": {"x": {**sp, "segredo_arquivo": "relativo.txt"}}}, "caminho absoluto"),
        ({"destinos": {"x": {**sp, "balde": "Balde_Invalido"}}}, "destino x: nome de balde inválido"),
        ({"destinos": {"x": {**sp, "prefixo": "../fora/"}}}, "destino x: prefixo do S3 inválido"),
    ]
    for conteudo, motivo in ruins:
        with pytest.raises(ErroDestinos, match=motivo):
            carregar_destinos(arquivo(conteudo), criar_cliente=_criar_cliente(s3))
    with pytest.raises(ErroDestinos, match="ilegível"):
        carregar_destinos(str(tmp_path / "nao-existe.json"))


# ------------------------------------------------------------------ gravação e leitura
def test_cada_organizacao_grava_no_seu_destino_e_cada_objeto_e_lido_de_onde_esta(destinos, tmp_path):
    _, banco, arm, s3, ch = destinos
    sp = _org(banco, "Escritório SP", "sp")
    claro = b"%PDF-1.7 peticao sintetica de Sao Paulo " * 40
    with banco.conexao() as c:
        a = arm.gravar(c, claro, sp)
        p = arm.gravar(c, b"%PDF-1.7 da organizacao principal")
    chave = "escritorio-sp/" + prefixo_da_organizacao(sp, False) + rel_objeto(a.id)
    assert set(s3.objetos) == {chave}                                    # só no balde da organização
    assert b"peticao sintetica" not in s3.objetos[chave] and not s3.objetos[chave].startswith(b"%PDF")   # cifrado antes de sair
    assert _arquivos(tmp_path / "padrao") == [rel_objeto(p.id)] and _arquivos(tmp_path / "frio") == []
    assert (_destino_de(banco, a.id), _destino_de(banco, p.id)) == ("sp", PADRAO)
    with banco.conexao() as c:
        assert arm.ler(c, a.id) == claro
        assert arm.existe(a.id, prefixo_da_organizacao(sp, False), "sp") and not arm.existe(a.id, prefixo_da_organizacao(sp, False))

    # a organização muda de destino: os novos vão para o disco frio; os antigos seguem legíveis no S3
    with banco.conexao() as c:
        c.execute("UPDATE organizacoes SET destino = 'frio' WHERE id = %s", (sp,))
        b = arm.gravar(c, b"%PDF-1.7 depois da mudanca", sp)
        assert arm.ler(c, a.id) == claro
    assert _destino_de(banco, b.id) == "frio" and set(s3.objetos) == {chave}
    assert _arquivos(tmp_path / "frio") == [prefixo_da_organizacao(sp, False) + rel_objeto(b.id)]

    # servidor sem o destino da organização: não grava nem lê de outro lugar (falha fechada)
    sem_frio = Armazenamento(arm.destino, ch, {"sp": arm.destinos["sp"]})
    antes = _arquivos(tmp_path / "padrao")
    with banco.conexao() as c, pytest.raises(DestinoIndisponivel, match="frio"):
        sem_frio.gravar(c, b"%PDF-1.7 nao pode cair no padrao", sp)
    with banco.conexao() as c, pytest.raises(DestinoIndisponivel):
        sem_frio.ler(c, b.id)
    assert _arquivos(tmp_path / "padrao") == antes
    with banco.conexao() as c:
        assert c.execute("SELECT count(*) AS n FROM blobs WHERE organizacao_id = %s", (sp,)).fetchone()["n"] == 2

    # apagar remove do destino onde o objeto está
    assert arm.remover_arquivo(b.id, prefixo_da_organizacao(sp, False), "frio") and _arquivos(tmp_path / "frio") == []


def test_mudanca_de_destino_confere_cada_objeto_e_pode_ser_repetida(destinos, tmp_path):
    _, banco, arm, s3, ch = destinos
    sp, outra = _org(banco, "Escritório SP", "sp"), _org(banco, "Outra", "sp")
    prefixo = prefixo_da_organizacao(sp, False)
    with banco.conexao() as c:
        conteudo = {arm.gravar(c, f"%PDF-1.7 documento {i}".encode(), sp).id: f"%PDF-1.7 documento {i}".encode() for i in range(3)}
        ids = sorted(conteudo)   # a mudança percorre os objetos nesta ordem
        da_outra = arm.gravar(c, b"%PDF-1.7 de outra organizacao", outra).id

    # objeto alterado na origem: a mudança para nele, não deixa cópia no destino novo e o banco segue apontando para a origem
    chave0 = "escritorio-sp/" + prefixo + rel_objeto(ids[0])
    original = s3.objetos[chave0]
    s3.objetos[chave0] = original[:-1] + bytes([original[-1] ^ 1])
    with pytest.raises(ErroIntegridade):
        mover_organizacao(banco, arm, sp, "frio")
    assert _destino_de(banco, ids[0]) == "sp" and _arquivos(tmp_path / "frio") == []
    s3.objetos[chave0] = original

    r = mover_organizacao(banco, arm, sp, "frio")
    assert r == {"objetos": 3, "movidos": 3, "ausentes": 0, "origens_removidas": 3}
    assert {_destino_de(banco, i) for i in ids} == {"frio"} and _destino_de(banco, da_outra) == "sp"
    assert set(s3.objetos) == {"escritorio-sp/" + prefixo_da_organizacao(outra, False) + rel_objeto(da_outra)}   # a outra fica
    assert _arquivos(tmp_path / "frio") == sorted(prefixo + rel_objeto(i) for i in ids)
    with banco.conexao() as c:
        assert all(arm.ler(c, i) == conteudo[i] for i in ids)
    assert mover_organizacao(banco, arm, sp, "frio")["objetos"] == 0          # repetir não refaz nada

    # de volta ao S3 guardando a origem; objeto que sumiu da origem é contado, não inventado
    (tmp_path / "frio" / prefixo / rel_objeto(ids[1])).unlink()
    r = mover_organizacao(banco, arm, sp, "sp", remover_origem=False)
    assert r == {"objetos": 3, "movidos": 2, "ausentes": 1, "origens_removidas": 0}
    assert _destino_de(banco, ids[1]) == "frio" and (tmp_path / "frio" / prefixo / rel_objeto(ids[0])).is_file()
    with pytest.raises(DestinoIndisponivel):
        mover_organizacao(banco, arm, sp, "lua")


def test_mover_organizacao_pela_linha_de_comando(destinos, tmp_path, monkeypatch, capsys):
    url, banco, arm, s3, ch = destinos
    sp = _org(banco, "Escritório Norte", PADRAO)
    with banco.conexao() as c:
        oid = arm.gravar(c, b"%PDF-1.7 norte", sp).id
    destinos_json = tmp_path / "destinos.json"
    destinos_json.write_text(json.dumps({"destinos": {"frio": {"tipo": "local", "diretorio": str(tmp_path / "frio")}}}), encoding="utf-8")
    for k, v in {"URL_BANCO": url, "DIR_DADOS": str(tmp_path / "padrao"), "ARQUIVO_CHAVES": str(tmp_path / "chaves.json"),
                 "DESTINOS_ARQUIVO": str(destinos_json)}.items():
        monkeypatch.setenv(f"AUTOSPDF_{k}", v)

    assert cli.main(["mover-organizacao", "--organizacao", "escritório norte", "--para", "lua"]) == 2
    assert "não está configurado" in capsys.readouterr().err
    assert cli.main(["mover-organizacao", "--organizacao", str(uuid.uuid4()), "--para", "frio"]) == 2
    assert cli.main(["mover-organizacao", "--organizacao", str(sp), "--para", "frio"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["movidos"] == 1
    assert _destino_de(banco, oid) == "frio"
    with banco.conexao() as c:
        assert c.execute("SELECT destino FROM organizacoes WHERE id = %s", (sp,)).fetchone()["destino"] == "frio"
        reg = c.execute("""SELECT detalhe FROM auditoria WHERE acao = 'armazenamento.mover_organizacao' ORDER BY id DESC LIMIT 1""").fetchone()
    assert reg["detalhe"]["de"] == PADRAO and reg["detalhe"]["para"] == "frio" and "norte" not in json.dumps(reg["detalhe"]).lower()


# ------------------------------------------------------------------ API
def test_administracao_da_instalacao_escolhe_o_destino_da_organizacao(app, estado, admin, contas, tmp_path, monkeypatch):
    regiao = DestinoLocal(tmp_path / "regiao-b")
    monkeypatch.setitem(estado.arm.destinos, "regiao-b", regiao)
    r = admin.get("/api/v1/organizacoes")
    assert [d["nome"] for d in r.json()["destinos"]] == ["padrao", "regiao-b"]
    assert all(set(d) <= {"nome", "tipo", "endpoint", "regiao", "balde", "prefixo"} for d in r.json()["destinos"])   # sem caminhos

    base = {"nome": "Escritório Sul", "admin_email": "chefe@sul.local", "admin_nome": "Chefe Sul"}
    r = admin.post("/api/v1/organizacoes", json={**base, "destino": "lua"})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "destino_desconhecido"
    r = admin.post("/api/v1/organizacoes", json={**base, "destino": "regiao-b"})
    assert r.status_code == 201 and r.json()["destino"] == "regiao-b", r.text
    org = r.json()
    oid = uuid.UUID(org["id"])
    chefe = Usuario(app, "chefe@sul.local", org["admin"]["senha_inicial"])
    try:
        assert chefe.patch(f"/api/v1/organizacoes/{org['id']}", json={"destino": PADRAO}).status_code == 403   # a organização não escolhe
        doc = chefe.enviar("Contrato Sul.pdf", sinteticos.peticao()).json()
        vid = doc["versao_atual"]["id"]
        assert _arquivos(tmp_path / "regiao-b") and all(a.startswith(f"organizacoes/{oid.hex}/") for a in _arquivos(tmp_path / "regiao-b"))
        assert not (estado.config.dir_dados / "organizacoes" / oid.hex).exists()
        assert chefe.get(f"/api/v1/versoes/{vid}/conteudo").content.startswith(b"%PDF")

        # nova regra: os objetos novos vão para o padrão; os antigos seguem legíveis e a lista mostra quantos faltam mover
        r = admin.patch(f"/api/v1/organizacoes/{org['id']}", json={"destino": PADRAO})
        assert r.status_code == 200 and r.json()["destino"] == PADRAO and r.json()["objetos_em_outro_destino"] >= 1
        assert chefe.get(f"/api/v1/versoes/{vid}/conteudo").status_code == 200
        assert admin.patch(f"/api/v1/organizacoes/{org['id']}", json={"destino": "lua"}).status_code == 422
        with estado.banco.conexao() as c:
            reg = c.execute("""SELECT detalhe FROM auditoria WHERE acao = 'organizacao.alterar' AND objeto_id = %s::text
                                ORDER BY id DESC LIMIT 1""", (oid,)).fetchone()
        assert reg["detalhe"]["destino_de"] == "regiao-b" and reg["detalhe"]["destino_para"] == PADRAO

        # servidor sem o destino da organização: 503, e nada gravado em outro lugar
        assert admin.patch(f"/api/v1/organizacoes/{org['id']}", json={"destino": "regiao-b"}).status_code == 200
        del estado.arm.destinos["regiao-b"]
        r = chefe.enviar("Outro Sul.pdf", sinteticos.peticao())
        assert r.status_code == 503 and r.json()["erro"]["codigo"] == "destino_indisponivel"
        assert chefe.get(f"/api/v1/versoes/{vid}/conteudo").status_code == 503
        assert not (estado.config.dir_dados / "organizacoes" / oid.hex).exists()
    finally:
        # devolve a organização ao padrão, para o nó da sessão não ver um destino ausente nos testes seguintes
        estado.arm.destinos["regiao-b"] = regiao
        assert admin.patch(f"/api/v1/organizacoes/{org['id']}", json={"destino": PADRAO}).status_code == 200
        mover_organizacao(estado.banco, estado.arm, oid, PADRAO)
    assert chefe.get(f"/api/v1/versoes/{vid}/conteudo").content.startswith(b"%PDF")


# ------------------------------------------------------------------ conjunto (ADR 60)
def test_servidores_do_conjunto_conferem_os_destinos_em_uso(destinos, tmp_path):
    _, banco, arm, s3, ch = destinos
    sp = _org(banco, "Escritório SP", "sp")
    with banco.conexao() as c:
        arm.gravar(c, b"%PDF-1.7 objeto no balde de SP", sp)

    def servidor(nome: str, extras: dict):
        arq = tmp_path / nome / "chaves.json"
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_bytes((tmp_path / "chaves.json").read_bytes())
        ch_n = Chaveiro.carregar(arq)
        no = servidores.No(banco, ch_n, Armazenamento(arm.destino, ch_n, extras), papel="web", servidor=nome, caminho_chaves=arq)
        no.sinal()
        return no

    a = servidor("servidor-a", {"sp": arm.destinos["sp"]})
    assert a.apto, a.problemas
    b = servidor("servidor-b", {})                                           # sem o destino sp
    assert not b.apto and [p.codigo for p in b.problemas if p.nivel == "erro"] == ["destino_ausente"]
    assert "sp" in b.problemas[0].mensagem and s3.segredo not in b.problemas[0].mensagem
    outro = S3Simulado(balde="balde-outro", regiao="sa-east-1")              # "sp" apontando para outro balde, vazio
    c_ = servidor("servidor-c", {"sp": _destino_s3(outro, "escritorio-sp/")})
    codigos = {p.codigo: p.nivel for p in c_.problemas}
    assert not c_.apto and codigos.get("destino_sem_objetos") == "erro" and codigos.get("destino_divergente") == "erro"
    a.sinal()
    assert a.apto                                                            # quem está certo segue no conjunto


# ------------------------------------------------------------------ cópia de segurança e restauração
def test_copia_de_seguranca_e_restauracao_com_varios_destinos(destinos, url_banco, tmp_path):
    url, banco, arm, s3, ch = destinos
    sp = _org(banco, "Escritório SP", "sp")
    with banco.conexao() as c:
        a = arm.gravar(c, b"%PDF-1.7 de SP para a copia", sp)
        p = arm.gravar(c, b"%PDF-1.7 da principal para a copia")
    with pytest.raises(backup.ErroBackup, match="sp"):
        backup.fazer_backup(url, arm.destino, tmp_path / "copia-so-padrao")   # só o padrão: a cópia ficaria incompleta
    copia = tmp_path / "copia"
    assert backup.fazer_backup(url, arm.destinos, copia)["objetos"] == 2

    nome = "autospdf_residencia_" + uuid.uuid4().hex[:8]
    atual = url_banco.split("?")[0].rsplit("/", 1)[1]
    base = url_banco.replace(f"/{atual}", "/postgres", 1)
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{nome}"')
    url2 = url_banco.replace(f"/{atual}", f"/{nome}", 1)
    try:
        so_padrao = {PADRAO: DestinoLocal(tmp_path / "padrao2")}
        with pytest.raises(backup.ErroBackup, match="sp"):
            backup.restaurar(url2, so_padrao, copia)                      # recusa antes de tocar no banco
        novo = S3Simulado(balde="balde-restaurado", regiao="sa-east-1")
        destinos2 = {**so_padrao, "sp": _destino_s3(novo, "restaurado/")}
        assert backup.restaurar(url2, destinos2, copia)["objetos_copiados"] == 2
        assert set(novo.objetos) == {"restaurado/" + prefixo_da_organizacao(sp, False) + rel_objeto(a.id)}
        assert _arquivos(tmp_path / "padrao2") == [rel_objeto(p.id)]
        banco2 = db.Banco(url2)
        try:
            arm2 = Armazenamento(destinos2[PADRAO], ch, {"sp": destinos2["sp"]})
            assert backup.conferir_restauracao(banco2, arm2)["objetos_conferidos"] == 2
            with banco2.conexao() as c:
                assert arm2.ler(c, a.id) == b"%PDF-1.7 de SP para a copia"
        finally:
            banco2.fechar()
    finally:
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)')


def test_limpeza_de_resultados_apaga_do_destino_onde_o_objeto_esta(destinos, tmp_path):
    from datetime import datetime, timedelta, timezone

    from autospdf import manutencao

    _, banco, arm, s3, ch = destinos
    sp = _org(banco, "Escritório SP", "frio")
    with banco.conexao() as c:
        oid = arm.gravar(c, b"%PDF-1.7 resultado de uma operacao", sp).id
        uid = c.execute("""INSERT INTO usuarios (id, email, nome, senha_hash, papel, organizacao_id)
                           VALUES (gen_random_uuid(), 'r@sp.local', 'R', 'x', 'usuario', %s) RETURNING id""", (sp,)).fetchone()["id"]
        c.execute("""INSERT INTO trabalhos (id, operacao, parametros, entradas, solicitante_id, canal, estado, max_tentativas,
                                            concluido_em, resultado)
                     VALUES (gen_random_uuid(), 'girar', '{}', '{}', %s, 'web', 'concluido', 1, now() - interval '40 days', %s)""",
                  (uid, json.dumps({"_arquivo_blob": str(oid)})))
    assert _arquivos(tmp_path / "frio") == [prefixo_da_organizacao(sp, False) + rel_objeto(oid)]
    r = manutencao.limpar_resultados(banco, arm, 30, agora=datetime.now(timezone.utc) + timedelta(days=1))
    assert r["objetos"] == 1 and _arquivos(tmp_path / "frio") == []
