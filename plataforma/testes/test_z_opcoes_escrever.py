"""Opções das ferramentas que escrevem na página: numeração, Bates, carimbos, QR Code, imagem, comentários, fotos, cores, portfólio e desenho."""

from __future__ import annotations

import base64
import datetime as dt
import io
import os
import re
import shutil
import subprocess
import zipfile
from types import SimpleNamespace

import pytest
from pypdf import PdfReader

from autospdf import catalogo, sinteticos
from autospdf.catalogo import ParametroInvalido, validar_parametros
from test_verificador_http import verificador  # noqa: F401 — o serviço de verificação à parte

TRES = sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 500, f"Folha {i}", 24) for i in (1, 2, 3)], "Três páginas")


def textos(dados: bytes) -> list[str]:
    return [(p.extract_text() or "").strip() for p in PdfReader(io.BytesIO(dados)).pages]


def rodar(contas, executor, op: str, entrada: bytes = TRES, nome: str = "Entrada.pdf", **params) -> dict:
    ana = contas["ana"]
    d = ana.enviar(nome, entrada).json()
    r, t = ana.operar(op, [d["versao_atual"]["id"]], executor, **params)
    assert r.status_code == 202, r.text
    return t


def saida(contas, t: dict) -> bytes:
    assert t["estado"] == "concluido", t
    return contas["ana"].get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content


def trechos(dados: bytes, pagina: int) -> list[tuple[str, float, float]]:
    """Cada trecho de texto da página com o ponto em que começa."""
    achados: list[tuple[str, float, float]] = []

    def ver(texto, cm, tm, _fonte, _tamanho):
        if texto.strip():
            achados.append((texto.strip(), tm[4] * cm[0] + tm[5] * cm[2] + cm[4], tm[4] * cm[1] + tm[5] * cm[3] + cm[5]))

    PdfReader(io.BytesIO(dados)).pages[pagina - 1].extract_text(visitor_text=ver)
    return achados


def fontes(dados: bytes, pagina: int) -> set[str]:
    rec = PdfReader(io.BytesIO(dados)).pages[pagina - 1]["/Resources"]["/Font"]
    return {str(f.get_object()["/BaseFont"]) for f in rec.values()}


def esquema(op: str) -> dict:
    return {p["nome"]: p for p in catalogo.OPERACOES[op].esquema()["parametros"]}


# ------------------------------------------------------------------ 1. numerar páginas
@pytest.mark.parametrize("escrito, nome", [(3, "superior_direito"), ("3", "superior_direito"), (8.0, "inferior_centro"), ("centro", "centro"),
                                           (None, "inferior_centro")])
def test_numerar_a_posicao_aceita_o_nome_e_o_numero_de_antes(escrito, nome):
    op = catalogo.OPERACOES["numerar_paginas"]
    p = validar_parametros(op, {} if escrito is None else {"posicao": escrito})
    assert p["posicao"] == nome
    assert dict(catalogo.campos_nucleo(op, p))["position"] == str(catalogo.GRADE[nome])


@pytest.mark.parametrize("errado", [0, 10, 8.5, True, "embaixo"])
def test_numerar_recusa_posicao_que_nao_existe(errado):
    with pytest.raises(ParametroInvalido):
        validar_parametros(catalogo.OPERACOES["numerar_paginas"], {"posicao": errado})


def test_numerar_sem_as_opcoes_novas_pede_ao_nucleo_o_mesmo_de_antes():
    op = catalogo.OPERACOES["numerar_paginas"]
    campos = dict(catalogo.campos_nucleo(op, validar_parametros(op, {})))
    assert campos == {"position": "8", "customText": "{n}", "startingNumber": "1", "fontSize": "12.0", "zeroPad": "0",
                      "fontType": "helvetica", "customMargin": "medium", "fontColor": "#000000"}
    assert esquema("numerar_paginas")["posicao"]["apelidos"]["8"] == "inferior_centro"


def test_numerar_so_nas_paginas_pedidas_com_fonte_margem_cor_e_nome_do_arquivo(contas, executor):
    t = rodar(contas, executor, "numerar_paginas", nome="Contrato de locação.pdf", paginas="3,2", posicao="superior_esquerdo",
              texto="{arquivo} fl. {n}", fonte="times", margem="x-large", cor="#ff0000")
    dados = saida(contas, t)
    assert textos(dados) == ["Folha 1", "Folha 2\nContrato de locação fl. 1", "Folha 3\nContrato de locação fl. 2"]
    _, x, y = trechos(dados, 2)[-1]
    assert x == pytest.approx(0.075 * 595, abs=2) and y > 842 * 0.88  # margem extra grande, no alto à esquerda
    assert any("Serif" in f for f in fontes(dados, 2))
    assert b"1 0 0 sc" in PdfReader(io.BytesIO(dados)).pages[1].get_contents().get_data()


def test_numerar_troca_filename_pelo_nome_do_documento_e_nao_por_entrada(contas, executor):
    """Chaves no nome não podem virar número; caractere que a fonte não desenha vira “_”, com aviso."""
    t = rodar(contas, executor, "numerar_paginas", nome="Ata {n} ✓.pdf", texto="{filename} {n}")
    assert textos(saida(contas, t))[0] == "Folha 1\nAta (n) _ 1"
    assert any("nome do arquivo" in a for a in t["resultado"]["conferencia"]["avisos"])


def test_numerar_pagina_que_nao_existe_e_erro(contas, executor):
    t = rodar(contas, executor, "numerar_paginas", paginas="2,9")
    assert t["estado"] == "falhou" and "a página 9 não existe" in str(t), t


def test_numerar_texto_com_caractere_sem_fonte_diz_qual(contas, executor):
    t = rodar(contas, executor, "numerar_paginas", texto="✓ {n}")
    assert t["erro"]["codigo"] == "caractere_sem_fonte" and "✓" in t["erro"]["mensagem"], t


COMPRIDO = "Contrato de prestação de serviços advocatícios entre a empresa Alfa e o escritório Beta - versão final assinada"


@pytest.mark.parametrize("posicao", ["inferior_centro", "superior_direito", "inferior_esquerdo"])
def test_numerar_com_nome_comprido_nao_perde_o_numero(contas, executor, posicao):
    t = rodar(contas, executor, "numerar_paginas", nome=COMPRIDO + ".pdf", texto="{arquivo} - {n}/{total}", posicao=posicao)
    dados = saida(contas, t)
    escrito, x, _ = trechos(dados, 3)[-1]
    assert escrito.startswith("Contrato de prestação") and escrito.endswith("… - 3/3"), escrito
    from autospdf import medida_texto
    assert x >= 0 and x + medida_texto.largura(escrito, 12, "helvetica") <= 595, (x, escrito)
    assert any("encurtado" in a for a in t["resultado"]["conferencia"]["avisos"]), t


def test_numerar_que_nao_cabe_nem_sem_o_nome_diz_em_quais_paginas(contas, executor):
    """Uma etiqueta no meio de folhas A4: o documento é numerado, e o aviso diz onde o texto sai cortado."""
    from pypdf import PdfWriter

    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(TRES)))
    w.insert_blank_page(60, 40, 1)
    b = io.BytesIO()
    w.write(b)
    t = rodar(contas, executor, "numerar_paginas", b.getvalue(), nome="Etiquetas.pdf", texto="{arquivo} fl. {n} de {total}")
    (aviso,) = t["resultado"]["conferencia"]["avisos"]
    assert "página 2" in aviso and "cortado" in aviso, aviso
    assert textos(saida(contas, t))[3].endswith("Etiquetas fl. 4 de 4")   # a folha pequena não encurta o nome nas outras


