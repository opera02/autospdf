"""Opções das ferramentas de proteção: senha, marca d'água, sanitizar, tarjas, metadados e achatar.

Contra o núcleo de verdade; o que sai é lido por outro leitor (pypdf)."""

from __future__ import annotations

import io
import re
import time

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.constants import UserAccessPermissions as Pode
from pypdf.generic import (ArrayObject, ByteStringObject, DictionaryObject, FloatObject, NameObject, NumberObject, RectangleObject, StreamObject,
                           TextStringObject)

from autospdf import automacoes, blocos, catalogo, dados_pessoais, ferramentas_pdf, metadados, protecao, sinteticos
from autospdf.adaptadores.stirling import Resposta
from imagem_png import caixa_escura
from tela_simulada import executar
from test_z_imagem_em_blocos import _pedido_pequeno, recebidos  # noqa: F401 (fixture)

P, N = sinteticos.Pagina, NameObject


def _gravar(w: PdfWriter) -> bytes:
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _pdf(*paginas: list[str], tamanho: float = 12) -> bytes:
    """Cada página é a lista das suas linhas."""
    prontas = []
    for linhas in paginas:
        p = P()
        for i, linha in enumerate(linhas):
            p.texto(40, 800 - 16 * i, linha, tamanho)
        prontas.append(p)
    return sinteticos.montar_pdf(prontas)


def _aplicar(ana, executor, op: str, pdf: bytes, **parametros) -> dict:
    vid = ana.enviar("Autos.pdf", pdf).json()["versao_atual"]["id"]
    r, t = ana.operar(op, [vid], executor, **parametros)
    assert r.status_code == 202, r.text
    return t


def _fazer(ana, executor, op: str, pdf: bytes, **parametros) -> tuple[bytes, dict]:
    t = _aplicar(ana, executor, op, pdf, **parametros)
    assert t["estado"] == "concluido", t["erro"]
    return ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content, t["resultado"]["conferencia"]


def _validar(op: str, **parametros) -> dict:
    return catalogo.validar_parametros(catalogo.OPERACOES[op], parametros)


def _recusa(op: str, **parametros) -> str:
    with pytest.raises(catalogo.ParametroInvalido) as e:
        _validar(op, **parametros)
    return e.value.mensagem


def _campos(op: str, **parametros) -> dict:
    o = catalogo.OPERACOES[op]
    return dict(catalogo.campos_nucleo(o, _validar(op, **parametros)))


# ---------------------------------------------------------------------------- PDF que abre sem senha, mas tem uma de permissões
def _so_permissoes(pdf: bytes, pode: Pode = Pode.all()) -> bytes:
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    w.encrypt("", "dona-9", permissions_flag=pode, algorithm="AES-256")
    return _gravar(w)


@pytest.mark.parametrize("op, parametros", [("metadados", {"titulo": "Novo título"}), ("sanitizar", {})])
@pytest.mark.parametrize("pode", [Pode.all(), Pode.PRINT], ids=["tudo permitido", "só imprimir"])
def test_senha_de_permissoes_nao_impede_metadados_nem_sanitizar(contas, executor, op, parametros, pode):
    novo, conf = _fazer(contas["ana"], executor, op, _so_permissoes(_pdf(["Texto do contrato"]), pode), **parametros)
    leitor = PdfReader(io.BytesIO(novo))
    assert not leitor.is_encrypted and "Texto do contrato" in leitor.pages[0].extract_text()
    assert op != "metadados" or leitor.metadata.title == "Novo título"
    assert any("saiu sem elas" in o for o in conf["observacoes"]), conf


def test_proteger_um_pdf_que_ja_tem_senha_de_permissoes_diz_o_que_fazer(contas, executor):
    ana, pdf = contas["ana"], _so_permissoes(_pdf(["Texto"]))
    t = _aplicar(ana, executor, "proteger_senha", pdf, senha="abrir-1")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "ja_protegido" and "“Remover senha”" in t["erro"]["mensagem"], t
    livre, _ = _fazer(ana, executor, "remover_senha", pdf, senha="dona-9")
    assert _permissoes(_fazer(ana, executor, "proteger_senha", livre, senha="abrir-1")[0], "abrir-1")[0]


@pytest.mark.parametrize("abrir", ["", "abre-3"], ids=["só permissões", "com senha de abrir"])
def test_remover_com_a_senha_errada_diz_que_e_a_senha(contas, executor, abrir):
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(_pdf(["Texto"]))))
    w.encrypt(abrir, "dona-9", algorithm="AES-256")
    t = _aplicar(contas["ana"], executor, "remover_senha", _gravar(w), senha="outra")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "senha_incorreta", t


@pytest.mark.parametrize("op, parametros", [
    ("cabecalho_rodape", {"rodape_centro": "Folha"}), ("bates_varios", {}), ("substituir_texto", {"procurar": "Texto", "substituir": "Outro"}),
    ("anotar", {"tipo": "nota", "texto": "Ver", "areas": [{"pagina": 1, "x": 0.1, "y": 0.1, "largura": 0.2, "altura": 0.1}]})])
def test_quem_respeita_a_proibicao_de_alterar_explica_a_saida(contas, executor, op, parametros):
    """O PDF abre sem senha: dizer que ele “está protegido por senha” não ajudava quem o vê aberto na tela."""
    t = _aplicar(contas["ana"], executor, op, _so_permissoes(_pdf(["Texto"]), Pode.PRINT), **parametros)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "alteracao_proibida", t
    assert "não permite" in t["erro"]["mensagem"] and "“Remover senha”" in t["erro"]["mensagem"]


# ---------------------------------------------------------------------------- senha e restrições
RESTRICOES = {"impedir_impressao": Pode.PRINT, "impedir_copia": Pode.EXTRACT, "impedir_edicao": Pode.MODIFY, "impedir_montagem": Pode.ASSEMBLE_DOC,
              "impedir_preenchimento": Pode.FILL_FORM_FIELDS, "impedir_comentarios": Pode.ADD_OR_MODIFY,
              "impedir_leitor_tela": Pode.EXTRACT_TEXT_AND_GRAPHICS, "impedir_impressao_alta": Pode.PRINT_TO_REPRESENTATION}


def _permissoes(pdf: bytes, senha: str) -> tuple[int, Pode]:
    r = PdfReader(io.BytesIO(pdf))
    return int(r.decrypt(senha)), r.user_access_permissions


@pytest.mark.parametrize("restricao", sorted(RESTRICOES))
def test_cada_restricao_fica_gravada_no_pdf(contas, executor, restricao):
    pdf, conf = _fazer(contas["ana"], executor, "proteger_senha", _pdf(["Texto"]), senha="abrir-1", senha_proprietario="dona-2", **{restricao: True})
    quem, pode = _permissoes(pdf, "abrir-1")
    assert quem == 1, "a senha de abrir não é a de permissões"
    assert not pode & RESTRICOES[restricao]
    assert all(pode & bit for nome, bit in RESTRICOES.items() if nome != restricao), "só a pedida"
    assert _permissoes(pdf, "dona-2")[0] == 2 and conf["estado"] == "conferida"


def test_restricao_sem_senha_de_abrir_tambem_vale(contas, executor):
    pdf, _ = _fazer(contas["ana"], executor, "proteger_senha", _pdf(["Texto"]), senha_proprietario="dona-2", impedir_copia=True, impedir_montagem=True)
    quem, pode = _permissoes(pdf, "")
    assert quem == 1 and not pode & (Pode.EXTRACT | Pode.ASSEMBLE_DOC) and pode & Pode.PRINT


@pytest.mark.parametrize("restricao", sorted(RESTRICOES))
def test_restricao_exige_senha_de_permissoes_diferente(restricao):
    """Com uma senha só, quem abre o PDF abre como dono, e o leitor ignora as restrições."""
    for senhas in ({"senha": "um"}, {"senha": "um", "senha_proprietario": ""}, {"senha": "um", "senha_proprietario": "um"}):
        assert "senha de permissões diferente da senha de abrir" in _recusa("proteger_senha", **senhas, **{restricao: True})
    assert _validar("proteger_senha", senha="um", senha_proprietario="dois", **{restricao: True})


def test_so_com_senha_continua_como_antes(contas, executor):
    pdf, _ = _fazer(contas["ana"], executor, "proteger_senha", _pdf(["Texto"]), senha="abrir-1")
    assert all(_permissoes(pdf, "abrir-1")[1] & bit for bit in RESTRICOES.values())
    assert _recusa("proteger_senha") == "Informe ao menos uma senha."


def test_automacao_guardada_com_restricao_sem_a_senha_falha_com_a_mensagem(contas, executor, estado, monkeypatch):
    ana, conferir = contas["ana"], catalogo.validar_parametros
    monkeypatch.setattr(catalogo, "validar_parametros", lambda op, dados: dict(dados))   # como foi guardada antes desta regra
    aid = ana.post("/api/v1/automacoes", json={"nome": "Proteger antiga", "passos": [
        {"operacao": "proteger_senha", "parametros": {"senha": "abrir-1", "impedir_copia": True}}]}).json()["id"]
    monkeypatch.setattr(catalogo, "validar_parametros", conferir)
    t = _aplicar(ana, executor, "executar_automacao", _pdf(["Texto"]), automacao=aid)
    assert t["estado"] == "falhou" and "senha de permissões diferente da senha de abrir" in t["erro"]["mensagem"], t


# ---------------------------------------------------------------------------- marca d'água
def _vezes(pdf: bytes, texto: str) -> int:
    return PdfReader(io.BytesIO(pdf)).pages[0].extract_text().count(texto)


def test_marca_dagua_com_a_cor_pedida(contas, executor):
    antes = _campos("marca_dagua", texto="MINUTA")
    assert (antes["customColor"], antes["widthSpacer"], antes["heightSpacer"]) == ("#808080", "50", "50"), "o de hoje"
    pdf, _ = _fazer(contas["ana"], executor, "marca_dagua", _pdf(["Texto"]), texto="MINUTA", cor="#FF0000", opacidade=1, rotacao=0)
    tinta = PdfReader(io.BytesIO(pdf)).pages[0].get_contents().get_data()
    assert re.search(rb"\b1(\.0)? 0(\.0)? 0(\.0)? (rg|sc)\b", tinta), tinta[-400:]


def test_marca_dagua_com_mais_espaco_se_repete_menos(contas, executor):
    ana, folha = contas["ana"], _pdf(["Texto"])
    padrao = _vezes(_fazer(ana, executor, "marca_dagua", folha, texto="MINUTA", rotacao=0)[0], "MINUTA")
    largo = _vezes(_fazer(ana, executor, "marca_dagua", folha, texto="MINUTA", rotacao=0, espaco_horizontal=300)[0], "MINUTA")
    alto = _vezes(_fazer(ana, executor, "marca_dagua", folha, texto="MINUTA", rotacao=0, espaco_vertical=300)[0], "MINUTA")
    assert 0 < largo < padrao and 0 < alto < padrao, (padrao, largo, alto)
    for errado in ({"espaco_horizontal": -1}, {"espaco_vertical": 1001}, {"cor": "vermelho"}):
        assert _recusa("marca_dagua", texto="MINUTA", **errado)


def test_marca_dagua_repetida_demais_e_recusada_antes_do_nucleo(contas, executor, recebidos):  # noqa: F811
    """Sem espaço e com letra miúda eram 113 mil textos por página: um pedido válido prendia o núcleo de todos por mais de um minuto."""
    t = _aplicar(contas["ana"], executor, "marca_dagua", _pdf(["a"], ["b"]), texto=".", tamanho=4, espaco_horizontal=0, espaco_vertical=0, rotacao=0)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "marca_repetida_demais" and "Aumente o espaço" in t["erro"]["mensagem"] and recebidos == []
    for pedido in ({"texto": "CONFIDENCIAL", "tamanho": 10, "espaco_horizontal": 0, "espaco_vertical": 5}, {"texto": "."}):
        assert _aplicar(contas["ana"], executor, "marca_dagua", _pdf(["a"]), **pedido)["estado"] == "concluido"


