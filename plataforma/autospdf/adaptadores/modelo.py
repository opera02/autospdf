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
from dataclasses import dataclass
from typing import Any, Callable, Iterable

import httpx

log = logging.getLogger("autospdf.ia")

MODELO_ANTHROPIC = "claude-opus-5-5"
BETA_FALLBACK = "server-side-fallback-2026-07-01"


class ErroModelo(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int = 502) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem, self.status = codigo, mensagem, status


class _RespostaExcessiva(Exception):
    """Interrompe a leitura no transporte antes que o SDK tente carregar o corpo inteiro."""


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


def _erro_resposta_excessiva() -> ErroModelo:
    return ErroModelo("resposta_excessiva", "O modelo devolveu uma resposta grande demais. Tente de novo.")


def _resposta_http(resposta):
    """O SDK expõe sua resposta HTTP neste atributo; o modelo local já entrega a resposta diretamente."""
    return getattr(resposta, "http_response", resposta)


def _cabecalhos_limitados(resposta, teto: int) -> bool:
    """Confere o que pode ser decidido sem ler o corpo; a contagem real continua obrigatória."""
    resposta = _resposta_http(resposta)
    codificacao = resposta.headers.get("content-encoding", "").strip().lower()
    if codificacao not in ("", "identity"):
        return False  # evita que um corpo comprimido pequeno se expanda sem limite durante a decodificação
    declarado = resposta.headers.get("content-length")
    try:
        return declarado is None or int(declarado) <= teto
    except ValueError:
        return True  # cabeçalho ausente, inválido ou mentiroso não substitui a contagem dos blocos


def _ler_resposta(resposta, teto: int) -> bytes:
    """Lê bytes não decodificados em fluxo e para assim que o teto configurado é ultrapassado."""
    resposta = _resposta_http(resposta)
    if not _cabecalhos_limitados(resposta, teto):
        raise _erro_resposta_excessiva()
    partes: list[bytes] = []
    total = 0
    for bloco in resposta.iter_raw(chunk_size=min(64 * 1024, teto + 1)):
        total += len(bloco)
        if total > teto:
            raise _erro_resposta_excessiva()
        partes.append(bloco)
    return b"".join(partes)


def _objeto_json(corpo: bytes) -> dict:
    try:
        dados = json.loads(corpo)
    except (TypeError, ValueError):
        dados = None
    if not isinstance(dados, dict):
        raise ErroModelo("resposta_invalida", "O modelo devolveu uma resposta fora do formato combinado. Tente de novo.")
    return dados


def _gancho_limite(httpx2, teto: int):
    """Limita também os corpos de erro que o SDK lê antes de devolver o controle ao adaptador."""
    class FluxoLimitado(httpx2.SyncByteStream):
        def __init__(self, fluxo: Iterable[bytes]) -> None:
            self.fluxo = fluxo
            self.total = 0

        def __iter__(self):
            for bloco in self.fluxo:
                self.total += len(bloco)
                if self.total > teto:
                    self.close()
                    raise _RespostaExcessiva
                yield bloco

        def close(self) -> None:
            fechar = getattr(self.fluxo, "close", None)
            if fechar is not None:
                fechar()

    def limitar(resposta) -> None:
        if not _cabecalhos_limitados(resposta, teto):
            resposta.close()
            raise _RespostaExcessiva
        resposta.stream = FluxoLimitado(resposta.stream)

    return limitar


