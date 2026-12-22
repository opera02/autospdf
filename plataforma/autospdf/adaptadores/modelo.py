"""Modelos de linguagem do assistente (ADR 47).

Dois provedores, ambos com resposta em JSON conferida contra um esquema:
- local: um modelo do escritório com a API de conversa compatível com a da OpenAI (Ollama, vLLM, llama.cpp). O endereço
  precisa resolver só para endereços de rede privada ou da própria máquina; sem proxy do ambiente; sem redirecionamento.
  É uma trava contra configuração errada (o endereço vem da administração, não da pessoa), não uma defesa contra quem
  controla o DNS interno.
- anthropic: a API da Anthropic pelo SDK oficial, só quando a administração liberou o envio externo e há chave.

Nenhuma mensagem de erro repete o corpo da resposta do provedor: ele pode conter trechos do documento.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

log = logging.getLogger("autospdf.ia")

MODELO_ANTHROPIC = "claude-opus-5-5"
BETA_FALLBACK = "server-side-fallback-2026-07-01"


class ErroModelo(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int = 502) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem, self.status = codigo, mensagem, status


@dataclass(frozen=True)
class Pedido:
    tarefa: str            # nome do esquema: resposta_documento | proposta_acoes | classificacao_documento | campos_formulario
    sistema: str
    usuario: str
    esquema: dict
    max_tokens: int = 4000


def externo(cfg) -> bool:
    return cfg.ia_provedor == "anthropic"


def disponivel(cfg) -> tuple[bool, str]:
    """(pronto, motivo para a administração). Não chama o modelo."""
    if cfg.ia_provedor == "local":
        if not cfg.ia_url or not cfg.ia_modelo:
            return False, "Informe AUTOSPDF_IA_URL e AUTOSPDF_IA_MODELO."
        return True, ""
    if cfg.ia_provedor == "anthropic":
        if not cfg.ia_envio_externo:
            return False, "O envio a provedor externo não foi liberado (AUTOSPDF_IA_ENVIO_EXTERNO)."
        if not cfg.ia_chave:
            return False, "Falta a chave do provedor (AUTOSPDF_IA_CHAVE_ARQUIVO)."
        return True, ""
    return False, "Assistente desligado."


def nome_modelo(cfg) -> str:
    return (cfg.ia_modelo or MODELO_ANTHROPIC) if externo(cfg) else cfg.ia_modelo


def chamar(cfg, pedido: Pedido, *, transporte: httpx.BaseTransport | None = None, http_client: Any = None,
           resolver: Callable = socket.getaddrinfo) -> dict:
    """Chama o modelo configurado e devolve o objeto JSON da resposta (ainda não conferido contra o esquema)."""
    if cfg.ia_provedor not in ("local", "anthropic"):
        raise ErroModelo("ia_desativada", "O assistente de IA está desligado neste servidor.", 404)
    pronto, motivo = disponivel(cfg)
    if not pronto:
        log.warning("assistente indisponível: %s", motivo)
        raise ErroModelo("ia_indisponivel", "O assistente de IA não está disponível. Avise a administração.", 503)
    if cfg.ia_provedor == "local":
        texto = _local(cfg, pedido, transporte, resolver)
    else:
        texto = _anthropic(cfg, pedido, http_client)
    try:
        dados = json.loads(texto)
    except (TypeError, ValueError):
        dados = None
    if not isinstance(dados, dict):
        raise ErroModelo("resposta_invalida", "O modelo devolveu uma resposta fora do formato combinado. Tente de novo.")
    return dados


# ------------------------------------------------------------------ tamanho e tempo da resposta
SEM_COMPRESSAO = {"Accept-Encoding": "identity"}   # comprimida, uma resposta pequena poderia crescer muito ao ser aberta


def _limitar_resposta(cfg, fluxo: type, erro: type[ErroModelo]) -> Callable:
    """Gancho de resposta do cliente HTTP: o corpo para de ser lido em `ia_max_resposta_bytes` e em `ia_timeout_s` no total (o
    prazo do cliente vale só entre um pedaço e outro). Serve ao httpx e ao httpx2, que o SDK da Anthropic usa: `fluxo` é o
    SyncByteStream de cada um. Vale também para o corpo das respostas de erro."""
    maximo = cfg.ia_max_resposta_bytes

    def excesso() -> ErroModelo:
        log.warning("resposta do modelo acima de %s bytes", maximo)
        return erro("resposta_excessiva", "O modelo devolveu uma resposta grande demais, e ela foi descartada. Tente com menos páginas.")

    class Limitado(fluxo):
        def __init__(self, origem) -> None:
            self._origem = origem

        def __iter__(self):
            total, fim = 0, time.monotonic() + cfg.ia_timeout_s
            for bloco in self._origem:
                total += len(bloco)
                if total > maximo:
                    raise excesso()
                if time.monotonic() > fim:
                    raise erro("tempo_excedido", "O modelo demorou demais para responder. Tente com menos páginas.", 504)
                yield bloco

        def close(self) -> None:
            self._origem.close()

    def gancho(resposta) -> None:
        if resposta.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
            log.warning("resposta do modelo comprimida sem ter sido pedida")
            raise erro("resposta_invalida", "O modelo devolveu uma resposta fora do formato combinado. Tente de novo.")
        declarado = resposta.headers.get("content-length", "")
        if declarado.isdigit() and int(declarado) > maximo:
            raise excesso()
        resposta.stream = Limitado(resposta.stream)

    return gancho


# ------------------------------------------------------------------ modelo local
def _endereco_aceito(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return True
    # Rede privada (inclui 100.64.0.0/10 e fc00::/7), nunca link-local (metadados de nuvem), multicast ou reservado.
    return not (ip.is_global or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved)


def exigir_rede_privada(host: str, porta: int, resolver: Callable = socket.getaddrinfo) -> None:
    try:
        infos = resolver(host, porta, type=socket.SOCK_STREAM)
    except OSError:
        raise ErroModelo("modelo_erro", "Não foi possível encontrar o servidor do modelo local.", 502) from None
    ips = {ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos}
    if not ips or not all(_endereco_aceito(ip) for ip in ips):
        log.warning("modelo local recusado: o endereço configurado resolve para fora da rede privada")
        raise ErroModelo("endereco_publico", "O endereço do modelo local não é de rede privada. Por segurança, nada foi enviado. "
                                             "Avise a administração.", 503)


def _local(cfg, pedido: Pedido, transporte, resolver) -> str:
    try:
        url = httpx.URL(cfg.ia_url)
    except Exception:
        url = None
    if url is None or url.scheme not in ("http", "https") or not url.host:
        raise ErroModelo("ia_indisponivel", "O endereço do modelo local é inválido. Avise a administração.", 503)
    exigir_rede_privada(url.host, url.port or (443 if url.scheme == "https" else 80), resolver)
    corpo = {
        "model": cfg.ia_modelo, "temperature": 0, "max_tokens": pedido.max_tokens, "stream": False,
        "messages": [{"role": "system", "content": pedido.sistema}, {"role": "user", "content": pedido.usuario}],
        "response_format": {"type": "json_schema", "json_schema": {"name": pedido.tarefa, "strict": True, "schema": pedido.esquema}},
    }
    cabecalhos = {**SEM_COMPRESSAO, **({"Authorization": f"Bearer {cfg.ia_chave}"} if cfg.ia_chave else {})}
    try:
        with httpx.Client(transport=transporte, timeout=cfg.ia_timeout_s, follow_redirects=False, trust_env=False,
                          event_hooks={"response": [_limitar_resposta(cfg, httpx.SyncByteStream, ErroModelo)]}) as cli:
            r = cli.post(str(url).rstrip("/") + "/chat/completions", json=corpo, headers=cabecalhos)
    except httpx.TimeoutException:
        raise ErroModelo("tempo_excedido", "O modelo demorou demais para responder. Tente com menos páginas.", 504) from None
    except httpx.HTTPError:
        raise ErroModelo("modelo_erro", "Não foi possível falar com o modelo local.", 502) from None
    if r.status_code != 200:
        log.warning("modelo local respondeu HTTP %s", r.status_code)
        if r.status_code in (401, 403):
            raise ErroModelo("modelo_credencial", "O modelo local recusou a credencial configurada. Avise a administração.", 502)
        if r.status_code == 429:
            raise ErroModelo("modelo_ocupado", "O modelo está ocupado. Tente de novo em instantes.", 503)
        raise ErroModelo("modelo_erro", "O modelo local respondeu com erro.", 502)
    try:
        escolha = r.json()["choices"][0]
        mensagem = escolha["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise ErroModelo("resposta_invalida", "O modelo devolveu uma resposta fora do formato combinado. Tente de novo.") from None
    if mensagem.get("refusal"):
        raise ErroModelo("modelo_recusou", "O modelo se recusou a responder a este pedido.", 422)
    if escolha.get("finish_reason") == "length":
        raise ErroModelo("resposta_invalida", "A resposta do modelo foi cortada antes do fim. Tente com menos páginas.")
    return mensagem.get("content") or ""


# ------------------------------------------------------------------ Anthropic (SDK oficial)
def _anthropic(cfg, pedido: Pedido, http_client) -> str:
    import anthropic  # só quando o provedor externo está configurado
    import httpx2

    class ErroNoSDK(ErroModelo, anthropic.AnthropicError):
        """O SDK repassa os erros da própria família sem embrulhar e sem tentar de novo."""

    http = http_client or anthropic.DefaultHttpxClient(timeout=float(cfg.ia_timeout_s))
    http.event_hooks = {"response": [_limitar_resposta(cfg, httpx2.SyncByteStream, ErroNoSDK)]}
    cliente = anthropic.Anthropic(api_key=cfg.ia_chave, timeout=float(cfg.ia_timeout_s), max_retries=1, http_client=http,
                                  default_headers=SEM_COMPRESSAO)
    try:
        resp = cliente.beta.messages.create(
            model=nome_modelo(cfg), max_tokens=16000, system=pedido.sistema,
            messages=[{"role": "user", "content": pedido.usuario}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": pedido.esquema}},
            betas=[BETA_FALLBACK], fallbacks="default",
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        log.warning("provedor externo recusou a credencial")
        raise ErroModelo("modelo_credencial", "O provedor recusou a credencial configurada. Avise a administração.", 502) from None
    except anthropic.RateLimitError:
        raise ErroModelo("modelo_ocupado", "O provedor está ocupado. Tente de novo em instantes.", 503) from None
    except anthropic.APITimeoutError:
        raise ErroModelo("tempo_excedido", "O provedor demorou demais para responder. Tente com menos páginas.", 504) from None
    except anthropic.APIConnectionError:
        raise ErroModelo("modelo_erro", "Não foi possível falar com o provedor externo.", 502) from None
    except anthropic.APIStatusError as e:
        log.warning("provedor externo respondeu HTTP %s", e.status_code)
        raise ErroModelo("modelo_erro", "O provedor externo respondeu com erro.", 502) from None
    finally:
        if http_client is None:
            cliente.close()
    if resp.stop_reason == "refusal":
        raise ErroModelo("modelo_recusou", "O modelo se recusou a responder a este pedido.", 422)
    if resp.stop_reason == "max_tokens":
        raise ErroModelo("resposta_invalida", "A resposta do modelo foi cortada antes do fim. Tente com menos páginas.")
    partes: list[str] = []
    for bloco in resp.content:  # depois de uma troca de modelo (fallback), vale só o texto do modelo que terminou
        if bloco.type == "fallback":
            partes = []
        elif bloco.type == "text":
            partes.append(bloco.text)
    return "".join(partes)
