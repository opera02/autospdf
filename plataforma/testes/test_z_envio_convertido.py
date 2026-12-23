"""Office, imagens e celular acima do limite de um pedido: entram em partes, e a fila converte (ADR 83)."""

from __future__ import annotations

import dataclasses
import hashlib
import os
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from autospdf import capacidade, celular, manutencao, office, riscos, sinteticos
from autospdf.adaptadores.stirling import ErroNucleo, Resposta
from imagem_png import png
from test_z_auditoria_acesso import _chave
from test_z_envio_em_partes import (MB, _abrir, _conta, _mandar_tudo, _objetos, _parte, ana, app_partes, cfg, chefe, e,  # noqa: F401
                                    grande)

ACEITE = riscos.RISCOS["office_macro"].aceite


class Nucleo:
    """No lugar do núcleo: guarda o que recebeu e devolve um PDF."""

    def __init__(self) -> None:
        self.pedidos, self.erros, self.pdf, self.ao_chamar = [], [], sinteticos.peticao(), lambda: None

    def chamar(self, endpoint, arquivos, campos=None, nome_campo="fileInput", timeout_s=None, anexos=None, max_resposta=None):
        lidos = [(campo, nome, dados.read() if hasattr(dados, "read") else bytes(dados), tipo) for campo, nome, dados, tipo in anexos or []]
        self.pedidos.append(SimpleNamespace(endpoint=endpoint, campos=dict(campos or []), anexos=lidos, timeout_s=timeout_s))
        self.ao_chamar()
        if self.erros:
            raise self.erros.pop(0)
        return Resposta(self.pdf, "application/pdf", 1, None)


@pytest.fixture()
def nucleo(e, monkeypatch):  # noqa: F811
    n = Nucleo()
    monkeypatch.setattr(e.stirling, "chamar", n.chamar)
    return n


def _docx(mb: int = 3, texto: str = "Ação de cobrança") -> bytes:
    return sinteticos.acrescentar_zip(sinteticos.docx(texto), {"word/media/image1.jpg": os.urandom(mb * MB)})


def _xlsm() -> bytes:
    return sinteticos.acrescentar_zip(sinteticos.xlsm([["Custas", 150]]), {"xl/media/image1.jpg": os.urandom(3 * MB)})


def _fotos(n: int = 3) -> list[bytes]:
    return [png(600, 800, (i, 30, 30)) + os.urandom(MB) for i in range(n)]   # só o cabeçalho é lido antes do núcleo


def _de_imagens(fotos: list[bytes], **extra) -> dict:
    return {"tipo": "imagens", "nome": "Digitalização", "arquivos": [{"nome": f"IMG_{i}.png", "tamanho": len(f)} for i, f in enumerate(fotos)], **extra}


def _pedir(u, envio: dict, **corpo) -> dict:
    r = u.post(f"/api/v1/envios/{envio['id']}/concluir", json=corpo)
    assert r.status_code == 202 and r.json()["estado"] == "montando", r.text
    return r.json()


def _ver(u, envio: dict) -> dict:
    r = u.get(f"/api/v1/envios/{envio['id']}")
    assert r.status_code == 200, r.text
    return r.json()


def _rodar(e) -> None:  # noqa: F811
    e.executor().executar_pendentes()


def _trabalho(e, envio: dict) -> dict:  # noqa: F811
    return e.banco.um("SELECT t.* FROM trabalhos t JOIN envios x ON x.trabalho_id = t.id WHERE x.id::text = %s", (envio["id"],))


def _documentos(e, u) -> int:  # noqa: F811
    return e.banco.um("SELECT count(*) AS n FROM documentos WHERE dono_id::text = %s", (u.id,))["n"]


# ---------------------------------------------------------------------- Office
def test_documento_do_office_entra_em_partes_e_vira_pdf(ana, e, nucleo):  # noqa: F811
    dados, antes = _docx(), _objetos(e)
    envio = _mandar_tudo(ana, dados, nome="Petição inicial.docx", tipo="office", pasta="/Convertidos")
    _pedir(ana, envio)
    assert _ver(ana, envio)["estado"] == "montando" and nucleo.pedidos == []   # quem converte é a fila, não o pedido
    _rodar(e)
    r = _ver(ana, envio)
    assert r["estado"] == "concluido" and r["erro"] is None
    assert (r["resultado"]["nome"], r["resultado"]["pasta"], r["resultado"]["avisos"]) == ("Petição inicial.pdf", "/Convertidos", [])
    assert r["resultado"]["versao_atual"]["paginas"] == 2 and "automacao" in r["resultado"]
    [p] = nucleo.pedidos
    assert p.endpoint == "/api/v1/convert/file/pdf"
    assert [(c, n) for c, n, _, _ in p.anexos] == [("fileInput", "entrada.docx")] and p.anexos[0][2] == dados
    assert _objetos(e) == antes + 1   # fica o PDF; as partes saem
    a = e.banco.um("SELECT canal, detalhe FROM auditoria WHERE acao = 'documento.converter_office' AND objeto_id = %s", (r["resultado"]["id"],))
    assert a["canal"] == "web" and a["detalhe"]["formato"] == "docx" and "Petição" not in str(a["detalhe"])


