"""As opções das ferramentas de assinatura, da comparação e dos relatórios: o efeito no PDF que sai, conferido no núcleo de verdade."""

from __future__ import annotations

import io
import struct
import zlib

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, BooleanObject, DictionaryObject, FloatObject, NameObject, NumberObject, TextStringObject

from autospdf import catalogo, rubrica, sinteticos
from autospdf.ferramentas_pdf import ErroPdf
from imagem_png import caixa_escura
from tela_simulada import executar
from test_e_assinatura import data_url, enviar, gerar_p12, importar

P = sinteticos.Pagina


def png_cheio(largura: int, altura: int) -> bytes:
    """Retângulo preto: onde ele cair na página, é onde a assinatura está."""
    def parte(tipo: bytes, dados: bytes) -> bytes:
        return struct.pack(">I", len(dados)) + tipo + dados + struct.pack(">I", zlib.crc32(tipo + dados))
    return (b"\x89PNG\r\n\x1a\n" + parte(b"IHDR", struct.pack(">IIBBBBB", largura, altura, 8, 0, 0, 0, 0))
            + parte(b"IDAT", zlib.compress(b"".join(b"\0" + b"\0" * largura for _ in range(altura)))) + parte(b"IEND", b""))


def pdf_de(*paginas) -> bytes:
    """Páginas em branco: (largura, altura, giro, CropBox ou None)."""
    w = PdfWriter()
    for largura, altura, giro, corte in paginas:
        p = w.add_blank_page(largura, altura)
        if giro:
            p[NameObject("/Rotate")] = FloatObject(giro)
        if corte:
            p[NameObject("/CropBox")] = ArrayObject([FloatObject(v) for v in corte])
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def conteudo(u, t: dict) -> bytes:
    return u.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content


def onde_aparece(estado, pdf: bytes, n: int) -> tuple[float, ...] | None:
    """O que está escuro na página exibida, em pontos: esquerda, topo, direita, base (72 pontos por polegada, um ponto por pixel)."""
    return caixa_escura(estado.stirling.imagens_paginas(pdf, n, n, 72)[0])


# ---------------------------------------------------------------------------- assinatura visual em várias páginas
VARIADAS = [(595, 842, 0, None), (842, 595, 0, None), (595, 842, 90, None), (420, 595, 180, None), (595, 842, 270, None), (595, 842, 0, (50, 100, 500, 700)),
            (595, 842, 90, (50, 100, 500, 700))]


def _exibida(largura, altura, giro, corte):
    if corte:
        largura, altura = corte[2] - corte[0], corte[3] - corte[1]
    return (altura, largura) if giro in (90, 270) else (largura, altura)


def test_a_rubrica_sai_no_canto_certo_de_cada_pagina_pedida(contas, executor, estado):
    ana = contas["ana"]
    vid = enviar(ana, "Contrato variado.pdf", pdf_de(*VARIADAS, (595, 842, 0, None)))["versao_atual"]["id"]
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png_cheio(120, 40)), paginas="1-7", posicao="inferior_direito", altura=40)
    assert t["estado"] == "concluido", t
    conf = t["resultado"]["conferencia"]
    assert conf["estado"] == "conferida" and conf["paginas_assinadas"] == "1-7" and conf["paginas"] == 8
    pdf = conteudo(ana, t)
    for n, pagina in enumerate(VARIADAS, 1):
        largura, altura = _exibida(*pagina)
        esperado = largura - 36 - 120, altura - 36 - 40, largura - 36, altura - 36
        assert onde_aparece(estado, pdf, n) == pytest.approx(esperado, abs=1.5), (n, pagina)
    assert onde_aparece(estado, pdf, 8) is None
    # a mesma imagem serve a todas as páginas: um contrato de 300 folhas não ganha 300 cópias dela
    nomes = {p["/Resources"]["/XObject"].raw_get(k).idnum for p in PdfReader(io.BytesIO(pdf)).pages[:7] for k in p["/Resources"]["/XObject"]}
    assert len(nomes) == 1


def test_pares_impares_e_o_numero_da_pagina_nao_valem_juntos(contas, executor, estado):
    ana = contas["ana"]
    vid = enviar(ana, "Cinco folhas.pdf", pdf_de(*[(595, 842, 0, None)] * 5))["versao_atual"]["id"]
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png_cheio(60, 30)), pagina=5, paginas="pares", altura=30)
    assert t["estado"] == "concluido", t
    assert t["resultado"]["conferencia"]["paginas_assinadas"] == "2, 4"
    pdf = conteudo(ana, t)
    assert [onde_aparece(estado, pdf, n) is not None for n in range(1, 6)] == [False, True, False, True, False]
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png_cheio(60, 30)), paginas="3-9")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pagina_inexistente", t


@pytest.mark.parametrize("n", [3, 6])
def test_uma_pagina_so_tambem_acerta_a_girada_e_a_cortada(contas, executor, estado, n):
    """Só com `pagina`, como antes: a posição e a prévia da tela contam a partir da página como ela aparece."""
    ana = contas["ana"]
    vid = enviar(ana, f"Uma so {n}.pdf", pdf_de(*VARIADAS))["versao_atual"]["id"]
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png_cheio(100, 50)), pagina=n, posicao="personalizada", x=70, y=90, altura=50)
    assert t["estado"] == "concluido", t
    largura, altura = _exibida(*VARIADAS[n - 1])
    assert onde_aparece(estado, conteudo(ana, t), n) == pytest.approx((70, altura - 90 - 50, 170, altura - 90), abs=1.5)
    assert t["resultado"]["conferencia"]["posicao"] == {"x": 70, "y": 90, "largura": 100, "altura": 50}


def test_o_texto_da_pagina_e_o_desenho_dela_continuam_depois_da_rubrica(contas, executor, estado):
    ana = contas["ana"]
    doc = sinteticos.montar_pdf([P().texto(72, 760, f"Folha {i}", 24) for i in range(1, 4)], "Três folhas")
    # a folha 2 deixa a escala mudada no fim do conteúdo: a rubrica não pode herdar isso
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(doc)))
    from pypdf.generic import StreamObject
    torto = StreamObject()
    torto.set_data(w.pages[1].get_contents().get_data() + b"\n0.5 0 0 0.5 0 0 cm\n")
    w.pages[1][NameObject("/Contents")] = w._add_object(torto)
    b = io.BytesIO()
    w.write(b)
    vid = enviar(ana, "Torto.pdf", b.getvalue())["versao_atual"]["id"]
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png_cheio(120, 40)), paginas="all", altura=40, posicao="inferior_esquerdo")
    assert t["estado"] == "concluido", t
    leitor = PdfReader(io.BytesIO(conteudo(ana, t)))
    assert [p.extract_text().strip() for p in leitor.pages] == ["Folha 1", "Folha 2", "Folha 3"]
    x0, y0, x1, y1 = onde_aparece(estado, conteudo(ana, t), 2)
    altura = float(leitor.pages[1].mediabox.height)
    assert (x0, y1) == pytest.approx((36, altura - 36), abs=1.5)


def com_conteudo(pdf: bytes, comandos: bytes) -> bytes:
    """O mesmo PDF com estes comandos de desenho em todas as páginas."""
    from pypdf.generic import StreamObject
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    for p in w.pages:
        novo = StreamObject()
        novo.set_data(comandos)
        p[NameObject("/Contents")] = w._add_object(novo)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


@pytest.mark.parametrize("comandos", [b"q 0.5 0 0 0.5 0 0 cm q 1 0 0 1 10 10 cm 1 g 0 0 20 20 re f", b"Q 1 g 0 0 9 9 re f Q\n0.5 0 0 0.5 0 0 cm",
                                      b"q 0.5 0 0 0.5 0 0 cm q BT 3 Tr (a Q b Q c \\) (Q) d) Tj ET % Q Q\n", b"q 1 g 0 0 9 9 re f Q"],
                         ids=["dois abertos", "fechou demais", "letra Q no texto", "certo"])
@pytest.mark.parametrize("onde", [{"paginas": "all"}, {"pagina": 1}], ids=["varias", "uma"])
def test_a_rubrica_nao_herda_a_escala_que_a_pagina_deixou_aberta(contas, executor, estado, comandos, onde):
    ana = contas["ana"]
    vid = enviar(ana, "Aberta.pdf", com_conteudo(pdf_de((595, 842, 0, None)), comandos))["versao_atual"]["id"]
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png_cheio(120, 40)), altura=40, **onde)
    assert t["estado"] == "concluido", t
    assert onde_aparece(estado, conteudo(ana, t), 1) == pytest.approx((595 - 36 - 120, 842 - 36 - 40, 595 - 36, 842 - 36), abs=1.5)


def test_a_conferencia_ve_a_escala_em_vigor_e_nao_so_a_escrita():
    antes = com_conteudo(pdf_de((595, 842, 0, None)), b"q 0.5 0 0 0.5 0 0 cm q 1 g 0 0 9 9 re f")
    onde = {"posicao": "inferior_direito", "altura": 40.0}
    certo = rubrica.aplicar(antes, _folha_com_imagem(), 3.0, [1], **onde)
    assert rubrica.conferir(antes, certo, 3.0, [1], **onde)["estado"] == "conferida"
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(certo)))   # o mesmo resultado, sem fechar o que a página deixou aberto
    for f in w.pages[0]["/Contents"]:
        if f.get_object().get_data().startswith(b"\nQ"):
            f.get_object().set_data(f.get_object().get_data().replace(b"\nQ Q Q\n", b"\nQ\n"))
    b = io.BytesIO()
    w.write(b)
    r = rubrica.conferir(antes, b.getvalue(), 3.0, [1], **onde)
    assert r["estado"] == "divergente" and "lugar" in r["motivo"], r


@pytest.mark.parametrize("conteudo_, certo", [
    (b"q 1 g Q", (0, 0)), (b"q q Q", (0, 1)), (b"Q q", (-1, 0)), (b"(q \\( q ) Tj q Q", (0, 0)), (b"(a (q q) b) Tj q", (0, 1)), (b"% q q\nq Q", (0, 0)),
    (b"/q gs /Q Do q Q", (0, 0)), (b"<71> Tj q Q", (0, 0)), (b"[(q)-5(Q)] TJ", (0, 0)),
    (b"q BI /W 4 /H 1 /BPC 8 /CS /G ID q Q q EI Q", (0, 0)), (b"BI /W 9 /H 1 /BPC 8 /CS /G ID \x00 EI\xff q q\x01 EI q", (0, 1))])
def test_os_niveis_nao_contam_o_que_e_texto_comentario_nome_ou_imagem(conteudo_, certo):
    assert rubrica.niveis(conteudo_) == certo


