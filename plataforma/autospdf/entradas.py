"""HTML, Markdown, e-mail (EML e MSG), SVG, EPUB e CBZ → PDF (PDF-25).

São entradas não confiáveis. O núcleo converte sem rede e sem ler o disco; aqui cada formato é conferido, medido e limpo
antes. Três conversões do núcleo não serviam (medido em 2026-12-20): no e-mail, ele omite o endereço de quem tem nome,
troca a hora para UTC e descarta as imagens coladas no texto; no SVG, ignora a unidade de medida; no CBZ, pula em
silêncio a imagem que não consegue ler. Nesses casos a plataforma monta a entrada e o núcleo só desenha o PDF.
"""
from __future__ import annotations

import base64
import codecs
import mimetypes
import re
import unicodedata
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.parser import HeaderParser
from html import escape
from html import unescape as _unescape
from io import BytesIO
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET
from xml.parsers import expat

from . import anexos as regras_de_anexo, imagens, msg, office
from .adaptadores.stirling import ErroNucleo, Stirling
from .ferramentas_pdf import info_paginas
from .pdf_util import chave_natural

EntradaInvalida = office.OfficeInvalido
FORMATOS = ("html", "htm", "md", "markdown", "eml", "msg", "svg", "epub", "cbz")
ANEXOS_DE_EMAIL = ("listar", "guardar", "salvar")   # só listar no fim; guardar dentro do PDF; cada PDF como um documento ao lado
MAX_IMAGENS = 500
MAX_PONTOS = 14_400  # leitores comuns não abrem páginas maiores
MAX_HTML_EMAIL = 150 * 1024 * 1024  # página montada, com as imagens em base64: cabe o maior e-mail que o envio aceita
MAX_TEXTO_EMAIL = 10_000_000  # caracteres num trecho só, milhares de páginas; as entidades o multiplicam por até seis
# Codificações de texto, pelo nome que o Python lhes dá. Outras, como "punycode", levam tempo quadrático ou não são texto.
CODIFICACOES = frozenset((
    "ascii utf-7 utf-8 utf-8-sig utf-16 utf-16-be utf-16-le utf-32 utf-32-be utf-32-le koi8-r koi8-t koi8-u kz1048 ptcp154 tis-620 hp-roman8 "
    "mac-cyrillic mac-greek mac-iceland mac-latin2 mac-roman mac-turkish big5 big5hkscs euc_jis_2004 euc_jisx0213 euc_jp euc_kr gb18030 gb2312 gbk hz "
    "johab shift_jis shift_jis_2004 shift_jisx0213 iso2022_jp iso2022_jp_1 iso2022_jp_2 iso2022_jp_2004 iso2022_jp_3 iso2022_jp_ext iso2022_kr "
    "cp437 cp720 cp737 cp775 cp850 cp852 cp855 cp856 cp857 cp858 cp860 cp861 cp862 cp863 cp864 cp865 cp866 cp869 cp874 cp932 cp949 cp950 cp1006 cp1125 "
    "cp1250 cp1251 cp1252 cp1253 cp1254 cp1255 cp1256 cp1257 cp1258 iso8859-1 iso8859-2 iso8859-3 iso8859-4 iso8859-5 iso8859-6 iso8859-7 iso8859-8 "
    "iso8859-9 iso8859-10 iso8859-11 iso8859-13 iso8859-14 iso8859-15 iso8859-16").split())
_SVG_DE_FORA = "Imagens ou símbolos que o SVG busca fora dele, ou em formato que não seja PNG ou JPEG, ficaram de fora."
_SVG_COM_TEXTO = "O texto do desenho virou traços: aparece, mas a busca e a tarja por termo não o encontram. Faça o OCR antes de usá-las."
_DE_FORA = "O arquivo pede imagens, estilos ou páginas de fora dele, que não foram carregadas."


@dataclass(frozen=True)
class Preparado:
    formato: str
    endpoint: str
    campos: tuple[tuple[str, str], ...]
    arquivos: tuple[tuple[str, bytes, str], ...]  # nome neutro, conteúdo, tipo
    avisos: tuple[str, ...] = ()
    paginas: int | None = None  # quantas o PDF precisa ter, quando dá para saber
    anexos: tuple[tuple[str, bytes], ...] = ()  # os do e-mail que quem chama vai guardar no PDF ou salvar ao lado


def preparar(nome: str, dados: bytes, *, max_expandido: int = office.MAX_EXPANDIDO, tamanho_conteudo: int = 100,
             anexos: str = "listar", recusa: Callable[[bytes], str | None] | None = None) -> Preparado:
    """`tamanho_conteudo`: de 10 a 300%, o tamanho do conteúdo na folha; só as páginas HTML têm essa escolha.
    `anexos` (um de ANEXOS_DE_EMAIL) vale para e-mail; `recusa` diz por que um PDF anexado não pode ser guardado."""
    ext = PurePosixPath((nome or "").replace("\\", "/")).suffix.lower().lstrip(".")
    if ext not in FORMATOS:
        raise EntradaInvalida("Formatos aceitos: " + ", ".join(FORMATOS) + ".")
    if not dados:
        raise EntradaInvalida("O arquivo está vazio.")
    if anexos != "listar" and ext not in ("eml", "msg"):
        raise EntradaInvalida("A escolha do que fazer com os anexos vale só para e-mail.")
    if ext in ("html", "htm"):
        return _html(_texto_html(dados), tamanho_conteudo)
    if tamanho_conteudo != 100:
        raise EntradaInvalida("O tamanho do conteúdo vale só para página HTML.")
    if ext in ("eml", "msg"):
        pagina, avisos, escolhidos = (_do_eml if ext == "eml" else _do_outlook)(dados).montar(anexos, recusa)
        return _pagina(ext, pagina, avisos, anexos=escolhidos)
    if ext in ("md", "markdown"):
        texto = office._texto(dados)
        fora = _IMAGEM_MD.search(texto.decode()) or _pede_fora(texto.decode())
        return Preparado("md", "/api/v1/convert/markdown/pdf", (), (("entrada.md", texto, "text/markdown"),), (_DE_FORA,) if fora else ())
    if ext == "svg":
        limpo, avisos = _limpar_svg(dados)
        return Preparado("svg", "/api/v1/convert/svg/pdf", (("combineIntoSinglePdf", "false"),), (("entrada.svg", limpo, "image/svg+xml"),),
                         avisos, paginas=1)
    return (_epub if ext == "epub" else _cbz)(dados, max_expandido)


