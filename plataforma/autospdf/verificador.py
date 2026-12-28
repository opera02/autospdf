"""Serviço verificador isolado: embrulha o pdfcraft-cli atrás de um endpoint HTTP mínimo.

Roda em contêiner próprio, sem privilégios, sem saída para a internet, com sistema de arquivos
somente leitura e /tmp em memória. Não acessa banco nem volumes de usuários: recebe apenas os
bytes que a plataforma já autorizou e devolve o resultado interpretado (sem covered_text, sem
caminhos, sem saída bruta). Não há servidor MCP do PdfCraft exposto. Os PDFs vão do pedido para uma
pasta do /tmp e dela para a resposta, em blocos; a pasta é apagada antes de a resposta terminar.

  POST /auditar   corpo = PDF; cabeçalho X-Verificador-Token obrigatório
  POST /bates     vários PDFs num corpo empacotado (ver empacotar); devolve os PDFs numerados no mesmo formato
  POST /cabecalho um PDF empacotado com o pedido (ver conferir_cabecalho); devolve o PDF com cabeçalho e rodapé
  POST /campos    corpo = PDF; devolve as lacunas do formulário impresso, sem criar nada
  POST /linhas    um PDF empacotado com as páginas; devolve as linhas de texto e os espaços de marcar, com a posição
  POST /buscar    um PDF empacotado com {termo}; devolve {"busca"}: a página e a posição de cada ocorrência, sem texto nenhum
  POST /texto     um PDF empacotado com {pagina, area}; devolve {"copia"}: o texto da página, ou o da área
  POST /letras    um PDF empacotado com {pagina}; devolve {"letras"}: as linhas da página com a caixa de cada letra, para selecionar na tela
  POST /ocr/ler   um PDF empacotado com {idioma, paginas, rapida}; devolve {"leitura"} (palavras, caixas e confiança), sem alterar o PDF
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
  POST /preto-branco  um PDF empacotado com {limiar}; devolve o PDF com as imagens em 1 bit e as contagens (programa plataforma/traco)
  POST /regravar  um PDF empacotado com {web}; devolve o PDF regravado pelo qpdf, com a primeira página no começo ou só recomprimido
  POST /paragrafos/ler     um PDF empacotado com {paginas}; devolve {"leitura"} (texto e caixa de cada parágrafo), sem alterar o PDF
  POST /paragrafos/editar  um PDF empacotado com {edicoes} (ver conferir_edicoes_componente); devolve o PDF e as páginas lidas
                           antes e depois, empacotados
  GET  /saude     diz também que programas opcionais existem aqui ("recursos")

Edições e OCR rodam um de cada vez, com fila curta: quem não consegue a vaga recebe 503 (verificador_ocupado) e tenta de novo.
"""

from __future__ import annotations

import hmac
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from . import observabilidade, pdf_util, revisao_ocr
from .adaptadores.pdfcraft import (CATEGORIAS_OCULTAS, IDIOMAS_OCR, MAX_BATES, RECURSOS, Achado, DocumentoNumerado, FalhaExecucao, PdfCraft,
                                   ResultadoAuditoria, conferir_anotacao, conferir_area, conferir_desenhos, conferir_cabecalho, conferir_correcao_acessibilidade,
                                   conferir_edicoes_componente, conferir_estilo_bates, conferir_javascript, conferir_preto_branco, conferir_regravar, conferir_substituicao, conferir_termo,
                                   validar_busca, validar_contas, validar_letras, validar_linhas, validar_texto_copiado, paginas_paragrafos, validar_acessibilidade,
                                   prazo_para, tamanho_de, validar_correcao, validar_feito_javascript, validar_feito_paragrafos, validar_leitura,
                                   validar_leitura_paragrafos, validar_oculto)


