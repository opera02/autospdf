"""Quem fala com o serviço de consultas (VER-01, ADR 92): a plataforma e o trabalhador, quando AUTOSPDF_URL_CONSULTAS está definido."""
from __future__ import annotations

from functools import cached_property

import httpx

from .. import observabilidade

PRAZO_S = 150.0
MAX_RESPOSTA = 2 * 1024 * 1024


class Indisponivel(Exception):
    """A fonte não pôde ser consultada. `codigo` é o de `rede.ErroConsulta`; a mensagem é para a pessoa."""

    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem = codigo, mensagem


class ClienteConsultas:
    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url.rstrip("/"), token

    @cached_property
    def _http(self) -> httpx.Client:
        return httpx.Client(headers={"X-Consultas-Token": self.token})       # um só: criar outro a cada consulta custa quase meio segundo

    def consultar(self, fonte: str, consulta: dict) -> dict:
        return self._pedir("/consultar", fonte, consulta)

    def testar(self, fonte: str, consulta: dict) -> dict:
        """A mesma consulta, sem usar resposta guardada."""
        return self._pedir("/testar", fonte, consulta)

    def _pedir(self, caminho: str, fonte: str, consulta: dict) -> dict:
        falha = Indisponivel("indisponivel", "o serviço que consulta as fontes oficiais não respondeu")
        try:
            with observabilidade.filho(f"POST {caminho}", "cliente", {"autospdf.componente": "consultas", "url.path": caminho,
                                                                      "http.request.method": "POST"}) as tr:
                r = self._http.post(self.url + caminho, json={"fonte": fonte, "consulta": consulta}, timeout=httpx.Timeout(PRAZO_S, connect=10),
                                    headers=observabilidade.cabecalhos())
                tr.atributo("http.response.status_code", r.status_code)
            d = r.json()
            if r.status_code in (400, 422):
                raise Indisponivel(str(d["erro"])[:40], str(d["mensagem"])[:300])
            if r.status_code != 200 or len(r.content) > MAX_RESPOSTA or not isinstance(d, dict) or not isinstance(d.get("itens"), list):
                raise falha
            return d
        except Indisponivel:
            raise
        except Exception:
            raise falha from None

    def fontes(self) -> list[dict] | None:
        """Como cada fonte respondeu da última vez, ou None com o serviço fora do ar."""
        try:
            r = self._http.get(f"{self.url}/fontes", timeout=5)
            return [x for x in r.json()["fontes"][:50] if isinstance(x, dict)] if r.status_code == 200 else None
        except Exception:
            return None


def cliente(config) -> ClienteConsultas | None:
    return ClienteConsultas(config.url_consultas, config.extras.get("token_consultas", "")) if config.url_consultas else None
