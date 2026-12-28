"""As fontes de leis (VER-01, ADR 92): os dados abertos do Senado dizem se a norma existe e se foi revogada; o normas.leg.br, do Congresso,
traz o texto de cada dispositivo.

O normas.leg.br responde de dois jeitos. As normas estruturadas vêm com cada artigo, parágrafo e inciso em um nó, com todas as versões;
das outras só vem o texto compilado pela Câmara, de onde os artigos são separados aqui. Lei que nunca mudou não tem compilação: vale a
publicação original, e a resposta diz isso. Nos três casos a norma vira a mesma lista de dispositivos, guardada por 30 dias. A fonte
atrasa: em 12/2026 o CPC de lá era de 04/2026 e não tinha o art. 1.035-A. Por isso toda resposta leva a data em que ela publicou o texto.
Uma norma lida pela metade nunca serve para dizer que um artigo não existe: a resposta é "insuficiente", e o último artigo só é informado
quando se viu a norma até o fim.
"""
from __future__ import annotations

import json
import re
import threading
from collections import Counter
from collections.abc import Iterable, Iterator
from html import unescape

from lxml import etree
from lxml import html as lh

from ..cabecalhos import hoje
from .guarda import Guarda
from .rede import ErroConsulta, Fonte, Rede, Regra, Resposta

SENADO = "https://legis.senado.leg.br/dadosabertos/legislacao/"
NORMAS = "https://normas.leg.br/api/public/"
ENDERECOS = {
    "legis.senado.leg.br": Regra((re.compile(r"/dadosabertos/legislacao/(?:lista|\d{1,12})"),), tentativas=3),      # a conexão às vezes deixa de abrir por uns 20 s
    "normas.leg.br": Regra((re.compile(r"/api/public/(?:normas|binario/[0-9a-f-]{36}/texto)"),), tentativas=3)}
_FONTE_LEI = {"nome": "Senado Federal, dados abertos", "link": "https://legis.senado.leg.br/dadosabertos/"}
_FONTE_ARTIGO = {"nome": "Normas.leg.br, Congresso Nacional", "link": "https://normas.leg.br/"}

DIAS = 30
MAX_NORMA = 16 * 1024 * 1024         # o Código Civil, com todas as versões, tem 5,3 MB
MAX_TEXTO = 8 * 1024 * 1024
MAX_NOS = 200_000
MAX_LETRAS = 3_000
MAX_LEIS = 10
ESPERA_S = 60.0
FORMATO = 2                          # muda quando a lista de dispositivos guardada muda de forma

_TIPOS = {"LEI": ("Lei", "lei"), "LCP": ("Lei Complementar", "lei.complementar"), "DEL": ("Decreto-Lei", "decreto.lei"), "DEC": ("Decreto", "decreto"),
          "MPV": ("Medida Provisória", "medida.provisoria"), "EMC": ("Emenda Constitucional", "emenda.constitucional"), "CON": ("Constituição", "constituicao")}
_URN = re.compile(r"urn:lex:br:federal:(?:" + "|".join(re.escape(u) for _, u in _TIPOS.values()) + r"):\d{4}-\d{2}-\d{2};\d{1,6}(?:-\d{1,3})?", re.A)
_ROMANO = r"(?=[IVXLC])C{0,3}(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})"
_CAMPOS = {"artigo": re.compile(r"[1-9]\d{0,3}", re.A), "letra": re.compile(r"[A-Z]{0,2}"), "paragrafo": re.compile(r"(?:unico|[1-9]\d{0,2}(?:-[A-Z]{1,2})?)?", re.A),
           "inciso": re.compile(rf"(?:{_ROMANO}(?:-[A-Z]{{1,2}})?)?"), "alinea": re.compile(r"[a-z]{0,2}")}
_pesado = threading.Lock()           # uma norma grande de cada vez: são dezenas de MB na memória enquanto é lida


# ------------------------------------------------------------------ pedido e resposta
def _invalido() -> ErroConsulta:
    return ErroConsulta("pedido_invalido", "a consulta não está no formato aceito")


def _fora_do_formato() -> ErroConsulta:
    return ErroConsulta("formato", "a fonte respondeu num formato que este programa não conhece")


def _inteiro(v: object, menor: int, maior: int) -> bool:
    return type(v) is int and menor <= v <= maior


def _validar_lei(c: dict) -> dict:
    tipo, numero, ano = c.get("tipo"), c.get("numero"), c.get("ano")
    if not set(c) <= {"tipo", "numero", "ano"} or not isinstance(tipo, str) or tipo not in _TIPOS or not (ano is None or _inteiro(ano, 1808, 2100)) \
            or not (_inteiro(numero, 1, 999_999) or (tipo == "CON" and numero is None and ano)):
        raise _invalido()
    return {"tipo": tipo, "numero": numero, "ano": ano}


def _validar_artigo(c: dict) -> dict:
    urn = c.get("urn")
    if not set(c) <= {"urn", *_CAMPOS} or not isinstance(urn, str) or not _URN.fullmatch(urn):
        raise _invalido()
    campos = {k: c.get(k, "") for k in _CAMPOS}
    if not all(isinstance(v, str) and _CAMPOS[k].fullmatch(v) for k, v in campos.items()):
        raise _invalido()
    return {"urn": urn, **campos}


def _responder(situacao: str, itens: list[dict], procurado: str, fonte: dict, em: str, **mais) -> dict:
    return {"situacao": situacao, "itens": itens, "procurado": procurado, "fonte": dict(fonte), "consultado_em": em, **mais}


def _hoje() -> str:
    return hoje().isoformat()


def _objeto(r: Resposta) -> dict:
    try:
        d = json.loads(r.dados)
    except (ValueError, RecursionError):
        raise _fora_do_formato() from None
    if not isinstance(d, dict):
        raise _fora_do_formato()
    return d


