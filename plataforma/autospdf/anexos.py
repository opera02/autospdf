"""Arquivos anexados ao PDF e portfólios.

O núcleo grava (acrescentar, renomear, excluir, extrair, montar e desfazer portfólio). A plataforma lê, valida os pedidos
e compara o conteúdo de cada anexo antes e depois, porque o núcleo troca em silêncio um anexo de mesmo nome, pula na
extração os que passam de 50 MB e guarda o nome antigo na descrição (medido em 2026-12-20).

Anexos são dados não confiáveis: nunca são abertos aqui e só saem como download, sem tipo executável pelo navegador.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import math
import mimetypes
import time
import unicodedata
import zipfile
import zlib
from typing import Any

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, DictionaryObject, EmbeddedFile, IndirectObject, NameObject, NullObject, StreamObject,
                           TextStringObject)

from .adaptadores.stirling import Stirling
from .ferramentas_pdf import ErroPdf, _leitor, _leitor_direto, _texto, so_o_dicionario
from .layout import _editar

MAX_ARQUIVOS = 20
MAX_TOTAL = 15 * 1024 * 1024
MAX_PORTFOLIO = 100 * 1024 * 1024  # soma dos documentos reunidos
MAX_ITEM_PORTFOLIO = 50 * 1024 * 1024  # limite do núcleo por arquivo
MAX_EXPANDIDO = 500 * 1024 * 1024  # soma dos anexos de um PDF depois de descomprimidos, lidos um de cada vez
MAX_INTEIRO = 50 * 1024 * 1024  # anexo de um PDF grande que só o pypdf sabe abrir (cifrado, compactação rara): vai todo à memória
MEMORIA_INTEIRO = 3 * MAX_INTEIRO  # o gravado, o decifrado e o descomprimido, que o pypdf limita a 75 MB
MAX_EXCLUSOES = 100  # anexos por pedido: o núcleo recebe o PDF inteiro a cada exclusão
MAX_SEGUNDOS_EXCLUSAO = 600  # prazo somado das chamadas de um pedido de exclusão
# Programas e scripts que o sistema do destinatário executaria com um duplo clique.
_EXECUTAVEIS = frozenset("exe com scr pif bat cmd ps1 psm1 vbs vbe js jse wsf wsh hta msi msp msc jar lnk reg cpl dll sys inf scf url "
                         "app command sh bash desktop apk deb rpm appimage iso img vhd vhdx chm gadget xll docm xlsm pptm dotm xltm".split())
_TIPOS = mimetypes.MimeTypes()  # tabela fixa da biblioteca, sem consultar o sistema
_DESCRICOES_DO_NUCLEO = ("Embedded attachment: ", "Portfolio item: ")


class PedidoInvalido(Exception):
    """Pedido malformado, percebido antes de enfileirar."""


# ---------------------------------------------------------------------------- validação do pedido
def validar_nome(v: Any) -> str:
    if not isinstance(v, str):
        raise PedidoInvalido("informe o nome do anexo.")
    nome = unicodedata.normalize("NFC", v.strip())
    if not nome or len(nome) > 150 or nome in (".", "..") or any(c in '/\\:*?"<>|' or unicodedata.category(c).startswith("C") for c in nome):
        raise PedidoInvalido("o nome do anexo precisa ter até 150 caracteres, sem barras nem símbolos reservados.")
    if nome.rpartition(".")[2].lower().strip() in _EXECUTAVEIS:
        raise PedidoInvalido("programas, scripts e arquivos com macros não podem ser anexados.")
    return nome


def validar_arquivos(v: Any) -> list[dict]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_ARQUIVOS:
        raise PedidoInvalido(f"escolha de 1 a {MAX_ARQUIVOS} arquivos.")
    saida, vistos, total = [], set(), 0
    for item in v:
        if not isinstance(item, dict) or set(item) != {"nome", "conteudo"} or not isinstance(item["conteudo"], str):
            raise PedidoInvalido("cada arquivo precisa de nome e conteúdo em base64.")
        nome = validar_nome(item["nome"])
        if nome.casefold() in vistos:
            raise PedidoInvalido(f"“{nome}” aparece mais de uma vez.")
        vistos.add(nome.casefold())
        total += len(item["conteudo"]) * 3 // 4
        if total > MAX_TOTAL + 4 * MAX_ARQUIVOS:
            raise PedidoInvalido(f"os arquivos somam mais de {MAX_TOTAL // (1024 * 1024)} MB.")
        try:
            dados = base64.b64decode(item["conteudo"], validate=True)
        except (binascii.Error, ValueError):
            raise PedidoInvalido(f"o conteúdo de “{nome}” não está em base64 válido.") from None
        if not dados:
            raise PedidoInvalido(f"“{nome}” está vazio.")
        saida.append({"nome": nome, "conteudo": item["conteudo"], "_tamanho": len(dados)})
    if sum(a.pop("_tamanho") for a in saida) > MAX_TOTAL:
        raise PedidoInvalido(f"os arquivos somam mais de {MAX_TOTAL // (1024 * 1024)} MB.")
    return saida


def validar_numeros(v: Any) -> list[int]:
    if isinstance(v, list) and len(v) > MAX_EXCLUSOES:
        raise PedidoInvalido(f"escolha até {MAX_EXCLUSOES} anexos por vez.")
    if not isinstance(v, list) or not v or any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in v):
        raise PedidoInvalido("escolha ao menos um anexo da lista.")
    return sorted(set(v))


# ---------------------------------------------------------------------------- leitura
def _embutidos(leitor: PdfReader) -> list:
    try:
        return [a for a in leitor.attachment_list if "/EF" in a.pdf_object]
    except Exception:
        raise ErroPdf("pdf_ilegivel", "Não foi possível ler os anexos deste PDF.") from None


def _nome(a) -> str:
    """Sem os caracteres invisíveis que mudam a direção do texto: disfarçariam a extensão na lista e no arquivo baixado."""
    nome = _texto(a.alternative_name, 300) or _texto(a.name, 300) or ""
    return "".join(ch for ch in nome if ch == "\u200d" or unicodedata.category(ch)[0] != "C" and ch not in "\u2028\u2029") or "anexo"


def _raiz(leitor: PdfReader) -> DictionaryObject:
    return leitor.trailer["/Root"].get_object()


def _data(a) -> str | None:
    try:
        d = a.creation_date or a.modification_date
        return d.isoformat() if d else None
    except Exception:
        return None


def ler(dados) -> dict:
    """Lista na ordem do PDF. `numero` identifica o anexo nesta versão (versões não mudam). `dados`: o PDF, ou um arquivo de acesso
    direto, de que o conteúdo dos anexos não é lido."""
    leitor = _leitor(dados) if isinstance(dados, bytes) else _leitor_direto(dados)
    itens = []
    for n, a in enumerate(_embutidos(leitor), 1):
        if not isinstance(dados, bytes):
            a = _SemConteudo(a.name, a.pdf_object)
        try:
            tamanho = a.size if isinstance(a.size, int) and a.size >= 0 else None
        except Exception:
            tamanho = None
        try:
            descricao = _texto(a.description, 300)
        except Exception:
            descricao = None
        if descricao and descricao.startswith(_DESCRICOES_DO_NUCLEO):
            descricao = None
        itens.append({"numero": n, "nome": _nome(a), "tamanho": int(tamanho) if tamanho is not None else None, "descricao": descricao,
                      "criado_em": _data(a)})
    colecao = _raiz(leitor).get("/Collection")
    return {"anexos": itens, "portfolio": colecao is not None and isinstance(colecao.get_object(), DictionaryObject)}


def _conteudo(a) -> bytes:
    try:
        return a.content
    except Exception:
        raise ErroPdf("anexo_ilegivel", "Um dos anexos está danificado ou é grande demais para ser aberto com segurança.") from None


# O pypdf lê o fluxo inteiro quando alguém pergunta qualquer coisa sobre ele. Num PDF de 600 MB, só listar os anexos levaria
# todos eles à memória da plataforma. Aqui o dicionário do fluxo é lido sozinho, e o conteúdo sai em blocos (ADR 83).
_BLOCO = 256 * 1024


def _danificado() -> ErroPdf:
    return ErroPdf("anexo_ilegivel", "Este anexo está danificado e não pôde ser lido. O PDF continua guardado e pode ser baixado inteiro.")


def _referencia(pdf_object: DictionaryObject) -> IndirectObject:
    ef = pdf_object["/EF"].get_object()
    for chave in ("/UF", "/F"):
        if chave in ef and isinstance(ef.raw_get(chave), IndirectObject):
            return ef.raw_get(chave)
    raise ValueError("anexo sem conteúdo")


class _SemConteudo(EmbeddedFile):
    """Tamanho e datas do anexo, sem ler o conteúdo dele."""

    @property
    def _embedded_file(self):
        return so_o_dicionario(_referencia(self.pdf_object))[0]


class Localizado:
    """Um anexo achado num PDF grande. `em_blocos`: dá para ler aos poucos; senão, só `inteiro()`."""

    def __init__(self, leitor: PdfReader, a: EmbeddedFile) -> None:
        self.nome, self._leitor, self._anexo = _nome(a), leitor, a
        try:
            dicionario, self._inicio = so_o_dicionario(_referencia(a.pdf_object))
            self.gravado = int(dicionario["/Length"])
            filtros = dicionario.get("/Filter", NullObject()).get_object()
            filtros = [] if isinstance(filtros, NullObject) else [f.get_object() for f in filtros] if isinstance(filtros, ArrayObject) else [filtros]
            ajustes = dicionario.get("/DecodeParms", NullObject()).get_object()
            simples = all(isinstance(x.get_object(), NullObject) for x in (ajustes if isinstance(ajustes, ArrayObject) else [ajustes]))
            leitor.stream.seek(self._inicio + self.gravado)
            if self.gravado < 0 or not leitor.stream.read(32).lstrip().startswith(b"endstream"):
                raise ValueError("o tamanho escrito não é o do conteúdo")
        except Exception:   # o pypdf lança de tudo num PDF estranho
            raise _danificado() from None
        self._flate = filtros in (["/FlateDecode"], ["/Fl"])
        self.em_blocos = simples and not leitor.is_encrypted and (not filtros or self._flate)

    def inteiro(self) -> bytes:
        if self.gravado > MAX_INTEIRO:
            raise ErroPdf("anexo_grande", f"Este anexo tem uma compactação ou proteção que só pode ser aberta até {MAX_INTEIRO // (1024 * 1024)} MB.")
        return _conteudo(self._anexo)

    def _do_arquivo(self):
        falta, f = self.gravado, self._leitor.stream
        f.seek(self._inicio)
        while falta:
            bloco = f.read(min(_BLOCO, falta))
            if not bloco:
                raise _danificado()
            falta -= len(bloco)
            yield bloco

    def _abertos(self):
        if not self._flate:
            yield from self._do_arquivo()
            return
        abre = zlib.decompressobj()
        try:
            for bloco in self._do_arquivo():
                while bloco and not abre.eof:
                    yield abre.decompress(bloco, _BLOCO)
                    bloco = abre.unconsumed_tail
            while not abre.eof:
                resto = abre.decompress(abre.unconsumed_tail, _BLOCO)
                if not resto:
                    break
                yield resto
        except zlib.error:
            raise _danificado() from None
        if not abre.eof:
            raise _danificado()

    def medir(self, limite: int) -> int:
        """O tamanho do anexo aberto. Lê tudo uma vez, para um defeito aparecer antes do primeiro byte da resposta."""
        total = 0
        for bloco in self._abertos():
            total += len(bloco)
            if total > limite:
                raise ErroPdf("anexo_grande", f"Este anexo passa de {limite // (1024 * 1024)} MB depois de aberto e não pode ser baixado por aqui.")
        return total

    def blocos(self):
        return (bloco for bloco in self._abertos() if bloco)


class Saida:
    """O anexo pronto para uma resposta HTTP, lido do PDF guardado enquanto sai."""

    def __init__(self, aberto, achado: Localizado, limite: int) -> None:
        self._aberto, self._achado, self.tamanho = aberto, achado, achado.medir(limite)

    def entregar(self):
        try:
            yield from self._achado.blocos()
        finally:
            self._aberto.fechar()


def localizar(arquivo, numero: int) -> Localizado | None:
    leitor = _leitor_direto(arquivo)
    embutidos = _embutidos(leitor)
    return Localizado(leitor, embutidos[numero - 1]) if 1 <= numero <= len(embutidos) else None


def baixar(dados: bytes, numero: int) -> tuple[str, bytes] | None:
    embutidos = _embutidos(_leitor(dados))
    if not 1 <= numero <= len(embutidos):
        return None
    return _nome(embutidos[numero - 1]), _conteudo(embutidos[numero - 1])


def _resumos(embutidos: list) -> list[tuple[str, str]]:
    """Nome e sha256 de cada anexo, na ordem do PDF. O leitor não fica com as cópias descomprimidas."""
    itens, total = [], 0
    for a in embutidos:
        conteudo = _conteudo(a)
        a._embedded_file.decoded_self = None
        total += len(conteudo)
        if total > MAX_EXPANDIDO:
            raise ErroPdf("anexos_grandes", f"Os anexos deste PDF somam mais de {MAX_EXPANDIDO // (1024 * 1024)} MB descomprimidos e não podem ser "
                                            "conferidos com segurança.")
        itens.append((_nome(a), hashlib.sha256(conteudo).hexdigest()))
    return itens


def _inventario(dados: bytes) -> list[tuple[str, str]]:
    return sorted(_resumos(_embutidos(_leitor(dados))))


def _exigir(dados: bytes) -> list:
    embutidos = _embutidos(_leitor(dados))
    if not embutidos:
        raise ErroPdf("sem_anexos", "Este PDF não tem arquivos anexados.")
    return embutidos


# ---------------------------------------------------------------------------- preparo e acabamento
def _nomes_planos(dados: bytes) -> bytes:
    """Junta os galhos (/Kids) da lista de anexos: o núcleo acrescentaria a lista nova no mesmo nó dos galhos,
    fora da especificação, e há leitores que mostram só uma das partes."""
    nomes = _raiz(_leitor(dados)).get("/Names")
    arvore = nomes.get_object().get("/EmbeddedFiles") if nomes is not None else None
    if arvore is None or "/Kids" not in arvore.get_object():
        return dados

    def acao(w: PdfWriter) -> None:
        itens = sorted(((str(a.name), a.pdf_object.indirect_reference or w._add_object(a.pdf_object)) for a in w.attachment_list), key=lambda i: i[0])
        w._root_object["/Names"].get_object()[NameObject("/EmbeddedFiles")] = w._add_object(
            DictionaryObject({NameObject("/Names"): ArrayObject([x for nome, ref in itens for x in (TextStringObject(nome), ref)])}))

    return _editar(dados, acao, "Não foi possível ler os anexos deste PDF.")


def _sem_descricoes(w: PdfWriter) -> None:
    for a in w.attachment_list:
        if str(a.pdf_object.get("/Desc", "")).startswith(_DESCRICOES_DO_NUCLEO):
            a.pdf_object.pop("/Desc")


def _acabar(dados: bytes, esperado: list[tuple[str, str]]) -> tuple[bytes, dict]:
    novo = _editar(dados, _sem_descricoes, "Não foi possível conferir os anexos do resultado.")
    if _inventario(novo) != sorted(esperado):
        raise ErroPdf("conferencia_divergente", "A conferência encontrou anexos diferentes do pedido. O resultado foi descartado.")
    return novo, {"estado": "conferida", "leitor": "pypdf", "anexos": len(esperado)}


def _tipo(nome: str) -> str:
    return _TIPOS.guess_type(nome, strict=True)[0] or "application/octet-stream"


# ---------------------------------------------------------------------------- operações
def adicionar(stirling: Stirling, dados: bytes, arquivos: list[dict], pdfa: bool = False) -> tuple[bytes, dict]:
    """`pdfa`: o núcleo converte o documento em PDF/A-3b, o padrão que aceita anexos; quem chama confere se valeu."""
    antes = _inventario(dados)
    usados = {n.casefold() for n, _ in antes}
    novos = [(a["nome"], base64.b64decode(a["conteudo"])) for a in arquivos]
    for nome, _ in novos:
        if nome.casefold() in usados:
            raise ErroPdf("anexo_repetido", f"Já existe um anexo chamado “{nome}”. Renomeie ou exclua o atual antes.")
    r = stirling.chamar("/api/v1/misc/add-attachments", [("entrada.pdf", _nomes_planos(dados))], [("convertToPdfA3b", "true")] if pdfa else None,
                        anexos=[("attachments", nome, d, _tipo(nome)) for nome, d in novos])
    return _acabar(r.conteudo, antes + [(nome, hashlib.sha256(d).hexdigest()) for nome, d in novos])


def _escolhidos(dados: bytes, numeros: list[int]) -> tuple[list, list[tuple[str, str]], list[tuple[str, str]]]:
    """Os anexos pedidos, o resumo de cada um deles e o dos que ficam."""
    embutidos = _exigir(dados)
    for n in numeros:
        if n > len(embutidos):
            raise ErroPdf("anexo_inexistente", f"O anexo {n} não existe: este PDF tem {len(embutidos)}.")
    itens = _resumos(embutidos)
    return [embutidos[n - 1] for n in numeros], [itens[n - 1] for n in numeros], [x for n, x in enumerate(itens, 1) if n not in numeros]


def renomear(stirling: Stirling, dados: bytes, numero: int, novo_nome: str) -> tuple[bytes, dict]:
    (alvo,), (item,), esperado = _escolhidos(dados, [numero])
    if novo_nome.casefold() in {n.casefold() for n, _ in esperado}:
        raise ErroPdf("anexo_repetido", f"Já existe um anexo chamado “{novo_nome}”.")
    r = stirling.chamar("/api/v1/misc/rename-attachment", [("entrada.pdf", dados)], [("attachmentName", str(alvo.name)), ("newName", novo_nome)])
    return _acabar(r.conteudo, esperado + [(novo_nome, item[1])])


def excluir(stirling: Stirling, dados: bytes, numeros: list[int]) -> tuple[bytes, dict]:
    alvos, _, esperado = _escolhidos(dados, numeros)
    fim = time.monotonic() + MAX_SEGUNDOS_EXCLUSAO
    for a in alvos:
        resta = fim - time.monotonic()
        if resta <= 0:
            raise ErroPdf("tempo_excedido", "A exclusão dos anexos demorou demais e foi interrompida. Nada foi alterado; exclua menos anexos por vez.")
        dados = stirling.chamar("/api/v1/misc/delete-attachment", [("entrada.pdf", dados)], [("attachmentName", str(a.name))],
                                timeout_s=min(stirling.timeout_s, math.ceil(resta))).conteudo
    return _acabar(dados, esperado)


def extrair(stirling: Stirling, dados: bytes) -> bytes:
    total = len(_exigir(dados))
    conteudo = stirling.chamar("/api/v1/misc/extract-attachments", [("entrada.pdf", dados)]).conteudo
    try:
        with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
            nomes = z.namelist()
    except zipfile.BadZipFile:
        raise ErroPdf("resposta_invalida", "O núcleo devolveu um formato de resultado inesperado.") from None
    if any("/" in n or "\\" in n or n in ("", ".", "..") for n in nomes):
        raise ErroPdf("anexo_ilegivel", "Um dos anexos tem nome com caminho de pasta. Renomeie-o antes de extrair.")
    if len(nomes) != total:
        raise ErroPdf("anexos_incompletos", "Há anexos com mais de 50 MB ou danificados, que ficariam fora do ZIP. Baixe-os um a um.")
    return conteudo


# ---------------------------------------------------------------------------- portfólio
_COLUNAS = {"/Name": "Nome", "/Description": "Descrição", "/Size": "Tamanho", "/ModDate": "Modificado em"}


def _literal(texto: str) -> bytes:
    return b"(" + texto.encode("cp1252", "replace").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def _capa(w: PdfWriter, titulo: str, nomes: list[str]) -> None:
    """Capa em português, com a relação dos documentos (a do núcleo é fixa em inglês)."""
    def fonte(base: str):
        return w._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                               NameObject("/BaseFont"): NameObject(base), NameObject("/Encoding"): NameObject("/WinAnsiEncoding")}))

    def linha(f: str, tamanho: float, y: float, texto: str) -> bytes:
        return f"BT /{f} {tamanho} Tf 60 {y} Td ".encode() + _literal(texto) + b" Tj ET\n"

    def curto(texto: str, n: int) -> str:
        return texto if len(texto) <= n else texto[:n - 3].rstrip() + "..."

    quantos = f"{len(nomes)} documentos" if len(nomes) > 1 else "1 documento"
    corpo = linha("F1", 22 if len(titulo) <= 36 else 14, 760, curto(titulo, 62)) + linha("F2", 11, 728, f"Este portfólio reúne {quantos}.") \
        + linha("F2", 11, 712, "Abra-o em um leitor de PDF que mostre anexos para ver cada arquivo.")
    visiveis = nomes if len(nomes) <= 40 else nomes[:39]
    for i, nome in enumerate(visiveis):
        corpo += linha("F2", 10, 680 - i * 15, f"{i + 1}. {curto(nome, 85)}")
    if len(nomes) > len(visiveis):
        corpo += linha("F2", 10, 680 - len(visiveis) * 15, f"e mais {len(nomes) - len(visiveis)} documentos")
    fluxo = StreamObject()
    fluxo.set_data(corpo)
    pagina = w.pages[0]
    pagina[NameObject("/Contents")] = w._add_object(fluxo.flate_encode())
    pagina[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject(
        {NameObject("/F1"): fonte("/Helvetica-Bold"), NameObject("/F2"): fonte("/Helvetica")})})


def criar_portfolio(stirling: Stirling, documentos: list[tuple[str, bytes]], titulo: str, outros: list[dict] | None = None) -> tuple[bytes, dict]:
    """`outros`: arquivos do computador já validados (nome e conteúdo em base64), que entram depois dos documentos."""
    documentos = [*documentos, *((o["nome"], base64.b64decode(o["conteudo"])) for o in outros or ())]
    if any(len(d) > MAX_ITEM_PORTFOLIO for _, d in documentos) or sum(len(d) for _, d in documentos) > MAX_PORTFOLIO:
        raise ErroPdf("portfolio_grande", "O portfólio aceita documentos de até 50 MB, somando no máximo 100 MB.")
    nomes, usados = [], set()
    for nome, _ in documentos:
        base, ponto, extensao = nome.rpartition(".")
        unico, i = nome, 2
        while unico.casefold() in usados:
            unico, i = f"{base or extensao} ({i}){ponto + extensao if base else ''}", i + 1
        usados.add(unico.casefold())
        nomes.append(unico)
    r = stirling.chamar("/api/v1/misc/create-portfolio", [], [("coverTitle", "Portfólio")],
                        anexos=[("files", nome, d, _tipo(nome)) for nome, (_, d) in zip(nomes, documentos)])

    def acao(w: PdfWriter) -> None:
        _capa(w, titulo, nomes)
        for chave, campo in w._root_object["/Collection"].get_object()["/Schema"].get_object().items():
            if chave in _COLUNAS:
                campo.get_object()[NameObject("/N")] = TextStringObject(_COLUNAS[chave])

    novo = _editar(r.conteudo, acao, "Não foi possível montar o portfólio.")
    return _acabar(novo, [(nome, hashlib.sha256(d).hexdigest()) for nome, (_, d) in zip(nomes, documentos)])


def achatar_portfolio(stirling: Stirling, dados: bytes) -> tuple[bytes, dict]:
    if not ler(dados)["portfolio"]:
        raise ErroPdf("nao_e_portfolio", "Este PDF não é um portfólio.")
    antes = _inventario(dados)
    novo, conferencia = _acabar(stirling.chamar("/api/v1/misc/flatten-portfolio", [("entrada.pdf", dados)]).conteudo, antes)
    if ler(novo)["portfolio"]:
        raise ErroPdf("conferencia_divergente", "O portfólio não foi desfeito. O resultado foi descartado.")
    return novo, conferencia
