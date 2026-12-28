//! O programa de ponta a ponta, com PDFs montados aqui. A figura é um "F" preto em papel branco: sair em negativo, espelhado
//! ou deslocado muda pontos, e o teste acusa. O par antes/depois de cada caso fica em CARGO_TARGET_TMPDIR, para conferencia.py
//! repetir a comparação com o pypdf e com o desenho da página.

use std::path::PathBuf;
use std::process::{Command, Output};
use std::sync::Arc;

use pdfcraft_cos::{Document, ImageBudget, NewEncryption, ObjRef, Object, SaveOptions, Stream, write_full};
use pdfcraft_filters::encode_flate;

const LARGURA: usize = 43;
const ALTURA: usize = 40;

fn preto(x: usize, y: usize) -> bool {
    x < 8 || (y < 8 && x < 32) || ((16..24).contains(&y) && x < 24)
}

/// Os bytes da imagem, com `escuro` nos pontos da figura e `claro` nos outros.
fn pontos(escuro: &[u8], claro: &[u8]) -> Vec<u8> {
    (0..ALTURA).flat_map(|y| (0..LARGURA).flat_map(move |x| if preto(x, y) { escuro.to_vec() } else { claro.to_vec() })).collect()
}

/// Amostras de menos de 8 bits, cada linha completada até o byte.
fn empacotar(bits: usize, escuro: u8, claro: u8) -> Vec<u8> {
    let mut saida = Vec::new();
    for y in 0..ALTURA {
        let inicio = saida.len();
        saida.resize(inicio + (LARGURA * bits).div_ceil(8), 0u8);
        for x in 0..LARGURA {
            let v = if preto(x, y) { escuro } else { claro };
            saida[inicio + x * bits / 8] |= v << (8 - bits - x * bits % 8);
        }
    }
    saida
}

fn fluxo(dicionario: &str, dados: &[u8]) -> Vec<u8> {
    let mut o = format!("<< {dicionario} /Length {} >>\nstream\n", dados.len()).into_bytes();
    o.extend_from_slice(dados);
    o.extend_from_slice(b"\nendstream");
    o
}

fn imagem(resto: &str, dados: &[u8]) -> Vec<u8> {
    fluxo(&format!("/Type /XObject /Subtype /Image /Width {LARGURA} /Height {ALTURA} {resto}"), dados)
}

/// Uma página de 430 por 400 com a imagem (objeto 5) ocupando tudo; `mais` são os objetos do 6 em diante.
fn pdf(imagem: Vec<u8>, mais: Vec<Vec<u8>>) -> Vec<u8> {
    let pagina = "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 430 400] /Resources << /XObject << /I 5 0 R >> >> /Contents 4 0 R >>";
    let mut objetos = vec![
        b"<< /Type /Catalog /Pages 2 0 R >>".to_vec(),
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>".to_vec(),
        pagina.as_bytes().to_vec(),
        fluxo("", b"q 430 0 0 400 0 0 cm /I Do Q"),
        imagem,
    ];
    objetos.extend(mais);
    montar(&objetos)
}

fn montar(objetos: &[Vec<u8>]) -> Vec<u8> {
    let (mut b, mut tabela) = (b"%PDF-1.4\n".to_vec(), format!("xref\n0 {}\n0000000000 65535 f \n", objetos.len() + 1));
    for (i, o) in objetos.iter().enumerate() {
        tabela += &format!("{:010} 00000 n \n", b.len());
        b.extend_from_slice(format!("{} 0 obj\n", i + 1).as_bytes());
        b.extend_from_slice(o);
        b.extend_from_slice(b"\nendobj\n");
    }
    let inicio = b.len();
    b.extend_from_slice(tabela.as_bytes());
    b.extend_from_slice(format!("trailer\n<< /Size {} /Root 1 0 R >>\nstartxref\n{inicio}\n%%EOF\n", objetos.len() + 1).as_bytes());
    b
}

struct Caso {
    saida: PathBuf,
    resultado: Output,
}

