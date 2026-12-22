"""Armazenamento S3 contra um MinIO real e local (ARM-04, ADR 59). Pulado sem `python scripts/minio_teste.py subir`.

A plataforma usa a conta de política mínima (só sob autospdf/ do balde de teste); a conta raiz só prepara e adultera
objetos para conferir que a plataforma percebe."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from autospdf import __main__ as cli
from autospdf import backup, db
from autospdf.adaptadores.s3 import ClienteS3, ConfigS3, ErroS3
from autospdf.armazenamento import Armazenamento, Chaveiro, DestinoLocal, DestinoS3, ErroIntegridade, rel_objeto
from conftest import minio_ambiente

AMB = minio_ambiente()
pytestmark = pytest.mark.skipif(AMB is None, reason="MinIO de teste fora do ar (scripts/minio_teste.py subir)")


def _cliente(conta: str = "plataforma", balde: str | None = None, segredo: str | None = None, ca: bool = True) -> ClienteS3:
    c = AMB[conta]
    return ClienteS3(ConfigS3(endpoint=AMB["endpoint"], balde=balde or AMB["balde"], regiao=AMB["regiao"], chave_acesso=c["chave"],
                              segredo=segredo or Path(c["segredo_arquivo"]).read_text(encoding="utf-8").strip(),
                              enderecos_privados=True, ca=AMB["ca"] if ca else "", timeout_s=10), espera=lambda s: None)


def _prefixo() -> str:
    return f"{AMB['prefixo_permitido']}teste-{uuid.uuid4().hex[:8]}/"


def test_conta_da_plataforma_grava_le_e_apaga_so_no_seu_prefixo():
    p = _prefixo()
    cli_ = _cliente()
    cli_.verificar()
    cli_.gravar(p + "a.bin", b"\x00cifrado")
    assert cli_.existe(p + "a.bin") and not cli_.existe(p + "b.bin")
    assert cli_.ler(p + "a.bin") == b"\x00cifrado"
    with pytest.raises(FileNotFoundError):
        cli_.ler(p + "b.bin")
    cli_.remover(p + "a.bin")
    assert not cli_.existe(p + "a.bin")

    # política mínima: fora do prefixo, em outro balde ou criando balde, o MinIO recusa
    for acao in (lambda: cli_.gravar("fora-do-prefixo.bin", b"x"), lambda: _cliente(balde=AMB["outro_balde"]).verificar(),
                 lambda: _cliente(balde="balde-novo-" + uuid.uuid4().hex[:6]).criar_balde()):
        with pytest.raises(ErroS3) as e:
            acao()
        assert e.value.status == 403, e.value
    raiz = _cliente("raiz")
    raiz.gravar("fora-do-prefixo.bin", b"x")
    with pytest.raises(ErroS3) as e:
        cli_.ler("fora-do-prefixo.bin")
    assert e.value.status == 403
    raiz.remover("fora-do-prefixo.bin")


def test_segredo_errado_e_tls_sem_a_ca_sao_recusados():
    errado = _cliente(segredo="segredo-errado-" + uuid.uuid4().hex)
    with pytest.raises(ErroS3) as e:
        errado.gravar(_prefixo() + "x.bin", b"x")
    assert e.value.status == 403 and e.value.codigo == "SignatureDoesNotMatch" and "segredo-errado" not in str(e.value)
    with pytest.raises(ErroS3) as e:          # HEAD não tem corpo: só o status
        errado.verificar()
    assert e.value.status == 403
    with pytest.raises(ErroS3, match="sem conexão"):       # certificado de CA desconhecida: o TLS não é aceito
        _cliente(ca=False).verificar()


def test_envelope_no_minio_guarda_so_cifrado_e_percebe_adulteracao(banco_vazio, tmp_path):
    _, banco = banco_vazio
    ch = Chaveiro.criar(tmp_path / "chaves.json")
    p = _prefixo()
    arm = Armazenamento(DestinoS3(_cliente(), p), ch)
    claro = b"%PDF-1.7 Documento de apoio sintetico para o MinIO " * 200
    with banco.conexao() as c:
        a = arm.gravar(c, claro)
        b = arm.gravar(c, b"%PDF-1.7 outro")
        assert arm.ler(c, a.id) == claro
    raiz = _cliente("raiz")
    bruto = raiz.ler(p + rel_objeto(a.id))
    assert b"Documento de apoio" not in bruto and not bruto.startswith(b"%PDF") and len(bruto) == len(claro) + 28

    raiz.gravar(p + rel_objeto(a.id), bruto[:-1] + bytes([bruto[-1] ^ 1]))
    with banco.conexao() as c, pytest.raises(ErroIntegridade):
        arm.ler(c, a.id)
    raiz.gravar(p + rel_objeto(a.id), raiz.ler(p + rel_objeto(b.id)))
    with banco.conexao() as c, pytest.raises(ErroIntegridade):
        arm.ler(c, a.id)
    raiz.gravar(p + rel_objeto(a.id), bruto + b"sobra")          # objeto maior do que o banco registrou
    with banco.conexao() as c, pytest.raises(ErroS3, match="maior"):
        arm.ler(c, a.id)
    for oid in (a.id, b.id):
        arm.remover_arquivo(oid)
        assert not arm.existe(oid)


def test_copiar_objetos_pela_linha_de_comando_ida_e_volta(banco_vazio, tmp_path, monkeypatch):
    url, banco = banco_vazio
    chaves, dados = tmp_path / "chaves.json", tmp_path / "dados"
    ch = Chaveiro.criar(chaves)
    with banco.conexao() as c:
        ids = [Armazenamento(dados, ch).gravar(c, f"%PDF-1.7 documento {i}".encode()).id for i in range(4)]
    p = _prefixo()
    for k, v in {"URL_BANCO": url, "DIR_DADOS": str(dados), "ARQUIVO_CHAVES": str(chaves), "ARMAZENAMENTO": "local",
                 "S3_ENDPOINT": AMB["endpoint"], "S3_BALDE": AMB["balde"], "S3_REGIAO": AMB["regiao"],
                 "S3_CHAVE_ACESSO": AMB["plataforma"]["chave"], "S3_SEGREDO_ARQUIVO": AMB["plataforma"]["segredo_arquivo"],
                 "S3_PREFIXO": p, "S3_ENDERECOS_PRIVADOS": "true", "S3_CA": AMB["ca"]}.items():
        monkeypatch.setenv(f"AUTOSPDF_{k}", v)
    assert cli.main(["copiar-objetos", "--de", "local", "--para", "s3"]) == 0
    assert cli.main(["copiar-objetos", "--de", "local", "--para", "s3"]) == 0      # de novo: nada a copiar, tudo conferido
    with banco.conexao() as c:
        acoes = c.execute("SELECT detalhe FROM auditoria WHERE acao = 'armazenamento.copiar' ORDER BY id").fetchall()
        assert [a["detalhe"]["copiados"] for a in acoes] == [4, 0] and acoes[1]["detalhe"]["conferidos"] == 4
        assert Armazenamento(DestinoS3(_cliente(), p), ch).ler(c, ids[2]) == b"%PDF-1.7 documento 2"

    # com o S3 como destino em uso, de volta para um disco vazio
    monkeypatch.setenv("AUTOSPDF_ARMAZENAMENTO", "s3")
    monkeypatch.setenv("AUTOSPDF_DIR_DADOS", str(tmp_path / "dados-volta"))
    assert cli.main(["copiar-objetos", "--de", "s3", "--para", "local"]) == 0
    assert DestinoLocal(tmp_path / "dados-volta").existe(rel_objeto(ids[3]))
    assert cli.main(["copiar-objetos", "--de", "s3", "--para", "s3"]) == 2

    # backup a partir do S3 e restauração em outro prefixo, conferida decifrando
    copia = tmp_path / "copia"
    assert cli.main(["backup", "--destino", str(copia)]) == 0
    manifesto = json.loads((copia / "manifesto.json").read_text(encoding="utf-8"))
    assert manifesto["objetos"] == 4
    url2 = url.replace(url.split("?")[0].rsplit("/", 1)[1], "autospdf_minio_" + uuid.uuid4().hex[:8], 1)
    import psycopg
    base = url.replace(url.split("?")[0].rsplit("/", 1)[1], "postgres", 1)
    nome2 = url2.split("?")[0].rsplit("/", 1)[1]
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{nome2}"')
    try:
        p2 = _prefixo()
        destino2 = DestinoS3(_cliente(), p2)
        assert backup.restaurar(url2, destino2, copia)["objetos_copiados"] == 4
        banco2 = db.Banco(url2)
        try:
            assert backup.conferir_restauracao(banco2, Armazenamento(destino2, ch))["objetos_conferidos"] == 4
        finally:
            banco2.fechar()
    finally:
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{nome2}" WITH (FORCE)')


@pytest.mark.skipif(AMB is None or "regiao_b" not in AMB, reason="MinIO de teste sem a conta da região B (refaça: minio_teste.py descer e subir)")
def test_residencia_por_organizacao_em_dois_baldes_com_contas_separadas(banco_vazio, tmp_path):
    """ARM-05 (ADR 63) contra o S3 real: uma organização num balde com conta e política próprias; a conta do destino padrão
    não alcança esse balde; a mudança de destino leva os objetos cifrados e confere decifrando."""
    from autospdf.armazenamento import carregar_destinos, mover_organizacao, prefixo_da_organizacao

    _, banco = banco_vazio
    ch = Chaveiro.criar(tmp_path / "chaves.json")
    p_padrao, p_b = _prefixo(), _prefixo()
    destinos = tmp_path / "destinos.json"
    destinos.write_text(json.dumps({"destinos": {"regiao-b": {
        "tipo": "s3", "endpoint": AMB["endpoint"], "regiao": AMB["regiao"], "balde": AMB["regiao_b"]["balde"], "prefixo": p_b,
        "chave_acesso": AMB["regiao_b"]["chave"], "segredo_arquivo": AMB["regiao_b"]["segredo_arquivo"], "ca": AMB["ca"],
        "enderecos_privados": True, "timeout_s": 10}}}), encoding="utf-8")
    arm = Armazenamento(DestinoS3(_cliente(), p_padrao), ch, carregar_destinos(str(destinos)))
    arm.no_destino("regiao-b").verificar()
    with banco.conexao() as c:
        org = c.execute("INSERT INTO organizacoes (id, nome, destino) VALUES (gen_random_uuid(), 'Região B', 'regiao-b') RETURNING id").fetchone()["id"]
        claro = b"%PDF-1.7 documento sintetico da regiao B " * 30
        oid = arm.gravar(c, claro, org).id
    chave = p_b + prefixo_da_organizacao(org, False) + rel_objeto(oid)
    raiz_b = _cliente("raiz", balde=AMB["regiao_b"]["balde"])
    bruto = raiz_b.ler(chave)
    assert b"sintetico da regiao" not in bruto                                 # cifrado antes de sair do servidor
    assert not _cliente("raiz").existe(p_padrao + prefixo_da_organizacao(org, False) + rel_objeto(oid))   # nada no balde padrão
    with pytest.raises(ErroS3) as e:                                         # a conta do padrão não alcança o balde B
        _cliente(balde=AMB["regiao_b"]["balde"]).ler(chave)
    assert e.value.status == 403
    with banco.conexao() as c:
        assert arm.ler(c, oid) == claro

    raiz_b.gravar(chave, bruto[:-1] + bytes([bruto[-1] ^ 1]))                  # adulterado no provedor: percebido
    with banco.conexao() as c, pytest.raises(ErroIntegridade):
        arm.ler(c, oid)
    with pytest.raises(ErroIntegridade):
        mover_organizacao(banco, arm, org, "padrao")
    raiz_b.gravar(chave, bruto)

    assert mover_organizacao(banco, arm, org, "padrao") == {"objetos": 1, "movidos": 1, "ausentes": 0, "origens_removidas": 1}
    assert not raiz_b.existe(chave) and _cliente().existe(p_padrao + prefixo_da_organizacao(org, False) + rel_objeto(oid))
    with banco.conexao() as c:
        assert arm.ler(c, oid) == claro
