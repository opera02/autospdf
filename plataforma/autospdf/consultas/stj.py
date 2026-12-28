"""Temas e acórdãos do STJ pelo portal de dados abertos do tribunal (CC BY), para conferir citações (VER-01, ADR 92).

O portal não tem pesquisa que se possa usar (`/api/` é vedado a robôs), só arquivos: a lista de temas e, por órgão julgador, os espelhos
de acórdãos, um arquivo por mês desde 05/2022 e um ZIP com o período anterior. Baixar tudo seriam centenas de arquivos com 10 segundos
de pausa entre um e outro. Por isso a busca é sob demanda: o órgão e a data citados dizem quais arquivos podem ter o acórdão, só eles são
lidos, e o que veio neles fica num índice local. Nem todo acórdão tem espelho: não achar aqui não prova que ele não exista.
"""
from __future__ import annotations

import codecs
import csv
import datetime as dt
import html
import io
import json
import re
import sqlite3
import struct
import threading
import unicodedata
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from ..cabecalhos import hoje
from .guarda import Guarda
from .rede import ErroConsulta, Fonte, Rede, Regra, Resposta

MAX_TEXTO = 3000
MAX_ITENS = 10
DIAS_TEMAS = 7
MAX_TEMAS = 15 * 1024 * 1024         # em 12/2026: 2,7 MB
MAX_MES = 60 * 1024 * 1024
MAX_MEMBRO = 25 * 1024 * 1024        # o maior visto tem 6 MB, e 33 MB depois de aberto
MAX_ABERTO = 120 * 1024 * 1024
MAX_OBJETO = 4 * 1024 * 1024         # um acórdão: os maiores não chegam a 100 mil letras
PEDACO = 256 * 1024
FIM_DO_ZIP = 65_536                  # o diretório central tem centenas de bytes; o comentário do ZIP, no máximo 64 KB
FOLGA_LOCAL = 4096                   # campos extras do cabeçalho do membro, que só se conhecem ao lê-lo

_PORTAL = "https://dadosabertos.web.stj.jus.br"
_TEMAS = f"{_PORTAL}/dataset/4238da2f-c07b-4c1a-b345-4402accacdcf/resource/df29da13-7d6b-41ba-ad96-cd1a5bbd191c/download/temas.csv"
_PESQUISA = "https://processo.stj.jus.br/processo/pesquisa/"
_PESQUISA_TEMAS = "https://processo.stj.jus.br/repetitivos/temas_repetitivos/pesquisa.jsp"
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_ARQUIVO = re.compile(rf"/dataset/{_UUID}/resource/{_UUID}/download/((?:19|20)\d{{6}})\.(json|zip)(?=[\"'])")
ENDERECOS = {"dadosabertos.web.stj.jus.br": Regra(caminhos=(
    re.compile(r"/dataset/espelhos-de-acordaos-[a-z]{5,8}-[a-z]{5,8}"),
    re.compile(rf"/dataset/{_UUID}/resource/{_UUID}/download/(?:\d{{8}}\.(?:json|zip)|temas\.csv)")), pausa_s=10.0)}

ORGAOS = {"corte-especial": "Corte Especial", "primeira-secao": "Primeira Seção", "segunda-secao": "Segunda Seção", "terceira-secao": "Terceira Seção",
          "primeira-turma": "Primeira Turma", "segunda-turma": "Segunda Turma", "terceira-turma": "Terceira Turma", "quarta-turma": "Quarta Turma",
          "quinta-turma": "Quinta Turma", "sexta-turma": "Sexta Turma"}
