"""Súmulas, temas e incidentes pelo Banco Nacional de Precedentes do CNJ (VER-01): a consulta ao Pangea e a cópia que vem no programa.

A consulta fala com um servidor deste computador que imita o do CNJ, e os precedentes dele são inventados. A cópia é a de verdade: dela só se
conferem números e textos públicos.
"""
from __future__ import annotations

import json
import re

import pytest

from autospdf.consultas import pangea
from autospdf.consultas.cliente import Indisponivel
from autospdf.consultas.guarda import Guarda
from autospdf.consultas.rede import ErroConsulta
from autospdf.verificacao import tabelas
from autospdf.verificacao.citacoes import reconhecer
from autospdf.verificacao.conferencia import comparar, conferir
from autospdf.verificacao.modelo import Leitura, Trecho
from consultas_simuladas import BNP, BUSCA_BNP, FILTRO, Internet, Pronta, banco, precedente

FONTE = pangea.FONTES["precedente"]


@pytest.fixture
def internet():
    i = Internet()
    yield i
    i.fechar()


@pytest.fixture
def guarda():
    g = Guarda(None)
    yield g
    g.fechar()


@pytest.fixture
def perguntar(internet, guarda):
    def fazer(tribunal: str, especie: str, numero: int, *registros: dict, resposta: object = None) -> dict:
        if registros or resposta is not None:
            internet.rota("POST", BNP, BUSCA_BNP, banco(*registros) if resposta is None else resposta)
        consulta = FONTE.validar({"tribunal": tribunal, "especie": especie, "numero": numero})
        return FONTE.consultar(internet.rede(pangea.ENDERECOS, dormir=lambda s: None), guarda, consulta)
    return fazer


# ------------------------------------------------------------------ o pedido
def test_a_pergunta_leva_so_o_orgao_a_especie_e_o_numero(internet, perguntar):
    r = perguntar("STF", "RG", 9069, precedente("STF", "RG", 9069, situacao="Há repercussão geral. Leading case: transitado em julgado",
                                                questao="Inclusão do tributo inventado na base de cálculo. ", tese="O tributo não compõe a base."))
    assert [json.loads(p.corpo) for p in internet.pedidos] == [{"filtro": FILTRO | {"nr": "9069", "orgaos": ["STF"], "tipos": ["RG"]}}]
    item = r["itens"][0]
    assert (r["situacao"], len(r["itens"]), r["fonte"]["link"]) == ("encontrado", 1, "https://pangeabnp.pdpj.jus.br/")
    assert (item["questao"], item["tese"]) == ("Inclusão do tributo inventado na base de cálculo.", "O tributo não compõe a base.")
    assert item["situacao"] == "Há repercussão geral. Leading case: transitado em julgado" and item["nome"] == "Tema 9.069 da repercussão geral do STF"
    assert item["link"] == "https://pangeabnp.pdpj.jus.br/pesquisa?orgao=STF&tipo=RG&nr=9069" and "10/11/2026" in item["nota"]
    assert r["procurado"] == "Tema 9.069 da repercussão geral do STF, no Banco Nacional de Precedentes do CNJ"


@pytest.mark.parametrize("tribunal, sigla", [("TRF4", "TRF04"), ("TRT2", "TRT02"), ("TRT15", "TRT15"), ("TJDFT", "TJDF"), ("TJSP", "TJSP"), ("STJ", "STJ"), ("TST", "TST")])
def test_o_banco_escreve_a_sigla_de_alguns_tribunais_de_outro_jeito(internet, perguntar, tribunal, sigla):
    item = perguntar(tribunal, "IAC", 5, precedente(sigla, "IAC", 5, tese="Tese."))["itens"][0]
    assert item["tribunal"] == tribunal and item["nome"] == f"IAC 5 do {tribunal}" and f"orgao={sigla}&" in item["link"]


def test_a_mesma_pergunta_nao_sai_duas_vezes(internet, perguntar):
    primeira = perguntar("TNU", "PUIL", 7, precedente("TNU", "PUIL", 7, tese="Tese."))
    assert primeira["itens"][0]["nome"] == "Tema 7 da TNU" and perguntar("TNU", "PUIL", 7) == primeira and len(internet.pedidos) == 1


def test_uma_queda_passageira_do_servico_e_tentada_de_novo(internet, perguntar):
    vezes, bom = [], banco(precedente("TST", "IRR", 3, tese="Tese."))

    def caindo(p):
        vezes.append(1)
        return Pronta(b"", "text/html", 502) if len(vezes) == 1 else bom(p)
    assert perguntar("TST", "IRR", 3, resposta=caindo)["situacao"] == "encontrado" and len(vezes) == 2


@pytest.mark.parametrize("consulta", [
    {}, {"tribunal": "STF", "especie": "RG"}, {"tribunal": "STF", "especie": "RG", "numero": "69"}, {"tribunal": "STF", "especie": "RG", "numero": True},
    {"tribunal": "STF", "especie": "RG", "numero": 0}, {"tribunal": "STF", "especie": "RG", "numero": 100_000}, {"tribunal": "STF", "especie": "RG", "numero": 69, "x": 1},
    {"tribunal": "TJXX", "especie": "SUM", "numero": 1}, {"tribunal": "TRF7", "especie": "SUM", "numero": 1}, {"tribunal": "TRT25", "especie": "SUM", "numero": 1},
    {"tribunal": ["STF"], "especie": "RG", "numero": 1}, {"tribunal": "STF", "especie": "rg", "numero": 1}, {"tribunal": "STF", "especie": ["RG"], "numero": 1},
    {"tribunal": "TST", "especie": "SUM", "numero": 331}, {"tribunal": "TNU", "especie": "SUM", "numero": 1}, {"tribunal": "TSE", "especie": "SUM", "numero": 1},
    {"tribunal": "TJSP", "especie": "RG", "numero": 1}, {"tribunal": "STJ", "especie": "RR", "numero": 1}])
def test_o_que_o_banco_nao_tem_ou_nao_e_numero_nao_sai(consulta):
    with pytest.raises(ErroConsulta) as e:
        FONTE.validar(consulta)
    assert e.value.codigo == "pedido_invalido"


# ------------------------------------------------------------------ o texto
@pytest.mark.parametrize("campos", [
    {"questao": "O texto da súmula. ", "tese": "não informado"}, {"tese": "<p>O texto da <b>súmula</b>.</p><br>"}, {"questao": "", "tese": "O texto da súmula."}])
def test_o_texto_da_sumula_vem_em_campos_diferentes_conforme_o_tribunal(perguntar, campos):
    item = perguntar("STF", "SUM", 9473, precedente("STF", "SUM", 9473, situacao="APROVADO", **campos))["itens"][0]
    assert (item["texto"], item["situacao"], item["efeito"], item["nome"]) == ("O texto da súmula.", "Vigente", "", "Súmula 9.473 do STF")
    assert "questao" not in item and "tese" not in item