# ---------------------------------------------------------------------------- sanitizar
def test_sanitizar_sem_nada_marcado_e_recusado():
    nada = {n: False for n in ("remover_javascript", "remover_anexos", "remover_metadados", "remover_xmp", "remover_links")}
    assert _recusa("sanitizar", **nada) == "Marque ao menos um item para remover."
    for nome in nada:
        assert _validar("sanitizar", **{**nada, nome: True})
    assert _validar("sanitizar")


# ---------------------------------------------------------------------------- achatar
def _largura_da_imagem(pdf: bytes) -> int:
    return next(int(x.get_object()["/Width"]) for x in PdfReader(io.BytesIO(pdf)).pages[0]["/Resources"]["/XObject"].values())


def test_achatar_na_resolucao_pedida(contas, executor):
    ana, folha = contas["ana"], _pdf(["Texto"])
    assert _largura_da_imagem(_fazer(ana, executor, "achatar", folha, somente_formularios=False)[0]) == pytest.approx(595 / 72 * 300, abs=4)
    assert _largura_da_imagem(_fazer(ana, executor, "achatar", folha, somente_formularios=False, resolucao=100)[0]) == pytest.approx(595 / 72 * 100, abs=3)
    assert "renderDpi" not in _campos("achatar") and "renderDpi" not in _campos("achatar", somente_formularios=False)
    assert "resolucao" not in _validar("achatar", resolucao=100), "só vale quando a página vira imagem"
    for errado in (71, 501):
        assert _recusa("achatar", somente_formularios=False, resolucao=errado)


def test_achatar_em_resolucao_alta_manda_menos_paginas_por_vez(contas, executor, recebidos, monkeypatch):  # noqa: F811
    monkeypatch.setattr(blocos, "PAGINAS", 8)
    pdf, conf = _fazer(contas["ana"], executor, "achatar", _pdf(*[[f"Folha {i}"] for i in range(5)]), somente_formularios=False, resolucao=500)
    assert recebidos == [2, 2, 1] and len(PdfReader(io.BytesIO(pdf)).pages) == 5 and conf["estado"] == "conferida"
    assert _largura_da_imagem(pdf) == pytest.approx(595 / 72 * 500, abs=6)
    assert [blocos.paginas_por_vez(d) for d in (None, 72, 300, 301, 500)] == [8, 8, 8, 7, 2]


def test_pagina_grande_demais_para_a_resolucao_diz_o_que_fazer(contas, executor):
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["Planta"])))
    w.pages[0].mediabox = RectangleObject((0, 0, 4000, 4000))
    t = _aplicar(contas["ana"], executor, "achatar", _gravar(w), somente_formularios=False, resolucao=400)
    assert t["estado"] == "falhou" and "400 DPI" in t["erro"]["mensagem"] and "resolução menor" in t["erro"]["mensagem"], t


@pytest.mark.parametrize("somente", [True, False])
def test_achatar_com_pagina_a_menos_e_descartado(contas, executor, monkeypatch, somente):
    """O núcleo pula, sem avisar, a página que não consegue desenhar."""
    original = executor.stirling.chamar

    def chamar(endpoint, arquivos, *a, **k):
        r = original(endpoint, arquivos, *a, **k)
        if "flatten" not in endpoint:
            return r
        w = PdfWriter()
        w.append(io.BytesIO(r.conteudo), pages=(0, 2))
        return Resposta(_gravar(w), r.tipo, r.duracao_ms)

    monkeypatch.setattr(executor.stirling, "chamar", chamar)
    t = _aplicar(contas["ana"], executor, "achatar", _pdf(["Um"], ["Dois"], ["Três"]), somente_formularios=somente)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "conferencia_divergente", t


def _restrito(*paginas: list[str]) -> bytes:
    """Abre sem senha, mas tem restrições: assim vêm muitos documentos de banco e de cartório."""
    w = PdfWriter(clone_from=io.BytesIO(_pdf(*paginas)))
    w.encrypt("", "dona", algorithm="AES-256", permissions_flag=0)
    return _gravar(w)


@pytest.mark.parametrize("somente", [True, False])
def test_achatar_pdf_restrito_tambem_confere_as_paginas(contas, executor, monkeypatch, somente):
    _, conf = _fazer(contas["ana"], executor, "achatar", _restrito(["Um"], ["Dois"]), somente_formularios=somente)
    assert conf["estado"] == "conferida"
    monkeypatch.setattr(executor.stirling, "chamar", lambda *a, **k: Resposta(_pdf(["Um"]), "application/pdf", 1))
    t = _aplicar(contas["ana"], executor, "achatar", _restrito(["Um"], ["Dois"]), somente_formularios=somente)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "conferencia_divergente", t


@pytest.mark.parametrize("op, conferencia", [("pdf_para_texto", None), ("pdf_para_html", "conferida")])
def test_arquivo_gerado_de_um_pdf_restrito_diz_que_as_restricoes_ficaram_para_tras(contas, executor, op, conferencia):
    """O texto de um PDF que proíbe copiar saía sem uma palavra sobre isso."""
    for pdf, avisa in ((_restrito(["Um texto"], ["Dois"]), True), (_pdf(["Um texto"], ["Dois"]), False)):
        t = _aplicar(contas["ana"], executor, op, pdf)
        assert t["estado"] == "concluido", t
        conf = t["resultado"].get("conferencia") or {}
        assert any("saiu sem elas" in x for x in conf.get("observacoes") or []) == avisa and conf.get("estado") == conferencia, conf


@pytest.mark.parametrize("op, parametros", [("tarjar_texto", {"termos": "CPF", "margem": 3}), ("girar", {"angulo": 90}), ("tarjar_regioes", {"paginas_inteiras": "1"})])
def test_restricao_que_nao_passou_para_o_resultado_e_dita(contas, executor, op, parametros):
    novo, conf = _fazer(contas["ana"], executor, op, _restrito(["CPF 123.456.789-09"], ["Dois"]), **parametros)
    assert not PdfReader(io.BytesIO(novo)).is_encrypted and any("Proteger com senha" in x for x in conf["observacoes"]), conf
    _, conf = _fazer(contas["ana"], executor, op, _pdf(["CPF 123.456.789-09"], ["Dois"]), **parametros)
    assert not any("Proteger com senha" in x for x in conf.get("observacoes") or [])


def test_quem_tira_a_senha_nao_recebe_o_aviso_da_restricao(contas, executor):
    """O núcleo, no pedido simples, trocava a senha de permissões por uma que ninguém conhece e deixava as restrições."""
    novo, conf = _fazer(contas["ana"], executor, "remover_senha", _restrito(["Um"]), senha="dona")
    assert not PdfReader(io.BytesIO(novo)).is_encrypted
    assert not conf.get("observacoes") and not conf.get("avisos") and "sem restrições" in conf["resumo"], conf


def test_com_a_senha_de_abrir_as_restricoes_continuam_e_a_pessoa_fica_sabendo(contas, executor):
    ana = contas["ana"]
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["Um"])))
    w.encrypt("abre-3", "dona-9", algorithm="AES-256", permissions_flag=Pode.PRINT)
    novo, conf = _fazer(ana, executor, "remover_senha", pdf := _gravar(w), senha="abre-3")
    leitor = PdfReader(io.BytesIO(novo))
    assert leitor.is_encrypted and leitor.pages[0].extract_text().strip() == "Um" and not leitor.user_access_permissions & Pode.MODIFY   # abre sem senha
    assert "senha de permissões" in conf["avisos"][0], conf
    novo, conf = _fazer(ana, executor, "remover_senha", pdf, senha="dona-9")
    assert not PdfReader(io.BytesIO(novo)).is_encrypted and not conf.get("avisos"), conf


def test_remover_senha_de_pdf_sem_senha_nao_grava_nada(contas, executor):
    t = _aplicar(contas["ana"], executor, "remover_senha", _pdf(["Um"]), senha="qualquer")
    assert t["estado"] == "concluido" and t["resultado"]["saidas"] == [], t
    assert "não tem senha" in t["resultado"]["conferencia"]["resumo"], t


# ---------------------------------------------------------------------------- tarjar áreas e páginas inteiras
AREA = {"x": 0.1, "y": 0.1, "largura": 0.5, "altura": 0.1}


def _imagem(executor, pdf: bytes, n: int, dpi: int = 20) -> bytes:
    return executor.stirling.imagens_paginas(pdf, n, n, dpi)[0]


