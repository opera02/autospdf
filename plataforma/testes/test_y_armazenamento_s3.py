"""Armazenamento S3 (ARM-04, ADR 59): assinatura AWS v4, endpoint, erros, limites, envelope cifrado, cópia entre destinos
e backup. O S3 aqui é simulado (testes/s3_simulado.py); o MinIO real fica em test_z_minio_real.py."""
from __future__ import annotations

import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
import psycopg
import pytest

from autospdf import backup, db
from autospdf.adaptadores.s3 import ClienteS3, ConfigS3, ErroConfigS3, ErroS3, assinar_v4
from autospdf.armazenamento import (Armazenamento, Chaveiro, DestinoLocal, DestinoS3, ErroIntegridade, copiar_objetos,
                                    rel_objeto)
from s3_simulado import S3Simulado, resolver_privado, resolver_publico

# Exemplos da documentação da AWS ("Signature Calculations for the Authorization Header", S3 API Reference).
CHAVE_AWS, SEGREDO_AWS = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
VAZIO = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
QUANDO_AWS = datetime(2013, 5, 24, tzinfo=timezone.utc)


def _assinatura(autorizacao: str) -> str:
    return autorizacao.rsplit("Signature=", 1)[1]


def test_assinatura_v4_confere_com_os_exemplos_da_aws():
    base = {"host": "examplebucket.s3.amazonaws.com", "x-amz-date": "20130524T000000Z"}
    get = assinar_v4("GET", "/test.txt", {}, {**base, "range": "bytes=0-9", "x-amz-content-sha256": VAZIO}, VAZIO,
                     CHAVE_AWS, SEGREDO_AWS, "us-east-1", QUANDO_AWS)
    assert _assinatura(get) == "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    assert "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date," in get
    assert get.startswith("AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, ")

    hput = "44ce7dd67c959e0d3524ffac1771dfbba87d2b6b4b4e99e42034a8b803f8b072"
    put = assinar_v4("PUT", "/test%24file.text", {}, {**base, "date": "Fri, 24 May 2013 00:00:00 GMT",
                                                       "x-amz-storage-class": "REDUCED_REDUNDANCY", "x-amz-content-sha256": hput},
                     hput, CHAVE_AWS, SEGREDO_AWS, "us-east-1", QUANDO_AWS)
    assert _assinatura(put) == "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"

    ciclo = assinar_v4("GET", "/", {"lifecycle": ""}, {**base, "x-amz-content-sha256": VAZIO}, VAZIO,
                       CHAVE_AWS, SEGREDO_AWS, "us-east-1", QUANDO_AWS)
    assert _assinatura(ciclo) == "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"

    lista = assinar_v4("GET", "/", {"max-keys": "2", "prefix": "J"}, {**base, "x-amz-content-sha256": VAZIO}, VAZIO,
                       CHAVE_AWS, SEGREDO_AWS, "us-east-1", QUANDO_AWS)
    assert _assinatura(lista) == "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"


def _cliente(s3: S3Simulado, endpoint="https://s3.teste.local:9443", **kw) -> ClienteS3:
    cfg = ConfigS3(endpoint=endpoint, balde=s3.balde, regiao=s3.regiao, chave_acesso=s3.chave, segredo=s3.segredo,
                   **{"estilo_caminho": "sim" if s3.estilo_caminho else "nao", **kw})
    return ClienteS3(cfg, transporte=s3.transporte(), resolver=kw.pop("resolver", resolver_publico), espera=lambda s: None)


def test_endpoint_privado_exige_permissao_e_http_so_na_rede_interna():
    base = dict(balde="balde-teste", chave_acesso="c", segredo="s")
    with pytest.raises(ErroConfigS3, match="privado"):
        ClienteS3(ConfigS3(endpoint="https://minio.interno:9000", **base), resolver=resolver_privado)
    ClienteS3(ConfigS3(endpoint="https://minio.interno:9000", enderecos_privados=True, **base), resolver=resolver_privado)
    ClienteS3(ConfigS3(endpoint="http://minio.interno:9000", enderecos_privados=True, **base), resolver=resolver_privado)
    with pytest.raises(ErroConfigS3, match="https"):
        ClienteS3(ConfigS3(endpoint="http://s3.provedor.example", enderecos_privados=True, **base), resolver=resolver_publico)
    for ruim in ("ftp://s3.example", "https://u:p@s3.example", "https://s3.example/caminho", "https://s3.example/?x=1", "s3.example"):
        with pytest.raises(ErroConfigS3):
            ClienteS3(ConfigS3(endpoint=ruim, **base), resolver=resolver_publico)
    with pytest.raises(ErroConfigS3, match="balde"):
        ClienteS3(ConfigS3(endpoint="https://s3.example", balde="Balde_Errado", chave_acesso="c", segredo="s"), resolver=resolver_publico)
    with pytest.raises(ErroConfigS3, match="chave"):
        ClienteS3(ConfigS3(endpoint="https://s3.example", balde="balde-teste"), resolver=resolver_publico)



