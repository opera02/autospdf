"""Execução do JavaScript de dentro do PDF, com o risco aceito por quem pediu (PDF-37, ADR 71).

O código é de quem fez o arquivo, portanto hostil até prova em contrário. Ele nunca roda aqui nem no navegador: quem roda é o
PdfCraft, num processo isolado, sem rede e com limite de tempo e de memória. Este módulo prepara o pedido, confere o resultado
com outro leitor (só os campos do formulário podem ter mudado) e monta o relatório do que o código fez e tentou fazer.
"""
from __future__ import annotations

import hashlib
import io

from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, StreamObject

from . import inspecao, pdf_util

MAX_SCRIPTS = 100
MAX_SCRIPT = 256 * 1024
MAX_SCRIPTS_TOTAL = 1024 * 1024
AO_ABRIR = "ao abrir o documento"
_BOTAO_DE_ACAO = 1 << 16
_PEDIDOS = {"submit": "Enviar os dados do formulário", "url": "Abrir um endereço", "print": "Imprimir", "page": "Ir para uma página", "attachment": "Abrir um anexo"}


class ExecucaoInvalida(ValueError):
    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem = codigo, mensagem


# ------------------------------------------------------------------ pedido
def preparar(dados: bytes, botao: str) -> tuple[dict, bytes | None]:
    """(pedido ao componente, cópia sem os scripts de abertura). A cópia serve para rodar esses scripts à parte e mostrar os
    avisos deles, que o componente não informa quando os roda sozinho; None se não foi possível montá-la."""
    scripts = inspecao.varrer_javascript(dados)[0]
    if not scripts:
        raise ExecucaoInvalida("sem_javascript", "Este PDF não tem JavaScript para executar.")
    if botao and botao not in botoes(dados):
        raise ExecucaoInvalida("botao_inexistente", "O PDF não tem um botão com esse nome. Veja os nomes em “Mostrar JavaScript”.")
    abertura = [s["codigo"] for s in scripts if s["gatilho"] == AO_ABRIR]
    if len(abertura) > MAX_SCRIPTS or any(len(s) > MAX_SCRIPT for s in abertura) or sum(map(len, abertura)) > MAX_SCRIPTS_TOTAL:
        raise ExecucaoInvalida("javascript_grande", "O código deste PDF é grande demais para ser executado aqui.")
    return {"abertura": abertura, "botao": botao}, _sem_abertura(dados) if abertura else None


def botoes(dados: bytes) -> set[str]:
    campos = PdfReader(pdf_util.como_arquivo(dados)).get_fields() or {}
    return {nome for nome, c in campos.items() if c.get("/FT") == "/Btn" and int(c.get("/Ff") or 0) & _BOTAO_DE_ACAO}


def _sem_abertura(dados: bytes) -> bytes | None:
    try:
        w = PdfWriter(clone_from=io.BytesIO(dados))
        raiz = w._root_object
        raiz.pop(NameObject("/OpenAction"), None)
        if (nomes := raiz.get("/Names")) is not None:
            nomes.get_object().pop(NameObject("/JavaScript"), None)
        b = io.BytesIO()
        w.write(b)
        return b.getvalue()
    except Exception:  # noqa: BLE001 — sem a cópia, só faltam os avisos da abertura
        return None


# ------------------------------------------------------------------ conferência
def _valor(v) -> str:
    v = v.get_object() if hasattr(v, "get_object") else v
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return ", ".join(_valor(x) for x in v)
    return str(v).lstrip("/") if isinstance(v, NameObject) else str(v)


def _campos(r: PdfReader) -> dict[str, tuple[str, str]]:
    """Valor e configuração (somente leitura, obrigatório…) de cada campo."""
    return {nome: (_valor(c.get("/V")), str(c.get("/Ff", 0))) for nome, c in (r.get_fields() or {}).items()}


def _forma(v, saldo: list[int]):
    """O conteúdo de um objeto, sem os números de referência, que mudam quando o arquivo é regravado."""
    saldo[0] -= 1
    if saldo[0] < 0:
        raise ValueError("ações demais")
    v = v.get_object() if hasattr(v, "get_object") else v
    if isinstance(v, dict):
        if v.get("/Type") == "/Page":
            return "página"
        itens = [(str(k), _forma(x, saldo)) for k, x in sorted(v.items()) if k not in ("/Parent", "/P", "/Length", "/Filter", "/DecodeParms")]
        return (*itens, hashlib.sha256(v.get_data()).hexdigest()) if isinstance(v, StreamObject) else tuple(itens)
    if isinstance(v, (list, tuple)):
        return tuple(_forma(x, saldo) for x in v)
    return str(v)


def _acoes(anotacao, saldo: list[int]) -> tuple:
    """O que a anotação faz quando alguém clica ou digita, inclusive o que ela herda do campo."""
    partes, nivel = [], 0
    while anotacao is not None and nivel < 20:
        a = anotacao.get_object()
        partes.append((_forma(a.get("/A"), saldo), _forma(a.get("/AA"), saldo)))
        anotacao, nivel = a.get("/Parent"), nivel + 1
    return tuple(partes)


def _lugar(a) -> tuple:
    """Posição e marcas de exibição (escondido, não imprime…)."""
    return tuple(round(float(v), 1) for v in a.get("/Rect") or ()), int(a.get("/F") or 0)


