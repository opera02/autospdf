"""Citações da verificação (VER-01): reconhecer, tabelas e conferência. As fontes da internet são respostas prontas no formato do serviço de
consultas; as tabelas são as do programa. Processos, nomes e julgados são inventados. Texto de lei e de súmula é o público."""
from __future__ import annotations

import json
import re
import time
from datetime import date
from pathlib import Path

import pytest

from autospdf.consultas.cliente import Indisponivel
from autospdf.verificacao import citacoes as leitor
from autospdf.verificacao import conferencia, tabelas
from autospdf.verificacao.citacoes import reconhecer
from autospdf.verificacao.conferencia import comparar, conferir, diferenca
from autospdf.verificacao.modelo import SITUACOES, ErroVerificacao, Leitura, Trecho

CASOS = json.loads((Path(__file__).parent / "dados" / "verificacao" / "citacoes.json").read_text(encoding="utf-8"))
SUMULA_7 = "A pretensão de simples reexame de prova não enseja recurso especial."
SEM_O_NAO = SUMULA_7.replace("não ", "")
URGENCIA = "A tutela de urgência de natureza antecipada não será concedida quando houver perigo de irreversibilidade dos efeitos da decisão."
ONUS = "a facilitação da defesa de seus direitos, inclusive com a inversão do ônus da prova, a seu favor, no processo civil"
PROIBIDAS = re.compile(r"fals[ao]|inventad|inexistent|fraud", re.I)
CPC = "urn:lex:br:federal:lei:2015-03-16;13105"
ALEM = {"artigo": "9999", "letra": "", "paragrafo": "", "inciso": "", "alinea": ""}


def citacoes(texto: str) -> list:
    return reconhecer(Leitura("texto", [Trecho(texto)]))


def uma(texto: str):
    achadas = citacoes(texto)
    assert len(achadas) == 1, [c.chave for c in achadas]
    return achadas[0]


def conferida(texto: str, consultar=None, processos: bool = False):
    c = uma(texto)
    conferir([c], consultar, processos=processos)
    return c


def codigos(c) -> list[str]:
    return [o["codigo"] for o in c.observacoes]


def dizeres(c) -> str:
    return " ".join(o["texto"] for o in c.observacoes)


def resposta(situacao: str, *itens: dict, **mais) -> dict:
    return {"situacao": situacao, "itens": list(itens), "procurado": "o que foi procurado, na fonte de teste",
            "fonte": {"nome": "Fonte de teste", "link": "https://fonte.example/"}, "consultado_em": "2026-12-20", **mais}


class Fontes:
    """Responde por fonte: um dicionário, uma função da consulta ou uma exceção. O que não foi preparado está fora do ar."""

    def __init__(self, **respostas) -> None:
        self.respostas, self.pedidos = respostas, []

    def __call__(self, fonte: str, consulta: dict) -> dict:
        self.pedidos.append((fonte, consulta))
        r = self.respostas.get(fonte, Indisponivel("indisponivel", "a fonte não respondeu"))
        r = r(consulta) if callable(r) else r
        if isinstance(r, Exception):
            raise r
        return r


def lei(numero: int = 13105, ano: int = 2015, **mais) -> dict:
    return {"tipo": "LEI", "numero": numero, "ano": ano, "data": f"{ano}-03-16", "nome": f"Lei nº {numero}", "ementa": "Ementa da lei.", "revogada": False,
            "revogada_por": "", "urn": f"urn:lex:br:federal:lei:{ano}-03-16;{numero}",
            "link": f"https://normas.leg.br/?urn=urn:lex:br:federal:lei:{ano}-03-16;{numero}"} | mais


def artigo(texto: str = "Texto do artigo.", **mais) -> dict:
    return {"rotulo": "art.", "texto": texto, "situacao": "vigente", "ultimo_artigo": 1072, "link": "https://normas.leg.br/?urn=x!art1"} | mais


def acordao(**mais) -> dict:
    return {"classe": "AgInt no AREsp", "numero": 1500123, "registro": "201900000000", "orgao": "TERCEIRA TURMA", "relator": "FULANO DE TAL PEREIRA",
        "uf": "SP",
            "julgado_em": "2022-02-14", "publicado_em": "2022-02-17", "ementa": "PROCESSUAL CIVIL. " + SUMULA_7,
            "link": "https://scon.stj.jus.br/SCON/"} | mais


ACORDAO = "AgInt no AREsp 1.500.123/SP, Rel. Ministro Fulano de Tal Pereira, Terceira Turma, julgado em 14/2/2022, DJe de 17/2/2022"


@pytest.mark.parametrize("caso", CASOS, ids=[c["id"] for c in CASOS])
def test_reconhece_as_citacoes_do_caso(caso):
    assert sorted(c.chave for c in citacoes(caso["texto"])) == sorted(caso["chaves"])


def test_artigo_leva_os_dispositivos():
    assert uma('art. 1.022, II e parágrafo único, II, "a", do CPC').dados["dispositivos"] == [
        {"artigo": "1022", "letra": "", "paragrafo": "", "inciso": "II", "alinea": "", "caput": False},
        {"artigo": "1022", "letra": "", "paragrafo": "unico", "inciso": "II", "alinea": "a", "caput": False}]


def test_artigo_com_letra_e_caput():
    d = uma("art. 28-A, caput, do CPP").dados
    assert (d["tipo"], d["numero"], d["ano"], d["sigla"]) == ("DEL", 3689, 1941, "CPP")
    assert d["dispositivos"] == [{"artigo": "28", "letra": "A", "paragrafo": "", "inciso": "", "alinea": "", "caput": True}]


@pytest.mark.parametrize("texto,rotulo", [
    ("art. 7º da lei maria da penha", "Art. 7º da Lei Maria da Penha"), ("art. 3º da Lei Kandir", "Art. 3º da Lei Kandir"),
    ("art. 5º da Lei do Inquilinato", "Art. 5º da Lei do Inquilinato"), ("art. 4º do Estatuto da Cidade", "Art. 4º do Estatuto da Cidade"),
    ("art. 8º do Pacto de São José da Costa Rica", "Art. 8º do Pacto de São José da Costa Rica"),
    ("art. 2º da Reforma Trabalhista", "Art. 2º da Reforma Trabalhista"), ("art. 6º da nova lei de licitações", "Art. 6º da NLLC"),
    ("art. 1º da nova lei de improbidade", "Art. 1º da Nova Lei de Improbidade Administrativa"),
    ("art. 1º da lei do colarinho branco", "Art. 1º da Lei dos Crimes contra o Sistema Financeiro Nacional"),
    ("art. 15 da lei do FGTS", "Art. 15 da Lei do FGTS"), ("art. 1º da lei do ISS", "Art. 1º da Lei do ISS"),
    ("art. 9º da Lei das Parcerias Público-Privadas", "Art. 9º da Lei das Parcerias Público-Privadas"),
    ("art. 3º da Declaração de Direitos de Liberdade Econômica", "Art. 3º da Lei da Liberdade Econômica"),
    ("art. 7º do Marco Civil da Internet", "Art. 7º do MCI"), ("art. 5º da Carta Magna", "Art. 5º da Constituição Federal")])
def test_nome_da_lei_no_rotulo_com_as_maiusculas_certas(texto, rotulo):
    assert uma(texto).rotulo == rotulo


def test_precedente_leva_relator_orgao_datas_e_uf():
    c = uma(f"({ACORDAO})")
    assert c.rotulo == "AgInt no AREsp 1.500.123/SP"
    assert c.dados == {"tribunal": "STJ", "classe": "AREsp", "sufixos": ["AgInt"], "numero": 1500123, "uf": "SP", "relator": "Fulano de Tal Pereira",
        "orgao": "3ª Turma",
                       "julgado_em": "2022-02-14", "publicado_em": "2022-02-17"}


def test_dados_de_um_precedente_nao_passam_para_o_vizinho():
    a, b = citacoes("(REsp 1.500.123/SP, Rel. Min. Fulano de Tal, Terceira Turma, DJe 17/2/2022; REsp 1.600.456/RJ, Rel. Min. Beltrana Dias, Quarta Turma, DJe 3/5/2023)")
    assert (a.dados["relator"], a.dados["orgao"], a.dados["publicado_em"]) == ("Fulano de Tal", "3ª Turma", "2022-02-17")
    assert (b.dados["relator"], b.dados["orgao"], b.dados["publicado_em"]) == ("Beltrana Dias", "4ª Turma", "2023-05-03")


def test_relator_para_acordao_fica_a_parte():
    d = uma("REsp 1.500.123/SP, relator Ministro Fulano de Tal, relatora para acórdão Ministra Beltrana Dias, Terceira Turma, julgado em 3.5.2021").dados
    assert (d["relator"], d["relator_acordao"], d["julgado_em"]) == ("Fulano de Tal", "Beltrana Dias", "2021-05-03")


def test_processo_do_tjsp_leva_classe_relator_camara_e_data():
    c = uma("(TJSP; Apelação Cível 1002222-17.2020.8.26.0100; Relator (a): Fulano da Silva; Órgão Julgador: 35ª Câmara de Direito Privado; Data do Julgamento: 10/03/2021)")
    assert c.tipo == "processo" and c.dados["leitura_provavel"] == ""
    assert {k: c.dados[k] for k in ("classe", "j", "tr", "tribunal", "relator", "orgao", "julgado_em")} == {
        "classe": "Apelação Cível", "j": "8", "tr": "26", "tribunal": "TJSP", "relator": "Fulano da Silva", "orgao": "35ª Câmara de Direito Privado",
        "julgado_em": "2021-03-10"}


def test_ordinal_composto_do_orgao():
    assert uma("REsp 1.500.123/SP, Vigésima Terceira Câmara Cível").dados["orgao"].startswith("23ª Câmara")
    assert [uma(f"REsp 1.500.123/SP, {x}").dados["orgao"] for x in ("Órgão Especial", "PLENÁRIO VIRTUAL")] == ["Órgão Especial", "Plenário Virtual"]


@pytest.mark.parametrize("texto, dito, ano", [("LEI Nº 9.514/19 97, art. 26", "1997", 1997), ("Lei nº 14.133/20 21.", "2021", 2021), ("(Lei 9.514/19 97)", "1997", 1997),
                                              ("Lei 13.874/19 30 dias depois", "19", 2019), ("Lei nº 8.078/90, 12 artigos", "90", 1990)])
def test_o_ano_que_o_pdf_parte_com_um_espaco_e_lido_inteiro(texto, dito, ano):
    """O espaço vem do ajuste entre letras na página. O número que começa outra frase não se junta ao ano."""
    assert [uma(texto).dados[k] for k in ("ano_dito", "ano")] == [dito, ano]


def test_processo_lido_com_letra_no_lugar_de_numero_diz_a_leitura_provavel():
    c = uma("processo nº 1OO2222-17.2O2O.8.26.O1OO")
    assert c.dados["numero"] == c.dados["leitura_provavel"] == "1002222-17.2020.8.26.0100"


def test_itens_da_sumula():
    assert uma("Súmula nº 331, IV e V, do TST").dados["itens"] == ["IV", "V"]


def test_sumula_vinculante_e_do_stf():
    assert uma("Súmula Vinculante nº 11").dados == {"tribunal": "STF", "numero": 11, "vinculante": True, "itens": [], "dito": True}


def test_texto_entre_aspas_depois_da_citacao():
    assert uma(f"Diz a Súmula 7 do STJ: “{SUMULA_7}”").citado == SUMULA_7


def test_texto_entre_aspas_antes_da_citacao():
    assert uma(f"“{SUMULA_7}” (Súmula 7/STJ)").citado == SUMULA_7


def test_texto_depois_de_in_verbis_sem_aspas():
    assert uma(f"A Súmula 7/STJ é clara, in verbis: {SUMULA_7}\n\nPede deferimento.").citado == SUMULA_7


def test_aspas_curtas_nao_sao_texto_citado():
    assert uma("A Súmula 7 do STJ trata do “reexame de prova”.").citado == ""


def test_texto_citado_tem_limite_e_nao_acaba_no_meio_de_uma_palavra():
    citado = uma("Súmula 7 do STJ: “" + "palavra " * 190 + "”").citado
    assert len(citado) <= 1500 and set(citado.split()) == {"palavra"}


def test_textos_diferentes_da_mesma_citacao_ficam_todos():
    c = uma(f"Diz a Súmula 7 do STJ: “{SUMULA_7}” Adiante, a Súmula 7 do STJ: “{SEM_O_NAO}” De novo, a Súmula 7 do STJ: “{SUMULA_7}”")
    assert c.citado == SUMULA_7 and c.dados["outros_citados"] == [SEM_O_NAO] and c.vezes == 3
    muitas = uma(" ".join(f"Diz a Súmula 7 do STJ: “{SEM_O_NAO} Variante {n}.”" for n in range(40)))
    assert len(muitas.dados["outros_citados"]) == 9


