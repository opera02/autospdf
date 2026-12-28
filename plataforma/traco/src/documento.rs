//! O PDF: achar as imagens, trocar cada uma e gravar o resto como estava.

use std::collections::HashSet;
use std::io::{BufWriter, Write};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::Path;
use std::sync::Arc;

use pdfcraft_cos::{CosError, Dict, Document, ImageBudget, ObjRef, Object, SaveOptions, Stream, reachable_objects, write_full_to};
use pdfcraft_filters::{MAX_G4_COLUMNS, encode_flate, encode_g4};

use crate::leitura::{self, Motivo};
use crate::traco::{Ajuste, cortar};

/// O mesmo teto da plataforma para um arquivo (MAX_ARQUIVO_MB em adaptadores/pdfcraft.py).
const BYTES_MAXIMOS: u64 = 2048 << 20;

/// A primeira palavra de cada mensagem é o que a plataforma reconhece.
#[derive(Debug)]
pub enum Erro {
    Cifrado,
    Ilegivel(String),
    Limite,
    Gravacao,
}

impl std::fmt::Display for Erro {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Erro::Cifrado => write!(f, "cifrado: o PDF tem senha ou restrição e precisa ser liberado antes"),
            Erro::Ilegivel(m) => write!(f, "ilegivel: {m}"),
            Erro::Limite => write!(f, "limite: o arquivo passa do tamanho aceito"),
            Erro::Gravacao => write!(f, "gravacao: não foi possível gravar a saída"),
        }
    }
}

impl From<CosError> for Erro {
    fn from(e: CosError) -> Self {
        match e {
            CosError::NeedsPassword | CosError::WrongPassword | CosError::Security(_) => Erro::Cifrado,
            CosError::ReadOnlyLimit => Erro::Limite,
            CosError::Io { .. } => Erro::Gravacao,
            _ => Erro::Ilegivel("o arquivo não é um PDF ou está danificado".into()),
        }
    }
}

#[derive(Debug, Default)]
pub struct Relatorio {
    pub imagens: usize,
    pub convertidas: usize,
    pub ja_eram: usize,
    pub formato: usize,
    pub grande: usize,
    pub danificada: usize,
    pub bytes_antes: u64,
    pub bytes_depois: u64,
}

impl Relatorio {
    pub fn json(&self) -> String {
        format!(
            r#"{{"imagens": {}, "convertidas": {}, "ja_eram": {}, "mantidas": {{"formato": {}, "grande": {}, "danificada": {}}}, "bytes_antes": {}, "bytes_depois": {}}}"#,
            self.imagens, self.convertidas, self.ja_eram, self.formato, self.grande, self.danificada, self.bytes_antes, self.bytes_depois
        )
    }

    fn manter(&mut self, motivo: Motivo) {
        *match motivo {
            Motivo::Formato => &mut self.formato,
            Motivo::Grande => &mut self.grande,
            Motivo::Danificada => &mut self.danificada,
        } += 1;
    }
}

pub fn converter(entrada: &Path, saida: &Path, ajuste: Ajuste) -> Result<Relatorio, Erro> {
    let ilegivel = |_: std::io::Error| Erro::Ilegivel("não foi possível abrir o arquivo".into());
    let tamanho = std::fs::metadata(entrada).map_err(ilegivel)?.len();
    if tamanho > BYTES_MAXIMOS {
        return Err(Erro::Limite);
    }
    let mut doc = Document::open(Arc::new(std::fs::read(entrada).map_err(ilegivel)?))?;
    // Um PDF só com restrições abre sem senha, mas regravar sem elas não é decisão deste programa.
    if doc.security().is_some() || doc.trailer().contains(b"Encrypt") {
        return Err(Erro::Cifrado);
    }
    if !doc.root().and_then(|r| doc.dict(&Object::Ref(r))).is_some_and(|c| c.contains(b"Pages")) {
        return Err(Erro::Ilegivel("o arquivo não tem páginas".into()));
    }
    let mut r = Relatorio { bytes_antes: tamanho, bytes_depois: tamanho, ..Default::default() };
    let mut orcamento = ImageBudget::new(&doc);
    for imagem in achar(&doc)? {
        r.imagens += 1;
        // Uma por vez, para a memória de uma sair antes de a próxima entrar. O arquivo é de terceiros: se uma
        // biblioteca entrar em pânico com uma imagem, só essa imagem fica como estava.
        match catch_unwind(AssertUnwindSafe(|| trocar(&doc, imagem, ajuste, &mut orcamento))) {
            Ok(Ok(Some(nova))) => {
                doc.set(imagem, nova);
                r.convertidas += 1;
            }
            Ok(Ok(None)) => r.ja_eram += 1,
            Ok(Err(motivo)) => r.manter(motivo),
            Err(_) => r.manter(Motivo::Danificada),
        }
    }
    if r.convertidas > 0 {
        r.bytes_depois = gravar(&doc, saida)?;
    }
    Ok(r)
}

