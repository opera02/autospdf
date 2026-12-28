"""Office e imagens em PDF pelo núcleo (PDF-19).

A mesma conversão para o que chega num pedido, na plataforma, e para o que chega em partes, no trabalhador (ADR 83). O nome original
nunca vai ao núcleo."""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass

from . import imagens, layout, office, riscos
from .adaptadores.stirling import ErroNucleo, Stirling

MAX_IMAGENS = 50
MAX_PAGINAS_TIFF, MAX_PIXELS_TIFF = imagens.MAX_QUADROS_TIFF, 250_000_000   # somados, de todos os TIFF de um pedido
AJUSTES = ("fillPage", "fitDocumentToImage", "fitDocumentToPage", "maintainAspectRatio")
CORES = ("color", "greyscale", "blackwhite")
OPERACOES = {"office": "converter_office", "imagens": "converter_imagens"}   # tipo do envio em partes → operação da fila
# O limite de expansão do núcleo (ZipBombGuard), e o tamanho e a memória da biblioteca que converte (OfficeZip e Admission)
_GRANDE_DEMAIS = re.compile("maximum allowed|too large|needs more memory")


class ConversaoRecusada(Exception):
    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem = codigo, mensagem


@dataclass(frozen=True)
class Convertido:
    pdf: bytes
    formato: str
    avisos: tuple[str, ...] = ()
    aceito: dict | None = None   # o risco que a pessoa assumiu, para a trilha de auditoria
    ao_lado: tuple[tuple[str, bytes], ...] = ()   # PDFs que entram como documentos na mesma pasta (os anexos de um e-mail)


def documento_ilegivel() -> ConversaoRecusada:
    return ConversaoRecusada("conversao_falhou", "Não foi possível ler este documento: ele pode estar danificado ou usar um recurso que o "
                                                 "conversor não reconhece. Abra no editor, salve de novo e reenvie.")


def office_em_pdf(stirling: Stirling, config, nome: str, dados: bytes, *, aceite: str = "", canal: str, max_expandido: int = office.MAX_EXPANDIDO,
                  timeout_s: int = 300) -> Convertido:
    """Arquivo com macro só com o aceite de riscos da própria pessoa (ADR 67); a macro nunca é executada."""
    try:
        doc = office.validar(nome, dados, max_expandido=max_expandido)
    except office.OfficeInvalido as ex:
        raise ConversaoRecusada("formato_invalido", str(ex)) from None
    avisos, aceito = (), None
    if doc.macro:
        risco = riscos.exigir("office_macro", aceite, permitido=config.permitir_macro_office, canal=canal)
        aceito = {"aceite": risco.aceite, "origem_sha256": hashlib.sha256(dados).hexdigest()}
        avisos = ("A macro não foi executada e não está no PDF. Confira os valores que ela calcularia.",)
    try:
        r = stirling.chamar("/api/v1/convert/file/pdf", [], timeout_s=timeout_s,
                            anexos=[("fileInput", f"entrada.{doc.formato}", doc.dados, "application/octet-stream")])
    except ErroNucleo as ex:
        if ex.codigo not in ("pdf_invalido", "falha_nucleo"):   # XML interno quebrado vira erro 500 no núcleo
            raise
        if _GRANDE_DEMAIS.search(ex.tecnico or ""):
            raise ConversaoRecusada("documento_grande", "Este documento é grande demais para a conversão. Reduza as imagens e os vídeos dele, ou "
                                                        "divida o documento, e reenvie.") from None
        raise documento_ilegivel() from None
    return Convertido(r.conteudo, doc.formato, avisos, aceito)


def imagens_em_pdf(stirling: Stirling, arquivos: list[bytes], *, ajuste: str = "maintainAspectRatio", cores: str = "color", rotulo: str = "Imagem",
                   deitar: bool = True, tiff: bool = True, timeout_s: int = 300) -> Convertido:
    """Fotos e digitalizações, na ordem recebida, num PDF só. O tipo e as dimensões vêm do cabeçalho e são conferidos antes do núcleo,
    que abre a imagem inteira na memória. `deitar`: a página A4 vira de lado para a imagem larga. `tiff`: o celular só manda foto."""
    anexos, paginas_tiff, pixels_tiff, quadros, com_tiff = [], 0, 0, [], []
    for i, dados in enumerate(arquivos, 1):
        try:
            if tiff and dados.startswith(imagens.TIFF):
                img, pixels, dele = imagens.ler_tiff(dados, max_lado=12_000, max_pixels=60_000_000, max_total=MAX_PIXELS_TIFF)
                quadros += dele
                com_tiff.append(i)
                paginas_tiff, pixels_tiff = paginas_tiff + img.quadros, pixels_tiff + pixels
                if paginas_tiff > MAX_PAGINAS_TIFF or pixels_tiff > MAX_PIXELS_TIFF:
                    raise imagens.ImagemInvalida("os TIFF somam páginas ou pixels demais para um PDF só. Envie menos de cada vez.")
            else:
                img = imagens.ler(dados, max_bytes=max(1024, len(dados)), max_lado=12_000, max_pixels=60_000_000)
                quadros.append(None)
        except imagens.ImagemInvalida as ex:
            raise ConversaoRecusada("formato_invalido", f"{rotulo} {i}: {ex}") from None
        anexos.append(("fileInput", f"imagem-{i:02d}.{img.extensao}", img.dados, img.tipo))
    try:
        pdf = stirling.chamar("/api/v1/convert/img/pdf", [], [("fitOption", ajuste), ("colorType", cores), ("autoRotate", "true" if deitar else "false")],
                              timeout_s=timeout_s, anexos=anexos).conteudo
    except ErroNucleo as ex:
        if not com_tiff or ex.codigo != "falha_nucleo":
            raise
        qual = f"{rotulo} {com_tiff[0]}: não" if len(com_tiff) == 1 else "Não"   # o núcleo só responde que falhou
        raise ConversaoRecusada("formato_invalido", f"{qual} foi possível ler o TIFF. Ele pode estar danificado: abra a imagem, salve de novo com outra compressão e "
                                                    "reenvie.") from None
    if any(q is not None and not q.como_esta for q in quadros):
        pdf = layout.assentar_imagens(pdf, quadros, ajuste, deitar)
    return Convertido(pdf, "imagens")


def repartir(blocos, tamanhos: list[int]) -> tuple[list[bytes], str]:
    """Os arquivos que vieram um atrás do outro, separados pelos tamanhos, e o SHA-256 do conjunto."""
    saida, resumo, faltam = [io.BytesIO()], hashlib.sha256(), list(tamanhos)
    for bloco in blocos:
        resumo.update(bloco)
        vista = memoryview(bloco)
        while len(vista):
            if not faltam[0]:
                faltam.pop(0)
                saida.append(io.BytesIO())
            n = min(faltam[0], len(vista))
            saida[-1].write(vista[:n])
            faltam[0] -= n
            vista = vista[n:]
    return [s.getvalue() for s in saida], resumo.hexdigest()
