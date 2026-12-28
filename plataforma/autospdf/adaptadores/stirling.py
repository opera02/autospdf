"""Adaptador do núcleo Stirling-PDF (MIT), acessado pela sua API REST interna.

O núcleo roda sem login e sem porta publicada: só a plataforma o alcança, pela rede interna.
A plataforma sempre chama o núcleo de forma SÍNCRONA. A assincronia é da fila durável da
plataforma, porque o modo ?async=true do núcleo guarda estado em memória e, com vários
arquivos (merge-pdfs), perde o upload temporário depois da resposta (ver docs/analise.md,
achado A-07, reproduzido em teste).
"""

from __future__ import annotations

import io
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .. import observabilidade, pdf_util


class ErroNucleo(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int | None = None, tecnico: str | None = None) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem
        self.status = status
        self.tecnico = tecnico  # vai para o log técnico, nunca para o usuário


@dataclass
class Resposta:
    conteudo: bytes
    tipo: str
    duracao_ms: int
    disposicao: str | None = None  # Content-Disposition: o nome que o núcleo sugere (ex.: renomear pelo título)


_CORROMPIDO = re.compile(r"corrupt|merge failed|not a pdf|invalid pdf|end-of-file|xref|password|encrypted|header", re.I)
# Tetos do corpo lido do núcleo, para uma resposta desmedida não esgotar a memória do processo.
MAX_RESPOSTA = 400 * 1024 * 1024  # 4 × o envio padrão de 100 MB, a mesma folga que os trabalhos aceitam num resultado
MAX_MINIATURA = 32 * 1024 * 1024
MAX_RELATORIO = 4 * 1024 * 1024
MAX_ASSINATURAS = 200
MAX_CORPO_ERRO = 64 * 1024  # de um erro só interessa o começo, para o log técnico


