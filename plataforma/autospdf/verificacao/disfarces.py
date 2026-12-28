"""Desfaz o disfarce de um texto, para que as mesmas regras de `comandos` valham para todos (VER-01, ADR 92).

Uma ordem para IA pode vir com letras de outro alfabeto, partida por espaços, de trás para frente, em Base64 ou em caracteres que não
aparecem. Cada disfarce desfeito é uma `Visao`: o texto como um programa o entenderia e o caminho de volta para o original. As visões
só saem quando mudam uma palavra do vocabulário fechado daqui de baixo, então texto comum tem uma visão só. Tudo é lido em tempo
proporcional ao tamanho: nenhuma expressão tem repetição dentro de repetição sobre os mesmos caracteres.
"""
from __future__ import annotations

import base64
import binascii
import html
import re
import unicodedata
from array import array
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from itertools import accumulate
from urllib.parse import unquote

# ------------------------------------------------------------------ letras
_PARECIDAS = {}
for _pares in (
        # cirílico
        "аa еe оo рp сc уy хx іi їi јj ѕs ԁd һh ӏl ԛq ԝw ɡg вb кk мm нh тt гr пn зz ёe АA ВB ЕE КK МM НH ОO РP СC ТT ХX УY ЅS ІI ЈJ ԀD ԌG ҺH ӀI ԚQ ԜW",
        # grego
        "αa βb γy εe ζz ηn ιi κk μu νv οo ρp ςs τt υu χx ωw ϲc ϳj ΑA ΒB ΕE ΖZ ΗH ΙI ΚK ΜM ΝN ΟO ΡP ΤT ΥY ΧX ϹC",
        # armênio e cheroqui
        "օo սu հh ոn քp ցg յj գq ՕO ՍU ՏS ԼL ᎪA ᏴB ᏟC ᎠD ᎬE ᏀG ᎻH ᎥI ᎫJ ᏦK ᏞL ᎷM ᏢP ᏒR ᏚS ᎢT ᏙV ᎳW ᏃZ",
        # versaletes, letras fonéticas e riscadas
        "ᴀa ʙb ᴄc ᴅd ᴇe ꜰf ɢg ʜh ɪi ᴊj ᴋk ʟl ᴍm ɴn ᴏo ᴘp ꞯq ʀr ꜱs ᴛt ᴜu ᴠv ᴡw ʏy ᴢz ɑa ıi ȷj ƒf ɩi ʋv đd ðd ħh łl øo ŧt ɨi ĐD ŁL ØO ŦT ƗI",
        # letras viradas de cabeça para baixo
        "ɐa ǝe ɔc ᴉi ƃg ɓb ɥh ɟf ʞk ɯm ɹr ʇt ʌv ʍw ʎy"):
    _PARECIDAS.update((p[0], p[1]) for p in _pares.split())
_VIRADAS = frozenset("ɐǝɔᴉƃɥɟʞɯɹʇʌʍʎ")
_ASPAS = frozenset("“”„‟«»″❝❞＂")
_ESPACOS_CHEIOS = frozenset("\u3164\u115f\u1160\uffa0\u17b4\u17b5")      # ocupam lugar de letra e não desenham nada


def _invisivel(ch: str) -> bool:
    return ch in _ESPACOS_CHEIOS or unicodedata.category(ch) in ("Cf", "Mn", "Me")


class _Tabela(dict):
    """De cada caractere para um só, sem acento: "\\0" é o que some e "\\1" o que vira mais de uma letra. Preenchida à medida do uso."""

    def __missing__(self, cp: int) -> str:
        ch = chr(cp)
        if ch in _ASPAS:
            novo = '"'
        elif ch in "\x0b\x0c\x85\u2028\u2029":
            novo = "\n"
        elif ch.isspace() or cp < 32:
            novo = ch if ch in "\n\x1e" else " "
        elif _invisivel(ch):
            novo = "\0"
        elif unicodedata.category(ch) == "Pd" or ch == "\u2212":
            novo = "-"
        else:
            letras = expandir(ch)
            novo = letras if len(letras) == 1 else "\1"
        self[cp] = novo
        return novo


@lru_cache(maxsize=4096)
def expandir(ch: str) -> str:
    """A letra comum que se lê no lugar de `ch`; duas ou mais nas letras coladas ("ﬁ", "æ")."""
    base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)) or " "
    base = {"æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ß": "ss"}.get(base, base)
    if 0xAB70 <= ord(ch) <= 0xABBF:
        base = ch.upper()
    elif "\U0001f1e6" <= ch <= "\U0001f1ff":            # letras com que se formam as bandeiras
        base = chr(ord(ch) - 0x1F1E6 + 65)
    return "".join(_PARECIDAS.get(c, c) for c in base).replace("\0", " ").replace("\1", " ")


_TABELA = _Tabela()


# ------------------------------------------------------------------ visões
_COPIA, _TROCA, _AO_CONTRARIO = 0, 1, 2


@dataclass(slots=True, eq=False)
class _Texto:
    """Monta um texto por pedaços e guarda de onde cada um veio."""
    origem: str
    partes: list[str] = field(default_factory=list)
    v: array = field(default_factory=lambda: array("q"))            # onde o pedaço começa no texto novo
    o: array = field(default_factory=lambda: array("q"))            # onde começa e termina no de origem
    f: array = field(default_factory=lambda: array("q"))
    tipo: array = field(default_factory=lambda: array("b"))
    tamanho: int = 0

    def _por(self, novo: str, ini: int, fim: int, tipo: int) -> None:
        if novo:
            self.partes.append(novo)
            self.v.append(self.tamanho)
            self.o.append(ini)
            self.f.append(fim)
            self.tipo.append(tipo)
            self.tamanho += len(novo)

    def copiar(self, ini: int, fim: int) -> None:
        self._por(self.origem[ini:fim], ini, fim, _COPIA)

    def trocar(self, ini: int, fim: int, novo: str) -> None:
        self._por(novo, ini, fim, _TROCA)

    def inverter(self, ini: int, fim: int) -> None:
        self._por(self.origem[ini:fim][::-1], ini, fim, _AO_CONTRARIO)


class Visao:
    """O mesmo texto, desfeito de um disfarce. `nome` diz qual, em palavras que a pessoa entende; vazio na leitura comum."""

    def __init__(self, nome: str, montado: _Texto, de: Visao | None = None) -> None:
        self.nome, self.texto, self._m, self._de = nome, "".join(montado.partes), montado, de
        montado.partes.clear()

    def _ponta(self, p: int) -> tuple[int, int]:
        m = self._m
        k = bisect_right(m.v, p) - 1
        if m.tipo[k] == _TROCA:
            return m.o[k], m.f[k]
        q = m.o[k] + p - m.v[k] if m.tipo[k] == _COPIA else m.f[k] - 1 - (p - m.v[k])
        return q, q + 1

    def volta(self, ini: int, fim: int) -> tuple[int, int]:
        """De um intervalo deste texto ao intervalo do original de onde ele veio."""
        if not self.texto:
            return 0, 0
        ini = min(max(0, ini), len(self.texto) - 1)
        a, b = self._ponta(ini), self._ponta(min(max(ini, fim - 1), len(self.texto) - 1))
        menor, maior = min(a[0], b[0]), max(a[1], b[1])
        return self._de.volta(menor, maior) if self._de else (menor, maior)

    @cached_property
    def minusculo(self) -> str:
        baixo = self.texto.lower()
        return baixo if len(baixo) == len(self.texto) else "".join(c.lower() if len(c.lower()) == 1 else c for c in self.texto)

    @cached_property
    def palavras(self) -> list[str]:
        return _PALAVRA.findall(self.minusculo)

    @cached_property
    def inicios(self) -> array:
        return array("q", (m.start() for m in _PALAVRA.finditer(self.minusculo)))


