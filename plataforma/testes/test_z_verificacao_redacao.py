"""Sinais de texto sem revisão (VER-01): sobra de ferramenta de IA, campo de modelo vazio, marcação sem converter e data que não existe.

As frases são inventadas. As da lista `COMUM` são o que documentos de verdade trazem e não pode ser acusado; as três primeiras expressões da
ferramenta original que acusavam texto comum ("[RE 827996]", "{{REsp 1820543}}" e "como inteligência artificial,") estão nela."""
from __future__ import annotations

import time

import pytest

from autospdf.verificacao import redacao
from autospdf.verificacao.modelo import Leitura, Trecho

ACUSA = {
    "marca_de_ia": [
        "Como um modelo de linguagem, não posso fornecer aconselhamento jurídico.", "Como modelo de linguagem de IA, eu não vejo processos sigilosos.",
        "Como uma inteligência artificial, não tenho opinião sobre o caso.", "Enquanto assistente de IA, meu papel é ajudar com a redação.",
        "Sou apenas um modelo de linguagem e posso errar.", "Os dados vão até a minha última atualização, em janeiro de 2025.",
        "Minha data de corte é outubro de 2023.", "Não tenho acesso a bases de dados jurídicas em tempo real.", "Não tenho acesso aos dados do tribunal em tempo real.",
        "Não consigo consultar os sites dos tribunais em tempo real.", "Não posso oferecer orientação jurídica sobre este ponto.",
        "As an AI language model, I cannot provide legal advice.", "As of my last knowledge update, the statute was in force.",
        "A tese foi firmada :contentReference[oaicite:0]{index=0}.", "O tema foi julgado em 2019 (turn0search3).", "O prazo é de quinze dias【12†source】.",
        "Disponível em https://exemplo.jus.br/noticia?utm_source=chatgpt.com", "[Baixar a minuta](sandbox:/mnt/data/minuta.docx)"],
    "conversa_com_ia": [
        "Claro! Aqui está a petição revisada:", "Certamente! Segue a minuta solicitada.", "Aqui está a versão ajustada do contrato, com as cláusulas pedidas.",
        "Aqui está o resumo do acórdão:\n1. Relatório", "Espero que isso ajude!", "Posso ajudar em mais alguma coisa?",
        "Se desejar, posso também elaborar a réplica.", "Se você quiser, posso adaptar o texto para o Juizado.", "Deseja que eu inclua um pedido de tutela de urgência?"],
    "campo_vazio": [
        "[NOME DO CLIENTE], brasileiro", "processo nº [inserir número do processo]", "inscrito no CPF sob o nº [CPF]", "residente em [endereço completo]",
        "[Nome da parte autora] propõe", "Campinas, [data]", "[Cidade/UF]", "[Nº DO PROCESSO]", "[RÉU], já qualificado", "Senhor {{nome_do_cliente}}",
        "valor da causa: <inserir valor>", "assinado em (inserir data)", "Lorem ipsum dolor sit amet", "no valor de R$ XXX", "a quantia de R$ XX.XXX,XX",
        "no dia XX/XX/XXXX", "no dia XX/XX/2024", "contrato nº XXXX"],
    "marcacao": ["**DOS FATOS**", "**Prazo:** quinze dias", "### Dos pedidos"],
    "data_impossivel": [
        "31/02/2024", "30.02.2023", "31-04-2023", "31 de junho de 2023", "29 de fevereiro de 2023", "29/02/1900", "em 32/1/2022", "00/05/2024", "10/00/2024",
        "15/13/2024", "31 de\nfevereiro de 2024", "31 de março de 2023 a 31 de abril de 2023"],
}
COMUM = [
    "O julgado está em [RE 827996].", "Conforme {{REsp 1820543}} e {{AgInt nos EDcl no AgInt no ARE 1691550}}.", "tecnologias como inteligência artificial, nuvem e cadeia de blocos",
    "O uso de modelo de linguagem em petição exige conferência.", "Trabalhou como assistente virtual, eu soube depois, por dois anos.", "A ré usa assistente virtual no atendimento.",
    "Como a inteligência artificial não substitui o juiz, a decisão é humana.", "Não tenho acesso à internet em casa, disse a testemunha.",
    "[...] e assim decidiu [sic], com [grifo nosso].", "quando [o réu] afirmou que [autor] mentiu", "que ele [réu] assinou", "[autor da ação]",
    "Lei nº 8.078 [Diário Oficial da União de 12/09/1990]", "O inciso XXX do art. 5º garante a herança.", "no século XX", "Anexo XXXIII", "ano de MMXXIV",
    "29/02/2024", "29/02/2000", "31/12/2023", "31 de dezembro de 2023", "invoice of 10/15/2024", "Data do óbito: 00/00/0000", "nos REsps 1.891.498/SP e 1.89.4504/SP",
    "item 31.02.2024.1 da planilha", "Boletim nº 45 de março de 2020", "Edição 52 de abril de 2021", "versão 12.31.2024", "acompanhou a sessão em tempo real",
    "Espero que Vossa Excelência receba o recurso.", "Se a parte desejar, pode recorrer.", "Se quiser, posso levar os documentos amanhã.", "Aqui está o cerne da questão.",
    "aqui está o texto da lei que se aplica ao caso", "Claro que o prazo venceu.", "Quer que eu faça o quê?, perguntou.", "** valores em reais", "nota * e nota **", "2 ** 3 = 8",
    "( ) outros (especificar)", "R$ X é o valor da parcela", "Portaria 99/20/2021-A", "a cláusula 4ª (indicar o valor) do formulário"]


