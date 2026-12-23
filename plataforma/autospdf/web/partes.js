// Envio de um arquivo em partes (ADR 79), sem depender do resto da interface: a página do celular, que é isolada, usa o mesmo código.
// Cada parte leva o SHA-256 dela, só a que falhou é repetida, e quem perde a conexão continua de onde parou.

const TENTATIVAS = 5;
const esperar = (ms) => new Promise((ok) => setTimeout(ok, ms));

export function tamanho(bytes) {
  if (bytes == null || isNaN(bytes)) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toLocaleString("pt-BR", { maximumFractionDigits: 1 })} KB`;
  return `${(bytes / 1024 / 1024).toLocaleString("pt-BR", { maximumFractionDigits: 1 })} MB`;
}

/** O navegador só calcula o SHA-256 em conexão segura. */
export const podeIrEmPartes = () => !!(window.crypto && crypto.subtle);

class Desistiu extends Error {}

/** Uma parte. XMLHttpRequest porque o fetch não informa quanto já saiu. */
function mandarParte(endereco, cabecalhos, dados, sha256, controle, aoAndar) {
  return new Promise((ok, falha) => {
    const x = new XMLHttpRequest();
    const erro = (mensagem, status, codigo) => { const e = new Error(mensagem); e.status = status; e.codigo = codigo; falha(e); };
    x.open("POST", endereco);
    for (const [k, v] of Object.entries(cabecalhos)) x.setRequestHeader(k, v);
    x.upload.addEventListener("progress", (ev) => aoAndar(Math.min(ev.loaded, dados.size)));
    x.addEventListener("load", () => {
      if (x.status < 300) return ok();
      let info = null;
      try { info = JSON.parse(x.responseText).erro; } catch { /* resposta de um proxy no caminho */ }
      return erro((info && info.mensagem) || `Falha (${x.status}).`, x.status, info && info.codigo);
    });
    x.addEventListener("error", () => erro("Sem conexão com o servidor.", 0));
    x.addEventListener("abort", () => falha(new Desistiu()));
    controle.parar = () => x.abort();
    const f = new FormData(); f.append("sha256", sha256); f.append("parte", dados, "parte");
    x.send(f);
  });
}

const PASSAGEIROS = new Set(["parte_corrompida", "parte_tamanho", "servidor_ocupado"]);
const passageiro = (e) => !e.status || e.status === 408 || e.status === 429 || e.status >= 500 && e.status !== 507 || PASSAGEIROS.has(e.codigo);

async function comNovaTentativa(fazer, controle) {
  for (let i = 1; ; i++) {
    if (controle.desistiu) throw new Desistiu();
    try { return await fazer(); }
    catch (e) {
      if (e instanceof Desistiu || !passageiro(e) || i >= TENTATIVAS) throw e;
      await esperar(1000 * 2 ** (i - 1));
    }
  }
}

const hex = (b) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");

/**
 * Manda `arq` (um File ou Blob) e devolve o resultado, ou null se a pessoa desistiu.
 *   pedido     o que descreve o envio: nome, tipo, pasta…
 *   rota       onde ficam os envios; `pedir(metodo, caminho, corpo)` chama a API e `cabecalhos()` são os de cada parte
 *   tela       andamento(fração, frase), cancelar(aoCancelar ou null), perguntar(frase) → sim ou não, aceitar(risco) → o aceite ou null
 */
export async function enviarEmPartes(arq, pedido, { rota, pedir, cabecalhos = () => ({}), tela }) {
  if (!podeIrEmPartes()) throw new Error("Arquivos deste tamanho só podem ser enviados por conexão segura (endereço com https).");
  const nome = pedido.nome, converte = (pedido.tipo || "pdf") !== "pdf";
  const envio = await pedir("POST", rota, { ...pedido, tamanho: arq.size });
  const endereco = `${rota}/${envio.id}`, controle = { desistiu: false, parar: null };
  const desistir = () => { controle.desistiu = true; if (controle.parar) controle.parar(); };
  const avisarSaida = (ev) => { ev.preventDefault(); };

  const mandarPartes = async () => {
    const { recebidas } = await comNovaTentativa(() => pedir("GET", endereco), controle);
    const prontas = new Set(recebidas.map((r) => r.numero));
    let feito = recebidas.reduce((s, r) => s + r.tamanho, 0);
    const mostrar = (n, parcial) => tela.andamento((feito + parcial) / arq.size, `Enviando “${nome}”: ${tamanho(feito + parcial)} de ${tamanho(arq.size)} (parte ${n} de ${envio.partes})`);
    for (let n = 1; n <= envio.partes; n++) {
      if (prontas.has(n)) continue;
      const dados = arq.slice((n - 1) * envio.parte_bytes, n * envio.parte_bytes);
      mostrar(n, 0);
      let sha;
      try { sha = hex(await crypto.subtle.digest("SHA-256", await dados.arrayBuffer())); }
      catch { throw new Error("Não foi possível ler o arquivo neste aparelho. Ele foi movido ou alterado?"); }
      await comNovaTentativa(() => mandarParte(`${endereco}/partes/${n}`, cabecalhos(), dados, sha, controle, (b) => mostrar(n, b)), controle);
      feito += dados.size;
    }
  };

  const concluir = async (aceite) => {
    // Daqui em diante o servidor termina sozinho. A conversão espera a vez numa fila e ainda pode ser cancelada.
    if (converte) tela.andamento(null, `Convertendo “${nome}” em PDF. Isso pode levar alguns minutos.`);
    else { tela.andamento(1, `Gravando “${nome}” no servidor…`); tela.cancelar(null); }
    let r = await comNovaTentativa(() => pedir("POST", `${endereco}/concluir`, aceite ? { aceite_riscos: aceite } : {}), controle);
    window.removeEventListener("beforeunload", avisarSaida);
    while (r.estado === "montando") {
      await esperar(2000);
      r = await comNovaTentativa(() => pedir("GET", endereco), controle);
    }
    if (r.estado === "concluido") return r.resultado;
    const e = new Error((r.erro && r.erro.mensagem) || "Não foi possível gravar o arquivo.");
    e.definitivo = r.estado === "falhou"; e.risco = r.erro && r.erro.risco;
    throw e;
  };

  let terminou = false, aceite = "";
  try {
    for (;;) {
      try {
        window.addEventListener("beforeunload", avisarSaida);
        tela.cancelar(desistir);
        await mandarPartes();
        const r = await concluir(aceite);
        terminou = true;
        return r;
      } catch (e) {
        if (e instanceof Desistiu) return null;
        if (e.risco) {
          aceite = await tela.aceitar(e.risco);
          if (!aceite) return null;
        } else {
          if (e.definitivo || e.status === 401 || e.status === 403 || e.status === 404) throw e;
          if (!(await tela.perguntar(`O envio de “${nome}” parou. ${e.message} O que já foi enviado está guardado.`))) return null;
        }
      }
    }
  } finally {
    window.removeEventListener("beforeunload", avisarSaida);
    if (!terminou) pedir("DELETE", endereco).catch(() => { /* a limpeza do servidor apaga depois */ });
  }
}
