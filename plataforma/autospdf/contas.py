"""Senhas das contas: regras usadas pela API e pela linha de comando."""
from __future__ import annotations

import hashlib
import ipaddress
import uuid

from . import seguranca

MAX_FALHAS_ORIGEM = 5     # senhas erradas de um mesmo endereço antes de esperar
MAX_FALHAS_CONTA = 50     # soma de todos os endereços: tentativas espalhadas também param
MINUTOS_BLOQUEIO = 15
ORIGEM_TROCA = "senha-atual"   # a senha atual pedida em Conta → Senha, com a sessão já aberta


def origem_de(endereco: str | None, usuario_id: uuid.UUID) -> str:
    """Identifica o endereço de quem tenta sem guardá-lo: hash com o id da conta; em IPv6, a rede /64 inteira."""
    try:
        ip = ipaddress.ip_address((endereco or "").split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        texto = str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)
    except ValueError:
        texto = "desconhecida"
    return hashlib.sha256(f"{usuario_id}:{texto}".encode()).hexdigest()[:32]


def senha_bloqueada(c, usuario_id: uuid.UUID, origem: str) -> bool:
    return c.execute("""SELECT 1 FROM falhas_senha WHERE usuario_id = %s AND origem = %s AND bloqueado_ate > now()
                        UNION ALL SELECT 1 FROM usuarios WHERE id = %s AND bloqueado_ate > now()""",
                     (usuario_id, origem, usuario_id)).fetchone() is not None


def registrar_falha(c, usuario_id: uuid.UUID, origem: str) -> None:
    """Conta a falha na janela de 15 minutos: 5 de um endereço bloqueiam esse endereço; 50 no total, a conta."""
    c.execute("DELETE FROM falhas_senha WHERE usuario_id = %s AND desde < now() - make_interval(mins => %s) AND (bloqueado_ate IS NULL OR bloqueado_ate < now())",
              (usuario_id, MINUTOS_BLOQUEIO))
    c.execute("""INSERT INTO falhas_senha (usuario_id, origem, falhas) VALUES (%s, %s, 1)
                 ON CONFLICT (usuario_id, origem) DO UPDATE SET falhas = falhas_senha.falhas + 1""", (usuario_id, origem))
    c.execute("""UPDATE falhas_senha SET bloqueado_ate = now() + make_interval(mins => %s)
                  WHERE usuario_id = %s AND origem = %s AND falhas >= %s""", (MINUTOS_BLOQUEIO, usuario_id, origem, MAX_FALHAS_ORIGEM))
    c.execute("""UPDATE usuarios SET bloqueado_ate = now() + make_interval(mins => %s)
                  WHERE id = %s AND (SELECT sum(falhas) FROM falhas_senha WHERE usuario_id = %s) >= %s""",
              (MINUTOS_BLOQUEIO, usuario_id, usuario_id, MAX_FALHAS_CONTA))


def esquecer_falhas(c, usuario_id: uuid.UUID, origem: str | None = None) -> None:
    """Senha certa: zera as falhas daquele endereço. Sem origem (senha redefinida, login único): libera a conta toda."""
    if origem is not None:
        c.execute("DELETE FROM falhas_senha WHERE usuario_id = %s AND origem = %s", (usuario_id, origem))
        return
    c.execute("DELETE FROM falhas_senha WHERE usuario_id = %s", (usuario_id,))
    c.execute("UPDATE usuarios SET falhas_login = 0, bloqueado_ate = NULL WHERE id = %s", (usuario_id,))


def revogar_chaves(c, usuario_id: uuid.UUID) -> int:
    return c.execute("UPDATE chaves_api SET revogada_em = now() WHERE usuario_id = %s AND revogada_em IS NULL AND (expira_em IS NULL OR expira_em > now())",
                     (usuario_id,)).rowcount


def chaves_ativas(c, usuario_id: uuid.UUID) -> int:
    return c.execute("""SELECT count(*) AS n FROM chaves_api WHERE usuario_id = %s AND revogada_em IS NULL
                         AND (expira_em IS NULL OR expira_em > now())""", (usuario_id,)).fetchone()["n"]


def encerrar_acessos(c, usuario_id: uuid.UUID) -> dict[str, int]:
    """Conta desativada ou com outra identidade: nada do que estava aberto continua valendo."""
    return {"sessoes": encerrar_sessoes(c, usuario_id), "chaves_api": revogar_chaves(c, usuario_id)}


def encerrar_acessos_comprometidos(c, usuario_id: uuid.UUID) -> dict[str, int]:
    """Revoga, de forma repetível, as credenciais que alguém ligado por engano à conta pode ter guardado."""
    encerrados = encerrar_acessos(c, usuario_id)
    encerrados["bilhetes_sso"] = c.execute("DELETE FROM bilhetes_sso WHERE usuario_id = %s", (usuario_id,)).rowcount
    encerrados["tokens_scim"] = revogar_tokens_scim(c, usuario_id)
    encerrados["links"] = c.execute(
        """UPDATE compartilhamentos SET revogado_em = now()
             WHERE criado_por = %s AND tipo = 'link' AND revogado_em IS NULL
               AND (expira_em IS NULL OR expira_em > now())""", (usuario_id,)).rowcount
    return encerrados


def revogar_tokens_scim(c, usuario_id: uuid.UUID) -> int:
    """Quem deixou a administração pode ter guardado o token SCIM que gerou, e ele cria e desativa contas."""
    return c.execute("UPDATE tokens_scim SET revogado_em = now() WHERE criado_por = %s AND revogado_em IS NULL", (usuario_id,)).rowcount


def encerrar_sessoes(c, usuario_id: uuid.UUID, exceto_token: str | None = None) -> int:
    """Revoga as sessões abertas da conta (menos a do token informado) e devolve quantas eram. Os envios pelo celular
    abertos também terminam: o endereço do QR Code vale como credencial."""
    c.execute("UPDATE envios_celular SET encerrado_em = now() WHERE usuario_id = %s AND encerrado_em IS NULL", (usuario_id,))
    return c.execute("UPDATE sessoes SET revogada_em = now() WHERE usuario_id = %s AND revogada_em IS NULL AND expira_em > now() AND token_hash <> %s",
                     (usuario_id, seguranca.hash_token(exceto_token or ""))).rowcount


def redefinir_senha(c, usuario_id: uuid.UUID) -> tuple[str, int]:
    """Troca a senha por uma provisória, desbloqueia a conta e encerra as sessões. Devolve a senha e o nº de sessões.
    As chaves de API continuam valendo (docs/instalacao.md, 4.5): para cortar tudo, a conta é desativada."""
    senha = seguranca.gerar_senha()
    c.execute("""UPDATE usuarios SET senha_hash = %s, deve_trocar_senha = true, atualizado_em = now()
                 WHERE id = %s""", (seguranca.hash_senha(senha), usuario_id))
    esquecer_falhas(c, usuario_id)
    return senha, encerrar_sessoes(c, usuario_id)