def _lista(v: object) -> list[dict]:
    """O que era XML vira objeto solto quando há um só, e texto vazio ou nada quando não há nenhum."""
    return [x for x in (v if isinstance(v, list) else [v]) if isinstance(x, dict)]


def _limpo(v: object) -> str:
    return re.sub(r" ([;,.:)])", r"\1", " ".join(unescape(re.sub(r"<[^<>]{0,1000}>", "", v)).split())) if isinstance(v, str) else ""


def _milhar(n: int) -> str:
    return f"{n:,}".replace(",", ".")


# ------------------------------------------------------------------ lei
def _data(texto: object) -> str:
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", str(texto or ""), re.A)
    return f"{m[3]}-{m[2]}-{m[1]}" if m else ""


def _documentos(d: dict, raiz: str) -> list[dict]:
    corpo = d.get(raiz)
    if not isinstance(corpo, dict) or "documentos" not in corpo:
        raise _fora_do_formato()
    docs = corpo["documentos"]
    return _lista(docs.get("documento")) if isinstance(docs, dict) else []


def _candidatas(rede: Rede, guarda: Guarda, c: dict) -> dict:
    """Todas as normas com este tipo e número, de qualquer ano: é o que permite dizer que o ano citado está errado."""
    chave = f"lei:{c['tipo']}:{c['numero'] or c['ano']}"
    if guardado := guarda.obter(chave):
        return guardado
    url = f"{SENADO}lista?tipo={c['tipo']}" + (f"&numero={c['numero']}" if c["numero"] else f"&ano={c['ano']}")
    itens = []
    docs = _documentos(_objeto(rede.pedir("GET", url, aceita="application/json", maximo=2 * 1024 * 1024)), "ListaDocumento")
    for doc in docs:
        veio = str(doc.get("numero") or "").replace(".", "").lstrip("0")
        if c["numero"] and veio and veio != str(c["numero"]):      # resposta de outra pergunta: o número pedido não se cola na norma que veio
            continue
        data, ident = _data(doc.get("dataassinatura")), str(doc.get("id", ""))
        if not data or not re.fullmatch(r"\d{1,12}", ident, re.A):
            raise _fora_do_formato()
        urn = f"urn:lex:br:federal:{_TIPOS[c['tipo']][1]}:{data};{c['numero'] or c['ano']}"
        itens.append({"id": ident, "tipo": c["tipo"], "numero": c["numero"] or "", "ano": int(data[:4]), "data": data,
                      "nome": _limpo(doc.get("normaNome"))[:200], "ementa": _limpo(doc.get("ementa"))[:MAX_LETRAS], "urn": urn})
    if docs and not itens:
        raise _fora_do_formato()
    guardado = {"em": _hoje(), "itens": itens}
    guarda.gravar(chave, guardado, DIAS if itens else 1)
    return guardado


def _revogacao(rede: Rede, guarda: Guarda, ident: str) -> dict:
    """O que só o detalhe da norma diz: se está revogada, por qual, e o endereço exato dela."""
    chave = f"norma:{ident}"
    if guardado := guarda.obter(chave):
        return guardado
    docs = _documentos(_objeto(rede.pedir("GET", SENADO + ident, aceita="application/json")), "DetalheDocumento")
    dados = docs[0].get("identificacao") if docs else None
    if not isinstance(dados, dict):
        raise _fora_do_formato()
    situacao, vides = dados.get("situacao"), docs[0].get("vides")
    por = next((_limpo(v.get("nomeNormaPosterior")) for v in _lista(vides.get("vide") if isinstance(vides, dict) else None)
                if re.search(r"revogação .{0,40}no todo", str(v.get("comentario")), re.I)), "") if situacao == "R" else ""
    m = _URN.search(str(dados.get("urlDocumento") or ""))
    # O Senado só marca a revogada; de um código que não se conhece não se tira nem uma coisa nem outra.
    guardado = {"em": _hoje(), "revogada": True if situacao == "R" else "" if situacao else False, "revogada_por": por[:200], "urn": m[0] if m else ""}
    guarda.gravar(chave, guardado, DIAS)
    return guardado


def _consultar_lei(rede: Rede, guarda: Guarda, c: dict) -> dict:
    achadas = _candidatas(rede, guarda, c)
    do_ano = [i for i in achadas["itens"] if c["ano"] in (None, i["ano"])]
    nome = _TIPOS[c["tipo"]][0] + (f" {_milhar(c['numero'])}" if c["numero"] else "") + (f" de {c['ano']}" if c["ano"] else "")
    procurado = f"{nome}, nos dados abertos do Senado Federal"
    if not do_ano or len(do_ano) > 1:
        itens = [_item_lei(i, {"revogada": "", "revogada_por": ""}) for i in (do_ano or achadas["itens"])[:MAX_LEIS]]
        if len(do_ano) > 1:
            return _responder("insuficiente", itens, f"{procurado}: há {len(do_ano)} normas com esse número, e falta a data para saber qual é", _FONTE_LEI, achadas["em"])
        return _responder("nao_encontrado", itens, procurado + (f": há {len(achadas['itens'])} com esse número, de outro ano" if itens else ""), _FONTE_LEI, achadas["em"])
    mais = _revogacao(rede, guarda, do_ano[0]["id"])
    return _responder("encontrado", [_item_lei(do_ano[0], mais)], procurado, _FONTE_LEI, mais["em"])


def _item_lei(i: dict, mais: dict) -> dict:
    urn = mais.get("urn") or i["urn"]
    return {k: i[k] for k in ("tipo", "numero", "ano", "data", "nome", "ementa")} | {
        "revogada": mais["revogada"], "revogada_por": mais["revogada_por"], "urn": urn, "link": f"https://normas.leg.br/?urn={urn}"}


