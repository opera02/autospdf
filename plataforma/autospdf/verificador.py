"""Serviço verificador isolado: embrulha o pdfcraft-cli atrás de um endpoint HTTP mínimo.

Roda em contêiner próprio, sem privilégios, sem saída para a internet, com sistema de arquivos
somente leitura e /tmp em memória. Não acessa banco nem volumes de usuários: recebe apenas os
bytes que a plataforma já autorizou e devolve o resultado interpretado (sem covered_text, sem
caminhos, sem saída bruta). Não há servidor MCP do PdfCraft exposto.

  POST /auditar   corpo = PDF; cabeçalho X-Verificador-Token obrigatório
  POST /bates     vários PDFs num corpo empacotado (ver empacotar); devolve os PDFs numerados no mesmo formato
  POST /cabecalho um PDF empacotado com o pedido (ver conferir_cabecalho); devolve o PDF com cabeçalho e rodapé
  POST /campos    corpo = PDF; devolve as lacunas do formulário impresso, sem criar nada
  POST /linhas    um PDF empacotado com as páginas; devolve as linhas de texto e os espaços de marcar, com a posição
  POST /ocr/ler   um PDF empacotado com {idioma, paginas}; devolve {"leitura"} (palavras, caixas e confiança), sem alterar o PDF
  POST /ocr/aplicar  um PDF empacotado com {idioma, paginas, correcoes}; devolve o PDF revisado e a releitura, empacotados
  POST /oculto    corpo = PDF; devolve {"oculto"}: contagens por categoria e as revisões salvas (posições), sem conteúdo
  POST /oculto/remover  um PDF empacotado com {categorias}; devolve o PDF regravado sem elas
  POST /acessibilidade  corpo = PDF; devolve {"acessibilidade"}: regras, estados e achados do verificador
  POST /acessibilidade/corrigir  um PDF empacotado com {titulo, idioma, ordem_tabulacao, marcar_texto}; devolve o PDF e o que foi feito
  POST /texto/substituir  um PDF empacotado com o pedido (ver conferir_substituicao); devolve o PDF e o resumo, empacotados
  POST /desenhar  um PDF empacotado com os desenhos e carimbos (ver conferir_desenhos); devolve o PDF e o resumo
  POST /javascript  um PDF, a cópia dele sem os scripts de abertura e o pedido (ver conferir_javascript); roda o código do PDF com o
                    risco aceito pela pessoa e devolve o PDF e o que o código fez
  POST /anotar    um PDF empacotado com o pedido (ver conferir_anotacao); devolve o PDF e o resumo, empacotados
  POST /paragrafos/ler     um PDF empacotado com {paginas}; devolve {"leitura"} (texto e caixa de cada parágrafo), sem alterar o PDF
  POST /paragrafos/editar  um PDF empacotado com {edicoes} (ver conferir_edicoes_componente); devolve o PDF e as páginas lidas
                           antes e depois, empacotados
  GET  /saude

Edições e OCR rodam um de cada vez, com fila curta: quem não consegue a vaga recebe 503 (verificador_ocupado) e tenta de novo.
"""

from __future__ import annotations

import hmac
import json
import os
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from . import observabilidade

from . import revisao_ocr
from .adaptadores.pdfcraft import (CATEGORIAS_OCULTAS, IDIOMAS_OCR, MAX_BATES, Achado, DocumentoNumerado, FalhaExecucao, PdfCraft,
                                   ResultadoAuditoria, conferir_anotacao, conferir_desenhos, conferir_cabecalho, conferir_correcao_acessibilidade,
                                   conferir_edicoes_componente, conferir_javascript, conferir_substituicao, validar_linhas, paginas_paragrafos, validar_acessibilidade,
                                   validar_correcao, validar_feito_javascript, validar_feito_paragrafos, validar_leitura, validar_leitura_paragrafos,
                                   validar_oculto)


