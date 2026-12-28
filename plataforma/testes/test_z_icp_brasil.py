"""Conferência ICP-Brasil das assinaturas (SIG-07, ADR 84), só com raízes, certificados e PDFs sintéticos.

O que se prova: cada resposta (confirmado, reprovado, não foi possível conferir) sai com o motivo certo; sem LCR nada é dado por
válido; a LCR só é buscada depois de a cadeia fechar numa raiz da ICP-Brasil, por um serviço que só fala com endereços liberados e
públicos; raiz nova não vale sem a confirmação de quem administra; e a interface, a API e o MCP devolvem os mesmos dados."""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import io
import json
import socket
import threading
import time
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import icp_simulada as sim
import pytest
from conftest import SENHA_ADMIN, Usuario
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec, ed448, rsa
from fastapi.testclient import TestClient
from icp_simulada import AGORA, CNPJ, CPF, DIA

from autospdf import coletor, icp_brasil, icp_guarda, icp_rede, sinteticos
from autospdf.app import criar_app
from autospdf.desenhos import BRASILIA

PUBLICO = "93.184.215.14"
RAIZ = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def mundo():
    return sim.Mundo()


@pytest.fixture(scope="module")
def titular(mundo):
    return mundo.ac2.emitir()


@pytest.fixture(scope="module")
def assinado(titular):
    return sim.assinar(titular)


class Fontes(icp_brasil.Fontes):
    """LCRs guardadas numa lista e uma internet de mentira: {endereço: bytes ou erro}."""

    def __init__(self, guardadas=(), rede=None):
        self.lista, self.rede, self.pedidos, self.gravadas = list(guardadas), rede, [], []

    def guardadas(self, emissor):
        return self.lista

    def buscar(self, url, tipo):
        self.pedidos.append((tipo, url))
        if self.rede is None:
            return super().buscar(url, tipo)
        r = self.rede.get(url) if tipo == "lcr" else next((v for k, v in self.rede.items() if url.startswith(k)), None)
        if not isinstance(r, bytes):
            raise icp_brasil.Indisponivel(r or "o endereço não respondeu")
        return r

    def guardar(self, url, der):
        self.gravadas.append((url, der))


def raizes(mundo, *mais):
    return [icp_brasil.Raiz(mundo.raiz.der), *mais]


def conferir(pdf, mundo, lcrs=None, *, rede=None, fontes=None, rz=None, autoridades=None, **kw):
    fontes = fontes or Fontes(mundo.lcrs() if lcrs is None else lcrs, rede)
    return icp_brasil.conferir(pdf, rz if rz is not None else raizes(mundo), autoridades if autoridades is not None else mundo.autoridades(), fontes, **kw)


def um(pdf, mundo, lcrs=None, **kw):
    r = conferir(pdf, mundo, lcrs, **kw)
    assert len(r) == 1
    for i in r[0]["itens"]:
        assert i["estado"] in ("confirmado", "reprovado", "nao_conferido") and i["motivo"].strip().endswith((".", ")")), i
    return r[0]


def estados(a):
    return {i["id"]: i["estado"] for i in a["itens"]}


def motivo(a, item):
    return next(i["motivo"] for i in a["itens"] if i["id"] == item)


# ------------------------------------------------------------------ motor: uma assinatura
def test_assinatura_boa_tem_tudo_confirmado_e_a_conclusao_em_uma_frase(mundo, assinado):
    hoje = lambda: dt.datetime.now(BRASILIA).strftime("%d/%m/%Y")  # noqa: E731
    antes = hoje()
    a = um(assinado, mundo)
    assert a["resultado"] == "icp_brasil"
    e = estados(a)
    assert {k: v for k, v in e.items() if k != "politica"} == {k: "confirmado" for k in ("integridade", "alteracoes", "cadeia", "tipo", "titular", "validade", "revogacao")} | {"data": "nao_conferido"}
    assert a["conclusao"] in {f"Assinatura íntegra, feita com certificado ICP-Brasil do tipo A3, válido e não revogado em {d}." for d in (antes, hoje())}
    assert a["tipo_certificado"] == "A3" and a["cadeia"][-1].startswith("Autoridade Certificadora Raiz Brasileira")
    assert "declarada" in motivo(a, "data")
    assert "juridic" not in json.dumps(a, ensure_ascii=False).lower() and "jurídic" not in json.dumps(a, ensure_ascii=False).lower()


def test_cpf_sai_mascarado_e_so_aparece_inteiro_a_pedido(mundo):
    e = mundo.ac2.emitir(f"FULANA DE TESTE:{CPF}")
    pdf = sim.assinar(e)
    a = um(pdf, mundo)
    assert CPF not in json.dumps(a) and a["titular"] == {"nome": "FULANA DE TESTE", "cpf": "***.456.789-**"}
    b = um(pdf, mundo, mostrar_cpf=True)
    assert b["titular"]["cpf"] == "123.456.789-09"


def test_pessoa_juridica_mostra_cnpj_empresa_e_responsavel(mundo):
    e = mundo.ac2.emitir(f"EMPRESA DE TESTE LTDA:{CNPJ}", cnpj=CNPJ, tipo=sim.A1, texto_san=0x13)
    a = um(sim.assinar(e), mundo)
    assert a["titular"] == {"nome": "EMPRESA DE TESTE LTDA", "cnpj": "11.222.333/0001-81", "responsavel": "FULANA RESPONSAVEL", "cpf": "***.456.789-**"}
    assert a["tipo_certificado"] == "A1" and "do tipo A1" in a["conclusao"]


def test_cpf_vem_do_nome_do_titular_quando_falta_o_san(mundo):
    e = mundo.ac2.emitir("FULANA DE TESTE", cpf=None, serie=CPF)
    assert um(sim.assinar(e), mundo)["titular"]["cpf"] == "***.456.789-**"


@pytest.mark.parametrize("politica,tipo", [("2.16.76.1.2.2.7", "A2"), ("2.16.76.1.2.4.7", "A4"), ("2.16.76.1.2.201.7", "SE-S"), ("2.16.76.1.2.401.7", "AE-S"),
                                           ("2.16.76.1.2.103.7", "S3")])
def test_tipos_da_norma(mundo, politica, tipo):
    assert icp_brasil.tipo_do_certificado(mundo.ac2.emitir(tipo=politica).cert)[0] == tipo


def test_tipo_desconhecido_nao_e_conferido(mundo):
    a = um(sim.assinar(mundo.ac2.emitir(tipo="2.16.76.1.2.999.1")), mundo)
    assert estados(a)["tipo"] == "nao_conferido" and "do tipo" not in a["conclusao"]


@pytest.mark.parametrize("chave", [lambda: rsa.generate_private_key(65537, 2048), lambda: ec.generate_private_key(ec.SECP521R1()),
                                   lambda: ec.generate_private_key(ec.BrainpoolP256R1()), lambda: ed448.Ed448PrivateKey.generate()],
                         ids=["rsa", "p521", "brainpool", "ed448"])
def test_algoritmos_da_icp(mundo, chave):
    k = chave()
    pdf = sim.assinar(mundo.ac2.emitir(chave=k), resumo="shake256" if isinstance(k, ed448.Ed448PrivateKey) else "sha512")
    assert um(pdf, mundo)["resultado"] == "icp_brasil"


def test_certificado_de_carimbo_nao_serve_para_assinar(mundo):
    a = um(sim.assinar(mundo.tempo), mundo)
    assert a["resultado"] == "com_problema" and estados(a)["tipo"] == "reprovado" and "não é para assinar" in a["conclusao"]


def test_raiz_falsa_com_o_nome_da_verdadeira_e_reprovada(mundo):
    falsa = sim.Autoridade("Autoridade Certificadora Raiz Brasileira v95 TESTE")
    a = um(sim.assinar(falsa.emitir("GOLPISTA")), mundo)
    assert a["resultado"] == "com_problema" and estados(a)["cadeia"] == "reprovado" and estados(a)["titular"] == "nao_conferido"


def test_raiz_que_se_diz_icp_e_nao_esta_guardada_pede_a_atualizacao(mundo):
    raiz = sim.Autoridade("Autoridade Certificadora Raiz Brasileira v77 TESTE")
    e = raiz.emitir("FULANA")
    e.cadeia = [*e.cadeia, e.cadeia[-1]]            # a assinatura costuma levar a cadeia sem a raiz; esta leva a raiz também
    a = um(sim.assinar(e), mundo)
    assert a["resultado"] == "incompleta" and estados(a)["cadeia"] == "nao_conferido"
    assert "não está guardada nesta instalação" in motivo(a, "cadeia")


def test_as_buscas_de_um_documento_param_no_limite_de_tempo(mundo, assinado, monkeypatch):
    monkeypatch.setattr(icp_brasil, "MAX_TEMPO_BUSCAS_S", 0)
    fontes = Fontes([], {})
    a = um(assinado, mundo, fontes=fontes)
    assert not fontes.pedidos and estados(a)["revogacao"] == "nao_conferido" and "não conferida" in a["conclusao"]


