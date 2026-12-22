"""Imagem e cor (PDF-30): o que mandar ao núcleo e como conferir o resultado com um leitor independente (pypdf).

O núcleo faz o trabalho; aqui ficam a tradução dos parâmetros em português para os campos do núcleo, a montagem das
chamadas (uma por grupo de páginas, quando a medida ou a posição da imagem depende do tamanho da página), os nomes neutros dos arquivos
extraídos e as conferências: o texto que deveria ficar ficou, as páginas que não deviam mudar não mudaram, a imagem
apareceu onde foi pedida.
"""

from __future__ import annotations

import base64
import io
import re
import struct
import zipfile

from pypdf import PdfReader

from . import catalogo, imagens
from .adaptadores.stirling import ErroNucleo
from .ferramentas_pdf import ErroPdf

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
MAX_MEMBROS = 2000
MAX_CHAMADAS_IMAGEM = 50  # pedidos diferentes ao núcleo para pôr uma imagem no documento

OPERACOES_PDF = {"remover_imagens", "adicionar_imagem", "carimbo_texto", "marca_dagua_imagem", "cores", "efeito_digitalizacao"}
OPERACOES_ARQUIVO = {"extrair_imagens", "separar_fotos"}

_MAPAS = {  # parâmetro em português → (campo do núcleo, valores)
    "cores": {
        "modo": ("replaceAndInvertOption", {"alto_contraste": "HIGH_CONTRAST_COLOR", "personalizado": "CUSTOM_COLOR",
                                            "inverter_tudo": "FULL_INVERSION"}),
        "combinacao": ("highContrastColorCombination", {"branco_no_preto": "WHITE_TEXT_ON_BLACK", "preto_no_branco": "BLACK_TEXT_ON_WHITE",
                                                        "amarelo_no_preto": "YELLOW_TEXT_ON_BLACK", "verde_no_preto": "GREEN_TEXT_ON_BLACK"}),
    },
    "efeito_digitalizacao": {
        "qualidade": ("quality", {"alta": "high", "media": "medium", "baixa": "low"}),
        "rotacao": ("rotation", {"nenhuma": "none", "leve": "slight", "moderada": "moderate", "forte": "severe"}),
        "cores": ("colorspace", {"cinza": "grayscale", "colorido": "color"}),
    },
}
_MARGEM = {"small": 0.02, "medium": 0.035, "large": 0.05, "x-large": 0.075}  # fração de (largura + altura) / 2, como no núcleo


# ---------------------------------------------------------------------------------------------- leitura
def _ler(dados: bytes) -> PdfReader:
    try:
        return PdfReader(io.BytesIO(dados))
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
    for p in r.pages:
        try:
            saida.append(p.extract_text() or "")
        except Exception:  # noqa: BLE001 — página que o leitor não decifra conta como sem texto
            saida.append("")
    return saida


def palavras(texto: str) -> list[str]:
    return re.findall(r"\w+", texto.lower())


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
        # texto literal: o núcleo troca @date, @filename... por valores; @@ é o @ escrito
        campos = [(k, v.replace("@", "@@") if k == "stampText" else v) for k, v in campos]
        return [(campos + [("pageNumbers", ",".join(map(str, paginas)))], [])]
    if op.id == "marca_dagua_imagem":
        img = _imagem(params)
        esp = str(round(float(params.get("espacamento", 50))))  # o núcleo exige inteiro
        return [(campos + [("widthSpacer", esp), ("heightSpacer", esp)],
                 [("watermarkImage", f"marca.{img.extensao}", img.dados, img.tipo)])]
    if op.id == "adicionar_imagem":
        return _chamadas_imagem(campos, dados, params)
    return [(campos, [])]


