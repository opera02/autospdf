"""O que a conferência ICP-Brasil guarda na instalação (SIG-07, ADR 84): raízes, autoridades intermediárias e listas de revogados.

Uma raiz nova nunca vale sozinha: o pacote vira uma proposta, que mostra o que mudaria, e só entra a raiz que quem administra marcar.
As raízes revogadas pelo ITI ficam guardadas sem confiança; as vencidas continuam, porque conferem assinaturas de datas passadas.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import logging
import re
import uuid
import zipfile
import zlib
from dataclasses import dataclass, field

from asn1crypto import cms, pem
from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import NameOID

from . import icp_brasil, icp_rede
from .icp_brasil import NAO_CONFERIDO, Fontes, Indisponivel, Raiz

log = logging.getLogger("autospdf.icp")

CHAVE = "icp_brasil"                 # em `configuracoes`
MAX_PACOTE = icp_rede.MAX_PACOTE
MAX_MEMBROS = 3000
MAX_EXPANDIDO = 60 * 1024 * 1024
MAX_P7B = 4 * 1024 * 1024
LISTAS_POR_AUTORIDADE = 20
# Raízes que o ITI revogou antes do vencimento (repositório da AC Raiz, conferido em 12/2026).
REVOGADAS = {"3": "revogada pelo ITI em 26/02/2014", "8": "revogada pelo ITI em 18/12/2018", "9": "revogada pelo ITI em 18/12/2018"}
_RAIZ_NUMERADA = re.compile(r"Autoridade Certificadora Raiz Brasileira v(\d{1,3})", re.I)


class PacoteInvalido(Exception):
    pass


class LcrInvalida(Exception):
    pass


class ErroProposta(Exception):
    def __init__(self, codigo: str, mensagem: str, status: int = 422) -> None:
        super().__init__(mensagem)
        self.codigo, self.mensagem, self.status = codigo, mensagem, status


@dataclass
class Pacote:
    raizes: list[x509.Certificate] = field(default_factory=list)
    autoridades: list[x509.Certificate] = field(default_factory=list)
    nao_conferidas: list[tuple[x509.Certificate, str]] = field(default_factory=list)     # raízes que ficam de fora, com o motivo
    ilegiveis: int = 0


def _der(c: x509.Certificate) -> bytes:
    return c.public_bytes(Encoding.DER)


def _sha(c: x509.Certificate) -> str:
    return hashlib.sha256(_der(c)).hexdigest()


def _emissor(n: x509.Name) -> str:
    return hashlib.sha256(json.dumps(icp_brasil.chave_do_nome(n)).encode()).hexdigest()


def _emissor_antigo(n: x509.Name) -> str:
    """Como a primeira versão guardava as listas: pelos bytes do nome, que mudam com a codificação."""
    return hashlib.sha256(n.public_bytes()).hexdigest()


def _emitiu(emissor: x509.Certificate, c: x509.Certificate) -> bool:
    try:
        icp_brasil.conferir_emissao(c, emissor)
        return True
    except (InvalidSignature, ValueError, TypeError, UnsupportedAlgorithm):
        return False


def _porque_nao(raiz: x509.Certificate) -> str:
    """Por que a raiz não pode ser conferida com a própria chave, ou vazio se pode."""
    if fraco := icp_brasil.resumo_fraco(raiz):
        return f"usa um algoritmo antigo ({fraco}), que já não dá garantia"
    try:
        icp_brasil.conferir_emissao(raiz, raiz)
    except (UnsupportedAlgorithm, TypeError):
        return "usa um algoritmo que esta versão não conhece"
    except (InvalidSignature, ValueError):
        return "não confere com a própria chave"
    return ""


# ------------------------------------------------------------------ leitura do pacote
def _do_p7b(dados: bytes) -> list[bytes]:
    info = cms.ContentInfo.load(dados)
    if info["content_type"].native != "signed_data":
        raise ValueError("não é um p7b")
    return [c.chosen.dump() for c in info["content"]["certificates"] if c.name == "certificate"]


def _certificados(dados: bytes) -> list[bytes]:
    """DER de um arquivo: certificado ou p7b, em DER ou PEM."""
    if pem.detect(dados):
        blocos = [(tipo, der) for tipo, _, der in pem.unarmor(dados, multiple=True)]
        return [d for tipo, der in blocos for d in (_do_p7b(der) if tipo in ("PKCS7", "CMS") else [der])]
    if icp_brasil.carregar(dados):
        return [dados]
    return _do_p7b(dados)


def _membros(dados: bytes) -> list[bytes]:
    saida, total = [], 0
    try:
        with zipfile.ZipFile(io.BytesIO(dados)) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            if len(infos) > MAX_MEMBROS:
                raise PacoteInvalido(f"O pacote tem mais de {MAX_MEMBROS} arquivos.")
            for i in infos:
                with z.open(i) as f:
                    conteudo = f.read(MAX_P7B + 1)
                total += len(conteudo)
                if len(conteudo) > MAX_P7B or total > MAX_EXPANDIDO:
                    raise PacoteInvalido("O pacote é grande demais depois de aberto.")
                saida.append(conteudo)
    except (zipfile.BadZipFile, zlib.error, OSError, RuntimeError, NotImplementedError, EOFError, ValueError):
        raise PacoteInvalido("O arquivo ZIP está danificado ou protegido.") from None
    return saida


def ler_pacote(dados: bytes) -> Pacote:
    """ZIP do ITI, p7b ou certificado solto. Guarda só autoridades; certificado de pessoa ou de site é ignorado."""
    if not dados or len(dados) > MAX_PACOTE:
        raise PacoteInvalido("O arquivo está vazio ou é grande demais.")
    r, vistos = Pacote(), set()
    for arquivo in _membros(dados) if dados[:4] == b"PK\x03\x04" else [dados]:
        try:
            ders = _certificados(arquivo)
        except Exception:  # noqa: BLE001 — arquivo que não é certificado
            r.ilegiveis += 1
            continue
        for der in ders:
            if len(vistos) >= MAX_MEMBROS:
                raise PacoteInvalido(f"O pacote tem mais de {MAX_MEMBROS} certificados.")
            if der in vistos:
                continue
            vistos.add(der)
            c = icp_brasil.carregar(der)
            if c is None:
                r.ilegiveis += 1
            elif not icp_brasil.e_autoridade(c):
                continue
            elif icp_brasil.chave_do_nome(c.subject) != icp_brasil.chave_do_nome(c.issuer):
                r.autoridades.append(c)
            elif motivo := _porque_nao(c):
                r.nao_conferidas.append((c, motivo))
            else:
                r.raizes.append(c)
    if not r.raizes and not r.autoridades:
        if r.nao_conferidas:
            c, motivo = r.nao_conferidas[0]
            raise PacoteInvalido(f"A raiz {icp_brasil.nome_de(c.subject)} {motivo}. Ela não pode ser guardada.")
        raise PacoteInvalido("Não há certificado de autoridade neste arquivo.")
    return r


def sha512_publicado(texto: str) -> str:
    """O resumo dentro do texto publicado ("<resumo>  arquivo.zip"), ou vazio se não houver exatamente um."""
    achados = {x.lower() for x in re.findall(r"(?<![0-9a-fA-F])[0-9a-fA-F]{128}(?![0-9a-fA-F])", texto)}
    return achados.pop() if len(achados) == 1 else ""


def _ligadas(autoridades: list[x509.Certificate], raizes: list[x509.Certificate]) -> list[x509.Certificate]:
    """Só as autoridades que chegam a uma destas raízes, pela assinatura."""
    nome = icp_brasil.chave_do_nome
    por_nome: dict[tuple, list[x509.Certificate]] = {}
    for c in raizes:
        por_nome.setdefault(nome(c.subject), []).append(c)
    faltam, ligadas = list(autoridades), []
    for _ in range(icp_brasil.MAX_NIVEIS):
        novas = [c for c in faltam if any(_emitiu(e, c) for e in por_nome.get(nome(c.issuer), ()))]
        if not novas:
            break
        ligadas += novas
        faltam = [c for c in faltam if c not in novas]
        for c in novas:
            por_nome.setdefault(nome(c.subject), []).append(c)
    return ligadas


def _da_icp(c: x509.Certificate) -> bool:
    return any(a.value == icp_brasil.ORGANIZACAO_ICP for a in c.subject.get_attributes_for_oid(NameOID.ORGANIZATION_NAME))


# ------------------------------------------------------------------ propostas
def propor(c, dados: bytes, publicado: str, cadeia: str, origem: str, usuario_id) -> dict:
    """Confere o pacote e guarda a proposta. Nada passa a valer aqui."""
    sha512 = hashlib.sha512(dados).hexdigest()
    conferido = bool(publicado.strip())
    if (conferido or cadeia == "icp") and sha512_publicado(publicado) != sha512:
        raise ErroProposta("sha512_divergente", "O SHA-512 do arquivo não é o informado. O arquivo pode estar incompleto ou ter sido trocado; nada mudou.")
    try:
        p = ler_pacote(dados)
    except PacoteInvalido as e:
        raise ErroProposta("pacote_invalido", str(e)) from None
    if any(_da_icp(r) != (cadeia == "icp") for r in p.raizes):
        raise ErroProposta("cadeia_trocada", "Há neste arquivo uma raiz que não é da ICP-Brasil." if cadeia == "icp" else
                           "Há neste arquivo uma raiz da ICP-Brasil. Envie-a como ICP-Brasil.")
    guardadas = {r["sha256"]: r for r in c.execute("SELECT * FROM icp_raizes").fetchall()}
    conhecidas = {r["sha256"] for r in c.execute("SELECT sha256 FROM icp_autoridades").fetchall()}
    agora, raizes = dt.datetime.now(dt.timezone.utc), []
    for r in p.raizes:
        nome, g = icp_brasil.nome_de(r.subject), guardadas.get(_sha(r))
        m = _RAIZ_NUMERADA.fullmatch(nome)
        motivo = REVOGADAS.get(m.group(1), "") if m and cadeia == "icp" else ""
        raizes.append({"sha256": _sha(r), "sha512": hashlib.sha512(_der(r)).hexdigest(), "nome": nome,
                       "mudanca": "revogada" if motivo else "sem_mudanca" if g else "nova", "motivo": motivo,
                       "valida_de": r.not_valid_before_utc.isoformat(), "valida_ate": r.not_valid_after_utc.isoformat(), "vencida": r.not_valid_after_utc < agora})
    confiaveis = [icp_brasil.carregar(bytes(g["der"])) for g in guardadas.values() if g["cadeia"] == cadeia]
    ligadas = _ligadas(p.autoridades, [*p.raizes, *confiaveis])
    neste = {x["sha256"] for x in raizes}
    resumo = {"raizes": sorted(raizes, key=lambda x: x["valida_de"], reverse=True), "autoridades_novas": sum(_sha(a) not in conhecidas for a in ligadas),
              "autoridades_sem_raiz": len(p.autoridades) - len(ligadas), "ilegiveis": p.ilegiveis, "sha512_conferido": conferido,
              "nao_conferidas": [{"nome": icp_brasil.nome_de(x.subject), "motivo": m, "valida_ate": x.not_valid_after_utc.isoformat(),
                                  "vencida": x.not_valid_after_utc < agora} for x, m in p.nao_conferidas],
              "fora_do_pacote": [{"sha256": k, "nome": g["nome"], "vencida": g["valida_ate"] < agora} for k, g in guardadas.items()
                                 if g["cadeia"] == cadeia and g["situacao"] == "confiavel" and k not in neste]}
    c.execute("SELECT pg_advisory_xact_lock(727272084)")
    c.execute("UPDATE icp_propostas SET estado = 'substituida', pacote = NULL, decidida_em = now(), decidida_por = %s WHERE estado = 'aberta'", (usuario_id,))
    linha = c.execute("""INSERT INTO icp_propostas (id, cadeia, origem, sha512, pacote, resumo, criada_por) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                      (uuid.uuid4(), cadeia, origem, sha512, dados, json.dumps(resumo), usuario_id)).fetchone()
    return _proposta(linha)


