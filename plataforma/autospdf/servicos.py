"""Regras de documentos e versões compartilhadas pela API e pelos trabalhadores da fila."""

from __future__ import annotations

import base64
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime

from . import pdf_util
from .armazenamento import Armazenamento, Objeto
from .autorizacao import MEU_PAPEL, PODE_LER, Principal

# Além dos caracteres reservados e de controle, os que mudam a direção do texto: "contrato<RLO>fdp.exe" apareceria como
# "contratoexe.pdf". O unificador de emojis (U+200D) continua permitido.
_PROIBIDOS = re.compile('[\x00-\x1f\x7f-\x9f/\\\\:*?"<>|\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]')


def nome_seguro(nome: str | None, padrao: str = "documento.pdf") -> str:
    """Nome de exibição: sem diretórios, caracteres de controle ou reservados; termina em .pdf."""
    nome = unicodedata.normalize("NFC", (nome or "").strip())
    nome = nome.replace("\\", "/").rsplit("/", 1)[-1]
    nome = _PROIBIDOS.sub("_", nome).strip(" .")
    if not nome:
        nome = padrao
    if not nome.lower().endswith(".pdf"):
        nome += ".pdf"
    if len(nome) > 200:
        nome = nome[:196] + ".pdf"
    return nome


def nome_seguro_arquivo(nome: str | None, padrao: str = "resultado") -> str:
    """Como nome_seguro, mas mantém a extensão que o servidor escolheu (resultados que não são PDF)."""
    nome = unicodedata.normalize("NFC", (nome or "").strip())
    nome = nome.replace("\\", "/").rsplit("/", 1)[-1]
    nome = _PROIBIDOS.sub("_", nome).strip(" .") or padrao
    if len(nome) > 200:
        base, _, ext = nome.rpartition(".")
        nome = (base[:190] + "." + ext[:8]) if base else nome[:200]
    return nome


def pasta_segura(pasta: str | None) -> str:
    """Caminho lógico de pasta: separa por "/" ANTES de limpar cada nome (senão a raiz virava "/_"), sem "." nem "..",
    no máximo 20 níveis de até 100 caracteres."""
    partes = (pasta or "/").replace("\\", "/").split("/")
    limpas = [y for y in (_PROIBIDOS.sub("_", unicodedata.normalize("NFC", x)).strip(" .")[:100] for x in partes) if y][:20]
    return ("/" + "/".join(limpas))[:500]


@dataclass(frozen=True)
class Gravado:
    """Conteúdo que já está no armazenamento (o arquivo montado de um envio em partes) e o que se sabe dele."""
    objeto: Objeto
    paginas: int | None
    assinado: bool


def _gravar(conexao, arm: Armazenamento, documento_id: uuid.UUID, dados: bytes) -> Gravado:
    org = conexao.execute("SELECT organizacao_id FROM documentos WHERE id = %s", (documento_id,)).fetchone()["organizacao_id"]
    # objeto na organização do documento (ADR 62): chave, prefixo e cota dela
    return Gravado(arm.gravar(conexao, dados, org), pdf_util.contar_paginas(dados), pdf_util.parece_assinado(dados))


