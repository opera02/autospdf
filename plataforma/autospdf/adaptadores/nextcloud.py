"""Adaptador WebDAV do Nextcloud (arquivos do usuário em /remote.php/dav/files/<usuário>).

O endereço do Nextcloud é definido pelo administrador (AUTOSPDF_NEXTCLOUD_URL); o usuário só informa
o próprio login e uma senha de aplicativo, que a plataforma guarda selada pelo chaveiro. O usuário
escolhe caminhos dentro da própria pasta, nunca endereços: não há como apontar o servidor para outro
host. Redirecionamentos não são seguidos e o TLS é verificado.

Validado contra um servidor WebDAV simulado nos testes. Falta validar com uma instância real do
Nextcloud (ver docs/progresso.md).
"""
from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote, unquote, urlparse

import httpx

_DAV = "{DAV:}"
_PROPFIND = (b'<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:"><d:prop><d:getcontentlength/>'
             b'<d:getlastmodified/><d:resourcetype/><d:getcontenttype/></d:prop></d:propfind>')
MAX_RESPOSTA_LISTAGEM = 8 * 1024 * 1024


class ErroNextcloud(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int | None = None) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem
        self.status = status


def caminho_seguro(caminho: str) -> str:
    """Normaliza um caminho dentro da pasta do usuário. Recusa '..', barras invertidas e caracteres de controle."""
    if not isinstance(caminho, str) or len(caminho) > 2000 or "\\" in caminho or re.search(r"[\x00-\x1f\x7f]", caminho):
        raise ErroNextcloud("caminho_invalido", "Caminho inválido.")
    partes = [p for p in caminho.split("/") if p]
    if any(p in (".", "..") for p in partes):
        raise ErroNextcloud("caminho_invalido", "Caminho inválido.")
    return "/" + "/".join(partes)


