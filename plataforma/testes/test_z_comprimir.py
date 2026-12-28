"""Comprimir (PDF-02, ADR 93): por qualidade ou até um tamanho, tons de cinza, preto e branco, abertura rápida, e a verdade sobre o que não deu."""

from __future__ import annotations

import gc
import io
import json
import os
import random
import secrets
import subprocess
import sys
import time
import tracemalloc
import zlib
from pathlib import Path

import httpx
import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, NumberObject, StreamObject

from autospdf import capacidade, catalogo, compressao, sinteticos
from autospdf.adaptadores.pdfcraft import FalhaExecucao, PdfCraft
from autospdf.catalogo import ParametroInvalido, validar_parametros
from autospdf.verificador import ClienteVerificador, empacotar
from conftest import PDFCRAFT, QPDF, RAIZ, TRACO
from tela_simulada import executar

OP = catalogo.OPERACOES["comprimir"]
CINZA = {"imagens": 1, "convertidas": 1, "ja_eram": 0, "mantidas": {"formato": 0, "grande": 0, "danificada": 0}, "bytes_antes": 1, "bytes_depois": 1}


def parametros(**p) -> dict:
    return validar_parametros(OP, p)


# ------------------------------------------------------------------ o que a pessoa pode pedir
def test_o_pedido_de_sempre_continua_valendo():
    """Automações salvas e quem usa a API mandam só o nível e o cinza."""
    assert parametros() == {"metodo": "qualidade", "nivel": 5, "escala_cinza": False, "preto_branco": False, "web": False,
                            "destino": "nova_versao", "confirmar_alteracao_assinado": False}
    p = parametros(nivel=7, escala_cinza=True)
    assert (p["nivel"], p["escala_cinza"]) == (7, True)


def test_tamanho_pede_o_valor_e_dispensa_o_nivel():
    p = parametros(metodo="tamanho", tamanho=1.5, nivel=9)
    assert "nivel" not in p and compressao.limite(p) == 1_500_000   # 1 MB = 1.000.000: cabe também para quem faz a conta mais rígida
    assert compressao.limite(parametros(metodo="tamanho", tamanho=300, unidade="KB")) == 300_000 and compressao.limite(parametros()) is None
    with pytest.raises(ParametroInvalido, match="Informe “Tamanho máximo”"):
        parametros(metodo="tamanho")
    with pytest.raises(ParametroInvalido, match="a partir de 10 KB"):
        parametros(metodo="tamanho", tamanho=5, unidade="KB")


def test_a_regua_diz_o_que_cada_trecho_faz():
    p = {x["nome"]: x for x in OP.esquema()["parametros"]}
    for nome in ("nivel", "detalhe"):
        faixas = p[nome]["faixas"]
        assert [n for f in faixas for n in range(f["de"], f["ate"] + 1)] == list(range(p[nome]["minimo"], p[nome]["maximo"] + 1))
    assert set(range(p["detalhe"]["minimo"], p["detalhe"]["maximo"] + 1)) == set(compressao.LIMIAR)


def test_so_mostra_o_que_o_servidor_tem():
    nomes = lambda *tem: {x["nome"] for x in OP.esquema(lambda r: r in tem)["parametros"]}   # noqa: E731
    assert {"preto_branco", "detalhe", "web"} & nomes() == set()
    assert {"preto_branco", "detalhe", "web"} & nomes("traco") == {"preto_branco", "detalhe"} and "web" in nomes("qpdf")


# ------------------------------------------------------------------ a busca do tamanho
@pytest.mark.parametrize("limite, nivel", [(1000, 3), (800, 3), (799, 4), (650, 4), (600, 5), (500, 5), (499, 6), (310, 7), (200, 8), (100, 9)])
def test_escolhe_o_nivel_mais_leve_que_cabe(limite, nivel):
    pesos = {3: 800, 4: 650, 5: 500, 6: 400, 7: 300, 8: 200, 9: 100}
    pedidos: list[int] = []
    pdf, escolhido = compressao.buscar(limite, lambda n: (pedidos.append(n), bytes(pesos[n]))[1])
    assert (escolhido, len(pdf)) == (nivel, pesos[nivel]) and len(pedidos) <= 3


def test_sem_caber_fica_o_menor_que_deu():
    """Nem sempre o nível mais forte é o menor: vale o que ficou menor."""
    pesos = {6: 400, 8: 210, 9: 230}
    pdf, nivel = compressao.buscar(100, lambda n: bytes(pesos[n]))
    assert (nivel, len(pdf)) == (8, 210)