# ------------------------------------------------------------------ 2. Bates
def _bates(contas, executor, documentos: list[bytes], estado: str = "concluido", **params) -> dict:
    ana = contas["ana"]
    ids = [ana.enviar(f"Prova {i}.pdf", d).json()["versao_atual"]["id"] for i, d in enumerate(documentos, 1)]
    r, t = ana.operar("bates_varios", ids, executor, **params)
    assert r.status_code == 202, r.text
    assert t["estado"] == estado, t
    return t


def _conteudos(contas, t: dict) -> list[bytes]:
    return [contas["ana"].get(f"/api/v1/versoes/{s['versao_id']}/conteudo").content for s in t["resultado"]["saidas"]]


def test_bates_com_posicao_fonte_tamanho_e_margem_continua_a_contagem(contas, executor):
    t = _bates(contas, executor, [TRES, sinteticos.anexo()], prefixo="DOC-", digitos=4, inicio=7, posicao="superior_direito",
               fonte="courier", tamanho=14, margem="large")
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["proximo"] == 11
    assert [(i["primeiro"], i["ultimo"], i["paginas"]) for i in c["intervalos"]] == [("DOC-0007", "DOC-0009", 3), ("DOC-0010", "DOC-0010", 1)]
    um, dois = _conteudos(contas, t)
    assert ["DOC-0007" in textos(um)[0], "DOC-0008" in textos(um)[1], "DOC-0009" in textos(um)[2], "DOC-0010" in textos(dois)[0]] == [True] * 4
    _, x, y = next(x for x in trechos(um, 2) if "DOC-" in x[0])
    assert x > 595 / 2 and y > 842 - 90  # no alto, à direita, a 54 pt da borda
    assert any("Courier" in f for f in fontes(um, 2))


def test_bates_sem_as_opcoes_novas_sai_como_antes(contas, executor, monkeypatch):
    from autospdf.adaptadores.pdfcraft import PdfCraft

    pedidos = []
    original = PdfCraft.numerar_bates
    monkeypatch.setattr(PdfCraft, "numerar_bates", lambda self, docs, **k: pedidos.append(k) or original(self, docs, **k))
    um, = _conteudos(contas, _bates(contas, executor, [TRES]))
    assert set(pedidos[0]) == {"prefixo", "sufixo", "digitos", "inicio"}
    _, x, y = next(x for x in trechos(um, 1) if "000001" in x[0])
    assert 250 < x < 330 and y == pytest.approx(36, abs=12)  # ao centro, embaixo
    assert "Helvetica" in " ".join(fontes(um, 1))


def test_bates_que_nao_cabe_na_folha_e_recusado_antes_de_numerar(contas, executor):
    """O código cortado na borda não identifica nada, e a conferência só lê o texto, que existe mesmo fora da folha."""
    comprido = {"prefixo": "PROCESSO-000000000000000-ESCRITORIO-", "tamanho": 30}
    t = _bates(contas, executor, [sinteticos.anexo(), TRES], "falhou", **comprido)
    assert t["erro"]["codigo"] == "codigo_nao_cabe" and "documento 1" in t["erro"]["mensagem"] and "página 1" in t["erro"]["mensagem"], t["erro"]
    from autospdf import medida_texto
    largura = medida_texto.largura(comprido["prefixo"] + "000001", 100, "helvetica") / 100
    cabe, passa = int(595 / largura), int(842 / largura)   # a maior letra com que o código cabe na folha em pé, e na deitada
    assert cabe + 1 < passa
    _bates(contas, executor, [TRES], **{**comprido, "tamanho": cabe})
    _bates(contas, executor, [TRES], "falhou", **{**comprido, "tamanho": passa})
    t = _bates(contas, executor, [girada(90)], **{**comprido, "tamanho": passa})   # na página girada, a largura é a de como ela aparece
    (_, m), = [x for x in matrizes(_conteudos(contas, t)[0], 1) if x[0].startswith("PROCESSO")]
    assert m[5] >= 0 and m[5] + passa * largura <= 842 + 1, m


def test_bates_com_estilo_pelo_servico_verificador(verificador):
    from autospdf.verificador import ClienteVerificador

    url, token, tmp, _ = verificador
    r = ClienteVerificador(url, token, timeout_s=30).numerar_bates(
        [TRES, sinteticos.anexo()], prefixo="V-", sufixo="", digitos=3, inicio=1,
        estilo={"posicao": "footer_left", "fonte": "Times", "tamanho": 12, "margens": [36, 36, 72, 72]})
    assert [(a.primeiro, a.ultimo, a.paginas) for a in r] == [(1, 3, 3), (4, 4, 1)]
    assert "V-004" in textos(r[1].dados)[0] and list(tmp.iterdir()) == []


# ------------------------------------------------------------------ 3. carimbo com marcas
def _agora_em_brasilia() -> dt.datetime:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=-3)))


def test_carimbo_preenche_as_marcas_em_portugues(contas, executor):
    antes = _agora_em_brasilia()
    t = rodar(contas, executor, "carimbo_texto", nome="Ofício @date 1.pdf", paginas="2-3",
              texto="Recebido em {data} às {hora}\nFls. {pagina} de {total}\n{arquivo} @date {outra} a@@b")
    um, dois, tres = textos(saida(contas, t))
    assert um == "Folha 1"
    hoje = {antes.strftime("%d/%m/%Y"), _agora_em_brasilia().strftime("%d/%m/%Y")}
    linhas = dois.split("\n")[1:]
    assert re.fullmatch(r"Recebido em (\S+) às \d\d:\d\d", linhas[0]) and linhas[0].split()[2] in hoje
    assert linhas[1] == "Fls. 2 de 3" and tres.split("\n")[2] == "Fls. 3 de 3"
    assert linhas[2] == "Ofício @date 1 @date {outra} a@@b"   # o que a pessoa escreveu, e o nome do arquivo, saem como estão
    assert t["resultado"]["conferencia"]["estado"] == "conferida"


def test_carimbo_sem_marcas_continua_literal(contas, executor):
    t = rodar(contas, executor, "carimbo_texto", texto="@page_number {Data} {}", paginas="1")
    assert textos(saida(contas, t))[0].endswith("@page_number {Data} {}")


def test_a_tela_oferece_os_textos_prontos():
    from tela_simulada import executar
    from test_z_opcoes_tela import ABRIR

    texto = esquema("carimbo_texto")["texto"]
    assert texto["modelos"] == ["Recebido em {data} às {hora}", "Protocolado em {data}", "Cópia", "Confidencial", "Minuta de {data}", "Fls. {pagina}"]
    executar(ABRIR + """
      const c = campo("texto"), botoes = c.campo.todos("button");
      assert.deepEqual(botoes.map((b) => b.textContent.trim()), parametros[0].modelos);
      assert.ok(botoes.every((b) => b.type === "button"));   // não podem enviar o formulário
      botoes[1].disparar("click");
      assert.equal(c.ler(), "Protocolado em {data}");""", [texto])


# ------------------------------------------------------------------ 4. carimbo onde a pessoa marcar
def matrizes(dados: bytes, pagina: int) -> list[tuple[str, tuple[float, ...]]]:
    """Cada trecho com a matriz dele na página: (a, b, c, d, x, y)."""
    achados: list[tuple[str, tuple[float, ...]]] = []

    def ver(texto, cm, tm, _fonte, _tamanho):
        if texto.strip():
            a, b, c, d, e, f = tm
            achados.append((texto.strip(), (a * cm[0] + b * cm[2], a * cm[1] + b * cm[3], c * cm[0] + d * cm[2], c * cm[1] + d * cm[3],
                                            e * cm[0] + f * cm[2] + cm[4], e * cm[1] + f * cm[3] + cm[5])))

    PdfReader(io.BytesIO(dados)).pages[pagina - 1].extract_text(visitor_text=ver)
    return achados


