"""Imagem e cor (PDF-30): remover, extrair e acrescentar imagens, separar fotos digitalizadas, carimbo de texto,
marca d'água com imagem, substituir e inverter cores e efeito de digitalização. Cada resultado é conferido por um
leitor independente (pypdf): o texto que deveria ficar ficou, as páginas que não deviam mudar não mudaram."""

from __future__ import annotations

import base64
import io
import zipfile

import httpx
import pytest
from pypdf import PdfReader

from autospdf import catalogo, imagem_cor, sinteticos
from autospdf.ferramentas_pdf import ErroPdf
from autospdf.sinteticos import Pagina, montar_pdf
from conftest import URL_NUCLEO
from imagem_png import png

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"


def _com_imagens() -> bytes:
    p1 = Pagina().texto(72, 780, "Laudo pericial alfa beta")
    p1.imagens += [(72, 400, 200, 150, (200, 30, 30)), (320, 400, 200, 150, (30, 30, 200))]
    p2 = Pagina().texto(72, 780, "Segunda folha gama")
    p3 = Pagina()
    p3.imagens += [(0, 0, 595, 842, (120, 120, 120))]  # folha digitalizada: a página inteira é uma imagem
    return montar_pdf([p1, p2, p3])


def _doc(u, nome, dados):
    r = u.enviar(nome, dados)
    assert r.status_code == 201, r.text
    return r.json()


def _ler(u, versao_id) -> PdfReader:
    r = u.get(f"/api/v1/versoes/{versao_id}/conteudo")
    assert r.status_code == 200
    return PdfReader(io.BytesIO(r.content))


def _resultado(t) -> str:
    assert t["estado"] == "concluido", t
    return t["resultado"]["saidas"][0]["versao_id"]


def _imagens(r: PdfReader) -> list[int]:
    return [len(list(p.images)) for p in r.pages]


def _texto(r: PdfReader) -> list[str]:
    return [" ".join((p.extract_text() or "").split()) for p in r.pages]


def _b64(dados: bytes) -> str:
    return base64.b64encode(dados).decode("ascii")


def test_catalogo_imagem_e_cor():
    ops = catalogo.OPERACOES
    for i in ("remover_imagens", "extrair_imagens", "separar_fotos", "adicionar_imagem", "carimbo_texto",
              "marca_dagua_imagem", "cores", "efeito_digitalizacao"):
        assert i in ops, i
    assert ops["extrair_imagens"].saida == ops["separar_fotos"].saida == "arquivo"
    for i in ("efeito_digitalizacao", "cores"):  # quem vira imagem avisa antes
        assert "imagem" in ops[i].observacao and "texto" in ops[i].observacao
    assert "digitalizad" in ops["remover_imagens"].observacao
    imagem = {p.nome: p for p in ops["adicionar_imagem"].parametros}["imagem"]
    assert imagem.sigiloso and imagem.obrigatorio