def test_endpoint_sem_dns_na_partida_e_conferido_no_primeiro_pedido():
    """O S3 da rede interna pode subir depois da plataforma: sem DNS na partida, o cliente é criado e a conferência do
    endereço (privado, http) fica para o primeiro pedido, que só segue se ela passar."""
    s3 = S3Simulado()
    dns = {"ips": None}

    def resolver(host, porta, proto=0):
        if dns["ips"] is None:
            raise OSError("sem DNS")
        return [(2, 1, 6, "", (ip, porta)) for ip in dns["ips"]]

    cfg = ConfigS3(endpoint="http://minio.interno:9000", balde=s3.balde, regiao=s3.regiao, chave_acesso=s3.chave,
                   segredo=s3.segredo, estilo_caminho="sim")
    cli = ClienteS3(cfg, transporte=s3.transporte(), resolver=resolver, espera=lambda s: None)
    with pytest.raises(ErroS3, match="sem conexão") as e:
        cli.verificar()
    assert e.value.codigo == "DNS"
    dns["ips"] = ["10.0.0.5"]                   # privado sem permissão
    with pytest.raises(ErroConfigS3, match="privado"):
        cli.gravar("autospdf/x.bin", b"x")
    dns["ips"] = ["52.216.8.10"]                # público por http
    with pytest.raises(ErroConfigS3, match="https"):
        cli.gravar("autospdf/x.bin", b"x")
    assert s3.pedidos == []                     # nada saiu antes de o endereço ser aceito

    dns["ips"] = None
    ok = ClienteS3(ConfigS3(**{**cfg.__dict__, "enderecos_privados": True}), transporte=s3.transporte(), resolver=resolver,
                   espera=lambda s: None)
    with pytest.raises(ErroS3, match="sem conexão"):
        ok.gravar("autospdf/x.bin", b"x")
    dns["ips"] = ["10.0.0.5"]
    ok.gravar("autospdf/x.bin", b"x")
    dns["ips"] = None                           # conferido uma vez, não depende mais do DNS do processo
    assert ok.ler("autospdf/x.bin") == b"x"


def test_enderecos_da_aws_e_estilos_de_caminho():
    s3 = S3Simulado(regiao="sa-east-1", estilo_caminho=False)
    cfg = ConfigS3(endpoint="", balde=s3.balde, regiao="sa-east-1", chave_acesso=s3.chave, segredo=s3.segredo)
    cli = ClienteS3(cfg, transporte=s3.transporte(), resolver=lambda *a, **k: pytest.fail("a AWS não precisa de resolução"))
    cli.gravar("autospdf/x.bin", b"abc")
    assert str(s3.pedidos[-1].url) == "https://balde-teste.s3.sa-east-1.amazonaws.com/autospdf/x.bin"
    assert cli.ler("autospdf/x.bin") == b"abc"

    s3c = S3Simulado()
    cli = _cliente(s3c)
    cli.gravar("autospdf/x.bin", b"abc")
    assert str(s3c.pedidos[-1].url) == "https://s3.teste.local:9443/balde-teste/autospdf/x.bin"
    assert s3c.pedidos[-1].headers["host"] == "s3.teste.local:9443"

    # balde com ponto no estilo virtual quebraria o certificado do provedor: pede o estilo de caminho
    with pytest.raises(ErroConfigS3, match="ponto"):
        ClienteS3(ConfigS3(endpoint="", balde="meu.balde", chave_acesso="c", segredo="s"))
    with pytest.raises(ErroConfigS3, match="região"):
        ClienteS3(ConfigS3(endpoint="", balde="balde-teste", regiao="sa east", chave_acesso="c", segredo="s"))
    for ruim in ("../x", "/x", "a//b", "a b", "", "a\\b"):
        with pytest.raises(ValueError):
            cli.gravar(ruim, b"x")


