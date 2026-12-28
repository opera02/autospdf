"""Catálogo único de operações: a mesma definição serve à interface, à API, às automações e ao MCP.

Cada operação declara componente, entradas aceitas, esquema de parâmetros (validado no servidor),
permissão exigida, possibilidade de automação, tempo limite e o tratamento de falhas. Os
campos do núcleo Stirling foram conferidos no OpenAPI do núcleo compilado (3.6.2, revisão
504c5dc; cópia em build/openapi/nucleo-openapi.json).

Parâmetros "sigilosos" (senhas, termos a tarjar) são cifrados na fila com a chave mestra e
apagados do registro do trabalho ao final; nunca vão para auditoria nem para logs.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import math
import re
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable

from . import acessibilidade, anexos, cabecalhos, carimbos, compressao, dados_pessoais, desenhos, divisao, formularios, imagens, metadados, oculto, paragrafos, protecao, revisao_ocr
from .adaptadores.pdfcraft import MAX_AREAS, MAX_ENDERECO, conferir_endereco


class ParametroInvalido(Exception):
    def __init__(self, mensagem: str) -> None:
        super().__init__(mensagem)
        self.mensagem = mensagem


@dataclass(frozen=True)
class Param:
    nome: str
    rotulo: str
    tipo: str  # texto | texto_longo | inteiro | numero | booleano | opcao | cor | multiplas | paginas | marcadores | regioes | plano_paginas | certificado | certificado_token | imagem | automacao
    #       | campos_valores | campos_novos | campos_alteracoes | arquivos | anexos | nome_arquivo | leitura_ocr | correcoes_ocr
    #       | leitura_paragrafos | edicoes_paragrafos | desenhos | arquivo_avulso
    campo: str | None = None  # campo multipart do núcleo
    padrao: Any = None
    opcoes: tuple = ()
    obrigatorio: bool = False
    minimo: float | None = None
    maximo: float | None = None
    sigiloso: bool = False
    ajuda: str = ""
    so_com: tuple[str, tuple[str, ...]] | None = None  # (outro parâmetro, valores dele): só vale com uma dessas escolhas
    exige: str = ""  # programa do verificador sem o qual a opção não existe (qpdf, traco); sem ele a tela não a mostra
    faixas: tuple[tuple[int, int, str], ...] = ()  # inteiro mostrado como régua: (de, até, o que esse trecho dela faz)
    so_onde: tuple[tuple[str, str], ...] = ()  # (valor, recurso): a escolha só aparece onde o servidor o tem
    apelidos: tuple[tuple[str, str], ...] = ()  # outros valores aceitos numa opção, trocados pelo dela (o que automações antigas guardam)
    no_nucleo: tuple[tuple[str, str], ...] = ()  # opção que o núcleo recebe com outro valor
    modelos: tuple[str, ...] = ()  # textos prontos que a tela oferece para preencher um campo de texto

    def vale(self, escolhas: dict) -> bool:
        if self.so_com is None:
            return True
        v = escolhas.get(self.so_com[0])
        return (str(v).lower() if isinstance(v, bool) else str(v)) in self.so_com[1]

    def esquema(self, tem: Callable[[str], bool] = lambda recurso: True) -> dict:
        d: dict[str, Any] = {"nome": self.nome, "rotulo": self.rotulo, "tipo": self.tipo, "obrigatorio": self.obrigatorio}
        if self.padrao is not None:
            d["padrao"] = self.padrao
        if self.opcoes:
            fora = {v for v, recurso in self.so_onde if not tem(recurso)}
            d["opcoes"] = [{"valor": v, "rotulo": r, **(carimbos.aparencia(v) if self.tipo == "desenhos" else {})} for v, r in self.opcoes if v not in fora]
        if self.minimo is not None:
            d["minimo"] = self.minimo
        if self.maximo is not None:
            d["maximo"] = self.maximo
        if self.sigiloso:
            d["sigiloso"] = True
        if self.ajuda:
            d["ajuda"] = self.ajuda
        if self.so_com:
            d["so_com"] = {"parametro": self.so_com[0], "valores": list(self.so_com[1])}
        if self.faixas:
            d["faixas"] = [{"de": a, "ate": b, "texto": t} for a, b, t in self.faixas]
        if self.apelidos:
            d["apelidos"] = dict(self.apelidos)
        if self.modelos:
            d["modelos"] = list(self.modelos)
        return d


@dataclass(frozen=True)
class Operacao:
    id: str
    nome: str
    descricao: str
    componente: str  # nucleo-stirling | pdfcraft | plataforma
    endpoint: str | None
    entradas_min: int = 1
    entradas_max: int = 1
    parametros: tuple[Param, ...] = ()
    fixos: tuple[tuple[str, str], ...] = ()  # campos enviados sempre ao núcleo
    saida: str = "pdf"  # pdf | verificacao | comparacao | relatorio | arquivo (derivado que não é PDF)
    sufixo: str = ""
    permissao: str = "operacoes:executar"
    automatizavel: bool = True
    altera_conteudo: bool = True
    timeout_s: int = 300
    tentativas: int = 2
    grupo: str = "Organizar"
    descartar_no_zip: tuple[str, ...] = ()  # sufixos de membros do ZIP do núcleo que não são o resultado principal
    estado: str = "validado"  # estado do teste reproduzível; ver docs/paridade.csv
    observacao: str = ""
    verificar_apos: bool = False  # roda a verificação de tarjas (PdfCraft) sobre cada resultado
    fixar_paginas: bool = False  # o núcleo redesenha as páginas: rotação, recorte e anotações entram no conteúdo antes
    retira_paginas: bool = False  # o resultado passa por ferramentas_pdf.sem_paginas_retiradas
    gera_varios: str = ""  # "sempre", ou o nome do parâmetro que faz a operação devolver vários arquivos
    risco: str = ""  # id em riscos.RISCOS: recusada por padrão, só roda com a declaração de aceite de quem pede
    canais: tuple[str, ...] = ("web", "api", "mcp")  # canais que podem pedir a operação (assinatura: nunca pelo MCP/IA)

    def esquema(self, tem: Callable[[str], bool] = lambda recurso: True) -> dict:
        """`tem(recurso)`: este servidor tem o programa? As opções que dependem de um que falta ficam de fora."""
        return {
            "id": self.id, "nome": self.nome, "descricao": self.descricao, "grupo": self.grupo,
            "componente": self.componente, "entradas": {"minimo": self.entradas_min, "maximo": self.entradas_max, "formatos": ["application/pdf"]},
            "parametros": [p.esquema(tem) for p in self.parametros if not p.exige or tem(p.exige)], "saida": self.saida,
            "permissao": self.permissao, "automatizavel": self.automatizavel, "altera_conteudo": self.altera_conteudo,
            "timeout_s": self.timeout_s, "falha": "repete uma vez em falha transitória; erro do arquivo não repete; temporários sempre removidos",
            "estado": self.estado, "observacao": self.observacao, "verificar_apos": self.verificar_apos,
            "gera_varios": self.gera_varios, "canais": list(self.canais), "risco": self.risco,
        }


_TRECHO = r"(?:\d+(?:\s*-(?:\s*\d+)?)?|pares|[ií]mpares)"          # 3 | 3-5 | 8- (da 8 até o fim) | pares | ímpares
_PAGINAS = re.compile(rf"\s*(?:all|todas|{_TRECHO}(?:\s*,\s*{_TRECHO})*)\s*", re.I)

P_CONFIRMA_ASSINATURA = Param(
    "confirmar_alteracao_assinado", "Estou ciente de que a alteração invalida assinaturas digitais existentes", "booleano", padrao=False,
    ajuda="Obrigatório quando alguma entrada parece assinada digitalmente. O original é preservado.",
)
P_DESTINO = Param("destino", "Onde salvar o resultado", "opcao", padrao="nova_versao",
                  opcoes=(("nova_versao", "Nova versão do mesmo arquivo"), ("novo_documento", "Novo arquivo em Meus arquivos")))

POSICOES_GRADE = (("superior_esquerdo", "Superior esquerdo"), ("superior_centro", "Superior, ao centro"),
                  ("superior_direito", "Superior direito"), ("meio_esquerdo", "Meio, à esquerda"), ("centro", "Centro"),
                  ("meio_direito", "Meio, à direita"), ("inferior_esquerdo", "Inferior esquerdo"),
                  ("inferior_centro", "Inferior, ao centro"), ("inferior_direito", "Inferior direito"))
GRADE = {v: i for i, (v, _) in enumerate(POSICOES_GRADE, 1)}  # grade 3 × 3 do núcleo: 1 = superior esquerdo, 9 = inferior direito
_MARGENS = (("small", "Pequena"), ("medium", "Média"), ("large", "Grande"), ("x-large", "Extra grande"))

OPERACOES: dict[str, Operacao] = {}


def _op(o: Operacao) -> None:
    OPERACOES[o.id] = o


_op(Operacao(
    "unir", "Unir PDFs", "Une os arquivos na ordem escolhida, em um novo arquivo. Os originais não são alterados.",
    "nucleo-stirling", "/api/v1/general/merge-pdfs", 2, 50,
    (Param("nome_saida", "Nome do arquivo resultante", "texto", padrao="", maximo=200),
     Param("marcadores", "Criar marcadores com o nome de cada arquivo", "booleano", padrao=False),
     Param("pagina_indice", "Acrescentar uma página de índice no começo", "booleano", padrao=False,
           ajuda="Lista o nome de cada arquivo e a página em que ele começa, já contando o índice. Para clicar e ir até o arquivo, "
                 "marque também os marcadores."),
     Param("remover_assinaturas", "Remover campos de assinatura digital", "booleano", padrao=False),
     P_CONFIRMA_ASSINATURA),
    sufixo="", grupo="Organizar",
))
_op(Operacao(
    "verificar_tarjas", "Verificar tarjas", "Procura tarjas falsas (texto ainda extraível sob retângulo), marcações de remoção não aplicadas e texto oculto sob branco. Não altera o arquivo.",
    "pdfcraft", None, 1, 1, (), saida="verificacao", altera_conteudo=False, timeout_s=60, grupo="Segurança",
))
_op(Operacao(
    "comprimir", "Comprimir", "Reduz o tamanho do PDF, pela qualidade das imagens ou até caber no tamanho que você disser.",
    "nucleo-stirling", "/api/v1/misc/compress-pdf", 1, 1,
    (Param("metodo", "Como reduzir", "opcao", padrao="qualidade", opcoes=(("qualidade", "Escolher a qualidade"), ("tamanho", "Até caber em um tamanho"))),
     Param("nivel", "Nível de compressão (1 leve a 9 forte)", "inteiro", "optimizeLevel", 5, minimo=1, maximo=9, so_com=("metodo", ("qualidade",)), faixas=(
         (1, 3, "As imagens ficam como estão."), (4, 6, "As imagens perdem resolução, e o texto continua bom de ler."),
         (7, 9, "As imagens perdem muita resolução: letra miúda e fotografia podem ficar ruins."))),
     Param("tamanho", "Tamanho máximo", "numero", obrigatorio=True, minimo=0.01, maximo=1_000_000, so_com=("metodo", ("tamanho",)),
           ajuda="Fica com a melhor qualidade que couber. 1 MB conta como 1.000.000 de bytes, para caber também nos sistemas que fazem a conta mais rígida."),
     Param("unidade", "Unidade", "opcao", padrao="MB", opcoes=(("MB", "MB"), ("KB", "KB")), so_com=("metodo", ("tamanho",))),
     Param("escala_cinza", "Converter para tons de cinza", "booleano", "grayscale", False),
     Param("preto_branco", "Converter as imagens para preto e branco puro", "booleano", padrao=False, exige="traco",
           ajuda="É o que mais reduz documento digitalizado. Fotografia perde os tons e pode ficar irreconhecível."),
     Param("detalhe", "Traço claro", "inteiro", padrao=3, minimo=1, maximo=5, so_com=("preto_branco", ("true",)), exige="traco", faixas=(
         (1, 2, "Só o que é bem escuro fica: some a sujeira do papel, e pode sumir letra apagada."), (3, 3, "Equilíbrio entre letra apagada e sujeira do papel."),
         (4, 5, "Guarda letra apagada, carimbo fraco e lápis, e pode deixar manchas."))),
     Param("web", "Abrir mais rápido pela internet", "booleano", padrao=False, exige="qpdf",
           ajuda="A primeira página aparece antes de o arquivo terminar de baixar. Serve para PDF publicado em site."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("linearize", "false"), ("normalize", "false")), sufixo=" (comprimido)", grupo="Otimizar",
))
_op(Operacao(
    "girar", "Girar páginas", "Gira todas as páginas no sentido horário.", "nucleo-stirling", "/api/v1/general/rotate-pdf", 1, 1,
    (Param("angulo", "Ângulo", "opcao", "angle", "90", (("90", "90°"), ("180", "180°"), ("270", "270°"))), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (girado)",
))
_op(Operacao(
    "remover_paginas", "Remover páginas", "Remove as páginas indicadas (ex.: 1,3-5).", "nucleo-stirling", "/api/v1/general/remove-pages", 1, 1,
    (Param("paginas", "Páginas a remover", "paginas", "pageNumbers", obrigatorio=True), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (páginas removidas)", retira_paginas=True,
))
_op(Operacao(
    "reorganizar_paginas", "Extrair ou reordenar páginas", "Mantém só as páginas indicadas, na ordem indicada, ou aplica um modo pronto.",
    "nucleo-stirling", "/api/v1/general/rearrange-pages", 1, 1,
    (Param("modo", "Modo", "opcao", "customMode", "CUSTOM",
           (("CUSTOM", "Usar a lista de páginas"), ("REVERSE_ORDER", "Inverter a ordem"), ("ODD_EVEN_SPLIT", "Ímpares e depois pares"),
            ("DUPLEX_SORT", "Juntar frente e verso escaneados, com os versos de trás para a frente"),
            ("ODD_EVEN_MERGE", "Juntar frente e verso escaneados, com os versos na mesma ordem das frentes"),
            ("REMOVE_FIRST", "Remover a primeira"), ("REMOVE_LAST", "Remover a última"), ("REMOVE_FIRST_AND_LAST", "Tirar a primeira e a última página"),
            ("DUPLICATE", "Repetir cada página")),
           ajuda="Para juntar frente e verso, o arquivo precisa ter todas as frentes primeiro e depois todos os versos."),
     Param("paginas", "Páginas, na nova ordem (ex.: 3,1,2)", "paginas", "pageNumbers", "all", so_com=("modo", ("CUSTOM",))),
     Param("copias", "Cópias de cada página", "inteiro", "pageNumbers", 2, minimo=2, maximo=100, so_com=("modo", ("DUPLICATE",))),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (reorganizado)", retira_paginas=True,
))
_op(Operacao(
    "numerar_paginas", "Numerar páginas", "Acrescenta números de página (inclui numeração tipo Bates com zeros à esquerda).",
    "nucleo-stirling", "/api/v1/misc/add-page-numbers", 1, 1,
    (Param("paginas", "Páginas (vazio = todas)", "paginas", "pagesToNumber", ajuda="A contagem começa na primeira página escolhida."),
     Param("posicao", "Posição", "opcao", "position", "inferior_centro", POSICOES_GRADE,
           apelidos=tuple((str(i), v) for v, i in GRADE.items()), no_nucleo=tuple((v, str(i)) for v, i in GRADE.items())),
     Param("texto", "Texto", "texto", "customText", "{n}", maximo=100,
           ajuda="{n} é o número, {total} é o total de páginas e {arquivo} é o nome do documento, sem a extensão."),
     Param("inicio", "Começar em", "inteiro", "startingNumber", 1, minimo=0, maximo=1_000_000),
     Param("tamanho", "Tamanho da fonte", "numero", "fontSize", 12, minimo=4, maximo=72),
     Param("fonte", "Fonte", "opcao", "fontType", "helvetica",
           (("helvetica", "Sem serifa (tipo Arial)"), ("times", "Com serifa (tipo Times)"), ("courier", "Largura fixa (tipo Courier)"))),
     Param("cor", "Cor", "cor", "fontColor", "#000000"),
     Param("margem", "Distância da borda", "opcao", "customMargin", "medium", _MARGENS),
     Param("zeros", "Dígitos com zeros à esquerda (0 = sem)", "inteiro", "zeroPad", 0, minimo=0, maximo=12),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (numerado)", grupo="Editar",
))
_op(Operacao(
    "bates_varios", "Numeração Bates", "Numera as páginas de vários PDFs em sequência única, na ordem escolhida. Cada documento continua separado.",
    "pdfcraft", None, 1, 50,
    (Param("prefixo", "Prefixo", "texto", padrao="", maximo=40, ajuda="Exemplo: DOC-"),
     Param("sufixo", "Sufixo", "texto", padrao="", maximo=40),
     Param("digitos", "Quantidade de dígitos", "inteiro", padrao=6, minimo=1, maximo=12),
     Param("inicio", "Começar em", "inteiro", padrao=1, minimo=1, maximo=999_999_999_999),
     Param("posicao", "Posição", "opcao", padrao="inferior_centro", opcoes=tuple(o for o in POSICOES_GRADE if o[0].startswith(("superior", "inferior")))),
     Param("fonte", "Fonte", "opcao", padrao="helvetica",
           opcoes=(("helvetica", "Sem serifa (tipo Arial)"), ("times", "Com serifa (tipo Times)"), ("courier", "Largura fixa (tipo Courier)"))),
     Param("tamanho", "Tamanho da fonte", "numero", padrao=8, minimo=4, maximo=72),
     Param("margem", "Distância da borda", "opcao", padrao="medium", opcoes=_MARGENS),
     P_CONFIRMA_ASSINATURA),
    sufixo=" (Bates)", grupo="Editar", timeout_s=300,
))
_op(Operacao(
    "cabecalho_rodape", "Cabeçalho e rodapé", "Escreve textos no alto e no pé das páginas, com número, total de páginas e data.", "pdfcraft", None, 1, 1,
    (*(Param(nome, rotulo, "texto", padrao="", maximo=200) for nome, rotulo in (
        ("cabecalho_esquerda", "Cabeçalho à esquerda"), ("cabecalho_centro", "Cabeçalho no centro"), ("cabecalho_direita", "Cabeçalho à direita"),
        ("rodape_esquerda", "Rodapé à esquerda"), ("rodape_centro", "Rodapé no centro"), ("rodape_direita", "Rodapé à direita"))),
     Param("paginas", "Páginas (vazio = todas)", "paginas"),
     Param("inicio", "Começar a numeração em", "inteiro", minimo=1, maximo=1_000_000, ajuda="Vazio: {pagina} é o número real de cada página."),
     Param("fonte", "Fonte", "opcao", padrao="Helvetica", opcoes=(("Helvetica", "Sem serifa (Helvetica)"), ("Times", "Com serifa (Times)"), ("Courier", "Máquina de escrever (Courier)"))),
     Param("tamanho", "Tamanho da fonte", "numero", padrao=10, minimo=4, maximo=36), Param("cor", "Cor do texto", "cor", padrao="#000000"),
     Param("encolher", "Encolher a página para abrir espaço", "booleano", padrao=False),
     Param("substituir", "Substituir cabeçalhos e rodapés criados antes", "booleano", padrao=False), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (cabeçalho e rodapé)", grupo="Editar", timeout_s=300,
    observacao="Nos textos, {pagina} vira o número da página, {total} a quantidade de páginas e {data} a data de hoje.",
))
_op(Operacao(
    "marca_dagua", "Marca d'água", "Acrescenta marca d'água de texto em todas as páginas.", "nucleo-stirling", "/api/v1/security/add-watermark", 1, 1,
    (Param("texto", "Texto da marca d'água", "texto", "watermarkText", obrigatorio=True, maximo=200),
     Param("opacidade", "Opacidade (0 a 1)", "numero", "opacity", 0.3, minimo=0, maximo=1),
     Param("rotacao", "Rotação (graus)", "numero", "rotation", 45, minimo=-360, maximo=360),
     Param("tamanho", "Tamanho da fonte", "numero", "fontSize", 30, minimo=4, maximo=200),
     Param("cor", "Cor do texto", "cor", "customColor", "#808080"),
     Param("espaco_horizontal", "Espaço entre as repetições, na largura (pontos)", "inteiro", "widthSpacer", 50, minimo=0, maximo=1000),
     Param("espaco_vertical", "Espaço entre as repetições, na altura (pontos)", "inteiro", "heightSpacer", 50, minimo=0, maximo=1000,
           ajuda="Quanto maior o espaço, menos vezes o texto se repete na página. 72 pontos são 2,5 cm."),
     Param("rasterizar", "Converter páginas em imagem (dificulta remover a marca; o texto deixa de ser selecionável)", "booleano", "convertPDFToImage", False),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("watermarkType", "text"), ("alphabet", "roman")), sufixo=" (marca d'água)", grupo="Segurança",
))
_op(Operacao(
    "proteger_senha", "Proteger com senha", "Cifra o PDF (AES-256) e aplica restrições.", "nucleo-stirling", "/api/v1/security/add-password", 1, 1,
    (Param("senha", "Senha para abrir", "texto", "password", sigiloso=True, maximo=200),
     Param("senha_proprietario", "Senha de permissões", "texto", "ownerPassword", sigiloso=True, maximo=200,
           ajuda="Necessária para restringir, e diferente da senha de abrir. Quem a souber fica livre das restrições."),
     Param("impedir_impressao", "Impedir impressão", "booleano", "preventPrinting", False),
     Param("impedir_impressao_alta", "Impedir impressão em alta qualidade", "booleano", "preventPrintingFaithful", False),
     Param("impedir_copia", "Impedir cópia de conteúdo", "booleano", "preventExtractContent", False),
     Param("impedir_leitor_tela", "Impedir extração para leitor de tela", "booleano", "preventExtractForAccessibility", False,
           ajuda="Atrapalha quem depende de um programa que lê a página em voz alta. Muitos leitores de PDF ignoram esta restrição."),
     Param("impedir_edicao", "Impedir alteração", "booleano", "preventModify", False),
     Param("impedir_montagem", "Impedir inserir, girar ou excluir páginas", "booleano", "preventAssembly", False),
     Param("impedir_preenchimento", "Impedir preenchimento de formulário", "booleano", "preventFillInForm", False),
     Param("impedir_comentarios", "Impedir comentários", "booleano", "preventModifyAnnotations", False),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("keyLength", "256"),), sufixo=" (protegido)", grupo="Segurança",
))
_op(Operacao(
    "remover_senha", "Remover senha", "Remove a senha e as restrições de um PDF cuja senha você conhece.", "nucleo-stirling", "/api/v1/security/remove-password", 1, 1,
    (Param("senha", "Senha atual", "texto", "password", obrigatorio=True, sigiloso=True, maximo=200,
           ajuda="Se o PDF tem uma senha de permissões, use essa: ela tira também as restrições. Com a de abrir, elas continuam."), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (sem senha)", grupo="Segurança",
))
_op(Operacao(
    "sanitizar", "Sanitizar", "Remove JavaScript, arquivos embutidos e, se pedido, metadados e links.", "nucleo-stirling", "/api/v1/security/sanitize-pdf", 1, 1,
    (Param("remover_javascript", "Remover JavaScript", "booleano", "removeJavaScript", True),
     Param("remover_anexos", "Remover arquivos embutidos", "booleano", "removeEmbeddedFiles", True),
     Param("remover_metadados", "Remover metadados do documento", "booleano", "removeMetadata", False),
     Param("remover_xmp", "Remover metadados XMP", "booleano", "removeXMPMetadata", False),
     Param("remover_links", "Remover links", "booleano", "removeLinks", False),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("removeFonts", "false"),), sufixo=" (sanitizado)", grupo="Segurança",
))
_op(Operacao(
    "achatar", "Achatar", "Achata campos de formulário (ou a página inteira, como imagem).", "nucleo-stirling", "/api/v1/misc/flatten", 1, 1,
    (Param("somente_formularios", "Somente campos de formulário", "booleano", "flattenOnlyForms", True),
     Param("resolucao", "Resolução da imagem (DPI)", "inteiro", "renderDpi", minimo=72, maximo=500, so_com=("somente_formularios", ("false",)),
           ajuda="De 72 a 500. Vazio usa 300. Menos deixa o arquivo menor e a letra menos nítida."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (achatado)", grupo="Editar",
))
_op(Operacao(
    "reparar", "Reparar", "Tenta reconstruir um PDF danificado.", "nucleo-stirling", "/api/v1/misc/repair", 1, 1,
    (P_DESTINO, P_CONFIRMA_ASSINATURA), sufixo=" (reparado)", grupo="Otimizar",
))
_op(Operacao(
    "remover_em_branco", "Remover páginas em branco", "Detecta e remove páginas em branco.", "nucleo-stirling", "/api/v1/misc/remove-blanks", 1, 1,
    (Param("limiar", "Limiar de pixel (0 a 255)", "inteiro", "threshold", 10, minimo=0, maximo=255),
     Param("percentual_branco", "Percentual de branco para considerar vazia", "numero", "whitePercent", 99.9, minimo=50, maximo=100),
     Param("guardar_removidas", "Guardar também as páginas retiradas, em um arquivo à parte", "booleano", padrao=False,
           ajuda="Serve para conferir o que saiu antes de descartar."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (sem páginas em branco)", grupo="Organizar", descartar_no_zip=("_blankPages.pdf",), retira_paginas=True, gera_varios="guardar_removidas",
))
_op(Operacao(
    "metadados", "Editar metadados", "Altera ou apaga título, autor, assunto, palavras-chave e outros campos, ou remove todos os metadados.",
    "nucleo-stirling", "/api/v1/misc/update-metadata", 1, 1,
    (Param("titulo", "Título", "texto", "title", maximo=500), Param("autor", "Autor", "texto", "author", maximo=200),
     Param("assunto", "Assunto", "texto", "subject", maximo=500), Param("palavras_chave", "Palavras-chave", "texto", "keywords", maximo=500),
     Param("programa_origem", "Programa de origem", "texto", "creator", maximo=200, ajuda="O programa em que o documento foi escrito."),
     Param("gerador_pdf", "Gerador do PDF", "texto", "producer", maximo=200, ajuda="O programa que transformou o documento em PDF."),
     Param("campos_extras", "Outros campos (um por linha)", "texto_longo", maximo=4000,
           ajuda="Escreva “Nome: valor”, como “Processo: 0001234-56.2026.8.26.0100”. Acrescenta o campo ou troca o valor dele."),
     Param("apagar", "Apagar o valor atual de", "multiplas", opcoes=tuple((n, c[0]) for n, c in metadados.CAMPOS.items()),
           ajuda="Um campo vazio acima mantém o valor que o arquivo já tem. Para apagá-lo, marque aqui."),
     Param("remover_todos", "Remover todos os metadados", "booleano", "deleteAll", False), P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("keepOmitted", "true"),), sufixo=" (metadados)", grupo="Editar",
))
_op(Operacao(
    "converter_pdfa", "Converter para PDF/A", "Gera versão de arquivamento PDF/A.", "nucleo-stirling", "/api/v1/convert/pdf/pdfa", 1, 1,
    (Param("formato", "Formato", "opcao", "outputFormat", "pdfa-2b", (("pdfa-2b", "PDF/A-2b (recomendado)"), ("pdfa-1", "PDF/A-1b"), ("pdfa-3b", "PDF/A-3b"))),
     Param("exigir_conformidade", "Só entregar se passar na conferência do padrão", "booleano", padrao=False,
           ajuda="O resultado é conferido de qualquer forma. Marcado, o que não passar não é gravado."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (PDF-A)", grupo="Converter", timeout_s=600,
))
_op(Operacao(
    "ocr", "Reconhecer texto (OCR)", "Torna pesquisável o texto de páginas digitalizadas.", "nucleo-stirling", "/api/v1/misc/ocr-pdf", 1, 1,
    (Param("idiomas", "Idiomas", "multiplas", "languages", ["por"], (("por", "Português"), ("eng", "Inglês"), ("spa", "Espanhol")),
           so_onde=(("spa", "idioma:spa"),)),
     Param("modo", "Páginas com texto", "opcao", "ocrType", "skip-text",
           (("skip-text", "Pular páginas que já têm texto"), ("force-ocr", "Refazer tudo (rasteriza)"),
            ("Normal", "Normal: o mesmo que pular as páginas com texto"))),
     Param("limpeza", "Limpar a sujeira da digitalização", "opcao", padrao="nao",
           opcoes=(("nao", "Não"), ("leitura", "Só para ler melhor, o arquivo fica como está"), ("arquivo", "Também no arquivo entregue")),
           ajuda="Tira pontos e manchas antes da leitura. Vale só nas páginas que são lidas."),
     Param("endireitar", "Endireitar páginas tortas", "booleano", "deskew", False),
     Param("girar_paginas", "Corrigir orientação", "booleano", "rotatePages", False),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("ocrRenderType", "hocr"), ("sidecar", "false")), sufixo=" (OCR)", grupo="Converter", timeout_s=900,
))
_op(Operacao(
    "ler_ocr", "Revisar texto reconhecido (OCR)", "Lê as páginas digitalizadas e mostra a confiança de cada palavra, para você "
    "conferir sobre a imagem, corrigir o que foi mal lido e só então gravar a camada de texto pesquisável.", "pdfcraft", None, 1, 1,
    (Param("idioma", "Idioma do documento", "opcao", padrao="pt", opcoes=revisao_ocr.IDIOMAS),
     Param("paginas", "Páginas (vazio = todas)", "paginas", ajuda=f"Até {revisao_ocr.MAX_PAGINAS} páginas por revisão.")),
    saida="relatorio", altera_conteudo=False, automatizavel=False, tentativas=1, grupo="Converter", timeout_s=900, canais=("web", "api"),
    observacao="Páginas que já têm texto ficam de fora. Nada é gravado nesta etapa: a camada de texto só entra no PDF quando "
               "você aplica a revisão, e o original continua preservado.",
))
_op(Operacao(
    "aplicar_revisao_ocr", "Aplicar revisão do OCR", "Grava no PDF a camada de texto pesquisável com as suas correções. A página "
    "é lida de novo e a gravação só acontece se a nova leitura coincidir com a que você revisou.", "pdfcraft", None, 1, 1,
    (Param("leitura", "Leitura revisada", "leitura_ocr", obrigatorio=True, ajuda="Número do trabalho “Revisar texto reconhecido” desta versão."),
     Param("correcoes", "Correções", "correcoes_ocr", sigiloso=True,
           ajuda="Lista de {pagina, palavra, texto}, com a posição da palavra na leitura (a partir de 1). Texto vazio remove a palavra."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (OCR revisado)", automatizavel=False, tentativas=1, grupo="Converter", timeout_s=900, canais=("web", "api"),
    observacao="A camada de texto fica invisível, atrás da imagem: a aparência das páginas não muda.",
))
_op(Operacao(
    "tarjar_texto", "Tarjar texto", "Remove do texto os dados pessoais dos tipos marcados e os termos indicados, e cobre a área com tarja. Só encontra texto "
    "pesquisável: em página digitalizada, use o OCR antes.",
    "nucleo-stirling", "/api/v1/security/auto-redact", 1, 1,
    (Param("tipos", "Dados pessoais a tarjar", "multiplas", opcoes=dados_pessoais.OPCOES,
           ajuda="CPF, CNPJ, processo e cartão só são tarjados quando o dígito verificador confere. Telefone sem DDD, só depois de uma palavra como “telefone” ou “fone”."),
     Param("termos", "Termos a tarjar (um por linha)", "texto_longo", "listOfText", sigiloso=True, maximo=20_000,
           ajuda="Pode ficar vazio se você marcou algum tipo de dado acima."),
     Param("diferenciar_maiusculas", "Diferenciar maiúsculas de minúsculas", "booleano", "caseSensitive", False),
     Param("regex", "Interpretar como expressão regular", "booleano", "useRegex", False,
           ajuda="Um padrão por linha, como \\d{3}\\.\\d{3}\\.\\d{3}-\\d{2}. Repetições com limite, como \\d{1,20}; + e * só no fim do padrão."),
     Param("palavra_inteira", "Somente palavra inteira", "booleano", "wholeWordSearch", False),
     Param("margem", "Margem da tarja (pontos)", "numero", "customPadding", 0, minimo=0, maximo=10,
           ajuda="De 0 a 10. Aumenta o retângulo preto em volta do que foi tarjado. O texto vizinho que ele cobrir continua no arquivo, a não ser que "
                 "as páginas virem imagem."),
     Param("rasterizar", "Converter páginas em imagem após tarjar", "booleano", "convertPDFToImage", False,
           ajuda="O resultado fica só com a imagem das páginas: saem o texto pesquisável, os marcadores, o formulário, os anexos e as propriedades do arquivo."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("redactColor", "#000000"),), sufixo=" (tarjado)", grupo="Segurança", verificar_apos=True,
))


_op(Operacao(
    "dividir", "Dividir PDF", "Corta o PDF depois das páginas indicadas e cria um arquivo para cada parte. O original não muda.",
    "nucleo-stirling", "/api/v1/general/split-pages", 1, 1,
    (Param("paginas", "Cortar depois das páginas (ex.: 2,5)", "paginas", "pageNumbers", obrigatorio=True,
           ajuda="Com 2,5 num PDF de 8 páginas: partes 1–2, 3–5 e 6–8."),
     P_CONFIRMA_ASSINATURA),
    grupo="Organizar", gera_varios="sempre", retira_paginas=True,
))
_op(Operacao(
    "dividir_tamanho", "Dividir por tamanho ou quantidade", "Corta o PDF em partes que cabem no limite de um sistema, ou em um número certo de páginas ou de partes.",
    "nucleo-stirling", "/api/v1/general/split-pages", 1, 1,
    (Param("criterio", "Dividir por", "opcao", padrao="tamanho",
           opcoes=(("tamanho", "Tamanho máximo de cada parte, em MB"), ("paginas", "Número de páginas em cada parte"), ("partes", "Quantidade de partes"))),
     Param("valor", "Valor (MB, páginas ou partes)", "numero", padrao=10, obrigatorio=True, minimo=0.1, maximo=100_000,
           ajuda="1 MB conta como 1.000.000 de bytes, para caber também nos sistemas que fazem a conta mais rígida."),
     P_CONFIRMA_ASSINATURA),
    grupo="Organizar", gera_varios="sempre", timeout_s=600,
    observacao="Uma página maior que o limite vira uma parte sozinha, e o resultado avisa. Para reduzi-la, use “Comprimir”.",
))
_op(Operacao(
    "dividir_capitulos", "Dividir por capítulos", "Cria um arquivo para cada marcador do PDF, com o título dele no nome.",
    "nucleo-stirling", "/api/v1/general/split-pages", 1, 1,
    (Param("nivel", "Níveis de marcadores a considerar", "inteiro", padrao=1, minimo=1, maximo=8, ajuda="1 = só os principais; 2 inclui os que ficam dentro deles."),
     P_CONFIRMA_ASSINATURA),
    grupo="Organizar", gera_varios="sempre", timeout_s=600,
    observacao="As páginas antes do primeiro marcador ficam no arquivo “Início”.",
))
_op(Operacao(
    "dividir_qr", "Dividir por folha separadora", "Separa um lote digitalizado nas folhas com QR Code e retira essas folhas.",
    "nucleo-stirling", "/api/v1/misc/auto-split-pdf", 1, 1,
    (Param("frente_verso", "Digitalizado em frente e verso (retira também o verso da folha)", "booleano", "duplexMode", False), P_CONFIRMA_ASSINATURA),
    grupo="Organizar", gera_varios="sempre", timeout_s=1200,
))
_op(Operacao(
    "dividir_secoes", "Dividir páginas em seções", "Corta cada página em colunas e linhas: folhas abertas, duas páginas por folha, cartões.",
    "nucleo-stirling", "/api/v1/general/split-pdf-by-sections", 1, 1,
    (Param("colunas", "Colunas", "inteiro", padrao=2, minimo=1, maximo=10), Param("linhas", "Linhas", "inteiro", padrao=1, minimo=1, maximo=10),
     Param("aplicar_em", "Quais páginas dividir", "opcao", "splitMode", "SPLIT_ALL",
           (("SPLIT_ALL", "Todas"), ("SPLIT_ALL_EXCEPT_FIRST", "Todas menos a primeira"), ("SPLIT_ALL_EXCEPT_LAST", "Todas menos a última"),
            ("SPLIT_ALL_EXCEPT_FIRST_AND_LAST", "Todas menos a primeira e a última"), ("CUSTOM", "Só as que eu indicar")),
           ajuda="As páginas não escolhidas ficam inteiras, no mesmo lugar."),
     Param("paginas", "Páginas a dividir (ex.: 2,4-6)", "paginas", "pageNumbers", obrigatorio=True, so_com=("aplicar_em", ("CUSTOM",))),
     Param("separar", "Salvar cada seção em um arquivo", "booleano", padrao=False),
     Param("eliminar_fora", "Eliminar o que ficou fora de cada seção (converte em imagem)", "booleano", padrao=False,
           ajuda="Todas as páginas viram imagem, também as que ficam inteiras. O texto deixa de ser selecionável; use o OCR depois, se precisar."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("merge", "true"),), sufixo=" (seções)", grupo="Organizar", fixar_paginas=True, gera_varios="separar", timeout_s=600,
    observacao="A ordem é de cima para baixo, coluna por coluna. O corte só esconde: cada seção ainda guarda a página inteira, a não ser que "
               "você marque a opção de eliminar.",
))
_op(Operacao(
    "organizar_paginas", "Organizar páginas", "Aplica a nova ordem, as rotações e as exclusões feitas no editor de páginas.",
    "plataforma", None, 1, 1,
    (Param("plano", "Páginas na nova ordem", "plano_paginas", obrigatorio=True,
           ajuda="Lista de {pagina, rotacao}; páginas que não aparecem são removidas."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (organizado)", grupo="Organizar",
))
_op(Operacao(
    "editar_marcadores", "Editar marcadores", "Substitui os marcadores (sumário lateral) do PDF.",
    "nucleo-stirling", "/api/v1/general/edit-table-of-contents", 1, 1,
    (Param("marcadores", "Marcadores", "marcadores", "bookmarkData", obrigatorio=True), P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("replaceExisting", "true"),), sufixo=" (marcadores)", grupo="Organizar",
))
_op(Operacao(
    "tarjar_regioes", "Tarjar áreas", "Remove o conteúdo das áreas marcadas. As páginas do resultado viram imagem para que nada "
    "fique sob a tarja; a verificação de tarjas roda em seguida. Em PDF grande, só as páginas com tarja viram imagem, e "
    "marcadores, campos de formulário e anexos ficam de fora.",
    "nucleo-stirling", "/api/v1/security/redact", 1, 1,
    (Param("regioes", "Áreas a tarjar", "regioes",
           ajuda="Desenhe as áreas sobre as páginas no visualizador. Se quiser só cobrir páginas inteiras, basta indicá-las abaixo."),
     Param("paginas_inteiras", "Páginas a cobrir por inteiro", "paginas",
           ajuda="Cada página indicada fica toda preta. Números e intervalos, como 1,3-5. Também valem 8- (da 8 até o fim), pares e ímpares."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("convertPDFToImage", "true"),), sufixo=" (tarjado)", grupo="Segurança",
    verificar_apos=True, timeout_s=600,
))
# ---- layout das páginas
_LAYOUT = "Layout da página"
_FOLHAS = (("A4", "A4"), ("A3", "A3"), ("A5", "A5"), ("Letter", "Carta"), ("Legal", "Ofício (Legal)"), ("Tabloid", "Tabloide"))
_OBS_REDESENHO = ("As páginas são redesenhadas: campos preenchidos e carimbos passam a fazer parte delas. Links, marcadores, anexos e o texto dos "
                  "comentários ficam só no original, que é preservado.")
_op(Operacao(
    "recortar", "Recortar", "Mostra só a área desenhada na página, ou corta as bordas na medida. Vale para todas as páginas escolhidas.",
    "plataforma", None, 1, 1,
    (Param("como", "Como recortar", "opcao", padrao="area", opcoes=(("area", "Desenhando na página"), ("medidas", "Por medidas"))),
     Param("area", "Área a manter (desenhe na página)", "regioes", obrigatorio=True, maximo=1, so_com=("como", ("area",))),
     *(Param(f"cortar_{lado}", f"Cortar {texto} (mm)", "numero", padrao=0, minimo=0, maximo=1000, so_com=("como", ("medidas",)))
       for lado, texto in (("cima", "em cima"), ("baixo", "embaixo"), ("esquerda", "à esquerda"), ("direita", "à direita"))),
     Param("paginas", "Páginas", "paginas", padrao="all"),
     Param("eliminar_fora", "Eliminar o que ficou fora (converte todas as páginas em imagem)", "booleano", padrao=False,
           ajuda="O texto deixa de ser selecionável; use o OCR depois, se precisar."), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (recortado)", grupo=_LAYOUT, timeout_s=600,
    observacao="O recorte só esconde: o que ficou fora continua no arquivo, a não ser que você marque a opção de eliminar. "
               "Para trechos sigilosos, use “Tarjar áreas”.",
))
_op(Operacao(
    "remover_margens", "Remover margens em branco", "Ajusta o quadro de cada página ao conteúdo. O que fica fora é escondido, não apagado.", "nucleo-stirling", "/api/v1/general/crop", 1, 1,
    (Param("folga", "Margem a manter (mm)", "numero", padrao=5, minimo=0, maximo=100),
     Param("paginas", "Páginas", "paginas", padrao="all"), P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("autoCrop", "true"),), sufixo=" (sem margens)", grupo=_LAYOUT,
    observacao="Links, campos e rotação são preservados. Manchas de digitalização contam como conteúdo.",
))
_op(Operacao(
    "redimensionar_paginas", "Mudar tamanho da página", "Põe todas as páginas no tamanho escolhido, sem distorcer o conteúdo.",
    "nucleo-stirling", "/api/v1/general/scale-pages", 1, 1,
    (Param("tamanho", "Tamanho", "opcao", "pageSize", "A4",
           (("A4", "A4"), ("A3", "A3"), ("A5", "A5"), ("A6", "A6"), ("A2", "A2"), ("A1", "A1"), ("A0", "A0"), ("LETTER", "Carta"),
            ("LEGAL", "Ofício (Legal)"), ("KEEP", "Manter o tamanho atual"), ("CUSTOM", "Personalizado"))),
     Param("orientacao", "Orientação", "opcao", padrao="auto",
           opcoes=(("auto", "Acompanhar cada página"), ("PORTRAIT", "Em pé"), ("LANDSCAPE", "Deitada"))),
     Param("largura", "Largura (mm)", "numero", "customWidth", minimo=10, maximo=5000, so_com=("tamanho", ("CUSTOM",))),
     Param("altura", "Altura (mm)", "numero", "customHeight", minimo=10, maximo=5000, so_com=("tamanho", ("CUSTOM",))),
     Param("escala", "Tamanho do conteúdo (%)", "numero", padrao=100, minimo=10, maximo=200,
           ajuda="Menos de 100% abre margem em volta, por exemplo para carimbos."), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (redimensionado)", grupo=_LAYOUT, observacao=_OBS_REDESENHO, fixar_paginas=True,
))
_op(Operacao(
    "varias_por_folha", "Várias páginas por folha", "Junta 2, 4, 9 ou 16 páginas, ou a grade que você escolher, em cada folha A4.", "nucleo-stirling",
    "/api/v1/general/multi-page-layout", 1, 1,
    (Param("por_folha", "Páginas por folha", "opcao", "pagesPerSheet", "2",
           (("2", "2"), ("4", "4"), ("9", "9"), ("16", "16"), ("personalizado", "Outra (linhas x colunas)"))),
     Param("linhas", "Linhas", "inteiro", "rows", 3, minimo=1, maximo=10, so_com=("por_folha", ("personalizado",))),
     Param("colunas", "Colunas", "inteiro", "cols", 2, minimo=1, maximo=10, so_com=("por_folha", ("personalizado",))),
     Param("orientacao", "Orientação da folha", "opcao", padrao="auto",
           opcoes=(("auto", "Automática"), ("PORTRAIT", "Em pé"), ("LANDSCAPE", "Deitada"))),
     Param("ordem", "Ordem", "opcao", "arrangement", "BY_ROWS", (("BY_ROWS", "Por linhas"), ("BY_COLUMNS", "Por colunas"))),
     Param("borda", "Desenhar borda em cada página", "booleano", "addBorder", False),
     Param("espaco", "Espaço entre as páginas (pontos)", "inteiro", "innerMargin", 0, minimo=0, maximo=72),
     Param("margem_folha", "Margem da folha (mm)", "numero", padrao=0, minimo=0, maximo=30), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (várias por folha)", grupo=_LAYOUT, observacao=_OBS_REDESENHO, fixar_paginas=True,
))
_op(Operacao(
    "livreto", "Livreto", "Reordena as páginas, duas por folha, para imprimir frente e verso, dobrar e grampear.", "nucleo-stirling",
    "/api/v1/general/booklet-imposition", 1, 1,
    (Param("lombada", "Lombada", "opcao", "spineLocation", "LEFT", (("LEFT", "À esquerda"), ("RIGHT", "À direita"))),
     Param("impressora", "Impressora", "opcao", "duplexPass", "BOTH",
           (("BOTH", "Frente e verso"), ("FIRST", "Só frentes"), ("SECOND", "Só versos")),
           ajuda="Para imprimir um lado de cada vez: gere as frentes e imprima; recoloque a pilha na bandeja virando as folhas como "
                 "páginas de um livro, sem ficar de cabeça para baixo; gere os versos a partir do mesmo arquivo e imprima. Teste antes "
                 "com uma folha."),
     Param("girar_versos", "Girar os versos", "booleano", None, False, so_com=("impressora", ("BOTH",)),
           ajuda="Na impressora, escolha frente e verso virando pela borda curta. Se os versos saírem de cabeça para baixo, marque aqui."),
     Param("borda", "Desenhar borda em cada página", "booleano", "addBorder", False),
     Param("margem_dobra", "Margem na dobra (pontos)", "inteiro", "gutterSize", 0, minimo=0, maximo=144),
     dataclasses.replace(P_DESTINO, so_com=("impressora", ("BOTH",))), P_CONFIRMA_ASSINATURA),   # um lado só sai sempre em arquivo novo
    fixos=(("pagesPerSheet", "2"), ("doubleSided", "true")), sufixo=" (livreto)", grupo=_LAYOUT,
    observacao=_OBS_REDESENHO, fixar_paginas=True,
))
_op(Operacao(
    "pagina_unica", "Página única", "Emenda todas as páginas em uma só, contínua, para leitura na tela.", "nucleo-stirling",
    "/api/v1/general/pdf-to-single-page", 1, 1, (P_DESTINO, P_CONFIRMA_ASSINATURA), sufixo=" (página única)", grupo=_LAYOUT,
    observacao=_OBS_REDESENHO + " Limite: cerca de 17 páginas A4.", fixar_paginas=True,
))
_op(Operacao(
    "poster", "Pôster", "Divide cada página em várias folhas, para imprimir em tamanho grande e montar.", "nucleo-stirling",
    "/api/v1/general/split-for-poster-print", 1, 1,
    (Param("folha", "Tamanho de cada folha", "opcao", "pageSize", "A4", _FOLHAS),
     Param("colunas", "Colunas", "inteiro", "xFactor", 2, minimo=1, maximo=10), Param("linhas", "Linhas", "inteiro", "yFactor", 2, minimo=1, maximo=10),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (pôster)", grupo=_LAYOUT, observacao=_OBS_REDESENHO, fixar_paginas=True,
))
_op(Operacao(
    "sobrepor", "Sobrepor PDF", "Junta o segundo arquivo (papel timbrado, carimbo, modelo) às páginas do primeiro, atrás ou na frente do conteúdo, em um novo arquivo.",
    "nucleo-stirling", "/api/v1/general/overlay-pdfs", 2, 2,
    (Param("camada", "Posição", "opcao", padrao="fundo", opcoes=(("fundo", "Atrás do conteúdo"), ("frente", "Na frente do conteúdo"))),
     Param("repetir", "Repetir em todas as páginas", "booleano", padrao=True), P_CONFIRMA_ASSINATURA),
    fixos=(("overlayMode", "SequentialOverlay"),), sufixo=" (sobreposto)", grupo=_LAYOUT,
    observacao="Páginas digitalizadas são opacas e cobrem o que fica atrás; nesse caso, escolha “Na frente do conteúdo”.",
))
_op(Operacao(
    "endireitar_paginas", "Endireitar páginas", "Detecta páginas de lado ou de cabeça para baixo e as gira.", "nucleo-stirling",
    "/api/v1/misc/auto-rotate-pdf", 1, 1, (P_DESTINO, P_CONFIRMA_ASSINATURA), sufixo=" (endireitado)", grupo="Organizar", timeout_s=600,
))
# ---- formulários
_FORM = "Formulários"
_op(Operacao(
    "preencher_formulario", "Preencher formulário", "Preenche os campos do PDF e confere cada valor gravado.", "nucleo-stirling",
    "/api/v1/form/fill", 1, 1,
    (Param("valores", "Campos do formulário", "campos_valores", obrigatorio=True, sigiloso=True),
     Param("achatar", "Fixar os valores na página (os campos deixam de ser editáveis)", "booleano", padrao=False), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (preenchido)", grupo=_FORM, automatizavel=False,
))
_op(Operacao(
    "criar_campos", "Criar campos", "Acrescenta campos de preencher nas áreas desenhadas na página.", "nucleo-stirling", "/api/v1/form/add-fields", 1, 1,
    (Param("campos", "Campos (desenhe na página)", "campos_novos", obrigatorio=True), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (formulário)", grupo=_FORM, automatizavel=False,
))
_op(Operacao(
    "editar_campos", "Editar campos", "Renomeia, bloqueia, torna obrigatório ou exclui campos do formulário.", "nucleo-stirling",
    "/api/v1/form/edit-fields", 1, 1,
    (Param("alteracoes", "Alterações", "campos_alteracoes", obrigatorio=True), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (campos)", grupo=_FORM, automatizavel=False,
))
_op(Operacao(
    "desbloquear_formulario", "Desbloquear formulário", "Libera para edição os campos marcados como somente leitura.", "nucleo-stirling",
    "/api/v1/misc/unlock-pdf-forms", 1, 1, (P_DESTINO, P_CONFIRMA_ASSINATURA), sufixo=" (desbloqueado)", grupo=_FORM,
))
_op(Operacao(
    "exportar_formulario", "Exportar respostas", "Salva os campos e os valores em uma planilha.", "nucleo-stirling", "/api/v1/form/extract-xlsx", 1, 1,
    (Param("formato", "Formato", "opcao", padrao="xlsx", opcoes=(("xlsx", "Excel (XLSX)"), ("csv", "CSV"))),),
    saida="arquivo", sufixo=" (respostas)", altera_conteudo=False, grupo=_FORM,
))
# ---- anexos e portfólio
_ANEXOS = "Anexos"
_op(Operacao(
    "adicionar_anexos", "Anexar arquivos", "Guarda arquivos de qualquer tipo dentro do PDF, como os anexos de um e-mail. Eles não viram páginas.", "nucleo-stirling",
    "/api/v1/misc/add-attachments", 1, 1,
    (Param("arquivos", "Arquivos a anexar", "arquivos", obrigatorio=True, sigiloso=True, ajuda="Até 20 arquivos, somando 15 MB."),
     Param("pdfa", "Gravar como PDF/A-3b, mantendo os anexos", "booleano", padrao=False,
           ajuda="O resultado é conferido. Se não passar no padrão, nada é gravado."),
     P_DESTINO, P_CONFIRMA_ASSINATURA), sufixo=" (com anexos)", grupo=_ANEXOS, automatizavel=False,
))
_op(Operacao(
    "renomear_anexo", "Renomear anexo", "Muda o nome de um arquivo anexado ao PDF.", "nucleo-stirling", "/api/v1/misc/rename-attachment", 1, 1,
    (Param("anexo", "Anexo", "anexo", obrigatorio=True, minimo=1, maximo=1000, ajuda="Número do anexo na lista do PDF."),
     Param("novo_nome", "Novo nome", "nome_arquivo", obrigatorio=True), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (anexos)", grupo=_ANEXOS, automatizavel=False,
))
_op(Operacao(
    "excluir_anexos", "Excluir anexos", "Remove do PDF os arquivos anexados escolhidos.", "nucleo-stirling", "/api/v1/misc/delete-attachment", 1, 1,
    (Param("anexos", "Anexos a excluir", "anexos", obrigatorio=True, ajuda="Números dos anexos na lista do PDF."),
     P_DESTINO, P_CONFIRMA_ASSINATURA), sufixo=" (anexos)", grupo=_ANEXOS, automatizavel=False,
))
_op(Operacao(
    "extrair_anexos", "Extrair anexos", "Baixa em um ZIP todos os arquivos anexados ao PDF.", "nucleo-stirling", "/api/v1/misc/extract-attachments",
    1, 1, (), saida="arquivo", sufixo=" (anexos)", altera_conteudo=False, grupo=_ANEXOS,
))
_op(Operacao(
    "criar_portfolio", "Criar portfólio", "Reúne vários PDFs em um só arquivo, com capa, sem alterar nenhum deles.", "nucleo-stirling",
    "/api/v1/misc/create-portfolio", 1, 50, (Param("titulo", "Título da capa", "texto", padrao="Portfólio", maximo=100),
     Param("outros_arquivos", "Outros arquivos do computador", "arquivos", sigiloso=True,
           ajuda="Opcional: planilhas, áudios, imagens ou outros, até 20 arquivos somando 15 MB. Vão anexados junto dos PDFs.")),
    sufixo=" (portfólio)", altera_conteudo=False, grupo=_ANEXOS,
))
_op(Operacao(
    "achatar_portfolio", "Desfazer portfólio", "Transforma o portfólio em PDF comum; os documentos continuam como anexos.", "nucleo-stirling",
    "/api/v1/misc/flatten-portfolio", 1, 1, (P_DESTINO, P_CONFIRMA_ASSINATURA), sufixo=" (PDF comum)", grupo=_ANEXOS, automatizavel=False,
))
_op(Operacao(
    "comparar", "Comparar PDFs", "Compara dois PDFs página a página e mostra o que mudou: só o texto, ou a aparência das páginas, com carimbos, assinaturas e imagens.",
    "plataforma", None, 2, 2,
    (Param("modo", "O que comparar", "opcao", None, "texto", (("texto", "Só o texto"), ("aparencia", "A aparência das páginas")),
           ajuda="A aparência mostra carimbo, assinatura, imagem e mudança em página digitalizada. Mudança só de cor pode não aparecer."),),
    saida="comparacao", altera_conteudo=False, grupo="Revisão",
))
_op(Operacao(
    "validar_assinaturas", "Validar assinaturas", "Confere cada assinatura digital do PDF: se está íntegra, se o certificado é da "
    "ICP-Brasil, se valia na data e se foi revogado. É uma conferência técnica; o resultado oficial é o do VALIDAR, do ITI.",
    "nucleo-stirling", "/api/v1/security/validate-signature", 1, 1,
    (Param("mostrar_cpf", "Mostrar o CPF inteiro de quem assinou", "booleano", padrao=False, ajuda="Sem marcar, o relatório mostra só parte do CPF."),), saida="relatorio", altera_conteudo=False,
    grupo="Assinatura",
))

# ------------------------------------------------------------------------------ imagem e cor (PDF-30)
AVISO_RASTER = ("O resultado é só imagem: o texto deixa de ser selecionável e pesquisável e o arquivo fica maior. "
                "O original é preservado.")
_AJUDA_IMAGEM = "PNG ou JPEG, até 512 KB e 2000 × 2000 pixels. A imagem não fica guardada depois do trabalho."

_op(Operacao(
    "remover_imagens", "Remover imagens", "Tira as imagens das páginas e mantém o texto e os desenhos.",
    "nucleo-stirling", "/api/v1/general/remove-image-pdf", 1, 1, (P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (sem imagens)", grupo="Editar",
    observacao="Em páginas digitalizadas, a página inteira é uma imagem e fica em branco; a conferência aponta quais.",
))
_op(Operacao(
    "extrair_imagens", "Extrair imagens", "Salva as imagens do PDF num arquivo ZIP, uma por arquivo, com a página no nome.",
    "nucleo-stirling", "/api/v1/misc/extract-images", 1, 1,
    (Param("formato", "Formato das imagens", "opcao", "format", "png", (("png", "PNG (sem perda)"), ("jpeg", "JPEG (menor)"))),),
    saida="arquivo", altera_conteudo=False, sufixo=" (imagens)", grupo="Converter",
    observacao="Imagens repetidas saem uma vez só. Imagens dentro de desenhos agrupados não são extraídas.",
))
_op(Operacao(
    "separar_fotos", "Separar fotos digitalizadas", "Encontra fotos, recibos ou documentos digitalizados juntos numa mesma "
    "página e salva cada um como uma imagem, já endireitada.",
    "nucleo-stirling", "/api/v1/misc/extract-image-scans", 1, 1,
    (Param("area_minima", "Área mínima de cada foto (pixels, a 300 DPI)", "inteiro", "minArea", 10000, minimo=1000, maximo=10_000_000,
           ajuda="Aumente para ignorar manchas e pedaços pequenos."),
     Param("tolerancia", "Tolerância do fundo", "inteiro", "tolerance", 30, minimo=1, maximo=255,
           ajuda="Quanto a cor do fundo pode variar sem ser tomada por parte de uma foto."),
     Param("contorno_minimo", "Ignorar contornos menores que (pixels, a 300 DPI)", "inteiro", "minContourArea", 500, minimo=0, maximo=10_000_000,
           ajuda="Manchas e riscos abaixo desse tamanho são descartados. Aumente se vierem pedaços soltos."),
     Param("borda", "Aparar de cada lado (pixels)", "inteiro", "borderSize", 1, minimo=0, maximo=100,
           ajuda="Tira a beirada de cada foto, para sumir com sombra ou resto do fundo.")),
    saida="arquivo", altera_conteudo=False, sufixo=" (fotos)", grupo="Converter", timeout_s=600,
))
_op(Operacao(
    "adicionar_imagem", "Adicionar imagem", "Coloca uma imagem (logotipo, selo, carimbo digitalizado) nas páginas escolhidas, "
    "no tamanho que você definir.",
    "nucleo-stirling", "/api/v1/misc/add-stamp", 1, 1,
    (Param("imagem", "Imagem", "imagem", None, obrigatorio=True, sigiloso=True, ajuda=_AJUDA_IMAGEM),
     Param("paginas", "Páginas", "paginas", None, "all"),
     Param("posicao", "Posição", "opcao", None, "inferior_direito", POSICOES_GRADE + (("personalizada", "Coordenadas abaixo"),)),
     Param("x", "Distância da borda esquerda (pt)", "numero", None, minimo=0, maximo=20_000,
           ajuda="Usada com a posição “Coordenadas abaixo”; 72 pt = 2,54 cm. Conta da borda da página como ela aparece na tela e, com a "
                 "imagem girada, do espaço que ela ocupa."),
     Param("y", "Distância da borda inferior (pt)", "numero", None, minimo=0, maximo=20_000),
     Param("altura", "Altura da imagem (pt)", "numero", None, 72, minimo=5, maximo=2000, ajuda="A largura acompanha a proporção da imagem."),
     Param("rotacao", "Rotação (graus)", "numero", None, 0, minimo=-180, maximo=180, ajuda="Número positivo gira no sentido anti-horário."),
     Param("opacidade", "Opacidade (0 a 1)", "numero", "opacity", 1, minimo=0.05, maximo=1),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("stampType", "image"), ("customMargin", "medium")), sufixo=" (com imagem)", grupo="Editar",
))
_op(Operacao(
    "carimbo_texto", "Carimbo de texto", "Escreve um texto (recebido, protocolo, cópia, confidencial) nas páginas escolhidas.",
    "nucleo-stirling", "/api/v1/misc/add-stamp", 1, 1,
    (Param("texto", "Texto do carimbo", "texto_longo", "stampText", obrigatorio=True, maximo=300,
           modelos=("Recebido em {data} às {hora}", "Protocolado em {data}", "Cópia", "Confidencial", "Minuta de {data}", "Fls. {pagina}"),
           ajuda="Cada linha vira uma linha do carimbo. {data}, {hora} (de Brasília), {pagina}, {total} e {arquivo} são preenchidos "
                 "na hora; o resto sai como escrito."),
     Param("paginas", "Páginas", "paginas", None, "all"),
     Param("posicao", "Posição", "opcao", "position", "3",
           tuple((str(i), r) for i, (_, r) in enumerate(POSICOES_GRADE, 1)) + (("personalizada", "Onde eu marcar (x e y)"),)),
     Param("x", "Distância da borda esquerda (pt)", "numero", None, minimo=0, maximo=20_000, so_com=("posicao", ("personalizada",)),
           ajuda="Até o canto inferior esquerdo do texto; 72 pt = 2,54 cm. Conta da borda da página como ela aparece na tela."),
     Param("y", "Distância da borda inferior (pt)", "numero", None, minimo=0, maximo=20_000, so_com=("posicao", ("personalizada",))),
     Param("tamanho", "Tamanho da fonte", "numero", "fontSize", 24, minimo=4, maximo=200),
     Param("cor", "Cor", "cor", "customColor", "#b00000"),
     Param("opacidade", "Opacidade (0 a 1)", "numero", "opacity", 0.8, minimo=0.05, maximo=1),
     Param("rotacao", "Rotação (graus)", "numero", "rotation", 0, minimo=-360, maximo=360),
     Param("margem", "Distância da borda", "opcao", "customMargin", "medium", _MARGENS, so_com=("posicao", tuple("123456789"))),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("stampType", "text"), ("alphabet", "roman")), sufixo=" (carimbo)", grupo="Editar",
))
_op(Operacao(
    "carimbo_qr", "Carimbar QR Code", "Desenha um QR Code nas páginas escolhidas, com o endereço ou o texto que você informar.",
    "nucleo-stirling", "/api/v1/misc/add-stamp", 1, 1,
    (Param("conteudo", "Conteúdo do QR Code", "texto", "stampText", obrigatorio=True, maximo=500,
           ajuda="Um endereço de site, um número de protocolo ou outro texto curto, até 500 letras. Quem apontar a câmera lê isso."),
     Param("tamanho", "Lado do código (pt)", "numero", "fontSize", 100, minimo=40, maximo=600, ajuda="100 pt = 3,5 cm."),
     Param("paginas", "Páginas", "paginas", None, "all"),
     Param("posicao", "Posição", "opcao", "position", "inferior_direito", POSICOES_GRADE, no_nucleo=tuple((n, str(i)) for n, i in GRADE.items())),
     Param("margem", "Distância da borda", "opcao", "customMargin", "medium", _MARGENS),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("stampType", "qr"), ("opacity", "1")), sufixo=" (QR Code)", grupo="Editar",   # sem a opacidade o núcleo usa 0,5
))
_op(Operacao(
    "marca_dagua_imagem", "Marca d'água com imagem", "Repete uma imagem (logotipo, “minuta”) em todas as páginas, como marca d'água.",
    "nucleo-stirling", "/api/v1/security/add-watermark", 1, 1,
    (Param("imagem", "Imagem", "imagem", None, obrigatorio=True, sigiloso=True, ajuda=_AJUDA_IMAGEM),
     Param("altura", "Altura de cada repetição (pt)", "numero", "fontSize", 60, minimo=5, maximo=1000),
     Param("espacamento", "Espaço entre as repetições (pt)", "numero", None, 50, minimo=0, maximo=1000),
     Param("opacidade", "Opacidade (0 a 1)", "numero", "opacity", 0.3, minimo=0.02, maximo=1),
     Param("rotacao", "Rotação (graus)", "numero", "rotation", 45, minimo=-360, maximo=360),
     Param("rasterizar", "Converter páginas em imagem (dificulta remover a marca; o texto deixa de ser selecionável)", "booleano",
           "convertPDFToImage", False),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("watermarkType", "image"),), sufixo=" (marca d'água)", grupo="Segurança",
))
_op(Operacao(
    "cores", "Substituir e inverter cores", "Troca as cores do texto e do fundo (alto contraste ou cores escolhidas) ou inverte "
    "todas as cores das páginas.",
    "nucleo-stirling", "/api/v1/misc/replace-invert-pdf", 1, 1,
    (Param("modo", "O que fazer", "opcao", None, "alto_contraste",
           (("alto_contraste", "Alto contraste"), ("personalizado", "Cores escolhidas para o texto e o fundo"),
            ("inverter_tudo", "Inverter todas as cores (a página vira imagem)"), ("cmyk", "Converter para CMYK (gráfica)"))),
     Param("combinacao", "Combinação de alto contraste", "opcao", None, "branco_no_preto",
           (("branco_no_preto", "Texto branco no fundo preto"), ("preto_no_branco", "Texto preto no fundo branco"),
            ("amarelo_no_preto", "Texto amarelo no fundo preto"), ("verde_no_preto", "Texto verde no fundo preto")), so_com=("modo", ("alto_contraste",))),
     Param("cor_texto", "Cor do texto", "cor", "textColor", "#000000", so_com=("modo", ("personalizado",))),
     Param("cor_fundo", "Cor do fundo", "cor", "backGroundColor", "#ffffff", so_com=("modo", ("personalizado",))),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (cores)", grupo="Editar",
    observacao="“Inverter todas as cores” transforma cada página em imagem: o texto deixa de ser selecionável e pesquisável. "
               "Nos outros modos o texto continua pesquisável. CMYK é o padrão das gráficas: na tela as cores podem mudar um pouco.",
))
_op(Operacao(
    "ajustar_imagem", "Clarear ou escurecer digitalização", "Melhora a leitura de páginas digitalizadas: escurece a letra fraca, limpa o papel "
    "cinza ou amarelado, ou muda o brilho e o contraste.", "plataforma", None, 1, 1,
    (Param("ajuste", "O que fazer", "opcao", None, "escurecer",
           (("escurecer", "Escurecer a letra fraca"), ("clarear", "Clarear o papel cinza ou amarelado"), ("valores", "Escolher o brilho e o contraste"))),
     Param("brilho", "Brilho", "inteiro", None, 0, minimo=-100, maximo=100, so_com=("ajuste", ("valores",)), ajuda="De -100 (mais escuro) a 100 (mais claro)."),
     Param("contraste", "Contraste", "inteiro", None, 0, minimo=-100, maximo=100, so_com=("ajuste", ("valores",)), ajuda="De -100 (menos) a 100 (mais)."),
     Param("paginas", "Páginas", "paginas", padrao="all"), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (tons ajustados)", grupo="Editar", timeout_s=600,
    observacao="Só muda página em que a imagem ocupa a maior parte da folha. O texto pesquisável continua igual.",
))
_op(Operacao(
    "efeito_digitalizacao", "Efeito de digitalização", "Dá ao PDF a aparência de documento passado no scanner (leve inclinação, "
    "ruído e tons de cinza).",
    "nucleo-stirling", "/api/v1/misc/scanner-effect", 1, 1,
    (Param("qualidade", "Qualidade", "opcao", None, "alta", (("alta", "Alta"), ("media", "Média"), ("baixa", "Baixa"))),
     Param("rotacao", "Inclinação", "opcao", None, "leve", (("nenhuma", "Nenhuma"), ("leve", "Leve"), ("moderada", "Moderada"),
                                                           ("forte", "Forte"))),
     Param("cores", "Cores", "opcao", None, "cinza", (("cinza", "Tons de cinza"), ("colorido", "Colorido"))),
     Param("amarelado", "Papel amarelado", "booleano", "yellowish", False),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (digitalizado)", grupo="Editar", timeout_s=600, observacao=AVISO_RASTER,
))

# ------------------------------------------------------------------------------ inspeção (PDF-31)
_op(Operacao(
    "informacoes_pdf", "Propriedades do PDF", "Mostra metadados, permissões, proteção, campos, anexos, scripts, camadas, "
    "fontes e o tamanho de cada página.",
    "nucleo-stirling", "/api/v1/security/get-info-on-pdf", 1, 1, (), saida="relatorio", altera_conteudo=False, grupo="Revisão",
))
_op(Operacao(
    "verificar_pdfa", "Verificar PDF/A", "Confere se o PDF segue o padrão de arquivamento PDF/A que declara e lista as falhas.",
    "nucleo-stirling", "/api/v1/security/verify-pdf", 1, 1, (), saida="relatorio", altera_conteudo=False, grupo="Revisão",
    timeout_s=300, observacao="Conformidade técnica de formato; não garante a aceitação por um tribunal específico.",
))
_op(Operacao(
    "javascript_pdf", "Mostrar JavaScript", "Lista os scripts guardados no PDF (ao abrir, em links, campos e páginas) e mostra "
    "o código de cada um.",
    "nucleo-stirling", "/api/v1/misc/show-javascript", 1, 1, (), saida="relatorio", altera_conteudo=False, grupo="Segurança",
    observacao="O código é mostrado como texto e não é executado aqui.",
))
_op(Operacao(
    "executar_javascript", "Executar JavaScript", "Roda o código guardado no PDF (o de abertura e o cálculo dos campos e, se quiser, o de um "
    "botão), num serviço isolado e sem rede, e mostra o que ele fez e o que tentou fazer.",
    "pdfcraft", None, 1, 1,
    (Param("botao", "Acionar o botão (opcional)", "texto", padrao="", maximo=200, sigiloso=True,
           ajuda="Nome do botão do formulário, como aparece em “Mostrar JavaScript”. Vazio: só a abertura e o cálculo dos campos."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (calculado)", grupo="Segurança", automatizavel=False, tentativas=1, timeout_s=300, canais=("web",), risco="javascript_pdf",
    observacao="Recusada por padrão: antes de rodar, você lê os riscos e declara que os aceita, a cada arquivo. Só os campos do formulário podem "
               "mudar; se o código mexer em outra coisa, o resultado é descartado.",
))
_op(Operacao(
    "informacao_oculta", "Procurar informação oculta", "Conta o que fica escondido no PDF (metadados, anexos, comentários, texto "
    "invisível, camadas ocultas, scripts, dados de outros programas) e lista as versões anteriores guardadas dentro do arquivo.",
    "pdfcraft", None, 1, 1, (), saida="relatorio", altera_conteudo=False, grupo="Segurança", timeout_s=300,
    observacao="Só contagens: nada do conteúdo escondido aparece no relatório.",
))
_op(Operacao(
    "verificar_prompts_citacoes", "Verificar prompts, jurisprudência e leis", "Procura comandos (prompts) escondidos para inteligência artificial e confere "
    "as súmulas, os temas, os processos e as leis citados, num PDF, num Word ou num texto colado.",
    "plataforma", None, 0, 1,
    (Param("origem", "O que verificar", "opcao", padrao="acervo",
           opcoes=(("acervo", "Meus arquivos"), ("arquivo", "Do computador"), ("texto", "Texto colado"))),
     Param("arquivo", "Arquivo do computador", "arquivo_avulso", sigiloso=True, so_com=("origem", ("arquivo",)),
           ajuda="Word (.docx), PDF, HTML, Markdown, JSON ou texto, até 15 MB. O arquivo não fica guardado. O relatório fica, com trechos dele "
                 "ou, se houver texto escondido, com o texto inteiro."),
     Param("texto", "Texto colado", "texto_longo", sigiloso=True, maximo=500_000, so_com=("origem", ("texto",)),
           ajuda="Até 500 mil letras. O texto não fica guardado. O relatório fica, com trechos dele ou, se houver letras escondidas, com o texto inteiro."),
     Param("comandos", "Procurar comandos para IA, escondidos ou não", "booleano", padrao=True),
     Param("citacoes", "Conferir jurisprudência e leis citadas", "booleano", padrao=True,
           ajuda="Aponta também o que falta revisar: sobra de ferramenta de IA, campo de modelo sem preencher e data que não existe."),
     Param("processos", "Consultar também os números de processo nos tribunais", "booleano", padrao=False,
           ajuda="O número de cada processo citado sai do servidor para o site oficial. Pode ser o do seu cliente. Só funciona com a consulta à internet ligada.")),
    saida="relatorio", altera_conteudo=False, grupo="Revisão", timeout_s=900,
    observacao="Conferência técnica: não afirma que houve fraude nem que o documento é seguro.",
))
_op(Operacao(
    "remover_informacao_oculta", "Remover informação oculta", "Apaga as categorias escolhidas e regrava o arquivo inteiro, sem as "
    "versões anteriores guardadas dentro dele.", "pdfcraft", None, 1, 1,
    (Param("categorias", "O que remover", "multiplas", padrao=list(oculto.PADRAO_REMOVER), opcoes=oculto.CATEGORIAS,
           ajuda="O texto invisível inclui a camada de texto do OCR: removê-lo tira a pesquisa de páginas digitalizadas."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (sem informação oculta)", grupo="Segurança", timeout_s=300,
    observacao="As versões anteriores guardadas dentro do arquivo também somem. O original continua preservado no AutosPDF.",
))
_op(Operacao(
    "remover_anotacoes", "Remover comentários e marcações", "Apaga notas, destaques, carimbos e desenhos deixados como comentário, e regrava o "
    "arquivo inteiro.", "pdfcraft", None, 1, 1,
    (P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (sem comentários)", grupo="Segurança", timeout_s=300,
    observacao="Links e campos de formulário ficam. As versões anteriores guardadas dentro do arquivo também somem. O original continua preservado.",
))
_op(Operacao(
    "recuperar_revisao", "Recuperar versão anterior do arquivo", "Extrai uma das versões salvas dentro do próprio PDF (cada "
    "atualização incremental é uma), como ela era na época, para um arquivo novo.", "pdfcraft", None, 1, 1,
    (Param("revisao", "Número da versão", "inteiro", obrigatorio=True, minimo=1, maximo=10_000,
           ajuda="1 é a mais antiga. “Procurar informação oculta” mostra quantas há."),
     Param("destino", "Onde salvar o resultado", "opcao", padrao="novo_documento", opcoes=(("novo_documento", "Novo arquivo em Meus arquivos"),))),
    sufixo=" (versão anterior)", altera_conteudo=False, grupo="Revisão", timeout_s=300,
    observacao="O resultado é o começo exato do arquivo atual, até o fim daquela versão; nada é refeito.",
))
_op(Operacao(
    "verificar_acessibilidade", "Verificar acessibilidade", "Confere 32 regras de acessibilidade (estrutura, idioma, título, texto "
    "alternativo, tabelas, listas, formulários) e mostra o que foi reprovado e onde.", "pdfcraft", None, 1, 1, (),
    saida="relatorio", altera_conteudo=False, grupo="Revisão", timeout_s=300,
    observacao="Verificação automática: algumas regras só uma pessoa confere. Não declara conformidade com PDF/UA.",
))
_op(Operacao(
    "corrigir_acessibilidade", "Corrigir acessibilidade", "Aplica as correções automáticas: título mostrado na janela, idioma "
    "principal, ordem de tabulação e, em PDF só com texto, a marcação de títulos e parágrafos.", "pdfcraft", None, 1, 1,
    (Param("titulo", "Título do documento", "texto", obrigatorio=True, maximo=500),
     Param("idioma", "Idioma principal", "opcao", padrao="pt-BR", opcoes=acessibilidade.IDIOMAS),
     Param("ordem_tabulacao", "Tabulação na ordem da estrutura", "booleano", padrao=True),
     Param("marcar_texto", "Marcar títulos e parágrafos (só PDF só com texto e ainda sem marcação)", "booleano", padrao=True),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (acessível)", grupo="Revisão", timeout_s=300,
    observacao="A marcação automática é recusada em PDF com imagens, desenhos, anotações ou formulários; as outras correções "
               "seguem. Confira depois com “Verificar acessibilidade”.",
))
_op(Operacao(
    "incorporar_fontes", "Incorporar fontes", "Inclui no arquivo as fontes que faltam, para o texto aparecer igual em qualquer "
    "computador.",
    "nucleo-stirling", "/api/v1/misc/embed-fonts", 1, 1, (P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (fontes incorporadas)", grupo="Otimizar",
    observacao="Usa fontes equivalentes instaladas no servidor quando a original não está disponível; a aparência pode mudar levemente.",
))
_op(Operacao(
    "remover_assinatura_digital", "Remover assinatura digital", "Tira as assinaturas digitais do PDF e mantém o conteúdo das páginas.",
    "nucleo-stirling", "/api/v1/security/remove-cert-sign", 1, 1,
    (P_DESTINO, Param("confirmar_alteracao_assinado", "Confirmo a remoção da assinatura digital", "booleano", padrao=False,
                      ajuda="O resultado deixa de ser assinado. O original assinado é preservado.")),
    sufixo=" (sem assinatura)", grupo="Assinatura", canais=("web", "api"),  # a confirmação tem de vir de uma pessoa, não de um agente
    observacao="O resultado deixa de ter assinatura digital e de comprovar quem assinou. Um carimbo visível da assinatura, se "
               "houver, continua desenhado na página, sem valor de assinatura. O original assinado é preservado como versão anterior.",
))
_op(Operacao(
    "carimbo_tempo", "Carimbo de tempo", "Acrescenta um carimbo de tempo RFC 3161 da autoridade configurada pela administração: "
    "mostra que o arquivo existia exatamente assim naquele momento.",
    "nucleo-stirling", "/api/v1/security/timestamp-pdf", 1, 1, (P_DESTINO,),
    sufixo=" (com carimbo de tempo)", grupo="Assinatura", altera_conteudo=False, timeout_s=120,
    observacao="O carimbo vai no fim do arquivo: o conteúdo e as assinaturas anteriores ficam intactos (o original é conferido "
               "byte a byte dentro do resultado). Só o resumo (hash) do arquivo vai para a autoridade, nunca o documento. "
               "Qualquer alteração posterior invalida o carimbo, então use-o por último. Não é validação jurídica nem ICP-Brasil.",
))
_op(Operacao(
    "renomear_pelo_titulo", "Renomear pelo título", "Dá ao documento o nome do título encontrado no texto da primeira página.",
    "nucleo-stirling", "/api/v1/misc/auto-rename", 1, 1, (), saida="relatorio", altera_conteudo=False, grupo="Organizar",
    observacao="Só quem é dono do documento pode renomeá-lo. O conteúdo e as versões não mudam; o nome anterior fica no "
               "resultado para desfazer.",
))
_op(Operacao(
    "gravar_comentarios", "Gravar comentários no PDF", "Grava os comentários feitos aqui na plataforma como notas dentro do PDF, "
    "com o nome de quem comentou.",
    "nucleo-stirling", "/api/v1/misc/add-comments", 1, 1,
    (Param("incluir_resolvidos", "Incluir comentários resolvidos", "booleano", padrao=False), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (com comentários)", grupo="Revisão",
    observacao="As notas passam a fazer parte do arquivo: quem receber o PDF poderá lê-las.",
))
_MARCAS = ("destacar", "sublinhar", "riscar")
_op(Operacao(
    "anotar", "Anotar e destacar", "Destaca, sublinha ou risca um trecho em todas as páginas em que ele aparece ou o texto selecionado no "
    "visualizador, e acrescenta caixa de texto, retângulo, nota ou link nas áreas marcadas. As anotações ficam por cima da página e o texto não muda.",
    "pdfcraft", None, 1, 1,
    (Param("tipo", "Anotação", "opcao", padrao="destacar", obrigatorio=True, opcoes=(
        ("destacar", "Destacar trecho"), ("sublinhar", "Sublinhar trecho"), ("riscar", "Riscar trecho"),
        ("caixa_texto", "Caixa de texto (nas áreas desenhadas)"), ("retangulo", "Retângulo (nas áreas desenhadas)"),
        ("nota", "Nota (no canto das áreas desenhadas)"), ("link", "Link (nas áreas desenhadas)"))),
     Param("procurar", "Trecho a destacar, sublinhar ou riscar", "texto", padrao="", maximo=200, sigiloso=True, so_com=("tipo", _MARCAS),
           ajuda="Marca todas as ocorrências, sem diferenciar maiúsculas. Para marcar só um lugar, deixe vazio e use as áreas abaixo."),
     Param("paginas", "Páginas do trecho (vazio = todas)", "paginas", so_com=("tipo", _MARCAS)),
     Param("link_para", "O link abre", "opcao", padrao="endereco", so_com=("tipo", ("link",)),
           opcoes=(("endereco", "Um endereço da internet ou de e-mail"), ("pagina", "Uma página deste PDF"))),
     Param("endereco", "Endereço do link", "texto", obrigatorio=True, maximo=MAX_ENDERECO, sigiloso=True, so_com=("link_para", ("endereco",)),
           ajuda="Comece com https://, http:// ou mailto:. Quem clicar na área abre esse endereço."),
     Param("pagina_link", "Página de destino", "inteiro", obrigatorio=True, minimo=1, maximo=100_000, so_com=("link_para", ("pagina",))),
     Param("areas", "Áreas da anotação", "regioes", maximo=MAX_AREAS,
           ajuda="No Visualizador, arraste o mouse sobre a página para marcar cada área, ou use “Selecionar texto”."),
     Param("texto", "Texto da anotação", "texto_longo", padrao="", maximo=2000, sigiloso=True, so_com=("tipo", (*_MARCAS, "caixa_texto", "retangulo", "nota")),
           ajuda="Aparece dentro da caixa de texto; nas demais anotações, como comentário ao passar o mouse."),
     Param("tamanho_letra", "Tamanho da letra", "numero", padrao=12, minimo=6, maximo=72, so_com=("tipo", ("caixa_texto",)),
           ajuda="Em pontos. O texto fica alinhado à esquerda."),
     Param("cor", "Cor", "cor", padrao="#FFD400", so_com=("tipo", (*_MARCAS, "caixa_texto", "retangulo", "nota")),
           ajuda="Nas marcas de texto, a cor da marca; na caixa de texto, o fundo (as letras ficam em preto); no retângulo, a linha; "
                 "na nota, o ícone."), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (anotado)", grupo="Revisão", timeout_s=300,
    observacao="As anotações levam o seu nome como autor e passam a fazer parte do arquivo: quem receber o PDF poderá lê-las.",
))
_op(Operacao(
    "desenhar", "Desenhar e carimbar", "Desenhe sobre a página com caneta ou marca-texto, trace linha, seta, retângulo, polígono, "
    "nuvem ou elipse, e aplique carimbos em português. Tudo fica por cima da página e o texto não muda.",
    "pdfcraft", None, 1, 1,
    (Param("desenhos", "Desenhos", "desenhos", obrigatorio=True, maximo=desenhos.MAX_DESENHOS, sigiloso=True,
           opcoes=tuple((k, m.texto) for k, m in carimbos.MODELOS.items())), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (desenhado)", grupo="Revisão", automatizavel=False, timeout_s=300,
    observacao="Os desenhos levam o seu nome como autor e passam a fazer parte do arquivo: quem receber o PDF poderá vê-los. Um carimbo "
               "é só uma marca visual; não é assinatura.",
))
_op(Operacao(
    "substituir_texto", "Substituir texto", "Troca um trecho do texto do PDF por outro, mantendo fonte, tamanho e cor do parágrafo. "
    "Serve para corrigir erros de digitação sem refazer o documento.",
    "pdfcraft", None, 1, 1,
    (Param("procurar", "Procurar", "texto", obrigatorio=True, maximo=200, sigiloso=True),
     Param("substituir", "Substituir por", "texto", padrao="", maximo=500, sigiloso=True, ajuda="Vazio apaga o trecho."),
     Param("paginas", "Páginas (vazio = todas)", "paginas"),
     Param("maiusculas", "Diferenciar maiúsculas e minúsculas", "booleano", padrao=False),
     Param("palavras_inteiras", "Somente palavra inteira", "booleano", padrao=True), P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (editado)", grupo="Revisão", timeout_s=300,
    observacao="Ocorrências em texto digitalizado (OCR), campos de formulário ou que atravessam parágrafos não são trocadas; o "
               "resultado informa quantas ficaram e por quê. Um texto maior pode avançar sobre o que vem abaixo: confira no visualizador.",
))
_op(Operacao(
    "ler_paragrafos", "Editar texto do PDF", "Mostra a página com os parágrafos marcados: clique num deles para mudar o texto, a "
    "fonte, o tamanho, a cor, o alinhamento ou a posição, e aplique quando terminar.", "pdfcraft", None, 1, 1,
    (Param("paginas", "Páginas (vazio = todas)", "paginas", ajuda=f"Até {paragrafos.MAX_PAGINAS} páginas por edição."),),
    saida="relatorio", altera_conteudo=False, automatizavel=False, tentativas=1, grupo="Editar", timeout_s=300, canais=("web", "api"),
    observacao="Nada é gravado nesta etapa: o PDF só muda quando você aplica as alterações, e o original continua preservado. "
               "Texto de páginas digitalizadas precisa de OCR antes.",
))
_op(Operacao(
    "editar_paragrafos", "Aplicar edição de texto", "Grava no PDF as alterações feitas nos parágrafos. A página é lida de novo e a "
    "gravação só acontece se a nova leitura coincidir com a que você editou.", "pdfcraft", None, 1, 1,
    (Param("leitura", "Leitura dos parágrafos", "leitura_paragrafos", obrigatorio=True,
           ajuda="Número do trabalho “Editar texto do PDF” desta versão."),
     Param("edicoes", "Alterações", "edicoes_paragrafos", obrigatorio=True, sigiloso=True,
           ajuda="Lista de {pagina, paragrafo, ...} com só o que muda: texto (vazio apaga), fonte (helvetica, times, courier), negrito, "
                 "italico, sublinhado, tamanho, cor (#RRGGBB), alinhamento (esquerda, centro, direita, justificado), dx e dy (pontos, "
                 "dy para baixo) e largura (pontos)."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (editado)", automatizavel=False, tentativas=1, grupo="Editar", timeout_s=300, canais=("web", "api"),
    observacao="O texto editado é redesenhado com Helvetica, Times ou Courier; um texto maior pode avançar sobre o que vem abaixo, e "
               "o resultado avisa as páginas onde isso aconteceu.",
))

# ------------------------------------------------------------------------------ exportações (resultado não é PDF)
_op(Operacao(
    "pdf_para_imagens", "PDF para imagens", "Exporta as páginas como imagens: uma por página, num ZIP, ou todas numa só.",
    "nucleo-stirling", "/api/v1/convert/pdf/img", 1, 1,
    (Param("paginas", "Páginas (vazio = todas)", "paginas", "pageNumbers"),
     Param("formato_imagem", "Formato", "opcao", "imageFormat", "png", (("png", "PNG"), ("jpg", "JPEG"), ("tiff", "TIFF"))),
     Param("arranjo", "Como entregar", "opcao", "singleOrMultiple", "multiple",
           (("multiple", "Uma imagem por página"), ("single", "Uma imagem só, com as páginas em sequência")),
           ajuda="Numa só cabem cerca de 45 páginas A4 a 150 DPI, e menos em resolução maior. Em TIFF, que é um arquivo com várias páginas, o dobro."),
     Param("dpi", "Resolução (DPI)", "inteiro", "dpi", 150, minimo=50, maximo=500, ajuda="Quanto maior, mais nítida e mais pesada."),
     Param("cores", "Cores", "opcao", "colorType", "color",
           (("color", "Colorido"), ("greyscale", "Tons de cinza"), ("blackwhite", "Preto e branco")))),
    fixos=(("includeAnnotations", "true"),),
    saida="arquivo", sufixo=" (imagens)", altera_conteudo=False, grupo="Converter", timeout_s=600,
))
_op(Operacao(
    "pdf_para_word", "PDF para Word", "Gera um documento editável (DOCX ou ODT) a partir do PDF. O layout pode mudar.",
    "nucleo-stirling", "/api/v1/convert/pdf/word", 1, 1,
    (Param("formato", "Formato", "opcao", "outputFormat", "docx", (("docx", "Word (DOCX)"), ("odt", "OpenDocument (ODT)"))),),
    saida="arquivo", altera_conteudo=False, grupo="Converter", timeout_s=600,
))
_op(Operacao(
    "pdf_para_texto", "PDF para texto", "Extrai o texto do PDF em texto simples ou RTF.",
    "nucleo-stirling", "/api/v1/convert/pdf/text", 1, 1,
    (Param("formato", "Formato", "opcao", "outputFormat", "txt", (("txt", "Texto (TXT)"), ("rtf", "RTF"))),),
    saida="arquivo", altera_conteudo=False, grupo="Converter",
))
_op(Operacao(
    "pdf_para_markdown", "PDF para Markdown", "Extrai o texto com títulos e listas em Markdown.",
    "nucleo-stirling", "/api/v1/convert/pdf/markdown", 1, 1, (),
    saida="arquivo", altera_conteudo=False, grupo="Converter",
))
_op(Operacao(
    "pdf_para_powerpoint", "PDF para PowerPoint", "Gera uma apresentação editável, com um slide por página. O layout pode mudar.",
    "nucleo-stirling", "/api/v1/convert/pdf/presentation", 1, 1, (), fixos=(("outputFormat", "pptx"),),
    saida="arquivo", altera_conteudo=False, grupo="Converter", timeout_s=600,
))
_TABELAS = (Param("paginas", "Páginas (vazio = todas)", "paginas", "pageNumbers"),
            Param("deteccao", "Reconhecer tabelas", "opcao", "tableDetection", "BALANCED",
                  (("BALANCED", "Equilibrado"), ("STRICT", "Só as evidentes"), ("LENIENT", "Incluir as duvidosas"))))
_op(Operacao(
    "pdf_para_excel", "PDF para Excel", "Leva as tabelas do PDF para uma planilha, uma aba por tabela.",
    "nucleo-stirling", "/api/v1/convert/pdf/csv", 1, 1, _TABELAS,
    saida="arquivo", altera_conteudo=False, grupo="Converter", timeout_s=600,
    observacao="Valores como 1.234,56 e R$ 10,00 viram números. CPF e números de processo ficam como texto. "
                "Um código só de algarismos, com até 9 dígitos, vira número, e dd/mm/aaaa vira data.",
))
_op(Operacao(
    "pdf_para_csv", "PDF para CSV", "Leva as tabelas do PDF para arquivos CSV separados por ponto e vírgula.",
    "nucleo-stirling", "/api/v1/convert/pdf/csv", 1, 1,
    (*_TABELAS, Param("juntar", "Todas as tabelas num arquivo só", "booleano", padrao=False,
                      ajuda="Uma linha com o número abre cada tabela, e uma linha em branco separa uma da outra.")),
    saida="arquivo", altera_conteudo=False, grupo="Converter", timeout_s=600,
    observacao="Com mais de uma tabela, o resultado é um ZIP com um arquivo para cada, a não ser que você peça um arquivo só.",
))
_op(Operacao(
    "pdf_para_html", "PDF para HTML", "Gera uma página da web em um único arquivo, com as imagens dentro.",
    "nucleo-stirling", "/api/v1/convert/pdf/html", 1, 1, (),
    saida="arquivo", altera_conteudo=False, grupo="Converter", timeout_s=600,
))
_op(Operacao(
    "pdf_para_xml", "PDF para XML", "Gera um XML no formato aberto do LibreOffice (OpenDocument), com texto, estilos e imagens.",
    "nucleo-stirling", "/api/v1/convert/pdf/xml", 1, 1, (),
    saida="arquivo", altera_conteudo=False, grupo="Converter", timeout_s=600,
))
_op(Operacao(
    "pdf_para_epub", "PDF para EPUB", "Gera um livro digital, que ajusta o texto ao tamanho da tela.",
    "nucleo-stirling", "/api/v1/convert/pdf/epub", 1, 1, (), fixos=(("outputFormat", "EPUB"),),
    saida="arquivo", altera_conteudo=False, grupo="Converter", timeout_s=600,
    observacao="O livro sai sem os cabeçalhos e rodapés que se repetem nas páginas, como o número do processo no alto de cada folha.",
))
_op(Operacao(
    "pdf_para_cbz", "PDF para CBZ", "Gera um arquivo de leitor de quadrinhos, com uma imagem por página.",
    "nucleo-stirling", "/api/v1/convert/pdf/cbz", 1, 1, (Param("dpi", "Resolução (DPI)", "inteiro", "dpi", 150, minimo=50, maximo=300),),
    saida="arquivo", altera_conteudo=False, grupo="Converter", timeout_s=600,
))

# ------------------------------------------------------------------------------ assinatura digital (etapa 2)
_CANTOS = (("inferior_direito", "Inferior direito"), ("inferior_esquerdo", "Inferior esquerdo"),
           ("superior_direito", "Superior direito"), ("superior_esquerdo", "Superior esquerdo"))
AVISO_ASSINATURA = ("Assinatura digital com o certificado cadastrado pelo usuário. A plataforma confere a integridade técnica, "
                    "mas não afirma validade jurídica nem conformidade com a ICP-Brasil.")
_op(Operacao(
    "assinar_certificado", "Assinar com certificado", "Assina o PDF digitalmente com o seu certificado (PKCS#12). "
    "A senha do certificado é pedida a cada assinatura e não fica guardada.",
    "nucleo-stirling", "/api/v1/security/cert-sign", 1, 1,
    (Param("certificado", "Certificado", "certificado", obrigatorio=True),
     Param("senha_certificado", "Senha do certificado", "texto", "password", obrigatorio=True, sigiloso=True, maximo=200),
     Param("motivo", "Motivo", "texto", "reason", "", maximo=200),
     Param("local", "Local", "texto", "location", "", maximo=200),
     Param("visivel", "Mostrar carimbo da assinatura na página", "booleano", "showSignature", True),
     Param("desenho_carimbo", "No carimbo, ao lado dos dados", "opcao", None, "nome",
           (("nome", "Seu nome em destaque"), ("imagem", "A imagem da sua rubrica"), ("nada", "Nada, só os dados")), so_com=("visivel", ("true",)),
           ajuda="Os dados são o nome que está no certificado, a data, o motivo e o local. No certificado ICP-Brasil, esse nome costuma trazer o seu CPF."),
     Param("imagem_rubrica", "Imagem da rubrica", "imagem", None, obrigatorio=True, sigiloso=True, so_com=("desenho_carimbo", ("imagem",)),
           ajuda="O servidor recebe até 512 KB e 2000 × 2000 pixels; esta tela ajusta a imagem a isso. Ela não fica guardada depois do trabalho."),
     Param("posicao", "Posição do carimbo", "opcao", None, "inferior_direito",
           (*_CANTOS, ("area", "Onde eu desenhar na página"), ("campo", "Num campo de assinatura do PDF")), so_com=("visivel", ("true",))),
     Param("pagina", "Página do carimbo (0 = última)", "inteiro", None, 0, minimo=0, maximo=100_000, so_com=("posicao", tuple(v for v, _ in _CANTOS))),
     Param("area_carimbo", "Lugar do carimbo", "regioes", None, obrigatorio=True, maximo=1, so_com=("posicao", ("area",)),
           ajuda="Abra o Visualizador e arraste sobre a página para marcar onde o carimbo entra. Ele ocupa a área marcada."),
     Param("campo_assinatura", "Campo de assinatura", "campo_assinatura", None, "", maximo=500, sigiloso=True, so_com=("posicao", ("campo",)),
           ajuda="O lugar que quem fez o PDF reservou para assinar. Se houver um só, ele é usado."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("certType", "PKCS12"), ("showLogo", "false"), ("showWatermark", "false"),
           ("timeZone", "America/Sao_Paulo"), ("signedByLabel", "Assinado digitalmente por {name}"), ("dateLabel", "Data:"),
           ("reasonLabel", "Motivo:"), ("locationLabel", "Local:")),
    sufixo=" (assinado)", grupo="Assinatura", automatizavel=False, tentativas=1, canais=("web", "api"),
    observacao=AVISO_ASSINATURA,
))

AVISO_TOKEN = ("Assinatura digital com o certificado do token ligado ao servidor, em nome do titular do certificado. A chave "
               "não sai do token; a plataforma confere a integridade técnica, mas não afirma validade jurídica nem "
               "conformidade com a ICP-Brasil.")
_op(Operacao(
    "assinar_token", "Assinar com o token do servidor", "Assina o PDF com o certificado A3 do token ligado ao servidor. "
    "Só o titular do certificado e as pessoas que ele autorizou podem usar; o PIN fica no servidor e não é pedido.",
    "plataforma", None, 1, 1,
    (Param("certificado_token", "Certificado do token", "certificado_token", obrigatorio=True),
     Param("motivo", "Motivo", "texto", None, "", maximo=200),
     Param("local", "Local", "texto", None, "", maximo=200),
     Param("visivel", "Mostrar carimbo da assinatura na página", "booleano", None, True),
     Param("pagina", "Página do carimbo (0 = última)", "inteiro", None, 0, minimo=0, maximo=100_000),
     Param("posicao", "Posição do carimbo", "opcao", None, "inferior_direito",
           _CANTOS),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    sufixo=" (assinado)", grupo="Assinatura", automatizavel=False, tentativas=1, canais=("web",), timeout_s=180,
    observacao=AVISO_TOKEN,
))


AVISO_ASSINATURA_VISUAL = ("Assinatura visual: só a imagem é colocada na página. Ela não identifica o signatário nem protege o "
                           "documento contra alterações; para isso, use a assinatura com certificado.")
_op(Operacao(
    "assinatura_visual", "Assinatura visual (imagem)", "Coloca a imagem da sua rubrica ou assinatura (desenhada ou enviada) "
    "na página escolhida, ou em várias de uma vez. Não é assinatura digital.",
    "nucleo-stirling", "/api/v1/misc/add-stamp", 1, 1,
    (Param("imagem", "Imagem da assinatura (PNG ou JPEG)", "imagem", None, obrigatorio=True, sigiloso=True,
           ajuda="O servidor recebe até 512 KB e 2000 × 2000 pixels; esta tela ajusta a imagem a isso. Ela não fica guardada depois do trabalho."),
     Param("pagina", "Página (0 = última)", "inteiro", None, 0, minimo=0, maximo=100_000),
     Param("paginas", "Assinar em várias páginas", "paginas",
           ajuda="Para rubricar o contrato inteiro, escreva “todas”. Também vale 1,3-5, 8- (da 8 até o fim), pares e ímpares. Vazio: só a página acima."),
     Param("posicao", "Posição", "opcao", None, "inferior_direito",
           (*_CANTOS, ("personalizada", "Coordenadas abaixo"))),
     Param("x", "Distância da borda esquerda (pt)", "numero", None, minimo=0, maximo=20_000,
           ajuda="Usada com a posição “Coordenadas abaixo”; 72 pt = 2,54 cm. Conta da borda da página como ela aparece na tela."),
     Param("y", "Distância da borda inferior (pt)", "numero", None, minimo=0, maximo=20_000),
     Param("altura", "Altura da imagem (pt)", "numero", None, 50, minimo=10, maximo=400,
           ajuda="A largura acompanha a proporção da imagem."),
     P_DESTINO, P_CONFIRMA_ASSINATURA),
    fixos=(("stampType", "image"), ("opacity", "1"), ("rotation", "0")),
    sufixo=" (assinatura visual)", grupo="Assinatura", automatizavel=False, tentativas=1, canais=("web", "api"),
    observacao=AVISO_ASSINATURA_VISUAL,
))


_op(Operacao(
    "executar_automacao", "Executar automação", "Aplica, em sequência, os passos de uma automação salva por você "
    "(ex.: OCR → comprimir → numerar páginas). O resultado de cada passo é a entrada do seguinte.",
    "plataforma", None, 1, 1,
    (Param("automacao", "Automação", "automacao", obrigatorio=True), P_DESTINO, P_CONFIRMA_ASSINATURA),
    grupo="Automação", automatizavel=False, timeout_s=1800,
))
# Interna: só a rota do assistente (POST /api/v1/ia/propostas/{id}/executar) cria este trabalho, depois da confirmação
# da pessoa. Sem canais: ninguém a pede pela rota genérica de operações nem pelo MCP, e ela não aparece no catálogo.
_op(Operacao(
    "executar_proposta_ia", "Executar proposta do assistente", "Aplica os passos que o assistente de IA propôs e que você "
    "confirmou, em sequência; o resultado de cada passo é a entrada do seguinte.",
    "plataforma", None, 1, 1,
    (Param("proposta", "Proposta do assistente", "proposta_ia", obrigatorio=True), P_DESTINO, P_CONFIRMA_ASSINATURA),
    grupo="Automação", automatizavel=False, timeout_s=1800, canais=(),
))
# Internas também: quem as cria é a conclusão de um envio em partes (ADR 83). A entrada é o envio, não uma versão guardada.
_op(Operacao(
    "converter_office", "Converter documento do Office em PDF", "Transforma em PDF um documento do Word, Excel, PowerPoint ou "
    "OpenDocument enviado em partes.", "nucleo-stirling", "/api/v1/convert/file/pdf", 0, 0, altera_conteudo=False, grupo="Converter", automatizavel=False,
    canais=(),
))
_op(Operacao(
    "converter_imagens", "Converter imagens em PDF", "Junta num PDF as fotos ou digitalizações enviadas em partes.",
    "nucleo-stirling", "/api/v1/convert/img/pdf", 0, 0, altera_conteudo=False, grupo="Converter", automatizavel=False, canais=(),
))


# ------------------------------------------------------------------------------ expressões regulares da tarja
# O núcleo avalia o padrão por retrocesso e sem prazo. Aqui só passa um subconjunto cujo pior caso dá para calcular antes: o
# limite é o de passos por caractere de texto, somados todos os padrões do pedido.
MAX_PADRAO = 500            # caracteres por padrão
MAX_TERMO = 4096            # caracteres por termo de tarja, com ou sem expressão regular
MAX_REPETICAO = 1000        # maior número aceito em {n,m}
MAX_NIVEIS_PADRAO = 10      # parênteses dentro de parênteses
MAX_PASSOS_PADROES = 30_000
_ESPACOS = frozenset(" \t\n\r\f\v\x85\xa0\u2003\u2028\u3000")
_AMOSTRA = "".join(sorted({*map(chr, range(0x250)), *_ESPACOS}))
_PALAVRA = frozenset(re.findall(r"\w", _AMOSTRA, re.A))
_QUANTIFICADOR = re.compile(r"[*+?]|\{([0-9]{1,6})(,([0-9]{1,6})?)?\}")
_OLHAR = re.compile(r"\?(?:=|!|<=|<!)")


class _PadraoRecusado(Exception):
    pass


@lru_cache(maxsize=2048)
def _aceitos(fonte: str) -> frozenset:
    """Caracteres da amostra que o átomo aceita, sem diferenciar maiúsculas, como o núcleo."""
    return frozenset(re.findall(fonte, _AMOSTRA, re.I | re.A))


@dataclass
class _No:
    tipo: str                   # atomo | marca (^ $ \b \B) | olhar | grupo
    fonte: str = ""
    literal: str = ""           # o caractere, quando o átomo é um só
    filhos: list = field(default_factory=list)  # alternativas, cada uma uma lista de nós
    minimo: int = 1
    maximo: int | None = 1      # None = sem limite

    @property
    def fixo(self) -> bool:
        return self.tipo in ("marca", "olhar") or (self.minimo == self.maximo and all(n.fixo for seq in self.filhos for n in seq) and len(self.filhos) < 2)

    def aceita(self, c: str) -> bool:
        return c in _aceitos(self.fonte)


class _LeitorPadrao:
    def __init__(self, texto: str) -> None:
        self.t, self.i = texto, 0

    def ler(self) -> list[list[_No]]:
        arvore = self._alternativas(0)
        if self.i < len(self.t):
            raise _PadraoRecusado("há um “)” sem o “(” correspondente")
        return arvore

    def _alternativas(self, nivel: int) -> list[list[_No]]:
        if nivel > MAX_NIVEIS_PADRAO:
            raise _PadraoRecusado("há parênteses demais, um dentro do outro")
        saida: list[list[_No]] = [[]]
        while self.i < len(self.t) and self.t[self.i] != ")":
            if self.t[self.i] == "|":
                self.i += 1
                saida.append([])
            else:
                saida[-1].append(self._repetido(self._no(nivel)))
        return saida

    def _no(self, nivel: int) -> _No:
        c = self.t[self.i]
        self.i += 1
        if c == "(":
            tipo = "grupo"
            if m := _OLHAR.match(self.t, self.i):
                tipo = "olhar"
                self.i = m.end()
            elif self.t.startswith("?:", self.i):
                self.i += 2
            elif self.t.startswith("?", self.i):
                raise _PadraoRecusado("este tipo de grupo “(?…)” não é aceito; use parênteses simples")
            inicio = self.i
            no = _No(tipo, filhos=self._alternativas(nivel + 1), fonte=m.group() + self.t[inicio:self.i] if m else "")
            if self.i >= len(self.t):
                raise _PadraoRecusado("falta fechar um parêntese")
            self.i += 1
            if tipo == "olhar" and not all(n.fixo for seq in no.filhos for n in seq):
                raise _PadraoRecusado("a condição “(?=…)”, “(?!…)”, “(?<=…)” ou “(?<!…)” não aceita repetição variável")
            return no
        if c == "[":
            return _No("atomo", self._classe())
        if c == "\\":
            e = self.t[self.i:self.i + 1]
            self.i += 1
            if e in tuple("bB"):
                return _No("marca", "\\" + e)
            if e in tuple("dDwWsStnr"):
                return _No("atomo", "\\" + e)
            if not e or e.isalnum():
                raise _PadraoRecusado("depois da barra invertida, use só d, D, w, W, s, S, b, B, t, n, r ou um sinal (como \\.)")
            return _No("atomo", re.escape(e), e)
        if c in "^$":
            return _No("marca", c)
        if c in "*+?{":
            raise _PadraoRecusado(f"o sinal “{c}” está sem nada para repetir antes dele (para procurar o próprio sinal, escreva \\{c})")
        return _No("atomo", "." if c == "." else re.escape(c), "" if c == "." else c)

    def _classe(self) -> str:
        inicio = self.i - 1
        if self.t.startswith("^", self.i):
            self.i += 1
        primeiro = self.i
        while self.t[self.i:self.i + 1] != "]" or self.i == primeiro:
            c = self.t[self.i:self.i + 1]
            e = self.t[self.i + 1:self.i + 2]
            if not c:
                raise _PadraoRecusado("falta fechar um colchete")
            if c in "[]" or (c == e and c in "&-|~"):
                raise _PadraoRecusado("dentro dos colchetes, escreva \\[ e \\] para esses sinais e não repita &, -, | ou ~")
            if c == "\\" and (not e or (e.isalnum() and e not in "dDwWsStnr")):
                raise _PadraoRecusado("dentro dos colchetes, depois da barra invertida, use só d, D, w, W, s, S, t, n, r ou um sinal")
            self.i += 2 if c == "\\" else 1
        self.i += 1
        try:
            re.compile(self.t[inicio:self.i])
        except re.error:
            raise _PadraoRecusado("há um intervalo inválido entre colchetes") from None
        return self.t[inicio:self.i]

    def _repetido(self, no: _No) -> _No:
        m = _QUANTIFICADOR.match(self.t, self.i)
        if not m:
            return no
        if no.tipo in ("marca", "olhar"):
            raise _PadraoRecusado("há uma repetição sobre uma condição, que não tem o que repetir")
        self.i = m.end()
        if m.group() in ("*", "+", "?"):
            no.minimo, no.maximo = {"*": (0, None), "+": (1, None), "?": (0, 1)}[m.group()]
        else:
            no.minimo = int(m.group(1))
            no.maximo = (int(m.group(3)) if m.group(3) else None) if m.group(2) else no.minimo
        if max(no.minimo, no.maximo or 0) > MAX_REPETICAO or (no.maximo is not None and no.maximo < no.minimo):
            raise _PadraoRecusado(f"a repetição entre chaves precisa ir do menor para o maior número, até {MAX_REPETICAO}")
        if self.t.startswith("?", self.i):  # versão que prefere o menor trecho
            self.i += 1
        if self.t[self.i:self.i + 1] in tuple("*+?{"):
            raise _PadraoRecusado("há duas repetições seguidas")
        if no.filhos and no.maximo != 1 and (len(no.filhos) > 1 or not all(n.fixo for n in no.filhos[0])):
            raise _PadraoRecusado("um grupo repetido não pode ter dentro dele alternativas (|) nem outra repetição variável")
        return no


def _antes_de(no: _No, antes: frozenset) -> frozenset:
    """O que se sabe do ponto logo depois do nó: o caractere anterior não é espaço, não é letra nem número, ou há ali um limite."""
    if no.tipo == "marca":
        return antes | {"limite"} if no.fonte == "\\b" else antes
    if no.tipo == "olhar":
        return antes | {no.fonte} if no.fonte.startswith("?<!") else antes
    if no.tipo == "atomo":
        aceitos = _aceitos(no.fonte)
        depois = frozenset(nome for nome, chars in (("sem_espaco", _ESPACOS), ("sem_palavra", _PALAVRA)) if aceitos.isdisjoint(chars))
    else:
        fins = [antes] * len(no.filhos)
        for k, seq in enumerate(no.filhos):
            for n in seq:
                fins[k] = _antes_de(n, fins[k])
        depois = frozenset.intersection(*fins)
    return depois if no.minimo else depois & antes


def _comeca_uma_vez(no: _No, antes: frozenset) -> bool:
    """Repetição sem limite no meio do padrão: só quando cada sequência do texto pode ser percorrida a partir de um único ponto.
    Senão, uma página com uma sequência longa custaria o quadrado do tamanho dela."""
    if no.tipo != "atomo":
        return False
    if "?<!" + no.fonte in antes:
        return True
    aceitos = _aceitos(no.fonte)
    return (aceitos <= _ESPACOS and "sem_espaco" in antes) or (aceitos <= _PALAVRA and bool({"limite", "sem_palavra"} & antes))


def _custo(seq: list[_No], antes: frozenset, final: bool) -> tuple[int, int]:
    """(passos, caminhos) no pior caso, a partir de um ponto do texto. `final`: nada vem depois desta sequência no padrão."""
    pontos = [antes]
    for no in seq:
        pontos.append(_antes_de(no, pontos[-1]))
    passos = caminhos = 1
    for k in range(len(seq) - 1, -1, -1):
        no, seguinte = seq[k], seq[k + 1] if k + 1 < len(seq) else None
        ultimo = final and seguinte is None
        if no.tipo == "marca":
            passos += 1
        elif no.tipo == "olhar":
            passos += sum(_custo(s, frozenset(), False)[0] for s in no.filhos)
        else:
            if no.maximo is None and not ultimo and not _comeca_uma_vez(no, pontos[k]):
                raise _PadraoRecusado("“+”, “*” e “{n,}” só podem ficar no fim do padrão ou logo depois de \\b; no meio, dê um limite, "
                                      "como \\d{1,20} em vez de \\d+ ou \\s{0,5} em vez de \\s*")
            p, c = 1, 1
            if no.filhos:
                contas = [_custo(s, pontos[k], ultimo) for s in no.filhos]
                p, c = sum(x for x, _ in contas), sum(y for _, y in contas)
            vezes = max(no.minimo, 1) if no.maximo is None else no.maximo
            opcoes = 2 if no.maximo is None else no.maximo - no.minimo + 1
            if no.tipo == "atomo" and seguinte is not None and seguinte.tipo == "atomo" and seguinte.minimo and seguinte.literal \
                    and seguinte.literal.isascii() and not seguinte.literal.isalnum() and not no.aceita(seguinte.literal):
                passos += p * vezes * 2   # o que vem depois só pode começar onde a repetição acaba
            else:
                passos, caminhos = p * vezes + c * opcoes * passos, c * opcoes * caminhos
        if passos > MAX_PASSOS_PADROES:
            raise _PadraoRecusado("há repetições variáveis demais em sequência; diminua os limites entre chaves ou separe em dois padrões")
    return passos, caminhos


def _conferir_padroes(rotulo: str, termos: str) -> None:
    """Um padrão por linha, como o núcleo lê. A mensagem diz a linha e o motivo, nunca o termo, que é sigiloso."""
    total = 0
    for i, linha in enumerate(termos.split("\n"), 1):
        padrao = linha.strip("".join(map(chr, range(33))))
        try:
            if len(padrao) > MAX_PADRAO:
                raise _PadraoRecusado(f"o padrão passa de {MAX_PADRAO} caracteres")
            if padrao:
                total += sum(_custo(seq, frozenset(), True)[0] for seq in _LeitorPadrao(padrao).ler())
        except _PadraoRecusado as e:
            raise ParametroInvalido(f"“{rotulo}”, linha {i}: {e}.") from None
        if total > MAX_PASSOS_PADROES:
            raise ParametroInvalido(f"“{rotulo}”, linha {i}: os padrões são pesados demais em conjunto. Divida a lista em mais de uma tarja "
                                    "ou diminua os limites entre chaves.")



def catalogo_publico(tem: Callable[[str], bool] = lambda recurso: True) -> list[dict]:
    return [o.esquema(tem) for o in OPERACOES.values() if o.canais]


PONTOS_POR_MM = 72 / 25.4
MIN_CELULA = 4   # pontos; abaixo disso a página some. As combinações que já valiam (16 por folha com o espaço máximo) passam por pouco.


def grade_varias_por_folha(params: dict) -> tuple[int, int, str, int]:
    """(linhas, colunas, orientação, margem em pontos) de “Várias páginas por folha”, como o núcleo vai montar."""
    por_folha = params["por_folha"]
    if por_folha == "personalizado":
        linhas, colunas = params["linhas"], params["colunas"]
    else:
        linhas, colunas = (1, 2) if por_folha == "2" else (int(int(por_folha) ** 0.5),) * 2
    orientacao = params["orientacao"]
    if orientacao == "auto":
        orientacao = "LANDSCAPE" if colunas > linhas else "PORTRAIT"
    return linhas, colunas, orientacao, round(params["margem_folha"] * PONTOS_POR_MM)


def celula_varias_por_folha(params: dict) -> tuple[float, float]:
    """Largura e altura, em pontos, que sobram para cada página na folha A4."""
    linhas, colunas, orientacao, margem = grade_varias_por_folha(params)
    largura, altura = (595.28, 841.89) if orientacao == "PORTRAIT" else (841.89, 595.28)
    return (largura - 2 * margem) / colunas - 2 * params["espaco"], (altura - 2 * margem) / linhas - 2 * params["espaco"]


def _copias_de_antes(dados: dict) -> str:
    """Antes de haver “copias”, o número de cópias de “Repetir cada página” vinha em “paginas”. Os pedidos e as automações de então continuam valendo."""
    antigo = str(dados.get("paginas") or "").strip()
    return antigo if dados.get("modo") == "DUPLICATE" and "copias" not in dados and antigo.isdecimal() else ""


def como_hoje(op_id: str, dados: dict) -> dict:
    """Os parâmetros gravados, para mostrar nos campos de hoje."""
    if op_id == "reorganizar_paginas" and (antigo := _copias_de_antes(dados)):
        return {k: v for k, v in dados.items() if k != "paginas"} | {"copias": int(antigo)}
    return dados


MAX_BYTES_QR = 1000  # o que o núcleo aceita num QR, em UTF-8 (o “@” vai escrito “@@”)


def validar_parametros(op: Operacao, dados: dict | None) -> dict:
    """Normaliza e valida no servidor. Campos desconhecidos são rejeitados; o que não vale com as outras escolhas é ignorado."""
    dados = dict(dados or {})
    if op.id == "livreto":   # opção antiga, que não acertava o verso em impressora nenhuma; automações salvas ainda podem trazê-la
        dados.pop("virar_borda_curta", None)
    conhecidos = {p.nome for p in op.parametros}
    extras = set(dados) - conhecidos
    if extras:
        raise ParametroInvalido(f"Parâmetro não reconhecido: {', '.join(sorted(extras))}.")
    saida: dict[str, Any] = {}
    for p in op.parametros:
        if not p.vale(saida):
            continue
        v = dados.get(p.nome, p.padrao)
        if v is None or (isinstance(v, str) and v == "" and p.tipo not in ("texto", "texto_longo")):
            if p.obrigatorio:
                raise ParametroInvalido(f"Informe “{p.rotulo}”.")
            continue
        saida[p.nome] = _sem_meio_par(_converter(p, v))
        if p.obrigatorio and saida[p.nome] in ("", []):
            raise ParametroInvalido(f"Informe “{p.rotulo}”.")
    if op.id == "tarjar_texto":
        if not saida.get("termos", "").strip() and not saida.get("tipos"):
            raise ParametroInvalido("Marque ao menos um tipo de dado ou informe os termos a tarjar.")
        for i, linha in enumerate(saida.get("termos", "").split("\n"), 1):   # o núcleo ignora, sem avisar, o termo maior que isso
            if len(linha) > MAX_TERMO:
                raise ParametroInvalido(f"“Termos a tarjar”, linha {i}: o termo passa de {MAX_TERMO} caracteres. Use um trecho menor.")
    if op.id == "carimbo_qr":
        if not saida["conteudo"].strip():
            raise ParametroInvalido("Informe o conteúdo do QR Code.")
        if len(saida["conteudo"].replace("@", "@@").encode("utf-8")) > MAX_BYTES_QR:
            raise ParametroInvalido("O conteúdo é longo demais para um QR Code: cada letra acentuada ou “@” conta em dobro. Encurte o texto.")
    if op.id == "tarjar_texto" and saida.get("regex") and saida.get("termos"):
        _conferir_padroes("Termos a tarjar", saida["termos"])
    if op.id == "tarjar_texto" and (motivo := dados_pessoais.problema(saida)):
        raise ParametroInvalido(motivo)
    if op.id == "proteger_senha" and not (saida.get("senha") or saida.get("senha_proprietario")):
        raise ParametroInvalido("Informe ao menos uma senha.")
    if op.id == "proteger_senha" and any(saida.get(n) for n in protecao.RESTRICOES) and saida.get("senha_proprietario", "") in ("", saida.get("senha")):
        raise ParametroInvalido("Para restringir, informe uma senha de permissões diferente da senha de abrir. Sem ela, as restrições não valem.")
    if op.id == "sanitizar" and not any(saida[p.nome] for p in op.parametros if p.campo):
        raise ParametroInvalido("Marque ao menos um item para remover.")
    if op.id == "tarjar_regioes" and not (saida.get("regioes") or saida.get("paginas_inteiras")):
        raise ParametroInvalido("Desenhe ao menos uma área ou indique as páginas a cobrir por inteiro.")
    if op.id == "metadados" and (motivo := metadados.problema(saida)):
        raise ParametroInvalido(motivo)
    if op.id == "redimensionar_paginas" and saida["tamanho"] == "CUSTOM" and not (saida.get("largura") and saida.get("altura")):
        raise ParametroInvalido("Informe a largura e a altura do tamanho personalizado.")
    if op.id == "comprimir" and (compressao.limite(saida) or compressao.MENOR_LIMITE) < compressao.MENOR_LIMITE:
        raise ParametroInvalido("Escolha um tamanho máximo a partir de 10 KB.")
    if op.id == "dividir_tamanho" and saida["criterio"] != "tamanho":
        v = saida["valor"]
        if v != int(v) or v < (1 if saida["criterio"] == "paginas" else 2):
            raise ParametroInvalido("Informe um número inteiro" + (" de páginas." if saida["criterio"] == "paginas" else " de partes, a partir de 2."))
        if saida["criterio"] == "partes" and v > divisao.MAX_PARTES:
            raise ParametroInvalido(f"O máximo é de {divisao.MAX_PARTES} partes.")
        saida["valor"] = int(v)
    if op.id == "dividir_secoes" and saida["colunas"] * saida["linhas"] < 2:
        raise ParametroInvalido("Escolha ao menos duas colunas ou duas linhas.")
    if op.id == "reorganizar_paginas" and (antigo := _copias_de_antes(dados)):
        del saida["copias"]
        saida["paginas"] = antigo
    if op.id == "recortar" and saida["como"] == "medidas" and not any(saida[f"cortar_{lado}"] for lado in ("cima", "baixo", "esquerda", "direita")):
        raise ParametroInvalido("Informe quanto cortar em ao menos um dos lados.")
    if op.id == "varias_por_folha" and min(celula_varias_por_folha(saida)) < MIN_CELULA:
        raise ParametroInvalido("Sobra pouco espaço para cada página. Diminua a margem, o espaço entre as páginas ou o número de linhas e colunas.")
    if op.id == "livreto" and saida["impressora"] != "BOTH":
        saida["destino"] = "novo_documento"   # metade do livreto não vira versão nova: o outro lado sai do mesmo arquivo de antes
    if op.id == "cabecalho_rodape" and (motivo := cabecalhos.problema(saida)):
        raise ParametroInvalido(motivo)
    if op.id == "anotar":
        if not saida.get("areas") and not saida.get("procurar", "").strip():
            raise ParametroInvalido("Informe o trecho a destacar, sublinhar ou riscar, ou marque a área dele no visualizador." if saida["tipo"] in _MARCAS
                                    else "Desenhe no visualizador as áreas da caixa de texto, do retângulo, da nota ou do link.")
        if "endereco" in saida:
            try:
                saida["endereco"] = conferir_endereco(saida["endereco"])
            except ValueError as motivo:
                raise ParametroInvalido(str(motivo)) from None
        if saida["tipo"] == "caixa_texto" and not saida.get("texto", "").strip():
            raise ParametroInvalido("Escreva o texto da caixa.")
    if op.id == "substituir_texto" and "\n" in saida["procurar"]:
        raise ParametroInvalido("Procure um trecho de uma linha só.")
    if op.id == "verificar_prompts_citacoes":
        if not (saida["comandos"] or saida["citacoes"]):
            raise ParametroInvalido("Escolha ao menos uma das duas conferências.")
        vieram = {n for n in ("arquivo", "texto") if (v := dados.get(n)) and (not isinstance(v, str) or v.strip())}
        if vieram != {saida["origem"]} - {"acervo"}:
            raise ParametroInvalido({"acervo": "Para verificar um arquivo do computador ou um texto colado, diga isso em “O que verificar”.",
                                     "arquivo": "Escolha o arquivo do computador, e só ele.", "texto": "Cole o texto a verificar, e só ele."}[saida["origem"]])
    if op.id == "bates_varios":
        for nome in ("prefixo", "sufixo"):
            v = saida[nome]
            if "#" in v or ">>" in v or not v.isprintable() or not v.encode("cp1252", "ignore").decode("cp1252") == v:
                raise ParametroInvalido(f"O {nome} aceita letras, números e sinais comuns, sem “#” nem “>>”.")
    return saida


def _sem_meio_par(v: Any) -> Any:
    """Texto cortado no meio de um emoji chega com meio caractere, que não cabe em UTF-8 e derrubaria o pedido ao ser gravado."""
    if isinstance(v, str) and not v.isascii():
        return v.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(v, list):
        return [_sem_meio_par(x) for x in v]
    if isinstance(v, dict):
        return {k: _sem_meio_par(x) for k, x in v.items()}
    return v


def _impossivel(v: Any) -> bool:
    """1e999, NaN e inteiros que campo nenhum usa: o JSON aceita, e a conta com eles derruba o pedido ou passa por qualquer limite."""
    if isinstance(v, float):
        return not math.isfinite(v)
    if isinstance(v, int):
        return abs(v) > 2 ** 53
    if isinstance(v, (list, dict)):
        return any(map(_impossivel, v.values() if isinstance(v, dict) else v))
    return False


def _converter(p: Param, v: Any) -> Any:
    erro = ParametroInvalido(f"Valor inválido para “{p.rotulo}”.")
    if _impossivel(v):
        raise erro
    if p.tipo == "booleano":
        if isinstance(v, bool):
            return v
        if isinstance(v, str) and v.lower() in ("true", "false", "sim", "não", "nao", "1", "0"):
            return v.lower() in ("true", "sim", "1")
        raise erro
    if p.tipo in ("inteiro", "numero", "anexo"):
        try:
            n = float(v) if p.tipo == "numero" else int(v)
        except (TypeError, ValueError):
            raise erro from None
        if isinstance(v, bool) or _impossivel(n) or (p.minimo is not None and n < p.minimo) or (p.maximo is not None and n > p.maximo):
            raise erro
        return n
    if p.tipo in ("certificado", "certificado_token", "automacao", "leitura_ocr", "leitura_paragrafos", "proposta_ia"):  # identificador; dono (e o resto) conferidos na API
        try:
            return str(uuid.UUID(str(v)))
        except ValueError:
            raise erro from None
    if p.tipo == "imagem":  # PNG/JPEG em base64; só o cabeçalho é lido (tamanho e dimensões limitados)
        try:
            img = imagens.de_texto(v)
        except imagens.ImagemInvalida as e:
            raise ParametroInvalido(f"“{p.rotulo}”: {e}") from None
        return base64.b64encode(img.dados).decode("ascii")
    if p.tipo == "cor":
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(v)):
            raise erro
        return str(v).lower()
    if p.tipo == "opcao":
        v = str(int(v) if isinstance(v, float) and v.is_integer() else v)
        v = dict(p.apelidos).get(v, v)
        if v not in {o for o, _ in p.opcoes}:
            raise erro
        return v
    if p.tipo == "nome_arquivo":
        try:
            return anexos.validar_nome(v)
        except anexos.PedidoInvalido as e:
            raise ParametroInvalido(f"“{p.rotulo}”: {e}") from None
    if p.tipo == "multiplas":
        if isinstance(v, str):
            v = [v]
        if v == [] and not p.obrigatorio and p.padrao is None:
            return []
        if not isinstance(v, list) or not v or any(str(i) not in {o for o, _ in p.opcoes} for i in v):
            raise erro
        return [str(i) for i in v]
    if p.tipo == "paginas":
        v = str(v)
        if not _PAGINAS.fullmatch(v) or len(v) > 500:
            raise ParametroInvalido(f"“{p.rotulo}”: use números e intervalos, como 1,3-5, ou 8- (da 8 até o fim), pares, ímpares e todas.")
        v = re.sub(r"\s+", "", v).lower().replace("í", "i")
        return "all" if v == "todas" else v
    if p.tipo in ESTRUTURADOS:
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                raise erro from None
            if _impossivel(v):
                raise erro
        try:
            return _ESTRUTURADOS[p.tipo](p, v)
        except (formularios.ValorInvalido, anexos.PedidoInvalido, revisao_ocr.CorrecaoInvalida, paragrafos.EdicaoInvalida, desenhos.DesenhoInvalido) as e:
            raise ParametroInvalido(f"“{p.rotulo}”: {e}") from None
    if p.tipo in ("texto", "texto_longo", "campo_assinatura"):
        if not isinstance(v, str):
            raise erro
        if p.maximo is not None and len(v) > p.maximo:
            raise ParametroInvalido(f"“{p.rotulo}” é longo demais.")
        if "\x00" in v:
            raise erro
        return v
    raise erro


def _inteiro(v: Any, minimo: int, maximo: int) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if minimo <= n <= maximo and float(v) == n else None


def _marcadores(p: Param, v: Any) -> list[dict]:
    erro = ParametroInvalido(f"“{p.rotulo}”: use uma lista de {{titulo, pagina, filhos}}.")
    total = 0

    def norm(lista: Any, nivel: int) -> list[dict]:
        nonlocal total
        if not isinstance(lista, list) or nivel > 8:
            raise erro
        saida = []
        for item in lista:
            total += 1
            if total > 2000 or not isinstance(item, dict) or set(item) - {"titulo", "pagina", "filhos"}:
                raise erro
            titulo, pagina = item.get("titulo"), _inteiro(item.get("pagina"), 1, 100_000)
            if not isinstance(titulo, str) or not titulo.strip() or len(titulo) > 300 or "\x00" in titulo or pagina is None:
                raise erro
            saida.append({"titulo": titulo.strip(), "pagina": pagina, "filhos": norm(item.get("filhos") or [], nivel + 1)})
        return saida

    return norm(v, 0)


def _regioes(p: Param, v: Any) -> list[dict]:
    erro = ParametroInvalido(f"“{p.rotulo}”: cada área precisa de página e de x, y, largura e altura entre 0 e 1.")
    if v == [] and not p.obrigatorio:
        return []
    if not isinstance(v, list) or not v or len(v) > 500:
        raise erro
    if p.maximo is not None and len(v) > p.maximo:
        raise ParametroInvalido(f"“{p.rotulo}”: use no máximo {p.maximo:g} área(s).")
    saida = []
    for r in v:
        if not isinstance(r, dict) or set(r) - {"pagina", "x", "y", "largura", "altura"}:
            raise erro
        pagina = _inteiro(r.get("pagina"), 1, 100_000)
        try:
            x, y, w, h = (float(r[k]) for k in ("x", "y", "largura", "altura"))
        except (KeyError, TypeError, ValueError):
            raise erro from None
        if pagina is None or any(isinstance(r[k], bool) for k in ("x", "y", "largura", "altura")):
            raise erro
        if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1 and x + w <= 1.0001 and y + h <= 1.0001):
            raise erro
        saida.append({"pagina": pagina, "x": x, "y": y, "largura": min(w, 1 - x), "altura": min(h, 1 - y)})
    return saida


def _plano(p: Param, v: Any) -> list[dict]:
    erro = ParametroInvalido(f"“{p.rotulo}”: use uma lista de {{pagina, rotacao}} com rotação 0, 90, 180 ou 270.")
    if not isinstance(v, list) or not v or len(v) > 10_000:
        raise erro
    saida = []
    for item in v:
        if not isinstance(item, dict) or set(item) - {"pagina", "rotacao"}:
            raise erro
        pagina = _inteiro(item.get("pagina"), 1, 100_000)
        rotacao = _inteiro(item.get("rotacao", 0), 0, 270)
        if pagina is None or rotacao not in (0, 90, 180, 270):
            raise erro
        saida.append({"pagina": pagina, "rotacao": rotacao})
    return saida


def _arquivo_avulso(p: Param, v: Any) -> dict:
    """Um arquivo que vem no pedido, em base64, e não vira documento da plataforma."""
    from .servicos import nome_seguro_arquivo

    if not isinstance(v, dict) or set(v) != {"nome", "conteudo"} or not all(isinstance(x, str) for x in v.values()):
        raise ParametroInvalido(f"“{p.rotulo}”: mande o nome e o conteúdo em base64.")
    if len(v["conteudo"]) * 3 // 4 > anexos.MAX_TOTAL + 4:
        raise ParametroInvalido(f"“{p.rotulo}”: o arquivo passa de {anexos.MAX_TOTAL // (1024 * 1024)} MB. Se for um PDF, envie-o à plataforma e verifique por lá.")
    try:
        dados = base64.b64decode(v["conteudo"], validate=True)
    except ValueError:
        raise ParametroInvalido(f"“{p.rotulo}”: o conteúdo não está em base64 válido.") from None
    if not dados:
        raise ParametroInvalido(f"“{p.rotulo}”: o arquivo está vazio.")
    return {"nome": nome_seguro_arquivo(v["nome"], "arquivo"), "conteudo": v["conteudo"]}


_ESTRUTURADOS = {"marcadores": _marcadores, "regioes": _regioes, "plano_paginas": _plano,
                 "campos_valores": lambda p, v: formularios.validar_valores(v), "campos_novos": lambda p, v: formularios.validar_novos(v),
                 "campos_alteracoes": lambda p, v: formularios.validar_alteracoes(v),
                 "arquivos": lambda p, v: anexos.validar_arquivos(v), "anexos": lambda p, v: anexos.validar_numeros(v),
                 "correcoes_ocr": lambda p, v: revisao_ocr.validar_correcoes(v),
                 "edicoes_paragrafos": lambda p, v: paragrafos.validar_edicoes(v), "desenhos": lambda p, v: desenhos.validar(v),
                 "arquivo_avulso": _arquivo_avulso}
ESTRUTURADOS = frozenset(_ESTRUTURADOS)  # listas e dicionários: viram JSON quando selados na fila


def _para_nucleo_marcadores(lista: list[dict]) -> list[dict]:
    return [{"title": m["titulo"], "pageNumber": m["pagina"], "children": _para_nucleo_marcadores(m["filhos"])} for m in lista]


def campos_nucleo(op: Operacao, params: dict) -> list[tuple[str, str]]:
    campos = list(op.fixos)
    for p in op.parametros:
        if p.campo is None or p.nome not in params:
            continue
        v = params[p.nome]
        if p.tipo == "booleano":
            campos.append((p.campo, "true" if v else "false"))
        elif p.tipo == "marcadores":
            campos.append((p.campo, json.dumps(_para_nucleo_marcadores(v), ensure_ascii=False)))
        elif p.tipo == "multiplas":
            campos.extend((p.campo, str(i)) for i in v)
        elif v == "" and p.tipo in ("texto", "texto_longo", "paginas"):
            continue  # vazio = padrão do núcleo (ex.: todas as páginas)
        else:
            campos.append((p.campo, dict(p.no_nucleo).get(str(v), str(v))))
    return campos


def sigilosos(op: Operacao) -> set[str]:
    return {p.nome for p in op.parametros if p.sigiloso}


def selar_valor(valor: Any) -> str:
    return valor if isinstance(valor, str) else json.dumps(valor, ensure_ascii=False)


def abrir_valor(op: Operacao, nome: str, texto: str) -> Any:
    return json.loads(texto) if any(p.nome == nome and p.tipo in ESTRUTURADOS for p in op.parametros) else texto