MAX_CABECALHO = 64 * 1024
MAX_CABECALHO_OCR = 16 * 1024 * 1024  # correções (até 65.536) no pedido; a releitura inteira na resposta
MAX_CABECALHO_EDICAO = 2 * 1024 * 1024  # até 200 alterações com 100.000 caracteres no total
MAX_RESPOSTA_PARAGRAFOS = 16 * 1024 * 1024  # as páginas editadas lidas antes e depois
MAX_FILA = 4  # pedidos esperando cada vaga; além disso a resposta é "ocupado" na hora
ESPERA_VAGA_S = 30
TEMPO_CONEXAO_S = 60  # leitura ou escrita parada não segura a vaga indefinidamente
_ROTAS = {"/auditar": 0, "/campos": 0, "/linhas": MAX_CABECALHO, "/buscar": MAX_CABECALHO, "/texto": MAX_CABECALHO, "/letras": MAX_CABECALHO,
    "/bates": MAX_CABECALHO, "/cabecalho": MAX_CABECALHO,  # rota → folga além do limite do arquivo
          "/ocr/ler": MAX_CABECALHO, "/ocr/aplicar": MAX_CABECALHO_OCR, "/oculto": 0, "/oculto/remover": MAX_CABECALHO,
          "/acessibilidade": 0, "/acessibilidade/corrigir": MAX_CABECALHO, "/texto/substituir": MAX_CABECALHO, "/anotar": MAX_CABECALHO, "/desenhar": MAX_CABECALHO_EDICAO, "/javascript": MAX_CABECALHO_EDICAO,
          "/paragrafos/ler": MAX_CABECALHO, "/paragrafos/editar": MAX_CABECALHO_EDICAO, "/preto-branco": MAX_CABECALHO, "/regravar": MAX_CABECALHO}
# As que trabalham no documento inteiro aceitam até o limite do arquivo; as outras recebem só as páginas do pedido (ADR 83).
_ARQUIVO_INTEIRO = {"/auditar", "/bates", "/cabecalho", "/oculto", "/oculto/remover", "/acessibilidade", "/acessibilidade/corrigir", "/javascript",
                    "/preto-branco", "/regravar"}
# Cada grupo tem a sua fila, para não segurar as edições curtas: o que demora, e a procura e a cópia de texto do visualizador.
_DEMORADAS = {"/ocr/ler", "/ocr/aplicar", "/preto-branco"}
_LEITURAS = {"/buscar", "/texto", "/letras"}
BLOCO = 1024 * 1024


def _inicio(cabecalho: dict, tamanhos: list[int]) -> bytes:
    cab = json.dumps({**cabecalho, "tamanhos": tamanhos}, ensure_ascii=False).encode("utf-8")
    return struct.pack(">I", len(cab)) + cab


def empacotar(cabecalho: dict, partes: list[bytes]) -> bytes:
    """4 bytes com o tamanho do cabeçalho JSON, o cabeçalho (com "tamanhos") e os arquivos em sequência."""
    return b"".join([_inicio(cabecalho, [len(p) for p in partes]), *partes])


def _ler_pacote(ler, total: int, max_cabecalho: int, abrir) -> tuple[dict, list]:
    """Desfaz empacotar, em blocos. `ler(n)` devolve até n bytes; cada arquivo vai para `abrir(i)`, e volta a lista deles."""
    def exatos(n: int) -> bytes:
        saida = b""
        while len(saida) < n:
            if not (bloco := ler(n - len(saida))):
                raise ValueError("corpo incompleto")
            saida += bloco
        return saida

    n = struct.unpack(">I", exatos(4))[0] if total >= 4 else 0
    if not 2 <= n <= max_cabecalho or total < 4 + n:
        raise ValueError("cabeçalho inválido")
    cab = json.loads(exatos(n).decode("utf-8"))
    tamanhos = cab.get("tamanhos") if isinstance(cab, dict) else None
    if not isinstance(tamanhos, list) or not 1 <= len(tamanhos) <= MAX_BATES or any(type(x) is not int or x < 1 for x in tamanhos) \
            or sum(tamanhos) != total - 4 - n:
        raise ValueError("tamanhos inválidos")
    destinos = []
    for i, x in enumerate(tamanhos):
        destinos.append(abrir(i))
        _copiar(ler, x, destinos[-1])
    return cab, destinos


def _copiar(ler, n: int, destino) -> None:
    while n > 0:
        if not (bloco := ler(min(n, BLOCO))):
            raise ValueError("corpo incompleto")
        destino.write(bloco)
        n -= len(bloco)


