"""Observabilidade (OBS-03, ADR 61): rastreamento distribuído e medidas de cada processo.

Rastreamento no formato do OpenTelemetry, sem SDK: trechos (spans) com identificadores W3C (`traceparent`), exportados
em lote por OTLP/HTTP com corpo JSON (`POST <endpoint>/v1/traces`), que o OpenTelemetry Collector, o Jaeger e o
Grafana Tempo recebem. Regras:

* desligado por padrão (`AUTOSPDF_OTEL_ENDPOINT` vazio): nada é medido nem enviado;
* o coletor precisa estar na rede interna ou nesta máquina; endereço de fora só com `AUTOSPDF_OTEL_ENVIO_EXTERNO=true`
  (decisão da administração) e só por https; o endereço é conferido antes de cada envio;
* atributos só de uma lista fechada, com valores curtos e sem espaços (rotas com parâmetros como `{documento_id}`,
  identificadores de operação, códigos de erro): nomes de pessoas, clientes, peças e arquivos não cabem; o resto é
  descartado e contado. Exceções viram só o nome da classe (`error.type`), nunca a mensagem;
* o coletor fora do ar não atrasa nada: a fila é limitada e o que não cabe é descartado e contado.

O contexto do trecho atual vive numa `ContextVar`, que o FastAPI copia para as rotas síncronas; o trabalhador abre o
trecho do trabalho com o `traceparent` guardado na fila, e as chamadas ao núcleo e ao verificador levam o cabeçalho.
"""

from __future__ import annotations

import contextvars
import ipaddress
import json
import logging
import random
import re
import secrets
import socket
import ssl
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from . import __version__

log = logging.getLogger("autospdf.observabilidade")

TIPOS = {"interno": 1, "servidor": 2, "cliente": 3, "produtor": 4, "consumidor": 5}
ATRIBUTOS = frozenset({
    "http.request.method", "http.route", "http.response.status_code",
    "server.address", "server.port", "url.path",
    "error.type",
    "autospdf.componente", "autospdf.canal", "autospdf.operacao", "autospdf.trabalho.id", "autospdf.trabalho.tentativa",
    "autospdf.resultado", "autospdf.erro.codigo", "autospdf.destino", "autospdf.destino.tipo", "autospdf.organizacao",
    "autospdf.bytes",
})
_VALOR_SEGURO = re.compile(r"[A-Za-z0-9_.:/{}\-]{1,120}")
_RECURSO_SEGURO = re.compile(r"[A-Za-z0-9_.:\-]{1,80}")
_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})")
LOTE = 512


@dataclass(frozen=True)
class Contexto:
    trace_id: str
    span_id: str
    amostrado: bool

    @property
    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-{'01' if self.amostrado else '00'}"

    @staticmethod
    def ler(valor: str | None) -> "Contexto | None":
        """Cabeçalho W3C traceparent, versão 00; qualquer outra coisa é ignorada (começa um rastro novo)."""
        m = _TRACEPARENT.fullmatch(valor or "")
        if not m or set(m.group(1)) == {"0"} or set(m.group(2)) == {"0"}:
            return None
        return Contexto(m.group(1), m.group(2), bool(int(m.group(3), 16) & 1))


_atual: contextvars.ContextVar["Trecho | None"] = contextvars.ContextVar("autospdf_trecho", default=None)


@dataclass
class Trecho:
    rastreador: "Rastreador"
    nome: str
    tipo: int
    contexto: Contexto
    pai: str | None
    inicio_ns: int
    _relogio: int
    atributos: dict = field(default_factory=dict)
    erro_tipo: str | None = None
    fim_ns: int = 0

    @property
    def gravado(self) -> bool:
        return self.rastreador.ligado and self.contexto.amostrado

    def atributo(self, chave: str, valor) -> None:
        if not self.gravado:
            return
        if chave not in ATRIBUTOS or valor is None:
            self.rastreador._contar("atributos_descartados")
            return
        if isinstance(valor, bool) or isinstance(valor, (int, float)):
            self.atributos[chave] = valor
        elif isinstance(valor, str) and _VALOR_SEGURO.fullmatch(valor):
            self.atributos[chave] = valor
        else:
            self.rastreador._contar("atributos_descartados")

    def erro(self, ex: BaseException | str) -> None:
        """Marca o trecho com erro: guarda o nome da classe ou o código, nunca a mensagem."""
        self.erro_tipo = ex if isinstance(ex, str) else type(ex).__name__
        self.atributo("error.type", self.erro_tipo)

    def otlp(self) -> dict:
        s = {"traceId": self.contexto.trace_id, "spanId": self.contexto.span_id, "name": self.nome, "kind": self.tipo,
             "startTimeUnixNano": str(self.inicio_ns), "endTimeUnixNano": str(self.fim_ns),
             "attributes": [_atributo_otlp(k, v) for k, v in self.atributos.items()],
             "status": {"code": 2} if self.erro_tipo else {"code": 0}}
        if self.pai:
            s["parentSpanId"] = self.pai
        return s