def _brilho(png: bytes) -> float:
    """Parte dos pontos da página que não é preta, de 0 a 1."""
    import struct
    import zlib
    larg, alt, prof, cor = struct.unpack(">IIBB", png[16:26])
    bpp, i, comp = {0: 1, 2: 3, 6: 4}[cor], 8, b""
    assert prof == 8
    while i < len(png):
        n, tipo = struct.unpack(">I4s", png[i:i + 8])
        comp += png[i + 8:i + 8 + n] if tipo == b"IDAT" else b""
        i += 12 + n
    bruto, passo, anterior, claros = zlib.decompress(comp), larg * bpp, bytearray(larg * bpp), 0
    for y in range(alt):
        filtro, ln = bruto[y * (passo + 1)], bytearray(bruto[y * (passo + 1) + 1:(y + 1) * (passo + 1)])
        for x in range(passo):
            a, b, c = (ln[x - bpp] if x >= bpp else 0), anterior[x], (anterior[x - bpp] if x >= bpp else 0)
            pr = a + b - c
            paeth = min((abs(pr - a), 0, a), (abs(pr - b), 1, b), (abs(pr - c), 2, c))[2]
            ln[x] = (ln[x] + (0, a, b, (a + b) // 2, paeth)[filtro]) & 255
        claros += sum(1 for x in range(0, passo, bpp) if max(ln[x:x + min(bpp, 3)]) > 40)
        anterior = ln
    return claros / (larg * alt)


def _pretas(executor, pdf: bytes) -> list[int]:
    return [n for n in range(1, len(PdfReader(io.BytesIO(pdf)).pages) + 1) if _brilho(_imagem(executor, pdf, n)) == 0]


def test_tarjar_areas_pede_areas_ou_paginas():
    assert "desenhe ao menos uma área" in _recusa("tarjar_regioes").lower()
    assert "desenhe ao menos uma área" in _recusa("tarjar_regioes", regioes=None, paginas_inteiras="").lower()
    assert _validar("tarjar_regioes", regioes=[], paginas_inteiras="2")["paginas_inteiras"] == "2"
    assert _validar("tarjar_regioes", regioes=[{"pagina": 1, **AREA}])["regioes"]
    assert _validar("tarjar_regioes", paginas_inteiras="1,3-4") == {"paginas_inteiras": "1,3-4", "destino": "nova_versao", "confirmar_alteracao_assinado": False}


def test_pagina_inteira_fica_preta_e_so_ela(contas, executor):
    pdf, conf = _fazer(contas["ana"], executor, "tarjar_regioes", _pdf(["Um"], ["Dois"], ["Três"]), paginas_inteiras="2")
    assert _pretas(executor, pdf) == [2] and conf["resumo"] == "Página coberta por inteiro: 2."
    assert not PdfReader(io.BytesIO(pdf)).pages[1].extract_text().strip()


def test_paginas_por_extenso():
    assert [protecao.por_extenso(x) for x in ([2], [2, 3], [2, 5, 6], [1, 3, 4, 5, 8, 9], [1, 2, 3])] == ["2", "2 e 3", "2, 5 e 6", "1, 3 a 5, 8 e 9", "1 a 3"]
    assert protecao.por_extenso(list(range(1, 100, 2)), 3) == "1, 3, 5 e mais 47"


@pytest.mark.parametrize("pedido, certas", [("1,4", [1, 4]), ("5", [5]), ("3-4,7", [3, 4, 7]), ("6-", [6, 7]), ("pares", [2, 4, 6])])
def test_paginas_inteiras_certas_em_varios_blocos(contas, executor, recebidos, pedido, certas):  # noqa: F811
    pdf, _ = _fazer(contas["ana"], executor, "tarjar_regioes", _pdf(*[[f"Folha {i}"] for i in range(1, 8)]), paginas_inteiras=pedido)
    assert recebidos == [2, 2, 2, 1] and _pretas(executor, pdf) == certas


@pytest.mark.parametrize("pedido, regioes, certas, com_area", [
    ("5,2", [], [2, 5], []), ("3", [{"pagina": 6, **AREA}, {"pagina": 1, **AREA}], [3], [1, 6]), ("6-7", [{"pagina": 6, **AREA}, {"pagina": 5, **AREA}], [6, 7], [5])])
def test_em_pdf_grande_as_paginas_inteiras_sao_as_do_documento(contas, executor, recebidos, monkeypatch, pedido, regioes, certas, com_area):  # noqa: F811
    """Só as páginas marcadas vão ao núcleo, e lá a página 5 pode ser a primeira do bloco: é aqui que se apagaria a página errada."""
    ana = contas["ana"]
    vid = ana.enviar("Autos.pdf", _pdf(*[[f"Folha {i}"] for i in range(1, 8)])).json()["versao_atual"]["id"]
    _pedido_pequeno(executor, monkeypatch)
    _, t = ana.operar("tarjar_regioes", [vid], executor, paginas_inteiras=pedido, regioes=regioes or None)
    assert t["estado"] == "concluido", t["erro"]
    pdf = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    marcadas = sorted({*certas, *com_area})
    textos = [p.extract_text().strip() for p in PdfReader(io.BytesIO(pdf)).pages]
    assert textos == ["" if n in marcadas else f"Folha {n}" for n in range(1, 8)], "as outras continuam as do documento, na ordem"
    assert _pretas(executor, pdf) == certas and t["resultado"]["conferencia"]["paginas_em_imagem"] == marcadas
    for n in com_area:
        assert 0.8 < _brilho(_imagem(executor, pdf, n)) < 0.97


def test_mais_areas_do_que_cabem_num_pedido_ao_nucleo(contas, executor):
    """O núcleo recusa um pedido com mais de mil campos, e cada área leva seis: com 168 áreas ele já falhava, e a ferramenta aceita 500."""
    areas = [{"pagina": 1 + i // 200, "x": (i % 20) / 20, "y": 0.1 + (i % 200 // 20) * 0.08, "largura": 0.05, "altura": 0.08} for i in range(400)]
    pdf, _ = _fazer(contas["ana"], executor, "tarjar_regioes", _pdf(["Um"], ["Dois"], ["Três"]), regioes=areas)
    assert not "".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages).strip()
    assert [round(_brilho(_imagem(executor, pdf, n)), 1) for n in (1, 2, 3)] == [0.2, 0.2, 1.0]


def test_pagina_inteira_girada_ou_com_a_origem_fora_do_zero(contas, executor):
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["Um"], ["Dois"], ["Três"])))
    w.pages[0].rotate(90)
    w.pages[1].mediabox = RectangleObject((-100, 200, 400, 900))
    w.pages[1].cropbox = RectangleObject((-50, 250, 350, 850))
    pdf, _ = _fazer(contas["ana"], executor, "tarjar_regioes", _gravar(w), paginas_inteiras="1-2")
    assert _pretas(executor, pdf) == [1, 2]


def test_pagina_que_nao_existe_e_recusada(contas, executor):
    t = _aplicar(contas["ana"], executor, "tarjar_regioes", _pdf(["Um"], ["Dois"]), paginas_inteiras="2-3")
    assert t["estado"] == "falhou" and "A página 3 não existe" in t["erro"]["mensagem"]


def _carimbada(paginas: int = 1, com_desenho: bool = True) -> bytes:
    """Um carimbo claro sobre o texto de cada página."""
    w = PdfWriter(clone_from=io.BytesIO(_pdf(*[["Texto"]] * paginas)))
    for p in w.pages:
        ap = StreamObject()
        ap.set_data(b"1 0.9 0.9 rg 0 0 300 100 re f")
        ap.update({N("/Type"): N("/XObject"), N("/Subtype"): N("/Form"), N("/BBox"): ArrayObject(map(NumberObject, (0, 0, 300, 100)))})
        nota = DictionaryObject({N("/Type"): N("/Annot"), N("/Subtype"): N("/Stamp" if com_desenho else "/Square"), N("/F"): NumberObject(4),
                                 N("/Rect"): ArrayObject(map(NumberObject, (60, 700, 360, 800))), N("/C"): ArrayObject(map(FloatObject, (1, 0.9, 0.9)))})
        if com_desenho:
            nota[N("/AP")] = DictionaryObject({N("/N"): w._add_object(ap)})
        p[N("/Annots")] = ArrayObject([w._add_object(nota)])
    return _gravar(w)


@pytest.mark.parametrize("paginas", [1, 3])
def test_carimbo_nao_fica_por_cima_da_tarja(contas, executor, recebidos, paginas):  # noqa: F811
    """O núcleo desenha as anotações depois da tarja: um carimbo ou um campo preenchido continuava legível sobre o preto."""
    ana, carimbada = contas["ana"], _carimbada(paginas)
    pdf, _ = _fazer(ana, executor, "tarjar_regioes", carimbada, paginas_inteiras="all")
    assert _pretas(executor, pdf) == list(range(1, paginas + 1))
    pdf, _ = _fazer(ana, executor, "tarjar_regioes", carimbada, regioes=[{"pagina": paginas, "x": 0, "y": 0, "largura": 1, "altura": 0.3}])
    x0, y0, x1, y1 = caixa_escura(_imagem(executor, pdf, paginas))
    assert (x0, y0) == (0, 0) and 0.28 * 842 * 20 / 72 <= y1 <= 0.32 * 842 * 20 / 72 + 1


def test_anotacao_sem_desenho_some_com_aviso(contas, executor):
    _, conf = _fazer(contas["ana"], executor, "tarjar_regioes", _carimbada(com_desenho=False), paginas_inteiras="1")
    assert "1 anotação" in conf["observacoes"][0]
    _, conf = _fazer(contas["ana"], executor, "tarjar_regioes", _carimbada(), paginas_inteiras="1")
    assert not conf.get("observacoes")


# ---------------------------------------------------------------------------- tarjar texto: dados pessoais
def _processo(n: int, ano: int = 2026, foro: int = 100) -> str:
    dv = 98 - int(f"{n:07d}{ano}826{foro:04d}00") % 97
    return f"{n:07d}-{dv:02d}.{ano}.8.26.{foro:04d}"


PROCESSO = _processo(1234567)
CERTOS = {
    "cpf": ["123.456.789-09", "12345678909", "123 456 789 09", "123456789-09", "123.456.789 - 09", "1 2 3 4 5 6 7 8 9 0 9"],
    "cnpj": ["11.222.333/0001-81", "11222333000181", "11222333/0001-81", "12.ABC.345/01DE-35", "CNPJ 12ABC34501DE35"],
    "processo": [PROCESSO, re.sub(r"\D", "", PROCESSO), _processo(1234).lstrip("0")],
    "cartao": ["4111 1111 1111 1111", "4111-1111-1111-1111", "4111111111111111", "3782 822463 10005"],
    "telefone": ["(11) 98765-4321", "(11) 3456-7890", "11 98765-4321", "11 98765 4321", "+55 11 98765-4321", "11987654321", "0800 123 4567", "98765-4321",
                 "(0xx11) 3456-7890", "tel. 3456-7890", "Fone: 11 3456 7890", "telefone 1134567890", "cel. 98765 4321", "tel. 34567890"],
    "telefone de exemplo": ["(11) 90000-0000", "(11) 90000 0000", "+55 11 90000-0000", "+55 (11) 90000-0000", "11 90000-0000", "11 90000 0000", "90000-0000",
                            "telefone (11) 90000-0001", "cel. 90000 0000"],   # nenhuma linha de verdade começa assim: são os que se usam em modelo
    "cep": ["01310-100", "01.310-100", "CEP 01310100", "CEP: 01.310.100", "cep.: 01310100", "CEP - 01310100", "C.E.P. 01310100"],
    "email": ["ana.souza@exemplo.com.br", "joao_silva-x@escritorio.adv.br", "ANA@EXEMPLO.COM"],
}
ERRADOS = {
    "cpf": ["123.456.789-10", "111.111.111-11", "12345678910", "99123456789091", "1234567890912", "R$ 1.123.456,78"],
    "cnpj": ["11.222.333/0001-82", "11222333000182", "codigo 12ABC34501DE35", "00.000.000/0000-00"],
    "processo": ["1234567-00.2026.8.26.0100", "12345670020268260100"],
    "cartao": ["4111 1111 1111 1112", "2023 2024 2025 2026", "3526 0411 2223 3300 0181 5500 1000 0000 0111 1111 1111", "7111111111111111"],
    "telefone": ["2023-2024", "26/12/2026", "123.456.789-09", "11.222.333/0001-81", "123456-2024", "R$ 2.345,67", "10987654321", "Fls. 4500-4600",
                 "Protocolo 2345-6789", "R$ 5000-6000", "Nota 2024-1234", "fls. 11 2345-2024", "1134567890"],
    "cep": ["01310100", "123456-789", "R$ 12.345", "4501310-1009", "conta 12345-678", "Matrícula nº 12345-678"],
    "email": ["@perfil", "ana@", "a @ b"],
}


def _sem_espaco(texto: str) -> str:
    return re.sub(r"\s", "", texto)


@pytest.mark.parametrize("tipo", sorted(CERTOS))
def test_cada_tipo_de_dado_e_tarjado_no_meio_da_frase(contas, executor, tipo):
    frases, nome = [f"Antes {i} o dado {v} depois {i}" for i, v in enumerate(CERTOS[tipo])], tipo.split()[0]
    pdf, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(frases), tipos=[nome])
    texto = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    for i, v in enumerate(CERTOS[tipo]):
        rotulo = re.match(r"(?:[A-Za-z.]+[ :.-]+(?=[(+0-9]))?", v).group()
        assert _sem_espaco(v.removeprefix(rotulo)) not in _sem_espaco(texto), (v, texto)
        assert _sem_espaco(f"Antes {i} o dado {rotulo} depois {i}") in _sem_espaco(texto), ("o resto da frase fica, e nada do dado", v, texto)
    n = len(CERTOS[tipo])
    assert conf["resumo"] == f"Tarja por tipo: {n} {dados_pessoais.TIPOS[nome].varios}." and conf["avisos"] == []


@pytest.mark.parametrize("tipo", sorted(ERRADOS))
def test_numero_que_nao_e_o_dado_fica_como_esta(contas, executor, tipo):
    frases = [f"Item {v} fim" for v in ERRADOS[tipo]]
    pdf, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(frases), tipos=[tipo])
    assert PdfReader(io.BytesIO(pdf)).pages[0].extract_text().split("\n") == frases
    assert conf["resumo"] == f"Tarja por tipo: nenhum {dados_pessoais.TIPOS[tipo].um}."


@pytest.mark.parametrize("tipo, dado", [("cpf", "123.456.789-09"), ("cnpj", "11.222.333/0001-81"), ("processo", PROCESSO), ("cep", "01310-100"),
                                        ("telefone", "(11) 98765-4321")])