def test_o_que_o_banco_guarda_com_defeito_chega_limpo(perguntar):
    """Hífen opcional e marca de ordem não se veem, e aspas e travessão vêm às vezes com o código do Windows. "Não informada" é campo vazio."""
    item = perguntar("STF", "RG", 9010, precedente("STF", "RG", 9010, tese="\ufeffA inci\xaddência é \x93indevida\x94 \x96 salvo\x85 a lei\x81nova.",
        questao="Não informada."))["itens"][0]
    assert (item["tese"], item["questao"]) == ("A incidência é “indevida” – salvo… a lei nova.", "")
    assert comparar("A inci\xaddência do tributo inventado é indevida nesta operação", "A incidência do tributo inventado é indevida nesta operação")[0] == "igual"


@pytest.mark.parametrize("campo", ["situacao", "alertaSituacao", "questao", "tese", "textoEmenta"])
@pytest.mark.parametrize("valor", [5, ["Cancelado"], {"texto": "Cancelado"}, True])
def test_campo_de_texto_que_veio_de_outro_tipo_e_mudanca_de_formato(perguntar, campo, valor):
    with pytest.raises(ErroConsulta) as e:
        perguntar("STF", "RG", 9001, resposta={"total": 1, "resultados": [precedente("STF", "RG", 9001) | {campo: valor}]})
    assert e.value.codigo == "formato"


@pytest.mark.parametrize("tese", ["Tese jurídica superada pelo julgamento de outro tema.", "CANCELADO. A questão passou a outro tribunal.",
    "Cancelada a tese pela Resolução 9/2024.",
    "(Revisado pelo Pleno em 2024) A tese inventada.", "Tema em possível revisão de tese."])
def test_texto_que_fala_do_proprio_cancelamento_pede_leitura(perguntar, tese):
    """A situação do banco diz "julgado", e quem conta que a tese caiu é o texto dela."""
    assert perguntar("TJMG", "IRDR", 9001, precedente("TJMG", "IRDR", 9001, situacao="Julgado", tese=tese))["itens"][0]["efeito"] == "ressalva"
    c = conferida("IRDR 9.001 do TJMG", Fonte(precedente("TJMG", "IRDR", 9001, situacao="Julgado", tese=tese)))
    assert (c.situacao, codigos(c)) == ("atencao", ["ressalva"]) and dizeres(c) == "O próprio texto da fonte fala em cancelamento, superação ou revisão. Leia-o antes de usar."
    assert perguntar("TJMG", "IRDR", 9002, precedente("TJMG", "IRDR", 9002, situacao="Cancelado", tese=tese))["itens"][0]["efeito"] == "cancelado"


@pytest.mark.parametrize("tese", ["O contrato pode ser cancelado pelo consumidor.", "É devida a revisão da renda mensal.", "Superada a preliminar, admite-se a prova."])
def test_tese_que_trata_de_cancelamento_nao_e_ressalva(perguntar, tese):
    assert perguntar("TJMG", "IRDR", 9001, precedente("TJMG", "IRDR", 9001, situacao="Julgado", tese=tese))["itens"][0]["efeito"] == ""


def test_texto_que_o_banco_corta_na_origem_termina_em_reticencias(perguntar):
    longo = "Item da tese inventada. " * 170
    for bruto in (longo[:4000], longo[:3990] + "..."):
        item = perguntar("STF", "RG", 1000 + len(bruto), precedente("STF", "RG", 1000 + len(bruto), tese=bruto, questao="Curta..."))["itens"][0]
        assert item["tese"].endswith("…") and "..." not in item["tese"] and item["questao"] == "Curta..." and len(item["tese"]) > 3900


@pytest.mark.parametrize("especie, campos, efeito, situacao", [
    ("SUM", {"situacao": "Cancelado", "alertaSituacao": "cancelado"}, "cancelado", "Cancelado"), ("SUM", {"situacao": "Revogado"}, "cancelado", "Revogado"),
    ("SUM", {"situacao": "Superado"}, "superado", "Superado"), ("SUM", {"situacao": "ALTERADO"}, "alterado", "Alterada"), ("SUM", {"situacao": "Revisado"}, "alterado", "Revisado"),
    ("SUM", {"situacao": "Em revisão"}, "", "Em revisão"), ("SV", {"situacao": "PUBLICACAO_SUSPENSA"}, "suspenso", "Publicação suspensa"),
    ("RG", {"situacao": "Há repercussão geral. Leading case: afetado"}, "", "Há repercussão geral. Leading case: afetado"), ("SUM", {"situacao": None}, "", "")])
def test_o_que_a_situacao_do_banco_quer_dizer(perguntar, especie, campos, efeito, situacao):
    item = perguntar("STF", especie, 9001, precedente("STF", especie, 9001, tese="Texto.", **campos))["itens"][0]
    assert (item["efeito"], item["situacao"]) == (efeito, situacao)


def test_tema_do_stf_diz_o_processo_paradigma(perguntar):
    paradigma = [{"classe": 11880, "link": "https://portal.stf.jus.br/processos/detalhe.asp?incidente=1", "numero": "9000001"}]
    assert perguntar("STF", "RG", 9001, precedente("STF", "RG", 9001, tese="Tese.", processosParadigma=paradigma))["itens"][0]["processo"] == "ARE 9.000.001"
    assert "processo" not in perguntar("TNU", "PUIL", 9001, precedente("TNU", "PUIL", 9001, processosParadigma=paradigma))["itens"][0]
    for outro in ([], None, [{"classe": 99, "numero": "1"}], [{"classe": 1348, "numero": "x"}], ["x"], paradigma * 2):
        numero = 9100 + len(str(outro))
        item = perguntar("STF", "RG", numero, precedente("STF", "RG", numero, tese="Tese.", processosParadigma=outro))["itens"][0]
        assert item["processo"] == ("ARE 9.000.001" if outro == paradigma * 2 else "")


def test_orientacao_de_tribunal_regional(perguntar):
    item = perguntar("TRT4", "OJ", 9, precedente("TRT04", "OJ", 9, tese="Texto da orientação.", situacao="Vigente"))["itens"][0]
    assert (item["nome"], item["texto"]) == ("OJ 9 do TRT4", "Texto da orientação.")
    assert "que não tem orientações jurisprudenciais deste tribunal" in perguntar("TRT9", "OJ", 24)["procurado"]


def test_incidente_que_o_tribunal_nao_admitiu(perguntar):
    item = perguntar("TJMG", "IRDR", 12, precedente("TJMG", "IRDR", 12, situacao="Não admitido", alertaSituacao="não admitido", questao="Questão."))["itens"][0]
    assert (item["efeito"], item["tese"], item["questao"], item["nome"]) == ("nao_admitido", "", "Questão.", "IRDR 12 do TJMG")


