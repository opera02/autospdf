"""As fontes das consultas (VER-01): STJ em dados abertos, tribunais por número de processo, e o que o leitor do texto oficial das leis tira
de cada norma. Nada sai para a internet: a rede é de mentira, mas confere cada endereço com a lista verdadeira. Processos, leis, nomes e
decisões são inventados."""
from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import re
import zipfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs

import pytest

import autospdf
from autospdf import cabecalhos
from autospdf.consultas import leis, stj, tribunais
from autospdf.consultas.guarda import Guarda
from autospdf.consultas.rede import ErroConsulta, Rede, Resposta
from autospdf.verificacao import tabelas
from consultas_simuladas import PROCESSOS, Internet, Pronta, oficiais

DADOS = Path(__file__).parent / "dados" / "verificacao" / "fontes"
PR, SP, EPROC, DF, MG = ("0001234-22.2025.8.16.0001", "1009999-14.2024.8.26.0100", "4000777-97.2026.8.26.0100", "0700777-64.2026.8.07.0000", "0800123-22.2023.8.13.0001")
ler = lambda nome: (DADOS / nome).read_bytes()  # noqa: E731


def test_o_dia_e_o_de_brasilia():
    """O contêiner anda em UTC: das 21h à meia-noite, “consultado em” sairia com a data de amanhã, e a data de amanhã não seria futura."""
    assert cabecalhos.hoje(dt.datetime(2026, 12, 28, 2, 51, tzinfo=dt.timezone.utc)) == dt.date(2026, 12, 27)
    assert cabecalhos.hoje(dt.datetime(2026, 12, 28, 3, 0, tzinfo=dt.timezone.utc)) == dt.date(2026, 12, 28)
    pacote = Path(autospdf.__file__).parent
    assert [p.name for p in pacote.rglob("*.py") if "date.today(" in p.read_text("utf-8")] == []
    # As datas que o núcleo escreve sem dizer o fuso (“Criado em”, nas propriedades do PDF) saem no do contêiner dele.
    compose = (Path(__file__).resolve().parents[2] / "compose.yaml").read_text("utf-8")
    assert re.search(r"\n  nucleo:\n(?:    .*\n|\n)*?    environment:\n      TZ: America/Sao_Paulo\b", compose)


class RedeFalsa:
    """Mesma assinatura de `Rede`; responde pelo primeiro pedaço de endereço que casar."""

    def __init__(self, respostas: dict) -> None:
        self.respostas, self.pedidos, self.lista = respostas, [], Rede(stj.ENDERECOS | tribunais.ENDERECOS | leis.ENDERECOS)

    def sessao(self):
        return self

    def pedir(self, metodo, url, *, formulario=None, json=None, aceita="*/*", maximo=5 * 1024 * 1024, faixa=None, codificacao="utf-8",
              aceitar=(200,), autorizacao="", chave=""):
        self.lista._conferir(metodo, url)
        self.pedidos.append({"metodo": metodo, "url": url, "formulario": formulario, "json": json, "faixa": faixa, "autorizacao": autorizacao})
        r = next((v for k, v in self.respostas.items() if k in f"{metodo} {url}"), None)
        if r is None:
            raise ErroConsulta("indisponivel", "a fonte não respondeu")
        if isinstance(r, Exception):
            raise r
        if faixa:
            parte = r[faixa[0]:faixa[1] + 1]
            assert len(parte) <= maximo
            return Resposta(206, "", parte, {"content-range": f"bytes {faixa[0]}-{faixa[0] + len(parte) - 1}/{len(r)}"})
        assert len(r) <= maximo
        return Resposta(200, "", r, {})


@pytest.fixture
def guarda():
    g = Guarda(None)
    yield g
    g.fechar()


@pytest.fixture(autouse=True)
def sem_chave(monkeypatch):
    monkeypatch.delenv("AUTOSPDF_DATAJUD_CHAVE", raising=False)


def consultar(fonte, rede, guarda, **consulta):
    f = (stj.FONTES | tribunais.FONTES | leis.FONTES)[fonte]
    return f.consultar(rede, guarda, f.validar(consulta))


def acordao(rede, guarda, classe="REsp", numero=9000001, orgao="Terceira Turma", **datas):
    return consultar("acordao_stj", rede, guarda, classe=classe, numero=numero, orgao=orgao, **datas)


def espelho(numero, classe="REsp", dia="20151231", **mais):
    return {"numeroProcesso": str(numero), "numeroRegistro": "201500000019", "siglaClasse": classe, "nomeOrgaoJulgador": "TERCEIRA TURMA",
            "ministroRelator": "FULANA INVENTADA", "dataPublicacao": f"DJE        DATA:{dia[6:]}/{dia[4:6]}/{dia[:4]}", "dataDecisao": dia,
            "ementa": "EMENTA.", "acordaosSimilares": []} | mais


def lista(*espelhos) -> bytes:
    return json.dumps(espelhos, ensure_ascii=False).encode()


def meses(**arquivos) -> dict:
    """O conjunto da Terceira Turma; mês sem conteúdo dado é uma lista vazia."""
    return {f"{k[1:]}.json": v for k, v in arquivos.items()} | {"espelhos-de-acordaos-": ler("stj-conjunto.html"), ".json": b"[]"}


def zipado(membros: dict, metodo=zipfile.ZIP_DEFLATED) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", metodo) as z:
        for nome, dados in membros.items():
            z.writestr(nome, dados)
    return b.getvalue()


def baixados(rede) -> list[str]:
    return [p["url"].rpartition("/")[2] for p in rede.pedidos if "/download/" in p["url"]]


# ------------------------------------------------------------------ temas do STJ
def test_tema_encontrado_traz_situacao_questao_tese_orgao_e_datas(guarda):
    r = consultar("tema_stj", RedeFalsa({"temas.csv": ler("temas.csv")}), guarda, numero=901)
    assert r["situacao"] == "encontrado" and len(r["itens"]) == 1
    link = r["itens"][0].pop("link")
    assert r["itens"][0] == {"numero": 901, "tribunal": "STJ", "situacao": "Trânsito em Julgado", "questao": "Definir se o exemplo, com vírgula, vale.",
                             "tese": "1) O exemplo vale. 2) E a segunda linha também.", "orgao": "Segunda Seção", "afetado_em": "2020-01-10",
                             "julgado_em": "2021-02-03"}
    assert link.startswith("https://processo.stj.jus.br/") and r["fonte"]["nome"] and r["consultado_em"] == cabecalhos.hoje().isoformat()


def test_tema_de_relevancia_vem_sem_tipo_e_e_reconhecido(guarda):
    r = consultar("tema_stj", RedeFalsa({"temas.csv": ler("temas.csv")}), guarda, numero=903)
    assert r["itens"][0]["situacao"] == "Relevância reconhecida" and r["itens"][0]["tese"] == ""


def test_numero_de_controversia_nao_e_tema_e_a_resposta_diz_ate_onde_a_lista_vai(guarda):
    r = consultar("tema_stj", RedeFalsa({"temas.csv": ler("temas.csv")}), guarda, numero=902)
    assert r["situacao"] == "nao_encontrado" and r["itens"] == [] and "903" in r["procurado"]


def test_lista_de_temas_e_baixada_uma_vez_e_renovada_depois_de_sete_dias(guarda):
    rede = RedeFalsa({"temas.csv": ler("temas.csv")})
    for n in (901, 902, 903):
        consultar("tema_stj", rede, guarda, numero=n)
    assert len(rede.pedidos) == 1
    with guarda.conexao() as c:
        c.execute("UPDATE stj_temas SET copia_de = ?", ((cabecalhos.hoje() - dt.timedelta(days=7)).isoformat(),))
    consultar("tema_stj", rede, guarda, numero=901)
    assert len(rede.pedidos) == 2


def test_copia_vencida_responde_com_a_data_dela_quando_o_portal_nao_responde(guarda):
    consultar("tema_stj", RedeFalsa({"temas.csv": ler("temas.csv")}), guarda, numero=901)
    antiga = (cabecalhos.hoje() - dt.timedelta(days=30)).isoformat()
    with guarda.conexao() as c:
        c.execute("UPDATE stj_temas SET copia_de = ?", (antiga,))
    r = consultar("tema_stj", RedeFalsa({}), guarda, numero=901)
    assert r["situacao"] == "encontrado" and r["consultado_em"] == antiga


def test_sem_copia_e_sem_portal_o_erro_sobe(guarda):
    with pytest.raises(ErroConsulta) as e:
        consultar("tema_stj", RedeFalsa({}), guarda, numero=901)
    assert e.value.codigo == "indisponivel"


def test_depois_de_uma_falha_a_copia_responde_na_hora_por_uma_hora():
    agora = [1_000_000.0]
    guarda, parada = Guarda(None, relogio=lambda: agora[0]), RedeFalsa({})
    consultar("tema_stj", RedeFalsa({"temas.csv": ler("temas.csv")}), guarda, numero=901)
    with guarda.conexao() as c:
        c.execute("UPDATE stj_temas SET copia_de = ?", ((cabecalhos.hoje() - dt.timedelta(days=30)).isoformat(),))
    for n in (901, 902, 903):
        consultar("tema_stj", parada, guarda, numero=n)
    assert len(parada.pedidos) == 1
    agora[0] += 3601
    consultar("tema_stj", parada, guarda, numero=901)
    assert len(parada.pedidos) == 2


