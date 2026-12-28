"""Operações em que o núcleo transforma a página em imagem, em blocos de poucas páginas (ADR 83).

Ele desenha cada página a 300 pontos por polegada, guarda a imagem sem perda na memória e só solta tudo no fim do arquivo: 264
páginas digitalizadas (100 MB) derrubavam um núcleo de 1,4 GB. Aqui vai um PDF com poucas páginas de cada vez, e o resultado é
montado só com as páginas que voltaram, como o núcleo faz: sem marcadores, campos, anexos nem dados do original.

A tarja de texto não precisa da imagem, mas também lê o arquivo várias vezes: em PDF grande vai do mesmo jeito."""

from __future__ import annotations

import hashlib
import re

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject

from . import ferramentas_pdf, imagem_cor, ocr_blocos, pdf_util
from .campos import Formulario

PAGINAS = 8          # a imagem de uma página A4 cheia, sem perda, passa de 10 MB
PAGINAS_EFEITO = 2   # o efeito de digitalização faz todas ao mesmo tempo, com várias imagens de cada: oito esgotaram um Java de 700 MB
PAGINAS_TEXTO = 40   # páginas que continuam sendo texto
SEGUNDOS_POR_PAGINA = 10   # teto do total; medido: de 0,3 a 2 s, e o efeito de digitalização, 6,4

EXPORTA_IMAGENS = {"pdf_para_imagens", "pdf_para_cbz", "extrair_imagens", "separar_fotos"}
TIFF = (b"II*\x00", b"MM\x00*")
_DA_PAGINA = re.compile(r"_page_(\d+)_(\d+)\.\w+$")

NaoSepara = ocr_blocos.NaoSepara


class ResultadoGrande(Exception):
    """As imagens já somam mais do que uma operação pode devolver."""


def paginas_por_vez(dpi: int | None) -> int:
    """`PAGINAS` vale para 300 DPI. Acima disso a imagem cresce com o quadrado da resolução, e cabem menos páginas na mesma memória."""
    return PAGINAS if not dpi or dpi <= 300 else max(1, int(PAGINAS * (300 / dpi) ** 2))


def vira_imagem(op_id: str, params: dict) -> bool:
    if op_id in ("efeito_digitalizacao", "tarjar_regioes"):
        return True
    if op_id == "achatar":
        return not params.get("somente_formularios", True)
    if op_id == "cores":
        return params.get("modo") == "inverter_tudo"
    return op_id in ("marca_dagua", "marca_dagua_imagem", "tarjar_texto") and bool(params.get("rasterizar"))


def so_as_paginas(dados: bytes) -> bytes:
    """As páginas e nada mais: propriedades, formulário, marcadores, anexos e a descrição das figuras ficam de fora."""
    folhas = Folhas(dados, len(dados))
    folhas.receber(folhas.paginas, dados)
    return folhas.terminar()


class Folhas:
    """Separa as páginas e monta o resultado com as que voltaram. `so`: as que vão ao núcleo; as outras entram como estão, sem o que
    levaria ao resto do documento. `comentarios`: ver ocr_blocos._folha."""

    @ocr_blocos._so_nao_separa
    def __init__(self, dados: bytes, maximo: int, so: list[int] | None = None, comentarios: bool = False) -> None:
        self._leitor = PdfReader(pdf_util.como_arquivo(dados), strict=False)
        if self._leitor.is_encrypted:
            raise ValueError("PDF protegido")
        self.total, self._maximo, self._recebido = len(self._leitor.pages), maximo, 0
        self.paginas = list(range(1, self.total + 1)) if so is None else sorted(set(so))
        self._mantem = so is not None
        self._w = ocr_blocos._caderno(self._leitor) if self._mantem else PdfWriter()
        self._feitas = 0   # páginas do documento já postas no resultado
        self._formulario, self._comentarios = Formulario(self._leitor), comentarios

    @ocr_blocos._so_nao_separa
    def bloco(self, paginas: list[int]) -> bytes:
        w = ocr_blocos._caderno(self._leitor)
        for n in paginas:
            ocr_blocos._folha(w, self._leitor.pages[n - 1], self._formulario, self._comentarios)
        return ocr_blocos._gravar(w)

    def receber(self, paginas: list[int], resultado: bytes) -> None:
        self._recebido += len(resultado)
        if self._recebido > self._maximo:
            raise ResultadoGrande()
        self._juntar(paginas, resultado)

    @ocr_blocos._so_nao_separa
    def _juntar(self, paginas: list[int], resultado: bytes) -> None:
        r = PdfReader(pdf_util.como_arquivo(resultado), strict=False)
        if len(r.pages) != len(paginas):
            raise ValueError("o núcleo devolveu outro número de páginas")
        for n, lida in zip(paginas, r.pages):
            self._completar(n)
            ocr_blocos._folha(self._w, lida)
            self._feitas = n
        self._camadas(r)
        self._w.reset_translation(r)   # a tabela é por id(): outro leitor pode nascer no mesmo endereço

    @ocr_blocos._so_nao_separa
    def terminar(self) -> bytes:
        self._completar(self.total + 1)
        return ocr_blocos._gravar(self._w)

    def _completar(self, ate: int) -> None:
        for n in range(self._feitas + 1, ate if self._mantem else 0):
            ocr_blocos._folha(self._w, self._leitor.pages[n - 1], self._formulario)
            self._feitas = n

    def _camadas(self, r: PdfReader) -> None:
        """As camadas de cada bloco somam-se às do resultado: sem isso, o que está oculto apareceria."""
        vindas = ocr_blocos._dic(ocr_blocos._cru(r.root_object, "/OCProperties"))
        if not vindas:
            return
        vindas, raiz = vindas.clone(self._w), self._w.root_object
        minhas = ocr_blocos._dic(raiz.get("/OCProperties"))
        if not minhas:
            raiz[NameObject("/OCProperties")] = vindas
            return
        self._somar(minhas, vindas, ("/OCGs",))
        d, v = minhas.setdefault(NameObject("/D"), DictionaryObject()).get_object(), ocr_blocos._dic(vindas.get("/D"))
        self._somar(d, v, ("/ON", "/OFF", "/AS", "/Locked"))

    @staticmethod
    def _somar(minhas: DictionaryObject, vindas: DictionaryObject, chaves: tuple[str, ...]) -> None:
        for chave in chaves:
            novas = vindas.get(chave)
            if novas is not None:
                atuais = minhas.get(chave)
                minhas[NameObject(chave)] = ArrayObject([*(atuais.get_object() if atuais is not None else ()), *novas.get_object()])