def _em_blocos(partes: list[bytes | Path]):
    for p in partes:
        if isinstance(p, Path):
            with open(p, "rb") as f:
                while bloco := f.read(BLOCO):
                    yield bloco
        else:
            yield from (p[i:i + BLOCO] for i in range(0, len(p), BLOCO))   # em bytes, o httpx copiaria o arquivo inteiro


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
    chaves = {"idioma", "paginas", "tamanhos"} | ({"correcoes"} if com_correcoes else {"rapida"})
    paginas = cab.get("paginas")
    if set(cab) - chaves or (com_correcoes and "correcoes" not in cab) or cab.get("idioma") not in IDIOMAS_OCR or type(cab.get("rapida", False)) is not bool:
        raise ValueError("pedido fora do contrato")
    if paginas is not None and (not isinstance(paginas, list) or not 1 <= len(paginas) <= revisao_ocr.MAX_PAGINAS
                                or any(type(n) is not int or not 1 <= n <= 100_000 for n in paginas)):
        raise ValueError("páginas inválidas")
    pedido = {"idioma": cab["idioma"], "paginas": paginas}
    if com_correcoes:
        pedido["correcoes"] = revisao_ocr.validar_correcoes(cab["correcoes"])
    else:
        pedido["rapida"] = cab.get("rapida", False)
    return pedido


def _json(status: int, corpo: dict) -> tuple[int, str, list]:
    return status, "application/json", [json.dumps(corpo).encode()]


def _pacote(cabecalho: dict, pdfs: list[Path]) -> tuple[int, str, list]:
    return 200, "application/octet-stream", [_inicio(cabecalho, [tamanho_de(p) for p in pdfs]), *pdfs]


def _um(documentos: list[Path], cab: dict | None = None, chaves: set[str] = frozenset()) -> Path:
    if len(documentos) != 1 or (cab is not None and set(cab) != chaves | {"tamanhos"}):
        raise ValueError("pedido fora do contrato")
    return documentos[0]


