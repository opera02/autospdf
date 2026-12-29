"""A pesquisa de jurisprudência de cada tribunal, pelo número do processo (VER-01, ADR 92 e 110).

Cada função pergunta a um site e devolve os itens do processo pedido, já sem partes nem advogados. Três programas servem a vários tribunais: o eproc,
o e-SAJ (`cjsg`, os acórdãos; `cjpg`, as sentenças) e o Falcão, da Justiça do Trabalho. Os outros têm um programa próprio.

Site que muda de cara gera erro de formato, nunca "não encontrado": quem lê o relatório não tem como saber a diferença. Só está aqui a pesquisa que
responde sem captcha. A lista das que ficaram de fora, com o motivo, e a das que o robots.txt pede que programas não usem estão em docs/instalacao.md.
"""
from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlencode

from .leitura import (NUMERO, campo, da_classe, data, dia_de_ms, dia_em_brasilia, distintos, do_primeiro_grau, em_segredo, fala_de_segredo, grau, ler_objeto, ler_pagina, montar_item,
                      passada, sem_titulo, so_a_ementa, so_algarismos, texto_do_html)
from .rede import NAVEGADOR, Rede, Regra
from .stj import MAX_ITENS, data_iso, formato, limpo, sem_acento

Busca = Callable[[Rede, str], list[dict]]

_GET, _POST, _AMBOS = frozenset({"GET"}), frozenset({"POST"}), frozenset({"GET", "POST"})
_GRANDE = 12 * 1024 * 1024           # as respostas que trazem o inteiro teor de cada decisão
_ACAO = "externo_controlador.php?acao=jurisprudencia@jurisprudencia/"

# ------------------------------------------------------------------ endereços
_TJDFT = "https://jurisdf.tjdft.jus.br"
_TJPR = "https://portal.tjpr.jus.br/jurisprudencia/"
_EPROC = {"TJSP": "https://eproc1g.tjsp.jus.br/eproc/", "TJRJ": "https://eproc2g.tjrj.jus.br/eproc/", "TJSC": "https://eprocwebcon.tjsc.jus.br/consulta2g/",
          "TRF2": "https://eproc.trf2.jus.br/eproc/", "TRF4": "https://jurisprudencia.trf4.jus.br/eproc2trf4/", "TRF6": "https://eproc2g.trf6.jus.br/eproc/",
          "TNU": "https://eproctnu.cjf.jus.br/eproc/"}
_SAJ = {"TJAC": "https://esaj.tjac.jus.br/", "TJAM": "https://consultasaj.tjam.jus.br/", "TJMS": "https://esaj.tjms.jus.br/", "TJSP": "https://esaj.tjsp.jus.br/"}
_FALCAO = "https://jurisprudencia.jt.jus.br/jurisprudencia-nacional"
_TST, _TST_API = "https://jurisprudencia.tst.jus.br/", "https://jurisprudencia-backend.tst.jus.br/rest/pesquisa-textual/1/10"
_CJF = "https://jurisprudencia.cjf.jus.br/"
_STM = "https://jurisprudencia.stm.jus.br/"
_TRF3 = "https://web.trf3.jus.br/jurisprudencia/"
_TRF5 = "https://juliapesquisa.trf5.jus.br/julia-pesquisa/"
_TJAP = "https://jurisprudencia.tjap.jus.br/"
_TJBA, _TJBA_API = "https://jurisprudencia.tjba.jus.br/", "https://jurisprudenciaws.tjba.jus.br/graphql"
_TJES = "https://sistemas.tjes.jus.br/consulta-jurisprudencia/"
_TJMSP, _TJMSP_API = "https://jurisprudencia.tjmsp.jus.br/", "https://api-jurisprudencia.tjmsp.jus.br/v1/jurisprudencia/retornaPesquisaAberta"
_TJPA = "https://jurisprudencia.tjpa.jus.br/"
_TJPB = "https://pje-jurisprudencia.tjpb.jus.br/"
_TJPE = "https://www.tjpe.jus.br/consultajurisprudenciaweb/xhtml/consulta/"
_TJRN = "https://jurisprudencia.tjrn.jus.br/"
_TJRO, _TJRO_API = "https://juris.tjro.jus.br/", "https://juris-back.tjro.jus.br/search/varios_parametros/"
_TJRR = "https://jurisprudencia.tjrr.jus.br/"
_TJRS = "https://www.tjrs.jus.br/buscas/jurisprudencia/"
_TJSC = "https://busca.tjsc.jus.br/jurisprudencia/"
_TJTO = "https://jurisprudencia.tjto.jus.br/"


def _regra(*caminhos: str, metodos: frozenset[str] = _GET, **kw: Any) -> Regra:
    return Regra(tuple(re.compile(c) for c in caminhos), metodos, **kw)


def _regra_do_eproc(base: str) -> Regra:
    return _regra(re.escape("/" + base.split("/", 3)[3] + _ACAO) + r"(?:pesquisar|listar_resultados)", metodos=_AMBOS)


# No e-SAJ do Acre a conexão às vezes deixa de abrir por uns 20 s, e a segunda tentativa entra.
ENDERECOS = {base.split("/")[2]: _regra_do_eproc(base) for base in _EPROC.values()} | {
    "jurisdf.tjdft.jus.br": _regra(r"/api/v1/pesquisa", metodos=_POST, tentativas=3),     # às vezes a primeira pesquisa não vem
    "portal.tjpr.jus.br": _regra(r"/jurisprudencia/", r"/jurisprudencia/publico/pesquisa\.do\?actionType=pesquisar", metodos=_AMBOS),
    "esaj.tjsp.jus.br": _regra(r"/cjpg/(?:pesquisar\.do)?"),
    **{_SAJ[t].split("/")[2]: _regra(r"/cjsg/(?:consultaCompleta|resultadoCompleta|trocaDePagina)\.do", *([r"/cjpg/(?:pesquisar\.do)?"] if t == "TJMS" else []),
                                     metodos=_AMBOS, tentativas=3) for t in ("TJAC", "TJAM", "TJMS")},
    "jurisprudencia.jt.jus.br": _regra(r"/jurisprudencia-nacional-backend/api/no-auth/pesquisa", pausa_s=5.0),
    "jurisprudencia-backend.tst.jus.br": _regra(r"/rest/pesquisa-textual/1/10", metodos=_POST), "jurisprudencia.cjf.jus.br": _regra(r"/api/jurisprudencia/pesquisar", metodos=_POST, pausa_s=2.0),
    "jurisprudencia.stm.jus.br": _regra(r"/consulta\.php"),
    "web.trf3.jus.br": _regra(r"/jurisprudencia/", r"/jurisprudencia/Home/ResultadoTotais", r"/jurisprudencia/Home/ListaResumida/1\?np=0", metodos=_AMBOS),
    "juliapesquisa.trf5.jus.br": _regra(r"/julia-pesquisa/api/v1/documento:dt/(?:G2|TRU|TR_[A-Z]{2})"),
    "jurisprudencia.tjap.jus.br": _regra(r"/api/busca-elastic", metodos=_POST),
    "api-jurisprudencia.tjmsp.jus.br": _regra(r"/v1/jurisprudencia/retornaPesquisaAberta", metodos=_POST, pausa_s=3.0, tentativas=2, navegador=_TJMSP),        # recusa todo o resto
    "jurisprudenciaws.tjba.jus.br": _regra(r"/graphql", metodos=_POST), "sistemas.tjes.jus.br": _regra(r"/consulta-jurisprudencia/api/search"),
    "jurisprudencia.tjpa.jus.br": _regra(r"/bff/api/decisoes/buscar-por-numero-processo", metodos=_POST),
    "pje-jurisprudencia.tjpb.jus.br": _regra(r"/", r"/api/jurisprudencia/pesquisar", metodos=_AMBOS, pausa_s=2.0, tls_comum=True),        # fora disso, a Cloudflare estranha
    "www.tjpe.jus.br": _regra(r"/consultajurisprudenciaweb/xhtml/consulta/(?:consulta|escolhaResultado)\.xhtml", metodos=_AMBOS),
    "juris-back.tjro.jus.br": _regra(r"/search/varios_parametros/", metodos=_POST, pausa_s=5.0, agente=NAVEGADOR),        # recusa o nome de programa
    "www.tjrs.jus.br": _regra(r"/buscas/jurisprudencia/ajax\.php", metodos=_POST),
    "jurisprudencia.tjrn.jus.br": _regra(r"/api/pesquisar", metodos=_POST), "jurisprudencia.tjrr.jus.br": _regra(r"/(?:index\.xhtml)?", metodos=_AMBOS),
    "busca.tjsc.jus.br": _regra(r"/jurisprudencia/buscaajax\.do"), "jurisprudencia.tjto.jus.br": _regra(r"/consulta\.php", pausa_s=5.0),
}