@pytest.mark.parametrize("corte", [(0, 0, 0, 0), (600, 900, 700, 1000)], ids=["vazio", "fora da folha"])
def test_recorte_sem_sentido_usa_a_folha_inteira_e_avisa(contas, executor, estado, certificado, corte):
    ana = contas["ana"]
    vid = enviar(ana, "Recorte ruim.pdf", pdf_de((595, 842, 0, None), (595, 842, 0, corte)))["versao_atual"]["id"]
    for t in (ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png_cheio(120, 40)), altura=40)[1],
              ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png_cheio(120, 40)), altura=40, paginas="all")[1]):
        assert t["estado"] == "concluido", t
        w = PdfWriter(clone_from=PdfReader(io.BytesIO(conteudo(ana, t))))
        del w.pages[1]["/CropBox"]   # o núcleo desenha a página com o recorte como está, e dela não sobra nada para medir
        b = io.BytesIO()
        w.write(b)
        x0, y0, x1, y1 = onde_aparece(estado, b.getvalue(), 2)
        assert (x1, y1) == pytest.approx((595 - 36, 842 - 36), abs=8), t["operacao"]
        assert any("recorte" in a and "página 2" in a for a in t["resultado"]["conferencia"]["avisos"]), t
    # com o certificado, o núcleo não põe carimbo na página que tem esse recorte: a pessoa fica sabendo o que fazer
    t = assinar(ana, executor, certificado, vid)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "recorte_sem_lugar", t
    assert "página 2" in t["erro"]["mensagem"] and "sem o carimbo" in t["erro"]["mensagem"], t["erro"]
    assert assinar(ana, executor, certificado, vid, pagina=1)["estado"] == "concluido"
    assert assinar(ana, executor, certificado, vid, visivel=False)["estado"] == "concluido"


@pytest.mark.parametrize("medidas, posicao", [((60, 50), {}), ((60, 50), {"posicao": "superior_esquerdo"}), ((60, 50), {"posicao": "personalizada", "x": 30, "y": 40}),
                                              ((400, 40), {}), ((50, 400), {})])
def test_em_folha_pequena_a_rubrica_encolhe_e_fica_dentro(contas, executor, estado, medidas, posicao):
    """Etiqueta ou tira de recibo: não cabem as margens nem a rubrica no tamanho pedido."""
    ana = contas["ana"]
    vid = enviar(ana, "Etiqueta.pdf", pdf_de((*medidas, 0, None)))["versao_atual"]["id"]
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png_cheio(120, 40)), paginas="all", **posicao)
    assert t["estado"] == "concluido", t
    p = t["resultado"]["conferencia"]["posicao"]
    assert p["x"] >= 0 and p["y"] >= 0 and p["x"] + p["largura"] <= medidas[0] + 0.1 and p["y"] + p["altura"] <= medidas[1] + 0.1, p
    assert p["largura"] == pytest.approx(3 * p["altura"], abs=0.3)
    x0, y0, x1, y1 = onde_aparece(estado, conteudo(ana, t), 1)
    assert (x1 - x0, y1 - y0) == pytest.approx((p["largura"], p["altura"]), abs=2)


def _folha_com_imagem() -> bytes:
    """O que o núcleo devolve ao preparar a imagem: uma folha com ela."""
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_de((10, 10, 0, None)))))
    from pypdf.generic import StreamObject
    img = StreamObject()
    img.set_data(b"\0")
    img.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"), NameObject("/Width"): NumberObject(1),
                NameObject("/Height"): NumberObject(1), NameObject("/BitsPerComponent"): NumberObject(8), NameObject("/ColorSpace"): NameObject("/DeviceGray")})
    w.pages[0][NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): w._add_object(img)})})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_a_conferencia_acusa_a_pagina_pedida_que_ficou_sem_rubrica():
    antes = pdf_de(*[(595, 842, 0, None)] * 3)
    lugar = {"posicao": "inferior_direito", "altura": 40.0}
    certo = rubrica.aplicar(antes, _folha_com_imagem(), 3.0, [1, 3], **lugar)
    assert rubrica.conferir(antes, certo, 3.0, [1, 3], **lugar)["estado"] == "conferida"
    faltou = rubrica.conferir(antes, certo, 3.0, [1, 2, 3], **lugar)
    assert faltou["estado"] == "divergente" and "página 2" in faltou["motivo"]
    sobrou = rubrica.conferir(antes, certo, 3.0, [1], **lugar)
    assert sobrou["estado"] == "divergente" and "página 3" in sobrou["motivo"]
    fora = rubrica.conferir(antes, certo, 3.0, [1, 3], posicao="superior_direito", altura=40.0)
    assert fora["estado"] == "divergente" and "lugar" in fora["motivo"]
    with pytest.raises(ErroPdf) as e:
        rubrica.aplicar(antes, _folha_com_imagem(), 3.0, [4], **lugar)
    assert e.value.codigo == "pagina_inexistente"


def test_o_pedido_antigo_da_assinatura_visual_continua_igual():
    op = catalogo.OPERACOES["assinatura_visual"]
    v = catalogo.validar_parametros(op, {"imagem": data_url(png_cheio(4, 4)), "pagina": 2})
    assert v["pagina"] == 2 and "paginas" not in v and v["posicao"] == "inferior_direito" and v["altura"] == 50


def test_a_previa_marca_as_paginas_que_o_texto_pede():
    executar("""
      const { paginaPedida } = base, quais = (t) => [1, 2, 3, 4, 5, 6].filter((n) => paginaPedida(t, n)).join("");
      assert.deepEqual(["all", "todas", "1,3-5", "4-", "pares", "Ímpares", "2, impares", "", "x", "3-", "1,"].map(quais), ["123456", "123456", "1345", "456", "246", "135", "1235", "", "", "3456", "1"]);""")


# ---------------------------------------------------------------------------- carimbo da assinatura digital
SENHA = "senha-carimbo-1"


@pytest.fixture(scope="module")
def certificado(contas) -> str:
    r = importar(contas["ana"], gerar_p12("Ana Carimbo", SENHA), SENHA, "Do carimbo")
    assert r.status_code == 201, r.text
    return r.json()["id"]


def assinar(u, executor, certificado: str, vid: str, **params) -> dict:
    return u.operar("assinar_certificado", [vid], executor, certificado=certificado, senha_certificado=SENHA, **params)[1]


def carimbos(pdf: bytes) -> list[tuple[int, list[float], object]]:
    """(página, retângulo, aparência) de cada campo de assinatura assinado."""
    saida = []
    for n, p in enumerate(PdfReader(io.BytesIO(pdf)).pages, 1):
        for a in p.get("/Annots") or []:
            a = a.get_object()
            if a.get("/FT") == "/Sig" and a.get("/V") is not None:
                saida.append((n, [float(v) for v in a["/Rect"]], a["/AP"]["/N"]))
    return saida


def imagens_do(forma, nivel: int = 0) -> list[tuple[int, int]]:
    """Imagens desenhadas no carimbo, também dentro das formas dele."""
    achadas = []
    xo = (forma.get("/Resources") or {}).get("/XObject") or {}
    for x in (xo[k].get_object() for k in xo):
        achadas += [(int(x["/Width"]), int(x["/Height"]))] if x["/Subtype"] == "/Image" else imagens_do(x, nivel + 1) if nivel < 5 else []
    return achadas


def com_campos_de_assinatura(*campos, giro: int = 0) -> bytes:
    """PDF de duas folhas com campos de assinatura vazios: (nome, página, retângulo)."""
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_de((595, 842, giro, None), (595, 842, giro, None)))))
    refs = ArrayObject()
    for nome, n, r in campos:
        ref = w._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Widget"), NameObject("/FT"): NameObject("/Sig"),
            NameObject("/T"): TextStringObject(nome), NameObject("/F"): NumberObject(4), NameObject("/Rect"): ArrayObject([FloatObject(v) for v in r]),
            NameObject("/P"): w.pages[n - 1].indirect_reference}))
        refs.append(ref)
        w.pages[n - 1].setdefault(NameObject("/Annots"), ArrayObject()).append(ref)
    w.root_object[NameObject("/AcroForm")] = w._add_object(DictionaryObject({NameObject("/Fields"): refs}))
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_o_carimbo_leva_o_nome_a_rubrica_ou_so_os_dados(contas, executor, estado, certificado):
    ana = contas["ana"]
    vid = enviar(ana, "Carimbos.pdf", pdf_de((595, 842, 0, None)))["versao_atual"]["id"]
    feitos = {}
    for desenho, extra in (("nome", {}), ("nada", {}), ("imagem", {"imagem_rubrica": data_url(png_cheio(90, 60))})):
        t = assinar(ana, executor, certificado, vid, desenho_carimbo=desenho, destino="novo_documento", **extra)
        assert t["estado"] == "concluido", t
        assert t["resultado"]["conferencia"]["estado"] == "conferida" and t["resultado"]["conferencia"]["pagina_carimbo"] == 1
        assert "imagem_rubrica" not in t["parametros"]
        [(n, retangulo, forma)] = carimbos(conteudo(ana, t))
        assert n == 1 and retangulo == pytest.approx([595 - 36 - 220, 36, 595 - 36, 106], abs=0.2)
        feitos[desenho] = imagens_do(forma), estado.stirling.imagens_paginas(conteudo(ana, t), 1, 1, 72)[0]
    assert feitos["imagem"][0] == [(90, 60)] and feitos["nome"][0] == feitos["nada"][0] == []
    assert feitos["nome"][1] != feitos["nada"][1]   # sem o nome em destaque, os dados ocupam o carimbo inteiro
    # sem dizer nada, o carimbo é o de antes: o nome em destaque
    r = ana.post("/api/v1/operacoes/assinar_certificado", json={"entradas": [vid],
        "parametros": {"certificado": certificado, "senha_certificado": SENHA, "desenho_carimbo": "imagem"}})
    assert r.status_code == 422 and "rubrica" in r.json()["erro"]["mensagem"].lower()
    with estado.banco.conexao() as c:
        guardados = c.execute("SELECT parametros FROM trabalhos WHERE operacao = 'assinar_certificado'").fetchall()
    assert not any("imagem_rubrica" in (g["parametros"] or {}) for g in guardados)


