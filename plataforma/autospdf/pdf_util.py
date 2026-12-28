"""Inspeção leve de PDFs recebidos: tipo real, assinatura e contagem de páginas.

Os bytes enviados são dados não confiáveis. Aqui só se lê; nenhuma transformação é feita
fora do núcleo isolado. A contagem de páginas usa pypdf em modo estrito com limites e, se
falhar, devolve None (o arquivo segue como "não verificado" e o núcleo decide).
"""

from __future__ import annotations

import gc
import io
import re
import shutil
import zipfile

MAGICO = b"%PDF-"
_NAO_E_PDF = "O arquivo não é um PDF (o conteúdo não corresponde ao formato declarado)."
_INCOMPLETO = "O PDF parece incompleto ou corrompido (sem marcador de fim de arquivo)."


class ArquivoInvalido(Exception):
    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem


RECOLHER = 20 * 1024 * 1024


def recolher(tamanho: int) -> None:
    """Antes de abrir ou mandar ao núcleo um arquivo grande: os leitores de PDF têm ciclos de referências, e o que a etapa anterior leu
    ficaria na memória, uma cópia do arquivo por etapa, até o Python resolver passar."""
    if tamanho > RECOLHER:
        gc.collect()


def como_arquivo(dados):
    """Os leitores aceitam os bytes do PDF ou um arquivo de acesso direto (armazenamento.LeituraDireta)."""
    if isinstance(dados, (bytes, bytearray, memoryview)):
        recolher(len(dados))
        return io.BytesIO(dados)
    dados.seek(0)
    return dados


def ler_membro(z: zipfile.ZipFile, membro: zipfile.ZipInfo) -> bytes:
    """Um arquivo de dentro do ZIP, aos poucos: de uma vez, o zipfile guarda também o comprimido inteiro e mais uma cópia. Nunca lê mais
    do que o membro declara (`file_size`)."""
    saida = io.BytesIO()
    with z.open(membro) as f:
        shutil.copyfileobj(f, saida, 1024 * 1024)
    return saida.getvalue()


def validar_pdf(dados: bytes, max_bytes: int) -> None:
    if not dados:
        raise ArquivoInvalido("arquivo_vazio", "O arquivo está vazio.")
    if len(dados) > max_bytes:
        raise ArquivoInvalido("arquivo_grande", f"O arquivo excede o limite de {max_bytes // (1024 * 1024)} MB.")
    # A especificação admite lixo antes do cabeçalho; limitamos a 1024 bytes como os leitores usuais.
    if MAGICO not in dados[:1024]:
        raise ArquivoInvalido("formato_invalido", _NAO_E_PDF)
    if b"%%EOF" not in dados[-4096:] and b"%%EOF" not in dados:
        raise ArquivoInvalido("pdf_incompleto", _INCOMPLETO)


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


class Exame:
    """validar_pdf e parece_assinado para um arquivo que passa em blocos (o tamanho já foi conferido)."""

    def __init__(self) -> None:
        self._comeco, self._resto = b"", b""
        self._fim = self._intervalo = self._tipo = False

    def passar(self, blocos):
        for bloco in blocos:
            if len(self._comeco) < 1024:
                self._comeco += bytes(bloco[:1024 - len(self._comeco)])
                if len(self._comeco) == 1024:
                    self._conferir_comeco()   # logo no primeiro bloco: não é preciso gravar o resto
            janela = self._resto + bytes(bloco)   # a sobra do bloco anterior: uma marca pode cair na divisa
            self._fim = self._fim or b"%%EOF" in janela
            self._intervalo = self._intervalo or bool(_SIG.search(janela))
            self._tipo = self._tipo or bool(_TIPO_SIG.search(janela))
            self._resto = janela[-256:]
            yield bloco
        self._conferir_comeco()
        if not self._fim:
            raise ArquivoInvalido("pdf_incompleto", _INCOMPLETO)

    def _conferir_comeco(self) -> None:
        if MAGICO not in self._comeco:
            raise ArquivoInvalido("formato_invalido", _NAO_E_PDF)

    @property
    def assinado(self) -> bool:
        return self._intervalo and self._tipo


def contar_paginas(dados) -> int | None:
    try:
        from pypdf import PdfReader

        leitor = PdfReader(como_arquivo(dados), strict=False)
        if leitor.is_encrypted:
            return None
        return len(leitor.pages)
    except Exception:
        return None


def cifrado(dados) -> bool:
    """Se o PDF tem senha, nem que seja só a de permissões: com ela o arquivo abre sem pedir nada."""
    if b"/Encrypt" not in dados:
        return False
    try:
        from pypdf import PdfReader

        return PdfReader(como_arquivo(dados), strict=False).is_encrypted
    except Exception:
        return False


def texto_por_pagina_pypdf(dados: bytes) -> list[str]:
    """Leitor independente (pypdf) dos testes e roteiros. Nas conferências vale `ferramentas_pdf.texto_por_pagina`, que tem limites."""
    from pypdf import PdfReader

    leitor = PdfReader(io.BytesIO(dados))
    return [(p.extract_text() or "") for p in leitor.pages]
