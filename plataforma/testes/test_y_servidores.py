"""Vários servidores em conjunto (CLU-02, ADR 60): registro dos nós, conferências entre eles, chaveiro e rotação em duas
fases, trabalhador inapto e vagas do assistente de IA para o conjunto. Cada "servidor" aqui é um conjunto próprio de
chaveiro, destino de objetos e nó, sobre o mesmo banco; os processos reais ficam em test_z_servidores_processos.py."""
from __future__ import annotations

import base64
import json
import threading
import uuid
from pathlib import Path

import pytest

from autospdf import __main__ as cli
from autospdf import ia, servidores
from autospdf.armazenamento import Armazenamento, Chaveiro, DestinoLocal, DestinoS3
from autospdf.config import _url_banco
from autospdf.trabalhos import Executor


def _servidor(banco, raiz: Path, nome: str, *, chaves: Path | None = None, papel: str = "web", destino=None, versao: str | None = None):
    """Um servidor de mentira: chaveiro (copiado ou novo), destino e nó registrado no banco."""
    arq = raiz / nome / "chaves.json"
    arq.parent.mkdir(parents=True, exist_ok=True)
    if chaves is not None:
        arq.write_bytes(chaves.read_bytes())
        ch = Chaveiro.carregar(arq)
    else:
        ch = Chaveiro.criar(arq)
    arm = Armazenamento(destino or DestinoLocal(raiz / nome / "dados"), ch)
    no = servidores.No(banco, ch, arm, papel=papel, servidor=nome, caminho_chaves=arq, versao=versao)
    return ch, arm, no, arq


def _gravar(banco, arm, conteudo=b"%PDF-1.7 objeto de teste"):
    with banco.conexao() as c:
        return arm.gravar(c, conteudo).id


def test_impressao_da_chave_distingue_material_sem_revelar():
    a, b = bytes(32), bytes([1]) + bytes(31)
    assert servidores.impressao(a) == servidores.impressao(a) != servidores.impressao(b)
    assert len(servidores.impressao(a)) == 24 and base64.b64encode(a).decode() not in servidores.impressao(a)


def test_chaveiros_criados_no_mesmo_instante_tem_chaves_com_nomes_diferentes(tmp_path):
    kids = {Chaveiro.criar(tmp_path / f"c{i}.json").primaria for i in range(5)}
    assert len(kids) == 5


def test_chaveiro_recarrega_so_acrescimos(tmp_path):
    arq = tmp_path / "chaves.json"
    ch = Chaveiro.criar(arq)
    antiga = ch.primaria
    assert ch.recarregar(arq) is False                       # nada mudou
    outro = Chaveiro.carregar(arq)                            # outro processo acrescenta e depois ativa
    nova = outro.acrescentar(arq)
    assert outro.primaria == antiga and nova in outro.chaves
    assert ch.recarregar(arq) is True and nova in ch.chaves and ch.primaria == antiga
    outro.primaria = nova
    outro.salvar(arq)
    assert ch.recarregar(arq) is True and ch.primaria == nova

    dados = json.loads(arq.read_text(encoding="utf-8"))
    dados["chaves"][antiga] = base64.b64encode(bytes(32)).decode()          # material trocado
    arq.write_text(json.dumps(dados), encoding="utf-8")
    with pytest.raises(ValueError, match="mudou|remov"):
        ch.recarregar(arq)
    assert ch.chaves[antiga] != bytes(32)                                    # a mudança foi ignorada
    del dados["chaves"][antiga]                                              # chave removida
    arq.write_text(json.dumps(dados), encoding="utf-8")
    with pytest.raises(ValueError, match="mudou|remov"):
        ch.recarregar(arq)
    assert antiga in ch.chaves