def test_dado_quebrado_em_duas_linhas(contas, executor, tipo, dado):
    """Cada página quebra o mesmo dado depois de um dos sinais em que um editor de texto quebra a linha."""
    cortes = [i + 1 for i, c in enumerate(dado) if c in ".-/)"]
    pdf, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(*[[f"Antes de {dado[:i]}", f"{dado[i:]} e depois"] for i in cortes]), tipos=[tipo])
    for i, p in zip(cortes, PdfReader(io.BytesIO(pdf)).pages):
        assert not re.search(r"[0-9]", texto := p.extract_text()), (dado[:i], texto)
        assert "Antes de" in texto and "e depois" in texto
    assert conf["resumo"].startswith(f"Tarja por tipo: {len(cortes)} ") and conf["avisos"] == []


@pytest.mark.parametrize("dado", ["ana.souza@\nexemplo.com.br", "ana.souza@exemplo.\ncom.br", "ana.souza\n@exemplo.com.br", "ana-\nsouza@exemplo.com.br"])
def test_email_quebrado_em_duas_linhas(contas, executor, dado):
    a, b = dado.split("\n")
    pdf, _ = _fazer(contas["ana"], executor, "tarjar_texto", _pdf([f"Escreva para {a}", f"{b} hoje"]), tipos=["email"])
    texto = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    assert "Escreva para" in texto and "hoje" in texto and not re.search("souza|exemplo|com|ana", texto), texto


def test_digito_errado_e_avisado_sem_mostrar_o_numero(contas, executor):
    pdf = _pdf(["CPF 123.456.789-10"], ["CPF 123.456.789-09"], ["CPF 987.654.321-01 e 123.456.789-10"])
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", pdf, tipos=["cpf"])
    assert conf["resumo"] == "Tarja por tipo: 1 CPF."
    assert len(conf["avisos"]) == 1 and conf["avisos"][0].startswith("3 números com formato de CPF não foram tarjados") and "(páginas 1 e 3)" in conf["avisos"][0]
    assert not re.search(r"123|987", str(conf))
    assert "123.456.789-10" in PdfReader(io.BytesIO(novo)).pages[0].extract_text()


def test_telefone_sem_ddd_nem_rotulo_nao_e_tarjado_e_e_avisado(contas, executor):
    """Entre folhas, protocolos e telefones, o número de oito algarismos é o mesmo: decide quem está lendo."""
    pdf = _pdf(["Anote: 3456-7890"], ["Fls. 4500-4600"], ["Telefones: 3456-7891, 3456-7892 / 3456-7893 e 3456-7894."])
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", pdf, tipos=["telefone"])
    assert conf["resumo"] == "Tarja por tipo: 4 telefones."
    assert len(conf["avisos"]) == 1 and conf["avisos"][0].startswith("1 número parecido com telefone não foi tarjado") and "(página 1)" in conf["avisos"][0]
    textos = [p.extract_text() for p in PdfReader(io.BytesIO(novo)).pages]
    assert "3456-7890" in textos[0] and "4500-4600" in textos[1] and not re.search("[0-9]", textos[2])


def test_o_mesmo_numero_num_lugar_certo_e_noutro_duvidoso_e_tarjado(contas, executor):
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(["Rua A, 12345-678", "conta 12345-678"]), tipos=["cep"])
    assert "12345" not in PdfReader(io.BytesIO(novo)).pages[0].extract_text() and conf["avisos"] == []


@pytest.mark.parametrize("linha, tipo, numero", [
    ("WhatsApp para envio de documentos: 11 98765 4321", "telefone", "98765"), ("Telefone para tratar do contrato: 11 3456-7891", "telefone", "3456"),
    ("Contato sobre o processo: 11 98765-4321", "telefone", "11"), ("CEP do contrato: 01310-100", "cep", "01310"), ("C.E.P. do processo 01.310-100", "cep", "310")])
def test_com_o_nome_do_dado_na_frase_a_palavra_do_meio_nao_o_salva(contas, executor, linha, tipo, numero):
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf([linha]), tipos=[tipo])
    assert numero not in PdfReader(io.BytesIO(novo)).pages[0].extract_text() and conf["avisos"] == [], conf


@pytest.mark.parametrize("linha, tipo", [("Imovel do contrato: 01310-100", "cep"), ("Envio de documentos: 11 3456-7890", "telefone"),
    ("Telefone do pedido: 3456-7890", "telefone")])
def test_numero_recusado_pela_palavra_de_antes_e_avisado(contas, executor, linha, tipo):
    """Pode ser o dado e pode não ser: quem decide é a pessoa, e para isso ela precisa saber que ele ficou."""
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(["Nada"], [linha]), tipos=[tipo])
    assert len(conf["avisos"]) == 1 and "a palavra antes dele indica outra coisa" in conf["avisos"][0] and "(página 2)" in conf["avisos"][0], conf
    assert not re.search("3456|01310", str(conf))


def test_digitos_verificadores():
    v = dados_pessoais
    assert v.cpf_valido("529.982.247-25") and not v.cpf_valido("529.982.247-52") and not v.cpf_valido("000.000.000-00") and not v.cpf_valido("1234")
    assert v.cnpj_valido("00.000.000/0001-91") and v.cnpj_valido("12.abc.345/01de-35") and not v.cnpj_valido("12.ABC.345/01DE-53")
    assert v.processo_valido(PROCESSO) and not v.processo_valido(PROCESSO.replace("8.26", "8.19"))
    assert v.cartao_valido("5555 5555 5555 4444") and not v.cartao_valido("5555 5555 5555 4445") and not v.cartao_valido("0000 0000 0000 0000")


TERMOS = ["José", "josé", "Ana Maria", "Ana  Maria", "(11) 9", "R$ 10,00", "ação", "a.b", "x+y", "[1]", "50%", "c\\d", "Ana|Maria", "$", "^", "#1", "É"]


@pytest.mark.parametrize("inteira", [False, True])
def test_termo_digitado_casa_o_mesmo_com_tipo_marcado(executor, inteira):
    """Com um tipo marcado a lista inteira vai como expressão regular: o ponto e o parêntese do termo digitado não podem virar comando."""
    folha = _pdf(["José e josé Anamaria", "Ana Maria e ANA MARIA", "Ana", "Maria (11) 98888 R$ 10,00 R$ 10x00", "ação Acao a.b axb x+y xxy", "[1] 1 50% c\\d c5", "Ana|Maria $ ^ #1 #12 É é"])
    op = catalogo.OPERACOES["tarjar_texto"]

    def tarjar(params: dict) -> str:
        r = executor.stirling.chamar(op.endpoint, [("e.pdf", folha)], catalogo.campos_nucleo(op, _validar("tarjar_texto", **params)), timeout_s=60)
        return PdfReader(io.BytesIO(r.conteudo)).pages[0].extract_text()

    for termo in TERMOS:
        params = {"termos": termo, "palavra_inteira": inteira}
        escapado = dados_pessoais.termos_digitados(params)[0]
        como_vai = executor.stirling.chamar(op.endpoint, [("e.pdf", folha)], catalogo.campos_nucleo(op, {**_validar("tarjar_texto"  , **params), "termos": escapado, "regex": True,
                                                                                                         "palavra_inteira": False}), timeout_s=60)
        assert PdfReader(io.BytesIO(como_vai.conteudo)).pages[0].extract_text() == tarjar(params), termo


def test_termos_e_tipos_juntos(contas, executor):
    pdf, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(["Fulano (de) Tal, CPF 123.456.789-09, e Fulano xdex Tal"]), termos="(de) Tal\n\nCPF", tipos=["cpf", "email"])
    texto = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    assert "Tal," not in texto and "xdex Tal" in texto and "CPF" not in texto and "789" not in texto
    assert conf["resumo"] == "Tarja por tipo: 1 CPF e nenhum e-mail. Tarja por termo: página 1."
    pdf, _ = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(["Vara 12 e CPF 123.456.789-09"]), termos=r"Vara \d+", regex=True, tipos=["cpf"])
    assert _sem_espaco(PdfReader(io.BytesIO(pdf)).pages[0].extract_text()) == "eCPF"


SEPARADO = {"~": "a\u0303", "^": "e\u0301"}   # a letra e o acento guardados um depois do outro: na folha é igual


@pytest.mark.parametrize("pedido", [{}, {"tipos": ["cpf"]}, {"margem": 2}, {"palavra_inteira": True}, {"rasterizar": True}],
    ids=["termo", "com tipo", "com margem", "inteira", "em imagem"])
def test_termo_com_o_acento_guardado_a_parte_e_tarjado(contas, executor, pedido):
    from test_z_opcoes_visualizador import _com_mapa
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", _com_mapa("Autor Jo~o Jos^ Silva", SEPARADO), termos="João José", **pedido)
    texto = PdfReader(io.BytesIO(novo)).pages[0].extract_text()
    assert not re.search("Jo", texto) and (pedido.get("rasterizar") or "Silva" in texto), texto
    assert conf["resumo"].endswith("Tarja por termo: página 1.") and not conf.get("avisos"), conf


def test_termo_com_espaco_que_nao_quebra_a_linha_e_tarjado(contas, executor):
    from test_z_opcoes_visualizador import _com_mapa
    novo, _ = _fazer(contas["ana"], executor, "tarjar_texto", _com_mapa("Autor Ana~Maria Silva", {"~": "\u00a0"}), termos="Ana Maria")
    assert "Maria" not in PdfReader(io.BytesIO(novo)).pages[0].extract_text()


@pytest.mark.parametrize("pedido", [{}, {"tipos": ["cpf"]}, {"rasterizar": True}, {"margem": 2}], ids=["termo", "com tipo", "em imagem", "com margem"])
def test_termo_que_continua_legivel_e_avisado(contas, executor, monkeypatch, pedido):
    """Um núcleo que devolve o arquivo como recebeu: a plataforma não pode calar."""
    original = executor.stirling.chamar
    monkeypatch.setattr(executor.stirling, "chamar", lambda endpoint, arquivos, campos=None, **k: Resposta(arquivos[0][1], "application/pdf", 1)
                        if "redact" in endpoint else original(endpoint, arquivos, campos, **k))
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(["nada"], ["Maria"], ["Ana e MARIA"]), termos="maria", **pedido)
    assert conf["avisos"][0] == "Nas páginas 2 e 3 continua legível o que você digitou. Cubra com “Tarjar áreas” antes de enviar.", conf
    assert "Maria" not in str(conf) and "MARIA" not in str(conf)


@pytest.mark.parametrize("termos, resumo, observacao", [
    ("maria", "Tarja por termo: páginas 1 e 3.", None), ("Joao", "Nada foi tarjado: o que você digitou não está no texto das páginas.", "acento faz diferença"),
    ("maria\n\nJoao\nana\npedro", "Tarja por termo: páginas 1 a 3.", "o 2º e o 4º termo da sua lista")])
def test_o_que_foi_feito_com_os_termos_e_dito(contas, executor, termos, resumo, observacao):
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(["Maria"], ["João e Ana"], ["Maria"]), termos=termos)
    assert conf["resumo"] == resumo and conf["estado"] == "conferida" and not conf.get("avisos"), conf
    assert (observacao in " ".join(conf["observacoes"])) if observacao else not conf.get("observacoes"), conf


def test_termo_achado_so_no_carimbo_conta_como_achado(contas, executor):
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", _com_nota("carimbo"), termos="fulano de tal")
    assert conf["resumo"] == "Tarja por termo: página 2." and not any("sua lista" in x for x in conf["observacoes"]), conf


def test_termo_longo_demais_e_recusado_tambem_sem_tipo():
    """O termo cresce ao virar expressão, e o núcleo descarta calado o que passa do limite dele: o trabalho terminava bem, e nada tinha sido tarjado."""
    assert "1º termo é longo demais" in _recusa("tarjar_texto", termos="." * 3000)