# ------------------------------------------------------------------ a ordem das peças, com motores de mentira
class Motores:
    """Núcleo, preto e branco e qpdf que só mudam o tamanho e contam o que receberam."""

    def __init__(self, pesos=None, traco=None, contas=CINZA, sem_perda=None, extra_web=30, falta=()):
        self.pesos, self.traco_, self.contas, self.sem_perda, self.extra_web, self.falta, self.ordem = pesos, traco, contas, sem_perda, extra_web, falta, []

    def nucleo(self, pdf, nivel):
        self.ordem.append(f"nucleo {nivel} com {len(pdf)}")
        return pdf if self.pesos is None else bytes(min(len(pdf), self.pesos[nivel] if isinstance(self.pesos, dict) else self.pesos))

    def traco(self, pdf, limiar):
        self.ordem.append(f"traco {limiar}")
        return (bytes(self.traco_), self.contas) if self.traco_ else (pdf, self.contas)

    def qpdf(self, pdf, *, web):
        self.ordem.append(("web" if web else "sem perda") + f" com {len(pdf)}")
        if web in self.falta:
            raise compressao.SemRecurso("O motivo.")
        return bytes(len(pdf) + self.extra_web) if web else bytes(self.sem_perda or len(pdf) + 5)

    def rodar(self, quantos, **p):
        return compressao.comprimir(bytes(quantos), parametros(**p), nucleo=self.nucleo, traco=self.traco, qpdf=self.qpdf)


def test_por_qualidade_o_nucleo_recebe_o_nivel_pedido():
    m = Motores(pesos=250_000)
    r = m.rodar(1_000_000, nivel=8)
    assert m.ordem == ["nucleo 8 com 1000000"] and len(r.pdf) == 250_000
    assert r.resumo == "De 976,6 KB para 244,1 KB (75% menor)." and r.mudou and (r.avisos, r.observacoes) == ([], [])


def test_preto_e_branco_vem_antes_do_nucleo_e_a_abertura_rapida_no_fim():
    m = Motores(pesos=80_000, traco=100_000)
    r = m.rodar(1_000_000, preto_branco=True, detalhe=5, web=True)
    assert m.ordem == ["traco 80", "nucleo 5 com 100000", "web com 80000"] and len(r.pdf) == 80_030
    assert any("1 imagem passou para preto e branco" in x for x in r.observacoes)


def test_tamanho_conta_com_o_que_a_abertura_rapida_acrescenta():
    """Sem isso, o arquivo de 500.000 bytes sairia com 500.030."""
    m = Motores(pesos={3: 800_000, 4: 650_000, 5: 500_000, 6: 400_000, 7: 300_000, 8: 200_000, 9: 100_000})
    r = m.rodar(1_000_000, metodo="tamanho", tamanho=500, unidade="KB", web=True)
    assert len(r.pdf) == 400_030 and "nível 6" in r.resumo and "Cabe em 500 KB" in r.resumo and r.avisos == []


def test_a_abertura_rapida_so_entra_no_que_vai_ficar():
    """Uma vez por tentativa eram três gravações do arquivo inteiro, e uma cópia a mais na memória. E a última tentativa conta com ela."""
    m = Motores(pesos={3: 800_000, 4: 650_000, 5: 500_000, 6: 400_000, 7: 300_000, 8: 200_000, 9: 100_000})
    m.rodar(1_000_000, metodo="tamanho", tamanho=700, unidade="KB", web=True)
    assert [x for x in m.ordem if x.startswith("web")] == ["web com 650000"]
    m = Motores(pesos={6: 700_000, 8: 600_000, 9: 550_000})
    r = m.rodar(1_000_000, metodo="tamanho", tamanho=100, unidade="KB", web=True)
    assert m.ordem[-1] == "web com 550000" and len(r.pdf) == 550_030 and "Não coube em 100 KB" in r.avisos[0]


@pytest.mark.parametrize("pedido", [{}, {"web": True}, {"preto_branco": True}, {"preto_branco": True, "web": True},
                                    *({"metodo": "tamanho", "tamanho": t, "preto_branco": True, "web": w} for t in (1, 9.95) for w in (True, False))])
def test_quantas_copias_do_arquivo_ficam_na_memoria(pedido):
    """O pior caso: nada reduz. Além do arquivo e da versão em preto e branco, só duas: a melhor até ali e a que está chegando."""
    m, dados = Motores(contas=CINZA), bytes(10_000_000)
    m.traco = lambda pdf, limiar: (bytes(len(pdf)), CINZA)
    m.nucleo = lambda pdf, nivel: bytes(9_945_000 + 1000 * nivel)
    gc.collect()
    tracemalloc.start()
    try:
        compressao.comprimir(dados, parametros(**pedido), nucleo=m.nucleo, traco=m.traco, qpdf=m.qpdf)
        assert tracemalloc.get_traced_memory()[1] < 3.2 * len(dados)
    finally:
        tracemalloc.stop()


def test_o_que_ja_cabe_nao_e_tocado():
    m = Motores(pesos=10_000)
    r = m.rodar(900_000, metodo="tamanho", tamanho=1)
    assert m.ordem == [] and not r.mudou and "já cabe em 1 MB" in r.resumo and "Nada foi alterado" in r.resumo


