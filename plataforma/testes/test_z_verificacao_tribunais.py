"""As pesquisas próprias dos tribunais, a do STF e as fontes de atos e leis estaduais (VER-01, ADR 110).

As respostas imitam a forma das de verdade, como estavam em 12/2026. Processos, nomes e decisões são inventados. A rede é de mentira, mas confere cada
endereço com a lista verdadeira. O que se prova em cada fonte: ela acha o processo pedido e só ele; não leva nome de parte nem de advogado; e a página que
mudou de forma, ou que diz que há julgado em outra aba, nunca vira "não encontrado"."""
from __future__ import annotations

import json
import re
import ssl
import sys
from pathlib import Path

import pytest

from autospdf.consultas import atos, pesquisas, servico, stf, tribunais
from autospdf.consultas.guarda import Guarda
from autospdf.consultas.leitura import do_primeiro_grau, grau, sem_titulo, so_a_ementa, texto_do_html
from autospdf.consultas.rede import AGENTE, NAVEGADOR, ErroConsulta, Rede, Resposta
from autospdf.consultas_rotas import TESTES
from autospdf.verificacao.citacoes import reconhecer
from autospdf.verificacao.conferencia import conferir
from autospdf.verificacao.modelo import Leitura, Trecho
from consultas_simuladas import TJPE_INICIO, Internet, Pronta, tjpe_escolha

NADA_NO_DJEN = {"comunicacao?": b'{"status":"success","count":0,"items":[]}'}
NOMES = re.compile("Autora Fict|Advogad[oa] Fict", re.I)
EMENTA = "DIREITO CIVIL. APELAÇÃO INVENTADA. EXEMPLO DE EMENTA. RECURSO DESPROVIDO."
CABECALHO = "PODER JUDICIÁRIO APELANTE: Autora Fictícia da Silva ADVOGADO do(a) APELANTE: Advogado Fictício - XX00000 "


def numero(jtr: str, sequencia: int = 1234, origem: str = "0001", ano: int = 2024) -> str:
    j, tr = jtr.split(".")
    return f"{sequencia:07d}-{98 - int(f'{sequencia:07d}{ano}{j}{tr}{origem}00') % 97:02d}.{ano}.{jtr}.{origem}"


def digitos(n: str) -> str:
    return re.sub(r"\D", "", n)


class RedeFalsa:
    """Mesma assinatura de `Rede`; responde pelo primeiro pedaço de endereço que casar."""

    def __init__(self, respostas: dict) -> None:
        self.respostas, self.pedidos, self.lista = respostas, [], Rede(servico.todas_as_fontes()[1])

    def sessao(self):
        return self

    def pedir(self, metodo, url, *, formulario=None, json=None, aceita="*/*", maximo=5 * 1024 * 1024, faixa=None, codificacao="utf-8", aceitar=(200,), autorizacao="", chave=""):
        self.lista._conferir(metodo, url)
        self.pedidos.append({"metodo": metodo, "url": url, "formulario": formulario, "json": json})
        r = next((v for k, v in self.respostas.items() if k in f"{metodo} {url}"), None)
        if r is None or isinstance(r, Exception):
            raise r or ErroConsulta("indisponivel", "a fonte não respondeu")
        if isinstance(r, Resposta):
            assert r.status in aceitar
            return r
        r = r if isinstance(r, bytes) else r.encode() if isinstance(r, str) else __import__("json").dumps(r, ensure_ascii=False).encode()
        return Resposta(200, "", r, {})


@pytest.fixture
def guarda():
    g = Guarda(None)
    yield g
    g.fechar()


@pytest.fixture(autouse=True)
def sem_chave(monkeypatch):
    monkeypatch.delenv("AUTOSPDF_DATAJUD_CHAVE", raising=False)


# ------------------------------------------------------------------ as respostas inventadas, na forma de cada site
def cartao_do_eproc(n: str, tribunal: str, orgao: str = "9ª Câmara Inventada", tipo: str = "Acórdão", quem: str = "RELATORA", julgado: str = "18/12/2025") -> str:
    campo = lambda nome, valor: f'<div><div class="resLabel">{nome} <a class="copiarCampoResultado"><span>content_copy</span></a></div><div class="resValue">{valor}</div></div>'  # noqa: E731
    return (f'<input id="hdnTotalResultado" value="1"><div class="card resultadoItem"><div class="resValueTipoJurisprudencia">{tipo}</div>'
            + campo("PROCESSO", f"{n}/{tribunal} AC - Apelação Cível") + campo("ÓRGÃO JULGADOR", orgao) + campo("DATA DO JULGAMENTO", julgado)
            + campo("DATA DA PUBLICAÇÃO", "19/12/2025") + campo(quem, "BELTRANA INVENTADA") + campo("DECISÃO", f"Vistos. {CABECALHO}") + campo("EMENTA", EMENTA) + "</div>")


def pagina_do_esaj(n: str, acordaos: int = 1, decisoes: int = 0) -> str:
    linha = (f'<tr class="fundocinza1"><td><table><tr class="ementaClass"><td><a class="esajLinkLogin downloadEmenta"> {n} </a></td></tr>'
             + "".join(f'<tr class="ementaClass2"><td><strong> {k} </strong> {v} </td></tr>' for k, v in (
                 ("Classe/Assunto:", "Apelação Cível / Compra e Venda"), ("Relator(a):", "Des. Beltrana Inventada"), ("Comarca:", "Cidade Exemplo"),
                 ("Órgão julgador:", "9ª Câmara Cível"), ("Data do julgamento:", "18/12/2025"), ("Data de publicação:", "19/12/2025")))
             + f'<tr class="ementaClass2"><td><div><strong>Ementa: </strong>{EMENTA}</div></td></tr></table></td></tr>')
    return (f'<input id="totalResultadoAba-A" value="{acordaos}"><input id="totalResultadoAba-D" value="{decisoes}"><table>' + (linha if acordaos else "")
            + "</table>" + ("" if acordaos else "<p>Não foi encontrado nenhum resultado correspondente à busca realizada.</p>"))


def do_falcao(n: str, tribunal: str = "TRT2", **mais) -> dict:
    return {"numeroProcesso": n, "classeProcesso": "Recurso Ordinário Trabalhista", "relator": "BELTRANA INVENTADA", "tribunal": tribunal, "turma": "9ª Turma",
            "ementa": f"<html><style><!-- p.Corpo {{}} --></style><p>EMENTA: {EMENTA}</p></html>", "textoAcordao": CABECALHO, "dataJulgamento": "18/12/2025"} | mais


def pagina_do_trf3(n: str) -> str:
    return (f'<a class="link-acordao "><div class="processo"><span class="info">{n}</span></div><div class="informacoes-basicas"><span class="info">ApCiv - APELAÇÃO CÍVEL</span>'
            '<span class="info">9ª Turma</span><span class="info info-relator"> Desembargadora Federal BELTRANA INVENTADA </span><span class="info">Intimação via sistema DATA: 19/12/2025</span>'
            f'<span class="info">Julgamento: 18/12/2025</span></div><div class="ementa"><span class="info info-ementa"> {CABECALHO} Ementa {EMENTA}</span></div></a>')


def do_trf5(n: str) -> dict:
    return {"recordsTotal": 1, "data": [{"numeroProcesso": digitos(n), "classeJudicial": "APELAÇÃO CÍVEL", "relator": "DESEMBARGADORA FEDERAL BELTRANA INVENTADA", "relatorAcordao": None,
                                         "orgaoJulgador": "9ª TURMA", "dataJulgamento": "2025-12-18", "texto": f"{CABECALHO}\n EMENTA \n {EMENTA} \n ACÓRDÃO \n Vistos e relatados, em que é parte Autora Fictícia"}]}


def do_tjba(n: str, total: int = 1) -> dict:
    x = {"dataPublicacao": "2025-12-19T03:00:00Z", "relator": {"nome": "BELTRANA INVENTADA"}, "orgaoJulgador": {"nome": "NONA TURMA RECURSAL"}, "classe": {"descricao": "Recurso Inominado"},
         "tipoDecisao": "ACORDAO", "numeroProcesso": n, "ementa": f"<p>{CABECALHO}</p><p>ACÓRDÃO</p><p>{EMENTA}</p><p>Vistos, relatados e discutidos estes autos, em que é recorrente Autora Fictícia.</p>"}
    return {"data": {"filter": {"decisoes": [x] if total else [], "itemCount": total}}}


def do_tjpa(n: str, total: int = 1) -> dict:
    x = {"numeroprocesso": n, "tipo": "Acórdão", "classe": {"nome": "APELAÇÃO CÍVEL"}, "orgaojulgadorcolegiado": {"nome": "9ª Turma de Direito Privado"},
         "orgaojulgador": {"nome": "Desembargadora BELTRANA INVENTADA"}, "datajulgamento": "2025-12-18", "datapublicacao": "2025-12-19", "ementatextopuro": f"Ementa: {EMENTA}",
         "textopuro": CABECALHO, "analiseCompleta": "Resumo feito por IA, que não é texto oficial.", "pessoas": ["Autora Fictícia"]}
    return {"data": {"content": [x] if total else [], "totalElements": total}}


def do_tjrn(n: str, total: int = 1, **mais) -> dict:
    x = {"numero_processo": digitos(n), "classe_judicial": "APELAÇÃO CÍVEL", "colegiado": "Nona Câmara Cível", "orgao_julgador": "Gab.", "magistrado": "BELTRANA INVENTADA", "grau": "2",
         "tipo_teor": "Acórdão", "ementa": f"<p>{EMENTA}</p>", "inteiro_teor": CABECALHO, "sigiloso": False} | mais
    return {"hits": {"total": total, "hits": [{"_source": x}] if total else []}}


FORMULARIO_DO_TJRR = ('<form id="menuinicial"><input name="javax.faces.ViewState" value="estado"><input type="text" name="menuinicial:j_idt99"><button type="submit" name="menuinicial:j_idt98"></button>'
                      '<button type="submit" name="menuinicial:btn_ou"></button><input type="text" name="menuinicial:numProcesso"></form>')


def pagina_do_tjrr(n: str, acordaos: int = 1, decisoes: int = 0, aviso: str = "") -> str:
    par = lambda a, b: f'<div class="docParagrafo"><div class="docTitulo">{a}</div><div class="docTexto">{b}</div></div>'  # noqa: E731
    linha = "<tr><td>" + "".join(par(*x) for x in (("PROCESSO", f"AC - Apelação Cível {digitos(n)} {aviso}"), ("RELATOR", "BELTRANA INVENTADA"), ("ÓRGÃO JULGADOR:", "Câmara Cível"),
                                                  ("DATA DO JULGAMENTO:", "18/12/2025"), ("DATA DA PUBLICAÇÃO:", "19/12/2025"), ("EMENTA:", EMENTA))) + "</td></tr>"
    return (f'<ul role="tablist"><li><a>ACÓRDÃOS ({acordaos})</a></li><li><a>DECISÃO MONOCRÁTICA ({decisoes})</a></li></ul><table><tbody id="x:dataTablePesquisa_data">'
            + (linha if acordaos else "<tr><td>Nenhum resultado encontrado</td></tr>") + "</tbody></table>")


