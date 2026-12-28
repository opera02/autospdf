//! Os pontos de uma imagem do PDF em tons de cinza, qualquer que seja o formato em que ela está guardada.

use craft_image_codecs::{ChannelLayout, CodecError, DecodeOptions, Format, Limits as LimitesJpx, SampleType};
use pdfcraft_cos::{Dict, Document, ImageBudget, MAX_DECODED, Object, Stream};
use pdfcraft_filters::{Filter, Params};
use zune_core::{bytestream::ZCursor, options::DecoderOptions};
use zune_jpeg::JpegDecoder;

use crate::cor::{Espaco, inteiro, ler_espaco, numeros};

/// Acima disto a imagem fica como está.
pub const PONTOS_MAXIMOS: u64 = 200_000_000;
/// O que um JPEG progressivo ou um JPEG 2000 pode ocupar ao ser aberto por inteiro.
const MEMORIA_MAXIMA: u64 = 512 << 20;

/// Por que uma imagem fica como está.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Motivo {
    Formato,
    Grande,
    Danificada,
}

pub struct Cinza {
    pub largura: usize,
    pub altura: usize,
    /// Um byte por ponto, linha a linha: 0 preto, 255 branco.
    pub pontos: Vec<u8>,
}

/// O quadro de um JPEG progressivo de 8 bits (SOF2).
struct Progressivo {
    largura: u32,
    altura: u32,
    componentes: u8,
    /// Os componentes se chamam R, G e B: não há YCbCr a desfazer.
    rgb: bool,
    /// O que ele ocupa aberto: os coeficientes, de 2 bytes, e as amostras.
    memoria: u64,
}

impl Progressivo {
    fn ler(dados: &[u8]) -> Option<Self> {
        let mut resto = dados.strip_prefix(b"\xFF\xD8")?;
        loop {
            let (marca, depois) = match resto {
                [0xFF, 0xFF, ..] => {
                    resto = &resto[1..];
                    continue;
                }
                [0xFF, 0x01 | 0xD0..=0xD7, depois @ ..] => {
                    resto = depois;
                    continue;
                }
                [0xFF, marca, depois @ ..] => (*marca, depois),
                _ => return None,
            };
            let tamanho = usize::from(u16::from_be_bytes([*depois.first()?, *depois.get(1)?]));
            let segmento = depois.get(2..tamanho)?;
            match marca {
                0xC2 => return Self::do_segmento(segmento),
                0xC0 | 0xC1 | 0xC3 | 0xC5..=0xC7 | 0xC9..=0xCB | 0xCD..=0xCF | 0xD9 | 0xDA => return None,
                _ => resto = depois.get(tamanho..)?,
            }
        }
    }

    fn do_segmento(s: &[u8]) -> Option<Self> {
        let &[8, a1, a0, l1, l0, componentes, ref resto @ ..] = s else { return None };
        let partes = resto.as_chunks::<3>().0.get(..usize::from(componentes))?;
        let (altura, largura) = (u64::from(u16::from_be_bytes([a1, a0])), u64::from(u16::from_be_bytes([l1, l0])));
        let vezes = |f: fn(u8) -> u8| partes.iter().map(|p| u64::from(f(p[1]))).max();
        let (h, v) = (vezes(|hv| hv >> 4)?.max(1), vezes(|hv| hv & 15)?.max(1));
        let blocos: u64 = partes.iter().map(|p| u64::from(p[1] >> 4) * u64::from(p[1] & 15)).sum();
        let coeficientes = largura.div_ceil(8 * h) * altura.div_ceil(8 * v) * blocos * 64 * 2;
        Some(Self {
            largura: largura as u32,
            altura: altura as u32,
            componentes,
            rgb: partes.iter().map(|p| p[0]).eq(*b"RGB"),
            memoria: coeficientes + largura * altura * u64::from(componentes),
        })
    }
}

/// De YCbCr para RGB, no lugar (T.871). Com um quarto componente (YCCK), o RGB é o contrário da tinta, e é a tinta que o PDF guarda.
fn de_ycc(amostras: &mut [u8], n: usize) {
    for p in amostras.chunks_exact_mut(n) {
        let [y, cb, cr, ..] = p else { continue };
        let (l, b, r) = (f32::from(*y), f32::from(*cb) - 128.0, f32::from(*cr) - 128.0);
        let rgb = [l + 1.402 * r, l - 0.344_136 * b - 0.714_136 * r, l + 1.772 * b].map(|v| v.round() as u8);
        [*y, *cb, *cr] = if n == 4 { rgb.map(|v| 255 - v) } else { rgb };
    }
}

