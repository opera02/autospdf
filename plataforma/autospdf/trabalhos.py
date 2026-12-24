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

from . import capacidade, celular, chegada, conversoes, envios, memoria, notificacoes, observabilidade, office, pedidos_assinatura, token_a3
from . import acessibilidade, anexos, anotacoes, auditoria, automacoes, blocos, cabecalhos, carimbo, catalogo, certificados, comentarios, desenhos, divisao, execucao_js, exportacao, ferramentas_pdf, formularios, icp_guarda, icp_rede, imagem_cor, imagens, inspecao, layout, ocr_blocos, oculto, paragrafos, pdf_util, recorte, revisao_ocr, riscos, servicos
from .adaptadores.pdfcraft import FalhaExecucao, PdfCraft, ResultadoAuditoria
from .adaptadores.stirling import ErroNucleo, Stirling
from .armazenamento import Armazenamento, CotaExcedida, DestinoIndisponivel
from . import autorizacao
from .autorizacao import NaoEncontrado, Principal, SemPermissao, documento_do_dono, principal_do_usuario, versao_para_leitura

log = logging.getLogger("autospdf.trabalhos")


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
            self._falhar(t, e.codigo, e.mensagem, e.codigo in ("nucleo_indisponivel", "nucleo_interrompido", "tempo_excedido"))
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
        with self._lugar_na_memoria(capacidade.parte_da_memoria(self.config, op, soma)):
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
            relatorio = ferramentas_pdf.comparar(entradas[0], entradas[1])
            self._publicar_relatorio(t, op, versoes, {"comparacao": {"resumo": relatorio["resumo"]}}, relatorio)
            return
        if op.id == "validar_assinaturas":
            assinaturas = [_assinatura_publica(a) for a in self.stirling.validar_assinaturas(entradas[0])]
            self._publicar_relatorio(t, op, versoes, icp_guarda.relatorio(self.banco, icp_rede.cliente(self.config), entradas[0], assinaturas, params["mostrar_cpf"]))
            return
        if op.id in ("informacoes_pdf", "verificar_pdfa", "javascript_pdf", "informacao_oculta", "verificar_acessibilidade"):
            self._inspecionar(t, op, versoes, entradas[0])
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
            saidas, conferencia = self._saida_unica(op, versoes[0], anexos.criar_portfolio(self.stirling, documentos, params["titulo"]))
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
        verificacoes = [self._auditar(s.dados) for s in saidas] if verificar else None
        self._publicar_documentos(t, op, p, versoes, saidas, params, conferencia, verificacoes)

    def _passo(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Operação de uma entrada que devolve PDF: usada direto e como passo de automação."""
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
        if op.id == "tarjar_regioes":
            return self._tarjar_regioes(op, versao, dados, params)
        if op.id in ("preencher_formulario", "criar_campos", "editar_campos"):
            return self._formulario(op, versao, dados, params)
        if op.id == "adicionar_anexos":
            return self._saida_unica(op, versao, anexos.adicionar(self.stirling, dados, params["arquivos"]))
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
        if op.id in ("remover_informacao_oculta", "recuperar_revisao", "corrigir_acessibilidade"):
            return self._oculto_acessibilidade(op, versao, dados, params)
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
        if op.id == "achatar" and not params.get("somente_formularios", True):
            dados = self._fixar(dados)[0]  # o núcleo desenha a imagem da página girada na caixa sem rotação
        return self._transformar(op, versao, dados, params)

    def _imagem_cor(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Imagem e cor (PDF-30): uma ou mais chamadas ao núcleo e a conferência independente do resultado."""
        atual, fim = dados, time.monotonic() + op.timeout_s   # um prazo só para todas as chamadas
        for campos, anexos_ in imagem_cor.chamadas(op, dados, params):
            resta = fim - time.monotonic()
            if resta <= 0:
                raise ErroTrabalho("tempo_excedido", "A operação passou do tempo máximo. Aplique em menos páginas por vez.")
            try:
                atual = self._nucleo(op, params, atual, lambda pdf, _p, c=campos, a=anexos_, s=resta: self.stirling.chamar(
                    op.endpoint, [("entrada.pdf", pdf)], c, timeout_s=s, anexos=a).conteudo)
            except ErroNucleo as e:
                raise imagem_cor.traduzir_erro(op.id, e) from e
            pdf_util.validar_pdf(atual, self.config.max_resultado_bytes)
        conferencia = imagem_cor.conferir(op.id, dados, atual, params)
        if conferencia["estado"] != "conferida":
            raise ErroTrabalho("conferencia_divergente", "A conferência independente do resultado falhou: " + conferencia["motivo"]
                               + " O resultado foi descartado.")
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(atual, f"{base}{op.sufixo}.pdf")], conferencia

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

    def _secoes(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        colunas, linhas = params["colunas"], params["linhas"]
        total = ferramentas_pdf.info_paginas(dados)["paginas"] * colunas * linhas
        if params.get("separar") and total > divisao.MAX_PARTES:
            raise ErroTrabalho("partes_demais", f"Seriam {total} arquivos; o máximo é {divisao.MAX_PARTES}. Salve as seções em um arquivo só.")
        r = self.stirling.chamar(op.endpoint, [("entrada.pdf", self._fixar(dados)[0])],
                                 [*op.fixos, ("horizontalDivisions", str(colunas - 1)), ("verticalDivisions", str(linhas - 1))], timeout_s=op.timeout_s)
        novo = r.conteudo
        if params.get("eliminar_fora"):
            novo = self._em_blocos(op, novo, blocos.PAGINAS, lambda pdf, _p: self.stirling.chamar(
                "/api/v1/misc/flatten", [("entrada.pdf", pdf)], [("flattenOnlyForms", "false"), ("renderDpi", "200")], timeout_s=op.timeout_s).conteudo)
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        if ferramentas_pdf.info_paginas(novo)["paginas"] != total:
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou seções a mais ou a menos. O resultado foi descartado.")
        base = servicos.nome_seguro(versao["documento_nome"])[:-4] + op.sufixo
        if not params.get("separar"):
            return [Saida(novo, f"{base}.pdf")], {"estado": "nao_aplicavel"}
        return [Saida(d, f"{base} parte {i}.pdf") for i, d in enumerate(self._cortar(novo, list(range(1, total))), 1)], {"estado": "nao_aplicavel"}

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
        if layout.tem_campos(dados):  # o núcleo também gera a aparência dos campos que ainda não têm
            dados = self.stirling.chamar("/api/v1/misc/flatten", [("entrada.pdf", dados)], [("flattenOnlyForms", "true")]).conteudo
        return layout.fixar_paginas(dados, em_pe)

    def _recortar(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        paginas = layout.lista_paginas(params.get("paginas"), ferramentas_pdf.info_paginas(dados)["paginas"])
        if op.id == "recortar":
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
        orientacao = params.get("orientacao")
        acompanhar = op.id == "redimensionar_paginas" and orientacao == "auto" and params["tamanho"] != "CUSTOM"
        fixado, viradas = self._fixar(dados, em_pe=acompanhar)
        if op.id == "pagina_unica" and layout.altura_total(fixado) > layout.MAX_ALTURA_PAGINA:
            raise ErroTrabalho("pagina_longa_demais", "A página única passaria do tamanho que os leitores de PDF abrem "
                               "(cerca de 17 páginas A4). Divida o arquivo antes.")
        if orientacao == "auto":
            orientacao = "LANDSCAPE" if op.id == "varias_por_folha" and params["por_folha"] == "2" else "PORTRAIT"
        extras = [("orientation", orientacao)] if orientacao else []
        if op.id == "redimensionar_paginas":
            extras.append(("scaleFactor", f"{float(params['escala']) / 100:.4f}"))
        if op.id == "livreto":
            extras.append(("addGutter", "true" if params["margem_dobra"] else "false"))
        saidas, conferencia = self._transformar(op, versao, fixado, params, extras)
        return [Saida(layout.girar(s.dados, viradas, 270), s.nome) for s in saidas], conferencia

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
        if len(saidas) == 1:
            return [Saida(saidas[0].dados, f"{rotulo}.pdf")]
        return [Saida(s.dados, servicos.nome_seguro(f"{rotulo}{s.final or f' parte {j}'}.pdf")) for j, s in enumerate(saidas, 1)]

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
                              **({"paginas_sem_texto": conf["paginas_sem_texto"]} if conf.get("paginas_sem_texto") else {})})
            atual = saidas[0].dados
        return saidas, relatorio, verificar

    def _auditar(self, dados: bytes) -> ResultadoAuditoria:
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

    def _pdfcraft(self, acao: Callable):
        """Roda `acao(motor)` no PdfCraft, seja como processo local, seja no serviço verificador."""
        motor = self.verificador if self.config.pdfcraft_modo == "servico" else self.pdfcraft if self.config.pdfcraft_modo == "processo" else None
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
        with self._recorte(op, dados, [x["pagina"] for x in no_lugar] if no_lugar else pedido["paginas"]) as r:
            pedido = {k: r.levar(v) if k in ("paginas", "areas", "desenhos") else v for k, v in pedido.items()}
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
        if op.id == "remover_informacao_oculta":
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
        paginas = 0
        for i, d in enumerate(entradas, 1):
            try:
                paginas += ferramentas_pdf.info_paginas(d)["paginas"]
            except ferramentas_pdf.ErroPdf as e:
                raise ErroTrabalho(e.codigo, f"No documento {i} da lista: {e.mensagem}") from None
        inicio, digitos = params["inicio"], params["digitos"]
        if inicio + paginas - 1 >= 10 ** digitos:
            raise ErroTrabalho("digitos_insuficientes", f"São {paginas} páginas: os números não cabem em {digitos} dígito(s). Aumente a quantidade de dígitos.")
        numerados = self._pdfcraft(lambda m: m.numerar_bates(entradas, prefixo=params["prefixo"], sufixo=params["sufixo"], digitos=digitos, inicio=inicio))

        def rotulo(n: int) -> str:
            return f"{params['prefixo']}{n:0{digitos}d}{params['sufixo']}"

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
        r = self.stirling.unir(list(zip(nomes, entradas)), marcadores=bool(params.get("marcadores")),
                               remover_assinaturas=bool(params.get("remover_assinaturas")))
        pdf_util.validar_pdf(r.conteudo, max(self.config.max_resultado_bytes, self.config.max_upload_bytes * len(entradas)))
        conferencia = conferir_ordem(entradas, r.conteudo)
        if conferencia["estado"] == "divergente":
            raise ErroTrabalho("conferencia_divergente",
                               "A conferência independente encontrou páginas fora da ordem pedida. O resultado foi descartado.")
        nome = params.get("nome_saida") or f"União de {len(entradas)} arquivos.pdf"
        return [Saida(r.conteudo, servicos.nome_seguro(nome))], conferencia

    def _ocr(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Arquivo grande vai em blocos (ADR 77): numa chamada só, o núcleo guarda os arquivos de trabalho de todas as páginas."""
        if (pdf_util.contar_paginas(dados) or 0) <= ocr_blocos.PAGINAS_POR_BLOCO:
            return self._ocr_inteiro(op, versao, dados, params)
        campos = catalogo.campos_nucleo(op, params)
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
            return self._ocr_inteiro(op, versao, dados, params)
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        return [Saida(novo, f"{servicos.nome_seguro(versao['documento_nome'])[:-4]}{op.sufixo}.pdf")], {"estado": "nao_aplicavel", "paginas_sem_texto": blocos.sem_texto}

    def _ocr_inteiro(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        maximo = min(self.config.max_entradas_mb, capacidade.nucleo_mb(self.config))
        if len(dados) > maximo * memoria.MB:   # poucas páginas enormes, ou um PDF que não se separa: não há bloco menor para mandar
            raise ErroTrabalho("arquivo_grande_para_operacao", f"Este PDF não pôde ser separado em blocos de páginas, e inteiro o OCR aceita até "
                               f"{maximo:.0f} MB neste servidor. Divida o arquivo e faça o OCR de cada parte.")
        saidas, conferencia = self._transformar(op, versao, dados, params)
        vazias = ocr_blocos.paginas_sem_texto(saidas[0].dados)
        return saidas, conferencia if vazias is None else {**conferencia, "paginas_sem_texto": vazias}

    # -- páginas que viram imagem (ADR 83)
    def _nucleo(self, op: catalogo.Operacao, params: dict, dados: bytes, chamar: Callable[[bytes, list[int] | None], bytes]) -> bytes:
        """`chamar(pdf, páginas)` com o arquivo inteiro ou, onde o núcleo guardaria a imagem de todas as páginas, com poucas de cada vez."""
        if blocos.vira_imagem(op.id, params):
            por_vez = min(blocos.PAGINAS, blocos.PAGINAS_EFEITO) if op.id == "efeito_digitalizacao" else blocos.PAGINAS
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
            folhas = montar(resultado) if montar else blocos.Folhas(dados, resultado)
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

    def _tarjar_regioes(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Em PDF grande só as páginas com tarja viram imagem: com todas, o resultado teria muitas vezes o tamanho do original."""
        ferramentas_pdf.campos_tarja(dados, params["regioes"])   # página que não existe ou de medidas confusas: recusa antes de começar
        marcadas = sorted({r["pagina"] for r in params["regioes"]})
        so = marcadas if len(dados) > self.config.max_upload_bytes else None

        def chamar(pdf: bytes, paginas: list[int] | None) -> bytes:
            onde = {n: k for k, n in enumerate(paginas, 1)} if paginas else None
            regioes = [{**r, "pagina": onde[r["pagina"]]} for r in params["regioes"] if r["pagina"] in onde] if onde else params["regioes"]
            return self.stirling.chamar(op.endpoint, [("entrada.pdf", pdf)], catalogo.campos_nucleo(op, params) + ferramentas_pdf.campos_tarja(pdf, regioes),
                                        timeout_s=op.timeout_s).conteudo

        novo = self._em_blocos(op, dados, blocos.PAGINAS, chamar, lambda maximo: blocos.Folhas(dados, maximo, so))
        pdf_util.validar_pdf(novo, self.config.max_resultado_bytes)
        if so and not blocos.sem_texto(novo, marcadas):
            raise ErroTrabalho("conferencia_divergente", "A conferência independente encontrou texto numa página que devia ter virado imagem. O resultado foi descartado.")
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(novo, f"{base}{op.sufixo}.pdf")], {"estado": "conferida", "leitor": "pypdf", "paginas_em_imagem": so} if so else {"estado": "nao_aplicavel"}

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
        if params.get("visivel", True):
            campos += _caixa_assinatura(dados, int(params.get("pagina") or 0), params.get("posicao") or "inferior_direito")
        assinado = self.stirling.assinar(dados, p12, campos, timeout_s=op.timeout_s)
        pdf_util.validar_pdf(assinado, self.config.max_resultado_bytes)
        depois = self.stirling.validar_assinaturas(assinado)
        conferencia = _conferir_assinatura(antes, depois, r)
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
        caixa = None
        if params.get("visivel", True):
            cx = dict(_caixa_assinatura(dados, int(params.get("pagina") or 0), params.get("posicao") or "inferior_direito"))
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
                            "original_intacto": True})
        with self.banco.conexao() as c:
            c.execute("UPDATE token_certificados SET usado_em = now() WHERE id = %s", (r["id"],))
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(assinado, f"{base}{op.sufixo}.pdf")], conferencia

    def _assinatura_visual(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[list[Saida], dict]:
        """Imagem da rubrica na página escolhida (carimbo de imagem do núcleo), conferida por leitor independente:
        mesmas páginas, uma imagem a mais na página escolhida e as demais páginas sem nenhuma mudança."""
        try:
            img = imagens.ler(base64.b64decode(params["imagem"]))
        except (imagens.ImagemInvalida, ValueError, KeyError) as e:
            raise ErroTrabalho("imagem_invalida", "A imagem da assinatura não pôde ser lida.") from e
        n, caixa = _caixa_imagem(dados, img, int(params.get("pagina") or 0), params.get("posicao") or "inferior_direito",
                                 params.get("x"), params.get("y"), float(params.get("altura") or 50))
        campos = catalogo.campos_nucleo(op, params) + [
            ("pageNumbers", str(n)), ("overrideX", f"{caixa['x_abs']:.2f}"), ("overrideY", f"{caixa['y_abs']:.2f}"),
            ("fontSize", f"{caixa['altura']:.2f}")]
        r = self.stirling.chamar(op.endpoint, [("entrada.pdf", dados)], campos, timeout_s=op.timeout_s,
                                 anexos=[("stampImage", f"assinatura.{img.extensao}", img.dados, img.tipo)])
        pdf_util.validar_pdf(r.conteudo, self.config.max_resultado_bytes)
        conferencia = _conferir_carimbo(dados, r.conteudo, n)
        if conferencia["estado"] != "conferida":
            raise ErroTrabalho("conferencia_divergente", "A conferência da assinatura visual falhou: " + conferencia["motivo"]
                               + " O resultado foi descartado.")
        conferencia.update({"pagina": n, "posicao": {k: round(caixa[k], 1) for k in ("x", "y", "largura", "altura")},
                            "aviso": catalogo.AVISO_ASSINATURA_VISUAL})
        base = servicos.nome_seguro(versao["documento_nome"])[:-4]
        return [Saida(r.conteudo, f"{base}{op.sufixo}.pdf")], conferencia

    def _exportar(self, op: catalogo.Operacao, versao: dict, dados: bytes, params: dict) -> tuple[str, str, bytes, dict | None]:
        """Resultado que não é PDF (imagens, documentos, planilhas, texto). O tipo é decidido pelos bytes, nunca pelo
        cabeçalho do núcleo, e só entram formatos da lista abaixo."""
        base, conferencia = servicos.nome_seguro(versao["documento_nome"])[:-4], None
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
            conteudo, tipo_ext, conferencia = exportacao.concluir(op.id, dados, conteudo, base)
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
                certo = imagem_cor.traduzir_erro(op.id, e)
                if paginas is not None and getattr(certo, "codigo", "") == "sem_fotos":
                    return b""
                raise certo from e

        if op.id not in blocos.EXPORTA_IMAGENS:
            return chamar(dados, None)
        return self._em_blocos(op, dados, blocos.PAGINAS, chamar, lambda maximo: blocos.Imagens(dados, maximo, op.id, params.get("paginas")))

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

    def _publicar_relatorio(self, t: dict, op: catalogo.Operacao, versoes: list[dict], resultado: dict,
                            relatorio: dict | None = None) -> None:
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
                                detalhe={"entradas": [str(v["id"]) for v in versoes]})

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
                     and len(saidas) == 1 and versoes[0].get("meu_papel") in autorizacao.PODE_EDITAR)
            pedido = None
            if params.get("_pedido_assinatura") and op.id == "assinar_certificado" and len(saidas) == 1:
                # SIG-04: quem está na vez de um pedido grava a assinatura como versão seguinte do documento do pedido.
                pedido = self._vez_no_pedido(c, params["_pedido_assinatura"], t, versoes[0])
                mesma = True
            verificados = []
            for indice, s in enumerate(saidas):
                if mesma:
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
            antes = (t["tentativas"] - 1) * (TETO_OCR_S if t["operacao"] == "ocr" else prazo_total(self._op or op))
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