@pytest.mark.parametrize("n", range(1, 8))
def test_o_canto_do_carimbo_e_o_da_pagina_como_ela_aparece(contas, executor, estado, certificado, n):
    ana = contas["ana"]
    vid = enviar(ana, f"Carimbo na {n}.pdf", pdf_de(*VARIADAS))["versao_atual"]["id"]
    t = assinar(ana, executor, certificado, vid, pagina=n, posicao="superior_esquerdo")
    assert t["estado"] == "concluido", t
    x0, y0, x1, y1 = onde_aparece(estado, conteudo(ana, t), n)
    assert 36 <= x0 < 60 and x1 <= 36 + 220 + 1 and 36 <= y0 and y1 <= 36 + 70 + 1, (x0, y0, x1, y1)
    assert x1 - x0 > 2 * (y1 - y0)   # o texto sai na horizontal para quem lê


@pytest.mark.parametrize("n", [1, 3, 5, 6, 7])
def test_o_carimbo_cai_onde_a_pessoa_desenhou(contas, executor, estado, certificado, n):
    ana = contas["ana"]
    vid = enviar(ana, f"Desenhado na {n}.pdf", pdf_de(*VARIADAS))["versao_atual"]["id"]
    area = {"pagina": n, "x": 0.1, "y": 0.5, "largura": 0.5, "altura": 0.12}
    t = assinar(ana, executor, certificado, vid, posicao="area", area_carimbo=[area], desenho_carimbo="imagem", imagem_rubrica=data_url(png_cheio(100, 50)))
    assert t["estado"] == "concluido", t
    assert t["resultado"]["conferencia"]["pagina_carimbo"] == n
    largura, altura = _exibida(*VARIADAS[n - 1])
    x0, y0, x1, y1 = onde_aparece(estado, conteudo(ana, t), n)
    assert 0.1 * largura - 1 <= x0 and x1 <= 0.6 * largura + 1 and 0.5 * altura - 1 <= y0 and y1 <= 0.62 * altura + 1, (x0, y0, x1, y1)
    assert x0 < 0.35 * largura   # a rubrica fica na metade esquerda da área


def test_a_area_desenhada_e_conferida_antes_de_assinar(contas, executor, certificado):
    ana = contas["ana"]
    vid = enviar(ana, "Area ruim.pdf", pdf_de((595, 842, 0, None)))["versao_atual"]["id"]
    casos = [({"pagina": 9, "x": 0.1, "y": 0.1, "largura": 0.4, "altura": 0.1}, "pagina_inexistente"),
        ({"pagina": 1, "x": 0.1, "y": 0.1, "largura": 0.02, "altura": 0.01}, "area_pequena")]
    for area, codigo in casos:
        t = assinar(ana, executor, certificado, vid, posicao="area", area_carimbo=[area])
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == codigo, t
    r = ana.post("/api/v1/operacoes/assinar_certificado", json={"entradas": [vid], "parametros": {"certificado": certificado, "senha_certificado": SENHA, "posicao": "area"}})
    assert r.status_code == 422 and "Lugar do carimbo" in r.json()["erro"]["mensagem"]


@pytest.mark.parametrize("giro", [0, 90])
def test_assina_no_campo_que_o_pdf_ja_traz(contas, executor, estado, certificado, giro):
    ana = contas["ana"]
    pdf = com_campos_de_assinatura(("Contratante", 1, (60, 100, 260, 160)), ("Contratada", 2, (300, 100, 500, 160)), giro=giro)
    vid = enviar(ana, f"Com campos {giro}.pdf", pdf)["versao_atual"]["id"]
    lidos = ana.get(f"/api/v1/versoes/{vid}/campos").json()["campos"]
    assert [(c["nome"], c["tipo"], c["assinado"]) for c in lidos] == [("Contratante", "assinatura", False), ("Contratada", "assinatura", False)]
    t = assinar(ana, executor, certificado, vid, posicao="campo")   # há dois: a pessoa precisa dizer qual
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "campo_nao_escolhido", t
    t = assinar(ana, executor, certificado, vid, posicao="campo", campo_assinatura="Contratada")
    assert t["estado"] == "concluido", t
    saida = conteudo(ana, t)
    [(n, retangulo, _)] = carimbos(saida)
    assert n == 2 and retangulo == [300, 100, 500, 160] and t["resultado"]["conferencia"]["pagina_carimbo"] == 2
    assert "campo_assinatura" not in t["parametros"]   # o nome do campo vem do documento
    v2 = t["resultado"]["saidas"][0]["versao_id"]
    assert {c["nome"]: c["assinado"] for c in ana.get(f"/api/v1/versoes/{v2}/campos").json()["campos"]} == {"Contratante": False, "Contratada": True}
    for nome, codigo in (("Contratada", "campo_ja_assinado"), ("Testemunha", "campo_inexistente")):
        t = assinar(ana, executor, certificado, v2, posicao="campo", campo_assinatura=nome, confirmar_alteracao_assinado=True)
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == codigo, t
    t = assinar(ana, executor, certificado, v2, posicao="campo", confirmar_alteracao_assinado=True)   # sobrou um só: é ele
    assert t["estado"] == "concluido" and t["resultado"]["conferencia"]["pagina_carimbo"] == 1, t
    assert t["resultado"]["conferencia"]["assinaturas_depois"] == 2


def test_campo_sem_lugar_na_pagina_e_pdf_sem_campo_tem_recusa_clara(contas, executor, certificado):
    ana = contas["ana"]
    for nome, pdf, codigo in (("Sem campo", pdf_de((595, 842, 0, None)), "sem_campo_assinatura"),
                              ("Invisivel", com_campos_de_assinatura(("Oculto", 1, (0, 0, 0, 0))), "campo_sem_lugar"),
                              ("Fora", com_campos_de_assinatura(("Fora", 1, (500, 800, 700, 900))), "campo_sem_lugar")):
        vid = enviar(ana, f"{nome}.pdf", pdf)["versao_atual"]["id"]
        t = assinar(ana, executor, certificado, vid, posicao="campo")
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == codigo, t


def test_campo_pequeno_demais_e_assinado_com_aviso(contas, executor, certificado):
    """O campo é de quem fez o PDF: assina-se nele, mas a pessoa fica sabendo que o carimbo não dá para ler."""
    ana = contas["ana"]
    for retangulo, avisa in (((60, 100, 75, 105), True), ((60, 100, 260, 160), False)):
        vid = enviar(ana, "Campinho.pdf", com_campos_de_assinatura(("Visto", 1, retangulo)))["versao_atual"]["id"]
        t = assinar(ana, executor, certificado, vid, posicao="campo")
        assert t["estado"] == "concluido", t
        assert any("ler" in a for a in t["resultado"]["conferencia"].get("avisos", [])) is avisa, t


def test_o_pedido_antigo_de_assinatura_com_certificado_continua_igual():
    op, base_ = catalogo.OPERACOES["assinar_certificado"], {"certificado": "7f0f3c1e-0000-4000-8000-000000000001", "senha_certificado": "x"}
    v = catalogo.validar_parametros(op, {**base_, "pagina": 3, "posicao": "superior_direito"})
    assert (v["visivel"], v["pagina"], v["posicao"], v["desenho_carimbo"]) == (True, 3, "superior_direito", "nome")
    assert catalogo.validar_parametros(op, {**base_, "visivel": False, "pagina": 3, "posicao": "superior_direito"})["visivel"] is False
    v = catalogo.validar_parametros(op, base_)
    assert (v["pagina"], v["posicao"]) == (0, "inferior_direito")


def test_o_token_fica_no_mesmo_canto_da_pagina_exibida():
    """O pyHanko desenha sem olhar o giro: o carimbo fica deitado, mas do tamanho dele e no canto pedido."""
    from autospdf.trabalhos import _caixa_assinatura
    pdf = pdf_de(*VARIADAS)
    medidas = lambda n, **k: {c: float(v) for c, v in _caixa_assinatura(pdf, n, "inferior_direito", **k)}  # noqa: E731
    assert medidas(1, acompanha_giro=False) == medidas(1) == {"pageNumber": 1, "x": 339, "y": 36, "width": 220, "height": 70}
    assert medidas(3) == {"pageNumber": 3, "x": 595 - 36 - 70, "y": 842 - 36 - 220, "width": 70, "height": 220}
    assert medidas(3, acompanha_giro=False) == {"pageNumber": 3, "x": 595 - 36 - 220, "y": 842 - 36 - 70, "width": 220, "height": 70}
    assert medidas(6) == {"pageNumber": 6, "x": 500 - 36 - 220, "y": 136, "width": 220, "height": 70}


def test_carimbo_fora_do_lugar_pedido_descarta_o_resultado():
    from autospdf.trabalhos import _conferir_lugar
    antes = com_campos_de_assinatura(("A", 1, (60, 100, 260, 160)))
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(antes)))
    w.root_object["/AcroForm"]["/Fields"][0].get_object()[NameObject("/V")] = DictionaryObject()
    b = io.BytesIO()
    w.write(b)
    assert _conferir_lugar(antes, b.getvalue(), (1, [60, 100, 260, 160])) == {"pagina_carimbo": 1}
    assert _conferir_lugar(antes, b.getvalue(), (1, [60, 300, 260, 360]))["estado"] == "divergente"
    assert _conferir_lugar(antes, b.getvalue(), (2, [60, 100, 260, 160]))["estado"] == "divergente"
    assert "avisos" in _conferir_lugar(antes, antes, (1, [60, 100, 260, 160]))