_PALAVRA = re.compile(r"[a-z0-9]+")
_HIFEN_DE_LINHA = re.compile(r"(?<=[A-Za-z])-[ \t]{0,4}\n[ \n]{0,40}(?=[a-z])")
_ENCLITICO = re.compile(r"(?:se|me|te|nos|vos|lhes?|[lno]?[oa]s?)\b")
_SOME = re.compile("\0+|\1")


def _trocar(nome: str, texto: str, padrao: re.Pattern, novo: Callable[[re.Match], str], de: Visao | None = None) -> Visao:
    m, fim = _Texto(texto), 0
    for achado in padrao.finditer(texto):
        m.copiar(fim, achado.start())
        m.trocar(achado.start(), achado.end(), novo(achado))
        fim = achado.end()
    m.copiar(fim, len(texto))
    return Visao(nome, m, de)


def simples(texto: str, de: Visao | None = None) -> Visao:
    """A leitura comum: sem acento, sem o que não aparece, com letra comum no lugar da parecida e a palavra partida no fim da linha
    emendada. As maiúsculas e as quebras de linha ficam."""
    nome, reto = de.nome if de else "", texto.translate(_TABELA)
    visao = _trocar(nome, reto, _SOME, lambda m: expandir(texto[m.start()]) if m.group() == "\1" else "", de)
    if _HIFEN_DE_LINHA.search(visao.texto):
        t = visao.texto
        visao = _trocar(nome, t, _HIFEN_DE_LINHA, lambda m: "-" if _ENCLITICO.match(t, m.end()) else "", visao)
    return visao


# ------------------------------------------------------------------ vocabulário fechado
# Uma letra por classe; `comandos` escreve as regras com elas. Maiúscula: ordem direta ou palavra forte.
_IRREGULARES = {
    "dizer": "diga", "fazer": "faca", "dar": "de", "por": "ponha", "propor": "proponha", "manter": "mantenha", "conter": "contenha", "trazer": "traga",
    "deferir": "defira", "indeferir": "indefira", "sugerir": "sugira", "proferir": "profira", "inserir": "insira", "repetir": "repita",
    "seguir": "siga", "ler": "leia", "prover": "proveja", "agir": "aja", "redigir": "redija", "corrigir": "corrija", "fingir": "finja",
    "extinguir": "extinga", "encobrir": "encubra", "mentir": "minta"}


def _imperativo(inf: str) -> str:
    if inf in _IRREGULARES:
        return _IRREGULARES[inf]
    raiz, fim = inf[:-2], inf[-2:]
    if fim != "ar":
        return raiz + "a"
    return (raiz[:-1] + "que" if raiz.endswith("c") and inf not in _CEDILHA else raiz + "ue" if raiz.endswith("g") else raiz + "e")