def test_acao_do_controle_concentrado_traz_a_ementa_e_o_numero_vem_como_texto(internet, perguntar):
    acao = precedente("STF", "ADI", "9766", textoEmenta="Ementa: AÇÃO DIRETA INVENTADA.", textoDecisao="Falaram: a Dra. Fulana de Tal.", decisao="MERITO") | {"situacao": None}
    r = perguntar("STF", "ADI", 9766, acao)
    assert r["itens"][0]["ementa"] == "Ementa: AÇÃO DIRETA INVENTADA." and "Fulana" not in json.dumps(r, ensure_ascii=False) and r["itens"][0]["nome"] == "ADI 9.766"
    r = perguntar("STF", "ADI", 9767)
    assert r["situacao"] == "insuficiente" and "não tem todas as ações" in r["procurado"] and len(internet.pedidos) == 2


# ------------------------------------------------------------------ o que não aparece
@pytest.mark.parametrize("numeros, procurado, situacao, dizer", [
    (range(1, 21), 21, "nao_encontrado", "que vai até o número 20"),
    ([1, 2, 4], 3, "insuficiente", "onde a lista deste tribunal não está completa"), ([1, 2, 40], 41, "insuficiente", "onde a lista deste tribunal não está completa"),
    ([], 5, "insuficiente", "que não tem súmulas deste tribunal")])
def test_so_uma_lista_completa_permite_dizer_que_nao_foi_achado(internet, perguntar, numeros, procurado, situacao, dizer):
    outros = [precedente("TJPR", "SUM", 900, tese="De outro tribunal."), precedente("TJSP", "IRDR", 900, tese="De outra espécie.")]
    r = perguntar("TJSP", "SUM", procurado, *outros, *(precedente("TJSP", "SUM", n, tese="Texto.") for n in numeros))
    assert (r["situacao"], r["itens"]) == (situacao, []) and r["procurado"] == f"Súmula {procurado} do TJSP, no Banco Nacional de Precedentes do CNJ, {dizer}"
    assert json.loads(internet.pedidos[1].corpo)["filtro"] == FILTRO | {"ordenacao": "Nume-Desc", "orgaos": ["TJSP"], "tipos": ["SUM"]}


def test_o_que_o_banco_tem_do_tribunal_e_perguntado_uma_vez_so(internet, perguntar):
    perguntar("STF", "RG", 9001, *(precedente("STF", "RG", n, tese="Tese.") for n in range(1, 21)))
    perguntar("STF", "RG", 9002)
    perguntar("STF", "RG", 9001)
    assert [json.loads(p.corpo)["filtro"]["nr"] for p in internet.pedidos] == ["9001", "", "9002"]


@pytest.mark.parametrize("estranha", [
    "<html>em manutenção</html>", [], {}, {"total": 0}, {"total": 1, "resultados": []}, {"total": "1", "resultados": [precedente("STF", "RG", 9001)]},
    {"total": True, "resultados": [precedente("STF", "RG", 9001)]}, {"total": 1, "resultados": [precedente("STF", "RG", 9002)]},
    {"total": 1, "resultados": [precedente("STJ", "RG", 9001)]}, {"total": 1, "resultados": [precedente("STF", "SUM", 9001)]}, {"total": 1, "resultados": ["x"]},
    {"total": 0, "resultados": [precedente("STF", "RG", 9001)]}, {"total": 1, "resultados": [{"orgao": "STF", "tipo": "RG"}]}, {"total": -1, "resultados": []}])
def test_resposta_que_mudou_de_formato_e_erro_e_nunca_nao_encontrado(perguntar, guarda, estranha):
    with pytest.raises(ErroConsulta) as e:
        perguntar("STF", "RG", 9001, resposta=estranha)
    assert e.value.codigo == "formato" and guarda.obter("bnp:STF:RG:9001") is None


def test_lista_do_tribunal_em_outro_formato_tambem_e_erro(perguntar):
    vezes = []

    def sem_filtro(p):                         # o serviço passou a ignorar o filtro: vem um precedente de outro tribunal
        vezes.append(1)
        return {"total": 0, "resultados": []} if len(vezes) == 1 else {"total": 9000, "resultados": [precedente("TJPR", "SUM", 900)]}
    with pytest.raises(ErroConsulta) as e:
        perguntar("TJSP", "SUM", 5, resposta=sem_filtro)
    assert e.value.codigo == "formato"


# ------------------------------------------------------------------ o que o banco ainda não registra
def test_sumula_que_o_stf_cancelou_e_o_banco_ainda_mostra_como_vigente(perguntar):
    item = perguntar("STF", "SV", 9, precedente("STF", "SV", 9, situacao="APROVADO", questao="Texto de 2008.", tese="não informado"))["itens"][0]
    assert (item["efeito"], item["situacao"], item["texto"]) == ("cancelado", "Cancelada", "Texto de 2008.")
    assert "PSV 60" in item["nota"] and "banco do CNJ ainda" in item["nota"] and item["link"] == "https://portal.stf.jus.br/jurisprudencia/sumariosumulas.asp?base=26"


def test_quando_o_banco_registra_o_cancelamento_a_anotacao_deixa_de_valer(perguntar):
    item = perguntar("STF", "SV", 9, precedente("STF", "SV", 9, situacao="Cancelado", questao="Texto.", tese="não informado"))["itens"][0]
    assert item["efeito"] == "cancelado" and "ainda" not in item["nota"] and "pangeabnp" in item["link"]


def test_sumula_vinculante_que_o_banco_ainda_nao_tem(internet, perguntar):
    item = perguntar("STF", "SV", 63, precedente("STF", "SV", 62, questao="Outra."))["itens"][0]
    assert item["texto"].startswith("O tráfico privilegiado") and item["efeito"] == "" and "PSV 125" in item["nota"] and len(internet.pedidos) == 1
    r = perguntar("STF", "SV", 64)
    assert r["situacao"] == "insuficiente" or r["procurado"].endswith("que vai até o número 63")


def test_a_anotacao_nao_esconde_o_que_o_banco_registrar_depois(perguntar):
    item = perguntar("STF", "SV", 63, precedente("STF", "SV", 63, situacao="Cancelado", questao="O texto que o banco passou a ter."))["itens"][0]
    assert (item["efeito"], item["texto"]) == ("cancelado", "O texto que o banco passou a ter.") and "PSV 125" not in item["nota"]


