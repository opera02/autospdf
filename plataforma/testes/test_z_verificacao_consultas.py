"""O serviço que consulta as fontes oficiais (VER-01, ADR 92), contra uma internet de mentira neste computador.

O que se prova: só sai o que está na lista (site, caminho e método), também nos desvios; recusa do site é respeitada, com repouso; o
serviço só aceita pedido com chave e com campos fechados; o que se guarda não diz o que o escritório pesquisa; e as leis voltam com o
texto vigente, a revogação e o veto certos, sem confundir "não achei" com "não consegui olhar"."""
from __future__ import annotations

import gzip
import json
import re
import socket
import ssl
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from autospdf.consultas import cliente, leis, servico
from autospdf.consultas import rede as modulo_rede
from autospdf.consultas.guarda import Guarda
from autospdf.consultas.rede import ErroConsulta, Fonte, Rede, Regra
from consultas_simuladas import CDC, CPC, CPC73, NORMAS, PUBLICO, SENADO, TEXTO_CDC, Internet, Pronta, dispositivo
from consultas_simuladas import leis as leis_simuladas

TOKEN = "token-de-teste-com-mais-de-24-letras"
PROCESSO = "0001234-55.2020.8.99.0001"


class Relogio:
    def __init__(self) -> None:
        self.agora, self.dormidas = 1000.0, []

    def __call__(self) -> float:
        return self.agora

    def dormir(self, s: float) -> None:
        self.dormidas.append(round(s, 3))
        self.agora += s


@pytest.fixture()
def internet():
    i = Internet()
    yield i
    i.fechar()


@pytest.fixture()
def relogio():
    return Relogio()


def _regras(*caminhos: str, host: str = "fonte.teste", **kw) -> dict[str, Regra]:
    return {host: Regra(tuple(re.compile(c) for c in caminhos or (r"/livre(?:/[a-z-]+)*",)), **({"pausa_s": 0.0} | kw))}


def _codigo(f, *a, **k) -> str:
    with pytest.raises(ErroConsulta) as e:
        f(*a, **k)
    return e.value.codigo


# ------------------------------------------------------------------ rede
def test_pede_e_devolve_a_resposta_sem_imitar_navegador(internet):
    internet.rota("GET", "fonte.teste", "/livre", Pronta(gzip.compress(b"ola"), "text/plain; charset=utf-8", 200,
        (("Content-Encoding", "gzip"), ("X-Um", "1"), ("Set-Cookie", "a=1"))))
    r = internet.rede(_regras()).pedir("GET", "https://fonte.teste/livre?q=1", aceita="text/plain")
    assert (r.status, r.tipo, r.dados, r.cabecalhos["x-um"]) == (200, "text/plain", b"ola", "1") and "set-cookie" not in r.cabecalhos
    p = internet.pedidos[0]
    assert p.consulta == {"q": ["1"]} and p.cabecalhos["User-Agent"] == "Mozilla/5.0 (compatible; conferencia-de-citacoes/1.0)"      # o tribunal não precisa saber qual sistema o escritório usa
    assert set(p.cabecalhos) == {"Host", "User-Agent", "Accept", "Accept-Encoding", "Accept-Language", "Connection"}


@pytest.mark.parametrize("url", [
    "https://outra.teste/livre", "http://fonte.teste/livre", "https://fonte.teste/fechado", "https://fonte.teste/livre/../fechado", "https://fonte.teste/livre/%2e%2e/fechado",
    "https://fonte.teste//livre", "https://fonte.teste/livre%2Ffechado", "https://fonte.teste/livre%5cfechado", "https://fonte.teste:8443/livre", "https://ana:x@fonte.teste/livre",
    "https://fonte.teste.mal.teste/livre", "https://127.0.0.1/livre", "https://169.254.169.254/livre", "file:///etc/passwd", "https://fonte.teste/livre\r\nX: 1", "",
    "https://fonte.teste/livre/x\n"])
def test_endereco_fora_da_lista_nao_sai(url):
    def proibido(*a, **k):
        raise AssertionError("não podia nem procurar o nome")
    assert _codigo(Rede(_regras(), resolver=proibido, conectar=proibido).pedir, "GET", url) == "pedido_invalido"


def test_metodo_fora_da_regra_nao_sai(internet):
    assert _codigo(internet.rede(_regras()).pedir, "POST", "https://fonte.teste/livre", json={}) == "pedido_invalido"
    assert _codigo(internet.rede(_regras()).pedir, "GET", "https://fonte.teste/livre", json={}) == "pedido_invalido"
    assert internet.pedidos == []


def test_a_regra_pode_fixar_a_consulta(internet):
    internet.rota("GET", "fonte.teste", "/x.php", {"ok": 1})
    rede = internet.rede(_regras(r"/x\.php\?acao=listar"))
    assert rede.pedir("GET", "https://fonte.teste/x.php?acao=listar").status == 200
    for url in ("https://fonte.teste/x.php?acao=apagar", "https://fonte.teste/x.php", "https://fonte.teste/x.php?acao=listar&acao=apagar"):
        assert _codigo(rede.pedir, "GET", url) == "pedido_invalido"


@pytest.mark.parametrize("ip", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "168.63.129.16", "::1", "::ffff:10.0.0.5"])
def test_nome_que_aponta_para_a_rede_interna_nao_e_aberto(internet, ip):
    internet.nomes["fonte.teste"] = [PUBLICO, ip]
    assert _codigo(internet.rede(_regras()).pedir, "GET", "https://fonte.teste/livre") == "indisponivel" and internet.pedidos == []


def test_sem_https_so_com_a_conexao_simulada():
    with pytest.raises(ValueError):
        Rede({}, so_https=False)


def test_certificado_que_ninguem_garante_e_recusado(internet, tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import datetime as dt
    chave, nome, agora = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fonte.teste")]), dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key()).serial_number(1).not_valid_before(agora - dt.timedelta(days=1))
            .not_valid_after(agora + dt.timedelta(days=1)).add_extension(x509.SubjectAlternativeName([x509.DNSName("fonte.teste")]), False).sign(chave, hashes.SHA256()))
    (tmp_path / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM) + chave.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto.load_cert_chain(tmp_path / "c.pem")
    internet.rota("GET", "fonte.teste", "/livre", {})
    internet.servidor.socket = contexto.wrap_socket(internet.servidor.socket, server_side=True)
    rede = Rede(_regras(), resolver=internet.resolver, conectar=internet.conectar)
    with pytest.raises(ErroConsulta) as e:
        rede.pedir("GET", "https://fonte.teste/livre")
    assert e.value.codigo == "indisponivel" and "certificado" in e.value.mensagem and internet.pedidos == []


def _para(destino: str, status: int = 302) -> Pronta:
    return Pronta(b"", "text/html", status, (("Location", destino),))


@pytest.mark.parametrize("destino", ["https://outra.teste/livre", "/fechado", "http://169.254.169.254/", "https://interno.teste/livre", "/livre/%2e%2e/fechado",
    "file:///etc/passwd", "http://[x"])