class Stirling:
    def __init__(self, url_base: str, timeout_s: int = 300) -> None:
        self.url = url_base.rstrip("/")
        self._host = urlsplit(self.url).hostname or ""
        self.timeout_s = timeout_s
        self._cliente = httpx.Client(timeout=httpx.Timeout(timeout_s, connect=10.0))
        self._idiomas: tuple[float, frozenset[str] | None] = (0.0, None)   # (vale até quando, idiomas)

    def idiomas_ocr(self) -> frozenset[str] | None:
        """Idiomas de OCR instalados no núcleo; None quando ele não respondeu. O núcleo descarta calado o que não tem."""
        ate, idiomas = self._idiomas
        if time.monotonic() >= ate:
            try:
                r = self._cliente.get(f"{self.url}/api/v1/ui-data/ocr-pdf", timeout=3)
                r.raise_for_status()
                idiomas = frozenset(str(x) for x in r.json()["languages"])
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                idiomas = None
            self._idiomas = (time.monotonic() + (300 if idiomas else 15), idiomas)
        return idiomas

    def status(self) -> dict:
        r = self._cliente.get(f"{self.url}/api/v1/info/status", timeout=5)
        r.raise_for_status()
        return r.json()

    def openapi(self) -> dict:
        r = self._cliente.get(f"{self.url}/v1/api-docs", timeout=30)
        r.raise_for_status()
        return r.json()

    def chamar(self, endpoint: str, arquivos: list[tuple[str, bytes]], campos: dict[str, str] | list[tuple[str, str]] | None = None,
               nome_campo: str = "fileInput", timeout_s: int | None = None,
               anexos: list[tuple[str, str, bytes, str]] | None = None, max_resposta: int | None = None) -> Resposta:
        """anexos: arquivos que não são PDF, como (campo, nome, dados, tipo) — ex.: o PKCS#12 de cert-sign.
        max_resposta: teto próprio da operação; sem ele vale MAX_RESPOSTA ou o dobro do que foi enviado, o que for maior
        (a união de muitos arquivos devolve tanto quanto recebeu)."""
        # Em bytes, o httpx faria mais duas cópias do arquivo para montar o pedido; de um arquivo ele lê em blocos. E o pedido fica num
        # ciclo de referências depois da resposta: fechar os arquivos solta o conteúdo sem esperar a coleta de lixo.
        abertos = [io.BytesIO(dados) if isinstance(dados, bytes) else dados for _, dados in arquivos]
        partes = [(nome_campo, (nome, f, "application/pdf")) for (nome, _), f in zip(arquivos, abertos)]
        for campo, nome, dados, tipo in anexos or []:
            abertos.append(io.BytesIO(dados) if isinstance(dados, bytes) else dados)
            partes.append((campo, (nome, abertos[-1], tipo)))
        dados_form: dict[str, list[str]] = {}
        for k, v in (campos.items() if isinstance(campos, dict) else (campos or [])):
            dados_form.setdefault(k, []).append(v)
        enviados = [dados for _, dados in arquivos] + [dados for _, _, dados, _ in anexos or []]
        pdf_util.recolher(sum(len(dados) for dados in enviados if isinstance(dados, bytes)))
        teto = max_resposta or max(MAX_RESPOSTA, 2 * sum(len(dados) for dados in enviados))
        inicio = time.monotonic()
        with observabilidade.filho(f"POST {endpoint}", "cliente", {"autospdf.componente": "nucleo", "url.path": endpoint,
                                                                    "server.address": self._host, "http.request.method": "POST"}) as tr:
            try:
                with self._cliente.stream(
                    "POST", f"{self.url}{endpoint}", files=partes, data=dados_form, headers=observabilidade.cabecalhos(),
                    timeout=httpx.Timeout(timeout_s or self.timeout_s, connect=10.0),
                ) as r:
                    tr.atributo("http.response.status_code", r.status_code)
                    if r.status_code >= 400:
                        tr.erro(f"http_{r.status_code}")
                    corpo = self._ler_corpo(r, teto)
            except httpx.TimeoutException as e:
                raise ErroNucleo("tempo_excedido", "O processamento excedeu o tempo limite.", tecnico=type(e).__name__) from e
            except httpx.TransportError as e:
                if not isinstance(e, httpx.ConnectError):   # atendeu e caiu no meio: repetir o mesmo arquivo costuma dar no mesmo
                    raise ErroNucleo("nucleo_interrompido", "O núcleo de processamento parou no meio desta operação. Se o arquivo for grande ou "
                                     "tiver muitas páginas, tente com uma parte dele. Se acontecer de novo, avise a administração: a memória "
                                     "do núcleo pode ser pouca para ele.", tecnico=type(e).__name__) from e
                raise ErroNucleo("nucleo_indisponivel", "O núcleo de processamento está indisponível. Tente novamente em instantes.",
                                 tecnico=type(e).__name__) from e
            finally:
                for f, dados in zip(abertos, enviados):
                    if f is not dados:
                        f.close()
        duracao = int((time.monotonic() - inicio) * 1000)
        if r.status_code >= 400:
            tecnico = corpo[:1200].decode(r.encoding or "utf-8", "replace")[:300]
            if r.status_code == 403:  # o núcleo desliga funções cujo componente falta (ex.: Ghostscript)
                raise ErroNucleo("funcao_desativada", "Esta função está desativada no núcleo deste servidor (falta um componente "
                                 "dela, como o Ghostscript). Fale com a administração.", r.status_code, tecnico)
            if _CORROMPIDO.search(tecnico) or r.status_code in (400, 422):
                raise ErroNucleo("pdf_invalido",
                                 "Um dos arquivos não pôde ser lido como PDF válido (arquivo corrompido, incompleto ou protegido por senha).",
                                 r.status_code, tecnico)
            raise ErroNucleo("falha_nucleo", "O núcleo de processamento não concluiu a operação.", r.status_code, tecnico)
        return Resposta(corpo, r.headers.get("content-type", "application/octet-stream"), duracao, r.headers.get("content-disposition"))

    @staticmethod
    def _ler_corpo(r: httpx.Response, teto: int) -> bytes:
        """Lê em fluxo. Um resultado acima do teto é recusado; o corpo de um erro é apenas cortado."""
        erro = r.status_code >= 400
        limite = MAX_CORPO_ERRO if erro else teto
        corpo, total = io.BytesIO(), 0
        for bloco in r.iter_bytes():
            corpo.write(bloco)
            total += len(bloco)
            if total > limite:
                if erro:
                    break
                raise ErroNucleo("resultado_excessivo", "O resultado excede o tamanho máximo permitido.", r.status_code)
        return corpo.getvalue()

    # --------------------------------------------------------------- operações usadas
    def unir(self, arquivos: list[tuple[str, bytes]], marcadores: bool, remover_assinaturas: bool) -> Resposta:
        """POST /api/v1/general/merge-pdfs na ordem recebida.

        sortType=orderProvided mantém a ordem dos campos multipart (ordenação estável).
        removeCertSign é sempre enviado explicitamente: o padrão da API do núcleo é true
        (remove assinaturas), diferente do padrão da interface React do Stirling (false).
        """
        r = self.chamar(
            "/api/v1/general/merge-pdfs", arquivos,
            {
                "sortType": "orderProvided",
                "removeCertSign": "true" if remover_assinaturas else "false",
                "generateBookmarks": "true" if marcadores else "false",
                "generateTocPage": "false",
            },
        )
        if not r.conteudo.startswith(b"%PDF-"):
            raise ErroNucleo("resposta_invalida", "O núcleo devolveu um resultado que não é PDF.", tecnico=r.tipo)
        return r

    def miniatura(self, dados, dpi: int = 40) -> bytes:
        """`dados`: o PDF em bytes ou um arquivo de leitura (armazenamento.Conteudo.arquivo), que não vai inteiro à memória."""
        r = self.chamar(
            "/api/v1/convert/pdf/img", [("documento.pdf", dados)],
            {"imageFormat": "png", "singleOrMultiple": "single", "pageNumbers": "1", "dpi": str(dpi), "colorType": "color",
             "includeAnnotations": "true"},
            timeout_s=60, max_resposta=MAX_MINIATURA,
        )
        if not r.conteudo.startswith(b"\x89PNG"):
            raise ErroNucleo("resposta_invalida", "Não foi possível gerar a miniatura.", tecnico=r.tipo)
        return r.conteudo

    def imagens_paginas(self, dados, inicio: int, fim: int, dpi: int, max_bytes: int = 64 * 1024 * 1024,
                        cinza: bool = False) -> list[bytes]:
        """PNG de cada página de inicio a fim (inclusive), na ordem, via /api/v1/convert/pdf/img. `dados` como em miniatura."""
        r = self.chamar(
            "/api/v1/convert/pdf/img", [("documento.pdf", dados)],
            {"imageFormat": "png", "singleOrMultiple": "multiple", "pageNumbers": f"{inicio}-{fim}" if fim > inicio else str(inicio),
             "dpi": str(dpi), "colorType": "greyscale" if cinza else "color", "includeAnnotations": "true"},  # carimbos, notas e campos preenchidos
            timeout_s=120, max_resposta=max_bytes,
        )
        if r.conteudo.startswith(b"\x89PNG"):
            return [r.conteudo]
        if not r.conteudo.startswith(b"PK\x03\x04"):
            raise ErroNucleo("resposta_invalida", "Não foi possível gerar a imagem da página.", tecnico=r.tipo)
        import zipfile

        def numero(nome: str) -> int:
            m = re.search(r"(\d+)\.png$", nome)
            return int(m.group(1)) if m else 0

        imagens: list[bytes] = []
        total = 0
        with zipfile.ZipFile(io.BytesIO(r.conteudo)) as z:
            membros = sorted((m for m in z.infolist() if m.filename.lower().endswith(".png")), key=lambda m: numero(m.filename))
            if len(membros) > (fim - inicio + 1):
                raise ErroNucleo("resposta_invalida", "O núcleo devolveu imagens demais.")
            for m in membros:
                total += m.file_size
                if total > max_bytes:
                    raise ErroNucleo("resultado_excessivo", "As imagens das páginas excedem o limite de tamanho.")
                with z.open(m) as f:
                    png = f.read(max_bytes + 1)
                if not png.startswith(b"\x89PNG"):
                    raise ErroNucleo("resposta_invalida", "O núcleo devolveu uma imagem inválida.")
                imagens.append(png)
        return imagens

    def assinar(self, dados: bytes, p12: bytes, campos: list[tuple[str, str]], timeout_s: int | None = None,
                rubrica: tuple[str, bytes, str] | None = None) -> bytes:
        """cert-sign com o PKCS#12 do usuário (certType=PKCS12 vem nos campos). A senha vai só nesta chamada, pela rede
        interna isolada; o núcleo não guarda o certificado. `rubrica`: nome, bytes e tipo da imagem do carimbo."""
        if any(k == "certType" and v != "PKCS12" for k, v in campos):
            raise ErroNucleo("parametro_invalido", "Tipo de certificado não permitido.")
        r = self.chamar("/api/v1/security/cert-sign", [("entrada.pdf", dados)], campos, timeout_s=timeout_s,
                        anexos=[("p12File", "certificado.p12", p12, "application/x-pkcs12"), *([("signatureImage", *rubrica)] if rubrica else [])])
        if not r.conteudo.startswith(b"%PDF-"):
            raise ErroNucleo("resposta_invalida", "O núcleo não devolveu um PDF assinado.")
        return r.conteudo

    def validar_assinaturas(self, dados: bytes) -> list[dict]:
        """POST /api/v1/security/validate-signature. Devolve a lista bruta do núcleo (JSON)."""
        import json

        r = self.chamar("/api/v1/security/validate-signature", [("documento.pdf", dados)], {}, timeout_s=120,
                        max_resposta=MAX_RELATORIO)
        try:
            lista = json.loads(r.conteudo.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise ErroNucleo("resposta_invalida", "O núcleo devolveu um relatório de assinaturas inválido.", tecnico=r.tipo) from e
        if not isinstance(lista, list):
            raise ErroNucleo("resposta_invalida", "O núcleo devolveu um relatório de assinaturas inválido.", tecnico=r.tipo)
        assinaturas = [x for x in lista if isinstance(x, dict)]
        if len(assinaturas) > MAX_ASSINATURAS:  # nunca cortar: a que ficasse de fora poderia ser a inválida
            raise ErroNucleo("assinaturas_demais", f"O PDF tem mais de {MAX_ASSINATURAS} assinaturas, o limite desta conferência. "
                                                   "Nenhum resultado foi gerado.")
        return assinaturas
