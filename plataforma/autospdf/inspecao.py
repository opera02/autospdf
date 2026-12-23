"""Inspeção (PDF-31): relatórios de propriedades, PDF/A e JavaScript, e as conferências de fontes, remoção de
assinatura digital, renomear pelo título e notas gravadas a partir dos comentários.

Formato comum dos relatórios de inspeção (lido pela tela com uma só função):
- `resultado["inspecao"]`: só contagens e sim/não (aparece nas listas de trabalhos): {"resumo": [[rótulo, valor]], "alertas": [...]}
- relatório cifrado: {"tipo": "inspecao", "titulo", "aviso"?, "secoes": [{"titulo", "itens"?: [[rótulo, valor]],
  "tabela"?: {"colunas", "linhas"}, "codigo"?: texto}]}. Tudo o que vem do documento (título, valores de campos,
  código) fica só aqui.
"""

from __future__ import annotations

import io
import json
import re
from collections import deque
from typing import Any
from urllib.parse import unquote

from pypdf import PdfReader
from pypdf.errors import LimitReachedError
from pypdf.generic import IndirectObject

from . import pdf_util, servicos
from .adaptadores.stirling import ErroNucleo
from .ferramentas_pdf import ErroPdf, paginas_so_texto

MAX_SCRIPTS = 200
MAX_CODIGO = 20_000  # caracteres de cada script mostrados no relatório
MAX_LINHAS = 2000
MAX_PASSOS = 2_000_000  # objetos percorridos numa varredura, contadas as repetições (autos de milhares de páginas usam centenas de milhares)
MAX_NIVEIS = 100  # galhos aninhados na árvore de nomes
MAX_BYTES_SCRIPTS = 100_000_000  # soma dos scripts depois de descomprimidos

SIM_NAO = {True: "Sim", False: "Não", None: "—"}


def _ler(dados: bytes) -> PdfReader:
    try:
        return PdfReader(pdf_util.como_arquivo(dados))
    except Exception as e:  # noqa: BLE001
        raise ErroPdf("pdf_ilegivel", "Não foi possível ler o PDF.") from e


def _complexo() -> ErroPdf:
    return ErroPdf("pdf_complexo", "Este PDF tem objetos demais, ou aninhados demais, para ser conferido por inteiro com segurança.")


class _Percurso:
    """Objetos já visitados e o total de passos de uma varredura. Acima do teto há erro, nunca um resultado parcial."""

    def __init__(self) -> None:
        self.passos = 0
        self._vistos: dict[int, Any] = {}  # guarda o objeto para que o id não seja reaproveitado

    def gastar(self, n: int = 1) -> None:
        self.passos += n
        if self.passos > MAX_PASSOS:
            raise _complexo()

    def novo(self, objeto: Any) -> bool:
        if id(objeto) in self._vistos:
            return False
        self._vistos[id(objeto)] = objeto
        return True

    def filhos(self, no: Any, chave: str = "/Kids") -> list:
        """Itens do vetor, já contados: vários nós podem apontar para o mesmo vetor."""
        v = no.get(chave)
        itens = list(v.get_object() or []) if v is not None else []
        self.gastar(len(itens))
        return itens


# Modo de exibição inicial (PageMode do PDFBox): o núcleo devolve o nome da constante.
_MODOS = {"USE_NONE": "Normal", "USE_OUTLINES": "Com o painel de marcadores aberto", "USE_THUMBS": "Com as miniaturas abertas",
          "FULL_SCREEN": "Tela cheia", "USE_OPTIONAL_CONTENT": "Com o painel de camadas aberto",
          "USE_ATTACHMENTS": "Com o painel de anexos aberto"}


def _valor(v: Any) -> Any:
    if isinstance(v, str) and v in _MODOS:
        return _MODOS[v]
    if isinstance(v, bool) or v is None:
        return SIM_NAO[v]
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)[:2000]
    return str(v)[:2000]


def _itens(fonte: dict, rotulos: dict[str, str]) -> list[list]:
    """Campos conhecidos com rótulo em português, na ordem do mapa; os demais seguem com o nome original."""
    fonte = fonte if isinstance(fonte, dict) else {}
    itens = [[r, _valor(fonte[k])] for k, r in rotulos.items() if k in fonte and fonte[k] not in (None, "")]
    itens += [[k, _valor(v)] for k, v in fonte.items() if k not in rotulos and v not in (None, "", [], {})]
    return itens