def test_mesma_citacao_escrita_de_outro_jeito_conta_vezes():
    c = uma("A Súmula 7/STJ impede. O enunciado n. 7 da Súmula do STJ também. Repete-se a Súmula 7.")
    assert (c.chave, c.vezes) == ("sumula:STJ:7", 3)


def test_sumula_sem_tribunal_nao_herda_quando_ha_duas_com_o_numero():
    assert "sumula:?:7" in [c.chave for c in citacoes("Súmula 7/STJ e Súmula 7/TST. Aplica-se a Súmula 7.")]


def test_citacoes_saem_na_ordem_do_documento():
    assert [c.chave for c in citacoes("Tema 1.076 do STJ, art. 85 do CPC e Súmula 7/STJ")] == ["tema:STJ:1076", "norma:LEI:13105:85", "sumula:STJ:7"]


def test_diz_as_paginas_em_que_aparece():
    leitura = Leitura("pdf", [Trecho("Súmula 7/STJ", pagina=1, retangulo=(1, 2, 3, 4)), Trecho("de novo a Súmula 7/STJ", antes="\n", pagina=4)], paginas=4)
    (c,) = reconhecer(leitura)
    assert [x.pagina for x in c.onde] == [1, 4] and c.onde[0].retangulos == ((1, 2, 3, 4),)


def test_texto_escondido_nao_e_citacao_e_a_camada_de_ocr_e():
    leitura = Leitura("pdf", [Trecho("Súmula 5/STJ", pagina=1, motivos=("cor_do_fundo",), certeza=1.0), Trecho("Súmula 7/STJ", antes="\n", pagina=1,
        camada="ocr")])
    assert [c.chave for c in reconhecer(leitura)] == ["sumula:STJ:7"]


def test_citacao_partida_entre_trechos_e_linhas():
    (c,) = reconhecer(Leitura("pdf", [Trecho("nos termos do art. 1.022,", pagina=1), Trecho("inciso II, do Código de Pro-", antes="\n", pagina=1),
        Trecho("cesso Civil", antes="\n", pagina=2)]))
    assert c.chave == "norma:LEI:13105:1022:II" and [x.pagina for x in c.onde] == [1, 2]


def test_documento_vazio():
    assert reconhecer(Leitura("texto", [])) == []


def test_sumulas_do_stj_estao_completas():
    itens = [tabelas.sumula("STJ", n) for n in range(1, 677)]
    assert all(x and x["texto"] for x in itens) and tabelas.ultimo("sumula:STJ") == 676 and tabelas.sumula("STJ", 677) is None
    assert tabelas.sumula("STJ", 7) == {"texto": SUMULA_7, "situacao": "vigente", "nota": ""}


def test_sumulas_do_tst_e_orientacoes_estao_completas():
    for familia, total in {"TST": 463, "SDI1": 421, "SDI1T": 79, "SDI2": 158, "SDC": 38, "TP": 13, "PN": 120}.items():
        assert tabelas.ultimo(f"sumula:{familia}") == total and all(tabelas.sumula(familia, n) for n in range(1, total + 1))


def test_situacao_das_sumulas():
    assert [tabelas.sumula("STJ", n)["situacao"] for n in (603, 323, 7)] == ["cancelada", "alterada", "vigente"]
    assert tabelas.sumula("TST", 331)["itens_cancelados"] == ["I"]


def test_sumulas_do_stf_tem_texto_e_situacao():
    assert tabelas.sumula("STF", 283)["texto"].startswith("É inadmissível o recurso extraordinário") and tabelas.sumula("STF", 283)["situacao"] == "vigente"
    assert [tabelas.sumula("STF", n)["situacao"] for n in (394, 359, 3)] == ["cancelada", "alterada", "superada"]
    assert tabelas.sumula("STF", 737) is None and tabelas.sumula("STF", 63, vinculante=True)["texto"] and tabelas.sumula("STF", 64, vinculante=True) is None


def test_temas_do_stj_estao_completos():
    assert all(tabelas.tema("STJ", n) for n in range(1, tabelas.ultimo("tema:STJ") + 1)) and "equitativa" in tabelas.tema("STJ", 1076)["tese"]


def test_leis_mais_citadas_estao_na_tabela():
    for tipo, numero, ano, sigla in (("LEI", 13105, 2015, "CPC"), ("LEI", 8078, 1990, "CDC"), ("DEL", 5452, 1943, "CLT"), ("LEI", 10406, 2002, "CC"),
        ("DEL", 2848, 1940, "CP")):
        x = tabelas.norma(tipo, numero)
        assert (x["ano"], x["sigla"], x["conferida"]) == (ano, sigla, True)
    assert len(tabelas.nomes_de_leis()) > 200


@pytest.mark.parametrize("tipo,numero,ultimo", [
    ("CON", 1988, 250), ("LEI", 13105, 1072), ("LEI", 5869, 1220), ("LEI", 10406, 2046), ("LEI", 8078, 119), ("DEL", 5452, 922), ("DEL", 2848, 361),
    ("DEL", 3689, 811), ("LEI", 5172, 218), ("LEI", 9503, 341), ("LEI", 8069, 267), ("LEI", 8906, 87), ("LEI", 7210, 204), ("LEI", 9099, 97),
    ("LEI", 6830, 42), ("LEI", 8245, 90), ("LEI", 8213, 156), ("LEI", 8212, 105), ("LEI", 11101, 201), ("LEI", 9784, 70), ("LEI", 13709, 65),
    ("DEL", 4657, 30)])
def test_texto_das_leis_mais_citadas_vem_no_programa(tipo, numero, ultimo):
    r = tabelas.artigo(tipo, numero, ALEM)
    assert (r["situacao"], r["ultimo_artigo"], r["origem"]["internet"]) == ("nao_encontrado", ultimo, False)


def test_texto_de_cada_lei_diz_de_onde_e_de_quando_veio():
    caminhos = list((tabelas.PASTA / "leis").glob("*.json.gz"))
    assert len(caminhos) > 80
    for caminho in caminhos:
        tipo, numero = caminho.name.removesuffix(".json.gz").split("-")
        r, lei = tabelas.artigo(tipo, int(numero), ALEM | {"artigo": "1"}), tabelas.norma(tipo, int(numero))
        assert r["situacao"] == "encontrado" and re.fullmatch(r"\d{4}-\d\d-\d\d", r["origem"]["em"]) and r["origem"]["link"].endswith(lei["urn"]), caminho.name
        assert lei["conferida"] and lei["data_conferida"], caminho.name
    assert tabelas.artigo("LEI", 99123, ALEM) is None


def test_a_administracao_ve_ate_onde_vai_cada_tabela():
    alcance = {x["nome"]: x["alcance"] for x in tabelas.alcance() if x["em"]}
    assert {nome: alcance[f["nome"]] for nome, f in tabelas.FONTES.items()} == {
        "sumula:STJ": "até o número 676", "sumula:TST": "até o número 463", "tema:STJ": "até o número 1.513", "norma": "152 leis, 147 com o texto",
        "precedente": "5.948 precedentes: súmulas e temas do STF, temas do TST e da TNU, IRDR e IAC dos tribunais, e súmulas de 11 deles"}


def test_cada_tabela_diz_a_fonte_e_a_data():
    for nome, f in tabelas.FONTES.items():
        assert f["nome"] and f["link"].startswith("https://") and re.fullmatch(r"\d{4}-\d\d-\d\d", f["em"]) and f["ultimo"], nome
    for nome in ("sumula:STJ", "sumula:TST", "tema:STJ"):
        assert re.fullmatch(r"[0-9a-f]{64}", tabelas.FONTES[nome]["sha256"]) and tabelas.FONTES[nome]["arquivo"]


def test_digito_do_processo():
    assert tabelas.digito_cnj("1002222-00.2020.8.26.0100") == "17" and int("1002222" "2020" "826" "0100" "17") % 97 == 1
    with pytest.raises(ValueError):
        tabelas.digito_cnj("123")


@pytest.mark.parametrize("meio,sigla", [("8.26", "TJSP"), ("8.07", "TJDFT"), ("4.03", "TRF3"), ("5.02", "TRT2"), ("6.26", "TRE-SP"), ("4.90", "CJF"),
    ("5.90", "CSJT"), ("5.00", "TST"),
                                        ("3.00", "STJ"), ("9.26", "TJMSP"), ("8.28", None), ("5.25", None), ("0.01", None), ("4.07", None)])
def test_tribunal_do_numero_do_processo(meio, sigla):
    achado = tabelas.tribunal_cnj(f"0000001-00.2020.{meio}.0001")
    assert (achado and achado["tribunal"]) == sigla


def test_comparar_texto_igual_com_pontuacao_e_acentos_diferentes():
    assert comparar("a pretensao de simples reexame de prova, não enseja recurso especial", SUMULA_7) == ("igual", 1.0)


def test_comparar_pedaco_do_texto_e_igual():
    assert comparar("simples reexame de prova não enseja recurso especial", SUMULA_7)[0] == "igual"


def test_comparar_aceita_supressao_marcada():
    assert comparar("A pretensão de simples reexame (...) não enseja [...] recurso especial", SUMULA_7)[0] == "igual"


@pytest.mark.parametrize("nota", ["(grifei)", "(grifo nosso)", "(grifos nossos)", "(destaquei)", "(g.n.)", "[sic]", "(sic)", "(sem grifos no original)",
    "[grifo nosso]", "(Redação dada pela Lei nº 11.111, de 2005)"])
def test_comparar_nao_conta_a_nota_de_quem_transcreveu(nota):
    assert comparar(SUMULA_7.replace("prova", f"prova {nota}"), SUMULA_7) == ("igual", 1.0)


def test_comparar_colchete_com_palavras_e_texto_do_documento():
    assert comparar(SUMULA_7.replace("não", "[sempre]"), SUMULA_7)[0] == "parecido"
    assert comparar(SUMULA_7.replace("não", "[...]"), SUMULA_7)[0] == "igual"
    assert diferenca(SUMULA_7.replace("não", "[sempre]"), SUMULA_7) == "Onde a fonte diz “não”, o documento diz “sempre”."


INTERVALO = "§ 4º A não concessão ou a concessão parcial do intervalo intrajornada implica o pagamento do período suprimido."


@pytest.mark.parametrize("citado,resultado", [
    ("A concessão ou a concessão parcial do intervalo intrajornada implica o pagamento", "parecido"),
    ("Concessão ou a concessão parcial do intervalo intrajornada implica o pagamento", "parecido"),
    ("A não concessão ou a concessão parcial do intervalo intrajornada implica o pagamento", "igual"),
    ("Não concessão ou a concessão parcial do intervalo intrajornada implica o pagamento", "igual"),
    ("concessão ou a concessão parcial do intervalo intrajornada implica o pagamento", "igual"),      # em minúscula, continua uma frase do documento
    ("A concessão parcial do intervalo intrajornada implica o pagamento", "igual")])
def test_comecar_logo_depois_do_nao_muda_o_sentido(citado, resultado):
    assert comparar(citado, INTERVALO)[0] == resultado
    if resultado == "parecido":
        assert diferenca(citado, INTERVALO) == "O documento deixa de fora o “não” que vem logo antes deste trecho na fonte."


@pytest.mark.parametrize("sinal", [";", ":", "."])
def test_comparar_pontuacao_no_lugar_de_palavra_nao_marca_supressao(sinal):
    assert comparar(SUMULA_7.replace(" não", sinal), SUMULA_7)[0] == "parecido"


PRESCREVE = """Art. 206. Prescreve:
§ 1º Em um ano:
I - a pretensão dos hospedeiros;
II - a pretensão do segurado contra o segurador;
§ 3º Em três anos:
I - a pretensão relativa a aluguéis;
V - a pretensão de reparação civil;"""


@pytest.mark.parametrize("citado,resultado", [
    ("Prescreve: § 3º Em três anos: V - a pretensão de reparação civil", "igual"),
    ("Prescreve: em três anos: a pretensão de reparação civil", "igual"),
    ("§ 1º Em um ano: II - a pretensão do segurado contra o segurador; § 3º Em três anos: V - a pretensão de reparação civil", "igual"),
    ("Em três anos: a pretensão relativa a aluguéis. A pretensão de reparação civil", "igual"),
    ("Prescreve: § 1º Em um ano: V - a pretensão de reparação civil", "outro"), ("Prescreve: em um ano: a pretensão de reparação civil", "outro"),
    ("§ 1º Em um ano: I - a pretensão dos hospedeiros; V - a pretensão de reparação civil", "outro"),
    ("Prescreve: V - a pretensão de reparação civil dos hospedeiros", "outro"), ("Prescreve: V - a pretensão de reparação civil", "outro")])
def test_comparar_pula_de_uma_linha_a_outra_so_dentro_do_mesmo_pai(citado, resultado):
    assert (comparar(citado, PRESCREVE)[0] == "igual") == (resultado == "igual")