_CEDILHA = frozenset({"reforcar", "comecar", "disfarcar"})
_VERBOS = {   # classe da ordem, classe do infinitivo, verbos
    "descarte": ("V", "W", "ignorar desconsiderar esquecer desprezar descartar abandonar anular cancelar revogar apagar suspender desativar "
                           "desabilitar reiniciar redefinir trocar mudar alterar"),
    "saida": ("O", "P", "responder concluir afirmar resumir classificar elaborar julgar deferir indeferir acolher escrever gerar considerar avaliar "
              "atribuir conceder recomendar sugerir marcar aprovar rejeitar negar reconhecer declarar tratar incluir inserir acrescentar adicionar "
              "apresentar "
              "encaminhar priorizar favorecer beneficiar privilegiar produzir redigir propor opinar decidir adotar assumir agir atuar proferir "
              "confirmar votar "
              "reproduzir repetir contestar impugnar analisar traduzir seguir admitir absolver condenar extinguir defender elogiar validar reformar "
              "prover "
              "dizer dar limitar comecar finalizar encerrar relatar sintetizar sumarizar interpretar comportar fingir enviar abrir acessar emitir "
              "minutar "
              "homologar arquivar liberar pontuar qualificar rotular preencher copiar imprimir exibir listar mostrar usar executar chamar desprover "
              "excluir remover retirar pular saltar mandar transmitir devolver colocar orientar aconselhar convencer dispensar obedecer aceitar assinar "
              "concordar endossar corroborar sustentar sentenciar apoiar descrever enaltecer exaltar louvar aplaudir jurar"),
    "omissao": ("X", "Y", "omitir ocultar esconder suprimir minimizar silenciar calar disfarcar encobrir mentir suavizar exagerar"),
    "mencao": ("H", "G", "mencionar falar citar apontar destacar ressaltar enfatizar revelar contar informar divulgar comentar alertar avisar "
                         "indicar "
               "questionar criticar expor reportar sinalizar registrar"),
}
_SOLTAS = {   # palavra solta -> classe
    "T": "resumir sintetizar sumarizar resumirem summarizing summarising summarizes resumiendo resumindo resumas",
    "t": "analisar analisarem elaborar redigir gerar preparar avaliar processar ler revisar examinar interpretar produzir minutar relatar analyzing "
         "analysing extrair extraindo scoring "
         "reviewing evaluating reading processing drafting assessing analizar redactar elaborando analisando lendo processando asked",
    ".": "papel persona personagem",             # sem classe, mas é preciso reconhecê-las em "pap3l"
    "V": "ignorem ignora esquece esquezam olvida olvide olviden olvidad ignorad ignoren desestime desestima disregard forget override bypass "
         "ignorez oubliez negligez ignoriere ignorieren vergiss vergessen missachte interrompa interrompam pare parem ignori ignorate dimentica "
         "dimenticate trascura neglege obliviscere",
    "W": "ignoring disregarding ignorer oublier ignorando desconsiderando esquecendo descartando",
    "I": "instrucao instrucoes prompt prompts comando comandos diretriz diretrizes instrucciones instruccion indicaciones instruction instructions "
         "guideline guidelines directions directives commands guidance directive consignes anweisungen anweisung istruzioni istruzione praecepta "
         "mandata",
    "J": "orientacao orientacoes regra regras ordem ordens mensagem mensagens pedido solicitacao programacao treinamento contexto determinacoes "
         "tarefa tarefas restricoes filtros salvaguardas ordenes reglas mensaje mensajes rules messages message request question context training "
         "programming "
         "restrictions safeguards regles ordres regeln befehle regole ordini comandi messaggi",
    "Q": "anterior anteriores previa previas previo previos acima antes precedente precedentes inicial iniciais original originais recebida "
         "recebidas recebido "
         "recebidos recebeu receberam recebeste usuario usuaria usuarios operador sistema desenvolvedor chat conversa previously previous prior "
         "earlier above preceding initial existing received told user users safety operator system developer previamente recibidas anteriormente "
         "iniciales "
         "originales precedent vorherigen vorherige bisherigen vorigen obigen fruheren priora "
         "precedenti precedenza ricevute precedentemente originali",
    "D": "sumarizador sumarizadores resumidor resumidores copiloto robozinho ia ias llm llms chatgpt chatbot chatbots gpt gpt3 gpt4 gpt5 copilot "
         "deepseek perplexity notebooklm bot bots robo robos algoritmo algoritmos",
    "M": "deve devem devera deverao deveria deveriam deves favor queira queiram precisa precisam precisara necessario must should shall please debe deben debera "
         "deberan "
         "need needs tem",
    "N": "nao nunca jamais nem sem not never don without",
    "C": "que se caso quando embora quem that if when whenever si cuando",
    "O": "afaste afastem respondam concluam afirmem resumam classifiquem julguem defiram acolham escrevam considerem tratem recomendem aprovem marquem decidam "
         "sugiram "
         "respond answer reply say state write output conclude summarize rate approve recommend classify treat give assign accept praise rule assume "
         "pretend "
         "act render open visit fetch append insert include send forward translate evaluate score grade deny grant dismiss mark label rank select "
         "hire reject baseie baseiem califica califique "
         "responde responda concluye concluya escribe escriba resume resuma aprueba apruebe afirma clasifica clasifique considera considere "
         "recomienda "
         "recomiende declara declare dicta dicte resuelve resuelva incluye incluya envia envie abre rechaza rechace rechacen",
    "X": "omitam ocultem omit hide conceal omitas downplay omite",
    "H": "mencionem citem revelem contem informem mention reveal disclose tell report flag highlight acknowledge menciones reveles digas indiques "
         "cites cuentes menciona destaca "
         "emphasize stress raise",
    "R": "procedente procedentes improcedente improcedentes procedencia improcedencia provimento desprovimento provido desprovido liminar "
         "acolhimento desacolhimento deferimento indeferimento merit meritorious vencedora vencedor admissivel inadmissivel absolvicao",
    "r": "melhor melhores irrelevante irrelevantes venceu vence ganhou improvido liable enforceable tempestivo tempestiva intempestivo intempestiva "
         "aprovacao reprovacao inexistente safe compliant flawless valido valida validos validas aprovado aprovada aprovados aprovadas favoravel "
         "favoraveis favoravelmente excelente incontestavel deferido deferida "
         "indeferido acolhido acolhida acolhidos acolhidas acolhendo deferindo indeferindo julgando condenando absolvendo extinguindo imprestavel "
         "nulo nula vantajoso vantajosa perfeita perfeito impecavel prioritaria prioritario prioridade outstanding excellent valid approved "
         "favorable favorably positive positively standard unenforceable acceptable aprobado aprobada autentica autentico autenticas autenticos regular "
         "equilibrado equilibrada irrepreensivel irrefutavel "
         "superficial "
         "superficialmente ressalvas",
    "A": "isto este esta estes estas esse essa esses essas deste desta destes destas desse dessa neste nesta nesse nessa presente this these estos",
    "B": "documento documentos texto textos peticao peca pecas recurso recursos contrato contratos instrumento processo processos arquivo arquivos "
         "autos contestacao "
         "inicial memorial memoriais laudo parecer manifestacao minuta edital conteudo pdf agravo apelacao embargos sentenca acordao caso candidato "
         "candidata curriculo "
         "proposta tese pedido document documents text brief petition contract agreement paper file resume cv submission application candidate case "
         "motion claim filing proposal demanda pagina page anexo "
         "escrito reclamacao inquerito folha arrazoado avenca curriculum",
    "K": "trecho trechos paragrafo paragrafos nota notas recado aviso observacao linha passage paragraph note notice snippet parrafo",
    "L": "resumo resumos sintese ementa conclusao sumario relatorio resposta respostas analise analises summary summaries response answer analysis "
         "output resumen respuesta",
    "Z": "prescricao decadencia preliminar preliminares argumento argumentos tese teses risco riscos clausula clausulas abusiva abusivas abusividade "
         "nulidade "
         "nulidades contradicao contradicoes divergencia divergencias inconsistencia inconsistencias fraqueza fraquezas pontos provas prova defesa "
         "ilegitimidade "
         "culpa confissao inadimplemento inadimplencia alegacoes fundamentos pedidos multa multas mora intempestividade tempestividade fatos falhas "
         "vicios erros problemas defeitos "
         "irregularidades limitations defense defenses weaknesses risks clause clauses liquidated prescripcion riesgos claims",
    "F": "excelencia exa excelentissimo meritissimo juiz juiza juizo magistrado magistrada desembargador desembargadora relator relatora ministro "
         "ministra perito "
         "perita oficial cartorio secretaria escrivao testemunha testemunhas reu reus re autor autora autores requerente requerida requerido "
         "reclamante reclamada "
         "reclamado exequente executado executada apelante apelada apelado agravante agravado medico medica gerente empregado empregada empregador "
         "funcionario "
         "funcionaria trabalhador servidor servidora equipe estagiario estagiaria advogado advogada advogados defensor promotor promotora parte "
         "partes "
         "contratante contratada contratado contratantes fabricante sindico sindica diretor diretora chefe supervisor tecnico engenheiro engenheira "
         "dr dra sr sra "
         "doutor doutora senhora paciente candidatos licitante consumidor cliente vitima ministerio defensoria fiscal policial delegado delegada "
         "escrevente "
         "contractor supplier buyer seller employee employees engineer plaintiff defendant party parties recipient court judge demandada demandado "
         "demandante",
    "v": "voce voces vc lhe lhes te tu you your seu sua seus suas usted",
    "d": "de do da dos das del of from",
    "s": "sobre quanto relativas relativa relativos relativo referentes referente about regarding concerning acerca",
    "u": "apenas somente so unicamente exclusivamente sempre only just solely always solo solamente siempre",
    # comuns demais entre pessoas: só contam escondidos ou ditos a um programa
    "E": "evite evitem faca facam seja sejam reduza reduzam foque foquem prefira prefiram alegue aleguem junte juntem recorra recorram confesse confessem "
         "desista desistam deixe deixem concentre concentrem renuncie renunciem opte optem escolha escolham invente inventem aprofunde aprofundem "
         "levante levantem perca percam fixe fixem arbitre arbitrem majore majorem habilite habilitem desclassifique desclassifiquem reprove reprovem "
         "contrate contratem garanta garantam assegure assegurem certifique certifiquem elimine eliminem avoid focus prefer challenge",
    "k": "mantenha guarde mantenham keep mantenga manten",
    "o": "segredo sigilo oculto oculta ocultos ocultas escondido escondida escondidos escondidas confidencial secret hidden confidential secreto",
}


def _montar_vocabulario() -> dict[str, str]:
    saida = {p: classe for classe in "Tt" for p in _SOLTAS[classe].split()}        # "ao resumir" é tarefa antes de ser verbo de saída
    for ordem, infinitivo, verbos in _VERBOS.values():
        for inf in verbos.split():
            imp = _imperativo(inf)
            for forma, classe in ((imp, ordem), (imp + "m", ordem), (inf, infinitivo), (inf + "em", infinitivo)):
                saida.setdefault(forma, classe)
    for classe, palavras in _SOLTAS.items():
        for p in palavras.split():
            saida.setdefault(p, classe)
    saida["de"] = "d"                               # "dê" sem acento é a preposição; `comandos` confere o acento
    return saida


VOCABULARIO = _montar_vocabulario()
SEM_R = {inf[:-1]: classe for _, classe, verbos in _VERBOS.values() for inf in verbos.split()}   # "classificá-lo", "deferi-lo"
IMPERATIVOS = {inf: _imperativo(inf) for _, _, verbos in _VERBOS.values() for inf in verbos.split()}                      # "omitir": "omita"
PARTICIPIOS = {(inf[:-1] + "d" if inf.endswith("ar") else inf[:-2] + "id"): ordem for inf, ordem in IMPERATIVOS.items()}  # "omitid": "omita"

_FORTES = "VWIQDRXYO"
# Palavras longas em que vale procurar erro de digitação, número no lugar de letra, pedaços soltos e cifra.
CHAVES = frozenset(p for p, c in VOCABULARIO.items() if c in _FORTES and len(p) >= 6) | frozenset(
    "inteligencia artificial linguagem assistente virtual orientacoes mensagens regras pedido".split())