def test_grava_le_confere_e_remove_com_assinatura_conferida():
    s3 = S3Simulado()
    cli = _cliente(s3)
    cli.verificar()
    cli.gravar("autospdf/objetos/aa/bb/1.bin", b"conteudo")
    assert cli.existe("autospdf/objetos/aa/bb/1.bin") and not cli.existe("autospdf/objetos/aa/bb/2.bin")
    assert cli.ler("autospdf/objetos/aa/bb/1.bin", limite=8) == b"conteudo"
    with pytest.raises(FileNotFoundError):
        cli.ler("autospdf/objetos/aa/bb/2.bin")
    cli.remover("autospdf/objetos/aa/bb/1.bin")
    cli.remover("autospdf/objetos/aa/bb/1.bin")   # remover o que já não existe não é erro
    assert s3.objetos == {}
    assert all(p.headers["authorization"].startswith("AWS4-HMAC-SHA256 ") for p in s3.pedidos)
    # o segredo nunca vai na rede: só a assinatura
    assert not any(s3.segredo.encode() in p.content or s3.segredo in str(p.headers) or s3.segredo in str(p.url) for p in s3.pedidos)

    # segredo errado: o S3 recusa e o erro diz o motivo sem repetir o segredo
    errado = ClienteS3(ConfigS3(endpoint="https://s3.teste.local:9443", balde=s3.balde, chave_acesso=s3.chave, segredo="outro-segredo",
                                estilo_caminho="sim"), transporte=s3.transporte(), resolver=resolver_publico, espera=lambda s: None)
    with pytest.raises(ErroS3) as e:
        errado.gravar("autospdf/x.bin", b"x")
    assert e.value.status == 403 and e.value.codigo == "SignatureDoesNotMatch" and "outro-segredo" not in str(e.value)
    with pytest.raises(ErroS3, match="NoSuchBucket"):
        ClienteS3(ConfigS3(endpoint="https://s3.teste.local:9443", balde="outro-balde", chave_acesso=s3.chave, segredo=s3.segredo,
                           estilo_caminho="sim"), transporte=s3.transporte(), resolver=resolver_publico).verificar()


def test_limites_repeticoes_e_redirecionamento():
    s3 = S3Simulado()
    cli = _cliente(s3)
    cli.gravar("autospdf/a.bin", b"12345")
    s3.corpo_get_extra = b"x" * 10
    with pytest.raises(ErroS3, match="maior"):
        cli.ler("autospdf/a.bin", limite=5)
    s3.corpo_get_extra = b""

    s3.falhas = [503, 500]
    assert cli.ler("autospdf/a.bin") == b"12345"            # duas falhas temporárias e a terceira tentativa atende
    s3.falhas = [503, 503, 503]
    with pytest.raises(ErroS3) as e:
        cli.ler("autospdf/a.bin")
    assert e.value.status == 503
    s3.falhas = []

    s3.substituto = lambda p: httpx.Response(307, headers={"Location": "https://outro.example/x"})
    with pytest.raises(ErroS3) as e:
        cli.ler("autospdf/a.bin")
    assert e.value.status == 307 and not any(p.url.host == "outro.example" for p in s3.pedidos)

    def cai(p):
        raise httpx.ConnectError("recusado", request=p)
    s3.substituto = cai
    antes = len(s3.pedidos)
    with pytest.raises(ErroS3, match="conex"):
        cli.existe("autospdf/a.bin")
    assert len(s3.pedidos) - antes == 3


