"""Autorização no servidor, por objeto e ação, igual para web, API e MCP.

Regras:
  - o dono do documento pode ler, criar versões, compartilhar, revogar e excluir;
  - um compartilhamento ativo (usuário ou equipe, não revogado, não expirado) dá leitura de todas as versões do
    documento (metadados, conteúdo, miniatura e verificações) e, conforme o papel (DOC-09, ADR 52):
    leitor só lê; comentarista também comenta; editor também cria versões novas. Com vários compartilhamentos
    ativos (pessoal e de equipes), vale o papel mais amplo. Compartilhar, renomear, mover e excluir: só o dono;
  - administrador NÃO lê arquivos privados de terceiros: o papel admin governa contas, equipes e
    configurações, não o conteúdo;
  - chaves de API agem em nome do usuário e ficam limitadas aos seus escopos;
  - qualquer negação responde "não encontrado" (não revela a existência do objeto) e é auditada.
A pertença a equipes é lida do banco a cada verificação, sem cache: remover alguém da equipe ou
revogar um compartilhamento vale na próxima requisição.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from .seguranca import ESCOPOS, ESCOPOS_DE_ADMINISTRACAO


class NaoEncontrado(Exception):
    """Objeto inexistente OU acesso negado; a API responde 404 nos dois casos."""

    def __init__(self, acao: str, objeto_tipo: str, objeto_id: object, motivo: str = "negado") -> None:
        super().__init__(f"{objeto_tipo} não encontrado")
        self.acao = acao
        self.objeto_tipo = objeto_tipo
        self.objeto_id = str(objeto_id)
        self.motivo = motivo


class SemPermissao(Exception):
    """Ação de conta (escopo ou papel) não permitida. Responde 403: não envolve objeto alheio."""

    def __init__(self, acao: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.acao = acao
        self.mensagem = mensagem


@dataclass
class Principal:
    usuario_id: uuid.UUID
    papel: str
    tipo: str  # sessao | chave_api
    canal: str  # web | api | mcp
    escopos: frozenset[str] = field(default_factory=frozenset)
    chave_id: uuid.UUID | None = None
    nome: str = ""
    deve_trocar_senha: bool = False  # senha provisória: só pode consultar a conta e trocar a senha
    organizacao_id: uuid.UUID | None = None   # organização da conta (ADR 62)
    org_principal: bool = False               # a conta é da organização principal
    sessao_id: uuid.UUID | None = None        # sessão que autenticou o pedido (contas.acesso_vigente)

    @property
    def admin(self) -> bool:
        """Administração da própria organização: contas, equipes, SCIM e a auditoria do que elas fizeram."""
        return self.papel == "admin" and "admin" in self.escopos

    @property
    def admin_instalacao(self) -> bool:
        """Administração da organização principal: a instalação inteira (políticas, servidores, métricas, auditoria
        completa e as outras organizações)."""
        return self.admin and self.org_principal

    @property
    def ator_tipo(self) -> str:
        return "chave_api" if self.tipo == "chave_api" else "usuario"

    def exigir_escopo(self, escopo: str, acao: str) -> None:
        if escopo not in self.escopos:
            raise SemPermissao(acao, f"Esta credencial não tem a permissão “{ESCOPOS.get(escopo, escopo)}”.")

    def exigir_algum_escopo(self, escopos: tuple[str, ...], acao: str) -> None:
        if not self.escopos.intersection(escopos):
            self.exigir_escopo(escopos[0], acao)

    def exigir_admin(self, acao: str) -> None:
        if not self.admin:
            raise SemPermissao(acao, "Ação restrita a administradores.")

    def exigir_admin_instalacao(self, acao: str) -> None:
        if not self.admin_instalacao:
            raise SemPermissao(acao, "Ação restrita à administração da instalação (organização principal).")


def escopos_da_sessao(papel: str) -> frozenset[str]:
    todos = set(ESCOPOS)
    if papel != "admin":
        todos -= ESCOPOS_DE_ADMINISTRACAO
    return frozenset(todos)


# A validade é conferida pela hora do comando: now() é a hora em que a transação começou, e a montagem de um arquivo grande dura minutos
# (ADR 81). Um acesso que venceu nesse meio-tempo passaria.
_ACESSO_COMPARTILHADO = """
    EXISTS (
        SELECT 1 FROM compartilhamentos c
         WHERE c.documento_id = d.id
           AND c.revogado_em IS NULL
           AND (c.expira_em IS NULL OR c.expira_em > statement_timestamp())
           AND ( (c.tipo = 'usuario' AND c.alvo_usuario_id = %(u)s)
              OR (c.tipo = 'equipe' AND c.alvo_equipe_id IN
                    (SELECT equipe_id FROM membros_equipe WHERE usuario_id = %(u)s)) )
    )