def test_o_que_a_tarja_de_texto_exige():
    assert _recusa("tarjar_texto") == _recusa("tarjar_texto", termos="  ", tipos=[]) == "Marque ao menos um tipo de dado ou informe os termos a tarjar."
    assert _validar("tarjar_texto", tipos=["cpf"])["tipos"] == ["cpf"] and _validar("tarjar_texto", termos="x", tipos=[])["termos"] == "x"
    assert _recusa("tarjar_texto", tipos=["rg"]) and _recusa("tarjar_texto", termos="x", margem=10.5) and _recusa("tarjar_texto", termos="x", margem=-1)
    assert "1º termo é longo demais" in _recusa("tarjar_texto", termos="." * 3000, tipos=["cpf"])
    assert _campos("tarjar_texto", termos="x") == {"redactColor": "#000000", "listOfText": "x", "caseSensitive": "false", "useRegex": "false", "wholeWordSearch": "false",
                                                   "customPadding": "0.0", "convertPDFToImage": "false"}


def test_diferenciar_maiusculas_e_margem(contas, executor):
    ana, folha = contas["ana"], _pdf(["Segredo segredo"])
    assert "egredo" not in PdfReader(io.BytesIO(_fazer(ana, executor, "tarjar_texto", folha, termos="segredo")[0])).pages[0].extract_text()
    assert "Segredo" in PdfReader(io.BytesIO(_fazer(ana, executor, "tarjar_texto", folha, termos="segredo", diferenciar_maiusculas=True)[0])).pages[0].extract_text()

    def tarja(**k):
        return caixa_escura(_imagem(executor, _fazer(ana, executor, "tarjar_texto", _pdf(["Segredo"]), termos="segredo", **k)[0], 1, 72))

    a = tarja()
    for b in (tarja(margem=8), tarja(margem=8, rasterizar=True)):
        assert [x - y for x, y in zip(a, b)] == pytest.approx([8, 8, -8, -8], abs=1.5)


def test_margem_so_nas_tarjas_novas_e_com_tipos_em_blocos(contas, executor, recebidos, monkeypatch):  # noqa: F811
    ana = contas["ana"]
    antiga, _ = _fazer(ana, executor, "tarjar_texto", _pdf(*[["", "", "Segredo", "Fim"]] * 3), termos="segredo")
    original = ana.enviar("Autos.pdf", antiga).json()["versao_atual"]["id"]
    _pedido_pequeno(executor, monkeypatch)
    recebidos.clear()
    _, t = ana.operar("tarjar_texto", [original], executor, termos="segredo", tipos=["cpf"], margem=5)
    assert t["estado"] == "concluido" and recebidos == [2, 1] and t["resultado"]["conferencia"]["avisos"] == [], t
    pdf = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content
    assert caixa_escura(_imagem(executor, pdf, 3, 72)) == caixa_escura(_imagem(executor, antiga, 3, 72)), "a tarja de antes fica como estava"


def test_margem_que_nao_pode_ser_aplicada_e_avisada(contas, executor, monkeypatch):
    monkeypatch.setattr(protecao, "_TARJA", re.compile(rb"nada (x)"))
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(["Um"], ["Segredo"]), termos="segredo", margem=5)
    assert conf["avisos"] == ["A margem não pôde ser aplicada em 1 página(s) (2). Ali a tarja ficou do tamanho do texto."]


def test_tipos_em_arquivo_grande(contas, executor, recebidos, monkeypatch):  # noqa: F811
    """Cada bloco leva só os números das páginas dele: a numeração trocada deixaria o dado à vista."""
    ana, cpfs = contas["ana"], ["529.982.247-25", "12345678909", "111.444.777-35", "52998224725", "123.456.789-09"]
    vid = ana.enviar("Autos.pdf", _pdf(*[[f"Folha {i}", f"CPF {c} e 123.456.789-1{i}"] for i, c in enumerate(cpfs, 1)])).json()["versao_atual"]["id"]
    _pedido_pequeno(executor, monkeypatch)
    _, t = ana.operar("tarjar_texto", [vid], executor, tipos=["cpf"])
    assert t["estado"] == "concluido", t["erro"]
    pdf, conf = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content, t["resultado"]["conferencia"]
    assert recebidos == [2, 2, 1]
    for i, (c, p) in enumerate(zip(cpfs, PdfReader(io.BytesIO(pdf)).pages), 1):
        assert c not in p.extract_text() and f"Folha {i}" in p.extract_text() and f"123.456.789-1{i}" in p.extract_text()
    assert conf["resumo"] == "Tarja por tipo: 5 CPFs." and "5 números com formato de CPF" in conf["avisos"][0] and "(páginas 1 a 5)" in conf["avisos"][0]


def test_tipos_com_as_paginas_em_imagem(contas, executor, recebidos):  # noqa: F811
    pdf, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(*[["CPF 123.456.789-09"]] * 3), tipos=["cpf"], rasterizar=True)
    assert recebidos == [3, 2, 1] and conf["resumo"] == "Tarja por tipo: 3 CPFs."
    assert all(not p.extract_text().strip() for p in PdfReader(io.BytesIO(pdf)).pages)


@pytest.mark.parametrize("imagem", [False, True])
def test_o_que_sobrou_legivel_e_avisado_com_a_pagina(contas, executor, monkeypatch, imagem):
    """Um núcleo que devolve o arquivo como recebeu: a plataforma não pode dizer que tarjou."""
    original = executor.stirling.chamar
    monkeypatch.setattr(executor.stirling, "chamar", lambda endpoint, arquivos, campos=None, **k: Resposta(arquivos[0][1], "application/pdf", 1)
                        if "redact" in endpoint else original(endpoint, arquivos, campos, **k))
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(["nada"], ["CPF 123.456.789-09"], ["123.456.789-09 e 529.982.247-25"]), tipos=["cpf"], rasterizar=imagem)
    assert conf["resumo"] == "Tarja por tipo: nenhum CPF."
    assert conf["avisos"][0] == "Continuam legíveis no resultado 3 CPFs (páginas 2 e 3). Cubra com “Tarjar áreas” antes de enviar."


def _digitalizada(texto: str = "") -> sinteticos.Pagina:
    p = P(imagens=[(0, 0, 595, 842, (200, 200, 200))])
    return p.texto(40, 20, texto, 8) if texto else p


@pytest.mark.parametrize("parametros", [{"tipos": ["cpf"]}, {"termos": "Maria"}])
def test_pagina_sem_texto_tem_aviso(contas, executor, parametros):
    pdf = sinteticos.montar_pdf([P().texto(40, 700, "Maria 123.456.789-09"), _digitalizada(), P(), _digitalizada()])
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", pdf, **parametros)
    assert conf["avisos"] == ["Nada foi tarjado nas páginas 2 e 4: não há texto pesquisável ali, só imagem ou desenho. Faça o OCR antes ou cubra com “Tarjar áreas”."]
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(["Maria 123.456.789-09"]), **parametros)
    assert not conf.get("avisos")


def test_leitura_que_falha_nao_derruba_a_tarja_por_termo(contas, executor, monkeypatch):
    def falha(*a, **k):
        raise ValueError
    monkeypatch.setattr(dados_pessoais, "ler", falha)
    pdf, conf = _fazer(contas["ana"], executor, "tarjar_texto", _pdf(["O segredo"]), termos="segredo")
    assert "segredo" not in PdfReader(io.BytesIO(pdf)).pages[0].extract_text() and "páginas sem texto" in conf["observacoes"][0]


def test_pagina_digitalizada_com_rodape_tambem_e_avisada():
    """O sistema do tribunal carimba uma linha de texto em cada folha digitalizada."""
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["Assinado eletronicamente. Número do documento: 26122610"], ["Texto " * 5])))
    s = StreamObject()
    s.set_data(b"\0")
    s.update({N("/Type"): N("/XObject"), N("/Subtype"): N("/Image"), N("/Width"): NumberObject(1654), N("/Height"): NumberObject(2339), N("/ColorSpace"): N("/DeviceGray"),
              N("/BitsPerComponent"): NumberObject(8)})
    w.pages[0]["/Resources"][N("/XObject")] = DictionaryObject({N("/Im1"): w._add_object(s)})
    avisos = dados_pessoais.aviso_sem_texto(dados_pessoais.ler(_gravar(w), ["cpf"]))
    assert len(avisos) == 1 and avisos[0].startswith("A página 1 parece digitalizada, com pouco texto pesquisável.")


def test_dado_em_campo_comentario_marcador_e_propriedade_e_avisado(contas, executor):
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["Ficha"], ["Outra"])))
    w.pages[1][N("/Annots")] = ArrayObject([w._add_object(DictionaryObject({
        N("/Type"): N("/Annot"), N("/Subtype"): N("/Text"), N("/Rect"): ArrayObject(map(NumberObject, (10, 10, 30, 30))),
        N("/Contents"): TextStringObject("CPF 123.456.789-09")}))])
    w.add_outline_item("Procuração de 529.982.247-25", 0)
    w.add_attachment("a.txt", b"x")
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", _gravar(w), tipos=["cpf"])
    aviso = conf["avisos"][-1]
    assert "comentário, link ou campo de formulário (página 2)" in aviso and "nos marcadores" in aviso and "123" not in aviso, conf
    assert conf["observacoes"] == ["Os anexos do PDF não foram examinados."]
    fora = dados_pessoais.fora_do_texto(_pdf(["CPF 123.456.789-09"]), dados_pessoais.Procura(["cpf"]))
    assert fora == dados_pessoais.Fora(), "o que está no texto da página é com a tarja"


def test_numeros_errados_demais_para_listar():
    """A lista de exceções não cabe no termo do núcleo: aí vão só os números certos, um a um."""
    texto = " ".join(f"{i:03d}.456.789-0{(int(dados_pessoais.cpf_valido(f'{i:03d}.456.789-00')) + 0)}" for i in range(300)) + " 123.456.789-09"
    certos, errados = dados_pessoais.achar(texto, ["cpf"])
    termos = dados_pessoais.expressoes(certos, errados, ["cpf"])
    assert len(errados) > 250 and all(len(t) <= 4096 for t in termos)
    assert {m.group() for t in termos for m in re.finditer(t, texto)} == {a.texto for a in certos}


@pytest.mark.parametrize("ataque", ["1 " * 100_000, "1" * 200_000, "a." * 100_000, "a-\n" * 70_000, "12." * 70_000, "(11" * 70_000, "@a." * 70_000, "9 9.9-" * 40_000,
                                    "123.456.789-10 " * 20_000, "1234567-00.2026.8.26.0100 " * 12_000, "3456-7890 " * 30_000, "tel " * 70_000])
def test_texto_hostil_nao_prende_a_procura(ataque):
    inicio = time.process_time()
    dados_pessoais.achar(ataque, list(dados_pessoais.TIPOS))
    assert time.process_time() - inicio < 10


def test_o_prazo_vale_dentro_da_procura():
    with pytest.raises(ferramentas_pdf.ErroPdf):
        dados_pessoais.achar("123.456.789-10 " * 20_000, ["cpf"], fim=time.monotonic() - 1)


# ---------------------------------------------------------------------------- tarjar texto: o que não está no texto da página
def _tudo(pdf: bytes) -> str:
    """Tudo o que está escrito no arquivo, objeto por objeto e descomprimido."""
    leitor, partes = PdfReader(io.BytesIO(pdf)), []
    for i in range(1, int(leitor.trailer["/Size"])):
        try:
            o = leitor.get_object(i)
        except Exception:
            continue
        partes.append(str(o))
        if isinstance(o, StreamObject):
            partes.append(o.get_data().decode("latin-1"))
    return "\n".join(partes)