def pagina_do_tjto(n: str, acordaos: int = 1, monocraticas: int = 0, sentencas: int = 0, aberta: int = 1) -> str:
    julgado = (f'<div class="panel panel-default panel-document"><button class="label-processo"><i></i>{n} </button><table>'
               + "".join(f"<tr><td> {a} </td><td>{b}</td></tr>" for a, b in (("Classe", "Apelação Cível"), ("Competência", "TURMAS DAS CAMARAS CIVEIS"), ("Relator", "BELTRANA INVENTADA"),
                                                                              ("Data Julgamento", "18/12/2025"))) + f'</table><div class="content_ementa">EMENTA: {EMENTA}</div></div>')
    return (f'<ul class="nav nav-tabs"><li>Acórdãos ({acordaos})</li><li>Decisões Monocráticas ({monocraticas})</li><li>Sentenças ({sentencas})</li></ul>'
            + (julgado if (acordaos, monocraticas, sentencas)[aberta - 1] else '<div class="panel-document"></div><p>Nenhum documento encontrado.</p>'))


def pagina_do_tjsc(n: str) -> str:
    return (f'<div class="resultados"><p><strong>Processo:</strong> <a><u>{n} (Acórdão do Tribunal de Justiça)</u></a><br><strong>Relatora:</strong> BELTRANA INVENTADA<br>'
            '<strong>Orgão Julgador:</strong> 9ª Câmara de Direito Civil<br><strong>Julgado em:</strong> 18/12/2025<br><strong>Classe:</strong> Apelação</p>'
            f'<textarea id="text_ementa_1">{EMENTA}</textarea></div>')


def do_tjes(n: str, total: int = 1) -> dict:
    return {"docs": [{"nr_processo": n, "classe_judicial": "APELAÇÃO CÍVEL", "orgao_julgador": "9ª Câmara Cível", "magistrado": "BELTRANA INVENTADA", "ementa": EMENTA,
                      "acordao": CABECALHO, "dt_juntada": "2025-12-20T10:00:00Z"}] if total else [], "total": total}


def do_tst(n: str, *mais: dict) -> dict:
    """O serviço manda junto o CPF de quem assinou."""
    x = {"numero": digitos(n), "tipo": {"codigoTipoJurisprudencia": "ACORDAO"}, "numFormatado": f"Ag-AIRR - {n}", "nomRelatorSemTratamento": "Beltrana Inventada",
         "orgaoJudicante": {"descricao": "9ª Turma"}, "dtaJulgamento": "2025-12-18", "dtaPublicacao": "2025-12-19T07:00:00", "ementa": f"<p>{EMENTA}</p>", "codCPFSignatario": "00000000191",
         "txtInteiroTeor": CABECALHO, "indicadores": []}
    return {"totalRegistros": 1 + len(mais), "registros": [{"registro": x | m} for m in ({}, *mais)]}


def pagina_do_stm(n: str) -> str:
    return (f'<div class="panel panel-default"><span class="label-processo">{n}</span><h4 class="title">APELAÇÃO CRIMINAL N.º {n}</h4><dl><dt>Relator(a):</dt><dd>BELTRANA INVENTADA</dd>'
            '<dt>Revisor(a):</dt><dd>OUTRO INVENTADO</dd><dt>Data de Julgamento:</dt><dd>18/12/2025</dd><dt>Data de Publicação:</dt><dd>19/12/2025</dd></dl>'
            f'<blockquote>EMENTA: {EMENTA}</blockquote></div>')


def do_cjf(n: str, **mais) -> dict:
    x = {"TRIBUNAL": "TRF1", "PROCESSO": digitos(n), "CLASSE": "AC - APELAÇÃO CIVEL", "RELATOR": "DESEMBARGADORA FEDERAL BELTRANA INVENTADA", "ORGAO_JULGADOR": "NONA TURMA",
         "DATA_DECISAO": "2025-12-18T03:00:00.000Z", "DATA_PUBLICACAO_PESQ": "2025-12-19T03:00:00.000Z", "TIPO_DOCUMENTO": "ACÓRDÃO", "EMENTA": EMENTA, "INTEIRO_TEOR": CABECALHO} | mais
    return {"results": {"total": {"value": 1}, "hits": [{"_source": x}]}}


def do_tjpb(n: str) -> dict:
    return {"total": 1, "hits": [{"numero_processo": n, "dt_ementa": "19/12/2025", "ementa": f"PROCESSO Nº: {n} CLASSE: APELAÇÃO CÍVEL (198) ASSUNTOS: [Exemplo] {CABECALHO}"}]}


def pagina_do_tjpe(n: str, aviso: str = "") -> str:
    return '<table class="tableDocumento">' + "".join(f"<tr><td>{a}</td></tr><tr><td>{b}</td></tr>" for a, b in (
        ("Processo", f"Apelação Cível 123456-7 {n} {aviso}"), ("Classe CNJ", "Apelação Cível"), ("Assunto CNJ", "Exemplo"), ("Relator(a)", "BELTRANA INVENTADA"), ("Órgão Julgador", "9ª Câmara Cível"),
        ("Data de Julgamento", "18/12/2025"), ("Data da Publicação/Fonte", "19/12/2025"), ("Ementa", EMENTA))) + "</table>"


def do_tjro(n: str, **mais) -> dict:
    x = {"nr_processo": digitos(n), "tipo": "EMENTA", "ds_classe_judicial": "APELAÇÃO CÍVEL", "ds_orgao_julgador_colegiado": "9ª Câmara Cível", "ds_nome": "BELTRANA INVENTADA",
         "dtjulgamento": "2025-12-18", "dtpublicacao": "2025-12-19T10:00:00", "nivel_sigilo_processo": 0, "ds_modelo_documento": f"<p>Ementa: {EMENTA}</p>"} | mais
    return {"hits": {"total": {"value": 1}, "hits": [{"_source": x}]}}


def do_tjrs(n: str, **mais) -> dict:
    x = {"numero_processo": digitos(n), "tipo_documento": "Acordao", "tipo_processo": "Apelação Cível", "orgao_julgador": "Nona Câmara Cível", "nome_relator": "Beltrana Inventada",
         "data_julgamento": "2025-12-18T03:00:00Z", "data_publicacao": "2025-12-19T03:00:00Z", "ementa_completa": [EMENTA], "documento_text": CABECALHO, "ind_segredo_justica": "N"} | mais
    return {"response": {"numFound": 1, "docs": [x]}}


NADA_NO_TST, NADA_NO_FALCAO = {"totalRegistros": 0, "registros": []}, {"documentos": [], "quantidadeTotal": 0}
NADA_NO_CJF = {"results": {"total": {"value": 0}, "hits": []}}
STM_SEM_NADA = Resposta(302, "text/html", b"", {"location": "index.php?search_filter_option=jurisprudencia&search_filter=numero"})
def do_tjap(n: str, **mais) -> dict:
    x = {"id": 1, "numero_cnj": n, "classe": "APELAÇÃO CÍVEL", "orgao_julgador": "CIDADE EXEMPLO", "secretaria": "Câmara Única", "relator": "BELTRANA INVENTADA", "ementa": f"Ementa : {EMENTA}",
         "data_publicacao": "2025-12-19T00:00:00.000Z", "trecho_encontrado": CABECALHO} | mais
    return {"total": 1, "pagina": 1, "resultados": [x]}


def do_tjmsp(n: str, **mais) -> list:
    return [{"numeroUnico": n, "relator": "BELTRANA INVENTADA", "orgaoJulgador": "9ª Câmara", "especie": "APELACAO CRIMINAL", "dataJulgamento": 1766026800000, "decisao": CABECALHO, "sigiloso": False,
             "ementa": "I. Caso em exame", "agrupamento": f"Ementa: {EMENTA}", "acordaoPdf": "JVBERi0="} | mais]