MAX_CABECALHO = 64 * 1024
MAX_CABECALHO_OCR = 16 * 1024 * 1024  # correções (até 65.536) no pedido; a releitura inteira na resposta
MAX_CABECALHO_EDICAO = 2 * 1024 * 1024  # até 200 alterações com 100.000 caracteres no total
MAX_RESPOSTA_PARAGRAFOS = 16 * 1024 * 1024  # as páginas editadas lidas antes e depois
MAX_FILA = 4  # pedidos esperando cada vaga; além disso a resposta é "ocupado" na hora
ESPERA_VAGA_S = 30
TEMPO_CONEXAO_S = 60  # leitura ou escrita parada não segura a vaga indefinidamente
_ROTAS = {"/auditar": 0, "/campos": 0, "/linhas": MAX_CABECALHO, "/bates": MAX_CABECALHO, "/cabecalho": MAX_CABECALHO,  # rota → folga além do limite do arquivo
          "/ocr/ler": MAX_CABECALHO, "/ocr/aplicar": MAX_CABECALHO_OCR, "/oculto": 0, "/oculto/remover": MAX_CABECALHO,
          "/acessibilidade": 0, "/acessibilidade/corrigir": MAX_CABECALHO, "/texto/substituir": MAX_CABECALHO, "/anotar": MAX_CABECALHO, "/desenhar": MAX_CABECALHO_EDICAO, "/javascript": MAX_CABECALHO_EDICAO,
          "/paragrafos/ler": MAX_CABECALHO, "/paragrafos/editar": MAX_CABECALHO_EDICAO}


def empacotar(cabecalho: dict, partes: list[bytes]) -> bytes:
    """4 bytes com o tamanho do cabeçalho JSON, o cabeçalho (com "tamanhos") e os arquivos em sequência."""
    cab = json.dumps({**cabecalho, "tamanhos": [len(p) for p in partes]}, ensure_ascii=False).encode("utf-8")
    return b"".join([struct.pack(">I", len(cab)), cab, *partes])


def desempacotar(corpo: bytes, max_cabecalho: int = MAX_CABECALHO) -> tuple[dict, list[bytes]]:
    n = struct.unpack(">I", corpo[:4])[0] if len(corpo) >= 4 else 0
    if not 2 <= n <= max_cabecalho or len(corpo) < 4 + n:
        raise ValueError("cabeçalho inválido")
    cab = json.loads(corpo[4:4 + n].decode("utf-8"))
    tamanhos = cab.get("tamanhos") if isinstance(cab, dict) else None
    if not isinstance(tamanhos, list) or not 1 <= len(tamanhos) <= MAX_BATES or any(type(x) is not int or x < 1 for x in tamanhos) \
            or sum(tamanhos) != len(corpo) - 4 - n:
        raise ValueError("tamanhos inválidos")
    partes, pos = [], 4 + n
    for x in tamanhos:
        partes.append(corpo[pos:pos + x])
        pos += x
    return cab, partes


class _Vaga:
    """Uma execução por vez, com no máximo MAX_FILA pedidos esperando, cada um por até ESPERA_VAGA_S."""

    def __init__(self) -> None:
        self._vez = threading.Semaphore(1)
        self._lugares = threading.Semaphore(1 + MAX_FILA)

    def ocupar(self) -> bool:
        if not self._lugares.acquire(blocking=False):
            return False
        if self._vez.acquire(timeout=ESPERA_VAGA_S):
            return True
        self._lugares.release()
        return False

    def liberar(self) -> None:
        self._vez.release()
        self._lugares.release()


def _token() -> str:
    arq = os.environ.get("AUTOSPDF_VERIFICADOR_TOKEN_ARQUIVO")
    if arq:
        return Path(arq).read_text(encoding="utf-8").strip()
    return os.environ.get("AUTOSPDF_VERIFICADOR_TOKEN", "")


