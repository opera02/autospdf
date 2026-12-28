#!/usr/bin/env python3
"""Um PDF de centenas de MB do começo ao fim, numa instalação isolada de teste (ADR 79).

Cria uma conta e um PDF digitalizado sintético do tamanho pedido, envia em partes (uma delas estragada de propósito), confere
páginas e download e roda as operações nele, uma a uma e depois duas ao mesmo tempo. No fim, confere que nenhum contêiner
reiniciou nem perdeu processo por falta de memória. Uma operação recusada antes de começar, por não caber na memória dada aos
contêineres, conta como certa e aparece no relatório com o limite. Rode na raiz do projeto, com o Compose apontando para a
instalação de teste. Precisa do dobro do tamanho em disco livre aqui e de cerca de 15 vezes no servidor: cada operação grava o
resultado dela. Requer: httpx e pypdf.

  python scripts/verificar_arquivo_grande.py --mb 600 --url https://localhost:8443 --ca build/caddy-raiz.crt \\
      --admin-email admin@exemplo.local --admin-senha-arquivo segredos/admin_senha.txt

Com --operacoes tudo, roda também as demais funções e as conversões de Office e de imagens (ADR 83). Demora horas e precisa de cerca de
60 vezes o tamanho em disco no servidor; dá para fazer por partes, passando só alguns nomes. A edição de um PDF assinado, as nuvens, o
celular e o assistente de IA dependem de certificado, conta ou aparelho, e não entram.

Relatório: relatorios/testes/verificacao-arquivo-grande-<data>.json
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import secrets
import sys
import tempfile
import time
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path

from pypdf import PdfReader
from pypdf.generic import NameObject

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts"))
sys.path.insert(0, str(RAIZ / "plataforma"))
from autospdf import sinteticos  # noqa: E402
from verificar_carga import conferir_conteineres, docker, estado_dos_conteineres  # noqa: E402
from verificar_implantacao import Sessao, etapa, etapas  # noqa: E402

MB = 1024 * 1024
FOLHAS = 20   # folhas diferentes, repetidas até o tamanho pedido
SERVICOS = ("plataforma", "trabalhador", "nucleo", "verificador")
OPERACOES = {"dividir": {"paginas": "10,20"}, "dividir_tamanho": {"criterio": "tamanho", "valor": 60}, "reorganizar_paginas": {"paginas": "3,1,2"},
             "remover_paginas": {"paginas": "2"}, "girar": {"angulo": "90"}, "verificar_tarjas": {}, "validar_assinaturas": {}, "ocr": {},
             "comprimir": {"metodo": "tamanho", "tamanho": 1}}   # 1 MB não dá: a busca vai até o último nível, que é o pior caso
PADRAO = tuple(OPERACOES)


def png_cinza(largura: int, altura: int, pontos: bytes, compressao: int = 6) -> bytes:
    linhas = b"".join(b"\0" + pontos[i * largura:(i + 1) * largura] for i in range(altura))
    partes = ((b"IHDR", largura.to_bytes(4, "big") + altura.to_bytes(4, "big") + b"\x08\0\0\0\0"), (b"IDAT", zlib.compress(linhas, compressao)), (b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(len(c).to_bytes(4, "big") + t + c + zlib.crc32(t + c).to_bytes(4, "big") for t, c in partes)


_LOGO = "data:image/png;base64," + base64.b64encode(png_cinza(80, 40, bytes([90]) * 3200)).decode()
OPERACOES |= {
    "unir": {}, "bates_varios": {"prefixo": "A-"}, "sobrepor": {}, "comparar": {}, "numerar_paginas": {}, "cabecalho_rodape": {"rodape_centro": "Folha {pagina}"},
    "marca_dagua": {"texto": "CÓPIA"}, "marca_dagua_imagem": {"imagem": _LOGO}, "carimbo_texto": {"texto": "RECEBIDO"}, "carimbo_qr": {"conteudo": "https://exemplo.invalid/autos"}, "adicionar_imagem": {"imagem": _LOGO},
    "assinatura_visual": {"imagem": _LOGO}, "metadados": {"titulo": "Autos"}, "editar_marcadores": {"marcadores": [{"titulo": "Início", "pagina": 1}, {"titulo": "Fim", "pagina": 20}]},
    "dividir_capitulos": {}, "dividir_secoes": {}, "dividir_qr": {}, "organizar_paginas": {"plano": [{"pagina": n, "rotacao": 0} for n in range(30, 0, -1)]},
    "remover_em_branco": {}, "recortar": {"area": [{"pagina": 1, "x": 0.1, "y": 0.1, "largura": 0.7, "altura": 0.7}]}, "remover_margens": {}, "redimensionar_paginas": {},
    "varias_por_folha": {}, "livreto": {}, "poster": {}, "endireitar_paginas": {}, "tarjar_texto": {"termos": "honorários"},
    "tarjar_regioes": {"regioes": [{"pagina": 1, "x": 0.1, "y": 0.1, "largura": 0.3, "altura": 0.1}]}, "cores": {}, "ajustar_imagem": {}, "efeito_digitalizacao": {},
    "proteger_senha": {"senha": "senha-de-teste-1"}, "remover_senha": {"senha": "senha-de-teste-1"}, "sanitizar": {}, "achatar": {}, "reparar": {}, "converter_pdfa": {},
    "incorporar_fontes": {}, "remover_imagens": {}, "extrair_imagens": {}, "separar_fotos": {},
    "criar_campos": {"campos": [{"tipo": "texto", "nome": "nome", "pagina": 1, "x": 0.1, "y": 0.1, "largura": 0.2, "altura": 0.03}]},
    "preencher_formulario": {"valores": {"nome": "Maria"}}, "desbloquear_formulario": {}, "exportar_formulario": {},
    "adicionar_anexos": {"arquivos": [{"nome": "nota.txt", "conteudo": base64.b64encode(b"ola").decode()}]}, "renomear_anexo": {"anexo": 1, "novo_nome": "outra.txt"},
    "extrair_anexos": {}, "excluir_anexos": {"anexos": [1]}, "informacoes_pdf": {}, "verificar_pdfa": {}, "javascript_pdf": {}, "informacao_oculta": {}, "verificar_prompts_citacoes": {},
    "remover_informacao_oculta": {"categorias": ["metadata"]}, "verificar_acessibilidade": {}, "corrigir_acessibilidade": {"titulo": "Autos"}, "renomear_pelo_titulo": {},
    "ler_ocr": {"paginas": "1"}, "ler_paragrafos": {"paginas": "2"}, "anotar": {"tipo": "nota", "texto": "Conferir", "areas": [{"pagina": 1, "x": 0.2, "y": 0.2, "largura": 0.05, "altura": 0.05}]},
    "remover_anotacoes": {}, "desenhar": {"desenhos": [{"pagina": 1, "tipo": "elipse", "cor": "#D32F2F", "espessura": 2, "pontos": [[0.1, 0.1], [0.4, 0.2]]}]}, "substituir_texto": {"procurar": "honorários", "substituir": "custas", "paginas": "2"},
    "pdf_para_imagens": {"dpi": 72}, "pdf_para_cbz": {"dpi": 72}, "pdf_para_word": {}, "pdf_para_powerpoint": {}, "pdf_para_texto": {}, "pdf_para_markdown": {}, "pdf_para_excel": {},
    "pdf_para_csv": {}, "pdf_para_html": {}, "pdf_para_xml": {}, "pdf_para_epub": {}}
FORA = {"aplicar_revisao_ocr", "editar_paragrafos", "editar_campos", "recuperar_revisao", "executar_javascript", "remover_assinatura_digital", "gravar_comentarios", "carimbo_tempo",
        "assinar_certificado", "assinar_token", "executar_automacao", "executar_proposta_ia", "pagina_unica", "criar_portfolio", "achatar_portfolio"}   # pedem um PDF ou um serviço próprio
CONVERSOES = ("converter_office", "converter_imagens")
COM_OUTRO = {"unir", "bates_varios", "sobrepor", "comparar"}   # o segundo PDF é o das folhas, pequeno
RESULTADO_DE = {"remover_senha": "proteger_senha", "renomear_anexo": "adicionar_anexos", "extrair_anexos": "adicionar_anexos", "excluir_anexos": "adicionar_anexos",
                "dividir_capitulos": "editar_marcadores", "preencher_formulario": "criar_campos", "desbloquear_formulario": "criar_campos", "exportar_formulario": "criar_campos",
                "remover_anotacoes": "anotar"}   # sem um comentário, ela só responde que não há o que remover
NADA_A_FAZER = {"sem_folha_separadora", "sem_fotos", "sem_tabelas", "sem_margens", "sem_paginas_em_branco", "sem_correcao", "nada_a_fazer"}   # leu tudo e respondeu


def folhas_digitalizadas(s: Sessao) -> tuple[list[bytes], str]:
    """Folhas de texto passadas pelo efeito de digitalização: a imagem de cada uma, como objeto pronto para outro PDF. E a versão delas."""
    pdf = sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 700, f"Folha {i} dos autos", 24).texto(72, 650, "Pedido de juntada.", 18)
                                 for i in range(1, FOLHAS + 1)], "Autos")
    folhas = s.enviar("Folhas.pdf", pdf)["versao_atual"]["id"]
    t = s.operar("efeito_digitalizacao", [folhas], qualidade="media", rotacao="nenhuma", destino="novo_documento")
    if t["estado"] != "concluido":
        raise RuntimeError(f"efeito de digitalização: {t.get('erro')}")
    saida = []
    for p in PdfReader(io.BytesIO(s.c.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content)).pages:
        img, objeto = next(iter(p["/Resources"]["/XObject"].values())).get_object(), io.BytesIO()
        for chave in img:
            img[NameObject(chave)] = img[chave].get_object()   # o que era referência ao outro PDF vai por extenso
        img.write_to_stream(objeto)
        saida.append(objeto.getvalue())
    return saida, folhas


def escrever_pdf(arquivo, folhas: list[bytes], tamanho: int, linhas: int = 1024) -> int:
    """Grava direto no disco, uma página por vez. Além da folha, cada página leva 2 KB por linha de pontos aleatórios num canto: não
    comprimem, e nenhuma página é igual a outra. A página 2 tem também uma linha de texto, e o arquivo tem autor, para haver metadados a
    remover. Devolve o número de páginas."""
    posicao, n = {}, 0

    def objeto(i: int, corpo: bytes) -> None:
        posicao[i] = arquivo.tell()
        arquivo.write(b"%d 0 obj\n" % i + corpo + b"\nendobj\n")

    arquivo.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    conteudo = b"q 595 0 0 842 0 0 cm /Folha Do Q q 40 0 0 40 540 10 cm /Pontos Do Q"
    objeto(3, b"<</Length %d>>stream\n" % len(conteudo) + conteudo + b"\nendstream")
    linha = b" BT /F 12 Tf 72 500 Td (Contrato de honor\xe1rios.) Tj ET"
    objeto(4, b"<</Length %d>>stream\n" % len(conteudo + linha) + conteudo + linha + b"\nendstream")
    while arquivo.tell() < tamanho - 2048 * linhas:
        i = 5 + 3 * n
        objeto(i, b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</F<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>>>"
               b"/XObject<</Folha %d 0 R/Pontos %d 0 R>>>>/Contents %d 0 R>>" % (i + 1, i + 2, 4 if n == 1 else 3))
        objeto(i + 1, folhas[n % len(folhas)])
        objeto(i + 2, b"<</Type/XObject/Subtype/Image/Width 2048/Height %d/BitsPerComponent 8/ColorSpace/DeviceGray/Length %d>>stream\n" % (linhas, 2048 * linhas)
               + os.urandom(2048 * linhas) + b"\nendstream")
        n += 1
    objeto(1, b"<</Type/Catalog/Pages 2 0 R>>")
    objeto(5 + 3 * n, b"<</Author(Conta de teste)>>")
    objeto(2, b"<</Type/Pages/Count %d/Kids[%s]>>" % (n, b" ".join(b"%d 0 R" % (5 + 3 * k) for k in range(n))))
    inicio = arquivo.tell()
    arquivo.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(posicao) + 1) + b"".join(b"%010d 00000 n \n" % posicao[i] for i in sorted(posicao)))
    arquivo.write(b"trailer<</Size %d/Root 1 0 R/Info %d 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(posicao) + 1, 5 + 3 * n, inicio))
    return n


def enviar_em_partes(s: Sessao, arquivo, tamanho: int) -> dict:
    """Como a tela faz. Devolve o documento criado."""
    r = s.c.post("/api/v1/envios", json={"nome": "Autos.pdf", "tamanho": tamanho})
    if r.status_code != 201:
        raise RuntimeError(f"o envio não foi aceito ({r.status_code}): {r.text[:300]}")
    envio, soma, demora, recusada = r.json(), hashlib.sha256(), 0.0, None
    inicio = time.monotonic()
    for n in range(1, envio["partes"] + 1):
        dados = arquivo.read(envio["parte_bytes"])
        soma.update(dados)
        if n == 2:   # chega diferente do que saiu: tem de ser recusada, e só ela vai de novo
            recusada = s.c.post(f"/api/v1/envios/{envio['id']}/partes/2", files={"parte": ("p", b"x" + dados[1:])},
                                data={"sha256": hashlib.sha256(dados).hexdigest()}).status_code
        t0 = time.monotonic()
        s.c.post(f"/api/v1/envios/{envio['id']}/partes/{n}", files={"parte": ("p", dados)}, data={"sha256": hashlib.sha256(dados).hexdigest()}).raise_for_status()
        demora = max(demora, time.monotonic() - t0)
    etapa("partes enviadas; a que chegou estragada foi recusada e enviada de novo", recusada == (422 if envio["partes"] > 1 else None),
          partes=envio["partes"], segundos=round(time.monotonic() - inicio), parte_mais_lenta_s=round(demora, 1))
    t0 = time.monotonic()
    r = s.c.post(f"/api/v1/envios/{envio['id']}/concluir", json={"sha256": soma.hexdigest()})
    resposta = time.monotonic() - t0
    while r.json()["estado"] == "montando":
        time.sleep(1)
        r = s.c.get(f"/api/v1/envios/{envio['id']}")
    d = r.json()
    v = (d["resultado"] or {}).get("versao_atual") or {}
    etapa("arquivo montado, com o tamanho e o SHA-256 do original; a resposta veio em menos de 60 s", d["estado"] == "concluido" and resposta < 60
          and (v.get("tamanho"), v.get("sha256")) == (tamanho, soma.hexdigest()), resposta_s=round(resposta, 1), montagem_s=round(time.monotonic() - t0, 1),
          erro=d["erro"])
    return d["resultado"]


def documento_do_word(arquivo, tamanho: int) -> None:
    """Um .docx só de fotos, uma por parágrafo, até o tamanho pedido."""
    tipos = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" '
             'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="png" ContentType="image/png"/><Override PartName='
             '"/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    rels = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{}</Relationships>'
    foto = ('<w:p><w:r><w:drawing><wp:inline><wp:extent cx="4000000" cy="2000000"/><wp:docPr id="{0}" name="f{0}"/><a:graphic><a:graphicData uri="http://schemas.'
            'openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr><pic:cNvPr id="{0}" name="f{0}"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed='
            '"f{0}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="4000000" cy="2000000"/></a:xfrm><a:prstGeom '
            'prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>')
    n = max(1, tamanho // (2 * MB) - 1)
    with zipfile.ZipFile(arquivo, "w", zipfile.ZIP_STORED) as z:
        z.writestr("[Content_Types].xml", tipos)
        z.writestr("_rels/.rels", rels.format(f'<Relationship Id="d" Type="{rel}/officeDocument" Target="word/document.xml"/>'))
        z.writestr("word/_rels/document.xml.rels", rels.format("".join(f'<Relationship Id="f{i}" Type="{rel}/image" Target="media/f{i}.png"/>' for i in range(1, n + 1))))
        z.writestr("word/document.xml", '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="' + rel
                   + '" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                   'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:body>' + "".join(foto.format(i) for i in range(1, n + 1)) + "</w:body></w:document>")
        for i in range(1, n + 1):
            z.writestr(f"word/media/f{i}.png", png_cinza(2048, 1024, os.urandom(2 * MB), 0))


def fotos(arquivo, tamanho: int) -> list[int]:
    """Imagens uma atrás da outra; devolve o tamanho de cada uma. São no máximo 50, então cada uma cresce com o total."""
    n = min(50, max(1, tamanho // (4 * MB)))
    altura, tamanhos = max(256, tamanho // n // 4096 - 8), []
    for _ in range(n):
        tamanhos.append(arquivo.write(png_cinza(4096, altura, os.urandom(4096 * altura), 0)))
    return tamanhos


def converter(s: Sessao, op: str, mb: int, pasta: str | None, limite_s: float, *, cabe: bool = False) -> None:
    """Office e imagens: vão em partes, e a conversão roda como um trabalho. O que não cabe é repetido no tamanho que a recusa informa."""
    with tempfile.TemporaryFile(dir=pasta) as f:
        corpo = {"nome": "Fotos.docx", "tipo": "office"}
        if op == "converter_office":
            documento_do_word(f, mb * MB)
        else:
            corpo = {"nome": "Fotos.pdf", "tipo": "imagens", "arquivos": [{"tamanho": t} for t in fotos(f, mb * MB)]}
        tamanho = f.tell()
        f.seek(0)
        r = s.c.post("/api/v1/envios", json={**corpo, "tamanho": tamanho})
        if r.status_code == 413:
            mensagem = r.json()["erro"]["mensagem"]
            etapa(f"{op} em {tamanho // MB} MB: não cabe nesta instalação, recusado antes de começar", not cabe, mensagem=mensagem)
            if not cabe and (aceita := re.search(r"aceita até (\d+) MB", mensagem)):
                converter(s, op, int(aceita[1]) - 2, pasta, limite_s, cabe=True)
            return
        r.raise_for_status()
        envio, soma, t0 = r.json(), hashlib.sha256(), time.monotonic()
        for n in range(1, envio["partes"] + 1):
            dados = f.read(envio["parte_bytes"])
            soma.update(dados)
            s.c.post(f"/api/v1/envios/{envio['id']}/partes/{n}", files={"parte": ("p", dados)}, data={"sha256": hashlib.sha256(dados).hexdigest()}).raise_for_status()
    s.c.post(f"/api/v1/envios/{envio['id']}/concluir", json={"sha256": soma.hexdigest()}).raise_for_status()
    while (d := s.c.get(f"/api/v1/envios/{envio['id']}").json())["estado"] not in ("concluido", "falhou") and time.monotonic() - t0 < limite_s:
        time.sleep(1)
    etapa(f"{op} em {tamanho // MB} MB", d["estado"] == "concluido", segundos=round(time.monotonic() - t0), erro=d.get("erro"))


def pedir(s: Sessao, op: str, entradas: list[str]) -> tuple[str | None, str | None]:
    """O trabalho criado, ou o motivo da recusa."""
    r = s.c.post(f"/api/v1/operacoes/{op}", json={"entradas": entradas, "parametros": OPERACOES[op]})
    if r.status_code == 413 and r.json()["erro"]["codigo"] == "arquivo_grande_para_operacao":
        return None, r.json()["erro"]["mensagem"]
    r.raise_for_status()
    return r.json()["id"], None


def esperar(s: Sessao, trabalhos: dict[str, str], limite_s: float) -> dict[str, dict]:
    """O fim de cada trabalho, com os segundos desde agora."""
    inicio, fim = time.monotonic(), {}
    while len(fim) < len(trabalhos) and time.monotonic() - inicio < limite_s:
        for op, tid in trabalhos.items():
            t = {} if op in fim else s.c.get(f"/api/v1/trabalhos/{tid}").json()
            if t.get("estado") in ("concluido", "falhou", "cancelado"):
                fim[op] = {"estado": t["estado"], "segundos": round(time.monotonic() - inicio), "tentativas": t.get("tentativas"), "erro": t.get("erro"),
                           "resultado": t.get("resultado") or {}}
        time.sleep(1)
    return {op: fim.get(op, {"estado": "não terminou no prazo", "resultado": {}}) for op in trabalhos}


def sem_verificar(resultado: dict) -> list[str]:
    """O motivo de cada verificação de tarjas que não chegou a uma resposta: a operação termina “concluída” mesmo assim."""
    return [v.get("codigo") or "sem motivo" for v in (resultado, *resultado.get("verificacoes", [])) if v.get("estado") == "inconclusiva"]


def conferir_ocr(s: Sessao, resultado: dict, paginas: int) -> dict:
    """Uma página de cada bloco, pelo texto."""
    v, certas, olhadas = resultado["saidas"][0]["versao_id"], 0, range(1, paginas + 1, 19)
    with tempfile.TemporaryFile() as f:
        with s.c.stream("GET", f"/api/v1/versoes/{v}/conteudo") as r:
            for b in r.iter_bytes(MB):
                f.write(b)
        pdf = PdfReader(f)
        certas = sum(f"Folha {(i - 1) % FOLHAS + 1} dos" in (pdf.pages[i - 1].extract_text() or "") for i in olhadas)
    return {"ok": len(pdf.pages) == paginas and certas == len(olhadas), "paginas_conferidas": len(olhadas), "com_o_texto_certo": certas}


def rodar(s: Sessao, operacoes: list[str], vid: str, outro: str, paginas: int, mb: int, pasta: str | None, limite_s: float) -> None:
    """Uma operação de cada vez, na ordem dada: a que usa o resultado de outra vem depois dela."""
    feitas, recusadas = {}, set()
    for op in operacoes:
        if op in CONVERSOES:
            converter(s, op, mb, pasta, limite_s)
            continue
        anterior = RESULTADO_DE.get(op)
        if anterior and anterior not in feitas:
            etapa(f"{op}: usa o resultado de {anterior}, que não há", anterior in recusadas)
            continue
        tid, recusa = pedir(s, op, [feitas[anterior] if anterior else vid, *([outro] if op in COM_OUTRO else [])])
        if recusa:
            recusadas.add(op)
            etapa(f"{op}: não cabe nesta instalação, recusada antes de começar", True, mensagem=recusa)
            continue
        t = esperar(s, {op: tid}, limite_s)[op]
        resultado, extra = t.pop("resultado"), {}
        if op == "ocr" and t["estado"] == "concluido":
            extra = conferir_ocr(s, resultado, paginas)
        if inconclusivas := sem_verificar(resultado):
            extra = {"ok": False, "tarjas_sem_verificar": inconclusivas}
        if resultado.get("saidas"):
            feitas[op] = resultado["saidas"][0]["versao_id"]
        nada = (t.get("erro") or {}).get("codigo") in NADA_A_FAZER
        etapa(f"{op} em {mb} MB, sem recomeçar", (t["estado"] == "concluido" or nada) and t.get("tentativas") in (None, 1) and extra.pop("ok", True), **t, **extra)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True)
    ap.add_argument("--ca")
    ap.add_argument("--admin-email", required=True)
    ap.add_argument("--admin-senha-arquivo", required=True, type=Path)
    ap.add_argument("--mb", type=int, default=300, help="tamanho do PDF (100 ou mais)")
    ap.add_argument("--operacoes", default=",".join(PADRAO), help="separadas por vírgula; “tudo” para todas; vazio só envia, mostra e baixa")
    ap.add_argument("--prazo-min", type=int, default=60, help="quanto esperar cada operação")
    ap.add_argument("--pasta-temporaria", help="onde montar o PDF (padrão: a do sistema)")
    a = ap.parse_args()
    verify, sufixo, operacoes = a.ca or True, secrets.token_hex(3), [o for o in a.operacoes.split(",") if o]
    if operacoes == ["tudo"]:
        operacoes = [*OPERACOES, *CONVERSOES]
    if desconhecidas := set(operacoes) - set(OPERACOES) - set(CONVERSOES):
        ap.error(f"operações desconhecidas: {', '.join(sorted(desconhecidas))}")
    if a.mb < 100:
        ap.error("use --mb 100 ou mais: as operações pedem páginas que um arquivo menor não tem")
    try:
        adm = Sessao(a.url, verify, a.admin_email, a.admin_senha_arquivo.read_text(encoding="utf-8").strip())
        email = f"grande-{sufixo}@verificacao.local"
        r = adm.c.post("/api/v1/usuarios", json={"nome": f"Arquivo grande {sufixo}", "email": email}).json()
        ana = Sessao(a.url, verify, email, r["senha_inicial"])
        ana.c.timeout = 300
        antes = estado_dos_conteineres(SERVICOS)
        with tempfile.TemporaryFile(dir=a.pasta_temporaria) as f:
            folhas, outro = folhas_digitalizadas(ana)
            paginas = escrever_pdf(f, folhas, (a.mb - 10) * MB)   # as que juntam outro arquivo somam os dois no limite
            tamanho = f.tell()
            f.seek(0)
            versao = enviar_em_partes(ana, f, tamanho)["versao_atual"]
        vid = versao["id"]
        demora = {}
        for nome, caminho in (("lista de páginas", "paginas"), ("primeira página", "paginas/1/miniatura"), ("última página", f"paginas/{paginas}/miniatura")):
            t0 = time.monotonic()
            r = ana.c.get(f"/api/v1/versoes/{vid}/{caminho}")
            demora[nome] = round(time.monotonic() - t0, 1) if r.status_code == 200 else f"erro {r.status_code}"
        etapa(f"as {paginas} páginas aparecem", versao["paginas"] == paginas and all(isinstance(d, float) for d in demora.values()), segundos=demora)
        soma, t0, primeiro = hashlib.sha256(), time.monotonic(), None
        with ana.c.stream("GET", f"/api/v1/versoes/{vid}/conteudo") as r:
            for b in r.iter_bytes(MB):
                primeiro = primeiro or time.monotonic() - t0
                soma.update(b)
        etapa("download igual ao original, e começa em menos de 60 s", soma.hexdigest() == versao["sha256"] and primeiro < 60,
              primeiro_byte_s=round(primeiro, 1), total_s=round(time.monotonic() - t0, 1))

        rodar(ana, operacoes, vid, outro, paginas, a.mb, a.pasta_temporaria, a.prazo_min * 60)
        juntas = {op: tid for op in ("dividir", "dividir_tamanho") if op in operacoes and (tid := pedir(ana, op, [vid])[0])}
        if len(juntas) == 2:
            fim = esperar(ana, juntas, 2 * a.prazo_min * 60)
            etapa("dois trabalhos grandes pedidos juntos terminam, sem recomeçar", all(t["estado"] == "concluido" and t.get("tentativas") in (None, 1)
                  for t in fim.values()), **{op: {k: v for k, v in t.items() if k != "resultado"} for op, t in fim.items()})
        certo, estado = conferir_conteineres(antes, estado_dos_conteineres(SERVICOS))
        etapa("nenhum contêiner reiniciou ou perdeu processo por falta de memória", certo, **estado)
        picos = {s: round(int(docker("compose", "exec", "-T", s, "cat", "/sys/fs/cgroup/memory.peak") or 0) / MB) for s in SERVICOS}
        etapa("pico de memória de cada contêiner desde a partida, em MB (o cache de disco conta e enche até o limite)", all(picos.values()), **picos)
        for d in ana.c.get("/api/v1/arquivos", params={"limite": 200}).json().get("arquivos", []):
            ana.c.delete(f"/api/v1/arquivos/{d['id']}", params={"confirmar": True})
    except Exception as e:  # noqa: BLE001
        etapa("execução sem exceção", False, erro=f"{type(e).__name__}: {e}")

    rel = RAIZ / "relatorios" / "testes"
    rel.mkdir(parents=True, exist_ok=True)
    quando = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    resultado = "ok" if etapas and all(x["ok"] for x in etapas) else "falha"
    (rel / f"verificacao-arquivo-grande-{quando}.json").write_text(json.dumps(
        {"quando": quando, "url": a.url, "mb": a.mb, "etapas": etapas, "resultado": resultado}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("resultado:", resultado)
    sys.exit(0 if resultado == "ok" else 1)


if __name__ == "__main__":
    main()
