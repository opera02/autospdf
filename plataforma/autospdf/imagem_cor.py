"""Imagem e cor (PDF-30): o que mandar ao núcleo e como conferir o resultado com um leitor independente (pypdf).

O núcleo faz o trabalho; aqui ficam a tradução dos parâmetros em português para os campos do núcleo, a montagem das
chamadas (uma por grupo de páginas, quando a medida da imagem ou o giro dependem da página), o lugar do que ele desenha nas páginas
giradas e recortadas, os nomes neutros dos arquivos extraídos e as conferências: o texto que deveria ficar ficou, as páginas que não
deviam mudar não mudaram, a imagem apareceu onde foi pedida.
"""

from __future__ import annotations

import base64
import io
import math
import re
import struct
import unicodedata
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from functools import partial

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, ContentStream

from . import cabecalhos, catalogo, imagens, medida_texto, pdf_util, protecao, servicos
from .adaptadores.stirling import ErroNucleo
from .ferramentas_pdf import ErroPdf, _caixa, _rotacao, paginas_so_texto

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
MAX_MEMBROS = 20_000   # um processo digitalizado de 600 MB tem milhares de páginas, com uma imagem em cada
MAX_CHAMADAS_IMAGEM = 50  # pedidos diferentes ao núcleo para pôr uma imagem no documento

OPERACOES_PDF = {"remover_imagens", "adicionar_imagem", "carimbo_texto", "carimbo_qr", "marca_dagua_imagem", "cores", "efeito_digitalizacao"}
OPERACOES_ARQUIVO = {"extrair_imagens", "separar_fotos"}

_MAPAS = {  # parâmetro em português → (campo do núcleo, valores)
    "cores": {
        "modo": ("replaceAndInvertOption", {"alto_contraste": "HIGH_CONTRAST_COLOR", "personalizado": "CUSTOM_COLOR",
                                            "inverter_tudo": "FULL_INVERSION", "cmyk": "COLOR_SPACE_CONVERSION"}),
        "combinacao": ("highContrastColorCombination", {"branco_no_preto": "WHITE_TEXT_ON_BLACK", "preto_no_branco": "BLACK_TEXT_ON_WHITE",
                                                        "amarelo_no_preto": "YELLOW_TEXT_ON_BLACK", "verde_no_preto": "GREEN_TEXT_ON_BLACK"}),
    },
    "efeito_digitalizacao": {
        "qualidade": ("quality", {"alta": "high", "media": "medium", "baixa": "low"}),
        "rotacao": ("rotation", {"nenhuma": "none", "leve": "slight", "moderada": "moderate", "forte": "severe"}),
        "cores": ("colorspace", {"cinza": "grayscale", "colorido": "color"}),
    },
}
_DESLOCADO = "O carimbo foi deslocado para não sair da página."
_IMAGEM_DESLOCADA = "A imagem foi deslocada para não sair da página."
_MARGEM = {"small": 0.02, "medium": 0.035, "large": 0.05, "x-large": 0.075}  # fração de (largura + altura) / 2, como no núcleo; na numeração, da largura
_LETRA = (0.72, 0.22)   # quanto se desenha de fato acima e abaixo da linha de base, em vezes o tamanho: a fonte reserva mais


# ---------------------------------------------------------------------------------------------- leitura
def _ler(dados: bytes) -> PdfReader:
    try:
        return PdfReader(pdf_util.como_arquivo(dados))
    except Exception as e:  # noqa: BLE001
        raise ErroPdf("pdf_ilegivel", "Não foi possível ler o PDF.") from e


def imagens_da_pagina(pg, limite: int = 4096) -> int:
    """Imagens (XObject de imagem) que a página usa, inclusive dentro de formulários XObject; cada objeto conta uma vez."""
    vistos: set = set()
    n = 0
    pilha = [pg.get("/Resources")]
    while pilha and len(vistos) < limite:
        rec = pilha.pop()
        if rec is None:
            continue
        xo = rec.get_object().get("/XObject")
        if xo is None:
            continue
        for ref in xo.get_object().values():
            chave = (ref.idnum, ref.generation) if hasattr(ref, "idnum") else id(ref)
            if chave in vistos:
                continue
            vistos.add(chave)
            obj = ref.get_object()
            tipo = obj.get("/Subtype")
            if tipo == "/Image":
                n += 1
            elif tipo == "/Form":
                pilha.append(obj.get("/Resources"))
    return n


def _textos(r: PdfReader) -> list[str]:
    saida = []
    for p in paginas_so_texto(r):
        try:
            saida.append(p.extract_text() or "")
        except Exception:  # noqa: BLE001 — página que o leitor não decifra conta como sem texto
            saida.append("")
    return saida


def palavras(texto: str) -> list[str]:
    return re.findall(r"\w+", texto.lower())


def nome_escrito(documento: str) -> tuple[str, list[str]]:
    """O nome do documento como vai escrito na página, sem a extensão, e o aviso quando ele precisou mudar.

    As chaves viram parênteses (o núcleo trocaria um “{n}” do nome pelo número da página) e o que as fontes dele não
    desenham (emoji, ideogramas) vira “_”: senão a operação inteira falharia por causa do nome."""
    nome = servicos.nome_seguro(documento)[:-4]
    limpo = "".join(c if c.isprintable() and c.encode("cp1252", "ignore") else "_" for c in nome)
    avisos = ["O nome do arquivo tem caracteres que a fonte não desenha: eles saíram como “_”."] if limpo != nome else []
    return limpo.replace("{", "(").replace("}", ")"), avisos