def test_envelope_cifrado_no_s3_detecta_alteracao_e_troca(banco_vazio, tmp_path):
    _, banco = banco_vazio
    s3 = S3Simulado()
    ch = Chaveiro.criar(tmp_path / "chaves.json")
    arm = Armazenamento(DestinoS3(_cliente(s3), "autospdf/"), ch)
    claro = b"%PDF-1.7 Documento de apoio sintetico " * 50
    with banco.conexao() as c:
        a = arm.gravar(c, claro)
        b = arm.gravar(c, b"%PDF-1.7 outro documento")
    ka, kb = "autospdf/" + rel_objeto(a.id), "autospdf/" + rel_objeto(b.id)
    assert set(s3.objetos) == {ka, kb}
    assert b"Documento de apoio" not in s3.objetos[ka] and not s3.objetos[ka].startswith(b"%PDF")
    with banco.conexao() as c:
        assert arm.ler(c, a.id) == claro
        assert arm.existe(a.id) and arm.ler_cifrado(a.id) == s3.objetos[ka]

    original = s3.objetos[ka]
    s3.objetos[ka] = original[:-1] + bytes([original[-1] ^ 1])       # um bit trocado no provedor
    with banco.conexao() as c, pytest.raises(ErroIntegridade):
        arm.ler(c, a.id)
    s3.objetos[ka] = s3.objetos[kb]                                     # objeto de outro documento no lugar
    with banco.conexao() as c, pytest.raises(ErroIntegridade):
        arm.ler(c, a.id)
    s3.objetos[ka] = original

    arm.remover_arquivo(b.id)
    assert kb not in s3.objetos and not arm.existe(b.id)
    s3.substituto = lambda p: (_ for _ in ()).throw(httpx.ConnectError("caiu", request=p))
    arm.remover_arquivo(a.id)        # falha de rede ao apagar: fica um órfão cifrado, sem derrubar quem chamou
    s3.substituto = None
    assert arm.descrever() == {"tipo": "s3", "endpoint": "https://s3.teste.local:9443", "balde": "balde-teste", "prefixo": "autospdf/"}

    with pytest.raises(ValueError, match="prefixo"):
        DestinoS3(_cliente(s3), "../fora/")


def test_copia_objetos_do_disco_para_o_s3_e_de_volta(banco_vazio, tmp_path):
    _, banco = banco_vazio
    ch = Chaveiro.criar(tmp_path / "chaves.json")
    local = DestinoLocal(tmp_path / "dados")
    s3 = S3Simulado()
    remoto = DestinoS3(_cliente(s3), "escritorio/")
    arm_local = Armazenamento(local, ch)
    with banco.conexao() as c:
        ids = [arm_local.gravar(c, f"%PDF-1.7 documento {i}".encode()).id for i in range(3)]

    r = copiar_objetos(banco, ch, local, remoto)
    assert r == {"objetos": 3, "copiados": 3, "ja_existiam": 0, "conferidos": 3, "ausentes": 0}
    assert len(s3.objetos) == 3
    assert copiar_objetos(banco, ch, local, remoto) == {"objetos": 3, "copiados": 0, "ja_existiam": 3, "conferidos": 3, "ausentes": 0}

    # de volta para um disco novo, e o conteúdo confere decifrando
    outro = DestinoLocal(tmp_path / "dados2")
    assert copiar_objetos(banco, ch, remoto, outro)["copiados"] == 3
    with banco.conexao() as c:
        assert Armazenamento(outro, ch).ler(c, ids[1]) == b"%PDF-1.7 documento 1"

    # objeto alterado no destino é apontado, não aceito em silêncio
    chave = "escritorio/" + rel_objeto(ids[0])
    s3.objetos[chave] = s3.objetos[chave][:-1] + b"\x00"
    with pytest.raises(ErroIntegridade):
        copiar_objetos(banco, ch, local, remoto)
    del s3.objetos[chave]
    assert copiar_objetos(banco, ch, local, remoto)["copiados"] == 1

    # objeto que falta na origem e no destino: contado como ausente
    (tmp_path / "dados" / rel_objeto(ids[2])).unlink()
    del s3.objetos["escritorio/" + rel_objeto(ids[2])]
    assert copiar_objetos(banco, ch, local, remoto)["ausentes"] == 1