def test_documento_adulterado_e_reprovado(mundo, assinado):
    a = um(sim.adulterar(assinado), mundo)
    assert estados(a)["titular"] == "nao_conferido" and "não prova quem assinou" in motivo(a, "titular")   # o certificado de outra pessoa pode estar num arquivo falso
    assert a["resultado"] == "com_problema" and estados(a)["integridade"] == "reprovado"
    assert "não está íntegra" in a["conclusao"]


def test_conteudo_acrescentado_depois_e_apontado(mundo, assinado):
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter

    w = IncrementalPdfFileWriter(io.BytesIO(assinado))
    pagina = w.root["/Pages"]["/Kids"][0]
    pagina["/Contents"] = w.add_object(generic.StreamObject(stream_data=b"BT ET"))
    w.update_container(pagina)
    s = io.BytesIO()
    w.write(s)
    a = um(s.getvalue(), mundo)
    assert estados(a)["integridade"] == "confirmado" and estados(a)["alteracoes"] == "reprovado" and a["resultado"] == "com_problema"


def test_raiz_de_fora_e_reprovada_como_icp_e_nada_e_buscado(mundo):
    e = mundo.estranha.emitir()
    f = Fontes([], {})
    a = um(sim.assinar(e), mundo, fontes=f)
    assert a["resultado"] == "outra_cadeia" and estados(a)["cadeia"] == "reprovado" and "não é da ICP-Brasil" in a["conclusao"]
    assert estados(a)["revogacao"] == "nao_conferido" and f.pedidos == []      # endereço vindo de certificado não confiável


def test_raiz_que_copia_o_nome_da_icp_e_reprovada(mundo):
    falsa = sim.Autoridade("Autoridade Certificadora Raiz Brasileira v95 TESTE")
    f = Fontes([], {})
    e = falsa.emitir()
    s = sim.guardar_no_documento(sim.assinar(e), [falsa])
    a = um(s, mundo, fontes=f)
    assert estados(a)["cadeia"] == "reprovado" and a["resultado"] != "icp_brasil" and f.pedidos == []


def test_govbr_e_nomeado_e_nunca_dado_por_invalido_nem_por_icp(mundo):
    pdf = sim.assinar(mundo.gov.emitir("FULANA DE TESTE", tipo=None, cpf=None))
    a = um(pdf, mundo)
    assert a["resultado"] == "govbr" and estados(a)["cadeia"] == "nao_conferido" and "gov.br" in a["conclusao"]
    assert "inválid" not in json.dumps(a, ensure_ascii=False) and "certificado ICP-Brasil" not in a["conclusao"]
    com_raiz = um(pdf, mundo, rz=raizes(mundo, icp_brasil.Raiz(mundo.gov_raiz.der, "govbr")), autoridades=[mundo.gov.der])
    assert com_raiz["resultado"] == "govbr" and estados(com_raiz)["cadeia"] == "confirmado" and "gov.br" in motivo(com_raiz, "cadeia")


def test_nome_do_govbr_com_outra_chave_nao_e_confirmado(mundo):
    falsa = sim.Autoridade("AC Final do Governo Federal do Brasil v95 TESTE", org="Gov-Br")
    a = um(sim.assinar(falsa.emitir(tipo=None, cpf=None)), mundo, rz=raizes(mundo, icp_brasil.Raiz(mundo.gov_raiz.der, "govbr")), autoridades=[mundo.gov.der])
    assert estados(a)["cadeia"] != "confirmado"


def _escrita_de_outro_jeito(mundo):
    """Como a AC SAFEWEB CD V12 no pacote do ITI: o nome do emissor é o mesmo, gravado em outra codificação."""
    ac = sim.Autoridade("AC Final OUTRA ESCRITA TESTE", mundo.ac1, url="http://lcr.icp-teste.com.br/outra.crl", emissor=sim.noutra_escrita(mundo.ac1.cert.subject))
    return ac, ac.emitir(emissor=sim.noutra_escrita(ac.cert.subject))


def test_nome_do_emissor_em_outra_codificacao_e_o_mesmo(mundo):
    ac, e = _escrita_de_outro_jeito(mundo)
    pdf, autoridades = sim.assinar(e), [mundo.ac1.der, ac.der]
    listas = [mundo.raiz.lcr(), mundo.ac1.lcr(emissor=sim.noutra_escrita(mundo.ac1.cert.subject)), ac.lcr()]
    a = um(pdf, mundo, listas, autoridades=autoridades)
    assert a["resultado"] == "icp_brasil", a
    revogada = um(pdf, mundo, [*listas[:2], ac.lcr((e, AGORA - 30 * DIA))], autoridades=autoridades)
    assert estados(revogada)["revogacao"] == "reprovado"


def test_nome_igual_nao_dispensa_a_assinatura(mundo):
    """Aceitar outra escrita do nome não pode aceitar outra chave, nem outro nome com a chave certa."""
    falsa = sim.Autoridade("AC Intermediaria TESTE", org="ICP-Brasil")
    for impostora in (falsa.emitir(emissor=sim.noutra_escrita(mundo.ac1.cert.subject)), mundo.ac1.emitir(emissor=sim.nome("AC Que Nao Existe TESTE"))):
        a = um(sim.assinar(impostora, cadeia=False), mundo)
        assert estados(a)["cadeia"] != "confirmado" and a["resultado"] != "icp_brasil"
        assert not icp_guarda._emitiu(mundo.ac1.cert, impostora.cert)
    for chave in (rsa.generate_private_key(65537, 2048), ed448.Ed448PrivateKey.generate(), ec.generate_private_key(ec.SECP384R1())):
        mae = sim.Autoridade("AC De Outra Chave TESTE", mundo.raiz, chave=chave)
        filho = mae.emitir(emissor=sim.noutra_escrita(mae.cert.subject))
        assert icp_guarda._emitiu(mae.cert, filho.cert)
        assert not icp_guarda._emitiu(sim.Autoridade("AC De Outra Chave TESTE", mundo.raiz).cert, filho.cert)
        velho = sim.refeito(filho, algoritmo="sha1", chave=mae.chave) if isinstance(chave, ec.EllipticCurvePrivateKey) else None
        assert velho is None or not icp_guarda._emitiu(mae.cert, velho.cert)


def test_cadeia_em_sha1_diz_que_o_algoritmo_e_antigo(mundo):
    """As cadeias da ICP-Brasil até 2012 são em SHA-1. Mandar atualizar as raízes não adiantaria."""
    e = mundo.ac2.emitir()
    a = um(sim.assinar(sim.refeito(e, algoritmo="sha1", chave=mundo.ac2.chave)), mundo)
    assert estados(a)["cadeia"] == "nao_conferido" and "SHA-1" in motivo(a, "cadeia") and "Falta" not in motivo(a, "cadeia"), motivo(a, "cadeia")


def test_sem_raizes_guardadas_nada_e_confirmado(mundo, assinado):
    a = um(assinado, mundo, rz=[])
    assert a["resultado"] == "incompleta" and estados(a)["cadeia"] == "nao_conferido" and "raízes" in motivo(a, "cadeia")


def test_raiz_revogada_nao_vale(mundo, assinado):
    a = um(assinado, mundo, rz=[icp_brasil.Raiz(mundo.raiz.der, situacao="revogada", motivo="revogada em 18/12/2018")])
    assert a["resultado"] == "com_problema" and estados(a)["cadeia"] == "reprovado" and "revogada em 18/12/2018" in motivo(a, "cadeia")
    assert estados(um(assinado, mundo, rz=[icp_brasil.Raiz(mundo.raiz.der, situacao="retirada")]))["cadeia"] == "nao_conferido"


def test_falta_o_certificado_da_autoridade(mundo, titular):
    a = um(sim.assinar(titular, cadeia=False), mundo, autoridades=[])
    assert a["resultado"] == "incompleta" and estados(a)["cadeia"] == "nao_conferido" and "AC Final TESTE v5" in motivo(a, "cadeia")
    assert um(sim.assinar(titular, cadeia=False), mundo)["resultado"] == "icp_brasil"        # a guardada na instalação completa


# ------------------------------------------------------------------ revogação
def test_certificado_forjado_em_nome_de_autoridade_guardada(mundo):
    """A autoridade está aqui: o que falta não é o certificado dela, é a assinatura conferir."""
    falsa = sim.Autoridade("AC Final TESTE v5")
    a = um(sim.assinar(falsa.emitir(emissor=mundo.ac2.cert.subject), cadeia=False), mundo)
    assert estados(a)["cadeia"] == "nao_conferido" and a["resultado"] == "incompleta"
    assert "não confere" in motivo(a, "cadeia") and "Falta" not in motivo(a, "cadeia"), motivo(a, "cadeia")


def test_sem_lcr_diz_revogacao_nao_conferida_e_nunca_valido(mundo, assinado):
    a = um(assinado, mundo, [])
    assert a["resultado"] == "incompleta" and estados(a)["revogacao"] == "nao_conferido"
    assert "revogação não conferida" in a["conclusao"].lower() and "válido" not in a["conclusao"] and "não revogado" not in a["conclusao"]