# ------------------------------------------------------------------ a cópia do banco que vem no programa
def test_a_copia_tem_a_lista_inteira_do_stf():
    temas = [tabelas.precedente("STF", "RG", n) for n in range(1, 1511)]
    assert all(r["situacao"] == "encontrado" and r["itens"][0]["questao"] and re.fullmatch(r"(?:RE|ARE|AI) [\d.]+", r["itens"][0]["processo"]) for r in temas)
    sumulas = [n for n in range(1, 737) if tabelas.precedente("STF", "SUM", n)["situacao"] != "encontrado"]
    assert sumulas == [152, 274] and all(tabelas.precedente("STF", "SUM", n)["itens"][0]["texto"] for n in range(1, 737) if n not in sumulas)
    assert all(tabelas.precedente("STF", "SV", n)["itens"][0]["texto"] for n in range(1, 64))
    assert (tabelas.precedente("STF", "RG", 1511)["situacao"], tabelas.precedente("STF", "SUM", 737)["situacao"]) == ("nao_encontrado", "nao_encontrado")
    assert tabelas.precedente("STF", "SUM", 152)["situacao"] == "insuficiente"


@pytest.mark.parametrize("tribunal, especie, numero, trecho", [
    ("STF", "RG", 69, "O ICMS não compõe a base de cálculo"), ("STF", "SUM", 473, "A administração pode anular seus próprios atos"),
    ("STF", "SUM", 283, "decisão recorrida assenta em mais de um fundamento suficiente"), ("STF", "SV", 10, "cláusula de reserva de plenário"),
    ("TST", "IRR", 23, "13.467/2017"), ("TNU", "PUIL", 208, "PPP"), ("TJSP", "SUM", 38, "curador especial"), ("TRT4", "OJ", 6, "redirecionamento")])
def test_textos_conhecidos_da_copia(tribunal, especie, numero, trecho):
    item = tabelas.precedente(tribunal, especie, numero)["itens"][0]
    assert trecho.lower() in " ".join((item.get("texto", ""), item.get("tese", ""), item.get("questao", ""))).lower()


def test_a_copia_diz_de_quando_e_e_responde_no_formato_do_banco(perguntar):
    r = tabelas.precedente("TJMG", "IRDR", 12)
    assert r["origem"] == {"nome": pangea.NOME, "link": pangea.LINK, "em": tabelas.FONTES["precedente"]["em"], "internet": False}
    dia = "/".join(reversed(r["origem"]["em"].split("-")))
    assert r["procurado"] == f"IRDR 12 do TJMG, na cópia de {dia} do Banco Nacional de Precedentes do CNJ"
    item = r["itens"][0]
    viva = perguntar("TJMG", "IRDR", 12, precedente("TJMG", "IRDR", 12, situacao=item["situacao"], questao=item["questao"], tese=item["tese"]))
    assert set(viva) | {"origem"} == set(r) and set(viva["itens"][0]) == set(item) and viva["itens"][0]["link"] == item["link"]


@pytest.mark.parametrize("consulta, resultado", [
    (("TJRJ", "SUM", 330), "insuficiente"), (("TJSP", "SUM", 9999), "nao_encontrado"), (("TJPE", "SUM", 9999), "insuficiente"), (("STF", "ADI", 5766), None),
    (("STJ", "SUM", 7), None), (("TNU", "SUM", 2), None), (("TSE", "SUM", 2), None), (("STF", "IRDR", 2), None)])
def test_o_que_a_copia_sabe_dizer_de_cada_lista(consulta, resultado):
    r = tabelas.precedente(*consulta)
    assert (r and r["situacao"]) == resultado


def test_os_textos_da_copia_vieram_limpos():
    itens = [x for lista in tabelas._dados("precedentes_bnp.json.gz")["itens"].values() for x in lista.values()]
    textos = [v for x in itens for k, v in x.items() if k in ("questao", "tese")]
    assert len(itens) == tabelas.FONTES["precedente"]["ultimo"] > 5900 and max(map(len, textos)) <= pangea.MAX_TEXTO
    assert not [t[:80] for t in textos if re.search(r"(?i)</?[a-z]+[ >]|&[a-z]+;|&#\d+;|[\x00-\x1f\x7f-\x9f\xad\ufeff]|^não informad[oa]\.?$", t)]
    assert {x.get("efeito", "") for x in itens} == {"", "cancelado", "nao_admitido", "superado", "suspenso", "alterado", "ressalva"}
    assert tabelas.precedente("TST", "IRR", 13)["itens"][0]["efeito"] == "ressalva"


def test_o_processo_paradigma_leva_ao_tema():
    """O AI tem numeração própria no STF: o RE com o mesmo número é outro processo. O ARE e o RE dividem a mesma, e o ARE provido vira RE."""
    assert [tabelas.tema_do_processo(*p) for p in (("RE", 574706), ("ARE", 1121633), ("RE", 1121633), ("AI", 791292), ("RE", 631240))] == [69, 1046, 1046, 339, 350]
    assert [tabelas.tema_do_processo(*p) for p in (("RE", 791292), ("AI", 574706), ("RE", 999999999), ("HC", 574706))] == [None] * 4


# ------------------------------------------------------------------ a conferência das citações
class Fonte:
    """No lugar do serviço de consultas: só o banco responde, com o que `banco` tem, ou com a exceção dada. A pesquisa do STF está fora do ar."""

    def __init__(self, *registros: dict, erro: Exception | None = None) -> None:
        self.registros, self.erro, self.pedidos = {(x["orgao"], x["tipo"], int(x["nr"])): x for x in registros}, erro, []

    def __call__(self, fonte: str, consulta: dict) -> dict:
        if fonte == "acordao_stf":
            raise Indisponivel("indisponivel", "a fonte não respondeu")
        assert fonte == "precedente", fonte
        self.pedidos.append(tuple(consulta.values()))
        if self.erro:
            raise self.erro
        FONTE.validar(consulta)
        t, e, n = consulta["tribunal"], consulta["especie"], consulta["numero"]
        x = self.registros.get((pangea._SIGLAS[t], e, n))
        numeros = [k[2] for k in self.registros if k[:2] == (pangea._SIGLAS[t], e)]
        return pangea.resultado(t, e, n, pangea.registro(x) if x else None, len(numeros), max(numeros, default=0))


def conferidas(texto: str, consultar=None) -> list:
    achadas = reconhecer(Leitura("texto", [Trecho(texto)]))
    conferir(achadas, consultar, processos=False)
    return achadas


def conferida(texto: str, consultar=None):
    achadas = conferidas(texto, consultar)
    assert len(achadas) == 1, [c.chave for c in achadas]
    return achadas[0]


def codigos(c) -> list[str]:
    return [o["codigo"] for o in c.observacoes]


def dizeres(c) -> str:
    return " ".join(o["texto"] for o in c.observacoes)