def converter(stirling: Stirling, p: Preparado) -> bytes:
    r = stirling.chamar(p.endpoint, [], list(p.campos), timeout_s=300, anexos=[("fileInput", n, d, t) for n, d, t in p.arquivos])
    if p.paginas is not None and info_paginas(r.conteudo)["paginas"] != p.paginas:
        raise ErroNucleo("falha_nucleo", "O PDF saiu com páginas a menos.")
    return r.conteudo


# ---------------------------------------------------------------------------- HTML
# As expressões deste módulo param no próximo "<" (ou equivalente) e não devolvem os espaços que leram ("*+"): dois "\s*" que
# disputam os mesmos espaços tornariam quadrática uma entrada feita para travar.
_ETIQUETA_QUE_BUSCA = re.compile(r"<(?:img|iframe|object|embed|video|audio|source|image|link)\b[^<>]*", re.I)
_ENTIDADE_ENORME = re.compile(r"&#[0-9]{100,}+;?+")
_BUSCA_FORA = re.compile(r"\s(?:src|srcset|data|(?:xlink:)?href)\s*+=\s*+[\"']?+\s*+(?!data:|#|cid:)[^\s>\"']", re.I)
_IMAGEM_MD = re.compile(r"!\[[^\[\]]*\]\((?!data:)")
_CHARSET = re.compile(rb"<meta[^>]+charset\s*+=\s*+[\"']?+\s*+([\w-]++)", re.I)


def unescape(texto: str) -> str:
    """`html.unescape` falha com números de mais de 4.300 dígitos; nenhum desse tamanho é um caractere."""
    return _unescape(_ENTIDADE_ENORME.sub("\ufffd", texto))


def _decodificar(dados: bytes, codificacao: str) -> str:
    """Só com as codificações de CODIFICACOES: o nome vem do arquivo. As outras dão LookupError, como as que não existem."""
    if len(codificacao) > 40 or "\0" in codificacao or codecs.lookup(codificacao).name not in CODIFICACOES:
        raise LookupError(codificacao[:40])
    return dados.decode(codificacao)


def _texto_html(dados: bytes) -> str:
    """Respeita a codificação declarada na página; sem ela, UTF-8 ou Windows-1252."""
    m = _CHARSET.search(dados[:4096])
    if m and not dados.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
        try:
            dados = _decodificar(dados, m.group(1).decode("ascii")).encode("utf-8")
        except (LookupError, UnicodeError):
            pass
    return office._texto(dados).decode("utf-8")


def _pede_fora(texto: str) -> bool:
    return any(_BUSCA_FORA.search(m.group(0)) for m in _ETIQUETA_QUE_BUSCA.finditer(texto))


def _html(texto: str, tamanho_conteudo: int = 100) -> Preparado:
    return _pagina("html", b"\xef\xbb\xbf" + texto.encode("utf-8"), (_DE_FORA,) if _pede_fora(texto) else (), tamanho_conteudo)


def _pagina(formato: str, conteudo: bytes, avisos: tuple[str, ...], tamanho_conteudo: int = 100, anexos: tuple = ()) -> Preparado:
    return Preparado(formato, "/api/v1/convert/html/pdf", (("zoom", f"{tamanho_conteudo / 100:g}"),), (("entrada.html", conteudo, "text/html"),), avisos,
                     anexos=anexos)


# ---------------------------------------------------------------------------- e-mail
_PERMITIDAS = frozenset("p br div span b strong i em u s strike h1 h2 h3 h4 h5 h6 ul ol li dl dt dd table caption thead tbody tfoot tr td th blockquote "
                        "pre code hr a img font center small big sub sup".split())
_VAZIAS = frozenset(("br", "hr", "img"))
_BLOCOS = frozenset("p div h1 h2 h3 h4 h5 h6 ul ol dl table blockquote pre hr center".split())
_DE_TABELA = frozenset("table caption thead tbody tfoot tr td th".split())
# Etiquetas que o autor pode deixar abertas: a próxima igual fecha a anterior, sem passar da barreira.
_FECHA_SOZINHA = {"li": ({"li"}, {"ul", "ol"}), "tr": ({"tr", "td", "th"}, {"table"}), "td": ({"td", "th"}, {"tr", "table"}), "th": ({"td", "th"}, {"tr", "table"}),
                  "dt": ({"dt", "dd"}, {"dl"}), "dd": ({"dt", "dd"}, {"dl"})}
_ATRIBUTOS = {"colspan": r"\d{1,3}", "rowspan": r"\d{1,3}", "align": r"[a-zA-Z]{1,10}", "valign": r"[a-zA-Z]{1,10}", "width": r"\d{1,5}%?", "height": r"\d{1,5}%?",
              "bgcolor": r"#?\w{1,20}", "color": r"#?\w{1,20}", "border": r"\d{1,2}", "cellpadding": r"\d{1,2}", "cellspacing": r"\d{1,2}", "start": r"\d{1,6}"}
_ESTILOS = frozenset(("color", "background-color", "font-weight", "font-style", "font-size", "text-align", "text-decoration"))
_OCULTO = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])", re.I)
MAX_NIVEIS = 60


_ETIQUETA = re.compile(r"""<(/?)([a-zA-Z][a-zA-Z0-9:]*+)((?:[^<>"']|"[^"<]*+"|'[^'<]*+')*+)>|<[!?][^<>]*+>?""")
_ATRIBUTO = re.compile(r"""([^\s=/"'<>]++)(?:\s*+=\s*+(?:"([^"]*+)"|'([^']*+)'|([^\s"'>]++)))?""")