# ------------------------------------------------------------------ dispositivos: [identificação, rótulo, texto, situação, nota]
# A identificação tem a forma da do normas.leg.br: art5_cpt_inc2_ali1 é a alínea a do inciso II do caput do art. 5º; art5-1 é o art. 5º-A;
# art5_par1_pena é a pena do § 1º. Mas o número é o de hoje, e o da fonte é o de nascença: quando os dois diferem, o endereço na fonte vai como
# sexto item, para o link.
# A situação é vazia, "revogado", "vetado", "inconstitucional" (por inteiro) ou "sem_eficacia" (caiu sem revogação expressa).
_NUMERO = r"\d+(?:-\d+)?"
_DISPOSITIVO = re.compile(rf"((?:[a-z][a-z0-9-]*_)*?)(art{_NUMERO}(?:_(?:cpt|pena|par1u|(?:par|inc|ali|ite){_NUMERO}))*)", re.A)
_VETO_DERRUBADO = re.compile(r"^veto\.rejeitado(?:\.\d+)?!")        # o ramo à parte onde vem o que o Congresso repôs
_ESTADO = re.compile(r"\(\s*(revogad|vetad|suprimid)|(revogad|vetad|suprimid)[oa]s?[\s.;:]*$", re.I)
_DECISAO = re.compile(r"inconstitucional|interpretação conforme|suspens", re.I)
_NOTAS = re.compile(r"\((?:[^()]|\([^()]*\))*\)")
_SOBRA = re.compile(r"(?:[\s.;:,–—-]|\b(?:e|ou)\b)*", re.I)              # o que pode sobrar de uma linha que só tem notas
_NOTA_DE_OUTRO = re.compile(r"\(\s*(?:vide\b|ver\b|[\"“]?caput)", re.I)     # manda ver outra norma, ou fala só da cabeça do parágrafo
# Não contam: a revogação que foi vetada e o Congresso manteve, e o veto de quando o dispositivo tinha outro número.
_NAO_E_VETO = re.compile(r"vetad[oa]s? pelo Presidente da República,? (?:e )?mantid[oa]s?|vetad[^()]*?transformad", re.I)
_FEITOS = re.compile(r"(?P<revivido>revigorad|restabelecid)|(?P<revogado>revogad)|(?P<vetado>vetad)|(?P<inconstitucional>inconstitucional|não recepcionad)"
                     r"|(?P<sem_eficacia>suprimid|não mantid|rejeitad|(?:eficácia|vigência) encerrad)", re.I)


def _estado(texto: str) -> str:
    m = _ESTADO.match(texto)
    return "" if not m else {"revogad": "revogado", "vetad": "vetado", "suprimid": "sem_eficacia"}[(m[1] or m[2]).lower()]


def _desfecho(linha: str) -> str | None:
    """A situação que as notas de uma linha sem texto dão: vale o último feito. None se elas não contam nenhum."""
    feitos = [m.lastgroup for nota in _NOTAS.findall(linha) if not _NOTA_DE_OUTRO.match(nota) for m in _FEITOS.finditer(_NAO_E_VETO.sub("", nota))]
    return None if not feitos else "" if feitos[-1] == "revivido" else feitos[-1]


def _versao(no: dict) -> tuple[str, str, str, str, str]:
    """(rótulo, texto, situação, nota, data) da redação que vale hoje; sem nenhuma em vigor, da última que valeu. O rótulo que falta nela é o da
    anterior."""
    def quando(x: dict) -> str:
        return str(x.get("legislationDate") or "")

    versoes, hoje = _lista(no.get("workExample")), _hoje()
    if not versoes:
        return "", "", "", "", ""
    valem = [v for v in versoes if "NotInForce" not in str(v.get("legislationLegalForce")) and quando(v) <= hoje]
    v = max(reversed(valem or versoes), key=quando)
    anteriores = sorted((x for x in reversed(versoes) if quando(x) <= quando(v)), key=quando, reverse=True)
    rotulo = next(filter(None, (_limpo(x.get("name")) for x in (v, *anteriores))), "")
    tipos, texto = {t.strip() for t in str(v.get("legislationType")).split(",")}, _limpo(v.get("text"))
    adicionais = v.get("additionalType") if isinstance(v.get("additionalType"), list) else [v.get("additionalType")]
    decisoes = list(dict.fromkeys(a.removesuffix(" de") for a in adicionais if isinstance(a, str) and _DECISAO.search(a)))
    nota = f"há decisão judicial sobre este dispositivo: {'; '.join(decisoes)}" if decisoes else \
        "norma posterior afastou ou suspendeu a aplicação deste dispositivo em parte dos casos" if "Applicability_Suppression_Version" in tipos else ""
    # A mesma versão pode trazer a revogação e a volta: vale a volta.
    estado = _estado(texto) or ("" if valem and "Reinsertion_Version" in tipos else "revogado" if "Repeal_Version" in tipos else
                                "sem_eficacia" if "Suppression_Version" in tipos else "" if valem else "revogado")
    return rotulo, texto, estado, nota[:400], quando(v)


