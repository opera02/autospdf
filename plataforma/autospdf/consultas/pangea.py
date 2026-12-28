"""Súmulas, temas e incidentes pelo Pangea/BNP, a pesquisa pública do Banco Nacional de Precedentes, do CNJ (VER-01, ADR 92).

Cobre o que os portais dos tribunais não deixam um programa consultar: as súmulas e os temas do STF, os temas do TST e da TNU, os incidentes e as
súmulas dos tribunais. Cada tribunal manda os seus ao banco, e nem todos mandam tudo nem mantêm em dia o que mandaram. Por isso, quando um número
não aparece, uma segunda pergunta diz o que o banco tem daquele tribunal, e só uma lista completa permite dizer que ele não foi achado. As mesmas
funções leem a cópia do banco que vem nas tabelas do programa.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .guarda import Guarda
from .rede import Fonte, Rede, Regra
from .stj import data_iso, formato, limpo, pedido_invalido, resposta, sem_acento

NOME, LINK = "CNJ, Banco Nacional de Precedentes", "https://pangeabnp.pdpj.jus.br/"
ENDERECOS = {"pangeabnp.pdpj.jus.br": Regra((re.compile(r"/api/v1/precedentes"),), frozenset({"POST"}), tentativas=2)}
DIAS, DIAS_SEM_ACHAR = 7, 1
MAX_BUSCA = 4 * 1024 * 1024
MAX_TEXTO = 4500
CORTE_NA_ORIGEM = 3950         # o banco guarda até 4.000 letras de cada campo, e nem sempre põe reticências no que cortou
COMPLETA = 0.95                # a lista em que quase todo número, do 1 ao maior, está presente
VERBETES, ACOES = ("SUM", "SV", "OJ"), ("ADI", "ADC", "ADO", "ADPF")
ESPECIES = {"SUM": ("Súmula", "súmulas"), "SV": ("Súmula Vinculante", "súmulas vinculantes"), "OJ": ("OJ", "orientações jurisprudenciais"),
            "RG": ("Tema", "temas"), "IRR": ("Tema", "temas"), "PUIL": ("Tema", "temas"), "IRDR": ("IRDR", "IRDR"), "IAC": ("IAC", "IAC"),
            **{a: (a, "ações") for a in ACOES}}
_DE_CADA = {"STF": ("SUM", "SV", "RG", *ACOES), "STJ": ("SUM", "IAC"), "TST": ("IRR", "IRDR", "IAC"), "STM": ("IRDR",), "TNU": ("PUIL",)}
_DOS_OUTROS = ("SUM", "IRDR", "IAC", "OJ")
_UFS = "AC AL AM AP BA CE ES GO MA MG MS MT PA PB PE PI PR RJ RN RO RR RS SC SE SP TO".split()
_SIGLAS = {t: t for t in (*_DE_CADA, *(f"TJ{uf}" for uf in _UFS))} | {"TJDFT": "TJDF"} | {f"TRF{n}": f"TRF{n:02d}" for n in range(1, 7)} \
    | {f"TRT{n}": f"TRT{n:02d}" for n in range(1, 25)}
TRIBUNAIS = {sigla: tribunal for tribunal, sigla in _SIGLAS.items()}          # pela sigla que o banco usa
_SITUACOES = {"APROVADO": "Vigente", "ALTERADO": "Alterada", "PUBLICACAO_SUSPENSA": "Publicação suspensa",
              "ADMITIDO_POSSIVEL_REVISAO_TESE": "Admitido - possível revisão de tese"}
_EFEITOS = (("cancelad", "cancelado"), ("revogad", "cancelado"), ("nao admitid", "nao_admitido"), ("superad", "superado"), ("publicacao_suspensa", "suspenso"),
            ("alterad", "alterado"), ("revisad", "alterado"))
# O texto que conta que a própria tese caiu ou vai ser revista, enquanto a situação do banco só diz "julgado".
_RESSALVA = re.compile(r"\btese(?: juridica)? (?:superada|cancelada|revogada|revisada|em revisao|a ser revisada)\b|\bpossivel revisao d[ae] tese\b|"
    r"\bentendimento superado\b|\bcancel(?:ou|ad[oa]) (?:a tese|pel[oa] (?:resolucao|tribunal|pleno|orgao especial))|\(revisad[oa] pel[oa] |"
    r"\A\W*(?:em revisao|cancelad[oa]|superad[oa]|revogad[oa]|revisad[oa])(?: pel[oa] |\W*[(.:;]|\Z)")
_CLASSES = {"1348": "RE", "11880": "ARE", "1320": "AI"}          # na tabela de classes do CNJ
# O STF não atualiza as suas súmulas no banco desde maio de 2025: o que mudou depois foi anotado à mão, conferido em 26/12/2026.
_VINCULANTES = "https://portal.stf.jus.br/jurisprudencia/sumariosumulas.asp?base=26"
ANOTADAS = {
    ("STF", "SV", 9): {"situacao": "Cancelada", "efeito": "cancelado", "link": _VINCULANTES,
                       "nota": "O Plenário do STF cancelou esta súmula em setembro de 2025 (PSV 60). O banco do CNJ ainda a mostra como vigente."},
    ("STF", "SV", 63): {"situacao": "Vigente", "link": _VINCULANTES,
                        "tese": "O tráfico privilegiado (art. 33, § 4º, da Lei nº 11.343/2006) não configura crime hediondo, afastando-se a aplicação dos "
                                "parâmetros mais rigorosos de progressão de regime e de livramento condicional.",
                        "nota": "O Plenário do STF aprovou esta súmula em setembro de 2025 (PSV 125). O banco do CNJ ainda não a tem, e o texto foi anotado à mão."}}


def tem(tribunal: str, especie: str) -> bool:
    """O banco recebe esta espécie deste tribunal? Não diz se o tribunal já mandou alguma."""
    return tribunal in _SIGLAS and especie in _DE_CADA.get(tribunal, _DOS_OUTROS)


def _milhar(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def nome(tribunal: str, especie: str, numero: int) -> str:
    n = f"{ESPECIES[especie][0]} {_milhar(numero)}"
    if especie == "SV" or especie in ACOES:
        return n
    return n + (" da repercussão geral do STF" if especie == "RG" else " da TNU" if tribunal == "TNU" else f" do {tribunal}")


def efeito(situacao: str) -> str:
    """O que a situação do precedente muda para quem o cita: "cancelado", "alterado"…, ou nada. O texto dele pode ainda dar "ressalva"."""
    sinais = sem_acento(situacao)
    return next((e for sinal, e in _EFEITOS if sinal in sinais), "")


def registro(x: dict) -> dict:
    """O que interessa de um precedente do banco, já limpo. Só vêm os campos que a origem preencheu."""
    bruta, questao, tese = limpo(x.get("situacao"), 200), _texto(x.get("questao")), _texto(x.get("tese"))
    fala_de_si = any(_RESSALVA.search(sem_acento(t)) for t in (tese, questao))
    campos = {"situacao": _SITUACOES.get(bruta, bruta), "efeito": efeito(f"{limpo(x.get('alertaSituacao'), 60)} {bruta}") or "ressalva" * fala_de_si,
              "processo": _paradigma(x) if x.get("tipo") == "RG" else "", "questao": questao, "tese": tese,
              "ementa": limpo(x.get("textoEmenta"), MAX_TEXTO), "em": data_iso(x.get("ultimaAtualizacao"))}
    return {k: v for k, v in campos.items() if v}


def _paradigma(x: dict) -> str:
    """O processo em que o STF julga o tema, "RE 574.706": cada tema tem um só."""
    p = x.get("processosParadigma")
    p = p[0] if isinstance(p, list) and p and isinstance(p[0], dict) else {}
    classe, numero = _CLASSES.get(str(p.get("classe"))), str(p.get("numero"))
    return f"{classe} {_milhar(int(numero))}" if classe and re.fullmatch(r"\d{1,9}", numero, re.A) else ""


def _texto(bruto: Any) -> str:
    t = limpo(bruto, MAX_TEXTO)
    if re.fullmatch(r"nao informad[oa]\.?", sem_acento(t)):
        return ""
    if isinstance(bruto, str) and len(bruto) >= CORTE_NA_ORIGEM and not t.endswith("…"):
        return re.sub(r"\s*\.\.\.$", "", t) + "…"
    return t


def resultado(tribunal: str, especie: str, numero: int, achado: dict | None, quantos: int, maior: int, *,
              onde: str = "no Banco Nacional de Precedentes do CNJ", em: str = "") -> dict:
    """A resposta sobre um número, venha ela do banco ou da cópia do programa: `achado` é um `registro`; `quantos` e `maior`, o que a lista tem."""
    procurado, situacao, itens = f"{nome(tribunal, especie, numero)}, {onde}", "insuficiente", []
    anotada = ANOTADAS.get((tribunal, especie, numero))
    if anotada and (achado is None or "efeito" in anotada and achado.get("efeito") != anotada["efeito"]):
        achado = (achado or {}) | anotada
    maior = max([maior, *(n for t, e, n in ANOTADAS if (t, e) == (tribunal, especie))])
    if achado is not None:
        situacao, itens = "encontrado", [_item(tribunal, especie, numero, achado)]
    elif especie in ACOES:
        procurado += ", que não tem todas as ações do STF"
    elif not quantos:
        procurado += f", que não tem {ESPECIES[especie][1]} deste tribunal"
    elif numero > maior and quantos >= COMPLETA * maior:
        procurado, situacao = f"{procurado}, que vai até o número {_milhar(maior)}", "nao_encontrado"
    else:
        procurado += ", onde a lista deste tribunal não está completa"
    return resposta(situacao, itens, procurado, NOME, LINK, em)


def _item(tribunal: str, especie: str, numero: int, r: dict) -> dict:
    questao, tese = r.get("questao", ""), r.get("tese", "")
    textos = {"texto": tese or questao} if especie in VERBETES else {"questao": questao, "tese": tese}      # o STF põe o texto da súmula na questão
    if especie in ACOES:
        textos["ementa"] = r.get("ementa", "")
    if especie == "RG":
        textos["processo"] = r.get("processo", "")
    atualizado = f"Registro atualizado em {'/'.join(r['em'].split('-')[::-1])} no banco do CNJ." if r.get("em") else ""
    return {"nome": nome(tribunal, especie, numero), "tribunal": tribunal, "numero": numero, "situacao": r.get("situacao", ""), "efeito": r.get("efeito", ""), **textos,
            "nota": r.get("nota") or atualizado, "link": r.get("link") or f"{LINK}pesquisa?orgao={_SIGLAS[tribunal]}&tipo={especie}&nr={numero}"}


def filtro(siglas: list[str], especie: str, numero: str = "", *, ordem: str = "Text", pagina: int = 1, tamanho: int = 10) -> dict:
    """O corpo do pedido. Vão todos os campos, mesmo vazios: sem algum deles o serviço responde com erro interno."""
    vazios = dict.fromkeys(("buscaGeral", "todasPalavras", "quaisquerPalavras", "semPalavras", "trechoExato", "atualizacaoDesde", "atualizacaoAte"), "")
    return {"filtro": vazios | {"cancelados": True, "ordenacao": ordem, "nr": numero, "pagina": pagina, "tamanhoPagina": tamanho, "orgaos": siglas, "tipos": [especie]}}


def buscar(rede: Rede, siglas: list[str], especie: str, numero: str = "", **opcoes: Any) -> tuple[int, list[dict]]:
    """(quantos há, os que vieram nesta página). O que não for do órgão, da espécie e do número pedidos é mudança no serviço, não resposta; texto que
    veio de outro tipo, também: sem perceber, um cancelamento passaria por vigente."""
    r = rede.pedir("POST", f"{LINK}api/v1/precedentes", json=filtro(siglas, especie, numero, **opcoes), aceita="application/json", maximo=MAX_BUSCA)
    try:
        d = json.loads(r.dados)
        total, achados = d["total"], d["resultados"]
        certa = type(total) is int and total >= 0 and isinstance(achados, list) and (total > 0) == bool(achados) and all(
            x["orgao"] in siglas and x["tipo"] == especie and re.fullmatch(r"\d{1,20}", str(x["nr"]), re.A) and numero in ("", str(x["nr"]))
            and all(isinstance(x.get(k), str | None) for k in ("situacao", "alertaSituacao", "questao", "tese", "textoEmenta")) for x in achados)
    except (ValueError, KeyError, TypeError, RecursionError):
        certa = False
    if not certa:
        raise formato("o Banco Nacional de Precedentes do CNJ")
    return total, achados


def _validar(consulta: dict) -> dict:
    if set(consulta) != {"tribunal", "especie", "numero"} or not isinstance(consulta["tribunal"], str) or not isinstance(consulta["especie"], str) \
            or type(consulta["numero"]) is not int or not 1 <= consulta["numero"] <= 99_999 or not tem(consulta["tribunal"], consulta["especie"]):
        raise pedido_invalido()
    return dict(consulta)


def _consultar(rede: Rede, guarda: Guarda, consulta: dict) -> dict:
    tribunal, especie, numero = consulta["tribunal"], consulta["especie"], consulta["numero"]
    sigla = _SIGLAS[tribunal]
    chave = f"bnp:{sigla}:{especie}:{numero}"
    if guardada := guarda.obter(chave):
        return guardada
    _, achados = buscar(rede, [sigla], especie, str(numero))
    sozinha = achados or especie in ACOES or (tribunal, especie, numero) in ANOTADAS          # não depende do que mais a lista tem
    quantos, maior = (0, 0) if sozinha else _alcance(rede, guarda, sigla, especie)
    r = resultado(tribunal, especie, numero, registro(achados[0]) if achados else None, quantos, maior)
    guarda.gravar(chave, r, DIAS if achados else DIAS_SEM_ACHAR)
    return r


def _alcance(rede: Rede, guarda: Guarda, sigla: str, especie: str) -> tuple[int, int]:
    """Quantos precedentes desta espécie o banco tem do tribunal, e o maior número."""
    chave = f"bnp:{sigla}:{especie}"
    if (a := guarda.obter(chave)) is None:
        total, achados = buscar(rede, [sigla], especie, ordem="Nume-Desc")
        a = {"quantos": total, "maior": max((int(x["nr"]) for x in achados), default=0)}
        guarda.gravar(chave, a, DIAS_SEM_ACHAR)
    return a["quantos"], a["maior"]


FONTES = {"precedente": Fonte(NOME, LINK, _validar, _consultar)}
