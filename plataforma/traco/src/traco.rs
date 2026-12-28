//! De tons de cinza a preto e branco puro, sem perder traço fino nem encher o papel de manchas.
//!
//! 1. O histograma dá o tom do papel (pico claro) e o da tinta (o mais escuro que existe em quantidade).
//! 2. Uma grade grossa dá o tom do fundo em cada lugar: papel amarelado, sombra da lombada, faixa cinza de tabela.
//! 3. O contorno compara o ponto com a média da vizinhança: o mais claro que ela clareia (o miolo do "e" abre), o mais
//!    escuro se afasta do fundo (o traço fino firma).
//! 4. Vira preto o ponto que se afasta do fundo mais do que o limiar pede; o que passou por pouco e está sozinho não vira.

use crate::leitura::Cinza;

#[derive(Clone, Copy, Debug)]
pub struct Ajuste {
    /// 0 a 100: quanto maior, mais traço claro fica.
    pub limiar: u8,
    /// 1 a 3.
    pub contorno: u8,
}

/// Diferença entre o mais claro e o mais escuro abaixo da qual a imagem é de um tom só.
const TOM_UNICO: u8 = 24;
/// Imagem de um tom só: daqui para cima é papel.
const TOM_DE_PAPEL: u8 = 110;
/// A tinta fica pelo menos tão longe do papel: numa folha em branco, o ruído não pode virar texto.
const DISTANCIA_MINIMA: u8 = 80;

/// 1 bit por ponto, cada linha começando em byte novo; 1 é branco, como o PDF pede para DeviceGray.
pub fn cortar(img: &Cinza, ajuste: Ajuste) -> Vec<u8> {
    let passo = img.largura.div_ceil(8);
    let tons = match Tons::medir(&img.pontos) {
        Medida::Unico(tom) => return vec![if tom >= TOM_DE_PAPEL { 0xFF } else { 0 }; passo * img.altura],
        Medida::Contraste(t) => t,
    };
    let regra = Regra::nova(ajuste, resolucao(img));
    let grade = Grade::nova(img, &tons, &regra);
    let mut vizinhanca = Vizinhanca::nova(img, regra.raio);
    let mut fundo = vec![0f32; img.largura];
    let mut media = vec![0f32; img.largura];
    let mut saida = vec![0u8; passo * img.altura];
    // Três linhas à mão, com uma margem branca de cada lado: o ponto só é decidido depois de vistos os oito vizinhos.
    let mut linhas = [(); 3].map(|()| vec![BRANCO; img.largura + 2]);
    for y in 0..=img.altura {
        linhas.rotate_left(1);
        if y < img.altura {
            grade.linha(y, &mut fundo);
            vizinhanca.linha(y, &mut media);
            let pontos = &img.pontos[y * img.largura..][..img.largura];
            for (((p, f), m), c) in pontos.iter().zip(&fundo).zip(&media).zip(&mut linhas[2][1..]) {
                *c = regra.classe(f32::from(*p), *f, *m, tons.tinta, grade.ruido);
            }
        } else {
            linhas[2].fill(BRANCO);
        }
        if y > 0 {
            gravar_linha(&linhas, &mut saida[(y - 1) * passo..][..passo]);
        }
    }
    saida
}

const BRANCO: u8 = 0;
/// Preto por pouco: sozinho no papel, é grão, e não traço.
const FRACO: u8 = 1;
const PRETO: u8 = 2;

fn gravar_linha(linhas: &[Vec<u8>; 3], bits: &mut [u8]) {
    let [cima, meio, baixo] = linhas;
    for x in 0..meio.len() - 2 {
        let so = || cima[x..x + 3].iter().chain(&baixo[x..x + 3]).chain([&meio[x], &meio[x + 2]]).all(|c| *c == BRANCO);
        if meio[x + 1] == BRANCO || (meio[x + 1] == FRACO && so()) {
            bits[x / 8] |= 0x80 >> (x % 8);
        }
    }
}

