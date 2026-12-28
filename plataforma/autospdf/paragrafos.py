"""Editor livre de parágrafos (PDF-32): a leitura dos parágrafos, as alterações da pessoa e a conferência do resultado.

A leitura vem do PdfCraft (`text_paragraphs`) e chega aqui no formato da plataforma (ver
adaptadores.pdfcraft.interpretar_paragrafos), acrescida do tamanho e da rotação de cada página, lidos pelo pypdf:
{"paginas": [{"pagina", "largura", "altura", "rotacao", "paragrafos": [{"numero", "texto", "caixa", "fonte", "tamanho",
"linhas", "recorte"}]}]}. Caixa = [x, y, largura, altura] em pontos, a partir do canto superior esquerdo da página como é
exibida (já girada). A leitura inteira fica só no relatório cifrado de quem pediu.

As alterações dizem a página, o número do parágrafo na leitura e só o que muda: "texto" (vazio apaga o parágrafo; uma
quebra de linha começa outro parágrafo), "fonte" (helvetica, times, courier), "negrito", "italico", "sublinhado",
"tamanho" (pontos), "cor" (#RRGGBB), "alinhamento" (esquerda, centro, direita, justificado), "dx" e "dy" (pontos, como na
tela: dy positivo desce) e "largura" (pontos, para o texto refluir). A geometria nunca vem de fora: a posição vem da
leitura guardada no servidor, e o PdfCraft lê a página de novo ao aplicar; se não coincidir com a leitura que a pessoa
viu (`coincidem`), nada é gravado. Um parágrafo não pode sair da página: texto fora da área visível continuaria no
arquivo sem ninguém ver. Este módulo não importa o catálogo (o catálogo o importa).
"""

from __future__ import annotations

import math
import re
import unicodedata

from pypdf import PdfReader

from . import pdf_util
from .adaptadores.pdfcraft import (FONTES_PARAGRAFO as FONTES, MAX_EDICOES_PARAGRAFOS as MAX_EDICOES,
                                   MAX_PAGINAS_PARAGRAFOS as MAX_PAGINAS, MAX_TEXTO_EDICAO as MAX_TEXTO,
                                   MAX_TEXTO_EDICOES as MAX_TEXTO_TOTAL)

ALINHAMENTOS = {"esquerda": "left", "centro": "center", "direita": "right", "justificado": "justify"}
TAMANHO = (4, 144)
DESLOCAMENTO = 2000
LARGURA = (10, 2000)
TOLERANCIA_PT = 0.5  # a releitura ao aplicar contra a leitura que a pessoa viu
TOLERANCIA_POSICAO = 1.5  # a caixa depois de mover contra a posição pedida
FOLGA_PAGINA = 1.0
FERRAMENTA = "PdfCraft (text_paragraphs)"
_CHAVES = {"pagina", "paragrafo", "texto", "fonte", "negrito", "italico", "sublinhado", "tamanho", "cor", "alinhamento", "dx", "dy", "largura"}
_COR = re.compile(r"^#[0-9a-fA-F]{6}$")
# dx, dy na tela (dy para baixo) -> dx, dy na página sem rotação, como o PdfCraft move (dy para cima)
_GIRO = {0: lambda x, y: (x, -y), 90: lambda x, y: (y, x), 180: lambda x, y: (-x, y), 270: lambda x, y: (-y, -x)}


class EdicaoInvalida(ValueError):
    pass


def _numero(v, minimo: float, maximo: float) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) and minimo <= v <= maximo


def _limpar(texto: str) -> str:
    """Quebras de linha de qualquer sistema viram \\n, espaços especiais viram espaço e caracteres invisíveis de
    formatação (hífen opcional, espaço de largura zero) saem; o resto fica como a pessoa digitou."""
    texto = unicodedata.normalize("NFC", texto.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " "))
    return "".join(" " if unicodedata.category(c) == "Zs" else c for c in texto if unicodedata.category(c) != "Cf").strip()