_ORDINAIS = ("primeira", "segunda", "terceira", "quarta", "quinta", "sexta")
_ORGAO = re.compile(rf"\b(?:(corte especial|ce)|(?:([1-6]) ?a?\.?|({'|'.join(_ORDINAIS)})) (turma|secao|t|s)|([ts])([1-6]))\b")
_CLASSE = re.compile(r"[^\W\d_]{1,14}(?: [^\W\d_]{1,14}){0,24}")
_NA_LINHA = re.compile(r"</?(?:b|i|u|em|strong|span|sup|sub|a|font)\b[^<>]{0,500}>", re.I)            # não separa palavras: "<b>Tese</b>:"
_ETIQUETA = re.compile(r"</?(?:p|br|div|ul|ol|li|table|tbody|tr|td|th|h[1-6])\b[^<>]{0,500}>", re.I)
_SEPARADOR = re.compile(r"[\s,]*")
# O que não se vê sai. Aspas e travessões gravados com o código do Windows viram o que são; os códigos que ele não usa, espaço.
_INVISIVEIS = {0: " ", 0xad: None, 0xfeff: None, **{i: bytes([i]).decode("cp1252", "ignore") or " " for i in range(0x80, 0xa0)}}
_DATA_DJ = re.compile(r"DATA: ?(\d\d/\d\d/\d{4})")
_SIMILAR = re.compile(r"([^\W\d_][^\d]{0,150}?)\s+(\d{1,8})\s+([A-Z]{2})\s+(\d{4}/\d{7}-\d)\s+Decisão: ?(\d\d/\d\d/\d{4})")
_TABELAS = """
CREATE TABLE IF NOT EXISTS stj_acordaos (base TEXT, numero INTEGER, classe TEXT, registro TEXT, orgao TEXT, relator TEXT, julgado_em TEXT,
    publicado_em TEXT, uf TEXT, ementa BLOB, PRIMARY KEY (base, numero, classe, registro, julgado_em, publicado_em)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS stj_arquivos (orgao TEXT, arquivo TEXT, PRIMARY KEY (orgao, arquivo)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS stj_temas (numero INTEGER PRIMARY KEY, dados TEXT NOT NULL, copia_de TEXT NOT NULL);
"""
_downloads = {nome: threading.Lock() for nome in (*ORGAOS, "temas")}      # quem espera encontra o arquivo já lido


# ------------------------------------------------------------------ o que as duas fontes de jurisprudência usam
def pedido_invalido() -> ErroConsulta:
    return ErroConsulta("pedido_invalido", "a consulta não tem os dados necessários")


def formato(fonte: str) -> ErroConsulta:
    return ErroConsulta("formato", f"{fonte} respondeu num formato diferente do esperado")


def limpo(texto: Any, maximo: int = MAX_TEXTO) -> str:
    """Sem etiquetas HTML e numa linha; se passar do limite, termina em reticências."""
    if not isinstance(texto, str):
        return ""
    t = " ".join(html.unescape(_ETIQUETA.sub(" ", _NA_LINHA.sub("", texto))).translate(_INVISIVEIS).split())
    return t if len(t) <= maximo else t[:maximo - 1].rstrip() + "…"


def data_iso(texto: Any) -> str:
    """AAAA-MM-DD, AAAAMMDD ou DD/MM/AAAA para ISO; o que não for data vira ""."""
    m = re.fullmatch(r"(\d{4})(-?)(\d\d)\2(\d\d)|(\d\d)/(\d\d)/(\d{4})", str(texto or "").strip(), re.A)
    if not m:
        return ""
    ano, mes, dia = (m[1], m[3], m[4]) if m[1] else (m[7], m[6], m[5])
    try:
        return dt.date(int(ano), int(mes), int(dia)).isoformat()
    except ValueError:
        return ""


def sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", texto.lower()) if not unicodedata.combining(c))


def resposta(situacao: str, itens: list[dict], procurado: str, nome: str, link: str, em: str = "") -> dict:
    return {"situacao": situacao, "itens": itens, "procurado": procurado, "fonte": {"nome": nome, "link": link},
            "consultado_em": em or hoje().isoformat()}


@contextmanager
def _tabelas(guarda: Guarda) -> Iterator[sqlite3.Connection]:
    try:
        with guarda.conexao() as c:
            for comando in _TABELAS.split(";")[:-1]:
                c.execute(comando)
            yield c
    except sqlite3.Error:
        raise ErroConsulta("indisponivel", "o índice local de acórdãos não pôde ser usado") from None


@contextmanager
def _um_por_vez(nome: str) -> Iterator[None]:
    if not _downloads[nome].acquire(timeout=60):
        raise ErroConsulta("ocupado", "há outra consulta ao STJ em andamento; tente de novo em alguns minutos")
    try:
        yield
    finally:
        _downloads[nome].release()