def _exigir(achou: bool, vazia: bool, fonte: str) -> None:
    """Sem item, a resposta só vale se disser com todas as letras que não achou nada."""
    if not achou and not vazia:
        raise formato(fonte)


# ------------------------------------------------------------------ eproc (TJSP, TJRJ, TJSC, TRF2, TRF4, TRF6 e TNU)
_CAMPOS_EPROC = ("txtPesquisa", "hdnExibirPesquisaAvancada", "dtDecisaoInicio", "dtDecisaoFim", "hdnDecisaoInicio", "hdnDecisaoFim", "dtPublicacaoInicio",
                 "dtPublicacaoFim", "hdnPublicacaoInicio", "hdnPublicacaoFim")


def eproc(tribunal: str) -> Busca:
    base, fonte = _EPROC[tribunal], f"a pesquisa do eproc d{'a' if tribunal == 'TNU' else 'o'} {tribunal}"

    def buscar(rede: Rede, numero: str) -> list[dict]:
        sessao = rede.sessao()
        sessao.pedir("GET", f"{base}{_ACAO}pesquisar", aceita="text/html")
        pagina = ler_pagina(sessao.pedir("POST", f"{base}{_ACAO}listar_resultados", aceita="text/html", codificacao="iso-8859-1", formulario=dict.fromkeys(
            _CAMPOS_EPROC, "") | {"txtProcesso": numero, "chkAgruparResultados": "on", "rdoCampo": "I"}).dados, fonte)
        cartoes = da_classe(pagina, "resultadoItem")
        itens = [x for c in cartoes if (x := _cartao(c, numero, tribunal, f"{base}{_ACAO}pesquisar"))]
        _exigir(bool(itens), not cartoes and (pagina.xpath("string(//input[@id='hdnTotalResultado']/@value)") == "0" or bool(re.search(
            r"nenhum resultado|(?<![\d.])0 documentos encontrados", " ".join(sem_acento(pagina.text_content()).split())))), fonte)
        return itens[:MAX_ITENS]
    return buscar


def _cartao(cartao: Any, numero: str, tribunal: str, link: str) -> dict | None:
    campos: dict[str, str] = {}
    for r in da_classe(cartao, "resLabel"):
        valor = r.getnext()
        if valor is not None:       # depois do nome do campo pode vir o ícone de copiar, que é texto
            campos.setdefault(sem_acento(limpo(r.text_content(), 60)).replace("content_copy", "").strip(), valor.text_content())
    processo = limpo(campos.get("processo"), 300)
    if numero not in processo:
        return None
    tipo = " ".join(limpo(t.text_content(), 60) for t in da_classe(cartao, "resValueTipoJurisprudencia"))
    orgao, publicado = limpo(campos.get("orgao julgador"), 200), data(campos.get("data da publicacao"))
    x = montar_item(numero, tribunal, classe=processo.partition(" - ")[2].strip(), orgao=orgao, link=link)
    if do_primeiro_grau(orgao) or re.search(r"sentenca|primeiro grau", sem_acento(tipo)):       # o juiz e a data são da sentença, e a citação costuma ser do acórdão
        x["grau"] = "1º grau"
    else:
        relator = next((v for k in ("relator", "relatora", "magistrado", "magistrada") if (v := limpo(campos.get(k), 150))), "")
        acordao = tipo.startswith("Acórdão")
        x |= {"relator": relator, "julgado_em": data(campos.get("data do julgamento")), "publicado_em": publicado, "ementa": limpo(campos.get("ementa")) if acordao else "",
              "grau": "" if tribunal == "TNU" else grau(orgao)}
    return em_segredo(x) if fala_de_segredo(" ".join(campos.values())[:5000]) else x


# ------------------------------------------------------------------ e-SAJ: acórdãos (TJAC, TJAM e TJMS) e sentenças (TJSP e TJMS)
_CAMPOS_CJSG = ("conversationId", "dados.buscaInteiroTeor", "dados.buscaEmenta", "dados.nuRegistro", "agenteSelectedEntitiesList", "codigoCr", "codigoTr", "nmAgente",
                "juizProlatorSelectedEntitiesList", "codigoJuizCr", "codigoJuizTr", "nmJuiz", "classesTreeSelection.values", "classesTreeSelection.text",
                "assuntosTreeSelection.values", "assuntosTreeSelection.text", "secoesTreeSelection.values", "secoesTreeSelection.text", "dados.dtJulgamentoInicio",
                "dados.dtJulgamentoFim", "dados.dtPublicacaoInicio", "dados.dtPublicacaoFim")
_CAMPOS_CJPG = ("conversationId", "dadosConsulta.pesquisaLivre", "numeroDigitoAnoUnificado", "foroNumeroUnificado", "dadosConsulta.nuProcessoAntigo",
                "classeTreeSelection.values", "classeTreeSelection.text", "assuntoTreeSelection.values", "assuntoTreeSelection.text",
                "agenteSelectedEntitiesList", "cdAgente", "nmAgente", "dadosConsulta.dtInicio", "dadosConsulta.dtFim", "varasTreeSelection.values",
                "varasTreeSelection.text")


def cjsg(tribunal: str) -> Busca:
    base, fonte = f"{_SAJ[tribunal]}cjsg/", f"a pesquisa do {tribunal}"

    def buscar(rede: Rede, numero: str) -> list[dict]:
        sessao = rede.sessao()
        sessao.pedir("GET", f"{base}consultaCompleta.do", aceita="text/html")
        pagina = ler_pagina(sessao.pedir("POST", f"{base}resultadoCompleta.do", aceita="text/html", formulario=dict.fromkeys(_CAMPOS_CJSG, "") | {
            "dados.nuProcOrigem": numero, "contadoragente": "0", "contadorMaioragente": "0", "contadorjuizProlator": "0", "contadorMaiorjuizProlator": "0",
            "dados.pesquisarComSinonimos": "S", "dados.origensSelecionadas": ["T", "R"], "tipoDecisaoSelecionados": ["A", "D"],
            "dados.ordenarPor": "dtPublicacao"}).dados, fonte)
        quantos = {aba: pagina.xpath(f"string(//input[@id='totalResultadoAba-{aba}']/@value)") for aba in "AD"}
        if not all(re.fullmatch(r"\d{1,7}", n, re.A) for n in quantos.values()):
            raise formato(fonte)
        itens = []
        for aba, n in quantos.items():          # a página traz os acórdãos; as decisões de um só relator vêm noutra
            if n != "0":
                aberta = pagina if aba == "A" else ler_pagina(sessao.pedir("GET", f"{base}trocaDePagina.do?tipoDeDecisao=D&pagina=1&conversationId=",
                                                                           aceita="text/html").dados, fonte)
                achados = [_do_cjsg(linha, numero, tribunal, base, aba == "A") for linha in da_classe(aberta, "fundocinza1") if numero in _numeros_do_cjsg(linha)]
                _exigir(bool(achados), False, fonte)
                itens += achados
        return itens[:MAX_ITENS]
    return buscar


def _numeros_do_cjsg(linha: Any) -> set[str]:
    return {" ".join(a.text_content().split()) for a in da_classe(linha, "esajLinkLogin")}


def _do_cjsg(linha: Any, numero: str, tribunal: str, base: str, acordao: bool) -> dict:
    ementa = next((t.partition(":")[2] for t in (" ".join(x.text_content().split()) for x in da_classe(linha, "ementaClass2")) if t.startswith("Ementa:")), "")
    orgao = campo(linha, "orgao julgador")
    x = montar_item(numero, tribunal, classe=campo(linha, "classe/assunto").partition(" / ")[0], orgao=orgao, relator=sem_titulo(campo(linha, "relator(a)")), grau=grau(orgao),
                    julgado_em=data(campo(linha, "data do julgamento")), publicado_em=data(campo(linha, "data de publicacao")), ementa=limpo(ementa) if acordao else "",
                    link=f"{base}consultaCompleta.do")
    return em_segredo(x) if fala_de_segredo(linha.text_content()) else x


