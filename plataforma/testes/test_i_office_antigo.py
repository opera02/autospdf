"""Office 97-2003 (DOC, XLS, PPT) e arquivos com macro → PDF. A macro é recusada por padrão e só passa com a declaração de
aceite de riscos da própria pessoa, na interface; em nenhum caso ela é executada (ADR 67)."""

from __future__ import annotations

import dataclasses
import io
import os
import struct
import sys
import tracemalloc
import zipfile
from pathlib import Path

import pytest
from pypdf import PdfReader

from autospdf import conversoes, office, ole2, riscos, sinteticos

RAIZ = Path(__file__).resolve().parents[2]
DADOS = Path(__file__).parent / "dados"
XLS = (DADOS / "planilha-antiga.xls").read_bytes()
PPT = (DADOS / "apresentacao-antiga.ppt").read_bytes()
ACEITE = riscos.RISCOS["office_macro"].aceite


def _enviar(usuario, nome, dados, **campos):
    return usuario.post("/api/v1/arquivos/de-office", files={"arquivo": (nome, dados, "application/octet-stream")}, data=campos)


def _texto(usuario, corpo) -> str:
    r = usuario.get(f"/api/v1/versoes/{corpo['versao_atual']['id']}/conteudo")
    assert r.status_code == 200
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(r.content)).pages)


def _biff(*registros: tuple[int, bytes]) -> bytes:
    return b"".join(struct.pack("<HH", t, len(d)) + d for t, d in ((0x0809, bytes(16)), *registros, (0x000A, b"")))


def _planilha(tipo: int) -> tuple[int, bytes]:
    return 0x0085, struct.pack("<IBB", 0, 0, tipo) + b"\x05\x00Plan1"


# ---------------------------------------------------------------- formatos antigos
@pytest.mark.parametrize("nome, dados, esperado, formato", [
    ("Contrato.doc", sinteticos.doc_antigo("Contrato de honorários", "Cláusula primeira: ação e R$ 1.234,56."), "Cláusula primeira: ação", "doc"),
    ("Modelo.dot", sinteticos.doc_antigo("Modelo de procuração"), "Modelo de procuração", "doc"),
    ("Custas.xls", XLS, "Preparo recursal", "xls"),
    ("Modelo.xlt", XLS, "Diligência", "xls"),
    ("Sustentação.ppt", PPT, "Sustentação oral", "ppt"),
    ("Sustentação.pps", PPT, "Pedido e conclusão", "ppt"),
    ("Modelo.pot", PPT, "Sustentação oral", "ppt"),
], ids=lambda v: v if isinstance(v, str) and "." in v and " " not in v else "")
def test_formato_antigo_vira_pdf(contas, estado, nome, dados, esperado, formato):
    ana = contas["ana"]
    r = _enviar(ana, nome, dados, pasta="/Antigos")
    assert r.status_code == 201, r.text
    assert r.json()["nome"] == nome.rsplit(".", 1)[0] + ".pdf"
    assert esperado in _texto(ana, r.json())
    with estado.banco.conexao() as c:
        a = c.execute("SELECT detalhe FROM auditoria WHERE acao = 'documento.converter_office' AND objeto_id = %s", (r.json()["id"],)).fetchone()
    assert a["detalhe"]["formato"] == formato and "aceite" not in a["detalhe"]


def test_extensao_antiga_com_conteudo_novo_usa_o_formato_real():
    """Sistemas de tribunais e editores gravam RTF ou Office novo com a extensão antiga: vale o conteúdo."""
    for nome, dados, formato in (("a.doc", rb"{\rtf1\ansi Nota\par}", "rtf"), ("a.doc", sinteticos.docx("a"), "docx"),
                                 ("a.xls", sinteticos.xlsx([["a"]]), "xlsx"), ("a.ppt", sinteticos.pptx("a"), "pptx")):
        d = office.validar(nome, dados)
        assert (d.formato, d.macro) == (formato, False)
    assert office.validar("a.doc", sinteticos.docm("a")).macro