@pytest.mark.parametrize("faltando", [0, 1, 2])
def test_cada_autoridade_da_cadeia_precisa_da_lista(mundo, assinado, faltando):
    ls = mundo.lcrs()
    del ls[faltando]
    a = um(assinado, mundo, ls)
    assert a["resultado"] == "incompleta" and estados(a)["revogacao"] == "nao_conferido"


def test_revogada_antes_da_data_declarada_e_reprovada(mundo, titular, assinado):
    a = um(assinado, mundo, mundo.lcrs((titular, AGORA - 2 * DIA)))
    assert a["resultado"] == "com_problema" and estados(a)["revogacao"] == "reprovado" and "revogado" in a["conclusao"]


def test_revogada_depois_da_data_so_declarada_nao_da_para_dizer(mundo, titular):
    a = um(sim.assinar(titular, quando=AGORA - 20 * DIA), mundo, mundo.lcrs((titular, AGORA - 5 * DIA)))
    assert a["resultado"] == "incompleta" and estados(a)["revogacao"] == "nao_conferido" and "não é comprovada" in motivo(a, "revogacao")
    assert "válido" not in a["conclusao"] and "revogado" in a["conclusao"]


def test_revogada_depois_do_carimbo_continua_valendo_na_data(mundo, titular):
    d = AGORA - 20 * DIA
    a = um(sim.assinar(titular, quando=d, tsa=mundo.tempo, carimbo_em=d), mundo, mundo.lcrs((titular, AGORA - 5 * DIA)))
    assert a["resultado"] == "icp_brasil" and estados(a)["revogacao"] == "confirmado" and "depois" in motivo(a, "revogacao")
    assert d.astimezone(BRASILIA).strftime("%d/%m/%Y") in a["conclusao"] and a["data"]["origem"] == "carimbo"


def test_chave_comprometida_antes_do_carimbo_reprova(mundo, titular):
    d = AGORA - 20 * DIA
    pdf = sim.assinar(titular, quando=d, tsa=mundo.tempo, carimbo_em=d)
    ls = [*mundo.lcrs()[:2], mundo.ac2.lcr((titular, AGORA - 5 * DIA), comprometida_em=d - 5 * DIA)]
    assert estados(um(pdf, mundo, ls))["revogacao"] == "reprovado"


def test_autoridade_revogada_reprova(mundo, assinado):
    a = um(assinado, mundo, [mundo.raiz.lcr(), mundo.ac1.lcr((mundo.ac2, AGORA - 3 * DIA)), mundo.ac2.lcr()])
    assert estados(a)["revogacao"] == "reprovado" and "AC Final TESTE v5" in motivo(a, "revogacao")


def test_lcr_vencida_nao_serve(mundo, assinado):
    a = um(assinado, mundo, mundo.lcrs(de=-10, ate=-2))
    assert a["resultado"] == "incompleta" and estados(a)["revogacao"] == "nao_conferido" and "venc" in motivo(a, "revogacao")


def test_lcr_com_assinatura_falsa_nao_serve(mundo, titular, assinado):
    falsa = mundo.ac2.lcr(chave=sim.nova_chave())
    f = Fontes([*mundo.lcrs()[:2], falsa], {mundo.ac2.url: falsa})
    a = um(assinado, mundo, fontes=f)
    assert estados(a)["revogacao"] == "nao_conferido" and "assinatura" in motivo(a, "revogacao") and f.gravadas == []


@pytest.mark.parametrize("extra", [
    x509.IssuingDistributionPoint(None, None, False, True, None, False, False),                         # só de autoridades
    x509.IssuingDistributionPoint([x509.UniformResourceIdentifier("http://outra.icp-teste.com.br/x.crl")], None, False, False, None, False, False),
    x509.IssuingDistributionPoint(None, None, False, False, None, True, False),                         # indireta
    x509.DeltaCRLIndicator(1),
], ids=["so_autoridades", "outro_ponto", "indireta", "delta"])
def test_lcr_parcial_nao_serve(mundo, assinado, extra):
    a = um(assinado, mundo, [*mundo.lcrs()[:2], mundo.ac2.lcr(extra=extra)])
    assert estados(a)["revogacao"] == "nao_conferido"


def test_lcr_dentro_do_documento_serve(mundo, titular):
    d = AGORA - 60 * DIA
    pdf = sim.assinar(titular, quando=d, tsa=mundo.tempo, carimbo_em=d)
    pdf = sim.guardar_no_documento(pdf, [mundo.ac1, mundo.ac2], mundo.lcrs(de=-61, ate=-55))
    a = um(pdf, mundo, [])
    assert a["resultado"] == "icp_brasil" and "documento" in motivo(a, "revogacao")


def test_ocsp_so_quando_o_certificado_indica(mundo):
    url = "http://ocsp.icp-teste.com.br/"
    e = mundo.ac2.emitir(url_ocsp=url)
    pdf, ls = sim.assinar(e), mundo.lcrs()[:2]
    bom = Fontes(ls, {url: mundo.ac2.ocsp(e)})
    a = um(pdf, mundo, fontes=bom)
    assert a["resultado"] == "icp_brasil" and "OCSP" in motivo(a, "revogacao") and [t for t, _ in bom.pedidos] == ["lcr", "ocsp"]
    assert estados(um(pdf, mundo, fontes=Fontes(ls, {url: mundo.ac2.ocsp(e, revogado_em=AGORA - 3 * DIA)})))["revogacao"] == "reprovado"
    assert estados(um(pdf, mundo, fontes=Fontes(ls, {url: mundo.ac2.ocsp(mundo.ac2.emitir())})))["revogacao"] == "nao_conferido"     # de outro certificado
    assert estados(um(pdf, mundo, fontes=Fontes(ls, {url: mundo.estranha.ocsp(e)})))["revogacao"] == "nao_conferido"               # de quem não emitiu
    responde = mundo.ac2.emitir("RESPONDE TESTE", tipo=None, cpf=None, uso="ocsp", sem_conferir=True)
    assert um(pdf, mundo, fontes=Fontes(ls, {url: mundo.ac2.ocsp(e, por=responde)}))["resultado"] == "icp_brasil"
    comum = mundo.ac2.emitir("OUTRA PESSOA", tipo=None, cpf=None)
    assert estados(um(pdf, mundo, fontes=Fontes(ls, {url: mundo.ac2.ocsp(e, por=comum)})))["revogacao"] == "nao_conferido"         # sem o uso de OCSP
    sem = Fontes(ls, {})
    um(sim.assinar(mundo.ac2.emitir()), mundo, fontes=sem)
    assert all(t == "lcr" for t, _ in sem.pedidos)


@pytest.mark.parametrize("quando", [
    dict(de=-0.1, ate=1, produzida_em=AGORA - 20 * DIA),       # só a hora da resposta é antiga
    dict(de=-20, ate=1, produzida_em=AGORA - 20 * DIA),        # tudo antigo, com prazo que chega até hoje
    dict(de=-0.1, ate=1),
])
def test_ocsp_de_chave_vencida_nao_serve(mundo, quando):
    """Quem fica com uma chave vencida escreve a data que quiser: nenhuma data da própria resposta prova que ela é daquele tempo."""
    url = "http://ocsp.icp-teste.com.br/"
    e = mundo.ac2.emitir(url_ocsp=url)
    vencido = mundo.ac2.emitir("RESPONDE VENCIDO", tipo=None, cpf=None, uso="ocsp", sem_conferir=True, de=-30, ate=-10)
    a = um(sim.assinar(e), mundo, fontes=Fontes(mundo.lcrs()[:2], {url: mundo.ac2.ocsp(e, por=vencido, **quando)}))
    assert estados(a)["revogacao"] == "nao_conferido" and a["resultado"] != "icp_brasil"


def test_ocsp_de_quem_pode_estar_revogado_precisa_de_lcr(mundo):
    """Sem a marca “não conferir” (RFC 6960, 4.2.2.2.1), a situação de quem responde vem de uma LCR; a palavra dele não basta."""
    url, ponto = "http://ocsp.icp-teste.com.br/", "http://lcr.icp-teste.com.br/responde.crl"
    e = mundo.ac2.emitir(url_ocsp=url)
    responde = mundo.ac2.emitir("RESPONDE TESTE", tipo=None, cpf=None, uso="ocsp", urls=[ponto])
    so_dele = x509.IssuingDistributionPoint([x509.UniformResourceIdentifier(ponto)], None, False, False, None, False, False)
    pdf, ls, boa = sim.assinar(e), mundo.lcrs()[:2], mundo.ac2.ocsp(e, por=responde)
    limpa, revogada = mundo.ac2.lcr(extra=so_dele), mundo.ac2.lcr((responde, AGORA - 2 * DIA), extra=so_dele)
    assert estados(um(pdf, mundo, ls, rede={url: boa}))["revogacao"] == "nao_conferido"
    assert um(pdf, mundo, [*ls, limpa], rede={url: boa})["resultado"] == "icp_brasil"
    assert um(pdf, mundo, ls, rede={url: boa, ponto: limpa})["resultado"] == "icp_brasil"
    antiga = mundo.ac2.ocsp(e, por=responde, de=-5, ate=1, produzida_em=AGORA - 5 * DIA)      # com data de antes da revogação
    for resposta in (boa, antiga):
        assert estados(um(pdf, mundo, [*ls, revogada], rede={url: resposta}))["revogacao"] == "nao_conferido"


