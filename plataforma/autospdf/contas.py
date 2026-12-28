"""Senhas das contas: regras usadas pela API e pela linha de comando."""
from __future__ import annotations

import hashlib
import ipaddress
import threading
import time
import uuid
from contextlib import contextmanager

from . import seguranca

MAX_FALHAS_ORIGEM = 5     # senhas erradas de um mesmo endereço antes de esperar
MAX_FALHAS_CONTA = 50     # soma de todos os endereços: tentativas espalhadas também param
MINUTOS_BLOQUEIO = 15
ORIGEM_TROCA = "senha-atual"   # a senha atual pedida em Conta → Senha, com a sessão já aberta


def rede_de(endereco: str | None) -> str:
    """O endereço de quem tenta; em IPv6, a rede /64 inteira, que costuma ser de uma pessoa só."""
    try:
        ip = ipaddress.ip_address((endereco or "").split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)
    except ValueError:
        return "desconhecida"


def origem_de(endereco: str | None, usuario_id: uuid.UUID) -> str:
    """Identifica o endereço de quem tenta sem guardá-lo: hash com o id da conta."""
    return hashlib.sha256(f"{usuario_id}:{rede_de(endereco)}".encode()).hexdigest()[:32]


class SemVaga(Exception):
    """Senhas demais para conferir ao mesmo tempo: quem pediu tenta de novo em instantes."""


class VagasSenha:
    """Quantas senhas o servidor confere ao mesmo tempo (ADR 72). Cada conferência ocupa 64 MiB e um processador, e a do login
    pode ser pedida por quem não tem conta: sem limite, uma enxurrada esgotaria a memória da plataforma. A fila é curta, e uma
    origem sozinha não ocupa todos os lugares. Não há bloqueio: passada a enxurrada, todos entram na tentativa seguinte."""

    def __init__(self, simultaneas: int = 2, fila: int = 8, por_origem: int = 6, espera_s: float = 10.0) -> None:
        self._lugares, self._por_origem_max, self._espera_s = simultaneas + fila, por_origem, espera_s
        self._calculo = threading.BoundedSemaphore(simultaneas)
        self._trava, self._dentro, self._por_origem = threading.Lock(), 0, {}

    @contextmanager
    def ocupar(self, origem: str):
        with self._trava:
            if self._dentro >= self._lugares or self._por_origem.get(origem, 0) >= self._por_origem_max:
                raise SemVaga
            self._dentro += 1
            self._por_origem[origem] = self._por_origem.get(origem, 0) + 1
        try:
            if not self._calculo.acquire(timeout=self._espera_s):
                raise SemVaga
            try:
                yield
            finally:
                self._calculo.release()
        finally:
            with self._trava:
                self._dentro -= 1
                self._por_origem[origem] -= 1
                if not self._por_origem[origem]:
                    del self._por_origem[origem]


class Repeticoes:
    """Tentativas de quem não se identificou, para a auditoria não crescer sem fim (ADR 72): numa janela de 15 minutos, as
    primeiras ficam registradas uma a uma, e as seguintes, numa linha por minuto com a quantidade. Fica só na memória."""

    def __init__(self, por_origem: int = 20, no_total: int = 200, max_origens: int = 2000, janela_s: float = MINUTOS_BLOQUEIO * 60,
                 soma_s: float = 60.0, relogio=time.monotonic) -> None:
        self._por_origem_max, self._total_max, self._max_origens = por_origem, no_total, max_origens
        self._janela_s, self._soma_s, self._relogio = janela_s, soma_s, relogio
        self._trava, self._inicio, self._total, self._por_origem = threading.Lock(), relogio(), 0, {}
        self._somas: dict[str, list] = {}   # ação: [tentativas ainda sem linha, hora da última linha]

    def anotar(self, endereco: str | None, acao: str = "") -> dict | None:
        """{}: registrar esta tentativa. {"tentativas_somadas": n}: registrar uma linha por n tentativas desta ação. None: já
        somada, não registrar agora (`vencidas` grava a sobra). Sem endereço, vale só o total."""
        with self._trava:
            agora = self._relogio()
            if agora - self._inicio >= self._janela_s:
                self._inicio, self._total = agora, 0
                self._por_origem.clear()
            origem = rede_de(endereco) if endereco else None
            desta = self._por_origem.get(origem, 0)
            if self._total < self._total_max and desta < self._por_origem_max:
                self._total += 1
                if origem is not None and (origem in self._por_origem or len(self._por_origem) < self._max_origens):
                    self._por_origem[origem] = desta + 1
                return {}
            soma = self._somas.setdefault(acao, [0, None])
            soma[0] += 1
            if soma[1] is not None and agora - soma[1] < self._soma_s:
                return None
            n, soma[0], soma[1] = soma[0], 0, agora
            return {"tentativas_somadas": n}

    def vencidas(self, *, todas: bool = False) -> list[tuple[str, int]]:
        """Somas que já passaram do minuto sem outra tentativa que as gravasse (todas, no desligamento): (ação, quantidade)."""
        with self._trava:
            agora, saida = self._relogio(), []
            for acao, soma in self._somas.items():
                if soma[0] and (todas or agora - soma[1] >= self._soma_s):
                    saida.append((acao, soma[0]))
                    soma[0], soma[1] = 0, agora
            return saida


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


