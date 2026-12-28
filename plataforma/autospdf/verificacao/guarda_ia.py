"""Antes de o assistente de IA ler páginas de um PDF: há nelas texto escondido ou ordem para IA? (ADR 92)

O texto que o assistente recebe inclui o que a pessoa não vê na página. Texto escondido segura o pedido até a pessoa confirmar, mesmo sem ordem
reconhecida, porque o programa não reconhece todas. Seguram também a ordem que não se sabe se alguém vê e a que está no texto reconhecido de uma
imagem, porque a imagem pode dizer outra coisa. Ordem à vista só vira aviso: quem abre a página a lê, e o assistente já trata o documento como dado.
Página que não pôde ser conferida e texto que talvez ninguém veja nunca passam calados.
"""
from __future__ import annotations

import logging
from collections import Counter

from . import comandos, leitor_arquivos, leitor_pdf
from .modelo import CATEGORIAS, FRACOS, Achado, Leitura, Trecho

log = logging.getLogger("autospdf.verificacao")

PRAZO_S = 30             # quem perguntou espera na tela
MAX_LETRAS = 2_000_000   # nas páginas pedidas: a API atende todos com pouca memória, e o que o assistente lê é muito menos que isso
MAX_MEMORIA = 150 * 1024 * 1024   # do que se guarda de cada página, pelo mesmo motivo
SEM_CONFERENCIA = "Não foi possível conferir se há texto escondido"
EM_DUVIDA = "Texto que pode não aparecer para quem lê"
_PALAVRAS = 4            # menos que isso é número de página ou sobra de moldura
_NO_TEXTO = frozenset({"pagina_ilegivel", "desenho_ilegivel", "texto_ilegivel", "fonte_sem_mapa"})   # as falhas que atingem o texto da página
_SEM_ORDEM = frozenset({"texto_escondido", "texto_cifrado", "caracteres_invisiveis", "letras_trocadas"})
_SEGUIDAS = 12                         # letras seguidas que bastam para dizer que dois leitores leram a mesma coisa


def conferir(dados, textos: dict[int, str], nome: str = "") -> dict:
    """`textos`: o que o assistente vai receber, por página; `nome`: o do arquivo, quando vai junto. {"segura": [avisos que pedem confirmação],
    "avisos": [os outros]}, cada um com o título, as páginas, se há ordem e se está escondido, sem nada do documento."""
    try:
        leitura = leitor_pdf.ler(dados, paginas=list(textos), prazo_s=PRAZO_S, max_letras=MAX_LETRAS, max_memoria=MAX_MEMORIA)
        achados = comandos.procurar(leitura)
        sem_leitura = {n for x in leitura.nao_lido if x.codigo in _NO_TEXTO for n in x.paginas}
    except Exception as e:   # o pypdf lança de tudo num PDF estranho, e a pergunta não pode morrer por isso; só o tipo do erro, que o texto pode ser do documento
        log.warning("a conferência antes do assistente não conseguiu ler as páginas: %s", type(e).__name__)
        leitura, achados, sem_leitura = None, [], set(textos)
    segura = [_aviso(a, _paginas(a)) for a in achados if _ninguem_ve(a)]
    avisos = [_aviso(a, _paginas(a)) for a in achados if a.nivel != "baixo" and not a.mencao and not _ninguem_ve(a)]
    for n in sorted(n for n in sem_leitura if textos.get(n, "").strip()):
        avisos.append({"titulo": SEM_CONFERENCIA, "paginas": [n], "ordem": False, "escondido": False})
        segura += [_aviso(a, [n], escondido=True) for a in _so_o_assistente_leu(textos[n], n, leitura) if not a.mencao]
    seguras = {n for a in segura for n in a["paginas"]}
    avisos += [{"titulo": EM_DUVIDA, "paginas": [n], "ordem": False, "escondido": False} for n in _em_duvida(leitura) if n not in seguras]
    if nome:
        for a in comandos.procurar(leitor_arquivos.ler_texto(nome)):
            if a.nivel != "baixo" and not a.mencao:
                (segura if _ninguem_ve(a) else avisos).append(_aviso(a, [], ", no nome do arquivo"))
    return {"segura": _juntar(segura), "avisos": _juntar(avisos)}