def girada(rotacao: int, recorte: tuple[int, int, int, int] | None = None) -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import RectangleObject

    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(TRES)))
    for p in w.pages:
        if recorte:
            p.cropbox = RectangleObject(recorte)
        p.rotate(rotacao)
    saida_ = io.BytesIO()
    w.write(saida_)
    return saida_.getvalue()


def _carimbar(contas, executor, entrada: bytes = TRES, **params) -> dict:
    return rodar(contas, executor, "carimbo_texto", entrada, posicao="personalizada", paginas="1", tamanho=20, **params)


DESCE, LINHA = 0.293 * 20, 1.362 * 20  # da fonte do carimbo: quanto ela desce abaixo da linha de base e a altura de uma linha


def test_carimbo_onde_marcado_o_canto_de_baixo_do_texto_fica_no_ponto(contas, executor):
    t = _carimbar(contas, executor, texto="Cópia\nConfidencial", x=100, y=200)
    novos = matrizes(saida(contas, t), 1)[1:]
    assert [n[0] for n in novos] == ["Cópia", "Confidencial"]
    assert [round(n[1][4]) for n in novos] == [100, 100]
    assert [n[1][5] for n in novos] == [pytest.approx(200 + DESCE + LINHA, abs=0.5), pytest.approx(200 + DESCE, abs=0.5)]
    assert not t["resultado"]["conferencia"].get("avisos")


def test_carimbo_onde_marcado_nao_sai_da_pagina_e_avisa(contas, executor):
    t = _carimbar(contas, executor, texto="Protocolado em 01/01/2000", x=590, y=840)
    (_, m), = matrizes(saida(contas, t), 1)[1:]
    nucleo = rodar(contas, executor, "carimbo_texto", paginas="1", tamanho=20, texto="Protocolado em 01/01/2000", posicao="9", margem="small")
    direita = matrizes(saida(contas, nucleo), 1)[-1][1][4]   # encostado à direita pelo próprio núcleo: dele sai a largura do texto
    largura = 595 - 0.02 * (595 + 842) / 2 - direita
    assert m[4] == pytest.approx(595 - largura, abs=0.6) and m[5] == pytest.approx(842 - 1.069 * 20, abs=0.6)
    assert any("deslocado" in a for a in t["resultado"]["conferencia"]["avisos"])


@pytest.mark.parametrize("params, diz", [({"texto": "Recebido no protocolo geral", "x": 0, "y": 0, "tamanho": 200}, "não cabe"),
                                         ({"texto": "Cópia", "x": 10}, "x e y")])
def test_carimbo_onde_marcado_que_nao_da_para_fazer_e_erro(contas, executor, params, diz):
    t = rodar(contas, executor, "carimbo_texto", posicao="personalizada", paginas="1", **{"tamanho": 20, **params})
    assert t["estado"] == "falhou" and diz in t["erro"]["mensagem"], t


def test_carimbo_onde_marcado_segue_a_pagina_como_ela_aparece(contas, executor):
    """Página girada e recortada: x e y são os da página que a pessoa vê, e as linhas continuam uma embaixo da outra para quem lê."""
    t = _carimbar(contas, executor, girada(90, (20, 30, 520, 730)), texto="Cópia\nConfidencial", x=100, y=50)
    novos = [n for n in matrizes(saida(contas, t), 1) if n[0] in ("Cópia", "Confidencial")]
    assert [n[0] for n in novos] == ["Cópia", "Confidencial"]
    for (_, m), v in zip(novos, (50 + DESCE + LINHA, 50 + DESCE)):
        assert m[:2] == pytest.approx((0, 1), abs=1e-3)                                # sobe junto com a página: lê-se em pé
        assert (m[4], m[5]) == pytest.approx((520 - v, 30 + 100), abs=0.6)            # u=100 vira altura; v vira distância da direita


@pytest.mark.parametrize("angulo", [30, 90, 180, -90])
def test_carimbo_onde_marcado_inclinado_continua_dentro_da_pagina(contas, executor, angulo):
    import math

    t = _carimbar(contas, executor, texto="Recebido em 01/01/2000\nFls. 3", x=0, y=0, rotacao=angulo)
    c, s = math.cos(math.radians(angulo)), math.sin(math.radians(angulo))
    for texto, m in matrizes(saida(contas, t), 1)[1:]:
        largura = 20 * 0.45 * min(len(texto), 22)   # folga: menor que a linha desenhada (o leitor pode juntar as duas num trecho)
        for u, v in ((0, 0), (largura, 0), (0, 14), (largura, 14)):
            assert -1 <= m[4] + u * c - v * s <= 596 and -1 <= m[5] + u * s + v * c <= 843, (angulo, texto, m)


def test_carimbo_na_grade_nao_muda(contas, executor):
    op = catalogo.OPERACOES["carimbo_texto"]
    p = validar_parametros(op, {"texto": "a"})
    assert p["posicao"] == "3" and p["margem"] == "medium" and "x" not in p
    assert [o["valor"] for o in esquema("carimbo_texto")["posicao"]["opcoes"]] == [*"123456789", "personalizada"]


@pytest.mark.parametrize("posicao, canto", [("1", ("esquerda", "alto")), ("9", ("direita", "baixo")), ("5", ("meio", "meio"))])
def test_carimbo_na_grade_segue_a_pagina_girada_e_recortada(contas, executor, posicao, canto):
    """O núcleo conta o canto na folha sem o giro nem o recorte: o carimbo saía deitado, em outro canto, ou fora do que se vê."""
    recorte = (20, 30, 520, 730)
    largura, altura = 700, 500   # girada um quarto, a página recortada aparece deitada
    t = rodar(contas, executor, "carimbo_texto", girada(90, recorte), paginas="1", tamanho=20, texto="Cópia", posicao=posicao)
    (_, m), = [n for n in matrizes(saida(contas, t), 1) if n[0] == "Cópia"]
    assert m[:2] == pytest.approx((0, 1), abs=1e-3)   # lê-se em pé
    u, v = m[5] - 30, 520 - m[4]
    margem, texto = 0.035 * (largura + altura) / 2, 20 * 2.65
    assert {"esquerda": abs(u - margem) < 1, "direita": abs(u + texto + margem - largura) < 6, "meio": abs(u + texto / 2 - largura / 2) < 6}[canto[0]], (u, v)
    assert {"alto": abs(v - (altura - margem)) < 1, "baixo": 0 < v < 60, "meio": abs(v - altura / 2) < 30}[canto[1]], (u, v)


def test_carimbo_na_grade_vai_junto_nas_paginas_comuns_e_certo_na_girada():
    from pypdf import PdfWriter

    from autospdf import imagem_cor
    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(TRES)))
    w.pages[1].rotate(90)
    b = io.BytesIO()
    w.write(b)
    op = catalogo.OPERACOES["carimbo_texto"]
    params = validar_parametros(op, {"texto": "a\nb"})
    pedidos = [dict(campos) for campos, _ in imagem_cor.chamadas(op, b.getvalue(), params)]
    assert [(p["pageNumbers"], p["position"], p["rotation"], p["stampText"]) for p in pedidos] == [("1,3", "3", "0.0", "a\nb"), ("2", "5", "90", "a\nb")]
    assert list(params["_ancoras"]) == [2] and len(params["_ancoras"][2]) == 2   # um lugar por linha, só na página girada