class _Corpo:
    """Refaz o corpo do e-mail só com formatação simples e etiquetas fechadas: ele não encobre, esconde nem imita o
    cabeçalho que a plataforma escreve. Todo texto é mantido, inclusive o que estava oculto. A saída é contada enquanto
    cresce: uma imagem pequena citada mil vezes não pode ocupar a memória do servidor."""

    def __init__(self, coladas: dict[str, imagens.Imagem]) -> None:
        self.coladas, self.usadas = coladas, set()
        self.saida = bytearray()  # UTF-8
        self.pilha: list[str] = []
        self.externas = self.ilegiveis = 0
        self.oculto = False

    def ler(self, texto: str) -> bytearray:
        texto, i = _sem_comentarios(texto), 0
        sem_fim: set[str] = set()
        while m := _ETIQUETA.search(texto, i):
            self._texto(texto[i:m.start()])
            i, tag = m.end(), (m.group(2) or "").lower()
            if tag in ("script", "style", "title") and not m.group(1) and tag not in sem_fim:
                fim = re.compile(f"</{tag}", re.I).search(texto, i)
                if fim:
                    i = fim.start()
                else:
                    sem_fim.add(tag)
            elif tag and m.group(1):
                self._fechar(tag)
            elif tag:
                self._abrir(tag, {a.group(1).lower(): unescape(a.group(2) or a.group(3) or a.group(4) or "") for a in _ATRIBUTO.finditer(m.group(3))})
        self._texto(texto[i:])
        self._fechar_ate(0)
        return self.saida

    def ler_simples(self, texto: str) -> bytearray:
        """Corpo sem HTML: mantém as quebras de linha e o recuo."""
        _conferir_trecho(texto)
        for i, linha in enumerate(texto.replace("\r\n", "\n").expandtabs(4).split("\n")):
            conteudo = linha.lstrip(" ")
            recuo = len(linha) - len(conteudo)
            self._reservar(6 * recuo)
            self._emitir(("<br>" if i else "<p>") + "&nbsp;" * recuo + escape(conteudo))
        self._emitir("</p>")
        return self.saida

    def _reservar(self, n: int) -> None:
        if len(self.saida) + n > MAX_HTML_EMAIL:
            raise EntradaInvalida("O e-mail fica grande demais depois de montado: ele repete imagens ou tem texto em excesso.")

    def _emitir(self, trecho: str) -> None:
        novo = trecho.encode("utf-8")
        self._reservar(len(novo))
        self.saida += novo

    def _texto(self, bruto: str) -> None:
        _conferir_trecho(bruto)
        self._emitir(escape(unescape(bruto)))

    def _fechar_ate(self, i: int) -> None:
        while len(self.pilha) > i:
            self._emitir(f"</{self.pilha.pop()}>")

    def _abrir(self, tag: str, a: dict[str, str]) -> None:
        self.oculto |= "hidden" in a or bool(_OCULTO.search(a.get("style", "")))
        if tag == "img":
            self._imagem(a)
            return
        if tag not in _PERMITIDAS:
            return
        if tag in _BLOCOS and self.pilha and self.pilha[-1] == "p":
            self._fechar_ate(len(self.pilha) - 1)
        if tag in _FECHA_SOZINHA:
            fecha, barreira = _FECHA_SOZINHA[tag]
            alvo = None
            for i in range(len(self.pilha) - 1, -1, -1):
                if self.pilha[i] in barreira:
                    break
                if self.pilha[i] in fecha:
                    alvo = i
            if alvo is not None:
                self._fechar_ate(alvo)
        if tag not in _VAZIAS:
            if len(self.pilha) >= MAX_NIVEIS:
                return
            self.pilha.append(tag)
        self._emitir(f"<{tag}{self._atributos(tag, a)}>")

    def _atributos(self, tag: str, a: dict[str, str]) -> str:
        bons = [(k, v.strip()) for k, v in a.items() if k in _ATRIBUTOS and re.fullmatch(_ATRIBUTOS[k], v.strip())]
        if tag == "a" and re.match(r"(?:https?://|mailto:)", a.get("href", "").strip(), re.I):
            bons.append(("href", a["href"].strip()[:2000]))
        estilo = [(k.strip().lower(), v.strip()) for k, _, v in (d.partition(":") for d in a.get("style", "").split(";"))]
        estilo = [f"{k}:{v}" for k, v in estilo if k in _ESTILOS and re.fullmatch(r"[#\w\s.,%()+-]{1,60}", v) and "url" not in v.lower()]
        if estilo:
            bons.append(("style", ";".join(estilo)))
        return "".join(f' {k}="{escape(v)}"' for k, v in bons)

    def _imagem(self, a: dict[str, str]) -> None:
        origem, img = a.get("src", "").strip(), None
        if origem.lower().startswith("cid:"):
            self.usadas.add(origem[4:])
            img = self.coladas.get(origem[4:])
        elif origem.lower().startswith("data:"):
            try:
                img = _imagem_confiavel(base64.b64decode(origem.partition(",")[2], validate=False))
            except (imagens.ImagemInvalida, ValueError):
                img = None
        if img is not None:
            medidas = "".join(f' {k}="{a[k]}"' for k in ("width", "height") if re.fullmatch(_ATRIBUTOS[k], a.get(k, "")))
            self._reservar(4 * len(img.dados) // 3)
            self._emitir(f'<img src="data:{img.tipo};base64,{base64.b64encode(img.dados).decode("ascii")}"{medidas}>')
            return
        if origem.lower().startswith(("cid:", "data:")):
            self.ilegiveis += 1
        else:
            self.externas += 1
        if a.get("alt", "").strip():
            self._emitir(f"<i>[imagem: {escape(a['alt'].strip()[:200])}]</i>")

    def _fechar(self, tag: str) -> None:
        if tag not in self.pilha:
            return
        for i in range(len(self.pilha) - 1, -1, -1):
            if self.pilha[i] == tag:
                self._fechar_ate(i)
                return
            if self.pilha[i] in ("td", "th", "table") and tag not in _DE_TABELA:
                return  # fim solto dentro de uma célula não fecha o que está fora da tabela


def _conferir_trecho(texto: str) -> None:
    if len(texto) > MAX_TEXTO_EMAIL:
        raise EntradaInvalida("O e-mail tem texto demais para virar PDF.")


def _sem_comentarios(texto: str) -> str:
    partes, i = [], 0
    while (a := texto.find("<!--", i)) >= 0 and (b := texto.find("-->", a + 4)) >= 0:
        partes.append(texto[i:a])
        i = b + 3
    return "".join(partes) + texto[i:]


def _imagem_confiavel(dados: bytes) -> imagens.Imagem:
    return imagens.ler(dados, max_bytes=50 * 1024 * 1024, max_lado=12_000, max_pixels=60_000_000)


def _conteudo(parte) -> bytes:
    try:
        return parte.get_payload(decode=True) or b""
    except Exception:
        return b""


def _bytes_da_mensagem(m) -> tuple[int, bytes | None]:
    """Tamanho e conteúdo do e-mail anexado a outro."""
    # Dobrar de novo um cabeçalho enorme leva tempo quadrático: com eles, a mensagem é medida como veio.
    enorme = sum(len(str(v)) ** 2 for p in m.walk() for _, v in p.raw_items()) > MAX_CABECALHO ** 2
    try:
        dados = m.as_bytes(policy=m.policy.clone(refold_source="none") if enorme else None)
    except Exception:
        return sum(len(_conteudo(p)) for p in m.walk()), None
    return len(dados), dados


def _ler_texto(dados: bytes, *codificacoes: str | None) -> str:
    for codificacao in codificacoes:
        try:
            return _decodificar(dados, codificacao or "utf-8")
        except (LookupError, UnicodeError):
            continue
    return dados.decode("cp1252", "replace")


def _texto_da_parte(parte) -> str:
    return _ler_texto(_conteudo(parte), parte.get_content_charset(), "utf-8")


MAX_CABECALHO, MAX_PARTES_EMAIL = 20_000, 500
_PARTES_DEMAIS = "O e-mail tem partes demais ou um cabeçalho grande demais."
# Um "\r" sozinho também quebra a linha para a biblioteca de e-mail.
_ESTRUTURA = re.compile(rb"(?i)(?:\A|[\r\n])(?:content-[a-z-]{1,40}|mime-version):(?:[^\r\n]|(?:\r\n?|\n)[ \t])*+")


def _estrutura_enorme(dados: bytes) -> bool:
    """A biblioteca leva tempo quadrático em cada cabeçalho: juntos, eles não podem custar mais que um do tamanho máximo."""
    return sum((m.end() - m.start()) ** 2 for m in _ESTRUTURA.finditer(dados)) > MAX_CABECALHO ** 2


def _limpo(texto: str) -> str:
    """Uma linha, sem caracteres de controle, para o cabeçalho que a plataforma escreve."""
    return "".join(c for c in " ".join(texto.split()) if c.isprintable())[:5000]


def _cabecalho(m, nome: str) -> str:
    brutos = [str(v) for k, v in m.raw_items() if k.lower() == nome.lower()]
    try:  # a biblioteca leva tempo quadrático em cabeçalhos enormes: esses ficam como vieram
        valores = [str(v) for v in m.get_all(nome) or ()] if sum(map(len, brutos)) <= MAX_CABECALHO else brutos
    except Exception:
        valores = brutos
    return _limpo("; ".join(valores))


def _data(m) -> str:
    bruta = _cabecalho(m, "Date")
    try:
        if len(bruta) > 200:
            raise ValueError
        d = m["Date"].datetime
        fuso = d.strftime("%z")
        return f"{d:%d/%m/%Y %H:%M:%S} " + (f"(UTC{'−' if fuso[0] == '-' else '+'}{fuso[1:3]}:{fuso[3:5]})" if fuso else "(fuso não informado)")
    except Exception:
        return bruta or "não informada"


def _tamanho(n: int) -> str:
    return f"{n} bytes" if n < 1024 else f"{round(n / 1024)} KB" if n < 1024 ** 2 else f"{n / 1024 ** 2:.1f} MB".replace(".", ",")


@dataclass(frozen=True)
class _Anexo:
    rotulo: str           # como aparece na lista do fim
    arquivo: str          # com que nome é guardado
    tamanho: int | None
    dados: bytes | None   # None: não é um arquivo que se possa guardar
    cid: str = ""


@dataclass(frozen=True)
class _Email:
    """O que os dois formatos de mensagem têm em comum; a página é montada a partir daqui."""
    assunto: str
    campos: tuple[tuple[str, str], ...]
    corpo: str | None
    html: bool
    coladas: dict[str, imagens.Imagem]
    anexos: tuple[_Anexo, ...]
    avisos: tuple[str, ...] = ()

    def montar(self, destino: str, recusa: Callable[[bytes], str | None] | None) -> tuple[bytes, tuple[str, ...], tuple[tuple[str, bytes], ...]]:
        """Página com o cabeçalho (endereços completos e a hora), o corpo limpo e a lista de anexos; e os anexos que o `destino` pede."""
        avisos, usadas = list(self.avisos), set()
        if self.corpo is None:
            texto = b"<p><i>(mensagem sem texto)</i></p>"
        elif self.html:
            limpo = _Corpo(self.coladas)
            texto, usadas = limpo.ler(self.corpo), limpo.usadas
            if limpo.externas:
                avisos.append("1 imagem externa do e-mail não foi carregada." if limpo.externas == 1 else f"{limpo.externas} imagens externas do e-mail não foram carregadas.")
            if limpo.ilegiveis:
                avisos.append("1 imagem do e-mail não pôde ser lida." if limpo.ilegiveis == 1 else f"{limpo.ilegiveis} imagens do e-mail não puderam ser lidas.")
            if limpo.oculto:
                avisos.append("O e-mail tem trechos que estavam ocultos no original e aparecem no PDF.")
        else:
            texto = _Corpo(self.coladas).ler_simples(self.corpo)
        anexos = [a for a in self.anexos if not (a.cid and a.cid in usadas)]
        situacoes, escolhidos = _destinar(anexos, destino, recusa)
        if destino != "listar":
            fora = len(anexos) - len(escolhidos)
            if not anexos:
                avisos.append("O e-mail não tem anexos.")
            elif fora:
                um, varios = ("guardado", "guardados") if destino == "guardar" else ("salvo como documento", "salvos como documentos")
                avisos.append(f"{fora} {'anexo não foi ' + um if fora == 1 else 'anexos não foram ' + varios}. O motivo está na lista no fim do PDF.")
        lista = "".join(f"<li>{escape(a.rotulo)}" + ("" if a.tamanho is None else f" ({_tamanho(a.tamanho)})") + (f": {escape(s)}" if s else "") + "</li>"
                        for a, s in list(zip(anexos, situacoes))[:200])
        nota = "<p><i>Os anexos não fazem parte deste PDF.</i></p>" if destino == "listar" else ""
        antes = ("\ufeff<!doctype html><html><head><title>E-mail</title></head><body style=\"font-family:Arial,sans-serif;font-size:11pt\">"
                 f"<h1 style=\"font-size:16pt\">{escape(self.assunto or '(sem assunto)')}</h1>"
                 + "".join(f"<p style=\"margin:0\"><b>{n}:</b> {escape(v)}</p>" for n, v in self.campos if v) + "<hr><div>")
        depois = ("</div>" + (f"<hr><h2 style=\"font-size:12pt\">Anexos ({len(anexos)})</h2><ul>{lista}</ul>{nota}" if anexos else "") + "</body></html>")
        return b"".join((antes.encode("utf-8"), texto, depois.encode("utf-8"))), tuple(avisos), tuple(escolhidos)


def _destinar(anexos: list[_Anexo], destino: str, recusa) -> tuple[list[str], list[tuple[str, bytes]]]:
    """O que acontece com cada anexo (escrito na lista) e quais vão para o PDF ou para documentos. Anexo de e-mail é arquivo de
    fora como outro qualquer: tem limite de quantidade e de tamanho, e programa não é guardado."""
    if destino == "listar":
        return [""] * len(anexos), []
    situacoes, escolhidos, usados, total = [], [], set(), 0
    for a in anexos:
        nome = _nome_de_arquivo(a.arquivo)
        motivo = None
        if a.dados is None:
            motivo = "não é um arquivo que dê para separar da mensagem"
        elif not a.dados:
            motivo = "está vazio"
        elif len(escolhidos) >= regras_de_anexo.MAX_ARQUIVOS:
            motivo = f"o limite é de {regras_de_anexo.MAX_ARQUIVOS} anexos"
        elif destino == "salvar":
            if b"%PDF-" not in a.dados[:1024]:
                motivo = "não é PDF"
            elif recusa is not None:
                motivo = recusa(a.dados)
        else:
            try:
                regras_de_anexo.validar_nome(nome)
            except regras_de_anexo.PedidoInvalido:
                motivo = "programas, scripts e arquivos com macros não são guardados"
            if motivo is None and recusa is not None and b"%PDF-" in a.dados[:1024]:   # a regra de entrada vale também para o que vai dentro
                motivo = recusa(a.dados)
            if motivo is None and total + len(a.dados) > regras_de_anexo.MAX_TOTAL:
                motivo = f"os anexos guardados somam no máximo {regras_de_anexo.MAX_TOTAL // (1024 * 1024)} MB"
        if motivo:
            situacoes.append(("não guardado: " if destino == "guardar" else "não salvo: ") + motivo.rstrip("."))
            continue
        base, ponto, ext = nome.rpartition(".")
        n = 2
        while nome.casefold() in usados:
            nome = f"{base or ext} ({n}){ponto + ext if base else ''}"
            n += 1
        usados.add(nome.casefold())
        total += len(a.dados)
        escolhidos.append((nome, a.dados))
        situacoes.append("guardado dentro deste PDF" if destino == "guardar" else "salvo como documento à parte")
    return situacoes, escolhidos


def _nome_de_arquivo(nome: str) -> str:
    """O nome veio do remetente: sem caminho, sem caracteres invisíveis ou reservados, com até 150 caracteres."""
    nome = "".join("_" if c in '/\\:*?"<>|' else c for c in unicodedata.normalize("NFC", nome) if not unicodedata.category(c).startswith("C"))
    nome = nome.strip(" .")
    if len(nome) > 140:
        base, ponto, ext = nome.rpartition(".")
        nome = base[:130] + ponto + ext[:9] if ponto else nome[:140]
    return nome or "anexo"


def _do_eml(dados: bytes) -> _Email:
    try:
        return _ler_eml(dados)
    except RecursionError:
        raise EntradaInvalida("O e-mail tem níveis demais, um dentro do outro.") from None


def _ler_mensagem(dados: bytes) -> EmailMessage:
    """Conta as partes enquanto a biblioteca as cria: um só separador pode delimitar milhões delas."""
    criadas = 0

    def nova(policy) -> EmailMessage:
        nonlocal criadas
        criadas += 1
        if criadas > MAX_PARTES_EMAIL + 1:  # a biblioteca cria uma a mais, de prova
            raise EntradaInvalida(_PARTES_DEMAIS)
        return EmailMessage(policy=policy)

    return message_from_bytes(dados, nova, policy=policy.default)


def _ler_eml(dados: bytes) -> _Email:
    if b"\x00" in dados[:4096]:
        raise EntradaInvalida("O arquivo não é uma mensagem de e-mail (.eml).")
    if dados.count(b"boundary=") > MAX_PARTES_EMAIL or _estrutura_enorme(dados):
        raise EntradaInvalida(_PARTES_DEMAIS)
    m = _ler_mensagem(dados)
    if not any(_cabecalho(m, h) for h in ("From", "Subject", "Date", "Received")):
        raise EntradaInvalida("O arquivo não é uma mensagem de e-mail (.eml).")
    try:
        corpo = m.get_body(preferencelist=("html", "plain"))
    except Exception:
        corpo = None
    partes: list = []

    def percorrer(parte) -> None:
        if parte.get_content_type() == "message/rfc822" or not parte.is_multipart():
            partes.append(parte)
            return
        for filha in parte.iter_parts() if hasattr(parte, "iter_parts") else parte.get_payload():
            percorrer(filha)

    percorrer(m)
    coladas = {}
    for p in partes:
        cid = str(p.get("Content-ID", "")).strip().strip("<>")
        if cid:
            try:
                coladas[cid] = _imagem_confiavel(_conteudo(p))
            except imagens.ImagemInvalida:
                pass
    anexados = []
    for p in partes:
        anexo = p.get_content_disposition() == "attachment" or p.get_filename() or p.get_content_type() == "message/rfc822"
        if p is corpo or (not anexo and p.get_content_maintype() == "text"):
            continue
        cid = str(p.get("Content-ID", "")).strip().strip("<>")
        if p.get_content_type() == "message/rfc822":
            interna = p.get_payload(0) if p.is_multipart() else p
            assunto = _cabecalho(interna, "Subject")
            tamanho, conteudo = _bytes_da_mensagem(interna)
            anexados.append(_Anexo("E-mail anexado: " + (assunto or "sem assunto"), p.get_filename() or f"{assunto[:100] or 'mensagem'}.eml",
                                   tamanho, conteudo, cid))
        else:
            nome = " ".join((p.get_filename() or "sem nome").split())[:200]
            conteudo = _conteudo(p)
            arquivo = p.get_filename() or "anexo" + (mimetypes.guess_extension(p.get_content_type()) or "")
            anexados.append(_Anexo(nome, arquivo, len(conteudo), conteudo, cid))
    campos = (("De", _cabecalho(m, "From")), ("Responder a", _cabecalho(m, "Reply-To")), ("Para", _cabecalho(m, "To")), ("Cc", _cabecalho(m, "Cc")),
              ("Cco", _cabecalho(m, "Bcc")), ("Data", _data(m)), ("Identificador", _cabecalho(m, "Message-ID")))
    return _Email(_cabecalho(m, "Subject"), campos, None if corpo is None else _texto_da_parte(corpo),
                  corpo is not None and corpo.get_content_type() == "text/html", coladas, tuple(anexados))


_INICIO_DE_CABECALHO = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,60}:", re.M)


