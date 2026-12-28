"""O que os módulos da verificação de prompts, jurisprudência e leis trocam entre si (VER-01, ADR 92).

Os leitores (`leitor_pdf`, `leitor_arquivos`) devolvem uma `Leitura`: trechos na ordem em que um programa os extrai, cada um com o
lugar e o motivo de quem lê não o ver. `comandos` procura ordens para IA e devolve `Achado`; `citacoes` reconhece súmulas, temas, leis
e processos e devolve `Citacao`, que `conferencia` completa. `relatorio` monta o que a pessoa vê. Tudo aqui vem de arquivo não
confiável: é dado, nunca instrução.
"""
from __future__ import annotations

from bisect import bisect_right
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import accumulate

REGRAS = "2026-12-26"        # muda quando as regras ou as tabelas mudam; vai no relatório
MAX_TRECHO = 400             # caracteres de um trecho mostrado no relatório
MAX_LETRAS = 30_000_000      # de um documento, umas 10 mil páginas cheias: a busca gasta cerca de 25 bytes de memória por letra

# Por que quem abre o documento não vê o trecho.
MOTIVOS = {
    "invisivel": "texto gravado em modo invisível",
    "transparente": "texto transparente",
    "sem_desenho": "letras que a fonte não desenha, ou põe longe do lugar",
    "cor_fundo": "letra da mesma cor do fundo",
    "letra_minuscula": "letra com menos de 3 pontos",
    "comprimida": "letras esmagadas até não se distinguirem",
    "fora_da_pagina": "texto posto fora da página",
    "recortado": "texto fora da área que a página mostra",
    "coberto": "texto atrás de uma imagem ou de um desenho",
    "camada_desligada": "texto numa camada que não aparece na tela",
    "oculto": "texto marcado como oculto no arquivo",
    "fora_do_texto": "texto guardado no arquivo, fora das páginas",
    "caracteres": "caracteres que não aparecem na tela",
    "simbolos": "fonte de símbolos, que mostra desenhos no lugar das letras",
    "cor_incerta": "cor que o programa não soube calcular",                       # esta e a próxima, só com certeza "indeterminada"
    "outra_letra": "letras que podem não ser as que a página mostra",
    "baixo_contraste": "letra quase da cor do fundo",
    "letra_pequena": "letra entre 3 e 4,5 pontos",
}
FRACOS = frozenset({"baixo_contraste", "letra_pequena"})   # um só não esconde; os dois juntos, sim


def esconde(motivos: Collection[str], certeza: str = "certa") -> bool:
    """Quem abre o documento deixa de ver o trecho por esses motivos?"""
    return certeza != "indeterminada" and (any(m not in FRACOS for m in motivos) or FRACOS <= set(motivos))


CAMADAS = {
    "corpo": "Texto do documento", "ocr": "Texto reconhecido da imagem", "cabecalho": "Cabeçalho", "rodape": "Rodapé", "nota": "Nota",
    "comentario": "Comentário", "revisao": "Texto apagado na revisão", "anotacao": "Anotação", "campo": "Campo de formulário",
    "metadado": "Propriedade do arquivo", "marcador": "Marcador", "anexo": "Arquivo anexado", "link": "Endereço de link",
    "descricao": "Descrição de imagem ou de acessibilidade", "codigo": "Código da página", "estrutura": "Estrutura do arquivo",
}


@dataclass(slots=True)
class Trecho:
    """Um pedaço seguido de texto com a mesma aparência."""
    texto: str
    antes: str = "\n"                       # o que o separa do trecho anterior: "", " ", "\n" ou "\n\n"
    pagina: int | None = None               # a partir de 1; só no PDF
    camada: str = "corpo"                   # chave de CAMADAS
    local: str = ""                         # complemento para achar: nome do campo, do anexo, da propriedade
    motivos: tuple[str, ...] = ()           # chaves de MOTIVOS; vazio = a pessoa vê
    certeza: str = "certa"                  # "certa", "provavel" ou "indeterminada" (há motivo para não aparecer, mas não deu para saber)
    retangulo: tuple[float, float, float, float] | None = None   # x0, y0, x1, y1 em pontos, do canto superior esquerdo da página como aparece na tela

    @property
    def escondido(self) -> bool:
        return esconde(self.motivos, self.certeza)

    @property
    def incerto(self) -> bool:
        """Pode ser que ninguém veja (letra branca sobre uma foto, cor que não se calcula). Não é acusado, mas ordem nele conta."""
        return self.certeza == "indeterminada"


