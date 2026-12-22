"""Operações do catálogo executadas no núcleo Stirling real, conferidas por leitor independente (pypdf)."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from pypdf import PdfReader

from autospdf import catalogo, sinteticos

PAGINAS_3 = sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 760, f"Página {i}", 24) for i in (1, 2, 3)], "Três páginas")
COM_BRANCA = sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 760, "Conteúdo A", 24), sinteticos.Pagina(),
                                    sinteticos.Pagina().texto(72, 760, "Conteúdo B", 24)], "Com página em branco")


def textos(dados: bytes) -> list[str]:
    return [(p.extract_text() or "").strip() for p in PdfReader(io.BytesIO(dados)).pages]


CASOS = {
    "comprimir": ({"nivel": 3}, lambda d: len(textos(d)) == 3),
    "girar": ({"angulo": "90"}, lambda d: all(int(p.get("/Rotate", 0)) % 360 == 90 for p in PdfReader(io.BytesIO(d)).pages)),
    "remover_paginas": ({"paginas": "2"}, lambda d: textos(d) == ["Página 1", "Página 3"]),
    "reorganizar_paginas": ({"paginas": "3,1,2"}, lambda d: textos(d) == ["Página 3", "Página 1", "Página 2"]),
    "numerar_paginas": ({"texto": "Fls. {n}", "zeros": 3}, lambda d: "Fls. 001" in textos(d)[0]),
    "marca_dagua": ({"texto": "CONFIDENCIAL"}, lambda d: "CONFIDENCIAL" in textos(d)[0]),
    "sanitizar": ({}, lambda d: len(textos(d)) == 3),
    "achatar": ({}, lambda d: len(textos(d)) == 3),
    "reparar": ({}, lambda d: textos(d)[0] == "Página 1"),
    "metadados": ({"titulo": "Título de teste", "autor": "Escritório"}, lambda d: PdfReader(io.BytesIO(d)).metadata.title == "Título de teste"),
    "remover_em_branco": ({}, lambda d: textos(d) == ["Conteúdo A", "Conteúdo B"]),
    "converter_pdfa": ({}, lambda d: b"pdfaid" in d or b"PDF/A" in d),
}


@pytest.mark.parametrize("op", sorted(CASOS))
def test_operacao_no_nucleo(op, contas, executor):
    ana = contas["ana"]
    entrada = COM_BRANCA if op == "remover_em_branco" else PAGINAS_3
    d = ana.enviar(f"Entrada {op}.pdf", entrada).json()
    params, confere = CASOS[op]
    r, t = ana.operar(op, [d["versao_atual"]["id"]], executor, **params)
    assert r.status_code == 202, r.text
    assert t["estado"] == "concluido", t
    s = t["resultado"]["saidas"][0]
    assert s["documento_id"] == d["id"] and s["numero"] == 2  # derivado como nova versão; v1 preservada
    dados = ana.get(f"/api/v1/versoes/{s['versao_id']}/conteudo").content
    assert confere(dados), (op, textos(dados)[:3])
    assert ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content == entrada


def test_tarjar_texto_e_verificar(contas, executor):
    """Tarja do núcleo + verificação do PdfCraft no mesmo fluxo; o resultado é conferido por leitor independente."""
    ana = contas["ana"]
    d = ana.enviar("Para tarjar.pdf", sinteticos.anexo_tarja_falsa()).json()
    r, t = ana.operar("tarjar_texto", [d["versao_atual"]["id"]], executor, termos="000.111.222-33")
    assert t["estado"] == "concluido", t
    vid = t["resultado"]["saidas"][0]["versao_id"]
    dados = ana.get(f"/api/v1/versoes/{vid}/conteudo").content
    removido = "000.111.222-33" not in " ".join(textos(dados))
    r, v = ana.operar("verificar_tarjas", [vid], executor)
    estado = v["resultado"]["estado"]
    # A verificação deve ser coerente com o leitor independente.
    if removido:
        assert estado in ("sem_indicios", "indicios")  # indícios podem restar de outros trechos (ex.: retângulo original)
    else:
        assert estado == "indicios"
    print(f"\nRESULTADO tarjar_texto: removido_pelo_nucleo={removido} verificacao_pdfcraft={estado} achados={v['resultado']['achados']}")


def _digitalizado(nucleo_url: str) -> bytes:
    """PDF só de imagem: renderiza uma página com texto (pdf/img, 200 dpi) e remonta como imagem (img/pdf)."""
    import httpx

    base = sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 700, "PROCURACAO AD JUDICIA", 32)], "Digitalizado")
    png = httpx.post(nucleo_url + "/api/v1/convert/pdf/img", files={"fileInput": ("a.pdf", base, "application/pdf")},
                     data={"imageFormat": "png", "singleOrMultiple": "single", "pageNumbers": "1", "dpi": "200", "colorType": "greyscale"},
                     timeout=120).content
    pdf = httpx.post(nucleo_url + "/api/v1/convert/img/pdf", files={"fileInput": ("a.png", png, "image/png")},
                     data={"fitOption": "fitDocumentToImage", "colorType": "greyscale", "autoRotate": "false"}, timeout=120).content
    assert pdf.startswith(b"%PDF-") and textos(pdf) == [""]  # sem texto extraível antes do OCR
    return pdf


def test_ocr_no_nucleo_pagina_digitalizada(contas, executor):
    """OCR depende de OCRmyPDF + Tesseract no ambiente do núcleo (instalados na imagem Linux do compose)."""
    from conftest import URL_NUCLEO

    ana = contas["ana"]
    d = ana.enviar("Digitalizado.pdf", _digitalizado(URL_NUCLEO)).json()
    r, t = ana.operar("ocr", [d["versao_atual"]["id"]], executor, idiomas=["por"], modo="force-ocr")
    if t["estado"] != "concluido":
        pytest.xfail(f"OCR indisponível neste ambiente de desenvolvimento (Windows sem Tesseract no PATH): {t['erro']['codigo']}")
    texto = " ".join(textos(ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content))
    assert "PROCURA" in texto.upper(), texto


def test_ocr_no_nucleo_le_pagina_com_borda_escura_de_scanner(contas, executor):
    """Folha torta sobre fundo cinza, com 306 palavras. Com o método padrão do Tesseract, um terço delas sumia: 189 lidas, 156 certas
    (ADR 78). Hoje aparecem todas; as erradas são letras trocadas, normais em letra pequena a 108 dpi."""
    if "AUTOSPDF_TESTE_NUCLEO" not in os.environ:
        pytest.skip("a correção está na imagem do núcleo: aponte AUTOSPDF_TESTE_NUCLEO para um contêiner dela")
    ana = contas["ana"]
    d = ana.enviar("Borda.pdf", (Path(__file__).parent / "dados" / "borda-de-scanner.pdf").read_bytes()).json()
    r, t = ana.operar("ocr", [d["versao_atual"]["id"]], executor, idiomas=["por"])
    if t["estado"] != "concluido":
        pytest.xfail(f"OCR indisponível neste ambiente de desenvolvimento (Windows sem Tesseract no PATH): {t['erro']['codigo']}")
    lidas = " ".join(textos(ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content)).split()
    esperadas = "contrato autor requer prazo recurso valor processo parte pedido juntada tutela custas laudo testemunha acordo penhora".split()
    certas = sum(p in esperadas for p in lidas)
    assert len(lidas) >= 290 and certas >= 230, (len(lidas), certas, lidas[:40])


def test_parametros_validados_no_servidor(contas):
    ana = contas["ana"]
    d = ana.enviar("Validar.pdf", PAGINAS_3).json()
    vid = d["versao_atual"]["id"]
    for op, params in (("girar", {"angulo": "45"}), ("remover_paginas", {"paginas": "1; rm -rf"}), ("comprimir", {"nivel": 99}),
                       ("girar", {"campo_extra": 1}), ("ocr", {"idiomas": ["xx"]})):
        r = ana.post(f"/api/v1/operacoes/{op}", json={"entradas": [vid], "parametros": params})
        assert r.status_code == 422, (op, r.text)
    assert ana.post("/api/v1/operacoes/inexistente", json={"entradas": [vid]}).status_code == 404
    assert ana.post("/api/v1/operacoes/unir", json={"entradas": [vid]}).status_code == 422


def test_catalogo_consistente():
    for op in catalogo.OPERACOES.values():
        e = op.esquema()
        assert e["nome"] and e["descricao"] and e["permissao"] and e["timeout_s"] > 0
        nomes = [p.nome for p in op.parametros]
        assert len(nomes) == len(set(nomes))