def test_ocsp_posterior_ao_vencimento_do_certificado_nao_serve(mundo):
    """Depois do vencimento quem responde pode já ter esquecido a revogação, como numa LCR."""
    e = mundo.ac2.emitir(de=-300, ate=-10)
    pdf = sim.assinar(e, quando=AGORA - 20 * DIA, tsa=mundo.tempo, carimbo_em=AGORA - 20 * DIA)
    ls = [mundo.raiz.lcr(), mundo.ac1.lcr(), mundo.ac2.lcr(extra=x509.IssuingDistributionPoint([x509.UniformResourceIdentifier(mundo.ac2.url)],
                                                                                              None, False, False, None, False, False))]
    na_epoca = sim.guardar_no_documento(pdf, ocsps=[mundo.ac2.ocsp(e, de=-15, ate=-12)])
    depois = sim.guardar_no_documento(pdf, ocsps=[mundo.ac2.ocsp(e, de=-5, ate=1)])
    assert estados(um(na_epoca, mundo, ls))["revogacao"] == "confirmado"
    assert estados(um(depois, mundo, ls))["revogacao"] == "nao_conferido"


def test_busca_a_lcr_na_internet_e_guarda(mundo, assinado):
    rede = {mundo.raiz.url: mundo.raiz.lcr(), mundo.ac1.url: mundo.ac1.lcr(), mundo.ac2.url: mundo.ac2.lcr()}
    f = Fontes([], rede)
    assert um(assinado, mundo, fontes=f)["resultado"] == "icp_brasil"
    assert sorted(u for u, _ in f.gravadas) == sorted(rede) and len(f.pedidos) == 3
    f2 = Fontes(mundo.lcrs(), rede)
    um(assinado, mundo, fontes=f2)
    assert f2.pedidos == []          # guardada e em dia: não busca de novo


def test_a_busca_so_leva_o_endereco_da_lista(mundo):
    e = mundo.ac2.emitir(f"NOME SIGILOSO:{CPF}")
    f = Fontes([], {})
    um(sim.assinar(e), mundo, fontes=f)
    assert f.pedidos and all(CPF not in u and "SIGILOSO" not in u for _, u in f.pedidos)


def test_quantidade_de_buscas_tem_limite(mundo):
    pdf = sinteticos.peticao()
    for i in range(3):
        e = mundo.ac2.emitir(urls=[f"http://lcr{i}.icp-teste.com.br/{n}.crl" for n in range(30)])
        pdf = sim.assinar(e, pdf, campo=f"A{i}")
    f = Fontes(mundo.lcrs()[:2], {})
    conferir(pdf, mundo, fontes=f)
    assert 0 < len(f.pedidos) <= icp_brasil.MAX_BUSCAS


# ------------------------------------------------------------------ data de referência
def test_vencida_hoje_e_valida_na_data_do_carimbo(mundo):
    e = mundo.ac2.emitir(de=-400, ate=-10)
    d = AGORA - 50 * DIA
    com = sim.guardar_no_documento(sim.assinar(e, quando=d, tsa=mundo.tempo, carimbo_em=d), [mundo.ac1, mundo.ac2], mundo.lcrs(de=-51, ate=-45))
    a = um(com, mundo)
    assert a["resultado"] == "icp_brasil" and estados(a)["validade"] == "confirmado"
    assert f"em {d.astimezone(BRASILIA):%d/%m/%Y}" in a["conclusao"]
    b = um(sim.assinar(e, quando=d), mundo)
    assert b["resultado"] == "incompleta" and estados(b)["validade"] == "nao_conferido" and "vencido" in b["conclusao"]


def test_assinada_fora_da_validade_e_reprovada(mundo):
    e = mundo.ac2.emitir(de=-400, ate=-10)
    a = um(sim.assinar(e), mundo)
    assert a["resultado"] == "com_problema" and estados(a)["validade"] == "reprovado"


def test_carimbo_de_autoridade_de_fora_nao_prova_a_data(mundo, titular):
    tsa = mundo.estranha.emitir("CARIMBO DE FORA", tipo=None, cpf=None, uso="carimbo", chave=rsa.generate_private_key(65537, 2048))
    a = um(sim.assinar(titular, tsa=tsa, carimbo_em=AGORA - 9 * DIA), mundo)
    assert estados(a)["data"] == "nao_conferido" and a["data"]["origem"] == "declarada" and "não foi considerado" in motivo(a, "data")


def test_carimbo_do_documento_tambem_prova_a_data(mundo, titular):
    d = AGORA - 4 * DIA
    r = conferir(sim.carimbar_documento(sim.assinar(titular, quando=d), mundo.tempo, d), mundo)
    assert [a["classe"] for a in r] == ["assinatura", "carimbo"] and r[0]["data"]["origem"] == "documento"
    assert r[0]["resultado"] == r[1]["resultado"] == "icp_brasil" and r[1]["conclusao"].startswith("Carimbo de tempo íntegro")


def test_carimbo_de_outra_assinatura_nao_vale(mundo, titular, monkeypatch):
    """Um carimbo legítimo copiado de outro documento: o resumo não bate com esta assinatura."""
    from pyhanko.sign.timestamps import DummyTimeStamper

    original = DummyTimeStamper._build_tst_info
    def outro(self, imprint, d, req):
        imprint = imprint.copy()
        imprint["hashed_message"] = bytes(len(imprint["hashed_message"].native))
        return original(self, imprint, d, req)
    monkeypatch.setattr(DummyTimeStamper, "_build_tst_info", outro)
    a = um(sim.assinar(titular, tsa=mundo.tempo, carimbo_em=AGORA - DIA), mundo)
    assert a["data"]["origem"] == "declarada" and estados(a)["data"] == "nao_conferido"


# ------------------------------------------------------------------ política, algoritmo e limites
@pytest.mark.parametrize("politica,carimbo,falta", [(sim.AD_RB, False, None), (sim.AD_RT, True, None), (sim.AD_RT, False, "carimbo"), (sim.AD_RC, True, "DSS")])
def test_politica_do_iti(mundo, titular, politica, carimbo, falta):
    a = um(sim.assinar(titular, politica=politica, tsa=mundo.tempo if carimbo else None), mundo)
    m = motivo(a, "politica")
    assert estados(a)["politica"] == ("reprovado" if falta else "nao_conferido")
    assert falta in m if falta else ("AD-RT" if carimbo else "AD-RB") in m and "não foram conferidos" in m
    assert a["resultado"] == "icp_brasil"       # a política não muda o que se diz do certificado


def test_sem_politica_declarada(mundo, assinado):
    assert "não declara" in motivo(um(assinado, mundo), "politica")


def test_algoritmo_desconhecido_e_nao_conferido_e_nao_invalido(mundo, assinado):
    oid, outro = bytes.fromhex("06082a8648ce3d040304").hex(), bytes.fromhex("06082a8648ce3d04037f").hex()     # um ECDSA que não existe
    i = max(assinado.rfind(oid.encode()), assinado.rfind(oid.upper().encode()))
    assert i > 0
    pdf = assinado[:i] + outro.encode() + assinado[i + len(outro):]
    a = um(pdf, mundo)
    assert estados(a)["integridade"] == "nao_conferido" and a["resultado"] == "incompleta" and "inválid" not in json.dumps(a, ensure_ascii=False)


def test_resumo_sha1_nao_da_garantia(mundo, titular):
    a = um(sim.assinar(titular, resumo="sha1"), mundo)
    assert estados(a)["integridade"] == "nao_conferido" and "SHA-1" in motivo(a, "integridade") and a["resultado"] == "incompleta"


def test_varias_assinaturas_cada_uma_com_a_sua_resposta(mundo, titular):
    pdf = sim.assinar(titular, campo="A")
    pdf = sim.assinar(mundo.estranha.emitir("DE FORA"), pdf, campo="B")
    pdf = sim.assinar(mundo.gov.emitir("PELO GOV", tipo=None, cpf=None), pdf, campo="C")
    r = conferir(pdf, mundo)
    assert [(a["campo"], a["resultado"]) for a in r] == [("A", "icp_brasil"), ("B", "outra_cadeia"), ("C", "govbr")]
    assert "outras assinaturas" in motivo(r[0], "alteracoes")


def test_pdf_sem_assinatura_ou_ilegivel(mundo):
    assert conferir(sinteticos.peticao(), mundo) == []
    with pytest.raises(icp_brasil.NaoConferivel):
        conferir(b"%PDF-1.7 lixo", mundo)