def test_a_tela_do_carimbo_mostra_so_o_que_vale_com_a_posicao_escolhida():
    op = catalogo.OPERACOES["assinar_certificado"].esquema()
    parametros = [p for p in op["parametros"] if p["tipo"] != "certificado"]
    executar("""
      for (const arquivo of ["assinatura.js", "campos.js", "ferramentas.js"]) await import(new URL(arquivo, web));
      const { app, estado } = base, parametros = JSON.parse(process.argv[2]), form = new No("form"), campos = [];
      const criar = document.createElement;
      document.createElement = (t) => { const n = criar(t); n.getContext = () => new Proxy({}, { get: () => () => {}, set: () => true }); n.offsetHeight = 0; return n; };
      const pdf = { campos: [{ nome: "Contratada", rotulo: "Contratada", tipo: "assinatura", assinado: false, posicoes: [{ pagina: 2 }] },
        { nome: "Contratante", rotulo: "Contratante", tipo: "assinatura", assinado: true, posicoes: [{ pagina: 1 }] }, { nome: "Nome", rotulo: "Nome", tipo: "texto", posicoes: [] }] };
      respostas["/api/v1/versoes/v1/campos"] = pdf;
      estado.selecao = [{ documento_id: "d1", versao_id: "v1" }];
      for (const p of parametros) form.append(app.campoParametro(p, { id: "assinar_certificado" }, campos));
      app.ligarDependentes(parametros, campos, form);
      const campo = (nome) => campos.find((l) => l.nome === nome);
      const vistos = () => campos.filter((l) => !l.oculto).map((l) => l.nome).filter((n) => !["senha_certificado", "motivo", "local", "destino", "confirmar_alteracao_assinado"].includes(n)).join(" ");
      const escolher = (nome, v) => { const f = campo(nome).foco; if (f.type === "checkbox") f.checked = v; else f.value = v; form.disparar("change"); };
      assert.equal(vistos(), "visivel desenho_carimbo posicao pagina");
      assert.ok(campo("desenho_carimbo").campo.textContent.includes("CPF"));
      escolher("posicao", "area");
      assert.equal(vistos(), "visivel desenho_carimbo posicao area_carimbo");
      assert.throws(campo("area_carimbo").ler, /Desenhe/);
      escolher("posicao", "campo");
      assert.equal(vistos(), "visivel desenho_carimbo posicao campo_assinatura");
      await campo("campo_assinatura").sincronizar();
      const lista = campo("campo_assinatura").campo.todos("option");
      assert.deepEqual(lista.map((o) => [o.getAttribute("value"), o.textContent]), [["Contratada", "Contratada (página 2)"]]);
      escolher("desenho_carimbo", "imagem");
      assert.equal(vistos(), "visivel desenho_carimbo imagem_rubrica posicao campo_assinatura");
      const abas = campo("imagem_rubrica").campo.todos("button").map((b) => b.textContent);
      assert.ok(abas.includes("Desenhar") && abas.includes("Digitar"), abas.join());   // a rubrica também pode ser desenhada aqui
      escolher("visivel", false);
      assert.equal(vistos(), "visivel");""", parametros)


# ---------------------------------------------------------------------------- a imagem da assinatura, no navegador
FOTO = """
      const r = await import(new URL("rubrica.js", web));
      /** Foto de um papel: `papel(x, y)` dá a cor dele e `traco(x, y)` diz onde a caneta passou. O grão do papel é sempre o mesmo. */
      const foto = (largura, altura, papel, traco, caneta) => {
        const dados = new Uint8ClampedArray(largura * altura * 4);
        let s = 7;
        const grao = () => { s = (s * 1103515245 + 12345) % 2147483648; return (s / 2147483648 - 0.5) * 14; };
        for (let y = 0; y < altura; y++) for (let x = 0; x < largura; x++) {
          const i = (y * largura + x) * 4, g = grao(), p = papel(x, y), c = traco(x, y) ? caneta.map((v, k) => v * p[k] / 255) : p;   // a sombra escurece também a caneta
          for (let k = 0; k < 3; k++) dados[i + k] = c[k] + g;
          dados[i + 3] = 255;
        }
        return { dados, largura, altura };
      };
      const L = 320, A = 200;
      const onda = (x, y) => x >= 80 && x < 240 && Math.abs(y - (100 + 30 * Math.sin(x / 12))) < 4;
      const conta = (img, sobre) => { let papel = 0, tinta = 0, traco = 0;
        for (let y = 0; y < A; y++) for (let x = 0; x < L; x++) { const a = img.dados[(y * L + x) * 4 + 3]; if (sobre(x, y)) { traco++; if (a > 150) tinta++; } else if (a > 60) papel++; }
        return [papel, tinta / traco]; };
"""


@pytest.mark.parametrize("papel", ["(x, y) => [255, 255, 255]", "(x, y) => [226, 208, 164]", "(x, y) => { const k = 1 - 0.55 * (x / L); return [235 * k, 222 * k, 190 * k]; }",
                                   "(x, y) => (x + y > 300 ? [120, 112, 98] : [232, 225, 205])"], ids=["branco", "amarelado", "sombra gradual", "sombra marcada"])
@pytest.mark.parametrize("caneta", ["[25, 25, 30]", "[70, 95, 170]"], ids=["preta", "azul"])
def test_o_papel_some_e_o_traco_fica(papel, caneta):
    executar(FOTO + f"""
      const img = foto(L, A, {papel}, onda, {caneta});
      const [resto, tinta] = conta(r.preparar(img, {{ recortar: false }}), onda);
      assert.ok(tinta > 0.9, "o traço ficou falhado: " + tinta);
      assert.ok(resto < 0.02 * L * A, "sobrou papel: " + resto);""")


def test_recorta_as_sobras_mesmo_com_sujeira_e_com_a_mesa_aparecendo():
    executar(FOTO + """
      const suja = foto(L, A, (x, y) => (x > 300 ? [60, 40, 25] : (x === 20 && y === 20) || (x === 290 && y === 180) ? [90, 90, 90] : [235, 228, 210]), onda, [25, 25, 30]);
      const p = r.preparar(suja, {});
      assert.ok(Math.abs(p.largura - 172) <= 3 && Math.abs(p.altura - 80) <= 4, p.largura + " x " + p.altura);
      const inteira = r.preparar(suja, { recortar: false });
      assert.equal(inteira.largura, L);""")



def test_a_ponta_da_sombra_na_borda_da_foto_nao_estraga_o_recorte():
    executar(FOTO + """
      const sombra = (x, y) => x > 200 && y > 60 + (320 - x) * 1.17;      // a sombra acaba em ponta fina na borda de baixo e na da direita
      const p = r.preparar(foto(L, A, (x, y) => (sombra(x, y) ? [150, 142, 122] : [238, 230, 208]), onda, [51, 64, 143]), {});
      assert.ok(Math.abs(p.largura - 172) <= 3 && Math.abs(p.altura - 80) <= 4, p.largura + " x " + p.altura);""")

@pytest.mark.parametrize("fundo", ["transparente", "branco"])
@pytest.mark.parametrize("risco", ["y >= 145", "x < 6", "y < 4 && x > 100"], ids=["sublinhado", "haste", "risco no alto"])
def test_o_traco_reto_na_borda_continua_na_assinatura(fundo, risco):
    """Assinatura já recortada rente: o sublinhado encosta na borda e não é sombra nem pedaço de mesa."""
    executar(FOTO + f"""
      const l = 400, a = 150, dados = new Uint8ClampedArray(l * a * 4).fill(255);
      const reto = (x, y) => {risco}, letra = (x, y) => x >= 40 && x < 360 && Math.abs(y - (70 + 35 * Math.sin(x / 14))) < 2.5;
      let antes = 0;
      for (let y = 0; y < a; y++) for (let x = 0; x < l; x++) {{
        const i = (y * l + x) * 4;
        if (reto(x, y) || letra(x, y)) {{ dados[i] = dados[i + 1] = dados[i + 2] = 20; if (reto(x, y)) antes++; }} else if ("{fundo}" === "transparente") dados[i + 3] = 0;
      }}
      const p = r.preparar({{ dados, largura: l, altura: a }}, {{ recortar: false }});
      let depois = 0;
      for (let y = 0; y < a; y++) for (let x = 0; x < l; x++) if (reto(x, y) && p.dados[(y * l + x) * 4 + 3] > 100) depois++;
      assert.ok(depois > 0.8 * antes, depois + " de " + antes);""")


def test_a_beirada_grossa_sai_tambem_do_papel_ja_clareado():
    """O aplicativo do celular deixa o papel branco, mas às vezes sobra uma faixa da mesa."""
    executar(FOTO + """
      const limpa = foto(L, A, (x, y) => (x > 300 ? [60, 40, 25] : [255, 255, 255]), onda, [25, 25, 30]);
      for (let i = 0; i < limpa.dados.length; i++) if (limpa.dados[i] > 235) limpa.dados[i] = 255;
      const p = r.preparar(limpa, {});
      assert.ok(Math.abs(p.largura - 172) <= 3 && Math.abs(p.altura - 80) <= 4, p.largura + " x " + p.altura);""")


def test_a_cor_e_o_giro_da_assinatura():
    executar(FOTO + """
      const img = foto(L, A, () => [250, 250, 248], onda, [25, 25, 30]);
      const azul = r.preparar(img, { cor: "#1d3f8f" });
      let cheio = 0;
      for (let i = 0; i < azul.dados.length; i += 4) if (azul.dados[i + 3] > 200) { cheio++; assert.deepEqual([...azul.dados.slice(i, i + 3)], [0x1d, 0x3f, 0x8f]); }
      assert.ok(cheio > 500);
      const comPapel = r.preparar(img, { fundo: false, recortar: false, cor: "#1d3f8f" });     // sem tirar o fundo, o papel vira branco e só o traço muda
      assert.deepEqual([...comPapel.dados.slice(0, 4)], [255, 255, 255, 255]);
      const t = (Math.round(100 + 30 * Math.sin(100 / 12)) * L + 100) * 4;
      assert.deepEqual([...comPapel.dados.slice(t, t + 3)], [0x1d, 0x3f, 0x8f]);
      const deitada = r.preparar(img, { voltas: 1 }), depois = r.preparar(img, {});
      assert.deepEqual([deitada.largura, deitada.altura], [depois.altura, depois.largura]);
      const um = { dados: new Uint8ClampedArray([1, 1, 1, 255, 2, 2, 2, 255]), largura: 2, altura: 1 };
      assert.deepEqual([...r.girar(um, 1).dados].filter((_, i) => i % 4 === 0), [1, 2]);       // o da esquerda vai para cima
      assert.deepEqual([...r.girar(um, -2).dados].filter((_, i) => i % 4 === 0), [2, 1]);
      assert.deepEqual(r.preparar(img, { fundo: false, recortar: false }).dados, img.dados);""")


def test_png_ja_transparente_e_papel_sem_traco():
    executar(FOTO + """
      const img = foto(L, A, () => [0, 0, 0], onda, [20, 20, 20]);
      for (let y = 0; y < A; y++) for (let x = 0; x < L; x++) if (!onda(x, y)) img.dados[(y * L + x) * 4 + 3] = 0;
      const [resto, tinta] = conta(r.preparar(img, { recortar: false }), onda);
      assert.ok(tinta > 0.95 && resto === 0, resto + " " + tinta);
      assert.equal(r.preparar(foto(L, A, () => [240, 235, 220], () => false, [0, 0, 0]), {}), null);""")


@pytest.mark.parametrize("nome, sai", [("Maria da Silva e Souza", "MSS"), ("ana", "A"), ("José  dos Santos", "JS"), ("Érica Lima-Prado", "ÉLP"), ("  ", ""), ("123", "")])
def test_as_iniciais_viram_a_rubrica(nome, sai):
    executar("""
      const { iniciais } = await import(new URL("rubrica.js", web));
      assert.equal(iniciais(JSON.parse(process.argv[2])), JSON.parse(process.argv[3]));""", nome, sai)


