"""Assinador do token A3 ligado ao servidor (SIG-06, ADR 65), com o token simulado em testes/token_simulado.py.

O serviço é o único programa que abre o token. Ele só faz a operação RSA sobre um DigestInfo já calculado pela
plataforma; não decifra, não gera chave, não troca PIN. Os casos abaixo vêm das falhas descritas pelo escritório
no servidor que já assina com token: PIN errado repetido até bloquear, sessão que não reabre depois de recolocar o
token, biblioteca que não reinicializa, assinaturas simultâneas e partida com o token fora.
"""

from __future__ import annotations

import hashlib
import json
import threading

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed
from pkcs11 import TokenFlag

from autospdf import assinador
from token_simulado import BibliotecaSimulada, TokenSimulado, gerar_certificado

PIN = "pin-de-teste-123"
SEGREDO = "segredo-do-assinador-teste"


def _der(cert) -> bytes:
    return cert.public_bytes(serialization.Encoding.DER)


def _sha(cert) -> str:
    return hashlib.sha256(_der(cert)).hexdigest()


def _digest_info(dado: bytes = b"atributos assinados") -> bytes:
    return assinador.PREFIXOS_DIGEST_INFO["sha256"] + hashlib.sha256(dado).digest()


class Pin:
    def __init__(self, valor: str) -> None:
        self.valor = valor

    def __call__(self) -> str:
        return self.valor


class Relogio:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture()
def cenario(tmp_path):
    cert, chave = gerar_certificado("Titular Teste")
    ac, _ = gerar_certificado("AC Teste", ac=True)
    token = TokenSimulado(PIN, [(cert, chave, b"\x01\x02"), (ac, None, b"\xaa")])
    lib = BibliotecaSimulada(token)
    linhas: list[str] = []
    pin = Pin(PIN)
    relogio = Relogio()

    def servidor(**kw):
        return assinador.TokenServidor(lambda: lib, pin, segredo=SEGREDO.encode(), dir_estado=tmp_path,
                                       registrar=linhas.append, relogio=relogio, **kw)

    return {"cert": cert, "chave": chave, "ac": ac, "token": token, "lib": lib, "linhas": linhas, "pin": pin,
            "relogio": relogio, "servidor": servidor, "dir": tmp_path}


def test_partida_sem_token_e_estado_normal_e_abre_quando_o_token_volta(cenario):
    t = cenario["token"]
    t.retirar()
    srv = cenario["servidor"]()
    e = srv.estado()
    assert e["estado"] == "token_ausente" and e["certificados"] == [] and t.logins == 0
    t.recolocar()
    e = srv.estado()
    assert e["estado"] == "pronto" and t.logins == 1
    shas = {c["sha256"]: c for c in e["certificados"]}
    assert set(shas) == {_sha(cenario["cert"]), _sha(cenario["ac"])}
    assert shas[_sha(cenario["cert"])]["com_chave"] is True and shas[_sha(cenario["ac"])]["com_chave"] is False
    assert all(set(c) == {"sha256", "der", "com_chave"} for c in e["certificados"])
    srv.estado()
    assert t.logins == 1  # a sessão fica aberta: o PIN não é usado de novo


def test_assina_so_digest_info_e_confere_a_assinatura_antes_de_devolver(cenario):
    srv = cenario["servidor"]()
    di = _digest_info()
    sig = srv.assinar(_sha(cenario["cert"]), di, quem="ana@teste")
    cenario["cert"].public_key().verify(sig, hashlib.sha256(b"atributos assinados").digest(), padding.PKCS1v15(),
                                        Prehashed(hashes.SHA256()))
    for dado in (hashlib.sha256(b"x").digest(),                                   # hash cru, sem DigestInfo
                 bytes.fromhex("3020300c06082a864886f70d020505000410") + b"\0" * 16,  # MD5
                 di + b"\0",                                                       # sobra depois do hash
                 b"\0" * 256):                                                     # bloco cru para RSA
        with pytest.raises(assinador.ErroAssinador) as e:
            srv.assinar(_sha(cenario["cert"]), dado)
        assert e.value.codigo == "dado_invalido" and e.value.status == 422
    with pytest.raises(assinador.ErroAssinador) as e:
        srv.assinar("0" * 64, di)
    assert e.value.codigo == "certificado_desconhecido" and e.value.status == 404
    with pytest.raises(assinador.ErroAssinador) as e:
        srv.assinar(_sha(cenario["ac"]), di)        # certificado da cadeia, sem chave no token
    assert e.value.codigo == "certificado_sem_chave"
    with pytest.raises(assinador.ErroAssinador) as e:
        srv.assinar("nao-e-hash", di)
    assert e.value.codigo == "dado_invalido"
    # o registro diz quem, qual certificado e quanto tempo; nunca o PIN nem o hash inteiro
    texto = "\n".join(cenario["linhas"])
    assert "ana@teste" in texto and _sha(cenario["cert"])[:16] in texto
    assert PIN not in texto and di.hex() not in texto and hashlib.sha256(b"atributos assinados").hexdigest() not in texto