def sinais(*textos: str | Trecho, formato: str = "pdf") -> list[dict]:
    return redacao.procurar(Leitura(formato, [t if isinstance(t, Trecho) else Trecho(t, pagina=i, antes="\n\n") for i, t in enumerate(textos, 1)]))


@pytest.mark.parametrize("codigo, texto", [(c, t) for c, textos in ACUSA.items() for t in textos])
def test_o_que_uma_revisao_teria_tirado(codigo, texto):
    achados = sinais("Texto comum da petição.", f"A parte alega o seguinte.\n{texto}")
    assert [a["codigo"] for a in achados] == [codigo] and achados[0]["paginas"] == [2] and achados[0]["quantos"] == 1
    assert achados[0]["titulo"] == redacao.SINAIS[codigo][0] and achados[0]["explicacao"].endswith(".")


@pytest.mark.parametrize("texto", COMUM)
def test_texto_comum_nao_e_acusado(texto):
    assert sinais(f"A parte alega o seguinte. {texto}", texto) == []


# Defeitos achados na conferência (C3 a C18), nos dois sentidos: o que não podia ser acusado e o que precisa continuar, ou passar, a ser.
ACUSA_TAMBEM = {
    "marcacao": [                                                                                                                          # C3 e C4
        "* **Item**: texto", "**1. Do mérito**", '**"Periculum in mora"**', "**[grifo nosso] Da prova**", "Veja o **quadro** abaixo."],
    "conversa_com_ia": [                                                                                                                       # C5
        "Perfeito! Segue a minuta.", "Entendido. Aqui está.", "> Claro, segue o texto.", "O prazo venceu. Com certeza! Segue a resposta."],
    "marca_de_ia": [
        "Até a data do meu conhecimento, a lei seguia em vigor.",                                                                              # C6
        "Como um modelo de linguagem, não tenho acesso aos autos, mas posso ajudar.", "Como ferramenta de IA, meu papel é redigir.",           # C7
        "Não consigo acessar informações em tempo real.", "Desculpe, mas não posso fornecer aconselhamento jurídico.",
        "citeturn0search0", "[cite_start]O autor pagou.", "O autor pagou.[cite: 12]", "O autor pagou.[cite: 12, 13]",                          # C13
        "Como uma IA desenvolvida pela OpenAI, não posso opinar.", "Como modelo de linguagem treinado pela OpenAI, eu não opino.",
        "Sou o ChatGPT, um modelo de linguagem", "Sou o Gemini e posso ajudar.", "Sou o Claude, um assistente criado pela Anthropic.",
        "https://chatgpt.com/share/abc", "https://chat.openai.com/share/abc", "https://gemini.google.com/share/abc", "https://g.co/gemini/share/abc",
        "https://claude.ai/share/abc", "https://copilot.microsoft.com/shares/abc"],
    "campo_vazio": [
        "[NOME DA TESTEMUNHA 1]", "[VALOR: R$ XXX]",                                                                                          # C10
        "[informe o número do processo]", "[Complete a qualificação]", "(insira o nome do autor)", "(inserir a data)", "Senhor {{nome}},",     # C11
        "CPF XXX.XXX.XXX-XX", "CNPJ XX.XXX.XXX/XXXX-XX", "[●]", "[•]", "[XXX]", "[__]", "[DD/MM/AAAA]", "[dd/mm/aaaa]",                       # C12
        "<NOME DO CLIENTE>", "[Seu nome]",
        "telefone (XX) XXXXX-XXXX", "telefone XXXXX-XXXX", "processo XXXXXXX-XX.XXXX.X.XX.XXXX", "cartão XXXX XXXX XXXX XXXX", "X" * 60],     # C15
    "data_impossivel": [
        "O contrato de 31/02/2024 foi assinado.", "A portaria foi publicada em 31/06/2022.",                                                  # C9
        "31/02/24", "30/02/98", "29/02/23", "2024-02-31", "31/junho/2023", "31 de novembro de 2.023", "31 de abril de 2.023."],               # C14
}
NAO_ACUSA_TAMBEM = [
    # C3 e C4: CPF mascarado, potência, nota de tabela e código
    "CPF ***.456.789-**", "***.456.789-**, ***.111.222-**", "conta ****1234**** final", "2**3 + 4**5", "M = C*(1+i)**n - (1+j)**m",
    "0,05**|0,03**", "R$ 100**/R$ 200**", "def f(*args, **kw): g(**kw)", "**123**",
    # C5: a palavra fecha a frase anterior, não abre uma resposta
    "O ato jurídico é perfeito. Segue-se que não há nulidade.", "O direito do autor é claro. Segue jurisprudência sobre o tema.",
    "O dispositivo é claro. Abaixo segue a ementa.", "O laudo é claro, segue trecho:", "Claro. Segue-se que o pedido procede.",
    "O ato jurídico é\nperfeito. Segue jurisprudência.",
    # C6 e C7: fala de pessoa e peça sobre produto de IA
    "O fato só chegou até meu conhecimento em maio de 2023.", "Até a data do meu conhecimento dos fatos, nada sabia.",
    "O réu vende, como ferramenta de IA, o programa que meu cliente criou.",
    "A autora oferece o produto como sistema de inteligência artificial, e fui contratada para vendê-lo.",
    "Não consigo acessar minha conta em tempo real, disse a cliente.",
    "Informei que não posso prestar orientação jurídica no balcão, disse a servidora.",
    # C8: centavos
    "O saldo era de R$ 1.234,35 de março de 2023 em diante.", "o pagamento de R$ 2.500,30 de fevereiro de 2023",
    # C9: numeração de documento
    "Contrato nº 32/05/2023", "Portaria nº 35/10/2021", "Processo administrativo nº 30/02/2024", "Ata n. 31/06/2022",
    "Informativo 32 de abril de 2021", "Ofício 31/02/24", "Contrato 31/04/2023",
    # C10: já preenchido
    "[OAB/SP 123.456]", "[DATA: 12/03/2024]", "[VALOR: R$ 1.000,00]", "[CNPJ 12.345.678/0001-90]", "[ANO 2023]", "[PARTE II]",
    "[cpf do réu 123.456.789-00]",
    # C11: título, instrução, código, fórmula e número mascarado de propósito
    "[Informe de Rendimentos 2023]", "[Informe Epidemiológico nº 12]", "(insira o cartão no leitor)", "(insira no leitor)", "{ complete: true }",
    "\\frac{{a}}{{b}}", "{{a+b}}", "cartão XXXX XXXX XXXX 1234", "1234 XXXX XXXX XXXX", "telefone (11) XXXXX-XXXX", "final 9XXXX-XXXX",
    # C12: omissão e caixa marcada não são campo
    "[...]", "(...)", "[X]", "[x]", "<CNPJ>12</CNPJ>", "no formato dd/mm/aaaa", "[assinatura]",
    # C13: o nome do programa sozinho não é marca
    "O réu usou o ChatGPT para redigir.", "Não sou o ChatGPT, disse o perito.", "Eu sou o Claude, vizinho do réu.", "Acesse chatgpt.com ou claude.ai.",
    # C14: o que continua valendo ou é numeração
    "31.04.23", "29/02/24", "2024-02-29", "2024-31-02", "31/32/33", "31/02/245", "31/dezembro/2023",
]