def validar_edicoes(v) -> list[dict]:
    """Confere o formato do pedido (sem a leitura): cada parágrafo uma vez, só as chaves do contrato e valores nos limites.
    Devolve as alterações normalizadas, na ordem da página e do parágrafo; deslocamento zero sai."""
    formato = EdicaoInvalida("use uma lista de {pagina, paragrafo, ...}, com página e parágrafo a partir de 1 e só o que muda.")
    if not isinstance(v, list):
        raise formato
    if not v:
        raise EdicaoInvalida("não há alteração para aplicar.")
    if len(v) > MAX_EDICOES:
        raise EdicaoInvalida(f"aplique até {MAX_EDICOES} parágrafos por vez.")
    vistos: set[tuple[int, int]] = set()
    total, saida = 0, []
    for e in v:
        if not isinstance(e, dict) or not {"pagina", "paragrafo"} <= set(e) or set(e) - _CHAVES:
            raise formato
        pg, n = e["pagina"], e["paragrafo"]
        if type(pg) is not int or type(n) is not int or not 1 <= pg <= 100_000 or not 1 <= n <= 100_000:
            raise formato
        if (pg, n) in vistos:
            raise EdicaoInvalida(f"o parágrafo {n} da página {pg} aparece mais de uma vez.")
        vistos.add((pg, n))
        onde = f"no parágrafo {n} da página {pg}"
        x: dict = {"pagina": pg, "paragrafo": n}
        if "texto" in e:
            if not isinstance(e["texto"], str):
                raise formato
            t = _limpar(e["texto"])
            if len(t) > MAX_TEXTO or any(c != "\n" and not c.isprintable() for c in t):
                raise EdicaoInvalida(f"{onde}, o texto tem até {MAX_TEXTO} caracteres, sem caracteres de controle.")
            x["texto"] = t
            total += len(t)
        if "fonte" in e:
            if e["fonte"] not in FONTES:
                raise EdicaoInvalida(f"{onde}, a fonte é helvetica, times ou courier.")
            x["fonte"] = e["fonte"]
        for k in ("negrito", "italico", "sublinhado"):
            if k in e:
                if type(e[k]) is not bool:
                    raise formato
                x[k] = e[k]
        if "tamanho" in e:
            if not _numero(e["tamanho"], *TAMANHO):
                raise EdicaoInvalida(f"{onde}, o tamanho vai de {TAMANHO[0]} a {TAMANHO[1]} pontos.")
            x["tamanho"] = round(float(e["tamanho"]), 2)
        if "cor" in e:
            if not isinstance(e["cor"], str) or not _COR.match(e["cor"]):
                raise EdicaoInvalida(f"{onde}, a cor é no formato #RRGGBB.")
            x["cor"] = e["cor"].upper()
        if "alinhamento" in e:
            if e["alinhamento"] not in ALINHAMENTOS:
                raise EdicaoInvalida(f"{onde}, o alinhamento é esquerda, centro, direita ou justificado.")
            x["alinhamento"] = e["alinhamento"]
        for k in ("dx", "dy"):
            if k in e:
                if not _numero(e[k], -DESLOCAMENTO, DESLOCAMENTO):
                    raise EdicaoInvalida(f"{onde}, o deslocamento vai até {DESLOCAMENTO} pontos para cada lado.")
                if round(float(e[k]), 2):
                    x[k] = round(float(e[k]), 2)
        if "largura" in e:
            if not _numero(e["largura"], *LARGURA):
                raise EdicaoInvalida(f"{onde}, a largura vai de {LARGURA[0]} a {LARGURA[1]} pontos.")
            x["largura"] = round(float(e["largura"]), 2)
        mudancas = set(x) - {"pagina", "paragrafo"}
        if not mudancas:
            raise EdicaoInvalida(f"{onde}, não há nada a mudar.")
        if x.get("texto") == "" and len(mudancas) > 1:
            raise EdicaoInvalida(f"{onde}, apagar o parágrafo não combina com outras mudanças.")
        saida.append(x)
    if total > MAX_TEXTO_TOTAL:
        raise EdicaoInvalida(f"o texto das alterações passa de {MAX_TEXTO_TOTAL} caracteres; aplique em partes.")
    if len({x["pagina"] for x in saida}) > MAX_PAGINAS:
        raise EdicaoInvalida(f"aplique em até {MAX_PAGINAS} páginas por vez.")
    return sorted(saida, key=lambda x: (x["pagina"], x["paragrafo"]))