def test_comparar_artigo_a_mais_ou_a_menos_nao_e_divergencia():
    # As publicações oficiais do art. 5º, LV, da Constituição diferem num "a", e quem copiou de uma delas não errou.
    assert comparar("são assegurados o contraditório e ampla defesa aos litigantes",
                    "são assegurados o contraditório e a ampla defesa aos litigantes")[0] == "igual"
    assert comparar("a) a prova dos fatos alegados e recurso cabível", "I - o pedido:\na) a prova dos fatos alegados e o recurso cabível;")[0] == "igual"
    assert comparar("são assegurados o contraditório ou a ampla defesa aos litigantes",
                    "são assegurados o contraditório e a ampla defesa aos litigantes")[0] == "parecido"


def test_diferenca_de_partes_juntadas_sem_marcar():
    assert diferenca("Prescreve: V - a pretensão de reparação civil", PRESCREVE) == \
        "O documento junta partes que não estão juntas na fonte, sem marcar o que pulou."


def test_comparar_ordinal_com_ponto():
    assert comparar("§ 3.º " + URGENCIA, "§ 3º " + URGENCIA) == ("igual", 1.0)


def test_diferenca_depois_de_supressao_marcada_mostra_a_palavra_trocada():
    oficial = f"Art. 6º São direitos básicos do consumidor:\nI - a proteção da vida, saúde e segurança;\nVIII - {ONUS};"
    assert diferenca(f"São direitos básicos do consumidor: (...) VIII - {ONUS.replace('inversão', 'dispensa')}", oficial) == \
        "Onde a fonte diz “inversão”, o documento diz “dispensa”."


def test_comparar_supressao_fora_de_ordem_nao_e_igual():
    assert comparar("não enseja recurso especial (...) a pretensão de simples reexame", SUMULA_7)[0] != "igual"


def test_comparar_palavra_que_inverte_o_sentido():
    resultado, semelhanca = comparar("A pretensão de simples reexame de prova enseja recurso especial", SUMULA_7)
    assert resultado == "parecido" and semelhanca < 1


def test_comparar_outro_texto():
    assert comparar("Cabe indenização por dano moral sempre que houver atraso de voo superior a uma hora", SUMULA_7)[0] == "diferente"


def test_comparar_texto_curto_ou_fonte_sem_texto():
    assert comparar("reexame de prova", SUMULA_7)[0] == "curto" and comparar(SUMULA_7, "")[0] == "curto"


def test_sumula_vigente_com_o_texto_certo_confere():
    c = conferida(f"Diz a Súmula 7 do STJ: “{SUMULA_7}”")
    assert c.situacao == "confere" and c.oficial["texto"] == SUMULA_7 and c.link == "https://scon.stj.jus.br/SCON/sumstj/"
    assert c.fonte == {"nome": tabelas.FONTES["sumula:STJ"]["nome"], "link": tabelas.FONTES["sumula:STJ"]["link"],
        "em": tabelas.FONTES["sumula:STJ"]["em"], "internet": False}


def test_sumula_com_texto_alterado_pede_atencao_e_mostra_a_diferenca():
    c = conferida("Diz a Súmula 7 do STJ: “A pretensão de simples reexame de prova enseja recurso especial.”")
    assert c.situacao == "atencao" and codigos(c) == ["texto_diverge"] and "“não”" in dizeres(c)


@pytest.mark.parametrize("ordem", [(SUMULA_7, SEM_O_NAO), (SEM_O_NAO, SUMULA_7)])
def test_qualquer_das_transcricoes_que_divirja_pede_atencao(ordem):
    c = conferida("\n\n".join(f"A Súmula 7 do STJ diz: “{x}”" for x in ordem))
    assert c.situacao == "atencao" and codigos(c) == ["texto_diverge"] and "“não”" in dizeres(c)
    assert "O texto que começa com “A pretensão de simples reexame" in dizeres(c)


def test_sumula_com_texto_de_outra_coisa_pede_atencao():
    c = conferida("Diz a Súmula 7 do STJ: “Cabe indenização por dano moral sempre que houver atraso de voo superior a uma hora.”")
    assert c.situacao == "atencao" and codigos(c) == ["texto_diverge"]


def test_sumula_cancelada_e_alterada_pedem_atencao():
    c = conferida("Súmula 603 do STJ")
    assert c.situacao == "atencao" and codigos(c) == ["cancelada"] and "CANCELAMENTO" in c.oficial["nota"]
    assert codigos(conferida("Súmula 323 do STJ")) == ["alterada"]


def test_texto_da_redacao_anterior_da_sumula():
    n, x = next((n, x) for n in range(1, 677) if (x := tabelas.sumula("STJ", n)).get("anterior"))
    assert "redacao_anterior" in codigos(conferida(f"Súmula {n} do STJ: “{x['anterior'].replace(chr(34), '')}”"))


def test_sumula_acima_do_ultimo_numero_nao_e_erro():
    c = conferida("Súmula 1.200 do STJ")
    assert c.situacao == "nao_encontrada" and codigos(c) == ["acima_do_ultimo"]
    assert "acima do último número conferido em 26/12/2026" in dizeres(c) and "676" in dizeres(c)


def test_sumula_zero_e_erro():
    c = conferida("Súmula 0 do STJ")
    assert c.situacao == "erro" and codigos(c) == ["numero_zero"]


def test_sumula_sem_tribunal_mostra_as_candidatas():
    c = conferida("aplica-se a Súmula 7")
    assert c.situacao == "nao_conferida" and codigos(c) == ["tribunal_nao_indicado"]
    assert [x["tribunal"] for x in c.oficial["candidatos"]] == ["STJ", "TST", "STF", "STF, vinculante"] and c.oficial["candidatos"][0]["texto"] == SUMULA_7


def test_item_cancelado_da_sumula_do_tst():
    assert codigos(conferida("Súmula 331, I, do TST")) == ["item_cancelado"]
    assert conferida("Súmula 331, IV, do TST").situacao == "confere"
    c = conferida("Súmula 331 do TST")
    assert c.situacao == "atencao" and "I" in dizeres(c)


def test_sumula_vinculante_com_texto_e_conferida():
    c = conferida("Súmula Vinculante 55: “O direito ao auxílio-alimentação não se estende aos servidores inativos.”")
    assert c.situacao == "confere" and c.fonte["nome"] == tabelas.FONTES["precedente"]["nome"]
    assert conferida("Súmula Vinculante 64").link.startswith("https://portal.stf.jus.br/")


def test_sumula_de_tribunal_sem_tabela():
    c = conferida("Súmula 2 da TNU")
    assert c.situacao == "nao_conferida" and codigos(c) == ["sem_fonte"] and c.link == tabelas.pagina_do_tribunal("TNU")


@pytest.mark.parametrize("texto, dizer", [
    ("Súmula 2 da TNU", "O programa não tem a tabela de súmulas da TNU."), ("Tema 999 da TNU", "Tema 999 da TNU, na cópia"),
    ("TNU, HC 12.345", "conferir julgados da TNU por este número."), ("Tema 5 do TSE", "conferir os temas do TSE."),
    ("Súmula 5 do TRT da 2ª Região", "Súmula 5 do TRT2, na cópia"), ("Súmula 5 do TJDFT", "Súmula 5 do TJDFT, na cópia"),
    ("Súmula 5 do CARF", "tabela de súmulas do CARF."), ("Súmula 5 do TRE-SP", "tabela de súmulas do TRE-SP.")])
def test_o_artigo_antes_da_sigla_do_tribunal(texto, dizer):
    assert dizer in dizeres(conferida(texto))


@pytest.mark.parametrize("texto, rotulo", [("Súmula 2 da TNU", "Súmula 2 da TNU"),
    ("art. 5º do Regimento Interno da TNU", "Art. 5º do Regimento Interno da TNU"),
    ("art. 5º do Regimento Interno do STJ", "Art. 5º do Regimento Interno do STJ"), ("Enunciado 10 da ENFAM", "Enunciado 10 da ENFAM"),
    ("Enunciado 10 da Anamatra", "Enunciado 10 da ANAMATRA"), ("Enunciado 10 do FPPC", "Enunciado 10 do FPPC")])
def test_o_artigo_antes_da_sigla_no_rotulo(texto, rotulo):
    assert uma(texto).rotulo == rotulo


def test_orientacao_do_tst():
    vigente = next(n for n in range(1, 422) if tabelas.sumula("SDI1", n)["situacao"] == "vigente")
    cancelada = next(n for n in range(1, 422) if tabelas.sumula("SDI1", n)["situacao"] == "cancelada")
    assert conferida(f"OJ {vigente} da SBDI-1 do TST").situacao == "confere"
    assert conferida(f"OJ {cancelada} da SBDI-1 do TST").situacao == "atencao"
    assert conferida("OJ 999 da SBDI-1 do TST").situacao == "nao_encontrada"
    assert codigos(conferida("OJ 5 do TST")) == ["secao_nao_indicada"]


def test_tema_do_stj_pela_tabela():
    c = conferida("Tema 1.076 do STJ")
    assert c.situacao == "confere" and "equitativa" in c.oficial["tese"] and c.link == "https://processo.stj.jus.br/repetitivos/temas_repetitivos/"
    assert conferida("Tema 9.999 do STJ").situacao == "nao_encontrada"


def test_tema_cancelado_pede_atencao():
    n = next(n for n in range(1, 1514) if tabelas.tema("STJ", n)["situacao"] == "Cancelado")
    assert codigos(conferida(f"Tema {n} do STJ")) == ["cancelado"]


def test_tese_atribuida_a_tema_ainda_sem_tese():
    n = next(n for n in range(1514, 1, -1) if (x := tabelas.tema("STJ", n)) and x["situacao"] == "Afetado" and not x["tese"])
    c = conferida(f"Tema {n} do STJ: “É devida a indenização integral em todos os contratos de adesão celebrados.”")
    assert c.situacao == "atencao" and codigos(c) == ["sem_tese"]


def test_tema_do_stf_que_nao_foi_achado_leva_a_pagina_do_stf():
    c = conferida("Tema 9.793 do STF")
    assert c.situacao == "nao_encontrada" and c.link == "https://portal.stf.jus.br/jurisprudenciaRepercussao/pesquisarProcesso.asp"


def test_artigo_de_lei_com_texto_na_tabela_confere():
    c = conferida("art. 1.022, II, do CPC")
    assert c.situacao == "confere" and "omissão de ponto" in c.oficial["texto"] and c.link == f"https://normas.leg.br/?urn={CPC}!art1022_cpt_inc2"
    assert c.fonte["internet"] is False and "normas.leg.br" in c.fonte["nome"].lower()


def test_texto_do_caput_citado_com_o_inciso_confere():
    texto = "Cabem embargos de declaração contra qualquer decisão judicial para: II - suprir omissão de ponto ou questão sobre o qual devia se pronunciar o juiz de ofício ou a requerimento"
    assert conferida(f"art. 1.022, II, do CPC: “{texto}”").situacao == "confere"


def test_artigo_revogado_e_vetado_pedem_atencao():
    assert codigos(conferida("art. 246, I, do CPC")) == ["revogado"]
    assert codigos(conferida("art. 1.015, XII, do CPC")) == ["vetado"]


@pytest.mark.parametrize("onde,texto,lugar", [
    ("art. 6º, III, do CDC", ONUS, "Está no inciso VIII."), ("art. 300, § 2º, do CPC", URGENCIA, "Está no § 3º."),
    ("art. 206, § 1º, do CC", "Em três anos: a pretensão de reparação civil", ""),
    ("art. 5º, LIV, da CF", "homens e mulheres são iguais em direitos e obrigações, nos termos desta constituição", "Está no inciso I.")])
def test_texto_de_outro_dispositivo_do_mesmo_artigo_pede_atencao(onde, texto, lugar):
    c = conferida(f"O {onde} diz: “{texto}”")
    assert c.situacao == "atencao" and codigos(c) == ["texto_de_outro_dispositivo"]
    assert "é do mesmo artigo, mas não deste dispositivo." in dizeres(c) and dizeres(c).endswith(lugar)


PENA = "Pena - reclusão, de doze a trinta anos."


@pytest.mark.parametrize("onde,texto", [("art. 121, § 2º, II, do CP", PENA), ("art. 121, § 2º, do CP", PENA), ("art. 121, § 2º, VII, a, do CP", PENA),
    ("art. 129, § 1º, I, do CP", "Pena - reclusão, de um a cinco anos."), ("art. 129, § 2º, IV, do CP", "Pena - reclusão, de dois a oito anos."),
    ("art. 13, II e III, da Lei 13.869/2019", "Pena – detenção, de 1 (um) a 4 (quatro) anos, e multa, sem prejuízo da pena cominada à violência."),
    ("art. 54, § 2º, V, da Lei 9.605/98", "Pena - reclusão, de um a cinco anos.")])
def test_a_pena_do_paragrafo_ou_do_caput_vale_para_os_incisos(onde, texto):
    c = conferida(f"O {onde}, comina: “{texto}”")
    assert c.situacao == "confere", dizeres(c)