def cjpg(tribunal: str) -> Busca:
    """Sentenças. O magistrado não vai em `relator`, nem a data em `publicado_em`: a citação costuma ser do acórdão."""
    base, fonte = f"{_SAJ[tribunal]}cjpg/", f"a pesquisa de sentenças do {tribunal}"

    def buscar(rede: Rede, numero: str) -> list[dict]:
        if numero.endswith(".0000"):        # processo que nasce no tribunal não tem sentença
            return []
        sessao = rede.sessao()
        sessao.pedir("GET", base, aceita="text/html")
        campos = dict.fromkeys(_CAMPOS_CJPG, "") | {"dadosConsulta.nuProcesso": numero, "tipoNumero": "UNIFICADO", "contadoragente": "0",
                                                    "contadorMaioragente": "0", "dadosConsulta.ordenacao": "DESC"}
        pagina = ler_pagina(sessao.pedir("GET", f"{base}pesquisar.do?" + "&".join(f"{k}={v}" for k, v in campos.items()), aceita="text/html").dados, fonte)
        itens, linhas = [], da_classe(pagina, "fundocinza1")
        for linha in linhas:
            if numero not in {" ".join(n.text_content().split()) for n in da_classe(linha, "fonteNegrito")}:
                continue
            x = montar_item(numero, tribunal, classe=campo(linha, "classe"), grau="1º grau", link=base,
                            orgao=" - ".join(p for p in (campo(linha, "foro"), campo(linha, "vara")) if p))
            itens.append(em_segredo(x) if fala_de_segredo(linha.text_content()) else x)
        _exigir(bool(itens), not linhas and bool(re.search(r"nao foi encontrado|nenhum resultado|nao ha resultado",
                                                           " ".join(sem_acento(pagina.text_content()).split()))), fonte)
        return itens
    return buscar


# ------------------------------------------------------------------ Justiça do Trabalho
_VISITA = "_" + secrets.token_hex(4)[:7]          # a página do Falcão sorteia um para cada visitante, e o serviço não responde sem ele


def falcao(rede: Rede, numero: str) -> list[dict]:
    """Os acórdãos do TST, do CSJT e dos 24 regionais. Um processo tem os dois: o do regional e o do TST. O serviço só aceita páginas de 10, com o inteiro
    teor de cada acórdão junto, e tem uma cota de consultas por dia para cada endereço de internet (umas 20, em 12/2026): por isso só se pergunta pelos
    acórdãos, e não pelas sentenças e decisões de um só relator, que estão em outras coleções. Passada a cota, a fonte fica em repouso pelo tempo que ela diz."""
    fonte = "o Falcão, da Justiça do Trabalho"
    d = ler_objeto(rede.pedir("GET", f"{_FALCAO}-backend/api/no-auth/pesquisa?texto=%22{numero}%22&colecao=acordaos&pesquisaSomenteNasEmentas=false"
                              f"&verTodosPrecedentes=false&page=0&size=10&sessionId={_VISITA}&latitude=0&longitude=0", aceita="application/json", maximo=_GRANDE).dados, fonte)
    documentos, total, itens = d.get("documentos"), d.get("quantidadeTotal"), []
    if not isinstance(documentos, list) or type(total) is not int:
        raise formato(fonte)
    for x in documentos:
        if not isinstance(x, dict) or x.get("numeroProcesso") != numero:      # outro acórdão que cita este processo
            continue
        tribunal = limpo(x.get("tribunal"), 10)
        i = montar_item(numero, tribunal, classe=limpo(x.get("classeProcesso"), 200), orgao=limpo(x.get("turma"), 200), relator=sem_titulo(limpo(x.get("relator"), 150)),
                        julgado_em=data(x.get("dataJulgamento")), ementa=re.sub(r"^EMENTA ?[:.]? ?", "", limpo(texto_do_html(x.get("ementa")))),
                        grau="2º grau" if tribunal.startswith("TRT") else "", link=f"{_FALCAO}/pesquisa")
        itens.append(em_segredo(i) if fala_de_segredo(i["ementa"][:300]) else i)
    _exigir(bool(itens) or any(isinstance(x, dict) and x.get("numeroProcesso") for x in documentos), total == 0 and not documentos, fonte)
    return distintos(itens)


def tst(rede: Rede, numero: str) -> list[dict]:
    """Os acórdãos e as decisões de um só ministro do TST, na pesquisa do próprio tribunal, que não tem a cota do Falcão."""
    fonte, m = "a pesquisa do TST", NUMERO.fullmatch(numero)
    vazios = dict.fromkeys(("ou", "e", "termoExato", "naoContem", "ementa", "dispositivo", "publicacaoInicial", "publicacaoFinal", "julgamentoInicial", "julgamentoFinal", "ordenacao"))
    listas = {k: [] for k in ("orgaosJudicantes", "ministros", "convocados", "classesProcessuais", "codigosClassesPrecedentes", "indicadores", "assuntos")}
    d = ler_objeto(rede.pedir("POST", _TST_API, aceita="application/json", maximo=_GRANDE, json=vazios | listas | {
        "tipos": ["ACORDAO", "DESPACHO"], "orgao": "TST", "numeracaoUnica": dict(zip(("numero", "digito", "ano", "orgao", "tribunal", "vara"), m.groups()))}).dados, fonte)
    registros, total = d.get("registros"), d.get("totalRegistros")
    if not isinstance(registros, list) or type(total) is not int:
        raise formato(fonte)
    itens = []
    for r in registros:
        x = r.get("registro") if isinstance(r, dict) else None
        if not isinstance(x, dict) or x.get("numero") != so_algarismos(numero):
            continue
        acordao = _de_dentro(x, "tipo", "codigoTipoJurisprudencia") == "ACORDAO"
        i = montar_item(numero, "TST", classe=limpo(x.get("numFormatado"), 200).partition(" - ")[0], orgao=_de_dentro(x, "orgaoJudicante", "descricao"),
                        relator=sem_titulo(limpo(x.get("nomRelatorSemTratamento"), 150)), julgado_em=data(str(x.get("dtaJulgamento") or "")[:10]),
                        publicado_em=data(str(x.get("dtaPublicacao") or "")[:10]), ementa=limpo(texto_do_html(x.get("ementa"))) if acordao else "", link=_TST)
        itens.append(em_segredo(i) if fala_de_segredo(f"{x.get('indicadores')} {i['ementa'][:300]}") else i)
    _exigir(bool(itens), total == 0 and not registros, fonte)
    return distintos(itens)


# ------------------------------------------------------------------ Justiça Militar da União
def stm(rede: Rede, numero: str) -> list[dict]:
    fonte, n = "a pesquisa do STM", so_algarismos(numero)
    procura = f"(numero_processo:*{n}*) OR (numero_processo:{n.lstrip('0')})"
    r = rede.pedir("GET", f"{_STM}consulta.php?search_filter=busca_avancada&search_filter_option=jurisprudencia&q={quote(procura, safe='')}", aceita="text/html",
                   maximo=_GRANDE, aceitar=(200, 302))
    if r.status == 302:
        if re.match(r"index\.php\?(?:.*&)?search_filter=numero(?:&|$)", r.cabecalhos.get("location", "")):        # sem resultado, o site volta para a página de busca
            return []
        raise formato(fonte)
    pagina = ler_pagina(r.dados, fonte)
    itens, achados = [], [p for p in da_classe(pagina, "panel-default") if da_classe(p, "label-processo") and not da_classe(p, "panel-default")]
    for x in achados:
        if not any(numero in " ".join(e.text_content().split()) for e in da_classe(x, "label-processo")):
            continue
        dados = {sem_acento(" ".join(t.text_content().split())).rstrip(": "): " ".join(t.getnext().text_content().split()) for t in x.xpath(".//dt[following-sibling::*[1][self::dd]]")}
        titulo = " ".join(" ".join(t.text_content() for t in da_classe(x, "title")[:1]).split())
        ementa = " ".join(" ".join(b.text_content() for b in x.xpath(".//blockquote")[:1]).split())
        i = montar_item(numero, "STM", classe=limpo(re.split(r" N\.?[º°o]", titulo)[0], 200), relator=limpo(dados.get("relator(a)"), 150), julgado_em=data(dados.get("data de julgamento")),
                        publicado_em=data(dados.get("data de publicacao")), ementa=limpo(re.sub(r"^EMENTA ?[:.]? ?", "", ementa, flags=re.I)), link=_STM)
        itens.append(em_segredo(i) if fala_de_segredo(f"{titulo} {ementa[:300]}") else i)
    _exigir(bool(itens), not achados and "nenhum documento encontrado" in " ".join(sem_acento(pagina.text_content()).split()), fonte)
    return itens[:MAX_ITENS]