def test_carimbo_em_paginas_de_muitos_tamanhos_vai_numa_chamada_so(contas, executor):
    """Cada folha digitalizada sai do aparelho com uma medida, e giradas: uma chamada por medida seria uma por página."""
    from pypdf import PdfWriter

    from autospdf import imagem_cor
    w = PdfWriter()
    for i in range(60):
        w.add_blank_page(400 + i, 600 + 2 * i).rotate(90)
    b = io.BytesIO()
    w.write(b)
    op = catalogo.OPERACOES["carimbo_texto"]
    assert len(imagem_cor.chamadas(op, b.getvalue(), validar_parametros(op, {"texto": "Cópia"}))) == 1
    dados = saida(contas, rodar(contas, executor, "carimbo_texto", b.getvalue(), texto="Cópia", tamanho=20))
    for n in (1, 60):
        (_, m), = matrizes(dados, n)
        largura, altura = 600 + 2 * (n - 1), 400 + n - 1
        margem = 0.035 * (largura + altura) / 2
        assert (m[5], m[4]) == pytest.approx((largura - margem - 20 * 2.65, margem), abs=6), n   # em pé, no canto de cima à direita


@pytest.mark.parametrize("params, avisa", [({"texto": "Recebido no protocolo geral do escritório em {data} às {hora}", "tamanho": 30}, True), ({"texto": "Cópia"}, False),
                                           ({"texto": "Confidencial", "posicao": "7", "tamanho": 60}, False), ({"texto": "Confidencial", "tamanho": 60}, True)])
def test_carimbo_na_grade_que_passa_da_borda_avisa(contas, executor, params, avisa):
    """Na posição pronta o núcleo não olha se o texto cabe: comprido demais, ou de letra grande no alto, ele sai cortado."""
    c = rodar(contas, executor, "carimbo_texto", paginas="2-3", **params)["resultado"]["conferencia"]
    assert any("cortado nas páginas 2 e 3" in a for a in c.get("avisos", [])) is avisa, c


def test_na_tela_o_clique_no_visualizador_serve_ao_carimbo():
    from tela_simulada import executar

    executar("""
      await import(new URL("ferramentas.js", web));
      No.prototype.after = function (x) { x.pai = this.pai; this.pai.filhos.splice(this.pai.filhos.indexOf(this) + 1, 0, x); };   // o DOM de mentira não tem
      const { app, estado } = base, painel = new No("div");
      estado.operacoes = [JSON.parse(process.argv[2])];
      estado.ferramenta = "carimbo_texto";
      app.painelFerramentas(painel);
      const entre = (rotulo) => painel.todos("label").find((l) => l.textContent.startsWith(rotulo)).todos().find((x) => ["input", "select"].includes(x.tag));
      assert.equal(app.posicaoAssinatura(), null);
      entre("Posição").value = "personalizada";
      painel.todos("textarea")[0].value = "Cópia\\nConfidencial";
      app.definirPosicaoAssinatura({ pagina: 2, x: 100.04, y: 200 });
      assert.deepEqual([entre("Distância da borda esquerda").value, entre("Distância da borda inferior").value], ["100", "200"]);
      const p = app.posicaoAssinatura();
      assert.ok(p.carimbo && p.paginas === "todas" && p.x === 100 && p.altura > 60 && p.previa.proporcao > 1, JSON.stringify(p));
      let vezes = 0;
      app.desenharSobreposicoes = () => { vezes++; };
      const paginas = entre("Páginas"), form = painel.todos("form")[0];
      paginas.value = "2,3";
      for (const f of form.ouvintes.input) f({ target: paginas });
      assert.ok(vezes === 1 && app.posicaoAssinatura().paginas === "2,3");   // a prévia só aparece nas páginas pedidas, e muda com elas""", catalogo.OPERACOES["carimbo_texto"].esquema())


# ------------------------------------------------------------------ 5. carimbo com QR Code
DIVISORIA = "https://stirlingpdf.com"  # o conteúdo que o separador do núcleo reconhece ao ler a página desenhada


def quadrado_do_qr(dados: bytes, pagina: int) -> tuple[float, float, float]:
    """Canto inferior esquerdo e lado do fundo branco do QR desenhado na página."""
    from pypdf.generic import ContentStream

    leitor = PdfReader(io.BytesIO(dados))
    x = y = 0.0
    for operandos, operador in ContentStream(leitor.pages[pagina - 1].get_contents(), leitor).operations:
        if operador == b"cm":
            x, y = x + float(operandos[4]), y + float(operandos[5])
        elif operador == b"Q":
            x = y = 0.0
        elif operador == b"re" and float(operandos[2]) == float(operandos[3]) and float(operandos[2]) > 30:
            return x, y, float(operandos[2])
    raise AssertionError("sem QR na página")


def test_o_qr_carimbado_e_lido_por_quem_le_qr_de_verdade(contas, executor, estado):
    """O núcleo desenha cada página e procura o QR nela: só separa o arquivo se conseguir ler o que foi carimbado."""
    t = rodar(contas, executor, "carimbo_qr", conteudo=DIVISORIA, paginas="2", tamanho=130)   # o separador só acha a partir de ~115 pt
    dados = saida(contas, t)
    assert t["resultado"]["conferencia"]["estado"] == "conferida" and t["resultado"]["conferencia"]["paginas"] == [2]
    partes = estado.stirling.chamar("/api/v1/misc/auto-split-pdf", [("a.pdf", dados)], {}).conteudo
    with zipfile.ZipFile(io.BytesIO(partes)) as z:
        assert [textos(z.read(n)) for n in sorted(z.namelist())] == [["Folha 1"], ["Folha 3"]]


def test_o_qr_vai_para_o_canto_pedido_nas_paginas_pedidas_e_so_nelas(contas, executor):
    t = rodar(contas, executor, "carimbo_qr", conteudo="Autos nº 0001 @date", paginas="1,3", posicao="superior_esquerdo", tamanho=80, margem="large")
    dados = saida(contas, t)
    margem = 0.05 * (595 + 842) / 2
    for pagina in (1, 3):
        assert quadrado_do_qr(dados, pagina) == pytest.approx((margem, 842 - margem - 80, 80), abs=0.1)
        assert textos(dados)[pagina - 1] == f"Folha {pagina}"   # o conteúdo do código não vira texto solto na página
    assert PdfReader(io.BytesIO(dados)).pages[1].get_contents().get_data() == PdfReader(io.BytesIO(TRES)).pages[1].get_contents().get_data()


def test_o_qr_fica_no_canto_da_pagina_como_ela_aparece(contas, executor):
    t = rodar(contas, executor, "carimbo_qr", girada(90, (20, 30, 520, 730)), conteudo="x", paginas="1", posicao="inferior_direito", tamanho=60, margem="small")
    x, y, lado = quadrado_do_qr(saida(contas, t), 1)
    margem = 0.02 * (700 + 500) / 2   # visível e girada: 700 de largura por 500 de altura
    # girada 90°, o canto de baixo à direita de quem lê é o de cima à direita da própria página
    assert (x, y, lado) == pytest.approx((520 - margem - 60, 730 - margem - 60, 60), abs=0.1)


def test_o_qr_recebe_o_conteudo_como_escrito():
    from autospdf import imagem_cor

    op = catalogo.OPERACOES["carimbo_qr"]
    (campos, anexos_), = imagem_cor.chamadas(op, TRES, validar_parametros(op, {"conteudo": "a@b @date {pagina}"}))
    c = dict(campos)
    assert c["stampType"] == "qr" and c["stampText"] == "a@@b @@date {pagina}" and c["pageNumbers"] == "1,2,3" and not anexos_
    assert c["position"] == "9" and c["fontSize"] == "100.0"


@pytest.mark.parametrize("conteudo, diz", [("   ", "conteúdo"), ("ç" * 501, "longo"), ("@" * 500 + "", None), ("中" * 400, "longo")])
def test_o_qr_recusa_o_que_nao_cabe(conteudo, diz):
    op = catalogo.OPERACOES["carimbo_qr"]
    if diz is None:
        assert validar_parametros(op, {"conteudo": conteudo})["conteudo"] == conteudo
    else:
        with pytest.raises(ParametroInvalido, match=diz):
            validar_parametros(op, {"conteudo": conteudo})