def test_quem_esperava_a_vez_nao_repete_o_pedido_que_acabou_de_falhar(guarda, monkeypatch):
    consultar("tema_stj", RedeFalsa({"temas.csv": ler("temas.csv")}), guarda, numero=901)
    with guarda.conexao() as c:
        c.execute("UPDATE stj_temas SET copia_de = ?", ((cabecalhos.hoje() - dt.timedelta(days=30)).isoformat(),))
    original = stj._um_por_vez

    @contextmanager
    def depois_de_outro(nome):
        monkeypatch.setattr(stj, "_um_por_vez", original)
        consultar("tema_stj", RedeFalsa({}), guarda, numero=901)        # outro fio tentou e falhou enquanto este esperava
        with original(nome):
            yield

    monkeypatch.setattr(stj, "_um_por_vez", depois_de_outro)
    rede = RedeFalsa({})
    assert consultar("tema_stj", rede, guarda, numero=901)["situacao"] == "encontrado" and rede.pedidos == []


@pytest.mark.parametrize("dados", [b"", b"<html>manuten\xc3\xa7\xc3\xa3o</html>", b"numero;tese\n1;x\n", b"\xff\xfe\x00", ler("temas.csv").splitlines()[0]])
def test_lista_de_temas_em_outro_formato_e_erro_e_nao_apaga_nada(guarda, dados):
    with pytest.raises(ErroConsulta) as e:
        consultar("tema_stj", RedeFalsa({"temas.csv": dados}), guarda, numero=901)
    assert e.value.codigo == "formato"


# ------------------------------------------------------------------ acórdãos do STJ
def test_acordao_com_orgao_e_data_baixa_so_o_arquivo_do_mes(guarda):
    rede = RedeFalsa(meses(_20230331=ler("stj-mes.json")))
    r = acordao(rede, guarda, orgao="3ª Turma", julgado_em="2023-03-27")
    assert r["situacao"] == "encontrado" and baixados(rede) == ["20230331.json"] and r["procurado"].endswith("arquivos encerrados em 31/03/2023.")
    assert r["itens"] == [{"classe": "REsp", "numero": 9000001, "registro": "202300000019", "orgao": "TERCEIRA TURMA", "relator": "FULANA INVENTADA",
                           "julgado_em": "2023-03-27", "publicado_em": "2023-03-29", "uf": "",
                           "ementa": "RECURSO ESPECIAL. EXEMPLO DE EMENTA. 1. Tese inventada para teste.",
                           "link": "https://processo.stj.jus.br/processo/pesquisa/?num_registro=202300000019"}]


def test_o_que_ja_foi_lido_responde_sem_sair_de_novo_e_sem_orgao(guarda):
    acordao(RedeFalsa(meses(_20230331=ler("stj-mes.json"))), guarda, julgado_em="2023-03-27")
    parada = RedeFalsa({})
    assert acordao(parada, guarda, orgao="")["situacao"] == "encontrado" and parada.pedidos == []


def test_publicado_depois_e_achado_num_dos_dois_meses_seguintes(guarda):
    rede = RedeFalsa(meses(_20230531=lista(espelho(9000009, dia="20230330", dataPublicacao="DJE        DATA:15/05/2023"))))
    assert acordao(rede, guarda, numero=9000009, julgado_em="2023-03-30")["situacao"] == "encontrado"
    assert baixados(rede) == ["20230331.json", "20230430.json", "20230531.json"]


def test_data_de_publicacao_vale_mais_que_a_de_julgamento_para_escolher_o_arquivo(guarda):
    rede = RedeFalsa(meses(_20230331=ler("stj-mes.json")))
    acordao(rede, guarda, julgado_em="2022-05-20", publicado_em="2023-03-29")
    assert baixados(rede) == ["20230331.json"]


def test_nao_achado_diz_onde_procurou_e_nao_baixa_de_novo(guarda):
    rede = RedeFalsa(meses())
    r = acordao(rede, guarda, numero=5, julgado_em="2023-03-27")
    assert r["situacao"] == "nao_encontrado" and "31/03/2023, 30/04/2023, 31/05/2023" in r["procurado"] and "não publica" in r["procurado"]
    feitos = len(rede.pedidos)
    acordao(rede, guarda, numero=6, julgado_em="2023-03-27")
    assert len(rede.pedidos) == feitos


@pytest.mark.parametrize("falta, dados", [("órgão julgador", {"orgao": "", "julgado_em": "2023-03-27"}), ("data", {}),
                                          ("órgão julgador", {"orgao": "Turma", "julgado_em": "2023-03-27"})])
def test_sem_orgao_ou_sem_data_e_insuficiente_e_nada_e_baixado(guarda, falta, dados):
    rede = RedeFalsa({})
    r = acordao(rede, guarda, **dados)
    assert r["situacao"] == "insuficiente" and falta in r["procurado"] and rede.pedidos == []


def test_mes_que_o_stj_ainda_nao_publicou_e_insuficiente(guarda):
    r = acordao(RedeFalsa(meses()), guarda, numero=5, julgado_em="2023-06-20")
    assert r["situacao"] == "insuficiente" and "ainda não publicou" in r["procurado"]


def test_similares_entram_no_indice_sem_relator_nem_ementa(guarda):
    rede = RedeFalsa(meses(_20230331=ler("stj-mes.json")))
    i = acordao(rede, guarda, classe="AgInt no AREsp", numero=9000003, publicado_em="2023-03-23")["itens"][0]
    assert (i["classe"], i["registro"], i["uf"], i["julgado_em"], i["publicado_em"]) == ("AgInt no AREsp", "202200000035", "PR", "2023-03-20", "2023-03-23")
    assert i["relator"] == i["orgao"] == i["ementa"] == ""
    assert acordao(rede, guarda, classe="EDcl no AgInt no AREsp", numero=9000004, orgao="")["situacao"] == "encontrado"


def test_espelho_completa_o_similar_e_o_similar_nao_apaga_o_espelho(guarda):
    similar = "REsp 9000008 SP 2015/0000001-9 Decisão:31/12/2015\nDJE        DATA:31/12/2015"
    rede = RedeFalsa(meses(_20230331=lista(espelho(7, acordaosSimilares=[similar]), espelho(9000008), espelho(8, acordaosSimilares=[similar]))))
    i, = acordao(rede, guarda, numero=9000008, publicado_em="2023-03-01")["itens"]
    assert i["relator"] == "FULANA INVENTADA" and i["ementa"] == "EMENTA." and i["uf"] == "SP"


def test_classe_so_com_o_recurso_aceita_o_agravo_interno_dele(guarda):
    rede = RedeFalsa(meses(_20230331=ler("stj-mes.json")))
    assert acordao(rede, guarda, numero=9000002, julgado_em="2023-03-20")["itens"][0]["classe"] == "EDcl no AgInt no REsp"


def test_outro_acordao_do_mesmo_processo_nao_confirma_a_citacao_e_e_mencionado(guarda):
    rede = RedeFalsa(meses(_20230331=ler("stj-mes.json")))
    r = acordao(rede, guarda, classe="AgInt no REsp", julgado_em="2023-03-27")
    assert r["situacao"] == "nao_encontrado" and r["itens"] == [] and "REsp, julgado em 27/03/2023" in r["procurado"]


def test_data_citada_que_diverge_ainda_devolve_o_acordao_para_comparar(guarda):
    rede = RedeFalsa(meses(_20230331=ler("stj-mes.json")))
    r = acordao(rede, guarda, julgado_em="2023-03-02")
    assert r["situacao"] == "encontrado" and r["itens"][0]["julgado_em"] == "2023-03-27"


def test_recurso_especial_e_agravo_em_recurso_especial_de_mesmo_numero_nao_se_confundem(guarda):
    rede = RedeFalsa(meses(_20230331=ler("stj-mes.json")))
    assert acordao(rede, guarda, classe="AREsp", numero=9000001, julgado_em="2023-03-27")["situacao"] == "nao_encontrado"


def test_periodo_antigo_sai_do_zip_lendo_so_o_membro_necessario(guarda):
    outro = lista(*(espelho(n, ementa=str(n) * 500) for n in range(1, 3000)))
    z = zipado({"20220508.json": lista(espelho(3, dia="20220503")), "20051231.json": outro, "20151231.json": lista(espelho(4)), "20201231.json": b"[]"})
    rede = RedeFalsa({".zip": z} | meses())
    assert acordao(rede, guarda, numero=4, julgado_em="2015-12-31")["situacao"] == "encontrado"
    pedido = rede.pedidos[-1]["faixa"]
    assert baixados(rede) == ["20220508.zip"] * 3 and pedido[1] - pedido[0] < 6000
    r = acordao(rede, guarda, numero=5, julgado_em="2015-10-01")
    assert r["situacao"] == "nao_encontrado" and "31/12/2015, 31/12/2020" in r["procurado"]


def test_fim_do_zip_continua_no_primeiro_mes(guarda):
    rede = RedeFalsa({".zip": zipado({"20220508.json": b"[]"})} | meses(_20220531=lista(espelho(6, dia="20220503"))))
    assert acordao(rede, guarda, numero=6, julgado_em="2022-05-03")["situacao"] == "encontrado"