def _chamadas_imagem(campos: list[tuple[str, str]], dados: bytes, params: dict) -> list:
    img = _imagem(params)
    r = _ler(dados)
    paginas = expandir_paginas(params.get("paginas", "all"), len(r.pages))
    anexo = [("stampImage", f"imagem.{img.extensao}", img.dados, img.tipo)]
    proporcao = img.largura / img.altura
    posicao = params.get("posicao") or "inferior_direito"
    grupos: dict[tuple, list[int]] = {}
    for n in paginas:  # mesma caixa de página → mesma conta
        mb = r.pages[n - 1].mediabox
        grupos.setdefault(tuple(round(float(v), 2) for v in (mb.left, mb.bottom, mb.width, mb.height)), []).append(n)
    pedidos: dict[tuple, list[int]] = {}  # tamanhos diferentes que dão os mesmos campos vão numa chamada só
    for (x0, y0, lp, ap), nums in grupos.items():
        m = _MARGEM["medium"] * (lp + ap) / 2
        h = min(float(params.get("altura") or 72), ap - 2 * m if ap > 2 * m else ap)
        if h * proporcao > lp - 2 * m > 0:  # larga demais para a página: reduz mantendo a proporção
            h = (lp - 2 * m) / proporcao
        extra = [("fontSize", f"{h:.2f}")]
        if posicao == "personalizada":
            if params.get("x") is None or params.get("y") is None:
                raise ErroPdf("posicao_incompleta", "Informe as duas coordenadas (x e y) para a posição personalizada.")
            rx = min(float(params["x"]), max(0.0, lp - h * proporcao))
            ry = min(float(params["y"]), max(0.0, ap - h))
            extra += [("overrideX", f"{x0 + rx:.2f}"), ("overrideY", f"{y0 + ry:.2f}"), ("position", "5")]
        else:
            extra += [("position", str(catalogo.GRADE[posicao]))]
        pedidos.setdefault(tuple(extra), []).extend(nums)
    if len(pedidos) > MAX_CHAMADAS_IMAGEM:
        raise ErroPdf("tamanhos_demais", "As páginas têm tamanhos diferentes demais para receber a imagem de uma vez: a medida dela mudaria "
                                         f"em mais de {MAX_CHAMADAS_IMAGEM} grupos de páginas. Diminua a altura da imagem ou escolha menos páginas.")
    return [(campos + [("pageNumbers", ",".join(map(str, sorted(nums)))), *extra], anexo) for extra, nums in pedidos.items()]


def traduzir_erro(op_id: str, e: ErroNucleo) -> Exception:
    tecnico = e.tecnico or ""
    if op_id == "separar_fotos" and e.status == 400 and "No images detected" in tecnico:
        return ErroPdf("sem_fotos", _SEM_FOTOS)
    if op_id in ("adicionar_imagem", "marca_dagua_imagem") and e.status == 400 and "image" in tecnico.lower():
        return ErroPdf("imagem_invalida", "O núcleo não conseguiu ler a imagem.")
    return e


# ---------------------------------------------------------------------------------------------- conferências
def _divergente(motivo: str) -> dict:
    return {"estado": "divergente", "leitor": "pypdf", "motivo": motivo}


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
            return {"estado": "conferida", "leitor": "pypdf", "paginas": len(d.pages), "texto_pesquisavel": True}
        total = len(a.pages)
        if op_id == "marca_dagua_imagem":
            return _conferir_insercao(a, d, set(range(1, total + 1)), imagem=True)
        paginas = set(expandir_paginas(params.get("paginas", "all"), total))
        if op_id == "adicionar_imagem":
            return _conferir_insercao(a, d, paginas, imagem=True)
        if op_id == "carimbo_texto":
            return _conferir_insercao(a, d, paginas, imagem=False, texto=params.get("texto", ""))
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


def _conferir_insercao(a: PdfReader, d: PdfReader, paginas: set[int], *, imagem: bool, texto: str = "") -> dict:
    ta, td = _textos(a), _textos(d)
    esperadas = set(palavras(texto))
    for i, (pa, pd) in enumerate(zip(a.pages, d.pages), 1):
        if i in paginas:
            if not _preserva_texto(ta[i - 1], td[i - 1]):
                return _divergente(f"faltam palavras na página {i}.")
            if imagem and imagens_da_pagina(pd) < imagens_da_pagina(pa) + 1:
                return _divergente(f"a imagem não apareceu na página {i}.")
            if esperadas and not esperadas <= set(palavras(td[i - 1])):
                return _divergente(f"o texto do carimbo não apareceu na página {i}.")
            continue
        ca, cd = pa.get_contents(), pd.get_contents()
        if (ca.get_data() if ca else b"") != (cd.get_data() if cd else b"") or imagens_da_pagina(pa) != imagens_da_pagina(pd):
            return _divergente(f"a página {i} também foi alterada.")
    return {"estado": "conferida", "leitor": "pypdf", "paginas": sorted(paginas)}


def _conferir_rasterizado(d: PdfReader) -> dict:
    td = _textos(d)
    for i, p in enumerate(d.pages, 1):
        if imagens_da_pagina(p) < 1:
            return _divergente(f"a página {i} não virou imagem.")
    return {"estado": "conferida", "leitor": "pypdf", "paginas": len(d.pages),
            "texto_pesquisavel": any(t.strip() for t in td), "aviso": catalogo.AVISO_RASTER}