SEM_EPROC = '<input id="hdnTotalResultado" value=""><div id="headerResultados">0 documentos encontrados</div>'
PAGINA = "<html><body>início</body></html>"
# por tribunal: (J.TR, respostas com o processo, respostas de quem não tem nada, o que muda no item esperado)
CASOS = {
    "TST": ("5.03", {"pesquisa-textual": do_tst, "nacional-backend": NADA_NO_FALCAO}, {"pesquisa-textual": NADA_NO_TST, "nacional-backend": NADA_NO_FALCAO},
            {"orgao": "9ª Turma", "classe": "Ag-AIRR", "grau": ""}),
    "STM": ("7.00", {"stm.jus.br": pagina_do_stm}, {"stm.jus.br": STM_SEM_NADA}, {"orgao": "", "classe": "APELAÇÃO CRIMINAL", "grau": ""}),
    "TRF1": ("4.01", {"jurisprudencia.cjf": do_cjf, "eproctnu": SEM_EPROC}, {"jurisprudencia.cjf": NADA_NO_CJF, "eproctnu": SEM_EPROC}, {"orgao": "NONA TURMA", "classe": "APELAÇÃO CIVEL"}),
    "TRF2": ("4.02", {"eproc.trf2": lambda n: cartao_do_eproc(n, "TRF2"), "eproctnu": SEM_EPROC}, {"eproc.trf2": SEM_EPROC, "eproctnu": SEM_EPROC}, {}),
    "TRF3": ("4.03", {"web.trf3": pagina_do_trf3, "eproctnu": SEM_EPROC}, {"web.trf3": "<p>Nenhum Resultado Encontrado</p>", "eproctnu": SEM_EPROC}, {"orgao": "9ª Turma", "classe": "APELAÇÃO CÍVEL"}),
    "TRF4": ("4.04", {"trf4": lambda n: cartao_do_eproc(n, "TRF4"), "eproctnu": SEM_EPROC}, {"trf4": SEM_EPROC, "eproctnu": SEM_EPROC}, {}),
    "TRF5": ("4.05", {"documento:dt/G2": do_trf5, "eproctnu": SEM_EPROC}, {"documento:dt": {"recordsTotal": 0, "data": []}, "eproctnu": SEM_EPROC},
             {"orgao": "9ª TURMA", "classe": "APELAÇÃO CÍVEL", "publicado_em": ""}),
    "TRF6": ("4.06", {"trf6": lambda n: cartao_do_eproc(n, "TRF6"), "eproctnu": SEM_EPROC}, {"trf6": SEM_EPROC, "eproctnu": SEM_EPROC}, {}),
    "TRT2": ("5.02", {"nacional-backend": lambda n: {"documentos": [do_falcao(n)], "quantidadeTotal": 1}, "pesquisa-textual": NADA_NO_TST}, {"nacional-backend": NADA_NO_FALCAO, "pesquisa-textual": NADA_NO_TST},
             {"orgao": "9ª Turma", "classe": "Recurso Ordinário Trabalhista", "publicado_em": ""}),
    "TJAC": ("8.01", {"tjac": pagina_do_esaj}, {"tjac": pagina_do_esaj("", 0)}, {"orgao": "9ª Câmara Cível"}),
    "TJAM": ("8.04", {"tjam": pagina_do_esaj}, {"tjam": pagina_do_esaj("", 0)}, {"orgao": "9ª Câmara Cível"}),
    "TJAP": ("8.03", {"tjap": do_tjap}, {"tjap": {"total": 0, "pagina": 1, "resultados": []}}, {"orgao": "Câmara Única", "classe": "APELAÇÃO CÍVEL", "julgado_em": ""}),
    "TJMSP": ("9.26", {"tjmsp": do_tjmsp}, {"tjmsp": []}, {"orgao": "9ª Câmara", "classe": "APELACAO CRIMINAL", "publicado_em": ""}),
    "TJBA": ("8.05", {"tjba": do_tjba}, {"tjba": do_tjba("", 0)}, {"orgao": "NONA TURMA RECURSAL", "classe": "Recurso Inominado", "julgado_em": "", "grau": ""}),
    "TJES": ("8.08", {"core=pje2g&": do_tjes, "tjes": do_tjes("", 0)}, {"tjes": do_tjes("", 0)}, {"orgao": "9ª Câmara Cível", "classe": "APELAÇÃO CÍVEL", "julgado_em": "", "publicado_em": ""}),
    "TJMS": ("8.12", {"tjms.jus.br/cjsg": pagina_do_esaj, "cjpg": "<p>nenhum resultado</p>"}, {"cjsg": pagina_do_esaj("", 0), "cjpg": "<p>nenhum resultado</p>"}, {"orgao": "9ª Câmara Cível"}),
    "TJPA": ("8.14", {"tjpa": do_tjpa}, {"tjpa": do_tjpa("", 0)}, {"orgao": "9ª Turma de Direito Privado", "classe": "APELAÇÃO CÍVEL"}),
    "TJPB": ("8.15", {"GET https://pje-jurisprudencia.tjpb": '<meta name="_token" content="x">', "tjpb": do_tjpb}, {"GET https://pje-jurisprudencia.tjpb": '<meta name="_token" content="x">', "tjpb": {"total": 0, "hits": []}},
             {"orgao": "", "classe": "APELAÇÃO CÍVEL", "relator": "", "julgado_em": "", "publicado_em": "", "ementa": "", "grau": ""}),
    "TJPE": ("8.17", {"GET https://www.tjpe": TJPE_INICIO, "consulta.xhtml": tjpe_escolha(1), "escolhaResultado": pagina_do_tjpe}, {"GET https://www.tjpe": TJPE_INICIO, "consulta.xhtml": tjpe_escolha()},
             {"orgao": "9ª Câmara Cível"}),
    "TJRJ": ("8.19", {"tjrj": lambda n: cartao_do_eproc(n, "TJRJ")}, {"tjrj": SEM_EPROC}, {}),
    "TJRN": ("8.20", {"tjrn": do_tjrn}, {"tjrn": do_tjrn("", 0)}, {"orgao": "Nona Câmara Cível", "classe": "APELAÇÃO CÍVEL", "julgado_em": "", "publicado_em": ""}),
    "TJRO": ("8.22", {"tjro": do_tjro}, {"tjro": {"hits": {"total": {"value": 0}, "hits": []}}}, {"orgao": "9ª Câmara Cível", "classe": "APELAÇÃO CÍVEL"}),
    "TJRS": ("8.21", {"tjrs": do_tjrs}, {"tjrs": {"response": {"numFound": 0, "docs": []}}}, {"orgao": "Nona Câmara Cível"}),
    "TJRR": ("8.23", {"GET https://jurisprudencia.tjrr": FORMULARIO_DO_TJRR, "tjrr": pagina_do_tjrr}, {"GET https://jurisprudencia.tjrr": FORMULARIO_DO_TJRR, "tjrr": pagina_do_tjrr("", 0)},
             {"orgao": "Câmara Cível"}),
    "TJSC": ("8.24", {"eprocwebcon": SEM_EPROC, "busca.tjsc": pagina_do_tjsc}, {"eprocwebcon": SEM_EPROC, "busca.tjsc": "<p>Considerando que o sistema não encontrou resultados, analise:</p>"},
             {"orgao": "9ª Câmara de Direito Civil", "classe": "Apelação", "publicado_em": ""}),
    "TJTO": ("8.27", {"tjto": pagina_do_tjto}, {"tjto": pagina_do_tjto("", 0)}, {"orgao": "TURMAS DAS CAMARAS CIVEIS", "publicado_em": ""}),
}


def montar(respostas: dict, n: str) -> dict:
    return {k: v(n) if callable(v) else v for k, v in respostas.items()}


def perguntar(guarda, n: str, respostas: dict) -> tuple[dict, RedeFalsa]:
    rede, f = RedeFalsa(NADA_NO_DJEN | respostas), tribunais.FONTES["processo"]
    return f.consultar(rede, guarda, f.validar({"numero": n})), rede


# ------------------------------------------------------------------ o que todas têm de cumprir
@pytest.mark.parametrize("tribunal", CASOS)
def test_acha_o_processo_e_nao_leva_nome_de_parte_nem_de_advogado(guarda, tribunal):
    jtr, tem, _, muda = CASOS[tribunal]
    n = numero(jtr, origem="8400" if tribunal == "TRF5" else "0001")
    if tribunal == "TRF5":
        tem = tem | {"documento:dt/TR_RN": {"recordsTotal": 0, "data": []}}
    r, rede = perguntar(guarda, n, montar(tem, n))
    i, = r["itens"]
    esperado = {"numero": n, "tribunal": tribunal, "classe": "Apelação Cível", "orgao": "9ª Câmara Inventada", "relator": "BELTRANA INVENTADA", "julgado_em": "2025-12-18",
                "publicado_em": "2025-12-19", "ementa": EMENTA, "grau": "2º grau"} | muda
    assert r["situacao"] == "encontrado" and {k: i[k] if k != "relator" else i[k].upper() for k in esperado} == esperado and i["link"].startswith("https://")
    assert not re.search(f"{NOMES.pattern}|IA, que não é|00000000191", json.dumps(r, ensure_ascii=False), re.I)
    achou_acordao = bool(i["relator"] or i["ementa"])
    assert any("comunicaapi" in p["url"] for p in rede.pedidos) is not achou_acordao, "achado o acórdão no tribunal, o diário não é perguntado"


@pytest.mark.parametrize("tribunal", CASOS)
def test_quem_nao_tem_o_processo_passa_a_vez_ao_diario(guarda, tribunal):
    n = numero(CASOS[tribunal][0])
    r, rede = perguntar(guarda, n, montar(CASOS[tribunal][2], n))
    assert r["situacao"] == "nao_encontrado" and r["itens"] == [] and "comunicaapi" in rede.pedidos[-1]["url"]


@pytest.mark.parametrize("tribunal", CASOS)
@pytest.mark.parametrize("corpo", [b"", b"<html><body>Bem-vindo</body></html>", b"{}", b"null", b"[" * 100_000, b'{"erro": "manuten\xc3\xa7\xc3\xa3o"}'])
def test_pagina_que_mudou_e_erro_de_formato_e_nunca_nao_encontrado(guarda, tribunal, corpo):
    n = numero(CASOS[tribunal][0])
    with pytest.raises(ErroConsulta) as e:
        perguntar(guarda, n, {k: corpo for k in CASOS[tribunal][2]})
    assert e.value.codigo == "formato"


@pytest.mark.parametrize("tribunal", [t for t in CASOS if t != "TJES"])
def test_resposta_so_com_outro_processo_nao_confirma_o_pedido(guarda, tribunal):
    """Um acórdão que cita o processo, ou a resposta de outra pergunta: ou é erro, ou o processo não foi achado; nunca "encontrado"."""
    jtr, tem, vazio, _ = CASOS[tribunal]
    try:
        r, _ = perguntar(guarda, numero(jtr), montar(vazio | {k: v for k, v in tem.items()}, numero(jtr, 7777)))
        assert r["situacao"] == "nao_encontrado"
    except ErroConsulta as e:
        assert e.codigo == "formato"


def test_todo_endereco_e_https_e_de_site_oficial():
    assert all(h.endswith((".jus.br", ".leg.br", ".gov.br")) for h in servico.todas_as_fontes()[1])
    for nome, link, buscas in pesquisas.PROPRIAS.values():
        assert nome and link.startswith("https://") and link.split("/")[2].endswith(".jus.br") and buscas


def test_os_testes_da_administracao_sao_pedidos_validos_e_cobrem_cada_pesquisa():
    fontes = servico.todas_as_fontes()[0]
    for fonte, testes in TESTES.items():
        for consulta in testes.values():
            fontes[fonte].validar(consulta)
    testadas = {c["numero"][16:20] for c in TESTES["processo"].values()}
    assert {b for c, (_, _, b) in pesquisas.PROPRIAS.items() if c in testadas} == {b for _, _, b in pesquisas.PROPRIAS.values()}


# ------------------------------------------------------------------ o acórdão no diário, para o tribunal cuja pesquisa pede captcha
def no_diario(n: str, *publicacoes: dict) -> dict:
    x = {"siglaTribunal": "TJMG", "numero_processo": digitos(n), "nomeClasse": "Apelação Cível", "nomeOrgao": "9ª Câmara Cível", "tipoDocumento": "Acórdão", "data_disponibilizacao": "2025-12-19",
         "destinatarios": [{"nome": "AUTORA FICTÍCIA DA SILVA"}], "destinatarioadvogados": [{"advogado": {"nome": "Advogado Fictício"}}],
         "texto": f"{CABECALHO} EMENTA: {EMENTA} ACÓRDÃO Vistos e relatados, acordam os desembargadores"}
    return {"comunicacao?": {"status": "success", "count": len(publicacoes) or 1, "items": [x | p for p in publicacoes or ({},)]}}


def test_a_ementa_do_diario_vem_na_frente_e_a_resposta_diz_que_e_dele(guarda):
    n = numero("8.13")
    sentenca = {"tipoDocumento": "Sentença", "nomeOrgao": "1ª Vara Cível de Cidade Exemplo", "nomeClasse": "Procedimento Comum", "texto": f"Nesse sentido: EMENTA: {EMENTA} (TJXX) ACORDAM"}
    r, _ = perguntar(guarda, n, no_diario(n, sentenca, {}, {"tipoDocumento": "Intimação", "texto": "Fica a parte intimada."}))
    assert [(i["orgao"], i["ementa"]) for i in r["itens"]] == [("9ª Câmara Cível", EMENTA), ("1ª Vara Cível de Cidade Exemplo", "")] and r["diario"] is True and r["parcial"] is False
    assert not NOMES.search(json.dumps(r, ensure_ascii=False)) and r["itens"][0]["relator"] == r["itens"][0]["julgado_em"] == ""


