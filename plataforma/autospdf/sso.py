"""Login único (ADR 58): fluxos de entrada presos ao navegador e ligação de identidades externas às contas.

Cada login guarda, por 10 minutos e para um único uso, o hash do estado e o hash de um segredo que vai num cookie
próprio (`autospdf_sso`, HttpOnly, SameSite=Lax, só em /api/v1/sso/). O retorno do provedor só vale no navegador que
começou o login: isso impede que alguém faça outra pessoa entrar na conta dele (CSRF de login).

A conta é encontrada pelo par emissor + sujeito. O e-mail só serve na primeira vez, para ligar a identidade a uma
conta já cadastrada (ou criar uma, se a administração ligou `sso_criar_contas`). Uma conta já ligada a uma identidade
do mesmo provedor não aceita outra: se o provedor der o mesmo e-mail a outra pessoa, ela não entra na conta antiga.
Papel e equipes continuam definidos no AutosPDF; o provedor nunca cria administradores.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from . import contas
from .adaptadores import oidc
from .adaptadores.oidc import Identidade  # o SAML devolve a mesma forma

VALIDADE_FLUXO = timedelta(minutes=10)
VALIDADE_BILHETE = timedelta(minutes=1)
COOKIE = "autospdf_sso"
CAMINHO_COOKIE = "/api/v1/sso/"
PROTOCOLOS = {"oidc": "OpenID Connect", "saml": "SAML 2.0"}


class ErroSSO(Exception):
    def __init__(self, codigo: str, mensagem: str, usuario_id=None):
        super().__init__(mensagem)
        self.codigo = codigo
        self.usuario_id = usuario_id


def _hash(valor: str) -> str:
    return hashlib.sha256(valor.encode()).hexdigest()


# ------------------------------------------------------------------ configuração
def oidc_habilitado(config) -> bool:
    return bool(config.oidc_emissor and config.oidc_client_id and config.oidc_client_secret) \
        and oidc.emissor_aceito(config.oidc_emissor)


def saml_habilitado(config) -> bool:
    return bool(config.saml_idp_entidade and config.saml_idp_url and config.saml_idp_cert) \
        and oidc.endereco_aceito(config.saml_idp_url)


def provedores(config) -> dict:
    """O que a tela de login precisa saber; nada de endereços, identificadores ou segredos do provedor."""
    lista = []
    if oidc_habilitado(config):
        lista.append({"id": "oidc", "nome": config.oidc_nome, "url": "/api/v1/sso/oidc/entrar"})
    if saml_habilitado(config):
        lista.append({"id": "saml", "nome": config.saml_nome, "url": "/api/v1/sso/saml/entrar"})
    return {"provedores": lista, "senha": "admin" if config.sso_exclusivo and lista else "todos"}


def senha_permitida(config, papel: str) -> bool:
    return papel == "admin" or provedores(config)["senha"] == "todos"


def redirect_uri(config) -> str:
    return f"{config.url_publica}/api/v1/sso/oidc/retorno"


def saml_sp_entidade(config) -> str:
    return config.saml_sp_entidade or f"{config.url_publica}/api/v1/sso/saml/metadados"


def saml_acs(config) -> str:
    return f"{config.url_publica}/api/v1/sso/saml/acs"


def cliente_oidc(config, cache: oidc.Cache, transporte) -> oidc.ClienteOIDC:
    return oidc.ClienteOIDC(config.oidc_emissor, config.oidc_client_id, config.oidc_client_secret, cache=cache,
                            transporte=transporte, ca=config.sso_ca, timeout_s=config.sso_timeout_s)


# ------------------------------------------------------------------ fluxos
def novo_fluxo(c, chaveiro, protocolo: str, chave: str, dados: dict) -> str:
    """Guarda o login começado; devolve o segredo do navegador (para o cookie)."""
    navegador = secrets.token_urlsafe(32)
    eh = _hash(chave)
    c.execute("DELETE FROM fluxos_sso WHERE expira_em < now()")
    c.execute("""INSERT INTO fluxos_sso (estado_hash, protocolo, navegador_hash, dados_selados, expira_em)
                 VALUES (%s, %s, %s, %s, %s)""",
              (eh, protocolo, _hash(navegador), chaveiro.selar(json.dumps(dados), f"sso:{protocolo}:{eh}"),
               datetime.now(timezone.utc) + VALIDADE_FLUXO))
    return navegador


def retirar_fluxo(c, protocolo: str, chave: str | None) -> dict | None:
    """Apaga o fluxo (uso único) e devolve a linha se ainda valia. Não confere o navegador."""
    if not chave or len(chave) > 300:
        return None
    lin = c.execute("DELETE FROM fluxos_sso WHERE estado_hash = %s AND protocolo = %s RETURNING *",
                    (_hash(chave), protocolo)).fetchone()
    if lin is None or lin["expira_em"] < datetime.now(timezone.utc):
        return None
    return lin


def consumir_fluxo(c, chaveiro, protocolo: str, chave: str | None, navegador: str | None) -> dict | None:
    """Apaga o fluxo (uso único, mesmo quando o navegador não confere) e devolve os dados se tudo valer."""
    lin = retirar_fluxo(c, protocolo, chave)
    if lin is None or not navegador or not hmac.compare_digest(_hash(navegador), lin["navegador_hash"]):
        return None
    return json.loads(chaveiro.abrir(lin["dados_selados"], f"sso:{protocolo}:{lin['estado_hash']}"))


def registrar_assercao(c, emissor: str, id_assercao: str, expira) -> bool:
    """Guarda o ID da asserção até ela vencer. Falso se ela já tinha sido usada."""
    c.execute("DELETE FROM assercoes_sso WHERE expira_em < now()")
    return c.execute("INSERT INTO assercoes_sso (id_hash, expira_em) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                     (_hash(f"{emissor}\n{id_assercao}"), expira)).rowcount == 1


def novo_bilhete(c, protocolo: str, usuario_id, navegador_hash: str) -> str:
    bilhete = secrets.token_urlsafe(32)
    c.execute("DELETE FROM bilhetes_sso WHERE expira_em < now()")
    c.execute("INSERT INTO bilhetes_sso (bilhete_hash, navegador_hash, usuario_id, protocolo, expira_em) VALUES (%s, %s, %s, %s, %s)",
              (_hash(bilhete), navegador_hash, usuario_id, protocolo, datetime.now(timezone.utc) + VALIDADE_BILHETE))
    return bilhete


def consumir_bilhete(c, bilhete: str | None, navegador: str | None) -> dict | None:
    """Troca o bilhete (uso único). A conta fica travada até o fim da transação: se a administração estiver desfazendo a
    ligação agora, o bilhete já não existe quando a trava é obtida, ou a sessão aberta aqui é encerrada por ela em seguida."""
    if not bilhete or len(bilhete) > 300:
        return None
    dono = c.execute("SELECT usuario_id FROM bilhetes_sso WHERE bilhete_hash = %s", (_hash(bilhete),)).fetchone()
    if dono is None:
        return None
    contas.travar(c, dono["usuario_id"])
    lin = c.execute("DELETE FROM bilhetes_sso WHERE bilhete_hash = %s RETURNING *", (_hash(bilhete),)).fetchone()
    if lin is None or lin["expira_em"] < datetime.now(timezone.utc):
        return None
    if not navegador or not hmac.compare_digest(_hash(navegador), lin["navegador_hash"]):
        return None
    return lin


# ------------------------------------------------------------------ contas
def _dominios(config) -> list[str]:
    return [d.strip().lower().lstrip("@") for d in (config.sso_dominios or "").split(",") if d.strip()]


def _conta_ligada(c, protocolo: str, ident: Identidade) -> dict | None:
    """Conta já ligada a esta identidade, travada. A ligação é lida de novo depois da trava: enquanto se esperava por ela, a
    administração pode ter desfeito a ligação, e a primeira leitura ainda a mostraria."""
    consulta = """SELECT u.* FROM identidades_sso i JOIN usuarios u ON u.id = i.usuario_id
                   WHERE i.protocolo = %s AND i.emissor = %s AND i.sujeito = %s"""
    chave = (protocolo, ident.emissor, ident.sujeito)
    antes = c.execute(consulta, chave).fetchone()
    if antes is None:
        return None
    contas.travar(c, antes["id"])
    depois = c.execute(consulta, chave).fetchone()
    return depois if depois is not None and depois["id"] == antes["id"] else None


def vincular_pelo_operador(c, config, *, email: str, sujeito: str) -> tuple[dict, bool]:
    """Liga uma conta já cadastrada à identidade OIDC antes do primeiro login (ADR 76). Serve ao provedor que não confirma o
    e-mail: quem opera o servidor confere, fora do sistema, de quem é o identificador. Devolve (conta, se a ligação é nova).
    O identificador é guardado como veio, porque no login ele é comparado letra por letra com o do provedor."""
    if not oidc_habilitado(config):
        raise ErroSSO("sso_desativado", "o login único por OpenID Connect não está configurado neste servidor")
    if not sujeito.strip() or len(sujeito) > 255 or not sujeito.isprintable():
        raise ErroSSO("identificador_invalido", "o identificador precisa ter de 1 a 255 caracteres, sem quebras de linha")
    u = c.execute("SELECT id, ativo FROM usuarios WHERE email = %s FOR NO KEY UPDATE", (email.strip().lower(),)).fetchone()
    if u is None:
        raise ErroSSO("conta_inexistente", f"não há conta com o e-mail {email}")
    emissor = config.oidc_emissor.rstrip("/")
    atual = c.execute("SELECT sujeito FROM identidades_sso WHERE usuario_id = %s AND protocolo = 'oidc' AND emissor = %s",
                      (u["id"], emissor)).fetchone()
    if atual is not None:
        if atual["sujeito"] == sujeito:
            return u, False
        raise ErroSSO("conta_ja_ligada", "a conta já está ligada a outra identidade; use antes Administração → Usuários → Desfazer login único")
    if c.execute("""INSERT INTO identidades_sso (protocolo, emissor, sujeito, usuario_id) VALUES ('oidc', %s, %s, %s)
                    ON CONFLICT DO NOTHING RETURNING 1""", (emissor, sujeito, u["id"])).fetchone() is None:
        raise ErroSSO("identidade_em_uso", "esse identificador já está ligado a outra conta")
    return u, True


def resolver_conta(c, config, *, protocolo: str, ident: Identidade) -> tuple[dict, dict]:
    """Conta da identidade. Devolve (usuário, eventos) ou levanta ErroSSO. Roda dentro da transação do login."""
    lin = _conta_ligada(c, protocolo, ident)
    eventos = {"ligada": False, "criada": False, "senha_provisoria_descartada": False}
    if lin is not None:
        u = lin
    else:
        email = (ident.email or "").strip().lower()
        if not email or email.count("@") != 1 or len(email) > 320:
            raise ErroSSO("sem_email", "O provedor não informou um e-mail válido.")
        # No SAML, email_verificado é o que a administração declarou sobre o provedor (AUTOSPDF_SAML_EMAIL_CONFIAVEL).
        if not ident.email_verificado and (protocolo != "oidc" or config.oidc_exigir_email_verificado):
            raise ErroSSO("email_nao_verificado", "O provedor não confirmou o e-mail.")
        dominios = _dominios(config)
        if dominios and email.rsplit("@", 1)[1] not in dominios:
            raise ErroSSO("dominio_nao_aceito", "O domínio do e-mail não é aceito nesta instalação.")
        u = c.execute("SELECT * FROM usuarios WHERE email = %s FOR NO KEY UPDATE", (email,)).fetchone()
        if u is None:
            if not config.sso_criar_contas:
                raise ErroSSO("conta_inexistente", "Não há conta para este e-mail.")
            uid = uuid.uuid4()
            nome = ident.nome.strip()[:200] or email.split("@")[0]
            c.execute("""INSERT INTO usuarios (id, email, nome, senha_hash, papel, deve_trocar_senha)
                         VALUES (%s, %s, %s, NULL, 'usuario', false)""", (uid, email, nome))
            u = c.execute("SELECT * FROM usuarios WHERE id = %s", (uid,)).fetchone()
            eventos["criada"] = True
        else:
            outra = c.execute("""SELECT 1 FROM identidades_sso WHERE usuario_id = %s AND protocolo = %s AND emissor = %s
                                  AND sujeito <> %s""", (u["id"], protocolo, ident.emissor, ident.sujeito)).fetchone()
            if outra:
                raise ErroSSO("conta_ja_ligada", "A conta já está ligada a outra identidade deste provedor.", u["id"])
        c.execute("INSERT INTO identidades_sso (protocolo, emissor, sujeito, usuario_id) VALUES (%s, %s, %s, %s)",
                  (protocolo, ident.emissor, ident.sujeito, u["id"]))
        eventos["ligada"] = True
    if not u["ativo"]:
        raise ErroSSO("conta_inativa", "Conta desativada.", u["id"])
    if u["deve_trocar_senha"]:
        # Quem entrou pelo provedor já provou quem é: a senha provisória que a administração viu deixa de valer.
        c.execute("UPDATE usuarios SET senha_hash = NULL, deve_trocar_senha = false, atualizado_em = now() WHERE id = %s", (u["id"],))
        contas.encerrar_sessoes(c, u["id"])   # inclusive a de quem tivesse entrado com a senha provisória
        eventos["senha_provisoria_descartada"] = True
    c.execute("UPDATE identidades_sso SET ultimo_acesso = now() WHERE protocolo = %s AND emissor = %s AND sujeito = %s",
              (protocolo, ident.emissor, ident.sujeito))
    contas.esquecer_falhas(c, u["id"])
    return u, eventos
