"""Correções da auditoria de segurança nas operações: custo sem teto, tarja fora do lugar e fórmulas no CSV.

Testes unitários, com dados sintéticos pequenos; os de demora têm prazo próprio e entradas que o código corrigido resolve
em uma fração dele.
"""

from __future__ import annotations

import base64
import csv
import datetime as dt
import io
import random
import re
import struct
import subprocess
import time
import tracemalloc
import zipfile

import pytest
from asn1crypto import pkcs12 as asn1_pkcs12
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from pypdf import PdfWriter, apply_configuration
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject, RectangleObject, TextStringObject

from autospdf import catalogo, certificados, exportacao, ferramentas_pdf, ia, imagem_cor, office, sinteticos, trabalhos
from imagem_png import png


def _pdf(*caixas: dict) -> bytes:
    w = PdfWriter()
    for c in caixas:
        p = w.add_blank_page(595, 842)
        for nome, valor in c.items():
            p[NameObject("/" + nome)] = NumberObject(valor) if isinstance(valor, int) else valor if isinstance(valor, ArrayObject) else RectangleObject(valor)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


# ---------------------------------------------------------------------------- texto por página
def _pdf_texto(paginas: int, conteudo: bytes, formularios: int = 0) -> bytes:
    """Páginas que dividem um só fluxo de conteúdo; `formularios` encadeia XObjects que chamam o seguinte 10 vezes."""
    w = PdfWriter()
    fonte = DictionaryObject({NameObject("/F"): DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                                                  NameObject("/BaseFont"): NameObject("/Helvetica")})})
    recursos, atual = DictionaryObject({NameObject("/Font"): fonte}), conteudo
    for _ in range(formularios):
        x = DecodedStreamObject()
        x.set_data(atual)
        x.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"), NameObject("/Resources"): recursos,
                  NameObject("/BBox"): RectangleObject((0, 0, 595, 842))})
        recursos = DictionaryObject({NameObject("/Font"): fonte, NameObject("/XObject"): DictionaryObject({NameObject("/X"): w._add_object(x)})})
        atual = b"/X Do " * 10
    fluxo = DecodedStreamObject()
    fluxo.set_data(atual)
    ref = w._add_object(fluxo)
    for _ in range(paginas):
        p = w.add_blank_page(595, 842)
        p[NameObject("/Contents")], p[NameObject("/Resources")] = ref, recursos
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


OLA = b"BT /F 12 Tf 72 700 Td (Ola mundo) Tj ET "


@pytest.mark.parametrize("limite, valor", [("MAX_PAGINAS_TEXTO", 5), ("MAX_CARACTERES_TEXTO", 40), ("MAX_CONTEUDO_PAGINA", 30), ("MAX_CONTEUDO_TEXTO", 200)])
def test_texto_por_pagina_tem_teto_e_nao_corta_calado(monkeypatch, limite, valor):
    pdf = _pdf_texto(6, OLA)
    assert ferramentas_pdf.texto_por_pagina(pdf) == ["Ola mundo"] * 6
    monkeypatch.setattr(ferramentas_pdf, limite, valor, raising=False)
    with pytest.raises(ferramentas_pdf.ErroPdf) as e:
        ferramentas_pdf.texto_por_pagina(pdf)
    assert e.value.codigo == "texto_extenso"


@pytest.mark.parametrize("pdf", [lambda: _pdf_texto(400, OLA * 300), lambda: _pdf_texto(1, OLA * 20, formularios=4)], ids=["paginas", "formularios"])
def test_texto_por_pagina_para_no_prazo(monkeypatch, pdf):
    dados = pdf()
    monkeypatch.setattr(ferramentas_pdf, "PRAZO_TEXTO_S", 0.3, raising=False)
    inicio = time.monotonic()
    with pytest.raises(ferramentas_pdf.ErroPdf) as e:
        ferramentas_pdf.texto_por_pagina(dados)
    assert e.value.codigo == "texto_extenso" and time.monotonic() - inicio < 2