/// Pontos por polegada, supondo que o lado maior seja o de uma A4. Só regula o tamanho das janelas, que têm folga de sobra.
fn resolucao(img: &Cinza) -> f32 {
    (img.largura.max(img.altura) as f32 / 11.7).clamp(72.0, 1200.0)
}

enum Medida {
    Unico(u8),
    Contraste(Tons),
}

struct Tons {
    papel: f32,
    tinta: f32,
}

impl Tons {
    fn medir(pontos: &[u8]) -> Medida {
        let mut h = [0u64; 256];
        pontos.iter().for_each(|p| h[usize::from(*p)] += 1);
        let total = pontos.len() as u64;
        // Um número de página sozinho na folha é uma parte em 15 mil; um grão de poeira, bem menos.
        let escuro = extremo(h.iter().enumerate(), (total / 50_000).max(1));
        let claro = extremo(h.iter().enumerate().rev(), (total / 1_000).max(1));
        if claro.saturating_sub(escuro) < TOM_UNICO {
            return Medida::Unico(extremo(h.iter().enumerate(), total / 2 + 1));
        }
        let meio = usize::midpoint(usize::from(claro), usize::from(escuro));
        let volume = |t: usize| h[t.saturating_sub(2)..=(t + 2).min(255)].iter().sum::<u64>();
        let papel = (meio..=usize::from(claro)).max_by_key(|t| volume(*t)).unwrap_or(255) as u8;
        Medida::Contraste(Tons { papel: f32::from(papel), tinta: f32::from(escuro.min(papel.saturating_sub(DISTANCIA_MINIMA))) })
    }
}

/// O primeiro tom, na ordem dada, em que já se juntaram `quantos` pontos.
fn extremo<'a>(tons: impl Iterator<Item = (usize, &'a u64)>, quantos: u64) -> u8 {
    let mut soma = 0;
    for (tom, n) in tons {
        soma += n;
        if soma >= quantos {
            return tom as u8;
        }
    }
    0
}

/// Parte da distância entre papel e tinta que separa um texto do fundo escuro em que ele está.
const PESO_DO_TEXTO: f32 = 0.2;

struct Regra {
    /// Parte da distância entre fundo e tinta que o ponto precisa vencer para virar preto.
    exigido: f32,
    /// Quanto o ponto se afasta da referência, que é a média da vizinhança ou o fundo.
    reforco: f32,
    /// Meia janela da vizinhança.
    raio: usize,
    /// Área larga mais escura que esta parte do caminho entre tinta e papel é tinta (tarja, logotipo), e não fundo.
    fundo_minimo: f32,
    bloco: usize,
}

impl Regra {
    fn nova(ajuste: Ajuste, dpi: f32) -> Regra {
        let nivel = usize::from(ajuste.contorno.clamp(1, 3)) - 1;
        Regra {
            // Um quarto da distância em 50: o cinza médio fica e a sombra do papel some. A curva é suave porque nos dois
            // extremos da tela (20 e 80) não pode sumir o texto cinza nem aparecer o chuvisco do JPEG em volta das letras.
            exigido: 0.29 * (-0.02 * (f32::from(ajuste.limiar.min(100)) - 50.0)).exp(),
            reforco: [0.7, 1.0, 1.4][nivel],
            raio: ((dpi / [50.0, 30.0, 20.0][nivel]) as usize).max(2),
            fundo_minimo: [0.5, 0.4, 0.3][nivel],
            bloco: ((dpi / 30.0) as usize).max(4),
        }
    }

    fn classe(&self, ponto: f32, fundo: f32, media: f32, tinta: f32, ruido: f32) -> u8 {
        // Para clarear, a referência é a média: o miolo do "e" abre. Para escurecer, é o fundo, porque com a média o miolo de
        // uma letra grande e clara não ganharia o reforço que a borda ganha, e ela sairia oca. A passagem é gradual: dentro
        // da letra o ponto fica em volta da média, e uma troca seca encheria a letra de furos.
        let clarear = ((ponto - media) / ruido).clamp(0.0, 1.0);
        let referencia = fundo + clarear * (media - fundo);
        let reforcado = ponto + self.reforco * (ponto - referencia);
        let preto = fundo - reforcado > (self.exigido * (fundo - tinta)).max(ruido * (1.0 + self.reforco));
        match preto {
            false => BRANCO,
            true if fundo - ponto < 2.0 * ruido => FRACO,
            true => PRETO,
        }
    }
}