def _proposta(linha: dict) -> dict:
    return {"id": str(linha["id"]), "cadeia": linha["cadeia"], "origem": linha["origem"], "sha512": linha["sha512"], "criada_em": linha["criada_em"].isoformat(),
            **linha["resumo"]}


def _aberta(c, proposta_id: str) -> dict:
    linha = c.execute("SELECT * FROM icp_propostas WHERE id::text = %s FOR UPDATE", (proposta_id,)).fetchone()
    if linha is None:
        raise ErroProposta("nao_encontrado", "Esta proposta não existe.", 404)
    if linha["estado"] != "aberta":
        raise ErroProposta("proposta_decidida", "Esta proposta já foi decidida ou deu lugar a outra. Atualize a página.", 409)
    return linha


def recusar(c, proposta_id: str, usuario_id) -> dict:
    linha = _aberta(c, proposta_id)
    c.execute("UPDATE icp_propostas SET estado = 'recusada', pacote = NULL, decidida_por = %s, decidida_em = now() WHERE id = %s", (usuario_id, linha["id"]))
    return linha


def aceitar(c, proposta_id: str, marcadas: list[str], usuario_id) -> dict:
    """Guarda as raízes marcadas, as revogadas do pacote (sem confiança) e as autoridades que chegam a uma raiz de confiança."""
    linha = _aberta(c, proposta_id)
    resumo, cadeia = {x["sha256"]: x for x in linha["resumo"]["raizes"]}, linha["cadeia"]
    escolhidas = set(marcadas)
    if any(s not in resumo or resumo[s]["mudanca"] == "revogada" for s in escolhidas):
        raise ErroProposta("raiz_nao_aceita", "Só é possível aceitar raízes desta proposta que não tenham sido revogadas.")
    novas = {s for s, x in resumo.items() if x["mudanca"] == "nova"}
    if not escolhidas and not linha["resumo"]["autoridades_novas"]:
        raise ErroProposta("nada_marcado", "Marque ao menos uma raiz para aceitar.")
    p = ler_pacote(bytes(linha["pacote"]))
    for r in p.raizes:
        s = _sha(r)
        if s in escolhidas or resumo[s]["mudanca"] == "revogada":
            revogada = resumo[s]["mudanca"] == "revogada"
            c.execute("""INSERT INTO icp_raizes (id, sha256, der, nome, cadeia, situacao, motivo, valida_de, valida_ate, aceita_por)
                         VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (sha256) DO NOTHING""",
                      (uuid.uuid4(), s, _der(r), resumo[s]["nome"], cadeia, "revogada" if revogada else "confiavel", resumo[s]["motivo"],
                       r.not_valid_before_utc, r.not_valid_after_utc, usuario_id))
    raizes = [icp_brasil.carregar(bytes(x["der"])) for x in c.execute("SELECT der FROM icp_raizes WHERE cadeia = %s AND situacao = 'confiavel'", (cadeia,)).fetchall()]
    guardadas = 0
    for a in _ligadas(p.autoridades, raizes):
        guardadas += c.execute("INSERT INTO icp_autoridades (sha256, der, nome, valida_ate) VALUES (%s, %s, %s, %s) ON CONFLICT (sha256) DO NOTHING",
                               (_sha(a), _der(a), icp_brasil.nome_de(a.subject), a.not_valid_after_utc)).rowcount
    if not (escolhidas & novas) and not guardadas:
        raise ErroProposta("nada_marcado", "Marque ao menos uma raiz para aceitar.")
    c.execute("UPDATE icp_propostas SET estado = 'aceita', pacote = NULL, decidida_por = %s, decidida_em = now() WHERE id = %s", (usuario_id, linha["id"]))
    return {"aceitas": sorted(escolhidas & novas), "nao_aceitas": len(novas - escolhidas), "autoridades": guardadas, "origem": linha["origem"], "cadeia": cadeia,
            "sha512": linha["sha512"]}