def _pico_mb(chamada) -> float:
    tracemalloc.start()
    try:
        chamada()
        return tracemalloc.get_traced_memory()[1] / 1e6
    finally:
        tracemalloc.stop()


def _paginas_enormes(n: int, mb: int, formulario: bool = False) -> bytes:
    """Páginas com `mb` MB de desenho cada uma, que comprimidas não passam de alguns KB (PR 11)."""
    w = PdfWriter()
    for i in range(n):
        fluxo = DecodedStreamObject()
        fluxo.set_data(b"%% %d\n" % i + b"1 2 m 3 4 l S " * (mb * 1_000_000 // 14))
        p = w.add_blank_page(595, 842)
        fonte = DictionaryObject({NameObject("/F"): DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                                                      NameObject("/BaseFont"): NameObject("/Helvetica")})})
        p[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonte})
        p[NameObject("/Contents")] = w._add_object(fluxo.flate_encode())
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_texto_por_pagina_nao_acumula_o_conteudo_das_paginas():
    """O pypdf guarda o conteúdo descomprimido de cada página: um PDF de poucos KB enchia a memória do trabalhador."""
    dados = _paginas_enormes(12, 8)
    assert len(dados) < 400_000
    assert _pico_mb(lambda: ferramentas_pdf.texto_por_pagina(dados)) < 50


def test_conferencias_da_uniao_e_da_numeracao_tambem_nao_acumulam():
    dados = _paginas_enormes(6, 8)
    assert _pico_mb(lambda: trabalhos.conferir_ordem([dados], dados)) < 50
    assert _pico_mb(lambda: trabalhos._conferir_bates(dados, dados, [""] * 6)) < 50


def test_texto_repetido_por_um_formulario_para_no_teto(monkeypatch):
    """Um desenho pequeno chamado milhares de vezes repete o texto a cada chamada: a conta é feita durante a página."""
    monkeypatch.setattr(ferramentas_pdf, "MAX_CARACTERES_TEXTO", 100_000)
    dados = _pdf_texto(1, b"BT /F 12 Tf 72 700 Td (" + b"a" * 5_000 + b") Tj ET ", formularios=3)   # 1.000 vezes: 5 milhões de letras

    def ler():
        with pytest.raises(ferramentas_pdf.ErroPdf) as e:
            ferramentas_pdf.texto_por_pagina(dados)
        assert e.value.codigo == "texto_extenso"

    assert _pico_mb(ler) < 5


def test_pagina_que_passa_do_limite_do_leitor_e_erro_e_nao_pagina_vazia():
    """Lida como vazia, a página não entrava na conferência, e o OCR dizia que ela ficou sem texto."""
    with apply_configuration(stream_parsing_work_maximum_count=1000), pytest.raises(ferramentas_pdf.ErroPdf) as e:
        ferramentas_pdf.texto_por_pagina(_pdf_texto(1, OLA * 1000))
    assert e.value.codigo == "texto_extenso"


def test_texto_por_pagina_aceita_limites_menores_para_a_consulta():
    pdf = _pdf_texto(3, OLA, formularios=1)
    assert ferramentas_pdf.texto_por_pagina(pdf, **ferramentas_pdf.LIMITES_CONSULTA) == ferramentas_pdf.texto_por_pagina(pdf)
    assert ferramentas_pdf.texto_por_pagina(pdf)[0].count("Ola mundo") == 10
    with pytest.raises(ferramentas_pdf.ErroPdf, match="2 páginas"):
        ferramentas_pdf.texto_por_pagina(pdf, max_paginas=2)


# ---------------------------------------------------------------------------- comparação
def _comparar(monkeypatch, a: list[str], b: list[str]) -> dict:
    monkeypatch.setattr(ferramentas_pdf, "texto_por_pagina", lambda dados, **_: list(a if dados == b"a" else b))
    return ferramentas_pdf.comparar(b"a", b"b")