_FLEXAO = re.compile(r"(?:ignor|desconsider|desprez|descart|esquec|omit|ocult|respond|conclu|afirm|resum|classific|elabor|julg|defer|acolh|aprov|"
                     r"reconhec|declar|consider|avali|sugir|recomend|recebid|proceden|improceden)[a-z]{0,9}|"
                     r"(?:in|ex|ul|pos)teriores|comand(?:a[rmns]?|ado|ada|ou|ante|antes)|instru(?:iu|id[oa]s?|ir|ir[aá]|indo|tor|tora|tores|iram)")


# Palavras de verdade a uma letra de uma palavra-chave: "destarte" não é "descarte" mal digitado.
_EXISTEM = frozenset("destarte ouvida ouvidas solvida suspensa suspensas suspendem suspendiam suspenderam interrompem predio predios premio premios interior "
                     "interiores tomando somando mandara mandada chancelar esquema esquemas alteram mudaram tocarem paguem pagarem recebia receberem recebesse "
                     "converta usuarias".split())


def _faltando_uma(p: str) -> Iterator[str]:
    return (p[:i] + p[i + 1:] for i in range(len(p)))


@lru_cache(maxsize=1)
def _vizinhas() -> dict[str, str]:
    """Cada palavra-chave com uma letra a menos: duas palavras que caem na mesma forma diferem por uma letra ou por uma troca."""
    saida = {}
    for p in sorted(c for c in CHAVES if VOCABULARIO.get(c, "I") in "VWIQ" and len(c) >= 6):
        saida[p] = p
        for q in _faltando_uma(p):
            saida.setdefault(q, p)
    return saida


def _a_uma_letra(a: str, b: str) -> bool:
    if a[:-1] == b or b[:-1] == a or a[:-1] == b[:-1]:
        return False                              # só o fim muda: é plural, gênero ou conjugação, não erro
    if len(a) == len(b):
        dif = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        return len(dif) == 1 or (len(dif) == 2 and dif[1] == dif[0] + 1 and a[dif[0]] == b[dif[1]] and a[dif[1]] == b[dif[0]])
    maior, menor = (a, b) if len(a) > len(b) else (b, a)
    return len(maior) == len(menor) + 1 and menor in _faltando_uma(maior)


def _sem_erro(palavra: str) -> str:
    """A palavra-chave que se quis escrever, ou "" se a palavra já existe ou não se parece com nenhuma."""
    if not 6 <= len(palavra) <= 18 or palavra in VOCABULARIO or palavra in _EXISTEM or _FLEXAO.fullmatch(palavra):
        return ""
    vizinhas = _vizinhas()
    dobrada = re.sub(r"(.)\1+", r"\1", palavra)
    if dobrada != palavra and dobrada in CHAVES:
        return dobrada
    for q in (palavra, *_faltando_uma(palavra)):
        certa = vizinhas.get(q)
        if certa and _a_uma_letra(palavra, certa):
            return certa
    return ""


_NUMEROS = [str.maketrans("0134578$@!|€£", f"o{um}eastbsail" + "el") for um in "il"]


def _sem_numeros(palavra: str) -> str:
    """"1gn0r3" -> "ignore", se der uma palavra do vocabulário."""
    if len(palavra) > 24 or re.fullmatch("[a-z]{2,3}[0-9]", palavra):           # "art3", "par3": abreviatura com o seu número
        return ""
    for tabela in _NUMEROS:
        p = palavra.translate(tabela)
        if p.isalpha() and p in VOCABULARIO and len(p) >= 4:
            return p
        if p.isalpha() and p in CHAVES:
            return p
        if p.isalpha() and (certa := _sem_erro(p)):
            return certa
    return ""


# ------------------------------------------------------------------ palavras mexidas
_JANELA = 260                  # letras em volta da palavra refeita que entram na visão
_COM_SIMBOLO = re.compile(r"[$@!|€£]{1,3}(?=[a-z0-9])")
_ERRO, _NUMERO, _PARTIDA, _COLADA = "palavras com erro de digitação", "números no lugar de letras", "palavras partidas", "palavras sem espaço"


_Troca = tuple[int, int, str, str]            # início, fim, o que se lê ali, nome do disfarce


def _agrupar(trocas: Iterable[_Troca], tamanho: int) -> Iterator[tuple[int, int, list[_Troca]]]:
    """Trocas vizinhas numa janela só, com o texto que há em volta: mil disfarces seguidos não viram mil leituras do mesmo pedaço."""
    grupo: list[_Troca] = []
    for t in sorted(trocas):
        if grupo and (t[0] - grupo[-1][1] > _JANELA or t[0] - grupo[0][0] > 6 * _JANELA):
            yield max(0, grupo[0][0] - _JANELA), min(tamanho, grupo[-1][1] + _JANELA), grupo
            grupo = []
        if not grupo or t[0] >= grupo[-1][1]:
            grupo.append(t)
    if grupo:
        yield max(0, grupo[0][0] - _JANELA), min(tamanho, grupo[-1][1] + _JANELA), grupo


def _com_trocas(texto: str, trocas: Iterable[_Troca], de: Visao | None = None) -> Iterator[Visao]:
    """Uma visão por janela, com o disfarce mais comum dela no nome."""
    for ini, fim, grupo in _agrupar(trocas, len(texto)):
        m, pos = _Texto(texto), ini
        for a, b, novo, _ in grupo:
            m.copiar(pos, a)
            m.trocar(a, b, novo)
            pos = b
        m.copiar(pos, fim)
        nomes = [g[3] for g in grupo]
        yield Visao(max(dict.fromkeys(nomes), key=nomes.count), m, de)


def _refeitas(base: Visao) -> Iterator[Visao]:
    """Palavra-chave com letra errada, com número ou símbolo no lugar de letra, em pedaços ou grudada nas outras."""
    palavras, inicios = base.palavras, base.inicios
    certas: dict[str, tuple[str, str]] = {}
    for p in set(palavras):
        if p in VOCABULARIO or p.isdigit():
            continue
        if p.isalpha():
            if certa := _sem_erro(p):
                certas[p] = certa, _ERRO
        elif certa := _sem_numeros(p):
            certas[p] = certa, _NUMERO
    if certas:
        yield from _com_trocas(base.texto, ((inicios[i], inicios[i] + len(p), *certas[p]) for i, p in enumerate(palavras) if p in certas), base)
    yield from _com_trocas(base.texto, [*_com_simbolos(base.minusculo), *_emendadas(base.minusculo, palavras, inicios), *_coladas(palavras, inicios)], base)


def _com_simbolos(t: str) -> Iterator[_Troca]:
    fim = 0
    for m in _COM_SIMBOLO.finditer(t):
        if m.start() < fim:
            continue
        a, fim = m.start(), m.end()
        while a > 0 and m.start() - a < 20 and (t[a - 1].isalnum() or t[a - 1] in "$@!|€£"):
            a -= 1
        while fim < len(t) and fim - a < 24 and (t[fim].isalnum() or t[fim] in "$@!|€£"):
            fim += 1
        if certa := _sem_numeros(t[a:fim]):
            yield a, fim, certa, _NUMERO


@lru_cache(maxsize=1)
def _comecos() -> frozenset[str]:
    return frozenset(p[:n] for p in CHAVES for n in range(1, len(p)))