@pytest.mark.parametrize("texto, nome", [
    ("Súmula 473 do STF", "Súmula 473 do STF"), ("Súmula Vinculante 10", "Súmula Vinculante 10"), ("Tema 69 da repercussão geral", "Tema 69 da repercussão geral do STF"),
    ("Tema 208 da TNU", "Tema 208 da TNU"), ("Tema 23 do TST", "Tema 23 do TST"), ("Tema 28 do IRDR do TJSP", "IRDR 28 do TJSP"), ("IAC 5 do STJ", "IAC 5 do STJ"),
    ("Súmula 38 do TJSP", "Súmula 38 do TJSP"), ("OJ 6 do TRT4", "OJ 6 do TRT4"), ("RE 574.706", "Tema 69 da repercussão geral do STF")])
def test_sem_internet_a_copia_confirma(texto, nome):
    c = conferida(texto)
    assert c.situacao == "confere" and c.oficial["nome"] == nome and c.fonte["nome"] == pangea.NOME and c.fonte["internet"] is False
    assert c.link.startswith("https://pangeabnp.pdpj.jus.br/pesquisa?orgao=")


def test_com_internet_a_resposta_e_a_do_banco_e_so_o_identificador_sai():
    f = Fonte(precedente("STF", "RG", 69, questao="Questão de hoje.", tese="Tese de hoje."))
    c = conferida("Tema 69 do STF", f)
    assert f.pedidos == [("STF", "RG", 69)] and c.oficial["tese"] == "Tese de hoje." and c.fonte["internet"] is True


@pytest.mark.parametrize("erro", [Indisponivel("indisponivel", "a fonte não respondeu"), Indisponivel("desligada", "desligada")])
def test_quando_o_banco_nao_responde_vale_a_copia(erro):
    c = conferida("Tema 69 do STF", Fonte(erro=erro))
    assert c.situacao == "confere" and c.fonte["internet"] is False


def test_o_que_o_banco_deixou_de_mostrar_e_a_copia_tem_continua_achado():
    assert conferida("Tema 1.046 do STF", Fonte(precedente("STF", "RG", 1510))).fonte["internet"] is False


@pytest.mark.parametrize("texto, registro, codigo, dizer", [
    ("Súmula 9.001 do STF", {"situacao": "Cancelado"}, "cancelada", "Foi cancelada pelo tribunal."),
    ("Súmula 9.001 do STF", {"situacao": "Superado"}, "superada", "O tribunal a considera superada."),
    ("Súmula Vinculante 9.001", {"situacao": "PUBLICACAO_SUSPENSA"}, "suspensa", "O tribunal suspendeu a publicação dela."),
    ("Súmula 9.001 do STF", {"situacao": "ALTERADO"}, "alterada", "O tribunal mudou a redação."),
    ("Tema 9.001 do STF", {"situacao": "Cancelado"}, "cancelado", "O tema foi cancelado pelo tribunal."),
    ("Tema 9.001 da TNU", {"situacao": "Revisado"}, "alterada", "O tribunal reviu a tese deste tema."),
    ("IRDR 9.001 do TJMG", {"situacao": "Não admitido"}, "nao_admitido", "O tribunal não admitiu este incidente."),
    ("IRDR 9.001 do TJMG", {"situacao": "Cancelado"}, "cancelado", "O incidente foi cancelado pelo tribunal."),
    ("IRDR 9.001 do TJMG", {"situacao": "Superado"}, "superado", "O tribunal considera superado este incidente."),
    ("Tema 9.001 da TNU", {"situacao": "PUBLICACAO_SUSPENSA"}, "suspenso", "O tribunal suspendeu a publicação deste tema.")])
def test_situacao_que_pede_atencao(texto, registro, codigo, dizer):
    chave = reconhecer(Leitura("texto", [Trecho(texto)]))[0].chave.split(":")
    orgao, tipo = {"SV": ("STF", "SV")}.get(chave[1]) or (chave[1], {"sumula": "SUM", "tema": {"STF": "RG", "TNU": "PUIL"}.get(chave[1], "IRDR")}[chave[0]])
    c = conferida(texto, Fonte(precedente(orgao, tipo, 9001, questao="Questão.", tese="Texto.", **registro)))
    assert (c.situacao, codigos(c)) == ("atencao", [codigo]) and dizer in dizeres(c)


def test_sumula_vinculante_cancelada_e_a_mais_nova_sem_internet():
    c = conferida("Súmula Vinculante 9")
    assert c.situacao == "atencao" and codigos(c) == ["cancelada"] and "PSV 60" in c.oficial["nota"]
    achadas = reconhecer(Leitura("texto", [Trecho("Súmula Vinculante 63: “O tráfico privilegiado (art. 33, § 4º, da Lei 11.343/2006) não configura crime hediondo”.")]))
    conferir(achadas, None, processos=False)
    assert achadas[0].citado and [c.situacao for c in achadas] == ["confere", "confere"]


@pytest.mark.parametrize("texto, situacao, dizer", [
    ("Súmula 737 do STF", "nao_encontrada", "Não foi achada. Procurado: Súmula 737 do STF, na cópia de"), ("Súmula 737 do STF", "nao_encontrada", "que vai até o número 736"),
    ("Tema 1.999 do STF", "nao_encontrada", "Não foi achado."), ("Tema 1.999 do STF", "nao_encontrada", "Se for mais recente que a lista, confira na página do tribunal."),
    ("Súmula 330 do TJRJ", "nao_conferida", "que não tem súmulas deste tribunal. Confira na página do tribunal."),
    ("Súmula 152 do STF", "nao_conferida", "onde a lista deste tribunal não está completa"),
    ("OJ 24 do TRT9", "nao_conferida", "que não tem orientações jurisprudenciais deste tribunal"),
    ("Precedente Normativo 5 do TRT15", "nao_conferida", "O programa não tem fonte para conferir precedentes normativos do TRT15."),
    ("Tema 5 do TSE", "nao_conferida", "O programa não tem fonte para conferir os temas do TSE."),
    ("IRDR 5 do STJ", "nao_conferida", "O programa não tem fonte para conferir os IRDR do STJ.")])
def test_o_que_nao_esta_na_copia(texto, situacao, dizer):
    c = conferida(texto)
    assert c.situacao == situacao and dizer in dizeres(c)


def test_tema_zero_e_erro():
    for texto in ("Tema 0 do STF", "Tema 0 do STJ", "OJ 0 do TRT4"):
        assert codigos(conferida(texto)) == ["numero_zero"], texto


def test_numero_que_nao_cabe_no_banco_nao_sai():
    f = Fonte()
    assert conferida("Tema 123456 do STF", f).situacao == "nao_encontrada" and f.pedidos == []