def test_desvio_para_fora_da_lista_para_ali(internet, destino):
    internet.rota("GET", "fonte.teste", "/livre", _para(destino))
    internet.rota("GET", "fonte.teste", "/fechado", {})
    internet.nomes |= {"outra.teste": [PUBLICO], "interno.teste": ["10.0.0.5"]}
    regras = _regras() | _regras(host="interno.teste")
    assert _codigo(internet.rede(regras).pedir, "GET", "https://fonte.teste/livre") == "indisponivel"
    assert [p.caminho for p in internet.pedidos] == ["/livre"]


def test_desvio_dentro_da_lista_e_seguido_e_nao_leva_a_autorizacao_a_outro_site(internet):
    internet.rota("GET", "fonte.teste", "/livre", _para("https://irma.teste/livre/b"))
    internet.rota("GET", "irma.teste", "/livre/b", {"ok": 1})
    r = internet.rede(_regras() | _regras(host="irma.teste")).pedir("GET", "https://fonte.teste/livre", autorizacao="APIKey segredo")
    assert json.loads(r.dados) == {"ok": 1} and internet.pedidos[0].cabecalhos["Authorization"] == "APIKey segredo"
    assert "Authorization" not in internet.pedidos[1].cabecalhos and "Referer" not in internet.pedidos[1].cabecalhos


def test_desvio_sem_fim_para(internet):
    internet.rota("GET", "fonte.teste", "/livre", _para("/livre"))
    assert _codigo(internet.rede(_regras()).pedir, "GET", "https://fonte.teste/livre") == "indisponivel" and len(internet.pedidos) == 4


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_post_nao_segue_desvio(internet, status):
    internet.rota("POST", "fonte.teste", "/livre", _para("/livre/b", status))
    rede = internet.rede(_regras(metodos=frozenset({"GET", "POST"})))
    assert _codigo(rede.pedir, "POST", "https://fonte.teste/livre", formulario={"a": "1"}) == "indisponivel" and len(internet.pedidos) == 1


def test_formulario_vai_na_codificacao_do_site_e_json_em_utf8(internet):
    internet.rota("POST", "fonte.teste", "/livre", {})
    rede = internet.rede(_regras(metodos=frozenset({"POST"})))
    rede.pedir("POST", "https://fonte.teste/livre", formulario={"q": "ação", "t[]": ["1", "2"]}, codificacao="iso-8859-1")
    rede.pedir("POST", "https://fonte.teste/livre", json={"q": "ação"})
    a, b = internet.pedidos
    assert a.corpo == b"q=a%E7%E3o&t%5B%5D=1&t%5B%5D=2" and a.cabecalhos["Content-Type"] == "application/x-www-form-urlencoded"
    assert json.loads(b.corpo) == {"q": "ação"} and b.cabecalhos["Content-Type"] == "application/json"
    assert _codigo(rede.pedir, "POST", "https://fonte.teste/livre", formulario={"q": "\u4e2d"}, codificacao="iso-8859-1") == "pedido_invalido"


def test_cookies_ficam_na_sessao_e_no_site_que_os_deu(internet):
    internet.rota("GET", "fonte.teste", "/livre", Pronta(b"", "text/html", 200, (("Set-Cookie", "JSESSIONID=abc; Path=/; Domain=.teste"), ("Set-Cookie", "ruim=a\tb"))))
    internet.rota("GET", "irma.teste", "/livre", {})
    rede = internet.rede(_regras() | _regras(host="irma.teste"))
    s = rede.sessao()
    for r, url in ((s, "fonte"), (s, "fonte"), (s, "irma"), (rede.sessao(), "fonte"), (rede, "fonte"), (rede, "fonte")):
        r.pedir("GET", f"https://{url}.teste/livre")
    assert [p.cabecalhos.get("Cookie") for p in internet.pedidos] == [None, "JSESSIONID=abc", None, None, None, None]


def test_pausa_entre_pedidos_ao_mesmo_site_vale_para_todas_as_sessoes(internet, relogio):
    internet.rota("GET", "fonte.teste", "/livre", {})
    internet.rota("GET", "irma.teste", "/livre", {})
    rede = internet.rede(_regras(pausa_s=10.0) | _regras(host="irma.teste", pausa_s=10.0), relogio=relogio, dormir=relogio.dormir)
    rede.pedir("GET", "https://fonte.teste/livre")
    rede.pedir("GET", "https://irma.teste/livre")
    assert relogio.dormidas == []
    rede.sessao().pedir("GET", "https://fonte.teste/livre")
    assert relogio.dormidas == [10.0]


def test_pausa_vale_tambem_no_desvio(internet, relogio):
    internet.rota("GET", "fonte.teste", "/livre", _para("/livre/b"))
    internet.rota("GET", "fonte.teste", "/livre/b", {})
    internet.rede(_regras(pausa_s=10.0), relogio=relogio, dormir=relogio.dormir).pedir("GET", "https://fonte.teste/livre")
    assert relogio.dormidas == [10.0]


def test_espera_longa_demais_vira_ocupado(internet, relogio):
    internet.rota("GET", "fonte.teste", "/livre", {})
    rede = internet.rede(_regras(pausa_s=70.0), relogio=relogio, dormir=relogio.dormir)
    rede.pedir("GET", "https://fonte.teste/livre")
    assert _codigo(rede.pedir, "GET", "https://fonte.teste/livre") == "ocupado" and relogio.dormidas == [] and len(internet.pedidos) == 1


def test_consulta_com_prazo_desiste_de_esperar_a_vez(internet, relogio):
    internet.rota("GET", "fonte.teste", "/livre", {})
    rede = internet.rede(_regras(pausa_s=10.0), relogio=relogio, dormir=relogio.dormir)
    rede.pedir("GET", "https://fonte.teste/livre")
    assert _codigo(rede.com_prazo(5).sessao().pedir, "GET", "https://fonte.teste/livre") == "ocupado"


def test_um_pedido_de_cada_vez_por_site(internet):
    juntos, maximo, trava = 0, 0, threading.Lock()

    def lenta(p):
        nonlocal juntos, maximo
        with trava:
            juntos += 1
            maximo = max(maximo, juntos)
        time.sleep(0.05)
        with trava:
            juntos -= 1
        return {}
    internet.rota("GET", "fonte.teste", "/livre", lenta)
    rede = internet.rede(_regras())
    fios = [threading.Thread(target=rede.pedir, args=("GET", "https://fonte.teste/livre")) for _ in range(5)]
    [f.start() for f in fios]
    [f.join() for f in fios]
    assert maximo == 1 and len(internet.pedidos) == 5


@pytest.mark.parametrize("resposta", [
    Pronta(b"", "text/html", 403), Pronta(b"", "text/html", 401), Pronta(b"", "text/html", 429), Pronta(b"x", "text/html", 503, (("cf-mitigated", "challenge"),)),
    Pronta(b"<html><head><title>Just a moment...</title></head></html>", "text/html"), Pronta(b"<form><div class='g-recaptcha'></div></form>", "text/html")])