# ---------------------------------------------------------------------------- os relatórios no papel
IMPRESSAO = """
      await import(new URL("ferramentas.js", web));
      const { app, estado } = base;
      app.garantirVersoes = async () => {};
      app.arquivoDaVersao = (v) => [...estado.disponiveis.values()].find((a) => a.versao_atual.id === v) || null;
      No.prototype.cloneNode = function () { const c = new No(this.tag, this.t); Object.assign(c, { atributos: { ...this.atributos }, className: this.className, hidden: this.hidden }); c.append(...this.filhos.map((x) => x.cloneNode(true))); return c; };
      let folha = null;
      window.print = () => { folha = document.body.filhos.find((x) => x.className === "folha-impressao"); };
      estado.disponiveis.set("d1", { nome: "contrato.pdf", documento_id: "d1", versao_atual: { id: "v1" } });
"""


def test_a_conferencia_de_assinaturas_vai_para_o_papel_com_o_aviso_e_o_cpf_escondido():
    executar(IMPRESSAO + """
      const r = JSON.parse(process.argv[2]);
      const caixa = app.resultadoTrabalho({ id: "validar_assinaturas", nome: "Validar assinaturas" }, { id: "t1", estado: "concluido", entradas: ["v1"], resultado: r });
      await botaoDe(caixa, "Imprimir ou salvar em PDF").disparar("click");
      const t = folha.textContent;
      for (const dito of ["contrato.pdf", "Conferência técnica", "não equivale", "***.456.789-**", "MARIA"]) assert.ok(t.includes(dito), dito + " | " + t);
      assert.ok(!t.includes("Imprimir ou salvar"), t);
      assert.ok(folha.todos("details").length && folha.todos("details").every((d) => d.open));   // o que está dobrado na tela sai aberto
      estado.disponiveis.clear();                               // arquivo que saiu da vista: imprime sem o nome
      app.abrirAssinaturas({ id: "t1", entradas: ["v1"], resultado: r });
      folha.remove();
      await botaoDe(document.body, "Imprimir ou salvar em PDF").disparar("click");
      assert.ok(folha.textContent.includes("MARIA") && !folha.textContent.includes("Arquivo:"), folha.textContent);""",
             {"total": 1, "aviso": "A conferência técnica não equivale à validação oficial.", "assinaturas": [
                 {"signatario": "MARIA", "valida": True, "icp": {"resultado": "icp", "classe": "assinatura", "conclusao": "Assinatura ICP-Brasil.",
                     "titular": {"nome": "MARIA", "cpf": "***.456.789-**"},
                                                                 "itens": [{"id": "integridade", "nome": "Integridade", "estado": "confirmado",
                                                                     "motivo": "O arquivo não mudou."}]}}]})


def test_o_relatorio_de_inspecao_vai_para_o_papel():
    executar(IMPRESSAO + """
      respostas["/api/v1/trabalhos/t1/relatorio"] = { titulo: "Propriedades do PDF", secoes: [{ titulo: "Geral", itens: [["Páginas", 3]] },
        { titulo: "Fontes", tabela: { colunas: ["Nome"], linhas: [["Arial"]] } }, { titulo: "Script", codigo: "app.alert(1)" }] };
      app.abrirRelatorioInspecao({ id: "t1", entradas: ["v1"] });
      await esperar();
      await botaoDe(document.body, "Imprimir ou salvar em PDF").disparar("click");
      const t = folha.textContent;
      for (const dito of ["Propriedades do PDF", "contrato.pdf", "Conferência técnica", "Arial", "app.alert(1)"]) assert.ok(t.includes(dito), dito + " | " + t);""")


def test_desfazer_tira_so_o_ultimo_traco():
    executar("""
      let riscos = [];
      const ctx = { scale() {}, beginPath() {}, arc() {}, fill() {}, moveTo() {}, lineTo() {}, quadraticCurveTo() {}, drawImage() {}, putImageData() {},
        clearRect() { riscos = []; }, stroke() { riscos.push([this.strokeStyle, this.lineWidth]); },
        getImageData: (x, y, w, h) => { const data = new Uint8ClampedArray(w * h * 4); if (riscos.length) data[403] = 255; return { data }; } };
      const criar = document.createElement;
      document.createElement = (t) => Object.assign(criar(t), { getContext: () => ctx, toDataURL: () => "data:image/png;base64," + "AAAA".repeat(riscos.length), setPointerCapture() {},
        getBoundingClientRect: () => ({ left: 0, top: 0, width: 600, height: 200 }) });
      globalThis.ImageData = class {};
      const { app } = await import(new URL("assinatura.js", web)).then(() => base);
      const c = app.campoImagemAssinatura({ nome: "imagem", rotulo: "Assinatura", obrigatorio: true }, "x");
      const tela = c.campo.todos("canvas")[0], desfazer = botaoDe(c.campo, "Desfazer traço");
      const mover = (tipo, x) => tela.ouvintes[tipo].forEach((f) => f({ clientX: x, clientY: 50, pointerId: 1, pointerType: "pen", button: 0, preventDefault() {} }));
      const riscar = (x) => { mover("pointerdown", x); mover("pointermove", x + 10); mover("pointermove", x + 20); mover("pointerup", x + 20); };
      assert.ok(desfazer.disabled);
      riscar(10);
      const grossa = c.campo.todos("input").find((i) => i.value === "3.8");
      grossa.checked = true; await grossa.disparar("change");
      riscar(100);
      assert.deepEqual(riscos.map((r) => r[1]), [2.6, 2.6, 3.8, 3.8]);
      await desfazer.disparar("click");
      assert.deepEqual(riscos.map((r) => r[1]), [2.6, 2.6]);        // o primeiro continua com a espessura dele
      assert.ok(c.ler());
      await desfazer.disparar("click");
      assert.equal(riscos.length, 0);
      assert.throws(c.ler, /Desenhe a assinatura/);
      assert.ok(desfazer.disabled);""")


# ---------------------------------------------------------------------------- comparar a aparência
def com_desenho(pdf: bytes, n: int, comandos: str) -> bytes:
    """O mesmo PDF com algo desenhado por cima da página `n`: o texto dele não muda."""
    from pypdf.generic import DecodedStreamObject
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    pagina = w.pages[n - 1]
    novo = DecodedStreamObject()
    antes = pagina.get_contents()
    novo.set_data(b"q " + (antes.get_data() if antes is not None else b"") + b" Q " + comandos.encode())
    pagina[NameObject("/Contents")] = w._add_object(novo)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def digitalizado(tons) -> bytes:
    """Uma folha A4 que é só uma foto em tons de cinza, 595 x 842: sem texto nenhum."""
    from pypdf.generic import DecodedStreamObject
    w = PdfWriter()
    p = w.add_blank_page(595, 842)
    img = DecodedStreamObject()
    img.set_data(bytes(tons(x, y) for y in range(842) for x in range(595)))
    img.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"), NameObject("/Width"): NumberObject(595),
                NameObject("/Height"): NumberObject(842), NameObject("/BitsPerComponent"): NumberObject(8), NameObject("/ColorSpace"): NameObject("/DeviceGray")})
    p[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): w._add_object(img)})})
    c = DecodedStreamObject()
    c.set_data(b"q 595 0 0 842 0 0 cm /Im0 Do Q")
    p[NameObject("/Contents")] = w._add_object(c)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def comparar(u, executor, a: bytes, b: bytes, **params) -> tuple[dict, dict]:
    va, vb = (enviar(u, f"{n}.pdf", x)["versao_atual"]["id"] for n, x in (("Versao A", a), ("Versao B", b)))
    _, t = u.operar("comparar", [va, vb], executor, **params)
    assert t["estado"] == "concluido", t
    return t["resultado"]["comparacao"]["resumo"], u.get(f"/api/v1/trabalhos/{t['id']}/relatorio").json()


CONTRATO = sinteticos.montar_pdf([P().texto(72, 760, f"Clausula {i}. O contratante paga o valor ajustado.", 12).texto(72, 700, "Prazo de 10 dias.", 11) for i in (1,
    2, 3)], "Contrato")


def test_a_aparencia_mostra_o_carimbo_que_o_texto_nao_ve(contas, executor):
    ana = contas["ana"]
    carimbado = com_desenho(CONTRATO, 2, "0.2 0.2 0.6 rg 350 60 180 50 re f")
    resumo, _ = comparar(ana, executor, CONTRATO, carimbado)
    assert resumo == {"paginas_a": 3, "paginas_b": 3, "iguais": 3, "alteradas": 0, "sem_texto": 0}      # como antes
    resumo, rel = comparar(ana, executor, CONTRATO, carimbado, modo="aparencia")
    assert resumo == {"modo": "aparencia", "paginas_a": 3, "paginas_b": 3, "iguais": 2, "alteradas": 1}
    assert [p["estado"] for p in rel["paginas"]] == ["igual", "alterada", "igual"]
    (area,), parte = rel["paginas"][1]["areas"], rel["paginas"][1]["parte"]
    altura = float(PdfReader(io.BytesIO(CONTRATO)).pages[1].mediabox.height)
    assert area == pytest.approx([350, altura - 110, 530, altura - 60], abs=6)
    assert parte == pytest.approx(180 * 50 / (float(PdfReader(io.BytesIO(CONTRATO)).pages[1].mediabox.width) * altura), rel=0.25)


@pytest.mark.parametrize("desenho", ["0.93 g 200 300 200 100 re f", "0 G 0.6 w 100 400 m 160 440 l 200 395 l 260 450 l S"], ids=["carimbo quase branco", "rubrica fina"])
def test_a_aparencia_pega_o_carimbo_claro_e_o_traco_fino(contas, executor, desenho):
    _, rel = comparar(contas["ana"], executor, CONTRATO, com_desenho(CONTRATO, 1, desenho), modo="aparencia")
    assert [p["estado"] for p in rel["paginas"]] == ["alterada", "igual", "igual"]
    assert len(rel["paginas"][0]["areas"]) == 1


@pytest.mark.parametrize("antes, depois", [("10 dias", "18 dias"), ("R$ 1.234,56", "R$ 1.234,58"), ("R$ 5,00", "R$ 5.00"), ("sim, aceita", "sim aceita")])
def test_a_aparencia_pega_a_troca_de_um_sinal_so(estado, antes, depois):
    from autospdf import aparencia
    def imagem(frase):
        pdf = sinteticos.montar_pdf([P().texto(72, 760, "O contratante paga o valor ajustado na forma da clausula 2.", 11).texto(72, 700, f"Fica ajustado: {frase}.", 9)], "C")
        return aparencia.ler_png(estado.stirling.imagens_paginas(pdf, 1, 1, aparencia.DPI, cinza=True)[0])
    parte, areas, fora_do_lugar = aparencia.diferencas(imagem(antes), imagem(depois))
    assert len(areas) == 1 and not fora_do_lugar, areas
    assert 0 < parte < 0.005