def test_o_trabalho_da_conversao_aparece_na_atividade_sem_o_nome_do_arquivo(ana, e, nucleo):  # noqa: F811
    envio = _mandar_tudo(ana, _docx(), nome="Divórcio da Maria.docx", tipo="office")
    _pedir(ana, envio)
    _rodar(e)
    [t] = ana.get("/api/v1/trabalhos").json()["trabalhos"]
    assert t["nome"] == "Converter documento do Office em PDF" and t["estado"] == "concluido" and "Maria" not in str(t)
    assert t["resultado"]["saidas"][0]["documento_id"] == _ver(ana, envio)["resultado"]["id"]


def test_operacoes_de_conversao_nao_sao_pedidas_direto(ana):  # noqa: F811
    ids = {o["id"] for o in ana.get("/api/v1/operacoes").json()["operacoes"]}
    assert not ids & {"converter_office", "converter_imagens"}
    v = ana.enviar("Peça.pdf", sinteticos.peticao()).json()["versao_atual"]["id"]
    for op in ("converter_office", "converter_imagens"):
        r = ana.post(f"/api/v1/operacoes/{op}", json={"entradas": [v], "parametros": {"envio": str(uuid.uuid4())}})
        assert r.status_code == 403 and "outra função" in r.json()["erro"]["mensagem"], r.text


def test_macro_para_e_pede_o_aceite_sem_perder_as_partes(ana, e, nucleo):  # noqa: F811
    dados = _xlsm()
    envio = _mandar_tudo(ana, dados, nome="Cálculo.xlsm", tipo="office")
    _pedir(ana, envio)
    _rodar(e)
    r = _ver(ana, envio)
    assert r["estado"] == "recebendo" and len(r["recebidas"]) == envio["partes"] and nucleo.pedidos == []
    assert r["erro"]["codigo"] == "risco_requer_aceite" and r["erro"]["risco"]["aceite"] == ACEITE and r["erro"]["risco"]["declaracao"]
    _pedir(ana, envio, aceite_riscos="sim")   # só vale a declaração desta versão do texto
    _rodar(e)
    assert _ver(ana, envio)["erro"]["codigo"] == "risco_requer_aceite"
    _pedir(ana, envio, aceite_riscos=ACEITE)
    assert _ver(ana, envio)["erro"] is None
    _rodar(e)
    r = _ver(ana, envio)
    assert r["estado"] == "concluido" and "macro" in r["resultado"]["avisos"][0]
    a = e.banco.um("SELECT ator_id, detalhe FROM auditoria WHERE acao = 'risco.aceitar' AND objeto_id = %s", (r["resultado"]["id"],))
    assert str(a["ator_id"]) == ana.id and a["detalhe"]["aceite"] == ACEITE
    assert a["detalhe"]["origem_sha256"] == hashlib.sha256(dados).hexdigest()


@pytest.mark.parametrize("quem, codigo", [("chave de API", "risco_exige_pessoa"), ("administração", "risco_proibido")])
def test_macro_que_ninguem_pode_aceitar_encerra_o_envio(app_partes, ana, e, nucleo, monkeypatch, quem, codigo):  # noqa: F811
    u, antes = ana, _objetos(e)
    if quem == "chave de API":
        u = TestClient(app_partes, headers=_chave(ana, "arquivos:escrever")[1])
    else:
        monkeypatch.setattr(e, "config", dataclasses.replace(e.config, permitir_macro_office=False))
    envio = _mandar_tudo(u, _xlsm(), nome="Cálculo.xlsm", tipo="office")
    _pedir(u, envio, aceite_riscos=ACEITE)
    _rodar(e)
    r = _ver(u, envio)
    assert (r["estado"], r["erro"]["codigo"]) == ("falhou", codigo) and nucleo.pedidos == [] and _objetos(e) == antes