def test_pin_errado_e_tentado_uma_vez_so_mesmo_depois_de_reiniciar_o_servico(cenario):
    t, pin = cenario["token"], cenario["pin"]
    pin.valor = "pin-errado"
    srv = cenario["servidor"]()
    assert srv.estado()["estado"] == "pin_incorreto" and t.logins == 1 and t.restantes == 2
    for _ in range(3):
        assert srv.estado()["estado"] == "pin_incorreto"
        with pytest.raises(assinador.ErroAssinador) as e:
            srv.assinar(_sha(cenario["cert"]), _digest_info())
        assert e.value.codigo == "pin_incorreto" and e.value.status == 503
    assert t.logins == 1
    # um processo novo com o mesmo PIN errado não tenta de novo (marca no estado, sem guardar o PIN)
    srv2 = cenario["servidor"]()
    assert srv2.estado()["estado"] in ("pin_incorreto", "pin_em_risco") and t.logins == 1
    marcas = "".join(p.read_text(encoding="utf-8") for p in cenario["dir"].iterdir())
    assert "pin-errado" not in marcas and PIN not in marcas
    # o PIN certo no arquivo volta a abrir, mas só se o contador não estiver baixo: aqui está (2 de 3)
    pin.valor = PIN
    assert srv2.estado()["estado"] == "pin_em_risco" and t.logins == 1


def test_sem_onde_gravar_a_marca_o_pin_nao_e_tentado(cenario):
    """Volume de estado sem permissão de escrita: sem a marca, cada reinício gastaria uma tentativa. Então nem tenta."""
    t = cenario["token"]
    srv = cenario["servidor"]()
    srv._dir = cenario["dir"] / "nao-existe"
    assert srv.estado()["estado"] == "sem_estado" and t.logins == 0
    with pytest.raises(assinador.ErroAssinador) as e:
        srv.assinar(_sha(cenario["cert"]), _digest_info())
    assert e.value.codigo == "sem_estado" and t.logins == 0
    srv._dir = cenario["dir"]
    assert srv.estado()["estado"] == "pronto" and list(cenario["dir"].iterdir()) == []


def test_pin_recusado_nao_se_repete_se_a_marca_falhar_depois(cenario, monkeypatch):
    """Token que não avisa contador baixo e disco cheio na hora de gravar a marca: o processo ainda se lembra da recusa."""
    t, pin = cenario["token"], cenario["pin"]
    t.restantes = t.maximo = 10
    monkeypatch.setattr(type(t), "flags", property(lambda self: TokenFlag.TOKEN_INITIALIZED | TokenFlag.LOGIN_REQUIRED))
    pin.valor = "pin-errado"
    srv = cenario["servidor"]()
    monkeypatch.setattr(srv, "_gravar_marca_em_disco", lambda marca: False)
    for _ in range(3):
        assert srv.estado()["estado"] == "pin_incorreto"
    assert t.logins == 1