def texto_da_numeracao(params: dict, documento: str, larguras: dict[int, float], total: int) -> tuple[str, list[str]]:
    """O texto com o nome do documento já escrito, e os avisos. O núcleo escreve numa linha só, sem olhar se ela passa da borda: o nome
    comprido é encurtado até o texto caber na largura mais comum das páginas numeradas. `larguras`: a de cada uma, na ordem da contagem."""
    texto, avisos, nome = params.get("texto") or "{n}", [], ""
    tamanho, fonte = float(params.get("tamanho") or 12), params.get("fonte") or "helvetica"
    margem, no_meio = _MARGEM[params.get("margem") or "medium"], (params.get("posicao") or "inferior_centro").endswith("centro")
    inicio, zeros = params.get("inicio", 1), params.get("zeros") or 0

    def largura(nome: str, k: int) -> float:
        escrito = texto.replace("{arquivo}", nome).replace("{filename}", nome).replace("{n}", f"{inicio + k:0{zeros}d}").replace("{total}", str(total))
        return medida_texto.largura(escrito, tamanho, fonte)

    if "{arquivo}" in texto or "{filename}" in texto:
        nome, avisos = nome_escrito(documento)
        cabe = Counter(larguras.values()).most_common(1)[0][0] * (1 - 2 * margem) if larguras else math.inf
        inteiro = nome
        while nome and largura(nome, len(larguras) - 1) > cabe:
            nome = nome.rstrip("…")[:-1].rstrip() + "…" if len(nome) > 1 else ""
        if nome != inteiro:
            avisos.append("O nome do arquivo foi encurtado para o texto caber na largura da página.")
    cortadas = [n for k, (n, folha) in enumerate(larguras.items()) if largura(nome, k) > folha * (1 if no_meio else 1 - margem) + 0.5]
    if cortadas:
        avisos.append(f"O texto é mais largo que a folha e sai cortado {_nas_paginas(cortadas)}. Diminua a letra ou encurte o texto.")
    return texto.replace("{arquivo}", nome).replace("{filename}", nome), avisos


def _nas_paginas(paginas: list[int]) -> str:
    return f"{'na página' if len(paginas) == 1 else 'nas páginas'} {protecao.por_extenso(paginas)}"


_MARCA = re.compile(r"\{(data|hora|pagina|total|arquivo)\}")


def marcas(documento: str, texto: str) -> tuple[dict[str, str], list[str]]:
    """O que as marcas do carimbo valem agora, e os avisos. É tirado uma vez só: o núcleo escreve e a conferência procura o mesmo."""
    agora = datetime.now(cabecalhos.BRASILIA)
    valores, avisos = {"data": agora.strftime("%d/%m/%Y"), "hora": agora.strftime("%H:%M")}, []
    if "{arquivo}" in texto:
        valores["arquivo"], avisos = nome_escrito(documento)
    return valores, avisos


def preencher(texto: str, valores: dict[str, str]) -> str:
    """Numa passada só: o que entra no lugar de uma marca não é lido de novo, e chaves com outra coisa ficam como estão."""
    return _MARCA.sub(lambda m: valores.get(m[1], m[0]), texto)


def expandir_paginas(selecao: str, total: int) -> list[int]:
    """'all' ou '1,3-5' → lista de páginas (1 = primeira). Página além do fim é erro, não é ignorada."""
    selecao = (selecao or "all").strip().lower()
    if selecao in ("", "all"):
        return list(range(1, total + 1))
    paginas: set[int] = set()
    for parte in selecao.split(","):
        a, _, b = parte.partition("-")
        ini, fim = int(a), int(b or a)
        if ini < 1 or fim < ini:
            raise ErroPdf("paginas_invalidas", f"Intervalo de páginas inválido: {parte}.")
        if fim > total:
            raise ErroPdf("pagina_inexistente", f"O documento tem {total} página(s); a página {fim} não existe.")
        paginas.update(range(ini, fim + 1))
    return sorted(paginas)


def _imagem(params: dict):
    try:
        return imagens.ler(base64.b64decode(params["imagem"]))
    except (imagens.ImagemInvalida, ValueError, KeyError) as e:
        raise ErroPdf("imagem_invalida", "A imagem não pôde ser lida.") from e