def test_cadeia_em_laco_ou_funda_demais_para(mundo):
    """Cadeia de 30 autoridades e muitos certificados com o mesmo nome: para nos limites, sem estourar o tempo."""
    ac = mundo.raiz
    for i in range(12):
        ac = sim.Autoridade(f"AC FUNDA {i}", ac)
    e = ac.emitir()
    t = time.monotonic()
    a = um(sim.assinar(e), mundo)
    assert estados(a)["cadeia"] != "confirmado" and time.monotonic() - t < 10
    iguais = [sim.Autoridade("AC REPETIDA").der for _ in range(150)]
    a = um(sim.assinar(sim.Autoridade("AC REPETIDA").emitir(), cadeia=False), mundo, autoridades=iguais)
    assert estados(a)["cadeia"] != "confirmado" and time.monotonic() - t < 20


def test_o_arquivo_nao_e_copiado_na_memoria(mundo, titular):
    """Com o PDF em bytes ou pelo caminho, a conferência não duplica o arquivo (há PDFs de 600 MB)."""
    import tracemalloc

    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter

    w = IncrementalPdfFileWriter(io.BytesIO(sinteticos.peticao()))
    w.root["/Pesado"] = w.add_object(generic.StreamObject(stream_data=b"\x00\xff" * 12_000_000))
    w.update_root()
    s = io.BytesIO()
    w.write(s)
    pdf = sim.assinar(titular, s.getvalue())
    assert len(pdf) > 24_000_000
    tracemalloc.start()
    try:
        assert um(pdf, mundo)["resultado"] == "icp_brasil"
        pico = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert pico < 12_000_000, pico


def test_conferir_pelo_caminho_do_arquivo(mundo, assinado, tmp_path):
    arq = tmp_path / "a.pdf"
    arq.write_bytes(assinado)
    assert um(arq, mundo)["resultado"] == "icp_brasil"


# ------------------------------------------------------------------ serviço isolado: SSRF e limites
class Repositorio(BaseHTTPRequestHandler):
    vistos: list = []
    conteudo: dict = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        Repositorio.vistos.append((self.headers.get("Host"), self.path, dict(self.headers)))
        desvios = {"/interno.crl": "http://interno.icp-teste.com.br/x.crl", "/metadados.crl": "http://169.254.169.254/latest/", "/fora.crl": "http://fora.teste/x.crl",
                   "/arquivo.crl": "file:///etc/passwd", "/laco.crl": "/laco.crl", "/certo.crl": "/raiz.crl"}
        if self.path in desvios:
            self.send_response(302)
            self.send_header("Location", desvios[self.path])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        corpo = Repositorio.conteudo.get(self.path)
        if self.path == "/gigante.crl":
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(2000):
                    self.wfile.write(b"\0" * 65536)
            except OSError:
                pass
            return
        if self.path == "/lenta.crl":
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(b"\0")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
            return
        self.send_response(200 if corpo is not None else 404)
        self.send_header("Content-Length", str(len(corpo or b"")))
        self.end_headers()
        self.wfile.write(corpo or b"")


@pytest.fixture(scope="module")
def repositorio(mundo):
    Repositorio.conteudo = {"/raiz.crl": mundo.raiz.lcr(), "/ac1.crl": mundo.ac1.lcr(), "/ac2.crl": mundo.ac2.lcr()}
    s = ThreadingHTTPServer(("127.0.0.1", 0), Repositorio)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1]
    s.shutdown()


NOMES = {"lcr.icp-teste.com.br": [PUBLICO], "interno.icp-teste.com.br": ["10.0.0.5"], "misto.icp-teste.com.br": [PUBLICO, "192.168.0.9"],
         "laco.icp-teste.com.br": ["127.0.0.1"], "v6.icp-teste.com.br": ["::1"], "nuvem.icp-teste.com.br": ["169.254.169.254"], "fora.teste": [PUBLICO]}
LIBERADOS = ("*.icp-teste.com.br",)


def _resolver(host, porta, **kw):
    if host not in NOMES:
        raise socket.gaierror("não existe")
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, porta)) for ip in NOMES[host]]


def _buscador(porta, conexoes=None, liberados=LIBERADOS, **kw):
    def conectar(ip, p, prazo):
        if conexoes is not None:
            conexoes.append((ip, p))
        assert ip == PUBLICO, f"tentou {ip}"
        return socket.create_connection(("127.0.0.1", porta), timeout=prazo)
    return icp_rede.BuscadorICP(liberados, resolver=_resolver, conectar=conectar, **kw)


@pytest.mark.parametrize("url,codigo", [
    ("http://interno.icp-teste.com.br/x.crl", "endereco_recusado"), ("http://misto.icp-teste.com.br/x.crl", "endereco_recusado"),
    ("http://laco.icp-teste.com.br/x.crl", "endereco_recusado"), ("http://v6.icp-teste.com.br/x.crl", "endereco_recusado"),
    ("http://nuvem.icp-teste.com.br/x.crl", "endereco_recusado"), ("http://169.254.169.254/latest/", "endereco_recusado"),
    ("http://127.0.0.1/x.crl", "endereco_recusado"), ("http://localhost/x.crl", "endereco_recusado"), ("http://postgres/x", "endereco_recusado"),
    ("ldap://lcr.icp-teste.com.br/x", "endereco_invalido"), ("file:///etc/passwd", "endereco_invalido"), ("http://lcr.icp-teste.com.br:8080/x.crl", "endereco_recusado"),
    ("http://u:s@lcr.icp-teste.com.br/x.crl", "endereco_invalido"), ("http://fora.teste/x.crl", "endereco_nao_liberado"),
    ("http://lcr.icp-teste.com.br.fora.teste/x.crl", "endereco_nao_liberado"), ("http://icp-teste.com.br/x.crl", "endereco_nao_liberado"),
    ("http://lcr.icp-teste.com.br/interno.crl", "endereco_recusado"), ("http://lcr.icp-teste.com.br/metadados.crl", "endereco_recusado"),
    ("http://lcr.icp-teste.com.br/fora.crl", "endereco_nao_liberado"), ("http://lcr.icp-teste.com.br/arquivo.crl", "endereco_invalido"),
    ("http://lcr.icp-teste.com.br/laco.crl", "redirecionamentos_demais"), ("http://lcr.icp-teste.com.br/nada.crl", "pagina_indisponivel"),
])
def test_servico_recusa_o_que_nao_e_publico_e_liberado(repositorio, url, codigo):
    conexoes: list = []
    with pytest.raises(coletor.ColetaRecusada) as ex:
        icp_rede.buscar_lista(url, "lcr", _buscador(repositorio, conexoes))
    assert ex.value.codigo == codigo, ex.value.mensagem
    assert all(ip == PUBLICO for ip, _ in conexoes)


def test_servico_busca_a_lista_e_segue_desvio_permitido(repositorio, mundo):
    Repositorio.vistos.clear()
    assert icp_rede.buscar_lista("http://lcr.icp-teste.com.br/certo.crl", "lcr", _buscador(repositorio)) == Repositorio.conteudo["/raiz.crl"]
    for _, _, cab in Repositorio.vistos:
        assert not {"Cookie", "Referer", "Authorization"} & set(cab)


def test_lcr_gigante_e_lenta_param(repositorio, monkeypatch):
    monkeypatch.setattr(icp_rede, "MAX_LCR", 3 * 1024 * 1024)
    with pytest.raises(coletor.ColetaRecusada) as ex:
        icp_rede.buscar_lista("http://lcr.icp-teste.com.br/gigante.crl", "lcr", _buscador(repositorio))
    assert ex.value.codigo == "pagina_grande" and "página" not in ex.value.mensagem
    t = time.monotonic()
    with pytest.raises(coletor.ColetaRecusada) as ex:
        icp_rede.buscar_lista("http://lcr.icp-teste.com.br/lenta.crl", "lcr", _buscador(repositorio, prazo_s=1.0))
    assert ex.value.codigo == "tempo_excedido" and time.monotonic() - t < 5


def test_enderecos_liberados_de_fabrica_e_configurados(monkeypatch):
    monkeypatch.delenv("AUTOSPDF_ICP_ENDERECOS", raising=False)
    # os pontos de LCR das autoridades em vigor no pacote do ITI de 12/2026
    assert {"acraiz.icpbrasil.gov.br", "lcr.acjus.jus.br", "syngularid.com.br", "icp-brasil.syngularid.com.br", "www.digitalsigncertificadora.com.br",
            "www.certificadodigital.com.br", "lcr.certificados.com.br", "repositorio.acdigital.com.br", "repositorio2.acdigital.com.br",
            "lcr1.prodesp.sp.gov.br", "lcr2.prodesp.sp.gov.br"} <= set(icp_rede.enderecos_liberados())
    monkeypatch.setenv("AUTOSPDF_ICP_ENDERECOS", "lcr.exemplo.com.br, *.outra.com.br")
    assert icp_rede.enderecos_liberados() == ("lcr.exemplo.com.br", "*.outra.com.br")
    for ruim in ("*", "*.br", "*.com.br", "10.0.0.1", "http://x.com.br"):
        monkeypatch.setenv("AUTOSPDF_ICP_ENDERECOS", ruim)
        with pytest.raises(SystemExit):
            icp_rede.enderecos_liberados()


TOKEN = "token-de-teste-da-conferencia-icp"