@pytest.mark.parametrize("nome, dados, trecho", [
    ("planilha.doc", XLS, "não é .doc"), ("texto.xls", sinteticos.doc_antigo("a"), "não é .xls"), ("a.ppt", sinteticos.doc_antigo("a"), "não é .ppt"),
    ("a.doc", b"texto comum", "não é .doc"), ("a.xls", b"<html><table></table></html>", "não é .xls"),
    ("a.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600), "não é .doc"),
    ("a.doc", sinteticos.doc_antigo("a")[:3000], "não é .doc"),
    ("a.doc", sinteticos.doc_antigo("a", cifrado=True), "senha"),
    ("a.xls", sinteticos.ole2({"Workbook": _biff((0x002F, bytes(54)), _planilha(0))}), "senha"),
    ("a.docx", sinteticos.ole2({"EncryptedPackage": b"x", "EncryptionInfo": b"x"}), "senha"),
    ("a.ppt", sinteticos.ole2({"PowerPoint Document": b"", "Current User": struct.pack("<HHIII", 0, 0x0FF6, 20, 20, 0xF3D1C4DF)}), "senha"),
])
def test_conteudo_errado_danificado_ou_com_senha_e_recusado(nome, dados, trecho):
    with pytest.raises(office.OfficeInvalido, match=trecho):
        office.validar(nome, dados)


def test_ole2_com_cadeia_em_circulo_nao_trava():
    d = bytearray(sinteticos.doc_antigo("a"))
    fat = struct.unpack_from("<I", d, 76)[0]
    struct.pack_into("<I", d, 512 * (fat + 1), 0)  # o primeiro setor do WordDocument aponta para ele mesmo
    with pytest.raises(office.OfficeInvalido):
        office.validar("a.doc", bytes(d))


def test_ole2_com_corte_fora_do_padrao_e_recusado():
    """O corte do mini-FAT é fixo no formato. Se valesse o do arquivo, uma cadeia em círculo ali encheria a memória."""
    d = bytearray(sinteticos.doc_antigo("a"))
    struct.pack_into("<I", d, 56, 64 * 1000)
    with pytest.raises(ole2.Ole2Invalido):
        ole2.Ole2(bytes(d))


def test_ole2_nao_multiplica_a_memoria():
    """Uma tabela de alocação que se repete ocupa, no máximo, algumas vezes o tamanho do arquivo."""
    setores = 4096
    cab = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(16) + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + bytes(6)
    cab += struct.pack("<IIIIIIIII", 0, setores, 0, 0, 4096, 0xFFFFFFFE, 0, 1, 32) + struct.pack("<109I", *[0] * 109)
    corpo = struct.pack("<128I", *[7_000_000] * 128)
    corpo += b"".join(struct.pack("<128I", *[0] * 127, i + 2 if i < setores - 2 else 0xFFFFFFFE) for i in range(setores - 1))
    tracemalloc.start()
    try:
        with pytest.raises(ole2.Ole2Invalido):
            ole2.Ole2(cab + corpo)
        assert tracemalloc.get_traced_memory()[1] < 5 * len(cab + corpo)
    finally:
        tracemalloc.stop()


def test_planilha_cortada_no_meio_de_um_registro_e_recusada():
    d = struct.pack("<HH", 0x0809, 16) + bytes(16) + struct.pack("<HH", 0x0001, 4068) + bytes(4068) + struct.pack("<HH", 0x0085, 100)
    assert len(d) == 4096
    with pytest.raises(office.OfficeInvalido, match="não é .xls"):
        office.validar("a.xls", sinteticos.ole2({"Workbook": d}))


# ---------------------------------------------------------------- macro
def _membros(pacote: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(pacote)) as z:
        return {n: z.read(n) for n in z.namelist()}


def _trocar(pacote: bytes, *trocas: tuple[bytes, bytes]) -> bytes:
    """O mesmo pacote com o texto trocado no conteúdo das partes XML e nos nomes das partes."""
    novo = {}
    for n, d in _membros(pacote).items():
        for a, b in trocas:
            n, d = n.replace(a.decode(), b.decode()), d if n.endswith(".bin") else d.replace(a, b)
        novo[n] = d
    return sinteticos._zipar(novo)


# O nome da parte é livre no formato: quem a liga ao documento é o tipo da relação ou o tipo de conteúdo.
OUTRO_NOME = _trocar(sinteticos.docm("a"), (b"vbaProject.bin", b"proj.bin"))
SO_RELACAO = _trocar(sinteticos.docm("a"), (b"vbaProject.bin", b"estilo.xml"), (b"application/vnd.ms-office.vbaProject", b"application/octet-stream"),
                     (b"application/vnd.ms-word.document.macroEnabled.main+xml", b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"),
                     (b"relationships/vbaProject", b"relationships/vba&#80;roject"))
GRAFIA = _trocar(sinteticos.docm("a"), (b"vbaProject.bin", b"PRO%6a.bin"))
SO_TIPO = _trocar(sinteticos.docm("a"), (b"vbaProject.bin", b"proj.bin"), (b"2006/relationships/vbaProject", b"2006/relationships/outro"),
                  (b"application/vnd.ms-word.document.macroEnabled.main+xml", b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"))
MACRO_4 = _trocar(sinteticos.xlsm([["a"]]), (b"vbaProject.bin", b"folha9.xml"), (b"relationships/vbaProject", b"relationships/xlMacrosheet"),
                  (b"application/vnd.ms-office.vbaProject", b"application/octet-stream"),
                  (b"application/vnd.ms-excel.sheet.macroEnabled.main+xml", b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"))

COM_MACRO = [
    ("a.docx", sinteticos.acrescentar_zip(_trocar(sinteticos.docx("a"), (b"</Types>", b'<Override PartName="/word/embeddings/p.xlsm" '
                                          b'ContentType="application/vnd.ms-excel.sheet.macroEnabled.12"/></Types>')), {"word/embeddings/p.xlsm": sinteticos.xlsm([["a"]])})),
    ("a.docm", OUTRO_NOME), ("a.docx", SO_RELACAO), ("a.docx", SO_TIPO), ("a.xlsx", MACRO_4),
    ("a.docm", sinteticos.docm("a")), ("a.xlsm", sinteticos.xlsm([["a"]])), ("a.pptm", sinteticos.pptm("a")),
    ("a.docx", sinteticos.acrescentar_zip(sinteticos.docx("a"), {"word/vbaProject.bin": b"x"})),
    ("a.xlsx", sinteticos.acrescentar_zip(sinteticos.xlsx([["a"]]), {"xl/macrosheets/sheet1.xml": b"<x/>"})),
    ("a.odt", sinteticos.acrescentar_zip(sinteticos.odt("a"), {"Basic/Standard/Modulo.xml": b"<x/>"})),
    ("a.odt", sinteticos.acrescentar_zip(sinteticos.odt("a"), {"Scripts/python/x.py": b"x"})),
    ("a.odt", sinteticos.acrescentar_zip(sinteticos.odt("a"), {"B%61sic/Standard/Modulo.xml": b"<x/>"})),    # o mesmo nome, com outra grafia
    ("a.doc", sinteticos.doc_antigo("a", pastas=("Macros",))),
    ("a.xls", sinteticos.ole2({"Workbook": _biff(_planilha(0))}, ("_VBA_PROJECT_CUR",))),
    ("a.xls", sinteticos.ole2({"Workbook": _biff(_planilha(1))})),            # macro do Excel 4.0, sem projeto VBA
    ("a.ppt", sinteticos.ole2({"PowerPoint Document": bytes(64) + struct.pack("<HHIIII", 2, 0x0400, 12, 1, 1, 2), "Current User": b""})),
]


@pytest.mark.parametrize("nome, dados", COM_MACRO)
def test_macro_e_reconhecida_em_todos_os_formatos(nome, dados):
    assert office.validar(nome, dados).macro


@pytest.mark.parametrize("nome, dados", [
    ("a.docx", sinteticos.docx("a")), ("a.doc", sinteticos.doc_antigo("a")), ("a.xls", XLS), ("a.ppt", PPT), ("a.odt", sinteticos.odt("a")), ("a.txt", b"a")])
def test_arquivo_sem_macro_nao_pede_aceite(nome, dados):
    assert not office.validar(nome, dados).macro


def test_macro_e_recusada_por_padrao_e_a_resposta_traz_a_declaracao(contas, estado, monkeypatch):
    monkeypatch.setattr(estado.stirling, "chamar", lambda *a, **k: pytest.fail("nada pode ir ao conversor sem o aceite"))
    for aceite in ({}, {"aceite_riscos": ""}, {"aceite_riscos": "sim"}, {"aceite_riscos": "office_macro:0"}, {"aceite_riscos": "javascript_pdf:1"}):
        r = _enviar(contas["ana"], "Cálculo.xlsm", sinteticos.xlsm([["Custas"]]), **aceite)
        assert r.status_code == 409 and r.json()["erro"]["codigo"] == "risco_requer_aceite", r.text
        risco = r.json()["erro"]["risco"]
        assert risco["aceite"] == ACEITE and risco["declaracao"] and any("não executa" in x for x in risco["pontos"])


@pytest.mark.parametrize("nome, dados, esperado", [
    ("Petição.docm", sinteticos.docm("Ação de cobrança"), "Ação de cobrança"),
    ("Modelo.dotm", sinteticos.com_macro(sinteticos.docx("Modelo com macro"), "word/document.xml", "wordprocessingml.document.main",
                                         "word.template.macroEnabledTemplate.main"), "Modelo com macro"),
    ("Cálculo.xlsm", sinteticos.xlsm([["Custas iniciais", 150]]), "Custas iniciais"),
    ("Sustentação.pptm", sinteticos.pptm("Tese da defesa"), "Tese da defesa"),
    ("Contrato.doc", sinteticos.doc_antigo("Cláusula primeira", pastas=("Macros",)), "Cláusula primeira"),
    ("Parecer.odt", sinteticos.acrescentar_zip(sinteticos.odt("Conclusão do parecer"), {"Basic/Standard/Modulo.xml": b"<x/>"}), "Conclusão do parecer"),
], ids=lambda v: v if isinstance(v, str) and "." in v else "")
def test_com_aceite_a_macro_nao_roda_e_o_conteudo_vira_pdf(contas, estado, nome, dados, esperado):
    ana = contas["ana"]
    r = _enviar(ana, nome, dados, aceite_riscos=ACEITE)
    assert r.status_code == 201, r.text
    assert esperado in _texto(ana, r.json())
    assert any("macro" in x for x in r.json()["avisos"])
    with estado.banco.conexao() as c:
        a = c.execute("SELECT ator_id, detalhe FROM auditoria WHERE acao = 'risco.aceitar' AND objeto_id = %s", (r.json()["id"],)).fetchone()
    assert str(a["ator_id"]) == ana.id and a["detalhe"]["aceite"] == ACEITE and len(a["detalhe"]["origem_sha256"]) == 64
    assert nome.split(".")[0] not in str(a["detalhe"])


def test_a_imagem_do_nucleo_nao_tem_programa_que_execute_macro():
    """OpenDocument e os formatos antigos chegam ao núcleo com a macro dentro. O que impede a execução é o núcleo converter com
    uma biblioteca que só lê o arquivo: se uma versão nova trouxer o LibreOffice, a macro precisa sair do arquivo antes (ADR 67)."""
    linhas = (RAIZ / "nucleo/Dockerfile").read_text(encoding="utf-8").splitlines()
    instrucoes = "\n".join(x for x in linhas if not x.lstrip().startswith("#")).lower()
    assert "apt-get install" in instrucoes
    assert not [x for x in ("libreoffice", "soffice", "unoconv", "unoserver", "openoffice") if x in instrucoes]


def test_o_limite_de_expansao_do_nucleo_acompanha_o_arquivo():
    """A imagem e a compilação sem Docker fazem o mesmo ajuste, na única linha em que o núcleo cria esse limite."""
    sys.path.insert(0, str(RAIZ / "scripts"))
    import preparar_nucleo

    arquivo, antes, depois = preparar_nucleo.LIMITE_OFFICE
    fonte = (RAIZ / "upstream/stirling-pdf" / arquivo).read_text(encoding="utf-8")
    imagem = (RAIZ / "nucleo/Dockerfile").read_text(encoding="utf-8")
    assert fonte.count(antes) == 1 and f"f={arquivo};" in imagem and f"s/{antes}/{depois}/" in imagem


def test_documento_com_uma_foto_enorme_e_convertido(estado):
    """O núcleo recusava qualquer parte acima de 100 MB, e a pessoa lia que o documento podia estar danificado."""
    dados = io.BytesIO(sinteticos.docx("Laudo com vídeo"))
    with zipfile.ZipFile(dados, "a", zipfile.ZIP_STORED) as z:
        z.writestr("word/media/video.mp4", os.urandom(1 << 20) * 102)
    pdf = conversoes.office_em_pdf(estado.stirling, estado.config, "Laudo.docx", dados.getvalue(), canal="web",
                                   max_expandido=office.max_expandido(len(dados.getvalue()))).pdf
    assert "Laudo com vídeo" in PdfReader(io.BytesIO(pdf)).pages[0].extract_text()


def test_o_projeto_vba_nao_vai_ao_conversor(contas, estado, monkeypatch):
    vistos = []
    original = estado.stirling.chamar
    monkeypatch.setattr(estado.stirling, "chamar", lambda ep, arqs, *a, **k: vistos.append(k["anexos"][0]) or original(ep, arqs, *a, **k))
    assert _enviar(contas["ana"], "a.docm", sinteticos.docm("a"), aceite_riscos=ACEITE).status_code == 201
    assert vistos[0][1] == "entrada.docx" and b"vbaProject" not in vistos[0][2] and b"macroEnabled" not in vistos[0][2]


@pytest.mark.parametrize("nome, dados, parte", [("a.docm", OUTRO_NOME, "word/proj.bin"), ("a.docm", GRAFIA, "word/PRO%6a.bin"), ("a.docx", SO_RELACAO, "word/estilo.xml"), ("a.docx", SO_TIPO, "word/proj.bin")])
def test_projeto_vba_com_outro_nome_tambem_sai_do_pacote(nome, dados, parte):
    assert parte in _membros(dados)
    m = _membros(office.validar(nome, dados).dados)
    assert parte not in m and "word/document.xml" in m
    assert not any(b"vba" in d.lower().replace(b"&#80;", b"p") or b"macroenabled" in d.lower() for n, d in m.items() if n.endswith((".xml", ".rels")))


def test_o_resto_do_pacote_com_macro_continua_inteiro():
    """Configuração de impressora usa a mesma extensão .bin do projeto VBA, com tipo próprio, e não é macro."""
    tipo = b'<Override PartName="/xl/printerSettings/p1.bin" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.printerSettings"/></Types>'
    dados = sinteticos.acrescentar_zip(_trocar(sinteticos.xlsm([["a"]]), (b"</Types>", tipo)), {"xl/printerSettings/p1.bin": b"impressora"})
    antes, depois = _membros(dados), _membros(office.validar("a.xlsm", dados).dados)
    assert depois["xl/printerSettings/p1.bin"] == b"impressora" and set(antes) - set(depois) == {"xl/vbaProject.bin"}


def test_entidade_no_indice_nao_esconde_a_macro():
    dtd = b'<!DOCTYPE Relationships [<!ENTITY t "vbaProject">]><Relationships'
    dados = _trocar(SO_RELACAO, (b"<Relationships", dtd), (b"vba&#80;roject", b"&t;"))
    with pytest.raises(office.OfficeInvalido, match="não é .docx"):
        office.validar("a.docx", dados)


def test_indice_grande_demais_e_recusado(monkeypatch):
    monkeypatch.setattr(office, "MAX_INDICES", 500)
    with pytest.raises(office.OfficeInvalido, match="ligações demais"):
        office.validar("a.docx", sinteticos.docx("a"))


@pytest.mark.parametrize("parte", ["[Content_Types].xml", "word/_rels/document.xml.rels"])
def test_indice_do_pacote_que_nao_e_xml_e_recusado(parte):
    quebrado = _membros(sinteticos.docm("a"))
    quebrado[parte] = quebrado[parte][:-9]
    with pytest.raises(office.OfficeInvalido, match="não é .docm"):
        office.validar("a.docm", sinteticos._zipar(quebrado))


def test_administracao_pode_proibir_macro(contas, app, estado, monkeypatch):
    monkeypatch.setattr(estado, "config", dataclasses.replace(estado.config, permitir_macro_office=False))
    r = _enviar(contas["ana"], "a.docm", sinteticos.docm("a"), aceite_riscos=ACEITE)
    assert r.status_code == 403 and r.json()["erro"]["codigo"] == "risco_proibido", r.text


def test_chave_de_api_nao_aceita_o_risco_pela_pessoa(app, contas):
    from fastapi.testclient import TestClient

    r = contas["ana"].post("/api/v1/chaves-api", json={"nome": "Robô", "escopos": ["arquivos:ler", "arquivos:escrever"], "expira_em_dias": 5})
    assert r.status_code == 201, r.text
    h = {"Authorization": f"Bearer {r.json()['chave']}"}
    r = TestClient(app).post("/api/v1/arquivos/de-office", headers=h, data={"aceite_riscos": ACEITE},
                             files={"arquivo": ("a.docm", sinteticos.docm("a"), "application/octet-stream")})
    assert r.status_code == 403 and "própria pessoa" in r.json()["erro"]["mensagem"], r.text