def _desenho(w: PdfWriter, texto: str) -> object:
    s = StreamObject()
    s.set_data(f"BT /F1 10 Tf 5 30 Td ({texto}) Tj ET".encode("latin-1"))
    s.update({N("/Type"): N("/XObject"), N("/Subtype"): N("/Form"), N("/BBox"): ArrayObject(map(NumberObject, (0, 0, 300, 60))),
              N("/Resources"): DictionaryObject({N("/Font"): w.pages[0]["/Resources"]["/Font"]})})
    return w._add_object(s)


def _com_nota(tipo: str, texto: str = "Assinado por FULANO DE TAL:12345678909", girada: int = 0) -> bytes:
    """Uma anotação com desenho próprio, e ao lado um carimbo que não tem nada a ver."""
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["Nada aqui"], ["Segunda"])))
    p = w.pages[1]
    if girada:
        p[N("/Rotate")] = NumberObject(girada)
    nota = DictionaryObject({N("/Type"): N("/Annot"), N("/Subtype"): N("/Stamp" if tipo == "carimbo" else "/Widget"), N("/F"): NumberObject(4), N("/P"): p.indirect_reference,
                             N("/Rect"): ArrayObject(map(NumberObject, (100, 500, 400, 560))), N("/AP"): DictionaryObject({N("/N"): _desenho(w, texto)})})
    ref = w._add_object(nota)
    if tipo == "carimbo":
        nota[N("/Contents")] = TextStringObject(texto)
        nota[N("/Popup")] = w._add_object(DictionaryObject({N("/Type"): N("/Annot"), N("/Subtype"): N("/Popup"), N("/Parent"): ref,
            N("/Rect"): ArrayObject(map(NumberObject, (0, 0, 9, 9)))}))
    else:
        nota.update({N("/FT"): N("/Sig" if tipo == "assinatura" else "/Tx"), N("/T"): TextStringObject("Campo1")})
        nota[N("/V")] = TextStringObject(texto) if tipo == "campo" else w._add_object(DictionaryObject({
            N("/Type"): N("/Sig"), N("/Filter"): N("/Adobe.PPKLite"), N("/SubFilter"): N("/adbe.pkcs7.detached"), N("/Name"): TextStringObject(texto),
            N("/Contents"): ByteStringObject(b"\x30\x82" + texto.encode() + b"\0" * 20), N("/ByteRange"): ArrayObject(map(NumberObject, (0, 10, 20, 10)))}))
        w.root_object[N("/AcroForm")] = w._add_object(DictionaryObject({N("/Fields"): ArrayObject([ref]), N("/SigFlags"): NumberObject(3)}))
        if tipo == "assinatura":
            w.root_object[N("/Perms")] = DictionaryObject({N("/DocMDP"): nota.raw_get("/V")})
    outra = w._add_object(DictionaryObject({N("/Type"): N("/Annot"), N("/Subtype"): N("/Stamp"), N("/F"): NumberObject(4),
                                            N("/Rect"): ArrayObject(map(NumberObject, (100, 200, 400, 260))), N("/AP"): DictionaryObject({N("/N"): _desenho(w, "URGENTE")})}))
    p[N("/Annots")] = ArrayObject([outra, ref] + ([nota.raw_get("/Popup")] if tipo == "carimbo" else []))
    return _gravar(w)


@pytest.mark.parametrize("pedido", [{"tipos": ["cpf"]}, {"termos": "fulano de tal:12345678909"}, {"tipos": ["cpf"], "rasterizar": True}])
@pytest.mark.parametrize("tipo", ["carimbo", "campo", "assinatura"])
def test_dado_em_carimbo_campo_ou_selo_de_assinatura_e_tarjado(contas, executor, tipo, pedido):
    """O núcleo desenha essas partes por cima da página e não as tarja: o CPF do selo continuava legível, sem aviso nenhum."""
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", _com_nota(tipo), confirmar_alteracao_assinado=True, **pedido)
    assert "12345678909" not in _tudo(novo), conf
    if "tipos" in pedido:
        assert conf["resumo"] == "Tarja por tipo: 1 CPF."
    assert not conf.get("avisos") and "(página 2)" in conf["observacoes"][0], conf
    assert ("assinatura digital saiu do arquivo" in conf["observacoes"][0]) == (tipo == "assinatura")
    if not pedido.get("rasterizar"):
        pagina = PdfReader(io.BytesIO(novo)).pages[1]
        assert "Segunda" in pagina.extract_text() and "Assinado por" in pagina.extract_text()
        assert ("FULANO" in pagina.extract_text()) == ("tipos" in pedido)
        assert [a.get_object()["/Subtype"] for a in pagina["/Annots"]] == ["/Stamp"], "a outra anotação continua"
    x0, y0, x1, y1 = caixa_escura(_imagem(executor, novo, 2, 72), 20)
    assert 100 < x0 < x1 < 400 and 842 - 560 < y0 < y1 < 842 - 500, "a tarja está em cima do selo"


@pytest.mark.parametrize("girada", [90, 270])
def test_selo_em_pagina_girada_fica_no_lugar(contas, executor, girada):
    pdf = _com_nota("carimbo", girada=girada)
    novo, _ = _fazer(contas["ana"], executor, "tarjar_texto", pdf, tipos=["cpf"])
    assert PdfReader(io.BytesIO(novo)).pages[1].rotation == girada and "12345678909" not in _tudo(novo)
    w = PdfWriter(clone_from=io.BytesIO(novo))
    w.pages[1][NameObject("/Rotate")] = NumberObject(0)   # sem o giro a tarja fica deitada e se separa das letras
    b = io.BytesIO()
    w.write(b)
    x0, y0, x1, y1 = caixa_escura(_imagem(executor, b.getvalue(), 2, 72), 20)
    assert 100 < x0 < x1 < 400 and 842 - 560 < y0 < y1 < 842 - 500, "a tarja está em cima do selo"


def test_selo_em_arquivo_grande(contas, executor, monkeypatch):
    ana = contas["ana"]
    vid = ana.enviar("Autos.pdf", _com_nota("assinatura")).json()["versao_atual"]["id"]
    _pedido_pequeno(executor, monkeypatch)
    _, t = ana.operar("tarjar_texto", [vid], executor, tipos=["cpf"], confirmar_alteracao_assinado=True)
    assert t["estado"] == "concluido", t["erro"]
    novo, conf = ana.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content, t["resultado"]["conferencia"]
    assert "12345678909" not in _tudo(novo) and conf["resumo"] == "Tarja por tipo: 1 CPF." and "(página 2)" in conf["observacoes"][0]


# “NOME:CPF” seguido do que vem depois dele num certificado: o primeiro byte, 0x30, é também o algarismo zero
DO_CERTIFICADO = b"\x30\x82\x04\x00\x02\x01\x01\x0c\x12FULANO:12345678909\x30\x82\x01\x22\x30\x0d\xff"


@pytest.mark.parametrize("bytes_, tipos, tem", [
    (DO_CERTIFICADO, ["cpf"], True), (DO_CERTIFICADO, ["cnpj"], False), (b"\x30\x82\x04\x00\x0c\x1bEMPRESA LTDA:11222333000181\x30\x82\x01\x22", ["cnpj"], True),
    (b"\x30\x82\x04\x00\x04\x33" + b"01011980" + b"12345678909" + b"0" * 26 + b"SSPSP " + b"\xa0\x19", ["cpf"], True),
    (b"\x30\x82\x04\x00\x04\x33" + b"01011980" + b"12345678910" + b"0" * 26 + b"SSPSP " + b"\xa0\x19", ["cpf"], False)])
def test_cpf_dentro_do_certificado(bytes_, tipos, tem):
    assert dados_pessoais.Procura(tipos).tem(dados_pessoais._escrito(ByteStringObject(bytes_))) is tem


def _escondido(onde: str) -> bytes:
    cpf, w = "123.456.789-09", PdfWriter(clone_from=io.BytesIO(_pdf(["Nada aqui"])))
    p = w.pages[0]

    def nota(**k) -> DictionaryObject:
        return DictionaryObject({N("/Type"): N("/Annot"), N("/F"): NumberObject(4), N("/Rect"): ArrayObject(map(NumberObject, (10, 10, 90, 30))),
            **{N("/" + c): v for c, v in k.items()}})
    if onde == "xmp":
        s = StreamObject()
        s.set_data(XMP.replace("Contrato &amp; anexo", f"CPF {cpf}").encode())
        s.update({N("/Type"): N("/Metadata"), N("/Subtype"): N("/XML")})
        w.root_object[N("/Metadata")] = w._add_object(s)
    elif onde == "propriedade":
        w.add_metadata({"/Vara": f"CPF {cpf}"})
    elif onde == "formatado":
        p[N("/Annots")] = ArrayObject([w._add_object(nota(Subtype=N("/FreeText"), RC=TextStringObject(f"<p>{cpf}</p>")))])
    elif onde in ("avo", "avo oculto"):
        avo = DictionaryObject({N("/FT"): N("/Tx"), N("/T"): TextStringObject("cpf"), N("/V"): TextStringObject(cpf)})
        r = w._add_object(avo)
        pai = w._add_object(DictionaryObject({N("/T"): TextStringObject("a"), N("/Parent"): r}))
        k = w._add_object(nota(Subtype=N("/Widget"), Parent=pai, F=NumberObject(4 if onde == "avo" else 2)))
        pai.get_object()[N("/Kids")], avo[N("/Kids")], p[N("/Annots")] = ArrayObject([k]), ArrayObject([pai]), ArrayObject([k])
        w.root_object[N("/AcroForm")] = DictionaryObject({N("/Fields"): ArrayObject([r])})
    elif onde == "orfao":   # campo sem lugar na página
        w.root_object[N("/AcroForm")] = DictionaryObject({N("/Fields"): ArrayObject([w._add_object(DictionaryObject({
            N("/FT"): N("/Tx"), N("/T"): TextStringObject("cpf"), N("/V"): TextStringObject(cpf)}))])})
    elif onde == "descricao":
        elemento = w._add_object(DictionaryObject({N("/Type"): N("/StructElem"), N("/S"): N("/Figure"), N("/Alt"): TextStringObject(f"Documento de {cpf}"),
            N("/Pg"): p.indirect_reference}))
        w.root_object[N("/StructTreeRoot")] = w._add_object(DictionaryObject({N("/Type"): N("/StructTreeRoot"), N("/K"): ArrayObject([elemento])}))
    else:   # assinatura que não aparece: o CPF está no nome e no certificado
        v = w._add_object(DictionaryObject({N("/Type"): N("/Sig"), N("/Filter"): N("/Adobe.PPKLite"), N("/Contents"): ByteStringObject(DO_CERTIFICADO),
                                            N("/ByteRange"): ArrayObject(map(NumberObject, (0, 10, 20, 10)))}))
        invisivel = nota(Subtype=N("/Widget"), FT=N("/Sig"), T=TextStringObject("s"), V=v)
        invisivel[N("/Rect")] = ArrayObject(map(NumberObject, (0, 0, 0, 0)))
        k = w._add_object(invisivel)
        p[N("/Annots")] = ArrayObject([k])
        w.root_object[N("/AcroForm")] = DictionaryObject({N("/Fields"): ArrayObject([k]), N("/SigFlags"): NumberObject(3)})
    return _gravar(w)


@pytest.mark.parametrize("onde, dito", [("xmp", "nas propriedades do arquivo"), ("propriedade", "nas propriedades do arquivo"), ("formatado", "campo de formulário (página 1)"),
                                        ("avo oculto", "campo de formulário (página 1)"), ("orfao", "campo de formulário"), ("descricao",
                                            "na descrição de figuras"), ("assinatura", "na assinatura digital")])