def mudar_situacao(c, raiz_id: str, situacao: str) -> tuple[dict, str]:
    """Retira ou devolve a confiança de uma raiz. A revogada pelo ITI não volta."""
    r = c.execute("SELECT * FROM icp_raizes WHERE id::text = %s FOR UPDATE", (raiz_id,)).fetchone()
    if r is None:
        raise ErroProposta("nao_encontrado", "Esta raiz não está guardada aqui.", 404)
    if r["situacao"] == "revogada":
        raise ErroProposta("raiz_revogada", "O ITI revogou esta raiz. Ela não pode voltar a valer.", 409)
    c.execute("UPDATE icp_raizes SET situacao = %s WHERE id = %s", (situacao, r["id"]))
    return r, r["situacao"]


# ------------------------------------------------------------------ listas de revogados
def guardar_lcr(c, der: bytes, origem: str, url: str) -> dict:
    """Guarda uma lista já conferida. A da internet dá lugar à seguinte do mesmo endereço."""
    lista = icp_brasil.ler_lcr(der)
    if lista is None:
        raise LcrInvalida("O arquivo não é uma lista de certificados revogados (LCR).")
    emissor = _emissor(lista.issuer)
    linha = c.execute("""INSERT INTO icp_lcrs (id, sha256, emissor, emissor_nome, der, emitida_em, vence_em, origem, url)
                         VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                         ON CONFLICT (sha256) DO UPDATE SET origem = CASE WHEN EXCLUDED.origem = 'arquivo' THEN 'arquivo' ELSE icp_lcrs.origem END RETURNING *""",
                      (uuid.uuid4(), hashlib.sha256(der).hexdigest(), emissor, icp_brasil.nome_de(lista.issuer), der, lista.last_update_utc, lista.next_update_utc,
                       origem, url[:1000])).fetchone()
    if origem == "internet":
        c.execute("DELETE FROM icp_lcrs WHERE origem = 'internet' AND emissor = %s AND url = %s AND emitida_em < %s", (emissor, url[:1000], linha["emitida_em"]))
    return linha