def _nome(a) -> str:
    partes, nivel = [], 0
    while a is not None and nivel < 20:
        a = a.get_object()
        partes, a, nivel = [str(a.get("/T") or ""), *partes], a.get("/Parent"), nivel + 1
    return ".".join(p for p in partes if p)


def _lugares(r: PdfReader) -> list[tuple]:
    return [(_nome(a), _lugar(a)) for pg in r.pages for a in (x.get_object() for x in pg.get("/Annots") or []) if a.get("/Subtype") == "/Widget"]


def _paginas(r: PdfReader) -> list[tuple]:
    saida, saldo = [], [100_000]
    for pg in r.pages:
        conteudo = pg.get_contents()
        anotacoes = [(str(a.get("/Subtype")), _acoes(a, saldo), () if a.get("/Subtype") == "/Widget" else (_lugar(a), str(a.get("/Contents") or "")))
                     for a in (x.get_object() for x in pg.get("/Annots") or [])]
        saida.append((hashlib.sha256(conteudo.get_data() if conteudo is not None else b"").hexdigest(), [round(float(v), 2) for v in pg.mediabox], pg.rotation, anotacoes))
    return saida


def conferir(antes: bytes, depois: bytes) -> dict:
    """Só os campos podem ter mudado, e nunca o que eles fazem. {"estado", "motivo"?, "mudancas": [(campo, antes, depois)],
    "propriedades"}: a última conta os campos que ficaram com outra configuração, posição ou visibilidade."""
    try:
        a, d = PdfReader(pdf_util.como_arquivo(antes)), PdfReader(pdf_util.como_arquivo(depois))
        if _paginas(a) != _paginas(d):
            return {"estado": "divergente", "motivo": "o código mudou as páginas ou as ações dos campos, e não só os valores.", "mudancas": [], "propriedades": 0}
        ca, cd = _campos(a), _campos(d)
        outros = {na for (na, la), (_, ld) in zip(_lugares(a), _lugares(d)) if la != ld}
    except Exception:  # noqa: BLE001
        return {"estado": "divergente", "motivo": "o resultado não pôde ser lido.", "mudancas": [], "propriedades": 0}
    if set(ca) != set(cd):
        return {"estado": "divergente", "motivo": "o código criou ou apagou campos.", "mudancas": [], "propriedades": 0}
    return {"estado": "conferida", "mudancas": [(n, ca[n][0], cd[n][0]) for n in ca if ca[n][0] != cd[n][0]],
            "propriedades": len(outros | {n for n in ca if ca[n][1] != cd[n][1]})}


# ------------------------------------------------------------------ relatório
def _corte(texto: str, maximo: int = 1000) -> str:
    return texto if len(texto) <= maximo else texto[:maximo] + "…"


def relatorio(feito: dict, conferencia: dict, botao: str) -> tuple[dict, dict]:
    """(resumo só com contagens, relatório completo, que vai cifrado)."""
    etapas = [("ao abrir", feito["abertura"]), (f"botão “{botao}”" if botao else "cálculo dos campos", feito["acao"])]
    juntar = lambda chave: [(onde, x) for onde, e in etapas for x in e[chave]]  # noqa: E731
    mudancas, avisos, console, pedidos, erros = conferencia["mudancas"], juntar("avisos"), juntar("console"), juntar("pedidos"), juntar("erros")
    resumo = [["Campos alterados", len(mudancas)], ["Mensagens do código", len(avisos)], ["Pedidos não atendidos", len(pedidos)], ["Erros no código", len(erros)]]
    if conferencia["propriedades"]:
        resumo.insert(1, ["Campos com outra configuração", conferencia["propriedades"]])
    alertas = []
    if pedidos:
        alertas.append("O código pediu ações fora do documento, como abrir endereços ou enviar dados. Nenhuma foi atendida; veja quais no relatório.")
    if not mudancas and not conferencia["propriedades"]:
        alertas.append("O código não mudou nenhum campo. Nenhuma versão nova foi criada.")
    secoes = []
    if mudancas:
        secoes.append({"titulo": "Campos alterados", "itens": [[n, f"{_corte(a, 300) or '(vazio)'} → {_corte(d, 300) or '(vazio)'}"] for n, a, d in mudancas]})
    if avisos:
        secoes.append({"titulo": "Mensagens que o código mostraria", "itens": [[onde, _corte(x)] for onde, x in avisos]})
    if pedidos:
        secoes.append({"titulo": "Pedidos não atendidos", "itens": [[f"{_PEDIDOS.get(x['tipo'], 'Outro pedido')} ({onde})", _corte(x["alvo"]) or "—"] for onde, x in pedidos]})
    if console:
        secoes.append({"titulo": "Anotações do código (console)", "itens": [[onde, _corte(x)] for onde, x in console]})
    if erros:
        secoes.append({"titulo": "Erros no código", "itens": [[onde, _corte(x)] for onde, x in erros]})
    return ({"resumo": resumo, "alertas": alertas},
            {"tipo": "inspecao", "titulo": "Execução do JavaScript do PDF", "secoes": secoes,
             "aviso": "As mensagens deste relatório foram escritas por quem fez o PDF, não pelo AutosPDF. O código rodou isolado, sem rede e sem acesso a outros arquivos."})