def test_texto_da_sumula_do_stf_e_comparado():
    certa = "A administração pode anular seus próprios atos, quando eivados de vícios que os tornam ilegais, porque deles não se originam direitos"
    assert conferida(f"Súmula 473 do STF: “{certa}”").situacao == "confere"
    c = conferida(f"Súmula 473 do STF: “{certa.replace('não se', 'se')}”")
    assert c.situacao == "atencao" and codigos(c) == ["texto_diverge"]


def test_textos_trocados_entre_duas_sumulas_sao_apontados():
    """Cada texto existe em uma das duas, mas não na que o documento diz. "Arts. 505 e 507: “…”" é outra coisa: um texto só para as duas."""
    cinco, sete = "A simples interpretação de cláusula contratual não enseja recurso especial.", "A pretensão de simples reexame de prova não enseja recurso especial."
    trocadas = conferidas(f"Súmula 7 do STJ: “{cinco}” E também a Súmula 5 do STJ: “{sete}”")
    assert {c.chave: (c.situacao, codigos(c)) for c in trocadas} == dict.fromkeys(("sumula:STJ:5", "sumula:STJ:7"), ("atencao", ["texto_diverge"]))
    uma_certa = conferidas(f"Súmula 7 do STJ: “{sete}” E também a Súmula 5 do STJ: “{sete}”")
    assert {c.chave: c.situacao for c in uma_certa} == {"sumula:STJ:7": "confere", "sumula:STJ:5": "atencao"}
    assert [c.situacao for c in conferidas(f"Súmulas 5 e 7 do STJ: “{sete}”")] == ["confere", "confere"]


def test_banco_que_responde_sem_o_texto_usa_o_da_copia():
    certa = "A administração pode anular seus próprios atos, quando eivados de vícios que os tornam ilegais, porque deles não se originam direitos"
    f = Fonte(precedente("STF", "SUM", 473, situacao="APROVADO"))
    c = conferida(f"Súmula 473 do STF: “{certa}”", f)
    assert c.situacao == "confere" and c.fonte["internet"] is True and c.oficial["texto"].startswith("A administração") and "O texto é o da cópia" in c.oficial["nota"]
    assert conferida(f"Súmula 473 do STF: “{certa.replace('não se', 'se')}”", f).situacao == "atencao"
    c = conferida("Tema 69 do STF", Fonte(precedente("STF", "RG", 69, situacao="Cancelado")))
    assert c.situacao == "atencao" and c.oficial["questao"] and "tese" not in c.oficial, "a tese antiga não pode parecer a de um tema que caiu"


def test_citacao_achada_sem_texto_na_fonte_nao_confirma_o_citado():
    f = Fonte(precedente("STF", "RG", 9001), precedente("STF", "SUM", 9001))
    for texto in ("Tema 9.001 do STF", "Súmula 9.001 do STF"):
        c = conferida(f"{texto}: “É inconstitucional a cobrança do tributo inventado sobre a operação.”", f)
        assert (c.situacao, codigos(c)) == ("nao_conferida", ["texto_sem_fonte"]), texto
        assert conferida(texto, f).situacao == "confere"


def test_tema_ja_julgado_sem_a_tese_na_fonte():
    """"Ainda não tem tese" é outra coisa: este já foi julgado, e é a fonte que não mostra."""
    for situacao in ("Há repercussão geral. Leading case: transitado em julgado", "Não há repercussão geral", "Acórdão publicado"):
        f = Fonte(precedente("STF", "RG", 9001, questao="Saber se o tributo inventado incide sobre a operação.", situacao=situacao))
        c = conferida("Tema 9.001 do STF: “É inconstitucional a cobrança do tributo inventado sobre a operação.”", f)
        assert (c.situacao, codigos(c)) == ("nao_conferida", ["tese_nao_registrada"]) and "Este tema já foi julgado, mas a fonte não mostra o texto da tese" in dizeres(c), situacao
    f = Fonte(precedente("TJMG", "IRDR", 9001, questao="Saber se o tributo inventado incide sobre a operação.", situacao="Em julgamento"))
    assert codigos(conferida("IRDR 9.001 do TJMG: “É inconstitucional a cobrança do tributo inventado sobre a operação.”", f)) == ["sem_tese"]


def test_tese_atribuida_a_tema_do_stf_que_ainda_nao_tem_tese():
    f = Fonte(precedente("STF", "RG", 9001, questao="Saber se o tributo inventado incide sobre a operação.", situacao="Há repercussão geral. Leading case: afetado"))
    assert codigos(conferida("Tema 9.001 do STF: “É inconstitucional a cobrança do tributo inventado sobre a operação.”", f)) == ["sem_tese"]


def test_tema_do_tribunal_que_pode_ser_de_dois_incidentes():
    irdr, iac = precedente("TJSC", "IRDR", 9001, questao="Do IRDR.", tese="A tese do incidente de demandas repetitivas é esta aqui."), \
        precedente("TJSC", "IAC", 9001, questao="Do IAC.", tese="A tese do incidente de assunção de competência é esta outra.")
    c = conferida("Tema 9.001 do TJSC", Fonte(irdr, iac))
    assert c.situacao == "confere" and c.oficial["nome"] == "IRDR 9.001 do TJSC" and "O tribunal também tem o IAC 9.001." in c.oficial["nota"]
    c = conferida("Tema 9.001 do TJSC: “A tese do incidente de assunção de competência é esta outra.”", Fonte(irdr, iac))
    assert c.situacao == "confere" and c.oficial["nome"] == "IAC 9.001 do TJSC" and "O tribunal também tem o IRDR 9.001." in c.oficial["nota"]
    assert conferida("Tema 9.001 do TJSC", Fonte(iac)).oficial["nome"] == "IAC 9.001 do TJSC"
    c = conferida("Tema 9.999 do TJSC", Fonte(*(precedente("TJSC", "IRDR", n) for n in range(1, 30)), iac))
    assert c.situacao == "nao_conferida" and "Procurado: IRDR 9.999 e IAC 9.999 do TJSC, no Banco Nacional de Precedentes do CNJ. Confira" in dizeres(c)
    assert "Procurado: IRDR 9.999 e IAC 9.999 do TJSC, na cópia de " in dizeres(conferida("Tema 9.999 do TJSC"))


