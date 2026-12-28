"""Todas as operações do núcleo com arquivos de centenas de MB (ADR 83): o que cada uma aceita, e as sequências de passos."""

from __future__ import annotations

import dataclasses
import gc
import io
import re
import sys
import tracemalloc
import uuid
from types import SimpleNamespace

import pytest
from pypdf import PdfReader

from autospdf import blocos, capacidade, catalogo, ia, pdf_util, sinteticos, trabalhos
from autospdf.adaptadores import pdfcraft
from conftest import RAIZ
from test_z_memoria import _digitalizado

MB = 1024 * 1024


def _automacao(ana, *passos: tuple[str, dict]) -> str:
    r = ana.post("/api/v1/automacoes", json={"nome": "Sequência", "passos": [{"operacao": op, "parametros": p} for op, p in passos]})
    assert r.status_code == 201, r.text
    return r.json()["id"]


CARIMBO = ("carimbo_texto", {"texto": "Cópia", "paginas": "all", "posicao": "9", "tamanho": 14})


def _carimbo_nao_aceita(monkeypatch) -> None:
    original = capacidade.maximo_mb
    monkeypatch.setattr(capacidade, "maximo_mb", lambda config, op: 0.0001 if op == "carimbo_texto" else original(config, op))


def test_sequencia_que_nao_cabe_e_recusada_no_pedido(contas, monkeypatch):
    """O segundo passo não aceita um arquivo desse tamanho: a pessoa sabe ao pedir, e nada entra na fila."""
    ana = contas["ana"]
    aut = _automacao(ana, ("sanitizar", {}), CARIMBO)
    vid = ana.enviar("Autos.pdf", sinteticos.peticao()).json()["versao_atual"]["id"]
    antes = len(ana.get("/api/v1/trabalhos").json()["trabalhos"])
    _carimbo_nao_aceita(monkeypatch)
    r = ana.post("/api/v1/operacoes/executar_automacao", json={"entradas": [vid], "parametros": {"automacao": aut}})
    assert r.status_code == 413 and r.json()["erro"]["codigo"] == "arquivo_grande_para_operacao"
    assert r.json()["erro"]["mensagem"].startswith("Passo 2 (") and len(ana.get("/api/v1/trabalhos").json()["trabalhos"]) == antes


def test_proposta_da_ia_tambem_diz_os_passos_no_pedido(contas, estado):
    ana = contas["ana"]
    vid = ana.enviar("Autos.pdf", sinteticos.peticao()).json()["versao_atual"]["id"]
    with estado.banco.conexao() as c:
        uid = c.execute("SELECT id FROM usuarios WHERE email = 'ana@teste.local'").fetchone()["id"]
        pid = uuid.uuid4()
        chaveiro = estado.arm.chaveiro
        selado = ia.selar_passos(chaveiro, pid, [{"operacao": "sanitizar", "parametros": {}}, {"operacao": CARIMBO[0], "parametros": CARIMBO[1]}])
        c.execute("INSERT INTO ia_propostas (id, usuario_id, versao_id, passos_selado, expira_em) VALUES (%s, %s, %s, %s, now() + interval '1 hour')", (pid, uid, vid, selado))
        assert trabalhos.sequencia(c, chaveiro, uid, "executar_proposta_ia", {"proposta": str(pid)}) == ["sanitizar", "carimbo_texto"]
        assert trabalhos.sequencia(c, chaveiro, uuid.uuid4(), "executar_proposta_ia", {"proposta": str(pid)}) == []   # a de outra pessoa