def test_remover_imagens_preserva_o_texto_e_aponta_paginas_em_branco(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Laudo com fotos.pdf", _com_imagens())
    _, t = ana.operar("remover_imagens", [d["versao_atual"]["id"]], executor)
    r = _ler(ana, _resultado(t))
    assert _imagens(r) == [0, 0, 0]
    assert _texto(r)[:2] == ["Laudo pericial alfa beta", "Segunda folha gama"]
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["imagens_removidas"] == 3 and c["paginas_em_branco"] == [3], c
    assert ana.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content == _com_imagens()  # original intacto


def test_extrair_imagens_em_zip_com_nomes_neutros(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Fotos do processo.pdf", _com_imagens())
    for formato, ext, magica in (("png", "png", PNG), ("jpeg", "jpg", JPEG)):
        _, t = ana.operar("extrair_imagens", [d["versao_atual"]["id"]], executor, formato=formato)
        assert t["estado"] == "concluido", t
        arq = t["resultado"]["arquivo"]
        assert arq["tipo"] == "application/zip" and arq["nome"] == "Fotos do processo (imagens).zip"
        z = zipfile.ZipFile(io.BytesIO(ana.get(f"/api/v1/trabalhos/{t['id']}/arquivo").content))
        assert z.namelist() == [f"pagina-001-imagem-01.{ext}", f"pagina-001-imagem-02.{ext}", f"pagina-003-imagem-01.{ext}"]
        assert all(z.read(n).startswith(magica) for n in z.namelist())
        assert t["resultado"]["conferencia"]["imagens"] == 3 and t["resultado"]["conferencia"]["estado"] == "conferida"
    sem = _doc(ana, "Só texto.pdf", sinteticos.peticao())
    _, t = ana.operar("extrair_imagens", [sem["versao_atual"]["id"]], executor, formato="png")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "sem_imagens", t


def test_separar_fotos_digitalizadas(contas, executor):
    ana = contas["ana"]
    p1 = Pagina()
    p1.imagens += [(60, 500, 220, 160, (180, 40, 40)), (330, 500, 220, 160, (40, 40, 180))]
    d = _doc(ana, "Recibos digitalizados.pdf", montar_pdf([p1]))
    _, t = ana.operar("separar_fotos", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t
    assert t["resultado"]["arquivo"]["tipo"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(ana.get(f"/api/v1/trabalhos/{t['id']}/arquivo").content))
    assert z.namelist() == ["foto-01.png", "foto-02.png"] and all(z.read(n).startswith(PNG) for n in z.namelist())
    assert t["resultado"]["conferencia"]["fotos"] == 2

    p2 = Pagina()
    p2.imagens += [(100, 300, 300, 200, (40, 140, 40))]
    um = _doc(ana, "Um recibo.pdf", montar_pdf([p2]))
    _, t = ana.operar("separar_fotos", [um["versao_atual"]["id"]], executor)
    assert t["resultado"]["arquivo"]["tipo"] == "image/png" and t["resultado"]["arquivo"]["nome"] == "Um recibo (fotos).png"

    # página com título: o núcleo recorta a linha de texto como se fosse foto; a plataforma descarta faixas estreitas
    p3 = Pagina().texto(72, 780, "Recibos de despesas do processo alfa beta gama", 14)
    p3.imagens += [(60, 400, 220, 160, (180, 40, 40)), (330, 400, 220, 160, (40, 40, 180))]
    com_titulo = _doc(ana, "Recibos com título.pdf", montar_pdf([p3]))
    _, t = ana.operar("separar_fotos", [com_titulo["versao_atual"]["id"]], executor)
    assert t["estado"] == "concluido", t
    z = zipfile.ZipFile(io.BytesIO(ana.get(f"/api/v1/trabalhos/{t['id']}/arquivo").content))
    assert z.namelist() == ["foto-01.png", "foto-02.png"]
    c = t["resultado"]["conferencia"]
    # no núcleo local (Windows) a linha de texto não vira recorte; no Docker (Linux) vira: ver o teste seguinte
    assert c["fotos"] == 2 and "descartadas" in c and all(min(d) >= 100 for d in c["dimensoes"]), c

    p4 = Pagina().texto(72, 780, "Recibo único do processo alfa beta gama", 14)
    p4.imagens += [(100, 300, 300, 200, (40, 140, 40))]
    um_com_titulo = _doc(ana, "Um recibo com título.pdf", montar_pdf([p4]))
    _, t = ana.operar("separar_fotos", [um_com_titulo["versao_atual"]["id"]], executor)
    assert t["resultado"]["arquivo"]["tipo"] == "image/png" and t["resultado"]["conferencia"]["fotos"] == 1, t

    sem = _doc(ana, "Sem fotos.pdf", sinteticos.peticao())
    _, t = ana.operar("separar_fotos", [sem["versao_atual"]["id"]], executor)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "sem_fotos" and "Nenhuma foto" in t["erro"]["mensagem"], t


def _resposta_do_nucleo(*medidas) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i, (w, h) in enumerate(medidas, 1):
            z.writestr(f"entrada_processed_{i}.png", png(w, h, (90, 90, 90)))
    return buf.getvalue()


def test_faixas_estreitas_nao_viram_foto():
    """Recorte que o núcleo do Docker devolveu para uma linha de texto de 14 pt (524 × 29 px, 2026-12-20)."""
    dados, (tipo, _), c = imagem_cor._fotos(_resposta_do_nucleo((831, 623), (832, 623), (524, 29)), 50_000_000)
    assert tipo == "application/zip" and zipfile.ZipFile(io.BytesIO(dados)).namelist() == ["foto-01.png", "foto-02.png"]
    assert c["fotos"] == 2 and c["descartadas"] == 1 and c["dimensoes"] == [[831, 623], [832, 623]]

    dados, (tipo, ext), c = imagem_cor._fotos(_resposta_do_nucleo((524, 29), (831, 623)), 50_000_000)
    assert tipo == "image/png" and ext == "png" and dados.startswith(PNG) and c["fotos"] == 1 and c["descartadas"] == 1

    for so_faixas in (_resposta_do_nucleo((524, 29), (1200, 40)), png(524, 29, (0, 0, 0))):
        with pytest.raises(ErroPdf) as e:
            imagem_cor._fotos(so_faixas, 50_000_000)
        assert e.value.codigo == "sem_fotos"


def test_adicionar_imagem_so_nas_paginas_escolhidas(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Com logotipo.pdf", _com_imagens())
    logo = png(300, 120, (0, 90, 0))
    _, t = ana.operar("adicionar_imagem", [d["versao_atual"]["id"]], executor, imagem=_b64(logo), paginas="1,3",
                      posicao="superior_direito", altura=40)
    r = _ler(ana, _resultado(t))
    assert _imagens(r) == [3, 0, 2]
    assert _texto(r)[:2] == ["Laudo pericial alfa beta", "Segunda folha gama"]
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["paginas"] == [1, 3], c
    assert "imagem" not in t["parametros"] or t["parametros"]["imagem"] == "••••"  # a imagem não fica guardada

    _, t = ana.operar("adicionar_imagem", [d["versao_atual"]["id"]], executor, imagem=_b64(logo), paginas="9")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "pagina_inexistente", t

    _, t = ana.operar("adicionar_imagem", [d["versao_atual"]["id"]], executor, imagem=_b64(logo), paginas="2",
                      posicao="personalizada", x=100, y=120, altura=50)
    r = _ler(ana, _resultado(t))
    assert _imagens(r) == [2, 1, 1]
    caixa = [op for op in r.pages[1].get_contents().get_data().split(b"\n") if op.rstrip().endswith(b" cm")]
    assert any(b"100" in op and b"120" in op for op in caixa), caixa  # canto inferior esquerdo onde foi pedido

    _, t = ana.operar("adicionar_imagem", [d["versao_atual"]["id"]], executor, imagem=_b64(logo), posicao="personalizada", x=10)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "posicao_incompleta", t


def test_carimbo_de_texto_literal_na_pagina_escolhida(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Protocolo.pdf", _com_imagens())
    texto = "Recebido em 20/12/2026 — Protocolo nº 123 @date ação"
    _, t = ana.operar("carimbo_texto", [d["versao_atual"]["id"]], executor, texto=texto, paginas="2", posicao=9,
                      tamanho=18, cor="#b00000")
    antes = PdfReader(io.BytesIO(_com_imagens()))
    r = _ler(ana, _resultado(t))
    assert texto in _texto(r)[1]  # literal: @date não é trocado pela data
    assert _texto(r)[0] == "Laudo pericial alfa beta"
    for i in (0, 2):  # as outras páginas ficam como estavam
        assert r.pages[i].get_contents().get_data() == antes.pages[i].get_contents().get_data()
    assert t["resultado"]["conferencia"]["estado"] == "conferida" and t["resultado"]["conferencia"]["paginas"] == [2]


def test_marca_dagua_com_imagem(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Minuta.pdf", _com_imagens())
    marca = _b64(png(300, 120, (0, 90, 0)))
    _, t = ana.operar("marca_dagua_imagem", [d["versao_atual"]["id"]], executor, imagem=marca, altura=40, espacamento=60,
                      opacidade=0.3, rotacao=30)
    r = _ler(ana, _resultado(t))
    assert _imagens(r) == [3, 1, 2]
    assert _texto(r)[:2] == ["Laudo pericial alfa beta", "Segunda folha gama"]
    assert t["resultado"]["conferencia"]["estado"] == "conferida"

    _, t = ana.operar("marca_dagua_imagem", [d["versao_atual"]["id"]], executor, imagem=marca, rasterizar=True)
    r = _ler(ana, _resultado(t))
    assert _texto(r) == ["", "", ""] and t["resultado"]["conferencia"]["texto_pesquisavel"] is False


def _nucleo_tem(rota: str) -> bool:
    return httpx.get(f"{URL_NUCLEO}/api/v1/config/endpoint-enabled", params={"endpoint": rota}, timeout=10).text.strip() == "true"


def test_substituir_e_inverter_cores(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Contraste.pdf", _com_imagens())
    _, t = ana.operar("cores", [d["versao_atual"]["id"]], executor, modo="alto_contraste", combinacao="amarelo_no_preto")
    if not _nucleo_tem("replace-invert-pdf"):  # núcleo sem Ghostscript (ambiente de desenvolvimento): erro claro
        assert t["estado"] == "falhou" and t["erro"]["codigo"] == "funcao_desativada", t
        assert "desativada" in t["erro"]["mensagem"]
        return
    r = _ler(ana, _resultado(t))
    assert "Laudo pericial alfa beta" in _texto(r)[0] and t["resultado"]["conferencia"]["estado"] == "conferida"
    _, t = ana.operar("cores", [d["versao_atual"]["id"]], executor, modo="inverter_tudo")
    r = _ler(ana, _resultado(t))
    assert _texto(r) == ["", "", ""] and t["resultado"]["conferencia"]["texto_pesquisavel"] is False


def test_efeito_de_digitalizacao_vira_imagem(contas, executor):
    ana = contas["ana"]
    d = _doc(ana, "Para digitalizar.pdf", _com_imagens())
    _, t = ana.operar("efeito_digitalizacao", [d["versao_atual"]["id"]], executor, qualidade="baixa", rotacao="nenhuma")
    r = _ler(ana, _resultado(t))
    assert len(r.pages) == 3 and _imagens(r) == [1, 1, 1] and _texto(r) == ["", "", ""]
    c = t["resultado"]["conferencia"]
    assert c["estado"] == "conferida" and c["texto_pesquisavel"] is False


def test_automacao_com_imagem_e_carimbo_guarda_a_imagem_selada(contas, executor):
    """Logotipo e carimbo em sequência, como passos de automação: a imagem fica selada no chaveiro e nunca volta."""
    ana = contas["ana"]
    logo = _b64(png(300, 120, (0, 90, 0)))
    passos = [{"operacao": "adicionar_imagem", "parametros": {"imagem": logo, "paginas": "1", "posicao": "superior_direito", "altura": 36}},
              {"operacao": "carimbo_texto", "parametros": {"texto": "Cópia para o cliente", "paginas": "all", "posicao": "9", "tamanho": 14}}]
    r = ana.post("/api/v1/automacoes", json={"nome": "Logotipo e cópia", "passos": passos})
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["passos"][0]["parametros"]["imagem"] == "••••" and logo not in r.text
    d = _doc(ana, "Parecer.pdf", _com_imagens())
    try:
        _, t = ana.operar("executar_automacao", [d["versao_atual"]["id"]], executor, automacao=a["id"])
        r = _ler(ana, _resultado(t))
        assert _imagens(r) == [3, 0, 1]
        assert all("Cópia para o cliente" in x for x in _texto(r))
        assert _texto(r)[0].startswith("Laudo pericial alfa beta")
    finally:
        ana.delete(f"/api/v1/automacoes/{a['id']}")
