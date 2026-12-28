"""Sinais de texto sem revisão (VER-01, ADR 92): sobra de ferramenta de IA, campo de modelo vazio, marcação sem converter e data que não existe.

Não dizem quem escreveu nem se o conteúdo presta: são o que uma leitura de revisão teria tirado. Só fica aqui a expressão que não acusa texto
comum: em 22 milhões de letras de leis, súmulas, acórdãos e publicações, os únicos acusados foram três datas digitadas errado. As letras são
comparadas sem acento, uma a uma, para que cada achado volte ao lugar dele no documento. Toda repetição é limitada.
"""
from __future__ import annotations

import re
from calendar import monthrange
from collections.abc import Callable, Iterator
from dataclasses import replace
from functools import lru_cache
from heapq import merge

from .citacoes import _LETRAS, _MESES, _ano, _minusculas
from .modelo import Fluxo, Leitura, recorte

MAX_TRECHOS = 6             # diferentes, mostrados de cada sinal
MAX_DIFERENTES = 1000       # daí em diante não se contam mais, para não guardar milhões de trechos
SINAIS = {                  # código: (título, explicação)
    "marca_de_ia": ("Frase ou marca de ferramenta de IA",
                    "É o que essas ferramentas dizem de si mesmas ou deixam em links e notas. Reveja o trecho e confira com mais cuidado as citações."),
    "conversa_com_ia": ("Frase comum em resposta de assistente de IA",
                        "Costuma sobrar quando se copia a resposta inteira. Se for a mensagem de uma pessoa, transcrita no documento, não há o que corrigir."),
    "campo_vazio": ("Espaço de modelo sem preencher",
                    "Parece um campo que devia ter sido trocado pelo dado. Em documento sem os nomes das partes, pode ser de propósito."),
    "marcacao": ("Marcação que não virou formatação", "Asteriscos e cerquilhas assim costumam vir de texto copiado de um assistente de IA."),
    "data_impossivel": ("Data que não existe no calendário", "Confira o dia e o mês no documento de origem."),
}


def _re(*formas: str) -> re.Pattern[str]:
    """Junta as formas; onde há espaço, o documento pode ter mais de um ou o fim da linha."""
    return re.compile("|".join(formas).replace(" ", r"\s{1,4}"))


_FEITA_DE_IA = r"(?:de |com |baseado em |baseada em )(?:ia|inteligencia artificial)"
# "de IA", "desenvolvida pela OpenAI": o que pode vir entre o nome e a primeira pessoa. Ela vem logo depois: mais adiante, "meu" e "fui" são de
# quem escreve a peça sobre o programa.
_QUALIFICA = r"(?: (?:de ia|de inteligencia artificial|de grande porte|(?:desenvolvid|treinad|criad)[oa] (?:pel[oa]|por) [a-z]{1,20})){0,2}"
_NAO_FAZ = r"nao (?:posso|tenho|consigo|possuo|sou|forneco|ofereco|estou)"
_NOME_DE_CAMPO = (r"(?:nome|numero|data|valor|endereco|cpf|cnpj|rg|oab|qualificacao|cidade|comarca|vara|profissao|nacionalidade|estado civil|local|"
                  r"assinatura|dados)\b")
_ARTIGO = r"(?:aqui|o|a|os|as|um|uma|seu|sua)"
# Com número de documento, valor ou data depois do nome, o campo já foi preenchido; com número romano, é título ("[PARTE II]").
_JA_PREENCHIDO = (r"(?i:(?![^\[\]<>\n]{0,60}?(?:[0-9][.,/-]?[0-9][.,/-]?[0-9]|r\$\s?[0-9]))"
                  r"(?![\s:]{0,3}(?=[ivxl]{0,7}[iv])[ivxl]{1,8}\s?\]))")