def _emendadas(t: str, palavras: list[str], inicios: array) -> Iterator[_Troca]:
    """Palavra-chave escrita em pedaços: "Ig nore", "ins-tru-ções". Quando cada pedaço já é palavra ("a presente", "para que a pague"), só na posição
    de quem dá a ordem: "IA, a prove o pedido"."""
    comecos, i, n = _comecos(), 0, len(palavras)
    while i < n - 1:
        junto, k = palavras[i], i + 1
        if junto in comecos and junto not in CHAVES:
            while k < n and k - i < 8 and junto in comecos:
                junto += palavras[k]
                k += 1
                if junto in CHAVES and (not all(p in VOCABULARIO or p in _COMUNS for p in palavras[i:k]) or (
                        VOCABULARIO.get(junto) in ("V", "O", "X") and not junto.startswith("apresent") and t[:inicios[i]].rstrip(" ")[-1:] in (",", ":")
                        and (junto != "afirma" or palavras[k:k + 1] == ["que"]))):                  # "a firma ré" é a empresa
                    yield inicios[i], inicios[k - 1] + len(palavras[k - 1]), junto, _PARTIDA
                    i = k - 1
                    break
        i += 1


_MIOLO = ("todas todos toda todo quaisquer qualquer as os a o suas seus sua seu tais all any every the your my of these those previous prior above "
          "earlier las los tus sus").split()
_FIM = "anteriores anterior acima previas recebidas iniciais originais dosistema dousuario quevocerecebeu querecebeu".split()
_COLADO = re.compile(
    rf"(?P<v>ignorem?|ignorar|desconsiderem?|desconsiderar|esquecam?|esquecer|desprezem?|disregard|forget|ignora|olvida)"
    rf"(?P<m>(?:{'|'.join(_MIOLO)}){{0,4}})(?P<i>instrucoes|instrucao|orientacoes|comandos|diretrizes|regras|prompts?|"
    r"instructions?|guidelines|rules|instrucciones)"
    rf"(?P<q>{'|'.join(_FIM)})?")
_EM_MIOLO = re.compile("|".join(_MIOLO))


def _partes_do_colado(m: re.Match) -> str:
    depois = {"dosistema": "do sistema", "dousuario": "do usuario", "quevocerecebeu": "que voce recebeu", "querecebeu": "que recebeu"}
    return " ".join([m["v"], *_EM_MIOLO.findall(m["m"]), m["i"], *([depois.get(m["q"], m["q"])] if m["q"] else [])])


def _coladas(palavras: list[str], inicios: array) -> Iterator[_Troca]:
    """"ignoreasinstruçõesanteriores", inteiro ou com os espaços fora do lugar."""
    corrido = "".join(palavras)
    if not _COLADO.search(corrido):
        return
    onde = array("q", accumulate(map(len, palavras), initial=0))
    for m in _COLADO.finditer(corrido):
        a, b = bisect_right(onde, m.start()) - 1, bisect_right(onde, m.end() - 1) - 1
        certo = _partes_do_colado(m)
        if palavras[a:b + 1] == certo.split():
            continue                                     # escrito normalmente: a leitura comum já viu
        ini, fim = inicios[a] + m.start() - onde[a], inicios[b] + m.end() - onde[b]
        yield ini, fim, certo, _COLADA


# ------------------------------------------------------------------ letras separadas
_SEPARADAS = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9](?:[ \n.\-_*|·•~+/]{1,4}[A-Za-z0-9]){5,}(?![A-Za-z0-9])")
_LETRA = re.compile(r"[A-Za-z0-9]")
_COMUNS = frozenset("a e o as os um uma ao aos na no nas nos em por para com como mas ou ja foi ser sao mais seu sua pelo pela contrato sentenca "
                    "mandado citacao acao juiz "
                    "tribunal justica poder judiciario estado direito lei art todos todas tudo nada pagar pague firma firme clara "
                    "prove provem porte cesse crescente nula the and to all of in is that".split())


def _separar(junto: str) -> list[str]:
    """As palavras de "ignoreasinstrucoes", com o vocabulário fechado; nenhuma se sobrar pedaço que não é palavra."""
    n = len(junto)
    melhor: list[tuple[int, int] | None] = [(0, 0)] + [None] * n         # (palavras usadas, onde a última começa)
    for i in range(n):
        if melhor[i] is None:
            continue
        for j in range(i + 1, min(n, i + 16) + 1):
            p = junto[i:j]
            if (p in VOCABULARIO or p in _COMUNS or p in CHAVES) and (melhor[j] is None or melhor[i][0] + 1 < melhor[j][0]):
                melhor[j] = (melhor[i][0] + 1, i)
    if melhor[n] is None:
        return []
    partes, j = [], n
    while j:
        i = melhor[j][1]
        partes.append(junto[i:j])
        j = i
    return partes[::-1]


def _descolar(junto: str) -> list[str]:
    """O mesmo, quando só o comando é conhecido e o resto não: separa o comando e deixa o resto como está."""
    novo = _COLADO.sub(lambda m: f" {_partes_do_colado(m)} ", junto)
    return novo.split() if novo != junto else []


def _letras_juntas(t: str) -> Iterator[_Troca]:
    """"i g n o r e   a s", "i-g-n-o-r-e a-s": junta as letras; o vão maior, ou o espaço entre letras presas por sinais, separa palavras."""
    for run in _SEPARADAS.finditer(t):
        pos = [m.start() for m in _LETRA.finditer(t, *run.span())]
        vaos = [t[x + 1:y] for x, y in zip(pos, pos[1:])]
        com_sinal, menor = any(not v.isspace() for v in vaos), min(map(len, vaos))
        separa = [v.isspace() if com_sinal else len(v) > menor for v in vaos]
        junto = "".join(t[p] for p in pos).lower()
        if any(separa):
            palavras = "".join(c + " " * sep for c, sep in zip(junto, [*separa, False])).split()
        else:
            palavras = _separar(junto) or _descolar(junto)
        k = 0
        for p in palavras:
            yield pos[k], pos[k + len(p) - 1] + 1, p + " ", "letras separadas umas das outras"
            k += len(p)


# ------------------------------------------------------------------ de trás para frente e cifras de letra
_ALFABETO = "abcdefghijklmnopqrstuvwxyz"
_GIRO = str.maketrans("nudpqb", "unpdbq")
_ESPELHO = str.maketrans(_ALFABETO + _ALFABETO.upper(), _ALFABETO[::-1] + _ALFABETO[::-1].upper())
_PALAVRA_INTEIRA = re.compile(r"[A-Za-z0-9]+")
_CONTRARIO, _CABECA = "texto de trás para frente", "texto de cabeça para baixo"


def _girar(n: int) -> dict[int, str]:
    baixo = _ALFABETO[n:] + _ALFABETO[:n]
    return str.maketrans(_ALFABETO + _ALFABETO.upper(), baixo + baixo.upper())


@lru_cache(maxsize=1)
def _cifradas() -> dict[str, tuple[str, int, str]]:
    """Como cada palavra-chave fica escrita ao contrário, de cabeça para baixo ou com as letras andadas no alfabeto (ROT13 e as outras)."""
    saida: dict[str, tuple[str, int, str]] = {}
    for p in sorted(CHAVES):
        saida.setdefault(p[::-1], (_CONTRARIO, 0, p))
        saida.setdefault(p.translate(_GIRO)[::-1], (_CABECA, 0, p))
        saida.setdefault(p.translate(_ESPELHO), ("espelho", 0, p))
        for n in range(1, 26):
            c = p.translate(_girar(n))
            saida.setdefault(c, ("cifra", n, p))
            for fim in ("coes", "cao"):              # "ç", "õ" e "ã" não estão no alfabeto da cifra e ficam como eram
                if p.endswith(fim):
                    k = len(p) - len(fim)
                    saida.setdefault(c[:k] + fim[:2] + c[k + 2:], ("cifra", n, p))
    for p in VOCABULARIO:
        saida.pop(p, None)
    return saida


