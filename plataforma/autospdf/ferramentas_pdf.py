"""Ferramentas próprias sobre PDF, executadas com pypdf (leitor independente do núcleo).

Usadas onde o núcleo MIT do Stirling não oferece a função (comparação, rotação por página no editor
de páginas, leitura de marcadores e metadados) ou para converter dados da interface no formato do
núcleo (áreas de tarja em pontos). Os arquivos são dados não confiáveis: toda falha de leitura vira
um erro legível, sem caminho nem detalhe técnico.
"""
from __future__ import annotations

import difflib
import hashlib
import io
import math
import re
import time
from itertools import accumulate
from typing import Any

from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.constants import UserAccessPermissions
from pypdf.errors import LimitReachedError
from pypdf.generic import (ArrayObject, DictionaryObject, FloatObject, IndirectObject, NameObject, NullObject, NumberObject, StreamObject, TreeObject,
                           read_object)

from . import pdf_util, sobras
from .campos import CamposDemais, Formulario

MAX_MARCADORES = 2000
MAX_PALAVRAS_PAGINA = 20_000
_HERDADOS = ("/Resources", "/MediaBox", "/CropBox", "/Rotate")   # o que uma página recebe dos nós acima dela
MAX_PAGINAS_COMPARACAO = 2000
# Custo da comparação em pares de trechos iguais examinados (perto de 0,2 µs cada). Uma página comum de 600 palavras gasta 40 mil.
MAX_CUSTO_PAREAMENTO = 20_000_000
MAX_CUSTO_PAR = 20_000_000
MAX_CUSTO_COMPARACAO = 500_000_000
# Leitura do texto (o pypdf interpreta de 0,5 a 2 MB de conteúdo por segundo; várias páginas podem dividir um fluxo grande).
MAX_PAGINAS_TEXTO = 20_000
MAX_CARACTERES_TEXTO = 100_000_000
MAX_CONTEUDO_PAGINA = 50 * 1024 * 1024
MAX_CONTEUDO_TEXTO = 2 * 1024 * 1024 * 1024
PRAZO_TEXTO_S = 900
# Para quem espera a resposta na tela e ocupa uma linha de execução da API.
LIMITES_CONSULTA = {"max_paginas": 5000, "max_caracteres": 20_000_000, "max_conteudo_pagina": 5 * 1024 * 1024,
                    "max_conteudo": 100 * 1024 * 1024, "prazo_s": 60}
_ACOES_PARA_FORA = ("/URI", "/GoToR", "/Named")   # as de um marcador que não apontam para uma página deste arquivo
MAX_COORDENADA = 100_000  # pontos; acima disso o núcleo, que usa números de 32 bits, perde precisão na posição da tarja


class ErroPdf(Exception):
    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem


def _leitor(dados: bytes) -> PdfReader:
    try:
        leitor = PdfReader(pdf_util.como_arquivo(dados), strict=False)
        if leitor.is_encrypted:
            try:
                ok = leitor.decrypt("")
            except Exception:
                ok = 0
            if not ok:
                raise ErroPdf("pdf_protegido", "O PDF está protegido por senha. Remova a senha antes de usar esta função.")
        _ = len(leitor.pages)
        return leitor
    except ErroPdf:
        raise
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível ler a estrutura do PDF.") from None


def _rotacao(pagina) -> int:
    try:
        r = int(pagina.get("/Rotate", 0) or 0) % 360
    except (TypeError, ValueError):
        r = 0
    return r if r in (0, 90, 180, 270) else 0


def _caixa(pagina) -> tuple[float, float, float, float]:
    """Caixa visível: x0, y0, largura, altura em pontos. É a parte da CropBox que está dentro da MediaBox, como nos leitores e no
    núcleo; a MediaBox inteira, se não houver CropBox ou se ela estiver toda fora."""
    x0, y0, x1, y1 = _cantos(pagina.cropbox)
    try:
        mx0, my0, mx1, my1 = _cantos(pagina.mediabox)
    except (TypeError, ValueError):  # página sem MediaBox
        return x0, y0, x1 - x0, y1 - y0
    dentro = max(x0, mx0), max(y0, my0), min(x1, mx1), min(y1, my1)
    x0, y0, x1, y1 = dentro if dentro[0] < dentro[2] and dentro[1] < dentro[3] else (mx0, my0, mx1, my1)
    return x0, y0, x1 - x0, y1 - y0


def _cantos(caixa) -> tuple[float, float, float, float]:
    a, b, c, d = (float(v) for v in caixa)
    return min(a, c), min(b, d), max(a, c), max(b, d)


def _exigir_medidas_claras(pagina, numero: int) -> None:
    """Tarja só em página cujas caixas todo leitor entende do mesmo jeito: em caso de dúvida, recusa em vez de cobrir o lugar errado."""
    cantos = []
    for nome in ("/MediaBox", "/CropBox"):
        caixa = pagina.get(nome)
        caixa = caixa.get_object() if caixa is not None else None
        if caixa is None or isinstance(caixa, NullObject):
            continue
        valores = [v.get_object() for v in caixa] if isinstance(caixa, ArrayObject) else []
        if len(valores) != 4 or not all(isinstance(v, (NumberObject, FloatObject)) and math.isfinite(v) and abs(v) <= MAX_COORDENADA for v in valores):
            cantos = []
            break
        cantos.append(_cantos(valores))
    if not cantos or pagina.get("/MediaBox") is None or \
            max(c[0] for c in cantos) >= min(c[2] for c in cantos) or max(c[1] for c in cantos) >= min(c[3] for c in cantos):
        raise ErroPdf("medidas_invalidas", f"As medidas da página {numero} são inválidas e a tarja poderia cair fora do lugar. Recrie o PDF "
                                           "(por exemplo, imprimindo em PDF) e marque a área de novo.")