# ------------------------------------------------------------------ temas
def _validar_tema(consulta: dict) -> dict:
    if set(consulta) != {"numero"} or type(consulta["numero"]) is not int or not 1 <= consulta["numero"] <= 99_999:
        raise pedido_invalido()
    return dict(consulta)


def _ler_temas(dados: bytes) -> list[dict]:
    """As linhas de tipo vazio também são temas: são os do rito da relevância (1475 em diante, em 12/2026) e alguns repetitivos, com
    número da mesma série. Controvérsia, IAC, PUIL e SIRDR têm série própria e ficam de fora."""
    temas: dict[int, dict] = {}
    try:
        linhas = csv.DictReader(io.StringIO(dados.decode("utf-8-sig"), newline=""), strict=True)
        if not {"tipoPrecedente", "numeroPrecedente", "situacao", "questaoSubmetidaAJulgamento", "teseFirmada", "orgaoJulgador",
                "dataPrimeiraAfetacao", "dataJulgamento"} <= set(linhas.fieldnames or ()):
            raise ValueError
        for x in linhas:
            if (x["tipoPrecedente"] or "").strip() in ("Tema", "") and re.fullmatch(r"[1-9]\d{0,4}", x["numeroPrecedente"] or "", re.A):
                n = int(x["numeroPrecedente"])
                temas.setdefault(n, {
                    "numero": n, "tribunal": "STJ", "situacao": limpo(x["situacao"], 200), "questao": limpo(x["questaoSubmetidaAJulgamento"]),
                    "tese": limpo(x["teseFirmada"]), "orgao": ORGAOS.get(reconhecer_orgao(x["orgaoJulgador"] or ""), ""),
                    "afetado_em": data_iso(x["dataPrimeiraAfetacao"]), "julgado_em": data_iso(x["dataJulgamento"]),
                    "link": f"{_PESQUISA_TEMAS}?novaConsulta=true&tipo_pesquisa=T&cod_tema_inicial={n}&cod_tema_final={n}"})
    except (ValueError, csv.Error):
        raise formato("a lista de temas do STJ") from None
    if not temas:
        raise formato("a lista de temas do STJ")
    return list(temas.values())


def _copia_dos_temas(guarda: Guarda, numero: int) -> tuple[dict | None, int, str]:
    """(tema, último número da lista, data da cópia); sem cópia, a data é ""."""
    with _tabelas(guarda) as c:
        ultimo, em = c.execute("SELECT max(numero), max(copia_de) FROM stj_temas").fetchone()
        linha = c.execute("SELECT dados FROM stj_temas WHERE numero = ?", (numero,)).fetchone()
    return json.loads(linha[0]) if linha else None, ultimo or 0, em or ""


def _consultar_tema(rede: Rede, guarda: Guarda, consulta: dict) -> dict:
    numero, dia = consulta["numero"], hoje()
    vencida = lambda em: not em or dt.date.fromisoformat(em) <= dia - dt.timedelta(days=DIAS_TEMAS)  # noqa: E731
    # Depois de uma falha, a cópia vencida responde direto por uma hora: sem isso, cada tema do documento esperava a fonte parada.
    tentar = lambda: vencida(em) and not (em and guarda.obter("stj:temas:falhou") is not None)  # noqa: E731
    tema, ultimo, em = _copia_dos_temas(guarda, numero)
    if tentar():
        with _um_por_vez("temas"):
            tema, ultimo, em = _copia_dos_temas(guarda, numero)
            if tentar():
                try:
                    temas = _ler_temas(rede.pedir("GET", _TEMAS, aceita="text/csv", maximo=MAX_TEMAS).dados)
                except ErroConsulta:
                    if not em:        # com cópia, ela responde, e a data dela vai na resposta
                        raise
                    guarda.gravar("stj:temas:falhou", {"em": dia.isoformat()}, 1 / 24)
                else:
                    with _tabelas(guarda) as c:
                        c.execute("DELETE FROM stj_temas")
                        c.executemany("INSERT INTO stj_temas VALUES (?, ?, ?)",
                                      ((t["numero"], json.dumps(t, ensure_ascii=False), dia.isoformat()) for t in temas))
                    tema, ultimo, em = _copia_dos_temas(guarda, numero)
    onde = f"Tema {numero} na lista de temas do STJ, que vai até o número {ultimo} (cópia de {_dia(em)})"
    return resposta("encontrado" if tema else "nao_encontrado", [tema] if tema else [], onde, FONTES["tema_stj"].nome, FONTES["tema_stj"].link, em)