def test_arquivo_recusado_encerra_o_envio_e_nada_fica(ana, e, nucleo):  # noqa: F811
    antes = _objetos(e)
    envio = _mandar_tudo(ana, os.urandom(3 * MB), nome="Falso.docx", tipo="office")
    _pedir(ana, envio)
    _rodar(e)
    r = _ver(ana, envio)
    assert (r["estado"], r["erro"]["codigo"]) == ("falhou", "formato_invalido") and "docx" in r["erro"]["mensagem"]
    assert _objetos(e) == antes and _documentos(e, ana) == 0


def test_documento_que_o_nucleo_nao_le_explica_o_que_fazer(ana, e, nucleo):  # noqa: F811
    nucleo.erros = [ErroNucleo("falha_nucleo", "O núcleo não concluiu.", 500)]
    envio = _mandar_tudo(ana, _docx(), nome="Quebrado.docx", tipo="office")
    _pedir(ana, envio)
    _rodar(e)
    r = _ver(ana, envio)
    assert (r["estado"], r["erro"]["codigo"]) == ("falhou", "conversao_falhou") and "salve de novo" in r["erro"]["mensagem"]


@pytest.mark.parametrize("texto", [
    "ZipBombException: Archive decompresses to more than the maximum allowed 524288000 bytes",
    '{"error":"Job failed: stirling.software.officeconvert.topdf.io.OfficeZip$Oversized: The document is too large: over 512 MB"}',
    '{"error":"Job failed: The document needs more memory to convert than is available"}'])
def test_documento_grande_demais_para_o_nucleo_nao_e_chamado_de_danificado(ana, e, nucleo, texto):  # noqa: F811
    """Os textos são os do núcleo: o limite de expansão dele, o tamanho e a memória da biblioteca que converte."""
    nucleo.erros = [ErroNucleo("falha_nucleo", "O núcleo não concluiu.", 500, texto)]
    envio = _mandar_tudo(ana, _docx(), nome="Grande.docx", tipo="office")
    _pedir(ana, envio)
    _rodar(e)
    r = _ver(ana, envio)
    assert (r["estado"], r["erro"]["codigo"]) == ("falhou", "documento_grande") and "danificado" not in r["erro"]["mensagem"]