# ---------------------------------------------------------------------------------------------- propriedades
_METADADOS = {"Title": "Título", "Author": "Autor", "Subject": "Assunto", "Keywords": "Palavras-chave",
              "Creator": "Aplicativo de origem", "Producer": "Gerador do PDF", "CreationDate": "Criado em",
              "ModificationDate": "Modificado em"}
_BASICO = {"Number of pages": "Páginas", "FileSizeInBytes": "Tamanho (bytes)", "WordCount": "Palavras",
           "ParagraphCount": "Parágrafos", "CharacterCount": "Caracteres", "TotalImages": "Imagens", "UniqueImages": "Imagens distintas"}
_DOCUMENTO = {"PDF version": "Versão do PDF", "Page Mode": "Modo de exibição inicial", "Trapped": "Trapping",
              "Language": "Idioma"}
_PADROES = {"IsPDF/ACompliant": "PDF/A (arquivamento)", "IsPDF/UACompliant": "PDF/UA (acessibilidade)",
            "IsPDF/ECompliant": "PDF/E (engenharia)", "IsPDF/VTCompliant": "PDF/VT (impressão variável)",
            "IsPDF/XCompliant": "PDF/X (gráfica)", "IsPDF/BCompliant": "PDF/B", "IsPDF/SECCompliant": "PDF/SEC"}
_PERMISSOES = {"Printing": "Imprimir", "Extracting Content": "Copiar o conteúdo", "Modifying": "Modificar",
               "Modifying annotations": "Modificar anotações e comentários", "Form Filling": "Preencher formulários",
               "Document Assembly": "Montar o documento (inserir, girar ou excluir páginas)",
               "Extracting for accessibility": "Extrair para leitores de tela", "Faithful Print": "Imprimir em alta qualidade"}
_ORIENTACAO = {"Portrait": "Retrato", "Landscape": "Paisagem"}


def _permissao(v: Any) -> str:
    s = str(v)
    return "Não permitido" if "not" in s.lower() or s.lower() in ("false", "no") else "Permitido" if s.lower() in ("allowed", "true", "yes") else s


def _tamanho(pg: dict) -> str:
    t = pg.get("Size") or {}
    padrao = t.get("Standard Page")
    if padrao and padrao.lower() not in ("custom", "unknown", "none"):
        return str(padrao)
    if t.get("Width (cm)") and t.get("Height (cm)"):
        return f"{t['Width (cm)']} × {t['Height (cm)']} cm".replace(".", ",")
    return "—"