def travar(c, usuario_id: uuid.UUID) -> None:
    """Quem abre acesso (login, bilhete do login único) e quem encerra passam por aqui, um de cada vez: a sessão aberta por
    um pedido simultâneo ou já existe quando a revogação corre, ou só é aberta depois dela, com tudo conferido de novo.
    NO KEY: quem só grava um documento ou registro da conta não espera por esta trava, e os dois não se cruzam."""
    c.execute("SELECT 1 FROM usuarios WHERE id = %s FOR NO KEY UPDATE", (usuario_id,))


def acesso_vigente(c, p) -> bool:
    """O login ou a chave que autenticou o pedido ainda vale? Quem vai gravar uma credencial nova (chave, token, link, nuvem)
    pergunta de novo, com a conta travada e na mesma transação: o acesso pode ter sido encerrado depois que o pedido passou
    pela porta, e o que nascesse depois da revogação continuaria valendo."""
    travar(c, p.usuario_id)
    if p.chave_id is not None:
        credencial, sql = p.chave_id, """SELECT 1 FROM chaves_api WHERE id = %s AND usuario_id = u.id AND revogada_em IS NULL
                                       AND (expira_em IS NULL OR expira_em > statement_timestamp())"""
    else:
        credencial, sql = p.sessao_id, "SELECT 1 FROM sessoes WHERE id = %s AND usuario_id = u.id AND revogada_em IS NULL AND expira_em > statement_timestamp()"
    return c.execute(f"SELECT 1 FROM usuarios u WHERE u.id = %s AND u.ativo AND u.papel = %s AND EXISTS ({sql})",
                     (p.usuario_id, p.papel, credencial)).fetchone() is not None


def encerrar_acessos(c, usuario_id: uuid.UUID) -> None:
    """Conta desativada ou com outra identidade: nada do que estava aberto continua valendo."""
    travar(c, usuario_id)
    encerrar_sessoes(c, usuario_id)
    revogar_chaves(c, usuario_id)
    c.execute("DELETE FROM bilhetes_sso WHERE usuario_id = %s", (usuario_id,))   # login único confirmado e ainda sem sessão
    c.execute("DELETE FROM autorizacoes_nuvem WHERE usuario_id = %s", (usuario_id,))   # nuvem que ainda ia voltar do provedor


def encerrar_acessos_comprometidos(c, usuario_id: uuid.UUID, desde=None) -> dict[str, int]:
    """Outra pessoa pode ter usado a conta (login único desfeito, ADR 72). Além das sessões e chaves, deixa de valer o que ela
    pode ter deixado para voltar, para fora ou em nome da conta: tokens SCIM, links externos, nuvens ligadas (o próximo envio
    iria para a conta dela) e autorizações para assinar com o token A3. Não dá para saber quem criou cada item, então saem
    todos. O certificado do token confirmado pela tela desde `desde` volta a ficar pendente, e quem confirma passa a ser o
    operador do servidor. Os compartilhamentos internos feitos desde `desde` ficam, e são contados para a administração conferir."""
    encerrar_acessos(c, usuario_id)
    contagem = {
        "tokens_scim_revogados": revogar_tokens_scim(c, usuario_id),
        "links_revogados": c.execute("""UPDATE compartilhamentos SET revogado_em = now() WHERE criado_por = %s AND tipo = 'link'
                                         AND revogado_em IS NULL AND (expira_em IS NULL OR expira_em > now())""", (usuario_id,)).rowcount,
        "conexoes_removidas": sum(c.execute(f"DELETE FROM {t} WHERE usuario_id = %s", (usuario_id,)).rowcount
                                  for t in ("conexoes_nuvem", "conexoes_nextcloud")),
        "autorizacoes_token_revogadas": c.execute("""UPDATE token_autorizacoes a SET revogado_em = now() FROM token_certificados t
                                                      WHERE t.id = a.certificado_id AND t.titular_id = %s AND a.revogado_em IS NULL""",
                                                  (usuario_id,)).rowcount,
        "confirmacoes_token_desfeitas": c.execute("""UPDATE token_certificados SET confirmado_em = NULL, confirmado_por = NULL,
                                                            confirmado_via = NULL, exige_operador = true
                                                      WHERE titular_id = %s AND removido_em IS NULL AND confirmado_via = 'titular'
                                                        AND (%s::timestamptz IS NULL OR confirmado_em >= %s)""",
                                                  (usuario_id, desde, desde)).rowcount,
        "compartilhamentos_a_conferir": c.execute("""SELECT count(*) AS n FROM compartilhamentos WHERE criado_por = %s AND tipo <> 'link'
                                                      AND revogado_em IS NULL AND (expira_em IS NULL OR expira_em > now()) AND criado_em >= %s""",
                                                  (usuario_id, desde)).fetchone()["n"] if desde else 0,
    }
    return {k: n for k, n in contagem.items() if n}


def revogar_tokens_scim(c, usuario_id: uuid.UUID) -> int:
    """Quem deixou a administração pode ter guardado o token SCIM que gerou, e ele cria e desativa contas."""
    return c.execute("UPDATE tokens_scim SET revogado_em = now() WHERE criado_por = %s AND revogado_em IS NULL", (usuario_id,)).rowcount


def encerrar_sessoes(c, usuario_id: uuid.UUID, exceto_token: str | None = None) -> int:
    """Revoga as sessões abertas da conta (menos a do token informado) e devolve quantas eram. Os envios pelo celular
    abertos também terminam: o endereço do QR Code vale como credencial."""
    c.execute("UPDATE envios_celular SET encerrado_em = now() WHERE usuario_id = %s AND encerrado_em IS NULL", (usuario_id,))
    c.execute("DELETE FROM assinaturas_do_celular a USING envios_celular e WHERE e.id = a.envio_id AND e.usuario_id = %s", (usuario_id,))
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