@pytest.mark.parametrize("mais, ementa", [
    ({"tipoDocumento": "Intimação"}, EMENTA), ({"tipoDocumento": "Intimação", "texto": f"EMENTA: {EMENTA}"}, ""), ({"tipoDocumento": "Despacho"}, ""), ({"nomeOrgao": "1ª Vara Cível"}, ""),
    ({"tipoDocumento": None, "texto": None, "destinatarios": None, "destinatarioadvogados": "x"}, ""),
    ({"texto": f"EMENTA: {EMENTA} . - Advs: Advogado Fictício (OAB: 0/XX)"}, EMENTA.rstrip(".")),
    ({"texto": "EMENTA: RECURSO DE AUTORA FICTICIA DA SILVA PROVIDO. ACORDAM"}, "RECURSO DE […] PROVIDO."),
    ({"destinatarios": [], "texto": "APELANTE : Autora Fictícia da Silva ADVOGADO(A) : Outro EMENTA: RECURSO DE AUTORA FICTÍCIA DA SILVA PROVIDO. ACORDAM"}, "RECURSO DE […] PROVIDO.")])
def test_do_diario_so_sai_ementa_de_acordao_e_sem_o_nome_dos_envolvidos(guarda, mais, ementa):
    n = numero("8.13")
    r, _ = perguntar(guarda, n, no_diario(n, mais))
    assert r["itens"][0]["ementa"] == ementa and r["diario"] is True


def test_segredo_no_texto_do_diario_tira_a_ementa(guarda):
    n = numero("8.13")
    i, = perguntar(guarda, n, no_diario(n, {"texto": f"SEGREDO DE JUSTIÇA EMENTA: {EMENTA} ACORDAM"}))[0]["itens"]
    assert i["ementa"] == i["orgao"] == ""


def test_achada_so_a_sentenca_o_acordao_e_procurado_no_diario(guarda):
    n = numero("8.19")
    sentenca = {"tjrj": cartao_do_eproc(n, "TJRJ", "1ª Vara Cível", "Sentença", "MAGISTRADO")}
    r, _ = perguntar(guarda, n, sentenca | no_diario(n, {"siglaTribunal": "TJRJ"}))
    assert [(i["grau"], bool(i["ementa"])) for i in r["itens"]] == [("", True), ("1º grau", False)] and r["diario"] is True and "DJEN" in r["fonte"]["nome"]
    r, _ = perguntar(guarda, n, sentenca)
    assert len(r["itens"]) == 1 and r["diario"] is False and "TJRJ" in r["fonte"]["nome"] and "DJEN" in r["procurado"]
    r, _ = perguntar(guarda, n, sentenca | {"comunicacao?": ErroConsulta("tempo_excedido", "demorou")})
    assert r["situacao"] == "encontrado" and r["parcial"] is True


def test_do_diario_so_se_compara_o_texto_citado():
    """O acórdão publicado no diário pode não ser o citado: órgão e datas diferentes não provam erro."""
    n = numero("8.13")
    itens = [{"numero": n, "tribunal": "TJMG", "orgao": "9ª Câmara Cível", "relator": "", "ementa": e} for e in ("DIREITO CIVIL. OUTRO EXEMPLO DE EMENTA QUE NÃO FOI CITADA. RECURSO PROVIDO.", EMENTA)]

    def vista(texto: str) -> tuple:
        c, = reconhecer(Leitura("texto", [Trecho(texto)]))
        conferir([c], lambda *_: {"situacao": "encontrado", "itens": itens, "diario": True, "procurado": "x", "fonte": {"nome": "DJEN", "link": ""}}, processos=True)
        return c.situacao, [o["codigo"] for o in c.observacoes], c.oficial["ementa"]
    assert vista(f"Processo nº {n}, 3ª Câmara Cível, julgado em 05/03/2020.")[:2] == ("confere", ["so_o_processo"])
    assert vista(f"Processo nº {n}: “{EMENTA}”") == ("confere", [], EMENTA)
    assert vista(f"Processo nº {n}: “DIREITO PENAL. FURTO DE GADO EM ÁREA RURAL. INSIGNIFICÂNCIA AFASTADA PELO VALOR DO BEM.”")[0] == "nao_conferida"


def test_testar_um_tribunal_nao_gasta_o_limite_do_diario(guarda):
    n, f = numero("8.19"), tribunais.FONTES["processo"]
    rede = RedeFalsa({"tjrj": SEM_EPROC})
    r = f.consultar(rede, guarda, f.validar({"numero": n, "so_tribunal": True}))
    assert r["situacao"] == "nao_encontrado" and {p["url"].split("/")[2] for p in rede.pedidos} == {"eproc2g.tjrj.jus.br"}
    for ruim in ({"numero": n, "so_tribunal": False}, {"numero": n, "so_tribunal": 1}, {"so_tribunal": True}):
        with pytest.raises(ErroConsulta):
            f.validar(ruim)


# ------------------------------------------------------------------ o que é de cada uma
def test_no_eproc_a_sentenca_sai_sem_juiz_e_sem_data(guarda):
    """A citação costuma ser do acórdão: comparar com o juiz e a data da sentença daria divergência à toa."""
    n = numero("8.24")
    for orgao, tipo in (("1ª Vara Cível da Comarca de Cidade Exemplo", "Despachos/Decisões do Primeiro Grau"), ("", "Sentença")):
        i, = perguntar(guarda, n, {"eprocwebcon": cartao_do_eproc(n, "TJSC", orgao, tipo, "MAGISTRADO"), "busca.tjsc": "o sistema não encontrou resultados"})[0]["itens"]
        assert (i["grau"], i["relator"], i["julgado_em"], i["publicado_em"], i["ementa"]) == ("1º grau", "", "", "", "")


def test_turma_recursal_dos_juizados_nao_e_primeiro_grau():
    assert not do_primeiro_grau("5ª Turma Recursal dos Juizados Especiais Federais de Minas Gerais") and grau("5ª Turma Recursal dos Juizados Especiais") == ""
    assert grau("1ª Vara do Juizado Especial Cível") == "1º grau" and grau("Tribunal Pleno") == "2º grau" and grau("") == ""


def test_data_que_ainda_nao_chegou_nao_serve_para_desmentir_o_documento(guarda):
    n = numero("8.19")
    i, = perguntar(guarda, n, {"tjrj": cartao_do_eproc(n, "TJRJ", julgado="28/07/2099")})[0]["itens"]
    assert i["julgado_em"] == "" and i["publicado_em"] == "2025-12-19"


def test_processo_federal_mostra_tambem_a_decisao_da_tnu(guarda):
    n = numero("4.04")
    r = perguntar(guarda, n, {"trf4": cartao_do_eproc(n, "TRF4", "9ª Turma Recursal de Lugar Nenhum"), "eproctnu": cartao_do_eproc(n, "TNU", "")})[0]
    assert [(i["tribunal"], i["grau"]) for i in r["itens"]] == [("TRF4", ""), ("TNU", "")]


def test_decisao_de_um_so_relator_no_esaj_vem_de_outra_pagina(guarda):
    n = numero("8.01")
    r, rede = perguntar(guarda, n, {"trocaDePagina.do?tipoDeDecisao=D": pagina_do_esaj(n), "tjac": pagina_do_esaj(n, 0, 1)})
    i, = r["itens"]
    assert i["ementa"] == "" and i["relator"] == "Beltrana Inventada" and rede.pedidos[-1]["url"].endswith("tipoDeDecisao=D&pagina=1&conversationId=")


def test_julgado_em_outra_aba_e_achado_e_nao_processo_inexistente(guarda):
    """No TJRR, a primeira aba diz "nenhum resultado", e a outra, que há decisões: o processo existe."""
    i, = perguntar(guarda, numero("8.23"), {"GET https://jurisprudencia.tjrr": FORMULARIO_DO_TJRR, "tjrr": pagina_do_tjrr("", 0, 2)})[0]["itens"]
    assert i["grau"] == "2º grau" and i["relator"] == i["ementa"] == ""


def test_no_tjto_a_outra_aba_e_aberta_porque_a_conta_dela_inclui_quem_so_cita_o_processo(guarda):
    n, outro = numero("8.27"), numero("8.27", 99)
    r, rede = perguntar(guarda, n, {"minuta_selected=2": pagina_do_tjto(outro, 0, 3, 1, 2), "minuta_selected=3": pagina_do_tjto(n, 0, 3, 1, 3), "tjto": pagina_do_tjto("", 0, 3, 1)})
    i, = r["itens"]
    assert (i["grau"], i["relator"], i["julgado_em"], i["ementa"]) == ("1º grau", "", "", "") and len([p for p in rede.pedidos if "tjto" in p["url"]]) == 3
    r, _ = perguntar(guarda, n, {"minuta_selected=2": pagina_do_tjto(outro, 0, 3, 0, 2), "tjto": pagina_do_tjto("", 0, 3, 0)})
    assert r["situacao"] == "nao_encontrado"
    with pytest.raises(ErroConsulta):
        perguntar(guarda, n, {"minuta_selected=2": ErroConsulta("bloqueado", "a fonte recusou"), "tjto": pagina_do_tjto("", 0, 3, 0)})


def test_segredo_de_justica_dito_ao_lado_do_numero(guarda):
    n = numero("8.23")
    i, = perguntar(guarda, n, {"GET https://jurisprudencia.tjrr": FORMULARIO_DO_TJRR, "tjrr": pagina_do_tjrr(n, aviso="Segredo de justiça")})[0]["itens"]
    assert i["ementa"] == i["orgao"] == "" and i["classe"] == "Apelação Cível"
    n = numero("8.20")
    i, = perguntar(guarda, n, {"tjrn": do_tjrn(n, sigiloso=True)})[0]["itens"]
    assert i["ementa"] == i["orgao"] == ""


def test_o_nome_do_botao_do_tjrr_e_lido_da_pagina(guarda):
    n = numero("8.23")
    _, rede = perguntar(guarda, n, {"GET https://jurisprudencia.tjrr": FORMULARIO_DO_TJRR, "tjrr": pagina_do_tjrr(n)})
    f = rede.pedidos[-1]["formulario"]
    assert "menuinicial:j_idt98" in f and "menuinicial:btn_ou" not in f and f["menuinicial:numProcesso"] == n and f["javax.faces.ViewState"] == "estado"