def informacoes(stirling, op, dados: bytes) -> tuple[dict, dict]:
    r = stirling.chamar(op.endpoint, [("entrada.pdf", dados)], [], timeout_s=op.timeout_s)
    try:
        j = json.loads(r.conteudo)
    except ValueError as e:
        raise ErroPdf("resposta_invalida", "O núcleo devolveu um relatório ilegível.") from e
    if not isinstance(j, dict) or "error" in j:  # o núcleo devolve erro com HTTP 200
        raise ErroPdf("pdf_ilegivel", "Não foi possível ler as propriedades deste PDF (arquivo corrompido ou protegido). "
                                      "Tente “Reparar PDF” antes.")
    basico, outros, cripto = j.get("BasicInfo") or {}, j.get("Other") or {}, j.get("Encryption") or {}
    paginas = j.get("PerPageInfo") or {}
    tamanhos = sorted({_tamanho(p) for p in paginas.values() if isinstance(p, dict)})
    fontes = {f.get("Name") for p in paginas.values() if isinstance(p, dict) for f in p.get("Fonts") or []
              if isinstance(f, dict) and not f.get("IsEmbedded")}
    js_conferido = True
    try:  # a varredura própria vê também OpenAction, links e campos; o núcleo só lista a árvore de nomes
        js = varrer_javascript(dados)[0]
    except Exception:  # noqa: BLE001 - PDF que o pypdf não lê ou acima dos limites: fica a contagem do núcleo, com aviso
        js, js_conferido = outros.get("JavaScript") or [], False
    campos = j.get("FormFields") or {}
    anexos = (outros.get("EmbeddedFiles") or []) + (outros.get("Attachments") or [])
    resumo = [
        ["Páginas", basico.get("Number of pages")],
        ["Versão do PDF", str((j.get("DocumentInfo") or {}).get("PDF version", "—"))],
        ["Tamanho das páginas", ", ".join(tamanhos) or "—"],
        ["Protegido por senha", SIM_NAO[bool(cripto.get("IsEncrypted"))]],
        ["Campos de formulário", len(campos)],
        ["Arquivos anexados", len(anexos)],
        ["Scripts (JavaScript)", len(js) if js_conferido else f"{len(js)} ou mais" if js else "Não conferido"],
        ["Camadas", len(outros.get("Layers") or [])],
        ["Marcadores", len(outros.get("Bookmarks/Outline/TOC") or [])],
        ["Imagens", basico.get("TotalImages", 0)],
        ["Fontes não incorporadas", len(fontes)],
    ]
    alertas = []
    if js:
        alertas.append("O PDF contém JavaScript. Use “Mostrar JavaScript” para ver o código antes de abrir o arquivo num leitor.")
    if not js_conferido:
        alertas.append("Não foi possível conferir todo o JavaScript deste PDF: pode haver scripts que não aparecem aqui.")
    if anexos:
        alertas.append("O PDF tem arquivos anexados, que podem ser abertos por quem o receber.")
    if cripto.get("IsEncrypted"):
        alertas.append("O PDF é protegido por senha ou tem restrições de uso.")
    if fontes:
        alertas.append("Há fontes não incorporadas: o texto pode aparecer diferente em outro computador. Use “Incorporar fontes”.")

    secoes = [
        {"titulo": "Documento", "itens": _itens(j.get("Metadata") or {}, _METADADOS) + _itens(j.get("DocumentInfo") or {}, _DOCUMENTO)},
        {"titulo": "Conteúdo", "itens": _itens(basico, _BASICO)},
        {"titulo": "Padrões declarados", "itens": [[_PADROES.get(k, k), _valor(v)] for k, v in (j.get("Compliancy") or {}).items()
                                                   if k in _PADROES],
         "nota": "É o que o arquivo declara, não uma validação. Para conferir PDF/A, use “Verificar PDF/A”."},
        {"titulo": "Proteção", "itens": [["Protegido por senha", SIM_NAO[bool(cripto.get("IsEncrypted"))]]]
         + [[k, _valor(v)] for k, v in cripto.items() if k != "IsEncrypted"]},
        {"titulo": "Permissões", "itens": [[_PERMISSOES.get(k, k), _permissao(v)] for k, v in (j.get("Permissions") or {}).items()]},
    ]
    if campos:
        secoes.append({"titulo": "Campos de formulário", "tabela": {"colunas": ["Campo", "Valor"],
                                                                     "linhas": [[str(k), _valor(v)] for k, v in list(campos.items())[:MAX_LINHAS]]}})
    if anexos:
        secoes.append({"titulo": "Arquivos anexados", "tabela": _tabela_de(anexos)})
    if js:
        secoes.append({"titulo": "JavaScript (árvore de nomes)", "tabela": {"colunas": ["Nome", "Tamanho (caracteres)"],
                       "linhas": [[str(s.get("JS Name", "")), s.get("JS Script Length", "")] for s in js if isinstance(s, dict)]}})
    for chave, titulo in (("Layers", "Camadas"), ("Bookmarks/Outline/TOC", "Marcadores")):
        if outros.get(chave):
            secoes.append({"titulo": titulo, "tabela": _tabela_de(outros[chave])})
    linhas = []
    for nome, pg in list(paginas.items())[:MAX_LINHAS]:
        if not isinstance(pg, dict):
            continue
        num = re.sub(r"\D", "", nome) or nome
        anot = pg.get("Annotations") or {}
        linhas.append([int(num) if str(num).isdigit() else num, _tamanho(pg), _ORIENTACAO.get(pg.get("Page Orientation"), pg.get("Page Orientation", "—")),
                       pg.get("Rotation", 0), pg.get("Text Characters Count", "—"), len(pg.get("Images") or []),
                       anot.get("AnnotationsCount", 0) if isinstance(anot, dict) else 0, len(pg.get("Links") or []),
                       ", ".join(sorted({str(f.get("Name")) + ("" if f.get("IsEmbedded") else " (não incorporada)")
                                         for f in pg.get("Fonts") or [] if isinstance(f, dict)})) or "—"])
    secoes.append({"titulo": "Páginas", "tabela": {"colunas": ["Página", "Tamanho", "Orientação", "Rotação", "Caracteres", "Imagens",
                                                               "Anotações", "Links", "Fontes"], "linhas": linhas}})
    if outros.get("XMPMetadata"):
        secoes.append({"titulo": "Metadados XMP", "codigo": str(outros["XMPMetadata"])[:MAX_CODIGO]})
    relatorio = {"tipo": "inspecao", "titulo": "Propriedades do PDF", "secoes": [s for s in secoes if s.get("itens") or s.get("tabela") or s.get("codigo")]}
    return {"resumo": resumo, "alertas": alertas}, relatorio