fn rodar(nome: &str, antes: &[u8], opcoes: &[&str]) -> Caso {
    let pasta = PathBuf::from(env!("CARGO_TARGET_TMPDIR"));
    let (entrada, saida) = (pasta.join(format!("{nome}-antes.pdf")), pasta.join(format!("{nome}-depois.pdf")));
    std::fs::write(&entrada, antes).unwrap();
    let _ = std::fs::remove_file(&saida);
    let resultado = Command::new(env!("CARGO_BIN_EXE_autospdf-traco")).arg(&entrada).arg(&saida).args(opcoes).output().unwrap();
    Caso { saida, resultado }
}

impl Caso {
    fn json(&self) -> String {
        assert!(self.resultado.status.success(), "{}", String::from_utf8_lossy(&self.resultado.stderr));
        String::from_utf8(self.resultado.stdout.clone()).unwrap()
    }

    fn contem(&self, trecho: &str) {
        let j = self.json();
        assert!(j.contains(trecho), "faltou {trecho} em {j}");
    }

    fn falhou(&self, palavra: &str) {
        let erro = String::from_utf8(self.resultado.stderr.clone()).unwrap();
        assert_eq!(self.resultado.status.code(), Some(1), "{erro}");
        assert!(erro.starts_with(palavra) && erro.trim_end().lines().count() == 1, "{erro}");
        assert!(!self.saida.exists());
    }

    fn abrir(&self) -> Document {
        Document::open(Arc::new(std::fs::read(&self.saida).unwrap())).unwrap()
    }
}

fn imagens(doc: &Document) -> Vec<(ObjRef, Stream)> {
    doc.scan_objects()
        .filter_map(|(r, o)| match &*o {
            Object::Stream(s) if s.dict.name(b"Subtype") == Some(b"Image") => Some((r, s.clone())),
            _ => None,
        })
        .collect()
}

/// Decodifica com o hayro-ccitt, que não é a biblioteca que codificou, e confere ponto a ponto.
fn conferir_figura(doc: &Document, s: &Stream) {
    assert_eq!((s.dict.int(b"BitsPerComponent"), s.dict.name(b"ColorSpace")), (Some(1), Some(&b"DeviceGray"[..])));
    for chave in [&b"Decode"[..], b"Intent", b"Alternates"] {
        assert!(!s.dict.contains(chave));
    }
    let bits = ImageBudget::new(doc).decode(doc, s, 1 << 20).unwrap();
    let passo = LARGURA.div_ceil(8);
    for y in 0..ALTURA {
        let linha: String = (0..LARGURA).map(|x| if bits[y * passo + x / 8] & (0x80 >> (x % 8)) == 0 { '#' } else { '.' }).collect();
        let certo: String = (0..LARGURA).map(|x| if preto(x, y) { '#' } else { '.' }).collect();
        assert_eq!(linha, certo, "linha {y}");
    }
}

