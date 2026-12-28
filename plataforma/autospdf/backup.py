"""Cópia de segurança e restauração.

Conteúdo da cópia: as tabelas do banco (COPY em CSV, num único instantâneo REPEATABLE READ), os objetos
já cifrados do armazenamento (do disco ou do S3, ADR 59) e um manifesto com o SHA-256 de cada arquivo. O CHAVEIRO NÃO ENTRA: sem
ele os objetos e as senhas seladas são ilegíveis. Guarde o chaveiro em outro lugar (cofre/mídia
separada) e teste a restauração com os dois juntos.

Sessões de login não entram (depois de restaurar, todos entram de novo).

Organizações (ADR 62): na cópia, os objetos ficam todos em objetos/aa/bb/<id>.bin; o prefixo de cada um (organizacoes/<id>/
para as organizações que não são a principal) está na tabela blobs e é reaplicado na restauração.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

import psycopg

from . import __version__
from .armazenamento import PADRAO, DestinoLocal, copiar_objeto, rel_objeto

FORMATO = "autospdf-backup/1"
# Ordem compatível com as chaves estrangeiras (pais antes dos filhos).
TABELAS = ["organizacoes", "usuarios", "equipes", "membros_equipe", "chaves_api", "configuracoes", "blobs", "documentos", "versoes", "envios", "envio_partes",
           "derivacoes", "compartilhamentos", "verificacoes_tarja", "trabalhos", "auditoria", "conexoes_nextcloud",
           "certificados", "automacoes", "pastas", "comentarios", "auditoria_exportacoes", "auditoria_ancoras", "conexoes_nuvem", "pedidos_assinatura",
           "pedido_signatarios", "envios_celular", "envio_celular_documentos", "identidades_sso", "tokens_scim",
           "token_certificados", "token_autorizacoes", "icp_raizes", "icp_autoridades", "icp_lcrs"]
# Fora da cópia: sessões e o que dura minutos ou descreve os servidores no ar.
FORA_DA_COPIA = {"sessoes", "autorizacoes_nuvem", "ia_propostas", "fluxos_sso", "bilhetes_sso", "assercoes_sso", "falhas_senha", "nos",
                 "transferencias", "notificacoes",   # restaurada em outra máquina, a fila mandaria e-mails de verdade
                 "conjunto", "esquema_migracoes", "icp_propostas",
                 "assinaturas_do_celular"}   # a rubrica em trânsito não é guardada (ADR 25)


# Tabelas criadas por migrações posteriores à primeira entrega: uma cópia antiga pode não tê-las.
OPCIONAIS = {"organizacoes", "envios", "envio_partes", "conexoes_nextcloud", "certificados", "automacoes", "pastas", "comentarios", "auditoria_exportacoes", "auditoria_ancoras",
             "conexoes_nuvem", "pedidos_assinatura", "pedido_signatarios", "envios_celular", "envio_celular_documentos", "identidades_sso", "tokens_scim",
             "token_certificados", "token_autorizacoes", "icp_raizes", "icp_autoridades", "icp_lcrs"}
_CONSULTA_ORDENADA = {"comentarios": "(SELECT * FROM comentarios ORDER BY criado_em, id)"}


class ErroBackup(Exception):
    pass


def _sha256(caminho: Path) -> str:
    h = hashlib.sha256()
    with open(caminho, "rb") as f:
        for bloco in iter(lambda: f.read(1024 * 1024), b""):
            h.update(bloco)
    return h.hexdigest()


_REL_OBJETO = re.compile(r"objetos/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{32}\.bin")


def _validar_rel(rel: str) -> bool:
    """Só caminhos no formato exato de objeto chegam ao destino (disco ou S3), mesmo vindos de um manifesto conferido."""
    if not _REL_OBJETO.fullmatch(rel):
        return False
    h = rel.rsplit("/", 1)[1][:32]
    return rel == rel_objeto(uuid.UUID(h))


def _destino(objetos):
    return DestinoLocal(objetos) if isinstance(objetos, (str, Path)) else objetos


def _destinos(objetos) -> dict:
    """{nome: destino}: um destino só (ou um diretório) vale como o padrão; residência (ADR 63) passa todos os nomeados."""
    if isinstance(objetos, dict):
        return {n: _destino(d) for n, d in objetos.items()}
    return {PADRAO: _destino(objetos)}


def _destinos_da_copia(origem: Path) -> set[str]:
    """Destinos usados pelos objetos e pelas organizações de uma cópia (cópias anteriores à residência: só o padrão)."""
    usados: set[str] = set()
    for tabela in ("blobs", "organizacoes"):
        arq = origem / "banco" / f"{tabela}.csv"
        if not arq.is_file():
            continue
        with open(arq, encoding="utf-8", newline="") as f:
            linhas = csv.DictReader(f)
            com_destino = "destino" in (linhas.fieldnames or [])
            usados |= {lin["destino"] if com_destino else PADRAO for lin in linhas}
    return usados


def fazer_backup(url_banco: str, objetos, destino: Path) -> dict:
    """`objetos` é o diretório de dados (disco), um destino de armazenamento (DestinoLocal ou DestinoS3) ou, com destinos
    nomeados (ADR 63), um dicionário {nome: destino} com todos eles."""
    origens = _destinos(objetos)
    if destino.exists() and any(destino.iterdir()):
        raise ErroBackup(f"o destino já existe e não está vazio: {destino}")
    (destino / "banco").mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(destino, 0o700)
    except OSError:
        pass
    linhas: dict[str, int] = {}
    with psycopg.connect(url_banco) as c:
        c.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        c.read_only = True
        migracoes = [r[0] for r in c.execute("SELECT versao FROM esquema_migracoes ORDER BY versao").fetchall()]
        for t in TABELAS:
            consulta = _CONSULTA_ORDENADA.get(t, t)  # pais antes de filhos quando a tabela referencia a si mesma
            with open(destino / "banco" / f"{t}.csv", "wb") as f, c.cursor().copy(
                    f"COPY {consulta} TO STDOUT WITH (FORMAT csv, HEADER true)") as cp:
                for bloco in cp:
                    f.write(bloco)
            linhas[t] = c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        blobs = [(str(r[0]), r[1], r[2]) for r in c.execute("SELECT id, prefixo, destino FROM blobs ORDER BY id").fetchall()]
    faltam = sorted({d for _, _, d in blobs} - set(origens))
    if faltam:
        raise ErroBackup(f"há objetos nos destinos {', '.join(faltam)}, que não estão configurados aqui (AUTOSPDF_DESTINOS_ARQUIVO)")
    ausentes, copia = [], DestinoLocal(destino)
    for oid, prefixo, nome_destino in blobs:
        rel = rel_objeto(oid)
        try:
            copiar_objeto(origens[nome_destino], prefixo + rel, copia, rel)
        except FileNotFoundError:
            ausentes.append(oid)
    if ausentes:
        raise ErroBackup(f"{len(ausentes)} objeto(s) referenciado(s) no banco não existem no armazenamento; cópia incompleta")
    arquivos = {str(p.relative_to(destino)).replace(os.sep, "/"): _sha256(p)
                for p in sorted(destino.rglob("*")) if p.is_file()}
    manifesto = {"formato": FORMATO, "criado_em": datetime.now(timezone.utc).isoformat(), "versao_app": __version__,
                 "migracoes": migracoes, "tabelas": linhas, "objetos": len(blobs), "arquivos": arquivos,
                 "chaveiro": "não incluído: restaure o arquivo de chaves separadamente"}
    (destino / "manifesto.json").write_text(json.dumps(manifesto, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"destino": str(destino), "tabelas": linhas, "objetos": len(blobs), "arquivos": len(arquivos)}


# Colunas acrescentadas por migrações cujo valor, numa cópia feita antes delas, depende de outras colunas da linha
# (o padrão da coluna não basta). Cada entrada é o ajuste que a própria migração fez nas linhas que já existiam.
AJUSTES_COPIA_ANTIGA = {
    ("compartilhamentos", "papel"): "UPDATE {tabela} SET papel = 'leitor' WHERE tipo = 'link'",  # migração 011
}

def conferir_copia(origem: Path) -> dict:
    try:
        manifesto = json.loads((origem / "manifesto.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ErroBackup("manifesto ausente ou ilegível") from e
    if manifesto.get("formato") != FORMATO:
        raise ErroBackup(f"formato de cópia não suportado: {manifesto.get('formato')}")
    for rel, sha in manifesto["arquivos"].items():
        p = (origem / rel).resolve()
        if origem.resolve() not in p.parents or not p.is_file() or _sha256(p) != sha:
            raise ErroBackup(f"arquivo ausente ou alterado na cópia: {rel}")
    return manifesto


def restaurar(url_banco: str, objetos, origem: Path, limpar_instalacao_nova: bool = False) -> dict:
    """Restaura numa instalação vazia; os objetos vão para `objetos` (diretório de dados ou destino de armazenamento). Com limpar_instalacao_nova, aceita a instalação recém-iniciada
    (só o administrador inicial, nenhum documento) e recria o esquema antes de carregar."""
    from . import db

    manifesto = conferir_copia(origem)
    estranhos = [rel for rel in manifesto["arquivos"] if rel.startswith("objetos/") and not _validar_rel(rel)]
    if estranhos:
        raise ErroBackup(f"caminho de objeto inválido na cópia: {estranhos[0]}")
    destinos = _destinos(objetos)
    faltam = sorted(_destinos_da_copia(origem) - set(destinos))
    if faltam:
        raise ErroBackup(f"a cópia tem objetos nos destinos {', '.join(faltam)}; configure-os (AUTOSPDF_DESTINOS_ARQUIVO) antes de restaurar")
    disponiveis = {f.name.removesuffix(".sql") for f in resources.files("autospdf.migracoes").iterdir() if f.name.endswith(".sql")}
    if not set(manifesto["migracoes"]) <= disponiveis:
        raise ErroBackup("a cópia é de uma versão mais nova da plataforma; atualize antes de restaurar")
    db.migrar(url_banco)
    with psycopg.connect(url_banco, autocommit=True) as c:
        docs = c.execute("SELECT count(*) FROM documentos").fetchone()[0]
        usuarios = c.execute("SELECT count(*) FROM usuarios").fetchone()[0]
        audit = c.execute("SELECT count(*) FROM auditoria").fetchone()[0]
        if docs or usuarios > 1:
            raise ErroBackup("o banco de destino já tem dados; a restauração só é feita numa instalação vazia")
        if usuarios or audit:
            if not limpar_instalacao_nova:
                raise ErroBackup("a instalação de destino já foi iniciada (administrador inicial); "
                                 "use --limpar-instalacao-nova para recriar o banco vazio antes de restaurar")
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
    db.migrar(url_banco)
    with psycopg.connect(url_banco) as c:
        if (origem / "banco" / "organizacoes.csv").is_file():
            # a migração criou uma organização principal nova; a da cópia (com o mesmo id de antes) toma o lugar dela
            c.execute("DELETE FROM organizacoes")
        for t in TABELAS:
            arq = origem / "banco" / f"{t}.csv"
            if not arq.is_file():
                if t in OPCIONAIS:
                    continue
                raise ErroBackup(f"tabela ausente na cópia: {t}")
            with open(arq, "rb") as f:
                # Colunas pelo cabeçalho da cópia, não pela posição: uma cópia feita antes de uma migração que acrescentou
                # colunas restaura com os valores padrão delas.
                colunas = next(csv.reader([f.readline().decode("utf-8")]), [])
                if not colunas or not all(re.fullmatch(r"[a-z_][a-z0-9_]*", x) for x in colunas):
                    raise ErroBackup(f"cabeçalho inválido na tabela {t}")
                # Coluna nova cujo valor depende de outras da mesma linha: a cópia antiga passa por uma tabela temporária
                # sem as restrições, recebe o valor que a migração daria e só então vai para a tabela de verdade.
                ajustes = [sql for (tab, col), sql in AJUSTES_COPIA_ANTIGA.items() if tab == t and col not in colunas]
                alvo = f"_restaura_{t}" if ajustes else t
                if ajustes:
                    c.execute(f"CREATE TEMP TABLE {alvo} (LIKE {t} INCLUDING DEFAULTS)")
                with c.cursor().copy(f"COPY {alvo} ({', '.join(colunas)}) FROM STDIN WITH (FORMAT csv)") as cp:
                    for bloco in iter(lambda: f.read(1024 * 1024), b""):
                        cp.write(bloco)
                if ajustes:
                    for sql in ajustes:
                        c.execute(sql.format(tabela=alvo))
                    c.execute(f"INSERT INTO {t} SELECT * FROM {alvo}")
                    c.execute(f"DROP TABLE {alvo}")
        for t in ("auditoria", "auditoria_exportacoes", "auditoria_ancoras"):
            c.execute(f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), COALESCE(max(id), 1), max(id) IS NOT NULL) FROM {t}")
        c.commit()
    with psycopg.connect(url_banco) as c:
        lugares = {r[0].hex: (r[1], r[2]) for r in c.execute("SELECT id, prefixo, destino FROM blobs").fetchall()}
    copiados = 0
    for rel in manifesto["arquivos"]:
        if not rel.startswith("objetos/"):
            continue
        prefixo, nome_destino = lugares.get(rel.rsplit("/", 1)[1][:32], ("", PADRAO))
        destino_objetos = destinos[nome_destino]
        if not destino_objetos.existe(prefixo + rel):
            copiar_objeto(DestinoLocal(origem), rel, destino_objetos, prefixo + rel)
            copiados += 1
    return {"tabelas": manifesto["tabelas"], "objetos_copiados": copiados}


def conferir_restauracao(banco, arm) -> dict:
    """Lê e decifra todos os objetos (confere a etiqueta GCM e o SHA-256) e a cadeia da auditoria."""
    from . import auditoria

    with banco.conexao() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM blobs").fetchall()]
        for oid in ids:
            arm.abrir(arm.registro(c, oid)).fechar()   # em blocos: abrir confere tudo
        cadeia = auditoria.verificar_cadeia(c)
    return {"objetos_conferidos": len(ids), "auditoria": cadeia}