def test_backup_e_restauracao_com_objetos_no_s3(banco_vazio, url_banco, tmp_path):
    url, banco = banco_vazio
    ch = Chaveiro.criar(tmp_path / "chaves.json")
    s3 = S3Simulado()
    remoto = DestinoS3(_cliente(s3), "autospdf/")
    with banco.conexao() as c:
        oid = Armazenamento(remoto, ch).gravar(c, b"%PDF-1.7 para backup").id
    copia = tmp_path / "copia"
    r = backup.fazer_backup(url, remoto, copia)
    assert r["objetos"] == 1 and (copia / rel_objeto(oid)).read_bytes() == s3.objetos["autospdf/" + rel_objeto(oid)]

    # restaura em outro banco e em outro balde
    nome = "autospdf_s3r_" + uuid.uuid4().hex[:8]
    atual = url_banco.split("?")[0].rsplit("/", 1)[1]
    base = url_banco.replace(f"/{atual}", "/postgres", 1)
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{nome}"')
    url2 = url_banco.replace(f"/{atual}", f"/{nome}", 1)
    try:
        s3b = S3Simulado(balde="balde-novo")
        destino2 = DestinoS3(_cliente(s3b), "restaurado/")
        assert backup.restaurar(url2, destino2, copia)["objetos_copiados"] == 1
        assert set(s3b.objetos) == {"restaurado/" + rel_objeto(oid)}
        banco2 = db.Banco(url2)
        try:
            assert backup.conferir_restauracao(banco2, Armazenamento(destino2, ch))["objetos_conferidos"] == 1
        finally:
            banco2.fechar()
    finally:
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)')

    # objeto que sumiu do balde: a cópia é recusada como incompleta
    s3.objetos.clear()
    with pytest.raises(backup.ErroBackup, match="não existem"):
        backup.fazer_backup(url, remoto, tmp_path / "copia2")


def test_manifesto_com_caminho_estranho_nao_grava_no_destino(tmp_path):
    from autospdf.backup import _validar_rel
    h = uuid.uuid4().hex
    assert _validar_rel(f"objetos/{h[:2]}/{h[2:4]}/{h}.bin")
    for ruim in ("objetos/../chaves.json", "objetos/ab/cd/x.bin", "banco/usuarios.csv", f"objetos/{h[:2]}/{h[2:4]}/{h}.bin/../../x",
                 "objetos/ab/cd/" + "0" * 32 + ".bin", f"objetos/{h[:2]}/{h[2:4]}/{h.upper()}.bin"):
        assert not _validar_rel(ruim)


def test_configuracao_do_armazenamento_pelo_ambiente(monkeypatch, tmp_path):
    from autospdf import config as mod

    segredo = tmp_path / "s3_segredo.txt"
    segredo.write_text("segredo-do-arquivo\n", encoding="utf-8")
    for k, v in {"ARMAZENAMENTO": "s3", "S3_ENDPOINT": "https://s3.exemplo.local/", "S3_BALDE": "balde-a", "S3_REGIAO": "sa-east-1",
                 "S3_CHAVE_ACESSO": "AKIA1", "S3_SEGREDO_ARQUIVO": str(segredo), "S3_PREFIXO": "escritorio",
                 "S3_ENDERECOS_PRIVADOS": "true", "S3_ESTILO_CAMINHO": "sim"}.items():
        monkeypatch.setenv(f"AUTOSPDF_{k}", v)
    cfg = mod.carregar()
    assert (cfg.armazenamento, cfg.s3_endpoint, cfg.s3_balde, cfg.s3_regiao, cfg.s3_chave_acesso, cfg.s3_segredo) == \
           ("s3", "https://s3.exemplo.local", "balde-a", "sa-east-1", "AKIA1", "segredo-do-arquivo")
    assert cfg.s3_prefixo == "escritorio/" and cfg.s3_enderecos_privados is True and cfg.s3_estilo_caminho == "sim"
    vazio = tmp_path / "vazio.txt"
    vazio.write_text("", encoding="utf-8")
    monkeypatch.setenv("AUTOSPDF_S3_CA", str(vazio))
    assert mod.carregar().s3_ca == ""
    monkeypatch.setenv("AUTOSPDF_ARMAZENAMENTO", "nuvem")
    with pytest.raises(ValueError, match="ARMAZENAMENTO"):
        mod.carregar()
    monkeypatch.delenv("AUTOSPDF_ARMAZENAMENTO")
    assert mod.carregar().armazenamento == "local"


def test_destino_local_mantem_o_layout_de_sempre(tmp_path):
    d = DestinoLocal(tmp_path)
    oid = uuid.uuid4()
    d.gravar(rel_objeto(oid), b"x")
    h = oid.hex
    assert (tmp_path / "objetos" / h[:2] / h[2:4] / f"{h}.bin").read_bytes() == b"x"
    assert d.existe(rel_objeto(oid)) and d.ler(rel_objeto(oid)) == b"x"
    d.remover(rel_objeto(oid))
    d.remover(rel_objeto(oid))
    assert not d.existe(rel_objeto(oid)) and d.descrever() == {"tipo": "local"}
    with pytest.raises(FileNotFoundError):
        d.ler(rel_objeto(oid))
    assert isinstance(Armazenamento(Path(tmp_path), Chaveiro.criar(tmp_path / "c.json")).destino, DestinoLocal)