def test_registro_sinal_e_estados_dos_nos(banco_vazio, tmp_path):
    _, banco = banco_vazio
    ch_a, _, a, arq_a = _servidor(banco, tmp_path, "servidor-a")
    _, _, b, _ = _servidor(banco, tmp_path, "servidor-b", chaves=arq_a, papel="trabalhador")
    assert a.sinal() == [] and b.sinal() == [] and a.apto and b.apto and a.resumo() == "ok"
    with banco.conexao() as c:
        nos = {n["servidor"]: n for n in servidores.listar(c)}
        assert set(nos) == {"servidor-a", "servidor-b"} and {n["estado"] for n in nos.values()} == {"ativo"}
        assert nos["servidor-b"]["papel"] == "trabalhador" and nos["servidor-a"]["primaria"] == ch_a.primaria
        assert nos["servidor-a"]["chaves"] == {ch_a.primaria: servidores.impressao(ch_a.chaves[ch_a.primaria])}
        assert base64.b64encode(ch_a.chaves[ch_a.primaria]).decode() not in json.dumps(nos, default=str)
        c.execute("UPDATE nos SET visto_em = now() - interval '10 minutes' WHERE id = %s", (b.id,))
    b_estado = lambda: next(n for n in servidores.listar(c2) if n["id"] == str(b.id))["estado"]  # noqa: E731
    with banco.conexao() as c2:
        assert b_estado() == "sem_sinal"
    a.encerrar()
    with banco.conexao() as c2:
        assert next(n for n in servidores.listar(c2) if n["id"] == str(a.id))["estado"] == "encerrado"


def test_processo_substituido_sem_aviso_deixa_de_contar_como_sem_sinal(banco_vazio, tmp_path):
    """Reinício da máquina ou "docker compose up --force-recreate": o banco sai antes, e o processo antigo não consegue
    gravar que encerrou. Quando outro processo do mesmo servidor e papel começou depois do último sinal dele, o antigo
    foi substituído: passa a encerrado, com aviso. Uma réplica que morre enquanto a outra já rodava continua "sem sinal"."""
    _, banco = banco_vazio
    _, _, velho, arq = _servidor(banco, tmp_path, "servidor-a")
    _, _, replica_morta, _ = _servidor(banco, tmp_path, "servidor-a", chaves=arq, papel="trabalhador")
    _, _, replica_viva, _ = _servidor(banco, tmp_path, "servidor-a", chaves=arq, papel="trabalhador")
    _, _, outro_servidor, _ = _servidor(banco, tmp_path, "servidor-b", chaves=arq)
    for n in (velho, replica_morta, replica_viva, outro_servidor):
        assert n.sinal() == []
    with banco.conexao() as c:
        c.execute("UPDATE nos SET visto_em = now() - interval '10 minutes', iniciado_em = now() - interval '1 hour' WHERE id IN (%s, %s)",
                  (velho.id, replica_morta.id))
        c.execute("UPDATE nos SET iniciado_em = now() - interval '1 hour' WHERE id = %s", (replica_viva.id,))
        c.execute("UPDATE nos SET visto_em = now() - interval '10 minutes', iniciado_em = now() - interval '1 hour' WHERE id = %s",
                  (outro_servidor.id,))
    _, _, novo, _ = _servidor(banco, tmp_path, "servidor-a", chaves=arq)    # o processo web que substituiu o velho
    assert novo.sinal() == [] and replica_viva.sinal() == []
    with banco.conexao() as c:
        nos = {n["id"]: n for n in servidores.listar(c)}
    assert nos[str(velho.id)]["estado"] == "encerrado"
    assert [p["codigo"] for p in nos[str(velho.id)]["problemas"]] == ["encerrado_sem_aviso"]
    assert nos[str(replica_morta.id)]["estado"] == "sem_sinal"      # a outra réplica já rodava quando esta se calou
    assert nos[str(outro_servidor.id)]["estado"] == "sem_sinal"     # outro servidor: nada a ver com este
    assert nos[str(novo.id)]["estado"] == nos[str(replica_viva.id)]["estado"] == "ativo"