def _inserir_versao(conexao, arm: Armazenamento, documento_id: uuid.UUID, dados: bytes | Gravado, *, origem: str,
                    criado_por: uuid.UUID, trabalho_id: uuid.UUID | None) -> dict:
    g = dados if isinstance(dados, Gravado) else _gravar(conexao, arm, documento_id, dados)
    numero = conexao.execute(
        "SELECT coalesce(max(numero), 0) + 1 AS n FROM versoes WHERE documento_id = %s", (documento_id,)
    ).fetchone()["n"]
    vid = uuid.uuid4()
    return conexao.execute(
        """INSERT INTO versoes (id, documento_id, numero, blob_id, sha256, tamanho, paginas, assinado, origem, trabalho_id, criado_por)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (vid, documento_id, numero, g.objeto.id, g.objeto.sha256, g.objeto.tamanho, g.paginas, g.assinado, origem, trabalho_id, criado_por),
    ).fetchone()


def criar_documento(conexao, arm: Armazenamento, *, dono_id: uuid.UUID, nome: str, pasta: str, dados: bytes | Gravado,
                    origem: str = "envio", trabalho_id: uuid.UUID | None = None) -> tuple[dict, dict]:
    did = uuid.uuid4()
    doc = conexao.execute(
        "INSERT INTO documentos (id, dono_id, pasta, nome) VALUES (%s, %s, %s, %s) RETURNING *",
        (did, dono_id, pasta_segura(pasta), nome_seguro(nome)),
    ).fetchone()
    versao = _inserir_versao(conexao, arm, did, dados, origem=origem, criado_por=dono_id, trabalho_id=trabalho_id)
    return doc, versao


def nova_versao(conexao, arm: Armazenamento, *, documento_id: uuid.UUID, dados: bytes | Gravado, criado_por: uuid.UUID,
                origem: str = "envio", trabalho_id: uuid.UUID | None = None) -> dict:
    # Trava a linha do documento para numerar versões sem corrida.
    conexao.execute("SELECT id FROM documentos WHERE id = %s FOR UPDATE", (documento_id,))
    return _inserir_versao(conexao, arm, documento_id, dados, origem=origem, criado_por=criado_por, trabalho_id=trabalho_id)


# ------------------------------------------------------------------ listagem
MAX_PAGINA = 500  # documentos por resposta
_ACENTOS = "[\u0300-\u036f]"  # marcas que o NFD separa da letra: agudo, til, cedilha…


def _sem_acentos(expressao: str) -> str:
    """SQL que reduz um texto à forma de busca: sem acentos nem cedilha e em minúsculas. Usa só funções nativas do
    PostgreSQL, sem a extensão `unaccent`, que exigiria permissão a mais no banco."""
    return f"lower(regexp_replace(normalize({expressao}, NFD), %(acentos)s::text, '', 'g'))"


class CursorInvalido(ValueError):
    codigo = "cursor_invalido"
    mensagem = "A posição informada para continuar a lista não é válida. Recomece a listagem."


def _cursor(d: dict) -> str:
    return base64.urlsafe_b64encode(f"{d['criado_em'].isoformat()}|{d['id']}".encode()).decode().rstrip("=")


def _ler_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        em, _, did = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("ascii").partition("|")
        data = datetime.fromisoformat(em)
        if data.tzinfo is None:
            raise ValueError("data sem fuso")
        return data, uuid.UUID(did)
    except ValueError:
        raise CursorInvalido(CursorInvalido.mensagem) from None


def listar_documentos(conexao, p: Principal, *, escopo: str = "todos", nome: str = "", pasta: str | None = None,
                      dono_id: uuid.UUID | None = None, documentos: list[uuid.UUID] | None = None, versoes: list[uuid.UUID] | None = None,
                      cursor: str | None = None, limite: int = MAX_PAGINA) -> tuple[list[dict], int, str | None]:
    """Uma página dos documentos que `p` pode ler, do mais novo para o mais antigo, com o total do filtro e o cursor da
    página seguinte (None no fim). A autorização entra na própria consulta: nem o total conta o que a conta não lê.
    O cursor aponta para (criado_em, id) do último item, então criar ou excluir arquivos não desloca as páginas.
    `nome` procura um trecho, sem diferenciar maiúsculas nem acentos; `pasta` inclui as subpastas."""
    cond = ["d.excluido_em IS NULL", PODE_LER]
    params: dict = {"u": p.usuario_id, "limite": limite + 1}
    if escopo == "meus":
        cond.append("d.dono_id = %(u)s")
    elif escopo == "compartilhados":
        cond.append("d.dono_id <> %(u)s")
    if nome := nome.strip():
        cond.append(f"strpos({_sem_acentos('d.nome')}, {_sem_acentos('%(nome)s::text')}) > 0")
        params |= {"nome": nome, "acentos": _ACENTOS}
    if (caminho := pasta_segura(pasta)) != "/":
        cond.append("(d.pasta = %(pasta)s::text OR starts_with(d.pasta, %(pasta)s::text || '/'))")
        params["pasta"] = caminho
    if dono_id is not None:
        cond.append("d.dono_id = %(dono)s")
        params["dono"] = dono_id
    if documentos is not None:
        cond.append("d.id = ANY(%(ids)s::uuid[])")
        params["ids"] = documentos
    if versoes is not None:
        cond.append("d.id IN (SELECT v.documento_id FROM versoes v WHERE v.id = ANY(%(versoes)s::uuid[]))")
        params["versoes"] = versoes
    onde = " AND ".join(cond)
    total = conexao.execute(f"SELECT count(*) AS n FROM documentos d WHERE {onde}", params).fetchone()["n"]
    if cursor is not None:
        params["em"], params["id"] = _ler_cursor(cursor)
        onde += " AND (d.criado_em, d.id) < (%(em)s, %(id)s)"
    docs = conexao.execute(
        f"""SELECT d.id, d.nome, d.pasta, d.dono_id, d.criado_em, u.nome AS dono_nome, (d.dono_id = %(u)s) AS sou_dono,
                   {MEU_PAPEL} AS meu_papel
              FROM documentos d JOIN usuarios u ON u.id = d.dono_id
             WHERE {onde} ORDER BY d.criado_em DESC, d.id DESC LIMIT %(limite)s""", params).fetchall()
    tem_mais = len(docs) > limite
    docs = docs[:limite]
    return docs, total, _cursor(docs[-1]) if tem_mais else None


def resumo_documentos(conexao, p: Principal) -> dict:
    """Contagens do acervo inteiro que `p` pode ler: pastas dos próprios documentos e quem compartilhou os demais."""
    pastas = conexao.execute(
        "SELECT d.pasta, count(*) AS n FROM documentos d WHERE d.excluido_em IS NULL AND d.dono_id = %s GROUP BY d.pasta ORDER BY d.pasta",
        (p.usuario_id,)).fetchall()
    donos = conexao.execute(
        f"""SELECT u.id, u.nome, count(*) AS n FROM documentos d JOIN usuarios u ON u.id = d.dono_id
             WHERE d.excluido_em IS NULL AND d.dono_id <> %(u)s AND {PODE_LER} GROUP BY u.id, u.nome ORDER BY u.nome, u.id""",
        {"u": p.usuario_id}).fetchall()
    return {"meus": sum(x["n"] for x in pastas), "compartilhados": sum(x["n"] for x in donos),
            "pastas": [{"pasta": x["pasta"], "arquivos": x["n"]} for x in pastas],
            "donos": [{"id": str(x["id"]), "nome": x["nome"], "arquivos": x["n"]} for x in donos]}


def versao_atual(conexao, documento_id: uuid.UUID) -> dict | None:
    return conexao.execute(
        "SELECT * FROM versoes WHERE documento_id = %s ORDER BY numero DESC LIMIT 1", (documento_id,)
    ).fetchone()


def versao_publica(conexao, v: dict) -> dict:
    return {"id": str(v["id"]), "numero": v["numero"], "sha256": v["sha256"], "tamanho": v["tamanho"], "paginas": v["paginas"],
            "assinado": v["assinado"], "origem": v["origem"], "criado_em": v["criado_em"].isoformat(),
            "verificacao": verificacao_publica(verificacao_vigente(conexao, v))}


def verificacao_publica(ver: dict | None) -> dict | None:
    if ver is None:
        return None
    return {"id": str(ver["id"]), "estado": ver["estado"], "achados": ver["achados"], "motivo": ver["motivo"],
            "ferramenta": ver["ferramenta"], "em": ver["criado_em"].isoformat()}


def verificacao_vigente(conexao, versao: dict) -> dict | None:
    """Última verificação de tarjas feita sobre o conteúdo exato (sha256) desta versão."""
    return conexao.execute(
        """SELECT id, estado, achados, motivo, ferramenta, criado_em FROM verificacoes_tarja
            WHERE versao_id = %s AND sha256 = %s ORDER BY criado_em DESC LIMIT 1""",
        (versao["id"], versao["sha256"]),
    ).fetchone()
