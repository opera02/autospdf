"""Envio de um arquivo em partes, para PDFs maiores que o limite de um pedido (ADR 79).

Um proxy na frente da instalação pode recusar pedidos acima de um tamanho que não depende do AutosPDF. Aqui o arquivo chega em
partes, e só a parte que falhou é repetida. Cada parte é um objeto cifrado do armazenamento, igual aos outros: conta na cota,
sobrevive a um reinício e vale em qualquer servidor do conjunto. A montagem lê as partes em blocos e nunca tem o arquivo inteiro
na memória."""

from __future__ import annotations

import hashlib
import shutil
import uuid

from . import memoria
from .armazenamento import Armazenamento, Conteudo, CotaExcedida

MB = 1024 * 1024
PARTE = 50 * MB          # nunca maior que o limite de um pedido
MAX_ABERTOS = 3          # envios ao mesmo tempo, por pessoa
ABANDONADO_H = 2         # sem nenhuma parte nova por este tempo, o envio pode ser apagado
MONTAGEM_MIN = 15        # depois disso, uma montagem que não terminou pode recomeçar
ESPERA_S = 15            # quanto o pedido de conclusão espera pela montagem antes de responder "montando"
FOLGA_DISCO = 256 * MB
_ABANDONADO = f"atualizado_em < now() - interval '{ABANDONADO_H} hours' AND (montagem_ate IS NULL OR montagem_ate < now())"


class ErroEnvio(Exception):
    def __init__(self, status: int, codigo: str, mensagem: str, **extra) -> None:
        super().__init__(mensagem)
        self.status, self.codigo, self.mensagem, self.extra = status, codigo, mensagem, extra


def _nao_ha() -> ErroEnvio:
    return ErroEnvio(404, "nao_encontrado", "Este envio não existe mais. Comece de novo.")


def total_de_partes(reg: dict) -> int:
    return -(-reg["tamanho"] // reg["parte_bytes"])


def _tamanho_da_parte(reg: dict, numero: int) -> int:
    return min(reg["parte_bytes"], reg["tamanho"] - (numero - 1) * reg["parte_bytes"])


def abrir(banco, arm: Armazenamento, config, *, usuario_id: uuid.UUID, organizacao_id: uuid.UUID, nome: str, pasta: str, tamanho: int,
          documento_id: uuid.UUID | None) -> dict:
    if tamanho > config.max_arquivo_bytes:
        raise ErroEnvio(413, "arquivo_grande", f"O arquivo excede o limite de {config.max_arquivo_bytes // MB} MB.")
    with banco.conexao() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("envios",))   # os dois limites abaixo são somas
        velhos = c.execute(f"SELECT id FROM envios WHERE usuario_id = %s AND {_ABANDONADO}", (usuario_id,)).fetchall()
        apagar = [o for v in velhos for o in descartar(c, v["id"])]
        abertos = c.execute("""SELECT count(*) FILTER (WHERE usuario_id = %s) AS meus, coalesce(sum(tamanho), 0) AS bytes FROM envios
                                WHERE estado IN ('recebendo', 'montando')""", (usuario_id,)).fetchone()
        if abertos["meus"] >= MAX_ABERTOS:
            raise ErroEnvio(409, "envios_abertos", f"Você já tem {MAX_ABERTOS} envios de arquivos grandes em andamento. Espere um deles terminar.")
        if abertos["bytes"] and abertos["bytes"] + tamanho > config.disco_temporario_mb * MB:
            raise memoria.Ocupado
        org = c.execute("""SELECT o.cota_bytes, o.destino, (SELECT coalesce(sum(b.tamanho), 0) FROM blobs b WHERE b.organizacao_id = o.id) AS uso
                             FROM organizacoes o WHERE o.id = %s""", (organizacao_id,)).fetchone()
        if org["cota_bytes"] is not None and org["uso"] + tamanho > org["cota_bytes"]:
            raise CotaExcedida(org["cota_bytes"], int(org["uso"]), tamanho)
        destino = arm.no_destino(org["destino"])
        if destino.tipo == "local" and shutil.disk_usage(destino.raiz).free < 2 * tamanho + FOLGA_DISCO:   # as partes e o arquivo montado
            raise ErroEnvio(507, "sem_espaco", "O servidor está sem espaço em disco para um arquivo deste tamanho. Avise a administração.")
        reg = c.execute("""INSERT INTO envios (id, usuario_id, documento_id, nome, pasta, tamanho, parte_bytes) VALUES (%s, %s, %s, %s, %s, %s, %s)
                           RETURNING *""", (uuid.uuid4(), usuario_id, documento_id, nome, pasta, tamanho, min(PARTE, config.max_upload_bytes))).fetchone()
    _apagar(arm, apagar)
    return reg