def test_encerramento_e_sinal_depois_de_o_banco_reiniciar(banco_vazio, tmp_path):
    """Com vários servidores, o banco do principal pode reiniciar (docker compose up --force-recreate recria o banco antes
    da plataforma): as conexões guardadas no pool morrem, e o primeiro uso de cada uma não pode falhar o pedido nem
    deixar o nó como "sem sinal" no desligamento."""
    import psycopg

    url, banco = banco_vazio
    _, _, a, _ = _servidor(banco, tmp_path, "servidor-a")
    assert a.sinal() == []
    with psycopg.connect(url, autocommit=True) as c:   # o que um reinício do banco faz com as conexões abertas
        mortas = c.execute("SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                           "WHERE datname = current_database() AND pid <> pg_backend_pid()").fetchone()[0]
    assert mortas >= 1
    assert banco.um("SELECT 1 AS um") == {"um": 1}
    a.encerrar()
    with banco.conexao() as c:
        assert next(n for n in servidores.listar(c) if n["id"] == str(a.id))["estado"] == "encerrado"


def test_chave_usada_pelo_banco_e_ausente_tira_o_no_do_ar(banco_vazio, tmp_path):
    _, banco = banco_vazio
    _, arm_a, a, _ = _servidor(banco, tmp_path, "servidor-a")
    _gravar(banco, arm_a)
    _, _, b, _ = _servidor(banco, tmp_path, "servidor-b", destino=arm_a.destino)    # mesmo disco, chaveiro próprio (errado)
    a.sinal()
    problemas = b.sinal()
    assert not b.apto and "chave_ausente" in {p.codigo for p in problemas if p.nivel == "erro"}
    assert "chaves.json" in b.resumo()
    with banco.conexao() as c:
        assert next(n for n in servidores.listar(c) if n["id"] == str(b.id))["problemas"][0]["codigo"] in ("chave_ausente", "chave_divergente")


@pytest.mark.parametrize("com_objetos", [True, False])
def test_servidor_errado_nao_derruba_os_que_ja_estavam(banco_vazio, tmp_path, com_objetos):
    _, banco = banco_vazio
    _, arm_a, a, arq_a = _servidor(banco, tmp_path, "servidor-a")
    _, _, b, _ = _servidor(banco, tmp_path, "servidor-b", chaves=arq_a, destino=arm_a.destino)
    if com_objetos:
        _gravar(banco, arm_a)
    a.sinal(), b.sinal()
    _, _, c_, _ = _servidor(banco, tmp_path, "servidor-c", destino=arm_a.destino)    # chaveiro de outra instalação
    assert not c_.sinal() == [] and not c_.apto
    assert a.sinal() == [] and b.sinal() == [] and a.apto and b.apto                  # o C está fora: não conta


def test_chave_nova_de_outro_no_so_e_erro_quando_vira_primaria(banco_vazio, tmp_path):
    _, banco = banco_vazio
    ch_a, arm_a, a, arq_a = _servidor(banco, tmp_path, "servidor-a")
    _, _, b, arq_b = _servidor(banco, tmp_path, "servidor-b", chaves=arq_a, destino=arm_a.destino)
    nova = ch_a.acrescentar(arq_a)                       # fase 1 da rotação, só no servidor A
    a.sinal()
    assert b.sinal() and b.apto                          # só aviso: ainda não é usada
    assert {p.codigo for p in b.problemas} == {"chave_nova_ausente"}
    ch_a.primaria = nova
    ch_a.salvar(arq_a)
    a.sinal()
    assert "chave_ausente" in {p.codigo for p in b.sinal() if p.nivel == "erro"} and not b.apto     # agora é usada pelo A
    arq_b.write_bytes(arq_a.read_bytes())                # o arquivo chega ao servidor B: ele relê sozinho
    assert b.sinal() == [] and b.apto


def test_mesma_chave_com_material_diferente_e_erro(banco_vazio, tmp_path):
    _, banco = banco_vazio
    ch_a, arm_a, a, arq_a = _servidor(banco, tmp_path, "servidor-a")
    dados = json.loads(arq_a.read_text(encoding="utf-8"))
    dados["chaves"][ch_a.primaria] = base64.b64encode(bytes(32)).decode()
    falso = tmp_path / "falso.json"
    falso.write_text(json.dumps(dados), encoding="utf-8")
    _, _, b, _ = _servidor(banco, tmp_path, "servidor-b", chaves=falso, destino=arm_a.destino)
    a.sinal()
    assert "chave_divergente" in {p.codigo for p in b.sinal()} and not b.apto     # sem objetos, vale quem já estava no conjunto
    assert a.sinal() == [] and a.apto


def test_material_divergente_com_objetos_so_tira_o_no_errado(banco_vazio, tmp_path):
    _, banco = banco_vazio
    ch_a, arm_a, a, arq_a = _servidor(banco, tmp_path, "servidor-a")
    _gravar(banco, arm_a)
    dados = json.loads(arq_a.read_text(encoding="utf-8"))
    dados["chaves"][ch_a.primaria] = base64.b64encode(bytes(32)).decode()
    falso = tmp_path / "falso.json"
    falso.write_text(json.dumps(dados), encoding="utf-8")
    _, _, b, _ = _servidor(banco, tmp_path, "servidor-b", chaves=falso, destino=arm_a.destino)
    a.sinal()
    assert "chave_divergente" in {p.codigo for p in b.sinal() if p.nivel == "erro"} and not b.apto
    assert a.sinal() == [] and a.apto                                               # o banco decide quem está certo


def test_amostra_de_objetos_pega_disco_que_nao_e_o_mesmo(banco_vazio, tmp_path):
    _, banco = banco_vazio
    _, arm_a, a, arq_a = _servidor(banco, tmp_path, "servidor-a")
    _, _, b, _ = _servidor(banco, tmp_path, "servidor-b", chaves=arq_a)         # disco local próprio
    assert b.sinal() == []                                                       # banco ainda sem objetos
    oid = _gravar(banco, arm_a)
    assert "armazenamento_sem_objetos" in {p.codigo for p in b.sinal()} and not b.apto
    assert a.sinal() == [] and a.apto
    with banco.conexao() as c:                                                   # o objeto saiu do banco: não é falta
        c.execute("DELETE FROM blobs WHERE id = %s", (oid,))
    assert b.sinal() == [] and b.apto


def test_destino_s3_com_outro_balde_ou_tipo_e_erro(banco_vazio, tmp_path):
    from s3_simulado import S3Simulado, resolver_publico

    from autospdf.adaptadores.s3 import ClienteS3, ConfigS3

    def destino(balde, prefixo):
        s3 = S3Simulado(balde=balde)
        cfg = ConfigS3(endpoint="https://s3.teste.local:9443", balde=balde, regiao=s3.regiao, chave_acesso=s3.chave,
                       segredo=s3.segredo, estilo_caminho="sim")
        return DestinoS3(ClienteS3(cfg, transporte=s3.transporte(), resolver=resolver_publico, espera=lambda s: None), prefixo)

    _, banco = banco_vazio
    _, _, a, arq_a = _servidor(banco, tmp_path, "servidor-a", destino=destino("balde-um", "autospdf/"))
    _, _, b, _ = _servidor(banco, tmp_path, "servidor-b", chaves=arq_a, destino=destino("balde-dois", "autospdf/"))
    _, _, c_, _ = _servidor(banco, tmp_path, "servidor-c", chaves=arq_a)        # disco local
    a.sinal()
    assert "armazenamento_divergente" in {p.codigo for p in b.sinal()}
    assert "armazenamento_divergente" in {p.codigo for p in c_.sinal()}


def test_versoes_diferentes_so_geram_aviso(banco_vazio, tmp_path):
    _, banco = banco_vazio
    _, arm_a, a, arq_a = _servidor(banco, tmp_path, "servidor-a", versao="0.1.0/016")
    _, _, b, _ = _servidor(banco, tmp_path, "servidor-b", chaves=arq_a, destino=arm_a.destino, versao="0.1.1/017")
    a.sinal()
    assert [(p.codigo, p.nivel) for p in b.sinal()] == [("versoes_diferentes", "aviso")] and b.apto


def test_trabalhador_inapto_nao_pega_trabalho(banco_vazio, tmp_path, config):
    _, banco = banco_vazio
    with banco.conexao() as c:
        uid = c.execute("INSERT INTO usuarios (id, email, nome, senha_hash, papel) VALUES (gen_random_uuid(), 'x@teste.local', 'X', 'x', 'usuario') RETURNING id").fetchone()["id"]
        c.execute("""INSERT INTO trabalhos (id, operacao, parametros, entradas, solicitante_id, canal, estado, max_tentativas)
                     VALUES (gen_random_uuid(), 'girar', '{}', '{}', %s, 'web', 'pendente', 1)""", (uid,))
    apto = {"v": False}
    ex = Executor(banco, None, None, None, config, nome="servidor-b:1:0", apto=lambda: apto["v"])
    assert ex.reivindicar() is None
    apto["v"] = True
    t = ex.reivindicar()
    assert t is not None and t["executor"] == "servidor-b:1:0"


def test_rotacao_em_duas_fases_pela_linha_de_comando(banco_vazio, tmp_path, monkeypatch, capsys):
    url, banco = banco_vazio
    ch_a, arm_a, a, arq_a = _servidor(banco, tmp_path, "servidor-a")
    oid = _gravar(banco, arm_a)
    ch_b, arm_b, b, arq_b = _servidor(banco, tmp_path, "servidor-b", chaves=arq_a, destino=arm_a.destino)
    a.sinal(), b.sinal()
    antiga = ch_a.primaria
    for k, v in {"URL_BANCO": url, "DIR_DADOS": str(tmp_path / "servidor-a" / "dados"), "ARQUIVO_CHAVES": str(arq_a)}.items():
        monkeypatch.setenv(f"AUTOSPDF_{k}", v)

    assert cli.main(["rotacionar-chave", "--esperar", "0"]) == 3              # o servidor B não tem a chave nova
    saida = capsys.readouterr().out
    assert "servidor-b" in saida and "--ativar" in saida
    nova = next(k for k in Chaveiro.carregar(arq_a).chaves if k != antiga)
    assert Chaveiro.carregar(arq_a).primaria == antiga                        # acrescentada, ainda sem uso
    with banco.conexao() as c:
        assert c.execute("SELECT kek_id FROM blobs WHERE id = %s", (oid,)).fetchone()["kek_id"] == antiga

    a.sinal()
    assert cli.main(["rotacionar-chave", "--ativar", nova, "--esperar", "0"]) == 3
    arq_b.write_bytes(arq_a.read_bytes())                                     # o arquivo é copiado ao servidor B
    b.sinal()
    assert ch_b.primaria == antiga                                            # tem a chave, mas ainda grava com a antiga
    assert cli.main(["rotacionar-chave", "--ativar", nova, "--esperar", "0"]) == 0
    assert Chaveiro.carregar(arq_a).primaria == nova
    with banco.conexao() as c:
        assert c.execute("SELECT kek_id FROM blobs WHERE id = %s", (oid,)).fetchone()["kek_id"] == nova
        reg = c.execute("SELECT detalhe FROM auditoria WHERE acao = 'chaves.rotacionar' ORDER BY id DESC LIMIT 1").fetchone()
        assert reg["detalhe"]["kek"] == nova and reg["detalhe"]["servidores"] == 2
    b.sinal()                                                                 # B adota a primária do conjunto
    assert ch_b.primaria == nova and b.apto
    with banco.conexao() as c:
        assert arm_b.ler(c, oid) == b"%PDF-1.7 objeto de teste"
    assert cli.main(["rotacionar-chave", "--ativar", "k-inexistente", "--esperar", "0"]) == 2


def test_rotacao_sem_outros_nos_ativa_na_hora(banco_vazio, tmp_path, monkeypatch):
    url, banco = banco_vazio
    ch_a, arm_a, a, arq_a = _servidor(banco, tmp_path, "servidor-a")
    oid = _gravar(banco, arm_a)
    a.encerrar()
    for k, v in {"URL_BANCO": url, "DIR_DADOS": str(tmp_path / "servidor-a" / "dados"), "ARQUIVO_CHAVES": str(arq_a)}.items():
        monkeypatch.setenv(f"AUTOSPDF_{k}", v)
    assert cli.main(["rotacionar-chave", "--esperar", "0"]) == 0
    nova = Chaveiro.carregar(arq_a).primaria
    assert nova != ch_a.primaria
    with banco.conexao() as c:
        assert c.execute("SELECT kek_id FROM blobs WHERE id = %s", (oid,)).fetchone()["kek_id"] == nova


def test_chaveiro_novo_recusado_quando_o_banco_ja_tem_objetos(banco_vazio, tmp_path):
    _, banco = banco_vazio
    with banco.conexao() as c:
        assert servidores.pode_criar_chaveiro(c) is True
    _, arm_a, a, _ = _servidor(banco, tmp_path, "servidor-a")
    a.sinal()
    with banco.conexao() as c:
        assert servidores.pode_criar_chaveiro(c) is False                     # já há um nó registrado
        c.execute("DELETE FROM nos")
    _gravar(banco, arm_a)
    with banco.conexao() as c:
        assert servidores.pode_criar_chaveiro(c) is False                     # e já há objetos cifrados


def test_vagas_do_assistente_valem_para_o_conjunto(banco_vazio):
    url, _ = banco_vazio
    servidor_a, servidor_b = ia.VagasBanco(url, 2), ia.VagasBanco(url, 2)
    ana, bruno, carla = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with servidor_a.ocupar(ana):
        with pytest.raises(ia.ErroIA, match="já tem um pedido"):              # a mesma pessoa no outro servidor
            with servidor_b.ocupar(ana):
                pass
        with servidor_b.ocupar(bruno):
            with pytest.raises(ia.ErroIA, match="outros pedidos"):            # as 2 vagas do conjunto estão ocupadas
                with servidor_a.ocupar(carla):
                    pass
        with servidor_a.ocupar(carla):                                        # liberou a vaga do Bruno
            pass

    # um servidor que cai no meio libera as vagas: a trava é da conexão
    pronto, solta = threading.Event(), threading.Event()

    def segura():
        try:
            with servidor_b.ocupar(bruno):
                pronto.set()
                solta.wait(10)
                raise RuntimeError("processo caiu")
        except RuntimeError:
            pass
    th = threading.Thread(target=segura)
    th.start()
    pronto.wait(10)
    with pytest.raises(ia.ErroIA):
        with servidor_a.ocupar(bruno):
            pass
    solta.set()
    th.join(10)
    with servidor_a.ocupar(bruno):
        pass


def test_banco_com_tls(monkeypatch, tmp_path):
    for k in ("URL_BANCO", "URL_BANCO_ARQUIVO", "DB_TLS", "DB_CA", "DB_SENHA", "DB_SENHA_ARQUIVO"):
        monkeypatch.delenv(f"AUTOSPDF_{k}", raising=False)
    monkeypatch.setenv("AUTOSPDF_DB_HOST", "banco.interno")
    assert "sslmode" not in _url_banco()
    monkeypatch.setenv("AUTOSPDF_DB_TLS", "exigir")
    assert _url_banco().endswith("?sslmode=require")
    ca = tmp_path / "ca.pem"
    ca.write_text("x", encoding="utf-8")
    monkeypatch.setenv("AUTOSPDF_DB_TLS", "verificar")
    with pytest.raises(ValueError, match="AUTOSPDF_DB_CA"):
        _url_banco()
    monkeypatch.setenv("AUTOSPDF_DB_CA", str(ca))
    url = _url_banco()
    assert "sslmode=verify-full" in url and "sslrootcert=" in url and "banco.interno" in url
    monkeypatch.setenv("AUTOSPDF_DB_TLS", "talvez")
    with pytest.raises(ValueError, match="AUTOSPDF_DB_TLS"):
        _url_banco()


def test_pronto_e_painel_mostram_os_servidores(app, admin, contas, estado):
    r = admin.get("/pronto")
    assert r.status_code == 200 and r.json()["componentes"]["servidores"] == "ok"
    lista = admin.get("/api/v1/admin/servidores").json()
    este = next(n for n in lista["servidores"] if n["id"] == lista["este"])
    assert este["papel"] == "web" and este["estado"] == "ativo" and este["problemas"] == []
    assert contas["ana"].get("/api/v1/admin/servidores").status_code == 403
    assert 'autospdf_servidores{estado="ativo"}' in admin.get("/api/v1/metricas").text


def test_gerar_tls_interno_reaproveita_a_autoridade(tmp_path):
    import ipaddress

    from cryptography import x509
    from cryptography.x509.oid import ExtendedKeyUsageOID

    from autospdf import tls_interno

    tls_interno.gerar(tmp_path, {"banco": ["banco", "banco.escritorio.lan"], "plataforma-a": ["plataforma", "10.0.0.5"]})
    ca = x509.load_pem_x509_certificate((tmp_path / "ca.pem").read_bytes())
    cert = x509.load_pem_x509_certificate((tmp_path / "plataforma-a.pem").read_bytes())
    assert cert.issuer == ca.subject
    ca.public_key().verify(cert.signature, cert.tbs_certificate_bytes, __import__("cryptography.hazmat.primitives.asymmetric.ec",
                                                                                    fromlist=["ECDSA"]).ECDSA(cert.signature_hash_algorithm))
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert {"plataforma", "localhost"} <= set(san.get_values_for_type(x509.DNSName))
    assert {ipaddress.ip_address("10.0.0.5"), ipaddress.ip_address("127.0.0.1")} <= set(san.get_values_for_type(x509.IPAddress))
    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert {ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH} <= set(eku)
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert b"PRIVATE KEY" in (tmp_path / "plataforma-a-chave.pem").read_bytes()
    impressao_ca = (tmp_path / "ca.pem").read_bytes()
    tls_interno.gerar(tmp_path, {"plataforma-b": ["host.docker.internal"]})       # servidor novo, mesma autoridade
    assert (tmp_path / "ca.pem").read_bytes() == impressao_ca
    novo = x509.load_pem_x509_certificate((tmp_path / "plataforma-b.pem").read_bytes())
    assert novo.issuer == ca.subject
    with pytest.raises(ValueError, match="nome"):
        tls_interno.gerar(tmp_path, {"../fora": ["x"]})


def test_opcoes_tls_do_servidor(tmp_path, monkeypatch):
    import ssl

    from autospdf import tls_interno

    for k in ("TLS_CERTIFICADO", "TLS_CHAVE", "TLS_CA"):
        monkeypatch.delenv(f"AUTOSPDF_{k}", raising=False)
    assert tls_interno.opcoes_servidor() == {}
    tls_interno.gerar(tmp_path, {"p": ["plataforma"]})
    vazio = tmp_path / "vazio.pem"
    vazio.write_bytes(b"")
    monkeypatch.setenv("AUTOSPDF_TLS_CERTIFICADO", str(vazio))           # segredo vazio do compose = desligado
    assert tls_interno.opcoes_servidor() == {}
    monkeypatch.setenv("AUTOSPDF_TLS_CERTIFICADO", str(tmp_path / "p.pem"))
    with pytest.raises(ValueError, match="AUTOSPDF_TLS_CHAVE"):
        tls_interno.opcoes_servidor()
    monkeypatch.setenv("AUTOSPDF_TLS_CHAVE", str(tmp_path / "p-chave.pem"))
    assert tls_interno.opcoes_servidor() == {"ssl_certfile": str(tmp_path / "p.pem"), "ssl_keyfile": str(tmp_path / "p-chave.pem")}
    monkeypatch.setenv("AUTOSPDF_TLS_CA", str(tmp_path / "ca.pem"))      # com a CA, só entra quem tem certificado dela
    op = tls_interno.opcoes_servidor()
    assert op["ssl_ca_certs"] == str(tmp_path / "ca.pem") and op["ssl_cert_reqs"] == ssl.CERT_REQUIRED
    ctx = tls_interno.contexto_cliente()                                  # o do healthcheck: confere a CA e apresenta o certificado
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