# ------------------------------------------------------------------ Justiça Federal com programa próprio
def cjf(rede: Rede, numero: str) -> list[dict]:
    """A pesquisa unificada do Conselho da Justiça Federal, que tem o TRF1, as turmas recursais dele e a TNU. O CJF publica o mesmo acervo como dados abertos,
    para reutilização, mas em arquivos de mais de 1 GB por semana."""
    fonte = "a pesquisa unificada do CJF"
    vazios = dict.fromkeys(("query", "decision_date_start", "decision_date_end", "ementa", "decisao", "inteiro_teor"))
    d = ler_objeto(rede.pedir("POST", f"{_CJF}api/jurisprudencia/pesquisar", aceita="application/json", json=vazios | {
        "process_number": numero, "filters": {}, "sort": [], "page_size": MAX_ITENS, "current_page": 1, "date_type": "DATA_DECISAO", "rapporteurs": [], "revisors": [],
        "relator_convocado": "", "relator_acordaos": [], "ref_legislativa": ""}).dados, fonte)
    r = d.get("results")
    achados, total = (r.get("hits"), r["total"].get("value")) if isinstance(r, dict) and isinstance(r.get("total"), dict) else (None, None)
    if not isinstance(achados, list) or type(total) is not int:
        raise formato(fonte)
    itens = []
    for a in achados:
        x = a.get("_source") if isinstance(a, dict) else None
        if not isinstance(x, dict) or so_algarismos(str(x.get("PROCESSO"))) != so_algarismos(numero):
            continue
        orgao, base = limpo(x.get("ORGAO_JULGADOR"), 200), limpo(x.get("TRIBUNAL"), 20).upper()
        i = montar_item(numero, "TRF1" if base == "JEF1" else base, classe=limpo(x.get("CLASSE"), 200).partition(" - ")[2] or limpo(x.get("CLASSE"), 200), orgao=orgao,
                        relator=sem_titulo(limpo(x.get("RELATOR_ACORDAO") or x.get("RELATOR"), 150)), julgado_em=passada(dia_em_brasilia(x.get("DATA_DECISAO"))),
                        publicado_em=passada(dia_em_brasilia(x.get("DATA_PUBLICACAO_PESQ"))), grau=grau(orgao) if base != "TNU" else "", link=_CJF,
                        ementa=limpo(texto_do_html(x.get("EMENTA"))) if limpo(x.get("TIPO_DOCUMENTO"), 60).upper().startswith("AC") else "")
        itens.append(em_segredo(i) if fala_de_segredo(i["ementa"][:300]) else i)
    _exigir(bool(itens), total == 0 and not achados, fonte)
    return distintos(itens)


_CAMPOS_TRF3 = ("txtPesquisaLivre", "data_inicial", "data_final", "numclasse", "ementa", "indexacao", "tema", "legislacao", "hdnMagistrado", "hdnClasse", "hdnOrgao",
                "hdnOrgaoJef", "hdnLegislacao")


def trf3(rede: Rede, numero: str) -> list[dict]:
    fonte, sessao = "a pesquisa do TRF3", rede.sessao()
    sessao.pedir("GET", _TRF3, aceita="text/html")
    sessao.pedir("POST", f"{_TRF3}Home/ResultadoTotais", aceita="text/html", aceitar=(200, 302), formulario=dict.fromkeys(_CAMPOS_TRF3, "") | {
        "numero": numero, "chkAcordaos": "on", "opcaoQtdePagina": "10", "magistrado": "0", "classe": "0", "orgao": "0", "data_tipo": "0"})
    pagina = ler_pagina(sessao.pedir("GET", f"{_TRF3}Home/ListaResumida/1?np=0", aceita="text/html").dados, fonte)
    itens, cartoes = [], da_classe(pagina, "link-acordao")
    for c in cartoes:
        achado = next(iter(da_classe(c, "processo")), None)
        if achado is None or numero not in achado.text_content():
            continue
        dados = [" ".join(i.text_content().split()) for b in da_classe(c, "informacoes-basicas") for i in da_classe(b, "info")]
        relator = " ".join(" ".join(i.text_content().split()) for i in da_classe(c, "info-relator")[:1])
        julgado = next((t.partition(":")[2].strip() for t in dados if t.startswith("Julgamento:")), "")
        publicado = next((m[1] for t in dados if (m := re.search(r"DATA: ?(\d\d/\d\d/\d{4})", t))), "")
        orgao = next((t for t in dados[1:2] if t != relator), "")
        ementa = so_a_ementa(" ".join(" ".join(e.text_content() for e in da_classe(c, "info-ementa")[:1]).split()))
        x = montar_item(numero, "TRF3", classe=dados[0].partition(" - ")[2] if dados else "", orgao=orgao, relator=sem_titulo(relator), julgado_em=data(julgado),
                        publicado_em=data(publicado), ementa=ementa, grau=grau(orgao), link=_TRF3)
        itens.append(em_segredo(x) if fala_de_segredo(c.text_content()[:5000]) else x)
    _exigir(bool(itens), not cartoes and "nenhum resultado encontrado" in sem_acento(pagina.text_content()), fonte)
    return itens[:MAX_ITENS]


_ESTADOS_DO_TRF5 = {"80": "AL", "81": "CE", "82": "PB", "83": "PE", "84": "RN", "85": "SE"}        # os dois primeiros algarismos da origem do processo


def trf5(rede: Rede, numero: str) -> list[dict]:
    """Os acórdãos do tribunal e, quando o processo nasceu numa seção judiciária, os da turma recursal do estado dela."""
    fonte, itens = "a pesquisa do TRF5", []
    for onde in filter(None, ("G2", f"TR_{uf}" if (uf := _ESTADOS_DO_TRF5.get(numero[21:23])) else "")):
        d = ler_objeto(rede.pedir("GET", f"{_TRF5}api/v1/documento:dt/{onde}?draw=1&start=0&length={MAX_ITENS}&pesquisaLivre=&numeroProcesso={so_algarismos(numero)}"
                                  "&orgaoJulgador=&relator=&dataIni=&dataFim=", aceita="application/json", maximo=_GRANDE).dados, fonte)
        documentos, total = d.get("data"), d.get("recordsTotal")
        if not isinstance(documentos, list) or type(total) is not int:
            raise formato(fonte)
        do_processo = [x for x in documentos if isinstance(x, dict) and x.get("numeroProcesso") == so_algarismos(numero)]
        _exigir(bool(do_processo), total == 0, fonte)
        for x in do_processo:
            texto = texto_do_html(x.get("texto"))
            i = montar_item(numero, "TRF5", classe=limpo(x.get("classeJudicial"), 200), relator=sem_titulo(limpo(x.get("relatorAcordao") or x.get("relator"), 150)),
                            orgao=limpo(x.get("orgaoJulgador"), 200), julgado_em=data(x.get("dataJulgamento")), ementa=so_a_ementa(texto),
                            grau="2º grau" if onde == "G2" else "", link=f"{_TRF5}pesquisa")
            itens.append(em_segredo(i) if fala_de_segredo(texto[:5000]) else i)
    return distintos(itens)[:MAX_ITENS]


# ------------------------------------------------------------------ tribunais de justiça com programa próprio
def tjdft(rede: Rede, numero: str) -> list[dict]:
    fonte = "a pesquisa do TJDFT"
    d = ler_objeto(rede.pedir("POST", f"{_TJDFT}/api/v1/pesquisa", aceita="application/json", json={
        "query": "", "termosAcessorios": [{"campo": "processo", "valor": numero}], "pagina": 0, "tamanho": MAX_ITENS}).dados, fonte)
    registros, total = d.get("registros"), d["hits"].get("value") if isinstance(d.get("hits"), dict) else None
    if not isinstance(registros, list) or type(total) is not int:
        raise formato(fonte)
    # O registro só traz o código da classe; o nome vem no resumo da busca, e só serve se for o mesmo para todos.
    classes = d["agregacoes"].get("classe") if isinstance(d.get("agregacoes"), dict) else None
    classe = limpo(classes[0].get("nome"), 200) if isinstance(classes, list) and len(classes) == 1 and isinstance(classes[0], dict) else ""
    itens = []
    for r in registros:
        if not isinstance(r, dict) or r.get("processo") != numero:
            continue
        acordao = r.get("base") == "acordaos"       # nas decisões, "ementa" é a decisão inteira, com o nome das partes
        x = montar_item(numero, "TJDFT", classe=classe, orgao=limpo(r.get("descricaoOrgaoJulgador"), 200), relator=limpo(r.get("nomeRelator"), 150),
                        julgado_em=dia_em_brasilia(r.get("dataJulgamento")), publicado_em=dia_em_brasilia(r.get("dataPublicacao")),
                        ementa=limpo(r.get("ementa")) if acordao else "", grau="2º grau" if acordao and not r.get("turmaRecursal") else "", link=_TJDFT)
        itens.append(em_segredo(x) if r.get("segredoJustica") else x)
    _exigir(bool(itens), total == 0, fonte)
    return itens