def test_contador_baixo_ou_bloqueado_nao_tenta_login(cenario):
    t = cenario["token"]
    t.restantes = 2  # houve um erro antes (por exemplo, no computador de alguém)
    srv = cenario["servidor"]()
    e = srv.estado()
    assert e["estado"] == "pin_em_risco" and t.logins == 0 and "contador" in e["mensagem"]
    t.restantes = 0
    assert cenario["servidor"]().estado()["estado"] == "pin_em_risco" and t.logins == 0
    # depois que a administração confere e zera o contador no token, o serviço abre sem reiniciar
    t.restantes = t.maximo
    assert srv.estado()["estado"] == "pronto" and t.logins == 1


def test_arquivo_do_pin_vazio_nao_gasta_tentativa(cenario):
    """Instalação nova: o segredo token_pin nasce vazio. Login com PIN vazio custaria uma tentativa do token."""
    t = cenario["token"]
    cenario["pin"].valor = "  \n"
    srv = cenario["servidor"]()
    e = srv.estado()
    assert e["estado"] == "sem_pin" and t.logins == 0 and t.restantes == t.maximo and "PIN" in e["mensagem"]
    cenario["pin"].valor = PIN
    assert srv.estado()["estado"] == "pronto" and t.logins == 1


def test_administracao_libera_uma_tentativa_so_com_o_contador_baixo(cenario):
    t = cenario["token"]
    t.restantes = 2
    srv = cenario["servidor"]()
    assert srv.estado()["estado"] == "pin_em_risco"
    assert srv.liberar_tentativa(quem="admin@teste")["estado"] == "pronto" and t.logins == 1 and t.restantes == 3
    # com o PIN errado no arquivo, a tentativa liberada é gasta e o serviço volta a esperar
    srv2 = cenario["servidor"]()
    t.retirar()
    t.recolocar()
    t.restantes = 2
    cenario["pin"].valor = "errado"
    assert srv2.liberar_tentativa(quem="admin@teste")["estado"] == "pin_incorreto" and t.logins == 2 and t.restantes == 1
    # última tentativa (FINAL_TRY) ou bloqueado: nunca, nem liberado
    for restantes in (1, 0):
        t.restantes = restantes
        with pytest.raises(assinador.ErroAssinador) as e:
            srv2.liberar_tentativa(quem="admin@teste")
        assert e.value.codigo == "pin_em_risco" and t.logins == 2
    assert "admin@teste" in "\n".join(cenario["linhas"])


def test_assinaturas_simultaneas_entram_em_fila(cenario):
    srv = cenario["servidor"](por_minuto=1000)
    erros: list[Exception] = []
    feitas: list[bytes] = []

    def assinar(i: int) -> None:
        try:
            feitas.append(srv.assinar(_sha(cenario["cert"]), _digest_info(str(i).encode())))
        except Exception as e:  # pragma: no cover - a falha aparece na asserção
            erros.append(e)

    th = [threading.Thread(target=assinar, args=(i,)) for i in range(18)]
    for x in th:
        x.start()
    for x in th:
        x.join()
    assert erros == [] and len(feitas) == 18 and cenario["token"].assinaturas == 18


def test_retirada_e_recolocacao_reabrem_a_sessao_sem_reiniciar(cenario):
    t = cenario["token"]
    srv = cenario["servidor"]()
    srv.assinar(_sha(cenario["cert"]), _digest_info())
    t.retirar()
    with pytest.raises(assinador.ErroAssinador) as e:
        srv.assinar(_sha(cenario["cert"]), _digest_info())
    assert e.value.codigo == "token_ausente" and e.value.status == 503
    assert srv.estado()["estado"] == "token_ausente"
    t.recolocar()
    srv.assinar(_sha(cenario["cert"]), _digest_info())
    assert t.assinaturas == 2 and t.logins == 2
    # retirada percebida pela consulta de estado, sem precisar de uma assinatura falhar
    t.retirar()
    t.recolocar()
    assert srv.estado()["estado"] == "pronto"
    srv.assinar(_sha(cenario["cert"]), _digest_info())
    assert t.assinaturas == 3