def _causada_por_resposta_excessiva(ex: BaseException) -> bool:
    vistos: set[int] = set()
    atual: BaseException | None = ex
    while atual is not None and id(atual) not in vistos:
        if isinstance(atual, _RespostaExcessiva):
            return True
        vistos.add(id(atual))
        atual = atual.__cause__ or atual.__context__
    return False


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
    cabecalhos = {"Authorization": f"Bearer {cfg.ia_chave}"} if cfg.ia_chave else {}
    try:
        with httpx.Client(transport=transporte, timeout=cfg.ia_timeout_s, follow_redirects=False, trust_env=False,
                          headers={"Accept-Encoding": "identity"}) as cli:
            with cli.stream("POST", str(url).rstrip("/") + "/chat/completions", json=corpo, headers=cabecalhos) as r:
                if r.status_code != 200:
                    log.warning("modelo local respondeu HTTP %s", r.status_code)
                    if r.status_code in (401, 403):
                        raise ErroModelo("modelo_credencial", "O modelo local recusou a credencial configurada. Avise a administração.", 502)
                    if r.status_code == 429:
                        raise ErroModelo("modelo_ocupado", "O modelo está ocupado. Tente de novo em instantes.", 503)
                    raise ErroModelo("modelo_erro", "O modelo local respondeu com erro.", 502)
                resposta = _ler_resposta(r, cfg.ia_max_resposta_bytes)
    except httpx.TimeoutException:
        raise ErroModelo("tempo_excedido", "O modelo demorou demais para responder. Tente com menos páginas.", 504) from None
    except httpx.HTTPError:
        raise ErroModelo("modelo_erro", "Não foi possível falar com o modelo local.", 502) from None
    try:
        escolha = _objeto_json(resposta)["choices"][0]
        mensagem = escolha["message"]
    except (KeyError, IndexError, TypeError):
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

    gancho = _gancho_limite(httpx2, cfg.ia_max_resposta_bytes)
    proprio = http_client is None
    ganchos = None
    if proprio:
        http_client = anthropic.DefaultHttpxClient(headers={"Accept-Encoding": "identity"},
                                                   event_hooks={"response": [gancho]})
    else:
        http_client.headers["Accept-Encoding"] = "identity"
        ganchos = http_client.event_hooks.setdefault("response", [])
        ganchos.append(gancho)
    cliente = anthropic.Anthropic(api_key=cfg.ia_chave, timeout=float(cfg.ia_timeout_s), max_retries=1,
                                  http_client=http_client)
    try:
        try:
            with cliente.beta.messages.with_streaming_response.create(
                model=nome_modelo(cfg), max_tokens=16000, system=pedido.sistema,
                messages=[{"role": "user", "content": pedido.usuario}],
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": pedido.esquema}},
                betas=[BETA_FALLBACK], fallbacks="default",
            ) as resp:
                dados = _objeto_json(_ler_resposta(resp, cfg.ia_max_resposta_bytes))
        except _RespostaExcessiva:
            raise _erro_resposta_excessiva() from None
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
            log.warning("provedor externo recusou a credencial")
            raise ErroModelo("modelo_credencial", "O provedor recusou a credencial configurada. Avise a administração.", 502) from None
        except anthropic.RateLimitError:
            raise ErroModelo("modelo_ocupado", "O provedor está ocupado. Tente de novo em instantes.", 503) from None
        except anthropic.APITimeoutError:
            raise ErroModelo("tempo_excedido", "O provedor demorou demais para responder. Tente com menos páginas.", 504) from None
        except httpx2.TimeoutException:
            raise ErroModelo("tempo_excedido", "O provedor demorou demais para responder. Tente com menos páginas.", 504) from None
        except anthropic.APIConnectionError as ex:
            if _causada_por_resposta_excessiva(ex):
                raise _erro_resposta_excessiva() from None
            raise ErroModelo("modelo_erro", "Não foi possível falar com o provedor externo.", 502) from None
        except httpx2.TransportError:
            raise ErroModelo("modelo_erro", "Não foi possível falar com o provedor externo.", 502) from None
        except anthropic.APIStatusError as e:
            log.warning("provedor externo respondeu HTTP %s", e.status_code)
            raise ErroModelo("modelo_erro", "O provedor externo respondeu com erro.", 502) from None
        if dados.get("stop_reason") == "refusal":
            raise ErroModelo("modelo_recusou", "O modelo se recusou a responder a este pedido.", 422)
        if dados.get("stop_reason") == "max_tokens":
            raise ErroModelo("resposta_invalida", "A resposta do modelo foi cortada antes do fim. Tente com menos páginas.")
        conteudo = dados.get("content")
        if not isinstance(conteudo, list):
            raise ErroModelo("resposta_invalida", "O modelo devolveu uma resposta fora do formato combinado. Tente de novo.")
        partes: list[str] = []
        for bloco in conteudo:  # depois de uma troca de modelo (fallback), vale só o texto do modelo que terminou
            if not isinstance(bloco, dict):
                raise ErroModelo("resposta_invalida", "O modelo devolveu uma resposta fora do formato combinado. Tente de novo.")
            if bloco.get("type") == "fallback":
                partes = []
            elif bloco.get("type") == "text":
                if not isinstance(bloco.get("text"), str):
                    raise ErroModelo("resposta_invalida", "O modelo devolveu uma resposta fora do formato combinado. Tente de novo.")
                partes.append(bloco["text"])
        return "".join(partes)
    finally:
        if ganchos is not None:
            ganchos.remove(gancho)
        if proprio:
            http_client.close()