@pytest.fixture(scope="module")
def servico(repositorio, mundo):
    """O serviço isolado de verdade, com a resolução de nomes e a conexão trocadas pelas do repositório sintético."""
    mp = pytest.MonkeyPatch()
    mp.setenv("AUTOSPDF_ICP_TOKEN", TOKEN)
    s = icp_rede.criar_servidor(0, "127.0.0.1", buscador=lambda: _buscador(repositorio, liberados=(*LIBERADOS, "acraiz.icpbrasil.gov.br")))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_address[1]}"
    s.shutdown()
    mp.undo()


def test_servico_exige_token_e_pedido_no_formato(servico):
    import httpx

    assert httpx.get(servico + "/saude").status_code == 200
    assert httpx.post(servico + "/buscar", json={"tipo": "lcr", "url": "http://lcr.icp-teste.com.br/raiz.crl"}).status_code == 401
    for ruim in ({}, {"tipo": "outra", "url": "http://x"}, {"tipo": "lcr"}, {"tipo": "raizes", "url": "http://lcr.icp-teste.com.br/x"}):
        assert httpx.post(servico + "/buscar", json=ruim, headers={"X-ICP-Token": TOKEN}).status_code == 400
    c = icp_rede.ClienteICP(servico, TOKEN)
    assert c.buscar("http://lcr.icp-teste.com.br/raiz.crl", "lcr") == Repositorio.conteudo["/raiz.crl"]
    with pytest.raises(icp_brasil.Indisponivel) as ex:
        c.buscar("http://fora.teste/x.crl", "lcr")
    assert "fora.teste" in str(ex.value) and "liberad" in str(ex.value)
    with pytest.raises(icp_brasil.Indisponivel):
        icp_rede.ClienteICP("http://127.0.0.1:1", TOKEN).buscar("http://lcr.icp-teste.com.br/raiz.crl", "lcr")


# ------------------------------------------------------------------ pacote de raízes
def test_pacote_separa_raizes_e_autoridades(mundo):
    r = icp_guarda.ler_pacote(sim.pacote_zip(mundo.raiz, mundo.ac1, mundo.ac2)[0])
    assert [c.subject.rfc4514_string() for c in r.raizes] == [mundo.raiz.cert.subject.rfc4514_string()] and len(r.autoridades) == 2
    assert len(icp_guarda.ler_pacote(sim.pacote_p7b(mundo.gov_raiz, mundo.gov)[0]).raizes) == 1
    assert len(icp_guarda.ler_pacote(mundo.raiz.der).raizes) == 1


def test_pacote_liga_autoridade_com_o_nome_do_emissor_em_outra_codificacao(mundo):
    ac, _ = _escrita_de_outro_jeito(mundo)
    r = icp_guarda.ler_pacote(sim.pacote_zip(mundo.raiz, mundo.ac1, ac)[0])
    assert len(icp_guarda._ligadas(r.autoridades, r.raizes)) == 2


TIPO_DE_CHAVE = "06072a8648ce3d0209"        # não existe; faz o papel da curva da raiz v7 do ITI, que a biblioteca não lê


def test_raiz_que_nao_da_para_conferir_sai_com_o_nome_e_o_motivo(plataforma, adm, limpo, mundo):
    nova = sim.refeito(sim.Autoridade("Autoridade Certificadora Raiz Brasileira v97 TESTE"), tipo_de_chave=TIPO_DE_CHAVE)
    velha = sim.refeito(sim.Autoridade("Autoridade Certificadora Raiz Brasileira v91 TESTE", de=-5000, ate=-100), algoritmo="sha1")
    p = propor(adm, *sim.pacote_zip(mundo.raiz, nova, velha, mundo.ac1)).json()
    assert [x["nome"] for x in p["raizes"]] == [icp_brasil.nome_de(mundo.raiz.cert.subject)] and p["ilegiveis"] == 0
    fora = {x["nome"][-9:]: x for x in p["nao_conferidas"]}
    assert set(fora) == {"v97 TESTE", "v91 TESTE"}
    assert "não conhece" in fora["v97 TESTE"]["motivo"] and fora["v97 TESTE"]["vencida"] is False
    assert "SHA-1" in fora["v91 TESTE"]["motivo"] and fora["v91 TESTE"]["vencida"] is True
    so = propor(adm, *sim.pacote_zip(nova))
    assert so.status_code == 422 and "v97 TESTE" in so.json()["erro"]["mensagem"] and "não conhece" in so.json()["erro"]["mensagem"]


def test_pacote_malformado_ou_gigante_e_recusado(mundo, monkeypatch):
    for ruim in (b"", b"PK\x03\x04lixo", b"texto qualquer", sim.pacote_zip(mundo.ac2.emitir())[0]):
        with pytest.raises(icp_guarda.PacoteInvalido):
            icp_guarda.ler_pacote(ruim)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("bomba.crt", b"\0" * 80_000_000)
    with pytest.raises(icp_guarda.PacoteInvalido):
        icp_guarda.ler_pacote(b.getvalue())
    muitos, _ = sim.pacote_zip(mundo.raiz, extra={f"{i}.crt": b"x" for i in range(icp_guarda.MAX_MEMBROS + 1)})
    with pytest.raises(icp_guarda.PacoteInvalido):
        icp_guarda.ler_pacote(muitos)


# ------------------------------------------------------------------ plataforma: administração, trabalho, auditoria
class Nucleo:
    """O núcleo de mentira: devolve o que o de verdade diria de cada assinatura, na ordem do documento."""

    def __init__(self):
        self.lista = []

    def validar_assinaturas(self, dados):
        return self.lista

    def __getattr__(self, nome):
        raise AssertionError(f"o núcleo não devia ser chamado: {nome}")


@pytest.fixture(scope="module")
def plataforma(config, servico, tmp_path_factory):
    cfg = dataclasses.replace(config, dir_dados=tmp_path_factory.mktemp("icp"), arquivo_chaves=tmp_path_factory.mktemp("icp-chaves") / "chaves.json",
                              url_banco=_outro_banco(config.url_banco), url_icp=servico, pdfcraft_modo="desligado", extras={**config.extras, "token_icp": TOKEN})
    a = criar_app(cfg, iniciar_trabalhadores=False)
    with TestClient(a) as c:
        a.state.cliente_principal = c
        a.state.st["e"].stirling = Nucleo()
        yield a