def test_no_falcao_o_acordao_do_regional_e_o_do_tst_saem_juntos_e_o_repetido_uma_vez(guarda):
    n = numero("5.02")
    outro = do_falcao(numero("5.02", 99))
    r, rede = perguntar(guarda, n, {"pesquisa-textual": NADA_NO_TST, "nacional-backend": {
        "documentos": [do_falcao(n), do_falcao(n), do_falcao(n, "TST", turma="6ª Turma"), outro], "quantidadeTotal": 4}})
    assert [(i["tribunal"], i["grau"]) for i in r["itens"]] == [("TRT2", "2º grau"), ("TST", "")]
    assert f"texto=%22{n}%22" in rede.pedidos[1]["url"] and "size=10" in rede.pedidos[1]["url"], "o serviço recusa página de outro tamanho"


def test_acordao_que_so_cita_o_processo_nao_e_o_processo(guarda):
    citante = do_falcao(numero("5.02", 99), ementa=f"<p>Ver o processo {numero('5.02')}.</p>")
    assert perguntar(guarda, numero("5.02"), {"pesquisa-textual": NADA_NO_TST, "nacional-backend": {"documentos": [citante], "quantidadeTotal": 1}})[0]["situacao"] == "nao_encontrado"


def test_muitos_julgados_do_tst_nao_deixam_o_do_regional_de_fora(guarda):
    n = numero("5.02")
    muitos = do_tst(n, *({"dtaJulgamento": f"2024-01-{d:02d}"} for d in range(1, 13)))
    r, _ = perguntar(guarda, n, {"pesquisa-textual": muitos, "nacional-backend": {"documentos": [do_falcao(n)], "quantidadeTotal": 1}})
    assert [i["tribunal"] for i in r["itens"][:3]] == ["TST", "TRT2", "TST"] and len(r["itens"]) == 10 and r["parcial"] is False


def test_o_tst_responde_quando_o_falcao_esta_na_cota_e_a_divergencia_nao_vira_alerta(guarda):
    """O acórdão citado, do tribunal regional, pode ser um dos que o Falcão não mostrou."""
    n, f = numero("5.02"), tribunais.FONTES["processo"]
    for falcao, situacao in ((ErroConsulta("bloqueado", "a fonte recusou a consulta deste servidor"), "nao_conferida"), (NADA_NO_FALCAO, "atencao")):
        rede = RedeFalsa({"pesquisa-textual": do_tst(n), "nacional-backend": falcao} | NADA_NO_DJEN)
        r = f.consultar(rede, guarda, f.validar({"numero": n}))
        assert r["situacao"] == "encontrado" and r["parcial"] is (situacao == "nao_conferida") and ("Sem resposta completa" in r["procurado"]) is r["parcial"]
        texto = f"Processo nº {n}, Rel. Des. Sicrano de Outro Lugar, 3ª Turma, julgado em 05/03/2020."
        c, = reconhecer(Leitura("texto", [Trecho(texto)]))
        conferir([c], lambda _, consulta, f=f, rede=rede: f.consultar(rede, guarda, f.validar(consulta)), processos=True)
        vistas = {o["codigo"]: o["situacao"] for o in c.observacoes}
        assert vistas and set(vistas.values()) == {situacao} and ("fonte_parcial" in vistas) is r["parcial"], vistas


def test_no_tst_a_decisao_de_um_so_ministro_sai_sem_o_texto(guarda):
    n = numero("5.03")
    r, rede = perguntar(guarda, n, {"nacional-backend": NADA_NO_FALCAO, "pesquisa-textual": do_tst(n, {"tipo": {"codigoTipoJurisprudencia": "DESPACHO"}, "dtaJulgamento": None, "ementa": CABECALHO})})
    assert [(i["ementa"], i["julgado_em"]) for i in r["itens"]] == [(EMENTA, "2025-12-18"), ("", "")]
    assert "".join(rede.pedidos[0]["json"]["numeracaoUnica"].values()) == digitos(n)


def test_o_stm_que_volta_para_outra_pagina_nao_diz_que_nao_achou(guarda):
    with pytest.raises(ErroConsulta) as e:
        perguntar(guarda, numero("7.00"), {"stm.jus.br": Resposta(302, "text/html", b"", {"location": "manutencao.php"})})
    assert e.value.codigo == "formato"


def test_processo_do_trf1_mostra_tambem_a_decisao_da_tnu(guarda):
    n = numero("4.01")
    r = perguntar(guarda, n, {"jurisprudencia.cjf": do_cjf(n, TRIBUNAL="jef1", ORGAO_JULGADOR="9ª Turma Recursal - DF"), "eproctnu": cartao_do_eproc(n, "TNU", "")})[0]
    assert [(i["tribunal"], i["grau"]) for i in r["itens"]] == [("TRF1", ""), ("TNU", "")]


def test_no_tjpe_os_nomes_dos_campos_sao_lidos_da_pagina_e_a_decisao_de_um_so_relator_sai_sem_ementa(guarda):
    n = numero("8.17")
    r, rede = perguntar(guarda, n, {"GET https://www.tjpe": TJPE_INICIO, "consulta.xhtml": tjpe_escolha(0, 1), "escolhaResultado": pagina_do_tjpe(n)})
    i, = r["itens"]
    pedido, abrir = (p["formulario"] for p in rede.pedidos[1:])
    assert i["ementa"] == "" and i["relator"] == "BELTRANA INVENTADA"
    assert pedido["formPesquisaJurisprudencia:j_id71"] == n and "formPesquisaJurisprudencia:j_id72" in pedido and pedido["formPesquisaJurisprudencia:livre"] == ""
    assert pedido["acordaos"] == "on" and "desmarcada" not in pedido and pedido["javax.faces.ViewState"] == "estado"
    assert abrir["resultadoForm:j_id82"] and abrir["javax.faces.ViewState"] == "estado2"


@pytest.mark.parametrize("jtr, respostas", [
    ("9.26", lambda n: {"tjmsp": do_tjmsp(n, sigiloso=True)}), ("9.26", lambda n: {"tjmsp": do_tjmsp(n, sigiloso=None)}), ("8.21", lambda n: {"tjrs": do_tjrs(n, ind_segredo_justica="S")}), ("8.21", lambda n: {"tjrs": do_tjrs(n, ind_segredo_justica=None)}), ("8.22", lambda n: {"tjro": do_tjro(n, nivel_sigilo_processo=1)}),
    ("8.17", lambda n: {"GET https://www.tjpe": TJPE_INICIO, "consulta.xhtml": tjpe_escolha(1), "escolhaResultado": pagina_do_tjpe(n, "Segredo de justiça")}),
    ("4.01", lambda n: {"jurisprudencia.cjf": do_cjf(n, EMENTA=f"PROCESSO EM SEGREDO DE JUSTIÇA. {EMENTA}"), "eproctnu": SEM_EPROC})])
def test_nos_tribunais_que_marcam_o_segredo_nao_saem_a_ementa_nem_o_orgao(guarda, jtr, respostas):
    n = numero(jtr)
    i, = perguntar(guarda, n, respostas(n))[0]["itens"]
    assert i["ementa"] == i["orgao"] == "" and i["classe"]


def test_trf5_pergunta_a_turma_recursal_do_estado_do_processo(guarda):
    vazio = {"recordsTotal": 0, "data": []}
    for origem, onde in (("8400", ["G2", "TR_RN"]), ("8100", ["G2", "TR_CE"]), ("0000", ["G2"])):
        _, rede = perguntar(guarda, numero("4.05", origem=origem), {"documento:dt": vazio, "eproctnu": SEM_EPROC})
        assert [re.search(r"documento:dt/(\w+)", p["url"])[1] for p in rede.pedidos if "trf5" in p["url"]] == onde


def test_tjes_procura_nas_tres_bases_e_para_na_que_tem(guarda):
    n = numero("8.08")
    antigo = {"docs": [{"numero_processo_legado": f"067.02.000552-5 | {n}", "orgao_julgador": "NONA CÂMARA CÍVEL", "nome_desembargador": "BELTRANA INVENTADA",
                        "conteudo_decisao_html": f"<b>{EMENTA}</b>", "data_julgamento": "2007-03-13T03:00:00Z", "data_publicacao": ["2007-04-03T03:00:00Z"]}], "total": 1}
    r, rede = perguntar(guarda, n, {"core=legado": antigo, "tjes": do_tjes("", 0)})
    i, = r["itens"]
    assert (i["julgado_em"], i["publicado_em"], i["ementa"]) == ("2007-03-13", "2007-04-03", EMENTA) and len(rede.pedidos) == 3


@pytest.mark.parametrize("texto, ementa", [
    (f"{CABECALHO} EMENTA {EMENTA} ACÓRDÃO Vistos e relatados estes autos, em que é parte Autora Fictícia", EMENTA), (f"{CABECALHO} E M E N T A: {EMENTA} R E L A T Ó R I O Autora Fictícia", EMENTA),
    (f"{CABECALHO} Ementa {EMENTA} ACORDAM os magistrados", EMENTA), (f"{CABECALHO} ACÓRDÃO {EMENTA} Vistos, relatados e discutidos, em que figura Autora Fictícia", EMENTA),
    (f"{CABECALHO} EMENTA {EMENTA} ACÓRDÃO EMBARGADO MANTIDO. VOTO", f"{EMENTA} ACÓRDÃO EMBARGADO MANTIDO."), (f"{CABECALHO} Trata-se de apelação de Autora Fictícia.", ""), ("", ""),
    (f"{CABECALHO} EMENTA RECURSO PROVIDO. Vistos e relatados, em que é parte Autora Fictícia", "RECURSO PROVIDO."), (f"{CABECALHO} ACÓRDÃO EMENTA: {EMENTA} Vistos, relatados, Autora Fictícia", EMENTA)])
def test_so_a_ementa_sai_do_acordao(texto, ementa):
    assert so_a_ementa(texto) == ementa


def test_estilos_e_comentarios_do_word_nao_sao_texto():
    assert texto_do_html("<html><head><style><!-- p {x} --></style></head><body><!--[if gte mso 9]><xml>lixo</xml><![endif]--><p>O texto<br>visto.</p></body></html>") == "O texto visto."
    assert texto_do_html(None) == texto_do_html("  ") == ""


@pytest.mark.parametrize("nome, limpo", [("Des. Fulano de Tal", "Fulano de Tal"), ("DESEMBARGADORA FEDERAL FULANA", "FULANA"), ("Juíza Fulana", "Fulana"), ("Juiz Federal Convocado Fulano", "Fulano"),
                                         ("Desidério Inventado", "Desidério Inventado"), ("Min. Fulana", "Fulana")])
def test_titulo_nao_faz_parte_do_nome(nome, limpo):
    assert sem_titulo(nome) == limpo