def test_zip_trocado_no_portal_nao_e_lido_com_as_posicoes_velhas(guarda):
    antigo, novo = zipado({"20151231.json": b"[]", "20201231.json": b"[]"}), zipado({"20151231.json": b"[]", "20201231.json": lista(espelho(4, dia="20180101"))})
    acordao(RedeFalsa({".zip": antigo} | meses()), guarda, numero=4, julgado_em="2015-01-01")
    with guarda.conexao() as c:
        c.execute("DELETE FROM stj_arquivos")
    rede = RedeFalsa({".zip": novo} | meses())
    with pytest.raises(ErroConsulta):
        acordao(rede, guarda, numero=4, julgado_em="2018-01-01")
    assert acordao(rede, guarda, numero=4, julgado_em="2018-01-01")["situacao"] == "encontrado"


def _estragar(z: bytes) -> bytes:
    i = z.find(b"20151231.json") + 13 + 5
    return z[:i] + bytes([z[i] ^ 0xFF]) + z[i + 1:]


def _outra_soma(z: bytes) -> bytes:
    i = z.find(b"PK\x01\x02") + 16
    return z[:i] + b"\0\0\0\0" + z[i + 4:]


@pytest.mark.parametrize("z", [b"PK", b"x" * 70_000, zipado({"leia.txt": b"x"}), zipado({"20151231.json": b"[]"}, zipfile.ZIP_STORED),
                               _estragar(zipado({"20151231.json": lista(espelho(4))})),
                               _outra_soma(zipado({"20151231.json": lista(espelho(4))}))])
def test_zip_estragado_e_erro_de_formato(guarda, z):
    with pytest.raises(ErroConsulta) as e:
        acordao(RedeFalsa({".zip": z} | meses()), guarda, numero=4, julgado_em="2015-12-31")
    assert e.value.codigo == "formato"


def test_membro_que_abre_maior_do_que_diz_para_no_limite(guarda, monkeypatch):
    monkeypatch.setattr(stj, "MAX_ABERTO", 1000)
    with pytest.raises(ErroConsulta) as e:
        acordao(RedeFalsa({".zip": zipado({"20151231.json": b" " * 5_000_000})} | meses()), guarda, numero=4, julgado_em="2015-12-31")
    assert e.value.codigo == "formato"


@pytest.mark.parametrize("dados", [b"", b"<html></html>", b'{"erro": 1}', lista(espelho(1), espelho(2))[:-30], lista({"processo": "1", "classe": "REsp"}),
                                   b"[" + b'{"a":' * 50_000, b"[1, 2]"])
def test_arquivo_do_mes_estragado_e_erro_e_nao_conta_como_lido(guarda, dados):
    with pytest.raises(ErroConsulta) as e:
        acordao(RedeFalsa(meses(_20230331=dados)), guarda, julgado_em="2023-03-27")
    assert e.value.codigo == "formato"
    rede = RedeFalsa(meses(_20230331=ler("stj-mes.json")))
    assert acordao(rede, guarda, julgado_em="2023-03-27")["situacao"] == "encontrado" and baixados(rede) == ["20230331.json"]


def test_pagina_do_conjunto_sem_arquivos_e_erro_de_formato(guarda):
    with pytest.raises(ErroConsulta) as e:
        acordao(RedeFalsa({"espelhos-de-acordaos-": b"<html>em manuten</html>"}), guarda, julgado_em="2023-03-27")
    assert e.value.codigo == "formato"


def test_ementa_longa_termina_em_reticencias(guarda):
    rede = RedeFalsa(meses(_20230331=lista(espelho(1, dia="20230301", ementa="palavra " * 1000))))
    ementa = acordao(rede, guarda, numero=1, julgado_em="2023-03-01")["itens"][0]["ementa"]
    assert len(ementa) <= 3000 and ementa.endswith("…")


@pytest.mark.parametrize("texto, chave", [("3ª Turma", "terceira-turma"), ("TERCEIRA TURMA", "terceira-turma"), ("T3", "terceira-turma"), ("1a. Seção", "primeira-secao"),
                                          ("S2", "segunda-secao"), ("5ª T.", "quinta-turma"), ("Corte Especial", "corte-especial"), ("CE", "corte-especial"),
                                          ("Segunda Turma do STJ", "segunda-turma"), ("4ª Seção", ""), ("Turma", ""), ("17ª Câmara Cível", ""), ("13ª Turma", "")])
def test_orgao_escrito_de_varios_jeitos(texto, chave):
    assert stj.reconhecer_orgao(texto) == chave


@pytest.mark.parametrize("consulta", [
    {"classe": "REsp"}, {"classe": "REsp", "numero": "1"}, {"classe": "REsp", "numero": True}, {"classe": "REsp", "numero": 0}, {"classe": "", "numero": 1},
    {"classe": "REsp; DROP", "numero": 1}, {"classe": "no", "numero": 1}, {"classe": "REsp", "numero": 1, "uf": "sp"}, {"classe": "REsp", "numero": 1, "extra": ""},
    {"classe": "REsp", "numero": 1, "julgado_em": "27/03/2023"}, {"classe": "REsp", "numero": 1, "julgado_em": "2023-02-30"},
    {"classe": "REsp", "numero": 1, "orgao": "x" * 81}, {"classe": ["REsp"], "numero": 1}])
def test_consulta_de_acordao_malfeita_nao_sai(consulta):
    with pytest.raises(ErroConsulta) as e:
        stj.FONTES["acordao_stj"].validar(consulta)
    assert e.value.codigo == "pedido_invalido"


# ------------------------------------------------------------------ tribunais
NADA_NO_DJEN = {"comunicacao?": b'{"status":"success","message":"Sucesso","count":0,"items":[]}'}
CAMPOS = {"numero", "tribunal", "classe", "orgao", "relator", "julgado_em", "publicado_em", "ementa", "grau", "link"}
FICTICIOS = re.compile("Autora Fict|Advogado Fict|Inventado$", re.I)


def test_tjdft_devolve_o_acordao_e_nao_a_decisao_com_nome_de_parte(guarda):
    rede = RedeFalsa({"POST https://jurisdf": ler("tjdft.json")})
    r = consultar("processo", rede, guarda, numero=DF)
    a, b = r["itens"]
    assert {k: a[k] for k in CAMPOS - {"link"}} == {
        "numero": DF, "tribunal": "TJDFT", "classe": "AGRAVO DE INSTRUMENTO", "orgao": "9ª TURMA CÍVEL", "relator": "BELTRANO FICTÍCIO", "julgado_em": "2026-11-25",
        "publicado_em": "2026-12-18", "ementa": "AGRAVO DE INSTRUMENTO. EXEMPLO DE EMENTA. RECURSO DESPROVIDO.", "grau": "2º grau"}
    assert b["ementa"] == "" and "Autora" not in json.dumps(r, ensure_ascii=False)
    assert rede.pedidos[0]["json"]["termosAcessorios"] == [{"campo": "processo", "valor": DF}] and len(rede.pedidos) == 1


def test_segredo_de_justica_sai_sem_ementa_e_sem_orgao(guarda):
    d = json.loads(ler("tjdft.json"))
    d["registros"][0]["segredoJustica"] = True
    i = consultar("processo", RedeFalsa({"jurisdf": json.dumps(d).encode()}), guarda, numero=DF)["itens"][0]
    assert i["ementa"] == i["orgao"] == "" and i["julgado_em"] == "2026-11-25"


def test_tjpr_le_o_resultado_apesar_da_codificacao_declarada_errada(guarda):
    rede = RedeFalsa({"POST https://portal.tjpr": ler("tjpr.html"), "GET https://portal.tjpr": b"<html></html>"})
    i, = consultar("processo", rede, guarda, numero=PR)["itens"]
    assert (i["relator"], i["orgao"], i["julgado_em"]) == ("Beltrana Fictícia de Souza", "99ª Câmara Cível", "2025-12-16")
    assert i["ementa"] == "APELAÇÃO CÍVEL. EXEMPLO DE EMENTA. RECURSO DESPROVIDO..." and [p["metodo"] for p in rede.pedidos] == ["GET", "POST"]


def test_tjpr_em_segredo_sai_sem_ementa_e_sem_orgao(guarda):
    pagina = ler("tjpr.html").replace("APELAÇÃO CÍVEL. EXEMPLO".encode(), "Documento em segredo de justiça".encode())
    i, = consultar("processo", RedeFalsa({"portal.tjpr": pagina}), guarda, numero=PR)["itens"]
    assert i["ementa"] == i["orgao"] == ""


def test_tjpr_sem_resultado_segue_para_o_djen(guarda):
    rede = RedeFalsa({"portal.tjpr": "<html><body>0 registro(s) encontrado(s)</body></html>".encode()} | NADA_NO_DJEN)
    r = consultar("processo", rede, guarda, numero=PR)
    assert r["situacao"] == "nao_encontrado" and "TJPR" in r["procurado"] and "DJEN" in r["procurado"]


