"""Preparo e recorte de páginas, com pypdf.

O núcleo redesenha cada página como um formulário e ignora /Rotate, CropBox e anotações (medido em 2026-12-20: páginas
giradas saem esticadas; carimbos e campos preenchidos somem). Por isso as páginas são "fixadas" aqui antes de ir ao
núcleo. O recorte é próprio porque o do núcleo perde links e rotação.
"""
from __future__ import annotations

import io

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject, RectangleObject, StreamObject

from .campos import CamposDemais, Formulario
from .ferramentas_pdf import ErroPdf, _caixa, _cantos, _leitor, _para_pagina_sem_rotacao, _rotacao, info_paginas

MAX_ALTURA_PAGINA = 14_400  # em pontos; leitores comuns não abrem páginas maiores
MAX_ANOTACOES = 300_000  # anotações somadas de todas as páginas ao fixá-las; a mesma anotação conta em cada página
MAX_CONTEUDO = 300 * 1024 * 1024  # conteúdo descomprimido das folhas de sobreposição, somado
MAX_COPIAS = 5_000_000  # itens de recursos e de conteúdo copiados para as páginas, somados
_OCULTA = 2 | 32  # sinalizadores Hidden e NoView de uma anotação
_CAIXAS_EXTRAS = ("/BleedBox", "/TrimBox", "/ArtBox")
Area = tuple[float, float, float, float]  # x, y, largura, altura em frações da página exibida, a partir do topo esquerdo
_MM = 72 / 25.4
_PAPEIS = {"A0": (841, 1189), "A1": (594, 841), "A2": (420, 594), "A3": (297, 420), "A4": (210, 297), "A5": (148, 210), "A6": (105, 148),
           "LETTER": (215.9, 279.4), "LEGAL": (215.9, 355.6)}  # em milímetros


def ja_no_tamanho(info: dict, params: dict) -> bool:
    """Se "Mudar tamanho da página" não mudaria nada. O núcleo refaz o documento do zero: sem isto, um PDF em A4 perderia links, marcadores,
    comentários e anexos para continuar em A4."""
    if float(params["escala"]) != 100 or info["unidades"]:
        return False
    if params["tamanho"] == "KEEP":
        return True
    livre = params["tamanho"] == "CUSTOM"
    menor, maior = (v * _MM for v in ((params["largura"], params["altura"]) if livre else _PAPEIS[params["tamanho"]]))
    for medidas in info["tamanhos"]:
        if not livre and params["orientacao"] != "PORTRAIT":
            medidas = sorted(medidas) if params["orientacao"] == "auto" else medidas[::-1]
        if abs(medidas[0] - menor) > 1 or abs(medidas[1] - maior) > 1:   # há quem grave A4 como 595 x 842
            return False
    return True


def expandir_paginas(texto: str, n: int) -> str:
    """Troca "pares", "impares" e "8-" (da 8 até o fim) por números, na ordem em que estão. O núcleo descarta em silêncio o que não entende."""
    partes: list[str] = []
    for parte in texto.split(","):
        if parte in ("pares", "impares"):
            numeros = range(2 if parte == "pares" else 1, n + 1, 2)
            if not numeros:
                raise ErroPdf("pagina_inexistente", "O PDF tem uma página só: não há páginas pares.")
            partes += map(str, numeros)
        elif parte.endswith("-"):
            if not 1 <= int(parte[:-1]) <= n:
                raise ErroPdf("pagina_inexistente", f"A página {int(parte[:-1])} não existe: o PDF tem {n} página(s).")
            partes.append(f"{parte}{n}")
        else:
            partes.append(parte)
    return ",".join(partes)


def lista_paginas(texto: str | None, n: int) -> list[int]:
    """"all" ou "1,3-5" em números de página (a partir de 1), sem repetição e em ordem crescente."""
    if not texto or texto.strip().lower() == "all":
        return list(range(1, n + 1))
    paginas: set[int] = set()
    for parte in expandir_paginas(texto, n).split(","):
        a, _, b = parte.partition("-")
        ini, fim = sorted((int(a), int(b or a)))
        if ini < 1 or fim > n:
            raise ErroPdf("pagina_inexistente", f"A página {fim if fim > n else ini} não existe: o PDF tem {n} página(s).")
        paginas.update(range(ini, fim + 1))
    return sorted(paginas)


