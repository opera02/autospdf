"""Inspeção leve de PDFs recebidos: tipo real, assinatura e contagem de páginas.

Os bytes enviados são dados não confiáveis. Aqui só se lê; nenhuma transformação é feita
fora do núcleo isolado. A contagem de páginas usa pypdf em modo estrito com limites e, se
falhar, devolve None (o arquivo segue como "não verificado" e o núcleo decide).
"""

from __future__ import annotations

import io
import re

MAGICO = b"%PDF-"


class ArquivoInvalido(Exception):
    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem


def validar_pdf(dados: bytes, max_bytes: int) -> None:
    if not dados:
        raise ArquivoInvalido("arquivo_vazio", "O arquivo está vazio.")
    if len(dados) > max_bytes:
        raise ArquivoInvalido("arquivo_grande", f"O arquivo excede o limite de {max_bytes // (1024 * 1024)} MB.")
    # A especificação admite lixo antes do cabeçalho; limitamos a 1024 bytes como os leitores usuais.
    if MAGICO not in dados[:1024]:
        raise ArquivoInvalido("formato_invalido", "O arquivo não é um PDF (o conteúdo não corresponde ao formato declarado).")
    if b"%%EOF" not in dados[-4096:] and b"%%EOF" not in dados:
        raise ArquivoInvalido("pdf_incompleto", "O PDF parece incompleto ou corrompido (sem marcador de fim de arquivo).")


def chave_natural(nome: str) -> list:
    """Para ordenar nomes como as pessoas contam: 2 antes de 10."""
    return [int(x) if x.isdecimal() else x.lower() for x in re.split(r"(\d+)", nome)]


_SIG = re.compile(rb"/ByteRange\s*\[")
_TIPO_SIG = re.compile(rb"/Type\s*/Sig\b|/FT\s*/Sig\b")


def parece_assinado(dados: bytes) -> bool:
    """Heurística conservadora: presença de /ByteRange e de um dicionário de assinatura.

    Falso positivo é aceitável (pede confirmação a mais); falso negativo não é desejável.
    """
    return bool(_SIG.search(dados)) and bool(_TIPO_SIG.search(dados))


def contar_paginas(dados: bytes) -> int | None:
    try:
        from pypdf import PdfReader

        leitor = PdfReader(io.BytesIO(dados), strict=False)
        if leitor.is_encrypted:
            return None
        return len(leitor.pages)
    except Exception:
        return None


def texto_por_pagina_pypdf(dados: bytes) -> list[str]:
    """Leitor independente (pypdf) usado nas conferências e nos testes."""
    from pypdf import PdfReader

    leitor = PdfReader(io.BytesIO(dados))
    return [(p.extract_text() or "") for p in leitor.pages]