def test_tjsp_junta_eproc_e_sentencas_sem_nome_de_parte(guarda):
    vazio = b"<html><body>N\xc3\xa3o foi encontrado nenhum resultado correspondente.</body></html>"
    eproc = ler("eproc.html").decode().encode("iso-8859-1")
    a, = consultar("processo", RedeFalsa({"eproc1g": eproc, "cjpg": vazio}), guarda, numero=EPROC)["itens"]
    assert (a["classe"], a["orgao"], a["relator"], a["julgado_em"], a["publicado_em"], a["grau"]) == (
        "Apelação", "99ª Câmara de Direito Privado", "FULANO INVENTADO DE TAL", "2026-12-18", "2026-12-19", "2º grau")
    assert a["ementa"] == "Voto nº 1 APELAÇÃO CÍVEL. EXEMPLO DE EMENTA. RECURSO DESPROVIDO."
    sem = b'<html><body><input id="hdnTotalResultado" value="0"></body></html>'
    r = consultar("processo", RedeFalsa({"eproc1g": sem, "cjpg": ler("cjpg.html")}), guarda, numero=SP)
    b, = r["itens"]
    assert (b["classe"], b["orgao"], b["grau"], b["relator"], b["ementa"]) == (
        "Procedimento Comum Cível", "Foro de Cidade Exemplo - 9ª Vara Cível", "1º grau", "", "")
    assert not FICTICIOS.search(json.dumps(r, ensure_ascii=False))


def test_do_djen_so_saem_tribunal_classe_orgao_e_datas(guarda):
    rede = RedeFalsa({"comunicacao?": ler("djen.json")})
    r = consultar("processo", rede, guarda, numero=MG)
    assert [(i["tribunal"], i["classe"], i["orgao"], i["comunicado_em"]) for i in r["itens"]] == [
        ("TJMG", "APELAÇÃO CÍVEL", "99ª Câmara Cível", "2026-11-26"), ("TJMG", "APELAÇÃO CÍVEL", "9ª Vara Cível", "2025-02-03")]
    assert all(set(i) == CAMPOS | {"comunicado_em"} and i["publicado_em"] == i["relator"] == i["ementa"] == "" for i in r["itens"])
    assert "Fict" not in json.dumps(r, ensure_ascii=False) and "exemplo.invalid" not in json.dumps(r)
    assert f"numeroProcesso={re.sub('[^0-9]', '', MG)}&" in rede.pedidos[0]["url"]


def test_tribunal_mudo_nao_vira_nao_encontrado(guarda):
    bloqueado = ErroConsulta("bloqueado", "a fonte recusou a consulta deste servidor")
    with pytest.raises(ErroConsulta) as e:
        consultar("processo", RedeFalsa({"portal.tjpr": bloqueado} | NADA_NO_DJEN), guarda, numero=PR)
    assert e.value.codigo == "bloqueado"


def test_tribunal_mudo_com_achado_no_djen_responde_e_avisa(guarda):
    djen = ler("djen.json").replace(re.sub(r"\D", "", MG).encode(), re.sub(r"\D", "", PR).encode())
    r = consultar("processo", RedeFalsa({"comunicacao?": djen}), guarda, numero=PR)
    assert r["situacao"] == "encontrado" and "Sem resposta completa" in r["procurado"] and "TJPR" in r["procurado"]


@pytest.mark.parametrize("numero, host, corpo", [
    (DF, "jurisdf", b"{}"), (DF, "jurisdf", b"<html>"), (DF, "jurisdf", b'{"hits": {"value": 3}, "registros": []}'), (DF, "jurisdf", b"[" * 100_000),
    (PR, "portal.tjpr", b"<html><body>Bem-vindo</body></html>"), (PR, "portal.tjpr", b""), (PR, "portal.tjpr", b"<p>7 registro(s) encontrado(s)</p>"),
    (PR, "portal.tjpr", ler("tjpr.html").replace(PR.encode(), b"X")),
    (SP, "cjpg", b"<html><body>Bem-vindo</body></html>"), (SP, "cjpg", ler("cjpg.html").replace(b"fonteNegrito", b"outra")),
    (EPROC, "eproc1g", b"<html><body>Bem-vindo</body></html>"), (EPROC, "eproc1g", ler("eproc.html").replace(b"resLabel", b"outra")),
    (MG, "comunicacao?", b"{}"), (MG, "comunicacao?", b'{"count": 2, "items": []}'), (MG, "comunicacao?", b"null")])
def test_resposta_que_mudou_de_formato_e_erro_e_nunca_nao_encontrado(guarda, numero, host, corpo):
    outros = {"eproc1g": b'<input id="hdnTotalResultado" value="0">', "cjpg": b"<p>nenhum resultado</p>"}
    with pytest.raises(ErroConsulta) as e:
        consultar("processo", RedeFalsa({host: corpo} | {k: v for k, v in outros.items() if k != host} | (NADA_NO_DJEN if host != "comunicacao?" else {})),
                  guarda, numero=numero)
    assert e.value.codigo == "formato"


@pytest.mark.parametrize("texto, codigo", [("0 documentos encontrados", ""), ("10 documentos encontrados", "formato"), ("1.000 documentos encontrados", "formato")])
def test_eproc_sem_resultado_diz_zero_documentos_e_deixa_o_total_em_branco(guarda, texto, codigo):
    pagina = f'<input id="hdnTotalResultado" name="hdnTotalResultado" type="hidden"><div id="headerResultados"><span>manage_search</span> {texto}</div>'
    rede = RedeFalsa({"eproc1g": pagina.encode(), "cjpg": "<p>Não foi encontrado nenhum resultado</p>".encode()} | NADA_NO_DJEN)
    if codigo:
        with pytest.raises(ErroConsulta) as e:
            consultar("processo", rede, guarda, numero=EPROC)
        assert e.value.codigo == codigo
    else:
        assert consultar("processo", rede, guarda, numero=EPROC)["situacao"] == "nao_encontrado"


def test_datajud_so_com_chave_e_so_quando_o_resto_nao_achou(guarda, monkeypatch):
    achado = {"hits": {"hits": [{"_source": {"numeroProcesso": re.sub(r"\D", "", MG), "tribunal": "TJMG", "grau": "G1", "nivelSigilo": 0,
                                             "classe": {"nome": "Procedimento Comum Cível"}, "orgaoJulgador": {"nome": "9ª Vara Cível"}}}]}}
    rede = RedeFalsa({"api-publica": json.dumps(achado).encode()} | NADA_NO_DJEN)
    assert consultar("processo", rede, guarda, numero=MG)["situacao"] == "nao_encontrado"
    monkeypatch.setenv("AUTOSPDF_DATAJUD_CHAVE", "chave-de-teste")
    i, = consultar("processo", rede, guarda, numero=MG)["itens"]
    assert (i["classe"], i["orgao"], i["grau"]) == ("Procedimento Comum Cível", "9ª Vara Cível", "1º grau")
    assert rede.pedidos[-1]["url"].endswith("/api_publica_tjmg/_search") and rede.pedidos[-1]["autorizacao"] == "APIKey chave-de-teste"
    achado["hits"]["hits"][0]["_source"]["nivelSigilo"] = 1
    i, = consultar("processo", RedeFalsa({"api-publica": json.dumps(achado).encode()} | NADA_NO_DJEN), guarda, numero=MG)["itens"]
    assert i["orgao"] == ""


def test_so_o_datajud_mudo_e_insuficiente_e_diz_o_que_faltou(guarda, monkeypatch):
    monkeypatch.setenv("AUTOSPDF_DATAJUD_CHAVE", "chave-vencida")
    recusa = ErroConsulta("bloqueado", "a fonte recusou a consulta deste servidor")
    tjpr = {"portal.tjpr": "<html><body>0 registro(s) encontrado(s)</body></html>".encode()}
    for numero, outros in ((PR, tjpr), (MG, {})):
        r = consultar("processo", RedeFalsa({"api-publica": recusa} | outros | NADA_NO_DJEN), guarda, numero=numero)
        assert r["situacao"] == "insuficiente" and r["itens"] == [] and "DJEN" in r["procurado"] and "O DataJud não respondeu." in r["procurado"]
    for outros in ({"portal.tjpr": recusa} | NADA_NO_DJEN, tjpr):        # o tribunal ou o DJEN também mudo: continua a ser falha
        with pytest.raises(ErroConsulta):
            consultar("processo", RedeFalsa({"api-publica": recusa} | outros), guarda, numero=PR)


@pytest.mark.parametrize("jtr, indice", [("3.00", "stj"), ("4.06", "trf6"), ("4.90", ""), ("5.00", "tst"), ("5.24", "trt24"), ("5.90", ""), ("6.26", "tre-sp"),
                                         ("7.00", "stm"), ("8.07", "tjdft"), ("8.27", "tjto"), ("8.28", ""), ("9.13", "tjmmg"), ("1.00", "")])
def test_nome_do_tribunal_no_datajud(jtr, indice):
    assert tribunais._indice_datajud(f"0000001-00.2020.{jtr}.0001") == indice


@pytest.mark.parametrize("consulta", [{}, {"numero": ""}, {"numero": 1}, {"numero": PR.replace("-", "")}, {"numero": PR, "x": 1},
                                      {"numero": PR[:8] + ("11" if PR[8:10] != "11" else "12") + PR[10:]}, {"numero": PR + "\n"}])
def test_numero_de_processo_malfeito_ou_com_digito_errado_nao_sai(consulta):
    with pytest.raises(ErroConsulta) as e:
        tribunais.FONTES["processo"].validar(consulta)
    assert e.value.codigo == "pedido_invalido"


def test_numero_de_processo_nao_fica_guardado(tmp_path):
    g = Guarda(tmp_path)
    consultar("processo", RedeFalsa({"comunicacao?": ler("djen.json")}), g, numero=MG)
    consultar("processo", RedeFalsa({"jurisdf": ler("tjdft.json")}), g, numero=DF)
    with g.conexao() as c:
        tudo = "\n".join(c.iterdump())
    g.fechar()
    arquivos = b"".join(a.read_bytes() for a in tmp_path.iterdir())
    assert not any(n in tudo or n.encode() in arquivos for n in (MG, DF, re.sub(r"\D", "", MG), re.sub(r"\D", "", DF)))