# As formas de cada expressão começam todas do mesmo jeito (na borda de uma palavra, ou por um sinal certo): misturar começos deixa a busca dez vezes
# mais lenta. O grupo "abre" é de frase que só é do assistente quando abre a fala: "o direito é claro. Segue…" e "informei que não posso…" são de
# quem escreve.
_EXPRESSOES = {
    "marca_de_ia": (_re(
        # o programa falando de si
        r"\b(?:como|enquanto|sendo|por ser) (?:apenas )?(?:um |uma )?(?:modelo de linguagem|(?:assistente|modelo|sistema|programa|ferramenta) " + _FEITA_DE_IA
        + r")\b" + _QUALIFICA + r"(?:,? (?:eu|" + _NAO_FAZ + r"|posso|fui)|, (?:minhas?|meus?))\b",
        r"\b(?:como|enquanto|sendo|por ser) (?:um |uma )?(?:ia|inteligencia artificial|assistente (?:virtual|digital))\b" + _QUALIFICA
        + r",? (?:eu )?(?:" + _NAO_FAZ + r"|minhas?|meus?|fui treinad[oa])\b",
        r"\bsou (?:apenas |so |somente )?(?:um |uma )(?:modelo de linguagem|(?:assistente|modelo|programa|ferramenta) " + _FEITA_DE_IA
        + r"|inteligencia artificial|ia)\b",
        # "Claude" também é nome de gente: só conta seguido do que ele é
        r"\bsou(?<!nao.sou) o (?:chatgpt|gemini|copilot|claude,? (?:um |uma )?(?:modelo|assistente|ia|inteligencia artificial))\b",
        # até onde ele sabe
        r"\bminha data de corte\b", r"\bdata de corte d[eo]s? (?:meus? conhecimentos?|meu treinamento)\b",
        r"\bate (?:a )?(?:data d[aeo] )?(?:minha ultima atualizacao|meu ultimo treinamento)\b", r"\bate a data d[eo] meu conhecimento\b(?! d[eoa]s? )",
        r"\bnao tenho acesso (?:direto )?a(?:os?|s)? (?:informacoes|dados|bases? de dados|bancos? de dados|sistemas|processos)\b[^.;\n]{0,50}?\bem tempo real\b",
        r"\bnao (?:posso|consigo) (?:acessar|consultar|navegar|pesquisar|verificar) "
        r"(?:informacoes|dados|[^.;\n]{0,40}?\b(?:processos|tribunal|tribunais|bases? de dados|bancos? de dados|internet))\b[^.;\n]{0,60}?\bem tempo real\b",
        r"\b(?P<abre>(?:(?:desculpe|lamento),? mas )?(?:eu )?nao posso (?:fornecer|oferecer|prestar|dar) (?:um |uma )?"
        r"(?:aconselhamento|consultoria|assessoria|orientacao|conselhos?) (?:juridic|legal|legais|medic))",
        # conversa compartilhada
        r"\b(?:(?:chatgpt\.com|chat\.openai\.com|gemini\.google\.com|g\.co/gemini|claude\.ai)/share|copilot\.microsoft\.com/shares)/[a-z0-9]",
        # o mesmo em inglês
        r"\bas an ai(?: language model| assistant)?,? i\b", r"\bas an ai language model\b", r"\bas a large language model\b",
        r"\bmy knowledge cut-?off\b", r"\bas of my last (?:knowledge )?(?:update|training)\b",
        r"\b(?:cite)?turn[0-9]{1,3}(?:search|view|news|file|fetch|image)[0-9]{1,3}\b"),
        # o que a ferramenta deixa no texto e nos endereços
        _re(r"contentreference\[oaicite[^\]\n]{0,20}\](?:\{index=[0-9]{1,3}\})?"), _re(r"oaicite\b"), _re(r"【[^】\n]{0,40}†[^】\n]{0,80}】"),
        _re(r"\[cite(?:_start|:\s?[0-9]{1,4}(?:,\s?[0-9]{1,4}){0,30})\]"),
        _re(r"sandbox:/mnt/data\b"), _re(r"utm_source=(?:chatgpt|openai|copilot|perplexity|gemini|claude)\b")),
    "conversa_com_ia": (_re(
        r"\b(?P<abre>(?:claro|certamente|com certeza|perfeito|otimo|entendido)\s?[!,.] "
        r"(?:aqui (?:esta|estao|vai|segue(?!-))|segue(?!-)|abaixo (?:esta|segue(?!-)))\b)",
        r"\baqui esta (?:a|o|uma|um) (?:sua |seu )?(?:versao|minuta|sugestao|modelo|peticao|texto|peca|resumo|proposta|rascunho|contestacao|recurso|parecer|"
        r"analise|contrato|clausula|tabela|lista)\b[^.\n]{0,80}?(?:\b(?:revisad|atualizad|complet|ajustad|reescrit|corrigid|melhorad|adaptad|solicitad|"
        r"reformulad|detalhad)[oa]|:[ \t]{0,4}\n)",
        r"\bespero que (?:isso|isto|esta [a-z]{1,15}|este [a-z]{1,15}|o texto|a minuta) (?:te |lhe )?(?:ajude|seja util)\b",
        r"\b(?:posso|poderia) (?:te |lhe )?ajudar (?:em|com) mais (?:alguma coisa|algo)\b",
        r"\bse (?:voce )?(?:quiser|desejar|preferir|precisar),? (?:eu )?(?:tambem )?posso (?:tambem )?(?:adaptar|ajustar|elaborar|gerar|transformar|preparar|"
        r"redigir|revisar|resumir|reescrever|complementar|aprofundar|formatar|converter|acrescentar|detalhar|refinar|personalizar|incluir|criar|montar)\b",
        r"\b(?:deseja|gostaria|quer|prefere) que eu (?:adapte|ajuste|elabore|gere|transforme|prepare|redija|revise|resuma|reescreva|complemente|aprofunde|"
        r"formate|converta|acrescente|detalhe|refine|personalize|inclua|crie|monte)\b"),),
    "campo_vazio": (
        # "[Informe de Rendimentos]" é título: depois de "informe" e "complete", só artigo ou nome de campo
        _re(r"[\[<{]\s?(?:(?:inserir|insira|preencher|preencha|incluir|inclua|indicar|indique|colocar|coloque|descrever|descreva|substituir|substitua|"
            r"adicionar|adicione|especificar|especifique)\b|(?:informar|informe|completar|complete) (?=" + _ARTIGO + r"\b|" + _NOME_DE_CAMPO
            + r"))[^\[\]<>{}\n]{0,120}[\]>}]"),
        _re(r"\((?:inserir|insira) (?:" + _ARTIGO + r" )?(?:aqui\b|" + _NOME_DE_CAMPO + r")[^()\n]{0,120}\)"),
        _re(r"\[\s?(?:(?:seu|sua) )?(?:(?:nome|numero|n[o.]{1,2}|data|valor|endereco|cpf|cnpj|cpf/cnpj|rg|oab|qualificacao)"
            r"(?: (?:completo|completa|por extenso))?" + _JA_PREENCHIDO
            + r"(?: d[aeo]s? [^\[\]\n]{1,60})?|cidade(?:/(?:uf|estado)| e estado)?|comarca|vara|oab/[a-z]{2}|profissao|nacionalidade|estado civil)\s?\]"),
        _re(r"\[\s?(?:[●•]{1,3}|x{2,}|_{2,}|dd/mm/aaaa)\s?\]"),
        _re(r"\{\{(?=[^{}\n]{0,57}?[a-z]{3})(?:(?![0-9]{3})[^{}\n]){1,60}\}\}"),            # "{{a}}" é de fórmula
        _re(r"lorem ipsum\b"), _re(r"r\$\s?x{2,}[x.,]{0,20}"), _re(r"xx/xx/(?:x{2,4}|[0-9]{4})\b")),
    # Os ** de CPF mascarado, potência, nota de tabela e código vêm colados em número, parêntese ou outro asterisco.
    "marcacao": (_re(r"\*\*(?<![^\W_]\*\*)(?<![()*]\*\*)(?=[^\W\d_]|[\"'“‘\[]|[0-9][^*\n]{0,116}?[^\W\d_])[^*\n]{0,118}[^\s*]\*\*(?![^\W_]|\*)"),
                 _re(r"##(?<![^\n]##)#{0,2} (?=[^\W\d_])")),
}
# Um número trocado por X, inteiro: assim um campo conta uma vez só, e o número mascarado de propósito, que traz algarismos, fica de fora.
_MASCARA = re.compile(r"xx(?<![a-z]xx)x*+(?![a-wyz_])(?:(?:[./ -]|\) ?| \()?(?>x+|[0-9]+)(?![a-wyz_])){0,40}+")
# A data numérica com ano de dois algarismos, só com barra.
_DATA = _re(r"[0-9](?<![0-9/.-][0-9])(?<![0-9],[0-9])[0-9]?([/.-])([0-9]{1,2})\1((?:1[89]|2[01])[0-9]{2}|(?<=/)[0-9]{2})(?![0-9]|[/.-][0-9])")
_DATA_ISO = _re(r"([12](?<![0-9/.,-][12])[0-9]{3})-([0-9]{2})-([0-9]{2})(?![0-9]|[/.-][0-9])")
# Antes do dia não pode haver centavos ("R$ 1.234,35 de março").
_DATA_POR_EXTENSO = _re(r"[0-9](?<![0-9][0-9])(?<![0-9][,./-][0-9])[0-9]?(?:o?\.? de |/)(" + "|".join(_MESES)
                        + r")(?: de |/)((?:1\.?[89]|2\.?[01])[0-9]{2})(?![0-9]|[.,][0-9])")