def obter(c, usuario_id: uuid.UUID, envio_id: str, *, travar: bool = False) -> dict:
    reg = c.execute("SELECT *, estado = 'montando' AND montagem_ate < now() AS parada FROM envios WHERE id::text = %s AND usuario_id = %s"
                    + (" FOR UPDATE" if travar else ""), (envio_id, usuario_id)).fetchone()
    if reg is None:
        raise _nao_ha()
    return reg


def publico(c, reg: dict) -> dict:
    partes = c.execute("""SELECT p.numero, b.tamanho, b.sha256 FROM envio_partes p JOIN blobs b ON b.id = p.blob_id WHERE p.envio_id = %s
                          ORDER BY p.numero""", (reg["id"],)).fetchall()
    return {"id": str(reg["id"]), "nome": reg["nome"], "tamanho": reg["tamanho"], "parte_bytes": reg["parte_bytes"], "partes": total_de_partes(reg),
            "recebidas": [dict(p) for p in partes], "estado": "recebendo" if reg.get("parada") else reg["estado"], "resultado": reg["resultado"],
            "erro": {"codigo": reg["erro_codigo"], "mensagem": reg["erro_mensagem"]} if reg["erro_codigo"] else None}


def receber(banco, arm: Armazenamento, *, usuario_id: uuid.UUID, organizacao_id: uuid.UUID, envio_id: str, numero: int, dados: bytes, sha256: str) -> dict:
    """Guarda a parte. Mandar a mesma de novo troca a anterior."""
    with banco.conexao() as c:
        reg = obter(c, usuario_id, envio_id)
    if not 1 <= numero <= total_de_partes(reg):
        raise ErroEnvio(404, "parte_inexistente", f"Este envio tem {total_de_partes(reg)} partes.")
    if len(dados) != _tamanho_da_parte(reg, numero):
        raise ErroEnvio(422, "parte_tamanho", f"A parte {numero} chegou com outro tamanho. Envie-a de novo.")
    if hashlib.sha256(dados).hexdigest() != sha256.strip().lower():
        raise ErroEnvio(422, "parte_corrompida", f"A parte {numero} chegou diferente do que saiu do seu computador. Envie-a de novo.")
    novo = None
    try:
        with banco.conexao() as c:
            novo = arm.gravar(c, dados, organizacao_id)
            if obter(c, usuario_id, envio_id, travar=True)["estado"] != "recebendo":   # a trava vem depois da gravação, que demora
                raise ErroEnvio(409, "envio_encerrado", "Este envio não recebe mais partes.")
            antiga = _soltar(c, reg["id"], numero)
            c.execute("INSERT INTO envio_partes (envio_id, numero, blob_id) VALUES (%s, %s, %s)", (reg["id"], numero, novo.id))
            c.execute("UPDATE envios SET atualizado_em = now() WHERE id = %s", (reg["id"],))
    except BaseException:
        if novo is not None:
            arm.remover_arquivo(novo.id, novo.prefixo, novo.destino)
        raise
    _apagar(arm, antiga)
    return {"numero": numero, "tamanho": len(dados), "sha256": novo.sha256}


def comecar_montagem(c, usuario_id: uuid.UUID, envio_id: str) -> bool:
    """Toma o envio para montar. False: já terminou ou já está sendo montado."""
    reg = obter(c, usuario_id, envio_id, travar=True)
    if reg["estado"] in ("concluido", "falhou") or (reg["estado"] == "montando" and not reg["parada"]):
        return False
    tem = {r["numero"] for r in c.execute("SELECT numero FROM envio_partes WHERE envio_id = %s", (reg["id"],)).fetchall()}
    faltam = [n for n in range(1, total_de_partes(reg) + 1) if n not in tem]
    if faltam:
        raise ErroEnvio(409, "faltam_partes", "Ainda faltam partes deste arquivo.", faltam=faltam[:1000])
    c.execute(f"""UPDATE envios SET estado = 'montando', montagem_ate = now() + interval '{MONTAGEM_MIN} minutes', atualizado_em = now(),
                         erro_codigo = NULL, erro_mensagem = NULL WHERE id = %s""", (reg["id"],))
    return True


