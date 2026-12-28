//! autospdf-traco: converte as imagens de um PDF em preto e branco puro (1 bit), para diminuir documento digitalizado.
//! Escrito do zero para o AutosPDF, sobre as bibliotecas do PdfCraft (MIT OR Apache-2.0).

mod cor;
mod documento;
mod leitura;
mod traco;

use std::io::Write;
use std::path::PathBuf;
use std::process::ExitCode;

use documento::{Erro, converter};
use traco::Ajuste;

const USO: &str = "uso: autospdf-traco <entrada.pdf> <saida.pdf> [--limiar 0..100] [--contorno 1..3]";

struct Pedido {
    entrada: PathBuf,
    saida: PathBuf,
    ajuste: Ajuste,
}

fn ler_argumentos(argumentos: impl Iterator<Item = std::ffi::OsString>) -> Option<Pedido> {
    let mut argumentos = argumentos;
    let mut arquivos = Vec::new();
    let mut ajuste = Ajuste { limiar: 50, contorno: 1 };
    while let Some(a) = argumentos.next() {
        let mut numero = || argumentos.next()?.to_str()?.parse::<u8>().ok();
        match a.to_str() {
            Some("--limiar") => ajuste.limiar = numero().filter(|v| *v <= 100)?,
            Some("--contorno") => ajuste.contorno = numero().filter(|v| (1..=3).contains(v))?,
            Some(outro) if outro.starts_with("--") => return None,
            _ => arquivos.push(PathBuf::from(a)),
        }
    }
    let [entrada, saida] = <[PathBuf; 2]>::try_from(arquivos).ok()?;
    Some(Pedido { entrada, saida, ajuste })
}

fn main() -> ExitCode {
    // A mensagem de um pânico citaria caminhos do código; quem chama só espera uma linha em português.
    std::panic::set_hook(Box::new(|_| {}));
    let Some(p) = ler_argumentos(std::env::args_os().skip(1)) else {
        let _ = writeln!(std::io::stderr(), "{USO}");
        return ExitCode::FAILURE;
    };
    let resultado = std::panic::catch_unwind(|| converter(&p.entrada, &p.saida, p.ajuste))
        .unwrap_or_else(|_| Err(Erro::Ilegivel("o arquivo está danificado".into())));
    match resultado {
        Ok(r) => match writeln!(std::io::stdout(), "{}", r.json()) {
            Ok(()) => ExitCode::SUCCESS,
            Err(_) => ExitCode::FAILURE,
        },
        Err(e) => {
            let _ = writeln!(std::io::stderr(), "{e}");
            ExitCode::FAILURE
        }
    }
}