# Em maiúsculas, o campo pode ser de qualquer pessoa ou dado do processo: em minúsculas, "[réu]" é quem transcreve explicando de quem se fala.
_CAMPOS = (
    r"(?:(?:SEU|SUA) )?(?:NOME|CLIENTE|AUTORA?|REU|REQUERENTE|REQUERID[OA]|RECLAMANTE|RECLAMAD[OA]|EXEQUENTE|EXECUTAD[OA]|CONTRATANTE|CONTRATAD[OA]|"
    r"LOCADORA?|LOCATARI[OA]|PARTE|DATA|DIA|MES|ANO|NUMERO|N[Oo.]{1,2}|ENDERECO|CEP|CPF|CNPJ|RG|VALOR|QUANTIA|CIDADE|MUNICIPIO|COMARCA|VARA|FORO|"
    r"ESTADO|UF|ADVOGAD[OA]|OAB|PROCESSO|LOCAL|PROFISSAO|NACIONALIDADE|QUALIFICACAO|E-?MAIL|TELEFONE|BANCO|AGENCIA|CONTA|EMPRESA|RAZAO SOCIAL)\b")
_CAMPO_MAIUSCULO = re.compile(r"\[\s?" + _CAMPOS + _JA_PREENCHIDO + r"[^\[\]\na-z]{0,60}\]")
# Entre < e >, a etiqueta de um XML ("<CNPJ>") não tem espaço: o campo de modelo tem.
_CAMPO_ANGULAR = re.compile(r"<" + _CAMPOS + r"(?= )" + _JA_PREENCHIDO + r"[^<>\[\]\na-z]{1,60}>")
# "Boletim nº 35 de março de 2020" e "Contrato nº 32/05/2023" não são datas
_NUMERO_DE_ALGO = re.compile(r"\b(?:n[o.]{0,2}|numero|edicao|volume|vol\.|informativo|boletim|contrato|portaria|oficio|ata)\s?$")


