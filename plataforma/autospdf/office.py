"""Conferência defensiva dos documentos de escritório enviados para conversão em PDF (PDF-19).

O formato vem do conteúdo, não só da extensão. Pacotes (Office Open XML e OpenDocument) têm os membros expandidos e
contados aqui, antes do núcleo: o tamanho declarado no ZIP é dado do remetente. O núcleo, por sua vez, retira as referências
externas do pacote antes de converter. Os formatos binários de 97-2003 têm o contêiner e a senha conferidos aqui.

`Documento.macro` diz se o arquivo traz macro: quem chama só converte com o aceite de riscos (riscos.py, ADR 67). Nada aqui
nem no núcleo executa macro: o conversor só lê o arquivo. Nos pacotes Office Open XML, o projeto VBA também sai antes de o
núcleo receber o arquivo; OpenDocument e os formatos de 97-2003 vão com a macro dentro.
"""
from __future__ import annotations

import re
import struct
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from urllib.parse import unquote

from lxml import etree

from . import ole2

MAX_PARTES = 5000
MAX_EXPANDIDO = 300 * 1024 * 1024
MAX_INDICES = 10 * 1024 * 1024  # [Content_Types].xml e .rels, que são lidos inteiros
_BLOCO = 64 * 1024  # quanto do trecho comprimido vai de cada vez ao descompressor
_OOXML = {"docx": ("word/document.xml", "wordprocessingml.document.main+xml"), "xlsx": ("xl/workbook.xml", "spreadsheetml.sheet.main+xml"),
          "pptx": ("ppt/presentation.xml", "presentationml.presentation.main+xml")}
_ODF = {"odt": "application/vnd.oasis.opendocument.text", "ods": "application/vnd.oasis.opendocument.spreadsheet",
        "odp": "application/vnd.oasis.opendocument.presentation"}
TEXTO = {"txt", "csv"}
# extensão → (formato real, fluxos principais possíveis, pacote novo que às vezes vem com a extensão antiga)
_ANTIGOS = {**dict.fromkeys(("doc", "dot"), ("doc", ("WordDocument",), "docx")), **dict.fromkeys(("xls", "xlt"), ("xls", ("Workbook", "Book"), "xlsx")),
            **dict.fromkeys(("ppt", "pps", "pot"), ("ppt", ("PowerPoint Document",), "pptx"))}
_MACRO = "application/vnd.ms-"
_COM_MACRO = {"docm": ("docx", "word.document.macroEnabled.main"), "dotm": ("docx", "word.template.macroEnabledTemplate.main"),
              "xlsm": ("xlsx", "excel.sheet.macroEnabled.main"), "xltm": ("xlsx", "excel.template.macroEnabled.main"),
              "pptm": ("pptx", "powerpoint.presentation.macroEnabled.main"), "ppsm": ("pptx", "powerpoint.slideshow.macroEnabled.main"),
              "potm": ("pptx", "powerpoint.template.macroEnabled.main")}
FORMATOS = (*_OOXML, *_ODF, "rtf", *sorted(TEXTO), *_ANTIGOS)
_PARTE_MACRO = re.compile(r"(^|/)vba[^/]*\.(bin|xml)$|^xl/(intl)?macrosheets/|^(basic|scripts)/", re.I)
_PARTE_VBA = re.compile(r"(^|/)vba[^/]*\.(bin|xml)$", re.I)
# O nome da parte é livre: quem diz o que ela é são o tipo da ligação (.rels) e o tipo de conteúdo ([Content_Types].xml).
_TIPO_VBA = re.compile(r"vba", re.I)
_TIPO_DE_MACRO = re.compile(r"vba|macrosheet|macroenabled", re.I)
_TIPOS = "[Content_Types].xml"


class OfficeInvalido(ValueError):
    pass


def max_expandido(tamanho: int) -> int:
    """Foto já vem comprimida e quase não cresce: num arquivo grande, o limite de expansão vale para o que passa do tamanho dele."""
    return MAX_EXPANDIDO + tamanho


def extensao(nome: str) -> str:
    """A extensão, se o formato é aceito."""
    ext = PurePosixPath((nome or "").replace("\\", "/")).suffix.lower().lstrip(".")
    if ext == "xlsb":
        raise OfficeInvalido("A planilha binária .xlsb não é aceita. Abra no editor, salve como .xlsx e envie de novo.")
    if ext not in FORMATOS and ext not in _COM_MACRO:
        raise OfficeInvalido("Formatos aceitos: " + ", ".join(FORMATOS) + ".")
    return ext


@dataclass(frozen=True)
class Documento:
    formato: str
    dados: bytes
    macro: bool = False