def _so_o_assistente_leu(texto: str, pagina: int, leitura: Leitura | None) -> list[Achado]:
    """As ordens no texto de uma página que o leitor não conseguiu ler inteira. Sem saber o que aparece nela, a ordem que seria só suspeita à
    vista já conta; e o que só chegou ao assistente vale como escondido. Se nada foi lido, não há com que comparar, e a régua do escondido
    acusaria qualquer petição."""
    achados = [a for a in comandos.procurar(leitor_arquivos.ler_texto(texto)) if a.nivel != "baixo"]
    if leitura:
        lido = "\n".join(t.texto for t in leitura.trechos if t.pagina == pagina)
        so_dele = [Trecho(x, pagina=pagina, motivos=("oculto",)) for x in _faltam(texto, lido)]
        achados += [a for a in comandos.procurar(Leitura("pdf", so_dele)) if a.nivel == "alto"]
    return achados


def _faltam(texto: str, lido: str) -> list[str]:
    """Os pedaços de `texto` que não estão em `lido`. Só as letras contam, porque cada leitor separa as palavras do seu jeito, e um marcador de
    lista solto no meio de uma linha lida não faz dela um pedaço que falta."""
    letras = [(i, c) for i, ch in enumerate(texto) for c in ch.lower() if c.isalnum()]
    junto, outro = "".join(c for _, c in letras), "".join(c for c in lido.lower() if c.isalnum())
    tem = {outro[i:i + _SEGUIDAS] for i in range(len(outro) - _SEGUIDAS + 1)}
    visto = bytearray(len(junto))
    for i in range(len(junto) - _SEGUIDAS + 1):
        if junto[i:i + _SEGUIDAS] in tem:
            visto[i:i + _SEGUIDAS] = b"\1" * _SEGUIDAS
    pedacos, i = [], 0
    while (i := visto.find(0, i)) >= 0:
        fim = visto.find(1, i)
        fim = len(visto) if fim < 0 else fim
        if fim - i >= _SEGUIDAS:
            pedacos.append(texto[letras[i][0]:letras[fim - 1][0] + 1])
        i = fim
    return pedacos


def _ninguem_ve(a: Achado) -> bool:
    if a.escondido and a.nivel == "medio":                   # letra só miúda e clara se lê com esforço, e é a do rodapé comum
        return not FRACOS.issuperset(a.motivos)
    return a.nivel == "alto" and (a.escondido or a.incerto or not a.mencao and any(x.camada == "ocr" for x in a.onde))


def _em_duvida(leitura: Leitura | None) -> list[int]:
    """As páginas com texto que não se sabe se aparece."""
    palavras = Counter()
    for t in leitura.trechos if leitura else ():
        if t.incerto and t.pagina:
            palavras[t.pagina] += len(t.texto.split())
    return sorted(n for n, quantas in palavras.items() if quantas >= _PALAVRAS)


def _paginas(a: Achado) -> list[int]:
    return sorted({x.pagina for x in a.onde if x.pagina})


def _aviso(a: Achado, paginas: list[int], onde: str = "", escondido: bool = False) -> dict:
    return {"titulo": CATEGORIAS[a.categoria] + onde, "paginas": paginas, "ordem": a.categoria not in _SEM_ORDEM,
            "escondido": escondido or a.escondido or _ninguem_ve(a)}


def _juntar(avisos: list[dict]) -> list[dict]:
    """Um por título, com todas as páginas."""
    juntos: dict[tuple, set] = {}
    for a in avisos:
        juntos.setdefault((a["titulo"], a["ordem"], a["escondido"]), set()).update(a["paginas"])
    return [{"titulo": t, "paginas": sorted(p), "ordem": ordem, "escondido": escondido} for (t, ordem, escondido), p in juntos.items()]