def test_se_o_preto_e_branco_ja_fez_caber_o_nucleo_nao_perde_mais_qualidade():
    m = Motores(pesos=10_000, traco=60_000)
    r = m.rodar(900_000, metodo="tamanho", tamanho=0.1, preto_branco=True)
    assert m.ordem == ["traco 50"] and len(r.pdf) == 60_000 and "De 878,9 KB para 58,6 KB" in r.resumo


def test_meta_nao_alcancada_e_dita_com_o_menor_tamanho_e_a_saida():
    m = Motores(pesos={6: 700_000, 8: 600_000, 9: 550_000})
    r = m.rodar(1_000_000, metodo="tamanho", tamanho=100, unidade="KB")
    assert len(r.pdf) == 550_000 and r.mudou
    assert len(r.avisos) == 1 and "Não coube em 100 KB" in r.avisos[0] and "537,1 KB" in r.avisos[0] and "Dividir por tamanho" in r.avisos[0]


def test_sem_ganho_do_nucleo_tenta_sem_perda():
    """O núcleo devolve o mesmo arquivo quando não consegue melhorar; o qpdf ainda reduz os que ele não sabe abrir (de 100% para 25% numa amostra)."""
    m = Motores(sem_perda=250_000)
    r = m.rodar(1_000_000)
    assert m.ordem == ["nucleo 5 com 1000000", "sem perda com 1000000"] and len(r.pdf) == 250_000 and r.mudou


@pytest.mark.parametrize("nivel, dica", [(3, True), (5, False)])
def test_sem_ganho_nenhum_diz_que_nada_mudou(nivel, dica):
    r = Motores().rodar(1_000_000, nivel=nivel)
    assert not r.mudou and len(r.pdf) == 1_000_000 and "já está compacto" in r.resumo and "Nada foi alterado" in r.resumo
    assert ("de 4 a 9" in r.resumo) == dica   # quem escolheu não mexer nas imagens fica sabendo que há como


def test_ganho_menor_que_um_por_cento_nao_vale_uma_versao():
    """Regravar sempre muda alguns bytes. Quem pede para caber num tamanho, porém, pode precisar só deles."""
    r = Motores(pesos=995_000, sem_perda=994_000).rodar(1_000_000)
    assert not r.mudou and "já está compacto" in r.resumo
    r = Motores(pesos=995_000, sem_perda=994_000).rodar(1_000_000, metodo="tamanho", tamanho=994, unidade="KB")
    assert r.mudou and len(r.pdf) == 994_000 and "menos de 1% menor" in r.resumo and r.avisos == []


def test_sem_ganho_mas_com_abertura_rapida_o_arquivo_muda():
    r = Motores().rodar(1_000_000, web=True)
    assert r.mudou and len(r.pdf) == 1_000_030 and "já está compacto" in r.resumo and "abrir mais rápido" in r.resumo


def test_arquivo_que_ja_abre_rapido_nao_ganha_versao_por_isso():
    pdf = b"%PDF-1.7\n1 0 obj\n<</Linearized 1/L 0000100000>>\nendobj\n".ljust(100_000, b" ")
    m = Motores()
    r = compressao.comprimir(pdf, parametros(web=True), nucleo=m.nucleo, traco=m.traco, qpdf=m.qpdf)
    assert not r.mudou and "já abre rápido" in r.resumo
    assert not compressao.abre_rapido(pdf + b"revisao")   # gravado depois por cima: o começo diz que sim, o tamanho desmente


def test_cinza_que_aumenta_o_arquivo_e_dito():
    m = Motores()
    m.nucleo = lambda pdf, nivel: bytes(len(pdf) + 200_000)
    r = m.rodar(1_000_000, escala_cinza=True)
    assert r.mudou and "tons de cinza" in r.resumo and "1,1 MB" in r.resumo and "menor" not in r.resumo


@pytest.mark.parametrize("contas, onde, texto", [
    ({"imagens": 0, "convertidas": 0}, "avisos", "não tem imagens"),
    ({"imagens": 2, "convertidas": 0, "ja_eram": 2}, "observacoes", "2 imagens já estavam em preto e branco"),
    ({"imagens": 3, "convertidas": 1, "mantidas": {"formato": 1, "grande": 1, "danificada": 0}}, "avisos", "2 imagens ficaram como estavam")])
def test_o_que_o_preto_e_branco_nao_pegou_e_contado(contas, onde, texto):
    r = Motores(pesos=500_000, contas={**CINZA, **contas}).rodar(1_000_000, preto_branco=True)
    assert any(texto in x for x in getattr(r, onde)), (r.avisos, r.observacoes)