def _gravar(escritor: PdfWriter) -> bytes:
    saida = io.BytesIO()
    escritor.write(saida)
    return saida.getvalue()


def _editar(dados: bytes, acao, mensagem: str) -> bytes:
    """Aplica `acao(escritor)` a uma cópia do documento inteiro (marcadores, formulário e anexos continuam)."""
    leitor = _leitor(dados)
    try:
        return _gravar(_com(leitor, acao))
    except ErroPdf:
        raise
    except Exception:
        raise ErroPdf("pdf_ilegivel", mensagem) from None


def _com(leitor, acao) -> PdfWriter:
    escritor = PdfWriter(clone_from=leitor)
    acao(escritor)
    return escritor


def altura_total(dados: bytes) -> float:
    return sum(h for _, h in info_paginas(dados)["tamanhos"])


def girar(dados: bytes, paginas: list[int], angulo: int) -> bytes:
    def acao(w: PdfWriter) -> None:
        for numero in paginas:
            w.pages[numero - 1].rotate(angulo)

    return _editar(dados, acao, "Não foi possível girar as páginas deste PDF.") if paginas else dados


# ---------------------------------------------------------------------------- recorte
def recortar(dados: bytes, areas: dict[int, Area]) -> bytes:
    """Muda só as caixas das páginas indicadas. Links, campos, marcadores e rotação continuam; o que ficou fora também."""
    def acao(w: PdfWriter) -> None:
        for numero, area in areas.items():
            p = w.pages[numero - 1]
            x0, y0, larg, alt = _caixa(p)
            fx, fy, fw, fh = _para_pagina_sem_rotacao(_rotacao(p), *area)
            caixa = (x0 + fx * larg, y0 + (1 - fy - fh) * alt, x0 + (fx + fw) * larg, y0 + (1 - fy) * alt)
            for nome in _CAIXAS_EXTRAS:
                p.pop(nome, None)
            p[NameObject("/MediaBox")] = RectangleObject(caixa)
            p[NameObject("/CropBox")] = RectangleObject(caixa)

    return _editar(dados, acao, "Não foi possível recortar as páginas deste PDF.")


def areas_por_medidas(tamanhos: list[list[float]], paginas: list[int], cortar: tuple[float, float, float, float],
                      unidades: dict[int, float] | None = None) -> dict[int, Area]:
    """A área que fica em cada página depois de cortar (em cima, embaixo, à esquerda, à direita), em pontos e como a página aparece. `unidades`: quantos
    pontos vale cada unidade, nas páginas em que não é um."""
    cima, baixo, esquerda, direita = cortar
    areas: dict[int, Area] = {}
    for n in paginas:
        largura, altura = (v * (unidades or {}).get(n, 1) for v in tamanhos[n - 1])
        fica_l, fica_a = largura - esquerda - direita, altura - cima - baixo
        if fica_l < 10 or fica_a < 10:
            raise ErroPdf("medidas_demais", f"Na página {n}, que mede {largura * 25.4 / 72:.0f} x {altura * 25.4 / 72:.0f} mm, essas medidas "
                                            "não deixam nada. Diminua o que será cortado.")
        areas[n] = (esquerda / largura, cima / altura, fica_l / largura, fica_a / altura)
    return areas