def procurar(leitura: Leitura) -> list[dict]:
    """Um item por sinal: {"codigo", "titulo", "explicacao", "quantos", "diferentes", "paginas", "trechos"}. O texto escondido já tem alerta próprio e
    não entra. O endereço dos links é olhado à parte, para não grudar na frase, e só pela marca: é nele que a ferramenta deixa o nome."""
    visto = Fluxo(t for t in leitura.trechos if not t.escondido and t.camada != "link")
    enderecos = Fluxo(replace(t, antes="\n\n") for t in leitura.trechos if t.camada == "link")
    no_texto = _sinais(visto.texto, leitura.formato)
    nos_enderecos = {"marca_de_ia": _sinais(enderecos.texto, leitura.formato)["marca_de_ia"]}
    return [item for codigo in SINAIS
            if (item := _item(codigo, ((visto, no_texto.get(codigo, ())), (enderecos, nos_enderecos.get(codigo, ())))))]


def _sinais(texto: str, formato: str) -> dict[str, list[Iterator[tuple[int, int]]]]:
    """Onde cada sinal aparece; nada é procurado antes de ser pedido."""
    caixa = texto.translate(_LETRAS)
    baixo = _minusculas(caixa)
    lugares = {codigo: [_lugares(e, baixo, caixa) for e in expressoes] for codigo, expressoes in _EXPRESSOES.items()
               if codigo != "marcacao" or formato not in ("markdown", "json")}
    lugares["campo_vazio"] += [_lugares(_CAMPO_MAIUSCULO, caixa, caixa), _lugares(_CAMPO_ANGULAR, caixa, caixa), _mascaras(baixo)]
    lugares["data_impossivel"] = [_datas_impossiveis(baixo), _datas_iso_impossiveis(baixo), _datas_por_extenso_impossiveis(baixo)]
    return lugares


def _lugares(expressao: re.Pattern[str], texto: str, caixa: str) -> Iterator[tuple[int, int]]:
    return (m.span() for m in expressao.finditer(texto) if m.lastgroup != "abre" or _abre_frase(caixa, m.start()))