def test_abertura_rapida_que_nao_deu_vira_aviso_e_nao_perde_a_compressao():
    r = Motores(pesos=300_000, falta=(True,)).rodar(1_000_000, web=True)
    assert len(r.pdf) == 300_000 and r.mudou and r.avisos == ["O arquivo não foi preparado para abrir mais rápido. O motivo."]
    assert Motores(falta=(False,)).rodar(1_000_000).avisos == []   # a segunda tentativa é nossa: a pessoa não pediu


@pytest.mark.parametrize("antes, depois, texto", [(1000, 1, "99% menor"), (100_000, 99_900, "menos de 1% menor"), (200, 100, "50% menor")])
def test_porcentagem_sem_exagero(antes, depois, texto):
    assert texto in compressao.reducao(antes, depois)


def test_tamanho_escrito_igual_ao_da_tela():
    valores = [0, 999, 1023, 1024, 1536, 10_240, 1_048_575, 1_048_576, 1_572_864, 2_500_000, 1_610_612_736, 262_144, 1_310_720]
    executar(r"""
      const { tamanho } = await import(new URL("partes.js", web));
      assert.deepEqual(JSON.parse(process.argv[2]).map(tamanho), JSON.parse(process.argv[3]));
    """, valores, [compressao.tamanho(v) for v in valores])


# ------------------------------------------------------------------ os programas no serviço isolado
def _programa(pasta: Path, nome: str, codigo: str) -> str:
    """Um programa de mentira que recebe os argumentos do de verdade e anota quais foram."""
    roteiro = pasta / f"{nome}.py"
    roteiro.write_text("import json, sys\nfrom pathlib import Path\nargs = sys.argv[1:]\n"
                       f"Path({str(pasta / (nome + '.txt'))!r}).write_text(json.dumps(args), encoding='utf-8')\n" + codigo, encoding="utf-8")
    if sys.platform == "win32":
        alvo = pasta / f"{nome}.cmd"
        alvo.write_text(f'@"{sys._base_executable}" "{roteiro}" %*\n', encoding="utf-8")
    else:
        alvo = pasta / nome
        alvo.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{roteiro}" "$@"\n', encoding="utf-8")
        alvo.chmod(0o755)
    return str(alvo)


COPIA = "Path('saida.pdf').write_bytes(Path('entrada.pdf').read_bytes() + b'\\n%depois')\n"
RESPOSTA = "print(json.dumps({'imagens': 2, 'convertidas': 1, 'ja_eram': 1, 'mantidas': {'formato': 0, 'grande': 0, 'danificada': 0}, 'bytes_antes': 9, 'bytes_depois': 8}))\n"


@pytest.fixture()
def pc(tmp_path):
    ferramentas = tmp_path / "ferramentas"
    ferramentas.mkdir()
    return PdfCraft("pdfcraft-cli", tmp_path / "tarefas", qpdf=_programa(ferramentas, "qpdf", COPIA), traco=_programa(ferramentas, "traco", COPIA + RESPOSTA))


def _argumentos(pc, nome: str) -> list[str]:
    return json.loads(Path(getattr(pc, nome)).with_suffix(".txt").read_text("utf-8"))


def test_programas_opcionais(tmp_path, pc):
    assert pc.tem("qpdf") and pc.tem("traco") and not pc.tem("outro")
    vazio = PdfCraft("pdfcraft-cli", tmp_path / "t2", qpdf="/nao/existe")
    assert not vazio.tem("qpdf") and not vazio.tem("traco")


def test_preto_e_branco_no_programa(pc):
    novo, contas = pc.preto_e_branco(sinteticos.anexo(), 65)
    assert novo.endswith(b"%depois") and contas["convertidas"] == 1 and "--limiar" in (a := _argumentos(pc, "traco")) and a[a.index("--limiar") + 1] == "65"
    assert not pc.ultimo_dir_tarefa.exists()


def test_regravar_no_qpdf(pc):
    assert pc.regravar(sinteticos.anexo(), web=True).endswith(b"%depois") and "--linearize" in _argumentos(pc, "qpdf")
    pc.regravar(sinteticos.anexo(), web=False)
    assert "--linearize" not in (a := _argumentos(pc, "qpdf")) and "--recompress-flate" in a


@pytest.mark.parametrize("codigo, aceita", [(0, True), (3, True), (2, False), (1, False)])
def test_qpdf_com_ressalvas_e_sucesso(tmp_path, codigo, aceita):
    """3 é “gravou, com avisos”: PDF que o próprio leitor consertou."""
    p = PdfCraft("x", tmp_path / "t", qpdf=_programa(tmp_path, "qpdf", COPIA + f"sys.exit({codigo})\n"))
    if aceita:
        assert p.regravar(sinteticos.anexo(), web=True)
    else:
        with pytest.raises(FalhaExecucao):
            p.regravar(sinteticos.anexo(), web=True)