def _acoes(pc: PdfCraft) -> dict:
    """rota → ação(cabeçalho, PDFs) → (status, tipo, partes da resposta). ValueError, KeyError e TypeError são "pedido fora do contrato": o
    pedido é todo conferido antes de o componente rodar."""
    def auditar(_, docs):
        return _json(200, pc.auditar_tarjas(_um(docs)).como_dict())

    def cabecalho(cab, docs):
        return 200, "application/pdf", [pc.cabecalho_rodape(_um(docs), **conferir_cabecalho(cab))]

    def linhas(cab, docs):
        return _json(200, {"linhas": pc.ler_linhas(_um(docs, cab, {"paginas"}), paginas_paragrafos(cab["paginas"]))})

    def buscar(cab, docs):
        return _json(200, {"busca": pc.buscar(_um(docs, cab, {"termo"}), conferir_termo(cab["termo"]))})

    def texto(cab, docs):
        return _json(200, {"copia": pc.texto_da_pagina(_um(docs, cab, {"pagina", "area"}), *conferir_area(cab["pagina"], cab["area"]))})

    def letras(cab, docs):
        return _json(200, {"letras": pc.letras_da_pagina(_um(docs, cab, {"pagina"}), conferir_area(cab["pagina"], None)[0])})

    def campos(_, docs):
        return _json(200, {"campos": pc.detectar_campos(_um(docs))})

    def ocultas(_, docs):
        return _json(200, {"oculto": pc.informacao_oculta(_um(docs))})

    def remover_ocultas(cab, docs):
        doc, cats = _um(docs, cab, {"categorias"}), cab["categorias"]
        if not isinstance(cats, list) or not cats or len(set(cats)) != len(cats) or any(c not in CATEGORIAS_OCULTAS for c in cats):
            raise ValueError("categorias inválidas")
        return 200, "application/pdf", [pc.remover_oculto(doc, cats)]

    def acessibilidade(_, docs):
        return _json(200, {"acessibilidade": pc.verificar_acessibilidade(_um(docs))})

    def corrigir_acessibilidade(cab, docs):
        doc = _um(docs, cab, {"titulo", "idioma", "ordem_tabulacao", "marcar_texto"})
        if type(cab["ordem_tabulacao"]) is not bool or type(cab["marcar_texto"]) is not bool:
            raise ValueError("tipos inválidos")
        conferir_correcao_acessibilidade(cab["titulo"], cab["idioma"])
        novo, feito = pc.corrigir_acessibilidade(doc, titulo=cab["titulo"], idioma=cab["idioma"], ordem_tabulacao=cab["ordem_tabulacao"],
                                                 marcar_texto=cab["marcar_texto"])
        return _pacote({"feito": feito}, [novo])

    def com_pedido(conferir, executar):
        def acao(cab, docs):
            pedido = {k: v for k, v in cab.items() if k != "tamanhos"}
            conferir(pedido)
            novo, feito = executar(_um(docs), **pedido)
            return _pacote({"feito": feito}, [novo])
        return acao

    def javascript(cab, docs):
        if len(docs) > 2:
            raise ValueError("documentos demais")
        try:
            pedido = conferir_javascript({k: v for k, v in cab.items() if k != "tamanhos"})
        except FalhaExecucao:
            raise ValueError("pedido fora do contrato") from None
        novo, feito = pc.executar_javascript(docs[0], docs[1] if len(docs) == 2 else None, **pedido)
        return _pacote({"feito": feito}, [novo])

    def regravar(cab, docs):
        pedido = {k: v for k, v in cab.items() if k != "tamanhos"}
        conferir_regravar(pedido)
        return 200, "application/pdf", [pc.regravar(_um(docs), **pedido)]

    def ler_paragrafos(cab, docs):
        return _json(200, {"leitura": pc.ler_paragrafos(_um(docs, cab, {"paginas"}), paginas_paragrafos(cab["paginas"]))})

    def editar_paragrafos(cab, docs):
        novo, feito = pc.editar_paragrafos(_um(docs, cab, {"edicoes"}), conferir_edicoes_componente(cab["edicoes"]))
        return _pacote({"feito": feito}, [novo])

    def ler_ocr(cab, docs):
        doc, pedido = _um(docs), _pedido_ocr(cab, False)
        return _json(200, {"leitura": pc.ler_ocr(doc, pedido["idioma"], pedido["paginas"], pedido["rapida"])})

    def aplicar_ocr(cab, docs):
        doc, pedido = _um(docs), _pedido_ocr(cab, True)
        novo, releitura = pc.aplicar_revisao_ocr(doc, pedido["idioma"], pedido["paginas"], pedido["correcoes"])
        return _pacote({"leitura": releitura}, [novo])

    def bates(cab, docs):
        pedido = {k: cab[k] for k in ("prefixo", "sufixo", "digitos", "inicio")}
        if any(type(pedido[k]) is not str for k in ("prefixo", "sufixo")) or any(type(pedido[k]) is not int for k in ("digitos", "inicio")):
            raise ValueError("tipos inválidos")
        if cab.get("estilo") is not None:
            pedido["estilo"] = conferir_estilo_bates(cab["estilo"])
        r = pc.numerar_bates(docs, **pedido)
        return _pacote({"intervalos": [[d.primeiro, d.ultimo, d.paginas] for d in r]}, [d.dados for d in r])

    return {"/auditar": auditar, "/campos": campos, "/linhas": linhas, "/buscar": buscar, "/texto": texto, "/letras": letras, "/bates": bates,
        "/cabecalho": cabecalho, "/ocr/ler": ler_ocr, "/ocr/aplicar": aplicar_ocr,
            "/oculto": ocultas, "/oculto/remover": remover_ocultas, "/acessibilidade": acessibilidade, "/acessibilidade/corrigir": corrigir_acessibilidade,
            "/texto/substituir": com_pedido(conferir_substituicao, pc.substituir_texto), "/anotar": com_pedido(conferir_anotacao, pc.anotar),
            "/desenhar": com_pedido(conferir_desenhos, pc.desenhar), "/javascript": javascript, "/paragrafos/ler": ler_paragrafos,
            "/paragrafos/editar": editar_paragrafos, "/preto-branco": com_pedido(conferir_preto_branco, pc.preto_e_branco), "/regravar": regravar}