def _cabecalhos_do_transporte(texto: str) -> EmailMessage:
    """Os cabeçalhos guardados dentro do .msg; o Outlook às vezes põe uma linha de título antes deles."""
    inicio = _INICIO_DE_CABECALHO.search(texto, 0, 2000)
    texto = texto[inicio.start():] if inicio and len(texto) <= 200_000 else ""
    if _estrutura_enorme(texto.encode("utf-8", "replace")):
        texto = ""
    return HeaderParser(EmailMessage, policy=policy.default).parsestr(texto)


def _do_outlook(dados: bytes) -> _Email:
    try:
        m = msg.ler(dados)
    except msg.MsgInvalida as ex:
        raise EntradaInvalida(str(ex)) from None
    h = _cabecalhos_do_transporte(m.cabecalhos)
    avisos = []
    corpo, html = m.texto, False
    if m.html is not None:
        declarada = _CHARSET.search(m.html[:4096])
        # O código gravado na mensagem falta ou erra mais que o próprio texto: letra acentuada que forma UTF-8 válido é UTF-8
        certo = [] if m.html.isascii() else ["utf-8"]
        corpo, html = _ler_texto(m.html, *certo, msg.nome_de_codigo(m.pagina_codigo), declarada and declarada.group(1).decode("ascii"), "utf-8"), True
    elif m.rtf and m.texto:
        avisos.append("Se a mensagem tinha formatação, ela não aparece: o Outlook a guardou num formato que não é lido.")
    elif m.rtf:
        raise EntradaInvalida("O texto desta mensagem está só num formato do Outlook que não é lido. Abra no Outlook e salve como HTML, "
                              "ou imprima em PDF.")
    coladas = {}
    for a in m.anexos:
        if a.cid and a.dados:
            try:
                coladas[a.cid] = _imagem_confiavel(a.dados)
            except imagens.ImagemInvalida:
                pass
    data = _data(h) if _cabecalho(h, "Date") else f"{m.enviada:%d/%m/%Y %H:%M:%S} (UTC+00:00)" if m.enviada else "não informada"
    campos = (("De", _cabecalho(h, "From") or _limpo(m.remetente)), ("Responder a", _cabecalho(h, "Reply-To")),
              ("Para", _cabecalho(h, "To") or _limpo("; ".join(m.para))), ("Cc", _cabecalho(h, "Cc") or _limpo("; ".join(m.cc))),
              ("Cco", _cabecalho(h, "Bcc") or _limpo("; ".join(m.cco))), ("Data", data),
              ("Identificador", _cabecalho(h, "Message-ID") or _limpo(m.identificador)))
    anexados = tuple(_Anexo(_limpo(a.nome)[:200] or "sem nome", a.nome, None if a.dados is None else len(a.dados), a.dados, a.cid) for a in m.anexos)
    return _Email(_limpo(m.assunto) or _cabecalho(h, "Subject"), campos, corpo, html, coladas, anexados, tuple(avisos))