def _lado(pagina: dict, tipo: str) -> str:
    return " ".join(t["texto"] for t in pagina["trechos"] if t["tipo"] in ("igual", tipo) and t["texto"])


def test_comparacao_de_palavras_repetidas_tem_teto_de_custo(monkeypatch):
    monkeypatch.setattr(ferramentas_pdf, "MAX_CUSTO_PAR", 200_000, raising=False)
    a, b = "início " + "a " * 600 + "fim", "início " + ("a " * 9 + "b ") * 60 + "fim"
    inicio = time.monotonic()
    r = _comparar(monkeypatch, [a, "Cláusula: prazo de 10 dias"], [b, "Cláusula: prazo de 15 dias"])
    assert time.monotonic() - inicio < 1.0
    cara, normal = r["paginas"]
    assert cara["estado"] == "alterada" and cara["detalhada"] is False
    assert _lado(cara, "removido") == a and _lado(cara, "adicionado") == b      # nada do texto some
    assert cara["trechos"][0]["tipo"] == "igual" and cara["trechos"][0]["texto"].startswith("início")
    assert {"tipo": "removido", "texto": "10"} in normal["trechos"] and "detalhada" not in normal
    assert r["resumo"]["paginas_sem_detalhe"] == 1 and "sem detalhar" in r["resumo"]["aviso"]


def test_comparacao_tem_teto_para_o_documento_inteiro(monkeypatch):
    monkeypatch.setattr(ferramentas_pdf, "MAX_CUSTO_COMPARACAO", 500, raising=False)
    a = [f"pagina {i} " + " ".join(f"p{i}x{k}" for k in range(50)) + " velho" for i in range(30)]
    r = _comparar(monkeypatch, a, [t.replace("velho", "novo") for t in a])
    assert "detalhada" not in r["paginas"][0] and r["paginas"][-1]["detalhada"] is False
    assert 0 < r["resumo"]["paginas_sem_detalhe"] < 30 and r["resumo"]["alteradas"] == 30


def test_pareamento_de_paginas_repetidas_tem_teto(monkeypatch):
    monkeypatch.setattr(ferramentas_pdf, "MAX_CUSTO_PAREAMENTO", 1000, raising=False)
    a = ["capa"] + [""] * 200 + ["fim"]
    b = ["capa"] + ["" if i % 2 else f"n{i}" for i in range(200)] + ["extra", "fim"]
    r = _comparar(monkeypatch, a, b)
    assert "pela posição" in r["resumo"]["aviso"]
    assert [r["paginas"][i]["estado"] for i in (0, -1)] == ["igual", "igual"]
    assert {p["pagina_a"] for p in r["paginas"]} - {None} == set(range(1, 203))
    assert {p["pagina_b"] for p in r["paginas"]} - {None} == set(range(1, 204))


def test_comparacao_de_documento_comum_nao_muda(monkeypatch):
    import difflib
    sorteio = random.Random(7)
    vocabulario = ["de", "a", "o", "que", "e"] * 20 + [f"palavra{i}" for i in range(300)]
    a = [" ".join(sorteio.choices(vocabulario, k=500)) for _ in range(6)]
    b = [" ".join("novo" if sorteio.random() < 0.05 else p for p in t.split()) for t in a]
    b.insert(3, "página inserida")
    r = _comparar(monkeypatch, a, b)
    assert set(r["resumo"]) == {"paginas_a", "paginas_b", "iguais", "alteradas", "sem_texto"}
    for p in r["paginas"]:
        assert set(p) == {"pagina", "pagina_a", "pagina_b", "estado", "trechos"}
        if p["pagina_a"] and p["pagina_b"]:
            pa, pb = a[p["pagina_a"] - 1].split(), b[p["pagina_b"] - 1].split()
            esperado = []
            for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=pa, b=pb, autojunk=False).get_opcodes():
                if tag == "equal":
                    esperado.append({"tipo": "igual", "texto": " ".join(pa[i1:i2])})
                if tag in ("delete", "replace"):
                    esperado.append({"tipo": "removido", "texto": " ".join(pa[i1:i2])})
                if tag in ("insert", "replace"):
                    esperado.append({"tipo": "adicionado", "texto": " ".join(pb[j1:j2])})
            assert p["trechos"] == esperado