def _tabela_de(lista: list) -> dict:
    lista = [x for x in lista if x is not None][:MAX_LINHAS]
    if lista and all(isinstance(x, dict) for x in lista):
        colunas = list(dict.fromkeys(k for x in lista for k in x))[:8]
        return {"colunas": colunas, "linhas": [[_valor(x.get(k)) for k in colunas] for x in lista]}
    return {"colunas": ["Item"], "linhas": [[_valor(x)] for x in lista]}


# ---------------------------------------------------------------------------------------------- PDF/A
def pdfa(stirling, op, dados: bytes) -> tuple[dict, dict]:
    try:
        r = stirling.chamar(op.endpoint, [("entrada.pdf", dados)], [], timeout_s=op.timeout_s)
    except ErroNucleo as e:
        if e.status == 500:
            raise ErroPdf("pdfa_indisponivel", "Não foi possível verificar este PDF (protegido por senha ou ilegível para o "
                                              "validador). Remova a senha e tente de novo.") from e
        raise
    try:
        lista = json.loads(r.conteudo)
    except ValueError as e:
        raise ErroPdf("resposta_invalida", "O validador devolveu um relatório ilegível.") from e
    if isinstance(lista, dict):
        lista = [lista]
    declarado = any(x.get("declaredPdfa") for x in lista)
    conforme = bool(lista) and declarado and all(x.get("compliant") for x in lista)
    falhas = sum(int(x.get("totalFailures") or 0) for x in lista)
    avisos = sum(int(x.get("totalWarnings") or 0) for x in lista)
    padroes = [x.get("standardName") or x.get("standard") for x in lista if x.get("standard") != "not-pdfa"]
    resumo = [["Declara PDF/A", SIM_NAO[declarado]], ["Padrão", ", ".join(map(str, padroes)) or "—"],
              ["Conforme", SIM_NAO[conforme]], ["Falhas", falhas], ["Avisos", avisos]]
    alertas = [] if conforme else ["O arquivo não passou na verificação de PDF/A. Para protocolo que exija PDF/A, use “Converter para PDF/A”."]
    secoes = []
    for x in lista:
        nome = x.get("standardName") or x.get("standard") or "PDF/A"
        linhas = [[f.get("ruleId") or "—", f.get("clause") or f.get("specification") or "—", f.get("message") or "—", f.get("location") or "—"]
                  for f in (x.get("failures") or [])[:MAX_LINHAS]]
        secoes.append({"titulo": f"{nome}: {'conforme' if x.get('compliant') else 'não conforme'}",
                       "itens": [["Perfil de validação", x.get("validationProfileName") or x.get("validationProfile") or "—"],
                                 ["Resumo do validador", x.get("complianceSummary") or "—"], ["Falhas", x.get("totalFailures", 0)],
                                 ["Avisos", x.get("totalWarnings", 0)]],
                       "tabela": {"colunas": ["Regra", "Cláusula", "Mensagem do validador", "Onde"], "linhas": linhas}})
        if x.get("warnings"):
            secoes.append({"titulo": f"{nome}: avisos", "tabela": {"colunas": ["Regra", "Cláusula", "Mensagem do validador", "Onde"],
                           "linhas": [[w.get("ruleId") or "—", w.get("clause") or "—", w.get("message") or "—", w.get("location") or "—"]
                                      for w in x["warnings"][:MAX_LINHAS]]}})
    # a primeira seção é sempre a de falhas (a tela e os testes contam com isso)
    secoes.sort(key=lambda s: s["titulo"].endswith("avisos"))
    return ({"resumo": resumo, "alertas": alertas},
            {"tipo": "inspecao", "titulo": "Verificação de PDF/A", "secoes": secoes,
             "aviso": "As mensagens são do validador, em inglês técnico. Conformidade técnica de formato não equivale a aceitação "
                      "por um tribunal específico."})