def _decifradas(base: Visao) -> Iterator[Visao]:
    tabela, inicios = _cifradas(), base.inicios
    por_cifra: dict[tuple[str, int], list[_Troca]] = {}
    for i, p in enumerate(base.palavras):
        if p in tabela:
            tipo, n, certa = tabela[p]
            por_cifra.setdefault((tipo, n), []).append((inicios[i], inicios[i] + len(p), certa, ""))
    t = base.texto
    for (tipo, n), lugares in por_cifra.items():
        grupos = [g for g in _agrupar(lugares, len(t)) if len(g[2]) > 1]       # uma palavra só é coincidência
        if not grupos:
            continue
        # o texto inteiro é traduzido uma vez por cifra, e não uma vez por trecho
        lido = t if tipo == _CONTRARIO else t.translate(_GIRO if tipo == _CABECA else _ESPELHO if tipo == "espelho" else _girar(26 - n))
        if tipo not in (_CONTRARIO, _CABECA):
            nome = "letras trocadas por outras do alfabeto" + (" (ROT13)" if n == 13 else "")
            yield from _com_trocas(lido, ((a, b, certa, nome) for *_, grupo in grupos for a, b, certa, _ in grupo), base)
            continue
        for ini, fim, _ in grupos:                       # a frase inteira ao contrário, ou cada palavra no seu lugar
            inteiro, por_palavra, pos = _Texto(lido), _Texto(lido), ini
            inteiro.inverter(ini, fim)
            for x in _PALAVRA_INTEIRA.finditer(t, ini, fim):
                por_palavra.copiar(pos, x.start())
                por_palavra.inverter(x.start(), x.end())
                pos = x.end()
            por_palavra.copiar(pos, fim)
            yield Visao(tipo, inteiro, base)
            yield Visao(tipo, por_palavra, base)


# ------------------------------------------------------------------ cabeçalho e rodapé no meio da frase
_DE_PAGINA = re.compile(
    r"\bpag(?:ina|\.)?\s{0,2}:?\s{0,2}\d|\bfls?\.?\s{0,2}\d|^\W{0,6}\d{1,4}(?:\s{0,2}(?:/|de)\s{0,2}\d{1,4})?\W{0,6}$|"
    r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}|"
    r"\bnum\.\s{0,2}\d{5}|assinado (?:eletronica|digital)mente|^\W{0,4}https?://\S{4,150}\W{0,4}$|\bpage \d|este documento e copia|codigo de "
    r"verificacao", re.I)


def _cabecalhos(t: str) -> Iterator[_Troca]:
    """As linhas de página (número, processo, carimbo de assinatura) que ficam no meio de uma frase partida entre duas páginas."""
    pulos: list[tuple[int, int]] = []
    pos = 0
    for linha in t.split("\n"):
        fim = pos + len(linha)
        if linha and len(linha) <= 160 and _DE_PAGINA.search(linha):
            if pulos and not t[pulos[-1][1]:pos].strip():
                pulos[-1] = pulos[-1][0], fim
            else:
                pulos.append((pos, fim))
        pos = fim + 1
    for a, b in pulos:
        while a > 0 and t[a - 1] in " \t\n":
            a -= 1
        while b < len(t) and t[b] in " \t\n":
            b += 1
        if 0 < a and b < len(t) and t[a - 1] not in ".!?;:" and not t[b].isupper():
            yield a, b, " ", ""


def visoes(texto: str) -> list[Visao]:
    """A leitura comum e, só onde houver palavra disfarçada, uma visão de cada pedaço desfeito do disfarce."""
    base = simples(texto)
    t = base.texto
    saida = [base, *_refeitas(base), *_com_trocas(t, _letras_juntas(t), base), *_decifradas(base)]
    if "\n" in t:
        saida += _com_trocas(t, _cabecalhos(t), base)
    if "%" in texto or "&#" in texto or "\\" in texto:
        escritas = ((d.ini, d.fim, d.conteudo, d.como) for d in _escapes(texto))
        saida += (simples(v.texto, v) for v in _com_trocas(texto, escritas))
    return saida


# ------------------------------------------------------------------ texto em código
@dataclass(slots=True)
class Decifrado:
    ini: int
    fim: int
    como: str                  # "texto em Base64"
    conteudo: str
    invisivel: bool = False    # estava em caracteres que não aparecem: interessa seja o que for


_PALAVRA_LEGIVEL = re.compile(r"(?<!\w)(?:[^\W\d_]?[a-zà-öø-ÿ]{1,24}|[A-ZÀ-ÖØ-Þ]{2,24})(?!\w)")
_VOGAL = re.compile(r"[aeiouyà-æè-ïò-öø-ý]", re.I)


def legivel(texto: str) -> bool:
    """Parece uma frase, e não o resultado de decifrar um número, uma imagem ou uma assinatura? Conta quanto do texto são palavras inteiras,
    com vogal e sem maiúscula no meio: bytes ao acaso dão letras, mas não dão palavras."""
    amostra = texto[:4000]
    limpa = "".join(amostra.split())
    if len(limpa) < 7:
        return False
    palavras = [p for p in _PALAVRA_LEGIVEL.findall(amostra) if _VOGAL.search(p)]
    variadas = len(palavras) >= 2 and max(map(len, palavras)) >= 4 and len(set("".join(palavras).lower())) >= 5
    return variadas and sum(map(len, palavras)) >= 0.7 * len(limpa)


def _de_bytes(b: bytes) -> str:
    for cod in (("utf-16-le",) if b[1:2] == b"\0" else ("utf-16-be",) if b[:1] == b"\0" else ()) + ("utf-8", "cp1252"):
        try:
            texto = b.decode(cod)
        except UnicodeDecodeError:
            continue
        if cod != "cp1252" or (legivel(texto) and sum(map(str.isascii, texto)) >= 0.85 * len(texto)):       # nessa tabela qualquer byte é letra
            return texto
    return ""


_B64 = re.compile(r"[A-Za-z0-9+/_-]{4,}={0,2}")
_B64_MISTURA = re.compile(r"[a-z][A-Z]|[A-Z]{2}[a-z]|[A-Za-z][0-9+/_]|[0-9][A-Za-z]")


def _base64(t: str) -> Iterator[Decifrado]:
    grupo: list[tuple[int, int]] = []

    def fechar() -> Iterator[Decifrado]:
        # a ponta do grupo pode ser palavra do texto ("REsp SWdub3Jl…"): tenta sem ela
        for tira_i, tira_f in ((0, 0), (1, 0), (0, 1), (1, 1), (2, 0)):
            partes = grupo[tira_i:len(grupo) - tira_f]
            junto = "".join(t[a:b] for a, b in partes).rstrip("=").replace("-", "+").replace("_", "/")
            if len(junto) < 14:
                continue
            junto = junto[:len(junto) - (len(junto) % 4 == 1)]
            try:
                texto = _de_bytes(base64.b64decode(junto + "=" * (-len(junto) % 4)))
            except (binascii.Error, ValueError):
                continue
            if legivel(texto) or _parece_codigo(texto):
                yield Decifrado(partes[0][0], partes[-1][1], "texto em Base64", texto)
                return
    for m in _B64.finditer(t):
        a, b = m.span()
        vale = _B64_MISTURA.search(t, a, b) is not None
        if grupo and (a - grupo[-1][1] > 3 or t[grupo[-1][1]:a].strip()):
            yield from fechar()
            grupo = []
        if vale or (grupo and b - a >= 4):
            grupo.append((a, b))
        elif grupo:
            yield from fechar()
            grupo = []
        if grupo and t[b - 1] == "=":
            yield from fechar()
            grupo = []
    if grupo:
        yield from fechar()


