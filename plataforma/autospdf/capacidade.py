"""Até que tamanho de arquivo cada operação cabe nesta instalação (ADR 79).

Um arquivo que não cabe na memória derruba o contêiner no meio do trabalho, e com ele o que os outros estavam fazendo. Aqui a
recusa vem antes, com o tamanho que cabe. As contas usam a memória dada a cada contêiner (as mesmas variáveis do compose) e o
consumo medido com PDFs digitalizados de 150 e 300 MB, conferido com os contêineres no limite que a conta dá para 300 MB."""

from __future__ import annotations

import dataclasses

from . import blocos, catalogo
from .adaptadores.pdfcraft import MAX_ARQUIVO_MB as PDFCRAFT_MAX

MB = 1024 * 1024
# Medido: quantas vezes o tamanho do arquivo, além de uma parte fixa em MB.
# Núcleo: o Java ocupa o teto dele (metade do contêiner, em compose.yaml) antes de limpar, e o /tmp, que também é memória, soma
# por cima. Dividir 302 MB num contêiner de 3 GB usou 1.711 MB no Java e 1.242 no /tmp; com 2,7 GB, o sistema matou o núcleo.
PARTE_JAVA = 0.5
# Um .docx de 299 MB, só de fotos, usou 1.635 e 1.141; cem fotos de 12 megapixels, 269 MB, 1.756 e 269: a mesma conta serve.
JAVA = 5.1                    # vezes o arquivo que cabem no teto do Java
TMP_NUCLEO = (40, 4.0)
# A biblioteca do núcleo que converte Office recusa acima de 512 MiB (constante dela, na versão 0.6.1), que é também o maior arquivo que o Word
# abre. O núcleo regrava o pacote antes de entregar a ela, e ele pode crescer um pouco: a diferença é a folga.
OFFICE_MAX = 500
# O programa, fora do teto do Java e do /tmp, cresce com o arquivo: 175 MB com 302 num núcleo recém-ligado, mas 1.181 com 589 num que já tinha
# feito mais de cem operações. Com 6 GB, o sistema matou esse núcleo no fim do ensaio de 600 MB. Vale o pior dos dois.
FORA_DO_JAVA = (100, 1.85)
_NUCLEO = {                   # as que gastam mais: (parte fixa fora do Java, vezes o arquivo no /tmp)
    "dividir_capitulos": (230, 4.1),   # com 100 MB em 1,4 GB, o Java passou do teto em 374 MB, e o contêiner caiu numa de duas vezes
    "sobrepor": (100, 5.3),            # o núcleo repete a imagem da folha de cima em cada página: papel timbrado digitalizado dobrou o resultado
    "pdf_para_html": (100, 5.9), "pdf_para_xml": (100, 5.9)}   # o LibreOffice grava as imagens em texto: 275 MB no /tmp com 50 MB de PDF
# Trabalhador: a conta tem uns 15% de folga sobre o maior pico medido. Com 2% (1.570 MB para um pico de 1.533), um trabalho sozinho
# passava, e o segundo de uma sequência derrubou o contêiner. Os picos de todas as operações com 100 MB estão em test_z_operacoes_grandes.py.
TRABALHADOR = (300, 3.9)      # guarda o arquivo e o resultado: dividir usou 1.276 MB com 302 MB de PDF (antes da limpeza do ADR 91)
TRABALHADOR_PYPDF = (300, 4.8)   # a plataforma monta com o pypdf: dividir por tamanho usou 1.533 MB com 302 MB; o OCR em blocos, 1.269 MB
TRABALHADOR_DUAS_VEZES = (300, 6.3)   # ela regrava antes e depois do núcleo: até 546 MB com 100. O comprimir guarda a melhor tentativa: 499
_TRABALHADOR = {
    **dict.fromkeys(("ocr", "organizar_paginas", "recortar", "comparar", "adicionar_imagem", "carimbo_texto", "carimbo_qr", "marca_dagua_imagem",
                     "assinatura_visual", "incorporar_fontes", "tarjar_regioes"), TRABALHADOR_PYPDF),
    **dict.fromkeys(("remover_paginas", "reorganizar_paginas", "remover_em_branco", "dividir", "dividir_tamanho", "remover_margens", "redimensionar_paginas",
                     "varias_por_folha", "livreto", "criar_campos", "editar_campos", "adicionar_anexos", "renomear_anexo", "excluir_anexos", "dividir_capitulos",
                     "dividir_secoes", "dividir_qr", "tarjar_texto", "comprimir", "ajustar_imagem", "executar_automacao", "executar_proposta_ia"), TRABALHADOR_DUAS_VEZES),
    "poster": (300, 7.0)}