def tjpr(rede: Rede, numero: str) -> list[dict]:
    fonte, sessao = "a pesquisa do TJPR", rede.sessao()
    sessao.pedir("GET", _TJPR, aceita="text/html")
    pagina = ler_pagina(sessao.pedir("POST", f"{_TJPR}publico/pesquisa.do?actionType=pesquisar", aceita="text/html", formulario={
        "criterioPesquisa": "", "processo": numero, "idLocalPesquisa": "1", "ambito": "-1", "idsTipoDecisaoSelecionados": "-1",
        "segredoJustica": "pesquisar com", "iniciar": "Pesquisar"}).dados, fonte)
    itens, do_tribunal = [], 0
    for linha in pagina.iter("tr"):
        dados = linha.xpath("./td/div[contains(@class, 'juris-tabela-propriedades')]")
        if not dados or "cidh" in (linha.get("class") or "").split():      # a pesquisa traz junto decisões da Corte Interamericana
            continue
        do_tribunal += 1
        dados, tudo = dados[0], limpo(dados[0].text_content(), 1000)
        if numero not in tudo:
            continue
        ementa = limpo(" ".join(e.text_content() for e in linha.xpath("./td[2]//div[starts-with(@id, 'ementa')]")[:1]))
        x = montar_item(numero, "TJPR", orgao=campo(dados, "orgao julgador"), relator=campo(dados, "relator") or campo(dados, "relatora"),
                        julgado_em=data_iso(campo(dados, "data julgamento")), ementa=ementa if "(Acórdão)" in tudo else "", link=_TJPR)
        itens.append(em_segredo(x) if fala_de_segredo(f"{tudo} {ementa[:300]}") else x)
    if not itens:
        total = re.search(r"(\d[\d.]{0,12}) registro\(s\)(?! da Corte)", " ".join(pagina.text_content().split()))
        if do_tribunal or not total or (total[1] != "0" and not da_classe(pagina, "cidh")):
            raise formato(fonte)
    return itens


_PERGUNTA_TJBA = ("query filter($decisaoFilter: DecisaoFilter!, $pageNumber: Int!, $itemsPerPage: Int!) {filter(decisaoFilter: $decisaoFilter, pageNumber: $pageNumber, "
                  "itemsPerPage: $itemsPerPage) {decisoes {dataPublicacao relator {nome} orgaoJulgador {nome} classe {descricao} tipoDecisao ementa numeroProcesso} itemCount}}")


def tjba(rede: Rede, numero: str) -> list[dict]:
    fonte = "a pesquisa do TJBA"
    filtro = {"numeroRecurso": numero, "orgaos": [], "relatores": [], "classes": [], "dataInicial": None, "dataFinal": None, "segundoGrau": True, "turmasRecursais": True,
              "tipoAcordaos": True, "tipoDecisoesMonocraticas": True, "ordenadoPor": "dataPublicacao"}
    d = ler_objeto(rede.pedir("POST", _TJBA_API, aceita="application/json", maximo=_GRANDE, json={
        "operationName": "filter", "query": _PERGUNTA_TJBA, "variables": {"decisaoFilter": filtro, "pageNumber": 0, "itemsPerPage": MAX_ITENS}}).dados, fonte)
    r = d["data"].get("filter") if isinstance(d.get("data"), dict) else None
    if not isinstance(r, dict) or not isinstance(r.get("decisoes"), list) or type(r.get("itemCount")) is not int:
        raise formato(fonte)
    itens = []
    for x in r["decisoes"]:
        if not isinstance(x, dict) or x.get("numeroProcesso") != numero:
            continue
        orgao, texto = _de_dentro(x, "orgaoJulgador", "nome"), texto_do_html(x.get("ementa"))
        i = montar_item(numero, "TJBA", classe=_de_dentro(x, "classe", "descricao"), orgao=orgao, relator=_de_dentro(x, "relator", "nome"),
                        publicado_em=dia_em_brasilia(x.get("dataPublicacao")), ementa=so_a_ementa(texto) if x.get("tipoDecisao") == "ACORDAO" else "",
                        grau=grau(orgao), link=_TJBA)
        itens.append(em_segredo(i) if fala_de_segredo(texto[:5000]) else i)
    _exigir(bool(itens), r["itemCount"] == 0, fonte)
    return itens


def _de_dentro(x: dict, chave: str, nome: str) -> str:
    return limpo(x[chave].get(nome), 200) if isinstance(x.get(chave), dict) else ""


def tjes(rede: Rede, numero: str) -> list[dict]:
    """O tribunal guarda os acórdãos do PJe, as decisões das turmas recursais e o acervo antigo em bases separadas; a primeira que tem o processo responde."""
    fonte = "a pesquisa do TJES"
    for base in ("pje2g", "pje2g_mono", "legado"):
        d = ler_objeto(rede.pedir("GET", f"{_TJES}api/search?core={base}&q=%22{numero}%22&page=1&per_page={MAX_ITENS}", aceita="application/json",
                                  maximo=_GRANDE).dados, fonte)
        documentos, total = d.get("docs"), d.get("total")
        if not isinstance(documentos, list) or type(total) is not int or bool(total) != bool(documentos):
            raise formato(fonte)
        itens = [_do_tjes(x, numero, base) for x in documentos if isinstance(x, dict) and numero in str(x.get("nr_processo") or x.get("numero_processo_legado") or "")]
        if documentos and not any(isinstance(x, dict) and (x.get("nr_processo") or x.get("numero_processo_legado")) for x in documentos):
            raise formato(fonte)
        if itens:
            return itens
    return []


def _do_tjes(x: dict, numero: str, base: str) -> dict:
    if base == "legado":
        publicado = x.get("data_publicacao")
        orgao, relator, ementa = limpo(x.get("orgao_julgador"), 200), limpo(x.get("nome_desembargador"), 150), texto_do_html(x.get("conteudo_decisao_html"))
        datas = {"julgado_em": dia_em_brasilia(x.get("data_julgamento")), "publicado_em": dia_em_brasilia(publicado[0] if isinstance(publicado, list) and publicado else "")}
    else:           # a data de juntada não é a do julgamento nem a da publicação
        orgao, relator, ementa, datas = limpo(x.get("orgao_julgador"), 200), limpo(x.get("magistrado"), 150), limpo(x.get("ementa")), {}
    i = montar_item(numero, "TJES", classe=limpo(x.get("classe_judicial"), 200), orgao=orgao, relator=relator, ementa=limpo(ementa), grau=grau(orgao), link=_TJES, **datas)
    return em_segredo(i) if fala_de_segredo(ementa[:300]) else i


def tjap(rede: Rede, numero: str) -> list[dict]:
    fonte = "a pesquisa do TJAP"
    vazios = dict.fromkeys(("palavra_chave", "orgao_julgador", "ano", "origem", "numero_acordao", "numero_ano", "classe", "relator", "secretaria", "votacao", "busca_aproximada", "vogal"))
    d = ler_objeto(rede.pedir("POST", f"{_TJAP}api/busca-elastic", aceita="application/json", json=vazios | {"numero_cnj": numero, "palavras_exatas": False, "pagina": 1}).dados, fonte)
    achados, total = d.get("resultados"), d.get("total")
    if not isinstance(achados, list) or type(total) is not int:
        raise formato(fonte)
    itens = []
    for x in achados:
        if not isinstance(x, dict) or x.get("numero_cnj") != numero:
            continue
        orgao, ementa = limpo(x.get("secretaria"), 200), re.sub(r"^ementa ?[:.]? ?", "", texto_do_html(x.get("ementa")), flags=re.I)       # em orgao_julgador vem a comarca
        i = montar_item(numero, "TJAP", classe=limpo(x.get("classe"), 200), orgao=orgao, relator=sem_titulo(limpo(x.get("relator"), 150)), ementa=limpo(ementa), grau=grau(orgao),
                        publicado_em=data(str(x.get("data_publicacao") or "")[:10]), link=_TJAP)
        itens.append(em_segredo(i) if fala_de_segredo(ementa[:300]) else i)
    _exigir(bool(itens), total == 0 and not achados, fonte)
    return distintos(itens)