# ---------------------------------------------------------------------------------------------- JavaScript
class _Coletor:
    def __init__(self) -> None:
        self.scripts: list[dict] = []
        self.vistos: set = set()
        self.percurso = _Percurso()
        self.bytes_scripts = 0

    def acao(self, a, local: str, gatilho: str = "") -> None:
        """Uma ação e as seguintes (/Next), sem repetir objetos e sem seguir ciclos."""
        fila = deque([(a, 0)])
        diretas = _Percurso()  # ações sem número de objeto: só não se repetem dentro da mesma sequência
        while fila and len(self.scripts) < MAX_SCRIPTS:
            self.percurso.gastar()
            a, n = fila.popleft()
            chave = (a.idnum, a.generation) if isinstance(a, IndirectObject) else None
            if chave is not None:
                if chave in self.vistos:
                    continue
                self.vistos.add(chave)
            try:
                a = a.get_object()
            except LimitReachedError:
                raise _complexo() from None
            except Exception:  # noqa: BLE001
                continue
            if not hasattr(a, "get") or not diretas.novo(a):
                continue
            if a.get("/S") == "/JavaScript" and a.get("/JS") is not None:
                self.scripts.append({"local": local + (f" ({n + 1}ª ação seguinte)" if n else ""), "gatilho": gatilho,
                                     "codigo": self._codigo(a["/JS"])})
            prox = a.get("/Next")
            if prox is not None:
                po = prox.get_object()
                seguintes = po if isinstance(po, list) else [prox]
                self.percurso.gastar(len(seguintes))
                fila.extend((p, n + 1) for p in seguintes)

    def _codigo(self, js) -> str:
        if self.bytes_scripts > MAX_BYTES_SCRIPTS:
            return _ILEGIVEL
        texto, tamanho = _texto_js(js)
        self.bytes_scripts += tamanho
        return texto

    def aa(self, aa, local: str, nomes: dict[str, str]) -> None:
        try:
            aa = aa.get_object()
        except LimitReachedError:
            raise _complexo() from None
        except Exception:  # noqa: BLE001
            return
        for chave, acao in aa.items():
            self.acao(acao, f"{local}, {nomes.get(chave, chave)}", nomes.get(chave, chave))


_AA_DOC = {"/WC": "ao fechar", "/WS": "antes de salvar", "/DS": "depois de salvar", "/WP": "antes de imprimir", "/DP": "depois de imprimir"}
_AA_PAG = {"/O": "ao abrir a página", "/C": "ao fechar a página"}
_AA_CAMPO = {"/K": "ao digitar", "/F": "ao formatar", "/V": "ao validar", "/C": "ao calcular", "/E": "ao entrar", "/X": "ao sair",
             "/D": "ao pressionar", "/U": "ao soltar", "/Fo": "ao receber o foco", "/Bl": "ao perder o foco", "/PO": "ao abrir a página",
             "/PC": "ao fechar a página", "/PV": "quando a página aparece", "/PI": "quando a página some"}


_ILEGIVEL = "(não foi possível ler este script)"


def _texto_js(js) -> tuple[str, int]:
    """Começo do código e o tamanho descomprimido. O leitor não fica com a cópia descomprimida."""
    try:
        obj = js.get_object()
        if hasattr(obj, "get_data"):
            bruto = obj.get_data()
            obj.decoded_self = None
            for cod in ("utf-8", "utf-16", "latin-1"):
                try:
                    return bruto.decode(cod)[:MAX_CODIGO], len(bruto)
                except UnicodeDecodeError:
                    continue
        return str(obj)[:MAX_CODIGO], 0
    except Exception:  # noqa: BLE001
        return _ILEGIVEL, 0


def _arvore_de_nomes(no, saida: list, percurso: _Percurso, nivel: int = 0) -> None:
    if no is None:
        return
    if nivel > MAX_NIVEIS:
        raise _complexo()
    no = no.get_object()
    if not percurso.novo(no):
        return
    nomes = percurso.filhos(no, "/Names")
    saida.extend((str(nomes[i]), nomes[i + 1]) for i in range(0, len(nomes) - 1, 2))
    for filho in percurso.filhos(no):
        _arvore_de_nomes(filho, saida, percurso, nivel + 1)