/// As imagens que o documento usa, menos as que só servem de máscara de outra.
fn achar(doc: &Document) -> Result<Vec<ObjRef>, Erro> {
    let mut numeros: Vec<u32> = reachable_objects(doc)?.into_iter().collect();
    numeros.sort_unstable();
    let (mut imagens, mut mascaras, mut outros) = (Vec::new(), HashSet::new(), HashSet::new());
    for (r, objeto) in doc.scan_objects_subset(numeros) {
        let Ok(objeto) = objeto else { continue };
        if let Object::Stream(s) = &*objeto
            && s.dict.get(b"Subtype").is_some_and(|t| doc.resolve(t).as_name() == Some(b"Image"))
        {
            imagens.push(r);
        }
        referencias(&objeto, false, &mut |alvo, mascara| {
            if mascara {
                mascaras.insert(alvo.num)
            } else {
                outros.insert(alvo.num)
            };
        });
    }
    imagens.retain(|r| outros.contains(&r.num) || !mascaras.contains(&r.num));
    Ok(imagens)
}

/// Cada referência dentro do objeto, dizendo se ela está em /SMask ou /Mask. O leitor já limita o aninhamento.
fn referencias(o: &Object, mascara: bool, f: &mut impl FnMut(ObjRef, bool)) {
    let mut dicionario = |d: &Dict| d.iter().for_each(|(k, v)| referencias(v, matches!(k.as_slice(), b"SMask" | b"Mask"), f));
    match o {
        Object::Ref(r) => f(*r, mascara),
        Object::Array(a) => a.iter().for_each(|v| referencias(v, mascara, f)),
        Object::Dict(d) => dicionario(d),
        Object::Stream(s) => dicionario(&s.dict),
        _ => {}
    }
}

/// `None`: a imagem já é de 1 bit.
fn trocar(doc: &Document, imagem: ObjRef, ajuste: Ajuste, orcamento: &mut ImageBudget) -> Result<Option<Stream>, Motivo> {
    let objeto = doc.get(imagem);
    let Object::Stream(original) = &*objeto else { return Err(Motivo::Danificada) };
    if original.dict.get(b"ImageMask").is_some_and(|v| matches!(*doc.resolve(v), Object::Bool(true))) {
        return Ok(None);
    }
    let s = leitura::com_filtros_diretos(doc, original);
    if leitura::um_bit(doc, &s) {
        return Ok(None);
    }
    let cinza = leitura::ler(doc, &s, orcamento)?;
    let bits = cortar(&cinza, ajuste);
    let (largura, altura) = (cinza.largura as u32, cinza.altura as u32);
    drop(cinza);
    Ok(Some(gravar_imagem(doc, &original.dict, &bits, largura, altura)))
}

fn gravar_imagem(doc: &Document, antigo: &Dict, bits: &[u8], largura: u32, altura: u32) -> Stream {
    let mut d = antigo.clone();
    // /Alternates guarda outras versões da imagem em cores, e /Intent só vale para cor.
    for chave in [&b"Decode"[..], b"DecodeParms", b"DP", b"Filter", b"Length", b"DL", b"Intent", b"Alternates", b"SMaskInData"] {
        d.remove(chave);
    }
    // A máscara por cor fala dos valores antigos; os pontos dela já viraram branco.
    if d.get(b"Mask").is_some_and(|m| matches!(*doc.resolve(m), Object::Array(_))) {
        d.remove(b"Mask");
    }
    for (chave, valor) in [(&b"Width"[..], largura), (b"Height", altura), (b"BitsPerComponent", 1)] {
        d.set(chave.to_vec(), i64::from(valor));
    }
    d.set(b"ColorSpace".to_vec(), Object::name("DeviceGray"));
    let fax = if largura <= MAX_G4_COLUMNS { encode_g4(bits, largura, altura).ok() } else { None };
    let flate = encode_flate(bits);
    match fax {
        Some(fax) if fax.len() <= flate.len() => {
            let mut p = Dict::new();
            p.set(b"K".to_vec(), -1i64);
            p.set(b"Columns".to_vec(), i64::from(largura));
            p.set(b"Rows".to_vec(), i64::from(altura));
            // O codificador escreve o bit 0 como preto, que é o que DeviceGray diz.
            p.set(b"BlackIs1".to_vec(), false);
            d.set(b"Filter".to_vec(), Object::name("CCITTFaxDecode"));
            d.set(b"DecodeParms".to_vec(), p);
            Stream::from_raw(d, fax)
        }
        _ => {
            d.set(b"Filter".to_vec(), Object::name("FlateDecode"));
            Stream::from_raw(d, flate)
        }
    }
}

/// Grava ao lado e troca o nome no fim: uma falha no meio não deixa um PDF pela metade.
fn gravar(doc: &Document, saida: &Path) -> Result<u64, Erro> {
    let mut nome = saida.as_os_str().to_owned();
    nome.push(".parcial");
    let parcial = Path::new(&nome);
    // Referências cruzadas do mesmo tipo do original: um PDF/A-1 ou de versão antiga continua o que era.
    let opcoes = SaveOptions { object_streams: doc.revisions().last().is_some_and(|r| r.is_stream), ..Default::default() };
    let gravado = std::fs::File::create(parcial).map_err(|_| Erro::Gravacao).and_then(|arquivo| {
        let mut arquivo = BufWriter::new(arquivo);
        let bytes = write_full_to(doc, &opcoes, &mut arquivo)?;
        arquivo.flush().and_then(|()| std::fs::rename(parcial, saida)).map_err(|_| Erro::Gravacao)?;
        Ok(bytes)
    });
    if gravado.is_err() {
        let _ = std::fs::remove_file(parcial);
    }
    gravado
}
