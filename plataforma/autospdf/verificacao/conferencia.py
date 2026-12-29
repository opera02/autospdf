"""Confere cada citação nas tabelas do programa e, quando há consulta à internet, nas fontes oficiais.

Só o que não pode existir vira `erro`: dígito verificador, tribunal do número, ano que ainda não chegou, artigo depois do último conferido. Não
achar não prova nada, e por isso a mensagem diz o que foi procurado e onde. `confere` exige que uma fonte tenha confirmado e que nada tenha
divergido. O que a fonte devolve é texto de terceiros: só se guardam os campos conhecidos, e um link só vale se for https.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from datetime import date
from difflib import get_close_matches
from functools import lru_cache
from itertools import accumulate
from time import monotonic
from typing import NamedTuple

from ..cabecalhos import hoje
from ..consultas import atos, pangea, stf
from ..consultas.cliente import Indisponivel
from . import tabelas
from .citacoes import do_tribunal, mesmo_ano, nome_do_orgao
from .modelo import SITUACOES, Citacao

MAX_FALHAS = 3
PRAZO_FONTES_S = 600        # das consultas de um documento, somadas: o trabalho inteiro tem 900
PARECIDO = 0.85
MIN_PALAVRAS = 6
FOLGA_PUBLICACAO = 4        # dias entre a disponibilização no diário e a publicação, contando fim de semana
MAX_OFICIAL = 3000
MAX_CANDIDATO = 700         # do texto de cada tribunal que pode ser o da citação
_ORDEM = {"norma": 0, "ato": 0, "sumula": 0, "orientacao": 0, "enunciado": 0, "tema": 1, "precedente": 2, "processo": 3}
_FONTES = {"lei": "Senado Federal, dados abertos", "artigo": "Normas.leg.br, Congresso Nacional", "tema_stj": "STJ, temas repetitivos",
    "acordao_stj": "STJ, espelhos de acórdãos", "acordao_stf": stf.NOME, "ato": "Atos de órgãos federais e leis dos estados", "precedente": pangea.NOME,
           "processo": "Tribunais e CNJ, por número de processo"}
_CAMPOS = ("nome", "tribunal", "classe", "orgao", "relator", "julgado_em", "afetado_em", "publicado_em", "data", "situacao", "nota", "processo", "questao",
    "tese", "ementa", "texto", "revogada_por", "grau")
_PAGINAS_STF = {"STF": "https://portal.stf.jus.br/jurisprudencia/sumariosumulas.asp?base=30", "SV": "https://portal.stf.jus.br/jurisprudencia/sumariosumulas.asp?base=26",
                "RG": "https://portal.stf.jus.br/jurisprudenciaRepercussao/pesquisarProcesso.asp"}
_MAX_NUMERO = 99_999                                              # o que o serviço de consultas aceita como número de precedente
_RESSALVA = ("ressalva", "O próprio texto da fonte fala em cancelamento, superação ou revisão. Leia-o antes de usar.")
_AVISOS_VERBETE = {"ressalva": _RESSALVA, "cancelado": ("cancelada", "Foi cancelada pelo tribunal."), "superado": ("superada", "O tribunal a considera superada."),
                   "suspenso": ("suspensa", "O tribunal suspendeu a publicação dela."),
                   "alterado": ("alterada", "O tribunal mudou a redação. Confira se o documento usa a atual.")}
_AVISOS_TEMA = {"ressalva": _RESSALVA, "superado": ("superado", "O tribunal considera superado este {}."),
                "suspenso": ("suspenso", "O tribunal suspendeu a publicação deste {}."),
                "cancelado": ("cancelado", "O {} foi cancelado pelo tribunal."), "nao_admitido": ("nao_admitido", "O tribunal não admitiu este {}."),
                "alterado": ("alterada", "O tribunal reviu a tese deste {}. Confira se o documento usa a atual.")}
_COMO_ESTA = {"cancelado": "cancelado", "nao_admitido": "não admitido", "alterado": "revisto", "superado": "superado", "suspenso": "suspenso",
              "ressalva": "com ressalva no texto"}
_JULGADO = re.compile(r"julgado|publicado|nao ha repercussao")
_NEGAM = {"nao", "nem", "sem", "nunca", "jamais"}
_DATAS = {"julgado_em": "o julgamento", "publicado_em": "a publicação"}
_FEDERAIS = {"LEI": "As leis federais", "LCP": "As leis complementares federais", "EMC": "As emendas à Constituição Federal"}
_LINKS_ATOS = {"CNJ": "https://atos.cnj.jus.br/", "CJF": "https://www.cjf.jus.br/", "BCB": "https://www.bcb.gov.br/estabilidadefinanceira/buscanormas",
               "CMN": "https://www.bcb.gov.br/estabilidadefinanceira/buscanormas", "RFB": "https://normas.receita.fazenda.gov.br/",
               "ANS": "https://componentes-portal.ans.gov.br/link/legislacoes"}
_UF_DO_ESTADO = {nome: uf for uf, nome in tabelas.ESTADOS.items()}


def conferir(citacoes: list[Citacao], consultar: Callable[[str, dict], dict] | None, *, processos: bool, avancar=lambda feitas, total: None,
             prazo_s: float = PRAZO_FONTES_S) -> dict:
    """Preenche situação, observações, dado oficial, fonte e link de cada citação. Devolve as contagens e como cada fonte respondeu. O que não
    couber no prazo das consultas é conferido só pelas tabelas e contado em `adiadas`. Se a administração desligar a consulta durante o trabalho, o
    resto também segue pelas tabelas, e `desligada_no_meio` diz isso."""
    c = _Conferencia(consultar, processos, monotonic() + prazo_s)
    ordenadas = sorted(citacoes, key=lambda x: _ORDEM[x.tipo])
    if consultar:
        for x in ordenadas:
            if x.tipo == "norma":
                c.lei(x.dados)          # todas as leis antes dos artigos
                avancar(0, len(ordenadas))
    for i, x in enumerate(ordenadas, 1):
        if x.tipo in ("precedente", "processo"):
            _datas(x)
        getattr(c, x.tipo)(x)
        avancar(i, len(ordenadas))
    c.fechar_textos()
    for x in citacoes:
        if not x.observacoes and x.fonte:
            x.situacao = "confere"
    contagem = Counter(x.situacao for x in citacoes)
    return {**{s: contagem[s] for s in SITUACOES}, "consultas": c.feitas, "adiadas": c.adiadas, "desligada_no_meio": c.desligada,
            "fontes": [{"nome": n, "situacao": s} for n, s in c.fontes.items()]}


def _datas(c: Citacao) -> None:
    """A data do julgado que não existe, ou que ainda não chegou, não precisa de fonte para ser apontada."""
    for campo, escrita in c.dados.get("datas_impossiveis", []):
        c.observar("data_impossivel", f"A data d{_DATAS[campo]}, {escrita}, não existe no calendário.", "atencao")
    for campo, nome in _DATAS.items():
        if (dia := c.dados.get(campo, "")) > hoje().isoformat():
            ressalva = " Se for uma sessão marcada, está certo." if campo == "julgado_em" else ""
            c.observar("data_futura", f"A data d{nome}, {_dia(dia)}, ainda não chegou.{ressalva}", "atencao")


def _dia(iso: str) -> str:
    return "/".join(reversed(iso.split("-")))


def _milhar(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _https(link: object) -> str:
    return link if isinstance(link, str) and re.fullmatch(r"https://[^\s\"'<>\\]{4,500}", link) else ""


def _oficial(item: dict) -> dict:
    return {k: item[k][:MAX_OFICIAL] for k in _CAMPOS if isinstance(item.get(k), str) and item[k]}


def _texto(item: dict, campo: str) -> str:
    return item[campo] if isinstance(item.get(campo), str) else ""


def _numero(v: object) -> int:
    return v if type(v) is int else 0


def _e(partes: list[str]) -> str:
    return " e ".join(filter(None, (", ".join(partes[:-1]), partes[-1])))


_RECURSO = re.compile(r"(?i)apela|agravo|recurso|embargos|remessa|(?:ac|ai|ap\w*|ag\w*|rese|ri|ro)$")
_LUGAR = re.compile(r"caput|parágrafo único|§ \d{1,3}º?(?:-[A-Z])?", re.A)
_CAIU = {"revogado": "foi revogado", "vetado": "foi vetado", "inconstitucional": "foi declarado inconstitucional", "sem_eficacia": "perdeu a eficácia"}
_CERTEZA = {"desligada": 0, "falha": 1, "insuficiente": 1, "nao_encontrado": 2, "encontrado": 3}


class _Conferencia:
    def __init__(self, consultar: Callable[[str, dict], dict] | None, processos: bool, fim: float) -> None:
        self.consultar, self.com_processos, self.fim = consultar, processos, fim
        self.feitas = self.adiadas = 0
        self.desligada = False
        self.fontes: dict[str, str] = {}
        self._respostas: dict[str, dict] = {}
        self._seguidas: Counter = Counter()
        self._textos: list[_Comparado] = []       # o que cada texto citado deu, para decidir no fim

    def pedir(self, fonte: str, consulta: dict) -> dict:
        """A resposta, sempre com `situacao`: a da fonte, "falha" ou "desligada". Pedidos iguais saem uma vez só."""
        chave = fonte + json.dumps(consulta, sort_keys=True)
        if chave not in self._respostas:
            if self.consultar is None:
                return {"situacao": "desligada", "itens": []}
            self._respostas[chave] = self._chamar(fonte, consulta)
        return self._respostas[chave]

    def _chamar(self, fonte: str, consulta: dict) -> dict:
        nome = _FONTES[fonte]
        site = fonte + (consulta["numero"][16:20] if fonte == "processo" else "")      # cada tribunal tem o seu, e um fora do ar não diz nada dos outros
        if self._seguidas[site] >= MAX_FALHAS:
            return {"situacao": "falha", "itens": [], "mensagem": f"{nome}: a fonte deixou de ser consultada depois de {MAX_FALHAS} falhas seguidas."}
        if monotonic() >= self.fim:
            self.adiadas += 1
            return {"situacao": "falha", "itens": [], "mensagem": ""}
        self.feitas += 1
        try:
            r = self.consultar(fonte, consulta)
        except Indisponivel as e:
            if e.codigo == "desligada":
                self.consultar, self.desligada = None, True
                self.feitas -= 1
                return {"situacao": "desligada", "itens": []}
            if e.codigo != "pedido_invalido":       # o pedido é que não serve; a fonte está de pé
                self._seguidas[site] += 1
                self.fontes[nome] = e.codigo
            return {"situacao": "falha", "itens": [], "mensagem": f"{nome}: {e.mensagem}."}
        itens = [x for x in r["itens"] if isinstance(x, dict)] if isinstance(r, dict) and isinstance(r.get("itens"), list) else []
        if not isinstance(r, dict) or r.get("situacao") not in ("encontrado", "nao_encontrado",
            "insuficiente") or r["situacao"] == "encontrado" and not itens:
            self._seguidas[site] += 1
            self.fontes[nome] = "formato"
            return {"situacao": "falha", "itens": [], "mensagem": f"{nome}: a resposta veio num formato que este programa não conhece."}
        self._seguidas[site] = 0
        self.fontes.setdefault(nome, "ok")
        de = r["fonte"] if isinstance(r.get("fonte"), dict) else {}
        return r | {"itens": itens, "procurado": _texto(r, "procurado").rstrip("."),
                    "origem": {"nome": _texto(de, "nome") or nome, "link": _https(de.get("link")), "em": _texto(r, "consultado_em")
                    or hoje().isoformat(), "internet": True}}

    def tabela(self, c: Citacao, nome: str, fonte: dict | None = None) -> None:
        fonte = fonte or tabelas.FONTES[nome]
        c.fonte = {"nome": fonte["nome"], "link": fonte["link"], "em": fonte["em"], "internet": False}
        self.fontes.setdefault(fonte["nome"], "ok")

    def da_fonte(self, c: Citacao, r: dict, item: dict | None = None) -> None:
        c.fonte = r["origem"]
        if item:
            c.oficial |= _oficial(item)
            c.link = _https(item.get("link")) or c.link

    def sem_resposta(self, c: Citacao, r: dict, desligada: str) -> None:
        if r["situacao"] == "desligada":
            c.observar("sem_internet", desligada, "nao_conferida")
        elif not r["mensagem"]:
            c.observar("consulta_adiada", "O tempo reservado às consultas deste documento acabou antes desta.", "nao_conferida")
        else:
            c.observar("fonte_nao_respondeu", f"Não deu para consultar. {r['mensagem']}", "nao_conferida")

    def texto(self, c: Citacao, oficiais: list[str], onde: str) -> None:
        """Compara cada texto citado com cada texto oficial e guarda o melhor resultado."""
        citados = _citados(c)
        if not (linhas := [_linhas(o) for o in oficiais if o]):
            if any(len(_palavras(t)) >= MIN_PALAVRAS for t in citados):
                _uma_vez(c, "texto_sem_fonte", "A fonte tem a citação, mas não mostra o texto dela, e o citado não foi comparado.", "nao_conferida")
            return
        for citado in citados:
            resultado, _, oficial = max(((*comparar(citado, o), o) for o in linhas), key=lambda x: (x[0] == "igual", x[1]))
            if resultado in ("parecido", "diferente") and any(o.endswith("…") for o in oficiais):
                self._cortado(c)
            else:
                self._textos.append(_Comparado(c, citado, citado, resultado, oficial, onde))

    def do_banco(self, tribunal: str, especie: str, numero: int) -> dict:
        """O precedente no banco do CNJ. A cópia que está no programa responde quando a internet não responde ou quando só ela tem o número."""
        consulta = {"tribunal": tribunal, "especie": especie, "numero": numero}
        r = self.pedir("precedente", consulta) if numero <= _MAX_NUMERO else {"situacao": "desligada", "itens": []}
        aqui = tabelas.precedente(**consulta)
        if aqui and _CERTEZA[aqui["situacao"]] > _CERTEZA[r["situacao"]] and (aqui["situacao"] == "encontrado" or r["situacao"] in ("desligada", "falha")):
            self.fontes.setdefault(aqui["origem"]["nome"], "ok")
            return aqui
        return self._com_o_texto(r, aqui) if r["situacao"] == "encontrado" and aqui and aqui["situacao"] == "encontrado" else r

    @staticmethod
    def _com_o_texto(r: dict, aqui: dict) -> dict:
        """A resposta do banco que veio sem o texto, completada com o da cópia. A situação é a do banco, e a tese antiga não volta para o tema que caiu."""
        x, copia = r["itens"][0], aqui["itens"][0]
        faltam = {k: copia[k] for k in ("texto", "questao", "tese") if not _texto(x, k) and _texto(copia, k) and not (k == "tese" and _texto(x, "efeito"))}
        if not faltam:
            return r
        nota = f"{_texto(x, 'nota')} O texto é o da cópia de {_dia(aqui['origem']['em'])} que vem no programa, porque o banco respondeu sem ele.".strip()
        return r | {"itens": [x | faltam | {"nota": nota}]}

    def _cortado(self, c: Citacao) -> None:
        _uma_vez(c, "texto_cortado", "O texto da fonte veio cortado, e o citado não pôde ser comparado por inteiro.", "nao_conferida")

    def texto_da_lei(self, c: Citacao, urn: str, lidos: list[tuple[dict, dict]]) -> None:
        """Compara cada texto citado com os dispositivos da citação (`lidos`), depois com eles e o que os contém, e por fim com o artigo inteiro: o que
        só está em outra parte do artigo não é o texto do dispositivo citado. O da publicação original confirma, mas não desmente."""
        if not lidos:
            return
        proprios = [_linhas(_texto(item, "texto")) for _, item in lidos]
        caminhos = [tuple(_parte(x).replace("§u", "§1").split(",")) if _parte(x) else () for x, _ in lidos]
        artigo: tuple[_Linha, ...] | None = None
        for escrito in _citados(c):
            citado = escrito
            for _, item in lidos:
                if item.get("renumerado"):
                    citado = re.sub(r"(?i)par[áa]grafo [úu]nico", item["renumerado"], citado)
            resultados = [(*comparar(citado, o), o) for o in proprios]
            cortado = False
            if not any(r == "igual" for r, *_ in resultados):
                if artigo is None:
                    artigo, veio_cortado = self._artigo_inteiro(c, urn, lidos[0][0])
                    dele = [any(li.caminho[:len(p)] == p for p in caminhos) for li in artigo]
                    contem = [any(_contem(li.caminho, p) for p in caminhos) for li in artigo]
                    fora = tuple(li for li, d in zip(artigo, dele) if not d)
                    cadeia = tuple(li for li, d, k in zip(artigo, dele, contem) if d or k)
                    pais = {p[:n] for p in caminhos for n in range(len(p))}
                    # Com o dispositivo e o que o contém inteiros, não importa que o resto do artigo tenha vindo cortado.
                    falta = veio_cortado and not pais <= {li.caminho for li in artigo[:-1]} or any(
                        veio_cortado and _texto(item, "texto").endswith("…") for _, item in lidos)
                resultados += [(*comparar(citado, o), o) for o in (cadeia, artigo)]
                # Quase igual ao próprio dispositivo, e ele veio inteiro: a diferença é do documento.
                cortado = falta and not any(r == "parecido" and not _texto(item, "texto").endswith("…") for (r, *_), (_, item) in zip(resultados, lidos))
                if resultados[-1][0] == "igual" != resultados[-2][0] and comparar(citado, fora)[0] == "igual":
                    achada = next((li for li in fora if li.caminho and comparar(citado, (li,))[0] == "igual"), None)
                    lugar = achada.caminho if achada else ()
                    if lugar and any(li.caminho == lugar[:1] and li.escritas[0].lower().startswith("par") for li in artigo):
                        lugar = ("§u", *lugar[1:])
                    self._textos.append(_Comparado(c, escrito, citado, "outro", (), f" Está n{_lugar(lugar, achada.formas[0] == 'pena')}." if achada else ""))
                    continue
            resultado, _, oficial = max(resultados, key=lambda x: (x[0] == "igual", x[1]))
            if resultado in ("parecido", "diferente") and any(item.get("original") is True for _, item in lidos):
                _uma_vez(c, "texto_original", "O texto citado não é igual ao da publicação original, e a fonte não tem o texto atualizado desta lei.",
                         "nao_conferida")
            elif resultado in ("parecido", "diferente") and cortado:
                self._cortado(c)
            else:
                self._textos.append(_Comparado(c, escrito, citado, resultado, oficial, "da lei"))

    def _artigo_inteiro(self, c: Citacao, urn: str, x: dict) -> tuple[tuple[_Linha, ...], bool]:
        """As linhas do artigo e se falta parte delas. A resposta sobre um artigo longo vem cortada; o texto que está no programa, não."""
        tipo, numero, campos = c.dados["tipo"], c.dados["numero"], {"artigo": x["artigo"], "letra": x["letra"], "paragrafo": "", "inciso": "", "alinea": ""}
        texto = next((_texto(i, "texto") for i in self._artigo(tipo, numero, urn, campos)["itens"]), "")
        if texto.endswith("…"):
            completo = tabelas.texto_do_artigo(tipo, numero, x["artigo"], x["letra"])
            texto = completo if completo.startswith(texto[:-1]) else texto
        return _linhas(texto), not texto or texto.endswith("…")

    def fechar_textos(self) -> None:
        """Um texto só, atribuído a duas citações ("arts. 505 e 507: …"), precisa estar em uma delas. O mesmo texto em outro lugar é outra atribuição: os
        de duas súmulas podem ter sido trocados."""
        achados = {(x.escrito, p) for x in self._textos if x.resultado == "igual" for p in x.citacao.lugares_do_citado.get(x.escrito, ())}
        for c, escrito, citado, resultado, oficial, onde in self._textos:
            lugares = c.lugares_do_citado.get(escrito)
            if resultado in ("igual", "curto") or lugares and all((escrito, p) in achados for p in lugares):
                continue
            varios = f"O texto que começa com “{' '.join(escrito.split()[:8])}…”" if c.dados.get("outros_citados") else ""
            if resultado == "outro":
                _uma_vez(c, "texto_de_outro_dispositivo", f"{varios or 'O texto citado'} é do mesmo artigo, mas não deste dispositivo.{onde}", "atencao")
            elif resultado == "parecido" and onde == "da fonte" and not c.oficial.get("ementa") and _nega_igual(citado, oficial):
                _uma_vez(c, "texto_fora_da_fonte", f"O processo foi achado, mas a fonte só mostra a tese do tema, e o texto citado não é igual a ela. "
                         f"{diferenca(citado, oficial)} Se for da ementa ou do voto, confira no inteiro teor.", "nao_conferida")
            elif resultado == "parecido":
                _uma_vez(c, "texto_diverge", f"{varios or 'O texto citado'} não é igual ao {onde}. {diferenca(citado, oficial)}", "atencao")
            elif onde == "da ementa":
                _uma_vez(c, "texto_fora_da_ementa", "O julgado foi achado, mas o texto citado não está na ementa. Confira no inteiro teor.", "nao_conferida")
            elif onde == "da fonte":
                _uma_vez(c, "texto_fora_da_fonte", "O processo foi achado, mas a fonte não traz o acórdão, e o texto citado não está no que ela mostra. "
                         "Confira no inteiro teor.", "nao_conferida")
            else:
                _uma_vez(c, "texto_diverge", f"{varios or 'O texto entre aspas'} não é o {onde}. Veja se o documento o atribui mesmo a esta citação.",
                         "atencao")

    def sumula(self, c: Citacao) -> None:
        d = c.dados
        serie, especie = ("SV", "SV") if d["vinculante"] else (d["tribunal"], "SUM")
        tabela = tabelas.FONTES.get(f"sumula:{serie}")             # o STJ e o TST publicam a lista deles; as outras vêm do banco do CNJ
        c.link = tabela["link"] if tabela else _PAGINAS_STF.get(serie) or (tabelas.pagina_do_tribunal(serie) if serie else "")
        if not d["numero"]:
            return c.observar("numero_zero", "A numeração das súmulas começa no 1.", "erro")
        if not serie:
            return self._candidatos(c, "O documento não diz com clareza de que tribunal é a súmula.")
        if not (tabela or pangea.tem(d["tribunal"], especie)):
            return c.observar("sem_fonte", f"O programa não tem a tabela de súmulas {do_tribunal(serie)}. Confira na página do tribunal.", "nao_conferida")
        nova = serie == "STJ" and d["numero"] > tabela["ultimo"]
        r = self.do_banco(d["tribunal"], especie, d["numero"]) if nova or not tabela else {}
        if not tabela or r and r["situacao"] in ("encontrado", "nao_encontrado"):
            return self._verbete_do_banco(c, r, "da súmula")
        self.tabela(c, f"sumula:{serie}")
        self._verbete(c, serie, tabela["ultimo"], "súmula")

    def _verbete_do_banco(self, c: Citacao, r: dict, onde: str) -> None:
        if r["situacao"] != "encontrado":
            return None if self._de_outro(c, r) else self._sem_julgado(c, r, "achada")
        x = r["itens"][0]
        self.da_fonte(c, r, x)
        if aviso := _AVISOS_VERBETE.get(_texto(x, "efeito")):
            c.observar(*aviso, "atencao")
        self.texto(c, [_texto(x, "texto")], onde)

    def _candidatos(self, c: Citacao, motivo: str, menos: str = "") -> bool:
        """Os tribunais que têm súmula ou tema com este número, com o texto de cada um, para quem lê escolher. Falso se nenhum tem."""
        n, perto, sumula = c.dados["numero"], c.dados.get("perto", ""), c.tipo == "sumula"
        if sumula:
            achados = {"STJ": tabelas.sumula("STJ", n), "TST": tabelas.sumula("TST", n), "STF": tabelas.sumula("STF", n), "STF, vinculante": tabelas.sumula("STF", n, True)}
        else:
            achados = {"STF": self._da_copia("STF", ["RG"], n), "STJ": tabelas.tema("STJ", n), "TST": self._da_copia("TST", ["IRR"], n),
                       "TNU": self._da_copia("TNU", ["PUIL"], n)}
        if perto and perto not in achados:
            achados[perto] = self._da_copia(perto, ["SUM"] if sumula else ["IRDR", "IAC"], n)
        candidatos = [{"tribunal": t, "texto": _curto(_texto(x, "texto") or _texto(x, "tese") or _texto(x, "questao")),
                       "situacao": x["situacao"] if sumula else _COMO_ESTA.get(_texto(x, "efeito") or pangea.efeito(x["situacao"]), "")}
                      for t, x in achados.items() if x and t != menos]
        c.oficial = {"candidatos": candidatos} if candidatos else {}
        nome = "súmula" if sumula else "tema"
        dica = next((f" O texto citado é o d{'a' if sumula else 'o'} {nome} {do_tribunal(t)}." for t, x in achados.items() if x and any(
            comparar(citado, _texto(x, k))[0] == "igual" for citado in _citados(c) for k in ("texto", "tese", "questao"))), "")
        nomes = ", ".join(x["tribunal"].replace("STF, vinculante", "STF (vinculante)") for x in candidatos)
        if candidatos or not menos:
            c.observar("tribunal_nao_indicado", motivo + (f" Há {nome} com este número em: {nomes}.{dica}" if nomes else ""), "nao_conferida")
        return bool(candidatos)

    @staticmethod
    def _da_copia(tribunal: str, especies: list[str], numero: int) -> dict | None:
        respostas = (tabelas.precedente(tribunal, e, numero) for e in especies)
        return next((r["itens"][0] for r in respostas if r and r["itens"]), None)

    def _de_outro(self, c: Citacao, r: dict) -> bool:
        """O número não apareceu na lista do tribunal que a frase menciona, conforme a resposta `r`, mas o documento pode falar da súmula ou do tema de
        outro. Falso se ele diz com todas as letras que é daquele, ou se nenhum outro tem o número."""
        if c.tipo not in ("sumula", "tema") or c.dados.get("dito"):
            return False
        t, sumula, nao_tem = c.dados["tribunal"], c.tipo == "sumula", r["situacao"] == "nao_encontrado"
        fala = f"O documento fala {do_tribunal(t)}, e "
        if c.dados.get("incidente"):
            if nao_tem:
                c.observar("tribunal_nao_indicado", fala + "a lista desse tribunal não tem este incidente. Veja se não é de outro tribunal.", "nao_conferida")
            return nao_tem
        if not nao_tem:
            return self._candidatos(c, f"{fala}não deu para conferir {'a súmula' if sumula else 'o tema'} desse tribunal. Confira na página dele.", menos=t)
        if achou := self._candidatos(c, f"{fala}a lista desse tribunal não tem {'esta súmula' if sumula else 'este tema'}.", menos=t):
            c.rotulo, c.link, c.fonte = c.rotulo.removesuffix(f" {do_tribunal(t)}"), "", {}
        return achou

    def orientacao(self, c: Citacao) -> None:
        d = c.dados
        if not d["numero"]:
            return c.observar("numero_zero", "A numeração das orientações começa no 1.", "erro")
        if d["tribunal"] != "TST":
            c.link = tabelas.pagina_do_tribunal(d["tribunal"])
            if d["secao"] == "PN" or not pangea.tem(d["tribunal"], "OJ"):
                nome = "precedentes normativos" if d["secao"] == "PN" else "orientações jurisprudenciais"
                return c.observar("sem_fonte", f"O programa não tem fonte para conferir {nome} {do_tribunal(d['tribunal'])}. Confira na página do tribunal.",
                                  "nao_conferida")
            return self._verbete_do_banco(c, self.do_banco(d["tribunal"], "OJ", d["numero"]), "da orientação")
        c.link = tabelas.FONTES["sumula:TST"]["link"]
        if not d["secao"]:
            return c.observar("secao_nao_indicada", "O documento não diz de que seção do TST é a orientação.", "nao_conferida")
        self.tabela(c, "sumula:TST")
        self._verbete(c, d["secao"], tabelas.ultimo(f"sumula:{d['secao']}"), "numeração")

    def _verbete(self, c: Citacao, serie: str, ultimo: int, nome: str) -> None:
        numero, em = c.dados["numero"], _dia(c.fonte["em"])
        x = tabelas.sumula(serie, numero)
        if not x and self._de_outro(c, {"situacao": "nao_encontrado"}):
            return None
        if not x:
            texto = f"O número não está na tabela conferida em {em}."
            if numero > ultimo:
                texto = f"O número {_milhar(numero)} está acima do último número conferido em {em}, que é o {_milhar(ultimo)}."
            return c.observar("acima_do_ultimo" if numero > ultimo else "fora_da_tabela", texto, "nao_encontrada")
        c.oficial = {k: x[k] for k in ("texto", "situacao", "nota") if x[k]}
        if x["situacao"] == "cancelada":
            c.observar("cancelada", "Foi cancelada pelo tribunal.", "atencao")
        elif cancelados := x.get("itens_cancelados"):
            if atingidos := [i for i in c.dados.get("itens") or cancelados if i in cancelados]:
                quais = ("O item " if len(atingidos) == 1 else "Os itens ") + _e(atingidos)
                c.observar("item_cancelado", f"{quais} {'foi cancelado' if len(atingidos) == 1
                    else 'foram cancelados'} pelo tribunal. O resto continua.", "atencao")
        elif x["situacao"] == "alterada":
            c.observar("alterada", "O tribunal mudou a redação. Confira se o documento usa a atual.", "atencao")
        if (antiga := x.get("anterior")) and any(comparar(t, antiga)[0] == "igual" != comparar(t, x["texto"])[0] for t in _citados(c)):
            return c.observar("redacao_anterior", "O texto citado é o da redação anterior, que o tribunal mudou.", "atencao")
        self.texto(c, [x["texto"]], "da súmula" if nome == "súmula" else "da orientação")

    def enunciado(self, c: Citacao) -> None:
        c.link = _LINKS_ATOS.get(c.dados["entidade"], "")
        c.observar("sem_fonte", "O programa não tem fonte para conferir enunciados.", "nao_conferida")

    def ato(self, c: Citacao) -> None:
        d, orgao = c.dados, c.dados["orgao"]
        c.link = _LINKS_ATOS.get(orgao, "") or tabelas.pagina_do_tribunal(orgao) or ("https://www.in.gov.br/consulta/" if orgao in atos.NO_DIARIO else "")
        if _ano_futuro(c, d["ano"]):
            return
        especie, quem = _quem_editou(d["especie"], orgao)
        if quem is None:
            return c.observar("estado_nao_indicado", "O documento não diz de que estado é esta norma.", "nao_conferida")
        if not d["numero"] or not atos.tem(especie, quem):
            return c.observar("sem_fonte", "O programa não tem fonte para conferir os atos deste órgão, nem leis de municípios.", "nao_conferida")
        r = self.pedir("ato", {"especie": especie, "orgao": quem, "numero": d["numero"], "ano": d["ano"]})
        if r["situacao"] != "encontrado":
            return self._sem_julgado(c, r) if r["situacao"] in ("nao_encontrado", "insuficiente") else self.sem_resposta(
                c, r, "As fontes na internet não foram consultadas. Confira na página do órgão.")
        x = r["itens"][0]
        self.da_fonte(c, r, x)
        if len(r["itens"]) > 1:
            nomes = "; ".join(_texto(i, "nome") for i in r["itens"])
            return c.observar("varios_atos", f"A fonte tem mais de um ato com este número e este ano. Veja qual é: {nomes}.", "nao_conferida")
        if tabelas.sem_acento(_texto(x, "situacao")).startswith(("revogad", "cancelad")):
            c.observar("revogado", "A fonte diz que este ato foi revogado.", "atencao")
        if d["dispositivos"]:
            c.observar("so_o_ato", "O ato foi achado. A fonte não mostra os artigos, e o dispositivo citado não foi conferido.", "nao_conferida")
        self.texto(c, [], "")

    def tema(self, c: Citacao) -> None:
        d, tribunal = c.dados, c.dados["tribunal"]
        c.link = tabelas.FONTES["tema:STJ"]["link"] if tribunal == "STJ" else _PAGINAS_STF["RG"] if tribunal == "STF" else tabelas.pagina_do_tribunal(tribunal)
        if not tribunal:
            motivo = f"O documento não diz com clareza de que tribunal é o {'incidente' if d['incidente'] else 'tema'}."
            return c.observar("tribunal_nao_indicado", motivo, "nao_conferida") if d["incidente"] else self._candidatos(c, motivo)
        if not d["numero"]:
            return c.observar("numero_zero", "A numeração dos temas começa no 1.", "erro")
        if tribunal != "STJ" or d["incidente"]:
            return self._tema_do_banco(c)
        r = self.pedir("tema_stj", {"numero": d["numero"]})
        x = r["itens"][0] if r["situacao"] == "encontrado" else tabelas.tema("STJ", d["numero"])
        if r["situacao"] == "encontrado":
            self.da_fonte(c, r, x)
        else:
            self.tabela(c, "tema:STJ")
        if not x:
            if self._de_outro(c, {"situacao": "nao_encontrado"}):
                return None
            if r["situacao"] == "nao_encontrado":
                self.da_fonte(c, r)
                return c.observar("nao_encontrado", f"Não foi achado. Procurado: {r['procurado']}.", "nao_encontrada")
            ultimo, em = tabelas.ultimo("tema:STJ"), _dia(tabelas.FONTES["tema:STJ"]["em"])
            return c.observar("acima_do_ultimo", f"O número está acima do último número conferido em {em}, que é o {_milhar(ultimo)}."
                if d["numero"] > ultimo else
                              f"O número não está na tabela conferida em {em}.", "nao_encontrada")
        c.oficial = _oficial(x)
        self._tese(c, x, pangea.efeito(_texto(x, "situacao")), "tema")

    def _tema_do_banco(self, c: Citacao) -> None:
        """O tema no banco do CNJ. Sem o documento dizer qual é o incidente, vale o que tem a tese citada ou, sem ela, o IRDR, o mais comum."""
        tribunal, numero, incidente = c.dados["tribunal"], c.dados["numero"], c.dados["incidente"]
        especies = [e for e in tabelas.listas_do_tema(tribunal, incidente) if pangea.tem(tribunal, e)]
        if not especies:
            return c.observar("sem_fonte", f"O programa não tem fonte para conferir os {incidente or 'temas'} {do_tribunal(tribunal)}. Confira na página do "
                "tribunal.", "nao_conferida")
        respostas = [self.do_banco(tribunal, e, numero) for e in especies]
        achados = [r for r in respostas if r["situacao"] == "encontrado"]
        if not achados:
            r = min(respostas, key=lambda r: _CERTEZA[r["situacao"]])
            if self._de_outro(c, r):
                return None
            if len(especies) > 1 and "origem" in r:
                onde = "no" if r["origem"]["internet"] else f"na cópia de {_dia(r['origem']['em'])} do"
                r = r | {"procurado": f"{' e '.join(f'{e} {_milhar(numero)}' for e in especies)} {do_tribunal(tribunal)}, {onde} Banco Nacional de Precedentes do CNJ"}
            return self._sem_julgado(c, r)
        citados = _citados(c)
        dito = next((r for r in achados if any(comparar(t, _texto(r["itens"][0], k))[0] == "igual" for t in citados for k in ("tese", "questao"))), None)
        r = dito or achados[0]
        x, outros = r["itens"][0], [o["itens"][0] for o in achados if o is not r]
        self.da_fonte(c, r, x)
        efeito = _texto(x, "efeito")
        if outros:                        # são no máximo dois: o IRDR e o IAC
            este, outro = (_texto(i, "nome").rpartition(" do ")[0] for i in (x, outros[0]))
            c.oficial["nota"] = f"O tribunal também tem o {outro}. {_texto(x, 'nota')}".strip()
            if efeito and not dito and not _texto(outros[0], "efeito"):
                c.observar("incidente_nao_indicado", f"O documento não diz se é o {este} ou o {outro}. Na fonte, só o {este} aparece como "
                           f"{_COMO_ESTA[efeito]}.", "nao_conferida")
                efeito = ""
        self._tese(c, x, efeito, "tema" if tribunal in tabelas.TEMAS and not incidente else "incidente", outros)

    def _tese(self, c: Citacao, x: dict, efeito: str, nome: str, outros: list[dict] = []) -> None:
        """Avisa do que mudou no tema e compara o texto citado com o dele e com o dos `outros` de mesmo número, que o documento não distingue."""
        textos = [t for i in (x, *outros) for k in ("tese", "questao") if (t := _texto(i, k))]
        if aviso := _AVISOS_TEMA.get(efeito):
            c.observar(aviso[0], aviso[1].format(nome), "atencao")
        if textos and not any(_texto(i, "tese") for i in (x, *outros)) and any(all(comparar(t, o)[0] != "igual" for o in textos) for t in _citados(c)):
            if _JULGADO.search(tabelas.sem_acento(_texto(x, "situacao"))):
                return c.observar("tese_nao_registrada", f"Este {nome} já foi julgado, mas a fonte não mostra o texto da tese, e o citado não foi comparado. "
                                  "Confira na página do tribunal.", "nao_conferida")
            return c.observar("sem_tese", "O documento cita um texto, mas a fonte ainda não mostra tese firmada neste tema.", "atencao")
        self.texto(c, textos, "da tese")

    def lei(self, d: dict) -> dict:
        if d["tipo"] in ("", "ADCT"):
            return {"situacao": "desligada", "itens": []}
        consulta = {"tipo": d["tipo"], "numero": d["numero"]}
        if d["ano"] or not d["ano_dito"]:
            return self.pedir("lei", consulta | ({"ano": d["ano"]} if d["ano"] else {}))
        # Não se sabe o século: a pergunta sai sem o ano, e entre as leis com esse número vale a que acaba nos algarismos escritos.
        r = self.pedir("lei", consulta)
        anos = {ano for x in r["itens"] if (ano := _numero(x.get("ano"))) and mesmo_ano(d["ano_dito"], ano)} if r["situacao"] == "insuficiente" else ()
        return self.pedir("lei", consulta | {"ano": anos.pop()}) if len(anos) == 1 else r

    def norma(self, c: Citacao) -> None:
        d = c.dados
        c.link = tabelas.FONTES["norma"]["link"]
        if not d["tipo"]:
            return c.observar("lei_nao_identificada", "O documento não diz o número da lei, e o nome usado pode ser de mais de uma.", "nao_conferida")
        conhecida, r = tabelas.norma(d["tipo"], d["numero"]), self.lei(d)
        lei = r["itens"][0] if r["itens"] and (r["situacao"] == "encontrado" or r["situacao"] == "nao_encontrado" and len(r["itens"]) == 1) else {}
        if lei:
            self.da_fonte(c, r, lei)
        elif conhecida and (conhecida["conferida"] or r["situacao"] != "nao_encontrado"):
            self.tabela(c, "norma")
            c.oficial = {k: conhecida[k] for k in ("nome", "ementa", "revogada_por") if conhecida[k]}
            if conhecida["data_conferida"]:
                c.link = f"https://normas.leg.br/?urn={conhecida['urn']}"
            if not conhecida["conferida"]:
                c.observar("lei_sem_confirmacao", "O número e o ano desta lei não foram conferidos em fonte oficial.", "nao_conferida")
        elif _ano_futuro(c, d["ano"]):
            return
        elif r["situacao"] in ("nao_encontrado", "insuficiente"):
            self.da_fonte(c, r)
            achou = r["situacao"] == "insuficiente"
            return c.observar("fonte_insuficiente" if achou else "nao_encontrado", f"{'A fonte não bastou para conferir' if achou
                else 'Não foi achada'}. Procurado: {r['procurado']}.",
                              "nao_conferida" if achou else "nao_encontrada")
        else:
            if r["situacao"] == "falha":
                self.sem_resposta(c, r, "")
            if (ultima := tabelas.ultima_lei(d["tipo"])) and d["numero"] > ultima["numero"]:
                return c.observar("acima_do_ultimo", f"{_FEDERAIS[d['tipo']]} iam até a nº {_milhar(ultima['numero'])}/{ultima['ano']} em "
                                  f"{_dia(tabelas.FONTES['norma']['em'])}, quando a tabela do programa foi conferida. Esta pode ser de um estado ou município, "
                                  "ou mais nova.", "nao_encontrada")
            if r["situacao"] != "falha":
                c.observar("sem_tabela", "Esta lei não está na tabela do programa, e as fontes na internet não foram consultadas.", "nao_conferida")
            return
        ano = lei.get("ano") if isinstance(lei.get("ano"), int) else conhecida["ano"] if conhecida and conhecida["conferida"] else None
        if ano and d["ano_dito"] and not mesmo_ano(d["ano_dito"], ano):
            c.observar("ano_diverge", f"O documento diz {d['ano_dito']}, mas a lei com este número é de {ano}.", "atencao")
        daqui = conhecida if conhecida and conhecida["ano"] == ano else {}
        por = _texto(lei, "revogada_por") or daqui.get("revogada_por", "")
        revogada = lei.get("revogada") is True or bool(por) or daqui.get("revogada", False)
        if revogada:
            c.observar("lei_revogada", "A lei foi revogada" + (f" pela {por}" if por.startswith(("Lei", "Medida")) else f" por {por}" if por
                else "") + ".", "atencao")
        urn = _texto(lei, "urn") or (conhecida["urn"] if conhecida and conhecida["data_conferida"] else "")
        lidos = [(x, item) for x in d["dispositivos"] if (item := self._dispositivo(c, conhecida, urn, x, revogada))]
        self.texto_da_lei(c, urn, lidos)

    def _artigo(self, tipo: str, numero: int, urn: str, campos: dict) -> dict:
        """A resposta da fonte na internet. Quando ela não vem, não acha ou não mostra o texto, vale o texto oficial que está no programa."""
        r = self.pedir("artigo", {"urn": urn, **campos}) if urn and tipo != "ADCT" else {"situacao": "desligada", "itens": []}
        sem_texto = r["situacao"] == "encontrado" and _sem_texto(r["itens"][0])
        if r["situacao"] == "encontrado" and not sem_texto or not (aqui := tabelas.artigo(tipo, numero, campos)):
            return r
        if _CERTEZA[aqui["situacao"]] > _CERTEZA[r["situacao"]] or sem_texto and aqui["situacao"] == "encontrado":
            self.fontes.setdefault(aqui["origem"]["nome"], "ok")
            return aqui
        if aqui["situacao"] == r["situacao"] == "nao_encontrado" and not (r.get("tambem_em") or r.get("artigo_existe") is True):
            r = aqui | {"ultimo_artigo": r.get("ultimo_artigo")}
        return r | {"ultimo_artigo": max(_numero(r.get("ultimo_artigo")), _numero(aqui["ultimo_artigo"]))}

    def _dispositivo(self, c: Citacao, conhecida: dict | None, urn: str, x: dict, revogada: bool) -> dict | None:
        """O item da fonte, quando ele traz texto que se possa comparar com o citado."""
        n, parte = int(x["artigo"]), _parte(x)
        nome = f"O art. {_milhar(n)}{'º' if n < 10 else ''}" + (f"-{x['letra']}" if x["letra"] else "")
        if "-" in x["letra"]:                              # "art. 359-M-A": nem a fonte nem as tabelas leem o artigo com duas letras
            return c.observar("artigo_sem_conferencia", f"{nome} não foi conferido: o programa não tem o texto deste artigo.", "nao_conferida")
        r = self._artigo(c.dados["tipo"], c.dados["numero"], urn, {k: x[k] for k in ("artigo", "letra", "paragrafo", "inciso", "alinea")})
        if r["situacao"] != "encontrado":
            return self._sem_dispositivo(c, conhecida, r, x, nome, parte)
        item = r["itens"][0]
        self.da_fonte(c, r)
        c.link = _https(item.get("link")) or c.link
        situacao, texto, inteiro = _texto(item, "situacao"), _texto(item, "texto"), f"{nome} ({_por_extenso(parte)})" if parte else nome
        if texto and "texto" not in c.oficial:
            c.oficial |= {k: v for k, v in (("texto", texto[:MAX_OFICIAL]), ("nota", _texto(item, "nota"))) if v}
        if situacao in _CAIU and not revogada:
            c.observar(situacao, f"{inteiro} {_CAIU[situacao]}.", "atencao")
        if _sem_texto(item):
            c.observar("sem_texto_na_fonte", f"{inteiro} está na lei, mas a fonte não mostra o texto deste dispositivo.", "nao_conferida")
        if _LUGAR.fullmatch(_texto(item, "renumerado")):
            antiga = self._antiga(c, conhecida, n)
            c.observar("renumerado", f"O parágrafo único do {nome[2:]} mudou de nome: hoje é o {item['renumerado']}." if item.get("mudou_de_nome") is True else
                f"{nome} não tem parágrafo único: começa no {item['renumerado']}. A citação pode ser da redação antiga ou de outra lei." + (
                    f" Se o documento trata da lei de {antiga['ano']}, falta dizer isso." if antiga else ""), "atencao")
        if r.get("norma_revogada") is True and not revogada and not conhecida and not any(o["codigo"] == "fontes_divergem" for o in c.observacoes):
            c.observar("fontes_divergem", "O normas.leg.br marca esta lei como revogada, e o Senado não. Confira na página oficial.", "nao_conferida")
        return None if _so_rotulo(texto) else item

    def _sem_dispositivo(self, c: Citacao, conhecida: dict | None, r: dict, x: dict, nome: str, parte: str) -> None:
        """O artigo não apareceu. Só é erro quando passa do último artigo de um texto lido até o fim, e nenhum outro dado desmente."""
        if r["situacao"] == "desligada":
            return c.observar("artigo_sem_conferencia", f"{nome} não foi conferido: o programa não tem o texto desta lei.", "nao_conferida")
        if r["situacao"] == "falha":
            return self.sem_resposta(c, r, "")
        if r["situacao"] == "insuficiente":
            return c.observar("artigo_sem_conferencia", f"{nome} não pôde ser conferido. Procurado: {r['procurado']}.", "nao_conferida")
        self.da_fonte(c, r)
        lugares = [v for v in r.get("tambem_em") or [] if isinstance(v, str) and _LUGAR.fullmatch(v)][:9]
        # "inciso IV do art. 489, § 1º": o inciso não está no caput, mas está no parágrafo que o documento diz.
        ditos = {_por_extenso(_parte(d | {"inciso": "", "alinea": ""})) for d in c.dados["dispositivos"] if d["paragrafo"]}
        if not x["paragrafo"] and ditos & {re.sub("º(?=-)", "", v) for v in lugares}:
            return None
        if lugares:
            pedido = f"a alínea {x['alinea']}" + (f" do inciso {x['inciso']}" if x["inciso"] else "") if x["alinea"] else f"o inciso {x['inciso']}"
            aqui = "caput" if not x["paragrafo"] else _por_extenso(parte.split(",")[0])
            return c.observar("dispositivo_em_outro_lugar", f"No {nome[2:]}, {pedido} não está no {aqui}. Está {_e([f'no {v}' for v in lugares])}.", "atencao")
        artigo, ultimo = int(x["artigo"]), _numero(r.get("ultimo_artigo"))
        limite = max(ultimo, conhecida["ultimo_artigo"] or 0 if conhecida else 0)
        antiga = self._antiga(c, conhecida, artigo)
        if ultimo and artigo > limite and not antiga:
            return c.observar("artigo_alem_do_ultimo", f"{nome} não pode existir nesta lei: o último artigo é o {_milhar(limite)}.", "erro")
        texto = f"{nome} está na lei, mas sem este dispositivo: {_por_extenso(parte)}." if r.get("artigo_existe") is True and parte \
            else f"{nome} não foi achado. Procurado: {r['procurado']}."
        c.observar("dispositivo_nao_encontrado", texto + (f" Se o documento trata da lei de {antiga['ano']}, falta dizer isso." if antiga else ""),
                   "nao_encontrada")

    def _antiga(self, c: Citacao, conhecida: dict | None, artigo: int) -> dict | None:
        """"CPC" sem ano, num processo antigo, pode ser o de 1973, se ele tem o artigo."""
        if not conhecida or c.dados["ano_escrito"]:
            return None
        return next((v for v in tabelas.homonimas(conhecida) if v["ano"] < conhecida["ano"] and (v["ultimo_artigo"] or 0) >= artigo), None)

    def precedente(self, c: Citacao) -> None:
        d = c.dados
        c.link = tabelas.pagina_do_tribunal(d["tribunal"])
        if not d["tribunal"]:
            return c.observar("tribunal_nao_indicado", "O documento não diz de que tribunal é o julgado.", "nao_conferida")
        if d["tribunal"] == "STF" and self._acordao_do_stf(c):
            return None
        if d["tribunal"] != "STJ":
            return c.observar("sem_fonte", f"O programa não tem fonte para conferir julgados {do_tribunal(d['tribunal'])} por este número. "
                              "Confira na página do tribunal.", "nao_conferida")
        r = self.pedir("acordao_stj", {"classe": c.chave.split(":")[2], "numero": d["numero"], **{k: d[k] for k in ("uf", "orgao", "julgado_em",
            "publicado_em")}})
        if r["situacao"] == "encontrado":
            return self._julgado(c, r, r["itens"])
        self._sem_julgado(c, r)

    def _acordao_do_stf(self, c: Citacao) -> bool:
        """O julgado na pesquisa do STF e, se ela não responde ou não o tem, no banco do CNJ. Falso se nenhum dos dois serve para esta citação. O número de um
        habeas corpus ou de uma reclamação pode ser o do próprio cliente: só sai com a opção marcada, como o dos processos. O das ações de controle
        concentrado e o dos paradigmas de tema são públicos."""
        d = c.dados
        if d["classe"].upper() not in stf.CLASSES or d["numero"] > stf.MAXIMO:
            return self._do_stf(c)
        if self.consultar and not (self.com_processos or d["classe"] in pangea.ACOES or tabelas.tema_do_processo(d["classe"], d["numero"])):
            c.observar("processo_nao_procurado", "O julgado não foi procurado no STF, porque o número pode ser o de uma causa do escritório. Para procurar, marque a "
                       "consulta dos números de processo.", "nao_conferida")
            return True
        r = self.pedir("acordao_stf", {"classe": d["classe"], "numero": d["numero"], "julgado_em": d["julgado_em"], "publicado_em": d["publicado_em"]})
        if r["situacao"] != "encontrado":
            if not self._do_stf(c):
                self._sem_julgado(c, r)
            return True
        pedidos = {s.upper() for s in d["sufixos"]}
        itens = [x for x in r["itens"] if pedidos <= set(re.findall(r"[A-Z]+", _texto(x, "incidente").upper()))]
        if not itens:
            self.da_fonte(c, r, r["itens"][0])
            c.observar("so_o_principal", "O processo foi achado, mas a fonte não mostra o incidente citado (embargos, agravo, cautelar ou questão de ordem).", "nao_conferida")
            return True
        tema = tabelas.tema_do_processo(d["classe"], d["numero"]) if not pedidos else None
        do_tema = (self.do_banco("STF", "RG", tema)["itens"] or [{}])[0] if tema else {}
        self._julgado(c, r, itens, [_texto(do_tema, "tese"), _texto(do_tema, "questao")])
        if tema:
            c.oficial["nota"] = f"É o processo paradigma do Tema {_milhar(tema)} da repercussão geral."
            if aviso := _AVISOS_TEMA.get(_texto(do_tema, "efeito")):
                c.observar(aviso[0], aviso[1].format("tema"), "atencao")
        return True

    def _do_stf(self, c: Citacao) -> bool:
        """Do STF, o banco do CNJ tem o recurso em que cada tema foi julgado e as ações do controle concentrado. Falso se a citação é de outra classe."""
        d = c.dados
        tema = tabelas.tema_do_processo(d["classe"], d["numero"])
        if not (tema or d["classe"] in pangea.ACOES):
            return False
        r = self.do_banco("STF", "RG", tema) if tema else self.do_banco("STF", d["classe"], d["numero"])
        if r["situacao"] != "encontrado":
            self._sem_julgado(c, r)
            return True
        x = r["itens"][0]
        self.da_fonte(c, r, x)
        do_tema = f"o processo paradigma do Tema {_milhar(tema)} da repercussão geral" if tema else ""
        if tema and (paradigma := _texto(x, "processo")) and re.sub(r"\D", "", paradigma) != str(d["numero"]):
            c.observar("outro_paradigma", f"O programa tinha este recurso como {do_tema}. A fonte agora mostra outro, o {paradigma}.", "nao_conferida")
            return True
        achado = f"É {do_tema}." if tema else "A ação foi achada."
        if d["sufixos"]:
            c.observar("so_o_principal", f"Só o processo principal foi achado. {achado + ' ' if tema else ''}A fonte não mostra embargos, agravos, "
                       "cautelares nem questões de ordem.", "nao_conferida")
        elif faltam := d["relator"] or d["orgao"] or d["uf"] or d["julgado_em"] or d["publicado_em"]:
            achado += " A fonte não mostra relator, órgão, estado nem datas, e por isso eles não foram comparados."
        if not d["sufixos"] and (tema or faltam):
            c.observar("so_o_processo", achado, "confere")
        if tema and (aviso := _AVISOS_TEMA.get(_texto(x, "efeito"))):
            c.observar(aviso[0], aviso[1].format("tema"), "atencao")
        self.texto(c, [_texto(x, "tese"), _texto(x, "ementa"), _texto(x, "questao")], "da fonte")
        return True

    def processo(self, c: Citacao) -> None:
        d, numero = c.dados, c.dados["numero"]
        tribunal = tabelas.tribunal_cnj(numero)
        superior = "TST" if re.match(r"(?i)(?:e-|ed-|ag-)*(?:rr|airr|arr|rrag)(?!\w)|recurso de revista",
            d["classe"]) else "TSE" if re.match(r"(?i)a?respel", d["classe"]) else ""
        c.link = tabelas.pagina_do_tribunal(superior) or (tribunal["link"] if tribunal else "https://www.cnj.jus.br/")
        if tribunal and not (numero.endswith(".0000") or _RECURSO.match(d["classe"]) or d["segundo_grau"] or d["relator"] or "Câmara" in d["orgao"]
                             or d["orgao"] == "Órgão Especial"):
            c.link = tabelas.PRIMEIRO_GRAU.get(tribunal["tribunal"], c.link)
        incerta = bool(d["leitura_provavel"]) or bool(c.onde) and all(x.camada == "ocr" for x in c.onde)
        certo = tabelas.digito_cnj(numero) == numero[8:10]
        if not (certo and tribunal):
            if incerta:
                return c.observar("leitura_incerta", "O número lido não fecha a conta do dígito verificador. O texto veio de imagem ou tem letra no "
                                  "lugar de número: compare com o original.", "atencao")
            if certo:
                return c.observar("tribunal_do_numero", f"O trecho {numero[16:20]} do número não corresponde a nenhum tribunal na numeração do CNJ.", "erro")
            provavel = _um_algarismo(numero)
            return c.observar("digito_errado", "O dígito verificador não fecha com o resto do número." +
                              (f" Trocando um só algarismo, dos que o OCR confunde, o número seria {provavel}." if provavel else ""), "erro")
        if _ano_futuro(c, ano := int(numero[11:15])):
            return
        if ano < 1900:
            c.observar("ano_antigo", f"Pelo número, o processo é de {ano}. Confira no original.", "atencao")
        if not self.com_processos:
            return c.observar("processo_nao_procurado", "O dígito verificador está certo. O processo não foi procurado no tribunal.", "nao_conferida")
        r = self.pedir("processo", {"numero": numero})
        if r["situacao"] == "encontrado":
            julgados = [x for x in r["itens"] if _texto(x, "relator") or _texto(x, "ementa")]
            if julgados and r.get("diario") is not True:
                return self._julgado(c, r, julgados)
            # Sem relator nem ementa, a fonte só mostrou um andamento: as datas são dele, não do julgamento citado. O diário mostra a ementa do acórdão que
            # publicou, que pode não ser o citado: só o texto é comparado.
            self.da_fonte(c, r, self._mais_parecido(c, julgados) or r["itens"][0])
            self.texto(c, [_texto(x, "ementa") for x in julgados], "da ementa") if julgados else None
            if d["relator"] or d["orgao"] or d["julgado_em"] or d["publicado_em"]:
                c.observar("so_o_processo", "O processo foi achado. A fonte não mostra o julgamento, e por isso relator, órgão e datas não foram comparados.", "confere")
            return None
        self._sem_julgado(c, r)

    @staticmethod
    def _mais_parecido(c: Citacao, itens: list[dict]) -> dict | None:
        """O julgado cuja ementa mais se parece com o texto citado, ou o primeiro, quando o documento não transcreve nada."""
        def nota(x: dict) -> tuple[bool, float]:
            return max(((r == "igual", n) for r, n in (comparar(t, _texto(x, "ementa")) for t in _citados(c))), default=(False, 0.0))
        return max(itens, key=nota, default=None)

    def _sem_julgado(self, c: Citacao, r: dict, achado: str = "achado") -> None:
        if r["situacao"] in ("nao_encontrado", "insuficiente"):
            self.da_fonte(c, r)
            achou = r["situacao"] == "insuficiente"
            dica = "" if r["origem"]["nome"] != pangea.NOME else " Confira na página do tribunal." if achou else \
                " Se for mais recente que a lista, confira na página do tribunal."
            return c.observar("fonte_insuficiente" if achou else "nao_encontrado", f"{'A fonte não bastou para conferir' if achou
                else f'Não foi {achado}'}. Procurado: {r['procurado']}.{dica}",
                              "nao_conferida" if achou else "nao_encontrada")
        self.sem_resposta(c, r, "As fontes na internet não foram consultadas. Confira na página do tribunal.")

    def _julgado(self, c: Citacao, r: dict, itens: list[dict], outros: list[str] = []) -> None:  # noqa: B006
        """Compara com o julgado da fonte que menos diverge: o mesmo processo costuma ter vários. `outros` são textos oficiais além das ementas. Quando
        parte das fontes não respondeu, a divergência não vira alerta: o julgado citado pode estar na que ficou muda."""
        divergencias, item = min(((_divergencias(c.dados, x), x) for x in itens), key=lambda par: len(par[0]))
        self.da_fonte(c, r, item)
        parcial = r.get("parcial") is True
        for codigo, texto in divergencias:
            c.observar(codigo, texto, "nao_conferida" if parcial else "atencao")
        if divergencias and parcial:
            c.observar("fonte_parcial", "Uma das pesquisas deste tribunal não respondeu, e o julgado citado pode estar nela. Confira na página do tribunal.", "nao_conferida")
        self.texto(c, [*(_texto(x, "ementa") for x in itens), *outros], "da ementa")


def _quem_editou(especie: str, orgao: str) -> tuple[str, str | None]:
    """A espécie e o órgão como a fonte de atos os conhece: "lei estadual", "São Paulo" → "lei", "SP". O estado é None quando o documento não o diz."""
    base = especie.removesuffix(" estadual").removesuffix(" distrital")
    if base == especie:
        return especie, orgao
    return base, "DF" if especie.endswith(" distrital") else _UF_DO_ESTADO.get(tabelas.sem_acento(orgao))


def _nega_igual(citado: str, oficial: tuple[_Linha, ...]) -> bool:
    """O trecho citado e o da fonte que mais se parece com ele negam o mesmo número de vezes? Um "não" a menos muda o sentido, venha de onde vier."""
    c, o = [p for p, _ in _palavras(citado)], [p for p, _ in _parecidas([p for p, _ in _palavras(citado)], oficial)]
    ini, fim = _janela(c, o)
    return sum(p in _NEGAM for p in c) == sum(p in _NEGAM for p in o[ini:fim])


def _curto(texto: str) -> str:
    return texto if len(texto) <= MAX_CANDIDATO else texto[:MAX_CANDIDATO].rpartition(" ")[0] + "…"


def _citados(c: Citacao) -> list[str]:
    return [t for t in (c.citado, *c.dados.get("outros_citados", [])) if t]


def _ano_futuro(c: Citacao, ano: int | None) -> bool:
    if (futuro := bool(ano and ano > hoje().year)):
        c.observar("ano_futuro", f"Não pode existir com este ano: {ano} ainda não chegou.", "erro")
    return futuro


def _uma_vez(c: Citacao, codigo: str, texto: str, situacao: str) -> None:
    if not any(o["texto"] == texto for o in c.observacoes):
        c.observar(codigo, texto, situacao)


def _parte(x: dict) -> str:
    """O dispositivo dentro do artigo, no formato da chave: "§1,IV"."""
    return ",".join(filter(None, ("§u" if x["paragrafo"] == "unico" else f"§{x['paragrafo']}" if x["paragrafo"] else "", x["inciso"], x["alinea"])))


def _so_rotulo(texto: str) -> bool:
    return all(len(li.formas) <= li.rotulo for li in _linhas(texto))


def _sem_texto(item: dict) -> bool:
    return _texto(item, "situacao") not in _CAIU and _so_rotulo(_texto(item, "texto"))


_NOME_PARTE = {"§u": "parágrafo único"}


def _por_extenso(parte: str) -> str:
    return ", ".join(_NOME_PARTE.get(p) or (f"§ {p[1:]}" + ("º" if len(p) == 2 else "") if p[0] == "§" else f"alínea {p}" if p.islower()
        else f"inciso {p}") for p in parte.split(","))


def _contem(de_cima: tuple[str, ...], p: tuple[str, ...]) -> bool:
    """O dispositivo `p` está dentro de `de_cima`? A linha sem número que fecha o parágrafo ou o caput vale para os incisos dele: a pena, nos crimes.
    A do caput não é a do parágrafo, que costuma ter a sua."""
    if de_cima[-1:] == ("pena",):
        return p[:len(de_cima) - 1] == de_cima[:-1] and (len(de_cima) > 1 or not p[:1] or p[0][0] != "§")
    return p[:len(de_cima)] == de_cima


def _lugar(caminho: tuple[str, ...], pena: bool) -> str:
    """"o inciso VIII", "a pena do § 2º", "o final do caput", para vir depois de "Está n"."""
    if caminho[-1] == "pena":
        return f"{'a pena' if pena else 'o final'} do {_por_extenso(','.join(caminho[:-1])) if caminho[1:] else 'caput'}"
    return f"{'a' if caminho[0].islower() else 'o'} {_por_extenso(','.join(caminho))}"


_TITULOS = re.compile(r"\b(?:ministr[oa]|min|mina|desembargador[a]?|des|desa|juiz|juiza|relator[a]?|rel|dr|dra|sr|sra|exmo|exma|convocad[oa]|federal|"
    r"d[aeo]s?|e)\b")


def _mesma_pessoa(citada: str, oficial: str) -> bool:
    """O sobrenome basta: a citação abrevia, e a fonte põe título e código."""
    a, b = (re.findall(r"[a-z']+", _TITULOS.sub(" ", tabelas.sem_acento(x).replace(".", " "))) for x in (citada, oficial))
    if not a or not b:
        return True
    comuns = {p for p in a if p in b and len(p) > 1}
    return a[-1] in b or len(comuns) > 1 or set(b) <= set(a) or bool(get_close_matches(a[-1], b, 1, PARECIDO))


def _divergencias(d: dict, item: dict) -> list[tuple[str, str]]:
    """O que o documento diz e a fonte desmente. Campo vazio de um dos lados não é divergência."""
    saida = []
    relator, relatores = _texto(item, "relator"), [x for x in (d["relator"], d.get("relator_acordao", "")) if x]
    if relator and relatores and not any(_mesma_pessoa(x, relator) for x in relatores):
        saida.append(("relator_diverge", f"O documento diz que o relator é {relatores[0]}. Na fonte é {relator}."))
    orgao = nome_do_orgao(tabelas.sem_acento(_texto(item, "orgao")))
    pleno = {orgao, d["orgao"]} <= {"Plenário", "Tribunal Pleno", "Pleno"}          # o STF escreve de um jeito, e as petições, de outro
    if orgao and d["orgao"] and not pleno and not orgao.startswith(d["orgao"]) and not d["orgao"].startswith(orgao):
        saida.append(("orgao_diverge", f"O documento diz que o órgão é {d['orgao']}. Na fonte é {orgao}."))
    for campo, nome, folga in (("julgado_em", "julgamento", 0), ("publicado_em", "publicação", FOLGA_PUBLICACAO)):
        if (oficial := _texto(item, campo)) and d[campo] and _dias(oficial, d[campo]) > folga:
            saida.append((f"{campo}_diverge", f"O documento diz que a data de {nome} é {_dia(d[campo])}. Na fonte é {_dia(oficial)}."))
    if (uf := _texto(item, "uf")) and d.get("uf") and uf != d["uf"]:
        saida.append(("uf_diverge", f"O documento diz que o processo é de {d['uf']}. Na fonte é de {uf}."))
    return saida


def _dias(a: str, b: str) -> int:
    try:
        return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)
    except ValueError:
        return 0


_CONFUNDE = {"0": "8695", "1": "74", "2": "7", "3": "85", "4": "19", "5": "6380", "6": "850", "7": "12", "8": "03695", "9": "048"}


def _um_algarismo(numero: str) -> str:
    """O número certo, quando trocar um só dos algarismos que o OCR confunde resolve de um único jeito."""
    achados = set()
    for i, c in enumerate(numero):
        for outro in _CONFUNDE.get(c, ""):
            tentativa = numero[:i] + outro + numero[i + 1:]
            if tabelas.digito_cnj(tentativa) == tentativa[8:10] and tabelas.tribunal_cnj(tentativa) and tentativa[11:13] in ("19",
                "20") and int(tentativa[11:15]) <= hoje().year:
                achados.add(tentativa)
    return achados.pop() if len(achados) == 1 else ""


_SUPRIMIDO = re.compile(r"(?i)\((?:\.{2,}|…|omissis)\)|\[ *(?:\.{2,}|…|omissis)? *\]|…|\.{3,}")
# O que é de quem transcreveu, e não do texto transcrito.
_NOTA = re.compile(r"(?i) ?[(\[](?:sic|g\. ?n\.|(?:(?:os|sem|com|meus?|nossos?) )?(?:grif|destaqu|negrit|sublinh|[êe]nfase)[^()\[\]]{0,60}|"
    r"(?:reda[çc][ãa]o dada|inclu[íi]d[oa]|acrescid[oa]|acrescentad[oa]|renumerad[oa]|vide|vig[êe]ncia)(?! \w+ que)[^()\[\]]{0,90})[)\]]")
_ROTULO = re.compile(r"Art\.? ?\d[\d.]*[ºo°]?(?:-[A-Z]+)?|§ ?(?P<par>\d+)\.?[ºo°]?(?P<letra>-[A-Z]+)?(?!\w)|(?P<unico>Par[áa]grafo [úÚ]nico)|"
    r"(?P<inc>[IVXLC]+(?:-[A-Z]+)?)(?= ?[-–—])|(?P<ali>[a-z]{1,2})\)|(?P<item>\d+)[.)]")
_PALAVRA = re.compile(r"(?<=\d/)(?:19|20)(?P<ano>\d\d)(?!\w)|\d+(?:\.\d{3})+|§|\w+")         # "Lei 11.343/06" é a "Lei 11.343/2006"
_IGUAIS = {"artigo": "art", "artigos": "art", "arts": "art", "inc": "inciso", "§": "paragrafo", "paragrafos": "paragrafo", "incisos": "inciso", "n": ""}
_ARTIGOS = {"a", "o", "as", "os"}       # um a mais ou a menos não muda o texto, e as publicações oficiais diferem nisso
MAX_PALAVRAS = 6000


class _Linha(NamedTuple):
    """Uma linha do texto oficial: um dispositivo, com o caminho dele dentro do artigo ("§1", "IV"; o do caput é vazio)."""
    caminho: tuple[str, ...]
    rotulo: int                     # quantas palavras do começo são o nome do dispositivo
    formas: tuple[str, ...]         # como se comparam
    escritas: tuple[str, ...]       # como estão escritas


class _Comparado(NamedTuple):
    citacao: Citacao
    escrito: str                    # como está no documento
    citado: str                     # como foi comparado: "parágrafo único" pode ter virado "§ 1º"
    resultado: str
    oficial: tuple[_Linha, ...]
    onde: str


def _palavras(texto: str) -> list[tuple[str, str]]:
    """(forma de comparar, como está escrita). Acentos, pontuação e abreviações de lei não contam."""
    saida = []
    texto = re.sub("[\u00ad\ufeff]", "", texto)
    texto = re.sub(r"\[(\w{1,3})\](?=\w)", r"\1", _NOTA.sub("", texto))      # "[a] prova", "[p]ara": só acerta a letra
    for m in _PALAVRA.finditer(re.sub(r"(?i)\bn[.º°]{1,2} ?(?=\d)|(?<=\d)\.(?=[ºª°])", "", texto)):
        forma = m["ano"] or tabelas.sem_acento(m[0].replace(".", ""))
        forma = _IGUAIS.get(forma, forma) if not forma[0].isdigit() else re.sub(r"(?<=\d)[oa]$", "", forma)
        if forma:
            saida.append((forma, m[0]))
    return saida[:MAX_PALAVRAS]


@lru_cache(maxsize=64)
def _linhas(oficial: str) -> tuple[_Linha, ...]:
    saida, par, inc, ali = [], "", "", ""
    # As súmulas do TST trazem os itens numa linha só.
    for linha in re.split(r"\n|\s(?=[IVXLC]+ ?[-–] )", oficial):
        if not (palavras := _palavras(linha)):
            continue
        if not (m := _ROTULO.match(linha)):
            caminho = (par, "pena") if par else ("pena",) if saida else ()      # segue o caput ou o parágrafo: a pena, nos crimes
        elif m["par"] or m["unico"]:
            par, inc, ali = "§" + (f"{m['par']}{m['letra'] or ''}" if m["par"] else "1"), "", ""
            caminho = (par,)
        elif m["inc"]:
            inc, ali = m["inc"], ""
            caminho = (par, inc)
        elif m["ali"]:
            ali = m["ali"]
            caminho = (par, inc, ali)
        else:
            caminho = (par, inc, ali, m["item"]) if m["item"] else ()
        saida.append(_Linha(tuple(filter(None, caminho)), len(_palavras(m[0])) if m else 0, *zip(*palavras)))
    return tuple(saida)


def _fim(c: list[str], linhas: tuple[_Linha, ...], de: tuple[int, int], abre: bool = False) -> tuple[int, int] | None:
    """Onde acaba o trecho `c`, procurado de `de` (linha, palavra) em diante; None se não está lá. O trecho pode passar do fim de uma linha ao começo
    de outra que não seja a seguinte, sem marcar o que pulou ("…para: II - suprir omissão"), desde que o que contém a segunda contenha a primeira ou
    seja ela: do caput não se vai ao inciso de um parágrafo sem passar pelo parágrafo. O que `abre` uma frase não pode começar logo depois de "não"."""
    onde: dict[str, int] = {}
    for i, p in enumerate(c):
        onde[p] = onde.get(p, 0) | 1 << i
    lidas: dict[tuple[str, ...], int] = {}      # por dispositivo: um bit para cada quantidade de palavras de `c` já lida quando ele acaba
    anterior = 0
    for k in range(de[0], len(linhas)):
        caminho, rotulo, formas, _ = linhas[k]
        ini = de[1] if k == de[0] else 0
        partidas = [(j, 0) for j in range(ini, len(formas)) if formas[j] == c[0] and not (abre and j and formas[j - 1] == "nao")]
        if not ini:
            vindas = anterior | lidas.get(caminho[:-1], 0)
            for j in {0, rotulo} if rotulo < len(formas) else {0}:
                bits = vindas & onde.get(formas[j], 0)
                while bits:
                    partidas.append((j, bits.bit_length() - 1))
                    bits ^= 1 << partidas[-1][1]
        anterior = 0
        for j, p in partidas:
            n = min(len(formas) - j, len(c) - p)
            if formas[j] == c[p] and formas[j + n - 1] == c[p + n - 1] and formas[j:j + n] == tuple(c[p:p + n]):
                if p + n == len(c):
                    return k, j + n
                anterior |= 1 << p + n
        for n in range(len(caminho) + 1):
            lidas[caminho[:n]] = lidas.get(caminho[:n], 0) | anterior
    return None


def _em_ordem(pedacos: list[tuple[list[str], bool]], linhas: tuple[_Linha, ...]) -> bool:
    pos: tuple[int, int] | None = (0, 0)
    for q, abre in pedacos:
        if (pos := _fim(q, linhas, pos, abre)) is None:
            return False
    return True


def _abre(pedaco: list[tuple[str, str]]) -> bool:
    """Começa por maiúscula, como quem abre uma frase: "A concessão…", e não "concessão…", que pode continuar a do documento."""
    return pedaco[0][1][0].isupper()


def _pedacos(citado: str) -> list[list[tuple[str, str]]]:
    return [q for p in _SUPRIMIDO.split(citado) if (q := _palavras(p))]


def _parecidas(c: list[str], linhas: tuple[_Linha, ...]) -> list[tuple[str, str]]:
    """As palavras das linhas que o trecho `c` parece transcrever, sem o nome do dispositivo que ele não disse; de todas, se nenhuma parece."""
    pares, saida = set(zip(c, c[1:])), []
    for _, rotulo, formas, escritas in linhas:
        comuns = sum(par in pares for par in zip(formas, formas[1:]))
        if comuns and 2 * comuns >= min(len(formas) - 1, len(pares)) or len(formas) - rotulo == 1 and formas[-1] in c:      # "Art. 206. Prescreve:"
            ini = rotulo if 0 < rotulo < len(formas) and formas[rotulo - 1:rotulo + 1] not in pares else 0
            saida += zip(formas[ini:], escritas[ini:])
    return saida or [par for li in linhas for par in zip(li.formas, li.escritas)]


def comparar(citado: str, oficial: str | tuple[_Linha, ...]) -> tuple[str, float]:
    """"igual" quando tudo o que foi citado está no oficial, na ordem, com as supressões marcadas ou de um dispositivo inteiro; "parecido" quando muda
    pouca coisa, o que pode ser só um "não"; "curto" quando não há texto bastante de um dos lados."""
    linhas = _linhas(oficial) if isinstance(oficial, str) else oficial
    pedacos = [([p for p, _ in q], _abre(q)) for q in _pedacos(citado)]
    c = [p for q, _ in pedacos for p in q]
    if len(c) < MIN_PALAVRAS or not linhas:
        return "curto", 0.0
    if _em_ordem(pedacos, linhas) or _em_ordem([(q, abre) for p, abre in pedacos if (q := [x for x in p if x not in _ARTIGOS])], tuple(
            li._replace(formas=li.formas[:li.rotulo] + tuple(x for x in li.formas[li.rotulo:] if x not in _ARTIGOS)) for li in linhas)):
        return "igual", 1.0
    o = [p for p, _ in _parecidas(c, linhas)]
    ini, fim = _janela(c, o)
    semelhanca = round(2 * _em_comum(c, o[ini:fim]) / (len(c) + fim - ini), 3) if fim else 0.0
    return "parecido" if semelhanca >= PARECIDO else "diferente", semelhanca


def _janela(c: list[str], o: list[str]) -> tuple[int, int]:
    """O pedaço do oficial, pouco maior que o citado, com mais pares de palavras do citado."""
    pares = set(zip(c, c[1:]))
    soma = [0, *accumulate(par in pares for par in zip(o, o[1:]))]
    if not soma[-1]:
        return 0, 0
    tamanho = min(len(soma) - 1, len(c) + len(c) // 3 + 6)
    a = max(range(len(soma) - tamanho), key=lambda i: soma[i + tamanho] - soma[i])
    dentro = [i for i in range(a, a + tamanho) if soma[i + 1] > soma[i]]
    return dentro[0], dentro[-1] + 2


def _em_comum(a: list[str], b: list[str]) -> int:
    """Quantas palavras de `a` aparecem em `b` na mesma ordem (maior subsequência comum, com um bit por palavra)."""
    onde: dict[str, int] = {}
    for i, p in enumerate(a):
        onde[p] = onde.get(p, 0) | 1 << i
    cheio = livre = (1 << len(a)) - 1
    for p in b:
        usado = livre & onde.get(p, 0)
        livre = (livre + usado | livre - usado) & cheio
    return len(a) - livre.bit_count()


def diferenca(citado: str, oficial: str | tuple[_Linha, ...]) -> str:
    """A primeira diferença, em uma frase."""
    linhas, pos = _linhas(oficial) if isinstance(oficial, str) else oficial, (0, 0)
    for c in _pedacos(citado):
        formas = [p for p, _ in c]
        if not (fim := _fim(formas, linhas, pos, _abre(c))):
            sem_artigo = formas[1:] if formas[0] in _ARTIGOS else formas
            if _abre(c) and (_fim(formas, linhas, pos) or _fim(sem_artigo, linhas, pos)):
                return "O documento deixa de fora o “não” que vem logo antes deste trecho na fonte."
            break
        pos = fim
    o = _parecidas([p for p, _ in c], linhas[pos[0]:])
    ini, fim = _janela([p for p, _ in c], [p for p, _ in o])
    o = o[ini:fim]
    k = next((i for i, (x, y) in enumerate(zip(c, o)) if x[0] != y[0]), min(len(c), len(o)))
    formas_c, formas_o = [p for p, _ in c[k:k + 20]], [p for p, _ in o[k:k + 20]]
    # Onde os dois voltam a coincidir por três palavras, ou até o fim.
    volta = next(((i, soma - i) for soma in range(1, 25) for i in range(soma + 1) if formas_c[i:i + 3] == formas_o[soma - i:soma - i + 3] != []), (10, 10))
    no_documento, na_fonte = " ".join(p for _, p in c[k:k + volta[0]]), " ".join(p for _, p in o[k:k + volta[1]])
    if no_documento and na_fonte:
        return f"Onde a fonte diz “{na_fonte}”, o documento diz “{no_documento}”."
    if no_documento or na_fonte:
        return f"O documento acrescenta “{no_documento}”." if no_documento else f"O documento deixa de fora “{na_fonte}”."
    return "O documento junta partes que não estão juntas na fonte, sem marcar o que pulou."