# ---------------------------------------------------------------------------- tarja por área
AREA = {"pagina": 1, "x": 0.2, "y": 0.3, "largura": 0.25, "altura": 0.1}


@pytest.mark.parametrize("caixas, visivel", [
    ({"CropBox": (0, 0, 595, 1684)}, (0, 0, 595, 842)),
    ({"CropBox": (-100, -200, 500, 900)}, (0, 0, 500, 842)),
    ({"CropBox": (0, 0, 595, 1684), "Rotate": 90}, (0, 0, 595, 842)),
    ({"MediaBox": (20, 30, 600, 800), "CropBox": (-50, 50, 700, 900)}, (20, 50, 600, 800)),
    ({"CropBox": (50, 300, 500, 800)}, (50, 300, 500, 800)),     # recorte comum: nada muda
])
def test_tarja_usa_a_parte_do_recorte_que_esta_dentro_da_pagina(caixas, visivel):
    x0, y0, x1, y1 = visivel
    pdf = _pdf(caixas)
    c = {k.partition(".")[2]: v for k, v in ferramentas_pdf.campos_tarja(pdf, [AREA])}
    girada = caixas.get("Rotate") == 90
    fx, fy, fw, fh = (0.3, 1 - 0.2 - 0.25, 0.1, 0.25) if girada else (0.2, 0.3, 0.25, 0.1)
    larg, alt = x1 - x0, y1 - y0
    assert float(c["x"]) == pytest.approx(x0 + fx * larg, abs=0.01) and float(c["width"]) == pytest.approx(fw * larg, abs=0.01)
    # o núcleo desenha em altura visível - y - altura da tarja
    assert alt - float(c["y"]) - float(c["height"]) == pytest.approx(y0 + (1 - fy - fh) * alt, abs=0.01)
    assert ferramentas_pdf.info_paginas(pdf)["tamanhos"] == [[alt, larg] if girada else [larg, alt]]


@pytest.mark.parametrize("caixas", [
    {"CropBox": (1000, 1000, 1200, 1200)},                                                        # fora da página
    {"CropBox": (0, 0, 0, 842)},
    {"MediaBox": (10_000_000, 0, 10_000_595, 842), "CropBox": (10_000_000, 0, 10_000_595, 842)},  # além da precisão do núcleo
    {"CropBox": ArrayObject([NumberObject(0), NumberObject(0), NumberObject(595)])},
    {"CropBox": ArrayObject([NumberObject(0), NumberObject(0), TextStringObject("595"), NumberObject(842)])},
])
def test_tarja_recusa_pagina_com_medidas_duvidosas(caixas):
    with pytest.raises(ferramentas_pdf.ErroPdf) as e:
        ferramentas_pdf.campos_tarja(_pdf(caixas), [AREA])
    assert e.value.codigo == "medidas_invalidas"


# ---------------------------------------------------------------------------- adicionar imagem
def _chamadas(pdf: bytes, **params) -> list:
    op = catalogo.OPERACOES["adicionar_imagem"]
    imagem = base64.b64encode(png(*params.pop("medida", (20, 10)))).decode()
    return imagem_cor.chamadas(op, pdf, catalogo.validar_parametros(op, {"imagem": imagem, **params}))


def _paginas(chamadas: list) -> list[str]:
    return [dict(campos)["pageNumbers"] for campos, _ in chamadas]


def test_paginas_de_tamanhos_diferentes_vao_juntas_quando_o_pedido_e_o_mesmo():
    pdf = _pdf(*({"MediaBox": (0, 0, 595 + i, 842 + i)} for i in range(120)))
    todas = ",".join(map(str, range(1, 121)))
    assert _paginas(_chamadas(pdf)) == [todas]
    assert _paginas(_chamadas(pdf, posicao="personalizada", x=10, y=10)) == [todas]


