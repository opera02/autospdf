"""Correções da auditoria de segurança que ligam os leitores com limite à API e à fila (ADR 66)."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from autospdf import catalogo, certificados, ferramentas_pdf, sinteticos, trabalhos
from test_z_auditoria_acesso import _conta, _doc
from test_z_auditoria_operacoes import _p12

WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"


def _importar(u, senha="segredo", dados=None):
    return u.post("/api/v1/certificados", files={"arquivo": ("c.p12", dados or _p12(), "application/x-pkcs12")},
                  data={"senha": senha, "apelido": "teste"})


def _sem_conexao_presa(estado, monkeypatch):
    """Troca a leitura do PKCS#12 por uma que confere quantas conexões do banco estão em uso enquanto ela roda."""
    original, presas = certificados.ler_pkcs12, []
    uso, conexao = [0], estado.banco.conexao

    @contextmanager
    def contada(*a, **k):
        with conexao(*a, **k) as c:
            uso[0] += 1
            try:
                yield c
            finally:
                uso[0] -= 1

    def ler(dados, senha):
        presas.append(uso[0])
        return original(dados, senha)

    monkeypatch.setattr(estado.banco, "conexao", contada)
    monkeypatch.setattr(certificados, "ler_pkcs12", ler)
    return presas


def test_leitura_do_certificado_nao_prende_conexao_do_banco(app, admin, estado, monkeypatch):
    u = _conta(app, admin, "cert")
    v = _doc(u)["versao_atual"]["id"]
    presas = _sem_conexao_presa(estado, monkeypatch)
    r = _importar(u)
    assert r.status_code == 201, r.text
    pedido = {"entradas": [v], "parametros": {"certificado": r.json()["id"], "senha_certificado": "segredo"}}
    r = u.post("/api/v1/operacoes/assinar_certificado", json=pedido)
    assert r.status_code == 202, r.text
    u.post(f"/api/v1/trabalhos/{r.json()['id']}/cancelar")
    assert presas == [0, 0]


def test_senhas_erradas_do_certificado_continuam_contadas(app, admin, estado, monkeypatch):
    """A tentativa é contada antes da leitura: pedidos simultâneos não ganham tentativas extras."""
    u = _conta(app, admin, "contagem")
    v = _doc(u)["versao_atual"]["id"]
    cid = _importar(u).json()["id"]

    def assinar(senha):
        r = u.post("/api/v1/operacoes/assinar_certificado",
                   json={"entradas": [v], "parametros": {"certificado": cid, "senha_certificado": senha}})
        if r.status_code == 202:
            u.post(f"/api/v1/trabalhos/{r.json()['id']}/cancelar")
        return r.status_code, (r.json().get("erro") or {}).get("codigo")

    def falhas():
        return estado.banco.um("SELECT falhas_senha AS n, bloqueado_ate AS b FROM certificados WHERE id = %s", (cid,))

    assert assinar("errada")[1] == "senha_certificado_incorreta" and falhas()["n"] == 1
    assert assinar("segredo")[0] == 202 and falhas()["n"] == 0
    original = certificados.ler_pkcs12

    def cai(dados, senha):
        raise certificados.ErroCertificado("leitura_indisponivel", "Tente de novo.", 503)

    monkeypatch.setattr(certificados, "ler_pkcs12", cai)
    assert assinar("segredo") == (503, "leitura_indisponivel") and falhas()["n"] == 0   # a falha é do servidor, não da senha
    vistas = []
    monkeypatch.setattr(certificados, "ler_pkcs12", lambda d, s: vistas.append(falhas()["n"]) or original(d, s))
    for _ in range(certificados.MAX_FALHAS):
        assert assinar("errada")[1] == "senha_certificado_incorreta"
    assert vistas[:2] == [1, 2] and falhas()["b"] is not None
    assert assinar("segredo") == (429, "certificado_bloqueado")


def test_texto_para_a_ia_usa_os_limites_de_consulta(app, estado, admin, monkeypatch):
    fonte = (WEB.parent / "app.py").read_text(encoding="utf-8")
    corpo = fonte[fonte.index("def _texto_ia("):][:1200]
    assert "**ferramentas_pdf.LIMITES_CONSULTA" in corpo and "leituras_texto" in corpo
    assert estado.leituras_texto._initial_value <= 2


def test_termo_longo_de_tarja_e_recusado_e_nao_ignorado():
    """O núcleo descarta calado o termo com mais de 4.096 caracteres: a pessoa acharia que ele foi tarjado."""
    op = catalogo.OPERACOES["tarjar_texto"]
    with pytest.raises(catalogo.ParametroInvalido) as e:
        catalogo.validar_parametros(op, {"termos": "Maria\n" + "x" * 4097})
    assert "linha 2" in str(e.value) and "xxx" not in str(e.value)
    assert catalogo.validar_parametros(op, {"termos": "Maria\n" + "x" * 4096})


def test_texto_extenso_demais_para_conferir_nao_descarta_o_resultado(monkeypatch):
    """Páginas trocadas descartam o resultado. Não ter dado para conferir vira aviso na tela."""
    from autospdf import cabecalhos

    def extenso(*a, **k):
        raise ferramentas_pdf.ErroPdf("texto_extenso", "O texto deste PDF é extenso demais.")

    monkeypatch.setattr(ferramentas_pdf, "texto_por_pagina", extenso)
    monkeypatch.setattr(cabecalhos, "texto_por_pagina", extenso)
    for conferencia in (trabalhos._conferir_partes(b"", [b""], [(1, 1)]), cabecalhos.conferir(b"", b"", {}), trabalhos.conferir_ordem([b""], b"")):
        assert conferencia["estado"] == "nao_verificada"
    assert trabalhos._conferir_bates(b"", b"", ["1"]) is False


def test_imagens_por_pagina_dividem_um_prazo_so(estado, monkeypatch):
    from autospdf import imagem_cor
    prazos, relogio = [], [100.0]

    def chamar(endpoint, arquivos, campos, timeout_s, anexos=None):
        prazos.append(timeout_s)
        relogio[0] += 40
        return SimpleNamespace(conteudo=sinteticos.peticao())

    ex = estado.executor()
    monkeypatch.setattr(ex, "stirling", SimpleNamespace(chamar=chamar))
    monkeypatch.setattr(imagem_cor, "chamadas", lambda op, dados, params: [({}, {})] * 3)
    monkeypatch.setattr(imagem_cor, "conferir", lambda *a: {"estado": "conferida"})
    monkeypatch.setattr(trabalhos.time, "monotonic", lambda: relogio[0])
    op = SimpleNamespace(id="adicionar_imagem", endpoint="/x", timeout_s=100, sufixo="")
    ex._imagem_cor(op, {"documento_nome": "a.pdf"}, b"", {})
    assert prazos == [100, 60, 20]


def test_tela_mostra_o_aviso_da_comparacao_resumida():
    fonte = (WEB / "ferramentas.js").read_text(encoding="utf-8")
    inicio = fonte.index("function resultadoComparacao(")
    assert "res.aviso" in fonte[inicio:inicio + 1400]
    inicio = fonte.index("async function abrirRelatorio(")
    assert "rel.resumo" in fonte[inicio:inicio + 6000] and "detalhada === false" in fonte[inicio:inicio + 6000]
