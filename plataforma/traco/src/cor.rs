//! Espaços de cor: de um valor guardado no PDF ao tom de cinza (0 preto, 255 branco).

use pdfcraft_cos::{Dict, Document, Object, Stream};

/// Um espaço dentro de outro (o de base de uma paleta, o alternativo de uma tinta): mais fundo que isto é arquivo malfeito.
const FUNDO_MAXIMO: usize = 4;
/// Paleta: 256 cores de 4 componentes. Tabela de tinta: bem menos que isto.
const TABELA_MAXIMA: usize = 64 << 10;

/// Cada componente chega como 0 a 255, já na faixa do espaço.
#[derive(Debug, PartialEq)]
pub enum Espaco {
    Cinza,
    Rgb,
    Cmyk,
    /// Só a luminosidade interessa; `a` e `b` são lidos e ignorados.
    Lab,
    /// Um componente cujo tom já está calculado: paleta (por posição) ou tinta especial (por intensidade).
    Tabela {
        tons: Vec<u8>,
        indexado: bool,
    },
}

impl Espaco {
    pub fn componentes(&self) -> usize {
        match self {
            Espaco::Cinza | Espaco::Tabela { .. } => 1,
            Espaco::Rgb | Espaco::Lab => 3,
            Espaco::Cmyk => 4,
        }
    }

    pub fn tom(&self, c: &[u8]) -> u8 {
        match (self, c) {
            (Espaco::Cinza, [v, ..]) | (Espaco::Lab, [v, ..]) => *v,
            (Espaco::Rgb, [r, g, b, ..]) => luminancia(*r, *g, *b),
            (Espaco::Cmyk, [c, m, y, k]) => {
                let luz = |t: u8| (u32::from(255 - t) * u32::from(255 - k) / 255) as u8;
                luminancia(luz(*c), luz(*m), luz(*y))
            }
            // Posição além do fim da paleta: vale a última cor, como nos leitores.
            (Espaco::Tabela { tons, .. }, [v, ..]) => tons.get(usize::from(*v)).or(tons.last()).copied().unwrap_or(255),
            _ => 255,
        }
    }

    /// A faixa do componente `i` quando a imagem não traz /Decode, e o divisor que a leva a 0..1.
    fn faixa(&self, i: usize, maior: f64) -> (f64, f64, f64) {
        match self {
            Espaco::Tabela { indexado: true, .. } => (0.0, maior, 255.0),
            Espaco::Lab if i == 0 => (0.0, 100.0, 100.0),
            _ => (0.0, 1.0, 1.0),
        }
    }

    /// Para cada componente, o valor de 0 a 255 de cada amostra possível (de 16 bits, só o byte alto), com o /Decode aplicado.
    pub fn tabelas(&self, bits: u8, decode: Option<&[f64]>) -> Vec<[u8; 256]> {
        let niveis = 1usize << bits.min(8);
        // O maior índice de uma imagem de 16 bits não existe em paleta: a norma só permite até 8.
        let maior = (niveis - 1) as f64;
        (0..self.componentes())
            .map(|i| {
                let (de, ate, divisor) = self.faixa(i, maior);
                let (de, ate) = match decode.and_then(|d| d.get(2 * i..2 * i + 2)) {
                    Some([a, b]) => (*a, *b),
                    _ => (de, ate),
                };
                let mut t = [0u8; 256];
                for (v, saida) in t.iter_mut().enumerate().take(niveis) {
                    *saida = para_byte((de + v as f64 * (ate - de) / maior) / divisor);
                }
                t
            })
            .collect()
    }
}

fn luminancia(r: u8, g: u8, b: u8) -> u8 {
    ((77 * u32::from(r) + 150 * u32::from(g) + 29 * u32::from(b) + 128) >> 8) as u8
}

fn para_byte(v: f64) -> u8 {
    (v * 255.0).round().clamp(0.0, 255.0) as u8
}

pub fn numeros(doc: &Document, o: &Object) -> Option<Vec<f64>> {
    doc.resolve(o).as_array()?.iter().map(|v| doc.resolve(v).as_f64()).collect()
}

pub fn inteiro(doc: &Document, d: &Dict, chave: &[u8]) -> Option<i64> {
    d.get(chave).and_then(|v| doc.resolve(v).as_int())
}