@pytest.mark.parametrize("pedido", [{"tipos": ["cpf"]}, {"termos": "123.456.789-09\nfulano"}])
def test_dado_que_a_tarja_nao_alcanca_e_avisado(contas, executor, onde, dito, pedido):
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", _escondido(onde), confirmar_alteracao_assinado=True, **pedido)
    assert re.search(r"123\.456\.789-09|12345678909", _tudo(novo)), "o dado continua lá: por isso o aviso"
    assert len(conf["avisos"]) == 1 and dito in conf["avisos"][0] and "Converter páginas em imagem" in conf["avisos"][0] and "123" not in str(conf), conf
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", _escondido(onde), confirmar_alteracao_assinado=True, rasterizar=True, **pedido)
    assert not re.search(r"123\.456\.789-09|12345678909", _tudo(novo)) and not conf.get("avisos"), conf


@pytest.mark.parametrize("pedido", [{"tipos": ["cpf"]}, {"termos": "123.456.789-09\nfulano"}])
def test_campo_sem_desenho_e_tarjado_com_o_valor_que_vem_de_cima(contas, executor, pedido):
    """O leitor da pessoa mostra o valor, venha ele do campo ou de quem está acima dele na árvore: antes, a tarja só avisava que não o alcançava."""
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", _escondido("avo"), **pedido)
    assert not re.search(r"123\.456\.789-09|12345678909", _tudo(novo)) and not conf.get("avisos") and "(página 1)" in conf["observacoes"][0], conf


def _anotada(subtipo: str = "/Text", sinais: int = 4, **chaves) -> bytes:
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["Nada aqui"])))
    if chaves.pop("desenho", False):
        chaves["AP"] = DictionaryObject({N("/N"): _desenho(w, "CPF 123.456.789-09")})
    w.pages[0][N("/Annots")] = ArrayObject([w._add_object(DictionaryObject({
        N("/Type"): N("/Annot"), N("/Subtype"): N(subtipo), N("/F"): NumberObject(sinais), N("/Rect"): ArrayObject(map(NumberObject, (100, 500, 400, 560))),
        **{N("/" + k): v for k, v in chaves.items()}}))])
    return _gravar(w)


@pytest.mark.parametrize("pedido", [{"termos": "maria de souza"}, {"tipos": ["cpf"]}], ids=["termo", "tipo"])
@pytest.mark.parametrize("subtipo, chave", [("/Text", "T"), ("/Text", "Subj"), ("/FileAttachment", "FS")], ids=["autor", "assunto", "arquivo preso"])
def test_autor_assunto_e_arquivo_de_comentario_sao_avisados(contas, executor, subtipo, chave, pedido):
    valor = TextStringObject("Maria de Souza 123.456.789-09")
    pdf = _anotada(subtipo, **{chave: DictionaryObject({N("/Type"): N("/Filespec"), N("/UF"): valor}) if chave == "FS" else valor})
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", pdf, **pedido)
    assert "em comentário, link ou campo de formulário (página 1)" in " ".join(conf["avisos"]), conf
    assert ("Os anexos do PDF não foram examinados." in conf.get("observacoes", [])) == (chave == "FS"), conf


@pytest.mark.parametrize("sinais", [2, 4 | 32], ids=["oculto", "so na impressao"])
def test_carimbo_que_a_tela_nao_mostra_e_avisado(contas, executor, sinais):
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", _anotada("/Stamp", sinais, desenho=True), tipos=["cpf"])
    assert "(página 1)" in " ".join(conf["avisos"]), conf
    assert PdfReader(io.BytesIO(novo)).pages[0].extract_text() == "Nada aqui", "ele não passa a aparecer"


@pytest.mark.parametrize("onde", ["/Metadata", "/PieceInfo", "/AA", "/A"])
def test_o_que_a_propria_pagina_guarda_e_avisado(contas, executor, onde):
    texto = TextStringObject("123.456.789-09")
    script = DictionaryObject({N("/S"): N("/JavaScript"), N("/JS"): texto})
    if onde == "/A":
        pdf = _anotada("/Link", A=script)
    else:
        w = PdfWriter(clone_from=io.BytesIO(_pdf(["Nada aqui"])))
        ficha = StreamObject()
        ficha.set_data(b"<x>123.456.789-09</x>")
        ficha.update({N("/Type"): N("/Metadata"), N("/Subtype"): N("/XML")})
        w.pages[0][N(onde)] = {"/Metadata": lambda: w._add_object(ficha), "/PieceInfo": lambda: DictionaryObject({N("/Editor"): DictionaryObject({N("/Private"): texto})}),
                               "/AA": lambda: DictionaryObject({N("/O"): script})}[onde]()
        pdf = _gravar(w)
    _, conf = _fazer(contas["ana"], executor, "tarjar_texto", pdf, tipos=["cpf"])
    assert ("em comentário, link" if onde == "/A" else "em outra parte do arquivo") in " ".join(conf["avisos"]), conf


@pytest.mark.parametrize("pedido", [{"tipos": ["cpf"]}, {"termos": "123.456.789-09"}], ids=["tipo", "termo"])
def test_imagem_com_senha_de_permissoes_deixa_so_as_paginas(contas, executor, pedido):
    """O arquivo cifrado não deixava separar as páginas: o título, os marcadores e o anexo continuavam no resultado."""
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["CPF 123.456.789-09"])))
    w.add_outline_item("Capitulo", 0)
    w.add_attachment("a.txt", b"CPF 123.456.789-09")
    w.add_metadata({"/Title": "Ficha 123.456.789-09"})
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", _so_permissoes(_gravar(w), Pode(0)), rasterizar=True, **pedido)
    leitor = PdfReader(io.BytesIO(novo))
    assert not leitor.is_encrypted and not leitor.attachments and not leitor.outline and not (leitor.metadata or {}).get("/Title"), conf
    assert not conf.get("avisos"), conf


def test_texto_que_nenhum_programa_le_e_avisado(contas, executor):
    """A fonte desenha os algarismos e não diz quais são: a folha mostra um CPF, e o texto extraído são nomes de desenhos."""
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["ABCDEFGHIJKLMN"], ["Texto comum da segunda página"])))
    w.pages[0]["/Resources"][N("/Font")] = DictionaryObject({N("/F1"): DictionaryObject({
        N("/Type"): N("/Font"), N("/Subtype"): N("/Type1"), N("/BaseFont"): N("/ABCDEF+Helvetica"), N("/Encoding"): DictionaryObject({
            N("/Type"): N("/Encoding"), N("/Differences"): ArrayObject([NumberObject(65), *(N(f"/g{i}") for i in range(14))])})})})
    for pedido in ({"tipos": ["cpf"]}, {"termos": "Maria"}):
        _, conf = _fazer(contas["ana"], executor, "tarjar_texto", _gravar(w), **pedido)
        assert len(conf["avisos"]) == 1 and conf["avisos"][0].startswith("Na página 1 há texto que nenhum programa consegue ler"), conf


def test_tarja_que_a_contagem_nao_viu_e_dita(contas, executor):
    """O número desenhado de trás para a frente: o núcleo o tarja, e o nosso leitor não o enxerga."""
    p = P()
    pdf = _gravar(PdfWriter(clone_from=io.BytesIO(sinteticos.montar_pdf([p.texto(40, 700, "x"), P().texto(40, 700, "Outra")]))))
    w = PdfWriter(clone_from=io.BytesIO(pdf))
    s = StreamObject()
    s.set_data(b"BT /F1 12 Tf 1 0 0 1 88 700 Tm (789-09 fim) Tj 1 0 0 1 40 700 Tm (123.456.) Tj ET")
    w.pages[0][N("/Contents")] = w._add_object(s)
    novo, conf = _fazer(contas["ana"], executor, "tarjar_texto", _gravar(w), tipos=["cpf"])
    assert "789" not in PdfReader(io.BytesIO(novo)).pages[0].extract_text()
    assert conf["resumo"] == "Tarja por tipo: nenhum CPF." and "página 1" in conf["observacoes"][0] and "contagem" in conf["observacoes"][0], conf


def test_automacao_com_tipos(contas, executor):
    ana = contas["ana"]
    aid = ana.post("/api/v1/automacoes", json={"nome": "Tarjar dados", "passos": [{"operacao": "tarjar_texto", "parametros": {"tipos": ["cpf"]}}]}).json()["id"]
    t = _aplicar(ana, executor, "executar_automacao", _pdf(["CPF 123.456.789-09"]), automacao=aid)
    assert t["estado"] == "concluido", t["erro"]
    assert t["resultado"]["conferencia"]["passos"][0]["resumo"] == "Tarja por tipo: 1 CPF."


@pytest.mark.parametrize("margem, verificacao", [(0, "sem_indicios"), (2, "sem_indicios"), (10, "indicios")])
def test_texto_vizinho_coberto_pela_margem_e_acusado_pela_verificacao(contas, executor, margem, verificacao):
    """A margem é só desenho: o que ela cobre das linhas vizinhas continua no arquivo, e quem o recebe precisa saber."""
    t = _aplicar(contas["ana"], executor, "tarjar_texto", _pdf(["Linha de cima toda escrita", "Aqui o segredo mora", "Linha de baixo toda escrita"]),
        termos="segredo", margem=margem)
    assert t["resultado"]["verificacoes"][0]["estado"] == verificacao, t["resultado"]


# ---------------------------------------------------------------------------- metadados
XMP = """<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:pdf="http://ns.adobe.com/pdf/1.3/" xmlns:xmp="http://ns.adobe.com/xap/1.0/" pdf:Producer="Gerador antigo">
<dc:title><rdf:Alt><rdf:li xml:lang="x-default">Contrato &amp; anexo</rdf:li></rdf:Alt></dc:title><dc:creator><rdf:Seq><rdf:li>Ana</rdf:li></rdf:Seq></dc:creator>
<xmp:CreatorTool>Editor antigo</xmp:CreatorTool></rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>"""
FICHA = {"/Title": "Contrato & anexo", "/Author": "Ana", "/Subject": "Locação", "/Keywords": "a, b", "/Creator": "Editor antigo", "/Producer": "Gerador antigo",
    "/Vara": "3ª Cível"}


def _com_ficha(xmp: str = "") -> bytes:
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["Texto"])))
    w.add_metadata(FICHA)
    if xmp:
        s = StreamObject()
        s.set_data(xmp.encode())
        s.update({N("/Type"): N("/Metadata"), N("/Subtype"): N("/XML")})
        w.root_object[N("/Metadata")] = w._add_object(s)
    return _gravar(w)


def _ficha(pdf: bytes) -> dict:
    return {k: str(v) for k, v in PdfReader(io.BytesIO(pdf)).metadata.items() if str(v)}


def test_campo_vazio_ou_ausente_mantem_o_valor(contas, executor):
    ana = contas["ana"]
    pdf, conf = _fazer(ana, executor, "metadados", _com_ficha(), titulo="Novo", autor="", palavras_chave="")
    assert _ficha(pdf) == {**FICHA, "/Title": "Novo"} and conf["resumo"] == "Gravado: Título." and conf["avisos"] == []
    pdf, conf = _fazer(ana, executor, "metadados", _com_ficha())
    assert _ficha(pdf) == FICHA and conf["resumo"] == "Nenhum campo mudou."


def test_apagar_so_os_campos_pedidos(contas, executor):
    pdf, conf = _fazer(contas["ana"], executor, "metadados", _com_ficha(), apagar=["titulo", "gerador_pdf"], assunto="Compra")
    assert _ficha(pdf) == {k: v for k, v in {**FICHA, "/Subject": "Compra"}.items() if k not in ("/Title", "/Producer")}
    assert b"Contrato" not in pdf and conf["resumo"] == "Gravado: Assunto. Apagado: Título, Gerador do PDF."
    pdf, _ = _fazer(contas["ana"], executor, "metadados", _com_ficha(), apagar=list(catalogo.metadados.CAMPOS))
    assert _ficha(pdf) == {"/Vara": "3ª Cível"}