def areas_de_conteudo(fixado: bytes, recortado: bytes, folga: float) -> dict[int, Area]:
    """Compara as páginas fixadas com as recortadas automaticamente pelo núcleo e devolve a área de cada uma, com folga em
    pontos. Páginas sem conteúdo detectado ficam de fora."""
    areas: dict[int, Area] = {}
    for i, (a, b) in enumerate(zip(_leitor(fixado).pages, _leitor(recortado).pages), 1):
        x0, y0, larg, alt = _caixa(a)
        bx, by, bw, bh = _caixa(b)
        if bw < 2 or bh < 2:
            continue
        esq, dir_ = max(0.0, bx - x0 - folga), min(larg, bx - x0 + bw + folga)
        baixo, cima = max(0.0, by - y0 - folga), min(alt, by - y0 + bh + folga)
        areas[i] = (esq / larg, (alt - cima) / alt, (dir_ - esq) / larg, (cima - baixo) / alt)
    return areas


# ---------------------------------------------------------------------------- páginas fixadas
def tem_campos(dados: bytes) -> bool:
    return Formulario(_leitor(dados)).tem


def com_desenho(dados: bytes) -> bytes:
    """Desenha o campo preenchido que não traz o próprio desenho (campos.py), para o valor não sumir quando a página é desenhada. Se não falta nenhum, ou o
    arquivo não abre sem senha, devolve os mesmos bytes."""
    def acao(w: PdfWriter) -> None:
        formulario = Formulario(w)
        for p in w.pages:
            lista = p.get("/Annots")
            lista = lista.get_object() if lista is not None else None
            for a in (x.get_object() for x in lista) if isinstance(lista, ArrayObject) else ():
                if isinstance(a, DictionaryObject) and (pronta := formulario.pronta(w, a)) is not a:
                    a.update(pronta)

    try:
        try:
            leitor = _leitor(dados)
            formulario = Formulario(leitor)
            if not formulario.tem or not any(map(formulario.falta_desenho, leitor.pages)):
                return dados
        except CamposDemais:
            raise
        except Exception:   # o pypdf lança de tudo num PDF estranho, e quem pediu tem a própria mensagem para ele
            return dados
        return _gravar(_com(leitor, acao))
    except CamposDemais:
        raise ErroPdf("campos_demais", "Este PDF tem campos de formulário demais para mostrar o que está preenchido neles. Divida o arquivo e tente com uma "
                                       "parte.") from None
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível preparar os campos de formulário deste PDF.") from None


def _aparencia(anotacao, ocultas: bool = False) -> StreamObject | None:
    """Desenho normal (/AP /N) de uma anotação visível; com `ocultas`, o da que a tela não mostra também."""
    if not isinstance(anotacao, DictionaryObject) or anotacao.get("/Subtype") == "/Popup" or not ocultas and int(anotacao.get("/F", 0)) & _OCULTA:
        return None
    ap = anotacao.get("/AP")
    n = ap.get_object().get("/N") if ap is not None else None
    n = n.get_object() if n is not None else None
    if isinstance(n, DictionaryObject) and not isinstance(n, StreamObject):  # um desenho por estado (caixas de seleção)
        n = n.get(anotacao.get("/AS"))
        n = n.get_object() if n is not None else None
    return n if isinstance(n, StreamObject) and "/BBox" in n and "/Rect" in anotacao else None


def tem_anotacao_visivel(pagina) -> bool:
    """Se há comentário, carimbo, traço ou campo à vista. Link não conta, nem a janela de uma nota."""
    lista = pagina.get("/Annots")
    lista = lista.get_object() if lista is not None else None
    for item in lista if isinstance(lista, ArrayObject) else ():
        a = item.get_object()
        if _aparencia(a) is not None:
            return True
        if isinstance(a, DictionaryObject) and a.get("/Subtype") not in (None, "/Link", "/Popup", "/Widget") and not int(a.get("/F", 0)) & _OCULTA:
            return True   # sem desenho próprio, cada leitor desenha o seu
    return False