def test_o_qr_maior_que_a_pagina_e_erro_e_miudo_demais_avisa(contas, executor):
    pequena = sinteticos.montar_pdf([sinteticos.Pagina().texto(10, 100, "Folha", 12)], "Pequena")
    from pypdf import PdfWriter
    from pypdf.generic import RectangleObject

    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(pequena)))
    w.pages[0].mediabox = RectangleObject((0, 0, 200, 150))
    b = io.BytesIO()
    w.write(b)
    t = rodar(contas, executor, "carimbo_qr", b.getvalue(), conteudo="x", tamanho=180)
    assert t["estado"] == "falhou" and "não cabe" in t["erro"]["mensagem"], t
    t = rodar(contas, executor, "carimbo_qr", conteudo="0123456789" * 45, tamanho=40, paginas="1")
    assert any("leitura pode falhar" in a for a in t["resultado"]["conferencia"]["avisos"]), t


def test_o_qr_sai_tambem_na_folha_em_branco(contas, executor):
    """A folha sem conteúdo nenhum: o núcleo grava o desenho sozinho, e não como mais um trecho."""
    from pypdf import PdfWriter

    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(TRES)))
    w.insert_blank_page(595, 842, 1)
    b = io.BytesIO()
    w.write(b)
    t = rodar(contas, executor, "carimbo_qr", b.getvalue(), conteudo="https://exemplo.invalid", paginas="1-2")
    assert t["estado"] == "concluido", t
    assert quadrado_do_qr(saida(contas, t), 2) == pytest.approx(quadrado_do_qr(saida(contas, t), 1), abs=0.5)


# ------------------------------------------------------------------ 6. imagem girada
def _logo() -> str:
    import zlib

    linhas = b"".join(b"\0" + bytes([90]) * 120 for _ in range(40))
    partes = ((b"IHDR", (120).to_bytes(4, "big") + (40).to_bytes(4, "big") + b"\x08\0\0\0\0"), (b"IDAT", zlib.compress(linhas)), (b"IEND", b""))
    png = b"\x89PNG\r\n\x1a\n" + b"".join(len(c).to_bytes(4, "big") + t + c + zlib.crc32(t + c).to_bytes(4, "big") for t, c in partes)
    return base64.b64encode(png).decode()


def cantos_da_imagem(dados: bytes, pagina: int) -> tuple[float, float, float, float]:
    """Retângulo que a imagem carimbada ocupa na página (x0, y0, x1, y1), pelas matrizes do próprio desenho."""
    from pypdf.generic import ContentStream

    leitor = PdfReader(io.BytesIO(dados))
    atual, pilha = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), []
    for operandos, operador in ContentStream(leitor.pages[pagina - 1].get_contents(), leitor).operations:
        if operador == b"q":
            pilha.append(atual)
        elif operador == b"Q":
            atual = pilha.pop()
        elif operador == b"cm":
            a, b, c, d, e, f = (float(v) for v in operandos)
            A, B, C, D, E, F = atual
            atual = (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D, e * A + f * C + E, e * B + f * D + F)
        elif operador == b"Do":
            a, b, c, d, e, f = atual
            xs, ys = zip(*((a * u + c * v + e, b * u + d * v + f) for u in (0, 1) for v in (0, 1)))
            return min(xs), min(ys), max(xs), max(ys)
    raise AssertionError("sem imagem na página")


def _por_imagem(contas, executor, **params) -> dict:
    return rodar(contas, executor, "adicionar_imagem", imagem=_logo(), paginas="2", altura=50, **params)   # 150 × 50 pt


MARGEM = 0.035 * (595 + 842) / 2


@pytest.mark.parametrize("rotacao, posicao, largura, altura", [(90, "inferior_direito", 50, 150), (180, "inferior_direito", 150, 50),
                                                              (-90, "superior_esquerdo", 50, 150), (90, "centro", 50, 150)])
def test_imagem_girada_fica_no_canto_pedido(contas, executor, rotacao, posicao, largura, altura):
    t = _por_imagem(contas, executor, rotacao=rotacao, posicao=posicao)
    x0, y0, x1, y1 = cantos_da_imagem(saida(contas, t), 2)
    esperado = {"inferior_direito": (595 - MARGEM - largura, MARGEM), "superior_esquerdo": (MARGEM, 842 - MARGEM - altura),
                "centro": ((595 - largura) / 2, (842 - altura) / 2)}[posicao]
    assert (x0, y0, x1 - x0, y1 - y0) == pytest.approx((*esperado, largura, altura), abs=0.1)
    assert not t["resultado"]["conferencia"].get("avisos")


@pytest.mark.parametrize("rotacao", [30, 0])
def test_imagem_que_passaria_da_folha_e_puxada_para_dentro_com_aviso(contas, executor, rotacao):
    t = _por_imagem(contas, executor, rotacao=rotacao, posicao="personalizada", x=1000, y=1000)
    x0, y0, x1, y1 = cantos_da_imagem(saida(contas, t), 2)
    assert (x1, y1) == pytest.approx((595, 842), abs=0.1) and x0 >= 0 and y0 >= 0
    assert any("deslocada" in a for a in t["resultado"]["conferencia"]["avisos"]), t


def test_imagem_girada_que_nao_cabe_na_folha_e_erro(contas, executor):
    t = rodar(contas, executor, "adicionar_imagem", imagem=_logo(), altura=220, rotacao=90)   # 660 × 220: em pé ocupa 220 de largura por 660 de altura
    assert t["estado"] == "concluido", t
    t = rodar(contas, executor, "adicionar_imagem", imagem=_logo(), altura=200, rotacao=45)   # 600 × 200 a 45°: 566 de largura, cabe
    assert t["estado"] == "concluido", t
    t = rodar(contas, executor, "adicionar_imagem", imagem=_logo(), altura=220, rotacao=45)
    assert t["estado"] == "falhou" and "não cabe" in t["erro"]["mensagem"], t


@pytest.mark.parametrize("giro, recorte, onde, esperado", [
    (0, (50, 100, 450, 800), {"posicao": "personalizada", "x": 20, "y": 30}, (70, 130, 220, 180)),
    (90, None, {"posicao": "personalizada", "x": 20, "y": 30}, (595 - 80, 20, 595 - 30, 170)),
    (180, (50, 100, 450, 800), {"posicao": "personalizada", "x": 20, "y": 30}, (450 - 170, 800 - 80, 450 - 20, 800 - 30)),
    (270, (50, 100, 450, 800), {"posicao": "personalizada", "x": 20, "y": 30}, (80, 800 - 170, 130, 800 - 20)),
    (90, (50, 100, 450, 800), {"posicao": "superior_esquerdo"}, (50 + 19.25, 100 + 19.25, 50 + 69.25, 100 + 169.25)),
    (0, (50, 100, 450, 800), {"posicao": "inferior_direito", "rotacao": 90}, (450 - 19.25 - 50, 100 + 19.25, 450 - 19.25, 100 + 169.25)),
], ids=["recortada", "girada", "de cabeça para baixo", "girada para a esquerda", "canto", "canto com rotação"])
def test_a_imagem_segue_a_pagina_como_ela_aparece(contas, executor, giro, recorte, onde, esperado):
    """O núcleo conta da folha inteira, sem o giro: a imagem saía deitada, em outro canto, ou fora do que se vê."""
    t = rodar(contas, executor, "adicionar_imagem", girada(giro, recorte), imagem=_logo(), paginas="2", altura=50, **onde)   # 150 × 50 pt
    assert cantos_da_imagem(saida(contas, t), 2) == pytest.approx(esperado, abs=0.1)
    assert not t["resultado"]["conferencia"].get("avisos")