def test_sequencia_confere_todos_os_passos_antes_de_comecar(contas, executor, monkeypatch):
    """A memória do servidor pode ter diminuído enquanto o trabalho esperava na fila."""
    ana, chamadas = contas["ana"], []
    aut = _automacao(ana, ("sanitizar", {}), CARIMBO)
    vid = ana.enviar("Autos.pdf", sinteticos.peticao()).json()["versao_atual"]["id"]
    t = ana.post("/api/v1/operacoes/executar_automacao", json={"entradas": [vid], "parametros": {"automacao": aut}}).json()
    _carimbo_nao_aceita(monkeypatch)
    monkeypatch.setattr(executor.stirling, "chamar", lambda *a, **k: chamadas.append(a))
    executor.executar_pendentes()
    t = ana.get(f"/api/v1/trabalhos/{t['id']}").json()
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "arquivo_grande_para_operacao"
    assert t["erro"]["mensagem"].startswith("Passo 2 (") and chamadas == []


def test_cada_passo_tem_o_prazo_do_tamanho_que_recebe(contas, executor, monkeypatch):
    ana, prazos, original = contas["ana"], [], executor.stirling.chamar
    aut = _automacao(ana, ("sanitizar", {}), CARIMBO)
    vid = ana.enviar("Autos.pdf", sinteticos.peticao()).json()["versao_atual"]["id"]
    com_prazo = capacidade.com_prazo
    monkeypatch.setattr(capacidade, "com_prazo", lambda op, tamanho: com_prazo(op, 300 * MB))
    monkeypatch.setattr(executor.stirling, "chamar", lambda endpoint, *a, **k: (prazos.append((endpoint, k.get("timeout_s"))), original(endpoint, *a, **k))[1])
    _, t = ana.operar("executar_automacao", [vid], executor, automacao=aut)
    assert t["estado"] == "concluido", t["erro"]
    esperados = {catalogo.OPERACOES[op].endpoint: 3 * catalogo.OPERACOES[op].timeout_s for op in ("sanitizar", "carimbo_texto")}
    assert {e: p for e, p in prazos if e in esperados} == pytest.approx(esperados, abs=15)   # menos o que o trabalho já gastou


def test_verificador_nao_recebe_mais_do_que_aguenta(executor, monkeypatch):
    """A tarja que vira imagem pode devolver um arquivo maior que o original: sem lugar, a verificação é inconclusiva e o serviço fica em pé."""
    recebidos = []

    def auditar(_, dados):
        recebidos.append(dados)
        return pdfcraft.ResultadoAuditoria("sem_indicios")

    monkeypatch.setattr(executor, "verificador", type("V", (), {"auditar": auditar})())
    monkeypatch.setattr(executor, "config", dataclasses.replace(executor.config, pdfcraft_modo="servico", memoria_verificador_mb=201))
    r = executor._auditar(bytes(MB))
    assert r.estado == "inconclusiva" and r.codigo == "arquivo_grande" and "MB" in r.motivo and recebidos == []
    assert executor._auditar(bytes(1000)).estado == "sem_indicios" and len(recebidos) == 1


def test_a_sequencia_nao_guarda_o_original_depois_do_primeiro_passo(contas, executor, monkeypatch):
    """Um arquivo a mais na memória durante todos os passos: a conta de cada operação deixaria de valer dentro de uma automação."""
    ana, vivos, original = contas["ana"], [], executor._passo
    aut = _automacao(ana, ("girar", {"angulo": 90}), ("girar", {"angulo": 90}))
    pdf = _digitalizado()
    vid = ana.enviar("Autos.pdf", pdf).json()["versao_atual"]["id"]

    def passo(op, versao, dados, params):
        gc.collect()
        vivos.append(tracemalloc.get_traced_memory()[0])
        return original(op, versao, dados, params)

    monkeypatch.setattr(executor, "_passo", passo)
    tracemalloc.start()
    try:
        _, t = ana.operar("executar_automacao", [vid], executor, automacao=aut)
    finally:
        tracemalloc.stop()
    assert t["estado"] == "concluido", t["erro"]
    assert vivos[1] - vivos[0] < 0.5 * len(pdf)