/// A imagem com /Filter e /DecodeParms sem referências, como os decodificadores os esperam.
pub fn com_filtros_diretos(doc: &Document, s: &Stream) -> Stream {
    let mut s = s.clone();
    if let Some(f) = s.dict.get(b"Filter").map(|f| doc.resolve(f)) {
        let direto = match &*f {
            Object::Array(a) => Object::Array(a.iter().map(|x| (*doc.resolve(x)).clone()).collect()),
            outro => outro.clone(),
        };
        s.dict.set(b"Filter".to_vec(), direto);
    }
    doc.with_direct_parms(&s).into_owned()
}

/// Já tem 1 bit por ponto: fax, JBIG2 ou 1 bit de um componente só (cinza, paleta de duas cores).
pub fn um_bit(doc: &Document, s: &Stream) -> bool {
    match s.filters().last() {
        Some((Filter::CcittFax | Filter::Jbig2, _)) => return true,
        Some((Filter::Dct | Filter::Jpx, _)) => return false,
        _ => {}
    }
    inteiro(doc, &s.dict, b"BitsPerComponent") == Some(1)
        && s.dict.get(b"ColorSpace").and_then(|c| ler_espaco(doc, c)).is_none_or(|e| e.componentes() == 1)
}

pub fn ler(doc: &Document, s: &Stream, orcamento: &mut ImageBudget) -> Result<Cinza, Motivo> {
    let d = &s.dict;
    // Dados num arquivo de fora, ou transparência dentro do próprio JPEG 2000.
    if d.contains(b"F") || inteiro(doc, d, b"SMaskInData").is_some_and(|v| v != 0) || tem_matte(doc, d) {
        return Err(Motivo::Formato);
    }
    let lado = |chave: &[u8]| inteiro(doc, d, chave).and_then(|v| u32::try_from(v).ok()).filter(|v| *v > 0).ok_or(Motivo::Danificada);
    let (largura, altura) = (lado(b"Width")?, lado(b"Height")?);
    if u64::from(largura) * u64::from(altura) > PONTOS_MAXIMOS {
        return Err(Motivo::Grande);
    }
    let espaco = match d.get(b"ColorSpace") {
        Some(c) => Some(ler_espaco(doc, c).ok_or(Motivo::Formato)?),
        None => None,
    };
    let cadeia = s.filters();
    let (antes, codec) = match cadeia.split_last() {
        Some(((f @ (Filter::Dct | Filter::Jpx), _), antes)) => (antes, Some(f)),
        _ => (&cadeia[..], None),
    };
    if antes.iter().any(|(f, _)| !f.is_decodable()) {
        return Err(Motivo::Formato);
    }
    let pedido = Pedido { doc, dict: d, largura, altura, espaco };
    match codec {
        None => pedido.sem_codec(s, orcamento),
        Some(codec) => {
            let aberto = desembrulhar(s, antes, orcamento)?;
            let dados = aberto.as_deref().unwrap_or(&s.raw);
            if !orcamento.pay_jpeg(3 * u64::from(largura) * u64::from(altura), dados) {
                return Err(Motivo::Grande);
            }
            if matches!(codec, Filter::Dct) { pedido.jpeg(dados) } else { pedido.jpeg2000(dados) }
        }
    }
}

/// /Matte guarda uma cor no espaço da imagem, misturada aos pontos: converter um sem o outro mudaria o desenho.
fn tem_matte(doc: &Document, d: &Dict) -> bool {
    d.get(b"SMask").and_then(|m| doc.dict(m)).is_some_and(|m| m.contains(b"Matte"))
}

/// Os filtros antes do JPEG (um Flate por fora, por exemplo). `None`: não há nenhum.
fn desembrulhar(s: &Stream, antes: &[(Filter, Params)], orcamento: &mut ImageBudget) -> Result<Option<Vec<u8>>, Motivo> {
    if antes.is_empty() {
        return Ok(None);
    }
    orcamento.decode_chain(antes, &s.raw, MAX_DECODED).map(Some).map_err(|_| falha(orcamento))
}

fn falha(orcamento: &ImageBudget) -> Motivo {
    if orcamento.work_left() == 0 { Motivo::Grande } else { Motivo::Danificada }
}

struct Pedido<'a> {
    doc: &'a Document,
    dict: &'a Dict,
    largura: u32,
    altura: u32,
    /// `None`: o dicionário não diz, e vale o que o JPEG tiver.
    espaco: Option<Espaco>,
}