def varrer_javascript(dados: bytes) -> tuple[list[dict], list[str]]:
    """Todos os lugares em que um PDF pode guardar JavaScript; o código é lido como texto e nunca executado. Acima dos
    limites há erro: uma lista vazia sempre quer dizer que o PDF foi visto por inteiro."""
    r = _ler(dados)
    raiz = r.trailer["/Root"].get_object()
    col = _Coletor()
    percurso = col.percurso
    do_nome: list[str] = []
    nomes = raiz.get("/Names")
    if nomes is not None and nomes.get_object().get("/JavaScript") is not None:
        pares: list = []
        _arvore_de_nomes(nomes.get_object()["/JavaScript"], pares, percurso)
        for nome, acao in pares:
            do_nome.append(nome)
            col.acao(acao, f"Script do documento “{nome}”", "ao abrir o documento")
    if raiz.get("/OpenAction") is not None:
        oa = raiz["/OpenAction"]
        if hasattr(oa.get_object(), "get"):
            col.acao(oa, "Ao abrir o documento", "ao abrir o documento")
    if raiz.get("/AA") is not None:
        col.aa(raiz["/AA"], "Documento", _AA_DOC)
    for i, pg in enumerate(r.pages, 1):
        percurso.gastar()
        if pg.get("/AA") is not None:
            col.aa(pg["/AA"], f"Página {i}", _AA_PAG)
        links = 0
        for anot in percurso.filhos(pg, "/Annots"):
            try:
                a = anot.get_object()
            except LimitReachedError:
                raise _complexo() from None
            except Exception:  # noqa: BLE001
                continue
            tipo = a.get("/Subtype")
            if tipo == "/Link":
                links += 1
                local = f"Página {i}, link {links}"
            elif tipo == "/Widget":
                pai = a.get("/Parent")
                local = f"Página {i}, campo “{a.get('/T') or (pai.get_object().get('/T', '?') if pai is not None else '?')}”"
            else:
                local = f"Página {i}, anotação {str(tipo).lstrip('/')}"
            if a.get("/A") is not None:
                col.acao(a["/A"], local, "ao clicar")
            if a.get("/AA") is not None:
                col.aa(a["/AA"], local, _AA_CAMPO)
    form = raiz.get("/AcroForm")
    if form is not None:
        pilha = percurso.filhos(form.get_object(), "/Fields")
        while pilha:
            campo = pilha.pop()
            try:
                f = campo.get_object()
            except LimitReachedError:
                raise _complexo() from None
            except Exception:  # noqa: BLE001
                continue
            if not percurso.novo(f):
                continue
            if f.get("/AA") is not None and "/Subtype" not in f:  # campo puro (o widget já foi visto na página)
                col.aa(f["/AA"], f"Campo “{f.get('/T', '?')}”", _AA_CAMPO)
            pilha.extend(percurso.filhos(f))
    return col.scripts, do_nome


def _scripts_do_nucleo(texto: str) -> list[str]:
    return re.findall(r"^// File: .*?, Script: (.*)$", texto, flags=re.M)


def javascript(stirling, op, dados: bytes) -> tuple[dict, dict, dict]:
    scripts, do_nome = varrer_javascript(dados)
    r = stirling.chamar(op.endpoint, [("entrada.pdf", dados)], [], timeout_s=op.timeout_s)
    texto = r.conteudo.decode("utf-8", "replace")
    nucleo = [] if "does not contain Javascript" in texto else _scripts_do_nucleo(texto)
    conferencia = {"estado": "conferida" if sorted(nucleo) == sorted(do_nome) else "divergente", "leitor": "pypdf",
                   "nucleo": len(nucleo), "arvore_de_nomes": len(do_nome)}
    ao_abrir = sum(1 for s in scripts if s["gatilho"] == "ao abrir o documento")  # inclui os scripts do documento
    resumo = [["Scripts encontrados", len(scripts)], ["Executam ao abrir o documento", ao_abrir],
              ["Em links, campos ou páginas", sum(1 for s in scripts if s["local"].startswith("Página") or s["local"].startswith("Campo"))]]
    alertas = []
    if scripts:
        alertas.append("Este PDF contém JavaScript. Leitores de PDF podem executá-lo ao abrir, imprimir ou clicar. Se não espera "
                       "scripts neste documento, não o abra num leitor comum antes de entender o que fazem.")
    if ao_abrir:
        alertas.append("Há script que roda assim que o documento é aberto.")
    if conferencia["estado"] == "divergente":
        alertas.append("O núcleo e a varredura da plataforma encontraram scripts diferentes na árvore de nomes; o relatório mostra "
                       "a soma dos dois.")
    secoes = [{"titulo": s["local"], "itens": [["Quando roda", s["gatilho"] or "—"], ["Tamanho (caracteres)", len(s["codigo"])]],
               "codigo": s["codigo"]} for s in scripts]
    return ({"resumo": resumo, "alertas": alertas},
            {"tipo": "inspecao", "titulo": "JavaScript do PDF", "secoes": secoes,
             "aviso": "O código é mostrado como texto e nunca é executado pela plataforma." + ("" if scripts else " Nenhum script encontrado.")},
            conferencia)