def tjmsp(rede: Rede, numero: str) -> list[dict]:
    """Cada resultado traz o acórdão inteiro em PDF, que não é lido. O campo do número é o de controle do tribunal: o número do CNJ vai como palavra."""
    fonte = "a pesquisa do TJMSP"
    r = rede.pedir("POST", _TJMSP_API, aceita="application/json, text/plain, */*", maximo=_GRANDE, json={
        "palavraChave": numero, "numeroFeito": "", "orgaoJulgador": "", "relator": "", "especie": "", "tema": "", "indices": [], "limit": 5, "offset": 0})
    achados = ler_objeto(b'{"itens": ' + r.dados + b"}", fonte).get("itens")
    if not isinstance(achados, list) or not all(isinstance(x, dict) and "numeroUnico" in x for x in achados):
        raise formato(fonte)
    itens = []
    for x in achados:
        if x.get("numeroUnico") != numero:          # os outros só citam o processo
            continue
        orgao, ementa = limpo(x.get("orgaoJulgador"), 200), " ".join(str(x.get("agrupamento") or x.get("ementa") or "").split())
        i = montar_item(numero, "TJMSP", classe=limpo(x.get("especie"), 200), orgao=orgao, relator=limpo(x.get("relator"), 150), grau=grau(orgao), link=_TJMSP,
                        julgado_em=passada(dia_de_ms(x.get("dataJulgamento"))), ementa=limpo(re.sub(r"^ementa ?[:.]? ?", "", ementa, flags=re.I)))
        itens.append(em_segredo(i) if x.get("sigiloso") is not False or fala_de_segredo(ementa[:300]) else i)
    return distintos(itens)


def tjpa(rede: Rede, numero: str) -> list[dict]:
    """O tribunal junta a cada acórdão um resumo feito por IA (tese, questão, análise). Não é texto oficial, e não sai daqui."""
    fonte = "a pesquisa do TJPA"
    d = ler_objeto(rede.pedir("POST", f"{_TJPA}bff/api/decisoes/buscar-por-numero-processo", aceita="application/json", maximo=_GRANDE, json={"numeroprocesso": numero}).dados, fonte)
    r = d.get("data")
    if not isinstance(r, dict) or not isinstance(r.get("content"), list) or type(r.get("totalElements")) is not int:
        raise formato(fonte)
    itens = []
    for x in r["content"]:
        if not isinstance(x, dict) or x.get("numeroprocesso") != numero:
            continue
        orgao, ementa = _de_dentro(x, "orgaojulgadorcolegiado", "nome"), " ".join(str(x.get("ementatextopuro") or "").split())
        gabinete = _de_dentro(x, "orgaojulgador", "nome")
        i = montar_item(numero, "TJPA", classe=_de_dentro(x, "classe", "nome"), orgao=orgao, relator=sem_titulo(gabinete) if sem_titulo(gabinete) != gabinete else "",
                        julgado_em=data(x.get("datajulgamento")), publicado_em=data(x.get("datapublicacao")), grau=grau(orgao), link=_TJPA,
                        ementa=limpo(re.sub(r"^ementa ?: ?", "", ementa, flags=re.I)) if sem_acento(str(x.get("tipo"))) == "acordao" else "")
        itens.append(em_segredo(i) if fala_de_segredo(ementa[:300]) else i)
    _exigir(bool(itens), r["totalElements"] == 0, fonte)
    return itens[:MAX_ITENS]


def tjpb(rede: Rede, numero: str) -> list[dict]:
    """A pesquisa só dá o começo do documento, com o nome das partes, e uma data que o site não diz de que é. Daí só sai a classe."""
    fonte, sessao = "a pesquisa do TJPB", rede.sessao()
    chave = ler_pagina(sessao.pedir("GET", _TJPB, aceita="text/html").dados, fonte).xpath("string(//meta[@name='_token']/@content)")
    if not chave:
        raise formato(fonte)
    campos = ("ementa", "inteiro_teor", "id_classe_judicial", "id_orgao_julgador", "id_relator", "dt_inicio", "dt_fim")
    d = ler_objeto(sessao.pedir("POST", f"{_TJPB}api/jurisprudencia/pesquisar", aceita="application/json", json={
        "_token": chave, "page": 1, "jurisprudencia": dict.fromkeys(campos, "") | {"nr_processo": numero, "nr_rocesso": numero, "id_origem": "8,2", "decisoes": False}}).dados, fonte)
    achados, total = d.get("hits"), d.get("total")
    if not isinstance(achados, list) or type(total) is not int:
        raise formato(fonte)
    itens = []
    for x in achados:
        if isinstance(x, dict) and x.get("numero_processo") == numero:
            classe = re.search(r"\bCLASSE: ?([^():\n]{3,120}?) ?\(\d", str(x.get("ementa") or ""))
            itens.append(montar_item(numero, "TJPB", classe=limpo(classe[1], 120) if classe else "", link=_TJPB))
    _exigir(bool(itens), total == 0, fonte)
    return itens


def tjpe(rede: Rede, numero: str) -> list[dict]:
    """Três passos: a página, a busca, que só conta os acórdãos e as decisões de um só relator, e a lista de um dos dois. Os nomes dos campos são lidos da página."""
    fonte, sessao, nome = "a pesquisa do TJPE", rede.sessao(), "formPesquisaJurisprudencia"
    formulario = next(iter(ler_pagina(sessao.pedir("GET", f"{_TJPE}consulta.xhtml", aceita="text/html").dados, fonte).xpath(f"//form[@id='{nome}']")), None)
    if formulario is None:
        raise formato(fonte)
    campos = {e.get("name"): e.get("value") or ("on" if e.get("type") == "checkbox" else "") for e in formulario.xpath(".//input[@name]") if e.get("type") not in ("button", "submit")
              and not (e.get("type") in ("radio", "checkbox") and e.get("checked") is None)} | {s.get("name"): "" for s in formulario.xpath(".//select[@name]")}
    caixa = next((e.get("name") for e in formulario.xpath(".//input[@type='text'][@name]") if re.fullmatch(rf"{nome}:j_id\d+", e.get("name"))), "")
    botao = next((m[1] for a in formulario.xpath(".//a[@onclick]") if a.text_content().strip() == "Pesquisar" and (m := _ACIONADO.search(a.get("onclick")))), "")
    if not caixa or not botao:
        raise formato(fonte)
    escolha = ler_pagina(sessao.pedir("POST", f"{_TJPE}consulta.xhtml", aceita="text/html", formulario=campos | {caixa: numero, botao: botao}).dados, fonte)
    contas = {sem_acento(" ".join(r[0].text_content().split())): r[1] for r in escolha.xpath("//form[@id='resultadoForm']//tr[count(td) = 2]")}
    if set(contas) != {"acordaos", "decisoes monocraticas"}:
        raise formato(fonte)
    for tipo, celula in contas.items():
        texto = " ".join(celula.text_content().split())
        if texto.lower().startswith("nenhum documento"):
            continue
        ligacao = next((m[1] for a in celula.xpath(".//a[@onclick]") if (m := _ACIONADO.search(a.get("onclick")))), "")
        if not ligacao or not re.match(r"\d+ documentos? encontrados?", texto, re.A):
            raise formato(fonte)
        estado = escolha.xpath("string(//form[@id='resultadoForm']//input[@name='javax.faces.ViewState']/@value)")
        lista = ler_pagina(sessao.pedir("POST", f"{_TJPE}escolhaResultado.xhtml", aceita="text/html", maximo=_GRANDE, formulario={
            "resultadoForm": "resultadoForm", ligacao: ligacao, "javax.faces.ViewState": estado}).dados, fonte)
        itens = [i for t in da_classe(lista, "tableDocumento") if (i := _do_tjpe(t, numero, tipo == "acordaos"))]
        _exigir(bool(itens), False, fonte)
        return itens[:MAX_ITENS]
    return []


_ACIONADO = re.compile(r"jsfcljs\(.{0,120}?\{'([\w:]{1,120})'")


def _do_tjpe(tabela: Any, numero: str, acordao: bool) -> dict | None:
    linhas = [" ".join(r.text_content().split()) for r in tabela.xpath(".//tr")]
    dados = {sem_acento(a): b for a, b in zip(linhas[::2], linhas[1::2])}
    if numero not in dados.get("processo", ""):
        return None
    orgao, ementa = limpo(dados.get("orgao julgador"), 200), dados.get("ementa", "")
    i = montar_item(numero, "TJPE", classe=limpo(dados.get("classe cnj"), 200), orgao=orgao, relator=limpo(dados.get("relator(a)"), 150), julgado_em=data(dados.get("data de julgamento")),
                    publicado_em=data(dados.get("data da publicacao/fonte", "")[:10]), ementa=limpo(ementa) if acordao else "", grau=grau(orgao), link=f"{_TJPE}consulta.xhtml")
    return em_segredo(i) if fala_de_segredo(f"{dados['processo']} {ementa[:300]}") else i