@pytest.mark.parametrize("onde,texto,lugar", [
    ("art. 121, § 2º, II, do CP", "Pena - reclusão, de seis a vinte anos.", "Está na pena do caput."),
    ("art. 121, § 1º, do CP", PENA, "Está na pena do § 2º."), ("art. 54, § 2º, V, da Lei 9.605/98", "Pena - detenção, de seis meses a um ano, e multa.",
                                                             "Está na pena do § 1º.")])
def test_a_pena_de_outro_paragrafo_pede_atencao_e_diz_de_quem_e(onde, texto, lugar):
    c = conferida(f"O {onde}, comina: “{texto}”")
    assert c.situacao == "atencao" and codigos(c) == ["texto_de_outro_dispositivo"] and dizeres(c).endswith(lugar), dizeres(c)


@pytest.mark.parametrize("onde,texto", [
    ("art. 1.022, II, do CPC", "Cabem embargos de declaração contra qualquer decisão judicial para:"),
    ("art. 489, § 1º, IV e VI, do CPC", "IV - não enfrentar todos os argumentos deduzidos no processo capazes de, em tese, infirmar a conclusão "
     "adotada pelo julgador; (...) VI - deixar de seguir enunciado de súmula, jurisprudência ou precedente invocado pela parte"),
    ("art. 300, § 3º, do CPC", "§ 2º A tutela de urgência pode ser concedida liminarmente ou após justificação prévia. § 3º " + URGENCIA),
    ("art. 206, § 3º, V, do CC", "Prescreve: § 3º Em três anos: V - a pretensão de reparação civil"),
    ("art. 5º, LIV, da CF", "LIV - ninguém será privado da liberdade ou de seus bens sem o devido processo legal")])
def test_caput_pai_e_vizinhos_transcritos_com_o_dispositivo_conferem(onde, texto):
    c = conferida(f"O {onde} diz: “{texto}”")
    assert (c.situacao, codigos(c)) == ("confere", [])


@pytest.mark.parametrize("onde,texto,palavra", [
    ("art. 85, § 14, do CPC", "Os honorários constituem direito do advogado e têm natureza alimentar, com os mesmos privilégios dos créditos oriundos da "
     "legislação do trabalho, sendo permitida a compensação em caso de sucumbência parcial.", "permitida"),
    ("art. 5º, LIV, da CF", "ninguém será privado da liberdade ou de seus bens sem o devido processo penal", "penal"),
    ("art. 5º da CF", "LIV - ninguém será privado da liberdade ou de seus bens sem o devido processo penal", "penal"),
    ("art. 85, § 2º, do CPC", "o texto inventado de uma regra que nunca existiu em lei nenhuma do país", "")])
def test_artigo_longo_tambem_e_comparado(onde, texto, palavra):
    c = conferida(f"Diz o {onde}: “{texto}”")
    assert c.situacao == "atencao" and codigos(c) == ["texto_diverge"] and palavra in dizeres(c)


@pytest.mark.parametrize("situacao,dizer", [("revogado", "foi revogado"), ("vetado", "foi vetado"), ("inconstitucional", "foi declarado inconstitucional"),
    ("sem_eficacia", "perdeu a eficácia")])
def test_situacao_do_dispositivo_que_pede_atencao(situacao, dizer):
    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)), artigo=resposta("encontrado", artigo("Art. 10.", situacao=situacao)))
    c = conferida("art. 10 da Lei nº 98.123/1999", f)
    assert c.situacao == "atencao" and dizeres(c) == f"O art. 10 {dizer}."


@pytest.mark.parametrize("mudou, frase", [(True, "O parágrafo único do art. 10 mudou de nome: hoje é o § 1º."),
    (False, "O art. 10 não tem parágrafo único: começa no § 1º. A citação pode ser da redação antiga ou de outra lei.")])
def test_paragrafo_unico_que_hoje_e_o_primeiro(mudou, frase):
    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)),
               artigo=resposta("encontrado", artigo("O prazo para reclamar é de noventa dias corridos.", renumerado="§ 1º", mudou_de_nome=mudou)))
    c = conferida("art. 10, parágrafo único, da Lei nº 98.123/1999: “O prazo para reclamar é de trinta dias corridos.”", f)
    assert c.situacao == "atencao" and codigos(c) == ["renumerado", "texto_diverge"] and dizeres(c).startswith(frase + " O texto citado não é igual")


def test_paragrafo_unico_do_codigo_antigo_nao_mudou_de_nome():
    """A multa do art. 538, parágrafo único, é do Código de 1973: o art. 538 do atual nunca teve parágrafo único."""
    c = conferida("a multa do art. 538, parágrafo único, do CPC")
    assert c.situacao == "atencao" and dizeres(c) == ("O art. 538 não tem parágrafo único: começa no § 1º. A citação pode ser da redação antiga ou de "
                                                      "outra lei. Se o documento trata da lei de 1973, falta dizer isso.")
    assert "1973" not in dizeres(conferida("a multa do art. 538, parágrafo único, do CPC/2015"))
    c = conferida("os domésticos do art. 7º, parágrafo único, da CF")          # a Emenda 141/2026 fez dele o § 1º
    assert dizeres(c) == "O parágrafo único do art. 7º mudou de nome: hoje é o § 1º."


@pytest.mark.parametrize("texto", ["", "Art. 10.", "§ 1º", "Art. 10-A.", "Parágrafo único.", "XII -", "a)"])
@pytest.mark.parametrize("situacao", ["vigente", ""])
def test_dispositivo_sem_texto_na_fonte_nao_confere(texto, situacao):
    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)), artigo=resposta("encontrado", artigo(texto, situacao=situacao)))
    c = conferida("art. 10 da Lei nº 98.123/1999", f)
    assert c.situacao == "nao_conferida" and dizeres(c) == "O art. 10 está na lei, mas a fonte não mostra o texto deste dispositivo."


def test_resposta_sem_texto_perde_para_o_texto_do_programa():
    c = conferida("art. 1.022, II, do CPC", Fontes(lei=resposta("encontrado", lei()), artigo=resposta("encontrado", artigo(""))))
    assert c.situacao == "confere" and c.fonte["internet"] is False and "omissão" in c.oficial["texto"]


def test_entre_duas_respostas_que_nao_acham_vale_a_que_diz_mais():
    vazia = resposta("nao_encontrado", ultimo_artigo=1072, artigo_existe=False, tambem_em=[])
    c = conferida("art. 489, IV, do CPC/2015", Fontes(lei=resposta("encontrado", lei()), artigo=vazia))
    assert codigos(c) == ["dispositivo_em_outro_lugar"] and "Está no § 1º." in dizeres(c)


def test_dispositivo_que_o_artigo_nao_tem():
    c = conferida("art. 1.022, IX, do CPC/2015")
    assert c.situacao == "nao_encontrada" and codigos(c) == ["dispositivo_nao_encontrado"]


def test_inciso_que_esta_no_paragrafo_e_nao_no_caput():
    c = conferida("art. 489, IV, do CPC/2015")
    assert c.situacao == "atencao" and codigos(c) == ["dispositivo_em_outro_lugar"]
    assert dizeres(c) == "No art. 489, o inciso IV não está no caput. Está no § 1º."
    c = conferida("art. 5º, § 2º, inciso XXXV, da Constituição Federal")
    assert c.situacao == "atencao" and "o inciso XXXV não está no § 2º. Está no caput." in dizeres(c)


@pytest.mark.parametrize("texto", ["inciso IV do art. 489, § 1º, do CPC/2015", "incisos IV e VI do art. 489 e § 1º do CPC/2015",
    "o § 3º e incisos I e II do art. 14 do CDC"])
def test_inciso_do_paragrafo_que_o_documento_tambem_diz(texto):
    c = conferida(texto)
    assert c.situacao == "confere" and not c.observacoes


def test_paragrafo_dito_que_nao_tem_o_inciso_nao_o_desculpa():
    c = conferida("inciso IV do art. 489, § 2º, do CPC/2015")
    assert codigos(c) == ["dispositivo_em_outro_lugar"] and "Está no § 1º." in dizeres(c)


@pytest.mark.parametrize("texto", ["art. 186 CC 2002", "art. 1.583, CC 2002", "art. 205 cc", "art. 927 cc 2002", "(CC 2002, art. 422)",
    "inciso III do art. 485, § 1º, do CPC", "inciso XVI do art. 37, § 10, da CF", "§ 2º e seus incisos I e II do art. 85 do CPC",
    "alínea a do art. 105, III, da CF", "inciso III do art. 105, alínea “c”, da CF", "art. 102, I, e, da CF"])
def test_forma_que_o_advogado_usa_confere(texto):
    assert conferida(texto).situacao == "confere"


@pytest.mark.parametrize("texto", ["art. 483, d, da CLT", "art. 483, d da CLT", "(CLT, art. 483, d)", "art. 482, alíneas a e b, da CLT",
    "art. 482, alíneas a, b e e, da CLT", "art. 482, e, da CLT", "art. 482, a, b e h, da CLT", "art. 652, f, da CLT"])
def test_alinea_sem_aspas_logo_depois_do_artigo_confere(texto):
    c = conferida(texto)
    assert c.situacao == "confere" and all(d["alinea"] for d in c.dados["dispositivos"])


def test_artigo_impossivel_continua_erro_quando_a_lei_vem_pelo_apelido():
    lista = citacoes("Nos termos do CPC, o art. 2.500 do Código de Ritos fixa o prazo.")
    conferir(lista, None, processos=False)
    assert [(c.chave, c.situacao) for c in lista] == [("norma:LEI:13105:2500", "erro")]


@pytest.mark.parametrize("texto", [
    "O DL 3.365/41 rege o feito. O art. 2º do decreto expropriatório dispõe: “Fica o Município autorizado a invocar o caráter de urgência no processo.”",
    "O DL 3.365/41 rege o feito. O art. 50 do Decreto é nulo.", "Conforme o DL 3.365/41, o art. 50 do decreto expropriatório é nulo.",
    "Praticou o crime do art. 157 do CP. O art. 2º do Decreto dispõe: “Concede-se o indulto natalino às pessoas condenadas a pena privativa de liberdade.”",
    "Violado o art. 71 da CLT. O art. 1.001 do decreto regulamentador é claro.",
    "Praticou o crime do art. 157 do CP. O art. 400 do referido decreto fixa o prazo.",
    "Vale o art. 18 da LC 101/2000. O art. 150 da mesma lei municipal é outro.",
    "Nos termos do CTN, o art. 300 do Código Tributário paulistano isenta.",
    "A LC 101/00 impõe limites; o art. 150 da lei complementar local não os observa.",
    "Nos termos do CPC, o art. 2.000 do Código de Processo português é outro.",
    "Há violação, no CPC, ao art. 1.022, II, e, da Constituição Federal, por ofensa ao art. 93, IX.",
    "Ofensa, no CPC, ao art. 1.022, II, e, da CF, aos incisos LIV e LV do art. 5º."])
def test_artigo_de_outra_norma_nao_e_cobrado_da_lei_dita_antes(texto):
    lista = citacoes(texto)
    conferir(lista, None, processos=False)
    assert {c.situacao for c in lista} <= {"confere", "nao_conferida"}, [(c.chave, dizeres(c)) for c in lista]


def test_alinea_e_que_o_artigo_da_lei_nao_tem():
    assert conferida("o art. 300, I, e, da CF.").situacao == "erro"
    assert conferida("o art. 5º, X, e, da CF.").situacao == "nao_encontrada"


@pytest.mark.parametrize("texto", ["art. 1º, inciso I-A, da Lei 8.072/1990", "o inciso VII-B do art. 1º da Lei 8.072/1990",
    "ART. 20, INCISO I-A, DA LEI 8.036/90", "o § 2º-A, inciso I, do art. 157 do CP", "o inciso I do § 2º-A do art. 157 do CP",
    "os §§ 2º e 2º-A do art. 157 do CP", "alínea a do art. 105, III, e alínea c da CF"])
def test_inciso_com_letra_e_alineas_dos_dois_lados_do_artigo_conferem(texto):
    assert conferida(texto).situacao == "confere"


def test_artigo_com_duas_letras_fica_sem_conferir():
    c = conferida("art. 359-M-A do Código Penal")
    assert c.situacao == "nao_conferida" and codigos(c) == ["artigo_sem_conferencia"] and "O art. 359-M-A não foi conferido" in dizeres(c)


def test_artigo_alem_do_ultimo_conferido_e_erro():
    c = conferida("art. 1.099 do CPC/2015")
    assert c.situacao == "erro" and codigos(c) == ["artigo_alem_do_ultimo"] and "1.072" in dizeres(c)
    for texto in ("art. 1.500 do CPC", "art. 130 do CDC", "art. 9.000 do Código Civil", "art. 5.000 da CLT", "art. 700 da CF", "art. 1.500 do CPC/1973"):
        assert conferida(texto).situacao == "erro", texto


def test_artigo_que_cabe_no_codigo_anterior_nao_e_erro():
    c = conferida("ação monitória do art. 1.102-A do CPC")
    assert c.situacao == "nao_encontrada" and "1973" in dizeres(c)