def _outro_banco(url: str) -> str:
    import psycopg

    atual = url.split("?")[0].rsplit("/", 1)[1]
    novo = "autospdf_icp_" + uuid.uuid4().hex[:8]
    with psycopg.connect(url.replace(f"/{atual}", "/postgres", 1), autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{novo}"')
    return url.replace(f"/{atual}", f"/{novo}", 1)


@pytest.fixture(scope="module")
def e(plataforma):
    return plataforma.state.st["e"]


@pytest.fixture(scope="module")
def adm(plataforma):
    return Usuario(plataforma, "admin@teste.local", SENHA_ADMIN)


@pytest.fixture(scope="module")
def pessoa(plataforma, adm):
    r = adm.post("/api/v1/usuarios", json={"nome": "Pessoa Teste", "email": "pessoa@teste.local"})
    return Usuario(plataforma, "pessoa@teste.local", r.json()["senha_inicial"])


@pytest.fixture()
def limpo(e):
    with e.banco.conexao() as c:
        for t in ("icp_raizes", "icp_autoridades", "icp_lcrs", "icp_propostas"):
            c.execute(f"DELETE FROM {t}")
        c.execute("DELETE FROM configuracoes WHERE chave = 'icp_brasil'")


def acoes(e, acao):
    with e.banco.conexao() as c:
        return c.execute("SELECT resultado, detalhe FROM auditoria WHERE acao = %s ORDER BY id", (acao,)).fetchall()


def propor(adm, pacote, conferencia, cadeia="icp"):
    return adm.post("/api/v1/admin/icp/propostas", files={"arquivo": ("pacote.zip", pacote)}, data={"sha512": conferencia, "cadeia": cadeia})


def instalar(adm, mundo):
    r = propor(adm, *sim.pacote_zip(mundo.raiz, mundo.ac1, mundo.ac2))
    assert r.status_code == 201, r.text
    p = r.json()
    a = adm.post(f"/api/v1/admin/icp/propostas/{p['id']}/aceitar", json={"raizes": [x["sha256"] for x in p["raizes"]]})
    assert a.status_code == 200, a.text


def importar_lcr(adm, der):
    return adm.post("/api/v1/admin/icp/lcrs", files={"arquivo": ("lista.crl", der)})


def nucleo_diz(e_, **kw):
    return {"valid": True, "chainValid": False, "trustValid": False, "notExpired": True, "coversEntireDocument": True, "revocationStatus": "not-checked",
            "signerName": e_.cert.subject.rfc4514_string(), "subjectDN": e_.cert.subject.rfc4514_string(), "serialNumber": format(e_.cert.serial_number, "x"), **kw}


def validar(quem, e, pdf, titulares, **params):
    e.stirling.lista = [nucleo_diz(t) for t in titulares]
    v = quem.enviar("a.pdf", pdf).json()["versao_atual"]["id"]
    r, t = quem.operar("validar_assinaturas", [v], e.executor(), **params)
    assert t["estado"] == "concluido", t
    return t["resultado"]


def test_atualizacao_recusada_quando_o_sha512_nao_bate(plataforma, adm, e, limpo, mundo):
    pacote, _ = sim.pacote_zip(mundo.raiz)
    r = propor(adm, pacote, hashlib.sha512(b"outro").hexdigest())
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "sha512_divergente"
    assert propor(adm, pacote, "curto").status_code == 422
    s = adm.get("/api/v1/admin/icp").json()
    assert s["raizes"] == [] and s["proposta"] is None
    assert [x["resultado"] for x in acoes(e, "icp.propor_raizes")][-2:] == ["negado", "negado"]


def test_raiz_nova_nao_vale_sozinha_e_so_a_marcada_entra(plataforma, adm, e, limpo, mundo):
    outra = sim.Autoridade("Autoridade Certificadora Raiz Brasileira v96 TESTE")
    r = propor(adm, *sim.pacote_zip(mundo.raiz, outra, mundo.ac1, mundo.ac2))
    p = r.json()
    assert r.status_code == 201 and {x["mudanca"] for x in p["raizes"]} == {"nova"} and p["autoridades_novas"] == 2
    assert all(len(x["sha512"]) == 128 for x in p["raizes"])
    assert adm.get("/api/v1/admin/icp").json()["raizes"] == []                        # proposta ainda não vale
    assert adm.post(f"/api/v1/admin/icp/propostas/{p['id']}/aceitar", json={}).status_code == 422
    assert adm.post(f"/api/v1/admin/icp/propostas/{p['id']}/aceitar", json={"raizes": ["0" * 64]}).status_code == 422
    sha = hashlib.sha256(mundo.raiz.der).hexdigest()
    assert adm.post(f"/api/v1/admin/icp/propostas/{p['id']}/aceitar", json={"raizes": [sha]}).status_code == 200
    s = adm.get("/api/v1/admin/icp").json()
    assert [x["sha256"] for x in s["raizes"]] == [sha] and s["proposta"] is None and s["autoridades"] == 2
    assert adm.post(f"/api/v1/admin/icp/propostas/{p['id']}/aceitar", json={"raizes": [sha]}).status_code == 409
    d = acoes(e, "icp.aceitar_raizes")[-1]["detalhe"]
    assert d["aceitas"] == [sha] and d["nao_aceitas"] == 1
    # atualização seguinte: diz o que já estava e o que saiu do pacote
    p2 = propor(adm, *sim.pacote_zip(outra)).json()
    assert [x["mudanca"] for x in p2["raizes"]] == ["nova"] and [x["sha256"] for x in p2["fora_do_pacote"]] == [sha]
    assert adm.post(f"/api/v1/admin/icp/propostas/{p2['id']}/recusar", json={}).status_code == 200
    assert len(adm.get("/api/v1/admin/icp").json()["raizes"]) == 1


def test_raizes_revogadas_ficam_fora_da_confianca(plataforma, adm, e, limpo, mundo):
    v8 = sim.Autoridade("Autoridade Certificadora Raiz Brasileira v8")
    p = propor(adm, *sim.pacote_zip(mundo.raiz, v8)).json()
    r8 = next(x for x in p["raizes"] if x["nome"].endswith("v8"))
    assert r8["mudanca"] == "revogada" and "18/12/2018" in r8["motivo"]
    todas = [x["sha256"] for x in p["raizes"]]
    assert adm.post(f"/api/v1/admin/icp/propostas/{p['id']}/aceitar", json={"raizes": todas}).status_code == 422
    assert adm.post(f"/api/v1/admin/icp/propostas/{p['id']}/aceitar", json={"raizes": [x for x in todas if x != r8["sha256"]]}).status_code == 200
    guardada = next(x for x in adm.get("/api/v1/admin/icp").json()["raizes"] if x["nome"].endswith("v8"))
    assert guardada["situacao"] == "revogada"
    assert adm.post(f"/api/v1/admin/icp/raizes/{guardada['id']}/situacao", json={"situacao": "confiavel"}).status_code == 409


def test_raiz_vencida_fica_guardada_para_datas_passadas(plataforma, adm, limpo, mundo):
    velha = sim.Autoridade("Autoridade Certificadora Raiz Brasileira v90 TESTE", de=-5000, ate=-100)
    p = propor(adm, *sim.pacote_zip(velha)).json()
    assert p["raizes"][0]["vencida"] is True
    assert adm.post(f"/api/v1/admin/icp/propostas/{p['id']}/aceitar", json={"raizes": [p["raizes"][0]["sha256"]]}).status_code == 200


def test_cadeia_trocada_e_recusada(plataforma, adm, limpo, mundo):
    """A raiz do gov.br nunca entra como ICP-Brasil, nem o contrário."""
    r = propor(adm, *sim.pacote_p7b(mundo.gov_raiz, mundo.gov))
    assert r.status_code == 422 and r.json()["erro"]["codigo"] == "cadeia_trocada"
    assert propor(adm, *sim.pacote_zip(mundo.raiz), cadeia="govbr").status_code == 422
    assert propor(adm, *sim.pacote_p7b(mundo.gov_raiz, mundo.gov), cadeia="govbr").status_code == 201


def test_so_a_administracao_da_instalacao_mexe(plataforma, adm, pessoa, limpo, mundo, e):
    pacote, h = sim.pacote_zip(mundo.raiz)
    assert pessoa.get("/api/v1/admin/icp").status_code == 403 and propor(pessoa, pacote, h).status_code == 403
    assert pessoa.post("/api/v1/admin/icp/configuracao", json={"internet": True}).status_code == 403
    k = adm.post("/api/v1/chaves-api", json={"nome": "robo", "escopos": ["arquivos:ler", "admin"]})
    assert k.status_code == 201, k.text       # chave de API, mesmo de quem administra, não muda a confiança: exige login
    r = TestClient(plataforma).post("/api/v1/admin/icp/configuracao", json={"internet": True}, headers={"Authorization": f"Bearer {k.json()['chave']}"})
    assert r.status_code == 403
    assert TestClient(plataforma).get("/api/v1/admin/icp").status_code == 401


def test_validar_na_plataforma_com_lcr_importada(plataforma, adm, pessoa, e, limpo, mundo, titular, assinado):
    r = validar(pessoa, e, assinado, [titular])
    assert r["assinaturas"][0]["icp"]["resultado"] == "incompleta" and "ICP-Brasil" in r["aviso"] and "validar.iti.gov.br" in r["aviso"]
    instalar(adm, mundo)
    r = validar(pessoa, e, assinado, [titular])
    assert "revogação não conferida" in r["assinaturas"][0]["icp"]["conclusao"].lower()
    for d in mundo.lcrs():
        assert importar_lcr(adm, d).status_code == 201
    r = validar(pessoa, e, assinado, [titular])
    a = r["assinaturas"][0]
    assert r["total"] == 1 and a["icp"]["resultado"] == "icp_brasil" and a["valida"] is True
    assert importar_lcr(adm, mundo.estranha.lcr()).status_code == 422 and importar_lcr(adm, b"nada").status_code == 422
    assert importar_lcr(adm, mundo.ac2.lcr(chave=sim.nova_chave())).status_code == 422
    lista = adm.get("/api/v1/admin/icp").json()["lcrs"]
    assert len(lista) == 3 and {x["origem"] for x in lista} == {"arquivo"}
    assert adm.delete(f"/api/v1/admin/icp/lcrs/{lista[0]['id']}").status_code == 200


def test_assinatura_que_o_nucleo_nao_leu_continua_sendo_uma_so(plataforma, adm, pessoa, e, limpo, mundo):
    """Num PDF adulterado, o núcleo responde só o erro, sem certificado nem número de série (resposta real da versão 3.6.2)."""
    pdf = sim.assinar(mundo.ac2.emitir("SEGUNDA"), sim.assinar(mundo.ac2.emitir("PRIMEIRA")), campo="Assinatura2")
    do_nucleo = [{"valida": False, "numero_serie": None, "erro": "message-digest attribute value does not match calculated value"},
                 {"valida": True, "numero_serie": icp_brasil.conferir(pdf, [], [], Fontes())[1]["certificado"]}]
    r = icp_guarda.relatorio(e.banco, None, pdf, do_nucleo, False)
    assert r["total"] == 2 and [a["icp"]["titular"]["nome"] for a in r["assinaturas"]] == ["PRIMEIRA", "SEGUNDA"]


def test_relatorio_nao_vaza_cpf_que_vem_do_nucleo(plataforma, adm, pessoa, e, limpo, mundo):
    t = mundo.ac2.emitir(f"FULANA DE TESTE:{CPF}")
    pdf = sim.assinar(t)
    assert CPF not in json.dumps(validar(pessoa, e, pdf, [t]), ensure_ascii=False)
    com = validar(pessoa, e, pdf, [t], mostrar_cpf=True)
    assert "123.456.789-09" in json.dumps(com, ensure_ascii=False)


def test_cada_resposta_vai_para_a_assinatura_certa(plataforma, adm, pessoa, e, limpo, mundo, titular):
    instalar(adm, mundo)
    fora = mundo.estranha.emitir("DE FORA")
    pdf = sim.assinar(fora, sim.assinar(titular, campo="A"), campo="B")
    r = validar(pessoa, e, pdf, [fora, titular])          # o núcleo devolve noutra ordem
    assert ["DE FORA" in a["titular"] for a in r["assinaturas"]] == [a["icp"]["resultado"] == "outra_cadeia" for a in r["assinaturas"]]
    r = validar(pessoa, e, pdf, [titular])                # o núcleo viu menos: nada some
    assert r["total"] == 2


def test_falha_na_conferencia_nao_vira_resultado_bom(plataforma, adm, pessoa, e, limpo, titular, assinado, monkeypatch):
    def quebra(*a, **k):
        raise RuntimeError("biblioteca quebrou")
    monkeypatch.setattr(icp_brasil, "conferir", quebra)
    r = validar(pessoa, e, assinado, [titular])
    assert r["assinaturas"][0]["icp"]["resultado"] == "incompleta" and "biblioteca" not in json.dumps(r)


def test_internet_nasce_desligada_e_so_busca_quando_ligada(plataforma, adm, pessoa, e, limpo, mundo, titular, assinado):
    instalar(adm, mundo)
    s = adm.get("/api/v1/admin/icp").json()
    assert s["internet"] == {"disponivel": True, "ligada": False, "enderecos": [*LIBERADOS, "acraiz.icpbrasil.gov.br"]} or s["internet"]["ligada"] is False
    Repositorio.vistos.clear()
    validar(pessoa, e, assinado, [titular])
    assert Repositorio.vistos == [] and adm.post("/api/v1/admin/icp/propostas/buscar", json={"pacote": "vigente"}).status_code == 409
    assert adm.post("/api/v1/admin/icp/configuracao", json={"internet": True}).status_code == 200
    r = validar(pessoa, e, assinado, [titular])
    assert r["assinaturas"][0]["icp"]["resultado"] == "icp_brasil" and len(Repositorio.vistos) == 3
    assert validar(pessoa, e, assinado, [titular])["assinaturas"][0]["icp"]["resultado"] == "icp_brasil" and len(Repositorio.vistos) == 3   # usou as guardadas
    assert {x["origem"] for x in adm.get("/api/v1/admin/icp").json()["lcrs"]} == {"internet"}
    assert acoes(e, "icp.configurar")[-1]["detalhe"] == {"internet": True, "internet_antes": False}
    enviado = json.dumps([(h, p, c) for h, p, c in Repositorio.vistos])
    assert "a.pdf" not in enviado and CPF not in enviado and "FULANA" not in enviado


def test_lista_guardada_e_achada_com_o_nome_em_outra_escrita(plataforma, adm, e, limpo, mundo):
    instalar(adm, mundo)
    fontes = icp_guarda.FontesDaInstalacao(e.banco, None, False)
    assert importar_lcr(adm, mundo.ac1.lcr(emissor=sim.noutra_escrita(mundo.ac1.cert.subject))).status_code == 201
    assert len(fontes.guardadas(mundo.ac1.cert)) == 1
    # a que uma versão anterior guardou, com a chave pelos bytes do nome, continua servindo
    assert importar_lcr(adm, mundo.ac2.lcr()).status_code == 201
    with e.banco.conexao() as c:
        c.execute("UPDATE icp_lcrs SET emissor = %s WHERE emissor_nome = %s",
                  (hashlib.sha256(mundo.ac2.cert.subject.public_bytes()).hexdigest(), icp_brasil.nome_de(mundo.ac2.cert.subject)))
    assert len(fontes.guardadas(mundo.ac2.cert)) == 1


def test_lcr_da_internet_sai_ao_vencer_e_a_importada_fica(plataforma, adm, e, limpo, mundo):
    instalar(adm, mundo)
    assert importar_lcr(adm, mundo.ac1.lcr(de=-20, ate=-10)).status_code == 201
    with e.banco.conexao() as c:
        icp_guarda.guardar_lcr(c, mundo.ac2.lcr(de=-20, ate=-10), "internet", mundo.ac2.url)
        icp_guarda.limpar_vencidas(c)
        assert [r["origem"] for r in c.execute("SELECT origem FROM icp_lcrs").fetchall()] == ["arquivo"]


def test_atualizar_raizes_pela_internet_ainda_pede_confirmacao(plataforma, adm, e, limpo, mundo, monkeypatch):
    pacote, h = sim.pacote_zip(mundo.raiz, mundo.ac1, mundo.ac2)
    monkeypatch.setitem(Repositorio.conteudo, "/pacote.zip", pacote)
    monkeypatch.setitem(Repositorio.conteudo, "/pacote.txt", h.encode())
    monkeypatch.setitem(icp_rede.PACOTES, "vigente", ("http://lcr.icp-teste.com.br/pacote.zip", "http://lcr.icp-teste.com.br/pacote.txt"))
    assert adm.post("/api/v1/admin/icp/configuracao", json={"internet": True}).status_code == 200
    r = adm.post("/api/v1/admin/icp/propostas/buscar", json={"pacote": "vigente"})
    assert r.status_code == 201 and r.json()["origem"] == "internet" and adm.get("/api/v1/admin/icp").json()["raizes"] == []
    monkeypatch.setitem(Repositorio.conteudo, "/pacote.txt", b"0" * 128)
    assert adm.post("/api/v1/admin/icp/propostas/buscar", json={"pacote": "vigente"}).status_code == 422
    assert adm.post("/api/v1/admin/icp/propostas/buscar", json={"pacote": "http://x"}).status_code == 422


def test_api_e_mcp_devolvem_os_mesmos_dados(plataforma, adm, pessoa, e, limpo, mundo, titular, assinado):
    instalar(adm, mundo)
    e.stirling.lista = [nucleo_diz(titular)]
    v = pessoa.enviar("a.pdf", assinado).json()["versao_atual"]["id"]
    r, t = pessoa.operar("validar_assinaturas", [v], e.executor())
    chave = pessoa.post("/api/v1/chaves-api", json={"nome": "robo", "escopos": ["arquivos:ler", "operacoes:executar"]}).json()["chave"]
    c, h = TestClient(plataforma), {"Authorization": "Bearer " + chave}
    assert c.get(f"/api/v1/trabalhos/{r.json()['id']}", headers=h).json()["resultado"] == t["resultado"]
    m = c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                        "params": {"name": "consultar_trabalho", "arguments": {"trabalho_id": r.json()["id"]}}}).json()
    assert json.loads(m["result"]["content"][0]["text"])["resultado"] == t["resultado"]