def test_programa_gerador_e_campos_extras(contas, executor):
    extras = f"Processo: {PROCESSO}\n\nVara: 5ª Cível\nNúmero de ordem: 12: ação “x” 😀"
    pdf, conf = _fazer(contas["ana"], executor, "metadados", _com_ficha(), programa_origem="Meu editor", gerador_pdf="Meu gerador", campos_extras=extras)
    assert _ficha(pdf) == {**FICHA, "/Creator": "Meu editor", "/Producer": "Meu gerador", "/Vara": "5ª Cível", "/Processo": PROCESSO,
                           "/Número de ordem": "12: ação “x” 😀"}
    assert conf["resumo"] == "Gravado: Programa de origem, Gerador do PDF, Processo, Vara, Número de ordem."


def test_metadados_pedido_que_nao_da_certo_e_recusado():
    assert "linha 2: use “Nome: valor”" in _recusa("metadados", campos_extras="Vara: 3\nsem sinal")
    for errado in ("Vara:", ": 3", "9x: 1", "a/b: 1", "x" * 61 + ": 1"):
        assert "linha 1: use “Nome: valor”" in _recusa("metadados", campos_extras=errado)
    assert "linha 1: o valor tem um caractere que não aparece" in _recusa("metadados", campos_extras="Vara: a\u200bb")
    assert catalogo.metadados.extras("Vara:\ta\u00a0b") == [("Vara", "a b")], "o espaço que vem do Word e a tabulação viram espaço comum"
    assert "campo próprio do PDF" in _recusa("metadados", campos_extras="TITLE: x") and "duas vezes" in _recusa("metadados", campos_extras="Vara: 1\nVara: 2")
    assert "no máximo 50" in _recusa("metadados", campos_extras="\n".join(f"C{i}: 1" for i in range(51)))
    assert "“Título” está preenchido e também marcado para apagar" in _recusa("metadados", titulo="x", apagar=["titulo"])
    assert _validar("metadados", titulo="", apagar=["titulo"]) and _validar("metadados", apagar=[]) and _recusa("metadados", apagar=["vara"])


def test_valor_antigo_no_xmp_e_avisado_e_o_sanitizar_o_tira(contas, executor):
    ana = contas["ana"]
    pdf, conf = _fazer(ana, executor, "metadados", _com_ficha(XMP), titulo="Novo", apagar=["autor", "gerador_pdf"], programa_origem="Editor antigo", assunto="Outro")
    assert "Contrato &amp; anexo" in PdfReader(io.BytesIO(pdf)).trailer["/Root"]["/Metadata"].get_data().decode()
    assert len(conf["avisos"]) == 1 and "outro valor em: Título, Autor, Gerador do PDF." in conf["avisos"][0], "o que é igual ao pedido não conta"
    limpo, _ = _fazer(ana, executor, "sanitizar", pdf, remover_javascript=False, remover_anexos=False, remover_xmp=True)
    assert "/Metadata" not in PdfReader(io.BytesIO(limpo)).trailer["/Root"] and _ficha(limpo)["/Title"] == "Novo", "o conselho do aviso funciona"


def test_xmp_hostil_nao_prende_a_conferencia():
    inicio = time.monotonic()
    for bloco in ("<dc:title >", "<dc:title ", "<dc:title><", "dc:title=\""):
        catalogo.metadados._valores(bloco * (catalogo.metadados.MAX_XMP // len(bloco)), ("dc:title",))
    assert time.monotonic() - inicio < 10


def test_remover_todos_continua_tirando_tudo_e_diz_que_o_digitado_nao_entrou(contas, executor):
    pdf, conf = _fazer(contas["ana"], executor, "metadados", _com_ficha(XMP), remover_todos=True)
    assert _ficha(pdf) == {} and "/Metadata" not in PdfReader(io.BytesIO(pdf)).trailer["/Root"] and conf["avisos"] == []
    pdf, conf = _fazer(contas["ana"], executor, "metadados", _com_ficha(), remover_todos=True, titulo="Novo")
    assert _ficha(pdf) == {} and "não foi gravado" in conf["avisos"][0]


def test_espaco_especial_no_valor_e_caractere_que_nao_se_grava():
    assert metadados.extras("Vara: 3ª\u00a0Cível\u2009de\u202fSP") == [("Vara", "3ª Cível de SP")]
    with pytest.raises(ValueError, match="linha 2: o valor tem um caractere"):
        metadados.extras("Vara: 3ª\nComarca: São\u200bPaulo")


def test_valor_longo_demais_nao_e_cortado_pela_tela(contas):
    w = PdfWriter(clone_from=io.BytesIO(_pdf(["a"])))
    w.add_metadata({"/Keywords": "palavra, " * 80 + "FIM", "/Title": "Curto"})
    vid = contas["ana"].enviar("a.pdf", _gravar(w)).json()["versao_atual"]["id"]
    ficha = contas["ana"].get(f"/api/v1/versoes/{vid}/metadados").json()
    assert ficha["cortados"] == ["palavras_chave"] and ficha["titulo"] == "Curto"


def test_valor_que_o_nucleo_nao_grava_descarta_o_resultado(contas, executor):
    """Ele lê "undefined" como campo ausente."""
    t = _aplicar(contas["ana"], executor, "metadados", _com_ficha(), titulo="undefined")
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "conferencia_divergente"


# ---- a tela
ABRIR_METADADOS = """
      const { app, estado } = base, op = JSON.parse(process.argv[2]);
      await import(new URL("ferramentas.js", web));
      respostas["/api/v1/versoes/v1/metadados"] = { titulo: "Antigo", autor: "Ana", assunto: null, palavras_chave: null, criador: "Editor", produtor: "Gerador" };
      respostas["/api/v1/versoes/v2/metadados"] = { titulo: "Segundo", autor: null, assunto: null, palavras_chave: null, criador: null, produtor: null };
      estado.operacoes = [op]; estado.selecao = [{ documento_id: "d1", versao_id: "v1" }];
      const form = new No("form"), campos = [];
      for (const p of op.parametros) if (p.nome !== "confirmar_alteracao_assinado") form.append(app.campoParametro(p, op, campos));
      const nota = app.ligarMetadados(campos), campo = (nome) => campos.find((l) => l.nome === nome);
      const sincronizar = async () => { for (const l of campos) if (l.sincronizar) l.sincronizar(); await esperar(); };
      const pedido = () => Object.fromEntries(campos.filter((l) => !l.oculto).map((l) => [l.nome, l.ler()]).filter(([, v]) => v !== undefined));
      const escrever = (nome, v) => { campo(nome).foco.value = v; };
      await sincronizar();
"""


def _operacao(op: str) -> dict:
    return catalogo.OPERACOES[op].esquema(lambda r: True)


def test_a_tela_abre_com_os_valores_do_arquivo_e_apagar_o_texto_apaga_o_campo():
    executar(ABRIR_METADADOS + """
      assert.equal(campo("titulo").foco.value, "Antigo");
      assert.equal(campo("programa_origem").foco.value, "Editor");
      assert.equal(campo("gerador_pdf").foco.value, "Gerador");
      assert.ok(campo("apagar").campo.hidden, "com os valores à vista, basta apagar o texto");
      assert.deepEqual(pedido(), { campos_extras: "", remover_todos: false, destino: "nova_versao" }, "o que não mudou não é mandado");
      escrever("titulo", ""); escrever("autor", "Bruno"); escrever("gerador_pdf", "  ");
      const p = pedido();
      assert.deepEqual(p.apagar, ["titulo", "gerador_pdf"]);
      assert.deepEqual([p.titulo, p.autor, p.gerador_pdf], [undefined, "Bruno", undefined]);""", _operacao("metadados"))


def test_a_tela_nao_corta_o_valor_que_nao_cabe_no_campo():
    executar(ABRIR_METADADOS + """
      respostas["/api/v1/versoes/v3/metadados"] = { titulo: "Curto", autor: null, assunto: null, palavras_chave: "palavra, palavra", criador: null, produtor: null, cortados: ["palavras_chave"] };
      estado.selecao = [{ documento_id: "d3", versao_id: "v3" }];
      await sincronizar();
      assert.equal(campo("palavras_chave").foco.value, "", "metade do valor não pode voltar para o PDF");
      assert.equal(campo("titulo").foco.value, "Curto");
      assert.ok(nota.textContent.includes("Palavras-chave"), nota.textContent);
      assert.deepEqual([pedido().apagar, pedido().palavras_chave], [undefined, undefined], "vazio mantém");
      escrever("palavras_chave", "nova");
      assert.equal(pedido().palavras_chave, "nova");""", _operacao("metadados"))


def test_a_tela_troca_os_valores_com_o_arquivo_e_em_lote_volta_a_manter():
    executar(ABRIR_METADADOS + """
      escrever("autor", "Digitado");
      await sincronizar();
      assert.equal(campo("autor").foco.value, "Digitado", "outro redesenho não apaga o que a pessoa digitou");
      estado.selecao = [{ documento_id: "d2", versao_id: "v2" }];
      await sincronizar();
      assert.deepEqual([campo("titulo").foco.value, campo("autor").foco.value], ["Segundo", ""]);
      estado.selecao = [{ documento_id: "d1", versao_id: "v1" }, { documento_id: "d2", versao_id: "v2" }];
      await sincronizar();
      assert.equal(campo("titulo").foco.value, "", "o título de um não pode ir para o outro");
      assert.ok(!campo("apagar").campo.hidden);
      assert.equal(pedido().apagar, undefined);
      campo("apagar").campo.todos("input")[1].checked = true;
      assert.deepEqual(pedido().apagar, ["autor"]);
      estado.selecao = [{ documento_id: "d9", versao_id: "nao-ha" }];
      await sincronizar();
      assert.ok(!campo("apagar").campo.hidden && nota.textContent.includes("Não foi possível ler"), nota.textContent);
      assert.equal(pedido().titulo, undefined);""", _operacao("metadados"))


def test_valor_que_chega_depois_do_que_a_pessoa_ja_digitou_nao_o_apaga():
    executar(ABRIR_METADADOS + """
      estado.selecao = [{ documento_id: "d2", versao_id: "v2" }];
      for (const l of campos) if (l.sincronizar) l.sincronizar();
      escrever("titulo", "Depressa");
      await esperar();
      assert.equal(campo("titulo").foco.value, "Depressa");
      assert.equal(pedido().titulo, "Depressa");""", _operacao("metadados"))


def test_escolha_multipla_opcional_pode_ficar_vazia():
    p = [{"nome": "tipos", "rotulo": "Tipos", "tipo": "multiplas", "opcoes": [{"valor": "cpf", "rotulo": "CPF"}]},
         {"nome": "idiomas", "rotulo": "Idiomas", "tipo": "multiplas", "padrao": ["por"], "opcoes": [{"valor": "por", "rotulo": "Português"}]}]
    executar("""
      await import(new URL("ferramentas.js", web));
      const campos = [];
      for (const p of JSON.parse(process.argv[2])) base.app.campoParametro(p, { id: "x" }, campos);
      assert.equal(campos[0].ler(), undefined);
      campos[0].campo.todos("input")[0].checked = true;
      assert.deepEqual(campos[0].ler(), ["cpf"]);
      campos[1].campo.todos("input")[0].checked = false;
      assert.throws(() => campos[1].ler(), /ao menos uma opção/);
      const op = { id: "x", parametros: JSON.parse(process.argv[2]) };
      base.app.campoParametro({ ...op.parametros[0], padrao: ["cpf"] }, op, campos);   // passo salvo de uma automação
      campos[2].campo.todos("input")[0].checked = false;
      assert.equal(campos[2].ler(), undefined);""", p)
