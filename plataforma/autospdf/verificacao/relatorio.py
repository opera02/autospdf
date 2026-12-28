"""O relatório da verificação de prompts, jurisprudência e leis (VER-01, ADR 92): o que a pessoa vê.

Junta a leitura, a busca de comandos e a conferência das citações. Nunca diz que houve fraude nem que o documento é seguro: diz o que foi
achado, onde, e o que ficou sem ler ou sem conferir. O relatório traz trechos do documento e é guardado cifrado; `resumo` só tem contagens e
situações, porque aparece nas listas de trabalhos.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import groupby

from ..ferramentas_pdf import ErroPdf
from . import citacoes as reconhecedor
from . import comandos as buscador
from . import conferencia, leitor_arquivos, leitor_pdf, modelo, redacao
from .modelo import CAMADAS, CATEGORIAS, FRACOS, MOTIVOS, REGRAS, SITUACOES, Achado, Citacao, ErroVerificacao, Fluxo, Leitura, Trecho

MAX_VISIVEL = 1_000_000     # letras do texto visível que vai no relatório; passando disso, ele fica de fora
MAX_CITACOES = 5_000        # mostradas no relatório, das que pedem atenção às que conferem
MAX_INCERTOS = 5            # trechos que talvez ninguém veja, ou que mal se veem, mostrados pelo começo
MAX_ESCONDIDO = 500_000     # letras do texto escondido que vão inteiras no relatório, somadas todas as páginas
MIN_DIFICIL = 15            # letras: o número da folha e o nome no timbre são claros ou miúdos em muito documento

ORIGENS = {"acervo": "Arquivo da plataforma", "arquivo": "Arquivo do computador", "texto": "Texto colado"}
INTERNET = {"usada": "As fontes oficiais na internet foram consultadas.",
            "desligada": "A consulta às fontes na internet está desligada pela administração. A conferência usou só as tabelas que vêm no programa.",
            "nao_instalada": "Este servidor não consulta fontes na internet. A conferência usou só as tabelas que vêm no programa."}
NADA_A_CONSULTAR = "Nenhuma citação deste documento tinha fonte na internet para consultar. A conferência usou só as tabelas que vêm no programa."
DESLIGADA_NO_MEIO = ("A administração desligou a consulta à internet durante esta verificação. O que faltava foi conferido só com as tabelas que vêm no "
                     "programa.")
LIMITES_COMANDOS = (
    "O programa procura as formas conhecidas de esconder texto, mas não todas. Ficam de fora folha de estilo externa, algumas coberturas de desenho e a "
    "fonte que mostra uma letra e grava outra, quando vem num Word ou HTML, numa frase curta ou em letra de máquina de escrever. O que está guardado "
    "fora das páginas (propriedades, descrições de imagem, revisões) só entra aqui quando traz uma ordem ou letras invisíveis.",
    "Uma ordem à vista, escrita de um jeito novo, pode passar sem aviso: nos testes, isso aconteceu em cerca de uma a cada três. Não achar nada não "
    "garante que o documento seja seguro.",
    "Nem toda ordem que há no texto escondido é reconhecida como ordem, ainda mais no meio de muito texto. Leia o texto escondido antes de passar o "
    "documento a uma IA.",
    "O que está dentro de imagem não é lido. Numa digitalização sem texto, faça o OCR antes.")
LIMITES_CITACOES = (
    "“Confere” quer dizer que a fonte tem essa citação e nada divergiu. Não diz se ela serve ao caso.",
    "“Não encontrada” não prova que a citação não exista. Procure na página oficial antes de afirmar qualquer coisa.")
TEXTO_GRANDE = "O texto que se vê passa de 1 milhão de letras e não coube neste relatório. Por isso não há o botão para copiá-lo."
ESCONDIDO_DEMAIS = "Há mais texto escondido do que coube neste relatório. Dos últimos trechos, só o começo aparece."
PROCESSOS_FORA = "Os números de processo não foram procurados nos tribunais, porque essa opção não foi marcada no pedido."
_ORDEM = ("erro", "atencao", "nao_encontrada", "nao_conferida", "confere")
# O que o Unicode manda não desenhar (Default_Ignorable_Code_Point): quem cola o texto visível numa IA não pode levar isso sem saber.
_SEM_DESENHO = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0"
                          "\ufff0-\ufff8\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]")


@dataclass(frozen=True, slots=True)
class Origem:
    tipo: str        # chave de ORIGENS
    nome: str
    dados: bytes


def ler(origem: Origem, avancar: Callable[[int, int], None]) -> Leitura:
    if origem.tipo == "texto":
        return leitor_arquivos.ler_texto(origem.dados.decode("utf-8"))
    if origem.tipo == "acervo" or b"%PDF-" in origem.dados[:1024]:
        return leitor_pdf.ler(origem.dados, avancar=avancar)
    return leitor_arquivos.ler(origem.nome, origem.dados)


def verificar(origem: Origem, *, comandos: bool, citacoes: bool, processos: bool, consultar: Callable[[str, dict], dict] | None, internet: str,
              guarda_dias: int, avancar: Callable[[int | None, int], None]) -> tuple[dict, dict]:
    """(relatório, resumo). `avancar(feitas, total)` conta páginas; na conferência, que depende da internet, só avisa que continua."""
    try:
        leitura = ler(origem, avancar)
    except ErroPdf as e:
        raise ErroVerificacao(e.codigo, e.mensagem) from None
    if sum(len(t.texto) for t in leitura.trechos) > modelo.MAX_LETRAS:
        raise ErroVerificacao("texto_grande", modelo.letras_demais(modelo.MAX_LETRAS))
    avancar(None, 0)
    achados = buscador.procurar(leitura) if comandos else None
    itens = contagens = revisao = None
    if citacoes:
        avancar(None, 0)
        revisao = redacao.procurar(leitura)
        itens = reconhecedor.reconhecer(leitura)
        contagens = conferencia.conferir(itens, consultar, processos=processos, avancar=lambda feitas, total: avancar(None, 0))
    return montar(origem, leitura, achados=achados, contagem=buscador.resumo(achados) if achados is not None else None, citacoes=itens,
                  contagens=contagens, revisao=revisao, internet=internet, processos=processos, guarda_dias=guarda_dias)


def montar(origem: Origem, leitura: Leitura, *, achados: list[Achado] | None, contagem: dict | None, citacoes: list[Citacao] | None,
           contagens: dict | None, revisao: list[dict] | None, internet: str, processos: bool, guarda_dias: int) -> tuple[dict, dict]:
    nao_lido = [{"codigo": n.codigo, "texto": n.texto, "paginas": list(n.paginas), "quantos": n.quantos} for n in leitura.nao_lido]
    limites: list[str] = []
    relatorio = {
        "tipo": "verificacao_prompts_citacoes", "regras": REGRAS, "verificado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "origem": {"tipo": origem.tipo, "rotulo": ORIGENS[origem.tipo], "nome": origem.nome, "formato": leitura.formato, "paginas": leitura.paginas,
                   "letras": sum(len(t.texto) for t in leitura.trechos), "tamanho": len(origem.dados), "sha256": hashlib.sha256(origem.dados).hexdigest()},
        "comandos": None, "citacoes": None, "revisao": revisao, "nao_lido": nao_lido, "limites": limites, "lido": _lido(leitura)}
    if any(t.escondido and t.camada != "metadado" for t in leitura.trechos) \
            or any(a.escondido or a.incerto or a.categoria == "caracteres_invisiveis" for a in achados or ()):
        limpo = _SEM_DESENHO.sub("", Fluxo(t for t in leitura.trechos if not t.escondido and not t.incerto).texto)
        if len(limpo) <= MAX_VISIVEL:
            relatorio["texto_visivel"] = limpo   # para levar o documento a uma IA sem o que está, ou pode estar, escondido nele
        else:
            limites.append(TEXTO_GRANDE)
    if achados is not None:
        relatorio["comandos"] = {**contagem, "achados": [_achado(a) for a in achados]}
        resta = MAX_ESCONDIDO
        for a in relatorio["comandos"]["achados"]:
            resta -= len(a["inteiro"])
            if resta < 0:
                a["inteiro"] = ""
        if resta < 0:
            limites.append(ESCONDIDO_DEMAIS)
        # Sem ordem não é alerta, mas a pessoa precisa saber dele: uma frase comum também engana uma IA.
        for chave, escolhe, minimo in (("incertos", lambda t: t.incerto, 1), ("dificeis", _mal_se_ve, MIN_DIFICIL)):
            if amostra := _amostra(leitura, escolhe, minimo):
                relatorio[chave] = amostra
        limites += LIMITES_COMANDOS
    relatorio["origem"]["guarda"] = _guarda(origem.tipo, guarda_dias, ["trechos dele", *(["o texto escondido"] if any(a.inteiro for a in achados or ()) else []),
                                                                       *(["todo o texto que se vê"] if relatorio.get("texto_visivel") else [])])
    if citacoes is not None:
        ordenadas = sorted(citacoes, key=lambda c: _ORDEM.index(c.situacao))   # o que pede atenção vem primeiro; o resto segue a ordem do documento
        tem_processo = any(c.tipo == "processo" for c in citacoes)
        relatorio["citacoes"] = {**contagens, "internet": internet, "aviso_internet": _aviso_internet(internet, contagens), "processos": processos,
                                 "itens": [_citacao(c) for c in ordenadas[:MAX_CITACOES]], "a_mais": max(0, len(ordenadas) - MAX_CITACOES)}
        limites += LIMITES_CITACOES
        if tem_processo and not processos:
            limites.append(PROCESSOS_FORA)
    return relatorio, {
        "comandos": contagem, "nao_lido": len(nao_lido), "revisao": None if revisao is None else sum(x["quantos"] for x in revisao),
        "citacoes": None if citacoes is None else {**{s: contagens.get(s, 0) for s in SITUACOES}, "internet": internet}}


def _guarda(tipo: str, dias: int, traz: list[str]) -> str:
    """O que veio só no pedido não fica, mas o relatório fica, e traz parte dele."""
    if tipo == "acervo":
        return ""
    lista = f"{', '.join(traz[:-1])} e {traz[-1]}, e" if len(traz) > 1 else f"{traz[0]} e"
    prazo = f"por {dias} {'dia' if dias == 1 else 'dias'}" if dias else "sem prazo para apagar"
    return f"O {tipo} não ficou guardado. Este relatório traz {lista} fica guardado, cifrado, {prazo}."


def _aviso_internet(internet: str, contagens: dict) -> str:
    """O que a internet acrescentou à conferência, que fontes falharam e quantas consultas não couberam no tempo."""
    partes, adiadas = [INTERNET[internet]], contagens.get("adiadas", 0)
    if contagens.get("desligada_no_meio"):
        partes = [DESLIGADA_NO_MEIO]
    elif internet == "usada" and not contagens.get("consultas") and not adiadas:
        partes = [NADA_A_CONSULTAR]
    if falhas := [f["nome"] for f in contagens.get("fontes", []) if f["situacao"] != "ok"]:
        partes.append(f"Não responderam: {'; '.join(falhas)}. Onde dava, valeram as tabelas que vêm no programa.")
    if adiadas:
        partes.append(f"{f'{adiadas} consultas ficaram' if adiadas > 1 else '1 consulta ficou'} para depois, porque acabou o tempo reservado a este documento. "
                      "Verifique de novo para continuar: as leis, os temas e os acórdãos já baixados não são pedidos outra vez.")
    return " ".join(partes)


def _lido(leitura: Leitura) -> list[dict]:
    """Letras lidas em cada parte do documento, e quantas delas ninguém vê."""
    partes: dict[str, list[int]] = {}
    for t in leitura.trechos:
        soma = partes.setdefault(t.camada, [0, 0])
        soma[0] += len(t.texto)
        soma[1] += len(t.texto) if t.escondido else 0
    return [{"parte": CAMADAS[k], "letras": letras, "escondidas": escondidas} for k, (letras, escondidas) in partes.items()]


def _mal_se_ve(t: Trecho) -> bool:
    """Aparece, mas com um motivo fraco: letra muito pequena, ou quase da cor do fundo."""
    return bool(t.motivos) and FRACOS.issuperset(t.motivos) and not t.escondido and not t.incerto


def _amostra(leitura: Leitura, escolhe: Callable[[Trecho], bool], minimo: int) -> dict | None:
    """Quantos são os trechos escolhidos, em que páginas estão e como os primeiros começam, sem repetir o rodapé que está em todas elas."""
    quantos, paginas, trechos = 0, set(), {}
    for (escolhido, pagina), grupo in groupby(leitura.trechos, key=lambda t: (escolhe(t), t.pagina)):
        texto = " ".join(_SEM_DESENHO.sub("", Fluxo(grupo).texto).split()) if escolhido else ""
        if sum(map(str.isalnum, texto)) >= minimo:
            trechos[texto if len(texto) <= 120 else texto[:120].rstrip() + "…"] = None
            quantos += 1
            paginas |= {pagina} - {None}
    return {"quantos": quantos, "diferentes": len(trechos), "paginas": sorted(paginas), "trechos": list(trechos)[:MAX_INCERTOS]} if trechos else None


def _achado(a: Achado) -> dict:
    return {"categoria": a.categoria, "titulo": CATEGORIAS[a.categoria], "nivel": a.nivel, "trecho": a.trecho, "onde": [x.como_dict() for x in a.onde],
            "escondido": a.escondido, "incerto": a.incerto, "motivos": [MOTIVOS[m] for m in a.motivos], "disfarce": a.disfarce,
            "decifrado": a.decifrado, "mencao": a.mencao,
            "vezes": a.vezes, "explicacao": a.explicacao, "sugestao": a.sugestao, "inteiro": a.inteiro}


def _citacao(c: Citacao) -> dict:
    return {"tipo": c.tipo, "rotulo": c.rotulo, "situacao": c.situacao, "situacao_rotulo": SITUACOES[c.situacao], "trecho": c.trecho,
            "onde": [x.como_dict() for x in c.onde], "vezes": c.vezes, "citado": c.citado, "observacoes": c.observacoes, "oficial": c.oficial,
            "fonte": c.fonte, "link": c.link,
            # a busca do tribunal pede que se cole o número
            "copiar": c.dados.get("numero", "") if c.tipo == "processo" else c.rotulo if c.tipo == "precedente" else ""}
