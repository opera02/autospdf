"""Assinador do token A3 ligado ao servidor (SIG-06, ADR 65).

É o único programa que abre o token. Roda em contêiner próprio, sem privilégios, sem banco, sem volumes de usuários
e sem saída para a internet; alcança o token pelo pcscd do servidor e fala só com a plataforma e o trabalhador, numa
rede interna, com um segredo compartilhado.

Ele só faz a operação RSA (CKM_RSA_PKCS) sobre um DigestInfo SHA-256/384/512 já calculado pela plataforma: não
decifra, não gera chave, não troca PIN, não apaga nem grava objetos e não vê o documento. Quem monta o PDF assinado,
confere o resultado, autoriza a pessoa e registra a auditoria é a plataforma.

O PIN fica num arquivo do servidor (segredo do Docker), lido só por este serviço, e nunca passa pela rede. Cuidados
com o contador de tentativas do token, que bloqueia depois de poucos erros:
- PIN recusado não é tentado de novo enquanto o arquivo não mudar, nem depois de reiniciar o serviço (a marca guarda
  um HMAC do PIN com o segredo do serviço, nunca o PIN);
- com o contador baixo (houve erro antes, aqui ou em outro computador), o serviço não tenta: espera a administração
  liberar uma tentativa; na última tentativa ou com o token bloqueado, nunca tenta.
Operação: sessão única protegida por trava (o token aceita uma operação por vez), reabertura automática quando o
token volta, reinicialização da biblioteca depois de falhas seguidas, partida sem token como estado normal e teto
de assinaturas por minuto contra laço descontrolado.

  GET  /saude              vivo (sem segredo; não abre o token)
  GET  /estado             estado do token e certificados (DER, SHA-256 e se há chave)      cabeçalho X-Assinador-Token
  POST /assinar            {certificado_sha256, digest_info (hex), quem} -> {assinatura (hex)}
  POST /liberar-tentativa  {quem}: a administração autoriza uma tentativa de login com o contador baixo
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import pkcs11.exceptions as P11
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed
from pkcs11 import Attribute, Mechanism, ObjectClass, TokenFlag

CABECALHO = "X-Assinador-Token"
MAX_CORPO = 64 * 1024
FALHAS_PARA_REINICIAR = 3
# Prefixos DER do DigestInfo (RFC 8017, seção 9.2, nota 1). Só estes três: nada de MD5, SHA-1 ou bloco cru.
PREFIXOS_DIGEST_INFO = {
    "sha256": bytes.fromhex("3031300d060960864801650304020105000420"),
    "sha384": bytes.fromhex("3041300d060960864801650304020205000430"),
    "sha512": bytes.fromhex("3051300d060960864801650304020305000440"),
}
_HASHES = {"sha256": hashes.SHA256(), "sha384": hashes.SHA384(), "sha512": hashes.SHA512()}
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_RISCO = TokenFlag.USER_PIN_COUNT_LOW | TokenFlag.USER_PIN_FINAL_TRY | TokenFlag.USER_PIN_LOCKED
_SEM_VOLTA = TokenFlag.USER_PIN_FINAL_TRY | TokenFlag.USER_PIN_LOCKED
# Erros que indicam sessão ou dispositivo perdidos: fecha, reabre e tenta mais uma vez.
_PERDA = (P11.SessionHandleInvalid, P11.SessionClosed, P11.DeviceRemoved, P11.TokenNotPresent, P11.DeviceError,
          P11.DeviceMemory, P11.FunctionFailed, P11.GeneralError, P11.OperationActive, P11.UserNotLoggedIn)

MENSAGENS = {
    "pronto": "Token aberto e pronto para assinar.",
    "token_ausente": "Nenhum token ligado ao servidor. Ao recolocar, o serviço reabre sozinho.",
    "varios_tokens": "Há mais de um token ligado. Informe o número de série do token em AUTOSPDF_TOKEN_SERIE.",
    "pin_incorreto": "O token recusou o PIN do arquivo. O serviço não tenta de novo até o arquivo do PIN mudar.",
    "pin_em_risco": "O contador de tentativas do PIN do token está baixo ou bloqueado. O serviço não tenta para não "
                    "bloquear o token: confira o PIN e libere uma tentativa pela administração.",
    "sem_pin": "O arquivo do PIN do token está vazio. Grave o PIN no segredo token_pin do servidor.",
    "sem_estado": "A pasta de estado do assinador não aceita gravação. Sem registrar um PIN recusado, cada reinício gastaria "
                  "uma tentativa do token; por isso o serviço não usa o PIN. Confira o volume token_estado (dono 10001).",
    "sem_biblioteca": "A biblioteca PKCS#11 do fabricante não pôde ser carregada.",
    "erro": "O token não respondeu. O serviço tenta de novo na próxima consulta.",
}


class ErroAssinador(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int = 503) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem, self.status = codigo, mensagem, status


def _erro_de_escrita(pasta: Path) -> str | None:
    """Nome do erro ao gravar um arquivo de prova na pasta; None se gravou e apagou."""
    prova = pasta / "prova-de-escrita"
    try:
        prova.write_text("x", encoding="ascii")
        prova.unlink()
        return None
    except OSError as e:
        return type(e).__name__


def tipo_digest_info(dado: bytes) -> str:
    """Nome do hash se `dado` for exatamente um DigestInfo SHA-256/384/512; senão, erro."""
    for nome, prefixo in PREFIXOS_DIGEST_INFO.items():
        if dado.startswith(prefixo) and len(dado) == len(prefixo) + _HASHES[nome].digest_size:
            return nome
    raise ErroAssinador("dado_invalido", "O pedido não é um DigestInfo SHA-256, SHA-384 ou SHA-512.", 422)


class TokenServidor:
    def __init__(self, abrir_biblioteca: Callable[[], Any], ler_pin: Callable[[], str], *, segredo: bytes,
                 dir_estado: Path | None = None, serie: str | None = None, por_minuto: int = 300,
                 registrar: Callable[[str], None] | None = None, relogio: Callable[[], float] = time.monotonic) -> None:
        self._abrir_biblioteca, self._ler_pin, self._segredo = abrir_biblioteca, ler_pin, segredo
        self._dir = Path(dir_estado) if dir_estado else None
        self._serie, self._por_minuto, self._relogio = (serie or "").strip() or None, max(1, por_minuto), relogio
        self._registrar = registrar or (lambda linha: print(linha, file=sys.stderr, flush=True))
        self._trava = threading.Lock()
        self._lib = None
        self._sessao = None
        self._certs: dict[str, dict] = {}   # sha256 -> {der, id, com_chave, cert}
        self._estado = "erro"
        self._falhas = 0
        self._liberada = False
        self._recusado: str | None = None   # a mesma marca do disco, para valer mesmo se a gravação falhar
        self._recentes: deque[float] = deque()

    # ------------------------------------------------------------------ registro e marca do PIN recusado
    def _log(self, evento: str, **campos) -> None:
        partes = " ".join(f"{k}={v}" for k, v in campos.items() if v not in (None, ""))
        self._registrar(f"assinador {evento} {partes}".rstrip())

    def _marca(self, pin: str) -> str:
        return hmac.new(self._segredo, b"pin-recusado\0" + pin.encode(), hashlib.sha256).hexdigest()

    def _arquivo_marca(self) -> Path | None:
        return self._dir / "pin-recusado" if self._dir else None

    def _estado_gravavel(self) -> bool:
        """Só se usa o PIN quando uma recusa puder ser registrada: senão, cada reinício gastaria uma tentativa do token."""
        erro = _erro_de_escrita(self._dir) if self._dir else None
        if erro:
            self._log("falha", erro=f"estado:{erro}")
        return erro is None

    def _pin_ja_recusado(self, pin: str) -> bool:
        if self._recusado and hmac.compare_digest(self._recusado, self._marca(pin)):
            return True
        a = self._arquivo_marca()
        try:
            return a is not None and hmac.compare_digest(a.read_text(encoding="ascii").strip(), self._marca(pin))
        except OSError:
            return False

    def _gravar_marca(self, pin: str) -> None:
        self._recusado = self._marca(pin)
        self._gravar_marca_em_disco(self._recusado)

    def _gravar_marca_em_disco(self, marca: str) -> bool:
        a = self._arquivo_marca()
        if a is None:
            return False
        try:
            a.write_text(marca, encoding="ascii")
            return True
        except OSError as e:
            self._log("aviso", motivo=f"marca_nao_gravada:{type(e).__name__}")
            return False

    def _apagar_marca(self) -> None:
        self._recusado = None
        a = self._arquivo_marca()
        if a is not None:
            try:
                a.unlink(missing_ok=True)
            except OSError as e:
                self._log("aviso", motivo=f"marca_nao_apagada:{type(e).__name__}")

    # ------------------------------------------------------------------ sessão
    def _fechar_sessao(self) -> None:
        s, self._sessao, self._certs = self._sessao, None, {}
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    def _reinicializar(self) -> None:
        self._fechar_sessao()
        lib, self._lib = self._lib, None
        if lib is not None:
            try:
                lib.reinitialize()
                self._lib = lib
            except Exception as e:
                self._log("aviso", motivo=f"reinicializacao_falhou:{type(e).__name__}")
        self._log("biblioteca_reinicializada")

    def _falhou(self, e: Exception) -> None:
        self._falhas += 1
        self._estado = "erro"
        self._log("falha", erro=type(e).__name__, seguidas=self._falhas)
        self._fechar_sessao()
        if self._falhas >= FALHAS_PARA_REINICIAR:
            self._falhas = 0
            self._reinicializar()

    def _escolher_token(self):
        presentes = []
        for slot in self._lib.get_slots(token_present=True):
            try:
                t = slot.get_token()
            except (P11.TokenNotPresent, P11.TokenNotRecognised):
                continue
            if int(t.flags) & int(TokenFlag.TOKEN_INITIALIZED):   # espaço vazio ou cartão em branco: sem certificado nem PIN
                presentes.append(t)
        if self._serie:
            presentes = [t for t in presentes if _texto(t.serial) == self._serie]
        if not presentes:
            self._estado = "token_ausente"
            return None
        if len(presentes) > 1:
            self._estado = "varios_tokens"
            return None
        return presentes[0]

    def _token_presente(self) -> bool:
        try:
            for slot in self._lib.get_slots(token_present=True):
                t = slot.get_token()
                if int(t.flags) & int(TokenFlag.TOKEN_INITIALIZED) and (not self._serie or _texto(t.serial) == self._serie):
                    return True
        except Exception:
            return False
        return False

    def _abrir(self, *, liberada: bool = False) -> None:
        """Abre a sessão se puder, sem gastar tentativa do PIN quando houver risco. Deixa o motivo em self._estado."""
        if self._sessao is not None:
            if self._token_presente():
                return
            self._log("token_retirado")
            self._fechar_sessao()
        if self._lib is None:
            try:
                self._lib = self._abrir_biblioteca()
            except Exception as e:
                self._estado = "sem_biblioteca"
                self._log("falha", erro=f"biblioteca:{type(e).__name__}")
                return
        try:
            token = self._escolher_token()
        except Exception as e:
            self._falhou(e)
            return
        if token is None:
            return
        flags = int(token.flags)
        if flags & _SEM_VOLTA:
            self._estado = "pin_em_risco"
            return
        try:
            pin = self._ler_pin()
        except OSError as e:
            self._estado = "erro"
            self._log("falha", erro=f"arquivo_pin:{type(e).__name__}")
            return
        if not pin.strip():   # segredo ainda vazio: tentar custaria uma tentativa do token
            self._estado = "sem_pin"
            return
        if not liberada and self._pin_ja_recusado(pin):
            self._estado = "pin_incorreto"   # o motivo do contador baixo é este PIN: diz isso, não só o risco
            return
        if flags & _RISCO and not liberada:
            self._estado = "pin_em_risco"
            return
        if not self._estado_gravavel():
            self._estado = "sem_estado"
            return
        try:
            sessao = token.open(user_pin=pin)
        except (P11.PinIncorrect, P11.PinInvalid, P11.PinLenRange) as e:
            self._gravar_marca(pin)
            self._estado = "pin_incorreto"
            self._log("pin_recusado", erro=type(e).__name__)
            return
        except P11.PinLocked:
            self._estado = "pin_em_risco"
            self._log("pin_bloqueado")
            return
        except Exception as e:
            self._falhou(e)
            return
        try:
            certs = {}
            for obj in sessao.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE}):
                der = bytes(obj[Attribute.VALUE])
                certs[hashlib.sha256(der).hexdigest()] = {"der": der, "id": bytes(obj[Attribute.ID]),
                                                          "cert": x509.load_der_x509_certificate(der)}
            for c in certs.values():
                try:
                    sessao.get_key(object_class=ObjectClass.PRIVATE_KEY, id=c["id"])
                    c["com_chave"] = True
                except (P11.NoSuchKey, P11.MultipleObjectsReturned):
                    c["com_chave"] = False
        except Exception as e:
            try:
                sessao.close()
            except Exception:
                pass
            self._falhou(e)
            return
        self._sessao, self._certs, self._estado = sessao, certs, "pronto"  # as falhas só zeram com uma assinatura boa
        self._apagar_marca()
        self._log("token_aberto", certificados=len(certs))

    # ------------------------------------------------------------------ operações
    def estado(self) -> dict:
        with self._trava:
            self._abrir()
            return self._resumo()

    def _resumo(self) -> dict:
        certs = [{"sha256": s, "der": c["der"].hex(), "com_chave": bool(c.get("com_chave"))} for s, c in self._certs.items()] \
            if self._estado == "pronto" else []
        return {"estado": self._estado, "mensagem": MENSAGENS[self._estado], "certificados": certs}

    def liberar_tentativa(self, *, quem: str = "") -> dict:
        """Uma tentativa de login apesar do contador baixo, por decisão da administração. Nunca na última tentativa."""
        with self._trava:
            self._log("tentativa_liberada", quem=_curto(quem))
            if self._sessao is None:
                self._apagar_marca()
                self._abrir(liberada=True)
            if self._estado == "pin_em_risco":
                raise ErroAssinador("pin_em_risco", MENSAGENS["pin_em_risco"])
            return self._resumo()

    def assinar(self, certificado_sha256: str, digest_info: bytes, *, quem: str = "") -> bytes:
        sha = (certificado_sha256 or "").lower()
        if not _SHA256_HEX.match(sha):
            raise ErroAssinador("dado_invalido", "Informe o SHA-256 do certificado.", 422)
        alg = tipo_digest_info(digest_info)
        with self._trava:
            agora = self._relogio()
            while self._recentes and agora - self._recentes[0] >= 60:
                self._recentes.popleft()
            if len(self._recentes) >= self._por_minuto:
                self._log("recusado", motivo="limite", quem=_curto(quem))
                raise ErroAssinador("limite", "Muitas assinaturas no último minuto. Tente de novo em instantes.", 429)
            for tentativa in (1, 2):
                self._abrir()
                if self._sessao is None:
                    raise ErroAssinador(self._estado, MENSAGENS[self._estado])
                c = self._certs.get(sha)
                if c is None:
                    raise ErroAssinador("certificado_desconhecido", "Este certificado não está no token ligado ao servidor.", 404)
                if not c.get("com_chave"):
                    raise ErroAssinador("certificado_sem_chave", "Este certificado do token não tem chave para assinar.", 422)
                inicio = time.perf_counter()
                try:
                    chave = self._sessao.get_key(object_class=ObjectClass.PRIVATE_KEY, id=c["id"])
                    assinatura = bytes(chave.sign(digest_info, mechanism=Mechanism.RSA_PKCS))
                except _PERDA as e:
                    self._falhou(e)
                    if tentativa == 2 or self._estado in ("pin_em_risco", "pin_incorreto"):
                        break
                    continue
                self._conferir(c["cert"], assinatura, digest_info, alg)
                self._falhas = 0
                self._recentes.append(agora)
                self._log("assinatura", quem=_curto(quem), certificado=sha[:16], mecanismo="RSA_PKCS", hash=alg,
                          ms=int((time.perf_counter() - inicio) * 1000))
                return assinatura
            if self._sessao is None and self._estado in MENSAGENS and self._estado not in ("pronto", "erro"):
                raise ErroAssinador(self._estado, MENSAGENS[self._estado])
            raise ErroAssinador("falha_token", "O token não conseguiu assinar. Tente de novo em instantes.")

    @staticmethod
    def _conferir(cert: x509.Certificate, assinatura: bytes, digest_info: bytes, alg: str) -> None:
        """A assinatura confere com a chave pública do certificado escolhido antes de sair do serviço."""
        chave = cert.public_key()
        if not isinstance(chave, rsa.RSAPublicKey):
            raise ErroAssinador("certificado_sem_chave", "Só certificados RSA são aceitos.", 422)
        h = _HASHES[alg]
        try:
            chave.verify(assinatura, digest_info[-h.digest_size:], padding.PKCS1v15(), Prehashed(h))
        except Exception:
            raise ErroAssinador("falha_token", "A assinatura do token não confere com o certificado.") from None

    def fechar(self) -> None:
        with self._trava:
            self._fechar_sessao()


def _texto(v) -> str:
    if isinstance(v, (bytes, bytearray)):
        v = bytes(v).decode("ascii", "replace")
    return str(v or "").strip().rstrip("\0").strip()


def _curto(v: str) -> str:
    return re.sub(r"[^\w@.\-:]", "_", str(v or ""))[:80]


# ---------------------------------------------------------------------- HTTP
def criar_servidor(token: TokenServidor, segredo: str, host: str, porta: int) -> ThreadingHTTPServer:
    esperado = segredo.encode()

    class Tratador(BaseHTTPRequestHandler):
        server_version = "autospdf-assinador"
        sys_version = ""

        def log_message(self, *_):  # o registro próprio já diz o que importa, sem endereços nem corpo
            pass

        def _responder(self, status: int, corpo: dict) -> None:
            dados = json.dumps(corpo, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(dados)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(dados)

        def _erro(self, status: int, codigo: str, mensagem: str) -> None:
            self._responder(status, {"erro": {"codigo": codigo, "mensagem": mensagem}})

        def _autorizado(self) -> bool:
            recebido = (self.headers.get(CABECALHO) or "").encode()
            if not esperado or not hmac.compare_digest(recebido, esperado):
                self._erro(401, "nao_autorizado", "Segredo do assinador ausente ou errado.")
                return False
            return True

        def _ler_corpo(self) -> bytes | None:
            """Lê o corpo inteiro antes de qualquer resposta: fechar a conexão com bytes não lidos vira RST, e o cliente
            perde a resposta (veria "fora do ar" no lugar de "segredo errado"). Acima do limite, descarta até 1 MB."""
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if 0 <= n <= MAX_CORPO:
                return self.rfile.read(n)
            if 0 < n <= 16 * MAX_CORPO:
                self.rfile.read(n)
            self.close_connection = True
            return None

        def _corpo(self, bruto: bytes | None) -> dict | None:
            if bruto is None:
                self._erro(413, "corpo_grande", "Pedido grande demais.")
                return None
            try:
                v = json.loads(bruto or b"{}")
            except ValueError:
                self._erro(400, "json_invalido", "O corpo não é JSON.")
                return None
            if not isinstance(v, dict):
                self._erro(400, "json_invalido", "O corpo deve ser um objeto JSON.")
                return None
            return v

        def do_GET(self):  # noqa: N802
            if self.path == "/saude":
                return self._responder(200, {"ok": True})
            if self.path != "/estado":
                return self._erro(404, "rota_inexistente", "Rota inexistente.")
            if self._autorizado():
                self._responder(200, token.estado())

        def do_POST(self):  # noqa: N802
            bruto = self._ler_corpo()
            if self.path not in ("/assinar", "/liberar-tentativa"):
                return self._erro(404, "rota_inexistente", "Rota inexistente.")
            if not self._autorizado():
                return
            corpo = self._corpo(bruto)
            if corpo is None:
                return
            try:
                if self.path == "/liberar-tentativa":
                    return self._responder(200, token.liberar_tentativa(quem=str(corpo.get("quem") or "")))
                try:
                    dado = bytes.fromhex(str(corpo.get("digest_info") or ""))
                except ValueError:
                    raise ErroAssinador("dado_invalido", "O DigestInfo deve vir em hexadecimal.", 422) from None
                sig = token.assinar(str(corpo.get("certificado_sha256") or ""), dado, quem=str(corpo.get("quem") or ""))
                self._responder(200, {"assinatura": sig.hex()})
            except ErroAssinador as e:
                self._erro(e.status, e.codigo, e.mensagem)

    srv = ThreadingHTTPServer((host, porta), Tratador)
    srv.daemon_threads = True
    return srv


def _ler_arquivo(caminho: str) -> str:
    return Path(caminho).read_text(encoding="utf-8").strip()


# Respostas do SCardEstablishContext que pedem um acerto no servidor (as três foram reproduzidas com pcscd de verdade).
_PCSC = {
    0x8010001D: "o pcscd não atende: confira no servidor se o pcscd.socket está ativo e se /run/pcscd está montado",
    0x8010001E: "o pcscd do servidor é de outra versão: copie a libpcsclite do servidor (libpcsclite*.so.1) para a pasta "
                "da biblioteca do token (AUTOSPDF_TOKEN_DIR_BIBLIOTECA)",
    0x8010006A: "o polkit do servidor recusou o usuário 10001: crie esse usuário no servidor e instale a regra do polkit "
                "(docs/instalacao.md)",
}


def _pcsc() -> tuple[int, int]:
    """(código do SCardEstablishContext, número de leitoras), pela libpcsclite do contêiner ou a copiada do servidor."""
    import ctypes as C

    lib, ctx, n = C.CDLL("libpcsclite.so.1"), C.c_long(), C.c_ulong(0)
    lib.SCardEstablishContext.argtypes = [C.c_ulong, C.c_void_p, C.c_void_p, C.POINTER(C.c_long)]
    lib.SCardListReaders.argtypes = [C.c_long, C.c_char_p, C.c_char_p, C.POINTER(C.c_ulong)]
    lib.SCardReleaseContext.argtypes = [C.c_long]
    for f in (lib.SCardEstablishContext, lib.SCardListReaders, lib.SCardReleaseContext):
        f.restype = C.c_long
    codigo = lib.SCardEstablishContext(2, None, None, C.byref(ctx)) & 0xFFFFFFFF
    if codigo:
        return codigo, 0
    try:
        if lib.SCardListReaders(ctx, None, None, C.byref(n)) or not n.value:
            return 0, 0
        nomes = C.create_string_buffer(n.value)
        if lib.SCardListReaders(ctx, None, nomes, C.byref(n)):
            return 0, 0
        return 0, len([x for x in nomes.raw[:n.value].split(b"\0") if x])
    finally:
        lib.SCardReleaseContext(ctx)


def diagnosticar(pcsc: Callable[[], tuple[int, int]], abrir_biblioteca: Callable[[], Any], ler_pin: Callable[[], str],
                 escrever: Callable[[str], None], *, dir_estado: Path | None = None) -> bool:
    """Confere a instalação etapa por etapa e para na primeira que falha. Nunca usa o PIN nem mostra titular ou série."""
    def falha(texto: str) -> bool:
        escrever("FALHA  " + texto)
        return False

    try:
        codigo, leitoras = pcsc()
    except OSError as e:
        return falha(f"libpcsclite não carregou: {e}")
    if codigo:
        return falha(_PCSC.get(codigo, "o pcscd recusou a conexão") + f" [0x{codigo:08X}]")
    if not leitoras:
        return falha("o pcscd responde, mas não vê leitora nem token: confira o USB e o driver (libccid) no servidor")
    escrever(f"ok     pcscd responde e vê {leitoras} leitora(s)")
    try:
        lib = abrir_biblioteca()
    except Exception as e:  # noqa: BLE001 — a mensagem do carregador diz qual dependência falta
        return falha(f"a biblioteca do fabricante não carregou: {type(e).__name__}: {str(e)[:300]}")
    escrever("ok     biblioteca do fabricante carregada")
    try:
        tokens = [t for t in (s.get_token() for s in lib.get_slots(token_present=True))
                  if int(t.flags) & int(TokenFlag.TOKEN_INITIALIZED)]
        if not tokens:
            return falha("a biblioteca não reconhece nenhum token: ela é a do fabricante deste token?")
        escrever(f"ok     {len(tokens)} token(s) reconhecido(s)" + ("" if len(tokens) == 1 else "; informe AUTOSPDF_TOKEN_SERIE"))
        for t in tokens:
            sessao = t.open()
            try:
                n = len(list(sessao.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE})))
            finally:
                sessao.close()
            escrever(f"ok     {n} certificado(s) no token")
            if int(t.flags) & int(_RISCO):
                return falha("o contador de tentativas do PIN está baixo ou bloqueado: " + MENSAGENS["pin_em_risco"])
    except P11.PKCS11Error as e:
        return falha(f"o token não respondeu: {type(e).__name__}")
    escrever("ok     contador de tentativas do PIN normal")
    try:
        vazio = not ler_pin().strip()
    except OSError as e:
        return falha(f"o arquivo do PIN não pôde ser lido: {type(e).__name__}")
    if vazio:
        return falha(MENSAGENS["sem_pin"])
    escrever("ok     arquivo do PIN preenchido (o PIN não foi usado neste teste)")
    if dir_estado is not None:
        erro = _erro_de_escrita(dir_estado)
        if erro:
            return falha(f"{MENSAGENS['sem_estado']} [{erro}]")
        escrever("ok     pasta de estado aceita gravação")
    return True


def principal(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="autospdf assinador", description="Assinador do token A3 ligado ao servidor (ADR 65).")
    ap.add_argument("--host", default=os.environ.get("AUTOSPDF_ASSINADOR_HOST", "0.0.0.0"))
    ap.add_argument("--porta", type=int, default=int(os.environ.get("AUTOSPDF_ASSINADOR_PORTA", "8095")))
    ap.add_argument("--diagnostico", action="store_true",
                    help="confere pcscd, biblioteca, token, arquivo do PIN e pasta de estado, sem usar o PIN, e sai")
    a = ap.parse_args(argv)
    biblioteca = os.environ.get("AUTOSPDF_TOKEN_BIBLIOTECA", "").strip()
    arquivo_pin = os.environ.get("AUTOSPDF_TOKEN_PIN_ARQUIVO", "/run/secrets/token_pin")

    def abrir():
        import pkcs11
        if not biblioteca:
            raise OSError("AUTOSPDF_TOKEN_BIBLIOTECA vazio")
        return pkcs11.lib(biblioteca)

    dir_estado = Path(os.environ.get("AUTOSPDF_TOKEN_ESTADO", "/estado"))
    if a.diagnostico:
        return 0 if diagnosticar(_pcsc, abrir, lambda: _ler_arquivo(arquivo_pin), print, dir_estado=dir_estado) else 1
    segredo = _ler_arquivo(os.environ.get("AUTOSPDF_ASSINADOR_TOKEN_ARQUIVO", "/run/secrets/assinador_token"))
    if len(segredo) < 32:
        print("assinador: o segredo compartilhado precisa de pelo menos 32 caracteres", file=sys.stderr)
        return 2

    token = TokenServidor(abrir, lambda: _ler_arquivo(arquivo_pin), segredo=segredo.encode(),
                          dir_estado=dir_estado,
                          serie=os.environ.get("AUTOSPDF_TOKEN_SERIE"),
                          por_minuto=int(os.environ.get("AUTOSPDF_TOKEN_POR_MINUTO", "300")))
    srv = criar_servidor(token, segredo, a.host, a.porta)
    print(f"assinador ouvindo em {a.host}:{a.porta}", file=sys.stderr, flush=True)
    try:
        srv.serve_forever()
    finally:
        token.fechar()
    return 0