def _matriz_da_anotacao(aparencia: StreamObject, retangulo) -> tuple[float, ...] | None:
    """Matriz que leva a aparência ao retângulo da anotação (ISO 32000-1, 12.5.5)."""
    b = [float(v) for v in aparencia["/BBox"][:4]]
    m = [float(v) for v in aparencia.get("/Matrix", (1, 0, 0, 1, 0, 0))[:6]]
    cantos = [(x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5]) for x in (b[0], b[2]) for y in (b[1], b[3])]
    xs, ys = [c[0] for c in cantos], [c[1] for c in cantos]
    larg, alt = max(xs) - min(xs), max(ys) - min(ys)
    r = [float(v) for v in retangulo[:4]]
    rw, rh = abs(r[2] - r[0]), abs(r[3] - r[1])
    if min(larg, alt, rw, rh) <= 0:
        return None
    sx, sy = rw / larg, rh / alt
    return sx, 0, 0, sy, min(r[0], r[2]) - min(xs) * sx, min(r[1], r[3]) - min(ys) * sy


def _cm(m) -> bytes:
    return (" ".join(f"{v:.5f}" for v in m) + " cm\n").encode("ascii")


def _fluxo(w: PdfWriter, dados: bytes):
    s = DecodedStreamObject()
    s.set_data(dados)
    return w._add_object(s)


class _Contagem:
    """Totais do documento inteiro: páginas podem apontar para as mesmas anotações, recursos e conteúdos."""

    def __init__(self) -> None:
        self.anotacoes = self.copias = 0

    def somar_anotacoes(self, n: int) -> None:
        self.anotacoes += n
        if self.anotacoes > MAX_ANOTACOES:
            raise ErroPdf("anotacoes_demais", f"Este PDF tem mais de {MAX_ANOTACOES} anotações somadas nas páginas. Divida-o antes de usar esta função.")

    def somar_copias(self, n: int) -> None:
        self.copias += n
        if self.copias > MAX_COPIAS:
            raise ErroPdf("pdf_complexo", "As páginas deste PDF compartilham recursos demais para serem preparadas. Divida-o antes de usar esta função.")


def _xobjetos(pagina, contagem: _Contagem) -> DictionaryObject:
    """Dicionário /XObject só desta página (cópia rasa), para acrescentar desenhos sem mexer em recursos compartilhados."""
    atual = pagina.get("/Resources")
    atual = atual.get_object() if atual is not None else {}
    contagem.somar_copias(len(atual))
    recursos = DictionaryObject(atual)
    xo = recursos.get("/XObject")
    xo = xo.get_object() if xo is not None else {}
    contagem.somar_copias(len(xo))
    recursos[NameObject("/XObject")] = DictionaryObject(xo)
    pagina[NameObject("/Resources")] = recursos
    return recursos["/XObject"]


def _fixar_pagina(w: PdfWriter, p, em_pe: bool, contagem: _Contagem) -> bool:
    rot, (x0, y0, larg, alt) = _rotacao(p), _caixa(p)
    vista = (alt, larg) if rot in (90, 270) else (larg, alt)
    virar = em_pe and vista[0] > vista[1]
    if virar:
        rot, vista = (rot + 90) % 360, (vista[1], vista[0])
    m = {0: (1, 0, 0, 1, -x0, -y0), 90: (0, -1, 1, 0, -y0, x0 + larg), 180: (-1, 0, 0, -1, x0 + larg, y0 + alt),
         270: (0, 1, -1, 0, y0 + alt, -x0)}[rot]
    desenhos, xobjetos = [], None
    anotacoes = p.get("/Annots")
    anotacoes = anotacoes.get_object() if anotacoes is not None else ()
    contagem.somar_anotacoes(len(anotacoes))
    for j, ref in enumerate(anotacoes):
        anotacao = ref.get_object()
        ap = _aparencia(anotacao)
        matriz = _matriz_da_anotacao(ap, anotacao["/Rect"]) if ap is not None else None
        if matriz is None:
            continue
        xobjetos = _xobjetos(p, contagem) if xobjetos is None else xobjetos
        ap[NameObject("/Type")], ap[NameObject("/Subtype")] = NameObject("/XObject"), NameObject("/Form")
        xobjetos[NameObject(f"/AutosPDFAn{j}")] = ap.indirect_reference or w._add_object(ap)
        desenhos.append(b"q " + _cm(matriz) + f"/AutosPDFAn{j} Do Q\n".encode("ascii"))
    p.pop("/Annots", None)
    if desenhos or m != (1, 0, 0, 1, 0, 0):
        partes: list = []
        if "/Contents" in p:
            bruto = p["/Contents"]
            contagem.somar_copias(len(bruto) if isinstance(bruto, ArrayObject) else 1)
            partes = list(bruto) if isinstance(bruto, ArrayObject) else [p.raw_get("/Contents")]
        p[NameObject("/Contents")] = ArrayObject(
            [_fluxo(w, b"q " + _cm(m) + b"q\n"), *partes, _fluxo(w, b"\nQ\n" + b"".join(desenhos) + b"Q\n")])
    for nome in _CAIXAS_EXTRAS:
        p.pop(nome, None)
    p[NameObject("/Rotate")] = NumberObject(0)   # escrito, e não tirado: o grupo de páginas pode ter outro para ela herdar
    p[NameObject("/MediaBox")] = RectangleObject((0, 0, *vista))
    p[NameObject("/CropBox")] = RectangleObject((0, 0, *vista))
    return virar


