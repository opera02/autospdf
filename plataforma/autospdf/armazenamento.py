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
import json
import logging
import os
import re
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

log = logging.getLogger("autospdf.armazenamento")
_SOBRA_CIFRA = 12 + 16   # nonce + etiqueta do GCM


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
        destino = self.caminho(rel)
        destino.parent.mkdir(parents=True, exist_ok=True)
        tmp = destino.with_suffix(".parcial")
        with open(tmp, "wb") as f:
            f.write(dados)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, destino)

    def ler(self, rel: str, limite: int | None = None) -> bytes:
        return self.caminho(rel).read_bytes()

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

    def __init__(self, cliente, prefixo: str = "autospdf/") -> None:
        prefixo = prefixo or ""
        if prefixo and not prefixo.endswith("/"):
            prefixo += "/"
        if prefixo and (not re.fullmatch(r"([A-Za-z0-9._-]+/)+", prefixo) or ".." in prefixo.split("/")):
            raise ValueError("prefixo do S3 inválido: use letras, números, ponto, hífen e barras, como autospdf/")
        self.cliente, self.prefixo = cliente, prefixo

    def gravar(self, rel: str, dados: bytes) -> None:
        self.cliente.gravar(self.prefixo + rel, dados)

    def ler(self, rel: str, limite: int | None = None) -> bytes:
        return self.cliente.ler(self.prefixo + rel, limite=limite)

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
    return {PADRAO: criar_destino(cfg), **carregar_destinos(getattr(cfg, "destinos_arquivo", ""))}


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

        return DestinoS3(ClienteS3(ConfigS3.da_config(cfg)), cfg.s3_prefixo)
    raise ValueError(f"armazenamento desconhecido: {tipo} (use local ou s3)")


class Armazenamento:
    def __init__(self, destino, chaveiro: Chaveiro, destinos: dict | None = None) -> None:
        self.destino = DestinoLocal(destino) if isinstance(destino, (str, Path)) else destino
        self.chaveiro = chaveiro
        self.destinos = {**(destinos or {}), PADRAO: self.destino}
        self._chaves_org: dict[tuple[str, uuid.UUID], bytes] = {}

    @classmethod
    def da_config(cls, cfg, chaveiro: Chaveiro) -> "Armazenamento":
        return cls(criar_destino(cfg), chaveiro, carregar_destinos(getattr(cfg, "destinos_arquivo", "")))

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
            if uso + len(dados) > org["cota_bytes"]:
                raise CotaExcedida(org["cota_bytes"], int(uso), len(dados))
        oid = uuid.uuid4()
        dek = AESGCM.generate_key(bit_length=256)
        nonce = secrets.token_bytes(12)
        cifrado = nonce + AESGCM(dek).encrypt(nonce, dados, oid.bytes)
        prefixo = prefixo_da_organizacao(org["id"], org["principal"])
        destino.gravar(prefixo + rel_objeto(oid), cifrado)
        sha = hashlib.sha256(dados).hexdigest()
        kid = self.chaveiro.primaria
        conexao.execute(
            """INSERT INTO blobs (id, kek_id, dek_cifrada, tamanho, sha256, organizacao_id, chave_por_organizacao, prefixo, destino)
               VALUES (%s, %s, %s, %s, %s, %s, true, %s, %s)""",
            (oid, kid, self._embrulhar(oid, dek, kid, org["id"]), len(dados), sha, org["id"], prefixo, org["destino"]),
        )
        return Objeto(oid, sha, len(dados))

    _COLUNAS = "id, kek_id, dek_cifrada, sha256, tamanho, organizacao_id, chave_por_organizacao, prefixo, destino"

    def ler(self, conexao, oid: uuid.UUID) -> bytes:
        reg = conexao.execute(f"SELECT {self._COLUNAS} FROM blobs WHERE id = %s", (oid,)).fetchone()
        if reg is None:
            raise FileNotFoundError(str(oid))
        bruto = self.no_destino(reg["destino"]).ler(reg["prefixo"] + rel_objeto(reg["id"]), limite=reg["tamanho"] + _SOBRA_CIFRA)
        return self._decifrar(reg, bruto)

    def _decifrar(self, reg: dict, bruto: bytes) -> bytes:
        """Abre o objeto cifrado do registro `reg`: confere a etiqueta GCM e o SHA-256 do conteúdo."""
        oid = uuid.UUID(str(reg["id"]))
        dek = self._desembrulhar(oid, bytes(reg["dek_cifrada"]), reg["kek_id"], self._org_do_registro(reg))
        try:
            dados = AESGCM(dek).decrypt(bruto[:12], bruto[12:], oid.bytes)
        except Exception as e:
            raise ErroIntegridade("conteúdo cifrado não confere") from e
        if hashlib.sha256(dados).hexdigest() != reg["sha256"]:
            raise ErroIntegridade("hash do conteúdo não confere")
        return dados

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
                bruto = origem.ler(rel)
            except FileNotFoundError:
                r["ausentes"] += 1
                continue
            destino.gravar(rel, bruto)
            r["copiados"] += 1
        with banco.conexao() as c:
            conferidor.ler(c, oid)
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
            bruto = origem.ler(rel)
        except FileNotFoundError:
            r["ausentes"] += 1
            continue
        novo.gravar(rel, bruto)
        with banco.conexao() as c:
            reg = c.execute(f"SELECT {Armazenamento._COLUNAS} FROM blobs WHERE id = %s FOR UPDATE", (b["id"],)).fetchone()
            if reg is None or reg["destino"] != b["destino"]:   # apagado ou já movido por outro processo
                continue
            try:
                arm._decifrar(reg, novo.ler(rel, limite=reg["tamanho"] + _SOBRA_CIFRA))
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