def _da_estrutura(norma: dict) -> tuple[list[list[str]], bool]:
    """(dispositivos, se a norma foi vista até o fecho)."""
    corpos: dict[str, dict[str, tuple[tuple[bool, bool, str, bool], list[str]]]] = {}
    pilha, nos, fechada = [(x, "") for x in _lista(norma.get("hasPart"))[::-1]], 0, False
    while pilha:
        no, pai = pilha.pop()
        nos += 1
        if nos > MAX_NOS:
            raise ErroConsulta("formato", "a norma é maior que o limite")
        endereco = str(no.get("@id")).partition("!")[2]
        ident = _VETO_DERRUBADO.sub("", endereco.partition(",")[0])
        if pai:        # a fonte pendura no próprio artigo o que outra lei lhe acrescentou, com o número que tem nela
            ident = re.sub(rf"^.*_alt\d+_(?={pai.partition('_')[0]}_)", "", ident)
        fechada = fechada or ident in ("fecho", "assinaturas")
        m = _DISPOSITIVO.fullmatch(ident)
        if m and re.search(r"(?:^|_)(?:art|alt)\d", m[1], re.A):      # dentro de outro artigo: é a redação que esta norma dá a outra
            m = None
        novo = ""
        if m:
            rotulo, texto, estado, nota, data = _versao(no)
            acima, _, fim = m[2].rpartition("_")
            rotulo = rotulo or _rotulo(fim)
            # Quem mudou de número leva os filhos junto. Só depois da troca se vê quais nós disputam o mesmo lugar.
            acima = acima and (pai or acima)
            if fim == "pena":        # a fonte a pendura também no último inciso, mas ela é do crime todo
                acima = re.sub(r"_(?:inc|ali|ite).*", "", acima)
            novo = f"{acima}_{_pedaco(rotulo) or fim}" if acima else m[2]
        pilha += [(x, novo) for x in _lista(no.get("hasPart"))[::-1]]
        if not m:
            continue
        linhas = corpos.setdefault(m[1], {})
        antes = linhas.get(novo)
        # O mesmo número pode voltar com outro dispositivo, acrescentado depois que o primeiro caiu: vale o que está em vigor, ou o mais novo.
        # O que só mudou de lugar na fonte fica com a marca "(Reposicionado)" e nunca toma o lugar de um texto. No empate, o que o veto
        # derrubado repôs perde para a redação dada depois, que vem em nó próprio.
        peso = (texto != "(Reposicionado)", not estado, data, not _VETO_DERRUBADO.match(endereco))
        if antes is None or peso > antes[0]:
            linhas[novo] = (peso, [novo, rotulo, texto, estado, nota, *([endereco] if endereco != novo else [])])
    # A fonte põe no fim do artigo o que lhe foi acrescentado depois.
    return _maior_corpo([linha for _, (_, linha) in sorted(c.items(), key=lambda x: _ordem(x[0]))] for c in corpos.values()), fechada


def _ordem(ident: str) -> list[tuple[str, int, int]]:
    """O lugar do dispositivo na lei. A ordem alfabética dos nomes serve: "cpt" vem antes de "par", e "inc", de "pena"."""
    return [(nome, int(n or 0), int(letra or 0)) for nome, n, letra in re.findall(r"([a-z]+)(\d*)u?(?:-(\d+))?", ident, re.A)]


def _pedaco(rotulo: str) -> str:
    """O fim da identificação que o rótulo em vigor pede; vazio se o rótulo não é de parágrafo, inciso nem alínea."""
    if m := _PARAGRAFO.match(rotulo):
        return f"par{m[2]}{_sufixo(m[3])}" if m[2] else "par1u"
    if m := _INCISO.match(rotulo):
        return f"inc{_romano(m[2])}{_sufixo(m[3])}"
    return f"ali{_letra(m[2])}" if (m := _ALINEA.match(rotulo)) else ""