# ------------------------------------------------------------------ acórdãos: o que se pede
def reconhecer_orgao(texto: str) -> str:
    """"3ª Turma", "Terceira Turma do STJ" ou "T3" para a chave de ORGAOS; "" se não disser qual é."""
    m = _ORGAO.search(" ".join(sem_acento(texto).split()))
    if not m:
        return ""
    if m[1]:
        return "corte-especial"
    ordem = _ORDINAIS.index(m[3]) if m[3] else int(m[2] or m[6]) - 1
    chave = f"{_ORDINAIS[ordem]}-{'turma' if (m[4] or m[5])[0] == 't' else 'secao'}"
    return chave if chave in ORGAOS else ""


def _cadeia(classe: str) -> tuple[str, ...]:
    """"AgInt nos EDcl no REsp" → ("agint", "edcl", "resp"). A última é a que dá o número."""
    return tuple(p for p in re.findall(r"[a-z]+", sem_acento(classe.replace(".", ""))) if p not in ("no", "na", "nos", "nas", "em", "e", "de", "do", "da"))


def _validar_acordao(consulta: dict) -> dict:
    limites = {"uf": 2, "orgao": 80, "julgado_em": 10, "publicado_em": 10}
    c = dict.fromkeys(limites, "") | consulta
    if set(c) != {"classe", "numero", *limites} or type(c["numero"]) is not int or not 1 <= c["numero"] <= 99_999_999 \
            or any(not isinstance(c[k], str) for k in ("classe", *limites)) or any(len(c[k]) > n for k, n in limites.items()):
        raise pedido_invalido()
    c["classe"] = " ".join(c["classe"].replace(".", "").split())
    if len(c["classe"]) > 200 or not _CLASSE.fullmatch(c["classe"]) or not _cadeia(c["classe"]) or not re.fullmatch(r"(?:[A-Z]{2})?", c["uf"]) \
            or any(c[k] and data_iso(c[k]) != c[k] for k in ("julgado_em", "publicado_em")):
        raise pedido_invalido()
    return c


# ------------------------------------------------------------------ acórdãos: o índice
def _objetos(pedacos: Iterable[bytes]) -> Iterator[dict]:
    """Os objetos de uma lista JSON, um a um, sem ter o arquivo aberto inteiro na memória."""
    texto, leitor = codecs.getincrementaldecoder("utf-8-sig")(), json.JSONDecoder()
    pedacos, resto, comecou = iter(pedacos), "", False
    try:
        for pedaco in pedacos:
            resto += texto.decode(pedaco)
            pos = 0
            while (pos := _SEPARADOR.match(resto, pos).end()) < len(resto):
                if not comecou:
                    if resto[pos] != "[":
                        raise ValueError
                    comecou, pos = True, pos + 1
                    continue
                if resto[pos] == "]":
                    for _ in pedacos:        # até o fim: é lá que se confere o tamanho e a soma do que veio do ZIP
                        pass
                    return
                if resto[pos] != "{":
                    raise ValueError
                try:
                    objeto, pos = leitor.raw_decode(resto, pos)
                except json.JSONDecodeError:      # ainda não chegou inteiro, ou está estragado: o limite decide
                    break
                yield objeto
            resto = resto[pos:]
            if len(resto) > MAX_OBJETO:
                raise ValueError
    except (ValueError, RecursionError):
        pass
    raise formato("o arquivo de acórdãos do STJ")