# ---------------------------------------------------------------------------- SVG
_SVG = "http://www.w3.org/2000/svg"
_XLINK = "http://www.w3.org/1999/xlink"
_SEM_LUGAR = frozenset(("script", "foreignObject", "iframe", "object", "embed", "audio", "video", "handler", "listener", "set", "animate", "animateMotion",
                        "animateTransform", "animateColor", "metadata"))
_PT = {"": 0.75, "px": 0.75, "pt": 1.0, "pc": 12.0, "in": 72.0, "cm": 72 / 2.54, "mm": 72 / 25.4}
_MEDIDA = re.compile(r"\s*+(\d++(?:\.\d*+)?|\.\d++)\s*+(px|pt|pc|in|cm|mm|)\s*+")
_URL_FORA = re.compile(r"url\s*+\((?![\"']?\s*+#)[^)]*+\)?", re.I)  # espaço antes das aspas conta como endereço de fora
# Sem o fim não é uma referência, mas o trecho é consumido, para que "url(#url(#url(#…" seja lido uma vez só; a leitura
# recomeça no "url(" que ainda possa ser uma.
_URL_INTERNA = re.compile(r"url\s*+\(\s*+[\"']?+\s*+#(?:([^\"')\s]*+)(\s*+[\"']?+\s*+\))|(?:(?!url(?:\s|\([\s\"']))[^\"')\s])*+)", re.I)
_EXIGE_HREF = frozenset(("image", "use", "feImage", "textPath", "tref", "mpath"))
_REGRA_ARROBA = re.compile(r"@[^;{}@]*+(?:;|\{(?:[^{}]|\{[^{}]*+\})*+\}|$)")
MAX_ELEMENTOS, MAX_NIVEIS_SVG, MAX_DESENHADOS = 200_000, 200, 300_000
ET.register_namespace("", _SVG)
ET.register_namespace("xlink", _XLINK)