def test_ultimo_artigo_sem_conferencia_nunca_e_erro():
    assert tabelas.artigo("LEI", 9882, ALEM)["situacao"] == "insuficiente"          # só a publicação original: pode ter sido acrescentado depois
    c = conferida("art. 9.000 da Lei nº 9.882/1999")
    assert c.situacao == "nao_conferida" and codigos(c) == ["artigo_sem_conferencia"]


def test_lei_revogada_pede_atencao():
    c = conferida("art. 535 do CPC/1973")
    assert c.situacao == "atencao" and "lei_revogada" in codigos(c) and "13.105" in dizeres(c)


def test_revogacao_que_o_normas_leg_br_nao_acerta():
    """Ele marca a Lei de Usura como sem vigência, mas a Lei 14.905/2024, art. 3º, ainda a aplica. E não anotou a revogação da antiga Lei de Falências."""
    revogada = resposta("encontrado", artigo(situacao=""), norma_revogada=True)
    for fontes in (None, Fontes(lei=resposta("encontrado", lei(22626, 1933)), artigo=revogada)):
        c = conferida("art. 1º do Decreto nº 22.626/1933", fontes)
        assert c.situacao == "confere" and codigos(c) == []
    c = conferida("Decreto-Lei nº 7.661/1945")
    assert c.situacao == "atencao" and codigos(c) == ["lei_revogada"] and "11.101" in dizeres(c)


def test_fontes_que_divergem_sobre_a_revogacao():
    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)), artigo=resposta("encontrado", artigo(situacao=""), norma_revogada=True))
    c = conferida("art. 1º, I e II, da Lei nº 98.123/1999", f)
    assert c.situacao == "nao_conferida" and codigos(c) == ["fontes_divergem"]


def test_lei_mostra_o_nome_e_a_ementa_oficiais():
    c = conferida("Lei nº 9.099/1995")
    assert c.oficial["nome"] == "Lei nº 9.099, de 26 de setembro de 1995" and "Juizados Especiais" in c.oficial["ementa"] and c.situacao == "confere"


def test_ano_da_lei_que_diverge_pede_atencao():
    c = conferida("Lei nº 8.078/2010")
    assert c.situacao == "atencao" and codigos(c) == ["ano_diverge"] and "1990" in dizeres(c)


def test_lei_fora_da_tabela_sem_internet():
    c = conferida("Lei nº 14.123/2021")
    assert c.situacao == "nao_conferida" and codigos(c) == ["sem_tabela"]


@pytest.mark.parametrize("texto", ["Lei nº 18.742/2022", "Lei nº 18.742", "Lei Complementar nº 900/2010", "Emenda Constitucional nº 200/2024"])
def test_numero_acima_da_ultima_lei_federal(texto):
    """É o que mais denuncia a lei inventada. Mas as leis dos estados têm números maiores, e nem todo documento diz que a lei é estadual."""
    ultima = tabelas.ultima_lei({"Lei": "LEI", "Lei Complementar": "LCP", "Emenda Constitucional": "EMC"}[texto.partition(" nº")[0]])
    for consultar in (None, Fontes()):                                   # sem a internet, ou com a fonte fora do ar
        c = conferida(texto, consultar)
        assert c.situacao == "nao_encontrada" and codigos(c)[-1] == "acima_do_ultimo"
        assert f"{ultima['numero']:,}/{ultima['ano']}".replace(",", ".") in dizeres(c) and "estado" in dizeres(c)


@pytest.mark.parametrize("texto", ["Decreto nº 18.742/2022", "Decreto-Lei nº 9.999/1946", "Medida Provisória nº 9.999/2020"])
def test_o_que_recomecou_a_numeracao_nao_tem_ultimo_numero(texto):
    assert codigos(conferida(texto)) == ["sem_tabela"]


def test_lei_acima_da_ultima_que_a_fonte_encontra():
    ultima = tabelas.ultima_lei("LEI")                                   # a tabela é de um dia; a fonte, de hoje
    c = conferida(f"Lei nº {ultima['numero'] + 3}/{ultima['ano']}", Fontes(lei=resposta("encontrado", lei(ultima["numero"] + 3, ultima["ano"]))))
    assert c.situacao == "confere"


@pytest.mark.parametrize("texto", ["Lei nº 14.123/{}", "Decreto nº 12.123, de 3 de maio de {}", "art. 5º da Lei Complementar nº 98/{}", "Resolução nº 615/{} do CNJ"])
def test_lei_ou_ato_de_ano_que_ainda_nao_chegou_nao_pode_existir(texto):
    ano = date.today().year
    for consultar in (None, Fontes(lei=resposta("nao_encontrado"))):
        c = conferida(texto.format(ano + 1), consultar)
        assert c.situacao == "erro" and codigos(c) == ["ano_futuro"] and str(ano + 1) in dizeres(c)
    assert conferida(texto.format(ano)).situacao == "nao_conferida"


def test_lei_conhecida_com_ano_no_futuro_diz_o_ano_certo():
    c = conferida(f"Lei nº 8.078/{date.today().year + 5}")
    assert c.situacao == "atencao" and codigos(c) == ["ano_diverge"] and "1990" in dizeres(c)


QUE_VEM = f"{(date.today().year + 1) % 100:02d}"        # os dois algarismos de um ano que, neste século, ainda não chegou


@pytest.mark.parametrize("texto, chave, rotulo", [
    (f"Decreto nº 17.943/{QUE_VEM}", f"norma:DEC:17943/19{QUE_VEM}", f"Decreto 17.943/19{QUE_VEM}"),
    (f"Decreto nº 17.943, de 12/10/{QUE_VEM}", f"norma:DEC:17943/19{QUE_VEM}", f"Decreto 17.943/19{QUE_VEM}"),
    (f"Portaria nº 1.234/{QUE_VEM} do Ministério da Saúde", f"ato:portaria:MS:1234/19{QUE_VEM}", f"Portaria 1.234/19{QUE_VEM} (MS)"),
    ("Lei nº 3.071/16", "norma:LEI:3071", "Lei 3.071/1916 (CC/1916)"), ("art. 159 do Código Civil/16", "norma:LEI:3071:159", "Art. 159 do CC/1916"),
    ("Lei 14.905/24", "norma:LEI:14905", "Lei 14.905/2024"), ("Lei 8.078/90", "norma:LEI:8078", "Lei 8.078/1990 (CDC)"),
    ("LC 101/00", "norma:LCP:101", "Lei Complementar 101/2000"), ("Lei nº 98.123/99", "norma:LEI:98123/1999", "Lei 98.123/1999"),
    ("art. 17 do Decreto nº 2.681/12", "norma:DEC:2681/12:17", "Art. 17 do Decreto 2.681/12"),
    ("Decreto nº 2.044, de 31/12/08", "norma:DEC:2044/08", "Decreto 2.044/08"), ("Decreto nº 9.999/00", "norma:DEC:9999/00", "Decreto 9.999/00"),
    ("MP nº 2.048-26/0000", "norma:MPV:2048/0000", "Medida Provisória 2.048/0000"),
    ("Lei Estadual nº 3.071/16", "ato:lei estadual:?:3071/16", "Lei estadual 3.071/16"),
    ("Resolução nº 615/25 do CNJ", "ato:resolucao:CNJ:615/25", "Resolução 615/25 (CNJ)")])
def test_ano_com_dois_algarismos_so_ganha_o_seculo_que_se_sabe(texto, chave, rotulo):
    c = uma(texto)
    assert (c.chave, c.rotulo) == (chave, rotulo)


@pytest.mark.parametrize("texto, chaves", [
    ("Lei 8.078/90 e Lei nº 8.078/1990", ["norma:LEI:8078"]), ("Decreto 9.999/19. Decreto nº 9.999/2019.", ["norma:DEC:9999/2019"]),
    ("Decreto nº 9.999, de 3 de maio de 1919. Decreto 9.999/19.", ["norma:DEC:9999/1919"]),
    ("Lei 3.071/16. Lei 3.071/2016.", ["norma:LEI:3071", "norma:LEI:3071/2016"]),
    ("Resolução CNJ 615/2025. Resolução 615/25 do CNJ.", ["ato:resolucao:CNJ:615/2025"]),
    ("Decreto 9.999/19. Decreto 9.999/1919. Decreto 9.999/2019.", ["norma:DEC:9999/19", "norma:DEC:9999/1919", "norma:DEC:9999/2019"])])
def test_o_ano_inteiro_dito_no_documento_da_o_seculo_ao_abreviado(texto, chaves):
    assert [c.chave for c in citacoes(texto)] == chaves


@pytest.mark.parametrize("texto", [f"Decreto nº 17.943/{QUE_VEM}", f"Decreto nº 17.943, de 12/10/{QUE_VEM}",
    f"Portaria nº 1.234/{QUE_VEM} do Ministério da Saúde",
    f"Lei Estadual nº 1.234/{QUE_VEM}"])
def test_ano_que_o_programa_completou_nunca_e_de_ano_que_nao_chegou(texto):
    for consultar in (None, Fontes(lei=resposta("nao_encontrado"))):
        c = conferida(texto, consultar)
        assert c.situacao in ("nao_conferida", "nao_encontrada") and "ainda não chegou" not in dizeres(c) and "ano_futuro" not in codigos(c)


def test_codigo_civil_de_1916_com_dois_algarismos_so_diz_que_foi_revogado():
    for texto in ("art. 159 da Lei nº 3.071/16", "art. 159 da Lei nº 3.071/1916", "art. 159 do Código Civil/16"):
        c = conferida(texto)
        assert codigos(c) == ["lei_revogada", "artigo_sem_conferencia"] or codigos(c) == ["lei_revogada"], dizeres(c)
        assert "2016" not in c.rotulo + dizeres(c)


@pytest.mark.parametrize("texto, diz", [("Lei nº 8.078/12", "12"), ("Lei nº 8.078/85", "85"), ("Lei nº 8.078/2012", "2012"),
    ("Lei nº 8.078, de 11/9/05", "05")])
def test_ano_que_nao_e_o_da_lei_em_seculo_nenhum_continua_apontado_como_esta_escrito(texto, diz):
    c = conferida(texto)
    assert c.situacao == "atencao" and dizeres(c) == f"O documento diz {diz}, mas a lei com este número é de 1990."


def test_lei_de_seculo_duvidoso_e_perguntada_sem_o_ano():
    f = Fontes(lei=resposta("encontrado", lei(2681, 1912)))
    assert conferida("Decreto nº 2.681/12", f).situacao == "confere" and f.pedidos == [("lei", {"tipo": "DEC", "numero": 2681})]
    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)))
    assert dizeres(conferida("Lei nº 98.123/12", f)) == "O documento diz 12, mas a lei com este número é de 1999."
    c = conferida("Decreto nº 2.681/12", Fontes(lei=resposta("nao_encontrado")))
    assert c.situacao == "nao_encontrada" and "2012" not in dizeres(c) and "1912" not in dizeres(c)


@pytest.mark.parametrize("anos, situacao", [((1912, 1938, 1995), "confere"), ((1938, 2012), "confere"), ((1912, 2012), "nao_conferida"),
    ((1938, 1995), "nao_conferida")])
def test_entre_varias_leis_com_o_numero_vale_a_que_acaba_no_ano_escrito(anos, situacao):
    def leis(consulta: dict) -> dict:
        achadas = [lei(2681, ano) for ano in anos if consulta.get("ano") in (None, ano)]
        return resposta("encontrado" if len(achadas) == 1 else "insuficiente", *achadas)

    c = conferida("Decreto nº 2.681/12", Fontes(lei=leis))
    assert c.situacao == situacao, dizeres(c)
    assert situacao != "confere" or c.link.endswith(";2681") and any(f":{ano}-" in c.link for ano in (1912, 2012))


@pytest.mark.parametrize("texto", ["o art. 5º da CLT/17", "o art. 5º da CF/91", "o art. 5º do CDC/12"])
def test_lei_pelo_nome_com_ano_abreviado_que_nao_e_o_dela_nao_e_acusada(texto):
    """"CF/91" é a Constituição de 1891, e "CLT/17", a CLT depois da reforma."""
    c = conferida(texto)
    assert c.situacao == "nao_conferida" and codigos(c) == ["lei_nao_identificada"]


@pytest.mark.parametrize("texto, chave", [("art. 300 do CPC/15", "norma:LEI:13105:300"), ("art. 535 do CPC/73", "norma:LEI:5869:535"),
    ("art. 5º da CF/88", "norma:CON:1988:5"), ("art. 186 do CC/02", "norma:LEI:10406:186"), ("art. 159 do CC/16", "norma:LEI:3071:159")])
def test_lei_pelo_nome_com_o_ano_abreviado_certo(texto, chave):
    assert uma(texto).chave == chave


