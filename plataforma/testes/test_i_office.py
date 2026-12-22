"""Office → PDF (PDF-19): Word, Excel, PowerPoint, OpenDocument, RTF, texto e CSV viram um PDF novo pelo núcleo MIT."""

from __future__ import annotations

import io
import zipfile

import pytest
from pypdf import PdfReader

from autospdf import office, sinteticos


def _enviar(usuario, nome, dados, **campos):
    return usuario.post("/api/v1/arquivos/de-office", files={"arquivo": (nome, dados, "application/octet-stream")}, data=campos)


def _texto(usuario, corpo) -> str:
    r = usuario.get(f"/api/v1/versoes/{corpo['versao_atual']['id']}/conteudo")
    assert r.status_code == 200
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(r.content)).pages)


@pytest.mark.parametrize("nome, dados, esperado", [
    ("Petição inicial.docx", sinteticos.docx("Ação de cobrança: parágrafo único"), "Ação de cobrança"),
    ("Custas.xlsx", sinteticos.xlsx([["Custas iniciais", 150]]), "Custas iniciais"),
    ("Sustentação.pptx", sinteticos.pptx("Tese da defesa"), "Tese da defesa"),
    ("Contrato.odt", sinteticos.odt("Cláusula primeira"), "Cláusula primeira"),
    ("Parcelas.ods", sinteticos.ods([["Custas iniciais", "150"]]), "Custas iniciais"),
    ("Sustentação.odp", sinteticos.odp("Tese da defesa"), "Tese da defesa"),
    ("Nota.rtf", rb"{\rtf1\ansi Nota de audi\'eancia\par}", "audiência"),
    ("Rol.txt", "Testemunha: João\n".encode(), "Testemunha: João"),
    ("Rol antigo.txt", "Audiência de instrução\n".encode("cp1252"), "Audiência de instrução"),
    ("Parcelas.csv", "Parcela,Valor\n1,500\n".encode(), "Parcela"),
], ids=lambda v: v if isinstance(v, str) and "." in v else "")
def test_documento_do_office_vira_pdf_novo(contas, nome, dados, esperado):
    ana = contas["ana"]
    r = _enviar(ana, nome, dados, pasta="/Convertidos")
    assert r.status_code == 201, r.text
    corpo = r.json()
    assert corpo["nome"] == nome.rsplit(".", 1)[0] + ".pdf" and corpo["pasta"] == "/Convertidos"
    assert corpo["versao_atual"]["numero"] == 1
    assert esperado in _texto(ana, corpo)


def test_extensao_que_nao_corresponde_ao_conteudo_e_recusada(contas):
    ana = contas["ana"]
    for nome, dados in (("falso.docx", b"isto nao e um zip"), ("falso.docx", sinteticos.xlsx([["a"]])), ("falso.odt", sinteticos.docx("a")),
                        ("falso.rtf", b"texto comum"), ("binario.txt", b"\x00\x01\x02\x03"), ("pdf.docx", sinteticos.peticao())):
        r = _enviar(ana, nome, dados)
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "formato_invalido", (nome, r.text)


def test_formatos_com_macro_antigos_ou_desconhecidos_sao_recusados(contas):
    ana = contas["ana"]
    com_macro = sinteticos.acrescentar_zip(sinteticos.docx("a"), {"word/vbaProject.bin": b"\xd0\xcf\x11\xe0"})
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600)
    for nome, dados, trecho in (("macro.docx", com_macro, "macro"), ("macro.docm", com_macro, "macro"), ("antigo.doc", ole, "docx"),
                                ("antigo.docx", ole, "senha"), ("programa.exe", b"MZ", "Formatos aceitos")):
        r = _enviar(ana, nome, dados)
        assert r.status_code == 422 and trecho in r.json()["erro"]["mensagem"], (nome, r.text)


def test_expansao_excessiva_e_recusada_antes_do_nucleo():
    bomba = sinteticos.acrescentar_zip(sinteticos.docx("a"), {"word/media/x.bin": bytes(30 * 1024 * 1024)})
    assert len(bomba) < 200_000
    with pytest.raises(office.OfficeInvalido, match="expande"):
        office.validar("a.docx", bomba, max_expandido=20 * 1024 * 1024)
    muitos = sinteticos.acrescentar_zip(sinteticos.docx("a"), {f"word/x{i}.xml": b"" for i in range(5001)})
    with pytest.raises(office.OfficeInvalido, match="partes"):
        office.validar("a.docx", muitos)


def test_tamanho_declarado_falso_nao_engana_o_limite():
    """O tamanho no diretório central é dado do remetente: a conta é feita sobre os bytes realmente expandidos."""
    dados = bytearray(sinteticos.acrescentar_zip(sinteticos.docx("a"), {"word/media/x.bin": bytes(30 * 1024 * 1024)}))
    tamanho = (30 * 1024 * 1024).to_bytes(4, "little")
    while (i := dados.find(tamanho)) >= 0:
        dados[i:i + 4] = (10).to_bytes(4, "little")
    with pytest.raises(office.OfficeInvalido):
        office.validar("a.docx", bytes(dados), max_expandido=20 * 1024 * 1024)


def test_caminho_fora_do_pacote_e_recusado():
    with pytest.raises(office.OfficeInvalido):
        office.validar("a.docx", sinteticos.acrescentar_zip(sinteticos.docx("a"), {"../../etc/x": b"1"}))


def test_documento_danificado_da_erro_que_fala_do_documento(contas):
    """Estrutura externa certa, conteúdo ilegível: a mensagem não pode falar em PDF inválido."""
    z = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(sinteticos.docx("a"))) as o, zipfile.ZipFile(z, "w") as d:
        for n in o.namelist():
            d.writestr(n, b"<quebrado" if n == "word/document.xml" else o.read(n))
    r = _enviar(contas["ana"], "quebrado.docx", z.getvalue())
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "conversao_falhou" and "PDF" not in r.json()["erro"]["mensagem"], r.text


def test_nome_original_nao_vai_ao_nucleo_e_auditoria_registra(contas, estado, monkeypatch):
    vistos = []
    original = estado.stirling.chamar
    monkeypatch.setattr(estado.stirling, "chamar", lambda ep, arqs, *a, **k: vistos.append((ep, [x[1] for x in k["anexos"]])) or original(ep, arqs, *a, **k))
    r = _enviar(contas["ana"], "Cliente Sigiloso X Réu.docx", sinteticos.docx("a"))
    assert r.status_code == 201 and vistos == [("/api/v1/convert/file/pdf", ["entrada.docx"])]
    with estado.banco.conexao() as c:
        a = c.execute("SELECT detalhe FROM auditoria WHERE acao = 'documento.converter_office' AND objeto_id = %s", (r.json()["id"],)).fetchone()
    assert a and a["detalhe"]["formato"] == "docx" and "Sigiloso" not in str(a["detalhe"])


def test_exige_sessao_e_csrf(app, contas):
    from fastapi.testclient import TestClient

    arq = {"arquivo": ("a.docx", sinteticos.docx("a"), "application/octet-stream")}
    assert TestClient(app).post("/api/v1/arquivos/de-office", files=arq).status_code == 401
    assert contas["ana"].c.post("/api/v1/arquivos/de-office", files=arq).status_code == 403