def _css_limpo(css: str) -> str:
    """Sem regras "@" (importação, fontes) nem endereços. O que não dá para ler com segurança é descartado inteiro."""
    css = _REGRA_ARROBA.sub(" ", re.sub(r"/\*(?:.*?\*/|.*$)", " ", css, flags=re.S))
    return "" if "@" in css or "\\" in css else _URL_FORA.sub("none", css)


def _manter(pai: ET.Element, fica: list[bool]) -> None:
    """Deixa só os filhos marcados e mantém o texto que vem depois dos outros, que pertence ao pai. A lista é refeita uma
    vez: tirar um por um levaria tempo quadrático."""
    ficam: list[ET.Element] = []
    soltos: list[str] = []

    def juntar() -> None:
        if soltos and ficam:
            ficam[-1].tail = (ficam[-1].tail or "") + "".join(soltos)
        elif soltos:
            pai.text = (pai.text or "") + "".join(soltos)
        soltos.clear()

    for f, manter in zip(list(pai), fica, strict=True):
        if manter:
            juntar()
            ficam.append(f)
        elif f.tail:
            soltos.append(f.tail)
    juntar()
    if len(ficam) != len(pai):
        pai[:] = ficam


def _href(e: ET.Element) -> str:
    return (e.get("href") or e.get(f"{{{_XLINK}}}href") or "").strip()


