"""Leitor defensivo da mensagem do Outlook (.msg): um contêiner OLE2 em que cada propriedade MAPI é um fluxo (MS-OXMSG).

Só devolve o que está escrito na mensagem; quem monta a página é `entradas`, igual à do .eml. Anexos são bytes do remetente:
não são abertos aqui.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import ole2

MAX_DESTINATARIOS = MAX_ANEXOS = 500
_PROPRIEDADES = "__properties_version1.0"


class MsgInvalida(ValueError):
    pass


@dataclass(frozen=True)
class Anexo:
    nome: str
    dados: bytes | None   # None: outra mensagem ou objeto guardado como pasta, que não é remontado num arquivo
    tipo: str = ""
    cid: str = ""


@dataclass(frozen=True)
class Mensagem:
    assunto: str
    texto: str | None
    html: bytes | None
    pagina_codigo: int   # a codificação do HTML, como o Windows a numera
    rtf: bool
    cabecalhos: str      # os do transporte (RFC 822), quando a mensagem veio de fora
    remetente: str
    para: tuple[str, ...]
    cc: tuple[str, ...]
    cco: tuple[str, ...]
    enviada: datetime | None   # em UTC
    identificador: str
    anexos: tuple[Anexo, ...]


class _Pasta:
    """Uma mensagem, um destinatário ou um anexo: os fluxos __substg1.0_XXXXTTTT e a tabela dos valores de tamanho fixo."""

    def __init__(self, arq: ole2.Ole2, filhos: dict, cabecalho: int) -> None:
        self.arq, self.filhos, self.fixos, self.pagina = arq, filhos, {}, 0
        tabela = self._fluxo(_PROPRIEDADES) or b""
        for a in range(cabecalho, len(tabela) - 15, 16):
            marca, _, valor = struct.unpack_from("<II8s", tabela, a)
            self.fixos[marca >> 16] = (marca & 0xFFFF, valor)

    def _fluxo(self, nome: str) -> bytes | None:
        e = self.filhos.get(nome)
        return self.arq.conteudo(e) if e is not None and e.tipo == 2 else None

    def binario(self, numero: int) -> bytes | None:
        return self._fluxo(f"__substg1.0_{numero:04X}0102")

    def texto(self, numero: int) -> str:
        if (d := self._fluxo(f"__substg1.0_{numero:04X}001F")) is not None:
            return d.decode("utf-16-le", "replace").rstrip("\0")
        if (d := self._fluxo(f"__substg1.0_{numero:04X}001E")) is not None:
            return decodificar(d, self.pagina).rstrip("\0")
        return ""

    def inteiro(self, numero: int) -> int:
        tipo, valor = self.fixos.get(numero, (0, b""))
        return struct.unpack_from("<I", valor)[0] if tipo == 0x0003 else 0

    def data(self, numero: int) -> datetime | None:
        tipo, valor = self.fixos.get(numero, (0, b""))
        if tipo != 0x0040:
            return None
        ticks = struct.unpack("<Q", valor)[0]   # centenas de nanossegundos desde 1601
        try:
            return datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ticks // 10) if ticks else None
        except OverflowError:
            return None


def nome_de_codigo(pagina: int) -> str:
    return {65001: "utf-8", 20127: "ascii", 28591: "iso8859-1", 28605: "iso8859-15", 1200: "utf-16-le", 932: "cp932"}.get(pagina, f"cp{pagina}")


def decodificar(dados: bytes, pagina: int) -> str:
    try:
        nome = nome_de_codigo(pagina)
        return dados.decode(nome if nome.startswith(("utf-8", "utf-16", "ascii", "iso8859", "cp125", "cp85", "cp93", "cp95")) else "cp1252", "replace")
    except (LookupError, UnicodeError):
        return dados.decode("cp1252", "replace")


def _endereco(nome: str, email: str) -> str:
    """"Nome <endereço>"; o endereço interno do Exchange (sem @) não diz nada a quem lê."""
    nome, email = " ".join(nome.split()), email.strip()
    if "@" not in email or email.casefold() == nome.casefold():
        return nome or email
    return f"{nome} <{email}>" if nome else email


def ler(dados: bytes) -> Mensagem:
    try:
        return _ler(dados)
    except (ole2.Ole2Invalido, struct.error):
        raise MsgInvalida("O arquivo não é uma mensagem do Outlook (.msg), ou está danificado.") from None


def _ler(dados: bytes) -> Mensagem:
    arq = ole2.Ole2(dados)
    if _PROPRIEDADES not in arq.raiz:
        raise ole2.Ole2Invalido
    m = _Pasta(arq, arq.raiz, 32)
    m.pagina = m.inteiro(0x3FFD) or m.inteiro(0x3FDE) or 1252
    destinatarios: dict[int, list[str]] = {1: [], 2: [], 3: []}
    anexos = []
    n_destinatarios = n_anexos = 0
    for nome, entrada in sorted(arq.raiz.items()):
        if entrada.tipo != 1:
            continue
        if nome.startswith("__recip_version1.0_"):
            n_destinatarios += 1
            if n_destinatarios > MAX_DESTINATARIOS:
                raise MsgInvalida("A mensagem tem destinatários demais.")
            r = _Pasta(arq, arq.filhos(entrada), 8)
            r.pagina = m.pagina
            quem = _endereco(r.texto(0x3001), r.texto(0x39FE) or r.texto(0x3003))
            if quem:
                destinatarios.get(r.inteiro(0x0C15) & 0x0F, destinatarios[1]).append(quem)   # os bits altos dizem só que a mensagem foi reenviada
        elif nome.startswith("__attach_version1.0_"):
            n_anexos += 1
            if n_anexos > MAX_ANEXOS:
                raise MsgInvalida("A mensagem tem anexos demais.")
            anexos.append(_anexo(arq, entrada, m.pagina))
    html = m.binario(0x1013)
    if html is None and (escrito := m.texto(0x1013)):
        html, pagina_html = escrito.encode("utf-8"), 65001
    else:
        pagina_html = m.inteiro(0x3FDE) or m.pagina
    remetente = _endereco(m.texto(0x0C1A) or m.texto(0x0042), m.texto(0x5D01) or m.texto(0x0C1F) or m.texto(0x5D02) or m.texto(0x0065))
    return Mensagem(assunto=m.texto(0x0037), texto=m.texto(0x1000) or None, html=html, pagina_codigo=pagina_html, rtf=m.binario(0x1009) is not None,
                    cabecalhos=m.texto(0x007D), remetente=remetente, para=tuple(destinatarios[1]), cc=tuple(destinatarios[2]),
                    cco=tuple(destinatarios[3]), enviada=m.data(0x0039) or m.data(0x0E06), identificador=m.texto(0x1035), anexos=tuple(anexos))


def _anexo(arq: ole2.Ole2, entrada: ole2.Entrada, pagina: int) -> Anexo:
    a = _Pasta(arq, arq.filhos(entrada), 8)
    a.pagina = pagina
    nome = a.texto(0x3707) or a.texto(0x3704) or a.texto(0x3001)
    dados = a.binario(0x3701)
    if dados is None:
        dentro = a.filhos.get("__substg1.0_3701000D")
        if dentro is not None and dentro.tipo == 1 and a.inteiro(0x3705) == 5:
            interna = _Pasta(arq, arq.filhos(dentro), 24)
            interna.pagina = pagina
            nome = "E-mail anexado: " + (interna.texto(0x0037) or nome or "sem assunto")
    return Anexo(nome or "sem nome", dados, a.texto(0x370E), a.texto(0x3712).strip().strip("<>"))