# ------------------------------------------------------------------ leis: o que se tira do texto oficial
LEI = "urn:lex:br:federal:lei:2000-01-02;12345"


def artigo(rede, guarda, artigo="1", **partes):
    return consultar("artigo", rede, guarda, urn=LEI, artigo=artigo, **partes)


def estruturada(*nos, identificador=LEI) -> RedeFalsa:
    fecho = {"@id": f"https://normas.leg.br/?urn={LEI}!fecho"}
    return RedeFalsa({"normas?urn=": json.dumps({"@id": f"https://normas.leg.br/?urn={identificador}", "legislationIdentifier": identificador,
                                                 "sdDatePublished": "2026-01-02", "hasPart": [*nos, fecho]}).encode()})


def no(ident, rotulo, texto="", *filhos, antes="", tipo="Original_Version") -> dict:
    """Um nó como o normas.leg.br o dá: o número do `@id` é o de nascença; `antes` é o rótulo que ele tinha e já não vale."""
    atual = {"name": rotulo, "text": texto, "legislationDate": "2010-01-01", "legislationType": tipo}
    velha = {"name": antes, "text": texto, "legislationDate": "2000-01-02", "legislationType": "Original_Version", "legislationLegalForce": "NotInForce"}
    return {"@id": f"https://normas.leg.br/?urn={LEI}!{ident}", "workExample": [velha, atual] if antes else [atual], "hasPart": list(filhos)}


def compilada(*paragrafos) -> RedeFalsa:
    """Uma lei de que só há o texto compilado; cada item é um parágrafo do HTML, e os que já vêm com etiqueta ficam como estão."""
    corpo = "".join(p if p.startswith("<") else f"<p>{p}</p>" for p in (*paragrafos, "Brasília, 2 de janeiro de 2000."))
    norma = {"@id": f"https://normas.leg.br/?urn={LEI}", "sdDatePublished": "2026-01-02",
             "encoding": [{"version": "Current", "contentUrl": "https://normas.leg.br/api/public/binario/00000000-0000-0000-0000-000000000000/texto"}]}
    return RedeFalsa({"/texto": f"<html><body>{corpo}</body></html>".encode(), "normas?urn=": json.dumps(norma).encode()})


def achado(rede, guarda, n="1", **partes) -> tuple[str, str]:
    r = artigo(rede, guarda, n, **partes)
    assert r["situacao"] == "encontrado", (partes, r["procurado"])
    return r["itens"][0]["texto"], r["itens"][0]["situacao"]


def test_o_numero_do_dispositivo_e_o_do_rotulo_em_vigor_e_nao_o_de_nascenca(guarda):
    rede = estruturada(no("art1", "Art. 1º", "", no("art1_cpt", "", "Caput.", no("art1_cpt_inc8", "X –", "Antigo oitavo.", antes="VIII –"),
                                                     no("art1_cpt_inc8,emc-1-2010-01-01", "VIII –", "Novo oitavo.")),
                          no("art1_par1u", "§ 1º", "Era o único.", no("art1_par1_inc1,emc-1-2010-01-01", "I –", "Primeiro do primeiro."),
                             antes="Parágrafo único."),
                          no("art1_par2", "§ 3º", "Era o segundo.", no("art1_par2_inc1", "I –", "Inciso do terceiro."), antes="§ 2º"),
                          no("art1_par2,emc-1-2010-01-01", "§ 2º", "Novo segundo."),
                          no("art1_par5", "§ 5º", "Quinto."), no("art1_par5,emc-1-2010-01-01", "§ 7º", "Sétimo.")))
    assert achado(rede, guarda, paragrafo="1") == ("§ 1º Era o único.\nI – Primeiro do primeiro.", "vigente")
    assert achado(rede, guarda, paragrafo="1", inciso="I")[0] == "I – Primeiro do primeiro."
    assert achado(rede, guarda, paragrafo="2")[0] == "§ 2º Novo segundo."
    assert achado(rede, guarda, paragrafo="3") == ("§ 3º Era o segundo.\nI – Inciso do terceiro.", "vigente")
    assert achado(rede, guarda, paragrafo="5")[0] == "§ 5º Quinto." and achado(rede, guarda, paragrafo="7")[0] == "§ 7º Sétimo."
    assert achado(rede, guarda, inciso="VIII")[0] == "VIII – Novo oitavo." and achado(rede, guarda, inciso="X")[0] == "X – Antigo oitavo."
    assert artigo(rede, guarda, paragrafo="3")["itens"][0]["link"].endswith("!art1_par2")        # o endereço na fonte continua o de nascença


def test_dispositivo_reposicionado_nao_tapa_o_que_ficou_no_lugar(guarda):
    movido = "Suppression_By_Moviment_Version"
    rede = estruturada(no("art1", "Art. 1º", "", no("art1_cpt", "", "(Reposicionado)", tipo=movido), no("art1_par1u", "§ 1º", "(Reposicionado)", tipo=movido)),
                       no("art1,emc-1-2010-01-01", "Art. 1º", "", no("art1_cpt,emc-1-2010-01-01", "", "Caput em vigor."),
                          no("art1_par1,emc-1-2010-01-01", "§ 1º", "Primeiro em vigor.")))
    assert achado(rede, guarda)[0] == "Art. 1º Caput em vigor.\n§ 1º Primeiro em vigor."


def test_o_que_voltou_com_a_derrubada_do_veto_esta_na_lei(guarda):
    rede = estruturada(no("art1", "Art. 1º", "", no("art1_cpt", "", "Caput.", no("veto.rejeitado!art1_cpt_inc1", "I –", "Voltou."),
                                                     no("veto.rejeitado.1!art1_cpt_inc2", "II –", "Voltou também, e depois mudou."),
                                                     no("art1_cpt_inc2,lei-9-2010-01-01", "II –", "Redação da lei posterior.")),
                          no("veto.rejeitado!art1_par1", "§ 1º", "Parágrafo que voltou.")))
    assert achado(rede, guarda, inciso="I")[0] == "I – Voltou."
    assert achado(rede, guarda, inciso="II")[0] == "II – Redação da lei posterior."        # mesma data: a redação nova vem em nó próprio
    assert achado(rede, guarda, paragrafo="1") == ("§ 1º Parágrafo que voltou.", "vigente")
    assert artigo(rede, guarda, paragrafo="1")["itens"][0]["link"].endswith("!veto.rejeitado!art1_par1")


def test_o_que_a_fonte_pendura_no_artigo_com_o_numero_da_lei_que_acrescentou_e_do_artigo(guarda):
    rede = estruturada(no("art1", "Art. 1º", "", no("art1_cpt", "", "Caput.", no("art1_cpt_alt1", "", "",
                                                                             no("art1_cpt_alt1_art1_par2", "§ 2º", "Redação dada a outra lei."))),
                          no("art9_cpt_alt1_art1_par1-1", "§ 1º", "Acrescentado ao artigo.", antes="§ 1º-A.")))
    assert achado(rede, guarda, paragrafo="1") == ("§ 1º Acrescentado ao artigo.", "vigente")
    assert artigo(rede, guarda, paragrafo="2")["situacao"] == "nao_encontrado"


def test_nas_tabelas_o_rotulo_de_cada_dispositivo_bate_com_a_identificacao():
    romanos = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}
    letras = lambda t: sum(26 ** i * (ord(x) - 96) for i, x in enumerate(reversed(t.lower())))  # noqa: E731

    def pedido(rotulo: str) -> str:
        if m := re.match(r"§\s*(\d+)\s*[º°o]?(?:-([A-Z]+))?", rotulo):
            return f"par{m[1]}" + (f"-{letras(m[2])}" if m[2] else "")
        if re.match(r"Parágrafo único", rotulo):
            return "par1u"
        if m := re.match(r"([IVXLC]+)(?:-([A-Z]+))?\s*[-–—]", rotulo):
            v = [romanos[x] for x in m[1]]
            return f"inc{sum(-a if a < b else a for a, b in zip(v, [*v[1:], 0]))}" + (f"-{letras(m[2])}" if m[2] else "")
        m = re.match(r"([a-z]{1,2})\s*\)", rotulo)
        return f"ali{letras(m[1])}" if m else ""

    estruturadas, erradas = 0, []
    for caminho in sorted((tabelas.PASTA / "leis").glob("*.json.gz")):
        norma = json.loads(gzip.decompress(caminho.read_bytes()))["norma"]
        if norma["estruturada"]:
            estruturadas += 1
            erradas += [(caminho.name, x[0], x[1]) for x in norma["linhas"] if pedido(x[1]) not in ("", x[0].rpartition("_")[2])]
    assert estruturadas >= 20 and not erradas, (len(erradas), erradas[:5])


REVOGADORA = "pela Lei nº 9, de 9/9/2009"


