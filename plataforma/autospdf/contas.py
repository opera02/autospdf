"""Senhas das contas: regras usadas pela API e pela linha de comando."""
from __future__ import annotations

from collections import OrderedDict, deque
from contextlib import contextmanager
import hashlib
import ipaddress
import secrets
import threading
import time
from typing import Iterator
import uuid

from . import seguranca

MAX_FALHAS_ORIGEM = 5     # senhas erradas de um mesmo endereço antes de esperar
MAX_FALHAS_CONTA = 50     # soma de todos os endereços: tentativas espalhadas também param
MINUTOS_BLOQUEIO = 15
ORIGEM_TROCA = "senha-atual"   # a senha atual pedida em Conta → Senha, com a sessão já aberta

# Antes de consultar a conta, limita falhas de qualquer endereço e, portanto, também de contas inexistentes. Uma única
# conferência Argon2 por processo deixa conexões e CPU para pedidos já autenticados. Acertos não gastam a franquia.
MAX_TENTATIVAS_LOGIN_ORIGEM = 5
MAX_TENTATIVAS_LOGIN_GLOBAL = 20
JANELA_LOGIN_ORIGEM_S = MINUTOS_BLOQUEIO * 60
JANELA_LOGIN_GLOBAL_S = 60
MAX_LOGINS_SIMULTANEOS = 1
MAX_ORIGENS_LOGIN = 4096


def _endereco_reduzido(endereco: str | None) -> str:
    try:
        ip = ipaddress.ip_address((endereco or "").split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)
    except ValueError:
        return "desconhecida"


class _ReservaLogin:
    def __init__(self, permitida: bool) -> None:
        self.permitida = permitida
        self.concluida_com_sucesso = False

    def __bool__(self) -> bool:
        return self.permitida

    def confirmar_sucesso(self) -> None:
        """Não penaliza logins válidos; falhas continuam na janela mesmo depois de terminarem."""
        if self.permitida:
            self.concluida_com_sucesso = True


class LimiteLogin:
    """Limite local, anterior ao banco e ao Argon2, sem guardar o endereço de origem em claro."""

    def __init__(self, *, maximo_origem: int = MAX_TENTATIVAS_LOGIN_ORIGEM,
                 maximo_global: int = MAX_TENTATIVAS_LOGIN_GLOBAL,
                 janela_origem_s: int = JANELA_LOGIN_ORIGEM_S,
                 janela_global_s: int = JANELA_LOGIN_GLOBAL_S,
                 simultaneos: int = MAX_LOGINS_SIMULTANEOS,
                 maximo_origens: int = MAX_ORIGENS_LOGIN) -> None:
        self.maximo_origem, self.maximo_global = maximo_origem, maximo_global
        self.janela_origem_s, self.janela_global_s = janela_origem_s, janela_global_s
        self.maximo_origens = maximo_origens
        self._segredo = secrets.token_bytes(32)
        self._trava = threading.Lock()
        self._vagas = threading.BoundedSemaphore(simultaneos)
        self._global: deque[tuple[float, object]] = deque()
        self._origens: OrderedDict[bytes, deque[tuple[float, object]]] = OrderedDict()

    @staticmethod
    def _limpar(fila: deque[tuple[float, object]], limite: float) -> None:
        while fila and fila[0][0] <= limite:
            fila.popleft()

    def _chave_origem(self, endereco: str | None) -> bytes:
        texto = _endereco_reduzido(endereco).encode()
        return hashlib.blake2s(texto, key=self._segredo, digest_size=16).digest()

    def _fila_origem(self, chave: bytes, agora: float) -> deque[tuple[float, object]]:
        fila = self._origens.get(chave)
        if fila is not None:
            self._limpar(fila, agora - self.janela_origem_s)
            self._origens.move_to_end(chave)
            return fila
        # O limite global restringe a criação durante cada minuto; este teto também limita uma botnet ao longo do tempo.
        while len(self._origens) >= self.maximo_origens:
            self._origens.popitem(last=False)
        fila = deque()
        self._origens[chave] = fila
        return fila

    def _esquecer(self, item: tuple[float, object], chave: bytes) -> None:
        with self._trava:
            try:
                self._global.remove(item)
            except ValueError:  # a tentativa pode ter durado além da janela global
                pass
            fila = self._origens.get(chave)
            if fila is not None:
                try:
                    fila.remove(item)
                except ValueError:  # uma origem antiga pode ter sido retirada pelo teto de memória
                    pass
                if not fila:
                    self._origens.pop(chave, None)

    @contextmanager
    def tentativa(self, endereco: str | None) -> Iterator[_ReservaLogin]:
        """Reserva taxa e concorrência antes de qualquer conexão; uma recusa não espera nem cria auditoria."""
        if not self._vagas.acquire(blocking=False):
            yield _ReservaLogin(False)
            return
        chave = self._chave_origem(endereco)
        item: tuple[float, object] | None = None
        reserva = _ReservaLogin(False)
        try:
            agora = time.monotonic()
            with self._trava:
                self._limpar(self._global, agora - self.janela_global_s)
                if len(self._global) < self.maximo_global:
                    fila = self._fila_origem(chave, agora)
                    if len(fila) < self.maximo_origem:
                        item = (agora, object())
                        self._global.append(item)
                        fila.append(item)
                        reserva = _ReservaLogin(True)
            yield reserva
        finally:
            if item is not None and reserva.concluida_com_sucesso:
                self._esquecer(item, chave)
            self._vagas.release()


def origem_de(endereco: str | None, usuario_id: uuid.UUID) -> str:
    """Identifica o endereço de quem tenta sem guardá-lo: hash com o id da conta; em IPv6, a rede /64 inteira."""
    texto = _endereco_reduzido(endereco)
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


def encerrar_acessos(c, usuario_id: uuid.UUID) -> None:
    """Conta desativada ou com outra identidade: nada do que estava aberto continua valendo."""
    encerrar_sessoes(c, usuario_id)
    revogar_chaves(c, usuario_id)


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