impl Pedido<'_> {
    fn sem_codec(self, s: &Stream, orcamento: &mut ImageBudget) -> Result<Cinza, Motivo> {
        let bits = match inteiro(self.doc, self.dict, b"BitsPerComponent") {
            Some(b @ (1 | 2 | 4 | 8 | 16)) => b as u8,
            _ => return Err(Motivo::Danificada),
        };
        let conversor = self.conversor(None, bits)?;
        let (l, a) = (self.largura as usize, self.altura as usize);
        let passo = (l * conversor.componentes * usize::from(bits)).div_ceil(8);
        let total = passo.checked_mul(a).filter(|t| *t <= MAX_DECODED).ok_or(Motivo::Grande)?;
        // Folga para o byte de preditor de cada linha e para sobras no fim; mais que isso é bomba de descompressão.
        let dados = orcamento.decode(self.doc, s, (total + a).saturating_mul(3).saturating_add(4096)).map_err(|_| falha(orcamento))?;
        if dados.len() < total {
            return Err(Motivo::Danificada);
        }
        let mut saida = Montagem::nova(l, a, conversor)?;
        for linha in dados.chunks_exact(passo).take(a) {
            saida.desempacotar(linha, bits);
        }
        saida.pronta()
    }

    fn jpeg(self, dados: &[u8]) -> Result<Cinza, Motivo> {
        let marca = craft_jpeg::adobe_transform(dados).or_else(|| self.color_transform());
        let mut limites = craft_jpeg::Limits::default();
        limites.max_pixels = PONTOS_MAXIMOS;
        limites.max_alloc = MEMORIA_MAXIMA;
        if let Some(quadro) = Progressivo::ler(dados) {
            return self.jpeg_progressivo(dados, &quadro, marca);
        }
        // Em faixas, o JPEG comum nunca ocupa a imagem inteira em cores.
        match craft_jpeg::Bands::new(dados, &limites, marca) {
            Ok(faixas) => {
                let n = faixas.components();
                let mut saida = self.montagem_jpeg(faixas.width(), faixas.height(), n)?;
                let mut leitor = faixas.reader();
                while let Some(faixa) = leitor.next_band().map_err(motivo_jpeg)? {
                    saida.amostras(faixa.samples, n == 4);
                }
                if leitor.damaged() { Err(Motivo::Danificada) } else { saida.pronta() }
            }
            Err(craft_jpeg::Error::Unsupported(_)) => {
                let lido = craft_jpeg::decode(dados, &limites, marca).map_err(motivo_jpeg)?;
                if lido.damaged {
                    return Err(Motivo::Danificada);
                }
                let mut saida = self.montagem_jpeg(lido.width, lido.height, lido.components)?;
                match lido.samples {
                    craft_jpeg::Samples::U8(v) => saida.amostras(&v, lido.components == 4),
                    craft_jpeg::Samples::U16(v) => {
                        saida.amostras(&v.iter().map(|x| (x >> 8) as u8).collect::<Vec<u8>>(), lido.components == 4);
                    }
                }
                saida.pronta()
            }
            Err(e) => Err(motivo_jpeg(e)),
        }
    }

    /// Só abre por inteiro. Não vai pela craft-jpeg: na revisão que o PdfCraft usa, ela pula 17 zeros onde a norma manda pular 16 (G.1.2.3), e
    /// de 600 imagens boas leu 355 com erro, 142 delas sem dizer nada. Esta leu as 600 como a libjpeg (2026-12-26).
    fn jpeg_progressivo(self, dados: &[u8], quadro: &Progressivo, marca: Option<u8>) -> Result<Cinza, Motivo> {
        let n = quadro.componentes;
        let mut saida = self.montagem_jpeg(quadro.largura, quadro.altura, n)?;
        if quadro.memoria > MEMORIA_MAXIMA {
            return Err(Motivo::Grande);
        }
        // No modo estrito, um arquivo cortado é erro, e não uma folha com o fim em branco.
        let opcoes = DecoderOptions::default().set_strict_mode(true).set_max_width(1 << 16).set_max_height(1 << 16);
        let mut leitor = JpegDecoder::new_with_options(ZCursor::new(dados), opcoes);
        leitor.decode_headers().map_err(|_| Motivo::Danificada)?;
        // Os valores guardados, sem conversão: a de cores é daqui, pela mesma regra do JPEG comum.
        let guardadas = leitor.input_colorspace().ok_or(Motivo::Danificada)?;
        leitor.set_options(leitor.options().jpeg_set_out_colorspace(guardadas));
        let mut amostras = leitor.decode().map_err(|_| Motivo::Danificada)?;
        if (n == 3 && marca != Some(0) && !quadro.rgb) || (n == 4 && marca == Some(2)) {
            de_ycc(&mut amostras, usize::from(n));
        }
        saida.amostras(&amostras, false);
        saida.pronta()
    }

    /// Sem a marca da Adobe no JPEG, vale o /ColorTransform do PDF (1: as cores estão em YCbCr ou YCCK).
    fn color_transform(&self) -> Option<u8> {
        let parms = self.doc.resolve(self.dict.get(b"DecodeParms")?);
        let d = match &*parms {
            Object::Array(a) => self.doc.dict(a.last()?)?,
            _ => parms.as_dict()?.clone(),
        };
        match (inteiro(self.doc, &d, b"ColorTransform")?, self.espaco.as_ref().map(Espaco::componentes)) {
            (1, Some(4)) => Some(2),
            (v, _) => u8::try_from(v).ok(),
        }
    }

    fn montagem_jpeg(&self, largura: u32, altura: u32, componentes: u8) -> Result<Montagem, Motivo> {
        if (largura, altura) != (self.largura, self.altura) {
            return Err(Motivo::Danificada);
        }
        Montagem::nova(largura as usize, altura as usize, self.conversor(Some(componentes), 8)?)
    }

    fn jpeg2000(self, dados: &[u8]) -> Result<Cinza, Motivo> {
        let opcoes = DecodeOptions { limits: LimitesJpx::new(1 << 18, 1 << 18, PONTOS_MAXIMOS, MEMORIA_MAXIMA), ..Default::default() };
        let lido = craft_image_codecs::decode_as_with(Format::Jp2, dados, &opcoes).map_err(|e| match e {
            CodecError::LimitExceeded(_) => Motivo::Grande,
            _ => Motivo::Formato,
        })?;
        let cores = match lido.layout() {
            ChannelLayout::Gray => 1,
            ChannelLayout::Rgb => 3,
            _ => return Err(Motivo::Formato),
        };
        if lido.dimensions() != (self.largura, self.altura) {
            return Err(Motivo::Danificada);
        }
        // Uma paleta por cima do JPEG 2000 usaria os valores como posições, e o decodificador já os trata como cor.
        if lido.sample_type() != SampleType::U8 || matches!(self.espaco, Some(Espaco::Tabela { .. } | Espaco::Lab)) {
            return Err(Motivo::Formato);
        }
        let mut saida = self.montagem_jpeg(self.largura, self.altura, cores)?;
        saida.amostras(lido.data(), false);
        saida.pronta()
    }

    /// `no_arquivo`: quantos componentes o JPEG tem, que precisam ser os do espaço de cor.
    fn conversor(&self, no_arquivo: Option<u8>, bits: u8) -> Result<Conversor, Motivo> {
        let suposto = match no_arquivo {
            Some(1) => Some(Espaco::Cinza),
            Some(3) => Some(Espaco::Rgb),
            Some(4) => Some(Espaco::Cmyk),
            _ => None,
        };
        let espaco = self.espaco.as_ref().or(suposto.as_ref()).ok_or(Motivo::Danificada)?;
        let componentes = espaco.componentes();
        if no_arquivo.is_some_and(|n| usize::from(n) != componentes) {
            return Err(Motivo::Danificada);
        }
        let decode = self.dict.get(b"Decode").and_then(|d| numeros(self.doc, d)).filter(|d| d.len() == 2 * componentes);
        let tabelas = espaco.tabelas(bits, decode.as_deref());
        Ok(Conversor { componentes, tons: Tons::novo(espaco, tabelas), chave: self.chave(componentes) })
    }

    /// /Mask com lista de números: a faixa de cor que não é desenhada.
    fn chave(&self, componentes: usize) -> Option<Vec<(f64, f64)>> {
        let faixas = numeros(self.doc, self.dict.get(b"Mask")?).filter(|n| n.len() == 2 * componentes)?;
        Some(faixas.as_chunks::<2>().0.iter().map(|[de, ate]| (*de, *ate)).collect())
    }
}