def test_falhas_seguidas_reinicializam_a_biblioteca(cenario):
    t, lib = cenario["token"], cenario["lib"]
    srv = cenario["servidor"]()
    srv.estado()
    t.falhar_proximas = 1  # uma falha isolada: reabre a sessão e tenta de novo
    srv.assinar(_sha(cenario["cert"]), _digest_info())
    assert lib.reinicializacoes == 0 and t.assinaturas == 1
    t.falhar_proximas = 10
    for _ in range(2):
        with pytest.raises(assinador.ErroAssinador) as e:
            srv.assinar(_sha(cenario["cert"]), _digest_info())
        assert e.value.codigo == "falha_token"
    assert lib.reinicializacoes >= 1
    t.falhar_proximas = 0
    srv.assinar(_sha(cenario["cert"]), _digest_info())
    assert t.assinaturas == 2


def test_limite_de_assinaturas_por_minuto(cenario):
    srv = cenario["servidor"](por_minuto=3)
    for i in range(3):
        srv.assinar(_sha(cenario["cert"]), _digest_info(bytes([i])))
    with pytest.raises(assinador.ErroAssinador) as e:
        srv.assinar(_sha(cenario["cert"]), _digest_info())
    assert e.value.codigo == "limite" and e.value.status == 429
    cenario["relogio"].t += 61
    srv.assinar(_sha(cenario["cert"]), _digest_info())


def test_dois_tokens_exigem_escolher_pela_serie(cenario):
    c2, k2 = gerar_certificado("Outro Titular")
    t2 = TokenSimulado(PIN, [(c2, k2, b"\x07")], serial="TESTE0002")
    cenario["lib"].tokens.append(t2)
    e = cenario["servidor"]().estado()
    assert e["estado"] == "varios_tokens" and cenario["token"].logins == 0 and t2.logins == 0
    e = cenario["servidor"](serie="TESTE0002").estado()
    assert e["estado"] == "pronto" and [c["sha256"] for c in e["certificados"]] == [_sha(c2)] and cenario["token"].logins == 0