fn converte(nome: &str, img: Vec<u8>, mais: Vec<Vec<u8>>) {
    let caso = rodar(nome, &pdf(img, mais), &[]);
    caso.contem(r#""imagens": 1, "convertidas": 1, "ja_eram": 0"#);
    let doc = caso.abrir();
    let achadas = imagens(&doc);
    let (_, s) = achadas.iter().find(|(_, s)| !s.dict.contains(b"Mascara")).unwrap();
    conferir_figura(&doc, s);
}

#[test]
fn cores_e_profundidades() {
    converte("rgb", imagem("/ColorSpace /DeviceRGB /BitsPerComponent 8", &pontos(&[10, 20, 60], &[235, 225, 200])), vec![]);
    converte("cinza", imagem("/ColorSpace /DeviceGray /BitsPerComponent 8 /Intent /Perceptual", &pontos(&[40], &[210])), vec![]);
    converte("cmyk", imagem("/ColorSpace /DeviceCMYK /BitsPerComponent 8", &pontos(&[20, 20, 20, 240], &[5, 5, 20, 0])), vec![]);
    converte("rgb16", imagem("/ColorSpace /DeviceRGB /BitsPerComponent 16", &pontos(&[10, 200, 20, 0, 9, 9], &[240, 0, 241, 7, 230, 1])), vec![]);
    converte("cinza2", imagem("/ColorSpace /DeviceGray /BitsPerComponent 2", &empacotar(2, 0, 3)), vec![]);
    converte("cinza4", imagem("/ColorSpace [/CalGray << /WhitePoint [0.95 1 1.09] >>] /BitsPerComponent 4", &empacotar(4, 2, 14)), vec![]);
    converte(
        "lab",
        imagem("/ColorSpace [/Lab << /WhitePoint [0.95 1 1.09] >>] /BitsPerComponent 8", &pontos(&[25, 128, 90], &[240, 120, 140])),
        vec![],
    );
    let icc = |n: u8| vec![fluxo(&format!("/N {n}"), b"perfil")];
    converte("icc3", imagem("/ColorSpace [/ICCBased 6 0 R] /BitsPerComponent 8", &pontos(&[160, 10, 20], &[250, 250, 250])), icc(3));
    converte("icc4", imagem("/ColorSpace [/ICCBased 6 0 R] /BitsPerComponent 8", &pontos(&[255, 200, 0, 90], &[0, 0, 0, 0])), icc(4));
}

#[test]
fn paletas_e_tintas_especiais() {
    let indexada = "/ColorSpace [/Indexed /DeviceRGB 2 <FFFFFF F0E0C0 102060>]";
    converte("indexada8", imagem(&format!("{indexada} /BitsPerComponent 8"), &pontos(&[2], &[1])), vec![]);
    converte("indexada4", imagem(&format!("{indexada} /BitsPerComponent 4"), &empacotar(4, 2, 0)), vec![]);
    let tinta = |nome: &str, funcao: &str| format!("/ColorSpace [/Separation /{nome} /DeviceCMYK {funcao}] /BitsPerComponent 8");
    let azul = "<< /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [1 0.8 0 0.2] /N 1 >>";
    converte("tinta-preta", imagem(&tinta("Black", azul), &pontos(&[250], &[3])), vec![]);
    converte("tinta-azul", imagem(&tinta("Pantone", azul), &pontos(&[255], &[0])), vec![]);
    let amostras = fluxo("/FunctionType 0 /Domain [0 1] /Range [0 1 0 1 0 1 0 1] /Size [2] /BitsPerSample 8", &[0, 0, 0, 0, 255, 200, 0, 60]);
    converte("tinta-amostras", imagem(&tinta("Pantone", "6 0 R"), &pontos(&[255], &[0])), vec![amostras]);
    // A função em PostScript não é calculada: a imagem fica, e a conta diz por quê.
    let caso = rodar("tinta-postscript", &pdf(imagem(&tinta("Pantone", "6 0 R"), &pontos(&[255], &[0])), vec![fluxo("/FunctionType 4", b"{}")]), &[]);
    caso.contem(r#""formato": 1"#);
}

#[test]
fn decode_invertido_nao_sai_em_negativo() {
    converte("decode-cinza", imagem("/ColorSpace /DeviceGray /BitsPerComponent 8 /Decode [1 0]", &pontos(&[230], &[20])), vec![]);
    converte("decode-rgb", imagem("/ColorSpace /DeviceRGB /BitsPerComponent 8 /Decode [1 0 1 0 1 0]", &pontos(&[230, 240, 250], &[9, 9, 9])), vec![]);
    let resto = "/ColorSpace /DeviceCMYK /BitsPerComponent 8 /Decode [1 0 1 0 1 0 1 0]";
    converte("decode-cmyk", imagem(resto, &pontos(&[255, 255, 255, 5], &[250, 250, 250, 255])), vec![]);
    let resto = "/ColorSpace [/Indexed /DeviceGray 15 <00112233445566778899AABBCCDDEEFF>] /BitsPerComponent 4 /Decode [15 0]";
    converte("decode-indexada", imagem(resto, &empacotar(4, 15, 0)), vec![]);
}

#[test]
fn jpeg_e_jpeg_2000() {
    let jpeg = |n: usize, escuro: &[u8], claro: &[u8]| {
        craft_jpeg::encode_baseline(&pontos(escuro, claro), LARGURA, ALTURA, n, 95, craft_jpeg::ChromaSubsampling::S444, &[]).unwrap()
    };
    let cinza = jpeg(1, &[30], &[220]);
    converte("jpeg-cinza", imagem("/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /DCTDecode", &cinza), vec![]);
    let cor = jpeg(3, &[20, 40, 130], &[240, 230, 205]);
    converte("jpeg-rgb", imagem("/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter [/DCTDecode]", &cor), vec![]);
    let embrulhado = encode_flate(&cor);
    converte("jpeg-em-flate", imagem("/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter [/FlateDecode /DCTDecode]", &embrulhado), vec![]);
    let progressivo = include_bytes!("dados/figura-progressiva.jpg");
    converte("jpeg-progressivo", imagem("/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode", progressivo), vec![]);
    // O JPEG de 4 cores da Adobe guarda a tinta ao contrário, e o PDF desfaz isso com /Decode.
    let adobe = include_bytes!("dados/figura-cmyk.jpg");
    let resto = "/ColorSpace /DeviceCMYK /BitsPerComponent 8 /Filter /DCTDecode /Decode [1 0 1 0 1 0 1 0]";
    converte("jpeg-cmyk", imagem(resto, adobe), vec![]);
    converte("jpeg2000", imagem("/Filter /JPXDecode", include_bytes!("dados/figura.jp2")), vec![]);
}

/// Trama fina: há varreduras em que mais de 16 zeros separam dois valores do mesmo bloco, e a craft-jpeg se perdia nelas.
#[test]
fn jpeg_progressivo_com_detalhe_fino() {
    let direto = "/BitsPerComponent 8 /Filter /DCTDecode";
    converte("fina-cinza", imagem(&format!("/ColorSpace /DeviceGray {direto}"), include_bytes!("dados/fina-cinza.jpg")), vec![]);
    let rgb = format!("/ColorSpace /DeviceRGB {direto}");
    converte("fina-cor", imagem(&rgb, include_bytes!("dados/fina-cor.jpg")), vec![]);
    converte("fina-rgb", imagem(&rgb, include_bytes!("dados/fina-rgb.jpg")), vec![]);
    let quatro = format!("/ColorSpace /DeviceCMYK {direto} /Decode [1 0 1 0 1 0 1 0]");
    converte("fina-cmyk", imagem(&quatro, include_bytes!("dados/fina-cmyk.jpg")), vec![]);
    converte("fina-ycck", imagem(&quatro, include_bytes!("dados/fina-ycck.jpg")), vec![]);
}

#[test]
fn mascaras() {
    let resto = "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Interpolate true /SMask 6 0 R";
    let suave = imagem("/ColorSpace /DeviceGray /BitsPerComponent 8 /Mascara true", &pontos(&[255], &[128]));
    let caso = rodar("smask", &pdf(imagem(resto, &pontos(&[0, 0, 0], &[255, 255, 255])), vec![suave]), &[]);
    caso.contem(r#""imagens": 1, "convertidas": 1"#);
    let doc = caso.abrir();
    let achadas = imagens(&doc);
    let (_, figura) = achadas.iter().find(|(_, s)| s.dict.contains(b"SMask")).unwrap();
    let (mascara, intacta) = achadas.iter().find(|(_, s)| s.dict.contains(b"Mascara")).unwrap();
    conferir_figura(&doc, figura);
    assert_eq!((figura.dict.reference(b"SMask"), figura.dict.get(b"Interpolate")), (Some(*mascara), Some(&Object::Bool(true))));
    assert_eq!(intacta.decoded().unwrap(), pontos(&[255], &[128]));

    // Por cor: os pontos mascarados (um cinza escuro, que viraria preto) saem brancos, e a chave some.
    let resto = "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Mask [60 70 60 70 60 70]";
    let caso = rodar("mask-por-cor", &pdf(imagem(resto, &pontos(&[5, 5, 5], &[64, 65, 66])), vec![]), &[]);
    let doc = caso.abrir();
    let achadas = imagens(&doc);
    conferir_figura(&doc, &achadas[0].1);
    assert!(!achadas[0].1.dict.contains(b"Mask"));

    let caso = rodar(
        "matte",
        &pdf(
            imagem("/ColorSpace /DeviceGray /BitsPerComponent 8 /SMask 6 0 R", &pontos(&[0], &[255])),
            vec![imagem("/ColorSpace /DeviceGray /BitsPerComponent 8 /Matte [1]", &pontos(&[255], &[0]))],
        ),
        &[],
    );
    caso.contem(r#""formato": 1"#);
}

#[test]
fn o_que_ja_e_de_um_bit_fica_e_nada_e_gravado() {
    for (nome, resto) in [
        ("um-bit", "/ColorSpace /DeviceGray /BitsPerComponent 1"),
        ("um-bit-indexado", "/ColorSpace [/Indexed /DeviceRGB 1 <FF0000 0000FF>] /BitsPerComponent 1"),
        ("estencil", "/ImageMask true /BitsPerComponent 1"),
    ] {
        let caso = rodar(nome, &pdf(imagem(resto, &empacotar(1, 0, 1)), vec![]), &[]);
        caso.contem(r#""imagens": 1, "convertidas": 0, "ja_eram": 1"#);
        assert!(!caso.saida.exists());
    }
}

#[test]
fn imagem_repetida_e_dentro_de_formulario_conta_uma_vez() {
    let img = imagem("/ColorSpace /DeviceGray /BitsPerComponent 8 /StructParent 3", &pontos(&[0], &[255]));
    let pagina = |x: &str| format!("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 430 400] /Resources << /XObject << /I {x} >> >> /Contents 4 0 R >>");
    let formulario = fluxo("/Type /XObject /Subtype /Form /BBox [0 0 1 1] /Resources << /XObject << /Dentro 5 0 R >> >>", b"/Dentro Do");
    let objetos = [
        b"<< /Type /Catalog /Pages 2 0 R /Lang (pt-BR) >>".to_vec(),
        b"<< /Type /Pages /Kids [3 0 R 6 0 R 7 0 R] /Count 3 >>".to_vec(),
        pagina("5 0 R").into_bytes(),
        fluxo("", b"q 430 0 0 400 0 0 cm /I Do Q BT 3 Tr ET"),
        img,
        pagina("5 0 R").into_bytes(),
        pagina("8 0 R").into_bytes(),
        formulario,
    ];
    let caso = rodar("repetida", &montar(&objetos), &[]);
    caso.contem(r#""imagens": 1, "convertidas": 1"#);
    let doc = caso.abrir();
    let achadas = imagens(&doc);
    assert_eq!((achadas.len(), achadas[0].1.dict.int(b"StructParent")), (1, Some(3)));
    conferir_figura(&doc, &achadas[0].1);
    // O resto do documento sai igual.
    let catalogo = doc.dict(&Object::Ref(doc.root().unwrap())).unwrap();
    assert_eq!(catalogo.get(b"Lang").and_then(Object::as_string).map(|s| s.bytes.clone()), Some(b"pt-BR".to_vec()));
    let textos = doc.scan_objects().filter(|(_, o)| matches!(&**o, Object::Stream(s) if s.raw.ends_with(b"BT 3 Tr ET"))).count();
    assert_eq!(textos, 1);
}

#[test]
fn imagem_estragada_ou_mentirosa_fica_como_esta() {
    let inteiros = pontos(&[0, 0, 0], &[255, 255, 255]);
    let rgb = "/ColorSpace /DeviceRGB /BitsPerComponent 8";
    let mut comprimidos = encode_flate(&inteiros);
    comprimidos.truncate(comprimidos.len() / 2);
    let jpeg = include_bytes!("dados/figura-progressiva.jpg");
    let gigante = |l: u64, a: u64| fluxo(&format!("/Type /XObject /Subtype /Image /Width {l} /Height {a} {rgb}"), &inteiros);
    // 12.288 por 9.216 em três cores, progressivo: aberto, passaria de 1 GB.
    let quadro = b"\xFF\xD8\xFF\xC2\x00\x11\x08\x24\x00\x30\x00\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00";
    let progressivo = fluxo(&format!("/Type /XObject /Subtype /Image /Width 12288 /Height 9216 {rgb} /Filter /DCTDecode"), quadro);
    for (nome, img, conta) in [
        ("truncada", imagem(rgb, &inteiros[..inteiros.len() / 2]), "danificada"),
        ("flate-truncado", imagem(&format!("{rgb} /Filter /FlateDecode"), &comprimidos), "danificada"),
        ("jpeg-truncado", imagem(&format!("{rgb} /Filter /DCTDecode"), &jpeg[..jpeg.len() / 3]), "danificada"),
        ("jpeg-lixo", imagem(&format!("{rgb} /Filter /DCTDecode"), b"\xFF\xD8\xFF\xDB\x00"), "danificada"),
        ("larga-demais", gigante(1 << 40, 40), "danificada"),
        ("mentirosa", gigante(100_000, 1_900), "danificada"),
        ("negativa", imagem("/Width -5", &inteiros), "danificada"),
        ("grande", gigante(20_000, 10_001), "grande"),
        ("progressivo-grande", progressivo, "grande"),
        ("progressivo-mentiroso", imagem(&format!("{rgb} /Filter /DCTDecode"), quadro), "danificada"),
        ("filtro-estranho", imagem(&format!("{rgb} /Filter /Inventado"), &inteiros), "formato"),
        ("padrao", imagem("/ColorSpace /Pattern /BitsPerComponent 8", &inteiros), "formato"),
    ] {
        let caso = rodar(nome, &pdf(img, vec![]), &[]);
        caso.contem(&format!(r#""{conta}": 1"#));
        assert!(!caso.saida.exists(), "{nome}");
    }
}

#[test]
fn arquivos_recusados() {
    rodar("nao-pdf", b"isto nao e um pdf", &[]).falhou("ilegivel");
    rodar("vazio", b"", &[]).falhou("ilegivel");
    rodar("sem-paginas", &montar(&[b"<< /Type /Catalog >>".to_vec()]), &[]).falhou("ilegivel");
    let aninhado = [b"%PDF-1.4\n1 0 obj\n".to_vec(), vec![b'['; 200_000]].concat();
    rodar("aninhado", &aninhado, &[]).falhou("ilegivel");
    let claro = pdf(imagem("/ColorSpace /DeviceGray /BitsPerComponent 8", &pontos(&[0], &[255])), vec![]);
    for (nome, senha) in [("cifrado", "segredo"), ("so-restricao", "")] {
        let mut doc = Document::open(Arc::new(claro.clone())).unwrap();
        doc.set_encryption(&NewEncryption {
            algorithm: pdfcraft_cos::Algorithm::Aes256,
            user_password: senha,
            owner_password: "dono",
            permissions: -4,
            encrypt_metadata: true,
            seed: [7; 32],
        })
        .unwrap();
        rodar(nome, &write_full(&doc, &SaveOptions::default()).unwrap(), &[]).falhou("cifrado");
    }
    rodar("limiar-invalido", &claro, &["--limiar", "101"]).falhou("uso");
    rodar("contorno-invalido", &claro, &["--contorno", "0"]).falhou("uso");
}

#[test]
fn limiar_maior_guarda_o_traco_mais_claro() {
    // Um traço fino em cada tom, do preto ao quase papel.
    let tons = [20u8, 90, 130, 160, 180, 195, 205];
    let img: Vec<u8> = (0..ALTURA).flat_map(|_| (0..LARGURA).map(|x| if x % 6 == 3 && x / 6 < 7 { tons[x / 6] } else { 220 })).collect();
    let mut antes = 0;
    for limiar in ["0", "20", "50", "80", "100"] {
        let caso = rodar("tons", &pdf(imagem("/ColorSpace /DeviceGray /BitsPerComponent 8", &img), vec![]), &["--limiar", limiar]);
        let doc = caso.abrir();
        let bits = ImageBudget::new(&doc).decode(&doc, &imagens(&doc)[0].1, 1 << 20).unwrap();
        let pretas = (0..7).filter(|i| bits[(6 * i + 3) / 8] & (0x80 >> ((6 * i + 3) % 8)) == 0).count();
        assert!(pretas >= antes && pretas >= 1, "{limiar}: {pretas} depois de {antes}");
        antes = pretas;
    }
    assert!(antes >= 5, "no máximo, só {antes} traços");
}

#[test]
fn folha_em_branco_com_grao_continua_branca_e_letra_cinza_sai_cheia() {
    const LADO: usize = 600;
    let mut semente = 7u32;
    let mut grao = |tom: i32| {
        semente = semente.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        (tom + (semente >> 16) as i32 % 9 + (semente >> 20) as i32 % 9 - 8) as u8
    };
    // Papel cinza, com uma barra de letra de título em cinza médio.
    let barra = |x: usize, y: usize| (100..124).contains(&x) && (100..400).contains(&y);
    let vazia: Vec<u8> = (0..LADO * LADO).map(|_| grao(205)).collect();
    let titulo: Vec<u8> = (0..LADO * LADO).map(|i| if barra(i % LADO, i / LADO) { grao(115) } else { grao(205) }).collect();
    let resto = format!("/Type /XObject /Subtype /Image /Width {LADO} /Height {LADO} /ColorSpace /DeviceGray /BitsPerComponent 8");
    for contorno in ["1", "2", "3"] {
        for (nome, img, com_barra) in [("grao", &vazia, false), ("titulo", &titulo, true)] {
            let caso = rodar(nome, &pdf(fluxo(&resto, img), vec![]), &["--contorno", contorno]);
            let doc = caso.abrir();
            let bits = ImageBudget::new(&doc).decode(&doc, &imagens(&doc)[0].1, 1 << 20).unwrap();
            let preto = |x: usize, y: usize| bits[y * LADO / 8 + x / 8] & (0x80 >> (x % 8)) == 0;
            let errados = (0..LADO * LADO).filter(|i| preto(i % LADO, i / LADO) != (com_barra && barra(i % LADO, i / LADO))).count();
            assert!(errados <= 20, "{nome}, contorno {contorno}: {errados} pontos trocados");
        }
    }
}

#[test]
fn imagem_mais_larga_que_o_g4_aceita_vai_em_flate() {
    // O codificador G4 para em 32.767 colunas.
    const COLUNAS: usize = 40_000;
    let escura = |x: usize| (10_000..10_020).contains(&x);
    let img: Vec<u8> = (0..COLUNAS * 20).map(|i| if escura(i % COLUNAS) { 30 } else { 230 }).collect();
    let resto = format!("/Type /XObject /Subtype /Image /Width {COLUNAS} /Height 20 /ColorSpace /DeviceGray /BitsPerComponent 8");
    let caso = rodar("larga", &pdf(fluxo(&resto, &img), vec![]), &[]);
    let doc = caso.abrir();
    let (_, s) = &imagens(&doc)[0];
    assert_eq!(s.dict.name(b"Filter"), Some(&b"FlateDecode"[..]));
    let bits = s.decoded().unwrap();
    assert!((0..COLUNAS).all(|x| (bits[x / 8] & (0x80 >> (x % 8)) == 0) == escura(x)));
}