@pytest.mark.parametrize("linha, codigo", [("cifrado: tem senha", "arquivo_cifrado"), ("ilegivel: x", "arquivo_ilegivel"), ("limite: x", "arquivo_grande"),
    ("C:/segredo/x.rs:10", "falha_tecnica")])
def test_falha_do_preto_e_branco_vira_mensagem_nossa(tmp_path, linha, codigo):
    p = PdfCraft("x", tmp_path / "t", traco=_programa(tmp_path, "traco", f"sys.stderr.write({linha!r})\nsys.exit(1)\n"))
    with pytest.raises(FalhaExecucao) as e:
        p.preto_e_branco(sinteticos.anexo(), 50)
    assert e.value.codigo == codigo and "segredo" not in e.value.mensagem


@pytest.mark.parametrize("resposta", ["", "[]", "{}", RESPOSTA.replace("'convertidas': 1", "'convertidas': -1"), RESPOSTA.replace("'convertidas': 1", "'convertidas': '1'"),
                                      RESPOSTA.replace("'formato': 0, ", "")])
def test_resposta_do_programa_fora_do_formato(tmp_path, resposta):
    corpo = resposta if resposta.startswith("print") else f"print({resposta!r})\n"
    p = PdfCraft("x", tmp_path / "t", traco=_programa(tmp_path, "traco", COPIA + corpo))
    with pytest.raises(FalhaExecucao) as e:
        p.preto_e_branco(sinteticos.anexo(), 50)
    assert e.value.codigo == "falha_tecnica"


def test_convertido_sem_arquivo_e_falha(tmp_path):
    p = PdfCraft("x", tmp_path / "t", traco=_programa(tmp_path, "traco", RESPOSTA))
    with pytest.raises(FalhaExecucao):
        p.preto_e_branco(sinteticos.anexo(), 50)
    nada = PdfCraft("x", tmp_path / "t3", traco=_programa(tmp_path, "nada", RESPOSTA.replace("'imagens': 2, 'convertidas': 1", "'imagens': 1, 'convertidas': 0")))
    pdf = sinteticos.anexo()
    assert nada.preto_e_branco(pdf, 50)[0] == pdf   # nada convertido: o programa não grava, e vale o que já havia


@pytest.fixture()
def servico(tmp_path, pc):
    from test_verificador_http import _porta_livre

    token, porta, tmp = secrets.token_urlsafe(32), _porta_livre(), tmp_path / "servico"
    env = {**os.environ, "AUTOSPDF_VERIFICADOR_TOKEN": token, "AUTOSPDF_PDFCRAFT_CLI": PDFCRAFT, "AUTOSPDF_DIR_TEMP": str(tmp), "AUTOSPDF_QPDF": pc.qpdf,
           "AUTOSPDF_TRACO": pc.traco, "AUTOSPDF_MAX_UPLOAD_MB": "2", "AUTOSPDF_MAX_ARQUIVO_MB": "6", "AUTOSPDF_VERIFICADOR_HOST": "127.0.0.1", "PYTHONPATH": str(RAIZ / "plataforma")}
    with open(tmp_path / "registros.txt", "wb") as registros:
        proc = subprocess.Popen([sys.executable, "-m", "autospdf", "verificador", "--porta", str(porta)], env=env, stdout=subprocess.DEVNULL, stderr=registros)
        cli = ClienteVerificador(f"http://127.0.0.1:{porta}", token, timeout_s=30)
        for _ in range(150):
            if cli.saude():
                break
            time.sleep(0.1)
        yield cli, tmp
        proc.terminate()
        proc.wait(timeout=10)


def test_os_dois_programas_pelo_servico(servico):
    cli, tmp = servico
    assert cli.tem("qpdf") and cli.tem("traco") and not cli.tem("outro")
    grande = sinteticos.anexo() + b"\n%" + b"x" * (4 * 1024 * 1024)   # acima de um pedido comum: os dois trabalham no documento inteiro
    novo, contas = cli.preto_e_branco(grande, 50)
    assert novo.endswith(b"%depois") and contas["ja_eram"] == 1
    assert cli.regravar(grande, web=True).endswith(b"%depois") and list(tmp.iterdir()) == []
    for rota, cab in (("/preto-branco", {"limiar": 101}), ("/preto-branco", {"limiar": "50"}), ("/preto-branco", {"limiar": 50, "saida": "/etc/x"}),
                      ("/regravar", {"web": 1}), ("/regravar", {}), ("/regravar", {"web": True, "args": []})):
        r = httpx.post(cli.url + rota, content=empacotar(cab, [sinteticos.anexo()]), headers={"X-Verificador-Token": cli.token}, timeout=20)
        assert r.status_code == 400, (rota, cab)


