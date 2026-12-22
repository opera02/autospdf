"""Até que tamanho de arquivo cada operação cabe nesta instalação (ADR 79).

Um arquivo que não cabe na memória derruba o contêiner no meio do trabalho, e com ele o que os outros estavam fazendo. Aqui a
recusa vem antes, com o tamanho que cabe. As contas usam a memória dada a cada contêiner (as mesmas variáveis do compose) e o
consumo medido com PDFs digitalizados de 150 e 300 MB, conferido com os contêineres no limite que a conta dá para 300 MB."""

from __future__ import annotations

import dataclasses

from . import catalogo

MB = 1024 * 1024
# Medido: quantas vezes o tamanho do arquivo, além de uma parte fixa em MB.
# Núcleo: o Java ocupa o teto dele (metade do contêiner, em compose.yaml) antes de limpar, e o /tmp, que também é memória, soma
# por cima. Dividir 302 MB num contêiner de 3 GB usou 1.711 MB no Java e 1.242 no /tmp; com 2,7 GB, o sistema matou o núcleo.
PARTE_JAVA = 0.5
JAVA = 5.1                    # vezes o arquivo que cabem no teto do Java
TMP_NUCLEO = (40, 4.0)
FORA_DO_JAVA = 300            # o programa, fora do teto e do /tmp
# Trabalhador: a conta tem uns 15% de folga sobre o maior pico medido. Com 2% (1.570 MB para um pico de 1.533), um trabalho sozinho
# passava, e o segundo de uma sequência derrubou o contêiner.
TRABALHADOR = (300, 3.9)      # dividir usou 1.276 MB com 302 MB de PDF
TRABALHADOR_PYPDF = (300, 4.8)   # a plataforma monta com o pypdf: dividir por tamanho usou 1.533 MB com 302 MB; o OCR em blocos, 1.269 MB
VERIFICADOR = (200, 3.2)      # o corpo, a cópia no /tmp e o programa

# Medidas com arquivos grandes. As demais ficam no limite de antes, a soma das entradas (AUTOSPDF_MAX_ENTRADAS_MB).
GRANDES = {"dividir", "dividir_tamanho", "comprimir", "girar", "remover_paginas", "reorganizar_paginas", "unir", "ocr", "assinar_token",
           "assinar_certificado", "validar_assinaturas", "verificar_tarjas"}
_PYPDF = {"ocr", "dividir_tamanho"}


def _cabe(total_mb: float, fixo: float, vezes: float) -> float:
    return max(0.0, (total_mb - fixo) / vezes) if total_mb else float("inf")


def nucleo_mb(config) -> float:
    """O maior arquivo que o núcleo recebe inteiro."""
    java = config.memoria_nucleo_mb * PARTE_JAVA
    return min(_cabe(java, 0, JAVA), _cabe(config.memoria_nucleo_mb, java + FORA_DO_JAVA, TMP_NUCLEO[1]), _cabe(config.tmp_nucleo_mb, *TMP_NUCLEO))


def memoria_mb(config, op: catalogo.Operacao) -> float:
    """O maior arquivo que cabe na memória de todos os contêineres por onde a operação passa."""
    limites = [_cabe(config.memoria_trabalhador_mb, *(TRABALHADOR_PYPDF if op.id in _PYPDF or op.componente == "plataforma" else TRABALHADOR))]
    if (op.componente == "nucleo-stirling" and op.id != "ocr") or op.id == "assinar_token":   # o OCR vai em blocos; a assinatura é conferida lá
        limites.append(nucleo_mb(config))
    if op.id == "verificar_tarjas" or op.verificar_apos:
        limites.append(_cabe(config.memoria_verificador_mb, *VERIFICADOR))
    return min(limites)


def maximo_mb(config, op_id: str) -> float:
    op = catalogo.OPERACOES[op_id]
    limites = [config.max_soma_mb if op_id in GRANDES else config.max_entradas_mb, memoria_mb(config, op)]
    if op.componente == "pdfcraft" and op_id != "verificar_tarjas" and config.pdfcraft_modo == "servico":
        limites.append(config.max_upload_mb)   # as edições guardam várias cópias no verificador
    return min(limites)


def parte_da_memoria(config, op: catalogo.Operacao, tamanho: int) -> float:
    """Quanto da memória disponível o trabalho ocupa, de 0 a 1: dois que somam mais que 1 não rodam ao mesmo tempo."""
    maximo = memoria_mb(config, op)
    return min(1.0, tamanho / MB / maximo) if 0 < maximo < float("inf") else 0.0


def com_prazo(op: catalogo.Operacao, tamanho: int) -> catalogo.Operacao:
    """Os prazos do catálogo valem até 100 MB; daí em diante crescem com o arquivo. O OCR já conta por bloco de páginas."""
    vezes = tamanho / (100 * MB)
    return op if vezes <= 1 or op.id == "ocr" else dataclasses.replace(op, timeout_s=int(op.timeout_s * vezes))


def mensagem(op: catalogo.Operacao, tamanho: int, maximo: float) -> str:
    return (f"“{op.nome}” aceita até {maximo:.0f} MB neste servidor, e o pedido tem {tamanho / MB:.0f} MB. Divida o arquivo e use uma parte, "
            "ou peça à administração mais memória para esta operação.")
