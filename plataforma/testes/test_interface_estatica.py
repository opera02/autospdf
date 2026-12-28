"""Conferências estáticas da interface (sem navegador): o que a CSP e o DOM exigem dos módulos de web/."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from autospdf import automacoes, catalogo, desenhos, entradas, exportacao, office

WEB = Path(__file__).resolve().parents[1] / "autospdf" / "web"
MODULOS = sorted(WEB.glob("*.js"))
CHAMADA = re.compile(r"\.(?:append|prepend|replaceChildren|after|before|replaceWith)\(")


def _argumentos(texto: str, inicio: int) -> list[str]:
    """Argumentos de uma chamada a partir do caractere seguinte ao '(' (respeita aspas, crases e aninhamento)."""
    args, atual, pilha, i = [], "", [], inicio
    while i < len(texto):
        ch = texto[i]
        if pilha and pilha[-1] in "\"'`":
            atual += ch
            if ch == "\\":
                i += 1
                atual += texto[i]
            elif pilha[-1] == "`" and ch == "$" and texto[i + 1] == "{":
                i += 1
                atual += "{"
                pilha.append("{")
            elif ch == pilha[-1]:
                pilha.pop()
        elif ch in "\"'`":
            pilha.append(ch)
            atual += ch
        elif ch in "([{":
            pilha.append(ch)
            atual += ch
        elif ch in ")]}":
            if not pilha:
                return [*args, atual]
            pilha.pop()
            atual += ch
        elif ch == "," and not pilha:
            args.append(atual)
            atual = ""
        else:
            atual += ch
        i += 1
    raise AssertionError("chamada sem fechamento")


def _sem_aninhados(arg: str) -> str:
    """Só o nível de fora do argumento: tira textos e o conteúdo de parênteses, colchetes e chaves."""
    arg = re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`", "T", arg, flags=re.S)
    while True:
        novo = re.sub(r"\([^()\[\]{}]*\)|\[[^()\[\]{}]*\]|\{[^()\[\]{}]*\}", "X", arg)
        if novo == arg:
            return arg
        arg = novo


@pytest.mark.parametrize("modulo", MODULOS, ids=lambda p: p.name)
def test_nenhum_append_pode_escrever_null_na_tela(modulo):
    """`no.append(cond ? x : null)` escreve a palavra "null". `el()` ignora nulos; os métodos do DOM, não."""
    texto = modulo.read_text(encoding="utf-8")
    problemas = []
    for m in CHAMADA.finditer(texto):
        for arg in _argumentos(texto, m.end()):
            fora = _sem_aninhados(arg).strip()
            if fora.startswith("..."):
                continue
            if re.search(r":\s*(null|undefined|false)\s*$", fora) or re.search(r"(?<![&|])&&(?!&)", fora) and "?" not in fora:
                problemas.append(f"{modulo.name}:{texto.count(chr(10), 0, m.start()) + 1}: {arg.strip()[:90]}")
    assert not problemas, "\n".join(problemas)


@pytest.mark.parametrize("modulo", MODULOS, ids=lambda p: p.name)
def test_modulos_sem_html_cru_nem_execucao_dinamica(modulo):
    """Nomes de arquivos, comentários e textos de PDFs são dados: nunca viram HTML nem código."""
    texto = re.sub(r"^\s*(//|\*|/\*).*$", "", modulo.read_text(encoding="utf-8"), flags=re.M)
    for proibido in (r"\.innerHTML\s*=", r"\.outerHTML\s*=", r"insertAdjacentHTML", r"document\.write", r"\beval\(", r"new Function\(", r"https?://(?!www\.w3\.org/)"):
        assert not re.search(proibido, texto), f"{modulo.name}: {proibido}"


def test_pagina_sem_script_nem_estilo_embutido():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html) and "<style" not in html
    assert not re.search(r"\son\w+=", html) and not re.search(r"\sstyle=", html)


# ------------------------------------------------------------------ a interface acompanha o catálogo do servidor
def _lista_js(texto: str, declaracao: str) -> set[str]:
    trecho = texto[texto.index(declaracao):]
    return set(re.findall(r'"([^"]+)"', trecho[:trecho.index(";")]))


def _web(nome: str) -> str:
    return (WEB / nome).read_text(encoding="utf-8")


NA_WEB = [op for op in catalogo.OPERACOES.values() if "web" in op.canais]


def test_toda_operacao_tem_icone_desenhado():
    texto = _web("icones.js")
    desenhos = set(re.findall(r'^  "?([\w-]+)"?: \[', texto, flags=re.M))
    bloco = texto[texto.index("const ICONE_OPERACAO"):]
    icones = dict(re.findall(r'(\w+): "([\w-]+)"', bloco[:bloco.index("};")]))
    assert not [op.id for op in NA_WEB if icones.get(op.id) not in desenhos]


def test_todo_grupo_tem_lugar_na_lista_de_ferramentas():
    assert {op.grupo for op in NA_WEB} <= _lista_js(_web("ferramentas.js"), "const ORDEM_GRUPOS")


def test_todo_tipo_de_parametro_tem_campo_proprio():
    """Um tipo desconhecido vira caixa de texto livre, que o servidor recusaria sempre. Operações fora da lista de
    ferramentas (executar_automacao, aplicar_revisao_ocr, editar_paragrafos) têm tela própria."""
    tratados = set(re.findall(r'case "(\w+)":', _web("ferramentas.js")))
    fora = _lista_js(_web("ferramentas.js"), "const OCULTAS_NA_LISTA")
    assert {p.tipo for op in NA_WEB if op.id not in fora for p in op.parametros} <= tratados


def test_revisao_ocr_tem_tela_propria():
    """A aplicação da revisão só sai da tela de revisão, que manda posição e texto (a geometria nunca sai do navegador)."""
    assert "aplicar_revisao_ocr" in _lista_js(_web("ferramentas.js"), "const OCULTAS_NA_LISTA")
    assert 'import "./revisao_ocr.js";' in _web("app.js")
    texto = _web("revisao_ocr.js")
    assert 'executarOperacao("aplicar_revisao_ocr"' in texto and "caixa:" not in texto


def test_editor_de_texto_tem_tela_propria():
    """A edição de parágrafos só sai da tela do editor, que manda página, número do parágrafo e o que muda: a posição
    original nunca sai do navegador (vem da leitura guardada no servidor)."""
    assert "editar_paragrafos" in _lista_js(_web("ferramentas.js"), "const OCULTAS_NA_LISTA")
    assert 'import "./editor_texto.js";' in _web("app.js")
    texto = _web("editor_texto.js")
    assert 'executarOperacao("editar_paragrafos"' in texto and "caixa:" not in texto
    assert "abrirEditorTexto" in _web("ferramentas.js") and "abrirEditorTexto" in _web("paineis.js")


def test_desenho_livre_tem_tela_propria_com_todas_as_formas_do_servidor():
    assert 'import "./desenho.js";' in _web("app.js")
    texto = _web("desenho.js")
    formas = re.findall(r'\{ id: "(\w+)", rotulo: "[^"]+", icone: "([\w-]+)"', texto)
    assert {f for f, _ in formas} == set(desenhos.FORMAS)
    icones = set(re.findall(r'^  "?([\w-]+)"?: \[', _web("icones.js"), flags=re.M))
    assert {i for _, i in formas} <= icones


def test_toda_pasta_da_lista_tem_menu_de_criar_renomear_e_excluir():
    """A exclusão só aparecia com a pasta vazia aberta, e ninguém a achava."""
    js = (WEB / "bancada.js").read_text(encoding="utf-8")
    painel = js[js.index("app.painelBiblioteca = "):js.index("function desenharSelecaoBiblioteca")]
    laco = painel[painel.index("of arvorePastas()"):painel.index("const novaPasta")]
    assert all(x in laco for x in ("pedirNovaPasta(cam)", "renomearPasta(cam)", '"Excluir pasta"', "excluirPasta(cam)"))


def test_o_cuidado_da_ferramenta_fica_fora_da_caixa_que_recolhe():
    """Um aviso como “o corte só esconde” não pode depender de a pessoa abrir a explicação."""
    texto = (WEB / "ferramentas.js").read_text(encoding="utf-8")
    caixa = texto[texto.index("function entenda(op)"):texto.index("function desenharOpcoes(")]
    assert "atencao" not in caixa and "observacao" not in caixa
    assert "op.ajuda?.atencao || op.observacao" in texto[texto.index("function desenharOpcoes("):]


def test_campos_por_ia_confirmam_o_envio_externo_e_nao_mandam_posicao():
    texto = _web("campos.js")
    assert '"/api/v1/ia/campos"' in texto and "confirmar_envio_externo = true" in texto and "confirmarExplicito" in texto


def test_campos_ligados_a_um_arquivo_nao_rodam_em_lote():
    sem_lote = _lista_js(_web("ferramentas.js"), "const TIPOS_SEM_LOTE")
    assert {"regioes", "marcadores", "plano_paginas", "campos_valores", "campos_novos", "campos_alteracoes", "anexo", "anexos", "desenhos"} <= sem_lote


def test_envio_aceita_os_formatos_de_office_do_servidor():
    assert _lista_js(_web("bancada.js"), "const FORMATOS_OFFICE") == set(office.FORMATOS)
    aceitos = re.search(r'id="envio" accept="([^"]+)"', _web("index.html")).group(1).split(",")
    assert {f".{x}" for x in office.FORMATOS} <= set(aceitos)


def test_lista_de_arquivos_nunca_leva_filtros_na_url():
    """O nome procurado e a pasta são sigilosos: só vão no corpo de POST /arquivos/listar."""
    for modulo in MODULOS:
        assert not re.search(r"/api/v1/arquivos(/listar|/resumo)?\?", modulo.read_text(encoding="utf-8")), modulo.name
    assert 'api("POST", "/api/v1/arquivos/listar"' in _web("bancada.js")


def test_envio_aceita_os_formatos_convertidos_pela_plataforma():
    assert _lista_js(_web("bancada.js"), "const FORMATOS_DOCUMENTO") == set(entradas.FORMATOS)
    aceitos = re.search(r'id="envio" accept="([^"]+)"', _web("index.html")).group(1).split(",")
    assert {f".{x}" for x in entradas.FORMATOS} <= set(aceitos)
    assert '"/api/v1/arquivos/de-documento"' in _web("bancada.js")


def test_todo_arquivo_exportado_tem_nome_de_tipo_legivel():
    texto = _web("base.js")
    bloco = texto[texto.index("const TIPOS_ARQUIVO"):]
    conhecidos = set(re.findall(r'"([\w.+-]+/[\w.+-]+)": \[', bloco[:bloco.index("};")]))
    assert {tipo.split(";")[0] for tipo, _ in exportacao.TIPOS.values()} <= conhecidos


def test_editor_de_automacoes_segue_o_catalogo_sobre_passos_que_geram_varios():
    """Qualquer operação com `gera_varios` só pode ser o último passo, não só “Dividir”."""
    texto = _web("automacoes.js")
    assert '"dividir"' not in texto and "gera_varios" in texto


def test_editor_de_automacoes_mostra_todos_os_parametros_dos_passos():
    """Um tipo fora da lista some do passo sem aviso."""
    de_um_arquivo = {"marcadores", "plano_paginas", "regioes"}  # dependem do conteúdo de um PDF: não servem de passo
    ops = [catalogo.OPERACOES[i] for i in automacoes.operacoes_permitidas()]
    assert ops and {p.tipo for op in ops for p in op.parametros} - de_um_arquivo <= _lista_js(_web("automacoes.js"), "const TIPOS_SUPORTADOS")


def test_acoes_das_integracoes_tem_rotulo_no_historico():
    """O servidor registra "integracao.<provedor>.<ação>"; o histórico mostra o rótulo em português, não a chave."""
    import re

    fonte = (WEB.parent / "app.py").read_text(encoding="utf-8")
    paineis = (WEB / "paineis.js").read_text(encoding="utf-8")
    acoes = set(re.findall(r"integracao\.(nextcloud|\{provedor\})\.([a-z_]+)", fonte))
    assert {a for _, a in acoes} >= {"conectar", "desconectar", "importar", "exportar"}
    faltam = [f"{p}.{a}" for prov, a in sorted(acoes) for p in (["google", "microsoft"] if prov == "{provedor}" else [prov])
              if f'"{p}.{a}":' not in paineis]
    assert not faltam, faltam
    assert 'a.replace(/^integracao\\./, "")' in paineis


# ------------------------------------------------------------------ login único e SCIM
def test_tela_de_entrada_explica_cada_recusa_do_login_unico():
    """A página de retorno manda para /?sso=erro&motivo=...; cada motivo do servidor tem a mesma mensagem na tela."""
    fonte = (WEB.parent / "app.py").read_text(encoding="utf-8")
    bloco = fonte[fonte.index("MENSAGENS_SSO = {"):]
    servidor = dict(re.findall(r'"(\w+)": \(\d+, "([^"]+)"\)', bloco[:bloco.index("}")]))
    tela = _web("login_unico.js")
    bloco_js = tela[tela.index("export const MOTIVOS_SSO"):]
    js = dict(re.findall(r'(\w+): "([^"]+)"', bloco_js[:bloco_js.index("};")]))
    assert set(servidor) - {"ok"} == set(js)
    assert all(js[k] == servidor[k] for k in js if k != "invalida")   # "invalida" muda só o "Comece de novo por aqui"


def test_retorno_do_login_unico_sai_do_endereco_e_so_segue_caminhos_do_servidor():
    tela = _web("login_unico.js")
    assert "history.replaceState" in tela and 'p.url.startsWith("/api/v1/sso/")' in tela
    assert 'import { lerRetornoSSO, prepararLoginUnico } from "./login_unico.js";' in _web("app.js")
    html = _web("index.html")
    assert 'id="login-unico"' in html and 'id="erro-sso"' in html


def test_acoes_de_login_unico_e_scim_tem_rotulo_na_auditoria():
    fontes = (WEB.parent / "app.py").read_text(encoding="utf-8") + (WEB.parent / "scim.py").read_text(encoding="utf-8")
    acoes = set(re.findall(r'"((?:scim|usuario)\.[a-z_]+|sessao\.entrar_sso)"', fontes))
    paineis = _web("paineis.js")
    bloco = paineis[paineis.index("const ROTULO_ACAO"):]
    rotulos = set(re.findall(r'"([\w.]+)": "', bloco[:bloco.index("};")]))
    assert {"scim.usuario_criar", "usuario.ligar_identidade", "sessao.entrar_sso"} <= acoes
    assert acoes <= rotulos, acoes - rotulos


def test_acoes_das_organizacoes_tem_rotulo_e_paginas_da_instalacao_ficam_escondidas():
    """ADR 62: as ações de organização aparecem em português na Auditoria, e a administração de uma organização que não é a
    principal não vê no menu as páginas da instalação inteira (o servidor já responde 403 a elas)."""
    acoes = set(re.findall(r'"(organizacao\.[a-z_]+)"', (WEB.parent / "app.py").read_text(encoding="utf-8")))
    paineis = _web("paineis.js")
    bloco = paineis[paineis.index("const ROTULO_ACAO"):]
    rotulos = set(re.findall(r'"([\w.]+)": "', bloco[:bloco.index("};")]))
    assert {"organizacao.criar", "organizacao.alterar", "organizacao.novo_admin"} <= acoes <= rotulos, acoes - rotulos
    assert 'const SO_INSTALACAO = new Set(["organizacoes", "politicas", "servidores", "token", "icp", "configuracoes"]);' in paineis


def test_acoes_da_linha_de_comando_tem_rotulo_na_auditoria():
    """A cópia entre armazenamentos (ADR 59), o backup e a rotação de chave aparecem em português na Auditoria."""
    fontes = (WEB.parent / "__main__.py").read_text(encoding="utf-8")
    acoes = set(re.findall(r'acao=f?"((?:armazenamento|chaves)\.[a-z_]+)"', fontes)) | {"backup.criar", "backup.restaurar"}
    paineis = _web("paineis.js")
    bloco = paineis[paineis.index("const ROTULO_ACAO"):]
    rotulos = set(re.findall(r'"([\w.]+)": "', bloco[:bloco.index("};")]))
    assert {"armazenamento.copiar", "chaves.rotacionar"} <= acoes
    assert acoes <= rotulos, acoes - rotulos


def test_o_que_um_modulo_exporta_e_importado_por_quem_usa():
    """`node --check` não acusa função usada sem import: o erro só apareceria no clique."""
    exporta = {arq.name: set(re.findall(r"^export (?:async )?(?:function|const|let) (\w+)", arq.read_text(encoding="utf-8"), re.M))
               for arq in WEB.glob("*.js")}
    faltam = []
    for arq in sorted(WEB.glob("*.js")):
        texto = arq.read_text(encoding="utf-8")
        if arq.name == "base.js" or 'from "./base.js"' not in texto:
            continue
        nomes = set().union(*(n for nome, n in exporta.items() if nome != arq.name)) - exporta[arq.name]
        importados = {n.split(" as ")[-1].strip() for bloco in re.findall(r"import\s*\{([^}]*)\}", texto) for n in bloco.split(",")}
        sem_texto = re.sub(r'"(?:[^"\\\n]|\\.)*"|//[^\n]*', "", texto)
        for n in nomes - importados:
            if n != "$" and re.search(rf"(?<![\w.$]){n}\(", sem_texto) and not re.search(rf"(?:function|const|let|var)\s+{n}\b|[(,{{]\s*{n}\s*[,)}}=]", sem_texto):
                faltam.append(f"{arq.name}: {n}")
    assert not faltam


def test_pagina_do_celular_so_carrega_o_envio_em_partes():
    """Ela abre sem login: leva só o envio em partes e o quadro da assinatura, e nada do resto da interface."""
    assert re.findall(r'from "([^"]+)"', _web("celular.js")) == ["./partes.js", "./quadro.js"]
    assert re.findall(r'from "([^"]+)"', _web("quadro.js")) == ["./rubrica.js"]
    for folha in ("partes.js", "rubrica.js"):
        assert "import " not in re.sub(r"//[^\n]*", "", _web(folha)), folha


def test_operacao_de_risco_pede_o_aceite_e_pagina_da_web_so_aparece_ligada():
    ferramentas, bancada = (WEB / "ferramentas.js").read_text(encoding="utf-8"), (WEB / "bancada.js").read_text(encoding="utf-8")
    assert "op.risco ? await comAceiteDeRiscos(" in ferramentas
    assert "estado.eu.recursos.pagina_web" in bancada and "/api/v1/arquivos/de-pagina" in bancada