# ---------------------------------------------------------------------------------------------- fontes
def fontes_sem_incorporar(dados: bytes) -> list[str]:
    r = _ler(dados)
    faltam: set[str] = set()
    vistos: set = set()
    percurso = _Percurso()
    for pg in r.pages:
        percurso.gastar()
        pilha = [pg.get("/Resources")]
        while pilha:
            rec = pilha.pop()
            if rec is None:
                continue
            rec = rec.get_object()
            if not percurso.novo(rec):  # compartilhado entre páginas, ou um formulário que contém a si mesmo
                continue
            fontes = rec.get("/Font")
            fontes = fontes.get_object() if fontes is not None else None
            for ref in (fontes or {}).values():
                percurso.gastar()
                chave = (ref.idnum, ref.generation) if hasattr(ref, "idnum") else id(ref)
                if chave in vistos:
                    continue
                vistos.add(chave)
                f = ref.get_object()
                if f.get("/Subtype") == "/Type3":
                    continue  # desenhada no próprio PDF
                fd = f.get("/FontDescriptor")
                if fd is None and f.get("/DescendantFonts"):
                    fd = f["/DescendantFonts"][0].get_object().get("/FontDescriptor")
                fd = fd.get_object() if fd is not None else {}
                if not any(k in fd for k in ("/FontFile", "/FontFile2", "/FontFile3")):
                    faltam.add(re.sub(r"^[A-Z]{6}\+", "", str(f.get("/BaseFont", "?")).lstrip("/")))
            xo = rec.get("/XObject")
            for x in (xo.get_object().values() if xo is not None else ()):
                percurso.gastar()
                x = x.get_object()
                if x.get("/Subtype") == "/Form":
                    pilha.append(x.get("/Resources"))
    return sorted(faltam)


def palavras_por_pagina(dados: bytes) -> list[list[str]]:
    saida = []
    for p in paginas_so_texto(_ler(dados)):
        try:
            saida.append(re.findall(r"\w+", (p.extract_text() or "").lower()))
        except Exception:  # noqa: BLE001
            saida.append([])
    return saida


def texto_preservado(antes: bytes, depois: bytes) -> bool:
    """Cada página mantém todas as palavras que tinha (pode ganhar outras, como o texto de um carimbo achatado)."""
    from collections import Counter

    a, d = palavras_por_pagina(antes), palavras_por_pagina(depois)
    return len(a) == len(d) and all(not (Counter(x) - Counter(y)) for x, y in zip(a, d))


def traduzir_erro_fontes(e: ErroNucleo) -> Exception:
    tec = e.tecnico or ""
    if e.status == 400 and "No installed font" in tec:
        return ErroPdf("fonte_indisponivel", "Nenhuma fonte instalada no servidor tem todos os caracteres usados no PDF. "
                                             "A administração pode instalar fontes adicionais no núcleo.")
    if e.status == 400 and "could not be embedded" in tec:
        return ErroPdf("fontes_nao_incorporadas", "As fontes deste PDF não puderam ser incorporadas.")
    return e


# ---------------------------------------------------------------------------------------------- assinaturas
def assinaturas(dados: bytes) -> int:
    """Campos de assinatura preenchidos (com valor), em qualquer nível da árvore de campos."""
    r = _ler(dados)
    form = r.trailer["/Root"].get_object().get("/AcroForm")
    if form is None:
        return 0
    percurso = _Percurso()
    n, pilha = 0, percurso.filhos(form.get_object(), "/Fields")
    while pilha:
        f = pilha.pop().get_object()
        if not percurso.novo(f):
            continue
        if f.get("/FT") == "/Sig" and f.get("/V") is not None:
            n += 1
        pilha.extend(percurso.filhos(f))
    return n