# ---------------------------------------------------------------------------- leitura
def info_paginas(dados) -> dict:
    """Número de páginas e tamanho exibido (largura, altura em pontos, já considerando a rotação). `onde`: o objeto de cada página,
    para abrir uma delas sem percorrer as outras (`pagina_em`); None se este PDF não permite. `unidades`: as páginas com UserUnit, que
    aqui não entra nas medidas. `desenhar_campos`: há campo preenchido que o núcleo não desenharia (campos.py)."""
    def ler(leitor: PdfReader) -> dict:
        tamanhos, onde, unidades = [], [], {}
        formulario, desenhar = Formulario(leitor), False
        for p in leitor.pages:
            try:
                desenhar = desenhar or formulario.falta_desenho(p)
            except CamposDemais:   # sem conferir todos: quem desenha tenta, e a página se abre de qualquer jeito
                desenhar = True
            onde.append(_onde(leitor, p))   # antes de `_caixa`: o pypdf escreve na página a caixa que ela não tem
            _, _, w, h = _caixa(p)
            if _rotacao(p) in (90, 270):
                w, h = h, w
            tamanhos.append([round(w, 2), round(h, 2)])
            unidade = p["/UserUnit"] if "/UserUnit" in p else 1
            if isinstance(unidade, (int, float)) and unidade != 1 and 0 < unidade <= 100:
                unidades[len(tamanhos)] = float(unidade)
        return {"paginas": len(tamanhos), "tamanhos": tamanhos, "onde": None if None in onde else onde, "unidades": unidades, "desenhar_campos": desenhar}

    try:
        leitor = abrir_sem_conferir(dados)
        if not leitor.is_encrypted:
            return ler(leitor)
    except Exception:   # defeito que só a leitura tolerante contorna
        pass
    leitor = _leitor(dados)
    try:
        return ler(leitor)
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível ler as páginas do PDF.") from None


def protecao(dados) -> dict:
    """O que a senha do PDF impede a quem o abre sem ela. Um PDF que o pypdf não lê conta como livre: quem o abrir decide."""
    livre = {"pede_senha": False, "imprimir": True, "copiar": True, "alterar": True}
    try:
        try:
            leitor = abrir_sem_conferir(dados)
        except Exception:   # defeito que só a leitura tolerante contorna
            leitor = PdfReader(pdf_util.como_arquivo(dados), strict=False)
        if not leitor.is_encrypted:
            return livre
    except Exception:
        return livre
    try:
        abriu = leitor.decrypt("")
    except Exception:   # cifra que o pypdf não conhece, como a de certificado
        abriu = 0
    if not abriu:
        return {**dict.fromkeys(livre, False), "pede_senha": True}
    pode = leitor.user_access_permissions
    return {"pede_senha": False, "imprimir": bool(pode & UserAccessPermissions.PRINT), "copiar": bool(pode & UserAccessPermissions.EXTRACT),
            "alterar": bool(pode & UserAccessPermissions.MODIFY)}


def propriedades(dados: bytes) -> dict[str, str]:
    """Título, autor e demais propriedades do documento; {} se não houver ou não der para ler."""
    try:
        return {k: str(v) for k, v in (_leitor(dados).metadata or {}).items() if isinstance(k, str)}
    except Exception:
        return {}


def rotacoes(dados: bytes) -> list[int]:
    return [_rotacao(p) for p in _leitor(dados).pages]


def impressoes_das_paginas(dados: bytes) -> list[bytes]:
    """Resumo do que desenha cada página (conteúdo, caixa, rotação e imagens), para reconhecê-la em outro arquivo."""
    saida = []
    for p in _leitor(dados).pages:
        h = hashlib.sha256()
        conteudo = p.get_contents()
        h.update(conteudo.get_data() if conteudo is not None else b"")
        h.update(repr(([round(float(v), 2) for v in p.mediabox], _rotacao(p))).encode())
        recursos = p.get("/Resources")
        objetos = recursos.get_object().get("/XObject") if recursos is not None else None
        for nome, o in sorted((objetos.get_object() if objetos is not None else {}).items()):
            h.update(str(nome).encode())
            h.update(getattr(o.get_object(), "_data", b""))   # como está gravado: não decodifica as imagens
        saida.append(h.digest())
    return saida


def abrir_sem_conferir(dados) -> PdfReader:
    """O pypdf tolerante confere, ao abrir, o cabeçalho de todos os objetos: num arquivo grande isso é ler o arquivo quase todo
    (ADR 82). No modo estrito ele não faz isso, mas recusa qualquer defeito no índice. Quem chama trata o erro com a leitura
    tolerante. Depois de aberto, o conteúdo é lido com a tolerância de sempre."""
    leitor = PdfReader(pdf_util.como_arquivo(dados), strict=True)
    leitor.strict = False
    return leitor


def _leitor_direto(arquivo) -> PdfReader:
    """O mesmo que `_leitor`, para um arquivo de acesso direto: sem percorrer o arquivo, se ele permite."""
    try:
        leitor = abrir_sem_conferir(arquivo)
        if not leitor.is_encrypted:
            return leitor
    except Exception:   # defeito que só a leitura tolerante contorna
        pass
    return _leitor(arquivo)


_CABECALHO = 64 * 1024
_INICIO_DO_OBJETO = re.compile(rb"\s*\d+\s+\d+\s+obj\s*")
_FIM_DO_DICIONARIO = re.compile(rb">>\s*stream(\r\n|\n|\r)")


