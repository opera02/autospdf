"""De que lado uma folha digitalizada fica de pé (ADR 108).

O núcleo sabe o lado de uma página que tem texto. Da folha digitalizada ele pergunta ao Tesseract só a orientação das letras, e com o ruído do scanner essa
resposta não serve: medido, os acertos vão de 0,2 a 12 de confiança, e os erros, até 9,6. Aqui a imagem da folha é lida (OCR) em até quatro posições, e vale
aquela em que saem palavras certas na horizontal: de pé, a confiança média ficou entre 74 e 97; nas outras posições, até 40."""

from __future__ import annotations

import io
import math
import re
import time
from collections.abc import Callable
from typing import NamedTuple

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, DecodedStreamObject, DictionaryObject, NameObject, StreamObject

from . import ferramentas_pdf

GIROS = (0, 180, 90, 270)       # na ordem em que são tentados: quase toda folha já está de pé, e a que não está costuma estar de cabeça para baixo
PAGINAS_POR_VEZ = 8             # uns 25 s de leitura: outros pedidos esperam a vez no mesmo leitor
MAX_POR_VEZ = 20 * 1024 * 1024  # bytes: acima disto as páginas vão em grupos menores, para não repetir na memória um arquivo grande
CONFIANCA, CONFIANCA_POUCAS, BASTANTE = 60, 80, 40   # de 0 a 100; com menos letras do que BASTANTE, pede-se mais certeza
LETRAS = 8                      # sem contar algarismos, que também se leem de cabeça para baixo

METADE = 0.5                    # da página coberta por imagem: a partir daí é folha digitalizada
BORDA = 0.07                    # da largura e da altura: nessa faixa ficam os carimbos do tribunal, que não dizem o lado da folha
FIGURA, TRACOS = 0.05, 100      # menos que isso é um brasão, um logotipo ou o quadro de uma tabela
ALGUMAS, QUASE_NADA, CORPO, CARIMBO, CARTA, OCR_LONGO = 4, 30, 200, 300, 800, 1500   # letras: de “DOC. 01” ao OCR de uma folha cheia
DOMINA = 0.8                    # das letras no mesmo sentido; se são quase nada, todas
PRAZO_MEDIR_S = 900             # o documento inteiro
_LADO = 40                      # a página é medida numa malha de 40 por 40
_MAX_CONTEUDO, _MAX_COMANDOS = 4 * 1024 * 1024, 300_000   # de uma página
_MOSTRA, _PINTA = frozenset((b"Tj", b"TJ", b"'", b'"')), frozenset((b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"S", b"s", b"sh"))
_COMUNS = frozenset("de da do das dos que em no na nos nas os as ao aos um uma por para com não se ou foi ser the of and to in is for el la los las del en un una con".split())


class Medida(NamedTuple):
    """Letras: quantas em cada sentido da página, em graus, sem contar o giro dela."""
    cobre: float                # quanto da página é imagem, de 0 a 1
    tracos: int                 # quantos desenhos, contando as imagens
    todas: dict[int, int]
    miolo: dict[int, int]       # as que se veem, fora da borda
    ocultas: dict[int, int]     # as do OCR: invisíveis, ou por baixo da imagem da folha


class Folha(NamedTuple):
    caso: str                   # "texto": o lado é o do texto; "ler": o da imagem; "duvida"; "branca"; "perdida": não deu para medir
    lado: int | None = None     # o giro que põe o texto de pé; na folha a ler, se a imagem disser outro, há dúvida
    firme: bool = True          # é mais do que um carimbo: de pé, basta mesmo que a imagem não se leia


def maximo_da_folha(config) -> int:
    """O maior pedido, em bytes, que o leitor aceita."""
    return config.max_upload_bytes