def vista_diferente(dados: bytes) -> bool:
    """Alguma página aparece de um jeito e está gravada de outro: girada, ou só com uma parte à mostra."""
    return any(_rotacao(p) or _caixa(p) != (x0, y0, x1 - x0, y1 - y0) for p in _leitor(dados).pages for x0, y0, x1, y1 in (_cantos(p.mediabox),))


def fixar_paginas(dados: bytes, em_pe: bool = False) -> tuple[bytes, list[int]]:
    """Deixa cada página como ela aparece na tela: a rotação entra no conteúdo, a área visível passa a começar em (0, 0)
    e os desenhos das anotações viram conteúdo. Com `em_pe`, páginas deitadas são postas em pé; devolve os números delas,
    para que `girar(…, 270)` as deite de novo depois."""
    viradas: list[int] = []

    def acao(w: PdfWriter) -> None:
        contagem = _Contagem()
        viradas.extend(n for n, p in enumerate(w.pages, 1) if _fixar_pagina(w, p, em_pe, contagem))

    return _editar(dados, acao, "Não foi possível preparar as páginas deste PDF."), viradas


def fundir_anotacoes(dados: bytes, quais: dict[int, set[int]]) -> tuple[bytes, bool]:
    """O desenho das anotações indicadas (página → posições em /Annots) passa a ser conteúdo da página; as outras, o giro e as caixas ficam como estão.
    Elas saem do arquivo com tudo o que guardavam: o texto da nota, o valor do campo, a assinatura. Devolve também se saiu alguma assinatura."""
    assinaturas: list[bool] = []

    def acao(w: PdfWriter) -> None:
        contagem = _Contagem()
        for n, posicoes in quais.items():
            p = w.pages[n - 1]
            lista = p["/Annots"].get_object()
            contagem.somar_anotacoes(len(lista))
            xobjetos, desenhos, saem = _xobjetos(p, contagem), [], []
            for j in sorted(posicoes):
                anotacao = lista[j].get_object()
                desenho = _aparencia(anotacao)
                matriz = _matriz_da_anotacao(desenho, anotacao["/Rect"]) if desenho is not None else None
                if matriz is not None:
                    desenho[NameObject("/Type")], desenho[NameObject("/Subtype")] = NameObject("/XObject"), NameObject("/Form")
                    xobjetos[NameObject(f"/AutosPDFAn{j}")] = desenho.indirect_reference or w._add_object(desenho)
                    desenhos.append(b"q " + _cm(matriz) + f"/AutosPDFAn{j} Do Q\n".encode("ascii"))
                saem.append(anotacao)
            bruto = p.raw_get("/Contents") if "/Contents" in p else None
            partes = list(bruto.get_object()) if bruto is not None and isinstance(bruto.get_object(), ArrayObject) else [bruto] if bruto is not None else []
            contagem.somar_copias(len(partes))
            p[NameObject("/Contents")] = ArrayObject([_fluxo(w, b"q\n"), *partes, _fluxo(w, b"\nQ\n" + b"".join(desenhos))])
            fora = {id(a) for a in saem}
            for item in lista:   # a janela da nota e a resposta a ela apontam para o que sai
                outra = item.get_object()
                if isinstance(outra, DictionaryObject) and outra.get("/Subtype") == "/Popup" and _qual(outra.get("/Parent")) in fora:
                    saem.append(outra)
                elif isinstance(outra, DictionaryObject) and _qual(outra.get("/IRT")) in fora:
                    outra.pop("/IRT")
            fora = {id(a) for a in saem}
            p[NameObject("/Annots")] = ArrayObject([x for x in lista if _qual(x) not in fora])
            for a in saem:
                if a.get("/Subtype") == "/Widget":
                    _tirar_campo(w, a, assinaturas)
                a.clear()   # quem ainda aponta para ela, como a estrutura de acessibilidade, encontra um objeto vazio
        if any(assinaturas):
            for chave in ("/Perms", "/DSS"):   # as permissões e os certificados da assinatura que saiu
                w.root_object.pop(chave, None)

    return _editar(dados, acao, "Não foi possível preparar os carimbos e campos deste PDF."), any(assinaturas)