def test_a_pagina_inteira_meio_ponto_para_o_lado_nao_vira_um_mar_de_diferencas(contas, executor):
    """O mesmo contrato gerado por outro programa: nada mudou, e o relatório diz que ali ele enxerga menos."""
    ana = contas["ana"]
    def folha(dx, carimbo=""):
        linhas = P()
        for k in range(12):
            linhas.texto(72 + dx, 760 - 24 * k + dx, f"Clausula {k}. O contratante paga o valor ajustado na forma prevista.", 12)
        pdf = sinteticos.montar_pdf([linhas], "C")
        return com_desenho(pdf, 1, carimbo) if carimbo else pdf
    resumo, rel = comparar(ana, executor, folha(0), folha(0.35), modo="aparencia")
    assert rel["paginas"][0]["estado"] == "igual" and rel["paginas"][0]["fora_do_lugar"] and "pode escapar" in resumo["aviso"], rel
    _, rel = comparar(ana, executor, folha(0), folha(0.35, "0 0 0.5 rg 350 100 120 40 re f"), modo="aparencia")
    assert len(rel["paginas"][0]["areas"]) == 1


def test_documento_digitalizado_comprimido_de_novo_e_com_uma_palavra_a_mais(contas, executor):
    ana = contas["ana"]
    grao = lambda x, y, k: (x * 7919 + y * 104729 * k) % 17 - 8                                          # noqa: E731
    letra = lambda x, y: 60 < x < 500 and 100 < y < 700 and y % 20 < 8 and (x // 5) % 3                  # noqa: E731
    base = digitalizado(lambda x, y: (40 if letra(x, y) else 235) + grao(x, y, 1))
    de_novo = digitalizado(lambda x, y: (40 if letra(x, y) else 235) + grao(x, y, 3))
    mexido = digitalizado(lambda x, y: (40 if letra(x, y) or (300 < x < 360 and 740 < y < 752 and x % 5 < 3) else 235) + grao(x, y, 3))
    assert comparar(ana, executor, base, de_novo, modo="aparencia")[0]["alteradas"] == 0
    resumo, rel = comparar(ana, executor, base, mexido, modo="aparencia")
    assert resumo["alteradas"] == 1
    (area,) = rel["paginas"][0]["areas"]
    assert area == pytest.approx([300, 740, 360, 752], abs=7)


def _folha_com_ruido(semente: int, ruido: int, extra=lambda x, y: 0, papel: int = 232) -> tuple[int, int, bytes]:
    """Folha digitalizada em pontos, com letras finas e o grão do aparelho, sempre diferente. `extra(x, y)`: quanto escurecer ali. No papel que o
    aparelho já deixou branco (255), o grão só aparece nas letras."""
    import random
    largura, altura = 400, 560
    grao = random.Random(semente).randbytes(largura * altura)
    letra = lambda x, y: 40 < x < 340 and 60 < y < 460 and y % 14 < 6 and (x // 4) % 3 == 1   # noqa: E731
    return largura, altura, bytes(max(0, min(255, (45 if letra(x, y) else papel) - extra(x, y) + grao[y * largura + x] % (2 * ruido + 1) - ruido))
                                  for y in range(altura) for x in range(largura))


@pytest.mark.parametrize("papel", [232, 255])
@pytest.mark.parametrize("ruido", [3, 6, 7, 8, 14])
def test_o_grao_da_digitalizacao_nao_e_mudanca(ruido, papel):
    from autospdf import aparencia
    assert aparencia.diferencas(_folha_com_ruido(1, ruido, papel=papel), _folha_com_ruido(2, ruido, papel=papel))[1] == []


@pytest.mark.parametrize("papel", [232, 255])
@pytest.mark.parametrize("ruido", [0, 6, 14])
def test_a_rubrica_aparece_mesmo_com_o_grao(ruido, papel):
    from autospdf import aparencia
    risco = lambda x, y: 200 if 220 <= x < 300 and abs(y - 500 - (x - 260) // 4) < 2 else 0   # noqa: E731
    _, areas, _ = aparencia.diferencas(_folha_com_ruido(1, ruido, papel=papel), _folha_com_ruido(2, ruido, risco, papel))
    assert len(areas) == 1 and areas[0] == pytest.approx((220, 488, 300, 512), abs=9), areas


@pytest.mark.parametrize("papel", [232, 255])
@pytest.mark.parametrize("ruido", [0, 6])
def test_o_carimbo_claro_aparece_mesmo_com_o_grao(ruido, papel):
    from autospdf import aparencia
    carimbo = lambda x, y: 24 if 60 <= x < 160 and 480 <= y < 520 else 0   # noqa: E731
    _, areas, _ = aparencia.diferencas(_folha_com_ruido(1, ruido, papel=papel), _folha_com_ruido(2, ruido, carimbo, papel))
    assert len(areas) == 1 and areas[0] == pytest.approx((60, 480, 160, 520), abs=9), areas


def test_pagina_inserida_e_pagina_de_outro_tamanho(contas, executor):
    ana = contas["ana"]
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(CONTRATO)))
    w.insert_page(PdfReader(io.BytesIO(sinteticos.montar_pdf([P().texto(72, 500, "Aditivo", 20)], "x"))).pages[0], 1)
    w.pages[3].rotate(90)
    b = io.BytesIO()
    w.write(b)
    _, rel = comparar(ana, executor, CONTRATO, b.getvalue(), modo="aparencia")
    assert [(p["pagina_a"], p["pagina_b"], p["estado"]) for p in rel["paginas"]] == [(1, 1, "igual"), (None, 2, "somente_b"), (2, 3, "igual"), (3, 4, "alterada")]
    assert rel["paginas"][3]["tamanhos"][0] == rel["paginas"][3]["tamanhos"][1][::-1]


def test_a_area_que_mudou_acompanha_a_pagina_girada_e_cortada(contas, executor):
    pdf = pdf_de((595, 842, 90, (50, 100, 500, 700)))
    _, rel = comparar(contas["ana"], executor, pdf, com_desenho(pdf, 1, "0 g 60 110 40 20 re f"), modo="aparencia")
    # girada um quarto para a direita: o canto de baixo à esquerda da folha aparece no alto, à esquerda
    assert rel["paginas"][0]["areas"][0] == pytest.approx([10, 10, 30, 50], abs=6)


def test_arquivo_grande_vai_ao_nucleo_so_com_as_paginas_da_vez(contas, executor, monkeypatch):
    from autospdf import trabalhos
    from autospdf.adaptadores.stirling import Stirling
    monkeypatch.setattr(trabalhos, "MAX_INTEIRO_APARENCIA", 0)
    pedidos, de_verdade = [], Stirling.imagens_paginas

    def espiar(self, dados, inicio, fim, dpi, **k):
        pedidos.append((PdfReader(io.BytesIO(dados)).get_num_pages(), inicio, fim))
        return de_verdade(self, dados, inicio, fim, dpi, **k)
    monkeypatch.setattr(Stirling, "imagens_paginas", espiar)
    muitas = sinteticos.montar_pdf([P().texto(72, 760, f"Folha {i}", 20) for i in range(1, 11)], "Dez")
    resumo, rel = comparar(contas["ana"], executor, muitas, com_desenho(muitas, 10, "0 g 100 100 60 60 re f"), modo="aparencia")
    assert pedidos == [(8, 1, 8), (8, 1, 8), (2, 1, 2), (2, 1, 2)]
    assert [p["pagina"] for p in rel["paginas"] if p["estado"] != "igual"] == [10]
    assert "aviso" not in resumo                     # a página separada leva as anotações, com ou sem desenho próprio: nada a avisar


def test_o_que_passa_do_limite_de_paginas_e_dito(contas, executor, monkeypatch):
    from autospdf import aparencia
    monkeypatch.setattr(aparencia, "MAX_PAGINAS", 2)
    resumo, rel = comparar(contas["ana"], executor, CONTRATO, CONTRATO, modo="aparencia")
    assert len(rel["paginas"]) == 2 and resumo["nao_comparadas"] == 1 and "ficaram de fora" in resumo["aviso"]


@pytest.mark.parametrize("filtro", range(5))
def test_o_leitor_de_png_entende_os_cinco_filtros(filtro):
    from autospdf import aparencia
    largura, altura = 7, 5
    pontos = bytes((x * 37 + y * 91) % 256 for y in range(altura) for x in range(largura))
    cru, acima = b"", bytes(largura)
    for y in range(altura):
        linha = pontos[y * largura:(y + 1) * largura]
        saida = bytearray()
        for x, v in enumerate(linha):
            e, c, d = (linha[x - 1] if x else 0), acima[x], (acima[x - 1] if x else 0)
            paeth = min((e, c, d), key=lambda q: (abs(e + c - d - q), (e, c, d).index(q)))
            saida.append((v - (0, e, c, (e + c) // 2, paeth)[filtro]) % 256)
        cru += bytes([filtro]) + saida
        acima = linha
    def parte(tipo, dados):
        return struct.pack(">I", len(dados)) + tipo + dados + struct.pack(">I", zlib.crc32(tipo + dados))
    png = b"\x89PNG\r\n\x1a\n" + parte(b"IHDR", struct.pack(">IIBBBBB", largura, altura, 8, 0, 0, 0, 0)) + parte(b"IDAT", zlib.compress(cru)) + parte(b"IEND", b"")
    assert aparencia.ler_png(png) == (largura, altura, pontos)
    for ruim in (b"GIF89a", png[:40], png.replace(b"\x08\x00\x00\x00\x00", b"\x08\x02\x00\x00\x00", 1), png.replace(struct.pack(">II", 7, 5), struct.pack(">II", 70000, 70000))):
        with pytest.raises(aparencia.ImagemInesperada):
            aparencia.ler_png(ruim)


def test_o_relatorio_da_aparencia_poe_as_duas_paginas_lado_a_lado():
    executar("""
      await import(new URL("ferramentas.js", web));
      const { app, estado } = base, pedidas = [];
      app.garantirVersoes = async () => {}; app.arquivoDaVersao = () => null;
      app.paginaComDestaque = (versao, pagina, areas) => { pedidas.push([versao, pagina, areas.length]); return new No("div"); };
      respostas["/api/v1/trabalhos/t1/relatorio"] = { modo: "aparencia", resumo: { aviso: "Faltou uma." }, paginas: [
        { pagina: 1, pagina_a: 1, pagina_b: 1, estado: "igual", areas: [] },
        { pagina: 2, pagina_a: 2, pagina_b: 2, estado: "alterada", parte: 0.034, areas: [[1, 2, 3, 4], [5, 6, 7, 8]], areas_a_mais: 3, fora_do_lugar: true },
        { pagina: 3, pagina_a: null, pagina_b: 3, estado: "somente_b", areas: [] },
        { pagina: 4, pagina_a: 3, pagina_b: 4, estado: "alterada", areas: [], tamanhos: [[595, 842], [842, 595]] }] };
      app.abrirRelatorio({ id: "t1", entradas: ["va", "vb"], resultado: {} });
      await esperar();
      const texto = document.body.textContent;
      for (const dito of ["Faltou uma.", "perto de 3% da página, em 5 lugares", "os 2 maiores", "pode escapar", "Esta página não existe neste arquivo", "de 210 × 297 mm para 297 × 210 mm"]) assert.ok(texto.includes(dito), dito + " | " + texto);
      assert.deepEqual(pedidas, [["va", 2, 2], ["vb", 2, 2], ["vb", 3, 0], ["va", 3, 0], ["vb", 4, 0]]);
      const caixa = document.body.todos("input")[0];
      caixa.checked = false; await caixa.disparar("change");
      assert.ok(pedidas.some(([, p]) => p === 1));""")


# ---------------------------------------------------------------------------- clarear ou escurecer a digitalização
def folha_digitalizada(estado, cor=None, *, texto="", jpeg=False, espaco=None, decode=None) -> bytes:
    """Uma folha com um degrau por tom, de 0 a 255, em 16 colunas, e o texto invisível do OCR por cima. `cor(tom)`: os três canais."""
    from pypdf.generic import DecodedStreamObject, StreamObject
    largura, altura = 160, 226
    pontos = bytes(v for _ in range(altura) for x in range(largura) for v in ((x // 10 * 17,) if cor is None else cor(x // 10 * 17)))
    w = PdfWriter()
    p = w.add_blank_page(595, 842)
    img = DecodedStreamObject()
    img.set_data(pontos)
    nome = "/DeviceGray" if cor is None else "/DeviceRGB"
    img.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"), NameObject("/Width"): NumberObject(largura),
                NameObject("/Height"): NumberObject(altura), NameObject("/BitsPerComponent"): NumberObject(8), NameObject("/ColorSpace"): espaco or NameObject(nome)})
    if decode:
        img[NameObject("/Decode")] = ArrayObject([NumberObject(v) for v in decode])
    fonte = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    p[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): w._add_object(img)}),
                                                    NameObject("/Font"): DictionaryObject({NameObject("/F1"): fonte})})
    c = StreamObject()
    c.set_data(f"q 595 0 0 842 0 0 cm /Im0 Do Q BT 3 Tr /F1 12 Tf 72 700 Td ({texto}) Tj ET".encode())
    p[NameObject("/Contents")] = w._add_object(c)
    b = io.BytesIO()
    w.write(b)
    if not jpeg:
        return b.getvalue()
    foto = estado.stirling.chamar("/api/v1/convert/pdf/img", [("a.pdf", b.getvalue())], {
        "imageFormat": "jpg", "singleOrMultiple": "single", "pageNumbers": "1", "dpi": "100", "colorType": "color", "includeAnnotations": "true"}).conteudo
    i = 2
    while foto[i + 1] not in (0xC0, 0xC2):
        i += 2 + int.from_bytes(foto[i + 2:i + 4], "big")
    img = StreamObject()
    img._data = foto
    img.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(int.from_bytes(foto[i + 7:i + 9], "big")),
                NameObject("/Height"): NumberObject(int.from_bytes(foto[i + 5:i + 7], "big")), NameObject("/BitsPerComponent"): NumberObject(8),
                NameObject("/ColorSpace"): NameObject("/DeviceRGB"), NameObject("/Filter"): NameObject("/DCTDecode")})
    p["/Resources"]["/XObject"][NameObject("/Im0")] = w._add_object(img)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def degraus(estado, pdf: bytes, n: int = 1) -> list[int]:
    """O tom de cada um dos 16 degraus, como o núcleo desenha a página."""
    from autospdf import aparencia
    largura, altura, pontos = aparencia.ler_png(estado.stirling.imagens_paginas(pdf, n, n, 72, cinza=True)[0])
    return [pontos[altura // 2 * largura + int((k + 0.5) * largura / 16)] for k in range(16)]


def juntar(*pdfs: bytes) -> bytes:
    w = PdfWriter()
    for x in pdfs:
        w.append(PdfReader(io.BytesIO(x)))
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


@pytest.mark.parametrize("tipo", ["cinza", "cinza invertida", "colorida", "colorida em JPEG", "com paleta"])
@pytest.mark.parametrize("ajuste", [{"ajuste": "escurecer"}, {"ajuste": "clarear"}, {"ajuste": "valores", "brilho": 20, "contraste": 30}], ids=["escurecer", "clarear", "valores"])
def test_os_tons_da_digitalizacao_seguem_a_curva_no_nucleo(contas, executor, estado, tipo, ajuste):
    from autospdf import tons
    ana, extra = contas["ana"], {}
    if tipo.startswith("colorida"):
        extra = {"cor": lambda v: (v, v, v), "jpeg": tipo.endswith("JPEG")}
    if tipo == "cinza invertida":
        extra = {"decode": (1, 0)}
    if tipo == "com paleta":
        from pypdf.generic import ByteStringObject
        extra = {"espaco": ArrayObject([NameObject("/Indexed"), NameObject("/DeviceRGB"), NumberObject(255), ByteStringObject(bytes(v for v in range(256) for _ in range(3)))])}
    original = folha_digitalizada(estado, texto="Contrato assinado em 1987", **extra)
    vid = enviar(ana, "Digitalizado.pdf", original)["versao_atual"]["id"]
    _, t = ana.operar("ajustar_imagem", [vid], executor, **ajuste)
    assert t["estado"] == "concluido", t
    assert t["resultado"]["conferencia"]["estado"] == "conferida" and "na página 1" in t["resultado"]["conferencia"]["resumo"]
    novo = conteudo(ana, t)
    curva = tons.curva(**ajuste)
    esperado = [255 * curva(v / 255) for v in degraus(estado, original)]
    assert degraus(estado, novo) == pytest.approx(esperado, abs=6)
    a, d = (PdfReader(io.BytesIO(x)).pages[0] for x in (original, novo))
    assert d.extract_text() == a.extract_text() == "Contrato assinado em 1987"          # o texto do OCR continua lá
    assert d["/Resources"]["/XObject"]["/Im0"]._data == a["/Resources"]["/XObject"]["/Im0"]._data
    assert len(novo) < len(original) + 6000                                               # e a imagem antiga não ficou guardada junto


@pytest.mark.parametrize("cor", [None, lambda v: (v, v, v)], ids=["cinza", "colorida"])
def test_o_ajuste_seguinte_parte_do_anterior(contas, executor, estado, cor):
    """Na folha colorida, o segundo ajuste desfazia o primeiro: pedia-se mais escuro e saía mais claro, com "conferida"."""
    from autospdf import tons
    ana = contas["ana"]
    pdf = folha_digitalizada(estado, cor=cor)
    esperado = degraus(estado, pdf)
    for ajuste in ({"ajuste": "valores", "brilho": -40}, {"ajuste": "valores", "brilho": -10}, {"ajuste": "valores", "brilho": -10}, {"ajuste": "escurecer"}):
        _, t = ana.operar("ajustar_imagem", [enviar(ana, "De novo.pdf", pdf)["versao_atual"]["id"]], executor, **ajuste)
        assert t["estado"] == "concluido", t
        pdf, curva = conteudo(ana, t), tons.curva(**ajuste)
        esperado = [255 * curva(v / 255) for v in esperado]
        assert degraus(estado, pdf) == pytest.approx(esperado, abs=7), ajuste


def _com_perfil(estado, perfil: bytes, cor) -> bytes:
    from pypdf.generic import DecodedStreamObject
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(folha_digitalizada(estado, cor=cor))))
    f = DecodedStreamObject()
    f.set_data(perfil)
    f[NameObject("/N")] = NumberObject(3)
    w.pages[0]["/Resources"]["/XObject"]["/Im0"][NameObject("/ColorSpace")] = ArrayObject([NameObject("/ICCBased"), w._add_object(f)])
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_a_imagem_com_perfil_de_cor_proprio_nao_muda_de_cor(contas, executor, estado):
    from autospdf import tons
    ana, cor = contas["ana"], lambda v: (v, v // 2, v // 5)
    comum = tons.perfil_icc(lambda v: v)
    trocado = comum.replace(b"rXYZ", b"?XYZ").replace(b"bXYZ", b"rXYZ").replace(b"?XYZ", b"bXYZ")   # o vermelho e o azul deste aparelho estão trocados
    pdf = _com_perfil(estado, trocado, cor)
    assert max(abs(a - b) for a, b in zip(degraus(estado, pdf), degraus(estado, folha_digitalizada(estado, cor=cor)))) > 30   # o núcleo respeita o perfil
    _, t = ana.operar("ajustar_imagem", [enviar(ana, "Perfil.pdf", pdf)["versao_atual"]["id"]], executor, ajuste="valores", brilho=2)
    assert t["estado"] == "concluido", t
    assert degraus(estado, conteudo(ana, t)) == pytest.approx(degraus(estado, pdf), abs=8)
    # perfil em tabela, que não se compõe com uma curva: melhor dizer que não dá do que trocar as cores
    _, t = ana.operar("ajustar_imagem", [enviar(ana, "Tabela.pdf", _com_perfil(estado, comum.replace(b"cprt", b"A2B0"), cor))["versao_atual"]["id"]], executor)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "imagem_sem_ajuste", t


@pytest.mark.parametrize("cor", [None, lambda v: (v, v, v)], ids=["cinza", "colorida"])
def test_repetir_o_ajuste_que_ja_nao_muda_nada_e_dito(estado, cor):
    from autospdf import tons
    pdf, curva = folha_digitalizada(estado, cor=cor), tons.curva("valores", 0, 100)
    with pytest.raises(ErroPdf) as e:
        for _ in range(12):   # a cada vez, mais tons viram preto ou branco puros, até não sobrar nenhum no meio
            novo, feito = tons.ajustar(pdf, [1], curva)
            assert tons.conferir(pdf, novo, feito)["estado"] == "conferida"
            pdf = novo
    assert e.value.codigo == "ja_ajustada" and "já estão" in e.value.mensagem


def test_jpeg_em_tons_de_cinza_tambem_segue_a_curva(contas, executor, estado):
    """O JPEG de um canal só, que o núcleo faz ao comprimir em tons de cinza."""
    from autospdf import tons
    ana = contas["ana"]
    colorida = folha_digitalizada(estado, cor=lambda v: (v, v, v), jpeg=True)
    cinza = estado.stirling.chamar("/api/v1/misc/compress-pdf", [("a.pdf", colorida)],
        {"optimizeLevel": "5", "grayscale": "true", "linearize": "false", "normalize": "false"}).conteudo
    img = next(o.get_object() for o in PdfReader(io.BytesIO(cinza)).pages[0]["/Resources"]["/XObject"].values())
    assert "DCT" in str(img["/Filter"]) and "Gray" in str(img["/ColorSpace"]), (img["/Filter"], img["/ColorSpace"])
    _, t = ana.operar("ajustar_imagem", [enviar(ana, "Cinza.pdf", cinza)["versao_atual"]["id"]], executor, ajuste="clarear")
    assert t["estado"] == "concluido", t
    curva = tons.curva("clarear")
    assert degraus(estado, conteudo(ana, t)) == pytest.approx([255 * curva(v / 255) for v in degraus(estado, cinza)], abs=6)


def test_so_a_pagina_pedida_e_digitalizada_muda(contas, executor, estado):
    ana = contas["ana"]
    uma = folha_digitalizada(estado, texto="folha")
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(uma)))
    w.add_page(w.pages[0])
    w.pages[1][NameObject("/Resources")] = w.pages[0]["/Resources"]      # as duas usam a mesma imagem
    b = io.BytesIO()
    w.write(b)
    pdf = juntar(b.getvalue(), CONTRATO)
    vid = enviar(ana, "Misto.pdf", pdf)["versao_atual"]["id"]
    _, t = ana.operar("ajustar_imagem", [vid], executor, paginas="2-4")
    assert t["estado"] == "concluido", t
    conf = t["resultado"]["conferencia"]
    assert "na página 2" in conf["resumo"] and "nas páginas 3-4" in conf["avisos"][0]
    novo = conteudo(ana, t)
    assert degraus(estado, novo, 1) == degraus(estado, pdf, 1) and degraus(estado, novo, 2) != degraus(estado, pdf, 2)