def _linhas(x: dict) -> Iterator[tuple]:
    """As linhas do índice que saem de um espelho: a do acórdão e as dos similares, que vêm sem relator, órgão e ementa."""
    classe, numero = limpo(x.get("siglaClasse"), 200), str(x.get("numeroProcesso") or "").strip()
    if _cadeia(classe) and re.fullmatch(r"\d{1,8}", numero, re.A):
        publicado = _DATA_DJ.search(str(x.get("dataPublicacao") or ""))
        yield (_cadeia(classe)[-1], int(numero), classe, re.sub(r"\D", "", str(x.get("numeroRegistro") or ""))[:12], limpo(x.get("nomeOrgaoJulgador"), 80),
               limpo(x.get("ministroRelator"), 150), data_iso(x.get("dataDecisao")), data_iso(publicado[1]) if publicado else "", "",
               zlib.compress(limpo(x.get("ementa")).encode("utf-8")))
    similares = x.get("acordaosSimilares")
    for s in similares if isinstance(similares, list) else ():
        if isinstance(s, str) and (m := _SIMILAR.match(" ".join(s[:600].split()))) and _cadeia(m[1]):
            publicado = _DATA_DJ.search(s)
            yield (_cadeia(m[1])[-1], int(m[2]), m[1], re.sub(r"\D", "", m[4]), "", "", data_iso(m[5]), data_iso(publicado[1]) if publicado else "",
                   m[3], None)


def _indexar(guarda: Guarda, orgao: str, arquivo: str, pedacos: Iterable[bytes]) -> None:
    """Tudo ou nada: um arquivo pela metade não conta como lido."""
    total, bons = 0, 0
    with _tabelas(guarda) as c:
        for x in _objetos(pedacos):
            linhas = list(_linhas(x))
            total, bons = total + 1, bons + any(li[9] is not None for li in linhas)
            c.executemany("""INSERT INTO stj_acordaos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET
                orgao = coalesce(nullif(excluded.orgao, ''), orgao), relator = coalesce(nullif(excluded.relator, ''), relator),
                uf = coalesce(nullif(excluded.uf, ''), uf), ementa = coalesce(excluded.ementa, ementa)""", linhas)
        if bons < total * 0.9:        # mudou o nome dos campos: melhor dizer que não deu para ler do que não achar nada
            raise formato("o arquivo de acórdãos do STJ")
        c.execute("INSERT OR IGNORE INTO stj_arquivos VALUES (?, ?)", (orgao, arquivo))


def _no_indice(guarda: Guarda, consulta: dict) -> list[tuple[bool, bool, dict]]:
    """Os acórdãos do mesmo processo: (a classe é a pedida, a data é a pedida, item), os mais próximos primeiro."""
    cadeia, datas = _cadeia(consulta["classe"]), {k: consulta[k] for k in ("julgado_em", "publicado_em") if consulta[k]}
    with _tabelas(guarda) as c:
        linhas = c.execute("SELECT classe, numero, registro, orgao, relator, julgado_em, publicado_em, uf, ementa FROM stj_acordaos"
                           " WHERE base = ? AND numero = ? LIMIT 200", (cadeia[-1], consulta["numero"])).fetchall()
    achados = []
    for *campos, ementa in linhas:
        item = dict(zip(("classe", "numero", "registro", "orgao", "relator", "julgado_em", "publicado_em", "uf"), campos))
        item |= {"ementa": zlib.decompress(ementa).decode("utf-8") if ementa else "",
                 "link": f"{_PESQUISA}?num_registro={item['registro']}" if item["registro"] else _PESQUISA}
        achados.append((_cadeia(item["classe"]) == cadeia, any(item[k] == v for k, v in datas.items()), item))
    return sorted(achados, key=lambda a: (not a[1], not a[0], not a[2]["ementa"], a[2]["julgado_em"]))


# ------------------------------------------------------------------ acórdãos: os arquivos
def _publicados(rede: Rede, guarda: Guarda, orgao: str) -> list[tuple[str, str]]:
    """(data do fim do período, endereço) dos arquivos do órgão, pela página do conjunto; a lista vale um dia."""
    chave = f"stj:arquivos:{orgao}"
    if guardada := guarda.obter(chave):
        return [tuple(a) for a in guardada["arquivos"]]
    pagina = rede.pedir("GET", f"{_PORTAL}/dataset/espelhos-de-acordaos-{orgao}", aceita="text/html").dados.decode("utf-8", "replace")
    arquivos = sorted({(m[1], f"{_PORTAL}{m[0]}") for m in _ARQUIVO.finditer(pagina)})
    if not arquivos:
        raise formato("a página de dados abertos do STJ")
    guarda.gravar(chave, {"arquivos": arquivos}, 1)
    return arquivos