/// O tom do fundo em cada bloco de cerca de 1 mm, lido por interpolação.
struct Grade {
    bloco: usize,
    colunas: usize,
    linhas: usize,
    tons: Vec<f32>,
    /// Diferença do fundo que ainda é grão do papel.
    ruido: f32,
}

impl Grade {
    fn nova(img: &Cinza, tons: &Tons, regra: &Regra) -> Grade {
        let bloco = regra.bloco;
        let (colunas, linhas) = (img.largura.div_ceil(bloco), img.altura.div_ceil(bloco));
        let mut claros = Vec::with_capacity(colunas * linhas);
        let mut escuros = Vec::with_capacity(colunas * linhas);
        let mut graos = Vec::with_capacity(colunas * linhas);
        for faixa in img.pontos.chunks(img.largura * bloco) {
            for c in 0..colunas {
                let (escuro, media, claro) = medias(faixa, img.largura, c * bloco, bloco);
                claros.push(claro);
                escuros.push(escuro);
                graos.push(claro - media);
            }
        }
        // Um quarto, e não a metade: em página cheia, a maioria dos blocos tem letra, e a letra passaria por grão do papel.
        let quarto = graos.len() / 4;
        let (_, grao, _) = graos.select_nth_unstable_by(quarto, f32::total_cmp);
        let grao = *grao;
        let ruido = (grao * 7.0).clamp(8.0, 40.0);
        // Fechamento: o que é mais estreito que uns 5 mm (texto, traço, letra de título) some do fundo; o que é mais largo fica.
        espalhar(&mut claros, colunas, linhas, f32::max);
        espalhar(&mut claros, colunas, linhas, f32::min);
        espalhar(&mut escuros, colunas, linhas, f32::min);
        let distancia = tons.papel - tons.tinta;
        let piso = tons.tinta + regra.fundo_minimo * distancia;
        for (fundo, escuro) in claros.iter_mut().zip(&escuros) {
            // Área larga e escura é tinta, a não ser que tenha algo bem mais escuro perto: aí é fundo de texto, e enchê-la
            // de preto apagaria o texto. O tom do fundo é a média dos pontos claros, que fica um grão acima do papel.
            let tem_texto = *fundo - escuro > PESO_DO_TEXTO * distancia;
            *fundo = if *fundo < piso && !tem_texto { tons.papel } else { *fundo - grao };
        }
        Grade { bloco, colunas, linhas, tons: claros, ruido }
    }

    fn linha(&self, y: usize, saida: &mut [f32]) {
        let (l0, l1, fl) = entre(y, self.bloco, self.linhas);
        let (cima, baixo) = (&self.tons[l0 * self.colunas..][..self.colunas], &self.tons[l1 * self.colunas..][..self.colunas]);
        for (x, s) in saida.iter_mut().enumerate() {
            let (c0, c1, fc) = entre(x, self.bloco, self.colunas);
            let coluna = |c: usize| cima[c] + fl * (baixo[c] - cima[c]);
            let esquerda = coluna(c0);
            *s = esquerda + fc * (coluna(c1) - esquerda);
        }
    }
}

/// Os dois blocos cujos centros cercam o ponto, e a posição dele entre os dois.
fn entre(ponto: usize, bloco: usize, quantos: usize) -> (usize, usize, f32) {
    let posicao = ((ponto as f32 + 0.5) / bloco as f32 - 0.5).max(0.0);
    let antes = (posicao as usize).min(quantos - 1);
    (antes, (antes + 1).min(quantos - 1), posicao - antes as f32)
}

