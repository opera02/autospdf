"""Fila durável (PostgreSQL) e execução das operações do catálogo.

Web, API, MCP e automações enfileiram aqui; os trabalhadores reivindicam com
FOR UPDATE SKIP LOCKED e um prazo (lease) renovado por batimento. Se um trabalhador cair, o
prazo vence e outro retoma (até max_tentativas). A publicação do resultado só acontece se o
trabalho ainda estiver "executando" com o mesmo executor, na mesma transação que grava o
documento: não há resultado duplicado nem publicação depois de cancelamento.

Na execução o acesso do solicitante a cada entrada é conferido de novo: um compartilhamento
revogado entre o pedido e a execução impede o processamento.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import io
import itertools
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import psycopg

from . import capacidade, celular, chegada, conversoes, envios, memoria, notificacoes, observabilidade, office, pedidos_assinatura, token_a3
from . import (acessibilidade, anexos, anotacoes, aparencia, auditoria, automacoes, blocos, cabecalhos, carimbo, catalogo, certificados, comentarios,
               compressao, dados_pessoais, desenhos, divisao, execucao_js, exportacao, ferramentas_pdf, formularios, icp_guarda, icp_rede,
               imagem_cor, imagens, indice, inspecao, layout, medida_texto, metadados, ocr_blocos, oculto, orientacao, paragrafos, pdf_util, protecao, recorte, revisao_ocr,
               riscos, rubrica, servicos, tons)
from .adaptadores.pdfcraft import FalhaExecucao, PdfCraft, ResultadoAuditoria
from .adaptadores.stirling import ErroNucleo, Stirling
from .armazenamento import Armazenamento, CotaExcedida, DestinoIndisponivel
from . import autorizacao
from .autorizacao import NaoEncontrado, Principal, SemPermissao, documento_do_dono, principal_do_usuario, versao_para_leitura
from .consultas import ajuste as consultas_ajuste
from .consultas import cliente as consultas_cliente
from .verificacao import relatorio as relatorio_ia

log = logging.getLogger("autospdf.trabalhos")


_NUCLEO_DE_NOVO = ("nucleo_indisponivel", "nucleo_interrompido", "tempo_excedido")   # falhas do núcleo que valem outra tentativa


# Numa imagem só: o núcleo recusa acima de cerca de 100 megapixels, e o JPEG não passa de 65.500 de lado
MAX_PAGINAS_IMAGEM, MAX_PIXELS_IMAGEM, MAX_PIXELS_TIFF, MAX_LADO_JPEG = 100, 100_000_000, 200_000_000, 65_500
# No OCRmyPDF, clean limpa só a imagem que o Tesseract lê; cleanFinal também a que fica no arquivo
_LIMPEZA_OCR = {"leitura": [("clean", "true")], "arquivo": [("clean", "true"), ("cleanFinal", "true")]}


class ErroTrabalho(Exception):
    def __init__(self, codigo: str, mensagem: str, retentavel: bool = False) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem
        self.retentavel = retentavel


class AssinaturaRequerConfirmacao(ErroTrabalho):
    def __init__(self) -> None:
        super().__init__(
            "assinatura_requer_confirmacao",
            "Uma das entradas parece ter assinatura digital. Alterar o arquivo invalida a assinatura no resultado "
            "(o original é preservado). Confirme explicitamente para prosseguir.",
        )


SEGUNDOS_POR_PAGINA_OCR = 4
TETO_OCR_S = 4 * 3600
MAX_INTEIRO_APARENCIA = 20 * 1024 * 1024   # acima disto, comparar a aparência manda ao núcleo só as páginas da vez
_LEITOR_PARADO = {"verificador_indisponivel", "idioma_indisponivel", "componente_ausente", "desativado", "prazo_da_leitura"}   # não adianta ir à folha seguinte (ADR 108)
PAUSA_OCUPADO_S = 15   # antes de tentar de novo no verificador, que atende um pedido por vez, ou no núcleo, que leva quase um minuto para subir


LUGARES = 1024 * memoria.MB   # a memória toda, na unidade do orçamento: cada trabalho reserva a parte que ocupa (capacidade.py)


class TrabalhoEncerrado(Exception):
    """O trabalho foi cancelado ou passou para outro executor enquanto rodava: não há mais para quem terminar."""


def prazo_total(op: catalogo.Operacao | None) -> float:
    """Prazo de uma tentativa inteira: `timeout_s` é o da chamada ao motor; as conferências e as etapas vêm em volta dela."""
    return 2 * (op.timeout_s if op else 300) + 300


def teto_ocr(op: catalogo.Operacao, paginas: int) -> float:
    """Quanto o OCR em blocos pode levar no total. O prazo acima recomeça a cada bloco: sozinho, deixaria um PDF de milhares de
    páginas lentas ocupar um trabalhador por dias. Medido: de 1 a 3,2 s por página."""
    return min(TETO_OCR_S, prazo_total(op) + SEGUNDOS_POR_PAGINA_OCR * paginas)


def conferir_tamanho(config, op: catalogo.Operacao, soma: int) -> None:
    """Recusa o que não cabe na memória dos contêineres antes de começar (ADR 79)."""
    maximo = capacidade.maximo_mb(config, op.id)
    if soma > maximo * 1024 * 1024:
        raise ErroTrabalho("arquivo_grande_para_operacao", capacidade.mensagem(op, soma, maximo))


def conferir_passos(config, operacoes: list[str], tamanho: int, primeiro: int = 1) -> None:
    """O mesmo, para cada passo de uma sequência. O passo que não existe mais é recusado na hora dele."""
    for i, op_id in enumerate(operacoes, primeiro):
        if (op := catalogo.OPERACOES.get(op_id)) is not None:
            try:
                conferir_tamanho(config, op, tamanho)
            except ErroTrabalho as e:
                e.mensagem = f"Passo {i} ({op.nome}): {e.mensagem}"
                raise


def sequencia(conexao, chaveiro, usuario_id, op_id: str, parametros: dict) -> list[str]:
    """As operações dos passos de uma automação ou de uma proposta do assistente; vazia nas outras operações."""
    if op_id == "executar_automacao":
        r = automacoes.do_usuario(conexao, usuario_id, parametros.get("automacao"))
        return [x["operacao"] for x in r["passos"]] if r else []
    if op_id == "executar_proposta_ia":
        from . import ia

        r = conexao.execute("SELECT * FROM ia_propostas WHERE id::text = %s AND usuario_id = %s", (str(parametros.get("proposta")), usuario_id)).fetchone()
        return [x["operacao"] for x in ia.abrir_passos(chaveiro, r["id"], r["passos_selado"])] if r else []
    return []


def conferir_fila(conexao, config, *, op: catalogo.Operacao, solicitante_id: uuid.UUID, versoes: list[dict], chave_idempotencia: str | None = None) -> None:
    """Antes de enfileirar: quantos trabalhos a pessoa já tem abertos e quanto as entradas ocupam na memória do trabalhador."""
    soma = sum(v["tamanho"] for v in versoes)
    if soma > config.max_soma_mb * 1024 * 1024:
        raise ErroTrabalho("entradas_grandes", f"Os arquivos somados passam de {config.max_soma_mb:.0f} MB. Divida em partes menores.")
    conferir_tamanho(config, op, soma)
    if chave_idempotencia and conexao.execute("SELECT 1 FROM trabalhos WHERE solicitante_id = %s AND chave_idempotencia = %s",
                                              (solicitante_id, chave_idempotencia)).fetchone():
        return   # repetição de um pedido já aceito: devolve o mesmo trabalho
    n = conexao.execute("SELECT count(*) AS n FROM trabalhos WHERE solicitante_id = %s AND estado IN ('pendente', 'executando')",
                        (solicitante_id,)).fetchone()["n"]
    if n >= config.max_trabalhos_abertos:
        raise ErroTrabalho("fila_cheia", f"Você já tem {n} trabalhos em andamento. Aguarde alguns terminarem.")


# ---------------------------------------------------------------------------- enfileirar
def enfileirar(conexao, chaveiro, *, operacao: str, parametros: dict, entradas: list[uuid.UUID], solicitante_id: uuid.UUID,
               canal: str, chave_idempotencia: str | None = None, max_tentativas: int | None = None,
               lote_id: uuid.UUID | None = None, escopos: list[str] | None = None, chave_id: uuid.UUID | None = None, origem: str = "pessoa") -> dict:
    """`escopos` e `chave_id` são os da credencial do pedido: o trabalho roda só com eles (nulos: a sessão da própria pessoa)."""
    op = catalogo.OPERACOES[operacao]
    tid = uuid.uuid4()
    selados = dict(parametros)
    for nome in catalogo.sigilosos(op):
        if selados.get(nome):
            selados[nome] = chaveiro.selar(catalogo.selar_valor(selados[nome]), f"trabalho:{tid}:{nome}")
    linha = conexao.execute(
        """INSERT INTO trabalhos (id, operacao, parametros, entradas, solicitante_id, canal, estado, max_tentativas, chave_idempotencia,
                                  lote_id, rastro, escopos, chave_id, origem)
           VALUES (%s, %s, %s, %s, %s, %s, 'pendente', %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (solicitante_id, chave_idempotencia) DO NOTHING RETURNING *""",
        (tid, operacao, json.dumps(selados), entradas, solicitante_id, canal, max_tentativas or op.tentativas, chave_idempotencia,
         lote_id, observabilidade.traceparent(), escopos, chave_id, origem),
    ).fetchone()
    if linha is None:  # repetição com a mesma chave de idempotência: devolve o trabalho existente
        return conexao.execute(
            "SELECT * FROM trabalhos WHERE solicitante_id = %s AND chave_idempotencia = %s", (solicitante_id, chave_idempotencia)
        ).fetchone()
    conexao.execute("SELECT pg_notify('autospdf_fila', %s)", (str(tid),))
    return linha


def pedir(conexao, config, chaveiro, p: Principal, op: catalogo.Operacao, parametros: dict, entradas: list, *, chave: str | None = None,
          lote_id: uuid.UUID | None = None, conferir=lambda versoes: None, origem: str = "pessoa") -> tuple[dict, list[dict]]:
    """Enfileira em nome de `p`, com a leitura de cada entrada conferida, e devolve o trabalho e as versões. `conferir(versoes)` é o que
    a operação exige além disso."""
    versoes = [versao_para_leitura(conexao, p, vid, f"operacao.{op.id}") for vid in entradas]
    if p.tipo != "sistema":   # a verificação que a política da instalação exige não conta no limite da pessoa
        conferir_fila(conexao, config, op=op, solicitante_id=p.usuario_id, versoes=versoes, chave_idempotencia=chave)
        conferir_passos(config, sequencia(conexao, chaveiro, p.usuario_id, op.id, parametros), sum(v["tamanho"] for v in versoes))
    conferir(versoes)
    t = enfileirar(conexao, chaveiro, operacao=op.id, parametros=parametros, entradas=[v["id"] for v in versoes], solicitante_id=p.usuario_id,
                   canal=p.canal, chave_idempotencia=chave, lote_id=lote_id, escopos=None if p.tipo == "sessao" else sorted(p.escopos), chave_id=p.chave_id,
                   origem=origem)
    auditoria.de(conexao, p, "trabalho.criar", "trabalho", t["id"], detalhe={"operacao": op.id, "entradas": [str(v["id"]) for v in versoes],
                                                                             **({"lote": str(lote_id)} if lote_id else {})})
    return t, versoes


def cancelar(conexao, p: Principal, trabalho_id) -> dict | None:
    """O trabalho cancelado, ou None se não é da pessoa ou já terminou."""
    t = conexao.execute("""UPDATE trabalhos SET estado = 'cancelado', concluido_em = now(), lease_ate = NULL, parametros = '{}'::jsonb
                            WHERE id::text = %s AND solicitante_id = %s AND estado IN ('pendente', 'executando') RETURNING *""",
                        (str(trabalho_id), p.usuario_id)).fetchone()
    if t is not None:
        auditoria.de(conexao, p, "trabalho.cancelar", "trabalho", t["id"])
    return t


def publico(t: dict) -> dict:
    """Visão do trabalho para o usuário: sem parâmetros sigilosos."""
    op = catalogo.OPERACOES.get(t["operacao"])
    params = dict(t["parametros"] or {})
    for nome in catalogo.sigilosos(op) if op else ():
        if nome in params:
            params[nome] = "••••"
    return {
        "id": str(t["id"]), "operacao": t["operacao"], "nome": op.nome if op else t["operacao"], "estado": t["estado"], "parametros": params,
        "entradas": [str(e) for e in t["entradas"]], "canal": t["canal"], "tentativas": t["tentativas"],
        "progresso": t.get("progresso") if t["estado"] == "executando" else None,
        "resultado": {k: v for k, v in (t["resultado"] or {}).items() if not k.startswith("_")} if t["resultado"] else None, "erro": ({"codigo": t["erro_codigo"], "mensagem": t["erro_mensagem"]} if t["erro_codigo"] else None),
        "criado_em": t["criado_em"].isoformat(), "concluido_em": t["concluido_em"].isoformat() if t["concluido_em"] else None,
        "lote_id": str(t["lote_id"]) if t.get("lote_id") else None,
    }


# ---------------------------------------------------------------------------- executor
@dataclass
class Saida:
    dados: bytes
    nome: str
    origem: int | None = None  # posição da única entrada que gerou esta saída; None = todas
    final: str | None = None  # fim do nome que identifica a parte (título do capítulo); mantido nas automações
    avulsa: bool = False  # arquivo à parte, sempre novo: não conta para o resultado virar versão nova do original


class Executor:
    def __init__(self, banco, arm: Armazenamento, stirling: Stirling, pdfcraft: PdfCraft | None, config, nome: str | None = None,
                 verificador=None, apto=None, rastreador=None, medidor=None) -> None:
        self.banco = banco
        self.rastreador = rastreador or observabilidade.Rastreador()   # desligado por padrão (ADR 61)
        self.medidor = medidor
        self.arm = arm
        self.stirling = stirling
        self.pdfcraft = pdfcraft
        self.verificador = verificador  # cliente HTTP do serviço isolado (modo "servico")
        self.config = config
        self.consultas = consultas_cliente.cliente(config)
        self.nome = nome or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self.ao_estourar: Callable[[dict], None] | None = None   # chamada quando um trabalho passa do prazo total
        self.estourado = False
        self.memoria = memoria.Orcamento(LUGARES)   # iniciar_trabalhadores põe o mesmo em todas as linhas do processo
        self.apto = apto  # função: o nó passou nas conferências do conjunto (ADR 60)? Inapto não pega trabalho.

    # -- fila
    def reivindicar(self) -> dict | None:
        if self.apto is not None and not self.apto():
            return None
        with self.banco.conexao() as c:
            # Trabalhos cujo prazo venceu sem tentativas restantes viram falha definitiva.
            for t in c.execute(
                """UPDATE trabalhos SET estado = 'falhou', erro_codigo = 'tentativas_esgotadas',
                          erro_mensagem = 'O processamento foi interrompido repetidamente e não pôde ser concluído.',
                          concluido_em = now(), lease_ate = NULL, executor = NULL
                    WHERE estado = 'executando' AND lease_ate < now() AND tentativas >= max_tentativas
                    RETURNING id, solicitante_id, canal, operacao, origem, chave_id, criado_em""",
            ).fetchall():
                op = catalogo.OPERACOES.get(t["operacao"])   # as senhas saem da fila também neste fim
                if op and catalogo.sigilosos(op):
                    c.execute("UPDATE trabalhos SET parametros = parametros - %s::text[] WHERE id = %s", (list(catalogo.sigilosos(op)), t["id"]))
                auditoria.registrar(c, acao="trabalho.falhou", resultado="falha", canal=t["canal"], ator_tipo="sistema",
                                    objeto_tipo="trabalho", objeto_id=t["id"], detalhe={"codigo": "tentativas_esgotadas"})
                notificacoes.do_trabalho(c, self.config, t, falhou=True)
            # Rodízio entre pessoas: primeiro quem tem menos trabalhos rodando, depois quem foi atendido há mais tempo.
            # Dentro da mesma pessoa vale a ordem de chegada. Um lote grande não segura os pedidos dos outros.
            return c.execute(
                """WITH prontos AS (
                       SELECT DISTINCT solicitante_id FROM trabalhos
                        WHERE ((estado = 'pendente' AND (esperar_ate IS NULL OR esperar_ate < now()))
                               OR (estado = 'executando' AND lease_ate < now())) AND tentativas < max_tentativas),
                   vez AS (
                       SELECT p.solicitante_id,
                              (SELECT count(*) FROM trabalhos r WHERE r.solicitante_id = p.solicitante_id
                                  AND r.estado = 'executando' AND r.lease_ate >= now()) AS rodando,
                              (SELECT max(r.iniciado_em) FROM trabalhos r WHERE r.solicitante_id = p.solicitante_id) AS ultimo
                         FROM prontos p)
                   UPDATE trabalhos SET estado = 'executando', tentativas = tentativas + 1, executor = %s,
                          lease_ate = now() + make_interval(secs => %s), iniciado_em = coalesce(iniciado_em, now()), progresso = NULL
                    WHERE id = (SELECT t.id FROM trabalhos t JOIN vez v ON v.solicitante_id = t.solicitante_id
                                 WHERE ((t.estado = 'pendente' AND (t.esperar_ate IS NULL OR t.esperar_ate < now()))
                                        OR (t.estado = 'executando' AND t.lease_ate < now()))
                                   AND t.tentativas < t.max_tentativas
                                 ORDER BY v.rodando, v.ultimo NULLS FIRST, t.criado_em FOR UPDATE OF t SKIP LOCKED LIMIT 1)
                RETURNING *""",
                (self.nome, self.config.lease_s),
            ).fetchone()

    def _renovar(self, t: dict, parar: threading.Event) -> None:
        """Batimento: renova a posse do trabalho enquanto ele roda, até o prazo total, que recomeça a cada
        avanço (`_avancar`). Passado o prazo, o trabalho falha aqui mesmo, o que a execução ainda produzir é descartado
        (`_travar`) e quem dirige o processo é avisado, porque uma linha de execução presa não pode ser interrompida de fora."""
        tid = t["id"]
        while not parar.wait(max(0.05, min(max(5, self.config.lease_s // 3), self._fim - time.monotonic()))):
            estourou = time.monotonic() >= self._fim
            try:
                if estourou:
                    self._falhar(t, "tempo_excedido", "A operação passou do tempo máximo e foi interrompida. Tente com um arquivo "
                                 "menor ou com menos páginas.", False)
                    break
                with self.banco.conexao() as c:
                    c.execute(
                        "UPDATE trabalhos SET lease_ate = now() + make_interval(secs => %s) WHERE id = %s AND executor = %s AND estado = 'executando'",
                        (self.config.lease_s, tid, self.nome),
                    )
            except Exception:  # o batimento não derruba a execução; o prazo apenas não é renovado
                log.warning("falha ao renovar prazo do trabalho %s", tid)
                if estourou:   # sem banco: a posse vence sozinha
                    break
        else:
            return
        log.error("trabalho %s (%s) passou do prazo total", tid, t["operacao"])
        self.estourado = True
        if self.ao_estourar is not None:
            self.ao_estourar(t)

    def _avancar(self, feitas: int | None, total: int) -> None:
        """Entre as partes de um trabalho longo: mostra o andamento, recomeça o prazo e para se o trabalho foi cancelado."""
        t = self._trabalho
        self._fim = time.monotonic() + prazo_total(self._op)
        with self.banco.conexao() as c:
            if c.execute("UPDATE trabalhos SET progresso = %s WHERE id = %s AND executor = %s AND estado = 'executando' RETURNING id",
                         (None if feitas is None else json.dumps({"feitas": feitas, "total": total}), t["id"], self.nome)).fetchone() is None:
                raise TrabalhoEncerrado()

    def executar_pendentes(self, limite: int = 100) -> int:
        n = 0
        while n < limite and self.executar_um():
            n += 1
        return n

    def laco(self, parar: threading.Event, intervalo: float = 1.0) -> None:
        while not parar.is_set():
            try:
                if not self.executar_um():
                    parar.wait(intervalo)
            except Exception:
                log.exception("erro no laço do trabalhador")
                parar.wait(intervalo)

    def executar_um(self) -> bool:
        t = self.reivindicar()
        if t is None:
            return False
        parar = threading.Event()
        self._trabalho, self._op = t, catalogo.OPERACOES.get(t["operacao"])
        self._fim = time.monotonic() + prazo_total(self._op)
        batimento = threading.Thread(target=self._renovar, args=(t, parar), daemon=True)
        batimento.start()
        self._resultado = "concluido"
        atributos = {"autospdf.operacao": t["operacao"], "autospdf.trabalho.id": str(t["id"]), "autospdf.canal": t["canal"],
                     "autospdf.trabalho.tentativa": t["tentativas"]}
        with self.rastreador.trecho(f"trabalho {t['operacao']}", "consumidor", t.get("rastro") or "", atributos) as tr:
            try:
                self._executar_protegido(t, parar)
            finally:
                tr.atributo("autospdf.resultado", self._resultado)
                if self._resultado != "concluido":
                    tr.erro(self._erro_codigo or "falha")
                    tr.atributo("autospdf.erro.codigo", self._erro_codigo)
                if self.medidor is not None:
                    self.medidor.trabalho(self._resultado)
        return True

    def _executar_protegido(self, t: dict, parar: threading.Event) -> None:
        self._erro_codigo = None
        try:
            self._executar(t)
        except TrabalhoEncerrado:
            self._resultado = "cancelado"
            log.info("trabalho %s encerrado no meio: cancelado ou em outro executor", t["id"])
        except SemPermissao as e:
            self._falhar(t, "sem_permissao", e.mensagem, False)
        except NaoEncontrado:
            self._falhar(t, "acesso_revogado", "O acesso a um dos arquivos de entrada não está mais disponível para quem pediu a operação.", False)
        except ErroTrabalho as e:
            self._falhar(t, e.codigo, e.mensagem, e.retentavel)
        except ErroNucleo as e:
            log.warning("núcleo falhou no trabalho %s: %s (%s)", t["id"], e.codigo, e.status)
            self._falhar(t, e.codigo, e.mensagem, e.codigo in _NUCLEO_DE_NOVO)
        except pdf_util.ArquivoInvalido as e:
            self._falhar(t, e.codigo, "O resultado produzido não é um PDF válido: " + e.mensagem, False)
        except ferramentas_pdf.ErroPdf as e:
            self._falhar(t, e.codigo, e.mensagem, False)
        except certificados.ErroCertificado as e:
            self._falhar(t, e.codigo, e.mensagem, False)
        except DestinoIndisponivel as e:   # configuração do servidor (ADR 63): outro servidor apto pode gravar
            log.error("trabalho %s: %s", t["id"], e)
            self._falhar(t, "destino_indisponivel", "O local de armazenamento da organização não está disponível neste servidor.", True)
        except CotaExcedida:
            self._falhar(t, "cota_excedida", "A organização chegou ao limite de armazenamento: o resultado não foi gravado. Exclua "
                         "arquivos ou peça mais espaço à administração da instalação.", False)
        except Exception:
            log.exception("falha interna no trabalho %s", t["id"])
            self._falhar(t, "falha_interna", "Falha interna ao processar. A equipe técnica pode consultar o registro técnico.", True)
        finally:
            parar.set()
            if t["operacao"] in conversoes.OPERACOES.values():
                envios.acertar(self.banco, self.arm, t["solicitante_id"])   # recusado: as partes saem já, sem esperar a limpeza

    # -- execução
    def _executar(self, t: dict) -> None:
        op = catalogo.OPERACOES.get(t["operacao"])
        if op is None:
            raise ErroTrabalho("operacao_desconhecida", "Operação desconhecida.")
        if op.id in conversoes.OPERACOES.values():
            return self._converter_envio(t, op)
        with self.banco.conexao() as c:
            p = _quem_pediu(c, t)
            versoes = [versao_para_leitura(c, p, vid, "trabalho.executar") for vid in t["entradas"]]
            conferir_tamanho(self.config, op, sum(v["tamanho"] for v in versoes))   # trabalho anterior ao limite, ou pedido pela política da instalação
            registros = [self.arm.registro(c, v["blob_id"]) for v in versoes]
        soma = sum(v["tamanho"] for v in versoes)
        op = self._op = capacidade.com_prazo(op, soma)
        with self._lugar_na_memoria(capacidade.parte_da_memoria(self.config, op, soma, bool((t["parametros"] or {}).get("pagina_indice")))):
            self._com_as_entradas(t, op, p, versoes, [self.arm.carregar(r) for r in registros])

    @contextmanager
    def _lugar_na_memoria(self, parte: float):
        """Dois arquivos grandes ao mesmo tempo não cabem onde um cabe: o segundo espera o primeiro terminar."""
        while True:
            try:
                reserva = self.memoria.reservar(int(parte * self.memoria.total), self)
                break
            except memoria.Ocupado:
                self._avancar(None, 0)   # a espera não conta no prazo, e quem cancelou não fica na fila
        with reserva:
            self._avancar(None, 0)
            try:
                yield
            finally:
                if parte > 0.1:
                    memoria.devolver_ao_sistema()

    # -- Office e imagens que chegaram em partes (ADR 83)
    def _converter_envio(self, t: dict, op: catalogo.Operacao) -> None:
        with self.banco.conexao() as c:
            envio, _, _ = self._envio_vigente(c, t)
            partes = envios.registros(c, self.arm, envio["id"])
        tamanho = envio["tamanho"]
        conferir_tamanho(self.config, op, tamanho)   # a memória pode ter diminuído enquanto o arquivo chegava
        op = self._op = capacidade.com_prazo(op, tamanho)
        with self._lugar_na_memoria(capacidade.parte_da_memoria(self.config, op, tamanho)):
            try:
                feito = self._convertido(t, op, envio, partes)
            except conversoes.ConversaoRecusada as ex:
                raise ErroTrabalho(ex.codigo, ex.mensagem) from None
            except riscos.RiscoRecusado as ex:   # sem o aceite, as partes ficam para a pessoa responder (envios.acertar)
                raise ErroTrabalho(ex.codigo, ex.mensagem) from None
            pdf_util.validar_pdf(feito.pdf, self.config.max_resultado_bytes)
            self._publicar_envio(t, op, feito)

    def _convertido(self, t: dict, op: catalogo.Operacao, envio: dict, partes: list[dict]) -> conversoes.Convertido:
        params, opcoes = t["parametros"], envio["opcoes"]
        arquivos, sha256 = conversoes.repartir(envios.blocos(self.arm, partes), opcoes.get("tamanhos") or [envio["tamanho"]])
        if params.get("sha256") and params["sha256"] != sha256:
            raise ErroTrabalho("arquivo_corrompido", "O arquivo montado é diferente do que saiu do seu computador. Envie de novo.")
        if envio["tipo"] == "office":
            return conversoes.office_em_pdf(self.stirling, self.config, envio["nome"], arquivos[0], aceite=params.get("aceite") or "", canal=t["canal"],
                                            max_expandido=office.max_expandido(envio["tamanho"]), timeout_s=op.timeout_s)
        return conversoes.imagens_em_pdf(self.stirling, arquivos, ajuste=opcoes["ajuste"], cores=opcoes["cores"], timeout_s=op.timeout_s,
                                         deitar=opcoes.get("deitar", True), tiff=not envio["celular_id"],
                                         rotulo="Foto" if envio["celular_id"] else "Imagem")

    def _envio_vigente(self, c, t: dict, *, travar: bool = False) -> tuple[dict, Principal, dict | None]:
        """O envio, quem o fez e a sessão do celular, como estão agora: a espera na fila e a conversão demoram."""
        try:
            p = _quem_pediu(c, t)
        except NaoEncontrado:
            raise ErroTrabalho("acesso_revogado", envios.ACESSO_REVOGADO) from None
        p = dataclasses.replace(p, tipo="celular" if t["canal"] == "celular" else "chave_api" if t["chave_id"] else "sessao", chave_id=t["chave_id"])
        envio = envios.do_trabalho(c, t["id"], travar=travar)
        if envio is None:
            raise TrabalhoEncerrado()
        try:
            return envio, p, celular.ainda_aberta(c, envio, travar=travar)
        except envios.ErroEnvio as ex:
            raise ErroTrabalho(ex.codigo, ex.mensagem) from None

    def _publicar_envio(self, t: dict, op: catalogo.Operacao, feito: conversoes.Convertido) -> None:
        with self.banco.conexao() as c:
            if not self._travar(c, t):
                return
            envio, p, sessao = self._envio_vigente(c, t, travar=True)
            sobras = envios.soltar(c, envio["id"])   # antes de gravar: na cota, as partes dão lugar ao PDF
            nome = envio["nome"].rpartition(".")[0] if envio["tipo"] == "office" else envio["nome"]
            d, v = servicos.criar_documento(c, self.arm, dono_id=p.usuario_id, nome=nome, pasta=envio["pasta"], dados=feito.pdf)
            fotos = len(envio["opcoes"].get("tamanhos", []))
            if sessao is not None:
                celular.registrar(c, p, sessao, v, envio["tamanho"], fotos)
            else:
                auditoria.de(c, p, f"documento.{op.id}", "documento", d["id"],
                             detalhe={"versao": str(v["id"]), **({"imagens": fotos} if fotos else {"formato": feito.formato})})
            if feito.aceito:
                auditoria.de(c, p, "risco.aceitar", "documento", d["id"], detalhe={**feito.aceito, "versao": str(v["id"])})
            corpo = {"id": str(d["id"]), "nome": d["nome"], "pasta": d["pasta"], "versao_atual": servicos.versao_publica(c, v), "avisos": list(feito.avisos)}
            corpo["automacao"] = chegada.disparar_pasta(c, self.config, self.arm.chaveiro, p, d, v)
            envios.terminar(c, envio["id"], json.dumps(corpo))
            self._concluir(c, t, op, {"saidas": [{"documento_id": str(d["id"]), "versao_id": str(v["id"]), "numero": v["numero"], "paginas": v["paginas"],
                                                  "sha256": v["sha256"], "tamanho": v["tamanho"]}]})
        envios.apagar_objetos(self.arm, sobras)

    def _com_as_entradas(self, t: dict, op: catalogo.Operacao, p, versoes: list[dict], entradas: list[bytes]) -> None:
        params = dict(t["parametros"] or {})
        for nome in catalogo.sigilosos(op):
            if params.get(nome):
                params[nome] = catalogo.abrir_valor(op, nome, self.arm.chaveiro.abrir(params[nome], f"trabalho:{t['id']}:{nome}"))
        if op.altera_conteudo and any(v["assinado"] for v in versoes) and not params.get("confirmar_alteracao_assinado"):
            raise AssinaturaRequerConfirmacao()
        self._expandir_paginas(op, params, entradas)
        if op.id in ("anotar", "desenhar"):
            params["_autor"] = p.nome or ""
        if op.risco:   # o aceite vem do servidor, gravado no pedido; a administração pode ter proibido enquanto ele esperava
            r = riscos.RISCOS[op.risco]
            if not riscos.permitido(self.config, op.risco):
                raise ErroTrabalho("risco_proibido", r.proibido)
            if params.get("_risco_aceito") != r.aceite:
                raise ErroTrabalho("risco_requer_aceite", f"{r.titulo}: falta a declaração de aceite de riscos.")

        if op.id == "verificar_tarjas":
            r = self._auditar(entradas[0])
            self._publicar_verificacao(t, versoes[0], r)
            return
        if op.id == "comparar":
            relatorio = self._comparar_aparencia(*entradas) if params.get("modo") == "aparencia" else ferramentas_pdf.comparar(entradas[0], entradas[1])
            self._publicar_relatorio(t, op, versoes, {"comparacao": {"resumo": relatorio["resumo"]}}, relatorio)
            return
        if op.id == "validar_assinaturas":
            assinaturas = [_assinatura_publica(a) for a in self.stirling.validar_assinaturas(entradas[0])]
            self._publicar_relatorio(t, op, versoes, icp_guarda.relatorio(self.banco, icp_rede.cliente(self.config), entradas[0], assinaturas, params["mostrar_cpf"]))
            return
        if op.id in ("informacoes_pdf", "verificar_pdfa", "javascript_pdf", "informacao_oculta", "verificar_acessibilidade"):
            self._inspecionar(t, op, versoes, entradas[0])
            return
        if op.id == "verificar_prompts_citacoes":
            self._verificar_prompts_citacoes(t, op, versoes, entradas, params)
            return
        if op.id == "executar_javascript":
            self._executar_javascript(t, op, p, versoes, entradas[0], params)
            return
        if op.id == "renomear_pelo_titulo":
            self._renomear_pelo_titulo(t, op, versoes[0], entradas[0])
            return
        if op.id == "ler_ocr":
            self._ler_ocr(t, op, versoes[0], entradas[0], params)
            return
        if op.id == "ler_paragrafos":
            self._ler_paragrafos(t, op, versoes[0], entradas[0], params)
            return
        if op.saida == "arquivo":
            nome, tipo, dados, conferencia = self._exportar(op, versoes[0], entradas[0], params)
            if pdf_util.cifrado(entradas[0]):
                conferencia = {**(conferencia or {}), "observacoes": [*((conferencia or {}).get("observacoes") or []), "O original tem restrições de uso (uma senha "
                                                                      "de permissões), e o arquivo gerado saiu sem elas."]}
            self._publicar_arquivo(t, op, versoes, nome, tipo, dados, conferencia)
            return
        verificar = op.verificar_apos
        if op.id == "unir":
            saidas, conferencia = self._unir(versoes, entradas, params)
        elif op.id == "assinar_certificado":
            if params.get("_pedido_assinatura"):  # falha cedo se o pedido foi cancelado ou mudou (a conferência final repete)
                with self.banco.conexao() as c:
                    self._vez_no_pedido(c, params["_pedido_assinatura"], t, versoes[0], travar=False)
            saidas, conferencia = self._assinar(t, op, versoes[0], entradas[0], params)
        elif op.id == "assinar_token":
            saidas, conferencia = self._assinar_token(t, op, versoes[0], entradas[0], params)
        elif op.id == "assinatura_visual":
            saidas, conferencia = self._assinatura_visual(op, versoes[0], entradas[0], params)
        elif op.id == "sobrepor":
            saidas, conferencia = self._sobrepor(op, versoes[0], entradas[0], entradas[1], params)
        elif op.id == "bates_varios":
            saidas, conferencia = self._bates(op, versoes, entradas, params)
        elif op.id == "criar_portfolio":
            documentos = [(servicos.nome_seguro(v["documento_nome"]), d) for v, d in zip(versoes, entradas)]
            feito = anexos.criar_portfolio(self.stirling, documentos, params["titulo"], params.get("outros_arquivos"))
            saidas, conferencia = self._saida_unica(op, versoes[0], feito)
        elif op.id == "executar_automacao":
            saidas, conferencia, verificar = self._automacao(t, versoes[0], entradas, params)
        elif op.id == "executar_proposta_ia":
            saidas, conferencia, verificar = self._proposta_ia(t, versoes[0], entradas, params)
        elif op.id == "gravar_comentarios":
            saidas, conferencia = self._gravar_comentarios(op, versoes[0], entradas[0], params)
        elif op.id == "aplicar_revisao_ocr":
            saidas, conferencia = self._aplicar_ocr(t, op, versoes[0], entradas[0], params)
        elif op.id == "editar_paragrafos":
            saidas, conferencia = self._aplicar_paragrafos(t, op, versoes[0], entradas[0], params)
        else:
            saidas, conferencia = self._passo(op, versoes[0], entradas[0], params)
        if len(entradas) == 1 and op.id != "remover_senha" and pdf_util.cifrado(entradas[0]) and not all(pdf_util.cifrado(s.dados) for s in saidas):
            conferencia = {**conferencia, "observacoes": [*(conferencia.get("observacoes") or []), "O original tem restrições de uso (uma senha de permissões), e o "
                                                          "resultado saiu sem elas. Se precisar delas, use “Proteger com senha”."]}
        verificacoes = [self._auditar(s.dados) for s in saidas] if verificar else None
        self._publicar_documentos(t, op, p, versoes, saidas, params, conferencia, verificacoes)

    @staticmethod
    def _expandir_paginas(op: catalogo.Operacao, params: dict, entradas: list[bytes]) -> None:
        """ "pares", "impares" e "8-" viram números aqui, quando já se sabe quantas páginas o arquivo tem."""
        for p in op.parametros:
            v = params.get(p.nome) if p.tipo == "paginas" else None
            if v and (v.endswith("-") or "-," in v or "pares" in v):
                params[p.nome] = layout.expandir_paginas(v, ferramentas_pdf.info_paginas(entradas[0])["paginas"])

    def _passo(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Operação de uma entrada que devolve PDF: usada direto e como passo de automação.

        Na conferência que volta, `resumo` é a frase que diz o que aconteceu, `avisos` o que a pessoa precisa conferir e `observacoes` o que vale saber."""
        if op.id == "organizar_paginas":
            novo = ferramentas_pdf.organizar(dados, params["plano"])
            pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
            conferencia = ferramentas_pdf.conferir_organizacao(dados, novo, params["plano"])
            if conferencia["estado"] == "divergente":
                raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou páginas fora do plano. O resultado foi descartado.")
            base = servicos.nome_seguro(versao["documento_nome"])[:-4]
            return [Saida(novo, f"{base}{op.sufixo}.pdf")], conferencia
        if op.id == "ocr":
            return self._ocr(op, versao, dados, params)
        if op.id == "comprimir":
            return self._comprimir(op, versao, dados, params)
        if op.id == "converter_pdfa":
            return self._pdfa(op, versao, dados, params)
        if op.id == "tarjar_regioes":
            return self._tarjar_regioes(op, versao, dados, params)
        if op.id == "reorganizar_paginas":
            return self._reorganizar(op, versao, dados, params)
        if op.id == "remover_em_branco":
            return self._em_branco(op, versao, dados, params)
        if op.id == "endireitar_paginas":
            return self._endireitar(op, versao, dados, params)
        if op.id == "tarjar_texto":
            return self._tarjar_texto(op, versao, dados, params)
        if op.id in ("preencher_formulario", "criar_campos", "editar_campos"):
            return self._formulario(op, versao, dados, params)
        if op.id == "adicionar_anexos":
            return self._anexar(op, versao, dados, params)
        if op.id == "renomear_anexo":
            return self._saida_unica(op, versao, anexos.renomear(self.stirling, dados, params["anexo"], params["novo_nome"]))
        if op.id == "excluir_anexos":
            return self._saida_unica(op, versao, anexos.excluir(self.stirling, dados, params["anexos"]))
        if op.id == "achatar_portfolio":
            return self._saida_unica(op, versao, anexos.achatar_portfolio(self.stirling, dados))
        if op.id in ("dividir_tamanho", "dividir_capitulos", "dividir_qr"):
            return self._dividir(op, versao, dados, params)
        if op.id == "dividir_secoes":
            return self._secoes(op, versao, dados, params)
        if op.id == "cabecalho_rodape":
            return self._cabecalho(op, versao, dados, params)
        if op.id == "numerar_paginas":
            return self._numerar(op, versao, dados, params)
        if op.id in ("remover_informacao_oculta", "remover_anotacoes", "recuperar_revisao", "corrigir_acessibilidade"):
            return self._oculto_acessibilidade(op, versao, dados, params)
        if op.id == "ajustar_imagem":
            return self._ajustar_imagem(op, versao, dados, params)
        if op.id in ("recortar", "remover_margens"):
            return self._recortar(op, versao, dados, params)
        if op.id in imagem_cor.OPERACOES_PDF:
            return self._imagem_cor(op, versao, dados, params)
        if op.id == "incorporar_fontes":
            return self._incorporar_fontes(op, versao, dados, params)
        if op.id == "remover_assinatura_digital":
            return self._remover_assinatura(op, versao, dados)
        if op.id == "carimbo_tempo":
            return self._carimbo_tempo(op, versao, dados)
        if op.id in ("anotar", "desenhar", "substituir_texto"):
            return self._editar_pagina(op, versao, dados, params)
        if op.fixar_paginas:
            return self._layout(op, versao, dados, params)
        if op.id == "proteger_senha":
            try:
                saidas, _ = self._transformar(op, versao, dados, params)
            except ErroNucleo as e:
                if e.status == 403 and pdf_util.cifrado(dados):
                    raise ErroTrabalho("ja_protegido", "Este PDF já tem uma senha de permissões, e só com ela se muda a proteção. Use “Remover senha” com essa senha "
                                                       "e proteja o resultado.") from e
                raise
            return saidas, protecao.conferir_senha(saidas[0].dados, params)
        if op.id == "remover_senha":
            return self._remover_senha(op, versao, dados, params)
        if op.id == "metadados":
            saidas, _ = self._transformar(op, versao, self._sem_restricoes(dados), params, metadados.campos(params))
            return saidas, metadados.conferir(saidas[0].dados, params)
        if op.id == "sanitizar":
            dados = self._sem_restricoes(dados)
        if op.id == "achatar":
            return self._achatar(op, versao, dados, params)
        if op.id == "marca_dagua":
            protecao.conferir_repeticoes(dados, *protecao.medidas_da_marca(params), params["rotacao"])
            if params.get("rasterizar"):
                dados = self._como_vista(dados)
        return self._transformar(op, versao, dados, params)

    def _remover_senha(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Com a senha de permissões saem as duas senhas e as restrições. No pedido simples o núcleo deixa as restrições, com uma senha nova que
        ninguém conhece: ele fica para quem só tem a senha de abrir."""
        if b"/Encrypt" not in dados:
            return [Saida(dados, versao["documento_nome"])], {"estado": "sem_mudanca", "resumo": "Este PDF não tem senha nem restrições de uso. Nada mudou."}
        try:
            try:
                saidas, conferencia = self._transformar(op, versao, dados, params, [("removeAll", "true")])
            except ErroNucleo as e:
                if e.status != 403:
                    raise
                saidas, conferencia = self._transformar(op, versao, dados, params)
        except ErroNucleo as e:
            if e.codigo == "pdf_invalido" and pdf_util.cifrado(dados):
                raise ErroTrabalho("senha_incorreta", "A senha informada não é a deste PDF. Confira e tente de novo.") from e
            raise
        if pdf_util.cifrado(saidas[0].dados):
            return saidas, {**conferencia, "resumo": "O arquivo agora abre sem senha.", "avisos": [
                "As restrições de uso (imprimir, copiar ou alterar) continuam no resultado, porque a senha informada é a de abrir. Para tirá-las também, faça de "
                "novo no original, com a senha de permissões."]}
        return saidas, {**conferencia, "resumo": "O arquivo agora abre sem senha e sem restrições de uso."}

    def _sem_restricoes(self, dados: bytes) -> bytes:
        """O PDF que abre sem senha, mas tem uma de permissões. Em quase tudo o núcleo a tira ao abrir; em “Metadados” e “Sanitizar” ele esquece
        e não consegue gravar, e o conversor para preto e branco recusa o arquivo. Girar 0 grau grava as mesmas páginas sem ela, e o resultado
        avisa que saiu sem as restrições."""
        if not pdf_util.cifrado(dados):
            return dados
        livre = self.stirling.chamar(catalogo.OPERACOES["girar"].endpoint, [("entrada.pdf", dados)], [("angle", "0")], timeout_s=self._op.timeout_s).conteudo
        self._avancar(None, 0)
        return livre

    def _achatar(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        paginas, sumiu = _quantas_paginas(dados), None
        if params.get("somente_formularios", True):
            dados = layout.com_desenho(dados)
        else:
            sumiu = protecao.sem_desenho(dados) if paginas is not None else None
            dados = self._fixar(dados)[0]  # o núcleo desenha a imagem da página girada na caixa sem rotação
        try:
            saidas, conferencia = self._transformar(op, versao, dados, params)
        except ErroNucleo as e:
            if "megapixel" in (e.tecnico or ""):
                raise ErroTrabalho("resolucao_grande", f"Uma das páginas é grande demais para virar imagem em {params.get('resolucao') or 300} DPI neste "
                                   "servidor. Escolha uma resolução menor.") from e
            raise
        if paginas is None:   # o núcleo abre arquivos que o pypdf não lê
            return saidas, {**conferencia, "observacoes": ["Não foi possível conferir se todas as páginas estão no resultado. Confira o número de páginas."]}
        if _quantas_paginas(saidas[0].dados) != paginas:   # o núcleo pula, sem avisar, a página que não consegue desenhar
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou páginas a mais ou a menos. O resultado foi descartado.")
        return saidas, {"estado": "conferida", "leitor": "pypdf"} | ({"observacoes": [sumiu]} if sumiu else {})

    def _numerar(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """O núcleo só recebe o arquivo como “entrada.pdf”: o nome do documento vai já escrito no texto."""
        escolhidas = params.get("paginas") if params.get("paginas") != "all" else ""
        try:
            tamanhos = ferramentas_pdf.info_paginas(dados)["tamanhos"]
        except ferramentas_pdf.ErroPdf:
            if escolhidas:
                raise
            tamanhos = []   # o núcleo abre arquivos que o pypdf não lê: neles o texto vai sem a conta da largura
        paginas = imagem_cor.expandir_paginas(escolhidas, len(tamanhos)) if tamanhos else []
        dados = rubrica.fechar(dados)
        texto, avisos = imagem_cor.texto_da_numeracao(params, versao["documento_nome"], {n: tamanhos[n - 1][0] for n in paginas}, len(tamanhos))
        params = {**params, "texto": texto}
        if escolhidas:   # o núcleo ignora a página que não existe e numera na ordem escrita
            params["paginas"] = ",".join(map(str, paginas))
        try:
            saidas, conferencia = self._transformar(op, versao, dados, params)
        except ErroNucleo as e:
            raise imagem_cor.traduzir_erro(op.id, e, params) from e
        return saidas, {**conferencia, **({"avisos": avisos} if avisos else {})}

    def _comprimir(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """ADR 93. A ordem das peças e a busca do tamanho estão em compressao.py; aqui, quem as executa e o que impede cada uma."""
        def impede(recurso: str, pdf: bytes) -> str:
            motor = self._motor()
            if motor is None or not motor.tem(recurso):
                return "Isso não está instalado neste servidor."
            maximo = capacidade.programa_mb(self.config, recurso)
            return f"O arquivo é grande demais para isso: neste servidor, o máximo é de {maximo:.0f} MB." if len(pdf) > maximo * memoria.MB else ""

        def vez(pdf: bytes) -> None:   # entre as etapas: recomeça o prazo e para se o trabalho foi cancelado
            self._avancar(None, 0)
            pdf_util.recolher(len(pdf))

        def nucleo(pdf: bytes, nivel: int) -> bytes:
            vez(pdf)
            novo = self.stirling.chamar(op.endpoint, [("entrada.pdf", pdf)], catalogo.campos_nucleo(op, {**params, "nivel": nivel}), timeout_s=op.timeout_s).conteudo
            pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
            return novo

        def traco(pdf: bytes, limiar: int) -> tuple[bytes, dict]:
            if motivo := impede("traco", pdf):
                raise ErroTrabalho("arquivo_grande_para_operacao" if "grande" in motivo else "recurso_ausente", f"As imagens não puderam passar para preto e branco. {motivo}")
            vez(pdf)
            novo, contas = self._pdfcraft(lambda m: m.preto_e_branco(pdf, limiar))
            pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
            return novo, contas

        def qpdf(pdf: bytes, *, web: bool) -> bytes:
            if motivo := impede("qpdf", pdf):
                raise compressao.SemRecurso(motivo)
            vez(pdf)
            try:
                novo = self._pdfcraft(lambda m: m.regravar(pdf, web=web))
                pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
            except (ErroTrabalho, pdf_util.ArquivoInvalido) as e:
                if e.codigo == "verificador_ocupado":   # a fila da plataforma espera a vez e repete
                    raise
                raise compressao.SemRecurso("O qpdf não conseguiu regravar este PDF.") from e
            if web and not compressao.abre_rapido(novo):
                raise compressao.SemRecurso("O qpdf não conseguiu regravar este PDF.")
            return novo

        r = compressao.comprimir(self._sem_restricoes(dados) if params.get("preto_branco") else dados, params, nucleo=nucleo, traco=traco, qpdf=qpdf)
        paginas = _quantas_paginas(dados)
        if r.mudou and paginas is not None and _quantas_paginas(r.pdf) != paginas:
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou páginas a mais ou a menos. O resultado foi descartado.")
        conferencia = {"estado": "sem_mudanca" if not r.mudou else "conferida" if paginas is not None else "nao_aplicavel", "resumo": r.resumo,
                       "avisos": r.avisos, "observacoes": r.observacoes}
        return [Saida(r.pdf if r.mudou else dados, f"{servicos.nome_seguro(versao['documento_nome'])[:-4]}{op.sufixo}.pdf")], conferencia

    def _imagem_cor(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Imagem e cor (PDF-30): uma ou mais chamadas ao núcleo e a conferência independente do resultado."""
        fim = time.monotonic() + op.timeout_s   # um prazo só para todas as chamadas
        vira = blocos.vira_imagem(op.id, params)
        por_bloco = vira and len(dados) > capacidade.nucleo_mb(self.config) * memoria.MB   # endireitar pode levar o arquivo ao núcleo: o que não cabe vai aos poucos
        if vira and not por_bloco:
            dados = self._como_vista(dados)
        if op.id in ("carimbo_texto", "adicionar_imagem", "carimbo_qr"):
            dados = rubrica.fechar(dados)
        atual = dados
        avisos, marcas, ancoras = [], {}, {}
        if op.id == "carimbo_texto":
            marcas, avisos = imagem_cor.marcas(versao["documento_nome"], params["texto"])
        params = {**params, "_marcas": marcas, "_avisos": avisos, "_ancoras": ancoras}   # quem monta as chamadas também avisa
        for campos, anexos_ in imagem_cor.chamadas(op, dados, params):
            resta = fim - time.monotonic()
            if resta <= 0:
                raise ErroTrabalho("tempo_excedido", "A operação passou do tempo máximo. Aplique em menos páginas por vez.")
            try:
                atual = self._nucleo(op, params, atual, lambda pdf, _p, c=campos, a=anexos_, s=resta: self.stirling.chamar(
                    op.endpoint, [("entrada.pdf", self._como_vista(pdf) if por_bloco else pdf)], c, timeout_s=s, anexos=a).conteudo)
            except ErroNucleo as e:
                raise imagem_cor.traduzir_erro(op.id, e, params) from e
            pdf_util.validar_pdf(atual, self.config.max_resultado_bytes)
        if ancoras:
            atual = imagem_cor.reancorar(atual, ancoras)
            pdf_util.validar_pdf(atual, self.config.max_resultado_bytes)
        conferencia = imagem_cor.conferir(op.id, dados, atual, params)
        if conferencia["estado"] != "conferida":
            raise ErroTrabalho("conferencia_divergente", "A conferência independente do resultado falhou: " + conferencia["motivo"]
                               + " O resultado foi descartado.")
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(atual, f"{base}{op.sufixo}.pdf")], {**conferencia, **({"avisos": [*conferencia.get("avisos", []), *avisos]} if avisos else {})}

    # ------------------------------------------------------------------ inspeção (PDF-31)
    def _inspecionar(self, t: dict, op: catalogo.Operacao, versoes: list[dict], dados: bytes) -> None:
        conferencia = None
        if op.id == "informacoes_pdf":
            resumo, relatorio = inspecao.informacoes(self.stirling, op, dados)
        elif op.id == "verificar_pdfa":
            resumo, relatorio = inspecao.pdfa(self.stirling, op, dados)
        elif op.id == "informacao_oculta":
            resumo, relatorio = oculto.relatorio(self._pdfcraft(lambda m: m.informacao_oculta(dados)))
        elif op.id == "verificar_acessibilidade":
            resumo, relatorio = acessibilidade.relatorio(self._pdfcraft(lambda m: m.verificar_acessibilidade(dados)))
        else:
            resumo, relatorio, conferencia = inspecao.javascript(self.stirling, op, dados)
        resultado = {"inspecao": resumo}
        if conferencia:
            resultado["conferencia"] = conferencia
        self._publicar_relatorio(t, op, versoes, resultado, relatorio)

    # ------------------------------------------------------------------ revisão de OCR (PDF-21)
    @staticmethod
    def _paginas_ocr(dados: bytes, texto: str) -> list[int] | None:
        total = ferramentas_pdf.info_paginas(dados)["paginas"]
        paginas = layout.lista_paginas(texto, total)
        if len(paginas) > revisao_ocr.MAX_PAGINAS:
            raise ErroTrabalho("paginas_demais", f"A revisão lê até {revisao_ocr.MAX_PAGINAS} páginas por vez e o pedido tem {len(paginas)}. "
                                                 f"Escolha as páginas (ex.: 1-{revisao_ocr.MAX_PAGINAS}).")
        return paginas if texto else None

    def _ler_ocr(self, t: dict, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> None:
        """Lê as páginas sem texto. A leitura inteira vai só para o relatório cifrado; o resultado tem contagens."""
        idioma, texto = params["idioma"], params.get("paginas") or ""
        paginas = self._paginas_ocr(dados, texto)
        with self._recorte(op, dados, paginas) as r:
            leitura = self._pdfcraft(lambda m: m.ler_ocr(r.pdf, idioma, paginas and r.levar(paginas)))
            leitura["paginas"] = r.trazer(leitura["paginas"])
        if not revisao_ocr.lidas(leitura):
            if any(p.get("pulada") == revisao_ocr.SEM_IDIOMA for p in leitura["paginas"]):
                raise ErroTrabalho("idioma_indisponivel", "O idioma escolhido não está instalado no Tesseract deste servidor. "
                                                          "Escolha outro idioma ou peça ao administrador para instalá-lo.")
            if any(p.get("pulada") == revisao_ocr.JA_TEM_TEXTO for p in leitura["paginas"]):
                raise ErroTrabalho("sem_paginas_digitalizadas", "As páginas escolhidas já têm texto: não há reconhecimento para revisar. "
                                                                "Para refazer o OCR de tudo, use “Reconhecer texto (OCR)” com “Refazer tudo”.")
            raise ErroTrabalho("ocr_sem_leitura", "Nenhuma das páginas escolhidas pôde ser lida pelo OCR.")
        relatorio = revisao_ocr.relatorio(leitura, versao_id=versao["id"], idioma=idioma, paginas=texto,
                                          ferramenta="PdfCraft (ocr_words) com Tesseract")
        self._publicar_relatorio(t, op, [versao], {"ocr": revisao_ocr.resumo(leitura, idioma)}, relatorio)

    def _leitura_guardada(self, t: dict, versao: dict, operacao: str, leitura_id: str, refazer: str) -> dict:
        """O relatório cifrado de um trabalho de leitura concluído, da mesma pessoa e da mesma versão (a API já conferiu;
        aqui se confere de novo, na hora de executar)."""
        with self.banco.conexao() as c:
            lt = c.execute("SELECT * FROM trabalhos WHERE id::text = %s AND solicitante_id = %s AND operacao = %s AND estado = 'concluido'",
                           (leitura_id, t["solicitante_id"], operacao)).fetchone()
            blob = (lt["resultado"] or {}).get("_relatorio_blob") if lt else None
            if blob is None:
                raise ErroTrabalho("leitura_indisponivel", f"A leitura não está mais guardada. {refazer}")
            if [str(x) for x in lt["entradas"]] != [str(versao["id"])]:
                raise ErroTrabalho("leitura_de_outra_versao", "Esta leitura foi feita em outra versão do arquivo.")
            return json.loads(self.arm.ler(c, uuid.UUID(blob)))

    def _aplicar_ocr(self, t: dict, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Relê com os parâmetros da leitura revisada, aplica as correções e só aceita o PDF se a releitura coincidir
        com a leitura revisada e a conferência independente passar."""
        rel = self._leitura_guardada(t, versao, "ler_ocr", params["leitura"], "Leia o texto de novo e refaça a revisão.")
        revisada = revisao_ocr.leitura_do_relatorio(rel)
        correcoes = params.get("correcoes") or []
        try:
            revisao_ocr.conferir_posicoes(revisada, correcoes)
        except revisao_ocr.CorrecaoInvalida as e:
            raise ErroTrabalho("parametro_invalido", f"Correções: {e}") from None
        paginas = self._paginas_ocr(dados, rel["paginas_pedidas"])
        with self._recorte(op, dados, paginas) as r:
            revisada, correcoes = {**revisada, "paginas": r.levar(revisada["paginas"])}, r.levar(correcoes)
            novo, releitura = self._pdfcraft(lambda m: m.aplicar_revisao_ocr(r.pdf, rel["idioma"], paginas and r.levar(paginas), correcoes))
            if not revisao_ocr.coincidem(revisada, releitura):
                raise ErroTrabalho("leitura_divergente", "A nova leitura das páginas não coincidiu com a que você revisou, então as posições das "
                                                         "correções não valem mais. Nada foi gravado. Leia o texto de novo e refaça a revisão.")
            pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
            conferencia = revisao_ocr.conferir(r.pdf, novo, revisada, correcoes)
            if conferencia["estado"] != "conferida":
                raise ErroTrabalho("conferencia_divergente", "A conferência independente do resultado falhou: " + conferencia["motivo"]
                                   + " O resultado foi descartado.")
            novo = r.devolver(novo, conteudo=True)
            conferencia["paginas"] = r.total or conferencia["paginas"]
        return [Saida(novo, f"{servicos.nome_seguro(versao['documento_nome'])[:-4]}{op.sufixo}.pdf")], conferencia

    # ------------------------------------------------------------------ editor livre de parágrafos (PDF-32)
    @staticmethod
    def _paginas_paragrafos(dados: bytes, texto: str) -> list[int]:
        paginas = layout.lista_paginas(texto, ferramentas_pdf.info_paginas(dados)["paginas"])
        if len(paginas) > paragrafos.MAX_PAGINAS:
            raise ErroTrabalho("paginas_demais", f"A edição lê até {paragrafos.MAX_PAGINAS} páginas por vez e o pedido tem {len(paginas)}. "
                                                 f"Escolha as páginas (ex.: 1-{paragrafos.MAX_PAGINAS}).")
        return paginas

    def _ler_paragrafos(self, t: dict, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> None:
        """Lê os parágrafos das páginas pedidas. A leitura inteira (texto e posição) vai só para o relatório cifrado; o
        resultado do trabalho tem contagens. O tamanho e a rotação das páginas vêm do pypdf, não do componente."""
        texto = params.get("paginas") or ""
        paginas = self._paginas_paragrafos(dados, texto)
        with self._recorte(op, dados, paginas) as r:
            lido = self._pdfcraft(lambda m: m.ler_paragrafos(r.pdf, r.levar(paginas)))
            geometria = paragrafos.geometria(r.pdf)
            leitura = {"paginas": r.trazer([
                {"pagina": p["pagina"], "largura": geometria[p["pagina"] - 1][0], "altura": geometria[p["pagina"] - 1][1],
                 "rotacao": geometria[p["pagina"] - 1][2], "paragrafos": p["paragrafos"]} for p in lido["paginas"]])}
        if not any(x for p in leitura["paginas"] for x in p["paragrafos"] if not x["recorte"]):
            raise ErroTrabalho("sem_texto_editavel", "As páginas escolhidas não têm texto editável. Em página digitalizada, use antes "
                                                     "“Reconhecer texto (OCR)” ou “Revisar texto reconhecido (OCR)”.")
        self._publicar_relatorio(t, op, [versao], {"edicao_texto": paragrafos.resumo(leitura)},
                                 paragrafos.relatorio(leitura, versao_id=versao["id"], paginas=texto))

    def _aplicar_paragrafos(self, t: dict, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Aplica as alterações sobre a leitura guardada. O PdfCraft lê as páginas de novo no mesmo processo, antes de editar:
        o PDF só é aceito se essa leitura coincidir com a que a pessoa viu e a conferência independente passar."""
        rel = self._leitura_guardada(t, versao, "ler_paragrafos", params["leitura"], "Abra o texto para edição de novo e refaça as alterações.")
        leitura = paragrafos.leitura_do_relatorio(rel)
        edicoes = params["edicoes"]
        try:
            paragrafos.conferir_referencias(leitura, edicoes)
        except paragrafos.EdicaoInvalida as e:
            raise ErroTrabalho("parametro_invalido", f"Alterações: {e}") from None
        paginas = sorted({e["pagina"] for e in edicoes})
        with self._recorte(op, dados, paginas) as r:
            leitura, edicoes = {"paginas": r.levar([p for p in leitura["paginas"] if p["pagina"] in paginas])}, r.levar(edicoes)
            pedido = paragrafos.pedido_componente(leitura, edicoes)
            novo, feito = self._pdfcraft(lambda m: m.editar_paragrafos(r.pdf, pedido))
            if not paragrafos.coincidem(leitura, feito):
                raise ErroTrabalho("leitura_divergente", "A página lida de novo não coincidiu com a que você editou, então os números dos parágrafos "
                                                         "não valem mais. Nada foi gravado. Abra o texto para edição de novo e refaça as alterações.")
            pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
            conferencia = paragrafos.conferir(r.pdf, novo, leitura, edicoes, feito)
            if conferencia["estado"] != "conferida":
                raise ErroTrabalho("conferencia_divergente", "A conferência independente do resultado falhou: " + conferencia["motivo"]
                                   + " O resultado foi descartado.")
            novo = r.devolver(novo, conteudo=True)
            conferencia |= {"paginas": r.total or conferencia["paginas"], **{k: r.trazer(conferencia[k]) for k in ("paginas_editadas", "sobreposicoes")}}
        return [Saida(novo, f"{servicos.nome_seguro(versao['documento_nome'])[:-4]}{op.sufixo}.pdf")], conferencia

    def _vez_no_pedido(self, c, pedido_id: str, t: dict, versao: dict, *, travar: bool = True) -> dict:
        try:
            return pedidos_assinatura.conferir_vez(c, pedido_id, t["solicitante_id"], versao["id"], travar=travar)
        except pedidos_assinatura.ErroPedido as ex:
            raise ErroTrabalho(ex.codigo, ex.mensagem + " A assinatura foi descartada.") from None

    def _renomear_pelo_titulo(self, t: dict, op: catalogo.Operacao, versao: dict, dados: bytes) -> None:
        """Só o dono renomeia (como no PATCH do documento). Nenhuma versão nova; o nome anterior fica no resultado."""
        with self.banco.conexao() as c:
            p = _quem_pediu(c, t)
            documento_do_dono(c, p, versao["documento_id"], "documento.alterar")
        r = self.stirling.chamar(op.endpoint, [("entrada.pdf", dados)], [], timeout_s=op.timeout_s)
        with self.banco.conexao() as c:
            p = _quem_pediu(c, t)
            d = documento_do_dono(c, p, versao["documento_id"], "documento.alterar")
            novo = inspecao.novo_nome(r.disposicao, d["nome"])
            if not self._travar(c, t):
                return
            c.execute("UPDATE documentos SET nome = %s WHERE id = %s", (novo, d["id"]))
            auditoria.registrar(c, acao="documento.alterar", resultado="sucesso", canal=t["canal"], ator_tipo="usuario",
                                ator_id=t["solicitante_id"], objeto_tipo="documento", objeto_id=d["id"],
                                detalhe={"campos": ["nome"], "origem": "titulo", "trabalho": str(t["id"])})
            self._concluir(c, t, op, {"renomeado": {"documento_id": str(d["id"]), "de": d["nome"], "para": novo}})
            auditoria.registrar(c, acao=f"operacao.{op.id}", resultado="sucesso", canal=t["canal"], ator_tipo="usuario",
                                ator_id=t["solicitante_id"], objeto_tipo="trabalho", objeto_id=t["id"],
                                detalhe={"entradas": [str(versao["id"])]})

    def _incorporar_fontes(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        antes = inspecao.fontes_sem_incorporar(dados)
        if not antes:
            raise ferramentas_pdf.ErroPdf("fontes_ja_incorporadas", "Todas as fontes deste PDF já estão incorporadas.")
        try:
            r = self.stirling.chamar(op.endpoint, [("entrada.pdf", dados)], catalogo.campos_nucleo(op, params), timeout_s=op.timeout_s)
        except ErroNucleo as e:
            raise inspecao.traduzir_erro_fontes(e) from e
        pdf_util.validar_pdf(r.conteudo, self.config.max_resultado_bytes)
        depois = inspecao.fontes_sem_incorporar(r.conteudo)
        if depois == antes:
            raise ferramentas_pdf.ErroPdf("fontes_nao_incorporadas", "Nenhuma das fontes que faltavam pôde ser incorporada.")
        if inspecao.palavras_por_pagina(dados) != inspecao.palavras_por_pagina(r.conteudo):
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou texto diferente depois de incorporar "
                                                         "as fontes. O resultado foi descartado.")
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(r.conteudo, f"{base}{op.sufixo}.pdf")], {"estado": "conferida", "leitor": "pypdf",
                                                               "sem_incorporar_antes": antes, "sem_incorporar_depois": depois}

    def _remover_assinatura(self, op: catalogo.Operacao, versao: dict, dados: bytes) -> tuple[list[Saida], dict]:
        antes = inspecao.assinaturas(dados)
        if not antes:
            raise ferramentas_pdf.ErroPdf("sem_assinatura", "Este PDF não tem assinatura digital para remover.")
        r = self.stirling.chamar(op.endpoint, [("entrada.pdf", dados)], [], timeout_s=op.timeout_s)
        pdf_util.validar_pdf(r.conteudo, self.config.max_resultado_bytes)
        if inspecao.assinaturas(r.conteudo):
            raise ErroTrabalho("conferencia_divergente", "A assinatura continua no resultado. O resultado foi descartado.")
        if not inspecao.texto_preservado(dados, r.conteudo):
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou texto faltando depois de remover a "
                                                         "assinatura. O resultado foi descartado.")
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(r.conteudo, f"{base}{op.sufixo}.pdf")], {
            "estado": "conferida", "leitor": "pypdf", "assinaturas_antes": antes, "assinaturas_depois": 0, "removida": True,
            "aviso": "O resultado não tem mais assinatura digital. Se a assinatura tinha um carimbo visível, ele continua desenhado "
                     "na página, mas não comprova mais nada. O original assinado continua preservado como versão anterior."}

    def _carimbo_tempo(self, op: catalogo.Operacao, versao: dict, dados: bytes) -> tuple[list[Saida], dict]:
        """SIG-05: o núcleo pede o carimbo à autoridade configurada; a conferência lê o carimbo sem o núcleo (carimbo.py)."""
        if not self.config.tsa_url:
            raise ErroTrabalho("funcao_desativada", "O carimbo de tempo está desligado neste servidor.")
        antes = len(carimbo.carimbos(dados))
        try:
            r = self.stirling.chamar(op.endpoint, [("entrada.pdf", dados)], [("tsaUrl", self.config.tsa_url)], timeout_s=op.timeout_s)
        except ErroNucleo as e:
            if e.codigo in ("tempo_excedido", "nucleo_indisponivel", "nucleo_interrompido"):
                raise
            raise ErroTrabalho("carimbo_falhou", "A autoridade de tempo não respondeu ou recusou o pedido. Nada foi alterado; "
                                                 "tente de novo mais tarde ou fale com a administração.") from e
        novo = r.conteudo
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        lista = carimbo.carimbos(novo)
        ultimo = lista[-1] if len(lista) == antes + 1 else None
        if not novo.startswith(dados):
            raise ErroTrabalho("conferencia_divergente", "O arquivo original não está intacto dentro do resultado. O resultado foi descartado.")
        if ultimo is None or ultimo["estado"] != "integro" or not ultimo["cobre_ate_o_fim"]:
            raise ErroTrabalho("conferencia_divergente", "A conferência independente não confirmou o carimbo de tempo (resumo, "
                                                         "assinatura da autoridade ou alcance). O resultado foi descartado.")
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(novo, f"{base}{op.sufixo}.pdf")], {
            "estado": "conferida", "leitor": "pypdf e cryptography", "hora_utc": ultimo["hora"], "autoridade": ultimo["autoridade"],
            "certificado_autoridade_sha256": ultimo["certificado_sha256"], "original_intacto": True, "carimbos_no_arquivo": len(lista),
            "aviso": "O carimbo é íntegro e corresponde a este arquivo. A confiança na autoridade depende do certificado dela; "
                     "isto não é validação jurídica nem ICP-Brasil."}

    def _gravar_comentarios(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        with self.banco.conexao() as c:
            lista = comentarios.listar(c, versao["documento_id"])
        notas, extra = inspecao.notas_dos_comentarios(self.arm.chaveiro, lista, dados, incluir_resolvidos=bool(params.get("incluir_resolvidos")))
        r = self.stirling.chamar(op.endpoint, [("entrada.pdf", dados)], [("comments", json.dumps(notas, ensure_ascii=False))],
                                 timeout_s=op.timeout_s)
        pdf_util.validar_pdf(r.conteudo, self.config.max_resultado_bytes)
        conferencia = inspecao.conferir_notas(dados, r.conteudo, notas)
        if conferencia["estado"] != "conferida":
            raise ErroTrabalho("conferencia_divergente", "A conferência independente falhou: " + conferencia["motivo"]
                               + " O resultado foi descartado.")
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(r.conteudo, f"{base}{op.sufixo}.pdf")], {**conferencia, **extra}

    def _cortar(self, dados: bytes, cortes: list[int]) -> list[bytes]:
        r = self.stirling.chamar("/api/v1/general/split-pages", [("entrada.pdf", dados)], [("pageNumbers", ",".join(map(str, cortes)))], timeout_s=600)
        partes = [d for _, d in extrair_pdfs_zip(r.conteudo, self.config.max_resultado_bytes)]
        if len(partes) != len(cortes) + 1:
            raise ErroTrabalho("resposta_invalida", "O núcleo devolveu um número inesperado de partes.")
        return _sem_as_retiradas(partes)

    def _dividir(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Divisões em que a plataforma decide os cortes (ver divisao.py), conferidas página a página."""
        n, titulos, extra = ferramentas_pdf.info_paginas(dados)["paginas"], None, {}
        if op.id == "dividir_qr":
            r = self.stirling.chamar(op.endpoint, [("entrada.pdf", divisao.marcar_paginas(dados))], catalogo.campos_nucleo(op, params), timeout_s=op.timeout_s)
            faixas = divisao.documentos_do_lote([d for _, d in extrair_pdfs_zip(r.conteudo, self.config.max_resultado_bytes)], n)
            cortes = divisao.cortes_dos_documentos(faixas, n)
            partes = [p for p, f in zip(self._cortar(dados, cortes), divisao.faixas(cortes, n)) if f in faixas]
            extra["paginas_retiradas"] = sorted(set(range(1, n + 1)) - {p for a, b in faixas for p in range(a, b + 1)})
        else:
            if op.id == "dividir_capitulos":
                cortes, titulos = divisao.capitulos(dados, params["nivel"])
                partes = self._cortar(dados, cortes)
            elif params["criterio"] == "tamanho":
                partes, cortes, acima = divisao.por_tamanho(dados, int(params["valor"] * divisao.MB), lambda c: self._cortar(dados, c))
                if acima:
                    extra["acima_do_limite"] = acima
            else:
                calcular = divisao.cortes_por_paginas if params["criterio"] == "paginas" else divisao.cortes_em_partes
                cortes = calcular(n, int(params["valor"]))
                partes = self._cortar(dados, cortes)
            faixas = divisao.faixas(cortes, n)
        conferencia = _conferir_partes(dados, partes, faixas)
        base, casas = servicos.nome_seguro(versao["documento_nome"])[:-4], max(2, len(str(len(partes))))
        saidas = []
        for i, d in enumerate(partes, 1):
            pdf_util.validar_pdf(d, self.config.max_resultado_bytes)
            titulo = " ".join(re.sub(r"[\\/]", "_", titulos[i - 1]).split())[:100].strip(" .") if titulos else ""
            final = f" - {i:0{casas}d} {titulo}".rstrip() if titulos else f" parte {i}"
            saidas.append(Saida(d, servicos.nome_seguro(f"{base[:80] if titulos else base}{final}.pdf"), final=final))
        return saidas, {**conferencia, **extra}

    def _reorganizar(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        modo, avisos = params["modo"], []
        if modo in ("DUPLEX_SORT", "ODD_EVEN_MERGE", "REMOVE_FIRST_AND_LAST", "DUPLICATE"):
            n = ferramentas_pdf.info_paginas(dados)["paginas"]
            if modo == "REMOVE_FIRST_AND_LAST" and n <= 2:
                raise ErroTrabalho("paginas_insuficientes", f"O PDF tem {_plural(n, 'página', 'páginas')}: tirando a primeira e a última, "
                                                            "não sobraria nenhuma.")
            if modo == "DUPLICATE":   # os limites do núcleo, ditos antes: a recusa dele só diz que o PDF é inválido
                maximo = min(max(100, 3 * n), 100_000 // n)
                if int(params.get("copias") or params["paginas"]) > maximo:
                    raise ErroTrabalho("copias_demais", f"Este PDF de {_plural(n, 'página', 'páginas')} aceita até {maximo} cópias de cada página.")
            elif modo != "REMOVE_FIRST_AND_LAST" and n % 2:
                avisos.append(f"O arquivo tem um número ímpar de páginas ({n}): a ordem foi montada como se a última frente não tivesse verso. "
                              "Confira se não faltou ou sobrou uma folha na digitalização.")
        saidas, conferencia = self._transformar(op, versao, dados, params)
        return saidas, {**conferencia, "avisos": avisos} if avisos else conferencia

    def _em_branco(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """O núcleo devolve o que ficou e, à parte, o que saiu; a plataforma diz quais foram e, se pedido, guarda as retiradas."""
        dados = ferramentas_pdf.com_o_que_herdam(dados)
        conteudo = self.stirling.chamar(op.endpoint, [("entrada.pdf", dados)], catalogo.campos_nucleo(op, params), timeout_s=op.timeout_s).conteudo
        if conteudo.startswith(b"PK\x03\x04"):
            membros = extrair_pdfs_zip(conteudo, self.config.max_arquivo_bytes)
        else:
            membros = [("entrada.pdf", conteudo)]
        ficam = [d for nome, d in membros if not nome.endswith(op.descartar_no_zip)]
        sairam = [d for nome, d in membros if nome.endswith(op.descartar_no_zip)]
        if len(ficam) != 1 or len(sairam) > 1:
            raise ErroTrabalho("resposta_invalida", "O núcleo devolveu um formato de resultado inesperado.")
        conferencia: dict = {"estado": "nao_aplicavel"}
        if any(nome.endswith("_allBlankPages.pdf") for nome, _ in membros):
            conferencia["avisos"] = ["Todas as páginas parecem em branco, e nada foi retirado. Confira o arquivo ou mude o limiar."]
        elif not sairam:
            conferencia["resumo"] = "Nenhuma página em branco foi encontrada."
        else:
            conferencia |= _quais_sairam(dados, sairam[0])
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        ficam = _sem_as_retiradas(ficam)
        pdf_util.validar_pdf(ficam[0], self.config.max_resultado_bytes)
        saidas = [Saida(ficam[0], f"{base}{op.sufixo}.pdf")]
        if sairam and params.get("guardar_removidas"):
            fora = _sem_as_retiradas(sairam)[0]
            pdf_util.validar_pdf(fora, self.config.max_resultado_bytes)
            saidas.append(Saida(fora, servicos.nome_seguro(f"{base} (páginas retiradas).pdf"),
                                final=" (páginas retiradas)", avulsa=True))
        return saidas, conferencia

    def _endireitar(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """O lado do texto decide, e o núcleo o conhece. A folha digitalizada, com ou sem carimbo ou OCR por cima, é lida em até quatro posições
        (ADR 108). Sem certeza, a página fica como estava, e o resultado diz qual é."""
        pedir = lambda campos: self.stirling.chamar(op.endpoint, [("entrada.pdf", dados)], campos, timeout_s=op.timeout_s).conteudo
        try:
            paginas = json.loads(pedir([("dryRun", "true"), ("detectionMode", "text"), ("inferUndetected", "false")]))["pages"]
            todas = [int(p["pageNumber"]) for p in paginas]
            pelo_texto = {int(p["pageNumber"]): int(p["correction"]) % 360 if p["apply"] else 0 for p in paginas if p["method"] != "none"}
        except (ValueError, KeyError, TypeError):
            raise ErroTrabalho("resposta_invalida", "O núcleo devolveu um formato de resultado inesperado.") from None
        folhas = dict(enumerate(orientacao.medir(dados, pelo_texto, lambda: self._avancar(None, 0)), 1))
        if list(folhas) != todas:
            raise ErroTrabalho("resposta_invalida", "O núcleo devolveu um formato de resultado inesperado.")
        ler = [n for n in todas if folhas[n].caso == "ler"]
        lidas, mudas, falha = self._ler_lados(op, self._sem_restricoes(dados) if ler else dados, ler)
        giros, duvida, brancas, perdidas = {}, [], [], []
        for n in todas:
            f, lida = folhas[n], lidas.get(n)
            if lida is not None:
                giro = lida
            elif f.caso == "texto":
                giro = f.lado
            else:   # a imagem não se leu: o texto da página só confirma que ela está de pé, e um carimbo, só numa fotografia
                giro = 0 if f.lado == 0 and (f.firme or n in mudas) else None
            if f.caso == "perdida" or f.caso == "ler" and n not in lidas and n not in mudas:
                perdidas.append(n)
            elif f.caso == "branca" or n in mudas and f.lado is None:
                brancas.append(n)
            elif giro is None or lida is not None and f.lado not in (None, lida):   # o que está escrito na página e o que está na imagem não combinam
                duvida.append(n)
            elif giro:
                giros[n] = giro
        if falha is not None and falha.retentavel and not giros:
            raise falha
        avisos = []
        if duvida:
            avisos.append(f"Não foi possível saber o lado certo {'da página' if len(duvida) == 1 else 'das páginas'} {_curto(_lista_de_paginas(duvida))}. "
                          "Confira no visualizador.")
        if perdidas:
            avisos.append(("A página {} não pôde ser lida e ficou como estava." if len(perdidas) == 1 else "As páginas {} não puderam ser lidas e ficaram como estavam.")
                          .format(_curto(_lista_de_paginas(perdidas))) + " Tente de novo mais tarde ou confira no visualizador.")
        conferencia: dict = {"estado": "nao_aplicavel", **({"avisos": avisos} if avisos else {})}
        if brancas:
            uma = len(brancas) == 1
            conferencia["observacoes"] = [f"Sem texto para ler {'na página' if uma else 'nas páginas'} {_curto(_lista_de_paginas(brancas))} (em branco ou só com "
                                          f"figura): {'ficou como estava' if uma else 'ficaram como estavam'}."]
        nome = f"{servicos.nome_seguro(versao['documento_nome'])[:-4]}{op.sufixo}.pdf"
        if not giros:
            conferencia["estado"] = "sem_mudanca"
            conferencia["resumo"] = ("Nenhuma página foi girada." if avisos else "Nenhuma página precisou ser girada.") + " O arquivo continua como estava."
            return [Saida(dados, nome)], conferencia
        esperadas = ferramentas_pdf.rotacoes(dados)
        novo = pedir([("pageRotations", json.dumps([{"pageNumber": n, "rotation": g} for n, g in giros.items()]))])
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        for n, g in giros.items():
            esperadas[n - 1] = (esperadas[n - 1] + g) % 360
        if ferramentas_pdf.rotacoes(novo) != esperadas:
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou giros diferentes dos esperados. O resultado foi descartado.")
        conferencia["resumo"] = f"{'Página girada' if len(giros) == 1 else 'Páginas giradas'}: {_lista_de_paginas(list(giros))}."
        return [Saida(novo, nome)], conferencia

    def _ler_lados(self, op: catalogo.Operacao, dados: bytes, paginas: list[int]) -> tuple[dict[int, int | None], set[int], ErroTrabalho | None]:
        """O giro que põe de pé cada página lida (None: ela tem letras, mas em posição nenhuma ficaram legíveis), as que não têm letra nenhuma, e a falha
        que parou a leitura, se houve. A página que não está em nenhuma das duas não foi lida: isso não faz perder o resto."""
        lidas, mudas, total, ultimo = {}, set(), len(paginas), 0
        fim, maximo = time.monotonic() + teto_ocr(op, 2 * total), orientacao.maximo_da_folha(self.config)   # às vezes, a mesma folha é lida quatro vezes
        fila = [paginas[i:i + orientacao.PAGINAS_POR_VEZ] for i in range(0, total, orientacao.PAGINAS_POR_VEZ)]
        try:
            onde = ferramentas_pdf.info_paginas(dados)["onde"] if fila else None
        except ferramentas_pdf.ErroPdf:   # uma página defeituosa, talvez nem das que se vão ler: sem isto, só demora mais
            onde = None
        while fila:
            vez = fila.pop(0)
            feitas = total - len(vez) - sum(map(len, fila))
            try:
                faltam, sem_nada = list(vez), set(vez)
                pdf = orientacao.so_imagens(ocr_blocos.recortar_paginas(dados, vez, onde))
                if len(pdf) > (min(maximo, orientacao.MAX_POR_VEZ) if len(vez) > 1 else maximo):
                    raise ErroTrabalho("folha_grande", "A folha é grande demais para o leitor.")
                for giro in sorted(orientacao.GIROS, key=lambda g: g != ultimo):   # um lote inteiro costuma ter entrado do mesmo jeito
                    if not faltam:
                        break
                    for p, n in zip(self._leitura_rapida(orientacao.girado(pdf, [vez.index(n) for n in faltam], giro), feitas, total, fim), list(faltam), strict=True):
                        if p.get("pulada"):
                            raise ErroTrabalho("idioma_indisponivel", "O leitor pulou a página.")
                        if orientacao.tem_letras(p["palavras"]):
                            sem_nada.discard(n)
                        if orientacao.em_pe(p["palavras"]):
                            lidas[n] = giro
                            faltam.remove(n)
                mudas |= sem_nada
                lidas |= {n: None for n in faltam if n not in sem_nada}
                ultimo = next((lidas[n] for n in reversed(vez) if lidas.get(n) is not None), ultimo)
            except (TrabalhoEncerrado, psycopg.Error):
                raise
            except Exception as e:
                codigo = getattr(e, "codigo", type(e).__name__)
                if codigo in _LEITOR_PARADO:
                    log.warning("%s: a leitura parou em %d de %d folhas (%s)", op.id, feitas, total, codigo)
                    return lidas, mudas, e
                if len(vez) > 1:   # uma folha grande ou estragada não leva as outras do grupo
                    fila[:0] = [x for x in (faltam[:len(vez) // 2], faltam[len(vez) // 2:]) if x]
                else:
                    log.warning("%s: uma de %d folhas ficou sem leitura (%s)", op.id, total, codigo)
        if total:
            self._avancar(total, total)
        return lidas, mudas, None

    def _leitura_rapida(self, pdf: bytes, feitas: int, total: int, fim: float) -> list[dict]:
        """As páginas lidas. O leitor atende um pedido por vez, e às vezes reinicia: a espera é aqui, para não recomeçar um arquivo longo."""
        quedas = 0
        while True:
            self._avancar(feitas, total)
            if time.monotonic() > fim:
                raise ErroTrabalho("prazo_da_leitura", "A leitura das folhas passou do tempo máximo.")
            try:
                return self._pdfcraft(lambda m: m.ler_ocr(pdf, "pt", None, rapida=True))["paginas"]
            except ErroTrabalho as e:
                quedas += e.codigo == "verificador_indisponivel"
                if e.codigo != "verificador_ocupado" and (e.codigo != "verificador_indisponivel" or quedas > 4):
                    raise
            time.sleep(PAUSA_OCUPADO_S)

    def _secoes(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        colunas, linhas = params["colunas"], params["linhas"]
        n = ferramentas_pdf.info_paginas(dados)["paginas"]
        aplicar, todas = params["aplicar_em"], list(range(1, n + 1))
        escolhidas = (layout.lista_paginas(params["paginas"], n) if aplicar == "CUSTOM" else
                      todas[1 if "FIRST" in aplicar else 0:n - 1 if "LAST" in aplicar else n])
        if not escolhidas:
            raise ErroTrabalho("nada_a_dividir", f"Nenhuma página seria dividida com esta escolha: o PDF tem {_plural(n, 'página', 'páginas')}.")
        total = n + (colunas * linhas - 1) * len(escolhidas)
        if params.get("separar") and total > divisao.MAX_PARTES:
            raise ErroTrabalho("partes_demais", f"Seriam {total} arquivos; o máximo é {divisao.MAX_PARTES}. Salve as seções em um arquivo só.")
        campos = [*op.fixos, ("horizontalDivisions", str(colunas - 1)), ("verticalDivisions", str(linhas - 1)), ("splitMode", aplicar)]
        if aplicar == "CUSTOM":
            campos.append(("pageNumbers", ",".join(map(str, escolhidas))))
        r = self.stirling.chamar(op.endpoint, [("entrada.pdf", self._fixar(dados)[0])], campos, timeout_s=op.timeout_s)
        novo = r.conteudo
        if params.get("eliminar_fora"):
            novo = self._em_blocos(op, novo, blocos.PAGINAS, lambda pdf, _p: self.stirling.chamar(
                "/api/v1/misc/flatten", [("entrada.pdf", pdf)], [("flattenOnlyForms", "false"), ("renderDpi", "200")], timeout_s=op.timeout_s).conteudo)
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        if ferramentas_pdf.info_paginas(novo)["paginas"] != total:
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou seções a mais ou a menos. O resultado foi descartado.")
        base = servicos.nome_seguro(versao["documento_nome"])[:-4] + op.sufixo
        conferencia = {"estado": "nao_aplicavel"}
        if len(escolhidas) < n:
            inteiras = n - len(escolhidas)
            conferencia["resumo"] = (f"{_plural(len(escolhidas), 'página foi dividida', 'páginas foram divididas')} e "
                                     f"{inteiras} {'ficou inteira' if inteiras == 1 else 'ficaram inteiras'}.")
        if not params.get("separar"):
            return [Saida(novo, f"{base}.pdf")], conferencia
        return [Saida(d, f"{base} parte {i}.pdf") for i, d in enumerate(self._cortar(novo, list(range(1, total))), 1)], conferencia

    def _formulario(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        if op.id == "preencher_formulario":
            r = formularios.preencher(self.stirling, dados, params["valores"], bool(params.get("achatar")))
        elif op.id == "criar_campos":
            r = formularios.criar(self.stirling, dados, params["campos"])
        else:
            r = formularios.editar(self.stirling, dados, params["alteracoes"])
        return self._saida_unica(op, versao, r)

    def _saida_unica(self, op: catalogo.Operacao, versao: dict, resultado: tuple[bytes, dict]) -> tuple[list[Saida], dict]:
        novo, conferencia = resultado
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        return [Saida(novo, f"{servicos.nome_seguro(versao['documento_nome'])[:-4]}{op.sufixo}.pdf")], conferencia

    def _fixar(self, dados: bytes, em_pe: bool = False) -> tuple[bytes, list[int]]:
        """Rotação, recorte, campos e anotações passam a fazer parte do conteúdo das páginas (ver layout.py)."""
        return layout.fixar_paginas(self._campos_na_pagina(dados), em_pe)

    def _campos_na_pagina(self, dados: bytes) -> bytes:
        """O que está preenchido passa a ser conteúdo da página, e os campos saem."""
        if not layout.tem_campos(dados):
            return dados
        return self.stirling.chamar("/api/v1/misc/flatten", [("entrada.pdf", layout.com_desenho(dados))], [("flattenOnlyForms", "true")]).conteudo

    def _como_vista(self, dados: bytes) -> bytes:
        """Para a página que vai virar imagem: o núcleo a desenha girada e recortada, e grava a imagem na medida da folha inteira, sem giro. O campo que
        não traz o próprio desenho ele não mostra."""
        return self._fixar(dados)[0] if layout.vista_diferente(dados) else layout.com_desenho(dados)

    def _ajustar_imagem(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        curva = tons.curva(params["ajuste"], params.get("brilho") or 0, params.get("contraste") or 0)
        paginas = layout.lista_paginas(params.get("paginas"), ferramentas_pdf.info_paginas(dados)["paginas"])
        novo, feito = tons.ajustar(dados, paginas, curva)
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        conferencia = tons.conferir(dados, novo, feito)
        if conferencia["estado"] != "conferida":
            raise ErroTrabalho("conferencia_divergente", "A conferência independente do resultado falhou: " + conferencia["motivo"] + " O resultado foi descartado.")
        conferencia["resumo"], avisos = tons.contar(feito)
        if avisos:
            conferencia["avisos"] = avisos
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(novo, f"{base}{op.sufixo}.pdf")], conferencia

    def _recortar(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        info = ferramentas_pdf.info_paginas(dados)
        paginas = layout.lista_paginas(params.get("paginas"), info["paginas"])
        if op.id == "recortar" and params["como"] == "medidas":
            cortar = tuple(params[f"cortar_{lado}"] * catalogo.PONTOS_POR_MM for lado in ("cima", "baixo", "esquerda", "direita"))
            areas = layout.areas_por_medidas(info["tamanhos"], paginas, cortar, info["unidades"])
        elif op.id == "recortar":
            a = params["area"][0]
            areas = {n: (a["x"], a["y"], a["largura"], a["altura"]) for n in paginas}
        else:
            fixado = self._fixar(dados)[0]
            r = self.stirling.chamar(op.endpoint, [("entrada.pdf", fixado)], list(op.fixos), timeout_s=op.timeout_s)
            achadas = layout.areas_de_conteudo(fixado, r.conteudo, float(params["folga"]) * 72 / 25.4)
            areas = {n: achadas[n] for n in paginas if n in achadas}
            del fixado, r   # duas cópias do arquivo
        novo = layout.recortar(dados, areas)
        if params.get("eliminar_fora"):
            novo = self.stirling.chamar("/api/v1/misc/flatten", [("entrada.pdf", self._fixar(novo)[0])],
                                        [("flattenOnlyForms", "false"), ("renderDpi", "200")], timeout_s=op.timeout_s).conteudo
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(novo, f"{base}{op.sufixo}.pdf")], {"estado": "nao_aplicavel"}

    def _layout(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Operações em que o núcleo redesenha as páginas."""
        if op.id == "redimensionar_paginas" and layout.ja_no_tamanho(ferramentas_pdf.info_paginas(dados), params):
            return [Saida(dados, versao["documento_nome"])], {"estado": "sem_mudanca", "resumo": "As páginas já têm o tamanho pedido. Nada mudou."}
        orientacao = params.get("orientacao")
        acompanhar = op.id == "redimensionar_paginas" and orientacao == "auto" and params["tamanho"] != "CUSTOM"
        fixado, viradas = self._fixar(dados, em_pe=acompanhar)
        if op.id == "pagina_unica" and layout.altura_total(fixado) > layout.MAX_ALTURA_PAGINA:
            raise ErroTrabalho("pagina_longa_demais", "A página única passaria do tamanho que os leitores de PDF abrem "
                               "(cerca de 17 páginas A4). Divida o arquivo antes.")
        extras, enviados = [], params
        if op.id == "varias_por_folha":
            _, _, orientacao, margem = catalogo.grade_varias_por_folha(params)
            livre = params["por_folha"] == "personalizado"
            extras.append(("mode", "CUSTOM" if livre else "DEFAULT"))
            if livre:
                enviados = {k: v for k, v in params.items() if k != "por_folha"}
            if margem:
                extras += [(f"{lado}Margin", str(margem)) for lado in ("top", "bottom", "left", "right")]
        elif orientacao == "auto":
            orientacao = "PORTRAIT"
        if orientacao:
            extras.append(("orientation", orientacao))
        if op.id == "redimensionar_paginas":
            extras.append(("scaleFactor", f"{float(params['escala']) / 100:.4f}"))
        if op.id == "livreto":
            extras.append(("addGutter", "true" if params["margem_dobra"] else "false"))
        saidas, conferencia = self._transformar(op, versao, fixado, enviados, extras)
        saidas = [Saida(layout.girar(s.dados, viradas, 270), s.nome) for s in saidas]
        if params.get("girar_versos"):   # o verso inteiro: trocar só as metades (flipOnShortEdge do núcleo) o deixa de cabeça para baixo
            saidas = [Saida(layout.girar(s.dados, list(range(2, (pdf_util.contar_paginas(s.dados) or 0) + 1, 2)), 180), s.nome) for s in saidas]
        if op.id == "livreto" and params["impressora"] != "BOTH":
            lado, frase = {"FIRST": ("frentes", "Só as frentes. Imprima, recoloque o papel e gere os versos a partir do mesmo arquivo de antes."),
                           "SECOND": ("versos", "Só os versos. Imprima no outro lado das folhas que já têm as frentes.")}[params["impressora"]]
            base = servicos.nome_seguro(versao["documento_nome"])[:-4]
            saidas = [Saida(saidas[0].dados, servicos.nome_seguro(f"{base} (livreto, {lado}).pdf"))]
            conferencia = {**conferencia, "resumo": frase}
        if ficou := ferramentas_pdf.ficou_no_original(dados, saidas[0].dados):
            conferencia = {**conferencia, "observacoes": [*(conferencia.get("observacoes") or []), ficou]}
        return saidas, conferencia

    def _sobrepor(self, op: catalogo.Operacao, versao: dict, base: bytes, sobre: bytes, params: dict) -> tuple[list[Saida], dict]:
        folhas = layout.folhas_de_sobreposicao(base, self._fixar(sobre)[0], bool(params.get("repetir", True)))
        r = self.stirling.chamar(op.endpoint, [("entrada.pdf", base)],
                                 list(op.fixos) + [("overlayPosition", "1" if params["camada"] == "fundo" else "0")],
                                 timeout_s=op.timeout_s, anexos=[("overlayFiles", "folhas.pdf", folhas, "application/pdf")])
        pdf_util.validar_pdf(r.conteudo, self.config.max_resultado_bytes)
        antes, depois = (ferramentas_pdf.info_paginas(d)["paginas"] for d in (base, r.conteudo))
        if antes != depois:
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou páginas a mais ou a menos. O resultado foi descartado.")
        nome = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(r.conteudo, f"{nome}{op.sufixo}.pdf")], {"estado": "conferida", "leitor": "pypdf", "paginas": depois}

    def _automacao(self, t: dict, versao: dict, entradas: list[bytes], params: dict) -> tuple[list[Saida], dict, bool]:
        """Automação salva pela própria pessoa, ainda ativa."""
        with self.banco.conexao() as c:
            r = automacoes.do_usuario(c, t["solicitante_id"], params["automacao"])
        if r is None or not r["ativa"]:
            raise ErroTrabalho("automacao_indisponivel", "A automação foi removida ou está desativada.")
        passos = automacoes.abrir(self.arm.chaveiro, r["id"], r["passos"])
        saidas, relatorio, verificar = self._em_sequencia(versao, entradas, passos, automacoes.operacoes_permitidas(), "automações")
        saidas = self._nomear_sequencia(versao, r["nome"], saidas)
        with self.banco.conexao() as c:
            c.execute("UPDATE automacoes SET execucoes = execucoes + 1 WHERE id = %s", (r["id"],))
        return saidas, {"estado": "concluida", "automacao": {"id": str(r["id"]), "nome": r["nome"]}, "passos": relatorio}, verificar

    def _proposta_ia(self, t: dict, versao: dict, entradas: list[bytes], params: dict) -> tuple[list[Saida], dict, bool]:
        """Passos propostos pelo assistente e confirmados pela pessoa (ADR 47), revalidados pelas regras de hoje."""
        from . import ia

        with self.banco.conexao() as c:
            r = c.execute("SELECT * FROM ia_propostas WHERE id::text = %s AND usuario_id = %s",
                          (params["proposta"], t["solicitante_id"])).fetchone()
        if r is None:
            raise ErroTrabalho("proposta_indisponivel", "A proposta do assistente não existe mais. Peça de novo.")
        passos = ia.abrir_passos(self.arm.chaveiro, r["id"], r["passos_selado"])
        saidas, relatorio, verificar = self._em_sequencia(versao, entradas, passos, ia.operacoes_da_ia(), "o assistente")
        saidas = self._nomear_sequencia(versao, "Assistente", saidas)
        return saidas, {"estado": "concluida", "proposta": str(r["id"]), "passos": relatorio}, verificar

    def _nomear_sequencia(self, versao: dict, rotulo: str, saidas: list[Saida]) -> list[Saida]:
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        rotulo = servicos.nome_seguro(f"{base} ({rotulo}).pdf")[:-4]
        principais = [s for s in saidas if not s.avulsa]
        avulsas = [Saida(s.dados, servicos.nome_seguro(f"{rotulo}{s.final}.pdf"), avulsa=True) for s in saidas if s.avulsa]
        if len(principais) == 1:
            return [Saida(principais[0].dados, f"{rotulo}.pdf"), *avulsas]
        return [Saida(s.dados, servicos.nome_seguro(f"{rotulo}{s.final or f' parte {j}'}.pdf")) for j, s in enumerate(principais, 1)] + avulsas

    def _em_sequencia(self, versao: dict, entradas: list[bytes], passos: list[dict], permitidas, quem: str) -> tuple[list[Saida], list[dict], bool]:
        """Passos em sequência, em memória; só o resultado final é publicado. Os parâmetros são revalidados pelo
        catálogo e os sigilosos abertos só aqui. O original sai de `entradas`: depois do primeiro passo, ninguém mais precisa dele."""
        atual, relatorio, verificar, saidas = entradas.pop(), [], False, []
        conferir_passos(self.config, [passo["operacao"] for passo in passos], len(atual))   # de novo: a memória pode ter diminuído na espera
        for i, passo in enumerate(passos, 1):
            sop = catalogo.OPERACOES.get(passo["operacao"])
            if sop is None or sop.id not in permitidas:
                raise ErroTrabalho("operacao_nao_automatizavel", f"Passo {i}: a operação não está mais disponível para {quem}.")
            conferir_passos(self.config, [sop.id], len(atual), i)   # o passo anterior pode ter devolvido mais do que recebeu
            sop = capacidade.com_prazo(sop, len(atual))
            try:
                sparams = catalogo.validar_parametros(sop, passo["parametros"])
                self._expandir_paginas(sop, sparams, [atual])
                saidas, conf = self._passo(sop, versao, atual, sparams)
            except catalogo.ParametroInvalido as e:
                raise ErroTrabalho("parametro_invalido", f"Passo {i} ({sop.nome}): {e.mensagem}") from e
            except (ErroTrabalho, ErroNucleo, ferramentas_pdf.ErroPdf, pdf_util.ArquivoInvalido) as e:
                e.mensagem = f"Passo {i} ({sop.nome}): {e.mensagem}"
                raise
            if i < len(passos) and len(saidas) != 1:
                raise ErroTrabalho("passo_fora_de_ordem", f"Passo {i} ({sop.nome}) gerou {len(saidas)} arquivos; só o último passo pode dividir.")
            verificar = verificar or sop.verificar_apos
            relatorio.append({"passo": i, "operacao": sop.id, "nome": sop.nome, "conferencia": conf.get("estado"),
                              "arquivos": len(saidas), "tamanho_bytes": sum(len(s.dados) for s in saidas),
                              **{k: conf[k] for k in ("paginas_sem_texto", "resumo", "avisos", "observacoes") if conf.get(k)}})
            atual = saidas[0].dados
        return saidas, relatorio, verificar

    def _auditar(self, dados: bytes) -> ResultadoAuditoria:
        r = self._procurar_tarjas(dados)
        if r.achados:   # na página com escala própria (UserUnit), o componente responde em pontos já multiplicados por ela
            try:
                unidades = ferramentas_pdf.info_paginas(dados)["unidades"]
            except ferramentas_pdf.ErroPdf:
                unidades = {}
            for a in r.achados:
                a.retangulo = [round(v / unidades.get(a.pagina, 1), 1) for v in a.retangulo]
        return r

    def _procurar_tarjas(self, dados: bytes) -> ResultadoAuditoria:
        modo = self.config.pdfcraft_modo
        if modo == "servico" and self.verificador is not None:
            maximo = capacidade.verificador_mb(self.config)
            if len(dados) > maximo * memoria.MB:   # derrubaria o verificador, com o que ele estivesse fazendo para outra pessoa
                return ResultadoAuditoria("inconclusiva", codigo="arquivo_grande", motivo=f"Verificação inconclusiva: o arquivo tem {len(dados) / memoria.MB:.0f} MB, "
                                          f"e o verificador deste servidor lê até {maximo:.0f} MB.")
            return self.verificador.auditar(dados)
        if modo == "processo" and self.pdfcraft is not None:
            return self.pdfcraft.auditar_tarjas(dados)
        return ResultadoAuditoria("inconclusiva", codigo="desativado", motivo="Verificação inconclusiva: o verificador PdfCraft está desativado neste servidor.")

    def _motor(self):
        return self.verificador if self.config.pdfcraft_modo == "servico" else self.pdfcraft if self.config.pdfcraft_modo == "processo" else None

    def _pdfcraft(self, acao: Callable):
        """Roda `acao(motor)` no PdfCraft, seja como processo local, seja no serviço verificador."""
        motor = self._motor()
        if motor is None:
            raise ErroTrabalho("desativado", "Esta operação depende do PdfCraft, que está desativado neste servidor.")
        try:
            with observabilidade.filho("pdfcraft", "cliente", {"autospdf.componente": "verificador" if motor is self.verificador else "pdfcraft"}):
                return acao(motor)
        except FalhaExecucao as f:
            raise ErroTrabalho(f.codigo, f.mensagem, f.codigo in ("verificador_indisponivel", "tempo_excedido")) from None

    @contextmanager
    def _recorte(self, op: catalogo.Operacao, dados: bytes, paginas: list[int] | None):
        """O que o PdfCraft vai receber: o arquivo ou, se for grande demais para ele, só as páginas do pedido (ADR 83). Dentro do bloco os
        números de página são os do que ele recebeu; nas mensagens que saem, os do documento. Ele não regrava um PDF assinado, nem depois
        de a pessoa aceitar perder a assinatura: esse também vai por páginas."""
        try:
            r = recorte.abrir(dados, paginas, int(capacidade.inteiro_mb(self.config, op.id) * memoria.MB),
                              separar=op.altera_conteudo and pdf_util.parece_assinado(dados))
            try:
                yield r
            except ErroTrabalho as e:
                e.mensagem = r.texto(e.mensagem)
                raise
        except recorte.Recusado as e:
            log.warning("%s só com as páginas do pedido: %s (%s)", op.id, e.codigo, type(e.__cause__).__name__)
            raise ErroTrabalho(e.codigo, e.mensagem) from e

    def _executar_javascript(self, t: dict, op: catalogo.Operacao, p, versoes: list[dict], dados: bytes, params: dict) -> None:
        """PDF-37 (ADR 71). Só vira versão nova se algum campo mudou; o relatório, com o texto do código, vai cifrado."""
        botao = params.get("botao") or ""
        try:
            pedido, sem_abertura = execucao_js.preparar(dados, botao)
        except execucao_js.ExecucaoInvalida as e:
            raise ErroTrabalho(e.codigo, e.mensagem) from None
        try:
            novo, feito = self._pdfcraft(lambda m: m.executar_javascript(dados, sem_abertura, **pedido))
        except ErroTrabalho as e:
            if e.codigo != "falha_tecnica":
                raise
            raise ErroTrabalho("javascript_interrompido", "O código do PDF passou do limite de tempo ou de memória, ou tem um defeito que impede "
                                                          "a execução. Nada foi alterado.") from None
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        conferencia = execucao_js.conferir(dados, novo)
        if conferencia["estado"] != "conferida":
            raise ErroTrabalho("conferencia_divergente", "A conferência independente falhou: " + conferencia["motivo"] + " O resultado foi descartado.")
        resumo, relatorio = execucao_js.relatorio(feito, conferencia, botao)
        if not conferencia["mudancas"] and not conferencia["propriedades"]:
            self._publicar_relatorio(t, op, versoes, {"inspecao": resumo}, relatorio)
            return
        nome = f"{servicos.nome_seguro(versoes[0]['documento_nome'])[:-4]}{op.sufixo}.pdf"
        self._publicar_documentos(t, op, p, versoes, [Saida(novo, nome)], params, {"estado": "conferida", "leitor": "pypdf", "campos": len(conferencia["mudancas"])},
                                  inspecao_=(resumo, relatorio))

    def _editar_pagina(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """PDF-32: anotar, desenhar e substituir texto no PdfCraft; o resultado só é aceito depois da conferência pelo pypdf."""
        info = ferramentas_pdf.info_paginas(dados)
        try:
            if op.id == "substituir_texto":
                pedido = anotacoes.pedido_substituicao(params, info["paginas"])
            elif op.id == "desenhar":
                pedido = desenhos.pedido(params["desenhos"], info, params.get("_autor", ""))
            else:
                pedido = anotacoes.pedido_anotacao(params, info, params.get("_autor", ""))
        except anotacoes.PedidoInvalido as e:
            raise ErroTrabalho("parametro_invalido", e.mensagem) from None
        except desenhos.DesenhoInvalido as e:
            raise ErroTrabalho("parametro_invalido", str(e)) from None
        no_lugar = pedido.get("areas") or pedido.get("desenhos")   # o que tem página própria; o resto é por trecho, e sem páginas vale para todas
        alvo = [n] if (n := pedido.get("destino", {}).get("pagina")) else []   # a página que o link abre vai junto: ele aponta para ela
        with self._recorte(op, dados, [x["pagina"] for x in no_lugar] + alvo if no_lugar else pedido["paginas"]) as r:
            pedido = {k: r.levar(v) if k in ("paginas", "areas", "desenhos") else v for k, v in pedido.items()}
            if alvo:
                pedido["destino"] = {"pagina": r.levar(alvo)[0]}
            if op.id == "substituir_texto":
                novo, feito = self._pdfcraft(lambda m: m.substituir_texto(r.pdf, **pedido))
                if not feito["substituidos"] or not feito["alterado"]:
                    raise ErroTrabalho("texto_nao_encontrado", anotacoes.mensagem_nada_substituido(feito))
            elif op.id == "desenhar":
                novo, feito = self._pdfcraft(lambda m: m.desenhar(r.pdf, **pedido))
            else:
                novo, feito = self._pdfcraft(lambda m: m.anotar(r.pdf, **pedido))
            pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
            conferencia = anotacoes.conferir(op.id, r.pdf, novo, pedido, feito)
            if conferencia["estado"] == "divergente":
                raise ErroTrabalho("conferencia_divergente", "A conferência independente falhou: " + conferencia["motivo"]
                                   + " O resultado foi descartado.")
            novo = r.devolver(novo, conteudo=op.id == "substituir_texto")
            if "paginas" in conferencia:
                conferencia["paginas"] = r.trazer(conferencia["paginas"])
            if "avisos" in conferencia:
                conferencia["avisos"] = [r.texto(a) for a in conferencia["avisos"]]
        if op.id == "anotar" and pedido["procurar"] and params.get("areas"):
            conferencia["observacoes"] = ["Como há um trecho a procurar, as áreas marcadas não foram usadas."]
        resumo = {k: feito[k] for k in ("substituidos", "ignorados", "ocorrencias", "anotacoes", "busca_completa") if k in feito}
        return [Saida(novo, f"{servicos.nome_seguro(versao['documento_nome'])[:-4]}{op.sufixo}.pdf")], {**conferencia, **resumo}

    def _oculto_acessibilidade(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """PDF-35 e PDF-33: o resultado só é aceito depois da conferência (recontagem num processo novo e leitura pelo pypdf)."""
        nome = f"{servicos.nome_seguro(versao['documento_nome'])[:-4]}{op.sufixo}.pdf"
        if op.id == "recuperar_revisao":
            info = self._pdfcraft(lambda m: m.informacao_oculta(dados))
            recorte = oculto.recortar_revisao(dados, info, params["revisao"])
            pdf_util.validar_pdf(recorte, self.config.max_resultado_bytes)
            total = len(info["revisoes"])
            nome = f"{servicos.nome_seguro(versao['documento_nome'])[:-4]} (versão {params['revisao']} de {total}).pdf"
            return [Saida(recorte, nome)], {"estado": "conferida", "ferramenta": "PdfCraft (doc_revisions) e pypdf",
                                            "revisao": params["revisao"], "de": total, "bytes": len(recorte),
                                            "prefixo_do_atual": dados.startswith(recorte)}
        if op.id == "remover_anotacoes":
            if not oculto.contar_comentarios(dados):
                raise ErroTrabalho("nada_a_remover", "Este PDF não tem comentários nem marcações para remover.")
            novo = self._pdfcraft(lambda m: m.remover_oculto(dados, ["comments"]))
            pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
            conferencia = oculto.conferir_anotacoes(dados, novo)
        elif op.id == "remover_informacao_oculta":
            try:
                novo = self._pdfcraft(lambda m: m.remover_oculto(dados, params["categorias"]))
            except ErroTrabalho as e:
                if e.codigo != "nada_a_remover" or not (n := len(self._pdfcraft(lambda m: m.informacao_oculta(dados))["revisoes"]) - 1):
                    raise
                raise ErroTrabalho(e.codigo, f"Este PDF não tem nada das categorias escolhidas, mas guarda {oculto.versoes_anteriores(n)} dentro dele, "
                                   "que quem recebe o arquivo pode recuperar. Para apagar, use “Reparar”, que regrava o arquivo inteiro.") from None
            pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
            conferencia = oculto.conferir_remocao(dados, novo, params["categorias"], self._pdfcraft(lambda m: m.informacao_oculta(novo)))
        else:
            pedido = {k: params[k] for k in ("titulo", "idioma", "ordem_tabulacao", "marcar_texto")}
            novo, feito = self._pdfcraft(lambda m: m.corrigir_acessibilidade(dados, **pedido))
            pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
            recheck = self._pdfcraft(lambda m: m.verificar_acessibilidade(novo))
            conferencia = acessibilidade.conferir_correcao(dados, novo, titulo=params["titulo"], idioma=params["idioma"],
                                                           ordem_tabulacao=params["ordem_tabulacao"], feito=feito, recheck=recheck)
        if conferencia["estado"] != "conferida":
            raise ErroTrabalho("conferencia_divergente", "A conferência independente do resultado falhou: " + conferencia["motivo"]
                               + " O resultado foi descartado.")
        return [Saida(novo, nome)], conferencia

    def _cabecalho(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        total = ferramentas_pdf.info_paginas(dados)["paginas"]
        pedido, esperado = cabecalhos.montar(params, layout.lista_paginas(params.get("paginas"), total), total)
        novo = self._pdfcraft(lambda m: m.cabecalho_rodape(dados, **pedido))
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        return [Saida(novo, f"{servicos.nome_seguro(versao['documento_nome'])[:-4]}{op.sufixo}.pdf")], cabecalhos.conferir(dados, novo, esperado)

    def _bates(self, op: catalogo.Operacao, versoes: list[dict], entradas: list[bytes], params: dict) -> tuple[list[Saida], dict]:
        tamanhos = []
        for i, d in enumerate(entradas, 1):
            try:
                tamanhos.append(ferramentas_pdf.info_paginas(d)["tamanhos"])
            except ferramentas_pdf.ErroPdf as e:
                raise ErroTrabalho(e.codigo, f"No documento {i} da lista: {e.mensagem}") from None
        inicio, digitos, paginas = params["inicio"], params["digitos"], sum(map(len, tamanhos))
        if inicio + paginas - 1 >= 10 ** digitos:
            raise ErroTrabalho("digitos_insuficientes", f"São {paginas} páginas: os números não cabem em {digitos} dígito(s). Aumente a quantidade de dígitos.")

        def rotulo(n: int) -> str:
            return f"{params['prefixo']}{n:0{digitos}d}{params['sufixo']}"

        _exigir_que_o_bates_caiba(op, params, rotulo(inicio), tamanhos)
        entradas = [rubrica.fechar(d) for d in entradas]
        estilo = _estilo_bates(op, params)
        numerados = self._pdfcraft(lambda m: m.numerar_bates(entradas, prefixo=params["prefixo"], sufixo=params["sufixo"], digitos=digitos,
                                                             inicio=inicio, **estilo))
        saidas, intervalos, iguais = [], [], True
        for i, (v, antes, r) in enumerate(zip(versoes, entradas, numerados)):
            pdf_util.validar_pdf(r.dados, self.config.max_resultado_bytes)
            iguais &= _conferir_bates(antes, r.dados, [rotulo(n) for n in range(r.primeiro, r.ultimo + 1)])
            saidas.append(Saida(r.dados, f"{servicos.nome_seguro(v['documento_nome'])[:-4]}{op.sufixo}.pdf", i))
            intervalos.append({"primeiro": rotulo(r.primeiro), "ultimo": rotulo(r.ultimo), "paginas": r.paginas})
        return saidas, {"estado": "conferida" if iguais else "nao_verificada", "leitor": "pypdf", "intervalos": intervalos,
                        "proximo": numerados[-1].ultimo + 1}

    def _unir(self, versoes: list[dict], entradas: list[bytes], params: dict) -> tuple[list[Saida], dict]:
        if params.get("marcadores"):
            nomes = [servicos.nome_seguro(v["documento_nome"]) for v in versoes]
        else:  # nomes genéricos: o núcleo não precisa conhecer nomes de peças
            nomes = [f"entrada-{i:02d}.pdf" for i in range(1, len(entradas) + 1)]
        folhas, paginas_indice, soma, maximo = b"", 0, sum(map(len, entradas)), capacidade.indice_mb(self.config)
        if params.get("pagina_indice"):
            if soma > maximo * capacidade.MB:
                raise ErroTrabalho("arquivo_grande_para_operacao", f"Com a página de índice, a união aceita até {maximo:.0f} MB neste servidor, e estes arquivos somam "
                                   f"{soma / capacidade.MB:.0f} MB. Desmarque o índice, ou una em partes.")
            folhas, paginas_indice, trocado = indice.montar(
                [(servicos.nome_seguro(v["documento_nome"])[:-4], ferramentas_pdf.info_paginas(d)["paginas"]) for v, d in zip(versoes, entradas)])
        unido = self.stirling.unir(list(zip(nomes, entradas)), marcadores=bool(params.get("marcadores")),
                                   remover_assinaturas=bool(params.get("remover_assinaturas"))).conteudo
        maximo_bytes = max(self.config.max_resultado_bytes, self.config.max_upload_bytes * len(entradas))
        pdf_util.validar_pdf(unido, maximo_bytes)
        if folhas:
            unido = indice.por_no_comeco(unido, folhas, bool(params.get("marcadores")))
            pdf_util.validar_pdf(unido, maximo_bytes)
        conferencia = conferir_ordem([folhas, *entradas] if folhas else entradas, unido)
        if conferencia["estado"] == "divergente":
            raise ErroTrabalho("conferencia_divergente",
                               "A conferência independente encontrou páginas fora da ordem pedida. O resultado foi descartado.")
        if perdem := [i for i, d in enumerate(entradas[1:], 2) if ferramentas_pdf.nomes_dos_anexos(d)]:   # o núcleo só mantém os do primeiro
            um = len(perdem) == 1
            conferencia["avisos"] = [f"Os anexos {'do arquivo' if um else 'dos arquivos'} {_lista_de_paginas(perdem)} da lista não foram para a união: só os do primeiro são "
                                     f"mantidos. Se precisar deles, use “Extrair anexos” {'no original' if um else 'nos originais'}."]
        if paginas_indice:
            conferencia["resumo"] = (f"{_plural(paginas_indice, 'página de índice', 'páginas de índice')} no começo. "
                                     f"O primeiro arquivo começa na página {paginas_indice + 1}.")
            if trocado:
                conferencia["observacoes"] = ["Alguns caracteres dos nomes não existem na fonte do índice. Os que não têm letra parecida aparecem como ?."]
        nome = params.get("nome_saida") or f"União de {len(entradas)} arquivos.pdf"
        return [Saida(unido, servicos.nome_seguro(nome))], conferencia

    def _ocr(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Arquivo grande vai em blocos (ADR 77): numa chamada só, o núcleo guarda os arquivos de trabalho de todas as páginas."""
        self._conferir_idiomas(op, params.get("idiomas") or [])
        limpeza = _LIMPEZA_OCR.get(params.get("limpeza"), [])
        try:
            saidas, conferencia = self._ocr_paginas(op, versao, dados, params, limpeza)
        except ErroNucleo as e:
            if not limpeza or e.codigo != "falha_nucleo":
                raise
            if "unpaper" in (e.tecnico or ""):
                raise ErroTrabalho("limpeza_indisponivel", "Este servidor não tem o programa que faz a limpeza da digitalização. Faça o OCR sem "
                                                           "a limpeza, ou fale com a administração.") from None
            raise ErroTrabalho("limpeza_falhou", "O OCR com a limpeza não terminou. Tente sem a limpeza.") from None
        if params.get("limpeza") == "arquivo":
            conferencia["avisos"] = ["A limpeza mudou a imagem das páginas lidas. Confira se carimbos, pontos e traços finos continuam lá."]
        return saidas, conferencia

    def _conferir_idiomas(self, op: catalogo.Operacao, pedidos: list[str]) -> None:
        extras = [i for i in pedidos if i not in ("por", "eng")]   # os dois que toda instalação tem
        if not extras:
            return
        tem = self.stirling.idiomas_ocr()
        if tem is None:
            raise ErroTrabalho("idioma_nao_conferido", "Não foi possível saber se o servidor tem o idioma escolhido. Tente de novo em instantes.", True)
        nomes = dict(next(p for p in op.parametros if p.nome == "idiomas").opcoes)
        if faltam := [nomes[i] for i in extras if i not in tem]:
            raise ErroTrabalho("idioma_nao_instalado", f"O núcleo deste servidor não tem o idioma {' e '.join(faltam)} para o OCR. "
                                                       "Desmarque-o, ou peça à administração para instalar.")

    def _ocr_paginas(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict, limpeza: list[tuple[str, str]]) -> tuple[list[Saida], dict]:
        if (pdf_util.contar_paginas(dados) or 0) <= ocr_blocos.PAGINAS_POR_BLOCO:
            return self._ocr_inteiro(op, versao, dados, params, limpeza)
        campos = catalogo.campos_nucleo(op, params) + limpeza
        try:
            blocos = ocr_blocos.Blocos(dados)
            fim = time.monotonic() + teto_ocr(op, blocos.total)
            for inicio in range(0, blocos.total, ocr_blocos.PAGINAS_POR_BLOCO):
                if time.monotonic() > fim:
                    raise ErroTrabalho("tempo_excedido", f"O OCR passou do tempo máximo com {inicio} de {blocos.total} páginas prontas. "
                                                         "Divida o arquivo e faça o OCR de cada parte.")
                self._avancar(inicio, blocos.total)
                pdf_util.recolher(len(dados))   # o bloco anterior, sozinho, é pequeno demais para isso
                r = self.stirling.chamar(op.endpoint, [("entrada.pdf", blocos.bloco(inicio))], campos, timeout_s=op.timeout_s)
                blocos.receber(inicio, r.conteudo)
            self._avancar(blocos.total, blocos.total)
            novo = blocos.terminar()
        except ocr_blocos.NaoSepara as e:   # o leitor do núcleo conserta mais do que o pypdf: vai inteiro, como antes
            log.warning("OCR do trabalho %s sem blocos: o PDF não pôde ser separado (%s)", self._trabalho["id"], type(e.__cause__).__name__)
            self._avancar(None, 0)
            return self._ocr_inteiro(op, versao, dados, params, limpeza)
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        return [Saida(novo, f"{servicos.nome_seguro(versao['documento_nome'])[:-4]}{op.sufixo}.pdf")], {"estado": "nao_aplicavel", "paginas_sem_texto": blocos.sem_texto}

    def _ocr_inteiro(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict,
                     limpeza: list[tuple[str, str]]) -> tuple[list[Saida], dict]:
        maximo = min(self.config.max_entradas_mb, capacidade.nucleo_mb(self.config))
        if len(dados) > maximo * memoria.MB:   # poucas páginas enormes, ou um PDF que não se separa: não há bloco menor para mandar
            raise ErroTrabalho("arquivo_grande_para_operacao", f"Este PDF não pôde ser separado em blocos de páginas, e inteiro o OCR aceita até "
                               f"{maximo:.0f} MB neste servidor. Divida o arquivo e faça o OCR de cada parte.")
        saidas, conferencia = self._transformar(op, versao, ferramentas_pdf.com_o_que_herdam(dados), params, limpeza)
        vazias = ocr_blocos.paginas_sem_texto(saidas[0].dados)
        return saidas, conferencia if vazias is None else {**conferencia, "paginas_sem_texto": vazias}

    # -- páginas que viram imagem (ADR 83)
    def _nucleo(self, op: catalogo.Operacao, params: dict, dados: bytes, chamar: Callable[[bytes, list[int] | None], bytes]) -> bytes:
        """`chamar(pdf, páginas)` com o arquivo inteiro ou, onde o núcleo guardaria a imagem de todas as páginas, com poucas de cada vez."""
        if blocos.vira_imagem(op.id, params):
            por_vez = min(blocos.PAGINAS, blocos.PAGINAS_EFEITO) if op.id == "efeito_digitalizacao" else blocos.paginas_por_vez(params.get("resolucao"))
            return self._em_blocos(op, dados, por_vez, chamar, (lambda maximo: blocos.NoLugar(dados, maximo)) if op.id == "cores" else None)
        if op.id == "tarjar_texto" and len(dados) > self.config.max_upload_bytes:
            return self._em_blocos(op, dados, blocos.PAGINAS_TEXTO, chamar)
        return chamar(dados, None)

    def _em_blocos(self, op: catalogo.Operacao, dados: bytes, por_vez: int, chamar: Callable[[bytes, list[int] | None], bytes],
                   montar: Callable[[int], Any] | None = None) -> bytes:
        """`montar(máximo de bytes)`: quem separa os blocos e junta o resultado."""
        cabe_num_pedido = len(dados) <= self.config.max_upload_bytes
        if cabe_num_pedido and (pdf_util.contar_paginas(dados) or 0) <= por_vez:
            return chamar(dados, None)
        maximo = min(self.config.max_entradas_mb, capacidade.nucleo_mb(self.config)) * memoria.MB
        resultado = int(min(self.config.max_resultado_bytes, capacidade.resultado_mb(self.config, len(dados)) * memoria.MB))
        try:
            folhas = montar(resultado) if montar else blocos.Folhas(dados, resultado, comentarios=op.id != "tarjar_texto")
            fim, feitas = time.monotonic() + min(TETO_OCR_S, prazo_total(op) + blocos.SEGUNDOS_POR_PAGINA * len(folhas.paginas)), 0
            while feitas < len(folhas.paginas):
                if time.monotonic() > fim:
                    raise ErroTrabalho("tempo_excedido", f"A operação passou do tempo máximo com {feitas} de {len(folhas.paginas)} páginas prontas. "
                                                         "Divida o arquivo e faça uma parte de cada vez.")
                self._avancar(feitas, len(folhas.paginas))
                vez = folhas.paginas[feitas:feitas + por_vez]
                pdf_util.recolher(len(dados))   # o bloco anterior, sozinho, é pequeno demais para isso
                bloco = folhas.bloco(vez)
                while len(bloco) > maximo and len(vez) > 1:
                    vez = vez[:len(vez) // 2]
                    bloco = folhas.bloco(vez)
                folhas.receber(vez, chamar(bloco, vez))
                feitas += len(vez)
            self._avancar(feitas, feitas)
            return folhas.terminar()
        except blocos.ResultadoGrande:
            raise ErroTrabalho("resultado_grande", f"Nesta operação cada página vira uma imagem, e o resultado passaria de {resultado / memoria.MB:.0f} MB, "
                               "o máximo deste servidor. Divida o arquivo e faça uma parte de cada vez.") from None
        except blocos.NaoSepara as e:   # o leitor do núcleo conserta mais do que o pypdf: vai inteiro, se couber
            log.warning("%s sem blocos: o PDF não pôde ser separado (%s)", op.id, type(e.__cause__).__name__)
            self._avancar(None, 0)
            if not cabe_num_pedido or len(dados) > maximo:
                raise ErroTrabalho("arquivo_grande_para_operacao", "Este PDF não pôde ser separado em blocos de páginas, e inteiro ele é grande demais para "
                                   "esta operação. Repare ou divida o arquivo e tente de novo.") from None
            return chamar(dados, None)

    def _tarjar_texto(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """O carimbo, o selo ou o campo que mostra o que se procura vira parte da página antes: o núcleo só tarja o texto dela. A imagem, se pedida, vem depois
        da tarja: nela não há texto em que procurar o que sobrou."""
        dados = layout.com_desenho(dados)
        tipos, margem = params.get("tipos") or [], params.get("margem") or 0
        procura, digitados, precisa = dados_pessoais.Procura(tipos, params), dados_pessoais.termos_digitados(params), bool(tipos or margem)
        fundidas, saiu, falhou = set(), [], []
        if params.get("rasterizar"):
            dados = self._sem_restricoes(dados)   # de um arquivo cifrado as páginas não se separam, e o resto do documento iria junto

        def fundir(pdf: bytes, paginas: list[int] | None) -> bytes:
            try:
                novo, quais, assinatura = dados_pessoais.fundir(pdf, procura)
            except Exception:
                if tipos:
                    raise
                falhou.append(True)   # só com termos, a tarja vale sem isso, e a pessoa fica sabendo
                return pdf
            fundidas.update(paginas[n - 1] if paginas else n for n in quais)
            saiu.append(assinatura)
            return novo

        def so_imagem(pdf: bytes) -> bytes:   # o núcleo troca o conteúdo das páginas e deixa o resto do documento, onde o dado continuaria
            try:
                return blocos.so_as_paginas(pdf)
            except blocos.NaoSepara:
                return pdf   # a procura fora das páginas, logo adiante, diz o que ficou

        def dizer(conferencia: dict) -> dict:
            if fundidas:
                onde = f"{'página' if len(fundidas) == 1 else 'páginas'} {protecao.por_extenso(sorted(fundidas))}"
                fim = " A assinatura digital saiu do arquivo: ela já não valeria depois da tarja." if any(saiu) else ""
                conferencia["observacoes"] = [f"O que você mandou tarjar também estava em carimbo, selo ou campo ({onde}), que viraram parte da página e não podem mais ser "
                                              f"editados.{fim}", *(conferencia.get("observacoes") or [])]
            return conferencia

        def ler(pdf: bytes) -> dados_pessoais.Leitura | None:
            try:
                return dados_pessoais.ler(pdf, tipos, None if precisa else dados_pessoais.PRAZO_AVISO_S, procura)
            except Exception:   # só com termos, a leitura serve à conferência: a tarja vale sem ela, e a pessoa fica sabendo
                if precisa:
                    raise
                return None

        antes = ler(dados)

        def tarjar(pdf: bytes, paginas: list[int] | None, imagem: bool) -> bytes:
            pdf = pdf if imagem else fundir(pdf, paginas)
            termos = [*(antes.termos(paginas) if tipos else ()), *digitados]
            pedido = {**params, "rasterizar": imagem, "termos": "\n".join(termos), "regex": True, "palavra_inteira": False}
            return self.stirling.chamar(op.endpoint, [("entrada.pdf", pdf)], catalogo.campos_nucleo(op, pedido), timeout_s=op.timeout_s).conteudo

        novo = self._nucleo(op, {**params, "rasterizar": False}, dados, lambda pdf, ns: tarjar(pdf, ns, False))
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        depois = ler(novo) if antes else None
        if depois and len(depois.certos) != len(antes.certos):
            if precisa:
                raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou páginas a mais ou a menos. O resultado foi descartado.")
            depois = None
        sem_margem: list[int] = []
        if margem:
            novo, alargadas = protecao.alargar_tarjas(novo, dados, margem)
            sem_margem = [n for n in dados_pessoais.mudaram(antes, depois) if n not in alargadas]
        if params.get("rasterizar"):
            novo = so_imagem(self._nucleo(op, params, novo, lambda pdf, ns: tarjar(pdf, ns, True)))
        if depois:
            conferencia = dados_pessoais.conferencia(antes, depois, novo, procura)
        else:
            conferencia = {"estado": "nao_aplicavel", "observacoes": ["Não foi possível conferir o resultado: veja se o que você digitou sumiu e se há páginas sem texto, em que "
                                                                      "nada teria sido tarjado."]}
        if falhou:
            conferencia["observacoes"].append("Não foi possível examinar os carimbos e campos deste arquivo. Confira se neles há o que você mandou tarjar.")
        if sem_margem:
            conferencia["avisos"].append(f"A margem não pôde ser aplicada em {len(sem_margem)} página(s) ({protecao.por_extenso(sem_margem)}). Ali a tarja ficou do tamanho do texto.")
        return self._saida_unica(op, versao, (novo, dizer(conferencia)))

    def _tarjar_regioes(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Em PDF grande só as páginas com tarja viram imagem: com todas, o resultado teria muitas vezes o tamanho do original."""
        medidas = ferramentas_pdf.info_paginas(dados)["tamanhos"]
        total = len(medidas)
        inteiras = layout.lista_paginas(params["paginas_inteiras"], total) if params.get("paginas_inteiras") else []
        pedidas = [r for r in params.get("regioes") or () if r["pagina"] not in inteiras] + [{"pagina": n, **protecao.PAGINA_INTEIRA} for n in inteiras]
        ferramentas_pdf.campos_tarja(dados, pedidas)   # página que não existe ou de medidas confusas: recusa antes de começar
        marcadas = sorted({r["pagina"] for r in pedidas})
        so = marcadas if len(dados) > self.config.max_upload_bytes else None

        def chamar(pdf: bytes, paginas: list[int] | None) -> bytes:
            onde = {n: k for k, n in enumerate(paginas, 1)} if paginas else None
            regioes = [{**r, "pagina": onde[r["pagina"]]} for r in pedidas if r["pagina"] in onde] if onde else pedidas
            if protecao.tem_anotacoes(pdf):   # o núcleo desenha carimbos, notas e campos por cima da tarja: aqui eles viram parte da página antes
                pdf = self._fixar(pdf)[0]
            pdf = self._como_vista(pdf)
            for i in range(0, max(len(regioes), 1), protecao.AREAS_POR_PEDIDO):
                resto = i + protecao.AREAS_POR_PEDIDO < len(regioes)   # só o último pedido converte em imagem: ela leva o que os outros cobriram
                campos = ([("convertPDFToImage", "false")] if resto else catalogo.campos_nucleo(op, params)) + ferramentas_pdf.campos_tarja(
                    pdf, regioes[i:i + protecao.AREAS_POR_PEDIDO])
                pdf = self.stirling.chamar(op.endpoint, [("entrada.pdf", pdf)], campos, timeout_s=op.timeout_s).conteudo
            return pdf

        novo = self._em_blocos(op, dados, blocos.PAGINAS, chamar, lambda maximo: blocos.Folhas(dados, maximo, so))
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        if so and not blocos.sem_texto(novo, marcadas):
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou texto numa página que devia ter virado imagem. O resultado foi descartado.")
        novas = ferramentas_pdf.info_paginas(novo)["tamanhos"]
        if len(novas) != total or any(abs(a - d) > 2 for antes, depois in zip(medidas, novas) for a, d in zip(antes, depois)):
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou páginas a mais, a menos ou com outra medida. O resultado foi descartado.")
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        conferencia = {"estado": "conferida", "leitor": "pypdf", "paginas_em_imagem": so} if so else {"estado": "nao_aplicavel"}
        if inteiras:
            conferencia["resumo"] = f"{'Página coberta' if len(inteiras) == 1 else 'Páginas cobertas'} por inteiro: {protecao.por_extenso(inteiras)}."
        if dito := protecao.sem_desenho(dados, so):
            conferencia["observacoes"] = [dito]
        return [Saida(novo, f"{base}{op.sufixo}.pdf")], conferencia

    def _transformar(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict,
                     extras: list[tuple[str, str]] | None = None) -> tuple[list[Saida], dict]:
        campos = catalogo.campos_nucleo(op, params) + (extras or [])
        conteudo = self._nucleo(op, params, dados, lambda pdf, _p: self.stirling.chamar(op.endpoint, [("entrada.pdf", pdf)], campos, timeout_s=op.timeout_s).conteudo)
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        if conteudo.startswith(b"%PDF-") or b"%PDF-" in conteudo[:1024]:
            pdf_util.validar_pdf(conteudo, self.config.max_resultado_bytes)
            if op.retira_paginas:
                conteudo = ferramentas_pdf.sem_paginas_retiradas(conteudo)
            return [Saida(conteudo, f"{base}{op.sufixo}.pdf")], {"estado": "nao_aplicavel"}
        if conteudo.startswith(b"PK\x03\x04"):
            partes = [d for nome, d in extrair_pdfs_zip(conteudo, self.config.max_arquivo_bytes)
                      if not nome.endswith(op.descartar_no_zip or ("\0",))]
            if not partes:
                raise ErroTrabalho("resposta_invalida", "O resultado não contém PDFs.")
            if op.retira_paginas:
                partes = _sem_as_retiradas(partes)
            if len(partes) == 1:
                return [Saida(partes[0], f"{base}{op.sufixo}.pdf")], {"estado": "nao_aplicavel"}
            return [Saida(d, f"{base}{op.sufixo} parte {i}.pdf") for i, d in enumerate(partes, 1)], {"estado": "nao_aplicavel"}
        raise ErroTrabalho("resposta_invalida", "O núcleo devolveu um formato de resultado inesperado.")

    def _pdfa(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """O núcleo entrega o PDF/A sem dizer se ele vale: o resultado passa pelo validador, o mesmo de “Verificar PDF/A”."""
        saidas, conferencia = self._transformar(op, versao, dados, params)
        perdidos = set(ferramentas_pdf.nomes_dos_anexos(dados)) - set(ferramentas_pdf.nomes_dos_anexos(saidas[0].dados))
        fora = ["Os anexos do PDF ficaram de fora: este padrão não os aceita. Para mantê-los, converta para PDF/A-3b."] if perdidos else []
        padrao, exige = params["formato"][5] + "b", params.get("exigir_conformidade")   # pdfa-1 → 1b, pdfa-2b → 2b
        nome, conferido = f"PDF/A-{padrao}", self._conferir_pdfa(saidas[0].dados, padrao, exige)
        if conferido is None:
            if exige:
                raise ErroTrabalho("pdfa_nao_conferido", f"Não foi possível conferir o {nome} neste servidor, e você pediu para só entregar o que "
                                                         "passar na conferência. Nada foi gravado.")
            return saidas, {**conferencia, "resumo": f"Convertido para {nome}.",
                            "avisos": ["Não foi possível conferir o resultado. Use “Verificar PDF/A” antes de protocolar.", *fora]}
        passou, falhas = conferido
        if passou:
            return saidas, {**conferencia, "resumo": f"Convertido para {nome}. O arquivo passou na conferência desse padrão.", **({"avisos": fora} if fora else {})}
        quantas = f" ({falhas} {'falha' if falhas == 1 else 'falhas'})" if falhas else ""
        if exige:
            raise ErroTrabalho("pdfa_nao_conforme", f"O resultado não passou na conferência de {nome}{quantas} e foi descartado, porque você pediu "
                               "para só entregar o que passar. O original continua como estava. Tente outro padrão, ou desmarque essa opção "
                               "para receber o arquivo com o aviso.")
        return saidas, {**conferencia, "resumo": f"Convertido para {nome}, mas o arquivo não passou na conferência desse padrão{quantas}.",
                        "avisos": [f"O arquivo não passou na conferência de {nome}. Use “Verificar PDF/A” para ver o que falhou.", *fora]}

    def _anexar(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        pdfa = bool(params.get("pdfa"))
        saidas, conferencia = self._saida_unica(op, versao, anexos.adicionar(self.stirling, dados, params["arquivos"], pdfa))
        if not pdfa:
            return saidas, conferencia
        conferido = self._conferir_pdfa(saidas[0].dados, "3b", True)
        if conferido is None:
            return saidas, {**conferencia, "avisos": ["Não foi possível conferir o PDF/A-3b. Use “Verificar PDF/A” antes de protocolar."]}
        if not conferido[0]:
            raise ErroTrabalho("pdfa_nao_conforme", "O arquivo com os anexos não passou na conferência de PDF/A-3b, e nada foi gravado. "
                                                    "Desmarque essa opção para anexar sem converter.")
        return saidas, {**conferencia, "resumo": "Anexos gravados num PDF/A-3b, que passou na conferência desse padrão."}

    def _conferir_pdfa(self, pdf: bytes, padrao: str, exige: bool) -> tuple[bool, int] | None:
        """(passou no `padrao`, falhas); None quando não deu para conferir."""
        verificar = catalogo.OPERACOES["verificar_pdfa"]
        if len(pdf) > capacidade.inteiro_mb(self.config, verificar.id) * memoria.MB:
            return None
        verificar = capacidade.com_prazo(verificar, len(pdf))
        try:
            r = self.stirling.chamar(verificar.endpoint, [("entrada.pdf", pdf)], [], timeout_s=verificar.timeout_s)
            lista = json.loads(r.conteudo)
            lista = lista if isinstance(lista, list) else [lista]
            do_padrao = [x for x in lista if x.get("standard") == padrao]
            passou = bool(do_padrao) and all(x.get("declaredPdfa") and x.get("compliant") for x in do_padrao)
            return passou, sum(int(x.get("totalFailures") or 0) for x in lista)
        except ErroNucleo as e:
            if exige and e.codigo in _NUCLEO_DE_NOVO:   # o trabalho é tentado outra vez
                raise
        except (ValueError, TypeError, AttributeError):
            pass
        log.warning("trabalho %s: PDF/A sem conferência", self._trabalho["id"])
        return None

    def _assinar(self, t: dict, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Assina com o PKCS#12 do solicitante e confere o resultado pelo validador do núcleo antes de publicar:
        uma assinatura a mais, íntegra, do certificado escolhido, cobrindo o documento; as anteriores continuam íntegras."""
        agora = datetime.now(timezone.utc)
        with self.banco.conexao() as c:
            r = certificados.do_usuario(c, t["solicitante_id"], params["certificado"])
        if r is None:
            raise ErroTrabalho("certificado_removido", "O certificado escolhido não está mais disponível.")
        if r["valido_ate"] < agora or r["valido_de"] > agora:
            raise ErroTrabalho("certificado_expirado", "O certificado está fora do período de validade.")
        p12 = certificados.abrir_material(self.arm.chaveiro, r)
        antes = self.stirling.validar_assinaturas(dados)
        campos = catalogo.campos_nucleo(op, params) + [("expectedCertificateSha256", r["sha256"])]
        rubrica_, lugar, avisos = None, None, []
        if params.get("visivel", True):
            desenho = params.get("desenho_carimbo") or "nome"
            campos.append(("stampGraphic", {"nome": "NAME", "imagem": "IMAGE", "nada": "NONE"}[desenho]))
            if desenho == "imagem":
                try:
                    img = imagens.ler(base64.b64decode(params["imagem_rubrica"]))
                except (imagens.ImagemInvalida, ValueError, KeyError) as e:
                    raise ErroTrabalho("imagem_invalida", "A imagem da rubrica não pôde ser lida.") from e
                rubrica_ = (f"rubrica.{img.extensao}", img.dados, img.tipo)
            campos_lugar, lugar = _lugar_do_carimbo(dados, params, avisos)
            campos += campos_lugar
        assinado = self.stirling.assinar(dados, p12, campos, timeout_s=op.timeout_s, rubrica=rubrica_)
        pdf_util.validar_pdf(assinado, self.config.max_resultado_bytes)
        depois = self.stirling.validar_assinaturas(assinado)
        conferencia = _conferir_assinatura(antes, depois, r)
        if lugar and conferencia["estado"] == "conferida":
            conferencia.update(_conferir_lugar(dados, assinado, lugar))
        if avisos:
            conferencia["avisos"] = [*avisos, *conferencia.get("avisos", [])]
        if conferencia["estado"] != "conferida":
            raise ErroTrabalho("conferencia_divergente", "A conferência da assinatura falhou: " + conferencia["motivo"]
                               + " O resultado foi descartado.")
        with self.banco.conexao() as c:
            c.execute("UPDATE certificados SET usado_em = now() WHERE id = %s", (r["id"],))
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(assinado, f"{base}{op.sufixo}.pdf")], conferencia

    def _assinar_token(self, t: dict, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """SIG-06: a plataforma monta a assinatura PAdES e só o DigestInfo vai ao token, pelo serviço assinador. A permissão
        é conferida de novo aqui (pode ter sido revogada depois do pedido) e o resultado passa pela mesma conferência da
        assinatura com certificado: uma assinatura a mais, íntegra, do certificado escolhido, cobrindo o documento."""
        if not self.config.url_assinador:
            raise ErroTrabalho("funcao_desativada", "A assinatura com o token do servidor está desligada.")
        agora = datetime.now(timezone.utc)
        with self.banco.conexao() as c:
            uso = token_a3.para_usar(c, t["solicitante_id"], params["certificado_token"])
        if uso is None:
            raise ErroTrabalho("certificado_removido", "O certificado do token não está mais disponível para você: a autorização "
                                                       "foi revogada ou o certificado saiu do cadastro.")
        r, papel = uso
        if r["valido_ate"] < agora or r["valido_de"] > agora:
            raise ErroTrabalho("certificado_expirado", "O certificado do token está fora do período de validade.")
        caixa, avisos = None, []
        if params.get("visivel", True):
            cx = dict(_caixa_assinatura(dados, int(params.get("pagina") or 0), params.get("posicao") or "inferior_direito", avisos,
                                        acompanha_giro=False))
            x, y, w, h = (float(cx[k]) for k in ("x", "y", "width", "height"))
            caixa = (int(cx["pageNumber"]) - 1, (x, y, x + w, y + h))
        cliente = token_a3.ClienteAssinador(self.config.url_assinador, self.config.extras.get("token_assinador", ""),
                                            self.config.timeout_assinador_s)
        antes = self.stirling.validar_assinaturas(dados)
        try:
            assinado = token_a3.assinar_pdf(dados, r, lambda di: cliente.assinar(r["sha256"], di, f"trabalho:{t['id']}"),
                                            motivo=params.get("motivo") or "", local=params.get("local") or "", caixa=caixa)
        except token_a3.ErroToken as e:
            raise ErroTrabalho(e.codigo, e.mensagem) from None
        pdf_util.validar_pdf(assinado, self.config.max_resultado_bytes)
        if not assinado.startswith(dados):
            raise ErroTrabalho("conferencia_divergente", "O arquivo original não está intacto dentro do resultado. O resultado foi descartado.")
        depois = self.stirling.validar_assinaturas(assinado)
        conferencia = _conferir_assinatura(antes, depois, r)
        if conferencia["estado"] != "conferida":
            raise ErroTrabalho("conferencia_divergente", "A conferência da assinatura falhou: " + conferencia["motivo"]
                               + " O resultado foi descartado.")
        conferencia.update({"aviso": catalogo.AVISO_TOKEN, "em_nome_de": r["titular"], "token_do_servidor": True, "papel": papel,
                            "original_intacto": True, **({"avisos": avisos} if avisos else {})})
        with self.banco.conexao() as c:
            c.execute("UPDATE token_certificados SET usado_em = now() WHERE id = %s", (r["id"],))
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(assinado, f"{base}{op.sufixo}.pdf")], conferencia

    def _assinatura_visual(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Imagem da rubrica nas páginas escolhidas, conferida por leitor independente: mesmas páginas, a imagem no lugar pedido em
        cada página escolhida e as demais sem nenhuma mudança. Numa página comum, o carimbo é o do núcleo; em várias, na girada, na
        cortada e na que deixou a escala mudada, a plataforma põe a imagem (ver rubrica.py)."""
        try:
            img = imagens.ler(base64.b64decode(params["imagem"]))
        except (imagens.ImagemInvalida, ValueError, KeyError) as e:
            raise ErroTrabalho("imagem_invalida", "A imagem da assinatura não pôde ser lida.") from e
        onde = {"posicao": params.get("posicao") or "inferior_direito", "altura": float(params.get("altura") or 50), "x": params.get("x"), "y": params.get("y")}
        proporcao = img.largura / img.altura
        try:
            leitor = _leitor_para_posicionar(dados)
            varias = imagem_cor.expandir_paginas(params["paginas"], len(leitor.pages)) if params.get("paginas") else None
            n = varias[0] if varias else _pagina_do_carimbo(leitor, int(params.get("pagina") or 0))
            pagina = leitor.pages[n - 1]
            m, mb = rubrica.medidas(pagina, n), pagina.mediabox
            x, y, largura, altura = rubrica.lugar(m, proporcao, **onde)
            comum = m == (0, float(mb.left), float(mb.bottom), float(mb.width), float(mb.height)) and rubrica.niveis(rubrica._bytes_da_pagina(pagina)) == (0, 0)
            sem_recorte = [k for k in varias or [n] if rubrica.recorte_vazio(leitor.pages[k - 1])]
            del leitor, pagina, mb
            anexo = [("stampImage", f"assinatura.{img.extensao}", img.dados, img.tipo)]
            if varias is None and comum and m[1] + x >= 0 and m[2] + y >= 0:   # com número negativo, o núcleo escolhe o lugar sozinho
                pdf, campos = dados, [("pageNumbers", str(n)), ("overrideX", f"{m[1] + x:.2f}"), ("overrideY", f"{m[2] + y:.2f}"), ("fontSize", f"{altura:.2f}")]
            else:
                pdf, campos = rubrica.folha_da_imagem(img.largura, img.altura), [
                    ("pageNumbers", "1"), ("overrideX", "0"), ("overrideY", "0"), ("fontSize", str(img.altura))]
            novo = self.stirling.chamar(op.endpoint, [("entrada.pdf", pdf)], catalogo.campos_nucleo(op, params) + campos, timeout_s=op.timeout_s,
                                        anexos=anexo).conteudo
            if pdf is dados:
                pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
                conferencia = _conferir_carimbo(dados, novo, n)
            else:
                novo = rubrica.aplicar(dados, novo, proporcao, varias or [n], **onde)
                pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
                conferencia = rubrica.conferir(dados, novo, proporcao, varias or [n], **onde)
        except ferramentas_pdf.ErroPdf as e:
            raise ErroTrabalho(e.codigo, e.mensagem) from None
        if conferencia["estado"] != "conferida":
            raise ErroTrabalho("conferencia_divergente", "A conferência da assinatura visual falhou: " + conferencia["motivo"]
                               + " O resultado foi descartado.")
        conferencia.update({"pagina": n, "posicao": {"x": round(x, 1), "y": round(y, 1), "largura": round(largura, 1), "altura": round(altura, 1)},
                            "aviso": catalogo.AVISO_ASSINATURA_VISUAL})
        if sem_recorte:
            conferencia["avisos"] = [rubrica.aviso_do_recorte(sem_recorte)]
        if varias:
            conferencia["paginas_assinadas"] = rubrica.por_extenso(varias)
            conferencia["resumo"] = f"A imagem foi posta em {len(varias)} página(s): {_curto(conferencia['paginas_assinadas'])}."
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(novo, f"{base}{op.sufixo}.pdf")], conferencia

    def _exportar(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[str, str, bytes, dict | None]:
        """Resultado que não é PDF (imagens, documentos, planilhas, texto). O tipo é decidido pelos bytes, nunca pelo
        cabeçalho do núcleo, e só entram formatos da lista abaixo."""
        base, conferencia = servicos.nome_seguro(versao["documento_nome"])[:-4], None
        if op.id in exportacao.SO_LE_A_PAGINA:
            dados = self._campos_na_pagina(dados)
        elif op.id in exportacao.DESENHA_A_PAGINA:
            dados = layout.com_desenho(dados)
        if op.id in imagem_cor.OPERACOES_ARQUIVO:
            conteudo, (tipo, ext), conferencia = imagem_cor.exportar(op.id, dados, self._exportado(op, dados, params), params, self.config.max_resultado_bytes)
            return f"{base}{op.sufixo}.{ext}", tipo, conteudo, conferencia
        if op.id == "exportar_formulario":
            conteudo = formularios.exportar(self.stirling, dados, params["formato"])
        elif op.id == "extrair_anexos":
            conteudo = anexos.extrair(self.stirling, dados)
        else:
            conteudo = self._exportado(op, dados, params)
        if op.id in exportacao.TIPOS and (conteudo or op.id in ("pdf_para_excel", "pdf_para_csv")):
            conteudo, tipo_ext, conferencia = exportacao.concluir(op.id, dados, conteudo, base, juntar=bool(params.get("juntar")))
        else:
            tipo_ext = _tipo_exportado(op.id, params, conteudo) if conteudo else None
        if not conteudo:
            raise ErroTrabalho("sem_conteudo", "A conversão não produziu conteúdo (o PDF pode não ter texto ou páginas no intervalo).")
        if len(conteudo) > self.config.max_resultado_bytes:
            raise ErroTrabalho("resultado_grande", "O resultado excede o tamanho máximo permitido.")
        if tipo_ext is None:
            raise ErroTrabalho("resposta_invalida", "O núcleo devolveu um formato de resultado inesperado.")
        tipo, ext = tipo_ext
        return f"{base}{op.sufixo}.{ext}", tipo, conteudo, conferencia

    def _exportado(self, op: catalogo.Operacao, dados: bytes, params: dict) -> bytes:
        def chamar(pdf: bytes, paginas: list[int] | None) -> bytes:
            campos = catalogo.campos_nucleo(op, params if paginas is None else {**params, "paginas": ""})   # o bloco já é só do que foi pedido
            try:
                return self.stirling.chamar(op.endpoint, [("entrada.pdf", pdf)], campos, timeout_s=op.timeout_s).conteudo
            except ErroNucleo as e:
                if op.id == "pdf_para_imagens" and e.status == 400 and "megapixel" in (e.tecnico or ""):
                    raise ErroTrabalho("imagem_grande_demais", f"A imagem pedida, a {params['dpi']} pontos por polegada, é grande demais para este "
                                       "servidor: a página é muito grande, ou são muitas numa imagem só. Use uma resolução menor, menos páginas "
                                       "ou uma imagem por página.") from e
                certo = imagem_cor.traduzir_erro(op.id, e, params)
                if paginas is not None and getattr(certo, "codigo", "") == "sem_fotos":
                    return b""
                raise certo from e

        if op.id == "pdf_para_imagens" and params.get("arranjo") == "single":
            self._conferir_imagem_unica(dados, params)
            return chamar(dados, None)
        if op.id not in blocos.EXPORTA_IMAGENS:
            return chamar(dados, None)
        return self._em_blocos(op, dados, blocos.PAGINAS, chamar, lambda maximo: blocos.Imagens(dados, maximo, op.id, params.get("paginas")))

    def _conferir_imagem_unica(self, dados: bytes, params: dict) -> None:
        """Todas as páginas numa imagem (TIFF: num arquivo de várias) vão de uma vez ao núcleo, sem blocos: o limite é conferido antes."""
        tamanhos = ferramentas_pdf.info_paginas(dados)["tamanhos"]
        pedidas = blocos.na_ordem(params.get("paginas"), len(tamanhos))
        escala, formato = params["dpi"] / 72, params["formato_imagem"]
        medidas = [(tamanhos[n - 1][0] * escala, tamanhos[n - 1][1] * escala) for n in pedidas if 0 < n <= len(tamanhos)]
        if formato == "tiff":   # cada página continua sendo uma imagem, dentro do mesmo arquivo
            pixels, lado = sum(w * h for w, h in medidas), 0
        else:                   # uma embaixo da outra, na largura da maior
            largura, altura = max((w for w, _ in medidas), default=0), sum(h for _, h in medidas)
            pixels, lado = largura * altura, max(largura, altura)
        limite = MAX_PIXELS_TIFF if formato == "tiff" else MAX_PIXELS_IMAGEM
        if len(medidas) > MAX_PAGINAS_IMAGEM or pixels > limite or (formato == "jpg" and lado > MAX_LADO_JPEG):
            media = pixels / len(medidas)
            cabem = int(min(MAX_PAGINAS_IMAGEM, limite / media, MAX_LADO_JPEG * len(medidas) / lado if formato == "jpg" else MAX_PAGINAS_IMAGEM))
            quantas = f"cabem cerca de {cabem} como estas" if cabem > 1 else "não cabe mais de uma"
            raise ErroTrabalho("imagem_grande_demais", f"São {_plural(len(medidas), 'página', 'páginas')} a {params['dpi']} pontos por polegada, e numa imagem só {quantas}. "
                               "Escolha menos páginas, uma resolução menor ou uma imagem por página.")
        maximo = min(self.config.max_entradas_mb, capacidade.nucleo_mb(self.config))
        if len(dados) > maximo * memoria.MB:
            raise ErroTrabalho("arquivo_grande_para_operacao", f"Numa imagem só, o PDF vai inteiro ao núcleo, e este servidor aceita até "
                               f"{maximo:.0f} MB assim. Use uma imagem por página, ou divida o arquivo.")

    def _publicar_arquivo(self, t: dict, op: catalogo.Operacao, versoes: list[dict], nome: str, tipo: str, dados: bytes,
                          conferencia: dict | None = None) -> None:
        with self.banco.conexao() as c:
            if not self._travar(c, t):
                return
            obj = self.arm.gravar(c, dados, _organizacao_de(c, t))
            resultado = {"arquivo": {"nome": nome, "tipo": tipo, "tamanho_bytes": len(dados),
                                     "sha256": hashlib.sha256(dados).hexdigest()},
                         "_arquivo_blob": str(obj.id)}
            if conferencia:
                resultado["conferencia"] = conferencia
            self._concluir(c, t, op, resultado)
            auditoria.registrar(c, acao=f"operacao.{op.id}", resultado="sucesso", canal=t["canal"], ator_tipo="usuario",
                                ator_id=t["solicitante_id"], objeto_tipo="trabalho", objeto_id=t["id"],
                                detalhe={"entradas": [str(v["id"]) for v in versoes], "tipo": tipo, "tamanho_bytes": len(dados)})

    # -- publicação (transacional e condicionada ao executor)
    def _travar(self, c, t: dict) -> bool:
        atual = c.execute("SELECT estado, executor FROM trabalhos WHERE id = %s FOR UPDATE", (t["id"],)).fetchone()
        if atual is None or atual["estado"] != "executando" or atual["executor"] != self.nome:
            log.info("resultado do trabalho %s descartado (estado=%s)", t["id"], atual and atual["estado"])
            return False
        return True

    def _concluir(self, c, t: dict, op: catalogo.Operacao, resultado: dict) -> None:
        c.execute(
            """UPDATE trabalhos SET estado = 'concluido', resultado = %s, concluido_em = now(), lease_ate = NULL,
                      erro_codigo = NULL, erro_mensagem = NULL, parametros = parametros - %s::text[] WHERE id = %s""",
            (json.dumps(resultado), list(catalogo.sigilosos(op)), t["id"]),
        )
        notificacoes.do_trabalho(c, self.config, t, falhou=False)

    def _publicar_verificacao(self, t: dict, versao: dict, r: ResultadoAuditoria) -> None:
        op = catalogo.OPERACOES["verificar_tarjas"]
        with self.banco.conexao() as c:
            if not self._travar(c, t):
                return
            vid = uuid.uuid4()
            achados = [a for a in r.como_dict()["achados"]]  # já sem covered_text
            c.execute(
                """INSERT INTO verificacoes_tarja (id, versao_id, sha256, estado, achados, motivo, ferramenta, trabalho_id, criado_por)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (vid, versao["id"], versao["sha256"], r.estado, json.dumps(achados), r.motivo, r.ferramenta, t["id"], t["solicitante_id"]),
            )
            resultado = {"verificacao_id": str(vid), "versao_id": str(versao["id"]), "estado": r.estado, "achados": len(achados),
                         "paginas": sorted({a["pagina"] for a in achados}), "codigo": r.codigo, "duracao_ms": r.duracao_ms}
            self._concluir(c, t, op, resultado)
            auditoria.registrar(c, acao="verificacao.tarjas", resultado="sucesso" if r.estado != "inconclusiva" else "falha",
                                canal=t["canal"], ator_tipo="usuario", ator_id=t["solicitante_id"], objeto_tipo="versao",
                                objeto_id=versao["id"], detalhe={"estado": r.estado, "achados": len(achados), "codigo": r.codigo,
                                                                 "trabalho": str(t["id"])})

    def _verificar_prompts_citacoes(self, t: dict, op: catalogo.Operacao, versoes: list[dict], entradas: list[bytes], params: dict) -> None:
        """VER-01 (ADR 92). O arquivo do computador e o texto colado só existem no pedido, cifrados, e saem dele quando o trabalho termina."""
        if params["origem"] == "acervo":
            origem = relatorio_ia.Origem("acervo", servicos.nome_seguro(versoes[0]["documento_nome"]), entradas[0])
        elif params["origem"] == "arquivo":
            origem = relatorio_ia.Origem("arquivo", params["arquivo"]["nome"], base64.b64decode(params["arquivo"]["conteudo"]))
        else:
            origem = relatorio_ia.Origem("texto", "Texto colado", params["texto"].encode("utf-8"))
        with self.banco.conexao() as c:
            internet = "nao_instalada" if self.consultas is None else "usada" if consultas_ajuste.ligada(c) else "desligada"

        def consultar(fonte: str, consulta: dict) -> dict:
            with self.banco.conexao() as c:           # quem desliga a consulta espera que o trabalho em andamento também pare de perguntar
                if not consultas_ajuste.ligada(c):
                    raise consultas_cliente.Indisponivel("desligada", "a administração desligou a consulta à internet")
            return self.consultas.consultar(fonte, consulta)
        try:
            relatorio, resumo = relatorio_ia.verificar(
                origem, comandos=params["comandos"], citacoes=params["citacoes"], processos=params["processos"],
                consultar=consultar if internet == "usada" else None, internet=internet, guarda_dias=self.config.retencao_resultados_dias,
                avancar=self._avancar)
        except relatorio_ia.ErroVerificacao as e:
            raise ErroTrabalho(e.codigo, e.mensagem) from None
        if versoes:
            relatorio["origem"]["versao_id"] = str(versoes[0]["id"])   # a tela abre as páginas dos achados nesta versão
        detalhe = {"origem": params["origem"]}
        if params["citacoes"]:                                       # o que saiu do servidor, sem dizer quais citações
            detalhe |= {"internet": internet, "consultas": relatorio["citacoes"]["consultas"], "processos": params["processos"]}
        self._publicar_relatorio(t, op, versoes, {"verificacao_ia": resumo}, relatorio, detalhe)

    def _comparar_aparencia(self, a: bytes, b: bytes) -> dict:
        """O núcleo desenha poucas páginas por vez. As de um arquivo grande vão recortadas: ele inteiro, a cada pedido, não é viável."""
        a, b = layout.com_desenho(a), layout.com_desenho(b)
        infos = [ferramentas_pdf.info_paginas(x) for x in (a, b)]
        aviso_pares = None
        try:
            textos = [[ferramentas_pdf._norm(x) for x in ferramentas_pdf.texto_por_pagina(dados)] for dados in (a, b)]
            pares, por_posicao = ferramentas_pdf.parear_paginas(*textos)
            aviso_pares = ferramentas_pdf.AVISO_POR_POSICAO if por_posicao else None
        except ferramentas_pdf.ErroPdf as e:   # o texto só serve para achar a página correspondente: sem ele, vale a posição
            if e.codigo != "texto_extenso":
                raise
            pares = list(itertools.zip_longest(range(infos[0]["paginas"]), range(infos[1]["paginas"])))
            aviso_pares = "O texto é extenso demais: as páginas foram comparadas pela posição, sem procurar páginas inseridas ou removidas."

        def desenhar(lado: int, inicio: int, fim: int, dpi: int) -> list[bytes]:
            pdf, de, ate = (a, b)[lado], inicio, fim
            if len(pdf) > MAX_INTEIRO_APARENCIA:
                try:
                    pdf, de, ate = ocr_blocos.recortar_paginas(pdf, range(inicio, fim + 1), infos[lado]["onde"], comentarios=True), 1, fim - inicio + 1
                except Exception:   # o pypdf lança de tudo num PDF estranho: o núcleo ainda pode ler o arquivo inteiro
                    pdf = (a, b)[lado]
            imagens = self.stirling.imagens_paginas(pdf, de, ate, dpi, max_bytes=aparencia.MAX_IMAGENS, cinza=True)
            if len(imagens) != fim - inicio + 1:
                raise ErroNucleo("resposta_invalida", "Não foi possível desenhar as páginas para comparar.")
            return imagens

        try:
            r = aparencia.comparar([(i + 1 if i is not None else None, j + 1 if j is not None else None) for i, j in pares],
                                   infos[0]["tamanhos"], infos[1]["tamanhos"], desenhar, self._avancar)
        except aparencia.ImagemInesperada as e:
            raise ErroNucleo("resposta_invalida", "Não foi possível desenhar as páginas para comparar.", tecnico=str(e)) from None
        avisos = [r["resumo"].get("aviso"), aviso_pares]
        if any(avisos):
            r["resumo"]["aviso"] = " ".join(x for x in avisos if x)
        return r

    def _publicar_relatorio(self, t: dict, op: catalogo.Operacao, versoes: list[dict], resultado: dict,
                            relatorio: dict | None = None, detalhe: dict | None = None) -> None:
        """Operações que não geram PDF. O relatório completo (que contém texto dos documentos) é gravado
        cifrado no armazenamento e só é servido a quem pediu, com acesso conferido de novo a cada leitura."""
        with self.banco.conexao() as c:
            if not self._travar(c, t):
                return
            if relatorio is not None:
                obj = self.arm.gravar(c, json.dumps(relatorio, ensure_ascii=False).encode("utf-8"), _organizacao_de(c, t))
                resultado = {**resultado, "_relatorio_blob": str(obj.id), "relatorio": True}
            self._concluir(c, t, op, resultado)
            auditoria.registrar(c, acao=f"operacao.{op.id}", resultado="sucesso", canal=t["canal"], ator_tipo="usuario",
                                ator_id=t["solicitante_id"], objeto_tipo="trabalho", objeto_id=t["id"],
                                detalhe={"entradas": [str(v["id"]) for v in versoes], **(detalhe or {})})

    def _publicar_documentos(self, t: dict, op: catalogo.Operacao, p, versoes: list[dict], saidas: list[Saida], params: dict,
                             conferencia: dict, verificacoes: list[ResultadoAuditoria] | None = None,
                             inspecao_: tuple[dict, dict] | None = None) -> None:
        with self.banco.conexao() as c:
            if not self._travar(c, t):
                return
            # O processamento pode ter demorado: vale o acesso de agora, não o do começo.
            p = _quem_pediu(c, t)
            versoes = [{**v, "meu_papel": versao_para_leitura(c, p, v["id"], "trabalho.publicar")["meu_papel"]} for v in versoes]
            criados = []
            destino = params.get("destino", "novo_documento" if op.gera_varios == "sempre" else "nova_versao")
            # Nova versão do mesmo arquivo só para o dono ou o editor (DOC-09); os demais recebem um arquivo novo, deles.
            mesma = (op.entradas_max == 1 and destino == "nova_versao"
                     and sum(not s.avulsa for s in saidas) == 1 and versoes[0].get("meu_papel") in autorizacao.PODE_EDITAR)
            pedido = None
            if params.get("_pedido_assinatura") and op.id == "assinar_certificado" and len(saidas) == 1:
                # SIG-04: quem está na vez de um pedido grava a assinatura como versão seguinte do documento do pedido.
                pedido = self._vez_no_pedido(c, params["_pedido_assinatura"], t, versoes[0])
                mesma = True
            if conferencia.get("estado") == "sem_mudanca" or (mesma and "passos" in conferencia
                                                              and hashlib.sha256(saidas[0].dados).hexdigest() == versoes[0]["sha256"]):
                saidas = []   # uma versão igual à atual ocuparia espaço e pareceria trabalho feito; o resumo (o de cada passo) diz por quê
            verificados = []
            for indice, s in enumerate(saidas):
                if mesma and not s.avulsa:
                    v = servicos.nova_versao(c, self.arm, documento_id=versoes[0]["documento_id"], dados=s.dados,
                                             criado_por=p.usuario_id, origem="operacao", trabalho_id=t["id"])
                    did = versoes[0]["documento_id"]
                else:
                    d, v = servicos.criar_documento(c, self.arm, dono_id=p.usuario_id, nome=s.nome, pasta="/", dados=s.dados,
                                                    origem="operacao", trabalho_id=t["id"])
                    did = d["id"]
                for pos, orig in enumerate(versoes if s.origem is None else [versoes[s.origem]], 1):
                    c.execute("INSERT INTO derivacoes (versao_id, origem_versao_id, posicao) VALUES (%s, %s, %s)", (v["id"], orig["id"], pos))
                criados.append({"documento_id": str(did), "versao_id": str(v["id"]), "numero": v["numero"], "paginas": v["paginas"],
                                "sha256": v["sha256"], "tamanho": v["tamanho"]})
                if verificacoes is not None:
                    r = verificacoes[indice]
                    achados = r.como_dict()["achados"]  # já sem covered_text
                    c.execute(
                        """INSERT INTO verificacoes_tarja (id, versao_id, sha256, estado, achados, motivo, ferramenta, trabalho_id, criado_por)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (uuid.uuid4(), v["id"], v["sha256"], r.estado, json.dumps(achados), r.motivo, r.ferramenta, t["id"], t["solicitante_id"]))
                    verificados.append({"versao_id": str(v["id"]), "estado": r.estado, "achados": len(achados),
                                        "paginas": sorted({a["pagina"] for a in achados}), "codigo": r.codigo})
            resultado = {"saidas": criados, "conferencia": conferencia}
            if inspecao_ is not None:   # o relatório tem texto do documento: vai cifrado, como em _publicar_relatorio
                obj = self.arm.gravar(c, json.dumps(inspecao_[1], ensure_ascii=False).encode("utf-8"), _organizacao_de(c, t))
                resultado |= {"inspecao": inspecao_[0], "_relatorio_blob": str(obj.id), "relatorio": True}
            if pedido is not None:
                estado_pedido = pedidos_assinatura.registrar_assinatura(c, pedido, t["solicitante_id"], uuid.UUID(criados[0]["versao_id"]), t["id"])
                resultado["pedido_assinatura"] = {"id": str(pedido["id"]), "estado": estado_pedido}
                auditoria.registrar(c, acao="pedido_assinatura.assinar", resultado="sucesso", canal=t["canal"], ator_tipo="usuario",
                                    ator_id=t["solicitante_id"], objeto_tipo="documento", objeto_id=pedido["documento_id"],
                                    detalhe={"pedido": str(pedido["id"]), "versao": criados[0]["versao_id"], "estado": estado_pedido})
                notificacoes.do_pedido(c, self.config, pedido, estado_pedido, t["solicitante_id"])
            if verificacoes is not None:
                resultado["verificacoes"] = verificados
            self._concluir(c, t, op, resultado)
            auditoria.registrar(c, acao=f"operacao.{op.id}", resultado="sucesso", canal=t["canal"], ator_tipo="usuario",
                                ator_id=t["solicitante_id"], objeto_tipo="trabalho", objeto_id=t["id"],
                                detalhe={"entradas": [str(v["id"]) for v in versoes], "saidas": [x["versao_id"] for x in criados],
                                         "conferencia": conferencia.get("estado")})

    def _falhar(self, t: dict, codigo: str, mensagem: str, retentavel: bool) -> None:
        self._resultado = "repetir" if retentavel and t["tentativas"] < t["max_tentativas"] else "falhou"
        self._erro_codigo = codigo
        op = catalogo.OPERACOES.get(t["operacao"])
        with self.banco.conexao() as c:
            if not self._travar(c, t):
                return
            # A tentativa que caiu no meio pode ter demorado o prazo dela, e a espera conta desde o primeiro começo.
            antes = (t["tentativas"] - 1) * (TETO_OCR_S if t["operacao"] in ("ocr", "endireitar_paginas") else prazo_total(self._op or op))
            if codigo in ("verificador_ocupado", "nucleo_indisponivel") and op is not None and c.execute(
                    """UPDATE trabalhos SET estado = 'pendente', executor = NULL, lease_ate = NULL, tentativas = tentativas - 1,
                              esperar_ate = now() + make_interval(secs => %s), erro_codigo = %s, erro_mensagem = %s
                        WHERE id = %s AND iniciado_em > now() - make_interval(secs => %s) RETURNING id""",
                    (PAUSA_OCUPADO_S, codigo, mensagem, t["id"], antes + prazo_total(op))).fetchone():
                self._resultado = "repetir"   # espera a vez, até o prazo total contado do primeiro começo
                return
            if retentavel and t["tentativas"] < t["max_tentativas"]:
                c.execute(
                    """UPDATE trabalhos SET estado = 'pendente', executor = NULL, lease_ate = NULL,
                              erro_codigo = %s, erro_mensagem = %s WHERE id = %s""", (codigo, mensagem, t["id"]))
                return
            c.execute(
                """UPDATE trabalhos SET estado = 'falhou', erro_codigo = %s, erro_mensagem = %s, concluido_em = now(),
                          lease_ate = NULL, parametros = parametros - %s::text[] WHERE id = %s""",
                (codigo, mensagem, list(catalogo.sigilosos(op)) if op else [], t["id"]),
            )
            auditoria.registrar(c, acao=f"operacao.{t['operacao']}", resultado="falha", canal=t["canal"], ator_tipo="usuario",
                                ator_id=t["solicitante_id"], objeto_tipo="trabalho", objeto_id=t["id"], detalhe={"codigo": codigo})
            notificacoes.do_trabalho(c, self.config, t, falhou=True)


# ---------------------------------------------------------------------------- utilidades
def _quem_pediu(c, t: dict):
    """Quem pediu o trabalho, com o que a credencial do pedido permite e o acesso que tem agora."""
    return principal_do_usuario(c, t["solicitante_id"], t["canal"], escopos=t.get("escopos"), chave_id=t.get("chave_id"))


def _organizacao_de(c, t: dict):
    """Organização de quem pediu o trabalho: os resultados ficam nela (chave, prefixo e cota; ADR 62)."""
    return c.execute("SELECT organizacao_id FROM usuarios WHERE id = %s", (t["solicitante_id"],)).fetchone()["organizacao_id"]


def _normalizar(texto: str) -> str:
    return " ".join(texto.split())


_MARGENS_BATES = {"small": (18, 36), "medium": (36, 72), "large": (54, 90), "x-large": (72, 108)}  # pontos: alto e pé, lados; a média é a do componente


def _quantas_paginas(pdf: bytes) -> int | None:
    """Também no PDF que só tem senha de permissões, que abre sem senha. None: o pypdf não lê o arquivo."""
    try:
        return len(ferramentas_pdf._leitor(pdf).pages)
    except ferramentas_pdf.ErroPdf:
        return None


def _aparencia_bates(op: catalogo.Operacao, params: dict) -> tuple[dict, dict]:
    """(o que foi escolhido, o padrão) para a posição, a fonte, o tamanho e a margem."""
    padroes = {p.nome: p.padrao for p in op.parametros if p.nome in ("posicao", "fonte", "tamanho", "margem")}
    return {n: params.get(n, padrao) for n, padrao in padroes.items()}, padroes


def _exigir_que_o_bates_caiba(op: catalogo.Operacao, params: dict, rotulo: str, tamanhos: list[list[list[float]]]) -> None:
    """O componente não olha se o código passa da borda, e um código cortado não identifica a página. Todos têm a mesma largura."""
    e, _ = _aparencia_bates(op, params)
    largura, lado = medida_texto.largura(rotulo, float(e["tamanho"]), e["fonte"]), 0 if e["posicao"].endswith("centro") else _MARGENS_BATES[e["margem"]][1]
    for i, paginas in enumerate(tamanhos, 1):
        for n, (folha, _) in enumerate(paginas, 1):
            if largura > folha - lado:
                raise ErroTrabalho("codigo_nao_cabe", f"No documento {i} da lista, o código é mais largo que a página {n} e sairia cortado. Diminua a letra ou "
                                                      "encurte o prefixo e o sufixo.")


def _estilo_bates(op: catalogo.Operacao, params: dict) -> dict:
    """Com a aparência padrão, nada muda no pedido: a numeração é feita como sempre foi."""
    escolhas, padroes = _aparencia_bates(op, params)
    if escolhas == padroes:
        return {}
    vertical, lado = escolhas["posicao"].split("_")
    onde = {"superior": "header", "inferior": "footer"}[vertical] + "_" + {"esquerdo": "left", "centro": "center", "direito": "right"}[lado]
    alto, lados = _MARGENS_BATES[escolhas["margem"]]
    return {"estilo": {"posicao": onde, "fonte": escolhas["fonte"].title(), "tamanho": escolhas["tamanho"], "margens": [alto, alto, lados, lados]}}


def _conferir_bates(antes: bytes, depois: bytes, rotulos: list[str]) -> bool:
    """Leitor independente: cada página precisa ter o seu número. Devolve se o restante do texto continua idêntico."""
    def junto(texto: str) -> str:
        return "".join(texto.split())

    try:
        originais, novas = ([junto(x) for x in ferramentas_pdf.texto_por_pagina(d, estrita=True)] for d in (antes, depois))
    except Exception:
        return False
    if len(novas) != len(rotulos) or len(originais) != len(rotulos) or any(junto(r) not in n for r, n in zip(rotulos, novas)):
        raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou página sem o número esperado. O resultado foi descartado.")
    return all(n == o + junto(r) for o, n, r in zip(originais, novas, rotulos))


def _plural(n: int, um: str, varios: str) -> str:
    return f"{n} {um if n == 1 else varios}"


def _lista_de_paginas(numeros: list[int]) -> str:
    """"2", "2 e 4", "2, 3 e 4"; muitas viram trechos: "1 a 12, 15 e 20"."""
    partes = [str(n) for n in numeros]
    if len(numeros) > 10:
        trechos: list[list[int]] = []
        for n in numeros:
            if trechos and n == trechos[-1][1] + 1:
                trechos[-1][1] = n
            else:
                trechos.append([n, n])
        partes = [str(a) if a == b else f"{a} a {b}" for a, b in trechos]
    return partes[0] if len(partes) == 1 else f"{', '.join(partes[:-1])} e {partes[-1]}"


def _quais_sairam(original: bytes, retiradas: bytes) -> dict:
    """O resumo e os avisos: quais páginas do original foram para o arquivo das retiradas, reconhecidas pelo que desenham. O núcleo só vê como fica a página que
    tem imagem; das outras, olha o texto, e um quadro, uma assinatura traçada ou uma anotação sai como se fosse branco."""
    n, numeros, desenhadas, com_imagem = pdf_util.contar_paginas(retiradas), [], [], False
    try:
        fora = ferramentas_pdf.impressoes_das_paginas(retiradas)
        iguais = set(fora)
        numeros = [i for i, x in enumerate(ferramentas_pdf.impressoes_das_paginas(original), 1) if x in iguais]
        n = len(fora)
        for i, p in enumerate(ferramentas_pdf._leitor(retiradas).pages):
            if dados_pessoais.maior_imagem(p):
                com_imagem = True
            elif ferramentas_pdf.tem_desenho(p, so_visivel=True) or layout.tem_anotacao_visivel(p):
                desenhadas.append(i)
    except Exception:  # noqa: BLE001 - sem reconhecer, ainda se diz quantas
        numeros = []
    if n is None:
        return {"resumo": "Páginas sem conteúdo foram retiradas."}
    certos = len(numeros) == n
    branco = ("página em branco", "páginas em branco") if com_imagem or not desenhadas else ("página sem texto nem imagem", "páginas sem texto nem imagem")
    frase = f"{'Saiu' if n == 1 else 'Saíram'} {_plural(n, *branco)}"
    saida: dict = {"resumo": f"{frase}: {_lista_de_paginas(numeros)}." if certos else f"{frase}."}
    if desenhadas:
        um = len(desenhadas) == 1
        quem = (f"{'A página' if um else 'As páginas'} {_lista_de_paginas([numeros[i] for i in desenhadas])}" if certos else
                "Uma das páginas retiradas" if um else f"{len(desenhadas)} das páginas retiradas")
        saida["avisos"] = [f"{quem} {'tem' if um else 'têm'} desenho ou anotação, sem texto nem imagem. Confira no original se {'ela podia' if um else 'elas podiam'} sair."]
    return saida


def _sem_as_retiradas(partes: list[bytes]) -> list[bytes]:
    """Troca cada parte no lugar: a lista antiga e a nova ao mesmo tempo dobrariam a memória."""
    for i, parte in enumerate(partes):
        partes[i] = ferramentas_pdf.sem_paginas_retiradas(parte)
    return partes


def _conferir_partes(original: bytes, partes: list[bytes], faixas: list[tuple[int, int]]) -> dict:
    """Leitor independente: cada parte tem exatamente as páginas da sua faixa, na ordem do original."""
    try:
        antes = [_normalizar(t) for t in ferramentas_pdf.texto_por_pagina(original)]
        iguais = all([_normalizar(t) for t in ferramentas_pdf.texto_por_pagina(p)] == antes[a - 1:b] for p, (a, b) in zip(partes, faixas, strict=True))
    except ferramentas_pdf.ErroPdf as e:
        if e.codigo == "texto_extenso":   # não deu para conferir; não é o mesmo que páginas trocadas
            return {"estado": "nao_verificada", "motivo": "texto_extenso"}
        iguais = False
    except ValueError:
        iguais = False
    if not iguais:
        raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou páginas trocadas ou faltando. O resultado foi descartado.")
    return {"estado": "conferida", "leitor": "pypdf", "paginas": sum(b - a + 1 for a, b in faixas)}


def conferir_ordem(entradas: list[bytes], saida: bytes) -> dict:
    """Leitor independente (pypdf): a página i da saída deve ter o mesmo texto da página esperada.

    Só compara páginas cujo texto de origem não é vazio (páginas digitalizadas sem texto não
    permitem conferência e são contadas como "sem_texto").
    """
    try:
        esperadas = [_normalizar(t) for dados in entradas for t in ferramentas_pdf.texto_por_pagina(dados, estrita=True)]
        obtidas = [_normalizar(t) for t in ferramentas_pdf.texto_por_pagina(saida, estrita=True)]
    except Exception:
        return {"estado": "nao_verificada", "motivo": "leitura_independente_falhou"}
    if len(esperadas) != len(obtidas):
        return {"estado": "divergente", "paginas_esperadas": len(esperadas), "paginas_obtidas": len(obtidas)}
    comparadas = sem_texto = 0
    for i, (e, o) in enumerate(zip(esperadas, obtidas), 1):
        if not e:
            sem_texto += 1
            continue
        comparadas += 1
        if e != o:
            return {"estado": "divergente", "primeira_pagina_divergente": i, "paginas_obtidas": len(obtidas)}
    return {"estado": "conferida", "paginas": len(obtidas), "comparadas": comparadas, "sem_texto": sem_texto,
            "leitor": "pypdf"}


_CAMPOS_ASSINATURA = {
    "valid": "valida", "chainValid": "cadeia_valida", "trustValid": "confiavel", "notExpired": "dentro_da_validade",
    "coversEntireDocument": "cobre_documento_inteiro", "revocationStatus": "revogacao", "signerName": "signatario",
    "signatureDate": "data", "reason": "motivo", "location": "local", "issuerDN": "emissor", "subjectDN": "titular",
    "serialNumber": "numero_serie", "validFrom": "valido_de", "validUntil": "valido_ate", "signatureAlgorithm": "algoritmo",
    "keySize": "tamanho_chave", "selfSigned": "autoassinado", "isSelfSigned": "autoassinado", "errorMessage": "erro",
    "chainValidationError": "erro_cadeia", "validationTimeSource": "referencia_de_tempo",
}


def _leitor_para_posicionar(dados: bytes):
    try:
        leitor = ferramentas_pdf._leitor(dados)
        len(leitor.pages)
    except Exception as e:  # noqa: BLE001
        raise ErroTrabalho("pdf_ilegivel", "Não foi possível ler o PDF para posicionar a assinatura.") from e
    return leitor


def _pagina_do_carimbo(leitor, pagina: int) -> int:
    """0 = última."""
    total = len(leitor.pages)
    n = total if pagina == 0 else pagina
    if not 1 <= n <= total:
        raise ErroTrabalho("pagina_inexistente", f"O documento tem {total} página(s); a página {pagina} não existe.")
    return n


def _medidas_do_carimbo(leitor, n: int, avisos: list[str] | None = None) -> tuple[int, float, float, float, float]:
    """`avisos`: só para quem desenha na página de recorte vazio (o pyHanko, do token). O núcleo não põe carimbo nela."""
    pagina = leitor.pages[n - 1]
    if rubrica.recorte_vazio(pagina):
        if avisos is None:
            raise ErroTrabalho("recorte_sem_lugar", f"O recorte guardado no arquivo da página {n} não alcança a folha, e o carimbo não pode ficar nela. Escolha "
                                                    "outra página ou assine sem o carimbo.")
        avisos.append(rubrica.aviso_do_recorte([n]))
    try:
        return rubrica.medidas(pagina, n)
    except ferramentas_pdf.ErroPdf as e:
        raise ErroTrabalho(e.codigo, e.mensagem) from None


def _caixa_assinatura(dados: bytes, pagina: int, posicao: str, avisos: list[str] | None = None, *, acompanha_giro: bool = True) -> list[tuple[str, str]]:
    """Carimbo visível de 220 x 70 pt a 36 pt da borda da página como ela aparece, nas coordenadas da página sem giro, que é como o
    núcleo recebe. `acompanha_giro`: False para quem desenha sem olhar o giro (o pyHanko, do token): o carimbo fica no canto certo, deitado."""
    leitor = _leitor_para_posicionar(dados)
    n = _pagina_do_carimbo(leitor, pagina)
    m = _medidas_do_carimbo(leitor, n, avisos)
    largura, altura = rubrica.exibida(m)
    w, h = (70.0, 220.0) if m[0] in (90, 270) and not acompanha_giro else (220.0, 70.0)
    w, h = min(w, largura - 2 * rubrica.MARGEM), min(h, altura - 2 * rubrica.MARGEM)
    if w < 20 or h < 10:
        raise ErroTrabalho("pagina_pequena", f"A página {n} é pequena demais para o carimbo. Escolha outra página ou assine sem carimbo.")
    return _campos_da_caixa(n, rubrica.retangulo(m, *rubrica.canto(largura, altura, w, h, posicao), w, h))


MENOR_CARIMBO = (40, 15)   # largura e altura em pontos: abaixo disso o núcleo encolhe os dados até ninguém conseguir ler


def _lugar_do_carimbo(dados: bytes, params: dict, avisos: list[str]) -> tuple[list[tuple[str, str]], tuple[int, list[float]]]:
    """Os campos do núcleo e onde o carimbo tem de aparecer: (página, retângulo na página sem giro)."""
    posicao = params.get("posicao") or "inferior_direito"
    if posicao == "campo":
        leitor = _leitor_para_posicionar(dados)
        c = _campo_para_assinar(formularios.campos_de_assinatura(leitor), params.get("campo_assinatura") or "")
        giro, x0, y0, largura, altura = _medidas_do_carimbo(leitor, c["pagina"]) if "pagina" in c else (0, 0, 0, 0, 0)
        r = c.get("retangulo")
        if not r or r[0] < x0 - 0.5 or r[1] < y0 - 0.5 or r[2] > x0 + largura + 0.5 or r[3] > y0 + altura + 0.5:
            raise ErroTrabalho("campo_sem_lugar", "Este campo de assinatura não tem um lugar visível na página. Escolha outra posição para o carimbo.")
        w, h = (r[3] - r[1], r[2] - r[0]) if giro in (90, 270) else (r[2] - r[0], r[3] - r[1])
        if w < MENOR_CARIMBO[0] or h < MENOR_CARIMBO[1]:   # o campo é de quem fez o PDF: assina-se nele mesmo assim
            avisos.append("O campo de assinatura deste PDF é pequeno demais: a assinatura está nele, mas não dá para ler o carimbo.")
        return [("fieldName", c["nome"])], (c["pagina"], r)
    if posicao == "area":
        a = params["area_carimbo"][0]
        leitor = _leitor_para_posicionar(dados)
        n = _pagina_do_carimbo(leitor, a["pagina"])
        m = _medidas_do_carimbo(leitor, n)
        largura, altura = rubrica.exibida(m)
        w, h = a["largura"] * largura, a["altura"] * altura
        if w < MENOR_CARIMBO[0] or h < MENOR_CARIMBO[1]:
            raise ErroTrabalho("area_pequena", "A área marcada é pequena demais para o carimbo. Marque ao menos 1,5 cm de largura por 0,6 cm de altura.")
        campos = _campos_da_caixa(n, rubrica.retangulo(m, a["x"] * largura, altura - a["y"] * altura - h, w, h))
    else:
        campos = _caixa_assinatura(dados, int(params.get("pagina") or 0), posicao)
    n, x, y, w, h = (float(v) for _, v in campos)
    return campos, (int(n), [x, y, x + w, y + h])


def _campo_para_assinar(existentes: list[dict], nome: str) -> dict:
    if not existentes:
        raise ErroTrabalho("sem_campo_assinatura", "Este PDF não tem campo de assinatura. Escolha outra posição para o carimbo.")
    if nome:
        c = next((c for c in existentes if c["nome"] == nome), None)
        if c is None:
            raise ErroTrabalho("campo_inexistente", "O campo de assinatura escolhido não existe neste PDF.")
        if c["assinado"]:
            raise ErroTrabalho("campo_ja_assinado", "O campo de assinatura escolhido já foi assinado. Escolha outro campo ou outra posição.")
        return c
    livres = [c for c in existentes if not c["assinado"]]
    if not livres:
        raise ErroTrabalho("campo_ja_assinado", "Os campos de assinatura deste PDF já foram assinados. Escolha outra posição para o carimbo.")
    if len(livres) > 1:
        raise ErroTrabalho("campo_nao_escolhido", f"O PDF tem {len(livres)} campos de assinatura livres. Escolha em qual deles assinar.")
    return livres[0]


def _conferir_lugar(antes: bytes, depois: bytes, lugar: tuple[int, list[float]]) -> dict:
    """O carimbo que apareceu está na página e no retângulo pedidos."""
    n, pedido = lugar
    try:
        velhos = {c["nome"] for c in formularios.campos_de_assinatura(ferramentas_pdf._leitor(antes)) if c["assinado"]}
        novos = [c for c in formularios.campos_de_assinatura(ferramentas_pdf._leitor(depois)) if c["assinado"] and c["nome"] not in velhos]
    except Exception:  # noqa: BLE001
        novos = []
    if len(novos) != 1:   # nomes repetidos ou formulário que o pypdf não lê: a assinatura está conferida, o lugar não
        return {"avisos": ["Não foi possível conferir o lugar do carimbo. Abra o arquivo e veja se ele está onde deve."]}
    if novos[0].get("pagina") != n or any(abs(a - b) > 1 for a, b in zip(novos[0]["retangulo"], pedido)):
        return {"estado": "divergente", "motivo": "o carimbo não ficou no lugar pedido."}
    return {"pagina_carimbo": n}


def _campos_da_caixa(n: int, caixa: tuple[float, float, float, float]) -> list[tuple[str, str]]:
    return [("pageNumber", str(n)), *((k, f"{v:.1f}") for k, v in zip(("x", "y", "width", "height"), caixa))]


def _curto(texto: str, maximo: int = 120) -> str:
    return texto if len(texto) <= maximo else texto[:maximo].rpartition(",")[0] + " e outras"


def _imagens_da_pagina(pg) -> int:
    recursos = pg.get("/Resources")
    xo = recursos.get_object().get("/XObject") if recursos is not None else None
    if xo is None:
        return 0
    return sum(1 for v in xo.get_object().values() if v.get_object().get("/Subtype") == "/Image")


def _conferir_carimbo(antes: bytes, depois: bytes, n: int) -> dict:
    from pypdf import PdfReader
    try:
        a, d = PdfReader(pdf_util.como_arquivo(antes)), PdfReader(pdf_util.como_arquivo(depois))
        if len(a.pages) != len(d.pages):
            return {"estado": "divergente", "motivo": "o número de páginas mudou."}
        if _imagens_da_pagina(d.pages[n - 1]) < _imagens_da_pagina(a.pages[n - 1]) + 1:
            return {"estado": "divergente", "motivo": "a imagem não apareceu na página escolhida."}
        for i, (pa, pd) in enumerate(zip(a.pages, d.pages), 1):
            if i == n:
                continue
            if rubrica._bytes_da_pagina(pa) != rubrica._bytes_da_pagina(pd) or _imagens_da_pagina(pa) != _imagens_da_pagina(pd):
                return {"estado": "divergente", "motivo": f"a página {i} também foi alterada."}
    except Exception:  # noqa: BLE001
        return {"estado": "divergente", "motivo": "o resultado não pôde ser lido pelo conferente independente."}
    return {"estado": "conferida", "paginas": len(d.pages)}


def _conferir_assinatura(antes: list[dict], depois: list[dict], cert: dict) -> dict:
    base = {"assinaturas_antes": len(antes), "assinaturas_depois": len(depois), "titular": cert["titular"],
            "certificado_sha256": cert["sha256"], "aviso": catalogo.AVISO_ASSINATURA}
    if len(depois) != len(antes) + 1:
        return {**base, "estado": "divergente", "motivo": "o número de assinaturas não aumentou em uma."}
    antigas_ok = [a.get("valid") for a in antes]
    if [a.get("valid") for a in depois[:len(antes)]] != antigas_ok:
        return {**base, "estado": "divergente", "motivo": "uma assinatura anterior mudou de situação."}
    nova = depois[-1]
    if nova.get("valid") is not True:
        return {**base, "estado": "divergente", "motivo": "a nova assinatura não passou na verificação de integridade."}
    if (nova.get("signerName") or "").strip() != cert["titular"].strip():
        return {**base, "estado": "divergente", "motivo": "o titular da nova assinatura não é o do certificado escolhido."}
    if nova.get("coversEntireDocument") is not True:
        return {**base, "estado": "divergente", "motivo": "a nova assinatura não cobre o documento inteiro."}
    return {**base, "estado": "conferida", "assinatura": _assinatura_publica(nova)}


_MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_MIME_ODT = "application/vnd.oasis.opendocument.text"


def _tipo_exportado(op_id: str, params: dict, conteudo: bytes) -> tuple[str, str] | None:
    """(tipo MIME, extensão) conferidos pela assinatura dos bytes. Texto precisa ser UTF-8 válido."""
    if op_id == "pdf_para_imagens":
        if conteudo.startswith(b"PK\x03\x04"):
            return "application/zip", "zip"
        if conteudo.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png", "png"
        if conteudo.startswith(b"\xff\xd8\xff"):
            return "image/jpeg", "jpg"
        if conteudo.startswith(blocos.TIFF):
            return "image/tiff", "tiff"
        return None
    if op_id == "extrair_anexos":
        return ("application/zip", "zip") if conteudo.startswith(b"PK\x03\x04") else None
    if op_id == "exportar_formulario" and params["formato"] == "xlsx":
        return (_MIME_XLSX, "xlsx") if conteudo.startswith(b"PK\x03\x04") else None
    if op_id == "exportar_formulario":
        return "text/csv; charset=utf-8", "csv"
    if op_id == "pdf_para_word":
        if not conteudo.startswith(b"PK\x03\x04"):
            return None
        return (_MIME_ODT, "odt") if params.get("formato") == "odt" else (_MIME_DOCX, "docx")
    if op_id == "pdf_para_texto" and params.get("formato") == "rtf":
        return ("application/rtf", "rtf") if conteudo.lstrip().startswith(b"{\\rtf") else None
    if op_id in ("pdf_para_texto", "pdf_para_markdown"):
        try:
            conteudo.decode("utf-8")
        except UnicodeDecodeError:
            return None
        if b"\x00" in conteudo:
            return None
        return ("text/markdown; charset=utf-8", "md") if op_id == "pdf_para_markdown" else ("text/plain; charset=utf-8", "txt")
    return None


def _assinatura_publica(a: dict) -> dict:
    """Seleciona e traduz campos conhecidos; textos limitados e sem caminhos de arquivo."""
    saida: dict = {}
    for k, nome in _CAMPOS_ASSINATURA.items():
        if k not in a or a[k] is None:
            continue
        v = a[k]
        if isinstance(v, str):
            v = re.sub(r"(/[\w.\-]+){2,}|[A-Za-z]:\\[^\s]+", "<caminho>", v)[:300]
        elif not isinstance(v, (bool, int, float)):
            continue
        saida[nome] = v
    if saida.get("revogacao") in _REVOGACAO:
        saida["revogacao"] = _REVOGACAO[saida["revogacao"]]
    ref = saida.get("referencia_de_tempo")
    if ref in _REFERENCIAS_TEMPO:
        saida["referencia_de_tempo"] = _REFERENCIAS_TEMPO[ref]
    saida["tipo"] = "Carimbo de tempo do documento (RFC 3161)" if ref == "document-timestamp" else "Assinatura digital"
    return saida


_REVOGACAO = {"not-checked": "não consultada", "good": "não revogado", "revoked": "revogado", "unknown": "desconhecida"}
_REFERENCIAS_TEMPO = {"document-timestamp": "carimbo de tempo do próprio documento",
                      "embedded-timestamp": "carimbo de tempo da assinatura", "signing-time": "hora declarada por quem assinou",
                      "current-time": "hora desta verificação"}


def extrair_pdfs_zip(dados: bytes, max_por_arquivo: int, max_membros: int = 200) -> list[tuple[str, bytes]]:
    """Extrai PDFs (nome, bytes) de um ZIP devolvido pelo núcleo, com limites contra expansão (zip bomb)."""
    saida: list[tuple[str, bytes]] = []
    total = 0
    with zipfile.ZipFile(io.BytesIO(dados)) as z:
        membros = [m for m in z.infolist() if not m.is_dir()]
        if len(membros) > max_membros:
            raise ErroTrabalho("resultado_excessivo", "O resultado tem arquivos demais.")
        for m in sorted(membros, key=lambda m: pdf_util.chave_natural(m.filename)):
            if m.file_size > max_por_arquivo or (m.compress_size and m.file_size / max(m.compress_size, 1) > 200):
                raise ErroTrabalho("resultado_excessivo", "Um dos arquivos do resultado excede os limites de tamanho.")
            total += m.file_size
            if total > max_por_arquivo * 4:
                raise ErroTrabalho("resultado_excessivo", "O resultado excede o limite de tamanho total.")
            conteudo = pdf_util.ler_membro(z, m)
            if conteudo.startswith(b"%PDF-"):
                saida.append((m.filename, conteudo))
    if not saida:
        raise ErroTrabalho("resposta_invalida", "O resultado não contém PDFs.")
    return saida


def iniciar_trabalhadores(executores: list[Executor]) -> tuple[threading.Event, list[threading.Thread]]:
    parar = threading.Event()
    lugares = memoria.Orcamento(LUGARES)
    for e in executores:
        e.memoria = lugares
    threads = [threading.Thread(target=e.laco, args=(parar,), name=f"trabalhador-{i}", daemon=True) for i, e in enumerate(executores)]
    for th in threads:
        th.start()
    return parar, threads


def esvaziar(executores: list[Executor], threads: list[threading.Thread], parar: threading.Event, limite_s: float = 600) -> None:
    """Depois de um trabalho passar do prazo: ninguém pega trabalho novo e os que estão em ordem terminam o que fazem. Quem
    chama encerra o processo em seguida (o contêiner volta sozinho), a única forma de parar a execução presa."""
    parar.set()
    fim = time.monotonic() + limite_s
    while time.monotonic() < fim and any(th.is_alive() and not ex.estourado for ex, th in zip(executores, threads)):
        time.sleep(0.2)


def aguardar(banco, tid: uuid.UUID, timeout_s: float = 120) -> dict:
    fim = time.monotonic() + timeout_s
    while time.monotonic() < fim:
        t = banco.um("SELECT * FROM trabalhos WHERE id = %s", (tid,))
        if t and t["estado"] in ("concluido", "falhou", "cancelado"):
            return t
        time.sleep(0.2)
    raise TimeoutError(str(tid))