def _caixa_assinatura(dados: bytes, pagina: int, posicao: str) -> list[tuple[str, str]]:
    """Carimbo visível de 220 x 70 pt a 36 pt da borda, no sistema de coordenadas da própria página (origem no canto
    inferior esquerdo da MediaBox, como o núcleo espera)."""
    from pypdf import PdfReader
    try:
        leitor = PdfReader(pdf_util.como_arquivo(dados))
        total = len(leitor.pages)
    except Exception as e:  # noqa: BLE001
        raise ErroTrabalho("pdf_ilegivel", "Não foi possível ler o PDF para posicionar a assinatura.") from e
    n = total if pagina == 0 else pagina
    if not 1 <= n <= total:
        raise ErroTrabalho("pagina_inexistente", f"O documento tem {total} página(s); a página {pagina} não existe.")
    caixa = leitor.pages[n - 1].mediabox
    x0, y0, largura, altura = float(caixa.left), float(caixa.bottom), float(caixa.width), float(caixa.height)
    w, h, m = min(220.0, largura - 72), min(70.0, altura - 72), 36.0
    x = x0 + (m if posicao.endswith("esquerdo") else largura - m - w)
    y = y0 + (m if posicao.startswith("inferior") else altura - m - h)
    return [("pageNumber", str(n)), ("x", f"{x:.1f}"), ("y", f"{y:.1f}"), ("width", f"{w:.1f}"), ("height", f"{h:.1f}")]