def so_o_dicionario(ref: IndirectObject) -> tuple[DictionaryObject, int]:
    """O dicionário de um fluxo e onde o conteúdo dele começa no arquivo. O pypdf traz o conteúdo junto, e ele pode ter centenas
    de MB. Lança se o objeto não é um fluxo ou não está onde o índice diz."""
    leitor = ref.pdf
    inicio = leitor.xref[ref.generation][ref.idnum]
    leitor.stream.seek(inicio)
    trecho = leitor.stream.read(_CABECALHO)
    abre, fecha = _INICIO_DO_OBJETO.match(trecho), _FIM_DO_DICIONARIO.search(trecho)
    if not abre or not fecha:
        raise ValueError("objeto fora do lugar")
    dicionario = read_object(io.BytesIO(trecho[abre.end():fecha.start() + 2] + b"\n"), leitor)
    if not isinstance(dicionario, DictionaryObject):
        raise ValueError("fluxo sem dicionário")
    return dicionario, inicio + fecha.end()


def _onde(leitor: PdfReader, pagina) -> list[int] | None:
    """[número, geração] do objeto da página. Só vale se subir pelo /Parent dá o mesmo que ela herda na árvore."""
    ref = pagina.indirect_reference
    if ref is None:
        return None
    sozinha = pagina_em(leitor, [ref.idnum, ref.generation])
    igual = all((k in pagina) == (k in sozinha) and (k not in pagina or pagina.raw_get(k) == sozinha.raw_get(k)) for k in _HERDADOS)
    return [ref.idnum, ref.generation] if igual else None


def pagina_em(leitor: PdfReader, onde: list[int]) -> DictionaryObject:
    """A página que está nesse objeto, com o que ela herda, sem percorrer as outras."""
    pagina = DictionaryObject()
    no = IndirectObject(onde[0], onde[1], leitor).get_object()
    pagina.update(no)
    for _ in range(100):
        no = no["/Parent"] if "/Parent" in no else None
        if not isinstance(no, DictionaryObject):
            break
        for k in _HERDADOS:
            if k in no and k not in pagina:
                pagina[NameObject(k)] = no[k]
    return pagina


MAX_VALOR_FICHA = 500


def _texto(valor: Any, limite: int = MAX_VALOR_FICHA) -> str | None:
    if valor is None:
        return None
    t = str(valor).replace("\x00", "").strip()
    return t[:limite] or None


def metadados(dados: bytes) -> dict:
    leitor = _leitor(dados)
    m: dict[str, Any] = {"cortados": []}   # os que não vão inteiros: quem os grava de volta perderia o resto
    try:
        info = leitor.metadata or {}
    except Exception:
        info = {}
    for chave, campo in (("titulo", "/Title"), ("autor", "/Author"), ("assunto", "/Subject"), ("palavras_chave", "/Keywords"),
                         ("criador", "/Creator"), ("produtor", "/Producer")):
        try:
            m[chave] = _texto(info.get(campo))
            if len(str(info.get(campo) or "").strip()) > MAX_VALOR_FICHA:
                m["cortados"].append(chave)
        except Exception:
            m[chave] = None
    for chave, prop in (("criado_em", "creation_date"), ("modificado_em", "modification_date")):
        try:
            d = getattr(info, prop, None)
            m[chave] = d.isoformat() if d else None
        except Exception:
            m[chave] = None
    cabecalho = getattr(leitor, "pdf_header", "") or ""
    m["versao_pdf"] = cabecalho.replace("%PDF-", "")[:8] or None
    m["cifrado"] = bool(leitor.is_encrypted)
    try:
        campos = leitor.get_fields() or {}
    except Exception:
        campos = {}
    m["assinaturas"] = sum(1 for f in campos.values() if isinstance(f, dict) and f.get("/FT") == "/Sig")
    m["formulario"] = sum(1 for f in campos.values() if isinstance(f, dict) and f.get("/FT") != "/Sig")
    try:
        m["anexos"] = sum(len(v) for v in (leitor.attachments or {}).values())
    except Exception:
        m["anexos"] = None
    try:
        m["marcadores"] = _contar_marcadores(leitor.outline)
    except Exception:
        m["marcadores"] = None
    try:
        raiz = leitor.trailer["/Root"].get_object()
        nomes = raiz.get("/Names")
        js = bool(nomes is not None and "/JavaScript" in nomes.get_object())
        acao = raiz.get("/OpenAction")
        if acao is not None:
            acao = acao.get_object()
            js = js or (isinstance(acao, dict) and acao.get("/S") == "/JavaScript")
        m["javascript"] = js
    except Exception:
        m["javascript"] = None
    return m


def _contar_marcadores(lista, nivel: int = 0) -> int:
    n = 0
    for item in lista or []:
        if isinstance(item, list):
            if nivel < 8:
                n += _contar_marcadores(item, nivel + 1)
        else:
            n += 1
        if n > MAX_MARCADORES:
            break
    return n


def marcadores(dados: bytes) -> list[dict]:
    """Árvore de marcadores (sumário lateral) no formato {titulo, pagina, filhos}."""
    leitor = _leitor(dados)
    total = 0

    def conv(lista, nivel: int) -> list[dict]:
        nonlocal total
        saida: list[dict] = []
        for item in lista or []:
            if isinstance(item, list):
                if saida and nivel < 8:
                    saida[-1]["filhos"] = conv(item, nivel + 1)
                continue
            total += 1
            if total > MAX_MARCADORES:
                break
            try:
                pagina = leitor.get_destination_page_number(item)
                pagina = pagina + 1 if isinstance(pagina, int) and pagina >= 0 else None
            except Exception:
                pagina = None
            saida.append({"titulo": _texto(getattr(item, "title", ""), 300) or "(sem título)", "pagina": pagina, "filhos": []})
        return saida

    try:
        return conv(leitor.outline, 0)
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível ler os marcadores do PDF.") from None