# ---------------------------------------------------------------- o que há na página
def medir(dados: bytes, nucleo: dict[int, int], passo: Callable[[], None]) -> list[Folha]:
    """Como saber o lado de cada página. `nucleo`: o giro das que ele decidiu; ele conta todas as letras, e numa folha digitalizada só há as do carimbo.
    `passo` é chamado de tempos em tempos: um processo inteiro leva minutos."""
    leitor, textos, saida = ferramentas_pdf._leitor(dados), None, []
    fim = time.monotonic() + PRAZO_MEDIR_S
    aviso = time.monotonic() + 10
    for i, p in enumerate(leitor.pages):
        if time.monotonic() > aviso:
            passo()
            aviso = time.monotonic() + 10
        try:
            if time.monotonic() > fim:
                raise ValueError("documento grande demais para medir")
            m, rotacao = medir_pagina(p), ferramentas_pdf._rotacao(p)
            if m.cobre >= METADE and sum(m.ocultas.values()) >= CARIMBO:
                textos = textos or ferramentas_pdf.Textos(dados)
                if not _faz_sentido(textos[i]):
                    m = m._replace(ocultas={})
            saida.append(julgar(m, rotacao, nucleo.get(i + 1)))
        except Exception:   # um desenho enorme, ou que o pypdf não entende
            saida.append(Folha("perdida"))
    return saida


def julgar(m: Medida, rotacao: int, nucleo: int | None) -> Folha:
    """Um texto do tamanho de um carimbo não prova o lado de uma página que tem outra coisa: só a leitura prova."""
    a_vista, texto = sum(m.miolo.values()), _lado(m.miolo, rotacao)
    if nucleo is not None and a_vista >= CORPO:
        texto = nucleo
    if texto is not None and a_vista >= CARTA:   # mesmo em papel timbrado, com imagem na folha inteira
        return Folha("texto", texto)
    if m.cobre >= METADE:
        por_baixo = sum(m.ocultas.values())
        if por_baixo >= CARIMBO and (lado := _lado(m.ocultas, rotacao)) is not None:
            return Folha("texto" if por_baixo >= OCR_LONGO else "ler", lado)
        return Folha("ler", texto if a_vista >= QUASE_NADA else None, a_vista >= CARIMBO)
    if texto is not None:
        tem_figura = m.cobre >= FIGURA or m.tracos >= (TRACOS if a_vista >= QUASE_NADA else 1)
        return Folha("ler" if texto and tem_figura else "texto", texto)
    return Folha("duvida" if a_vista >= ALGUMAS else "ler" if m.tracos else "branca")


def _lado(letras: dict[int, int], rotacao: int) -> int | None:
    total, maior = sum(letras.values()), max(letras, key=letras.get, default=0)
    serve = total >= ALGUMAS and letras[maior] >= (DOMINA * total if total >= QUASE_NADA else total)
    return (maior - rotacao) % 360 if serve else None


