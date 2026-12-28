# Sistema visual do AutosPDF

Regras da interface, para quem for mexer em [`plataforma/autospdf/web/`](../plataforma/autospdf/web/). A maioria é conferida por
[`test_interface_visual.py`](../plataforma/testes/test_interface_visual.py), sem navegador. A decisão está na ADR 75 de
[`arquitetura.md`](arquitetura.md).

A tela segue a organização do Stirling-PDF (trilho, painel de ferramentas e bancada), com a identidade azul do AutosPDF. É uma
ferramenta de trabalho: o documento chama a atenção, a interface não.

## Onde fica cada coisa

| Arquivo | O que tem |
|---|---|
| `tokens.css` | Cores, letras, raios, sombras e tempos, nos temas claro e escuro |
| `estilo.css` | Componentes e páginas |
| `celular.css` | Página de envio pelo celular, separada para abrir rápido |
| `base.js` | Peças comuns: `el`, `botao`, `dialogo`, `confirmarExplicito`, `esqueleto` |

Não há etapa de compilação nem biblioteca de componentes. A política de segurança da página (CSP) recusa estilo e script dentro
do HTML.

## Letras

Cinco tamanhos. Nenhum abaixo de 12 px.

| Variável | Tamanho | Uso |
|---|---|---|
| `--font-size-xs` | 12 px | Selos, contagens, metadados, cabeçalho de tabela |
| `--font-size-sm` | 13 px | Ajuda, rótulos, tabelas, controles pequenos |
| `--font-size-md` | 14 px | Texto e controles |
| `--font-size-lg` | 16 px | Títulos de painel, página e diálogo |
| `--font-size-xl` | 20 px | Título de entrada e números em destaque |

- Três pesos: 400, 500 e 600, sempre pela variável.
- Campos de formulário no celular usam 16 px: abaixo disso, o iPhone amplia a página ao tocar no campo.
- Títulos em caixa normal, sem maiúsculas decorativas.

## Cores

- Cor só em `tokens.css`. Nas outras folhas, sempre `var(--…)`, sem valor de reserva: uma variável que falta precisa aparecer no
  teste, não ficar escondida.
- **Azul** é ação principal, seleção e item atual. **Vermelho** é perigo ou falha. **Âmbar** é atenção.
- O normal fica neutro: "Ativo", "Concluído" e "Sucesso" não têm cor. Só a exceção aparece. "Verificado" continua verde, porque
  informa algo que alguém pediu para conferir.
- Marcas desenhadas sobre a página do PDF usam `--mark-*` e não mudam com o tema: o papel é branco nos dois.
- Relatório impresso usa sempre as cores do tema claro (`data-theme="light"` na folha), e o que importa se lê também em preto e branco: a situação está escrita, não só na cor.
- Contraste mínimo de 4,5:1 no texto e de 3:1 no contorno dos campos (`--c-border-control`).

## Formas e movimento

- Aviso e situação usam fundo suave ou contorno inteiro. Nunca uma faixa colorida de um lado só.
- Alvo de clique de pelo menos 24 px. Em tela de toque, os controles crescem (`@media (pointer: coarse)`).
- Carregando: `esqueleto("linhas" | "cartoes", quantos)`, no formato do que vem. Ao atualizar um painel já aberto, o conteúdo
  anterior fica até a resposta chegar.
- Aviso flutuante fica sempre na frente: com uma janela aberta, a área de avisos vai para dentro dela (`levarAvisos`, em `base.js`).
- Animação curta, só para mostrar de onde algo veio. Quem pede menos movimento no sistema não vê animação.

## Lista de ferramentas

1. **Favoritas**: a pessoa marca com a estrela. Ficam na conta (até 24) e aparecem em qualquer computador.
2. **Recomendadas**: oito de uso comum, definidas em `RECOMENDADAS` ([`ferramentas.js`](../plataforma/autospdf/web/ferramentas.js)).
   Uma favorita não se repete aqui.
3. **Todas as ferramentas**: grupos fechados, com a contagem. O navegador lembra os que ficaram abertos.

A descrição aparece na busca e ao abrir a ferramenta. Na lista ela era cortada e não ajudava a escolher. As setas do teclado
percorrem ferramentas e grupos.

## Tabelas

- No celular, cada linha vira um bloco com o nome da coluna ao lado do valor. Use `tabela()` de
  [`paineis.js`](../plataforma/autospdf/web/paineis.js), que já põe os rótulos e os papéis para leitores de tela.
- Até duas ações por linha ficam à vista. Acima disso, vão para o menu "⋮".
- Nenhum código interno na tela. Uma ação nova na auditoria precisa de rótulo em `ROTULO_ACAO`; o teste acusa a que faltar.

## Textos

- O botão diz o que faz: "Excluir", "Enviar arquivos". Não "OK" nem "Sim".
- O erro diz o que houve e o que fazer.
- Ação que não se desfaz usa `confirmarExplicito`, nunca a caixa nativa do navegador.

## Antes de entregar uma mudança

1. `cd plataforma && ../.venv/Scripts/python -m pytest testes/test_interface_visual.py testes/test_interface_estatica.py -q`
2. Abrir em 1440, 768 e 390 px de largura, nos temas claro e escuro, e percorrer a tela só com o teclado.
3. Capturas em [`relatorios/interface/`](../relatorios/interface/), somente com dados fictícios.

## Referências

Usadas como método e comparação. Nenhum código, imagem ou texto delas foi copiado, e nenhuma é dependência do projeto.

- Guias de design: [impeccable](https://github.com/pbakaus/impeccable) (Apache 2.0),
  [taste-skill](https://github.com/Leonxlnx/taste-skill) (MIT) e
  [awesome-design-md](https://github.com/VoltAgent/awesome-design-md) (MIT).
- Comportamento de componentes: [Material UI](https://github.com/mui/material-ui), [daisyUI](https://github.com/saadeghi/daisyui)
  e [Chakra UI](https://github.com/chakra-ui/chakra-ui) (as três MIT).