def test_recusa_do_site_vira_repouso_e_nao_ha_segunda_tentativa(internet, relogio, resposta):
    internet.rota("GET", "fonte.teste", "/livre", resposta)
    rede = internet.rede(_regras(tentativas=3), relogio=relogio, dormir=relogio.dormir)
    assert _codigo(rede.pedir, "GET", "https://fonte.teste/livre", aceitar=(200, 401, 403)) == "bloqueado"
    internet.rota("GET", "fonte.teste", "/livre", {})
    relogio.agora += 14 * 60
    assert _codigo(rede.sessao().pedir, "GET", "https://fonte.teste/livre") == "bloqueado" and len(internet.pedidos) == 1
    relogio.agora += 61
    assert rede.pedir("GET", "https://fonte.teste/livre").status == 200


def test_repouso_maior_quando_o_site_pede(internet, relogio):
    internet.rota("GET", "fonte.teste", "/livre", Pronta(b"", "text/html", 429, (("Retry-After", "7200"),)))
    with pytest.raises(ErroConsulta) as e:
        internet.rede(_regras(), relogio=relogio).pedir("GET", "https://fonte.teste/livre")
    assert e.value.repouso_s == 7200


def test_pagina_de_resultado_que_fala_de_captcha_nao_e_desafio(internet):
    pagina = "<html><title>Resultado</title><p>O captcha do site do banco.</p><script src='/cdn-cgi/challenge-platform/x.js'></script>" + "<p>ementa</p>" * 5000 + "<div class='g-recaptcha'></div>"
    internet.rota("GET", "fonte.teste", "/livre", pagina)
    assert internet.rede(_regras()).pedir("GET", "https://fonte.teste/livre").status == 200


def test_falha_passageira_e_tentada_de_novo_so_o_que_a_regra_manda(internet):
    vezes = []

    def falha_uma(p):
        vezes.append(1)
        return Pronta(b"", "text/html", 500) if len(vezes) == 1 else {"ok": 1}
    internet.rota("GET", "fonte.teste", "/livre", falha_uma)
    assert _codigo(internet.rede(_regras()).pedir, "GET", "https://fonte.teste/livre") == "indisponivel"
    vezes.clear()
    assert internet.rede(_regras(tentativas=2)).pedir("GET", "https://fonte.teste/livre").status == 200
    internet.pedidos.clear()
    assert _codigo(internet.rede(_regras(tentativas=2)).pedir, "GET", "https://fonte.teste/livre/nao-ha") == "indisponivel" and len(internet.pedidos) == 1


def test_404_so_e_resposta_para_quem_o_espera(internet):
    internet.nomes["fonte.teste"] = [PUBLICO]
    assert internet.rede(_regras()).pedir("GET", "https://fonte.teste/livre", aceitar=(200, 404)).status == 404


def test_resposta_grande_ou_bomba_para_no_limite(internet):
    internet.rota("GET", "fonte.teste", "/livre", Pronta(b"a" * 300_000, "text/plain"))
    internet.rota("GET", "fonte.teste", "/livre/b", Pronta(gzip.compress(b"\0" * 20_000_000), "text/plain", 200, (("Content-Encoding", "gzip"),)))
    rede = internet.rede(_regras())
    assert _codigo(rede.pedir, "GET", "https://fonte.teste/livre", maximo=200_000) == "formato"
    assert _codigo(rede.pedir, "GET", "https://fonte.teste/livre/b", maximo=200_000) == "formato"
    assert len(rede.pedir("GET", "https://fonte.teste/livre", maximo=300_000).dados) == 300_000


def test_parte_de_um_arquivo(internet):
    def parte(p):
        a, b = map(int, p.cabecalhos["Range"].removeprefix("bytes=").split("-"))
        return Pronta(b"0123456789"[a:b + 1], "application/zip", 206, (("Content-Range", f"bytes {a}-{b}/10"),))
    internet.rota("GET", "fonte.teste", "/livre", parte)
    r = internet.rede(_regras()).pedir("GET", "https://fonte.teste/livre", faixa=(2, 4))
    assert (r.status, r.dados, r.cabecalhos["content-range"]) == (206, b"234", "bytes 2-4/10") and internet.pedidos[0].cabecalhos["Accept-Encoding"] == "identity"
    assert _codigo(internet.rede(_regras()).pedir, "GET", "https://fonte.teste/livre", faixa=(4, 2)) == "pedido_invalido"


@pytest.mark.parametrize("adiantado_s", [0, 0.2])
def test_site_que_manda_um_byte_de_cada_vez_nao_segura_o_servico(monkeypatch, adiantado_s):
    """O despertador do sistema pode tocar um instante antes de o relógio marcar o fim, e o motivo continua a ser o tempo."""
    monkeypatch.setattr(modulo_rede.threading, "Timer", lambda s, f, args=(), T=threading.Timer: T(s - adiantado_s, f, args))
    ouvinte = socket.create_server(("127.0.0.1", 0))

    def gotejar():
        s, _ = ouvinte.accept()
        try:
            s.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 1000\r\n\r\n")
            while True:
                s.sendall(b"x")
                time.sleep(0.05)
        except OSError:
            pass
    threading.Thread(target=gotejar, daemon=True).start()
    rede = Rede(_regras(), resolver=lambda h, p, **k: [(2, 1, 6, "", (PUBLICO, p))], so_https=False,
                conectar=lambda ip, porta, prazo: socket.create_connection(ouvinte.getsockname(), timeout=prazo))
    inicio = time.monotonic()
    assert _codigo(rede.com_prazo(0.6).pedir, "GET", "https://fonte.teste/livre") == "tempo_excedido" and time.monotonic() - inicio < 3
    ouvinte.close()


