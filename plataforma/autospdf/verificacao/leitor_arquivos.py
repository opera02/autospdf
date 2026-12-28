"""Word, HTML, Markdown, JSON, XML e texto como um programa de IA os lê, dizendo o que quem abre o arquivo não vê (VER-01).

Duas regras valem em todos os formatos. Nada se perde calado: elemento desconhecido é percorrido até achar texto, marcação quebrada vira
texto e o que não dá para ler vira `NaoLido`. Passou de um limite, é erro, nunca resultado parcial.

O leitor não desenha a página. Só acusa o que o próprio arquivo deixa claro; o que depende do desenho (fundo que não se conhece, objeto na
frente do texto, regra de estilo que ele não entende) vira certeza "indeterminada" ou aviso em `nao_lido`.

O HTML é separado em marcas aqui, e não pelo libxml2: o leitor dele deixa de entregar, sem avisar, o que vem depois de </html>, o
comentário sem fim, o trecho depois do 256º nível e o resto de um comentário enorme. Seria o lugar ideal para esconder uma ordem.
"""
from __future__ import annotations

import colorsys
import json
import posixpath
import re
import time
import zipfile
from dataclasses import dataclass, field
from functools import lru_cache
from html import unescape
from math import ceil, cos, inf, isfinite, radians, sin
from pathlib import PurePosixPath

from lxml import etree

from .. import office
from .modelo import MOTIVOS, ErroVerificacao, Leitura, NaoLido, Trecho, esconde

FORMATOS = ("docx", "html", "htm", "md", "txt", "json", "csv", "xml")
MAX_BYTES = 60 * 1024 * 1024     # o que é expandido e lido; as imagens de um .docx não contam
MAX_TRECHOS = 200_000
MAX_PROFUNDIDADE = 200
MAX_MARCAS = 2_000_000           # "<" nas partes XML ou elementos de um HTML: a árvore ocupa muito mais que o arquivo
MAX_PARAGRAFO = 5000
MAX_REGRAS_CSS = 30_000         # uma página salva com um pacote de estilos inteiro passa de 5 mil regras
MAX_COMPARACOES_CSS = 10_000_000
PRAZO_S = 120.0

BRANCO, PRETO = (255, 255, 255), (0, 0, 0)
INCERTO = "incerto"              # fundo de imagem ou degradê, ou cor que não se calcula: não se sabe qual é
ESCURO = "escuro"                # degradê todo escuro: a letra branca se lê, e de outra cor não se diz nada
_FORA_DO_TEXTO = ("fora_do_texto",)
_ORDEM_SEPARADOR = {"": 0, " ": 1, "\n": 2, "\n\n": 3}
_SUBSTITUTOS = re.compile("[\ud800-\udfff]")


# ------------------------------------------------------------------ limites e saída
def _demais() -> ErroVerificacao:
    return ErroVerificacao("estrutura_demais", "O arquivo tem itens demais para a verificação. Divida em partes menores e envie cada uma.")


def _aninhado() -> ErroVerificacao:
    return ErroVerificacao("estrutura_demais", "O arquivo tem elementos aninhados demais. Salve como PDF e envie de novo.")


def _grande() -> ErroVerificacao:
    return ErroVerificacao("arquivo_grande", f"O arquivo é grande demais. O limite é de {MAX_BYTES // (1024 * 1024) or 1} MB de conteúdo.")


_ILEGIVEIS = ("caracteres_ilegiveis", "alguns caracteres do arquivo não puderam ser lidos")
_EMBUTIDO = ("parte_desconhecida", "um conteúdo embutido no documento não foi lido")


class _Saida:
    """Junta os pedaços em trechos. O separador pendente é contado à parte para o que se vê e para o que não se vê, porque cada um
    desses textos é emendado sozinho depois: um trecho escondido no começo do parágrafo não pode colar o visível no parágrafo anterior."""

    def __init__(self, leitura: Leitura) -> None:
        self.leitura = leitura
        self.emitidos = 0
        self._fim = time.monotonic() + PRAZO_S
        self._voltas = 0
        self._pendente = ["", ""]
        self._houve = [False, False]     # já saiu trecho desta classe desde a última quebra
        self._algum = [False, False]     # já saiu trecho desta classe
        self._partes: list[str] = []
        self._tamanho = 0
        self._chave: tuple = ()
        self._antes = ""
        self._espaco = ""
        self._colapsado = False
        self._fila: list[tuple] = []

    def relogio(self) -> None:
        self._voltas += 1
        if not self._voltas % 256 and time.monotonic() > self._fim:
            raise ErroVerificacao("tempo_excedido", "A leitura demorou demais. Divida o arquivo em partes menores e envie cada uma.")

    def quebra(self, separador: str = "\n") -> None:
        if self._fila:
            fila, self._fila = self._fila, []
            for texto, camada, motivos, local in fila:
                self._pendente = [max(p, "\n", key=_ORDEM_SEPARADOR.get) for p in self._pendente]
                self.paragrafos(texto, camada, motivos, local)
                separador = max(separador, "\n", key=_ORDEM_SEPARADOR.get)
        if not separador:
            return
        if self._colapsado and self._partes and separador != " ":
            self._partes[-1] = self._partes[-1].rstrip(" ")
        if self._pendente != [separador, separador]:
            self._pendente = [max(p, separador, key=_ORDEM_SEPARADOR.get) for p in self._pendente]
        self._houve = [False, False]
        self._espaco = ""

    @property
    def em_quebra(self) -> bool:
        return bool(self._pendente[0])

    def a_parte(self, texto: str, camada: str, motivos: tuple = _FORA_DO_TEXTO, local: str = "") -> None:
        """Texto que não faz parte da frase em volta (comentário, endereço, código): sai depois do parágrafo, sem parti-lo ao meio."""
        if texto and not texto.isspace():
            self.relogio()
            if len(self._fila) >= MAX_TRECHOS:
                raise _demais()
            self._fila.append((texto, camada, motivos, local))

    def paragrafos(self, texto: str, camada: str = "corpo", motivos: tuple = (), local: str = "") -> None:
        """Texto com as quebras originais: um trecho por parágrafo, de até MAX_PARAGRAFO letras."""
        for i, parte in enumerate(re.split(r"\n(?:[ \t]*\n)+", texto)):
            if i:
                self.quebra("\n\n")
            if parte.startswith("\n"):
                self.quebra()
                parte = parte[1:]
            fim = parte.endswith("\n")
            parte = parte[:-1] if fim else parte
            inicio = 0
            while len(parte) - inicio > MAX_PARAGRAFO:
                for separador in ("\n", " ", ""):
                    corte = parte.rfind(separador, inicio + 1, inicio + MAX_PARAGRAFO + 1) if separador else inicio + MAX_PARAGRAFO
                    if corte > inicio:
                        break
                self.texto(parte[inicio:corte], camada, motivos, local)
                self.quebra(separador)
                inicio = corte + len(separador)
            self.texto(parte[inicio:], camada, motivos, local)
            if fim:
                self.quebra()

    def texto(self, texto: str, camada: str = "corpo", motivos: tuple = (), local: str = "", certeza: str = "certa", colapsado: bool = False) -> None:
        self.relogio()
        if colapsado and (self._pendente[0] or (self._partes and self._partes[-1].endswith(" "))):
            texto = texto.lstrip(" ")
        if not texto:
            return
        if texto.isspace():                      # espaço nunca é "escondido": segue o texto visível
            if self._partes and not self._classe(self._chave):
                self._partes.append(texto)
                self._tamanho += len(texto)
            else:
                self._espaco += texto
            return
        if _SUBSTITUTOS.search(texto):
            texto = _SUBSTITUTOS.sub("\ufffd", texto)
        chave = (tuple(motivos), camada, local[:200], certeza)
        classe = self._classe(chave)
        if not classe and self._espaco:
            texto, self._espaco = self._espaco + texto, ""
        separador = self._pendente[classe]
        if separador and not self._algum[classe] and self._houve[1 - classe]:
            separador = ""                       # primeiro desta classe, no meio de uma frase da outra: nada a separar
        self.emitidos += 1
        if self._partes and chave == self._chave and not separador and self._tamanho + len(texto) <= MAX_PARAGRAFO:
            self._partes.append(texto)
            self._tamanho += len(texto)
            return
        if classe and not separador and self._houve[classe] and self._partes and self._classe(self._chave) != classe:
            separador = " "
        self.fechar()
        self._antes, self._chave, self._partes, self._tamanho, self._colapsado = separador, chave, [texto], len(texto), colapsado
        self._pendente[classe], self._houve[classe], self._algum[classe] = "", True, True

    @staticmethod
    def _classe(chave: tuple) -> int:
        return int(esconde(chave[0], chave[3]))

    def fechar(self) -> None:
        if not self._partes:
            return
        texto = "".join(self._partes)
        self._partes = []
        if not texto:
            return
        if len(self.leitura.trechos) >= MAX_TRECHOS:
            raise _demais()
        motivos, camada, local, certeza = self._chave
        self.leitura.trechos.append(Trecho(texto, self._antes, camada=camada, local=local, motivos=motivos, certeza=certeza))

    def acabar(self) -> Leitura:
        self.quebra()
        self.fechar()
        return self.leitura

    def nao_lido(self, codigo: str, texto: str, quantos: int = 1) -> None:
        for item in self.leitura.nao_lido:
            if item.codigo == codigo:
                item.quantos += quantos
                return
        self.leitura.nao_lido.append(NaoLido(codigo, texto, quantos=quantos))


def _copia(objeto, **mudam):
    """Como dataclasses.replace(), que com tantos campos toma um terço do tempo de leitura."""
    novo = object.__new__(type(objeto))
    novo.__dict__ |= objeto.__dict__ | mudam
    return novo


def _ordenados(motivos: set) -> tuple[str, ...]:
    return tuple(m for m in MOTIVOS if m in motivos)


def _frase(valor: str, palavras: int = 4) -> bool:
    partes = valor.split()
    return len(partes) >= palavras and sum(p.strip(".,;:!?()[]\"'").isalpha() for p in partes) >= palavras


def _num(valor: str | None) -> float | None:
    if valor is None:
        return None
    try:
        numero = float(valor.strip().rstrip("%"))
    except ValueError:
        return None
    return numero if isfinite(numero) else None              # "nan" e "inf" também são números para o float()


# ------------------------------------------------------------------ cores
def _hexa(valor: str | None) -> tuple | None:
    v = (valor or "").strip().lstrip("#")
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4)) if re.fullmatch(r"[0-9a-fA-F]{6}", v) else None


def _luminancia(cor: tuple) -> float:
    r, g, b = ((c / 255 / 12.92) if c <= 10 else (((c / 255 + 0.055) / 1.055) ** 2.4) for c in cor)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


@lru_cache(4096)
def _contraste(a: tuple, b: tuple) -> float:
    claro, escuro = sorted((_luminancia(a), _luminancia(b)), reverse=True)
    return (claro + 0.05) / (escuro + 0.05)


def _clarear(cor: tuple, fator: float, soma: float = 0.0) -> tuple:
    h, luz, s = colorsys.rgb_to_hls(*(c / 255 for c in cor))
    return tuple(round(c * 255) for c in colorsys.hls_to_rgb(h, max(0.0, min(1.0, luz * fator + soma)), s))


def _motivo_da_cor(cor: tuple | None, fundo, motivos: set) -> str:
    """Acrescenta cor_fundo ou baixo_contraste; devolve a certeza."""
    if cor is None or fundo == ESCURO:
        return "certa"
    if fundo == INCERTO:
        if _contraste(cor, BRANCO) < 1.25:
            motivos.add("cor_fundo")
            return "indeterminada"
        return "certa"
    c = _contraste(cor, fundo)
    if c < 1.25:
        motivos.add("cor_fundo")
    elif c < 1.6:
        motivos.add("baixo_contraste")
    return "certa"


# ------------------------------------------------------------------ Word
_REALCES = {"yellow": "ffff00", "green": "00ff00", "cyan": "00ffff", "magenta": "ff00ff", "blue": "0000ff", "red": "ff0000", "darkBlue": "000080",
            "darkCyan": "008080", "darkGreen": "008000", "darkMagenta": "800080", "darkRed": "800000", "darkYellow": "808000",
            "darkGray": "808080", "lightGray": "c0c0c0", "black": "000000", "white": "ffffff"}
_NOMES_DO_TEMA = {"dark1": "dk1", "text1": "dk1", "tx1": "dk1", "light1": "lt1", "background1": "lt1", "bg1": "lt1", "dark2": "dk2",
                  "text2": "dk2", "tx2": "dk2", "light2": "lt2", "background2": "lt2", "bg2": "lt2", "hyperlink": "hlink",
                  "followedHyperlink": "folHlink"}
_TEMA_PADRAO = {"dk1": "000000", "lt1": "ffffff", "dk2": "44546a", "lt2": "e7e6e6", "accent1": "4472c4", "accent2": "ed7d31",   # o do Office
                "accent3": "a5a5a5", "accent4": "ffc000", "accent5": "5b9bd5", "accent6": "70ad47", "hlink": "0563c1", "folHlink": "954f72"}
_ATRIBUTOS_DE_TEXTO = {"descr", "tooltip", "alt", "title"}
_ATRIBUTOS_POR_ELEMENTO = {("tblCaption", "val"): "descricao", ("tblDescription", "val"): "descricao", ("alias", "val"): "descricao",
                           ("helpText", "val"): "campo", ("statusText", "val"): "campo", ("listEntry", "val"): "campo",
                           ("listItem", "displayText"): "campo", ("default", "val"): "campo"}
# Elementos cujo texto já tem destino (ou é número de posição e fórmula): o dos outros é texto solto, que também se lê.
_COM_TEXTO = {"t", "delText", "instrText", "delInstrText", "v", "posOffset", "align", "pctWidth", "pctHeight", "pctPosHOffset", "pctPosVOffset", "f",
              "formatCode"}
_INFRAESTRUTURA = re.compile(r"(?:^|/)(?:styles(?:witheffects)?|theme\d*|fonttable|websettings|settings|numbering|comments(?:extended|ids|extensible)"
                             r"|people|itemprops\d*)\.xml$|^word/charts/(?:style|colors)\d*\.xml$|^word/diagrams/(?:layout|quickstyle|colors)\d*\.xml$")
_SEM_TEXTO = re.compile(r"\.(?:png|jpe?g|gif|tiff?|bmp|emf|wmf|wdp|webp|odttf|ttf|otf)$|(?:^|/)printersettings\d*\.bin$")
_NS_DO_WORD = ("http://schemas.microsoft.com/office/", "http://schemas.openxmlformats.org/", "urn:schemas-microsoft-com:")
_SOLTOS = ("{*}anchor", "{*}shape", "{*}rect", "{*}roundrect", "{*}oval")
_RETANGULOS = (None, "rect", "roundRect", "flowChartProcess")
_EMU_PT = 12700
_SINAIS = {"tab": "\t", "ptab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-", "softHyphen": "\u00ad"}
_SIMBOLOS = re.compile(r"(?:symbol(?: ?mt)?|wingdings(?: ?[23])?|webdings|marlett|(?:itc )?zapf ?dingbats|mt extra)", re.I)     # desenhos no lugar das letras
_PERTO = 2_160_000               # 6 cm em EMU: um objeto mais longe que isso do parágrafo em que está preso não fica atrás do texto


def _nome(elemento) -> str:
    return elemento.tag.rpartition("}")[2] if isinstance(elemento.tag, str) else ""


def _attr(elemento, nome: str) -> str | None:
    if elemento is None:
        return None
    for chave, valor in elemento.attrib.items():
        if chave.rpartition("}")[2] == nome:
            return valor
    return None


def _filho(elemento, nome: str):
    if elemento is not None:
        for c in elemento:
            if _nome(c) == nome:
                return c
    return None


def _ligado(elemento) -> bool:
    return elemento is not None and _attr(elemento, "val") not in ("0", "false", "off", "none")


def _descendentes(elemento, nome: str, sem: str):
    """Os `nome` abaixo de `elemento`, sem entrar em outro `sem` (linhas de uma tabela, sem as de tabelas de dentro)."""
    pilha = list(reversed(elemento))
    while pilha:
        e = pilha.pop()
        if _nome(e) == nome:
            yield e
        elif _nome(e) != sem:
            pilha.extend(reversed(e))


def _mostrada(alternativas):
    """A opção de um mc:AlternateContent que o Word mostra: a primeira que ele entende."""
    escolha = next((c for c in alternativas if _nome(c) == "Choice" and all(
        (c.nsmap.get(p) or "").startswith(_NS_DO_WORD) for p in (c.get("Requires") or "").split())), None)
    return escolha if escolha is not None else _filho(alternativas, "Fallback")


@dataclass(slots=True)
class _Medidas:
    """O lugar estimado do texto de um parágrafo, em EMU, a partir do começo da coluna e do alto da primeira linha."""
    letra: float                     # o corpo
    inicio: float
    fim: float                       # o início, quando não há texto
    altura: float
    antes: float                     # o espaço pedido antes do parágrafo


@dataclass(slots=True)
class _Solto:
    """Um objeto posto em qualquer lugar da página: âncora do Word ou forma antiga posicionada."""
    atras: bool                      # atrás do texto
    tipo: str                        # "forma", "grupo", "texto" (forma com texto próprio) ou "imagem" (e gráfico)
    pintura: str                     # "solida", "outra" (degradê, imagem, padrão) ou "" (não pinta nada)
    cores: tuple = ()                # as cores conhecidas da pintura
    opacidade: float = 1.0
    cx: float = 0.0                  # tamanho e posição em EMU; x e y só quando contados da coluna e do parágrafo
    cy: float = 0.0
    x: float | None = None
    y: float | None = None
    reto: bool = True                # retângulo sem rotação
    contornado: bool = False         # o texto dá a volta nele
    escondido: bool = False

    def fundo(self, coluna: float, medidas: _Medidas | None = None, branco: float = inf, acima: float = 0) -> float:
        """A altura (em vigésimos de ponto) que serve de fundo a uma letra branca; 0 se a cor não contrasta, ou se é estreito ou está longe do texto.
        `branco`: a largura do que é branco no parágrafo, que uma etiqueta pequena cobre sozinha. `acima`: quanto acima deste começa o parágrafo em
        que o objeto está preso."""
        if not self.pintura or self.opacidade < 0.5 or self.escondido or (self.cores and all(_contraste(BRANCO, c) < 1.6 for c in self.cores)):
            return 0
        perto = _PERTO if self.cy < _PERTO else inf                 # o alto cobre boa parte da folha: o texto pode estar bem longe da âncora
        inicio, fim, cima, baixo = (medidas.inicio, medidas.fim, 0, medidas.antes + medidas.altura) if medidas else (0, coluna, -perto, perto)
        ao_lado = self.x is not None and (self.x >= fim or self.x + self.cx <= inicio)
        longe = self.y is not None and (self.y - acima >= baixo or self.y - acima + self.cy <= cima)
        return 0 if ao_lado or longe or self.cx < min(720_000, fim - inicio, branco) else self.cy / 635      # 2 cm, ou o texto inteiro

    def pode_tapar(self, largura: float, altura: float) -> bool:
        """Na frente do texto e grande o bastante para esconder parte dele. Imagem e caixa com texto só quando grandes: assinatura, logotipo
        e rótulo são comuns."""
        if self.atras or self.contornado or self.escondido or not self.pintura or self.opacidade < 0.5 or self.cy < 10 * _EMU_PT:
            return False
        if self.tipo in ("forma", "grupo"):
            return self.cx >= 720_000                                              # 2 cm
        return self.cx >= largura / 2 or self.cx * self.cy >= largura * altura / 12

    def cobre(self, m: _Medidas) -> bool:
        """Se tapa o parágrafo em que está preso. Só forma lisa e opaca, sem texto."""
        if (self.atras or self.contornado or self.escondido or self.tipo != "forma" or self.pintura != "solida" or self.opacidade < 0.95
                or not self.reto or self.x is None or self.y is None or m.fim <= m.inicio):
            return False
        folga = 0.4 * m.letra
        return self.x <= m.inicio + m.letra and self.x + self.cx >= m.fim - m.letra and self.y <= folga and self.y + self.cy >= m.altura - folga


@dataclass
class _Ctx:
    camada: str = "corpo"
    local: str = ""
    motivos: frozenset = frozenset()
    fundo: object = BRANCO
    letra: dict | None = None         # formatação em vigor no trecho (só no Word; None em gráfico e desenho)
    paragrafo: dict | None = None     # o que o estilo do parágrafo dá às letras
    fundo_paragrafo: object = None
    tabela: tuple | None = None       # (estilo, condições ligadas, {linha: posição}, quantas)
    linha: tuple | None = None        # (posição, {célula: posição}, quantas, altura em volta da tabela)
    letra_tabela: dict | None = None
    altura: float = inf               # menor altura exata em volta do texto (linha, moldura, caixa), em vigésimos de ponto
    atras: float = 0                  # altura do maior objeto escuro ou desconhecido atrás do texto (_Solto.fundo), em vigésimos de ponto
    trecho: object = None             # o w:r em que o texto está
    grupos: dict | None = None        # do parágrafo: _Word.do_grupo() de cada trecho, preenchido quando um deles precisa


