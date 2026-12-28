"""Notificações por e-mail (ADR 89): quem recebe o quê, o que a mensagem não pode dizer, o agrupamento, as falhas e a administração."""

from __future__ import annotations

import base64
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from autospdf import catalogo, notificacoes, sinteticos
from autospdf.config import carregar
from smtp_simulado import SmtpSimulado

RAIZ = Path(__file__).resolve().parents[2]
CAMPOS = ("smtp_servidor", "smtp_porta", "smtp_seguranca", "smtp_usuario", "smtp_senha", "smtp_remetente", "smtp_ca")


@pytest.fixture()
def correio(app, estado, executor):
    """Servidor de e-mail simulado, ligado só durante o teste, com a fila vazia."""
    executor.executar_pendentes()   # o trabalho que outro teste deixou na fila avisaria no meio deste
    cfg = estado.config
    antes = {k: getattr(cfg, k) for k in CAMPOS}
    s = SmtpSimulado().iniciar()
    s.configurar(cfg)
    with estado.banco.conexao() as c:
        c.execute("DELETE FROM notificacoes")
        c.execute("UPDATE usuarios SET preferencias = preferencias - 'notificacoes'")
    yield s
    s.parar()
    for k, v in antes.items():
        setattr(cfg, k, v)
    with estado.banco.conexao() as c:
        c.execute("DELETE FROM notificacoes")


def fila(estado, usuario=None) -> list[str]:
    with estado.banco.conexao() as c:
        return [r["tipo"] for r in c.execute("SELECT tipo FROM notificacoes WHERE estado = 'pendente' AND (%s::uuid IS NULL OR usuario_id = %s) ORDER BY id",
                                             (usuario and usuario.id, usuario and usuario.id)).fetchall()]


def vencer_espera(estado) -> None:
    with estado.banco.conexao() as c:
        c.execute("UPDATE notificacoes SET enviar_apos = now() WHERE estado = 'pendente'")


def enviar(estado) -> int:
    vencer_espera(estado)
    return notificacoes.enviar(estado.banco, estado.config)


def avisar(estado, usuario, tipo, **kw) -> None:
    with estado.banco.conexao() as c:
        notificacoes.avisar(c, estado.config, usuario.id, tipo, **kw)


def texto(m: dict) -> str:
    return m["mensagem"].get_body(("plain",)).get_content()


def novo_pdf(dono, nome="Procuração do cliente Fulano.pdf", pasta="/") -> dict:
    dados = sinteticos.CONJUNTO["peticao.pdf"]()
    r = dono.post("/api/v1/arquivos", files={"arquivo": (nome, dados, "application/pdf")}, data={"pasta": pasta})
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------------ desligado por padrão
def test_sem_servidor_configurado_nada_entra_na_fila(estado, contas):
    assert estado.config.smtp_servidor == ""
    avisar(estado, contas["ana"], "comentario")
    assert fila(estado) == []
    r = contas["ana"].get("/api/v1/eu/notificacoes").json()
    assert r["ligado"] is False and all(c["ligada"] for c in r["categorias"])


# ------------------------------------------------------------------ quem recebe
def test_compartilhar_avisa_a_pessoa_e_a_equipe_menos_quem_compartilhou(correio, estado, contas):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    d = novo_pdf(ana)
    for alvo in ({"tipo": "usuario", "alvo_id": bruno.id}, {"tipo": "equipe", "alvo_id": contas["equipes"]["Contencioso"]}):
        r = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={**alvo, "confirmar_sem_verificacao": True})
        assert r.status_code == 201, r.text
    assert fila(estado, bruno) == ["compartilhado"] and fila(estado, carla) == ["compartilhado"] and fila(estado, ana) == []


def test_link_externo_nao_avisa_ninguem(correio, estado, contas):
    d = novo_pdf(contas["ana"])
    estado.config.exigir_verificacao_link, antes = False, estado.config.exigir_verificacao_link
    try:
        r = contas["ana"].post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "link"})
    finally:
        estado.config.exigir_verificacao_link = antes
    assert r.status_code == 201 and fila(estado) == []


