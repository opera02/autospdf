"""Vários servidores em conjunto (CLU-02, ADR 60).

O PostgreSQL compartilhado é o ponto de encontro: cada processo de longa duração (web ou trabalhador) se registra na
tabela `nos` e manda um sinal periódico. A cada sinal o nó relê o chaveiro (só acréscimos), adota a chave primária do
conjunto e confere se consegue servir:

* toda chave mestra usada pelo banco, e a primária de cada nó vivo, precisa estar no chaveiro local;
* o material de cada chave precisa abrir as chaves de dados gravadas com ela (decide qual servidor está errado);
* o destino dos objetos precisa ser o mesmo (tipo, balde e prefixo) e uma amostra de objetos registrados precisa
  existir nele (pega disco local que não é compartilhado, balde ou prefixo trocado).

Um erro tira o nó do balanceamento (/pronto 503) e impede o trabalhador de pegar trabalho, sem derrubar o processo.
As chaves aparecem só pela impressão: HMAC-SHA-256 da própria chave sobre um texto fixo, truncado em 144 bits.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import socket
import threading
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from importlib import resources
from pathlib import Path

from psycopg.types.json import Jsonb

from . import __version__

log = logging.getLogger("autospdf.servidores")

_TEXTO_IMPRESSAO = b"autospdf/impressao-de-chave/v1"
SEM_SINAL_VEZES = 3            # sem sinal por 3 intervalos = nó fora do conjunto
AMOSTRA_OBJETOS = 3
GUARDA_DIAS = 7                # linhas de nós parados há mais que isso são apagadas
CHAVE_PRIMARIA_CONJUNTO = "kek_primaria"


def impressao(chave: bytes) -> str:
    """Identifica o material de uma chave sem revelá-lo (24 caracteres)."""
    return base64.urlsafe_b64encode(hmac.new(chave, _TEXTO_IMPRESSAO, hashlib.sha256).digest()[:18]).decode()


def versao_local() -> str:
    migracoes = sorted(f.name for f in resources.files("autospdf.migracoes").iterdir() if f.name.endswith(".sql"))
    return f"{__version__}/{migracoes[-1].split('_', 1)[0] if migracoes else '000'}"


@dataclass(frozen=True)
class Problema:
    codigo: str
    nivel: str          # erro | aviso
    mensagem: str

    def dict(self) -> dict:
        return asdict(self)


def _destino_comparavel(desc: dict) -> tuple:
    if desc.get("tipo") == "s3":
        return ("s3", desc.get("balde"), desc.get("prefixo"))
    return (desc.get("tipo"),)


def _destino_nomeado_comparavel(desc: dict) -> tuple:
    """Destinos nomeados comparam também endpoint e região: são a regra de residência. O diretório local pode mudar de
    máquina para máquina (a amostra confere que é o mesmo volume)."""
    if desc.get("tipo") == "s3":
        return ("s3", desc.get("endpoint"), desc.get("regiao"), desc.get("balde"), desc.get("prefixo"))
    return (desc.get("tipo"),)


def kids_em_uso(c) -> list[str]:
    """Chaves mestras com chaves de dados no banco (varredura saltada pelo índice blobs_kek_id)."""
    return [r["kid"] for r in c.execute(
        """WITH RECURSIVE k AS (SELECT min(kek_id) AS kid FROM blobs
                                UNION ALL SELECT (SELECT min(kek_id) FROM blobs WHERE kek_id > k.kid) FROM k WHERE k.kid IS NOT NULL)
           SELECT kid FROM k WHERE kid IS NOT NULL""").fetchall()]


def primaria_do_conjunto(c) -> str | None:
    r = c.execute("SELECT valor FROM conjunto WHERE nome = %s", (CHAVE_PRIMARIA_CONJUNTO,)).fetchone()
    return r["valor"] if r else None


def definir_primaria_do_conjunto(c, kid: str) -> None:
    c.execute("""INSERT INTO conjunto (nome, valor) VALUES (%s, %s)
                 ON CONFLICT (nome) DO UPDATE SET valor = EXCLUDED.valor, alterado_em = now()""", (CHAVE_PRIMARIA_CONJUNTO, kid))


def apto(no: dict) -> bool:
    """Um nó registrado sem erro nas conferências (os avisos não tiram ninguém do conjunto)."""
    return not any(p.get("nivel") == "erro" for p in no.get("problemas") or [])


def vivos(c, limite_s: int, exceto: uuid.UUID | None = None) -> list[dict]:
    return c.execute(
        """SELECT * FROM nos WHERE encerrado_em IS NULL AND visto_em > now() - make_interval(secs => %s)
                                AND (%s::uuid IS NULL OR id <> %s::uuid) ORDER BY servidor, papel, iniciado_em""",
        (limite_s, exceto, exceto)).fetchall()


def listar(c, limite_s: int = 15 * SEM_SINAL_VEZES) -> list[dict]:
    """Nós vistos nas últimas 24 h, com o estado: ativo, sem_sinal ou encerrado."""
    linhas = c.execute(
        """SELECT *, CASE WHEN encerrado_em IS NOT NULL THEN 'encerrado'
                          WHEN visto_em <= now() - make_interval(secs => %s) THEN 'sem_sinal' ELSE 'ativo' END AS estado,
                  round(extract(epoch FROM now() - visto_em))::int AS idade_s
             FROM nos WHERE visto_em > now() - interval '24 hours' OR encerrado_em IS NULL
            ORDER BY (encerrado_em IS NOT NULL), servidor, papel, iniciado_em""", (limite_s,)).fetchall()
    return [{**n, "id": str(n["id"])} for n in linhas]


def pode_criar_chaveiro(c) -> bool:
    """Um chaveiro novo só numa instalação nova: com nós registrados ou objetos cifrados, o arquivo veio faltando
    (cópia esquecida num servidor adicional, volume trocado) e criar outro deixaria tudo ilegível neste servidor."""
    return c.execute("SELECT NOT EXISTS (SELECT 1 FROM nos) AND NOT EXISTS (SELECT 1 FROM blobs) AS pode").fetchone()["pode"]


class No:
    """Este processo no conjunto de servidores."""

    def __init__(self, banco, chaveiro, arm, *, papel: str, servidor: str | None = None, caminho_chaves: Path | None = None,
                 versao: str | None = None, linhas: int = 0, sinal_s: int = 15, medidor=None) -> None:
        self.id = uuid.uuid4()
        self.medidor = medidor     # contadores deste processo (observabilidade.Medidor), gravados a cada sinal (ADR 61)
        self.banco = banco
        self.chaveiro = chaveiro
        self.arm = arm
        self.papel = papel
        self.servidor = (servidor or socket.gethostname())[:80]
        self.caminho_chaves = caminho_chaves
        self.versao = versao or versao_local()
        self.linhas = linhas
        self.sinal_s = sinal_s
        self.processo = f"{socket.gethostname()}:{os.getpid()}"
        self.problemas: list[Problema] = []
        self.apto = False          # só depois do primeiro sinal conferido
        self._trava = threading.Lock()

    @property
    def limite_s(self) -> int:
        return self.sinal_s * SEM_SINAL_VEZES

    def resumo(self) -> str:
        if not self.problemas:
            return "ok"
        ordem = sorted(self.problemas, key=lambda p: p.nivel != "erro")
        return "; ".join(f"{p.nivel}: {p.mensagem}" for p in ordem)

    # ------------------------------------------------------------------ sinal
    def sinal(self) -> list[Problema]:
        with self._trava:
            problemas: list[Problema] = []
            if self.caminho_chaves is not None:
                try:
                    if self.chaveiro.recarregar(self.caminho_chaves):
                        log.info("chaveiro relido: %d chave(s), primária %s", len(self.chaveiro.chaves), self.chaveiro.primaria)
                except FileNotFoundError:
                    problemas.append(Problema("chaveiro_sumiu", "aviso", f"o arquivo {self.caminho_chaves.name} sumiu do disco; este servidor "
                                              "continua com as chaves já carregadas, mas não volta se for reiniciado"))
                except ValueError as e:
                    problemas.append(Problema("chaveiro_alterado", "erro", f"{e}. Restaure o chaves.json original deste servidor."))
            with self.banco.conexao() as c:
                problemas += self._adotar_primaria(c)
                self._registrar(c)
                self._fechar_substituidos(c)
                outros = vivos(c, self.limite_s, exceto=self.id)
                # Só os nós aptos servem de referência: um servidor mal configurado que chega depois sai do conjunto
                # sozinho, sem derrubar os que já estavam.
                aptos = [n for n in outros if apto(n)]
                problemas += self._conferir_chaves(c, aptos)
                problemas += self._conferir_armazenamento(c, aptos) + self._conferir_destinos(c, aptos)
                versoes = sorted({n["versao"] for n in outros} - {self.versao})
                if versoes:
                    problemas.append(Problema("versoes_diferentes", "aviso",
                                              f"há servidores com outra versão ({', '.join(versoes)}; esta é {self.versao}); "
                                              "atualize todos para a mesma"))
                problemas = list(dict.fromkeys(problemas))
                c.execute("UPDATE nos SET problemas = %s WHERE id = %s", (Jsonb([p.dict() for p in problemas]), self.id))
                c.execute("DELETE FROM nos WHERE visto_em < now() - make_interval(days => %s)", (GUARDA_DIAS,))
            self.problemas = problemas
            ok = not any(p.nivel == "erro" for p in problemas)
            if ok != self.apto:
                (log.info if ok else log.error)("servidor %s %s: %s", self.servidor, "apto" if ok else "fora do conjunto", self.resumo())
            self.apto = ok
            return problemas

    def _registrar(self, c) -> None:
        ch = self.chaveiro
        c.execute(
            """INSERT INTO nos (id, servidor, papel, versao, processo, linhas, primaria, chaves, armazenamento, metricas)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET visto_em = now(), encerrado_em = NULL, versao = EXCLUDED.versao, papel = EXCLUDED.papel,
                      primaria = EXCLUDED.primaria, chaves = EXCLUDED.chaves, armazenamento = EXCLUDED.armazenamento,
                      metricas = EXCLUDED.metricas""",
            (self.id, self.servidor, self.papel, self.versao, self.processo, self.linhas, ch.primaria,
             Jsonb({k: impressao(v) for k, v in ch.chaves.items()}), Jsonb(self.arm.descrever()),
             Jsonb(self.medidor.foto() if self.medidor is not None else {})))

    def _fechar_substituidos(self, c) -> None:
        """Processo deste servidor e papel que se calou antes de este começar: foi substituído (reinício da máquina, contêiner
        recriado). No desligamento ele não pôde gravar o fim porque o banco saiu antes; sem isto ficaria "sem sinal" até a
        limpeza. Uma réplica que se calou com esta já rodando não entra: continua "sem sinal", que é o que aconteceu."""
        aviso = Problema("encerrado_sem_aviso", "aviso", "parou sem avisar e foi substituído por outro processo deste servidor").dict()
        c.execute(
            """UPDATE nos SET encerrado_em = visto_em, problemas = %s
                WHERE encerrado_em IS NULL AND id <> %s AND servidor = %s AND papel = %s
                  AND visto_em <= now() - make_interval(secs => %s)
                  AND visto_em < (SELECT iniciado_em FROM nos WHERE id = %s)""",
            (Jsonb([aviso]), self.id, self.servidor, self.papel, self.limite_s, self.id))

    def _adotar_primaria(self, c) -> list[Problema]:
        kid = primaria_do_conjunto(c)
        if kid is None or kid == self.chaveiro.primaria:
            return []
        if kid not in self.chaveiro.chaves:
            return [Problema("chave_ausente", "erro", f"a chave primária do conjunto ({kid}) não está neste servidor; copie o chaves.json "
                             "do servidor onde ela foi criada (o arquivo é relido sozinho)")]
        log.info("adotando a chave primária do conjunto %s (antes %s)", kid, self.chaveiro.primaria)
        self.chaveiro.primaria = kid
        return []

    def _abre(self, c, kid: str) -> bool | None:
        """A chave local abre uma chave de dados gravada com ela? None quando não há nenhuma."""
        r = c.execute("SELECT id, dek_cifrada, organizacao_id, chave_por_organizacao FROM blobs WHERE kek_id = %s LIMIT 1", (kid,)).fetchone()
        if r is None:
            return None
        try:
            self.arm._desembrulhar(r["id"], bytes(r["dek_cifrada"]), kid, r["organizacao_id"] if r["chave_por_organizacao"] else None)
            return True
        except Exception:
            return False

    def _conferir_chaves(self, c, outros: list[dict]) -> list[Problema]:
        ch = self.chaveiro
        locais = {k: impressao(v) for k, v in ch.chaves.items()}
        problemas: list[Problema] = []
        usadas = set(kids_em_uso(c))
        abre: dict[str, bool | None] = {}
        for kid in sorted(usadas):
            if kid not in ch.chaves:
                problemas.append(Problema("chave_ausente", "erro", f"o banco tem objetos cifrados com a chave {kid}, que não está neste servidor; "
                                          "copie o chaves.json do primeiro servidor (o arquivo é relido sozinho)"))
            else:
                abre[kid] = self._abre(c, kid)
                if abre[kid] is False:
                    problemas.append(Problema("chave_divergente", "erro", f"a chave {kid} deste servidor não abre os objetos gravados com ela: "
                                              "o chaves.json não é o mesmo dos outros servidores"))
        for n in outros:
            primaria_dele = n["primaria"]
            if primaria_dele not in ch.chaves and primaria_dele not in usadas:
                problemas.append(Problema("chave_ausente", "erro", f"o servidor {n['servidor']} grava com a chave {primaria_dele}, que não está "
                                          "neste servidor; copie o chaves.json dele (o arquivo é relido sozinho)"))
            for kid, imp in (n["chaves"] or {}).items():
                if kid not in locais:
                    if kid != primaria_dele and kid not in usadas:
                        problemas.append(Problema("chave_nova_ausente", "aviso", f"o servidor {n['servidor']} já tem a chave {kid}, que ainda "
                                                  "não está aqui; copie o chaves.json antes de ativá-la"))
                elif imp != locais[kid] and abre.get(kid) is None:
                    # Com objetos gravados, quem tem o material errado falha ao abri-los e se acusa sozinho; sem eles,
                    # vale o material de quem já estava no conjunto (os nós aptos).
                    em_uso = kid in (ch.primaria, primaria_dele)
                    problemas.append(Problema("chave_divergente", "erro" if em_uso else "aviso",
                                              f"a chave {kid} tem material diferente aqui e no servidor {n['servidor']}; "
                                              "use o mesmo chaves.json em todos os servidores"))
        return problemas

    def _conferir_armazenamento(self, c, outros: list[dict]) -> list[Problema]:
        problemas: list[Problema] = []
        amostra = {r["id"]: r["prefixo"] for r in c.execute(   # destino padrão; os nomeados (ADR 63) em _conferir_destinos
            "SELECT id, prefixo FROM blobs WHERE destino = 'padrao' AND id >= %s ORDER BY id LIMIT %s", (uuid.uuid4(), AMOSTRA_OBJETOS)).fetchall()}
        if len(amostra) < AMOSTRA_OBJETOS:
            for r in c.execute("SELECT id, prefixo FROM blobs WHERE destino = 'padrao' ORDER BY id LIMIT %s",
                               (AMOSTRA_OBJETOS - len(amostra),)).fetchall():
                amostra.setdefault(r["id"], r["prefixo"])
        faltam = []
        for oid, prefixo in amostra.items():
            try:
                existe = self.arm.existe(oid, prefixo)
            except Exception as e:  # S3 fora do ar: o /pronto já aponta "armazenamento"
                log.warning("amostra do armazenamento sem resposta: %s", e)
                return problemas
            if not existe and c.execute("SELECT 1 FROM blobs WHERE id = %s AND destino = 'padrao'", (oid,)).fetchone():   # não foi apagado nem movido
                faltam.append(oid)
        if amostra and len(faltam) == len(amostra):
            problemas.append(Problema("armazenamento_sem_objetos", "erro",
                                      "nenhum dos objetos sorteados do banco está no armazenamento deste servidor: o volume, o balde ou o "
                                      "prefixo não é o mesmo dos outros servidores"))
        elif faltam:
            problemas.append(Problema("objeto_ausente", "aviso", f"{len(faltam)} de {len(amostra)} objetos sorteados não estão no armazenamento; "
                                      "confira a integridade com uma cópia de segurança"))
        meu = _destino_comparavel(self.arm.descrever())
        divergentes = sorted({n["servidor"] for n in outros if _destino_comparavel(n["armazenamento"] or {}) != meu})
        if divergentes:
            decidido = bool(amostra) and not faltam
            problemas.append(Problema("armazenamento_divergente", "aviso" if decidido else "erro",
                                      f"o destino dos objetos aqui ({'/'.join(str(x) for x in meu if x)}) não é o mesmo dos servidores "
                                      f"{', '.join(divergentes)}; todos precisam usar o mesmo balde S3 e prefixo"))
        return problemas

    def _conferir_destinos(self, c, outros: list[dict]) -> list[Problema]:
        """Residência (ADR 63): todo destino que uma organização usa ou onde há objetos precisa estar configurado aqui, igual
        aos outros servidores, e uma amostra dos objetos dele precisa estar lá. Sem isso o servidor sai do conjunto: os pedidos
        dessa organização falhariam só nele."""
        problemas: list[Problema] = []
        em_uso = {r["destino"] for r in c.execute(
            "SELECT destino FROM organizacoes WHERE destino <> 'padrao' UNION SELECT DISTINCT destino FROM blobs WHERE destino <> 'padrao'")}
        for nome in sorted(em_uso - set(self.arm.destinos)):
            problemas.append(Problema("destino_ausente", "erro", f"há organizações ou objetos no destino “{nome}”, que não está configurado "
                                      "neste servidor; use o mesmo AUTOSPDF_DESTINOS_ARQUIVO em todos os servidores"))
        meus = self.arm.descrever().get("destinos") or {}
        for nome in sorted(em_uso & set(meus)):
            amostra = c.execute("SELECT id, prefixo FROM blobs WHERE destino = %s AND id >= %s ORDER BY id LIMIT %s",
                                (nome, uuid.uuid4(), AMOSTRA_OBJETOS)).fetchall() or c.execute(
                "SELECT id, prefixo FROM blobs WHERE destino = %s ORDER BY id LIMIT %s", (nome, AMOSTRA_OBJETOS)).fetchall()
            try:
                faltam = [r["id"] for r in amostra if not self.arm.existe(r["id"], r["prefixo"], nome)
                          and c.execute("SELECT 1 FROM blobs WHERE id = %s AND destino = %s", (r["id"], nome)).fetchone()]
            except Exception as e:  # região ou balde fora do ar: aviso (os outros destinos e organizações seguem)
                problemas.append(Problema("destino_indisponivel", "aviso", f"o destino “{nome}” não respondeu: {type(e).__name__}"))
                continue
            if amostra and len(faltam) == len(amostra):
                problemas.append(Problema("destino_sem_objetos", "erro", f"nenhum dos objetos sorteados do destino “{nome}” está nele "
                                          "neste servidor: o diretório, o balde ou o prefixo não é o mesmo dos outros servidores"))
            divergentes = sorted({n["servidor"] for n in outros
                                  if nome in ((n["armazenamento"] or {}).get("destinos") or {})
                                  and _destino_nomeado_comparavel(n["armazenamento"]["destinos"][nome]) != _destino_nomeado_comparavel(meus[nome])})
            if divergentes:
                problemas.append(Problema("destino_divergente", "aviso" if amostra and not faltam else "erro",
                                          f"o destino “{nome}” aqui não é o mesmo dos servidores {', '.join(divergentes)} "
                                          "(tipo, endpoint, região, balde ou prefixo)"))
        return problemas

    def encerrar(self) -> None:
        try:
            with self.banco.conexao() as c:
                c.execute("UPDATE nos SET encerrado_em = now() WHERE id = %s", (self.id,))
        except Exception as e:  # banco fora do ar no desligamento: a linha vira "sem sinal" sozinha
            log.warning("não foi possível marcar o encerramento do nó: %s", e)


def iniciar(no: No, parar: threading.Event, tarefa: Callable[[bool], None] | None = None) -> threading.Thread:
    """Sinal periódico numa thread; no fim, marca o nó como encerrado. `tarefa(fim)` roda depois de cada sinal e no fim."""
    def depois(fim: bool):
        try:
            if tarefa is not None:
                tarefa(fim)
        except Exception as e:
            log.warning("tarefa do sinal: %s", e)

    def laco():
        while not parar.wait(no.sinal_s):
            try:
                no.sinal()
            except Exception as e:  # banco fora do ar: o /pronto já aponta; o estado anterior fica
                log.warning("sinal do servidor sem banco: %s", e)
            depois(False)
        depois(True)
        no.encerrar()

    t = threading.Thread(target=laco, name="autospdf-sinal", daemon=True)
    t.start()
    return t