# ---------------------------------------------------------------------------------------------- arquivos (ZIP, PNG)
def _membros_zip(dados: bytes, max_total: int) -> list[tuple[str, bytes]]:
    try:
        z = zipfile.ZipFile(io.BytesIO(dados))
    except zipfile.BadZipFile as e:
        raise ErroPdf("resposta_invalida", "O núcleo devolveu um formato de resultado inesperado.") from e
    infos = [i for i in z.infolist() if not i.is_dir()]
    if len(infos) > MAX_MEMBROS:
        raise ErroPdf("resultado_grande", f"O resultado tem mais de {MAX_MEMBROS} arquivos.")
    saida, total = [], 0
    for i in infos:
        with z.open(i) as f:
            conteudo = f.read(max_total - total + 1)
        total += len(conteudo)
        if total > max_total:
            raise ErroPdf("resultado_grande", "O resultado excede o tamanho máximo permitido.")
        saida.append((i.filename, conteudo))
    return saida


def _zipar(partes: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:  # PNG e JPEG já são comprimidos
        for nome, conteudo in partes:
            z.writestr(zipfile.ZipInfo(nome, date_time=(2026, 1, 1, 0, 0, 0)), conteudo)
    return buf.getvalue()


def _dimensoes_png(c: bytes) -> tuple[int, int]:
    return struct.unpack(">II", c[16:24]) if len(c) >= 24 and c[12:16] == b"IHDR" else (0, 0)


def exportar(stirling, op: catalogo.Operacao, dados: bytes, params: dict, max_bytes: int) -> tuple[bytes, tuple[str, str], dict]:
    campos = catalogo.campos_nucleo(op, params)
    try:
        r = stirling.chamar(op.endpoint, [("entrada.pdf", dados)], campos, timeout_s=op.timeout_s)
    except ErroNucleo as e:
        raise traduzir_erro(op.id, e) from e
    if op.id == "extrair_imagens":
        return _imagens_extraidas(dados, r.conteudo, params.get("formato", "png"), max_bytes)
    return _fotos(r.conteudo, max_bytes)


def _imagens_extraidas(pdf: bytes, resposta: bytes, formato: str, max_bytes: int) -> tuple[bytes, tuple[str, str], dict]:
    ext, magica = ("png", PNG) if formato == "png" else ("jpg", JPEG)
    padrao = re.compile(r"_page_(\d+)_(\d+)\.(png|jpe?g)$", re.I)
    achadas = []
    for nome, conteudo in _membros_zip(resposta, max_bytes):
        m = padrao.search(nome)
        if not m or not conteudo.startswith(magica):
            raise ErroPdf("resposta_invalida", "O núcleo devolveu um arquivo de imagem inesperado.")
        achadas.append(((int(m[1]), int(m[2])), conteudo))
    if not achadas:
        raise ErroPdf("sem_imagens", "O PDF não tem imagens para extrair.")
    achadas.sort(key=lambda x: x[0])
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
    zipado = _zipar([(f"pagina-{p:03d}-imagem-{k:02d}.{ext}", c) for (p, k), c in achadas])
    return zipado, ("application/zip", "zip"), conferencia


# Menor lado de um recorte que conta como foto, a 300 dpi (~8,5 mm). No Docker, o núcleo recorta linhas de texto
# como se fossem fotos (524 × 29 px para 14 pt); recibo, foto ou documento digitalizado nunca é tão estreito.
LADO_MINIMO_FOTO_PX = 100
_SEM_FOTOS = ("Nenhuma foto foi encontrada nas páginas. Se as fotos estão muito juntas ou o fundo não é claro, "
              "diminua a área mínima ou aumente a tolerância.")


def _fotos(resposta: bytes, max_bytes: int) -> tuple[bytes, tuple[str, str], dict]:
    if resposta.startswith(PNG):
        recortes = [(1, resposta)]
    else:
        padrao = re.compile(r"_processed_(\d+)\.png$", re.I)
        recortes = []
        for nome, conteudo in _membros_zip(resposta, max_bytes):
            m = padrao.search(nome)
            if not m or not conteudo.startswith(PNG):
                raise ErroPdf("resposta_invalida", "O núcleo devolveu um arquivo de imagem inesperado.")
            recortes.append((int(m[1]), conteudo))
        recortes.sort(key=lambda x: x[0])
    fotos = [(c, _dimensoes_png(c)) for _, c in recortes]
    fotos = [(c, d) for c, d in fotos if min(d) >= LADO_MINIMO_FOTO_PX]
    if not fotos:
        raise ErroPdf("sem_fotos", _SEM_FOTOS)
    conferencia = {"estado": "conferida", "fotos": len(fotos), "descartadas": len(recortes) - len(fotos),
                   "dimensoes": [list(d) for _, d in fotos]}
    if len(fotos) == 1:
        return fotos[0][0], ("image/png", "png"), conferencia
    zipado = _zipar([(f"foto-{i:02d}.png", c) for i, (c, _) in enumerate(fotos, 1)])
    return zipado, ("application/zip", "zip"), conferencia
