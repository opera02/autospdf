"""Envio pelo celular com QR Code (INT-04, ADR 54).

Contrato público do Stirling (núcleo MIT, `MobileScannerController`): o computador abre uma sessão de envio, mostra um
QR Code e o celular manda fotos ou PDFs sem login, só para aquela sessão, que expira sozinha. Aqui a sessão é uma
capacidade estreita da plataforma: o token (256 bits, guardado só como hash) deixa apenas criar documentos novos numa
pasta da conta de quem o criou, dentro de limites de quantidade e de tamanho. Não lê, não lista e não altera nada.
Fotos de um mesmo envio viram um PDF só (como uma digitalização de várias páginas); cada PDF vira um documento.

A sessão tem uma finalidade. A de assinatura não cria documento nenhum: recebe uma imagem só, que fica cifrada até o
computador de quem abriu buscá-la e não é guardada depois disso (ADR 25).

O que passa do limite de um pedido vai em partes (ADR 83). Começado dentro do prazo do QR Code, o envio pode terminar depois dele,
porque centenas de MB pela rede do celular passam dos 15 minutos; encerrar a sessão no computador para tudo na hora.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import segno

from . import auditoria, seguranca
from .autorizacao import Principal, escopos_da_sessao
from .envios import ErroEnvio

MAX_ATIVOS_POR_USUARIO = 3
MAX_ENVIOS = 30          # pedidos de envio por sessão (cada um com 1 PDF ou até MAX_FOTOS fotos)
MAX_FOTOS = 30
MINUTOS_PADRAO = 15
PASTA_PADRAO = "/Do celular"


def criar(c, *, usuario_id, pasta: str, minutos: int, chave_id=None, finalidade: str = "arquivos") -> tuple[dict, str]:
    if finalidade == "assinatura":   # um QR Code de assinatura por vez: o novo encerra o anterior, e não ocupa a vaga dos envios
        for antiga in c.execute("""SELECT id FROM envios_celular WHERE usuario_id = %s AND finalidade = 'assinatura'
                                    AND encerrado_em IS NULL""", (usuario_id,)).fetchall():
            encerrar(c, antiga["id"])
    else:
        ativos = c.execute("""SELECT count(*) AS n FROM envios_celular WHERE usuario_id = %s AND finalidade = 'arquivos'
                               AND encerrado_em IS NULL AND expira_em > now()""", (usuario_id,)).fetchone()["n"]
        if ativos >= MAX_ATIVOS_POR_USUARIO:
            raise ErroEnvio(409, "limite_envios", "Você já tem envios pelo celular abertos. Encerre um antes de abrir outro.")
    token = seguranca.novo_token()
    linha = c.execute("""INSERT INTO envios_celular (id, usuario_id, token_hash, pasta, expira_em, chave_id, finalidade)
                         VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                      (uuid.uuid4(), usuario_id, seguranca.hash_token(token), pasta,
                       datetime.now(timezone.utc) + timedelta(minutes=minutos), chave_id, finalidade)).fetchone()
    return linha, token


def do_usuario(c, envio_id, usuario_id) -> dict | None:
    try:
        uuid.UUID(str(envio_id))
    except ValueError:
        return None
    return c.execute("SELECT * FROM envios_celular WHERE id = %s AND usuario_id = %s", (str(envio_id), usuario_id)).fetchone()