def test_imagem_sem_rotacao_vai_como_antes():
    from autospdf import imagem_cor

    op = catalogo.OPERACOES["adicionar_imagem"]
    for extra in ({}, {"rotacao": 0}):
        (campos, _), = imagem_cor.chamadas(op, TRES, validar_parametros(op, {"imagem": _logo(), **extra}))
        c = dict(campos)
        assert c["rotation"] == "0" and c["position"] == "9" and c["customMargin"] == "medium" and "overrideX" not in c


# ------------------------------------------------------------------ 7. remover comentários e marcações
def anotada(*tipos: str) -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, RectangleObject, TextStringObject

    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(TRES)))
    lista = ArrayObject()
    for t in tipos:
        a = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/" + t),
                              NameObject("/Rect"): RectangleObject((100, 100, 200, 130)), NameObject("/Contents"): TextStringObject("conteúdo")})
        if t == "Link":
            a[NameObject("/A")] = DictionaryObject({NameObject("/S"): NameObject("/URI"), NameObject("/URI"): TextStringObject("https://exemplo.invalid")})
        if t == "Widget":
            a[NameObject("/FT")], a[NameObject("/T")] = NameObject("/Tx"), TextStringObject("campo")
        lista.append(w._add_object(a))
    w.pages[0][NameObject("/Annots")] = lista
    if "Widget" in tipos:
        w._root_object[NameObject("/AcroForm")] = DictionaryObject({NameObject("/Fields"): ArrayObject(
            [r for r in lista if r.get_object()["/Subtype"] == "/Widget"])})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def anotacoes_de(dados: bytes) -> list[str]:
    return [str(a.get_object()["/Subtype"])[1:] for p in PdfReader(io.BytesIO(dados)).pages for a in p.get("/Annots") or []]


def test_remover_comentarios_tira_as_marcacoes_e_deixa_links_e_campos(contas, executor):
    entrada = anotada("Text", "Highlight", "Link", "FreeText", "Widget", "Stamp", "Ink")
    t = rodar(contas, executor, "remover_anotacoes", entrada)
    dados = saida(contas, t)
    assert sorted(anotacoes_de(dados)) == ["Link", "Widget"] and textos(dados) == textos(TRES)
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["anotacoes_removidas"] == 5 and not c.get("avisos"), c
    assert c["observacoes"] == ["Saíram 5 comentários e marcações. Links e campos de formulário ficaram."]


def test_remover_comentarios_avisa_do_que_fica_na_pagina(contas, executor):
    t = rodar(contas, executor, "remover_anotacoes", anotada("Square", "FileAttachment", "Redact"))
    assert sorted(anotacoes_de(saida(contas, t))) == ["FileAttachment", "Redact"]
    c = t["resultado"]["conferencia"]
    assert c["observacoes"] == ["Saiu 1 comentário ou marcação. Links e campos de formulário ficaram."]
    assert any("Excluir anexos" in a for a in c["avisos"]) and any("tarja" in a for a in c["avisos"]), c


@pytest.mark.parametrize("fica, aviso", [("FileAttachment", "anexo"), ("Redact", "tarja")])
def test_remover_informacao_oculta_so_dos_comentarios_diz_o_que_fica(contas, executor, fica, aviso):
    """O anexo preso à página e a tarja por aplicar não são comentários: ficam, e o resultado não é jogado fora por causa deles."""
    t = rodar(contas, executor, "remover_informacao_oculta", anotada("Text", fica, "Link"), categorias=["comments"])
    assert sorted(anotacoes_de(saida(contas, t))) == sorted([fica, "Link"])
    assert any(aviso in a for a in t["resultado"]["conferencia"]["avisos"]), t


def test_remover_comentarios_sem_nada_a_tirar_e_erro(contas, executor):
    t = rodar(contas, executor, "remover_anotacoes", anotada("Link"))
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "nada_a_remover", t