def conferir_referencias(leitura: dict, edicoes: list[dict]) -> None:
    """Cada alteração aponta para um parágrafo que existe na leitura guardada, editável, e que continua dentro da página."""
    paginas = {p["pagina"]: p for p in leitura["paginas"]}
    for e in edicoes:
        pg = paginas.get(e["pagina"])
        if pg is None:
            raise EdicaoInvalida(f"a página {e['pagina']} não foi lida nesta edição.")
        if e["paragrafo"] > len(pg["paragrafos"]):
            raise EdicaoInvalida(f"a página {e['pagina']} tem {len(pg['paragrafos'])} parágrafo(s) na leitura; "
                                 f"não existe o parágrafo {e['paragrafo']}.")
        par = pg["paragrafos"][e["paragrafo"] - 1]
        onde = f"o parágrafo {e['paragrafo']} da página {e['pagina']}"
        if par["recorte"]:
            raise EdicaoInvalida(f"{onde} é desenhado como recorte (clipping) e não pode ser editado.")
        if not ({"dx", "dy", "largura"} & set(e)):
            continue
        x, y, w, h = par["caixa"]
        if "largura" in e:
            deitada = pg["rotacao"] in (90, 270)
            limite = pg["altura"] if deitada else pg["largura"]
            if e["largura"] > limite + FOLGA_PAGINA:
                raise EdicaoInvalida(f"{onde} ficaria mais largo que a página ({limite:.0f} pontos).")
            nova = e["largura"]  # o texto reflui a partir do começo da linha, que na tela depende da rotação
            if pg["rotacao"] == 0:
                w = nova
            elif pg["rotacao"] == 180:
                x, w = x + w - nova, nova
            elif pg["rotacao"] == 90:
                h = nova
            else:
                y, h = y + h - nova, nova
        x, y = x + e.get("dx", 0.0), y + e.get("dy", 0.0)
        if x < -FOLGA_PAGINA or y < -FOLGA_PAGINA or x + w > pg["largura"] + FOLGA_PAGINA or y + h > pg["altura"] + FOLGA_PAGINA:
            raise EdicaoInvalida(f"{onde} sairia da página. Texto fora da área visível continuaria no arquivo sem aparecer.")


def pedido_componente(leitura: dict, edicoes: list[dict]) -> list[dict]:
    """As alterações nos termos do componente: alinhamento pelo nome do PdfCraft e deslocamento na orientação da página
    sem rotação (a rotação vem da leitura guardada, nunca do pedido)."""
    rotacoes = {p["pagina"]: p["rotacao"] for p in leitura["paginas"]}
    saida = []
    for e in edicoes:
        x = {k: v for k, v in e.items() if k not in ("dx", "dy", "alinhamento")}
        if "alinhamento" in e:
            x["alinhamento"] = ALINHAMENTOS[e["alinhamento"]]
        if e.get("dx") or e.get("dy"):
            dx, dy = _GIRO[rotacoes.get(e["pagina"], 0)](e.get("dx", 0.0), e.get("dy", 0.0))
            x["dx"], x["dy"] = dx + 0.0, dy + 0.0  # sem -0.0
        saida.append(x)
    return saida


def geometria(dados: bytes) -> list[tuple[float, float, int]]:
    """(largura, altura, rotação) de cada página como é exibida: a caixa visível (CropBox), já girada, em pontos (vezes a UserUnit), como as caixas."""
    saida = []
    for pg in PdfReader(pdf_util.como_arquivo(dados)).pages:
        try:
            r = int(pg.rotation) % 360
        except (TypeError, ValueError):
            r = 0
        r = r if r in (0, 90, 180, 270) else 0
        w, h = abs(float(pg.cropbox.width)), abs(float(pg.cropbox.height))
        unidade = pg["/UserUnit"] if "/UserUnit" in pg else 1
        if isinstance(unidade, (int, float)) and 0 < unidade <= 100:
            w, h = w * float(unidade), h * float(unidade)
        if r in (90, 270):
            w, h = h, w
        saida.append((round(w, 2), round(h, 2), r))
    return saida


def resumo(leitura: dict) -> dict:
    """O que vai para o resultado do trabalho (visível nas listas): só contagens, nunca o texto lido."""
    todos = [x for p in leitura["paginas"] for x in p["paragrafos"]]
    return {"paginas": len(leitura["paginas"]), "paragrafos": len(todos), "recortados": sum(1 for x in todos if x["recorte"])}


def relatorio(leitura: dict, *, versao_id: str, paginas: str) -> dict:
    """O relatório cifrado: a leitura inteira, servida só a quem pediu, e a base da aplicação."""
    return {"tipo": "edicao_texto", "versao_id": str(versao_id), "paginas_pedidas": paginas or "", "ferramenta": FERRAMENTA,
            **resumo(leitura), "paginas": leitura["paginas"]}


def leitura_do_relatorio(rel: dict) -> dict:
    return {"paginas": rel["paginas"]}


def coincidem(leitura: dict, feito: dict, tolerancia: float = TOLERANCIA_PT) -> bool:
    """As páginas lidas de novo ao aplicar (antes de editar) têm os mesmos parágrafos, textos e caixas da leitura?"""
    lidas = {p["pagina"]: p["paragrafos"] for p in leitura["paginas"]}
    for p in feito["paginas"]:
        a, b = lidas.get(p["pagina"]), p["antes"]
        if a is None or len(a) != len(b):
            return False
        for x, y in zip(a, b):
            if x["texto"] != y["texto"] or any(abs(i - j) > tolerancia for i, j in zip(x["caixa"], y["caixa"])):
                return False
    return True


