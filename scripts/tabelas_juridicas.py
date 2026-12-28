"""Gera as tabelas de súmulas, temas e leis da verificação de citações (plataforma/autospdf/verificacao/dados).

Não vai à internet: lê arquivos oficiais já baixados, para que cada tabela diga de qual arquivo saiu (endereço, data e SHA-256) e possa ser
refeita e comparada. O que não tem fonte oficial entra marcado como não conferido, e a conferência nunca aponta erro com base nele.

Uso: python scripts/tabelas_juridicas.py --data 2026-12-26 --stj VerbetesSTJ.pdf --tst livro.rtf --tst-cancelamentos cancelamentos.html
     --sv informe.txt --bnp PASTA --temas temas.csv --leis PASTA --espelhos stj-t3.json …
     (as pastas vêm de `scripts/baixar_precedentes.py` e de `scripts/baixar_leis.py`)
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from lxml import html
from pypdf import PdfReader

PLATAFORMA = Path(__file__).resolve().parent.parent / "plataforma"
sys.path.insert(0, str(PLATAFORMA))

from autospdf.consultas import leis as fonte_de_leis  # noqa: E402
from autospdf.consultas import pangea  # noqa: E402
from autospdf.consultas.guarda import Guarda  # noqa: E402

DESTINO = PLATAFORMA / "autospdf" / "verificacao" / "dados"
SEQUENCIA_UNICA = ("LEI", "LCP", "EMC")     # numeradas em ordem desde sempre ou desde 1946; as outras espécies já recomeçaram do 1

# tipo, número, data, sigla, outros nomes, último artigo sem conferência (None = não anotado), norma que a revogou
LEIS = [
    ("CON", 1988, "1988-10-05", "CF", "constituição federal|constituição da república federativa do brasil|constituição da república|"
    r"constituição federal de 1988|carta magna|"
     "carta da república|carta política|lei maior|constituição cidadã|crfb|crfb/88|cf/88|cr/88|constituição", 250, ""),
    ("ADCT", 1988, "1988-10-05", "ADCT", "ato das disposições constitucionais transitórias", None, ""),
    ("LEI", 13105, "2015-03-16", "CPC", "código de processo civil|código processual civil|novo código de processo civil|ncpc|novo cpc|"
        r"estatuto processual civil", 1072, ""),
    ("LEI", 5869, "1973-01-11", "CPC/1973", "código de processo civil de 1973|cpc de 1973|cpc/73|antigo cpc|código buzaid", 1220, "Lei 13.105/2015"),
    ("LEI", 10406, "2002-01-10", "CC", "código civil|código civil brasileiro|novo código civil|lei civil|cc/02|cc/2002|ccb", 2046, ""),
    ("LEI", 3071, "1916-01-01", "CC/1916", "código civil de 1916|cc/16|código beviláqua|código civil revogado", 1807, "Lei 10.406/2002"),
    ("LEI", 8078, "1990-09-11", "CDC", "código de defesa do consumidor|código de proteção e defesa do consumidor|código consumerista|"
        r"estatuto consumerista|diploma consumerista|lei consumerista", 119, ""),
    ("DEL", 5452, "1943-05-01", "CLT", "consolidação das leis do trabalho|consolidação das leis trabalhistas|texto consolidado", 922, ""),
    ("DEL", 2848, "1940-12-07", "CP", "código penal|código penal brasileiro|cpb", 361, ""),
    ("DEL", 3689, "1941-10-03", "CPP", "código de processo penal|código processual penal", 811, ""),
    ("DEL", 1001, "1969-10-21", "CPM", "código penal militar", None, ""),
    ("DEL", 1002, "1969-10-21", "CPPM", "código de processo penal militar", None, ""),
    ("LEI", 5172, "1966-10-25", "CTN", "código tributário nacional", 218, ""),
    ("LEI", 9503, "1997-09-23", "CTB", "código de trânsito brasileiro|código de trânsito", 341, ""),
    ("LEI", 4737, "1965-07-15", "CE", "código eleitoral", 383, ""),
    ("LEI", 12651, "2012-05-25", "", "código florestal|novo código florestal", 84, ""),
    ("LEI", 8069, "1990-07-13", "ECA", "estatuto da criança e do adolescente", 267, ""),
    ("LEI", 10741, "2003-10-01", "", "estatuto do idoso|estatuto da pessoa idosa", 118, ""),
    ("LEI", 13146, "2015-07-06", "EPD", "estatuto da pessoa com deficiência|lei brasileira de inclusão|"
        r"lei brasileira de inclusão da pessoa com deficiência", 127, ""),
    ("LEI", 8906, "1994-07-04", "EOAB", "estatuto da oab|estatuto da advocacia|estatuto da advocacia e da oab|"
        r"estatuto da ordem dos advogados do brasil|eaoab", 87, ""),
    ("LEI", 10257, "2001-07-10", "", "estatuto da cidade", 58, ""),
    ("LEI", 12852, "2013-08-05", "", "estatuto da juventude", None, ""),
    ("LEI", 10826, "2003-12-22", "", "estatuto do desarmamento", 37, ""),
    ("LEI", 12288, "2010-07-20", "", "estatuto da igualdade racial", 65, ""),
    ("LEI", 6001, "1973-12-19", "", "estatuto do índio", None, ""),
    ("LEI", 4504, "1964-11-30", "", "estatuto da terra", None, ""),
    ("LEI", 10671, "2003-05-15", "", "estatuto do torcedor|estatuto de defesa do torcedor|edt", None, "Lei 14.597/2023"),
    ("LEI", 8112, "1990-12-11", "", "estatuto dos servidores públicos federais|regime jurídico dos servidores públicos civis da união", 253, ""),
    ("LEI", 7210, "1984-07-11", "LEP", "lei de execução penal|lei de execuções penais", 204, ""),
    ("LEI", 11343, "2006-08-23", "", "lei de drogas|lei antidrogas", 75, ""),
    ("LEI", 11340, "2006-08-07", "", "lei maria da penha", 46, ""),
    ("LEI", 9099, "1995-09-26", "", "lei dos juizados especiais|lei dos juizados especiais cíveis e criminais", 97, ""),
    ("LEI", 10259, "2001-07-12", "", "lei dos juizados especiais federais", 27, ""),
    ("LEI", 12153, "2009-12-22", "", "lei dos juizados especiais da fazenda pública|lei dos juizados da fazenda pública", 28, ""),
    ("LEI", 9605, "1998-02-12", "", "lei de crimes ambientais|lei dos crimes ambientais", 82, ""),
    ("LEI", 9613, "1998-03-03", "", "lei de lavagem de dinheiro|lei de lavagem de capitais", None, ""),
    ("LEI", 8072, "1990-07-25", "", "lei dos crimes hediondos|lei de crimes hediondos", None, ""),
    ("LEI", 8137, "1990-12-27", "", "lei dos crimes contra a ordem tributária", None, ""),
    ("LEI", 12850, "2013-08-02", "", "lei das organizações criminosas|lei de organizações criminosas", None, ""),
    ("LEI", 13869, "2019-09-05", "", "lei de abuso de autoridade|lei do abuso de autoridade", None, ""),
    ("LEI", 9296, "1996-07-24", "", "lei de interceptação telefônica|lei das interceptações telefônicas", None, ""),
    ("LEI", 7716, "1989-01-05", "", "lei do racismo|lei antirracismo", None, ""),
    ("LEI", 7492, "1986-06-16", "", "lei dos crimes contra o sistema financeiro nacional|lei do colarinho branco", None, ""),
    ("LEI", 12016, "2009-08-07", "LMS", "lei do mandado de segurança", 29, ""),
    ("LEI", 7347, "1985-07-24", "LACP", "lei da ação civil pública", 23, ""),
    ("LEI", 4717, "1965-06-29", "", "lei da ação popular", 22, ""),
    ("LEI", 9868, "1999-11-10", "", "lei da adi e da adc", 31, ""),
    ("LEI", 9882, "1999-12-03", "", "lei da adpf", 14, ""),
    ("LEI", 9507, "1997-11-12", "", "lei do habeas data", None, ""),
    ("LEI", 11417, "2006-12-19", "", "lei da súmula vinculante", None, ""),
    ("LEI", 8038, "1990-05-28", "", "lei dos recursos", None, ""),
    ("LEI", 8437, "1992-06-30", "", "", None, ""),
    ("LEI", 9494, "1997-09-10", "", "", None, ""),
    ("LEI", 9307, "1996-09-23", "", "lei de arbitragem|lei da arbitragem", 44, ""),
    ("LEI", 13140, "2015-06-26", "", "lei de mediação|lei da mediação", 48, ""),
    ("LEI", 11419, "2006-12-19", "", "lei do processo eletrônico|lei do processo judicial eletrônico", 22, ""),
    ("LEI", 1060, "1950-02-05", "", "lei de assistência judiciária|lei da assistência judiciária gratuita", None, ""),
    ("LEI", 6830, "1980-09-22", "LEF", "lei de execução fiscal|lei de execuções fiscais|lei das execuções fiscais", 42, ""),
    ("LEI", 9289, "1996-07-04", "", "lei de custas da justiça federal", None, ""),
    ("LEI", 8429, "1992-06-02", "LIA", "lei de improbidade administrativa|lei de improbidade|lei da improbidade administrativa", 25, ""),
    ("LEI", 14230, "2021-10-25", "", "nova lei de improbidade administrativa|nova lei de improbidade", None, ""),
    ("LEI", 8666, "1993-06-21", "", "lei de licitações|lei de licitações e contratos|antiga lei de licitações", 126, "Lei 14.133/2021"),
    ("LEI", 10520, "2002-07-17", "", "lei do pregão", None, "Lei 14.133/2021"),
    ("LEI", 14133, "2021-04-01", "NLLC", "nova lei de licitações|nova lei de licitações e contratos|nova lei de licitações e contratos administrativos|"
     "lei de licitações e contratos administrativos", 194, ""),
    ("LEI", 8987, "1995-02-13", "", "lei de concessões|lei geral de concessões", None, ""),
    ("LEI", 11079, "2004-12-30", "", "lei das parcerias público-privadas|lei das ppps", None, ""),
    ("LEI", 9784, "1999-01-29", "", "lei do processo administrativo federal|lei do processo administrativo", 70, ""),
    ("LEI", 12527, "2011-11-18", "LAI", "lei de acesso à informação", 47, ""),
    ("LEI", 12846, "2013-08-01", "", "lei anticorrupção", 31, ""),
    ("LEI", 13709, "2018-08-14", "LGPD", "lei geral de proteção de dados|lei geral de proteção de dados pessoais", 65, ""),
    ("LEI", 12965, "2014-04-23", "MCI", "marco civil da internet", 32, ""),
    ("LEI", 8245, "1991-10-18", "", "lei do inquilinato|lei de locações|lei das locações", 90, ""),
    ("LEI", 4591, "1964-12-16", "", "lei de condomínios e incorporações|lei de incorporações imobiliárias|lei de incorporações", None, ""),
    ("LEI", 6015, "1973-12-31", "LRP", "lei de registros públicos|lei dos registros públicos", None, ""),
    ("LEI", 6766, "1979-12-19", "", "lei de parcelamento do solo|lei de parcelamento do solo urbano|lei de loteamentos|lei lehmann", None, ""),
    ("LEI", 9514, "1997-11-20", "", "lei da alienação fiduciária de imóveis|lei do sistema de financiamento imobiliário", None, ""),
    ("LEI", 8009, "1990-03-29", "", "lei do bem de família|lei da impenhorabilidade do bem de família", None, ""),
    ("LEI", 8935, "1994-11-18", "", "lei dos cartórios|lei dos notários e registradores", None, ""),
    ("LEI", 13465, "2017-07-11", "", "lei da regularização fundiária", None, ""),
    ("LEI", 10931, "2004-08-02", "", "", None, ""),
    ("LEI", 6404, "1976-12-15", "LSA", "lei das s.a.|lei das s/a|lei das sociedades anônimas|lei das sociedades por ações|lei das sas", 300, ""),
    ("LEI", 11101, "2005-02-09", "LRF", "lei de falências|lei de falências e recuperação judicial|lei de recuperação judicial e falências|"
        r"lei de recuperação judicial|lrjf|lref|"
     "lei de recuperação de empresas e falência|lei de falências e recuperação de empresas", 201, ""),
    ("LEI", 14112, "2020-12-24", "", "", None, ""),
    ("LEI", 5474, "1968-07-18", "", "lei das duplicatas|lei de duplicatas", None, ""),
    ("LEI", 7357, "1985-09-02", "", "lei do cheque", 71, ""),
    ("LEI", 8934, "1994-11-18", "", "lei do registro de empresas|lei do registro público de empresas mercantis", None, ""),
    ("LEI", 9279, "1996-05-14", "LPI", "lei de propriedade industrial|lei da propriedade industrial", 244, ""),
    ("LEI", 9610, "1998-02-19", "LDA", "lei de direitos autorais|lei dos direitos autorais", 115, ""),
    ("LEI", 9609, "1998-02-19", "", "lei do software|lei de software", None, ""),
    ("LEI", 9656, "1998-06-03", "", "lei dos planos de saúde|lei de planos de saúde", None, ""),
    ("LEI", 9961, "2000-01-28", "", "", None, ""),
    ("LEI", 12529, "2011-11-30", "", "lei de defesa da concorrência|lei antitruste", 128, ""),
    ("LEI", 13874, "2019-09-20", "", "lei da liberdade econômica|lei de liberdade econômica|declaração de direitos de liberdade econômica", None, ""),
    ("LEI", 4595, "1964-12-31", "", "lei da reforma bancária|lei do sistema financeiro nacional", None, ""),
    ("LEI", 4886, "1965-12-09", "", "lei dos representantes comerciais|lei de representação comercial", None, ""),
    ("LEI", 8213, "1991-07-24", "", "lei de benefícios da previdência social|lei de benefícios previdenciários|lei de benefícios", 156, ""),
    ("LEI", 8212, "1991-07-24", "", "lei de custeio da previdência social|lei de custeio", 105, ""),
    ("LEI", 8742, "1993-12-07", "LOAS", "lei orgânica da assistência social", None, ""),
    ("LEI", 8080, "1990-09-19", "", "lei orgânica da saúde|lei do sus", None, ""),
    ("LEI", 8036, "1990-05-11", "", "lei do fgts", None, ""),
    ("LEI", 605, "1949-01-05", "", "lei do repouso semanal remunerado", None, ""),
    ("LEI", 5584, "1970-06-26", "", "", None, ""),
    ("LEI", 6019, "1974-01-03", "", "lei do trabalho temporário", None, ""),
    ("LEI", 13467, "2017-07-13", "", "reforma trabalhista|lei da reforma trabalhista", None, ""),
    ("LEI", 7783, "1989-06-28", "", "lei de greve|lei da greve", None, ""),
    ("LEI", 11788, "2008-09-25", "", "lei do estágio|lei de estágio", None, ""),
    ("LEI", 5889, "1973-06-08", "", "lei do trabalho rural|estatuto do trabalhador rural", None, ""),
    ("LEI", 5478, "1968-07-25", "", "lei de alimentos", None, ""),
    ("LEI", 6515, "1977-12-26", "", "lei do divórcio", None, ""),
    ("LEI", 8560, "1992-12-29", "", "lei de investigação de paternidade", None, ""),
    ("LEI", 11804, "2008-11-05", "", "lei dos alimentos gravídicos|lei de alimentos gravídicos", None, ""),
    ("LEI", 12318, "2010-08-26", "", "lei da alienação parental|lei de alienação parental", None, ""),
    ("LEI", 9278, "1996-05-10", "", "lei da união estável", None, ""),
    ("LEI", 8971, "1994-12-29", "", "", None, ""),
    ("LEI", 9504, "1997-09-30", "", "lei das eleições", 107, ""),
    ("LEI", 9096, "1995-09-19", "", "lei dos partidos políticos", None, ""),
    ("LEI", 13964, "2019-12-24", "", "pacote anticrime|lei anticrime", None, ""),
    ("LEI", 14181, "2021-07-01", "", "lei do superendividamento", None, ""),
    ("LEI", 14905, "2024-06-28", "", "", None, ""),
    ("LEI", 9430, "1996-12-27", "", "", None, ""),
    ("LEI", 10522, "2002-07-19", "", "", None, ""),
    ("LEI", 14010, "2020-06-10", "", "", None, ""),
    ("LEI", 14195, "2021-08-26", "", "lei do ambiente de negócios", None, ""),
    ("LEI", 14711, "2023-10-30", "", "marco legal das garantias|novo marco das garantias", None, ""),
    ("LCP", 64, "1990-05-18", "", "lei de inelegibilidades|lei das inelegibilidades", None, ""),
    ("LCP", 75, "1993-05-20", "", "lei orgânica do ministério público da união|estatuto do ministério público da união", None, ""),
    ("LCP", 80, "1994-01-12", "", "lei orgânica da defensoria pública|lei orgânica nacional da defensoria pública", None, ""),
    ("LCP", 87, "1996-09-13", "", "lei kandir", None, ""),
    ("LCP", 95, "1998-02-26", "", "", None, ""),
    ("LCP", 101, "2000-05-04", "", "lei de responsabilidade fiscal", None, ""),
    ("LCP", 105, "2001-01-10", "", "lei do sigilo bancário", None, ""),
    ("LCP", 109, "2001-05-29", "", "", None, ""),
    ("LCP", 116, "2003-07-31", "", "lei do iss", None, ""),
    ("LCP", 123, "2006-12-14", "", "estatuto da microempresa|estatuto nacional da microempresa e da empresa de pequeno porte|lei do simples nacional",
        None, ""),
    ("LCP", 135, "2010-06-04", "", "lei da ficha limpa", None, ""),
    ("LCP", 150, "2015-06-01", "", "lei do trabalho doméstico|lei dos domésticos", None, ""),
    ("LCP", 214, "2025-01-16", "", "", None, ""),
    ("DEL", 4657, "1942-09-04", "LINDB", "lei de introdução às normas do direito brasileiro|lei de introdução ao código civil|licc", 30, ""),
    ("DEL", 911, "1969-10-01", "", "", None, ""),
    ("DEL", 3365, "1941-06-21", "", "lei de desapropriação|lei das desapropriações|lei geral de desapropriações", None, ""),
    ("DEL", 3688, "1941-10-03", "", "lei das contravenções penais|lei de contravenções penais", None, ""),
    ("DEL", 25, "1937-11-30", "", "lei do tombamento", None, ""),
    ("DEL", 7661, "1945-06-21", "", "antiga lei de falências", None, "Lei 11.101/2005"),
    ("DEL", 167, "1967-02-14", "", "", None, ""),
    ("DEC", 3048, "1999-05-06", "", "regulamento da previdência social", None, ""),
    ("DEC", 20910, "1932-01-06", "", "", None, ""),
    ("DEC", 22626, "1933-04-07", "", "lei de usura|lei da usura", None, ""),
    ("DEC", 57663, "1966-01-24", "LUG", "lei uniforme de genebra|lei uniforme", None, ""),
    ("DEC", 678, "1992-11-06", "", "pacto de são josé da costa rica|convenção americana de direitos humanos|"
        r"convenção americana sobre direitos humanos", None, ""),
    ("DEC", 5910, "2006-09-27", "", "convenção de montreal", None, ""),
    ("DEC", 7030, "2009-12-14", "", "convenção de viena sobre o direito dos tratados", None, ""),
    ("DEC", 70235, "1972-03-06", "", "", None, ""),
]
# Onde a vigência que o normas.leg.br mostra não é a certa, e o texto oficial em que se conferiu a da lista.
VIGENCIA_CONFERIDA = {
    ("DEC", 22626): "o Senado não a marca como revogada, e o art. 3º da Lei 14.905/2024 ainda a aplica",
    ("DEL", 7661): "revogado pelo art. 200 da Lei 11.101/2005, que a fonte não anotou",
}
URN = {"LEI": "lei", "LCP": "lei.complementar", "DEL": "decreto.lei", "DEC": "decreto", "CON": "constituicao", "ADCT": "constituicao"}


def limpo(texto: str) -> str:
    return " ".join(unicodedata.normalize("NFC", texto).split())


def origem(caminho: Path, nome: str, link: str, data: str, endereco: str = "") -> dict:
    return {"nome": nome, "link": link, "endereco": endereco or link, "arquivo": caminho.name,
        "sha256": hashlib.sha256(caminho.read_bytes()).hexdigest(), "em": data}


APROVACAO = r"\s*\((?=SÚMULA \d+, |CORTE ESPECIAL,|(?:PRIMEIRA|SEGUNDA|TERCEIRA) SEÇÃO,)"


def sumulas_stj(caminho: Path) -> dict:
    texto = "\n".join(p.extract_text() or "" for p in PdfReader(caminho).pages)
    blocos = re.split(r"●\s*SÚMULA\s+(\d+)\s*", texto)
    itens: dict[str, dict] = {}
    for numero, corpo in zip(blocos[1::2], blocos[2::2]):
        corpo = limpo(re.sub(r"https?://\S*|scon\.stj\.jus\.br/\S*\s+\d+|VEJA MAIS|Enunciados das Súmulas do STJ", " ", corpo))
        sinal = re.match(r"\(SÚMULA (CANCELADA|REVOGADA|ALTERADA|REVISADA)\)\s*", corpo)
        partes = re.split(APROVACAO, corpo[sinal.end() if sinal else 0:], maxsplit=1)
        if len(partes) != 2:
            raise SystemExit(f"Súmula {numero} do STJ fora do formato esperado")
        enunciado, resto = partes[0].strip(), partes[1]
        marca = re.search(r"SÚMULA (?:CANCELADA|REVOGADA|ALTERADA|REVISADA)", resto)
        anterior = re.search(r"REDAÇÃO ANTERIOR[^:]{0,80}:\s*(.*)", resto)
        item = {"texto": enunciado, "situacao": "vigente", "nota": ""}
        cancelada = re.search(r"SÚMULA (?:CANCELADA|REVOGADA)", resto)
        if sinal or marca:
            item["situacao"] = "cancelada" if cancelada or sinal and sinal[1] in ("CANCELADA", "REVOGADA") else "alterada"
        if marca:
            nota = re.split(r"\s*REDAÇÃO ANTERIOR", resto[(cancelada or marca).start():])[0]
            item["nota"] = nota[:600]
        if anterior:
            item["anterior"] = re.split(APROVACAO + r"|\s*\(decisão de", anterior[1])[0].strip()
        if numero in itens:
            raise SystemExit(f"Súmula {numero} do STJ repetida")
        itens[numero] = item
    if sorted(map(int, itens)) != list(range(1, len(itens) + 1)):
        raise SystemExit("Faltam súmulas do STJ")
    return itens


FORA = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "themedata", "colorschememapping", "latentstyles", "datastore", "header",
    "footer", "headerl", "headerr",
        "headerf", "footerl", "footerr", "footerf", "listtable", "listoverridetable", "rsidtbl", "generator", "fldinst", "xmlnstbl", "mmathPr",
        "pgptbl", "bkmkstart", "bkmkend",
        "shpinst", "nonshppict", "background", "wgrffmtfilter", "revtbl", "listtext", "pntext", "annotation", "atnid", "atnauthor", "operator", "userprops"}
SINAL = re.compile(rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z])|([{}])|([\r\n]+)|([^\\{}\r\n]+)")
TROCAS = {"par": "\n", "line": "\n", "row": "\n", "sect": "\n", "page": "\n", "tab": "\t", "cell": "\t", "emdash": "—", "endash": "–", "lquote": "'",
    "rquote": "'",
          "ldblquote": '"', "rdblquote": '"'}


def texto_rtf(dados: bytes) -> str:
    saida: list[str] = []
    pilha: list[tuple[bool, int]] = []      # grupo de fora: se é destino que não se lê, e quantas letras repetem cada \\u
    fora, pula, por_unicode = False, 0, 1
    for m in SINAL.finditer(dados):
        palavra, numero, hexa, simbolo, chave, _, texto = m.groups()
        if chave == b"{":
            pilha.append((fora, por_unicode))
        elif chave == b"}":
            fora, por_unicode = pilha.pop() if pilha else (False, 1)
        elif palavra:
            nome = palavra.decode()
            fora = fora or nome in FORA
            if fora:
                continue
            if nome == "u" and numero:
                saida.append(chr(int(numero) % 65536))
                pula = por_unicode
            elif nome == "uc":
                por_unicode = int(numero or 1)
            else:
                saida.append(TROCAS.get(nome, ""))
        elif simbolo == b"*":
            fora = True
        elif fora:
            continue
        elif simbolo:
            saida.append({b"~": " ", b"_": "-"}.get(simbolo, simbolo.decode("latin-1") if simbolo in b"\\{}" else ""))
        elif hexa or texto:
            pedaco = (bytes([int(hexa, 16)]) if hexa else texto).decode("cp1252", "replace")
            corte = min(pula, len(pedaco))
            pula -= corte
            saida.append(pedaco[corte:])
    return "".join(saida)


VERBETE = re.compile(r"^(SUM|OJ-SDI1T|OJ-SDI1|OJ-SDI2|OJ-SDC|OJ-TP/OE|PN)-\s?(\d+)[\s–-]*(.*)")
FAMILIA = {"SUM": "TST", "OJ-SDI1": "SDI1", "OJ-SDI1T": "SDI1T", "OJ-SDI2": "SDI2", "OJ-SDC": "SDC", "OJ-TP/OE": "TP", "PN": "PN"}


def verbetes_tst(caminho: Path) -> dict[str, dict]:
    itens: dict[str, dict] = {f: {} for f in FAMILIA.values()}
    corpo: list[str] | None = None
    for linha in texto_rtf(caminho.read_bytes()).split("\n"):
        linha = limpo(linha)
        if linha.startswith("ÍNDICE REMISSIVO") and itens["PN"]:
            break
        if m := VERBETE.match(linha):
            corpo = [m[3]]
            if itens[FAMILIA[m[1]]].setdefault(m[2], corpo) is not corpo:
                raise SystemExit(f"Verbete repetido no livro do TST: {m[1]}-{m[2]}")
        elif re.match(r"(?:Histórico|Precedentes?):?|IRR-\d+", linha):
            corpo = None
        elif corpo is not None and linha:
            corpo.append(linha)
    for familia in itens.values():
        for numero, (titulo, *linhas) in familia.items():
            marca = next((p for p in re.findall(r"\(([^()]*(?:\([^()]*\)[^()]*)*)\)", titulo) if re.search(r"(?i)cancela", p)), "")
            inteira = re.match(r"(?i)cancelad[ao](?! (?:o item|a parte))|cancelamento", marca)
            situacao = "cancelada" if inteira else "alterada" if marca else "vigente"
            familia[numero] = {"texto": " ".join(linhas), "situacao": situacao, "nota": marca[:600]}
    return itens


def itens_cancelados(nota: str) -> list[str]:
    """Os itens que o título do verbete diz cancelados: "itens I, II, VI, alínea “b”, e item X cancelados por…"."""
    m = re.search(r"cancelado o (item [IVX]+)", nota) or re.match(r"(ite(?:m|ns) [^()]{0,60}?) cancelad", nota)
    return re.findall(r"\b[IVX]+\b", m[1]) if m else []


def conferir_cancelamentos(caminho: Path, itens: dict[str, dict]) -> int:
    """Os verbetes da página de cancelamentos têm de estar cancelados, no todo ou em parte, no livro."""
    conferidos = 0
    linhas = html.fromstring(caminho.read_text(encoding="utf-8")).iter("tr")
    for nome in [limpo(linha[0].text_content()) for linha in linhas if len(linha)]:
        m = re.match(r"(Súmula|Orientação Jurisprudencial( Transitória)?|Precedente Normativo) nº (\d+)(?:.* (SBDI-II|SBDI-I|SDC|Tribunal Pleno))?", nome)
        if not m:
            continue
        familia = {"Súmula": "TST", "Precedente Normativo": "PN"}.get(m[1]) or {"SBDI-I": "SDI1T" if m[2] else "SDI1", "SBDI-II": "SDI2",
            "SDC": "SDC", "Tribunal Pleno": "TP"}[m[4]]
        if itens[familia][m[3]]["situacao"] not in ("cancelada", "alterada"):
            raise SystemExit(f"Divergência entre a página de cancelamentos e o livro do TST: {nome}")
        conferidos += 1
    return conferidos


def sumulas_vinculantes(caminho: Path) -> dict:
    texto = re.sub(r"(?m)^.*Informe Técnico.*pg\. \d+.*$|\[p\d+\]", " ", caminho.read_text(encoding="utf-8"))
    itens = {}
    for numero, corpo in re.findall(r"(?ms)^\s*Súmula Vinculante (\d+)\s*$(.*?)(?=^\s*Súmula Vinculante \d+\s*$|\Z)", texto):
        if m := re.search(r"(?s)Enunciado:\s*(.*?)\s*\(Aprovação:\s*(\d\d)/(\d\d)/(\d{4})\)", corpo):
            enunciado = limpo(re.sub(r"-\n", "-", m[1])).replace(" .", ".")
            itens[numero] = {"texto": enunciado, "situacao": "vigente", "nota": f"Aprovada em {m[2]}/{m[3]}/{m[4]}."}
    return itens


def precedentes(pasta: Path) -> dict[str, dict[str, dict]]:
    """A cópia do banco de precedentes do CNJ, por tribunal e espécie. Cada registro fica como o serviço de consultas o lê."""
    itens: dict[str, dict[str, dict]] = {}
    for especie in (e for e in pangea.ESPECIES if e not in pangea.ACOES):
        for x in json.loads((pasta / f"{especie}.json").read_text(encoding="utf-8")):
            tribunal = pangea.TRIBUNAIS.get(x["orgao"], "")
            if not pangea.tem(tribunal, especie) or (tribunal, especie) == ("STJ", "SUM"):      # as do STJ saem do arquivo dele
                continue
            lista = itens.setdefault(f"{tribunal}:{especie}", {})
            if str(x["nr"]) in lista:
                raise SystemExit(f"Repetido no banco: {pangea.nome(tribunal, especie, int(x['nr']))}")
            lista[str(x["nr"])] = pangea.registro(x)
    return {k: dict(sorted(v.items(), key=lambda par: int(par[0]))) for k, v in sorted(itens.items())}


def conferir_vinculantes(informe: dict[str, dict], banco: dict[str, dict]) -> int:
    """O texto que outro órgão federal publicou tem de ser o mesmo do banco."""
    letras = lambda t: re.sub(r"[\W_]+", " ", t).strip().lower()  # noqa: E731
    if diferentes := [n for n, x in informe.items() if letras(x["texto"]) != letras(banco[n]["questao"])]:
        raise SystemExit(f"Súmulas vinculantes com texto diferente no banco: {diferentes}")
    return len(informe)


def temas_stj(caminho: Path) -> dict:
    csv.field_size_limit(10 ** 7)
    itens: dict[str, dict] = {}
    with caminho.open(encoding="utf-8-sig", newline="") as arquivo:
        for r in csv.DictReader(arquivo):
            # As afetações mais novas vêm com o tipo em branco, na mesma numeração: sem elas o último tema da tabela ficaria 39 números atrás.
            if r["tipoPrecedente"] not in ("Tema", "") or not r["numeroPrecedente"].isdigit():
                continue
            novo = {"situacao": limpo(r["situacao"]), "questao": limpo(r["questaoSubmetidaAJulgamento"]), "tese": limpo(r["teseFirmada"]),
                "orgao": r["orgaoJulgador"],
                    "afetado_em": data_iso(r["dataPrimeiraAfetacao"]), "julgado_em": data_iso(r["dataJulgamento"])}
            atual = itens.setdefault(r["numeroPrecedente"], novo)
            if atual != novo:
                raise SystemExit(f"Tema {r['numeroPrecedente']} do STJ repetido com dados diferentes")
    return dict(sorted(itens.items(), key=lambda par: int(par[0])))


def data_iso(texto: str) -> str:
    if m := re.search(r"(\d{4})-(\d\d)-(\d\d)", texto):
        return m[0]
    m = re.search(r"(\d\d)/(\d\d)/(\d{4})", texto)
    return f"{m[3]}-{m[2]}-{m[1]}" if m else ""


def datas_oficiais(caminhos: list[Path]) -> dict[tuple[str, int], set[str]]:
    """As datas das leis que aparecem, com número e data, nos arquivos do Senado e do normas.leg.br."""
    nomes = {"Lei": "LEI", "Lei Complementar": "LCP", "Decreto-Lei": "DEL", "Decreto": "DEC"}
    urns = {"lei": "LEI", "lei.complementar": "LCP", "decreto.lei": "DEL", "decreto": "DEC", "constituicao": "CON"}
    achadas: dict[tuple[str, int], set[str]] = {}
    for caminho in caminhos:
        texto = caminho.read_text(encoding="utf-8")
        for tipo, data, numero in re.findall(r"urn:lex:br:federal:([a-z.]+):(\d{4}-\d\d-\d\d);(\d+)", texto):
            if tipo in urns:
                achadas.setdefault((urns[tipo], int(numero)), set()).add(data)
        for tipo, numero, data in re.findall(r'"(Lei Complementar|Lei|Decreto-Lei|Decreto) nº ([\d.]+) de (\d\d/\d\d/\d{4})', texto):
            achadas.setdefault((nomes[tipo], int(numero.replace(".", ""))), set()).add(data_iso(data))
    return achadas


class _Arquivos:
    """No lugar da internet, o que `scripts/baixar_leis.py` deixou na pasta."""

    def __init__(self, base: Path) -> None:
        self.base = base

    def pedir(self, metodo: str, url: str, **_) -> SimpleNamespace:
        return SimpleNamespace(dados=self.base.with_suffix(".json" if "/normas?" in url else ".html").read_bytes())


def texto_da_lei(pasta: Path, tipo: str, numero: int, urn: str, data: str) -> dict | None:
    """A norma em dispositivos, lida pelo mesmo código do serviço de consultas."""
    base = pasta / f"{tipo}-{numero}"
    if not base.with_suffix(".json").exists() or not (norma := fonte_de_leis._norma(_Arquivos(base), Guarda(None), urn)):
        return None
    texto = base.with_suffix(".html")
    fonte = origem(texto if texto.exists() else base.with_suffix(".json"), "Normas.leg.br, Congresso Nacional", f"https://normas.leg.br/?urn={urn}", data)
    return {"urn": urn, "fonte": fonte | {"licenca": "CC BY 4.0"}, "norma": norma | {"em": data}}


def saltos(linhas: list[list[str]]) -> list[str]:
    """Os parágrafos, incisos e alíneas que a numeração pede e o texto não trouxe: é por aí que se vê o que o leitor perdeu."""
    vistos: dict[tuple[str, str], set[int]] = {}
    for x in linhas:
        if m := re.fullmatch(r"(.+_)(par|inc|ali)(1u|\d+)(?:-\d+)?", x[0]):
            vistos.setdefault((m[1], m[2]), set()).add(1 if m[3] == "1u" else int(m[3]))
    return [f"{pai}{tipo}{n}" for (pai, tipo), numeros in vistos.items() for n in range(1, max(numeros))
            if n not in numeros and not (tipo == "ali" and n in (11, 23, 25))]          # não se usam as alíneas k, w e y


def registro(pasta: Path, nome: str) -> tuple[str, str, bool]:
    """(nome, ementa, revogada) da lei no arquivo oficial dela: o do normas.leg.br ou o do Senado."""
    if (caminho := pasta / f"{nome}.json").exists():
        d = json.loads(caminho.read_text(encoding="utf-8"))
        return limpo(d.get("headline") or ""), limpo(d.get("abstract") or ""), "NotInForce" in str(d.get("legislationLegalForce"))
    docs = json.loads((pasta / f"{nome}.senado.json").read_text(encoding="utf-8"))["ListaDocumento"]["documentos"]["documento"]
    d = docs[0] if isinstance(docs, list) else docs
    return limpo(d.get("normaNome") or ""), limpo(d.get("ementa") or ""), False


def leis(pasta: Path, espelhos: list[Path], citacoes_oficiais: str, data_dos_arquivos: str) -> tuple[list[dict], dict[str, dict]]:
    """`conferida`: número e ano estão em arquivo oficial (norma, legislação citada em acórdão do STJ, tema do STJ ou verbete do TST)."""
    datas = datas_oficiais(sorted(pasta.glob("*.json")))
    anos = Counter((t, int(n), int(a)) for c in espelhos for t, n, a in
                   re.findall(r"(LEI|LCP|DEL|DEC)\s*:\s*\*?0*(\d+)\s*ANO:\s*(\d{4})", c.read_text(encoding="utf-8")))
    nomes_tipo = {"LEI": "Lei", "LCP": "Lei Complementar", "DEL": "Decreto-Lei", "DEC": "Decreto"}
    for tipo, nome in nomes_tipo.items():
        for numero, ano in re.findall(rf"\b{nome} n(?:º|\.º?|°) ?(\d[\d.]*)/(\d{{4}})", citacoes_oficiais):
            anos[tipo, int(numero.replace(".", "")), int(ano)] += 1
    saida, textos = [], {}
    for tipo, numero, data, sigla, nomes, ultimo, revogada_por in LEIS:
        oficiais, urn = datas.get(("CON" if tipo == "ADCT" else tipo, numero), set()), f"urn:lex:br:federal:{URN[tipo]}:{data};{numero}"
        if oficiais and data not in oficiais:
            raise SystemExit(f"Data divergente da oficial: {tipo} {numero}: {data} x {sorted(oficiais)}")
        nome, ementa, revogada = registro(pasta, f"{tipo}-{numero}") if tipo != "ADCT" else ("", "", False)
        if revogada != bool(revogada_por) and (tipo, numero) not in VIGENCIA_CONFERIDA and tipo != "ADCT":
            raise SystemExit(f"Revogação: {tipo} {numero}: na fonte {'está' if revogada else 'não está'} revogada; na lista, {revogada_por or 'nada'}. "
                             "Confira no texto oficial e acerte LEIS ou VIGENCIA_CONFERIDA.")
        if tipo != "ADCT" and (texto := texto_da_lei(pasta, tipo, numero, urn, data_dos_arquivos)):
            texto["norma"]["revogada"] = bool(revogada_por)
            textos[f"{tipo}-{numero}"] = texto
            if faltam := saltos(texto["norma"]["linhas"]):
                print(f"saltos de numeração: {tipo} {numero}: {' '.join(faltam)}")
            if ultimo and texto["norma"]["ultimo"] and ultimo != texto["norma"]["ultimo"]:
                print(f"último artigo: {tipo} {numero}: na lista {ultimo}; no texto {texto['norma']['ultimo']}")
            ultimo = texto["norma"]["ultimo"] or ultimo
        saida.append({"tipo": tipo, "numero": numero, "ano": int(data[:4]), "sigla": sigla, "nomes": [n for n in nomes.split("|") if n], "urn": urn,
                      "nome": nome, "ementa": ementa[:600], "data_conferida": bool(oficiais), "conferida": bool(oficiais) or (tipo, numero, int(data[:4])) in anos,
                      "ultimo_artigo": ultimo, "revogada": bool(revogada_por), "revogada_por": revogada_por})
    return saida, textos


def ultimas_leis(pasta: Path) -> dict[str, dict]:
    """O maior número de cada espécie na relação do ano, dos dados abertos do Senado."""
    saida = {}
    for tipo in SEQUENCIA_UNICA:
        docs = fonte_de_leis._documentos(json.loads((pasta / f"ultimas-{tipo}.senado.json").read_text(encoding="utf-8")), "ListaDocumento")
        numero, ano = max((int(d["numero"].replace(".", "")), int(d["anoassinatura"])) for d in docs)
        saida[tipo] = {"numero": numero, "ano": ano}
    return saida


def gravar(nome: str, conteudo: dict) -> None:
    dados = json.dumps(conteudo, ensure_ascii=False, separators=(",", ":"), sort_keys=False).encode()
    if nome.endswith(".gz"):
        memoria = io.BytesIO()
        with gzip.GzipFile(fileobj=memoria, mode="wb", compresslevel=9, mtime=0, filename="") as g:
            g.write(dados)
        dados = memoria.getvalue()
    (DESTINO / nome).parent.mkdir(parents=True, exist_ok=True)
    (DESTINO / nome).write_bytes(dados)
    if not nome.startswith("leis/"):
        print(f"{nome}: {len(dados)} bytes")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data", required=True, help="dia em que os arquivos foram baixados (AAAA-MM-DD)")
    for nome in ("stj", "tst", "tst-cancelamentos", "sv", "bnp", "temas", "leis"):
        p.add_argument(f"--{nome}", required=True, type=Path)
    p.add_argument("--espelhos", nargs="+", required=True, type=Path)
    a = p.parse_args()
    DESTINO.mkdir(parents=True, exist_ok=True)

    itens = sumulas_stj(a.stj)
    gravar("sumulas_stj.json.gz", {"fonte": origem(a.stj, "Superior Tribunal de Justiça, enunciados das súmulas",
        "https://scon.stj.jus.br/SCON/sumstj/", a.data,
           "https://www.stj.jus.br/docs_internet/jurisprudencia/tematica/download/SU/Verbetes/VerbetesSTJ.pdf") | {"ultimo": len(itens)},
           "itens": {"STJ": itens}})

    itens = verbetes_tst(a.tst)
    print("verbetes da página de cancelamentos conferidos com o livro:", conferir_cancelamentos(a.tst_cancelamentos, itens))
    for familia in itens.values():
        for v in familia.values():
            if v["situacao"] == "alterada" and (cancelados := itens_cancelados(v["nota"])):
                v["itens_cancelados"] = cancelados
    gravar("sumulas_tst.json.gz", {"fonte": origem(a.tst, "Tribunal Superior do Trabalho, livro de súmulas, OJs e precedentes normativos",
           "https://www.tst.jus.br/livro-de-sumulas-ojs-e-pns", a.data, "https://www.tst.jus.br/documents/d/guest/livrointernet-12-rtf")
           | {"ultimo": max(map(int, itens["TST"]))}, "itens": itens})

    banco = precedentes(a.bnp)
    print("súmulas vinculantes do banco conferidas com o informe da Previdência:", conferir_vinculantes(sumulas_vinculantes(a.sv), banco["STF:SV"]))
    print("precedentes:", {k: len(v) for k, v in banco.items()})
    gravar("precedentes_bnp.json.gz", {"fonte": {"nome": pangea.NOME, "link": pangea.LINK, "endereco": f"{pangea.LINK}api/v1/precedentes", "em": a.data,
           "ultimo": sum(map(len, banco.values()))}, "itens": banco})

    itens = temas_stj(a.temas)
    gravar("temas_stj.json.gz", {"fonte": origem(a.temas, "Superior Tribunal de Justiça, temas repetitivos (dados abertos)",
        "https://processo.stj.jus.br/repetitivos/temas_repetitivos/",
           a.data, "https://dadosabertos.web.stj.jus.br/dataset/precedentes-qualificados") | {"ultimo": max(map(int, itens)), "licenca": "CC BY"},
           "itens": {"STJ": itens}})

    tabela, textos = leis(a.leis, a.espelhos, a.temas.read_text(encoding="utf-8-sig") + texto_rtf(a.tst.read_bytes()), a.data)
    gravar("leis.json", {"fonte": {"nome": "Leis mais citadas, pelos registros do normas.leg.br e do Senado Federal", "link": "https://normas.leg.br/", "em": a.data,
           "ultimo": len(tabela)}, "ultimas": ultimas_leis(a.leis), "itens": tabela})
    for velho in (DESTINO / "leis").glob("*.json.gz"):
        if velho.name.removesuffix(".json.gz") not in textos:
            velho.unlink()
    for nome, texto in textos.items():
        gravar(f"leis/{nome}.json.gz", texto)
    print("textos de lei:", len(textos), "com", sum(x.stat().st_size for x in (DESTINO / "leis").iterdir()), "bytes")
    print("leis:", len(tabela), "conferidas:", sum(x["conferida"] for x in tabela), "com data oficial:", sum(x["data_conferida"] for x in tabela))
    print("sem conferência:", [f"{x['tipo']} {x['numero']}" for x in tabela if not x["conferida"]])


if __name__ == "__main__":
    main()