/// `None`: um espaço que este programa não sabe levar a tons de cinza.
pub fn ler_espaco(doc: &Document, o: &Object) -> Option<Espaco> {
    ler(doc, o, 0)
}

fn ler(doc: &Document, o: &Object, fundo: usize) -> Option<Espaco> {
    if fundo > FUNDO_MAXIMO {
        return None;
    }
    let o = doc.resolve(o);
    let lista = match &*o {
        Object::Name(n) => return por_nome(n),
        Object::Array(a) => a,
        _ => return None,
    };
    let nome = doc.resolve(lista.first()?);
    match nome.as_name()? {
        b"ICCBased" => perfil(doc, lista.get(1)?, fundo),
        b"Lab" => Some(Espaco::Lab),
        b"Indexed" | b"I" => paleta(doc, lista, fundo),
        b"Separation" | b"DeviceN" => tinta(doc, lista, fundo),
        outro => por_nome(outro),
    }
}

fn por_nome(nome: &[u8]) -> Option<Espaco> {
    match nome {
        b"DeviceGray" | b"G" | b"CalGray" => Some(Espaco::Cinza),
        b"DeviceRGB" | b"RGB" | b"CalRGB" => Some(Espaco::Rgb),
        b"DeviceCMYK" | b"CMYK" => Some(Espaco::Cmyk),
        _ => None,
    }
}

fn perfil(doc: &Document, o: &Object, fundo: usize) -> Option<Espaco> {
    let d = doc.dict(o)?;
    // O alternativo diz quando os 3 componentes são Lab; sem ele, a quantidade basta.
    if let Some(Espaco::Lab) = d.get(b"Alternate").and_then(|a| ler(doc, a, fundo + 1)) {
        return Some(Espaco::Lab);
    }
    match inteiro(doc, &d, b"N")? {
        1 => Some(Espaco::Cinza),
        3 => Some(Espaco::Rgb),
        4 => Some(Espaco::Cmyk),
        _ => None,
    }
}

fn conteudo(doc: &Document, s: &Stream) -> Option<Vec<u8>> {
    doc.with_direct_parms(s).decoded_within(TABELA_MAXIMA).ok()
}

fn paleta(doc: &Document, lista: &[Object], fundo: usize) -> Option<Espaco> {
    let base = ler(doc, lista.get(1)?, fundo + 1)?;
    if matches!(base, Espaco::Tabela { indexado: true, .. }) {
        return None;
    }
    let ultima = usize::try_from(doc.resolve(lista.get(2)?).as_int()?).ok()?.min(255);
    let cores = match &*doc.resolve(lista.get(3)?) {
        Object::String(s) => s.bytes.clone(),
        Object::Stream(s) => conteudo(doc, s)?,
        _ => return None,
    };
    let tons: Vec<u8> = cores.chunks_exact(base.componentes()).take(ultima + 1).map(|c| base.tom(c)).collect();
    (!tons.is_empty()).then_some(Espaco::Tabela { tons, indexado: true })
}

/// Tinta especial de um componente: 0 é papel sem tinta. DeviceN de várias tintas fica de fora.
fn tinta(doc: &Document, lista: &[Object], fundo: usize) -> Option<Espaco> {
    let nomes = doc.resolve(lista.get(1)?);
    let nome = match &*nomes {
        Object::Name(n) => n.clone(),
        Object::Array(a) if a.len() == 1 => doc.resolve(a.first()?).as_name()?.to_vec(),
        _ => return None,
    };
    if matches!(nome.as_slice(), b"Black" | b"All") {
        return Some(Espaco::Tabela { tons: (0..=255).rev().collect(), indexado: false });
    }
    let alternativo = ler(doc, lista.get(2)?, fundo + 1)?;
    let funcao = Funcao::ler(doc, lista.get(3)?, alternativo.componentes())?;
    let tons = (0..=255u8)
        .map(|v| {
            let cor: Vec<u8> =
                funcao.valores(f64::from(v) / 255.0).iter().enumerate().map(|(i, x)| para_byte(x / alternativo.faixa(i, 255.0).2)).collect();
            alternativo.tom(&cor)
        })
        .collect();
    Some(Espaco::Tabela { tons, indexado: false })
}