def servir(porta: int = 8090, host: str | None = None) -> None:
    token = _token()
    if len(token) < 24:
        sys.exit("AUTOSPDF_VERIFICADOR_TOKEN(_ARQUIVO) ausente ou curto demais")
    limite = int(os.environ.get("AUTOSPDF_MAX_UPLOAD_MB", "100")) * 1024 * 1024
    limite_arquivo = max(limite, int(os.environ.get("AUTOSPDF_MAX_ARQUIVO_MB") or 0) * 1024 * 1024)
    dir_temp = Path(os.environ.get("AUTOSPDF_DIR_TEMP", "/tmp/verificador"))
    dir_temp.mkdir(parents=True, exist_ok=True)
    pc = PdfCraft(os.environ.get("AUTOSPDF_PDFCRAFT_CLI", "pdfcraft-cli"), dir_temp,
                  int(os.environ.get("AUTOSPDF_TIMEOUT_PDFCRAFT_S", "60")), int(os.environ.get("AUTOSPDF_MEMORIA_PDFCRAFT_MB", "1024")),
                  tesseract=os.environ.get("AUTOSPDF_TESSERACT", ""), tessdata=os.environ.get("AUTOSPDF_TESSDATA", ""),
                  timeout_ocr_s=max(30, int(os.environ.get("AUTOSPDF_TIMEOUT_OCR_S", "600"))),
                  qpdf=os.environ.get("AUTOSPDF_QPDF", ""), traco=os.environ.get("AUTOSPDF_TRACO", ""))

    acoes = _acoes(pc)
    um_por_vez = _Vaga()  # o PdfCraft guarda o arquivo na memória, e as edições, mais de uma cópia
    uma_demorada, uma_leitura = _Vaga(), _Vaga()

    class Manipulador(BaseHTTPRequestHandler):
        server_version = "verificador"
        sys_version = ""
        timeout = TEMPO_CONEXAO_S

        def log_message(self, formato, *args):  # sem nomes, caminhos ou conteúdo nos logs
            sys.stderr.write("verificador %s %s\n" % (self.command, args[1] if len(args) > 1 else ""))

        def _json(self, status: int, corpo: dict) -> None:
            self._enviar(status, "application/json", [json.dumps(corpo).encode()])

        def _enviar(self, status: int, tipo: str, partes: list[bytes | Path], apagar=lambda: None) -> None:
            """`apagar` roda antes do último bloco: quando a plataforma recebe a resposta inteira, nada do documento ficou aqui."""
            self.send_response(status)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(sum(tamanho_de(p) for p in partes)))
            self.end_headers()
            ultimo = b""
            for bloco in _em_blocos(partes):
                self.wfile.write(ultimo)
                ultimo = bloco
            apagar()
            self.wfile.write(ultimo)

        def do_GET(self):
            if self.path == "/saude":
                self._json(200, {"estado": "ok", "ferramenta": pc.versao(), "recursos": [r for r in RECURSOS if pc.tem(r)]})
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
            if n <= 0 or n > (limite_arquivo if self.path in _ARQUIVO_INTEIRO else limite) + _ROTAS[self.path]:
                self.close_connection = True  # não lê o corpo: recusa e encerra a conexão
                return self._json(413, {"erro": "tamanho_invalido"})
            if self.path == "/auditar":
                return self._atender(n)
            vaga = uma_demorada if self.path in _DEMORADAS else uma_leitura if self.path in _LEITURAS else um_por_vez
            if not vaga.ocupar():  # o corpo só é lido por quem tem a vaga; o de quem é recusado é descartado
                self._descartar(n)
                return self._json(503, {"erro": "verificador_ocupado", "mensagem": "O serviço do PdfCraft está ocupado."})
            try:
                self._atender(n)
            finally:
                vaga.liberar()

        def _atender(self, n: int) -> None:
            pasta = Path(tempfile.mkdtemp(prefix="pedido-", dir=dir_temp))   # 0700
            falta = n

            def ler(quantos: int) -> bytes:
                nonlocal falta
                bloco = self.rfile.read(min(quantos, falta))
                falta = falta - len(bloco) if bloco else 0
                return bloco

            def apagar() -> None:
                shutil.rmtree(pasta, ignore_errors=True)

            try:
                try:
                    cab, documentos = self._receber(ler, n, pasta)
                    status, tipo, partes = acoes[self.path](cab, documentos)
                except (ValueError, KeyError, TypeError):
                    self._descartar(falta)
                    status, tipo, partes = _json(400, {"erro": "pedido_invalido"})
                except FalhaExecucao as f:
                    status, tipo, partes = _json(422, {"erro": f.codigo, "mensagem": f.mensagem})
                self._enviar(status, tipo, partes, apagar)
            finally:
                apagar()

        def _receber(self, ler, n: int, pasta: Path) -> tuple[dict, list[Path]]:
            """Os PDFs do pedido, já no disco. Nas rotas sem cabeçalho, o corpo é o próprio PDF."""
            abertos = []

            def abrir(i: int):
                abertos.append(open(pasta / f"recebido-{i}.pdf", "xb"))
                return abertos[-1]

            try:
                if _ROTAS[self.path]:
                    cab, _ = _ler_pacote(ler, n, _ROTAS[self.path], abrir)
                else:
                    cab = {}
                    _copiar(ler, n, abrir(0))
            finally:
                for f in abertos:
                    f.close()
            return cab, [Path(f.name) for f in abertos]

        def _descartar(self, n: int) -> None:
            """Consome o corpo sem guardá-lo: fechar com dados pendentes faria o cliente perder a resposta."""
            while n > 0 and (bloco := self.rfile.read(min(n, 64 * 1024))):
                n -= len(bloco)

    host = host or os.environ.get("AUTOSPDF_VERIFICADOR_HOST", "0.0.0.0")
    sys.stderr.write(f"verificador pronto em {host}:{porta}\n")
    sys.stderr.flush()
    ThreadingHTTPServer((host, porta), Manipulador).serve_forever()