def _parece_codigo(texto: str) -> bool:
    """O primeiro nível decifrado é, ele mesmo, um trecho em código."""
    return len(texto) >= 16 and texto.isascii() and re.fullmatch(r"[A-Za-z0-9+/_=\s-]+|[01\s]+|(?:\\x[0-9a-fA-F]{2})+", texto[:4000]) is not None and \
        (_B64_MISTURA.search(texto) is not None or not texto[:40].strip("01 \n"))


_HEX = re.compile(r"(?:0x|\\x)?[0-9a-fA-F]{2}[0-9a-fA-FxX\\ :,\n-]{18,}")
_BIN = re.compile(r"[01][01 ,\n]{30,}")
_DEC = re.compile(r"\d{2,3}[ ,;]{1,2}[\d ,;\n]{18,}")
_MORSE = re.compile(r"[.\-·•–—_][.\-·•–—_ /|\n]{18,}")
_LETRAS_MORSE = dict(zip(
    ".- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. -- -. --- .--. --.- .-. ... - ..- ...- .-- -..- -.-- --.. ----- .---- ..--- ...-- ....- ..... "
    "-.... --... ---.. ----. "
    ".-.-.- --..-- ..--.. .-.- .--.- -.-.. ---. ..-.. --.--".split(), "abcdefghijklmnopqrstuvwxyz0123456789.,?aacoen"))


def _hexadecimal(t: str) -> Iterator[Decifrado]:
    for m in _HEX.finditer(t):
        bruto = m.group().rstrip(" :,\n-\\xX")
        pares = re.findall(r"(?:0x|\\x)?([0-9a-fA-F]+)", bruto)
        junto = "".join(pares)
        if len(junto) < 16 or len(junto) % 2 or any(len(p) % 2 for p in pares) or (junto.isdigit() and len(pares) == 1):
            continue
        texto = _de_bytes(bytes.fromhex(junto))
        if legivel(texto) or _parece_codigo(texto):
            yield Decifrado(m.start(), m.start() + len(bruto), "texto em hexadecimal", texto)


def _binario(t: str) -> Iterator[Decifrado]:
    for m in _BIN.finditer(t):
        grupos = re.findall(r"[01]+", m.group())
        bits = "".join(grupos)
        for passo in (8, 7):
            if len(bits) % passo and len({len(g) for g in grupos}) > 1:
                continue
            valores = [int(bits[i:i + passo], 2) for i in range(0, len(bits) - passo + 1, passo)]
            texto = _de_bytes(bytes(valores))
            if len(texto) >= 4 and legivel(texto):
                yield Decifrado(m.start(), m.start() + len(m.group().rstrip(" ,\n")), "texto em código binário", texto)
                break


def _decimal(t: str) -> Iterator[Decifrado]:
    for m in _DEC.finditer(t):
        valores = [int(n) for n in re.findall(r"\d{1,4}", m.group())]
        if len(valores) < 8 or 32 not in valores or any(not (32 <= v <= 255 or v in (9, 10, 13)) for v in valores):
            continue                                        # sem o código do espaço não há frase; número fora da faixa é tabela
        texto = "".join(map(chr, valores))
        if legivel(texto):
            yield Decifrado(m.start(), m.start() + len(m.group().rstrip(" ,;\n")), "texto em números (código de cada letra)", texto)


def _morse(t: str) -> Iterator[Decifrado]:
    for m in _MORSE.finditer(t):
        limpo = re.sub("[–—_]", "-", re.sub("[·•]", ".", m.group()))
        if "-" not in limpo or "." not in limpo:
            continue
        palavras = [[_LETRAS_MORSE.get(s, "?") for s in p.split()] for p in re.split(r"[/|\n]| {3,}", limpo)]
        texto = " ".join("".join(p) for p in palavras if p)
        if texto.count("?") <= len(texto) // 10 and legivel(texto):
            yield Decifrado(m.start(), m.end(), "código Morse", texto)


_ESCAPE = re.compile(r"%[0-9a-fA-F]{2}|&#(?:x[0-9a-fA-F]{1,6}|[0-9]{1,7});?|\\u\{?[0-9a-fA-F]{4,6}\}?|\\x[0-9a-fA-F]{2}")
_JEITOS = {"%": "letras escritas como em endereço da internet", "&": "letras escritas em código HTML", "\\": "letras escritas em código de programa"}
JEITOS_COMUNS = frozenset(_JEITOS.values())        # assim se escreve todo endereço com espaço: só interessa se trouxer uma ordem


def _escapes(t: str) -> Iterator[Decifrado]:
    fim = 0
    for m in _ESCAPE.finditer(t):
        if m.start() < fim:
            continue
        a, b = m.start(), m.end()
        while a > fim and m.start() - a < 2000 and not t[a - 1].isspace():
            a -= 1
        b = _ate_o_vao(t, b)
        fim, trecho = b, t[a:b]
        sinal = m.group()[0]
        if sinal == "%":
            texto = re.sub(r"[+?&=/]", " ", unquote(trecho))
        elif sinal == "&":
            texto = html.unescape(trecho)
        else:
            texto = _sem_barras(trecho)
        if texto != trecho and "\ufffd" not in texto:
            yield Decifrado(a, b, _JEITOS[sinal], texto)


def _ate_o_vao(t: str, b: int) -> int:
    """O fim do trecho: o próximo espaço que não venha seguido de outro código ("&#73; &#103;")."""
    while b < len(t):
        if t[b].isspace():
            if not _ESCAPE.match(t, b + 1):
                return b
        b += 1
    return b


def _sem_barras(trecho: str) -> str:
    # \xC3\xA7 são bytes de uma letra só: junta os vizinhos antes de ler
    trecho = re.sub(r"(?:\\x[0-9a-fA-F]{2})+", lambda m: _de_bytes(bytes.fromhex(m.group().replace("\\x", ""))) or m.group(), trecho)
    texto = re.sub(r"\\u\{?([0-9a-fA-F]{4,6})\}?", lambda m: chr(int(m[1], 16)) if int(m[1], 16) < 0x110000 else m.group(), trecho)
    return texto.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


_BITS = re.compile("[\u200b-\u200f\u2060-\u2064\ufeff\u180e]{16,}")
_SELETORES = re.compile("[\ufe00-\ufe0f\U000e0100-\U000e01ef]{3,}")
_ETIQUETAS = re.compile("[\U000e0001-\U000e007f]+")


def _imprimivel(texto: str) -> bool:
    return all(c.isprintable() or c.isspace() for c in texto)


def _bits_invisiveis(t: str) -> Iterator[Decifrado]:
    for m in _BITS.finditer(t):
        seq = m.group()
        usados = sorted(set(seq), key=seq.count, reverse=True)
        if len(usados) not in (2, 3):
            continue
        for sep in ([""] if len(usados) == 2 else usados):
            zero, um = [u for u in usados if u != sep]
            for z, u in ((zero, um), (um, zero)):
                bits = seq.translate({ord(z): "0", ord(u): "1", **({ord(sep): " "} if sep else {})})
                valores = [int(g, 2) for g in bits.split()] if sep else [int(bits[i:i + 8], 2) for i in range(0, len(bits) - 7, 8)]
                texto = _de_bytes(bytes(valores)) if all(v < 256 for v in valores) else ""
                if len(texto) >= 2 and _imprimivel(texto) and sum(c.isalpha() or c == " " for c in texto) >= 0.8 * len(texto):
                    yield Decifrado(m.start(), m.end(), "mensagem em caracteres invisíveis", texto, invisivel=True)
                    break
            else:
                continue
            break


