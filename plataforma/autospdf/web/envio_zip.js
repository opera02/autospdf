// O ZIP escolhido ou solto na tela: o diálogo diz o que vai e o que fica de fora, e só depois do botão os arquivos saem dele.
// O ZIP não vai ao servidor; cada arquivo segue pelo envio de sempre.

import { avisar, botao, dialogo, el, plural, tamanho } from "./base.js";
import { extrairDoZip, LIMITES_ZIP, listarZip, ZipRecusado } from "./abrir_zip.js";
import { cartao } from "./envio_partes.js";

export const ehZip = (f) => /\.zip$/i.test(f.name);
const MOSTRAR = 200, AVISOS = 5, MAX_CAMINHO = 500;   // o mesmo limite de pasta do servidor

/** Falta um arquivo que a pessoa mandou: o aviso só some quando ela o fecha. */
export function avisarFalhas(falhas, outros) {
  for (const f of falhas.slice(0, AVISOS)) avisar(f, "erro", { duracao: 0 });
  if (falhas.length > AVISOS) avisar(outros(falhas.length - AVISOS), "erro", { duracao: 0 });
}

const subpasta = (pasta, pastas) => (pastas.length ? `${pasta === "/" ? "" : pasta}/${pastas.join("/")}`.slice(0, MAX_CAMINHO) : pasta);

function lista(rotulo, itens, detalhe) {
  return el("ul", { class: "lista-zip", "aria-label": rotulo, tabindex: "0" },
    itens.slice(0, MOSTRAR).map((i) => el("li", {}, el("span", { class: "zip-nome", texto: i.caminho }), el("span", { class: "sutil", texto: detalhe(i) }))),
    itens.length > MOSTRAR ? el("li", { class: "sutil", texto: `E mais ${(itens.length - MOSTRAR).toLocaleString("pt-BR")}.` }) : null);
}

/** Devolve { manter } ou null se a pessoa desistir. `monitorada(pasta)`: a automação ativa daquela pasta, ou null. */
function perguntar(nome, vao, fora, ignorados, pasta, monitorada) {
  return dialogo(`Abrir “${nome}”`, (corpo, fechar) => {
    const manter = el("input", { type: "checkbox", id: "zip-pastas", "aria-describedby": "zip-pastas-ajuda" });
    const comPastas = vao.some((i) => i.pastas.length);
    const automacao = el("p", { class: "ajuda", role: "status" });
    const dizerAutomacao = () => {   // a pasta que veio no ZIP pode ter o nome de uma monitorada
      const nomes = [...new Set(vao.map((i) => monitorada(manter.checked ? subpasta(pasta, i.pastas) : pasta)?.nome).filter(Boolean))];
      automacao.textContent = nomes.length ? `Há pasta monitorada no destino: os PDFs que vão para ela passam pela automação ${nomes.map((n) => `“${n}”`).join(", ")}.` : "";
    };
    manter.addEventListener("change", dizerAutomacao);
    dizerAutomacao();
    const form = el("form", { class: "formulario", novalidate: true },
      vao.length ? el("p", { class: "texto-dialogo", texto: `Vão para Meus arquivos${pasta !== "/" ? `, na pasta ${pasta}` : ""}:` })
        : el("p", { class: "erro", role: "alert", texto: "Nada deste ZIP pode ser enviado." }),
      vao.length ? lista("Arquivos que serão enviados", vao, (i) => tamanho(i.tamanho)) : null,
      fora.length ? el("h3", { class: "zip-titulo", texto: `Ficam de fora (${fora.length.toLocaleString("pt-BR")})` }) : null,
      fora.length ? lista("Arquivos que ficam de fora", fora, (i) => i.motivo) : null,
      ignorados ? el("p", { class: "ajuda", texto: `${plural(ignorados, "arquivo do sistema foi ignorado", "arquivos do sistema foram ignorados")}.` }) : null,
      comPastas ? el("label", { class: "caixa", for: "zip-pastas" }, manter, el("span", { texto: "Manter as pastas do ZIP" })) : null,
      comPastas ? el("p", { class: "ajuda", id: "zip-pastas-ajuda", texto: "Ligado, cada arquivo vai para a subpasta que tinha no ZIP. Desligado, vão todos juntos." }) : null,
      automacao,
      el("div", { class: "dialogo-acoes" }, botao("Cancelar", { classe: "secundario", onclick: () => fechar(null) }),
        vao.length ? botao(`Enviar ${plural(vao.length, "arquivo", "arquivos")}`, { classe: "primario", tipo: "submit" }) : null));
    form.addEventListener("submit", (ev) => { ev.preventDefault(); if (vao.length) fechar({ manter: !!manter.checked }); });
    corpo.append(form);
  });
}

/**
 * Mostra o que há no ZIP e, confirmado, tira os arquivos. Devolve { arquivos, destinos, perdidos } (arquivo -> pasta; o que não saiu) ou null.
 * `recusa(nome, tamanho)` é a regra do envio: o motivo para o arquivo ficar de fora, ou "".
 */
export async function abrirZip(zip, { pasta, recusa, monitorada = () => null }) {
  let lido;
  try { lido = await listarZip(zip, LIMITES_ZIP, recusa); }
  catch (e) {
    avisar(`“${zip.name}” não foi aberto: ${e instanceof ZipRecusado ? e.message : "não foi possível ler o arquivo."}`, "erro", { duracao: 15000 });
    return null;
  }
  const vao = lido.itens.filter((i) => !i.motivo);
  const escolha = await perguntar(zip.name, vao, lido.itens.filter((i) => i.motivo), lido.ignorados, pasta, monitorada);
  if (!escolha) return null;
  const arquivos = [], destinos = new Map(), falhas = [], perdidos = [];
  const andamento = cartao(`Abertura de ${zip.name}`);
  try {
    for (const [n, i] of vao.entries()) {
      andamento.andamento(n / vao.length, `Abrindo o ZIP: ${n + 1} de ${vao.length}…`);
      try {
        const arquivo = new File([await extrairDoZip(zip, i)], i.nome);
        arquivos.push(arquivo);
        destinos.set(arquivo, escolha.manter ? subpasta(pasta, i.pastas) : pasta);
      } catch (e) { perdidos.push(i.caminho); falhas.push(`“${i.caminho}” não saiu do ZIP: ${e.message}`); }
    }
  } finally { andamento.remover(); }
  avisarFalhas(falhas, (n) => `Outros ${n} arquivos também não saíram do ZIP.`);
  return arquivos.length ? { arquivos, destinos, perdidos } : null;
}