def test_adicionar_imagem_recusa_chamadas_demais(monkeypatch):
    monkeypatch.setattr(imagem_cor, "MAX_CHAMADAS_IMAGEM", 5, raising=False)
    larga = {"medida": (200, 10), "altura": 100}     # não cabe: a altura depende da largura de cada página
    assert len(_chamadas(_pdf(*({"MediaBox": (0, 0, 300 + i, 842)} for i in range(5))), **larga)) == 5
    with pytest.raises(ferramentas_pdf.ErroPdf) as e:
        _chamadas(_pdf(*({"MediaBox": (0, 0, 300 + i, 842)} for i in range(6))), **larga)
    assert e.value.codigo == "tamanhos_demais"


# ---------------------------------------------------------------------------- certificado
def _p12(iteracoes: int = 2048, senha: bytes = b"segredo", chave=None) -> bytes:
    chave = chave or ec.generate_private_key(ec.SECP256R1())
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Pessoa de Teste")])
    inicio = dt.datetime(2026, 1, 1)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key()).serial_number(255)
            .not_valid_before(inicio).not_valid_after(inicio + dt.timedelta(days=900))
            .sign(chave, None if isinstance(chave, ed25519.Ed25519PrivateKey) else hashes.SHA256()))
    cifra = (serialization.PrivateFormat.PKCS12.encryption_builder().kdf_rounds(iteracoes)
             .key_cert_algorithm(pkcs12.PBES.PBESv2SHA256AndAES256CBC).hmac_hash(hashes.SHA256()).build(senha))
    return pkcs12.serialize_key_and_certificates(b"teste", chave, cert, None, cifra)


def test_certificado_com_derivacao_cara_para_no_prazo(monkeypatch):
    pfx = asn1_pkcs12.Pfx.load(_p12())
    pfx["mac_data"]["iterations"] = 40_000_000
    caro = pfx.dump(force=True)
    assert len(caro) < 2000
    monkeypatch.setattr(certificados, "PRAZO_LEITURA_S", 1.5, raising=False)
    inicio = time.monotonic()
    with pytest.raises(certificados.ErroCertificado) as e:
        certificados.ler_pkcs12(caro, "segredo")
    assert e.value.codigo == "certificado_demorado" and time.monotonic() - inicio < 2.4


def test_leitura_do_certificado_continua_igual():
    info = certificados.ler_pkcs12(_p12(), "segredo")
    assert (info.titular, info.numero_serie, info.algoritmo, info.autoassinado) == ("Pessoa de Teste", "ff", "EC secp256r1", True)
    assert info.valido_de == dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    assert certificados.ler_pkcs12(_p12(chave=rsa.generate_private_key(65537, 2048)), "segredo").algoritmo == "RSA 2048"
    assert certificados.ler_pkcs12(_p12(senha="açaí ✓".encode()), "açaí ✓").titular == "Pessoa de Teste"
    sem_chave = pkcs12.serialize_java_truststore([pkcs12.PKCS12Certificate(
        pkcs12.load_key_and_certificates(_p12(), b"segredo")[1], b"x")], serialization.BestAvailableEncryption(b"segredo"))
    for dados, senha, codigo in ((_p12(), "errada", "senha_certificado_incorreta"), (b"\x30\x03abc", "x", "certificado_invalido"),
                                 (sem_chave, "segredo", "certificado_sem_chave"),
                                 (_p12(chave=rsa.generate_private_key(65537, 1024)), "segredo", "chave_fraca"),
                                 (_p12(chave=ed25519.Ed25519PrivateKey.generate()), "segredo", "algoritmo_nao_suportado")):
        with pytest.raises(certificados.ErroCertificado) as e:
            certificados.ler_pkcs12(dados, senha)
        assert e.value.codigo == codigo