def por_token(c, token: str, *, travar: bool = False, envio_id: str | None = None, finalidade: str | None = "arquivos") -> dict | None:
    """Sessão aberta e dentro do prazo, com o dono ativo e a chave de API que a abriu (se foi uma) ainda válida; senão None
    (sem dizer por quê). Com `envio_id`, o prazo não conta se esse envio em partes já é da sessão. A sessão de outra
    finalidade também é None: quem quer qualquer uma passa `finalidade=None`."""
    linha = c.execute("""SELECT e.*, u.papel, u.ativo, u.nome, u.organizacao_id, o.principal AS org_principal, k.escopos AS chave_escopos,
                                (k.id IS NULL OR (k.revogada_em IS NULL AND (k.expira_em IS NULL OR k.expira_em > now()))) AS chave_valida,
                                e.expira_em > now() OR EXISTS (SELECT 1 FROM envios x WHERE x.id::text = %s AND x.celular_id = e.id) AS no_prazo
                           FROM envios_celular e JOIN usuarios u ON u.id = e.usuario_id JOIN organizacoes o ON o.id = u.organizacao_id
                                LEFT JOIN chaves_api k ON k.id = e.chave_id
                          WHERE e.token_hash = %s""" + (" FOR UPDATE OF e" if travar else ""),
                      (envio_id, seguranca.hash_token(token[:200]))).fetchone()
    if linha is None or linha["encerrado_em"] is not None or not (linha["no_prazo"] and linha["ativo"] and linha["chave_valida"]):
        return None
    if finalidade is not None and linha["finalidade"] != finalidade:
        return None
    return linha


def ainda_aberta(c, envio: dict, *, travar: bool = False) -> dict | None:
    """A sessão de um envio em partes que está terminando (None: ele não veio do celular). A conta e a chave, quem confere é quem chama."""
    if envio["celular_id"] is None:
        return None
    sessao = c.execute("SELECT * FROM envios_celular WHERE id = %s AND encerrado_em IS NULL" + (" FOR UPDATE" if travar else ""),
                       (envio["celular_id"],)).fetchone()
    if sessao is None:
        raise ErroEnvio(403, "acesso_revogado", "O envio pelo celular foi encerrado no computador. O arquivo não foi gravado.")
    return sessao


def dono(envio: dict) -> Principal:
    """Quem envia é o dono da sessão, com só o que o QR permite: criar arquivos e disparar a automação da pasta dele. Aberta com uma
    chave de API, a sessão não ganha o que a chave não tinha."""
    permitidos = escopos_da_sessao(envio["papel"]) & {"arquivos:escrever", "operacoes:executar"}
    if envio["chave_escopos"] is not None:
        permitidos &= frozenset(envio["chave_escopos"])
    return Principal(envio["usuario_id"], envio["papel"], "celular", "celular", permitidos, envio["chave_id"], nome=envio["nome"],
                     organizacao_id=envio["organizacao_id"], org_principal=envio["org_principal"])


def conferir_cota(c, envio: dict, tamanho: int, limite_bytes: int, quantidade: int = 1) -> None:
    """Conta o que já entrou e o que ainda está chegando em partes."""
    chegando = c.execute("""SELECT count(*) AS n, coalesce(sum(tamanho), 0) AS bytes FROM envios
                             WHERE celular_id = %s AND estado IN ('recebendo', 'montando')""", (envio["id"],)).fetchone()
    if envio["envios"] + chegando["n"] + quantidade > MAX_ENVIOS:
        raise ErroEnvio(429, "limite_envios", f"Esta sessão já recebeu {MAX_ENVIOS} envios. Abra outra no computador.")
    if envio["bytes"] + chegando["bytes"] + tamanho > limite_bytes:
        raise ErroEnvio(413, "limite_envios", "Esta sessão chegou ao limite de tamanho. Abra outra no computador.")


def registrar(c, p: Principal, envio: dict, versao: dict, tamanho: int, imagens: int) -> None:
    """`tamanho` é o que chegou, que conta na cota; o PDF feito das fotos tem outro."""
    documento_id = versao["documento_id"]
    c.execute("UPDATE envios_celular SET envios = envios + 1, bytes = bytes + %s WHERE id = %s", (tamanho, envio["id"]))
    c.execute("INSERT INTO envio_celular_documentos (envio_id, documento_id, imagens) VALUES (%s, %s, %s)",
              (envio["id"], documento_id, imagens))
    auditoria.de(c, p, "envio_celular.receber", "documento", documento_id,
                 detalhe={"envio": str(envio["id"]), "fotos": imagens, "versao": str(versao["id"]), "tamanho": versao["tamanho"]})