fn motivo_jpeg(e: craft_jpeg::Error) -> Motivo {
    match e {
        craft_jpeg::Error::Unsupported(_) => Motivo::Formato,
        craft_jpeg::Error::LimitExceeded(_) => Motivo::Grande,
        _ => Motivo::Danificada,
    }
}

/// Do valor guardado ao tom, com o /Decode já embutido nas tabelas.
enum Tons {
    Um(Box<[u8; 256]>),
    Rgb(Vec<[u8; 256]>),
    Cmyk(Vec<[u8; 256]>),
}

impl Tons {
    fn novo(espaco: &Espaco, tabelas: Vec<[u8; 256]>) -> Tons {
        match espaco {
            Espaco::Rgb => Tons::Rgb(tabelas),
            Espaco::Cmyk => Tons::Cmyk(tabelas),
            // De Lab, só o primeiro componente conta.
            _ => {
                let mut t = tabelas.first().copied().unwrap_or([0; 256]);
                t.iter_mut().for_each(|v| *v = espaco.tom(&[*v, 0, 0]));
                Tons::Um(Box::new(t))
            }
        }
    }

    fn tom(&self, ponto: &[u16], desloca: u8) -> u8 {
        let valor = |t: &[u8; 256], v: u16| t[usize::from((v >> desloca) as u8)];
        match (self, ponto) {
            (Tons::Um(t), [v, ..]) => valor(t, *v),
            (Tons::Rgb(t), [r, g, b]) => match t.as_slice() {
                [tr, tg, tb] => Espaco::Rgb.tom(&[valor(tr, *r), valor(tg, *g), valor(tb, *b)]),
                _ => 255,
            },
            (Tons::Cmyk(t), [c, m, y, k]) => match t.as_slice() {
                [tc, tm, ty, tk] => Espaco::Cmyk.tom(&[valor(tc, *c), valor(tm, *m), valor(ty, *y), valor(tk, *k)]),
                _ => 255,
            },
            _ => 255,
        }
    }
}