def _atributo_otlp(chave: str, valor) -> dict:
    if isinstance(valor, bool):
        return {"key": chave, "value": {"boolValue": valor}}
    if isinstance(valor, int):
        return {"key": chave, "value": {"intValue": str(valor)}}
    if isinstance(valor, float):
        return {"key": chave, "value": {"doubleValue": valor}}
    return {"key": chave, "value": {"stringValue": str(valor)}}


def _privado(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
        a = a.ipv4_mapped
    return a.is_loopback or not a.is_global


class Rastreador:
    """Cria trechos e os exporta em lote para um coletor OTLP/HTTP (JSON)."""

    def __init__(self, endpoint: str = "", *, recurso: dict | None = None, amostra: float = 1.0, envio_externo: bool = False,
                 ca: str = "", timeout_s: float = 10.0, intervalo_s: float = 5.0, max_fila: int = 2048,
                 transporte: httpx.BaseTransport | None = None, resolver=socket.getaddrinfo) -> None:
        self.endpoint = (endpoint or "").strip().rstrip("/")
        self.ligado = bool(self.endpoint)
        self.amostra = min(1.0, max(0.0, amostra))
        self.envio_externo = envio_externo
        self.intervalo_s = intervalo_s
        self.max_fila = max_fila
        self.ultimo_erro: str | None = None
        self.contadores = {"exportados": 0, "descartados": 0, "atributos_descartados": 0}
        rec = {"service.name": "autospdf", "service.version": __version__}
        for k, v in (recurso or {}).items():
            v = str(v)
            rec[k] = v if _RECURSO_SEGURO.fullmatch(v) else re.sub(r"[^A-Za-z0-9_.:\-]", "_", v)[:80]
        self.recurso = rec
        self._fila: list[Trecho] = []
        self._trava = threading.Lock()
        self._envio = threading.Lock()
        self._resolver = resolver
        self._cliente: httpx.Client | None = None
        if self.ligado:
            u = urlsplit(self.endpoint)
            if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.query or u.fragment:
                raise ValueError("AUTOSPDF_OTEL_ENDPOINT inválido: use http(s)://servidor[:porta] (sem usuário, senha ou parâmetros)")
            self._esquema, self._host = u.scheme, u.hostname
            self._porta = u.port or (443 if u.scheme == "https" else 80)
            verificar = ssl.create_default_context(cafile=ca) if ca and transporte is None else True
            self._cliente = httpx.Client(transport=transporte, verify=verificar, trust_env=False,
                                         follow_redirects=False, timeout=httpx.Timeout(timeout_s, connect=min(5.0, timeout_s)))

    @classmethod
    def da_config(cls, config, recurso: dict | None = None, **kw) -> "Rastreador":
        return cls(config.otel_endpoint, recurso=recurso, amostra=config.otel_amostra, envio_externo=config.otel_envio_externo,
                   ca=config.otel_ca, timeout_s=config.otel_timeout_s, **kw)

    def _contar(self, nome: str, n: int = 1) -> None:
        with self._trava:
            self.contadores[nome] = self.contadores.get(nome, 0) + n

    # ------------------------------------------------------------------ trechos
    @contextmanager
    def trecho(self, nome: str, tipo: str = "interno", pai: "Contexto | str | None" = None, atributos: dict | None = None):
        if not self.ligado:
            yield _NULO
            return
        atual = _atual.get()
        local = atual if atual is not None and atual.rastreador is self else None   # trecho aberto neste processo
        if isinstance(pai, str):          # o traceparent guardado na fila; inválido = rastro novo
            pai = Contexto.ler(pai)
        elif pai is None:
            pai = local.contexto if local is not None else None
        amostrado = pai.amostrado if pai is not None else (self.amostra > 0 and random.random() < self.amostra)
        ctx = Contexto(pai.trace_id if pai else secrets.token_hex(16), secrets.token_hex(8), amostrado)
        relogio = time.perf_counter_ns()
        # dentro de outro trecho deste processo, o início é medido no relógio dele: o relógio de parede do Windows anda em
        # saltos de ~15 ms, e um filho que o lesse depois de um salto pareceria terminar depois do pai (achado da suíte)
        inicio = local.inicio_ns + (relogio - local._relogio) if local is not None else time.time_ns()
        t = Trecho(self, nome[:120], TIPOS.get(tipo, 1), ctx, pai.span_id if pai else None, inicio, relogio)
        for k, v in (atributos or {}).items():
            t.atributo(k, v)
        marca = _atual.set(t)
        try:
            yield t
        except BaseException as ex:
            if t.erro_tipo is None and not isinstance(ex, GeneratorExit):
                t.erro(ex)
            raise
        finally:
            _atual.reset(marca)
            t.fim_ns = t.inicio_ns + (time.perf_counter_ns() - t._relogio)
            if t.gravado:
                self._guardar(t)

    def _guardar(self, t: Trecho) -> None:
        with self._trava:
            if len(self._fila) >= self.max_fila:
                self.contadores["descartados"] += 1
                return
            self._fila.append(t)

    # ------------------------------------------------------------------ envio
    def _conferir_destino(self) -> str | None:
        try:
            infos = self._resolver(self._host, self._porta, type=socket.SOCK_STREAM)
        except OSError:
            return "coletor_indisponivel"
        ips = {i[4][0] for i in infos}
        if not ips:
            return "coletor_indisponivel"
        externo = not all(_privado(ip) for ip in ips)
        if externo and not self.envio_externo:
            return "endereco_externo"
        if externo and self._esquema != "https":
            return "http_externo"
        return None

    def exportar(self) -> int:
        """Envia o que está na fila; devolve quantos trechos o coletor aceitou."""
        if not self.ligado:
            return 0
        enviados = 0
        with self._envio:
            while True:
                with self._trava:
                    lote, self._fila = self._fila[:LOTE], self._fila[LOTE:]
                if not lote:
                    return enviados
                erro = self._conferir_destino()
                if erro is None:
                    try:
                        r = self._cliente.post(self.endpoint + "/v1/traces", content=json.dumps(self._corpo(lote)).encode(),
                                               headers={"Content-Type": "application/json"})
                        erro = None if r.status_code < 300 else f"coletor_http_{r.status_code}"
                    except httpx.HTTPError:
                        erro = "coletor_indisponivel"
                if erro:
                    if erro != self.ultimo_erro:
                        log.warning("rastros descartados (%d): %s", len(lote), erro)
                    self.ultimo_erro = erro
                    self._contar("descartados", len(lote))
                    with self._trava:   # o coletor não aceitou: o restante da fila também é descartado nesta rodada
                        resto, self._fila = len(self._fila), []
                    self._contar("descartados", resto)
                    return enviados
                self.ultimo_erro = None
                self._contar("exportados", len(lote))
                enviados += len(lote)

    def _corpo(self, lote: list[Trecho]) -> dict:
        return {"resourceSpans": [{
            "resource": {"attributes": [{"key": k, "value": {"stringValue": v}} for k, v in self.recurso.items()]},
            "scopeSpans": [{"scope": {"name": "autospdf", "version": __version__}, "spans": [t.otlp() for t in lote]}],
        }]}

    def iniciar(self, parar: threading.Event) -> threading.Thread:
        """Exporta a cada `intervalo_s` (ou antes, com a fila cheia de um lote) e esvazia a fila no desligamento."""
        def laco():
            while not parar.wait(self.intervalo_s):
                try:
                    self.exportar()
                except Exception:
                    log.exception("falha ao exportar rastros")
            try:
                self.exportar()
            except Exception:
                log.exception("falha ao exportar rastros no desligamento")

        t = threading.Thread(target=laco, name="autospdf-rastros", daemon=True)
        t.start()
        return t


class _TrechoNulo:
    contexto = None
    gravado = False

    def atributo(self, chave, valor) -> None:
        pass

    def erro(self, ex) -> None:
        pass


_NULO = _TrechoNulo()


# ---------------------------------------------------------------------------- uso a partir do trecho atual
@contextmanager
def filho(nome: str, tipo: str = "interno", atributos: dict | None = None):
    """Trecho filho do atual, no mesmo rastreador; sem trecho ativo (rastreamento desligado), não faz nada."""
    atual = _atual.get()
    if atual is None:
        yield _NULO
        return
    with atual.rastreador.trecho(nome, tipo, atual.contexto, atributos) as t:
        yield t


def traceparent() -> str | None:
    atual = _atual.get()
    return atual.contexto.traceparent if atual is not None else None


def cabecalhos() -> dict:
    tp = traceparent()
    return {"traceparent": tp} if tp else {}


# ---------------------------------------------------------------------------- medidas do processo
LIMITES_HTTP = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)