@pytest.mark.parametrize("codigo, texto", [(c, t) for c, textos in ACUSA_TAMBEM.items() for t in textos])
def test_o_que_passa_a_ser_ou_continua_sendo_acusado(codigo, texto):
    achado, = sinais("Texto comum da petição.", f"A parte alega o seguinte.\n{texto}")
    assert (achado["codigo"], achado["quantos"], achado["diferentes"], achado["paginas"]) == (codigo, 1, 1, [2])


@pytest.mark.parametrize("texto", NAO_ACUSA_TAMBEM)
def test_o_que_estava_certo_deixa_de_ser_acusado(texto):
    assert sinais(f"A parte alega o seguinte. {texto}", texto) == []


@pytest.mark.parametrize("corpo, antes", [("Como um modelo de linguagem, não posso opinar.", ""), ("inscrito sob o nº [CPF]", " ")])
def test_o_endereco_do_link_nao_gruda_no_trecho(corpo, antes):
    link = Trecho("https://ex.br/a", antes=antes, pagina=1, camada="link", motivos=("fora_do_texto",))
    achado, = sinais(Trecho(corpo, pagina=1), link)
    assert achado["trechos"] == [corpo]


def test_a_marca_no_endereco_tem_o_endereco_como_trecho():
    endereco = "https://exemplo.jus.br/x?utm_source=chatgpt.com"
    frase = "Sou um modelo de linguagem."
    link = Trecho(endereco, antes="", pagina=4, camada="link", motivos=("fora_do_texto",))
    achado, = sinais(Trecho(frase, pagina=3), link)
    assert (achado["quantos"], achado["diferentes"], achado["paginas"], achado["trechos"]) == (2, 2, [3, 4], [frase, endereco])