def test_o_que_o_servico_tem_fica_guardado(monkeypatch):
    chamadas = []

    def saude(url, timeout):
        chamadas.append(url)
        if len(chamadas) == 1:
            raise httpx.ConnectError("fora")
        return httpx.Response(200, json={"estado": "ok", "recursos": ["qpdf"]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", saude)
    cli = ClienteVerificador("http://verificador.test", "x" * 30)
    assert not cli.tem("qpdf") and not cli.tem("qpdf") and len(chamadas) == 1   # fora do ar: não pergunta de novo a cada tela
    cli._recursos = (cli._recursos[0] - 60, cli._recursos[1])
    assert cli.tem("qpdf") and cli.tem("qpdf") and not cli.tem("traco") and len(chamadas) == 2


# ------------------------------------------------------------------ na plataforma
def _com_motores(monkeypatch, executor, m: Motores, tem: bool = False) -> None:
    """Um núcleo de mentira, sem o conversor e o qpdf; o resto do caminho é o de verdade."""
    pdf = sinteticos.anexo()
    monkeypatch.setattr(executor.pdfcraft, "tem", lambda recurso: tem)

    def nucleo(endpoint, arquivos, campos, **k):
        nivel = int(dict(campos)["optimizeLevel"])
        m.ordem.append((nivel, dict(campos)["grayscale"], [n for n, _ in campos].count("optimizeLevel")))
        novo = arquivos[0][1] if m.pesos is None else pdf + b"\n%" + b"x" * (m.pesos[nivel] - len(pdf) - 2)
        return type("R", (), {"conteudo": novo})()

    monkeypatch.setattr(executor.stirling, "chamar", nucleo)


def _enviar(ana, nome: str, tamanho: int) -> dict:
    pdf = sinteticos.anexo()
    return ana.enviar(nome, pdf + b"\n%" + b"x" * (tamanho - len(pdf) - 2)).json()


def test_tamanho_pedido_na_plataforma(contas, executor, monkeypatch):
    ana, m = contas["ana"], Motores(pesos={3: 800_000, 4: 650_000, 5: 500_000, 6: 400_000, 7: 300_000, 8: 200_000, 9: 100_000})
    d = _enviar(ana, "Autos para o tribunal.pdf", 1_000_000)
    _com_motores(monkeypatch, executor, m)
    _, t = ana.operar("comprimir", [d["versao_atual"]["id"]], executor, metodo="tamanho", tamanho=0.5)
    assert t["estado"] == "concluido", t
    assert [x[0] for x in m.ordem] == [6, 4, 5] and all(vezes == 1 for *_, vezes in m.ordem)
    c, (s,) = t["resultado"]["conferencia"], t["resultado"]["saidas"]
    assert c["estado"] == "conferida" and "Cabe em 0,5 MB" in c["resumo"] and s["tamanho"] == 500_000 and s["numero"] == 2


@pytest.mark.parametrize("destino", ["nova_versao", "novo_documento"])
def test_sem_reducao_nao_grava_nada(contas, executor, monkeypatch, destino):
    """Antes saía uma versão igual, com “concluído”: a pessoa achava que tinha comprimido."""
    ana = contas["ana"]
    d = _enviar(ana, f"Já compacto {destino}.pdf", 200_000)
    quantos = lambda: len(ana.get("/api/v1/arquivos").json()["arquivos"])   # noqa: E731
    antes = quantos()
    _com_motores(monkeypatch, executor, Motores())
    _, t = ana.operar("comprimir", [d["versao_atual"]["id"]], executor, destino=destino)
    assert t["estado"] == "concluido" and t["resultado"]["saidas"] == [] and t["resultado"]["conferencia"]["estado"] == "sem_mudanca"
    assert "Nada foi alterado" in t["resultado"]["conferencia"]["resumo"]
    assert len(ana.get(f"/api/v1/arquivos/{d['id']}").json()["versoes"]) == 1 and quantos() == antes


def test_na_automacao_o_passo_que_nao_mudou_passa_o_arquivo_adiante(contas, executor, monkeypatch):
    ana = contas["ana"]
    d = _enviar(ana, "Em sequência compacta.pdf", 200_000)
    so = ana.post("/api/v1/automacoes", json={"nome": "Só comprimir de novo", "passos": [{"operacao": "comprimir", "parametros": {}}]}).json()["id"]
    com = ana.post("/api/v1/automacoes", json={"nome": "Comprimir e organizar", "passos": [{"operacao": "comprimir", "parametros": {}},
                                                                                       {"operacao": "metadados", "parametros": {"titulo": "Autos"}}]}).json()["id"]
    original = executor.stirling.chamar
    _com_motores(monkeypatch, executor, Motores())
    comprimir = executor.stirling.chamar
    monkeypatch.setattr(executor.stirling, "chamar", lambda e, *a, **k: (comprimir if "compress" in e else original)(e, *a, **k))
    _, t = ana.operar("executar_automacao", [d["versao_atual"]["id"]], executor, automacao=so, destino="nova_versao")
    assert t["estado"] == "concluido" and t["resultado"]["saidas"] == []   # a nova versão seria igual à atual
    assert "Nada foi alterado" in t["resultado"]["conferencia"]["passos"][0]["resumo"]
    _, t = ana.operar("executar_automacao", [d["versao_atual"]["id"]], executor, automacao=so, destino="novo_documento")
    assert len(t["resultado"]["saidas"]) == 1   # quem pediu um arquivo novo (pasta de saída) recebe o arquivo
    _, t = ana.operar("executar_automacao", [d["versao_atual"]["id"]], executor, automacao=com, destino="nova_versao")
    assert t["estado"] == "concluido" and len(t["resultado"]["saidas"]) == 1


def test_recurso_que_falta_e_dito(contas, executor, monkeypatch):
    ana = contas["ana"]
    d = _enviar(ana, "Sem os programas.pdf", 1_000_000)
    _com_motores(monkeypatch, executor, Motores(pesos=dict.fromkeys(range(1, 10), 400_000)))
    _, t = ana.operar("comprimir", [d["versao_atual"]["id"]], executor, web=True)
    assert t["estado"] == "concluido" and "não está instalado neste servidor" in t["resultado"]["conferencia"]["avisos"][0]
    _, t = ana.operar("comprimir", [d["versao_atual"]["id"]], executor, preto_branco=True)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "recurso_ausente" and "preto e branco" in t["erro"]["mensagem"]


def test_arquivo_grande_para_os_programas(contas, executor, monkeypatch):
    """A abertura rápida é um acréscimo, e fica de fora com aviso; o preto e branco é o pedido, e a recusa diz quanto cabe."""
    ana = contas["ana"]
    d = _enviar(ana, "Grande para os programas.pdf", 1_000_000)
    monkeypatch.setattr(capacidade, "programa_mb", lambda config, recurso: 0.3)
    _com_motores(monkeypatch, executor, Motores(pesos=dict.fromkeys(range(1, 10), 500_000)), tem=True)
    _, t = ana.operar("comprimir", [d["versao_atual"]["id"]], executor, web=True)
    assert t["estado"] == "concluido" and "grande demais" in t["resultado"]["conferencia"]["avisos"][0]
    _, t = ana.operar("comprimir", [d["versao_atual"]["id"]], executor, preto_branco=True)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "arquivo_grande_para_operacao"


def test_paginas_a_menos_descartam_o_resultado(contas, executor, monkeypatch):
    ana = contas["ana"]
    d = ana.enviar("Três folhas.pdf", sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 760, f"Folha {i}", 24) for i in (1, 2, 3)], "x") + b"\n%" + b"x" * 90_000).json()
    uma = sinteticos.anexo()
    monkeypatch.setattr(executor.stirling, "chamar", lambda *a, **k: type("R", (), {"conteudo": uma})())
    _, t = ana.operar("comprimir", [d["versao_atual"]["id"]], executor)
    assert t["estado"] == "falhou" and t["erro"]["codigo"] == "conferencia_divergente"