def tomar_partes(c, arm: Armazenamento, envio_id: uuid.UUID) -> tuple[list[dict], list[tuple]]:
    """Os registros das partes, em ordem, já fora do banco: nesta transação elas não contam mais na cota, e o arquivo montado
    conta. Os objetos ficam no lugar até a transação terminar bem; o segundo valor é o que apagar depois dela."""
    ids = c.execute("SELECT blob_id FROM envio_partes WHERE envio_id = %s ORDER BY numero", (envio_id,)).fetchall()
    regs = [arm.registro(c, r["blob_id"]) for r in ids]
    return regs, _soltar(c, envio_id)


def blocos(arm: Armazenamento, partes: list[dict]):
    for reg in partes:
        with arm._abrir(reg, None, None) as conteudo:
            yield from Conteudo.blocos(conteudo)   # cada parte confere a etiqueta e o SHA-256 dela


def terminar(c, envio_id: uuid.UUID, resultado: str) -> None:
    c.execute("UPDATE envios SET estado = 'concluido', resultado = %s, montagem_ate = NULL, atualizado_em = now() WHERE id = %s", (resultado, envio_id))


def falhar(banco, arm: Armazenamento, envio_id: uuid.UUID, codigo: str, mensagem: str, *, definitiva: bool) -> None:
    """Definitiva: o arquivo foi recusado, e as partes saem. Senão as partes ficam, e a conclusão pode ser pedida de novo."""
    with banco.conexao() as c:
        apagar = _soltar(c, envio_id) if definitiva else []
        c.execute("UPDATE envios SET estado = %s, erro_codigo = %s, erro_mensagem = %s, montagem_ate = NULL, atualizado_em = now() WHERE id = %s",
                  ("falhou" if definitiva else "recebendo", codigo, mensagem, envio_id))
    _apagar(arm, apagar)


def desistir(banco, arm: Armazenamento, usuario_id: uuid.UUID, envio_id: str) -> None:
    with banco.conexao() as c:
        reg = obter(c, usuario_id, envio_id, travar=True)
        if reg["estado"] == "montando" and not reg["parada"]:
            raise ErroEnvio(409, "envio_encerrado", "O arquivo já está sendo gravado.")
        apagar = descartar(c, reg["id"])
    _apagar(arm, apagar)


def limpar_abandonados(banco, arm: Armazenamento) -> dict:
    """Envios que pararam no meio e o registro dos que já terminaram."""
    with banco.conexao() as c:
        ids = [r["id"] for r in c.execute(f"SELECT id FROM envios WHERE {_ABANDONADO} FOR UPDATE SKIP LOCKED").fetchall()]
        apagar = [o for i in ids for o in descartar(c, i)]
    _apagar(arm, apagar)
    return {"envios": len(ids), "objetos": len(apagar)}


def descartar(c, envio_id: uuid.UUID) -> list[tuple]:
    apagar = _soltar(c, envio_id)
    c.execute("DELETE FROM envios WHERE id = %s", (envio_id,))
    return apagar


def _soltar(c, envio_id: uuid.UUID, numero: int | None = None) -> list[tuple]:
    ids = [r["blob_id"] for r in c.execute("DELETE FROM envio_partes WHERE envio_id = %s AND (%s::int IS NULL OR numero = %s) RETURNING blob_id",
                                           (envio_id, numero, numero)).fetchall()]
    return [(r["id"], r["prefixo"], r["destino"]) for r in
            c.execute("DELETE FROM blobs WHERE id = ANY(%s) RETURNING id, prefixo, destino", (ids,)).fetchall()]


def _apagar(arm: Armazenamento, objetos: list[tuple]) -> None:
    for oid, prefixo, destino in objetos:   # depois da transação: se um arquivo ficar, é só um órfão cifrado
        arm.remover_arquivo(oid, prefixo, destino)