def _faixa(rede: Rede, url: str, ini: int, fim: int) -> tuple[bytes, int]:
    """(bytes pedidos, tamanho do arquivo inteiro)."""
    r: Resposta = rede.pedir("GET", url, faixa=(ini, fim), maximo=fim - ini + 1)
    m = re.fullmatch(r"bytes (\d{1,12})-(\d{1,12})/(\d{1,12})", r.cabecalhos.get("content-range", ""), re.A)
    if r.status != 206 or not m or int(m[1]) != ini or len(r.dados) != int(m[2]) - ini + 1:
        raise formato("o arquivo de acórdãos do STJ")
    return r.dados, int(m[3])


def _membros(rede: Rede, guarda: Guarda, orgao: str, url: str) -> dict:
    """{"url", "total": bytes, "membros": [[nome, comprimido, aberto, posição, crc]]}, lido só do fim do ZIP."""
    chave = f"stj:zip:{orgao}"
    if (guardado := guarda.obter(chave)) and guardado["url"] == url:
        return guardado
    ruim = formato("o arquivo de acórdãos do STJ")
    _, total = _faixa(rede, url, 0, 0)
    ini = max(0, total - FIM_DO_ZIP)
    fim, _ = _faixa(rede, url, ini, total - 1)
    membros = []
    try:
        if (i := fim.rfind(b"PK\x05\x06")) < 0:
            raise ruim
        quantos, _, posicao = struct.unpack_from("<HII", fim, i + 10)
        k = posicao - ini
        for _ in range(min(quantos, 100)):
            if k < 0 or fim[k:k + 4] != b"PK\x01\x02":
                raise ruim
            metodo, crc, comprimido, aberto, nome, extra, comentario, local = *struct.unpack_from("<H", fim, k + 10), \
                *struct.unpack_from("<IIIHHH", fim, k + 16), *struct.unpack_from("<I", fim, k + 42)
            texto = fim[k + 46:k + 46 + nome].decode("cp437")
            if re.fullmatch(r"(?:19|20)\d{6}\.json", texto, re.A):
                if metodo != 8 or not 0 < comprimido <= MAX_MEMBRO or aberto > MAX_ABERTO or local + comprimido > total:
                    raise ruim
                membros.append([texto, comprimido, aberto, local, crc])
            k += 46 + nome + extra + comentario
    except struct.error:
        raise ruim from None
    if not membros:
        raise ruim
    guardado = {"url": url, "total": total, "membros": sorted(membros)}
    guarda.gravar(chave, guardado, 30)
    return guardado


def _abrir_membro(dados: bytes, comprimido: int, aberto: int, crc: int) -> Iterator[bytes]:
    ruim = formato("o arquivo de acórdãos do STJ")
    if dados[:4] != b"PK\x03\x04" or len(dados) < 30:
        raise ruim
    comeco = 30 + sum(struct.unpack_from("<HH", dados, 26))
    if comeco + comprimido > len(dados):
        raise ruim
    abrir, resto, total, conta = zlib.decompressobj(-15), dados[comeco:comeco + comprimido], 0, 0
    try:
        while not abrir.eof:
            pedaco = abrir.decompress(resto, PEDACO)
            resto, total, conta = abrir.unconsumed_tail, total + len(pedaco), zlib.crc32(pedaco, conta)
            if total > aberto or not (pedaco or abrir.eof):
                raise ruim
            yield pedaco
    except zlib.error:
        raise ruim from None
    if total != aberto or conta != crc:
        raise ruim


def _candidatos(rede: Rede, guarda: Guarda, orgao: str, desde: str) -> tuple[list[tuple[str, str, list | None]], bool]:
    """Os arquivos que podem ter o acórdão: ([(fim do período, endereço, membro do ZIP)], se todos já saíram). O do período da data traz
    quase tudo; o resto sai nos seguintes: dois, quando são meses, e um, no ZIP, em que cada membro junta anos."""
    dia, todos = desde.replace("-", ""), []
    for fim, url in _publicados(rede, guarda, orgao):
        if fim < dia:
            continue
        if url.endswith(".zip"):
            todos += [(m[0][:8], url, m) for m in _membros(rede, guarda, orgao, url)["membros"] if m[0][:8] >= dia]
        else:
            todos.append((fim, url, None))
    todos.sort(key=lambda a: a[0])
    quantos = 2 if todos and todos[0][2] else 3
    return todos[:quantos], len(todos) >= quantos


