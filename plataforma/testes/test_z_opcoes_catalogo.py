"""O que as opções das ferramentas têm em comum: campo que depende de outro, listas de páginas por palavra, avisos e opção que o servidor não tem."""

from __future__ import annotations

import io
import re

import pytest
from pypdf import PdfReader

from autospdf import catalogo, ia, layout, sinteticos
from autospdf.catalogo import Operacao, Param, ParametroInvalido, validar_parametros
from autospdf.ferramentas_pdf import ErroPdf

CINCO = sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 760, f"Folha {i}", 24) for i in range(1, 6)], "Cinco páginas")


def textos(dados: bytes) -> list[str]:
    return [(p.extract_text() or "").strip() for p in PdfReader(io.BytesIO(dados)).pages]


@pytest.fixture()
def op():
    return Operacao("de_teste", "De teste", "Só para o teste.", "nucleo-stirling", "/x", parametros=(
        Param("modo", "Modo", "opcao", padrao="nivel", opcoes=(("nivel", "Por nível"), ("tamanho", "Por tamanho"))),
        Param("nivel", "Nível", "inteiro", "level", 5, minimo=1, maximo=9, so_com=("modo", ("nivel",))),
        Param("tamanho", "Tamanho", "numero", minimo=1, obrigatorio=True, so_com=("modo", ("tamanho",))),
        Param("traco", "Traço", "booleano", padrao=False), Param("limiar", "Limiar", "inteiro", padrao=50, so_com=("traco", ("true",)))))


# ------------------------------------------------------------------ campo que só vale com certa escolha em outro
def test_campo_dependente_so_vale_com_a_escolha_dele(op):
    assert validar_parametros(op, {}) == {"modo": "nivel", "nivel": 5, "traco": False}
    assert validar_parametros(op, {"modo": "tamanho", "tamanho": 3, "nivel": 7, "traco": "sim"}) == {
        "modo": "tamanho", "tamanho": 3.0, "traco": True, "limiar": 50}
    with pytest.raises(ParametroInvalido, match="Informe “Tamanho”"):
        validar_parametros(op, {"modo": "tamanho"})


def test_valor_de_campo_que_nao_vale_e_ignorado_sem_conferir(op):
    """A tela e as automações guardam o que a pessoa digitou antes de mudar de ideia; um valor que não será usado não pode travar o pedido."""
    assert "tamanho" not in validar_parametros(op, {"modo": "nivel", "tamanho": "texto"})


def test_o_catalogo_conta_do_que_o_campo_depende(op):
    esquema = {p["nome"]: p for p in op.esquema()["parametros"]}
    assert esquema["tamanho"]["so_com"] == {"parametro": "modo", "valores": ["tamanho"]} and "so_com" not in esquema["modo"]


def test_quem_manda_vem_antes_de_quem_depende():
    for o in catalogo.OPERACOES.values():
        vistos: dict[str, Param] = {}
        for p in o.parametros:
            if p.so_com:
                manda = vistos.get(p.so_com[0])
                assert manda is not None, f"{o.id}: “{p.nome}” depende de “{p.so_com[0]}”, que não vem antes"
                aceitos = {"true", "false"} if manda.tipo == "booleano" else {v for v, _ in manda.opcoes}
                assert set(p.so_com[1]) <= aceitos, f"{o.id}: “{p.nome}” depende de um valor que “{manda.nome}” não tem"
            vistos[p.nome] = p


def test_medidas_e_cores_personalizadas_dependem_da_escolha():
    """As regras que só a tela conhecia passaram para o catálogo: valem na API, nas automações e no assistente."""
    de = {o: {p["nome"]: p.get("so_com") for p in catalogo.OPERACOES[o].esquema()["parametros"]} for o in ("redimensionar_paginas", "cores")}
    assert de["redimensionar_paginas"]["largura"] == {"parametro": "tamanho", "valores": ["CUSTOM"]}
    assert de["cores"]["cor_texto"] == {"parametro": "modo", "valores": ["personalizado"]}
    assert de["cores"]["combinacao"] == {"parametro": "modo", "valores": ["alto_contraste"]}


def test_a_ia_sabe_do_que_o_campo_depende(op):
    assert "só com modo = tamanho" in ia._descrever_param(op.parametros[2])


# ------------------------------------------------------------------ listas de páginas
@pytest.mark.parametrize("escrito, lista", [("pares", "2,4"), ("Ímpares", "1,3,5"), ("impares", "1,3,5"), ("4-", "4-5"), ("5-", "5-5"), ("3, 1 , 4-", "3,1,4-5"),
                                            ("1,pares", "1,2,4"), ("2-3", "2-3"), ("all", "all"), ("todas", "all"), (" Todas ", "all")])