def validar(nome: str, dados: bytes, *, max_expandido: int = MAX_EXPANDIDO) -> Documento:
    ext = extensao(nome)
    if not dados:
        raise OfficeInvalido("O arquivo está vazio.")
    if ext in TEXTO:
        return Documento(ext, _texto(dados))
    if ext == "rtf":
        if not dados.startswith(b"{\\rtf"):
            raise OfficeInvalido("O conteúdo do arquivo não é RTF.")
        return Documento(ext, dados)
    if ext in _ANTIGOS:
        return _antigo(ext, dados, max_expandido)
    if dados.startswith(ole2.ASSINATURA):
        if _e_pacote_com_senha(dados):
            raise _com_senha()
        raise OfficeInvalido(f"O conteúdo do arquivo é de um formato antigo, com a extensão .{ext}. Salve de novo como .{ext}.")
    return _pacote(ext, dados, max_expandido)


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
    except (zipfile.BadZipFile, zlib.error, struct.error, NotImplementedError, RuntimeError, KeyError, EOFError, etree.XMLSyntaxError):
        raise OfficeInvalido(f"O conteúdo do arquivo não é .{ext} válido.") from None


def _pacote(ext: str, dados: bytes, max_expandido: int) -> Documento:
    formato, tipo_macro = _COM_MACRO.get(ext, (ext, ""))
    with abrir_pacote(ext, dados, max_expandido) as z:
        nomes = set(z.namelist())
        macro = bool(tipo_macro) or any(_PARTE_MACRO.search(_igual(n)) for n in nomes)
        _conferir_tipo(formato, z, nomes, f"{_MACRO}{tipo_macro}+xml" if tipo_macro else "")
        if formato in _OOXML:
            indices = [n for n in z.namelist() if n == _TIPOS or n.lower().endswith(".rels")]
            if sum(z.getinfo(n).file_size for n in indices) > MAX_INDICES:
                raise OfficeInvalido("O documento tem ligações demais.")
            indices = {n: _xml(z.read(n)) for n in indices}
            macro = macro or any(_TIPO_DE_MACRO.search(e.get("ContentType") or e.get("Type") or "") for raiz in indices.values() for e in raiz.iter(etree.Element))
            if macro:
                dados = _sem_vba(z, indices, formato)
    return Documento(formato, dados, macro)