/// A função que leva a intensidade da tinta à cor alternativa: exponencial (tipo 2) ou por amostras (tipo 0) de 8 bits.
/// A de PostScript (tipo 4) não é calculada, e a imagem fica como está.
enum Funcao {
    Exponencial { inicio: Vec<f64>, fim: Vec<f64>, expoente: f64 },
    Amostras(Vec<Vec<f64>>),
}

impl Funcao {
    fn ler(doc: &Document, o: &Object, saidas: usize) -> Option<Funcao> {
        let o = doc.resolve(o);
        let d = o.as_dict()?;
        let lista = |chave: &[u8]| d.get(chave).and_then(|v| numeros(doc, v));
        match (inteiro(doc, d, b"FunctionType")?, &*o) {
            (2, _) => {
                let inicio = lista(b"C0").unwrap_or_else(|| vec![0.0]);
                let fim = lista(b"C1").unwrap_or_else(|| vec![1.0]);
                let expoente = d.get(b"N").and_then(|v| doc.resolve(v).as_f64())?;
                (inicio.len() == saidas && fim.len() == saidas).then_some(Funcao::Exponencial { inicio, fim, expoente })
            }
            (0, Object::Stream(s)) if inteiro(doc, d, b"BitsPerSample") == Some(8) => {
                let faixa = lista(b"Decode").or_else(|| lista(b"Range")).filter(|f| f.len() == 2 * saidas)?;
                let quantas = lista(b"Size").filter(|t| t.len() == 1)?.first().copied()? as usize;
                let valor = |(v, [de, ate]): (&u8, &[f64; 2])| de + f64::from(*v) * (ate - de) / 255.0;
                let dados = conteudo(doc, s)?;
                let amostras: Vec<Vec<f64>> =
                    dados.chunks_exact(saidas).take(quantas).map(|c| c.iter().zip(faixa.as_chunks::<2>().0).map(valor).collect()).collect();
                (!amostras.is_empty()).then_some(Funcao::Amostras(amostras))
            }
            _ => None,
        }
    }

    fn valores(&self, t: f64) -> Vec<f64> {
        let entre = |a: &[f64], b: &[f64], f: f64| a.iter().zip(b).map(|(a, b)| a + f * (b - a)).collect();
        match self {
            Funcao::Exponencial { inicio, fim, expoente } => entre(inicio, fim, t.powf(*expoente)),
            Funcao::Amostras(a) => {
                let ponto = t * (a.len() - 1) as f64;
                let i = ponto as usize;
                match (a.get(i), a.get(i + 1)) {
                    (Some(x), Some(y)) => entre(x, y, ponto.fract()),
                    (Some(x), None) => x.clone(),
                    _ => Vec::new(),
                }
            }
        }
    }
}

#[cfg(test)]
mod testes {
    use super::*;

    #[test]
    fn preto_e_branco_nos_extremos_de_cada_espaco() {
        assert_eq!((Espaco::Rgb.tom(&[0, 0, 0]), Espaco::Rgb.tom(&[255, 255, 255])), (0, 255));
        assert_eq!((Espaco::Cmyk.tom(&[0, 0, 0, 255]), Espaco::Cmyk.tom(&[0, 0, 0, 0])), (0, 255));
        assert_eq!(Espaco::Cmyk.tom(&[255, 255, 255, 0]), 0);
        assert_eq!((Espaco::Lab.tom(&[0, 128, 128]), Espaco::Lab.tom(&[255, 128, 128])), (0, 255));
    }

    #[test]
    fn decode_invertido_troca_os_extremos_e_o_padrao_alcanca_os_dois() {
        for bits in [2u8, 4, 8, 16] {
            let ultimo = (1usize << bits.min(8)) - 1;
            let normal = Espaco::Cinza.tabelas(bits, None);
            assert_eq!((normal[0][0], normal[0][ultimo]), (0, 255), "{bits} bits");
            let trocado = Espaco::Cinza.tabelas(bits, Some(&[1.0, 0.0]));
            assert_eq!((trocado[0][0], trocado[0][ultimo]), (255, 0), "{bits} bits");
        }
        let lab = Espaco::Lab.tabelas(8, Some(&[0.0, 100.0, -128.0, 127.0, -128.0, 127.0]));
        assert_eq!((lab[0][0], lab[0][255]), (0, 255));
    }
}