@pytest.mark.parametrize("nota, situacao", [
    (f"(Inciso acrescido pela Lei nº 1, de 1/1/2001, e revogado {REVOGADORA})", "revogado"),
    (f"(Inciso revogado {REVOGADORA});", "revogado"),
    (f"(Revogado pelo art. 2º da Lei nº 8, revogação vetada pelo Presidente da República, mantida pelo Congresso Nacional)", "revogado"),
    ("(Parágrafo acrescido pela Lei nº 1, vetado pelo Presidente da República, mantido pelo Congresso Nacional)", ""),
    (f"(VETADO) (Alínea acrescida {REVOGADORA})", "vetado"), ("(VETADO); e", "vetado"),
    (f"(Parágrafo único VETADO na Lei nº 1, de 1/1/2001, transformado em § 1º {REVOGADORA})", ""),
    ("(Inciso acrescido pela Medida Provisória nº 3, e não mantido pela Lei nº 4, na qual foi convertida)", "sem_eficacia"),
    ("(Inciso acrescido pela Medida Provisória nº 3, com prazo de vigência encerrado em 1/1/2020)", "sem_eficacia"),
    ("(Suprimido pela Lei nº 6, de 6/6/2006)", "sem_eficacia"),
    ("(Inciso declarado inconstitucional, em controle concentrado, pelo Supremo Tribunal Federal, pela ADI nº 1)", "inconstitucional"),
    ("(Vide Lei nº 5, que revogou a anterior)", ""), ("(“Caput” do inciso revogado pela Lei nº 9)", ""),
    ("(Inciso revogado pela Medida Provisória nº 3 e revigorado pela Lei nº 4)", "")])
def test_dispositivo_que_so_tem_a_nota_diz_o_que_aconteceu_por_ultimo(guarda, nota, situacao):
    rede = compilada("Art. 1º Um exemplo inventado para o teste, com texto:", f"I - {nota}", "II - o segundo.", "Art. 2º O fim.")
    texto, achada = achado(rede, guarda, inciso="I")
    assert achada == (situacao or "vigente")
    assert texto == "I -" or texto.startswith("I - (")
    assert achado(rede, guarda)[1] == "vigente"


@pytest.mark.parametrize("linhas, situacao", [
    ((f"Art. 1º-A. (Artigo acrescido pela Lei nº 1, de 1/1/2001, e revogado {REVOGADORA})",), "revogado"),
    (("Art. 1º-A. (Artigo acrescido pela Medida Provisória nº 3) (Artigo declarado inconstitucional pelo Supremo Tribunal Federal)",),
     "inconstitucional"),
    ((f"Art. 1º-A. (Artigo revogado {REVOGADORA})", f"§ 1º (Revogado {REVOGADORA})"), "revogado"),
    ((f"Art. 1º-A. (Artigo acrescido pela Lei nº 1, e revogado {REVOGADORA})", "§ 1º Este parágrafo continua com texto."), "vigente")])
def test_artigo_inteiro_que_so_tem_a_nota_de_revogacao(guarda, linhas, situacao):
    rede = compilada("Art. 1º O começo.", *linhas, "Art. 2º O fim.")
    assert achado(rede, guarda, letra="A")[1] == situacao
    if len(linhas) > 1 and situacao == "vigente":
        assert achado(rede, guarda, letra="A", paragrafo="1")[1] == "vigente"


def test_paragrafo_sem_texto_proprio_cai_quando_tudo_o_que_ha_nele_caiu(guarda):
    rede = compilada("Art. 1º O começo.", f"§ 8º (“Caput” do parágrafo revogado {REVOGADORA}, em vigor 120 dias após a publicação)",
                     f"a) (Alínea acrescida pela Lei nº 1, e revogada {REVOGADORA});", "b) (VETADA);", "Art. 2º O fim.")
    assert achado(rede, guarda, paragrafo="8")[1] == "revogado"
    assert achado(rede, guarda)[1] == "vigente"


def test_na_norma_estruturada_suprimido_nao_e_o_mesmo_que_revogado(guarda):
    rede = estruturada(no("art1", "Art. 1º", "", no("art1_cpt", "", "Caput.", no("art1_cpt_inc1", "I –", "(Suprimido)", tipo="Suppression_Version"),
                                                     no("art1_cpt_inc2", "II –", "(Revogado)", tipo="Repeal_Version"),
                                                     no("art1_cpt_inc3", "III –", "(Revogada);", tipo="Suppression_Version"),
                                                     no("art1_cpt_inc4", "IV –", "", tipo="Suppression_Version"))))
    assert [achado(rede, guarda, inciso=i)[1] for i in ("I", "II", "III", "IV")] == ["sem_eficacia", "revogado", "revogado", "sem_eficacia"]


def versoes(ident, *versoes) -> dict:
    """Um nó com a história toda: (data, tipo, rótulo, texto), da mais velha à que vale hoje."""
    return {"@id": f"https://normas.leg.br/?urn={LEI}!{ident}", "workExample": [
        {"legislationDate": data, "legislationType": tipo, "name": rotulo, "text": texto} | ({} if i == len(versoes) else {"legislationLegalForce": "NotInForce"})
        for i, (data, tipo, rotulo, texto) in enumerate(versoes, 1)]}


def test_na_norma_estruturada_as_linhas_saem_na_ordem_da_lei(guarda):
    """A fonte põe no fim do artigo o que foi acrescentado depois: a transcrição fiel não casaria com o texto."""
    rede = estruturada(no("art1", "Art. 1º", "", no("art1_par10", "§ 10.", "Décimo."), no("art1_par1", "§ 1º", "Primeiro:", no("art1_par1_inc2", "II –", "b.")),
                          no("art1_par2", "§ 2º", "Segundo."), no("art1_cpt", "", "Caput:", no("art1_cpt_inc6", "VI –", "seis."), no("art1_cpt_inc5", "V –", "cinco;"),
                                                                  no("art1_cpt_inc5-1,lei-9-2010-01-01", "V-A –", "cinco-a;")),
                          no("art1_par1-1,lei-9-2010-01-01", "§ 1º-A.", "Primeiro-A.")),
                       no("art1_par1_inc1_ali1,lei-9-2010-01-01", "a)", "alínea;"), no("art1_par1_inc1", "I –", "a:"),
                       no("art1_cpt_inc7,lei-9-2010-01-01", "VII –", "sete."))
    assert achado(rede, guarda)[0].split("\n") == [
        "Art. 1º Caput:", "V – cinco;", "V-A – cinco-a;", "VI – seis.", "VII – sete.", "§ 1º Primeiro:", "I – a:", "a) alínea;", "II – b.",
        "§ 1º-A. Primeiro-A.", "§ 2º Segundo.", "§ 10. Décimo."]


def test_a_pena_do_crime_e_uma_linha_do_caput_ou_do_paragrafo(guarda):
    pena = lambda ident, texto: no(ident, "Pena –", texto)  # noqa: E731
    rede = estruturada(no("art1", "Art. 1º", "", no("art1_cpt", "", "Fazer o que não se deve:", pena("veto.rejeitado!art1_cpt_pena", "multa.")),
                          no("art1_par1u", "Parágrafo único.", "Incorre na mesma pena quem manda:", pena("art1_par1u_pena", "multa em dobro."),
                             no("art1_par1u_inc1", "I –", "fazer."))),
                       # Depois de incisos, a fonte ora a pendura no caput, ora no último deles, e a retificação deixou as duas.
                       no("art2", "Art. 2º", "", no("art2_cpt", "", "Constranger a:", pena("retificacao.0!art2_cpt_pena", "detenção."),
                                                     no("art2_cpt_inc1", "I –", "falar;"), no("art2_cpt_inc2", "II –", "calar:", pena("art2_cpt_inc2_pena", "detenção.")))),
                       no("art3", "Art. 3º", "", no("art3_cpt", "", "Redação dada a outra lei:",
                                                     no("art3_cpt_alt1", "", "", no("art3_cpt_alt1_art9_cpt", "", "Crime.", pena("art3_cpt_alt1_art9_cpt_pena", "reclusão."))))))
    assert achado(rede, guarda) == ("Art. 1º Fazer o que não se deve:\nPena – multa.\nParágrafo único. Incorre na mesma pena quem manda:\nI – fazer.\n"
                                    "Pena – multa em dobro.", "vigente")
    assert achado(rede, guarda, "2")[0] == "Art. 2º Constranger a:\nI – falar;\nII – calar:\nPena – detenção."
    assert achado(rede, guarda, "2", inciso="II")[0] == "II – calar:"
    assert achado(rede, guarda, "3")[0] == "Art. 3º Redação dada a outra lei:"


def test_dispositivo_reinserido_vale_e_guarda_o_rotulo_que_tinha(guarda):
    velha, caiu, volta = "2000-01-02", "2005-01-01", "2010-01-01"
    rede = estruturada(no("art1", "Art. 1º", "", no("art1_cpt", "", "Caput."),
        versoes("art1_par2", (velha, "Original_Version", "§ 1º-A.", "Velho."), (caiu, "Repeal_Version", "§ 2º", "(Revogado)"),
                (volta, "Reinsertion_Version", None, "De volta.")),
        versoes("art1_par3", (velha, "Original_Version", "§ 3º", "Igual."), (volta, "Repeal_Version, Reinsertion_Version", "§ 3º", "Igual.")),
        versoes("art1_par4", (velha, "Original_Version", "§ 4º", "Sai."), (caiu, "Reinsertion_Version", "§ 4º", "Volta."), (volta, "Repeal_Version", "§ 4º", None)),
        versoes("art1_par5", (velha, "Suppression_Version, Reinsertion_Version", "§ 5º", "(Revogado)")),
        no("art1_par1u", None, "Sem rótulo.")),
        *(no(x, None, "Sem rótulo.") for x in ("art1_par1u_inc9-2", "art1_par12", "art1_par9-1", "art1_cpt_ali28")),
        versoes("art1010", (velha, "Original_Version", None, None)), versoes("art1010_cpt", (velha, "Original_Version", None, "Sem rótulo.")))
    assert achado(rede, guarda, paragrafo="2") == ("§ 2º De volta.", "vigente")
    assert achado(rede, guarda, paragrafo="3") == ("§ 3º Igual.", "vigente")
    assert achado(rede, guarda, paragrafo="4")[1] == achado(rede, guarda, paragrafo="5")[1] == "revogado"
    assert achado(rede, guarda, paragrafo="unico")[0] == "Parágrafo único. Sem rótulo.\nIX-B – Sem rótulo."
    assert [achado(rede, guarda, paragrafo=p)[0] for p in ("9-A", "12")] == ["§ 9º-A. Sem rótulo.", "§ 12. Sem rótulo."]
    assert achado(rede, guarda, alinea="ab")[0] == "ab) Sem rótulo." and achado(rede, guarda, "1010")[0] == "Art. 1.010. Sem rótulo."