"""
# Condição única de leitura de um documento `d` pelo usuário %(u)s: da mesma organização (ADR 62) e dono ou com
# compartilhamento ativo. A organização vem da própria conta, então quem chama não passa parâmetro novo; os gatilhos do
# banco já impedem compartilhar entre organizações, e isto fecha o caminho de leitura mesmo que um deles falhasse.
MESMA_ORGANIZACAO = "d.organizacao_id = (SELECT organizacao_id FROM usuarios WHERE id = %(u)s)"
PODE_LER = f"({MESMA_ORGANIZACAO} AND (d.dono_id = %(u)s OR {_ACESSO_COMPARTILHADO}))"

PAPEIS = {"leitor": "Leitor", "comentarista": "Comentarista", "editor": "Editor"}
PODE_COMENTAR = frozenset({"dono", "editor", "comentarista"})
PODE_EDITAR = frozenset({"dono", "editor"})
# Papel do usuário %(u)s no documento `d`: 'dono' ou o papel mais amplo entre os compartilhamentos ativos (NULL: nenhum).
MEU_PAPEL = """
    CASE WHEN d.dono_id = %(u)s THEN 'dono' ELSE (
        SELECT c.papel FROM compartilhamentos c
         WHERE c.documento_id = d.id
           AND c.revogado_em IS NULL
           AND (c.expira_em IS NULL OR c.expira_em > statement_timestamp())
           AND ( (c.tipo = 'usuario' AND c.alvo_usuario_id = %(u)s)
              OR (c.tipo = 'equipe' AND c.alvo_equipe_id IN
                    (SELECT equipe_id FROM membros_equipe WHERE usuario_id = %(u)s)) )
         ORDER BY CASE c.papel WHEN 'editor' THEN 3 WHEN 'comentarista' THEN 2 ELSE 1 END DESC
         LIMIT 1) END
