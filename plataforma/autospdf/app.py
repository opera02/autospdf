"""API e interface web da plataforma (FastAPI).

Uma única porta de entrada para web (sessão por cookie + CSRF), API (chave de API) e MCP
(chave de API, JSON-RPC). Todas as rotas usam as mesmas funções de autorização, o mesmo
catálogo e a mesma fila. O núcleo Stirling e o verificador ficam na rede interna.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import html
import io
import json
import logging
import math
import re
import secrets
import socket
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FimDaEspera
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import datetime, timedelta, timezone
from importlib import resources
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from starlette.concurrency import run_in_threadpool

from . import celular, chegada, conversoes, envios, limites, memoria, observabilidade, pacote, politicas, scim, servidores, sso, transferencias
from . import __version__, anexos, auditoria, automacoes, campos_ia, catalogo, certificados, coletor, comentarios, contas, db, divisao, entradas, exportacao, ferramentas_pdf, formularios, ia, icp_rede, imagens, manutencao, notificacoes, nuvens, ocr_blocos, office, paragrafos, pdf_util, pedidos_assinatura, revisao_ocr, riscos, seguranca, servicos, token_a3, trabalhos
from .ajuda import AJUDA
from .autorizacao import PODE_LER
from .adaptadores.pdfcraft import MAX_LADO, MAX_PROCURAR, FalhaExecucao, PdfCraft
from .adaptadores import modelo as modelo_ia
from .adaptadores import nuvem
from .adaptadores.modelo import ErroModelo
from .adaptadores.nextcloud import ErroNextcloud, Nextcloud, caminho_seguro
from .adaptadores.nuvem import ErroNuvem
from .adaptadores.oidc import Cache as CacheOIDC, ErroOIDC
from .adaptadores import saml
from .adaptadores.stirling import ErroNucleo, Stirling
from .armazenamento import PADRAO, Armazenamento, Chaveiro, Conteudo, CotaExcedida, DestinoIndisponivel, ErroIntegridade
from .autorizacao import (PAPEIS, NaoEncontrado, Principal, SemPermissao, documento_do_dono, documento_para_comentar,
                          documento_para_editar, documento_para_leitura, escopos_da_sessao, principal_do_usuario, versao_para_leitura)
from .config import Config, carregar
from .consultas import cliente as consultas_cliente
from .verificacao import guarda_ia
from .verificador import ClienteVerificador

log = logging.getLogger("autospdf")
COOKIE_SESSAO = "autospdf_sessao"
COOKIE_CSRF = "autospdf_csrf"
ESPERA_APOS_FALHA_S = 0.1   # a resposta a um login recusado sai este tempo depois de a senha ser conferida e o banco atender
METODOS_SEGUROS = {"GET", "HEAD", "OPTIONS"}
COTA_EXCEDIDA = "A organização chegou ao limite de armazenamento. Exclua arquivos ou peça mais espaço à administração da instalação."
DESTINO_INDISPONIVEL = "O local de armazenamento desta organização não está disponível neste servidor. Avise a administração da instalação."
ROTAS_COM_SENHA_PROVISORIA = {"/api/v1/eu", "/api/v1/eu/senha", "/api/v1/sessao"}
_SEM_RASTRO = {"/saude", "/pronto", "/api/v1/metricas", "/", "/favicon.ico"}   # sondas e páginas estáticas (ADR 61)


class ErroApi(Exception):
    def __init__(self, status: int, codigo: str, mensagem: str, extra: dict | None = None) -> None:
        super().__init__(mensagem)
        self.status, self.codigo, self.mensagem, self.extra = status, codigo, mensagem, extra or {}


MAX_FAVORITAS = 24
MAX_NO_ZIP = 50   # arquivos num download só; os ids vão no endereço
PAGINAS_BUSCA = 500   # por pedido, na procura do visualizador: a tela continua de onde parou


def _favoritas(pedidas: Any) -> list[str]:
    """Ferramentas favoritas da conta: ids do catálogo da interface, na ordem escolhida e sem repetir. "automatizar" é da tela."""
    validas = {o.id for o in catalogo.OPERACOES.values() if "web" in o.canais} | {"automatizar"}
    if not isinstance(pedidas, list) or len(pedidas) > MAX_FAVORITAS:
        raise ErroApi(422, "favoritas_invalidas", f"Envie uma lista com até {MAX_FAVORITAS} ferramentas favoritas.")
    if not all(isinstance(x, str) and x in validas for x in pedidas):
        raise ErroApi(422, "favoritas_invalidas", "Há uma ferramenta que não existe neste servidor entre as favoritas.")
    return list(dict.fromkeys(pedidas))


def _erro(status: int, codigo: str, mensagem: str, **extra) -> JSONResponse:
    return JSONResponse({"erro": {"codigo": codigo, "mensagem": mensagem, **extra}}, status_code=status)


# ---------------------------------------------------------------------------- estado
class Estado:
    def __init__(self, config: Config) -> None:
        self.config = config
        config.dir_dados.mkdir(parents=True, exist_ok=True)
        config.dir_temp.mkdir(parents=True, exist_ok=True)
        db.migrar(config.url_banco)
        self.banco = db.Banco(config.url_banco, maximo=max(4, config.trabalhadores * 2 + 4))
        if not config.arquivo_chaves.exists():
            with self.banco.conexao() as c:
                if not servidores.pode_criar_chaveiro(c):
                    raise RuntimeError(f"chaveiro ausente em {config.arquivo_chaves}, mas o banco já tem servidores ou objetos cifrados: "
                                       "copie o chaves.json do primeiro servidor (um chaveiro novo deixaria tudo ilegível aqui)")
            log.warning("chaveiro ausente: criando novo em %s (faça cópia de segurança separada dos dados)", config.arquivo_chaves)
            Chaveiro.criar(config.arquivo_chaves)
        self.chaveiro = Chaveiro.carregar(config.arquivo_chaves)
        self.arm = Armazenamento.da_config(config, self.chaveiro)
        fila = memoria.Fila()   # uma só: cada espera segura um atendente do servidor
        self.memoria = memoria.Orcamento(config.memoria_documentos_mb * memoria.MB, fila=fila)   # documentos inteiros na memória (ADR 73)
        self.arm.disco = memoria.Orcamento(config.disco_temporario_mb * memoria.MB, espera_s=2.0, fila=fila)
        self.nucleo = memoria.Orcamento(limites.NUCLEO_AO_MESMO_TEMPO, fila=fila)   # o que as telas mandam ao núcleo
        self.um_por_vez = memoria.UmPorVez(fila)
        self.montador = ThreadPoolExecutor(1, thread_name_prefix="montagem")   # junta as partes de um envio grande, um por vez (ADR 79)
        self.transferencias = transferencias.Transferencias(self.banco)
        try:
            self.arm.verificar()
        except Exception as e:  # S3 fora do ar ou credencial recusada: a plataforma sobe e o /pronto aponta o problema
            log.error("armazenamento %s indisponível na partida: %s", config.armazenamento, e)
        self.stirling = Stirling(config.url_nucleo, config.timeout_nucleo_s)
        self.pdfcraft = PdfCraft(config.pdfcraft_cli, config.dir_temp / "pdfcraft", config.timeout_pdfcraft_s, config.memoria_pdfcraft_mb,
                                 tesseract=config.tesseract, tessdata=config.tessdata, timeout_ocr_s=config.timeout_ocr_s, qpdf=config.qpdf, traco=config.traco) \
            if config.pdfcraft_modo == "processo" else None
        token = config.extras.get("token_verificador", "")
        self.verificador = ClienteVerificador(config.url_verificador, token, config.timeout_pdfcraft_s + 30, timeout_ocr_s=config.timeout_ocr_s + 30) \
            if config.pdfcraft_modo == "servico" else None
        self.coletor = coletor.ClienteColetor(config.url_coletor, config.extras.get("token_coletor", "")) if config.url_coletor else None
        self.icp = icp_rede.cliente(config)
        self.consultas = consultas_cliente.cliente(config)
        self.miniaturas: OrderedDict[str, bytes] = OrderedDict()
        self.trava_miniaturas = threading.Lock()
        self.cache_info = CacheLRU(max_itens=500, max_bytes=8 * 1024 * 1024)       # páginas, metadados, marcadores
        self.cache_paginas = CacheLRU(max_itens=4000, max_bytes=96 * 1024 * 1024)  # PNG por página
        self.transporte_nextcloud = None  # os testes injetam um servidor WebDAV simulado
        self.transporte_nuvem = None      # idem para o Google Drive e o Microsoft Graph (testes/nuvem_simulada.py)
        self.transporte_ia = None         # idem para o modelo local e o SDK da Anthropic (testes/ia_simulada.py)
        self.transporte_sso = None        # idem para o provedor de login único (testes/sso_simulado.py)
        self.cache_sso = CacheOIDC()      # descoberta e chaves do provedor OIDC
        self.http_ia = None
        self.vagas_senha = contas.VagasSenha()        # conferências de senha ao mesmo tempo neste servidor (ADR 72)
        self.falhas_login = contas.Repeticoes()       # o que a auditoria registra de quem não se identificou
        self.negacoes_anonimas = contas.Repeticoes()
        self.resolver_ia = socket.getaddrinfo
        self.vagas_ia = ia.VagasBanco(config.url_banco, config.ia_simultaneas)   # valem para o conjunto de servidores (ADR 60)
        self.leituras_texto = threading.BoundedSemaphore(2)   # textos extraídos ao mesmo tempo para a IA, neste processo
        self.buscas_texto = threading.BoundedSemaphore(2)     # e no visualizador, para procurar ou copiar
        self.parar: threading.Event | None = None
        self.no = servidores.No(self.banco, self.chaveiro, self.arm, papel="web", servidor=config.servidor_nome,
                                caminho_chaves=config.arquivo_chaves, sinal_s=config.sinal_s)
        # Rastreamento (desligado por padrão) e contadores deste processo, publicados pelo sinal de vida (ADR 61)
        self.rastreador = observabilidade.Rastreador.da_config(config, recurso={
            "service.instance.id": str(self.no.id), "autospdf.servidor": config.servidor_nome, "autospdf.papel": "web"})
        self.medidor = observabilidade.Medidor(self.rastreador)
        self.no.medidor = self.medidor

    def a_cada_sinal(self, fim: bool = False) -> None:
        self.transferencias.sinal()
        self.registrar_somas(fim)
        with self.banco.conexao() as c:
            celular.limpar_assinaturas(c)

    def registrar_somas(self, fim: bool = False) -> None:
        """Grava as tentativas somadas que ficaram sem linha na auditoria porque a rajada parou (contas.Repeticoes)."""
        somas = [(acao, resultado, n) for r, resultado in ((self.falhas_login, "falha"), (self.negacoes_anonimas, "negado"))
                 for acao, n in r.vencidas(todas=fim)]
        if somas:
            with self.banco.conexao() as c:
                for acao, resultado, n in somas:
                    auditoria.registrar(c, acao=acao, resultado=resultado, canal="web", ator_tipo="anonimo", detalhe={"tentativas_somadas": n})

    def tem(self, recurso: str) -> bool:
        """Programa opcional do verificador (qpdf, traco) ou idioma do núcleo (idioma:spa): as opções que dependem dele só aparecem onde ele existe."""
        if recurso.startswith("idioma:"):
            return recurso.removeprefix("idioma:") in (self.stirling.idiomas_ocr() or ())
        motor = self.verificador or self.pdfcraft
        return motor is not None and motor.tem(recurso)

    def executor(self) -> trabalhos.Executor:
        return trabalhos.Executor(self.banco, self.arm, self.stirling, self.pdfcraft, self.config, verificador=self.verificador,
                                  apto=lambda: self.no.apto, rastreador=self.rastreador, medidor=self.medidor)

    def garantir_admin_inicial(self) -> None:
        """Cria o primeiro administrador a partir de segredo em arquivo, só se não houver nenhum usuário."""
        email = self.config.extras.get("admin_email")
        senha = self.config.extras.get("admin_senha")
        if not email or not senha:
            return
        with self.banco.conexao() as c:
            c.execute("SELECT pg_advisory_xact_lock(727272003)")
            if c.execute("SELECT count(*) AS n FROM usuarios").fetchone()["n"] > 0:
                return
            uid = uuid.uuid4()
            c.execute("INSERT INTO usuarios (id, email, nome, senha_hash, papel) VALUES (%s, %s, %s, %s, 'admin')",
                      (uid, email.lower(), "Administrador", seguranca.hash_senha(senha)))
            auditoria.registrar(c, acao="usuario.criar_admin_inicial", resultado="sucesso", canal="sistema", ator_tipo="sistema",
                                objeto_tipo="usuario", objeto_id=uid)
            log.info("administrador inicial criado")


_TIPOS_EXPORTADOS = {"application/zip", "image/png", "image/jpeg", "image/tiff", "application/rtf", "text/plain; charset=utf-8",
                     "text/markdown; charset=utf-8", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                     "application/vnd.oasis.opendocument.text", "text/csv; charset=utf-8",
                     "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", *(t for t, _ in exportacao.TIPOS.values())}


def _resposta(dados: bytes | Conteudo | anexos.Saida, tipo: str, cabecalhos: dict[str, str]) -> Response:
    """Um conteúdo do armazenamento sai em blocos: quem baixa devagar não segura o arquivo na memória (ADR 73)."""
    if not isinstance(dados, bytes):
        return StreamingResponse(dados.entregar(), media_type=tipo, headers={**cabecalhos, "Content-Length": str(dados.tamanho)})
    return Response(dados, media_type=tipo, headers=cabecalhos)


def _pode_baixar(tamanho: int | None = None) -> dict:
    """Resposta de `conferir=true`. A tela pergunta antes e entrega o endereço ao navegador, que grava direto no disco: um arquivo
    de 600 MB não passa pela memória da página, e uma recusa aparece como mensagem, não como download quebrado (ADR 83)."""
    return {"ok": True, "tamanho": tamanho}


def _download(dados: bytes | Conteudo | anexos.Saida, nome: str | None, tipo: str) -> Response:
    nome = servicos.nome_seguro_arquivo(nome or "resultado")
    ascii_ = re.sub(r"[^A-Za-z0-9._ -]", "_", nome)
    return _resposta(dados, tipo, {
        "Content-Disposition": f"attachment; filename=\"{ascii_}\"; filename*=UTF-8''{quote(nome)}",
        "Content-Security-Policy": "sandbox; default-src 'none'", "Cache-Control": "no-store"})


class CacheLRU:
    """Cache em memória limitado por itens e bytes. Só é consultado DEPOIS da autorização."""

    def __init__(self, max_itens: int, max_bytes: int) -> None:
        self.max_itens, self.max_bytes = max_itens, max_bytes
        self._d: OrderedDict[str, tuple[object, int]] = OrderedDict()
        self._bytes = 0
        self._trava = threading.Lock()

    def obter(self, chave: str):
        with self._trava:
            item = self._d.get(chave)
            if item is None:
                return None
            self._d.move_to_end(chave)
            return item[0]

    def guardar(self, chave: str, valor, tamanho: int) -> None:
        with self._trava:
            antigo = self._d.pop(chave, None)
            if antigo:
                self._bytes -= antigo[1]
            self._d[chave] = (valor, tamanho)
            self._bytes += tamanho
            while self._d and (len(self._d) > self.max_itens or self._bytes > self.max_bytes):
                _, (_, t) = self._d.popitem(last=False)
                self._bytes -= t


# ---------------------------------------------------------------------------- modelos
class ConexaoNextcloud(BaseModel):
    usuario: str = Field(min_length=1, max_length=200)
    senha_app: str = Field(min_length=1, max_length=500)


class CaminhoNextcloud(BaseModel):
    caminho: str = Field("/", max_length=2000)


class ImportarNextcloud(BaseModel):
    caminho: str = Field(min_length=2, max_length=2000)
    pasta: str = Field("/", max_length=500)
    esperar_s: int = Field(15, ge=0, le=15)  # quanto o pedido espera a cópia antes de responder 202


class ExportarNextcloud(BaseModel):
    pasta: str = Field("/", max_length=2000)
    confirmar: bool = False
    versao_id: str | None = None
    esperar_s: int = Field(15, ge=0, le=15)  # quanto o pedido espera a cópia antes de responder 202


class LocalNuvem(BaseModel):
    unidade: str | None = Field(None, max_length=300)
    pasta: str | None = Field(None, max_length=300)


class ImportarNuvem(BaseModel):
    unidade: str | None = Field(None, max_length=300)
    arquivo: str = Field(min_length=1, max_length=300)
    pasta: str = Field("/", max_length=500)  # destino em Meus arquivos
    esperar_s: int = Field(15, ge=0, le=15)  # quanto o pedido espera a cópia antes de responder 202


class ExportarNuvem(BaseModel):
    unidade: str | None = Field(None, max_length=300)
    pasta: str | None = Field(None, max_length=300)
    confirmar: bool = False
    versao_id: str | None = None
    esperar_s: int = Field(15, ge=0, le=15)  # quanto o pedido espera a cópia antes de responder 202


class PedidoListagem(BaseModel):
    """Filtros da lista de arquivos. Nome e pasta vão no corpo: numa URL, ficariam em registros de acesso."""
    escopo: Literal["todos", "meus", "compartilhados"] = "todos"
    nome: str = Field("", max_length=200, pattern=r"^[^\x00]*$", description="Trecho do nome, sem diferenciar maiúsculas nem acentos")
    pasta: str | None = Field(None, max_length=500, description="Pasta, com as subpastas")
    dono_id: uuid.UUID | None = None
    documentos: list[uuid.UUID] | None = Field(None, max_length=servicos.MAX_PAGINA, description="Só estes documentos, se ainda acessíveis")
    versoes: list[uuid.UUID] | None = Field(None, max_length=servicos.MAX_PAGINA, description="Só os documentos destas versões")
    ordem: Literal["recentes", "antigos", "nome", "nome_desc", "tamanho"] = Field("recentes", description="`tamanho`: os maiores primeiro")
    cursor: str | None = Field(None, max_length=1500, description="`proximo` da resposta anterior, com os mesmos filtros e a mesma ordem")
    limite: int = Field(servicos.MAX_PAGINA, ge=1, le=servicos.MAX_PAGINA)


class ProcurarNoTexto(BaseModel):
    """O termo é sigiloso: vai no corpo, porque numa URL ficaria em registros de acesso, e não entra na auditoria."""
    termo: str = Field(max_length=MAX_PROCURAR, pattern=r"^[^\x00-\x08\x0B-\x1F]*[^\s\x00-\x1F][^\x00-\x08\x0B-\x1F]*$",
                       description="Sem diferenciar maiúsculas nem acentos")
    a_partir_de: int = Field(1, ge=1, le=100_000, description="`proxima` da resposta anterior, para continuar num PDF longo")


class CopiarTexto(BaseModel):
    pagina: int = Field(ge=1, le=100_000)
    area: list[Annotated[float, Field(ge=-MAX_LADO, le=MAX_LADO)]] | None = Field(
        None, min_length=4, max_length=4, description="[x0, y0, x1, y1] em pontos da página exibida, a partir do alto à esquerda. Sem ela, a página inteira")


class TextoParaSelecionar(BaseModel):
    pagina: int = Field(ge=1, le=100_000)


class Login(BaseModel):
    email: str = Field(max_length=320)
    senha: str = Field(max_length=500)


class PedidoOperacao(BaseModel):
    entradas: list[str] = Field(max_length=50)   # quantas, cada operação diz no catálogo
    parametros: dict[str, Any] = Field(default_factory=dict)
    chave_idempotencia: str | None = Field(default=None, max_length=100)
    aceite_riscos: str = Field(default="", max_length=100)   # só para operações com `risco` no catálogo (ADR 67 e 71)


class AlteraPoliticas(BaseModel):
    entrada_verificar_tarjas: bool | None = None
    entrada_recusar_javascript: bool | None = None
    saida_exigir_verificacao: bool | None = None
    saida_marca_dagua: bool | None = None
    saida_marca_dagua_texto: str | None = Field(default=None, max_length=politicas.MAX_TEXTO)


class ImagemDoEnvio(BaseModel):
    nome: str = Field(default="", max_length=500)
    tamanho: int = Field(gt=0)


class NovoEnvio(BaseModel):
    nome: str = Field(max_length=500)
    tamanho: int = Field(gt=0)
    pasta: str = Field(default="/", max_length=500)
    documento_id: str | None = Field(default=None, max_length=36)
    tipo: Literal["pdf", "office", "imagens"] = "pdf"
    arquivos: list[ImagemDoEnvio] = Field(default_factory=list, max_length=conversoes.MAX_IMAGENS)   # imagens: cada uma, na ordem das páginas
    ajuste: Literal[*conversoes.AJUSTES] = "maintainAspectRatio"
    cores: Literal[*conversoes.CORES] = "color"
    deitar: bool = True   # imagens: a página A4 vira de lado para a imagem larga


class NovoEnvioDoCelular(BaseModel, extra="forbid"):   # a pasta é a da sessão, e só entra documento novo
    nome: str = Field(max_length=500)
    tamanho: int = Field(gt=0)
    tipo: Literal["pdf", "imagens"] = "pdf"
    arquivos: list[ImagemDoEnvio] = Field(default_factory=list, max_length=celular.MAX_FOTOS)


class ConclusaoEnvio(BaseModel):
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")
    aceite_riscos: str = Field(default="", max_length=100)


class NovoEnvioCelular(BaseModel):
    pasta: str = Field(default=celular.PASTA_PADRAO, max_length=300)
    minutos: int = Field(default=celular.MINUTOS_PADRAO, ge=5, le=60)
    finalidade: Literal["arquivos", "assinatura"] = "arquivos"


class AssinaturaDoCelular(BaseModel, extra="forbid"):
    imagem: str = Field(max_length=imagens.MAX_BYTES * 4 // 3 + 64)


class NovoPedidoAssinatura(BaseModel):
    signatarios: list[str] = Field(min_length=1, max_length=pedidos_assinatura.MAX_SIGNATARIOS)
    mensagem: str = Field(default="", max_length=pedidos_assinatura.MAX_MENSAGEM)
    prazo_dias: int | None = Field(default=None, ge=1, le=90)
    confirmar_sem_verificacao: bool = False


class AssinarPedido(BaseModel):
    parametros: dict[str, Any] = Field(default_factory=dict)  # os de "Assinar com certificado", menos o destino


class RecusarPedido(BaseModel):
    motivo: str = Field(default="", max_length=500)


class PedidoAutomacao(BaseModel):
    nome: str = Field(min_length=1, max_length=120)
    passos: list[dict[str, Any]] = Field(min_length=1, max_length=automacoes.MAX_PASSOS)
    pasta_monitorada: str | None = Field(default=None, max_length=2000)
    destino: Literal["nova_versao", "novo_documento"] = "nova_versao"
    processar_assinados: bool = False   # só com pasta monitorada e com a declaração de riscos aceita na tela (ADR 90)
    aceite_riscos: str = Field(default="", max_length=100)


class AlteraAutomacao(BaseModel):
    nome: str | None = Field(default=None, min_length=1, max_length=120)
    passos: list[dict[str, Any]] | None = Field(default=None, min_length=1, max_length=automacoes.MAX_PASSOS)
    pasta_monitorada: str | None = Field(default=None, max_length=2000)
    destino: Literal["nova_versao", "novo_documento"] | None = None
    ativa: bool | None = None
    processar_assinados: bool | None = None
    aceite_riscos: str = Field(default="", max_length=100)


class PedidoComentario(BaseModel):
    texto: str = Field(min_length=1, max_length=comentarios.MAX_TEXTO)
    versao_id: str | None = Field(default=None, max_length=64)
    pagina: int | None = Field(default=None, ge=1, le=100_000)
    resposta_a: str | None = Field(default=None, max_length=64)


class AlteraComentario(BaseModel):
    resolvido: bool


class PedidoLote(BaseModel):
    operacao: str = Field(min_length=1, max_length=80)
    entradas: list[str] = Field(min_length=1, max_length=100)
    parametros: dict[str, Any] = Field(default_factory=dict)


class PedidoCompartilhamento(BaseModel):
    tipo: str = Field(pattern="^(usuario|equipe|link)$")
    alvo_id: str | None = None
    papel: Literal["leitor", "comentarista", "editor"] | None = None  # padrão: comentarista (link: sempre leitor)
    expira_em_horas: int | None = Field(default=None, ge=1, le=24 * 30)
    confirmar_sem_verificacao: bool = False


class PedidoCadastroToken(BaseModel):
    sha256: str = Field(pattern="^[0-9a-fA-F]{64}$")
    titular_id: str = Field(min_length=1, max_length=64)
    apelido: str = Field("", max_length=120)


class PedidoConfirmacaoToken(BaseModel):
    sha256: str = Field(pattern="^[0-9a-fA-F]{64}$")   # o certificado que a pessoa conferiu na tela


class PedidoAutorizacaoToken(BaseModel):
    usuario_id: str = Field(min_length=1, max_length=64)


class PedidoLiberarTentativa(BaseModel):
    confirmo_risco: bool = False


class AlteraCompartilhamento(BaseModel):
    papel: Literal["leitor", "comentarista", "editor"]


class NovaChave(BaseModel):
    nome: str = Field(min_length=1, max_length=100)
    escopos: list[str] = Field(min_length=1)
    expira_em_dias: int | None = Field(default=90, ge=1, le=365)


class NovoUsuario(BaseModel):
    email: str = Field(max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    nome: str = Field(min_length=1, max_length=200)
    papel: str = Field(default="usuario", pattern="^(admin|usuario)$")
    senha: str | None = Field(default=None, max_length=500)


class NovoTokenSCIM(BaseModel):
    descricao: str = Field(min_length=1, max_length=100)


class AlteraUsuario(BaseModel):
    nome: str | None = Field(default=None, max_length=200)
    papel: str | None = Field(default=None, pattern="^(admin|usuario)$")
    ativo: bool | None = None


class NovaEquipe(BaseModel):
    nome: str = Field(min_length=1, max_length=200)


class NovaOrganizacao(BaseModel):
    nome: str = Field(min_length=1, max_length=120)
    admin_email: str = Field(max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    admin_nome: str = Field(min_length=1, max_length=200)
    cota_bytes: int | None = Field(default=None, ge=1)
    destino: str = Field(default="padrao", pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")


class AlteraOrganizacao(BaseModel):
    model_config = {"extra": "forbid"}
    nome: str | None = Field(default=None, min_length=1, max_length=120)
    cota_bytes: int | None = Field(default=None, ge=1)   # null remove a cota
    destino: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")   # residência (ADR 63)


class NovoAdministradorOrganizacao(BaseModel):
    email: str = Field(max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    nome: str = Field(min_length=1, max_length=200)


class Membro(BaseModel):
    usuario_id: str
    papel: str = Field(default="membro", pattern="^(membro|gestor)$")


class AlteraDocumento(BaseModel):
    nome: str | None = Field(default=None, min_length=1, max_length=200)
    pasta: str | None = Field(default=None, max_length=2000)


class PedidoPasta(BaseModel):
    caminho: str = Field(max_length=2000)


class PedidoRenomearPasta(PedidoPasta):
    nome: str = Field(min_length=1, max_length=100)


class TrocaSenha(BaseModel):
    atual: str = Field(max_length=500)
    nova: str = Field(min_length=12, max_length=500)
    revogar_chaves: bool = False


class PedidoPerguntaIA(BaseModel):
    versao_id: str = Field(max_length=64)
    modo: Literal["pergunta", "resumo"] = "pergunta"
    pergunta: str = Field(default="", max_length=ia.MAX_PERGUNTA)
    paginas: str | None = Field(default=None, max_length=200)
    confirmar_envio_externo: bool = False
    confirmar_comando_escondido: bool = False


class PedidoPropostaIA(BaseModel):
    versao_id: str = Field(max_length=64)
    pedido: str = Field(min_length=1, max_length=ia.MAX_PEDIDO)
    confirmar_envio_externo: bool = False


class PedidoClassificacaoIA(BaseModel):
    versao_id: str = Field(max_length=64)
    confirmar_envio_externo: bool = False
    confirmar_comando_escondido: bool = False


class PaginaWeb(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    pasta: str = Field(default="/", max_length=2000)


class PedidoCamposIA(BaseModel):
    versao_id: str = Field(max_length=64)
    paginas: str | None = Field(default=None, max_length=200)
    confirmar_envio_externo: bool = False
    confirmar_comando_escondido: bool = False


class ExecutarPropostaIA(BaseModel):
    confirmar: bool = False
    destino: Literal["nova_versao", "novo_documento"] = "nova_versao"
    confirmar_alteracao_assinado: bool = False


# ---------------------------------------------------------------------------- aplicação
LARGURAS_PAGINA = (120, 240, 480, 800, 1200, 1800, 2400)   # as mesmas de web/vista_pdf.js
# Ampliada, a página é desenhada em lotes menores: o núcleo gasta a memória e o tempo de um lote de 8 páginas de 1.200 px.
_LOTE_AMPLIADO = {1800: 4, 2400: 2}
_MAX_PONTOS_AMPLIADOS = 26_000_000   # por lote: uma tira comprida ou uma planta não passa disso


def _dpi_da_pagina(tamanhos: list, largura: int) -> int:
    """A resolução que dá `largura` px à página mais larga do lote."""
    dpi = int(largura * 72 / (max(w for w, _ in tamanhos) or 612) + 0.999)
    if largura not in _LOTE_AMPLIADO:
        return max(10, min(200, dpi))
    area = sum(w * h for w, h in tamanhos) or 1
    return max(10, min(300, dpi, int(72 * math.sqrt(_MAX_PONTOS_AMPLIADOS / area))))


def criar_app(config: Config | None = None, *, iniciar_trabalhadores: bool | None = None) -> FastAPI:
    config = config or carregar()
    st: dict[str, Estado] = {}

    @asynccontextmanager
    async def ciclo(app: FastAPI):
        e = Estado(config)
        e.garantir_admin_inicial()
        st["e"] = e
        rodar = config.trabalhadores > 0 if iniciar_trabalhadores is None else iniciar_trabalhadores
        if rodar:
            e.no.papel, e.no.linhas = "web+trabalhador", max(1, config.trabalhadores)
        try:
            e.no.sinal()
        except Exception as ex:  # sem banco: o /pronto aponta e o laço do sinal tenta de novo
            log.warning("primeiro sinal sem banco: %s", ex)
        parar_sinal = threading.Event()
        sinal = servidores.iniciar(e.no, parar_sinal, e.a_cada_sinal)
        exportador = e.rastreador.iniciar(parar_sinal) if e.rastreador.ligado else None
        carteiro = notificacoes.iniciar(e.banco, config, parar_sinal)
        if rodar:
            e.parar, _ = trabalhos.iniciar_trabalhadores([e.executor() for _ in range(max(1, config.trabalhadores))])
            manutencao.iniciar(e.banco, e.arm, config, e.parar)
        yield
        if e.parar:
            e.parar.set()
        e.transferencias.parar()
        parar_sinal.set()
        sinal.join(timeout=10)
        if exportador is not None:
            exportador.join(timeout=15)
        if carteiro is not None:
            carteiro.join(timeout=10)
        e.montador.shutdown(wait=True, cancel_futures=True)   # o que não começou volta a ser pedido (envios.MONTAGEM_MIN)
        e.banco.fechar()

    memoria.envios_no_disco(config.dir_envios or config.dir_temp)
    app = FastAPI(title="AutosPDF", version=__version__, lifespan=ciclo, docs_url=None, redoc_url=None,
                  openapi_url="/api/openapi.json")
    app.state.st = st

    def E() -> Estado:
        return st["e"]

    # ------------------------------------------------------------------ middleware
    def _recusa(request: Request, status: int, codigo: str, mensagem: str) -> Response:
        if request.url.path.startswith("/scim/"):
            return _scim_resposta(scim.ErroSCIM(status, mensagem).corpo(), status)
        return _erro(status, codigo, mensagem)

    def _corpo_grande(request: Request) -> Response:
        if limites.e_envio(request.method, request.url.path):
            extra = f" de uma vez. Arquivos de até {config.max_arquivo_bytes // memoria.MB} MB entram em partes (/api/v1/envios)" \
                if config.max_arquivo_bytes > config.max_upload_bytes else ""
            return _recusa(request, 413, "arquivo_grande", f"O envio excede o limite de {config.max_upload_mb} MB{extra}.")
        return _recusa(request, 413, "requisicao_grande", "A requisição é grande demais.")

    def _auditar_envio_negado(c, request: Request) -> None:
        soma = E().negacoes_anonimas.anotar(request.client.host if request.client else None, "envio_celular.receber")
        if soma is not None:
            auditoria.registrar(c, acao="envio_celular.receber", resultado="negado", canal="celular", ator_tipo="anonimo", detalhe=soma or None)

    def _credencial_do_corpo(request: Request) -> Response | None:
        """Corpo acima de 1 MB só é lido de quem apresenta credencial válida: None, ou a recusa que a rota daria."""
        caminho = request.url.path
        if caminho.startswith("/scim/"):
            with E().banco.conexao() as c:
                if E().config.scim_ligado and scim.autenticar(c, request.headers.get("authorization")) is not None:
                    return None
            return _recusa(request, 401, "", "Token SCIM ausente, inválido ou revogado.")
        if caminho.startswith("/api/v1/celular/"):
            _, _, _, _, token, *resto = caminho.split("/")
            with E().banco.conexao() as c:
                if (envio := celular.por_token(c, token, envio_id=resto[1] if len(resto) > 1 and resto[0] == "envios" else None)) is not None:
                    request.scope["autospdf.dono"] = envio["usuario_id"]
                    return None
                _auditar_envio_negado(c, request)
            return _erro(404, "nao_encontrado", "Este QR Code expirou ou foi encerrado. Gere outro no computador.")
        try:
            p = _principal(request)
        except ErroApi as ex:
            return _erro(ex.status, ex.codigo, ex.mensagem)
        if p is None:
            return _erro(401, "nao_autenticado", "Faça login para continuar.")
        request.scope["autospdf.dono"] = p.usuario_id
        return None

    async def _conferir_corpo(request: Request) -> Response | None:
        return await run_in_threadpool(_credencial_do_corpo, request)

    async def _reservar_corpo(request: Request, onde: str, tamanho: int) -> memoria.Reserva:
        orcamento = E().memoria if onde == "memoria" else E().arm.disco
        return await run_in_threadpool(orcamento.reservar, tamanho, request.scope.get("autospdf.dono"))

    def _servidor_ocupado(request: Request) -> Response:
        resp = _recusa(request, 503, memoria.Ocupado.codigo, memoria.Ocupado.mensagem)
        resp.headers["Retry-After"] = str(memoria.TENTAR_DEPOIS_S)
        return resp

    # Antes de `cabecalhos` no código, portanto por dentro dele: a recusa também ganha os cabeçalhos e a linha no registro.
    app.add_middleware(limites.LimiteDeCorpo, max_envio=config.max_upload_bytes, conferir=_conferir_corpo, grande=_corpo_grande,
                       reservar=_reservar_corpo, ocupado=_servidor_ocupado)

    @app.middleware("http")
    async def cabecalhos(request: Request, chamar):
        inicio = time.monotonic()
        caminho_bruto = request.url.path
        e = st.get("e")
        if e is None or not e.rastreador.ligado or caminho_bruto in _SEM_RASTRO or caminho_bruto.startswith("/web/"):
            resp = await chamar(request)
        else:
            with e.rastreador.trecho(request.method, "servidor", "", {"http.request.method": request.method}) as tr:
                resp = await chamar(request)
                rota = getattr(request.scope.get("route"), "path", None)
                if rota:
                    tr.nome = f"{request.method} {rota}"
                    tr.atributo("http.route", rota)
                tr.atributo("http.response.status_code", resp.status_code)
                p_ = getattr(request.state, "principal", None)
                if p_ is not None:
                    tr.atributo("autospdf.canal", p_.canal)
                if resp.status_code >= 500:
                    tr.erro(f"http_{resp.status_code}")
        if e is not None and caminho_bruto not in _SEM_RASTRO and not caminho_bruto.startswith("/web/"):
            e.medidor.http(resp.status_code, time.monotonic() - inicio)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        if request.url.path.startswith(("/api/", "/l/", "/m/", "/mcp")):
            resp.headers["Cache-Control"] = "no-store"
        if config.cookie_seguro:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        # o token do link e o do envio pelo celular nunca vão para o log
        caminho = re.sub(r"^/(l|m|api/v1/celular)/[^/]+", r"/\1/***", request.url.path)
        log.info("%s %s %s %dms", request.method, caminho, resp.status_code, int((time.monotonic() - inicio) * 1000))
        return resp

    # ------------------------------------------------------------------ erros
    def _auditar_negacao(request: Request, acao: str, objeto_tipo: str | None, objeto_id: str | None, motivo: str) -> None:
        p: Principal | None = getattr(request.state, "principal", None)
        soma = {} if p else E().negacoes_anonimas.anotar(request.client.host if request.client else None, acao)
        if soma is None:
            return
        try:
            with E().banco.conexao() as c:
                auditoria.registrar(c, acao=acao, resultado="negado", canal=p.canal if p else "web",
                                    ator_tipo=p.ator_tipo if p else "anonimo", ator_id=p.usuario_id if p else None,
                                    objeto_tipo=objeto_tipo, objeto_id=None if soma else objeto_id, detalhe={"motivo": motivo, **soma})
        except Exception:
            log.exception("falha ao auditar negação")

    def _explicar(ex: Exception) -> dict:
        """A falha de um trabalho que corre fora do pedido, com o código e a mensagem que o pedido teria."""
        status, codigo, mensagem = 500, "falha_interna", "Não foi possível concluir agora. Tente de novo em instantes."
        if isinstance(ex, NaoEncontrado):
            status, codigo, mensagem = (403, "acesso_revogado", "A conta ou a chave que fez este pedido não vale mais.") \
                if ex.motivo in ("conta_inativa", "chave_revogada") else (404, "nao_encontrado", "Arquivo ou recurso não encontrado.")
        elif isinstance(ex, SemPermissao):
            status, codigo, mensagem = 403, "sem_permissao", ex.mensagem
        elif isinstance(ex, CotaExcedida):
            status, codigo, mensagem = 507, "cota_excedida", COTA_EXCEDIDA
        elif isinstance(ex, DestinoIndisponivel):
            status, codigo, mensagem = 503, "destino_indisponivel", DESTINO_INDISPONIVEL
        elif isinstance(ex, memoria.Ocupado):
            status, codigo, mensagem = 503, ex.codigo, ex.mensagem
        elif isinstance(ex, (envios.ErroEnvio, ErroApi)):
            status, codigo, mensagem = ex.status, ex.codigo, ex.mensagem
        elif isinstance(ex, (ErroNextcloud, ErroNuvem, ErroNucleo)):
            status, codigo, mensagem = _status_externo(ex), ex.codigo, ex.mensagem
        elif isinstance(ex, (pdf_util.ArquivoInvalido, ferramentas_pdf.ErroPdf)):
            status, codigo, mensagem = 422, ex.codigo, ex.mensagem
        else:
            log.error("falha fora do pedido", exc_info=ex)
        return {"status": status, "codigo": codigo, "mensagem": mensagem}

    def _status_externo(ex: ErroNextcloud | ErroNuvem | ErroNucleo) -> int:
        """Nunca 401: o navegador entenderia como sessão expirada na plataforma."""
        if isinstance(ex, ErroNucleo):
            return {"nucleo_indisponivel": 503, "pdf_invalido": 422}.get(ex.codigo, 502)
        return {"caminho_invalido": 422, "nextcloud_credenciais": 409, "nextcloud_nao_encontrado": 404, "nextcloud_conflito": 409,
                "id_invalido": 422, "destino_invalido": 422, "integracao_desativada": 404, "nuvem_desconectada": 409, "nuvem_reconectar": 409,
                "nuvem_nao_encontrado": 404, "nuvem_sem_permissao": 403, "formato_nao_suportado": 415, "arquivo_grande": 413, "nuvem_ocupado": 503,
                **({"tempo_excedido": 504} if isinstance(ex, ErroNuvem) else {})}.get(ex.codigo, 502)

    @app.exception_handler(NaoEncontrado)
    async def _nao_encontrado(request: Request, e: NaoEncontrado):
        _auditar_negacao(request, e.acao, e.objeto_tipo, e.objeto_id, e.motivo)
        return _erro(404, "nao_encontrado", "Arquivo ou recurso não encontrado.")

    @app.exception_handler(SemPermissao)
    async def _sem_permissao(request: Request, e: SemPermissao):
        _auditar_negacao(request, e.acao, None, None, "sem_permissao")
        return _erro(403, "sem_permissao", e.mensagem)

    @app.exception_handler(CotaExcedida)
    async def _cota_excedida(request: Request, e: CotaExcedida):
        return _erro(507, "cota_excedida", COTA_EXCEDIDA, cota_bytes=e.cota, uso_bytes=e.uso)

    @app.exception_handler(DestinoIndisponivel)
    async def _destino_indisponivel(request: Request, e: DestinoIndisponivel):
        log.error("%s", e)
        return _erro(503, "destino_indisponivel", DESTINO_INDISPONIVEL)

    @app.exception_handler(trabalhos.ErroTrabalho)
    async def _erro_trabalho(request: Request, e: trabalhos.ErroTrabalho):   # recusas antes de entrar na fila
        return _erro({"fila_cheia": 429, "entradas_grandes": 413, "arquivo_grande_para_operacao": 413}.get(e.codigo, 422), e.codigo, e.mensagem)

    @app.exception_handler(conversoes.ConversaoRecusada)
    async def _conversao_recusada(request: Request, e: conversoes.ConversaoRecusada):
        return _erro(422, e.codigo, e.mensagem)

    @app.exception_handler(envios.ErroEnvio)
    async def _erro_envio_partes(request: Request, e: envios.ErroEnvio):
        return _erro(e.status, e.codigo, e.mensagem, **e.extra)

    @app.exception_handler(ErroApi)
    async def _erro_api(request: Request, e: ErroApi):
        return _erro(e.status, e.codigo, e.mensagem, **e.extra)

    @app.exception_handler(catalogo.ParametroInvalido)
    async def _param(request: Request, e: catalogo.ParametroInvalido):
        return _erro(422, "parametro_invalido", e.mensagem)

    @app.exception_handler(servicos.CursorInvalido)
    async def _cursor_invalido(request: Request, e: servicos.CursorInvalido):
        return _erro(422, e.codigo, e.mensagem)

    @app.exception_handler(pdf_util.ArquivoInvalido)
    async def _arquivo(request: Request, e: pdf_util.ArquivoInvalido):
        return _erro(422, e.codigo, e.mensagem)

    @app.exception_handler(ferramentas_pdf.ErroPdf)
    async def _erro_pdf(request: Request, e: ferramentas_pdf.ErroPdf):
        return _erro(422, e.codigo, e.mensagem)

    @app.exception_handler(comentarios.ErroComentario)
    async def _erro_comentario(request: Request, e: comentarios.ErroComentario):
        return _erro(e.status, e.codigo, e.mensagem)

    @app.exception_handler(riscos.RiscoRecusado)
    async def _risco_recusado(request: Request, e: riscos.RiscoRecusado):
        if e.status == 403:
            _auditar_negacao(request, "risco.aceitar", None, None, e.codigo)
        return _erro(e.status, e.codigo, e.mensagem, **e.extra)

    @app.exception_handler(servicos.ErroPasta)
    async def _erro_pasta(request: Request, e: servicos.ErroPasta):
        return _erro(e.status, e.codigo, e.mensagem)

    @app.exception_handler(automacoes.ErroAutomacao)
    async def _erro_automacao(request: Request, e: automacoes.ErroAutomacao):
        return _erro(e.status, e.codigo, e.mensagem)

    @app.exception_handler(token_a3.ErroToken)
    async def _erro_token(request: Request, e: token_a3.ErroToken):
        return _erro(e.status, e.codigo, e.mensagem)

    @app.exception_handler(certificados.ErroCertificado)
    async def _erro_certificado(request: Request, e: certificados.ErroCertificado):
        return _erro(e.status, e.codigo, e.mensagem)

    @app.exception_handler(ErroNextcloud)
    async def _erro_nextcloud(request: Request, e: ErroNextcloud):
        return _erro(_status_externo(e), e.codigo, e.mensagem)

    @app.exception_handler(ErroNuvem)
    async def _erro_nuvem(request: Request, e: ErroNuvem):
        return _erro(_status_externo(e), e.codigo, e.mensagem)

    @app.exception_handler(ia.ErroIA)
    async def _erro_ia(request: Request, e: ia.ErroIA):
        return _erro(e.status, e.codigo, e.mensagem, **({"detalhe": e.detalhe} if e.detalhe else {}))

    @app.exception_handler(ErroModelo)
    async def _erro_modelo(request: Request, e: ErroModelo):
        return _erro(e.status, e.codigo, e.mensagem)

    @app.exception_handler(ErroNucleo)
    async def _nucleo(request: Request, e: ErroNucleo):
        return _erro(_status_externo(e), e.codigo, e.mensagem)

    @app.exception_handler(memoria.Ocupado)
    async def _ocupado(request: Request, e: memoria.Ocupado):
        return _servidor_ocupado(request)

    @app.exception_handler(ErroIntegridade)
    async def _integridade(request: Request, e: ErroIntegridade):
        log.error("falha de integridade do armazenamento: %s", e)
        return _erro(500, "integridade", "O conteúdo armazenado não passou na verificação de integridade. Avise o administrador.")

    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def _validacao(request: Request, e: RequestValidationError):
        campos = sorted({".".join(str(x) for x in err.get("loc", [])[1:]) for err in e.errors()})
        return _erro(422, "requisicao_invalida", "Dados da requisição inválidos: " + ", ".join(c for c in campos if c) + ".")

    # ------------------------------------------------------------------ documentação da API
    @app.get("/api/docs", include_in_schema=False)
    def documentacao_api():
        """Swagger com o esquema embutido. O programa vem de um CDN, então a página roda numa origem isolada (`sandbox`): não
        tem os cookies de quem está conectado, não fala com a API e não envia nada. Versão e hash fixados."""
        esquema = json.dumps(app.openapi(), ensure_ascii=False).replace("<", "\\u003c")
        cdn = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14"
        return HTMLResponse(f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><title>AutosPDF: documentação da API (Swagger)</title>
<link rel="stylesheet" href="{cdn}/swagger-ui.css" integrity="sha256-QBcPDuhZ0X+SExunBzKaiKBw5PZodNETZemnfSMvYRc=" crossorigin="anonymous">
</head><body><div id="swagger-ui">Carregando a documentação. Sem internet, use o esquema em /api/openapi.json.</div>
<script src="{cdn}/swagger-ui-bundle.js" integrity="sha256-wuSp7wgUSDn/R8FCAgY+z+TlnnCk5xVKJr1Q2IDIi6E=" crossorigin="anonymous"></script>
<script>SwaggerUIBundle({{ spec: {esquema}, dom_id: "#swagger-ui", supportedSubmitMethods: [] }});</script>
</body></html>""", headers={"Content-Security-Policy": "sandbox allow-scripts; default-src 'none'; img-src data:; "
                            "script-src 'unsafe-inline' https://cdn.jsdelivr.net; style-src 'unsafe-inline' https://cdn.jsdelivr.net; "
                            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})

    # ------------------------------------------------------------------ autenticação
    def _principal(request: Request) -> Principal | None:
        auth = request.headers.get("authorization", "")
        canal = "mcp" if request.url.path.startswith("/mcp") else "api"
        if auth.lower().startswith("bearer "):
            partes = seguranca.separar_chave_api(auth[7:].strip())
            if not partes:
                return None
            prefixo, segredo = partes
            with E().banco.conexao() as c:
                k = c.execute(
                    """SELECT k.*, u.papel, u.ativo, u.nome, u.organizacao_id, o.principal AS org_principal
                         FROM chaves_api k JOIN usuarios u ON u.id = k.usuario_id JOIN organizacoes o ON o.id = u.organizacao_id
                        WHERE k.prefixo = %s""", (prefixo,)).fetchone()
                if (k is None or k["revogada_em"] is not None or not k["ativo"]
                        or (k["expira_em"] and k["expira_em"] < datetime.now(timezone.utc))
                        or not seguranca.iguais(k["segredo_hash"], seguranca.hash_token(segredo))):
                    return None
                c.execute("UPDATE chaves_api SET ultimo_uso = now() WHERE id = %s", (k["id"],))
            escopos = frozenset(k["escopos"]) & escopos_da_sessao(k["papel"])
            return Principal(k["usuario_id"], k["papel"], "chave_api", canal, escopos, k["id"], k["nome"],
                             organizacao_id=k["organizacao_id"], org_principal=k["org_principal"])
        token = request.cookies.get(COOKIE_SESSAO)
        if not token:
            return None
        with E().banco.conexao() as c:
            s = c.execute(
                """SELECT s.id, s.usuario_id, u.papel, u.ativo, u.nome, u.deve_trocar_senha, u.organizacao_id, o.principal AS org_principal
                     FROM sessoes s JOIN usuarios u ON u.id = s.usuario_id JOIN organizacoes o ON o.id = u.organizacao_id
                    WHERE s.token_hash = %s AND s.revogada_em IS NULL AND s.expira_em > now()""",
                (seguranca.hash_token(token),)).fetchone()
        if s is None or not s["ativo"]:
            return None
        if request.method not in METODOS_SEGUROS:
            enviado = request.headers.get("x-csrf-token", "")
            esperado = request.cookies.get(COOKIE_CSRF, "")
            if not enviado or not esperado or not seguranca.iguais(enviado, esperado):
                raise ErroApi(403, "csrf", "Sessão expirada ou requisição de origem não confiável. Recarregue a página.")
        return Principal(s["usuario_id"], s["papel"], "sessao", "web", escopos_da_sessao(s["papel"]), nome=s["nome"],
                         deve_trocar_senha=s["deve_trocar_senha"], organizacao_id=s["organizacao_id"], org_principal=s["org_principal"],
                         sessao_id=s["id"])

    def _exigir_acesso_vigente(c, p: Principal) -> None:
        """Logo antes de gravar uma credencial nova, na transação que a grava (contas.acesso_vigente, ADR 72)."""
        if not contas.acesso_vigente(c, p):
            raise ErroApi(401, "nao_autenticado", "Faça login para continuar.")

    def principal(request: Request) -> Principal:
        p = _principal(request)
        if p is None:
            raise ErroApi(401, "nao_autenticado", "Faça login para continuar.")
        request.state.principal = p
        if p.tipo == "chave_api" and p.escopos == frozenset({"metricas"}) and request.url.path != "/api/v1/metricas":
            # chave do Prometheus (ADR 61): só lê as métricas, nem a própria atividade da conta
            raise SemPermissao("chave_api.metricas", "Esta chave só lê as métricas.")
        if p.deve_trocar_senha and request.url.path not in ROTAS_COM_SENHA_PROVISORIA:
            raise ErroApi(403, "troca_senha_obrigatoria", "Troque a senha provisória antes de continuar.")
        return p

    def so_sessao(p: Principal = Depends(principal)) -> Principal:
        if p.tipo != "sessao":
            raise SemPermissao("conta.gerir", "Esta ação só pode ser feita pela interface, com login do próprio usuário.")
        return p

    def admin(p: Principal = Depends(principal)) -> Principal:
        """Administração da própria organização (ADR 62): contas, equipes, SCIM, uso e auditoria de quem é dela."""
        p.exigir_admin("admin")
        return p

    def admin_instalacao(p: Principal = Depends(principal)) -> Principal:
        """Administração da organização principal: políticas, servidores, métricas, auditoria completa e organizações."""
        p.exigir_admin_instalacao("admin.instalacao")
        return p

    def admin_na_interface(p: Principal = Depends(so_sessao)) -> Principal:
        """O que dá poder a uma conta (criar, promover, redefinir a senha) exige login: uma chave de API não basta."""
        p.exigir_admin("admin")
        return p

    def admin_instalacao_na_interface(p: Principal = Depends(so_sessao)) -> Principal:
        p.exigir_admin_instalacao("admin.instalacao")
        return p

    def _conta_da_organizacao(c, p: Principal, usuario_id: str, acao: str, travar: bool = False) -> dict:
        """Conta da mesma organização de quem pede; de outra (ou inexistente): 404 e auditoria."""
        u = c.execute("SELECT * FROM usuarios WHERE id::text = %s AND organizacao_id = %s" + (" FOR NO KEY UPDATE" if travar else ""),
                      (usuario_id, p.organizacao_id)).fetchone()
        if u is None:
            raise NaoEncontrado(acao, "usuario", usuario_id, "outra_organizacao_ou_inexistente")
        return u

    def _equipe_da_organizacao(c, p: Principal, equipe_id: str, acao: str) -> dict:
        e_ = c.execute("SELECT * FROM equipes WHERE id::text = %s AND organizacao_id = %s", (equipe_id, p.organizacao_id)).fetchone()
        if e_ is None:
            raise NaoEncontrado(acao, "equipe", equipe_id, "outra_organizacao_ou_inexistente")
        return e_

    def _audit(c, p: Principal | None, acao: str, objeto_tipo: str | None = None, objeto_id: Any = None, resultado: str = "sucesso",
               detalhe: dict | None = None, canal: str | None = None) -> None:
        auditoria.de(c, p, acao, objeto_tipo, objeto_id, resultado, detalhe, canal)

    def _audit_isolado(p: Principal | None, acao: str, objeto_tipo: str | None, objeto_id: Any, resultado: str, detalhe: dict | None = None) -> None:
        """Auditoria em transação própria: sobrevive ao erro que será devolvido em seguida.

        Usar só quando a transação corrente ainda não registrou auditoria (a trava da cadeia é por transação).
        """
        with E().banco.conexao() as c2:
            _audit(c2, p, acao, objeto_tipo, objeto_id, resultado, detalhe)

    # ------------------------------------------------------------------ sessão e conta
    def _abrir_sessao(c, usuario_id, metodo: str) -> str:
        token = seguranca.novo_token()
        c.execute("""INSERT INTO sessoes (id, usuario_id, token_hash, expira_em, metodo)
                     VALUES (%s, %s, %s, now() + make_interval(hours => %s), %s)""",
                  (uuid.uuid4(), usuario_id, seguranca.hash_token(token), config.sessao_horas, metodo))
        return token

    def _cookies_sessao(resp: Response, token: str, csrf: str) -> None:
        idade = config.sessao_horas * 3600
        resp.set_cookie(COOKIE_SESSAO, token, max_age=idade, httponly=True, secure=config.cookie_seguro, samesite="strict", path="/")
        resp.set_cookie(COOKIE_CSRF, csrf, max_age=idade, httponly=False, secure=config.cookie_seguro, samesite="strict", path="/")

    def _credenciais_invalidas() -> ErroApi:
        return ErroApi(401, "credenciais_invalidas", "E-mail ou senha incorretos. Depois de "
                       f"{contas.MAX_FALHAS_ORIGEM} tentativas erradas, é preciso esperar {contas.MINUTOS_BLOQUEIO} minutos.")

    def _com_vaga(origem: str, calculo):
        """Cálculo de senha dentro do limite do servidor; sem lugar, pede para tentar de novo, sem dizer que a senha errou."""
        try:
            with E().vagas_senha.ocupar(origem):
                return calculo()
        except contas.SemVaga:
            raise ErroApi(503, "servidor_ocupado", "Há muitas tentativas de acesso agora. Tente de novo em instantes.") from None

    def _auditar_falha_de_login(c, endereco: str | None, resultado: str, motivo: str, usuario_id) -> None:
        """Falha que qualquer pessoa provoca sem limite (conta inexistente ou já bloqueada): depois de muitas, só a soma."""
        soma = E().falhas_login.anotar(endereco, "sessao.entrar")
        if soma is not None:
            _audit(c, None, "sessao.entrar", "usuario", None if soma else usuario_id, resultado, {"motivo": motivo, **soma})

    @app.post("/api/v1/sessao")
    def entrar(dados: Login, request: Request):
        e = E()
        email = dados.email.strip().lower()
        endereco = request.client.host if request.client else None
        erro: ErroApi | None = None
        token = ""
        # A senha é conferida sem ocupar conexão do banco: o cálculo é caro e pode ser pedido por quem não tem conta.
        lido = e.banco.um("SELECT senha_hash FROM usuarios WHERE email = %s", (email,))
        certa = _com_vaga(contas.rede_de(endereco), lambda: seguranca.conferir_senha(lido["senha_hash"] if lido else None, dados.senha))
        # Numa transação só: a contagem de falhas e a auditoria ficam gravadas mesmo com erro, e uma troca de senha simultânea
        # espera a trava da conta, então a sessão aberta aqui também é encerrada por ela.
        with e.banco.conexao() as c:
            atendida = time.monotonic()   # depois da espera por uma conexão, que é igual para todos
            u = c.execute("SELECT * FROM usuarios WHERE email = %s FOR NO KEY UPDATE", (email,)).fetchone()
            origem = contas.origem_de(endereco, u["id"]) if u else ""
            # A senha conferida só vale se ainda é a da conta: pode ter sido redefinida durante o cálculo.
            certa = certa and u is not None and u["ativo"] and u["senha_hash"] == lido["senha_hash"]
            # Conta bloqueada, senha errada e conta inexistente respondem igual e gastam o mesmo tempo: a resposta não revela
            # quais e-mails têm conta. A auditoria e a lista de usuários mostram o bloqueio à administração.
            if u and contas.senha_bloqueada(c, u["id"], origem):
                _auditar_falha_de_login(c, endereco, "negado", "bloqueado", u["id"])
                erro = _credenciais_invalidas()
            elif not certa:
                if u:   # conta que ainda conta as falhas: cada uma fica registrada, e o bloqueio limita quantas são
                    contas.registrar_falha(c, u["id"], origem)
                    _audit(c, None, "sessao.entrar", "usuario", u["id"], "falha", {"motivo": "credenciais"})
                else:
                    _auditar_falha_de_login(c, endereco, "falha", "credenciais", None)
                erro = _credenciais_invalidas()
            elif not sso.senha_permitida(config, u["papel"]):  # só depois da senha certa: nada revela o tipo da conta
                _audit(c, None, "sessao.entrar", "usuario", u["id"], "negado", {"motivo": "senha_desativada"})
                erro = ErroApi(403, "login_senha_desativado", "Entre pelo login único do escritório. A senha só vale para a administração.")
            else:
                contas.esquecer_falhas(c, u["id"], origem)
                token = _abrir_sessao(c, u["id"], "senha")
                _audit(c, None, "sessao.entrar", "usuario", u["id"], "sucesso", {"metodo": "senha"}, canal="web")
        if erro:
            # O que se grava depende de a conta existir e de quantas tentativas houve; a hora da resposta, não.
            time.sleep(max(0.0, ESPERA_APOS_FALHA_S - (time.monotonic() - atendida)))
            raise erro
        csrf = seguranca.novo_token()
        resp = JSONResponse({"usuario": {"id": str(u["id"]), "nome": u["nome"], "papel": u["papel"],
                                         "deve_trocar_senha": u["deve_trocar_senha"]}, "csrf": csrf})
        _cookies_sessao(resp, token, csrf)
        return resp

    @app.delete("/api/v1/sessao")
    def sair(request: Request, p: Principal = Depends(so_sessao)):
        with E().banco.conexao() as c:
            c.execute("UPDATE sessoes SET revogada_em = now() WHERE token_hash = %s", (seguranca.hash_token(request.cookies.get(COOKIE_SESSAO, "")),))
            _audit(c, p, "sessao.sair", "usuario", p.usuario_id)
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE_SESSAO, path="/")
        resp.delete_cookie(COOKIE_CSRF, path="/")
        return resp

    # ------------------------------------------------------------------ login único (ADR 58)
    MENSAGENS_SSO = {
        "ok": (200, "Login concluído. Abrindo o AutosPDF…"),
        "recusada": (400, "O login foi cancelado na página do provedor."),
        "invalida": (400, "O login não pôde ser concluído. Comece de novo pela página do AutosPDF, neste mesmo navegador."),
        "falha": (502, "O provedor de login não respondeu como esperado. Tente de novo em instantes."),
        "conta_inexistente": (403, "Não há conta no AutosPDF para o seu e-mail. Peça acesso à administração."),
        "conta_inativa": (403, "Sua conta no AutosPDF está desativada. Fale com a administração."),
        "email_nao_verificado": (403, "O provedor não confirmou o seu e-mail, ou você ainda não tem conta aqui. Peça o acesso à administração."),
        "sem_identificador": (403, "O provedor não informou o seu identificador. Fale com a administração."),
        "sem_email": (403, "O provedor não informou o seu e-mail. Fale com a administração."),
        "dominio_nao_aceito": (403, "O domínio do seu e-mail não é aceito nesta instalação."),
        "conta_ja_ligada": (403, "Esta conta do AutosPDF já está ligada a outra pessoa no provedor. Fale com a administração."),
    }

    def _pagina_sso(resultado: str, *, destino: str | None = None, cookies: tuple[str, str] | None = None) -> Response:
        """Página simples (nada do provedor) que segue por uma navegação do próprio site: assim o cookie de sessão
        (SameSite=Strict) acompanha, e o código e o estado saem do histórico do navegador."""
        status, texto = MENSAGENS_SSO[resultado]
        destino = destino or ("/" if resultado == "ok" else f"/?sso=erro&motivo={resultado}")
        d, t = html.escape(destino), html.escape(texto)
        corpo = ('<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8">'
                 '<meta name="viewport" content="width=device-width, initial-scale=1">'
                 f'<meta http-equiv="refresh" content="0;url={d}"><title>AutosPDF</title>'
                 f'<link rel="stylesheet" href="/web/{versao_web}/tokens.css"><link rel="stylesheet" href="/web/{versao_web}/estilo.css"></head>'
                 f'<body><main class="retorno-nuvem"><p>{t}</p><p><a href="{d}">Voltar ao AutosPDF</a></p></main></body></html>')
        resp = Response(corpo, status_code=status, media_type="text/html; charset=utf-8")
        if cookies:
            _cookies_sessao(resp, *cookies)
        if destino.startswith("/") and not destino.startswith("/api/v1/sso/"):
            resp.delete_cookie(sso.COOKIE, path=sso.CAMINHO_COOKIE)
        return resp

    def _auditar_sso(resultado: str, protocolo: str, motivo: str, usuario_id=None) -> None:
        soma = {} if usuario_id else E().negacoes_anonimas.anotar(None, "sessao.entrar_sso")
        if soma is None:
            return
        with E().banco.conexao() as c:
            auditoria.registrar(c, acao="sessao.entrar_sso", resultado=resultado, canal="web",
                                ator_tipo="usuario" if usuario_id else "anonimo", ator_id=usuario_id,
                                objeto_tipo="usuario" if usuario_id else None, objeto_id=usuario_id,
                                detalhe={"protocolo": protocolo, "motivo": motivo, **soma})

    def _ator_usuario(uid) -> dict:
        return {"canal": "web", "ator_tipo": "usuario", "ator_id": uid, "objeto_tipo": "usuario", "objeto_id": uid}

    def _ligar_conta(c, protocolo: str, ident) -> dict:
        """Encontra ou liga a conta (levanta sso.ErroSSO) e registra a criação e a ligação na auditoria."""
        u, ev = sso.resolver_conta(c, E().config, protocolo=protocolo, ident=ident)
        if ev["criada"]:
            auditoria.registrar(c, acao="usuario.criar", resultado="sucesso", detalhe={"papel": "usuario", "origem": protocolo},
                                **_ator_usuario(u["id"]))
        if ev["ligada"]:
            auditoria.registrar(c, acao="usuario.ligar_identidade", resultado="sucesso",
                                detalhe={"protocolo": protocolo, "senha_provisoria_descartada": ev["senha_provisoria_descartada"]},
                                **_ator_usuario(u["id"]))
        return u

    def _sessao_sso(c, protocolo: str, uid) -> Response:
        token = _abrir_sessao(c, uid, protocolo)
        auditoria.registrar(c, acao="sessao.entrar", resultado="sucesso", detalhe={"metodo": protocolo}, **_ator_usuario(uid))
        return _pagina_sso("ok", cookies=(token, seguranca.novo_token()))

    def _entrar_com_identidade(protocolo: str, ident) -> Response:
        """Liga ou encontra a conta e abre a sessão, numa transação; a página leva os cookies."""
        try:
            with E().banco.conexao() as c:
                u = _ligar_conta(c, protocolo, ident)
                return _sessao_sso(c, protocolo, u["id"])
        except sso.ErroSSO as erro:
            _auditar_sso("negado", protocolo, erro.codigo, erro.usuario_id)
            return _pagina_sso(erro.codigo)

    def _cookie_fluxo(resp: Response, navegador: str) -> None:
        resp.set_cookie(sso.COOKIE, navegador, max_age=int(sso.VALIDADE_FLUXO.total_seconds()), httponly=True,
                        secure=config.cookie_seguro, samesite="lax", path=sso.CAMINHO_COOKIE)

    @app.get("/api/v1/sso/provedores")
    def sso_provedores():
        return sso.provedores(E().config)

    @app.get("/api/v1/sso/oidc/entrar")
    def sso_oidc_entrar():
        e = E()
        if not sso.oidc_habilitado(e.config):
            raise ErroApi(404, "sso_desativado", "O login único não está ligado neste servidor.")
        estado_, nonce, verificador = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        desafio = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode()
        try:
            url = sso.cliente_oidc(e.config, e.cache_sso, e.transporte_sso).url_autorizacao(
                estado=estado_, nonce=nonce, desafio=desafio, redirect_uri=sso.redirect_uri(e.config), escopos=e.config.oidc_escopos)
        except ErroOIDC as erro:
            log.warning("login único: %s", erro)
            _auditar_sso("falha", "oidc", erro.codigo)
            return _pagina_sso("falha")
        with e.banco.conexao() as c:
            navegador = sso.novo_fluxo(c, e.chaveiro, "oidc", estado_, {"verificador": verificador, "nonce": nonce})
        resp = Response(status_code=302, headers={"Location": url})
        _cookie_fluxo(resp, navegador)
        return resp

    @app.get("/api/v1/sso/oidc/retorno")
    def sso_oidc_retorno(request: Request, code: str | None = Query(None, max_length=4096),
                         state: str | None = Query(None, max_length=300), error: str | None = Query(None, max_length=200)):
        """Retorno do provedor. O estado (uso único) e o cookie do navegador que começou o login precisam conferir."""
        e = E()
        if not sso.oidc_habilitado(e.config):
            return _pagina_sso("invalida")
        with e.banco.conexao() as c:
            fluxo = sso.consumir_fluxo(c, e.chaveiro, "oidc", state, request.cookies.get(sso.COOKIE))
        if fluxo is None:
            _auditar_sso("falha", "oidc", "estado_invalido")
            return _pagina_sso("invalida")
        if error or not code:
            _auditar_sso("negado", "oidc", "recusada_no_provedor")
            return _pagina_sso("recusada")
        try:
            ident = sso.cliente_oidc(e.config, e.cache_sso, e.transporte_sso).identidade(
                code, fluxo["verificador"], sso.redirect_uri(e.config), fluxo["nonce"])
        except ErroOIDC as erro:
            log.warning("login único: %s", erro)
            _auditar_sso("falha", "oidc", erro.codigo)
            return _pagina_sso("invalida" if erro.codigo == "id_token_invalido" else "falha")
        return _entrar_com_identidade("oidc", ident)

    @app.get("/api/v1/sso/saml/metadados")
    def sso_saml_metadados():
        """Metadados do AutosPDF para cadastrar no provedor (públicos: endereço de retorno e certificado, sem chave)."""
        cfg = E().config
        if not (cfg.saml_idp_entidade or cfg.saml_idp_url or cfg.saml_sp_cert):
            raise ErroApi(404, "sso_desativado", "O login único por SAML não está configurado neste servidor.")
        corpo = saml.metadados_sp(sp_entidade=sso.saml_sp_entidade(cfg), acs=sso.saml_acs(cfg),
                                  cert_pem=cfg.saml_sp_cert if cfg.saml_sp_chave and cfg.saml_sp_cert else None)
        return Response(corpo, media_type="application/samlmetadata+xml")

    @app.get("/api/v1/sso/saml/entrar")
    def sso_saml_entrar():
        e = E()
        if not sso.saml_habilitado(e.config):
            raise ErroApi(404, "sso_desativado", "O login único não está ligado neste servidor.")
        try:
            url, id_pedido = saml.pedido_login(idp_url=e.config.saml_idp_url, sp_entidade=sso.saml_sp_entidade(e.config),
                                               acs=sso.saml_acs(e.config), chave_pem=e.config.saml_sp_chave or None)
        except (ValueError, TypeError) as erro:
            log.error("login único SAML: chave do AutosPDF inválida (%s)", type(erro).__name__)
            _auditar_sso("falha", "saml", "chave_sp_invalida")
            return _pagina_sso("falha")
        with e.banco.conexao() as c:
            navegador = sso.novo_fluxo(c, e.chaveiro, "saml", id_pedido, {})
        resp = Response(status_code=302, headers={"Location": url})
        _cookie_fluxo(resp, navegador)
        return resp

    @app.post("/api/v1/sso/saml/acs")
    def sso_saml_acs(resposta: str | None = Form(None, alias="SAMLResponse", max_length=saml.MAX_RESPOSTA * 2)):
        """Resposta do provedor (POST de outro site, sem os cookies SameSite). Validada, vira um bilhete de 1 minuto
        que só o navegador que começou o login troca pela sessão, numa navegação do próprio site."""
        e = E()
        if not sso.saml_habilitado(e.config):
            return _pagina_sso("invalida")
        try:
            res = saml.validar_resposta(resposta, idp_entidade=e.config.saml_idp_entidade, idp_cert_pem=e.config.saml_idp_cert,
                                        sp_entidade=sso.saml_sp_entidade(e.config), acs=sso.saml_acs(e.config),
                                        atributo_id=e.config.saml_atributo_id, email_confiavel=e.config.saml_email_confiavel)
        except saml.ErroSAML as erro:
            log.warning("login único SAML: %s", erro)
            recusada = erro.codigo == "recusada_no_provedor"
            _auditar_sso("negado" if recusada else "falha", "saml", erro.codigo)
            return _pagina_sso("recusada" if recusada else erro.codigo if erro.codigo in MENSAGENS_SSO else "invalida")
        try:
            with e.banco.conexao() as c:
                fluxo = sso.retirar_fluxo(c, "saml", res.id_pedido)
                if fluxo is None or not sso.registrar_assercao(c, e.config.saml_idp_entidade, res.id_assercao, res.expira):
                    raise sso.ErroSSO("pedido_desconhecido", "resposta a um pedido desconhecido, vencido ou já usado")
                u = _ligar_conta(c, "saml", res.identidade)
                bilhete = sso.novo_bilhete(c, "saml", u["id"], fluxo["navegador_hash"])
        except sso.ErroSSO as erro:
            if erro.codigo == "pedido_desconhecido":
                _auditar_sso("falha", "saml", erro.codigo)
                return _pagina_sso("invalida")
            _auditar_sso("negado", "saml", erro.codigo, erro.usuario_id)
            return _pagina_sso(erro.codigo)
        return _pagina_sso("ok", destino=f"/api/v1/sso/saml/concluir?bilhete={quote(bilhete)}")

    @app.get("/api/v1/sso/saml/concluir")
    def sso_saml_concluir(request: Request, bilhete: str | None = Query(None, max_length=300)):
        e = E()
        with e.banco.conexao() as c:
            lin = sso.consumir_bilhete(c, bilhete, request.cookies.get(sso.COOKIE))
            if lin is None:
                ok = None
            else:
                u = c.execute("SELECT id, ativo FROM usuarios WHERE id = %s", (lin["usuario_id"],)).fetchone()
                ok = _sessao_sso(c, "saml", u["id"]) if u and u["ativo"] else False
        if ok is None:
            _auditar_sso("falha", "saml", "bilhete_invalido")
            return _pagina_sso("invalida")
        if ok is False:
            _auditar_sso("negado", "saml", "conta_inativa", lin["usuario_id"])
            return _pagina_sso("conta_inativa")
        return ok

    @app.get("/api/v1/eu")
    def eu(p: Principal = Depends(principal)):
        with E().banco.conexao() as c:
            u = c.execute("""SELECT u.id, u.email, u.nome, u.papel, u.preferencias, u.deve_trocar_senha,
                                    o.id AS org_id, o.nome AS org_nome, o.principal AS org_principal
                               FROM usuarios u JOIN organizacoes o ON o.id = u.organizacao_id WHERE u.id = %s""",
                          (p.usuario_id,)).fetchone()
            eqs = c.execute("""SELECT e.id, e.nome, m.papel FROM membros_equipe m JOIN equipes e ON e.id = m.equipe_id
                               WHERE m.usuario_id = %s ORDER BY e.nome""", (p.usuario_id,)).fetchall()
        return {"id": str(u["id"]), "email": u["email"], "nome": u["nome"], "papel": u["papel"], "preferencias": u["preferencias"],
                "equipes": [{"id": str(x["id"]), "nome": x["nome"], "papel": x["papel"]} for x in eqs],
                "credencial": p.tipo, "escopos": sorted(p.escopos), "versao": __version__,
                "deve_trocar_senha": u["deve_trocar_senha"], "recursos": {"pagina_web": E().coletor is not None},
                "envio": {"max_pedido_bytes": config.max_upload_bytes, "max_arquivo_bytes": config.max_arquivo_bytes},
                "organizacao": {"id": str(u["org_id"]), "nome": u["org_nome"], "principal": u["org_principal"]}}

    @app.patch("/api/v1/eu/preferencias")
    def preferencias(dados: dict[str, Any], p: Principal = Depends(so_sessao)):
        permitidas = {"tema", "visualizacao", "ordenacao"}
        limpas = {k: v for k, v in dados.items() if k in permitidas and isinstance(v, (str, int, bool)) and len(str(v)) <= 50}
        if "favoritas" in dados:
            limpas["favoritas"] = _favoritas(dados["favoritas"])
        with E().banco.conexao() as c:
            c.execute("UPDATE usuarios SET preferencias = preferencias || %s::jsonb, atualizado_em = now() WHERE id = %s",
                      (json.dumps(limpas), p.usuario_id))
        return {"preferencias": limpas}

    @app.post("/api/v1/eu/senha")
    def trocar_senha(dados: TrocaSenha, request: Request, p: Principal = Depends(so_sessao)):
        u = E().banco.um("SELECT senha_hash FROM usuarios WHERE id = %s", (p.usuario_id,))
        vaga = f"conta:{p.usuario_id}"
        certa = _com_vaga(vaga, lambda: seguranca.conferir_senha(u["senha_hash"], dados.atual))
        with E().banco.conexao() as c:
            contas.travar(c, p.usuario_id)
            bloqueada = contas.senha_bloqueada(c, p.usuario_id, contas.ORIGEM_TROCA)   # vale mesmo com a senha certa
            certa = certa and not bloqueada
            if not certa:
                _audit(c, p, "conta.trocar_senha", "usuario", p.usuario_id, "negado" if bloqueada else "falha")
                if not bloqueada:
                    contas.registrar_falha(c, p.usuario_id, contas.ORIGEM_TROCA)
            else:
                contas.esquecer_falhas(c, p.usuario_id, contas.ORIGEM_TROCA)
        if bloqueada:
            raise ErroApi(429, "muitas_tentativas", "Muitas tentativas com a senha atual errada. Aguarde alguns minutos e tente de novo.")
        if not certa:
            raise ErroApi(400, "senha_incorreta", "A senha atual não confere.")
        if dados.nova == dados.atual:
            raise ErroApi(422, "senha_repetida", "A nova senha precisa ser diferente da atual.")
        try:
            h = _com_vaga(vaga, lambda: seguranca.hash_senha(dados.nova))
        except ValueError as ex:
            raise ErroApi(422, "senha_fraca", str(ex).capitalize() + ".") from None
        with E().banco.conexao() as c:
            # Enquanto a senha nova era calculada, a administração pode ter redefinido a senha, ou o login único pode ter
            # descartado a provisória. Só grava se a sessão e a senha conferida acima ainda valem.
            contas.travar(c, p.usuario_id)
            agora = c.execute("""SELECT u.senha_hash FROM usuarios u JOIN sessoes s ON s.usuario_id = u.id
                                  WHERE u.id = %s AND u.ativo AND s.token_hash = %s AND s.revogada_em IS NULL AND s.expira_em > now()""",
                              (p.usuario_id, seguranca.hash_token(request.cookies.get(COOKIE_SESSAO, "")))).fetchone()
            if agora is None:
                raise ErroApi(401, "nao_autenticado", "Sua sessão foi encerrada enquanto a senha era trocada. A senha não mudou por aqui. Entre de novo.")
            if agora["senha_hash"] != u["senha_hash"]:
                raise ErroApi(409, "senha_mudou", "A senha desta conta mudou enquanto este pedido era feito. Entre de novo com a senha atual.")
            c.execute("UPDATE usuarios SET senha_hash = %s, deve_trocar_senha = false, atualizado_em = now() WHERE id = %s",
                      (h, p.usuario_id))
            encerradas = contas.encerrar_sessoes(c, p.usuario_id, exceto_token=request.cookies.get(COOKIE_SESSAO))
            revogadas = contas.revogar_chaves(c, p.usuario_id) if dados.revogar_chaves else 0
            ativas = contas.chaves_ativas(c, p.usuario_id)
            _audit(c, p, "conta.trocar_senha", "usuario", p.usuario_id,
                   detalhe={"sessoes_encerradas": encerradas, "chaves_revogadas": revogadas})
        return {"ok": True, "sessoes_encerradas": encerradas, "chaves_revogadas": revogadas, "chaves_ativas": ativas}

    @app.get("/api/v1/diretorio")
    def diretorio(p: Principal = Depends(principal)):
        with E().banco.conexao() as c:
            us = c.execute("SELECT id, nome FROM usuarios WHERE ativo AND id <> %s AND organizacao_id = %s ORDER BY nome",
                           (p.usuario_id, p.organizacao_id)).fetchall()
            eqs = c.execute("SELECT id, nome FROM equipes WHERE organizacao_id = %s ORDER BY nome", (p.organizacao_id,)).fetchall()
        return {"usuarios": [{"id": str(x["id"]), "nome": x["nome"]} for x in us],
                "equipes": [{"id": str(x["id"]), "nome": x["nome"]} for x in eqs]}

    # ------------------------------------------------------------------ arquivos
    def _ler_envio(arquivo: UploadFile, p: Principal | None = None) -> bytes:
        try:
            dados = arquivo.file.read(config.max_upload_bytes + 1)
        finally:
            arquivo.file.close()
        pdf_util.validar_pdf(dados, config.max_upload_bytes)
        _politica_conteudo(p, dados)
        return dados

    # ------------------------------------------------------------------ políticas obrigatórias (AUT-03, ADR 55)
    def _politicas() -> dict:
        with E().banco.conexao() as c:
            return politicas.ler(c)

    def _politica_conteudo(p: Principal | None, dados) -> None:
        """Regras de conteúdo da entrada, antes de gravar qualquer coisa (PDF vindo de fora da plataforma)."""
        try:
            politicas.conferir_entrada(_politicas(), dados)
        except politicas.ViolacaoPolitica as ex:
            _audit_isolado(p, "politica.entrada", None, None, "negado", {"politica": ex.politica})
            raise ErroApi(422, "politica_entrada", ex.mensagem, {"politica": ex.politica}) from None

    def _politica_pos_entrada(c, p: Principal, v: dict) -> None:
        chegada.politica(c, E().config, E().chaveiro, p, v)

    def _politica_saida(c, p: Principal | None, v: dict, acao: str, objeto_tipo: str, objeto_id) -> dict:
        """Antes de uma saída externa: com a política ligada, só sai versão verificada "sem indícios"."""
        pol = politicas.ler(c)
        if pol["saida_exigir_verificacao"]:
            ver = servicos.verificacao_vigente(c, v)
            estado_ver = ver["estado"] if ver else "nao_verificada"
            if estado_ver != "sem_indicios":
                _audit_isolado(p, acao, objeto_tipo, objeto_id, "negado", {"politica": "saida_exigir_verificacao", "verificacao": estado_ver})
                raise ErroApi(409, "verificacao_exigida",
                              "A política do escritório só deixa sair a versão verificada “sem indícios” de falha de tarja. "
                              f"Situação atual: {_rotulo_verificacao(estado_ver)}.", {"verificacao": estado_ver})
        return pol

    def _marca_saida(pol: dict, dados: bytes, assinado: bool) -> tuple[bytes, str | None]:
        """Marca d'água na cópia que sai. PDF assinado sai sem marca (a marca invalidaria a assinatura)."""
        if not pol["saida_marca_dagua"]:
            return dados, None
        if assinado:
            return dados, "nao_aplicada_assinado"
        r = E().stirling.chamar("/api/v1/security/add-watermark", [("entrada.pdf", dados)],
                                [("watermarkType", "text"), ("watermarkText", politicas.texto_marca(pol)), ("alphabet", "roman"),
                                 ("customColor", "#808080"), ("opacity", "0.3"), ("rotation", "45"), ("fontSize", "30"),
                                 ("convertPDFToImage", "false")], timeout_s=120)
        pdf_util.validar_pdf(r.conteudo, config.max_resultado_bytes)
        return r.conteudo, "aplicada"

    @app.get("/api/v1/politicas")
    def ver_politicas(p: Principal = Depends(principal)):
        """Todas as pessoas podem ler as políticas em vigor (para entender uma recusa); só a administração altera."""
        with E().banco.conexao() as c:
            pol = politicas.ler(c)
        return politicas.publico(pol) | {"verificacao_disponivel": _disponivel("verificar_tarjas", "pdfcraft")}

    @app.put("/api/v1/politicas")
    def alterar_politicas(dados: AlteraPoliticas, p: Principal = Depends(admin_instalacao)):
        if p.canal == "mcp":
            raise SemPermissao("politica.alterar", "Alterar políticas exige ação da administração na interface ou na API.")
        with E().banco.conexao() as c:
            try:
                antes, depois = politicas.gravar(c, dados.model_dump(exclude_none=True), p.usuario_id)
            except ValueError as ex:
                raise ErroApi(422, "politica_invalida", str(ex)) from None
            mudou = [k for k in depois if antes[k] != depois[k]]
            if mudou:  # campos planos: a auditoria não guarda estruturas aninhadas
                _audit(c, p, "politica.alterar", None, None,
                       detalhe={"alteradas": mudou, **{k: depois[k] for k in mudou}, **{f"{k}_antes": antes[k] for k in mudou}})
        return politicas.publico(depois) | {"verificacao_disponivel": _disponivel("verificar_tarjas", "pdfcraft")}

    _versao_publica, _verificacao_publica = servicos.versao_publica, servicos.verificacao_publica

    def _pagina_de_arquivos(p: Principal, **filtros) -> dict:
        p.exigir_escopo("arquivos:ler", "documento.listar")
        with E().banco.conexao() as c:
            docs, total, proximo = servicos.listar_documentos(c, p, **filtros)
            itens = []
            for d in docs:
                v = servicos.versao_atual(c, d["id"])
                itens.append({"id": str(d["id"]), "nome": d["nome"], "pasta": d["pasta"], "dono": d["dono_nome"], "dono_id": str(d["dono_id"]),
                              "sou_dono": d["sou_dono"], "meu_papel": d["meu_papel"], "criado_em": d["criado_em"].isoformat(),
                              "versao_atual": _versao_publica(c, v) if v else None})
        return {"arquivos": itens, "total": total, "proximo": proximo}

    @app.get("/api/v1/arquivos")
    def listar(escopo: str = "todos", cursor: str | None = Query(None, max_length=200),
               limite: int = Query(servicos.MAX_PAGINA, ge=1, le=servicos.MAX_PAGINA), p: Principal = Depends(principal)):
        """Arquivos que a conta pode ler, do mais novo para o mais antigo. `total` conta todos; se `proximo` não for nulo, há
        mais: repita com `cursor` igual a ele. Para procurar por nome ou pasta, use `POST /api/v1/arquivos/listar`."""
        return _pagina_de_arquivos(p, escopo=escopo, cursor=cursor, limite=limite)

    @app.post("/api/v1/arquivos/listar")
    def procurar(dados: PedidoListagem, p: Principal = Depends(principal)):
        """A mesma lista, com filtros por nome, pasta, dono, documentos ou versões e escolha da ordem. É `POST` porque nomes são sigilosos
        e não vão em URLs."""
        return _pagina_de_arquivos(p, **dados.model_dump())

    @app.get("/api/v1/arquivos/resumo")
    def resumo_arquivos(p: Principal = Depends(principal)):
        """Quantos arquivos há no total, em cada pasta da conta e de cada pessoa que compartilhou."""
        p.exigir_escopo("arquivos:ler", "documento.listar")
        with E().banco.conexao() as c:
            return servicos.resumo_documentos(c, p)

    # O nome da pasta vai no corpo do pedido, nunca no endereço, e não entra na auditoria: costuma ser o nome de um cliente.
    @app.post("/api/v1/pastas", status_code=201)
    def criar_pasta(dados: PedidoPasta, p: Principal = Depends(principal)):
        """Cria uma pasta em Meus arquivos, mesmo sem arquivo. Pedir uma que já existe não é erro."""
        p.exigir_escopo("arquivos:escrever", "pasta.criar")
        with E().banco.conexao() as c:
            pasta = servicos.criar_pasta(c, p.usuario_id, dados.caminho)
            _audit(c, p, "pasta.criar", "pasta", None)
        return {"pasta": pasta}

    @app.post("/api/v1/pastas/renomear")
    def renomear_pasta(dados: PedidoRenomearPasta, p: Principal = Depends(principal)):
        """Troca o nome de uma pasta. O que está dentro e a automação que a monitora vão junto."""
        p.exigir_escopo("arquivos:escrever", "pasta.renomear")
        with E().banco.conexao() as c:
            pasta = servicos.renomear_pasta(c, p.usuario_id, dados.caminho, dados.nome)
            _audit(c, p, "pasta.renomear", "pasta", None)
        return {"pasta": pasta}

    @app.post("/api/v1/pastas/excluir")
    def excluir_pasta(dados: PedidoPasta, p: Principal = Depends(principal)):
        """Exclui uma pasta vazia, que nenhuma automação monitore."""
        p.exigir_escopo("arquivos:escrever", "pasta.excluir")
        with E().banco.conexao() as c:
            servicos.excluir_pasta(c, p.usuario_id, dados.caminho)
            _audit(c, p, "pasta.excluir", "pasta", None)
        return {"excluida": True}

    @app.post("/api/v1/arquivos", status_code=201)
    def enviar(arquivo: UploadFile = File(...), pasta: str = Form("/"), p: Principal = Depends(principal)):
        p.exigir_escopo("arquivos:escrever", "documento.enviar")
        dados = _ler_envio(arquivo, p)
        e = E()
        with e.banco.conexao() as c:
            d, v = servicos.criar_documento(c, e.arm, dono_id=p.usuario_id, nome=arquivo.filename or "documento.pdf", pasta=pasta, dados=dados)
            _audit(c, p, "documento.enviar", "documento", d["id"], detalhe={"versao": str(v["id"]), "tamanho": v["tamanho"], "sha256": v["sha256"]})
            corpo = {"id": str(d["id"]), "nome": d["nome"], "pasta": d["pasta"], "versao_atual": _versao_publica(c, v)}
            corpo["automacao"] = _disparar_pasta(c, p, d, v)
            return corpo

    # ------------------------------------------------------------------ arquivos grandes, em partes (ADR 79)
    @app.post("/api/v1/envios", status_code=201)
    def abrir_envio(dados: NovoEnvio, p: Principal = Depends(principal)):
        """Começa o envio de um arquivo maior que o limite de um pedido. Mande as `partes` (de `parte_bytes`; a última é o que sobra), em
        qualquer ordem, e conclua. Com `documento_id`, o arquivo entra como nova versão dele. Com `tipo` "office" ou "imagens", ele é
        convertido em PDF depois de concluído; as imagens vão uma atrás da outra, com o tamanho de cada uma em `arquivos`."""
        p.exigir_escopo("arquivos:escrever", "documento.enviar")
        documento = None
        if dados.documento_id:
            if dados.tipo != "pdf":
                raise ErroApi(422, "entradas_invalidas", "Só um PDF entra como nova versão. Converta primeiro, como documento novo.")
            with E().banco.conexao() as c:
                documento = documento_para_editar(c, p, dados.documento_id, "documento.nova_versao")["id"]
        reg = _abrir_em_partes(p, dados, servicos.pasta_segura(dados.pasta), documento_id=documento,
                               opcoes={"ajuste": dados.ajuste, "cores": dados.cores, "deitar": dados.deitar})
        with E().banco.conexao() as c:
            return envios.publico(c, reg)

    def _abrir_em_partes(p: Principal, dados: NovoEnvio | NovoEnvioDoCelular, pasta: str, *, opcoes: dict, **resto) -> dict:
        """O que a conversão não aceitaria é recusado aqui, antes de a pessoa mandar centenas de MB."""
        e, nome = E(), servicos.nome_seguro(dados.nome)
        if dados.tipo == "office":
            nome = servicos.nome_seguro_arquivo(dados.nome)   # o formato está na extensão
            try:
                if office.extensao(nome) in office.TEXTO and dados.tamanho > config.max_upload_bytes:
                    raise ErroApi(413, "arquivo_grande", f"Arquivos .txt e .csv vão num pedido só, de até {config.max_upload_mb} MB.")
            except office.OfficeInvalido as ex:
                raise ErroApi(422, "formato_invalido", str(ex)) from None
        elif dados.tipo == "imagens":
            tamanhos = [a.tamanho for a in dados.arquivos]
            if sum(tamanhos) != dados.tamanho:
                raise ErroApi(422, "entradas_invalidas", "Informe em “arquivos” o tamanho de cada imagem, na ordem em que elas vão.")
            opcoes = {**opcoes, "tamanhos": tamanhos}
        if dados.tipo != "pdf":
            op = catalogo.OPERACOES[conversoes.OPERACOES[dados.tipo]]
            trabalhos.conferir_tamanho(e.config, op, dados.tamanho)
        return envios.abrir(e.banco, e.arm, config, usuario_id=p.usuario_id, organizacao_id=p.organizacao_id, nome=nome, pasta=pasta,
                            tamanho=dados.tamanho, tipo=dados.tipo, opcoes=opcoes if dados.tipo == "imagens" else {}, **resto)

    def _ver_em_partes(p: Principal, envio_id: str, celular_id: uuid.UUID | None = None) -> dict:
        e = E()
        envios.acertar(e.banco, e.arm, p.usuario_id)
        with e.banco.conexao() as c:
            return (envios.publico_celular if celular_id else envios.publico)(c, envios.obter(c, p.usuario_id, envio_id, celular_id=celular_id))

    def _receber_parte(p: Principal, envio_id: str, numero: int, parte: UploadFile, sha256: str, celular_id: uuid.UUID | None = None) -> dict:
        try:
            dados = parte.file.read(config.max_upload_bytes + 1)
        finally:
            parte.file.close()
        return envios.receber(E().banco, E().arm, usuario_id=p.usuario_id, organizacao_id=p.organizacao_id, envio_id=envio_id, numero=numero,
                              dados=dados, sha256=sha256, celular_id=celular_id)

    def _concluir_em_partes(p: Principal, envio_id: str, sha256: str | None, aceite: str = "", celular_id: uuid.UUID | None = None) -> JSONResponse:
        """O PDF é montado aqui; Office e imagens vão para a fila, que tem a memória para converter (ADR 83)."""
        e, sha256 = E(), (sha256 or "").lower()
        envios.acertar(e.banco, e.arm, p.usuario_id)
        with e.banco.conexao() as c:
            reg = envios.comecar_montagem(c, p.usuario_id, envio_id, celular_id=celular_id)
            if reg is not None and reg["tipo"] != "pdf":
                t, _ = trabalhos.pedir(c, e.config, e.chaveiro, p, catalogo.OPERACOES[conversoes.OPERACOES[reg["tipo"]]],
                                       {"envio": str(reg["id"]), "tamanho": reg["tamanho"], "sha256": sha256, "aceite": aceite}, [])
                envios.entregar_a_fila(c, reg["id"], t["id"])
        if reg is not None and reg["tipo"] == "pdf":
            try:
                e.montador.submit(_montar_envio, p, envio_id, sha256).result(timeout=envios.ESPERA_S)
            except FimDaEspera:
                pass
        corpo = _ver_em_partes(p, envio_id, celular_id)
        return JSONResponse(corpo, status_code=202 if corpo["estado"] == "montando" else 200)

    def _desistir_em_partes(p: Principal, envio_id: str, celular_id: uuid.UUID | None = None) -> dict:
        e = E()
        with e.banco.conexao() as c:
            trabalhos.cancelar(c, p, envios.obter(c, p.usuario_id, envio_id, celular_id=celular_id)["trabalho_id"])
        envios.desistir(e.banco, e.arm, p.usuario_id, envio_id, celular_id=celular_id)
        return {"ok": True}

    @app.get("/api/v1/envios/{envio_id}")
    def ver_envio(envio_id: str, p: Principal = Depends(principal)):
        p.exigir_escopo("arquivos:escrever", "documento.enviar")
        return _ver_em_partes(p, envio_id)

    @app.post("/api/v1/envios/{envio_id}/partes/{numero}")
    def receber_parte(envio_id: str, numero: int, parte: UploadFile = File(...), sha256: str = Form(..., max_length=64),
                      p: Principal = Depends(principal)):
        """Guarda uma parte. `sha256` é o da parte; se não conferir, ela é recusada e basta mandá-la de novo."""
        p.exigir_escopo("arquivos:escrever", "documento.enviar")
        return _receber_parte(p, envio_id, numero, parte, sha256)

    @app.post("/api/v1/envios/{envio_id}/concluir")
    def concluir_envio(envio_id: str, dados: ConclusaoEnvio, p: Principal = Depends(principal)):
        """Junta as partes e grava o arquivo. Responde 202 com `estado` "montando" se ainda não terminou: consulte o envio até ele
        mudar. `sha256`, opcional, é o do arquivo inteiro. Se o documento do Office tiver macro, o envio volta a "recebendo" com o
        risco em `erro.risco`: conclua de novo com `aceite_riscos`, sem mandar as partes outra vez."""
        p.exigir_escopo("arquivos:escrever", "documento.enviar")
        return _concluir_em_partes(p, envio_id, dados.sha256, dados.aceite_riscos)

    @app.delete("/api/v1/envios/{envio_id}")
    def desistir_envio(envio_id: str, p: Principal = Depends(principal)):
        p.exigir_escopo("arquivos:escrever", "documento.enviar")
        return _desistir_em_partes(p, envio_id)

    def _como_esta_agora(c, p: Principal) -> Principal:
        """Quem pediu, com o acesso que tem agora: um trabalho longo pode começar com a conta ativa e terminar sem ela (ADR 81). Vale a
        regra da fila de operações: conta e chave ativas; sair da conta não cancela o que foi pedido."""
        agora = principal_do_usuario(c, p.usuario_id, p.canal, escopos=list(p.escopos), chave_id=p.chave_id)
        return dataclasses.replace(p, papel=agora.papel, escopos=agora.escopos)

    @contextmanager
    def _gravando(c, p: Principal, blocos, tamanho: int, sha256: str = ""):
        """Grava um PDF que chega em blocos e confere o que ficou gravado, sem ter o arquivo inteiro na memória. Se algo falhar até o
        fim do bloco `with`, a transação volta atrás e o objeto, que ficaria sem dono, sai."""
        e, exame, novo = E(), pdf_util.Exame(), None
        try:
            with closing(blocos):   # uma recusa no meio não deixa a origem aberta
                novo = e.arm.gravar_blocos(c, exame.passar(blocos), tamanho, p.organizacao_id)
            if sha256 and novo.sha256 != sha256:
                raise envios.ErroEnvio(422, "arquivo_corrompido", "O arquivo montado é diferente do que saiu do seu computador. Envie de novo.")
            with e.arm.direto(e.arm.registro(c, novo.id)) as arquivo:
                gravado = servicos.Gravado(novo, pdf_util.contar_paginas(arquivo), exame.assinado)
                _politica_conteudo(p, arquivo)
            yield gravado
        except BaseException:
            if novo is not None:
                e.arm.remover_arquivo(novo.id, novo.prefixo, novo.destino)
            raise

    def _montar_envio(p: Principal, envio_id: str, sha256: str) -> None:
        """Fora do pedido, porque juntar, cifrar e conferir centenas de MB pode passar do prazo de um proxy."""
        e = E()
        with e.banco.conexao() as c:
            reg = envios.obter(c, p.usuario_id, envio_id)

        def reconferir(c, travar: bool = False) -> tuple[Principal, dict | None, dict | None]:
            """Quem pediu, o documento que recebe a versão e a sessão do celular, como estão agora: a montagem espera a vez e demora."""
            quem = _como_esta_agora(c, p)
            return (quem, documento_para_editar(c, quem, str(reg["documento_id"]), "documento.nova_versao") if reg["documento_id"] else None,
                    celular.ainda_aberta(c, reg, travar=travar))

        try:
            with e.banco.conexao() as c:
                reconferir(c)
                partes, sobras = envios.tomar_partes(c, e.arm, reg["id"])
                with _gravando(c, p, envios.blocos(e.arm, partes), reg["tamanho"], sha256) as gravado:
                    p, d, sessao = reconferir(c, travar=True)
                    if d is None:
                        d, v = servicos.criar_documento(c, e.arm, dono_id=p.usuario_id, nome=reg["nome"], pasta=reg["pasta"], dados=gravado)
                    else:
                        v = servicos.nova_versao(c, e.arm, documento_id=d["id"], dados=gravado, criado_por=p.usuario_id)
                    if sessao is not None:
                        celular.registrar(c, p, sessao, v, v["tamanho"], 0)
                    else:
                        _audit(c, p, "documento.enviar" if reg["documento_id"] is None else "documento.nova_versao", "documento", d["id"],
                               detalhe={"versao": str(v["id"]), "tamanho": v["tamanho"], "sha256": v["sha256"], "partes": len(partes)})
                    corpo = {"id": str(d["id"]), "nome": d["nome"], "pasta": d["pasta"], "versao_atual": _versao_publica(c, v)}
                    if reg["documento_id"] is None:
                        corpo["automacao"] = _disparar_pasta(c, p, d, v)
                    else:
                        _politica_pos_entrada(c, p, v)
                    envios.terminar(c, reg["id"], json.dumps(corpo))
            for oid, prefixo, destino in sobras:
                e.arm.remover_arquivo(oid, prefixo, destino)
        except (envios.ErroEnvio, ErroApi, pdf_util.ArquivoInvalido, SemPermissao) as ex:
            envios.falhar(e.banco, e.arm, reg["id"], getattr(ex, "codigo", "sem_permissao"), ex.mensagem, definitiva=True)
        except NaoEncontrado as ex:
            codigo, mensagem = (("acesso_revogado", envios.ACESSO_REVOGADO)
                                if ex.motivo in ("conta_inativa", "chave_revogada") else
                                ("nao_encontrado", "O documento que receberia a nova versão não está mais disponível."))
            envios.falhar(e.banco, e.arm, reg["id"], codigo, mensagem, definitiva=True)
        except CotaExcedida:
            envios.falhar(e.banco, e.arm, reg["id"], "cota_excedida", "A organização chegou ao limite de armazenamento. Exclua arquivos ou peça "
                          "mais espaço à administração da instalação.", definitiva=True)
        except Exception:
            log.exception("falha ao montar o envio %s", reg["id"])
            envios.falhar(e.banco, e.arm, reg["id"], "falha_interna", "Não foi possível gravar o arquivo agora. As partes já enviadas foram "
                          "guardadas: tente de novo em instantes.", definitiva=False)

    def _disparar_pasta(c, p: Principal, d: dict, v: dict) -> dict | None:
        return chegada.disparar_pasta(c, E().config, E().chaveiro, p, d, v)

    @app.post("/api/v1/arquivos/de-imagens", status_code=201)
    def enviar_imagens(arquivos: list[UploadFile] = File(...), nome: str = Form("Imagens.pdf"), pasta: str = Form("/"),
                       ajuste: str = Form("maintainAspectRatio"), cores: str = Form("color"), deitar: bool = Form(True),
                       p: Principal = Depends(principal)):
        """Imagens (PNG, JPEG ou TIFF, também o de várias páginas: fotos, digitalizações) → um PDF novo em Meus arquivos (PDF-19).
        Tipo e dimensões conferidos pelo cabeçalho antes do núcleo (que decodifica tudo em memória); nomes originais não vão ao
        núcleo. `deitar`: a página A4 vira de lado para a imagem larga."""
        p.exigir_escopo("arquivos:escrever", "documento.enviar")
        if not 1 <= len(arquivos) <= conversoes.MAX_IMAGENS:
            raise ErroApi(422, "entradas_invalidas", f"Envie de 1 a {conversoes.MAX_IMAGENS} imagens.")
        if ajuste not in conversoes.AJUSTES or cores not in conversoes.CORES:
            raise ErroApi(422, "parametro_invalido", "Ajuste ou cores inválidos.")
        e = E()
        partes, total = [], 0
        for arq in arquivos:
            partes.append(arq.file.read(config.max_upload_bytes + 1))
            total += len(partes[-1])
            if total > config.max_upload_bytes:
                raise ErroApi(413, "arquivo_grande", f"As imagens somadas excedem {config.max_upload_mb} MB.")
        r = conversoes.imagens_em_pdf(e.stirling, partes, ajuste=ajuste, cores=cores, deitar=deitar)
        pdf_util.validar_pdf(r.pdf, config.max_resultado_bytes)
        nome_pdf = servicos.nome_seguro(nome if nome.lower().endswith(".pdf") else nome + ".pdf")
        with e.banco.conexao() as c:
            d, v = servicos.criar_documento(c, e.arm, dono_id=p.usuario_id, nome=nome_pdf, pasta=pasta, dados=r.pdf)
            _audit(c, p, "documento.converter_imagens", "documento", d["id"], detalhe={"imagens": len(partes), "versao": str(v["id"])})
            corpo = {"id": str(d["id"]), "nome": d["nome"], "pasta": d["pasta"], "versao_atual": _versao_publica(c, v)}
            corpo["automacao"] = _disparar_pasta(c, p, d, v)
            return corpo

    @app.post("/api/v1/arquivos/de-office", status_code=201)
    def enviar_office(arquivo: UploadFile = File(...), pasta: str = Form("/"), aceite_riscos: str = Form("", max_length=40),
                      p: Principal = Depends(principal)):
        """Word, Excel, PowerPoint (também os de 97-2003), OpenDocument, RTF, texto ou CSV → um PDF novo em Meus arquivos
        (PDF-19). O documento de origem não é guardado; o nome original não vai ao núcleo. Arquivo com macro só com o aceite
        de riscos da própria pessoa (ADR 67); a macro nunca é executada."""
        return _converter_envio(arquivo, pasta, p, lambda nome, dados: conversoes.office_em_pdf(
            E().stirling, E().config, nome, dados, aceite=aceite_riscos, canal=p.canal), "documento.converter_office")

    @app.post("/api/v1/arquivos/de-documento", status_code=201)
    def enviar_documento(arquivo: UploadFile = File(...), pasta: str = Form("/"), tamanho_conteudo: int = Form(100, ge=10, le=300),
                         anexos_do_email: Literal[*entradas.ANEXOS_DE_EMAIL] = Form("listar", alias="anexos"), p: Principal = Depends(principal)):
        """Página HTML, Markdown, e-mail (EML ou MSG do Outlook), SVG, EPUB ou CBZ → um PDF novo em Meus arquivos (PDF-25). Scripts
        não rodam e nada é buscado fora do arquivo; o que ficou de fora vem em `avisos`. `tamanho_conteudo` (10 a 300%) vale para
        HTML. `anexos` vale para e-mail: "listar" no fim, "guardar" dentro do PDF ou "salvar" cada PDF anexado como documento."""
        def recusa(dados: bytes) -> str | None:   # PDF anexado passa pela regra de entrada; o que vira documento, por tudo de um envio
            try:
                if anexos_do_email == "salvar":
                    pdf_util.validar_pdf(dados, config.max_upload_bytes)
                _politica_conteudo(p, dados)
            except (pdf_util.ArquivoInvalido, ErroApi) as ex:
                return ex.mensagem
            return None

        def converter(nome: str, dados: bytes):
            doc = entradas.preparar(nome, dados, tamanho_conteudo=tamanho_conteudo, anexos=anexos_do_email, recusa=recusa)
            pdf = entradas.converter(E().stirling, doc)
            if anexos_do_email == "guardar" and doc.anexos:
                pdf, _ = anexos.adicionar(E().stirling, pdf, [{"nome": n, "conteudo": base64.b64encode(d).decode("ascii")} for n, d in doc.anexos])
            return conversoes.Convertido(pdf, doc.formato, doc.avisos, ao_lado=doc.anexos if anexos_do_email == "salvar" else ())

        return _converter_envio(arquivo, pasta, p, converter, "documento.converter")

    def _converter_envio(arquivo: UploadFile, pasta: str, p: Principal, converter, acao: str) -> dict:
        """`converter(nome, dados)` devolve um conversoes.Convertido. O arquivo de origem não é guardado."""
        p.exigir_escopo("arquivos:escrever", "documento.enviar")
        dados = arquivo.file.read(config.max_upload_bytes + 1)
        if len(dados) > config.max_upload_bytes:
            raise ErroApi(413, "arquivo_grande", f"O arquivo excede {config.max_upload_mb} MB.")
        nome = arquivo.filename or ""
        return _guardar_convertido(p, nome.rpartition(".")[0], pasta, lambda: converter(nome, dados), acao, {})

    @app.post("/api/v1/arquivos/de-pagina", status_code=201)
    def enviar_pagina(dados: PaginaWeb, p: Principal = Depends(principal)):
        """Página pública da web → um PDF novo em Meus arquivos (PDF-36, ADR 70). Quem abre o endereço é o coletor, um serviço
        à parte; scripts não rodam. A trilha guarda só o nome do site, nunca o endereço completo nem o título."""
        p.exigir_escopo("arquivos:escrever", "documento.enviar")
        if E().coletor is None:
            raise ErroApi(404, "pagina_web_desligada", "A conversão de páginas da web está desligada nesta instalação.")
        url = dados.url.strip()
        if not re.match(r"[a-z][a-z0-9+.-]*:", url, re.I):   # digitado sem o começo, como num navegador
            url = "https://" + url
        try:
            pagina = E().coletor.coletar(url)
        except coletor.ColetaRecusada as ex:
            raise ErroApi(503 if ex.codigo == "coletor_indisponivel" else 422, ex.codigo, ex.mensagem) from None

        def converter():
            doc = entradas._html(pagina.html)
            return conversoes.Convertido(entradas.converter(E().stirling, doc), "pagina_web", (*pagina.avisos, *doc.avisos))

        nome = re.sub(r"\s*[/\\]+\s*", " - ", pagina.titulo)
        return _guardar_convertido(p, nome, dados.pasta, converter, "documento.converter_pagina", {"host": urlsplit(pagina.url).hostname or ""})

    def _guardar_convertido(p: Principal, nome: str, pasta: str, converter, acao: str, detalhe: dict) -> dict:
        e = E()
        try:
            feito = converter()
        except office.OfficeInvalido as ex:   # EPUB e CBZ passam pela mesma conferência de pacote
            raise ErroApi(422, "formato_invalido", str(ex)) from None
        except ErroNucleo as ex:
            if ex.codigo not in ("pdf_invalido", "falha_nucleo"):
                raise
            raise conversoes.documento_ilegivel() from None
        pdf_util.validar_pdf(feito.pdf, config.max_resultado_bytes)
        with e.banco.conexao() as c:
            gravados = []

            def guardar(nome_doc: str, dados_doc: bytes) -> tuple[dict, dict]:
                d, v = servicos.criar_documento(c, e.arm, dono_id=p.usuario_id, nome=nome_doc, pasta=pasta, dados=dados_doc)
                gravados.append(e.arm.registro(c, v["blob_id"]))
                return d, v

            try:
                d, v = guardar(servicos.nome_seguro(nome), feito.pdf)
                _audit(c, p, acao, "documento", d["id"], detalhe={"formato": feito.formato, **detalhe, "versao": str(v["id"])})
                if feito.aceito:
                    _audit(c, p, "risco.aceitar", "documento", d["id"], detalhe={**feito.aceito, "versao": str(v["id"])})
                corpo = {"id": str(d["id"]), "nome": d["nome"], "pasta": d["pasta"], "versao_atual": _versao_publica(c, v), "avisos": list(feito.avisos)}
                corpo["automacao"] = _disparar_pasta(c, p, d, v)
                if feito.ao_lado:   # na mesma transação: se um não couber na cota, nada é gravado
                    corpo["anexos_salvos"] = []
                for nome_anexo, dados_anexo in feito.ao_lado:
                    da, va = guardar(nome_anexo, dados_anexo)
                    _audit(c, p, "documento.enviar", "documento", da["id"],
                           detalhe={"versao": str(va["id"]), "tamanho": va["tamanho"], "sha256": va["sha256"], "anexo_de": str(d["id"])})
                    corpo["anexos_salvos"].append({"id": str(da["id"]), "nome": da["nome"], "pasta": da["pasta"], "versao_atual": _versao_publica(c, va),
                                                   "automacao": _disparar_pasta(c, p, da, va)})
                return corpo
            except BaseException:   # a transação volta atrás: os objetos ficariam no disco sem registro
                for r in gravados:
                    e.arm.remover_arquivo(r["id"], r["prefixo"], r["destino"])
                raise

    # ------------------------------------------------------------------ envio pelo celular (INT-04, ADR 54)
    def _limite_envio_celular() -> int:
        return config.max_upload_bytes * 5 + config.max_arquivo_bytes

    def _sessao_celular(c, request: Request, token: str, *, travar: bool = False, envio_id: str | None = None,
                        finalidade: str = "arquivos") -> dict:
        env = celular.por_token(c, token, travar=travar, envio_id=envio_id, finalidade=finalidade)
        if env is None:
            with E().banco.conexao() as c2:  # transação própria: o erro abaixo desfaz a corrente
                _auditar_envio_negado(c2, request)
            raise ErroApi(404, "nao_encontrado", "Este QR Code expirou ou foi encerrado. Gere outro no computador.")
        return env

    @app.post("/api/v1/envios-celular", status_code=201)
    def abrir_envio_celular(dados: NovoEnvioCelular, p: Principal = Depends(principal)):
        """Abre uma sessão curta de envio: devolve o endereço e o QR Code uma vez só (o token não fica guardado). A de assinatura
        só recebe uma imagem, não cria arquivo e é só da interface."""
        if p.canal == "mcp":
            raise SemPermissao("envio_celular.criar", "Abrir envio pelo celular exige ação do usuário na interface.")
        assinatura = dados.finalidade == "assinatura"
        if assinatura and p.tipo != "sessao":
            raise SemPermissao("envio_celular.criar", "Assinar pelo celular só pela tela, com o login da própria pessoa.")
        p.exigir_escopo("operacoes:executar" if assinatura else "arquivos:escrever", "envio_celular.criar")
        pasta = "/" if assinatura else servicos.pasta_segura(dados.pasta)
        with E().banco.conexao() as c:
            _exigir_acesso_vigente(c, p)
            env, token = celular.criar(c, usuario_id=p.usuario_id, pasta=pasta, minutos=dados.minutos, chave_id=p.chave_id,
                                       finalidade=dados.finalidade)
            _audit(c, p, "envio_celular.criar", "envio_celular", env["id"], detalhe={"minutos": dados.minutos, "finalidade": dados.finalidade})
            corpo = celular.publico(c, env)
        url = f"{config.url_publica}/m/{token}"
        host = (urlsplit(config.url_publica).hostname or "").lower()
        return corpo | {"url": url, "qr": celular.qr_svg(url),
                        "endereco_local": host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")}

    @app.get("/api/v1/envios-celular/{envio_id}")
    def ver_envio_celular(envio_id: str, p: Principal = Depends(principal)):
        p.exigir_escopo("arquivos:ler", "envio_celular.ler")
        with E().banco.conexao() as c:
            env = celular.do_usuario(c, envio_id, p.usuario_id)
            if env is None:
                raise NaoEncontrado("envio_celular.ler", "envio_celular", envio_id)
            return celular.publico(c, env)

    @app.post("/api/v1/envios-celular/{envio_id}/assinatura")
    def buscar_assinatura_do_celular(envio_id: str, p: Principal = Depends(principal)):
        """Entrega ao computador, uma vez, a imagem que chegou do celular. Nada é assinado aqui."""
        if p.tipo != "sessao":
            raise SemPermissao("envio_celular.ler", "Assinar pelo celular só pela tela, com o login da própria pessoa.")
        with E().banco.conexao() as c:
            env = celular.do_usuario(c, envio_id, p.usuario_id)
            imagem = env and celular.retirar_assinatura(c, E().chaveiro, env["id"])
        if not imagem:
            raise NaoEncontrado("envio_celular.ler", "envio_celular", envio_id)
        return {"imagem": imagem}

    @app.delete("/api/v1/envios-celular/{envio_id}")
    def encerrar_envio_celular(envio_id: str, p: Principal = Depends(principal)):
        p.exigir_escopo("arquivos:escrever", "envio_celular.encerrar")
        with E().banco.conexao() as c:
            env = celular.do_usuario(c, envio_id, p.usuario_id)
            if env is None:
                raise NaoEncontrado("envio_celular.encerrar", "envio_celular", envio_id)
            celular.encerrar(c, env["id"])
            _audit(c, p, "envio_celular.encerrar", "envio_celular", env["id"], detalhe={"envios": env["envios"]})
            return celular.publico(c, celular.do_usuario(c, env["id"], p.usuario_id))

    @app.get("/m/{token}")
    def pagina_celular(token: str):
        # A página é a mesma para qualquer token; a validade é conferida pela API, sem dizer de quem é a sessão.
        return _pagina_da_tela("celular.html", "no-store")

    @app.get("/api/v1/celular/{token}")
    def estado_celular(token: str):
        with E().banco.conexao() as c:
            env = celular.por_token(c, token, finalidade=None)
            if env is None:
                return _erro(404, "nao_encontrado", "Este QR Code expirou ou foi encerrado. Gere outro no computador.")
            if env["finalidade"] == "assinatura":
                return {"finalidade": "assinatura", "expira_em": env["expira_em"].isoformat(), "enviada": celular.chegou(c, env["id"])}
            return {"expira_em": env["expira_em"].isoformat(), "envios": env["envios"], "max_envios": celular.MAX_ENVIOS,
                    "max_fotos": celular.MAX_FOTOS, "max_mb": config.max_upload_mb, "max_arquivo_mb": config.max_arquivo_bytes // envios.MB}

    @app.post("/api/v1/celular/{token}/assinatura", status_code=201)
    def receber_assinatura_do_celular(token: str, dados: AssinaturaDoCelular, request: Request):
        """A imagem passa pela mesma conferência do parâmetro "imagem" do catálogo e fica cifrada até o computador buscar."""
        try:
            img = imagens.de_texto(dados.imagem)
        except imagens.ImagemInvalida as ex:
            raise ErroApi(422, "imagem_invalida", str(ex)) from None
        url = f"data:{img.tipo};base64,{base64.b64encode(img.dados).decode('ascii')}"
        with E().banco.conexao() as c:
            sessao = _sessao_celular(c, request, token, travar=True, finalidade="assinatura")
            if not celular.guardar_assinatura(c, E().chaveiro, celular.dono(sessao), sessao, url):
                raise ErroApi(409, "ja_enviada", "Esta assinatura já foi enviada. Se não foi você, gere outro QR Code no computador.")
        return {"recebida": True}

    # O que passa do limite de um pedido (ADR 83): as mesmas partes do computador, só dentro da sessão deste QR Code.
    def _dono_do_envio(request: Request, token: str, envio_id: str) -> tuple[Principal, uuid.UUID]:
        with E().banco.conexao() as c:
            sessao = _sessao_celular(c, request, token, envio_id=envio_id)
        return celular.dono(sessao), sessao["id"]

    @app.post("/api/v1/celular/{token}/envios", status_code=201)
    def abrir_envio_do_celular(token: str, dados: NovoEnvioDoCelular, request: Request):
        with E().banco.conexao() as c:
            sessao = _sessao_celular(c, request, token)
        reg = _abrir_em_partes(celular.dono(sessao), dados, sessao["pasta"], celular_id=sessao["id"],
                               opcoes={"ajuste": "maintainAspectRatio", "cores": "color"},
                               conferir=lambda c: celular.conferir_cota(c, _sessao_celular(c, request, token), dados.tamanho, _limite_envio_celular()))
        with E().banco.conexao() as c:
            return envios.publico_celular(c, reg)

    @app.get("/api/v1/celular/{token}/envios/{envio_id}")
    def ver_envio_do_celular(token: str, envio_id: str, request: Request):
        p, sessao = _dono_do_envio(request, token, envio_id)
        return _ver_em_partes(p, envio_id, sessao)

    @app.post("/api/v1/celular/{token}/envios/{envio_id}/partes/{numero}")
    def receber_parte_do_celular(token: str, envio_id: str, numero: int, request: Request, parte: UploadFile = File(...),
                                 sha256: str = Form(..., max_length=64)):
        p, sessao = _dono_do_envio(request, token, envio_id)
        return _receber_parte(p, envio_id, numero, parte, sha256, sessao)

    @app.post("/api/v1/celular/{token}/envios/{envio_id}/concluir")
    def concluir_envio_do_celular(token: str, envio_id: str, dados: ConclusaoEnvio, request: Request):
        p, sessao = _dono_do_envio(request, token, envio_id)
        return _concluir_em_partes(p, envio_id, dados.sha256, celular_id=sessao)

    @app.delete("/api/v1/celular/{token}/envios/{envio_id}")
    def desistir_do_envio_do_celular(token: str, envio_id: str, request: Request):
        p, sessao = _dono_do_envio(request, token, envio_id)
        return _desistir_em_partes(p, envio_id, sessao)

    @app.post("/api/v1/celular/{token}/arquivos", status_code=201)
    def receber_do_celular(token: str, request: Request, arquivos: list[UploadFile] = File(...), nome: str = Form("")):
        """Recebe fotos (viram um PDF só, na ordem enviada) ou PDFs (um documento cada) de uma sessão aberta. Sem login: o
        token é a credencial, só cria documentos novos na pasta escolhida e respeita a cota da sessão."""
        e = E()
        if not 1 <= len(arquivos) <= celular.MAX_FOTOS:
            raise ErroApi(422, "entradas_invalidas", f"Envie de 1 a {celular.MAX_FOTOS} arquivos por vez.")
        partes, total = [], 0
        for arq in arquivos:
            try:
                dados = arq.file.read(config.max_upload_bytes + 1)
            finally:
                arq.file.close()
            total += len(dados)
            if total > config.max_upload_bytes:
                raise ErroApi(413, "arquivo_grande", f"Os arquivos somados excedem {config.max_upload_mb} MB. Envie em partes.")
            partes.append((arq.filename or "", dados))

        pdfs = [d[:5] == b"%PDF-" for _, d in partes]
        with e.banco.conexao() as c:  # confere antes do trabalho pesado; confere de novo, travado, antes de gravar
            celular.conferir_cota(c, _sessao_celular(c, request, token), total, _limite_envio_celular(), len(partes) if all(pdfs) else 1)
        if any(pdfs) and not all(pdfs):
            raise ErroApi(422, "entradas_invalidas", "Envie fotos ou PDFs, não os dois juntos.")
        saidas: list[tuple[str, bytes, int]] = []
        if all(pdfs):
            for nome_arq, dados in partes:
                pdf_util.validar_pdf(dados, config.max_upload_bytes)
                _politica_conteudo(None, dados)
                saidas.append((nome_arq or "Documento do celular.pdf", dados, 0))
        else:
            r = conversoes.imagens_em_pdf(e.stirling, [dados for _, dados in partes], rotulo="Foto", tiff=False)
            pdf_util.validar_pdf(r.pdf, config.max_resultado_bytes)
            base = nome.strip() or "Fotos do celular"
            saidas.append((base if base.lower().endswith(".pdf") else base + ".pdf", r.pdf, len(partes)))
        criados = []
        with e.banco.conexao() as c:
            env = _sessao_celular(c, request, token, travar=True)
            celular.conferir_cota(c, env, total, _limite_envio_celular(), len(saidas))
            p = celular.dono(env)
            for nome_doc, dados, fotos in saidas:
                d, v = servicos.criar_documento(c, e.arm, dono_id=env["usuario_id"], nome=nome_doc, pasta=env["pasta"], dados=dados)
                celular.registrar(c, p, env, v, len(dados), fotos)
                _disparar_pasta(c, p, d, v)
                criados.append({"nome": d["nome"], "paginas": v["paginas"], "fotos": fotos})
            env = celular.por_token(c, token)
        return {"recebidos": criados, "restantes": celular.MAX_ENVIOS - env["envios"] if env else 0}

    @app.get("/api/v1/modelos/folha-separadora")
    def folha_separadora(conferir: bool = False, p: Principal = Depends(principal)):
        """Folha com QR Code para imprimir e pôr entre os documentos de um lote (operação `dividir_qr`)."""
        if conferir:
            return _pode_baixar()
        return _download(divisao.folha_separadora(), "Folha separadora.pdf", "application/pdf")

    @app.get("/api/v1/arquivos/{documento_id}")
    def detalhar(documento_id: str, p: Principal = Depends(principal)):
        with E().banco.conexao() as c:
            d = documento_para_leitura(c, p, documento_id)
            vs = c.execute("SELECT * FROM versoes WHERE documento_id = %s ORDER BY numero DESC", (d["id"],)).fetchall()
            corpo = {"id": str(d["id"]), "nome": d["nome"], "pasta": d["pasta"], "sou_dono": d["sou_dono"], "meu_papel": d["meu_papel"],
                     "criado_em": d["criado_em"].isoformat(), "versoes": [_versao_publica(c, v) for v in vs]}
            for v in corpo["versoes"]:
                v["origens"] = [str(r["origem_versao_id"]) for r in c.execute(
                    "SELECT origem_versao_id FROM derivacoes WHERE versao_id = %s ORDER BY posicao", (v["id"],)).fetchall()]
            if d["sou_dono"]:
                corpo["compartilhamentos"] = _listar_compart(c, d["id"])
            _audit(c, p, "documento.ler", "documento", d["id"])
        return corpo

    @app.post("/api/v1/arquivos/{documento_id}/versoes", status_code=201)
    def enviar_versao(documento_id: str, arquivo: UploadFile = File(...), p: Principal = Depends(principal)):
        e = E()
        with e.banco.conexao() as c:
            d = documento_para_editar(c, p, documento_id, "documento.nova_versao")
        dados = _ler_envio(arquivo, p)
        with e.banco.conexao() as c:
            v = servicos.nova_versao(c, e.arm, documento_id=d["id"], dados=dados, criado_por=p.usuario_id)
            _audit(c, p, "documento.nova_versao", "documento", d["id"], detalhe={"versao": str(v["id"]), "sha256": v["sha256"]})
            _politica_pos_entrada(c, p, v)
            return _versao_publica(c, v)

    @app.patch("/api/v1/arquivos/{documento_id}")
    def alterar_documento(documento_id: str, dados: AlteraDocumento, p: Principal = Depends(principal)):
        """Renomear e mover (pasta lógica). Só o dono; o conteúdo e as versões não mudam."""
        if dados.nome is None and dados.pasta is None:
            raise ErroApi(422, "nada_a_alterar", "Informe o novo nome ou a nova pasta.")
        with E().banco.conexao() as c:
            d = documento_do_dono(c, p, documento_id, "documento.alterar")
            nome = servicos.nome_seguro(dados.nome) if dados.nome is not None else d["nome"]
            pasta = servicos.pasta_segura(dados.pasta) if dados.pasta is not None else d["pasta"]
            c.execute("UPDATE documentos SET nome = %s, pasta = %s WHERE id = %s", (nome, pasta, d["id"]))
            servicos.guardar_pasta(c, d["dono_id"], d["pasta"])   # a de onde o arquivo saiu continua na lista
            servicos.guardar_pasta(c, d["dono_id"], pasta)
            _audit(c, p, "documento.alterar", "documento", d["id"],
                   detalhe={"campos": [k for k in ("nome", "pasta") if getattr(dados, k) is not None]})
        return {"id": str(d["id"]), "nome": nome, "pasta": pasta}

    @app.delete("/api/v1/arquivos/{documento_id}")
    def excluir(documento_id: str, confirmar: bool = False, p: Principal = Depends(principal)):
        with E().banco.conexao() as c:
            d = documento_do_dono(c, p, documento_id, "documento.excluir")
            if not confirmar:
                raise ErroApi(409, "confirmacao_exigida", "Confirme a exclusão. O arquivo vai para a lixeira e os compartilhamentos são revogados.")
            c.execute("UPDATE documentos SET excluido_em = now() WHERE id = %s", (d["id"],))
            c.execute("UPDATE compartilhamentos SET revogado_em = now() WHERE documento_id = %s AND revogado_em IS NULL", (d["id"],))
            pedidos_assinatura.cancelar_do_documento(c, d["id"])
            _audit(c, p, "documento.excluir", "documento", d["id"])
        return {"ok": True}

    @app.post("/api/v1/arquivos/{documento_id}/duplicar", status_code=201)
    def duplicar(documento_id: str, p: Principal = Depends(principal)):
        """Um arquivo novo da conta com a versão atual, sem compartilhamentos, comentários nem versões anteriores. Fica na mesma
        pasta se a conta for a dona; senão, na raiz. Basta poder ler: quem lê já pode baixar e enviar de novo."""
        p.exigir_escopo("arquivos:escrever", "documento.duplicar")
        e = E()
        with e.banco.conexao() as c:
            d = documento_para_leitura(c, p, documento_id, "documento.duplicar")
            v = servicos.versao_atual(c, d["id"])
            reg = e.arm.registro(c, v["blob_id"])
        novo = None
        with e.arm.abrir(reg, dono=p.usuario_id) as origem:   # conferido por inteiro antes da transação que grava
            try:
                with e.banco.conexao() as c:
                    d = documento_para_leitura(c, p, documento_id, "documento.duplicar")   # o acesso pode ter caído enquanto conferia
                    novo = e.arm.gravar_blocos(c, origem.blocos(), reg["tamanho"], p.organizacao_id)   # conta na cota
                    nome = servicos.nome_seguro(re.sub(r"\.pdf$", "", d["nome"], flags=re.I)[:188] + " (cópia).pdf")
                    copia, versao = servicos.criar_documento(c, e.arm, dono_id=p.usuario_id, nome=nome, pasta=d["pasta"] if d["sou_dono"] else "/",
                                                             dados=servicos.Gravado(novo, v["paginas"], v["assinado"]))
                    _audit(c, p, "documento.duplicar", "documento", d["id"],
                           detalhe={"copia": str(copia["id"]), "versao": str(versao["id"]), "sha256": versao["sha256"]})
                    corpo = {"id": str(copia["id"]), "nome": copia["nome"], "pasta": copia["pasta"], "versao_atual": _versao_publica(c, versao)}
                    corpo["automacao"] = _disparar_pasta(c, p, copia, versao)
            except BaseException:
                if novo is not None:   # a transação voltou atrás: o objeto ficaria sem dono
                    e.arm.remover_arquivo(novo.id, novo.prefixo, novo.destino)
                raise
        return corpo

    @app.get("/api/v1/versoes/{versao_id}/conteudo")
    def baixar(versao_id: str, conferir: bool = False, p: Principal = Depends(principal)):
        """`conferir=true`: responde só se o download é permitido e o tamanho, sem o arquivo."""
        e = E()
        with e.banco.conexao() as c:
            v = versao_para_leitura(c, p, versao_id, "versao.baixar")
            reg = e.arm.registro(c, v["blob_id"])
        if conferir:
            return _pode_baixar(reg["tamanho"])
        conteudo = e.arm.abrir(reg, dono=p.usuario_id)   # conferido por inteiro antes de sair o primeiro byte
        with e.banco.conexao() as c:
            _audit(c, p, "versao.baixar", "versao", v["id"])
        return _pdf(conteudo, v["documento_nome"])

    @app.get("/api/v1/versoes-zip")
    def baixar_zip(versao: list[str] = Query([], description="Id de versão, repetido: até 50"), conferir: bool = False,
                   p: Principal = Depends(principal)):
        """Vários arquivos num ZIP, sem recomprimir. Um só que a conta não leia recusa o pedido inteiro; com um só, sai o próprio
        PDF. `conferir=true`: responde só se o download é permitido e o tamanho somado. Os ids não são sigilosos e vão no
        endereço, para o navegador gravar direto no disco."""
        pedidas = list(dict.fromkeys(versao))
        if not 1 <= len(pedidas) <= MAX_NO_ZIP:
            raise ErroApi(422, "entradas_invalidas", f"Escolha de 1 a {MAX_NO_ZIP} arquivos para baixar de uma vez.")
        if len(pedidas) == 1:
            return baixar(pedidas[0], conferir, p)
        e = E()
        with e.banco.conexao() as c:
            vs = [versao_para_leitura(c, p, vid, "versao.baixar_zip") for vid in pedidas]
            regs = [e.arm.registro(c, v["blob_id"]) for v in vs]
        total = sum(r["tamanho"] for r in regs)
        if total > config.max_resultado_bytes:
            raise ErroApi(413, "zip_grande", f"Os arquivos escolhidos somam mais de {config.max_resultado_bytes // (1024 * 1024)} MB, o limite "
                          "de um ZIP. Baixe em partes menores.")
        if conferir:
            return _pode_baixar(total)
        with e.banco.conexao() as c:
            for v in vs:
                _audit(c, p, "versao.baixar_zip", "versao", v["id"])
        nomes = pacote.nomes_sem_repetir([servicos.nome_seguro(v["documento_nome"]) for v in vs])
        # Cada arquivo é aberto e conferido por inteiro só quando chega a vez dele, antes do primeiro byte dele no ZIP.
        itens = [(nome, v["criado_em"], lambda reg=reg: e.arm.abrir(reg, dono=p.usuario_id)) for nome, v, reg in zip(nomes, vs, regs)]
        return StreamingResponse(pacote.blocos_de_zip(itens), media_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="Arquivos.zip"', "Content-Security-Policy": "sandbox; default-src 'none'",
            "Cache-Control": "no-store"})

    @app.get("/api/v1/versoes/{versao_id}/impressao")
    def imprimir(versao_id: str, conferir: bool = False, p: Principal = Depends(principal)):
        """O PDF para o leitor do navegador, dentro de um quadro da plataforma (ADR 94). O leitor não explica por que não imprimiu: a recusa
        sai daqui. `conferir=true`: responde só se a impressão é permitida e o tamanho, sem o arquivo."""
        e = E()
        v, protecao = _info_versao(e, p, versao_id, "protecao", "versao.imprimir")
        if protecao["pede_senha"]:
            raise ErroApi(422, "pdf_protegido", "Este PDF pede senha para abrir e não pode ser impresso daqui. Baixe e abra com a senha, ou retire "
                          "a senha na ferramenta “Remover senha”.")
        if not protecao["imprimir"]:
            raise ErroApi(422, "impressao_proibida", "Quem protegeu este PDF bloqueou a impressão. Se você tem a senha de permissões, retire a "
                          "proteção na ferramenta “Remover senha”.")
        with e.banco.conexao() as c:
            reg = e.arm.registro(c, v["blob_id"])
        if conferir:
            return _pode_baixar(reg["tamanho"])
        conteudo = e.arm.abrir(reg, dono=p.usuario_id)
        with e.banco.conexao() as c:
            _audit(c, p, "versao.imprimir", "versao", v["id"])
        # sem o nome: aberto em outra aba, o Firefox o poria no título dela, e daí no histórico. Mais restrições que estas, na política de
        # segurança, impedem o leitor do Chrome de abrir
        return _resposta(conteudo, "application/pdf", {"Content-Disposition": "inline", "X-Frame-Options": "SAMEORIGIN",
                                                       "Content-Security-Policy": "frame-ancestors 'self'"})

    def _conferir_na_memoria(tamanho: int, vezes: int = 2) -> None:
        maximo = max(config.max_upload_bytes, E().memoria.total // vezes)
        if tamanho > maximo:   # um pedido maior que o orçamento passa sozinho, mas aqui ele não caberia no contêiner (ADR 79)
            raise ErroApi(413, "arquivo_grande_para_operacao", f"Este arquivo tem {tamanho // memoria.MB} MB, e esta função aceita até "
                          f"{maximo // memoria.MB} MB neste servidor. Divida o arquivo e use uma parte.")

    @contextmanager
    def _na_memoria(p: Principal, reg: dict, vezes: int = 2):
        """O arquivo inteiro na memória, dentro do orçamento do servidor (ADR 73). Usar fora da conexão do banco, porque pode
        esperar, e largar os bytes ao sair do bloco."""
        _conferir_na_memoria(reg["tamanho"], vezes)
        with E().memoria.reservar(vezes * reg["tamanho"], p.usuario_id):
            yield E().arm.carregar(reg)

    @contextmanager
    def _para_o_nucleo(p: Principal, reg: dict, inicio: int, fim: int, separar: bool = False):
        """As páginas de `inicio` a `fim` para o núcleo desenhar: o arquivo aberto e onde elas estão nele. Ele guarda cada arquivo
        enquanto trabalha, e cai para todos se receber muitos grandes juntos: também aqui há um limite, com espera. De um arquivo
        maior que um pedido, só vão as páginas (ADR 79); com `separar` também, e nelas o campo preenchido sai desenhado. O que cabe num
        pedido e não se separa vai inteiro."""
        grande, recorte = reg["tamanho"] > config.max_upload_bytes, None
        if separar or grande:
            chave = f"paginas:{reg['sha256']}"
            info = E().cache_info.obter(chave) or _informacao(p, chave, reg, ferramentas_pdf.info_paginas, direto=True)
            try:
                with E().arm.direto(reg, dono=p.usuario_id) as arquivo:
                    recorte = ocr_blocos.recortar_paginas(arquivo, range(inicio, fim + 1), info["onde"], comentarios=True)
            except ErroIntegridade:
                raise
            except Exception:   # o pypdf lança de tudo num PDF estranho
                if grande:
                    raise ErroApi(422, "pdf_ilegivel", "Não foi possível separar as páginas deste PDF para mostrar. O arquivo continua guardado e pode "
                                  "ser baixado.") from None
        if recorte is not None:
            with E().nucleo.reservar(len(recorte), p.usuario_id):
                yield recorte, 1, fim - inicio + 1
            return
        with E().nucleo.reservar(reg["tamanho"], p.usuario_id), E().arm.abrir(reg, dono=p.usuario_id) as conteudo:
            yield conteudo.arquivo(), inicio, fim

    @app.get("/api/v1/versoes/{versao_id}/miniatura")
    def miniatura(versao_id: str, p: Principal = Depends(principal)):
        e = E()
        with e.banco.conexao() as c:
            v = versao_para_leitura(c, p, versao_id, "versao.miniatura")  # autoriza SEMPRE antes do cache
            chave = v["sha256"]
            with e.trava_miniaturas:
                png = e.miniaturas.get(chave)
            reg = e.arm.registro(c, v["blob_id"]) if png is None else None
        if png is None:
            with e.um_por_vez.fazendo(f"miniatura:{chave}", p.usuario_id):
                with e.trava_miniaturas:
                    png = e.miniaturas.get(chave)   # outro pedido pode ter acabado de desenhar
                if png is None:
                    with _para_o_nucleo(p, reg, 1, 1) as (arquivo, _, _):
                        png = e.stirling.miniatura(arquivo)
                    with e.trava_miniaturas:
                        e.miniaturas[chave] = png
                        while len(e.miniaturas) > 300:
                            e.miniaturas.popitem(last=False)
        return Response(png, media_type="image/png", headers={"Cache-Control": "private, no-store"})

    @app.get("/api/v1/versoes/{versao_id}/verificacoes")
    def verificacoes(versao_id: str, p: Principal = Depends(principal)):
        with E().banco.conexao() as c:
            v = versao_para_leitura(c, p, versao_id, "versao.verificacoes")
            rs = c.execute("SELECT * FROM verificacoes_tarja WHERE versao_id = %s ORDER BY criado_em DESC", (v["id"],)).fetchall()
        return {"versao_id": str(v["id"]), "sha256": v["sha256"],
                "verificacoes": [{**_verificacao_publica(r), "vigente": r["sha256"] == v["sha256"]} for r in rs]}

    def _info_versao(e, p: Principal, versao_id: str, tipo: str, acao: str | None = None) -> tuple[dict, Any]:
        """Versão que a pessoa pode ler e a informação derivada do conteúdo (por SHA-256), calculada com pypdf e guardada em
        cache. A leitura do PDF acontece fora da conexão: um arquivo demorado não ocupa o conjunto de conexões do banco."""
        with e.banco.conexao() as c:
            v = versao_para_leitura(c, p, versao_id, acao or f"versao.{tipo}")   # autoriza SEMPRE antes do cache
            chave = f"{tipo}:{v['sha256']}"
            valor = e.cache_info.obter(chave)
            reg = e.arm.registro(c, v["blob_id"]) if valor is None else None
        if valor is None:
            ler = {"paginas": ferramentas_pdf.info_paginas, "metadados": ferramentas_pdf.metadados, "protecao": ferramentas_pdf.protecao,
                   "marcadores": ferramentas_pdf.marcadores, "anexos": anexos.ler}[tipo]
            valor = _informacao(p, chave, reg, ler, direto=True)
        return v, valor

    def _informacao(p: Principal, chave: str, reg: dict, ler, direto: bool = False):
        """`ler(dados)` com o arquivo inteiro na memória, uma vez só por conteúdo; o resultado fica no cache. `direto`: `ler` também
        aceita um arquivo de acesso direto, e o que é maior que um pedido não vai à memória."""
        e = E()
        with e.um_por_vez.fazendo(chave, p.usuario_id):
            valor = e.cache_info.obter(chave)   # outro pedido pode ter acabado de ler
            if valor is None:
                with e.arm.direto(reg, dono=p.usuario_id) if direto and reg["tamanho"] > config.max_upload_bytes else _na_memoria(p, reg) as dados:
                    valor = ler(dados)
                e.cache_info.guardar(chave, valor, len(json.dumps(valor)))
        return valor

    @app.get("/api/v1/versoes/{versao_id}/paginas")
    def paginas_versao(versao_id: str, p: Principal = Depends(principal)):
        e = E()
        v, info = _info_versao(e, p, versao_id, "paginas")
        return {"versao_id": str(v["id"]), "paginas": info["paginas"], "tamanhos": info["tamanhos"]}

    @app.get("/api/v1/versoes/{versao_id}/protecao")
    def protecao_versao(versao_id: str, p: Principal = Depends(principal)):
        """O que quem protegeu o PDF deixou fazer com ele. `pede_senha`: nem abre sem a senha."""
        v, protecao = _info_versao(E(), p, versao_id, "protecao")
        return {"versao_id": str(v["id"]), **protecao}

    @contextmanager
    def _trecho_para_texto(p: Principal, reg: dict, info: dict, de: int, maximo: int, separar: bool = False):
        """O PDF para o PdfCraft ler o texto e as páginas do documento que vão nele: (pdf, primeira, última, primeira dentro do pdf). Um arquivo
        maior que um pedido, ou com páginas demais, vai recortado a partir de `de`; um protegido não pode ser recortado e vai inteiro. Também vai
        recortado, com `separar` ou sem, o que tem campo sem desenho: só ali ele é desenhado, e a busca do PdfCraft não vê o valor de outro jeito."""
        total, tamanho = info["paginas"], reg["tamanho"]
        grande, separar = tamanho > config.max_upload_bytes, separar or info.get("desenhar_campos", False)
        with E().memoria.reservar(2 * min(tamanho, config.max_upload_bytes), p.usuario_id):
            if grande or total > maximo or separar:
                n = min(maximo, total - de + 1, max(1, total * config.max_upload_bytes // (2 * tamanho)))
                try:
                    with E().arm.direto(reg, dono=p.usuario_id) as arquivo:
                        while len(recorte := ocr_blocos.recortar_paginas(arquivo, range(de, de + n), info["onde"])) > config.max_upload_bytes and n > 1:
                            n = max(1, n // 2)
                except ErroIntegridade:
                    raise
                except Exception:   # o pypdf lança de tudo num PDF estranho
                    if grande:
                        raise ErroApi(422, "pdf_ilegivel", "Não foi possível separar as páginas deste PDF para ler o texto.") from None
                else:
                    if len(recorte) <= config.max_upload_bytes:
                        yield recorte, de, de + n - 1, 1
                        return
                    if grande:
                        raise ErroApi(422, "paginas_grandes", f"A página {de} é grande demais para ler o texto dela por aqui.")
            yield E().arm.carregar(reg), 1, total, de

    @contextmanager
    def _lendo_texto(p: Principal):
        """Uma leitura por pessoa e duas no servidor: a de um PDF longo não segura a dos outros. Traduz a falha do PdfCraft."""
        e = E()
        motor = e.verificador or e.pdfcraft
        if motor is None:
            raise ErroApi(503, "desativado", "Procurar e copiar o texto depende do PdfCraft, que está desativado neste servidor.")
        with e.um_por_vez.fazendo(f"texto:{p.usuario_id}", p.usuario_id):
            if not e.buscas_texto.acquire(timeout=30):
                raise ErroApi(503, "servidor_ocupado", "O servidor está lendo outros documentos. Tente de novo em instantes.")
            try:
                yield motor
            except FalhaExecucao as f:
                if f.codigo == "tempo_excedido":
                    raise ErroApi(503, f.codigo, "A leitura do texto deste PDF demorou demais e foi interrompida.") from None
                raise ErroApi(503 if f.codigo in ("verificador_indisponivel", "verificador_ocupado", "componente_ausente") else 422, f.codigo, f.mensagem) from None
            finally:
                e.buscas_texto.release()

    @app.post("/api/v1/versoes/{versao_id}/buscar")
    def buscar_no_texto(versao_id: str, dados: ProcurarNoTexto, p: Principal = Depends(principal)):
        """Onde o termo aparece: página e retângulos em pontos da página exibida, a partir do alto à esquerda. Sem retângulos, a ocorrência está na
        página, mas o lugar não foi achado. O texto não volta. Um PDF longo é procurado em partes: enquanto houver `proxima`, peça de novo com
        `a_partir_de`. `completa`: false se parou por excesso de ocorrências."""
        e = E()
        v, info = _info_versao(e, p, versao_id, "paginas", "versao.buscar")
        total, de = info["paginas"], dados.a_partir_de
        if de > total:
            raise ErroApi(404, "pagina_inexistente", "Página inexistente.")
        with e.banco.conexao() as c:
            reg = e.arm.registro(c, v["blob_id"])
        with _lendo_texto(p) as motor, _trecho_para_texto(p, reg, info, de, PAGINAS_BUSCA) as (pdf, primeira, ultima, _):
            r = motor.buscar(pdf, dados.termo)
        ocorrencias = []
        for o in r["ocorrencias"]:
            pagina = o["pagina"] + primeira - 1
            unidade = info["unidades"].get(pagina, 1)
            ocorrencias.append({"pagina": pagina, "retangulos": [[round(x / unidade, 2) for x in ret] for ret in o["retangulos"]]})
        with e.banco.conexao() as c:
            _audit(c, p, "versao.buscar", "versao", v["id"], detalhe={"de": primeira, "ate": ultima})
        return {"versao_id": str(v["id"]), "paginas": total, "de": primeira, "ate": ultima, "proxima": ultima + 1 if ultima < total and r["completa"] else None,
                "ocorrencias": ocorrencias, "completa": r["completa"], "acentos": r["acentos"],
                "sem_texto": ultima - primeira + 1 if r["sem_texto"] == -1 else r["sem_texto"]}

    def _pode_copiar(e: Estado, p: Principal, versao_id: str, pagina: int, acao: str):
        """A versão e as páginas dela, para levar o texto à tela. Recusa a cópia proibida, o que pede senha para abrir e a página que não existe."""
        _, protecao = _info_versao(e, p, versao_id, "protecao", acao)
        if not protecao["pede_senha"] and not protecao["copiar"]:
            raise ErroApi(422, "copia_proibida", "Quem protegeu este PDF bloqueou a cópia do texto. Se você tem a senha de permissões, retire a "
                          "proteção na ferramenta “Remover senha”.")
        v, info = _info_versao(e, p, versao_id, "paginas", acao)
        if pagina > info["paginas"]:
            raise ErroApi(404, "pagina_inexistente", "Página inexistente.")
        return v, info

    @app.post("/api/v1/versoes/{versao_id}/texto")
    def copiar_texto(versao_id: str, dados: CopiarTexto, p: Principal = Depends(principal)):
        """O texto de uma página, ou da área pedida. Vazio, se ali não há texto."""
        e = E()
        v, info = _pode_copiar(e, p, versao_id, dados.pagina, "versao.copiar_texto")
        area = dados.area
        if area and (area[0] >= area[2] or area[1] >= area[3]):
            raise ErroApi(422, "area_invalida", "A área marcada não tem tamanho.")
        unidade = info["unidades"].get(dados.pagina, 1)
        with e.banco.conexao() as c:
            reg = e.arm.registro(c, v["blob_id"])
        with _lendo_texto(p) as motor, _trecho_para_texto(p, reg, info, dados.pagina, 1 if reg["tamanho"] > config.max_upload_bytes else PAGINAS_BUSCA) \
                as (pdf, primeira, _, dentro):
            r = motor.texto_da_pagina(pdf, dentro, [x * unidade for x in area] if area else None)
        with e.banco.conexao() as c:
            _audit(c, p, "versao.copiar_texto", "versao", v["id"], detalhe={"pagina": dados.pagina, "area": bool(area), "caracteres": len(r["texto"])})
        return {"versao_id": str(v["id"]), "pagina": dados.pagina, **r}

    @app.post("/api/v1/versoes/{versao_id}/texto/linhas")
    def texto_para_selecionar(versao_id: str, dados: TextoParaSelecionar, p: Principal = Depends(principal)):
        """O texto de uma página em linhas, com a caixa de cada letra em pontos da página exibida, a partir do alto à esquerda: é o que a tela usa para
        selecionar. Uma caixa por caractere (nula em espaço). `exata`: false se alguma caixa da linha é só a área em que a letra está. `sem_lugar`:
        linhas que têm texto, mas não foram localizadas. `cortado`: a página tem mais texto do que veio."""
        e = E()
        v, info = _pode_copiar(e, p, versao_id, dados.pagina, "versao.ler_texto")
        unidade = info["unidades"].get(dados.pagina, 1)
        with e.banco.conexao() as c:
            reg = e.arm.registro(c, v["blob_id"])
        with _lendo_texto(p) as motor, _trecho_para_texto(p, reg, info, dados.pagina, 1, separar=True) as (pdf, _, _, dentro):
            r = motor.letras_da_pagina(pdf, dentro)
        for x in r["linhas"]:   # arredonda para fora: a caixa nunca fica menor do que a letra
            x["caixas"] = [k and [math.floor(k[0] / unidade * 10) / 10, math.floor(k[1] / unidade * 10) / 10,
                                  math.ceil(k[2] / unidade * 10) / 10, math.ceil(k[3] / unidade * 10) / 10] for k in x["caixas"]]
        with e.banco.conexao() as c:
            _audit(c, p, "versao.ler_texto", "versao", v["id"], detalhe={"pagina": dados.pagina, "caracteres": sum(len(x["texto"]) for x in r["linhas"])})
        return {"versao_id": str(v["id"]), "pagina": dados.pagina, **r}

    @app.get("/api/v1/versoes/{versao_id}/metadados")
    def metadados_versao(versao_id: str, p: Principal = Depends(principal)):
        e = E()
        v, meta = _info_versao(e, p, versao_id, "metadados")
        return {**meta, "paginas": v["paginas"], "tamanho_bytes": v["tamanho"], "sha256": v["sha256"],
                "assinado": bool(v["assinado"]), "versao": v["numero"]}

    @app.get("/api/v1/versoes/{versao_id}/marcadores")
    def marcadores_versao(versao_id: str, p: Principal = Depends(principal)):
        e = E()
        v, arvore = _info_versao(e, p, versao_id, "marcadores")
        return {"versao_id": str(v["id"]), "marcadores": arvore}

    @app.get("/api/v1/versoes/{versao_id}/campos")
    def campos_versao(versao_id: str, p: Principal = Depends(principal)):
        """Campos do formulário, lidos pelo núcleo fora da transação."""
        e = E()
        with e.banco.conexao() as c:
            v = versao_para_leitura(c, p, versao_id, "versao.campos")
            chave = f"campos:{v['sha256']}"
            info = e.cache_info.obter(chave)
            reg = e.arm.registro(c, v["blob_id"]) if info is None else None
        if info is None:
            info = _informacao(p, chave, reg, lambda dados: formularios.ler(e.stirling, dados))
        return {"versao_id": str(v["id"]), **info}

    @app.get("/api/v1/versoes/{versao_id}/campos/sugeridos")
    def campos_sugeridos(versao_id: str, p: Principal = Depends(principal)):
        """Lacunas de um formulário impresso (linhas, caixas), no formato de `criar_campos`. Nada é criado."""
        e = E()
        with e.banco.conexao() as c:
            v = versao_para_leitura(c, p, versao_id, "versao.campos_sugeridos")
            chave = f"sugeridos:{v['sha256']}"
            info = e.cache_info.obter(chave)
            reg = e.arm.registro(c, v["blob_id"]) if info is None else None
        if info is None:
            motor = e.verificador or e.pdfcraft
            if motor is None:
                raise ErroApi(503, "desativado", "A detecção de campos depende do PdfCraft, que está desativado neste servidor.")
            try:
                info = _informacao(p, chave, reg, lambda dados: {"campos": formularios.sugerir(dados, motor.detectar_campos(dados))})
            except FalhaExecucao as f:
                raise ErroApi(503 if f.codigo in ("verificador_indisponivel", "verificador_ocupado", "tempo_excedido", "componente_ausente") else 422, f.codigo, f.mensagem) from None
        return {"versao_id": str(v["id"]), **info}

    @app.get("/api/v1/versoes/{versao_id}/anexos")
    def anexos_versao(versao_id: str, p: Principal = Depends(principal)):
        e = E()
        v, info = _info_versao(e, p, versao_id, "anexos")
        return {"versao_id": str(v["id"]), **info}

    @app.get("/api/v1/versoes/{versao_id}/anexos/{numero}")
    def baixar_anexo(versao_id: str, numero: int, conferir: bool = False, p: Principal = Depends(principal)):
        """O anexo vem de um PDF não confiável: sai sempre como download, sem tipo e sem permissão de execução."""
        e = E()
        inexistente = ErroApi(404, "anexo_inexistente", "O anexo não existe nesta versão.")
        if conferir:
            v, info = _info_versao(e, p, versao_id, "anexos", "versao.baixar_anexo")
            if not 1 <= numero <= len(info["anexos"]):
                raise inexistente
            return _pode_baixar(v["tamanho"])   # é o PDF que o servidor lê antes de começar
        with e.banco.conexao() as c:
            v = versao_para_leitura(c, p, versao_id, "versao.baixar_anexo")
            reg = e.arm.registro(c, v["blob_id"])
        if reg["tamanho"] > config.max_upload_bytes:
            aberto = e.arm.abrir_direto(reg, dono=p.usuario_id)
            try:
                achado = anexos.localizar(aberto.direto(), numero)
                if achado is None:
                    raise inexistente
                nome = achado.nome
                if achado.em_blocos:
                    conteudo, aberto = anexos.Saida(aberto, achado, max(anexos.MAX_EXPANDIDO, config.max_arquivo_bytes)), None
                else:
                    with e.memoria.reservar(anexos.MEMORIA_INTEIRO, p.usuario_id):
                        conteudo = e.arm.reter(achado.inteiro(), p.usuario_id)
            finally:
                if aberto is not None:
                    aberto.fechar()
        else:
            with _na_memoria(p, reg) as dados:
                achado = anexos.baixar(dados, numero)
                if achado is None:
                    raise inexistente
                nome, conteudo = achado[0], e.arm.reter(achado[1], p.usuario_id)
                del achado
        with e.banco.conexao() as c:
            _audit(c, p, "versao.baixar_anexo", "versao", v["id"], detalhe={"anexo": numero})
        return _download(conteudo, nome, "application/octet-stream")

    @app.get("/api/v1/versoes/{versao_id}/paginas/{numero}/miniatura")
    def miniatura_pagina(versao_id: str, numero: int, largura: int = 240, p: Principal = Depends(principal)):
        e = E()
        largura = next((x for x in LARGURAS_PAGINA if x >= largura), LARGURAS_PAGINA[-1])
        v, info = _info_versao(e, p, versao_id, "paginas", "versao.miniatura")
        if numero < 1 or numero > info["paginas"]:
            raise ErroApi(404, "pagina_inexistente", "Página inexistente.")
        chave = f"{v['sha256']}:{largura}:{numero}"
        png = e.cache_paginas.obter(chave)
        if png is None:
            lote = _LOTE_AMPLIADO.get(largura, 8)
            inicio = ((numero - 1) // lote) * lote + 1
            fim = min(inicio + lote - 1, info["paginas"])
            with e.um_por_vez.fazendo(f"lote:{v['sha256']}:{largura}:{inicio}", p.usuario_id):   # o lote é desenhado uma vez só
                png = e.cache_paginas.obter(chave)
                if png is None:
                    dpi = _dpi_da_pagina(info["tamanhos"][inicio - 1:fim], largura)
                    with e.banco.conexao() as c:
                        reg = e.arm.registro(c, v["blob_id"])
                    with _para_o_nucleo(p, reg, inicio, fim, info.get("desenhar_campos", False)) as (arquivo, de, ate):
                        imagens = e.stirling.imagens_paginas(arquivo, de, ate, dpi)
                    if len(imagens) != fim - inicio + 1:
                        raise ErroNucleo("resposta_invalida", "Não foi possível gerar as imagens das páginas.")
                    for i, img in enumerate(imagens):
                        e.cache_paginas.guardar(f"{v['sha256']}:{largura}:{inicio + i}", img, len(img))
                    png = imagens[numero - inicio]
        return Response(png, media_type="image/png", headers={"Cache-Control": "private, no-store"})

    def _pdf(dados: bytes | Conteudo, nome: str) -> Response:
        nome = servicos.nome_seguro(nome)
        ascii_ = re.sub(r"[^A-Za-z0-9._ -]", "_", nome)
        return _resposta(dados, "application/pdf", {
            "Content-Disposition": f"attachment; filename=\"{ascii_}\"; filename*=UTF-8''{quote(nome)}",
            "Cache-Control": "no-store"})

    # ------------------------------------------------------------------ cópias com as nuvens, fora do pedido (ADR 83)
    @app.get("/api/v1/transferencias")
    def listar_transferencias(p: Principal = Depends(principal)):
        """As cópias em andamento e as que terminaram e ninguém viu. Uma chave de API vê só as que ela pediu."""
        with E().banco.conexao() as c:
            return {"transferencias": [transferencias.publico(r) for r in transferencias.listar(c, p.usuario_id, p.chave_id)]}

    @app.get("/api/v1/transferencias/{transferencia_id}")
    def ver_transferencia(transferencia_id: str, p: Principal = Depends(principal)):
        """`estado`: "andando", "concluida" (com o `resultado` que o pedido teria devolvido) ou "falhou" (com o `erro`)."""
        with E().banco.conexao() as c:
            return transferencias.publico(transferencias.obter(c, p.usuario_id, p.chave_id, transferencia_id))

    @app.delete("/api/v1/transferencias/{transferencia_id}")
    def apagar_transferencia(transferencia_id: str, p: Principal = Depends(principal)):
        """Cancela a cópia em andamento ou esquece a que terminou. `estado` diz como ela estava."""
        with E().banco.conexao() as c:
            return {"ok": True, "estado": transferencias.apagar(c, p.usuario_id, p.chave_id, transferencia_id)}

    def _transferir(p: Principal, acao: str, sentido: str, provedor: str, fazer, esperar_s: int, *, reconferir=_como_esta_agora, nome: str | None = None,
                    tamanho: int | None = None, status: int = 200) -> Response:
        """Responde como sempre se a cópia termina logo; senão, 202 com o número dela para acompanhar."""
        t = E().transferencias
        tid, futuro = t.comecar(usuario_id=p.usuario_id, chave_id=p.chave_id, sentido=sentido, provedor=provedor, nome=nome, tamanho=tamanho,
                                reconferir=lambda c: reconferir(c, p), fazer=fazer, traduzir=_explicar)

        def auditar(f) -> None:   # no pedido, quem audita a negação é o tratador dela
            ex = None if f.cancelled() else f.exception()
            if isinstance(ex, (NaoEncontrado, SemPermissao)):
                _audit_isolado(p, acao, "transferencia", tid, "negado", {"motivo": getattr(ex, "motivo", "sem_permissao")})

        try:
            try:
                corpo = futuro.result(timeout=min(esperar_s, transferencias.ESPERA_S))
            except FimDaEspera:
                if futuro.done():   # foi a própria cópia que falhou por tempo
                    raise
                futuro.add_done_callback(auditar)
                with E().banco.conexao() as c:
                    return JSONResponse(transferencias.publico(transferencias.obter(c, p.usuario_id, p.chave_id, str(tid))), status_code=202)
        except BaseException:
            _esquecer_transferencia(p, tid)
            raise
        _esquecer_transferencia(p, tid)
        return JSONResponse(corpo, status_code=status)

    def _esquecer_transferencia(p: Principal, tid) -> None:
        with E().banco.conexao() as c:
            try:
                transferencias.apagar(c, p.usuario_id, p.chave_id, str(tid))
            except envios.ErroEnvio:   # cancelada por outra aba
                pass

    # ------------------------------------------------------------------ Nextcloud
    def _nc_cliente(c, p: Principal) -> Nextcloud:
        e = E()
        if not e.config.nextcloud_url:
            raise ErroApi(404, "integracao_desativada", "A integração com o Nextcloud não está habilitada neste servidor.")
        r = c.execute("SELECT * FROM conexoes_nextcloud WHERE usuario_id = %s", (p.usuario_id,)).fetchone()
        if r is None:
            raise ErroApi(409, "nextcloud_desconectado", "Conecte sua conta do Nextcloud primeiro.")
        senha = e.chaveiro.abrir(r["senha_app_selada"], f"nextcloud:{p.usuario_id}")
        return Nextcloud(e.config.nextcloud_url, r["login"], senha, e.config.nextcloud_timeout_s, e.transporte_nextcloud,
                         e.config.nextcloud_ca or True)

    @app.get("/api/v1/integracoes/nextcloud")
    def nextcloud_estado(p: Principal = Depends(principal)):
        e = E()
        with e.banco.conexao() as c:
            r = c.execute("SELECT login FROM conexoes_nextcloud WHERE usuario_id = %s", (p.usuario_id,)).fetchone()
        habilitado = bool(e.config.nextcloud_url)
        return {"habilitado": habilitado, "conectado": habilitado and r is not None, "url": e.config.nextcloud_url or None,
                "usuario": r["login"] if r else None, "exportar": habilitado and e.config.nextcloud_exportar}

    @app.put("/api/v1/integracoes/nextcloud/conexao")
    def nextcloud_conectar(dados: ConexaoNextcloud, p: Principal = Depends(principal)):
        if p.canal != "web":
            raise SemPermissao("integracao.nextcloud.conectar", "Conectar o Nextcloud exige a interface da plataforma.")
        e = E()
        if not e.config.nextcloud_url:
            raise ErroApi(404, "integracao_desativada", "A integração com o Nextcloud não está habilitada neste servidor.")
        with Nextcloud(e.config.nextcloud_url, dados.usuario, dados.senha_app, e.config.nextcloud_timeout_s, e.transporte_nextcloud,
                       e.config.nextcloud_ca or True) as nc:
            nc.verificar()
        selada = e.chaveiro.selar(dados.senha_app, f"nextcloud:{p.usuario_id}")
        with e.banco.conexao() as c:
            _exigir_acesso_vigente(c, p)
            c.execute("""INSERT INTO conexoes_nextcloud (usuario_id, login, senha_app_selada, verificado_em) VALUES (%s, %s, %s, now())
                         ON CONFLICT (usuario_id) DO UPDATE SET login = EXCLUDED.login, senha_app_selada = EXCLUDED.senha_app_selada,
                                                                verificado_em = now()""", (p.usuario_id, dados.usuario, selada))
            _audit(c, p, "integracao.nextcloud.conectar", "usuario", p.usuario_id)
        return {"habilitado": True, "conectado": True, "url": e.config.nextcloud_url, "usuario": dados.usuario,
                "exportar": e.config.nextcloud_exportar}

    @app.delete("/api/v1/integracoes/nextcloud/conexao")
    def nextcloud_desconectar(p: Principal = Depends(principal)):
        p.exigir_escopo("arquivos:escrever", "integracao.nextcloud.desconectar")
        with E().banco.conexao() as c:
            n = c.execute("DELETE FROM conexoes_nextcloud WHERE usuario_id = %s", (p.usuario_id,)).rowcount
            if n:
                _audit(c, p, "integracao.nextcloud.desconectar", "usuario", p.usuario_id)
        return {"ok": True}

    @app.post("/api/v1/integracoes/nextcloud/itens")
    def nextcloud_itens(dados: CaminhoNextcloud, p: Principal = Depends(principal)):
        """Listagem por POST: o caminho (que pode conter nomes de clientes) não vai para a URL nem para logs de acesso."""
        p.exigir_escopo("arquivos:ler", "integracao.nextcloud.listar")
        with E().banco.conexao() as c:
            nc = _nc_cliente(c, p)
        with nc:
            caminho = caminho_seguro(dados.caminho)
            return {"caminho": caminho, "itens": nc.listar(caminho)}

    @app.post("/api/v1/integracoes/nextcloud/importar", status_code=201)
    def nextcloud_importar(dados: ImportarNextcloud, p: Principal = Depends(principal)):
        """Copia um PDF do Nextcloud para cá. Se demorar, responde 202 com a transferência: consulte-a até ela terminar."""
        p.exigir_escopo("arquivos:escrever", "integracao.nextcloud.importar")
        e = E()
        with e.banco.conexao() as c:
            nc = _nc_cliente(c, p)
        caminho = caminho_seguro(dados.caminho)

        def baixar(saida) -> str:
            with nc:
                nc.baixar(caminho, e.config.max_arquivo_bytes, saida)
            return caminho.rsplit("/", 1)[-1] or "documento.pdf"

        return _importar(p, baixar, dados.pasta, "nextcloud", dados.esperar_s)

    def _importar(p: Principal, baixar, pasta: str, origem: str, esperar_s: int) -> Response:
        """`baixar(saida)` escreve o arquivo de fora em `saida` e devolve o nome. Ele espera no disco temporário, cifrado, e é gravado
        em blocos quando chegou inteiro."""
        e, acao = E(), f"integracao.{origem}.importar"

        def conferir_espaco(tamanho: int) -> None:
            with e.banco.conexao() as c:
                envios.conferir_espaco(c, e.arm, p.organizacao_id, tamanho)

        def fazer(andamento) -> dict:
            with transferencias.Chegada(e.arm, p.usuario_id, e.config.max_arquivo_bytes, conferir_espaco, andamento) as saida:
                nome = baixar(saida)
                if not saida.tamanho:
                    raise pdf_util.ArquivoInvalido("arquivo_vazio", "O arquivo está vazio.")
                with e.transferencias.gravando, e.banco.conexao() as c, _gravando(c, p, saida.blocos(), saida.tamanho) as gravado:
                    quem = _como_esta_agora(c, p)   # baixar demora, e o acesso pode ter acabado
                    d, v = servicos.criar_documento(c, e.arm, dono_id=quem.usuario_id, nome=nome, pasta=pasta, dados=gravado, origem=origem)
                    _audit(c, quem, acao, "documento", d["id"], detalhe={"versao": str(v["id"]), "tamanho": v["tamanho"], "sha256": v["sha256"]})
                    corpo = {"id": str(d["id"]), "nome": d["nome"], "pasta": d["pasta"], "versao_atual": _versao_publica(c, v)}
                    corpo["automacao"] = _disparar_pasta(c, quem, d, v)
                    andamento.terminou(c, corpo)
                    return corpo

        return _transferir(p, acao, "importar", origem, fazer, esperar_s, status=201)

    def _enviar_copia(p: Principal, provedor: str, documento_id: str, dados: ExportarNextcloud | ExportarNuvem, aviso: str, mandar) -> Response:
        """`mandar(arquivo, tamanho, nome, andar)` leva a cópia para fora e devolve o que o provedor disse dela. O acesso e a política
        de saída são conferidos agora e de novo quando a cópia começa; durante ela, o acesso."""
        e, acao, versao_id = E(), f"integracao.{provedor}.exportar", dados.versao_id

        def acesso(c, quem: Principal):
            d = documento_do_dono(c, quem, documento_id, acao, "compartilhar")
            v = servicos.versao_atual(c, d["id"]) if not versao_id else versao_para_leitura(c, quem, versao_id, acao)
            if v is None or v["documento_id"] != d["id"]:
                raise NaoEncontrado(acao, "versao", versao_id)
            return d, v

        with e.banco.conexao() as c:
            d, v = acesso(c, p)
            if not dados.confirmar:
                raise ErroApi(409, "confirmacao_exigida", aviso)
            pol = _politica_saida(c, p, v, acao, "versao", v["id"])
            reg = e.arm.registro(c, v["blob_id"])
        versao_id, nome = str(v["id"]), servicos.nome_seguro(d["nome"])   # a que foi confirmada, mesmo que chegue outra enquanto a cópia espera
        if pol["saida_marca_dagua"] and not v["assinado"]:
            _conferir_na_memoria(reg["tamanho"])

        def fazer(andamento) -> dict:
            with e.banco.conexao() as c:
                quem = _como_esta_agora(c, p)
                acesso(c, quem)
                pol = _politica_saida(c, quem, v, acao, "versao", v["id"])
            marca = None
            if pol["saida_marca_dagua"] and not v["assinado"]:
                with _na_memoria(p, reg) as conteudo:
                    conteudo, marca = _marca_saida(pol, conteudo, v["assinado"])
                    andamento.comecou(len(conteudo), nome)
                    corpo = mandar(io.BytesIO(conteudo), len(conteudo), nome, andamento)
            else:
                marca = "nao_aplicada_assinado" if pol["saida_marca_dagua"] else None
                with e.arm.direto(reg, dono=p.usuario_id) as arquivo:
                    corpo = mandar(arquivo, reg["tamanho"], nome, andamento)
            corpo = {"ok": True, **corpo, "versao_id": str(v["id"])}
            with e.banco.conexao() as c:   # a cópia já saiu: fica na auditoria mesmo que tenha sido cancelada no último instante
                _audit(c, quem, acao, "versao", v["id"],
                       detalhe={"documento": str(d["id"]), "sha256": v["sha256"], **({"marca_dagua": marca} if marca else {})})
            with e.banco.conexao() as c:
                andamento.terminou(c, corpo)
            return corpo

        return _transferir(p, acao, "enviar", provedor, fazer, dados.esperar_s, reconferir=lambda c, p: acesso(c, _como_esta_agora(c, p)),
                           nome=nome, tamanho=reg["tamanho"])

    @app.post("/api/v1/arquivos/{documento_id}/nextcloud")
    def nextcloud_exportar(documento_id: str, dados: ExportarNextcloud, p: Principal = Depends(principal)):
        """Copia uma versão para o Nextcloud, sem sobrescrever. Se demorar, responde 202 com a transferência."""
        if p.canal == "mcp":
            raise SemPermissao("integracao.nextcloud.exportar", "Enviar arquivos ao Nextcloud exige ação do usuário na interface ou na API.")
        e = E()
        if not e.config.nextcloud_exportar:
            raise ErroApi(403, "exportacao_desativada", "O envio de arquivos ao Nextcloud está desativado neste servidor.")

        def mandar(arquivo, tamanho: int, nome: str, andar) -> dict:
            with e.banco.conexao() as c:
                nc = _nc_cliente(c, p)
            with nc:
                return {"caminho": nc.enviar(dados.pasta, nome, arquivo, tamanho, andar)}

        return _enviar_copia(p, "nextcloud", documento_id, dados, "Confirme o envio: uma cópia do arquivo será gravada no seu Nextcloud, fora do controle "
                             "de acesso e da auditoria desta plataforma.", mandar)

    # ------------------------------------------------------------------ Google Drive e Microsoft (ADR 46)
    COOKIE_FLUXO = "autospdf_oauth_"
    MENSAGENS_RETORNO = {
        "ok": "Conta do {nome} conectada. Voltando ao AutosPDF…",
        "recusada": "A autorização foi recusada na tela do {nome}. Nada foi conectado.",
        "escopo": "A conexão precisa da permissão de leitura dos arquivos. Conecte de novo e mantenha essa permissão marcada.",
        "invalida": "Não foi possível concluir a conexão. Comece de novo pelo AutosPDF, neste mesmo navegador.",
        "falha": "Não foi possível concluir a conexão com o {nome}. Tente de novo em instantes.",
    }

    def _provedor(provedor: str) -> str:
        if provedor not in nuvens.PROVEDORES:
            raise ErroApi(404, "integracao_desconhecida", "Integração desconhecida.")
        return provedor

    def _exigir_habilitado(provedor: str) -> None:
        if not nuvens.habilitado(E().config, provedor):
            raise ErroApi(404, "integracao_desativada", f"A integração com o {nuvens.PROVEDORES[provedor]} não está habilitada neste servidor.")

    def _nuvem(p: Principal, provedor: str, fn):
        e = E()
        return nuvens.executar(e.banco, e.chaveiro, e.config, e.transporte_nuvem, provedor, p.usuario_id, fn)

    def _pagina_retorno(provedor: str, resultado: str, status: int) -> Response:
        """Página simples (sem dados do provedor) que volta ao aplicativo por uma navegação do próprio site, para o cookie
        de sessão (SameSite=Strict) acompanhar."""
        conexao = resultado if resultado in ("ok", "recusada") else "erro"
        destino = html.escape(f"/?nuvem={provedor}&conexao={conexao}" + ("" if conexao != "erro" else f"&motivo={resultado}"))
        texto = html.escape(MENSAGENS_RETORNO[resultado].format(nome=nuvens.PROVEDORES[provedor]))
        corpo = ('<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8">'
                 '<meta name="viewport" content="width=device-width, initial-scale=1">'
                 f'<meta http-equiv="refresh" content="0;url={destino}"><title>AutosPDF</title>'
                 f'<link rel="stylesheet" href="/web/{versao_web}/tokens.css"><link rel="stylesheet" href="/web/{versao_web}/estilo.css"></head>'
                 f'<body><main class="retorno-nuvem"><p>{texto}</p><p><a href="{destino}">Voltar ao AutosPDF</a></p></main></body></html>')
        resp = Response(corpo, status_code=status, media_type="text/html; charset=utf-8")
        resp.delete_cookie(COOKIE_FLUXO + provedor, path=f"/api/v1/integracoes/{provedor}/retorno")
        return resp

    @app.get("/api/v1/integracoes/nuvens")
    def nuvens_estado(p: Principal = Depends(principal)):
        e = E()
        with e.banco.conexao() as c:
            linhas = {r["provedor"]: r for r in c.execute(
                "SELECT provedor, conta, escopos, invalida_em FROM conexoes_nuvem WHERE usuario_id = %s", (p.usuario_id,)).fetchall()}
        return {"provedores": [nuvens.estado_conexao(linhas.get(pv), e.config, pv) for pv in nuvens.PROVEDORES]}

    @app.post("/api/v1/integracoes/{provedor}/autorizar")
    def nuvem_autorizar(provedor: str, p: Principal = Depends(principal)):
        _provedor(provedor)
        _exigir_habilitado(provedor)
        if p.canal != "web":
            raise SemPermissao(f"integracao.{provedor}.conectar", "Conectar uma conta exige a interface da plataforma.")
        e = E()
        with e.banco.conexao() as c:
            _exigir_acesso_vigente(c, p)
            url, navegador = nuvens.iniciar(c, e.chaveiro, e.config, e.transporte_nuvem, provedor, p.usuario_id)
        resp = JSONResponse({"url": url})
        resp.set_cookie(COOKIE_FLUXO + provedor, navegador, max_age=int(nuvens.VALIDADE_FLUXO.total_seconds()), httponly=True,
                        secure=e.config.cookie_seguro, samesite="lax", path=f"/api/v1/integracoes/{provedor}/retorno")
        return resp

    @app.get("/api/v1/integracoes/{provedor}/retorno")
    def nuvem_retorno(provedor: str, request: Request, code: str | None = Query(None, max_length=4096),
                      state: str | None = Query(None, max_length=200), error: str | None = Query(None, max_length=200)):
        """Retorno do provedor. Não usa a sessão: o estado (uso único) diz quem começou e o cookie do fluxo prova que é o
        mesmo navegador. Nada do que o provedor manda é mostrado na página."""
        _provedor(provedor)
        e = E()
        with e.banco.conexao() as c:
            fluxo = nuvens.consumir(c, provedor, state)
        if fluxo is None:
            return _pagina_retorno(provedor, "invalida", 400)
        acao = f"integracao.{provedor}.conectar"
        ator = {"canal": "web", "ator_tipo": "usuario", "ator_id": fluxo["usuario_id"], "objeto_tipo": "usuario", "objeto_id": fluxo["usuario_id"]}

        def negar(motivo: str) -> None:
            with e.banco.conexao() as c:
                nuvens.abandonar(c, fluxo)
                auditoria.registrar(c, acao=acao, resultado="negado", detalhe={"motivo": motivo}, **ator)

        if error or not code:
            negar("recusada_no_provedor")
            return _pagina_retorno(provedor, "recusada", 400)
        if not nuvens.habilitado(e.config, provedor):
            negar("integracao_desativada")
            return _pagina_retorno(provedor, "falha", 400)
        try:
            nuvens.concluir(e.banco, e.chaveiro, e.config, e.transporte_nuvem, provedor, fluxo,
                            request.cookies.get(COOKIE_FLUXO + provedor), code)
        except ErroNuvem as erro:
            negar(erro.codigo)
            resultado = {"navegador_diferente": "invalida", "estado_invalido": "invalida", "escopo_insuficiente": "escopo"}.get(erro.codigo, "falha")
            return _pagina_retorno(provedor, resultado, 502 if resultado == "falha" else 400)
        with e.banco.conexao() as c:
            auditoria.registrar(c, acao=acao, resultado="sucesso", **ator)
        return _pagina_retorno(provedor, "ok", 200)

    @app.delete("/api/v1/integracoes/{provedor}/conexao")
    def nuvem_desconectar(provedor: str, p: Principal = Depends(principal)):
        _provedor(provedor)
        p.exigir_escopo("arquivos:escrever", f"integracao.{provedor}.desconectar")
        if p.canal == "mcp":
            raise SemPermissao(f"integracao.{provedor}.desconectar", "Desconectar exige ação do usuário na interface ou na API.")
        e = E()
        if nuvens.desconectar(e.banco, e.chaveiro, e.config, e.transporte_nuvem, provedor, p.usuario_id):
            with e.banco.conexao() as c:
                _audit(c, p, f"integracao.{provedor}.desconectar", "usuario", p.usuario_id)
        return {"ok": True}

    @app.post("/api/v1/integracoes/{provedor}/unidades")
    def nuvem_unidades(provedor: str, p: Principal = Depends(principal)):
        _provedor(provedor)
        p.exigir_escopo("arquivos:ler", f"integracao.{provedor}.listar")
        _exigir_habilitado(provedor)
        return {"unidades": _nuvem(p, provedor, lambda api: api.unidades())}

    @app.post("/api/v1/integracoes/{provedor}/itens")
    def nuvem_itens(provedor: str, dados: LocalNuvem, p: Principal = Depends(principal)):
        """Listagem por POST: identificadores de pastas não vão para a URL nem para logs de acesso."""
        _provedor(provedor)
        p.exigir_escopo("arquivos:ler", f"integracao.{provedor}.listar")
        _exigir_habilitado(provedor)
        nuvem.validar_id(dados.unidade, provedor)
        nuvem.validar_id(dados.pasta, provedor)
        return {"itens": _nuvem(p, provedor, lambda api: api.listar(dados.unidade, dados.pasta))}

    @app.post("/api/v1/integracoes/{provedor}/importar", status_code=201)
    def nuvem_importar(provedor: str, dados: ImportarNuvem, p: Principal = Depends(principal)):
        _provedor(provedor)
        acao = f"integracao.{provedor}.importar"
        p.exigir_escopo("arquivos:escrever", acao)
        _exigir_habilitado(provedor)
        nuvem.validar_id(dados.unidade, provedor)
        nuvem.validar_id(dados.arquivo, provedor, opcional=False)
        e = E()

        def baixar(saida) -> str:
            return servicos.nome_seguro(_nuvem(p, provedor, lambda api: api.baixar(dados.unidade, dados.arquivo, e.config.max_arquivo_bytes, saida)))

        return _importar(p, baixar, dados.pasta, provedor, dados.esperar_s)

    @app.post("/api/v1/arquivos/{documento_id}/nuvem/{provedor}")
    def nuvem_exportar(documento_id: str, provedor: str, dados: ExportarNuvem, p: Principal = Depends(principal)):
        _provedor(provedor)
        acao = f"integracao.{provedor}.exportar"
        nome_provedor = nuvens.PROVEDORES[provedor]
        if p.canal == "mcp":
            raise SemPermissao(acao, "Enviar arquivos para fora exige ação do usuário na interface ou na API.")
        _exigir_habilitado(provedor)
        e = E()
        if not nuvens.exportar_ligado(e.config, provedor):
            raise ErroApi(403, "exportacao_desativada", f"O envio de arquivos ao {nome_provedor} está desativado neste servidor.")
        nuvem.validar_id(dados.unidade, provedor)
        nuvem.validar_id(dados.pasta, provedor)

        def mandar(arquivo, tamanho: int, nome: str, andar) -> dict:
            if nuvens.escrita(e.banco, provedor, p.usuario_id) is False:
                raise ErroApi(409, "nuvem_sem_escrita", "Sua conexão não permite enviar arquivos. Desconecte e conecte a conta de novo.")
            return _nuvem(p, provedor, lambda api: api.enviar(dados.unidade, dados.pasta, nome, arquivo, tamanho, andar))

        return _enviar_copia(p, provedor, documento_id, dados, f"Confirme o envio: uma cópia do arquivo será gravada na sua conta do {nome_provedor}, "
                             "fora do controle de acesso e da auditoria desta plataforma.", mandar)

    # ------------------------------------------------------------------ compartilhamentos
    def _listar_compart(c, documento_id) -> list[dict]:
        rs = c.execute(
            """SELECT c.*, u.nome AS usuario_nome, e.nome AS equipe_nome FROM compartilhamentos c
                 LEFT JOIN usuarios u ON u.id = c.alvo_usuario_id LEFT JOIN equipes e ON e.id = c.alvo_equipe_id
                WHERE c.documento_id = %s ORDER BY c.criado_em DESC""", (documento_id,)).fetchall()
        # Quantas vezes cada link foi baixado e a última: o que a auditoria ainda guarda (a retenção remove os registros antigos).
        baixados = {r["objeto_id"]: r for r in c.execute(
            """SELECT objeto_id, count(*) AS n, max(em) AS ultimo FROM auditoria
                WHERE acao = 'link.baixar' AND resultado = 'sucesso' AND objeto_id = ANY(%s) GROUP BY objeto_id""",
            ([str(r["id"]) for r in rs if r["tipo"] == "link"],)).fetchall()}

        def acessos(r) -> dict:
            if r["tipo"] != "link":
                return {}
            x = baixados.get(str(r["id"]))
            return {"baixado": x["n"] if x else 0, "ultimo_download": x["ultimo"].isoformat() if x else None}

        return [{**acessos(r), "id": str(r["id"]), "tipo": r["tipo"], "alvo": r["usuario_nome"] or r["equipe_nome"] or "link", "papel": r["papel"],
                 "ativo": r["revogado_em"] is None and (r["expira_em"] is None or r["expira_em"] > datetime.now(timezone.utc)),
                 "versao_id": str(r["versao_id"]) if r["versao_id"] else None,
                 "expira_em": r["expira_em"].isoformat() if r["expira_em"] else None,
                 "revogado_em": r["revogado_em"].isoformat() if r["revogado_em"] else None} for r in rs]

    @app.get("/api/v1/arquivos/{documento_id}/compartilhamentos")
    def listar_compart(documento_id: str, p: Principal = Depends(principal)):
        with E().banco.conexao() as c:
            d = documento_do_dono(c, p, documento_id, "compartilhamento.listar", "compartilhar")
            return {"compartilhamentos": _listar_compart(c, d["id"])}

    @app.post("/api/v1/arquivos/{documento_id}/compartilhamentos", status_code=201)
    def compartilhar(documento_id: str, dados: PedidoCompartilhamento, p: Principal = Depends(principal)):
        if p.canal == "mcp":
            raise SemPermissao("compartilhamento.criar", "Compartilhar exige ação do usuário na interface ou na API.")
        e = E()
        with e.banco.conexao() as c:
            d = documento_do_dono(c, p, documento_id, "compartilhamento.criar", "compartilhar")
            if dados.tipo == "link" and dados.papel not in (None, "leitor"):
                raise ErroApi(422, "papel_invalido", "Link externo dá só leitura: escolha Leitor ou compartilhe com uma pessoa ou equipe.")
            papel = "leitor" if dados.tipo == "link" else (dados.papel or "comentarista")
            v = servicos.versao_atual(c, d["id"])
            ver = servicos.verificacao_vigente(c, v)
            estado_ver = ver["estado"] if ver else "nao_verificada"
            if dados.tipo == "link":
                if (config.exigir_verificacao_link or politicas.ler(c)["saida_exigir_verificacao"]) and estado_ver != "sem_indicios":
                    _audit_isolado(p, "compartilhamento.criar", "documento", d["id"], "negado", {"tipo": "link", "verificacao": estado_ver})
                    raise ErroApi(409, "verificacao_exigida",
                                  "Links externos só podem ser criados para a versão atual verificada “sem indícios” de falha de tarja. "
                                  f"Situação atual: {_rotulo_verificacao(estado_ver)}.", {"verificacao": estado_ver})
            elif estado_ver != "sem_indicios" and not dados.confirmar_sem_verificacao:
                raise ErroApi(409, "verificacao_recomendada",
                              f"A versão atual está com verificação de tarjas: {_rotulo_verificacao(estado_ver)}. "
                              "Verifique antes de compartilhar ou confirme que deseja compartilhar assim mesmo.", {"verificacao": estado_ver})
            alvo_u = alvo_e = link_hash = None
            token = None
            if dados.tipo == "usuario":
                alvo = c.execute("SELECT id, ativo, organizacao_id FROM usuarios WHERE id::text = %s", (dados.alvo_id or "",)).fetchone()
                if alvo is not None and alvo["organizacao_id"] != d["organizacao_id"]:
                    raise NaoEncontrado("compartilhamento.criar", "usuario", dados.alvo_id, "outra_organizacao")
                if alvo is None or not alvo["ativo"] or alvo["id"] == p.usuario_id:
                    raise ErroApi(422, "alvo_invalido", "Escolha outro usuário ativo.")
                alvo_u = alvo["id"]
                ja = c.execute("""SELECT id FROM compartilhamentos WHERE documento_id = %s AND alvo_usuario_id = %s AND revogado_em IS NULL
                                  AND (expira_em IS NULL OR expira_em > now())""", (d["id"], alvo_u)).fetchone()
                if ja:
                    raise ErroApi(409, "ja_compartilhado", "O arquivo já está compartilhado com este usuário.")
            elif dados.tipo == "equipe":
                alvo = c.execute("SELECT id, organizacao_id FROM equipes WHERE id::text = %s", (dados.alvo_id or "",)).fetchone()
                if alvo is not None and alvo["organizacao_id"] != d["organizacao_id"]:
                    raise NaoEncontrado("compartilhamento.criar", "equipe", dados.alvo_id, "outra_organizacao")
                if alvo is None:
                    raise ErroApi(422, "alvo_invalido", "Equipe inexistente.")
                alvo_e = alvo["id"]
            else:
                token = seguranca.novo_token()
                link_hash = seguranca.hash_token(token)
            horas = dados.expira_em_horas or (72 if dados.tipo == "link" else None)
            cid = uuid.uuid4()
            _exigir_acesso_vigente(c, p)
            c.execute(
                """INSERT INTO compartilhamentos (id, documento_id, tipo, alvo_usuario_id, alvo_equipe_id, link_hash, versao_id, expira_em,
                                                  criado_por, papel)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, CASE WHEN %s::int IS NULL THEN NULL ELSE now() + make_interval(hours => %s::int) END, %s, %s)""",
                (cid, d["id"], dados.tipo, alvo_u, alvo_e, link_hash, v["id"] if dados.tipo == "link" else None, horas, horas, p.usuario_id,
                 papel))
            _audit(c, p, "compartilhamento.criar", "documento", d["id"],
                   detalhe={"compartilhamento": str(cid), "tipo": dados.tipo, "alvo": str(alvo_u or alvo_e or "link"), "papel": papel,
                            "verificacao": estado_ver, "confirmado_sem_verificacao": bool(dados.confirmar_sem_verificacao and estado_ver != "sem_indicios")})
            notificacoes.do_compartilhamento(c, config, autor_id=p.usuario_id, usuario_id=alvo_u, equipe_id=alvo_e)
        corpo = {"id": str(cid), "tipo": dados.tipo, "papel": papel}
        if token:
            corpo["url"] = f"{config.url_publica}/l/{token}"
            corpo["aviso"] = "Guarde este endereço: ele não será exibido novamente."
        return corpo

    @app.delete("/api/v1/compartilhamentos/{compartilhamento_id}")
    def revogar(compartilhamento_id: str, p: Principal = Depends(principal)):
        p.exigir_escopo("compartilhar", "compartilhamento.revogar")
        with E().banco.conexao() as c:
            r = c.execute(
                """SELECT c.id, c.documento_id FROM compartilhamentos c JOIN documentos d ON d.id = c.documento_id
                    WHERE c.id::text = %s AND d.dono_id = %s""", (compartilhamento_id, p.usuario_id)).fetchone()
            if r is None:
                raise NaoEncontrado("compartilhamento.revogar", "compartilhamento", compartilhamento_id)
            c.execute("UPDATE compartilhamentos SET revogado_em = coalesce(revogado_em, now()) WHERE id = %s", (r["id"],))
            _audit(c, p, "compartilhamento.revogar", "documento", r["documento_id"], detalhe={"compartilhamento": str(r["id"])})
        return {"ok": True}

    @app.patch("/api/v1/compartilhamentos/{compartilhamento_id}")
    def alterar_papel(compartilhamento_id: str, dados: AlteraCompartilhamento, p: Principal = Depends(principal)):
        """Só o dono muda o papel de um acesso ativo; vale na próxima requisição de quem recebeu."""
        if p.canal == "mcp":
            raise SemPermissao("compartilhamento.alterar", "Mudar acessos exige ação do usuário na interface ou na API.")
        p.exigir_escopo("compartilhar", "compartilhamento.alterar")
        with E().banco.conexao() as c:
            r = c.execute(
                """SELECT c.id, c.documento_id, c.tipo, c.papel, c.revogado_em, c.expira_em FROM compartilhamentos c
                     JOIN documentos d ON d.id = c.documento_id
                    WHERE c.id::text = %s AND d.dono_id = %s AND d.excluido_em IS NULL""", (compartilhamento_id, p.usuario_id)).fetchone()
            if r is None:
                raise NaoEncontrado("compartilhamento.alterar", "compartilhamento", compartilhamento_id)
            if r["tipo"] == "link" and dados.papel != "leitor":
                raise ErroApi(422, "papel_invalido", "Link externo dá só leitura.")
            if r["revogado_em"] is not None or (r["expira_em"] is not None and r["expira_em"] <= datetime.now(timezone.utc)):
                raise ErroApi(409, "compartilhamento_inativo", "Este acesso já foi revogado ou expirou: compartilhe de novo.")
            c.execute("UPDATE compartilhamentos SET papel = %s WHERE id = %s", (dados.papel, r["id"]))
            _audit(c, p, "compartilhamento.alterar", "documento", r["documento_id"],
                   detalhe={"compartilhamento": str(r["id"]), "de": r["papel"], "para": dados.papel})
        return {"id": str(r["id"]), "papel": dados.papel, "rotulo": PAPEIS[dados.papel]}

    # ------------------------------------------------------------------ pedidos de assinatura (SIG-04, ADR 53)
    def _erro_pedido(ex: pedidos_assinatura.ErroPedido) -> ErroApi:
        return ErroApi(ex.status, ex.codigo, ex.mensagem)

    def _pedido_visivel(c, p: Principal, pedido_id: str, acao: str) -> dict:
        """Só quem pediu e quem foi chamado a assinar enxergam o pedido; os demais recebem 404."""
        pd = pedidos_assinatura.obter(c, pedido_id)
        if pd is None or not pedidos_assinatura.participa(c, pd, p.usuario_id):
            raise NaoEncontrado(acao, "pedido_assinatura", pedido_id)
        return pd

    @app.post("/api/v1/arquivos/{documento_id}/pedidos-assinatura", status_code=201)
    def pedir_assinaturas(documento_id: str, dados: NovoPedidoAssinatura, p: Principal = Depends(principal)):
        if p.canal == "mcp":
            raise SemPermissao("pedido_assinatura.criar", "Pedir assinaturas exige ação do usuário na interface ou na API.")
        e = E()
        with e.banco.conexao() as c:
            d = documento_do_dono(c, p, documento_id, "pedido_assinatura.criar", "compartilhar")
            v = servicos.versao_atual(c, d["id"])
            ids: list[uuid.UUID] = []
            for alvo in dados.signatarios:
                u = c.execute("SELECT id, ativo, organizacao_id FROM usuarios WHERE id::text = %s", (alvo,)).fetchone()
                if u is not None and u["organizacao_id"] != d["organizacao_id"]:
                    raise NaoEncontrado("pedido_assinatura.criar", "usuario", alvo, "outra_organizacao")
                if u is None or not u["ativo"]:
                    raise ErroApi(422, "signatario_invalido", "Escolha pessoas com conta ativa na plataforma.")
                if u["id"] in ids:
                    raise ErroApi(422, "signatario_repetido", "Cada pessoa aparece uma vez só na ordem de assinatura.")
                ids.append(u["id"])
            if c.execute("SELECT 1 FROM pedidos_assinatura WHERE documento_id = %s AND estado = 'aberto'", (d["id"],)).fetchone():
                raise ErroApi(409, "pedido_em_andamento", "Este arquivo já tem um pedido de assinatura em andamento. Conclua ou cancele antes.")
            # Quem ainda não lê o arquivo ganha acesso de leitor (aparece em "Acessos", e o dono pode revogar depois).
            novos = [u for u in ids if u != p.usuario_id and c.execute(
                f"SELECT 1 FROM documentos d WHERE d.id = %(d)s AND {PODE_LER}", {"d": d["id"], "u": u}).fetchone() is None]
            ver = servicos.verificacao_vigente(c, v)
            estado_ver = ver["estado"] if ver else "nao_verificada"
            if novos and estado_ver != "sem_indicios" and not dados.confirmar_sem_verificacao:
                raise ErroApi(409, "verificacao_recomendada",
                              f"A versão atual está com verificação de tarjas: {_rotulo_verificacao(estado_ver)}. Quem ainda não tem acesso "
                              "passa a ler o arquivo para assinar. Verifique antes ou confirme que deseja seguir assim mesmo.",
                              {"verificacao": estado_ver})
            for u in novos:
                c.execute("""INSERT INTO compartilhamentos (id, documento_id, tipo, alvo_usuario_id, criado_por, papel)
                             VALUES (%s, %s, 'usuario', %s, %s, 'leitor')""", (uuid.uuid4(), d["id"], u, p.usuario_id))
            pid = pedidos_assinatura.criar(c, e.chaveiro, documento_id=d["id"], versao_id=v["id"], criado_por=p.usuario_id,
                                           signatarios=ids, mensagem=dados.mensagem.strip(), prazo_dias=dados.prazo_dias)
            _audit(c, p, "pedido_assinatura.criar", "documento", d["id"],
                   detalhe={"pedido": str(pid), "signatarios": [str(u) for u in ids], "acessos_criados": len(novos),
                            "prazo_dias": dados.prazo_dias, "verificacao": estado_ver})
            notificacoes.do_pedido(c, config, {"id": pid, "criado_por": p.usuario_id}, "aberto", p.usuario_id)
            pd = pedidos_assinatura.listar(c, p.usuario_id, documento_id=d["id"])[0]
            return pedidos_assinatura.publico(c, e.chaveiro, pd, p.usuario_id)

    @app.get("/api/v1/pedidos-assinatura")
    def listar_pedidos(tipo: str = Query("todos", pattern="^(todos|enviados|recebidos)$"), p: Principal = Depends(principal)):
        p.exigir_escopo("arquivos:ler", "pedido_assinatura.listar")
        e = E()
        with e.banco.conexao() as c:
            itens = [pedidos_assinatura.publico(c, e.chaveiro, x, p.usuario_id) for x in pedidos_assinatura.listar(c, p.usuario_id, tipo=tipo)]
        return {"pedidos": itens, "na_minha_vez": sum(1 for x in itens if x["minha_vez"])}

    @app.get("/api/v1/arquivos/{documento_id}/pedidos-assinatura")
    def pedidos_do_arquivo(documento_id: str, p: Principal = Depends(principal)):
        e = E()
        with e.banco.conexao() as c:
            d = documento_para_leitura(c, p, documento_id, "pedido_assinatura.listar")
            # o dono vê todos os pedidos do arquivo; quem recebeu, só aqueles de que participa
            linhas = pedidos_assinatura.listar(c, p.usuario_id, documento_id=d["id"]) if not d["sou_dono"] else c.execute(
                """SELECT p.*, d.nome AS documento_nome, d.excluido_em AS documento_excluido_em, u.nome AS criador_nome
                     FROM pedidos_assinatura p JOIN documentos d ON d.id = p.documento_id JOIN usuarios u ON u.id = p.criado_por
                    WHERE p.documento_id = %s ORDER BY p.criado_em DESC""", (d["id"],)).fetchall()
            return {"pedidos": [pedidos_assinatura.publico(c, e.chaveiro, x, p.usuario_id) for x in linhas]}

    @app.get("/api/v1/pedidos-assinatura/{pedido_id}")
    def ver_pedido(pedido_id: str, p: Principal = Depends(principal)):
        p.exigir_escopo("arquivos:ler", "pedido_assinatura.ler")
        e = E()
        with e.banco.conexao() as c:
            pd = _pedido_visivel(c, p, pedido_id, "pedido_assinatura.ler")
            pd = next(x for x in pedidos_assinatura.listar(c, p.usuario_id) if x["id"] == pd["id"])
            return pedidos_assinatura.publico(c, e.chaveiro, pd, p.usuario_id)

    @app.post("/api/v1/pedidos-assinatura/{pedido_id}/assinar", status_code=202)
    def assinar_pedido(pedido_id: str, dados: AssinarPedido, p: Principal = Depends(principal)):
        """Assina na sua vez, com o seu certificado. Vira a versão seguinte do documento quando o trabalho termina e a
        conferência confirma que as assinaturas anteriores continuam íntegras."""
        parametros = {k: v for k, v in dados.parametros.items() if k != "destino"} | {"destino": "nova_versao"}
        op, params = _validar_pedido(p, "assinar_certificado", parametros, 1)
        with E().banco.conexao() as c:
            pd = _pedido_visivel(c, p, pedido_id, "pedido_assinatura.assinar")
            try:
                pd = pedidos_assinatura.conferir_vez(c, pd["id"], p.usuario_id, pd["versao_atual_id"])
            except pedidos_assinatura.ErroPedido as ex:
                raise _erro_pedido(ex) from None
            vez = pedidos_assinatura.na_vez(c, pd["id"])
            if vez["trabalho_id"] and c.execute("SELECT 1 FROM trabalhos WHERE id = %s AND estado IN ('pendente', 'executando')",
                                                (vez["trabalho_id"],)).fetchone():
                raise ErroApi(409, "assinatura_em_andamento", "A sua assinatura deste pedido já está sendo processada.")
            params["_pedido_assinatura"] = str(pd["id"])
            t = _enfileirar_pedido(c, p, op, params, [str(pd["versao_atual_id"])])
            c.execute("UPDATE pedido_signatarios SET trabalho_id = %s, atualizado_em = now() WHERE pedido_id = %s AND ordem = %s",
                      (t["id"], pd["id"], vez["ordem"]))
        return trabalhos.publico(t)

    @app.post("/api/v1/pedidos-assinatura/{pedido_id}/recusar")
    def recusar_pedido(pedido_id: str, dados: RecusarPedido, p: Principal = Depends(principal)):
        if p.canal == "mcp":
            raise SemPermissao("pedido_assinatura.recusar", "Recusar exige ação do usuário na interface ou na API.")
        p.exigir_escopo("operacoes:executar", "pedido_assinatura.recusar")
        e = E()
        with e.banco.conexao() as c:
            pd = _pedido_visivel(c, p, pedido_id, "pedido_assinatura.recusar")
            try:
                pd = pedidos_assinatura.conferir_vez(c, pd["id"], p.usuario_id, pd["versao_atual_id"])
            except pedidos_assinatura.ErroPedido as ex:
                raise _erro_pedido(ex) from None
            pedidos_assinatura.recusar(c, e.chaveiro, pd, p.usuario_id, dados.motivo.strip())
            _audit(c, p, "pedido_assinatura.recusar", "documento", pd["documento_id"], detalhe={"pedido": str(pd["id"])})
            notificacoes.do_pedido(c, config, pd, "recusado", p.usuario_id)
        return {"id": str(pd["id"]), "estado": "recusado"}

    @app.post("/api/v1/pedidos-assinatura/{pedido_id}/cancelar")
    def cancelar_pedido(pedido_id: str, p: Principal = Depends(principal)):
        if p.canal == "mcp":
            raise SemPermissao("pedido_assinatura.cancelar", "Cancelar exige ação do usuário na interface ou na API.")
        p.exigir_escopo("compartilhar", "pedido_assinatura.cancelar")
        with E().banco.conexao() as c:
            pd = pedidos_assinatura.obter(c, pedido_id, travar=True)
            if pd is None or pd["criado_por"] != p.usuario_id:
                raise NaoEncontrado("pedido_assinatura.cancelar", "pedido_assinatura", pedido_id)
            if pd["estado"] != "aberto":
                raise ErroApi(409, "pedido_encerrado", "Este pedido já foi encerrado.")
            pedidos_assinatura.cancelar(c, pd["id"])
            _audit(c, p, "pedido_assinatura.cancelar", "documento", pd["documento_id"], detalhe={"pedido": str(pd["id"])})
        return {"id": str(pd["id"]), "estado": "cancelado"}

    @app.get("/l/{token}")
    def link_publico(token: str, request: Request):
        e = E()
        with e.banco.conexao() as c:
            r = c.execute(
                """SELECT c.*, d.nome, d.excluido_em, v.blob_id, v.sha256, v.assinado, u.ativo AS dono_ativo FROM compartilhamentos c
                     JOIN documentos d ON d.id = c.documento_id JOIN versoes v ON v.id = c.versao_id JOIN usuarios u ON u.id = d.dono_id
                    WHERE c.link_hash = %s AND c.tipo = 'link'""", (seguranca.hash_token(token[:200]),)).fetchone()
            valido = (r is not None and r["revogado_em"] is None and r["excluido_em"] is None and r["dono_ativo"]
                      and (r["expira_em"] is None or r["expira_em"] > datetime.now(timezone.utc)))
            pol = politicas.ler(c)
            if valido and (config.exigir_verificacao_link or pol["saida_exigir_verificacao"]):
                ver = servicos.verificacao_vigente(c, {"id": r["versao_id"], "sha256": r["sha256"]})
                valido = ver is not None and ver["estado"] == "sem_indicios"
            if not valido:
                soma = e.negacoes_anonimas.anotar(request.client.host if request.client else None, "link.baixar")
                if soma is not None:
                    auditoria.registrar(c, acao="link.baixar", resultado="negado", canal="link", ator_tipo="anonimo",
                                        objeto_tipo="compartilhamento", objeto_id=r["id"] if r and not soma else None, detalhe=soma or None)
                return _erro(404, "nao_encontrado", "Link inexistente, expirado ou revogado.")
            reg = e.arm.registro(c, r["blob_id"])
        dono = f"link:{r['id']}"   # o endereço circula: quem o tem divide um lugar só
        if pol["saida_marca_dagua"] and not r["assinado"]:
            _conferir_na_memoria(reg["tamanho"])
            try:
                with e.memoria.reservar(2 * reg["tamanho"], dono):
                    marcado, marca = _marca_saida(pol, e.arm.carregar(reg), False)
                    dados = e.arm.reter(marcado, dono)
                    del marcado
            except (ErroNucleo, pdf_util.ArquivoInvalido):
                # política ligada e marca impossível agora: falha fechada, a cópia sem marca não sai
                return _erro(503, "politica_saida", "Não foi possível preparar a cópia agora. Tente de novo em instantes.")
        else:
            marca = _marca_saida(pol, b"", r["assinado"])[1]
            dados = e.arm.abrir(reg, dono=dono)
        with e.banco.conexao() as c:
            auditoria.registrar(c, acao="link.baixar", resultado="sucesso", canal="link", ator_tipo="anonimo",
                                objeto_tipo="compartilhamento", objeto_id=r["id"], detalhe={"marca_dagua": marca} if marca else None)
        return _pdf(dados, r["nome"])

    # ------------------------------------------------------------------ operações e trabalhos
    @app.get("/api/v1/operacoes")
    def operacoes(p: Principal = Depends(principal)):
        ops = catalogo.catalogo_publico(E().tem)
        for o in ops:
            o["disponivel"] = _disponivel(o["id"], o["componente"])
            o["ajuda"] = AJUDA[o["id"]]
        return {"operacoes": ops}

    def _disponivel(op_id: str, componente: str) -> bool:
        if componente == "pdfcraft" and config.pdfcraft_modo == "desligado":
            return False
        if (risco := catalogo.OPERACOES[op_id].risco) and not riscos.permitido(config, risco):
            return False
        if op_id == "carimbo_tempo" and not config.tsa_url:
            return False
        if op_id == "assinar_token" and not config.url_assinador:
            return False
        return True

    def _conferir_certificado(p: Principal, params: dict) -> None:
        """Dono, validade, bloqueio e senha conferidos ANTES de enfileirar. A contagem de senhas erradas é gravada numa
        transação própria, que confirma mesmo quando o pedido é recusado. A leitura do arquivo fica entre duas transações."""
        erro: Exception | None = None
        material = b""
        with E().banco.conexao() as c:
            r = certificados.do_usuario(c, p.usuario_id, params["certificado"], travar=True)
            if r is None:
                erro = NaoEncontrado("certificado.usar", "certificado", params["certificado"])
            else:
                try:
                    material = certificados.reservar_uso(c, E().chaveiro, r)
                except certificados.ErroCertificado as ex:
                    erro = ex
                    _audit(c, p, "certificado.usar", "certificado", r["id"], "negado", detalhe={"motivo": ex.codigo})
        if erro is not None:
            raise erro
        try:
            certificados.conferir_senha(r, material, params.get("senha_certificado") or "")
        except certificados.ErroCertificado as ex:
            erro = ex
        with E().banco.conexao() as c:
            certificados.concluir_uso(c, r, erro.codigo if erro else None)
            if erro:
                _audit(c, p, "certificado.usar", "certificado", r["id"], "negado", detalhe={"motivo": erro.codigo})
        if erro is not None:
            raise erro

    def _validar_pedido(p: Principal, op_id: str, parametros: dict, n_entradas: int) -> tuple[catalogo.Operacao, dict]:
        op = catalogo.OPERACOES.get(op_id)
        if op is None:
            raise ErroApi(404, "operacao_desconhecida", "Operação inexistente.")
        p.exigir_escopo(op.permissao, f"operacao.{op_id}")
        if op_id == "renomear_pelo_titulo":   # muda o arquivo existente, sem gerar outro
            p.exigir_escopo("arquivos:escrever", f"operacao.{op_id}")
        if not op.canais:
            raise SemPermissao(f"operacao.{op_id}", f"“{op.nome}” não é pedida direto: ela faz parte de outra função da plataforma.")
        if p.canal not in op.canais:
            raise SemPermissao(f"operacao.{op_id}", f"“{op.nome}” exige ação do próprio usuário na interface ou na API; "
                                                     "não pode ser pedida por assistente ou integração de IA.")
        if op_id == "carimbo_tempo" and not config.tsa_url:
            raise ErroApi(409, "funcao_desativada", "O carimbo de tempo está desligado neste servidor: a administração ainda não "
                                                    "configurou uma autoridade de tempo (AUTOSPDF_TSA_URL).")
        if op_id == "assinar_token" and not config.url_assinador:
            raise ErroApi(409, "funcao_desativada", "A assinatura com o token do servidor está desligada: a administração não "
                                                    "configurou o serviço do token (AUTOSPDF_URL_ASSINADOR).")
        if not (op.entradas_min <= n_entradas <= op.entradas_max):
            raise ErroApi(422, "entradas_invalidas", f"“{op.nome}” aceita de {op.entradas_min} a {op.entradas_max} arquivo(s).")
        params = catalogo.validar_parametros(op, parametros)
        if op_id == "verificar_prompts_citacoes" and n_entradas != (params["origem"] == "acervo"):
            raise ErroApi(422, "entradas_invalidas", "Selecione o arquivo a verificar." if params["origem"] == "acervo"
                          else "Para verificar um arquivo do computador ou um texto colado, não selecione arquivos da plataforma.")
        if any(x.tipo == "certificado" for x in op.parametros):
            _conferir_certificado(p, params)
        if any(x.tipo == "certificado_token" for x in op.parametros):
            with E().banco.conexao() as c:
                _token_para_usar(c, p, params["certificado_token"])
        if any(x.tipo == "automacao" for x in op.parametros):
            with E().banco.conexao() as c:
                a = automacoes.do_usuario(c, p.usuario_id, params["automacao"])
            if a is None:
                raise NaoEncontrado("automacao.executar", "automacao", params["automacao"])
            if not a["ativa"]:
                raise ErroApi(409, "automacao_desativada", "A automação está desativada. Reative-a para executar.")
        return op, params

    def _criar_trabalho(p: Principal, op_id: str, pedido: PedidoOperacao) -> dict:
        op, params = _validar_pedido(p, op_id, pedido.parametros, len(pedido.entradas))
        aceito = riscos.exigir(op.risco, pedido.aceite_riscos, permitido=riscos.permitido(E().config, op.risco), canal=p.canal) if op.risco else None
        with E().banco.conexao() as c:
            t = _enfileirar_pedido(c, p, op, params, pedido.entradas, pedido.chave_idempotencia, aceito=aceito)
        return trabalhos.publico(t)

    def _relatorio_da_leitura(c, p: Principal, params: dict, versoes: list[dict], leitura_op: str, op_id: str) -> dict:
        """A leitura é um trabalho `leitura_op` de quem pede, concluído, ainda guardado e da mesma versão. Devolve o relatório."""
        t = c.execute("SELECT * FROM trabalhos WHERE id::text = %s AND solicitante_id = %s", (params["leitura"], p.usuario_id)).fetchone()
        if t is None or t["operacao"] != leitura_op or t["estado"] != "concluido":
            raise NaoEncontrado(f"operacao.{op_id}", "trabalho", params["leitura"])
        blob = (t["resultado"] or {}).get("_relatorio_blob")
        if blob is None:
            raise _expirado()
        if [str(x) for x in t["entradas"]] != [str(v["id"]) for v in versoes]:
            raise ErroApi(422, "leitura_de_outra_versao", "Esta leitura foi feita em outra versão do arquivo. Leia o texto desta versão de novo.")
        reg = E().arm.registro(c, uuid.UUID(blob))
        # Aqui a conexão do banco está aberta: sem lugar na memória, recusa na hora em vez de esperar com ela.
        with E().memoria.reservar(limites.MEMORIA_JSON * reg["tamanho"], p.usuario_id, esperar=False):
            return json.loads(E().arm.carregar(reg))

    def _conferir_leitura_ocr(c, p: Principal, params: dict, versoes: list[dict]) -> None:
        """Cada correção aponta para uma palavra que existe na leitura. A geometria das palavras nunca vem do pedido."""
        rel = _relatorio_da_leitura(c, p, params, versoes, "ler_ocr", "aplicar_revisao_ocr")
        try:
            revisao_ocr.conferir_posicoes(revisao_ocr.leitura_do_relatorio(rel), params.get("correcoes") or [])
        except revisao_ocr.CorrecaoInvalida as ex:
            raise catalogo.ParametroInvalido(f"“Correções”: {ex}") from None

    def _conferir_leitura_paragrafos(c, p: Principal, params: dict, versoes: list[dict]) -> None:
        """Cada alteração aponta para um parágrafo editável da leitura e o mantém dentro da página. A posição nunca vem do pedido."""
        rel = _relatorio_da_leitura(c, p, params, versoes, "ler_paragrafos", "editar_paragrafos")
        try:
            paragrafos.conferir_referencias(paragrafos.leitura_do_relatorio(rel), params["edicoes"])
        except paragrafos.EdicaoInvalida as ex:
            raise catalogo.ParametroInvalido(f"“Alterações”: {ex}") from None

    def _enfileirar_pedido(c, p: Principal, op: catalogo.Operacao, params: dict, entradas: list, chave: str | None = None,
                           lote_id: uuid.UUID | None = None, aceito: riscos.Risco | None = None) -> dict:
        op_id = op.id
        e = E()
        if op.risco:   # nenhum caminho enfileira uma operação de risco sem a declaração conferida em _criar_trabalho
            if aceito is None or aceito.id != op.risco:
                raise ErroApi(422, "risco_requer_aceite", f"“{op.nome}” exige a declaração de aceite de riscos, um arquivo de cada vez.")
            params = {**params, "_risco_aceito": aceito.aceite}
        def conferir(versoes: list[dict]) -> None:
            if op.id == "aplicar_revisao_ocr":
                _conferir_leitura_ocr(c, p, params, versoes)
            if op.id == "editar_paragrafos":
                _conferir_leitura_paragrafos(c, p, params, versoes)
            if op.id in ("assinar_certificado", "assinar_token") and any(v["assinado"] for v in versoes) \
                    and not params.get("confirmar_alteracao_assinado"):
                raise ErroApi(409, "assinatura_requer_confirmacao",
                              "O arquivo já tem assinatura digital. A nova assinatura é acrescentada sem reescrever o conteúdo, e a "
                              "plataforma confere depois se as assinaturas anteriores continuam íntegras. Esta plataforma não garante "
                              "validade jurídica nem ICP-Brasil. Confirme explicitamente para prosseguir.",
                              {"versoes_assinadas": [str(v["id"]) for v in versoes if v["assinado"]]})
            if op.altera_conteudo and any(v["assinado"] for v in versoes) and not params.get("confirmar_alteracao_assinado"):
                raise ErroApi(409, "assinatura_requer_confirmacao",
                              "Pelo menos um arquivo parece ter assinatura digital. O resultado desta operação não manterá a assinatura válida "
                              "(o original continua preservado e inalterado). Esta plataforma não garante validade jurídica nem ICP-Brasil. "
                              "Confirme explicitamente para prosseguir.",
                              {"versoes_assinadas": [str(v["id"]) for v in versoes if v["assinado"]]})

        t, versoes = trabalhos.pedir(c, e.config, e.chaveiro, p, op, params, entradas, chave=chave, lote_id=lote_id, conferir=conferir)
        if aceito is not None:
            _audit(c, p, "risco.aceitar", "documento", versoes[0]["documento_id"],
                   detalhe={"aceite": aceito.aceite, "trabalho": str(t["id"]), "versao": str(versoes[0]["id"])})
        if op_id == "assinar_token":   # quem pediu, em nome de quem, com qual certificado e em qual versão
            r, papel = _token_para_usar(c, p, params["certificado_token"])
            _audit(c, p, "token.usar", "token_certificado", r["id"],
                   detalhe={"trabalho": str(t["id"]), "titular_id": str(r["titular_id"]), "papel": papel,
                            "certificado_sha256": r["sha256"][:16], "versoes": [str(v["id"]) for v in versoes],
                            "documentos": [str(v["documento_id"]) for v in versoes]})
        return t

    @app.post("/api/v1/operacoes/{op_id}", status_code=202)
    def executar(op_id: str, pedido: PedidoOperacao, p: Principal = Depends(principal)):
        return _criar_trabalho(p, op_id, pedido)

    # ------------------------------------------------------------------ comentários (DOC-07)
    @app.get("/api/v1/arquivos/{documento_id}/comentarios")
    def listar_comentarios(documento_id: str, p: Principal = Depends(principal)):
        e = E()
        with e.banco.conexao() as c:
            d = documento_para_leitura(c, p, documento_id, "comentario.listar")
            itens = [comentarios.publico(e.chaveiro, k, usuario_id=p.usuario_id, sou_dono=d["sou_dono"]) for k in comentarios.listar(c, d["id"])]
        return {"comentarios": itens}

    @app.post("/api/v1/arquivos/{documento_id}/comentarios", status_code=201)
    def comentar(documento_id: str, dados: PedidoComentario, p: Principal = Depends(principal)):
        p.exigir_escopo("comentar", "comentario.criar")
        e = E()
        with e.banco.conexao() as c:
            d = documento_para_comentar(c, p, documento_id, "comentario.criar")
            k = comentarios.criar(c, e.chaveiro, documento=d, autor_id=p.usuario_id, texto=dados.texto, versao_id=dados.versao_id,
                                  pagina=dados.pagina, resposta_a=dados.resposta_a)
            _audit(c, p, "comentario.criar", "documento", d["id"], detalhe={"comentario": str(k["id"]), "resposta": k["resposta_a"] is not None})
            notificacoes.do_comentario(c, config, k, d["dono_id"])
            k = {**k, "autor_nome": p.nome}
            return comentarios.publico(e.chaveiro, k, usuario_id=p.usuario_id, sou_dono=d["sou_dono"])

    def _comentario_alteravel(c, p: Principal, comentario_id: str, acao: str) -> tuple[dict, dict]:
        k = comentarios.obter(c, comentario_id)
        if k is None:
            raise NaoEncontrado(acao, "comentario", comentario_id)
        d = documento_para_leitura(c, p, k["documento_id"], acao)  # sem acesso ao documento: 404, como se não existisse
        return k, d

    @app.patch("/api/v1/comentarios/{comentario_id}")
    def resolver_comentario(comentario_id: str, dados: AlteraComentario, p: Principal = Depends(principal)):
        p.exigir_escopo("comentar", "comentario.resolver")
        with E().banco.conexao() as c:
            k, d = _comentario_alteravel(c, p, comentario_id, "comentario.resolver")
            if k["resposta_a"] is not None:
                raise ErroApi(422, "resposta_nao_resolve", "Resolva o comentário original, não a resposta.")
            if not (d["sou_dono"] or k["autor_id"] == p.usuario_id):
                raise SemPermissao("comentario.resolver", "Só o dono do arquivo ou o autor do comentário pode resolvê-lo.")
            c.execute("UPDATE comentarios SET resolvido_em = CASE WHEN %s THEN now() END, resolvido_por = CASE WHEN %s THEN %s::uuid END "
                      "WHERE id = %s", (dados.resolvido, dados.resolvido, p.usuario_id, k["id"]))
            _audit(c, p, "comentario.resolver", "documento", d["id"], detalhe={"comentario": str(k["id"]), "resolvido": dados.resolvido})
        return {"id": str(k["id"]), "resolvido": dados.resolvido}

    @app.delete("/api/v1/comentarios/{comentario_id}")
    def excluir_comentario(comentario_id: str, p: Principal = Depends(principal)):
        p.exigir_escopo("comentar", "comentario.excluir")
        with E().banco.conexao() as c:
            k, d = _comentario_alteravel(c, p, comentario_id, "comentario.excluir")
            if not (d["sou_dono"] or k["autor_id"] == p.usuario_id):
                raise SemPermissao("comentario.excluir", "Só o autor ou o dono do arquivo pode excluir este comentário.")
            c.execute("UPDATE comentarios SET excluido_em = now() WHERE id = %s OR resposta_a = %s", (k["id"], k["id"]))
            _audit(c, p, "comentario.excluir", "documento", d["id"], detalhe={"comentario": str(k["id"])})
        return {"excluido": True}

    # ------------------------------------------------------------------ assistente de IA (IA-01, ADR 47)
    def _ia(p: Principal, escopo: str, acao: str, confirmado: bool | None) -> ia.Contexto:
        """Assistente ligado, permissão da credencial e, com provedor externo, confirmação do envio a cada pedido
        (`confirmado` None: a rota não chama o modelo)."""
        e = E()
        cfg = e.config
        if cfg.ia_provedor not in ("local", "anthropic"):
            raise ErroApi(404, "ia_desativada", "O assistente de IA está desligado neste servidor.")
        p.exigir_escopo(escopo, acao)
        if confirmado is not None:
            if not modelo_ia.disponivel(cfg)[0]:
                raise ErroApi(503, "ia_indisponivel", "O assistente de IA não está disponível. Avise a administração.")
            if modelo_ia.externo(cfg) and not confirmado:
                raise ErroApi(409, "envio_externo_requer_confirmacao",
                              "Este assistente usa um provedor externo (Anthropic): o seu pedido e, quando for o caso, o texto das "
                              "páginas escolhidas saem do servidor do escritório para serem processados. Confirme o envio para continuar.",
                              {"provedor": "anthropic"})
        return ia.Contexto(cfg, e.transporte_ia, e.http_ia, e.resolver_ia)

    def _meta_ia(cfg) -> dict:
        return {"provedor": cfg.ia_provedor, "externo": modelo_ia.externo(cfg), "modelo": modelo_ia.nome_modelo(cfg)}

    @contextmanager
    def _para_ler(p: Principal, reg: dict):
        """O PDF para ler uma parte dele: na memória, ou de acesso direto se for maior que um pedido, com as medidas das páginas (ADR 83)."""
        if reg["tamanho"] <= config.max_upload_bytes:
            with _na_memoria(p, reg) as dados:
                yield dados, None
            return
        chave = f"paginas:{reg['sha256']}"
        info = E().cache_info.obter(chave) or _informacao(p, chave, reg, ferramentas_pdf.info_paginas, direto=True)
        with E().arm.direto(reg, dono=p.usuario_id) as arquivo:
            yield arquivo, info

    def _sem_ordem_escondida(p: Principal, acao: str, v: dict, conferencia: dict, confirmado: bool) -> list[dict]:
        """O assistente não lê ordem escondida sem a pessoa saber (ADR 92). Devolve os avisos que vão com a resposta."""
        segura = conferencia["segura"]
        if segura and not confirmado:
            paginas = sorted({n for a in segura for n in a["paginas"]})
            _audit_isolado(p, acao, "documento", v["documento_id"], "negado", {"motivo": "comando_escondido", "versao": str(v["id"]), "paginas": len(paginas)})
            onde = f"{'página' if len(paginas) == 1 else 'páginas'} {ia.intervalo(paginas)}" if paginas else "nome do arquivo"
            ha = "Há ordem para IA em texto" if any(a["ordem"] for a in segura) else "Há texto"
            raise ErroApi(409, "comando_escondido_requer_confirmacao",
                          f"{ha} que pode não aparecer para quem lê o documento ({onde}). Se você continuar, o assistente vai ler "
                          "esse texto, e a resposta pode sair errada. Confira o documento antes, com “Verificar prompts, jurisprudência e leis”.",
                          {"paginas": paginas, "avisos": segura})
        return segura + conferencia["avisos"]

    def _texto_ia(p: Principal, versao_id: str, acao: str, escolher, confirmado: bool, com_nome: bool = False) -> tuple[dict, int, tuple, list[dict]]:
        """A versão, quantas páginas ela tem, o que `escolher` tirou dos textos, que são lidos conforme ela pede, e os avisos sobre eles (e
        sobre o nome do arquivo, quando ele também vai ao modelo)."""
        e = E()
        with e.banco.conexao() as c:
            v = versao_para_leitura(c, p, versao_id, acao)
            reg = e.arm.registro(c, v["blob_id"])
        if not e.leituras_texto.acquire(timeout=30):   # um PDF pesado ocupa o processo que atende todo mundo
            raise ErroApi(503, "servidor_ocupado", "O servidor está lendo outros documentos. Tente de novo em instantes.")
        try:
            with _para_ler(p, reg) as (dados, info):   # largado antes de chamar o modelo, que pode demorar
                textos = ferramentas_pdf.Textos(dados, onde=info and info["onde"], campos=True, dicas=False, **ferramentas_pdf.LIMITES_CONSULTA)
                total, escolha = len(textos), escolher(textos)
                conferencia = guarda_ia.conferir(dados, escolha[1], v["documento_nome"] if com_nome else "")
        finally:
            e.leituras_texto.release()
        return v, total, escolha, _sem_ordem_escondida(p, acao, v, conferencia, confirmado)

    def _consultar_ia(p: Principal, acao: str, documento_id, chamada, detalhe: dict):
        """Chama o modelo dentro do limite de simultâneas, sem conexão de banco aberta. Falha do modelo vai à auditoria."""
        try:
            with E().vagas_ia.ocupar(p.usuario_id):
                return chamada()
        except ErroModelo as ex:
            _audit_isolado(p, acao, "documento", documento_id, "falha", {**detalhe, "codigo": ex.codigo})
            raise

    @app.get("/api/v1/ia")
    def ia_info(p: Principal = Depends(principal)):
        return ia.info(E().config)

    @app.post("/api/v1/ia/perguntar")
    def ia_perguntar(dados: PedidoPerguntaIA, p: Principal = Depends(principal)):
        ctx = _ia(p, "arquivos:ler", "ia.perguntar", dados.confirmar_envio_externo)
        pergunta = dados.pergunta.strip()
        if dados.modo == "pergunta" and not pergunta:
            raise ErroApi(422, "pergunta_vazia", "Escreva a pergunta.")
        v, total, (paginas, escolhidos), alertas = _texto_ia(p, dados.versao_id, "ia.perguntar", lambda textos: ia.preparar(ctx.cfg, textos, dados.paginas),
                                                             dados.confirmar_comando_escondido)
        base = {"modo": dados.modo, "versao": str(v["id"]), **_meta_ia(ctx.cfg), "paginas": len(paginas),
                "caracteres": sum(len(t) for t in escolhidos.values()), "alertas": len(alertas)}
        r = _consultar_ia(p, "ia.perguntar", v["documento_id"],
                          lambda: ia.perguntar(ctx, paginas, escolhidos, total, dados.modo, pergunta), base)
        with E().banco.conexao() as c:
            _audit(c, p, "ia.perguntar", "documento", v["documento_id"], detalhe={
                **base, "encontrado": r["encontrado"], "citacoes": len(r["citacoes"]),
                "conferidas": len(r["citacoes"]) - r["citacoes_nao_conferidas"]})
        return {**r, "externo": base["externo"], "modelo": base["modelo"], "alertas_documento": alertas}

    @app.post("/api/v1/ia/propor")
    def ia_propor(dados: PedidoPropostaIA, p: Principal = Depends(principal)):
        ctx = _ia(p, "operacoes:executar", "ia.propor", dados.confirmar_envio_externo)
        e = E()
        pedido = dados.pedido.strip()
        if not pedido:
            raise ErroApi(422, "pedido_vazio", "Descreva o que deseja fazer com o arquivo.")
        with e.banco.conexao() as c:
            v = versao_para_leitura(c, p, dados.versao_id, "ia.propor")
        base = {"versao": str(v["id"]), **_meta_ia(ctx.cfg)}
        passos, recusados, explicacao = _consultar_ia(p, "ia.propor", v["documento_id"], lambda: ia.propor(ctx, pedido), base)
        pid = expira = None
        with e.banco.conexao() as c:
            if passos:
                pid = uuid.uuid4()
                c.execute("DELETE FROM ia_propostas WHERE expira_em < now() - interval '1 day'")
                expira = c.execute(
                    "INSERT INTO ia_propostas (id, usuario_id, versao_id, passos_selado, expira_em) "
                    "VALUES (%s, %s, %s, %s, now() + %s * interval '1 minute') RETURNING expira_em",
                    (pid, p.usuario_id, v["id"], ia.selar_passos(e.chaveiro, pid, passos), ia.PRAZO_PROPOSTA_MIN)).fetchone()["expira_em"]
            _audit(c, p, "ia.propor", "documento", v["documento_id"], detalhe={
                **base, "proposta": str(pid) if pid else None, "operacoes": [x["operacao"] for x in passos],
                "recusados": [x["codigo"] for x in recusados]})
        return {"proposta_id": str(pid) if pid else None, "expira_em": expira.isoformat() if expira else None,
                "passos": ia.passos_publicos(passos), "recusados": recusados, "explicacao": explicacao,
                "externo": base["externo"], "modelo": base["modelo"]}

    @app.post("/api/v1/ia/propostas/{proposta_id}/executar", status_code=202)
    def ia_executar(proposta_id: str, dados: ExecutarPropostaIA, p: Principal = Depends(principal)):
        _ia(p, "operacoes:executar", "ia.executar", None)
        e = E()
        op = catalogo.OPERACOES["executar_proposta_ia"]
        try:
            pid = uuid.UUID(proposta_id)
        except ValueError:
            raise NaoEncontrado("ia.executar", "ia_proposta", None) from None
        with e.banco.conexao() as c:
            r = c.execute("SELECT *, expira_em < now() AS vencida FROM ia_propostas WHERE id = %s AND usuario_id = %s FOR UPDATE",
                          (pid, p.usuario_id)).fetchone()
            if r is None:
                raise NaoEncontrado("ia.executar", "ia_proposta", pid)
            if r["usada_em"] is not None:
                raise ErroApi(409, "proposta_usada", "Esta proposta já foi executada. Para repetir, peça de novo ao assistente.")
            if r["vencida"]:
                raise ErroApi(410, "proposta_expirada", f"A proposta passou do prazo de {ia.PRAZO_PROPOSTA_MIN} minutos. Peça de novo ao assistente.")
            if not dados.confirmar:
                raise ErroApi(422, "confirmacao_necessaria", "Confira os passos propostos e confirme a execução.")
            passos = ia.revalidar(ia.abrir_passos(e.chaveiro, r["id"], r["passos_selado"]))
            params = catalogo.validar_parametros(op, {"proposta": str(r["id"]), "destino": dados.destino,
                                                      "confirmar_alteracao_assinado": dados.confirmar_alteracao_assinado})
            t = _enfileirar_pedido(c, p, op, params, [str(r["versao_id"])])
            c.execute("UPDATE ia_propostas SET usada_em = now(), trabalho_id = %s WHERE id = %s", (t["id"], r["id"]))
            _audit(c, p, "ia.executar", "ia_proposta", r["id"], detalhe={
                "operacoes": [x["operacao"] for x in passos], "trabalho": str(t["id"]), "versao": str(r["versao_id"])})
        return trabalhos.publico(t)

    @app.post("/api/v1/ia/classificar")
    def ia_classificar(dados: PedidoClassificacaoIA, p: Principal = Depends(principal)):
        ctx = _ia(p, "arquivos:ler", "ia.classificar", dados.confirmar_envio_externo)
        e = E()
        v, total, (paginas, escolhidos), alertas = _texto_ia(p, dados.versao_id, "ia.classificar", ia.paginas_iniciais, dados.confirmar_comando_escondido,
                                                             com_nome=True)
        with e.banco.conexao() as c:
            pastas = [x["pasta"] for x in c.execute(
                "SELECT DISTINCT pasta FROM documentos WHERE dono_id = %s AND excluido_em IS NULL AND pasta <> '/' ORDER BY pasta LIMIT %s",
                (p.usuario_id, ia.MAX_PASTAS)).fetchall()]
        base = {"versao": str(v["id"]), **_meta_ia(ctx.cfg), "paginas": len(paginas), "pastas": len(pastas), "alertas": len(alertas)}
        r = _consultar_ia(p, "ia.classificar", v["documento_id"],
                          lambda: ia.classificar(ctx, paginas, escolhidos, total, v["documento_nome"], pastas), base)
        with e.banco.conexao() as c:
            _audit(c, p, "ia.classificar", "documento", v["documento_id"], detalhe={**base, "pasta_existente": r["pasta_existente"]})
        return {**r, "documento_id": str(v["documento_id"]), "sou_dono": bool(v["sou_dono"]), "externo": base["externo"],
                "modelo": base["modelo"], "alertas_documento": alertas}

    @app.post("/api/v1/ia/campos")
    def ia_campos(dados: PedidoCamposIA, p: Principal = Depends(principal)):
        """Campos de formulário propostos pela IA, no formato de `criar_campos`. Nada é criado (ADR 69)."""
        ctx = _ia(p, "arquivos:ler", "ia.campos", dados.confirmar_envio_externo)
        e = E()
        with e.banco.conexao() as c:
            v = versao_para_leitura(c, p, dados.versao_id, "ia.campos")
            reg = e.arm.registro(c, v["blob_id"])
        motor = e.verificador or e.pdfcraft
        if motor is None:
            raise ErroApi(503, "desativado", "A detecção de campos depende do PdfCraft, que está desativado neste servidor.")
        with _para_ler(p, reg) as (original, info):   # largado antes de chamar o modelo, que pode demorar
            grande = info is not None
            info = info or ferramentas_pdf.info_paginas(original)
            paginas = ia.ler_paginas(dados.paginas, info["paginas"])
            if len(paginas) > campos_ia.MAX_PAGINAS:
                raise ErroApi(422, "paginas_demais", f"A IA procura campos em até {campos_ia.MAX_PAGINAS} páginas por vez. Escolha um intervalo menor.")
            pdf, la = original, {n: n for n in paginas}   # `la`: da página que o PdfCraft recebe para a do documento
            if grande:
                try:
                    pdf, la = ocr_blocos.recortar_paginas(original, paginas, info["onde"]), dict(enumerate(paginas, 1))
                except ErroIntegridade:
                    raise
                except Exception:   # o pypdf lança de tudo num PDF estranho
                    raise ErroApi(422, "pdf_ilegivel", "Não foi possível separar as páginas deste PDF para ler.") from None
                if len(pdf) > config.max_upload_bytes:
                    raise ErroApi(422, "paginas_grandes", f"As páginas escolhidas somam mais de {config.max_upload_mb:.0f} MB, o máximo desta leitura. "
                                  "Escolha menos páginas de cada vez.")
            try:
                leitura = [{**x, "pagina": la[x["pagina"]]} for x in motor.ler_linhas(pdf, list(la))]
                lacunas = [{**x, "pagina": la[x["pagina"]]} for x in formularios.sugerir(pdf, motor.detectar_campos(pdf)) if x["pagina"] in la]
            except FalhaExecucao as f:
                raise ErroApi(503 if f.codigo in ("verificador_indisponivel", "verificador_ocupado", "tempo_excedido", "componente_ausente") else 422, f.codigo, f.mensagem) from None
            nomes, posicoes = formularios.existentes(original, paginas, info["onde"]) if grande else formularios.existentes(original)
            conferencia = guarda_ia.conferir(original, {x["pagina"]: "\n".join(i["texto"] for i in x["linhas"]) for x in leitura})
        del pdf, original
        alertas = _sem_ordem_escondida(p, "ia.campos", v, conferencia, dados.confirmar_comando_escondido)
        mapa = campos_ia.Mapa(leitura, lacunas, {n: tuple(v * info["unidades"].get(n, 1) for v in info["tamanhos"][n - 1]) for n in paginas}, posicoes)
        _, escolhidos = ia.preparar(ctx.cfg, [mapa.textos.get(n, "") for n in range(1, info["paginas"] + 1)], dados.paginas)
        base = {"versao": str(v["id"]), **_meta_ia(ctx.cfg), "paginas": len(paginas), "caracteres": sum(len(t) for t in escolhidos.values())}
        r = _consultar_ia(p, "ia.campos", v["documento_id"], lambda: campos_ia.propor(ctx, mapa, paginas, escolhidos, nomes), base)
        with e.banco.conexao() as c:
            _audit(c, p, "ia.campos", "documento", v["documento_id"], detalhe={**base, "campos": len(r["campos"]), "descartados": r["descartados"]})
        return {**r, "versao_id": str(v["id"]), "externo": base["externo"], "modelo": base["modelo"], "alertas_documento": alertas}

    # ------------------------------------------------------------------ automações e lotes (AUT-01, AUT-02, PRO-02)
    def _gerir_automacao(p: Principal, acao: str) -> None:
        p.exigir_escopo("operacoes:executar", acao)
        if p.canal == "mcp":  # regra permanente: só o próprio usuário cria ou altera, nunca um assistente de IA
            raise SemPermissao(acao, "Automações só podem ser criadas ou alteradas pelo próprio usuário, na interface ou na API.")

    def _auditar_aceite_assinados(c, p: Principal, r: dict, antes: str | None = None) -> None:
        if r["aceite_assinados"] and r["aceite_assinados"] != antes:
            _audit(c, p, "risco.aceitar", "automacao", r["id"], detalhe={"aceite": r["aceite_assinados"]})

    @app.get("/api/v1/automacoes")
    def listar_automacoes(p: Principal = Depends(principal)):
        p.exigir_escopo("operacoes:executar", "automacao.listar")
        with E().banco.conexao() as c:
            rs = c.execute("SELECT * FROM automacoes WHERE dono_id = %s AND removido_em IS NULL ORDER BY nome", (p.usuario_id,)).fetchall()
        return {"automacoes": [automacoes.publico(r) for r in rs], "operacoes_permitidas": automacoes.operacoes_permitidas(),
                "modelos": automacoes.modelos(lambda op: _disponivel(op, catalogo.OPERACOES[op].componente))}

    @app.post("/api/v1/automacoes", status_code=201)
    def criar_automacao(dados: PedidoAutomacao, p: Principal = Depends(principal)):
        _gerir_automacao(p, "automacao.criar")
        e = E()
        with e.banco.conexao() as c:
            r = automacoes.criar(c, e.chaveiro, p.usuario_id, dados.nome, dados.passos, dados.pasta_monitorada, dados.destino,
                                 processar_assinados=dados.processar_assinados, aceite=dados.aceite_riscos, canal=p.canal)
            _audit(c, p, "automacao.criar", "automacao", r["id"], detalhe={
                "passos": [x["operacao"] for x in r["passos"]], "monitora_pasta": r["pasta_monitorada"] is not None})
            _auditar_aceite_assinados(c, p, r)
            return automacoes.publico(r)

    @app.get("/api/v1/automacoes/{automacao_id}")
    def obter_automacao(automacao_id: str, p: Principal = Depends(principal)):
        p.exigir_escopo("operacoes:executar", "automacao.ler")
        with E().banco.conexao() as c:
            r = automacoes.do_usuario(c, p.usuario_id, automacao_id)
            if r is None:
                raise NaoEncontrado("automacao.ler", "automacao", automacao_id)
            return automacoes.publico(r)

    @app.patch("/api/v1/automacoes/{automacao_id}")
    def alterar_automacao(automacao_id: str, dados: AlteraAutomacao, p: Principal = Depends(principal)):
        _gerir_automacao(p, "automacao.alterar")
        e = E()
        with e.banco.conexao() as c:
            r = automacoes.do_usuario(c, p.usuario_id, automacao_id, travar=True)
            if r is None:
                raise NaoEncontrado("automacao.alterar", "automacao", automacao_id)
            antes = r
            r = automacoes.atualizar(c, e.chaveiro, r, nome=dados.nome, passos=dados.passos, pasta=dados.pasta_monitorada,
                                     destino=dados.destino, ativa=dados.ativa, mudar_pasta="pasta_monitorada" in dados.model_fields_set,
                                     processar_assinados=dados.processar_assinados, aceite=dados.aceite_riscos, canal=p.canal)
            _audit(c, p, "automacao.alterar", "automacao", r["id"], detalhe={"campos": sorted(dados.model_fields_set - {"aceite_riscos"})})
            _auditar_aceite_assinados(c, p, r, antes["aceite_assinados"] if antes["pasta_monitorada"] == r["pasta_monitorada"] else None)
            return automacoes.publico(r)

    @app.delete("/api/v1/automacoes/{automacao_id}")
    def remover_automacao(automacao_id: str, p: Principal = Depends(principal)):
        _gerir_automacao(p, "automacao.remover")
        with E().banco.conexao() as c:
            r = automacoes.do_usuario(c, p.usuario_id, automacao_id, travar=True)
            if r is None:
                raise NaoEncontrado("automacao.remover", "automacao", automacao_id)
            c.execute("UPDATE automacoes SET removido_em = now(), ativa = false, pasta_monitorada = NULL WHERE id = %s", (r["id"],))
            _audit(c, p, "automacao.remover", "automacao", r["id"])
        return {"removida": True}

    @app.post("/api/v1/lotes", status_code=202)
    def criar_lote(pedido: PedidoLote, p: Principal = Depends(principal)):
        """A mesma operação (ou automação) em vários arquivos: um trabalho por arquivo, todos no mesmo lote. Tudo ou nada:
        um arquivo inacessível ou assinado sem confirmação recusa o lote inteiro."""
        op, params = _validar_pedido(p, pedido.operacao, pedido.parametros, 1)
        if op.entradas_max != 1 or not (op.automatizavel or op.id == "executar_automacao") or (op.id == "recortar" and params["como"] == "area"):
            raise ErroApi(422, "operacao_sem_lote", f"“{op.nome}” não pode ser feita em lote.")
        if len(set(pedido.entradas)) != len(pedido.entradas):
            raise ErroApi(422, "entradas_repetidas", "O mesmo arquivo aparece mais de uma vez no lote.")
        lote = uuid.uuid4()
        with E().banco.conexao() as c:
            ts = [_enfileirar_pedido(c, p, op, params, [vid], lote_id=lote) for vid in pedido.entradas]
        return {"lote_id": str(lote), "total": len(ts), "trabalhos": [trabalhos.publico(t) for t in ts]}

    @app.get("/api/v1/lotes/{lote_id}")
    def obter_lote(lote_id: str, p: Principal = Depends(principal)):
        p.exigir_algum_escopo(("operacoes:executar", "arquivos:ler"), "lote.ler")
        try:
            lid = uuid.UUID(lote_id)
        except ValueError:
            raise NaoEncontrado("lote.ler", "lote", lote_id) from None
        with E().banco.conexao() as c:
            ts = c.execute("SELECT * FROM trabalhos WHERE lote_id = %s AND solicitante_id = %s ORDER BY criado_em",
                           (lid, p.usuario_id)).fetchall()
        if not ts:
            raise NaoEncontrado("lote.ler", "lote", lote_id)
        por_estado: dict[str, int] = {}
        for t in ts:
            por_estado[t["estado"]] = por_estado.get(t["estado"], 0) + 1
        return {"lote_id": lote_id, "total": len(ts), "por_estado": por_estado, "trabalhos": [trabalhos.publico(t) for t in ts]}

    @app.get("/api/v1/trabalhos")
    def listar_trabalhos(p: Principal = Depends(principal)):
        p.exigir_algum_escopo(("operacoes:executar", "arquivos:ler"), "trabalho.listar")
        with E().banco.conexao() as c:
            ts = c.execute("SELECT * FROM trabalhos WHERE solicitante_id = %s ORDER BY criado_em DESC LIMIT 100", (p.usuario_id,)).fetchall()
        return {"trabalhos": [trabalhos.publico(t) for t in ts]}

    @app.get("/api/v1/trabalhos/{trabalho_id}")
    def obter_trabalho(trabalho_id: str, p: Principal = Depends(principal)):
        p.exigir_algum_escopo(("operacoes:executar", "arquivos:ler"), "trabalho.ler")
        with E().banco.conexao() as c:
            t = c.execute("SELECT * FROM trabalhos WHERE id::text = %s AND solicitante_id = %s", (trabalho_id, p.usuario_id)).fetchone()
        if t is None:
            raise NaoEncontrado("trabalho.ler", "trabalho", trabalho_id)
        return trabalhos.publico(t)

    def _expirado() -> ErroApi:
        return ErroApi(410, "resultado_expirado", f"Este resultado expirou: os resultados ficam guardados por "
                       f"{config.retencao_resultados_dias} dias. Execute a ferramenta de novo para gerar outro.")

    def _conferir_leitura(c, p: Principal, t: dict, acao: str) -> None:
        """Quem lê um resultado precisa poder ler TODAS as entradas. Sem entrada (arquivo do computador, texto colado) não há versão para
        conferir: vale a permissão de ler arquivos, que só a chave que fez o próprio pedido dispensa."""
        if not t["entradas"] and (p.chave_id is None or p.chave_id != t["chave_id"]):
            p.exigir_escopo("arquivos:ler", acao)
        for vid in t["entradas"]:
            versao_para_leitura(c, p, str(vid), acao)

    @app.get("/api/v1/trabalhos/{trabalho_id}/relatorio")
    def relatorio_trabalho(trabalho_id: str, p: Principal = Depends(principal)):
        """Relatório completo (comparação). Só para quem pediu e enquanto ainda puder ler TODAS as entradas."""
        e = E()
        with e.banco.conexao() as c:
            t = c.execute("SELECT * FROM trabalhos WHERE id::text = %s AND solicitante_id = %s", (trabalho_id, p.usuario_id)).fetchone()
            blob = (t["resultado"] or {}).get("_relatorio_blob") if t and t["estado"] == "concluido" else None
            if blob is None and t is not None and (t["resultado"] or {}).get("expirado_em"):
                raise _expirado()
            if blob is None:
                raise NaoEncontrado("trabalho.relatorio", "trabalho", trabalho_id)
            _conferir_leitura(c, p, t, "trabalho.relatorio")
            reg = e.arm.registro(c, uuid.UUID(blob))
        conteudo = e.arm.abrir(reg, dono=p.usuario_id)
        with e.banco.conexao() as c:
            _audit(c, p, "trabalho.relatorio", "trabalho", t["id"])
        return _resposta(conteudo, "application/json", {"Cache-Control": "no-store"})

    @app.get("/api/v1/trabalhos/{trabalho_id}/arquivo")
    def arquivo_trabalho(trabalho_id: str, conferir: bool = False, p: Principal = Depends(principal)):
        """Resultado de exportação (imagens, DOCX, TXT...). Só para quem pediu e enquanto ainda puder ler TODAS as entradas.
        Sempre como anexo, com tipo conferido pelos bytes no trabalhador e sem permissão de execução no navegador."""
        e = E()
        with e.banco.conexao() as c:
            t = c.execute("SELECT * FROM trabalhos WHERE id::text = %s AND solicitante_id = %s", (trabalho_id, p.usuario_id)).fetchone()
            res = (t["resultado"] or {}) if t and t["estado"] == "concluido" else {}
            blob, info = res.get("_arquivo_blob"), res.get("arquivo") or {}
            if blob is None and res.get("expirado_em"):
                raise _expirado()
            if blob is None or info.get("tipo") not in _TIPOS_EXPORTADOS:
                raise NaoEncontrado("trabalho.arquivo", "trabalho", trabalho_id)
            _conferir_leitura(c, p, t, "trabalho.arquivo")
            reg = e.arm.registro(c, uuid.UUID(blob))
        if conferir:
            return _pode_baixar(reg["tamanho"])
        conteudo = e.arm.abrir(reg, dono=p.usuario_id)
        with e.banco.conexao() as c:
            _audit(c, p, "trabalho.arquivo", "trabalho", t["id"])
        return _download(conteudo, info.get("nome"), info["tipo"])

    @app.post("/api/v1/trabalhos/{trabalho_id}/cancelar")
    def cancelar(trabalho_id: str, p: Principal = Depends(principal)):
        p.exigir_escopo("operacoes:executar", "trabalho.cancelar")
        with E().banco.conexao() as c:
            t = trabalhos.cancelar(c, p, trabalho_id)
            if t is None:
                raise ErroApi(409, "nao_cancelavel", "O trabalho não existe ou já terminou.")
        return trabalhos.publico(t)

    # ------------------------------------------------------------------ certificados digitais
    @app.get("/api/v1/certificados")
    def listar_certificados(p: Principal = Depends(principal)):
        if p.canal == "mcp":
            raise SemPermissao("certificado.listar", "Certificados não ficam disponíveis para assistentes de IA.")
        p.exigir_escopo("operacoes:executar", "certificado.listar")   # a lista serve para pedir a assinatura
        with E().banco.conexao() as c:
            rs = c.execute("SELECT * FROM certificados WHERE usuario_id = %s AND removido_em IS NULL ORDER BY criado_em DESC",
                           (p.usuario_id,)).fetchall()
        return {"certificados": [certificados.publico(r) for r in rs], "aviso": catalogo.AVISO_ASSINATURA}

    @app.post("/api/v1/certificados", status_code=201)
    def importar_certificado(arquivo: UploadFile = File(...), senha: str = Form(..., max_length=200),
                             apelido: str = Form("", max_length=120), p: Principal = Depends(so_sessao)):
        """Só pela interface, com login do próprio usuário. A senha confere o arquivo e é descartada."""
        dados = arquivo.file.read(certificados.MAX_BYTES + 1)
        e = E()
        info = certificados.ler_pkcs12(dados, senha)
        with e.banco.conexao() as c:
            r = certificados.importar(c, e.chaveiro, usuario_id=p.usuario_id, apelido=apelido, dados=dados, info=info)
            _audit(c, p, "certificado.importar", "certificado", r["id"],
                   detalhe={"sha256": r["sha256"], "valido_ate": r["valido_ate"].isoformat(), "autoassinado": r["autoassinado"]})
        return certificados.publico(r)

    @app.delete("/api/v1/certificados/{certificado_id}")
    def remover_certificado(certificado_id: str, p: Principal = Depends(so_sessao)):
        """Apaga o material (PKCS#12 selado); os dados públicos ficam para a auditoria."""
        with E().banco.conexao() as c:
            r = certificados.do_usuario(c, p.usuario_id, certificado_id, travar=True)
            if r is None:
                raise NaoEncontrado("certificado.remover", "certificado", certificado_id)
            c.execute("UPDATE certificados SET p12_selado = NULL, removido_em = now() WHERE id = %s", (r["id"],))
            _audit(c, p, "certificado.remover", "certificado", r["id"], detalhe={"sha256": r["sha256"]})
        return {"removido": True}

    # ------------------------------------------------------------------ token A3 do servidor (SIG-06, ADR 65)
    def _cliente_assinador() -> token_a3.ClienteAssinador:
        return token_a3.ClienteAssinador(config.url_assinador, config.extras.get("token_assinador", ""), config.timeout_assinador_s)

    def _token_para_usar(c, p: Principal, certificado_id: str) -> tuple[dict, str]:
        """Titular ou conta autorizada por ele, e certificado no prazo. Outro caso: 404 com auditoria."""
        if p.tipo != "sessao":
            raise SemPermissao("token.usar", "A assinatura com o token do servidor só pode ser pedida pela interface, com login.")
        uso = token_a3.para_usar(c, p.usuario_id, certificado_id)
        if uso is None:
            _exigir_confirmado(token_a3.do_titular(c, p.usuario_id, certificado_id))
            raise NaoEncontrado("token.usar", "token_certificado", certificado_id)
        r, papel = uso
        agora = datetime.now(timezone.utc)
        if r["valido_ate"] < agora:
            raise ErroApi(422, "certificado_expirado", "O certificado do token está vencido. Peça à administração para cadastrar o novo.")
        if r["valido_de"] > agora:
            raise ErroApi(422, "certificado_ainda_nao_valido", "O certificado do token ainda não está no período de validade.")
        return r, papel

    def _exigir_confirmado(r: dict | None) -> None:
        if r is not None and r["confirmado_em"] is None:
            raise ErroApi(409, "certificado_pendente", "O cadastro deste certificado em seu nome ainda não foi confirmado. "
                                                       "Confira-o em Conta → Certificados.")

    def _estado_assinador() -> dict:
        if not config.url_assinador:
            return {"estado": "desligado", "mensagem": "O serviço do token não está configurado neste servidor.", "certificados": []}
        try:
            return _cliente_assinador().estado()
        except token_a3.ErroToken as ex:
            return {"estado": "indisponivel" if ex.codigo == "assinador_indisponivel" else ex.codigo, "mensagem": ex.mensagem,
                    "certificados": []}

    @app.get("/api/v1/admin/token")
    def admin_token(p: Principal = Depends(admin_instalacao_na_interface)):
        """O que está no token agora (dados públicos dos certificados) e o que foi cadastrado, com titulares e autorizados."""
        bruto = _estado_assinador()
        with E().banco.conexao() as c:
            cadastrados = c.execute("""SELECT t.*, o.nome AS organizacao_nome FROM token_certificados t
                                         JOIN organizacoes o ON o.id = t.organizacao_id
                                        WHERE t.removido_em IS NULL ORDER BY t.apelido""").fetchall()
            por_sha = {r["sha256"]: r for r in cadastrados}
            no_token = []
            for x in bruto.get("certificados") or []:
                try:
                    d = token_a3.descrever(bytes.fromhex(x["der"]))
                except (ValueError, KeyError, TypeError):
                    continue
                cad = por_sha.get(d["sha256"])
                no_token.append({"sha256": d["sha256"], "titular": d["titular"], "emissor": d["emissor"],
                                 "valido_de": d["valido_de"].isoformat(), "valido_ate": d["valido_ate"].isoformat(),
                                 "expirado": d["expirado"], "algoritmo": d["algoritmo"], "autoridade": d["autoridade"],
                                 "com_chave": bool(x.get("com_chave")), "cadastrado_id": str(cad["id"]) if cad else None})
            lista = [{**token_a3.publico(c, r, com_autorizados=True), "organizacao": r["organizacao_nome"]} for r in cadastrados]
        presentes = {x["sha256"] for x in no_token}
        for x in lista:
            x["no_token"] = x["sha256"] in presentes
        return {"assinador": {"estado": bruto.get("estado"), "mensagem": bruto.get("mensagem"), "certificados": no_token},
                "cadastrados": lista, "aviso": catalogo.AVISO_TOKEN}

    @app.post("/api/v1/admin/token/certificados", status_code=201)
    def admin_token_cadastrar(dados: PedidoCadastroToken, p: Principal = Depends(admin_instalacao_na_interface)):
        """Propõe o titular de um certificado que está no token (de qualquer organização: o token é da instalação). Só vale
        depois de confirmado pelo titular, ou pelo operador do servidor quando `exige_operador` (ADR 74)."""
        sha = dados.sha256.lower()
        bruto = _cliente_assinador().estado() if config.url_assinador else {"estado": "desligado", "certificados": []}
        if bruto.get("estado") != "pronto":
            raise ErroApi(409, "token_indisponivel", bruto.get("mensagem") or "O token do servidor não está pronto.")
        achado = next((x for x in bruto.get("certificados") or [] if x.get("sha256") == sha), None)
        if achado is None:
            raise NaoEncontrado("token.cadastrar", "token_certificado", sha)
        der = bytes.fromhex(achado["der"])
        d = token_a3.descrever(der)
        if d["autoridade"] or not achado.get("com_chave"):
            raise ErroApi(422, "certificado_sem_chave", "Este certificado não tem chave privada no token (é de uma autoridade "
                                                         "certificadora ou só está guardado ali). Escolha o certificado do titular.")
        if d["expirado"]:
            raise ErroApi(422, "certificado_expirado", "Este certificado está vencido.")
        outros = [bytes.fromhex(x["der"]) for x in bruto["certificados"] if x.get("sha256") != sha]
        with E().banco.conexao() as c:
            titular = c.execute("SELECT * FROM usuarios WHERE id::text = %s AND ativo", (dados.titular_id,)).fetchone()
            if titular is None:
                raise NaoEncontrado("token.cadastrar", "usuario", dados.titular_id)
            if c.execute("SELECT 1 FROM token_certificados WHERE sha256 = %s AND removido_em IS NULL", (sha,)).fetchone():
                raise ErroApi(409, "token_ja_cadastrado", "Este certificado do token já está cadastrado.")
            r = token_a3.cadastrar(c, der=der, outros=outros, titular=titular, apelido=dados.apelido, por=p.usuario_id)
            _audit(c, p, "token.cadastrar", "token_certificado", r["id"],
                   detalhe={"certificado_sha256": sha[:16], "titular_id": str(titular["id"]), "organizacao_id": str(titular["organizacao_id"]),
                            "valido_ate": r["valido_ate"].isoformat(), "exige_operador": r["exige_operador"]})
            return token_a3.publico(c, r, com_autorizados=True)

    @app.delete("/api/v1/admin/token/certificados/{certificado_id}")
    def admin_token_remover(certificado_id: str, p: Principal = Depends(admin_instalacao_na_interface)):
        """Tira o certificado do cadastro: ninguém mais assina com ele pela plataforma (o token não muda)."""
        with E().banco.conexao() as c:
            r = c.execute("""UPDATE token_certificados SET removido_em = now() WHERE id::text = %s AND removido_em IS NULL
                             RETURNING *""", (certificado_id,)).fetchone()
            if r is None:
                raise NaoEncontrado("token.remover", "token_certificado", certificado_id)
            c.execute("UPDATE token_autorizacoes SET revogado_em = now(), revogado_por = %s WHERE certificado_id = %s AND revogado_em IS NULL",
                      (p.usuario_id, r["id"]))
            _audit(c, p, "token.remover", "token_certificado", r["id"], detalhe={"certificado_sha256": r["sha256"][:16]})
        return {"removido": True}

    @app.post("/api/v1/admin/token/liberar-tentativa")
    def admin_token_liberar(dados: PedidoLiberarTentativa, p: Principal = Depends(admin_instalacao_na_interface)):
        """Depois de trocar o PIN no arquivo, com o contador do token baixo: autoriza UMA tentativa de login."""
        if not dados.confirmo_risco:
            raise ErroApi(422, "confirmacao_necessaria", "Confirme que o PIN no servidor foi conferido: um PIN errado agora consome "
                                                          "mais uma tentativa do token, e o token bloqueia quando elas acabam.")
        r = _cliente_assinador().liberar_tentativa(f"usuario:{p.usuario_id}")
        with E().banco.conexao() as c:
            _audit(c, p, "token.liberar_tentativa", None, None, detalhe={"estado": r.get("estado")})
        return {"estado": r.get("estado"), "mensagem": r.get("mensagem")}

    @app.get("/api/v1/token/certificados")
    def token_certificados(p: Principal = Depends(so_sessao)):
        """Certificados do token que esta conta pode usar: como titular (com a lista de autorizados) ou como autorizada.
        `pendentes` são os que a administração cadastrou em nome dela e que ainda não valem, porque falta confirmar."""
        with E().banco.conexao() as c:
            itens = [token_a3.publico(c, r, papel=papel, com_autorizados=papel == "titular") for r, papel in token_a3.visiveis(c, p.usuario_id)]
            pendentes = [token_a3.publico(c, r, papel="titular", com_autorizados=True) for r in token_a3.pendentes(c, p.usuario_id)]
        return {"certificados": itens, "pendentes": pendentes, "disponivel": bool(config.url_assinador), "aviso": catalogo.AVISO_TOKEN}

    @app.post("/api/v1/token/certificados/{certificado_id}/confirmar")
    def token_confirmar(certificado_id: str, dados: PedidoConfirmacaoToken, p: Principal = Depends(so_sessao)):
        """O titular confere o certificado que a administração cadastrou em nome dele e confirma. Só então ele pode ser usado."""
        with E().banco.conexao() as c:
            _exigir_acesso_vigente(c, p)   # trava a conta antes do certificado, na mesma ordem de quem encerra os acessos
            r = token_a3.do_titular(c, p.usuario_id, certificado_id, travar=True)
            if r is None:
                raise NaoEncontrado("token.confirmar", "token_certificado", certificado_id)
            if r["confirmado_em"] is not None:
                raise ErroApi(409, "ja_confirmado", "Este certificado já foi confirmado.")
            if r["sha256"] != dados.sha256.lower():
                raise ErroApi(422, "certificado_diferente", "O certificado mudou desde que a tela foi aberta. Atualize e confira de novo.")
            if r["exige_operador"]:
                email = c.execute("SELECT email FROM usuarios WHERE id = %s", (p.usuario_id,)).fetchone()["email"]
                raise ErroApi(409, "confirmacao_do_operador", "Este cadastro só pode ser confirmado por quem opera o servidor, com o comando: "
                                                              + token_a3.comando_do_operador(r["sha256"], email))
            r = token_a3.confirmar(c, r, por=p.usuario_id)
            _audit(c, p, "token.confirmar", "token_certificado", r["id"], detalhe={"certificado_sha256": r["sha256"][:16]})
            return token_a3.publico(c, r, papel="titular", com_autorizados=True)

    @app.post("/api/v1/token/certificados/{certificado_id}/autorizacoes", status_code=201)
    def token_autorizar(certificado_id: str, dados: PedidoAutorizacaoToken, p: Principal = Depends(so_sessao)):
        """Só o titular autoriza, e só contas ativas da organização do certificado."""
        with E().banco.conexao() as c:
            _exigir_acesso_vigente(c, p)
            r = token_a3.do_titular(c, p.usuario_id, certificado_id, travar=True)
            if r is None:
                raise NaoEncontrado("token.autorizar", "token_certificado", certificado_id)
            _exigir_confirmado(r)
            u = c.execute("SELECT * FROM usuarios WHERE id::text = %s AND organizacao_id = %s AND ativo",
                          (dados.usuario_id, r["organizacao_id"])).fetchone()
            if u is None:
                raise NaoEncontrado("token.autorizar", "usuario", dados.usuario_id, "outra_organizacao_ou_inexistente")
            if u["id"] == r["titular_id"]:
                raise ErroApi(422, "titular", "O titular já pode assinar com o próprio certificado.")
            if c.execute("SELECT 1 FROM token_autorizacoes WHERE certificado_id = %s AND usuario_id = %s AND revogado_em IS NULL",
                         (r["id"], u["id"])).fetchone():
                raise ErroApi(409, "ja_autorizado", "Esta pessoa já está autorizada.")
            token_a3.autorizar(c, r, u["id"], p.usuario_id)
            _audit(c, p, "token.autorizar", "token_certificado", r["id"], detalhe={"usuario_id": str(u["id"])})
            return token_a3.publico(c, r, papel="titular", com_autorizados=True)

    @app.delete("/api/v1/token/certificados/{certificado_id}/autorizacoes/{usuario_id}")
    def token_revogar(certificado_id: str, usuario_id: str, p: Principal = Depends(so_sessao)):
        with E().banco.conexao() as c:
            r = token_a3.do_titular(c, p.usuario_id, certificado_id, travar=True)
            if r is None:
                raise NaoEncontrado("token.revogar", "token_certificado", certificado_id)
            if not token_a3.revogar(c, r, usuario_id, p.usuario_id):
                raise NaoEncontrado("token.revogar", "usuario", usuario_id)
            _audit(c, p, "token.revogar", "token_certificado", r["id"], detalhe={"usuario_id": usuario_id})
            return token_a3.publico(c, r, papel="titular", com_autorizados=True)

    # ------------------------------------------------------------------ chaves de API
    @app.get("/api/v1/chaves-api")
    def chaves(p: Principal = Depends(so_sessao)):
        with E().banco.conexao() as c:
            ks = c.execute("SELECT * FROM chaves_api WHERE usuario_id = %s ORDER BY criada_em DESC", (p.usuario_id,)).fetchall()
        return {"chaves": [{"id": str(k["id"]), "nome": k["nome"], "prefixo": k["prefixo"], "escopos": k["escopos"],
                            "criada_em": k["criada_em"].isoformat(), "expira_em": k["expira_em"].isoformat() if k["expira_em"] else None,
                            "revogada": k["revogada_em"] is not None, "ultimo_uso": k["ultimo_uso"].isoformat() if k["ultimo_uso"] else None}
                           for k in ks], "escopos_disponiveis": seguranca.ESCOPOS}

    @app.post("/api/v1/chaves-api", status_code=201)
    def criar_chave(dados: NovaChave, p: Principal = Depends(so_sessao)):
        invalidos = set(dados.escopos) - set(seguranca.ESCOPOS)
        if invalidos or (set(dados.escopos) & seguranca.ESCOPOS_DE_ADMINISTRACAO and p.papel != "admin"):
            raise ErroApi(422, "escopo_invalido", "Escopo inválido para esta conta.")
        chave, prefixo, h = seguranca.nova_chave_api()
        kid = uuid.uuid4()
        with E().banco.conexao() as c:
            _exigir_acesso_vigente(c, p)
            c.execute("""INSERT INTO chaves_api (id, usuario_id, nome, prefixo, segredo_hash, escopos, expira_em)
                         VALUES (%s, %s, %s, %s, %s, %s, CASE WHEN %s::int IS NULL THEN NULL ELSE now() + make_interval(days => %s::int) END)""",
                      (kid, p.usuario_id, dados.nome, prefixo, h, sorted(set(dados.escopos)), dados.expira_em_dias, dados.expira_em_dias))
            _audit(c, p, "chave_api.criar", "chave_api", kid, detalhe={"escopos": sorted(set(dados.escopos))})
        return {"id": str(kid), "chave": chave, "aviso": "Copie a chave agora: ela não será exibida novamente."}

    @app.delete("/api/v1/chaves-api/{chave_id}")
    def revogar_chave(chave_id: str, p: Principal = Depends(so_sessao)):
        with E().banco.conexao() as c:
            r = c.execute("UPDATE chaves_api SET revogada_em = coalesce(revogada_em, now()) WHERE id::text = %s AND usuario_id = %s RETURNING id",
                          (chave_id, p.usuario_id)).fetchone()
            if r is None:
                raise NaoEncontrado("chave_api.revogar", "chave_api", chave_id)
            _audit(c, p, "chave_api.revogar", "chave_api", r["id"])
        return {"ok": True}

    # ------------------------------------------------------------------ administração
    @app.get("/api/v1/usuarios")
    def usuarios(p: Principal = Depends(admin)):
        with E().banco.conexao() as c:
            us = c.execute("""SELECT u.id, u.email, u.nome, u.papel, u.ativo, u.criado_em, u.bloqueado_ate,
                                     u.senha_hash IS NOT NULL AS tem_senha,
                                     EXISTS (SELECT 1 FROM falhas_senha f WHERE f.usuario_id = u.id AND f.bloqueado_ate > now()) AS origem_bloqueada,
                                     coalesce((SELECT array_agg(DISTINCT i.protocolo ORDER BY i.protocolo) FROM identidades_sso i
                                                WHERE i.usuario_id = u.id), '{}') AS login_unico
                                FROM usuarios u WHERE u.organizacao_id = %s ORDER BY u.nome""", (p.organizacao_id,)).fetchall()
        return {"usuarios": [{"id": str(u["id"]), "email": u["email"], "nome": u["nome"], "papel": u["papel"], "ativo": u["ativo"],
                              "bloqueado": bool(u["bloqueado_ate"] and u["bloqueado_ate"] > datetime.now(timezone.utc)) or u["origem_bloqueada"],
                              "tem_senha": u["tem_senha"], "login_unico": list(u["login_unico"])} for u in us]}

    @app.delete("/api/v1/usuarios/{usuario_id}/login-unico")
    def desligar_login_unico(usuario_id: str, p: Principal = Depends(admin_na_interface)):
        """Desfaz a ligação com o provedor (pessoa errada ligada, troca de provedor). O próximo login liga de novo pelo e-mail.
        Encerra tudo o que a pessoa errada pode ter deixado aberto na conta (contas.encerrar_acessos_comprometidos)."""
        with E().banco.conexao() as c:
            u = _conta_da_organizacao(c, p, usuario_id, "usuario.desligar_identidade", travar=True)   # trava antes de apagar
            ligacoes = c.execute("DELETE FROM identidades_sso WHERE usuario_id = %s RETURNING criado_em", (u["id"],)).fetchall()
            r = {"removidas": len(ligacoes), **contas.encerrar_acessos_comprometidos(
                c, u["id"], desde=min((x["criado_em"] for x in ligacoes), default=None))}
            _audit(c, p, "usuario.desligar_identidade", "usuario", u["id"], detalhe=r)
        return r

    @app.post("/api/v1/usuarios", status_code=201)
    def criar_usuario(dados: NovoUsuario, p: Principal = Depends(admin_na_interface)):
        senha = dados.senha or seguranca.gerar_senha()
        try:
            h = seguranca.hash_senha(senha)
        except ValueError as ex:
            raise ErroApi(422, "senha_fraca", str(ex).capitalize() + ".") from None
        uid = uuid.uuid4()
        with E().banco.conexao() as c:
            if c.execute("SELECT 1 FROM usuarios WHERE email = %s", (dados.email.lower(),)).fetchone():
                raise ErroApi(409, "email_em_uso", "Já existe uma conta com este e-mail.")
            c.execute("""INSERT INTO usuarios (id, email, nome, senha_hash, papel, deve_trocar_senha, organizacao_id)
                         VALUES (%s, %s, %s, %s, %s, true, %s)""", (uid, dados.email.lower(), dados.nome, h, dados.papel, p.organizacao_id))
            _audit(c, p, "usuario.criar", "usuario", uid, detalhe={"papel": dados.papel})
        corpo = {"id": str(uid)}
        if not dados.senha:
            corpo["senha_inicial"] = senha
            corpo["aviso"] = "Entregue esta senha por canal seguro; ela não será exibida novamente."
        return corpo

    @app.patch("/api/v1/usuarios/{usuario_id}")
    def alterar_usuario(usuario_id: str, dados: AlteraUsuario, p: Principal = Depends(admin_na_interface)):
        with E().banco.conexao() as c:
            u = _conta_da_organizacao(c, p, usuario_id, "usuario.alterar")
            if u["id"] == p.usuario_id and (dados.ativo is False or dados.papel == "usuario"):
                raise ErroApi(409, "auto_rebaixamento", "Você não pode desativar nem rebaixar a própria conta.")
            if dados.nome is not None:
                c.execute("UPDATE usuarios SET nome = %s, atualizado_em = now() WHERE id = %s", (dados.nome, u["id"]))
            if dados.papel is not None:
                c.execute("UPDATE usuarios SET papel = %s, atualizado_em = now() WHERE id = %s", (dados.papel, u["id"]))
            if dados.ativo is not None:
                # reativar pela administração devolve ao alcance do SCIM a conta que o provedor tinha excluído
                c.execute("""UPDATE usuarios SET ativo = %s, atualizado_em = now(),
                                    desativado_admin_em = CASE WHEN %s THEN NULL ELSE coalesce(desativado_admin_em, now()) END,
                                    scim_excluido_em = CASE WHEN %s THEN NULL ELSE scim_excluido_em END WHERE id = %s""",
                          (dados.ativo, dados.ativo, dados.ativo, u["id"]))
                if not dados.ativo:
                    contas.encerrar_acessos(c, u["id"])
            tokens = contas.revogar_tokens_scim(c, u["id"]) if dados.ativo is False or dados.papel == "usuario" else 0
            _audit(c, p, "usuario.alterar", "usuario", u["id"],
                   detalhe={k: v for k, v in dados.model_dump().items() if v is not None and k != "nome"} | ({"tokens_scim_revogados": tokens} if tokens else {}))
        return {"ok": True, "tokens_scim_revogados": tokens}

    @app.post("/api/v1/usuarios/{usuario_id}/redefinir-senha")
    def redefinir_senha(usuario_id: str, p: Principal = Depends(admin_na_interface)):
        """Senha esquecida: gera outra provisória. Exige login da administração; chave de API não basta (tomaria qualquer conta)."""
        with E().banco.conexao() as c:
            u = _conta_da_organizacao(c, p, usuario_id, "usuario.redefinir_senha")
            if u["id"] == p.usuario_id:
                raise ErroApi(409, "propria_conta", "Para trocar a sua própria senha, use Conta → Senha.")
            senha, encerradas = contas.redefinir_senha(c, u["id"])
            _audit(c, p, "usuario.redefinir_senha", "usuario", u["id"], detalhe={"sessoes_encerradas": encerradas})
        return {"id": str(u["id"]), "senha_inicial": senha, "sessoes_encerradas": encerradas,
                "aviso": "Entregue esta senha por canal seguro; ela não será exibida novamente. No próximo acesso, a pessoa terá de trocá-la."}

    @app.get("/api/v1/equipes")
    def equipes(p: Principal = Depends(admin)):
        with E().banco.conexao() as c:
            eqs = c.execute("SELECT * FROM equipes WHERE organizacao_id = %s ORDER BY nome", (p.organizacao_id,)).fetchall()
            corpo = []
            for e_ in eqs:
                ms = c.execute("""SELECT u.id, u.nome, m.papel FROM membros_equipe m JOIN usuarios u ON u.id = m.usuario_id
                                  WHERE m.equipe_id = %s ORDER BY u.nome""", (e_["id"],)).fetchall()
                corpo.append({"id": str(e_["id"]), "nome": e_["nome"],
                              "membros": [{"id": str(m["id"]), "nome": m["nome"], "papel": m["papel"]} for m in ms]})
        return {"equipes": corpo}

    @app.post("/api/v1/equipes", status_code=201)
    def criar_equipe(dados: NovaEquipe, p: Principal = Depends(admin)):
        eid = uuid.uuid4()
        with E().banco.conexao() as c:
            if c.execute("SELECT 1 FROM equipes WHERE nome = %s AND organizacao_id = %s", (dados.nome, p.organizacao_id)).fetchone():
                raise ErroApi(409, "equipe_existente", "Já existe uma equipe com este nome.")
            c.execute("INSERT INTO equipes (id, nome, organizacao_id) VALUES (%s, %s, %s)", (eid, dados.nome, p.organizacao_id))
            _audit(c, p, "equipe.criar", "equipe", eid)
        return {"id": str(eid)}

    @app.post("/api/v1/equipes/{equipe_id}/membros", status_code=201)
    def adicionar_membro(equipe_id: str, dados: Membro, p: Principal = Depends(admin)):
        with E().banco.conexao() as c:
            eq = _equipe_da_organizacao(c, p, equipe_id, "equipe.adicionar_membro")
            u = _conta_da_organizacao(c, p, dados.usuario_id, "equipe.adicionar_membro")
            r = c.execute("""INSERT INTO membros_equipe (equipe_id, usuario_id, papel) VALUES (%s, %s, %s)
                             ON CONFLICT (equipe_id, usuario_id) DO UPDATE SET papel = excluded.papel RETURNING equipe_id""",
                          (eq["id"], u["id"], dados.papel)).fetchone()
            _audit(c, p, "equipe.adicionar_membro", "equipe", r["equipe_id"], detalhe={"usuario": dados.usuario_id})
        return {"ok": True}

    @app.delete("/api/v1/equipes/{equipe_id}/membros/{usuario_id}")
    def remover_membro(equipe_id: str, usuario_id: str, p: Principal = Depends(admin)):
        with E().banco.conexao() as c:
            eq = _equipe_da_organizacao(c, p, equipe_id, "equipe.remover_membro")
            u = _conta_da_organizacao(c, p, usuario_id, "equipe.remover_membro")
            c.execute("DELETE FROM membros_equipe WHERE equipe_id = %s AND usuario_id = %s", (eq["id"], u["id"]))
            _audit(c, p, "equipe.remover_membro", "equipe", equipe_id, detalhe={"usuario": usuario_id})
        return {"ok": True}

    # ------------------------------------------------------------------ organizações (CLU-03, ADR 62)
    _SQL_ORGANIZACOES = """SELECT o.*,
              coalesce((SELECT sum(b.tamanho) FROM blobs b WHERE b.organizacao_id = o.id), 0) AS uso_bytes,
              (SELECT count(*) FROM usuarios u WHERE u.organizacao_id = o.id) AS usuarios,
              (SELECT count(*) FROM documentos d WHERE d.organizacao_id = o.id AND d.excluido_em IS NULL) AS documentos,
              (SELECT count(*) FROM blobs b WHERE b.organizacao_id = o.id AND b.destino <> o.destino) AS objetos_em_outro_destino
         FROM organizacoes o"""

    def _organizacao_publica(o: dict) -> dict:
        return {"id": str(o["id"]), "nome": o["nome"], "principal": o["principal"], "cota_bytes": o["cota_bytes"],
                "uso_bytes": int(o["uso_bytes"]), "usuarios": o["usuarios"], "documentos": o["documentos"],
                "destino": o["destino"], "objetos_em_outro_destino": o["objetos_em_outro_destino"],
                "criado_em": o["criado_em"].isoformat()}

    def _destinos_publicos() -> list[dict]:
        """Destinos configurados neste servidor, sem segredos nem caminhos do disco (ADR 63)."""
        desc = E().arm.descrever()
        itens = [{"nome": PADRAO, **{k: v for k, v in desc.items() if k in ("tipo", "endpoint", "regiao", "balde", "prefixo")}}]
        for nome, d in sorted((desc.get("destinos") or {}).items()):
            itens.append({"nome": nome, **{k: v for k, v in d.items() if k in ("tipo", "endpoint", "regiao", "balde", "prefixo")}})
        return itens

    def _conferir_destino(nome: str) -> str:
        if nome not in E().arm.destinos:
            raise ErroApi(422, "destino_desconhecido", "Destino de armazenamento não configurado (AUTOSPDF_DESTINOS_ARQUIVO).")
        return nome

    def _novo_admin(c, organizacao_id: uuid.UUID, email: str, nome: str) -> tuple[uuid.UUID, str]:
        if c.execute("SELECT 1 FROM usuarios WHERE email = %s", (email,)).fetchone():
            raise ErroApi(409, "email_em_uso", "Já existe uma conta com este e-mail.")
        senha, uid = seguranca.gerar_senha(), uuid.uuid4()
        c.execute("""INSERT INTO usuarios (id, email, nome, senha_hash, papel, deve_trocar_senha, organizacao_id)
                     VALUES (%s, %s, %s, %s, 'admin', true, %s)""", (uid, email, nome, seguranca.hash_senha(senha), organizacao_id))
        return uid, senha

    @app.get("/api/v1/organizacoes")
    def organizacoes(p: Principal = Depends(admin_instalacao)):
        """Organizações da instalação, com contagens e o uso do armazenamento (sem nomes de arquivos nem de pessoas)."""
        with E().banco.conexao() as c:
            os_ = c.execute(_SQL_ORGANIZACOES + " ORDER BY o.principal DESC, lower(o.nome)").fetchall()
        return {"organizacoes": [_organizacao_publica(o) for o in os_], "destinos": _destinos_publicos()}

    @app.post("/api/v1/organizacoes", status_code=201)
    def criar_organizacao(dados: NovaOrganizacao, sessao: Principal = Depends(so_sessao), p: Principal = Depends(admin_instalacao)):
        """Nova organização com a primeira conta de administração (senha provisória, trocada no primeiro acesso). Exige login
        da administração da instalação: chave de API não basta."""
        nome, email = dados.nome.strip(), dados.admin_email.strip().lower()
        oid = uuid.uuid4()
        destino = _conferir_destino(dados.destino)
        with E().banco.conexao() as c:
            if not nome or c.execute("SELECT 1 FROM organizacoes WHERE lower(nome) = lower(%s)", (nome,)).fetchone():
                raise ErroApi(409, "organizacao_existente", "Já existe uma organização com este nome.")
            c.execute("INSERT INTO organizacoes (id, nome, cota_bytes, destino) VALUES (%s, %s, %s, %s)", (oid, nome, dados.cota_bytes, destino))
            uid, senha = _novo_admin(c, oid, email, dados.admin_nome.strip())
            _audit(c, p, "organizacao.criar", "organizacao", oid,
                   detalhe={"administrador": str(uid), "cota_bytes": dados.cota_bytes, "destino": destino})
        return {"id": str(oid), "nome": nome, "cota_bytes": dados.cota_bytes, "destino": destino,
                "admin": {"id": str(uid), "email": email, "senha_inicial": senha},
                "aviso": "Entregue esta senha por canal seguro; ela não será exibida novamente. No primeiro acesso, a pessoa terá de trocá-la."}

    @app.patch("/api/v1/organizacoes/{organizacao_id}")
    def alterar_organizacao(organizacao_id: str, dados: AlteraOrganizacao, p: Principal = Depends(admin_instalacao)):
        campos = dados.model_fields_set
        with E().banco.conexao() as c:
            o = c.execute("SELECT * FROM organizacoes WHERE id::text = %s FOR UPDATE", (organizacao_id,)).fetchone()
            if o is None:
                raise NaoEncontrado("organizacao.alterar", "organizacao", organizacao_id)
            if "nome" in campos and dados.nome is not None:
                nome = dados.nome.strip()
                if not nome or c.execute("SELECT 1 FROM organizacoes WHERE lower(nome) = lower(%s) AND id <> %s", (nome, o["id"])).fetchone():
                    raise ErroApi(409, "organizacao_existente", "Já existe uma organização com este nome.")
                c.execute("UPDATE organizacoes SET nome = %s WHERE id = %s", (nome, o["id"]))
            if "cota_bytes" in campos:
                c.execute("UPDATE organizacoes SET cota_bytes = %s WHERE id = %s", (dados.cota_bytes, o["id"]))
            mudou_destino = "destino" in campos and dados.destino is not None and dados.destino != o["destino"]
            if mudou_destino:   # os objetos novos vão para lá já; os antigos seguem legíveis até `autospdf mover-organizacao`
                c.execute("UPDATE organizacoes SET destino = %s WHERE id = %s", (_conferir_destino(dados.destino), o["id"]))
            _audit(c, p, "organizacao.alterar", "organizacao", o["id"],
                   detalhe={"nome_alterado": "nome" in campos, **({"cota_bytes": dados.cota_bytes} if "cota_bytes" in campos else {}),
                            **({"destino_de": o["destino"], "destino_para": dados.destino} if mudou_destino else {})})
            o = c.execute(_SQL_ORGANIZACOES + " WHERE o.id = %s", (o["id"],)).fetchone()
        return _organizacao_publica(o)

    @app.post("/api/v1/organizacoes/{organizacao_id}/administradores", status_code=201)
    def novo_admin_da_organizacao(organizacao_id: str, dados: NovoAdministradorOrganizacao, sessao: Principal = Depends(so_sessao),
                                  p: Principal = Depends(admin_instalacao)):
        """Recuperação: a organização ficou sem administração. Com alguém ativo na administração dela a rota recusa: uma conta
        criada à vontade redefiniria senhas e leria arquivos. Senha perdida se resolve no servidor (`redefinir-senha`)."""
        with E().banco.conexao() as c:
            o = c.execute("SELECT id FROM organizacoes WHERE id::text = %s", (organizacao_id,)).fetchone()
            if o is None:
                raise NaoEncontrado("organizacao.novo_admin", "organizacao", organizacao_id)
            if c.execute("SELECT 1 FROM usuarios WHERE organizacao_id = %s AND papel = 'admin' AND ativo LIMIT 1", (o["id"],)).fetchone():
                raise ErroApi(409, "administracao_ativa", "Esta organização tem uma conta de administração ativa. Se a senha dela se perdeu, "
                              "quem opera o servidor gera outra com `autospdf redefinir-senha`.")
            email = dados.email.strip().lower()
            uid, senha = _novo_admin(c, o["id"], email, dados.nome.strip())
            _audit(c, p, "organizacao.novo_admin", "organizacao", o["id"], detalhe={"administrador": str(uid)})
        return {"id": str(uid), "email": email, "senha_inicial": senha,
                "aviso": "Entregue esta senha por canal seguro; ela não será exibida novamente. No primeiro acesso, a pessoa terá de trocá-la."}

    # ------------------------------------------------------------------ provisionamento (SCIM 2.0)
    @app.get("/api/v1/scim/tokens")
    def tokens_scim(p: Principal = Depends(admin)):
        cfg = E().config
        with E().banco.conexao() as c:
            ts = c.execute("""SELECT id, descricao, prefixo, criado_em, ultimo_uso, revogado_em FROM tokens_scim
                               WHERE organizacao_id = %s ORDER BY criado_em DESC""", (p.organizacao_id,)).fetchall()
        return {"ligado": cfg.scim_ligado, "endereco": f"{cfg.url_publica}/scim/v2",
                "tokens": [{"id": str(t["id"]), "descricao": t["descricao"], "prefixo": t["prefixo"], "criado_em": t["criado_em"].isoformat(),
                            "ultimo_uso": t["ultimo_uso"].isoformat() if t["ultimo_uso"] else None,
                            "revogado": t["revogado_em"] is not None} for t in ts]}

    @app.post("/api/v1/scim/tokens", status_code=201)
    def criar_token_scim(dados: NovoTokenSCIM, sessao: Principal = Depends(so_sessao), p: Principal = Depends(admin)):
        """Token para o provedor de identidade. Exige login da administração: quem tem o token cria e desativa contas."""
        cfg = E().config
        if not cfg.scim_ligado:
            raise ErroApi(409, "scim_desligado", "O provisionamento por SCIM está desligado (AUTOSPDF_SCIM). Ligue-o antes de gerar um token.")
        token, prefixo, h = scim.novo_token()
        tid = uuid.uuid4()
        with E().banco.conexao() as c:
            _exigir_acesso_vigente(c, p)
            c.execute("""INSERT INTO tokens_scim (id, descricao, prefixo, segredo_hash, criado_por, organizacao_id)
                         VALUES (%s, %s, %s, %s, %s, %s)""", (tid, dados.descricao.strip(), prefixo, h, p.usuario_id, p.organizacao_id))
            _audit(c, p, "scim.token_criar", "token_scim", tid)
        return {"id": str(tid), "token": token, "endereco": f"{cfg.url_publica}/scim/v2",
                "aviso": "Copie o token agora: ele não será exibido novamente. Cole-o no provedor de identidade junto com o endereço."}

    @app.delete("/api/v1/scim/tokens/{token_id}")
    def revogar_token_scim(token_id: str, p: Principal = Depends(admin)):
        with E().banco.conexao() as c:
            r = c.execute("""UPDATE tokens_scim SET revogado_em = coalesce(revogado_em, now())
                              WHERE id::text = %s AND organizacao_id = %s RETURNING id""", (token_id, p.organizacao_id)).fetchone()
            if r is None:
                raise NaoEncontrado("scim.token_revogar", "token_scim", token_id)
            _audit(c, p, "scim.token_revogar", "token_scim", r["id"])
        return {"ok": True}

    def _scim_resposta(corpo: dict | None, status: int = 200, cabecalhos: dict | None = None) -> Response:
        if corpo is None:
            return Response(status_code=status, headers=cabecalhos)
        return JSONResponse(corpo, status_code=status, media_type="application/scim+json", headers=cabecalhos)

    def _scim_executar(autorizacao: str | None, acao, corpo, params: dict, args: tuple):
        e = E()
        with e.banco.conexao() as c:
            token = scim.autenticar(c, autorizacao)
            if token is None:
                raise scim.ErroSCIM(401, "Token SCIM ausente, inválido ou revogado.")
            # tudo o que o provedor vê e cria fica na organização do token (ADR 62), até o fim desta transação
            c.execute("SELECT set_config('autospdf.organizacao', %s, true)", (str(token["organizacao_id"]),))
            return acao(c, scim.Contexto(token["id"], f"{e.config.url_publica}/scim/v2"), corpo, params, *args)

    async def _scim(request: Request, acao, *args, com_corpo: bool = False) -> Response:
        """Atende uma chamada do provedor de identidade: lê o corpo à mão (application/scim+json), autentica pelo token e
        responde no formato do SCIM, inclusive os erros."""
        if not E().config.scim_ligado:
            return _scim_resposta(scim.ErroSCIM(404, "O provisionamento por SCIM não está ligado neste servidor.").corpo(), 404)
        corpo = None
        if com_corpo:
            bruto = await request.body()
            if len(bruto) > scim.MAX_CORPO:
                return _scim_resposta(scim.ErroSCIM(413, "Requisição grande demais.").corpo(), 413)
            try:
                corpo = json.loads(bruto)
            except (ValueError, UnicodeDecodeError, RecursionError):
                return _scim_resposta(scim.ErroSCIM(400, "JSON inválido.", "invalidSyntax").corpo(), 400)
        try:
            status, resposta, cabecalhos = await run_in_threadpool(_scim_executar, request.headers.get("authorization"), acao, corpo,
                                                                   dict(request.query_params), args)
        except scim.ErroSCIM as erro:
            if erro.status == 401:
                log.warning("SCIM: token ausente ou inválido")
                return _scim_resposta(erro.corpo(), 401, {"WWW-Authenticate": 'Bearer realm="AutosPDF SCIM"'})
            return _scim_resposta(erro.corpo(), erro.status)
        return _scim_resposta(resposta, status, cabecalhos)

    @app.get("/scim/v2/ServiceProviderConfig", include_in_schema=False)
    async def scim_configuracao(request: Request):
        return await _scim(request, scim.configuracao)

    @app.get("/scim/v2/ResourceTypes", include_in_schema=False)
    async def scim_tipos(request: Request):
        return await _scim(request, scim.tipos_recurso)

    @app.get("/scim/v2/ResourceTypes/{nome}", include_in_schema=False)
    async def scim_tipo(request: Request, nome: str):
        return await _scim(request, scim.tipos_recurso, nome)

    @app.get("/scim/v2/Schemas", include_in_schema=False)
    async def scim_esquemas(request: Request):
        return await _scim(request, scim.esquemas)

    @app.get("/scim/v2/Schemas/{eid}", include_in_schema=False)
    async def scim_esquema(request: Request, eid: str):
        return await _scim(request, scim.esquemas, eid)

    @app.get("/scim/v2/Users", include_in_schema=False)
    async def scim_usuarios(request: Request):
        return await _scim(request, scim.listar_usuarios)

    @app.post("/scim/v2/Users", include_in_schema=False)
    async def scim_criar_usuario(request: Request):
        return await _scim(request, scim.criar_usuario, com_corpo=True)

    @app.get("/scim/v2/Users/{uid}", include_in_schema=False)
    async def scim_usuario(request: Request, uid: str):
        return await _scim(request, scim.obter_usuario, uid)

    @app.put("/scim/v2/Users/{uid}", include_in_schema=False)
    async def scim_substituir_usuario(request: Request, uid: str):
        return await _scim(request, scim.substituir_usuario, uid, com_corpo=True)

    @app.patch("/scim/v2/Users/{uid}", include_in_schema=False)
    async def scim_alterar_usuario(request: Request, uid: str):
        return await _scim(request, scim.alterar_usuario, uid, com_corpo=True)

    @app.delete("/scim/v2/Users/{uid}", include_in_schema=False)
    async def scim_excluir_usuario(request: Request, uid: str):
        return await _scim(request, scim.excluir_usuario, uid)

    @app.get("/scim/v2/Groups", include_in_schema=False)
    async def scim_grupos(request: Request):
        return await _scim(request, scim.listar_grupos)

    @app.post("/scim/v2/Groups", include_in_schema=False)
    async def scim_criar_grupo(request: Request):
        return await _scim(request, scim.criar_grupo, com_corpo=True)

    @app.get("/scim/v2/Groups/{gid}", include_in_schema=False)
    async def scim_grupo(request: Request, gid: str):
        return await _scim(request, scim.obter_grupo, gid)

    @app.put("/scim/v2/Groups/{gid}", include_in_schema=False)
    async def scim_substituir_grupo(request: Request, gid: str):
        return await _scim(request, scim.substituir_grupo, gid, com_corpo=True)

    @app.patch("/scim/v2/Groups/{gid}", include_in_schema=False)
    async def scim_alterar_grupo(request: Request, gid: str):
        return await _scim(request, scim.alterar_grupo, gid, com_corpo=True)

    @app.delete("/scim/v2/Groups/{gid}", include_in_schema=False)
    async def scim_excluir_grupo(request: Request, gid: str):
        return await _scim(request, scim.excluir_grupo, gid)

    @app.get("/api/v1/configuracoes")
    def configuracoes(p: Principal = Depends(admin_instalacao)):
        fora = [nome for nome, ligado in (("notificações por e-mail", config.smtp_servidor),
                                          ("assistente de IA", config.ia_provedor == "anthropic" and config.ia_envio_externo),
                                          ("cópias para o Google Drive", config.google_client_id and config.google_exportar),
                                          ("cópias para o OneDrive e o SharePoint", config.microsoft_client_id and config.microsoft_exportar),
                                          ("consultas da ICP-Brasil", config.url_icp),
                                          ("consultas de jurisprudência e leis", config.url_consultas),
                                          ("rastros de desempenho", config.otel_endpoint and config.otel_envio_externo),
                                          ("carimbo do tempo", config.tsa_url)) if ligado]
        return {"url_nucleo": config.url_nucleo, "pdfcraft_modo": config.pdfcraft_modo, "max_upload_mb": config.max_upload_mb,
                "timeout_nucleo_s": config.timeout_nucleo_s, "timeout_pdfcraft_s": config.timeout_pdfcraft_s,
                "trabalhadores": config.trabalhadores, "sessao_horas": config.sessao_horas,
                "exigir_verificacao_link": config.exigir_verificacao_link, "envio_externo": "ligado: " + ", ".join(fora) if fora else "desativado",
                "retencao_resultados_dias": config.retencao_resultados_dias, "retencao_auditoria_dias": config.retencao_auditoria_dias,
                "observacao": "Valores definidos por variáveis de ambiente (ver .env.example)."}

    def leitor_de_metricas(p: Principal = Depends(principal)) -> Principal:
        if not (p.papel == "admin" and p.org_principal and p.escopos & {"admin", "metricas"}):
            raise SemPermissao("metricas.ler", "Ação restrita à administração da instalação.")
        return p

    @app.get("/api/v1/metricas")
    def metricas(p: Principal = Depends(leitor_de_metricas)):
        """Métricas no formato de texto do Prometheus (OBS-03). Exige credencial de administração: o Prometheus usa uma
        chave de API de administrador com o escopo "metricas" (só isto) como bearer token. Só contagens: nenhum nome de
        arquivo, pessoa, equipe ou organização."""
        e = E()
        linhas: list[str] = []

        def serie(nome: str, tipo: str, ajuda: str, valores: list[tuple[dict, float]]) -> None:
            linhas.append(f"# HELP {nome} {ajuda}")
            linhas.append(f"# TYPE {nome} {tipo}")
            for rotulos, v in valores:
                rot = ",".join(f'{k}="{str(x).replace(chr(92), "").replace(chr(34), "")}"' for k, x in sorted(rotulos.items()))
                linhas.append(f"{nome}{{{rot}}} {float(v):g}" if rot else f"{nome} {float(v):g}")

        with e.banco.conexao() as c:
            por_estado = c.execute("SELECT operacao, estado, count(*) AS n FROM trabalhos GROUP BY operacao, estado").fetchall()
            duracao = c.execute(
                """SELECT operacao, count(*) AS n, coalesce(sum(extract(epoch FROM concluido_em - iniciado_em)), 0) AS s
                     FROM trabalhos WHERE estado = 'concluido' AND iniciado_em IS NOT NULL GROUP BY operacao""").fetchall()
            fila = c.execute("SELECT count(*) FILTER (WHERE estado = 'pendente') AS p, count(*) FILTER (WHERE estado = 'executando') AS x, "
                             "coalesce(extract(epoch FROM now() - min(criado_em) FILTER (WHERE estado = 'pendente')), 0) AS idade FROM trabalhos").fetchone()
            docs = c.execute("SELECT count(*) AS n FROM documentos WHERE excluido_em IS NULL").fetchone()["n"]
            blobs = c.execute("SELECT count(*) AS n, coalesce(sum(tamanho), 0) AS b FROM blobs").fetchone()
            usuarios = c.execute("SELECT count(*) FILTER (WHERE ativo) AS a, count(*) AS t FROM usuarios").fetchone()
            aud = c.execute("SELECT count(*) AS n FROM auditoria").fetchone()["n"]
            negados = c.execute("SELECT count(*) AS n FROM auditoria WHERE resultado = 'negado' AND em >= now() - interval '1 hour'").fetchone()["n"]
            nos = servidores.listar(c, e.no.limite_s)
            orgs = c.execute("""SELECT o.id, o.cota_bytes, coalesce((SELECT sum(b.tamanho) FROM blobs b WHERE b.organizacao_id = o.id), 0) AS uso
                                  FROM organizacoes o ORDER BY o.criado_em, o.id""").fetchall()
        serie("autospdf_build_info", "gauge", "Versão da plataforma.", [({"versao": __version__}, 1)])
        # por organização só o identificador (ADR 62): o nome fica no banco, não nas métricas
        serie("autospdf_organizacao_uso_bytes", "gauge", "Bytes dos objetos cifrados da organização.",
              [({"organizacao": str(o["id"])}, o["uso"]) for o in orgs])
        serie("autospdf_organizacao_cota_bytes", "gauge", "Cota de armazenamento da organização (só as que têm cota).",
              [({"organizacao": str(o["id"])}, o["cota_bytes"]) for o in orgs if o["cota_bytes"]])
        serie("autospdf_organizacao_uso_razao", "gauge", "Uso sobre a cota da organização (só as que têm cota).",
              [({"organizacao": str(o["id"])}, float(o["uso"]) / o["cota_bytes"]) for o in orgs if o["cota_bytes"]])
        serie("autospdf_trabalhos", "gauge", "Trabalhos por operação e estado (desde a instalação).",
              [({"operacao": r["operacao"], "estado": r["estado"]}, r["n"]) for r in por_estado])
        serie("autospdf_trabalho_duracao_segundos_sum", "counter", "Soma das durações dos trabalhos concluídos.",
              [({"operacao": r["operacao"]}, r["s"]) for r in duracao])
        serie("autospdf_trabalho_duracao_segundos_count", "counter", "Trabalhos concluídos com duração medida.",
              [({"operacao": r["operacao"]}, r["n"]) for r in duracao])
        serie("autospdf_fila_pendentes", "gauge", "Trabalhos aguardando execução.", [({}, fila["p"])])
        serie("autospdf_fila_executando", "gauge", "Trabalhos em execução.", [({}, fila["x"])])
        serie("autospdf_fila_idade_mais_antigo_segundos", "gauge", "Há quanto tempo o pendente mais antigo espera.", [({}, fila["idade"])])
        serie("autospdf_documentos", "gauge", "Documentos ativos.", [({}, docs)])
        serie("autospdf_armazenamento_info", "gauge", "Destino dos objetos cifrados (local ou s3).",
              [({"tipo": config.armazenamento}, 1)])
        serie("autospdf_objetos", "gauge", "Objetos cifrados no armazenamento.", [({}, blobs["n"])])
        serie("autospdf_objetos_bytes", "gauge", "Bytes em claro dos objetos armazenados.", [({}, blobs["b"])])
        serie("autospdf_usuarios", "gauge", "Contas por situação.", [({"situacao": "ativa"}, usuarios["a"]),
                                                                    ({"situacao": "inativa"}, usuarios["t"] - usuarios["a"])])
        serie("autospdf_auditoria_registros", "counter", "Registros na trilha de auditoria.", [({}, aud)])
        contagem = {"ativo": 0, "sem_sinal": 0, "inapto": 0}
        for n in nos:
            if n["estado"] == "ativo":
                contagem["inapto" if any(x.get("nivel") == "erro" for x in n["problemas"] or []) else "ativo"] += 1
            elif n["estado"] == "sem_sinal":
                contagem["sem_sinal"] += 1
        serie("autospdf_servidores", "gauge", "Processos registrados no conjunto de servidores (ADR 60), por estado.",
              [({"estado": k}, v) for k, v in contagem.items()])
        serie("autospdf_servidor_apto", "gauge", "Este processo passou nas conferências do conjunto (1) ou está fora (0).",
              [({}, 1 if e.no.apto else 0)])
        serie("autospdf_acessos_negados_ultima_hora", "gauge", "Negações de acesso auditadas na última hora.", [({}, negados)])
        serie("autospdf_pronto", "gauge", "Componentes conferidos pelo /pronto deste processo: 1 ok, 0 falha (desativados ficam de fora).",
              [({"componente": k}, 1 if v == "ok" else 0) for k, v in _componentes(e).items() if v != "desativado"])
        _series_dos_nos(serie, nos)
        return Response("\n".join(linhas) + "\n", media_type="text/plain; version=0.0.4; charset=utf-8")

    def _series_dos_nos(serie, nos: list[dict]) -> None:
        """Séries de cada processo vivo do conjunto (ADR 60/61), a partir da fotografia gravada no sinal de vida: qualquer
        servidor responde pelo conjunto inteiro, então o Prometheus pode coletar pelo proxy. Rótulos: nome do servidor
        (definido pela administração), papel e os 8 primeiros caracteres do id do processo."""
        vivos = [n for n in nos if n["estado"] in ("ativo", "sem_sinal")]
        rot = lambda n: {"servidor": n["servidor"], "papel": n["papel"], "no": n["id"][:8]}   # noqa: E731
        serie("autospdf_no_info", "gauge", "Processos vivos do conjunto, com a versão.", [({**rot(n), "versao": n["versao"]}, 1) for n in vivos])
        serie("autospdf_no_apto", "gauge", "O processo passou nas conferências do conjunto (1) ou está fora (0).",
              [(rot(n), 1 if servidores.apto(n) and n["estado"] == "ativo" else 0) for n in vivos])
        serie("autospdf_no_ultimo_sinal_segundos", "gauge", "Segundos desde o último sinal de vida do processo.",
              [(rot(n), n["idade_s"]) for n in vivos])
        http, baldes, soma, contagem, trab, rastros = [], [], [], [], [], []
        for n in vivos:
            m = n.get("metricas") or {}
            r = rot(n)
            http += [({**r, "classe": k}, v) for k, v in sorted((m.get("http") or {}).items())]
            acumulado = m.get("http_baldes") or []
            if len(acumulado) == len(observabilidade.LIMITES_HTTP) + 1:
                baldes += [({**r, "le": f"{lim:g}"}, acumulado[i]) for i, lim in enumerate(observabilidade.LIMITES_HTTP)]
                baldes.append(({**r, "le": "+Inf"}, acumulado[-1]))
                soma.append((r, m.get("http_soma") or 0))
                contagem.append((r, acumulado[-1]))
            trab += [({**r, "resultado": k}, v) for k, v in sorted((m.get("trabalhos") or {}).items())]
            rr = m.get("rastros") or {}
            rastros.append((r, rr.get("exportados", 0), rr.get("descartados", 0)))
        serie("autospdf_http_requisicoes_total", "counter", "Requisições atendidas pelo processo, por classe de status.", http)
        serie("autospdf_http_duracao_segundos_bucket", "counter", "Duração das requisições (histograma acumulado).", baldes)
        serie("autospdf_http_duracao_segundos_sum", "counter", "Soma das durações das requisições.", soma)
        serie("autospdf_http_duracao_segundos_count", "counter", "Requisições com duração medida.", contagem)
        serie("autospdf_no_trabalhos_total", "counter", "Execuções de trabalhos pelo processo, por resultado (concluido, falhou, repetir).", trab)
        serie("autospdf_rastros_exportados_total", "counter", "Trechos de rastreamento aceitos pelo coletor.", [(r, a) for r, a, _ in rastros])
        serie("autospdf_rastros_descartados_total", "counter", "Trechos de rastreamento descartados (fila cheia, coletor fora do ar ou "
              "endereço externo recusado).", [(r, d) for r, _, d in rastros])

    @app.get("/api/v1/admin/servidores")
    def admin_servidores(p: Principal = Depends(admin_instalacao)):
        """Servidores do conjunto (ADR 60): papel, versão, sinal, chaves (só a impressão), destino e problemas."""
        e = E()
        with e.banco.conexao() as c:
            nos = servidores.listar(c, e.no.limite_s)
            primaria = servidores.primaria_do_conjunto(c)
        return {"este": str(e.no.id), "primaria_conjunto": primaria, "sinal_s": e.no.sinal_s, "servidores": nos}

    @app.get("/api/v1/uso")
    def uso(dias: int = 30, p: Principal = Depends(admin)):
        """Painel de uso (USO-02): só contagens e volumes, sem nomes de documentos nem parâmetros. Não há cota nem crédito:
        o produto não limita uso por franquia."""
        if not 1 <= dias <= 366:
            raise ErroApi(422, "periodo_invalido", "Escolha de 1 a 366 dias.")
        with E().banco.conexao() as c:
            por_usuario = c.execute(
                """SELECT u.id, u.nome, u.email, u.ativo,
                          count(t.id) AS trabalhos,
                          count(t.id) FILTER (WHERE t.estado = 'concluido') AS concluidos,
                          count(t.id) FILTER (WHERE t.estado = 'falhou') AS falhas,
                          coalesce(sum(extract(epoch FROM t.concluido_em - t.iniciado_em)) FILTER (WHERE t.estado = 'concluido'), 0)
                              AS segundos_processamento
                     FROM usuarios u
                     LEFT JOIN trabalhos t ON t.solicitante_id = u.id AND t.criado_em >= now() - make_interval(days => %s)
                    WHERE u.organizacao_id = %s
                    GROUP BY u.id ORDER BY count(t.id) DESC, u.nome""", (dias, p.organizacao_id)).fetchall()
            armazenamento = {r["dono_id"]: r for r in c.execute(
                """SELECT d.dono_id, count(DISTINCT d.id) AS documentos, count(v.id) AS versoes, coalesce(sum(v.tamanho), 0) AS bytes
                     FROM documentos d JOIN versoes v ON v.documento_id = d.id
                    WHERE d.excluido_em IS NULL AND d.organizacao_id = %s GROUP BY d.dono_id""", (p.organizacao_id,)).fetchall()}
            por_operacao = c.execute(
                """SELECT operacao, count(*) AS trabalhos, count(*) FILTER (WHERE estado = 'falhou') AS falhas,
                          coalesce(avg(extract(epoch FROM concluido_em - iniciado_em)) FILTER (WHERE estado = 'concluido'), 0) AS media_s
                     FROM trabalhos WHERE criado_em >= now() - make_interval(days => %s)
                      AND solicitante_id IN (SELECT id FROM usuarios WHERE organizacao_id = %s)
                    GROUP BY operacao ORDER BY count(*) DESC""", (dias, p.organizacao_id)).fetchall()
            por_equipe = c.execute(
                """SELECT e.id, e.nome, count(DISTINCT m.usuario_id) AS membros, count(t.id) AS trabalhos
                     FROM equipes e LEFT JOIN membros_equipe m ON m.equipe_id = e.id
                     LEFT JOIN trabalhos t ON t.solicitante_id = m.usuario_id AND t.criado_em >= now() - make_interval(days => %s)
                    WHERE e.organizacao_id = %s
                    GROUP BY e.id ORDER BY e.nome""", (dias, p.organizacao_id)).fetchall()
            por_canal = c.execute(
                """SELECT canal, count(*) AS trabalhos FROM trabalhos WHERE criado_em >= now() - make_interval(days => %s)
                     AND solicitante_id IN (SELECT id FROM usuarios WHERE organizacao_id = %s) GROUP BY canal""",
                (dias, p.organizacao_id)).fetchall()
            _audit(c, p, "uso.consultar", detalhe={"dias": dias})
        usuarios_ = []
        for r in por_usuario:
            a = armazenamento.get(r["id"]) or {"documentos": 0, "versoes": 0, "bytes": 0}
            usuarios_.append({"id": str(r["id"]), "nome": r["nome"], "email": r["email"], "ativo": r["ativo"],
                              "trabalhos": r["trabalhos"], "concluidos": r["concluidos"], "falhas": r["falhas"],
                              "segundos_processamento": round(float(r["segundos_processamento"]), 1),
                              "documentos": a["documentos"], "versoes": a["versoes"], "bytes_armazenados": int(a["bytes"])})
        return {"periodo_dias": dias, "usuarios": usuarios_,
                "equipes": [{"id": str(r["id"]), "nome": r["nome"], "membros": r["membros"], "trabalhos": r["trabalhos"]} for r in por_equipe],
                "operacoes": [{"operacao": r["operacao"], "trabalhos": r["trabalhos"], "falhas": r["falhas"],
                               "media_s": round(float(r["media_s"]), 2)} for r in por_operacao],
                "canais": {r["canal"]: r["trabalhos"] for r in por_canal},
                "observacao": "Sem créditos nem franquia do fornecedor; a única cota possível é a de armazenamento da organização, "
                              "definida pela administração da instalação."}

    @app.get("/api/v1/auditoria")
    def ver_auditoria(limite: int = 100, antes_de: int | None = None, p: Principal = Depends(principal)):
        limite = max(1, min(limite, 500))
        if not p.admin:   # a própria atividade
            p.exigir_escopo("arquivos:ler", "auditoria.ler")
        if p.admin_instalacao:
            cond, params = "true", []
        elif p.admin:   # administração de outra organização: quem é dela (contas e tokens SCIM) e o que a instalação fez com ela
            cond = """((ator_tipo <> 'scim' AND ator_id IN (SELECT id FROM usuarios WHERE organizacao_id = %s))
                       OR (ator_tipo = 'scim' AND ator_id IN (SELECT id FROM tokens_scim WHERE organizacao_id = %s))
                       OR (objeto_tipo = 'organizacao' AND objeto_id = %s))"""
            params = [p.organizacao_id, p.organizacao_id, str(p.organizacao_id)]
        else:
            cond, params = "ator_id = %s", [p.usuario_id]
        if antes_de:
            cond += " AND id < %s"
            params.append(antes_de)
        with E().banco.conexao() as c:
            rs = c.execute(f"SELECT * FROM auditoria WHERE {cond} ORDER BY id DESC LIMIT %s", (*params, limite)).fetchall()
        return {"registros": [{"id": r["id"], "em": r["em"].isoformat(), "ator_tipo": r["ator_tipo"],
                               "ator_id": str(r["ator_id"]) if r["ator_id"] else None, "canal": r["canal"], "acao": r["acao"],
                               "objeto_tipo": r["objeto_tipo"], "objeto_id": r["objeto_id"], "resultado": r["resultado"],
                               "detalhe": r["detalhe"]} for r in rs]}

    @app.get("/api/v1/auditoria/verificar")
    def verificar_auditoria(p: Principal = Depends(admin_instalacao)):
        with E().banco.conexao() as c:
            return auditoria.verificar_cadeia(c)

    @app.get("/api/v1/auditoria/retencao")
    def retencao_auditoria(p: Principal = Depends(admin_instalacao)):
        """Política de retenção (REG-03): prazo, até onde a trilha já foi exportada e a última poda."""
        with E().banco.conexao() as c:
            q = c.execute("SELECT count(*) AS n, min(id) AS primeiro, max(id) AS ultimo, min(em) AS desde FROM auditoria").fetchone()
            anc = auditoria.ancora(c)
            exportado = auditoria.limite_exportado(c)
        return {"dias": config.retencao_auditoria_dias, "registros": q["n"], "primeiro_id": q["primeiro"], "ultimo_id": q["ultimo"],
                "desde": q["desde"].isoformat() if q["desde"] else None, "exportado_ate": exportado,
                "ancora": {"ate_id": anc["ate_id"], "removidos": anc["removidos"], "em": anc["em"].isoformat()} if anc else None,
                "resultados_dias": config.retencao_resultados_dias}

    @app.get("/api/v1/auditoria/exportar")
    def exportar_auditoria(formato: str = "jsonl", desde_id: int = 0, conferir: bool = False, p: Principal = Depends(admin_instalacao)):
        """Trilha completa com hash e hash_anterior, para conferência e guarda externa da cadeia."""
        if formato not in ("jsonl", "csv"):
            raise ErroApi(422, "parametro_invalido", "Formato deve ser jsonl ou csv.")
        if conferir:
            return _pode_baixar()
        e = E()
        with e.banco.conexao() as c:
            _audit(c, p, "auditoria.exportar", "auditoria", None, detalhe={"formato": formato, "desde_id": desde_id})
        colunas = ["id", "em", "ator_tipo", "ator_id", "canal", "acao", "objeto_tipo", "objeto_id", "resultado", "detalhe",
                   "hash_anterior", "hash"]

        def celula(v):
            """Texto que começa como fórmula ganha um apóstrofo: o identificador pode vir do endereço pedido por qualquer pessoa."""
            return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v

        def linhas():
            import csv
            ultimo = ultimo_hash = None
            inicio = ultimo = max(0, desde_id)
            if formato == "csv":
                buf = io.StringIO()
                csv.writer(buf).writerow(colunas)
                yield buf.getvalue().encode("utf-8")
            while True:
                with e.banco.conexao() as c:
                    rs = c.execute("SELECT * FROM auditoria WHERE id > %s ORDER BY id LIMIT 1000", (ultimo,)).fetchall()
                if not rs:
                    if ultimo_hash is not None:  # chegou ao fim: este trecho está guardado fora (libera a retenção)
                        with e.banco.conexao() as c:
                            auditoria.registrar_exportacao(c, de_id=inicio, ate_id=ultimo, hash_ate=ultimo_hash, por=p.usuario_id)
                    return
                buf = io.StringIO()
                escritor = csv.writer(buf) if formato == "csv" else None
                for r in rs:
                    reg = {k: (r[k].isoformat() if hasattr(r[k], "isoformat") else (str(r[k]) if isinstance(r[k], uuid.UUID) else r[k]))
                           for k in colunas}
                    if escritor:
                        escritor.writerow([json.dumps(reg[k], ensure_ascii=False) if k == "detalhe" else celula(reg[k]) for k in colunas])
                    else:
                        buf.write(json.dumps(reg, ensure_ascii=False) + "\n")
                ultimo, ultimo_hash = rs[-1]["id"], rs[-1]["hash"]
                yield buf.getvalue().encode("utf-8")

        nome = f"auditoria-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.{formato}"
        return StreamingResponse(linhas(), media_type="application/x-ndjson" if formato == "jsonl" else "text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="{nome}"', "Cache-Control": "no-store"})

    # ------------------------------------------------------------------ código-fonte (AGPL-3.0, seção 13)
    @app.get("/codigo-fonte", include_in_schema=False)
    def codigo_fonte():
        return RedirectResponse(E().config.url_codigo_fonte, status_code=302)  # só o endereço da configuração

    # ------------------------------------------------------------------ saúde
    @app.get("/saude")
    def saude():
        return {"estado": "ok", "versao": __version__}

    @app.get("/pronto")
    def pronto():
        itens = _componentes(E())
        ok = all(v in ("ok", "desativado") for v in itens.values())
        return JSONResponse({"estado": "pronto" if ok else "degradado", "componentes": itens}, status_code=200 if ok else 503)

    def _componentes(e: Estado) -> dict[str, str]:
        itens: dict[str, str] = {}
        try:
            e.banco.um("SELECT 1 AS ok")
            itens["banco"] = "ok"
        except Exception:
            itens["banco"] = "falha"
        try:
            e.stirling.status()
            itens["nucleo"] = "ok"
        except Exception:
            itens["nucleo"] = "falha"
        try:
            e.arm.verificar()
            itens["armazenamento"] = "ok"
        except Exception:
            itens["armazenamento"] = "falha"
        itens["servidores"] = "ok" if e.no.apto else "falha"   # conferências do conjunto (ADR 60); o detalhe fica na administração
        if config.pdfcraft_modo == "servico":
            itens["verificador"] = "ok" if e.verificador and e.verificador.saude() else "falha"
        elif config.pdfcraft_modo == "processo":
            itens["verificador"] = "ok" if "indispon" not in e.pdfcraft.versao() else "falha"
        else:
            itens["verificador"] = "desativado"
        return itens

    # ------------------------------------------------------------------ MCP (mínimo, mesmo núcleo de autorização)
    from .mcp import registrar_mcp

    registrar_mcp(app, principal, _criar_trabalho, PedidoOperacao, E)

    # ------------------------------------------------------------------ raízes ICP-Brasil (SIG-07, ADR 84)
    from .icp_rotas import registrar_icp

    registrar_icp(app, E, admin_instalacao_na_interface, ErroApi, _audit, _audit_isolado)

    # ------------------------------------------------------------------ fontes oficiais de leis e jurisprudência (VER-01, ADR 92)
    from .consultas_rotas import registrar_consultas

    registrar_consultas(app, E, admin_instalacao_na_interface, ErroApi, _audit)

    # ------------------------------------------------------------------ notificações por e-mail (ADR 89)
    from .notificacoes_rotas import registrar_notificacoes

    registrar_notificacoes(app, E, principal, so_sessao, admin_instalacao_na_interface, ErroApi, _audit)

    # ------------------------------------------------------------------ interface web
    web = Path(str(resources.files("autospdf") / "web"))
    # Um proxy ou uma CDN na frente pode trocar o no-cache por horas de cache, e depois de uma atualização o navegador misturaria módulos antigos e
    # novos. Com a versão numa pasta do endereço, todos mudam juntos: os módulos se importam por caminho relativo (ADR 86).
    versao_web = _versao_da_tela(web)

    def _pagina_da_tela(nome: str, cache: str) -> Response:
        return HTMLResponse((web / nome).read_text("utf-8").replace('"/web/', f'"/web/{versao_web}/'), headers={"Cache-Control": cache})

    @app.get("/")
    def inicio():
        return _pagina_da_tela("index.html", "no-cache")

    tipos_estaticos = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png",
                       ".woff2": "font/woff2", ".json": "application/json"}

    @app.get("/web/{versao}/{arquivo}")
    def estaticos_da_versao(versao: str, arquivo: str):
        if not re.fullmatch(r"[0-9a-f]{12}", versao):
            return _erro(404, "nao_encontrado", "Não encontrado.")
        r = estaticos(arquivo)
        if versao != versao_web:   # a página veio de outro servidor do conjunto, ainda não atualizado: serve, sem guardar no endereço errado
            r.headers["Cache-Control"] = "no-store"
        return r

    @app.get("/web/{arquivo}")
    def estaticos(arquivo: str):
        # Só nomes simples (sem barra nem ".."), com extensão conhecida e arquivo existente no pacote.
        alvo = web / arquivo
        if (not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,80}", arquivo) or ".." in arquivo
                or alvo.suffix not in tipos_estaticos or not alvo.is_file()):
            return _erro(404, "nao_encontrado", "Não encontrado.")
        return FileResponse(alvo, media_type=tipos_estaticos[alvo.suffix], headers={"Cache-Control": "no-cache"})

    return app


def _versao_da_tela(pasta: Path) -> str:
    """Muda com o nome ou o conteúdo de qualquer arquivo da tela."""
    h = hashlib.sha256()
    for f in sorted(x for x in pasta.iterdir() if x.is_file()):
        h.update(f"{f.name}\0".encode() + hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()[:12]


def _rotulo_verificacao(estado: str) -> str:
    return {"sem_indicios": "sem indícios", "indicios": "com indícios de falha de tarja", "inconclusiva": "inconclusiva",
            "nao_verificada": "não verificada"}.get(estado, estado)