def importar_lcr(c, dados: bytes) -> dict:
    """LCR trazida por arquivo: só entra se tiver sido assinada por uma autoridade guardada aqui."""
    try:
        der = pem.unarmor(dados)[2] if pem.detect(dados) else dados
    except ValueError:
        der = b""
    lista = icp_brasil.ler_lcr(der)
    if lista is None:
        raise LcrInvalida("O arquivo não é uma lista de certificados revogados (LCR).")
    ders = [r["der"] for r in c.execute("SELECT der FROM icp_raizes WHERE situacao = 'confiavel' UNION ALL SELECT der FROM icp_autoridades").fetchall()]
    de_quem = [a for d in ders if (a := icp_brasil.carregar(bytes(d))) and icp_brasil.chave_do_nome(a.subject) == icp_brasil.chave_do_nome(lista.issuer)]
    if not de_quem:
        raise LcrInvalida("A autoridade desta lista não está guardada nesta instalação. Atualize as raízes primeiro.")
    if not any(icp_brasil.assinatura_da_lcr_confere(lista, a) for a in de_quem):
        raise LcrInvalida("A assinatura desta lista não confere com a da autoridade. Ela não foi guardada.")
    return guardar_lcr(c, der, "arquivo", "")


def limpar_vencidas(c) -> int:
    """As listas da internet saem ao vencer; as importadas ficam, porque servem para datas passadas."""
    return c.execute("DELETE FROM icp_lcrs WHERE origem = 'internet' AND vence_em < now()").rowcount