class Medidor:
    """Contadores deste processo (requisições, durações, trabalhos). O sinal de vida (ADR 60) grava uma fotografia na
    linha do nó, e qualquer servidor publica as séries de todos em /api/v1/metricas."""

    def __init__(self, rastreador: Rastreador | None = None) -> None:
        self.rastreador = rastreador
        self._trava = threading.Lock()
        self._http: dict[str, int] = {}
        self._baldes = [0] * (len(LIMITES_HTTP) + 1)
        self._soma = 0.0
        self._trabalhos: dict[str, int] = {}

    def http(self, status: int, segundos: float) -> None:
        classe = f"{max(1, min(5, status // 100))}xx"
        with self._trava:
            self._http[classe] = self._http.get(classe, 0) + 1
            i = next((n for n, lim in enumerate(LIMITES_HTTP) if segundos <= lim), len(LIMITES_HTTP))
            self._baldes[i] += 1
            self._soma += segundos

    def trabalho(self, resultado: str) -> None:
        with self._trava:
            self._trabalhos[resultado] = self._trabalhos.get(resultado, 0) + 1

    def foto(self) -> dict:
        with self._trava:
            acumulado, total = [], 0
            for n in self._baldes:
                total += n
                acumulado.append(total)
            r = self.rastreador.contadores if self.rastreador is not None else {}
            return {"http": dict(self._http), "http_baldes": acumulado, "http_soma": round(self._soma, 6),
                    "trabalhos": dict(self._trabalhos),
                    "rastros": {"exportados": r.get("exportados", 0), "descartados": r.get("descartados", 0)}}