def test_recusas_http_chegam_ao_cliente_mesmo_com_corpo_nao_lido(cenario):
    """401 e 404 de um POST precisam chegar inteiros: com o corpo sem ler, o fechamento vira RST e o cliente veria
    "serviço fora do ar" em vez de "segredo errado"."""
    srv = cenario["servidor"]()
    http = assinador.criar_servidor(srv, SEGREDO, "127.0.0.1", 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{http.server_address[1]}"
    corpo = {"certificado_sha256": "0" * 64, "digest_info": "00" * 2000, "quem": "x"}
    try:
        with httpx.Client(timeout=10) as cliente:
            for _ in range(60):
                assert cliente.post(base + "/assinar", json=corpo).status_code == 401
                assert cliente.post(base + "/outra", json=corpo).status_code == 404
    finally:
        http.shutdown()
        http.server_close()


def test_espaco_vazio_nao_conta_como_segundo_token(cenario):
    """Token sem inicialização (o SoftHSM sempre deixa um; leitoras às vezes mostram um cartão em branco) não tem
    certificado nem PIN: não atrapalha a escolha nem recebe tentativa de login."""
    vazio = TokenSimulado("", [], serial="VAZIO", inicializado=False)
    cenario["lib"].tokens.append(vazio)
    e = cenario["servidor"]().estado()
    assert e["estado"] == "pronto" and vazio.logins == 0 and cenario["token"].logins == 1
    cenario["lib"].tokens.remove(cenario["token"])
    assert cenario["servidor"]().estado()["estado"] == "token_ausente" and vazio.logins == 0


def test_biblioteca_que_nao_carrega_vira_estado_e_nao_derruba(cenario, tmp_path):
    def quebrada():
        raise OSError("biblioteca não encontrada")

    srv = assinador.TokenServidor(quebrada, Pin(PIN), segredo=b"x", dir_estado=tmp_path)
    assert srv.estado()["estado"] == "sem_biblioteca"
    with pytest.raises(assinador.ErroAssinador) as e:
        srv.assinar("0" * 64, _digest_info())
    assert e.value.status == 503


def test_http_exige_o_segredo_e_nao_expoe_o_pin(cenario):
    srv = cenario["servidor"]()
    http = assinador.criar_servidor(srv, SEGREDO, "127.0.0.1", 0)
    th = threading.Thread(target=http.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{http.server_address[1]}"
    h = {assinador.CABECALHO: SEGREDO}
    try:
        r = httpx.get(base + "/saude")
        assert r.status_code == 200 and r.json() == {"ok": True}
        assert httpx.get(base + "/estado").status_code == 401
        assert httpx.get(base + "/estado", headers={assinador.CABECALHO: "errado"}).status_code == 401
        r = httpx.get(base + "/estado", headers=h)
        assert r.status_code == 200 and r.json()["estado"] == "pronto"
        corpo = {"certificado_sha256": _sha(cenario["cert"]), "digest_info": _digest_info().hex(), "quem": "ana@teste"}
        assert httpx.post(base + "/assinar", json=corpo).status_code == 401
        assert httpx.post(base + "/liberar-tentativa", json={"quem": "x"}).status_code == 401
        r = httpx.post(base + "/assinar", json=corpo, headers=h)
        assert r.status_code == 200, r.text
        sig = bytes.fromhex(r.json()["assinatura"])
        cenario["cert"].public_key().verify(sig, hashlib.sha256(b"atributos assinados").digest(), padding.PKCS1v15(),
                                            Prehashed(hashes.SHA256()))
        r = httpx.post(base + "/assinar", json=corpo | {"digest_info": "00" * 32}, headers=h)
        assert r.status_code == 422 and r.json()["erro"]["codigo"] == "dado_invalido"
        r = httpx.post(base + "/assinar", content=b"{" + b" " * 70_000 + b"}", headers=h | {"Content-Type": "application/json"})
        assert r.status_code == 413
        assert httpx.post(base + "/assinar", content=b"nao json", headers=h).status_code == 400
        assert httpx.get(base + "/outra", headers=h).status_code == 404
        tudo = json.dumps([httpx.get(base + "/estado", headers=h).json()]) + "\n".join(cenario["linhas"])
        assert PIN not in tudo
    finally:
        http.shutdown()
        http.server_close()
        srv.fechar()


def _diagnostico(pcsc, lib, pin=PIN, **kw):
    linhas: list[str] = []
    ok = assinador.diagnosticar(pcsc, lib, lambda: pin, linhas.append, **kw)
    return ok, "\n".join(linhas)


def test_diagnostico_diz_qual_etapa_falhou_sem_usar_o_pin(tmp_path):
    """Na instalação, versão do pcscd, polkit e leitora ausente pareciam todos "token ausente"; o diagnóstico separa."""
    cert, chave = gerar_certificado("Titular Teste")
    token = TokenSimulado(PIN, [(cert, chave, b"\x01")])
    lib = lambda: BibliotecaSimulada(token)  # noqa: E731
    ok, texto = _diagnostico(lambda: (0, 1), lib)
    assert ok and "1 certificado" in texto and PIN not in texto and "Titular Teste" not in texto and token.serial not in texto
    for codigo, trecho in ((0x8010001E, "libpcsclite"), (0x8010006A, "polkit"), (0x8010001D, "pcscd")):
        ok, texto = _diagnostico(lambda c=codigo: (c, 0), lib)
        assert not ok and trecho in texto, texto
    ok, texto = _diagnostico(lambda: (0, 0), lib)
    assert not ok and "leitora" in texto

    def sem_lib():
        raise OSError("libcrypto.so.1.0.0: cannot open shared object file")
    ok, texto = _diagnostico(lambda: (0, 1), sem_lib)
    assert not ok and "libcrypto.so.1.0.0" in texto
    ok, texto = _diagnostico(lambda: (0, 1), lib, pin="  \n")
    assert not ok and "token_pin" in texto
    ok, texto = _diagnostico(lambda: (0, 1), lib, dir_estado=tmp_path / "nao-existe")
    assert not ok and "token_estado" in texto
    ok, texto = _diagnostico(lambda: (0, 1), lib, dir_estado=tmp_path)
    assert ok and list(tmp_path.iterdir()) == []
    token.restantes = 2
    ok, texto = _diagnostico(lambda: (0, 1), lib)
    assert not ok and "contador" in texto
    token.retirar()
    ok, texto = _diagnostico(lambda: (0, 1), lib)
    assert not ok and "token" in texto.lower()
    assert token.logins == 0