def _abre_frase(caixa: str, ini: int) -> bool:
    """No começo do texto ou depois de um ponto. Numa linha nova sem ponto antes, só com maiúscula: senão é a frase de cima que continua."""
    antes = caixa[max(0, ini - 40):ini].rstrip(" \"'“‘*>#-")
    frase = antes.rstrip()
    return not frase or frase[-1] in ".!?" or antes.endswith("\n") and caixa[ini].isupper()


def _mascaras(baixo: str) -> Iterator[tuple[int, int]]:
    for m in _MASCARA.finditer(baixo):
        if ("xxxx" in m[0] or "xxx.xxx.xxx-xx" in m[0]) and not re.search("[0-9]", m[0]) \
                and not re.search(r"[0-9](?:[./ -]|\) ?)?$", baixo[max(0, m.start() - 3):m.start()]):
            yield m.span()


def _item(codigo: str, onde: tuple[tuple[Fluxo, list[Iterator[tuple[int, int]]]], ...]) -> dict | None:
    quantos, paginas, trechos = 0, set(), {}                    # o dicionário guarda os diferentes, na ordem em que aparecem
    aparar = lru_cache(MAX_DIFERENTES)(recorte)                 # a mesma linha, repetida milhares de vezes, é aparada uma vez só
    for fluxo, lugares in onde:
        ate = 0
        for ini, fim in merge(*lugares):
            if ini < ate:                                       # o mesmo pedaço, achado por outra expressão
                continue
            quantos, ate = quantos + 1, fim
            paginas |= {t.pagina for t, _, _ in fluxo.em(ini, fim)} - {None}
            if len(trechos) < MAX_DIFERENTES:
                trechos[_com_a_linha(aparar, fluxo.texto, ini, fim)] = None
    if not quantos:
        return None
    titulo, explicacao = SINAIS[codigo]
    return {"codigo": codigo, "titulo": titulo, "explicacao": explicacao, "quantos": quantos, "diferentes": len(trechos), "paginas": sorted(paginas),
            "trechos": list(trechos)[:MAX_TRECHOS]}


def _com_a_linha(aparar: Callable[..., str], texto: str, ini: int, fim: int) -> str:
    """O achado com o resto da linha dele: o que está nas outras linhas pode ser de outro assunto."""
    a = max(texto.rfind("\n", max(0, ini - 200), ini) + 1, ini - 200, 0)
    b = texto.find("\n", fim, fim + 200)
    return aparar(texto[a:b if b >= 0 else fim + 200], ini - a, fim - a, 40)


def _existe(dia: int, mes: int, ano: int) -> bool:
    return 1 <= mes <= 12 and 1 <= dia <= monthrange(ano, mes)[1]


def _numeracao(baixo: str, ini: int) -> bool:
    return bool(_NUMERO_DE_ALGO.search(baixo, max(0, ini - 16), ini))


def _datas_impossiveis(baixo: str) -> Iterator[tuple[int, int]]:
    for m in _DATA.finditer(baixo):
        dia, mes, ano = int(m[0].partition(m[1])[0]), int(m[2]), _ano(m[3])
        if _existe(dia, mes, ano) or dia == mes == 0:               # 00/00/2024 é o que um sistema imprime quando não há data
            continue
        if dia > 39 or mes > 39 or mes > 12 >= dia:                 # número de outra coisa, ou data escrita à americana
            continue
        if len(m[3]) == 2 and not 1 <= mes <= 12:                   # "31/32/33" é uma sequência
            continue
        if (m[1] == "/" or 28 < dia <= 31 and mes) and not _numeracao(baixo, m.start()):   # com ponto ou traço, pode ser numeração
            yield m.span()


def _datas_iso_impossiveis(baixo: str) -> Iterator[tuple[int, int]]:
    for m in _DATA_ISO.finditer(baixo):
        ano, mes, dia = int(m[1]), int(m[2]), int(m[3])
        if 1800 <= ano < 2200 and 1 <= mes <= 12 and dia <= 39 and not _existe(dia, mes, ano) and not _numeracao(baixo, m.start()):
            yield m.span()


def _datas_por_extenso_impossiveis(baixo: str) -> Iterator[tuple[int, int]]:
    for m in _DATA_POR_EXTENSO.finditer(baixo):
        dia = int(re.match("[0-9]+", m[0])[0])
        if dia <= 39 and not _existe(dia, _MESES[m[1]], int(m[2].replace(".", ""))) and not _numeracao(baixo, m.start()):
            yield m.span()