def test_a_tela_recebe_so_as_opcoes_que_valem_aqui(contas, estado, monkeypatch):
    ana = contas["ana"]

    def nomes():
        (op,) = [o for o in ana.get("/api/v1/operacoes").json()["operacoes"] if o["id"] == "comprimir"]
        return {p["nome"] for p in op["parametros"]}

    monkeypatch.setattr(estado.pdfcraft, "tem", lambda r: False)
    assert {"web", "preto_branco"} & nomes() == set()
    monkeypatch.setattr(estado.pdfcraft, "tem", lambda r: True)
    assert {"web", "preto_branco"} <= nomes()


# ------------------------------------------------------------------ com o núcleo e os programas de verdade
def _imagens(pdf: bytes) -> list[tuple[int, int]]:
    """(bits por ponto, largura) de cada imagem."""
    saida = []
    for p in PdfReader(io.BytesIO(pdf)).pages:
        for x in (p["/Resources"].get("/XObject") or {}).values():
            o = x.get_object()
            if o["/Subtype"] == "/Image":
                saida.append((int(o["/BitsPerComponent"]), int(o["/Width"])))
    return saida


@pytest.fixture(scope="module")
def folha_digital() -> bytes:
    """Uma folha A4 a 200 pontos por polegada, em tons de cinza: linhas de tinta escura num papel com o ruído do digitalizador."""
    largura, altura, acaso = 1654, 2339, random.Random(7)
    papel, tinta = (bytes(base + (b & 15) for b in range(256)) for base in (232, 24))
    linhas = [bytearray(acaso.randbytes(largura).translate(papel)) for _ in range(altura)]
    for topo in range(200, altura - 200, 44):   # linhas de “texto”: hastes de 3 pontos, a espaços irregulares
        hastes = [x for x in range(180, largura - 180, 9) if acaso.random() < 0.7]
        for y in range(topo, topo + 22):
            for x in hastes:
                linhas[y][x:x + 3] = acaso.randbytes(3).translate(tinta)
    pontos = zlib.compress(b"".join(linhas), 6)
    w = PdfWriter()
    pagina = w.add_blank_page(595, 842)
    imagem = StreamObject()
    imagem._data = pontos
    imagem.update({NameObject(k): v for k, v in {"/Type": NameObject("/XObject"), "/Subtype": NameObject("/Image"), "/Width": NumberObject(largura),
                   "/Height": NumberObject(altura), "/BitsPerComponent": NumberObject(8), "/ColorSpace": NameObject("/DeviceGray"), "/Filter": NameObject("/FlateDecode")}.items()})
    desenho = StreamObject()
    desenho.set_data(b"q 595 0 0 842 0 0 cm /Im1 Do Q")
    pagina[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/Im1"): w._add_object(imagem)})})
    pagina[NameObject("/Contents")] = w._add_object(desenho)
    w.write(b := io.BytesIO())
    return b.getvalue()


def _operar(ana, executor, nome, pdf, **p):
    d = ana.enviar(nome, pdf).json()
    _, t = ana.operar("comprimir", [d["versao_atual"]["id"]], executor, **p)
    assert t["estado"] == "concluido", t
    s = t["resultado"]["saidas"]
    return t["resultado"]["conferencia"], ana.get(f"/api/v1/versoes/{s[0]['versao_id']}/conteudo").content if s else None


def test_real_ate_um_tamanho(contas, executor, folha_digital):
    """O núcleo sozinho exagera: pedindo 560 KB de 5,6 MB, devolveu 34 KB em 72 pontos por polegada. A busca fica com o nível mais leve que cabe."""
    ana, pdf = contas["ana"], folha_digital
    alvo = len(pdf) // 2
    c, novo = _operar(ana, executor, "Real por tamanho.pdf", pdf, metodo="tamanho", tamanho=alvo / 1000, unidade="KB")
    assert novo is not None and len(novo) <= alvo and "Cabe em" in c["resumo"], c
    largura = _imagens(pdf)[0][1]
    c9, forte = _operar(ana, executor, "Real nível 9.pdf", pdf, nivel=9)
    assert _imagens(novo)[0][1] >= _imagens(forte)[0][1] and _imagens(novo)[0][1] <= largura


@pytest.mark.skipif(not TRACO, reason="autospdf-traco não compilado nesta máquina")
def test_real_preto_e_branco(contas, executor, folha_digital):
    c, novo = _operar(contas["ana"], executor, "Real preto e branco.pdf", folha_digital, preto_branco=True)
    assert [b for b, _ in _imagens(novo)] == [1] and len(novo) < len(folha_digital) and "preto e branco" in c["observacoes"][0], c


@pytest.mark.skipif(not TRACO, reason="autospdf-traco não compilado nesta máquina")
def test_real_preto_e_branco_de_um_pdf_que_so_tem_senha_de_permissoes(contas, executor, folha_digital, monkeypatch):
    """O conversor recusa arquivo com senha, e a outra forma de comprimir aceitava este mesmo PDF, que abre sem pedir nada."""
    def proteger(pdf: bytes) -> bytes:
        w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
        w.encrypt("", "dona-9", algorithm="AES-256")
        w.write(b := io.BytesIO())
        return b.getvalue()

    ana = contas["ana"]
    c, novo = _operar(ana, executor, "Com restrições.pdf", proteger(folha_digital), preto_branco=True)
    assert [b for b, _ in _imagens(novo)] == [1] and not PdfReader(io.BytesIO(novo)).is_encrypted
    assert any("saiu sem elas" in o for o in c["observacoes"]), c
    assert c["estado"] == "conferida"   # o número de páginas é comparado também no arquivo com senha de permissões
    monkeypatch.setattr(compressao, "comprimir", lambda pdf, params, **k: compressao.Resultado(pdf, "Não diminuiu.", False))
    c, novo = _operar(ana, executor, "Sem o que reduzir.pdf", proteger(folha_digital), preto_branco=True)
    assert novo is None and c["observacoes"] == [], c   # nada foi gravado: não há o que avisar


@pytest.mark.skipif(not QPDF, reason="qpdf não instalado nesta máquina (AUTOSPDF_TESTE_QPDF)")
def test_real_abertura_rapida(contas, executor, folha_digital):
    c, novo = _operar(contas["ana"], executor, "Real abertura rápida.pdf", folha_digital, web=True)
    assert compressao.abre_rapido(novo) and c.get("avisos", []) == [], c
    assert len(PdfReader(io.BytesIO(novo)).pages) == len(PdfReader(io.BytesIO(folha_digital)).pages)
    c, de_novo = _operar(contas["ana"], executor, "Já abre rápido.pdf", novo, web=True, nivel=3)
    assert de_novo is None and "já abre rápido" in c["resumo"], c