def test_a_folha_dentro_de_outro_desenho_tambem_muda(contas, executor, estado):
    from pypdf.generic import StreamObject
    ana = contas["ana"]
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(folha_digitalizada(estado))))
    p = w.pages[0]
    forma = StreamObject()
    forma.set_data(b"q 1190 0 0 1684 0 0 cm /Im0 Do Q")
    forma.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"), NameObject("/Resources"): p["/Resources"],
                  NameObject("/BBox"): ArrayObject([NumberObject(v) for v in (0, 0, 1190, 1684)]), NameObject("/Matrix"): ArrayObject([FloatObject(v) for v in (.5,
                      0, 0, .5, 0, 0)])})
    p[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/Fm0"): w._add_object(forma)})})
    c = StreamObject()
    c.set_data(b"/Fm0 Do")
    p[NameObject("/Contents")] = w._add_object(c)
    b = io.BytesIO()
    w.write(b)
    _, t = ana.operar("ajustar_imagem", [enviar(ana, "Forma.pdf", b.getvalue())["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t
    assert degraus(estado, conteudo(ana, t))[5] < degraus(estado, b.getvalue())[5] - 40
    assert len(conteudo(ana, t)) < len(b.getvalue()) + 3000


@pytest.mark.parametrize("caso, codigo", [("texto", "sem_digitalizacao"), ("preto e branco", "imagem_sem_ajuste"), ("só a máscara", "imagem_sem_ajuste"),
    ("nada", "nada_a_ajustar")])
def test_o_que_nao_da_para_ajustar_e_dito(contas, executor, estado, caso, codigo):
    ana = contas["ana"]
    pdf, params = CONTRATO if caso == "texto" else folha_digitalizada(estado), {"ajuste": "valores"} if caso == "nada" else {}
    if caso in ("preto e branco", "só a máscara"):
        w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
        img = w.pages[0]["/Resources"]["/XObject"]["/Im0"]
        img[NameObject("/BitsPerComponent")] = NumberObject(1)
        if caso == "só a máscara":
            img[NameObject("/ImageMask")] = BooleanObject(True)
            del img["/ColorSpace"]
        b = io.BytesIO()
        w.write(b)
        pdf = b.getvalue()
    _, t = ana.operar("ajustar_imagem", [enviar(ana, "Caso.pdf", pdf)["versao_atual"]["id"]], executor, **params)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == codigo, t


def test_a_tarja_continua_removendo_a_imagem_depois_do_ajuste(contas, executor, estado):
    """A verificação de tarjas e a tarja de área precisam enxergar a imagem com a tabela de tons."""
    ana = contas["ana"]
    vid = enviar(ana, "Tarjar.pdf", folha_digitalizada(estado, texto="folha"))["versao_atual"]["id"]
    _, t = ana.operar("ajustar_imagem", [vid], executor)
    _, t = ana.operar("tarjar_regioes", [t["resultado"]["saidas"][0]["versao_id"]], executor, regioes=[{"pagina": 1, "x": 0.5, "y": 0.4, "largura": 0.3, "altura": 0.2}])
    assert t["estado"] == "concluido", t
    assert degraus(estado, conteudo(ana, t))[10] < 20


def test_desenhos_que_se_repetem_sem_fim_nao_prendem_o_ajuste(estado):
    """Cada desenho chama o seguinte 300 vezes: sem teto de visitas seriam 27 milhões."""
    import time
    from pypdf.generic import StreamObject
    from autospdf import tons
    from autospdf.ferramentas_pdf import ErroPdf
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(folha_digitalizada(estado))))
    p = w.pages[0]
    dentro = p["/Resources"]["/XObject"].raw_get("/Im0")
    for nivel in range(3):
        forma = StreamObject()
        forma.set_data(b"/X Do\n" * 300)
        forma.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"),
                      NameObject("/BBox"): ArrayObject([NumberObject(v) for v in (0, 0, 595, 842)]),
                      NameObject("/Resources"): DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/X"): dentro} if nivel else {})})})
        dentro = w._add_object(forma)
    p["/Resources"]["/XObject"][NameObject("/Im0")] = dentro
    b = io.BytesIO()
    w.write(b)
    antes = time.monotonic()
    with pytest.raises(ErroPdf) as e:
        tons.ajustar(b.getvalue(), [1], tons.curva("escurecer"))
    assert e.value.codigo == "imagem_sem_ajuste" and time.monotonic() - antes < 5


@pytest.mark.parametrize("folha", [(-40, 0, 555, 842), (-100, -200, 495, 642)])
def test_a_rubrica_de_uma_pagina_so_acerta_a_folha_que_comeca_em_medida_negativa(contas, executor, estado, folha):
    """O núcleo ignora a posição quando um dos números é negativo, e punha a imagem no meio."""
    w = PdfWriter()
    w.add_blank_page(595, 842)[NameObject("/MediaBox")] = ArrayObject([FloatObject(v) for v in folha])
    b = io.BytesIO()
    w.write(b)
    ana = contas["ana"]
    vid = enviar(ana, "Folha negativa.pdf", b.getvalue())["versao_atual"]["id"]
    _, t = ana.operar("assinatura_visual", [vid], executor, imagem=data_url(png_cheio(100, 50)), altura=50, posicao="inferior_esquerdo")
    assert t["estado"] == "concluido", t
    assert onde_aparece(estado, conteudo(ana, t), 1) == pytest.approx((36, 842 - 36 - 50, 136, 842 - 36), abs=1.5)


def _perfil_grande(n: int, partes: int = 3, semente: int = 0) -> bytes:
    """Perfil de cor de `n` bytes, quase todos zeros. As partes além das três curvas apontam todas para quase o arquivo inteiro."""
    perfil = bytearray(n)
    perfil[16:24], perfil[36:40] = b"RGB XYZ ", b"acsp"
    struct.pack_into(">I", perfil, 128, partes)
    for i in range(partes):
        marca, onde, tamanho = ((b"rTRC", b"gTRC", b"bTRC")[i], 1500, 16) if i < 3 else (b"x%03d" % i, 2048 + i, n - 4096)
        struct.pack_into(">4s2I", perfil, 132 + 12 * i, marca, onde, tamanho)
    perfil[1500:1516] = b"curv" + struct.pack(">IIHH", 0, 1, 256, 0)
    struct.pack_into(">I", perfil, n - 4, semente)
    return bytes(perfil)


def _pico(contas, executor, pdf: bytes) -> tuple[int, dict]:
    import tracemalloc
    vid = enviar(contas["ana"], "Perfil.pdf", pdf)["versao_atual"]["id"]
    tracemalloc.start()
    try:
        _, t = contas["ana"].operar("ajustar_imagem", [vid], executor, ajuste="clarear")
        return tracemalloc.get_traced_memory()[1], t
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("n, partes", [(1 << 20, 100), (5 << 20, 3)], ids=["partes sobrepostas", "grande demais"])
def test_perfil_de_cor_montado_para_encher_a_memoria_e_recusado(contas, executor, estado, n, partes):
    """Cem partes apontando para quase o perfil inteiro viravam cem cópias dele, e um PDF de poucos KB derrubava o trabalhador."""
    pico, t = _pico(contas, executor, _com_perfil(estado, _perfil_grande(n, partes), lambda v: (v, v, v)))
    assert pico < 40 << 20, f"{pico >> 20} MB"
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "imagem_sem_ajuste", t


def test_muitos_perfis_de_cor_nao_somam_na_memoria(contas, executor, estado):
    """Cada página com o seu perfil de 2 MB, que comprimido tem 2 KB."""
    w = PdfWriter()
    for i in range(30):
        w.append(io.BytesIO(_com_perfil(estado, _perfil_grande(2 << 20, 3, i + 1), lambda v: (v, v, v))))
    for p in w.pages:
        espaco = p["/Resources"]["/XObject"]["/Im0"]["/ColorSpace"]
        espaco[1] = w._add_object(espaco[1].get_object().flate_encode())
    w.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)   # sai a cópia sem compressão
    b = io.BytesIO()
    w.write(b)
    assert len(b.getvalue()) < 4 << 20
    pico, t = _pico(contas, executor, b.getvalue())
    assert t["estado"] == "concluido", t
    assert pico < 45 << 20, f"{pico >> 20} MB"