def test_palavras_e_intervalo_aberto_viram_numeros(escrito, lista):
    op = catalogo.OPERACOES["remover_paginas"]
    assert layout.expandir_paginas(validar_parametros(op, {"paginas": escrito})["paginas"], 5) == lista


@pytest.mark.parametrize("escrito", ["-3", "1,,2", "par", "pares-", "1-2-3", "2n", "all,1", "1,todas"])
def test_lista_de_paginas_mal_escrita_e_recusada(escrito):
    with pytest.raises(ParametroInvalido, match="como 1,3-5"):
        validar_parametros(catalogo.OPERACOES["remover_paginas"], {"paginas": escrito})


def test_nenhum_campo_manda_escrever_em_ingles():
    """“all” continua valendo para quem usa a API e para automações salvas, mas a tela fala em português."""
    for op in catalogo.OPERACOES.values():
        for p in op.parametros:
            assert not re.search(r"\ball\b", f"{p.rotulo} {p.ajuda}"), (op.id, p.nome)


def test_pagina_que_nao_existe_e_dita():
    with pytest.raises(ErroPdf, match="A página 9 não existe: o PDF tem 5"):
        layout.expandir_paginas("9-", 5)
    with pytest.raises(ErroPdf, match="não há páginas pares"):
        layout.expandir_paginas("pares", 1)
    assert layout.lista_paginas("pares,5-", 6) == [2, 4, 5, 6]


@pytest.mark.parametrize("escrito, ficam", [("pares", ["Folha 1", "Folha 3", "Folha 5"]), ("3-", ["Folha 1", "Folha 2"]), ("1,4-", ["Folha 2", "Folha 3"])])
def test_remover_por_palavra_e_ate_o_fim(escrito, ficam, contas, executor):
    ana = contas["ana"]
    vid = ana.enviar("Páginas por palavra.pdf", CINCO).json()["versao_atual"]["id"]
    _, t = ana.operar("remover_paginas", [vid], executor, paginas=escrito, destino="novo_documento")
    assert t["estado"] == "concluido", t
    assert textos(ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content) == ficam


def test_palavra_vale_em_cada_passo_da_automacao(contas, executor):
    """No segundo passo "3-" é contado no que o primeiro devolveu."""
    ana = contas["ana"]
    a = ana.post("/api/v1/automacoes", json={"nome": "Por palavra", "passos": [{"operacao": "remover_paginas", "parametros": {"paginas": "pares"}},
                                                                             {"operacao": "remover_paginas", "parametros": {"paginas": "3-"}}]})
    assert a.status_code == 201, a.text
    vid = ana.enviar("Em sequência.pdf", CINCO).json()["versao_atual"]["id"]
    _, t = ana.operar("executar_automacao", [vid], executor, automacao=a.json()["id"])
    assert t["estado"] == "concluido", t
    assert textos(ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content) == ["Folha 1", "Folha 3"]


# ------------------------------------------------------------------ opção que depende de um componente do núcleo
def test_opcao_sem_o_componente_nao_aparece(op):
    from dataclasses import replace

    com = replace(op, parametros=(*op.parametros, Param("web", "Abrir mais rápido", "booleano", "linearize", False, exige="qpdf")))
    assert [p["nome"] for p in com.esquema(lambda g: g != "qpdf")["parametros"]] == [p.nome for p in op.parametros]
    assert com.esquema(lambda g: True)["parametros"][-1]["nome"] == "web"


# ------------------------------------------------------------------ números que não cabem em lugar nenhum
def test_numero_impossivel_e_recusado_e_nunca_derruba_o_pedido():
    """O JSON aceita 1e999 e NaN. Num parâmetro inteiro, 1e999 virava erro interno (500); num decimal, NaN passava por qualquer limite."""
    import json

    ruins = [float("inf"), float("-inf"), float("nan"), 10 ** 400, "9" * 5000, "nan", "inf"]
    chaves = ("pagina", "x", "y", "largura", "altura", "rotacao", "tamanho", "titulo", "tipo", "area", "areas", "pontos", "valor", "indice", "id")
    for op in catalogo.OPERACOES.values():
        for p in op.parametros:
            for v in ruins:
                for caso in (v, [v], [[v]], {"pagina": v}, [dict.fromkeys(chaves, v)], [{**dict.fromkeys(chaves, 0.5), "pagina": v}], [{**dict.fromkeys(chaves, v), "pagina": 1}]):
                    try:
                        json.dumps(catalogo._converter(p, caso), allow_nan=False)
                    except catalogo.ParametroInvalido:
                        pass
                    except Exception as e:
                        raise AssertionError(f"{op.id}.{p.nome} ({p.tipo}) com {str(caso)[:80]}: {type(e).__name__}: {str(e)[:80]}") from None
