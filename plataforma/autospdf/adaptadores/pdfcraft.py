"""Adaptador do PdfCraft (pdfcraft-cli), executado como processo isolado.

Contrato (pdfcraft-cli 0.23.1, revisão fixada em upstream.lock):
  pdfcraft-cli audit <arquivo.pdf>
    stdout: {"file": str, "findings": [{"page": int>=1, "kind": str, "rect": [4 números],
             "covered_text": str}], "count": int}
    código de saída 0 quando não há achados; diferente de 0 quando há achados OU quando a
    auditoria não pôde rodar (nesse caso não há JSON válido em stdout).
  pdfcraft-cli info <arquivo.pdf>
    stdout: JSON com "pages" (int), "encrypted" (bool), "repairs" (lista); código 1 se ilegível.
  pdfcraft-cli text <arquivo.pdf>   texto extraído, páginas separadas por form feed (\\f).
  pdfcraft-cli run doc_bates_multi --root . files=[{"input","output"}] prefix= suffix= digits= start_number=
    stdout: {"completed", "failed", "files": [{"first", "last", "pages", "status"}]}. Cada valor é lido como JSON quando
    possível ("2026" viraria número), por isso os textos vão sempre codificados como JSON.
  pdfcraft-cli run --script passos.json --root . --report
    stdout: {"ok": bool, "steps": [{"tool", "status", "result": [objeto]}]}; o primeiro doc_open recebe doc=1. Usado com
    doc_header_footer (marcas <<1>> = número, contado só entre as páginas marcadas, e <<n>> = total do documento) e com
    form_detect_fields add=false ({"fields": [{"page", "kind", "name", "rect", "comb"?}]}, em pontos, sem rotação).
    Revisão de OCR: ocr_words engine=tesseract ({"pages": [{"page", "words": [{"text", "box" [x,y,l,a] em pontos do topo
    esquerdo da página exibida, "confidence", "band", "suspect"}], "mean_confidence", "already_on_page", "skipped"?}],
    "review"? com retain_review, handle por processo a partir de 1}) e ocr_review_apply {review, corrections:[{page, word,
    text}], output_mode} ({"applied", "review"}). O Tesseract é achado por PDFCRAFT_TESSERACT (caminho absoluto) ou PATH.
    Informação oculta (PDF-35): doc_hidden_info ({"total", "categories": [{"category", "label", "count"}]}),
    doc_revisions ({"revisions": [{"revision", "end", "bytes", "signed_by": [campos]}], "unsaved_changes"}) e
    doc_remove_hidden {categories} ({"removed", ...}; o doc_save seguinte reescreve o arquivo inteiro).
    Acessibilidade (PDF-33): accessibility_check ({"passed", "failed", "manual", "skipped", "results": [{"rule", "name",
    "category", "status" passed|failed|manual|skipped, "findings": [{"page"?, "message", ...}]}]}),
    accessibility_fix {rule: title|primary-language|tab-order, value?} ({"rule", "status"}) e accessibility_autotag_apply
    ({"count", "running_count", ...}; recusa PDF com imagens, desenhos, anotações, formulários ou marcação existente).

Divergência observada (teste em 2026-12-18, build local da revisão 191fa21): `audit` sobre um
arquivo com cabeçalho %PDF- mas sem árvore de páginas legível sai com código 0 e
{"count":0,"findings":[]} — ou seja, "sem achados" para um arquivo que nem foi lido. Por isso
o adaptador roda `info` antes e só aceita "sem indícios" se o arquivo tiver ao menos uma página
legível, não estiver cifrado e todos os achados estiverem dentro do total de páginas.

Regras de segurança aplicadas aqui:
  - argumentos estruturados (lista, sem shell), diretório temporário exclusivo por tarefa,
    ambiente mínimo (sem segredos), limites de tempo, memória, CPU e tamanho de arquivo
    (Linux), limite de saída e remoção garantida dos temporários, inclusive após falha;
  - a saída é validada contra o contrato; qualquer desvio torna o resultado "inconclusiva";
  - o campo covered_text, o caminho do arquivo e a saída bruta nunca saem deste módulo.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .. import carimbos

TIPOS = {
    "covered-text": "Texto ainda extraível sob retângulo opaco",
    "unapplied-mark": "Marcação de remoção (Redact) ainda não aplicada",
    "hidden-under-white": "Texto ainda extraível sob retângulo branco",
}
LIMITE_SAIDA = 16 * 1024 * 1024  # stdout e stderr somados, conferido enquanto se lê
BLOCO_SAIDA = 64 * 1024
LIMITE_ACHADOS = 10_000


@dataclass
class Achado:
    pagina: int
    tipo: str
    descricao: str
    retangulo: list[float]
    texto_extraivel: bool


@dataclass
class ResultadoAuditoria:
    estado: str  # sem_indicios | indicios | inconclusiva
    achados: list[Achado] = field(default_factory=list)
    motivo: str | None = None
    codigo: str | None = None
    duracao_ms: int = 0
    ferramenta: str = "pdfcraft-cli"

    def como_dict(self) -> dict:
        d = asdict(self)
        d["achados"] = [asdict(a) for a in self.achados]
        return d


class FalhaExecucao(Exception):
    def __init__(self, codigo: str, mensagem: str, passo: int | None = None) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem
        self.passo = passo  # passo do roteiro (1 = doc_open) em que o componente falhou, quando ele diz


@dataclass
class DocumentoNumerado:
    dados: bytes
    primeiro: int
    ultimo: int
    paginas: int


MAX_ARQUIVO_MB = 2048  # o programa nem abre um arquivo maior (plataforma/ajustar-pdfcraft.sh)
MAX_BATES = 50
MAX_FAIXAS = 300
MAX_CAMPOS_DETECTADOS = 500
IDIOMAS_OCR = frozenset({"pt", "pt+en", "en", "es"})
MAX_PALAVRAS_OCR = 65_536  # o teto do ocr_review_apply
MAX_PAGINAS_LEITURA = 10_000
MAX_TEXTO_PALAVRA = 500
PULADA_JA_TEM_TEXTO = "já tem texto"
PULADA_SEM_IDIOMA = "idioma não instalado"
_PULADA_OUTRA = "não pôde ser lida"


def _pulada(motivo: str) -> str:
    """Motivo fixo para a página pulada: o do componente pode trazer caminhos e mensagens do motor."""
    if motivo == "the page already contains text":
        return PULADA_JA_TEM_TEXTO
    if "Failed loading language" in motivo or "couldn't load any languages" in motivo:
        return PULADA_SEM_IDIOMA
    return _PULADA_OUTRA
_POSICOES = frozenset(f"{a}_{b}" for a in ("header", "footer") for b in ("left", "center", "right"))
FONTES = ("Helvetica", "Times", "Courier")


def conferir_cabecalho(p: dict) -> dict:
    """Só o que está aqui chega ao componente. ValueError em qualquer desvio."""
    textos, passos, tamanho = p["textos"], p["passos"], p["tamanho"]
    bom = (isinstance(textos, dict) and textos and set(textos) <= _POSICOES and all(isinstance(t, str) and 0 < len(t) <= 1000 for t in textos.values())
           and p["fonte"] in FONTES and type(tamanho) in (int, float) and 1 <= tamanho <= 100 and isinstance(p["cor"], str) and re.fullmatch(r"#[0-9a-fA-F]{6}", p["cor"])
           and type(p["encolher"]) is bool and type(p["substituir"]) is bool and isinstance(passos, list) and 1 <= len(passos) <= MAX_FAIXAS)
    if not bom:
        raise ValueError("pedido inválido")
    total = 0
    for passo in passos:
        faixas, numero = passo["paginas"], passo["numero"]
        if type(numero) is not int or not 1 <= numero <= 10 ** 9 or not isinstance(faixas, list) or not 1 <= len(faixas) <= MAX_FAIXAS:
            raise ValueError("passo inválido")
        for f in faixas:
            if not isinstance(f, list) or len(f) != 2 or any(type(x) is not int for x in f) or not 1 <= f[0] <= f[1] <= 100_000:
                raise ValueError("páginas inválidas")
            total += f[1] - f[0] + 1
    if total > 100_000:
        raise ValueError("páginas demais")
    return {k: p[k] for k in ("textos", "passos", "fonte", "tamanho", "cor", "encolher", "substituir")}


def _limites_linux(memoria_mb: int, cpu_s: int, arquivo_mb: int = 64, abertos: int = 64):
    def aplicar() -> None:  # executa no processo filho, antes do exec
        import resource

        os.setsid()
        resource.setrlimit(resource.RLIMIT_AS, (memoria_mb * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
        resource.setrlimit(resource.RLIMIT_FSIZE, (arquivo_mb * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_NOFILE, (abertos, abertos))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    return aplicar


MB = 1024 * 1024


def tamanho_de(dados: bytes | Path) -> int:
    return dados.stat().st_size if isinstance(dados, Path) else len(dados)


def prazo_para(segundos: float, tamanho: int) -> float:
    """Os prazos valem até 100 MB; daí em diante crescem com o arquivo."""
    return segundos * max(1.0, tamanho / (100 * MB))


class PdfCraft:
    """As operações recebem o PDF em bytes, ou o caminho dele: aí o resultado também é um arquivo, ao lado do recebido, e nada passa pela
    memória deste processo (é como o serviço verificador usa)."""

    def __init__(self, executavel: str, dir_temp: Path, timeout_s: int = 60, memoria_mb: int = 1024, *, tesseract: str = "",
                 tessdata: str = "", timeout_ocr_s: int = 600) -> None:
        self.executavel = executavel
        self.dir_temp = dir_temp
        self.timeout_s = timeout_s
        self.memoria_mb = memoria_mb
        self.tesseract = tesseract  # vazio: o PdfCraft procura no PATH mínimo
        self.tessdata = tessdata
        self.timeout_ocr_s = timeout_ocr_s
        self.dir_temp.mkdir(parents=True, exist_ok=True)
        self._versao: str | None = None

    def memoria_para(self, tamanho: int) -> int:
        """O limite do processo, em MB. O de sempre serve até uns 150 MB; daí em diante cresce com o arquivo (gravar 91 MB pediu 468 MB)."""
        return max(self.memoria_mb, int(200 + 5.5 * tamanho / MB))

    # ------------------------------------------------------------------ execução isolada
    def _ambiente(self, tarefa: Path | None = None) -> dict[str, str]:
        env = {"LANG": "C.UTF-8", "PATH": os.defpath}
        if sys.platform == "win32":
            for k in ("SystemRoot", "SYSTEMROOT", "WINDIR"):
                if k in os.environ:
                    env[k] = os.environ[k]
        if self.tesseract:
            env["PDFCRAFT_TESSERACT"] = self.tesseract
        if self.tessdata or os.environ.get("TESSDATA_PREFIX"):
            env["TESSDATA_PREFIX"] = self.tessdata or os.environ["TESSDATA_PREFIX"]
        if tarefa is not None:  # temporários do componente (e do Tesseract) dentro da pasta da tarefa, removida no fim
            env.update(TMPDIR=str(tarefa), TMP=str(tarefa), TEMP=str(tarefa))
        return env

    def _rodar(self, args: list[str], dados: bytes | Path | None, timeout_s: float | None = None) -> tuple[int, bytes, bytes]:
        return self._rodar_varios([args], dados, timeout_s)[0]

    def _rodar_varios(self, comandos: list[list[str]], dados: bytes | Path | None, timeout_s: float | None = None) -> list[tuple[int, bytes, bytes]]:
        with self._tarefa({"entrada.pdf": dados} if dados is not None else {}) as tarefa:
            return self._comandos(tarefa, comandos, timeout_s or self.timeout_s, memoria_mb=self.memoria_para(tamanho_de(dados) if dados is not None else 0))

    @contextmanager
    def _tarefa(self, arquivos: dict[str, bytes | Path]):
        """Diretório exclusivo com os arquivos de entrada, removido no fim mesmo após falha."""
        tarefa = Path(tempfile.mkdtemp(prefix="pdfcraft-", dir=self.dir_temp))
        self.ultimo_dir_tarefa = tarefa  # apenas para testes de limpeza
        try:
            os.chmod(tarefa, 0o700)
            for nome, dados in arquivos.items():
                if isinstance(dados, Path):
                    try:
                        os.link(dados, tarefa / nome)   # o mesmo arquivo, sem copiar: ele também ocupa memória no /tmp do serviço
                    except OSError:
                        shutil.copyfile(dados, tarefa / nome)
                else:
                    (tarefa / nome).write_bytes(dados)
            yield tarefa
        finally:
            self._remover(tarefa)

    def _comandos(self, tarefa: Path, comandos: list[list[str]], limite: float, *, memoria_mb: int, **limites) -> list[tuple[int, bytes, bytes]]:
        """Executa comandos em sequência no mesmo diretório; o prazo vale para o conjunto."""
        fim = time.monotonic() + limite
        resultados = []
        for args in comandos:
            restante = fim - time.monotonic()
            if restante <= 0:
                raise FalhaExecucao("tempo_excedido", f"O verificador excedeu o tempo limite de {limite:g} s.")
            kwargs: dict = {}
            if sys.platform != "win32":
                kwargs["preexec_fn"] = _limites_linux(memoria_mb, int(limite) + 5, **limites)
            else:
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.Popen(
                    [self.executavel, *args], cwd=tarefa, env=self._ambiente(tarefa),
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, **kwargs,
                )
            except FileNotFoundError as e:
                raise FalhaExecucao("componente_ausente", "O componente PdfCraft não está instalado neste servidor.") from e
            saida, erro = self._colher(proc, restante, limite)
            resultados.append((proc.returncode, saida, erro))
        return resultados

    def _colher(self, proc: subprocess.Popen, restante: float, limite: float) -> tuple[bytes, bytes]:
        """stdout e stderr do processo, lidos em blocos. Ao passar de LIMITE_SAIDA ou do prazo, o processo é encerrado."""
        fim = time.monotonic() + restante
        saidas = (bytearray(), bytearray())
        excedeu = threading.Event()
        trava = threading.Lock()

        def ler(cano, destino: bytearray) -> None:
            try:
                while bloco := cano.read(BLOCO_SAIDA):
                    with trava:
                        if len(saidas[0]) + len(saidas[1]) + len(bloco) > LIMITE_SAIDA:
                            excedeu.set()
                            break
                        destino.extend(bloco)
            except (OSError, ValueError):
                pass
            if excedeu.is_set():
                self._matar(proc)

        canos = (proc.stdout, proc.stderr)
        leitores = [threading.Thread(target=ler, args=par, daemon=True) for par in zip(canos, saidas)]
        for t in leitores:
            t.start()
        for t in leitores:
            t.join(max(0.0, fim - time.monotonic()))
        terminou = not any(t.is_alive() for t in leitores)
        if terminou:
            try:
                proc.wait(timeout=max(0.0, fim - time.monotonic()))
            except subprocess.TimeoutExpired:
                terminou = False
        if not terminou or excedeu.is_set():
            self._matar(proc)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        for t, cano in zip(leitores, canos):
            t.join(10)
            if not t.is_alive():  # um neto do processo pode segurar o cano: fechar sob a leitura não é seguro
                cano.close()
        if excedeu.is_set():
            raise FalhaExecucao("saida_excessiva", "A saída do verificador excedeu o limite permitido.")
        if not terminou:
            raise FalhaExecucao("tempo_excedido", f"O verificador excedeu o tempo limite de {limite:g} s.")
        return bytes(saidas[0]), bytes(saidas[1])

    @staticmethod
    def _matar(proc: subprocess.Popen) -> None:
        try:
            if sys.platform != "win32":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except Exception:
            pass

    @staticmethod
    def _remover(caminho: Path) -> None:
        for tentativa in range(5):
            try:
                shutil.rmtree(caminho)
                return
            except FileNotFoundError:
                return
            except OSError:
                time.sleep(0.2 * (tentativa + 1))  # Windows: arquivo ainda aberto pelo filho encerrado
        shutil.rmtree(caminho, ignore_errors=True)

    # ------------------------------------------------------------------ operações
    def versao(self) -> str:
        if self._versao is None:
            try:
                cod, saida, _ = self._rodar(["--version"], None, timeout_s=15)
                self._versao = saida.decode("utf-8", "replace").strip().splitlines()[0] if cod == 0 and saida else "pdfcraft-cli (versão desconhecida)"
            except FalhaExecucao:
                self._versao = "pdfcraft-cli (indisponível)"
        return self._versao

    @staticmethod
    def _resultado(novo: Path, recebido: bytes | Path, nome: str) -> bytes | Path:
        """O PDF que o componente gravou: em bytes, ou tirado da pasta da tarefa para ficar ao lado do que foi recebido."""
        if not isinstance(recebido, Path):
            return novo.read_bytes()
        destino = recebido.with_name(nome)
        os.replace(novo, destino)
        return destino

    def auditar_tarjas(self, dados: bytes | Path) -> ResultadoAuditoria:
        inicio = time.monotonic()
        ferramenta = self.versao()
        try:
            (cod_info, saida_info, _), (cod, saida, _erro) = self._rodar_varios(
                [["info", "entrada.pdf"], ["audit", "entrada.pdf"]], dados)
        except FalhaExecucao as f:
            return ResultadoAuditoria("inconclusiva", motivo="Verificação inconclusiva: " + f.mensagem, codigo=f.codigo,
                                      duracao_ms=int((time.monotonic() - inicio) * 1000), ferramenta=ferramenta)
        r = interpretar_auditoria(cod, saida, interpretar_info(cod_info, saida_info))
        r.duracao_ms = int((time.monotonic() - inicio) * 1000)
        r.ferramenta = ferramenta
        return r

    def texto_por_pagina(self, dados: bytes) -> list[str]:
        cod, saida, _ = self._rodar(["text", "entrada.pdf"], dados)
        if cod != 0:
            raise FalhaExecucao("extracao_falhou", "Não foi possível extrair o texto do PDF.")
        paginas = saida.decode("utf-8", "replace").split("\f")
        if paginas and paginas[-1].strip() == "":
            paginas = paginas[:-1]
        return paginas


    def numerar_bates(self, documentos: list[bytes] | list[Path], *, prefixo: str, sufixo: str, digitos: int, inicio: int) -> list[DocumentoNumerado]:
        """Numeração Bates que continua de um documento para o outro, na ordem recebida. Ou todos saem, ou nenhum."""
        if not 1 <= len(documentos) <= MAX_BATES:
            raise FalhaExecucao("pedido_invalido", f"A numeração aceita de 1 a {MAX_BATES} documentos.")
        arquivos = [{"input": f"e{i}.pdf", "output": f"s{i}.pdf"} for i in range(len(documentos))]
        args = ["run", "doc_bates_multi", "--root", ".", "files=" + json.dumps(arquivos), "prefix=" + json.dumps(prefixo, ensure_ascii=False),
                "suffix=" + json.dumps(sufixo, ensure_ascii=False), f"digits={int(digitos)}", f"start_number={int(inicio)}"]
        tamanhos = [tamanho_de(d) for d in documentos]
        with self._tarefa({a["input"]: d for a, d in zip(arquivos, documentos)}) as tarefa:
            ((codigo, saida, erro),) = self._comandos(tarefa, [args], prazo_para(self.timeout_s * 4, sum(tamanhos)), abertos=256,
                                                      memoria_mb=self.memoria_para(sum(tamanhos)), arquivo_mb=max(64, max(tamanhos) // MB * 2 + 16))
            intervalos = interpretar_bates(codigo, saida, erro, len(documentos), inicio)
            numerados = []
            for i, (a, (primeiro, ultimo, paginas)) in enumerate(zip(arquivos, intervalos)):
                caminho = tarefa / a["output"]
                if caminho.is_symlink() or not caminho.is_file():
                    raise FalhaExecucao("falha_tecnica", "A numeração não produziu todos os arquivos.")
                numerados.append(DocumentoNumerado(self._resultado(caminho, documentos[i], f"numerado-{i}.pdf"), primeiro, ultimo, paginas))
            return numerados


    def _roteiro(self, dados: bytes | Path, passos: list[dict], salvar: bool, limite: float | None = None,
                 extras: dict[str, bytes] | None = None) -> tuple[list[dict], bytes | Path]:
        """Abre o PDF, roda os passos e, se pedido, salva. Devolve os resultados dos passos e o PDF novo. `extras` são
        arquivos feitos pela plataforma (os carimbos), postos na pasta da tarefa."""
        roteiro = [{"tool": "doc_open", "args": {"path": "entrada.pdf"}}, *({"tool": p["tool"], "args": {"doc": 1, **p["args"]}} for p in passos)]
        tamanho = tamanho_de(dados)
        if salvar:
            roteiro.append({"tool": "doc_save", "args": {"doc": 1, "path": "saida.pdf"}})
        with self._tarefa({**(extras or {}), "entrada.pdf": dados, "passos.json": json.dumps(roteiro, ensure_ascii=False).encode("utf-8")}) as tarefa:
            ((codigo, saida, erro),) = self._comandos(tarefa, [["run", "--script", "passos.json", "--root", ".", "--report"]],
                                                      prazo_para(limite or self.timeout_s * 2, tamanho), memoria_mb=self.memoria_para(tamanho),
                                                      arquivo_mb=max(64, tamanho // MB * 2 + 16))
            resultados = interpretar_roteiro(codigo, saida, erro, len(roteiro))
            novo = tarefa / "saida.pdf"
            if salvar and (novo.is_symlink() or not novo.is_file()):
                raise FalhaExecucao("falha_tecnica", "O componente não produziu o arquivo.")
            return resultados[1:len(passos) + 1], self._resultado(novo, dados, f"{tarefa.name}.pdf") if salvar else b""

    def executar_javascript(self, dados: bytes, sem_abertura: bytes | None, **pedido) -> tuple[bytes, dict]:
        """Roda o código do próprio PDF (PDF-37, ADR 71): os scripts de abertura, o cálculo dos campos e, se pedido, um botão.
        O componente roda os de abertura sozinho e calado; por isso `sem_abertura`, a cópia sem eles, é usada antes, sem
        salvar, para recolher as mensagens. Ver conferir_javascript e interpretar_javascript."""
        p = conferir_javascript(pedido)
        abertura = _saida_js()
        if sem_abertura and p["abertura"]:
            try:
                abertura = interpretar_javascript(self._roteiro(sem_abertura, [{"tool": "js_run", "args": {"script": s}} for s in p["abertura"]], False)[0])
            except FalhaExecucao:
                abertura["erros"].append("Um script de abertura foi interrompido (limite de tempo ou de memória) e as mensagens dele não puderam ser recolhidas.")
        passos = [{"tool": "js_run", "args": {"script": "this.calculateNow();"}}]
        if p["botao"]:
            passos.append({"tool": "js_event", "args": {"field": p["botao"], "event": "mouse_up"}})
        r, novo = self._roteiro(dados, passos, True, self.timeout_s * 2)
        return novo, validar_feito_javascript({"abertura": abertura, "acao": interpretar_javascript(r)})

    def cabecalho_rodape(self, dados: bytes, **pedido) -> bytes:
        """Ver conferir_cabecalho para o formato do pedido."""
        try:
            p = conferir_cabecalho(pedido)
        except (ValueError, KeyError, TypeError):
            raise FalhaExecucao("pedido_invalido", "O pedido de cabeçalho e rodapé é inválido.") from None
        comuns = {**p["textos"], "font": p["fonte"], "font_size": p["tamanho"], "color": p["cor"], "shrink": p["encolher"], "replace": p["substituir"]}
        passos = [{"tool": "doc_header_footer", "args": {**comuns, "pages": [n for a, b in x["paginas"] for n in range(a, b + 1)], "start_number": x["numero"]}}
                  for x in p["passos"]]
        return self._roteiro(dados, passos, True)[1]

    def detectar_campos(self, dados: bytes) -> list[dict]:
        """Lacunas de um formulário impresso. Nada é criado: só a proposta, em pontos e sem a rotação da página."""
        return interpretar_campos(self._roteiro(dados, [{"tool": "form_detect_fields", "args": {"add": False}}], False)[0])

    def ler_linhas(self, dados: bytes, paginas: list[int]) -> list[dict]:
        """Linhas de texto e espaços de marcar "( )" das páginas pedidas, com a posição (IA-02). Ver validar_linhas."""
        paginas = paginas_paragrafos(paginas)
        passos = [{"tool": "text_lines", "args": {"page": n}} for n in paginas] + [{"tool": "text_find", "args": {"query": q}} for q in MARCAS_DE_FORMULARIO]
        r, _ = self._roteiro(dados, passos, False, self.timeout_s * 4)
        return interpretar_linhas(r[:len(paginas)], r[len(paginas):], paginas)

    @staticmethod
    def _args_ocr(idioma: str, paginas: list[int] | None) -> dict:
        if idioma not in IDIOMAS_OCR:
            raise FalhaExecucao("pedido_invalido", "Idioma de OCR não aceito.")
        args = {"engine": "tesseract", "language": idioma, "skip_text_pages": True}
        if paginas:
            args["pages"] = [int(n) for n in paginas]
        return args

    def ler_ocr(self, dados: bytes, idioma: str, paginas: list[int] | None) -> dict:
        """Palavras reconhecidas, com caixa e confiança, das páginas sem texto. Não altera o documento."""
        (bruto,), _ = self._roteiro(dados, [{"tool": "ocr_words", "args": self._args_ocr(idioma, paginas)}], False, self.timeout_ocr_s)
        return interpretar_ocr(bruto)

    def aplicar_revisao_ocr(self, dados: bytes, idioma: str, paginas: list[int] | None, correcoes: list[dict]) -> tuple[bytes, dict]:
        """Relê as páginas (mesmos parâmetros), aplica as correções sobre a releitura e grava a camada de texto invisível.
        Devolve o PDF e a releitura, que quem chama compara com a leitura revisada antes de aceitar o resultado."""
        passos = [{"tool": "ocr_words", "args": {**self._args_ocr(idioma, paginas), "retain_review": True}},
                  {"tool": "ocr_review_apply", "args": {"review": 1, "output_mode": "searchable",
                                                        "corrections": [{"page": c["pagina"], "word": c["palavra"], "text": c["texto"]}
                                                                        for c in correcoes]}}]
        (bruto, aplicada), novo = self._roteiro(dados, passos, True, self.timeout_ocr_s)
        if bruto.get("review") != 1 or aplicada.get("review") != 1:
            raise FalhaExecucao("falha_tecnica", "A revisão de OCR não seguiu o formato esperado.")
        return novo, interpretar_ocr(bruto)

    def informacao_oculta(self, dados: bytes) -> dict:
        """Categorias de informação oculta (contagens) e revisões salvas no arquivo. Não altera o PDF."""
        (oculto, revisoes), _ = self._roteiro(dados, [{"tool": "doc_hidden_info", "args": {}}, {"tool": "doc_revisions", "args": {}}], False)
        return interpretar_oculto(oculto, revisoes, tamanho_de(dados))

    def remover_oculto(self, dados: bytes, categorias: list[str]) -> bytes:
        """Remove as categorias pedidas; o arquivo é regravado inteiro, sem as revisões anteriores."""
        if not categorias or set(categorias) - set(CATEGORIAS_OCULTAS):
            raise FalhaExecucao("parametro_invalido", "Categorias de informação oculta inválidas.")
        return self._roteiro(dados, [{"tool": "doc_remove_hidden", "args": {"categories": list(categorias)}}], True)[1]

    def verificar_acessibilidade(self, dados: bytes) -> dict:
        (bruto,), _ = self._roteiro(dados, [{"tool": "accessibility_check", "args": {}}], False)
        return interpretar_acessibilidade(bruto)

    def corrigir_acessibilidade(self, dados: bytes, *, titulo: str, idioma: str, ordem_tabulacao: bool, marcar_texto: bool) -> tuple[bytes, dict]:
        """Correções automáticas do verificador. A marcação automática roda antes, à parte: quando o PDF não é só texto, o
        componente a recusa e as demais correções seguem sobre o original."""
        conferir_correcao_acessibilidade(titulo, idioma)
        feito = {"marcacao": "nao_pedida", "marcados": 0, "regras": {}}
        if marcar_texto:
            try:
                (r,), marcado = self._roteiro(dados, [{"tool": "accessibility_autotag_apply", "args": {}}], True)
                dados, feito["marcacao"], feito["marcados"] = marcado, "aplicada", int(r.get("count") or 0)
            except FalhaExecucao as f:
                if f.codigo in ("arquivo_cifrado", "arquivo_ilegivel", "componente_ausente", "tempo_excedido"):
                    raise
                feito["marcacao"] = "recusada"
        passos = [{"tool": "accessibility_fix", "args": {"rule": "title", "value": titulo}},
                  {"tool": "accessibility_fix", "args": {"rule": "primary-language", "value": idioma}}]
        if ordem_tabulacao:
            passos.append({"tool": "accessibility_fix", "args": {"rule": "tab-order"}})
        resultados, novo = self._roteiro(dados, passos, True)
        for r in resultados:
            if r.get("rule") in ("title", "primary-language", "tab-order") and r.get("status") in STATUS_ACESSIBILIDADE:
                feito["regras"][r["rule"]] = r["status"]
        return novo, feito

    def substituir_texto(self, dados: bytes, **pedido) -> tuple[bytes, dict]:
        """Procura e substitui o texto dos parágrafos (PDF-32). Ver conferir_substituicao para o pedido."""
        p = conferir_substituicao(pedido)
        args = {"find": p["procurar"], "replace": p["substituir"], "case_sensitive": p["maiusculas"], "whole_words": p["palavras"], "all": True}
        if p["paginas"]:
            args["pages"] = p["paginas"]
        (r,), novo = self._roteiro(dados, [{"tool": "text_replace", "args": args}], True)
        return novo, interpretar_substituicao(r)

    def anotar(self, dados: bytes, **pedido) -> tuple[bytes, dict]:
        """Anotações por cima da página (PDF-32). Ver conferir_anotacao para o pedido. As marcas de texto procuram o trecho
        antes (text_find) para só anotar as páginas que o têm; a busca não diferencia maiúsculas."""
        p = conferir_anotacao(pedido)
        comuns = {"type": TIPOS_ANOTACAO[p["tipo"]], "color": p["cor"]}
        if p["tipo"] == "caixa_texto":  # a cor escolhida é o fundo; letras e borda em preto, para ler bem
            comuns.update(color="#000000", fill=p["cor"])
        if p["autor"]:
            comuns["author"] = p["autor"]
        if p["texto"]:
            comuns["contents"] = p["texto"]
        if p["tipo"] in MARCAS_DE_TEXTO:
            (achados,), _ = self._roteiro(dados, [{"tool": "text_find", "args": {"query": p["procurar"], "limit": MAX_OCORRENCIAS}}], False)
            por_pagina = interpretar_busca(achados, p["paginas"])
            if not por_pagina:
                raise FalhaExecucao("texto_nao_encontrado", "O trecho não foi encontrado nas páginas escolhidas.")
            passos = [{"tool": "comment_add", "args": {**comuns, "page": pg, "find": p["procurar"], "all": True}} for pg in sorted(por_pagina)]
            feito = {"paginas": {str(k): v for k, v in sorted(por_pagina.items())}, "ocorrencias": sum(por_pagina.values()),
                     "busca_completa": bool(achados.get("complete"))}
        else:
            passos = []
            for a in p["areas"]:
                x0, y0, x1, y1 = a["retangulo"]
                geo = {"at": [x0, y0]} if p["tipo"] == "nota" else {"rect": [x0, y0, x1, y1]}
                passos.append({"tool": "comment_add", "args": {**comuns, "page": a["pagina"], **geo}})
            feito = {"paginas": {}, "ocorrencias": len(passos), "busca_completa": True}
            for a in p["areas"]:
                feito["paginas"][str(a["pagina"])] = feito["paginas"].get(str(a["pagina"]), 0) + 1
        resultados, novo = self._roteiro(dados, passos, True, self.timeout_s * 4)
        feito["anotacoes"] = len(resultados)
        return novo, feito

    def desenhar(self, dados: bytes, **pedido) -> tuple[bytes, dict]:
        """Tinta, marca-texto livre, linha, seta, polígono, nuvem, elipse e carimbos (PDF-32). Ver conferir_desenhos."""
        p = conferir_desenhos(pedido)
        passos, extras, paginas = [], {}, {}
        for d in p["desenhos"]:
            args: dict = {"page": d["pagina"]}
            if p["autor"]:
                args["author"] = p["autor"]
            if d["tipo"] == "carimbo":
                arquivo = f"carimbo-{len(extras) + 1}.pdf"
                extras[arquivo] = carimbos.desenhar(d["modelo"], d["linha"])
                passos.append({"tool": "stamp_custom", "args": {**args, "rect": d["retangulo"], "path": arquivo, "name": carimbos.MODELOS[d["modelo"]].nome}})
            else:
                args.update(type=FORMAS_DESENHO[d["tipo"]], color=d["cor"], width=d["espessura"], opacity=d["opacidade"])
                if d["comentario"]:
                    args["contents"] = d["comentario"]
                if "tracos" in d:
                    args["strokes"] = d["tracos"]
                elif d["tipo"] == "elipse":
                    args["rect"] = [*d["pontos"][0], *d["pontos"][1]]
                elif d["tipo"] in ("linha", "seta"):
                    args["from"], args["to"] = d["pontos"]
                else:
                    args["points"] = d["pontos"]
                passos.append({"tool": "comment_add", "args": args})
            paginas[str(d["pagina"])] = paginas.get(str(d["pagina"]), 0) + 1
        resultados, novo = self._roteiro(dados, passos, True, self.timeout_s * 4, extras)
        return novo, {"paginas": paginas, "anotacoes": len(resultados)}

    def ler_paragrafos(self, dados: bytes, paginas: list[int]) -> dict:
        """Os parágrafos das páginas pedidas (text_paragraphs), sem alterar o PDF (PDF-32). Ver interpretar_paragrafos."""
        paginas = paginas_paragrafos(paginas)
        resultados, _ = self._roteiro(dados, [{"tool": "text_paragraphs", "args": {"page": n}} for n in paginas], False)
        return {"paginas": [{"pagina": n, "paragrafos": interpretar_paragrafos(r, n)} for n, r in zip(paginas, resultados)]}

    def editar_paragrafos(self, dados: bytes, edicoes: list[dict]) -> tuple[bytes, dict]:
        """Edita os parágrafos (text_edit) num só processo que lê cada página editada antes e depois (text_paragraphs).
        Devolve o PDF e {"paginas": [{"pagina", "antes", "depois"}], "fontes"}: a plataforma confere se o “antes” é a leitura
        que a pessoa viu e usa o “depois” na conferência. Ver conferir_edicoes_componente para o pedido."""
        # Sem uma listagem antes, apagar um parágrafo renumera os seguintes na mesma sessão; depois de text_paragraphs os
        # números ficam presos àquela listagem (sondado no PdfCraft 0.23.1). Em cada página, do último para o primeiro,
        # os números continuam os da leitura nos dois casos.
        edicoes = sorted(conferir_edicoes_componente(edicoes), key=lambda e: (e["pagina"], -e["paragrafo"]))
        paginas = sorted({e["pagina"] for e in edicoes})
        ler = [{"tool": "text_paragraphs", "args": {"page": n}} for n in paginas]
        editar = [{"tool": "text_edit", "args": {"page": e["pagina"], "paragraph": e["paragrafo"],
                                                  **{_ARGS_EDICAO[k]: v for k, v in e.items() if k in _ARGS_EDICAO}}} for e in edicoes]
        try:
            resultados, novo = self._roteiro(dados, ler + editar + ler, True, self.timeout_s * 4)
        except FalhaExecucao as f:
            i = (f.passo or 0) - 2 - len(ler)  # o passo 1 é o doc_open
            if 0 <= i < len(editar):
                e = edicoes[i]
                raise FalhaExecucao(f.codigo, f"No parágrafo {e['paragrafo']} da página {e['pagina']}: {f.mensagem}", f.passo) from None
            raise
        n, m = len(ler), len(editar)
        fontes = {r["paragraph"]["font"] for r in resultados[n:n + m] if isinstance(r.get("paragraph"), dict) and isinstance(r["paragraph"].get("font"), str)}
        feito = {"paginas": [{"pagina": pg, "antes": interpretar_paragrafos(resultados[i], pg),
                              "depois": interpretar_paragrafos(resultados[n + m + i], pg)} for i, pg in enumerate(paginas)],
                 "fontes": sorted(fontes)}
        return novo, validar_feito_paragrafos(feito)


# ---- editor livre de parágrafos (PDF-32)
MAX_PAGINAS_PARAGRAFOS = 50  # páginas lidas por edição: a tela mostra uma por vez e a leitura vai inteira para o relatório
MAX_PARAGRAFOS_PAGINA = 5000
MAX_TEXTO_PARAGRAFO = 100_000  # texto de um parágrafo lido (uma página densa tem poucos milhares de caracteres)
MAX_EDICOES_PARAGRAFOS = 200
MAX_TEXTO_EDICAO = 5000
MAX_TEXTO_EDICOES = 100_000
FONTES_PARAGRAFO = ("helvetica", "times", "courier")
ALINHAMENTOS_PARAGRAFO = ("left", "center", "right", "justify")
_ARGS_EDICAO = {"texto": "text", "fonte": "font", "negrito": "bold", "italico": "italic", "sublinhado": "underline", "tamanho": "size",
                "cor": "color", "alinhamento": "align", "dx": "dx", "dy": "dy", "largura": "width"}
_FALHA_PARAGRAFOS = "A leitura dos parágrafos não segue o formato esperado."


def paginas_paragrafos(v) -> list[int]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_PAGINAS_PARAGRAFOS or len(set(v)) != len(v) \
            or any(type(n) is not int or not 1 <= n <= 100_000 for n in v):
        raise ValueError("páginas inválidas")
    return sorted(v)


def conferir_edicoes_componente(v) -> list[dict]:
    """O pedido de edição que chega ao componente: {pagina, paragrafo} e só o que muda, com fonte, alinhamento e cor já
    nos nomes do PdfCraft e dx, dy na orientação da página sem rotação (dy para cima). ValueError em qualquer desvio."""
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_EDICOES_PARAGRAFOS:
        raise ValueError("edições inválidas")
    vistos: set[tuple[int, int]] = set()
    total, saida = 0, []
    for e in v:
        if not isinstance(e, dict) or not {"pagina", "paragrafo"} <= set(e) or not set(e) <= {"pagina", "paragrafo", *_ARGS_EDICAO}:
            raise ValueError("edição fora do contrato")
        pg, n = e["pagina"], e["paragrafo"]
        if type(pg) is not int or type(n) is not int or not 1 <= pg <= 100_000 or not 1 <= n <= MAX_PARAGRAFOS_PAGINA or (pg, n) in vistos:
            raise ValueError("referência inválida")
        vistos.add((pg, n))
        x: dict = {"pagina": pg, "paragrafo": n}
        if "texto" in e:
            x["texto"] = _texto_livre(e["texto"], MAX_TEXTO_EDICAO, True)
            if "\t" in x["texto"]:
                raise ValueError("tabulação")
            total += len(x["texto"])
        if "fonte" in e:
            if e["fonte"] not in FONTES_PARAGRAFO:
                raise ValueError("fonte")
            x["fonte"] = e["fonte"]
        for k in ("negrito", "italico", "sublinhado"):
            if k in e:
                if type(e[k]) is not bool:
                    raise ValueError(k)
                x[k] = e[k]
        if "tamanho" in e:
            if not _numero(e["tamanho"], 4, 144):
                raise ValueError("tamanho")
            x["tamanho"] = float(e["tamanho"])
        if "cor" in e:
            if not isinstance(e["cor"], str) or not _COR.match(e["cor"]):
                raise ValueError("cor")
            x["cor"] = e["cor"].upper()
        if "alinhamento" in e:
            if e["alinhamento"] not in ALINHAMENTOS_PARAGRAFO:
                raise ValueError("alinhamento")
            x["alinhamento"] = e["alinhamento"]
        for k in ("dx", "dy"):
            if k in e:
                if not _numero(e[k], -5000, 5000):
                    raise ValueError(k)
                x[k] = float(e[k])
        if "largura" in e:
            if not _numero(e["largura"], 10, 5000):
                raise ValueError("largura")
            x["largura"] = float(e["largura"])
        if len(x) == 2 or (x.get("texto") == "" and len(x) > 3):
            raise ValueError("nada a mudar, ou apagar junto com outra mudança")
        saida.append(x)
    if total > MAX_TEXTO_EDICOES or len({e["pagina"] for e in saida}) > MAX_PAGINAS_PARAGRAFOS:
        raise ValueError("pedido grande demais")
    return saida


def interpretar_paragrafos(bruto: dict, pagina: int) -> list[dict]:
    """Resultado do text_paragraphs de uma página no formato da plataforma: [{numero, texto, caixa, fonte, tamanho, linhas,
    recorte}], com caixa = [x, y, largura, altura] em pontos a partir do canto superior esquerdo da página como é exibida.
    A resposta do componente é dado não confiável: qualquer desvio é falha."""
    try:
        if type(bruto["page"]) is not int or bruto["page"] != pagina or not isinstance(bruto["paragraphs"], list):
            raise ValueError
        lista = []
        for p in bruto["paragraphs"]:
            if not isinstance(p.get("text"), str):
                raise FalhaExecucao("copia_proibida", "A segurança do documento não permite copiar o texto. Remova a proteção antes de editar.")
            r = p["rect"]
            if not isinstance(r, list) or len(r) != 4 or not all(_numero(v) for v in r):
                raise ValueError
            linhas = p.get("rows")
            lista.append({"numero": p["paragraph"], "texto": p["text"], "caixa": [r[0], r[1], r[2] - r[0], r[3] - r[1]],
                          "fonte": p.get("font"), "tamanho": p.get("size"),
                          "linhas": len(linhas) if isinstance(linhas, list) and linhas else 1, "recorte": p.get("clipping", False)})
    except FalhaExecucao:
        raise
    except (KeyError, TypeError, ValueError, AttributeError):
        raise FalhaExecucao("falha_tecnica", _FALHA_PARAGRAFOS) from None
    return _validar_paragrafos(lista)


def _validar_paragrafos(lista) -> list[dict]:
    """Confere e normaliza os parágrafos de uma página no formato da plataforma (também os que voltam do serviço)."""
    erro = FalhaExecucao("falha_tecnica", _FALHA_PARAGRAFOS)
    if not isinstance(lista, list) or len(lista) > MAX_PARAGRAFOS_PAGINA:
        raise erro
    saida = []
    for i, p in enumerate(lista, 1):
        if not isinstance(p, dict) or set(p) != {"numero", "texto", "caixa", "fonte", "tamanho", "linhas", "recorte"} or p["numero"] != i \
                or type(p["numero"]) is not int:
            raise erro
        texto, caixa, fonte = p["texto"], p["caixa"], p["fonte"]
        if not isinstance(texto, str) or len(texto) > MAX_TEXTO_PARAGRAFO or not isinstance(caixa, list) or len(caixa) != 4 \
                or not all(_numero(v, -20_000, 20_000) for v in caixa) or caixa[2] < 0 or caixa[3] < 0 \
                or not isinstance(fonte, str) or len(fonte) > 200 or not _numero(p["tamanho"], 0.01, 5000) \
                or type(p["linhas"]) is not int or not 1 <= p["linhas"] <= 100_000 or type(p["recorte"]) is not bool:
            raise erro
        saida.append({"numero": i, "texto": unicodedata.normalize("NFC", texto), "caixa": [round(float(v), 2) for v in caixa],
                      "fonte": fonte, "tamanho": round(float(p["tamanho"]), 2), "linhas": p["linhas"], "recorte": p["recorte"]})
    return saida


def validar_leitura_paragrafos(d) -> dict:
    """Uma leitura {"paginas": [{"pagina", "paragrafos"}]} no formato da plataforma, conferida de novo."""
    erro = FalhaExecucao("falha_tecnica", _FALHA_PARAGRAFOS)
    if not isinstance(d, dict) or set(d) != {"paginas"} or not isinstance(d["paginas"], list) or not 1 <= len(d["paginas"]) <= MAX_PAGINAS_PARAGRAFOS:
        raise erro
    paginas, vistas = [], set()
    for p in d["paginas"]:
        if not isinstance(p, dict) or set(p) != {"pagina", "paragrafos"} or type(p["pagina"]) is not int or not 1 <= p["pagina"] <= 100_000 \
                or p["pagina"] in vistas:
            raise erro
        vistas.add(p["pagina"])
        paginas.append({"pagina": p["pagina"], "paragrafos": _validar_paragrafos(p["paragrafos"])})
    return {"paginas": sorted(paginas, key=lambda x: x["pagina"])}


def validar_feito_paragrafos(d) -> dict:
    """O que volta da edição: os parágrafos de cada página antes e depois, e as fontes que o PdfCraft usou."""
    erro = FalhaExecucao("falha_tecnica", "A resposta da edição dos parágrafos não segue o formato esperado.")
    if not isinstance(d, dict) or set(d) != {"paginas", "fontes"} or not isinstance(d["paginas"], list) \
            or not 1 <= len(d["paginas"]) <= MAX_PAGINAS_PARAGRAFOS or not isinstance(d["fontes"], list) or len(d["fontes"]) > MAX_EDICOES_PARAGRAFOS \
            or any(not isinstance(f, str) or len(f) > 200 for f in d["fontes"]):
        raise erro
    paginas, vistas = [], set()
    for p in d["paginas"]:
        if not isinstance(p, dict) or set(p) != {"pagina", "antes", "depois"} or type(p["pagina"]) is not int or not 1 <= p["pagina"] <= 100_000 \
                or p["pagina"] in vistas:
            raise erro
        vistas.add(p["pagina"])
        paginas.append({"pagina": p["pagina"], "antes": _validar_paragrafos(p["antes"]), "depois": _validar_paragrafos(p["depois"])})
    return {"paginas": sorted(paginas, key=lambda x: x["pagina"]), "fontes": sorted(set(d["fontes"]))}


# ---- anotações e substituição de texto (PDF-32)
TIPOS_ANOTACAO = {"destacar": "highlight", "sublinhar": "underline", "riscar": "strikeout", "caixa_texto": "textbox",
                  "retangulo": "rectangle", "nota": "note"}
MARCAS_DE_TEXTO = frozenset({"destacar", "sublinhar", "riscar"})
MAX_OCORRENCIAS = 5000
MAX_AREAS = 50
MAX_TEXTO_ANOTACAO = 2000
MAX_PROCURAR = 200
MAX_SUBSTITUIR = 500
MOTIVOS_IGNORADOS = {
    "spans_paragraphs": "o trecho atravessa dois parágrafos",
    "scanned_text": "é texto invisível sobre página digitalizada (OCR)",
    "missing_glyphs": "a fonte do parágrafo não tem os caracteres novos",
    "refused": "o parágrafo não pôde ser reescrito",
    "not_editable": "está fora de parágrafo editável (campo, comentário ou desenho)",
}
_COR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _texto_livre(v, maximo: int, vazio: bool) -> str:
    if not isinstance(v, str) or len(v) > maximo or (not vazio and not v.strip()) or "\x00" in v:
        raise ValueError("texto inválido")
    if any(ord(c) < 32 and c not in "\n\t" for c in v):
        raise ValueError("caractere de controle")
    return v


def _paginas_pedido(v) -> list[int]:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 100_000 or any(type(n) is not int or not 1 <= n <= 100_000 for n in v):
        raise ValueError("páginas inválidas")
    return sorted(set(v))


def conferir_substituicao(p: dict) -> dict:
    """Só o que está aqui chega ao componente. ValueError em qualquer desvio."""
    if set(p) != {"procurar", "substituir", "paginas", "maiusculas", "palavras"}:
        raise ValueError("pedido fora do contrato")
    if type(p["maiusculas"]) is not bool or type(p["palavras"]) is not bool:
        raise ValueError("opções inválidas")
    procurar = _texto_livre(p["procurar"], MAX_PROCURAR, False)
    if "\n" in procurar:
        raise ValueError("o trecho procurado é de uma linha")
    return {"procurar": procurar, "substituir": _texto_livre(p["substituir"], MAX_SUBSTITUIR, True),
            "paginas": _paginas_pedido(p["paginas"]), "maiusculas": p["maiusculas"], "palavras": p["palavras"]}


def conferir_anotacao(p: dict) -> dict:
    if set(p) != {"tipo", "procurar", "paginas", "areas", "texto", "cor", "autor"} or p["tipo"] not in TIPOS_ANOTACAO:
        raise ValueError("pedido fora do contrato")
    if not isinstance(p["cor"], str) or not _COR.match(p["cor"]):
        raise ValueError("cor inválida")
    saida = {"tipo": p["tipo"], "cor": p["cor"].upper(), "texto": _texto_livre(p["texto"], MAX_TEXTO_ANOTACAO, True),
             "autor": _texto_livre(p["autor"], 120, True).replace("\n", " "), "paginas": _paginas_pedido(p["paginas"]),
             "procurar": "", "areas": []}
    if p["tipo"] in MARCAS_DE_TEXTO:
        saida["procurar"] = _texto_livre(p["procurar"], MAX_PROCURAR, False)
        if "\n" in saida["procurar"] or p["areas"]:
            raise ValueError("marca de texto sem áreas e com trecho de uma linha")
        return saida
    areas = p["areas"]
    if not isinstance(areas, list) or not 1 <= len(areas) <= MAX_AREAS or p["procurar"]:
        raise ValueError("áreas inválidas")
    for a in areas:
        if not isinstance(a, dict) or set(a) != {"pagina", "retangulo"} or type(a["pagina"]) is not int or not 1 <= a["pagina"] <= 100_000:
            raise ValueError("área inválida")
        r = a["retangulo"]
        if (not isinstance(r, list) or len(r) != 4 or any(type(v) not in (int, float) or not 0 <= v <= 20_000 for v in r)
                or r[2] - r[0] < 1 or r[3] - r[1] < 1):
            raise ValueError("retângulo inválido")
        saida["areas"].append({"pagina": a["pagina"], "retangulo": [round(float(v), 2) for v in r]})
    if p["tipo"] == "caixa_texto" and not saida["texto"].strip():
        raise ValueError("a caixa de texto precisa de texto")
    return saida


FORMAS_DESENHO = {"tinta": "ink", "marca_texto": "freehand_highlight", "linha": "line", "seta": "arrow", "poligono": "polygon", "nuvem": "cloud",
                  "elipse": "oval"}
MAX_DESENHOS = 200
MAX_PONTOS_DESENHO = 40_000


def _ponto(p) -> list[float]:
    if not isinstance(p, list) or len(p) != 2 or any(type(v) not in (int, float) or not 0 <= v <= 20_000 for v in p):
        raise ValueError("ponto inválido")
    return p


def conferir_desenhos(p: dict) -> dict:
    """Só o que está aqui chega ao componente: formas, pontos e carimbos de uma lista fechada; nenhum caminho de arquivo."""
    if set(p) != {"desenhos", "autor"} or not isinstance(p["desenhos"], list) or not 1 <= len(p["desenhos"]) <= MAX_DESENHOS:
        raise ValueError("pedido fora do contrato")
    pontos = 0
    for d in p["desenhos"]:
        if not isinstance(d, dict) or type(d.get("pagina")) is not int or not 1 <= d["pagina"] <= 100_000:
            raise ValueError("desenho inválido")
        if d.get("tipo") == "carimbo":
            if set(d) != {"tipo", "pagina", "modelo", "linha", "retangulo"} or d["modelo"] not in carimbos.MODELOS:
                raise ValueError("carimbo inválido")
            _texto_livre(d["linha"], 200, True)
            r = d["retangulo"]
            if not isinstance(r, list) or len(r) != 4 or _ponto(r[2:])[0] - _ponto(r[:2])[0] < 1 or r[3] - r[1] < 1:
                raise ValueError("retângulo inválido")
            continue
        geometria = "tracos" if d.get("tipo") in ("tinta", "marca_texto") else "pontos"
        if d.get("tipo") not in FORMAS_DESENHO or set(d) != {"tipo", "pagina", geometria, "cor", "espessura", "opacidade", "comentario"}:
            raise ValueError("desenho fora do contrato")
        if not isinstance(d["cor"], str) or not _COR.match(d["cor"]) or type(d["espessura"]) not in (int, float) or not 0 < d["espessura"] <= 40 \
                or type(d["opacidade"]) not in (int, float) or not 0 < d["opacidade"] <= 1:
            raise ValueError("aparência inválida")
        _texto_livre(d["comentario"], MAX_TEXTO_ANOTACAO, True)
        grupos = d[geometria] if geometria == "tracos" else [d[geometria]]
        if not isinstance(grupos, list) or not grupos or any(not isinstance(g, list) or not g for g in grupos):
            raise ValueError("geometria inválida")
        if geometria == "pontos" and (len(grupos[0]) < 2 or (d["tipo"] in ("linha", "seta", "elipse") and len(grupos[0]) != 2)):
            raise ValueError("geometria inválida")
        pontos += sum(len([_ponto(x) for x in g]) for g in grupos)
    if pontos > MAX_PONTOS_DESENHO:
        raise ValueError("pontos demais")
    return {"desenhos": p["desenhos"], "autor": _texto_livre(p["autor"], 120, True).replace("\n", " ")}


def interpretar_busca(achados: dict, paginas: list[int]) -> dict[int, int]:
    """Ocorrências por página (só as páginas pedidas, se houver). O texto achado não sai daqui."""
    try:
        contagem: dict[int, int] = {}
        for m in achados["matches"]:
            pg = int(m["page"])
            if pg >= 1 and (not paginas or pg in paginas):
                contagem[pg] = contagem.get(pg, 0) + 1
        return contagem
    except (KeyError, TypeError, ValueError):
        raise FalhaExecucao("falha_tecnica", "A resposta da busca não segue o formato esperado.") from None


def interpretar_substituicao(r: dict) -> dict:
    try:
        ignorados = {k: int(v) for k, v in (r.get("skipped_by") or {}).items() if k in MOTIVOS_IGNORADOS and int(v) > 0}
        return {"substituidos": int(r["replaced"]), "alterado": bool(r["changed"]), "paginas": [int(x) for x in r["pages"]],
                "ignorados": ignorados}
    except (KeyError, TypeError, ValueError):
        raise FalhaExecucao("falha_tecnica", "A resposta da substituição não segue o formato esperado.") from None


CATEGORIAS_OCULTAS = ("metadata", "attachments", "comments", "form-fields", "hidden-text", "hidden-layers", "bookmarks",
                      "links-actions-scripts", "private-data")
STATUS_ACESSIBILIDADE = ("passed", "failed", "manual", "skipped")
MAX_ACHADOS_REGRA = 200
_IDIOMA = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")


def conferir_correcao_acessibilidade(titulo, idioma) -> None:
    if not isinstance(titulo, str) or not titulo.strip() or len(titulo) > 500 or any(ord(c) < 32 for c in titulo):
        raise FalhaExecucao("parametro_invalido", "Informe um título de até 500 caracteres.")
    if not isinstance(idioma, str) or len(idioma) > 35 or not _IDIOMA.match(idioma):
        raise FalhaExecucao("parametro_invalido", "Idioma inválido: use um código como pt-BR ou en-US.")


def interpretar_oculto(oculto: dict, revisoes: dict, tamanho: int) -> dict:
    """Só contagens por categoria conhecida e posições de revisão dentro do arquivo; nada do conteúdo."""
    try:
        cats = {c["category"]: int(c["count"]) for c in oculto["categories"] if c["category"] in CATEGORIAS_OCULTAS}
        revs, anterior = [], 0
        for r in revisoes["revisions"]:
            fim = int(r["end"])
            if int(r["revision"]) != len(revs) + 1 or not anterior < fim <= tamanho:
                raise ValueError("revisão fora de ordem")
            assinada = [str(x)[:200] for x in r.get("signed_by") or []][:50]
            revs.append({"revisao": len(revs) + 1, "fim": fim, "bytes": fim - anterior, "assinada_por": assinada})
            anterior = fim
        if any(v < 0 for v in cats.values()) or not revs:
            raise ValueError("contagem inválida")
    except (KeyError, TypeError, ValueError):
        raise FalhaExecucao("falha_tecnica", "A resposta do componente não segue o formato esperado.") from None
    return {"categorias": {c: cats.get(c, 0) for c in CATEGORIAS_OCULTAS}, "revisoes": revs}


def interpretar_acessibilidade(bruto: dict) -> dict:
    try:
        regras = []
        for r in bruto["results"]:
            if r["status"] not in STATUS_ACESSIBILIDADE:
                raise ValueError("estado desconhecido")
            achados = [{"pagina": f["page"] if type(f.get("page")) is int else None, "mensagem": str(f.get("message") or "")[:300]}
                       for f in r.get("findings") or []]
            regras.append({"regra": str(r["rule"])[:60], "nome": str(r["name"])[:120], "categoria": str(r["category"])[:40],
                           "estado": r["status"], "achados": achados[:MAX_ACHADOS_REGRA], "total_achados": len(achados)})
    except (KeyError, TypeError, ValueError):
        raise FalhaExecucao("falha_tecnica", "A resposta do componente não segue o formato esperado.") from None
    contagem = {e: sum(1 for r in regras if r["estado"] == e) for e in STATUS_ACESSIBILIDADE}
    return {"contagem": contagem, "regras": regras}


def validar_oculto(d, tamanho: int) -> dict:
    """Confere de novo, do lado da plataforma, o que o serviço verificador devolveu."""
    try:
        cats = d["categorias"]
        if set(cats) != set(CATEGORIAS_OCULTAS) or any(type(v) is not int or v < 0 for v in cats.values()):
            raise ValueError
        anterior = 0
        for i, r in enumerate(d["revisoes"], 1):
            if r["revisao"] != i or type(r["fim"]) is not int or not anterior < r["fim"] <= tamanho or r["bytes"] != r["fim"] - anterior \
                    or not isinstance(r["assinada_por"], list) or any(not isinstance(x, str) or len(x) > 200 for x in r["assinada_por"]):
                raise ValueError
            anterior = r["fim"]
        if not d["revisoes"]:
            raise ValueError
        return {"categorias": dict(cats), "revisoes": [dict(r) for r in d["revisoes"]]}
    except (KeyError, TypeError, ValueError, AttributeError):
        raise FalhaExecucao("falha_tecnica", "A resposta do verificador não segue o formato esperado.") from None


def validar_acessibilidade(d) -> dict:
    try:
        regras = []
        for r in d["regras"]:
            if r["estado"] not in STATUS_ACESSIBILIDADE or not all(isinstance(r[k], str) for k in ("regra", "nome", "categoria")) \
                    or type(r["total_achados"]) is not int or len(r["achados"]) > MAX_ACHADOS_REGRA:
                raise ValueError
            achados = [{"pagina": a["pagina"] if type(a["pagina"]) is int else None, "mensagem": str(a["mensagem"])[:300]} for a in r["achados"]]
            regras.append({"regra": r["regra"][:60], "nome": r["nome"][:120], "categoria": r["categoria"][:40], "estado": r["estado"],
                           "achados": achados, "total_achados": r["total_achados"]})
        return {"contagem": {e: sum(1 for r in regras if r["estado"] == e) for e in STATUS_ACESSIBILIDADE}, "regras": regras}
    except (KeyError, TypeError, ValueError, AttributeError):
        raise FalhaExecucao("falha_tecnica", "A resposta do verificador não segue o formato esperado.") from None


def validar_correcao(d) -> dict:
    try:
        if d["marcacao"] not in ("nao_pedida", "aplicada", "recusada") or type(d["marcados"]) is not int \
                or any(k not in ("title", "primary-language", "tab-order") or v not in STATUS_ACESSIBILIDADE for k, v in d["regras"].items()):
            raise ValueError
        return {"marcacao": d["marcacao"], "marcados": d["marcados"], "regras": dict(d["regras"])}
    except (KeyError, TypeError, ValueError, AttributeError):
        raise FalhaExecucao("falha_tecnica", "A resposta do verificador não segue o formato esperado.") from None


MAX_SAIDAS_JS, MAX_SAIDA_JS = 200, 2000


def _saida_js() -> dict:
    return {"avisos": [], "console": [], "pedidos": [], "erros": []}


def conferir_javascript(pedido: dict) -> dict:
    """{"abertura": [código], "botao": nome ou ""}. FalhaExecucao em qualquer desvio."""
    a, b = pedido.get("abertura"), pedido.get("botao")
    if set(pedido) != {"abertura", "botao"} or not isinstance(a, list) or len(a) > 100 or not all(isinstance(s, str) and len(s) <= 256 * 1024 for s in a) \
            or not isinstance(b, str) or len(b) > 200:
        raise FalhaExecucao("pedido_invalido", "O pedido de execução do JavaScript é inválido.")
    return {"abertura": a, "botao": b}


def interpretar_javascript(resultados: list[dict]) -> dict:
    """Junta as saídas dos passos. Tudo aqui foi escrito pelo código do PDF: é texto para mostrar, nunca para obedecer."""
    s = _saida_js()
    try:
        for r in resultados:
            s["avisos"] += [str(a["message"]) for a in r.get("alerts") or []]
            s["console"] += [str(x) for x in r.get("console") or []]
            for q in r.get("requests") or []:
                tipo, alvo = next(iter(q.items())) if isinstance(q, dict) and q else ("outro", q)
                s["pedidos"].append({"tipo": str(tipo)[:40], "alvo": alvo if isinstance(alvo, str) else json.dumps(alvo, ensure_ascii=False)})
            s["erros"] += [str(e if not isinstance(e, dict) else e.get("message", e)) for e in (*([r["error"]] if r.get("error") else []), *(r.get("errors") or []),
                                                                                               *(r.get("document_errors") or []))]
    except (KeyError, TypeError, AttributeError):
        raise FalhaExecucao("falha_tecnica", "A execução do JavaScript não seguiu o formato esperado.") from None
    for chave in ("avisos", "console", "erros"):
        s[chave] = [x[:MAX_SAIDA_JS] for x in s[chave][:MAX_SAIDAS_JS]]
    s["pedidos"] = [{"tipo": q["tipo"], "alvo": q["alvo"][:MAX_SAIDA_JS]} for q in s["pedidos"][:MAX_SAIDAS_JS]]
    return s


def validar_feito_javascript(v) -> dict:
    """Confere o relato, inclusive o que volta do serviço isolado. ValueError em qualquer desvio."""
    if not isinstance(v, dict) or set(v) != {"abertura", "acao"}:
        raise ValueError("relato fora do contrato")
    for e in v.values():
        if not isinstance(e, dict) or set(e) != set(_saida_js()) or any(not isinstance(x, list) or len(x) > MAX_SAIDAS_JS + 2 for x in e.values()) \
                or any(not isinstance(x, str) or len(x) > MAX_SAIDA_JS for k in ("avisos", "console", "erros") for x in e[k]) \
                or any(set(q) != {"tipo", "alvo"} or not isinstance(q["tipo"], str) or not isinstance(q["alvo"], str) or len(q["alvo"]) > MAX_SAIDA_JS for q in e["pedidos"]):
            raise ValueError("relato fora do contrato")
    return v


def interpretar_roteiro(codigo: int, saida: bytes, erro: bytes, passos: int) -> list[dict]:
    """Resultado de cada passo. As mensagens do componente, que podem ter caminhos, não saem daqui."""
    try:
        doc = json.loads(saida.decode("utf-8", "replace"))
        if not isinstance(doc, dict):
            raise ValueError
    except ValueError:
        doc = {}
    if codigo == 0 and doc.get("ok") is True:
        try:
            if len(doc["steps"]) == passos and all(s["status"] == "ok" and isinstance(s["result"][0], dict) for s in doc["steps"]):
                return [s["result"][0] for s in doc["steps"]]
        except (KeyError, TypeError, IndexError):
            pass
        raise FalhaExecucao("falha_tecnica", "A resposta do componente não segue o formato esperado.")
    texto = saida.decode("utf-8", "replace") + erro.decode("utf-8", "replace")
    falha = _falha_do_roteiro(texto)
    m = re.search(r"\bstep (\d+) \(", texto)
    falha.passo = int(m.group(1)) if m else None
    raise falha


def _falha_do_roteiro(texto: str) -> FalhaExecucao:
    """Traduz o erro do componente num código e numa mensagem fixa; o texto bruto (com caminhos ou trechos) não sai."""
    if "tesseract program was not found" in texto:
        return FalhaExecucao("ocr_indisponivel", "O OCR desta revisão usa o Tesseract, que não está instalado neste servidor. Fale com o administrador.")
    if "Failed loading language" in texto or "traineddata" in texto or ("language" in texto and "tesseract" in texto.lower()):
        return FalhaExecucao("idioma_indisponivel", "O idioma escolhido não está instalado no Tesseract deste servidor. Escolha outro ou fale com o administrador.")
    if "allow copying" in texto:
        return FalhaExecucao("copia_proibida", "A segurança do documento não permite copiar o texto. Remova a proteção antes de revisar ou editar o texto.")
    if "can't draw" in texto:
        return FalhaExecucao("caracteres_nao_aceitos", "O texto tem caracteres que a fonte não aceita.")
    if "no glyph" in texto or "no fallback face" in texto:
        return FalhaExecucao("caracteres_nao_aceitos", "O texto tem caracteres que nenhuma fonte disponível mostra (por exemplo, emojis). "
                                                       "Remova-os e aplique de novo.")
    if "paragraph" in texto and ("out of range" in texto or "merged" in texto):
        return FalhaExecucao("paragrafo_inexistente", "O parágrafo não existe mais nesta página. Leia o texto de novo e refaça a edição.")
    if "clipping" in texto:
        return FalhaExecucao("paragrafo_recortado", "O parágrafo é desenhado como recorte (clipping) e não pode ser editado.")
    if "password" in texto:
        return FalhaExecucao("arquivo_cifrado", "O documento está protegido por senha. Remova a senha antes.")
    if "nothing to remove" in texto:
        return FalhaExecucao("nada_a_remover", "Este PDF não tem nada das categorias escolhidas. Não há o que remover.")
    if "not a readable PDF" in texto:
        return FalhaExecucao("arquivo_ilegivel", "O documento não pôde ser lido.")
    if re.search(r"(larger than|exceeds)( the)? \d+ MiB", texto):
        return FalhaExecucao("arquivo_grande", "O arquivo é grande demais para o PdfCraft. Divida o arquivo e use uma parte.")
    return FalhaExecucao("falha_tecnica", "O PdfCraft não conseguiu concluir a operação neste documento.")


def interpretar_campos(resultados: list[dict]) -> list[dict]:
    falha = FalhaExecucao("falha_tecnica", "A resposta da detecção não segue o formato esperado.")
    try:
        brutos = resultados[-1]["fields"]
        if not isinstance(brutos, list):
            raise falha
        campos = []
        for f in brutos:
            pagina, nome, ret, casas = f["page"], f["name"], f["rect"], f.get("comb")
            tipo = {"text": "texto", "checkbox": "caixa"}.get(f["kind"])
            if type(pagina) is not int or pagina < 1 or not isinstance(nome, str) or len(ret) != 4 or not all(type(v) in (int, float) and math.isfinite(v) for v in ret) \
                    or not (casas is None or (type(casas) is int and casas > 0)):
                raise falha
            if tipo:
                campos.append({"pagina": pagina, "tipo": tipo, "nome": nome[:200], "retangulo": [float(v) for v in ret], "casas": casas})
        return campos[:MAX_CAMPOS_DETECTADOS]
    except (KeyError, TypeError, IndexError, AttributeError):
        raise falha from None


MARCAS_DE_FORMULARIO = ("( )", "(  )", "(   )", "(    )", "()", "[ ]", "[  ]", "[]")
MAX_LINHAS_PAGINA = 5000


def interpretar_linhas(linhas: list[dict], marcas: list[dict], paginas: list[int]) -> list[dict]:
    """[{pagina, linhas: [{texto, caixa}], marcas: [{texto, caixa}]}], com caixa = [x, y, largura, altura] em pontos a partir
    do canto superior esquerdo da página exibida."""
    def caixa(r) -> list[float]:
        return [r[0], r[1], r[2] - r[0], r[3] - r[1]]

    try:
        achadas: dict[int, list[dict]] = {n: [] for n in paginas}
        vistas = set()  # a busca ignora a quantidade de espaços: "( )" e "(  )" acham as mesmas marcas
        for m in marcas:
            for x in m["matches"]:
                if x["page"] in achadas and len(x["rects"]) == 1:
                    lugar = (x["page"], round(x["rects"][0][0]), round(x["rects"][0][1]))
                    if lugar not in vistas:
                        vistas.add(lugar)
                        achadas[x["page"]].append({"texto": x["text"], "caixa": caixa(x["rects"][0])})
        saida = []
        for n, r in zip(paginas, linhas, strict=True):
            if r["page"] != n:
                raise ValueError
            if any(not isinstance(x.get("text"), str) for x in r["lines"]):
                raise FalhaExecucao("copia_proibida", "A segurança do documento não permite copiar o texto. Remova a proteção antes.")
            saida.append({"pagina": n, "linhas": [{"texto": x["text"], "caixa": caixa(x["rect"])} for x in r["lines"]], "marcas": achadas[n]})
        return validar_linhas(saida, paginas)
    except FalhaExecucao:
        raise
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        raise FalhaExecucao("falha_tecnica", "A leitura das linhas não segue o formato esperado.") from None


def validar_linhas(v, paginas: list[int]) -> list[dict]:
    """Confere a leitura, inclusive a que volta do serviço isolado. ValueError em qualquer desvio."""
    if not isinstance(v, list) or [p["pagina"] for p in v] != paginas:
        raise ValueError("páginas diferentes das pedidas")
    for p in v:
        if set(p) != {"pagina", "linhas", "marcas"} or len(p["linhas"]) > MAX_LINHAS_PAGINA or len(p["marcas"]) > MAX_LINHAS_PAGINA:
            raise ValueError("leitura fora do contrato")
        for x in [*p["linhas"], *p["marcas"]]:
            if set(x) != {"texto", "caixa"} or not isinstance(x["texto"], str) or len(x["texto"]) > MAX_TEXTO_PARAGRAFO or len(x["caixa"]) != 4 \
                    or not all(_numero(n, -20_000, 20_000) for n in x["caixa"]) or x["caixa"][2] < 0 or x["caixa"][3] < 0:
                raise ValueError("leitura fora do contrato")
    return v


def interpretar_bates(codigo: int, saida: bytes, erro: bytes, total: int, inicio: int) -> list[tuple[int, int, int]]:
    """Valida a resposta de doc_bates_multi; qualquer desvio é falha. As mensagens do componente não saem daqui."""
    if codigo != 0:
        texto = erro.decode("utf-8", "replace")
        if "protected by a password" in texto:
            raise FalhaExecucao("arquivo_cifrado", "Um dos documentos está protegido por senha. Remova a senha antes de numerar.")
        if "not a readable PDF" in texto:
            raise FalhaExecucao("arquivo_ilegivel", "Um dos documentos não pôde ser lido.")
        raise FalhaExecucao("falha_tecnica", "A numeração não pôde ser feita nestes documentos.")
    falha = FalhaExecucao("falha_tecnica", "A resposta da numeração não segue o formato esperado.")
    try:
        arquivos = json.loads(saida.decode("utf-8", "replace"))["files"]
        if len(arquivos) != total:
            raise falha
        esperado, intervalos = inicio, []
        for a in arquivos:
            if a["status"] != "ok":
                if "can't draw" in str(a.get("error", "")):
                    raise FalhaExecucao("caracteres_nao_aceitos", "O prefixo ou o sufixo tem caracteres que a fonte da numeração não aceita.")
                raise FalhaExecucao("falha_tecnica", "A numeração não pôde ser feita em todos os documentos.")
            primeiro, ultimo, paginas = a["first"], a["last"], a["pages"]
            if any(type(n) is not int for n in (primeiro, ultimo, paginas)) or primeiro != esperado or paginas < 1 or ultimo != primeiro + paginas - 1:
                raise falha
            intervalos.append((primeiro, ultimo, paginas))
            esperado = ultimo + 1
        return intervalos
    except (ValueError, KeyError, TypeError):
        raise falha from None


@dataclass
class InfoDocumento:
    legivel: bool
    paginas: int = 0
    cifrado: bool = False
    reparos: int = 0


def interpretar_info(codigo_saida: int, saida: bytes) -> InfoDocumento:
    if codigo_saida != 0:
        return InfoDocumento(False)
    try:
        doc = json.loads(saida.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return InfoDocumento(False)
    if not isinstance(doc, dict):
        return InfoDocumento(False)
    paginas, cifrado, reparos = doc.get("pages"), doc.get("encrypted"), doc.get("repairs", [])
    if not isinstance(paginas, int) or isinstance(paginas, bool) or not isinstance(cifrado, bool) or not isinstance(reparos, list):
        return InfoDocumento(False)
    return InfoDocumento(paginas >= 1, paginas, cifrado, len(reparos))


def interpretar_auditoria(codigo_saida: int, saida: bytes, info: InfoDocumento | None = None) -> ResultadoAuditoria:
    """Interpreta e valida a saída de `pdfcraft-cli audit`. Falha fechada: qualquer desvio é inconclusivo.

    Sem `info` válido (arquivo legível, com páginas e sem cifra) o resultado nunca é "sem_indicios".
    """
    falha_tecnica = ResultadoAuditoria(
        "inconclusiva", codigo="falha_tecnica",
        motivo="Verificação inconclusiva: o verificador não conseguiu analisar o arquivo (falha técnica, não ausência de indícios).",
    )
    if info is not None and not info.legivel:
        return ResultadoAuditoria("inconclusiva", codigo="arquivo_ilegivel",
                                  motivo="Verificação inconclusiva: o verificador não conseguiu ler as páginas do arquivo.")
    if info is not None and info.cifrado:
        return ResultadoAuditoria("inconclusiva", codigo="arquivo_cifrado",
                                  motivo="Verificação inconclusiva: o arquivo está protegido por senha; remova a senha e verifique de novo.")
    texto = saida.decode("utf-8", "replace").strip()
    if not texto:
        return falha_tecnica
    try:
        doc = json.loads(texto.splitlines()[-1] if "\n" in texto else texto)
    except json.JSONDecodeError:
        return falha_tecnica
    formato_invalido = ResultadoAuditoria(
        "inconclusiva", codigo="formato_invalido",
        motivo="Verificação inconclusiva: a resposta do verificador não segue o formato esperado.",
    )
    if not isinstance(doc, dict) or not isinstance(doc.get("findings"), list) or not isinstance(doc.get("count"), int):
        return formato_invalido
    achados_brutos = doc["findings"]
    if doc["count"] != len(achados_brutos) or len(achados_brutos) > LIMITE_ACHADOS:
        return formato_invalido
    achados: list[Achado] = []
    for f in achados_brutos:
        if not isinstance(f, dict):
            return formato_invalido
        pagina, tipo, ret = f.get("page"), f.get("kind"), f.get("rect")
        if not isinstance(pagina, int) or isinstance(pagina, bool) or pagina < 1 or tipo not in TIPOS:
            return formato_invalido
        if info is not None and pagina > info.paginas:
            return formato_invalido
        if not (isinstance(ret, list) and len(ret) == 4 and all(isinstance(v, (int, float)) for v in ret)):
            return formato_invalido
        coberto = f.get("covered_text", "")
        if not isinstance(coberto, str):
            return formato_invalido
        achados.append(Achado(pagina, tipo, TIPOS[tipo], [round(float(v), 1) for v in ret], bool(coberto.strip())))
        # covered_text é descartado aqui: pode conter o próprio trecho sigiloso.
    if codigo_saida == 0 and not achados:
        if info is None:  # sem pré-verificação de legibilidade não se afirma ausência de indícios
            return ResultadoAuditoria("inconclusiva", codigo="sem_preverificacao",
                                      motivo="Verificação inconclusiva: não foi possível confirmar que o arquivo foi lido.")
        return ResultadoAuditoria("sem_indicios", [], motivo=None, codigo="ok")
    if codigo_saida != 0 and achados:
        return ResultadoAuditoria("indicios", achados, codigo="achados",
                                  motivo=f"{len(achados)} possível(is) falha(s) de tarja encontrada(s). Revise antes de compartilhar.")
    return formato_invalido


def _numero(v, minimo: float | None = None, maximo: float | None = None) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) \
        and (minimo is None or v >= minimo) and (maximo is None or v <= maximo)


def interpretar_ocr(bruto: dict) -> dict:
    """Resultado do ocr_words no formato da plataforma (ver validar_leitura). Motivos de página pulada viram textos
    fixos: o motivo do componente (que pode trazer caminhos ou mensagens do motor) não sai daqui."""
    try:
        paginas = []
        for p in bruto["pages"]:
            pulada = p.get("skipped")
            item = {"pagina": p["page"], "media": p.get("mean_confidence"), "ja_na_pagina": p.get("already_on_page") or 0,
                    "palavras": [{"texto": w["text"], "caixa": w["box"], "confianca": w.get("confidence"), "suspeita": w.get("suspect") is True}
                                 for w in (p.get("words") or [])]}
            if pulada:
                item["pulada"] = _pulada(str(pulada))
            paginas.append(item)
    except (KeyError, TypeError, AttributeError):
        raise FalhaExecucao("falha_tecnica", "A leitura do OCR não segue o formato esperado.") from None
    return validar_leitura({"paginas": paginas})


def validar_leitura(d) -> dict:
    """Confere e normaliza uma leitura no formato da plataforma (também a que volta do serviço verificador).
    Faixa (alta >= 90, média 70 a 89, baixa < 70) e suspeita são recalculadas da confiança; texto em NFC."""
    erro = FalhaExecucao("falha_tecnica", "A leitura do OCR não segue o formato esperado.")
    if not isinstance(d, dict) or not isinstance(d.get("paginas"), list) or len(d["paginas"]) > MAX_PAGINAS_LEITURA:
        raise erro
    paginas, vistas, total, suspeitas = [], set(), 0, 0
    for p in d["paginas"]:
        if not isinstance(p, dict) or type(p.get("pagina")) is not int or not 1 <= p["pagina"] <= 100_000 or p["pagina"] in vistas \
                or not isinstance(p.get("palavras"), list):
            raise erro
        total += len(p["palavras"])
        if total > MAX_PALAVRAS_OCR:
            raise FalhaExecucao("leitura_grande_demais", f"A leitura passou de {MAX_PALAVRAS_OCR} palavras. Revise menos páginas por vez.")
        palavras = []
        for w in p["palavras"]:
            if not isinstance(w, dict):
                raise erro
            texto, caixa, conf = w.get("texto"), w.get("caixa"), w.get("confianca")
            if not isinstance(texto, str) or len(texto) > MAX_TEXTO_PALAVRA or not isinstance(caixa, list) or len(caixa) != 4 \
                    or not all(_numero(v) for v in caixa) or caixa[2] < 0 or caixa[3] < 0 or (conf is not None and not _numero(conf, 0, 100)):
                raise erro
            faixa = "desconhecida" if conf is None else "alta" if conf >= 90 else "media" if conf >= 70 else "baixa"
            suspeita = faixa == "baixa" or w.get("suspeita") is True
            suspeitas += suspeita
            palavras.append({"texto": unicodedata.normalize("NFC", texto), "caixa": [round(float(v), 2) for v in caixa],
                             "confianca": None if conf is None else round(float(conf), 1), "faixa": faixa, "suspeita": suspeita})
        media, ja, pulada = p.get("media"), p.get("ja_na_pagina", 0), p.get("pulada")
        if (media is not None and not _numero(media, 0, 100)) or type(ja) is not int or ja < 0 \
                or (pulada is not None and pulada not in (PULADA_JA_TEM_TEXTO, PULADA_SEM_IDIOMA, _PULADA_OUTRA)):
            raise erro
        item = {"pagina": p["pagina"], "palavras": palavras, "media": None if media is None else round(float(media), 1), "ja_na_pagina": ja}
        if pulada:
            item["pulada"] = pulada
        paginas.append(item)
        vistas.add(p["pagina"])
    paginas.sort(key=lambda x: x["pagina"])
    return {"palavras": total, "suspeitas": suspeitas, "paginas": paginas}