def _conteudos(pagina) -> list:
    conteudo = pagina.get("/Contents")
    conteudo = conteudo.get_object() if conteudo is not None else None
    partes = [x.get_object() for x in (conteudo if isinstance(conteudo, ArrayObject) else [conteudo]) if x is not None]
    return [x for x in partes if isinstance(x, StreamObject)]


def _bytes_de_conteudo(partes: list, teto: int) -> int:
    """Tamanho do conteúdo da página já descomprimido; para de somar quando passa do teto."""
    total = 0
    for parte in partes:
        total += len(parte.get_data())
        if total > teto:
            break
    return total


def _largar(fluxos: list) -> None:
    """O pypdf guarda no objeto o que descomprimiu. Somadas, as páginas de um PDF de poucos KB enchiam a memória."""
    for f in fluxos:
        if getattr(f, "decoded_self", None) is not None:
            f.decoded_self = None


def _formularios(pagina) -> list:
    """Os desenhos (Form XObject) que a página pode chamar, também os que estão dentro de outros. Cada um uma vez."""
    achados, abrir = {}, [pagina]
    while abrir:
        try:
            xobjetos = [x.get_object() for x in abrir.pop()["/Resources"].get_object()["/XObject"].get_object().values()]
        except (KeyError, AttributeError, TypeError):
            continue
        for x in xobjetos:
            if isinstance(x, StreamObject) and x.get("/Subtype") == "/Form" and id(x) not in achados:
                achados[id(x)] = x
                abrir.append(x)
    return list(achados.values())


def texto_por_pagina(dados: bytes, *, max_paginas: int | None = None, max_caracteres: int | None = None, max_conteudo_pagina: int | None = None,
                     max_conteudo: int | None = None, prazo_s: float | None = None, estrita: bool = False, campos: bool = False) -> list[str]:
    """Texto de cada página. Passar de um limite é erro (`texto_extenso`), nunca texto pela metade; sem indicação, valem os
    limites do módulo. A página que o leitor não entende sai vazia, ou é erro na leitura `estrita`. `campos`: também o que está preenchido no formulário."""
    textos = Textos(dados, max_paginas=max_paginas, max_caracteres=max_caracteres, max_conteudo_pagina=max_conteudo_pagina,
                    max_conteudo=max_conteudo, prazo_s=prazo_s, estrita=estrita, campos=campos)
    return [textos[i] for i in range(len(textos))]


def _extenso(motivo: str) -> ErroPdf:
    return ErroPdf("texto_extenso", f"Não foi possível ler o texto deste PDF: {motivo}. Divida o arquivo e tente com uma parte.")


class Textos:
    """O texto das páginas, lido quando pedido: quem precisa de duas não espera por três mil. Os limites são os de `texto_por_pagina`
    e somam o que já foi lido. As imagens não são lidas; de um arquivo de acesso direto, com `onde` (info_paginas), as outras páginas
    também não. `campos`: depois do texto da página vem o que está preenchido nos campos à vista, um por linha, com o nome; com `dicas`, com a descrição
    do campo, que não aparece na página."""

    def __init__(self, dados, *, onde: list[list[int]] | None = None, max_paginas: int | None = None, max_caracteres: int | None = None,
                 max_conteudo_pagina: int | None = None, max_conteudo: int | None = None, prazo_s: float | None = None, estrita: bool = False,
                 campos: bool = False, dicas: bool = True) -> None:
        self._direto = not isinstance(dados, bytes)
        self._max_caracteres = max_caracteres or MAX_CARACTERES_TEXTO
        self._max_conteudo_pagina = max_conteudo_pagina or MAX_CONTEUDO_PAGINA
        self._max_conteudo = max_conteudo or MAX_CONTEUDO_TEXTO
        self._fim = time.monotonic() + (prazo_s or PRAZO_TEXTO_S)
        self._estrita, self._conteudo, self._caracteres = estrita, 0, 0
        self._leitor = _leitor_direto(dados) if self._direto else _leitor(dados)
        self._onde = onde if self._direto and not self._leitor.is_encrypted else None
        self._sabidas: dict[tuple[int, int], bool] = {}
        self._formulario, self._dicas = Formulario(self._leitor) if campos else None, dicas
        max_paginas = max_paginas or MAX_PAGINAS_TEXTO
        if len(self) > max_paginas:
            raise _extenso(f"ele tem mais de {max_paginas} páginas")

    def __len__(self) -> int:
        return len(self._onde) if self._onde else len(self._leitor.pages)

    def _conferir_prazo(self) -> None:
        if time.monotonic() > self._fim:
            raise _extenso("a leitura demorou demais")

    def _pagina(self, indice: int) -> PageObject:
        return sem_imagens(pagina_em(self._leitor, self._onde[indice]) if self._onde else self._leitor.pages[indice], self._leitor, self._sabidas)

    def __getitem__(self, indice: int) -> str:
        if not 0 <= indice < len(self):
            raise IndexError(indice)
        na_pagina, formularios = 0, []

        def contar(texto: str, *_: Any) -> None:
            nonlocal na_pagina
            na_pagina += len(texto or "")

        def a_cada_comando(comando: bytes, *_: Any) -> None:
            self._conferir_prazo()
            if self._caracteres + na_pagina > self._max_caracteres:   # um desenho chamado mil vezes repete o texto mil vezes
                raise _extenso("o texto é grande demais")
            if comando == b"Do":
                _largar(formularios)

        try:
            p = self._pagina(indice)
            partes = _conteudos(p)
            tamanho = _bytes_de_conteudo(partes, self._max_conteudo_pagina)
            self._conteudo += tamanho
            if tamanho > self._max_conteudo_pagina or self._conteudo > self._max_conteudo:
                raise _extenso("o conteúdo das páginas é grande demais")
            # Formulários podem se chamar em cadeia: nessas páginas prazo e tamanho são conferidos a cada comando. Nas outras o
            # pypdf lê até 2 milhões de comandos (poucos segundos) e nem interpreta a página que só tem desenho.
            formularios = _formularios(p)
            texto = (p.extract_text(visitor_operand_before=a_cada_comando, visitor_text=contar) if formularios else p.extract_text()) or ""
            _largar(partes + formularios)
        except ErroPdf:
            raise
        except LimitReachedError:   # vazia ela não é: quem compara textos não pode tomá-la por conferida
            raise _extenso("o conteúdo das páginas é grande demais") from None
        except Exception:
            if self._estrita:
                raise ErroPdf("pdf_ilegivel", "Não foi possível ler o texto de uma das páginas deste PDF.") from None
            texto = ""
        self._conferir_prazo()  # também aqui: o pypdf engole o erro levantado dentro de um formulário
        if self._formulario is not None:
            na_pagina, linhas = len(texto), {}
            for linha in self._formulario.linhas(p, self._dicas):   # mil campos podem repetir o mesmo valor enorme
                contar(linha)
                a_cada_comando(b"")
                linhas[linha] = None
            texto = "\n".join(filter(None, (texto, *linhas)))
        self._caracteres += len(texto)
        if self._caracteres > self._max_caracteres:
            raise _extenso("o texto é grande demais")
        return texto