# ------------------------------------------------------------------ recusa
@pytest.mark.parametrize("cabecalho, status, repouso", [(("x-rate-limit-retry-after-seconds", "28560"), 429, 28560), (("x-amzn-waf-action", "challenge"), 202, 900)])
def test_a_cota_do_falcao_e_o_desafio_do_waf_deixam_a_fonte_em_repouso(cabecalho, status, repouso):
    internet = Internet()
    try:
        internet.rota("GET", "jurisprudencia.tjto.jus.br", "/consulta.php", Pronta(b"{}", "application/json", status, (cabecalho,)))
        rede = internet.rede(pesquisas.ENDERECOS)
        for _ in range(2):
            with pytest.raises(ErroConsulta) as e:
                rede.pedir("GET", "https://jurisprudencia.tjto.jus.br/consulta.php?q=")
            assert e.value.codigo == "bloqueado" and repouso - 5 < e.value.repouso_s <= repouso
        assert len(internet.pedidos) == 1, "o programa não insiste"
    finally:
        internet.fechar()


def test_cada_site_recebe_o_nome_da_regra_dele_e_a_pagina_bloqueada_do_tjro_e_recusa():
    internet = Internet()
    try:
        bloqueio = "<html><head><title>STIC - Página Bloqueada</title></head><body>Acesso negado</body></html>"
        internet.rota("POST", "juris-back.tjro.jus.br", "/search/varios_parametros/", bloqueio)
        internet.rota("POST", "www.tjrs.jus.br", "/buscas/jurisprudencia/ajax.php", {})
        rede = internet.rede(pesquisas.ENDERECOS)
        rede.pedir("POST", "https://www.tjrs.jus.br/buscas/jurisprudencia/ajax.php", formulario={})
        with pytest.raises(ErroConsulta) as e:
            rede.pedir("POST", "https://juris-back.tjro.jus.br/search/varios_parametros/", json={})
        assert e.value.codigo == "bloqueado" and [p.cabecalhos["User-Agent"] for p in internet.pedidos] == [AGENTE, NAVEGADOR]
        assert {h for h, r in servico.todas_as_fontes()[1].items() if r.agente} == {"juris-back.tjro.jus.br"}
    finally:
        internet.fechar()


class NavegadorFalso:
    """No lugar da biblioteca httpcloak: anota como foi chamada e devolve o que se mandar."""
    HTTPCloakError, usos = type("HTTPCloakError", (Exception,), {}), []

    def __init__(self, status: int = 200, corpo: bytes = b"[]", falha: Exception | None = None) -> None:
        self.resposta, self.falha = (status, corpo), falha

    def Session(self, **opcoes):  # noqa: N802
        self.usos.append(opcoes)
        return self

    def request(self, metodo, url, data, headers):
        self.usos[-1] |= {"metodo": metodo, "url": url, "corpo": data, "cabecalhos": headers}
        if self.falha:
            raise self.falha
        return type("R", (), {"status_code": self.resposta[0], "content": self.resposta[1], "headers": {"Content-Type": ["application/json"], "Set-Cookie": ["a=b"]}})()

    def close(self):
        self.usos[-1]["fechada"] = True


def ao_tjmsp(monkeypatch, falso: object, ip: str = "93.184.215.14", maximo: int = 1000) -> Resposta:
    monkeypatch.setitem(sys.modules, "httpcloak", falso)
    rede = Rede(pesquisas.ENDERECOS, resolver=lambda *a, **k: [(2, 1, 6, "", (ip, 443))], dormir=lambda s: None)
    return rede.pedir("POST", "https://api-jurisprudencia.tjmsp.jus.br/v1/jurisprudencia/retornaPesquisaAberta", json={"a": 1}, maximo=maximo)


def test_o_pedido_de_navegador_vai_ao_endereco_conferido_e_nao_segue_desvio(monkeypatch):
    NavegadorFalso.usos.clear()
    r = ao_tjmsp(monkeypatch, NavegadorFalso())
    u, = NavegadorFalso.usos
    assert r.dados == b"[]" and "set-cookie" not in r.cabecalhos and u["fechada"] and u["metodo"] == "POST" and json.loads(u["corpo"]) == {"a": 1}
    assert u["connect_to"] == {"api-jurisprudencia.tjmsp.jus.br": "93.184.215.14"} and u["allow_redirects"] is False and u["disable_ech"] and u["without_cookie_jar"] and u.get("verify", True)
    assert u["cabecalhos"]["Origin"] == "https://jurisprudencia.tjmsp.jus.br" and "User-Agent" not in u["cabecalhos"]
    assert {h for h, r in servico.todas_as_fontes()[1].items() if r.navegador} == {"api-jurisprudencia.tjmsp.jus.br"}


@pytest.mark.parametrize("falso, opcoes, codigo", [
    (None, {}, "indisponivel"), (NavegadorFalso(403), {}, "bloqueado"), (NavegadorFalso(302), {}, "indisponivel"), (NavegadorFalso(corpo=b"x" * 2000), {}, "formato"),
    (NavegadorFalso(falha=NavegadorFalso.HTTPCloakError("caiu")), {}, "indisponivel"), (NavegadorFalso(), {"ip": "10.0.0.5"}, "indisponivel")])
def test_o_pedido_de_navegador_que_falha_diz_por_que(monkeypatch, falso, opcoes, codigo):
    NavegadorFalso.usos.clear()
    with pytest.raises(ErroConsulta) as e:
        ao_tjmsp(monkeypatch, falso, **opcoes)
    assert e.value.codigo == codigo and not ("ip" in opcoes and NavegadorFalso.usos), "endereço interno nem chega à biblioteca"


def test_as_duas_formas_de_abrir_a_conexao_conferem_o_certificado():
    estado = Rede(pesquisas.ENDERECOS)._estado
    for c in (estado.tls(), estado.tls(True)):
        assert c.verify_mode == ssl.CERT_REQUIRED and c.check_hostname
    assert estado.tls(True) is estado.tls(True) is not estado.tls() and {h for h, r in pesquisas.ENDERECOS.items() if r.tls_comum} == {"pje-jurisprudencia.tjpb.jus.br"}


# ------------------------------------------------------------------ STF
def do_stf(classe: str, n: int, incidente: str | None = None, base: str = "acordaos", **mais) -> dict:
    p = "processo_classe_processual_unificada_"
    return {"_source": {"base": base, "processo_numero": str(n), f"{p}classe_sigla": classe, f"{p}incidente_sigla": incidente, "relator_processo_nome": "MIN. BELTRANA INVENTADA",
                        "relator_acordao_nome": None, "orgao_julgador": "Segunda Turma", "julgamento_data": "2025-12-16", "publicacao_data": "2025-12-19", "ementa_texto": EMENTA,
                        "procedencia_geografica_uf_sigla": "SP"} | mais}


def resposta_do_stf(*achados: dict) -> dict:
    return {"result": {"hits": {"total": {"value": len(achados)}, "hits": list(achados)}}}


def ao_stf(guarda, *achados: dict, **consulta) -> dict:
    f = stf.FONTES["acordao_stf"]
    return f.consultar(RedeFalsa({"stf.jus.br": resposta_do_stf(*achados)}), guarda, f.validar(consulta))


def test_stf_so_devolve_a_classe_pedida_e_poe_na_frente_o_da_data(guarda):
    r = ao_stf(guarda, do_stf("RMS", 900001), do_stf("HC", 900001, "ED"), do_stf("HC", 900001), do_stf("HC", 900001, "MC", "decisoes", julgamento_data="2025-02-05", decisao_texto=CABECALHO),
               classe="HC", numero=900001, julgado_em="2025-02-05")
    assert [i["classe"] for i in r["itens"]] == ["HC MC", "HC", "HC ED"] and r["itens"][0]["ementa"] == "" and not NOMES.search(json.dumps(r, ensure_ascii=False))
    assert (r["itens"][1]["relator"], r["itens"][1]["uf"], r["itens"][1]["ementa"]) == ("BELTRANA INVENTADA", "SP", EMENTA)


def test_stf_re_e_are_dividem_a_numeracao_e_as_outras_classes_nao(guarda):
    assert ao_stf(guarda, do_stf("ARE", 900002), classe="RE", numero=900002)["itens"][0]["classe"] == "ARE"
    r = ao_stf(guarda, do_stf("RMS", 900003), classe="HC", numero=900003)
    assert r["situacao"] == "nao_encontrado" and "HC 900.003" in r["procurado"]


@pytest.mark.parametrize("corpo", [{}, {"result": {"hits": {"total": {"value": 3}, "hits": []}}}, resposta_do_stf(do_stf("HC", 5)), b"<html>", {"result": {"hits": {"total": 1, "hits": [{}]}}}])
def test_stf_em_outro_formato_e_erro(guarda, corpo):
    f = stf.FONTES["acordao_stf"]
    with pytest.raises(ErroConsulta) as e:
        f.consultar(RedeFalsa({"stf.jus.br": corpo}), guarda, f.validar({"classe": "HC", "numero": 900001}))
    assert e.value.codigo == "formato"


@pytest.mark.parametrize("consulta", [{}, {"classe": "REsp", "numero": 1}, {"classe": "HC", "numero": "1"}, {"classe": "HC", "numero": True}, {"classe": "HC", "numero": 0},
                                      {"classe": "HC", "numero": stf.MAXIMO + 1}, {"classe": "HC", "numero": 1, "x": 1}, {"classe": "HC", "numero": 1, "julgado_em": "16/12/2025"}])
def test_consulta_ao_stf_malfeita_nao_sai(consulta):
    with pytest.raises(ErroConsulta) as e:
        stf.FONTES["acordao_stf"].validar(consulta)
    assert e.value.codigo == "pedido_invalido"


def test_o_que_se_pergunta_ao_stf_nao_fica_guardado(tmp_path):
    g = Guarda(tmp_path)
    ao_stf(g, do_stf("HC", 900001), classe="HC", numero=900001)
    with g.conexao() as c:
        assert "900001" not in "\n".join(c.iterdump())
    g.fechar()


# ------------------------------------------------------------------ atos e leis dos estados
CNJ = ('<table><thead><tr><th>Tipo</th><th>Número</th><th>Data</th><th>Origem</th><th>Situação</th><th>Ementa</th></tr></thead><tbody>%s</tbody></table>')
linha_do_cnj = lambda n, dia, situacao="Vigente", origem="Presidência", tipo="Resolução": (  # noqa: E731
    f'<tr><td>{tipo}</td><td>{n}</td><td>{dia}</td><td>{origem}</td><td>{situacao}</td><td><a href="atos/detalhar/77">Dispõe sobre o exemplo.</a></td></tr>')


def lexml(titulo: str, dia: str, urn: str) -> str:
    linha = lambda a, b: f'<li><div class="row"><div class="col-md-1">{a}</div><div class="col-md-11">{b}</div></div></li>'  # noqa: E731
    return "<ul>" + linha("Localidade", "São Paulo") + linha("Título", titulo) + linha("Data", dia) + linha("Ementa", "Dispõe sobre o exemplo.") + linha("Nome Uniforme", urn) + "</ul>"