"""


def documento_para_leitura(conexao, p: Principal, documento_id: uuid.UUID | str, acao: str = "documento.ler") -> dict:
    p.exigir_escopo("arquivos:ler", acao)
    doc = conexao.execute(
        f"""SELECT d.*, (d.dono_id = %(u)s) AS sou_dono, {MEU_PAPEL} AS meu_papel FROM documentos d
             WHERE d.id = %(d)s AND d.excluido_em IS NULL AND {PODE_LER}""",
        {"d": _uuid(documento_id, acao, "documento"), "u": p.usuario_id},
    ).fetchone()
    if doc is None:
        raise NaoEncontrado(acao, "documento", documento_id)
    return doc


def documento_para_comentar(conexao, p: Principal, documento_id: uuid.UUID | str, acao: str) -> dict:
    """Dono, editor ou comentarista. Quem só lê recebe 403 (o arquivo ele já vê, então não há o que esconder)."""
    doc = documento_para_leitura(conexao, p, documento_id, acao)
    if doc["meu_papel"] not in PODE_COMENTAR:
        raise SemPermissao(acao, "Você recebeu este arquivo como leitor: pode ler e baixar, mas não comentar.")
    return doc


def documento_para_editar(conexao, p: Principal, documento_id: uuid.UUID | str, acao: str) -> dict:
    """Dono ou editor: criar versões novas (as anteriores ficam). Sem acesso: 404; só leitura ou comentário: 403."""
    p.exigir_escopo("arquivos:escrever", acao)
    doc = documento_para_leitura(conexao, p, documento_id, acao)
    if doc["meu_papel"] not in PODE_EDITAR:
        raise SemPermissao(acao, "Só o dono ou quem recebeu o arquivo como editor pode criar versões dele.")
    return doc


def documento_do_dono(conexao, p: Principal, documento_id: uuid.UUID | str, acao: str, escopo: str = "arquivos:escrever") -> dict:
    p.exigir_escopo(escopo, acao)
    doc = conexao.execute(
        "SELECT d.*, true AS sou_dono FROM documentos d WHERE d.id = %s AND d.excluido_em IS NULL AND d.dono_id = %s",
        (_uuid(documento_id, acao, "documento"), p.usuario_id),
    ).fetchone()
    if doc is None:
        raise NaoEncontrado(acao, "documento", documento_id)
    return doc


def versao_para_leitura(conexao, p: Principal, versao_id: uuid.UUID | str, acao: str = "versao.ler") -> dict:
    p.exigir_escopo("arquivos:ler", acao)
    v = conexao.execute(
        f"""SELECT v.*, d.nome AS documento_nome, d.dono_id, (d.dono_id = %(u)s) AS sou_dono, {MEU_PAPEL} AS meu_papel
              FROM versoes v JOIN documentos d ON d.id = v.documento_id
             WHERE v.id = %(v)s AND d.excluido_em IS NULL AND {PODE_LER}""",
        {"v": _uuid(versao_id, acao, "versao"), "u": p.usuario_id},
    ).fetchone()
    if v is None:
        raise NaoEncontrado(acao, "versao", versao_id)
    return v


def principal_do_usuario(conexao, usuario_id: uuid.UUID, canal: str = "automacao", *, escopos: list[str] | None = None,
                         chave_id: uuid.UUID | None = None) -> Principal:
    """Reconstrói o principal de quem pediu um trabalho, para reconferir o acesso na execução. Com `escopos`, vale só o que
    a credencial do pedido podia fazer; com `chave_id`, a chave precisa continuar ativa e dentro do prazo."""
    if chave_id is not None and conexao.execute("""SELECT 1 FROM chaves_api WHERE id = %s AND usuario_id = %s AND revogada_em IS NULL
                                                    AND (expira_em IS NULL OR expira_em > statement_timestamp())""",
                                                (chave_id, usuario_id)).fetchone() is None:
        raise NaoEncontrado("trabalho.executar", "chave_api", chave_id, "chave_revogada")
    u = conexao.execute("""SELECT u.id, u.papel, u.ativo, u.nome, u.organizacao_id, o.principal AS org_principal
                             FROM usuarios u JOIN organizacoes o ON o.id = u.organizacao_id WHERE u.id = %s""", (usuario_id,)).fetchone()
    if u is None or not u["ativo"]:
        raise NaoEncontrado("trabalho.executar", "usuario", usuario_id, "conta_inativa")
    permitidos = escopos_da_sessao(u["papel"])
    if escopos is not None:
        permitidos &= frozenset(escopos)
    return Principal(u["id"], u["papel"], "sessao", canal, permitidos, nome=u["nome"],
                     organizacao_id=u["organizacao_id"], org_principal=u["org_principal"])


def _uuid(valor: uuid.UUID | str, acao: str, tipo: str) -> uuid.UUID:
    if isinstance(valor, uuid.UUID):
        return valor
    try:
        return uuid.UUID(str(valor))
    except ValueError:
        raise NaoEncontrado(acao, tipo, str(valor)[:40], "id_invalido") from None