def _faz_sentido(texto: str) -> bool:
    """O OCR de uma folha virada deixa letras trocadas. Num texto de verdade, uma palavra em cada quatro é “de”, “que”, “em”..."""
    palavras = re.findall(r"[^\W\d_]{2,}", texto.lower())
    return sum(p in _COMUNS for p in palavras) >= max(1, len(palavras) // 10)


def medir_pagina(pagina) -> Medida:
    x0, y0, larg, alt = ferramentas_pdf._caixa(pagina)
    conta, partes = _Conta(pagina.pdf, larg, alt), ferramentas_pdf._conteudos(pagina)
    try:
        if partes:
            conta.somar(ferramentas_pdf._bytes_de_conteudo(partes, _MAX_CONTEUDO))
            conta.percorrer(ContentStream(pagina.get_contents(), pagina.pdf), pagina.get("/Resources"), (1, 0, 0, 1, -x0, -y0), 0)
    finally:
        ferramentas_pdf._largar(partes)
    miolo = _somar(*conta.vistas.values())
    return Medida(len(conta.malha) / _LADO ** 2, conta.tracos, _somar(miolo, conta.borda, conta.ocultas), miolo, conta.ocultas)


def _somar(*partes: dict[int, int]) -> dict[int, int]:
    soma: dict[int, int] = {}
    for parte in partes:
        for lado, n in parte.items():
            soma[lado] = soma.get(lado, 0) + n
    return soma


class _Conta:
    """Percorre os comandos da página, e dos desenhos que ela chama, só para saber onde há imagem, onde há letras e para que lado elas vão."""

    def __init__(self, leitor, larg: float, alt: float) -> None:
        self._leitor, self._larg, self._alt, self._bytes, self._comandos = leitor, larg, alt, 0, 0
        self.malha: set[tuple[int, int]] = set()
        self.tracos = 0
        self.vistas: dict[tuple[int, int], dict[int, int]] = {}   # as letras do miolo, por casa da malha
        self.borda: dict[int, int] = {}
        self.ocultas: dict[int, int] = {}

    def somar(self, tamanho: int) -> None:
        self._bytes += tamanho
        if self._bytes > _MAX_CONTEUDO:
            raise ValueError("desenho grande demais para medir")

    def percorrer(self, conteudo: ContentStream, recursos, m: tuple, fundo: int) -> None:
        recursos = _dic(recursos)
        desenhos, fontes = _dic(recursos.get("/XObject")), _dic(recursos.get("/Font"))
        # O que `q` guarda: a matriz, os bytes de cada letra, o corpo, a entrelinha e o modo. As duas do texto: a da linha e a de onde ela está.
        pilha, por_letra, corpo, entre, modo, linha, onde = [], 1, 1.0, 0.0, 0, _IGUAL, _IGUAL
        for operandos, op in conteudo.operations:
            self._comandos += 1
            if self._comandos > _MAX_COMANDOS:
                raise ValueError("desenho grande demais para medir")
            if op == b"q":
                pilha.append((m, por_letra, corpo, entre, modo))
            elif op == b"Q":
                if pilha:
                    m, por_letra, corpo, entre, modo = pilha.pop()
            elif op == b"cm":
                m = _vezes(operandos, m)
            elif op == b"BT":
                linha = onde = _IGUAL
            elif op == b"Tm":
                linha = onde = tuple(map(float, operandos))
            elif op in (b"Td", b"TD"):
                if op == b"TD":
                    entre = -float(operandos[1])
                linha = onde = _vezes((1, 0, 0, 1, *operandos), linha)
            elif op == b"TL":
                entre = float(operandos[0])
            elif op == b"Tr":
                modo = int(operandos[0])
            elif op == b"Tf":
                corpo, por_letra = float(operandos[1]), 2 if _dic(fontes.get(operandos[0])).get("/Subtype") == "/Type0" else 1
            elif op == b"T*":
                linha = onde = _vezes((1, 0, 0, 1, 0, -entre), linha)
            elif op in _MOSTRA:
                if op in (b"'", b'"'):
                    linha = onde = _vezes((1, 0, 0, 1, 0, -entre), linha)
                pedacos = operandos[0] if op == b"TJ" else operandos[-1:]
                n = sum(len(getattr(x, "original_bytes", x)) for x in pedacos if isinstance(x, (str, bytes))) // por_letra
                fim = _vezes((1, 0, 0, 1, n * corpo / 2, 0), onde)   # uma letra tem, em média, meio corpo de largura
                self._letras(n, _vezes(onde, m), _vezes(fim, m), modo in (3, 7))
                onde = fim
            elif op in _PINTA:
                self.tracos += 1
            elif op == b"INLINE IMAGE":
                self._imagem(m)
            elif op == b"Do":
                x = _dic(desenhos.get(operandos[0]))
                if x.get("/Subtype") == "/Image":
                    self._imagem(m)
                elif x.get("/Subtype") == "/Form" and isinstance(x, StreamObject) and fundo < 6:
                    try:
                        self.somar(len(x.get_data()))
                        self.percorrer(ContentStream(x, self._leitor), x.get("/Resources") or recursos, _vezes(x.get("/Matrix") or _IGUAL, m), fundo + 1)
                    finally:
                        ferramentas_pdf._largar([x])

    def _letras(self, n: int, de: tuple, ate: tuple, ocultas: bool) -> None:
        dx, dy = ate[4] - de[4], ate[5] - de[5]
        if not n or not (dx or dy):
            return
        lado = round(math.degrees(math.atan2(dy, dx)) / 90) % 4 * 90
        x, y = (de[4] + dx / 2) / self._larg, (de[5] + dy / 2) / self._alt   # o meio do trecho
        dentro = BORDA < x < 1 - BORDA and BORDA < y < 1 - BORDA
        onde = self.ocultas if ocultas else self.vistas.setdefault((int(x * _LADO), int(y * _LADO)), {}) if dentro else self.borda
        onde[lado] = onde.get(lado, 0) + n

    def _imagem(self, m: tuple) -> None:
        self.tracos += 1
        if len(self.malha) == _LADO ** 2 and not self.vistas:   # nada mais a cobrir
            return
        xs, ys = (sorted((m[i + 4], m[i + 4] + m[i], m[i + 4] + m[i + 2], m[i + 4] + m[i] + m[i + 2])) for i in (0, 1))
        de, ate = (lambda v, t: max(0, math.ceil(v / t * _LADO - 0.5))), (lambda v, t: min(_LADO - 1, math.floor(v / t * _LADO - 0.5)))
        casas = {(i, j) for i in range(de(xs[0], self._larg), ate(xs[-1], self._larg) + 1) for j in range(de(ys[0], self._alt), ate(ys[-1], self._alt) + 1)}
        self.malha |= casas
        self.ocultas = _somar(self.ocultas, *(self.vistas.pop(c) for c in casas & self.vistas.keys()))   # o que já estava escrito ali ficou por baixo


_IGUAL = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _vezes(a, b: tuple) -> tuple:
    a = [float(x) for x in a]
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3], a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


