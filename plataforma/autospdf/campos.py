"""O que está preenchido nos campos de formulário (AcroForm) de uma página: o texto e o desenho.

O valor de um campo não faz parte do conteúdo da página, e nem todo programa grava o desenho dele: pede que o leitor o faça (/NeedAppearances), ou não diz
nada. Os leitores de PDF fazem. O núcleo não faz: o valor sumiria da página vista, da que vira imagem e da comparação. O texto da página também não o traz.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from pypdf import PageObject, PdfWriter
from pypdf.generic import (ArrayObject, ByteStringObject, DecodedStreamObject, DictionaryObject, FloatObject, IndirectObject, NameObject, NullObject, NumberObject,
                           RectangleObject, StreamObject, TextStringObject, create_string_object)
from pypdf.generic._appearance_stream import TextStreamAppearance

logging.getLogger("pypdf.generic._appearance_stream").setLevel(logging.ERROR)   # o aviso de letra que falta na fonte traz o valor inteiro do campo

_OCULTA = 2 | 32   # Hidden, NoView
_VARIAS_LINHAS, _SENHA, _RADIO, _BOTAO, _LISTA_ABERTA, _PENTE = 1 << 12, 1 << 13, 1 << 15, 1 << 16, 1 << 17, 1 << 24
_NIVEIS = 32       # a árvore vem do documento: nada de seguir ciclos
MAX_DESENHOS = 20_000   # campos lidos de novo ou desenhados por documento, a uns 2 ms cada
MAX_LETRAS = 20_000     # do valor, só no desenho: nem na folha inteira caberiam
_FONTE = re.compile(rb"/([^\s/<>\[\]()]+)\s+(-?[\d.]+)\s+Tf")
_NOME_CURTO = re.compile(r"[\w\[\]#.-]+(?: [\w\[\]#.-]+){0,3}")


class CamposDemais(Exception):
    """O documento tem mais campos sem desenho do que o razoável."""


class Campo(NamedTuple):
    anotacao: DictionaryObject
    tipo: str        # /Tx, /Ch ou /Btn
    marcas: int      # /Ff
    valor: str       # como a pessoa lê; nunca vazio
    estado: str      # da caixa e da opção, o nome do desenho marcado


def _obj(v: Any) -> Any:
    v = v.get_object() if v is not None else None
    return None if isinstance(v, NullObject) else v


def _dic(v: Any) -> DictionaryObject:
    v = _obj(v)
    return v if isinstance(v, DictionaryObject) else DictionaryObject()


def _lista(v: Any) -> list:
    v = _obj(v)
    return list(v) if isinstance(v, ArrayObject) else []


def _inteiro(v: Any) -> int:
    v = _obj(v)
    return int(v) if isinstance(v, (int, float)) else 0


def _herdado(a: DictionaryObject, chave: str) -> Any:
    for _ in range(_NIVEIS):
        if (v := _obj(a.get(chave))) is not None:
            return v
        if not (a := _dic(a.get("/Parent"))):
            break
    return None


def _escrito(v: Any) -> str:
    v = _obj(v)
    if isinstance(v, StreamObject):   # texto longo pode vir num fluxo
        v = create_string_object(v.get_data())
    if isinstance(v, bytes):
        v = v.decode("cp1252", "replace")
    if isinstance(v, NameObject):
        v = v[1:]
    return str(v).replace("\r\n", "\n").replace("\r", "\n") if isinstance(v, (str, int, float)) else ""


class Formulario:
    """O formulário de um documento, para ler e desenhar os campos de cada página dele. `leitor`: um PdfReader ou um PdfWriter."""

    def __init__(self, leitor) -> None:
        try:
            self._acro = _dic(leitor.root_object.get("/AcroForm"))
        except Exception:   # o pypdf lança de tudo num PDF estranho
            self._acro = DictionaryObject()
        self.tem = bool(_lista(self._acro.get("/Fields")))
        pedido = _obj(self._acro.get("/NeedAppearances"))
        self._refazer = bool(getattr(pedido, "value", False))   # o BooleanObject é sempre verdadeiro; o valor dele, não
        self._fontes: tuple[PdfWriter, dict[str, IndirectObject]] | None = None
        self._gasto = 0

    # ------------------------------------------------------------------------ o que se lê
    def preenchidos(self, pagina: DictionaryObject) -> Iterator[Campo]:
        """Os campos à vista que têm valor, na ordem da página. O estragado não impede a leitura dos outros."""
        for item in _lista(pagina.get("/Annots")) if self.tem else ():
            if (c := self._campo(item)) is not None:
                yield c

    def _campo(self, item: Any) -> Campo | None:
        try:
            a = _obj(item)
            if not isinstance(a, DictionaryObject) or a.get("/Subtype") != "/Widget" or _inteiro(a.get("/F")) & _OCULTA:
                return None
            tipo, marcas, estado = _herdado(a, "/FT"), _inteiro(_herdado(a, "/Ff")), ""
            if tipo == "/Btn" and not marcas & _BOTAO:
                bruto = _obj(a.get("/AS"))
                if bruto is None and not marcas & _RADIO:   # sem desenho para escolher, nem todo programa escreve o estado
                    bruto = _herdado(a, "/V")
                estado = _escrito(bruto)
                valor = "" if estado in ("", "Off") else self._opcao(a, estado) if marcas & _RADIO else "marcado"
            elif tipo == "/Tx" and not marcas & _SENHA or tipo == "/Ch":
                bruto = _herdado(a, "/V")
                partes = [_escrito(x) for x in (bruto if isinstance(bruto, ArrayObject) else [bruto])]
                if tipo == "/Ch":
                    rotulos = {_escrito(par[0]): _escrito(par[1]) for par in map(_lista, _lista(_herdado(a, "/Opt"))) if len(par) == 2}
                    partes = [rotulos.get(x) or x for x in partes]
                valor = "\n".join(x for x in partes if x.strip())
            else:
                return None
            return Campo(a, str(tipo), marcas, valor, estado) if valor.strip() else None
        except Exception:
            return None

    @staticmethod
    def _opcao(a: DictionaryObject, estado: str) -> str:
        """O estado pode ser só o número da opção, com os nomes à parte."""
        nomes = _lista(_herdado(a, "/Opt"))
        return (_escrito(nomes[int(estado)]) if estado.isdecimal() and int(estado) < len(nomes) else "") or estado

    def linhas(self, pagina: DictionaryObject, dicas: bool) -> Iterator[str]:
        """O que está preenchido, uma linha por campo, com o nome dele. `dicas`: vale a descrição do campo, quando há. Ela não aparece na página: quem
        entrega o texto ao assistente de IA não a pede, e do nome só vai o que é curto."""
        for c in self.preenchidos(pagina):
            nome = _escrito(_herdado(c.anotacao, "/TU")).strip() if dicas else ""
            if not nome:
                nome = _escrito(_herdado(c.anotacao, "/T")).strip()
                nome = nome if dicas or len(nome) <= 40 and _NOME_CURTO.fullmatch(nome) else ""
            yield " ".join((f"{nome.rstrip(' :')}: " if nome else "").split() + c.valor.split())

    # ------------------------------------------------------------------------ o desenho
    def _falta(self, c: Campo) -> bool:
        n = _obj(_dic(c.anotacao.get("/AP")).get("/N"))
        if c.tipo == "/Btn":
            return not isinstance(n, DictionaryObject)
        if not isinstance(n, StreamObject) or "/BBox" not in n:
            return True
        return self._refazer and not self._mostra(n, c.valor)

    def _gastar(self) -> None:
        self._gasto += 1
        if self._gasto > MAX_DESENHOS:
            raise CamposDemais()

    def _mostra(self, desenho: StreamObject, valor: str) -> bool:
        """O desenho gravado pode ser de um valor antigo. Conta só letra e algarismo, porque o número costuma sair formatado."""
        def essencia(texto: str) -> str:
            return "".join(x for x in texto.casefold() if x.isalnum())
        self._gastar()
        try:
            return essencia(valor) in essencia(PageObject().extract_xform_text(desenho))
        except Exception:
            return False

    def falta_desenho(self, pagina: DictionaryObject) -> bool:
        return any(self._falta(c) for c in self.preenchidos(pagina))

    def pronta(self, w: PdfWriter, a: DictionaryObject) -> DictionaryObject:
        """A anotação como está ou, se é um campo preenchido sem desenho, uma cópia dela com ele, gravado em `w`."""
        c = self._campo(a) if self.tem else None
        if c is None or not self._falta(c):
            return a
        self._gastar()
        try:
            desenho = self._sinal(c) if c.tipo == "/Btn" else self._letras(w, c)
        except Exception:   # sem desenho o campo fica como veio
            return a
        nova = DictionaryObject({NameObject(k): a.raw_get(k) for k in a})
        feito = w._add_object(desenho)
        if c.tipo == "/Btn":
            nova[NameObject("/AS")] = NameObject("/" + c.estado)
            feito = DictionaryObject({NameObject("/" + c.estado): feito})
        nova[NameObject("/AP")] = DictionaryObject({NameObject("/N"): feito})
        return nova

    @staticmethod
    def _medidas(a: DictionaryObject) -> tuple[float, float]:
        x0, y0, x1, y1 = (float(_obj(v)) for v in _lista(a.get("/Rect")))
        largura, altura = abs(x1 - x0), abs(y1 - y0)
        if not (1 <= largura <= 20_000 and 1 <= altura <= 20_000):
            raise ValueError("campo sem tamanho")
        return largura, altura

    def _sinal(self, c: Campo) -> StreamObject:
        """Um X na caixa, um ponto cheio na opção: iguais em qualquer giro da página."""
        largura, altura = self._medidas(c.anotacao)
        lado = min(largura, altura)
        x, y, r = largura / 2, altura / 2, lado * (.25 if c.marcas & _RADIO else .3)
        if c.marcas & _RADIO:   # traço curto de pontas redondas: um círculo
            traco = f"1 J {2 * r:.3f} w {x:.3f} {y:.3f} m {x + .001:.3f} {y:.3f} l S"
        else:
            traco = f"{lado * .1:.3f} w {x - r:.3f} {y - r:.3f} m {x + r:.3f} {y + r:.3f} l {x - r:.3f} {y + r:.3f} m {x + r:.3f} {y - r:.3f} l S"
        s = DecodedStreamObject()
        s.set_data(f"q 0 G {traco} Q".encode("ascii"))
        s.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"),
                  NameObject("/BBox"): RectangleObject((0, 0, largura, altura)), NameObject("/Resources"): DictionaryObject()})
        return s

    def _letras(self, w: PdfWriter, c: Campo) -> StreamObject:
        a, (largura, altura) = c.anotacao, self._medidas(c.anotacao)
        da = _herdado(a, "/DA") or _obj(self._acro.get("/DA"))
        da = da.original_bytes if isinstance(da, (TextStringObject, ByteStringObject)) else b""
        if not (fonte := _FONTE.search(da)):
            da, fonte = b"/Helv 0 Tf " + da, _FONTE.match(b"/Helv 0 Tf")
        nome, tamanho = fonte[1].decode("latin-1"), max(0.0, float(fonte[2]))
        giro = _inteiro(_dic(_herdado(a, "/MK")).get("/R")) % 360
        if giro in (90, 270):
            largura, altura = altura, largura
        varias = bool(c.marcas & _VARIAS_LINHAS or c.tipo == "/Ch" and "\n" in c.valor)
        maximo = _inteiro(_herdado(a, "/MaxLen"))
        pente = bool(c.marcas & _PENTE and not varias and maximo > 0)
        texto = (c.valor if varias else " ".join(c.valor.split("\n")))[:MAX_LETRAS]
        for recursos in (self._recursos(w, nome), DictionaryObject()):   # a fonte estragada não impede o desenho: vale a Helvetica
            try:
                if tamanho and not pente:
                    _, medida = TextStreamAppearance._find_annotation_font_resource("/" + nome, DictionaryObject(), recursos, texto)
                    linhas = _quebrar(texto, lambda t: medida.get_text_width(t) * tamanho / 1000, largura - 6) if varias else [texto]   # noqa: B023
                    if len(linhas) * tamanho * 1.2 > altura if varias else medida.get_text_width(texto) * tamanho / 1000 > largura - 4:
                        da = da[:fonte.start(2)] + b"0" + da[fonte.end(2):]   # no tamanho pedido não cabe: o que couber, para nada ficar de fora
                    else:
                        texto = "\n".join(linhas)
                return self._gerar(w, a, da, texto, recursos, giro, (_VARIAS_LINHAS if varias else 0) | (_PENTE if pente else 0), maximo)
            except Exception:
                if not recursos:
                    raise
        raise ValueError("campo sem desenho")

    def _gerar(self, w: PdfWriter, a: DictionaryObject, da: bytes, texto: str, recursos: DictionaryObject, giro: int, marcas: int, maximo: int) -> StreamObject:
        """O pypdf recebe um campo refeito só com o que foi conferido."""
        mk, bs = _dic(_herdado(a, "/MK")), _dic(_herdado(a, "/BS"))
        cores = {NameObject(k): ArrayObject([FloatObject(float(v)) for v in _lista(mk.get(k))]) for k in ("/BC", "/BG") if k in mk}
        espessura = _obj(bs.get("/W")) if "/W" in bs else 1
        alinhado = _herdado(a, "/Q")
        campo = DictionaryObject({
            NameObject("/FT"): NameObject("/Tx"), NameObject("/Ff"): NumberObject(marcas), NameObject("/V"): TextStringObject(texto),
            NameObject("/DA"): create_string_object(da), NameObject("/Rect"): RectangleObject([float(_obj(v)) for v in _lista(a.get("/Rect"))]),
            NameObject("/Q"): NumberObject(alinhado if alinhado in (0, 1, 2) else 0), NameObject("/MaxLen"): NumberObject(maximo),
            NameObject("/MK"): DictionaryObject({**cores, NameObject("/R"): NumberObject(giro)}),
            NameObject("/BS"): DictionaryObject({NameObject("/W"): NumberObject(min(10, max(0, int(espessura)))) if isinstance(espessura, (int, float)) else NumberObject(1)})})
        folha = PageObject()
        folha[NameObject("/Rotate")] = NumberObject(giro)   # o pypdf troca largura e altura pelo giro da página; o que vale é o do campo
        return TextStreamAppearance.from_text_annotation(w, folha, False, recursos, campo, campo)

    def _recursos(self, w: PdfWriter, nome: str) -> DictionaryObject:
        """Só a fonte deste campo, copiada para `w`."""
        if self._fontes is None or self._fontes[0] is not w:
            self._fontes = w, {}
        prontas = self._fontes[1]
        if nome not in prontas:
            fonte = _dic(_dic(_dic(self._acro.get("/DR")).get("/Font")).get("/" + nome))
            if not fonte:
                return DictionaryObject()
            copia = fonte.clone(w)
            prontas[nome] = copia.indirect_reference or w._add_object(copia)
        return DictionaryObject({NameObject("/DR"): DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/" + nome): prontas[nome]})})})


def _quebrar(texto: str, medir, largura: float) -> list[str]:
    """As linhas do texto na largura do campo. O pypdf só quebra quando escolhe o tamanho da letra."""
    saida: list[str] = []
    for paragrafo in texto.split("\n"):
        atual = ""
        for palavra in paragrafo.split(" "):
            junto = f"{atual} {palavra}" if atual else palavra
            if atual and medir(junto) > largura:
                saida.append(atual)
                atual = palavra
            else:
                atual = junto
        saida.append(atual)
    return saida