# ---------------------------------------------------------------------------------------------- chamadas
def chamadas(op: catalogo.Operacao, dados: bytes, params: dict) -> list[tuple[list[tuple[str, str]], list[tuple[str, str, bytes, str]]]]:
    """Lista de (campos, anexos) para o núcleo, aplicadas uma depois da outra sobre o resultado anterior."""
    campos = catalogo.campos_nucleo(op, params)
    for nome, (campo, valores) in _MAPAS.get(op.id, {}).items():
        if nome in params:
            campos.append((campo, valores[params[nome]]))
    if op.id == "carimbo_texto":
        total = len(_ler(dados).pages)
        paginas = expandir_paginas(params.get("paginas", "all"), total)
        # texto literal: o núcleo troca @date, @filename... por valores; @@ é o @ escrito. Das marcas nossas, só o número da página fica com ele.
        valores = {k: v.replace("@", "@@") for k, v in (params.get("_marcas") or marcas("", params.get("texto", ""))[0]).items()}
        valores |= {"total": str(total), "pagina": "@page_number"}
        campos = [(k, preencher(v.replace("@", "@@"), valores) if k == "stampText" else v) for k, v in campos]
        return _chamadas_carimbo(campos, dados, params, paginas)
    if op.id == "carimbo_qr":
        return _chamadas_qr(campos, dados, params)
    if op.id == "marca_dagua_imagem":
        img = _imagem(params)
        esp = str(round(float(params.get("espacamento", 50))))  # o núcleo exige inteiro
        altura = float(params.get("altura", 60))
        protecao.conferir_repeticoes(dados, altura * img.largura / img.altura + int(esp), altura + int(esp))
        return [(campos + [("widthSpacer", esp), ("heightSpacer", esp)],
                 [("watermarkImage", f"marca.{img.extensao}", img.dados, img.tipo)])]
    if op.id == "adicionar_imagem":
        return _chamadas_imagem(campos, dados, params)
    return [(campos, [])]


def _folha(pagina) -> tuple[tuple[float, ...], int, float, float, bool]:
    """(recorte, giro, largura, altura, comum): o que se vê da página, sem o giro (x0, y0, largura, altura); o giro; as medidas dela como
    aparece; e se o núcleo acerta o lugar sozinho. Ele conta da folha inteira, sem olhar o giro nem o recorte, e no meio dela supõe que as medidas
    começam no zero: nas outras páginas ele só desenha, e o lugar de cada peça vai em `_ancoras` (ver `reancorar`)."""
    recorte, giro = tuple(round(v, 2) for v in _caixa(pagina)), _rotacao(pagina)
    largura, altura = recorte[:1:-1] if giro in (90, 270) else recorte[2:]
    mb = pagina.mediabox
    return recorte, giro, largura, altura, not giro and recorte == (0, 0, round(float(mb.width), 2), round(float(mb.height), 2))


