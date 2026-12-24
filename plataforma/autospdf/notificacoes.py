"""Notificações por e-mail (ADR 89), desligadas até a administração configurar um servidor SMTP (compose.email.yaml).

Quem gera o aviso (a plataforma ou o trabalhador) só grava na fila, na mesma transação do que aconteceu. Quem envia é uma linha de
execução da plataforma, a única parte com saída para a internet. O e-mail diz o que aconteceu e onde olhar, sem nome de arquivo, pasta ou
pessoa: a caixa de entrada fica fora do controle da instalação. Os avisos de alguns minutos vão juntos num e-mail só.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
import threading
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from html import escape

from .autorizacao import PODE_LER
from .config import endereco_remetente

log = logging.getLogger("autospdf.notificacoes")

ESPERA_S = 120                 # junta o que acontece em seguida num e-mail só
INTERVALO_PESSOA_S = 600       # no máximo um e-mail a cada 10 minutos para cada pessoa
DEMORADO_S = 120               # abaixo disso a pessoa ainda está olhando a tela
RESERVA_S = 300                # se o servidor cair no meio do envio, outro tenta depois disso
REPETIR_S = (60, 300, 900, 3600, 3 * 3600, 6 * 3600, 12 * 3600)
MAX_TENTATIVAS = len(REPETIR_S) + 1
TIMEOUT_S = 20
GUARDAR_DIAS, PARADO_DIAS = 90, 3
AVISOS_CERTIFICADO = (7, 30)   # dias antes do vencimento


@dataclass(frozen=True)
class Tipo:
    categoria: str
    assunto: str
    um: str
    varios: str


CATEGORIAS = {
    "assinaturas": ("Pedidos de assinatura", "Quando chega a sua vez de assinar, um dia antes do prazo, e quando um pedido seu é concluído ou recusado."),
    "compartilhamentos": ("Arquivos compartilhados com você", "Quando alguém dá acesso a um arquivo a você ou à sua equipe."),
    "comentarios": ("Comentários", "Quando alguém comenta em um arquivo seu ou responde a uma conversa em que você escreveu."),
    "automacoes": ("Pastas monitoradas", "Quando a automação de uma pasta não roda em um arquivo que chegou, ou termina com falha."),
    "trabalhos": ("Trabalhos demorados", "Quando um trabalho que você pediu na tela leva mais de 2 minutos: ao terminar ou ao falhar."),
    "certificados": ("Certificados perto do vencimento", "30 dias e 7 dias antes de um certificado seu vencer."),
}
# Na ordem em que aparecem no e-mail: primeiro o que pede uma ação.
TIPOS = {
    "assinatura_vez": Tipo("assinaturas", "é a sua vez de assinar", "É a sua vez de assinar um documento. Veja em Atividade, Assinaturas.",
                           "É a sua vez de assinar {n} documentos. Veja em Atividade, Assinaturas."),
    "assinatura_prazo": Tipo("assinaturas", "um pedido de assinatura vence em breve",
                             "O prazo de um documento que espera a sua assinatura termina em menos de um dia. Veja em Atividade, Assinaturas.",
                             "O prazo de {n} documentos que esperam a sua assinatura termina em menos de um dia. Veja em Atividade, Assinaturas."),
    "certificado_vencendo": Tipo("certificados", "um certificado seu vence em breve", "Um certificado digital seu vence em breve. Veja a data em Conta, Certificados.",
                                 "{n} certificados digitais seus vencem em breve. Veja as datas em Conta, Certificados."),
    "automacao_assinado": Tipo("automacoes", "uma automação não rodou",
                               "Chegou um PDF com assinatura digital a uma pasta monitorada, e a automação não rodou para não invalidar a assinatura. "
                               "Se quiser seguir, execute a automação à mão nesse arquivo ou ligue nela a opção de processar PDFs assinados.",
                               "Chegaram {n} PDFs com assinatura digital a uma pasta monitorada, e a automação não rodou para não invalidar as assinaturas. "
                               "Se quiser seguir, execute a automação à mão nesses arquivos ou ligue nela a opção de processar PDFs assinados."),
    "automacao_nao_executada": Tipo("automacoes", "uma automação não rodou",
                                    "A automação de uma pasta monitorada não rodou em um arquivo que chegou. Veja o motivo em Atividade, Meu histórico.",
                                    "A automação de uma pasta monitorada não rodou em {n} arquivos que chegaram. Veja o motivo em Atividade, Meu histórico."),
    "automacao_falhou": Tipo("automacoes", "uma automação falhou", "A automação de uma pasta monitorada falhou em um arquivo. Veja o motivo em Atividade, Trabalhos.",
                             "A automação de uma pasta monitorada falhou em {n} arquivos. Veja os motivos em Atividade, Trabalhos."),
    "trabalho_falhou": Tipo("trabalhos", "um trabalho falhou", "Um trabalho demorado que você pediu falhou. Veja o motivo em Atividade, Trabalhos.",
                            "{n} trabalhos demorados que você pediu falharam. Veja os motivos em Atividade, Trabalhos."),
    "assinatura_recusada": Tipo("assinaturas", "um pedido de assinatura foi recusado", "Um pedido de assinatura seu foi recusado. Veja em Atividade, Assinaturas.",
                                "{n} pedidos de assinatura seus foram recusados. Veja em Atividade, Assinaturas."),
    "assinatura_concluida": Tipo("assinaturas", "um pedido de assinatura foi concluído", "Todos assinaram um documento que você enviou. Veja em Atividade, Assinaturas.",
                                 "Todos assinaram {n} documentos que você enviou. Veja em Atividade, Assinaturas."),
    "compartilhado": Tipo("compartilhamentos", "um arquivo foi compartilhado com você", "Um arquivo foi compartilhado com você. Veja em Compartilhados.",
                          "{n} arquivos foram compartilhados com você. Veja em Compartilhados."),
    "comentario": Tipo("comentarios", "um comentário novo", "Há um comentário novo em um arquivo ou conversa de que você participa.",
                       "Há {n} comentários novos em arquivos ou conversas de que você participa."),
    "trabalho_concluido": Tipo("trabalhos", "um trabalho terminou", "Um trabalho demorado que você pediu terminou. Veja em Atividade, Trabalhos.",
                               "{n} trabalhos demorados que você pediu terminaram. Veja em Atividade, Trabalhos."),
}
FALHAS = {
    "sem_conexao": "A plataforma não conseguiu falar com o servidor de e-mail. Confira o endereço, a porta e o firewall.",
    "certificado_invalido": "O certificado do servidor de e-mail não é confiável. Confira o endereço ou informe a autoridade certificadora da sua rede.",
    "sem_cifra": "O servidor de e-mail não oferece STARTTLS nesta porta. Confira a porta e o tipo de segurança.",
    "senha_recusada": "O servidor de e-mail recusou o usuário ou a senha.",
    "remetente_recusado": "O servidor de e-mail recusou o endereço do remetente.",
    "destinatario_recusado": "O servidor de e-mail recusou o endereço de quem recebe.",
    "recusado": "O servidor de e-mail recusou a mensagem.",
}


class ErroEmail(Exception):
    """`codigo` está em FALHAS. A resposta do servidor de e-mail não é guardada: ela costuma repetir o endereço da pessoa."""
    def __init__(self, codigo: str, *, definitivo: bool = False) -> None:
        super().__init__(codigo)
        self.codigo, self.mensagem, self.definitivo = codigo, FALHAS[codigo], definitivo


# ------------------------------------------------------------------ geração dos avisos
def avisar(c, config, usuario_id, tipo: str, *, chave: str | None = None) -> None:
    """Põe um aviso na fila, na transação de quem chama. Sem servidor de e-mail configurado, não faz nada."""
    if config.smtp_servidor:
        assert tipo in TIPOS, tipo
        c.execute("""INSERT INTO notificacoes (usuario_id, tipo, chave, enviar_apos) VALUES (%s, %s, %s, now() + make_interval(secs => %s))
                     ON CONFLICT (chave) DO NOTHING""", (usuario_id, tipo, chave, ESPERA_S))


def do_compartilhamento(c, config, *, autor_id, usuario_id=None, equipe_id=None) -> None:
    if usuario_id is not None:
        avisar(c, config, usuario_id, "compartilhado")
    elif equipe_id is not None and config.smtp_servidor:
        for m in c.execute("SELECT usuario_id FROM membros_equipe WHERE equipe_id = %s AND usuario_id <> %s", (equipe_id, autor_id)).fetchall():
            avisar(c, config, m["usuario_id"], "compartilhado")


def do_comentario(c, config, comentario: dict, dono_id) -> None:
    """O dono do arquivo e quem já escreveu na mesma conversa, menos o autor e quem não lê mais o arquivo."""
    if not config.smtp_servidor:
        return
    raiz = comentario["resposta_a"]
    pessoas = {dono_id} | {r["autor_id"] for r in c.execute(
        "SELECT DISTINCT autor_id FROM comentarios WHERE (id = %s OR resposta_a = %s) AND excluido_em IS NULL", (raiz, raiz)).fetchall()}
    for u in sorted(pessoas - {comentario["autor_id"]}, key=str):
        if c.execute(f"SELECT 1 FROM documentos d WHERE d.id = %(d)s AND {PODE_LER}", {"d": comentario["documento_id"], "u": u}).fetchone():
            avisar(c, config, u, "comentario")


def do_pedido(c, config, pedido: dict, situacao: str, autor_id) -> None:
    """Depois de criar, assinar ou recusar: avisa quem está na vez ou, no fim, quem pediu. Ninguém é avisado do que ele mesmo fez."""
    if situacao == "aberto":
        vez = c.execute("SELECT usuario_id FROM pedido_signatarios WHERE pedido_id = %s AND estado = 'pendente'", (pedido["id"],)).fetchone()
        if vez and str(vez["usuario_id"]) != str(autor_id):
            avisar(c, config, vez["usuario_id"], "assinatura_vez")
    elif str(pedido["criado_por"]) != str(autor_id):
        avisar(c, config, pedido["criado_por"], "assinatura_concluida" if situacao == "concluido" else "assinatura_recusada")


def do_trabalho(c, config, t: dict, *, falhou: bool) -> None:
    if t["origem"] == "pasta":
        if falhou:
            avisar(c, config, t["solicitante_id"], "automacao_falhou")
    elif t["origem"] == "pessoa" and t["chave_id"] is None and (datetime.now(timezone.utc) - t["criado_em"]).total_seconds() >= DEMORADO_S:
        avisar(c, config, t["solicitante_id"], "trabalho_falhou" if falhou else "trabalho_concluido")


def varrer(banco, config) -> None:
    """O que depende da data, e não de alguém fazer algo. Roda na manutenção; a chave impede o aviso repetido."""
    if not config.smtp_servidor:
        return
    with banco.conexao() as c:
        for r in c.execute("""SELECT id, usuario_id, valido_ate - now() AS falta FROM certificados
                               WHERE removido_em IS NULL AND valido_ate BETWEEN now() AND now() + make_interval(days => %(d)s)
                              UNION ALL SELECT id, titular_id, valido_ate - now() FROM token_certificados
                               WHERE removido_em IS NULL AND valido_ate BETWEEN now() AND now() + make_interval(days => %(d)s)""",
                           {"d": max(AVISOS_CERTIFICADO)}).fetchall():
            faixa = next(d for d in AVISOS_CERTIFICADO if r["falta"].total_seconds() <= d * 86400)
            avisar(c, config, r["usuario_id"], "certificado_vencendo", chave=f"certificado:{r['id']}:{faixa}")
        for r in c.execute("""SELECT p.id, s.ordem, s.usuario_id FROM pedidos_assinatura p JOIN pedido_signatarios s ON s.pedido_id = p.id
                               WHERE p.estado = 'aberto' AND s.estado = 'pendente' AND p.prazo BETWEEN now() AND now() + interval '1 day'""").fetchall():
            avisar(c, config, r["usuario_id"], "assinatura_prazo", chave=f"prazo:{r['id']}:{r['ordem']}")


# ------------------------------------------------------------------ a mensagem
def _saudacao(nome: str) -> str:
    return " ".join((nome or "").split())[:200]


def _montar(config, para: str, assunto: str, nome: str, linhas: list[str], rodape: str) -> EmailMessage:
    remetente = endereco_remetente(config.smtp_remetente)
    m = EmailMessage()
    m["From"], m["To"] = remetente, Address(addr_spec=para)
    m["Subject"] = f"AutosPDF: {assunto}"
    m["Date"] = format_datetime(datetime.now(timezone.utc))
    m["Message-ID"] = make_msgid(domain=remetente.domain)
    m["Auto-Submitted"], m["X-Auto-Response-Suppress"] = "auto-generated", "All"
    ola, url = f"Olá, {_saudacao(nome)}." if _saudacao(nome) else "Olá.", config.url_publica
    m.set_content("\n".join([ola, "", *(f"- {x}" for x in linhas), "", f"Abrir o AutosPDF: {url}", "", rodape]) + "\n")
    m.add_alternative(f"""<!DOCTYPE html><html lang="pt-BR"><body style="margin:0;padding:24px;background:#f3f4f6;font-family:Arial,sans-serif;color:#1f2937">