# Quantas vezes o PDF as imagens feitas dele pesam: 100 MB viraram 398 a 150 pontos por polegada, e 50 MB, 395 no efeito de digitalização
_IMAGENS = {**dict.fromkeys(blocos.EXPORTA_IMAGENS, 4), "efeito_digitalizacao": 8}
TRABALHADOR_PAGINAS = (150, 3.6)   # vezes o arquivo mais as páginas do pedido: 829 MB com 150 MB de PDF, 1.305 com 302, e 90 MB nas páginas
VERIFICADOR = (200, 3.2)      # verificar tarjas: o arquivo no /tmp e o programa
# As que o PdfCraft faz no documento inteiro: (memória do verificador, o /tmp dele), que também é memória. Com 99 MB, ler usou 235 MB, e
# gravar, 624 (o programa guarda o arquivo e o resultado, e os dois ficam ainda no /tmp).
_LE, _GRAVA = ((200, 2.6), (16, 1.0)), ((200, 5.9), (16, 2.05))
_PDFCRAFT_INTEIRO = {"informacao_oculta": _LE, "verificar_acessibilidade": _LE, "recuperar_revisao": _LE, "remover_informacao_oculta": _GRAVA, "remover_anotacoes": _GRAVA,
                     "corrigir_acessibilidade": _GRAVA, "cabecalho_rodape": _GRAVA, "bates_varios": _GRAVA,
                     "executar_javascript": ((200, 6.3), (16, 3.1))}   # recebe também a cópia sem os scripts de abertura

# Os programas que o comprimir chama lá, além do núcleo (ADR 93), nas mesmas contas. O do preto e branco abre uma imagem de cada vez.
_PROGRAMAS = {"traco": ((900, 2.7), (16, 2.0)), "qpdf": _GRAVA}

# O portfólio tem um máximo próprio, por arquivo. Uma operação nova entra aqui, ou é medida antes: o teste das medidas cobra.
GRANDES = set(catalogo.OPERACOES) - {"criar_portfolio", "achatar_portfolio"}
# O núcleo recebe poucas páginas de cada vez: o arquivo inteiro não precisa caber nele.
_EM_BLOCOS = {"ocr", "tarjar_texto", "tarjar_regioes", "efeito_digitalizacao", "cores", *blocos.EXPORTA_IMAGENS}
# Acima do que o PdfCraft recebe inteiro, só as páginas do pedido vão para ele, e a plataforma remonta o arquivo (ADR 83).
POR_PAGINAS = {"ler_ocr", "aplicar_revisao_ocr", "ler_paragrafos", "editar_paragrafos", "anotar", "desenhar", "substituir_texto"}


def _trabalhador(op_id: str) -> tuple[float, float]:
    return _TRABALHADOR.get(op_id, TRABALHADOR)


def _cabe(total_mb: float, fixo: float, vezes: float) -> float:
    return max(0.0, (total_mb - fixo) / vezes) if total_mb else float("inf")


def nucleo_mb(config, op_id: str = "") -> float:
    """O maior arquivo que o núcleo recebe inteiro."""
    java, (fora, tmp) = config.memoria_nucleo_mb * PARTE_JAVA, _NUCLEO.get(op_id, (FORA_DO_JAVA[0], TMP_NUCLEO[1]))
    return min(_cabe(java, 0, JAVA), _cabe(config.memoria_nucleo_mb, java + fora, FORA_DO_JAVA[1] + tmp), _cabe(config.tmp_nucleo_mb, TMP_NUCLEO[0], tmp))


def verificador_mb(config) -> float:
    return _cabe(config.memoria_verificador_mb, *VERIFICADOR)


def memoria_mb(config, op: catalogo.Operacao) -> float:
    """O maior arquivo que cabe na memória de todos os contêineres por onde a operação passa."""
    limites = [_cabe(config.memoria_trabalhador_mb, *_trabalhador(op.id))]
    if (op.componente == "nucleo-stirling" and op.id not in _EM_BLOCOS) or op.id == "assinar_token":   # a assinatura do token é conferida lá
        limites.append(nucleo_mb(config, op.id))
    if op.id == "verificar_tarjas" or op.verificar_apos:
        limites += [verificador_mb(config), PDFCRAFT_MAX]
    if op.id in _PDFCRAFT_INTEIRO:
        limites.append(PDFCRAFT_MAX)
        da_memoria, do_tmp = _PDFCRAFT_INTEIRO[op.id]
        if config.pdfcraft_modo == "servico":
            limites += [_cabe(config.memoria_verificador_mb, *da_memoria), _cabe(config.tmp_verificador_mb, *do_tmp)]
        else:   # o programa roda dentro do trabalhador
            limites.append(_cabe(config.memoria_trabalhador_mb, *(a + b for a, b in zip(_trabalhador(op.id), da_memoria))))
    return min(limites)