class Imagens(Folhas):
    """Exportações com um arquivo de imagem por página ou por figura: junta os arquivos dos blocos num ZIP igual ao que o núcleo faria com
    o documento inteiro."""

    def __init__(self, dados: bytes, maximo: int, op_id: str, pedidas: str | None) -> None:
        super().__init__(dados, maximo, comentarios=True)
        self.paginas, self._op, self._zip, self._vistas = na_ordem(pedidas, self.total), op_id, imagem_cor.ZipDeImagens(), set()

    def _juntar(self, paginas: list[int], resultado: bytes) -> None:
        if not resultado:
            return
        if resultado[:2] != b"PK":   # uma imagem só vem sem o ZIP; nenhuma, num ZIP vazio
            ext = "png" if resultado.startswith(imagem_cor.PNG) else "tiff" if resultado.startswith(TIFF) else "jpg"
            membros = [(f"entrada_1.{ext}", lambda: resultado)]
        else:
            membros = imagem_cor.membros_zip(resultado, self._maximo)
        if self._op in ("pdf_para_imagens", "pdf_para_cbz") and len(membros) != len(paginas):
            raise ferramentas_pdf.ErroPdf("conferencia_divergente", "A conferência encontrou imagens a mais ou a menos. O resultado foi descartado.")
        for nome, ler in membros:
            conteudo, n, ext = ler(), self._zip.membros + 1, nome.rpartition(".")[2]
            if self._op == "extrair_imagens":
                m = _DA_PAGINA.search(nome)
                resumo = hashlib.sha256(conteudo).digest()
                if resumo in self._vistas:   # o núcleo só compara as imagens do bloco
                    continue
                self._vistas.add(resumo)
                nome = f"entrada_page_{paginas[int(m[1]) - 1]}_{m[2]}.{ext}" if m and 0 < int(m[1]) <= len(paginas) else nome
            else:
                nome = {"pdf_para_imagens": f"entrada_{n}.{ext}", "pdf_para_cbz": f"page_{n:03d}.{ext}"}.get(self._op, f"entrada_processed_{n}.{ext}")
            self._zip.incluir(nome, conteudo)

    def terminar(self) -> bytes:
        return self._zip.terminar()


def na_ordem(pedidas: str | None, total: int) -> list[int]:
    """"3,1-2" → [3, 1, 2]: na ordem do pedido e sem repetir, como o núcleo lê."""
    if not pedidas or pedidas.lower() == "all":
        return list(range(1, total + 1))
    paginas: dict[int, None] = {}
    for parte in pedidas.split(","):
        a, _, b = parte.partition("-")
        paginas.update(dict.fromkeys(imagem_cor.expandir_paginas(f"{a}-{b or a}", total)))
    return list(paginas)


class NoLugar:
    """O mesmo, para o que o núcleo faz sem criar outro documento: a imagem entra no lugar da página, e o resto do arquivo continua."""

    def __init__(self, dados: bytes, maximo: int) -> None:
        self._b, self._maximo, self._recebido = ocr_blocos.Blocos(dados), maximo, 0
        self.paginas = list(range(1, self._b.total + 1))

    def bloco(self, paginas: list[int]) -> bytes:
        return self._b.bloco(paginas[0] - 1, len(paginas))

    def receber(self, paginas: list[int], resultado: bytes) -> None:
        self._recebido += len(resultado)
        if self._recebido > self._maximo:
            raise ResultadoGrande()
        self._b.trocar(paginas[0] - 1, len(paginas), resultado, _so_o_desenhado)

    def terminar(self) -> bytes:
        return self._b.terminar()


def _so_o_desenhado(pagina: DictionaryObject) -> None:
    """O núcleo troca o conteúdo da página, mas deixa nos recursos as imagens e fontes de antes."""
    usados = {b.decode("latin-1") for b in re.findall(rb"(/[^\s/<>\[\]()]+)\s+Do\b", pagina.get_contents().get_data())}
    recursos = ocr_blocos._dic(pagina.get("/Resources"))
    desenhos = ocr_blocos._dic(recursos.get("/XObject"))
    ficam = DictionaryObject({NameObject(k): desenhos.raw_get(k) for k in desenhos if k in usados})
    pagina[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): ficam})


def sem_texto(pdf: bytes, paginas: list[int]) -> bool:
    """Se nessas páginas não ficou nada além da imagem."""
    textos = ferramentas_pdf.Textos(pdf, estrita=True)
    return not any(textos[n - 1].strip() for n in paginas)
