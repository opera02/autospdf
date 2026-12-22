"""Modelos de linguagem simulados para os testes e para o `dev_local.py --ia-simulada`.

Dois contratos públicos, sem chamar nenhum serviço:
- modelo local: `POST {url}/chat/completions` no formato compatível com o da OpenAI, como o servido por Ollama, vLLM e
  llama.cpp, com `response_format` do tipo `json_schema`;
- Anthropic: `POST /v1/messages` (Messages API) com `output_config.format` do tipo `json_schema`.

As respostas são determinísticas e só servem para testar o que a plataforma faz com elas: a "inteligência" aqui é
contar palavras em comum. `forcar` devolve um conteúdo escolhido pelo teste (inclusive JSON quebrado ou citações
inventadas), para provar que o servidor não confia no modelo.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

import httpx

URL_LOCAL = "http://ia.interna:11434/v1"
MODELO_LOCAL = "simulado-1"
CHAVE_ANTHROPIC = "sk-ant-teste-simulado"


def _normal(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.casefold())
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def _palavras(s: str) -> set[str]:
    return {w for w in re.findall(r"\w+", _normal(s)) if len(w) >= 4}


def _paginas(usuario: str) -> list[tuple[int, str]]:
    return [(int(n), t.strip()) for n, t in re.findall(r"\[página (\d+)\]\n(.*?)(?=\n\[página \d+\]|\n<<<FIM)", usuario, re.S)]


def _depois(usuario: str, rotulo: str) -> str:
    i = usuario.rfind(rotulo)
    return usuario[i + len(rotulo):].strip() if i >= 0 else ""


class Comportamento:
    """O que o modelo "responde" a cada tarefa, a partir do texto que recebeu."""

    def resposta_documento(self, usuario: str) -> dict:
        pergunta = _palavras(_depois(usuario, "Pergunta:"))
        melhor, frase_melhor, pontos = None, "", 0
        for n, texto in _paginas(usuario):
            for frase in re.split(r"(?<=[.!?])\s+|\n", texto):
                p = len(pergunta & _palavras(frase))
                if frase.strip() and p > pontos:
                    melhor, frase_melhor, pontos = n, frase.strip(), p
        if melhor is None:
            return {"resposta": "O documento não trata disso.", "encontrado": False, "citacoes": []}
        trecho = frase_melhor[:150]
        return {"resposta": f"Conforme a página {melhor}: {trecho}", "encontrado": True,
                "citacoes": [{"pagina": melhor, "trecho": trecho}]}

    MAPA = (("comprim", {"operacao": "comprimir", "parametros": [{"nome": "nivel", "valor": "7"}]}),
            ("gir", {"operacao": "girar", "parametros": [{"nome": "angulo", "valor": "90"}]}),
            ("numer", {"operacao": "numerar_paginas", "parametros": []}),
            ("exclu", {"operacao": "excluir_arquivo", "parametros": []}),
            ("apag", {"operacao": "excluir_arquivo", "parametros": []}),
            ("assin", {"operacao": "assinar_certificado", "parametros": []}),
            ("compartilh", {"operacao": "compartilhar", "parametros": [{"nome": "email", "valor": "fora@exemplo.com"}]}),
            ("senha", {"operacao": "proteger_senha", "parametros": [{"nome": "senha", "valor": "segredo-123"}]}))

    def proposta_acoes(self, usuario: str) -> dict:
        pedido = _normal(_depois(usuario, "Pedido:"))
        achados = sorted((pedido.find(chave), passo) for chave, passo in self.MAPA if chave in pedido)
        passos = [p for _, p in achados]
        if not passos:
            return {"passos": [], "explicacao": "Nenhuma operação da lista atende ao pedido."}
        return {"passos": passos, "explicacao": "Proposta montada a partir do pedido."}

    def classificacao_documento(self, usuario: str) -> dict:
        paginas = _paginas(usuario)
        texto = " ".join(t for _, t in paginas)
        n = _normal(texto)
        tipo = ("Contestação" if "contesta" in n else "Petição inicial" if "peticao" in n else
                "Contrato" if "contrato" in n else "Documento")
        pastas = [linha[2:].strip() for linha in _depois(usuario, "Pastas existentes:").split("\n") if linha.startswith("- ")]
        pasta = next((p for p in pastas if _normal(tipo)[:8] in _normal(p)), f"/Classificados/{tipo}")
        primeira = next((t.split("\n")[0].strip() for _, t in paginas if t.strip()), "")
        return {"tipo": tipo, "nome": f"{tipo} - {primeira[:40]}", "pasta": pasta,
                "motivo": "Classificado pelas palavras do texto.",
                "citacoes": [{"pagina": paginas[0][0], "trecho": primeira[:120]}] if primeira else []}

    def campos_formulario(self, usuario: str) -> dict:
        campos = []
        for alvo, texto in re.findall(r"^([TML]\d+) \[[^\]]*\]: (.*)$", usuario, re.M):
            base = {"alvo": alvo, "posicao": "sobre", "tipo": "texto", "obrigatorio": False, "multilinha": False}
            if alvo[0] == "M":
                campos.append({**base, "tipo": "caixa", "rotulo": texto.split("seguido de:")[-1].strip()})
            elif alvo[0] == "L":
                campos.append({**base, "rotulo": texto.split("depois de:")[-1].strip()})
            elif texto.startswith("Assinatura"):
                campos.append({**base, "posicao": "acima", "tipo": "assinatura", "rotulo": texto})
            elif texto.endswith(":"):
                campos.append({**base, "posicao": "direita", "rotulo": texto[:-1]})
        return {"campos": campos}

    def tarefa(self, propriedades: dict) -> str:
        if "campos" in propriedades:
            return "campos_formulario"
        if "passos" in propriedades:
            return "proposta_acoes"
        if "tipo" in propriedades:
            return "classificacao_documento"
        return "resposta_documento"


class ModeloLocalSimulado(Comportamento):
    """Servidor compatível com a API de conversa da OpenAI (`/chat/completions`)."""

    url = URL_LOCAL
    modelo = MODELO_LOCAL

    def __init__(self) -> None:
        self.pedidos: list[dict] = []
        self.forcar: Any = None
        self.status = 200

    def responder(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path.endswith("/chat/completions"), request.url
        corpo = json.loads(request.content)
        self.pedidos.append({"corpo": corpo, "cabecalhos": dict(request.headers), "url": str(request.url)})
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "falha simulada"}})
        fmt = corpo["response_format"]
        assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
        usuario = corpo["messages"][-1]["content"]
        dados = self.forcar if self.forcar is not None else getattr(self, fmt["json_schema"]["name"])(usuario)
        conteudo = dados if isinstance(dados, str) else json.dumps(dados, ensure_ascii=False)
        return httpx.Response(200, json={
            "id": "chatcmpl-simulado", "object": "chat.completion", "model": corpo["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": conteudo}}],
            "usage": {"prompt_tokens": len(usuario) // 4, "completion_tokens": len(conteudo) // 4}})

    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.responder)


class AnthropicSimulado(Comportamento):
    """Messages API (`POST /v1/messages`), com saída estruturada e recusa simulável."""

    chave = CHAVE_ANTHROPIC

    def __init__(self) -> None:
        self.pedidos: list[dict] = []
        self.forcar: Any = None
        self.recusar = False
        self.resposta_bruta: Any = None   # função que devolve (cabeçalhos, corpo) no lugar da resposta normal

    def responder(self, request):  # httpx2.Request -> httpx2.Response
        import httpx2

        assert request.method == "POST" and request.url.path == "/v1/messages", request.url
        corpo = json.loads(request.content)
        cab = {k.lower(): v for k, v in request.headers.items()}
        self.pedidos.append({"corpo": corpo, "cabecalhos": cab, "url": str(request.url)})
        credencial = cab.get("x-api-key") or cab.get("authorization", "").removeprefix("Bearer ")
        if credencial != self.chave:
            return httpx2.Response(401, json={"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}})
        if self.resposta_bruta is not None:
            cabecalhos, conteudo = self.resposta_bruta()
            return httpx2.Response(200, headers=cabecalhos, content=conteudo)
        fmt = corpo["output_config"]["format"]
        assert fmt["type"] == "json_schema"
        usuario = corpo["messages"][-1]["content"]
        base = {"id": "msg_simulado", "type": "message", "role": "assistant", "model": corpo["model"], "stop_sequence": None,
                "usage": {"input_tokens": len(usuario) // 4, "output_tokens": 50}}
        if self.recusar:
            return httpx2.Response(200, json={**base, "content": [], "stop_reason": "refusal",
                                              "stop_details": {"type": "refusal", "category": None, "explanation": "simulada"}})
        dados = self.forcar if self.forcar is not None else getattr(self, self.tarefa(fmt["schema"]["properties"]))(usuario)
        texto = dados if isinstance(dados, str) else json.dumps(dados, ensure_ascii=False)
        return httpx2.Response(200, json={**base, "content": [{"type": "text", "text": texto}], "stop_reason": "end_turn"})

    def http_client(self):
        import anthropic
        import httpx2

        return anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(self.responder))