def test_comentario_avisa_o_dono_e_quem_esta_na_conversa(correio, estado, contas):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    d = novo_pdf(ana)
    for u in (bruno, carla):
        assert ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos",
                        json={"tipo": "usuario", "alvo_id": u.id, "confirmar_sem_verificacao": True}).status_code == 201
    with estado.banco.conexao() as c:
        c.execute("DELETE FROM notificacoes")
    k = bruno.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "Confere a cláusula 3?"}).json()
    assert fila(estado, ana) == ["comentario"] and fila(estado, bruno) == [] and fila(estado, carla) == []
    assert carla.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "Conferi.", "resposta_a": k["id"]}).status_code == 201
    assert fila(estado, bruno) == ["comentario"] and fila(estado, ana) == ["comentario"] * 2 and fila(estado, carla) == []


def test_quem_perdeu_o_acesso_nao_recebe_aviso_da_conversa(correio, estado, contas):
    ana, bruno = contas["ana"], contas["bruno"]
    d = novo_pdf(ana)
    s = ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "usuario", "alvo_id": bruno.id, "confirmar_sem_verificacao": True}).json()
    k = bruno.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "Certo."}).json()
    assert ana.delete(f"/api/v1/compartilhamentos/{s['id']}").status_code == 200
    with estado.banco.conexao() as c:
        c.execute("DELETE FROM notificacoes")
    assert ana.post(f"/api/v1/arquivos/{d['id']}/comentarios", json={"texto": "Obrigada.", "resposta_a": k["id"]}).status_code == 201
    assert fila(estado) == []


def test_pedido_de_assinatura_avisa_um_de_cada_vez_e_a_recusa_volta_para_quem_pediu(correio, estado, contas):
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    d = novo_pdf(ana)
    r = ana.post(f"/api/v1/arquivos/{d['id']}/pedidos-assinatura", json={"signatarios": [bruno.id, carla.id], "confirmar_sem_verificacao": True, "prazo_dias": 1})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    # o acesso dado pelo pedido não gera um segundo aviso
    assert fila(estado, bruno) == ["assinatura_vez"] and fila(estado, carla) == []
    notificacoes.varrer(estado.banco, estado.config)
    notificacoes.varrer(estado.banco, estado.config)
    assert fila(estado, bruno) == ["assinatura_vez", "assinatura_prazo"]
    assert bruno.post(f"/api/v1/pedidos-assinatura/{pid}/recusar", json={"motivo": "Falta uma página"}).status_code == 200
    assert fila(estado, ana) == ["assinatura_recusada"] and fila(estado, carla) == []


def test_assinar_passa_a_vez_e_a_ultima_assinatura_avisa_quem_pediu(correio, estado, contas):
    from autospdf import pedidos_assinatura as pa
    ana, bruno, carla = contas["ana"], contas["bruno"], contas["carla"]
    d = novo_pdf(ana)
    pid = ana.post(f"/api/v1/arquivos/{d['id']}/pedidos-assinatura", json={"signatarios": [bruno.id, carla.id], "confirmar_sem_verificacao": True}).json()["id"]
    versao = uuid.UUID(d["versao_atual"]["id"])
    for quem, esperado in ((bruno, "aberto"), (carla, "concluido")):
        with estado.banco.conexao() as c:
            pd = pa.obter(c, pid, travar=True)
            estado_pedido = pa.registrar_assinatura(c, pd, uuid.UUID(quem.id), versao, None)
            notificacoes.do_pedido(c, estado.config, pd, estado_pedido, quem.id)
        assert estado_pedido == esperado
    assert fila(estado, carla) == ["assinatura_vez"] and fila(estado, ana) == ["assinatura_concluida"]


