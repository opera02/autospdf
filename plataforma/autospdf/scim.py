"""Provisionamento de contas e equipes por SCIM 2.0 (SSO-03, ADR 58; RFC 7643 e 7644).

O provedor de identidade do escritório (Entra ID, Okta, JumpCloud, Keycloak com extensão...) cria, altera e desativa
contas e equipes com um token que a administração gera na interface. Regras:

- contas de administração ficam fora do alcance do SCIM: não aparecem nas consultas, não são alteradas nem excluídas
  e não entram em equipes por ele; o SCIM também nunca dá o papel de administração (``roles`` é ignorado);
- excluir pelo SCIM desativa a conta, encerra sessões e chaves de API e a tira das equipes; documentos, versões e
  auditoria continuam com o escritório. A conta some das consultas SCIM (RFC 7644, 3.6); reativá-la é decisão da
  administração. O provedor também não reativa a conta que a administração desativou (responde 409);
- excluir um grupo tira os membros e preserva a equipe com o nome marcado, porque pode haver documentos
  compartilhados com ela;
- a senha não é gerida pelo SCIM; quem entra pelo login único não precisa de senha;
- o e-mail da conta é o ``userName``; ``emails`` é aceito e ignorado.

O que fica de fora (documentado no ADR 58): bulk, ordenação, ETag, filtros além de ``eq`` combinado com ``and``.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import psycopg

from . import auditoria, contas, seguranca
from .cabecalhos import hoje

USUARIO = "urn:ietf:params:scim:schemas:core:2.0:User"
GRUPO = "urn:ietf:params:scim:schemas:core:2.0:Group"
EMPRESA = "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"
PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
LISTA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
ERRO = "urn:ietf:params:scim:api:messages:2.0:Error"
CONFIG = "urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"
TIPO = "urn:ietf:params:scim:schemas:core:2.0:ResourceType"
ESQUEMA = "urn:ietf:params:scim:schemas:core:2.0:Schema"
POR_PAGINA = 100
MAX_PAGINA = 200
MAX_CORPO = 2 * 1024 * 1024
MAX_OPERACOES = 200
MAX_MEMBROS = 5000

# O provedor só enxerga e cria na organização do próprio token (ADR 62). A rota fixa a organização na transação
# (set_config local); sem ela, current_setting falha e nada é lido: o padrão é recusar.
ORGANIZACAO = "current_setting('autospdf.organizacao')::uuid"
USUARIOS_VISIVEIS = f"u.papel <> 'admin' AND u.scim_excluido_em IS NULL AND u.organizacao_id = {ORGANIZACAO}"
EQUIPES_VISIVEIS = f"e.scim_excluido_em IS NULL AND e.organizacao_id = {ORGANIZACAO}"
# Atributos dos esquemas padrão que o AutosPDF não guarda: aceitos e ignorados, para o mapeamento padrão do provedor
# não falhar. Qualquer outro caminho é recusado com invalidPath.
IGNORADOS = {"title", "preferredlanguage", "locale", "timezone", "nickname", "profileurl", "usertype", "name.middlename",
             "name.honorificprefix", "name.honorificsuffix", "roles", "entitlements", "x509certificates", "emails",
             "addresses", "phonenumbers", "ims", "photos", "groups"}
PREFIXOS_IGNORADOS = ("emails[", "emails.", "addresses[", "addresses.", "phonenumbers[", "phonenumbers.", "ims[", "photos[",
                      "roles[", "entitlements[", EMPRESA.lower() + ":")


class ErroSCIM(Exception):
    """Erro no formato do SCIM (RFC 7644, 3.12)."""

    def __init__(self, status: int, detalhe: str, tipo: str | None = None):
        super().__init__(detalhe)
        self.status, self.detalhe, self.tipo = status, detalhe, tipo

    def corpo(self) -> dict:
        c = {"schemas": [ERRO], "status": str(self.status), "detail": self.detalhe}
        if self.tipo:
            c["scimType"] = self.tipo
        return c


@dataclass(frozen=True)
class Contexto:
    token_id: uuid.UUID
    base: str   # {url_publica}/scim/v2


def _nao_encontrado(tipo: str) -> ErroSCIM:
    return ErroSCIM(404, f"{tipo} não encontrado.")


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


# ------------------------------------------------------------------ token
def novo_token() -> tuple[str, str, str]:
    """(token completo, prefixo, hash do segredo). O token completo é mostrado uma única vez."""
    prefixo = "scim_" + secrets.token_hex(6)
    segredo = secrets.token_urlsafe(32)
    return f"{prefixo}.{segredo}", prefixo, seguranca.hash_token(segredo)


def autenticar(c, cabecalho: str | None) -> dict | None:
    if not cabecalho or cabecalho[:7].lower() != "bearer ":
        return None
    token = cabecalho[7:].strip()
    if not token.startswith("scim_") or "." not in token or len(token) > 200:
        return None
    prefixo, segredo = token.split(".", 1)
    lin = c.execute("SELECT id, segredo_hash, organizacao_id FROM tokens_scim WHERE prefixo = %s AND revogado_em IS NULL",
                    (prefixo,)).fetchone()
    if lin is None or not hmac.compare_digest(lin["segredo_hash"], seguranca.hash_token(segredo)):
        return None
    c.execute("UPDATE tokens_scim SET ultimo_uso = now() WHERE id = %s AND (ultimo_uso IS NULL OR ultimo_uso < now() - interval '1 minute')",
              (lin["id"],))
    return lin


def _auditar(c, ctx: Contexto, acao: str, objeto_tipo: str, objeto_id, detalhe: dict) -> None:
    auditoria.registrar(c, acao=acao, resultado="sucesso", canal="scim", ator_tipo="scim", ator_id=ctx.token_id,
                        objeto_tipo=objeto_tipo, objeto_id=objeto_id, detalhe=detalhe)


# ------------------------------------------------------------------ validação
_EMAIL = re.compile(r"[^@\s\"<>]{1,64}@[^@\s\"<>]{1,189}\.[^@\s\"<>.]{2,63}")


def _email(v) -> str:
    if not isinstance(v, str) or len(v) > 254 or not _EMAIL.fullmatch(v.strip()):
        raise ErroSCIM(400, "userName precisa ser um endereço de e-mail.", "invalidValue")
    return v.strip().lower()


def _booleano(v, campo: str) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in ("true", "false"):   # o Entra ID manda "True"/"False" no PATCH
        return v.strip().lower() == "true"
    raise ErroSCIM(400, f"{campo} precisa ser verdadeiro ou falso.", "invalidValue")


def _texto(v, campo: str, maximo: int = 200) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str) or len(v) > maximo or any(ord(ch) < 32 or ord(ch) == 127 for ch in v):
        raise ErroSCIM(400, f"{campo} inválido.", "invalidValue")
    return v.strip() or None


def _objeto(corpo) -> dict:
    if not isinstance(corpo, dict):
        raise ErroSCIM(400, "O corpo precisa ser um objeto JSON.", "invalidSyntax")
    return corpo


def _sem_esquema(caminho: str, esquema: str) -> str:
    caminho = caminho.strip()
    return caminho[len(esquema) + 1:] if caminho.lower().startswith(esquema.lower() + ":") else caminho


def paginacao(params: dict) -> tuple[int, int]:
    try:
        inicio = int(params.get("startIndex") or 1)
        qtd = int(params["count"]) if params.get("count") not in (None, "") else POR_PAGINA
    except (TypeError, ValueError):
        raise ErroSCIM(400, "startIndex e count precisam ser números inteiros.", "invalidValue") from None
    return max(1, inicio), min(max(0, qtd), MAX_PAGINA)


def _excluidos(params: dict) -> set[str]:
    return {x.strip().lower() for x in (params.get("excludedAttributes") or "").split(",") if x.strip()}


_CLAUSULA = re.compile(r'(?:(?P<attr>[A-Za-z][\w.:-]*)\s+eq\s+"(?P<v>(?:[^"\\]|\\.)*)"'
                       r'|members\[\s*value\s+eq\s+"(?P<m>(?:[^"\\]|\\.)*)"\s*\])', re.IGNORECASE)
_E = re.compile(r"\s+and\s+", re.IGNORECASE)


def ler_filtro(expr: str | None, permitidos: set[str]) -> list[tuple[str, str]]:
    """Filtros aceitos: `atributo eq "valor"`, combinados com `and` (o que Entra ID e Okta usam)."""
    if not expr or not expr.strip():
        return []
    invalido = ErroSCIM(400, 'Filtro não suportado: use atributo eq "valor", combinado com and.', "invalidFilter")
    s, pos, saida = expr.strip(), 0, []
    if len(s) > 1000:
        raise invalido
    while True:
        m = _CLAUSULA.match(s, pos)
        if not m:
            raise invalido
        attr, bruto = ("members.value", m.group("m")) if m.group("m") is not None else (m.group("attr"), m.group("v"))
        try:
            valor = json.loads(f'"{bruto}"')
        except ValueError:
            raise invalido from None
        if attr.lower() not in permitidos:
            raise invalido
        saida.append((attr.lower(), valor))
        pos = m.end()
        if pos == len(s):
            return saida
        e = _E.match(s, pos)
        if not e:
            raise invalido
        pos = e.end()


def _lista(recursos: list[dict], total: int, inicio: int) -> dict:
    return {"schemas": [LISTA], "totalResults": total, "startIndex": inicio, "itemsPerPage": len(recursos), "Resources": recursos}


# ------------------------------------------------------------------ descoberta
def configuracao(c, ctx: Contexto, corpo, params) -> tuple[int, dict, dict | None]:
    return 200, {
        "schemas": [CONFIG],
        "patch": {"supported": True},
        "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
        "filter": {"supported": True, "maxResults": MAX_PAGINA},
        "changePassword": {"supported": False},
        "sort": {"supported": False},
        "etag": {"supported": False},
        "authenticationSchemes": [{"type": "oauthbearertoken", "name": "Token do AutosPDF", "primary": True,
                                   "description": "Token gerado em Administração → Provisionamento (SCIM)."}],
        "meta": {"resourceType": "ServiceProviderConfig", "location": f"{ctx.base}/ServiceProviderConfig"},
    }, None


def _tipos(ctx: Contexto) -> list[dict]:
    return [{"schemas": [TIPO], "id": nome, "name": nome, "endpoint": ponto, "schema": esquema, "description": descr,
             "meta": {"resourceType": "ResourceType", "location": f"{ctx.base}/ResourceTypes/{nome}"}}
            for nome, ponto, esquema, descr in (("User", "/Users", USUARIO, "Conta do AutosPDF"),
                                                ("Group", "/Groups", GRUPO, "Equipe do AutosPDF"))]


def tipos_recurso(c, ctx, corpo, params, nome: str | None = None):
    tipos = _tipos(ctx)
    if nome is None:
        return 200, _lista(tipos, len(tipos), 1), None
    t = next((t for t in tipos if t["id"] == nome), None)
    if t is None:
        raise _nao_encontrado("Tipo de recurso")
    return 200, t, None


def _atributo(nome: str, tipo: str = "string", **kw) -> dict:
    return {"name": nome, "type": tipo, "multiValued": kw.get("multi", False), "required": kw.get("obrigatorio", False),
            "caseExact": kw.get("exato", False), "mutability": kw.get("mutabilidade", "readWrite"), "returned": "default",
            "uniqueness": kw.get("unicidade", "none"), **({"subAttributes": kw["sub"]} if "sub" in kw else {})}


def _esquemas(ctx: Contexto) -> list[dict]:
    usuario = [_atributo("userName", obrigatorio=True, unicidade="server"),
               _atributo("name", "complex", sub=[_atributo("formatted"), _atributo("givenName"), _atributo("familyName")]),
               _atributo("displayName"), _atributo("active", "boolean"),
               _atributo("emails", "complex", multi=True, sub=[_atributo("value"), _atributo("type"), _atributo("primary", "boolean")]),
               _atributo("groups", "complex", multi=True, mutabilidade="readOnly", sub=[_atributo("value"), _atributo("display")])]
    grupo = [_atributo("displayName", obrigatorio=True, unicidade="server"),
             _atributo("members", "complex", multi=True, sub=[_atributo("value"), _atributo("display", mutabilidade="readOnly")])]
    return [{"schemas": [ESQUEMA], "id": eid, "name": nome, "description": descr, "attributes": attrs,
             "meta": {"resourceType": "Schema", "location": f"{ctx.base}/Schemas/{eid}"}}
            for eid, nome, descr, attrs in ((USUARIO, "User", "Conta do AutosPDF", usuario), (GRUPO, "Group", "Equipe do AutosPDF", grupo))]


def esquemas(c, ctx, corpo, params, eid: str | None = None):
    lista = _esquemas(ctx)
    if eid is None:
        return 200, _lista(lista, len(lista), 1), None
    s = next((s for s in lista if s["id"] == eid), None)
    if s is None:
        raise _nao_encontrado("Esquema")
    return 200, s, None


# ------------------------------------------------------------------ contas
def _juntar(*partes) -> str:
    return " ".join(p for p in partes if p)


def _usuario_scim(u: dict, ctx: Contexto, grupos: list[dict] | None) -> dict:
    partes = u["scim_nome"] or {}
    nome = {"formatted": u["nome"], **{k: partes[k] for k in ("givenName", "familyName") if partes.get(k)}}
    r = {"schemas": [USUARIO], "id": str(u["id"]), "userName": u["email"], "name": nome, "displayName": u["nome"],
         "emails": [{"value": u["email"], "type": "work", "primary": True}], "active": bool(u["ativo"]),
         "meta": {"resourceType": "User", "created": _iso(u["criado_em"]), "lastModified": _iso(u["atualizado_em"]),
                  "location": f"{ctx.base}/Users/{u['id']}"}}
    if u["scim_id_externo"]:
        r["externalId"] = u["scim_id_externo"]
    if grupos is not None:
        r["groups"] = [{"value": str(g["id"]), "display": g["nome"], "$ref": f"{ctx.base}/Groups/{g['id']}", "type": "direct"}
                       for g in grupos]
    return r


def _grupos_de(c, ids: list) -> dict:
    saida: dict = {i: [] for i in ids}
    if ids:
        for g in c.execute(f"""SELECT m.usuario_id, e.id, e.nome FROM membros_equipe m JOIN equipes e ON e.id = m.equipe_id
                               WHERE m.usuario_id = ANY(%s) AND {EQUIPES_VISIVEIS} ORDER BY e.nome""", (ids,)).fetchall():
            saida[g["usuario_id"]].append(g)
    return saida


def _usuario(c, uid: str, travar: bool = False) -> dict:
    u = c.execute(f"SELECT u.* FROM usuarios u WHERE u.id::text = %s AND {USUARIOS_VISIVEIS}" + (" FOR NO KEY UPDATE" if travar else ""),
                  (uid,)).fetchone()
    if u is None:
        raise _nao_encontrado("Usuário")
    return u


def _representar_usuario(c, u: dict, ctx: Contexto, params: dict | None = None) -> dict:
    grupos = None if "groups" in _excluidos(params or {}) else _grupos_de(c, [u["id"]])[u["id"]]
    return _usuario_scim(u, ctx, grupos)


FILTROS_USUARIO = {"username": "u.email = lower(%s)", "emails.value": "u.email = lower(%s)", "externalid": "u.scim_id_externo = %s",
                   "id": "u.id::text = %s", "displayname": "u.nome = %s"}


def listar_usuarios(c, ctx, corpo, params):
    clausulas = ler_filtro(params.get("filter"), set(FILTROS_USUARIO))
    inicio, qtd = paginacao(params)
    onde = " AND ".join([USUARIOS_VISIVEIS] + [FILTROS_USUARIO[a] for a, _ in clausulas])
    valores = [v for _, v in clausulas]
    total = c.execute(f"SELECT count(*) AS n FROM usuarios u WHERE {onde}", valores).fetchone()["n"]
    linhas = c.execute(f"SELECT u.* FROM usuarios u WHERE {onde} ORDER BY u.criado_em, u.id OFFSET %s LIMIT %s",
                       [*valores, inicio - 1, qtd]).fetchall() if qtd else []
    grupos = None if "groups" in _excluidos(params) else _grupos_de(c, [u["id"] for u in linhas])
    return 200, _lista([_usuario_scim(u, ctx, grupos[u["id"]] if grupos is not None else None) for u in linhas], total, inicio), None


def obter_usuario(c, ctx, corpo, params, uid: str):
    return 200, _representar_usuario(c, _usuario(c, uid), ctx, params), None


def _ler_usuario(corpo) -> dict:
    corpo = _objeto(corpo)
    nome = corpo.get("name") or {}
    if not isinstance(nome, dict):
        raise ErroSCIM(400, "name precisa ser um objeto.", "invalidValue")
    email = _email(corpo.get("userName"))
    partes = {k: _texto(nome.get(k), f"name.{k}") for k in ("givenName", "familyName")}
    exibido = _texto(corpo.get("displayName"), "displayName") or _texto(nome.get("formatted"), "name.formatted")
    return {"email": email, "partes": {k: v for k, v in partes.items() if v},
            "nome": exibido or _juntar(partes["givenName"], partes["familyName"]) or email.split("@")[0],
            "externo": _texto(corpo.get("externalId"), "externalId", 255),
            "ativo": _booleano(corpo["active"], "active") if "active" in corpo else None}


def _email_livre(c, email: str, exceto=None) -> None:
    if c.execute("SELECT 1 FROM usuarios WHERE email = %s AND id IS DISTINCT FROM %s", (email, exceto)).fetchone():
        raise ErroSCIM(409, "Já existe uma conta com este userName.", "uniqueness")


def _encerrar_acessos(c, uid) -> None:
    contas.encerrar_acessos(c, uid)


def criar_usuario(c, ctx, corpo, params):
    d = _ler_usuario(corpo)
    _email_livre(c, d["email"])
    uid, ativo = uuid.uuid4(), d["ativo"] is not False
    try:
        with c.transaction():
            c.execute(f"""INSERT INTO usuarios (id, email, nome, senha_hash, papel, deve_trocar_senha, ativo, scim_id_externo, scim_nome,
                                                organizacao_id)
                          VALUES (%s, %s, %s, NULL, 'usuario', false, %s, %s, %s::jsonb, {ORGANIZACAO})""",
                      (uid, d["email"], d["nome"], ativo, d["externo"], json.dumps(d["partes"])))
    except psycopg.errors.UniqueViolation:
        raise ErroSCIM(409, "Já existe uma conta com este userName.", "uniqueness") from None
    _auditar(c, ctx, "scim.usuario_criar", "usuario", uid, {"papel": "usuario", "ativo": ativo})
    u = _usuario(c, str(uid))
    return 201, _usuario_scim(u, ctx, []), {"Location": f"{ctx.base}/Users/{uid}"}


def _gravar_usuario(c, ctx, u: dict, novo: dict, campos: set[str]) -> None:
    if not campos:
        return
    if "userName" in campos:
        _email_livre(c, novo["email"], u["id"])
    if "active" in campos and novo["ativo"] and u["desativado_admin_em"] is not None:
        raise ErroSCIM(409, "A conta foi desativada pela administração do AutosPDF, e só ela pode reativá-la.", "mutability")
    try:
        with c.transaction():
            c.execute("""UPDATE usuarios SET email = %s, nome = %s, scim_nome = %s::jsonb, scim_id_externo = %s, ativo = %s,
                                atualizado_em = now() WHERE id = %s""",
                      (novo["email"], novo["nome"], json.dumps(novo["partes"]), novo["externo"], novo["ativo"], u["id"]))
    except psycopg.errors.UniqueViolation:
        raise ErroSCIM(409, "Já existe uma conta com este userName.", "uniqueness") from None
    detalhe: dict = {"campos": sorted(campos)}
    if "active" in campos:
        detalhe["ativo"] = novo["ativo"]
        if not novo["ativo"]:
            _encerrar_acessos(c, u["id"])
    _auditar(c, ctx, "scim.usuario_alterar", "usuario", u["id"], detalhe)


def _estado_usuario(u: dict) -> dict:
    return {"email": u["email"], "nome": u["nome"], "partes": dict(u["scim_nome"] or {}), "externo": u["scim_id_externo"],
            "ativo": bool(u["ativo"])}


def _mudancas(antes: dict, depois: dict) -> set[str]:
    nomes = {"email": "userName", "nome": "displayName", "partes": "name", "externo": "externalId", "ativo": "active"}
    return {nomes[k] for k in nomes if antes[k] != depois[k]}


def substituir_usuario(c, ctx, corpo, params, uid: str):
    u = _usuario(c, uid, travar=True)
    d = _ler_usuario(corpo)
    antes = _estado_usuario(u)
    depois = {"email": d["email"], "nome": d["nome"], "partes": d["partes"], "externo": d["externo"],
              "ativo": antes["ativo"] if d["ativo"] is None else d["ativo"]}
    _gravar_usuario(c, ctx, u, depois, _mudancas(antes, depois))
    return 200, _representar_usuario(c, _usuario(c, uid), ctx, params), None


def _operacoes(corpo) -> list[tuple[str, str | None, object]]:
    corpo = _objeto(corpo)
    ops = corpo.get("Operations")
    if not isinstance(ops, list) or not ops or len(ops) > MAX_OPERACOES:
        raise ErroSCIM(400, f"Operations precisa ser uma lista com 1 a {MAX_OPERACOES} operações.", "invalidValue")
    saida = []
    for op in ops:
        if not isinstance(op, dict) or not isinstance(op.get("op"), str) or op["op"].lower() not in ("add", "replace", "remove"):
            raise ErroSCIM(400, "Cada operação precisa de op igual a add, replace ou remove.", "invalidValue")
        caminho = op.get("path")
        if caminho is not None and (not isinstance(caminho, str) or not caminho.strip() or len(caminho) > 300):
            raise ErroSCIM(400, "path inválido.", "invalidPath")
        if caminho is None and op["op"].lower() == "remove":
            raise ErroSCIM(400, "remove precisa de path.", "noTarget")
        if caminho is None and not isinstance(op.get("value"), dict):
            raise ErroSCIM(400, "Sem path, value precisa ser um objeto.", "invalidValue")
        saida.append((op["op"].lower(), caminho, op.get("value")))
    return saida


def alterar_usuario(c, ctx, corpo, params, uid: str):
    ops = _operacoes(corpo)
    u = _usuario(c, uid, travar=True)
    antes = _estado_usuario(u)
    novo = {**antes, "partes": dict(antes["partes"])}
    nome_explicito: list[str | None] = []    # displayName/name.formatted nesta requisição: o último vale
    partes_antes = _juntar(antes["partes"].get("givenName"), antes["partes"].get("familyName"))

    def aplicar(caminho: str, valor, op: str) -> None:
        k = _sem_esquema(caminho, USUARIO).lower()
        remover = op == "remove"
        if k == "active":
            if remover:
                raise ErroSCIM(400, "active não pode ser removido.", "invalidValue")
            novo["ativo"] = _booleano(valor, "active")
        elif k == "username":
            if remover:
                raise ErroSCIM(400, "userName é obrigatório.", "invalidValue")
            novo["email"] = _email(valor)
        elif k in ("displayname", "name.formatted"):
            nome_explicito.append(None if remover else _texto(valor, caminho))
        elif k in ("name.givenname", "name.familyname"):
            chave = "givenName" if k.endswith("givenname") else "familyName"
            v = None if remover else _texto(valor, caminho)
            if v:
                novo["partes"][chave] = v
            else:
                novo["partes"].pop(chave, None)
        elif k == "name":
            if remover:
                novo["partes"] = {}
                return
            if not isinstance(valor, dict):
                raise ErroSCIM(400, "name precisa ser um objeto.", "invalidValue")
            for sub, v in valor.items():
                aplicar(f"name.{sub}", v, op)
        elif k == "externalid":
            novo["externo"] = None if remover else _texto(valor, "externalId", 255)
        elif k in ("password", "id", "meta") or k.startswith("meta."):
            raise ErroSCIM(400, f"{caminho[:80]} não pode ser alterado pelo SCIM.", "mutability")
        elif k in IGNORADOS or k.startswith(PREFIXOS_IGNORADOS) or k == "schemas":
            return
        else:
            raise ErroSCIM(400, f"Atributo não suportado: {caminho[:80]}", "invalidPath")

    for op, caminho, valor in ops:
        if caminho is None:
            for chave, v in valor.items():
                aplicar(chave, v, op)
        else:
            aplicar(caminho, valor, op)
    partes_depois = _juntar(novo["partes"].get("givenName"), novo["partes"].get("familyName"))
    if nome_explicito:
        novo["nome"] = nome_explicito[-1] or partes_depois or novo["email"].split("@")[0]
    elif partes_depois != partes_antes and antes["nome"] in (partes_antes, ""):   # nome vinha das partes: acompanha
        novo["nome"] = partes_depois or novo["email"].split("@")[0]
    _gravar_usuario(c, ctx, u, novo, _mudancas(antes, novo))
    return 200, _representar_usuario(c, _usuario(c, uid), ctx, params), None


def excluir_usuario(c, ctx, corpo, params, uid: str):
    u = _usuario(c, uid, travar=True)
    c.execute("UPDATE usuarios SET ativo = false, scim_excluido_em = now(), atualizado_em = now() WHERE id = %s", (u["id"],))
    _encerrar_acessos(c, u["id"])
    n = c.execute("DELETE FROM membros_equipe WHERE usuario_id = %s", (u["id"],)).rowcount
    _auditar(c, ctx, "scim.usuario_excluir", "usuario", u["id"], {"equipes_removidas": n})
    return 204, None, None


# ------------------------------------------------------------------ equipes
def _membros_de(c, ids: list) -> dict:
    saida: dict = {i: [] for i in ids}
    if ids:
        for m in c.execute(f"""SELECT m.equipe_id, u.id, u.nome FROM membros_equipe m JOIN usuarios u ON u.id = m.usuario_id
                               WHERE m.equipe_id = ANY(%s) AND {USUARIOS_VISIVEIS} ORDER BY u.nome, u.id""", (ids,)).fetchall():
            saida[m["equipe_id"]].append(m)
    return saida


def _grupo_scim(e: dict, ctx: Contexto, membros: list[dict] | None) -> dict:
    r = {"schemas": [GRUPO], "id": str(e["id"]), "displayName": e["nome"],
         "meta": {"resourceType": "Group", "created": _iso(e["criado_em"]), "location": f"{ctx.base}/Groups/{e['id']}"}}
    if e["scim_id_externo"]:
        r["externalId"] = e["scim_id_externo"]
    if membros is not None:
        r["members"] = [{"value": str(m["id"]), "display": m["nome"], "$ref": f"{ctx.base}/Users/{m['id']}", "type": "User"}
                        for m in membros]
    return r


def _equipe(c, gid: str, travar: bool = False) -> dict:
    e = c.execute(f"SELECT e.* FROM equipes e WHERE e.id::text = %s AND {EQUIPES_VISIVEIS}" + (" FOR UPDATE" if travar else ""),
                  (gid,)).fetchone()
    if e is None:
        raise _nao_encontrado("Grupo")
    return e


def _representar_grupo(c, e: dict, ctx: Contexto, params: dict | None = None) -> dict:
    membros = None if "members" in _excluidos(params or {}) else _membros_de(c, [e["id"]])[e["id"]]
    return _grupo_scim(e, ctx, membros)


FILTROS_GRUPO = {"displayname": "lower(e.nome) = lower(%s)", "externalid": "e.scim_id_externo = %s", "id": "e.id::text = %s",
                 "members.value": f"""EXISTS (SELECT 1 FROM membros_equipe m JOIN usuarios u ON u.id = m.usuario_id
                                       WHERE m.equipe_id = e.id AND m.usuario_id::text = %s AND {USUARIOS_VISIVEIS})"""}


def listar_grupos(c, ctx, corpo, params):
    clausulas = ler_filtro(params.get("filter"), set(FILTROS_GRUPO))
    inicio, qtd = paginacao(params)
    onde = " AND ".join([EQUIPES_VISIVEIS] + [FILTROS_GRUPO[a] for a, _ in clausulas])
    valores = [v for _, v in clausulas]
    total = c.execute(f"SELECT count(*) AS n FROM equipes e WHERE {onde}", valores).fetchone()["n"]
    linhas = c.execute(f"SELECT e.* FROM equipes e WHERE {onde} ORDER BY e.criado_em, e.id OFFSET %s LIMIT %s",
                       [*valores, inicio - 1, qtd]).fetchall() if qtd else []
    membros = None if "members" in _excluidos(params) else _membros_de(c, [e["id"] for e in linhas])
    return 200, _lista([_grupo_scim(e, ctx, membros[e["id"]] if membros is not None else None) for e in linhas], total, inicio), None


def obter_grupo(c, ctx, corpo, params, gid: str):
    return 200, _representar_grupo(c, _equipe(c, gid), ctx, params), None


def _ids_membros(valor, validar: bool = True, c=None) -> list[str]:
    """Valores de `members` ([{"value": id}, ...]). Com validar, cada id precisa ser de conta visível ao SCIM."""
    if isinstance(valor, dict):
        valor = [valor]
    if not isinstance(valor, list) or len(valor) > MAX_MEMBROS:
        raise ErroSCIM(400, f"members precisa ser uma lista com até {MAX_MEMBROS} itens.", "invalidValue")
    ids = []
    for item in valor:
        if not isinstance(item, dict) or not isinstance(item.get("value"), str) or len(item["value"]) > 100:
            raise ErroSCIM(400, "Cada membro precisa de value com o id da conta.", "invalidValue")
        if item["value"] not in ids:
            ids.append(item["value"])
    if validar and ids:
        achados = {r["id"] for r in c.execute(f"SELECT u.id::text AS id FROM usuarios u WHERE u.id::text = ANY(%s) AND {USUARIOS_VISIVEIS}",
                                               (ids,)).fetchall()}
        if achados != set(ids):
            raise ErroSCIM(400, "Membro desconhecido ou fora do alcance do SCIM (contas de administração não entram).",
                           "invalidValue")
    return ids


def _nome_livre(c, nome: str, exceto=None) -> None:
    if c.execute(f"SELECT 1 FROM equipes WHERE lower(nome) = lower(%s) AND id IS DISTINCT FROM %s AND organizacao_id = {ORGANIZACAO}",
                 (nome, exceto)).fetchone():
        raise ErroSCIM(409, "Já existe uma equipe com este displayName.", "uniqueness")


def _nome_grupo(valor) -> str:
    nome = _texto(valor, "displayName")
    if not nome:
        raise ErroSCIM(400, "displayName é obrigatório.", "invalidValue")
    return nome


def _adicionar(c, gid, ids: list[str]) -> int:
    if not ids:
        return 0
    return c.execute(f"""INSERT INTO membros_equipe (equipe_id, usuario_id, papel)
                         SELECT %s, u.id, 'membro' FROM usuarios u WHERE u.id::text = ANY(%s) AND u.organizacao_id = {ORGANIZACAO}
                         ON CONFLICT (equipe_id, usuario_id) DO NOTHING""", (gid, ids)).rowcount


def _remover(c, gid, ids: list[str] | None) -> int:
    """Tira membros (todos os visíveis ao SCIM, se ids for None). Vínculos de contas de administração ficam."""
    filtro, valores = ("", ()) if ids is None else (" AND m.usuario_id::text = ANY(%s)", (ids,))
    return c.execute(f"""DELETE FROM membros_equipe m USING usuarios u
                         WHERE m.usuario_id = u.id AND m.equipe_id = %s AND u.papel <> 'admin'{filtro}""", (gid, *valores)).rowcount


def _substituir(c, gid, ids: list[str]) -> tuple[int, int]:
    removidos = c.execute("""DELETE FROM membros_equipe m USING usuarios u
                             WHERE m.usuario_id = u.id AND m.equipe_id = %s AND u.papel <> 'admin'
                               AND NOT (m.usuario_id::text = ANY(%s))""", (gid, ids)).rowcount
    return _adicionar(c, gid, ids), removidos


def criar_grupo(c, ctx, corpo, params):
    corpo = _objeto(corpo)
    nome = _nome_grupo(corpo.get("displayName"))
    externo = _texto(corpo.get("externalId"), "externalId", 255)
    ids = _ids_membros(corpo.get("members") or [], c=c)
    _nome_livre(c, nome)
    gid = uuid.uuid4()
    try:
        with c.transaction():
            c.execute(f"INSERT INTO equipes (id, nome, scim_id_externo, organizacao_id) VALUES (%s, %s, %s, {ORGANIZACAO})",
                      (gid, nome, externo))
    except psycopg.errors.UniqueViolation:
        raise ErroSCIM(409, "Já existe uma equipe com este displayName.", "uniqueness") from None
    n = _adicionar(c, gid, ids)
    _auditar(c, ctx, "scim.equipe_criar", "equipe", gid, {"membros_adicionados": n})
    return 201, _representar_grupo(c, _equipe(c, str(gid)), ctx), {"Location": f"{ctx.base}/Groups/{gid}"}


def _renomear(c, e: dict, nome: str) -> None:
    if nome != e["nome"]:
        _nome_livre(c, nome, e["id"])
        try:
            with c.transaction():
                c.execute("UPDATE equipes SET nome = %s WHERE id = %s", (nome, e["id"]))
        except psycopg.errors.UniqueViolation:
            raise ErroSCIM(409, "Já existe uma equipe com este displayName.", "uniqueness") from None


def substituir_grupo(c, ctx, corpo, params, gid: str):
    corpo = _objeto(corpo)
    e = _equipe(c, gid, travar=True)
    nome = _nome_grupo(corpo.get("displayName"))
    externo = _texto(corpo.get("externalId"), "externalId", 255)
    campos: set[str] = set()
    adicionados = removidos = 0
    if nome != e["nome"]:
        _renomear(c, e, nome)
        campos.add("displayName")
    if externo != e["scim_id_externo"]:
        c.execute("UPDATE equipes SET scim_id_externo = %s WHERE id = %s", (externo, e["id"]))
        campos.add("externalId")
    if "members" in corpo:   # sem members, a lista atual fica como está
        adicionados, removidos = _substituir(c, e["id"], _ids_membros(corpo.get("members") or [], c=c))
    if campos or adicionados or removidos:
        _auditar(c, ctx, "scim.equipe_alterar", "equipe", e["id"],
                 {"campos": sorted(campos), "membros_adicionados": adicionados, "membros_removidos": removidos})
    return 200, _representar_grupo(c, _equipe(c, gid), ctx, params), None


_MEMBRO = re.compile(r'members\[\s*value\s+eq\s+"([^"]{1,100})"\s*\]', re.IGNORECASE)


def alterar_grupo(c, ctx, corpo, params, gid: str):
    ops = _operacoes(corpo)
    e = _equipe(c, gid, travar=True)
    campos: set[str] = set()
    cont = {"adicionados": 0, "removidos": 0}

    def aplicar(caminho: str, valor, op: str) -> None:
        k = _sem_esquema(caminho, GRUPO).lower()
        membro = _MEMBRO.fullmatch(_sem_esquema(caminho, GRUPO))
        if k == "displayname":
            if op == "remove":
                raise ErroSCIM(400, "displayName é obrigatório.", "invalidValue")
            _renomear(c, e, _nome_grupo(valor))
            e["nome"] = _nome_grupo(valor)
            campos.add("displayName")
        elif k == "externalid":
            c.execute("UPDATE equipes SET scim_id_externo = %s WHERE id = %s",
                      (None if op == "remove" else _texto(valor, "externalId", 255), e["id"]))
            campos.add("externalId")
        elif k == "members":
            if op == "add":
                cont["adicionados"] += _adicionar(c, e["id"], _ids_membros(valor, c=c))
            elif op == "replace":
                a, r = _substituir(c, e["id"], _ids_membros(valor, c=c))
                cont["adicionados"] += a
                cont["removidos"] += r
            else:   # remove: com value, só os listados; sem value, todos os visíveis ao SCIM
                cont["removidos"] += _remover(c, e["id"], None if valor is None else _ids_membros(valor, validar=False))
        elif membro:
            if op != "remove":
                raise ErroSCIM(400, "Use add em members para incluir membros.", "invalidPath")
            cont["removidos"] += _remover(c, e["id"], [membro.group(1)])
        elif k in ("id", "meta") or k.startswith("meta."):
            raise ErroSCIM(400, f"{caminho[:80]} não pode ser alterado pelo SCIM.", "mutability")
        elif k == "schemas":
            return
        else:
            raise ErroSCIM(400, f"Atributo não suportado: {caminho[:80]}", "invalidPath")

    for op, caminho, valor in ops:
        if caminho is None:
            for chave, v in valor.items():
                aplicar(chave, v, op)
        else:
            aplicar(caminho, valor, op)
    if campos or cont["adicionados"] or cont["removidos"]:
        _auditar(c, ctx, "scim.equipe_alterar", "equipe", e["id"],
                 {"campos": sorted(campos), "membros_adicionados": cont["adicionados"], "membros_removidos": cont["removidos"]})
    return 200, _representar_grupo(c, _equipe(c, gid), ctx, params), None


def excluir_grupo(c, ctx, corpo, params, gid: str):
    e = _equipe(c, gid, travar=True)
    removidos = _remover(c, e["id"], None)
    marcado = f"{e['nome']} (removida pelo provedor em {hoje():%Y-%m-%d}, {str(e['id'])[:8]})"
    c.execute("UPDATE equipes SET scim_excluido_em = now(), nome = %s WHERE id = %s", (marcado, e["id"]))
    _auditar(c, ctx, "scim.equipe_excluir", "equipe", e["id"], {"membros_removidos": removidos})
    return 204, None, None