def test_falha_do_processo_de_leitura_nao_vira_senha_incorreta(monkeypatch):
    """Senha incorreta conta para o bloqueio do certificado: falha do servidor não pode contar."""
    monkeypatch.setattr(certificados.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, b"", b"MAC password"))
    with pytest.raises(certificados.ErroCertificado) as e:
        certificados.ler_pkcs12(_p12(), "segredo")
    assert (e.value.codigo, e.value.status) == ("leitura_indisponivel", 503)


# ---------------------------------------------------------------------------- pacotes Office
def _sobreposto(entradas: int, sobra: int) -> bytes:
    """ZIP em que todas as entradas do diretório central apontam para o mesmo fluxo, seguido de bytes sem uso."""
    import zlib
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    fluxo = c.compress(b"") + c.flush() + bytes(sobra)
    local = struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0, 8, 0, 0, 0, len(fluxo), 0, 1, 0) + b"a" + fluxo
    central = b""
    for i in range(entradas):
        nome = f"n{i}".encode()
        central += struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, 0, 8, 0, 0, 0, len(fluxo), 0, len(nome), 0, 0, 0, 0, 0, 0) + nome
    return local + central + struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, entradas, entradas, len(central), len(local), 0)


def test_pacote_com_entradas_sobrepostas_e_recusado_sem_ler_as_partes(monkeypatch):
    lidas = []
    original = office._expandido
    monkeypatch.setattr(office, "_expandido", lambda *a: lidas.append(1) or original(*a))
    with pytest.raises(office.OfficeInvalido):
        with office.abrir_pacote("docx", _sobreposto(50, 10_000), office.MAX_EXPANDIDO):
            pass
    assert not lidas


def test_trecho_comprimido_e_lido_em_blocos(monkeypatch):
    """O que vem depois do fim do fluxo não é copiado, e a entrada chega ao descompressor aos poucos."""
    tamanhos = []
    real = office.zlib.decompressobj

    class Espiao:
        def __init__(self, *a):
            self.d = real(*a)

        def decompress(self, dados, maximo):
            tamanhos.append(len(dados))
            return self.d.decompress(dados, maximo)

        def __getattr__(self, nome):
            return getattr(self.d, nome)

    monkeypatch.setattr(office.zlib, "decompressobj", Espiao)
    with office.abrir_pacote("docx", _sobreposto(1, 3_000_000), office.MAX_EXPANDIDO):
        pass
    assert sum(tamanhos) < 200_000


def test_pacote_comum_continua_aceito():
    conteudo = random.Random(3).randbytes(700_000) + bytes(5_000_000)
    pacote = sinteticos.acrescentar_zip(sinteticos.docx("Olá"), {"word/media/x.bin": conteudo, "word/media/vazio.bin": b""})
    assert office.validar("a.docx", pacote).dados == pacote
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_STORED) as z:
        z.writestr("a.txt", b"x" * 1000)
    with office.abrir_pacote("cbz", b.getvalue(), office.MAX_EXPANDIDO) as z:
        assert z.namelist() == ["a.txt"]


# ---------------------------------------------------------------------------- expressão regular da tarja
def _tarjar(termos: str, regex: bool = True) -> dict:
    return catalogo.validar_parametros(catalogo.OPERACOES["tarjar_texto"], {"termos": termos, "regex": regex})


