"""Armazenamento local cifrado (envelope AES-256-GCM).

Cada objeto recebe uma chave de dados (DEK) aleatória. O conteúdo é cifrado com a DEK
(AAD = id do objeto, o que impede trocar arquivos de lugar). A DEK é cifrada pela chave
mestra (KEK) primária do chaveiro e guardada no banco, separada dos dados. A rotação cria
uma nova KEK primária; as antigas continuam disponíveis para leitura e podem ser
re-embrulhadas (recifrar_deks) sem reescrever os objetos.

O destino dos objetos cifrados é o disco local (padrão) ou um serviço compatível com S3 (ADR 59). Nos dois casos o
conteúdo sai daqui já cifrado; a chave mestra e as DEKs nunca saem do servidor.

Organizações (ADR 62): cada objeto pertence a uma organização. A DEK é embrulhada pela chave da organização, derivada
da chave mestra (HKDF-SHA-256 com o identificador da organização), com AAD = id do objeto + id da organização + id da
chave mestra: uma chave de dados não abre fora da sua organização, e trocar a organização de um objeto no banco o torna
ilegível. Objetos anteriores às organizações ficam com a DEK embrulhada pela chave mestra até a próxima recifragem.
Organizações que não são a principal guardam os objetos sob organizacoes/<id>/ e podem ter cota de armazenamento.

Residência (ADR 63): além do destino padrão, a instalação pode declarar destinos nomeados (AUTOSPDF_DESTINOS_ARQUIVO:
disco ou S3 com região, balde e prefixo). Cada organização grava no destino dela; cada objeto lembra onde está.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

log = logging.getLogger("autospdf.armazenamento")
_SOBRA_CIFRA = 12 + 16   # nonce + etiqueta do GCM
_BLOCO = 256 * 1024      # quanto do conteúdo passa pela memória de cada vez (ADR 73)
_TRECHO = 64 * 1024      # quanto o acesso direto decifra e confere de cada vez; divide _BLOCO (ADR 82)
MAX_LEITURA_INTEIRA = 64 * 1024 * 1024   # o acesso direto não devolve mais que isto de uma vez (ADR 79)
_MAIOR_OBJETO = 5 * 1024 ** 3             # o maior que o S3 aceita num pedido
_S3_NA_MEMORIA = 32 * 1024 * 1024        # objeto cifrado maior que isto espera em disco o envio ao S3


class ErroIntegridade(Exception):
    """Conteúdo cifrado não confere (alteração, troca de arquivo ou chave errada)."""


class DestinoIndisponivel(Exception):
    """Organização ou objeto num destino que este servidor não tem configurado (ADR 63)."""

    def __init__(self, nome: str) -> None:
        super().__init__(f"destino de armazenamento não configurado neste servidor: {nome}")
        self.nome = nome


class ErroDestinos(ValueError):
    """Arquivo de destinos nomeados inválido (AUTOSPDF_DESTINOS_ARQUIVO)."""


PADRAO = "padrao"
NOME_DESTINO = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_CAMPOS_DESTINO = {"local": {"tipo", "diretorio", "descricao"},
                   "s3": {"tipo", "endpoint", "regiao", "balde", "prefixo", "chave_acesso", "chave_acesso_arquivo", "segredo_arquivo",
                          "estilo_caminho", "enderecos_privados", "ca", "timeout_s", "descricao"}}


class CotaExcedida(Exception):
    """A organização chegaria além da cota de armazenamento com este objeto (ADR 62)."""

    def __init__(self, cota: int, uso: int, tamanho: int) -> None:
        super().__init__(f"cota de {cota} bytes: {uso} usados, {tamanho} pedidos")
        self.cota, self.uso, self.tamanho = cota, uso, tamanho


_INFO_ORGANIZACAO = b"autospdf/organizacao/v1/"
_TRAVA_COTA = 0x4F524741   # espaço das travas de cota (pg_advisory_xact_lock de dois inteiros)


def prefixo_da_organizacao(org_id: uuid.UUID, principal: bool) -> str:
    """Prefixo dos objetos da organização dentro do destino: a principal mantém o layout de sempre."""
    return "" if principal else f"organizacoes/{org_id.hex}/"


@dataclass
class Chaveiro:
    primaria: str
    chaves: dict[str, bytes]
    _assinatura: str | None = field(default=None, repr=False, compare=False)   # SHA-256 do arquivo na última leitura

    @staticmethod
    def _ler(caminho: Path) -> tuple[str, dict[str, bytes]]:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        chaves = {k: base64.b64decode(v) for k, v in dados["chaves"].items()}
        if dados["primaria"] not in chaves or any(len(v) != 32 for v in chaves.values()):
            raise ValueError("chaveiro inválido: primária ausente ou chave com tamanho diferente de 256 bits")
        return dados["primaria"], chaves

    @staticmethod
    def _marca(caminho: Path) -> str:
        return hashlib.sha256(caminho.read_bytes()).hexdigest()

    @classmethod
    def carregar(cls, caminho: Path) -> "Chaveiro":
        marca = cls._marca(caminho)
        primaria, chaves = cls._ler(caminho)
        return cls(primaria, chaves, marca)

    def recarregar(self, caminho: Path) -> bool:
        """Relê o arquivo se ele mudou (ADR 60). Aceita só acréscimos e a troca da primária por uma chave conhecida;
        mudar ou remover uma chave existente é recusado (ValueError) e nada muda em memória."""
        marca = self._marca(caminho)
        if marca == self._assinatura:
            return False
        primaria, chaves = self._ler(caminho)
        for kid, chave in self.chaves.items():
            if kid not in chaves:
                raise ValueError(f"o chaveiro em disco removeu a chave {kid}; a mudança foi ignorada")
            if not hmac.compare_digest(chaves[kid], chave):
                raise ValueError(f"o chaveiro em disco mudou a chave {kid}; a mudança foi ignorada")
        for kid, chave in chaves.items():
            self.chaves.setdefault(kid, chave)
        self.primaria = primaria
        self._assinatura = marca
        return True

    def acrescentar(self, caminho: Path) -> str:
        """Fase 1 da rotação: uma chave nova no arquivo, ainda sem uso (a primária continua a mesma)."""
        kid = "k" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + secrets.token_hex(2)
        self.chaves[kid] = AESGCM.generate_key(bit_length=256)
        self.salvar(caminho)
        return kid

    @staticmethod
    def criar(caminho: Path) -> "Chaveiro":
        if caminho.exists():
            raise FileExistsError(f"chaveiro já existe: {caminho}")
        kid = "k" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + secrets.token_hex(2)
        ch = Chaveiro(kid, {kid: AESGCM.generate_key(bit_length=256)})
        ch.salvar(caminho)
        return ch

    def salvar(self, caminho: Path) -> None:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        tmp = caminho.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"primaria": self.primaria, "chaves": {k: base64.b64encode(v).decode() for k, v in self.chaves.items()}}, indent=2),
            encoding="utf-8",
        )
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, caminho)
        self._assinatura = self._marca(caminho)

    def selar(self, texto: str, contexto: str) -> str:
        """Cifra um valor curto (ex.: senha de PDF na fila) com a KEK primária; AAD = contexto."""
        nonce = secrets.token_bytes(12)
        ct = AESGCM(self.chaves[self.primaria]).encrypt(nonce, texto.encode("utf-8"), contexto.encode())
        return f"selado:{self.primaria}:" + base64.b64encode(nonce + ct).decode()

    def abrir(self, selado: str, contexto: str) -> str:
        try:
            _, kid, b64 = selado.split(":", 2)
            bruto = base64.b64decode(b64)
            return AESGCM(self.chaves[kid]).decrypt(bruto[:12], bruto[12:], contexto.encode()).decode("utf-8")
        except Exception as e:
            raise ErroIntegridade("valor selado não confere") from e

    def rotacionar(self, caminho: Path) -> str:
        kid = "k" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + secrets.token_hex(2)
        self.chaves[kid] = AESGCM.generate_key(bit_length=256)
        self.primaria = kid
        self.salvar(caminho)
        return kid


@dataclass
class Objeto:
    id: uuid.UUID
    sha256: str
    tamanho: int
    prefixo: str = ""
    destino: str = PADRAO


def rel_objeto(oid: uuid.UUID | str) -> str:
    """Caminho relativo do objeto, igual no disco, no S3 (depois do prefixo) e na cópia de segurança."""
    h = (oid if isinstance(oid, uuid.UUID) else uuid.UUID(str(oid))).hex
    return f"objetos/{h[:2]}/{h[2:4]}/{h}.bin"


class DestinoLocal:
    """Objetos cifrados em arquivos sob <dir_dados>/objetos (o layout de sempre)."""

    tipo = "local"

    def __init__(self, raiz: Path) -> None:
        self.raiz = Path(raiz)
        (self.raiz / "objetos").mkdir(parents=True, exist_ok=True)

    def caminho(self, rel: str) -> Path:
        return self.raiz / rel

    def gravar(self, rel: str, dados: bytes) -> None:
        with self.gravando(rel) as f:
            f.write(dados)

    @contextmanager
    def gravando(self, rel: str):
        """Arquivo para escrever o objeto aos poucos; só aparece com o nome definitivo quando termina sem erro."""
        destino = self.caminho(rel)
        destino.parent.mkdir(parents=True, exist_ok=True)
        tmp = destino.with_suffix(".parcial")
        try:
            with open(tmp, "wb") as f:
                yield f
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, destino)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def ler(self, rel: str, limite: int | None = None) -> bytes:
        return self.caminho(rel).read_bytes()

    def abrir(self, rel: str, limite: int, dir_temp=None):
        """O objeto cifrado como arquivo, para ler em blocos."""
        return open(self.caminho(rel), "rb")

    def existe(self, rel: str) -> bool:
        return self.caminho(rel).is_file()

    def remover(self, rel: str) -> None:
        try:
            self.caminho(rel).unlink()
        except FileNotFoundError:
            pass

    def verificar(self) -> None:
        if not (self.raiz / "objetos").is_dir():
            raise OSError("diretório de objetos ausente")

    def descrever(self) -> dict:
        return {"tipo": "local"}


class DestinoS3:
    """Objetos cifrados num balde S3, sob um prefixo (adaptadores/s3.py)."""

    tipo = "s3"
    dir_temp = None

    def __init__(self, cliente, prefixo: str = "autospdf/") -> None:
        prefixo = prefixo or ""
        if prefixo and not prefixo.endswith("/"):
            prefixo += "/"
        if prefixo and (not re.fullmatch(r"([A-Za-z0-9._-]+/)+", prefixo) or ".." in prefixo.split("/")):
            raise ValueError("prefixo do S3 inválido: use letras, números, ponto, hífen e barras, como autospdf/")
        self.cliente, self.prefixo = cliente, prefixo

    def gravar(self, rel: str, dados: bytes) -> None:
        self.cliente.gravar(self.prefixo + rel, dados)

    @contextmanager
    def gravando(self, rel: str):
        """O envio ao S3 leva o tamanho e o SHA-256 na assinatura do pedido: o objeto, já cifrado, é montado antes, na memória
        ou, se for grande, num arquivo temporário."""
        with tempfile.SpooledTemporaryFile(max_size=_S3_NA_MEMORIA, dir=self.dir_temp) as f:
            yield f
            self.cliente.gravar(self.prefixo + rel, f)

    def ler(self, rel: str, limite: int | None = None) -> bytes:
        return self.cliente.ler(self.prefixo + rel, limite=limite)

    def abrir(self, rel: str, limite: int, dir_temp=None):
        """O objeto vem para um arquivo temporário, ainda cifrado, e é lido dele em blocos."""
        f = tempfile.TemporaryFile(dir=dir_temp or self.dir_temp)
        try:
            self.cliente.baixar(self.prefixo + rel, f, limite)
            f.seek(0)
        except BaseException:
            f.close()
            raise
        return f

    def existe(self, rel: str) -> bool:
        return self.cliente.existe(self.prefixo + rel)

    def remover(self, rel: str) -> None:
        self.cliente.remover(self.prefixo + rel)

    def verificar(self) -> None:
        self.cliente.verificar()

    def descrever(self) -> dict:
        return {"tipo": "s3", "endpoint": self.cliente.endpoint, "balde": self.cliente.cfg.balde, "prefixo": self.prefixo}


def _ler_segredo(nome: str, campo: str, caminho) -> str:
    if not caminho:
        return ""
    if not isinstance(caminho, str) or not Path(caminho).is_absolute():
        raise ErroDestinos(f"destino {nome}: {campo} precisa ser um caminho absoluto")
    try:
        return Path(caminho).read_text(encoding="utf-8").strip()
    except OSError as e:
        raise ErroDestinos(f"destino {nome}: não foi possível ler {campo} ({e.strerror or e})") from None


def carregar_destinos(caminho, *, criar_cliente=None) -> dict:
    """Destinos nomeados do arquivo JSON {"destinos": {"nome": {...}}}. O segredo do S3 só entra por arquivo
    (segredo_arquivo), nunca escrito no próprio JSON; a chave de acesso pode vir por arquivo também."""
    if not caminho:
        return {}
    try:
        dados = json.loads(Path(caminho).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ErroDestinos(f"arquivo de destinos ilegível ({caminho}): {e}") from None
    itens = dados.get("destinos") if isinstance(dados, dict) else None
    if not isinstance(itens, dict):
        raise ErroDestinos('o arquivo de destinos precisa de um objeto "destinos": {"nome": {"tipo": "local" ou "s3", ...}}')
    destinos = {}
    for nome, d in itens.items():
        if not isinstance(nome, str) or not NOME_DESTINO.fullmatch(nome) or nome == PADRAO:
            raise ErroDestinos(f"nome de destino inválido: {nome!r} (até 40 letras minúsculas, números, - ou _; “padrao” é reservado)")
        if not isinstance(d, dict) or d.get("tipo") not in _CAMPOS_DESTINO:
            raise ErroDestinos(f"destino {nome}: tipo deve ser local ou s3")
        if "segredo" in d:
            raise ErroDestinos(f"destino {nome}: o segredo do S3 não pode ficar no arquivo de destinos; use segredo_arquivo")
        estranhos = sorted(set(d) - _CAMPOS_DESTINO[d["tipo"]])
        if estranhos:
            raise ErroDestinos(f"destino {nome}: campos desconhecidos: {', '.join(estranhos)}")
        if d["tipo"] == "local":
            pasta = d.get("diretorio")
            if not isinstance(pasta, str) or not Path(pasta).is_absolute():
                raise ErroDestinos(f"destino {nome}: informe o diretório (caminho absoluto)")
            destinos[nome] = DestinoLocal(Path(pasta))
            continue
        from .adaptadores.s3 import ClienteS3, ConfigS3, ErroConfigS3

        chave = d.get("chave_acesso") or _ler_segredo(nome, "chave_acesso_arquivo", d.get("chave_acesso_arquivo"))
        try:
            cfg = ConfigS3(endpoint=str(d.get("endpoint") or "").strip().rstrip("/"), balde=str(d.get("balde") or "").strip(),
                           regiao=str(d.get("regiao") or "us-east-1").strip(), chave_acesso=str(chave or "").strip(),
                           segredo=_ler_segredo(nome, "segredo_arquivo", d.get("segredo_arquivo")),
                           estilo_caminho=str(d.get("estilo_caminho") or "auto").strip().lower(),
                           enderecos_privados=d.get("enderecos_privados") is True, ca=str(d.get("ca") or ""),
                           timeout_s=max(5.0, float(d.get("timeout_s") or 60)))
            destinos[nome] = DestinoS3((criar_cliente or ClienteS3)(cfg), d.get("prefixo", "autospdf/"))
        except (ErroConfigS3, ValueError, TypeError) as e:
            raise ErroDestinos(f"destino {nome}: {e}") from None
    return destinos


def todos_os_destinos(cfg) -> dict:
    """O destino padrão (AUTOSPDF_ARMAZENAMENTO) e os nomeados (AUTOSPDF_DESTINOS_ARQUIVO)."""
    return {PADRAO: criar_destino(cfg), **{n: _com_temporarios(d, cfg) for n, d in carregar_destinos(getattr(cfg, "destinos_arquivo", "")).items()}}


def _com_temporarios(destino, cfg):
    """O que passa inteiro por arquivo a caminho do S3, ou vindo dele, espera no disco: no Docker, a pasta temporária do
    sistema é memória do contêiner."""
    destino.dir_temp = cfg.dir_envios or cfg.dir_temp
    destino.dir_temp.mkdir(parents=True, exist_ok=True)
    return destino


def descrever_destino(d) -> dict:
    """Descrição sem segredo, para o conjunto (ADR 60) e a administração: tipo, e diretório ou endpoint, região, balde e prefixo."""
    if isinstance(d, DestinoLocal):
        return {"tipo": "local", "diretorio": str(d.raiz)}
    desc = d.descrever()
    cliente = getattr(d, "cliente", None)
    if cliente is not None and getattr(cliente, "cfg", None) is not None:
        desc = {**desc, "regiao": cliente.cfg.regiao}
    return desc


def criar_destino(cfg, tipo: str | None = None):
    """Destino dos objetos conforme a configuração (`tipo` força local ou s3, para copiar entre os dois)."""
    tipo = tipo or cfg.armazenamento
    if tipo == "local":
        return DestinoLocal(cfg.dir_dados)
    if tipo == "s3":
        from .adaptadores.s3 import ClienteS3, ConfigS3

        return _com_temporarios(DestinoS3(ClienteS3(ConfigS3.da_config(cfg)), cfg.s3_prefixo), cfg)
    raise ValueError(f"armazenamento desconhecido: {tipo} (use local ou s3)")


def _em_blocos(dados: bytes):
    visao = memoryview(dados)
    for i in range(0, len(visao), _BLOCO):
        yield visao[i:i + _BLOCO]


def _cifrar(f, dek: bytes, blocos, aad: bytes) -> tuple[int, str]:
    """nonce, conteúdo cifrado e etiqueta, como AESGCM.encrypt grava, sem uma segunda cópia do arquivo na memória. Devolve o
    tamanho e o SHA-256 do que passou."""
    nonce, resumo, total = secrets.token_bytes(12), hashlib.sha256(), 0
    cifra = Cipher(algorithms.AES(dek), modes.GCM(nonce)).encryptor()
    cifra.authenticate_additional_data(aad)
    f.write(nonce)
    for bloco in blocos:
        resumo.update(bloco)
        total += len(bloco)
        f.write(cifra.update(bloco))
    cifra.finalize()
    f.write(cifra.tag)
    return total, resumo.hexdigest()


class Conteudo:
    """Conteúdo de um objeto cifrado, lido em blocos (ADR 73). Quem recebe este objeto já tem a garantia de que ele confere:
    `conferir` decifra tudo uma vez, sem entregar nada, antes de qualquer byte sair."""

    def __init__(self, arquivo, dek: bytes, aad: bytes, tamanho: int, sha256: str, reserva=None) -> None:
        self._arquivo, self._dek, self._aad, self._reserva = arquivo, dek, aad, reserva
        self.tamanho, self.sha256 = tamanho, sha256
        self._resumos: bytes | None = None   # SHA-256 de cada trecho, um atrás do outro, para o acesso direto

    def blocos(self):
        f, falta, resumo = self._arquivo, self.tamanho, hashlib.sha256()
        f.seek(0)
        nonce = f.read(12)
        if len(nonce) != 12:
            raise ErroIntegridade("conteúdo cifrado incompleto")
        cifra = Cipher(algorithms.AES(self._dek), modes.GCM(nonce)).decryptor()
        cifra.authenticate_additional_data(self._aad)
        while falta:
            bloco = f.read(min(_BLOCO, falta))
            if not bloco:
                raise ErroIntegridade("conteúdo cifrado incompleto")
            falta -= len(bloco)
            claro = cifra.update(bloco)
            resumo.update(claro)
            yield claro
        etiqueta = f.read(17)
        try:
            if len(etiqueta) != 16:
                raise ErroIntegridade("conteúdo cifrado não confere")
            cifra.finalize_with_tag(etiqueta)
        except InvalidTag as e:
            raise ErroIntegridade("conteúdo cifrado não confere") from e
        if resumo.hexdigest() != self.sha256:
            raise ErroIntegridade("hash do conteúdo não confere")

    def conferir(self) -> "Conteudo":
        for _ in self.blocos():
            pass
        return self

    def entregar(self):
        """Os blocos para uma resposta HTTP; fecha ao terminar ou quando quem baixa desiste."""
        try:
            yield from self.blocos()
        finally:
            self.fechar()

    def arquivo(self) -> "LeituraConteudo":
        return LeituraConteudo(self)

    def resumos(self) -> bytes:
        if self._resumos is None:   # `blocos` só termina se o conteúdo inteiro confere
            self._resumos = b"".join(hashlib.sha256(b[i:i + _TRECHO]).digest() for b in self.blocos() for i in range(0, len(b), _TRECHO))
        return self._resumos

    def direto(self) -> io.BufferedReader:
        """O conteúdo como arquivo de acesso direto, para ler só um pedaço de um PDF grande (ADR 79)."""
        self.resumos()
        return io.BufferedReader(LeituraDireta(self), 64 * 1024)

    def _trecho(self, i: int) -> bytes:
        """O trecho `i` decifrado sozinho: o GCM cifra em modo contador, e o conteúdo começa no contador 2. A etiqueta vale para
        o arquivo todo, então cada trecho é comparado com o resumo tirado quando o arquivo inteiro foi conferido."""
        f, inicio = self._arquivo, i * _TRECHO
        f.seek(0)
        nonce = f.read(12)
        f.seek(12 + inicio)
        cifrado = f.read(min(_TRECHO, self.tamanho - inicio))
        decifra = Cipher(algorithms.AES(self._dek), modes.CTR(nonce + (2 + inicio // 16).to_bytes(4, "big"))).decryptor()
        claro = decifra.update(cifrado)
        if not hmac.compare_digest(hashlib.sha256(claro).digest(), self._resumos[32 * i:32 * i + 32]):
            raise ErroIntegridade("conteúdo cifrado não confere")
        return claro

    def fechar(self) -> None:
        self._arquivo.close()
        reserva, self._reserva = self._reserva, None
        if reserva is not None:
            reserva.soltar()

    def __enter__(self) -> "Conteudo":
        return self

    def __exit__(self, *_) -> None:
        self.fechar()

    def __del__(self) -> None:   # resposta que nunca começou
        self.fechar()


class LeituraConteudo(io.RawIOBase):
    """O conteúdo como arquivo só de leitura e em ordem, para mandar a outro serviço sem carregá-lo."""

    def __init__(self, conteudo: Conteudo) -> None:
        self._conteudo = conteudo
        self._voltar()

    def _voltar(self) -> None:
        self._blocos, self._sobra, self._pos = self._conteudo.blocos(), b"", 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, de: int = os.SEEK_SET) -> int:
        alvo = pos + (0 if de == os.SEEK_SET else self._pos if de == os.SEEK_CUR else self._conteudo.tamanho)
        if alvo == 0:
            self._voltar()
        elif alvo == self._conteudo.tamanho:
            self._blocos, self._sobra, self._pos = iter(()), b"", alvo
        elif alvo != self._pos:
            raise io.UnsupportedOperation("a leitura só volta ao início")
        return alvo

    def readinto(self, destino) -> int:
        if not self._sobra:
            self._sobra = memoryview(next(self._blocos, b""))
        n = min(len(destino), len(self._sobra))
        destino[:n] = self._sobra[:n]
        self._sobra = self._sobra[n:]
        self._pos += n
        return n


class LeituraDireta(io.RawIOBase):
    """Leitura em qualquer posição. Guarda os últimos trechos, porque um leitor de PDF volta muito aos mesmos lugares."""

    _GUARDA = 32

    def __init__(self, conteudo: Conteudo) -> None:
        self._conteudo, self._pos = conteudo, 0
        self._guardados: OrderedDict[int, bytes] = OrderedDict()

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, de: int = os.SEEK_SET) -> int:
        alvo = pos + (0 if de == os.SEEK_SET else self._pos if de == os.SEEK_CUR else self._conteudo.tamanho)
        if alvo < 0:
            raise OSError("posição inválida")
        self._pos = alvo
        return alvo

    def readinto(self, destino) -> int:
        falta = self._conteudo.tamanho - self._pos
        if falta <= 0:
            return 0
        i, inicio = divmod(self._pos, _TRECHO)
        trecho = self._guardados.get(i)
        if trecho is None:
            trecho = self._guardados[i] = self._conteudo._trecho(i)
            if len(self._guardados) > self._GUARDA:
                self._guardados.popitem(last=False)
        else:
            self._guardados.move_to_end(i)
        n = min(len(destino), len(trecho) - inicio)
        destino[:n] = trecho[inicio:inicio + n]
        self._pos += n
        return n

    def readall(self) -> bytes:
        if self._conteudo.tamanho - self._pos > MAX_LEITURA_INTEIRA:   # o pypdf faz isto quando o índice do PDF está quebrado
            raise OSError("arquivo grande demais para ler inteiro")
        return super().readall()


class Armazenamento:
    dir_temp = None   # onde ficam as cópias temporárias, sempre cifradas (None: a pasta temporária do sistema)
    disco = None      # memoria.Orcamento do disco temporário; só o processo que atende às pessoas tem um

    def __init__(self, destino, chaveiro: Chaveiro, destinos: dict | None = None) -> None:
        self.destino = DestinoLocal(destino) if isinstance(destino, (str, Path)) else destino
        self.chaveiro = chaveiro
        self.destinos = {**(destinos or {}), PADRAO: self.destino}
        self._chaves_org: dict[tuple[str, uuid.UUID], bytes] = {}
        self._resumos: OrderedDict[uuid.UUID, bytes] = OrderedDict()   # dos últimos arquivos lidos por acesso direto

    @classmethod
    def da_config(cls, cfg, chaveiro: Chaveiro) -> "Armazenamento":
        arm = cls(criar_destino(cfg), chaveiro, carregar_destinos(getattr(cfg, "destinos_arquivo", "")))
        arm.dir_temp = cfg.dir_envios or cfg.dir_temp
        arm.dir_temp.mkdir(parents=True, exist_ok=True)
        for d in arm.destinos.values():
            d.dir_temp = arm.dir_temp
        return arm

    def no_destino(self, nome: str | None):
        d = self.destinos.get(nome or PADRAO)
        if d is None:
            raise DestinoIndisponivel(nome)
        return d

    def _chave_da_organizacao(self, kid: str, org: uuid.UUID) -> bytes:
        k = self._chaves_org.get((kid, org))
        if k is None:
            k = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                     info=_INFO_ORGANIZACAO + org.bytes).derive(self.chaveiro.chaves[kid])
            self._chaves_org[(kid, org)] = k
        return k

    def _embrulhar(self, oid: uuid.UUID, dek: bytes, kid: str, org: uuid.UUID | None = None) -> bytes:
        """org=None: chave mestra direta (objetos anteriores às organizações); senão a chave da organização."""
        nonce = secrets.token_bytes(12)
        if org is None:
            return nonce + AESGCM(self.chaveiro.chaves[kid]).encrypt(nonce, dek, oid.bytes + kid.encode())
        return nonce + AESGCM(self._chave_da_organizacao(kid, org)).encrypt(nonce, dek, oid.bytes + org.bytes + kid.encode())

    def _desembrulhar(self, oid: uuid.UUID, cifrada: bytes, kid: str, org: uuid.UUID | None = None) -> bytes:
        if kid not in self.chaveiro.chaves:
            raise ErroIntegridade(f"chave mestra {kid} indisponível")
        try:
            if org is None:
                return AESGCM(self.chaveiro.chaves[kid]).decrypt(cifrada[:12], cifrada[12:], oid.bytes + kid.encode())
            org = org if isinstance(org, uuid.UUID) else uuid.UUID(str(org))
            return AESGCM(self._chave_da_organizacao(kid, org)).decrypt(cifrada[:12], cifrada[12:], oid.bytes + org.bytes + kid.encode())
        except Exception as e:  # InvalidTag
            raise ErroIntegridade("chave de dados não confere") from e

    @staticmethod
    def _org_do_registro(reg: dict) -> uuid.UUID | None:
        return reg["organizacao_id"] if reg["chave_por_organizacao"] else None

    def gravar(self, conexao, dados: bytes, organizacao: uuid.UUID | None = None) -> Objeto:
        return self.gravar_blocos(conexao, _em_blocos(dados), len(dados), organizacao)

    def gravar_blocos(self, conexao, blocos, tamanho: int, organizacao: uuid.UUID | None = None) -> Objeto:
        """Cifra e grava o objeto da organização (None = a principal); registra a DEK embrulhada na transação recebida.
        Com cota, a soma e a gravação correm sob uma trava da organização até o fim da transação (CotaExcedida)."""
        org = conexao.execute("""SELECT id, principal, cota_bytes, destino FROM organizacoes
                                  WHERE id = coalesce(%s, autospdf_organizacao_principal())""", (organizacao,)).fetchone()
        if org is None:
            raise ValueError(f"organização inexistente: {organizacao}")
        destino = self.no_destino(org["destino"])   # residência (ADR 63): sem o destino configurado aqui, não grava em outro lugar
        if org["cota_bytes"] is not None:
            conexao.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (_TRAVA_COTA, str(org["id"])))
            uso = conexao.execute("SELECT coalesce(sum(tamanho), 0) AS b FROM blobs WHERE organizacao_id = %s", (org["id"],)).fetchone()["b"]
            if uso + tamanho > org["cota_bytes"]:
                raise CotaExcedida(org["cota_bytes"], int(uso), tamanho)
        oid = uuid.uuid4()
        dek = AESGCM.generate_key(bit_length=256)
        prefixo = prefixo_da_organizacao(org["id"], org["principal"])
        with destino.gravando(prefixo + rel_objeto(oid)) as f:
            gravados, sha = _cifrar(f, dek, blocos, oid.bytes)
            if gravados != tamanho:
                raise ErroIntegridade("o conteúdo recebido tem outro tamanho")
        kid = self.chaveiro.primaria
        conexao.execute(
            """INSERT INTO blobs (id, kek_id, dek_cifrada, tamanho, sha256, organizacao_id, chave_por_organizacao, prefixo, destino)
               VALUES (%s, %s, %s, %s, %s, %s, true, %s, %s)""",
            (oid, kid, self._embrulhar(oid, dek, kid, org["id"]), tamanho, sha, org["id"], prefixo, org["destino"]),
        )
        return Objeto(oid, sha, tamanho, prefixo, org["destino"])

    _COLUNAS = "id, kek_id, dek_cifrada, sha256, tamanho, organizacao_id, chave_por_organizacao, prefixo, destino"

    def registro(self, conexao, oid: uuid.UUID) -> dict:
        """O que é preciso para abrir o objeto depois, já sem a conexão do banco."""
        reg = conexao.execute(f"SELECT {self._COLUNAS} FROM blobs WHERE id = %s", (oid,)).fetchone()
        if reg is None:
            raise FileNotFoundError(str(oid))
        return reg

    def abrir(self, reg: dict, *, dono=None, destino=None) -> Conteudo:
        """O conteúdo do registro, já conferido (etiqueta GCM e SHA-256) e pronto para sair em blocos."""
        conteudo = self._abrir(reg, dono, destino)
        try:
            return conteudo.conferir()
        except BaseException:
            conteudo.fechar()
            raise

    @contextmanager
    def direto(self, reg: dict, *, dono=None):
        """O conteúdo como arquivo de acesso direto. A primeira abertura confere o arquivo inteiro; as seguintes comparam só os
        trechos lidos com o que foi conferido, para virar a página de um PDF de 600 MB não custar 600 MB de leitura."""
        with self.abrir_direto(reg, dono=dono) as conteudo:
            yield conteudo.direto()

    def abrir_direto(self, reg: dict, *, dono=None) -> Conteudo:
        """O mesmo, para quem precisa do arquivo aberto depois de responder. Quem recebe fecha."""
        conteudo = self._abrir(reg, dono, None)
        try:
            oid = uuid.UUID(str(reg["id"]))
            conteudo._resumos = self._resumos.get(oid)
            self._resumos[oid] = conteudo.resumos()
            while len(self._resumos) > 64:   # 300 KB por arquivo de 600 MB
                self._resumos.popitem(last=False)
            return conteudo
        except BaseException:
            conteudo.fechar()
            raise

    def _abrir(self, reg: dict, dono, destino) -> Conteudo:
        oid = uuid.UUID(str(reg["id"]))
        dek = self._desembrulhar(oid, bytes(reg["dek_cifrada"]), reg["kek_id"], self._org_do_registro(reg))
        destino = destino or self.no_destino(reg["destino"])
        limite = reg["tamanho"] + _SOBRA_CIFRA
        reserva = self.disco.reservar(limite, dono) if self.disco is not None and destino.tipo != "local" else None
        try:
            f = destino.abrir(reg["prefixo"] + rel_objeto(oid), limite, self.dir_temp)
        except BaseException:
            if reserva is not None:
                reserva.soltar()
            raise
        return Conteudo(f, dek, oid.bytes, reg["tamanho"], reg["sha256"], reserva)

    def carregar(self, reg: dict) -> bytes:
        """O conteúdo inteiro na memória, para quem não consegue trabalhar em blocos."""
        oid = uuid.UUID(str(reg["id"]))
        dek = self._desembrulhar(oid, bytes(reg["dek_cifrada"]), reg["kek_id"], self._org_do_registro(reg))
        f = self.no_destino(reg["destino"]).abrir(reg["prefixo"] + rel_objeto(oid), reg["tamanho"] + _SOBRA_CIFRA, self.dir_temp)
        saida = io.BytesIO()
        with Conteudo(f, dek, oid.bytes, reg["tamanho"], reg["sha256"]) as conteudo:
            for bloco in conteudo.blocos():   # a conferência termina com a leitura, antes de devolver
                saida.write(bloco)
        return saida.getvalue()

    def ler(self, conexao, oid: uuid.UUID) -> bytes:
        return self.carregar(self.registro(conexao, oid))

    def reter(self, dados: bytes, dono=None) -> Conteudo:
        """Guarda no disco temporário, cifrada com uma chave que só existe na memória, uma cópia feita agora (com marca
        d'água, um anexo), para ela sair em blocos sem ocupar a memória enquanto a outra ponta recebe."""
        reserva = self.disco.reservar(len(dados), dono) if self.disco is not None else None
        dek, f = secrets.token_bytes(32), tempfile.TemporaryFile(dir=self.dir_temp)
        conteudo = Conteudo(f, dek, b"copia-temporaria", len(dados), hashlib.sha256(dados).hexdigest(), reserva)
        _cifrar(f, dek, _em_blocos(dados), b"copia-temporaria")
        return conteudo

    def recifrar_deks(self, conexao) -> int:
        """Re-embrulha as DEKs com a KEK primária atual (após rotação), já pela chave da organização: os objetos anteriores
        às organizações passam a ela também. O conteúdo dos objetos não é reescrito."""
        n = 0
        kid = self.chaveiro.primaria
        for reg in conexao.execute("""SELECT id, kek_id, dek_cifrada, organizacao_id, chave_por_organizacao FROM blobs
                                       WHERE kek_id <> %s OR NOT chave_por_organizacao""", (kid,)).fetchall():
            dek = self._desembrulhar(reg["id"], bytes(reg["dek_cifrada"]), reg["kek_id"], self._org_do_registro(reg))
            conexao.execute("UPDATE blobs SET kek_id = %s, dek_cifrada = %s, chave_por_organizacao = true WHERE id = %s",
                            (kid, self._embrulhar(reg["id"], dek, kid, reg["organizacao_id"]), reg["id"]))
            n += 1
        return n

    def existe(self, oid: uuid.UUID, prefixo: str = "", destino: str = PADRAO) -> bool:
        return self.no_destino(destino).existe(prefixo + rel_objeto(oid))

    def ler_cifrado(self, oid: uuid.UUID, prefixo: str = "", destino: str = PADRAO) -> bytes:
        """O objeto como está guardado (cifrado), para cópias de segurança e cópia entre destinos."""
        return self.no_destino(destino).ler(prefixo + rel_objeto(oid))

    def verificar(self) -> None:
        self.destino.verificar()

    def descrever(self) -> dict:
        """O destino padrão como sempre (ADR 59/60) e, se houver, os nomeados em "destinos" (sem segredos)."""
        extras = {n: descrever_destino(d) for n, d in sorted(self.destinos.items()) if n != PADRAO}
        return {**self.destino.descrever(), **({"destinos": extras} if extras else {})}

    def remover_arquivo(self, oid: uuid.UUID, prefixo: str = "", destino: str = PADRAO) -> bool:
        """Apaga o objeto cifrado. Uma falha aqui deixa só um órfão cifrado (o registro no banco já saiu), então é
        registrada e não interrompe quem chamou."""
        try:
            self.no_destino(destino).remover(prefixo + rel_objeto(oid))
            return True
        except Exception as e:  # rede ou permissão no S3, disco
            log.warning("não foi possível apagar o objeto %s do armazenamento: %s", oid, e)
            return False


def copiar_objeto(origem, rel: str, destino, rel_destino: str | None = None) -> None:
    """Leva um objeto, como está guardado, de um destino para outro, em blocos: ele pode ter centenas de MB."""
    with origem.abrir(rel, _MAIOR_OBJETO) as f, destino.gravando(rel_destino or rel) as g:
        shutil.copyfileobj(f, g, 1024 * 1024)


def copiar_objetos(banco, chaveiro: Chaveiro, origem, destino) -> dict:
    """Copia para `destino` os objetos (já cifrados, sem decifrar no caminho) que o banco referencia e que ainda não
    estão lá, e confere cada objeto do destino decifrando-o. Não apaga nada da origem. Serve para passar do disco para o
    S3 e de volta (`autospdf copiar-objetos`). Um objeto que não confere no destino interrompe com ErroIntegridade."""
    with banco.conexao() as c:   # só os do destino padrão; os nomeados (ADR 63) mudam com mover_organizacao
        ids = [(r["id"], r["prefixo"]) for r in c.execute("SELECT id, prefixo FROM blobs WHERE destino = 'padrao' ORDER BY id").fetchall()]
    conferidor = Armazenamento(destino, chaveiro)
    r = {"objetos": len(ids), "copiados": 0, "ja_existiam": 0, "conferidos": 0, "ausentes": 0}
    for oid, prefixo in ids:
        rel = prefixo + rel_objeto(oid)
        if destino.existe(rel):
            r["ja_existiam"] += 1
        else:
            try:
                copiar_objeto(origem, rel, destino)
            except FileNotFoundError:
                r["ausentes"] += 1
                continue
            r["copiados"] += 1
        with banco.conexao() as c:
            reg = conferidor.registro(c, oid)
        conferidor.abrir(reg).fechar()   # abrir confere tudo
        r["conferidos"] += 1
    return r


def mover_organizacao(banco, arm: Armazenamento, organizacao_id, para: str, *, remover_origem: bool = True) -> dict:
    """Leva para o destino `para` os objetos da organização que estão em outro (ADR 63). Cada objeto viaja como está
    guardado (cifrado), é conferido no destino novo (etiqueta GCM e SHA-256) e só então o banco passa a apontar para lá;
    depois, a cópia da origem é apagada (com remover_origem). Pode ser interrompido e repetido: retoma de onde parou."""
    novo = arm.no_destino(para)
    with banco.conexao() as c:
        pendentes = c.execute("SELECT id, destino, prefixo FROM blobs WHERE organizacao_id = %s AND destino <> %s ORDER BY id",
                              (organizacao_id, para)).fetchall()
    r = {"objetos": len(pendentes), "movidos": 0, "ausentes": 0, "origens_removidas": 0}
    for b in pendentes:
        origem = arm.no_destino(b["destino"])
        rel = b["prefixo"] + rel_objeto(b["id"])
        try:
            copiar_objeto(origem, rel, novo)
        except FileNotFoundError:
            r["ausentes"] += 1
            continue
        with banco.conexao() as c:
            reg = c.execute(f"SELECT {Armazenamento._COLUNAS} FROM blobs WHERE id = %s FOR UPDATE", (b["id"],)).fetchone()
            if reg is None or reg["destino"] != b["destino"]:   # apagado ou já movido por outro processo
                continue
            try:
                arm.abrir(reg, destino=novo).fechar()   # abrir confere tudo
            except ErroIntegridade:   # não fica cópia que não confere no destino novo; o banco segue apontando para a origem
                novo.remover(rel)
                raise
            c.execute("UPDATE blobs SET destino = %s WHERE id = %s", (para, b["id"]))
        r["movidos"] += 1
        if remover_origem:
            try:
                origem.remover(rel)
                r["origens_removidas"] += 1
            except Exception as e:  # fica um órfão cifrado na origem; o banco já aponta para o destino novo
                log.warning("objeto %s movido, mas a cópia da origem não foi apagada: %s", b["id"], e)
    return r
