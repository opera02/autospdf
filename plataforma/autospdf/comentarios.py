"""Comentários por documento (DOC-07): revisão conjunta entre quem tem acesso ao arquivo.

- ler e comentar exigem acesso de leitura ao documento (dono ou compartilhamento vigente); quem perde o acesso
  deixa de ver e de comentar, e os comentários que escreveu continuam visíveis para os demais;
- o texto fica selado no chaveiro (contexto por comentário) e nunca vai para a auditoria;
- resolver: o dono do documento ou o autor do comentário; excluir: o autor, ou o dono do documento (moderação).
"""
from __future__ import annotations

import uuid

MAX_TEXTO = 4000


class ErroComentario(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int = 422) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem, self.status = codigo, mensagem, status


def _ctx(cid: uuid.UUID) -> str:
    return f"comentario:{cid}"


def criar(c, chaveiro, *, documento: dict, autor_id: uuid.UUID, texto: str, versao_id: str | None, pagina: int | None,
          resposta_a: str | None) -> dict:
    texto = (texto or "").strip()
    if not 1 <= len(texto) <= MAX_TEXTO:
        raise ErroComentario("texto_invalido", f"Escreva de 1 a {MAX_TEXTO} caracteres.")
    vid = None
    if versao_id is not None:
        v = c.execute("SELECT id, paginas FROM versoes WHERE id::text = %s AND documento_id = %s",
                      (str(versao_id), documento["id"])).fetchone()
        if v is None:
            raise ErroComentario("versao_invalida", "A versão indicada não é deste documento.")
        vid = v["id"]
        if pagina is not None and v["paginas"] and pagina > v["paginas"]:
            raise ErroComentario("pagina_invalida", f"A versão tem {v['paginas']} página(s).")
    if pagina is not None and pagina < 1:
        raise ErroComentario("pagina_invalida", "A página começa em 1.")
    pai = None
    if resposta_a is not None:
        pai = c.execute("SELECT id, resposta_a FROM comentarios WHERE id::text = %s AND documento_id = %s AND excluido_em IS NULL",
                        (str(resposta_a), documento["id"])).fetchone()
        if pai is None:
            raise ErroComentario("comentario_inexistente", "O comentário respondido não existe neste documento.")
        if pai["resposta_a"] is not None:  # respostas ficam num só nível, presas ao comentário original
            pai = {"id": pai["resposta_a"]}
    cid = uuid.uuid4()
    return c.execute(
        """INSERT INTO comentarios (id, documento_id, versao_id, pagina, resposta_a, autor_id, texto_selado)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (cid, documento["id"], vid, pagina, pai["id"] if pai else None, autor_id, chaveiro.selar(texto, _ctx(cid))),
    ).fetchone()


def listar(c, documento_id: uuid.UUID) -> list[dict]:
    return c.execute(
        """SELECT k.*, u.nome AS autor_nome, r.nome AS resolvido_por_nome FROM comentarios k
             JOIN usuarios u ON u.id = k.autor_id LEFT JOIN usuarios r ON r.id = k.resolvido_por
            WHERE k.documento_id = %s AND k.excluido_em IS NULL ORDER BY k.criado_em, k.id""", (documento_id,)).fetchall()


def publico(chaveiro, k: dict, *, usuario_id: uuid.UUID, sou_dono: bool) -> dict:
    meu = k["autor_id"] == usuario_id
    return {
        "id": str(k["id"]), "texto": chaveiro.abrir(k["texto_selado"], _ctx(k["id"])),
        "autor": {"id": str(k["autor_id"]), "nome": k.get("autor_nome")}, "versao_id": str(k["versao_id"]) if k["versao_id"] else None,
        "pagina": k["pagina"], "resposta_a": str(k["resposta_a"]) if k["resposta_a"] else None, "criado_em": k["criado_em"].isoformat(),
        "resolvido_em": k["resolvido_em"].isoformat() if k["resolvido_em"] else None,
        "resolvido_por": k.get("resolvido_por_nome") if k["resolvido_em"] else None,
        "pode_resolver": k["resposta_a"] is None and (meu or sou_dono), "pode_excluir": meu or sou_dono,
    }


def obter(c, comentario_id: str) -> dict | None:
    try:
        cid = uuid.UUID(str(comentario_id))
    except ValueError:
        return None
    return c.execute("SELECT * FROM comentarios WHERE id = %s AND excluido_em IS NULL", (cid,)).fetchone()