def _sem_espacos(texto: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", texto or ""))


def _cruzam(a: list[float], b: list[float]) -> bool:
    return min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]) > 0.5 and min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]) > 0.5


def conferir(original: bytes, novo: bytes, leitura: dict, edicoes: list[dict], feito: dict) -> dict:
    """Conferência do PDF editado. Com o pypdf (outro leitor, não o PdfCraft): as mesmas páginas, o texto das páginas não
    editadas igual, cada texto novo presente e cada parágrafo apagado ausente da sua página. Na releitura do PdfCraft
    (no mesmo processo, depois de editar): cada texto novo presente e, quando o parágrafo continua separado dos vizinhos,
    o tamanho pedido e, se só foi movido, a posição. O PdfCraft reagrupa as linhas ao reler: um parágrafo editado que
    cruza outro texto ou passou a ser lido junto com ele marca a página em "sobreposicoes", para a pessoa conferir."""
    a, b = PdfReader(pdf_util.como_arquivo(original)), PdfReader(pdf_util.como_arquivo(novo))
    if len(a.pages) != len(b.pages):
        return {"estado": "divergente", "motivo": "o número de páginas mudou."}
    editadas = sorted({e["pagina"] for e in edicoes})
    for i, (pa, pb) in enumerate(zip(a.pages, b.pages), 1):
        if i not in editadas and _sem_espacos(pa.extract_text()) != _sem_espacos(pb.extract_text()):
            return {"estado": "divergente", "motivo": f"o texto da página {i}, que não foi editada, mudou."}
    lidas = {p["pagina"]: p["paragrafos"] for p in leitura["paginas"]}
    depois = {p["pagina"]: p["depois"] for p in feito["paginas"]}
    antes_txt = {pg: _sem_espacos(a.pages[pg - 1].extract_text()) for pg in editadas}
    depois_txt = {pg: _sem_espacos(b.pages[pg - 1].extract_text()) for pg in editadas}
    removidos = movidos = 0
    sobrepostas: set[int] = set()
    for e in edicoes:
        pg, par = e["pagina"], lidas[e["pagina"]][e["paragrafo"] - 1]
        if e.get("texto") == "":
            removidos += 1
            velho = _sem_espacos(par["texto"])
            if velho and depois_txt[pg].count(velho) >= antes_txt[pg].count(velho):
                return {"estado": "divergente", "motivo": f"um parágrafo apagado na página {pg} continua no texto do PDF."}
            continue
        movido = "dx" in e or "dy" in e
        movidos += movido
        texto = e.get("texto", par["texto"])
        partes = [x for x in (_sem_espacos(t) for t in texto.split("\n")) if x]
        inteiro = "".join(partes)
        lido = "".join(_sem_espacos(x["texto"]) for x in depois[pg])
        if any(x not in depois_txt[pg] or x not in lido for x in partes):
            return {"estado": "divergente", "motivo": f"um parágrafo editado na página {pg} não aparece no texto do PDF."}
        # os parágrafos lidos que vêm só do texto editado (inteiro ou uma das linhas que viraram parágrafo)
        proprios = [x for x in depois[pg] if (t := _sem_espacos(x["texto"])) and t in inteiro and any(y in t for y in partes)]
        if any(not any(x in _sem_espacos(y["texto"]) for y in proprios) for x in partes):
            sobrepostas.add(pg)  # lido junto com outro texto: tamanho e posição não podem ser conferidos sozinhos
            continue
        if "tamanho" in e and any(abs(x["tamanho"] - e["tamanho"]) >= 0.1 for x in proprios):
            return {"estado": "divergente", "motivo": f"o tamanho pedido para um parágrafo da página {pg} não foi aplicado."}
        if movido and set(e) <= {"pagina", "paragrafo", "dx", "dy"}:  # só mover: a caixa nova é a antiga deslocada
            ex, ey = par["caixa"][0] + e.get("dx", 0.0), par["caixa"][1] + e.get("dy", 0.0)
            if len(proprios) != 1 or abs(proprios[0]["caixa"][0] - ex) > TOLERANCIA_POSICAO or abs(proprios[0]["caixa"][1] - ey) > TOLERANCIA_POSICAO:
                return {"estado": "divergente", "motivo": f"um parágrafo movido na página {pg} não está na posição pedida."}
        if any(_cruzam(x["caixa"], y["caixa"]) for x in proprios for y in depois[pg] if all(y is not z for z in proprios)):
            sobrepostas.add(pg)
    return {"estado": "conferida", "ferramenta": "PdfCraft (text_edit) e pypdf", "paginas": len(b.pages), "paginas_editadas": editadas,
            "editados": len(edicoes), "removidos": removidos, "movidos": movidos, "sobreposicoes": sorted(sobrepostas),
            "fontes": feito["fontes"]}
