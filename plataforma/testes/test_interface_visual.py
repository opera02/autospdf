"""Regras do sistema visual (docs/design.md), conferidas nos arquivos da interface, sem navegador.

O que depende de medida na tela (largura, corte de texto, tamanho do alvo) fica em relatorios/interface/.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"
FOLHAS = ["estilo.css", "celular.css"]


def _css(nome: str) -> str:
    """Folha de estilos sem comentários, com as linhas no lugar."""
    texto = (WEB / nome).read_text(encoding="utf-8")
    return re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), texto, flags=re.S)


def _onde(texto: str, m: re.Match) -> str:
    return f"linha {texto.count(chr(10), 0, m.start()) + 1}: {m.group().strip()[:90]}"


# ------------------------------------------------------------------ letras
def _escala() -> dict[str, float]:
    return {n: float(v) for n, v in re.findall(r"--font-size-([\w-]+):\s*([\d.]+)rem", _css("tokens.css"))}


def test_escala_de_letras_e_curta_e_nada_fica_abaixo_de_12px():
    escala = _escala()
    assert 4 <= len(escala) <= 6, escala
    assert min(escala.values()) * 16 >= 12, escala
    tamanhos = sorted(escala.values())
    assert tamanhos == list(dict.fromkeys(tamanhos)), "degraus repetidos"


@pytest.mark.parametrize("folha", FOLHAS)
def test_toda_letra_sai_da_escala(folha):
    texto = _css(folha)
    fora = [_onde(texto, m) for m in re.finditer(r"font-size:\s*([^;}]+)", texto)
            if not re.fullmatch(r"var\(--font-size-[\w-]+\)|16px", m.group(1).replace("!important", "").strip())]
    assert not fora, "\n".join(fora)
    pesos = [_onde(texto, m) for m in re.finditer(r"font-weight:\s*(\d+)", texto)]
    assert not pesos, "\n".join(pesos)


# ------------------------------------------------------------------ cores
@pytest.mark.parametrize("folha", FOLHAS)
def test_cores_so_em_tokens(folha):
    """Cor escrita à mão não acompanha a troca de tema. Todas moram em tokens.css, inclusive as marcas sobre a página."""
    texto = _css(folha)
    fora = [_onde(texto, m) for m in re.finditer(r"#[0-9a-fA-F]{3,8}\b(?=[\s;,)])|rgba?\([^)]*\)", texto)]
    assert not fora, "\n".join(fora)


@pytest.mark.parametrize("folha", FOLHAS)
def test_variaveis_usadas_existem_e_dispensam_reserva(folha):
    texto = _css(folha)
    definidas = set(re.findall(r"(--[\w-]+)\s*:", _css("tokens.css")))
    usadas = set(re.findall(r"var\((--[\w-]+)", texto))
    assert usadas <= definidas, usadas - definidas
    reservas = [_onde(texto, m) for m in re.finditer(r"var\(--[\w-]+\s*,[^)]*\)", texto)]
    assert not reservas, "\n".join(reservas)


def _tema(nome: str) -> dict[str, str]:
    texto = _css("tokens.css")
    valores: dict[str, str] = {}
    for seletor, corpo in re.findall(r"([^{}]+)\{([^{}]*)\}", texto):
        seletores = [s.strip() for s in seletor.split(",")]
        if ":root" in seletores or f'[data-theme="{nome}"]' in seletores:
            valores.update({k: v.strip() for k, v in re.findall(r"(--[\w-]+):\s*([^;]+);", corpo)})
    return valores


def _cor(valor: str, tema: dict[str, str]) -> tuple[float, float, float, float]:
    valor = valor.strip()
    if m := re.fullmatch(r"var\((--[\w-]+)\)", valor):
        return _cor(tema[m.group(1)], tema)
    if valor == "transparent":
        return (0, 0, 0, 0)
    if m := re.fullmatch(r"#([0-9a-fA-F]{6})", valor):
        return (*(int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4)), 1)
    if m := re.fullmatch(r"color-mix\(in srgb, (.+?) (\d+)%, (.+)\)", valor):
        a, b, p = _cor(m.group(1), tema), _cor(m.group(3), tema), int(m.group(2)) / 100
        alfa = a[3] * p + b[3] * (1 - p)
        return (*((a[i] * a[3] * p + b[i] * b[3] * (1 - p)) / alfa if alfa else 0 for i in range(3)), alfa)
    raise AssertionError(f"cor que o teste não sabe ler: {valor}")


def _contraste(frente: str, fundo: str, tema: dict[str, str], base: str = "--c-surface") -> float:
    def sobre(cor, baixo):
        return tuple(cor[i] * cor[3] + baixo[i] * (1 - cor[3]) for i in range(3))

    def luz(cor):
        c = [v / 255 for v in cor]
        c = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    piso = _cor(tema[base], tema)
    baixo = sobre(_cor(tema[fundo], tema), piso)
    cima = sobre(_cor(tema[frente], tema), baixo)
    x, y = sorted((luz(cima), luz(baixo)), reverse=True)
    return (x + 0.05) / (y + 0.05)


def test_o_medidor_de_contraste_acusa_o_que_e_ruim():
    tema = {"--c-surface": "#ffffff", "--claro": "#aaaaaa", "--preto": "#000000"}
    assert round(_contraste("--preto", "--c-surface", tema), 1) == 21
    assert round(_contraste("--claro", "--c-surface", tema), 2) == 2.32


TEXTO = [(t, f) for t in ("--c-text", "--c-text-muted", "--c-text-subtle")
         for f in ("--c-bg", "--c-surface", "--c-surface-raised", "--c-surface-sunken", "--c-input-bg", "--c-modal-surface", "--c-hover")]
TEXTO += [("--c-accent-text", "--c-surface"), ("--c-accent-text", "--c-surface-raised"), ("--c-accent-text", "--c-primary-subtle"),
          ("--c-success-text", "--c-success-subtle"), ("--c-danger-text", "--c-danger-subtle"), ("--c-danger-text", "--c-surface-raised"),
          ("--c-warning-text", "--c-warning-subtle"), ("--c-violet-text", "--c-violet-subtle"),
          ("--c-text-on-primary", "--c-primary-solid"), ("--c-text-on-primary", "--c-primary-hover"), ("--c-text-on-primary", "--c-danger-solid")]


@pytest.mark.parametrize("tema", ["light", "dark"])
def test_texto_tem_contraste_de_leitura(tema):
    valores = _tema(tema)
    ruins = {f"{t} em {f}": round(_contraste(t, f, valores), 2) for t, f in TEXTO if _contraste(t, f, valores) < 4.5}
    assert not ruins, ruins


@pytest.mark.parametrize("tema", ["light", "dark"])
def test_contorno_dos_controles_aparece(tema):
    """WCAG 1.4.11: a borda do campo, a caixa e o trilho do interruptor precisam de 3:1 com o que está em volta."""
    valores = _tema(tema)
    ruins = {f: round(_contraste("--c-border-control", f, valores), 2)
             for f in ("--c-input-bg", "--c-surface", "--c-surface-raised", "--c-modal-surface") if _contraste("--c-border-control", f, valores) < 3}
    assert not ruins, ruins
    regra = re.search(r"select, textarea \{\s*width: 100%;([^}]*)\}", _css("estilo.css")).group(1)
    assert "var(--c-border-control)" in regra


# ------------------------------------------------------------------ formas
@pytest.mark.parametrize("folha", FOLHAS)
def test_situacao_nao_e_faixa_colorida_de_um_lado(folha):
    """A situação vai no selo, no ícone e no contorno inteiro. Linha fina e neutra de hierarquia (1px) continua valendo."""
    texto = _css(folha)
    faixas = [_onde(texto, m) for m in re.finditer(r"border-(?:left|right):\s*(?!\s|0\b|1px\b)[^;]+;|border-(?:left|right)-color:[^;]+;", texto)]
    assert not faixas, "\n".join(faixas)


def test_titulos_de_secao_em_caixa_normal():
    assert "text-transform: uppercase" not in _css("estilo.css")


# ------------------------------------------------------------------ comportamento
@pytest.mark.parametrize("modulo", sorted(WEB.glob("*.js")), ids=lambda p: p.name)
def test_sem_caixas_nativas_do_navegador(modulo):
    """confirm/alert/prompt não seguem o tema nem dizem o que o botão faz: a casa usa confirmarExplicito e dialogo."""
    texto = re.sub(r"^\s*(//|\*|/\*).*$", "", modulo.read_text(encoding="utf-8"), flags=re.M)
    assert not re.search(r"(?<![\w.])(?:window\.)?(?:confirm|alert|prompt)\(", texto), modulo.name


def test_auditoria_nunca_mostra_o_codigo_da_acao():
    """Toda ação, tipo de autor, tipo de objeto e canal que o servidor grava tem nome em português na tela."""
    pacote = WEB.parent
    fontes = "\n".join(f.read_text(encoding="utf-8") for f in sorted(pacote.glob("*.py")))
    paineis = (WEB / "paineis.js").read_text(encoding="utf-8")

    def chaves(declaracao: str) -> set[str]:
        bloco = paineis[paineis.index(declaracao):]
        bloco = bloco[:bloco.index("};")]
        return {a or b for a, b in re.findall(r'(?:"([\w.]+)"|\b(\w+)): "', bloco)}

    acoes = set(re.findall(r'(?:acao=|(?:NaoEncontrado|SemPermissao)\(|_audit(?:_isolado)?\((?:c2?, )?p, |versao_para_leitura\(c, p, [^,]+, )"([a-z_]+\.[a-z_]+)"', fontes))
    assert "token.confirmar" in acoes and len(acoes) > 40
    rotulos = chaves("const ROTULO_ACAO")
    assert {a for a in acoes if not a.startswith(("integracao.", "operacao."))} <= rotulos, acoes - rotulos

    autores = set(re.findall(r'ator_tipo="([a-z_]+)"', fontes)) | set(re.findall(r'"ator_tipo": "([a-z_]+)"', fontes))
    assert autores - {"usuario", "scim"} <= chaves("const ROTULO_AUTOR"), autores
    objetos = set(re.findall(r'objeto_tipo="([a-z_]+)"', fontes)) | set(re.findall(r'_audit\(c2?, p, "[\w.]+", "([a-z_]+)"', fontes))
    assert {"usuario", "documento"} <= objetos <= chaves("const ROTULO_OBJETO"), objetos - chaves("const ROTULO_OBJETO")
    canais = set(re.findall(r'canal="([a-z_]+)"', fontes))
    assert canais <= chaves("const CANAL"), canais - chaves("const CANAL")


def test_carregamento_mostra_o_formato_do_que_vem():
    """As listas grandes usam esqueleto(); o giro fica para o que está sendo processado."""
    base = (WEB / "base.js").read_text(encoding="utf-8")
    assert "export function esqueleto(" in base
    for modulo in ("bancada.js", "detalhes.js", "nextcloud.js", "nuvens.js", "paineis.js"):
        texto = (WEB / modulo).read_text(encoding="utf-8")
        assert "esqueleto(" in texto, modulo
        assert 'class: "carregando"' not in texto, modulo


# ------------------------------------------------------------------ lista de ferramentas
def test_recomendadas_existem_no_catalogo_e_cabem_de_relance():
    from autospdf import catalogo

    texto = (WEB / "ferramentas.js").read_text(encoding="utf-8")
    bloco = texto[texto.index("const RECOMENDADAS"):]
    ids = re.findall(r'"(\w+)"', bloco[:bloco.index(";")])
    assert 5 <= len(ids) <= 8 and len(set(ids)) == len(ids)
    assert all("web" in catalogo.OPERACOES[i].canais for i in ids)


def test_grupos_da_lista_abrem_e_fecham_com_estado_anunciado():
    texto = (WEB / "ferramentas.js").read_text(encoding="utf-8")
    assert "aria-expanded" in texto[texto.index("function preencherLista"):texto.index("function itemFerramenta")]
    assert 'api("PATCH", "/api/v1/eu/preferencias", { favoritas' in texto


def test_relatorio_curto_nao_imprime_uma_folha_em_branco():
    """O corpo da página tem a altura da janela como mínimo. No papel, ela passava da folha quando o relatório era curto ou a janela, alta."""
    css = (WEB / "estilo.css").read_text(encoding="utf-8")
    regra = re.search(r"@media print \{\s*(?:body:has\(> \.folha-impressao\) > [^}]*\}\s*)body:has\(> \.folha-impressao\) \{([^}]*)\}", css)
    assert regra and "min-height: 0" in regra[1]