_IMAGEM_VAZIA = DictionaryObject({NameObject("/Subtype"): NameObject("/Image")})


def sem_imagens(original: DictionaryObject, leitor: PdfReader, sabidas: dict[tuple[int, int], bool]) -> PageObject:
    """Cópia da página com as imagens dos recursos vazias: para ler o texto, o pypdf traria cada uma à memória (e a guardaria) só para
    ver que não tem texto. `sabidas` guarda, de uma página para outra, quais desenhos são imagens."""
    pagina = PageObject(leitor)
    pagina.update(original)
    recursos = pagina.get("/Resources")
    recursos = recursos.get_object() if recursos is not None else None
    desenhos = recursos.get("/XObject") if isinstance(recursos, DictionaryObject) else None
    desenhos = desenhos.get_object() if desenhos is not None else None
    if not isinstance(desenhos, DictionaryObject):
        return pagina
    ficam = DictionaryObject()
    for nome in desenhos:
        ref = desenhos.raw_get(nome)
        if isinstance(ref, IndirectObject):
            chave = (ref.idnum, ref.generation)
            if chave not in sabidas:
                try:
                    sabidas[chave] = so_o_dicionario(ref)[0].get("/Subtype") == "/Image"
                except Exception:   # fora do lugar que o índice diz: o pypdf que procure
                    sabidas[chave] = False
            if sabidas[chave]:
                ref = _IMAGEM_VAZIA   # sem o nome, o pypdf avisaria no registro a cada uso
        ficam[NameObject(nome)] = ref
    copia = DictionaryObject({NameObject(k): recursos.raw_get(k) for k in recursos})
    copia[NameObject("/XObject")] = ficam
    pagina[NameObject("/Resources")] = copia
    return pagina


def paginas_so_texto(leitor: PdfReader):
    """As páginas do documento, para quem só vai ler o texto delas."""
    sabidas: dict[tuple[int, int], bool] = {}
    for p in leitor.pages:
        yield sem_imagens(p, leitor, sabidas)


# ---------------------------------------------------------------------------- transformações
def _copiar_marcadores(leitor: PdfReader, escritor: PdfWriter, novas: dict[int, IndirectObject]) -> None:
    """Refaz a árvore de marcadores. `novas`: de cada página do original (a partir de 0) que ficou, a primeira cópia no resultado.

    O marcador de uma página excluída sai; se algum filho dele fica, continua, e leva ao primeiro que ficou. Nenhuma referência a página do
    original é copiada: ela traria a página excluída de volta para dentro do arquivo."""
    def que_ficam(lista: list) -> list[tuple[Any, ArrayObject | None, list]]:
        saida = []
        for i, item in enumerate(lista):   # os filhos vêm numa lista logo depois do pai
            if isinstance(item, list):
                continue
            filhos = que_ficam(lista[i + 1]) if i + 1 < len(lista) and isinstance(lista[i + 1], list) else []
            pagina = item["/Page"]
            if not isinstance(pagina, int):
                pagina = leitor.get_destination_page_number(item)
            if pagina is None:
                destino = None
            elif pagina in novas:
                destino = ArrayObject([novas[pagina], *item.dest_array[1:]])
            elif filhos:
                destino = filhos[0][1]
            else:
                continue
            saida.append((item, destino, filhos))
        return saida

    def gravar(ramo: list, pai: IndirectObject | None) -> None:
        for item, destino, filhos in ramo:
            novo = TreeObject()
            for chave in ("/Title", "/C", "/F"):
                if chave in item:
                    novo[NameObject(chave)] = item[chave]
            acao = item.node.get("/A")
            acao = acao.get_object() if acao is not None else None
            if destino is not None:
                novo[NameObject("/Dest")] = ArrayObject(destino)
            elif isinstance(acao, DictionaryObject) and acao.get("/S") in _ACOES_PARA_FORA:
                novo[NameObject("/A")] = acao.clone(escritor, ignore_fields=("/Next",))
            gravar(filhos, escritor.add_outline_item_dict(novo, pai, is_open=item["/%is_open%"].value))

    try:
        arvore = que_ficam(leitor.outline)
    except Exception:   # seguir sem eles seria perdê-los calado; o editor abre este PDF e põe outros no lugar
        raise ErroPdf("pdf_ilegivel", "Não foi possível ler os marcadores deste PDF. Troque-os por novos em “Editar marcadores” e organize as páginas "
                                      "de novo.") from None
    gravar(arvore, None)