def _na_grade(posicao: int, colunas: tuple[float, float, float], linhas: tuple[float, float, float]) -> tuple[float, float]:
    """`posicao`: de 1 (superior esquerdo) a 9 (inferior direito), como no núcleo."""
    return colunas[(posicao - 1) % 3], linhas[(posicao - 1) // 3]


def _chamadas_imagem(campos: list[tuple[str, str]], dados: bytes, params: dict) -> list:
    img = _imagem(params)
    r = _ler(dados)
    paginas = expandir_paginas(params.get("paginas", "all"), len(r.pages))
    anexo = [("stampImage", f"imagem.{img.extensao}", img.dados, img.tipo)]
    proporcao = img.largura / img.altura
    posicao = params.get("posicao") or "inferior_direito"
    if posicao == "personalizada" and (params.get("x") is None or params.get("y") is None):
        raise ErroPdf("posicao_incompleta", "Informe as duas coordenadas (x e y) para a posição personalizada.")
    angulo = float(params.get("rotacao") or 0)
    c, sn = math.cos(math.radians(angulo)), math.sin(math.radians(angulo))
    ancoras = params.setdefault("_ancoras", {})
    pedidos: dict[tuple[str, float, str], list[int]] = {}   # tamanhos de página que dão os mesmos campos vão numa chamada só
    for n in paginas:
        recorte, giro, lp, ap, comum = _folha(r.pages[n - 1])
        m = _MARGEM["medium"] * (lp + ap) / 2
        h = float(params.get("altura") or 72)
        if not angulo:   # sem girar, a imagem grande demais encolhe para caber
            h = min(h, ap - 2 * m if ap > 2 * m else ap)
            if h * proporcao > lp - 2 * m > 0:  # larga demais para a página: reduz mantendo a proporção
                h = (lp - 2 * m) / proporcao
        if comum and not angulo and posicao != "personalizada":
            pedidos.setdefault((f"{h:.2f}", 0, str(catalogo.GRADE[posicao])), []).append(n)
            continue
        # o retângulo que a imagem ocupa, contado do canto em torno do qual o núcleo a gira
        xs, ys = zip(*((u * c - v * sn, u * sn + v * c) for u in (0, h * proporcao) for v in (0, h)))
        largura, altura = max(xs) - min(xs), max(ys) - min(ys)
        if angulo and (largura > lp + 0.5 or altura > ap + 0.5):
            raise ErroPdf("imagem_nao_cabe", f"A imagem girada não cabe na página {n}. Diminua a altura da imagem.")
        if posicao == "personalizada":
            x, y = float(params["x"]), float(params["y"])
        else:
            x, y = _na_grade(catalogo.GRADE[posicao], (m, (lp - largura) / 2, lp - m - largura), (ap - m - altura, (ap - altura) / 2, m))
        rx, ry = max(0.0, min(x, lp - largura)), max(0.0, min(y, ap - altura))
        if posicao == "personalizada" and (x - rx > 0.5 or y - ry > 0.5) and _IMAGEM_DESLOCADA not in params.setdefault("_avisos", []):
            params["_avisos"].append(_IMAGEM_DESLOCADA)
        ancoras[n] = [medida_texto.para_a_pagina(rx - min(xs), ry - min(ys), recorte, giro)]
        pedidos.setdefault((f"{h:.2f}", (angulo + giro) % 360, "5"), []).append(n)
    if len(pedidos) > MAX_CHAMADAS_IMAGEM:
        raise ErroPdf("tamanhos_demais", "As páginas têm tamanhos diferentes demais para receber a imagem de uma vez: a medida dela mudaria "
                                         f"em mais de {MAX_CHAMADAS_IMAGEM} grupos de páginas. Diminua a altura da imagem ou escolha menos páginas.")
    return [(campos + [("pageNumbers", ",".join(map(str, nums))), ("fontSize", h), ("rotation", f"{giro:g}"), ("position", onde)], anexo)
            for (h, giro, onde), nums in pedidos.items()]


_LUGAR = re.compile(rb"(?m)^((?:-?[0-9.]+ ){4})-?[0-9.]+ -?[0-9.]+ (cm|Tm)$")


def reancorar(dados: bytes, ancoras: dict[int, list[tuple[float, float]]]) -> bytes:
    """Leva o que o núcleo acabou de desenhar aonde a conta pediu, no trecho que ele próprio acrescentou à página: cada linha do carimbo de
    texto tem a posição dela, e a imagem e o QR têm uma só, antes do giro."""
    w = PdfWriter(io.BytesIO(dados), incremental=True)
    for n, lugares in ancoras.items():
        conteudo = w.pages[n - 1]["/Contents"].get_object()
        trecho = conteudo[-1].get_object() if isinstance(conteudo, ArrayObject) else conteudo
        desenho, seguintes = trecho.get_data(), iter(lugares)
        achados = _LUGAR.findall(desenho)
        if [o for _, o in achados] != [b"Tm"] * len(lugares) and not (len(lugares) == 1 and achados[:1] == [(b"1 0 0 1 ", b"cm")]):
            raise ErroPdf("resposta_invalida", "O núcleo devolveu um resultado em um formato inesperado.")
        trecho.set_data(_LUGAR.sub(lambda m, s=seguintes: m[1] + b"%.2f %.2f " % next(s) + m[2], desenho, count=len(lugares)))
    saida = io.BytesIO()
    w.write(saida)
    return saida.getvalue()


def _chamadas_carimbo(campos: list[tuple[str, str]], dados: bytes, params: dict, paginas: list[int]) -> list:
    """O carimbo de texto numa das nove posições prontas, ou com o canto inferior esquerdo no ponto marcado, sempre na página como a pessoa a
    vê. O marcado que passaria da borda é empurrado para dentro. Nas posições prontas o núcleo não olha se cabe: fica o aviso."""
    marcado = params.get("posicao") == "personalizada"
    if marcado and (params.get("x") is None or params.get("y") is None):
        raise ErroPdf("posicao_incompleta", "Informe as duas coordenadas (x e y) para a posição personalizada.")
    r = _ler(dados)
    tamanho, angulo = float(params.get("tamanho") or 24), float(params.get("rotacao") or 0)
    linha, valores = medida_texto.ALTURA_DA_LINHA * tamanho, {**(params.get("_marcas") or {}), "total": str(len(r.pages))}
    ancoras, avisos = params.setdefault("_ancoras", {}), params.setdefault("_avisos", [])
    comuns: list[int] = []
    cortadas: list[int] = []
    girados: dict[float, list[int]] = {}
    for n in paginas:
        recorte, giro, largura, altura, comum = _folha(r.pages[n - 1])
        texto = medida_texto.linhas(preencher(params.get("texto", ""), {**valores, "pagina": str(n)}))   # como vai aparecer
        if marcado:
            x0, y0, x1, y1 = medida_texto.caixa(texto, tamanho, angulo)
            if x1 - x0 > largura + 0.5 or y1 - y0 > altura + 0.5:
                raise ErroPdf("carimbo_nao_cabe", f"O carimbo não cabe na página {n} com esse tamanho de fonte. Diminua o tamanho "
                                                  "ou quebre o texto em mais linhas.")
            x, y = float(params["x"]), float(params["y"])
            dentro_x, dentro_y = max(0.0, min(x, largura - (x1 - x0))), max(0.0, min(y, altura - (y1 - y0)))
            if (x - dentro_x > 0.5 or y - dentro_y > 0.5) and _DESLOCADO not in avisos:
                avisos.append(_DESLOCADO)
            u, v = dentro_x - x0, dentro_y - y0
        else:   # a mesma conta do núcleo, na página como ela aparece
            margem = _MARGEM[params.get("margem") or "medium"] * (largura + altura) / 2
            comprido, bloco = max((medida_texto.largura(t, tamanho) for t in texto), default=0.0), len(texto) * linha
            u, v = _na_grade(int(params.get("posicao") or 3), (margem, (largura - comprido) / 2, largura - margem - comprido),
                             (altura - margem, (altura + bloco) / 2, margem + bloco))
            x0, y0, x1, y1 = medida_texto.caixa(texto, tamanho, angulo, *_LETRA)
            if min(u + x0, v + y0) < -1 or u + x1 > largura + 1 or v + y1 > altura + 1:
                cortadas.append(n)
            if comum:
                comuns.append(n)
                continue
        ancoras[n] = [medida_texto.para_a_pagina(u, v - i * linha, recorte, giro) for i in range(len(texto))]
        girados.setdefault((angulo + giro) % 360, []).append(n)
    if cortadas:
        avisos.append(f"O carimbo passa da borda e sai cortado {_nas_paginas(cortadas)}. Diminua a letra, quebre o texto em mais linhas ou escolha "
                      "outra posição.")
    soltos = [(k, v) for k, v in campos if k not in ("position", "rotation")]
    return [*([(campos + [("pageNumbers", ",".join(map(str, comuns)))], [])] if comuns else []),
            *((soltos + [("pageNumbers", ",".join(map(str, nums))), ("position", "5"), ("rotation", f"{giro:g}")], []) for giro, nums in girados.items())]


def _chamadas_qr(campos: list[tuple[str, str]], dados: bytes, params: dict) -> list:
    r = _ler(dados)
    paginas = expandir_paginas(params.get("paginas", "all"), len(r.pages))
    lado, posicao = float(params.get("tamanho") or 100), catalogo.GRADE[params.get("posicao") or "inferior_direito"]
    campos = [(k, v.replace("@", "@@") if k == "stampText" else v) for k, v in campos if k != "position"]   # o conteúdo vai como escrito
    ancoras = params.setdefault("_ancoras", {})
    pedidos: dict[int, list[int]] = {}
    for n in paginas:
        recorte, giro, largura, altura, comum = _folha(r.pages[n - 1])
        if lado > min(largura, altura) + 0.5:
            raise ErroPdf("carimbo_nao_cabe", f"O QR Code não cabe na página {n}. Diminua o lado do código.")
        if not comum:
            margem = _MARGEM[params.get("margem") or "medium"] * (largura + altura) / 2
            u, v = _na_grade(posicao, (margem, (largura - lado) / 2, largura - margem - lado), (altura - margem - lado, (altura - lado) / 2, margem))
            u, v = max(0.0, min(u, largura - lado)), max(0.0, min(v, altura - lado))
            (ax, ay), (bx, by) = (medida_texto.para_a_pagina(u + d, v + d, recorte, giro) for d in (0, lado))
            ancoras[n] = [(min(ax, bx), min(ay, by))]   # o código se lê em qualquer giro
        pedidos.setdefault(posicao if comum else 5, []).append(n)
    return [(campos + [("pageNumbers", ",".join(map(str, nums))), ("position", str(onde))], []) for onde, nums in pedidos.items()]


def traduzir_erro(op_id: str, e: ErroNucleo, params: dict) -> Exception:
    tecnico = e.tecnico or ""
    if e.status == 400 and (falta := re.search(r"No glyph for U\+([0-9A-F]{4,6})", tecnico)):
        codigo = int(falta[1], 16)
        qual = f"“{chr(codigo)}”" if chr(codigo).isprintable() else f"invisível (U+{falta[1]})"
        return ErroPdf("caractere_sem_fonte", f"O texto tem um caractere que a fonte não desenha: {qual}. Troque-o por letras ou sinais comuns.")
    if op_id == "separar_fotos" and e.status == 400 and "No images detected" in tecnico:
        return _sem_fotos(params)
    if op_id in ("adicionar_imagem", "marca_dagua_imagem") and e.status == 400 and "image" in tecnico.lower():
        return ErroPdf("imagem_invalida", "O núcleo não conseguiu ler a imagem.")
    return e


# ---------------------------------------------------------------------------------------------- conferências
def _divergente(motivo: str) -> dict:
    return {"estado": "divergente", "leitor": "pypdf", "motivo": motivo}


def _junto(texto: str) -> str:
    return "".join(unicodedata.normalize("NFKC", texto).split())


def _preserva_texto(ta: str, td: str) -> bool:
    """Toda palavra que existia continua lá (o resultado pode ter palavras a mais: carimbo, texto redesenhado)."""
    return set(palavras(ta)) <= set(palavras(td))


def conferir(op_id: str, antes: bytes, depois: bytes, params: dict) -> dict:
    try:
        a, d = _ler(antes), _ler(depois)
        if len(a.pages) != len(d.pages):
            return _divergente("o número de páginas mudou.")
        if op_id == "remover_imagens":
            return _conferir_remocao(a, d)
        if op_id == "efeito_digitalizacao" or (op_id == "cores" and params.get("modo") == "inverter_tudo") or \
                (op_id == "marca_dagua_imagem" and params.get("rasterizar")):
            return _conferir_rasterizado(d)
        if op_id == "cores":
            for i, (x, y) in enumerate(zip(_textos(a), _textos(d)), 1):
                if not _preserva_texto(x, y):
                    return _divergente(f"faltam palavras na página {i}.")
            r = {"estado": "conferida", "leitor": "pypdf", "paginas": len(d.pages), "texto_pesquisavel": True}
            return {**r, **_conferir_cmyk(d)} if params.get("modo") == "cmyk" else r
        total = len(a.pages)
        if op_id == "marca_dagua_imagem":
            return _conferir_insercao(a, d, set(range(1, total + 1)), imagem=True)
        paginas = set(expandir_paginas(params.get("paginas", "all"), total))
        if op_id == "adicionar_imagem":
            return _conferir_insercao(a, d, paginas, imagem=True)
        if op_id == "carimbo_qr":
            return _conferir_qr(a, d, paginas, float(params.get("tamanho") or 100))
        if op_id == "carimbo_texto":
            valores = {**(params.get("_marcas") or {}), "total": str(total)}
            return _conferir_insercao(a, d, paginas, imagem=False, texto=lambda n: preencher(params.get("texto", ""), {**valores, "pagina": str(n)}))
    except ErroPdf:
        raise
    except Exception:  # noqa: BLE001
        return _divergente("o resultado não pôde ser lido pelo conferente independente.")
    return _divergente("operação sem conferência definida.")


def _conferir_remocao(a: PdfReader, d: PdfReader) -> dict:
    ta, td = _textos(a), _textos(d)
    for i, (x, y) in enumerate(zip(ta, td), 1):
        if palavras(x) != palavras(y):
            return _divergente(f"o texto da página {i} mudou.")
    ia = [imagens_da_pagina(p) for p in a.pages]
    idp = [imagens_da_pagina(p) for p in d.pages]
    return {"estado": "conferida", "leitor": "pypdf", "paginas": len(d.pages), "imagens_removidas": sum(ia) - sum(idp),
            "imagens_restantes": sum(idp), "paginas_em_branco": [i for i, (x, n) in enumerate(zip(ta, ia), 1) if n and not x.strip()]}


def _conferir_insercao(a: PdfReader, d: PdfReader, paginas: set[int], *, imagem: bool, texto: Callable[[int], str] | None = None) -> dict:
    """`texto(n)`: o que o carimbo tem de ter escrito na página n."""
    ta, td = _textos(a), _textos(d)
    for i, (pa, pd) in enumerate(zip(a.pages, d.pages), 1):
        if i in paginas:
            if not _preserva_texto(ta[i - 1], td[i - 1]):
                return _divergente(f"faltam palavras na página {i}.")
            if imagem and imagens_da_pagina(pd) < imagens_da_pagina(pa) + 1:
                return _divergente(f"a imagem não apareceu na página {i}.")
            # linha a linha e sem os espaços: em texto inclinado o leitor junta o fim de uma linha ao começo da outra
            if texto and any(_junto(linha) not in _junto(td[i - 1]) for linha in medida_texto.linhas(texto(i))):
                return _divergente(f"o texto do carimbo não apareceu na página {i}.")
            continue
        ca, cd = pa.get_contents(), pd.get_contents()
        if (ca.get_data() if ca is not None else b"") != (cd.get_data() if cd is not None else b"") or imagens_da_pagina(pa) != imagens_da_pagina(pd):
            return _divergente(f"a página {i} também foi alterada.")
    return {"estado": "conferida", "leitor": "pypdf", "paginas": sorted(paginas)}


_OUTRAS_PAGINAS = 20  # quantas páginas o aviso nomeia


def _espaco_rgb(espaco) -> bool:
    espaco = espaco.get_object() if espaco is not None else None
    if isinstance(espaco, ArrayObject) and len(espaco) > 1 and espaco[0] == "/ICCBased":
        return espaco[1].get_object().get("/N") == 3
    return espaco in ("/DeviceRGB", "/RGB", "/CalRGB")


def _tem_rgb(pagina, leitor: PdfReader) -> bool:
    """Cor em RGB no desenho da página ou numa imagem dela. Não entra nos desenhos agrupados (formulários XObject)."""
    recursos = pagina.get("/Resources")
    recursos = recursos.get_object() if recursos is not None else {}
    objetos = recursos.get("/XObject")
    for o in (objetos.get_object().values() if objetos is not None else ()):
        o = o.get_object()
        if o.get("/Subtype") == "/Image" and _espaco_rgb(o.get("/ColorSpace")):
            return True
    conteudo = pagina.get_contents()
    if conteudo is None:
        return False
    for operandos, operador in ContentStream(conteudo, leitor).operations:
        if operador in (b"rg", b"RG") or (operador in (b"cs", b"CS") and operandos and operandos[0] == "/DeviceRGB"):
            return True
        if operador == b"INLINE IMAGE" and _espaco_rgb(operandos["settings"].get("/CS", operandos["settings"].get("/ColorSpace"))):
            return True
    return False


def _conferir_cmyk(d: PdfReader) -> dict:
    sobrou = [i for i, p in enumerate(d.pages, 1) if _tem_rgb(p, d)]
    r = {"observacoes": ["A conferência não mede as cores. Confira o arquivo com a gráfica antes de imprimir."]}
    if sobrou:
        onde = ", ".join(map(str, sobrou[:_OUTRAS_PAGINAS])) + (" e outras" if len(sobrou) > _OUTRAS_PAGINAS else "")
        r["avisos"] = [f"Ainda há cor em RGB na{'s páginas' if len(sobrou) > 1 else ' página'} {onde}. Confira com a gráfica antes de imprimir."]
    return r


def _modulo_do_qr(pagina, leitor: PdfReader, lado: float, em_branco: bool) -> float | None:
    """Menor traço preto do QR desenhado por último na página: um fundo quadrado com o lado pedido, inteiro dentro do que se vê, e os
    módulos pretos dentro dele. None se não houver esse desenho. `em_branco`: a página não tinha conteúdo nenhum."""
    conteudo = pagina.get("/Contents")
    conteudo = conteudo.get_object() if conteudo is not None else None
    if em_branco and conteudo is not None and not isinstance(conteudo, ArrayObject):   # ali o desenho do núcleo é o conteúdo todo
        conteudo = [conteudo]
    if not isinstance(conteudo, list) or not len(conteudo):   # nas outras ele o acrescenta como um trecho à parte
        return None
    x = y = 0.0
    fundo = None
    pretos: list[float] = []
    x0, y0, w, h = _caixa(pagina)
    for operandos, operador in ContentStream(conteudo[-1].get_object(), leitor).operations:
        if operador == b"cm":
            x, y = x + float(operandos[4]), y + float(operandos[5])
        elif operador == b"Q":
            x = y = 0.0
        elif operador == b"re":
            rx, ry, rw, rh = (float(v) for v in operandos)
            if fundo is None:
                if abs(rw - lado) < 0.5 and abs(rh - lado) < 0.5 and x >= x0 - 0.5 and y >= y0 - 0.5 and x + lado <= x0 + w + 0.5 and y + lado <= y0 + h + 0.5:
                    fundo = (x + rx, y + ry)
            elif fundo[0] - 0.5 <= x + rx and x + rx + rw <= fundo[0] + lado + 0.5 and fundo[1] - 0.5 <= y + ry and y + ry + rh <= fundo[1] + lado + 0.5:
                pretos.append(min(rw, rh))
    return min(pretos) if len(pretos) >= 20 else None   # só os três marcos de canto já passam disso


def _conferir_qr(a: PdfReader, d: PdfReader, paginas: set[int], lado: float) -> dict:
    ta, td = _textos(a), _textos(d)
    menor = lado
    for i, (pa, pd) in enumerate(zip(a.pages, d.pages), 1):
        if palavras(ta[i - 1]) != palavras(td[i - 1]):
            return _divergente(f"o texto da página {i} mudou.")
        ca, cd = pa.get_contents(), pd.get_contents()
        if i in paginas:
            modulo = _modulo_do_qr(pd, d, lado, ca is None or not ca.get_data())
            if modulo is None:
                return _divergente(f"o QR Code não apareceu na página {i}.")
            menor = min(menor, modulo)
            continue
        if (ca.get_data() if ca is not None else b"") != (cd.get_data() if cd is not None else b""):
            return _divergente(f"a página {i} também foi alterada.")
    r = {"estado": "conferida", "leitor": "pypdf", "paginas": sorted(paginas),
         "observacoes": ["A conferência confirma o desenho em cada página pedida, mas não lê o código. Teste com a câmera antes de enviar."]}
    if menor < 1:   # abaixo de 0,35 mm por módulo a câmera costuma não separar os quadradinhos
        r["avisos"] = ["O código ficou muito miúdo para esse tamanho e a leitura pode falhar. Aumente o lado ou encurte o conteúdo."]
    return r


def _conferir_rasterizado(d: PdfReader) -> dict:
    td = _textos(d)
    for i, p in enumerate(d.pages, 1):
        if imagens_da_pagina(p) < 1:
            return _divergente(f"a página {i} não virou imagem.")
    return {"estado": "conferida", "leitor": "pypdf", "paginas": len(d.pages),
            "texto_pesquisavel": any(t.strip() for t in td), "aviso": catalogo.AVISO_RASTER}


# ---------------------------------------------------------------------------------------------- arquivos (ZIP, PNG)
def membros_zip(dados: bytes, max_total: int) -> list[tuple[str, Callable[[], bytes]]]:
    """(nome, como ler) de cada arquivo da resposta do núcleo: as imagens de um processo inteiro não cabem duas vezes na memória."""
    invalida = ErroPdf("resposta_invalida", "O núcleo devolveu um formato de resultado inesperado.")
    try:
        z = zipfile.ZipFile(io.BytesIO(dados))
    except zipfile.BadZipFile as e:
        raise invalida from e
    infos = [i for i in z.infolist() if not i.is_dir()]
    if len(infos) > MAX_MEMBROS:
        raise ErroPdf("resultado_grande", f"O resultado tem mais de {MAX_MEMBROS} arquivos.")
    if sum(i.file_size for i in infos) > max_total:   # o zipfile não lê de um membro mais do que ele declara
        raise ErroPdf("resultado_grande", "O resultado excede o tamanho máximo permitido.")

    def ler(info: zipfile.ZipInfo) -> bytes:
        try:
            return pdf_util.ler_membro(z, info)
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as e:
            raise invalida from e

    return [(i.filename, partial(ler, i)) for i in infos]


class ZipDeImagens:
    def __init__(self) -> None:
        self._buf, self.membros = io.BytesIO(), 0
        self._zip = zipfile.ZipFile(self._buf, "w", zipfile.ZIP_STORED)   # PNG e JPEG já são comprimidos

    def incluir(self, nome: str, conteudo: bytes) -> None:
        self._zip.writestr(zipfile.ZipInfo(nome, date_time=(2026, 1, 1, 0, 0, 0)), conteudo)
        self.membros += 1

    def terminar(self) -> bytes:
        self._zip.close()
        return self._buf.getvalue()


def _dimensoes_png(c: bytes) -> tuple[int, int]:
    return struct.unpack(">II", c[16:24]) if len(c) >= 24 and c[12:16] == b"IHDR" else (0, 0)


def exportar(op_id: str, dados: bytes, resposta: bytes, params: dict, max_bytes: int) -> tuple[bytes, tuple[str, str], dict]:
    if op_id == "extrair_imagens":
        return _imagens_extraidas(dados, resposta, params.get("formato", "png"), max_bytes)
    return _fotos(resposta, max_bytes, params)


def _imagens_extraidas(pdf: bytes, resposta: bytes, formato: str, max_bytes: int) -> tuple[bytes, tuple[str, str], dict]:
    ext, magica = ("png", PNG) if formato == "png" else ("jpg", JPEG)
    padrao = re.compile(r"_page_(\d+)_(\d+)\.(png|jpe?g)$", re.I)
    inesperado = ErroPdf("resposta_invalida", "O núcleo devolveu um arquivo de imagem inesperado.")
    achadas = []
    for nome, ler in membros_zip(resposta, max_bytes):
        m = padrao.search(nome)
        if not m:
            raise inesperado
        achadas.append(((int(m[1]), int(m[2])), ler))
    if not achadas:
        raise ErroPdf("sem_imagens", "O PDF não tem imagens para extrair.")
    achadas.sort(key=lambda x: x[0])
    novo = ZipDeImagens()
    for (p, k), ler in achadas:
        conteudo = ler()
        if not conteudo.startswith(magica):
            raise inesperado
        novo.incluir(f"pagina-{p:03d}-imagem-{k:02d}.{ext}", conteudo)
    r = _ler(pdf)
    distintas: set = set()
    for p in r.pages:  # imagens ligadas direto à página (o que o núcleo extrai), cada objeto uma vez
        rec = p.get("/Resources")
        xo = rec.get_object().get("/XObject") if rec is not None else None
        for ref in (xo.get_object().values() if xo is not None else ()):
            if ref.get_object().get("/Subtype") == "/Image":
                distintas.add((ref.idnum, ref.generation) if hasattr(ref, "idnum") else id(ref))
    conferencia = {"estado": "conferida" if len(achadas) <= len(distintas) else "divergente", "leitor": "pypdf",
                   "imagens": len(achadas), "imagens_no_pdf": len(distintas)}
    return novo.terminar(), ("application/zip", "zip"), conferencia


# Menor lado de um recorte que conta como foto, a 300 dpi (~8,5 mm). No Docker, o núcleo recorta linhas de texto
# como se fossem fotos (524 × 29 px para 14 pt); recibo, foto ou documento digitalizado nunca é tão estreito.
LADO_MINIMO_FOTO_PX = 100


def _sem_fotos(params: dict) -> ErroPdf:
    apertadas = [f"“{p.rotulo.partition(' (')[0]}”" for p in catalogo.OPERACOES["separar_fotos"].parametros
                 if p.nome in ("contorno_minimo", "borda") and params.get(p.nome, p.padrao) > p.padrao]
    return ErroPdf("sem_fotos", "Nenhuma foto foi encontrada nas páginas. Se as fotos estão muito juntas ou o fundo não é claro, "
                                "diminua a área mínima ou aumente a tolerância." + (f" Diminua também {' e '.join(apertadas)}." if apertadas else ""))


def _fotos(resposta: bytes, max_bytes: int, params: dict | None = None) -> tuple[bytes, tuple[str, str], dict]:
    params = params or {}
    aparado = 2 * params.get("borda", 0)   # o núcleo tira essa borda de cada lado, e nunca devolve menos de um ponto
    if resposta.startswith(PNG):
        recortes = [(1, lambda: resposta)]
    else:
        padrao = re.compile(r"_processed_(\d+)\.png$", re.I)
        recortes = []
        for nome, ler in membros_zip(resposta, max_bytes):
            m = padrao.search(nome)
            if not m:
                raise ErroPdf("resposta_invalida", "O núcleo devolveu um arquivo de imagem inesperado.")
            recortes.append((int(m[1]), ler))
        recortes.sort(key=lambda x: x[0])
    novo, dimensoes, foto = ZipDeImagens(), [], b""
    for _, ler in recortes:
        conteudo = ler()
        if not conteudo.startswith(PNG):
            raise ErroPdf("resposta_invalida", "O núcleo devolveu um arquivo de imagem inesperado.")
        d = _dimensoes_png(conteudo)
        if min(d) >= 10 and min(d) + aparado >= LADO_MINIMO_FOTO_PX:
            dimensoes.append(list(d))
            novo.incluir(f"foto-{len(dimensoes):02d}.png", conteudo)
            foto = conteudo
    if not dimensoes:
        raise _sem_fotos(params)
    conferencia = {"estado": "conferida", "fotos": len(dimensoes), "descartadas": len(recortes) - len(dimensoes), "dimensoes": dimensoes}
    if len(dimensoes) == 1:
        return foto, ("image/png", "png"), conferencia
    return novo.terminar(), ("application/zip", "zip"), conferencia