<div style="max-width:560px;margin:0 auto;padding:24px;background:#ffffff;border:1px solid #e5e7eb;border-radius:8px">
<p style="margin:0 0 16px;font-size:16px">{escape(ola)}</p>
<ul style="margin:0 0 20px;padding-left:20px;font-size:15px;line-height:1.5">{"".join(f'<li style="margin-bottom:8px">{escape(x)}</li>' for x in linhas)}</ul>
<p style="margin:0 0 20px"><a href="{escape(url)}" style="display:inline-block;padding:10px 18px;background:#1d4ed8;color:#ffffff;text-decoration:none;border-radius:6px;font-size:15px">Abrir o AutosPDF</a></p>
<p style="margin:0;font-size:13px;line-height:1.5;color:#6b7280">{escape(rodape)}</p>
</div></body></html>
""", subtype="html")
    return m


RODAPE = ("Por segurança, este e-mail não traz nomes de arquivos, pastas nem de outras pessoas. Para escolher o que receber, abra Conta, Notificações. "
          "Mensagem automática: as respostas não são lidas.")


def _mensagem(config, pessoa: dict, contagem: Counter) -> EmailMessage:
    linhas = [t.um if contagem[k] == 1 else t.varios.format(n=contagem[k]) for k, t in TIPOS.items() if contagem[k]]
    total = contagem.total()
    assunto = next(t.assunto for k, t in TIPOS.items() if contagem[k]) if total == 1 else f"{total} avisos"
    return _montar(config, pessoa["email"], assunto, pessoa["nome"], linhas, RODAPE)


# ------------------------------------------------------------------ envio
def _entregar(config, m: EmailMessage) -> None:
    try:
        contexto = ssl.create_default_context()
        if config.smtp_ca:
            contexto.load_verify_locations(config.smtp_ca)
        dominio = endereco_remetente(config.smtp_remetente).domain   # sem isto, o nome interno do contêiner iria na saudação
        if config.smtp_seguranca == "tls":
            s = smtplib.SMTP_SSL(config.smtp_servidor, config.smtp_porta, timeout=TIMEOUT_S, context=contexto, local_hostname=dominio)
        else:
            s = smtplib.SMTP(config.smtp_servidor, config.smtp_porta, timeout=TIMEOUT_S, local_hostname=dominio)
        with closing(s):
            if config.smtp_seguranca == "starttls":
                s.starttls(context=contexto)
            if config.smtp_usuario:
                s.login(config.smtp_usuario, config.smtp_senha)
            s.send_message(m)
            try:
                s.quit()
            except (smtplib.SMTPException, OSError):
                pass   # a mensagem já foi aceita
    except smtplib.SMTPAuthenticationError:
        raise ErroEmail("senha_recusada") from None
    except smtplib.SMTPNotSupportedError:
        raise ErroEmail("sem_cifra") from None
    except smtplib.SMTPSenderRefused as e:
        raise ErroEmail("remetente_recusado" if e.smtp_code >= 500 else "recusado") from None
    except smtplib.SMTPRecipientsRefused as e:
        raise ErroEmail("destinatario_recusado", definitivo=all(cod >= 500 for cod, _ in e.recipients.values())) from None
    except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected):
        raise ErroEmail("sem_conexao") from None
    except smtplib.SMTPException:
        raise ErroEmail("recusado") from None
    except ssl.SSLCertVerificationError:
        raise ErroEmail("certificado_invalido") from None
    except OSError:
        raise ErroEmail("sem_conexao") from None


def testar(config, para: str, nome: str) -> None:
    """Manda na hora o e-mail de teste da administração; ErroEmail diz o que falhou."""
    _entregar(config, _montar(config, para, "e-mail de teste", nome, ["O envio de e-mails do AutosPDF está funcionando."],
                              "Você recebeu esta mensagem porque pediu um teste em Admin, Configurações."))


def _reservar(c) -> list[dict]:
    """Os avisos vencidos de uma pessoa, com os que ainda esperavam. A reserva vale RESERVA_S e não segura a transação durante o envio.
    Uma reserva por vez: dois servidores juntos dividiriam os avisos da mesma pessoa em dois e-mails."""
    c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("notificacoes",))
    return c.execute("""
        WITH pessoa AS (
            SELECT n.usuario_id FROM notificacoes n
             WHERE n.estado = 'pendente' AND n.enviar_apos <= now()
               AND NOT EXISTS (SELECT 1 FROM notificacoes e WHERE e.usuario_id = n.usuario_id AND e.enviado_em > now() - make_interval(secs => %(i)s))
             ORDER BY n.enviar_apos LIMIT 1),
        alvo AS (
            SELECT id FROM notificacoes WHERE usuario_id = (SELECT usuario_id FROM pessoa) AND estado = 'pendente'
               AND (enviar_apos <= now() OR tentativas = 0))
        UPDATE notificacoes n SET tentativas = n.tentativas + 1, tentado_em = now(), enviar_apos = now() + make_interval(secs => %(r)s)
          FROM alvo, usuarios u WHERE n.id = alvo.id AND u.id = n.usuario_id
        RETURNING n.id, n.tipo, n.tentativas, u.email, u.nome, u.ativo, u.preferencias""", {"i": INTERVALO_PESSOA_S, "r": RESERVA_S}).fetchall()


def ligadas(preferencias: dict | None) -> dict[str, bool]:
    escolhas = (preferencias or {}).get("notificacoes") or {}
    return {k: escolhas.get(k) is not False for k in CATEGORIAS}


def enviar(banco, config) -> int:
    """Uma passada: um e-mail para cada pessoa com avisos vencidos. Devolve quantos e-mails saíram."""
    saiu = 0
    while config.smtp_servidor:
        with banco.conexao() as c:
            itens = _reservar(c)
            if not itens:
                break
            quer = ligadas(itens[0]["preferencias"])
            vale = [n for n in itens if n["ativo"] and n["tipo"] in TIPOS and quer[TIPOS[n["tipo"]].categoria]]
            c.execute("UPDATE notificacoes SET estado = 'descartado' WHERE id = ANY(%s)", ([n["id"] for n in itens if n not in vale],))
        if not vale:
            continue
        ids = [n["id"] for n in vale]
        try:
            _entregar(config, _mensagem(config, vale[0], Counter(n["tipo"] for n in vale)))
        except Exception as ex:
            erro = ex if isinstance(ex, ErroEmail) else ErroEmail("recusado", definitivo=True)
            n = max(x["tentativas"] for x in vale)
            log.warning("e-mail não enviado: %s (tentativa %s)", erro.codigo if ex is erro else type(ex).__name__, n)
            with banco.conexao() as c:
                c.execute("""UPDATE notificacoes SET erro = %s, estado = CASE WHEN %s OR tentativas >= %s THEN 'falhou' ELSE estado END,
                                    enviar_apos = now() + make_interval(secs => %s) WHERE id = ANY(%s)""",
                          (erro.codigo, erro.definitivo, MAX_TENTATIVAS, REPETIR_S[min(n, len(REPETIR_S)) - 1], ids))
            if not erro.definitivo:
                break   # o problema é do servidor de e-mail, não desta pessoa: os outros esperam a próxima passada
            continue
        with banco.conexao() as c:
            c.execute("UPDATE notificacoes SET estado = 'enviado', enviado_em = now(), erro = NULL WHERE id = ANY(%s)", (ids,))
        saiu += 1
    return saiu


def iniciar(banco, config, parar: threading.Event, intervalo_s: int = 30) -> threading.Thread | None:
    if not config.smtp_servidor:
        return None

    def laco() -> None:
        while not parar.wait(intervalo_s):
            try:
                enviar(banco, config)
            except Exception:
                log.exception("falha no envio das notificações")

    th = threading.Thread(target=laco, name="notificacoes", daemon=True)
    th.start()
    return th


# ------------------------------------------------------------------ manutenção e administração
def limpar(banco) -> int:
    """Apaga o que já serviu e o que ficou parado (e-mail desligado no meio do caminho): um aviso de dias atrás só confunde."""
    with banco.conexao() as c:
        return c.execute("""DELETE FROM notificacoes WHERE criado_em < now() - make_interval(days => %s)
                               OR (estado = 'pendente' AND criado_em < now() - make_interval(days => %s))""", (GUARDAR_DIAS, PARADO_DIAS)).rowcount


def situacao(c, config) -> dict:
    n = c.execute("""SELECT count(*) FILTER (WHERE estado = 'pendente') AS pendentes,
                            count(*) FILTER (WHERE enviado_em > now() - interval '1 day') AS enviados_24h,
                            count(*) FILTER (WHERE estado = 'falhou' AND tentado_em > now() - interval '1 day') AS falhas_24h,
                            max(enviado_em) AS ultimo_envio FROM notificacoes""").fetchone()
    f = c.execute("SELECT erro, tentado_em FROM notificacoes WHERE erro IS NOT NULL ORDER BY tentado_em DESC LIMIT 1").fetchone()
    return {"ligado": bool(config.smtp_servidor), "servidor": config.smtp_servidor, "porta": config.smtp_porta, "seguranca": config.smtp_seguranca,
            "remetente": config.smtp_remetente, "com_login": bool(config.smtp_usuario),
            "pendentes": n["pendentes"], "avisos_enviados_24h": n["enviados_24h"], "avisos_perdidos_24h": n["falhas_24h"],
            "ultimo_envio": n["ultimo_envio"].isoformat() if n["ultimo_envio"] else None,
            "ultima_falha": {"codigo": f["erro"], "mensagem": FALHAS[f["erro"]], "em": f["tentado_em"].isoformat()} if f else None}