def indice_mb(config) -> float:
    """O maior pedido de “Unir PDFs” com página de índice: com a união pronta, a plataforma a regrava com as folhas na frente."""
    return _cabe(config.memoria_trabalhador_mb, *TRABALHADOR_DUAS_VEZES)


def programa_mb(config, recurso: str) -> float:
    """O maior arquivo que o qpdf ou o conversor para preto e branco recebe."""
    da_memoria, do_tmp = _PROGRAMAS[recurso]
    if config.pdfcraft_modo == "servico":
        return min(_cabe(config.memoria_verificador_mb, *da_memoria), _cabe(config.tmp_verificador_mb, *do_tmp))
    return _cabe(config.memoria_trabalhador_mb, *(a + b for a, b in zip(_trabalhador("comprimir"), da_memoria)))


def inteiro_mb(config, op_id: str) -> float:
    """O maior arquivo que a operação recebe de uma vez só. Nas de POR_PAGINAS, também o maior recorte."""
    op = catalogo.OPERACOES[op_id]
    limites = [config.max_soma_mb if op_id in GRANDES else config.max_entradas_mb, memoria_mb(config, op)]
    if op_id == "converter_office":
        limites.append(OFFICE_MAX)
    if op_id in POR_PAGINAS:   # acima disso vão só as páginas do pedido
        limites.append(config.max_upload_mb if config.pdfcraft_modo == "servico" else PDFCRAFT_MAX)
    return min(limites)


def maximo_mb(config, op_id: str) -> float:
    inteiro = inteiro_mb(config, op_id)
    if op_id not in POR_PAGINAS:
        return inteiro
    return max(inteiro, min(config.max_soma_mb, _cabe(config.memoria_trabalhador_mb, *TRABALHADOR_PAGINAS) - inteiro))


def parte_da_memoria(config, op: catalogo.Operacao, tamanho: int, indice: bool = False) -> float:
    """Quanto da memória disponível o trabalho ocupa, de 0 a 1: dois que somam mais que 1 não rodam ao mesmo tempo. `indice`: a união com
    página de índice gasta mais."""
    ocupa, maximo = tamanho / MB, min(memoria_mb(config, op), indice_mb(config) if indice else float("inf"))
    if op.id in POR_PAGINAS and ocupa > inteiro_mb(config, op.id):
        ocupa, maximo = ocupa + inteiro_mb(config, op.id), _cabe(config.memoria_trabalhador_mb, *TRABALHADOR_PAGINAS)
    if op.id in _IMAGENS:   # as imagens pesam mais que o PDF, e resultado_mb deixa que ocupem o resto da memória
        maximo = _cabe(config.memoria_trabalhador_mb, TRABALHADOR[0], 1 + 3 * _IMAGENS[op.id])
    return min(1.0, ocupa / maximo) if 0 < maximo < float("inf") else 0.0


def resultado_mb(config, tamanho: int) -> float:
    """O maior resultado que o trabalhador monta com o arquivo na memória: ele guarda o que recebe, e gravar faz mais uma cópia e meia."""
    return _cabe(config.memoria_trabalhador_mb, TRABALHADOR[0] + tamanho / MB, 3)


def com_prazo(op: catalogo.Operacao, tamanho: int) -> catalogo.Operacao:
    """Os prazos do catálogo valem até 100 MB; daí em diante crescem com o arquivo. O OCR já conta por bloco de páginas."""
    vezes = tamanho / (100 * MB)
    return op if vezes <= 1 or op.id == "ocr" else dataclasses.replace(op, timeout_s=int(op.timeout_s * vezes))


def mensagem(op: catalogo.Operacao, tamanho: int, maximo: float) -> str:
    if op.id == "converter_office" and maximo == OFFICE_MAX:   # mais memória não muda este
        return (f"“{op.nome}” aceita até {maximo:.0f} MB, e o pedido tem {tamanho / MB:.0f} MB. Reduza as imagens e os vídeos do documento, ou divida-o, "
                "e envie de novo.")
    return (f"“{op.nome}” aceita até {maximo:.0f} MB neste servidor, e o pedido tem {tamanho / MB:.0f} MB. Divida o arquivo e use uma parte, "
            "ou peça à administração mais memória para esta operação.")