def test_office_acima_do_teto_do_conversor_e_recusado_antes_do_envio(ana, e, nucleo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(capacidade, "OFFICE_MAX", 5)
    r = ana.post("/api/v1/envios", json={"nome": "Fotos.docx", "tipo": "office", "tamanho": 6 * MB})
    assert r.status_code == 413 and r.json()["erro"]["codigo"] == "arquivo_grande_para_operacao" and "até 5 MB" in r.json()["erro"]["mensagem"]
    assert ana.post("/api/v1/envios", json={"nome": "Fotos.docx", "tipo": "office", "tamanho": 5 * MB}).status_code == 201
    assert ana.post("/api/v1/envios", json={"nome": "Autos.pdf", "tamanho": 6 * MB}).status_code == 201


def test_nucleo_fora_do_ar_repete_sem_a_pessoa_mandar_de_novo(ana, e, nucleo):  # noqa: F811
    nucleo.erros = [ErroNucleo("nucleo_indisponivel", "Indisponível.")]
    envio = _mandar_tudo(ana, _docx(), nome="a.docx", tipo="office")
    _pedir(ana, envio)
    ex = e.executor()
    assert ex.executar_um() and _ver(ana, envio)["estado"] == "montando"
    with e.banco.conexao() as c:   # a pausa enquanto o núcleo sobe
        c.execute("UPDATE trabalhos SET esperar_ate = now() - interval '1 second' WHERE estado = 'pendente'")
    assert ex.executar_um() and _ver(ana, envio)["estado"] == "concluido" and len(nucleo.pedidos) == 2


def test_pacote_grande_so_com_imagens_nao_e_tomado_por_bomba(monkeypatch):
    monkeypatch.setattr(office, "MAX_EXPANDIDO", MB)
    dados = _docx(3)
    with pytest.raises(office.OfficeInvalido):
        office.validar("a.docx", dados, max_expandido=office.MAX_EXPANDIDO)
    assert office.validar("a.docx", dados, max_expandido=office.max_expandido(len(dados))).formato == "docx"
    bomba = sinteticos.acrescentar_zip(sinteticos.docx("a"), {"word/media/a.xml": b"\0" * (5 * MB)})
    with pytest.raises(office.OfficeInvalido):
        office.validar("a.docx", bomba, max_expandido=office.max_expandido(len(bomba)))


# ---------------------------------------------------------------------- imagens
def test_imagens_viram_um_pdf_so_na_ordem(ana, e, nucleo):  # noqa: F811
    fotos, antes = _fotos(), _objetos(e)
    envio = _mandar_tudo(ana, b"".join(fotos), **_de_imagens(fotos, pasta="/Digitalizados", ajuste="fitDocumentToImage", cores="greyscale"))
    _pedir(ana, envio)
    _rodar(e)
    r = _ver(ana, envio)
    assert r["estado"] == "concluido" and (r["resultado"]["nome"], r["resultado"]["pasta"]) == ("Digitalização.pdf", "/Digitalizados")
    [p] = nucleo.pedidos
    assert p.endpoint == "/api/v1/convert/img/pdf" and p.campos == {"fitOption": "fitDocumentToImage", "colorType": "greyscale", "autoRotate": "true"}
    assert [n for _, n, _, _ in p.anexos] == ["imagem-01.png", "imagem-02.png", "imagem-03.png"] and [d for _, _, d, _ in p.anexos] == fotos
    assert _objetos(e) == antes + 1
    a = e.banco.um("SELECT detalhe FROM auditoria WHERE acao = 'documento.converter_imagens' AND objeto_id = %s", (r["resultado"]["id"],))
    assert a["detalhe"]["imagens"] == 3 and "IMG_" not in str(a["detalhe"])


def test_imagem_falsa_no_meio_diz_qual_e(ana, e, nucleo):  # noqa: F811
    fotos = _fotos()
    fotos[1] = os.urandom(MB)
    envio = _mandar_tudo(ana, b"".join(fotos), **_de_imagens(fotos))
    _pedir(ana, envio)
    _rodar(e)
    r = _ver(ana, envio)
    assert (r["estado"], r["erro"]["codigo"]) == ("falhou", "formato_invalido") and r["erro"]["mensagem"].startswith("Imagem 2:") and nucleo.pedidos == []


@pytest.mark.parametrize("corpo", [
    {"tamanho": 999, "arquivos": [{"nome": "a.png", "tamanho": 100}]},
    {"tamanho": 100, "arquivos": []},
    {"tamanho": 51, "arquivos": [{"nome": "a.png", "tamanho": 1}] * 51},
    {"tamanho": 100, "arquivos": [{"nome": "a.png", "tamanho": 100}], "ajuste": "esticar"},
    {"tamanho": 100, "arquivos": [{"nome": "a.png", "tamanho": 100}], "documento_id": "00000000-0000-0000-0000-000000000000"},
], ids=["soma", "nenhuma", "demais", "ajuste", "versao"])
def test_descricao_das_imagens_e_conferida_ao_abrir(ana, corpo):  # noqa: F811
    r = ana.post("/api/v1/envios", json={"nome": "Imagens.pdf", "tipo": "imagens", **corpo})
    assert r.status_code == 422, r.text


# ---------------------------------------------------------------------- limites ditos antes de enviar
def test_conversao_que_nao_cabe_na_memoria_e_recusada_ao_abrir(ana, monkeypatch, e):  # noqa: F811
    monkeypatch.setattr(e, "config", dataclasses.replace(e.config, memoria_nucleo_mb=20, tmp_nucleo_mb=60))
    for tipo in ({"nome": "a.docx", "tipo": "office"}, {"nome": "a", "tipo": "imagens", "arquivos": [{"nome": "a.png", "tamanho": 9 * MB}]}):
        r = ana.post("/api/v1/envios", json={"tamanho": 9 * MB, **tipo})
        assert r.status_code == 413 and r.json()["erro"]["codigo"] == "arquivo_grande_para_operacao" and "MB" in r.json()["erro"]["mensagem"]


def test_texto_puro_continua_no_limite_de_um_pedido(ana):  # noqa: F811
    for nome in ("Rol.txt", "Parcelas.CSV"):
        r = ana.post("/api/v1/envios", json={"nome": nome, "tamanho": 3 * MB, "tipo": "office"})
        assert r.status_code == 413 and "2 MB" in r.json()["erro"]["mensagem"], r.text


def test_formato_que_a_plataforma_nao_converte_e_recusado_ao_abrir(ana):  # noqa: F811
    r = ana.post("/api/v1/envios", json={"nome": "Filme.mp4", "tamanho": 3 * MB, "tipo": "office"})
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "formato_invalido"


def test_conversoes_entram_na_conta_de_memoria(config):
    recomendado = dataclasses.replace(config, max_arquivo_mb=600, memoria_nucleo_mb=8192, tmp_nucleo_mb=3072, memoria_trabalhador_mb=4096)
    for op, maximo in (("converter_office", 500), ("converter_imagens", 600)):
        assert op in capacidade.GRANDES and capacidade.maximo_mb(recomendado, op) == maximo


# ---------------------------------------------------------------------- fila, desistência, limpeza e acesso
def test_trabalho_cancelado_na_atividade_encerra_o_envio(ana, e, nucleo):  # noqa: F811
    antes = _objetos(e)
    envio = _mandar_tudo(ana, _docx(), nome="a.docx", tipo="office")
    _pedir(ana, envio)
    assert ana.post(f"/api/v1/trabalhos/{_trabalho(e, envio)['id']}/cancelar", json={}).status_code == 200
    r = _ver(ana, envio)
    assert (r["estado"], r["erro"]["codigo"]) == ("falhou", "cancelado") and _objetos(e) == antes
    _rodar(e)
    assert nucleo.pedidos == [] and _documentos(e, ana) == 0


def test_desistir_do_envio_cancela_o_trabalho(ana, e, nucleo):  # noqa: F811
    antes = _objetos(e)
    envio = _mandar_tudo(ana, _docx(), nome="a.docx", tipo="office")
    _pedir(ana, envio)
    tid = _trabalho(e, envio)["id"]
    assert ana.delete(f"/api/v1/envios/{envio['id']}").status_code == 200
    assert e.banco.um("SELECT estado FROM trabalhos WHERE id = %s", (tid,))["estado"] == "cancelado"
    assert _objetos(e) == antes and ana.get(f"/api/v1/envios/{envio['id']}").status_code == 404


def test_desistir_com_a_conversao_em_curso_nao_grava_nada(ana, e, nucleo):  # noqa: F811
    antes = _objetos(e)
    envio = _mandar_tudo(ana, _docx(), nome="a.docx", tipo="office")
    _pedir(ana, envio)
    nucleo.ao_chamar = lambda: ana.delete(f"/api/v1/envios/{envio['id']}").raise_for_status()
    _rodar(e)
    assert len(nucleo.pedidos) == 1 and _objetos(e) == antes and _documentos(e, ana) == 0


def test_trabalho_que_se_esgotou_encerra_o_envio(ana, e, nucleo):  # noqa: F811
    antes = _objetos(e)
    envio = _mandar_tudo(ana, _docx(), nome="a.docx", tipo="office")
    _pedir(ana, envio)
    e.banco.executar("UPDATE trabalhos SET estado = 'executando', tentativas = max_tentativas, lease_ate = now() - interval '1 minute' WHERE id = %s",
                     (_trabalho(e, envio)["id"],))
    _rodar(e)
    r = _ver(ana, envio)
    assert (r["estado"], r["erro"]["codigo"]) == ("falhou", "tentativas_esgotadas") and _objetos(e) == antes


def test_envio_esperando_na_fila_nao_e_tomado_por_abandonado(ana, e, cfg, nucleo):  # noqa: F811
    envio = _mandar_tudo(ana, _docx(), nome="a.docx", tipo="office")
    _pedir(ana, envio)
    e.banco.executar("UPDATE envios SET atualizado_em = now() - interval '3 hours' WHERE id = %s", (envio["id"],))
    manutencao.executar(e.banco, e.arm, cfg)
    assert _ver(ana, envio)["estado"] == "montando"
    _rodar(e)
    assert _ver(ana, envio)["estado"] == "concluido"
    e.banco.executar("UPDATE envios SET atualizado_em = now() - interval '3 hours' WHERE id = %s", (envio["id"],))
    manutencao.executar(e.banco, e.arm, cfg)
    assert ana.get(f"/api/v1/envios/{envio['id']}").status_code == 404 and _documentos(e, ana) == 1


def test_concluir_duas_vezes_enfileira_uma(ana, e, nucleo):  # noqa: F811
    envio = _mandar_tudo(ana, _docx(), nome="a.docx", tipo="office")
    _pedir(ana, envio)
    _pedir(ana, envio)
    _rodar(e)
    assert len(nucleo.pedidos) == 1 and _documentos(e, ana) == 1
    r = ana.post(f"/api/v1/envios/{envio['id']}/concluir", json={})
    assert r.status_code == 200 and r.json()["estado"] == "concluido" and _documentos(e, ana) == 1


def test_sha256_do_arquivo_inteiro_tambem_vale_na_conversao(ana, e, nucleo):  # noqa: F811
    envio = _mandar_tudo(ana, _docx(), nome="a.docx", tipo="office")
    _pedir(ana, envio, sha256="0" * 64)
    _rodar(e)
    r = _ver(ana, envio)
    assert (r["estado"], r["erro"]["codigo"]) == ("falhou", "arquivo_corrompido") and nucleo.pedidos == []


@pytest.mark.parametrize("momento", ["na fila", "convertido"])
@pytest.mark.parametrize("encerrar", ["chave revogada", "conta desativada"])
def test_acesso_encerrado_antes_do_fim_nao_grava(app_partes, chefe, ana, e, nucleo, encerrar, momento):  # noqa: F811
    antes = _objetos(e)
    kid, h = _chave(ana, "arquivos:escrever")
    envio = _mandar_tudo(TestClient(app_partes, headers=h), _docx(), nome="a.docx", tipo="office")

    def acao():
        r = ana.delete(f"/api/v1/chaves-api/{kid}") if encerrar == "chave revogada" else chefe.patch(f"/api/v1/usuarios/{ana.id}", json={"ativo": False})
        assert r.status_code == 200, r.text

    _pedir(TestClient(app_partes, headers=h), envio)
    if momento == "na fila":
        acao()
    else:
        nucleo.ao_chamar = acao
    _rodar(e)
    assert _documentos(e, ana) == 0 and _objetos(e) == antes
    assert e.banco.um("SELECT estado, erro_codigo FROM envios WHERE id = %s", (envio["id"],)) == {"estado": "falhou", "erro_codigo": "acesso_revogado"}


def test_conversao_por_chave_fica_na_auditoria_com_a_chave(app_partes, ana, e, nucleo):  # noqa: F811
    kid, h = _chave(ana, "arquivos:escrever")
    api = TestClient(app_partes, headers=h)
    envio = _mandar_tudo(api, _docx(), nome="a.docx", tipo="office")
    _pedir(api, envio)
    _rodar(e)
    a = e.banco.um("SELECT canal, ator_tipo, detalhe FROM auditoria WHERE acao = 'documento.converter_office' AND objeto_id = %s",
                   (_ver(api, envio)["resultado"]["id"],))
    assert (a["canal"], a["ator_tipo"], a["detalhe"]["chave"]) == ("api", "chave_api", kid)


def test_pasta_monitorada_e_politica_de_entrada_valem_para_o_convertido(ana, chefe, e, nucleo):  # noqa: F811
    assert ana.post("/api/v1/automacoes", json={"nome": "Ao chegar", "pasta_monitorada": "/Entrada", "destino": "novo_documento",
                                                "passos": [{"operacao": "comprimir", "parametros": {}}]}).status_code == 201
    envio = _mandar_tudo(ana, _docx(), nome="a.docx", tipo="office", pasta="/Entrada")
    _pedir(ana, envio)
    try:
        assert chefe.c.put("/api/v1/politicas", json={"entrada_verificar_tarjas": True}, headers=chefe._h()).status_code == 200
        assert e.executor().executar_um()
    finally:
        chefe.c.put("/api/v1/politicas", json={"entrada_verificar_tarjas": False}, headers=chefe._h())
    r = _ver(ana, envio)["resultado"]
    assert r["automacao"]["estado"] == "enfileirada"
    filas = {t["operacao"] for t in ana.get("/api/v1/trabalhos").json()["trabalhos"]}
    assert "executar_automacao" in filas
    if e.config.pdfcraft_modo != "desligado":
        assert "verificar_tarjas" in filas


def test_envio_com_a_fila_da_pessoa_cheia_pode_ser_concluido_depois(ana, e, nucleo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(e, "config", dataclasses.replace(e.config, max_trabalhos_abertos=1))
    primeiro, segundo = (_mandar_tudo(ana, _docx(), nome=f"{n}.docx", tipo="office") for n in "ab")
    _pedir(ana, primeiro)
    r = ana.post(f"/api/v1/envios/{segundo['id']}/concluir", json={})
    assert r.status_code == 429 and r.json()["erro"]["codigo"] == "fila_cheia" and _ver(ana, segundo)["estado"] == "recebendo"
    _rodar(e)
    _pedir(ana, segundo)
    _rodar(e)
    assert _ver(ana, segundo)["estado"] == "concluido"


# ---------------------------------------------------------------------- celular
class DoCelular:
    """O celular: sem sessão e sem cookie, só com o token do QR Code. Mesma forma de `Usuario` para usar as funções daqui."""

    def __init__(self, app, token: str) -> None:
        self.c, self.base = TestClient(app), f"/api/v1/celular/{token}/envios"

    def _url(self, url: str) -> str:
        assert url.startswith("/api/v1/envios")
        return self.base + url.removeprefix("/api/v1/envios")

    def get(self, url, **k):
        return self.c.get(self._url(url), **k)

    def post(self, url, **k):
        return self.c.post(self._url(url), **k)

    def delete(self, url, **k):
        return self.c.delete(self._url(url), **k)


def _sessao(app, u, **corpo) -> tuple[dict, DoCelular]:  # noqa: F811
    r = u.post("/api/v1/envios-celular", json=corpo)
    assert r.status_code == 201, r.text
    return r.json(), DoCelular(app, r.json()["url"].rsplit("/m/", 1)[1])


def test_pdf_grande_do_celular_entra_em_partes(app_partes, ana, e, grande):  # noqa: F811
    s, cel = _sessao(app_partes, ana, pasta="/Do celular")
    info = cel.c.get(cel.base.removesuffix("/envios")).json()
    assert (info["max_mb"], info["max_arquivo_mb"]) == (2, 12)
    envio = _mandar_tudo(cel, grande, nome="Contrato assinado.pdf")
    r = cel.post(f"/api/v1/envios/{envio['id']}/concluir", json={})
    assert r.status_code == 200, r.text
    assert r.json()["resultado"] == {"nome": "Contrato assinado.pdf", "paginas": r.json()["resultado"]["paginas"], "fotos": 0}   # nada de ids da conta
    vista = ana.get(f"/api/v1/envios-celular/{s['id']}").json()
    assert vista["envios"] == 1 and vista["recebidos"][0]["nome"] == "Contrato assinado.pdf"
    d = ana.get(f"/api/v1/arquivos/{vista['recebidos'][0]['documento_id']}").json()
    assert d["pasta"] == "/Do celular" and d["versoes"][0]["sha256"] == hashlib.sha256(grande).hexdigest()
    a = e.banco.um("SELECT canal, ator_tipo, detalhe FROM auditoria WHERE acao = 'envio_celular.receber' AND objeto_id = %s", (d["id"],))
    assert (a["canal"], a["ator_tipo"], a["detalhe"]["envio"]) == ("celular", "usuario", s["id"])


def test_fotos_grandes_do_celular_viram_um_pdf(app_partes, ana, e, nucleo):  # noqa: F811
    s, cel = _sessao(app_partes, ana)
    fotos = _fotos()
    envio = _mandar_tudo(cel, b"".join(fotos), **_de_imagens(fotos, nome="Fotos do celular"))
    _pedir(cel, envio)
    _rodar(e)
    assert _ver(cel, envio)["resultado"] == {"nome": "Fotos do celular.pdf", "paginas": 2, "fotos": 3}
    assert nucleo.pedidos[0].campos["fitOption"] == "maintainAspectRatio"
    [r] = ana.get(f"/api/v1/envios-celular/{s['id']}").json()["recebidos"]
    assert r["imagens"] == 3 and _documentos(e, ana) == 1


def test_o_que_comecou_no_prazo_termina_depois_dele(app_partes, ana, e, grande):  # noqa: F811
    s, cel = _sessao(app_partes, ana)
    envio = _abrir(cel, grande)
    assert _parte(cel, envio, grande, 1).status_code == 200
    e.banco.executar("UPDATE envios_celular SET expira_em = now() - interval '1 minute' WHERE id = %s", (s["id"],))
    assert cel.post("/api/v1/envios", json={"nome": "b.pdf", "tamanho": len(grande)}).status_code == 404   # nada novo
    for n in range(2, envio["partes"] + 1):
        assert _parte(cel, envio, grande, n).status_code == 200
    assert cel.post(f"/api/v1/envios/{envio['id']}/concluir", json={}).json()["estado"] == "concluido"
    assert _documentos(e, ana) == 1


@pytest.mark.parametrize("quando", ["enviando", "na fila"])
@pytest.mark.parametrize("como", ["sessão encerrada", "conta desativada", "chave revogada"])
def test_encerrar_para_o_que_esta_a_caminho(app_partes, chefe, ana, e, nucleo, como, quando):  # noqa: F811
    antes, quem, kid = _objetos(e), ana, None
    if como == "chave revogada":
        kid, h = _chave(ana, "arquivos:escrever", "arquivos:ler")
        quem = TestClient(app_partes, headers=h)
    s, cel = _sessao(app_partes, quem)
    fotos = _fotos()
    dados = b"".join(fotos)
    envio = _mandar_tudo(cel, dados, **_de_imagens(fotos))
    if quando == "na fila":
        _pedir(cel, envio)
    r = {"sessão encerrada": lambda: ana.delete(f"/api/v1/envios-celular/{s['id']}"), "chave revogada": lambda: ana.delete(f"/api/v1/chaves-api/{kid}"),
         "conta desativada": lambda: chefe.patch(f"/api/v1/usuarios/{ana.id}", json={"ativo": False})}[como]()
    assert r.status_code == 200, r.text
    assert _parte(cel, envio, dados, 1).status_code == 404
    assert cel.get(f"/api/v1/envios/{envio['id']}").status_code == 404
    assert cel.post(f"/api/v1/envios/{envio['id']}/concluir", json={}).status_code == 404
    _rodar(e)
    assert _documentos(e, ana) == 0
    if quando == "na fila":
        assert _objetos(e) == antes   # o trabalho recusado solta as partes; o que não chegou a ser pedido sai na limpeza


def test_o_celular_so_alcanca_os_envios_da_propria_sessao(app_partes, ana, grande):  # noqa: F811
    (_, um), (_, outro) = _sessao(app_partes, ana), _sessao(app_partes, ana)
    do_computador, do_um = _abrir(ana, grande), _abrir(um, grande)
    for cel, envio in ((um, do_computador), (outro, do_um)):
        assert cel.get(f"/api/v1/envios/{envio['id']}").status_code == 404
        assert _parte(cel, envio, grande, 1).status_code == 404
        assert cel.post(f"/api/v1/envios/{envio['id']}/concluir", json={}).status_code == 404
        assert cel.delete(f"/api/v1/envios/{envio['id']}").status_code == 404
    assert um.delete(f"/api/v1/envios/{do_um['id']}").status_code == 200


def test_o_celular_nao_escolhe_pasta_versao_nem_office(app_partes, ana, grande):  # noqa: F811
    doc = ana.enviar("Peça.pdf", sinteticos.peticao()).json()
    _, cel = _sessao(app_partes, ana, pasta="/Do celular")
    for extra in ({"documento_id": doc["id"]}, {"pasta": "/Outra"}, {"tipo": "office", "nome": "a.docx"}):
        r = cel.post("/api/v1/envios", json={"nome": "a.pdf", "tamanho": len(grande), **extra})
        assert r.status_code == 422, r.text


def test_cota_da_sessao_conta_o_que_esta_a_caminho(app_partes, ana, e, grande):  # noqa: F811
    s, cel = _sessao(app_partes, ana)
    limite = 5 * 2 * MB + 12 * MB
    e.banco.executar("UPDATE envios_celular SET bytes = %s WHERE id = %s", (limite - len(grande) - 1000, s["id"]))
    _abrir(cel, grande)
    r = cel.post("/api/v1/envios", json={"nome": "b.pdf", "tamanho": len(grande)})
    assert r.status_code == 413 and r.json()["erro"]["codigo"] == "limite_envios"
    e.banco.executar("UPDATE envios_celular SET bytes = 0, envios = %s WHERE id = %s", (celular.MAX_ENVIOS - 1, s["id"]))
    r = cel.post("/api/v1/envios", json={"nome": "b.pdf", "tamanho": len(grande)})   # o último lugar é do que já está a caminho
    assert r.status_code == 429 and r.json()["erro"]["codigo"] == "limite_envios"


def test_arquivo_do_celular_dispara_a_pasta_monitorada_so_com_a_permissao(app_partes, ana, e, grande):  # noqa: F811
    assert ana.post("/api/v1/automacoes", json={"nome": "Ao chegar", "pasta_monitorada": "/Do celular", "destino": "novo_documento",
                                                "passos": [{"operacao": "comprimir", "parametros": {}}]}).status_code == 201
    sem = TestClient(app_partes, headers=_chave(ana, "arquivos:escrever", "arquivos:ler")[1])
    for quem, esperado in ((sem, 0), (ana, 1)):
        _, cel = _sessao(app_partes, quem)
        envio = _mandar_tudo(cel, grande)
        assert cel.post(f"/api/v1/envios/{envio['id']}/concluir", json={}).json()["estado"] == "concluido"
        assert e.banco.um("SELECT count(*) AS n FROM trabalhos WHERE solicitante_id::text = %s AND operacao = 'executar_automacao'", (ana.id,))["n"] == esperado
