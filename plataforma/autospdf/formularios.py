"""Formulários de PDF (AcroForm) sobre as rotas /api/v1/form do núcleo.

O núcleo ignora em silêncio campos e opções inexistentes e aceita texto acima do limite (medido em 2026-12-20). Aqui os
pedidos são conferidos contra os campos reais antes do envio, e o resultado é relido e comparado depois.

Posições: frações (0 a 1) da página como ela aparece na tela, a partir do canto superior esquerdo.
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any

from pypdf import PageObject, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, NullObject, NumberObject, StreamObject

from .adaptadores.stirling import ErroNucleo, Stirling
from .ferramentas_pdf import ErroPdf, _caixa, _leitor, _leitor_direto, _para_pagina_sem_rotacao, _rotacao, pagina_em
from .layout import _editar

TIPOS = {"texto": "text", "caixa": "checkbox", "lista": "combobox", "opcoes": "radio", "lista_multipla": "listbox", "assinatura": "signature"}
_DO_NUCLEO = {**{v: k for k, v in TIPOS.items()}, "button": "botao"}
_COM_OPCOES = ("lista", "opcoes", "lista_multipla")
_PREENCHIVEIS = ("texto", "caixa", "lista", "opcoes", "lista_multipla")
MAX_CAMPOS = 2000
MAX_NOS_FORMULARIO = 50_000


class ValorInvalido(Exception):
    """Pedido malformado, percebido antes de enfileirar."""


# ---------------------------------------------------------------------------- validação do pedido
def _texto(v: Any, maximo: int, o_que: str, vazio: bool = False) -> str:
    if not isinstance(v, str) or len(v) > maximo or "\x00" in v or (not vazio and not v.strip()):
        raise ValorInvalido(f"{o_que}: informe um texto de até {maximo} caracteres.")
    return v if vazio else v.strip()


def _nome_campo(v: Any) -> str:
    nome = _texto(v, 100, "Nome do campo")
    if "." in nome or any(ord(c) < 32 for c in nome):
        raise ValorInvalido("O nome do campo não pode ter ponto nem quebra de linha.")
    return nome


def _logico(v: Any, o_que: str) -> bool:
    if not isinstance(v, bool):
        raise ValorInvalido(f"{o_que}: use verdadeiro ou falso.")
    return v


def validar_valores(v: Any) -> dict:
    if not isinstance(v, dict) or not v or len(v) > MAX_CAMPOS:
        raise ValorInvalido("Informe ao menos um campo, como {nome do campo: valor}.")
    saida: dict[str, Any] = {}
    for nome, valor in v.items():
        _texto(nome, 500, "Nome do campo")
        if isinstance(valor, list):
            if len(valor) > 200:
                raise ValorInvalido(f"“{nome}”: opções demais.")
            valor = [_texto(i, 500, f"“{nome}”") for i in valor]
        elif not isinstance(valor, bool):
            valor = _texto("" if valor is None else str(valor) if isinstance(valor, (int, float)) else valor, 20_000, f"“{nome}”", vazio=True)
            valor = valor.replace("\r\n", "\n").replace("\r", "\n")
        saida[nome] = valor
    return saida


_CHAVES_NOVO = {"tipo", "nome", "rotulo", "pagina", "x", "y", "largura", "altura", "obrigatorio", "multilinha", "maximo", "opcoes"}


def validar_novos(v: Any) -> list[dict]:
    if not isinstance(v, list) or not v or len(v) > 500:
        raise ValorInvalido("Desenhe ao menos um campo na página.")
    saida, nomes = [], set()
    for item in v:
        if not isinstance(item, dict) or set(item) - _CHAVES_NOVO or item.get("tipo") not in TIPOS:
            raise ValorInvalido("Campo inválido: confira o tipo e as informações.")
        nome = _nome_campo(item.get("nome"))
        if nome in nomes:
            raise ValorInvalido(f"O nome “{nome}” está repetido.")
        nomes.add(nome)
        pagina = item.get("pagina")
        if isinstance(pagina, bool) or not isinstance(pagina, int) or not 1 <= pagina <= 100_000:
            raise ValorInvalido(f"“{nome}”: página inválida.")
        area = [item.get(k) for k in ("x", "y", "largura", "altura")]
        if any(isinstance(n, bool) or not isinstance(n, (int, float)) for n in area):
            raise ValorInvalido(f"“{nome}”: posição inválida.")
        x, y, w, h = (float(n) for n in area)
        if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1 and x + w <= 1.0001 and y + h <= 1.0001):
            raise ValorInvalido(f"“{nome}”: a posição precisa caber na página.")
        campo = {"tipo": item["tipo"], "nome": nome, "pagina": pagina, "x": x, "y": y, "largura": w, "altura": h,
                 "rotulo": _texto(item.get("rotulo") or nome, 200, "Rótulo"),
                 "obrigatorio": _logico(item.get("obrigatorio", False), "Obrigatório"),
                 "multilinha": _logico(item.get("multilinha", False), "Várias linhas")}
        if item["tipo"] in _COM_OPCOES:
            opcoes = item.get("opcoes")
            if not isinstance(opcoes, list) or not 1 <= len(opcoes) <= 100:
                raise ValorInvalido(f"“{nome}”: informe de 1 a 100 opções.")
            opcoes = [_texto(o, 100, f"Opção de “{nome}”") for o in opcoes]
            if len(set(opcoes)) != len(opcoes) or any("," in o for o in opcoes if item["tipo"] == "lista_multipla"):
                raise ValorInvalido(f"“{nome}”: as opções não podem se repetir nem, na lista múltipla, ter vírgula.")
            campo["opcoes"] = opcoes
        if item.get("maximo") is not None:
            if isinstance(item["maximo"], bool) or not isinstance(item["maximo"], int) or not 1 <= item["maximo"] <= 10_000:
                raise ValorInvalido(f"“{nome}”: limite de caracteres inválido.")
            campo["maximo"] = item["maximo"]
        saida.append(campo)
    return saida


def validar_alteracoes(v: Any) -> list[dict]:
    if not isinstance(v, list) or not v or len(v) > MAX_CAMPOS:
        raise ValorInvalido("Informe ao menos uma alteração.")
    saida, vistos = [], set()
    for item in v:
        if not isinstance(item, dict) or set(item) - {"campo", "novo_nome", "rotulo", "obrigatorio", "somente_leitura", "excluir"}:
            raise ValorInvalido("Alteração inválida.")
        campo = _texto(item.get("campo"), 500, "Campo")
        if campo in vistos:
            raise ValorInvalido(f"“{campo}” aparece mais de uma vez.")
        vistos.add(campo)
        a: dict[str, Any] = {"campo": campo}
        if _logico(item.get("excluir", False), "Excluir"):
            a["excluir"] = True
        else:
            if item.get("novo_nome"):
                a["novo_nome"] = _nome_campo(item["novo_nome"])
            if item.get("rotulo") is not None:
                a["rotulo"] = _texto(item["rotulo"], 200, "Rótulo")
            for k in ("obrigatorio", "somente_leitura"):
                if item.get(k) is not None:
                    a[k] = _logico(item[k], k)
            if len(a) == 1:
                raise ValorInvalido(f"“{campo}”: diga o que mudar.")
        saida.append(a)
    return saida


# ---------------------------------------------------------------------------- leitura
def _na_tela(rot: int, x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
    """Inverso de _para_pagina_sem_rotacao: frações da página sem rotação para a página exibida."""
    if rot == 90:
        return 1 - y - h, x, h, w
    if rot == 180:
        return 1 - x - w, 1 - y - h, w, h
    if rot == 270:
        return y, 1 - x - w, h, w
    return x, y, w, h


class NomesLivres:
    """Nome, "nome 2", "nome 3"... sem repetir os que já existem. Continua de onde parou em cada nome de base: um PDF com
    milhares de campos iguais não multiplica a procura por lacuna."""

    def __init__(self, existentes: set[str]) -> None:
        self.existentes, self.proximo = existentes, {}

    def novo(self, base: str) -> str:
        n = self.proximo.get(base, 1)
        nome = base if n == 1 else f"{base} {n}"
        while nome in self.existentes:
            n += 1
            nome = f"{base} {n}"
        self.proximo[base] = n + 1
        self.existentes.add(nome)
        return nome


def sugerir(dados: bytes, lacunas: list[dict]) -> list[dict]:
    """Lacunas achadas pelo PdfCraft → campos prontos para `validar_novos`, na posição da página exibida."""
    leitor = _leitor(dados)
    livres, saida = NomesLivres(set(leitor.get_fields() or {})), []
    for c in lacunas:
        if c["pagina"] > len(leitor.pages):
            continue
        p = leitor.pages[c["pagina"] - 1]
        x0, y0, w, h = _caixa(p)
        a, b, d, e = c["retangulo"]
        esq, dir_ = (min(1.0, max(0.0, (v - x0) / w)) for v in (min(a, d), max(a, d)))
        alto, baixo = (min(1.0, max(0.0, (y0 + h - v) / h)) for v in (max(b, e), min(b, e)))
        if dir_ - esq < 0.002 or baixo - alto < 0.002:
            continue  # fora da parte visível da página
        x, y, lw, lh = (round(v, 5) for v in _na_tela(_rotacao(p), esq, alto, dir_ - esq, baixo - alto))
        base = " ".join("".join(ch if ch.isprintable() and ch != "." else " " for ch in c["nome"]).split())[:90] or "Campo"
        nome = livres.novo(base)
        campo = {"tipo": c["tipo"], "nome": nome, "rotulo": base, "pagina": c["pagina"], "x": x, "y": y, "largura": lw, "altura": lh}
        if c["tipo"] == "texto" and c["casas"]:
            campo["maximo"] = min(c["casas"], 10_000)
        saida.append(campo)
    return saida


def existentes(dados, paginas: list[int] | None = None, onde: list[list[int]] | None = None
               ) -> tuple[set[str], dict[int, list[tuple[float, float, float, float]]]]:
    """Nomes dos campos do PDF e a posição de cada um, por página, em frações da página exibida. De um arquivo de acesso direto,
    as posições só em `paginas`, que com `onde` (info_paginas) são abertas sem percorrer as outras."""
    leitor = _leitor(dados) if isinstance(dados, bytes) else _leitor_direto(dados)
    posicoes: dict[int, list[tuple[float, float, float, float]]] = {}
    for n in paginas or range(1, len(leitor.pages) + 1):
        if onde and not leitor.is_encrypted:
            p = PageObject(leitor)
            p.update(pagina_em(leitor, onde[n - 1]))
        else:
            p = leitor.pages[n - 1]
        x0, y0, w, h = _caixa(p)
        for a in p.get("/Annots") or []:
            a = a.get_object()
            if a.get("/Subtype") != "/Widget" or len(a.get("/Rect") or []) != 4:
                continue
            r = [float(v) for v in a["/Rect"]]
            esq, dir_, alto, baixo = min(r[0], r[2]), max(r[0], r[2]), max(r[1], r[3]), min(r[1], r[3])
            posicoes.setdefault(n, []).append(_na_tela(_rotacao(p), (esq - x0) / w, (y0 + h - alto) / h, (dir_ - esq) / w, (alto - baixo) / h))
    return set(leitor.get_fields() or {}), posicoes


def _valor(tipo: str, bruto: str | None) -> Any:
    if tipo == "caixa":
        return bool(bruto) and bruto != "Off"
    if tipo == "lista_multipla":
        return [s for s in (bruto or "").split(",") if s]
    if tipo == "opcoes":
        return "" if bruto in (None, "Off") else bruto
    return (bruto or "").replace("\r\n", "\n").replace("\r", "\n")


def campos_de_assinatura(leitor) -> list[dict]:
    """Campos de assinatura do PDF, na ordem do formulário: nome completo, se já foi assinado, e o lugar dele (página e retângulo, na página
    sem giro), que falta quando o campo não aparece. A árvore vem do documento: nada de seguir ciclos nem listas sem fim."""
    acro = _objeto(leitor.trailer["/Root"].get_object().get("/AcroForm"))
    onde: dict[int, int] = {}
    achados, fila, vistos = [], [], set()
    if isinstance(acro, DictionaryObject):
        fila = [(x, "", None, 0) for x in reversed(_lista(acro.get("/Fields")))]
    while fila and len(vistos) < MAX_NOS_FORMULARIO and len(achados) < MAX_CAMPOS:
        ref, pai, tipo, nivel = fila.pop()
        campo, marca = _objeto(ref), getattr(ref, "idnum", None) or id(ref)
        if marca in vistos or not isinstance(campo, DictionaryObject) or nivel > 50:
            continue
        vistos.add(marca)
        parte = campo.get("/T")
        nome = ".".join(x for x in (pai, str(parte) if parte is not None else "") if x)
        tipo = campo.get("/FT") or tipo
        filhos = _lista(campo.get("/Kids"))
        com_nome = [k for k in filhos if isinstance(_objeto(k), DictionaryObject) and "/T" in _objeto(k)]
        if com_nome:
            fila += [(k, nome, tipo, nivel + 1) for k in reversed(com_nome)]
            continue
        if tipo != "/Sig":
            continue
        if not onde:   # a página não vem escrita em todo campo: vale a lista de anotações de cada uma
            for n, p in enumerate(leitor.pages, 1):
                for a in _lista(p.get("/Annots")):
                    onde.setdefault(getattr(a, "idnum", None) or id(a), n)
        item = {"nome": nome, "assinado": _objeto(campo.get("/V")) is not None}
        for w in filhos or [ref]:
            r, n = _lista((_objeto(w) or {}).get("/Rect")), onde.get(getattr(w, "idnum", None) or id(w))
            try:
                r = [float(v) for v in r]
            except (TypeError, ValueError):
                continue
            if n and len(r) == 4 and abs(r[2] - r[0]) > 0 and abs(r[3] - r[1]) > 0:
                item.update(pagina=n, retangulo=[min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3])])
                break
        achados.append(item)
    return achados


def _objeto(v):
    v = v.get_object() if v is not None else None
    return None if isinstance(v, NullObject) else v


def _lista(v) -> list:
    v = _objeto(v)
    return list(v) if isinstance(v, ArrayObject) else []


def ler(stirling: Stirling, dados: bytes) -> dict:
    """Campos do formulário, com tipo, valor, opções e posição. `xfa` avisa que há também um formulário XFA."""
    leitor = _leitor(dados)
    raiz = leitor.trailer["/Root"].get_object()
    acro = raiz.get("/AcroForm")
    acro = acro.get_object() if acro is not None else None
    if acro is None:
        return {"campos": [], "xfa": False}
    r = stirling.chamar("/api/v1/form/fields-with-coordinates", [("entrada.pdf", dados)], nome_campo="file")
    paginas = [(_rotacao(p), _caixa(p)) for p in leitor.pages]
    assinados = {c["nome"]: c["assinado"] for c in campos_de_assinatura(leitor)}
    campos = []
    for c in json.loads(r.conteudo)[:MAX_CAMPOS]:
        tipo = _DO_NUCLEO.get(c.get("type"), "outro")
        if tipo == "lista_multipla" and not c.get("multiSelect"):
            tipo = "lista"
        opcoes = c.get("options") or []
        rotulos = c.get("displayOptions") or opcoes
        posicoes = []
        for w in c.get("widgets") or []:
            i = w["pageIndex"]
            if not 0 <= i < len(paginas):
                continue
            rot, (_, _, larg, alt) = paginas[i]
            x, y, lw, lh = _na_tela(rot, w["x"] / larg, w["y"] / alt, w["width"] / larg, w["height"] / alt)
            posicoes.append({"pagina": i + 1, "x": round(x, 5), "y": round(y, 5), "largura": round(lw, 5), "altura": round(lh, 5)})
        campos.append({"nome": c["name"], "rotulo": c.get("label") or c["name"], "tipo": tipo, "valor": _valor(tipo, c.get("value")),
                       "opcoes": [{"valor": a, "rotulo": b} for a, b in zip(opcoes, rotulos)], "obrigatorio": bool(c.get("required")),
                       "somente_leitura": bool(c.get("readOnly")), "multipla": bool(c.get("multiSelect")),
                       "multilinha": bool(c.get("multiline")), "maximo": c.get("maxLength"), "posicoes": posicoes,
                       **({"assinado": assinados.get(c["name"], False)} if tipo == "assinatura" else {})})
    return {"campos": campos, "xfa": "/XFA" in acro}


def _exigir(stirling: Stirling, dados: bytes) -> dict[str, dict]:
    campos = {c["nome"]: c for c in ler(stirling, dados)["campos"]}
    if not campos:
        raise ErroPdf("sem_formulario", "Este PDF não tem campos de formulário.")
    return campos


def _campo(campos: dict[str, dict], nome: str) -> dict:
    if nome not in campos:
        raise ErroPdf("campo_inexistente", f"O campo “{nome}” não existe neste PDF.")
    return campos[nome]


def _sem_xfa(dados: bytes) -> bytes:
    """Leitores com suporte a XFA dariam preferência à camada antiga e esconderiam a mudança."""
    acro = _leitor(dados).trailer["/Root"].get_object().get("/AcroForm")
    if acro is None or "/XFA" not in acro.get_object():
        return dados
    return _editar(dados, lambda w: w._root_object["/AcroForm"].pop("/XFA", None), "Não foi possível atualizar o formulário deste PDF.")


def _enviar(stirling: Stirling, rota: str, dados: bytes, parte: str, conteudo: Any) -> bytes:
    corpo = json.dumps(conteudo, ensure_ascii=False).encode("utf-8")
    return _sem_xfa(stirling.chamar(f"/api/v1/form/{rota}", [("entrada.pdf", dados)], nome_campo="file",
                                    anexos=[(parte, "pedido.json", corpo, "application/json")]).conteudo)


# ---------------------------------------------------------------------------- preencher
def _conferir_valor(c: dict, valor: Any) -> Any:
    """Valor no tipo do campo, ou um erro que diz o que corrigir."""
    r, tipo = c["rotulo"], c["tipo"]
    if tipo not in _PREENCHIVEIS:
        raise ErroPdf("campo_nao_preenchivel", f"“{r}” não é um campo de preencher (botão ou assinatura).")
    if c["somente_leitura"]:
        raise ErroPdf("campo_somente_leitura", f"“{r}” está bloqueado. Use “Desbloquear formulário” antes.")
    opcoes = {o["valor"] for o in c["opcoes"]}
    if tipo == "caixa":
        if not isinstance(valor, bool):
            raise ErroPdf("opcao_invalida", f"“{r}” é uma caixa de seleção: marque ou desmarque.")
        return valor
    if tipo == "lista_multipla":
        valor = valor if isinstance(valor, list) else [valor] if isinstance(valor, str) and valor else []
        if not set(valor) <= opcoes:
            raise ErroPdf("opcao_invalida", f"“{r}”: escolha entre as opções do campo.")
        return valor
    if not isinstance(valor, str):
        raise ErroPdf("opcao_invalida", f"“{r}”: informe um texto.")
    if tipo in ("lista", "opcoes") and valor and valor not in opcoes:
        raise ErroPdf("opcao_invalida", f"“{r}”: escolha entre as opções do campo.")
    if c["maximo"] and len(valor) > c["maximo"]:
        raise ErroPdf("texto_longo_demais", f"“{r}” aceita até {c['maximo']} caracteres.")
    return valor


def _igual(a: Any, b: Any) -> bool:
    return set(a) == set(b) if isinstance(a, list) else a.strip() == b.strip() if isinstance(a, str) else a == b


def preencher(stirling: Stirling, dados: bytes, valores: dict, achatar: bool) -> tuple[bytes, dict]:
    campos = _exigir(stirling, dados)
    novos = {nome: _conferir_valor(_campo(campos, nome), v) for nome, v in valores.items()}
    try:
        saida = _enviar(stirling, "fill", dados, "data", {n: ",".join(v) if isinstance(v, list) else v for n, v in novos.items()})
    except ErroNucleo as e:
        for nome, v in novos.items():
            fora = [ch for ch in v if ch != "\n" and not ch.encode("cp1252", "ignore")] if isinstance(v, str) else []
            if fora and e.codigo == "falha_nucleo":
                raise ErroPdf("caracteres_nao_aceitos", f"“{campos[nome]['rotulo']}” tem caracteres que a fonte do formulário não aceita: "
                              + " ".join(sorted(set(fora))[:10])) from None
        raise
    depois = {c["nome"]: c for c in ler(stirling, saida)["campos"]}
    for nome, v in novos.items():
        if nome not in depois or not _igual(v, depois[nome]["valor"]):
            raise ErroPdf("conferencia_divergente", f"“{campos[nome]['rotulo']}” não ficou com o valor informado. O resultado foi descartado.")
    vazios = [c["rotulo"] for c in depois.values() if c["obrigatorio"] and c["valor"] in ("", False, [])]
    if achatar:
        saida = stirling.chamar("/api/v1/misc/flatten", [("entrada.pdf", saida)], [("flattenOnlyForms", "true")]).conteudo
    return saida, {"estado": "conferida", "campos": len(novos), "obrigatorios_vazios": vazios[:50]}


# ---------------------------------------------------------------------------- criar e editar
_PENTE = 1 << 24  # sinalizador Comb: uma letra por casa


def _ajustar_novos(dados: bytes, nomes: set[str]) -> bytes:
    """Acerta o que o núcleo não faz ao criar campos: liga o modo "pente" em todo campo com limite de caracteres, e em
    página com /Rotate não diz a rotação do campo (/MK /R), que sairia deitado."""
    def acao(w: PdfWriter) -> None:
        for p in w.pages:
            rot = _rotacao(p)
            for ref in (p["/Annots"] if "/Annots" in p else ()):
                a = ref.get_object()
                dono = a if "/T" in a else a["/Parent"].get_object() if "/Parent" in a else a
                if a.get("/Subtype") != "/Widget" or str(dono.get("/T")) not in nomes:
                    continue
                if "/MaxLen" in dono:
                    dono[NameObject("/Ff")] = NumberObject(int(dono.get("/Ff", 0)) & ~_PENTE)
                if not rot:
                    continue
                mk = DictionaryObject(a["/MK"].get_object()) if "/MK" in a else DictionaryObject()
                mk[NameObject("/R")] = NumberObject(rot)
                a[NameObject("/MK")] = mk
                estados = a["/AP"].get_object().get("/N") if "/AP" in a else None
                estados = estados.get_object() if estados is not None else None
                if isinstance(estados, StreamObject):  # desenho vazio, sem rotação: o núcleo o reaproveitaria ao preencher
                    a.pop("/AP", None)
                elif isinstance(estados, DictionaryObject):  # caixas e opções já vêm desenhadas
                    m = {90: (0, 1, -1, 0, 0, 0), 180: (-1, 0, 0, -1, 0, 0), 270: (0, -1, 1, 0, 0, 0)}[rot]
                    for e in estados.values():
                        e.get_object()[NameObject("/Matrix")] = ArrayObject([FloatObject(v) for v in m])

    return _editar(dados, acao, "Não foi possível ajustar os campos novos.")


def criar(stirling: Stirling, dados: bytes, novos: list[dict]) -> tuple[bytes, dict]:
    existentes = {c["nome"] for c in ler(stirling, dados)["campos"]}
    paginas = _leitor(dados).pages
    pedido = []
    for c in novos:
        if c["nome"] in existentes:
            raise ErroPdf("campo_repetido", f"Já existe um campo chamado “{c['nome']}” neste PDF.")
        if c["pagina"] > len(paginas):
            raise ErroPdf("pagina_inexistente", f"A página {c['pagina']} não existe: o PDF tem {len(paginas)} página(s).")
        p = paginas[c["pagina"] - 1]
        _, _, larg, alt = _caixa(p)
        x, y, w, h = _para_pagina_sem_rotacao(_rotacao(p), c["x"], c["y"], c["largura"], c["altura"])
        pedido.append({"name": c["nome"], "label": c["rotulo"], "tooltip": c["rotulo"], "type": TIPOS[c["tipo"]], "pageIndex": c["pagina"] - 1,
                       "x": x * larg, "y": (1 - y - h) * alt, "width": w * larg, "height": h * alt, "required": c["obrigatorio"],
                       "multiline": c["multilinha"], "multiSelect": c["tipo"] == "lista_multipla", "options": c.get("opcoes"),
                       "maxLength": c.get("maximo")})
    saida = _ajustar_novos(_enviar(stirling, "add-fields", dados, "fields", pedido), {c["nome"] for c in novos})
    depois = {c["nome"]: c["tipo"] for c in ler(stirling, saida)["campos"]}
    for c in novos:
        if depois.get(c["nome"]) != c["tipo"]:
            raise ErroPdf("conferencia_divergente", f"O campo “{c['nome']}” não pôde ser criado. O resultado foi descartado.")
    return saida, {"estado": "conferida", "campos": len(novos)}


def editar(stirling: Stirling, dados: bytes, alteracoes: list[dict]) -> tuple[bytes, dict]:
    campos = _exigir(stirling, dados)
    modificar, excluir, esperado = [], [], dict(campos)
    for a in alteracoes:
        c = _campo(campos, a["campo"])
        esperado.pop(a["campo"])
        if a.get("excluir"):
            excluir.append(a["campo"])
            continue
        nome = a["campo"]
        if "novo_nome" in a:
            pai, ponto, _ = nome.rpartition(".")
            nome = f"{pai}{ponto}{a['novo_nome']}"
        if nome != a["campo"] and (nome in campos or nome in esperado):
            raise ErroPdf("campo_repetido", f"Já existe um campo chamado “{nome}” neste PDF.")
        modificar.append({"targetName": a["campo"], **{k: a[v] for k, v in (("name", "novo_nome"), ("label", "rotulo"), ("tooltip", "rotulo"),
                                                                          ("required", "obrigatorio"), ("readOnly", "somente_leitura")) if v in a}})
        esperado[nome] = {**c, **{k: a[k] for k in ("rotulo", "obrigatorio", "somente_leitura") if k in a}}
    saida = _enviar(stirling, "edit-fields", dados, "edits", {"add": [], "modify": modificar, "delete": excluir})
    depois = {c["nome"]: c for c in ler(stirling, saida)["campos"]}
    for nome in set(esperado) ^ set(depois):
        raise ErroPdf("conferencia_divergente", f"O campo “{nome}” não ficou como pedido. O resultado foi descartado.")
    for nome, c in esperado.items():
        if any(not _igual(c[k], depois[nome][k]) for k in ("valor", "obrigatorio", "somente_leitura")):
            raise ErroPdf("conferencia_divergente", f"O campo “{nome}” não ficou como pedido. O resultado foi descartado.")
    return saida, {"estado": "conferida", "campos": len(alteracoes)}


# ---------------------------------------------------------------------------- exportar
def _celula(v: Any) -> str:
    """Texto seguro para planilha: o apóstrofo impede que um valor digitado no formulário vire fórmula."""
    t = ("Sim" if v else "Não") if isinstance(v, bool) else ", ".join(v) if isinstance(v, list) else str(v)
    return "'" + t if t[:1] in ("=", "+", "-", "@", "\t", "\r") else t


def exportar(stirling: Stirling, dados: bytes, formato: str) -> bytes:
    campos = _exigir(stirling, dados)
    if formato == "xlsx":  # o núcleo grava todas as células como texto
        return stirling.chamar("/api/v1/form/extract-xlsx", [("entrada.pdf", dados)], nome_campo="file").conteudo
    saida = io.StringIO()
    w = csv.writer(saida, delimiter=";", lineterminator="\r\n")
    w.writerow(["Campo", "Rótulo", "Tipo", "Página", "Valor"])
    for c in campos.values():
        pagina = c["posicoes"][0]["pagina"] if c["posicoes"] else ""
        w.writerow([_celula(c["nome"]), _celula(c["rotulo"]), c["tipo"], pagina, _celula(c["valor"])])
    return saida.getvalue().encode("utf-8-sig")  # BOM: o Excel reconhece os acentos
