"""Leitor mínimo e defensivo do contêiner OLE2 (Word, Excel e PowerPoint 97-2003 e mensagens .msg): nomes, pastas e conteúdo de fluxos.

Tudo aqui é dado do remetente: cada cadeia de setores tem tamanho máximo, e as tabelas ficam em bytes, sem virar listas de
números, para que a memória usada acompanhe o tamanho do arquivo.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

ASSINATURA = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_FIM = 0xFFFFFFFE
_LIVRE = 0xFFFFFFFF
_CORTE = 4096  # fluxos menores que isto ficam no mini-FAT; o valor é fixo no formato
MAX_ENTRADAS = 20_000


class Ole2Invalido(ValueError):
    pass


@dataclass(frozen=True)
class Entrada:
    nome: str
    tipo: int  # 1 pasta, 2 fluxo, 5 raiz
    esquerda: int
    direita: int
    filho: int
    inicio: int
    tamanho: int


class Ole2:
    def __init__(self, dados: bytes) -> None:
        self.dados = memoryview(dados)
        if not dados.startswith(ASSINATURA) or len(dados) < 1536:
            raise Ole2Invalido
        ordem, setor, mini = struct.unpack_from("<HHH", dados, 28)
        if ordem != 0xFFFE or setor not in (9, 12) or mini != 6:
            raise Ole2Invalido
        self.tam = 1 << setor
        self.max_setores = len(dados) // self.tam + 1
        n_fat, inicio_dir, _, corte, inicio_mini, _, inicio_difat, _ = struct.unpack_from("<IIIIIIII", dados, 44)
        difat = [x for x in struct.unpack_from("<109I", dados, 76) if x < _FIM - 2]
        if corte != _CORTE or n_fat > self.max_setores:
            raise Ole2Invalido
        vistos: set[int] = set()
        while inicio_difat < _FIM - 2 and len(difat) < n_fat:
            if inicio_difat in vistos:
                raise Ole2Invalido
            vistos.add(inicio_difat)
            *parte, inicio_difat = struct.unpack(f"<{self.tam // 4}I", self._setor(inicio_difat))
            difat += [x for x in parte if x < _FIM - 2]
        if len(difat) < n_fat:
            raise Ole2Invalido
        self.fat = b"".join(self._setor(s) for s in difat[:n_fat])
        diretorio = self._cadeia(inicio_dir)
        if len(diretorio) // 128 > MAX_ENTRADAS:
            raise Ole2Invalido
        self.entradas = [self._entrada(diretorio, i) for i in range(0, len(diretorio) - 127, 128)]
        if not self.entradas or self.entradas[0].tipo != 5:
            raise Ole2Invalido
        self._mini_fat = self._cadeia(inicio_mini) if inicio_mini < _FIM - 2 else b""
        self._mini: bytes | None = None
        self.lidos = 0   # soma do que já foi entregue: entradas que apontam para a mesma cadeia não podem multiplicar o trabalho
        self.visitadas = 0   # e pastas que apontam para a mesma árvore também não
        self.raiz = {e.nome: e for e in self._irmaos(self.entradas[0].filho)}

    def _setor(self, i: int) -> memoryview:
        a = (i + 1) * self.tam
        s = self.dados[a:a + self.tam]
        if not len(s):
            raise Ole2Invalido
        return s if len(s) == self.tam else memoryview(bytes(s).ljust(self.tam, b"\0"))  # o último setor pode vir cortado

    @staticmethod
    def _seguinte(tabela: bytes, i: int) -> int:
        if i * 4 + 4 > len(tabela):
            raise Ole2Invalido
        return struct.unpack_from("<I", tabela, i * 4)[0]

    def _cadeia(self, i: int) -> bytes:
        partes = []
        while i != _FIM:
            if len(partes) >= self.max_setores:
                raise Ole2Invalido
            partes.append(self._setor(i))
            i = self._seguinte(self.fat, i)
        return b"".join(partes)

    @staticmethod
    def _entrada(d: bytes, a: int) -> Entrada:
        n, tipo, _, esq, dir_, filho = struct.unpack_from("<HBBIII", d, a + 64)
        inicio, tamanho = struct.unpack_from("<IQ", d, a + 116)
        return Entrada(d[a:a + max(0, min(n, 64) - 2)].decode("utf-16-le", "replace"), tipo, esq, dir_, filho, inicio, tamanho & 0xFFFFFFFF)

    def _irmaos(self, i: int):
        pilha, vistos = [i], set()
        while pilha:
            i = pilha.pop()
            if i == _LIVRE:
                continue
            if i >= len(self.entradas) or i in vistos:
                raise Ole2Invalido
            vistos.add(i)
            self.visitadas += 1
            if self.visitadas > 2 * MAX_ENTRADAS:
                raise Ole2Invalido
            e = self.entradas[i]
            yield e
            pilha += [e.esquerda, e.direita]

    def nomes(self) -> set[str]:
        """Nomes de todas as entradas, em qualquer pasta."""
        return {e.nome for e in self.entradas if e.tipo in (1, 2)}

    def filhos(self, pasta: Entrada) -> dict[str, Entrada]:
        return {e.nome: e for e in self._irmaos(pasta.filho)}

    def ler(self, nome: str) -> bytes:
        return self.conteudo(self.raiz.get(nome))

    def conteudo(self, e: Entrada | None) -> bytes:
        if e is None or e.tipo != 2:
            raise Ole2Invalido
        if e.tamanho >= _CORTE:
            d = self._cadeia(e.inicio)
        else:
            if self._mini is None:
                self._mini = self._cadeia(self.entradas[0].inicio)
            base, partes, i = self._mini, [], e.inicio
            while i != _FIM:
                if len(partes) > _CORTE // 64:
                    raise Ole2Invalido
                partes.append(base[i * 64:i * 64 + 64])
                i = self._seguinte(self._mini_fat, i)
            d = b"".join(partes)
        self.lidos += len(d)
        if len(d) < e.tamanho or self.lidos > 2 * len(self.dados) + (1 << 20):
            raise Ole2Invalido
        return d[:e.tamanho]
