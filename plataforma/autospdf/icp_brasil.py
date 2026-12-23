"""Conferência ICP-Brasil das assinaturas de um PDF (SIG-07, ADR 84).

Para cada assinatura, uma lista de itens com três respostas possíveis (confirmado, reprovado, não foi possível conferir), sempre com
o motivo, e uma conclusão em uma frase. O que não pôde ser conferido nunca vira "válido": sem a LCR a resposta é "revogação não
conferida", e um algoritmo que a biblioteca não conhece é "não conferido", não "inválido".

O PDF e os certificados são dados não confiáveis. A cadeia é montada aqui, com limite de tentativas; o caminho achado passa pelas
regras da RFC 5280 (pyhanko-certvalidator); a LCR só é buscada depois de a cadeia fechar numa raiz da ICP-Brasil, e só vale com a
assinatura conferida. Este módulo não fala com a rede nem com o banco: recebe as raízes e uma fonte de LCRs (`Fontes`).
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import io
import itertools
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

from asn1crypto import core
from asn1crypto import ocsp as aocsp
from asn1crypto import x509 as ax509
from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed448, ed25519, padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509 import ocsp
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtendedKeyUsageOID, ExtensionOID, NameOID
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign.diff_analysis import DEFAULT_DIFF_POLICY, DiffResult, ModificationLevel
from pyhanko.sign.fields import enumerate_sig_fields
from pyhanko.sign.general import SignedDataCerts, get_pyca_cryptography_hash
from pyhanko.sign.validation.generic_cms import extract_certs_for_validation, extract_signer_info, extract_tst_data_iter, validate_sig_integrity
from pyhanko.sign.validation.pdf_embedded import EmbeddedPdfSignature
from pyhanko.sign.validation.status import SignatureCoverageLevel
from pyhanko_certvalidator import ValidationContext
from pyhanko_certvalidator.authority import CertTrustAnchor
from pyhanko_certvalidator.errors import AlgorithmNotSupported, DisallowedAlgorithmError, DSAParametersUnavailable, PathValidationError
from pyhanko_certvalidator.path import ValidationPath
from pyhanko_certvalidator.sig_validate import DefaultSignatureValidator
from pyhanko_certvalidator.validate import async_validate_path

from .desenhos import BRASILIA

log = logging.getLogger("autospdf.icp")

VALIDAR = "https://validar.iti.gov.br"
AVISO = ("Conferência técnica, feita com as raízes ICP-Brasil guardadas nesta instalação. Não é o resultado oficial nem conclui pela validade "
         f"jurídica. Para o resultado oficial, use o VALIDAR, do ITI: {VALIDAR}")

MAX_ASSINATURAS = 200
MAX_CMS = 8 * 1024 * 1024            # bytes de uma assinatura (certificados, carimbo e, às vezes, LCRs)
MAX_CERTIFICADO = 64 * 1024
MAX_CERTIFICADOS = 60                # por assinatura
MAX_CERTIFICADOS_DSS = 400
MAX_LCRS_DSS = 60
MAX_BYTES_DSS = 60 * 1024 * 1024
MAX_NIVEIS = 8                       # do titular à raiz
MAX_TENTATIVAS = 64                  # verificações de assinatura para montar uma cadeia
MAX_CARIMBOS = 5
MAX_BUSCAS = 12                      # endereços abertos na internet por documento
MAX_PONTOS = 4                       # endereços de LCR tentados por certificado
MAX_TEMPO_BUSCAS_S = 120.0           # somado, por documento
FOLGA = dt.timedelta(minutes=10)     # diferença de relógio tolerada

CONFIRMADO, REPROVADO, NAO_CONFERIDO = "confirmado", "reprovado", "nao_conferido"

# DOC-ICP-04.01: 2.16.76.1.2.<tipo>.<n>
TIPOS = {1: ("A1", "assinatura, chave guardada em programa"), 2: ("A2", "assinatura, chave em cartão ou token"),
         3: ("A3", "assinatura, chave em cartão, token ou serviço certificado"), 4: ("A4", "assinatura, chave em equipamento de segurança"),
         101: ("S1", "sigilo"), 102: ("S2", "sigilo"), 103: ("S3", "sigilo"), 104: ("S4", "sigilo"),
         201: ("SE-S", "selo eletrônico"), 202: ("SE-H", "selo eletrônico, chave em equipamento"),
         303: ("T3", "carimbo do tempo"), 304: ("T4", "carimbo do tempo"),
         401: ("AE-S", "aplicação específica"), 402: ("AE-H", "aplicação específica, chave em equipamento"),
         500: ("A CF-e-SAT", "equipamento fiscal"), 550: ("OM-BR", "objeto metrológico")}
# DOC-ICP-15.03: 2.16.76.1.7.1.<política>.1[.<revisão>]
POLITICAS = {11: "AD-RB", 12: "AD-RT", 13: "AD-RC", 14: "AD-RA"}
_POLITICA = re.compile(r"2\.16\.76\.1\.7\.1\.(\d{1,3})\.1(?:\.(\d{1,3}))?")
_ATRIBUTO_POLITICA, _ATRIBUTO_REVOGACAO = "1.2.840.113549.1.9.16.2.15", "1.2.840.113583.1.1.8"
_LISTA_COM_VENCIDOS = x509.ObjectIdentifier("2.5.29.60")
_EXTENSOES_LCR = {ExtensionOID.ISSUING_DISTRIBUTION_POINT, ExtensionOID.AUTHORITY_KEY_IDENTIFIER, ExtensionOID.CRL_NUMBER, _LISTA_COM_VENCIDOS}
_FRACOS = {"sha1": "SHA-1", "md5": "MD5", "md2": "MD2"}
_GOVBR = re.compile(r"governo federal do brasil|\bgov[-.]?br\b", re.I)
_CPF = re.compile(r"(?<!\d)\d{3}\.?(\d{3})\.?(\d{3})-?\d{2}(?!\d)")
ORGANIZACAO_ICP = "ICP-Brasil"


class NaoConferivel(Exception):
    """O arquivo não pôde ser lido para a conferência."""


class Indisponivel(Exception):
    """A LCR (ou a resposta OCSP) não pôde ser buscada; o texto completa a frase "não há LCR em dia (…)"."""


class _SemSuporte(Exception):
    """A biblioteca não conhece o algoritmo."""


class _Esgotado(Exception):
    """A montagem da cadeia passou do limite de tentativas."""


class Fontes:
    """De onde vêm as LCRs. Esta não guarda nada e não busca nada."""

    def guardadas(self, emissor: x509.Certificate) -> list[bytes]:
        return []

    def buscar(self, url: str, tipo: str) -> bytes:
        raise Indisponivel("a busca pela internet está desligada")

    def guardar(self, url: str, der: bytes) -> None:
        pass


@dataclass(frozen=True)
class Raiz:
    der: bytes
    cadeia: str = "icp"               # icp | govbr
    situacao: str = "confiavel"       # confiavel | revogada | retirada
    motivo: str = ""


@dataclass
class _Cadeia:
    estado: str                                   # confirmado | reprovado | nao_conferido
    classe: str                                   # icp | govbr | outra | problema | desconhecida
    motivo: str
    certs: list[x509.Certificate] = field(default_factory=list)      # do titular à raiz, só quando fechou

    @property
    def icp(self) -> bool:
        return self.classe == "icp" and self.estado == CONFIRMADO


@dataclass
class _Data:
    valor: dt.datetime | None
    origem: str                       # carimbo | documento | declarada | ausente
    estado: str
    motivo: str

    @property
    def provada(self) -> bool:
        return self.origem in ("carimbo", "documento")


@dataclass
class _Situacao:
    """O que as listas dizem de um certificado: revogado_em vazio com `sabe` é "não revogado"."""
    sabe: bool
    revogado_em: dt.datetime | None = None
    fonte: str = ""
    motivo: str = ""


# ------------------------------------------------------------------ textos
def dia(quando: dt.datetime) -> str:
    return f"{quando.astimezone(BRASILIA):%d/%m/%Y}"


def _hora(quando: dt.datetime) -> str:
    return f"{quando.astimezone(BRASILIA):%d/%m/%Y às %H:%M}"


def _limpo(texto: object, maximo: int = 160) -> str:
    return "".join(c for c in str(texto) if unicodedata.category(c)[0] != "C").strip()[:maximo]


def mascarar_cpf(texto: str) -> str:
    return _CPF.sub(r"***.\1.\2-**", texto)


def _formatar_cpf(cpf: str, inteiro: bool) -> str:
    return f"{cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}" if inteiro else f"***.{cpf[3:6]}.{cpf[6:9]}-**"


def _atributo(n: x509.Name, oid=NameOID.COMMON_NAME) -> str:
    vs = n.get_attributes_for_oid(oid)
    v = vs[-1].value if vs else ""
    return _limpo(v if isinstance(v, str) else "")


def nome_de(n: x509.Name) -> str:
    """O nome comum sem o CPF ou o CNPJ que a ICP-Brasil põe depois dos dois-pontos."""
    cn = _atributo(n) or _atributo(n, NameOID.ORGANIZATION_NAME) or _limpo(n.rfc4514_string())
    return mascarar_cpf(re.sub(r"\s*:\s*(\d{11}|[0-9A-Z]{12}\d{2})$", "", cn)) or "sem nome"


# ------------------------------------------------------------------ certificado
def carregar(der: bytes) -> x509.Certificate | None:
    if len(der) > MAX_CERTIFICADO:
        return None
    try:
        c = x509.load_der_x509_certificate(der)
        c.subject, c.issuer, c.not_valid_after_utc       # noqa: B018 — a leitura é tardia; aqui aparece o que estiver malformado
        return c
    except Exception:  # noqa: BLE001 — certificado malformado: quem precisar dele dirá que falta
        return None


def _der(c: x509.Certificate) -> bytes:
    return c.public_bytes(Encoding.DER)


def chave_do_nome(n: x509.Name) -> tuple:
    """Nomes iguais pela RFC 5280 (7.1): mesmo texto, sem contar codificação, caixa e espaço repetido. No pacote do ITI há autoridade em vigor com
    o nome do emissor gravado em outra codificação."""
    return tuple(tuple(sorted((a.oid.dotted_string, " ".join(a.value.split()).casefold() if isinstance(a.value, str) else a.value.hex()) for a in r))
                 for r in n.rdns)


def resumo_fraco(c: x509.Certificate) -> str:
    """"SHA-1", "MD5"… quando é com um deles que o certificado foi assinado."""
    try:
        return _FRACOS.get(ax509.Certificate.load(_der(c))["signature_algorithm"].hash_algo, "")
    except ValueError:                     # algoritmo que não diz o resumo, ou desconhecido
        return ""


def conferir_emissao(c: x509.Certificate, emissor: x509.Certificate) -> None:
    """Confere o certificado com a chave do emissor. InvalidSignature ou ValueError: não foi ele. UnsupportedAlgorithm ou TypeError: não dá para saber."""
    if chave_do_nome(c.issuer) != chave_do_nome(emissor.subject):
        raise ValueError("o emissor é outro")
    a = ax509.Certificate.load(_der(c))
    if a.issuer.dump() == ax509.Certificate.load(_der(emissor)).subject.dump():
        c.verify_directly_issued_by(emissor)
        return
    # A biblioteca compara os nomes byte a byte. Quando só a escrita muda, a assinatura é conferida aqui, com as mesmas exigências dela.
    if a["signature_algorithm"].dump() != a["tbs_certificate"]["signature"].dump() or resumo_fraco(c):
        raise ValueError("algoritmo recusado")
    chave, como = emissor.public_key(), c.signature_algorithm_parameters
    if isinstance(chave, rsa.RSAPublicKey) and isinstance(como, (padding.PKCS1v15, padding.PSS)):
        chave.verify(c.signature, c.tbs_certificate_bytes, como, c.signature_hash_algorithm)
    elif isinstance(chave, ec.EllipticCurvePublicKey) and isinstance(como, ec.ECDSA):
        chave.verify(c.signature, c.tbs_certificate_bytes, como)
    elif isinstance(chave, (ed25519.Ed25519PublicKey, ed448.Ed448PublicKey)):
        chave.verify(c.signature, c.tbs_certificate_bytes)
    else:
        raise ValueError("a chave não é do algoritmo da assinatura")


def _extensao(c, classe):
    try:
        return c.extensions.get_extension_for_class(classe).value
    except (x509.ExtensionNotFound, ValueError, x509.DuplicateExtension, TypeError):
        return None


def e_autoridade(c: x509.Certificate) -> bool:
    b = _extensao(c, x509.BasicConstraints)
    return bool(b and b.ca)


def tipo_do_certificado(c: x509.Certificate) -> tuple[str, str]:
    """(sigla, descrição) pela política do certificado, ou dois textos vazios."""
    for p in _extensao(c, x509.CertificatePolicies) or ():
        partes = p.policy_identifier.dotted_string.split(".")
        if partes[:5] == ["2", "16", "76", "1", "2"] and len(partes) >= 7:
            return TIPOS.get(int(partes[5]), ("", ""))
    return "", ""


def _campos_san(c: x509.Certificate) -> dict[str, str]:
    """Os campos 2.16.76.1.3.n do certificado: OCTET STRING ou texto, conforme a autoridade."""
    campos: dict[str, str] = {}
    for o in _extensao(c, x509.SubjectAlternativeName) or ():
        if isinstance(o, x509.OtherName) and o.type_id.dotted_string.startswith("2.16.76.1.3."):
            try:
                v = core.load(o.value).native
            except (ValueError, TypeError):
                continue
            campos.setdefault(o.type_id.dotted_string.rpartition(".")[2], _limpo(v.decode("latin-1") if isinstance(v, bytes) else v, 300))
    return campos


def _cpf_dos_dados(v: str) -> str:
    """Nascimento (8), CPF (11), NIS (11), RG (15), órgão emissor e UF."""
    cpf = v[8:19]
    return cpf if len(cpf) == 11 and cpf.isdigit() and cpf.strip("0") else ""


def _titular(c: x509.Certificate, inteiro: bool) -> dict:
    s, serie = _campos_san(c), _atributo(c.subject, NameOID.SERIAL_NUMBER)
    t = {"nome": nome_de(c.subject)}
    cnpj = s.get("3", "")
    if not re.fullmatch(r"[0-9A-Z]{12}\d{2}", cnpj):
        cnpj = serie if re.fullmatch(r"[0-9A-Z]{12}\d{2}", serie) else ""
    if cnpj:
        t["cnpj"] = f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"
        if s.get("2"):
            t["responsavel"] = mascarar_cpf(s["2"])[:160]
    cpf = _cpf_dos_dados(s.get("4" if cnpj else "1", "")) or (serie if re.fullmatch(r"\d{11}", serie) else "")
    if cpf:
        t["cpf"] = _formatar_cpf(cpf, inteiro)
    return t


class _Validador(DefaultSignatureValidator):
    """A biblioteca trata algoritmo desconhecido como assinatura inválida; aqui são respostas diferentes."""

    def validate_signature(self, signature, signed_data, public_key_info, signature_algorithm, context=None):
        extra = {} if context is None else {"context": context}
        try:
            super().validate_signature(signature, signed_data, public_key_info, signature_algorithm, **extra)
        except (AlgorithmNotSupported, DSAParametersUnavailable, UnsupportedAlgorithm) as e:
            raise _SemSuporte(str(signature_algorithm["algorithm"].native)) from e
        except InvalidSignature:
            raise
        except (ValueError, TypeError, AttributeError, NotImplementedError, KeyError) as e:   # chave ou parâmetros que a biblioteca não lê
            raise _SemSuporte(str(signature_algorithm["algorithm"].native)) from e


VALIDADOR = _Validador()


# ------------------------------------------------------------------ conferência de um documento
def conferir(pdf: bytes | Path, raizes: list[Raiz], autoridades: list[bytes] | tuple = (), fontes: Fontes | None = None, *,
             agora: dt.datetime | None = None, mostrar_cpf: bool = False) -> list[dict]:
    """As assinaturas do documento, da mais antiga para a mais nova. O arquivo é lido em blocos, sem cópia na memória."""
    with contextlib.ExitStack() as pilha:
        fluxo = io.BytesIO(pdf) if isinstance(pdf, bytes) else pilha.enter_context(open(pdf, "rb"))
        try:
            leitor = PdfFileReader(fluxo, strict=False)
            if leitor.encrypted:
                leitor.decrypt(b"")
            campos = list(itertools.islice(enumerate_sig_fields(leitor, filled_status=True), MAX_ASSINATURAS + 1))
        except MemoryError:
            raise
        except Exception as e:
            raise NaoConferivel("Não foi possível ler as assinaturas deste arquivo.") from e
        if len(campos) > MAX_ASSINATURAS:       # nunca cortar: a que ficasse de fora poderia ser a ruim
            raise NaoConferivel(f"O PDF tem mais de {MAX_ASSINATURAS} assinaturas, o limite desta conferência.")
        return _Documento(leitor, raizes, autoridades, fontes or Fontes(), agora or dt.datetime.now(dt.timezone.utc), mostrar_cpf).conferir(campos)


class _Documento:
    def __init__(self, leitor: PdfFileReader, raizes, autoridades, fontes: Fontes, agora: dt.datetime, mostrar_cpf: bool) -> None:
        self.leitor, self.fontes, self.agora, self.mostrar_cpf = leitor, fontes, agora, mostrar_cpf
        self.raizes = [(r, c) for r in raizes if (c := carregar(r.der))]
        self.raizes.sort(key=lambda x: x[0].situacao != "confiavel")
        self.por_der = {_der(c): r for r, c in self.raizes}
        self.tem_icp = any(r.cadeia == "icp" and r.situacao == "confiavel" for r, _ in self.raizes)
        self.dss: dict = {}
        self.certs_dss, self.lcrs_dss, self.ocsps_dss = self._ler_dss()
        self.indice = self._indexar([*autoridades, *self.certs_dss])
        self.buscas, self.tempo_buscas = 0, 0.0
        self.baixadas: list[bytes] = []
        self.falhas: dict[str, str] = {}
        self._emitiu: dict[tuple[bytes, bytes], bool] = {}
        self._lcrs: dict[bytes, x509.CertificateRevocationList | None] = {}
        self._lcr_ok: dict[tuple[bytes, bytes], bool] = {}
        self._situacoes: dict = {}
        self.carimbos_doc: list[tuple[int, dt.datetime, str]] = []

    # ---------------------------------------------------------------- leitura
    def _ler_dss(self) -> tuple[list[bytes], list[bytes], list[bytes]]:
        """Certificados, LCRs e respostas OCSP que vieram dentro do documento, com limite de quantidade e de tamanho."""
        try:
            self.dss = self.leitor.root["/DSS"]
        except Exception:  # noqa: BLE001 — sem DSS, ou malformado
            return [], [], []
        total, saida = 0, []
        for nome, maximo in (("/Certs", MAX_CERTIFICADOS_DSS), ("/CRLs", MAX_LCRS_DSS), ("/OCSPs", MAX_LCRS_DSS)):
            itens = []
            try:
                for ref in itertools.islice(self.dss.get(nome) or (), maximo):
                    dados = ref.get_object().data
                    total += len(dados)
                    if total > MAX_BYTES_DSS:
                        break
                    itens.append(dados)
            except MemoryError:
                raise
            except Exception:  # noqa: BLE001 — o que não dá para ler não ajuda a conferir
                log.info("DSS com itens ilegíveis")
            saida.append(itens)
        return tuple(saida)

    @staticmethod
    def _indexar(ders) -> dict[tuple, list[x509.Certificate]]:
        indice: dict[tuple, list[x509.Certificate]] = {}
        for d in dict.fromkeys(ders):
            if c := carregar(d):
                indice.setdefault(chave_do_nome(c.subject), []).append(c)
        return indice

    def conferir(self, campos) -> list[dict]:
        lidas, ruins = [], []
        ordem = {_limpo(nome, 120): i for i, (nome, _, _) in enumerate(campos, 1)}       # a do documento: por ela o relatório casa com o do núcleo
        for nome, valor, campo in campos:
            nome = _limpo(nome, 120)
            try:
                objeto = valor.get_object()
                sub = str(objeto.get("/SubFilter", ""))
                if sub not in ("/adbe.pkcs7.detached", "/ETSI.CAdES.detached", "/PBAD.PAdES", "/ETSI.RFC3161"):
                    ruins.append(self._ilegivel(nome, "O formato desta assinatura é antigo ou desconhecido e não é conferido aqui."))
                elif len(objeto.raw_get("/Contents")) > 2 * MAX_CMS:
                    ruins.append(self._ilegivel(nome, "Esta assinatura é grande demais para ser conferida."))
                else:
                    lidas.append(EmbeddedPdfSignature(self.leitor, campo, nome))
            except MemoryError:
                raise
            except Exception:  # noqa: BLE001 — uma assinatura malformada não derruba as outras
                ruins.append(self._ilegivel(nome, "Não foi possível ler esta assinatura."))
        lidas.sort(key=lambda s: s.signed_revision)
        prontos: dict[int, dict] = {}
        for quais in (True, False):      # carimbos do documento primeiro: eles provam a data das assinaturas anteriores
            for i, s in enumerate(lidas):
                if (s.sig_object.get("/SubFilter") == "/ETSI.RFC3161") is quais:
                    try:
                        prontos[i] = self._carimbo_do_documento(s) if quais else self._assinatura(s)
                    except MemoryError:
                        raise
                    except Exception as e:  # noqa: BLE001 — o registro leva só o tipo do erro
                        log.warning("assinatura não conferida: %s", type(e).__name__)
                        prontos[i] = self._ilegivel(_limpo(s.fq_name, 120), "Não foi possível conferir esta assinatura.")
        return [r | {"ordem": ordem[r["campo"]]} for r in [*(prontos[i] for i in range(len(lidas))), *ruins]]

    @staticmethod
    def _ilegivel(campo: str, motivo: str) -> dict:
        return {"classe": "assinatura", "campo": campo, "resultado": "incompleta", "conclusao": motivo, "certificado": "",
                "itens": [item("integridade", NAO_CONFERIDO, motivo)]}

    # ---------------------------------------------------------------- integridade
    def _integridade(self, sd, certs: SignedDataCerts, tipo: str, resumo) -> tuple[str, str]:
        info = extract_signer_info(sd)
        algoritmo = str(info["digest_algorithm"]["algorithm"].native)
        try:
            dados = resumo(algoritmo)
        except (UnsupportedAlgorithm, AttributeError, ValueError, NotImplementedError, KeyError):
            return NAO_CONFERIDO, f"A assinatura usa um algoritmo de resumo que esta versão não conhece ({_limpo(algoritmo, 40)})."
        try:
            intacta, confere = validate_sig_integrity(info, certs.signer_cert, tipo, dados, VALIDADOR)
        except _SemSuporte as e:
            return NAO_CONFERIDO, f"A assinatura usa um algoritmo que esta versão não conhece ({_limpo(e, 40)})."
        except MemoryError:
            raise
        except Exception:  # noqa: BLE001 — estrutura fora do padrão ou certificado trocado
            return REPROVADO, "A assinatura está malformada ou não corresponde ao certificado que a acompanha."
        if not intacta:
            return REPROVADO, "O conteúdo assinado mudou: o resumo calculado agora não é o que foi assinado."
        if not confere:
            return REPROVADO, "A assinatura não confere com a chave do certificado."
        fraco = next((_FRACOS[a] for a in (algoritmo, _resumo_da_assinatura(info)) if a in _FRACOS), "")
        if fraco:
            return NAO_CONFERIDO, f"O resumo confere, mas foi feito com {fraco}, que já não garante que o conteúdo é o mesmo."
        return CONFIRMADO, "O trecho assinado está como foi assinado e a assinatura confere com o certificado."

    def _alteracoes(self, s: EmbeddedPdfSignature, integra: str, artigo: str) -> tuple[str, str]:
        if integra != CONFIRMADO:
            return NAO_CONFERIDO, "Depende da integridade."
        if self.leitor.xrefs.hybrid_xrefs_present:
            return NAO_CONFERIDO, "O arquivo tem dois índices diferentes (referência híbrida); programas diferentes podem mostrar conteúdos diferentes."
        try:
            s.coverage = s.evaluate_signature_coverage()
            if s.coverage < SignatureCoverageLevel.ENTIRE_REVISION:
                return REPROVADO, f"{artigo} não cobre o documento como deveria: há conteúdo de fora."
            if s.coverage == SignatureCoverageLevel.ENTIRE_FILE:
                return CONFIRMADO, f"Nada foi acrescentado ao arquivo depois d{artigo[0].lower()} {artigo[2:]}."
            s.diff_result = s.evaluate_modifications(DEFAULT_DIFF_POLICY)
            s._integrity_checked = True
            aceito = s.summarise_integrity_info()["docmdp_ok"]
        except MemoryError:
            raise
        except Exception:  # noqa: BLE001
            return NAO_CONFERIDO, "Há acréscimos depois da assinatura e não foi possível analisá-los."
        if not isinstance(s.diff_result, DiffResult) or not aceito:
            return REPROVADO, "O documento foi alterado depois da assinatura, com mudanças além de outras assinaturas ou do preenchimento permitido."
        if s.diff_result.modification_level <= ModificationLevel.LTA_UPDATES:
            return CONFIRMADO, "Depois só entraram dados de conferência ou carimbos de tempo."
        return CONFIRMADO, "Depois só entraram outras assinaturas ou o preenchimento de campos."

    # ---------------------------------------------------------------- cadeia
    def _foi_emitido(self, c: x509.Certificate, emissor: x509.Certificate, gasto: list[int]) -> bool:
        chave = (_der(c), _der(emissor))
        if chave not in self._emitiu:
            gasto[0] += 1
            if gasto[0] > MAX_TENTATIVAS:
                raise _Esgotado
            try:
                conferir_emissao(c, emissor)
                self._emitiu[chave] = True
            except (UnsupportedAlgorithm, TypeError) as e:
                raise _SemSuporte(c.signature_algorithm_oid.dotted_string) from e
            except (InvalidSignature, ValueError):
                self._emitiu[chave] = False
        return self._emitiu[chave]

    def _subir(self, c: x509.Certificate, extras: dict, gasto: list[int], caminho: list, maior: list) -> list | None:
        """Busca em profundidade do certificado até uma raiz guardada. `maior` fica com o trecho mais longo que se conseguiu montar."""
        caminho = [*caminho, c]
        if len(caminho) > len(maior):
            maior[:] = caminho
        if _der(c) in self.por_der:
            return caminho
        if len(caminho) >= MAX_NIVEIS:
            return None
        de = chave_do_nome(c.issuer)
        for _, r in self.raizes:
            if chave_do_nome(r.subject) == de and self._foi_emitido(c, r, gasto):
                return [*caminho, r]
        for a in (*extras.get(de, ()), *self.indice.get(de, ())):
            if a not in caminho and e_autoridade(a) and self._foi_emitido(c, a, gasto) and (r := self._subir(a, extras, gasto, caminho, maior)):
                return r
        return None

    def _cadeia(self, certs: SignedDataCerts, quando: dt.datetime) -> _Cadeia:
        """Acha o caminho até uma raiz guardada e confere as regras dele na data `quando` (a validade é outro item)."""
        folha = carregar(certs.signer_cert.dump())
        if folha is None:
            return _Cadeia(NAO_CONFERIDO, "desconhecida", "Não foi possível ler o certificado de quem assinou.")
        outros = [d for c in itertools.islice(certs.other_certs, MAX_CERTIFICADOS) if len(d := c.dump()) <= MAX_CERTIFICADO]
        maior: list[x509.Certificate] = []
        try:
            caminho = self._subir(folha, self._indexar(outros), [0], [], maior)
        except _Esgotado:
            return _Cadeia(NAO_CONFERIDO, "desconhecida", "Há certificados demais com o mesmo nome; a cadeia não foi montada.")
        except _SemSuporte as e:
            return _Cadeia(NAO_CONFERIDO, "desconhecida", f"A cadeia usa um algoritmo que esta versão não conhece ({_limpo(e, 40)}).")
        if caminho is None:
            return self._sem_raiz(maior)
        raiz = self.por_der[_der(caminho[-1])]
        nome = nome_de(caminho[-1].subject)
        if raiz.situacao == "revogada":
            return _Cadeia(REPROVADO, "problema", f"A raiz {nome} não vale mais: {raiz.motivo or 'foi revogada'}.", caminho)
        if raiz.situacao != "confiavel":
            return _Cadeia(NAO_CONFERIDO, "desconhecida", f"A administração desta instalação retirou a confiança da raiz {nome}.", caminho)
        estado, motivo = self._regras(caminho, quando)
        if estado == REPROVADO:
            return _Cadeia(REPROVADO, "problema", motivo, caminho)
        if estado == NAO_CONFERIDO:
            return _Cadeia(NAO_CONFERIDO, "desconhecida", motivo, caminho)
        if raiz.cadeia == "govbr":
            return _Cadeia(CONFIRMADO, "govbr", f"Cadeia do gov.br, até a raiz {nome} guardada nesta instalação. Não é ICP-Brasil.", caminho)
        return _Cadeia(CONFIRMADO, "icp", f"Vai até a raiz {nome}, guardada nesta instalação.", caminho)

    def _sem_raiz(self, trecho: list[x509.Certificate]) -> _Cadeia:
        topo = trecho[-1]
        falta, org = nome_de(topo.issuer), _atributo(topo.issuer, NameOID.ORGANIZATION_NAME)
        nomes = [f"{_atributo(n)} {_atributo(n, NameOID.ORGANIZATION_NAME)}" for c in trecho for n in (c.subject, c.issuer)]
        if any(chave_do_nome(r.subject) == chave_do_nome(topo.issuer) for _, r in self.raizes):
            return _Cadeia(REPROVADO, "problema", f"O certificado diz que foi emitido por {falta}, mas a assinatura dessa raiz não confere.")
        if org != ORGANIZACAO_ICP and any(_GOVBR.search(n) for n in nomes[1:]):     # o nome do titular não decide
            return _Cadeia(NAO_CONFERIDO, "govbr", f"O certificado se apresenta como do gov.br ({nome_de(trecho[0].issuer)}), que usa uma cadeia própria, fora da "
                                                   "ICP-Brasil. A raiz do gov.br não está guardada nesta instalação ou não confere.")
        if org == ORGANIZACAO_ICP:
            if not self.tem_icp:
                return _Cadeia(NAO_CONFERIDO, "desconhecida", "As raízes da ICP-Brasil ainda não foram guardadas nesta instalação.")
            if fraco := resumo_fraco(topo):
                return _Cadeia(NAO_CONFERIDO, "desconhecida", f"A cadeia usa um algoritmo antigo ({fraco}), que já não dá garantia.")
            if len(trecho) >= MAX_NIVEIS:
                return _Cadeia(NAO_CONFERIDO, "desconhecida", f"A cadeia tem mais de {MAX_NIVEIS} níveis e não foi conferida.")
            if chave_do_nome(topo.subject) == chave_do_nome(topo.issuer):
                return _Cadeia(NAO_CONFERIDO, "desconhecida", f"A raiz {falta} não está guardada nesta instalação. Quem administra pode atualizar as raízes.")
            guardadas = self.indice.get(chave_do_nome(topo.issuer), ())
            if guardadas and not any(self._emitiu.get((_der(topo), _der(a))) for a in guardadas):
                return _Cadeia(NAO_CONFERIDO, "desconhecida", f"O certificado diz que foi emitido por {falta}, mas a assinatura não confere com a dessa autoridade "
                                                              "guardada nesta instalação. Pode ser falso, ou de outra autoridade com o mesmo nome.")
            return _Cadeia(NAO_CONFERIDO, "desconhecida", f"Falta o certificado da autoridade {falta}. Ele não veio no documento nem está nesta instalação.")
        return _Cadeia(REPROVADO, "outra", f"O certificado foi emitido por {falta}, que não é da ICP-Brasil.")

    def _regras(self, caminho: list[x509.Certificate], quando: dt.datetime) -> tuple[str, str]:
        """RFC 5280 sobre o caminho exato. A data entra limitada ao período em que todos os certificados valiam juntos."""
        inicio, fim = max(c.not_valid_before_utc for c in caminho), min(c.not_valid_after_utc for c in caminho)
        if inicio > fim:
            return REPROVADO, "Os certificados da cadeia nunca valeram ao mesmo tempo."
        uso = _extensao(caminho[0], x509.KeyUsage)
        if uso is not None and not (uso.digital_signature or uso.content_commitment):
            return REPROVADO, "O certificado não foi emitido para assinar."
        certs = [ax509.Certificate.load(_der(c)) for c in caminho]
        try:
            contexto = ValidationContext(trust_roots=[certs[-1]], moment=min(max(quando, inicio), fim), allow_fetching=False, revocation_mode="soft-fail")
            asyncio.run(async_validate_path(contexto, ValidationPath(CertTrustAnchor(certs[-1]), certs[-2:0:-1], certs[0])))
        except DisallowedAlgorithmError:
            return NAO_CONFERIDO, "A cadeia usa um algoritmo antigo, que já não dá garantia."
        except PathValidationError as e:
            if "unsupported critical extension" in str(e):
                return NAO_CONFERIDO, "Um certificado da cadeia traz uma exigência que esta versão não conhece."
            if "could not be verified" in str(e):         # as assinaturas já foram conferidas em _subir: aqui é a segunda biblioteca que não conhece
                return NAO_CONFERIDO, "A cadeia usa um algoritmo que esta versão não conhece por inteiro."
            return REPROVADO, "A cadeia de certificados não segue as regras do padrão."
        except MemoryError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("cadeia não conferida: %s", type(e).__name__)
            return NAO_CONFERIDO, "Não foi possível conferir as regras da cadeia de certificados."
        return CONFIRMADO, ""

    # ---------------------------------------------------------------- data
    def _carimbo(self, sd, resumo) -> tuple[dt.datetime | None, str, str]:
        """(hora, autoridade, por que não vale): um carimbo de tempo só prova a data se for da ICP-Brasil e não estiver revogado."""
        certs = extract_certs_for_validation(sd)
        quem = nome_de(carregar(certs.signer_cert.dump()).subject)
        hora, estado, motivo = self._ler_carimbo(sd, certs, resumo)
        if estado != CONFIRMADO:
            return None, quem, motivo
        cadeia = self._cadeia(certs, hora)
        if not cadeia.icp:
            return None, quem, cadeia.motivo
        if not _valiam(cadeia.certs, hora):
            return None, quem, "O certificado do carimbo não valia na hora do carimbo."
        estado, motivo, _ = self._revogacao(cadeia.certs, _Data(hora, "carimbo", CONFIRMADO, ""))
        return (hora, quem, "") if estado == CONFIRMADO else (None, quem, motivo)

    def _ler_carimbo(self, sd, certs: SignedDataCerts, resumo) -> tuple[dt.datetime | None, str, str]:
        conteudo = sd["encap_content_info"]["content"]
        info = conteudo.parsed
        hora = info["gen_time"].native
        marca = info["message_imprint"]
        estado, motivo = self._integridade(sd, certs, "tst_info", lambda a: _resumir(bytes(conteudo), a))
        if estado != CONFIRMADO:
            return hora, estado, motivo
        if (nome := str(marca["hash_algorithm"]["algorithm"].native)) in _FRACOS:
            return hora, NAO_CONFERIDO, f"O carimbo usa {_FRACOS[nome]}, que já não dá garantia."
        try:
            igual = resumo(nome) == marca["hashed_message"].native
        except (UnsupportedAlgorithm, AttributeError, ValueError, NotImplementedError, KeyError):
            return hora, NAO_CONFERIDO, "O carimbo usa um algoritmo de resumo que esta versão não conhece."
        if not igual:
            return hora, REPROVADO, "O carimbo é de outro conteúdo."
        uso = _extensao(carregar(certs.signer_cert.dump()), x509.ExtendedKeyUsage)
        if uso is None or ExtendedKeyUsageOID.TIME_STAMPING not in uso:
            return hora, REPROVADO, "O certificado usado não foi emitido para carimbo de tempo."
        return hora, CONFIRMADO, motivo

    def _data(self, s: EmbeddedPdfSignature) -> _Data:
        provas, recusas = [], []
        with contextlib.suppress(ValueError, KeyError, TypeError):
            for sd in itertools.islice(extract_tst_data_iter(s.signer_info, signed=False), MAX_CARIMBOS):
                try:
                    hora, quem, motivo = self._carimbo(sd, lambda a: _resumir(s.signer_info["signature"].native, a))
                except MemoryError:
                    raise
                except Exception:  # noqa: BLE001
                    hora, quem, motivo = None, "origem desconhecida", "Não foi possível ler o carimbo."
                provas.append((hora, "carimbo", quem)) if hora else recusas.append((quem, motivo))
        provas += [(hora, "documento", quem) for revisao, hora, quem in self.carimbos_doc if revisao > s.signed_revision]
        if provas:
            hora, origem, quem = min(provas, key=lambda x: x[0])
            return _Data(hora, origem, CONFIRMADO, f"Carimbo de tempo {'do documento ' if origem == 'documento' else ''}de {quem}, em {_hora(hora)}.")
        nota = f" Há um carimbo de tempo de {recusas[0][0]}, que não foi considerado. {recusas[0][1]}" if recusas else ""
        try:
            declarada = s.self_reported_timestamp
            declarada = declarada.replace(tzinfo=BRASILIA) if declarada and declarada.tzinfo is None else declarada
            texto = _hora(declarada) if declarada else ""
        except Exception:  # noqa: BLE001 — data malformada é o mesmo que nenhuma
            declarada = None
        if declarada is None:
            return _Data(None, "ausente", NAO_CONFERIDO, "A assinatura não diz quando foi feita." + nota)
        futuro = " Ela está no futuro." if declarada > self.agora + dt.timedelta(days=1) else ""
        return _Data(declarada, "declarada", NAO_CONFERIDO, f"{texto} é só a data declarada por quem assinou; não há carimbo de tempo que a comprove.{futuro}{nota}")

    def _validade(self, certs: list[x509.Certificate], data: _Data) -> tuple[str, str]:
        folha = certs[0]
        de, ate = folha.not_valid_before_utc, folha.not_valid_after_utc
        periodo = f"O certificado vale de {dia(de)} a {dia(ate)}"
        if data.provada:
            if _valiam(certs, data.valor):
                return CONFIRMADO, f"{periodo} e estava em vigor na data do carimbo ({dia(data.valor)})."
            return REPROVADO, f"{periodo} e o carimbo é de {dia(data.valor)}, fora desse período."
        if data.valor and not de - FOLGA <= data.valor <= ate + FOLGA:
            return REPROVADO, f"{periodo} e a própria assinatura diz ter sido feita em {dia(data.valor)}, fora desse período."
        if _valiam(certs, self.agora):
            return CONFIRMADO, f"{periodo} e está em vigor hoje ({dia(self.agora)})."
        if self.agora < de:
            return NAO_CONFERIDO, f"{periodo}: ainda não começou a valer."
        return NAO_CONFERIDO, f"{periodo}. A cadeia já venceu e a data da assinatura não é comprovada."

    # ---------------------------------------------------------------- revogação
    def _revogacao(self, certs: list[x509.Certificate], data: _Data) -> tuple[str, str, str]:
        """(estado, motivo, pendência para a conclusão): confere quem assinou e todas as autoridades abaixo da raiz."""
        quando = data.valor if data.provada else self.agora
        faltas, notas, incertas, fontes = [], [], [], []
        for i in range(len(certs) - 2, -1, -1):          # da autoridade mais alta para baixo: quem está revogado não responde pelos outros
            c, emissor = certs[i], certs[i + 1]
            s, nome = self._situacao(c, emissor, quando), nome_de(c.subject)
            if not s.sabe:
                faltas.append(f"não há LCR em dia da autoridade {nome_de(emissor.subject)} ({s.motivo})")
                continue
            if s.revogado_em is None:
                fontes.append(s.fonte)
                continue
            texto = f"O certificado de {nome} foi revogado em {dia(s.revogado_em)}"
            if data.valor and s.revogado_em <= data.valor:
                return REPROVADO, f"{texto}, antes da assinatura ({dia(data.valor)}).", ""
            if data.provada:
                notas.append(f"{texto}, depois da data do carimbo.")
                fontes.append(s.fonte)
            else:
                incertas.append((f"{texto}, e a data da assinatura não é comprovada.",
                                 f"{'o certificado foi revogado' if i == 0 else 'uma autoridade da cadeia foi revogada'} em {dia(s.revogado_em)} "
                                 "e a data da assinatura não é comprovada"))
        if incertas:
            return NAO_CONFERIDO, *incertas[-1]
        if faltas:
            return NAO_CONFERIDO, f"Revogação não conferida: {faltas[0]}.", "revogação não conferida"
        return CONFIRMADO, " ".join([f"Não revogado em {dia(quando)}, segundo {'; '.join(dict.fromkeys(reversed(fontes)))}." if not notas else
                                     f"Não estava revogado em {dia(quando)}.", *notas]), ""

    def _situacao(self, c: x509.Certificate, emissor: x509.Certificate, quando: dt.datetime) -> _Situacao:
        chave = (_der(c), quando)
        if chave not in self._situacoes:
            self._situacoes[chave] = self._consultar(c, emissor, quando)
        return self._situacoes[chave]

    def _consultar(self, c: x509.Certificate, emissor: x509.Certificate, quando: dt.datetime, so_lcr: bool = False) -> _Situacao:
        motivos: list[str] = []
        servem: list[tuple[x509.CertificateRevocationList, str]] = []

        def tentar(ders, origem: str) -> bool:
            achou = False
            for der in ders:
                lista, motivo = self._lista(der, c, emissor, quando)
                if lista is not None:
                    servem.append((lista, origem))
                    achou = True
                elif motivo:
                    motivos.append(motivo)
            return achou

        tentar(self.lcrs_dss, "do documento")
        tentar(self.fontes.guardadas(emissor), "guardada")
        tentar(self.baixadas, "da internet")
        venceu = c.not_valid_after_utc < self.agora
        if not venceu and not any(li.next_update_utc >= self.agora for li, _ in servem):
            for url in _enderecos_lcr(c)[:MAX_PONTOS]:
                try:
                    der = self._buscar(url, "lcr")
                except Indisponivel as e:
                    motivos.append(str(e))
                    continue
                if tentar([der], "da internet"):
                    self.baixadas.append(der)
                    self.fontes.guardar(url, der)
                    break
        if servem:
            revogacoes = [r for li, _ in servem if (r := _revogado_na_lista(li, c)) is not None]
            lista, origem = max(servem, key=lambda x: x[0].last_update_utc)
            return _Situacao(True, min(revogacoes, default=None), f"a LCR {origem} de {nome_de(emissor.subject)}, de {dia(lista.last_update_utc)}")
        if so_lcr:
            return _Situacao(False, motivo=next(iter(motivos), "nenhuma foi guardada"))
        return self._por_ocsp(c, emissor, quando, venceu, motivos)

    def _buscar(self, url: str, tipo: str) -> bytes:
        if url in self.falhas:
            raise Indisponivel(self.falhas[url])
        if self.buscas >= MAX_BUSCAS:
            raise Indisponivel("o limite de buscas por documento foi atingido")
        if self.tempo_buscas >= MAX_TEMPO_BUSCAS_S:
            raise Indisponivel("as buscas deste documento passaram do tempo")
        self.buscas += 1
        inicio = time.monotonic()
        try:
            return self.fontes.buscar(url, tipo)
        except Indisponivel as e:
            self.falhas[url] = str(e)
            raise
        finally:
            self.tempo_buscas += time.monotonic() - inicio

    def _lista(self, der: bytes, c: x509.Certificate, emissor: x509.Certificate, quando: dt.datetime) -> tuple[x509.CertificateRevocationList | None, str]:
        """A LCR, se servir para este certificado nesta data; senão, o motivo (vazio quando a lista é de outra autoridade)."""
        sha = hashlib.sha256(der).digest()
        if sha not in self._lcrs:
            self._lcrs[sha] = ler_lcr(der)
        lista = self._lcrs[sha]
        if lista is None:
            return None, "o arquivo recebido não é uma LCR"
        if chave_do_nome(lista.issuer) != chave_do_nome(c.issuer):
            return None, ""
        chave = (sha, _der(emissor))
        if chave not in self._lcr_ok:
            self._lcr_ok[chave] = assinatura_da_lcr_confere(lista, emissor)
        if not self._lcr_ok[chave]:
            return None, "a assinatura da LCR não confere"
        if not _alcance_serve(lista, c):
            return None, "a LCR não é a lista completa deste certificado"
        if lista.last_update_utc > self.agora + FOLGA:
            return None, "a LCR tem data no futuro"
        if lista.next_update_utc < quando:
            return None, f"a que existe venceu em {dia(lista.next_update_utc)}"
        if lista.last_update_utc > c.not_valid_after_utc and not _guarda_vencidos(lista, c):
            return None, "a LCR é posterior ao vencimento do certificado e pode já não citá-lo"
        return lista, ""

    def _por_ocsp(self, c: x509.Certificate, emissor: x509.Certificate, quando: dt.datetime, venceu: bool, motivos: list[str]) -> _Situacao:
        for der in self.ocsps_dss:
            if (r := self._resposta_ocsp(der, c, emissor, quando)) is not None:
                return r
        urls = [] if venceu else _enderecos_ocsp(c)
        if urls:
            pedido = ocsp.OCSPRequestBuilder().add_certificate(c, emissor, hashes.SHA1()).build().public_bytes(Encoding.DER)   # SHA-1 só identifica o emissor
            try:
                der = self._buscar(f"{urls[0].rstrip('/')}/{quote(base64.b64encode(pedido).decode(), safe='')}", "ocsp")
                if (r := self._resposta_ocsp(der, c, emissor, quando)) is not None:
                    return r
                motivos.append("a resposta OCSP não serve para este certificado")
            except Indisponivel as e:
                motivos.append(str(e))
        return _Situacao(False, motivo=next(iter(motivos), "nenhuma foi guardada e o certificado não diz onde buscar"))

    def _resposta_ocsp(self, der: bytes, c: x509.Certificate, emissor: x509.Certificate, quando: dt.datetime) -> _Situacao | None:
        try:
            r = ocsp.load_der_ocsp_response(der)
            if r.response_status != ocsp.OCSPResponseStatus.SUCCESSFUL:
                return None
            basica = aocsp.OCSPResponse.load(der).basic_ocsp_response
            chave = ax509.Certificate.load(_der(emissor)).public_key["public_key"].contents[1:]
            quem = next((x for x in (emissor, *itertools.islice(r.certificates, 5)) if _responde(r, x)), None)
            if quem is None:
                return None
            VALIDADOR.validate_signature(basica["signature"].native, basica["tbs_response_data"].dump(), ax509.Certificate.load(_der(quem)).public_key,
                                         basica["signature_algorithm"])
            if quem != emissor and not self._delegado(quem, emissor):
                return None
            for u in itertools.islice(r.responses, 20):
                a = u.hash_algorithm
                if (u.serial_number, u.issuer_name_hash, u.issuer_key_hash) != (c.serial_number, _resumir(c.issuer.public_bytes(), a), _resumir(chave, a)):
                    continue
                if u.this_update_utc > c.not_valid_after_utc:       # quem responde pode já ter esquecido um certificado vencido
                    continue
                if u.this_update_utc > self.agora + FOLGA or (u.next_update_utc or u.this_update_utc + dt.timedelta(days=1)) < quando:
                    continue
                if u.certificate_status == ocsp.OCSPCertStatus.UNKNOWN:
                    return None
                return _Situacao(True, u.revocation_time_utc, f"a resposta OCSP de {nome_de(emissor.subject)}, de {dia(u.this_update_utc)}")
        except MemoryError:
            raise
        except Exception:  # noqa: BLE001 — resposta malformada ou assinatura que não confere: não serve
            return None
        return None

    def _delegado(self, quem: x509.Certificate, emissor: x509.Certificate) -> bool:
        """Quem responde pela autoridade precisa valer hoje. As datas da resposta não servem de prova: são escritas por quem tem a chave, e uma chave
        vencida ou revogada escreveria uma data antiga."""
        uso = _extensao(quem, x509.ExtendedKeyUsage)
        if uso is None or ExtendedKeyUsageOID.OCSP_SIGNING not in uso or not _valiam([quem], self.agora) or not self._foi_emitido(quem, emissor, [0]):
            return False
        if _extensao(quem, x509.OCSPNoCheck) is not None:          # RFC 6960, 4.2.2.2.1: a autoridade dispensa a consulta sobre ele
            return True
        s = self._consultar(quem, emissor, self.agora, so_lcr=True)
        return s.sabe and s.revogado_em is None

    # ---------------------------------------------------------------- política
    def _politica(self, s: EmbeddedPdfSignature) -> tuple[str, str]:
        assinados = {a["type"].dotted: a for a in s.signer_info["signed_attrs"]} if s.signer_info["signed_attrs"] is not core.VOID else {}
        try:
            oid = assinados[_ATRIBUTO_POLITICA]["values"][0].chosen["sig_policy_id"].dotted
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            return NAO_CONFERIDO, "A assinatura não declara uma política da ICP-Brasil (AD-RB, AD-RT, AD-RC ou AD-RA)."
        m = _POLITICA.fullmatch(oid)
        if not m or int(m.group(1)) not in POLITICAS:
            return NAO_CONFERIDO, f"A assinatura declara a política {_limpo(oid, 60)}, que não é uma das políticas de PDF do ITI."
        sigla, nivel = POLITICAS[int(m.group(1))], int(m.group(1))
        nome, faltas = f"{sigla} v1.{m.group(2) or 0}", []
        faltas += [f"a entrada {k[1:]}" for k in ("/Type", "/Filter", "/SubFilter", "/Contents", "/ByteRange") if k not in s.sig_object]
        if s.sig_object.get("/SubFilter") != "/PBAD.PAdES":
            faltas.append("o formato PBAD.PAdES")
        faltas += [f"o atributo {n}" for o, n in (("1.2.840.113549.1.9.3", "contentType"), ("1.2.840.113549.1.9.4", "messageDigest"),
                                                  ("1.2.840.113549.1.9.16.2.47", "signingCertificateV2")) if o not in assinados]
        if nivel >= 12 and next(iter(extract_tst_data_iter(s.signer_info, signed=False)), None) is None:
            faltas.append("o carimbo de tempo da assinatura")
        if nivel >= 13:
            faltas += self._faltas_no_dss(s, nivel)
        if faltas:
            return REPROVADO, f"A assinatura declara a política {nome}, mas falta {_juntar(faltas)}."
        return NAO_CONFERIDO, (f"A assinatura declara a política {nome} e tem os elementos que ela exige. O resumo da política e a lista de políticas "
                               "aprovadas (LPA) não foram conferidos.")

    def _faltas_no_dss(self, s: EmbeddedPdfSignature, nivel: int) -> list[str]:
        try:
            faltas = [] if self.dss else ["o DSS (dados para conferir no futuro)"]
            if self.dss:
                chave = "/" + hashlib.sha1(s.pkcs7_content, usedforsecurity=False).hexdigest().upper()
                vri = self.dss.get("/VRI") or {}
                faltas += [] if self.dss.get("/Certs") else ["os certificados no DSS"]
                faltas += [] if self.dss.get("/CRLs") or self.dss.get("/OCSPs") else ["a revogação no DSS"]
                faltas += [] if chave in vri else ["a entrada desta assinatura no DSS (VRI)"]
                if nivel >= 14:
                    faltas += [f"{k[1:]} no DSS" for k in ("/PBAD_PolicyArtifacts", "/PBAD_LpaArtifacts", "/PBAD_LpaSignatures") if k not in self.dss]
        except Exception:  # noqa: BLE001
            faltas = ["um DSS legível"]
        if not any(x.sig_object.get("/SubFilter") == "/ETSI.RFC3161" and x.signed_revision > s.signed_revision for x in self.leitor.embedded_signatures):
            faltas.append("o carimbo de tempo do documento")
        return faltas

    # ---------------------------------------------------------------- resposta
    def _assinatura(self, s: EmbeddedPdfSignature) -> dict:
        certs = extract_certs_for_validation(s.signed_data)
        self._aproveitar_do_cms(s)
        integra, motivo_i = self._integridade(s.signed_data, certs, "data", s.compute_digest)
        data = self._data(s) if integra != REPROVADO else _Data(None, "ausente", NAO_CONFERIDO, "Depende da integridade.")
        return self._responder(s, certs, "assinatura", integra, motivo_i, data)

    def _carimbo_do_documento(self, s: EmbeddedPdfSignature) -> dict:
        certs = extract_certs_for_validation(s.signed_data)
        hora, integra, motivo = self._ler_carimbo(s.signed_data, certs, s.compute_digest)
        data = _Data(hora, "carimbo", CONFIRMADO, f"Hora marcada pela autoridade de carimbo: {_hora(hora)}.")
        r = self._responder(s, certs, "carimbo", integra, motivo, data)
        if r["resultado"] == "icp_brasil":
            self.carimbos_doc.append((s.signed_revision, hora, r["titular"]["nome"]))
        else:
            r["itens"] = [i | {"estado": NAO_CONFERIDO} if i["id"] == "data" else i for i in r["itens"]]
        return r

    def _aproveitar_do_cms(self, s: EmbeddedPdfSignature) -> None:
        """LCRs que alguns programas põem dentro da própria assinatura (atributo da Adobe)."""
        with contextlib.suppress(Exception):
            for a in s.signer_info["signed_attrs"]:
                if a["type"].dotted == _ATRIBUTO_REVOGACAO:
                    v = a["values"][0]
                    self.lcrs_dss += [x.dump() for x in itertools.islice(v["crl"] or (), 10)]
                    self.ocsps_dss += [x.dump() for x in itertools.islice(v["ocsp"] or (), 10)]

    def _responder(self, s: EmbeddedPdfSignature, certs: SignedDataCerts, classe: str, integra: str, motivo: str, data: _Data) -> dict:
        folha = carregar(certs.signer_cert.dump())
        cadeia = self._cadeia(certs, data.valor if data.provada else self.agora)
        e: dict[str, tuple[str, str]] = {"integridade": (integra, motivo)}
        e["alteracoes"] = self._alteracoes(s, integra, "A assinatura" if classe == "assinatura" else "O carimbo")
        e["cadeia"] = cadeia.estado, cadeia.motivo
        titular = _titular(folha, self.mostrar_cpf) if folha else {"nome": "sem nome"}
        sigla, descricao = tipo_do_certificado(folha) if folha and cadeia.icp else ("", "")
        if sigla and classe == "assinatura" and sigla[0] in "ST" and sigla[1:].isdigit():
            e["tipo"] = REPROVADO, f"Tipo {sigla}, de {descricao}: não é para assinar documentos."
        elif sigla:
            e["tipo"] = CONFIRMADO, f"Tipo {sigla}: {descricao}."
        elif cadeia.icp:
            e["tipo"] = NAO_CONFERIDO, "O certificado não informa um tipo que esta versão conheça."
        else:
            e["tipo"] = NAO_CONFERIDO, "Só se aplica a certificado com a raiz ICP-Brasil confirmada."
        if classe == "assinatura":
            documento = ", ".join(f"{r} {titular[k]}" for k, r in (("cnpj", "CNPJ"), ("cpf", "CPF do responsável" if "cnpj" in titular else "CPF")) if k in titular)
            quem = titular["nome"] + (f" ({documento})" if documento else "")
            if integra != CONFIRMADO:        # qualquer um pode juntar o certificado de outra pessoa a um arquivo
                e["titular"] = NAO_CONFERIDO, f"O certificado é de {quem}, mas isso não prova quem assinou: a integridade não foi confirmada."
            else:
                e["titular"] = (CONFIRMADO, f"{quem}.") if cadeia.estado == CONFIRMADO else (NAO_CONFERIDO, f"O certificado diz ser de {quem}, sem que a cadeia o confirme.")
        e["data"] = data.estado, data.motivo
        vigentes = cadeia.certs or ([folha] if folha else [])
        e["validade"] = self._validade(vigentes, data) if vigentes else (NAO_CONFERIDO, "Não foi possível ler o certificado.")
        pendente = ""
        if cadeia.icp:         # só agora: os endereços de LCR vêm de dentro do certificado
            estado, motivo, pendente = self._revogacao(cadeia.certs, data)
            e["revogacao"] = estado, motivo
        else:
            e["revogacao"] = NAO_CONFERIDO, "Revogação não conferida: a LCR só é buscada quando a cadeia chega a uma raiz da ICP-Brasil."
        if classe == "assinatura":
            e["politica"] = self._politica(s)
        resultado, conclusao = self._concluir(classe, e, cadeia, sigla, data, pendente, folha)
        return {"classe": classe, "campo": _limpo(s.fq_name, 120), "resultado": resultado, "conclusao": conclusao, "tipo_certificado": sigla, "titular": titular,
                "emissor": nome_de(folha.issuer) if folha else "", "certificado": format(folha.serial_number, "x") if folha else "",
                "cadeia": [nome_de(c.subject) for c in cadeia.certs], "data": {"valor": data.valor.isoformat() if data.valor else None, "origem": data.origem},
                "itens": [item(k, *v) for k, v in e.items()]}

    def _concluir(self, classe: str, e: dict[str, tuple[str, str]], cadeia: _Cadeia, sigla: str, data: _Data, pendente: str, folha) -> tuple[str, str]:
        """(resultado, frase). Resultados: icp_brasil, incompleta, com_problema, outra_cadeia e govbr."""
        quem, integro, feito = ("A assinatura", "Assinatura íntegra", "feita") if classe == "assinatura" else ("O carimbo", "Carimbo de tempo íntegro", "feito")
        estado = {k: v[0] for k, v in e.items()}
        motivo = {k: v[1] for k, v in e.items()}
        if estado["integridade"] == REPROVADO:
            return "com_problema", f"{quem} não está {integro.rpartition(' ')[2]}. {motivo['integridade']}"
        if estado["integridade"] == NAO_CONFERIDO:
            return "incompleta", f"{quem} não pôde ser {'conferida' if classe == 'assinatura' else 'conferido'}. {motivo['integridade']}"
        if estado["alteracoes"] == REPROVADO:
            return "com_problema", f"O trecho assinado está íntegro. {motivo['alteracoes']}"
        if cadeia.classe == "govbr":
            como = "certificado do gov.br" if cadeia.estado == CONFIRMADO else "certificado que se apresenta como do gov.br, cadeia não conferida aqui"
            return "govbr", f"{integro}, {feito} com {como}. Não é ICP-Brasil."
        if cadeia.classe == "outra":
            return "outra_cadeia", f"{integro}, mas o certificado não é da ICP-Brasil (emissor: {nome_de(folha.issuer)})."
        if cadeia.classe == "problema":
            return "com_problema", f"{integro}, mas o certificado não é aceito. {cadeia.motivo}"
        if not cadeia.icp:
            return "incompleta", f"{integro}, mas não foi possível confirmar que o certificado é da ICP-Brasil. {cadeia.motivo}"
        feita = f"{integro}, {feito} com certificado ICP-Brasil" + (f" do tipo {sigla}" if sigla else "")
        if estado["tipo"] == REPROVADO:
            return "com_problema", f"{feita}, que não é para assinar documentos."
        if estado["validade"] == REPROVADO:
            return "com_problema", f"{feita}, mas fora do período dele. {motivo['validade']}"
        if estado["revogacao"] == REPROVADO:
            return "com_problema", f"{feita}, mas revogado. {motivo['revogacao']}"
        pendencias = []
        if estado["alteracoes"] == NAO_CONFERIDO:
            pendencias.append("os acréscimos ao arquivo não puderam ser analisados")
        if estado["validade"] == NAO_CONFERIDO:
            pendencias.append(f"o certificado está vencido desde {dia(folha.not_valid_after_utc)} e a data da assinatura não é comprovada"
                              if folha.not_valid_after_utc < self.agora else "o período do certificado não pôde ser confirmado")
        if pendente:
            pendencias.append(pendente)
        if pendencias:
            return "incompleta", f"{feita}; {_juntar(pendencias)}."
        return "icp_brasil", f"{feita}, válido e não revogado em {dia(data.valor if data.provada else self.agora)}."


# ------------------------------------------------------------------ apoio
ITENS = {"integridade": "Integridade", "alteracoes": "Mudanças depois da assinatura", "cadeia": "Cadeia de certificados", "tipo": "Tipo do certificado", "titular": "Titular",
         "data": "Data", "validade": "Validade do certificado", "revogacao": "Revogação", "politica": "Política de assinatura"}


def item(id_: str, estado: str, motivo: str) -> dict:
    return {"id": id_, "nome": ITENS[id_], "estado": estado, "motivo": motivo}


def _juntar(partes: list[str]) -> str:
    return partes[0] if len(partes) == 1 else ", ".join(partes[:-1]) + " e " + partes[-1]


def _valiam(certs: list[x509.Certificate], quando: dt.datetime) -> bool:
    return all(c.not_valid_before_utc <= quando <= c.not_valid_after_utc for c in certs)


def _resumir(dados: bytes, algoritmo: str | hashes.HashAlgorithm) -> bytes:
    h = hashes.Hash(get_pyca_cryptography_hash(algoritmo) if isinstance(algoritmo, str) else algoritmo)
    h.update(dados)
    return h.finalize()


def _resumo_da_assinatura(info) -> str:
    try:
        return str(info["signature_algorithm"].hash_algo)
    except (ValueError, KeyError):
        return ""


def _enderecos(urls) -> list[str]:
    return list(dict.fromkeys(u for u in urls if urlsplit(u).scheme.lower() in ("http", "https") and len(u) <= 1000))


def _enderecos_lcr(c: x509.Certificate) -> list[str]:
    with contextlib.suppress(ValueError):
        return _enderecos(n.value for p in _extensao(c, x509.CRLDistributionPoints) or () if not p.reasons and not p.crl_issuer
                          for n in p.full_name or () if isinstance(n, x509.UniformResourceIdentifier))
    return []


def _enderecos_ocsp(c: x509.Certificate) -> list[str]:
    with contextlib.suppress(ValueError):
        return _enderecos(d.access_location.value for d in _extensao(c, x509.AuthorityInformationAccess) or ()
                          if d.access_method == AuthorityInformationAccessOID.OCSP and isinstance(d.access_location, x509.UniformResourceIdentifier))
    return []


def ler_lcr(der: bytes) -> x509.CertificateRevocationList | None:
    try:
        lista = x509.load_der_x509_crl(der)
        lista.issuer, lista.extensions      # noqa: B018 — malformada aparece aqui
        return lista if lista.next_update_utc else None
    except Exception:  # noqa: BLE001
        return None


def assinatura_da_lcr_confere(lista: x509.CertificateRevocationList, emissor: x509.Certificate) -> bool:
    uso = _extensao(emissor, x509.KeyUsage)
    try:
        return (uso is None or uso.crl_sign) and lista.is_signature_valid(emissor.public_key())
    except (TypeError, ValueError, UnsupportedAlgorithm, InvalidSignature):
        return False


def _alcance_serve(lista: x509.CertificateRevocationList, c: x509.Certificate) -> bool:
    """A lista é completa e fala deste certificado: nem parcial, nem indireta, nem só a diferença de outra."""
    if any(e.critical and e.oid not in _EXTENSOES_LCR for e in lista.extensions) or _extensao(lista, x509.DeltaCRLIndicator):
        return False
    d = _extensao(lista, x509.IssuingDistributionPoint)
    if d is None:
        return True
    if d.indirect_crl or d.only_some_reasons or d.only_contains_attribute_certs or d.relative_name:
        return False
    if (d.only_contains_ca_certs and not e_autoridade(c)) or (d.only_contains_user_certs and e_autoridade(c)):
        return False
    nomes = {n for p in _extensao(c, x509.CRLDistributionPoints) or () for n in p.full_name or ()}
    return not d.full_name or bool(nomes & set(d.full_name))


def _guarda_vencidos(lista: x509.CertificateRevocationList, c: x509.Certificate) -> bool:
    for e in lista.extensions:
        if e.oid == _LISTA_COM_VENCIDOS and isinstance(e.value, x509.UnrecognizedExtension):
            with contextlib.suppress(ValueError, TypeError):
                return core.GeneralizedTime.load(e.value.value).native <= c.not_valid_after_utc
    return False


def _revogado_na_lista(lista: x509.CertificateRevocationList, c: x509.Certificate) -> dt.datetime | None:
    """A data que vale: a da revogação ou, se a autoridade informou, a do comprometimento da chave."""
    r = lista.get_revoked_certificate_by_serial_number(c.serial_number)
    if r is None:
        return None
    antes = _extensao(r, x509.InvalidityDate)
    return min(r.revocation_date_utc, antes.invalidity_date_utc) if antes else r.revocation_date_utc


def _responde(r: ocsp.OCSPResponse, c: x509.Certificate) -> bool:
    if r.responder_name is not None:
        return chave_do_nome(r.responder_name) == chave_do_nome(c.subject)
    return r.responder_key_hash == hashlib.sha1(ax509.Certificate.load(_der(c)).public_key["public_key"].contents[1:], usedforsecurity=False).digest()