def tjrn(rede: Rede, numero: str) -> list[dict]:
    fonte = "a pesquisa do TJRN"
    d = ler_objeto(rede.pedir("POST", f"{_TJRN}api/pesquisar", aceita="application/json", maximo=_GRANDE, json={"page": 1, "usuario": {"matricula": "", "token": ""},
        "jurisprudencia": dict.fromkeys(("ementa", "inteiro_teor", "id_classe_judicial", "id_orgao_julgador", "id_relator", "id_colegiado", "id_juiz", "id_vara",
                                         "dt_inicio", "dt_fim", "origem", "decisoes", "jurisdicoes", "grau"), "") | {"nr_processo": numero, "sistema": "PJE"}}).dados, fonte)
    r = d.get("hits")
    if not isinstance(r, dict) or not isinstance(r.get("hits"), list) or type(r.get("total")) is not int:
        raise formato(fonte)
    itens = []
    for h in r["hits"]:
        x = h.get("_source") if isinstance(h, dict) else None
        if not isinstance(x, dict) or so_algarismos(str(x.get("numero_processo"))) != so_algarismos(numero):
            continue
        orgao, segundo = limpo(x.get("colegiado") or x.get("orgao_julgador"), 200), str(x.get("grau")) == "2"
        acordao = segundo and "acordao" in sem_acento(str(x.get("tipo_teor")))
        i = montar_item(numero, "TJRN", classe=limpo(x.get("classe_judicial"), 200), orgao=orgao, link=_TJRN, grau=(grau(orgao) if segundo else "1º grau"),
                        relator=limpo(x.get("magistrado"), 150) if segundo else "", ementa=limpo(texto_do_html(x.get("ementa"))) if acordao else "")
        itens.append(em_segredo(i) if x.get("sigiloso") else i)
    _exigir(bool(itens), r["total"] == 0, fonte)
    return itens[:MAX_ITENS]


def tjro(rede: Rede, numero: str) -> list[dict]:
    """Só as ementas. O site recusa o programa que diz que é programa e, depois de muitos pedidos seguidos, qualquer um: daí o nome de navegador e a pausa longa."""
    fonte = "a pesquisa do TJRO"
    d = ler_objeto(rede.pedir("POST", _TJRO_API, aceita="application/json", json={"from": 0, "size": MAX_ITENS, "sort": [{"_score": "desc"}], "fields": {
        "nr_processo": so_algarismos(numero), "query": "", "tipo.raw": ["EMENTA"], "ds_nome.raw": [], "ds_orgao_julgador.raw": [], "ds_orgao_julgador_colegiado.raw": [],
        "ds_classe_judicial.raw": []}}).dados, fonte)
    r = d.get("hits")
    if not isinstance(r, dict) or not isinstance(r.get("hits"), list) or not isinstance(r.get("total"), dict) or type(r["total"].get("value")) is not int:
        raise formato(fonte)
    itens = []
    for h in r["hits"]:
        x = h.get("_source") if isinstance(h, dict) else None
        if not isinstance(x, dict) or so_algarismos(str(x.get("nr_processo"))) != so_algarismos(numero):
            continue
        orgao, ementa = limpo(x.get("ds_orgao_julgador_colegiado") or x.get("ds_orgao_julgador"), 200), texto_do_html(x.get("ds_modelo_documento"))
        i = montar_item(numero, "TJRO", classe=limpo(x.get("ds_classe_judicial"), 200), orgao=orgao, relator=sem_titulo(limpo(x.get("nome_relator_acordao") or x.get("ds_nome"), 150)),
                        julgado_em=data(x.get("dtjulgamento")), publicado_em=data(str(x.get("dtpublicacao") or "")[:10]), grau=grau(orgao), link=_TJRO,
                        ementa=limpo(re.sub(r"^ementa ?[:.]? ?", "", ementa, flags=re.I)))
        itens.append(em_segredo(i) if x.get("nivel_sigilo_processo") or fala_de_segredo(ementa[:300]) else i)
    _exigir(bool(itens), r["total"]["value"] == 0, fonte)
    return distintos(itens)


def tjrs(rede: Rede, numero: str) -> list[dict]:
    fonte = "a pesquisa do TJRS"
    filtros = dict.fromkeys(("q_palavra_chave", "filtroComAExpressao", "filtroComQualquerPalavra", "filtroSemAsPalavras", "filtroClasseCnj", "assuntoCnj", "data_julgamento_de",
                             "data_julgamento_ate", "data_publicacao_de", "data_publicacao_ate"), "")
    filtros |= dict.fromkeys(("filtroTribunal", "filtroRelator", "filtroOrgaoJulgador", "filtroTipoProcesso"), "-1")
    d = ler_objeto(rede.pedir("POST", f"{_TJRS}ajax.php", aceita="application/json", maximo=_GRANDE, formulario={
        "action": "consultas_solr_ajax", "metodo": "buscar_resultados", "parametros": urlencode(filtros | {
            "aba": "jurisprudencia", "realizando_pesquisa": "1", "pagina_atual": "1", "conteudo_busca": "ementa_completa", "filtroNumeroProcesso": so_algarismos(numero),
            "facet": "on", "facet.sort": "index", "facet.limit": "index", "wt": "json", "ordem": "desc", "start": "0"})}).dados, fonte)
    r = d.get("response")
    if not isinstance(r, dict) or not isinstance(r.get("docs"), list) or type(r.get("numFound")) is not int:
        raise formato(fonte)
    itens = []
    for x in r["docs"]:
        if not isinstance(x, dict) or x.get("numero_processo") != so_algarismos(numero):
            continue
        orgao, ementa = limpo(x.get("orgao_julgador"), 200), x.get("ementa_completa")
        ementa = " ".join(str(ementa[0] if isinstance(ementa, list) and ementa else ementa or "").split())
        i = montar_item(numero, "TJRS", classe=limpo(x.get("tipo_processo") or x.get("nome_classe_cnj"), 200), orgao=orgao, relator=limpo(x.get("nome_relator"), 150),
                        julgado_em=passada(dia_em_brasilia(x.get("data_julgamento"))), publicado_em=passada(dia_em_brasilia(x.get("data_publicacao"))), grau=grau(orgao),
                        link=f"{_TJRS}?aba=jurisprudencia", ementa=limpo(ementa) if sem_acento(str(x.get("tipo_documento"))).startswith("acord") else "")
        itens.append(em_segredo(i) if x.get("ind_segredo_justica") != "N" or fala_de_segredo(ementa[:300]) else i)
    _exigir(bool(itens), r["numFound"] == 0, fonte)
    return itens[:MAX_ITENS]


def tjrr(rede: Rede, numero: str) -> list[dict]:
    """O nome da caixa de busca e o do botão mudam a cada versão da página: são lidos dela."""
    fonte, sessao = "a pesquisa do TJRR", rede.sessao()
    inicio = ler_pagina(sessao.pedir("GET", _TJRR, aceita="text/html").dados, fonte)
    form = next(iter(inicio.xpath("//form[@id='menuinicial']")), None)
    botao = form.xpath("string(.//button[@type='submit'][1]/@name)") if form is not None else ""
    estado = form.xpath("string(.//input[@name='javax.faces.ViewState']/@value)") if form is not None else ""
    if not botao or not estado:
        raise formato(fonte)
    campos = {c.get("name"): "" for c in form.xpath(".//input[@type='text'][@name]")} | {
        "menuinicial": "menuinicial", "menuinicial:numProcesso": numero, "menuinicial:tipoProcedimento": "", botao: "", "javax.faces.ViewState": estado}
    pagina = ler_pagina(sessao.pedir("POST", f"{_TJRR}index.xhtml", aceita="text/html", maximo=_GRANDE, formulario=campos).dados, fonte)
    linhas = pagina.xpath("//tbody[contains(@id, 'dataTablePesquisa_data')]/tr[.//*[contains(@class, 'docTitulo')]]")
    itens = []
    for linha in linhas:
        dados = {}
        for t in da_classe(linha, "docTitulo"):
            if t.getnext() is not None:
                dados.setdefault(sem_acento(" ".join(t.text_content().split())).rstrip(": "), " ".join(t.getnext().text_content().split()))
        processo, _, depois = re.sub(r"[.-](?=\d)", "", dados.get("processo", "")).partition(so_algarismos(numero))
        if so_algarismos(numero) not in so_algarismos(dados.get("processo", "")):
            continue
        orgao, ementa = limpo(dados.get("orgao julgador"), 200), dados.get("ementa", "")
        x = montar_item(numero, "TJRR", classe=processo.partition(" - ")[2].strip(), orgao=orgao, relator=limpo(dados.get("relator"), 150),
                        julgado_em=data(dados.get("data do julgamento")), publicado_em=data(dados.get("data da publicacao")), ementa=limpo(ementa), grau=grau(orgao), link=_TJRR)
        itens.append(em_segredo(x) if fala_de_segredo(f"{depois} {ementa[:300]}") else x)        # o aviso vem ao lado do número
    abas = _abas(pagina)
    if not itens and not linhas and abas.get("acordaos") == 0 and abas.get("decisao monocratica"):       # a página só abre a primeira aba
        return [montar_item(numero, "TJRR", grau="2º grau", link=_TJRR)]
    _exigir(bool(itens), not linhas and abas.get("acordaos") == abas.get("decisao monocratica") == 0, fonte)
    return itens[:MAX_ITENS]


