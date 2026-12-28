"""Vários arquivos num ZIP que é montado enquanto sai: nada de pacote inteiro na memória ou no disco, e sem recomprimir, porque o
PDF já vem comprimido."""

from __future__ import annotations

import io
import re
import zipfile

from .cabecalhos import BRASILIA

# Nomes que o Windows guarda para aparelhos: "CON.pdf" não dá para extrair.
_APARELHOS = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d)($|\.)")


def nomes_sem_repetir(nomes: list[str]) -> list[str]:
    """Nomes já limpos (servicos.nome_seguro) que cabem juntos numa pasta: os iguais, sem contar maiúsculas, ganham " (2)"."""
    usados, saida = set(), []
    for nome in nomes:
        if _APARELHOS.match(nome):
            nome = "_" + nome
        base, _, extensao = nome.rpartition(".")
        unico, n = nome, 2
        while unico.casefold() in usados:
            sufixo = f" ({n})"
            unico, n = f"{base[:199 - len(sufixo) - len(extensao)]}{sufixo}.{extensao}", n + 1
        usados.add(unico.casefold())
        saida.append(unico)
    return saida


class _Saida(io.RawIOBase):
    """Recebe o que o zipfile escreve e devolve aos pedaços. Sem `tell`: assim ele não tenta voltar para corrigir cabeçalhos."""

    def __init__(self) -> None:
        self._partes: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, dados) -> int:
        self._partes.append(bytes(dados))
        return len(dados)

    def tirar(self) -> bytes:
        dados = b"".join(self._partes)
        self._partes.clear()
        return dados


def blocos_de_zip(itens):
    """`itens`: (nome no ZIP, data de criação ou None, abrir). `abrir()` devolve o conteúdo (armazenamento.Conteudo) e só é chamado
    quando chega a vez do arquivo: um aberto de cada vez."""
    saida = _Saida()
    with zipfile.ZipFile(saida, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for nome, quando, abrir in itens:
            with abrir() as conteudo:
                info = zipfile.ZipInfo(nome, quando.astimezone(BRASILIA).timetuple()[:6] if quando else (1980, 1, 1, 0, 0, 0))   # o ZIP não guarda o fuso
                info.external_attr = 0o644 << 16
                info.file_size = conteudo.tamanho   # acima de 4 GB o cabeçalho já precisa sair no formato ZIP64
                with z.open(info, "w") as destino:
                    for bloco in conteudo.blocos():
                        destino.write(bloco)
                        yield saida.tirar()
    yield saida.tirar()