def _qual(valor) -> int | None:
    return id(valor.get_object()) if valor is not None else None


def _tirar_campo(w: PdfWriter, parte: DictionaryObject, assinaturas: list[bool]) -> None:
    """Tira do formulário o desenho e, se era o último do campo, o campo: o valor dele continuaria no arquivo."""
    formulario = w.root_object.get("/AcroForm")
    formulario = formulario.get_object() if formulario is not None else DictionaryObject()
    formulario.pop("/XFA", None)   # a mesma ficha em outro formato, com os valores
    for _ in range(32):
        valor = parte.get("/V")
        valor = valor.get_object() if valor is not None else None
        if isinstance(valor, DictionaryObject) and "/ByteRange" in valor:
            assinaturas.append(True)
            formulario.pop("/SigFlags", None)
            valor.clear()
        dono = parte.get("/Parent")
        dono = dono.get_object() if dono is not None else None
        lista = dono.get("/Kids") if dono is not None else formulario.get("/Fields")
        lista = lista.get_object() if lista is not None else ArrayObject()
        for i in reversed([i for i, x in enumerate(lista) if x.get_object() is parte]):
            del lista[i]
        parte.clear()
        if dono is None or len(lista):
            return
        parte = dono


# ---------------------------------------------------------------------------- imagem que ocupa a página
A4 = (595.27563, 841.8898)   # a medida do núcleo
MAX_LADO_PAGINA = 14_400
# Para onde vai cada ponto (u, v) da imagem gravada, com a origem embaixo à esquerda, conforme o campo Orientation do TIFF: (x, y) no lugar dela
_ORIENTACAO = {1: ("u", "v"), 2: ("-u", "v"), 3: ("-u", "-v"), 4: ("u", "-v"), 5: ("-v", "-u"), 6: ("v", "-u"), 7: ("v", "u"), 8: ("-v", "u")}