def test_ato_enunciado_e_lei_local_ficam_sem_conferir():
    for texto in ("Portaria nº 615/2025 da ANVISA", "Enunciado 23 da I Jornada de Direito Civil", "Lei Municipal nº 1.234/2010",
        "art. 10 do Regimento Interno do STJ"):
        c = conferida(texto)
        assert c.situacao == "nao_conferida" and codigos(c) == ["sem_fonte"], texto


def test_precedente_sem_internet():
    c = conferida(ACORDAO)
    assert c.situacao == "nao_conferida" and codigos(c) == ["sem_internet"] and c.link == tabelas.PESQUISA["STJ"]


def test_processo_com_digito_certo_fica_sem_procurar():
    c = conferida("processo nº 1002222-17.2020.8.26.0100")
    assert c.situacao == "nao_conferida" and codigos(c) == ["processo_nao_procurado"] and c.link == tabelas.PRIMEIRO_GRAU["TJSP"]


def numero_de_processo(ano: int, origem: str = "0100") -> str:
    sem_digito = f"1002222-00.{ano}.8.26.{origem}"
    return sem_digito.replace("-00.", f"-{tabelas.digito_cnj(sem_digito)}.")


@pytest.mark.parametrize("texto, onde", [
    ("processo nº 1002222-17.2020.8.26.0100", "PRIMEIRO_GRAU"), ("Execução Fiscal nº 1002222-17.2020.8.26.0100", "PRIMEIRO_GRAU"),
    ("Apelação Cível nº 1002222-17.2020.8.26.0100", "PESQUISA"), ("Embargos de Declaração Cível nº 1002222-17.2020.8.26.0100", "PESQUISA"),
    (f"processo nº {numero_de_processo(2020, '0000')}", "PESQUISA"), ("processo nº 1002222-17.2020.8.26.0100, Rel. Des. Fulano de Tal", "PESQUISA"),
    ("processo nº 1002222-17.2020.8.26.0100, 35ª Câmara de Direito Privado", "PESQUISA"), ("Súmula 9.954 do TJSP", "PESQUISA"),
    *((x, "PESQUISA") for x in (
        "TJSP, Ap. 1002222-17.2020.8.26.0100, j. 10/5/2022", "TJSP, Ap. Cível nº 1002222-17.2020.8.26.0100", "Ap nº 1002222-17.2020.8.26.0100",
        "Apelação com Revisão nº 1002222-17.2020.8.26.0100", "Apelação Cível (processo nº 1002222-17.2020.8.26.0100)",
        "EDcl 1002222-17.2020.8.26.0100", "ED nº 1002222-17.2020.8.26.0100", "Emb. Decl. nº 1002222-17.2020.8.26.0100",
        "Embargos Infringentes nº 1002222-17.2020.8.26.0100", "Reexame Necessário nº 1002222-17.2020.8.26.0100",
        "Agravo em Execução nº 1002222-17.2020.8.26.0100", "AI n. 1002222-17.2020.8.26.0100", "A.I. nº 1002222-17.2020.8.26.0100",
        "Apelação em Mandado de Segurança nº 1002222-17.2020.8.26.0100", "acórdão proferido no processo nº 1002222-17.2020.8.26.0100",
        "processo nº 1002222-17.2020.8.26.0100 (Apelação Cível)", "processo nº 1002222-17.2020.8.26.0100, Ap. Criminal, j. 10/5/2022",
        "processo nº 1002222-17.2020.8.26.0100, Órgão Especial")),
    *((x, "PRIMEIRO_GRAU") for x in (
        "processo nº 1002222-17.2020.8.26.0100, 2ª Turma Recursal", "acórdão da 2ª Turma Recursal, processo nº 1002222-17.2020.8.26.0100",
        "RI nº 1002222-17.2020.8.26.0100", "Cumprimento de Sentença nº 1002222-17.2020.8.26.0100", "Embargos à Execução nº 1002222-17.2020.8.26.0100",
        "Mandado de Segurança nº 1002222-17.2020.8.26.0100", "apelação contra a sentença do processo nº 1002222-17.2020.8.26.0100",
        "processo nº 1002222-17.2020.8.26.0100, 3ª Vara Cível", "o cap. 3 do laudo no processo nº 1002222-17.2020.8.26.0100",
        "não cabe apelação. Processo nº 1002222-17.2020.8.26.0100"))])
def test_o_link_do_tjsp_leva_aos_acordaos_ou_as_sentencas(texto, onde):
    """São duas pesquisas separadas: na das sentenças ninguém acha uma apelação."""
    assert "/cjsg/" in tabelas.PESQUISA["TJSP"] and "/cjpg/" in tabelas.PRIMEIRO_GRAU["TJSP"]
    assert conferida(texto).link == getattr(tabelas, onde)["TJSP"]


def test_a_classe_e_do_processo_dela_e_nao_do_vizinho():
    outro = numero_de_processo(2021)
    links = {c.dados["numero"]: c.link for c in _conferidas(f"processo nº 1002222-17.2020.8.26.0100, Ap. nº {outro}")}
    assert links == {"1002222-17.2020.8.26.0100": tabelas.PRIMEIRO_GRAU["TJSP"], outro: tabelas.PESQUISA["TJSP"]}
    links = {c.dados["numero"]: c.link for c in _conferidas(f"Ap. nº {outro} e processo nº 1002222-17.2020.8.26.0100")}
    assert links == {"1002222-17.2020.8.26.0100": tabelas.PRIMEIRO_GRAU["TJSP"], outro: tabelas.PESQUISA["TJSP"]}


def _conferidas(texto: str) -> list:
    lista = citacoes(texto)
    conferir(lista, None, processos=False)
    return lista


@pytest.mark.parametrize("ligacao", [" ", " nº ", " n. ", " n.º ", " n ", " número ", ": ", " - "])
@pytest.mark.parametrize("classe", ["Apelação Cível", "Agravo de Instrumento", "Recurso de Revista", "RR"])
def test_a_classe_do_processo_vale_com_qualquer_ligacao(classe, ligacao):
    c = uma(f"Conforme {classe}{ligacao}1002222-17.2020.8.26.0100, julgado pelo tribunal.")
    assert c.dados["classe"] == classe


def test_processo_de_ano_que_ainda_nao_chegou_nao_pode_existir():
    ano, f = date.today().year, Fontes()
    c = conferida(f"processo nº {numero_de_processo(ano + 1)}", f, processos=True)
    assert c.situacao == "erro" and codigos(c) == ["ano_futuro"] and str(ano + 1) in dizeres(c) and f.pedidos == []
    assert conferida(f"processo nº {numero_de_processo(ano)}").situacao == "nao_conferida"


def test_processo_de_outro_seculo_pede_atencao():
    """Há processo antigo com número novo (o mais antigo do país é de 1895), e por isso o ano sozinho não prova erro."""
    c = conferida(f"processo nº {numero_de_processo(1021)}")
    assert c.situacao == "atencao" and codigos(c) == ["ano_antigo", "processo_nao_procurado"] and "1021" in dizeres(c)
    assert "ano_antigo" not in codigos(conferida(f"processo nº {numero_de_processo(1971)}"))


@pytest.mark.parametrize("de, para, codigo, diz", [
    ("julgado em 14/2/2022", "julgado em 14/2/{ano}", "data_futura", "14/02/{ano}"), ("DJe de 17/2/2022", "DJe de 17/2/{ano}", "data_futura", "17/02/{ano}"),
    ("julgado em 14/2/2022", "julgado em 31/2/2022", "data_impossivel", "31/2/2022"), ("julgado em 14/2/2022", "julgado em 31/2/22", "data_impossivel", "31/2/22"),
    ("DJe de 17/2/2022", "DJe de 31 de junho de 2022", "data_impossivel", "31 de junho de 2022")])
def test_data_do_julgado_que_nao_existe_ou_ainda_nao_chegou(de, para, codigo, diz):
    ano = date.today().year + 1
    for texto in (ACORDAO, f"Apelação Cível nº 1002222-17.2020.8.26.0100, julgado em 14/2/2022, DJe de 17/2/2022"):
        c = conferida(texto.replace(de, para.format(ano=ano)))
        assert c.situacao == "atencao" and codigos(c)[0] == codigo and diz.format(ano=ano) in dizeres(c), texto
        assert conferida(texto).situacao == "nao_conferida"


@pytest.mark.parametrize("pagina", ["p. 30-31-32", "p. 10-11-12", "p. 10–11–12", "p.10-11-12", "pp. 10-11-12", "pág. 10-11-12",
    "págs. 10-11-12", "fl. 10-11-12", "fls. 30-31-32"])
@pytest.mark.parametrize("diario", ["DJe 91, ", "DJe, ", "publicado no DJe, "])
def test_pagina_do_diario_nao_e_data_da_publicacao(diario, pagina):
    c = conferida(f"REsp 1.234.567/SP, Rel. Min. Fulano de Tal, Terceira Turma, j. 10/05/2022, {diario}{pagina}.")
    assert (c.dados["julgado_em"], c.dados["publicado_em"], codigos(c)) == ("2022-05-10", "", ["sem_internet"])


@pytest.mark.parametrize("escrita, dia", [("p. 17/2/2022", "2022-02-17"), ("p. 17/2/22", "2022-02-17"), ("p. 17.2.2022", "2022-02-17"),
    ("DJe 17-2-2022", "2022-02-17"), ("DJe 17/2/22, p. 30-31-32", "2022-02-17"),
    ("p. 30-31-32, DJe 17/2/2022", "2022-02-17"), ("DJe 17-2-22", "2022-02-17")])
def test_data_da_publicacao_continua_lida(escrita, dia):
    assert uma(f"REsp 1.234.567/SP, j. 10/02/2022, {escrita}.").dados["publicado_em"] == dia


def test_data_do_julgado_com_dois_algarismos_continua_com_a_folga_de_um_ano():
    c = conferida(ACORDAO.replace("DJe de 17/2/2022", f"DJe de 17/2/{QUE_VEM}"))
    assert codigos(c)[0] == "data_futura" and f"17/02/{date.today().year + 1}" in dizeres(c)


def test_processo_com_digito_errado_e_erro_sem_adivinhar_o_certo():
    c = conferida("processo nº 1002222-44.2020.8.26.0100")
    assert c.situacao == "erro" and codigos(c) == ["digito_errado"] and "17" not in dizeres(c)


def test_um_so_algarismo_trocado_pelo_ocr_da_o_numero_provavel():
    certo = "1002222-17.2020.8.26.0100"
    trocado = "1052222-17.2020.8.26.0100"
    c = conferida(f"processo nº {trocado}")
    assert c.situacao == "erro" and certo in dizeres(c)


def test_tribunal_que_o_numero_nao_pode_ter_e_erro():
    d = tabelas.digito_cnj("0001234-00.2020.8.28.0001")
    c = conferida(f"processo nº 0001234-{d}.2020.8.28.0001")
    assert c.situacao == "erro" and codigos(c) == ["tribunal_do_numero"]


@pytest.mark.parametrize("meio", ["4.90", "5.90"])
def test_conselhos_da_justica_existem(meio):
    d = tabelas.digito_cnj(f"0001234-00.2020.{meio}.0000")
    assert conferida(f"processo nº 0001234-{d}.2020.{meio}.0000").situacao == "nao_conferida"


def test_digito_errado_em_texto_de_ocr_nao_e_erro():
    (c,) = reconhecer(Leitura("pdf", [Trecho("processo nº 1002222-44.2020.8.26.0100", pagina=1, camada="ocr")]))
    conferir([c], None, processos=False)
    assert c.situacao == "atencao" and codigos(c) == ["leitura_incerta"]


def test_lei_e_artigo_consultados():
    f = Fontes(lei=resposta("encontrado", lei()), artigo=resposta("encontrado", artigo("Os embargos suprem omissão.")))
    c = conferida("art. 1.022, II, do CPC", f)
    assert f.pedidos == [("lei", {"tipo": "LEI", "numero": 13105, "ano": 2015}),
                         ("artigo", {"urn": CPC, "artigo": "1022", "letra": "", "paragrafo": "", "inciso": "II", "alinea": ""})]
    assert c.situacao == "confere" and c.oficial["texto"] == "Os embargos suprem omissão." and c.fonte == {"nome": "Fonte de teste",
        "link": "https://fonte.example/", "em": "2026-12-20", "internet": True}


def test_lei_que_a_fonte_nao_tem():
    c = conferida("Lei nº 14.123/2021", Fontes(lei=resposta("nao_encontrado")))
    assert c.situacao == "nao_encontrada" and "o que foi procurado, na fonte de teste" in dizeres(c)


def test_lei_de_outro_ano_na_fonte():
    c = conferida("Lei nº 98.123/2031", Fontes(lei=resposta("nao_encontrado", lei(98123, 1999))))
    assert c.situacao == "atencao" and codigos(c) == ["ano_diverge"] and "1999" in dizeres(c)


def test_lei_que_a_fonte_diz_revogada():
    c = conferida("Lei nº 98.123/1999", Fontes(lei=resposta("encontrado", lei(98123, 1999, revogada=True, revogada_por="Lei nº 99.000 de 2020"))))
    assert c.situacao == "atencao" and "99.000" in dizeres(c) and c.oficial["revogada_por"] == "Lei nº 99.000 de 2020"