def test_resposta_compactada_que_chega_pela_metade_nao_passa_por_inteira(internet):
    """Sem o tamanho declarado, só o fim da compactação diz que veio tudo. Uma lei cortada pareceria acabar antes."""
    inteira = gzip.compress(b"Art. 1. " * 5000)
    internet.rota("GET", "fonte.teste", "/livre", Pronta(inteira[:len(inteira) // 2], "text/plain", 200, (("Content-Encoding", "gzip"),)))
    assert _codigo(internet.rede(_regras()).pedir, "GET", "https://fonte.teste/livre") == "indisponivel"


# ------------------------------------------------------------------ guarda
def test_guarda_vale_ate_vencer_e_sobrevive_a_reabertura(tmp_path):
    agora = [1000.0]
    g = Guarda(tmp_path, relogio=lambda: agora[0])
    g.gravar("lei:LEI:13105", {"nome": "ação"}, 30)
    g.fechar()
    g = Guarda(tmp_path, relogio=lambda: agora[0])
    agora[0] += 29 * 86400
    assert g.obter("lei:LEI:13105") == {"nome": "ação"} and g.obter("outra") is None
    agora[0] += 2 * 86400
    assert g.obter("lei:LEI:13105") is None
    g.fechar()


def test_guarda_recusa_numero_de_processo():
    g = Guarda(None)
    for chave in (PROCESSO, "processo:" + re.sub(r"\D", "", PROCESSO)):
        with pytest.raises(ValueError):
            g.gravar(chave, {}, 1)


def test_conexao_desfaz_o_que_falhou_no_meio():
    g = Guarda(None)
    with g.conexao() as c:
        c.execute("CREATE TABLE minha (n INTEGER)")
    with pytest.raises(RuntimeError), g.conexao() as c:
        c.execute("INSERT INTO minha VALUES (1)")
        raise RuntimeError
    with g.conexao() as c:
        assert c.execute("SELECT count(*) FROM minha").fetchone() == (0,)


def test_guarda_estragada_e_refeita(tmp_path):
    (tmp_path / "consultas.sqlite").write_bytes(b"isto nao e um banco de dados" * 100)
    g = Guarda(tmp_path)
    g.gravar("a", {"b": 1}, 1)
    assert g.obter("a") == {"b": 1}
    g.fechar()


# ------------------------------------------------------------------ leis
@pytest.fixture()
def oficial(internet, relogio):
    leis_simuladas(internet)
    rede, guarda = internet.rede(leis.ENDERECOS, relogio=relogio, dormir=relogio.dormir), Guarda(None)

    def consultar(fonte: str, **consulta) -> dict:
        f = leis.FONTES[fonte]
        return f.consultar(rede, guarda, f.validar(consulta))
    return consultar


def test_lei_encontrada_com_nome_data_e_urn(oficial):
    r = oficial("lei", tipo="LEI", numero=13105, ano=2015)
    assert r["situacao"] == "encontrado" and r["fonte"]["nome"].startswith("Senado Federal") and re.fullmatch(r"\d{4}-\d\d-\d\d", r["consultado_em"])
    assert r["itens"] == [{"tipo": "LEI", "numero": 13105, "ano": 2015, "data": "2015-03-16", "nome": "Lei nº 13.105 de 16/03/2015", "ementa": "Código de Processo Civil.",
                           "revogada": False, "revogada_por": "", "urn": CPC, "link": f"https://normas.leg.br/?urn={CPC}"}]


def test_lei_revogada_diz_por_qual(oficial):
    i = oficial("lei", tipo="LEI", numero=5869)["itens"][0]
    assert i["revogada"] is True and i["revogada_por"] == "Lei nº 13.105 de 16/03/2015" and i["urn"] == CPC73


def test_ano_errado_nao_e_encontrado_mas_mostra_o_certo(oficial):
    r = oficial("lei", tipo="LEI", numero=13105, ano=2014)
    assert r["situacao"] == "nao_encontrado" and [i["ano"] for i in r["itens"]] == [2015] and "2014" in r["procurado"]


def test_numero_repetido_sem_ano_e_insuficiente(oficial):
    r = oficial("lei", tipo="LEI", numero=13)
    assert r["situacao"] == "insuficiente" and [i["ano"] for i in r["itens"]] == [1891, 1935, 1947] and {i["revogada"] for i in r["itens"]} == {""}
    assert oficial("lei", tipo="LEI", numero=13, ano=1891)["itens"][0]["data"] == "1891-10-20"


def test_lei_que_nao_ha(oficial):
    r = oficial("lei", tipo="LEI", numero=99999)
    assert r["situacao"] == "nao_encontrado" and r["itens"] == [] and "99.999" in r["procurado"]


@pytest.mark.parametrize("consulta", [
    {}, {"tipo": "LEI"}, {"tipo": "lei", "numero": 1}, {"tipo": "LEI", "numero": "1"}, {"tipo": "LEI", "numero": 0}, {"tipo": "LEI", "numero": True},
    {"tipo": "LEI", "numero": 10 ** 9}, {"tipo": "LEI", "numero": 1, "ano": 15}, {"tipo": "LEI", "numero": 1, "x": 1}, {"tipo": "LEI&x=1", "numero": 1}, {"tipo": "CON"}])
def test_consulta_de_lei_mal_formada_nao_sai(consulta):
    assert _codigo(leis.FONTES["lei"].validar, consulta) == "pedido_invalido"


@pytest.mark.parametrize("consulta", [
    {}, {"urn": CPC}, {"urn": CPC, "artigo": ""}, {"urn": CPC, "artigo": "1&x=2"}, {"urn": CPC + "!art1",
        "artigo": "1"}, {"urn": "urn:lex:br;sao.paulo:estadual:lei:1998-12-30;10177", "artigo": "1"},
    {"urn": CPC, "artigo": "1", "paragrafo": "primeiro"}, {"urn": CPC, "artigo": "1", "inciso": "IIII"}, {"urn": CPC, "artigo": "1", "alinea": "A1"}, {"urn": CPC,
        "artigo": "1", "letra": "a"},
    {"urn": CPC, "artigo": "1\n"}, {"urn": CPC, "artigo": 1.5}, {"urn": [CPC], "artigo": "1"}, {"urn": CPC, "artigo": "1", "outro": ""}])
def test_consulta_de_artigo_mal_formada_nao_sai(consulta):
    assert _codigo(leis.FONTES["artigo"].validar, consulta) == "pedido_invalido"


def _item(r: dict) -> dict:
    assert r["situacao"] == "encontrado", r
    return r["itens"][0]


def test_artigo_inteiro_com_a_redacao_vigente(oficial):
    i = _item(oficial("artigo", urn=CPC, artigo="4"))
    assert i["texto"] == "Art. 4º A citação será feita:\nParágrafo único. O disposto no caput não se aplica à tutela provisória."
    assert i["rotulo"] == "art. 4º" and i["situacao"] == "vigente" and i["ultimo_artigo"] == 7 and i["link"].startswith("https://normas.leg.br/?urn=")


def test_artigo_sem_etiquetas_html(oficial):
    assert _item(oficial("artigo", urn=CPC, artigo="1"))["texto"] == "Art. 1º O processo civil será ordenado conforme a Constituição da República."


@pytest.mark.parametrize("partes,rotulo,texto,situacao", [
    ({"artigo": "5", "inciso": "II"}, "art. 5º, II", "II – suprir omissão;\na) de ponto;\nb) de questão;", "vigente"),
    ({"artigo": "5", "inciso": "II", "alinea": "b"}, "art. 5º, II, b", "b) de questão;", "vigente"),
    ({"artigo": "5", "inciso": "III"}, "art. 5º, III", "III – (Revogado)", "revogado"),
    ({"artigo": "5", "paragrafo": "1"}, "art. 5º, § 1º", "§ 1º Os embargos interrompem o prazo.\nI – em qualquer caso;", "vigente"),
    ({"artigo": "5", "paragrafo": "1-A"}, "art. 5º, § 1º-A", "§ 1º-A O juiz ouvirá a outra parte.", "vigente"),
    ({"artigo": "5", "letra": "A"}, "art. 5º-A", "Art. 5º-A. Nas ações de família, o juiz indagará às partes.", "vigente"),
    ({"artigo": "4", "paragrafo": "unico"}, "art. 4º, parágrafo único", "Parágrafo único. O disposto no caput não se aplica à tutela provisória.", "vigente"),
    ({"artigo": "3"}, "art. 3º", "Art. 3º (VETADO).", "vetado")])
def test_dispositivos_da_norma_estruturada(oficial, partes, rotulo, texto, situacao):
    i = _item(oficial("artigo", urn=CPC, **partes))
    assert (i["rotulo"], i["texto"], i["situacao"]) == (rotulo, texto, situacao)


def test_decisao_do_supremo_sobre_o_dispositivo_aparece(oficial):
    assert "Inconstitucionalidade de Parte de Texto" in _item(oficial("artigo", urn=CPC, artigo="7"))["nota"]
    assert _item(oficial("artigo", urn=CPC, artigo="2"))["nota"] == ""


def test_artigo_depois_do_ultimo_e_dispositivo_que_nao_ha(oficial):
    r = oficial("artigo", urn=CPC, artigo="14")          # existe só dentro do art. 6º, como texto de outra lei
    assert (r["situacao"], r["itens"], r["ultimo_artigo"], r["artigo_existe"]) == ("nao_encontrado", [], 7, False)
    r = oficial("artigo", urn=CPC, artigo="5", paragrafo="9")
    assert (r["situacao"], r["ultimo_artigo"], r["artigo_existe"]) == ("nao_encontrado", 7, True) and "art. 5º, § 9º" in r["procurado"]


@pytest.mark.parametrize("partes,lugares", [
    ({"paragrafo": "1", "inciso": "II"}, ["caput"]), ({"paragrafo": "1-A", "inciso": "I"}, ["caput", "§ 1º"]), ({"paragrafo": "1", "inciso": "II", "alinea": "a"}, ["caput"]),
    ({"paragrafo": "1", "inciso": "III"}, []),          # no caput ele foi revogado
    ({"paragrafo": "9", "inciso": "I"}, []), ({"paragrafo": "9"}, []), ({"inciso": "IX"}, [])])
def test_inciso_que_so_existe_em_outro_lugar_do_artigo(oficial, partes, lugares):
    r = oficial("artigo", urn=CPC, artigo="5", **partes)
    assert (r["situacao"], r["tambem_em"]) == ("nao_encontrado", lugares)


def test_resposta_diz_de_quando_e_o_texto_da_fonte(oficial):
    for artigo in ("5", "99"):
        r = oficial("artigo", urn=CPC, artigo=artigo)
        assert r["versao_da_fonte"] == "2026-04-08" and "publicado em 08/04/2026" in r["procurado"]
    assert oficial("artigo", urn=CDC, artigo="1")["versao_da_fonte"] == ""


def test_artigo_com_letra_ausente_avisa_que_a_fonte_pode_estar_atrasada(oficial):
    r = oficial("artigo", urn=CPC, artigo="5", letra="Z")
    assert r["situacao"] == "nao_encontrado" and "pode ser anterior" in r["procurado"]


def test_artigo_de_lei_revogada_nao_sai_como_vigente(oficial):
    """Nem como revogado: isso é da lei, vai à parte, e o normas.leg.br às vezes erra (a Lei de Usura, por exemplo)."""
    r = oficial("artigo", urn=CPC73, artigo="2")
    assert (_item(r)["situacao"], r["norma_revogada"]) == ("", True)
    r = oficial("artigo", urn=CPC, artigo="2")
    assert (_item(r)["situacao"], r["norma_revogada"]) == ("vigente", False)


@pytest.mark.parametrize("partes,texto,situacao", [
    ({"artigo": "1"}, "Art. 1º O presente código estabelece normas de proteção e defesa do consumidor.", "vigente"),
    ({"artigo": "2", "paragrafo": "unico"}, "Parágrafo único. Equipara-se a consumidor a coletividade de pessoas.", "vigente"),
    ({"artigo": "3", "paragrafo": "1", "inciso": "I", "alinea": "a"}, "a) por outro da mesma espécie;", "vigente"),
    ({"artigo": "3", "paragrafo": "1", "inciso": "II"}, "II - (VETADO);", "vetado"),
    ({"artigo": "3", "paragrafo": "2"}, "§ 2º (Revogado pela Lei nº 14.181, de 1º/7/2021)", "revogado"),
    ({"artigo": "3", "letra": "A"}, "Art. 3º-A. Este Capítulo dispõe sobre a prevenção do superendividamento.", "vigente"),
    ({"artigo": "5"}, "Arts. 4º a 6º (Revogados pela Lei nº 14.181, de 1º/7/2021)", "revogado"),
    ({"artigo": "7"}, "Art. 7º Omitir dizeres ou sinais ostensivos sobre a nocividade de produtos:\nPena - Detenção de seis meses a dois anos e multa.", "vigente"),
    ({"artigo": "9"}, "Art. 9º Este código entra em vigor na data de sua publicação.", "vigente")])
def test_dispositivos_tirados_do_texto_compilado(oficial, partes, texto, situacao):
    i = _item(oficial("artigo", urn=CDC, **partes))
    assert (i["texto"], i["situacao"], i["ultimo_artigo"]) == (texto, situacao, 9)


def test_nota_de_redacao_sai_do_texto_do_artigo(oficial):
    assert _item(oficial("artigo", urn=CDC, artigo="3"))["texto"].startswith("Art. 3º Os fornecedores respondem pelos vícios de qualidade.\n§ 1º")


def test_redacao_dada_a_outra_lei_nao_vira_artigo_desta(oficial):
    assert oficial("artigo", urn=CDC, artigo="18")["situacao"] == "nao_encontrado"
    assert oficial("artigo", urn=CDC, artigo="8", paragrafo="9")["situacao"] == "nao_encontrado"


def test_norma_que_a_fonte_nao_tem_e_insuficiente_e_nao_artigo_inexistente(internet, oficial):
    for artigo in ("1", "2"):
        r = oficial("artigo", urn="urn:lex:br:federal:lei:2001-01-01;1", artigo=artigo)
        assert r["situacao"] == "insuficiente" and r["ultimo_artigo"] == ""
    assert len(internet.pedidos) == 1


def test_norma_com_artigos_faltando_nao_prova_que_o_artigo_nao_existe(internet, relogio):
    partes = [dispositivo(CPC, f"art{n}", f"Art. {n}.", None, dispositivo(CPC, f"art{n}_cpt", "", "Texto.")) for n in (1, 40, 90)]
    internet.rota("GET", NORMAS, "/api/public/normas", {"@id": "x", "hasPart": partes})
    f, rede, g = leis.FONTES["artigo"], internet.rede(leis.ENDERECOS, relogio=relogio, dormir=relogio.dormir), Guarda(None)
    assert f.consultar(rede, g, f.validar({"urn": CPC, "artigo": "40"}))["situacao"] == "encontrado"
    r = f.consultar(rede, g, f.validar({"urn": CPC, "artigo": "50"}))
    assert r["situacao"] == "insuficiente" and r["ultimo_artigo"] == ""


def _do_texto(internet, relogio, *linhas: str, **consulta) -> dict:
    internet.rota("GET", NORMAS, f"/api/public/binario/{TEXTO_CDC}/texto", "<html><body>" + "".join(f"<p>{x}</p>" for x in linhas) + "</body></html>")
    f = leis.FONTES["artigo"]
    return f.consultar(internet.rede(leis.ENDERECOS, relogio=relogio, dormir=relogio.dormir), Guarda(None), f.validar({"urn": CDC, **consulta}))


@pytest.mark.parametrize("fim", ["Congresso Nacional, em 10 de setembro, de 1997;176º da Independência e 109º da República.",
                                 "Senado Federal, 29 de março de 1990; 169º da Independência.", "FULANO DE TAL"])
def test_fecho_de_outros_jeitos_mostra_que_a_lei_acabou(internet, relogio, oficial, fim):
    assert _do_texto(internet, relogio, "Art. 1º Primeiro.", "Art. 2º Segundo.", fim, "Beltrano", artigo="3")["ultimo_artigo"] == 2


def test_letra_no_lugar_do_algarismo_e_faixa_com_ponto(internet, relogio, oficial):
    linhas = ("Art. 1º Primeiro.", "Arts. 2. a 9. (Revogados pela Lei nº 1)", "Art. l0. Décimo.", "Art. 11. Fim.", "Brasília, 1 de maio de 1990")
    assert _item(_do_texto(internet, relogio, *linhas, artigo="10"))["texto"] == "Art. 10. Décimo."
    assert _item(_do_texto(internet, relogio, *linhas, artigo="5"))["situacao"] == "revogado"


def test_aspas_que_nunca_fecham_nao_engolem_o_resto_da_lei(internet, relogio, oficial):
    linhas = ("Art. 1º Primeiro.", "Art. 2º O art. 244 do Código passa a vigorar assim:", "\"Art. 244. Deixar de prover:", "Pena - detenção.", "Parágrafo único. Nas mesmas penas.",
              "Art. 3º Terceiro.", "“Art. 9º Outra redação.", "Art. 4º Quarto.", "Brasília, 1 de maio de 1990")
    assert [_item(_do_texto(internet, relogio, *linhas, artigo=n))["texto"] for n in "34"] == ["Art. 3º Terceiro.", "Art. 4º Quarto."]
    r = _do_texto(internet, relogio, *linhas, artigo="244")
    assert (r["situacao"], r["ultimo_artigo"]) == ("nao_encontrado", 4)
    assert _do_texto(internet, relogio, *linhas, artigo="2", paragrafo="unico")["situacao"] == "nao_encontrado"


def test_lei_nunca_alterada_so_tem_a_publicacao_original(internet, relogio):
    urn = "urn:lex:br:federal:lei:1999-12-03;9882"
    internet.rota("GET", NORMAS, "/api/public/normas", {"@id": urn, "sdDatePublished": "2023-09-21", "encoding": {
        "version": "Original", "datePublished": "1999-12-06", "contentUrl": f"https://normas.leg.br/api/binario/{TEXTO_CDC}/texto"}})
    internet.rota("GET", NORMAS, f"/api/public/binario/{TEXTO_CDC}/texto", "<p>Art. 1º Primeiro.</p><p>Art. 2º Segundo.</p><p>Brasília, 3 de dezembro de 1999.</p>")
    f, rede = leis.FONTES["artigo"], internet.rede(leis.ENDERECOS, relogio=relogio, dormir=relogio.dormir)
    r = f.consultar(rede, Guarda(None), f.validar({"urn": urn, "artigo": "2"}))
    assert _item(r)["texto"] == "Art. 2º Segundo." and "publicação original" in _item(r)["nota"] and r["versao_da_fonte"] == "1999-12-06"
    assert _item(r)["original"] is True and _item(r)["situacao"] == ""        # pode ter mudado ou sido revogado depois
    r = f.consultar(rede, Guarda(None), f.validar({"urn": urn, "artigo": "9"}))       # pode ter sido acrescentado depois
    assert (r["situacao"], r["ultimo_artigo"]) == ("insuficiente", "") and "publicação original" in r["procurado"]


def _so_original(internet, relogio, texto: str, **mais) -> dict:
    urn = "urn:lex:br:federal:decreto:1992-11-06;678"
    internet.rota("GET", NORMAS, "/api/public/normas", {"@id": urn, "encoding": {
        "version": "Original", "datePublished": "1992-11-09", "contentUrl": f"https://normas.leg.br/api/binario/{TEXTO_CDC}/texto"}, **mais})
    internet.rota("GET", NORMAS, f"/api/public/binario/{TEXTO_CDC}/texto", texto)
    f = leis.FONTES["artigo"]
    return f.consultar(internet.rede(leis.ENDERECOS, relogio=relogio, dormir=relogio.dormir), Guarda(None), f.validar({"urn": urn, "artigo": "1"}))


def test_decreto_que_promulga_tratado_nao_responde_pelo_artigo_do_tratado(internet, relogio):
    """“Art. 1º do Pacto de São José” é do tratado; o que a fonte separa são os artigos do decreto."""
    texto = "<p>Art. 1º A Convenção será executada.</p><p>Brasília, 6 de novembro de 1992.</p>"
    assert _so_original(internet, relogio, texto, abstract="Dispõe sobre outra coisa.")["situacao"] == "encontrado"
    r = _so_original(internet, relogio, texto, abstract="Promulga a Convenção Americana sobre Direitos Humanos.")
    assert (r["situacao"], r["itens"]) == ("insuficiente", []) and "separado em artigos" in r["procurado"]


def test_norma_sem_artigos_nao_e_falha_da_fonte(internet, relogio):
    r = _so_original(internet, relogio, "<p>DECRETA que as convenções sejam cumpridas.</p><p>Brasília, 24 de janeiro de 1966.</p><p>Artigo Primeiro</p>")
    assert r["situacao"] == "insuficiente" and "separado em artigos" in r["procurado"]
    with pytest.raises(ErroConsulta) as e:
        _so_original(internet, relogio, "<p>Página em manutenção</p>")
    assert e.value.codigo == "formato"


CLT = ("Art. 1º Fica aprovada a Consolidação que a este decreto-lei acompanha.", "Art. 2º Este decreto-lei entra em vigor em 10 de novembro.",
       "Rio de Janeiro, 1 de maio de 1943; 122º da Independência", "Art. 1º Esta Consolidação estatui as normas.", "Art. 2º Considera-se empregador a empresa.",
       "Art. 3º Considera-se empregada toda pessoa física.", "Art. 4o O tempo de serviço efetivo.", "Rio de Janeiro, 1 de maio de 1943.")


def test_lei_aprovada_por_decreto_e_a_que_vale(internet, relogio, oficial):
    r = _do_texto(internet, relogio, *CLT, artigo="1")
    assert "Consolidação estatui" in _item(r)["texto"] and r["ultimo_artigo"] == 4
    assert _item(_do_texto(internet, relogio, *CLT, artigo="4"))["texto"] == "Art. 4o O tempo de serviço efetivo."


def test_numero_seguido_de_artigo_o_nao_perde_a_palavra(internet, relogio, oficial):
    assert _item(_do_texto(internet, relogio, "Art. 1 o juiz decidirá.", "Brasília, 1 de maio de 1990", artigo="1"))["texto"] == "Art. 1 o juiz decidirá."


def test_redacao_de_outra_lei_sem_aspas_nao_vira_artigo_desta(internet, relogio, oficial):
    linhas = ("Art. 1º Primeiro.", "Art. 2º A Lei nº 1 passa a vigorar com esta redação:", "Art. 155. Texto da outra.", "§ 7º Da outra.", "Art. 3º Terceiro.",
        "Brasília, 1 de maio de 1990")
    r = _do_texto(internet, relogio, *linhas, artigo="155")
    assert (r["situacao"], r["ultimo_artigo"]) == ("nao_encontrado", 3)
    assert _do_texto(internet, relogio, *linhas, artigo="2", paragrafo="7")["situacao"] == "nao_encontrado"


@pytest.mark.parametrize("fim", ["", '"Art. 9º Aspas que nunca fecham.'])
def test_norma_sem_fecho_nao_informa_o_ultimo_artigo(internet, relogio, oficial, fim):
    r = _do_texto(internet, relogio, "Art. 1º Primeiro.", "Art. 2º Segundo.", fim, artigo="3")
    assert (r["situacao"], r["ultimo_artigo"]) == ("insuficiente", "") and "até o fim" in r["procurado"]


def test_segunda_consulta_a_mesma_norma_nao_sai(internet, oficial):
    for artigo in ("1", "5", "99"):
        oficial("artigo", urn=CPC, artigo=artigo)
    oficial("lei", tipo="LEI", numero=13105)
    oficial("lei", tipo="LEI", numero=13105, ano=2015)
    assert [p.caminho for p in internet.pedidos] == ["/api/public/normas", "/dadosabertos/legislacao/lista", "/dadosabertos/legislacao/584917"]


@pytest.mark.parametrize("resposta", ["<html>em manutenção</html>", {"outra": "coisa"}, ["x"], Pronta(b"[" * 100_000), Pronta(b"\xff\xfe{")])
def test_resposta_fora_do_formato_nunca_vira_nao_encontrado(internet, relogio, resposta):
    rede = internet.rede(leis.ENDERECOS, relogio=relogio, dormir=relogio.dormir)
    internet.rota("GET", SENADO, "/dadosabertos/legislacao/lista", resposta)
    internet.rota("GET", NORMAS, "/api/public/normas", resposta)
    for fonte, consulta in (("lei", {"tipo": "LEI", "numero": 1}), ("artigo", {"urn": CPC, "artigo": "1"})):
        f = leis.FONTES[fonte]
        assert _codigo(f.consultar, rede, Guarda(None), f.validar(consulta)) == "formato"


def test_texto_compilado_que_mudou_de_forma_e_erro_de_formato(internet, relogio, oficial):
    internet.rota("GET", NORMAS, f"/api/public/binario/{TEXTO_CDC}/texto", "<html><body><p>Página em manutenção</p></body></html>")
    assert _codigo(oficial, "artigo", urn=CDC, artigo="1") == "formato"


def test_texto_muito_longo_e_cortado_com_aviso(internet, relogio):
    partes = [dispositivo(CPC, "art1", "Art. 1º", None, dispositivo(CPC, "art1_cpt", "", "palavra " * 1000))]
    internet.rota("GET", NORMAS, "/api/public/normas", {"@id": "x", "hasPart": partes})
    f = leis.FONTES["artigo"]
    i = f.consultar(internet.rede(leis.ENDERECOS, relogio=relogio, dormir=relogio.dormir), Guarda(None), f.validar({"urn": CPC, "artigo": "1"}))["itens"][0]
    assert len(i["texto"]) <= 3000 and i["texto"].endswith("…") and i["texto_cortado"] is True


# ------------------------------------------------------------------ serviço e cliente
@pytest.fixture()
def no_ar(internet, relogio, monkeypatch):
    leis_simuladas(internet)
    monkeypatch.setenv("AUTOSPDF_CONSULTAS_TOKEN", TOKEN)
    monkeypatch.delenv("AUTOSPDF_CONSULTAS_TOKEN_ARQUIVO", raising=False)
    monkeypatch.delenv("AUTOSPDF_CONSULTAS_PASTA", raising=False)
    abertos = []

    def subir(fontes: dict | None = None, **kw) -> str:
        monkeypatch.setattr(servico, "todas_as_fontes", lambda: (fontes or leis.FONTES, leis.ENDERECOS))
        s = servico.criar_servidor(0, "127.0.0.1", **({"rede": internet.rede(leis.ENDERECOS, relogio=relogio, dormir=relogio.dormir)} | kw))
        threading.Thread(target=s.serve_forever, args=(0.02,), daemon=True).start()
        abertos.append(s)
        return f"http://127.0.0.1:{s.server_address[1]}"
    yield subir
    for s in abertos:
        s.shutdown()
        s.server_close()


def _postar(url: str, corpo, token: str = TOKEN) -> httpx.Response:
    return httpx.post(url + "/consultar", content=corpo if isinstance(corpo, bytes) else json.dumps(corpo), headers={"X-Consultas-Token": token}, timeout=20)


def test_servico_consulta_pelo_cliente(no_ar):
    c = cliente.cliente(SimpleNamespace(url_consultas=no_ar(), extras={"token_consultas": TOKEN}))
    assert c.consultar("lei", {"tipo": "LEI", "numero": 13105})["itens"][0]["urn"] == CPC
    assert c.consultar("artigo", {"urn": CPC, "artigo": "2"})["itens"][0]["situacao"] == "vigente"
    f = {x["id"]: x for x in c.fontes()}
    assert set(f) == {"lei", "artigo"} and f["lei"]["situacao"] == "respondeu" and f["lei"]["ultima_resposta"] and f["lei"]["endereco"].startswith("https://")
    assert cliente.cliente(SimpleNamespace(url_consultas="", extras={})) is None


def test_a_administracao_ve_todos_os_sites_que_o_servico_abre(monkeypatch):
    """O link da fonte é a página para a pessoa, e nem sempre é o endereço perguntado: o do CNJ não é. O DataJud só entra com a chave."""
    fontes, enderecos = servico.todas_as_fontes()
    sites = lambda: {s for f in servico._Quadro(fontes).como_lista() for s in f["sites"]}  # noqa: E731
    monkeypatch.delenv("AUTOSPDF_DATAJUD_CHAVE", raising=False)
    assert sites() == set(enderecos) - {"api-publica.datajud.cnj.jus.br"}
    monkeypatch.setenv("AUTOSPDF_DATAJUD_CHAVE", "chave-de-teste")
    assert sites() == set(enderecos)


def test_resposta_guardada_nao_diz_que_a_fonte_esta_de_pe(no_ar, internet):
    c = cliente.ClienteConsultas(no_ar(), TOKEN)
    situacao = lambda: next(x["situacao"] for x in c.fontes() if x["id"] == "lei")  # noqa: E731
    cpc = {"tipo": "LEI", "numero": 13105}
    c.consultar("lei", cpc)
    assert situacao() == "respondeu"
    internet.rotas.clear()                                  # a fonte sai do ar
    with pytest.raises(cliente.Indisponivel):
        c.consultar("lei", {"tipo": "LEI", "numero": 1})
    assert c.consultar("lei", cpc)["situacao"] == "encontrado" and situacao() == "indisponivel"


def test_testar_vai_a_fonte_mesmo_com_a_resposta_guardada(no_ar, internet):
    c = cliente.ClienteConsultas(no_ar(), TOKEN)
    cpc = {"tipo": "LEI", "numero": 13105}
    c.consultar("lei", cpc)
    internet.pedidos.clear()
    assert c.testar("lei", cpc)["situacao"] == "encontrado" and internet.pedidos
    internet.rotas.clear()
    with pytest.raises(cliente.Indisponivel):
        c.testar("lei", cpc)
    assert c.consultar("lei", cpc)["situacao"] == "encontrado"          # o teste não mexe no que está guardado


def test_servico_exige_a_chave(no_ar, internet):
    url = no_ar()
    assert _postar(url, {"fonte": "lei", "consulta": {"tipo": "LEI", "numero": 1}}, "errada").status_code == 401 and httpx.get(url + "/fontes").status_code == 401
    assert httpx.get(url + "/saude").json() == {"estado": "ok"} and httpx.get(url + "/outra").status_code == 404 and internet.pedidos == []


@pytest.mark.parametrize("token", ["", "curto"])
def test_servico_nao_sobe_sem_chave_boa(monkeypatch, token):
    monkeypatch.delenv("AUTOSPDF_CONSULTAS_TOKEN_ARQUIVO", raising=False)
    monkeypatch.setenv("AUTOSPDF_CONSULTAS_TOKEN", token)
    with pytest.raises(SystemExit):
        servico.criar_servidor(0, "127.0.0.1")


def test_servico_nao_sobe_com_pasta_ruim(no_ar, monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOSPDF_CONSULTAS_PASTA", str(tmp_path / "nao-ha"))
    with pytest.raises(SystemExit, match="AUTOSPDF_CONSULTAS_PASTA"):
        no_ar()


@pytest.mark.parametrize("corpo", [
    b"", b"{}", b"nada", b"[" * 4000, b'{"fonte":"lei"}', {"fonte": "nao-ha", "consulta": {}}, {"fonte": ["lei"], "consulta": {}}, {"fonte": "lei", "consulta": []},
    {"fonte": "lei", "consulta": {"tipo": "LEI", "numero": "1; DROP"}}, {"fonte": "lei", "consulta": {"tipo": "LEI", "numero": 1}, "url": "https://mal.teste/"},
    {"fonte": "lei", "consulta": {"tipo": "LEI", "numero": 1, "resto": "x" * 5000}}])
def test_servico_recusa_pedido_fora_do_formato(no_ar, internet, corpo):
    r = _postar(no_ar(), corpo)
    assert r.status_code == 400 and r.json()["erro"] == "pedido_invalido" and internet.pedidos == []


def test_falha_da_fonte_chega_com_codigo_e_mensagem_e_aparece_na_lista(no_ar, internet):
    url = no_ar()
    internet.rota("GET", SENADO, "/dadosabertos/legislacao/lista", Pronta(b"", "text/html", 403))
    c = cliente.ClienteConsultas(url, TOKEN)
    with pytest.raises(cliente.Indisponivel) as e:
        c.consultar("lei", {"tipo": "LEI", "numero": 1})
    assert e.value.codigo == "bloqueado" and "recusou" in e.value.mensagem
    f = {x["id"]: x for x in c.fontes()}["lei"]
    assert f["situacao"] == "bloqueado" and 800 < f["repouso_s"] <= 900 and f["ultima_resposta"] == ""


def test_erro_inesperado_nao_conta_o_que_foi_consultado(no_ar, capfd):
    def quebrada(rede, guarda, consulta):
        raise RuntimeError(PROCESSO)
    url = no_ar({"processo": Fonte("Teste", "https://x.teste/", lambda c: c, quebrada)})
    r = _postar(url, {"fonte": "processo", "consulta": {"numero": PROCESSO}})
    assert r.status_code == 422 and r.json()["erro"] == "indisponivel" and PROCESSO not in r.text
    time.sleep(0.05)
    registro = capfd.readouterr().err
    assert "RuntimeError" in registro and "processo 422" in registro and PROCESSO not in registro and "Traceback" not in registro


def test_registro_so_tem_metodo_fonte_e_status(no_ar, capfd):
    url = no_ar()
    _postar(url, {"fonte": "lei", "consulta": {"tipo": "LEI", "numero": 13105}})
    httpx.get(url + "/caminho/" + PROCESSO)
    _postar(url, {"fonte": PROCESSO, "consulta": {}})
    time.sleep(0.05)
    assert capfd.readouterr().err.split("\n") == ["consultas POST lei 200", "consultas GET - 404", "consultas POST - 400", ""]


def test_resposta_fora_do_contrato_vira_erro_de_formato(no_ar):
    url = no_ar({"lei": Fonte("Teste", "https://x.teste/", lambda c: c, lambda *a: {"situacao": "talvez"})})
    assert _postar(url, {"fonte": "lei", "consulta": {}}).json()["erro"] == "formato"


def test_no_maximo_seis_consultas_ao_mesmo_tempo(no_ar, monkeypatch):
    monkeypatch.setattr(servico, "ESPERA_VAGA_S", 0.1)
    dentro, solta = threading.Semaphore(0), threading.Event()

    def presa(*a):
        dentro.release()
        solta.wait(10)
        return {"situacao": "nao_encontrado", "itens": [], "procurado": "", "fonte": {"nome": "", "link": ""}, "consultado_em": ""}
    url = no_ar({"lei": Fonte("Teste", "https://x.teste/", lambda c: c, presa)})
    respostas = []
    fios = [threading.Thread(target=lambda: respostas.append(_postar(url, {"fonte": "lei", "consulta": {}}).status_code)) for _ in range(6)]
    [f.start() for f in fios]
    assert all(dentro.acquire(timeout=5) for _ in fios)
    assert _postar(url, {"fonte": "lei", "consulta": {}}).json()["erro"] == "ocupado"
    solta.set()
    [f.join() for f in fios]
    assert respostas == [200] * 6


def test_cliente_com_o_servico_fora_do_ar():
    c = cliente.ClienteConsultas("http://127.0.0.1:9", TOKEN)
    with pytest.raises(cliente.Indisponivel) as e:
        c.consultar("lei", {"tipo": "LEI", "numero": 1})
    assert e.value.codigo == "indisponivel" and c.fontes() is None


def test_nada_do_que_foi_consultado_fica_em_claro_no_disco(no_ar, tmp_path):
    guarda = Guarda(tmp_path)

    def processo(rede, g, consulta):
        with pytest.raises(ValueError):
            g.gravar(f"processo:{consulta['numero']}", {}, 1)
        return {"situacao": "nao_encontrado", "itens": [], "procurado": "", "fonte": {"nome": "", "link": ""}, "consultado_em": ""}
    url = no_ar({"processo": Fonte("Teste", "https://x.teste/", lambda c: c, processo)}, guarda=guarda)
    assert _postar(url, {"fonte": "processo", "consulta": {"numero": PROCESSO}}).status_code == 200
    guarda.fechar()
    assert not any(PROCESSO.encode() in a.read_bytes() for a in tmp_path.iterdir())