def assentar_imagens(dados: bytes, quadros: list, ajuste: str, deitar: bool) -> bytes:
    """Cada página é uma imagem que o núcleo pôs como estava gravada. As que têm orientação ou pontos não quadrados (`imagens.Quadro`) são desenhadas de novo,
    com a mesma regra de medida e de lugar. None: a página fica como está."""
    def acao(w: PdfWriter) -> None:
        if len(w.pages) != len(quadros):
            raise ErroPdf("pdf_ilegivel", "")
        for p, q in zip(w.pages, quadros):
            if q is None or q.como_esta:
                continue
            nome, = (k for k, x in p["/Resources"]["/XObject"].get_object().items() if x.get_object().get("/Subtype") == "/Image")
            largura, altura = q.vista
            if ajuste == "fitDocumentToImage":
                vezes = min(1.0, MAX_LADO_PAGINA / max(largura, altura))
                folha = (largura * vezes, altura * vezes)
            else:
                folha = A4[::-1] if deitar and largura > altura else A4
            vezes = min(folha[0] / largura, folha[1] / altura)
            w1, h1 = (largura * vezes, altura * vezes) if ajuste == "maintainAspectRatio" else folha
            x0, y0 = (folha[0] - w1) / 2, (folha[1] - h1) / 2
            em_x, em_y = _ORIENTACAO[q.orientacao]
            sinal_x, sinal_y = -1 if em_x[0] == "-" else 1, -1 if em_y[0] == "-" else 1
            a, c = (sinal_x * w1, 0) if em_x[-1] == "u" else (0, sinal_x * w1)
            b, d = (sinal_y * h1, 0) if em_y[-1] == "u" else (0, sinal_y * h1)
            matriz = (a, b, c, d, x0 + (w1 if sinal_x < 0 else 0), y0 + (h1 if sinal_y < 0 else 0))
            p[NameObject("/Contents")] = _fluxo(w, b"q " + _cm(matriz) + f"{nome} Do Q".encode("ascii"))
            p.mediabox = p.cropbox = RectangleObject((0, 0, *folha))

    return _editar(dados, acao, "Não foi possível acertar a posição das imagens do TIFF.")


# ---------------------------------------------------------------------------- sobreposição
def folhas_de_sobreposicao(base: bytes, sobre: bytes, repetir: bool) -> bytes:
    """Um PDF com uma folha para cada página da base, na medida e na rotação dela: a sobreposição aparece em pé, centrada e
    ajustada à página. Sem `repetir`, as folhas que sobram ficam vazias. `sobre` já vem com as páginas fixadas."""
    destino, origem = _leitor(base), _leitor(sobre)
    try:
        w = PdfWriter()
        formas, total = [], 0
        for p in origem.pages:
            conteudo, recursos = p.get_contents(), p.get("/Resources")
            _, _, larg, alt = _caixa(p)
            forma = DecodedStreamObject()
            forma.set_data(conteudo.get_data() if conteudo is not None else b"")
            total += len(forma.get_data())
            if total > MAX_CONTEUDO:
                raise ErroPdf("pdf_complexo", "O conteúdo do PDF de sobreposição é grande demais. Use um arquivo com menos páginas.")
            forma.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"),
                          NameObject("/BBox"): RectangleObject((0, 0, larg, alt)),
                          NameObject("/Resources"): recursos.get_object().clone(w) if recursos is not None else DictionaryObject()})
            formas.append((w._add_object(forma), larg, alt))
        for i, p in enumerate(destino.pages):
            caixa = [float(v) for v in p.mediabox]
            folha = w.add_blank_page(abs(caixa[2] - caixa[0]), abs(caixa[3] - caixa[1]))
            folha[NameObject("/MediaBox")] = RectangleObject(caixa)
            desenho = b""
            if repetir or i < len(formas):
                ref, larg, alt = formas[i % len(formas)]
                rot, (x0, y0, w0, h0) = _rotacao(p), _caixa(p)
                vw, vh = (h0, w0) if rot in (90, 270) else (w0, h0)
                s = min(vw / larg, vh / alt)
                dx, dy = (vw - larg * s) / 2, (vh - alt * s) / 2
                m = {0: (s, 0, 0, s, x0 + dx, y0 + dy), 90: (0, s, -s, 0, x0 + w0 - dy, y0 + dx),
                     180: (-s, 0, 0, -s, x0 + w0 - dx, y0 + h0 - dy), 270: (0, -s, s, 0, x0 + dy, y0 + h0 - dx)}[rot]
                folha[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/Folha"): ref})})
                desenho = b"q " + _cm(m) + b"/Folha Do Q\n"
            folha[NameObject("/Contents")] = _fluxo(w, desenho)
        return _gravar(w)
    except ErroPdf:
        raise
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível preparar o PDF de sobreposição.") from None