class _Word:
    def __init__(self, z: zipfile.ZipFile, saida: _Saida, nivel: int = 0) -> None:
        self.z, self.saida, self.nivel = z, saida, nivel
        self.nomes = {office._igual(n): n for n in z.namelist() if not n.endswith("/")}
        self.lidas: set[str] = set()
        self.bytes = self.marcas = 0
        self.estilos: dict[str, dict] = {}
        self.padroes: dict[str, str] = {}
        self.base: dict = {}
        self.base_paragrafo: dict = {}
        self.margem = (0.0, 0.0)                          # menores margens esquerda e direita das seções
        self.tema = {n: _hexa(c) for n, c in _TEMA_PADRAO.items()}
        self.cache: dict = {}
        self.referidos: set[tuple[str, str]] = set()
        self.largura, self.altura = 11906.0, 16838.0      # A4 em vigésimos de ponto
        self.de_cima: list[tuple[_Solto, float]] = []     # o que está preso a um parágrafo de cima e ainda alcança este, e quanto acima ele começa
        self.campo: list[str] = []
        self.repetidos: set[str] | None = None
        self.descritos: set[str] = set()
        self.com_solto: set = set()                       # os parágrafos que têm dentro um objeto solto

    # ---------------- pacote
    def bytes_de(self, parte: str) -> bytes:
        nome = self.nomes[parte]
        self.lidas.add(parte)
        self.bytes += self.z.getinfo(nome).file_size
        if self.bytes > MAX_BYTES:
            raise _grande()
        return self.z.read(nome)

    def xml(self, parte: str):
        if parte not in self.nomes:
            return None
        dados = self.bytes_de(parte)
        self.marcas += dados.count(b"<")
        if self.marcas > MAX_MARCAS:
            raise _demais()
        try:
            return office._xml(dados)
        except etree.XMLSyntaxError as ex:
            if "Excessive depth" in str(ex):
                raise _aninhado() from None
        except zipfile.BadZipFile:       # DTD, que o formato não admite
            pass
        self.saida.nao_lido("parte_ilegivel", "partes do documento estão danificadas e não foram lidas")
        return None

    def ligacoes(self, parte: str) -> dict[str, tuple[str, str, bool]]:
        pasta, nome = posixpath.split(parte)
        rels = posixpath.join(pasta, "_rels", nome + ".rels")
        raiz = self.xml(rels) if rels in self.nomes else None
        saida = {}
        for e in raiz if raiz is not None else ():
            alvo, externo = e.get("Target") or "", (e.get("TargetMode") or "").lower() == "external"
            saida[e.get("Id") or ""] = ((e.get("Type") or "").rsplit("/", 1)[-1], alvo if externo else office._alvo(rels, alvo), externo)
        return saida

    def principal(self) -> str:
        for tipo, alvo, externo in self.ligacoes("").values():
            if tipo == "officeDocument" and not externo and alvo in self.nomes:
                return alvo
        return "word/document.xml"

    # ---------------- estilos
    def cor_do_tema(self, elemento, tema: str, claro: str, escuro: str) -> tuple | None:
        cor = self.tema.get(_NOMES_DO_TEMA.get(_attr(elemento, tema) or "", _attr(elemento, tema) or ""))
        if cor is None:
            return None
        for atributo, soma in ((claro, True), (escuro, False)):
            valor = _attr(elemento, atributo)
            if valor and re.fullmatch(r"[0-9a-fA-F]{2}", valor):
                f = int(valor, 16) / 255
                cor = _clarear(cor, f, 1 - f if soma else 0.0)
        return cor

    def sombreado(self, shd) -> tuple | None:
        """A cor de fundo de um w:shd; None quando ele não pinta nada."""
        if shd is None:
            return None
        fundo = self.cor_do_tema(shd, "themeFill", "themeFillTint", "themeFillShade") or _hexa(_attr(shd, "fill"))
        padrao = _attr(shd, "val") or "clear"
        if padrao in ("clear", "nil"):
            return fundo
        cor = self.cor_do_tema(shd, "themeColor", "themeTint", "themeShade") or _hexa(_attr(shd, "color")) or PRETO
        if padrao == "solid":
            return cor
        parte = (_num(padrao[3:]) or 50) / 100 if padrao.startswith("pct") else 0.5
        return tuple(round(c * parte + f * (1 - parte)) for c, f in zip(cor, fundo or BRANCO))

    def letra(self, rpr) -> dict:
        d: dict = {}
        for c in rpr if rpr is not None else ():
            n = _nome(c)
            if n in ("vanish", "specVanish", "webHidden", "cs", "rtl"):
                d[n] = _ligado(c)
            elif n == "color":
                d["cor"] = self.cor_do_tema(c, "themeColor", "themeTint", "themeShade") or _hexa(_attr(c, "val"))
            elif n == "highlight":
                d["realce"] = _hexa(_REALCES.get(_attr(c, "val") or ""))
            elif n == "shd":
                d["sombra"] = self.sombreado(c)
            elif n in ("sz", "szCs", "w", "spacing", "fitText"):
                if (v := _num(_attr(c, "val"))) is not None:
                    d[n] = v
                if n == "fitText":
                    d["ajuste"] = _attr(c, "id") or c                               # sem id, o trecho cabe sozinho na largura pedida
            elif n == "rFonts":
                if fonte := _attr(c, "ascii"):
                    d["fonte"] = fonte
            elif n == "textOutline":
                cor, largura = _filho(c, "solidFill"), _num(_attr(c, "w"))
                d["contorno"] = self.cor_de_desenho(cor) if cor is not None and (largura is None or largura >= _EMU_PT / 4) else None
            elif n == "textFill":
                contorno = _filho(rpr, "textOutline")
                if _filho(c, "noFill") is not None and contorno is not None and _filho(contorno, "noFill") is None and len(contorno):
                    c = contorno                                                    # letra só de contorno: vale a tinta dele
                cor, degrade = _filho(c, "solidFill"), _filho(c, "gradFill")
                pinturas = [cor] if cor is not None else list(degrade.iter("{*}gs")) if degrade is not None else []
                sumidas = [(next((_num(_attr(a, "val")) for a in x.iter("{*}alpha")), 0) or 0) >= 95000 for x in pinturas]
                d["transparente"] = _filho(c, "noFill") is not None or bool(sumidas) and all(sumidas)     # no Word 2010, "alpha" é a transparência
                if cor is not None and (v := self.cor_de_desenho(cor)):
                    d["cor"] = v
            elif n == "rStyle":
                d["estilo"] = _attr(c, "val")
        return d

    def ler_estilos(self, parte: str) -> None:
        raiz = self.xml(parte)
        for s in raiz if raiz is not None else ():
            if _nome(s) == "docDefaults":
                self.base = self.letra(_filho(_filho(s, "rPrDefault"), "rPr"))
                self.base_paragrafo = _paragrafo(_filho(_filho(s, "pPrDefault"), "pPr"))
            elif _nome(s) == "style":
                ident, tipo = _attr(s, "styleId") or "", _attr(s, "type") or "paragraph"
                if _attr(s, "default") in ("1", "true"):
                    self.padroes[tipo] = ident
                condicoes = {_attr(c, "type"): (self.letra(_filho(c, "rPr")), self.sombreado(_filho(_filho(c, "tcPr"), "shd")))
                             for c in s if _nome(c) == "tblStylePr"}
                self.estilos[ident] = {
                    "base": _attr(_filho(s, "basedOn"), "val"), "letra": self.letra(_filho(s, "rPr")), "condicoes": condicoes,
                    "pPr": _paragrafo(_filho(s, "pPr")),
                    "paragrafo": self.sombreado(_filho(_filho(s, "pPr"), "shd")), "celula": self.sombreado(_filho(_filho(s, "tcPr"), "shd")),
                    "tabela": self.sombreado(_filho(_filho(s, "tblPr"), "shd"))}

    def estilo(self, ident: str | None) -> dict:
        """O estilo com tudo o que herda."""
        if ident in self.cache:
            return self.cache[ident]
        cadeia, atual = [], ident
        while atual in self.estilos and len(cadeia) < 20:
            cadeia.append(self.estilos[atual])
            atual = self.estilos[atual]["base"]
        junto: dict = {"letra": {}, "pPr": {}, "condicoes": {}, "paragrafo": None, "celula": None, "tabela": None}
        for s in reversed(cadeia):
            junto["letra"] |= s["letra"]
            junto["pPr"] |= s["pPr"]
            for tipo, (letra, fundo) in s["condicoes"].items():
                antes = junto["condicoes"].get(tipo, ({}, None))
                junto["condicoes"][tipo] = (antes[0] | letra, fundo or antes[1])
            for chave in ("paragrafo", "celula", "tabela"):
                junto[chave] = s[chave] or junto[chave]
        self.cache[ident] = junto
        return junto

    def cor_de_desenho(self, preenchimento) -> tuple | None:
        """A cor de um a:solidFill ou a:fillRef (DrawingML), com os ajustes de luz."""
        for c in preenchimento:
            cor = None
            if _nome(c) == "srgbClr":
                cor = _hexa(_attr(c, "val"))
            elif _nome(c) == "sysClr":
                cor = _hexa(_attr(c, "lastClr"))
            elif _nome(c) == "schemeClr":
                cor = self.tema.get(_NOMES_DO_TEMA.get(_attr(c, "val") or "", _attr(c, "val") or ""))
            elif _nome(c) == "prstClr":
                cor = {"white": BRANCO, "black": PRETO}.get(_attr(c, "val") or "")
            if cor:
                ajustes = {_nome(a): (_num(_attr(a, "val")) or 0) / 100000 for a in c}
                if "lumMod" in ajustes or "lumOff" in ajustes:
                    cor = _clarear(cor, ajustes.get("lumMod", 1), ajustes.get("lumOff", 0))
                if "shade" in ajustes:
                    cor = _clarear(cor, ajustes["shade"])
                if "tint" in ajustes:
                    cor = _clarear(cor, ajustes["tint"], 1 - ajustes["tint"])
                return cor
        return None

    def letra_de_desenho(self, *propriedades) -> dict:
        """A letra de um gráfico ou SmartArt (a:defRPr do parágrafo e a:rPr do trecho) com as chaves da letra do Word."""
        d: dict = {}
        for rpr in propriedades:
            if rpr is None:
                continue
            if (v := _num(_attr(rpr, "sz"))) is not None:
                d["sz"] = v / 50                                  # centésimos de ponto para meios pontos
            contorno = _filho(_filho(rpr, "ln"), "solidFill") is not None
            for c in rpr:
                nome = _nome(c)
                if nome == "noFill":
                    d["transparente"] = not contorno
                elif nome in ("solidFill", "gradFill"):          # aqui "alpha" é a opacidade
                    pinturas = [c] if nome == "solidFill" else list(c.iter("{*}gs"))
                    sumidas = [next((_num(_attr(a, "val")) for a in x.iter("{*}alpha")), None) for x in pinturas]
                    d["transparente"] = bool(sumidas) and all(a is not None and a <= 5000 for a in sumidas)
                    if nome == "solidFill" and (cor := self.cor_de_desenho(c)):
                        d["cor"] = cor
                elif nome == "latin":
                    d["fonte"] = _attr(c, "typeface") or ""
        return d

    # ---------------- objetos soltos
    def preenchimento(self, wsp) -> tuple[str, tuple, float]:
        """(pintura, cores, opacidade) de uma wps:wsp: o que está nela ou, sem nada, o que o estilo dela dá."""
        propriedades = _filho(wsp, "spPr")
        if _filho(propriedades, "noFill") is not None:
            return "", (), 1.0
        solido, degrade = _filho(propriedades, "solidFill"), _filho(propriedades, "gradFill")
        if solido is not None:
            alfa = next((_num(_attr(a, "val")) for a in solido.iter("{*}alpha")), None)
            cor = self.cor_de_desenho(solido)
            return "solida", (cor,) if cor else (), 1.0 if alfa is None else alfa / 100000
        if degrade is not None:
            return "outra", tuple(filter(None, (self.cor_de_desenho(g) for g in degrade.iter("{*}gs")))), 1.0
        if any(_filho(propriedades, n) is not None for n in ("blipFill", "pattFill", "grpFill")):
            return "outra", (), 1.0
        referencia = _filho(_filho(wsp, "style"), "fillRef")
        if referencia is None or _attr(referencia, "idx") == "0":
            return "", (), 1.0
        cor = self.cor_de_desenho(referencia)
        return "solida", (cor,) if cor else (), 1.0

    def solto(self, e) -> _Solto | None:
        return self.ancorado(e) if _nome(e) == "anchor" else self.posicionado(e)

    def ancorado(self, e) -> _Solto:
        tamanho = _filho(e, "extent")
        cx, cy = (_num(_attr(tamanho, a)) or 0 for a in ("cx", "cy"))
        coluna = (self.largura - sum(self.margem)) * 635

        def posicao(eixo: str, de: tuple, medida: float, total: float) -> float | None:
            p = _filho(e, eixo)
            if _attr(p, "relativeFrom") not in de or _attr(e, "simplePos") in ("1", "true"):
                return None
            deslocamento, alinhado = _filho(p, "posOffset"), _filho(p, "align")
            if deslocamento is not None:
                return _num(deslocamento.text)
            parte = {"left": 0.0, "center": 0.5, "right": 1.0}.get(alinhado.text if alinhado is not None else None)
            return None if parte is None else (total - medida) * parte

        grafico = next(e.iter("{*}graphicData"), None)
        objeto = grafico[0] if grafico is not None and len(grafico) else None
        nome = "" if objeto is None else _nome(objeto)
        tipo, pintura, cores, opacidade, reto = "imagem", "outra", (), 1.0, True
        if nome == "wsp":
            tipo = "texto" if "".join(t.text or "" for t in objeto.iter("{*}t")).strip() else "forma"
            pintura, cores, opacidade = self.preenchimento(objeto)
            geometria, transformacao = _filho(_filho(objeto, "spPr"), "prstGeom"), _filho(_filho(objeto, "spPr"), "xfrm")
            reto = _attr(geometria, "prst") in _RETANGULOS and _filho(_filho(objeto, "spPr"), "custGeom") is None and not _num(_attr(transformacao, "rot"))
        elif nome == "wgp":
            tipo, pinturas = "grupo", [self.preenchimento(w) for w in objeto.iter("{*}wsp")]
            cores = tuple(c for _, das_formas, _ in pinturas for c in das_formas)
            pintura = "outra" if any(p for p, _, _ in pinturas) or next(objeto.iter("{*}pic"), None) is not None else ""
        return _Solto(_attr(e, "behindDoc") in ("1", "true"), tipo, pintura, cores, opacidade, cx, cy,
                      posicao("positionH", ("column",), cx, coluna), posicao("positionV", ("paragraph", "line"), cy, 0), reto,
                      any(_nome(c) in ("wrapSquare", "wrapTight", "wrapThrough", "wrapTopAndBottom") for c in e),
                      _attr(_filho(e, "docPr"), "hidden") in ("1", "true"))

    def posicionado(self, e) -> _Solto | None:
        """A forma antiga (VML) fora do fluxo do texto; None para as outras e para arte de texto e conector."""
        estilo = _estilo_vml(e)
        if estilo.get("position") != "absolute" or _filho(e, "textpath") is not None or _attr(e, "connectortype"):
            return None
        preenchimento, contorno = _filho(e, "fill"), _filho(e, "wrap")
        tipo, pintura, cores = "forma", "", ()
        if _filho(e, "imagedata") is not None:
            tipo, pintura = "imagem", "outra"
        else:
            if "".join(t.text or "" for t in e.iter("{*}t")).strip():
                tipo = "texto"
            if preenchimento is not None and _attr(preenchimento, "type") not in (None, "solid"):
                pintura = "outra"
            elif _attr(e, "filled") not in ("f", "false"):
                pintura = "solida"
                cor = (_attr(e, "fillcolor") or "white").split()[0]
                cores = tuple(filter(None, (_hexa(cor) or {"white": BRANCO, "black": PRETO}.get(cor),)))
        opacidade = _attr(preenchimento, "opacity") or "1"
        opacidade = (_num(opacidade.rstrip("f")) or 0) / (65536 if opacidade.endswith("f") else 100 if opacidade.endswith("%") else 1)
        medidas = [_pontos(estilo.get(a) or estilo.get(b) or falta) for a, b, falta in (
            ("width", "", None), ("height", "", None), ("margin-left", "left", "0"), ("margin-top", "top", "0"))]
        cx, cy, x, y = (None if v is None else v * _EMU_PT for v in medidas)
        if estilo.get("mso-position-horizontal") not in (None, "absolute") or estilo.get("mso-position-horizontal-relative") not in (None, "text", "char"):
            x = None
        if estilo.get("mso-position-vertical") not in (None, "absolute") or estilo.get("mso-position-vertical-relative") not in (None, "text", "line"):
            y = None
        forma = _nome(e) in ("rect", "roundrect") or (_nome(e) == "shape" and (_attr(e, "type") or "").endswith("t202"))
        return _Solto((_num(estilo.get("z-index")) or 0) < 0, tipo, pintura, cores, opacidade, cx or 0, cy or 0, x, y, forma and "rotation" not in estilo,
                      contorno is not None and _attr(contorno, "type") not in (None, "none"),
                      estilo.get("visibility") == "hidden" or estilo.get("display") == "none")

    def soltos_de(self, paragrafo, ctx: _Ctx) -> tuple[list[_Solto], str, float, int]:
        """Os objetos soltos presos a um parágrafo, o texto dele (com as quebras de linha), o maior corpo e quantas letras são brancas, na opção que
        o Word mostra."""
        soltos, textos, corpo, brancas = [], [], 0.0, 0
        pilha = list(reversed(paragrafo))
        while pilha:
            e = pilha.pop()
            nome = _nome(e)
            if nome in ("anchor", "shape", "rect", "roundrect", "oval"):      # sem entrar: o texto de dentro não é do parágrafo
                if (solto := self.solto(e)) is not None:
                    soltos.append(solto)
            elif nome == "AlternateContent":
                if (mostrada := _mostrada(e)) is not None:
                    pilha.append(mostrada)
            else:
                if nome == "r" and (texto := "".join(_SINAIS.get(_nome(c)) or (c.text or "" if _nome(c) == "t" else "") for c in e)):
                    letra = self.letra_do_trecho(e, ctx)
                    textos.append(texto)
                    corpo = max(corpo, letra.get("sz", 20))
                    brancas += len(texto) if letra.get("cor") and _contraste(letra["cor"], BRANCO) < 1.25 else 0
                pilha.extend(reversed(e))
        return soltos, "".join(textos), corpo, brancas

    @property
    def coluna(self) -> float:
        return (self.largura - sum(self.margem)) * 635

    def medidas(self, texto: str, meio_ponto: float, props: dict) -> _Medidas:
        letra = meio_ponto / 2 * _EMU_PT
        inicio = (props.get("esq", 0) + props.get("primeira", 0)) * 635
        livre = max(self.coluna - inicio - props.get("dir", 0) * 635, letra, 1)
        linhas = texto.rstrip().split("\n") if not texto.isspace() else [""]
        extensoes = [(len(x) + 5 * x.count("\t")) * letra / 2 for x in linhas]      # largura média de uma letra: meio corpo; a tabulação vale umas seis
        maior, alinhamento = max(extensoes), props.get("alinhamento")
        sobra = 0 if maior >= livre or alinhamento in (None, "left", "start", "both") else (livre - maior) / (2 if alinhamento == "center" else 1)
        altura = sum(max(1, ceil(x / livre)) for x in extensoes) * 1.2 * letra
        return _Medidas(letra, inicio + sobra, inicio + sobra + min(maior, livre), altura, props.get("antes", 0) * 635)

    def presos(self, soltos: list[_Solto], medidas: _Medidas, ctx: _Ctx, branco: float) -> tuple[bool, float, float]:
        """Dos objetos soltos presos a um parágrafo: se um na frente o tapa (o que pode tapar e não se sabe o quê vira aviso) e a altura do que
        há atrás e na frente do texto e serve de fundo a uma letra branca."""
        coberto, avisar = False, False
        for solto in soltos:
            cobre = ctx.tabela is None and solto.cobre(medidas)
            coberto = coberto or cobre
            sobra = cobre and solto.y + solto.cy > 2 * medidas.altura            # passa bem do parágrafo: o que vem depois também
            if (not cobre or sobra) and solto.pode_tapar(self.largura * 635, self.altura * 635):
                avisar = True
        # o desenho do cabeçalho e do rodapé fica por baixo do texto do documento
        if avisar and ctx.camada not in ("cabecalho", "rodape") and not ctx.motivos:
            self.saida.nao_lido("objeto_na_frente", "há objeto na frente do texto; o que está atrás dele não pôde ser conferido")
        estimado = medidas if ctx.tabela is None and medidas.fim > medidas.inicio else None      # na célula a coluna é outra
        atras = max((s.fundo(self.coluna, estimado, branco) for s in soltos if s.atras), default=0)
        return coberto, atras, max((s.fundo(self.coluna) for s in soltos if not s.atras), default=0)

    def alcanca(self, soltos: list[_Solto], medidas: _Medidas, depois: float, branco: float) -> float:
        """A altura do que está atrás deste parágrafo preso a um de cima, como a faixa de um título. E guarda o que ainda vai adiante."""
        atras = max((s.fundo(self.coluna, medidas, branco, acima) for s, acima in self.de_cima), default=0) if medidas.fim > medidas.inicio else 0
        alto = medidas.antes + medidas.altura + depois
        seguem = [(s, acima + alto) for s, acima in (*self.de_cima, *((s, 0.0) for s in soltos if s.atras and s.pintura and s.y is not None))]
        self.de_cima = [(s, acima) for s, acima in seguem if s.y + s.cy > acima < self.altura * 635][:50]      # nenhum passa da folha
        return atras

    # ---------------- leitura
    def ler(self) -> None:
        principal = self.principal()
        raiz = self.xml(principal)
        if raiz is None:
            if principal in self.nomes:
                raise ErroVerificacao("arquivo_invalido", _DOCX_INVALIDO)
            raise ErroVerificacao("formato_nao_aceito", "Este arquivo não é um documento do Word. Salve como .docx ou PDF e envie de novo.")
        if _nome(raiz) != "document":
            raise ErroVerificacao("formato_nao_aceito", "Este arquivo não é um documento do Word. Salve como .docx ou PDF e envie de novo.")
        ligacoes = self.ligacoes(principal)
        por_tipo: dict[str, list[str]] = {}
        for tipo, alvo, externo in ligacoes.values():
            if not externo and alvo in self.nomes:
                por_tipo.setdefault(tipo, []).append(alvo)
        for parte in por_tipo.get("theme", ()):
            self.ler_tema(parte)
        for parte in por_tipo.get("styles", ()):
            self.ler_estilos(parte)
        ajustes = next((self.xml(p) for p in por_tipo.get("settings", ["word/settings.xml"]) if p in self.nomes), None)
        ligado = {_nome(e) for e in ajustes if _ligado(e)} if ajustes is not None else set()
        for pg in raiz.iter("{*}pgSz"):
            self.largura = max(self.largura, _num(_attr(pg, "w")) or 0)
            self.altura = max(self.altura, _num(_attr(pg, "h")) or 0)
        margens = [[_num(_attr(m, lado) or _attr(m, outro)) or 0 for lado, outro in (("left", "start"), ("right", "end"))] for m in raiz.iter("{*}pgMar")]
        if margens:
            self.margem = tuple(map(min, zip(*margens)))
        pagina = BRANCO
        if "displayBackgroundShape" in ligado:
            fundo = _filho(raiz, "background")
            if fundo is not None:
                pagina = self.cor_do_tema(fundo, "themeColor", "themeTint", "themeShade") or _hexa(_attr(fundo, "color")) or BRANCO
        base = _Ctx(fundo=pagina)
        self.parte(principal, raiz, base, ligacoes)

        # Cabeçalho ou rodapé que nenhuma seção usa não aparece.
        em_uso = set()
        com_capa = any(_ligado(e) for e in raiz.iter("{*}titlePg"))
        for e in raiz.iter("{*}headerReference", "{*}footerReference"):
            tipo = _attr(e, "type") or "default"
            if tipo == "default" or (tipo == "first" and com_capa) or (tipo == "even" and "evenAndOddHeaders" in ligado):
                if ligacao := ligacoes.get(_attr(e, "id") or ""):
                    em_uso.add(ligacao[1])
        for tipo, camada in (("header", "cabecalho"), ("footer", "rodape")):
            for parte in sorted(por_tipo.get(tipo, ()), key=lambda p: (len(p), p)):
                self.parte(parte, self.xml(parte), _copia(base, camada=camada, motivos=frozenset() if parte in em_uso else frozenset({"oculto"})))
        for tipo, camada in (("footnotes", "nota"), ("endnotes", "nota"), ("comments", "comentario")):
            for parte in por_tipo.get(tipo, ()):
                self.parte(parte, self.xml(parte), _copia(base, camada=camada))
        for parte in por_tipo.get("glossaryDocument", ()):
            self.parte(parte, self.xml(parte), _copia(base, camada="estrutura", local="glossário", motivos=frozenset({"fora_do_texto"})))
        self.repetidos = set()
        for tipo in ("diagramDrawing", "diagramData"):
            for parte in sorted(por_tipo.get(tipo, ())):
                self.parte(parte, self.xml(parte), _copia(base, local="SmartArt", fundo=INCERTO))
        self.repetidos = None
        for parte in sorted(por_tipo.get("chart", ())):
            self.parte(parte, self.xml(parte), _copia(base, local="gráfico", fundo=INCERTO))
        if ajustes is not None:
            for v in ajustes.iter("{*}docVar"):
                self.saida.a_parte(_attr(v, "val") or "", "metadado", local=_attr(v, "name") or "variável")
        self.propriedades()
        self.demais_partes(base)

    def ler_tema(self, parte: str) -> None:
        raiz = self.xml(parte)
        for esquema in raiz.iter("{*}clrScheme") if raiz is not None else ():
            for c in esquema:
                if cor := self.cor_de_desenho(c):
                    self.tema[_nome(c)] = cor

    def parte(self, parte: str, raiz, ctx: _Ctx, ligacoes: dict | None = None) -> None:
        if raiz is None:
            return
        self.ligacoes_da_parte = ligacoes if ligacoes is not None else self.ligacoes(parte)
        self.de_cima = []
        self.descritos = set()
        # no cabeçalho e no rodapé vale tudo o que está atrás do texto; no resto, só o que é grande (ou está preso ao mesmo parágrafo)
        repetida, soltos = ctx.camada in ("cabecalho", "rodape"), list(raiz.iter(*_SOLTOS))
        self.com_solto = {p for e in soltos for p in e.iterancestors("{*}p")}
        ctx = _copia(ctx, atras=max((s.fundo(self.coluna) for e in soltos
                                     if (repetida or self.imagem_de_fundo(e)) and (s := self.solto(e)) and s.atras), default=0))
        self.saida.quebra("\n\n")
        self.andar(raiz, ctx, 1, None)
        self.fim_de_campo(ctx)
        self.saida.quebra("\n\n")

    def imagem_de_fundo(self, e) -> bool:
        if _nome(e) == "anchor":
            tamanho = _filho(e, "extent")
            return (_attr(e, "behindDoc") in ("1", "true") and (_num(_attr(tamanho, "cx")) or 0) >= self.largura * 635 / 2
                    and (_num(_attr(tamanho, "cy")) or 0) >= self.altura * 635 / 4)
        estilo = _estilo_vml(e)
        return ((_num(estilo.get("z-index")) or 0) < 0 and (_pontos(estilo.get("width")) or 0) >= self.largura / 40
                and (_pontos(estilo.get("height")) or 0) >= self.altura / 80)

    def andar(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        if nivel > MAX_PROFUNDIDADE:
            raise _aninhado()
        self.saida.relogio()
        nome = _nome(e)
        if not nome:
            self.saida.a_parte(e.text or "", "estrutura", local="comentário do arquivo")
            return
        for chave, valor in e.attrib.items():
            atributo = chave.rpartition("}")[2]
            camada = "descricao" if atributo in _ATRIBUTOS_DE_TEXTO else _ATRIBUTOS_POR_ELEMENTO.get((nome, atributo))
            if camada is None and atributo != "instr" and _frase(valor, 6):
                camada = "estrutura"
            if camada and valor not in self.descritos:
                self.descritos.add(valor)
                self.saida.a_parte(valor, camada, local=ctx.local)
        if e.text and not e.text.isspace() and nome not in _COM_TEXTO:
            self.saida.a_parte(e.text, "estrutura", local=ctx.local)
        metodo = self._POR_NOME.get(nome)
        if metodo is not None:
            metodo(self, e, ctx, nivel, adiados)
        else:
            self.filhos(e, ctx, nivel, adiados)

    def filhos(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        for c in e:
            self.andar(c, ctx, nivel + 1, adiados)
            if c.tail and not c.tail.isspace():
                self.saida.a_parte(c.tail, "estrutura", local=ctx.local)

    # ---------------- parágrafo, letra e texto
    def p(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        coberto, frente = False, 0
        if "wordprocessingml" not in e.tag:       # parágrafo de gráfico, desenho ou equação
            ctx = _copia(ctx, letra=None)
            if self.repetidos is not None:
                texto = "".join(t.text or "" for t in e.iter("{*}t"))
                if texto in self.repetidos:
                    return
                self.repetidos.add(texto)
        else:
            ppr = _filho(e, "pPr")
            estilo = self.estilo(_attr(_filho(ppr, "pStyle"), "val") or self.padroes.get("paragraph"))
            motivos = set(ctx.motivos)
            direto = _paragrafo(ppr)
            props = self.base_paragrafo | estilo["pPr"] | direto
            altura = ctx.altura
            if props.get("regra") == "exact":
                altura = min(altura, props["linha"])
            moldura = _filho(ppr, "framePr")
            if moldura is not None:
                x, y, h = (_num(_attr(moldura, a)) for a in ("x", "y", "h"))
                if (x is not None and abs(x) > self.largura) or (y is not None and abs(y) > self.altura):
                    motivos.add("fora_da_pagina")
                if _attr(moldura, "hRule") == "exact" and h is not None:
                    altura = min(altura, h)
            recuos = direto if props.get("lista") else props                     # na lista vale o recuo da numeração
            inicio = self.margem[0] + recuos.get("esq", 0) + recuos.get("primeira", 0)
            atras, tem_solto = 0, e in self.com_solto
            if inicio < 0 or tem_solto or self.de_cima:
                soltos, texto, corpo, brancas = self.soltos_de(e, _copia(ctx, paragrafo=estilo["letra"]))
                medidas = self.medidas(texto, corpo or (self.base | estilo["letra"]).get("sz", 20), recuos)
                branco = brancas * medidas.letra / 2 or inf
                if tem_solto:
                    coberto, atras, frente = self.presos(soltos, medidas, ctx, branco)
                if ctx.tabela is None:
                    atras = max(atras, self.alcanca(soltos, medidas, props.get("depois", 0) * 635, branco))
            # começa depois da borda direita da folha, ou começa e termina antes da esquerda (com folga: a largura é estimada)
            if (inicio >= self.largura or inicio < 0 and medidas.inicio + 1.3 * (medidas.fim - medidas.inicio) <= -self.margem[0] * 635
                    ) and not _ligado(_filho(ppr, "bidi")):
                motivos.add("fora_da_pagina")
            if coberto:
                motivos.add("coberto")
            ctx = _copia(ctx, motivos=frozenset(motivos), paragrafo=estilo["letra"], altura=altura, atras=max(ctx.atras, atras),
                         fundo_paragrafo=self.sombreado(_filho(ppr, "shd")) or estilo["paragrafo"], grupos={})
        self.saida.quebra()
        antes = self.saida.emitidos
        desenhos: list = []
        self.filhos(e, ctx, nivel, desenhos)
        if self.saida.emitidos == antes:
            self.saida.quebra("\n\n")
        de_cima, self.de_cima = self.de_cima, []           # o texto da caixa não está na coluna
        for desenho, contexto, fundura in desenhos:        # caixas de texto depois, para não partir a frase do parágrafo
            self.saida.quebra()
            if coberto:                       # a forma tapa o parágrafo, não a caixa de texto solta junto dele
                contexto = _copia(contexto, motivos=contexto.motivos - {"coberto"})
            contexto = _copia(contexto, atras=max(contexto.atras, frente))     # por cima das formas da frente a caixa pode estar
            self.filhos(desenho, _copia(contexto, letra=None, paragrafo=None, fundo_paragrafo=None, letra_tabela=None, altura=inf), fundura, None)
            self.de_cima = []
        self.de_cima = de_cima
        self.saida.quebra()

    def letra_do_trecho(self, r, ctx: _Ctx) -> dict:
        direta = self.letra(_filho(r, "rPr"))
        letra = self.base | (ctx.letra_tabela or {}) | (ctx.paragrafo or {})
        return letra | self.estilo(direta.get("estilo") or self.padroes.get("character"))["letra"] | direta

    def r(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        if "wordprocessingml" in e.tag:
            ctx = _copia(ctx, letra=self.letra_do_trecho(e, ctx), trecho=e)
        elif "drawingml" in e.tag:
            ctx = _copia(ctx, trecho=None, letra=self.letra_de_desenho(_filho(_filho(e.getparent(), "pPr"), "defRPr"), _filho(e, "rPr")))
        self.filhos(e, ctx, nivel, adiados)

    def do_grupo(self, texto: str, ctx: _Ctx) -> tuple[bool, int]:
        """(se há uma palavra, quantas letras), somando os trechos seguidos com a mesma fonte de símbolos ou o mesmo ajuste de largura: o Word
        parte uma palavra em vários."""
        def contar(junto: str) -> tuple[bool, int]:      # uma palavra, e não um marcador de lista ou um enfeite de letras repetidas
            return any(len(set(x)) > 2 for x in re.findall(r"[^\W\d_]{4,}", junto)), len(junto.strip())

        paragrafo = None if ctx.trecho is None else next(ctx.trecho.iterancestors("{*}p"), None)
        if paragrafo is None:
            return contar(texto)
        if not ctx.grupos:
            sequencias, anterior = [], None
            for r in _descendentes(paragrafo, "r", "p"):
                escrito, letra = "".join(c.text or "" for c in r if _nome(c) == "t"), self.letra_do_trecho(r, ctx)
                tipo = bool(_SIMBOLOS.fullmatch(letra.get("fonte", ""))), letra.get("ajuste")
                if tipo == (False, None) and not escrito.strip():
                    continue                             # espaço solto não separa
                if tipo != anterior:
                    sequencias.append([])
                sequencias[-1].append((r, escrito))
                anterior = tipo
            ctx.grupos[None] = contar("")
            for sequencia in sequencias:
                ctx.grupos.update(dict.fromkeys((r for r, _ in sequencia), contar("".join(x for _, x in sequencia))))
        return ctx.grupos.get(ctx.trecho) or contar(texto)

    def emitir(self, texto: str, ctx: _Ctx) -> None:
        motivos, certeza, letra = set(ctx.motivos), "certa", ctx.letra
        if letra is not None:
            if letra.get("vanish") or letra.get("specVanish") or (letra.get("webHidden") and any(c.isalpha() for c in texto)):
                motivos.add("oculto")       # o sumário do Word marca o número da página com webHidden, e ele aparece na tela
            if letra.get("transparente"):
                motivos.add("transparente")
            else:
                proprio = letra.get("realce") or letra.get("sombra") or ctx.fundo_paragrafo
                fundo = proprio or ctx.fundo
                certeza = _motivo_da_cor(letra.get("cor"), fundo, motivos)
                if "cor_fundo" in motivos and letra.get("contorno") and _motivo_da_cor(letra["contorno"], fundo, contorno := set()) and not contorno:
                    motivos.discard("cor_fundo")   # letra da cor do fundo com contorno de outra, um dos efeitos prontos do Word
                if "cor_fundo" in motivos and not proprio and ctx.atras >= 12 * letra.get("sz", 20) and _contraste(letra["cor"], BRANCO) < 1.25:
                    certeza = "indeterminada"      # o que está atrás tem a altura de uma linha (1,2 corpo) e pode contrastar
            complexa = letra.get("cs") or letra.get("rtl")                     # escrita complexa tem o próprio tamanho
            tamanho = letra.get("szCs" if complexa and "szCs" in letra else "sz", 20)
            if tamanho < 6:
                motivos.add("letra_minuscula")
            elif tamanho < 9:
                motivos.add("letra_pequena")
            escala = letra.get("w", 100)
            # fitText: a largura em que o trecho tem de caber; menos de um quinto da natural (uns 5 × tamanho por letra) não se lê
            simbolos = _SIMBOLOS.fullmatch(letra.get("fonte", ""))
            palavra, letras = self.do_grupo(texto, ctx) if simbolos or "fitText" in letra else (False, 0)
            apertado = letra.get("fitText", inf) < tamanho * letras
            if escala < 20 or letra.get("spacing", 0) / 20 < -0.4 * tamanho / 2 * escala / 100 or apertado:
                motivos.add("comprimida")
            if simbolos and palavra:
                motivos.add("simbolos")
            if ctx.altura < 4.5 * tamanho:           # menos de 45% da altura da letra (tamanho em meios pontos, altura em vigésimos)
                motivos.add("recortado")
        if certeza == "indeterminada" and esconde(motivos - {"cor_fundo"}):
            certeza = "certa"
        if "coberto" in motivos and not (certeza == "certa" and esconde(motivos - {"coberto"})):
            certeza = "provavel"
        self.saida.texto(texto, ctx.camada, _ordenados(motivos), ctx.local, certeza)

    def t(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        self.emitir(e.text or "", ctx)
        self.filhos(e, ctx, nivel, adiados)

    def apagado(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        ctx = _copia(ctx, camada="revisao", motivos=ctx.motivos | {"oculto"})
        if _nome(e) == "delText":
            self.emitir(e.text or "", ctx)
        elif _nome(e) == "delInstrText":
            self.campo.append(e.text or "")
        self.filhos(e, ctx, nivel, adiados)

    def sinal(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        nome, pai = _nome(e), e.getparent()
        if pai is not None and _nome(pai) == "r":
            if nome == "br" and _attr(e, "type") == "page":
                self.saida.quebra("\n\n")
                self.de_cima = []
            elif nome == "sym":
                codigo, fonte = _attr(e, "char") or "", _attr(e, "font") or ""
                if re.fullmatch(r"[0-9a-fA-F]{2,4}", codigo) and not _SIMBOLOS.fullmatch(fonte):
                    self.emitir(chr(int(codigo, 16) % 0xF000), ctx)
            else:
                self.emitir(_SINAIS[nome], ctx)
        self.filhos(e, ctx, nivel, adiados)

    def instrucao(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        self.campo.append(e.text or "")

    def marca_de_campo(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        self.fim_de_campo(ctx)
        self.filhos(e, ctx, nivel, adiados)

    def fim_de_campo(self, ctx: _Ctx) -> None:
        if self.campo:
            self.saida.a_parte("".join(self.campo).strip(), "codigo", local="código de campo")
            self.campo = []

    def campo_simples(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        self.saida.a_parte((_attr(e, "instr") or "").strip(), "codigo", local="código de campo")
        self.filhos(e, ctx, nivel, adiados)

    def valor_de_grafico(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        self.saida.quebra()
        self.emitir(e.text or "", _copia(ctx, letra=None))
        self.filhos(e, ctx, nivel, adiados)

    # ---------------- tabela
    def tbl(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        propriedades = _filho(e, "tblPr")
        estilo = self.estilo(_attr(_filho(propriedades, "tblStyle"), "val") or self.padroes.get("table"))
        aparencia = _filho(propriedades, "tblLook")
        valor = _attr(aparencia, "val") or ""
        bits = int(valor, 16) if re.fullmatch(r"[0-9a-fA-F]{1,4}", valor) else 0x04A0
        ligadas = {n for n, bit in (("firstRow", 0x20), ("lastRow", 0x40), ("firstColumn", 0x80), ("lastColumn", 0x100), ("noHBand", 0x200),
                                    ("noVBand", 0x400))
                   if (_attr(aparencia, n) in ("1", "true") if _attr(aparencia, n) else bits & bit)}
        linhas = {tr: i for i, tr in enumerate(_descendentes(e, "tr", "tbl"))}
        pintada = self.sombreado(_filho(propriedades, "shd")) or estilo["tabela"]
        fundo = pintada or ctx.fundo
        if pintada:
            ctx = _copia(ctx, atras=0)
        if ctx.tabela is None and self.tabela_fora(e, propriedades):      # a de dentro conta a partir da célula, que não se sabe onde está
            ctx = _copia(ctx, motivos=ctx.motivos | {"fora_da_pagina"})
        self.filhos(e, _copia(ctx, tabela=(estilo, ligadas, linhas, len(linhas)), fundo=fundo), nivel, adiados)
        self.de_cima = []                    # não se sabe a altura da tabela

    def tabela_fora(self, e, propriedades) -> bool:
        """A tabela flutuante ou recuada fica inteira fora da folha."""
        colunas = sum(_num(_attr(c, "w")) or 0 for c in e.findall("{*}tblGrid/{*}gridCol"))
        total = _filho(propriedades, "tblW")
        largura = max(colunas, (_num(_attr(total, "w")) or 0) if _attr(total, "type") == "dxa" else 0) or self.largura
        flutua = _filho(propriedades, "tblpPr")
        if flutua is not None:
            x = None if _attr(flutua, "tblpXSpec") else _num(_attr(flutua, "tblpX"))
            y = None if _attr(flutua, "tblpYSpec") else _num(_attr(flutua, "tblpY"))
            if y is not None and abs(y) >= self.altura:
                return True
            if x is not None and _attr(flutua, "horzAnchor") != "page":
                x += self.margem[0]
        else:
            recuo = _filho(propriedades, "tblInd")
            if _attr(_filho(propriedades, "jc"), "val") in ("center", "right", "end") or _attr(recuo, "type") not in (None, "dxa"):
                return False
            x = _num(_attr(recuo, "w"))
            x = None if x is None else x + self.margem[0]
        return x is not None and (x >= self.largura or x + largura <= 0)

    def tr(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        propriedades = _filho(e, "trPr")
        altura = _filho(propriedades, "trHeight")
        if _ligado(_filho(propriedades, "hidden")):
            ctx = _copia(ctx, motivos=ctx.motivos | {"oculto"})
        fora = ctx.altura
        if _attr(altura, "hRule") == "exact" and (h := _num(_attr(altura, "val"))) is not None:
            ctx = _copia(ctx, altura=min(fora, h))
        celulas = {tc: i for i, tc in enumerate(_descendentes(e, "tc", "tbl"))}
        if ctx.tabela and e in ctx.tabela[2]:
            ctx = _copia(ctx, linha=(ctx.tabela[2][e], celulas, len(celulas), fora))
        self.filhos(e, ctx, nivel, adiados)

    def tc(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        letra, fundo = {}, None
        if ctx.tabela and ctx.linha and e in ctx.linha[1]:
            estilo, ligadas, _, linhas = ctx.tabela
            i, j, colunas = ctx.linha[0], ctx.linha[1][e], ctx.linha[2]
            cima, baixo = "firstRow" in ligadas and i == 0, "lastRow" in ligadas and i == linhas - 1
            esquerda, direita = "firstColumn" in ligadas and j == 0, "lastColumn" in ligadas and j == colunas - 1
            condicoes = ["wholeTable"]
            if "noVBand" not in ligadas and not (esquerda or direita):
                condicoes.append(f"band{(j - ('firstColumn' in ligadas)) % 2 + 1}Vert")
            if "noHBand" not in ligadas and not (cima or baixo):
                condicoes.append(f"band{(i - ('firstRow' in ligadas)) % 2 + 1}Horz")
            condicoes += [n for n, vale in (("firstCol", esquerda), ("lastCol", direita), ("firstRow", cima), ("lastRow", baixo),
                                            ("nwCell", cima and esquerda), ("neCell", cima and direita), ("swCell", baixo and esquerda),
                                            ("seCell", baixo and direita)) if vale]
            letra, fundo = dict(estilo["letra"]), estilo["celula"]
            for c in condicoes:
                da_condicao, do_fundo = estilo["condicoes"].get(c, ({}, None))
                letra |= da_condicao
                fundo = do_fundo or fundo
        if pintada := self.sombreado(_filho(_filho(e, "tcPr"), "shd")) or fundo:
            ctx = _copia(ctx, atras=0)
        fundo = pintada or ctx.fundo
        if ctx.linha and _filho(_filho(e, "tcPr"), "vMerge") is not None:      # célula mesclada: a altura é a de várias linhas
            ctx = _copia(ctx, altura=ctx.linha[3])
        self.filhos(e, _copia(ctx, letra_tabela=letra, fundo=fundo, fundo_paragrafo=None), nivel, adiados)

    # ---------------- desenhos e caixas de texto
    def desenho(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        if adiados is None:
            self.filhos(e, ctx, nivel, None)
        else:
            adiados.append((e, ctx, nivel))

    def ancora(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        motivos = set(ctx.motivos)
        tamanho = _filho(e, "extent")
        cx, cy = (_num(_attr(tamanho, a)) for a in ("cx", "cy"))
        altura = ctx.altura
        if tamanho is not None and ((cx or 0) <= 25400 or (cy or 0) <= 25400):
            motivos.add("oculto")
        elif tamanho is not None and next(e.iter("{*}spAutoFit"), None) is None:      # com ajuste automático a caixa cresce até caber o texto
            altura = min(altura, cx / 635, cy / 635)
        if _attr(_filho(e, "docPr"), "hidden") in ("1", "true"):
            motivos.add("oculto")
        for eixo, medida, limite, folga in (("positionH", cx, self.largura * 635, 0.6), ("positionV", cy, self.altura * 635, 1.0)):
            posicao = _filho(e, eixo)
            deslocamento = _filho(posicao, "posOffset")
            d = _num(deslocamento.text) if deslocamento is not None else None
            if d is not None:
                base = 0 if _attr(posicao, "relativeFrom") == "page" else limite * folga       # a margem ou o parágrafo já começam para dentro
                if d >= limite or (d < 0 and d + (medida or 0) + base <= 0):
                    motivos.add("fora_da_pagina")
        self.filhos(e, _copia(ctx, motivos=frozenset(motivos), altura=altura), nivel, adiados)

    def forma(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        """wps:wsp: o fundo da caixa de texto é o preenchimento da forma."""
        pintura, cores, opacidade = self.preenchimento(e)
        fundo = ctx.fundo
        if pintura and opacidade >= 0.5:
            ctx = _copia(ctx, atras=0)
        if pintura:
            fundo = cores[0] if pintura == "solida" and cores else INCERTO
        elif e.getparent() is not None and _nome(e.getparent()) in ("wgp", "grpSp"):
            fundo = INCERTO                                                                    # outra forma do grupo pode estar atrás
        self.filhos(e, _copia(ctx, fundo=fundo, fundo_paragrafo=None), nivel, adiados)

    def vml(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        estilo = _estilo_vml(e)
        motivos = set(ctx.motivos)
        if estilo.get("visibility") == "hidden" or estilo.get("display") == "none":
            motivos.add("oculto")
        x, y, largura, altura = (_pontos(estilo.get(a) or estilo.get(b)) for a, b in
                                 (("margin-left", "left"), ("margin-top", "top"), ("width", ""), ("height", "")))
        if largura == 0 or altura == 0:
            motivos.add("oculto")
        for posicao, medida, limite in ((x, largura, self.largura / 20), (y, altura, self.altura / 20)):
            if posicao is not None and (posicao >= limite or posicao + (medida or 0) <= -limite):
                motivos.add("fora_da_pagina")
        fundo = ctx.fundo
        preenchimento = _filho(e, "fill")
        if preenchimento is not None and _attr(preenchimento, "type") not in (None, "solid"):
            fundo = INCERTO
        elif _attr(e, "filled") not in ("f", "false") and (cor := (_attr(e, "fillcolor") or "").split()):
            fundo = _hexa(cor[0]) or {"white": BRANCO, "black": PRETO}.get(cor[0], INCERTO)
        ctx = _copia(ctx, motivos=frozenset(motivos), fundo=fundo, fundo_paragrafo=None)
        if _attr(e, "filled") not in ("f", "false"):        # a forma antiga é pintada de branco quando nada diz
            ctx = _copia(ctx, atras=0)
        caixa = _filho(e, "textbox")
        if caixa is not None and largura and altura and "mso-fit-shape-to-text:t" not in (caixa.get("style") or ""):
            ctx = _copia(ctx, altura=min(ctx.altura, largura * 20, altura * 20))
        if _nome(e) == "textpath" and (texto := _attr(e, "string")):
            self.saida.quebra()
            self.emitir(texto, _copia(ctx, letra=None))
        self.filhos(e, ctx, nivel, adiados)

    def alternativas(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        """mc:AlternateContent: o Word mostra a primeira opção que entende; as outras costumam ser cópias."""
        mostrada = _mostrada(e)

        def escrito(ramo) -> str:
            return "".join("".join((x.text or "").split()) for x in ramo.iter("{*}t", "{*}delText", "{*}instrText"))

        visto = escrito(mostrada) if mostrada is not None else ""
        for ramo in e:
            if ramo is mostrada:
                self.filhos(ramo, ctx, nivel + 1, adiados)
            elif escrito(ramo) not in visto:
                self.saida.a_parte(" ".join(x.text or "" for x in ramo.iter("{*}t", "{*}delText", "{*}instrText")), ctx.camada,
                                   ("oculto",), "versão alternativa")

    # ---------------- notas, referências e conteúdo embutido
    def nota(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        tipo = "comment" if _nome(e) == "comment" else _nome(e)
        if (_attr(e, "type") or "normal") == "normal" and (tipo, _attr(e, "id")) not in self.referidos:
            ctx = _copia(ctx, motivos=ctx.motivos | {"oculto"})          # nada no texto aponta para ela: não aparece
        self.saida.quebra("\n\n")
        self.filhos(e, ctx, nivel, adiados)

    def referencia(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        self.referidos.add((_nome(e).replace("Reference", "").replace("RangeStart", ""), _attr(e, "id")))
        self.filhos(e, ctx, nivel, adiados)

    def bloco_embutido(self, e, ctx: _Ctx, nivel: int, adiados: list | None) -> None:
        ligacao = self.ligacoes_da_parte.get(_attr(e, "id") or "")
        if not ligacao or ligacao[2] or ligacao[1] not in self.nomes:
            self.saida.nao_lido(*_EMBUTIDO)
            return
        parte = ligacao[1]
        dados = self.bytes_de(parte)
        self.saida.quebra("\n\n")
        if parte.endswith((".htm", ".html", ".xhtml")):
            _Html(self.saida, camada=ctx.camada, local="conteúdo embutido").ler([(False, self.decodificado(dados))])
        elif parte.endswith(".txt"):
            self.saida.paragrafos(self.decodificado(dados).replace("\r\n", "\n"), ctx.camada, local="conteúdo embutido")
        elif parte.endswith(".docx") and not self.nivel:
            try:
                with office.abrir_pacote("docx", dados, office.max_expandido(len(dados))) as z:
                    outro = _Word(z, self.saida, 1)
                    outro.bytes, outro.marcas = self.bytes, self.marcas       # o limite vale para a soma de todos
                    outro.ler()
                    self.bytes, self.marcas = outro.bytes, outro.marcas
            except office.OfficeInvalido:
                self.saida.nao_lido(*_EMBUTIDO)
            except ErroVerificacao as ex:
                if ex.codigo not in ("arquivo_invalido", "formato_nao_aceito"):
                    raise
                self.saida.nao_lido(*_EMBUTIDO)
        else:
            self.saida.nao_lido(*_EMBUTIDO)
        self.saida.quebra("\n\n")

    def decodificado(self, dados: bytes) -> str:
        texto, ilegiveis = _decodificar(dados)
        if ilegiveis:
            self.saida.nao_lido(*_ILEGIVEIS, ilegiveis)
        return texto

    _POR_NOME = {
        "p": p, "r": r, "t": t, "delText": apagado, "delInstrText": apagado, "del": apagado, "moveFrom": apagado, "instrText": instrucao,
        "fldChar": marca_de_campo, "fldSimple": campo_simples, "tab": sinal, "ptab": sinal, "br": sinal, "cr": sinal, "sym": sinal,
        "noBreakHyphen": sinal, "softHyphen": sinal, "v": valor_de_grafico, "tbl": tbl, "tr": tr, "tc": tc, "drawing": desenho,
        "pict": desenho, "object": desenho, "anchor": ancora, "inline": ancora, "wsp": forma, "shape": vml, "rect": vml, "roundrect": vml,
        "oval": vml, "textpath": vml, "AlternateContent": alternativas, "footnote": nota, "endnote": nota, "comment": nota,
        "footnoteReference": referencia, "endnoteReference": referencia, "commentReference": referencia, "commentRangeStart": referencia,
        "altChunk": bloco_embutido,
    }

    # ---------------- propriedades e o que sobrou no pacote
    def propriedades(self) -> None:
        rotulos = {"title": "título", "subject": "assunto", "creator": "autor", "keywords": "palavras-chave", "description": "comentários",
                   "lastModifiedBy": "modificado por", "category": "categoria", "contentStatus": "status", "Company": "empresa",
                   "Manager": "gestor", "HyperlinkBase": "base de links", "Template": "modelo"}
        for parte in sorted(n for n in self.nomes if n.startswith("docprops/") and n.endswith(".xml")):
            raiz = self.xml(parte)
            for e in raiz.iterchildren(etree.Element) if raiz is not None else ():
                nome = _nome(e)
                if parte == "docprops/app.xml" and nome not in rotulos:
                    continue                                       # contagens, lista de títulos e versão do programa
                if nome not in ("created", "modified", "lastPrinted", "revision"):
                    self.saida.a_parte(" ".join(x for x in e.itertext() if not x.isspace()), "metadado",
                                       local=e.get("name") or rotulos.get(nome, nome))

    def demais_partes(self, base: _Ctx) -> None:
        """Tudo o que está no pacote e nada acima leu: macro e objeto são avisados, o resto é lido como texto guardado no arquivo."""
        enderecos: set[str] = set()
        for parte in sorted(self.nomes):
            if parte.endswith(".rels"):
                raiz = self.xml(parte)
                for e in raiz if raiz is not None else ():
                    alvo = e.get("Target") or ""
                    if (e.get("TargetMode") or "").lower() == "external" and alvo not in enderecos:
                        enderecos.add(alvo)
                        self.saida.a_parte(alvo, "link")
                continue
            if parte in self.lidas or parte == "[content_types].xml" or _SEM_TEXTO.search(parte):
                continue
            fora = _copia(base, camada="estrutura", local=parte, motivos=frozenset({"fora_do_texto"}), fundo=INCERTO)
            if "vbaproject" in parte:
                self.saida.nao_lido("macro_nao_lida", "as macros do documento não foram lidas")
            elif "/embeddings/" in parte:
                self.saida.nao_lido("objeto_incorporado", "objetos incorporados ao documento (planilhas e outros) não foram lidos")
            elif _INFRAESTRUTURA.search(parte):
                raiz = self.xml(parte)
                for e in raiz.iter() if raiz is not None else ():
                    nome = _nome(e)
                    if not nome or nome in ("t", "delText", "instrText"):
                        self.saida.a_parte(e.text or "", "estrutura", local=parte)
                    for valor in e.attrib.values():
                        if _frase(valor, 3 if nome == "lvlText" else 6):      # o texto do marcador de lista fica em atributo
                            self.saida.a_parte(valor, "estrutura", local=parte)
            elif parte.endswith((".xml", ".vml", ".svg")):
                self.parte(parte, self.xml(parte), fora)
            elif parte.endswith((".txt", ".htm", ".html", ".json", ".csv", ".md")):
                self.saida.a_parte(self.decodificado(self.bytes_de(parte)), "estrutura", local=parte)
            else:
                self.saida.nao_lido("parte_desconhecida", "partes do documento de um tipo desconhecido não foram lidas")


def _paragrafo(ppr) -> dict:
    """Recuo e espaço antes e depois (em vigésimos de ponto), entrelinha e numeração de um w:pPr, só com o que ele define."""
    d: dict = {}
    for c in ppr if ppr is not None else ():
        nome = _nome(c)
        if nome not in ("jc", "ind", "spacing", "numPr"):
            continue
        a = {chave.rpartition("}")[2]: valor for chave, valor in c.attrib.items()}
        if nome == "jc" and a.get("val"):
            d["alinhamento"] = a["val"]
        elif nome == "ind":
            for chave, nomes in (("esq", ("left", "start")), ("dir", ("right", "end")), ("primeira", ("hanging", "firstLine"))):
                for qual in nomes:
                    if (v := _num(a.get(qual))) is not None:
                        d[chave] = -v if qual == "hanging" else v
                        break
        elif nome == "spacing":
            for chave, qual in (("antes", "before"), ("depois", "after")):
                if (v := _num(a.get(qual))) is not None:
                    d[chave] = v
            if (v := _num(a.get("line"))) is not None:
                d["linha"], d["regra"] = v, a.get("lineRule") or "auto"
        elif nome == "numPr":
            d["lista"] = _attr(_filho(c, "numId"), "val") != "0"                    # 0 tira a numeração que o estilo dava
    return d


def _estilo_vml(e) -> dict[str, str]:
    pares = (p.partition(":") for p in (e.get("style") or "").lower().split(";"))
    return {k.strip(): v.strip() for k, _, v in pares}


def _pontos(valor: str | None) -> float | None:
    """Medida do VML com unidade. Sem unidade é coordenada dentro de um grupo, que não diz onde a forma fica na página."""
    m = re.fullmatch(r"(-?\d{0,9}\.?\d{1,9})(pt|in|cm|mm|px)?", valor or "")
    if not m or (not m[2] and float(m[1])):
        return None
    return float(m[1]) * {"pt": 1, "in": 72, "cm": 28.35, "mm": 2.835, "px": 0.75, None: 1}[m[2]]


_DOCX_INVALIDO = "O conteúdo do arquivo não é um .docx válido. Abra no Word, salve de novo e envie."


def _docx(dados: bytes, leitura: Leitura) -> Leitura:
    saida = _Saida(leitura)
    try:
        with office.abrir_pacote("docx", dados, office.max_expandido(len(dados))) as z:
            word = _Word(z, saida)
            word.ler()
            imagens = any(_SEM_TEXTO.search(n) and "/media/" in n for n in word.nomes)
    except office.OfficeInvalido as ex:
        if "senha" in str(ex):
            raise ErroVerificacao("arquivo_protegido", "O documento está protegido por senha. Retire a senha no Word e envie de novo.") from None
        if "limite" in str(ex) or "demais" in str(ex):
            raise _grande() from None
        raise ErroVerificacao("arquivo_invalido", _DOCX_INVALIDO) from None
    saida.acabar()
    if imagens and not any(t.camada in ("corpo", "cabecalho", "rodape", "nota") and t.texto.strip() for t in leitura.trechos):
        saida.nao_lido("so_imagem", "o documento não tem texto, só imagens, que não foram lidas")
    return leitura


# ------------------------------------------------------------------ HTML: marcas
_MARCA_SIMPLES = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9]*)>")          # sem atributos: quase todas
_NOME_DE_MARCA = re.compile(r"[A-Za-z][^\t\n\f\r />]*")
_ATRIBUTO = re.compile(r"""[\t\n\f\r /]*(?:([^\t\n\f\r />][^\t\n\f\r />=]*)(?:[\t\n\f\r ]*=[\t\n\f\r ]*"""
                       r"""("[^"]*"|'[^']*'|[^\t\n\f\r >"'][^\t\n\f\r >]*|(?=["'])))?)?""")
_FIM_DE_COMENTARIO = re.compile(r"--!?>")
_CRUS = {n: re.compile(rf"</{n}(?=[\t\n\f\r />])", re.I) for n in ("script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes")}
_VAZIOS = frozenset("area base br col embed hr img input keygen link meta param source track wbr".split())
_BLOCOS = frozenset("address article aside blockquote body caption center dd details dialog div dl dt fieldset figcaption figure footer form h1 h2 h3 h4 "
                    "h5 h6 head header hr html li main menu nav ol p pre section summary table tbody td tfoot th thead tr ul template noscript".split())
_ELEMENTOS = _BLOCOS | _VAZIOS | frozenset(_CRUS) | frozenset(
    "a abbr acronym applet audio b bdi bdo big blink button canvas cite code data datalist del dfn dir em font frame frameset i ins kbd label legend "
    "map mark marquee meter nobr object optgroup option output picture plaintext progress q rp rt ruby s samp select slot small span strike strong "
    "sub sup svg text tspan textarea time tt u var video math".split())
_FECHA_P = frozenset("address article aside blockquote details dialog div dl fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr "
                     "main menu nav ol p pre section table ul li dt dd".split())
_LIMITE_P = frozenset("table td th caption button template object".split())
_FECHAM = {"li": ({"li"}, {"ul", "ol", "menu"}), "dt": ({"dt", "dd"}, {"dl"}), "dd": ({"dt", "dd"}, {"dl"}), "tr": ({"tr"}, {"table"}),
           "td": ({"td", "th"}, {"tr", "table"}), "th": ({"td", "th"}, {"tr", "table"}), "tbody": ({"thead", "tbody"}, {"table"}),
           "tfoot": ({"thead", "tbody"}, {"table"}), "option": ({"option"}, {"select", "optgroup"})}
# O que num script ou num estilo não faz parte de uma frase: entre dois desses, quatro palavras ou mais são texto escrito.
_SINAIS_DE_CODIGO = re.compile(r"[^\w \t,;:.!?'’()%ºª/-]+")


def _desfazer(texto: str) -> str:
    if "&" not in texto:
        return texto
    try:
        return unescape(texto)
    except ValueError:                                   # referência com milhares de algarismos
        return unescape(re.sub(r"&#\d{8,}", "\ufffd", texto))


def _marcas(s: str, conhecidas: frozenset | None):
    """("texto", t), ("abre", nome, [(atributo, valor)], fechada em si), ("fecha", nome), ("comentario", t), ("cru", nome, t) e ("resto", t) para a marca
    que ficou aberta. Tempo linear; nada é descartado. Com `conhecidas` (Markdown), "<" seguido de outro nome é texto."""
    pos, n = 0, len(s)
    while pos < n:
        i = s.find("<", pos)
        if i < 0:
            yield "texto", s[pos:]
            return
        if i > pos:
            yield "texto", s[pos:i]
        if simples := _MARCA_SIMPLES.match(s, i):
            marca = simples[2].lower()
            if (conhecidas is None or marca in conhecidas) and (simples[1] or marca not in _CRUS and marca != "plaintext"):
                yield ("fecha", marca) if simples[1] else ("abre", marca, [], False)
                pos = simples.end()
                continue
        c = s[i + 1:i + 2]
        if s.startswith("<!--", i):
            if s.startswith((">", "->"), i + 4):
                pos = s.index(">", i + 4) + 1
                continue
            fim = _FIM_DE_COMENTARIO.search(s, i + 4)
            yield "comentario", s[i + 4:fim.start() if fim else n]
            pos = fim.end() if fim else n
            continue
        fecha = c == "/"
        nome = _NOME_DE_MARCA.match(s, i + 1 + fecha)
        if c in ("!", "?") or (fecha and not nome):
            j = s.find(">", i + 2)
            corpo = s[i + 2:j if j >= 0 else n]
            if corpo.startswith("[CDATA["):
                corpo = corpo[7:].removesuffix("]]")
            if not corpo[:8].lower().startswith("doctype"):
                yield "comentario", corpo
            pos = j + 1 if j >= 0 else n
            continue
        marca = nome[0].lower() if nome else ""
        if not marca or (conhecidas is not None and marca not in conhecidas):
            yield "texto", "<"
            pos = i + 1
            continue
        atributos, p, quebrada = [], nome.end(), False
        while p < n and s[p] != ">":
            m = _ATRIBUTO.match(s, p)
            if m[2] == "" or m.end() == p:
                quebrada = True
                break
            if m[1]:
                valor = m[2] or ""
                if valor[:1] in ("\"", "'"):
                    valor = valor[1:-1]
                atributos.append((m[1].lower(), _desfazer(valor)))
                if len(atributos) > MAX_MARCAS // 4:
                    raise _demais()
            p = m.end()
        if quebrada or p >= n:
            yield "resto", s[i:]
            return
        pos = p + 1
        if fecha:
            yield "fecha", marca
            continue
        yield "abre", marca, atributos, s[p - 1] == "/"
        if marca == "plaintext":
            yield "cru", marca, s[pos:]
            return
        if marca in _CRUS:
            fim = _CRUS[marca].search(s, pos)
            yield "cru", marca, s[pos:fim.start() if fim else n]
            pos = fim.start() if fim else n


# ------------------------------------------------------------------ HTML: estilo
_CORES = dict(zip(*[iter("""
aliceblue f0f8ff antiquewhite faebd7 aqua 00ffff aquamarine 7fffd4 azure f0ffff beige f5f5dc bisque ffe4c4 black 000000 blanchedalmond ffebcd
blue 0000ff blueviolet 8a2be2 brown a52a2a burlywood deb887 cadetblue 5f9ea0 chartreuse 7fff00 chocolate d2691e coral ff7f50 cornflowerblue 6495ed
cornsilk fff8dc crimson dc143c cyan 00ffff darkblue 00008b darkcyan 008b8b darkgoldenrod b8860b darkgray a9a9a9 darkgreen 006400 darkgrey a9a9a9
darkkhaki bdb76b darkmagenta 8b008b darkolivegreen 556b2f darkorange ff8c00 darkorchid 9932cc darkred 8b0000 darksalmon e9967a darkseagreen 8fbc8f
darkslateblue 483d8b darkslategray 2f4f4f darkslategrey 2f4f4f darkturquoise 00ced1 darkviolet 9400d3 deeppink ff1493 deepskyblue 00bfff
dimgray 696969 dimgrey 696969 dodgerblue 1e90ff firebrick b22222 floralwhite fffaf0 forestgreen 228b22 fuchsia ff00ff gainsboro dcdcdc
ghostwhite f8f8ff gold ffd700 goldenrod daa520 gray 808080 green 008000 greenyellow adff2f grey 808080 honeydew f0fff0 hotpink ff69b4
indianred cd5c5c indigo 4b0082 ivory fffff0 khaki f0e68c lavender e6e6fa lavenderblush fff0f5 lawngreen 7cfc00 lemonchiffon fffacd
lightblue add8e6 lightcoral f08080 lightcyan e0ffff lightgoldenrodyellow fafad2 lightgray d3d3d3 lightgreen 90ee90 lightgrey d3d3d3
lightpink ffb6c1 lightsalmon ffa07a lightseagreen 20b2aa lightskyblue 87cefa lightslategray 778899 lightslategrey 778899 lightsteelblue b0c4de
lightyellow ffffe0 lime 00ff00 limegreen 32cd32 linen faf0e6 magenta ff00ff maroon 800000 mediumaquamarine 66cdaa mediumblue 0000cd
mediumorchid ba55d3 mediumpurple 9370db mediumseagreen 3cb371 mediumslateblue 7b68ee mediumspringgreen 00fa9a mediumturquoise 48d1cc
mediumvioletred c71585 midnightblue 191970 mintcream f5fffa mistyrose ffe4e1 moccasin ffe4b5 navajowhite ffdead navy 000080 oldlace fdf5e6
olive 808000 olivedrab 6b8e23 orange ffa500 orangered ff4500 orchid da70d6 palegoldenrod eee8aa palegreen 98fb98 paleturquoise afeeee
palevioletred db7093 papayawhip ffefd5 peachpuff ffdab9 peru cd853f pink ffc0cb plum dda0dd powderblue b0e0e6 purple 800080 rebeccapurple 663399
red ff0000 rosybrown bc8f8f royalblue 4169e1 saddlebrown 8b4513 salmon fa8072 sandybrown f4a460 seagreen 2e8b57 seashell fff5ee sienna a0522d
silver c0c0c0 skyblue 87ceeb slateblue 6a5acd slategray 708090 slategrey 708090 snow fffafa springgreen 00ff7f steelblue 4682b4 tan d2b48c
teal 008080 thistle d8bfd8 tomato ff6347 turquoise 40e0d0 violet ee82ee wheat f5deb3 white ffffff whitesmoke f5f5f5 yellow ffff00
yellowgreen 9acd32
canvas ffffff canvastext 000000 field ffffff fieldtext 000000 buttonface efefef buttontext 000000 buttonborder 000000 linktext 0000ee
visitedtext 551a8b activetext ff0000 highlight 3367d1 highlighttext ffffff selecteditem 3367d1 selecteditemtext ffffff mark ffff00
marktext 000000 graytext 808080 accentcolor 0075ff accentcolortext ffffff window ffffff windowtext 000000""".split())] * 2))
_PARENTESES = r"\([^()\"']*+\)"
for _ in range(7):                                                   # até 8 parênteses um dentro do outro
    _PARENTESES = rf"\((?:[^()\"']|\"[^\"]*\"|'[^']*'|{_PARENTESES})*+\)"
_PEDACOS = re.compile(rf"(?:[^\s,/()]|{_PARENTESES})++")             # os valores separados por espaço, vírgula ou barra
_CAMADAS = re.compile(rf"(?:[^,()]|{_PARENTESES})++")
_FUNCAO = re.compile(r"([a-z-]+)\((.*)\)", re.S)
_VAR = re.compile(rf"(?<![\w-])var\(\s*(--[^\s,()]+)\s*(?:,((?:[^()]|{_PARENTESES})*+))?\)")
_SEM_CONTA = "var(--)"                                               # o valor de uma variável que passou do limite: não se sabe qual é
_FICHA_DE_CONTA = re.compile(r"\s*(?:(\d{0,12}\.?\d{1,12})(%|[a-z]*)|([a-z-]*)\(|([-+*/(),]))")
_MEDIDA = re.compile(r"([-+]?\d{0,9}\.?\d{1,9})([a-z]{0,4}|%)")
_TAMANHOS = {"xx-small": 9, "x-small": 10, "small": 13, "medium": 16, "initial": 16, "large": 18, "x-large": 24, "xx-large": 32, "xxx-large": 48}
_NADA_A_PINTAR = frozenset("none repeat no-repeat repeat-x repeat-y space round scroll fixed local top bottom left right center cover contain auto "
                           "border-box padding-box content-box text inherit initial unset revert revert-layer".split())
_DISPLAY = frozenset("none block inline flow flow-root inline-block flex inline-flex grid inline-grid list-item contents ruby math run-in table "
                     "inline-table table-row table-cell table-column table-caption table-row-group table-header-group table-footer-group "
                     "table-column-group ruby-base ruby-text -webkit-box -webkit-inline-box -webkit-flex -webkit-inline-flex".split())
_DO_CSS = frozenset("inherit initial unset revert revert-layer".split())
_DE_COR = frozenset("color background-color fill -webkit-text-fill-color".split())
_DE_MEDIDA = frozenset(
    "font-size text-indent left top right bottom width height".split()
    + [f"{m}-{lado}" for m in ("min", "max") for lado in ("width", "height")]
    + [f"{m}-{lado}" for m in ("margin", "padding") for lado in ("top", "right", "bottom", "left")])
# O que de uma regra muda o que se vê; o resto nem é guardado.
_PROPRIEDADES = _DE_COR | _DE_MEDIDA | frozenset(
    "display visibility opacity filter background background-image background-clip -webkit-background-clip font text-align position overflow-x "
    "overflow-y clip clip-path transform translate scale content-visibility flex flex-grow flex-direction animation animation-name "
    "animation-fill-mode animation-iteration-count animation-direction".split())
_SEM_FIM = frozenset("infinite reverse alternate alternate-reverse".split())             # a animação não para no último quadro
_DE_FUNDO = frozenset(("background", "background-color", "background-image", "background-clip", "-webkit-background-clip"))
_DE_TINTA = _DE_COR | _DE_FUNDO
_DE_CORTE = frozenset(("clip", "clip-path", "overflow-x", "overflow-y"))
_DE_LUGAR = frozenset(("left", "top", "right", "bottom", "margin-left", "margin-top", "transform", "translate"))
_LADOS = ("top", "right", "bottom", "left")
_LOGICAS = {f"{m}{eixo}": tuple(p + lado for lado in lados)                             # margin-inline e os outros nomes que seguem a escrita
            for m, p in (("margin-", "margin-"), ("padding-", "padding-"), ("inset-", ""))
            for eixo, lados in (("inline", ("left", "right")), ("block", ("top", "bottom")), ("inline-start", ("left",)), ("inline-end", ("right",)),
                                ("block-start", ("top",)), ("block-end", ("bottom",)))}
_LOGICAS |= {p + lado: (p + medida,) for p in ("", "min-", "max-") for lado, medida in (("inline-size", "width"), ("block-size", "height"))}
_LIDAS = _PROPRIEDADES | _LOGICAS.keys() | {"margin", "padding", "inset", "overflow"}
_DO_ATALHO = "do atalho"         # a cor e a imagem vieram de "background", ou o tamanho veio de "font", e ainda não foram separados
_ESTREITO = "estreito"           # regra para quando falta espaço: pode mostrar o que outra esconde, e esconder assim é comum e não se avisa
_LONGE = 900                     # pixels para fora a partir dos quais um bloco sai de uma tela de mesa
_LONGE_TRANSLADO = 8000          # os carrosséis deslocam a fila com translate; esconder se faz com -9999px
_DICAS = (("bgcolor", "background-color", None), ("color", "color", "font"), ("text", "color", "body"), ("fill", "fill", "svg"))      # e em que elemento
_FIGURAS = frozenset("rect circle ellipse path polygon image use foreignobject".split())
_IMAGENS = ("img", "picture", "video", "canvas", "svg", "iframe")
_DE_TABELA = {"table": "table", "tr": "table-row", "td": "table-cell", "th": "table-cell"} | dict.fromkeys(("tbody", "thead", "tfoot"), "table-row-group")
_NUNCA_NA_TELA = ("template", "noscript", "iframe", "noembed", "noframes")


def _conta(texto: str, unidades: dict) -> float | None:
    """O valor de um número, ou de calc(), min(), max() e clamp(), com o que vale cada unidade; None para o que não se calcula."""
    if m := _MEDIDA.fullmatch(texto):
        return float(m[1]) * unidades[m[2]] if m[2] in unidades else None
    if "(" not in texto or len(texto) > 200:
        return None
    fichas, pos = [], 0
    while m := _FICHA_DE_CONTA.match(texto, pos):
        fichas.append(m.groups())
        pos = m.end()
    if texto[pos:].strip():
        return None
    fichas.reverse()

    def sinal(quais: str) -> str | None:
        return fichas.pop()[3] if fichas and fichas[-1][3] and fichas[-1][3] in quais else None

    def soma() -> float:
        total = produto()
        while s := sinal("+-"):
            total += produto() if s == "+" else -produto()
        return total

    def produto() -> float:
        total = fator()
        while s := sinal("*/"):
            total = total * fator() if s == "*" else total / fator()
        return total

    def fator() -> float:
        numero, unidade, funcao, outro = fichas.pop()
        if numero:
            return float(numero) * unidades[unidade]
        if outro and outro in "+-":
            return fator() if outro == "+" else -fator()
        partes = [soma()]
        while sinal(","):
            partes.append(soma())
        if fichas.pop()[3] != ")":
            raise ValueError
        if funcao == "clamp":
            return max(partes[0], min(partes[1], partes[2]))
        return {"": sum, "calc": sum, "min": min, "max": max}[funcao](partes)

    try:
        total = soma()
    except (IndexError, KeyError, ValueError, ZeroDivisionError):
        return None
    return total if not fichas and isfinite(total) else None


def _pixels(valor: str | None, base: float = 16.0) -> float | None:
    if not valor:
        return None
    return _conta(valor, {"px": 1, "pt": 4 / 3, "pc": 16, "cm": 37.8, "mm": 3.78, "in": 96, "em": base, "rem": 16, "ex": base / 2, "ch": base / 2,
                          "%": base / 100, "vw": 12.8, "vh": 8, "vmin": 8, "vmax": 12.8, "": 1})


_CEM, _GRAUS = {"": 1, "%": 1}, {"": 1, "deg": 1, "grad": 0.9, "rad": 57.2958, "turn": 360}
_UM, _DEZ_AVOS = {"": 1, "%": 0.01}, {"": 1, "%": 0.004}
_CANAIS = {"rgb": ({"": 1, "%": 2.55},) * 3, "hsl": (_GRAUS, _CEM, _CEM), "hwb": (_GRAUS, _CEM, _CEM), "lab": (_CEM, {"": 1, "%": 1.25}, {"": 1, "%": 1.25}),
           "lch": (_CEM, {"": 1, "%": 1.5}, _GRAUS), "oklab": (_UM, _DEZ_AVOS, _DEZ_AVOS), "oklch": (_UM, _DEZ_AVOS, _GRAUS), "color": (_UM,) * 3}


def _da_luz(*linear: float) -> tuple:
    """Os três canais em luz linear como cor da tela."""
    linear = [max(0.0, min(1.0, c)) for c in linear]
    return tuple(round(255 * (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055)) for c in linear)


def _converter(espaco: str, a: float, b: float, c: float) -> tuple:
    if espaco == "rgb":
        return tuple(round(max(0, min(255, x))) for x in (a, b, c))
    if espaco in ("hsl", "hwb"):
        b, c = (max(0, min(1, x / 100)) for x in (b, c))
        if espaco == "hsl":
            return tuple(round(x * 255) for x in colorsys.hls_to_rgb(a / 360 % 1, c, b))
        if b + c > 1:
            b, c = b / (b + c), c / (b + c)
        return tuple(round(255 * (x * (1 - b - c) + b)) for x in colorsys.hsv_to_rgb(a / 360 % 1, 1, 1))
    if espaco in ("lch", "oklch"):
        b, c = b * cos(radians(c)), b * sin(radians(c))
    if espaco in ("oklab", "oklch"):
        l, m, s = (x ** 3 for x in (a + 0.3963 * b + 0.2158 * c, a - 0.1056 * b - 0.0639 * c, a - 0.0895 * b - 1.2915 * c))
        return _da_luz(4.0767 * l - 3.3077 * m + 0.2310 * s, -1.2685 * l + 2.6098 * m - 0.3413 * s, -0.0042 * l - 0.7034 * m + 1.7076 * s)
    fy = (a + 16) / 116
    x, y, z = (branco * (f ** 3 if f > 6 / 29 else (116 * f - 16) * 27 / 24389) for branco, f in ((0.9642, fy + b / 500), (1, fy), (0.8252, fy - c / 200)))
    return _da_luz(3.1341 * x - 1.6174 * y - 0.4907 * z, -0.9788 * x + 1.9163 * y + 0.0334 * z, 0.0720 * x - 0.2290 * y + 1.4054 * z)


@lru_cache(4096)
def _cor_css(valor: str) -> tuple[tuple, float] | str | None:
    """(rgb, opacidade) de uma cor do CSS; INCERTO se é cor e não se calcula; None se não é cor nenhuma."""
    v = valor.strip().lower()
    if v in _CORES:
        return _hexa(_CORES[v]), 1.0
    if v == "transparent":
        return BRANCO, 0.0
    if v.startswith("#"):
        h = v[1:]
        if not re.fullmatch(r"[0-9a-f]{3,8}", h) or len(h) in (5, 7):
            return None
        h = "".join(c * 2 for c in h) if len(h) < 6 else h
        return _hexa(h[:6]), int(h[6:] or "ff", 16) / 255
    if not (m := _FUNCAO.fullmatch(v)) or len(v) > 500:
        return None
    nome, partes = m[1], _PEDACOS.findall(m[2])
    if nome in ("color-mix", "light-dark"):
        return _misturar(m[2]) if nome == "color-mix" else _cor_css(_CAMADAS.findall(m[2])[0]) if partes else None
    if nome in ("contrast-color", "device-cmyk", "color-contrast"):
        return INCERTO
    nome = {"rgba": "rgb", "hsla": "hsl"}.get(nome, nome)
    if nome not in _CANAIS:
        return None
    if partes[:1] == ["from"]:                       # cor tirada de outra: só se conhece quando os três canais passam sem mudar
        base = _cor_css(partes[1]) if len(partes) > 4 else None
        if not isinstance(base, tuple) or nome == "color" or "".join(partes[2:5]) != nome.removeprefix("ok"):
            return INCERTO
        alfa = _conta(partes[5], _UM) if len(partes) > 5 else base[1]
        return INCERTO if alfa is None else (base[0], max(0.0, min(1.0, alfa)))
    espaco = partes.pop(0) if nome == "color" and partes else ""
    if len(partes) not in (3, 4):
        return None
    numeros = [0.0 if p == "none" else _conta(p, u) for p, u in zip(partes, (*_CANAIS[nome], _UM))]
    if None in numeros:
        return INCERTO if "(" in m[2] else None
    numeros = [max(-1e4, min(1e4, n)) for n in numeros]      # um canal enorme estoura a conta do cubo
    alfa = max(0.0, min(1.0, numeros[3])) if len(numeros) > 3 else 1.0
    if nome != "color":
        return _converter(nome, *numeros[:3]), alfa
    if espaco == "srgb-linear":
        return _da_luz(*numeros[:3]), alfa
    if espaco in ("srgb", "display-p3", "a98-rgb", "prophoto-rgb", "rec2020"):         # os espaços mais largos, de perto
        return tuple(round(255 * max(0.0, min(1.0, x))) for x in numeros[:3]), alfa
    return INCERTO


def _misturar(argumentos: str) -> tuple[tuple, float] | str | None:
    """color-mix(), sempre feita em sRGB: a diferença para os outros espaços não muda se a cor é clara ou escura."""
    cores, pesos = [], []
    for parte in _CAMADAS.findall(argumentos)[1:]:
        pedacos = _PEDACOS.findall(parte)
        numeros = [n for p in pedacos if (n := _conta(p, {"%": 0.01})) is not None]
        resto = [p for p in pedacos if _conta(p, {"%": 0.01}) is None]
        cor = _cor_css(resto[0]) if len(resto) == 1 else None
        if not isinstance(cor, tuple):
            return INCERTO
        cores.append(cor)
        pesos.append(numeros[0] if numeros else None)
    if len(cores) != 2:
        return INCERTO
    a = pesos[0] if pesos[0] is not None else 1 - pesos[1] if pesos[1] is not None else 0.5
    b = pesos[1] if pesos[1] is not None else 1 - a
    if a < 0 or b < 0 or a + b <= 0:
        return None
    falta = min(1.0, a + b)
    a, b = a / (a + b) * cores[0][1], b / (a + b) * cores[1][1]
    if a + b <= 0:
        return BRANCO, 0.0
    return tuple(round((x * a + y * b) / (a + b)) for x, y in zip(cores[0][0], cores[1][0])), min(1.0, (a + b) * falta)


def _sobre(cor: tuple[tuple, float], fundo):
    """A cor que se vê: a do topo misturada com o que está atrás."""
    if cor[1] >= 0.95:
        return cor[0]
    if cor[1] <= 0.05:
        return fundo
    if isinstance(fundo, str):
        return INCERTO
    return tuple(round(c * cor[1] + b * (1 - cor[1])) for c, b in zip(cor[0], fundo or BRANCO))


def _cores_do_degrade(imagem: str) -> list:
    """As cores de um degradê; vazia se é uma foto ou se alguma não se conhece."""
    if not (m := _FUNCAO.fullmatch(imagem)) or not m[1].endswith("gradient") or "var(" in imagem:
        return []
    cores = [cor for p in _PEDACOS.findall(m[2]) if (cor := _cor_css(p)) is not None]
    return [] if INCERTO in cores else cores


def _atras_da_imagem(imagem: str, fundo):
    """O fundo que uma imagem faz. Do degradê basta saber se é todo de uma cor, ou todo escuro o bastante para a letra branca."""
    cores = _cores_do_degrade(imagem)
    if not cores:
        return INCERTO
    vistas = [_sobre(cor, BRANCO if isinstance(fundo, str) else fundo) or BRANCO for cor in cores]      # sobre branco é o pior caso
    if not isinstance(fundo, str) and all(_contraste(v, vistas[0]) < 1.1 for v in vistas):
        return vistas[0]
    return ESCURO if all(_contraste(BRANCO, v) >= 1.6 for v in vistas) else INCERTO


@lru_cache(4096)
def _partes_do_fundo(atalho: str, cor: str, imagem: str) -> tuple[str, str, bool]:
    """(cor, primeira imagem, se pinta só a letra), tirando de "background" o que não foi dito à parte."""
    camadas = _CAMADAS.findall(atalho)
    if cor == _DO_ATALHO:
        cor = next((p for p in _PEDACOS.findall(camadas[-1]) if _cor_css(p) is not None or p in ("currentcolor", _SEM_CONTA)), "") if camadas else ""
    imagens = camadas if imagem == _DO_ATALHO else _CAMADAS.findall(imagem)
    imagem = next((p for c in imagens for p in _PEDACOS.findall(c) if re.match(r"[a-z-]*(?:url|gradient|image|image-set|element|paint)\(", p)), "")
    return cor, imagem, bool(camadas) and "text" in camadas[-1].split()


def _cobre_o_pai(css: dict) -> bool:
    """O elemento é posto sobre o bloco em que está, do tamanho dele (o jeito comum de pintar um fundo por um irmão)."""
    zeros = ("0", "0px")
    return (css.get("position") in ("absolute", "fixed") and css.get("top") in zeros and css.get("left") in zeros
            and (css.get("right") in zeros and css.get("bottom") in zeros or css.get("width") == "100%" and css.get("height") == "100%"))


# ---------------- folha
_FICHA_CSS = re.compile(r"""\{(?:[^{}"'/\\()\[\]]|/(?!\*)|\([^{}"'\\()\[\];]*\))*+\}|/\*.*?(?:\*/|\Z)"""
                        r"""|(?<![\w-])url\(\s*+(?:"(?:[^"\\]|\\.)*+"|'(?:[^'\\]|\\.)*+'|(?:[^"'()\\\s]|\\.|\s(?=\s*+\)))*+)\s*+\)"""
                        r"""|"(?:[^"\\\n]|\\.)*+"?|'(?:[^'\\\n]|\\.)*+'?|\\.|[{}();\[\]]""", re.S | re.I)
_FECHO = {"(": ")", "[": "]", "{": "}"}


def _blocos_css(css: str) -> list:
    """A folha em blocos: (cabeça, itens de dentro), e (texto, None) para declaração ou instrução solta. Uma passada só, com as regras do CSS:
    comentário, cadeia entre aspas e url() não abrem nem fecham nada."""
    raiz: list = []
    itens, texto, fora, abertos, pos = raiz, [], [], [], 0

    def soltar(corpo: list | None) -> None:
        nonlocal texto
        if cabeca := "".join(texto).strip():
            itens.append((cabeca, corpo))
        elif corpo is not None:
            itens.append(("", corpo))
        texto = []

    for m in _FICHA_CSS.finditer(css):
        ficha = m[0]
        texto.append(css[pos:m.start()])
        pos = m.end()
        if ficha.startswith("/*"):
            texto.append("/**/")
        elif ficha[0] == "{" and len(ficha) > 1 and not abertos:           # um bloco só de declarações, de uma vez: é quase toda a folha
            soltar([(d, None) for d in map(str.strip, ficha[1:-1].split(";")) if d])
        elif len(ficha) > 1:
            if ficha[:3].lower() == "url":                   # o endereço não interessa, e pode ser enorme
                ficha = "url(data:)" if re.match(r"url\(\s*[\"']?data:text/css", ficha[:60], re.I) else "url()"
            texto.append(ficha)
        elif abertos:                                        # dentro de () ou [] tudo é texto, até fechar
            texto.append(ficha)
            if ficha in _FECHO:
                abertos.append(_FECHO[ficha])
            elif ficha == abertos[-1]:
                abertos.pop()
        elif ficha in "([":
            texto.append(ficha)
            abertos.append(_FECHO[ficha])
        elif ficha == "{":
            corpo: list = []
            soltar(corpo)
            fora.append(itens)
            itens = corpo
        elif ficha == ";" or ficha == "}" and fora:
            soltar(None)
            itens = fora.pop() if ficha == "}" else itens
        else:
            texto.append(ficha)
    texto.append(css[pos:])
    soltar(None)
    return raiz


def _sem_escape(nome: str) -> str:
    if "\\" not in nome:
        return nome
    return re.sub(r"\\([0-9a-fA-F]{1,6})\s?|\\(.)", lambda m: chr(min(int(m[1], 16), 0x10FFFF)) if m[1] else m[2], nome, flags=re.S)


@lru_cache(4096)
def _vale(prop: str, valor: str) -> bool:
    """O navegador ignora a declaração cujo valor não existe, e fica com a anterior."""
    if "var(" in valor or valor in _DO_CSS:
        return True
    if prop in _DE_COR:
        return _cor_css(valor) is not None or valor == "currentcolor" or prop == "fill" and (valor == "none" or valor.startswith("url("))
    if prop in _DE_MEDIDA:
        return valor in _TAMANHOS or re.fullmatch(
            r"[-+]?[\d.]+(?:[a-z]*|%)|auto|none|normal|smaller|larger|[a-z-]*(?:content|available)|[a-z-]+\(.*\)", valor) is not None
    if prop == "display":
        return all(p in _DISPLAY for p in valor.split())
    if prop == "visibility":
        return valor in ("visible", "hidden", "collapse")
    if prop == "opacity":
        return _conta(valor, _UM) is not None
    if prop == "background":
        return not any(re.fullmatch(r"#.*|-(?:moz|o|ms)-.*|[a-z-]+", p) and p not in _NADA_A_PINTAR and p != "currentcolor" and _cor_css(p) is None
                       for p in _PEDACOS.findall(valor))
    return True


def _declaracoes(itens: list) -> dict[str, tuple[str, bool]]:
    saida: dict[str, tuple[str, bool]] = {}
    for item in itens:
        prop, dois_pontos, valor = item.partition(":")
        prop = _sem_escape(prop.replace("/**/", " ").strip()).lower() if "/" in prop or "\\" in prop else prop.strip().lower()
        propria = prop.startswith("--")
        if not dois_pontos or not (propria or prop in _LIDAS):
            continue
        valor = valor.replace("/**/", " ")
        if "\\" in valor:
            if re.search(r"\\[09]\s*$", valor):              # truque para o Internet Explorer
                continue
            valor = _sem_escape(valor)
        valor, exclamacao, resto = " ".join(valor.lower().split()).partition("!")
        valor, importante = valor.strip(), bool(exclamacao)
        if len(valor) > 200 and "url(" in valor:                # o endereço não interessa, e pode ser enorme
            valor = re.sub(r"url\([^()\"']*\)", "url()", valor)
        if importante and resto.strip() != "important" or not valor and not propria:
            continue
        if prop in ("margin", "padding", "inset"):
            lados = _PEDACOS.findall(valor)
            if not 0 < len(lados) <= 4:
                continue
            cima, direita, embaixo, esquerda = (lados[i] if i < len(lados) else lados[max(0, i - 2)] if len(lados) > 1 else lados[0] for i in range(4))
            pares = zip((f"{prop}-{lado}".removeprefix("inset-") for lado in _LADOS), (cima, direita, embaixo, esquerda))
        elif prop in _LOGICAS:
            pares = zip(_LOGICAS[prop], _PEDACOS.findall(valor) * 2)
        elif prop == "overflow":
            pares = zip(("overflow-x", "overflow-y"), valor.split() * 2)
        elif prop == "background":
            pares = ((prop, valor), ("background-color", _DO_ATALHO), ("background-image", _DO_ATALHO))
        elif prop == "font":
            pares = ((prop, valor), ("font-size", _DO_ATALHO))
        else:
            pares = ((prop, valor),)
        if prop in _PROPRIEDADES and not _vale(prop, valor):
            continue
        for nome, v in pares:
            if (importante or not saida.get(nome, ("", False))[1]) and (nome == prop or v == _DO_ATALHO or _vale(nome, v)):
                saida[nome] = (v, importante)
    return saida


def _condicao(parte: str, largura: int = 1280) -> bool | None:
    """Uma condição de @media numa tela de mesa (1280 × 800 px, tema claro); None quando não se sabe."""
    if parte in ("", "all", "screen"):
        return True
    if parte in ("print", "speech", "tty", "tv", "projection", "handheld", "braille", "embossed", "aural"):
        return False
    tela = {"width": largura, "height": 800}
    medida = r"([\d.]{1,12})(px|em|rem)?"
    if m := re.fullmatch(rf"\(\s*(min-|max-)?(?:device-)?(width|height)\s*:\s*{medida}\s*\)", parte):
        valor = (_num(m[3]) or 0) * (16 if m[4] in ("em", "rem") else 1)
        return tela[m[2]] >= valor if m[1] == "min-" else tela[m[2]] <= valor if m[1] == "max-" else tela[m[2]] == valor
    if m := re.fullmatch(rf"\(\s*(?:{medida}\s*(<=?|>=?)\s*)?(width|height)\s*(?:(<=?|>=?)\s*{medida})?\s*\)", parte):
        vale = True
        for numero, unidade, sinal, ao_contrario in ((m[1], m[2], m[3], True), (m[6], m[7], m[5], False)):
            if sinal:
                valor = (_num(numero) or 0) * (16 if unidade in ("em", "rem") else 1)
                a, b = (valor, tela[m[4]]) if ao_contrario else (tela[m[4]], valor)
                vale = vale and {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[sinal]
        return vale
    if m := re.fullmatch(r"\(\s*(?:-webkit-)?(?:min-)?(?:device-pixel-ratio|resolution)\s*:\s*([\d.]{1,12})(dppx|dpi|x)?\s*\)", parte):
        return (_num(m[1]) or 0) <= (96 if m[2] == "dpi" else 1)
    chave, _, valor = parte.strip("() ").partition(":")
    comum = {"prefers-color-scheme": "light", "prefers-reduced-motion": "no-preference", "prefers-contrast": "no-preference",
             "orientation": "landscape", "hover": "hover", "any-hover": "hover", "pointer": "fine", "any-pointer": "fine", "forced-colors": "none"}
    return valor.strip() == comum[chave.strip()] if chave.strip() in comum else None


def _midia(consulta: str) -> bool | None:
    vale: bool | None = False
    for item in consulta.split(","):
        item = item.strip().removeprefix("only ").strip()
        negado = item.startswith("not ")
        partes = [_condicao(" ".join(p.split())) for p in re.split(r"\band\b", item.removeprefix("not "))]
        resultado = False if False in partes else None if None in partes else True
        if resultado is not None and resultado != negado:
            return True
        if resultado is None:
            vale = None
    return vale


def _suporte(condicao: str) -> bool | None:
    """@supports: o navegador de hoje conhece a propriedade comum; do que tem prefixo, de selector() e de "not" não se diz nada."""
    if re.search(r"\bnot\b|\w\(", condicao):
        condicao = re.sub(r"\b(?:rgba?|hsla?|var|calc|color-mix|ok(?:lch|lab)|lab|lch|color|url|min|max|clamp)\(", "(", condicao)     # valor, e não pergunta
        if re.search(r"\bnot\b|\w\(", condicao):
            return None
    partes = condicao.split(" or ") if " and " not in condicao else [condicao]
    return True if any(not re.search(r"[(:\s]-(?!-)[a-z]", p) for p in partes) else None


def _recipiente(condicao: str) -> bool | str | None:
    """@container: a largura do bloco em volta não se conhece, mas não passa da tela. False se nenhuma largura até ela serve; _ESTREITO se a tela
    inteira não serve e um bloco menor serviria; None nos outros casos."""
    m = re.fullmatch(r"(?:(?!not\b)[\w-]+\s+)?(\(.*\))", condicao)
    if not m or "," in condicao:
        return None
    limites = re.sub(r"([<>]=?\s*width)\s*(?=[<>])", r"\1) and (width ", m[1].replace("inline-size", "width"))       # "a < width < b" são dois
    falsas = [p for p in map(str.strip, re.split(r"\band\b", limites)) if "width" in p and _condicao(p) is False]
    return None if not falsas else False if any(_condicao(p, 0) is False for p in falsas) else _ESTREITO


# ---------------- seletores
_NOME_CSS = r"(?:\\[0-9a-fA-F]{1,6}\s?|\\[^\n]|[\w-])+"
_COLCHETES = r"\[(?:\"[^\"]*\"|'[^']*'|[^\]\"'])*+\]"
_PARTE_SELETOR = re.compile(rf"\s*([>+~])\s*|(\s+)|((?:\\[0-9a-fA-F]{{1,6}}\s?|\\[^\n]|{_COLCHETES}|{_PARENTESES}|[^\s>+~\\\[\]()])++)")
_TAG_CSS = re.compile(rf"(?:[\w*-]*\|)?(\*|(?![\d-]){_NOME_CSS})")
_FICHA_DE_LISTA = re.compile(r"""\\.|"[^"]*"|'[^']*'|[^\\"'()\[\],]+|.""", re.S)
_SIMPLES = re.compile(rf"#(?P<ident>{_NOME_CSS})|\.(?P<classe>{_NOME_CSS})|(?P<pais>&)"
                      rf"|\[\s*(?:[\w*]*\|)?(?P<atributo>(?:[\w:.-]|\\.)+)\s*"
                      rf"(?:(?P<op>[~|^$*]?=)\s*(?P<valor>\"[^\"]*\"|'[^']*'|[^\]\s\"']*)(?:\s+[isIS])?\s*)?\]"
                      rf"|(?P<pseudo>::?[a-zA-Z-]+)(?P<argumento>{_PARENTESES})?")
# Só valem com o mouse, o foco ou outra ação, ou só alcançam elemento vazio: não mudam o que se lê na página parada.
_ESTADOS = frozenset("hover focus focus-visible focus-within active visited before after first-line first-letter invalid valid empty user-invalid "
                     "user-valid placeholder-shown autofill indeterminate fullscreen popover-open target target-within modal playing "
                     "picture-in-picture current past future host host-context".split())
_PELO_ATRIBUTO = {"checked": ("checked", "selected"), "disabled": ("disabled",), "required": ("required",), "open": ("open",),
                  "link": ("href",), "any-link": ("href",)}
_DE_ORDEM = {"nth-child": (False, False), "nth-of-type": (True, False), "nth-last-child": (False, True), "nth-last-of-type": (True, True)}
_DE_UM = {"first-child": ("nth-child",), "last-child": ("nth-last-child",), "only-child": ("nth-child", "nth-last-child"),
          "first-of-type": ("nth-of-type",), "last-of-type": ("nth-last-of-type",), "only-of-type": ("nth-of-type", "nth-last-of-type")}


@dataclass(slots=True)
class _Composto:
    """O que um seletor pede de um elemento."""
    tag: str = ""
    ids: set = field(default_factory=set)
    classes: set = field(default_factory=set)
    condicoes: list = field(default_factory=list)      # (tipo, ...): ver _Regras.cumpre
    vago: bool = False                                 # há uma parte que o leitor não sabe conferir
    peso: tuple = (0, 0, 0)
    chaves: list | None = None                         # de _Regras.chaves


def _lista(seletores: str) -> list[str]:
    """Separa nas vírgulas fora de () e [], numa passada só: a folha vem do arquivo analisado e pode ser feita para travar."""
    itens, atual, fundura = [], [], 0
    for ficha in _FICHA_DE_LISTA.findall(seletores):
        if ficha == "," and fundura <= 0:
            itens.append("".join(atual))
            atual = []
            continue
        fundura += 1 if ficha in ("(", "[") else -1 if ficha in (")", "]") else 0
        atual.append(ficha)
    itens.append("".join(atual))
    return [s for item in itens if (s := item.strip())]


def _expandir(valor: str, achar) -> str | None:
    """Troca cada var() pelo que o arquivo define; None quando falta uma e não há alternativa: a declaração deixa de valer."""
    falta, posto = False, 0

    def trocar(m: re.Match) -> str:
        nonlocal falta, posto
        if posto > 500:                                # já passou do limite: o resto não muda nada
            return ""
        achado = achar(m[1])
        if achado is None and m[2] is not None:
            achado = _expandir(m[2], achar)
        falta = falta or achado is None
        posto += len(achado or "")
        return achado or ""

    novo = _VAR.sub(trocar, valor[:2000]).strip()
    return None if falta else novo if len(novo) <= 500 else _SEM_CONTA


class _Regras:
    """As regras de todas as folhas do arquivo: quais valem para um elemento e o que sobra delas depois das prioridades do CSS."""

    def __init__(self) -> None:
        self.indice: dict[str, list] = {}
        self.prefixos: dict[str, list] = {}        # o que vem antes de um "+" ou "~": cada elemento guarda quais casam com ele
        self.quantos_prefixos = self.quantas = self.comparacoes = 0
        self.camadas: dict[tuple, tuple] = {}
        self.quadros: dict[str, dict] = {}         # @keyframes: como a animação termina
        self.iniciais: dict[str, str] = {}         # @property
        self.perdidas: dict[int, dict] = {}        # as declarações de regras que o leitor não soube ler ou não conferiu uma a uma
        self.classes: set[str] = set()             # as que algum seletor pede: só essas interessam num elemento
        self.externa = False                       # @import: há estilo que não veio junto
        self.do_fim = False                        # há :last-child ou parecido: é preciso contar os filhos antes
        self.irmaos: list | None = None            # o pai de cada elemento na contagem prévia
        self.prontas: dict[tuple, tuple] = {}      # o estilo já calculado de um conjunto de regras
        self.filtradas: dict[tuple, list] = {}     # de _da_chave(), por chave e classes de fora
        self.dos_pais: dict[tuple, int] = {}       # se o elemento casa com o bloco de fora: num estilo aninhado se pergunta muitas vezes
        self.herdadas: tuple = ((), {})            # as últimas variáveis de fora consultadas e o que já se achou nelas: os irmãos têm as mesmas

    # ---------------- leitura
    def juntar(self, css: str) -> None:
        self._bloco(_blocos_css(css), None, (inf,), False, 0)

    def _bloco(self, itens: list, pai: _Composto | None, camada: tuple, talvez: bool | str, nivel: int) -> None:
        """`pai`: o elemento em que as declarações soltas valem, e que "&" representa."""
        if nivel > 40:
            self.perder({"display": ("none", False)})
            return
        soltas: list[str] = []
        for cabeca, corpo in itens:
            if corpo is None:
                if cabeca.startswith("@"):
                    self._instrucao(cabeca.lower(), camada)
                else:
                    soltas.append(cabeca)
                continue
            if cabeca.startswith("--"):                       # variável com chaves no valor
                continue
            self._guardar(pai, soltas, camada, talvez)
            soltas = []
            cabeca = cabeca.replace("/**/", "").replace("<!--", "").replace("-->", "").strip()
            if not cabeca.startswith("@"):
                if corpo and (seletores := self.seletores(cabeca, pai, corpo)):
                    self._bloco(corpo, _Composto(condicoes=[("pai", seletores)], peso=self._maior(seletores)), camada, talvez, nivel + 1)
                continue
            arroba, condicao = re.match(r"@([a-z-]*)\s*(.*)", cabeca.lower(), re.S).groups()
            condicao, dentro = " ".join(condicao.split()), camada
            if arroba == "media":
                vale = _midia(condicao)
            elif arroba == "supports":
                vale = _suporte(condicao)
            elif arroba == "container":
                vale = _recipiente(condicao)
            elif arroba == "layer":
                vale, dentro = True, self._camada(condicao or f"\0{len(self.camadas)}", camada)
            elif arroba == "scope":
                vale = None
            else:
                vale = False                                  # @font-face, @page e outros não vestem elemento
                if arroba.endswith("keyframes"):
                    self.quadros[condicao.strip("\"'")] = _declaracoes(
                        [d for quando, itens_ in corpo if itens_ and re.search(r"\bto\b|\b100%", quando.lower()) for d, c in itens_ if c is None])
                elif arroba == "property":
                    self.iniciais |= {condicao: v.strip().lower() for d, c in corpo if c is None
                                      for p, _, v in [d.partition(":")] if p.strip() == "initial-value"}
            if vale is not False:
                self._bloco(corpo, pai, dentro, vale if vale == _ESTREITO else talvez or vale is None, nivel + 1)
        self._guardar(pai, soltas, camada, talvez)

    def perder(self, declaracoes: dict) -> None:
        self.perdidas[id(declaracoes)] = declaracoes

    def _instrucao(self, texto: str, camada: tuple) -> None:
        if texto.startswith("@layer"):
            for nome in texto[6:].split(","):
                self._camada(nome.strip(), camada)
        elif texto.startswith("@import"):
            self.externa = True
            if "data:" in texto:
                self.perder({"display": ("none", False)})

    def _camada(self, nome: str, dentro: tuple) -> tuple:
        """A ordem de uma @layer: vale mais a que apareceu depois, e o que está fora de camada (inf) vale mais que todas."""
        for parte in nome.split(".", 20):
            chave = (dentro, parte)
            if chave not in self.camadas:
                self.camadas[chave] = (*dentro[:-1], len(self.camadas), inf)
            dentro = self.camadas[chave]
        return dentro

    def _guardar(self, pai: _Composto | None, soltas: list, camada: tuple, talvez: bool | str) -> None:
        if pai is None or not soltas or not (declaracoes := _declaracoes(soltas)):
            return
        for partes in pai.condicoes[0][1]:
            self.quantas += 1
            if self.quantas > MAX_REGRAS_CSS:
                raise ErroVerificacao("estrutura_demais", "O arquivo tem regras de estilo demais. Salve como PDF e envie de novo.")
            c = partes[-1][0]
            peso = c.peso if len(partes) == 1 else tuple(map(sum, zip(*(p[0].peso for p in partes))))
            pronta = not c.vago and not c.condicoes and len(c.ids) + len(c.classes) + bool(c.tag) <= 1    # a chave já diz tudo
            regra = (partes, (camada, tuple(-n for n in camada), peso, self.quantas), declaracoes, talvez, pronta, self._acima(partes))
            for chave in self.chaves(c):
                self.indice.setdefault(chave, []).append(regra)

    @staticmethod
    def _acima(partes: list) -> frozenset:
        """As classes que os elementos de fora têm de ter: descarta quase todas as regras de uma vez. Os de fora de um irmão são os mesmos."""
        return frozenset().union(*(antes[0].classes for antes, parte in zip(partes, partes[1:]) if parte[1] not in "+~"))

    def chaves(self, c: _Composto) -> list[str]:
        """Onde guardar a regra, para um elemento só olhar as que podem ser dele."""
        if c.chaves is None:
            c.chaves = self._chaves(c)
        return c.chaves

    def _chaves(self, c: _Composto) -> list[str]:
        if c.ids or c.classes or c.tag:
            return ["#" + min(c.ids) if c.ids else "." + min(c.classes) if c.classes else c.tag]
        for tipo, valor, *_ in c.condicoes:
            if tipo == "atributo":
                return ["[" + valor]
            if tipo in ("algum", "pai") and len(valor) <= 20 and len(chaves := {k for partes in valor for k in self.chaves(partes[-1][0])}) <= 20:
                return list(chaves)
        return ["*"]

    def seletores(self, texto: str, pai: _Composto | None, corpo: list | None = None, dentro: bool = False) -> list:
        """Os seletores de uma lista, cada um [(composto, sinal que o liga ao anterior, número do que vem antes de + e ~)]. Sem os que só valem com
        uma ação do leitor. O que passa do limite vai para `perdidas`."""
        lidos, longos = [], False
        for item in _lista(texto) if "(" in texto or "[" in texto or "\\" in texto else filter(None, map(str.strip, texto.split(","))):
            if len(item) > 2000:
                longos = True
            elif partes := self._seletor(item, pai, dentro):
                lidos.append(partes)
        if longos:
            self.perder(_declaracoes([d for d, c in corpo or [] if c is None]) or {"display": ("none", False)})
        return lidos

    def _seletor(self, texto: str, pai: _Composto | None, dentro: bool) -> list | None:
        if pai is None and re.fullmatch(r"[\w.-]+(?: [\w.-]+)*", texto):              # só tags e classes: quase todos
            partes = [[self._composto(item, None), " " if n else "", 0] for n, item in enumerate(texto.split(" "))]
            return None if any(p[0] is None for p in partes) else partes
        partes, sinal, pos = [], "", 0
        while pos < len(texto):
            if not (m := _PARTE_SELETOR.match(texto, pos)):
                return [(_Composto(vago=True), "", 0)] if texto.count("(") > 8 else None         # fundo demais para ler; o resto é erro de escrita
            pos = m.end()
            if m[3] is None:
                sinal = m[1] or sinal or " "
                continue
            if (composto := self._composto(m[3], pai)) is None:
                return None
            partes.append([composto, sinal, 0])
            sinal = ""
        if not partes or sinal.strip():
            return None
        if pai is not None and not dentro and "&" not in texto:     # aninhado sem "&": dentro do pai
            partes[0][1] = partes[0][1] or " "
            partes.insert(0, [pai, "", 0])
        elif partes[0][1]:                                           # começa por ">" ou "+": só dentro de :has()
            return None
        for n, (_, sinal, _) in enumerate(partes):
            if sinal and sinal in "+~":
                self.quantos_prefixos += 1
                partes[n][2] = self.quantos_prefixos
                antes = [tuple(p) for p in partes[:n]]
                for chave in self.chaves(antes[-1][0]):
                    self.prefixos.setdefault(chave, []).append((antes, self.quantos_prefixos, self._acima(antes)))
        return [tuple(p) for p in partes]

    def _composto(self, texto: str, pai: _Composto | None) -> _Composto | None:
        """None quando só vale em um estado de _ESTADOS, em um pseudoelemento ou em coisa de um navegador só."""
        if texto[0] == "." and re.fullmatch(r"[\w-]+", texto[1:]):            # o caso de quase todas as regras
            self.classes.add(texto[1:].lower())
            return _Composto(classes={texto[1:].lower()}, peso=(0, 1, 0))
        m = _TAG_CSS.match(texto)
        c = _Composto(_sem_escape(m[1]).lower() if m and m[1] != "*" else "")
        pesos, pos = [(0, 0, int(bool(c.tag)))], m.end() if m else 0
        while pos < len(texto):
            if not (m := _SIMPLES.match(texto, pos)):
                if texto[pos] not in ":[":                   # não é seletor: o navegador também joga a regra fora
                    return None
                c.vago = True
                break
            pos = m.end()
            if m["ident"]:
                c.ids.add(_sem_escape(m["ident"]).lower())
                pesos.append((1, 0, 0))
                continue
            if m["pais"]:
                if pai is not None:
                    c.condicoes += pai.condicoes
                    pesos.append(pai.peso)
                continue
            nome, argumento = (m["pseudo"] or "").lower(), (m["argumento"] or "()")[1:-1].strip()
            if nome.startswith("::") or nome[1:] in _ESTADOS or nome.startswith(":-"):
                return None
            nome = nome[1:]
            if nome in ("is", "where", "matches", "any", "not"):
                lidos = self.seletores(argumento, pai, dentro=True)
                if nome == "not" and lidos:
                    c.condicoes.append(("nenhum", lidos))
                elif nome != "not":
                    if not lidos:
                        return None
                    c.condicoes.append(("algum", lidos))
                pesos.append(self._maior(lidos) if nome != "where" else (0, 0, 0))
                continue
            pesos.append((0, 1, 0))
            if m["classe"]:
                classe = _sem_escape(m["classe"]).lower()
                c.classes.add(classe)
                self.classes.add(classe)
            elif m["atributo"]:
                valor = _sem_escape((m["valor"] or "").strip("\"'")).lower()
                c.condicoes.append(("atributo", _sem_escape(m["atributo"]).lower(), m["op"], valor))
            elif nome in ("root", "scope"):
                c.condicoes.append(("raiz", None))
            elif nome in _PELO_ATRIBUTO:
                c.condicoes.append(("tem", _PELO_ATRIBUTO[nome]))
            elif nome in ("enabled", "optional"):
                c.condicoes.append(("nao_tem", ("disabled",) if nome == "enabled" else ("required",)))
            elif nome in _DE_UM or nome in _DE_ORDEM:
                quais = _DE_UM.get(nome, (nome,))
                conta = (0, 1) if nome in _DE_UM else self._ordem(argumento.lower())
                c.vago = c.vago or conta is None
                if conta:
                    self.do_fim = self.do_fim or any("last" in q for q in quais)
                    c.condicoes += [("ordem", *_DE_ORDEM[q], *conta) for q in quais]
            elif nome != "defined":
                c.vago = True
        c.peso = tuple(map(sum, zip(*pesos)))
        return c

    @staticmethod
    def _maior(seletores: list) -> tuple:
        return max((tuple(map(sum, zip(*(p[0].peso for p in partes)))) for partes in seletores), default=(0, 0, 0))

    @staticmethod
    def _ordem(conta: str) -> tuple[int, int] | None:
        """(a, b) de an+b."""
        conta = {"odd": "2n+1", "even": "2n"}.get(conta, "".join(conta.split()))
        if not (m := re.fullmatch(r"(?:([-+]?\d{0,6})n)?([-+]?\d{1,6})?", conta)) or not conta:
            return None
        return (0 if m[1] is None else int(m[1] + "1" if m[1] in ("", "+", "-") else m[1])), int(m[2] or 0)

    # ---------------- conferência: 0 não casa, 1 o leitor não sabe, 2 casa
    def trabalhar(self, quanto: int = 1) -> None:
        self.comparacoes += quanto
        if self.comparacoes > MAX_COMPARACOES_CSS:
            raise ErroVerificacao("estrutura_demais", "O arquivo tem regras de estilo demais. Salve como PDF e envie de novo.")

    def casa(self, c: _Composto, pilha: list, i: int) -> int:
        self.comparacoes += 1                            # sem chamar trabalhar(): é a conta mais repetida de todas
        if self.comparacoes > MAX_COMPARACOES_CSS:
            self.trabalhar(0)
        q = pilha[i]
        if c.tag and c.tag != q.tag or not c.classes <= q.classes or c.ids and c.ids != {q.ident}:
            return 0
        vale = 1 if c.vago else 2
        self.comparacoes += len(c.condicoes)
        for condicao in c.condicoes:
            if (parte := self.cumpre(condicao, pilha, i)) < vale:
                if not parte:
                    return 0
                vale = parte
        return vale

    def cumpre(self, condicao: tuple, pilha: list, i: int) -> int:
        q, tipo = pilha[i], condicao[0]
        if tipo == "pai":
            chave = id(condicao), q.numero
            if chave not in self.dos_pais:
                if len(self.dos_pais) > 100_000:
                    self.dos_pais.clear()
                self.dos_pais[chave] = self.cumpre(("algum", condicao[1]), pilha, i)
            return self.dos_pais[chave]
        if tipo in ("algum", "nenhum"):
            maior = 0
            for partes in condicao[1]:
                if (maior := max(maior, self.certeza(partes, pilha, i))) == 2:
                    break
            return maior if tipo == "algum" else 2 - maior
        if tipo == "atributo":
            _, nome, op, valor = condicao
            if (tem := q.atributos.get(nome)) is None:
                return 0
            if op is None:
                return 2
            if op == "=":
                return 2 * (len(tem) == len(valor) and tem.lower() == valor)
            if op == "^=":
                return 2 * (bool(valor) and tem[:len(valor)].lower() == valor)
            if op == "$=":
                return 2 * (bool(valor) and tem[-len(valor):].lower() == valor)
            if op == "|=":
                return 2 * (tem[:len(valor)].lower() == valor and tem[len(valor):len(valor) + 1] in ("", "-"))
            self.trabalhar(len(tem) // 50)
            return 2 * (bool(valor) and (valor in tem.lower() if op == "*=" else valor in tem.lower().split()))
        if tipo == "raiz":
            return 2 * (i == 1)
        if tipo in ("tem", "nao_tem"):
            return 2 * (any(n in q.atributos for n in condicao[1]) == (tipo == "tem"))
        _, do_tipo, do_fim, a, b = condicao
        lugar = q.ordem_tipo if do_tipo else q.ordem
        if do_fim:
            if self.irmaos is None:
                return 1
            pai = self.irmaos[q.numero]
            lugar = (pai.tipos[q.tag] if do_tipo else pai.filhos) - lugar + 1
        return 2 * (lugar == b if not a else (lugar - b) % a == 0 and (lugar - b) // a >= 0)

    def certeza(self, partes: list, pilha: list, i: int, vale: int | None = None) -> int:
        """Se o seletor casa com o elemento `i` da pilha, em que estão ele e os que o contêm. `vale`: a última parte, se já se conferiu."""
        vale = self.casa(partes[-1][0], pilha, i) if vale is None else vale
        if not vale or len(partes) == 1:
            return vale
        lugares = {i: vale}                              # onde a parte já conferida pode estar, e com que certeza
        for n in range(len(partes) - 1, 0, -1):
            _, sinal, prefixo = partes[n]
            if sinal in "+~":
                return max(min(v, (pilha[j].anterior if sinal == "+" else pilha[j].anteriores).get(prefixo, 0)) for j, v in lugares.items())
            pedido, novos, melhor = partes[n - 1][0], {}, 0
            if sinal == ">":
                for j, v in lugares.items():
                    if j > 1 and (x := self.casa(pedido, pilha, j - 1)):
                        novos[j - 1] = min(v, x)
            else:
                basta = n == 1 or partes[n - 1][1] == " "        # se depois se procura em qualquer lugar acima, o mais próximo serve
                for j in range(max(lugares) - 1, 0, -1):
                    melhor = max(melhor, lugares.get(j + 1, 0))
                    if x := min(melhor, self.casa(pedido, pilha, j)):
                        novos[j] = x
                        if basta and x == 2:
                            break
            if not novos:
                return 0
            lugares = novos
        return max(lugares.values())

    def _da_chave(self, indice: dict, q: _Quadro) -> list:
        """O que pode ser do elemento, já sem o que pede em volta uma classe que não há. Os irmãos têm os mesmos de fora: filtra-se uma vez só."""
        saida = []
        for chave in (q.tag, "*", "#" + q.ident, *["." + c for c in q.classes], *["[" + a for a in q.atributos]):
            if chave in indice:
                marca = id(indice), chave, q.acima
                if marca not in self.filtradas:
                    self.trabalhar(len(indice[chave]))
                    self.filtradas[marca] = [regra for regra in indice[chave] if regra[-1] <= q.acima]
                saida += self.filtradas[marca]
        self.trabalhar(len(saida))
        return saida

    def antes(self, pilha: list) -> dict[int, int]:
        """Quais dos trechos à esquerda de um "+" ou "~" casam com o elemento do topo."""
        return {numero: vale for partes, numero, _ in self._da_chave(self.prefixos, pilha[-1]) if (vale := self.certeza(partes, pilha, len(pilha) - 1))}

    def estilo(self, pilha: list, dicas: dict, do_elemento: dict) -> tuple[dict, tuple, list]:
        """O que vale para o elemento do topo: (estilo, variáveis, [(estilo, variáveis, se merece aviso) que valeriam se cada regra duvidosa valesse])."""
        i, certas, duvidosas = len(pilha) - 1, [], []
        q = pilha[i]
        herdadas = q.variaveis
        for regra in self._da_chave(self.indice, q):
            if not regra[4]:
                vale = self.certeza(regra[0], pilha, i)
            else:
                vale = 2 if len(regra[0]) == 1 else self.certeza(regra[0], pilha, i, 2)
            if vale:
                (certas if vale == 2 and not regra[3] else duvidosas).append(regra)
        chave = (id(herdadas), id(do_elemento), *[r[1][3] for r in certas], 0, *[r[1][3] for r in duvidosas])
        if not dicas and chave in self.prontas:
            return self.prontas[chave][:3]
        base = {p: ((False, False, (-1,)), v) for p, v in dicas.items()}
        self._cascata(base, certas)
        self._cascata(base, [(None, None, do_elemento)])
        css, variaveis = self._resolver(base, herdadas)
        outros = []
        demais = duvidosas[20:]
        for regras in [[r] for r in duvidosas[:20]] + ([demais] if demais else []):
            outra = dict(base)
            self._cascata(outra, regras)
            outros.append((*self._resolver(outra, herdadas), any(r[3] != _ESTREITO for r in regras)))
        for regra in demais:                          # estas só foram vistas juntas: a que esconde sozinha tem de virar aviso
            if regra[3] != _ESTREITO:
                self.perder(regra[2])
        if not dicas:
            self.prontas[chave] = css, variaveis, outros, herdadas, do_elemento       # guardados, os dois mantêm o id() só seu
        return css, variaveis, outros

    def _cascata(self, vale: dict, regras: list) -> None:
        """Junta as regras a `vale` {propriedade: (prioridade, valor)}. Em !important a ordem das camadas se inverte."""
        for _, peso, declaracoes, *_ in regras:
            self.trabalhar(len(declaracoes))
            for prop, (valor, importante) in declaracoes.items():
                chave = (importante, True) if peso is None else (importante, False, peso[1] if importante else peso[0], *peso[2:])
                if prop not in vale or chave >= vale[prop][0]:
                    vale[prop] = chave, valor

    def _resolver(self, vale: dict, herdadas: tuple) -> tuple[dict, tuple]:
        """Põe o valor no lugar de cada var() e, por cima, o fim da animação que fica parada na tela."""
        proprias = {p: v for p, (_, v) in vale.items() if p.startswith("--") and v not in ("inherit", "unset", "revert", "revert-layer")}
        prontas: dict[str, str | None] = {}
        em_curso: set = set()
        if self.herdadas[0] is not herdadas:
            self.herdadas = herdadas, {}
        achadas = self.herdadas[1]

        def de_fora(nome: str) -> str | None:
            if nome not in achadas:
                self.trabalhar(1 + len(herdadas) // 50)
                achadas[nome] = next((v[nome] for v in herdadas if nome in v), None)
            return achadas[nome]

        def achar(nome: str) -> str | None:
            if nome in prontas:
                return prontas[nome]
            if nome not in proprias:
                valor = de_fora(nome)
                return self.iniciais.get(nome) if valor is None else valor
            if nome in em_curso or len(em_curso) > 40:       # uma depende da outra em círculo, ou a fila é comprida demais
                return None if nome in em_curso else _SEM_CONTA
            em_curso.add(nome)
            valor = proprias[nome]
            prontas[nome] = None if valor == "initial" else _expandir(valor, achar) if "var(" in valor else valor[:500] if len(valor) <= 500 else _SEM_CONTA
            em_curso.discard(nome)
            return prontas[nome]

        novas = {n: v for n in proprias if (v := achar(n)) != de_fora(n)}
        variaveis = (novas, *herdadas) if novas else herdadas
        css = {}
        for p, (_, v) in vale.items():
            if p.startswith("--"):
                continue
            if "var(" in v:
                if (v := _expandir(v, achar)) is None:                       # vale como "unset"; de um fundo assim não se sabe a cor
                    if p not in ("background", "background-color", "background-image"):
                        continue
                    v = _SEM_CONTA
                elif not _vale(p, v):
                    continue
            css[p] = v
        animacao = " ".join(v for p, v in css.items() if p.startswith("animation")).replace(",", " ").split() if self.quadros else []
        if not {"forwards", "both"}.isdisjoint(animacao) and _SEM_FIM.isdisjoint(animacao):
            fim = {p: ((), v) for nome in animacao for p, (v, _) in self.quadros.get(nome, {}).items() if p[:2] != "--" and p[:9] != "animation"}
            css |= self._resolver(fim, variaveis)[0] if fim else {}
        return css, variaveis


@dataclass
class _Quadro:
    tag: str = ""
    ident: str = ""
    classes: frozenset = frozenset()
    atributos: dict = field(default_factory=dict)
    cor: tuple | None = PRETO          # None: vem de algo que não se calcula
    alfa: float = 1.0
    fundo: object = None               # None: nenhum elemento pintou; é o branco da página
    corrente: tuple | None = PRETO     # num desenho, a letra é "fill" e esta é a "color"
    tamanho: float = 16.0
    visivel: bool = True
    opacidade: float = 1.0
    recuado: bool = False
    centrado: bool = False
    motivos: frozenset = frozenset()   # o que vale para o elemento e tudo dentro dele
    duvida: frozenset = frozenset()    # os motivos que uma regra não entendida pode desmentir
    aviso: bool = False                # uma regra não entendida pode esconder o que está escrito
    literal: bool = False
    svg: bool = False
    flex: str = ""                     # "row" ou "column" se põe os filhos em fila
    flex_pai: str = ""
    acima: frozenset = frozenset()     # as classes de todos os elementos de fora
    abaixo: frozenset | None = None    # e essas mais as deste elemento: o `acima` dos filhos, calculado no primeiro
    variaveis: tuple = ()              # as definidas aqui e, em seguida, as de cada elemento de fora
    numero: int = 0
    ordem: int = 0
    ordem_tipo: int = 0
    filhos: int = 0
    tipos: dict = field(default_factory=dict)
    anterior: dict = field(default_factory=dict)       # de _Regras.prefixos: os que casam com o irmão de antes,
    anteriores: dict = field(default_factory=dict)     # com qualquer um dos de antes,
    ultimo: dict = field(default_factory=dict)         # com o último filho até agora
    outros: dict = field(default_factory=dict)         # e com os filhos que vieram antes do último (o mesmo que `anteriores` do filho aberto)


@dataclass(slots=True)
class _No:
    tag: str = ""
    filhos: int = 0
    tipos: dict = field(default_factory=dict)


_DE_CABECA = frozenset("title meta link style script base noscript template".split())


class _Arvore:
    """Os elementos abertos, como o navegador os monta: fecha os que ficam implícitos e cria html, head, body e tbody quando não vêm escritos."""

    def __init__(self, raiz) -> None:
        self.pilha = [raiz]
        self.elementos = 0
        self.cabeca = self.corpo = False           # já houve <head>, já houve <body>
        self.pais = [raiz]                         # o de cada elemento, pelo número dele, que começa em 1

    def criar(self, nome: str, atributos: list):
        """O elemento, ainda fora da pilha."""
        self.pais.append(self.pilha[-1])
        return _No(nome)

    def completar(self, nome: str = "") -> None:
        if nome == "html":
            return
        if len(self.pilha) == 1:
            self._abre("html", [], False)
        if self.pilha[-1].tag not in ("html", "head"):
            return
        if nome in _DE_CABECA:
            if not self.cabeca:
                self._abre("head", [], False)
        elif nome == "head":
            self.cabeca = True
        else:
            self.corpo = True
            if self.pilha[-1].tag == "head":
                self.pilha.pop()
            if nome != "body":
                self._abre("body", [], False)

    def _fecha(self, nome: str) -> None:
        if nome == "head" and self.pilha[-1].tag == "head":
            self.pilha.pop()
        if nome in ("html", "body", "head", "br"):         # o navegador continua a mostrar o que vem depois deles
            return
        for i in range(len(self.pilha) - 1, 0, -1):
            if self.pilha[i].tag == nome:
                del self.pilha[i:]
                break

    def fechar_ate(self, alvos: set, limites) -> None:
        for i in range(len(self.pilha) - 1, 0, -1):
            if self.pilha[i].tag in alvos:
                del self.pilha[i:]
                return
            if self.pilha[i].tag in limites:
                return

    def _abre(self, nome: str, atributos: list, fechada: bool) -> None:
        if not self.corpo:
            self.completar(nome)
        if nome in _FECHA_P:
            self.fechar_ate({"p"}, _LIMITE_P)
        if nome in _FECHAM:
            self.fechar_ate(*_FECHAM[nome])
            topo = self.pilha[-1].tag
            if nome == "tr" and topo == "table":
                self._abre("tbody", [], False)
            elif nome in ("td", "th") and topo in ("table", "tbody", "thead", "tfoot"):
                self._abre("tr", [], False)
        self.elementos += 1
        if self.elementos > MAX_MARCAS // 2:
            raise _demais()
        pai = self.pilha[-1]
        pai.filhos += 1
        pai.tipos[nome] = pai.tipos.get(nome, 0) + 1
        elemento = self.criar(nome, atributos)
        desenho = fechada and (nome in ("svg", "math") or any(q.tag in ("svg", "math") for q in self.pilha))      # só ali o "/>" fecha
        if nome not in _VAZIOS and not desenho:
            self.pilha.append(elemento)
            if len(self.pilha) > MAX_PROFUNDIDADE:
                raise _aninhado()


class _Html(_Arvore):
    """HTML (e o HTML dentro do Markdown): o texto na ordem, o que não aparece na tela e o que fica em atributo, comentário e código."""

    def __init__(self, saida: _Saida, *, markdown: bool = False, camada: str = "corpo", local: str = "") -> None:
        super().__init__(_Quadro())
        self.saida, self.markdown, self.camada, self.local = saida, markdown, camada, local
        self.regras = _Regras()
        self.do_elemento: dict[str, dict] = {}     # os atributos "style" já lidos
        self.acumulado: list[str] = []
        self.folha_externa = False         # há estilo que não veio junto: o fundo de um texto claro pode ser outro
        self.avisou = False

    def ler(self, segmentos: list[tuple[bool, str]]) -> None:
        """`segmentos`: (é código do Markdown, texto). O estilo vale para o arquivo inteiro, esteja onde estiver."""
        conhecidas = _ELEMENTOS if self.markdown else None
        separados: dict[str, list] = {}

        def marcas(texto: str):              # são até três passadas; de um arquivo enorme não se guarda a lista, que ocuparia muita memória
            if texto not in separados and len(texto) < 5_000_000:
                separados[texto] = list(_marcas(texto, conhecidas))
            return separados[texto] if texto in separados else _marcas(texto, conhecidas)

        for codigo, texto in segmentos:
            if not codigo and "<style" in texto.lower():
                atributos, fora = {}, 0                # dentro de <noscript> ou <template> a folha não vale
                for marca in marcas(texto):
                    if marca[0] in ("abre", "fecha") and marca[1] in ("noscript", "template"):
                        fora = max(0, fora + (1 if marca[0] == "abre" else -1))
                    elif marca[0] == "abre" and marca[1] == "style":
                        atributos = dict(marca[2])
                    elif marca[0] == "cru" and marca[1] == "style" and not fora and atributos.get("type", "").lower() in ("", "text/css"):
                        vale = _midia(atributos.get("media", "").lower())
                        if vale is not False:
                            self.regras.juntar(marca[2] if vale else f"@media (?){{{marca[2]}}}")
        self.folha_externa = self.regras.externa
        if self.regras.do_fim:
            contagem = _Arvore(_No())          # uma passada só para saber quantos filhos cada elemento tem ao todo
            if self.markdown:
                contagem.completar()
            for codigo, texto in segmentos:
                for marca in () if codigo else marcas(texto):
                    self.saida.relogio()
                    if marca[0] in ("abre", "fecha"):
                        getattr(contagem, "_" + marca[0])(*marca[1:])
                    elif marca[0] == "texto" and not contagem.corpo and not marca[1].isspace():
                        contagem.completar()
            self.regras.irmaos = contagem.pais
        if self.markdown:
            self.completar()
        fazer = {"abre": self._abre, "fecha": self._fecha, "comentario": self._comentario, "resto": self._resto, "cru": self._cru}
        for codigo, texto in segmentos:
            if codigo:
                self.despejar()
                self.escrever(texto)
                continue
            for marca in marcas(texto):
                self.saida.relogio()
                if marca[0] == "texto":
                    self.acumulado.append(marca[1])
                    continue
                if self.acumulado:
                    self.despejar()
                fazer[marca[0]](*marca[1:])
        self.despejar()
        for perdida in self.regras.perdidas.values():
            q = _Quadro()
            self.vestir(q, {p: v for p, (v, _) in perdida.items()})
            q.aviso = esconde(*self.motivos(q))
            self.avisar(q)

    def despejar(self) -> None:
        if self.acumulado:
            texto, self.acumulado = "".join(self.acumulado), []
            if not self.corpo and not texto.isspace():
                self.completar()
            if self.markdown:
                self.marcacao(texto)
            else:
                self.escrever(_desfazer(texto))

    # ---------------- texto
    def motivos(self, q: _Quadro | None = None) -> tuple[tuple[str, ...], str]:
        q = q or self.pilha[-1]
        motivos, certeza = set(q.motivos), "certa"
        if not q.visivel:
            motivos.add("oculto")
        if q.opacidade * q.alfa <= 0.05:
            motivos.add("transparente")
        elif q.cor is None:
            motivos.add("cor_incerta")
            certeza = "indeterminada"
        else:
            certeza = _motivo_da_cor(q.cor, q.fundo or BRANCO, motivos)
            if q.fundo is None and self.folha_externa and "cor_fundo" in motivos:
                certeza = "indeterminada"
        if q.tamanho < 4:
            motivos.add("letra_minuscula")
        elif q.tamanho < 6:
            motivos.add("letra_pequena")
        if q.recuado:
            motivos.add("fora_da_pagina")
        if not motivos:
            return (), certeza
        if certeza == "indeterminada" and esconde(motivos - {"cor_fundo", "cor_incerta"}):
            certeza = "certa"
            motivos.discard("cor_incerta")
        if q.duvida & motivos and not esconde(motivos - q.duvida):
            certeza = "indeterminada"
        return _ordenados(motivos), certeza

    def avisar(self, q: _Quadro) -> None:
        if q.aviso and not self.avisou:
            self.avisou = True
            self.saida.nao_lido("estilo_desconhecido", "uma regra de estilo que poderia esconder texto não foi entendida")

    def escrever(self, texto: str) -> None:
        motivos, certeza = self.motivos()
        if not texto.isspace() and texto:
            self.avisar(self.pilha[-1])
        if self.markdown and not motivos:
            self.saida.paragrafos(texto, self.camada, local=self.local)
            return
        literal = self.markdown or self.pilha[-1].literal
        texto = texto if literal else re.sub(r"[\t\n\f\r ]+", " ", texto)
        for i in range(0, len(texto), MAX_PARAGRAFO):
            self.saida.texto(texto[i:i + MAX_PARAGRAFO], self.camada, motivos, self.local, certeza, colapsado=not literal)

    def marcacao(self, texto: str) -> None:
        """Links, imagens e definições do Markdown: o que se vê fica na frase; endereço, texto alternativo e título vão à parte."""
        pos = 0
        for m in _MARKDOWN.finditer(texto):
            self.escrever(_desfazer(texto[pos:m.start()]))
            pos = m.end()
            if m["rotulo"] is not None:
                if m["destino"] not in ("", "#", "<>"):
                    self.saida.a_parte(_desfazer(m["destino"].strip("<>")), "link", local=self.local)
                if m["nota"]:
                    self.saida.a_parte(_desfazer(m["nota"][1:-1]), "codigo", local="definição de link")
                continue
            titulo = _desfazer(m["titulo"][1:-1]) if m["titulo"] else ""
            if m["imagem"]:
                self.saida.a_parte(_desfazer(m["texto"]), "descricao", local="imagem")
                self.saida.a_parte(titulo, "descricao", local="imagem")
                self.saida.a_parte(_desfazer(m[0]), "link", local="imagem")   # inteira: a marca diz que o endereço é carregado sozinho
            else:
                self.escrever(_desfazer(m["texto"]))
                self.saida.a_parte(_desfazer(m["url"].strip("<>")), "link", local=self.local)
                self.saida.a_parte(titulo, "descricao", local="título de link")
        self.escrever(_desfazer(texto[pos:]))

    # ---------------- marcas
    def _comentario(self, texto: str) -> None:
        self.saida.a_parte(texto.strip(), "codigo", local="comentário")

    def _resto(self, texto: str) -> None:
        self.saida.a_parte(texto, "codigo", local="marcação incompleta")

    def _cru(self, nome: str, texto: str) -> None:
        if nome in ("script", "style"):
            frases = [p.strip() for p in _SINAIS_DE_CODIGO.split(texto) if _frase(p)]
            frases += [linha.strip() for linha in texto.split("\n") if linha.count("\\u") + linha.count("\\x") >= 8]
            self.saida.a_parte("\n".join(frases), "codigo", local="script" if nome == "script" else "estilo")
        elif nome == "title":
            if any(q.tag == "svg" for q in self.pilha):
                self.saida.a_parte(_desfazer(texto).strip(), "descricao", local="desenho")
            else:
                self.saida.a_parte(_desfazer(texto).strip(), "metadado", local="título")
        else:
            self.escrever(_desfazer(texto) if nome == "textarea" else texto)

    def _fecha(self, nome: str) -> None:
        super()._fecha(nome)
        if nome == "br" or nome in _BLOCOS and nome not in ("html", "body", "head"):
            self.saida.quebra()

    def _abre(self, nome: str, atributos: list, fechada: bool) -> None:
        if nome in _BLOCOS:
            self.saida.quebra()
        elif nome == "br":
            self.saida.quebra("\n\n" if self.saida.em_quebra else "\n")
        super()._abre(nome, atributos, fechada)

    def criar(self, nome: str, atributos: list) -> _Quadro:
        quadro = self.quadro(nome, dict(reversed(atributos)))
        a = quadro.atributos
        if quadro.svg and nome in _FIGURAS and a.get("fill") != "none" and not any(_pixels(a.get(m)) == 0 for m in ("width", "height", "r", "rx", "ry")):
            if quadro.cor is None or a.get("fill", "").startswith("url(") or _contraste(quadro.cor, BRANCO) >= 1.25:
                for q in reversed(self.pilha):          # o que vier escrito depois no desenho pode estar sobre esta figura
                    if not q.svg:
                        break
                    q.fundo = INCERTO
        self.atributos(nome, atributos, quadro)
        return quadro

    def quadro(self, nome: str, a: dict) -> _Quadro:
        pai = self.pilha[-1]
        classes = frozenset([c for c in a["class"].lower().split() if c in self.regras.classes][:400]) if "class" in a else frozenset()
        if pai.abaixo is None:
            pai.abaixo = pai.acima | pai.classes if pai.classes else pai.acima
            self.regras.trabalhar(len(pai.abaixo) // 20)
        q = _copia(pai, tag=nome, ident=a.get("id", "").lower(), classes=classes, atributos=a,
                   literal=pai.literal or nome in ("pre", "textarea", "xmp", "plaintext", "listing"), svg=pai.svg or nome == "svg",
                   acima=pai.abaixo, abaixo=None, flex="", flex_pai=pai.flex, numero=self.elementos, ordem=pai.filhos,
                   ordem_tipo=pai.tipos[nome], filhos=0, tipos={})
        if q.svg and not pai.svg:                                # num desenho a letra é preta até que "fill" diga outra coisa
            q.corrente, q.cor, q.alfa = pai.cor, PRETO, 1.0
        dicas = {}
        for atributo, prop, onde in _DICAS if a else ():
            if atributo in a and (onde in (None, nome) or onde == "svg" and q.svg):
                valor = a[atributo].strip().lower()
                dicas[prop] = "#" + valor if re.fullmatch(r"[0-9a-f]{6}", valor) else valor
        if nome == "font" and a.get("size", "").strip() == "1":
            dicas["font-size"] = "10px"
        regras, css, outros = self.regras, {}, []
        proprio = self.estilo_do_elemento(a["style"] if "style" in a else "")
        self.pilha.append(q)
        if regras.prefixos:
            if pai.ultimo:
                pai.outros |= {n: max(v, pai.outros.get(n, 0)) for n, v in pai.ultimo.items()}
            q.anterior, q.anteriores, q.ultimo, q.outros = pai.ultimo, pai.outros, {}, {}
            pai.ultimo = regras.antes(self.pilha)
        if regras.quantas or proprio or dicas:
            css, q.variaveis, outros = regras.estilo(self.pilha, dicas, proprio)
        self.pilha.pop()
        if not css and not outros and "hidden" not in a and "popover" not in a and nome != "dialog" and nome not in _NUNCA_NA_TELA:
            return q
        limpo = _copia(q) if outros else q
        self.vestir(q, css)
        if "position" in css and _cobre_o_pai(css):     # fundo, ou foto sobre fundo claro, posto por um irmão que ocupa o bloco inteiro
            claro = [not isinstance(x.fundo, str) and _contraste(BRANCO, x.fundo or BRANCO) < 1.25 for x in (pai, q)]
            if nome in _IMAGENS and claro[0] or q.fundo != pai.fundo and not claro[1]:
                pai.fundo = INCERTO
        sumido = None
        for outro_css, variaveis, avisa in outros:    # o que mudaria se cada regra duvidosa valesse
            outro = _copia(limpo, variaveis=variaveis)
            self.vestir(outro, outro_css)
            motivos, sumido = set(self.motivos(q)[0]), sumido if sumido is not None else esconde(*self.motivos(q))
            sumiria = esconde(*self.motivos(outro))
            if outro.fundo != q.fundo:
                q.fundo = INCERTO
            if sumiria and not sumido:
                q.aviso = q.aviso or avisa
            elif sumido and not sumiria:
                q.duvida |= motivos - set(self.motivos(outro)[0])
        return q

    def estilo_do_elemento(self, texto: str) -> dict:
        """As declarações do atributo style. Guardadas pelo texto: o mesmo style se repete muito na página."""
        if texto not in self.do_elemento:
            simples = not re.search(r"[\"'({\[\\]|/\*", texto)
            self.do_elemento[texto] = _declaracoes(texto.split(";") if simples else [d for d, corpo in _blocos_css(texto) if corpo is None])
        return self.do_elemento[texto]

    def vestir(self, q: _Quadro, css: dict) -> None:
        """Aplica a um quadro, ainda com o que herdou, o estilo que vale para ele (já sem var())."""
        a = q.atributos
        motivos, incertos = set(), set()
        fechado = "hidden" in a or "popover" in a or (q.tag == "dialog" and "open" not in a)
        display = css.get("display", "")
        if display == "none" or (fechado and not display) or q.tag in _NUNCA_NA_TELA or css.get("content-visibility") == "hidden":
            motivos.add("oculto")
        if (v := css.get("visibility")) in ("hidden", "collapse", "visible", "initial"):
            q.visivel = v in ("visible", "initial")
        if "opacity" in css and (x := _conta(css["opacity"], _UM)) is not None:
            q.opacidade *= max(0.0, min(1.0, x))
        if "filter" in css and (m := re.search(r"opacity\(\s{0,4}(\d{0,3}\.?\d{1,6})(%?)", css["filter"])):
            q.opacidade *= float(m[1]) / (100 if m[2] else 1)
        if not _DE_TINTA.isdisjoint(css):
            self.colorir(q, css)
        if tamanho := css.get("font-size"):
            self.medir_letra(q, css, tamanho)
        if "text-indent" in css and (x := _pixels(css["text-indent"])) is not None:
            q.recuado = x <= -_LONGE
        if alinhamento := css.get("text-align"):
            q.centrado = "center" in alinhamento
        if "flex" in display:
            q.flex = "column" if css.get("flex-direction", "").startswith("column") else "row"
        if not _DE_LUGAR.isdisjoint(css) and self.fora_da_pagina(q, css):
            motivos.add("fora_da_pagina")
        if "scale" in css or "transform" in css:
            escala = f"{css.get('transform', '')} scale({css.get('scale', '1').replace(' ', ',')})"
            if any(abs(x) < 0.01 for args in re.findall(r"scale[xy]?\(([^()]{0,80})\)", escala) for v in args.split(",")
                   if (x := _conta(v.strip(), _UM)) is not None):
                motivos.add("oculto")
        if recorte := 0 if _DE_CORTE.isdisjoint(css) else self.recorte(q, css):
            motivos.add("recortado")
            incertos |= {"recortado"} if recorte == 1 else set()
        if motivos:
            q.duvida = q.duvida - motivos | incertos - q.motivos
            q.motivos |= motivos

    @staticmethod
    def medir_letra(q: _Quadro, css: dict, tamanho: str | None) -> None:
        if tamanho == _DO_ATALHO:
            tamanho = next((t.split("/")[0] for t in _PEDACOS.sub(lambda m: m[0].replace(" ", ""), css.get("font", "")).split()
                            if t.split("/")[0] in _TAMANHOS or re.match(r"[\d.]+(?:[a-z]+|%)|0(?:/|$)|[a-z]+\(", t)), None)
        if tamanho in _TAMANHOS:
            q.tamanho = _TAMANHOS[tamanho]
        elif tamanho in ("smaller", "larger"):
            q.tamanho *= 1.2 if tamanho == "larger" else 1 / 1.2
        elif (x := _pixels(tamanho, q.tamanho)) is not None and x >= 0:
            q.tamanho = x

    def colorir(self, q: _Quadro, css: dict) -> None:
        for prop in ("color", "fill", "-webkit-text-fill-color") if q.svg else ("color", "-webkit-text-fill-color"):
            valor = css.get(prop, "inherit")
            cor = (PRETO, 1.0) if valor == "initial" and prop != "-webkit-text-fill-color" else _cor_css(valor)
            if prop == "color" and q.svg:
                q.corrente = q.corrente if cor is None else None if cor == INCERTO else cor[0]
            elif prop == "fill" and valor == "currentcolor":
                q.cor, q.alfa = q.corrente, 1.0
            elif cor is not None:
                q.cor, q.alfa = (None, 1.0) if cor == INCERTO else cor
        if _DE_FUNDO.isdisjoint(css):
            return
        cor, imagem, na_letra = _partes_do_fundo(css.get("background", ""), css.get("background-color", ""), css.get("background-image", ""))
        cor = (q.cor, q.alfa) if cor == "currentcolor" and q.cor else INCERTO if "var(" in cor or cor == "currentcolor" else _cor_css(cor)
        if na_letra or "text" in (css.get("background-clip"), css.get("-webkit-background-clip")):
            if q.alfa <= 0.05:                 # letra transparente pintada pelo fundo: vale a cor dele que mais se destaca
                atras = q.fundo if isinstance(q.fundo, tuple) else BRANCO
                tintas = [_sobre(c, atras) or BRANCO for c in (_cores_do_degrade(imagem) if imagem else [cor] if isinstance(cor, tuple) else [])]
                q.cor, q.alfa = max(tintas, key=lambda c: _contraste(c, atras), default=None), 1.0
            return
        if cor is not None:
            q.fundo = INCERTO if cor == INCERTO else _sobre(cor, q.fundo)
        if imagem:
            q.fundo = _atras_da_imagem(imagem, q.fundo)

    @staticmethod
    def fora_da_pagina(q: _Quadro, css: dict) -> bool:
        solto = css.get("position") in ("absolute", "fixed", "relative")
        medida = lambda prop: _pixels(css.get(prop)) or 0
        for lado, oposto, tamanho in (("left", "right", "width"), ("top", "bottom", "height")):
            posto, margem, largura = css.get(lado, ""), css.get(f"margin-{lado}", ""), css.get(tamanho, "")
            x = medida(lado) if solto else 0
            if x > -_LONGE:
                parte = max(0, _conta(posto, {"%": 12.8 if lado == "left" else 8}) or 0) if solto else 0       # de left:50%, em pixels da tela
                x = 0 if q.centrado and medida(f"margin-{oposto}") <= -_LONGE else parte + medida(f"margin-{lado}") + medida(f"padding-{lado}")
                posto = margem                       # com as duas margens iguais, a margem negativa centraliza
            limite = _LONGE_TRANSLADO if re.search(r"v[wh]|vm", posto) else _LONGE              # -100vw é um menu fechado
            sobra = 0 if largura.endswith("%") or lado == "top" else medida(tamanho)            # trilho de carrossel: parte continua na tela
            if x <= -limite and x + sobra <= 0 or solto and css.get("position") != "relative" and not posto and medida(oposto) >= _LONGE_TRANSLADO:
                return True
        transformacao = css.get("transform", "")
        deslocamentos = [v for args in re.findall(rf"translate(?:x|y|3d)?({_PARENTESES})", transformacao) for v in _CAMADAS.findall(args[1:-1])]
        deslocamentos += [v for args in re.findall(r"matrix\(([^()]{0,120})\)", transformacao) for v in args.split(",")[4:]]
        deslocamentos += _PEDACOS.findall(css.get("translate", ""))
        return any((x := _pixels(v.strip())) is not None and x <= -_LONGE_TRANSLADO for v in deslocamentos)

    @staticmethod
    def recorte(q: _Quadro, css: dict) -> int:
        """2 se a caixa não deixa nada à vista, 1 se só deixa um risco, 0 nos outros casos."""
        corte = re.sub(r"(?:px|[,\s])+", " ", css.get("clip", "")).replace(" )", ")")
        if re.fullmatch(r"rect\( ?[01](?: [01]){3}\)", corte):
            return 2
        if m := _FUNCAO.fullmatch(css.get("clip-path", "")):
            partes = _PEDACOS.findall(m[2].split(" round ")[0])
            if m[1] == "inset" and partes:
                lados = (partes * 4 if len(partes) != 3 else [*partes, partes[1]])[:4]
                cima, direita, embaixo, esquerda = (float(p[:-1]) if re.fullmatch(r"\d{1,3}(?:\.\d{1,6})?%", p) else 0 for p in lados)
                if cima + embaixo >= 100 or esquerda + direita >= 100:
                    return 2
            elif (m[1] in ("circle", "ellipse") and partes and _pixels(partes[0]) == 0
                  or m[1] == "polygon" and len({p.strip() for p in m[2].split(",")}) == 1):
                return 2
        if re.match("table(?!-caption|-column)|inline-table", css.get("display", _DE_TABELA.get(q.tag, ""))):      # cresce até caber o texto
            return 0
        cresce = re.match(r"auto|[1-9]|0?\.\d", css.get("flex-grow", css.get("flex", "")))
        riscos = 0
        for medida, fim, basta, eixo, direcao in (("height", "bottom", 8, "overflow-y", "column"), ("width", "right", 24, "overflow-x", "row")):
            # de uma parte do que está em volta só se sabe o tamanho quando é zero
            tamanhos = [x for p in (medida, f"max-{medida}") if (x := _pixels(css.get(p))) is not None and ("%" not in css[p] or x == 0 and "(" not in css[p])]
            teto, sobra = _pixels(css.get(f"max-{medida}")), _pixels(css.get(f"padding-{fim}")) or 0
            if (not tamanhos or min(tamanhos) > 1 or css.get(eixo) not in ("hidden", "clip")
                    or css.get(f"min-{medida}", "auto") != "auto" and _pixels(css[f"min-{medida}"]) != 0
                    or cresce and q.flex_pai == direcao and (teto is None or teto > 1)
                    or sobra > basta):       # a sobra do fim também mostra o texto que passa, se nela cabe meia linha ou uma palavra
                continue
            if min(tamanhos) < 1 and sobra <= 4:
                return 2
            riscos += 1
        return riscos

    def atributos(self, nome: str, atributos: list, q: _Quadro) -> None:
        tipo = next((v.lower() for k, v in atributos if k == "type"), "")
        if nome == "link" and any(k == "rel" and "stylesheet" in v.lower() for k, v in atributos):
            self.folha_externa = True
            if q.atributos.get("href", "").strip().lower().startswith("data:"):        # veio junto, mas escondida no endereço
                self.avisar(_Quadro(aviso=True))
        for chave, valor in atributos:
            if not valor or chave in ("style", "class"):
                continue
            a_parte = self.saida.a_parte
            if chave in ("alt", "title", "aria-label", "placeholder", "aria-description", "aria-placeholder", "summary", "label"):
                a_parte(valor, "descricao", local=chave)
            elif chave == "value" and nome == "input":
                if tipo in ("hidden", "password"):
                    a_parte(valor, "campo", local="campo oculto")
                else:
                    motivos, certeza = self.motivos(q)
                    self.avisar(q)
                    self.saida.texto(valor, self.camada, motivos, "campo", certeza)
                    self.saida.quebra(" ")
            elif nome == "meta" and chave == "content":
                sobre = next((v for k, v in atributos if k in ("name", "property", "http-equiv")), "")
                if sobre.lower() in ("description", "keywords") or _frase(valor) or "url=" in valor.lower():
                    a_parte(valor, "metadado", local=sobre or "meta")
            elif chave.startswith("data-"):
                if _frase(valor):
                    a_parte(valor, "codigo", local=chave)
            elif chave in ("href", "src", "action", "formaction", "cite", "poster", "background", "data", "xlink:href"):
                endereco = valor.strip()
                if endereco.lower().startswith("javascript:"):
                    a_parte(endereco, "codigo", local="script")
                elif not endereco.startswith("#") and not endereco.lower().startswith(("data:image", "data:font", "data:audio", "data:video")):
                    if chave == "href" or "?" in endereco or ":" in endereco or _frase(endereco):
                        a_parte(endereco, "link")
            elif _frase(valor):
                a_parte(valor, "codigo", local=chave)


# ------------------------------------------------------------------ Markdown
_MARKDOWN = re.compile(
    r"^ {0,3}\[(?!\^)(?P<rotulo>[^\[\]\n]{1,300})\]:[ \t]{0,20}(?P<destino><[^<>\n]{0,2000}>|\S{1,2000})"
    r"(?:[ \t]{1,20}(?P<nota>\"[^\"\n]{0,4000}\"|'[^'\n]{0,4000}'|\([^()\n]{0,4000}\)))?[ \t]{0,20}$"
    r"|(?P<imagem>!)?\[(?P<texto>[^\[\]\n]{0,1000})\]\([ \t\n]{0,10}(?P<url><[^<>\n]{0,4000}>|[^\s()<>]{0,4000}(?:\([^\s()<>]{0,500}\)[^\s()<>]{0,4000}){0,5})"
    r"(?:[ \t\n]{1,10}(?P<titulo>\"[^\"]{0,4000}\"|'[^']{0,4000}'|\([^()]{0,4000}\)))?[ \t\n]{0,10}\)", re.M)
_CERCA = re.compile(r" {0,3}(`{3,}|~{3,})")


def _sem_codigo(texto: str) -> list[tuple[bool, str]]:
    """O Markdown em pedaços (é código, texto): o que está em bloco ou em linha de código aparece como foi escrito."""
    blocos: list[tuple[bool, str]] = []
    cerca, atual = "", []
    for linha in texto.splitlines(keepends=True):
        m = _CERCA.match(linha)
        if not cerca and m:
            blocos.append((False, "".join(atual)))
            cerca, atual = m[1], [linha]
            continue
        atual.append(linha)
        if cerca and m and m[1].startswith(cerca) and not linha[m.end():].strip():
            blocos.append((True, "".join(atual)))
            cerca, atual = "", []
    blocos.append((bool(cerca), "".join(atual)))
    saida: list[tuple[bool, str]] = []
    for codigo, bloco in blocos:
        if codigo:
            saida.append((True, bloco))
            continue
        solto = inicio = 0
        for paragrafo in re.split(r"(\n[ \t]*\n)", bloco):     # um código em linha não atravessa linha em branco
            base, inicio = inicio, inicio + len(paragrafo)
            marcas = list(re.finditer(r"`+", paragrafo))
            seguintes: dict[int, list[int]] = {}
            for i in range(len(marcas) - 1, -1, -1):
                seguintes.setdefault(len(marcas[i][0]), []).append(i)      # o próximo de cada tamanho fica no fim da lista
            i = 0
            while i < len(marcas):
                fila = seguintes[len(marcas[i][0])]
                while fila and fila[-1] <= i:
                    fila.pop()
                if not fila:
                    i += 1
                    continue
                j = fila.pop()
                ini, fim = base + marcas[i].start(), base + marcas[j].end()
                saida += [(False, bloco[solto:ini]), (True, bloco[ini:fim])]
                solto, i = fim, j + 1
        saida.append((False, bloco[solto:]))
    return [(c, t) for c, t in saida if t]


# ------------------------------------------------------------------ JSON e XML
class _Pares(list):
    """Objeto do JSON como pares, para a chave repetida não apagar o valor anterior."""


def _json(texto: str, saida: _Saida) -> bool:
    if texto.count("{") + texto.count("[") + texto.count(",") > MAX_MARCAS:
        raise _demais()
    try:
        dados = json.loads(texto, object_pairs_hook=_Pares, parse_int=str, parse_float=str, parse_constant=str)
    except RecursionError:
        raise _aninhado() from None
    except ValueError:
        return False

    def andar(valor, caminho: str, nivel: int) -> None:
        if nivel > MAX_PROFUNDIDADE:
            raise _aninhado()
        if isinstance(valor, _Pares):
            for chave, filho in valor:
                onde = f"{caminho}.{chave}" if caminho else chave
                saida.quebra()
                if isinstance(filho, (str, bool)):      # chave e valor juntos: um trecho só, e a metade dos itens
                    saida.paragrafos(f"{chave}: {filho if isinstance(filho, str) else json.dumps(filho)}", local=onde[:200])
                else:
                    saida.paragrafos(chave + ":", local=onde[:200])
                    saida.quebra(" ")
                    andar(filho, onde[:400], nivel + 1)
        elif isinstance(valor, list):
            for i, filho in enumerate(valor):
                saida.quebra()
                andar(filho, f"{caminho}[{i}]"[:400], nivel + 1)
        elif valor is not None:
            saida.paragrafos(valor if isinstance(valor, str) else json.dumps(valor), local=caminho[:200])

    andar(dados, "", 1)
    return True


def _xml(dados: bytes, saida: _Saida) -> bool:
    """False quando não dá para ler por estrutura (mal formado ou com DTD): aí o arquivo é lido como texto, sem perder nada."""
    if dados.count(b"<") > MAX_MARCAS:
        raise _demais()
    try:
        raiz = etree.fromstring(dados, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    except etree.XMLSyntaxError as ex:
        if "Excessive depth" in str(ex):
            raise _aninhado() from None
        return False
    if raiz.getroottree().docinfo.doctype:
        return False

    def andar(e, nivel: int, na_frase: bool) -> None:
        if nivel > MAX_PROFUNDIDADE:
            raise _aninhado()
        saida.relogio()
        if not na_frase:
            saida.quebra()
        if not isinstance(e.tag, str):
            saida.a_parte((e.text or "").strip(), "codigo", (), "comentário")
            return
        nome = _nome(e)
        for chave, valor in e.attrib.items():
            if _frase(valor):
                saida.a_parte(valor, "estrutura", (), f"{nome} {chave.rpartition('}')[2]}")
        misto = bool((e.text or "").strip() or any((c.tail or "").strip() for c in e))
        if (e.text or "").strip():
            saida.paragrafos(e.text if len(e) else e.text.strip(), local=nome)
        for c in e:
            andar(c, nivel + 1, misto)
            if c.tail and (misto and c.tail.strip()):
                saida.paragrafos(c.tail, local=nome)

    for no in (*reversed(list(raiz.itersiblings(preceding=True))), raiz, *raiz.itersiblings()):
        andar(no, 1, False)
    return True


# ------------------------------------------------------------------ entrada
_INICIO_HTML = re.compile(r"(?:<\?xml[^>]{0,200}>\s*)?(?:<!--[^>]{0,500}-->\s*){0,5}(?:<!doctype\s+html|<html[\s>])", re.I)
_PARA_DOCX = "Salve como .docx ou PDF e envie de novo."
_PARA_PDF = "Salve como PDF e envie de novo."
_RECUSADOS = {
    **dict.fromkeys(("doc", "dot"), "Formato antigo do Word (.doc) não é aceito. " + _PARA_DOCX),
    **dict.fromkeys(("rtf", "odt", "ott", "pages", "wps"), "Este formato de texto não é aceito. " + _PARA_DOCX),
    **dict.fromkeys(("xls", "xlsx", "xlsm", "ods", "ppt", "pptx", "odp"), "Planilhas e apresentações não são lidas aqui. " + _PARA_PDF),
    **dict.fromkeys(("png", "jpg", "jpeg", "gif", "bmp", "tif", "tiff", "webp", "heic"), "Imagens não são lidas aqui. " + _PARA_PDF),
    "pdf": "Este arquivo é um PDF. Envie com a extensão .pdf.",
}
_OUTRO = "Este formato não é aceito. Envie .docx, .html, .md, .txt, .json, .csv, .xml ou PDF."
_ASSINATURAS = ((b"%PDF", "pdf"), (b"{\\rtf", "rtf"), (b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif"), (b"II*\x00", "tif"),
                (b"MM\x00*", "tif"))


def _decodificar(dados: bytes) -> tuple[str, int]:
    """(texto, quantos caracteres não puderam ser lidos): marca de ordem de bytes, UTF-8, Windows-1252."""
    for marca, codificacao in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe\x00\x00", "utf-32-le"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if dados.startswith(marca):
            texto = dados[len(marca):].decode(codificacao, "replace")
            return texto, texto.count("\ufffd")
    try:
        return dados.decode("utf-8"), 0
    except UnicodeDecodeError:
        pass
    texto = dados.decode("utf-8", "replace")
    estragados = texto.count("\ufffd")
    acentos = len(re.findall("[^\x00-\x7f\ufffd]", texto))
    if 4 * acentos <= estragados:          # quase nenhuma sequência válida: não é UTF-8 com bytes estragados no meio
        texto = dados.decode("cp1252", "replace")
        estragados = texto.count("\ufffd")
    return texto, estragados


def ler(nome: str, dados: bytes) -> Leitura:
    """Os trechos de um arquivo. O formato vem do conteúdo, conferido com o nome; o que não se lê aqui é recusado dizendo o que fazer."""
    extensao = PurePosixPath((nome or "").replace("\\", "/")).suffix.lower().lstrip(".")
    if not dados:
        raise ErroVerificacao("arquivo_vazio", "O arquivo está vazio.")
    if dados.startswith(b"PK\x03\x04"):
        try:
            return _docx(dados, Leitura("docx"))
        except ErroVerificacao as ex:
            if extensao in _RECUSADOS and ex.codigo in ("formato_nao_aceito", "arquivo_invalido"):
                raise ErroVerificacao("formato_nao_aceito", _RECUSADOS[extensao]) from None
            raise
    if dados.startswith(office.ole2.ASSINATURA):
        if office._e_pacote_com_senha(dados):
            raise ErroVerificacao("arquivo_protegido", "O documento está protegido por senha. Retire a senha no Word e envie de novo.")
        raise ErroVerificacao("formato_nao_aceito", _RECUSADOS.get(extensao, _RECUSADOS["doc"]))
    for assinatura, real in _ASSINATURAS:
        if dados.startswith(assinatura):
            raise ErroVerificacao("formato_nao_aceito", _RECUSADOS[real])
    if extensao in _RECUSADOS:
        raise ErroVerificacao("formato_nao_aceito", _RECUSADOS[extensao])
    if extensao == "docx":
        raise ErroVerificacao("arquivo_invalido", _DOCX_INVALIDO)
    if extensao and extensao not in FORMATOS:
        raise ErroVerificacao("formato_nao_aceito", _OUTRO)
    if len(dados) > MAX_BYTES:
        raise _grande()
    texto, ilegiveis = _decodificar(dados)
    controles = sum(1 for _ in re.finditer("[\x00-\x08\x0e-\x1a\x1c-\x1f]", texto))
    if controles > 3 and controles * 20 > len(texto):
        raise ErroVerificacao("formato_nao_aceito", "O conteúdo do arquivo não é texto. " + _PARA_PDF)

    inicio = texto[:3000].lstrip()
    if extensao in ("html", "htm", "txt", "csv", "md"):
        formato = {"htm": "html", "csv": "txt"}.get(extensao, extensao)
    elif _INICIO_HTML.match(inicio):
        formato = "html"
    elif extensao:
        formato = extensao
    else:
        formato = "xml" if inicio.startswith("<?xml") else "json" if inicio.startswith(("{", "[")) else "txt"

    leitura = Leitura({"html": "html", "md": "markdown", "json": "json"}.get(formato, "texto"))
    saida = _Saida(leitura)
    if ilegiveis:
        saida.nao_lido(*_ILEGIVEIS, ilegiveis)
    if formato == "xml" and _xml(dados, saida):
        return saida.acabar()
    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    if formato == "html":
        _Html(saida).ler([(False, texto)])
    elif formato == "md":
        _Html(saida, markdown=True).ler(_sem_codigo(texto))
    elif formato == "json" and _json(texto, saida):
        pass
    else:
        leitura.formato = "texto"
        saida.paragrafos(texto)
    return saida.acabar()


def ler_texto(texto: str) -> Leitura:
    """Texto colado: a pessoa vê tudo o que está escrito."""
    if len(texto) > MAX_BYTES:
        raise _grande()
    saida = _Saida(Leitura("texto"))
    saida.paragrafos(texto.replace("\r\n", "\n").replace("\r", "\n"))
    return saida.acabar()