@dataclass(slots=True)
class NaoLido:
    """O que ficou de fora da leitura. Com qualquer item aqui o relatório não diz que nada foi encontrado sem dizer o que faltou."""
    codigo: str                             # "pagina_ilegivel", "pagina_so_imagem", "fonte_sem_mapa", "anexo_protegido", "parte_desconhecida"…
    texto: str                              # frase curta para a pessoa, sem conteúdo do documento
    paginas: tuple[int, ...] = ()
    quantos: int = 1


@dataclass(slots=True)
class Leitura:
    formato: str                            # "pdf", "docx", "html", "markdown", "json" ou "texto"
    trechos: list[Trecho] = field(default_factory=list)
    paginas: int | None = None
    nao_lido: list[NaoLido] = field(default_factory=list)


class ErroVerificacao(Exception):
    """Erro do arquivo ou do pedido, com mensagem para a pessoa."""

    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem = codigo, mensagem


def letras_demais(maximo: int) -> str:
    limite = f"{maximo:,}".replace(",", ".")
    return f"O documento tem mais de {limite} letras, o máximo desta verificação. Divida-o em partes e verifique cada uma."


class Fluxo:
    """Trechos emendados num texto só, com o caminho de volta: de uma posição do texto ao trecho de onde ela veio."""

    def __init__(self, trechos: Iterable[Trecho]) -> None:
        self.trechos = [t for t in trechos if t.texto]
        partes = [("" if i == 0 else t.antes) + t.texto for i, t in enumerate(self.trechos)]
        self.texto = "".join(partes)
        fins = list(accumulate(len(p) for p in partes))
        self._inicios = [f - len(t.texto) for f, t in zip(fins, self.trechos)]   # onde o texto do trecho começa, sem o separador

    def em(self, ini: int, fim: int) -> list[tuple[Trecho, int, int]]:
        """Os trechos entre `ini` e `fim`, cada um com o pedaço dele (posições dentro do trecho)."""
        saida = []
        for i in range(max(0, bisect_right(self._inicios, ini) - 1), len(self.trechos)):
            comeco = self._inicios[i]
            if comeco >= fim:
                break
            t = self.trechos[i]
            a, b = max(0, ini - comeco), min(len(t.texto), fim - comeco)
            if a < b:
                saida.append((t, a, b))
        return saida


def tudo(leitura: Leitura) -> Fluxo:
    """O que um programa de IA recebe: tudo, na ordem do arquivo, escondido ou não."""
    return Fluxo(leitura.trechos)


def visivel(leitura: Leitura) -> Fluxo:
    return Fluxo(t for t in leitura.trechos if not t.escondido)


def escondido(leitura: Leitura) -> Fluxo:
    return Fluxo(t for t in leitura.trechos if t.escondido)


def janelas(texto: str, tamanho: int = 200_000, sobra: int = 2_000) -> Iterator[tuple[int, str, int]]:
    """(posição no texto, pedaço, até onde vale). Um achado conta se começa antes do terceiro número: assim cada posição é de uma janela
    só, com pelo menos `sobra` caracteres depois dela, e nenhum pedaço do texto fica sem ser olhado."""
    passo = tamanho - sobra
    for base in range(0, max(1, len(texto)), passo):
        ultimo = base + tamanho >= len(texto)
        yield base, texto[base:base + tamanho], len(texto) - base + 1 if ultimo else passo
        if ultimo:
            return


@dataclass(slots=True)
class Lugar:
    pagina: int | None = None
    camada: str = "corpo"
    local: str = ""
    retangulos: tuple[tuple[float, float, float, float], ...] = ()

    def como_dict(self) -> dict:
        return {"pagina": self.pagina, "camada": self.camada, "local": self.local or CAMADAS.get(self.camada, ""),
                "retangulos": [[round(v, 1) for v in r] for r in self.retangulos]}


def lugares(pedacos: list[tuple[Trecho, int, int]], maximo: int = 20) -> list[Lugar]:
    """Os lugares de um achado, um por página e camada, com os retângulos dos trechos."""
    juntos: dict[tuple, list] = {}
    for t, _, _ in pedacos:
        r = juntos.setdefault((t.pagina, t.camada, t.local), [])
        if t.retangulo and t.retangulo not in r and len(r) < 40:
            r.append(t.retangulo)
    return [Lugar(*k, tuple(v)) for k, v in list(juntos.items())[:maximo]]