def _dic(valor) -> DictionaryObject:
    valor = valor.get_object() if valor is not None else None
    return valor if isinstance(valor, DictionaryObject) else DictionaryObject()


# ---------------------------------------------------------------- a leitura
def so_imagens(pdf: bytes) -> bytes:
    """As mesmas páginas sem o texto delas: o leitor não devolve a palavra que já é texto da página, e o carimbo ou um OCR ruim taparia o que está na imagem.
    (O remove_text do pypdf faz o mesmo, mas tira um comando de cada vez, e uma página de 200 mil levava meio minuto.)"""
    w, total = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf), strict=False)), 0
    for o in w._objects:   # também os que a página só lista, e medir_pagina não viu
        if isinstance(o, StreamObject) and o.get("/Subtype") == "/Form":
            try:
                total += len(o.get_data())
            finally:
                ferramentas_pdf._largar([o])
            if total > _MAX_CONTEUDO:   # num grupo, as páginas são tentadas de novo em partes menores
                raise ValueError("desenho grande demais para o leitor")
    for i, o in enumerate(w._objects):
        if isinstance(o, StreamObject) and o.get("/Subtype") == "/Form":
            novo = _sem_texto(o, w)
            novo.update({k: v for k, v in o.items() if k not in ("/Length", "/Filter", "/DecodeParms")})
            novo.indirect_reference = o.indirect_reference
            w._objects[i] = novo
    for p in w.pages:
        p.pop(NameObject("/Annots"), None)
        if (conteudo := p.get_contents()) is not None:
            p[NameObject("/Contents")] = w._add_object(_sem_texto(conteudo, w))
    return _gravar(w)


def _sem_texto(fluxo: StreamObject, w: PdfWriter) -> DecodedStreamObject:
    comandos = ContentStream(fluxo, w)
    comandos.operations = [x for x in comandos.operations if x[1] not in _MOSTRA]
    novo = DecodedStreamObject()
    novo.set_data(comandos.get_data())
    return novo


def girado(pdf: bytes, quais: list[int], giro: int) -> bytes:
    """Só as páginas `quais` (a partir de 0), com mais `giro` graus."""
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf), strict=False))
    for i in range(len(w.pages) - 1, -1, -1):
        if i not in quais:
            w.remove_page(i)
        elif giro:
            w.pages[i].rotate(giro)
    return _gravar(w)


def _gravar(w: PdfWriter) -> bytes:
    w.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def tem_letras(palavras: list[dict]) -> bool:
    """Um traço ou um ponto é a borda ou a sujeira do scanner."""
    return any(sum(map(str.isalnum, w["texto"])) >= 3 for w in palavras)


def em_pe(palavras: list[dict]) -> bool:
    """`palavras` como em validar_leitura. O Tesseract também lê a folha deitada, e aí as caixas saem mais altas que largas: não conta como de pé."""
    deitadas = em_coluna = letras = 0
    soma = 0.0
    for w in palavras:
        n = sum(map(str.isalnum, w["texto"]))
        if n < 3 or w["confianca"] is None:
            continue
        _, _, largura, altura = w["caixa"]
        if altura > largura:
            em_coluna += n
        else:
            deitadas, soma, letras = deitadas + n, soma + n * w["confianca"], letras + sum(map(str.isalpha, w["texto"]))
    if not deitadas or deitadas < 2 * em_coluna or (letras < LETRAS and deitadas < BASTANTE):
        return False
    return soma / deitadas >= (CONFIANCA if deitadas >= BASTANTE else CONFIANCA_POUCAS)