def _abas(pagina: Any) -> dict[str, int]:
    """Quantos julgados há em cada aba do resultado: "Acórdãos (0)", "Decisões Monocráticas (3)"."""
    achadas = {}
    for a in pagina.xpath("//ul[contains(@class, 'nav-tabs') or @role='tablist']//li"):
        if m := re.fullmatch(r"\s*(.{4,40}?)\s*\((\d{1,3}(?:\.\d{3})*|\d{1,9})\)\s*", " ".join(a.text_content().split()), re.A):
            achadas.setdefault(sem_acento(m[1]), int(m[2].replace(".", "")))
    return achadas


def tjsc(rede: Rede, numero: str) -> list[dict]:
    """A pesquisa antiga do tribunal, que tem também os acórdãos de antes do eproc."""
    fonte = "a pesquisa do TJSC"
    vazios = ("q", "only_ementa", "frase", "excluir", "qualquer", "prox1", "prox2", "proxc", "datainicial", "datafinal", "juizProlator", "relator", "classe", "origem")
    pagina = ler_pagina(rede.pedir("GET", f"{_TJSC}buscaajax.do?categoria=acordaos&categoria=decmonos&categoria=recurso&categoria=acma&" + "&".join(f"{c}=" for c in vazios)
        + f"&sort=dtJulgamento+desc&ps={MAX_ITENS}&busca=avancada&pg=1&flapto=1&radio_campo=ementa&orgaoJulgador=todos&nuProcesso={numero}", aceita="text/html").dados, fonte)
    itens, achados = [], [x for x in da_classe(pagina, "resultados") if x.xpath(".//strong[starts-with(normalize-space(), 'Processo')]")]
    for x in achados:
        processo = campo(x, "processo")
        if numero not in processo:
            continue
        orgao, ementa = campo(x, "orgao julgador"), " ".join(" ".join(t.text_content() for t in x.xpath(".//textarea[starts-with(@id, 'text_ementa')]")[:1]).split())
        i = montar_item(numero, "TJSC", classe=campo(x, "classe"), orgao=orgao, relator=campo(x, "relator") or campo(x, "relatora"), julgado_em=data(campo(x, "julgado em")),
                        ementa=limpo(ementa) if "Acórdão" in processo else "", grau=grau(orgao), link=_TJSC)
        itens.append(em_segredo(i) if fala_de_segredo(f"{processo} {ementa[:300]}") else i)
    _exigir(bool(itens), not achados and "nao encontrou resultados" in " ".join(sem_acento(pagina.text_content()).split()), fonte)
    return itens


def tjto(rede: Rede, numero: str) -> list[dict]:
    """A busca é pelo texto, e acha também quem só cita o processo. A página abre a aba dos acórdãos; se eles não são do processo, abrem-se as outras que têm algo."""
    fonte, itens = "a pesquisa do TJTO", []
    abas: dict[str, int] = {}
    for aba, nome in ((1, "acordaos"), (2, "decisoes monocraticas"), (3, "sentencas")):
        if aba > 1 and not abas[nome]:
            continue
        pagina = ler_pagina(rede.pedir("GET", f"{_TJTO}consulta.php?q=%22{numero}%22" + (f"&type_minuta_selected={aba}" if aba > 1 else ""), aceita="text/html").dados, fonte)
        if aba == 1:
            abas = _abas(pagina)
        julgados = [x for x in da_classe(pagina, "panel-document") if da_classe(x, "label-processo")]
        if set(abas) != {"acordaos", "decisoes monocraticas", "sentencas"} or bool(julgados) != bool(abas[nome]):
            raise formato(fonte)
        itens += [_do_tjto(x, numero, aba) for x in julgados if numero in {" ".join(b.text_content().split()) for b in da_classe(x, "label-processo")}]
        if itens:
            break
    return itens[:MAX_ITENS]


def _do_tjto(x: Any, numero: str, aba: int) -> dict:
    dados = {sem_acento(" ".join(r[0].text_content().split())): limpo(r[1].text_content(), 200) for r in x.xpath(".//tr[count(td) = 2]")}
    texto = " ".join(" ".join(e.text_content() for e in da_classe(x, "content_ementa")[:1]).split())
    i = montar_item(numero, "TJTO", classe=dados.get("classe", ""), orgao=dados.get("competencia", ""), grau="1º grau" if aba == 3 else "2º grau", link=f"{_TJTO}consulta.php")
    if aba < 3:
        i |= {"relator": dados.get("relator") or dados.get("relatora", ""), "julgado_em": data(dados.get("data julgamento")), "ementa": so_a_ementa(texto) if aba == 1 else ""}
    return em_segredo(i) if fala_de_segredo(texto[:300]) else i


# ------------------------------------------------------------------ quem responde por cada número: "J.TR" → (nome da etapa, página para a pessoa, buscas)
Etapa = tuple[str, str, tuple[Busca, ...]]
_TNU = eproc("TNU")


def _do_tribunal(sigla: str, link: str, *buscas: Busca, nome: str = "") -> Etapa:
    return nome or f"pesquisa de jurisprudência do {sigla}", link, buscas


_DO_TRABALHO = ("pesquisas do TST e do Falcão, da Justiça do Trabalho", f"{_FALCAO}/pesquisa", (tst, falcao))
_MILITAR = ("pesquisa de jurisprudência do STM", _STM, (stm,))
PROPRIAS: dict[str, Etapa] = {
    "4.01": ("pesquisas de jurisprudência do CJF, que tem o TRF1, e da TNU", _CJF, (cjf, _TNU)),
    **{f"4.0{n}": (f"pesquisas de jurisprudência do TRF{n} e da TNU", link, (busca, _TNU)) for n, link, busca in (
        (2, f"{_EPROC['TRF2']}{_ACAO}pesquisar", eproc("TRF2")), (3, _TRF3, trf3), (4, f"{_EPROC['TRF4']}{_ACAO}pesquisar", eproc("TRF4")),
        (5, f"{_TRF5}pesquisa", trf5), (6, f"{_EPROC['TRF6']}{_ACAO}pesquisar", eproc("TRF6")))},
    **{f"5.{n:02d}": _DO_TRABALHO for n in range(25)}, "9.26": _do_tribunal("TJMSP", _TJMSP, tjmsp), **{f"7.{n:02d}": _MILITAR for n in range(13)},
    "8.01": _do_tribunal("TJAC", f"{_SAJ['TJAC']}cjsg/consultaCompleta.do", cjsg("TJAC")), "8.04": _do_tribunal("TJAM", f"{_SAJ['TJAM']}cjsg/consultaCompleta.do", cjsg("TJAM")),
    "8.03": _do_tribunal("TJAP", _TJAP, tjap), "8.05": _do_tribunal("TJBA", _TJBA, tjba), "8.07": _do_tribunal("TJDFT", _TJDFT, tjdft), "8.08": _do_tribunal("TJES", _TJES, tjes),
    "8.12": _do_tribunal("TJMS", f"{_SAJ['TJMS']}cjsg/consultaCompleta.do", cjsg("TJMS"), cjpg("TJMS"), nome="pesquisas do TJMS (acórdãos e sentenças)"),
    "8.14": _do_tribunal("TJPA", _TJPA, tjpa), "8.15": _do_tribunal("TJPB", _TJPB, tjpb), "8.16": _do_tribunal("TJPR", _TJPR, tjpr),
    "8.17": _do_tribunal("TJPE", f"{_TJPE}consulta.xhtml", tjpe),
    "8.19": _do_tribunal("TJRJ", f"{_EPROC['TJRJ']}{_ACAO}pesquisar", eproc("TJRJ"), nome="pesquisa do eproc do TJRJ"), "8.20": _do_tribunal("TJRN", _TJRN, tjrn),
    "8.21": _do_tribunal("TJRS", f"{_TJRS}?aba=jurisprudencia", tjrs), "8.22": _do_tribunal("TJRO", _TJRO, tjro),
    "8.23": _do_tribunal("TJRR", _TJRR, tjrr), "8.24": _do_tribunal("TJSC", _TJSC, eproc("TJSC"), tjsc, nome="pesquisas do TJSC (eproc e a antiga)"),
    "8.26": _do_tribunal("TJSP", f"{_SAJ['TJSP']}cjpg/", eproc("TJSP"), cjpg("TJSP"), nome="pesquisas do TJSP (sentenças e eproc)"), "8.27": _do_tribunal("TJTO", _TJTO, tjto),
}