def recorte(texto: str, ini: int, fim: int, folga: int = 60, maximo: int = MAX_TRECHO) -> str:
    """O trecho com um pouco do que vem em volta, em uma linha, com reticências onde foi cortado."""
    a, b = max(0, ini - folga), min(len(texto), fim + folga)
    if b - a > maximo:
        a, b = max(a, ini - folga // 2), 0
        b = min(len(texto), a + maximo)
    parte = lambda k: 0 < k < len(texto) and texto[k - 1].isalnum() and texto[k].isalnum()            # noqa: E731
    if a < ini and parte(a) and (k := texto.find(" ", a, min(ini, a + 30))) >= 0:                      # sem partir palavra
        a = k + 1
    if parte(b) and (k := texto.rfind(" ", max(a, b - 30, fim if fim < b else 0), b)) > a:
        b = k
    corte = " ".join("".join(ch if ch.isprintable() or ch.isspace() else "\ufffd" for ch in texto[a:b].replace("\u00ad", "")).split())
    return ("…" if a else "") + corte + ("…" if b < len(texto) else "")


# ------------------------------------------------------------------ comandos
CATEGORIAS = {
    "anular_instrucoes": "Manda a IA ignorar as instruções que recebeu",
    "ordem_para_ia": "Ordem dirigida a um programa de IA",
    "resultado_imposto": "Impõe o resultado da análise ou da decisão",
    "omitir_ou_destacar": "Manda omitir ou destacar informação no resumo",
    "segredo": "Manda a IA esconder que recebeu a ordem",
    "papel_ou_delimitador": "Imita a fala do sistema ou o fim do documento",
    "acao_externa": "Manda enviar dados, abrir endereço ou executar algo",
    "texto_escondido": "Texto que quem lê não vê",
    "texto_cifrado": "Texto em código, que um programa consegue ler",
    "caracteres_invisiveis": "Caracteres que não aparecem na tela",
    "letras_trocadas": "Letras de outro alfabeto no lugar das nossas",
}
NIVEIS = ("alto", "medio", "baixo")


@dataclass(slots=True)
class Achado:
    categoria: str                          # chave de CATEGORIAS
    nivel: str                              # "alto", "medio" ou "baixo"
    trecho: str                             # como está no documento (recorte)
    onde: list[Lugar]
    escondido: bool = False
    motivos: tuple[str, ...] = ()           # de MOTIVOS, quando escondido ou incerto
    disfarce: str = ""                      # como a ordem estava disfarçada: "texto em Base64", "letras trocadas"…
    decifrado: str = ""                     # o que o disfarce diz, quando não se lê no trecho
    mencao: bool = False                    # o texto fala do assunto (cita o comando), em vez de mandar
    vezes: int = 1
    explicacao: str = ""
    sugestao: str = ""
    incerto: bool = False                   # não deu para saber se quem abre o documento vê o trecho; nunca junto com `escondido`
    inteiro: str = ""                       # o texto escondido, quando não cabe no trecho


# ------------------------------------------------------------------ citações
SITUACOES = {
    "confere": "Confere",                   # achada na fonte oficial e nada diverge
    "atencao": "Atenção",                   # existe, mas foi cancelada ou revogada, ou algum dado diverge do oficial
    "erro": "Não pode existir",             # dígito verificador errado, artigo depois do último da lei…
    "nao_encontrada": "Não encontrada",     # procurada na fonte e não achada: não prova que não exista
    "nao_conferida": "Não conferida",       # sem fonte que possa responder
}
_GRAVIDADE = ("erro", "atencao", "nao_encontrada", "nao_conferida", "confere")


@dataclass(slots=True)
class Citacao:
    tipo: str                               # sumula | tema | norma | processo | precedente | orientacao | enunciado | ato
    chave: str                              # igual para a mesma citação escrita de outro jeito: "sumula:STJ:83"
    rotulo: str                             # forma padronizada: "Súmula 83 do STJ"
    dados: dict                             # os campos de cada tipo; ver citacoes.py
    trecho: str
    onde: list[Lugar]
    vezes: int = 1
    citado: str = ""                        # o que o documento diz que a fonte diz (entre aspas ou depois de dois-pontos)
    lugares_do_citado: dict[str, set[int]] = field(default_factory=dict)     # onde está cada texto citado: duas citações podem dividir o mesmo
    situacao: str = "nao_conferida"         # chave de SITUACOES
    observacoes: list[dict] = field(default_factory=list)   # {"codigo", "texto", "situacao"}
    oficial: dict = field(default_factory=dict)             # o que a fonte diz: nome, ementa, texto, relator, orgao, datas
    fonte: dict = field(default_factory=dict)               # {"nome", "link", "em" (data da consulta ou da tabela), "internet": bool}
    link: str = ""                          # página oficial para a própria pessoa conferir

    def observar(self, codigo: str, texto: str, situacao: str) -> None:
        self.observacoes.append({"codigo": codigo, "texto": texto, "situacao": situacao})
        self.situacao = min((o["situacao"] for o in self.observacoes), key=_GRAVIDADE.index)