@pytest.mark.parametrize("padrao, achado", [
    (r"\d{3}\.\d{3}\.\d{3}-\d{2}", "111.222.333-44"), (r"\d{3}\.?\d{3}\.?\d{3}-?\d{2}", "11122233344"),
    (r"\b\d{11}\b", "11122233344"), (r"(?<!\d)\d{11}(?!\d)", "11122233344"), (r"CPF:?\s*\d{3}[.\d-]{8,11}", "CPF: 111.222.333-44"),
    (r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", "11.222.333/0001-44"), (r"\d{2}(?:\.\d{3}){2}/\d{4}-\d{2}", "11.222.333/0001-44"),
    (r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}", "0001234-56.2026.8.26.0100"),
    (r"\d{1,7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4}", "00012345620268260100"),
    (r"OAB/?\s?[A-Z]{2}\s*(?:n[º°.]?\s?)?\d{1,3}\.?\d{3}", "OAB/SP 123.456"), (r"OAB/SP \d+", "OAB/SP 123456"),
    (r"\(?\d{2}\)?\s?9?\d{4}-?\d{4}", "(11) 98765-4321"), (r"(\+55\s?)?\(\d{2}\) \d{4,5}-\d{4}", "+55 (11) 98765-4321"),
    (r"\d{1,2}/\d{1,2}/\d{2,4}", "21/12/2026"), (r"\d{1,2} de (janeiro|fevereiro|março) de \d{4}", "1 de março de 2026"),
    (r"R\$\s?\d{1,3}(\.\d{3}){0,5},\d{2}", "R$ 1.234.567,89"), (r"\d+", "123"), (r"\b\d+\b", "123"), (r"Nome: .+", "Nome: Ana Souza"),
    (r"[\w.]{1,64}@[\w.]{1,64}\.\w{2,10}", "ana@exemplo.com.br"), (r"Jo[ãa]o|Maria", "Maria"), (r"[^\s]+", "abc"), (r"a\.b\[c\]", "a.b[c]"),
    (r"\b\w+@", "ana@"), (r"RG\s*\d{2}\.\d{3}", "RG   12.345"),
])
def test_padroes_comuns_continuam_aceitos(padrao, achado):
    assert _tarjar(padrao)["termos"] == padrao
    assert re.search(padrao, achado).group() == achado


@pytest.mark.parametrize("padrao", [
    r"(a+)+$", r"(a*)*b", r"(\w+\s?)*x", r"([a-z]+)*\d", r"(a|a)*b", r"(a|ab)+c", r"(?:\d|\d\d){1,50}x", r"(a{1,30}){1,30}b", r"((a?){20}){20}b",
    r"(\d)\1", r"(?<n>a)\k<n>", r".*.*x", r"\d*\d*x", r"\s*\s*x", r"\w+x", r".*x", r"a\s*:?\s*b", r"a{1,999}a{1,999}b", r"a{1,99}a{1,99}a{1,99}b",
    r"a{5000}", r"(a{900}){900}b", r"(?:a?){30}a{30}", r"a++b", r"(?>a+)b", r"(?=.*a)b", r"(?s).x", r"\Qa\E", r"\p{L}", r"\x41",
    r"[a-z&&[^b]]", r"[a", r"(a", r"a)", r"*a", r"a{", r"a{3,1}", r"[z-a]", "a\\", r"\b+", r"(((((((((((a)))))))))))", "x" * 600,
    r"(\d+|x)y", r"(?:x\d+)?y",
])
def test_padroes_caros_ou_fora_do_subconjunto_sao_recusados(padrao):
    inicio = time.monotonic()
    with pytest.raises(catalogo.ParametroInvalido) as e:
        _tarjar("123\n" + padrao)
    assert "linha 2" in e.value.mensagem and time.monotonic() - inicio < 0.5
    if len(padrao) > 4:
        assert padrao not in e.value.mensagem     # o termo é sigiloso
    assert _tarjar(padrao, regex=False)["termos"] == padrao     # como texto literal, vale qualquer coisa


def test_soma_dos_padroes_tambem_tem_teto():
    linha = r"\d{1,60}\d{1,60}x"
    assert _tarjar(linha)
    with pytest.raises(catalogo.ParametroInvalido, match="em conjunto"):
        _tarjar("\n".join([linha] * 40))
    assert _tarjar("\n".join(f"Fulano de Tal {i}" for i in range(900)))     # lista longa de nomes


def test_passo_de_automacao_tambem_e_conferido():
    from autospdf import automacoes
    with pytest.raises(automacoes.ErroAutomacao):
        automacoes.validar_passos([{"operacao": "tarjar_texto", "parametros": {"termos": "(a+)+$", "regex": True}}])


# ---------------------------------------------------------------------------- CSV
@pytest.mark.parametrize("celula", [
    "x,=HYPERLINK(1)", "x, =HYPERLINK(1)", 'x,"=HYPERLINK(1)', "x\t=1+1", "x;=1+1", "x\n=1+1", "x,@SUM(1)", "x,+cmd|' /C calc'!A0", "x,-cmd|' /C calc'!A0",
    "x,,=1+1", "x,\t=1+1", " =1+1", "=1+1", "\t=1+1", "\r=1+1", "-1,=HYPERLINK(1)",
])
def test_csv_nao_deixa_formula_ativa_em_nenhum_separador(celula):
    dados = exportacao.csv_brasileiro([[celula, "fim"], ["a", celula]]).decode("utf-8-sig")
    for separador in ";,\t":
        for linha in csv.reader(io.StringIO(dados, newline=""), delimiter=separador):
            for c in linha:
                inicio = c.lstrip(' \t\r\n"')
                assert not inicio.startswith(("=", "@")) and not (inicio[:1] in ("+", "-") and "|" in inicio), (separador, linha)


def test_csv_preserva_numeros_e_texto_comum():
    comuns = ["-12,50", "-1.234,56", "- 5", "R$ -3,00", "-10%", "saldo, -12,50", "Rua A, 10 - Centro", "a, - b", "x\n- item", "ana@exemplo.com", "a=b", "1,2",
              "Silva, Ana", "a; b", 'diz "oi"']
    dados = exportacao.csv_brasileiro([comuns]).decode("utf-8-sig")
    assert next(csv.reader(io.StringIO(dados, newline=""), delimiter=";")) == comuns
    assert exportacao.csv_brasileiro([["-12,50", "=1", "-x"]]) == "\ufeff-12,50;'=1;'-x\r\n".encode()


# ---------------------------------------------------------------------------- páginas para a IA
def test_selecao_repetida_de_paginas_nao_e_quadratica():
    inicio = time.monotonic()
    assert ia.ler_paginas(",".join(["1-6000"] * 12), 6000) == list(range(1, 6001))
    assert time.monotonic() - inicio < 0.3
    assert ia.ler_paginas("5, 1-3,2-4", 9) == [1, 2, 3, 4, 5]


# ---------------------------------------------------------------------------- conferência das exportações
@pytest.mark.parametrize("tabelas", [False, True])
def test_conferencia_da_exportacao_tem_teto_de_busca(monkeypatch, tabelas):
    """Cada palavra que não aparece solta é procurada no texto inteiro: palavras vezes texto, sem prazo, no trabalhador."""
    palavras = [f"p{i}x" for i in range(3000)]
    lidas, saida = " ".join(palavras), " ".join(f"q{i}y" for i in range(3000))
    monkeypatch.setattr(exportacao, "texto_por_pagina", lambda pdf: [saida if tabelas else lidas])

    def conferir():
        return exportacao._celulas_no_pdf(b"", [[palavras]]) if tabelas else exportacao.conferir_texto(b"", saida)

    assert conferir() in (False, {"estado": "divergente", "leitor": "pypdf", "palavras": 3000, "encontradas": 0})
    monkeypatch.setattr(exportacao, "MAX_BUSCA", 1_000_000, raising=False)
    with pytest.raises(ferramentas_pdf.ErroPdf) as e:
        conferir()
    assert e.value.codigo == "texto_extenso"


def test_conferencia_da_exportacao_acha_palavras_juntas_e_nao_gasta_com_as_soltas(monkeypatch):
    monkeypatch.setattr(exportacao, "texto_por_pagina", lambda pdf: ["contrato social da empresa"])
    monkeypatch.setattr(exportacao, "MAX_BUSCA", 60, raising=False)
    assert exportacao.conferir_texto(b"", "contratosocial da empresa")["estado"] == "conferida"
    assert exportacao._celulas_no_pdf(b"", [[["contrato", "social", "empresa"]]]) is True