def test_dois_incidentes_de_mesmo_numero_com_destinos_diferentes():
    de_um, de_outro = "A tese do incidente de demandas repetitivas é esta aqui.", "A tese do incidente de assunção de competência é esta outra."
    irdr, iac = precedente("TJSC", "IRDR", 9001, tese=de_um, situacao="Cancelado"), precedente("TJSC", "IAC", 9001, tese=de_outro)
    c = conferida("Tema 9.001 do TJSC", Fonte(irdr, iac))
    assert (c.situacao, codigos(c)) == ("nao_conferida", ["incidente_nao_indicado"])
    assert dizeres(c) == "O documento não diz se é o IRDR 9.001 ou o IAC 9.001. Na fonte, só o IRDR 9.001 aparece como cancelado."
    assert codigos(conferida(f"Tema 9.001 do TJSC: “{de_um}”", Fonte(irdr, iac))) == ["cancelado"], "o texto diz qual é"
    assert conferida(f"Tema 9.001 do TJSC: “{de_outro}”", Fonte(irdr, iac)).situacao == "confere"
    valem = Fonte(precedente("TJSC", "IRDR", 9001, tese=de_um), iac)
    assert conferida(f"Tema 9.001 do TJSC: “{de_um}” E mais adiante, no Tema 9.001 do TJSC: “{de_outro}”", valem).situacao == "confere", "um texto de cada"


def test_so_se_pergunta_pelos_incidentes_que_o_tribunal_manda_ao_banco():
    f = Fonte()
    conferida("Tema 5 do STM", f)
    assert {p[:2] for p in f.pedidos} == {("STM", "IRDR")}


def test_incidente_que_o_tribunal_da_frase_nao_tem_pode_ser_de_outro():
    c = conferida("O TJSP, no IRDR 9.999, decidiu.")
    assert (c.situacao, codigos(c)) == ("nao_conferida", ["tribunal_nao_indicado"])
    assert dizeres(c) == "O documento fala do TJSP, e a lista desse tribunal não tem este incidente. Veja se não é de outro tribunal."
    assert conferida("IRDR 9.999 do TJSP").situacao == "nao_encontrada"


# ------------------------------------------------------------------ citação que não diz o tribunal
def candidatos(c) -> list[str]:
    return [x["tribunal"] for x in c.oficial["candidatos"]]


def test_tema_sem_tribunal_mostra_os_que_tem_o_numero():
    c = conferida("A tese do Tema 1.046 foi aplicada.")
    assert (c.situacao, codigos(c), candidatos(c)) == ("nao_conferida", ["tribunal_nao_indicado"], ["STF", "STJ"])
    assert dizeres(c) == "O documento não diz com clareza de que tribunal é o tema. Há tema com este número em: STF, STJ."
    stf, stj = c.oficial["candidatos"]
    assert stf["texto"].startswith("São constitucionais os acordos") and stf["situacao"] == "" and "honorários" in stj["texto"] and stj["situacao"] == "cancelado"
    c = conferida("A tese do Tema 1.046: “São constitucionais os acordos e as convenções coletivos que, ao considerarem a adequação setorial negociada”")
    assert c.situacao == "nao_conferida" and "O texto citado é o do tema do STF." in dizeres(c)
    assert candidatos(conferida("A tese do Tema 21 foi aplicada.")) == ["STF", "STJ", "TST", "TNU"]
    assert dizeres(conferida("A tese do Tema 9.999 foi aplicada.")) == "O documento não diz com clareza de que tribunal é o tema."


def test_o_tribunal_local_da_frase_entra_entre_os_candidatos():
    """"O TJPR seguiu o Tema 5" pode ser do IRDR dele ou de um tema de Brasília."""
    achadas = reconhecer(Leitura("texto", [Trecho("O TJPR seguiu o Tema 5 e o Tema 1.076.")]))
    conferir(achadas, None, processos=False)
    assert [candidatos(c) for c in achadas] == [["STF", "STJ", "TST", "TNU", "TJPR"], ["STF", "STJ"]] and {c.situacao for c in achadas} == {"nao_conferida"}
    c = conferida("Acórdão do TJSP (Súmula 7) inadmitiu o recurso.")
    assert c.situacao == "nao_conferida" and candidatos(c) == ["STJ", "TST", "STF", "STF, vinculante", "TJSP"]


def test_candidato_que_ja_nao_vale_diz_isso():
    c = conferida("O TRF6 seguiu o Tema 5.")
    assert {x["tribunal"]: x["situacao"] for x in c.oficial["candidatos"]}["TRF6"] == "não admitido"


def test_tribunal_que_nao_manda_a_lista_ao_banco_nao_e_lista_sem_o_numero():
    c = conferida("TJRJ, Súmula 297 aplicada ao banco.")
    assert c.situacao == "nao_conferida" and candidatos(c) == ["STJ", "TST", "STF"] and (c.rotulo, c.link) == ("Súmula 297 do TJRJ", tabelas.pagina_do_tribunal("TJRJ"))
    assert dizeres(c) == "O documento fala do TJRJ, e não deu para conferir a súmula desse tribunal. Confira na página dele. Há súmula com este número em: STJ, TST, STF."
    c = conferida("O TJMG, no Tema 1.046, decidiu.")
    assert dizeres(c).startswith("O documento fala do TJMG, e não deu para conferir o tema desse tribunal.") and candidatos(c) == ["STF", "STJ"]


def test_tema_que_a_lista_do_tribunal_da_frase_nao_tem():
    c = conferida("O TST, no Tema 1.046, validou a norma coletiva.")
    assert c.situacao == "nao_conferida" and candidatos(c) == ["STF", "STJ"]
    assert dizeres(c) == "O documento fala do TST, e a lista desse tribunal não tem este tema. Há tema com este número em: STF, STJ."
    assert (c.rotulo, c.link, c.fonte) == ("Tema 1.046", "", {})
    assert conferida("Tema 1.046 do TST").situacao == "nao_encontrada" and conferida("O TST, no Tema 9.999, decidiu.").situacao == "nao_encontrada"
    c = conferida("TJSP, Súmula 297 aplicada ao banco.")
    assert c.situacao == "nao_conferida" and candidatos(c) == ["STJ", "TST", "STF"] and (c.rotulo, c.link, c.fonte) == ("Súmula 297", "", {})
    assert dizeres(c).startswith("O documento fala do TJSP, e a lista desse tribunal não tem esta súmula. Há súmula com este número em: STJ, TST, STF.")
    assert conferida("Súmula 297 do TJSP").situacao == "nao_encontrada" and candidatos(conferida("Jurisprudência do STJ (Súmula 700).")) == ["STF"]


def test_a_mesma_citacao_dita_de_dois_jeitos_e_uma_so():
    achadas = reconhecer(Leitura("texto", [Trecho("O Tema 1.046 da repercussão geral. Por isso o TST, no Tema 1.046, validou a norma. O TRT2 seguiu o Tema 1.046.")]))
    assert [(c.chave, c.vezes) for c in achadas] == [("tema:STF:1046", 3)]