def _rotulo(pedaco: str) -> str:
    """O contrário: o rótulo que o fim da identificação pede; vazio para o caput e os itens."""
    (nome, n, letra), = _ordem(pedaco)
    sufixo = f"-{_letras(letra).upper()}" if letra else ""
    if nome in ("art", "par") and pedaco != "par1u":
        return f"{'Art.' if nome == 'art' else '§'} {_milhar(n)}{'º' if n < 10 else ''}{sufixo}" + ("." if n > 9 or letra else "")
    if nome == "inc":
        romano = ""
        for valor, sinal in ((100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
            romano, n = romano + sinal * (n // valor), n % valor
        return f"{romano}{sufixo} –"
    return f"{_letras(n)})" if nome == "ali" else {"par": "Parágrafo único.", "pena": "Pena –"}.get(nome, "")


def _numeros(linhas: Iterable[list[str]]) -> set[int]:
    return {int(re.match(r"art(\d+)", x[0], re.A)[1]) for x in linhas}


def _maior_corpo(corpos: Iterable[list[list[str]]]) -> list[list[str]]:
    """O decreto que aprova uma consolidação e o ato das disposições transitórias têm numeração própria: fica a norma principal."""
    return max(corpos, key=lambda c: len(_numeros(c)), default=[])


# ------------------------------------------------------------------ texto compilado pela Câmara
_BLOCOS = ("p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "div")
_ORDINAL = r"(?:\s?[º°ª]|o(?!\w))?"
_N = rf"(\d{{1,3}}(?:\.\d{{3}})+|\d{{1,4}}){_ORDINAL}"
_ARTIGO = re.compile(rf"((?:Art|ART)\.?\s*{_N}(?:-([A-Z]{{1,2}})(?![\w]))?\s*[.\-–:]?)(?=\s|\(|$)\s*", re.A)
_FAIXA = re.compile(rf"Arts?\.?\s*{_N}\.?\s*(?:a|e|ao)\s*(?:art\.?\s*)?{_N}\s*[.\-–:]?\s*(?=\()", re.A)
_PARAGRAFO = re.compile(rf"((?:§\s*(\d{{1,3}}){_ORDINAL}(?:-([A-Z]{{1,2}})(?!\w))?|(?:Parágrafo|§)\s+[úÚ]nico)\s*[.\-–:]?)\s*", re.A | re.I)
# "I. Os menores" é do Código Civil de 1916; "XII-A" fica sozinho quando a página só diz a lei que o acrescentou.
_INCISO = re.compile(rf"(({_ROMANO})(?:-([A-Z]{{1,2}}))?(?:\s*(?:\.\s?)?[-–—]|\.(?=\s?[^\W\d])|(?<=-[A-Z])$))\s*")
_ALINEA = re.compile(r"(([a-z]{1,2})\s?\))\s*")
_FECHO = re.compile(r"(?:Brasília|Rio de Janeiro|Sala das Sessões|Palácio|Congresso Nacional|Senado Federal)\b.{0,80}\b\d{4}\b", re.A)
_ASSINATURA = re.compile(r"(?!D[AEO]S? |CAP|T[IÍ]T|SE[CÇ]|LIVRO|PARTE|ANEXO|DISPOS)[A-ZÀ-Ú]+\.?(?: [A-ZÀ-Ú]+\.?){1,7}")
_LETRA_NO_NUMERO = re.compile(r"(?:(?<=Art\. )|(?<=§ ))l(?=[\dº])", re.A)          # "Art. l97", "§ lº": está assim no texto oficial
_ELE_NO_ROMANO = re.compile(r"^[IVX]*l[IVXl]*(?= ?[-–—])", re.A)          # "Ill - como empresário": eles no lugar de I
_LETRA_SOLTA = re.compile(r"^((?:(?:Art|ART)\.?|§) [\d.]+[º°]?)(?:- )?(?=[A-Z]{1,2}\.)", re.A)          # "Art. 17- A.", "§ 1ºA."
_COLADO = re.compile(r"^((?:Art|ART)\.? [\d.]+[º°]?(?:-[A-Z]{1,2})?\.)(?=[A-ZÀ-Ú])", re.A)          # "Art. 266.Na constância"
_OUTRO_ARTIGO = re.compile(r"(?:Art|ART)\.? ?\d", re.A)          # começo de artigo cujo número não se lê, como "Art. 359-M-A"
_SEM_SINAL = re.compile(r"(\d{1,3})[º°] (?=[A-ZÀ-Ú\"“])", re.A)          # "3º O disposto…", parágrafo que perdeu o "§"
_PENA = re.compile(r"Pena\w*\s?[-–—]")          # a pena do crime e a penalidade da infração de trânsito
_ACABA = re.compile(r"[.;:,](?: (?:e|ou))?$")          # sem isso, a linha é o título do artigo seguinte
_REDACAO = re.compile(r"redação dada p[^()]*?\bde (\d{1,2})/(\d{1,2})/(\d{4})", re.A | re.I)
_FECHA_ASPAS = re.compile(r"[\"”]\s*(?:\(NR\))?[.;]?$")
_NOTA = re.compile(r"acrescid|acréscimo|redação|alterad|renumerad|transformad|incluíd|primitiv|publicad|retificad|regulament|revigorad|declarad|suspens"
                   r"|em vigor|\bvide\b|\bver\b", re.I)


def _sem_notas(linha: str) -> tuple[str, str]:
    """(texto sem as notas de redação que a Câmara põe entre parênteses no fim, o que elas dizem de inconstitucionalidade ou suspensão)."""
    aviso = ""
    for _ in range(8):
        if not linha.endswith(")"):
            break
        fundo, i = 0, len(linha)
        while i:
            i -= 1
            fundo += (linha[i] == ")") - (linha[i] == "(")
            if not fundo:
                break
        nota = linha[i + 1:-1]
        if fundo or len(nota) > 600 or not _NOTA.search(nota) or _estado(linha[i:]):
            break
        if _DECISAO.search(nota):
            aviso = nota[:400]
        linha = linha[:i].rstrip()
    return linha, aviso


def _linhas_do_texto(pagina: bytes) -> list[tuple[str, bool]]:
    """(linha, é título), sem o que está riscado."""
    try:
        texto = pagina.decode("utf-8")
    except UnicodeDecodeError:
        texto = pagina.decode("cp1252", "replace")
    try:
        raiz = lh.document_fromstring(texto.replace("\0", "").encode("utf-8"), parser=lh.HTMLParser(encoding="utf-8", no_network=True))
    except (etree.ParserError, etree.XMLSyntaxError, ValueError, AssertionError):
        raise _fora_do_formato() from None
    for e in list(raiz.iter("strike", "s", "del", "script", "style")):
        if e.getparent() is not None:
            e.drop_tree()
    for e in raiz.iter("br"):
        e.tail = "\u2028" + (e.tail or "")
    linhas = []
    for e in raiz.iter(*_BLOCOS):
        if e.tag in ("td", "div", "li") and next(e.iterdescendants(*_BLOCOS), None) is not None:
            continue
        titulo = e.tag[0] == "h" or "center" in (e.get("align") or "") or re.search(r"text-align\s*:\s*center", e.get("style") or "") is not None
        for x in e.text_content().replace("\u00ad", "").split("\u2028"):        # o hífen invisível esconde a marca do inciso
            if x.strip():
                linha = _LETRA_SOLTA.sub(r"\1-", _LETRA_NO_NUMERO.sub("1", " ".join(x.split()).replace("Art.. ", "Art. ", 1), 1))
                linha = _COLADO.sub(r"\1 ", linha)
                linhas.append((_ELE_NO_ROMANO.sub(lambda m: m[0].replace("l", "I"), linha), titulo))
    return linhas


def _sem_aspas(linhas: list[tuple[str, bool]]) -> Iterator[tuple[str, bool]]:
    """Sem a redação que a norma dá a outras, que vem entre aspas. As que nunca fecham acabam no artigo que continua a numeração desta."""
    i, ultimo, fecham = 0, 0, True
    while i < len(linhas):
        linha = linhas[i][0]
        if linha[0] not in "\"“":
            if m := _ARTIGO.match(linha):
                ultimo = int(m[2].replace(".", ""))
            yield linhas[i]
            i += 1
            continue
        fim = next((j for j in range(i, len(linhas)) if _FECHA_ASPAS.search(_sem_notas(linhas[j][0])[0][1:])), None) if fecham else None
        if fim is None:
            fecham = False
            fim = next((j - 1 for j in range(i + 1, len(linhas)) if (m := _ARTIGO.match(linhas[j][0])) and int(m[2].replace(".", "")) == ultimo + 1),
                       len(linhas) - 1)
        i = fim + 1


def _paragrafos_no_lugar(linhas: Iterable[tuple[str, bool]]) -> Iterator[tuple[str, bool]]:
    """Dá linha própria ao parágrafo grudado no que vem antes, ou ao primeiro inciso grudado no parágrafo, e o sinal ao parágrafo que o
    perdeu, só quando o número é o que se espera."""
    proximo = 1
    for linha, titulo in linhas:
        if _ARTIGO.match(linha):
            proximo = 1
        elif m := _PARAGRAFO.match(linha):
            proximo = int(m[2] or 1) + 1
        elif (m := _SEM_SINAL.match(linha)) and int(m[1]) == proximo:
            linha, proximo = f"§ {linha}", proximo + 1
        while m := re.search(rf"(?<=[.:;]) (?=§ ?{proximo}{_ORDINAL}(?![\w-]) ?[.\-–]? ?[A-ZÀ-Ú\"“(])", linha, re.A):
            yield linha[:m.start()], titulo
            linha, proximo = linha[m.end():], proximo + 1
        if linha.startswith("§") and (m := re.search(r"(?<=:) (?=I ?[-–—] )(?!.*\bII ?[-–—])", linha)):
            yield linha[:m.start()], titulo
            linha = linha[m.end():]
        yield linha, titulo


def _do_texto(pagina: bytes) -> tuple[list[list[str]], bool]:
    """(dispositivos, se a norma foi vista até o fecho)."""
    linhas = [(*_sem_notas(x), titulo, x) for x, titulo in _paragrafos_no_lugar(_sem_aspas(_linhas_do_texto(pagina)))]
    marcas = [_marca(x) for x, *_ in linhas]
    faltam = Counter(n for m in marcas if m for n in range(m[0], m[1] + 1))
    corpos: list[tuple[dict[str, list[str]], list[bool]]] = []
    ultimo, artigo, base, atual, fechado, resto = (0, 0), "", "", None, True, 0
    datas: dict[tuple[int, str], tuple[int, ...]] = {}          # a da lei que deu a redação de cada dispositivo

    def por(ident: str, rotulo: str, texto: str, aviso: str, crua: str = "", estado: str = "") -> list[str]:
        dito = _desfecho(crua) if _SOBRA.fullmatch(_NOTAS.sub("", texto)) else None
        novo, corpo = [ident, rotulo, texto, estado or (_estado(texto) if dito is None else dito), aviso], corpos[-1][0]
        data = max((tuple(map(int, reversed(x))) for x in _REDACAO.findall(crua)), default=())
        outra = datas.get((len(corpos), ident), ())
        if ident not in corpo or not novo[3] and (corpo[ident][3] or outra and data > outra):
            corpo[ident], datas[len(corpos), ident] = novo, data
        elif not (corpo[ident][3] or novo[3] or data and data < outra) and texto.lower() not in corpo[ident][2].lower():
            # há número repetido por engano no texto oficial; e, sem as duas datas, não se sabe qual das redações vale
            corpo[ident][2] += f"\n{rotulo} {texto}"
        return corpo[ident]

    def dono(aqui: str, acima: str, anterior: str) -> str:
        """De quem é o inciso ou a alínea que vem depois de `aqui`. Se `aqui` não tem lista e a de `acima` parou no `anterior`, é de lá: "a) …: I …;
        II …; b) …"."""
        corpo = corpos[-1][0]
        return acima if f"{acima}_{anterior}" in corpo and not any(x.startswith(f"{aqui}_{anterior[:3]}") for x in corpo) else aqui

    for i, ((linha, aviso, titulo, crua), marca) in enumerate(zip(linhas, marcas), 1):
        if marca:
            de, ate, letra, rotulo, texto, estado = marca
            faltam.subtract(range(de, ate + 1))
            segue = (de, letra) > ultimo and (de <= ultimo[0] + 1 or not faltam[ultimo[0] + 1])
            if not segue and de == 1 and (fechado or not faltam[ultimo[0] + 1]):
                segue = True
                corpos.append(({}, [False]))
            elif segue and not corpos:
                corpos.append(({}, [False]))
            artigo, atual = "", None
            if not segue:                     # a redação de outra lei, sem aspas
                continue
            for n in range(de, ate + 1):
                artigo = f"art{n}" + (f"-{letra}" if letra else "")
                base = f"{artigo}_cpt"
                por(artigo, rotulo, "", "")
                atual = por(base, "", texto, aviso, crua, estado)
            ultimo, fechado, resto = (ate, letra), False, i
        elif _FECHO.match(linha) and corpos:
            corpos[-1][1][0], fechado, artigo, atual = True, True, "", None
        elif not artigo or _OUTRO_ARTIGO.match(linha):          # o que é do artigo que não se lê não entra no vizinho
            artigo, atual = "", None
        elif m := _PARAGRAFO.match(linha):
            base = f"{artigo}_par" + (f"{m[2]}{_sufixo(m[3])}" if m[2] else "1u")
            atual = por(base, m[1].strip(), linha[m.end():], aviso, crua)
        elif m := _INCISO.match(linha):
            base = dono(base.partition("_inc")[0], f"{artigo}_cpt", f"inc{_romano(m[2]) - (not m[3])}")
            atual = por(f"{base}_inc{_romano(m[2])}{_sufixo(m[3])}", m[1], linha[m.end():], aviso, crua)
            base = atual[0]
        elif m := _ALINEA.match(linha):
            base = dono(base, base.partition("_inc")[0], f"ali{_letra(m[2]) - 1}")
            atual = por(f"{base}_ali{_letra(m[2])}", m[1], linha[m.end():], aviso, crua)
        elif titulo and not _PENA.match(linha):           # só depois das marcas: há parágrafo que a página centralizou
            atual = None
        elif atual and (_PENA.match(linha) or _ACABA.search(linha)):
            atual[2] = f"{atual[2]}\n{linha}".strip()
    if corpos and any(_ASSINATURA.fullmatch(x) for x, *_ in linhas[resto:]):       # há lei sem lugar e data, só com quem assinou
        corpos[-1][1][0] = True
    escolhido = _maior_corpo(list(c.values()) for c, _ in corpos)
    return escolhido, any(fim[0] for c, fim in corpos if escolhido and next(iter(c.values()), None) is escolhido[0])


def _marca(linha: str) -> tuple[int, int, int, str, str, str] | None:
    """(do artigo, até o artigo, número da letra, rótulo, texto, situação) de uma linha que abre artigo."""
    if (m := _FAIXA.match(linha)) and (estado := _estado(linha[m.end():])):
        de, ate = (int(x.replace(".", "")) for x in m.groups())
        if de < ate <= de + 500:
            return de, ate, 0, "", linha, estado
    if m := _ARTIGO.match(linha):
        n = int(m[2].replace(".", ""))
        return n, n, _letra(m[3]) if m[3] else 0, m[1].strip(), linha[m.end():], ""
    return None


def _romano(texto: str) -> int:
    v = [{"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}[x] for x in texto]
    return sum(-a if a < b else a for a, b in zip(v, [*v[1:], 0]))


def _letra(texto: str) -> int:
    n = 0
    for x in texto.lower():
        n = n * 26 + ord(x) - 96
    return n


def _letras(n: int) -> str:
    return (chr(96 + (n - 1) // 26) if n > 26 else "") + chr(97 + (n - 1) % 26)


def _sufixo(letra: str | None) -> str:
    return f"-{_letra(letra)}" if letra else ""


# ------------------------------------------------------------------ artigo
def _norma(rede: Rede, guarda: Guarda, urn: str) -> dict | None:
    """A norma em dispositivos, ou None se a fonte não tem o texto dela em artigos. O decreto que promulga um tratado conta como sem texto:
    quem cita quer o artigo do tratado, e o que se separa ali são os do decreto."""
    chave = f"artigos:{FORMATO}:{urn}"
    if guardado := guarda.obter(chave):
        return guardado if guardado["linhas"] else None
    if not _pesado.acquire(timeout=ESPERA_S):
        raise ErroConsulta("ocupado", "há muitas consultas a esta fonte agora; tente de novo em alguns minutos")
    try:
        if guardado := guarda.obter(chave):        # quem esperou a vez costuma querer outro artigo da mesma norma
            return guardado if guardado["linhas"] else None
        d = _objeto(rede.pedir("GET", f"{NORMAS}normas?urn={urn}&tipo_documento=maior-detalhe", aceita="application/json", maximo=MAX_NORMA))
        if "@id" not in d and set(d) != {"urn"}:        # só a URN de volta é como ela diz que não tem a norma
            raise _fora_do_formato()
        veio = d.get("legislationIdentifier") or str(d.get("@id", "")).partition("?urn=")[2]
        if veio and veio != urn:
            raise _fora_do_formato()
        revogada, estruturada = "NotInForce" in str(d.get("legislationLegalForce")), True
        versao = m[0] if (m := re.match(r"\d{4}-\d{2}-\d{2}", str(d.get("sdDatePublished")), re.A)) else ""
        linhas, inteira = _da_estrutura(d)
        original, tratado = False, bool(re.match(r"\s*promulga\b", str(d.get("abstract")), re.I))
        if not linhas:
            textos = {x.get("version"): (m[1], str(x.get("datePublished"))) for x in _lista(d.get("encoding"))
                      if (m := re.search(r"/binario/([0-9a-f-]{36})/texto$", str(x.get("contentUrl"))))}
            del d
            escolhido, original = textos.get("Current") or textos.get("Original"), "Current" not in textos
            if escolhido and not tratado:
                pagina = rede.pedir("GET", f"{NORMAS}binario/{escolhido[0]}/texto", aceita="text/html", maximo=MAX_TEXTO).dados
                linhas, inteira = _do_texto(pagina)
                if not linhas and not (original and any(_FECHO.match(x) for x, _ in _linhas_do_texto(pagina))):      # há decreto sem artigo nenhum
                    raise _fora_do_formato()
            if not linhas:
                guarda.gravar(chave, {"linhas": []}, DIAS if escolhido else 1)
                return None
            estruturada = False
            if original:
                versao = m[0] if (m := re.match(r"\d{4}-\d{2}-\d{2}", escolhido[1], re.A)) else ""
        numeros = _numeros(linhas)
        inteira = inteira and len(numeros) >= 0.9 * max(numeros)
        guardado = {"em": _hoje(), "revogada": revogada, "ultimo": max(numeros) if inteira and not original else "", "estruturada": estruturada, "versao": versao,
                    "original": original, "linhas": linhas}
        guarda.gravar(chave, guardado, DIAS)
        return guardado
    finally:
        _pesado.release()


def _identificacao(c: dict) -> tuple[str, str]:
    """(identificação do dispositivo, rótulo para a pessoa)."""
    n = int(c["artigo"])
    ident, rotulo = f"art{n}{_sufixo(c['letra'])}", f"art. {_milhar(n)}{'º' if n < 10 else ''}" + (f"-{c['letra']}" if c["letra"] else "")
    if c["paragrafo"] == "unico":
        ident, rotulo = ident + "_par1u", rotulo + ", parágrafo único"
    elif c["paragrafo"]:
        num, _, letra = c["paragrafo"].partition("-")
        ident, rotulo = f"{ident}_par{num}{_sufixo(letra)}", f"{rotulo}, § {num}{'º' if int(num) < 10 else ''}" + (f"-{letra}" if letra else "")
    elif c["inciso"] or c["alinea"]:
        ident += "_cpt"
    if c["inciso"]:
        num, _, letra = c["inciso"].partition("-")
        ident, rotulo = f"{ident}_inc{_romano(num)}{_sufixo(letra)}", f"{rotulo}, {c['inciso']}"
    if c["alinea"]:
        ident, rotulo = f"{ident}_ali{_letra(c['alinea'])}", f"{rotulo}, {c['alinea']}"
    return ident, rotulo


def _consultar_artigo(rede: Rede, guarda: Guarda, c: dict) -> dict:
    return responder_artigo(_norma(rede, guarda, c["urn"]), c)


def responder_artigo(norma: dict | None, c: dict) -> dict:
    """A resposta sobre um dispositivo de uma norma já lida: a que veio da fonte ou a que vem nas tabelas do programa."""
    ident, rotulo = _identificacao(c)
    if norma is None:
        return _responder("insuficiente", [], f"{rotulo}, no normas.leg.br: a fonte não tem o texto desta norma separado em artigos", _FONTE_ARTIGO, _hoje(),
                          ultimo_artigo="", artigo_existe=False, versao_da_fonte="", tambem_em=[], norma_revogada="")
    linhas, ultimo, artigo, renumerado = norma["linhas"], norma["ultimo"], ident.partition("_")[0], ""
    if c["paragrafo"] in ("1", "unico"):
        # "§ 1º" e "parágrafo único" são o mesmo quando a norma só tem um dos dois: a fonte nem sempre troca o nome, e peça antiga cita o velho.
        pedido, outro = f"{artigo}_par1", f"{artigo}_par1u"
        if c["paragrafo"] == "unico":
            pedido, outro = outro, pedido
        if outro in (presentes := {x[0] for x in linhas}) and pedido not in presentes:
            ident, renumerado = outro + ident[len(pedido):], "§ 1º" if c["paragrafo"] == "unico" else ""
    dele = [x for x in linhas if x[0] == ident or x[0].startswith(ident + "_")]
    existe, original = any(x[0] == artigo for x in linhas), norma["original"]
    procurado = f"{rotulo}, no texto do normas.leg.br" + (f" publicado em {'/'.join(norma['versao'].split('-')[::-1])}" if norma["versao"] else "")
    mais = {"ultimo_artigo": ultimo, "artigo_existe": existe, "versao_da_fonte": norma["versao"], "norma_revogada": norma["revogada"],
            "tambem_em": [] if dele else _outros_lugares(linhas, ident)}
    if not dele:
        pulado = original or not existe and not (ultimo and int(c["artigo"]) > ultimo) and int(c["artigo"]) not in _numeros(linhas)
        if original:
            motivo = ": a fonte só tem a publicação original, e ele pode ter sido acrescentado depois"
        elif existe:
            motivo = ": o artigo existe, mas sem esse dispositivo"
        elif pulado:
            motivo = ": o texto da fonte pula este artigo" if ultimo else ": a norma não pôde ser lida até o fim"
        else:
            motivo = f": o último artigo é o {_milhar(ultimo)}" if ultimo and int(c["artigo"]) > ultimo else \
                ": artigo com letra é acréscimo, e o texto da fonte pode ser anterior a ele" if c["letra"] else ""
        return _responder("insuficiente" if pulado else "nao_encontrado", [], procurado + motivo, _FONTE_ARTIGO, norma["em"], **mais)
    acima = [x for x in linhas if ident.startswith(x[0] + "_")]
    texto = "\n".join(_montar(dele))
    cortado = len(texto) > MAX_LETRAS
    item = {"rotulo": rotulo, "texto": texto[:MAX_LETRAS - 1].rstrip() + "…" if cortado else texto,
            "situacao": "" if original else _situacao(norma, acima, dele), "ultimo_artigo": ultimo, "original": original,
            "link": f"https://normas.leg.br/?urn={c['urn']}" + (f"!{(dele[0][5:] or [ident])[0]}" if norma["estruturada"] else ""),
            "renumerado": renumerado,
            # o nome antigo continua no endereço que a fonte dá ao dispositivo; sem ele, não se sabe se o artigo já teve parágrafo único
            "mudou_de_nome": bool(renumerado) and any(f"{artigo}_par1u" in y for y in dele[0][5:]),
            "nota": "; ".join(dict.fromkeys([*(["este é o texto da publicação original: a fonte não tem o atualizado"] if original else []),
                                             *(x[4] for x in acima + dele if x[4])]))[:600], "texto_cortado": cortado}
    return _responder("encontrado", [item], procurado, _FONTE_ARTIGO, norma["em"], **mais)


def _outros_lugares(linhas: list[list[str]], ident: str) -> list[str]:
    """Onde mais, no mesmo artigo, está em vigor o inciso ou a alínea pedida: quem cita costuma esquecer o parágrafo."""
    m = re.fullmatch(r"(art[\d-]+_)(cpt|par[^_]+)(_.+)", ident, re.A)
    if not m or not any(x[0] == m[1] + m[2] for x in linhas):
        return []
    achado = re.compile(rf"{m[1]}(cpt|par[^_]+){m[3]}", re.A)
    return [_rotulo(n[1]).rstrip(".").replace("Pa", "pa") or "caput" for x in linhas if not x[3] and (n := achado.fullmatch(x[0]))]


def _montar(dele: list[list[str]]) -> Iterator[str]:
    """Uma linha por dispositivo, com o rótulo do artigo na linha do caput."""
    abre = ""
    for ident, rotulo, texto, *_ in dele:
        if "_" not in ident and not texto:
            abre = rotulo
            continue
        yield " ".join(filter(None, (abre, rotulo, texto)))
        abre = ""


def _situacao(norma: dict, acima: list[list[str]], dele: list[list[str]]) -> str:
    """Do dispositivo pedido, contando com o que o contém. O artigo pedido inteiro, ou o parágrafo sem texto próprio, só caiu se nada dele
    ficou de pé. Que a lei toda foi revogada vai à parte, em `norma_revogada`: a fonte às vezes erra nisso, e o artigo não pode sair como revogado
    por esse engano."""
    if caiu := next((x[3] for x in (*acima, dele[0]) if x[3]), ""):
        return caiu
    partes = [x for x in dele if x[2] or x[3]]
    if ("_" not in dele[0][0] or not dele[0][2]) and partes and all(x[3] for x in partes):
        return partes[0][3]
    return "" if norma["revogada"] else "vigente"


FONTES = {"lei": Fonte(_FONTE_LEI["nome"], _FONTE_LEI["link"], _validar_lei, _consultar_lei),
          "artigo": Fonte(_FONTE_ARTIGO["nome"], _FONTE_ARTIGO["link"], _validar_artigo, _consultar_artigo)}