# ------------------------------------------------------------------ configuração e situação
def internet_ligada(c) -> bool:
    linha = c.execute("SELECT valor FROM configuracoes WHERE chave = %s", (CHAVE,)).fetchone()
    return bool(linha and linha["valor"].get("internet") is True)


def configurar(c, internet: bool, usuario_id) -> bool:
    antes = internet_ligada(c)
    c.execute("""INSERT INTO configuracoes (chave, valor, atualizado_por, atualizado_em) VALUES (%s, %s, %s, now())
                 ON CONFLICT (chave) DO UPDATE SET valor = EXCLUDED.valor, atualizado_por = EXCLUDED.atualizado_por, atualizado_em = now()""",
              (CHAVE, json.dumps({"internet": internet}), usuario_id))
    return antes


def situacao(c) -> dict:
    agora = dt.datetime.now(dt.timezone.utc)
    aberta = c.execute("SELECT * FROM icp_propostas WHERE estado = 'aberta'").fetchone()
    return {
        "raizes": [{"id": str(r["id"]), "sha256": r["sha256"], "nome": r["nome"], "cadeia": r["cadeia"], "situacao": r["situacao"], "motivo": r["motivo"],
                    "valida_de": r["valida_de"].isoformat(), "valida_ate": r["valida_ate"].isoformat(), "vencida": r["valida_ate"] < agora}
                   for r in c.execute("SELECT * FROM icp_raizes ORDER BY cadeia DESC, valida_de DESC").fetchall()],
        "autoridades": c.execute("SELECT count(*) AS n FROM icp_autoridades").fetchone()["n"],
        "lcrs": [{"id": str(r["id"]), "emissor": r["emissor_nome"], "origem": r["origem"], "emitida_em": r["emitida_em"].isoformat(),
                  "vence_em": r["vence_em"].isoformat(), "vencida": r["vence_em"] < agora, "tamanho": r["tamanho"]}
                 for r in c.execute("""SELECT id, emissor_nome, origem, emitida_em, vence_em, octet_length(der) AS tamanho FROM icp_lcrs
                                       ORDER BY emissor_nome, emitida_em DESC LIMIT 500""").fetchall()],
        "proposta": _proposta(aberta) if aberta else None,
    }