struct Conversor {
    componentes: usize,
    tons: Tons,
    chave: Option<Vec<(f64, f64)>>,
}

impl Conversor {
    fn linha(&self, amostras: &[u16], desloca: u8, saida: &mut Vec<u8>) {
        saida.extend(amostras.chunks_exact(self.componentes).map(|p| self.tons.tom(p, desloca)));
        let Some(chave) = &self.chave else { return };
        let inicio = saida.len() - amostras.len() / self.componentes;
        for (ponto, tom) in amostras.chunks_exact(self.componentes).zip(&mut saida[inicio..]) {
            if ponto.iter().zip(chave).all(|(v, (de, ate))| (*de..=*ate).contains(&f64::from(*v))) {
                *tom = 255;
            }
        }
    }
}

/// A imagem em cinza sendo montada linha a linha.
struct Montagem {
    largura: usize,
    altura: usize,
    conversor: Conversor,
    linha: Vec<u16>,
    pontos: Vec<u8>,
}

impl Montagem {
    fn nova(largura: usize, altura: usize, conversor: Conversor) -> Result<Montagem, Motivo> {
        let mut pontos = Vec::new();
        pontos.try_reserve_exact(largura * altura).map_err(|_| Motivo::Grande)?;
        Ok(Montagem { largura, altura, linha: Vec::with_capacity(largura * conversor.componentes), conversor, pontos })
    }

    fn desempacotar(&mut self, dados: &[u8], bits: u8) {
        let quantas = self.largura * self.conversor.componentes;
        self.linha.clear();
        match bits {
            8 => self.linha.extend(dados.iter().map(|b| u16::from(*b))),
            16 => self.linha.extend(dados.as_chunks::<2>().0.iter().map(|p| u16::from_be_bytes(*p))),
            _ => {
                let mascara = (1u16 << bits) - 1;
                let partes = (0..8 / bits).rev();
                self.linha.extend(dados.iter().flat_map(|b| partes.clone().map(move |i| (u16::from(*b) >> (i * bits)) & mascara)).take(quantas));
            }
        }
        self.conversor.linha(&self.linha, if bits == 16 { 8 } else { 0 }, &mut self.pontos);
    }

    /// Linhas inteiras de 8 bits. A biblioteca entrega o JPEG de 4 cores como tinta; o PDF fala do valor guardado, que é o contrário.
    fn amostras(&mut self, dados: &[u8], inverter: bool) {
        for linha in dados.chunks_exact(self.largura * self.conversor.componentes) {
            self.linha.clear();
            self.linha.extend(linha.iter().map(|v| u16::from(if inverter { 255 - v } else { *v })));
            self.conversor.linha(&self.linha, 0, &mut self.pontos);
        }
    }

    fn pronta(self) -> Result<Cinza, Motivo> {
        let Montagem { largura, altura, pontos, .. } = self;
        if pontos.len() == largura * altura { Ok(Cinza { largura, altura, pontos }) } else { Err(Motivo::Danificada) }
    }
}