class Nextcloud:
    def __init__(self, url_base: str, usuario: str, senha_app: str, timeout_s: int = 60,
                 transporte: httpx.BaseTransport | None = None, verificar_tls: bool | str = True) -> None:
        self.base = url_base.rstrip("/")
        self.usuario = usuario
        self.raiz = f"{self.base}/remote.php/dav/files/{quote(usuario, safe='')}"
        self._prefixo = unquote(urlparse(self.raiz).path).rstrip("/")
        self._c = httpx.Client(auth=(usuario, senha_app), timeout=httpx.Timeout(timeout_s, connect=10.0), transport=transporte,
                               verify=verificar_tls, follow_redirects=False, headers={"User-Agent": "AutosPDF"})

    def fechar(self) -> None:
        self._c.close()

    def __enter__(self) -> "Nextcloud":
        return self

    def __exit__(self, *_) -> None:
        self.fechar()

    def _url(self, caminho: str) -> str:
        return self.raiz + quote(caminho_seguro(caminho), safe="/")

    def _pedir(self, metodo: str, caminho: str, **kw) -> bytes:
        """PROPFIND lido em fluxo: passando de MAX_RESPOSTA_LISTAGEM, a leitura para."""
        alvo = self._url(caminho)
        try:
            with self._c.stream(metodo, alvo, **kw) as r:
                self._conferir(r)
                partes, total = [], 0
                for bloco in r.iter_bytes():
                    total += len(bloco)
                    if total > MAX_RESPOSTA_LISTAGEM:
                        raise ErroNextcloud("resultado_excessivo", "A pasta tem itens demais para listar.")
                    partes.append(bloco)
        except httpx.TimeoutException:
            raise ErroNextcloud("tempo_excedido", "O Nextcloud não respondeu a tempo.") from None
        except httpx.TransportError:
            raise ErroNextcloud("nextcloud_indisponivel", "Não foi possível falar com o Nextcloud.") from None
        return b"".join(partes)

    @staticmethod
    def _conferir(r: httpx.Response) -> None:
        if r.status_code < 300 or r.status_code == 207:
            return
        if r.status_code in (401, 403):
            raise ErroNextcloud("nextcloud_credenciais", "O Nextcloud recusou o acesso. Confira o usuário e a senha de aplicativo.", r.status_code)
        if r.status_code == 404:
            raise ErroNextcloud("nextcloud_nao_encontrado", "Pasta ou arquivo não encontrado no Nextcloud.", 404)
        if r.status_code == 507:
            raise ErroNextcloud("nextcloud_sem_espaco", "Sem espaço disponível no Nextcloud.", 507)
        if 300 <= r.status_code < 400:
            raise ErroNextcloud("nextcloud_redirecionou", "O Nextcloud respondeu com um redirecionamento, que não é seguido. Confira o endereço configurado.", r.status_code)
        raise ErroNextcloud("falha_nextcloud", "O Nextcloud não concluiu a operação.", r.status_code)

    # ------------------------------------------------------------------ operações
    def verificar(self) -> None:
        self._pedir("PROPFIND", "/", headers={"Depth": "0", "Content-Type": "application/xml"}, content=_PROPFIND)

    def listar(self, caminho: str) -> list[dict]:
        alvo = caminho_seguro(caminho)
        corpo = self._pedir("PROPFIND", alvo, headers={"Depth": "1", "Content-Type": "application/xml"}, content=_PROPFIND)
        try:
            raiz = ET.fromstring(corpo)
        except ET.ParseError:
            raise ErroNextcloud("resposta_invalida", "O Nextcloud devolveu uma listagem inválida.") from None
        itens = []
        for resp in raiz.findall(f"{_DAV}response"):
            href = resp.findtext(f"{_DAV}href") or ""
            caminho_item = unquote(urlparse(href).path).rstrip("/")
            if not caminho_item.startswith(self._prefixo):
                continue
            relativo = caminho_item[len(self._prefixo):] or "/"
            if relativo.rstrip("/") == alvo.rstrip("/") or relativo == "/":
                continue
            prop = resp.find(f"{_DAV}propstat/{_DAV}prop")
            if prop is None:
                continue
            pasta = prop.find(f"{_DAV}resourcetype/{_DAV}collection") is not None
            tamanho = prop.findtext(f"{_DAV}getcontentlength")
            modificado = prop.findtext(f"{_DAV}getlastmodified")
            try:
                modificado = parsedate_to_datetime(modificado).isoformat() if modificado else None
            except (TypeError, ValueError):
                modificado = None
            nome = posixpath.basename(relativo)
            tipo_mime = (prop.findtext(f"{_DAV}getcontenttype") or "").lower()
            itens.append({"nome": nome, "caminho": relativo, "tipo": "pasta" if pasta else "arquivo",
                          "tamanho": int(tamanho) if tamanho and tamanho.isdigit() else None, "modificado": modificado,
                          "pdf": (not pasta) and (tipo_mime == "application/pdf" or nome.lower().endswith(".pdf"))})
            if len(itens) >= 2000:
                break
        itens.sort(key=lambda i: (i["tipo"] != "pasta", i["nome"].lower()))
        return itens

    def baixar(self, caminho: str, max_bytes: int, saida) -> None:
        """Escreve o arquivo em `saida` (memoria.EnvioTemporario) conforme ele chega."""
        alvo = self._url(caminho)
        try:
            with self._c.stream("GET", alvo) as r:
                self._conferir(r)
                total = 0
                for bloco in r.iter_bytes():
                    total += len(bloco)
                    if total > max_bytes:
                        raise ErroNextcloud("arquivo_grande", "O arquivo excede o tamanho máximo permitido.")
                    saida.write(bloco)
        except httpx.TimeoutException:
            raise ErroNextcloud("tempo_excedido", "O Nextcloud não respondeu a tempo.") from None
        except httpx.TransportError:
            raise ErroNextcloud("nextcloud_indisponivel", "Não foi possível falar com o Nextcloud.") from None

    def enviar(self, pasta: str, nome: str, dados: bytes) -> str:
        """Grava sem sobrescrever (If-None-Match: *). Em conflito, acrescenta ' (2)', ' (3)'..."""
        pasta = caminho_seguro(pasta)
        if "/" in nome or not nome:
            raise ErroNextcloud("caminho_invalido", "Nome de arquivo inválido.")
        base, ext = posixpath.splitext(nome)
        for n in range(1, 21):
            candidato = nome if n == 1 else f"{base} ({n}){ext}"
            destino = posixpath.join(pasta, candidato)
            try:
                r = self._c.put(self._url(destino), content=dados,
                                headers={"If-None-Match": "*", "Content-Type": "application/pdf"})
            except httpx.TimeoutException:
                raise ErroNextcloud("tempo_excedido", "O Nextcloud não respondeu a tempo.") from None
            except httpx.TransportError:
                raise ErroNextcloud("nextcloud_indisponivel", "Não foi possível falar com o Nextcloud.") from None
            if r.status_code == 412:
                continue
            if r.status_code == 409:
                raise ErroNextcloud("nextcloud_nao_encontrado", "A pasta de destino não existe no Nextcloud.", 409)
            self._conferir(r)
            return destino
        raise ErroNextcloud("nextcloud_conflito", "Já existem arquivos demais com esse nome na pasta de destino.")