/// A média do bloco, entre a média dos pontos abaixo dela (o texto) e a dos pontos acima (o fundo).
fn medias(faixa: &[u8], largura: usize, inicio: usize, bloco: usize) -> (f32, f32, f32) {
    let fim = (inicio + bloco).min(largura);
    let pontos = || faixa.chunks_exact(largura).flat_map(|l| &l[inicio..fim]).map(|p| u32::from(*p));
    let (soma, n) = pontos().fold((0u32, 0u32), |(s, n), p| (s + p, n + 1));
    let corte = soma.div_ceil(n.max(1));
    let (soma_clara, claros) = pontos().filter(|p| *p >= corte).fold((0u32, 0u32), |(s, n), p| (s + p, n + 1));
    let media = soma as f32 / n.max(1) as f32;
    let divisao = |s: u32, n: u32| if n == 0 { media } else { s as f32 / n as f32 };
    (divisao(soma - soma_clara, n - claros), media, divisao(soma_clara, claros))
}

/// O maior (ou menor) valor numa janela de 7 por 7 blocos.
fn espalhar(tons: &mut [f32], colunas: usize, linhas: usize, escolher: fn(f32, f32) -> f32) {
    const RAIO: usize = 3;
    let mut copia = tons.to_vec();
    for (origem, destino) in tons.chunks_exact(colunas).zip(copia.chunks_exact_mut(colunas)) {
        for (c, d) in destino.iter_mut().enumerate() {
            *d = origem[c.saturating_sub(RAIO)..(c + RAIO + 1).min(colunas)].iter().copied().fold(origem[c], escolher);
        }
    }
    for l in 0..linhas {
        let destino = &mut tons[l * colunas..][..colunas];
        destino.copy_from_slice(&copia[l * colunas..][..colunas]);
        for outra in l.saturating_sub(RAIO)..(l + RAIO + 1).min(linhas) {
            destino.iter_mut().zip(&copia[outra * colunas..][..colunas]).for_each(|(d, o)| *d = escolher(*d, *o));
        }
    }
}

/// A média num quadrado em volta de cada ponto, com somas que andam: o custo não depende do tamanho da janela.
struct Vizinhanca<'a> {
    img: &'a Cinza,
    raio: usize,
    colunas: Vec<u32>,
}

impl<'a> Vizinhanca<'a> {
    fn nova(img: &'a Cinza, raio: usize) -> Self {
        let mut v = Vizinhanca { img, raio, colunas: vec![0; img.largura] };
        (0..raio.min(img.altura)).for_each(|y| v.juntar(y, u32::wrapping_add));
        v
    }

    fn juntar(&mut self, y: usize, conta: fn(u32, u32) -> u32) {
        let linha = &self.img.pontos[y * self.img.largura..][..self.img.largura];
        self.colunas.iter_mut().zip(linha).for_each(|(c, p)| *c = conta(*c, u32::from(*p)));
    }

    /// As linhas são pedidas em ordem, da primeira à última.
    fn linha(&mut self, y: usize, media: &mut [f32]) {
        if y + self.raio < self.img.altura {
            self.juntar(y + self.raio, u32::wrapping_add);
        }
        if y > self.raio {
            self.juntar(y - self.raio - 1, u32::wrapping_sub);
        }
        let altura = (y + self.raio + 1).min(self.img.altura) - y.saturating_sub(self.raio);
        let largura = self.img.largura;
        let mut soma: u64 = self.colunas.iter().take(self.raio).map(|c| u64::from(*c)).sum();
        for (x, m) in media.iter_mut().enumerate() {
            if x + self.raio < largura {
                soma += u64::from(self.colunas[x + self.raio]);
            }
            if x > self.raio {
                soma -= u64::from(self.colunas[x - self.raio - 1]);
            }
            let colunas = (x + self.raio + 1).min(largura) - x.saturating_sub(self.raio);
            *m = soma as f32 / (colunas * altura) as f32;
        }
    }
}