def _xml(dados: bytes) -> etree._Element:
    raiz = etree.fromstring(dados, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    if raiz.getroottree().docinfo.doctype:      # o formato não admite DTD; numa entidade daria para esconder o tipo
        raise zipfile.BadZipFile
    return raiz


def _igual(nome: str) -> str:
    """O nome da parte numa grafia só: o formato não distingue maiúsculas e aceita %6a no lugar de j."""
    return unquote(nome).replace("\\", "/").lstrip("/").lower()


def _alvo(rels: str, alvo: str) -> str:
    """A parte a que uma ligação aponta: "word/_rels/document.xml.rels" + "x.bin" → "word/x.bin"."""
    pasta = PurePosixPath(rels).parent.parent
    partes: list[str] = []
    for p in ("" if alvo.startswith("/") else pasta.as_posix()).split("/") + unquote(alvo).replace("\\", "/").split("/"):
        if p == "..":
            partes = partes[:-1]
        elif p not in ("", "."):
            partes.append(p)
    return _igual("/".join(partes))


def _sem_vba(z: zipfile.ZipFile, indices: dict[str, etree._Element], formato: str) -> bytes:
    """O mesmo pacote sem o projeto VBA (e sem as ligações para ele), com o tipo de conteúdo do formato sem macro."""
    itens = []            # (elemento, tipo, parte a que se refere)
    for n, raiz in indices.items():
        for e in raiz.iterdescendants(etree.Element):
            parte = _alvo(n, e.get("Target")) if e.get("Target") and (e.get("TargetMode") or "").lower() != "external" else _igual(e.get("PartName") or "")
            itens.append((e, e.get("ContentType") or e.get("Type") or "", parte))
    extensoes = {"." + e.get("Extension").lower() for e, tipo, _ in itens if e.get("Extension") and _TIPO_VBA.search(tipo)}
    com_tipo = {parte for e, _, parte in itens if e.get("PartName")}
    fora = {parte for _, tipo, parte in itens if _TIPO_VBA.search(tipo)}
    fora |= {_igual(n) for n in z.namelist() if _PARTE_VBA.search(_igual(n)) or (PurePosixPath(_igual(n)).suffix in extensoes and _igual(n) not in com_tipo)}
    fora -= {"", _OOXML[formato][0].lower(), _TIPOS.lower()}
    for e, tipo, parte in itens:
        if e.get("Extension") and _TIPO_VBA.search(tipo):
            e.set("ContentType", "application/octet-stream")
        elif parte in fora or _TIPO_VBA.search(tipo):
            e.getparent().remove(e)
        elif re.search(r"macroenabled\w*\.main\+xml$", tipo, re.I) and e.get("PartName"):
            e.set("ContentType", f"application/vnd.openxmlformats-officedocument.{_OOXML[formato][1]}")
    saida = BytesIO()
    with zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as novo:
        for n in z.namelist():
            if n in indices:
                novo.writestr(n, etree.tostring(indices[n], xml_declaration=True, encoding="UTF-8", standalone=True))
            elif _igual(n) not in fora:
                novo.writestr(n, z.read(n))
    return saida.getvalue()


# ---------------------------------------------------------------- Word, Excel e PowerPoint 97-2003
def _com_senha() -> OfficeInvalido:
    return OfficeInvalido("O documento está protegido por senha. Retire a senha no editor e envie de novo.")


def _e_pacote_com_senha(dados: bytes) -> bool:
    try:
        return "EncryptedPackage" in ole2.Ole2(dados).raiz
    except (ole2.Ole2Invalido, struct.error):
        return False


def _antigo(ext: str, dados: bytes, max_expandido: int) -> Documento:
    formato, principais, novo = _ANTIGOS[ext]
    if formato == "doc" and dados.startswith(b"{\\rtf"):  # comum em sistemas que geram ".doc"
        return Documento("rtf", dados)
    if dados.startswith(b"PK\x03\x04"):
        try:
            return _pacote(novo, dados, max_expandido)
        except OfficeInvalido as ex:
            for com_macro, (base, _) in _COM_MACRO.items():
                if base == novo:
                    try:
                        return _pacote(com_macro, dados, max_expandido)
                    except OfficeInvalido:
                        pass
            raise ex
    try:
        arq = ole2.Ole2(dados)
        if "EncryptedPackage" in arq.raiz:
            raise _com_senha()
        principal = next((arq.ler(n) for n in principais if n in arq.raiz), None)
        if principal is None:
            raise ole2.Ole2Invalido
        macro = any(n.upper() in ("MACROS", "VBA", "_VBA_PROJECT", "_VBA_PROJECT_CUR") for n in arq.nomes())
        senha, macro_interna = {"doc": _word, "xls": _excel, "ppt": _powerpoint}[formato](principal, arq)
    except (ole2.Ole2Invalido, struct.error, IndexError):
        raise OfficeInvalido(f"O conteúdo do arquivo não é .{ext} válido.") from None
    if senha:
        raise _com_senha()
    return Documento(formato, dados, macro or macro_interna)


def _word(d: bytes, arq: ole2.Ole2) -> tuple[bool, bool]:
    if struct.unpack_from("<H", d, 0)[0] not in (0xA5EC, 0xA5DC):
        raise ole2.Ole2Invalido
    return bool(struct.unpack_from("<H", d, 10)[0] & 0x0100), False


def _excel(d: bytes, arq: ole2.Ole2) -> tuple[bool, bool]:
    """Registros da parte global: FILEPASS (senha) e BOUNDSHEET (tipo 1 = macro do Excel 4.0; tipo 6 = módulo VBA)."""
    senha = macro = False
    pos, tipo, tam = 0, *struct.unpack_from("<HH", d, 0)
    if tipo not in (0x0809, 0x0409, 0x0209, 0x0009):
        raise ole2.Ole2Invalido
    while tipo != 0x000A:
        if tipo == 0x002F:
            senha = True
        elif tipo == 0x0085 and tam >= 6:
            macro |= d[pos + 9] in (1, 6)
        pos += 4 + tam
        tipo, tam = struct.unpack_from("<HH", d, pos)
    return senha, macro


def _powerpoint(d: bytes, arq: ole2.Ole2) -> tuple[bool, bool]:
    """CurrentUserAtom diz se há cifra; o registro VBAInfoAtom (tipo 0x0400, 12 bytes) diz se há projeto de macro."""
    atual = arq.ler("Current User") if "Current User" in arq.raiz else b""
    senha = len(atual) >= 16 and struct.unpack_from("<I", atual, 12)[0] == 0xF3D1C4DF
    i, macro = -1, False
    while not macro and (i := d.find(b"\x02\x00\x00\x04\x0c\x00\x00\x00", i + 1)) >= 0:
        macro = d[i + 12:i + 16] == b"\x01\x00\x00\x00"
    return senha, macro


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


def _conferir_tipo(ext: str, z: zipfile.ZipFile, nomes: set[str], tipo_macro: str = "") -> None:
    if ext in _OOXML:
        principal, tipo = _OOXML[ext][0], tipo_macro or _OOXML[ext][1]
        if principal not in nomes or tipo.encode() not in z.read("[Content_Types].xml"):
            raise zipfile.BadZipFile
    elif z.read("mimetype").strip() != _ODF[ext].encode() or "content.xml" not in nomes:
        raise zipfile.BadZipFile