def _copiar_anexos(leitor: PdfReader, escritor: PdfWriter) -> None:
    """Os arquivos guardados no documento, e a marca de portfólio. Os presos a uma página (clipe) já vêm com ela."""
    raiz = leitor.root_object
    nomes = raiz.get("/Names")
    nomes = nomes.get_object() if nomes is not None else None
    if isinstance(nomes, DictionaryObject) and "/EmbeddedFiles" in nomes:
        lista = nomes.raw_get("/EmbeddedFiles").clone(escritor)
        escritor.root_object[NameObject("/Names")] = escritor._add_object(DictionaryObject({NameObject("/EmbeddedFiles"): lista}))
    for chave in ("/AF", "/Collection"):
        if chave in raiz:
            escritor.root_object[NameObject(chave)] = raiz.raw_get(chave).clone(escritor)


def com_o_que_herdam(dados: bytes) -> bytes:
    """A medida, o giro e as fontes podem estar no grupo de páginas em vez de em cada uma. O núcleo, em algumas ferramentas, muda a página de arquivo sem
    levar isso: aqui cada uma passa a ter o seu. Se nada é herdado, os mesmos bytes."""
    leitor = _leitor(dados)
    try:
        pilha, vistos, herda = [leitor.trailer["/Root"].get_object().raw_get("/Pages")], set(), False
        while pilha and not herda:
            no = pilha.pop().get_object()
            if not isinstance(no, DictionaryObject) or "/Kids" not in no or id(no) in vistos:
                continue
            vistos.add(id(no))
            herda = any(k in no for k in _HERDADOS)
            pilha += list(no["/Kids"].get_object())
        if not herda:
            return dados
        escritor, saida = PdfWriter(clone_from=leitor), io.BytesIO()
        for minha, dela in zip(escritor.pages, leitor.pages):
            for k in _HERDADOS:
                if k not in minha and k in dela:   # o pypdf já resolve a herança ao listar as páginas
                    minha[NameObject(k)] = dela.raw_get(k).clone(escritor)
        escritor.write(saida)
    except Exception:   # o núcleo ainda pode ler o arquivo como ele está
        return dados
    return saida.getvalue()


def nomes_dos_anexos(dados) -> list[str]:
    """Os arquivos guardados no PDF, fora das páginas; vazio também quando essa parte não pode ser lida."""
    try:
        return list(_leitor(dados).attachments)
    except Exception:
        return []


def ficou_no_original(antes: bytes, depois: bytes) -> str | None:
    """A frase que diz o que o PDF levava além do desenho das páginas e o resultado não leva, ou None. O núcleo não avisa quando refaz as páginas."""
    def contar(dados: bytes) -> list[int]:
        leitor, links, comentarios = _leitor(dados), 0, 0
        for p in leitor.pages:
            for a in p.get("/Annots") or []:
                a = a.get_object()
                tipo = a.get("/Subtype") if isinstance(a, dict) else None
                links += tipo == "/Link"
                comentarios += tipo not in (None, "/Link", "/Widget", "/Popup") and bool(str(a.get("/Contents") or "").strip())
        return [_contar_marcadores(leitor.outline), len(nomes_dos_anexos(dados)), links, comentarios]

    try:
        faltam = [max(0, a - d) for a, d in zip(contar(antes), contar(depois))]
    except Exception:   # é só um aviso: um defeito aqui não derruba o resultado
        return None
    nomes = (("marcador", "marcadores"), ("anexo", "anexos"), ("link", "links"), ("comentário", "comentários"))
    partes = [f"{'o texto de ' if um == 'comentário' else ''}{n} {um if n == 1 else varios}" for n, (um, varios) in zip(faltam, nomes) if n]
    if not partes:
        return None
    return f"{'Ficou' if len(partes) == 1 and sum(faltam) == 1 else 'Ficaram'} só no original: {' e '.join(filter(None, (', '.join(partes[:-1]), partes[-1])))}."


_PINTA = re.compile(rb"(?:^|[\s\])>])(?:Do|BI|sh|[fFSsbB]\*?)(?=\s|$)")
_COR_OU_PINTURA = re.compile(rb"(?:^|(?<=[\s\])>]))(?:((?:[\d.+-]+\s+){1,4})(g|rg|k)|([qQ])|(cs|scn?)|(f\*?|F)|(Do|BI|sh|[SsbB]\*?))(?=[\s\[(</]|$)")
_BRANCO = {b"g": [1.0], b"rg": [1.0] * 3, b"k": [0.0] * 4}


def tem_desenho(pagina, so_visivel: bool = False) -> bool:
    """Se a página tem traço, preenchimento ou imagem. `so_visivel`: o fundo pintado de branco não conta."""
    try:
        conteudo = pagina.get_contents()
        dados = conteudo.get_data() if conteudo is not None else b""
        if not so_visivel or not _PINTA.search(dados):
            return bool(_PINTA.search(dados))
        branco, pilha = False, []
        for numeros, cor, estado, outra, preenche, resto in _COR_OU_PINTURA.findall(dados):
            if cor:
                valores = [float(x) for x in numeros.split()]
                branco = valores[-len(_BRANCO[cor]):] == _BRANCO[cor]
            elif estado == b"q":
                pilha.append(branco)
            elif estado:
                branco = pilha.pop() if pilha else False
            elif outra:   # cor de outro espaço, ou padrão: não se sabe qual é
                branco = False
            elif resto or not branco:
                return True
        return False
    except Exception:   # página que o leitor não entende: melhor avisar
        return True