def test_paragrafo_primeiro_e_paragrafo_unico_sao_o_mesmo_quando_so_um_existe(guarda):
    rede = compilada("Art. 1º O começo:", "Parágrafo único. Era o único, e a fonte não trocou o nome:", "I - o inciso dele.",
                     "§ 2º O que veio depois.", "Art. 2º O outro:", "§ 1º Era o único:", "I - o inciso dele.", "§ 2º O segundo.",
                     "Art. 3º Só o segundo:", "§ 2º O segundo.", "Art. 4º O último:", "Parágrafo único. Continua único.")

    def item(n, **partes):
        return artigo(rede, guarda, n, **partes)["itens"]

    a, = item("1", paragrafo="1")
    assert (a["texto"], a["renumerado"], a["situacao"]) == (
        "Parágrafo único. Era o único, e a fonte não trocou o nome:\nI - o inciso dele.", "", "vigente")
    assert item("1", paragrafo="1", inciso="I")[0]["texto"] == "I - o inciso dele."
    b, = item("2", paragrafo="unico")
    assert (b["texto"], b["renumerado"], b["rotulo"]) == ("§ 1º Era o único:\nI - o inciso dele.", "§ 1º", "art. 2º, parágrafo único")
    c, = item("2", paragrafo="unico", inciso="I")
    assert (c["texto"], c["renumerado"]) == ("I - o inciso dele.", "§ 1º")
    assert item("2", paragrafo="1")[0]["renumerado"] == "" and item("4", paragrafo="unico")[0]["renumerado"] == ""
    assert b["mudou_de_nome"] is False and a["mudou_de_nome"] is False          # o texto corrido não diz se o artigo já teve parágrafo único
    assert item("3", paragrafo="1") == item("3", paragrafo="unico") == []
    assert artigo(rede, guarda, "2", paragrafo="unico", inciso="II")["situacao"] == "nao_encontrado"


def test_linha_com_defeito_de_forma_nao_some(guarda):
    rede = compilada("Art. 1º O controlador responde. § 1º São modalidades, como se lê no art. 9º. § 7º não é o próximo:", "a) orientar mal;",
                     "§ 2º O segundo, que nada muda. § 3º O terceiro, na mesma linha.", "4º O quarto, sem o sinal.",
                     '<p align="center">§ 5º O quinto, que veio centralizado.</p>', "5º lugar não é parágrafo, e fica como está.",
                     "Art. 2º Os exames:", "\u00ad\u00ad\u00adI - na admissão;", "II - na saída.", '<p align="center">CAPÍTULO II</p>',
                     "Art. 3- A. As condições de um exemplo.", "Art. 4º Os que têm erro de digitação:", "I.- primeiro;", "Il - segundo;",
                     "IIl - terceiro.", "§ lº Parágrafo com a letra no lugar do número.",
                     "§ 2º A largura mínima é de: I - cinco metros;", "II - oito metros.", "Art. 5º O fim: I - e II - na mesma linha.")
    assert achado(rede, guarda, paragrafo="1") == ("§ 1º São modalidades, como se lê no art. 9º. § 7º não é o próximo:\na) orientar mal;", "vigente")
    assert achado(rede, guarda, paragrafo="3")[0] == "§ 3º O terceiro, na mesma linha."
    assert achado(rede, guarda, paragrafo="4")[0] == "§ 4º O quarto, sem o sinal."
    assert achado(rede, guarda, paragrafo="5")[0].startswith("§ 5º O quinto, que veio centralizado.")
    assert artigo(rede, guarda, "1", paragrafo="7")["situacao"] == "nao_encontrado"
    assert achado(rede, guarda, "2", inciso="I")[0] == "I - na admissão;"
    assert "CAPÍTULO" not in achado(rede, guarda, "2")[0]
    assert achado(rede, guarda, "3", letra="A")[0] == "Art. 3-A. As condições de um exemplo."
    assert [achado(rede, guarda, "4", inciso=i)[0].split()[-1] for i in ("I", "II", "III")] == ["primeiro;", "segundo;", "terceiro."]
    assert achado(rede, guarda, "4", paragrafo="1")[0] == "§ 1º Parágrafo com a letra no lugar do número."
    assert achado(rede, guarda, "4", paragrafo="2", inciso="I")[0] == "I - cinco metros;"
    assert achado(rede, guarda, "5")[0] == "Art. 5º O fim: I - e II - na mesma linha."


def test_artigo_grudado_na_primeira_palavra_nao_some_e_o_de_dois_sufixos_nao_entra_no_texto_do_vizinho(guarda):
    rede = compilada("Art. 1º O primeiro artigo.", "Art. 2.Na constância de um exemplo, vale o segundo.", "Art. 3º O terceiro artigo.",
                     "Art. 3-M-A. Um artigo de número que este leitor não trata, com o fim em ponto.", "§ 1º O parágrafo dele, com o fim em ponto.",
                     "Art. 4º O quarto artigo.")
    assert achado(rede, guarda, "2")[0] == "Art. 2. Na constância de um exemplo, vale o segundo."
    assert achado(rede, guarda, "1")[0] == "Art. 1º O primeiro artigo."
    assert achado(rede, guarda, "3")[0] == "Art. 3º O terceiro artigo."


def test_no_texto_compilado_a_marca_que_continua_a_numeracao_de_antes_e_de_la(guarda):
    rede = compilada("Art. 1º O procedimento é o comum, com estas mudanças:", "I - o juiz ordenará a citação;", "§ 1º O prazo é de quinze dias.",
                     "II - a contestação cabe em vinte dias;", "III - a sentença sai em quinze.", "Parágrafo único. O atraso conta contra o juiz.",
                     "Art. 2º Compete às Varas:", "a) julgar:", "I - os dissídios;", "II - as demais ações;", "b) homologar acordos.",
                     "Art. 3º O terceiro:", "I - um;", "II - dois.", "§ 1º Aqui falta o primeiro inciso na fonte:", "III-A - acréscimo;", "§ 2º Outro:", "I - um;",
                     "III - três, porque o segundo sumiu.")
    assert achado(rede, guarda, inciso="III")[0] == "III - a sentença sai em quinze."
    assert achado(rede, guarda, paragrafo="1")[0] == "§ 1º O prazo é de quinze dias."
    assert achado(rede, guarda)[0].split("\n")[2:4] == ["§ 1º O prazo é de quinze dias.", "II - a contestação cabe em vinte dias;"]        # a ordem é a do texto
    assert achado(rede, guarda, "2", alinea="b")[0] == "b) homologar acordos." and achado(rede, guarda, "2", inciso="II")[0] == "II - as demais ações;"
    assert achado(rede, guarda, "3", paragrafo="2", inciso="III")[0].startswith("III - três") and achado(rede, guarda, "3", paragrafo="1", inciso="III-A")


def test_no_texto_compilado_a_linha_curta_com_ponto_e_do_artigo_e_a_sem_ponto_e_titulo(guarda):
    rede = compilada("Art. 1º Estacionar:", "I - na esquina:", "Infração - média;", "Penalidade - multa;", "II - na calçada:", "1. de frente; ou", "2. de ré.",
                     "Dos cruzamentos", "Art. 2º São incapazes:", "I. Os menores.", "II. Os pródigos.")
    assert achado(rede, guarda, inciso="I")[0] == "I - na esquina:\nInfração - média;\nPenalidade - multa;"
    assert achado(rede, guarda, inciso="II")[0] == "II - na calçada:\n1. de frente; ou\n2. de ré."
    assert achado(rede, guarda, "2", inciso="II")[0] == "II. Os pródigos."


def test_no_texto_compilado_o_numero_repetido_por_engano_nao_perde_o_texto(guarda):
    rede = compilada("Art. 1º Prescrevem:", "III - os juros;", "VI - os aluguéis;", "V - os salários;", "VI - as dívidas da União.")
    assert achado(rede, guarda, inciso="VI")[0] == "VI - os aluguéis;\nVI - as dívidas da União."


