"""Token A3 simulado para os testes do assinador (SIG-06, ADR 65).

Imita o comportamento do hardware que importa para o serviço, com a mesma interface do python-pkcs11:
- contador de tentativas do PIN, com as bandeiras COUNT_LOW, FINAL_TRY e LOCKED do PKCS#11;
- retirada e recolocação do USB (as sessões abertas antes deixam de valer);
- uma operação por vez: duas assinaturas sobrepostas falham com OperationActive, como no token de verdade;
- só o mecanismo CKM_RSA_PKCS sobre um DigestInfo, que é o que o assinador usa.
As chaves são RSA de software geradas aqui; nenhuma delas é de certificado real.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import pkcs11.exceptions as E
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed
from cryptography.x509.oid import NameOID
from pkcs11 import Attribute, Mechanism, ObjectClass, TokenFlag

_PREFIXOS = {
    bytes.fromhex("3031300d060960864801650304020105000420"): hashes.SHA256(),
    bytes.fromhex("3041300d060960864801650304020205000430"): hashes.SHA384(),
    bytes.fromhex("3051300d060960864801650304020305000440"): hashes.SHA512(),
}


def gerar_certificado(cn: str, *, dias: int = 365, inicio_dias: int = -1, ac: bool = False):
    """Par (certificado, chave) autoassinado, só para teste."""
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn), x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Teste AutosPDF")])
    agora = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(agora + timedelta(days=inicio_dias))
            .not_valid_after(agora + timedelta(days=dias))
            .add_extension(x509.BasicConstraints(ca=ac, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=not ac, content_commitment=not ac, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=ac, crl_sign=ac,
                                         encipher_only=False, decipher_only=False), critical=True)
            .sign(chave, hashes.SHA256()))
    return cert, chave


class TokenSimulado:
    """O hardware: PIN, contador, presença e a trava de uma operação por vez."""

    def __init__(self, pin: str, certificados: list[tuple], *, tentativas: int = 3, serial: str = "TESTE0001",
                 rotulo: str = "Token de teste", atraso_s: float = 0.01, inicializado: bool = True) -> None:
        self.pin, self.maximo, self.restantes = pin, tentativas, tentativas
        self.serial, self.rotulo, self.atraso_s = serial, rotulo, atraso_s
        self.inicializado = inicializado   # False: espaço vazio (como o que o SoftHSM sempre deixa livre)
        # (certificado, chave privada ou None, CKA_ID)
        self.objetos = [(c, k, cid) for c, k, cid in certificados]
        self.presente = True
        self.geracao = 0            # muda a cada retirada: sessões antigas deixam de valer
        self.logins = 0             # C_Login tentados (certos e errados)
        self.assinaturas = 0
        self.falhar_proximas = 0    # próximas assinaturas que falham com erro de dispositivo
        self._ocupado = threading.Lock()

    @property
    def flags(self) -> int:
        if not self.inicializado:
            return TokenFlag.LOGIN_REQUIRED
        f = TokenFlag.TOKEN_INITIALIZED | TokenFlag.LOGIN_REQUIRED | TokenFlag.USER_PIN_INITIALIZED
        if self.restantes < self.maximo:
            f |= TokenFlag.USER_PIN_COUNT_LOW
        if self.restantes == 1:
            f |= TokenFlag.USER_PIN_FINAL_TRY
        if self.restantes == 0:
            f |= TokenFlag.USER_PIN_LOCKED
        return f

    def retirar(self) -> None:
        self.presente = False
        self.geracao += 1

    def recolocar(self) -> None:
        self.presente = True


class _Objeto:
    def __init__(self, valores: dict) -> None:
        self._v = valores

    def __getitem__(self, chave):
        return self._v[chave]


class _Chave:
    def __init__(self, token: TokenSimulado, chave, geracao: int) -> None:
        self._t, self._k, self._g = token, chave, geracao

    def sign(self, dado: bytes, mechanism=None, **_):
        t = self._t
        if not t.presente or self._g != t.geracao:
            raise E.DeviceRemoved()
        if mechanism != Mechanism.RSA_PKCS:
            raise E.MechanismInvalid()
        if not t._ocupado.acquire(blocking=False):
            raise E.OperationActive()
        try:
            time.sleep(t.atraso_s)
            if t.falhar_proximas > 0:
                t.falhar_proximas -= 1
                raise E.DeviceError()
            alg = next((a for p, a in _PREFIXOS.items() if dado.startswith(p) and len(dado) == len(p) + a.digest_size), None)
            if alg is None:
                raise E.DataInvalid()
            t.assinaturas += 1
            return self._k.sign(dado[-alg.digest_size:], padding.PKCS1v15(), Prehashed(alg))
        finally:
            t._ocupado.release()


class _Sessao:
    def __init__(self, token: TokenSimulado, logada: bool) -> None:
        self._t, self._g, self._logada, self.fechada = token, token.geracao, logada, False

    def _viva(self) -> None:
        if self.fechada:
            raise E.SessionClosed()
        if not self._t.presente or self._g != self._t.geracao:
            raise E.SessionHandleInvalid()

    def get_objects(self, atributos: dict):
        self._viva()
        if atributos.get(Attribute.CLASS) != ObjectClass.CERTIFICATE:
            return iter(())
        from cryptography.hazmat.primitives import serialization
        return iter([_Objeto({Attribute.VALUE: c.public_bytes(serialization.Encoding.DER), Attribute.ID: cid,
                              Attribute.CLASS: ObjectClass.CERTIFICATE}) for c, _, cid in self._t.objetos])

    def get_key(self, object_class=None, id=None, **_):
        self._viva()
        if not self._logada:
            raise E.UserNotLoggedIn()
        for _, k, cid in self._t.objetos:
            if k is not None and cid == id and object_class == ObjectClass.PRIVATE_KEY:
                return _Chave(self._t, k, self._g)
        raise E.NoSuchKey()

    def close(self) -> None:
        self.fechada = True


class _VistaToken:
    def __init__(self, token: TokenSimulado) -> None:
        self._t = token
        self.serial = token.serial.encode()
        self.label = token.rotulo

    @property
    def flags(self) -> int:
        return self._t.flags

    def open(self, user_pin=None, rw: bool = False, **_):
        t = self._t
        if not t.presente:
            raise E.TokenNotPresent()
        if user_pin is None:
            return _Sessao(t, False)
        t.logins += 1
        if t.restantes == 0:
            raise E.PinLocked()
        if user_pin != t.pin:
            t.restantes -= 1
            raise E.PinLocked() if t.restantes == 0 else E.PinIncorrect()
        t.restantes = t.maximo
        return _Sessao(t, True)


class _Slot:
    def __init__(self, token: TokenSimulado) -> None:
        self._t = token

    def get_token(self):
        if not self._t.presente:
            raise E.TokenNotPresent()
        return _VistaToken(self._t)


class BibliotecaSimulada:
    """A biblioteca PKCS#11 do fabricante: uma leitora por token, presente ou não."""

    def __init__(self, *tokens: TokenSimulado) -> None:
        self.tokens = list(tokens)
        self.reinicializacoes = 0

    def get_slots(self, token_present: bool = False):
        return [_Slot(t) for t in self.tokens if t.presente or not token_present]

    def reinitialize(self) -> None:
        self.reinicializacoes += 1
