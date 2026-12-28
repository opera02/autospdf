"""“Endireitar páginas” (ADR 108): o lado do texto decide onde há texto de verdade; a folha digitalizada, com ou sem carimbo de texto por cima, é lida nas
quatro posições e só gira se numa delas o texto sair legível.

O núcleo e o Tesseract são imitados: sem o Tesseract, que esta máquina não tem, o núcleo nem oferece a operação. Os números das leituras são os medidos nas
imagens do Docker; lá, quem confere com os programas de verdade é scripts/verificar_funcoes.py."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from pypdf import PdfReader, PdfWriter, Transformation
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, NameObject, NumberObject

from autospdf import orientacao, sinteticos, trabalhos, verificador
from autospdf.adaptadores import pdfcraft
from autospdf.adaptadores.pdfcraft import FalhaExecucao, PdfCraft

RAIZ = Path(__file__).resolve().parents[2]
P = sinteticos.Pagina
FRASE = "o autor juntou os comprovantes de pagamento e pediu a produção de prova testemunhal em audiência"
ILEGIVEL, SEM_LETRAS = -1, -2


# ---------------------------------------------------------------- as folhas de teste
FOLHA, MARGEM, RODAPE, ACIMA, MEIO = [(0, 0, 1, 1)], "margem", "rodapé", "acima do rodapé", "meio"
CARIMBO = "Este documento é cópia do original assinado digitalmente por PESSOA DE TESTE e protocolado em 01/01/2026 às 10:00."


def _montar(paginas: list) -> bytes:
    """Cada item é um texto, que vira página de texto, ou um dicionário: `certo`, o /Rotate com que a folha digitalizada fica de pé; `onde`, as partes da
    página que a imagem ocupa, e se ela vai `por_cima` do texto; `texto`, e se ele é `oculto`, como o de um OCR; `carimbo`, no rodapé, logo acima dele ou na
    vertical, na margem ou no meio da página; `giro`, o /Rotate que a página já tem."""
    w = PdfWriter()
    for item in paginas:
        item = {"texto": item} if isinstance(item, str) else item
        folha, texto = P(), item.get("texto", "")
        for i in range(0, len(texto), 90):
            folha.texto(60, 760 - i // 90 * 14, texto[i:i + 90], 10)
        w.append(io.BytesIO(sinteticos.montar_pdf([folha], "Folha")))
        p = w.pages[-1]
        if "certo" in item:
            im = DecodedStreamObject()
            im.set_data(b"\xff" * (104 * 120))
            im.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"), NameObject("/Width"): NumberObject(827),
                       NameObject("/Height"): NumberObject(120), NameObject("/BitsPerComponent"): NumberObject(1), NameObject("/ColorSpace"): NameObject("/DeviceGray"),
                       NameObject("/Certo"): NumberObject(item["certo"])})
            p["/Resources"].get_object()[NameObject("/XObject")] = DictionaryObject({NameObject("/Folha"): w._add_object(im.flate_encode())})
            larg, alt, desenho = float(p.mediabox.width), float(p.mediabox.height), b""
            for x, y, l, h in item.get("onde", FOLHA):
                desenho += b"q %f 0 0 %f %f %f cm /Folha Do Q\n" % (l * larg, h * alt, x * larg, y * alt)
            novo = DecodedStreamObject()
            escrito = (b"3 Tr\n" if item.get("oculto") else b"") + p.get_contents().get_data() + b"\n0 Tr\n"
            novo.set_data(escrito + desenho if item.get("por_cima") else desenho + escrito)
            p[NameObject("/Contents")] = w._add_object(novo)
        if item.get("carimbo"):
            fita = PdfReader(io.BytesIO(sinteticos.montar_pdf([P().texto(40, 20, CARIMBO, 7).texto(40, 10, CARIMBO, 7)], "Carimbo"))).pages[0]
            p.merge_transformed_page(fita, Transformation().translate(0, 52 if item["carimbo"] == ACIMA else 0) if item["carimbo"] in (RODAPE, ACIMA) else
                                      Transformation().rotate(90).translate(float(p.mediabox.width) / (1 if item["carimbo"] == MARGEM else 2), 0))
        if item.get("giro"):
            p.rotate(item["giro"])
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _d(certo: int, **mais) -> dict:
    return {"certo": certo, **mais}


def _palavras(confianca: float, deitadas: bool, texto: str = FRASE) -> list[dict]:
    return [{"texto": t, "caixa": [10, 10, 9 * len(t), 12] if deitadas else [10, 10, 12, 9 * len(t)], "confianca": confianca} for t in texto.split()]


def _certo(pagina) -> int | None:
    imagens = pagina["/Resources"].get_object().get("/XObject", DictionaryObject()).get_object()
    return int(imagens["/Folha"].get_object()["/Certo"]) if "/Folha" in imagens else None


@pytest.fixture
def leitor(monkeypatch):
    """O leitor do verificador, com o que ele devolve na prática: de pé, texto certo na horizontal; a 90 graus, texto certo na vertical (o Tesseract o
    reconhece deitado); nas outras duas, letras trocadas, com confiança baixa; em branco, o traço da borda. Guarda quantas páginas vieram em cada leitura e
    falha quando `leituras.falhar(número da leitura, folhas)` devolve um código."""
    class Leituras(list):
        falhar = staticmethod(lambda n, folhas: None)

    leituras = Leituras()

    def ler_ocr(self, dados, idioma, paginas, rapida=False):
        assert idioma == "pt" and paginas is None and rapida is True
        folhas = PdfReader(io.BytesIO(dados)).pages
        assert not any((p.extract_text() or "").strip() for p in folhas)   # o leitor pularia o que já é texto: vai só a imagem
        leituras.append(len(folhas))
        if codigo := leituras.falhar(len(leituras), [_certo(p) for p in folhas]):
            raise FalhaExecucao(codigo, "falha de teste")
        saida = []
        for i, p in enumerate(folhas, 1):
            certo = _certo(p)
            volta = (int(p.get("/Rotate", 0)) - (certo or 0)) % 360
            palavras = [{"texto": "|", "caixa": [1, 1, 2, 90], "confianca": 30}] if certo in (None, SEM_LETRAS) else _palavras(24, True) if certo == ILEGIVEL else \
                _palavras(94 if volta < 180 else 31, volta in (0, 180))
            saida.append({"pagina": i, "palavras": palavras, "media": None, "ja_na_pagina": 0})
        return {"palavras": 0, "suspeitas": 0, "paginas": saida}

    monkeypatch.setattr(PdfCraft, "ler_ocr", ler_ocr)
    monkeypatch.setattr(trabalhos, "PAUSA_OCUPADO_S", 0)
    return leituras


def _pelo_texto(dados: bytes) -> list[dict]:
    """A regra do núcleo (AutoRotateDetection): 30 letras com 95% num sentido, ou 8 com 99%, estejam onde estiverem."""
    saida = []
    for n, p in enumerate(PdfReader(io.BytesIO(dados)).pages, 1):
        try:
            letras = dict(_MEDIR(p).todas)
        except Exception:   # a página defeituosa, que o núcleo também não decide
            letras = {}
        total, lado = sum(letras.values()), max(letras, key=letras.get, default=0)
        certo = total >= 30 and letras[lado] >= 0.95 * total or total >= 8 and letras[lado] >= 0.99 * total
        giro = (lado - int(p.get("/Rotate", 0))) % 360 if certo else 0
        saida.append({"pageNumber": n, "apply": giro != 0, "correction": giro, "method": "text" if certo else "none", "note": None})
    return saida


@pytest.fixture
def nucleo(monkeypatch, executor):
    """O núcleo só pelo texto, com a regra dele; o giro é feito com o pypdf. Guarda os pedidos."""
    pedidos: list[dict] = []

    def chamar(endpoint, arquivos, campos=None, **_):
        campos, pdf = dict(campos or []), arquivos[0][1]
        if endpoint == "/api/v1/general/rotate-pdf":   # como se tiram as restrições de um PDF
            assert campos == {"angle": "0"}
            w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf), password=""))
            w._encryption = None
        else:
            assert endpoint == "/api/v1/misc/auto-rotate-pdf"
            pedidos.append(campos)
            if campos.get("dryRun") == "true":
                assert campos == {"dryRun": "true", "detectionMode": "text", "inferUndetected": "false"}
                return SimpleNamespace(conteudo=json.dumps({"pages": _pelo_texto(pdf)}).encode())
            w = PdfWriter(clone_from=io.BytesIO(pdf))
            for giro in json.loads(campos["pageRotations"]):
                w.pages[giro["pageNumber"] - 1].rotate(giro["rotation"])
        b = io.BytesIO()
        w.write(b)
        return SimpleNamespace(conteudo=b.getvalue())

    monkeypatch.setattr(executor.stirling, "chamar", chamar)
    return pedidos


def _trabalho(contas, executor, dados: bytes) -> dict:
    ana = contas["ana"]
    vid = ana.enviar("Lote.pdf", dados).json()["versao_atual"]["id"]
    r, t = ana.operar("endireitar_paginas", [vid], executor)
    assert r.status_code == 202, r.text
    return t


def _endireitar(contas, executor, paginas: list | bytes) -> tuple[list[int] | None, dict]:
    """As rotações do arquivo entregue (None se ele continuou como estava) e a conferência."""
    t = _trabalho(contas, executor, paginas if isinstance(paginas, bytes) else _montar(paginas))
    assert t["estado"] == "concluido", t["erro"]
    saidas = t["resultado"]["saidas"]
    if not saidas:
        return None, t["resultado"]["conferencia"]
    novo = contas["ana"].get(f"/api/v1/versoes/{saidas[0]['versao_id']}/conteudo").content
    return [int(p.get("/Rotate", 0)) % 360 for p in PdfReader(io.BytesIO(novo)).pages], t["resultado"]["conferencia"]


_MEDIR = orientacao.medir_pagina
DUVIDA = "Não foi possível saber o lado certo {}. Confira no visualizador."


# ---------------------------------------------------------------- quando a leitura serve
def test_de_pe_e_so_com_texto_legivel_na_horizontal():
    assert orientacao.em_pe(_palavras(74, True))                       # o pior acerto medido em folha com texto
    assert not orientacao.em_pe(_palavras(40, True))                   # a melhor leitura errada
    assert not orientacao.em_pe(_palavras(96, False))                  # lido certo, mas deitado
    assert not orientacao.em_pe(_palavras(79, False) + _palavras(94, True, "três mês dia fim"))   # uma ou outra palavra curta parece de pé
    assert not orientacao.em_pe([])


def test_pouco_texto_pede_mais_certeza():
    assert orientacao.em_pe(_palavras(97, True, "PROCURAÇÃO"))
    assert not orientacao.em_pe(_palavras(74, True, "PROCURAÇÃO"))
    assert not orientacao.em_pe(_palavras(97, True, "OAB 1234"))       # poucas letras: não basta
    assert not orientacao.em_pe(_palavras(97, True, "6089 1961 8069"))  # algarismos também se leem de cabeça para baixo
    assert orientacao.em_pe(_palavras(94, True, "01/02/2026 1.234,56 9.876,54 " * 6))
    assert not orientacao.em_pe([{"texto": FRASE, "caixa": [0, 0, 90, 9], "confianca": None}])


# ---------------------------------------------------------------- o que se mede na página
def test_a_medida_da_pagina_ve_a_imagem_e_o_lado_das_letras():
    def medir(item):
        return orientacao.medir_pagina(PdfReader(io.BytesIO(_montar([item]))).pages[0])

    assert medir(FRASE).cobre == 0 and set(medir(FRASE).miolo) == {0} and not medir(FRASE).tracos
    assert medir(_d(0)).cobre == 1 and medir(_d(0)).tracos == 1 and not medir(_d(0)).todas
    faixas = [(0, i / 37, 1, 1 / 37) for i in range(37)]
    assert medir(_d(0, onde=faixas)).cobre == 1                        # digitalização gravada em faixas
    assert 0.2 < medir(_d(0, onde=[(0.1, 0.1, 0.5, 0.5)] * 5)).cobre < 0.3   # camadas da mesma figura não somam
    m = medir({"texto": FRASE * 20, "carimbo": MARGEM})
    assert m.miolo[0] > 1500 and 90 not in m.miolo and 150 < m.todas[90] < 300
    assert not medir({"carimbo": RODAPE}).miolo and medir({"carimbo": MEIO}).miolo[90] > 150
    m = medir(_d(0, texto=FRASE, oculto=True))
    assert m.ocultas[0] > 80 and not m.miolo
    for onde in (FOLHA, faixas):                                       # o texto por baixo da digitalização, que não se vê
        m = medir(_d(0, texto=FRASE * 3, onde=onde, por_cima=True))
        assert m.ocultas[0] > 250 and not m.miolo
    m = medir(_d(0, texto=FRASE * 3, onde=[(0.1, 0.1, 0.8, 0.35), (0.1, 0.5, 0.8, 0.3)], por_cima=True))
    assert m.miolo[0] > 250 and not m.ocultas                          # fotografias ao lado do texto não o tapam


def _cru(conteudo: bytes, **recursos) -> bytes:
    """Uma página com estes comandos."""
    w = PdfWriter()
    p = w.add_blank_page(595, 842)
    fonte = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    p[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): fonte}),
                                                    NameObject("/XObject"): DictionaryObject({NameObject("/" + k): w._add_object(v) for k, v in recursos.items()})})
    fluxo = DecodedStreamObject()
    fluxo.set_data(conteudo)
    p[NameObject("/Contents")] = w._add_object(fluxo.flate_encode())
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _formulario(conteudo: bytes, *matriz: float):
    f = DecodedStreamObject()
    f.set_data(conteudo)
    f.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"), NameObject("/BBox"): ArrayObject(map(NumberObject, (0, 0, 595, 842)))})
    if matriz:
        f[NameObject("/Matrix")] = ArrayObject(map(FloatObject, matriz))
    return f.flate_encode()


@pytest.mark.parametrize("comandos,lado", [
    (b"BT /F1 11 Tf 60 400 Td (Texto de uma linha comum) Tj ET", 0),
    (b"BT /F1 -11 Tf -1 0 0 -1 60 400 Tm (Texto de uma linha comum) Tj ET", 0),                      # corpo negativo e matriz virada: aparece de pé
    (b"q 0 1 -1 0 300 200 cm BT /F1 11 Tf (Texto de uma linha comum) Tj ET Q", 90),
    (b"BT /F1 11 Tf -1 0 0 -1 400 400 Tm [(Texto de) -200 (uma linha comum)] TJ ET", 180),
    (b"BT /F1 11 Tf 14 TL 60 400 Td (Texto de) Tj T* (uma linha) Tj (comum aqui) ' 0 0 (e aqui) \" ET", 0),
    (b"q 1 0 0 1 300 200 cm /Fm Do Q", 90)], ids=["comum", "corpo negativo", "cm", "invertido", "varias linhas", "formulario"])
def test_o_lado_das_letras_e_o_que_se_ve(comandos, lado):
    m = orientacao.medir_pagina(PdfReader(io.BytesIO(_cru(comandos, Fm=_formulario(b"BT /F1 11 Tf (Texto de uma linha comum) Tj ET", 0, 1, -1, 0, 0, 0)))).pages[0])
    assert set(m.miolo) == {lado} and 20 <= m.miolo[lado] <= 40, m


def test_linha_comprida_com_margem_estreita_nao_e_carimbo():
    linha = b"(" + FRASE.encode("latin-1") + b") Tj"
    m = orientacao.medir_pagina(PdfReader(io.BytesIO(_cru(b"BT /F1 11 Tf 20 400 Td " + linha + b" ET BT /F1 7 Tf 0 1 -1 0 585 100 Tm " + linha + b" ET"))).pages[0])
    assert m.miolo == {0: len(FRASE)} and m.todas == {0: len(FRASE), 90: len(FRASE)}


# ---------------------------------------------------------------- a operação
def test_folha_digitalizada_gira_para_o_lado_em_que_se_le(contas, executor, nucleo, leitor):
    giros, conf = _endireitar(contas, executor, [FRASE, {"texto": FRASE, "giro": 90}, _d(0), _d(90), _d(180), _d(270)])
    assert giros == [0, 0, 0, 90, 180, 270] and len(nucleo) == 2
    assert conf["resumo"] == "Páginas giradas: 2, 4, 5 e 6." and "avisos" not in conf
    assert leitor[0] == 4 and sum(leitor) == 4 + 3 + 2 + 1             # a que já está de pé é lida uma vez só; a página de texto, nenhuma


def test_folha_que_ja_tinha_giro(contas, executor, nucleo, leitor):
    giros, conf = _endireitar(contas, executor, [_d(0, giro=90), _d(180, giro=270), _d(90, giro=90)])
    assert giros == [0, 180, 90] and conf["resumo"] == "Páginas giradas: 1 e 2."


def test_nenhuma_precisou(contas, executor, nucleo, leitor):
    giros, conf = _endireitar(contas, executor, [FRASE, _d(0)])
    assert giros is None and len(nucleo) == 1 and leitor == [1]
    assert conf["estado"] == "sem_mudanca" and conf["resumo"] == "Nenhuma página precisou ser girada. O arquivo continua como estava." and "avisos" not in conf


def test_so_gira_o_que_foi_lido(contas, executor, nucleo, leitor):
    """O núcleo dava à folha ilegível o lado das outras: num lote com anexos virados, deitava as certas."""
    giros, conf = _endireitar(contas, executor, [FRASE, FRASE, _d(ILEGIVEL)])
    assert giros is None and conf["resumo"] == "Nenhuma página foi girada. O arquivo continua como estava."
    assert conf["avisos"] == [DUVIDA.format("da página 3")] and leitor == [1, 1, 1, 1]
    giros, conf = _endireitar(contas, executor, [_d(90), _d(90), _d(90), _d(ILEGIVEL), _d(SEM_LETRAS)])
    assert giros == [90, 90, 90, 0, 0] and conf["avisos"] == [DUVIDA.format("da página 4")]
    assert conf["observacoes"] == ["Sem texto para ler na página 5 (em branco ou só com figura): ficou como estava."]


@pytest.mark.parametrize("onde", [FOLHA, [(0, i / 37, 1, 1 / 37) for i in range(37)], [(0.03, 0.03, 0.94, 0.94)]], ids=["inteira", "em faixas", "com borda"])
def test_carimbo_de_texto_nao_decide_o_lado_da_folha_digitalizada(contas, executor, nucleo, leitor, onde):
    """O carimbo na vertical da margem fazia a folha certa ser deitada, e o do rodapé escondia a que estava de cabeça para baixo."""
    giros, conf = _endireitar(contas, executor, [_d(0, onde=onde, carimbo=MARGEM), _d(180, onde=onde, carimbo=RODAPE), _d(0, onde=onde, carimbo=RODAPE),
                                                 _d(ILEGIVEL, onde=onde, carimbo=MARGEM)])
    assert giros == [0, 180, 0, 0] and conf["resumo"] == "Página girada: 2." and conf["avisos"] == [DUVIDA.format("da página 4")]


def test_pagina_de_texto_com_carimbo_na_margem_nao_vai_ao_leitor(contas, executor, nucleo, leitor):
    """É o PDF comum dos tribunais: com o carimbo, menos de 95% das letras vão no mesmo sentido, e o núcleo não decide."""
    corpo = {"texto": FRASE * 18, "carimbo": MARGEM}
    giros, conf = _endireitar(contas, executor, [corpo, {**corpo, "giro": 90}, _d(90), _d(90)])
    assert giros == [0, 0, 90, 90] and "avisos" not in conf and "observacoes" not in conf and leitor == [2, 2, 2]
    giros, conf = _endireitar(contas, executor, [{"texto": CARIMBO * 2, "carimbo": MARGEM}, {"texto": CARIMBO * 2, "carimbo": MEIO}])
    assert giros is None and conf["avisos"] == [DUVIDA.format("da página 2")] and leitor == [2, 2, 2]   # metade para cada lado


def test_so_o_carimbo_nao_basta(contas, executor, nucleo, leitor):
    """O documento de identidade no meio da folha, o verso em branco e a planta sem texto: o único texto é o carimbo na vertical, e ele deitava a página."""
    rg = [(0.3, 0.55, 0.4, 0.2)]
    giros, conf = _endireitar(contas, executor, [_d(0, onde=rg, carimbo=MARGEM), _d(180, onde=rg, carimbo=MARGEM), {"carimbo": MARGEM}])
    assert giros == [0, 180, 0] and "avisos" not in conf and conf["observacoes"][0].startswith("Sem texto para ler na página 3 ") and leitor == [2, 1]


def test_papel_timbrado_nao_manda_no_corpo_da_carta(contas, executor, nucleo, leitor):
    """O fundo ocupa a folha inteira, e o nome do escritório na vertical da lateral se lê a 90 graus."""
    giros, conf = _endireitar(contas, executor, [_d(90, texto=FRASE * 13), _d(SEM_LETRAS, texto=FRASE * 13, giro=90), _d(ILEGIVEL, texto=FRASE * 4)])
    assert giros == [0, 0, 0] and conf["resumo"] == "Página girada: 2." and "avisos" not in conf and leitor == [1, 1, 1, 1]


def test_timbre_posto_na_frente_do_texto_nao_manda_sozinho(contas, executor, nucleo, leitor):
    """“Sobrepor PDF” põe o papel timbrado na frente do conteúdo: o texto continua à vista, mas não há como saber sem olhar a transparência."""
    carta = {"texto": FRASE * 13, "por_cima": True}
    giros, conf = _endireitar(contas, executor, [_d(90, **carta), _d(SEM_LETRAS, **carta, giro=90), _d(SEM_LETRAS, **carta), _d(0, **carta, giro=90), _d(ILEGIVEL, **carta)])
    assert giros == [0, 90, 0, 0, 0] and conf["avisos"] == [DUVIDA.format("das páginas 1 e 2")] and "observacoes" not in conf


def test_planta_nao_segue_uma_cota_nem_um_carimbo(contas, executor, nucleo, leitor):
    """O desenho é de traços, e não de imagem: 4 letras na vertical deitavam a página inteira."""
    traco, vertical = b"10 10 m 500 700 l S ", b" BT /F1 9 Tf 0 1 -1 0 300 200 Tm (%s) Tj ET"
    for conteudo in (traco * 22 + vertical % b"3,50", traco * 200 + vertical % CARIMBO.encode("latin-1")):
        giros, conf = _endireitar(contas, executor, _cru(conteudo))
        assert giros is None and conf["avisos"] == [DUVIDA.format("da página 1")]
    lidas = len(leitor)
    assert _endireitar(contas, executor, _cru(traco * 22 + vertical % FRASE.encode("latin-1")))[0] == [90] and len(leitor) == lidas   # um quadro e uma frase


def test_folha_que_nao_se_le_nao_segue_o_carimbo(contas, executor, nucleo, leitor):
    """Letra de mão ou fotografia, com um carimbo fora da borda: só ele tem lado, e ele não diz o da folha. Em fotografia, a legenda de pé basta."""
    giros, conf = _endireitar(contas, executor, [_d(ILEGIVEL, carimbo=MEIO), _d(SEM_LETRAS, carimbo=MEIO), _d(ILEGIVEL, texto=FRASE), _d(SEM_LETRAS, texto=FRASE)])
    assert giros is None and conf["avisos"] == [DUVIDA.format("das páginas 1, 2 e 3")] and "observacoes" not in conf
    giros, conf = _endireitar(contas, executor, [_d(ILEGIVEL, carimbo=ACIMA), _d(180, carimbo=ACIMA), _d(0, carimbo=ACIMA), _d(ILEGIVEL, carimbo=RODAPE)])
    assert giros is None and conf["avisos"] == [DUVIDA.format("das páginas 1, 2 e 4")]


def test_carimbo_fora_da_borda_nao_deita_o_documento_de_identidade(contas, executor, nucleo, leitor):
    rg = [(0.3, 0.55, 0.4, 0.2)]
    giros, conf = _endireitar(contas, executor, [_d(0, onde=rg, carimbo=MEIO), _d(ILEGIVEL, onde=rg, carimbo=MEIO)])
    assert giros is None and conf["avisos"] == [DUVIDA.format("das páginas 1 e 2")]


def test_texto_curto_e_virado_gira_se_a_figura_concorda(contas, executor, nucleo, leitor):
    """A certidão de poucas linhas com o timbre em imagem, as duas de lado; e, sem figura que se leia, o texto comprido basta."""
    timbre = [(0.1, 0.8, 0.8, 0.12)]
    giros, conf = _endireitar(contas, executor, [_d(0, onde=timbre, texto=FRASE * 3, giro=90), _d(ILEGIVEL, onde=timbre, texto=FRASE * 13, giro=90),
                                                 _d(270, onde=timbre, texto=FRASE * 3, giro=90)])
    assert giros == [0, 0, 90] and conf["avisos"] == [DUVIDA.format("da página 3")]


def test_folha_separadora_de_poucas_letras(contas, executor, nucleo, leitor):
    giros, conf = _endireitar(contas, executor, [{"texto": "DOC. 01", "giro": 180}, "ANEXO I"])
    assert giros == [0, 0] and "avisos" not in conf and "observacoes" not in conf and leitor == []


def test_imagem_gravada_dentro_do_conteudo(contas, executor, nucleo, leitor):
    imagem = b"q 595 0 0 842 0 0 cm BI /W 8 /H 8 /BPC 8 /CS /G ID " + b"\x80" * 64 + b" EI Q BT /F1 7 Tf 0 1 -1 0 585 100 Tm (" + CARIMBO.encode("latin-1") + b") Tj ET"
    giros, conf = _endireitar(contas, executor, _cru(imagem))
    assert giros is None and leitor == [1] * 4 and "avisos" not in conf   # foi lida, e não julgada pelo carimbo


def test_camada_de_ocr_so_decide_quando_faz_sentido(contas, executor, nucleo, leitor):
    """O OCR feito com a folha virada deixa por baixo dela letras trocadas, na horizontal; com pouco texto, a leitura custa segundos e confirma."""
    trocadas = "ejouaipne wa jeyunwajsaj enoid ap ogónpoid e nipad a ojuawebed "
    giros, conf = _endireitar(contas, executor, [_d(180, texto=trocadas * 30, oculto=True), _d(0, texto=FRASE * 20, oculto=True), _d(270, texto=FRASE, giro=180, oculto=True),
                                                 _d(180, texto=trocadas, oculto=True)])
    assert giros == [180, 0, 270, 180] and "avisos" not in conf and leitor[0] == 3


def test_figura_na_pagina_nao_manda_no_texto(contas, executor, nucleo, leitor):
    meia, pequena = [(0.1, 0.1, 0.8, 0.7)], [(0.3, 0.3, 0.4, 0.4)]
    giros, conf = _endireitar(contas, executor, [_d(90, onde=meia, texto=FRASE), _d(90, onde=pequena, texto=FRASE), _d(SEM_LETRAS, onde=meia, texto=FRASE),
                                                 _d(SEM_LETRAS, carimbo=RODAPE), _d(SEM_LETRAS, carimbo=MARGEM)])
    assert giros is None and conf["avisos"] == [DUVIDA.format("da página 1")] and leitor[0] == 4
    assert conf["observacoes"] == ["Sem texto para ler nas páginas 4 e 5 (em branco ou só com figura): ficaram como estavam."]


def test_nenhuma_combinacao_deixa_a_folha_torta_em_silencio(contas, executor, nucleo, leitor, monkeypatch):
    """Lado certo, giro que a página já tinha, carimbo e tamanho da imagem, todos com todos: ou a página termina de pé, ou fica como estava e o aviso a aponta.
    A exceção é a figura pequena ao lado de um carimbo que está de pé: o texto manda, e ela nem é lida (docs/lacunas.md)."""
    faixas, meia, rg = [(0, i / 37, 1, 1 / 37) for i in range(37)], [(0.1, 0.1, 0.8, 0.7)], [(0.3, 0.55, 0.4, 0.2)]
    casos = [(certo, giro, carimbo, onde, texto) for certo in (0, 90, 180, 270, ILEGIVEL) for giro in (0, 90) for carimbo in (None, MARGEM, RODAPE, ACIMA, MEIO)
             for onde in (FOLHA, faixas, meia, rg) for texto in ("", FRASE * 4)]
    monkeypatch.setattr(trabalhos, "_curto", lambda texto: texto)      # o aviso de verdade corta a lista comprida
    giros, conf = _endireitar(contas, executor, [_d(c, giro=g, carimbo=k, onde=o, texto=t, oculto=True) for c, g, k, o, t in casos])
    avisadas = {n for aviso in conf["avisos"] for a, b in re.findall(r"(\d+)(?: a (\d+))?", aviso.split(".")[0]) for n in range(int(a), int(b or a) + 1)}
    assert len(giros) == len(casos) == 400
    for n, (fim, (certo, giro, carimbo, onde, texto)) in enumerate(zip(giros, casos), 1):
        caso = (n, fim, certo, giro, carimbo, len(onde), onde[0][2], bool(texto))
        if onde is rg and (carimbo, giro) in ((ACIMA, 0), (MEIO, 90)):
            assert fim == giro, caso
            continue
        certo = 0 if certo == ILEGIVEL and texto else certo            # o OCR que já estava lá faz sentido, e ele tem lado
        assert fim == certo or fim == giro and n in avisadas, caso
        if certo != ILEGIVEL and not texto and carimbo in (None, MARGEM, RODAPE):
            assert fim == certo and n not in avisadas, caso            # os casos comuns se resolvem


def test_folha_em_branco_ou_foto_e_dita_sem_alarme(contas, executor, nucleo, leitor):
    giros, conf = _endireitar(contas, executor, [FRASE, _d(SEM_LETRAS), ""])
    assert giros is None and conf["resumo"] == "Nenhuma página precisou ser girada. O arquivo continua como estava." and "avisos" not in conf
    assert conf["observacoes"] == ["Sem texto para ler nas páginas 2 e 3 (em branco ou só com figura): ficaram como estavam."]


# ---------------------------------------------------------------- falhas e limites
def test_leitor_que_cai_no_meio_do_lote(contas, executor, nucleo, leitor):
    """As que não foram lidas ficam como estavam: seguir as outras deitaria as certas."""
    leitor.falhar = lambda n, folhas: "verificador_indisponivel" if n > 2 else None
    giros, conf = _endireitar(contas, executor, [_d(180)] * 8 + [_d(0)] * 6)
    assert giros == [180] * 8 + [0] * 6 and conf["resumo"] == "Páginas giradas: 1, 2, 3, 4, 5, 6, 7 e 8."
    assert conf["avisos"] == ["As páginas 9, 10, 11, 12, 13 e 14 não puderam ser lidas e ficaram como estavam. Tente de novo mais tarde ou confira no visualizador."]


def test_leitor_fora_do_ar_repete_o_trabalho_em_vez_de_dizer_que_nada_precisou(contas, executor, nucleo, leitor):
    leitor.falhar = lambda n, folhas: "verificador_indisponivel" if n < 3 else None
    assert _endireitar(contas, executor, [_d(180)])[0] == [180]        # uma queda curta nem chega a contar como tentativa
    leitor.falhar = lambda n, folhas: "verificador_indisponivel"
    t = _trabalho(contas, executor, _montar([FRASE, _d(180)]))
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "verificador_indisponivel", t


def test_uma_folha_que_o_leitor_nao_abre_nao_impede_as_outras(contas, executor, nucleo, leitor):
    leitor.falhar = lambda n, folhas: "tempo_excedido" if ILEGIVEL in folhas else None
    giros, conf = _endireitar(contas, executor, [_d(180), _d(180), _d(ILEGIVEL), _d(0), _d(180)] + [_d(180)] * 8)
    assert giros == [180, 180, 0, 0, 180] + [180] * 8
    assert conf["avisos"] == ["A página 3 não pôde ser lida e ficou como estava. Tente de novo mais tarde ou confira no visualizador."]


def test_sem_o_leitor_a_pagina_de_texto_gira_e_a_outra_vira_aviso(contas, executor, nucleo, leitor):
    leitor.falhar = lambda n, folhas: "idioma_indisponivel"
    giros, conf = _endireitar(contas, executor, [{"texto": FRASE, "giro": 180}] + [_d(90)] * 30)
    assert giros == [0] * 31 and conf["resumo"] == "Página girada: 1." and leitor == [8]     # não adianta insistir
    assert conf["avisos"][0].startswith("As páginas 2 a 31 não puderam ser lidas") and "observacoes" not in conf
    assert _endireitar(contas, executor, [FRASE, ""])[1]["estado"] == "sem_mudanca"


def test_pagina_que_nao_se_mede_so_atrapalha_ela_mesma(contas, executor, nucleo, leitor, monkeypatch):
    de_verdade, monstro = orientacao.medir_pagina, []

    def medir(pagina):
        if _certo(pagina) == ILEGIVEL:
            monstro.append(1)
            raise ValueError("desenho enorme")
        return de_verdade(pagina)

    monkeypatch.setattr(orientacao, "medir_pagina", medir)
    giros, conf = _endireitar(contas, executor, [_d(0, carimbo=MARGEM), _d(ILEGIVEL, carimbo=MARGEM), _d(180)])
    assert monstro and giros == [0, 0, 180] and leitor == [2, 1]       # nem vai ao leitor: limpar um desenho enorme custaria mais que ler
    assert conf["avisos"] == ["A página 2 não pôde ser lida e ficou como estava. Tente de novo mais tarde ou confira no visualizador."]


def test_pagina_defeituosa_nao_derruba_o_trabalho(contas, executor, nucleo, leitor):
    w = PdfWriter(clone_from=io.BytesIO(_montar([_d(180), FRASE * 3])))
    w.pages[1][NameObject("/MediaBox")] = ArrayObject([NumberObject(0)] * 3)
    b = io.BytesIO()
    w.write(b)
    t = _trabalho(contas, executor, b.getvalue())
    assert t["estado"] == "concluido", t["erro"]
    conf = t["resultado"]["conferencia"]
    assert conf["resumo"] == "Página girada: 1." and conf["avisos"][0].startswith("A página 2 não pôde ser lida")


def test_o_que_a_pagina_nao_chama_tambem_tem_limite(monkeypatch):
    """Um arquivo de poucos KB pode listar formulários enormes que a página nunca desenha: medir não os vê, e tirar o texto deles custaria a memória."""
    monkeypatch.setattr(orientacao, "_MAX_CONTEUDO", 1000)
    dados = _cru(b"0 0 9 9 re f", Fm=_formulario(b" " * 600), Gm=_formulario(b" " * 600))
    assert orientacao.medir_pagina(PdfReader(io.BytesIO(dados)).pages[0]).tracos == 1
    with pytest.raises(ValueError):
        orientacao.so_imagens(dados)
    assert orientacao.so_imagens(_cru(b"0 0 9 9 re f", Fm=_formulario(b" " * 600)))


def test_desenho_enorme_e_recusado_sem_ficar_na_memoria(monkeypatch):
    monkeypatch.setattr(orientacao, "_MAX_CONTEUDO", 1000)
    leitura = PdfReader(io.BytesIO(_cru(b"/Fm Do", Fm=_formulario(b" " * 5000))))
    with pytest.raises(ValueError):
        orientacao.medir_pagina(leitura.pages[0])
    assert leitura.pages[0]["/Resources"]["/XObject"]["/Fm"].decoded_self is None
    monkeypatch.setattr(orientacao, "_MAX_COMANDOS", 50)
    laco = _formulario(b"q Q /Fm Do")
    leitura = PdfReader(io.BytesIO(_cru(b"q Q " * 60)))
    with pytest.raises(ValueError):
        orientacao.medir_pagina(leitura.pages[0])
    assert orientacao.medir_pagina(PdfReader(io.BytesIO(_cru(b"/Fm Do", Fm=laco))).pages[0]).cobre == 0


def test_tirar_o_texto_nao_demora_nem_leva_a_imagem():
    pagina = PdfReader(io.BytesIO(orientacao.so_imagens(_cru(b"q 1 0 0 1 5 5 cm " + b"BT /F1 9 Tf (ab) Tj ET " * 30_000 + b"/Fm Do Q",
                                                             Fm=_formulario(b"0 0 9 9 re f BT /F1 9 Tf (cd) Tj ET"))))).pages[0]
    assert not pagina.extract_text().strip() and b"/Fm Do" in pagina.get_contents().get_data()
    assert b"re" in pagina["/Resources"]["/XObject"]["/Fm"].get_data() and b"(cd)" not in pagina["/Resources"]["/XObject"]["/Fm"].get_data()


def test_medir_tem_prazo_e_da_noticia(contas, executor, nucleo, leitor, monkeypatch):
    monkeypatch.setattr(orientacao, "PRAZO_MEDIR_S", -1)
    giros, conf = _endireitar(contas, executor, [{"texto": FRASE, "giro": 90}, FRASE])
    assert giros is None and conf["avisos"][0].startswith("As páginas 1 e 2 não puderam ser lidas") and conf["resumo"].startswith("Nenhuma página foi girada")


def test_pdf_com_restricoes_de_uso_tambem_e_lido(contas, executor, nucleo, leitor):
    w = PdfWriter(clone_from=io.BytesIO(_montar([_d(180), _d(0)])))
    w.encrypt("", "so-do-teste", algorithm="AES-256")
    b = io.BytesIO()
    w.write(b)
    giros, conf = _endireitar(contas, executor, b.getvalue())
    assert giros == [180, 0] and "avisos" not in conf and leitor == [2, 1]


def test_arquivo_longo_vai_aos_poucos_e_mostra_o_andamento(contas, executor, nucleo, leitor, monkeypatch):
    andamento, de_verdade = [], executor._avancar
    monkeypatch.setattr(executor, "_avancar", lambda feitas, total: (andamento.append((feitas, total)), de_verdade(feitas, total)))
    n = 2 * orientacao.PAGINAS_POR_VEZ + 1
    giros, _ = _endireitar(contas, executor, [_d(0)] * (n - 1) + [_d(180)])
    assert giros == [0] * (n - 1) + [180]
    assert leitor == [orientacao.PAGINAS_POR_VEZ] * 2 + [1, 1] and list(dict.fromkeys(a for a in andamento if a[1])) == [(0, n), (8, n), (16, n), (n, n)]


def test_cancelar_no_meio_da_leitura_para_o_trabalho(contas, executor, nucleo, leitor, monkeypatch):
    de_verdade = executor._avancar

    def avancar(feitas, total):
        if feitas == 8:
            raise trabalhos.TrabalhoEncerrado()
        de_verdade(feitas, total)

    monkeypatch.setattr(executor, "_avancar", avancar)
    t = _trabalho(contas, executor, _montar([_d(180)] * 9))
    assert t["estado"] != "concluido" and leitor == [8, 8]


def test_o_prazo_acaba_sem_perder_o_que_ja_se_sabe(contas, executor, nucleo, leitor, monkeypatch):
    monkeypatch.setattr(trabalhos, "teto_ocr", lambda op, n: -1)
    giros, conf = _endireitar(contas, executor, [{"texto": FRASE, "giro": 270}, _d(180)])
    assert giros == [0, 0] and leitor == [] and conf["avisos"][0].startswith("A página 2 não pôde ser lida")


def test_pagina_pesada_vai_sozinha_e_a_grande_demais_fica_como_estava(contas, executor, nucleo, leitor, monkeypatch):
    dados = _montar([_d(180)] * 3)
    monkeypatch.setattr(orientacao, "MAX_POR_VEZ", 1)
    giros, _ = _endireitar(contas, executor, dados)
    assert giros == [180, 180, 180] and leitor == [1, 1, 1, 1]         # da segunda em diante, começa pelo lado que serviu na anterior
    leitor.clear()
    monkeypatch.setattr(orientacao, "maximo_da_folha", lambda config: 1)
    giros, conf = _endireitar(contas, executor, dados)
    assert giros is None and leitor == [] and conf["avisos"][0].startswith("As páginas 1, 2 e 3 não puderam ser lidas")


# ---------------------------------------------------------------- o contrato com o leitor isolado e a imagem
def test_a_leitura_rapida_le_tambem_a_folha_que_tem_carimbo():
    assert PdfCraft._args_ocr("pt", None) == {"engine": "tesseract", "language": "pt", "skip_text_pages": True}
    assert PdfCraft._args_ocr("pt", None, True) == {"engine": "tesseract", "language": "pt", "skip_text_pages": False, "dpi": 150}


def test_o_servico_leva_o_pedido_de_leitura_rapida(monkeypatch):
    base = {"idioma": "pt", "paginas": None, "tamanhos": [1]}
    assert verificador._pedido_ocr(base, False)["rapida"] is False and verificador._pedido_ocr({**base, "rapida": True}, False)["rapida"] is True
    for ruim in ({**base, "rapida": 1}, {**base, "rapida": "sim"}, {**base, "dpi": 9999}):
        with pytest.raises(ValueError):
            verificador._pedido_ocr(ruim, False)
    with pytest.raises(ValueError):
        verificador._pedido_ocr({**base, "rapida": True, "correcoes": []}, True)

    cli = verificador.ClienteVerificador("http://verificador", "t")
    monkeypatch.setattr(cli, "_pedir", lambda rota, corpo, ler, timeout_s: (rota, corpo[0]))
    assert cli.ler_ocr(b"%PDF-", "pt", None, rapida=True) == ("/ocr/ler", {"idioma": "pt", "paginas": None, "rapida": True})
    assert cli.ler_ocr(b"%PDF-", "pt", [1])[1] == {"idioma": "pt", "paginas": [1]}   # como sempre foi: um verificador anterior também entende


def test_o_tesseract_da_plataforma_nao_abre_mais_tarefas_que_o_conteiner_tem():
    """Sem o limite, uma folha levava de 11 a 14 s num contêiner de 2 processadores; com ele, 3 s, e a leitura é a mesma."""
    receita = (RAIZ / "plataforma" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"'exec env OMP_THREAD_LIMIT=2 /usr/bin/tesseract -c thresholding_method=2 \"\$@\"' > /usr/local/bin/tesseract-autospdf", receita)
    assert pdfcraft.PdfCraft("x", RAIZ / "build" / "nada-tmp", tesseract="/usr/local/bin/tesseract-autospdf")._ambiente()["PDFCRAFT_TESSERACT"].endswith("tesseract-autospdf")