@pytest.mark.parametrize("endereco", ["https://ex.br/2024-02-31/a", "{{link_da_noticia}}", "https://ex.br/XXXX"])
def test_no_endereco_do_link_so_a_marca_de_ia_conta(endereco):
    assert sinais(Trecho("Veja.", pagina=1), Trecho(endereco, antes="", pagina=1, camada="link", motivos=("fora_do_texto",))) == []


@pytest.mark.parametrize("campos, quantos, diferentes", [
    (["[CPF]"] * 5, 5, 1), ([f"[NOME DA TESTEMUNHA {n}]" for n in range(1, 8)] * 2, 14, 7),
    ([f"[NOME DA TESTEMUNHA {chr(65 + n // 676)}{chr(65 + n // 26 % 26)}{chr(65 + n % 26)}]" for n in range(1100)], 1100, 1000)])
def test_quantos_trechos_diferentes_ha(campos, quantos, diferentes):
    achado, = redacao.procurar(Leitura("pdf", [Trecho(c, antes="\n\n") for c in campos]))
    assert (achado["quantos"], achado["diferentes"], len(achado["trechos"])) == (quantos, diferentes, min(diferentes, redacao.MAX_TRECHOS))


def test_as_ocorrencias_de_um_sinal_vao_juntas_com_as_paginas():
    campos = [f"[NOME DA TESTEMUNHA {n}]" for n in range(1, 21)]
    achado, = sinais(*campos, "[NOME DA TESTEMUNHA 1]")
    assert achado["quantos"] == 21 and achado["diferentes"] == 20 and achado["paginas"] == list(range(1, 22))
    assert achado["trechos"] == campos[:redacao.MAX_TRECHOS]                         # repetido não ocupa lugar


def test_o_trecho_vem_com_o_que_esta_em_volta():
    achado, = sinais("O contrato foi assinado em 31/02/2024, na cidade de Campinas.")
    assert "assinado em 31/02/2024, na cidade" in achado["trechos"][0]


def test_o_que_ja_e_relatado_como_escondido_nao_se_repete_aqui():
    escondido = Trecho("Como um modelo de linguagem, não posso ajudar. 31/02/2024", pagina=1, motivos=("cor_fundo",))
    assert sinais(Trecho("Pedido.", pagina=1), escondido) == []


def test_a_marca_no_endereco_do_link_conta():
    """Quem lê vê só o texto do link; o endereço que ficou nele diz de onde a pesquisa veio."""
    link = Trecho("https://exemplo.jus.br/x?utm_source=chatgpt.com", pagina=3, camada="link", motivos=("fora_do_texto",))
    achado, = sinais(Trecho("Veja a notícia.", pagina=3), link)
    assert (achado["codigo"], achado["paginas"]) == ("marca_de_ia", [3])


@pytest.mark.parametrize("formato, acusa", [("pdf", True), ("docx", True), ("html", True), ("texto", True), ("markdown", False), ("json", False)])
def test_marcacao_so_e_sobra_onde_ela_nao_e_o_formato(formato, acusa):
    assert bool(sinais("**DOS FATOS**", formato=formato)) == acusa


HOSTIS = [
    "[NOME " * 100_000, "{{" * 300_000, "R$ " + "X" * 600_000, "31/" * 200_000, "aqui esta a versao " * 40_000, "se quiser posso " * 40_000,
    "**a" * 200_000, "como um modelo de linguagem " * 25_000, "nao consigo consultar " * 30_000, "\n" * 600_000, "【" * 300_000, "X" * 1_000_000,
    "XXXX " * 200_000, "xx 1 " * 200_000, "claro, segue " * 70_000, "[●] " * 200_000, "[NOME 1" * 100_000, "2024-" * 200_000,
    "como uma ia desenvolvida por " * 30_000, "**1" * 300_000, "[cite: 1," * 100_000]


@pytest.mark.parametrize("hostil", HOSTIS, ids=lambda h: repr(h[:20]))
def test_documento_enorme_nao_prende_o_trabalhador(hostil):
    """Cada expressão tem repetição limitada: o tempo cresce com o tamanho, não com o que está escrito."""
    inicio = time.process_time()
    sinais(hostil)
    assert time.process_time() - inicio < 6