# ---------------------------------------------------------------------------------------------- renomear
def nome_do_cabecalho(cabecalho: str | None) -> str | None:
    if not cabecalho:
        return None
    m = re.search(r"filename\*=UTF-8''([^;]+)", cabecalho, re.I) or re.search(r'filename="?([^";]+)"?', cabecalho, re.I)
    return unquote(m[1]).strip() if m else None


def novo_nome(cabecalho: str | None, atual: str) -> str:
    nome = nome_do_cabecalho(cabecalho)
    if not nome:
        raise ErroPdf("sem_titulo", "Não foi possível encontrar um título no texto da primeira página.")
    base = re.sub(r"\.pdf$", "", nome, flags=re.I)
    base = re.sub(r"\s+", " ", base).strip(" .-_")[:120].rstrip()
    if not base or base.lower() in ("entrada", "document", "untitled"):
        raise ErroPdf("sem_titulo", "Não foi possível encontrar um título no texto da primeira página.")
    novo = servicos.nome_seguro(base + ".pdf")
    if novo == atual:
        raise ErroPdf("nome_igual", "O documento já tem o nome sugerido pelo título.")
    return novo


# ---------------------------------------------------------------------------------------------- comentários → notas
def notas_dos_comentarios(chaveiro, lista: list[dict], dados: bytes, *, incluir_resolvidos: bool) -> tuple[list[dict], dict]:
    """Uma nota por comentário principal (as respostas vão no mesmo texto), na página do comentário ou na primeira,
    empilhadas na margem direita para não cobrir o texto."""
    from . import comentarios as mod

    r = _ler(dados)
    total = len(r.pages)
    principais = [k for k in lista if k["resposta_a"] is None]
    respostas: dict = {}
    for k in lista:
        if k["resposta_a"] is not None:
            respostas.setdefault(k["resposta_a"], []).append(k)
    gravar = [k for k in principais if incluir_resolvidos or k["resolvido_em"] is None]
    if not gravar:
        raise ErroPdf("sem_comentarios", "Não há comentários abertos neste documento para gravar no PDF."
                      if principais else "Este documento não tem comentários.")
    notas, por_pagina = [], {}
    for k in gravar:
        pagina = min(k["pagina"] or 1, total)
        pos = por_pagina.get(pagina, 0)
        por_pagina[pagina] = pos + 1
        mb = r.pages[pagina - 1].mediabox
        texto = chaveiro.abrir(k["texto_selado"], mod._ctx(k["id"]))
        for resp in respostas.get(k["id"], []):
            texto += f"\n— {resp.get('autor_nome') or 'Resposta'}: {chaveiro.abrir(resp['texto_selado'], mod._ctx(resp['id']))}"
        if k["resolvido_em"] is not None:
            texto += "\n(resolvido)"
        notas.append({"pageIndex": pagina - 1, "x": float(mb.right) - 36, "y": max(float(mb.bottom) + 10, float(mb.top) - 48 - 28 * pos),
                      "width": 20, "height": 20, "text": texto[:5000], "author": (k.get("autor_nome") or "AutosPDF")[:120],
                      "subject": "Comentário"})
    return notas, {"resolvidos_fora": 0 if incluir_resolvidos else sum(1 for k in principais if k["resolvido_em"] is not None)}


def conferir_notas(antes: bytes, depois: bytes, notas: list[dict]) -> dict:
    a, d = _ler(antes), _ler(depois)
    if len(a.pages) != len(d.pages):
        return {"estado": "divergente", "motivo": "o número de páginas mudou."}

    def textos(r):
        return sorted(str(x.get_object().get("/Contents", "")) for p in r.pages for x in p.get("/Annots") or []
                      if x.get_object().get("/Subtype") == "/Text")

    novas = list(textos(d))
    for t in textos(a):
        if t in novas:
            novas.remove(t)
    esperadas = sorted(n["text"] for n in notas)
    if novas != esperadas:
        return {"estado": "divergente", "motivo": "as notas gravadas não correspondem aos comentários."}
    if palavras_por_pagina(antes) != palavras_por_pagina(depois):
        return {"estado": "divergente", "motivo": "o texto das páginas mudou."}
    return {"estado": "conferida", "leitor": "pypdf", "notas": len(notas)}
