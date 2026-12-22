"""Conferência defensiva dos documentos de escritório enviados para conversão em PDF (PDF-19).

O formato vem do conteúdo, não só da extensão. Pacotes (Office Open XML e OpenDocument) têm os membros expandidos e
contados aqui, antes do núcleo: o tamanho declarado no ZIP é dado do remetente. Macros e formatos binários antigos são
recusados; o núcleo, por sua vez, retira as referências externas do pacote antes de converter.
"""
from __future__ import annotations

import struct
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath

MAX_PARTES = 5000
MAX_EXPANDIDO = 300 * 1024 * 1024
_BLOCO = 64 * 1024  # quanto do trecho comprimido vai de cada vez ao descompressor
_OOXML = {"docx": ("word/document.xml", "wordprocessingml.document.main+xml"), "xlsx": ("xl/workbook.xml", "spreadsheetml.sheet.main+xml"),
          "pptx": ("ppt/presentation.xml", "presentationml.presentation.main+xml")}
_ODF = {"odt": "application/vnd.oasis.opendocument.text", "ods": "application/vnd.oasis.opendocument.spreadsheet",
        "odp": "application/vnd.oasis.opendocument.presentation"}
_TEXTO = {"txt", "csv"}
_ANTIGOS = {"doc": "docx", "dot": "docx", "xls": "xlsx", "xlt": "xlsx", "ppt": "pptx", "pps": "pptx"}
_COM_MACRO = {"docm": "docx", "dotm": "docx", "xlsm": "xlsx", "xltm": "xlsx", "xlsb": "xlsx", "pptm": "pptx", "ppsm": "pptx", "potm": "pptx"}
FORMATOS = (*_OOXML, *_ODF, "rtf", *sorted(_TEXTO))
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class OfficeInvalido(ValueError):
    pass


@dataclass(frozen=True)
class Documento:
    formato: str
    dados: bytes


def validar(nome: str, dados: bytes, *, max_expandido: int = MAX_EXPANDIDO) -> Documento:
    ext = PurePosixPath((nome or "").replace("\\", "/")).suffix.lower().lstrip(".")
    if ext in _COM_MACRO:
        raise OfficeInvalido(f"Arquivos com macro (.{ext}) não são aceitos. Salve como .{_COM_MACRO[ext]} e envie de novo.")
    if ext in _ANTIGOS:
        raise OfficeInvalido(f"O formato antigo .{ext} não é aceito. Abra no editor, salve como .{_ANTIGOS[ext]} e envie de novo.")
    if ext not in FORMATOS:
        raise OfficeInvalido("Formatos aceitos: " + ", ".join(FORMATOS) + ".")
    if not dados:
        raise OfficeInvalido("O arquivo está vazio.")
    if ext in _TEXTO:
        return Documento(ext, _texto(dados))
    if ext == "rtf":
        if not dados.startswith(b"{\\rtf"):
            raise OfficeInvalido("O conteúdo do arquivo não é RTF.")
        return Documento(ext, dados)
    if dados.startswith(_OLE):
        raise OfficeInvalido(f"O arquivo está protegido por senha ou é um formato antigo com extensão .{ext}. "
                             f"Retire a senha ou salve de novo como .{ext}.")
    _pacote(ext, dados, max_expandido)
    return Documento(ext, dados)


def _texto(dados: bytes) -> bytes:
    """UTF-8, UTF-16 com BOM ou Windows-1252 → UTF-8. Caracteres de controle indicam binário renomeado."""
    if dados.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            texto = dados.decode("utf-16")
        except UnicodeDecodeError:
            raise OfficeInvalido("O arquivo de texto está danificado.") from None
    else:
        try:
            texto = dados.decode("utf-8-sig")
        except UnicodeDecodeError:
            texto = dados.decode("cp1252", "replace")
    if any(c < " " and c not in "\t\r\n\f" for c in texto):
        raise OfficeInvalido("O conteúdo do arquivo não é texto.")
    return texto.encode("utf-8")


@contextmanager
def abrir_pacote(ext: str, dados: bytes, max_expandido: int):
    """ZIP já conferido: quantidade e nomes das partes e tamanho real depois de expandir. Falha de leitura, inclusive durante
    o uso, vira OfficeInvalido."""
    try:
        with zipfile.ZipFile(BytesIO(dados)) as z:
            partes = z.infolist()
            if len(partes) > MAX_PARTES:
                raise OfficeInvalido("O documento tem partes demais.")
            nomes = {p.filename for p in partes}
            if len(nomes) != len(partes) or any(_fora(n) for n in nomes):
                raise OfficeInvalido("O pacote do documento é inválido.")
            if sum(p.compress_size for p in partes) > len(dados):  # partes que dividem os mesmos bytes
                raise OfficeInvalido("O pacote do documento é inválido.")
            total = 0
            for p in partes:
                total += _expandido(dados, p, max_expandido - total)
            yield z
    except (zipfile.BadZipFile, zlib.error, struct.error, NotImplementedError, RuntimeError, KeyError, EOFError):
        raise OfficeInvalido(f"O conteúdo do arquivo não é .{ext} válido.") from None


def _pacote(ext: str, dados: bytes, max_expandido: int) -> None:
    with abrir_pacote(ext, dados, max_expandido) as z:
        nomes = set(z.namelist())
        if any(n.lower().endswith("vbaproject.bin") or n.lower().startswith("basic/") for n in nomes):
            raise OfficeInvalido("O documento contém macro. Salve uma cópia sem macro e envie de novo.")
        _conferir_tipo(ext, z, nomes)


def _fora(nome: str) -> bool:
    return nome.startswith(("/", "\\")) or ":" in nome or ".." in nome.replace("\\", "/").split("/")


def _expandido(dados: bytes, p: zipfile.ZipInfo, restante: int) -> int:
    """Bytes que a parte realmente produz, sem guardar o conteúdo."""
    if p.flag_bits & 0x1:
        raise OfficeInvalido("O documento está protegido por senha.")
    nome, extra = struct.unpack("<HH", dados[p.header_offset + 26:p.header_offset + 30])
    inicio = p.header_offset + 30 + nome + extra
    bruto = memoryview(dados)[inicio:inicio + p.compress_size]
    if p.compress_type == zipfile.ZIP_STORED:
        n = len(bruto)
    elif p.compress_type == zipfile.ZIP_DEFLATED:
        d, n, i = zlib.decompressobj(-15), 0, 0
        while i < len(bruto) and not d.eof and n <= restante:
            pendente = bruto[i:i + _BLOCO]
            i += _BLOCO
            while pendente and not d.eof and n <= restante:
                n += len(d.decompress(pendente, 1 << 20))
                pendente = d.unconsumed_tail
        if n <= restante and not d.eof:
            raise zipfile.BadZipFile
    else:
        raise zipfile.BadZipFile
    if n > restante:
        raise OfficeInvalido("O documento se expande além do limite aceito.")
    if n != p.file_size:
        raise zipfile.BadZipFile
    return n


def _conferir_tipo(ext: str, z: zipfile.ZipFile, nomes: set[str]) -> None:
    if ext in _OOXML:
        principal, tipo = _OOXML[ext]
        if principal not in nomes or tipo.encode() not in z.read("[Content_Types].xml"):
            raise zipfile.BadZipFile
    elif z.read("mimetype").strip() != _ODF[ext].encode() or "content.xml" not in nomes:
        raise zipfile.BadZipFile