def ato(guarda, corpo: object, especie: str, orgao: str, n: int, ano: int | None) -> tuple[dict, RedeFalsa]:
    f, rede = atos.FONTES["ato"], RedeFalsa({"https://": corpo})
    return f.consultar(rede, guarda, f.validar({"especie": especie, "orgao": orgao, "numero": n, "ano": ano})), rede


def test_ato_do_cnj_achado_e_guardado(guarda):
    r, _ = ato(guarda, CNJ % linha_do_cnj(9001, "18/12/2025"), "resolucao", "CNJ", 9001, 2025)
    assert r["situacao"] == "encontrado" and r["itens"] == [{"nome": "Resolução CNJ 9.001/2025 (Presidência)", "numero": 9001, "ano": 2025, "data": "2025-12-18", "ementa": "Dispõe sobre o exemplo.",
                                                             "situacao": "Vigente", "link": "https://atos.cnj.jus.br/atos/detalhar/77"}]
    assert ato(guarda, b"fora do ar", "resolucao", "CNJ", 9001, 2025)[1].pedidos == []


def test_ano_errado_do_ato_mostra_o_certo_e_numero_que_nao_ha_nao_e_achado(guarda):
    r, _ = ato(guarda, CNJ % linha_do_cnj(9001, "18/12/2025"), "resolucao", "CNJ", 9001, 2020)
    assert r["situacao"] == "nao_encontrado" and "só há de 2025" in r["procurado"]
    assert ato(guarda, CNJ % "", "resolucao", "CNJ", 9002, 2025)[0]["situacao"] == "nao_encontrado"


def test_portarias_de_mesmo_numero(guarda):
    linhas = linha_do_cnj(10, "18/12/2025", tipo="Portaria") + linha_do_cnj(10, "17/12/2025", tipo="Portaria", origem="Corregedoria") + linha_do_cnj(10, "17/12/2024", tipo="Portaria")
    assert ato(guarda, CNJ % linhas, "portaria", "CNJ", 10, None)[0]["situacao"] == "insuficiente"
    assert len(ato(guarda, CNJ % linhas, "portaria", "CNJ", 10, 2025)[0]["itens"]) == 2 and len(ato(guarda, CNJ % linhas, "portaria", "CNJ", 10, 2024)[0]["itens"]) == 1


def test_norma_do_banco_central_com_nome_novo_ou_antigo(guarda):
    norma = {"conteudo": [{"Titulo": "Resolução N° 9.003", "Numero": 9003.0, "Data": "2025-12-18T13:00:00Z", "Assunto": "Dispõe sobre o exemplo.", "Revogado": True, "Cancelado": False, "Texto": "<p>…</p>"}]}
    f, rede = atos.FONTES["ato"], RedeFalsa({"p1=Resolu%C3%A7%C3%A3o%20CMN&": {"conteudo": []}, "p1=Resolu%C3%A7%C3%A3o&": norma})
    r = f.consultar(rede, guarda, f.validar({"especie": "resolucao", "orgao": "CMN", "numero": 9003, "ano": 2025}))
    assert r["situacao"] == "encontrado" and (r["itens"][0]["nome"], r["itens"][0]["situacao"]) == ("Resolução nº 9.003/2025", "Revogado") and len(rede.pedidos) == 2


def test_lei_estadual_no_lexml(guarda):
    r, rede = ato(guarda, lexml("Lei nº 99.001, de 18/12/2025", "18/12/2025", "urn:lex:br;mato.grosso.sul:estadual:lei:2025-12-18;99001"), "lei", "MS", 99001, 2025)
    assert r["situacao"] == "encontrado" and r["itens"][0]["data"] == "2025-12-18" and rede.pedidos[0]["url"].endswith("/urn/urn:lex:br;mato.grosso.sul:estadual:lei:2025;99001")
    assert ato(guarda, "<p>x</p>", "lei", "DF", 5, None)[0]["situacao"] == "insuficiente", "sem o ano não há endereço para perguntar"


def test_o_que_o_lexml_nao_tem_nao_prova_nada(guarda):
    r, _ = ato(guarda, "<title>Resolver de URN :: urn não encontrada</title><body>O documento solicitado não pôde ser encontrado</body>", "lei", "RS", 99002, 2025)
    assert r["situacao"] == "insuficiente" and "não tem todos os atos" in r["procurado"]


@pytest.mark.parametrize("especie, orgao, corpo", [
    ("resolucao", "CNJ", b"<html>manuten</html>"), ("portaria", "MTE", b"<html>manuten</html>"), ("portaria", "MTE", "<script id='x_BuscaDouPortlet_params'>{}</script>"),
    ("resolucao normativa", "ANS", b"{}"), ("resolucao normativa", "ANS", b"<html>manuten</html>"), ("resolucao", "CNJ", (CNJ % "<tr><td>Resolução</td><td>9</td></tr>").encode()), ("circular", "BCB", b"{}"), ("circular", "BCB", {"conteudo": [{"Titulo": "x"}]}),
    ("lei", "SP", b"<html>manuten</html>"), ("lei", "SP", lexml("Lei nº 8, de 18/12/2025", "18/12/2025", "urn:lex:br;sao.paulo:estadual:lei:2025-12-18;8"))])
def test_ato_em_outro_formato_ou_outra_norma_e_erro_e_nao_fica_guardado(guarda, especie, orgao, corpo):
    for _ in range(2):
        with pytest.raises(ErroConsulta) as e:
            ato(guarda, corpo, especie, orgao, 9, 2025)
        assert e.value.codigo == "formato"


@pytest.mark.parametrize("consulta", [{}, {"especie": "resolucao", "orgao": "OAB", "numero": 1}, {"especie": "decreto", "orgao": "CNJ", "numero": 1}, {"especie": "lei", "orgao": "XX", "numero": 1},
                                      {"especie": "lei", "orgao": "SP", "numero": "1"}, {"especie": "lei", "orgao": "SP", "numero": 0}, {"especie": "lei", "orgao": "SP", "numero": 1, "ano": 1500}])
def test_ato_sem_fonte_ou_malfeito_nao_sai(consulta):
    with pytest.raises(ErroConsulta) as e:
        atos.FONTES["ato"].validar(consulta)
    assert e.value.codigo == "pedido_invalido"


TELA_DA_ANS = '{"datasource":{"entity":"Legislacao.Legislacao","scope":"x","queryId":"codigoInventado01","sort":[["DataDOU","desc"]],"arguments":{"currentObject$Legislacao_Numero":"x"}}}'


def da_ans(*atos_: tuple[str, str]) -> dict:
    return {"count": len(atos_), "partialObjects": [{"objectType": "Legislacao.Legislacao", "attributes": {"Titulo": {"value": t}, "Status": {"value": s}, "DataDOU": {"value": 1766113200000},
                                                                                                           "Ementa": {"value": "<p>Dispõe sobre o exemplo.</p>"}}} for t, s in atos_]}


class RedeDaAns(RedeFalsa):
    """O site responde a tudo no mesmo endereço: o que muda é a ação pedida."""

    def pedir(self, metodo, url, *, json=None, chave="", **k):
        self.respostas = {"GET": TELA_DA_ANS, "POST": {"csrftoken": "chave-inventada"} if json and json["action"] == "get_session_data" else self.achados}
        self.chaves = [*getattr(self, "chaves", []), chave]
        return super().pedir(metodo, url, json=json, chave=chave, **k)


def test_ato_da_ans_com_a_situacao_e_so_da_especie_pedida(guarda):
    f, rede = atos.FONTES["ato"], RedeDaAns({})
    rede.achados = da_ans(("Resolução Normativa - RN ANS nº 965, de 25 fevereiro 2025", "Revogada"), ("Resolução Operacional - RO ANS nº 965, de 19 junho 2007", "Vigente"),
                          ("Resolução Normativa - RN ANS nº 1.965, de 25 fevereiro 2025", "Vigente"))
    r = f.consultar(rede, guarda, f.validar({"especie": "resolucao normativa", "orgao": "ANS", "numero": 965, "ano": 2025}))
    i, = r["itens"]
    assert (r["situacao"], i["nome"], i["situacao"], i["ano"], i["ementa"]) == ("encontrado", "Resolução Normativa - RN ANS nº 965, de 25 fevereiro 2025", "Revogada", 2025, "Dispõe sobre o exemplo.")
    assert rede.pedidos[-1]["json"]["params"]["queryId"] == "codigoInventado01" and rede.chaves == ["", "", "chave-inventada"]
    rede.achados = da_ans()
    assert f.consultar(rede, guarda, f.validar({"especie": "portaria", "orgao": "ANS", "numero": 9, "ano": 2025}))["situacao"] == "nao_encontrado"


MINISTERIO = "Ministério do Trabalho e Emprego/Gabinete do Ministro"


def no_dou(*achados: tuple, vezes: int = 1) -> str:
    lista = [{"title": t, "hierarchyStr": o, "pubDate": d, "urlTitle": "portaria-9.665", "content": (c or [""])[0]} for t, o, d, *c in achados] * vezes
    return f"<html><script id='_br_BuscaDouPortlet_params' type='application/json'>{json.dumps({'jsonArray': lista})}</script></html>"


@pytest.mark.parametrize("titulo, orgao, resto, acha", [
    ("PORTARIA MTE <span class='highlight'>Nº 9.665</span>, DE 13 DE NOVEMBRO DE 2025", MINISTERIO, (), True), ("Portaria", MINISTERIO, ("Portaria PORTARIA/MTE Nº 9.665, DE 13 DE NOVEMBRO DE 2025 Dispõe",), True),
    ("PORTARIA Nº 9.665, DE 13 DE NOVEMBRO DE 2025", "Ministério da Defesa/Gabinete do Ministro", (), False), ("PORTARIA MTE Nº 1, DE 2 DE DEZEMBRO DE 2025", MINISTERIO, ("Revoga a Portaria Nº 9.665",), False),
    ("PORTARIA MTE Nº 9.665, DE 13 DE NOVEMBRO DE 2024", MINISTERIO, (), False), ("PORTARIA CONJUNTA MTE Nº 9.665, DE 13 DE NOVEMBRO DE 2025", MINISTERIO, (), False),
    ("PORTARIA MTE Nº 19.665, DE 13 DE NOVEMBRO DE 2025", MINISTERIO, (), False)])
def test_ato_no_diario_oficial(guarda, titulo, orgao, resto, acha):
    r, rede = ato(guarda, no_dou((titulo, orgao, "14/11/2025", *resto)), "portaria", "MTE", 9665, 2025)
    assert r["situacao"] == ("encontrado" if acha else "insuficiente") and len(rede.pedidos) == 1 and "publishFrom=01-01-2025&publishTo=31-03-2026" in rede.pedidos[0]["url"]
    if acha:
        i, = r["itens"]
        assert i["data"] == "2025-11-14" and "9.665, DE 13" in i["nome"] and "não diz se o ato foi alterado ou revogado" in i["nota"] and i["situacao"] == "" and "<" not in i["nome"]