def encerrar(c, envio_id) -> None:
    c.execute("UPDATE envios_celular SET encerrado_em = now() WHERE id = %s AND encerrado_em IS NULL", (envio_id,))
    c.execute("DELETE FROM assinaturas_do_celular WHERE envio_id = %s", (envio_id,))


def _contexto(envio_id) -> str:
    return f"assinatura_celular:{envio_id}"


def chegou(c, envio_id) -> bool:
    return c.execute("SELECT 1 FROM assinaturas_do_celular WHERE envio_id = %s", (envio_id,)).fetchone() is not None


def guardar_assinatura(c, chaveiro, p: Principal, envio: dict, imagem: str) -> bool:
    """Cifra a imagem até o computador buscar. Falso se a sessão já recebeu uma: a primeira não é trocada."""
    nova = c.execute("INSERT INTO assinaturas_do_celular (envio_id, imagem) VALUES (%s, %s) ON CONFLICT (envio_id) DO NOTHING",
                     (envio["id"], chaveiro.selar(imagem, _contexto(envio["id"])))).rowcount
    if nova:
        auditoria.de(c, p, "envio_celular.assinatura", "envio_celular", envio["id"])
    return bool(nova)


# A assinatura que chegou no fim do prazo ainda é entregue: a página em segundo plano só pergunta uma vez por minuto.
FOLGA_ENTREGA = "interval '90 seconds'"


def retirar_assinatura(c, chaveiro, envio_id) -> str | None:
    """Entrega a imagem uma vez: ela sai do banco e a sessão termina. None se não há o que entregar."""
    aberta = c.execute(f"SELECT 1 FROM envios_celular WHERE id = %s AND encerrado_em IS NULL AND expira_em > now() - {FOLGA_ENTREGA} FOR UPDATE",
                       (envio_id,)).fetchone()
    linha = aberta and c.execute("DELETE FROM assinaturas_do_celular WHERE envio_id = %s RETURNING imagem", (envio_id,)).fetchone()
    if not linha:
        return None
    encerrar(c, envio_id)
    return chaveiro.abrir(linha["imagem"], _contexto(envio_id))


def limpar_assinaturas(c) -> int:
    """Apaga o que ninguém buscou antes de a sessão terminar ou expirar."""
    return c.execute(f"""DELETE FROM assinaturas_do_celular a USING envios_celular e
                          WHERE e.id = a.envio_id AND (e.encerrado_em IS NOT NULL OR e.expira_em <= now() - {FOLGA_ENTREGA})""").rowcount


def qr_svg(url: str) -> str:
    """QR Code (correção de erro M) como data URI SVG, desenhado no servidor sem serviço externo."""
    return segno.make(url, error="m", micro=False).svg_data_uri(scale=6, border=3, dark="#111111", light="#ffffff")


def publico(c, envio: dict) -> dict:
    agora = datetime.now(timezone.utc)
    estado = "encerrado" if envio["encerrado_em"] else "expirado" if envio["expira_em"] <= agora else "aberto"
    recebidos = c.execute("""SELECT x.documento_id, x.imagens, x.criado_em, d.nome, d.excluido_em FROM envio_celular_documentos x
                               JOIN documentos d ON d.id = x.documento_id WHERE x.envio_id = %s ORDER BY x.criado_em""",
                          (envio["id"],)).fetchall()
    return {"id": str(envio["id"]), "estado": estado, "finalidade": envio["finalidade"], "chegou": chegou(c, envio["id"]),
            "pasta": envio["pasta"], "criado_em": envio["criado_em"].isoformat(),
            "expira_em": envio["expira_em"].isoformat(), "envios": envio["envios"], "max_envios": MAX_ENVIOS,
            "recebidos": [{"documento_id": str(r["documento_id"]), "nome": r["nome"], "imagens": r["imagens"],
                           "criado_em": r["criado_em"].isoformat(), "excluido": r["excluido_em"] is not None} for r in recebidos]}