def _caixa_imagem(dados: bytes, img, pagina: int, posicao: str, x: float | None, y: float | None,
                  altura: float) -> tuple[int, dict]:
    """Retângulo da imagem em pontos. x/y personalizados contam a partir do canto inferior esquerdo da página; o núcleo
    recebe coordenadas absolutas da MediaBox (canto inferior esquerdo da imagem) e a altura; a largura segue a proporção."""
    from pypdf import PdfReader
    try:
        leitor = PdfReader(pdf_util.como_arquivo(dados))
        total = len(leitor.pages)
    except Exception as e:  # noqa: BLE001
        raise ErroTrabalho("pdf_ilegivel", "Não foi possível ler o PDF para posicionar a assinatura.") from e
    n = total if pagina == 0 else pagina
    if not 1 <= n <= total:
        raise ErroTrabalho("pagina_inexistente", f"O documento tem {total} página(s); a página {pagina} não existe.")
    mb = leitor.pages[n - 1].mediabox
    x0, y0, lp, ap = float(mb.left), float(mb.bottom), float(mb.width), float(mb.height)
    m = 36.0
    h = min(altura, ap - 2 * m if ap > 2 * m else ap)
    w = h * img.largura / img.altura
    if w > lp - 2 * m > 0:  # imagem larga demais para a página: reduz mantendo a proporção
        w = lp - 2 * m
        h = w * img.altura / img.largura
    if posicao == "personalizada":
        if x is None or y is None:
            raise ErroTrabalho("posicao_incompleta", "Informe as duas coordenadas (x e y) para a posição personalizada.")
        rx, ry = min(float(x), max(0.0, lp - w)), min(float(y), max(0.0, ap - h))
    else:
        rx = m if posicao.endswith("esquerdo") else lp - m - w
        ry = m if posicao.startswith("inferior") else ap - m - h
    return n, {"x": rx, "y": ry, "largura": w, "altura": h, "x_abs": x0 + rx, "y_abs": y0 + ry}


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
            ca, cd = pa.get_contents(), pd.get_contents()
            if (ca.get_data() if ca else b"") != (cd.get_data() if cd else b"") or _imagens_da_pagina(pa) != _imagens_da_pagina(pd):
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