# ------------------------------------------------------------------ uso pela operação "Validar assinaturas"
class FontesDaInstalacao(Fontes):
    def __init__(self, banco, cliente: icp_rede.ClienteICP | None, ligada: bool) -> None:
        self.banco, self.cliente, self.ligada = banco, cliente, ligada

    def guardadas(self, emissor: x509.Certificate) -> list[bytes]:
        with self.banco.conexao() as c:
            return [bytes(r["der"]) for r in c.execute("SELECT der FROM icp_lcrs WHERE emissor = ANY(%s) ORDER BY emitida_em DESC LIMIT %s",
                                                       ([_emissor(emissor.subject), _emissor_antigo(emissor.subject)], LISTAS_POR_AUTORIDADE)).fetchall()]

    def buscar(self, url: str, tipo: str) -> bytes:
        if self.cliente is None or not self.ligada:
            raise Indisponivel("a busca pela internet está desligada")
        return self.cliente.buscar(url, tipo)

    def guardar(self, url: str, der: bytes) -> None:
        with self.banco.conexao() as c:
            guardar_lcr(c, der, "internet", url)


def relatorio(banco, cliente: icp_rede.ClienteICP | None, pdf, do_nucleo: list[dict], mostrar_cpf: bool) -> dict:
    """O relatório da operação: o que o núcleo diz de cada assinatura, com a conferência ICP-Brasil em `icp`."""
    falha = "A conferência ICP-Brasil não pôde ser feita."
    try:
        with banco.conexao() as c:
            raizes = [Raiz(bytes(r["der"]), r["cadeia"], r["situacao"], r["motivo"]) for r in c.execute("SELECT * FROM icp_raizes").fetchall()]
            autoridades = [bytes(r["der"]) for r in c.execute("SELECT der FROM icp_autoridades").fetchall()]
            ligada = internet_ligada(c)
        conferidas = icp_brasil.conferir(pdf, raizes, autoridades, FontesDaInstalacao(banco, cliente, ligada), mostrar_cpf=mostrar_cpf)
    except MemoryError:
        raise
    except icp_brasil.NaoConferivel as e:
        conferidas, falha = [], str(e)
    except Exception as e:  # noqa: BLE001 — o relatório do núcleo continua útil; o registro leva só o tipo do erro
        log.warning("conferência ICP-Brasil falhou: %s", type(e).__name__)
        conferidas = []
    if not mostrar_cpf:
        do_nucleo = [{k: icp_brasil.mascarar_cpf(v) if isinstance(v, str) and k != "numero_serie" else v for k, v in a.items()} for a in do_nucleo]
    # O núcleo lista na ordem dos campos; a mesma pessoa pode ter assinado mais de uma vez com o mesmo certificado.
    # A assinatura que ele não conseguiu ler (documento adulterado) vem sem número de série: fica com a que sobrar, na mesma ordem.
    sobram = sorted(conferidas, key=lambda x: x["ordem"])
    pares: dict[int, dict] = {}
    series = [str(a.get("numero_serie") or "").lower().lstrip("0") for a in do_nucleo]
    for n, serie in enumerate(series):
        i = next((i for i, x in enumerate(sobram) if serie and x["certificado"].lstrip("0") == serie), None)
        if i is not None:
            pares[n] = sobram.pop(i)
    for n, serie in enumerate(series):
        if not serie and sobram:
            pares[n] = sobram.pop(0)
    saida = [a | {"icp": pares.get(n) or _sem_conferencia(falha)} for n, a in enumerate(do_nucleo)]
    for x in sobram:
        nome = x.get("titular", {}).get("nome", "")
        saida.append({"signatario": nome, "titular": nome, "tipo": "Carimbo de tempo do documento (RFC 3161)" if x["classe"] == "carimbo" else "Assinatura digital", "icp": x})
    return {"assinaturas": saida, "total": len(saida), "aviso": icp_brasil.AVISO}


def _sem_conferencia(motivo: str) -> dict:
    return {"classe": "assinatura", "resultado": "incompleta", "conclusao": motivo, "certificado": "",
            "itens": [icp_brasil.item("cadeia", NAO_CONFERIDO, motivo)]}