def sem_paginas_retiradas(dados: bytes) -> bytes:
    """O resultado de uma ferramenta que tira páginas, sem o que restou delas dentro do arquivo (ver sobras.py). Sem restos, os mesmos bytes."""
    leitor = _leitor(dados)
    try:
        if not sobras.ha(leitor):
            return dados
        escritor = PdfWriter(clone_from=leitor)
        sobras.tirar(escritor)
        saida = io.BytesIO()
        escritor.write(saida)
    except Exception:   # entregar assim mesmo seria dizer que a página saiu sem saber
        raise ErroPdf("pdf_ilegivel", "Não foi possível conferir se as páginas retiradas saíram mesmo do arquivo. O resultado foi descartado.") from None
    return saida.getvalue()


def organizar(dados: bytes, plano: list[dict]) -> bytes:
    """Nova ordem, rotação por página e exclusão (páginas fora do plano), com os marcadores e os anexos. Implementação própria com pypdf."""
    leitor = _leitor(dados)
    n = len(leitor.pages)
    for item in plano:
        if item["pagina"] > n:
            raise ErroPdf("pagina_inexistente", f"A página {item['pagina']} não existe: o PDF tem {n} página(s).")
    escritor = PdfWriter()
    novas: dict[int, IndirectObject] = {}
    try:
        for item in plano:
            pagina = escritor.add_page(leitor.pages[item["pagina"] - 1])
            novas.setdefault(item["pagina"] - 1, pagina.indirect_reference)
            if item["rotacao"]:
                pagina.rotate(item["rotacao"])
        _copiar_marcadores(leitor, escritor, novas)
        _copiar_anexos(leitor, escritor)
        sobras.tirar(escritor)
        try:
            if leitor.metadata:
                escritor.add_metadata({k: str(v) for k, v in leitor.metadata.items() if isinstance(k, str)})
        except Exception:
            pass
        saida = io.BytesIO()
        escritor.write(saida)
    except ErroPdf:
        raise
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível reorganizar as páginas deste PDF.") from None
    return saida.getvalue()


def conferir_organizacao(original: bytes, resultado: bytes, plano: list[dict]) -> dict:
    """Leitor independente: cada página do resultado tem o texto da página pedida, na ordem pedida."""
    try:
        a = texto_por_pagina(original)
        b = texto_por_pagina(resultado)
        rot = [_rotacao(p) for p in _leitor(resultado).pages]
        rot_orig = [_rotacao(p) for p in _leitor(original).pages]
    except ErroPdf:
        return {"estado": "nao_conferida", "motivo": "leitura independente falhou"}
    if len(b) != len(plano):
        return {"estado": "divergente", "paginas_esperadas": len(plano), "paginas_obtidas": len(b)}
    for i, item in enumerate(plano):
        if _norm(b[i]) != _norm(a[item["pagina"] - 1]):
            return {"estado": "divergente", "posicao": i + 1}
        if rot[i] != (rot_orig[item["pagina"] - 1] + item["rotacao"]) % 360:
            return {"estado": "divergente", "posicao": i + 1, "motivo": "rotação"}
    return {"estado": "conferida", "leitor": "pypdf", "paginas": len(b)}


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", t or "").strip()


