// "Como usar" da página Chaves de API: do primeiro pedido ao resultado, com o endereço desta instalação. A chave aparece só como
// variável de ambiente, nunca o valor. Os exemplos são executados por testes/test_ajuda_api.py.

import { botao, copiar, el, estado, tamanho } from "./base.js";
import { icone } from "./icones.js";

const CREDENCIAL = '-H "Authorization: Bearer $AUTOSPDF_CHAVE"';
const JSON_NO_CORPO = "-H 'Content-Type: application/json'";

export const exemplos = (endereco) => ({
  chave: "read -rs AUTOSPDF_CHAVE && export AUTOSPDF_CHAVE",
  listar: `curl -sS '${endereco}/api/v1/arquivos/listar' \\
  ${CREDENCIAL} \\
  ${JSON_NO_CORPO} \\
  -d '{"limite": 10}'`,
  enviar: `curl -sS '${endereco}/api/v1/arquivos' \\
  ${CREDENCIAL} \\
  -F 'arquivo=@digitalizado.pdf;type=application/pdf' \\
  -F 'pasta=Entrada'`,
  executar: `curl -sS '${endereco}/api/v1/operacoes/ocr' \\
  ${CREDENCIAL} \\
  ${JSON_NO_CORPO} \\
  -d '{"entradas": ["ID_DA_VERSAO"], "parametros": {"idiomas": ["por"]}}'`,
  acompanhar: `curl -sS '${endereco}/api/v1/trabalhos/ID_DO_TRABALHO' \\
  ${CREDENCIAL}`,
  baixar: `curl -sS -f -o resultado.pdf '${endereco}/api/v1/versoes/ID_DA_VERSAO_NOVA/conteudo' \\
  ${CREDENCIAL}`,
  python: `import os
import time

import requests

ENDERECO = "${endereco}"
CREDENCIAL = {"Authorization": "Bearer " + os.environ["AUTOSPDF_CHAVE"]}


def pedir(metodo, caminho, **dados):
    r = requests.request(metodo, ENDERECO + caminho, headers=CREDENCIAL, timeout=300, **dados)
    if r.status_code >= 400:
        raise SystemExit(f"Erro {r.status_code}: {r.text}")
    return r


with open("digitalizado.pdf", "rb") as pdf:
    enviado = pedir("POST", "/api/v1/arquivos", data={"pasta": "Entrada"},
                    files={"arquivo": ("digitalizado.pdf", pdf, "application/pdf")}).json()

trabalho = pedir("POST", "/api/v1/operacoes/ocr", json={
    "entradas": [enviado["versao_atual"]["id"]], "parametros": {"idiomas": ["por"]}}).json()

while trabalho["estado"] in ("pendente", "executando"):
    time.sleep(3)
    trabalho = pedir("GET", "/api/v1/trabalhos/" + trabalho["id"]).json()

if trabalho["estado"] != "concluido":
    raise SystemExit(f"O trabalho não terminou: {trabalho['erro'] or trabalho['estado']}")

for numero, saida in enumerate(trabalho["resultado"]["saidas"], 1):
    conteudo = pedir("GET", f"/api/v1/versoes/{saida['versao_id']}/conteudo").content
    with open(f"resultado-{numero}.pdf", "wb") as arquivo:
        arquivo.write(conteudo)
`,
  mcp: JSON.stringify({ mcpServers: { autospdf: { type: "http", url: endereco + "/mcp", headers: { Authorization: "Bearer SUA_CHAVE" } } } }, null, 2),
});

function bloco(codigo, oQue) {
  return el("div", { class: "bloco-codigo" }, el("pre", { tabindex: "0", "aria-label": oQue }, el("code", { texto: codigo })),
    botao(`Copiar: ${oQue}`, { icone: "copiar", soIcone: true, classe: "fantasma pequeno", onclick: () => copiar(codigo, "Exemplo copiado.") }));
}

const texto = (t) => el("p", { texto: t });
const passo = (titulo, ...partes) => el("li", {}, el("h3", { texto: titulo }), ...partes);
const dobra = (titulo, ...partes) => el("details", { class: "dobra" }, el("summary", {}, icone("baixo", 16), el("span", { texto: titulo })), el("div", { class: "dobra-corpo" }, ...partes));
const externo = (href, rotulo) => el("a", { href, target: "_blank", rel: "noopener noreferrer", texto: rotulo });