def limpar_svg(dados: bytes) -> bytes:
    return _limpar_svg(dados)[0]


def _limpar_svg(dados: bytes) -> tuple[bytes, tuple[str, ...]]:
    """SVG refeito só com desenho: sem scripts, animações, HTML embutido nem endereços, no tamanho físico pedido. O segundo
    valor são os avisos para quem enviou."""
    def tipo_do_documento(nome, sistema, publico, interno) -> None:
        if interno:
            raise EntradaInvalida("O SVG declara entidades próprias, o que não é aceito. Salve como “SVG simples” e envie de novo.")

    total = nivel = 0

    def abrir(nome, atributos) -> None:  # conta tudo, até o que será retirado, antes de a árvore ocupar a memória
        nonlocal total, nivel
        total, nivel = total + 1, nivel + 1
        if nivel > MAX_NIVEIS_SVG or total > MAX_ELEMENTOS:
            raise EntradaInvalida("O SVG tem elementos demais ou níveis demais, um dentro do outro.")

    def fechar(nome) -> None:
        nonlocal nivel
        nivel -= 1

    leitor = expat.ParserCreate()
    leitor.StartDoctypeDeclHandler = tipo_do_documento
    leitor.StartElementHandler, leitor.EndElementHandler = abrir, fechar
    try:
        leitor.Parse(dados, True)
        raiz = ET.fromstring(dados)
    except (expat.ExpatError, ET.ParseError, ValueError, LookupError) as e:
        if isinstance(e, EntradaInvalida):
            raise
        raise EntradaInvalida("O conteúdo do arquivo não é SVG válido.") from None
    if raiz.tag != f"{{{_SVG}}}svg":
        raise EntradaInvalida("O conteúdo do arquivo não é SVG válido.")
    por_id, faltou = {}, False

    def tem_lugar(f: ET.Element) -> bool:
        espaco, _, local = str(f.tag).rpartition("}")
        return espaco == "{" + _SVG and local not in _SEM_LUGAR

    def limpar(e: ET.Element) -> bool:
        """Limpa o elemento e diz se ele fica."""
        nonlocal faltou
        for k, v in list(e.attrib.items()):
            local = k.rpartition("}")[2].lower()
            if local == "href":
                bom = v.strip().startswith("#") or _imagem_embutida(v)
            elif local == "style":
                e.set(k, novo := _css_limpo(v))
                bom = bool(novo.strip())
            else:
                bom = not local.startswith("on") and local != "base" and not _URL_FORA.search(v) and not ("url" in v.lower() and "\\" in v)
            if not bom:
                del e.attrib[k]
        tipo = e.tag.rpartition("}")[2]
        if tipo in _EXIGE_HREF and (not _href(e) or (tipo == "image" and _href(e).startswith("#"))):  # sem endereço, o núcleo recusa o desenho inteiro
            faltou = True
            return False
        if e.tag == f"{{{_SVG}}}style":
            e.text = _css_limpo("".join(e.itertext()))
            e[:] = []
        _manter(e, [tem_lugar(f) and limpar(f) for f in e])
        if e.get("id"):
            por_id.setdefault(e.get("id"), e)
        return True

    limpar(raiz)
    _soltar_quebradas(raiz, por_id)
    _conferir_repeticoes(raiz, por_id)
    _dimensionar(raiz)
    tem_texto = any("".join(t.itertext()).strip() for t in raiz.iter(f"{{{_SVG}}}text"))
    return (ET.tostring(raiz, encoding="utf-8", xml_declaration=True),
            (*((_SVG_DE_FORA,) if faltou else ()), *((_SVG_COM_TEXTO,) if tem_texto else ())))