def test_blocos_ja_usados_saem_da_memoria(executor, monkeypatch):
    """Um bloco é pequeno demais para mandar recolher, mas o documento não: sem isso, eles se somam até o Python resolver passar."""
    pdf = _digitalizado()
    monkeypatch.setattr(pdf_util, "RECOLHER", len(pdf) * 3 // 4)
    monkeypatch.setattr(executor, "_avancar", lambda *_: None)
    vivos = []

    def chamar(bloco, _paginas):
        vivos.append(tracemalloc.get_traced_memory()[0])
        return bloco

    gc.collect()
    gc.disable()   # o que o Python faria sozinho depende de quantos objetos passaram antes
    tracemalloc.start()
    try:
        executor._em_blocos(catalogo.OPERACOES["tarjar_texto"], pdf, 1, chamar, lambda maximo: blocos.NoLugar(pdf, maximo))
    finally:
        tracemalloc.stop()
        gc.enable()
    um = len(pdf) / 4
    assert len(vivos) == 4 and vivos[3] - vivos[1] < 1.5 * 2 * um   # só o resultado cresce, um bloco por vez


# Pico do trabalhador, em MB, com 100 MB de PDF digitalizado (no Windows, que ao crescer um bloco guarda as duas cópias: em Linux é menos).
# Os do carimbo de texto e do QR são o da imagem, que segue o mesmo caminho na página girada ou recortada; na comum são 305.
MEDIDAS = {
    "metadados": 303, "recortar": 410, "numerar_paginas": 307, "marca_dagua": 304, "carimbo_texto": 409, "carimbo_qr": 409, "adicionar_imagem": 409, "marca_dagua_imagem": 410,
    "assinatura_visual": 408, "proteger_senha": 293, "remover_senha": 307, "sanitizar": 307, "achatar": 295, "reparar": 284, "editar_marcadores": 301,
    "organizar_paginas": 410, "remover_margens": 516, "redimensionar_paginas": 497, "varias_por_folha": 509, "livreto": 508, "poster": 607,
    "endireitar_paginas": 301, "dividir_capitulos": 426, "dividir_secoes": 500, "dividir_qr": 507, "preencher_formulario": 308, "criar_campos": 512,
    "desbloquear_formulario": 306, "exportar_formulario": 202, "adicionar_anexos": 511, "renomear_anexo": 545, "excluir_anexos": 546, "extrair_anexos": 212,
    "remover_imagens": 205, "informacoes_pdf": 203, "verificar_pdfa": 204, "javascript_pdf": 203, "incorporar_fontes": 408, "remover_assinatura_digital": 301,
    "renomear_pelo_titulo": 292, "gravar_comentarios": 306, "comparar": 307, "pdf_para_texto": 203, "pdf_para_markdown": 202, "pdf_para_word": 284,
    "pdf_para_epub": 212, "pdf_para_powerpoint": 208, "pdf_para_excel": 202, "pdf_para_csv": 202, "converter_pdfa": 301, "remover_em_branco": 400, "cores": 308,
    "tarjar_regioes": 412, "tarjar_texto": 534, "informacao_oculta": 100, "verificar_acessibilidade": 101, "recuperar_revisao": 197, "remover_informacao_oculta": 200, "remover_anotacoes": 200,
    "corrigir_acessibilidade": 199, "cabecalho_rodape": 201, "bates_varios": 209, "executar_javascript": 199,
    "verificar_prompts_citacoes": 100, "ajustar_imagem": 471,
    "comprimir": 499}   # até um tamanho, com preto e branco, num arquivo em que cada tentativa reduz pouco. Por qualidade, 302


def _recomendado(config, **extra):
    """Os valores de docs/instalacao.md para PDFs de até 600 MB."""
    base = dict(max_upload_mb=95, max_arquivo_mb=600, max_entradas_mb=300, memoria_nucleo_mb=8192, tmp_nucleo_mb=3072, memoria_trabalhador_mb=4096,
                memoria_verificador_mb=4096, tmp_verificador_mb=2048, pdfcraft_modo="servico")
    return dataclasses.replace(config, **{**base, **extra})


# O que não chega a 600 MB com a memória recomendada, e quanto aceita.
MENORES = {"poster": 540, "sobrepor": 550, "pdf_para_html": 510, "pdf_para_xml": 510, "converter_office": 500}
PORTFOLIO = {"criar_portfolio", "achatar_portfolio"}   # têm um máximo próprio, por arquivo


def test_todas_as_operacoes_chegam_a_600_mb_com_a_memoria_recomendada(config):
    c, falta = _recomendado(config), {}
    for op in catalogo.OPERACOES:
        maximo = capacidade.maximo_mb(c, op)
        if op in MENORES:
            assert MENORES[op] <= maximo < 600, (op, maximo)
        elif op not in PORTFOLIO and maximo != 600:
            falta[op] = maximo
    assert falta == {}


@pytest.mark.parametrize("op, pico_mb", MEDIDAS.items())
def test_conta_do_trabalhador_tem_folga_de_15_por_cento(config, op, pico_mb):
    assert capacidade.memoria_mb(_recomendado(config, memoria_nucleo_mb=0, tmp_nucleo_mb=0, memoria_verificador_mb=0, memoria_trabalhador_mb=300 + int(1.14 * pico_mb)),
                                 catalogo.OPERACOES[op]) < 100


@pytest.mark.parametrize("op, no_minimo, no_maximo", [("informacao_oculta", 550, 600), ("recuperar_revisao", 550, 600), ("remover_informacao_oculta", 200, 230),
                                                      ("cabecalho_rodape", 200, 230), ("bates_varios", 200, 230), ("executar_javascript", 190, 220)])
def test_o_que_o_pdfcraft_faz_no_documento_inteiro_depende_da_memoria_do_verificador(config, op, no_minimo, no_maximo):
    """Com o padrão de uma instalação nova. Medido em Linux com 99 MB, num serviço de 800 MB: 144 a 235 MB para ler, 415 a 624 para gravar."""
    c = _recomendado(config, memoria_verificador_mb=1800 if no_minimo > 500 else 1536, tmp_verificador_mb=1024)
    assert no_minimo <= capacidade.maximo_mb(c, op) <= no_maximo
    assert capacidade.maximo_mb(_recomendado(config, memoria_verificador_mb=800, tmp_verificador_mb=330), op) >= 95
    assert capacidade.maximo_mb(_recomendado(config, tmp_verificador_mb=128), op) < 130   # o arquivo e o resultado ficam no /tmp
    sem_servico = _recomendado(config, pdfcraft_modo="processo", memoria_verificador_mb=0, tmp_verificador_mb=0)
    assert capacidade.maximo_mb(sem_servico, op) < 600   # o processo roda dentro do trabalhador, e soma na memória dele


def test_unir_um_arquivo_grande_com_um_pequeno(contas, executor, monkeypatch):
    """O resultado passa do limite de um pedido vezes o número de arquivos: com 95 MB, 200 MB mais um anexo falhavam."""
    ana = contas["ana"]
    grande, pequeno = _digitalizado(), sinteticos.peticao()
    assert len(grande) > 2.2 * MB
    vids = [ana.enviar(n, d).json()["versao_atual"]["id"] for n, d in (("Autos.pdf", grande), ("Anexo.pdf", pequeno))]
    t = ana.post("/api/v1/operacoes/unir", json={"entradas": vids, "parametros": {}}).json()
    monkeypatch.setattr(executor, "config", dataclasses.replace(executor.config, max_upload_mb=1, max_arquivo_mb=60))
    executor.executar_pendentes()
    t = ana.get(f"/api/v1/trabalhos/{t['id']}").json()
    assert t["estado"] == "concluido", t["erro"]


def test_o_verificador_de_arquivo_grande_passa_por_todas_as_operacoes():
    """Operação nova: entra em scripts/verificar_arquivo_grande.py, ou na lista das que ele não consegue preparar."""
    sys.path.insert(0, str(RAIZ / "scripts"))
    import verificar_arquivo_grande as roteiro

    assert set(catalogo.OPERACOES) == set(roteiro.OPERACOES) | roteiro.FORA | set(roteiro.CONVERSOES)
    for op, parametros in roteiro.OPERACOES.items():
        catalogo.validar_parametros(catalogo.OPERACOES[op], parametros)
        assert catalogo.OPERACOES[op].entradas_max >= (2 if op in roteiro.COM_OUTRO else 1)


def test_cada_operacao_do_verificador_tem_o_que_fazer(contas, executor, monkeypatch):
    """O PDF do ensaio em miniatura passa por todas, com o laço de verdade. Estar na lista não basta: “Remover comentários” recebia um PDF sem comentário."""
    sys.path.insert(0, str(RAIZ / "scripts"))
    import verificar_arquivo_grande as roteiro

    ana, feitas = contas["ana"], []
    folha = b"<</Type/XObject/Subtype/Image/Width 1/Height 1/BitsPerComponent 8/ColorSpace/DeviceGray/Length 1>>stream\n\xf0\nendstream"
    paginas = roteiro.escrever_pdf(arquivo := io.BytesIO(), [folha], 2 * MB, 28)
    assert paginas >= 30                                               # a “Organizar páginas” do ensaio pede 30
    grande, outro = [ana.enviar(n, d).json()["versao_atual"]["id"] for n, d in (("Autos.pdf", arquivo.getvalue()), ("Folhas.pdf", sinteticos.peticao()))]
    esperar = roteiro.esperar
    monkeypatch.setattr(roteiro, "esperar", lambda *a: (executor.executar_pendentes(), esperar(*a))[1])
    monkeypatch.setattr(roteiro.time, "sleep", lambda _s: None)
    monkeypatch.setattr(roteiro, "etapa", lambda nome, ok, **det: feitas.append((nome.split()[0].rstrip(":"), ok, det)))
    monkeypatch.setitem(roteiro.OPERACOES, "dividir_tamanho", {"criterio": "tamanho", "valor": 1})
    demoradas = {"ocr", "efeito_digitalizacao", "tarjar_regioes", "separar_fotos"}   # desenham as páginas: sempre têm o que fazer
    roteiro.rodar(SimpleNamespace(c=ana), [op for op in roteiro.OPERACOES if op not in demoradas], grande, outro, paginas, 2, None, 60)
    faltou = {op: det for op, ok, det in feitas if not ok and (det.get("erro") or {}).get("codigo") != "funcao_desativada"}   # falta o Ghostscript aqui
    assert faltou == {} and {op for op, _ok, _det in feitas} == set(roteiro.OPERACOES) - demoradas


def test_o_pdf_do_verificador_tem_metadados_para_remover():
    """Sem eles, “Remover informação oculta” não tinha o que fazer e o ensaio contava como falha."""
    sys.path.insert(0, str(RAIZ / "scripts"))
    import verificar_arquivo_grande as roteiro

    ponto = b"<</Type/XObject/Subtype/Image/Width 1/Height 1/BitsPerComponent 8/ColorSpace/DeviceGray/Length 1>>stream\n\x80\nendstream"
    paginas = roteiro.escrever_pdf(arquivo := io.BytesIO(), [ponto], 300_000, 32)
    leitor = PdfReader(arquivo, strict=True)
    assert len(leitor.pages) == paginas > 1 and leitor.metadata.author


def test_a_conta_do_nucleo_cobre_o_que_o_ensaio_de_600_mb_usou(config):
    """O sistema matou o núcleo de 6 GB com 589 MB: 1.181 MB do programa fora do teto do Java, e o /tmp ainda ia crescer até 4 vezes o arquivo."""
    medido, fora_do_java = 589, 1181
    for memoria in (6144, 8192):
        aceita = capacidade.maximo_mb(_recomendado(config, memoria_nucleo_mb=memoria), "dividir")
        cabe = memoria / 2 + fora_do_java + 4 * medido <= memoria
        assert (aceita >= medido) == cabe, (memoria, aceita)


def test_o_pdfcraft_tem_um_teto_proprio(config):
    """Acima dele o programa nem abre o arquivo, por mais memória que haja."""
    c = _recomendado(config, max_arquivo_mb=9000, memoria_trabalhador_mb=99_000, memoria_verificador_mb=99_000, tmp_verificador_mb=99_000)
    for op in ("informacao_oculta", "remover_informacao_oculta", "recuperar_revisao", "bates_varios", "executar_javascript", "verificar_tarjas"):
        assert capacidade.maximo_mb(c, op) == pdfcraft.MAX_ARQUIVO_MB, op


def test_a_imagem_compila_o_pdfcraft_com_o_teto_da_plataforma():
    """O original recusa acima de 512 MiB. O ajuste é o mesmo na imagem e na compilação sem Docker."""
    ajuste = (RAIZ / "plataforma" / "ajustar-pdfcraft.sh").read_text("utf-8")
    assert f"= {pdfcraft.MAX_ARQUIVO_MB} * 1024 * 1024;" in ajuste
    for arquivo in ("apps/pdfcraft-cli/src/commands.rs", "crates/automation/src/paths.rs", "crates/automation/src/bates.rs"):
        assert arquivo in ajuste and "= 512 * 1024 * 1024;" in (RAIZ / "upstream" / "pdfcraft" / arquivo).read_text("utf-8"), arquivo
    assert "!plataforma/ajustar-pdfcraft.sh" in (RAIZ / "plataforma" / "Dockerfile.dockerignore").read_text("utf-8")
    assert re.search(r"ajustar-pdfcraft\.sh.*cargo build", (RAIZ / "plataforma" / "Dockerfile").read_text("utf-8"), re.S)
    assert "ajustar-pdfcraft.sh" in (RAIZ / "docs" / "instalacao.md").read_text("utf-8")


def test_o_conversor_do_office_tem_um_teto_proprio(config):
    """A biblioteca do núcleo recusa acima de 512 MiB, por mais memória que haja, e o núcleo regrava o pacote antes: os 12 MB são a folga."""
    c, op = _recomendado(config, memoria_nucleo_mb=99_000, tmp_nucleo_mb=99_000), catalogo.OPERACOES["converter_office"]
    maximo = capacidade.maximo_mb(c, op.id)
    assert maximo == capacidade.OFFICE_MAX == 500
    texto = capacidade.mensagem(op, 598 << 20, maximo)
    assert "500 MB" in texto and "598 MB" in texto and "imagens" in texto and "memória" not in texto
    pouca = _recomendado(config, memoria_nucleo_mb=3072)   # aqui quem limita é a memória, e a mensagem diz isso
    assert "memória" in capacidade.mensagem(op, 598 << 20, capacidade.maximo_mb(pouca, op.id))


def test_o_verificador_repete_a_conversao_no_tamanho_que_cabe(monkeypatch):
    """A recusa sozinha não prova que o tamanho aceito funciona. E uma recusa abaixo do limite anunciado não vira repetição sem fim."""
    sys.path.insert(0, str(RAIZ / "scripts"))
    import verificar_arquivo_grande as roteiro

    pedidos, etapas = [], []

    def recusar(caminho, json):
        pedidos.append(json["tamanho"] >> 20)
        return SimpleNamespace(status_code=413, json=lambda: {"erro": {"mensagem": "“Office” aceita até 500 MB, e o pedido tem mais."}})

    monkeypatch.setattr(roteiro, "documento_do_word", lambda f, tamanho: f.seek(tamanho))
    monkeypatch.setattr(roteiro, "etapa", lambda nome, ok, **d: etapas.append((nome, ok)))
    roteiro.converter(SimpleNamespace(c=SimpleNamespace(post=recusar)), "converter_office", 600, None, 60)
    assert pedidos == [600, 498] and [ok for _, ok in etapas] == [True, False]


@pytest.mark.parametrize("texto", ["e.pdf: the file is larger than 2048 MiB", "e.pdf: input exceeds 2048 MiB", "combined Bates input exceeds the 2048 MiB safety limit"])
def test_o_teto_do_pdfcraft_tem_mensagem_propria(texto):
    f = pdfcraft._falha_do_roteiro(texto)
    assert f.codigo == "arquivo_grande" and "grande" in f.mensagem and "MiB" not in f.mensagem


def test_o_verificador_acusa_tarja_que_ninguem_verificou():
    """Com 589 MB o PdfCraft não abria o arquivo: a operação terminava “concluída”, com o resultado “inconclusiva”, e o ensaio contava como certa."""
    sys.path.insert(0, str(RAIZ / "scripts"))
    import verificar_arquivo_grande as roteiro

    assert roteiro.sem_verificar({"versao_id": "v", "estado": "inconclusiva", "codigo": "falha_tecnica"}) == ["falha_tecnica"]
    assert roteiro.sem_verificar({"saidas": [], "verificacoes": [{"estado": "sem_indicios"}, {"estado": "inconclusiva", "codigo": "arquivo_grande"}]}) == ["arquivo_grande"]
    assert roteiro.sem_verificar({"estado": "indicios"}) == [] == roteiro.sem_verificar({})


def test_o_verificador_nao_diz_zero_mortes_quando_o_conteiner_reiniciou():
    """O contador do kernel é do contêiner: reiniciar zera, e o ensaio que derrubou o núcleo mostrou “mortes por memória: 0”."""
    sys.path.insert(0, str(RAIZ / "scripts"))
    import verificar_carga as carga

    antes = {"nucleo": {"partida": "a", "reinicios": 0, "mortes_por_memoria": 0}, "plataforma": {"partida": "a", "reinicios": 0, "mortes_por_memoria": 0}}
    assert carga.conferir_conteineres(antes, antes) == (True, antes)
    certo, estado = carga.conferir_conteineres(antes, {**antes, "nucleo": {"partida": "b", "reinicios": 1, "mortes_por_memoria": 0}})
    assert not certo and estado["plataforma"] == antes["plataforma"] and "reiniciou" in estado["nucleo"]["mortes_por_memoria"]
    assert not carga.conferir_conteineres(antes, {**antes, "nucleo": {**antes["nucleo"], "mortes_por_memoria": 2}})[0]


def test_dividir_por_capitulos_pede_mais_do_nucleo(config):
    """Com 100 MB, o Java passou do teto dele em 374 MB e o /tmp chegou a 437: o núcleo de 1,4 GB caiu numa de duas vezes."""
    c = _recomendado(config, memoria_nucleo_mb=1400, tmp_nucleo_mb=440)
    assert capacidade.maximo_mb(c, "dividir_capitulos") < 80 < 99 < capacidade.maximo_mb(c, "dividir")


def test_unir_com_indice_reserva_o_que_o_indice_gasta(config):
    """Com o núcleo folgado, duas uniões de 200 MB com índice ao mesmo tempo passariam dos 2 GB do trabalhador."""
    c, unir = _recomendado(config, memoria_trabalhador_mb=2048, memoria_nucleo_mb=16384, tmp_nucleo_mb=8192), catalogo.OPERACOES["unir"]
    assert capacidade.parte_da_memoria(c, unir, 200 * MB) < 0.5 < capacidade.parte_da_memoria(c, unir, 200 * MB, indice=True) <= 1


@pytest.mark.parametrize("op", ["pdf_para_imagens", "pdf_para_cbz", "extrair_imagens", "separar_fotos", "efeito_digitalizacao"])
def test_quem_exporta_imagens_reserva_lugar_para_elas(config, op):
    """100 MB de PDF viraram 398 MB de imagens: dois desses ao mesmo tempo não cabem em 2 GB, mesmo pequenos no pedido."""
    c = _recomendado(config, memoria_trabalhador_mb=2048)
    assert capacidade.parte_da_memoria(c, catalogo.OPERACOES[op], 100 * MB) > 0.7
    assert capacidade.parte_da_memoria(c, catalogo.OPERACOES[op], 10 * MB) < 0.2