def test_pagina_cheia_no_diario_oficial_e_repetida_com_o_tipo_do_ato(guarda):
    outro, este = ("ATO Nº 9.665, DE 1º DE JULHO DE 2025", "Outro", "02/07/2025"), ("PORTARIA MTE Nº 9.665, DE 13 DE NOVEMBRO DE 2025", MINISTERIO, "14/11/2025")
    f, rede = atos.FONTES["ato"], RedeFalsa({"artType=Portaria": no_dou(este), "https://": no_dou(outro, vezes=75)})
    r = f.consultar(rede, guarda, f.validar({"especie": "portaria", "orgao": "MTE", "numero": 9665, "ano": 2025}))
    assert r["situacao"] == "encontrado" and len(rede.pedidos) == 2


def test_republicado_vale_a_primeira_data_e_sem_o_ano_nao_se_procura(guarda):
    nome = "PORTARIA MTE Nº 9.665, DE 13 DE NOVEMBRO DE 2025"
    r, _ = ato(guarda, no_dou((nome + " (*)", MINISTERIO, "20/11/2025"), (nome, MINISTERIO, "14/11/2025")), "portaria", "MTE", 9665, 2025)
    assert [i["data"] for i in r["itens"]] == ["2025-11-14"]
    r, rede = ato(guarda, b"", "portaria", "MTE", 9666, None)
    assert r["situacao"] == "insuficiente" and "só procura com o ano" in r["procurado"] and rede.pedidos == []


def test_instrucao_da_receita_que_o_lexml_nao_tem_e_procurada_no_diario_oficial(guarda):
    f, consulta = atos.FONTES["ato"], {"especie": "instrucao normativa", "orgao": "RFB", "numero": 9110, "ano": 2025}
    dou = no_dou(("INSTRUÇÃO NORMATIVA RFB Nº 9.110, DE 17 DE OUTUBRO DE 2025", "Ministério da Fazenda/Secretaria Especial da Receita Federal do Brasil", "19/10/2025"))
    r = f.consultar(RedeFalsa({"lexml": "urn não encontrada", "in.gov.br": dou}), guarda, f.validar(consulta))
    assert r["situacao"] == "encontrado" and r["fonte"]["nome"] == "Diário Oficial da União"
    urn = "urn:lex:br:ministerio.fazenda;secretaria.receita.federal.brasil:instrucao.normativa:2025-10-17;9111"
    rede = RedeFalsa({"lexml": lexml("Instrução Normativa RFB nº 9.111, de 17/10/2025", "17/10/2025", urn)})
    r = f.consultar(rede, guarda, f.validar(consulta | {"numero": 9111}))
    assert r["situacao"] == "encontrado" and "LexML" in r["fonte"]["nome"] and len(rede.pedidos) == 1


def test_ms_e_o_ministerio_nas_portarias_e_o_estado_nas_leis(guarda):
    r, _ = ato(guarda, no_dou(("PORTARIA GM/MS Nº 9.905, DE 13 DE JULHO DE 2025", "Ministério da Saúde/Gabinete do Ministro", "14/07/2025")), "portaria", "MS", 9905, 2025)
    assert r["situacao"] == "encontrado" and r["procurado"].startswith("Portaria MS 9.905")


# ------------------------------------------------------------------ na conferência
def conferida(texto: str, processos: bool = True, **respostas):
    pedidos = []

    def consultar(fonte: str, consulta: dict) -> dict:
        pedidos.append((fonte, consulta))
        situacao, itens = respostas[fonte]
        return {"situacao": situacao, "itens": itens, "procurado": "o que foi procurado", "fonte": {"nome": "Fonte de teste", "link": "https://fonte.teste/"}, "consultado_em": "2026-12-28"}
    c, = reconhecer(Leitura("texto", [Trecho(texto)]))
    conferir([c], consultar if respostas else None, processos=processos)
    return c, [o["codigo"] for o in c.observacoes], pedidos


def do_hc(**mais) -> dict:
    return {"classe": "HC", "incidente": "", "numero": 900001, "orgao": "Segunda Turma", "relator": "BELTRANA INVENTADA", "julgado_em": "2025-12-16", "publicado_em": "", "uf": "SP", "ementa": EMENTA,
            "link": "https://jurisprudencia.stf.jus.br/"} | mais


HC = "STF, HC 900.001/SP, Rel. Min. Beltrana Inventada, Segunda Turma, julgado em 16/12/2025"


def test_julgado_do_stf_confere_ou_mostra_o_que_diverge():
    c, codigos, pedidos = conferida(HC, acordao_stf=("encontrado", [do_hc()]))
    assert c.situacao == "confere" and pedidos == [("acordao_stf", {"classe": "HC", "numero": 900001, "julgado_em": "2025-12-16", "publicado_em": ""})]
    assert conferida(HC, acordao_stf=("encontrado", [do_hc(relator="SICRANO OUTRO")]))[1] == ["relator_diverge"]
    assert conferida(HC, acordao_stf=("nao_encontrado", []))[0].situacao == "nao_encontrada"
    assert conferida(HC.replace("Segunda Turma", "Plenário"), acordao_stf=("encontrado", [do_hc(orgao="Tribunal Pleno")]))[0].situacao == "confere"
    assert conferida(HC.replace("Segunda Turma", "Plenário"), acordao_stf=("encontrado", [do_hc()]))[1] == ["orgao_diverge"]
    assert conferida(HC)[1] == ["sem_internet"]


def test_numero_de_julgado_do_stf_so_sai_com_a_opcao_marcada():
    """O habeas corpus pode ser o do próprio cliente. A ação de controle concentrado e o paradigma de tema são públicos."""
    c, codigos, pedidos = conferida(HC, processos=False, acordao_stf=("encontrado", [do_hc()]))
    assert (c.situacao, codigos, pedidos) == ("nao_conferida", ["processo_nao_procurado"], [])
    for texto, classe, n in (("ADI 9.766, STF", "ADI", 9766), ("RE 574.706, STF", "RE", 574706)):
        pedidos = conferida(texto, processos=False, acordao_stf=("encontrado", [do_hc(classe=classe, numero=n)]), precedente=("insuficiente", []))[2]
        assert pedidos[0][0] == "acordao_stf", texto


def test_incidente_citado_tem_de_estar_na_fonte():
    texto = "ED no HC 900.001, STF"
    assert conferida(texto, acordao_stf=("encontrado", [do_hc(), do_hc(incidente="ED-AgR", classe="HC ED-AgR")]))[0].situacao == "confere"
    c, codigos, _ = conferida(texto, acordao_stf=("encontrado", [do_hc()]))
    assert (c.situacao, codigos) == ("nao_conferida", ["so_o_principal"])


def test_paradigma_de_tema_continua_dizendo_o_tema():
    recurso = do_hc(classe="RE", numero=574706, uf="PR", orgao="Tribunal Pleno")
    c, codigos, _ = conferida("RE 574.706/PR: “O ICMS não compõe a base de cálculo para a incidência do PIS e da Cofins.”", acordao_stf=("encontrado", [recurso]), precedente=("insuficiente", []))
    assert c.situacao == "confere" and "Tema 69" in c.oficial["nota"], codigos


ATO = {"nome": "Resolução CNJ 9.001/2025", "data": "2025-12-18", "ementa": "Dispõe sobre o exemplo.", "situacao": "Vigente", "link": "https://atos.cnj.jus.br/atos/detalhar/77"}


def test_ato_citado():
    texto = "Resolução CNJ nº 9.001/2025"
    c, codigos, pedidos = conferida(texto, ato=("encontrado", [ATO]))
    assert c.situacao == "confere" and c.oficial["ementa"] == ATO["ementa"] and pedidos == [("ato", {"especie": "resolucao", "orgao": "CNJ", "numero": 9001, "ano": 2025})]
    assert conferida(texto, ato=("encontrado", [ATO | {"situacao": "Revogado"}]))[1] == ["revogado"]
    assert conferida(f"art. 2º da {texto}", ato=("encontrado", [ATO]))[1] == ["so_o_ato"]
    assert conferida(texto, ato=("encontrado", [ATO, ATO]))[1] == ["varios_atos"]
    assert conferida(texto, ato=("nao_encontrado", []))[0].situacao == "nao_encontrada"
    assert conferida(texto)[1] == ["sem_internet"]


def test_lei_estadual_citada_precisa_do_estado():
    assert conferida("Lei nº 99.001/2025 do Estado de São Paulo", ato=("encontrado", [ATO]))[2] == [("ato", {"especie": "lei", "orgao": "SP", "numero": 99001, "ano": 2025})]
    assert conferida("Lei nº 9.001/2025 do Distrito Federal", ato=("encontrado", [ATO]))[2][0][1]["orgao"] == "DF"
    assert conferida("Lei Estadual 99.001/2025", ato=("encontrado", [ATO]))[1:] == (["estado_nao_indicado"], [])
    assert conferida("Provimento nº 615/2025 da OAB", ato=("encontrado", [ATO]))[1:] == (["sem_fonte"], [])


@pytest.mark.parametrize("texto, especie, orgao, n", [
    ("Portaria GM/MS nº 9.905, de 13 de julho de 2025", "portaria", "MS", 9905), ("Portaria nº 9.665/2025 do MTE", "portaria", "MTE", 9665), ("RDC nº 986/2025", "resolucao", "ANVISA", 986),
    ("RDC nº 986/2025 da ANVISA", "resolucao", "ANVISA", 986), ("Resolução ANVISA RDC nº 986/2025", "resolucao", "ANVISA", 986), ("RN nº 965/2025 da ANS", "resolucao normativa", "ANS", 965),
    ("Resolução da Diretoria Colegiada - RDC nº 986, de 5 de maio de 2025", "resolucao", "ANVISA", 986)])
def test_ato_de_ministerio_ou_agencia_citado(texto, especie, orgao, n):
    c, codigos, pedidos = conferida(texto, ato=("encontrado", [ATO | {"situacao": "", "nota": "Ele não diz se o ato foi revogado."}]))
    assert pedidos == [("ato", {"especie": especie, "orgao": orgao, "numero": n, "ano": 2025})] and c.situacao == "confere" and "revogado" in c.oficial["nota"]


def test_fontes_novas_estao_na_lista_e_so_abrem_o_necessario():
    fontes, enderecos = servico.todas_as_fontes()
    assert {"acordao_stf", "ato", "processo"} <= set(fontes) and set(fontes["ato"].sites()) <= set(enderecos)
    assert Path(pesquisas.__file__).is_file() and all(r.pausa_s >= 1 for r in enderecos.values())