# ------------------------------------------------------------------ instalação
def test_lista_de_trabalhos_nao_esconde_assinatura_com_problema():
    """Em lote, “Concluído, 1 assinatura analisada” parecia um bom resultado para um PDF adulterado."""
    from test_z_fila_de_imagens import PREPARO, _node

    _node(PREPARO + """
const { resumoTrabalho, pedeAtencao } = await import(web + "base.js");
const t = (...rs) => ({ estado: "concluido", resultado: { total: rs.length, assinaturas: rs.map((r) => (r ? { icp: { resultado: r } } : {})) } });
assert.equal(resumoTrabalho(t("icp_brasil", "com_problema", "icp_brasil")), "Com problema: 1 · ICP-Brasil: 2");
assert.ok(pedeAtencao(t("icp_brasil", "com_problema")) && !pedeAtencao(t("icp_brasil", "incompleta", "govbr")));
assert.equal(resumoTrabalho(t("")), "1 assinatura analisada");   // relatório de antes da ADR 84
assert.equal(resumoTrabalho(t()), "0 assinaturas analisadas");
assert.ok(pedeAtencao({ resultado: { estado: "indicios" } }) && !pedeAtencao({ resultado: { estado: "sem_indicios" } }) && !pedeAtencao({}));
""")


def test_compose_isola_o_servico_e_nasce_desligado():
    import yaml

    s = yaml.safe_load((RAIZ / "compose.icp-brasil.yaml").read_text(encoding="utf-8"))
    icp = s["services"]["icp"]
    assert icp["read_only"] is True and icp["cap_drop"] == ["ALL"] and "volumes" not in icp and icp["secrets"] == ["icp_token"]
    assert s["networks"]["icp"]["internal"] is True and "interna" not in icp["networks"]
    for quem in ("plataforma", "trabalhador"):
        assert "icp" in s["services"][quem]["networks"] and "saida_icp" not in s["services"][quem]["networks"]
    base = yaml.safe_load((RAIZ / "compose.yaml").read_text(encoding="utf-8"))
    for quem in ("plataforma", "trabalhador"):
        assert set(base["services"][quem]["networks"]) <= set(s["services"][quem]["networks"])
    assert "icp" not in base["services"] and "AUTOSPDF_URL_ICP" not in (RAIZ / "compose.yaml").read_text(encoding="utf-8")
    assert "icp_token.txt" in (RAIZ / "scripts" / "gerar-segredos.sh").read_text(encoding="utf-8")