def test_objeto_grande_vai_ao_s3_a_partir_do_disco(banco_vazio, tmp_path, monkeypatch):
    """O pedido leva o tamanho certo (o S3 recusa envio em pedaços), o mesmo hash e o mesmo conteúdo, também quando repete."""
    _, banco = banco_vazio
    monkeypatch.setattr("autospdf.armazenamento._S3_NA_MEMORIA", 100_000)
    s3 = S3Simulado()
    s3.falhas = [503]
    destino = DestinoS3(_cliente(s3), "autospdf/")
    destino.dir_temp = tmp_path
    arm = Armazenamento(destino, Chaveiro.criar(tmp_path / "chaves.json"))
    claro = b"%PDF-1.7 " + bytes(range(256)) * 12_000
    with banco.conexao() as c:
        a = arm.gravar(c, claro)
        assert arm.ler(c, a.id) == claro
    puts = [p for p in s3.pedidos if p.method == "PUT"]
    assert len(puts) == 2 and all(p.headers["content-length"] == str(len(claro) + 28) and "transfer-encoding" not in p.headers for p in puts)
    assert [p.name for p in tmp_path.iterdir()] == ["chaves.json"]


def test_copia_de_seguranca_e_mudanca_de_destino_nao_leem_o_objeto_inteiro(banco_vazio, tmp_path, monkeypatch):
    """Um PDF de centenas de MB não cabe na memória do contêiner em que o backup roda (ADR 79)."""
    url, banco = banco_vazio
    ch = Chaveiro.criar(tmp_path / "chaves.json")
    temporarios = tmp_path / "temporarios"
    temporarios.mkdir()
    s3 = S3Simulado()
    remoto, local = DestinoS3(_cliente(s3), "autospdf/"), DestinoLocal(tmp_path / "dados")
    remoto.dir_temp = temporarios
    claro = b"%PDF-1.7 " + bytes(range(256)) * 12_000
    with banco.conexao() as c:
        oid = Armazenamento(remoto, ch).gravar(c, claro).id

    def inteiro(*a, **k):
        raise AssertionError("leu o objeto inteiro para a memória")

    usadas = []
    original = tempfile.TemporaryFile
    monkeypatch.setattr(DestinoLocal, "ler", inteiro)
    monkeypatch.setattr(DestinoS3, "ler", inteiro)
    monkeypatch.setattr("autospdf.armazenamento.tempfile.TemporaryFile", lambda *a, **k: usadas.append(k.get("dir")) or original(*a, **k))
    copia = tmp_path / "copia"
    assert backup.fazer_backup(url, remoto, copia)["objetos"] == 1
    assert (copia / rel_objeto(oid)).stat().st_size == len(claro) + 28 and not list(copia.rglob("*.parcial"))
    assert copiar_objetos(banco, ch, remoto, local) == {"objetos": 1, "copiados": 1, "ja_existiam": 0, "conferidos": 1, "ausentes": 0}
    assert backup.conferir_restauracao(banco, Armazenamento(local, ch))["objetos_conferidos"] == 1
    assert usadas and set(usadas) == {temporarios} and not list(temporarios.iterdir())


def test_destino_s3_da_configuracao_usa_a_pasta_do_disco(monkeypatch, tmp_path):
    from autospdf import config as mod
    from autospdf.armazenamento import todos_os_destinos

    segredo = tmp_path / "segredo"
    segredo.write_text("segredo-de-teste", encoding="utf-8")
    for nome, valor in {"DIR_DADOS": str(tmp_path / "dados"), "DIR_TEMP": str(tmp_path / "memoria"), "DIR_ENVIOS": str(tmp_path / "disco"),
                        "ARMAZENAMENTO": "s3", "S3_ENDPOINT": "https://s3.exemplo.com", "S3_BALDE": "balde", "S3_REGIAO": "us-east-1",
                        "S3_CHAVE_ACESSO": "teste", "S3_SEGREDO_ARQUIVO": str(segredo)}.items():
        monkeypatch.setenv("AUTOSPDF_" + nome, valor)
    assert todos_os_destinos(mod.carregar())["padrao"].dir_temp == tmp_path / "disco"