def _baixar(rede: Rede, guarda: Guarda, orgao: str, url: str, membro: list | None) -> None:
    if membro is None:
        dados = rede.pedir("GET", url, aceita="application/json", maximo=MAX_MES).dados
        _indexar(guarda, orgao, url, (dados[i:i + PEDACO] for i in range(0, len(dados), PEDACO)))
        return
    nome, comprimido, aberto, local, crc = membro
    total = _membros(rede, guarda, orgao, url)["total"]
    dados, agora = _faixa(rede, url, local, min(total, local + 30 + comprimido + FOLGA_LOCAL) - 1)
    if agora != total:        # trocaram o ZIP: as posições guardadas não valem mais
        guarda.gravar(f"stj:zip:{orgao}", {}, 0)
        raise ErroConsulta("indisponivel", "o arquivo de acórdãos do STJ acabou de mudar; tente de novo")
    _indexar(guarda, orgao, f"{url}#{nome}", _abrir_membro(dados, comprimido, aberto, crc))


def _consultar_acordao(rede: Rede, guarda: Guarda, consulta: dict) -> dict:
    orgao, desde = reconhecer_orgao(consulta["orgao"]), consulta["publicado_em"] or consulta["julgado_em"]
    so_classe = len(_cadeia(consulta["classe"])) == 1     # "REsp 1" costuma citar o "AgInt no REsp 1"; o contrário não acontece
    serve = lambda a: (a[0] or so_classe) and (a[1] or not desde)  # noqa: E731
    achados, faltou, vistos = _no_indice(guarda, consulta), "", []
    if not any(map(serve, achados)):
        if orgao and desde:
            with _um_por_vez(orgao):
                arquivos, completo = _candidatos(rede, guarda, orgao, desde)
                with _tabelas(guarda) as c:
                    lidos = {a for a, in c.execute("SELECT arquivo FROM stj_arquivos WHERE orgao = ?", (orgao,))}
                for fim, url, membro in arquivos:
                    if (f"{url}#{membro[0]}" if membro else url) not in lidos:
                        _baixar(rede, guarda, orgao, url, membro)
                    vistos.append(f"{fim[6:]}/{fim[4:6]}/{fim[:4]}")
                    achados = _no_indice(guarda, consulta)
                    if any(map(serve, achados)):
                        break
            faltou = "" if completo else "O STJ ainda não publicou todos os arquivos em que ele pode estar."
        else:
            faltam = [n for n, tem in (("o órgão julgador", orgao), ("a data de julgamento ou de publicação", desde)) if not tem]
            faltou = f"Sem {' e '.join(faltam)}, só se procura no que já foi baixado."
    certos = [i for exato, na_data, i in achados if serve((exato, na_data)) or (exato and not faltou)]
    onde = f"{consulta['classe']} {consulta['numero']} nos espelhos de acórdãos do STJ"
    if vistos:
        onde += f", {ORGAOS[orgao]}, arquivos encerrados em {', '.join(vistos)}"
    if certos:
        situacao, onde = "encontrado", onde + "."
    else:
        situacao = "insuficiente" if faltou else "nao_encontrado"
        outros = "; ".join(dict.fromkeys(f"{i['classe']}, julgado em {_dia(i['julgado_em'])}" for _, _, i in achados[:3] if i["julgado_em"]))
        onde += ". " + " ".join(p for p in (faltou or "O STJ não publica ali todos os acórdãos.",
                                            f"Do mesmo processo há {outros}." if outros else "") if p)
    return resposta(situacao, certos[:MAX_ITENS], onde, FONTES["acordao_stj"].nome, FONTES["acordao_stj"].link)


def _dia(iso: str) -> str:
    return "/".join(reversed(iso.split("-")))


FONTES = {
    "tema_stj": Fonte("STJ, dados abertos: precedentes qualificados", f"{_PORTAL}/dataset/precedentes-qualificados", _validar_tema, _consultar_tema),
    "acordao_stj": Fonte("STJ, dados abertos: espelhos de acórdãos", f"{_PORTAL}/dataset/?q=espelhos-de-acordaos", _validar_acordao, _consultar_acordao),
}