def _pedido_ocr(cab: dict, com_correcoes: bool) -> dict:
    """Só o que o contrato prevê chega ao componente: idioma da lista, páginas inteiras e correções validadas."""
    chaves = {"idioma", "paginas", "tamanhos"} | ({"correcoes"} if com_correcoes else set())
    paginas = cab.get("paginas")
    if set(cab) - chaves or (com_correcoes and "correcoes" not in cab) or cab.get("idioma") not in IDIOMAS_OCR:
        raise ValueError("pedido fora do contrato")
    if paginas is not None and (not isinstance(paginas, list) or not 1 <= len(paginas) <= revisao_ocr.MAX_PAGINAS
                                or any(type(n) is not int or not 1 <= n <= 100_000 for n in paginas)):
        raise ValueError("páginas inválidas")
    pedido = {"idioma": cab["idioma"], "paginas": paginas}
    if com_correcoes:
        pedido["correcoes"] = revisao_ocr.validar_correcoes(cab["correcoes"])
    return pedido


def servir(porta: int = 8090, host: str | None = None) -> None:
    token = _token()
    if len(token) < 24:
        sys.exit("AUTOSPDF_VERIFICADOR_TOKEN(_ARQUIVO) ausente ou curto demais")
    limite = int(os.environ.get("AUTOSPDF_MAX_UPLOAD_MB", "100")) * 1024 * 1024
    limite_auditar = max(limite, int(os.environ.get("AUTOSPDF_MAX_ARQUIVO_MB") or 0) * 1024 * 1024)   # só lê: não guarda cópias (ADR 79)
    pc = PdfCraft(os.environ.get("AUTOSPDF_PDFCRAFT_CLI", "pdfcraft-cli"), Path(os.environ.get("AUTOSPDF_DIR_TEMP", "/tmp/verificador")),
                  int(os.environ.get("AUTOSPDF_TIMEOUT_PDFCRAFT_S", "60")), int(os.environ.get("AUTOSPDF_MEMORIA_PDFCRAFT_MB", "1024")),
                  tesseract=os.environ.get("AUTOSPDF_TESSERACT", ""), tessdata=os.environ.get("AUTOSPDF_TESSDATA", ""),
                  timeout_ocr_s=max(30, int(os.environ.get("AUTOSPDF_TIMEOUT_OCR_S", "600"))))

    um_por_vez = _Vaga()  # edições guardam os arquivos inteiros em memória
    um_ocr = _Vaga()  # o OCR demora: tem fila própria, para não segurar as edições curtas

    class Manipulador(BaseHTTPRequestHandler):
        server_version = "verificador"
        sys_version = ""
        timeout = TEMPO_CONEXAO_S

        def log_message(self, formato, *args):  # sem nomes, caminhos ou conteúdo nos logs
            sys.stderr.write("verificador %s %s\n" % (self.command, args[1] if len(args) > 1 else ""))

        def _json(self, status: int, corpo: dict) -> None:
            self._enviar(status, "application/json", json.dumps(corpo).encode())

        def _enviar(self, status: int, tipo: str, dados: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(dados)))
            self.end_headers()
            self.wfile.write(dados)

        def do_GET(self):
            if self.path == "/saude":
                self._json(200, {"estado": "ok", "ferramenta": pc.versao()})
            else:
                self._json(404, {"erro": "nao_encontrado"})

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            recusa = (404, "nao_encontrado") if self.path not in _ROTAS else None
            if recusa is None and not hmac.compare_digest(self.headers.get("X-Verificador-Token", "").encode(), token.encode()):
                recusa = (401, "nao_autorizado")
            if recusa:
                self.close_connection = True
                self._descartar(min(max(n, 0), limite))
                return self._json(recusa[0], {"erro": recusa[1]})
            if n <= 0 or n > (limite_auditar if self.path == "/auditar" else limite) + _ROTAS[self.path]:
                self.close_connection = True  # não lê o corpo: recusa e encerra a conexão
                return self._json(413, {"erro": "tamanho_invalido"})
            if self.path == "/auditar":
                return self._json(200, pc.auditar_tarjas(self.rfile.read(n)).como_dict())
            vaga = um_ocr if self.path.startswith("/ocr/") else um_por_vez
            if not vaga.ocupar():  # o corpo só é lido por quem tem a vaga; o de quem é recusado é descartado
                self._descartar(n)
                return self._json(503, {"erro": "verificador_ocupado", "mensagem": "O serviço do PdfCraft está ocupado."})
            try:
                {"/ocr/ler": self._ocr_ler, "/ocr/aplicar": self._ocr_aplicar,
                 "/bates": self._bates, "/cabecalho": self._cabecalho, "/campos": self._campos, "/linhas": self._linhas, "/oculto": self._oculto,
                 "/oculto/remover": self._oculto_remover, "/acessibilidade": self._acessibilidade,
                 "/acessibilidade/corrigir": self._acessibilidade_corrigir, "/texto/substituir": self._substituir,
                 "/anotar": self._anotar, "/desenhar": self._desenhar, "/javascript": self._javascript, "/paragrafos/ler": self._paragrafos_ler,
                 "/paragrafos/editar": self._paragrafos_editar}[self.path](self.rfile.read(n))
            except FalhaExecucao as f:
                self._json(422, {"erro": f.codigo, "mensagem": f.mensagem})
            finally:
                vaga.liberar()

        def _descartar(self, n: int) -> None:
            """Consome o corpo sem guardá-lo: fechar com dados pendentes faria o cliente perder a resposta."""
            while n > 0 and (bloco := self.rfile.read(min(n, 64 * 1024))):
                n -= len(bloco)

        def _cabecalho(self, corpo: bytes) -> None:
            try:
                cab, documentos = desempacotar(corpo)
                if len(documentos) != 1:
                    raise ValueError("um documento por vez")
                pedido = conferir_cabecalho(cab)
            except (ValueError, KeyError, TypeError):
                return self._json(400, {"erro": "pedido_invalido"})
            self._enviar(200, "application/pdf", pc.cabecalho_rodape(documentos[0], **pedido))

        def _linhas(self, corpo: bytes) -> None:
            if (r := self._paragrafos(corpo, "paginas", paginas_paragrafos, MAX_CABECALHO)) is not None:
                self._json(200, {"linhas": pc.ler_linhas(r[1], r[0])})

        def _campos(self, corpo: bytes) -> None:
            self._json(200, {"campos": pc.detectar_campos(corpo)})

        def _um_documento(self, corpo: bytes, chaves: set[str]) -> tuple[dict, bytes] | None:
            try:
                cab, documentos = desempacotar(corpo)
                if len(documentos) != 1 or set(cab) != chaves | {"tamanhos"}:
                    raise ValueError("pedido fora do contrato")
                return cab, documentos[0]
            except (ValueError, KeyError, TypeError):
                self._json(400, {"erro": "pedido_invalido"})
                return None

        def _oculto(self, corpo: bytes) -> None:
            self._json(200, {"oculto": pc.informacao_oculta(corpo)})

        def _oculto_remover(self, corpo: bytes) -> None:
            if (r := self._um_documento(corpo, {"categorias"})) is None:
                return
            cats = r[0]["categorias"]
            if not isinstance(cats, list) or not cats or len(set(cats)) != len(cats) or any(c not in CATEGORIAS_OCULTAS for c in cats):
                return self._json(400, {"erro": "pedido_invalido"})
            self._enviar(200, "application/pdf", pc.remover_oculto(r[1], cats))

        def _acessibilidade(self, corpo: bytes) -> None:
            self._json(200, {"acessibilidade": pc.verificar_acessibilidade(corpo)})

        def _acessibilidade_corrigir(self, corpo: bytes) -> None:
            if (r := self._um_documento(corpo, {"titulo", "idioma", "ordem_tabulacao", "marcar_texto"})) is None:
                return
            cab, dados = r
            if type(cab["ordem_tabulacao"]) is not bool or type(cab["marcar_texto"]) is not bool:
                return self._json(400, {"erro": "pedido_invalido"})
            conferir_correcao_acessibilidade(cab["titulo"], cab["idioma"])
            novo, feito = pc.corrigir_acessibilidade(dados, titulo=cab["titulo"], idioma=cab["idioma"],
                                                     ordem_tabulacao=cab["ordem_tabulacao"], marcar_texto=cab["marcar_texto"])
            self._enviar(200, "application/octet-stream", empacotar({"feito": feito}, [novo]))

        def _substituir(self, corpo: bytes) -> None:
            self._com_pedido(corpo, conferir_substituicao, pc.substituir_texto)

        def _anotar(self, corpo: bytes) -> None:
            self._com_pedido(corpo, conferir_anotacao, pc.anotar)

        def _desenhar(self, corpo: bytes) -> None:
            self._com_pedido(corpo, conferir_desenhos, pc.desenhar, MAX_CABECALHO_EDICAO)

        def _javascript(self, corpo: bytes) -> None:
            try:
                cab, documentos = desempacotar(corpo, MAX_CABECALHO_EDICAO)
                pedido = conferir_javascript({k: v for k, v in cab.items() if k != "tamanhos"})
                if len(documentos) > 2:
                    raise ValueError("documentos demais")
            except (ValueError, KeyError, TypeError, FalhaExecucao):
                return self._json(400, {"erro": "pedido_invalido"})
            novo, feito = pc.executar_javascript(documentos[0], documentos[1] if len(documentos) == 2 else None, **pedido)
            self._enviar(200, "application/octet-stream", empacotar({"feito": feito}, [novo]))

        def _paragrafos(self, corpo: bytes, chave: str, conferir, maximo: int):
            try:
                cab, documentos = desempacotar(corpo, maximo)
                if len(documentos) != 1 or set(cab) != {chave, "tamanhos"}:
                    raise ValueError("pedido fora do contrato")
                return conferir(cab[chave]), documentos[0]
            except (ValueError, KeyError, TypeError):
                self._json(400, {"erro": "pedido_invalido"})
                return None

        def _paragrafos_ler(self, corpo: bytes) -> None:
            if (r := self._paragrafos(corpo, "paginas", paginas_paragrafos, MAX_CABECALHO)) is not None:
                self._json(200, {"leitura": pc.ler_paragrafos(r[1], r[0])})

        def _paragrafos_editar(self, corpo: bytes) -> None:
            if (r := self._paragrafos(corpo, "edicoes", conferir_edicoes_componente, MAX_CABECALHO_EDICAO)) is not None:
                novo, feito = pc.editar_paragrafos(r[1], r[0])
                self._enviar(200, "application/octet-stream", empacotar({"feito": feito}, [novo]))

        def _com_pedido(self, corpo: bytes, conferir, executar, maximo: int = MAX_CABECALHO) -> None:
            try:
                cab, documentos = desempacotar(corpo, maximo)
                if len(documentos) != 1:
                    raise ValueError("um documento por vez")
                cab.pop("tamanhos", None)
                conferir(cab)
            except (ValueError, KeyError, TypeError):
                return self._json(400, {"erro": "pedido_invalido"})
            novo, feito = executar(documentos[0], **cab)
            self._enviar(200, "application/octet-stream", empacotar({"feito": feito}, [novo]))

        def _ocr(self, corpo: bytes, com_correcoes: bool) -> tuple[dict, bytes] | None:
            try:
                cab, documentos = desempacotar(corpo, MAX_CABECALHO_OCR if com_correcoes else MAX_CABECALHO)
                if len(documentos) != 1:
                    raise ValueError("um documento por vez")
                return _pedido_ocr(cab, com_correcoes), documentos[0]
            except (ValueError, KeyError, TypeError):
                self._json(400, {"erro": "pedido_invalido"})
                return None

        def _ocr_ler(self, corpo: bytes) -> None:
            if (r := self._ocr(corpo, False)) is not None:
                pedido, dados = r
                self._json(200, {"leitura": pc.ler_ocr(dados, pedido["idioma"], pedido["paginas"])})

        def _ocr_aplicar(self, corpo: bytes) -> None:
            if (r := self._ocr(corpo, True)) is not None:
                pedido, dados = r
                novo, releitura = pc.aplicar_revisao_ocr(dados, pedido["idioma"], pedido["paginas"], pedido["correcoes"])
                self._enviar(200, "application/octet-stream", empacotar({"leitura": releitura}, [novo]))

        def _bates(self, corpo: bytes) -> None:
            try:
                cab, documentos = desempacotar(corpo)
                pedido = {k: cab[k] for k in ("prefixo", "sufixo", "digitos", "inicio")}
                if any(type(pedido[k]) is not str for k in ("prefixo", "sufixo")) or any(type(pedido[k]) is not int for k in ("digitos", "inicio")):
                    raise ValueError("tipos inválidos")
            except (ValueError, KeyError):
                return self._json(400, {"erro": "pedido_invalido"})
            r = pc.numerar_bates(documentos, **pedido)
            self._enviar(200, "application/octet-stream",
                         empacotar({"intervalos": [[d.primeiro, d.ultimo, d.paginas] for d in r]}, [d.dados for d in r]))

    host = host or os.environ.get("AUTOSPDF_VERIFICADOR_HOST", "0.0.0.0")
    sys.stderr.write(f"verificador pronto em {host}:{porta}\n")
    sys.stderr.flush()
    ThreadingHTTPServer((host, porta), Manipulador).serve_forever()