def _para_pagina_sem_rotacao(rot: int, x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
    """Converte frações da página exibida (origem no canto superior esquerdo) para a página sem rotação."""
    if rot == 90:
        return y, 1 - x - w, h, w
    if rot == 180:
        return 1 - x - w, 1 - y - h, w, h
    if rot == 270:
        return 1 - y - h, x, h, w
    return x, y, w, h


def campos_tarja(dados: bytes, regioes: list[dict]) -> list[tuple[str, str]]:
    """Converte áreas em frações (0..1 a partir do canto superior esquerdo da página exibida) para o
    formato de /api/v1/security/redact do núcleo: pontos, com y medido do topo da caixa da página."""
    leitor = _leitor(dados)
    n = len(leitor.pages)
    campos: list[tuple[str, str]] = []
    for i, r in enumerate(regioes):
        if r["pagina"] > n:
            raise ErroPdf("pagina_inexistente", f"A página {r['pagina']} não existe: o PDF tem {n} página(s).")
        p = leitor.pages[r["pagina"] - 1]
        _exigir_medidas_claras(p, r["pagina"])
        x0, y0, largura, altura = _caixa(p)
        fx, fy, fw, fh = _para_pagina_sem_rotacao(_rotacao(p), r["x"], r["y"], r["largura"], r["altura"])
        # O núcleo desenha em (x, altura - y - h) sem somar a origem da caixa; compensamos a origem aqui.
        x = x0 + fx * largura
        y = fy * altura - y0
        campos += [(f"redactions[{i}].page", str(r["pagina"])), (f"redactions[{i}].x", f"{x:.3f}"),
                   (f"redactions[{i}].y", f"{y:.3f}"), (f"redactions[{i}].width", f"{fw * largura:.3f}"),
                   (f"redactions[{i}].height", f"{fh * altura:.3f}"), (f"redactions[{i}].color", "#000000")]
    return campos


# ---------------------------------------------------------------------------- comparação
def _palavras(texto: str) -> list[str]:
    return re.findall(r"\S+", texto or "")[:MAX_PALAVRAS_PAGINA]


class _CustoExcedido(Exception):
    pass


class _Comparador(difflib.SequenceMatcher):
    """SequenceMatcher com teto: cada busca é cobrada antes de rodar, pelo máximo de pares iguais que pode examinar. Dentro do
    teto o resultado é o mesmo; textos muito repetitivos, que levariam horas, param com _CustoExcedido."""

    def __init__(self, a: list[str], b: list[str], teto: int) -> None:
        super().__init__(a=a, b=b, autojunk=False)
        self.teto, self.custo = teto, 0
        self._ate = [0, *accumulate(1 + len(self.b2j.get(x, ())) for x in a)]

    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        self.custo += self._ate[len(self.a) if ahi is None else ahi] - self._ate[alo]
        if self.custo > self.teto:
            raise _CustoExcedido
        return super().find_longest_match(alo, ahi, blo, bhi)


def _so_pontas(a: list[str], b: list[str]) -> list[tuple[str, int, int, int, int]]:
    """Diferença barata, no formato de get_opcodes: o começo e o fim iguais, e o meio inteiro como trocado."""
    menor = min(len(a), len(b))
    i = next((k for k in range(menor) if a[k] != b[k]), menor)
    f = next((k for k in range(menor - i) if a[-1 - k] != b[-1 - k]), menor - i)
    fa, fb = len(a) - f, len(b) - f
    meio = "replace" if i < fa and i < fb else "delete" if i < fa else "insert"
    return [o for o in (("equal", 0, i, 0, i), (meio, i, fa, i, fb), ("equal", fa, len(a), fb, len(b))) if o[1] < o[2] or o[3] < o[4]]


def _trechos(a: list[str], b: list[str], operacoes: list[tuple[str, int, int, int, int]]) -> list[dict]:
    saida: list[dict] = []
    for tag, i1, i2, j1, j2 in operacoes:
        if tag == "equal":
            saida.append({"tipo": "igual", "texto": " ".join(a[i1:i2])})
        if tag in ("delete", "replace"):
            saida.append({"tipo": "removido", "texto": " ".join(a[i1:i2])})
        if tag in ("insert", "replace"):
            saida.append({"tipo": "adicionado", "texto": " ".join(b[j1:j2])})
    return saida


def parear_paginas(na: list[str], nb: list[str]) -> tuple[list[tuple[int | None, int | None]], bool]:
    """Qual página de um corresponde a qual do outro, pelo texto delas (índices de 0; None onde ela só existe no outro), para tolerar
    páginas inseridas ou retiradas. O segundo valor diz se, por custo, as do meio foram pareadas só pela posição."""
    por_posicao = False
    try:
        pareamento = _Comparador(na, nb, MAX_CUSTO_PAREAMENTO).get_opcodes()
    except _CustoExcedido:
        pareamento, por_posicao = _so_pontas(na, nb), True
    pares: list[tuple[int | None, int | None]] = []
    for tag, i1, i2, j1, j2 in pareamento:
        comuns = min(i2 - i1, j2 - j1) if tag in ("equal", "replace") else 0
        pares += [(i1 + k, j1 + k) for k in range(comuns)]
        pares += [(i, None) for i in range(i1 + comuns, i2)]
        pares += [(None, j) for j in range(j1 + comuns, j2)]
    return pares, por_posicao


AVISO_POR_POSICAO = "Os documentos repetem páginas demais: as do meio foram comparadas pela posição, sem procurar páginas inseridas ou removidas."


def comparar(a: bytes, b: bytes) -> dict:
    """Compara o texto de dois PDFs, com o que está preenchido nos campos de formulário. Primeiro alinha as páginas (para tolerar páginas
    inseridas ou removidas), depois compara palavra a palavra as páginas pareadas. Não compara imagens nem formatação. Acima do teto de custo,
    a página sai sem o detalhe das palavras ("detalhada": False) e o resumo avisa."""
    ta = texto_por_pagina(a, campos=True)[:MAX_PAGINAS_COMPARACAO]
    tb = texto_por_pagina(b, campos=True)[:MAX_PAGINAS_COMPARACAO]
    na, nb = [_norm(t) for t in ta], [_norm(t) for t in tb]
    paginas: list[dict] = []
    gasto = sem_detalhe = 0

    def par(i: int, j: int) -> None:
        pa, pb = _palavras(ta[i]), _palavras(tb[j])
        pagina = {"pagina": j + 1, "pagina_a": i + 1, "pagina_b": j + 1, "estado": "igual" if pa == pb else "alterada"}
        paginas.append(pagina)
        if pa == pb:
            pagina["trechos"] = [{"tipo": "igual", "texto": " ".join(pa)}]
            return
        nonlocal gasto, sem_detalhe
        sm = _Comparador(pa, pb, min(MAX_CUSTO_PAR, MAX_CUSTO_COMPARACAO - gasto))
        try:
            operacoes = sm.get_opcodes()
            gasto += sm.custo
        except _CustoExcedido:
            gasto += min(sm.custo, sm.teto)
            operacoes = _so_pontas(pa, pb)
            pagina["detalhada"] = False
            sem_detalhe += 1
        pagina["trechos"] = _trechos(pa, pb, operacoes)

    pares, por_posicao = parear_paginas(na, nb)
    for i, j in pares:
        if i is not None and j is not None:
            par(i, j)
        elif i is not None:
            paginas.append({"pagina": i + 1, "pagina_a": i + 1, "pagina_b": None, "estado": "somente_a",
                            "trechos": [{"tipo": "removido", "texto": " ".join(_palavras(ta[i]))}]})
        else:
            paginas.append({"pagina": j + 1, "pagina_a": None, "pagina_b": j + 1, "estado": "somente_b",
                            "trechos": [{"tipo": "adicionado", "texto": " ".join(_palavras(tb[j]))}]})
    resumo = {"paginas_a": len(ta), "paginas_b": len(tb),
              "iguais": sum(1 for p in paginas if p["estado"] == "igual"),
              "alteradas": sum(1 for p in paginas if p["estado"] != "igual"),
              "sem_texto": sum(1 for t in ta + tb if not t.strip())}
    avisos = []
    if por_posicao:
        avisos.append(AVISO_POR_POSICAO)
    if sem_detalhe:
        resumo["paginas_sem_detalhe"] = sem_detalhe
        avisos.append(f"Em {sem_detalhe} página(s) o texto é repetitivo ou extenso demais: o trecho diferente aparece inteiro, sem detalhar as palavras.")
    if avisos:
        resumo["aviso"] = " ".join(avisos)
    return {"resumo": resumo, "paginas": paginas}
