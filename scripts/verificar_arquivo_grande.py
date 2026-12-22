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

Relatório: relatorios/testes/verificacao-arquivo-grande-<data>.json
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import secrets
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from pypdf import PdfReader
from pypdf.generic import NameObject

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts"))
sys.path.insert(0, str(RAIZ / "plataforma"))
from autospdf import sinteticos  # noqa: E402
from verificar_carga import docker, estado_dos_conteineres  # noqa: E402
from verificar_implantacao import Sessao, etapa, etapas  # noqa: E402

MB = 1024 * 1024
FOLHAS = 20   # folhas diferentes, repetidas até o tamanho pedido
SERVICOS = ("plataforma", "trabalhador", "nucleo", "verificador")
OPERACOES = {"dividir": {"paginas": "10,20"}, "dividir_tamanho": {"criterio": "tamanho", "valor": 60}, "reorganizar_paginas": {"paginas": "3,1,2"},
             "remover_paginas": {"paginas": "2"}, "girar": {"angulo": "90"}, "comprimir": {}, "verificar_tarjas": {}, "validar_assinaturas": {}, "ocr": {}}


def folhas_digitalizadas(s: Sessao) -> list[bytes]:
    """Folhas de texto passadas pelo efeito de digitalização: a imagem de cada uma, como objeto pronto para outro PDF."""
    pdf = sinteticos.montar_pdf([sinteticos.Pagina().texto(72, 700, f"Folha {i} dos autos", 24).texto(72, 650, "Pedido de juntada.", 18)
                                 for i in range(1, FOLHAS + 1)], "Autos")
    t = s.operar("efeito_digitalizacao", [s.enviar("Folhas.pdf", pdf)["versao_atual"]["id"]], qualidade="media", rotacao="nenhuma", destino="novo_documento")
    if t["estado"] != "concluido":
        raise RuntimeError(f"efeito de digitalização: {t.get('erro')}")
    saida = []
    for p in PdfReader(io.BytesIO(s.c.get(f"/api/v1/versoes/{t['resultado']['saidas'][0]['versao_id']}/conteudo").content)).pages:
        img, objeto = next(iter(p["/Resources"]["/XObject"].values())).get_object(), io.BytesIO()
        for chave in img:
            img[NameObject(chave)] = img[chave].get_object()   # o que era referência ao outro PDF vai por extenso
        img.write_to_stream(objeto)
        saida.append(objeto.getvalue())
    return saida


def escrever_pdf(arquivo, folhas: list[bytes], tamanho: int) -> int:
    """Grava direto no disco, uma página por vez. Além da folha, cada página leva 2 MB de pontos aleatórios num canto: não
    comprimem, e nenhuma página é igual a outra. Devolve o número de páginas."""
    posicao, n = {}, 0

    def objeto(i: int, corpo: bytes) -> None:
        posicao[i] = arquivo.tell()
        arquivo.write(b"%d 0 obj\n" % i + corpo + b"\nendobj\n")

    arquivo.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    conteudo = b"q 595 0 0 842 0 0 cm /Folha Do Q q 40 0 0 40 540 10 cm /Pontos Do Q"
    objeto(3, b"<</Length %d>>stream\n" % len(conteudo) + conteudo + b"\nendstream")
    while arquivo.tell() < tamanho - 2 * MB:
        i = 4 + 3 * n
        objeto(i, b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</XObject<</Folha %d 0 R/Pontos %d 0 R>>>>/Contents 3 0 R>>" % (i + 1, i + 2))
        objeto(i + 1, folhas[n % len(folhas)])
        objeto(i + 2, b"<</Type/XObject/Subtype/Image/Width 2048/Height 1024/BitsPerComponent 8/ColorSpace/DeviceGray/Length %d>>stream\n" % (2 * MB)
               + os.urandom(2 * MB) + b"\nendstream")
        n += 1
    objeto(1, b"<</Type/Catalog/Pages 2 0 R>>")
    objeto(2, b"<</Type/Pages/Count %d/Kids[%s]>>" % (n, b" ".join(b"%d 0 R" % (4 + 3 * k) for k in range(n))))
    inicio = arquivo.tell()
    arquivo.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(posicao) + 1) + b"".join(b"%010d 00000 n \n" % posicao[i] for i in sorted(posicao)))
    arquivo.write(b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(posicao) + 1, inicio))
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


def pedir(s: Sessao, op: str, versao: str) -> tuple[str | None, str | None]:
    """O trabalho criado, ou o motivo da recusa."""
    r = s.c.post(f"/api/v1/operacoes/{op}", json={"entradas": [versao], "parametros": OPERACOES[op]})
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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True)
    ap.add_argument("--ca")
    ap.add_argument("--admin-email", required=True)
    ap.add_argument("--admin-senha-arquivo", required=True, type=Path)
    ap.add_argument("--mb", type=int, default=300, help="tamanho do PDF (100 ou mais)")
    ap.add_argument("--operacoes", default=",".join(OPERACOES), help="separadas por vírgula; vazio só envia, mostra e baixa")
    ap.add_argument("--prazo-min", type=int, default=60, help="quanto esperar cada operação")
    ap.add_argument("--pasta-temporaria", help="onde montar o PDF (padrão: a do sistema)")
    a = ap.parse_args()
    verify, sufixo, operacoes = a.ca or True, secrets.token_hex(3), [o for o in a.operacoes.split(",") if o]
    if desconhecidas := set(operacoes) - set(OPERACOES):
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
            paginas = escrever_pdf(f, folhas_digitalizadas(ana), a.mb * MB)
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

        for op in operacoes:
            tid, recusa = pedir(ana, op, vid)
            if recusa:
                etapa(f"{op}: não cabe nesta instalação, recusada antes de começar", True, mensagem=recusa)
                continue
            t = esperar(ana, {op: tid}, a.prazo_min * 60)[op]
            resultado, extra = t.pop("resultado"), {}
            if op == "ocr" and t["estado"] == "concluido":
                extra = conferir_ocr(ana, resultado, paginas)
            etapa(f"{op} em {a.mb} MB, sem recomeçar", t["estado"] == "concluido" and t.get("tentativas") in (None, 1) and extra.pop("ok", True), **t, **extra)
        juntas = {op: tid for op in ("dividir", "dividir_tamanho") if op in operacoes and (tid := pedir(ana, op, vid)[0])}
        if len(juntas) == 2:
            fim = esperar(ana, juntas, 2 * a.prazo_min * 60)
            etapa("dois trabalhos grandes pedidos juntos terminam, sem recomeçar", all(t["estado"] == "concluido" and t.get("tentativas") in (None, 1)
                  for t in fim.values()), **{op: {k: v for k, v in t.items() if k != "resultado"} for op, t in fim.items()})
        depois = estado_dos_conteineres(SERVICOS)
        etapa("nenhum contêiner reiniciou ou perdeu processo por falta de memória", depois == antes and not any(d["mortes_por_memoria"] for d in depois.values()),
              **depois)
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