class _Resultado:
    """A resposta do serviço, lida em blocos: os PDFs não passam duas vezes pela memória."""

    def __init__(self, r: httpx.Response) -> None:
        self._r, self._blocos, self._sobra = r, r.iter_bytes(BLOCO), b""

    def _ler(self, n: int) -> bytes:
        if not self._sobra:
            self._sobra = next(self._blocos, b"")
        saida, self._sobra = self._sobra[:n], self._sobra[n:]
        return saida

    def _tamanho(self) -> int:
        return int(self._r.headers["content-length"])

    def json(self):
        return json.loads(self._r.read())

    def pdf(self) -> bytes:
        saida = io.BytesIO()
        _copiar(self._ler, self._tamanho(), saida)
        return saida.getvalue()

    def pacote(self, max_cabecalho: int = MAX_CABECALHO) -> tuple[dict, list[bytes]]:
        cab, partes = _ler_pacote(self._ler, self._tamanho(), max_cabecalho, lambda i: io.BytesIO())
        return cab, [p.getvalue() for p in partes]


class ClienteVerificador:
    """Usado pela plataforma no modo AUTOSPDF_PDFCRAFT_MODO=servico."""

    def __init__(self, url: str, token: str, timeout_s: int = 90, timeout_ocr_s: int = 630) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s
        self.timeout_ocr_s = timeout_ocr_s
        self._recursos: tuple[float, frozenset[str] | None] = (float("-inf"), None)   # (quando perguntou, o que o serviço tem)

    def tem(self, recurso: str) -> bool:
        """Uma resposta vale por 10 minutos; a falta dela, que pode ser só o serviço ainda subindo, por meio."""
        quando, tem = self._recursos
        if time.monotonic() - quando > (30 if tem is None else 600):
            try:
                tem = frozenset(map(str, httpx.get(f"{self.url}/saude", timeout=5).raise_for_status().json().get("recursos", ())))
            except Exception:
                tem = None
            self._recursos = (time.monotonic(), tem)
        return recurso in (tem or ())

    def auditar(self, dados: bytes) -> ResultadoAuditoria:
        try:
            with observabilidade.filho("POST /auditar", "cliente", {"autospdf.componente": "verificador", "url.path": "/auditar",
                                                                    "http.request.method": "POST"}) as tr:
                r = httpx.post(f"{self.url}/auditar", content=_em_blocos([dados]), timeout=self.timeout_s,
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

    def numerar_bates(self, documentos: list[bytes], *, prefixo: str, sufixo: str, digitos: int, inicio: int,
                      estilo: dict | None = None) -> list[DocumentoNumerado]:
        def ler(r: _Resultado) -> list[DocumentoNumerado]:
            cab, partes = r.pacote()
            if len(partes) != len(documentos) or len(cab["intervalos"]) != len(partes):
                raise ValueError("resposta incompleta")
            return [DocumentoNumerado(d, int(a), int(b), int(n)) for d, (a, b, n) in zip(partes, cab["intervalos"])]

        pedido = {"prefixo": prefixo, "sufixo": sufixo, "digitos": digitos, "inicio": inicio}
        return self._pedir("/bates", ({**pedido, **({"estilo": conferir_estilo_bates(estilo)} if estilo is not None else {})}, documentos), ler)

    def cabecalho_rodape(self, dados: bytes, **pedido) -> bytes:
        return self._pedir("/cabecalho", (pedido, [dados]), lambda r: r.pdf())

    def ler_linhas(self, dados: bytes, paginas: list[int]) -> list[dict]:
        paginas = paginas_paragrafos(paginas)
        return self._pedir("/linhas", ({"paginas": paginas}, [dados]), lambda r: validar_linhas(r.json()["linhas"], paginas))

    def buscar(self, dados: bytes, termo: str) -> dict:
        return self._pedir("/buscar", ({"termo": conferir_termo(termo)}, [dados]), lambda r: validar_busca(r.json()["busca"]))

    def texto_da_pagina(self, dados: bytes, pagina: int, area: list[float] | None) -> dict:
        pagina, area = conferir_area(pagina, area)
        return self._pedir("/texto", ({"pagina": pagina, "area": area}, [dados]), lambda r: validar_texto_copiado(r.json()["copia"]))

    def letras_da_pagina(self, dados: bytes, pagina: int) -> dict:
        pagina, _ = conferir_area(pagina, None)
        return self._pedir("/letras", ({"pagina": pagina}, [dados]), lambda r: validar_letras(r.json()["letras"]))

    def detectar_campos(self, dados: bytes) -> list[dict]:
        def ler(r: _Resultado) -> list[dict]:
            return [{"pagina": int(c["pagina"]), "tipo": str(c["tipo"]), "nome": str(c["nome"]), "casas": c["casas"],
                     "retangulo": [float(v) for v in c["retangulo"]]} for c in r.json()["campos"]]

        return self._pedir("/campos", dados, ler)

    def ler_ocr(self, dados: bytes, idioma: str, paginas: list[int] | None, rapida: bool = False) -> dict:
        """A leitura volta conferida de novo aqui (validar_leitura): o serviço processa arquivos não confiáveis."""
        return self._pedir("/ocr/ler", ({"idioma": idioma, "paginas": paginas, **({"rapida": True} if rapida else {})}, [dados]),
                           lambda r: validar_leitura(r.json()["leitura"]), self.timeout_ocr_s)

    def aplicar_revisao_ocr(self, dados: bytes, idioma: str, paginas: list[int] | None, correcoes: list[dict]) -> tuple[bytes, dict]:
        def ler(r: _Resultado) -> tuple[bytes, dict]:
            cab, partes = r.pacote(MAX_CABECALHO_OCR)
            if len(partes) != 1:
                raise ValueError("resposta incompleta")
            return partes[0], validar_leitura(cab["leitura"])

        return self._pedir("/ocr/aplicar", ({"idioma": idioma, "paginas": paginas, "correcoes": correcoes}, [dados]), ler,
                           self.timeout_ocr_s)

    def informacao_oculta(self, dados: bytes) -> dict:
        return self._pedir("/oculto", dados, lambda r: validar_oculto(r.json()["oculto"], len(dados)))

    def remover_oculto(self, dados: bytes, categorias: list[str]) -> bytes:
        return self._pedir("/oculto/remover", ({"categorias": list(categorias)}, [dados]), lambda r: r.pdf())

    def verificar_acessibilidade(self, dados: bytes) -> dict:
        return self._pedir("/acessibilidade", dados, lambda r: validar_acessibilidade(r.json()["acessibilidade"]))

    def corrigir_acessibilidade(self, dados: bytes, *, titulo: str, idioma: str, ordem_tabulacao: bool, marcar_texto: bool) -> tuple[bytes, dict]:
        def ler(r: _Resultado) -> tuple[bytes, dict]:
            cab, partes = r.pacote()
            if len(partes) != 1:
                raise ValueError("resposta incompleta")
            return partes[0], validar_correcao(cab["feito"])

        pedido = {"titulo": titulo, "idioma": idioma, "ordem_tabulacao": ordem_tabulacao, "marcar_texto": marcar_texto}
        return self._pedir("/acessibilidade/corrigir", (pedido, [dados]), ler)

    def substituir_texto(self, dados: bytes, **pedido) -> tuple[bytes, dict]:
        conferir_substituicao(pedido)
        return self._pedir("/texto/substituir", (pedido, [dados]), self._pdf_e_feito)

    def anotar(self, dados: bytes, **pedido) -> tuple[bytes, dict]:
        conferir_anotacao(pedido)
        return self._pedir("/anotar", (pedido, [dados]), self._pdf_e_feito, self.timeout_s * 8)

    def desenhar(self, dados: bytes, **pedido) -> tuple[bytes, dict]:
        conferir_desenhos(pedido)
        return self._pedir("/desenhar", (pedido, [dados]), self._pdf_e_feito, self.timeout_s * 8)

    def executar_javascript(self, dados: bytes, sem_abertura: bytes | None, **pedido) -> tuple[bytes, dict]:
        conferir_javascript(pedido)

        def ler(r: _Resultado) -> tuple[bytes, dict]:
            novo, feito = self._pdf_e_feito(r)
            return novo, validar_feito_javascript(feito)

        return self._pedir("/javascript", (pedido, [dados, *([sem_abertura] if sem_abertura else [])]), ler, self.timeout_s * 6)

    def preto_e_branco(self, dados: bytes, limiar: int) -> tuple[bytes, dict]:
        def ler(r: _Resultado) -> tuple[bytes, dict]:
            novo, contas = self._pdf_e_feito(r)
            return novo, validar_contas(contas)

        return self._pedir("/preto-branco", ({"limiar": limiar}, [dados]), ler, self.timeout_s * 5)

    def regravar(self, dados: bytes, *, web: bool) -> bytes:
        return self._pedir("/regravar", ({"web": web}, [dados]), lambda r: r.pdf(), self.timeout_s * 5)

    def ler_paragrafos(self, dados: bytes, paginas: list[int]) -> dict:
        """A leitura volta conferida de novo aqui (validar_leitura_paragrafos): o serviço processa arquivos não confiáveis."""
        paginas = paginas_paragrafos(paginas)

        def ler(r: _Resultado) -> dict:
            leitura = validar_leitura_paragrafos(r.json()["leitura"])
            if [p["pagina"] for p in leitura["paginas"]] != paginas:
                raise ValueError("páginas diferentes das pedidas")
            return leitura

        return self._pedir("/paragrafos/ler", ({"paginas": paginas}, [dados]), ler)

    def editar_paragrafos(self, dados: bytes, edicoes: list[dict]) -> tuple[bytes, dict]:
        edicoes = conferir_edicoes_componente(edicoes)

        def ler(r: _Resultado) -> tuple[bytes, dict]:
            cab, partes = r.pacote(MAX_RESPOSTA_PARAGRAFOS)
            if len(partes) != 1 or set(cab) != {"feito", "tamanhos"}:
                raise ValueError("resposta incompleta")
            feito = validar_feito_paragrafos(cab["feito"])
            if [p["pagina"] for p in feito["paginas"]] != sorted({e["pagina"] for e in edicoes}):
                raise ValueError("páginas diferentes das pedidas")
            return partes[0], feito

        return self._pedir("/paragrafos/editar", ({"edicoes": edicoes}, [dados]), ler, self.timeout_s * 8)

    @staticmethod
    def _pdf_e_feito(r: _Resultado) -> tuple[bytes, dict]:
        cab, partes = r.pacote()
        if len(partes) != 1 or not isinstance(cab.get("feito"), dict):
            raise ValueError("resposta incompleta")
        return partes[0], cab["feito"]

    def _pedir(self, rota: str, corpo: bytes | tuple[dict, list[bytes]], ler, timeout_s: float | None = None):
        """`corpo`: o PDF, ou o cabeçalho e os PDFs, que vão como em empacotar."""
        partes = [corpo] if isinstance(corpo, bytes) else [_inicio(corpo[0], [len(p) for p in corpo[1]]), *corpo[1]]
        tamanho = sum(len(p) for p in partes)
        pdf_util.recolher(tamanho)
        try:
            with observabilidade.filho(f"POST {rota}", "cliente", {"autospdf.componente": "verificador", "url.path": rota,
                                                                   "http.request.method": "POST"}) as tr, \
                    httpx.stream("POST", self.url + rota, content=_em_blocos(partes), timeout=httpx.Timeout(prazo_para(timeout_s or self.timeout_s * 4, tamanho), connect=10),
                                 headers={"X-Verificador-Token": self.token, "Content-Type": "application/octet-stream", "Content-Length": str(tamanho),
                                          **observabilidade.cabecalhos()}) as r:
                tr.atributo("http.response.status_code", r.status_code)
                resultado = _Resultado(r)
                if r.status_code == 422:
                    erro = resultado.json()
                    raise FalhaExecucao(str(erro["erro"])[:60], str(erro["mensagem"])[:300])
                if r.status_code == 503:  # fila cheia: a fila da plataforma espera e repete, sem gastar tentativa
                    raise FalhaExecucao("verificador_ocupado", "O serviço do PdfCraft está ocupado. Tente de novo em instantes.")
                r.raise_for_status()
                return ler(resultado)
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
