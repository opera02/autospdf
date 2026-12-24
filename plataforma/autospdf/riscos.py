"""Riscos que a plataforma recusa por padrão e que só a própria pessoa pode assumir, um arquivo de cada vez (ADR 67).

A exceção é a pasta monitorada, que trabalha sem ninguém olhando: o aceite para PDF assinado fica na automação, vale só para a
pasta aceita e pode ser desligado a qualquer momento (ADR 90).

O texto da declaração mora no servidor. O pedido leva o identificador com a versão do texto ("office_macro:1"): mudar o
texto muda a versão, e um aceite antigo deixa de valer.
"""
from __future__ import annotations

from dataclasses import dataclass


class RiscoRecusado(Exception):
    def __init__(self, status: int, codigo: str, mensagem: str, extra: dict | None = None) -> None:
        super().__init__(mensagem)
        self.status, self.codigo, self.mensagem, self.extra = status, codigo, mensagem, extra or {}


@dataclass(frozen=True)
class Risco:
    id: str
    versao: int
    titulo: str
    pontos: tuple[str, ...]
    declaracao: str
    acao: str
    proibido: str = ""  # mensagem quando a administração não permite; vazia: não há essa escolha

    @property
    def aceite(self) -> str:
        return f"{self.id}:{self.versao}"

    def esquema(self) -> dict:
        return {"id": self.id, "titulo": self.titulo, "pontos": list(self.pontos), "declaracao": self.declaracao,
                "acao": self.acao, "aceite": self.aceite}


RISCOS = {r.id: r for r in (
    Risco("office_macro", 1, "Este arquivo tem macro",
          ("Macro é um programa dentro do documento. É um dos meios mais comuns de espalhar vírus por e-mail.",
           "O AutosPDF não executa a macro: lê só o conteúdo já gravado no arquivo e cria um PDF sem ela.",
           "Valores e textos que a macro calcularia ao abrir podem faltar ou estar desatualizados no PDF.",
           "O arquivo original continua perigoso para quem o abrir no Word, no Excel ou no PowerPoint."),
          "Conheço a origem deste arquivo, li os riscos acima e assumo a decisão de convertê-lo.", "Converter mesmo assim",
          "A administração deste servidor não permite arquivos com macro. Salve uma cópia sem macro e envie de novo."),
    Risco("javascript_pdf", 1, "Executar o JavaScript do PDF",
          ("O código foi escrito por quem fez o PDF e pode ter sido feito para enganar, por exemplo trocando valores de campos.",
           "Ele roda num serviço isolado, sem rede, sem acesso a outros arquivos e com limite de tempo e de memória.",
           "Pedidos do código para abrir endereços, enviar dados ou imprimir não são atendidos: só aparecem no relatório.",
           "O que ele mudar nos campos vai para uma nova versão. A versão atual continua guardada; confira o resultado antes de usar."),
          "Conheço a origem deste PDF, li os riscos acima e assumo a decisão de executar o código dele.", "Executar mesmo assim",
          "A administração deste servidor não permite executar o JavaScript de PDFs."),
    Risco("pasta_pdf_assinado", 1, "Processar PDFs com assinatura digital",
          ("A automação altera o arquivo, e o resultado sai sem assinatura digital válida.",
           "O PDF assinado continua na pasta, sem mudanças. O resultado é sempre um arquivo novo, na raiz de Meus arquivos, mesmo que "
           "a automação grave os outros PDFs como nova versão.",
           "Isso vale para todo PDF assinado que chegar a esta pasta, sem perguntar de novo, até você desligar a opção ou trocar a pasta.",
           "Para protocolar ou provar a assinatura, use o arquivo original, não o resultado."),
          "Li os avisos acima e aceito que a automação processe os PDFs assinados desta pasta.", "Aceitar e salvar"),
)}


def permitido(config, risco_id: str) -> bool:
    return bool({"office_macro": config.permitir_macro_office, "javascript_pdf": config.permitir_javascript_pdf}[risco_id])


def exigir(risco_id: str, aceite: str, *, permitido: bool, canal: str) -> Risco:
    """Devolve o risco aceito. A administração pode proibir; assistentes e chaves de API não aceitam pela pessoa."""
    r = RISCOS[risco_id]
    if not permitido:
        raise RiscoRecusado(403, "risco_proibido", r.proibido)
    if canal != "web":
        raise RiscoRecusado(403, "risco_exige_pessoa", f"{r.titulo}. A declaração de aceite de riscos só pode ser feita pela própria "
                                                       "pessoa, na interface.")
    if aceite != r.aceite:
        raise RiscoRecusado(409, "risco_requer_aceite", f"{r.titulo}. Por padrão ele é recusado; para continuar, leia os riscos e "
                                                        "aceite a declaração.", {"risco": r.esquema()})
    return r
