"""Carimbos em português (PDF-32, ADR 68): cada um é uma página de PDF desenhada aqui, que o PdfCraft põe por cima da página
como anotação de carimbo. Os carimbos do próprio componente só existem em inglês."""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass

_VERDE, _VERMELHO, _AZUL, _CINZA = (0.05, 0.45, 0.2), (0.75, 0.1, 0.1), (0.08, 0.3, 0.6), (0.3, 0.3, 0.33)
_CORPO, _MARGEM = 22, 14
# Larguras da Helvetica-Bold (milésimos do corpo), de A a Z; a letra com acento tem a largura da letra sem ele.
_LARGURAS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ ", (722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778, 667, 778, 722, 667, 611,
                                                      722, 667, 944, 667, 667, 611, 278)))


@dataclass(frozen=True)
class Modelo:
    texto: str
    cor: tuple[float, float, float]

    @property
    def nome(self) -> str:
        return self.texto.capitalize()


MODELOS = {
    "aprovado": Modelo("APROVADO", _VERDE), "nao_aprovado": Modelo("NÃO APROVADO", _VERMELHO),
    "aceito": Modelo("ACEITO", _VERDE), "rejeitado": Modelo("REJEITADO", _VERMELHO),
    "conferido": Modelo("CONFERIDO", _VERDE), "revisado": Modelo("REVISADO", _AZUL), "recebido": Modelo("RECEBIDO", _AZUL),
    "concluido": Modelo("CONCLUÍDO", _VERDE), "final": Modelo("VERSÃO FINAL", _VERDE),
    "rascunho": Modelo("RASCUNHO", _CINZA), "minuta": Modelo("MINUTA", _CINZA), "copia": Modelo("CÓPIA", _CINZA),
    "urgente": Modelo("URGENTE", _VERMELHO), "confidencial": Modelo("CONFIDENCIAL", _VERMELHO),
    "nao_divulgar": Modelo("NÃO DIVULGAR", _VERMELHO), "para_divulgacao": Modelo("PARA DIVULGAÇÃO", _AZUL),
    "para_comentarios": Modelo("PARA COMENTÁRIOS", _AZUL), "para_informacao": Modelo("SÓ PARA INFORMAÇÃO", _AZUL),
    "preliminar": Modelo("RESULTADO PRELIMINAR", _CINZA), "sem_efeito": Modelo("SEM EFEITO", _VERMELHO),
    "assine_aqui": Modelo("ASSINE AQUI", _VERMELHO), "rubrique_aqui": Modelo("RUBRIQUE AQUI", _VERMELHO),
    "testemunha": Modelo("TESTEMUNHA", _AZUL),
}


def _largura(texto: str) -> float:
    return sum(_LARGURAS[unicodedata.normalize("NFD", c)[0]] for c in texto) * _CORPO / 1000


def _tamanho(modelo: str, com_linha: bool) -> tuple[float, float]:
    return round(max(_largura(MODELOS[modelo].texto), 150 if com_linha else 0) + 2 * _MARGEM, 1), 54 if com_linha else 40


def proporcao(modelo: str, com_linha: bool) -> float:
    """Largura dividida pela altura."""
    w, h = _tamanho(modelo, com_linha)
    return w / h


def aparencia(modelo: str) -> dict:
    """O que a prévia da tela precisa para mostrar o carimbo como ele vai sair."""
    cor = "#" + "".join(f"{round(c * 255):02x}" for c in MODELOS[modelo].cor)
    return {"cor": cor, "proporcao": round(proporcao(modelo, False), 4), "proporcao_assinado": round(proporcao(modelo, True), 4)}


def _lit(texto: str) -> bytes:
    b = texto.encode("cp1252", "replace")
    return b"(" + b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def desenhar(modelo: str, linha: str) -> bytes:
    """PDF de uma página só com o carimbo. `linha` (quem e quando) vai embaixo, em letra menor."""
    m = MODELOS[modelo]
    w, h = _tamanho(modelo, bool(linha))
    cor = "{:g} {:g} {:g}".format(*m.cor).encode()
    x = (w - _largura(m.texto)) / 2
    corpo = min(8.0, 8.0 * (w - 2 * _MARGEM) / max(1.0, len(linha) * 8 * 0.5))
    f = b"%b RG %b rg 2.4 w 2.2 2.2 %.1f %.1f re S BT /F1 %d Tf %.2f %.1f Td %b Tj ET" % (
        cor, cor, w - 4.4, h - 4.4, _CORPO, x, h - 28, _lit(m.texto))
    if linha:
        f += b" BT /F2 %.2f Tf %d 11 Td %b Tj ET" % (corpo, _MARGEM, _lit(linha))
    fonte = "<< /Type /Font /Subtype /Type1 /BaseFont /{} /Encoding /WinAnsiEncoding >>"
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.1f %d] /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> /Contents 4 0 R >>" % (w, h),
            b"<< /Length %d >>\nstream\n%b\nendstream" % (len(f), f), fonte.format("Helvetica-Bold").encode(), fonte.format("Helvetica").encode()]
    b, pos = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        pos.append(len(b))
        b += b"%d 0 obj\n%b\nendobj\n" % (i, o)
    return b + b"xref\n0 %d\n0000000000 65535 f \n%btrailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1, b"".join(b"%010d 00000 n \n" % p for p in pos), len(objs) + 1, len(b))