class ClienteVerificador:
    """Usado pela plataforma no modo AUTOSPDF_PDFCRAFT_MODO=servico."""

    def __init__(self, url: str, token: str, timeout_s: int = 90, timeout_ocr_s: int = 630) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s
        self.timeout_ocr_s = timeout_ocr_s

    def auditar(self, dados: bytes) -> ResultadoAuditoria:
        try:
            with observabilidade.filho("POST /auditar", "cliente", {"autospdf.componente": "verificador", "url.path": "/auditar",
                                                                    "http.request.method": "POST"}) as tr:
                blocos = (dados[i:i + 1024 * 1024] for i in range(0, len(dados), 1024 * 1024))   # em bytes, o httpx copiaria o arquivo inteiro
                r = httpx.post(f"{self.url}/auditar", content=blocos, timeout=self.timeout_s,
                               headers={"X-Verificador-Token": self.token, "Content-Type": "application/pdf", "Content-Length": str(len(dados)),
                                        **observabilidade.cabecalhos()})
                tr.atributo("http.response.status_code", r.status_code)
            r.raise_for_status()
            d = r.json()
            achados = [Achado(int(a["pagina"]), str(a["tipo"]), str(a["descricao"]), [float(x) for x in a["retangulo"]],
                              bool(a["texto_extraivel"])) for a in d.get("achados", [])]
            if d.get("estado") not in ("sem_indicios", "indicios", "inconclusiva"):
                raise ValueError("estado inválido")
            return ResultadoAuditoria(d["estado"], achados, d.get("motivo"), d.get("codigo"), int(d.get("duracao_ms", 0)),
                                      str(d.get("ferramenta", "pdfcraft-cli")))
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return ResultadoAuditoria("inconclusiva", codigo="verificador_indisponivel",
                                      motivo="Verificação inconclusiva: o serviço verificador está fora do ar.")
        except httpx.TimeoutException:
            return ResultadoAuditoria("inconclusiva", codigo="tempo_excedido", motivo="Verificação inconclusiva: o verificador excedeu o tempo limite.")
        except Exception:
            return ResultadoAuditoria("inconclusiva", codigo="verificador_indisponivel",
                                      motivo="Verificação inconclusiva: o serviço verificador não respondeu corretamente.")

    def numerar_bates(self, documentos: list[bytes], *, prefixo: str, sufixo: str, digitos: int, inicio: int) -> list[DocumentoNumerado]:
        def ler(r: httpx.Response) -> list[DocumentoNumerado]:
            cab, partes = desempacotar(r.content)
            if len(partes) != len(documentos) or len(cab["intervalos"]) != len(partes):
                raise ValueError("resposta incompleta")
            return [DocumentoNumerado(d, int(a), int(b), int(n)) for d, (a, b, n) in zip(partes, cab["intervalos"])]

        return self._pedir("/bates", empacotar({"prefixo": prefixo, "sufixo": sufixo, "digitos": digitos, "inicio": inicio}, documentos), ler)

    def cabecalho_rodape(self, dados: bytes, **pedido) -> bytes:
        return self._pedir("/cabecalho", empacotar(pedido, [dados]), lambda r: r.content)

    def ler_linhas(self, dados: bytes, paginas: list[int]) -> list[dict]:
        paginas = paginas_paragrafos(paginas)
        return self._pedir("/linhas", empacotar({"paginas": paginas}, [dados]), lambda r: validar_linhas(r.json()["linhas"], paginas))

    def detectar_campos(self, dados: bytes) -> list[dict]:
        def ler(r: httpx.Response) -> list[dict]:
            return [{"pagina": int(c["pagina"]), "tipo": str(c["tipo"]), "nome": str(c["nome"]), "casas": c["casas"],
                     "retangulo": [float(v) for v in c["retangulo"]]} for c in r.json()["campos"]]

        return self._pedir("/campos", dados, ler)

    def ler_ocr(self, dados: bytes, idioma: str, paginas: list[int] | None) -> dict:
        """A leitura volta conferida de novo aqui (validar_leitura): o serviço processa arquivos não confiáveis."""
        return self._pedir("/ocr/ler", empacotar({"idioma": idioma, "paginas": paginas}, [dados]),
                           lambda r: validar_leitura(r.json()["leitura"]), self.timeout_ocr_s)

    def aplicar_revisao_ocr(self, dados: bytes, idioma: str, paginas: list[int] | None, correcoes: list[dict]) -> tuple[bytes, dict]:
        def ler(r: httpx.Response) -> tuple[bytes, dict]:
            cab, partes = desempacotar(r.content, MAX_CABECALHO_OCR)
            if len(partes) != 1:
                raise ValueError("resposta incompleta")
            return partes[0], validar_leitura(cab["leitura"])

        return self._pedir("/ocr/aplicar", empacotar({"idioma": idioma, "paginas": paginas, "correcoes": correcoes}, [dados]), ler,
                           self.timeout_ocr_s)

    def informacao_oculta(self, dados: bytes) -> dict:
        return self._pedir("/oculto", dados, lambda r: validar_oculto(r.json()["oculto"], len(dados)))

    def remover_oculto(self, dados: bytes, categorias: list[str]) -> bytes:
        return self._pedir("/oculto/remover", empacotar({"categorias": list(categorias)}, [dados]), lambda r: r.content)

    def verificar_acessibilidade(self, dados: bytes) -> dict:
        return self._pedir("/acessibilidade", dados, lambda r: validar_acessibilidade(r.json()["acessibilidade"]))

    def corrigir_acessibilidade(self, dados: bytes, *, titulo: str, idioma: str, ordem_tabulacao: bool, marcar_texto: bool) -> tuple[bytes, dict]:
        def ler(r: httpx.Response) -> tuple[bytes, dict]:
            cab, partes = desempacotar(r.content)
            if len(partes) != 1:
                raise ValueError("resposta incompleta")
            return partes[0], validar_correcao(cab["feito"])

        pedido = {"titulo": titulo, "idioma": idioma, "ordem_tabulacao": ordem_tabulacao, "marcar_texto": marcar_texto}
        return self._pedir("/acessibilidade/corrigir", empacotar(pedido, [dados]), ler)

    def substituir_texto(self, dados: bytes, **pedido) -> tuple[bytes, dict]:
        conferir_substituicao(pedido)
        return self._pedir("/texto/substituir", empacotar(pedido, [dados]), self._pdf_e_feito)

    def anotar(self, dados: bytes, **pedido) -> tuple[bytes, dict]:
        conferir_anotacao(pedido)
        return self._pedir("/anotar", empacotar(pedido, [dados]), self._pdf_e_feito, self.timeout_s * 8)

    def desenhar(self, dados: bytes, **pedido) -> tuple[bytes, dict]:
        conferir_desenhos(pedido)
        return self._pedir("/desenhar", empacotar(pedido, [dados]), self._pdf_e_feito, self.timeout_s * 8)

    def executar_javascript(self, dados: bytes, sem_abertura: bytes | None, **pedido) -> tuple[bytes, dict]:
        conferir_javascript(pedido)

        def ler(r: httpx.Response) -> tuple[bytes, dict]:
            novo, feito = self._pdf_e_feito(r)
            return novo, validar_feito_javascript(feito)

        return self._pedir("/javascript", empacotar(pedido, [dados, *([sem_abertura] if sem_abertura else [])]), ler, self.timeout_s * 6)

    def ler_paragrafos(self, dados: bytes, paginas: list[int]) -> dict:
        """A leitura volta conferida de novo aqui (validar_leitura_paragrafos): o serviço processa arquivos não confiáveis."""
        paginas = paginas_paragrafos(paginas)

        def ler(r: httpx.Response) -> dict:
            leitura = validar_leitura_paragrafos(r.json()["leitura"])
            if [p["pagina"] for p in leitura["paginas"]] != paginas:
                raise ValueError("páginas diferentes das pedidas")
            return leitura

        return self._pedir("/paragrafos/ler", empacotar({"paginas": paginas}, [dados]), ler)

    def editar_paragrafos(self, dados: bytes, edicoes: list[dict]) -> tuple[bytes, dict]:
        edicoes = conferir_edicoes_componente(edicoes)

        def ler(r: httpx.Response) -> tuple[bytes, dict]:
            cab, partes = desempacotar(r.content, MAX_RESPOSTA_PARAGRAFOS)
            if len(partes) != 1 or set(cab) != {"feito", "tamanhos"}:
                raise ValueError("resposta incompleta")
            feito = validar_feito_paragrafos(cab["feito"])
            if [p["pagina"] for p in feito["paginas"]] != sorted({e["pagina"] for e in edicoes}):
                raise ValueError("páginas diferentes das pedidas")
            return partes[0], feito

        return self._pedir("/paragrafos/editar", empacotar({"edicoes": edicoes}, [dados]), ler, self.timeout_s * 8)

    @staticmethod
    def _pdf_e_feito(r: httpx.Response) -> tuple[bytes, dict]:
        cab, partes = desempacotar(r.content)
        if len(partes) != 1 or not isinstance(cab.get("feito"), dict):
            raise ValueError("resposta incompleta")
        return partes[0], cab["feito"]

    def _pedir(self, rota: str, corpo: bytes, ler, timeout_s: float | None = None):
        try:
            with observabilidade.filho(f"POST {rota}", "cliente", {"autospdf.componente": "verificador", "url.path": rota,
                                                                   "http.request.method": "POST"}) as tr:
                r = httpx.post(self.url + rota, content=corpo, timeout=httpx.Timeout(timeout_s or self.timeout_s * 4, connect=10),
                               headers={"X-Verificador-Token": self.token, "Content-Type": "application/octet-stream",
                                        **observabilidade.cabecalhos()})
                tr.atributo("http.response.status_code", r.status_code)
            if r.status_code == 422:
                raise FalhaExecucao(str(r.json()["erro"])[:60], str(r.json()["mensagem"])[:300])
            if r.status_code == 503:  # fila cheia: a fila da plataforma espera e repete, sem gastar tentativa
                raise FalhaExecucao("verificador_ocupado", "O serviço do PdfCraft está ocupado. Tente de novo em instantes.")
            r.raise_for_status()
            return ler(r)
        except FalhaExecucao:
            raise
        except httpx.ReadTimeout:
            raise FalhaExecucao("tempo_excedido", "O PdfCraft excedeu o tempo limite.") from None
        except Exception:
            raise FalhaExecucao("verificador_indisponivel", "O serviço do PdfCraft não respondeu corretamente. Tente de novo em instantes.") from None

    def saude(self) -> bool:
        try:
            return httpx.get(f"{self.url}/saude", timeout=5).status_code == 200
        except Exception:
            return False