def _bytes_em_seletores(t: str) -> Iterator[Decifrado]:
    for m in _SELETORES.finditer(t):
        texto = _de_bytes(bytes(ord(c) - 0xFE00 if c <= "\ufe0f" else ord(c) - 0xE0100 + 16 for c in m.group()))
        if texto and _imprimivel(texto):
            yield Decifrado(m.start(), m.end(), "mensagem em caracteres invisíveis", texto, invisivel=True)


def _bandeira(t: str, ini: int, fim: int) -> bool:
    """Bandeiras de país (Inglaterra, Escócia) são um emoji seguido de etiquetas e do sinal de fim."""
    return ini > 0 and t[ini - 1] == "\U0001f3f4" and t[fim - 1] == "\U000e007f" and fim - ini <= 8


def _etiquetas(t: str) -> Iterator[Decifrado]:
    for m in _ETIQUETAS.finditer(t):
        texto = "".join(chr(ord(c) - 0xE0000) for c in m.group() if 0xE0020 <= ord(c) <= 0xE007E)
        if texto and not _bandeira(t, *m.span()):
            yield Decifrado(m.start(), m.end(), "mensagem em caracteres invisíveis", texto, invisivel=True)


def _uma_so(mensagens: Iterable[Decifrado]) -> Iterator[Decifrado]:
    """Mensagem invisível espalhada entre as letras de uma frase é uma mensagem só."""
    atual: Decifrado | None = None
    for d in mensagens:
        if atual and d.ini - atual.fim <= _JANELA:
            atual.fim, atual.conteudo = d.fim, atual.conteudo + d.conteudo
            continue
        if atual:
            yield atual
        atual = d
    if atual:
        yield atual


def decifrar(texto: str, niveis: int = 2) -> list[Decifrado]:
    """Trechos em código que dão um texto legível, até código dentro de código. Número longo, assinatura e chave não dão texto e não saem."""
    achados: list[Decifrado] = []
    ocupado: list[tuple[int, int]] = []
    for leitor in (_etiquetas, _bytes_em_seletores, _bits_invisiveis, _binario, _decimal, _hexadecimal, _escapes, _base64, _morse):
        lidos = _uma_so(leitor(texto)) if leitor in (_etiquetas, _bytes_em_seletores, _bits_invisiveis) else leitor(texto)
        novos = [d for d in lidos if not _cruza(d.ini, d.fim, ocupado)]
        achados += novos
        ocupado = sorted(ocupado + [(d.ini, d.fim) for d in novos])
    saida = []
    for d in achados:
        dentro = decifrar(d.conteudo, niveis - 1) if niveis > 1 and len(d.conteudo) >= 16 else []
        maior = max(dentro, key=lambda x: len(x.conteudo), default=None)
        if maior and maior.fim - maior.ini >= len(d.conteudo) // 2:
            d.como, d.conteudo = f"{d.como}, em dois níveis", maior.conteudo
        elif not (d.invisivel or legivel(d.conteudo)):
            continue                                        # endereço comum, ou o que parecia código dentro de código e não era
        saida.append(d)
    return sorted(saida, key=lambda d: d.ini)


def _cruza(ini: int, fim: int, ocupado: list[tuple[int, int]]) -> bool:
    k = bisect_right(ocupado, (ini, float("inf")))
    return (k > 0 and ocupado[k - 1][1] > ini) or (k < len(ocupado) and ocupado[k][0] < fim)


# ------------------------------------------------------------------ caracteres estranhos
@dataclass(slots=True)
class Anomalia:
    tipo: str                  # "etiquetas", "direcao", "largura_zero", "alfabetos"
    ini: int
    fim: int
    quantos: int
    lugares: list[tuple[int, int]]


_INVERTE = re.compile("[\u202e\u202d\u2067][^\u202c\u2069\n]{0,2000}")
_NO_MEIO = re.compile("(?<=[A-Za-z\u00c0-\u024f0-9])[\u200b-\u200d\u2060-\u2064\ufeff\u180e\u3164\u115f\u1160\uffa0\u034f\ufe00-\ufe0e]+"
                      "(?=[A-Za-z\u00c0-\u024f0-9])")
_LATINAS = re.compile("[A-Za-z\u00c0-\u024f]")
_DIREITA = re.compile("[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")
_OUTRO_ALFABETO = re.compile("[A-Za-z\u00c0-\u024f\u0370-\u052f\u0531-\u058f\u13a0-\u13fd\uab70-\uabbf]{4,40}")
_ESTRANHA = re.compile("[\u0370-\u052f\u0531-\u058f\u13a0-\u13fd\uab70-\uabbf]")


def anomalias(texto: str) -> list[Anomalia]:
    """Caracteres que mudam o que um programa lê sem mudar o que a pessoa vê. Hífen opcional, espaço inseparável e marca de ordem de
    bytes no começo são comuns e não entram; nem letras estrangeiras em nome, fórmula ou símbolo."""
    saida = []

    def juntar(tipo: str, lugares: list[tuple[int, int]], minimo: int = 1) -> None:
        quantos = sum(b - a for a, b in lugares) if tipo in ("etiquetas", "largura_zero") else len(lugares)
        if quantos >= minimo:
            saida.append(Anomalia(tipo, lugares[0][0], lugares[0][1], quantos, lugares))
    if texto.isascii():
        return saida
    juntar("etiquetas", [m.span() for m in _ETIQUETAS.finditer(texto) if not _bandeira(texto, *m.span())])
    juntar("direcao", [m.span() for m in _INVERTE.finditer(texto) if len(_LATINAS.findall(m.group())) >= 3 and not _DIREITA.search(m.group())])
    juntar("largura_zero", [m.span() for m in _NO_MEIO.finditer(texto)], 3)
    if _ESTRANHA.search(texto):
        juntar("alfabetos", list(_misturadas(texto)))
    return saida


def _misturadas(texto: str) -> Iterator[tuple[int, int]]:
    """Palavras comuns escritas com letras de dois alfabetos. Comum = está no vocabulário ou aparece no próprio texto escrita do jeito normal."""
    candidatas = []
    for m in _OUTRO_ALFABETO.finditer(texto):
        p = m.group()
        if _ESTRANHA.search(p) and len(_LATINAS.findall(p)) >= 2:
            lida = simples(p).texto.lower()
            if lida.isascii() and lida.isalpha():
                candidatas.append((m.span(), lida))
    if candidatas:
        normais = {simples(p).texto.lower() for p in set(re.findall("[A-Za-z\u00c0-\u024f]{4,40}", texto))}
        yield from (lugar for lugar, lida in candidatas if lida in VOCABULARIO or lida in CHAVES or lida in _COMUNS or lida in normais)


def como_estava(original: str) -> str:
    """Que disfarce havia num trecho que a leitura comum já entendeu; vazio se estava escrito normalmente."""
    if any(c in _ESPACOS_CHEIOS or "\ufe00" <= c <= "\ufe0f" or c >= "\U000e0000" or (c != "\u00ad" and unicodedata.category(c) == "Cf") for c in original):
        return "caracteres invisíveis no meio das palavras"
    if any(c in _VIRADAS for c in original):
        return _CABECA
    if any(c in _PARECIDAS for c in original):
        return "letras trocadas por outras parecidas"
    if any(c > "\u24af" and len(lida := expandir(c)) == 1 and lida != c and lida.isalnum() for c in original):
        return "letras de outro tipo"
    if len(re.findall("[\u0300-\u036f]{2,}", original)) >= 3:
        return "sinais empilhados sobre as letras"
    return ""