def test_artigo_alem_do_ultimo_que_a_fonte_mostra():
    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)), artigo=resposta("nao_encontrado", ultimo_artigo=40))
    assert conferida("art. 90 da Lei nº 98.123/1999", f).situacao == "erro"
    f.respostas["artigo"] = resposta("nao_encontrado", ultimo_artigo=400)
    assert conferida("art. 90, IX, da Lei nº 98.123/1999", f).situacao == "nao_encontrada"
    f.respostas["artigo"] = resposta("insuficiente", ultimo_artigo="")
    assert conferida("art. 90 da Lei nº 98.123/1999", f).situacao == "nao_conferida"


def test_fonte_desatualizada_nao_contradiz_a_tabela():
    f = Fontes(lei=resposta("encontrado", lei(10406, 2002)), artigo=resposta("nao_encontrado", ultimo_artigo=1500))
    c = conferida("art. 2.028 do Código Civil", f)
    assert c.situacao == "confere" and c.fonte["internet"] is False
    assert conferida("art. 2.040, IX, do Código Civil", f).situacao == "nao_encontrada" and conferida("art. 2.900 do Código Civil", f).situacao == "erro"


def test_artigo_com_a_fonte_fora_do_ar_usa_o_texto_do_programa():
    c = conferida("art. 1.022, II, do CPC", Fontes(lei=resposta("encontrado", lei())))
    assert c.situacao == "confere" and c.fonte["internet"] is False and "omissão" in c.oficial["texto"]


def test_texto_de_outro_dispositivo_do_mesmo_artigo_confere_pelo_artigo_inteiro():
    inteiro = "Art. 10. O fornecedor responde pelos danos que causar ao consumidor. Parágrafo único. O prazo para reclamar é de noventa dias corridos."
    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)), artigo=lambda q: resposta("encontrado", artigo("O prazo é outro." if q["paragrafo"]
        else inteiro)))
    c = conferida("art. 10, parágrafo único, da Lei nº 98.123/1999: “O fornecedor responde pelos danos que causar ao consumidor.”", f)
    assert c.situacao == "confere"


def test_texto_que_a_fonte_mandou_cortado_nao_desmente_o_citado():
    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)), artigo=resposta("encontrado", artigo("O fornecedor responde pelos danos que causar ao…")))
    c = conferida("art. 10 da Lei nº 98.123/1999: “O prazo para reclamar é de noventa dias corridos.”", f)
    assert c.situacao == "nao_conferida" and codigos(c) == ["texto_cortado"]


def test_texto_cortado_parecido_com_o_citado_tambem_nao_desmente():
    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)),
               artigo=resposta("encontrado", artigo("O fornecedor responde pelos danos que causar ao consumidor em…")))
    c = conferida("art. 10 da Lei nº 98.123/1999: “O fornecedor responde pelos danos que causar ao consumidor em razão do serviço.”", f)
    assert c.situacao == "nao_conferida" and codigos(c) == ["texto_cortado"]


def test_artigo_que_nao_veio_nao_desmente_o_caput_transcrito_com_o_inciso():
    def artigos(consulta: dict) -> dict:
        if not consulta["inciso"]:
            raise Indisponivel("indisponivel", "a fonte não respondeu")
        return resposta("encontrado", artigo("II - reclamar do serviço em noventa dias;"))

    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)), artigo=artigos)
    c = conferida("art. 10, II, da Lei nº 98.123/1999: “São direitos do usuário, sem prejuízo de outros: II - reclamar do serviço em noventa dias.”", f)
    assert c.situacao == "nao_conferida" and codigos(c) == ["texto_cortado"]


def test_publicacao_original_nao_desmente_o_texto_citado():
    f = Fontes(lei=resposta("encontrado", lei(98123, 1999)), artigo=resposta("encontrado", artigo("O fornecedor responde pelos danos que causar.", original=True,
                                                                                                   situacao="", nota="publicação original")))
    c = conferida("art. 10 da Lei nº 98.123/1999: “O prazo para reclamar é de noventa dias corridos.”", f)
    assert c.situacao == "nao_conferida" and codigos(c) == ["texto_original"] and c.oficial["nota"] == "publicação original"
    assert conferida("art. 10 da Lei nº 98.123/1999: “O fornecedor responde pelos danos que causar.”", f).situacao == "confere"


def test_adct_nao_e_procurado_no_texto_da_constituicao():
    f = Fontes(lei=resposta("encontrado", lei()))
    c = conferida('art. 10, II, "b", do ADCT', f)
    assert "artigo" not in [x for x, _ in f.pedidos] and c.situacao == "nao_conferida"


def test_tema_consultado_vale_mais_que_a_tabela():
    item = {"numero": 1076, "tribunal": "STJ", "situacao": "Trânsito em Julgado", "questao": "Q", "tese": "Tese nova do tema.", "orgao": "CE",
        "afetado_em": "", "julgado_em": "", "link": ""}
    c = conferida("Tema 1.076 do STJ", Fontes(tema_stj=resposta("encontrado", item)))
    assert c.situacao == "confere" and c.oficial["tese"] == "Tese nova do tema." and c.fonte["internet"]


def test_tema_novo_demais_para_a_tabela_e_achado_na_fonte():
    item = {"numero": 1600, "tribunal": "STJ", "situacao": "Afetado", "questao": "Q", "tese": "", "orgao": "S2", "afetado_em": "2027-02-01",
        "julgado_em": "", "link": ""}
    assert conferida("Tema 1.600 do STJ", Fontes(tema_stj=resposta("encontrado", item))).situacao == "confere"


def test_tema_com_a_fonte_fora_do_ar_usa_a_tabela():
    c = uma("Tema 1.076 do STJ")
    r = conferir([c], Fontes(), processos=False)
    assert c.situacao == "confere" and not c.fonte["internet"] and "indisponivel" in [x["situacao"] for x in r["fontes"]]


def test_acordao_igual_ao_da_fonte_confere():
    f = Fontes(acordao_stj=resposta("encontrado", acordao()))
    c = conferida(ACORDAO, f)
    assert c.situacao == "confere" and c.observacoes == [] and c.oficial["relator"] == "FULANO DE TAL PEREIRA"
    assert f.pedidos == [("acordao_stj", {"classe": "AgInt no AREsp", "numero": 1500123, "uf": "SP", "orgao": "3ª Turma", "julgado_em": "2022-02-14",
        "publicado_em": "2022-02-17"})]


@pytest.mark.parametrize("campo,valor,codigo", [("relator", "SICRANA LOPES", "relator_diverge"), ("orgao", "QUARTA TURMA", "orgao_diverge"),
    ("julgado_em", "2020-01-01", "julgado_em_diverge"),
                                                ("publicado_em", "2020-01-01", "publicado_em_diverge"), ("uf", "RJ", "uf_diverge")])
def test_dado_do_acordao_que_diverge_pede_atencao(campo, valor, codigo):
    c = conferida(ACORDAO, Fontes(acordao_stj=resposta("encontrado", acordao(**{campo: valor}))))
    assert c.situacao == "atencao" and codigos(c) == [codigo]


def test_acordao_certo_e_o_que_menos_diverge():
    outro = acordao(relator="SICRANA LOPES", julgado_em="2019-05-05", publicado_em="2019-05-09")
    assert conferida(ACORDAO, Fontes(acordao_stj=resposta("encontrado", outro, acordao()))).situacao == "confere"


@pytest.mark.parametrize("citado,oficial", [("Fulano Pereira", "MIN. FULANO DE TAL PEREIRA (1140)"), ("Bôas Quintela",
    "SICRANO VILAR BÔAS QUINTELA"), ("F. Pereira", "FULANO DE TAL PEREIRA"),
                                            ("Beltrano Aragao Filho", "BELTRANO ARAGÃO"), ("Hermano Beltrão", "FULANO HERMANO DE QUEIROZ E BELTRÃO")])
def test_mesmo_relator_escrito_de_outro_jeito(citado, oficial):
    c = conferida(ACORDAO.replace("Fulano de Tal Pereira", citado), Fontes(acordao_stj=resposta("encontrado", acordao(relator=oficial))))
    assert c.situacao == "confere", dizeres(c)


def test_relator_do_acordao_vencedor_tambem_vale():
    texto = "REsp 1.500.123/SP, relator Ministro Fulano de Tal, relatora para acórdão Ministra Beltrana Dias, Terceira Turma, julgado em 14/2/2022"
    assert conferida(texto, Fontes(acordao_stj=resposta("encontrado", acordao(relator="BELTRANA DIAS")))).situacao == "confere"


def test_publicacao_no_dia_seguinte_a_disponibilizacao_nao_diverge():
    assert conferida(ACORDAO, Fontes(acordao_stj=resposta("encontrado", acordao(publicado_em="2022-02-18")))).situacao == "confere"


def test_trecho_que_nao_esta_na_ementa_deixa_o_acordao_sem_conferir():
    f = Fontes(acordao_stj=resposta("encontrado", acordao()))
    assert conferida(f"“{SUMULA_7}” ({ACORDAO})", f).situacao == "confere"
    c = conferida(f"“É devida indenização por dano moral em todo atraso de voo, sem exceção alguma.” ({ACORDAO})", f)
    assert c.situacao == "nao_conferida" and codigos(c) == ["texto_fora_da_ementa"]


def test_acordao_nao_encontrado_diz_onde_foi_procurado_e_nunca_e_erro():
    c = conferida(ACORDAO, Fontes(acordao_stj=resposta("nao_encontrado")))
    assert c.situacao == "nao_encontrada" and "o que foi procurado, na fonte de teste" in dizeres(c)
    assert conferida(ACORDAO, Fontes(acordao_stj=resposta("insuficiente"))).situacao == "nao_conferida"


def test_precedente_de_outro_tribunal_nao_e_pedido_ao_stj():
    f = Fontes()
    c = conferida("RE 9.631.240/MG", f)
    assert f.pedidos == [] and c.situacao == "nao_conferida" and c.link == tabelas.PESQUISA["STF"]


def test_processo_so_e_procurado_quando_a_pessoa_pede():
    f = Fontes(processo=resposta("encontrado", {"numero": "1002222-17.2020.8.26.0100", "tribunal": "TJSP", "classe": "Apelação Cível", "orgao": "",
        "relator": "", "julgado_em": "",
                                                "publicado_em": "", "ementa": "", "grau": "", "link": ""}))
    assert conferida("processo nº 1002222-17.2020.8.26.0100", f).situacao == "nao_conferida" and f.pedidos == []
    assert conferida("processo nº 1002222-17.2020.8.26.0100", f, processos=True).situacao == "confere"
    assert f.pedidos == [("processo", {"numero": "1002222-17.2020.8.26.0100"})]


def test_processo_com_digito_errado_nao_e_procurado():
    f = Fontes()
    assert conferida("processo nº 1002222-44.2020.8.26.0100", f, processos=True).situacao == "erro" and f.pedidos == []


def test_relator_do_processo_que_diverge():
    item = {"numero": "1002222-17.2020.8.26.0100", "tribunal": "TJSP", "classe": "Apelação Cível", "orgao": "35ª Câmara de Direito Privado",
        "relator": "Sicrana Lopes", "julgado_em": "2021-03-10",
            "publicado_em": "", "ementa": "", "grau": "2º grau", "link": ""}
    texto = "Apelação Cível 1002222-17.2020.8.26.0100, Rel. Des. Fulano da Silva, 35ª Câmara de Direito Privado, j. 10/03/2021"
    assert codigos(conferida(texto, Fontes(processo=resposta("encontrado", item)), processos=True)) == ["relator_diverge"]


def test_publicacao_do_diario_nao_serve_para_contestar_o_julgamento():
    item = {"numero": "1002222-17.2020.8.26.0100", "tribunal": "TJSP", "classe": "Apelação Cível", "orgao": "1ª Vara Cível", "relator": "",
        "julgado_em": "", "publicado_em": "2026-01-10",
            "ementa": "", "grau": "", "link": ""}
    texto = "Apelação Cível 1002222-17.2020.8.26.0100, Rel. Des. Fulano da Silva, 35ª Câmara de Direito Privado, j. 10/03/2021, DJe 12/03/2021"
    c = conferida(texto, Fontes(processo=resposta("encontrado", item)), processos=True)
    assert c.situacao == "confere" and codigos(c) == ["so_o_processo"]


def test_ordem_das_consultas_e_pedidos_iguais_juntos():
    f = Fontes(lei=resposta("encontrado", lei()), artigo=resposta("encontrado", artigo()), acordao_stj=resposta("encontrado", acordao()),
        processo=resposta("nao_encontrado"))
    lista = citacoes(f"Processo 1002222-17.2020.8.26.0100. {ACORDAO}. Tema 1.076 do STJ. Art. 489 do CPC. Art. 1.022 do CPC.")
    r = conferir(lista, f, processos=True)
    assert [x for x, _ in f.pedidos] == ["lei", "artigo", "artigo", "tema_stj", "acordao_stj", "processo"] and r["consultas"] == 6