def _automacao_na_pasta(dono, pasta):
    r = dono.post("/api/v1/automacoes", json={"nome": "Girar tudo", "passos": [{"operacao": "girar", "parametros": {"angulo": "90"}}],
                                              "pasta_monitorada": pasta, "destino": "novo_documento"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_pasta_monitorada_avisa_quando_a_automacao_nao_roda(correio, estado, contas, executor):
    ana = contas["ana"]
    pasta = "/avisos-" + uuid.uuid4().hex[:6]
    aid = _automacao_na_pasta(ana, pasta)
    try:
        assinado = novo_pdf(ana, pasta=pasta)   # sem assinatura: roda
        assert assinado["automacao"]["estado"] == "enfileirada" and fila(estado) == []
        tid = assinado["automacao"]["trabalho_id"]
        with estado.banco.conexao() as c:
            assert c.execute("SELECT origem FROM trabalhos WHERE id::text = %s", (tid,)).fetchone()["origem"] == "pasta"
            c.execute("UPDATE trabalhos SET criado_em = now() - interval '1 hour' WHERE id::text = %s", (tid,))
        executor.executar_pendentes()
        assert fila(estado) == []   # deu certo: o arquivo pronto já é o aviso
        from autospdf import chegada
        from autospdf.autorizacao import principal_do_usuario
        with estado.banco.conexao() as c:
            p = principal_do_usuario(c, uuid.UUID(ana.id), "web")
            doc = c.execute("SELECT * FROM documentos WHERE id::text = %s", (assinado["id"],)).fetchone()
            v = c.execute("SELECT * FROM versoes WHERE documento_id = %s", (doc["id"],)).fetchone()
            r = chegada.disparar_pasta(c, estado.config, estado.chaveiro, p, doc, {**v, "assinado": True})
        assert r["estado"] == "nao_executada" and fila(estado, ana) == ["automacao_assinado"]
    finally:
        ana.delete(f"/api/v1/automacoes/{aid}")


@pytest.mark.parametrize("origem,chave,idade,falha,esperado", [
    ("pessoa", False, 300, False, ["trabalho_concluido"]),
    ("pessoa", False, 300, True, ["trabalho_falhou"]),
    ("pessoa", False, 5, False, []),            # rápido: a pessoa ainda está na tela
    ("pessoa", False, 5, True, []),
    ("pessoa", True, 300, False, []),           # pedido por um programa, com chave de API
    ("politica", False, 300, False, []),
    ("pasta", False, 300, False, []),
    ("pasta", True, 5, True, ["automacao_falhou"]),
])
def test_trabalho_demorado_avisa_e_o_rapido_nao(correio, estado, contas, origem, chave, idade, falha, esperado):
    t = {"solicitante_id": contas["ana"].id, "origem": origem, "chave_id": uuid.uuid4() if chave else None,
         "criado_em": datetime.now(timezone.utc) - timedelta(seconds=idade)}
    with estado.banco.conexao() as c:
        notificacoes.do_trabalho(c, estado.config, t, falhou=falha)
    assert fila(estado) == esperado


def test_o_executor_avisa_na_conclusao_e_na_falha(correio, estado, contas, executor):
    ana = contas["ana"]
    d = novo_pdf(ana)
    for parametros, tipo in (({"angulo": "90"}, "trabalho_concluido"),):
        r = ana.post("/api/v1/operacoes/girar", json={"entradas": [d["versao_atual"]["id"]], "parametros": parametros})
        assert r.status_code == 202, r.text
        with estado.banco.conexao() as c:
            c.execute("UPDATE trabalhos SET criado_em = now() - interval '10 minutes' WHERE id::text = %s", (r.json()["id"],))
        executor.executar_pendentes()
        assert fila(estado, ana) == [tipo]
    with estado.banco.conexao() as c:
        c.execute("DELETE FROM notificacoes")
    r = ana.post("/api/v1/operacoes/girar", json={"entradas": [d["versao_atual"]["id"]], "parametros": {"angulo": "90"}})
    with estado.banco.conexao() as c:   # tentativas esgotadas, sem ninguém executando
        c.execute("""UPDATE trabalhos SET criado_em = now() - interval '10 minutes', estado = 'executando', tentativas = max_tentativas,
                            lease_ate = now() - interval '1 minute' WHERE id::text = %s""", (r.json()["id"],))
    executor.reivindicar()
    assert fila(estado, ana) == ["trabalho_falhou"]


def test_certificado_avisa_30_e_7_dias_antes_uma_vez_cada(correio, estado, contas):
    ana = contas["ana"]
    ids = {dias: uuid.uuid4() for dias in (40, 20, 5, -1)}
    with estado.banco.conexao() as c:
        for dias, cid in ids.items():
            c.execute("""INSERT INTO certificados (id, usuario_id, apelido, titular, emissor, numero_serie, valido_de, valido_ate, sha256, autoassinado, algoritmo, p12_selado)
                         VALUES (%s, %s, 'teste', 'T', 'E', '1', now() - interval '300 days', now() + make_interval(days => %s), %s, true, 'RSA', 'x')""",
                      (cid, ana.id, dias, uuid.uuid4().hex * 2))
    try:
        for _ in range(2):
            notificacoes.varrer(estado.banco, estado.config)
        assert fila(estado, ana) == ["certificado_vencendo"] * 2
        with estado.banco.conexao() as c:
            assert {r["chave"] for r in c.execute("SELECT chave FROM notificacoes").fetchall()} == {f"certificado:{ids[20]}:30", f"certificado:{ids[5]}:7"}
    finally:
        with estado.banco.conexao() as c:
            c.execute("DELETE FROM certificados WHERE id = ANY(%s)", (list(ids.values()),))


# ------------------------------------------------------------------ a mensagem
def test_a_mensagem_vai_cifrada_com_login_e_sem_nada_do_documento(correio, estado, contas):
    ana, bruno = contas["ana"], contas["bruno"]
    d = novo_pdf(ana, "Divórcio de Beltrano.pdf", "/Família/Beltrano")
    assert ana.post(f"/api/v1/arquivos/{d['id']}/compartilhamentos", json={"tipo": "usuario", "alvo_id": bruno.id, "confirmar_sem_verificacao": True}).status_code == 201
    assert enviar(estado) == 1
    m, = correio.mensagens
    assert m["cifrado"] and m["usuario"] == "autospdf" and m["para"] == ["bruno@teste.local"] and m["de"] == "avisos@escritorio.test"
    msg = m["mensagem"]
    assert msg["From"] == "AutosPDF <avisos@escritorio.test>" and msg["Subject"] == "AutosPDF: um arquivo foi compartilhado com você"
    assert msg["Auto-Submitted"] == "auto-generated" and msg["Message-ID"].endswith("@escritorio.test>") and msg["Date"]
    assert correio.saudacoes[0] == "escritorio.test"   # o nome interno do servidor não sai
    partes = [p.get_content() for p in msg.walk() if not p.is_multipart()]
    assert len(partes) == 2
    for p in partes:
        assert estado.config.url_publica in p and "Bruno Teste" in p
        for sigilo in ("Beltrano", "Divórcio", "Família", "Ana", d["id"], "ana@teste.local"):
            assert sigilo not in p
    assert enviar(estado) == 0 and len(correio.mensagens) == 1


def test_varios_avisos_viram_um_email_so(correio, estado, contas):
    for tipo in ("comentario", "comentario", "compartilhado", "assinatura_vez"):
        avisar(estado, contas["ana"], tipo)
    assert enviar(estado) == 1
    m, = correio.mensagens
    assert m["mensagem"]["Subject"] == "AutosPDF: 4 avisos"
    corpo = texto(m)
    assert "2 comentários novos" in corpo and corpo.index("vez de assinar") < corpo.index("comentários novos")


def test_espera_antes_de_enviar_e_intervalo_entre_emails(correio, estado, contas):
    ana = contas["ana"]
    avisar(estado, ana, "comentario")
    assert notificacoes.enviar(estado.banco, estado.config) == 0       # ainda na espera de 2 minutos
    assert enviar(estado) == 1
    avisar(estado, ana, "comentario")
    assert enviar(estado) == 0                                         # a mesma pessoa, menos de 10 minutos depois
    avisar(estado, contas["bruno"], "comentario")
    assert enviar(estado) == 1                                         # outra pessoa não espera
    with estado.banco.conexao() as c:
        c.execute("UPDATE notificacoes SET enviado_em = enviado_em - interval '11 minutes' WHERE enviado_em IS NOT NULL")
    assert enviar(estado) == 1 and len(correio.mensagens) == 3


def test_o_nome_da_pessoa_nao_injeta_cabecalho_nem_html(correio, estado, contas):
    with estado.banco.conexao() as c:
        c.execute("UPDATE usuarios SET nome = %s WHERE id = %s", ("Carla\r\nBcc: x@y.test <b>oi</b>", contas["carla"].id))
    try:
        avisar(estado, contas["carla"], "comentario")
        assert enviar(estado) == 1
    finally:
        with estado.banco.conexao() as c:
            c.execute("UPDATE usuarios SET nome = 'Carla Teste' WHERE id = %s", (contas["carla"].id,))
    m, = correio.mensagens
    assert m["para"] == ["carla@teste.local"] and m["mensagem"]["Bcc"] is None
    assert "<b>oi</b>" not in m["mensagem"].get_body(("html",)).get_content()


def test_todo_tipo_tem_texto_no_singular_e_no_plural():
    for nome, t in notificacoes.TIPOS.items():
        assert t.categoria in notificacoes.CATEGORIAS and t.assunto[0].islower() and t.um.endswith(".") and "{n}" in t.varios, nome
        assert "—" not in t.um + t.varios + t.assunto
    assert {t.categoria for t in notificacoes.TIPOS.values()} == set(notificacoes.CATEGORIAS)


# ------------------------------------------------------------------ escolhas da pessoa
def test_a_pessoa_desliga_uma_categoria(correio, estado, contas):
    ana = contas["ana"]
    r = ana.patch("/api/v1/eu/notificacoes", json={"comentarios": False})
    assert r.status_code == 200, r.text
    ligadas = {c["id"]: c["ligada"] for c in ana.get("/api/v1/eu/notificacoes").json()["categorias"]}
    assert ligadas.pop("comentarios") is False and all(ligadas.values())
    assert ana.patch("/api/v1/eu/preferencias", json={"tema": "dark"}).status_code == 200    # não apaga a escolha
    avisar(estado, ana, "comentario")
    assert enviar(estado) == 0 and correio.mensagens == [] and fila(estado) == []
    avisar(estado, ana, "comentario")
    avisar(estado, ana, "compartilhado")
    assert enviar(estado) == 1 and "comentário" not in texto(correio.mensagens[0])
    assert ana.patch("/api/v1/eu/notificacoes", json={"inventada": True}).status_code == 422
    assert ana.patch("/api/v1/eu/notificacoes", json={"comentarios": "não"}).status_code == 422


def test_conta_desativada_nao_recebe(correio, estado, contas):
    avisar(estado, contas["carla"], "comentario")
    with estado.banco.conexao() as c:
        c.execute("UPDATE usuarios SET ativo = false WHERE id = %s", (contas["carla"].id,))
    try:
        assert enviar(estado) == 0 and correio.mensagens == [] and fila(estado) == []
    finally:
        with estado.banco.conexao() as c:
            c.execute("UPDATE usuarios SET ativo = true WHERE id = %s", (contas["carla"].id,))


# ------------------------------------------------------------------ falhas
@pytest.mark.parametrize("recusa,codigo", [("senha", "senha_recusada"), ("ocupado", "recusado"), ("conteudo", "recusado")])
def test_falha_do_servidor_tenta_de_novo_mais_tarde(correio, estado, contas, admin, recusa, codigo):
    correio.recusar = recusa
    avisar(estado, contas["ana"], "comentario")
    assert enviar(estado) == 0 and correio.mensagens == []
    with estado.banco.conexao() as c:
        n = c.execute("SELECT *, enviar_apos > now() + interval '30 seconds' AS depois FROM notificacoes").fetchone()
    assert (n["estado"], n["tentativas"], n["erro"], n["depois"]) == ("pendente", 1, codigo, True)
    s = admin.get("/api/v1/admin/email").json()
    assert s["pendentes"] == 1 and s["ultima_falha"]["codigo"] == codigo and "senha-do-correio" not in str(s)
    correio.recusar = ""
    assert enviar(estado) == 1 and len(correio.mensagens) == 1


def test_desiste_depois_de_muitas_tentativas(correio, estado, contas):
    correio.recusar = "ocupado"
    avisar(estado, contas["ana"], "comentario")
    for _ in range(notificacoes.MAX_TENTATIVAS + 2):
        enviar(estado)
    with estado.banco.conexao() as c:
        n = c.execute("SELECT estado, tentativas FROM notificacoes").fetchone()
    assert (n["estado"], n["tentativas"]) == ("falhou", notificacoes.MAX_TENTATIVAS)


def test_destinatario_inexistente_nao_e_tentado_de_novo_nem_segura_os_outros(correio, estado, contas):
    correio.recusar = "destinatario"
    avisar(estado, contas["ana"], "comentario")
    avisar(estado, contas["bruno"], "comentario")
    assert enviar(estado) == 0
    with estado.banco.conexao() as c:
        assert {(r["estado"], r["erro"]) for r in c.execute("SELECT estado, erro FROM notificacoes").fetchall()} == {("falhou", "destinatario_recusado")}


def test_certificado_desconhecido_nao_recebe_a_senha(correio, estado, contas):
    estado.config.smtp_ca = ""
    avisar(estado, contas["ana"], "comentario")
    assert enviar(estado) == 0 and correio.logins == [] and correio.mensagens == []
    with estado.banco.conexao() as c:
        assert c.execute("SELECT erro FROM notificacoes").fetchone()["erro"] == "certificado_invalido"


def test_servidor_sem_starttls_nao_recebe_a_senha_em_claro(correio, estado, contas):
    correio.seguranca = "nenhuma"   # o servidor não oferece; a plataforma continua exigindo
    avisar(estado, contas["ana"], "comentario")
    assert enviar(estado) == 0 and correio.logins == [] and correio.mensagens == []
    with estado.banco.conexao() as c:
        assert c.execute("SELECT erro FROM notificacoes").fetchone()["erro"] == "sem_cifra"


def test_tls_desde_o_comeco(correio, estado, contas):
    outro = SmtpSimulado("tls").iniciar()
    outro.configurar(estado.config)
    try:
        avisar(estado, contas["ana"], "comentario")
        assert enviar(estado) == 1 and outro.mensagens[0]["cifrado"]
    finally:
        outro.parar()


def test_dois_servidores_ao_mesmo_tempo_nao_repetem_o_email(correio, estado, contas):
    for u in ("ana", "bruno", "carla"):
        for _ in range(3):
            avisar(estado, contas[u], "comentario")
    vencer_espera(estado)
    barreira, enviados = threading.Barrier(3), []

    def um():
        barreira.wait()
        enviados.append(notificacoes.enviar(estado.banco, estado.config))
    ts = [threading.Thread(target=um) for _ in range(3)]
    [t.start() for t in ts], [t.join(30) for t in ts]
    assert sum(enviados) == 3 and sorted(m["para"][0] for m in correio.mensagens) == ["ana@teste.local", "bruno@teste.local", "carla@teste.local"]


def test_a_limpeza_apaga_o_antigo_e_o_que_ficou_parado(correio, estado, contas):
    for dias, situacao in ((100, "enviado"), (10, "enviado"), (4, "pendente"), (1, "pendente")):
        with estado.banco.conexao() as c:
            c.execute("INSERT INTO notificacoes (usuario_id, tipo, estado, criado_em) VALUES (%s, 'comentario', %s, now() - make_interval(days => %s))",
                      (contas["ana"].id, situacao, dias))
    assert notificacoes.limpar(estado.banco) == 2
    with estado.banco.conexao() as c:
        assert c.execute("SELECT count(*) AS n FROM notificacoes").fetchone()["n"] == 2


# ------------------------------------------------------------------ administração
def test_a_administracao_ve_o_estado_e_manda_um_teste_so_para_si(correio, estado, admin, contas):
    s = admin.get("/api/v1/admin/email").json()
    assert s["ligado"] and s["remetente"] == "AutosPDF <avisos@escritorio.test>" and s["seguranca"] == "starttls" and "senha" not in s
    r = admin.post("/api/v1/admin/email/teste")
    assert r.status_code == 200, r.text
    assert correio.mensagens[0]["para"] == ["admin@teste.local"] and correio.mensagens[0]["mensagem"]["Subject"] == "AutosPDF: e-mail de teste"
    correio.recusar = "senha"
    r = admin.post("/api/v1/admin/email/teste")
    assert r.status_code == 502 and r.json()["erro"]["codigo"] == "senha_recusada"
    assert contas["ana"].get("/api/v1/admin/email").status_code == 403 and contas["ana"].post("/api/v1/admin/email/teste").status_code == 403
    with estado.banco.conexao() as c:
        r = c.execute("SELECT resultado, detalhe FROM auditoria WHERE acao = 'email.testar' ORDER BY id DESC LIMIT 2").fetchall()
    assert [x["resultado"] for x in r] == ["falha", "sucesso"] and r[0]["detalhe"] == {"codigo": "senha_recusada"}


def test_a_configuracao_em_vigor_diz_o_que_sai_para_fora(correio, estado, admin):
    assert admin.get("/api/v1/configuracoes").json()["envio_externo"] == "ligado: notificações por e-mail"
    estado.config.smtp_servidor = ""
    assert admin.get("/api/v1/configuracoes").json()["envio_externo"] == "desativado"
    estado.config.ia_provedor, estado.config.ia_envio_externo = "anthropic", True
    try:
        assert admin.get("/api/v1/configuracoes").json()["envio_externo"] == "ligado: assistente de IA"
    finally:
        estado.config.ia_provedor, estado.config.ia_envio_externo = "desligado", False


def test_teste_com_o_email_desligado(estado, admin):
    assert admin.get("/api/v1/admin/email").json()["ligado"] is False
    assert admin.post("/api/v1/admin/email/teste").status_code == 409


# ------------------------------------------------------------------ configuração
def _ambiente(monkeypatch, tmp_path, **v):
    senha = tmp_path / "senha.txt"
    senha.write_text("segredo\n", encoding="utf-8")
    base = {"URL_BANCO": "postgresql://x", "SMTP_SERVIDOR": "smtp.escritorio.test", "SMTP_USUARIO": "u", "SMTP_SENHA_ARQUIVO": str(senha), "SMTP_REMETENTE": "AutosPDF <a@b.test>"}
    for k, x in {**base, **v}.items():
        monkeypatch.setenv("AUTOSPDF_" + k, x)


def test_configuracao_pelo_ambiente(monkeypatch, tmp_path):
    _ambiente(monkeypatch, tmp_path)
    c = carregar()
    assert (c.smtp_servidor, c.smtp_porta, c.smtp_seguranca, c.smtp_senha) == ("smtp.escritorio.test", 587, "starttls", "segredo")
    monkeypatch.setenv("AUTOSPDF_SMTP_SEGURANCA", "tls")
    assert carregar().smtp_porta == 465


@pytest.mark.parametrize("v,parte", [
    ({"SMTP_SEGURANCA": "talvez"}, "SMTP_SEGURANCA"),
    ({"SMTP_REMETENTE": "sem endereço"}, "SMTP_REMETENTE"),
    ({"SMTP_REMETENTE": "a@b.test\nBcc: x@y.test"}, "SMTP_REMETENTE"),
    ({"SMTP_REMETENTE": ""}, "SMTP_REMETENTE"),
    ({"SMTP_SEGURANCA": "nenhuma"}, "SMTP_USUARIO"),     # a senha iria em claro
    ({"SMTP_SENHA_ARQUIVO": ""}, "smtp_senha"),
])
def test_configuracao_perigosa_ou_errada_nao_sobe(monkeypatch, tmp_path, v, parte):
    _ambiente(monkeypatch, tmp_path, **v)
    with pytest.raises(ValueError, match=parte):
        carregar()


def test_compose_nasce_desligado_e_so_a_plataforma_tem_a_senha():
    import yaml

    base = (RAIZ / "compose.yaml").read_text(encoding="utf-8")
    assert "SMTP" not in base
    s = yaml.safe_load((RAIZ / "compose.email.yaml").read_text(encoding="utf-8"))
    assert set(s["services"]) == {"plataforma", "trabalhador"}
    assert s["services"]["plataforma"]["secrets"] == ["smtp_senha", "smtp_ca"] and "secrets" not in s["services"]["trabalhador"]
    assert set(s["services"]["trabalhador"]["environment"]) == {"AUTOSPDF_SMTP_SERVIDOR", "AUTOSPDF_SMTP_REMETENTE"}
    segredos = (RAIZ / "scripts" / "gerar-segredos.sh").read_text(encoding="utf-8")
    assert "smtp_senha.txt" in segredos and "smtp_ca.pem" in segredos
    exemplo = (RAIZ / ".env.example").read_text(encoding="utf-8")
    citadas = set(re.findall(r"AUTOSPDF_SMTP_[A-Z]+", (RAIZ / "compose.email.yaml").read_text(encoding="utf-8")))
    assert {x for x in citadas if not x.endswith(("ARQUIVO", "_CA", "_SENHA"))} <= set(re.findall(r"AUTOSPDF_SMTP_[A-Z]+", exemplo))
    assert "compose.email.yaml" in (RAIZ / "scripts" / "pacote_offline.py").read_text(encoding="utf-8")


def test_a_fila_nao_vai_na_copia_de_seguranca():
    """Uma cópia restaurada em outra máquina não pode mandar e-mails de verdade."""
    from autospdf import backup
    assert "notificacoes" in backup.FORA_DA_COPIA and "notificacoes" not in backup.TABELAS