def test_o_ano_da_lei_com_dois_ou_quatro_algarismos_e_o_mesmo_texto():
    achadas = reconhecer(Leitura("texto", [Trecho("Súmula 596 do STF: “As disposições do Decreto 22.626/1933 não se aplicam às taxas de juros e aos outros encargos”.")]))
    conferir(achadas, None, processos=False)
    assert achadas[0].situacao == "confere"
    assert comparar("na forma da Lei 11.343/06, art. 33", "na forma da Lei nº 11.343/2006, art. 33")[0] == "igual"
    assert comparar("As disposições do Decreto 22.626/1934 não se aplicam", "As disposições do Decreto 22.626/33 não se aplicam")[0] != "igual"


# ------------------------------------------------------------------ julgados do STF
def test_recurso_paradigma_de_tema_do_stf_e_reconhecido():
    c = conferida("RE 574.706/PR, Rel. Min. Fulana de Tal, Plenário, julgado em 15/3/2017")
    assert c.situacao == "confere" and codigos(c) == ["so_o_processo"] and c.oficial["processo"] == "RE 574.706" and "É o processo paradigma do Tema 69" in dizeres(c)
    assert "não mostra relator, órgão, estado nem datas" in dizeres(c) and "não mostra" not in dizeres(conferida("ARE 1.121.633"))


def test_texto_que_nao_e_a_tese_do_tema_so_pede_conferencia():
    c = conferida("RE 574.706: “O arrazoado inventado para este teste não está na tese nem na questão do tema do Supremo.”")
    assert c.situacao == "nao_conferida" and "Confira no inteiro teor" in dizeres(c)
    assert conferida("RE 574.706: “O ICMS não compõe a base de cálculo para a incidência do PIS e da Cofins.”").situacao == "confere"


def test_embargos_no_recurso_paradigma_nao_sao_o_recurso():
    c = conferida("EDcl no RE 574.706/PR, Rel. Min. Fulana de Tal, julgado em 13/5/2021")
    assert (c.situacao, codigos(c)) == ("nao_conferida", ["so_o_principal"])
    assert dizeres(c) == "Só o processo principal foi achado. É o processo paradigma do Tema 69 da repercussão geral. A fonte não mostra embargos, agravos, " \
        "cautelares nem questões de ordem."
    assert "texto_fora_da_fonte" in codigos(conferida("EDcl no RE 574.706: “O arrazoado inventado para este teste não está na tese nem na questão do tema do Supremo.”"))


def test_texto_quase_igual_a_tese_pode_ser_o_da_ementa():
    """Do recurso, o banco só mostra a tese do tema. A ementa e o voto dizem o mesmo com outras palavras; já um "não" a menos muda tudo."""
    c = conferida("RE 574.706: “O ICMS não compõe a base de cálculo para fins de incidência do PIS e da Cofins.”")
    assert (c.situacao, codigos(c)) == ("nao_conferida", ["so_o_processo", "texto_fora_da_fonte"]) and "Se for da ementa ou do voto, confira no inteiro teor." in dizeres(c)
    c = conferida("RE 574.706: “O ICMS compõe a base de cálculo para a incidência do PIS e da Cofins.”")
    assert (c.situacao, codigos(c)) == ("atencao", ["so_o_processo", "texto_diverge"])
    acao = precedente("STF", "ADI", "9766", textoEmenta="AÇÃO DIRETA INVENTADA. É inconstitucional a lei estadual que cria o tributo inventado sobre a operação. Pedido procedente.")
    c = conferida("ADI 9.766: “É inconstitucional a lei estadual que cria o tributo inventado sobre toda a operação. Pedido procedente.”", Fonte(acao))
    assert (c.situacao, codigos(c)) == ("atencao", ["texto_diverge"]), "da ação, a fonte tem a ementa"


def test_recurso_que_deixou_de_ser_o_paradigma():
    f = Fonte(precedente("STF", "RG", 69, tese="Tese.", processosParadigma=[{"classe": 1348, "numero": "9000001"}]))
    c = conferida("RE 574.706", f)
    assert (c.situacao, codigos(c)) == ("nao_conferida", ["outro_paradigma"])
    assert dizeres(c) == "O programa tinha este recurso como o processo paradigma do Tema 69 da repercussão geral. A fonte agora mostra outro, o RE 9.000.001."
    igual = Fonte(precedente("STF", "RG", 69, tese="Tese.", processosParadigma=[{"classe": 11880, "numero": "574706"}]))
    assert conferida("RE 574.706", igual).situacao == "confere", "o ARE provido vira RE com o mesmo número"


def test_recurso_paradigma_de_tema_cancelado():
    c = conferida("RE 574.706", Fonte(precedente("STF", "RG", 69, situacao="Cancelado", processosParadigma=[{"classe": 1348, "numero": "574706"}])))
    assert c.situacao == "atencao" and "cancelado" in codigos(c) and "O tema foi cancelado pelo tribunal." in dizeres(c)


def test_recurso_que_nao_e_paradigma_continua_sem_fonte():
    f = Fonte()
    c = conferida("RE 999.999.999", f)
    assert f.pedidos == [] and codigos(c) == ["sem_fonte"] and c.link == tabelas.PESQUISA["STF"]


def test_acao_do_controle_concentrado_so_pela_internet():
    acao = precedente("STF", "ADI", "9766", textoEmenta="Ementa: AÇÃO DIRETA INVENTADA. Pedido procedente em parte para o teste.")
    c = conferida("ADI 9.766/DF, Rel. Min. Fulano de Tal, Plenário, julgado em 20/10/2021", Fonte(acao))
    assert c.situacao == "confere" and c.oficial["ementa"].startswith("Ementa: AÇÃO DIRETA") and "A ação foi achada." in dizeres(c)
    assert conferida("ADI 9.767", Fonte(acao)).situacao == "nao_conferida" and "não tem todas as ações do STF" in dizeres(conferida("ADI 9.767", Fonte(acao)))
    c = conferida("ADI 9.766")
    assert c.situacao == "nao_conferida" and "As fontes na internet não foram consultadas." in dizeres(c)


def test_sumula_do_stj_mais_nova_que_a_tabela_e_perguntada_ao_banco():
    f = Fonte(*(precedente("STJ", "SUM", n, tese="Texto.") for n in range(1, 679)))
    c = conferida("Súmula 678 do STJ", f)
    assert c.situacao == "confere" and c.fonte["nome"] == pangea.NOME and f.pedidos == [("STJ", "SUM", 678)]
    assert conferida("Súmula 700 do STJ", f).situacao == "nao_encontrada" and "que vai até o número 678" in dizeres(conferida("Súmula 700 do STJ", f))
    f = Fonte()
    assert conferida("Súmula 7 do STJ", f).fonte["nome"] == tabelas.FONTES["sumula:STJ"]["nome"] and f.pedidos == []
    c = conferida("Súmula 700 do STJ", Fonte(erro=Indisponivel("indisponivel", "a fonte não respondeu")))
    assert c.situacao == "nao_encontrada" and "676" in dizeres(c)