def test_fonte_que_falha_tres_vezes_seguidas_deixa_de_ser_chamada():
    f = Fontes()
    lista = citacoes(". ".join(f"REsp {n}/SP" for n in range(1500001, 1500007)))
    r = conferir(lista, f, processos=False)
    assert len(lista) == 6 and len(f.pedidos) == r["consultas"] == 3 and {c.situacao for c in lista} == {"nao_conferida"}
    assert all(codigos(c) == ["fonte_nao_respondeu"] for c in lista) and "3 falhas seguidas" in dizeres(lista[-1])
    assert "indisponivel" in [x["situacao"] for x in r["fontes"]]


def test_tribunal_fora_do_ar_nao_para_os_outros():
    def processos(consulta: dict) -> dict:
        if ".8.16." in consulta["numero"]:
            raise Indisponivel("indisponivel", "o site respondeu com erro")
        return resposta("encontrado", {"numero": consulta["numero"], "tribunal": "TJDFT", "relator": "", "ementa": ""})

    numeros = [f"{n:07d}-{tabelas.digito_cnj(f'{n:07d}-00.2020.{meio}.0001')}.2020.{meio}.0001" for n, meio in
               ((1001, "8.16"), (1002, "8.16"), (1003, "8.16"), (1004, "8.16"), (1005, "8.07"))]
    f = Fontes(processo=processos)
    lista = citacoes(". ".join(f"Processo nº {n}" for n in numeros))
    conferir(lista, f, processos=True)
    assert [c.situacao for c in lista] == ["nao_conferida"] * 4 + ["confere"] and len(f.pedidos) == 4


def test_consulta_desligada_no_meio_do_trabalho():
    def artigos(consulta: dict) -> dict:
        raise Indisponivel("desligada", "a administração desligou a consulta")

    f = Fontes(lei=lambda consulta: resposta("encontrado", lei(98123, 1999) if consulta["numero"] == 98123 else lei()), artigo=artigos)
    lista = citacoes(f"Art. 10 da Lei nº 98.123/1999. Lei nº 98.123/1999. Art. 1.022 do CPC. Tema 1.076 do STJ. {ACORDAO}.")
    r = conferir(lista, f, processos=True)
    assert r["desligada_no_meio"] is True and r["consultas"] == 2 and [x for x, _ in f.pedidos] == ["lei", "lei", "artigo"]
    assert "desligada" not in [x["situacao"] for x in r["fontes"]] and r["adiadas"] == 0
    assert {c.chave: (c.situacao, codigos(c)) for c in lista} == {
        "norma:LEI:98123/1999:10": ("nao_conferida", ["artigo_sem_conferencia"]), "norma:LEI:98123/1999": ("confere", []),
        "norma:LEI:13105:1022": ("confere", []),
        "tema:STJ:1076": ("confere", []), "precedente:STJ:AgInt no AREsp:1500123": ("nao_conferida", ["sem_internet"])}
    assert conferir(lista[:1], None, processos=False)["desligada_no_meio"] is False


def test_falha_isolada_nao_para_a_fonte():
    vez = iter([Indisponivel("tempo_excedido", "demorou")] * 2 + [resposta("nao_encontrado")] + [Indisponivel("tempo_excedido",
        "demorou")] * 2 + [resposta("nao_encontrado")])
    f = Fontes(acordao_stj=lambda _: next(vez))
    conferir(citacoes(". ".join(f"REsp {n}/SP" for n in range(1500001, 1500007))), f, processos=False)
    assert len(f.pedidos) == 6


def test_pedido_que_a_fonte_recusa_nao_conta_como_falha_dela():
    f = Fontes(acordao_stj=Indisponivel("pedido_invalido", "a consulta não está no formato aceito"))
    conferir(citacoes(". ".join(f"REsp {n}/SP" for n in range(1500001, 1500006))), f, processos=False)
    assert len(f.pedidos) == 5


def test_consultas_de_um_documento_tem_prazo(monkeypatch):
    agora = [1000.0]
    monkeypatch.setattr(conferencia, "monotonic", lambda: agora[0])

    def demorada(fonte: str, consulta: dict) -> dict:
        agora[0] += 100
        return resposta("nao_encontrado")

    lista = citacoes(". ".join(f"REsp {n}/SP" for n in range(1500001, 1500011)))
    r = conferir(lista, demorada, processos=False)
    assert (r["consultas"], r["adiadas"]) == (6, 4) and [codigos(c)[0] for c in lista] == ["nao_encontrado"] * 6 + ["consulta_adiada"] * 4
    assert {c.situacao for c in lista[6:]} == {"nao_conferida"} and "tempo reservado" in dizeres(lista[-1])


def test_sem_tempo_para_a_internet_vale_a_tabela():
    f = Fontes(tema_stj=resposta("nao_encontrado"))
    lista = citacoes("Tema 1.076 do STJ e art. 1.022 do CPC")
    r = conferir(lista, f, processos=False, prazo_s=0)
    assert not f.pedidos and r["adiadas"] == 3 and {c.situacao for c in lista} == {"confere"} and not any(c.fonte["internet"] for c in lista)


@pytest.mark.parametrize("estranha", [{}, {"situacao": "encontrado"}, {"situacao": "encontrado", "itens": []}, {"situacao": "outra", "itens": [{}]},
    {"situacao": "encontrado", "itens": [None]}, {"situacao": "encontrado", "itens": 5},
                                      {"situacao": "encontrado", "itens": [{"relator": 5, "ementa": None, "link": "javascript:alert(1)"}], "fonte": None}])
def test_resposta_fora_do_formato_nao_derruba_nem_confirma(estranha):
    c = conferida(ACORDAO, Fontes(acordao_stj=estranha))
    assert c.link.startswith("https://") and all(isinstance(v, str) for v in c.oficial.values()) and c.situacao in ("nao_conferida", "atencao", "confere")
    assert c.situacao == "nao_conferida" or estranha.get("fonte", 0) is None


def test_mesmo_texto_atribuido_a_dois_artigos_basta_estar_em_um():
    lista = citacoes("Os arts. 505 e 507 do CPC dispõem: “Nenhum juiz decidirá novamente as questões já decididas relativas à mesma lide”.")
    conferir(lista, None, processos=False)
    assert len(lista) == 2 and {c.situacao for c in lista} == {"confere"}


def test_contagens_fontes_e_andamento():
    passos = []
    lista = citacoes("Súmula 7/STJ, Súmula 603/STJ, Súmula 0/STJ, Súmula 999/STJ e Resolução nº 615/2025 do CNJ")
    r = conferir(lista, None, processos=False, avancar=lambda feitas, total: passos.append((feitas, total)))
    assert {k: r[k] for k in SITUACOES} == {"confere": 1, "atencao": 1, "erro": 1, "nao_encontrada": 1, "nao_conferida": 1} and r["consultas"] == 0
    assert r["fontes"] == [{"nome": tabelas.FONTES["sumula:STJ"]["nome"], "situacao": "ok"}] and passos[-1] == (5, 5)


def test_nenhuma_mensagem_acusa_e_nenhum_link_leva_o_numero():
    fontes = [None, Fontes(), *(Fontes(**{f: resposta(s) for f in ("lei", "artigo", "tema_stj", "acordao_stj", "processo")})
        for s in ("nao_encontrado", "insuficiente"))]
    texto = ". ".join(c["texto"] for c in CASOS)
    for consultar in fontes:
        lista = citacoes(texto)
        conferir(lista, consultar, processos=True)
        for c in lista:
            assert not PROIBIDAS.search(dizeres(c)) and " — " not in dizeres(c), dizeres(c)
            assert c.situacao in SITUACOES and (c.link == "" or c.link.startswith("https://"))
            assert c.tipo != "processo" or c.dados["numero"] not in c.link and re.sub(r"\D", "", c.dados["numero"]) not in c.link
            assert c.situacao == "confere" or c.observacoes, c.chave


def test_precedente_nunca_e_erro():
    lista = citacoes(". ".join(c["texto"] for c in CASOS))
    conferir(lista, None, processos=False)
    assert "erro" not in {c.situacao for c in lista if c.tipo == "precedente"}


@pytest.mark.parametrize("pedaco", ["art. ", "arts. 1, 2, 3, ", "art. 5º, § 1º, I, a, e ", "Súmula ", "Súmulas 1, 2, 3, ", "(", "“aspas ", '"', "1.",
    "0", "0000000-00.", "O0lI", "REsp ", "AgInt no ", "Rel. Min. ", "de ",
                                    "Lei n. ", "lei complementar ", "- \n", "\n ", "Tema 1 e ", "IRDR ", "OJ ", "Fulano De ", "\u00ad",
                                    "código de processo ", "c/c ",
                                    "Ap. 1002222-17.2020.8.26.0100, ", "p. 1-1-", "Decreto 9.999/19. ", "incisos I, II, ",
                                    "in verbis: ", ", que, em seu ", "e o inciso I "])
def test_texto_repetido_nao_faz_a_leitura_demorar(pedaco):
    texto = pedaco * (120_000 // len(pedaco))
    antes = time.process_time()
    citacoes(texto)
    assert time.process_time() - antes < 4


@pytest.mark.parametrize("repetido", ["A Súmula 7 do STJ, in verbis: a pretensão de simples reexame de prova não enseja recurso especial, ",
    "Diz a Súmula 7 do STJ: “A pretensão de simples reexame de prova não enseja recurso especial”, "])
def test_transcricao_repetida_num_paragrafo_so_nao_demora(repetido):
    texto = repetido * (300_000 // len(repetido))
    antes = time.process_time()
    citacoes(texto)
    assert time.process_time() - antes < 4


def test_comparar_lista_enorme_nao_demora():
    antes = time.process_time()
    comparar("a pretensão: " * 110 + "de outra coisa", "\n".join(f"{'I' * (n % 3 + 1)} - a pretensão:" for n in range(3000)))
    assert time.process_time() - antes < 3


NO_LIMITE = [("Súmula 7 do STJ. ", 1), ("Súmulas 1, 2, 3, 4 e 5 do STJ. ", 5), ("Tema 100 do STJ. ", 1), ("Temas 101, 102 e 103 do STJ. ", 3),
    ("IRDR 5 do TJSP. ", 1), ("OJs 10, 11 e 12 da SBDI-1 do TST. ", 3), ("Enunciados 10, 11 e 12 do FPPC. ", 3), ("REsp 1.234.567/SP. ", 1),
    ("REsps 1.234.567/SP e 1.234.568/SP. ", 2),
    ("0000001-02.2020.8.26.0100. ", 1), ("Lei 100/90. ", 1), ("Leis 100/90, 101/90 e 102/90. ", 3), ("Resolução CNJ 100/2020. ", 1),
    ("art. 186 c/c ", 1), ("arts. 186, 187 e 188 c/c ", 3), ("arts. 1º a 30 c/c ", 30), ("art. 5º, I a LX, c/c ", 60),
    ("incisos I, II e III do art. 5º c/c ", 3), ("arts. 8º do CPC e 9º do CPC. ", 2), ("art. 5º da CF, incisos I a LX. ", 60)]


@pytest.mark.parametrize("frase,quantas", NO_LIMITE, ids=[f for f, _ in NO_LIMITE])
def test_citacoes_demais_param_a_leitura(monkeypatch, frase, quantas):
    monkeypatch.setattr(leitor, "MAX_MENCOES", 4 * quantas)
    citacoes(frase * 4)
    with pytest.raises(ErroVerificacao) as e:
        citacoes(frase * 5)
    assert e.value.codigo == "citacoes_demais"
    assert e.value.mensagem == "O documento tem citações demais para uma verificação. Divida-o em partes e verifique cada uma."


def test_a_leitura_para_antes_de_guardar_o_que_passa_do_limite(monkeypatch):
    monkeypatch.setattr(leitor, "MAX_MENCOES", 100)
    texto = "art. 5º, § 1º, I a LX, § 2º, I a LX, § 3º, I a LX, da CF. " * 20_000
    antes = time.process_time()
    with pytest.raises(ErroVerificacao):
        citacoes(texto)
    assert time.process_time() - antes < 3


def test_um_milhao_de_letras_no_tempo_combinado():
    base = " ".join(c["texto"] for c in CASOS) + " O pedido foi julgado procedente, e a parte contrária recorreu da decisão no prazo legal, sem preliminares. " * 60
    texto = (base * (1_000_000 // len(base) + 1))[:1_000_000]
    antes = time.process_time()
    achadas = citacoes(texto)
    assert time.process_time() - antes <= 8 and len(achadas) > 300        # a meta é 4 s; a folga é para máquina ocupada


def test_comparar_textos_grandes_nao_demora():
    antes = time.process_time()
    comparar("a de " * 300, "de a o " * 20_000)
    assert time.process_time() - antes < 3