# ------------------------------------------------------------------ 8. separar fotos
def _digitalizacao() -> bytes:
    """Uma folha com duas “fotos”: uma grande e um recibo pequeno."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 800, " ", 8)], "Folha"))))
    desenho = DecodedStreamObject()
    desenho.set_data(b"0.2 0.3 0.4 rg 200 340 200 120 re f 80 680 40 40 re f")
    w.pages[0][NameObject("/Contents")] = w._add_object(desenho)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _fotos_de(contas, executor, **params) -> list[list[int]]:
    t = rodar(contas, executor, "separar_fotos", _digitalizacao(), **params)
    assert t["estado"] == "concluido", t
    return t["resultado"]["conferencia"]["dimensoes"]


def test_separar_fotos_contorno_minimo_ignora_as_pecas_pequenas(contas, executor):
    assert len(_fotos_de(contas, executor)) == 2
    assert len(_fotos_de(contas, executor, contorno_minimo=60000)) == 1   # o recibo de 40 × 40 pt tem perto de 28 mil pixels


def test_separar_fotos_borda_apara_cada_foto(contas, executor):
    sem, padrao, com = (sorted(_fotos_de(contas, executor, **p)) for p in ({"borda": 0}, {}, {"borda": 30}))
    assert [[a - b for a, b in zip(x, y)] for x, y in zip(sem, padrao)] == [[2, 2], [2, 2]]     # o padrão do núcleo apara 1 px
    assert [[a - b for a, b in zip(x, y)] for x, y in zip(sem, com)] == [[60, 60], [60, 60]]


def test_separar_fotos_nao_perde_a_foto_pequena_por_causa_do_aparo(contas, executor):
    """O recibo de 40 pt tem 167 pixels de lado: aparando 40 de cada lado ficam 87, e ele continua sendo uma foto."""
    assert len(_fotos_de(contas, executor, borda=40)) == 2


def test_separar_fotos_sem_nada_diz_qual_opcao_mexer(contas, executor):
    t = rodar(contas, executor, "separar_fotos", _digitalizacao(), contorno_minimo=10_000_000)
    assert t["estado"] == "falhou" and "“Ignorar contornos menores que”" in t["erro"]["mensagem"], t
    t = rodar(contas, executor, "separar_fotos", sinteticos.montar_pdf([sinteticos.Pagina()], "Vazia"))
    assert t["estado"] == "falhou" and "Ignorar contornos" not in t["erro"]["mensagem"] and "tolerância" in t["erro"]["mensagem"], t


# ------------------------------------------------------------------ 9. cores para a gráfica (CMYK)
GS = os.environ.get("AUTOSPDF_TESTE_GS") or shutil.which("gs") or shutil.which("gswin64c") or ""


def _em_rgb() -> bytes:
    """Uma folha com texto, um quadrado vermelho, um contorno azul e uma imagem RGB."""
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 760, "Folha alfa", 24)], "Cores"))))
    p = w.pages[0]
    imagem = DecodedStreamObject()
    imagem.set_data(bytes([200, 30, 30]) * 100)
    imagem.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"), NameObject("/Width"): NumberObject(10),
                   NameObject("/Height"): NumberObject(10), NameObject("/ColorSpace"): NameObject("/DeviceRGB"), NameObject("/BitsPerComponent"): NumberObject(8)})
    p["/Resources"].get_object()[NameObject("/XObject")] = DictionaryObject({NameObject("/I1"): w._add_object(imagem)})
    desenho = DecodedStreamObject()
    desenho.set_data(b"1 0 0 rg 100 100 50 50 re f 0 0 1 RG 3 w 200 200 50 50 re S q 100 0 0 100 300 300 cm /I1 Do Q")
    p[NameObject("/Contents")] = ArrayObject([p.raw_get("/Contents"), w._add_object(desenho)])
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _nucleo_de_cores(executor, monkeypatch, responder) -> list[dict]:
    """O núcleo local não tem Ghostscript e responde 403: só a chamada de cores é trocada por `responder(pdf) -> pdf`."""
    original, pedidos = executor.stirling.chamar, []

    def chamar(endpoint, arquivos, campos, **extra):
        if endpoint != "/api/v1/misc/replace-invert-pdf":
            return original(endpoint, arquivos, campos, **extra)
        pedidos.append(dict(campos))
        return SimpleNamespace(conteudo=responder(arquivos[0][1]))

    monkeypatch.setattr(executor.stirling, "chamar", chamar)
    return pedidos


def test_converter_para_cmyk_com_o_ghostscript_como_o_nucleo_o_chama(contas, executor, monkeypatch, tmp_path):
    if not GS:
        pytest.skip("Ghostscript não encontrado (AUTOSPDF_TESTE_GS)")

    def ghostscript(pdf: bytes) -> bytes:   # os mesmos argumentos do ColorSpaceConversionStrategy do núcleo
        (tmp_path / "a.pdf").write_bytes(pdf)
        subprocess.run([GS, "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.5", "-dPDFSETTINGS=/prepress", "-dNOPAUSE", "-dQUIET", "-dBATCH",
                        "-sProcessColorModel=DeviceCMYK", "-sColorConversionStrategy=CMYK", "-sColorConversionStrategyForImages=CMYK",
                        f"-sOutputFile={tmp_path / 'b.pdf'}", str(tmp_path / "a.pdf")], check=True, timeout=60)
        return (tmp_path / "b.pdf").read_bytes()

    pedidos = _nucleo_de_cores(executor, monkeypatch, ghostscript)
    t = rodar(contas, executor, "cores", _em_rgb(), modo="cmyk")
    dados = saida(contas, t)
    assert pedidos == [{"replaceAndInvertOption": "COLOR_SPACE_CONVERSION"}]
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["texto_pesquisavel"] and not c.get("avisos"), c
    assert any("gráfica" in o for o in c["observacoes"]) and textos(dados) == ["Folha alfa"]


def test_converter_para_cmyk_avisa_quando_sobra_rgb(contas, executor, monkeypatch):
    _nucleo_de_cores(executor, monkeypatch, lambda pdf: pdf)
    t = rodar(contas, executor, "cores", _em_rgb(), modo="cmyk")
    assert t["resultado"]["conferencia"]["avisos"] == ["Ainda há cor em RGB na página 1. Confira com a gráfica antes de imprimir."], t


# ------------------------------------------------------------------ 10. portfólio com outros arquivos
def _portfolio(contas, executor, outros: dict[str, bytes] | None = None):
    ana = contas["ana"]
    vid = ana.enviar("Planilha.pdf", TRES).json()["versao_atual"]["id"]
    params = {} if outros is None else {"outros_arquivos": [{"nome": n, "conteudo": base64.b64encode(d).decode()} for n, d in outros.items()]}
    r, t = ana.operar("criar_portfolio", [vid], executor, **params)
    return r, t


def test_portfolio_leva_outros_arquivos_do_computador(contas, executor):
    outros = {"Cálculo nº 1.xlsx": b"planilha" * 100, "audiência.mp3": b"ID3" + bytes(5 * 1024 * 1024), "Planilha.pdf": sinteticos.peticao()}
    r, t = _portfolio(contas, executor, outros)
    assert r.status_code == 202, r.text
    dados = saida(contas, t)
    vid = t["resultado"]["saidas"][0]["versao_id"]
    lista = contas["ana"].get(f"/api/v1/versoes/{vid}/anexos").json()["anexos"]
    nomes = sorted(a["nome"] for a in lista)
    assert nomes == sorted(["Planilha.pdf", "Cálculo nº 1.xlsx", "audiência.mp3", "Planilha (2).pdf"])
    for a in lista:
        conteudo = contas["ana"].get(f"/api/v1/versoes/{vid}/anexos/{a['numero']}").content
        assert conteudo == (TRES if a["nome"] == "Planilha.pdf" else outros["Planilha.pdf" if a["nome"] == "Planilha (2).pdf" else a["nome"]]), a
    capa = " ".join(PdfReader(io.BytesIO(dados)).pages[0].extract_text().split())
    assert "4 documentos" in capa and "Cálculo nº 1.xlsx" in capa
    assert "audiência" not in str(t["parametros"]) and "Cálculo" not in str(t["parametros"])   # nomes e conteúdo não ficam no trabalho


def test_portfolio_recusa_programa_e_excesso_de_outros_arquivos(contas, executor):
    r, _ = _portfolio(contas, executor, {"instalar.exe": b"MZ"})
    assert r.status_code == 422 and "programas" in r.text, r.text
    r, _ = _portfolio(contas, executor, {"grande.bin": bytes(16 * 1024 * 1024)})
    assert r.status_code == 422 and "15 MB" in r.text, r.text[:300]


def test_na_tela_os_outros_arquivos_do_portfolio_sao_opcionais():
    from tela_simulada import executar

    executar("""
      await import(new URL("campos.js", web));
      await import(new URL("ferramentas.js", web));
      const { app, estado } = base, painel = new No("div");
      estado.operacoes = [JSON.parse(process.argv[2])];
      const p = estado.operacoes[0].parametros.find((x) => x.nome === "outros_arquivos");
      assert.equal(app.campoArquivos(p, "a").ler(), undefined);
      assert.throws(() => app.campoArquivos({ ...p, obrigatorio: true }, "b").ler(), /Escolha ao menos um arquivo/);""",
             catalogo.OPERACOES["criar_portfolio"].esquema())


# ------------------------------------------------------------------ 11. caixa de texto e desenhos
def novas(dados: bytes) -> list:
    return [a.get_object() for a in PdfReader(io.BytesIO(dados)).pages[0].get("/Annots") or []]


def _caixa_de_texto(contas, executor, texto="Conferido pela equipe", largura=0.5, altura=0.1, **params) -> dict:
    area = {"pagina": 1, "x": 0.1, "y": 0.2, "largura": largura, "altura": altura}
    return rodar(contas, executor, "anotar", tipo="caixa_texto", texto=texto, areas=[area], **params)


def test_caixa_de_texto_com_o_tamanho_de_letra_pedido(contas, executor):
    for params, tamanho in (({}, 12), ({"tamanho_letra": 24}, 24)):
        t = _caixa_de_texto(contas, executor, **params)
        (caixa,) = novas(saida(contas, t))
        assert f" {tamanho} Tf" in str(caixa["/DA"]) and not t["resultado"]["conferencia"].get("avisos"), (caixa["/DA"], t)


def test_caixa_de_texto_avisa_quando_o_texto_nao_cabe(contas, executor):
    t = _caixa_de_texto(contas, executor, "Um texto comprido que não cabe numa caixa pequena de jeito nenhum", 0.2, 0.04, tamanho_letra=30)
    assert t["estado"] == "concluido" and any("não coube" in a for a in t["resultado"]["conferencia"]["avisos"]), t


@pytest.mark.parametrize("texto, caixa, tamanho", [("palavra enorme demais", (0.5, 0.2), 72),
                                                   ("um dois tres quatro cinco seis sete oito nove dez onze doze", (0.2, 0.04), 12)])
def test_caixa_de_texto_avisa_da_linha_escrita_fora_da_caixa(contas, executor, texto, caixa, tamanho):
    """O componente escreve a última linha abaixo da borda, onde o recorte da caixa a esconde."""
    t = _caixa_de_texto(contas, executor, texto, *caixa, tamanho_letra=tamanho)
    assert t["estado"] == "concluido" and any("não coube" in a for a in t["resultado"]["conferencia"].get("avisos", [])), t


def test_o_aviso_da_caixa_cortada_usa_o_numero_de_pagina_do_documento(contas, executor, monkeypatch):
    from autospdf import recorte

    monkeypatch.setattr(recorte, "abrir", lambda dados, paginas, maximo, separar=False: recorte.Recorte(dados, paginas, maximo))
    area = {"pagina": 3, "x": 0.1, "y": 0.2, "largura": 0.2, "altura": 0.04}
    t = rodar(contas, executor, "anotar", tipo="caixa_texto", areas=[area], tamanho_letra=30,
              texto="Um texto comprido que não cabe numa caixa pequena de jeito nenhum")
    (aviso,) = t["resultado"]["conferencia"]["avisos"]
    assert "página 3" in aviso, aviso


def test_tamanho_de_letra_so_vale_na_caixa_de_texto():
    op = catalogo.OPERACOES["anotar"]
    assert "tamanho_letra" not in validar_parametros(op, {"tipo": "nota", "areas": [{"pagina": 1, "x": 0, "y": 0, "largura": 0.1, "altura": 0.1}],
                                                          "tamanho_letra": 30})


def _desenhar(contas, executor, *desenhos) -> dict:
    return rodar(contas, executor, "desenhar", desenhos=[{"pagina": 1, "cor": "#D32F2F", **d} for d in desenhos])


def test_desenhar_retangulo_e_linha_quebrada_com_opacidade_e_preenchimento(contas, executor):
    t = _desenhar(contas, executor, {"tipo": "retangulo", "pontos": [[0.5, 0.3], [0.1, 0.1]], "preenchimento": "#FFD400", "opacidade": 0.5},
                  {"tipo": "linha_quebrada", "pontos": [[0.1, 0.5], [0.3, 0.4], [0.5, 0.5], [0.7, 0.4]], "opacidade": 0.25},
                  {"tipo": "elipse", "pontos": [[0.1, 0.6], [0.3, 0.7]], "preenchimento": "#00ff00"})
    retangulo, quebrada, elipse = novas(saida(contas, t))
    assert (retangulo["/Subtype"], float(retangulo["/CA"])) == ("/Square", 0.5)
    assert [round(float(v), 3) for v in retangulo["/IC"]] == [1, 0.831, 0]
    assert [float(v) for v in retangulo["/Rect"]] == pytest.approx([59.5, 589.4, 297.5, 757.8], abs=0.1)
    assert (quebrada["/Subtype"], float(quebrada["/CA"]), len(quebrada["/Vertices"])) == ("/PolyLine", 0.25, 8)
    assert [float(v) for v in elipse["/IC"]] == [0, 1, 0] and "/CA" not in elipse
    assert textos(saida(contas, t)) == textos(TRES)


@pytest.mark.parametrize("desenho", [
    {"tipo": "linha", "pontos": [[0, 0], [1, 1]], "preenchimento": "#000000"},
    {"tipo": "retangulo", "pontos": [[0, 0], [1, 1]], "preenchimento": "preto"},
    {"tipo": "retangulo", "pontos": [[0, 0], [0.5, 0.5], [1, 1]]},
    {"tipo": "linha_quebrada", "pontos": [[0, 0]]},
    {"tipo": "elipse", "pontos": [[0, 0], [1, 1]], "opacidade": 0},
    {"tipo": "elipse", "pontos": [[0, 0], [1, 1]], "opacidade": "0.5"},
])
def test_desenho_fora_do_contrato_e_recusado(desenho):
    with pytest.raises(ParametroInvalido):
        validar_parametros(catalogo.OPERACOES["desenhar"], {"desenhos": [{"pagina": 1, "cor": "#000000", **desenho}]})


def test_desenho_sem_as_opcoes_novas_vai_como_antes():
    from autospdf import desenhos

    (d,) = desenhos.validar([{"tipo": "elipse", "pagina": 1, "cor": "#000000", "pontos": [[0, 0], [1, 1]]}])
    assert "opacidade" not in d and "preenchimento" not in d
    (feito,) = desenhos.pedido([d], {"paginas": 1, "tamanhos": [[595, 842]]}, "Ana")["desenhos"]
    assert feito["opacidade"] == 1.0 and "preenchimento" not in feito


def test_na_tela_as_formas_novas_vao_no_pedido_so_quando_marcadas():
    from tela_simulada import executar

    executar("""
      await import(new URL("desenho.js", web));
      if (!("children" in No.prototype)) Object.defineProperty(No.prototype, "children", { get() { return this.filhos; } });   // o DOM de mentira não tem
      const { app, estado } = base;
      estado.selecao = [{ documento_id: "d", versao_id: "v" }];
      app.operacaoAberta = () => ({ parametros: [{ tipo: "desenhos" }] });
      app.desenharSobreposicoes = () => {};
      app.botaoAbrirVisualizador = () => base.el("span");
      const campo = app.campoDesenhos({ opcoes: [] }, "c");
      const forma = (id) => campo.campo.todos("button").find((b) => b.textContent.includes(id));
      for (const nome of ["Retângulo", "Linha quebrada"]) assert.ok(forma(nome), nome);
      const rotulos = campo.campo.todos("label").map((l) => l.textContent).join("|");
      assert.match(rotulos, /Opacidade/);
      assert.match(rotulos, /Preencher/);""")


@pytest.mark.parametrize("op, params", [
    ("carimbo_texto", {"texto": "RECEBIDO", "posicao": "9", "cor": "#000000", "opacidade": 1}), ("adicionar_imagem", {"altura": 40}),
    ("carimbo_qr", {"conteudo": "abc", "tamanho": 72}), ("numerar_paginas", {}),
    ("bates_varios", {"prefixo": "DOC-", "tamanho": 20, "posicao": "inferior_direito"})], ids=lambda v: v if isinstance(v, str) else "")
@pytest.mark.parametrize("comandos", [b"0.5 0 0 0.5 0 0 cm q 1 g 0 0 9 9 re f", b"Q 0.5 0 0 0.5 0 0 cm 1 g 0 0 9 9 re f"], ids=["cm antes do q", "Q a mais"])
def test_o_carimbo_e_o_numero_nao_herdam_a_escala_que_a_pagina_deixou_aberta(contas, executor, estado, op, params, comandos):
    from test_e_assinatura import data_url
    from test_z_opcoes_assinaturas import com_conteudo, onde_aparece, pdf_de, png_cheio
    if op == "adicionar_imagem":
        params = {**params, "imagem": data_url(png_cheio(100, 30))}

    def onde(desenho: bytes):
        t = rodar(contas, executor, op, com_conteudo(pdf_de((595, 842, 0, None)), desenho), **params)
        return onde_aparece(estado, saida(contas, t), 1)

    assert onde(comandos) == pytest.approx(onde(b"q 1 g 0 0 9 9 re f Q"), abs=1.5)


def test_fechar_a_escala_so_mexe_em_quem_precisa_e_nao_tira_a_protecao():
    from pypdf import PdfWriter
    from pypdf.constants import UserAccessPermissions
    from test_z_opcoes_assinaturas import com_conteudo, pdf_de
    from autospdf import rubrica
    certo, aberto = (com_conteudo(pdf_de((595, 842, 0, None)), c) for c in (b"q 0 0 9 9 re f Q", b"q 0 0 9 9 re f"))
    assert rubrica.fechar(certo) is certo and rubrica.fechar(b"nao e pdf") == b"nao e pdf"
    novo = PdfReader(io.BytesIO(rubrica.fechar(aberto)))
    assert rubrica.niveis(novo.pages[0].get_contents().get_data()) == (0, 0)
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(aberto)))
    w.encrypt("", "dona-9", permissions_flag=UserAccessPermissions.PRINT, algorithm="AES-256")
    b = io.BytesIO()
    w.write(b)
    assert rubrica.fechar(b.getvalue()) == b.getvalue(), "sem isto, o Bates numeraria um PDF que proíbe alteração"