@pytest.mark.parametrize("ordem", (1, -1))
def test_no_texto_compilado_de_duas_redacoes_vale_a_mais_nova(guarda, ordem):
    rede = compilada("Art. 1º O conselho decide:", *(
        "§ 1º A diretoria decide sozinha. (Parágrafo com redação dada pela Lei nº 9, de 30/10/2023)",
        "§ 1º O conselho decide sozinho. (Parágrafo acrescido pela Lei nº 2, de 1/2/1999, com redação dada pela Lei nº 5, de 24/6/2011)")[::ordem],
        "§ 2º O resto fica como está.")
    assert achado(rede, guarda, paragrafo="1")[0] == "§ 1º A diretoria decide sozinha."
    assert achado(rede, guarda, paragrafo="2")[0] == "§ 2º O resto fica como está."


def test_no_texto_compilado_a_letra_do_dispositivo_sem_hifen_ou_sem_traco_depois(guarda):
    rede = compilada("Art. 1º São tributos:", "XII - o da importação;", "XII-A (Vide Lei nº 2, de 1/2/2025)", "§ 1º A alíquota é de 5%.",
                     "§ 1ºA. A alíquota efetiva é de 4%.")
    assert achado(rede, guarda, inciso="XII")[0] == "XII - o da importação;"
    assert achado(rede, guarda, inciso="XII-A")[0] == "XII-A"
    assert achado(rede, guarda, paragrafo="1")[0] == "§ 1º A alíquota é de 5%."
    assert achado(rede, guarda, paragrafo="1-A")[0] == "§ 1º-A. A alíquota efetiva é de 4%."


def test_no_texto_compilado_a_pena_fica_com_o_crime_mesmo_sem_ponto_ou_centralizada(guarda):
    rede = compilada("Art. 1º Fazer o que não se deve:", "Pena - reclusão, de 1 (um) a 2 (dois) anos (Artigo com redação dada pela Lei nº 1)", "Pena de multa",
                     "Art. 2º Deixar de fazer:", '<p align="center">Penas – detenção e multa;</p>', "Penas restritivas de direitos", "Art.. 3º O terceiro artigo.")
    assert achado(rede, guarda)[0] == "Art. 1º Fazer o que não se deve:\nPena - reclusão, de 1 (um) a 2 (dois) anos"
    assert achado(rede, guarda, "2")[0] == "Art. 2º Deixar de fazer:\nPenas – detenção e multa;"
    assert achado(rede, guarda, "3")[0] == "Art. 3º O terceiro artigo."


def test_o_artigo_das_tabelas_sai_inteiro():
    longo = tabelas.texto_do_artigo("CON", 1988, "5", "")
    assert longo.startswith("Art. 5º Todos são iguais perante a lei") and len(longo) > 10_000 and "\nLXXIX – " in longo and longo.splitlines()[-1].startswith("§ 4º")
    curto = tabelas.artigo("LEI", 10406, {"artigo": "1368", "letra": "B", "paragrafo": "", "inciso": "", "alinea": ""})["itens"][0]["texto"]
    assert tabelas.texto_do_artigo("LEI", 10406, "1368", "B") == curto != ""
    assert tabelas.texto_do_artigo("LEI", 10406, "1", "Z") == tabelas.texto_do_artigo("ADCT", 1988, "1", "") == ""


# ------------------------------------------------------------------ leis: a resposta tem de ser a da norma pedida
def senado(numero: str) -> RedeFalsa:
    documento = {"id": "7", "numero": numero, "normaNome": "Lei de exemplo", "ementa": "Exemplo.", "dataassinatura": "02/01/2000"}
    detalhe = {"identificacao": documento | {"urlDocumento": f"https://normas.leg.br/?urn={LEI}"}}
    return RedeFalsa({"lista?": json.dumps({"ListaDocumento": {"documentos": {"documento": documento}}}).encode(),
                      "legislacao/7": json.dumps({"DetalheDocumento": {"documentos": {"documento": detalhe}}}).encode()})


def test_lei_de_outro_numero_e_erro_de_formato_e_nao_fica_guardada(guarda):
    with pytest.raises(ErroConsulta) as e:
        consultar("lei", senado("999"), guarda, tipo="LEI", numero=12345, ano=2000)
    assert e.value.codigo == "formato"
    assert consultar("lei", senado("12345"), guarda, tipo="LEI", numero=12345, ano=2000)["situacao"] == "encontrado"


def test_texto_de_outra_norma_e_erro_de_formato_e_nao_fica_guardado(guarda):
    nos = no("art1", "Art. 1º", "", no("art1_cpt", "", "Caput."))
    outra = "urn:lex:br:federal:lei:2001-01-01;999"
    sem_identificador = json.dumps({"@id": f"https://normas.leg.br/?urn={outra}", "hasPart": [nos]}).encode()
    for rede in (estruturada(nos, identificador=outra), RedeFalsa({"normas?urn=": sem_identificador})):
        with pytest.raises(ErroConsulta) as e:
            artigo(rede, guarda)
        assert e.value.codigo == "formato"
    assert artigo(estruturada(nos), guarda)["situacao"] == "encontrado"


# ------------------------------------------------------------------ pela rede de verdade, com um servidor deste computador no lugar dos sites
@pytest.fixture
def internet():
    i = Internet()
    yield i
    i.fechar()


def test_a_demonstracao_local_responde_por_todas_as_fontes(guarda, internet):
    oficiais(internet)
    rede = internet.rede(stj.ENDERECOS | tribunais.ENDERECOS, dormir=lambda s: None)
    for numero in PROCESSOS.values():
        assert consultar("processo", rede, guarda, numero=numero)["situacao"] == "encontrado", numero
    for fim in ("8.07.0001", "8.16.0001", "8.26.0100", "8.03.0001", "8.13.0001", "8.15.0001", "9.26.0001", "8.17.0001", "8.19.0001", "8.21.0001", "8.22.0001", "5.02.0001", "4.01.3400", "4.03.6100", "7.00.0000"):
        numero = f"9999999-00.2023.{fim}"
        numero = numero.replace("-00.", f"-{tabelas.digito_cnj(numero)}.")
        assert consultar("processo", rede, guarda, numero=numero)["situacao"] == "nao_encontrado", numero
    assert consultar("tema_stj", rede, guarda, numero=901)["situacao"] == "encontrado"
    assert acordao(rede, guarda, julgado_em="2023-03-27")["situacao"] == "encontrado"


def test_zip_por_partes_pela_rede_de_verdade(guarda, internet):
    z, portal = zipado({"20151231.json": lista(espelho(4)), "20201231.json": b"[]"}), "dadosabertos.web.stj.jus.br"
    pagina = ler("stj-conjunto.html").decode()

    def parte(p):
        ini, fim = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", p.cabecalhos["Range"]).groups())
        dados = z[ini:fim + 1]
        return Pronta(dados, "application/zip", 206, (("Content-Range", f"bytes {ini}-{ini + len(dados) - 1}/{len(z)}"),))

    internet.rota("GET", portal, "/dataset/espelhos-de-acordaos-terceira-turma", pagina)
    internet.rota("GET", portal, re.search(r"/dataset/[^\"]*\.zip", pagina)[0], parte)
    esperas = []
    rede = internet.rede(stj.ENDERECOS, dormir=esperas.append)
    assert acordao(rede, guarda, numero=4, julgado_em="2015-12-31")["situacao"] == "encontrado"
    assert len(internet.pedidos) == 4 and len(esperas) == 3 and min(esperas) > 9


def test_a_primeira_pesquisa_no_tjdft_pode_falhar_e_e_tentada_de_novo(guarda, internet):
    vezes = []

    def acordando(pedido):
        vezes.append(1)
        return Pronta(b"", "text/html", 504) if len(vezes) == 1 else Pronta(ler("tjdft.json"), "application/json")
    internet.rota("POST", "jurisdf.tjdft.jus.br", "/api/v1/pesquisa", acordando)
    r = consultar("processo", internet.rede(tribunais.ENDERECOS, dormir=lambda s: None), guarda, numero=DF)
    assert r["situacao"] == "encontrado" and len(vezes) == 2


def test_tribunais_pela_rede_de_verdade_com_sessao_e_formulario(guarda, internet):
    tjpr, eproc, esaj = "portal.tjpr.jus.br", "eproc1g.tjsp.jus.br", "esaj.tjsp.jus.br"
    internet.rota("GET", tjpr, "/jurisprudencia/", Pronta(b"<html></html>", "text/html", 200, (("Set-Cookie", "JSESSIONID=abc; Path=/"),)))
    internet.rota("POST", tjpr, "/jurisprudencia/publico/pesquisa.do", ler("tjpr.html").decode())
    internet.rota("GET", eproc, "/eproc/externo_controlador.php", "<html></html>")
    internet.rota("POST", eproc, "/eproc/externo_controlador.php", Pronta(ler("eproc.html").decode().encode("iso-8859-1"), "text/html"))
    internet.rota("GET", esaj, "/cjpg/", "<html></html>")
    internet.rota("GET", esaj, "/cjpg/pesquisar.do", "<p>Não foi encontrado nenhum resultado</p>")
    rede = internet.rede(tribunais.ENDERECOS, dormir=lambda s: None)
    assert consultar("processo", rede, guarda, numero=PR)["itens"][0]["orgao"] == "99ª Câmara Cível"
    pedido = internet.pedidos[-1]
    assert pedido.cabecalhos["Cookie"] == "JSESSIONID=abc" and parse_qs(pedido.corpo.decode())["processo"] == [PR]
    assert consultar("processo", rede, guarda, numero=EPROC)["itens"][0]["orgao"] == "99ª Câmara de Direito Privado"
    assert internet.pedidos[-1].consulta["dadosConsulta.nuProcesso"] == [EPROC]