export function instrucoesApi({ cartao, tabela }) {
  const ex = exemplos(location.origin);
  const limite = estado.eu.envio ? tamanho(estado.eu.envio.max_pedido_bytes) : null;
  const erro = (codigo, significado) => el("tr", {}, el("td", { texto: codigo }), el("td", { texto: significado }));
  return cartao("Como usar",
    el("p", { class: "ajuda", texto: "Com uma chave, outro programa envia PDFs, usa as ferramentas e busca os resultados sem abrir esta tela. Ele age em seu nome e "
      + "só alcança os arquivos que você alcança. Os exemplos usam curl, no terminal do Linux ou do macOS, e já trazem o endereço desta instalação." }),
    el("ol", { class: "passos-ajuda" },
      passo("Crie a chave", texto("Dê o nome do programa que vai usá-la e marque só o necessário. Para os exemplos: arquivos:ler, arquivos:escrever e operacoes:executar. "
        + "Copie na hora, porque ela não aparece de novo.")),
      passo("Guarde a chave fora do código", texto("O comando abaixo espera você colar a chave, sem mostrá-la, e a deixa disponível só nesse terminal. Num servidor, use o cofre de segredos dele."),
        bloco(ex.chave, "guardar a chave no terminal")),
      passo("Teste com a lista de arquivos", bloco(ex.listar, "listar arquivos")),
      passo("Envie um PDF", texto("Da resposta, guarde o valor de versao_atual.id. É essa versão que as ferramentas usam."), bloco(ex.enviar, "enviar um PDF"),
        limite ? el("p", { class: "ajuda", texto: `Cada pedido aceita até ${limite}. Arquivo maior vai em partes, por /api/v1/envios.` }) : null),
      passo("Use uma ferramenta", texto("Troque ID_DA_VERSAO pelo valor guardado. A resposta traz o id do trabalho, que entra na fila."), bloco(ex.executar, "reconhecer o texto"),
        el("p", { class: "ajuda" }, "As outras ferramentas e os parâmetros de cada uma estão em ", externo("/api/v1/operacoes", "/api/v1/operacoes"), ".")),
      passo("Acompanhe o trabalho", texto("Repita a cada poucos segundos, até o estado ser concluido, falhou ou cancelado."), bloco(ex.acompanhar, "acompanhar o trabalho")),
      passo("Baixe o resultado", texto("Use o versao_id que está em resultado.saidas. O original continua guardado."), bloco(ex.baixar, "baixar o resultado"),
        el("p", { class: "ajuda", texto: "Conversões para Word, Excel ou imagens não geram versão: baixe de /api/v1/trabalhos/ID_DO_TRABALHO/arquivo." }))),
    dobra("Tudo junto, em Python", texto("Envia um PDF digitalizado, reconhece o texto e grava o resultado. Funciona também no Windows. Precisa do pacote requests e da chave na variável AUTOSPDF_CHAVE."),
      bloco(ex.python, "script completo em Python")),
    dobra("Assistente de IA, por MCP", texto("Programas que aceitam servidores MCP por HTTP se conectam com esta configuração. O nome do arquivo em que ela entra muda de um programa para outro."),
      bloco(ex.mcp, "configuração do MCP"),
      texto("O assistente pode listar arquivos e ferramentas, executar uma ferramenta, acompanhar o trabalho e ver a situação das tarjas. Não lê o conteúdo dos PDFs, não compartilha, não exclui e não assina."),
      el("p", { class: "ajuda", texto: "Os nomes dos seus arquivos passam a ser lidos por esse programa. Se ele for de outra empresa, confirme antes se isso é permitido." })),
    dobra("Se der erro", tabela(["Resposta", "O que fazer"], [
      erro("401", "A chave está errada, venceu ou foi revogada. Confira o cabeçalho Authorization ou crie outra."),
      erro("403", "Falta uma permissão na chave, ou a administração desligou a função. Permissões não mudam depois: crie outra chave."),
      erro("404", "O id não existe ou a sua conta não tem acesso a ele."),
      erro("413", "O arquivo passa do limite de um pedido ou da ferramenta."),
      erro("422", "Um parâmetro falta ou não é aceito. A mensagem diz qual."),
      erro("429", "Há trabalhos demais na fila. Espere alguns terminarem."),
      erro("Erro de certificado", "Esta instalação usa um certificado próprio. Peça a raiz à administração e indique o arquivo: --cacert raiz.crt no curl, verify=\"raiz.crt\" no requests. Não desligue a conferência."),
    ], { legenda: "Erros comuns da API" })),
    el("p", { class: "ajuda" }, "Todas as rotas: ", externo("/api/docs", "referência da API"), " ou o ", externo("/api/openapi.json", "esquema OpenAPI"),
      ". Se a chave vazar, revogue-a aqui: trocar a senha não a cancela."));
}