def _soltar_quebradas(raiz: ET.Element, por_id: dict[str, ET.Element]) -> None:
    """Referência a um identificador que não existe: o navegador a ignora, e o núcleo recusaria o desenho."""
    def soltar(texto: str) -> str:
        return _URL_INTERNA.sub(lambda m: m.group(0) if m.group(2) is None or m.group(1) in por_id else "none", texto)

    for e in raiz.iter():
        _manter(e, [not (f.tag.rpartition("}")[2] in _EXIGE_HREF and _href(f).startswith("#") and _href(f)[1:] not in por_id) for f in e])
        for k, v in list(e.attrib.items()):
            if k.rpartition("}")[2] == "href" and v.strip().startswith("#") and v.strip()[1:] not in por_id:
                del e.attrib[k]
            elif "url" in v.lower():
                e.set(k, soltar(v))
        if e.tag == f"{{{_SVG}}}style" and e.text:
            e.text = soltar(e.text)


def _imagem_embutida(valor: str) -> bool:
    m = re.match(r"\s*data:image/(?:png|jpe?g);base64,", valor, re.I)
    try:
        return bool(m and _imagem_confiavel(base64.b64decode(valor[m.end():], validate=False)))
    except (imagens.ImagemInvalida, ValueError):
        return False


def _conferir_repeticoes(raiz: ET.Element, por_id: dict[str, ET.Element]) -> None:
    """Um <use> dentro do outro multiplica o desenho: conta quantos elementos apareceriam de fato."""
    contas: dict[int, int] = {}
    demais = EntradaInvalida("O SVG tem repetições demais (<use> dentro de <use>).")

    def contar(e: ET.Element, nivel: int) -> int:
        if id(e) in contas:
            return contas[id(e)]
        if nivel > 2 * MAX_NIVEIS_SVG:
            raise demais
        contas[id(e)] = 0  # referência circular não conta de novo
        n = 1
        for f in e:
            n += contar(f, nivel + 1)
        if e.tag == f"{{{_SVG}}}use":
            alvo = por_id.get(_href(e)[1:])
            n += contar(alvo, nivel + 1) if alvo is not None else 0
        if n > MAX_DESENHADOS:
            raise demais
        contas[id(e)] = n
        return n

    contar(raiz, 0)


def _dimensionar(raiz: ET.Element) -> None:
    """O núcleo usa a largura e a altura como pontos, sem converter a unidade, e faz página de 1 ponto quando faltam."""
    def medida(nome: str) -> tuple[float, float] | None:  # (valor em px, valor em pontos)
        m = _MEDIDA.fullmatch(raiz.get(nome, ""))
        pontos = float(m.group(1)) * _PT[m.group(2)] if m else 0
        return (pontos / 0.75, pontos) if pontos > 0 else None

    try:
        caixa = [float(v) for v in re.split(r"[\s,]+", raiz.get("viewBox", "").strip())]
        caixa = caixa if len(caixa) == 4 and caixa[2] > 0 and caixa[3] > 0 else None
    except ValueError:
        caixa = None
    larg, alt = medida("width"), medida("height")
    if caixa:
        if larg and not alt:
            alt = tuple(v * caixa[3] / caixa[2] for v in larg)
        elif alt and not larg:
            larg = tuple(v * caixa[2] / caixa[3] for v in alt)
        elif not larg:
            larg, alt = (caixa[2], caixa[2] * 0.75), (caixa[3], caixa[3] * 0.75)
    else:  # sem medida nenhuma: uma folha A4
        larg, alt = larg or (793.7, 595.3), alt or (1122.5, 841.9)
        raiz.set("viewBox", f"0 0 {larg[0]:g} {alt[0]:g}")
    escala = min(1.0, MAX_PONTOS / max(larg[1], alt[1]))
    raiz.set("width", f"{max(1.0, larg[1] * escala):.3f}")
    raiz.set("height", f"{max(1.0, alt[1] * escala):.3f}")


# ---------------------------------------------------------------------------- EPUB e CBZ
_SO_FONTES = {b"http://www.idpf.org/2008/embedding", b"http://ns.adobe.com/pdf/enc#RC"}


def _epub(dados: bytes, max_expandido: int) -> Preparado:
    with office.abrir_pacote("epub", dados, max_expandido) as z:
        nomes = set(z.namelist())
        if "mimetype" not in nomes or z.read("mimetype").strip() != b"application/epub+zip" or "META-INF/container.xml" not in nomes:
            raise zipfile.BadZipFile
        cifra = z.read("META-INF/encryption.xml") if "META-INF/encryption.xml" in nomes else b""
        if "META-INF/rights.xml" in nomes or set(re.findall(rb"Algorithm\s*=\s*[\"']([^\"']+)", cifra)) - _SO_FONTES:
            raise EntradaInvalida("O livro tem proteção contra cópia (DRM) e não pode ser convertido.")
    return Preparado("epub", "/api/v1/convert/ebook/pdf", (("includeTableOfContents", "false"), ("includePageNumbers", "false"), ("optimizeForEbook", "false")),
                     (("entrada.epub", dados, "application/epub+zip"),))


_EXTENSOES_IMAGEM = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".avif", ".jxl")


def _cbz(dados: bytes, max_expandido: int) -> Preparado:
    paginas = []
    with office.abrir_pacote("cbz", dados, max_expandido) as z:
        nomes = sorted((n for n in z.namelist() if n.lower().endswith(_EXTENSOES_IMAGEM) and not n.startswith("__MACOSX/") and not PurePosixPath(n).name.startswith(".")),
                       key=chave_natural)
        if not nomes:
            raise EntradaInvalida("O arquivo .cbz não tem nenhuma imagem.")
        if len(nomes) > MAX_IMAGENS:
            raise EntradaInvalida(f"O arquivo .cbz tem {len(nomes)} imagens; o máximo é {MAX_IMAGENS}.")
        for i, n in enumerate(nomes, 1):
            try:
                img = _imagem_confiavel(z.read(n))
            except imagens.ImagemInvalida as e:
                raise EntradaInvalida(f"A {i}.ª imagem não pôde ser usada: {e}") from None
            paginas.append((f"imagem-{i:03d}.{img.extensao}", img.dados, img.tipo))
    return Preparado("cbz", "/api/v1/convert/img/pdf", (("fitOption", "maintainAspectRatio"), ("colorType", "color"), ("autoRotate", "true")),
                     tuple(paginas), paginas=len(paginas))
