// Ícones do AutosPDF: grade 24×24, traço currentColor de 1,75, pontas e junções arredondadas.
//
// MATERIAL COPIADO — os desenhos marcados com [Stirling] abaixo foram copiados (dados de caminho SVG) de
// frontend/src/editor/core/icons/svg/stirling/*.svg do Stirling-PDF, licença MIT,
// Copyright (c) 2025 Stirling PDF Inc. (Stirling-Tools). Arquivos de origem:
//   redact.svg, watermark.svg, file-pdf.svg, lock-password.svg, lock-open-password.svg,
//   image-compare.svg, file-convert.svg, select-all.svg, remove-selection.svg, editor.svg, form-scan.svg.
// Alguns desses desenhos reutilizam geometria do Lucide (contorno de página e dobra, cadeado e alça,
// moldura de imagem, cantos de "scan"), sob a licença ISC abaixo, conforme o aviso que o Stirling
// mantém em icons/LICENSE-lucide.txt:
//
//   ISC License — Copyright (c) 2026 Lucide Icons and Contributors
//   Permission to use, copy, modify, and/or distribute this software for any purpose with or without
//   fee is hereby granted, provided that the above copyright notice and this permission notice appear
//   in all copies. THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH REGARD
//   TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS.
//
// Licença MIT do Stirling-PDF: "Permission is hereby granted, free of charge, to any person obtaining a
// copy of this software [...] The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software." (texto completo em upstream/stirling-pdf/LICENSE).
// Os demais ícones são desenhos próprios do AutosPDF, feitos com formas simples.

const NS = "http://www.w3.org/2000/svg";
const PAGINA = ["path", { d: "M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z" }]; // [Stirling/Lucide]
const DOBRA = ["path", { d: "M14 2v5a1 1 0 0 0 1 1h5" }]; // [Stirling/Lucide]
const p = (d) => ["path", { d }];

const ICONES = {
  // ---------------------------------------------------------------- navegação (desenhos próprios)
  ferramentas: [["rect", { x: 3, y: 3, width: 7, height: 7, rx: 1.5 }], ["rect", { x: 14, y: 3, width: 7, height: 7, rx: 1.5 }],
    ["rect", { x: 3, y: 14, width: 7, height: 7, rx: 1.5 }], p("M17.5 14v7"), p("M14 17.5h7")],
  pasta: [p("M3 7.5A2.5 2.5 0 0 1 5.5 5H9l2 2.2h7.5A2.5 2.5 0 0 1 21 9.7v7.8a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 17.5z")],
  compartilhado: [["circle", { cx: 9, cy: 8, r: 3.2 }], p("M3 20a6 6 0 0 1 12 0"), p("M15.5 5a3.2 3.2 0 0 1 0 6"), p("M18 14.6a6 6 0 0 1 3 5.4")],
  atividade: [["circle", { cx: 12, cy: 12, r: 9 }], p("M12 7v5l3.2 2")],
  escudo: [p("M12 3l7.5 3v5.2c0 4.6-3.1 8.1-7.5 9.8-4.4-1.7-7.5-5.2-7.5-9.8V6z")],
  balanca: [p("M12 4v16"), p("M8 20h8"), p("M5 7h14"), p("M5 7l-2.8 6.4a3 3 0 0 0 5.6 0z"), p("M19 7l-2.8 6.4a3 3 0 0 0 5.6 0z")],
  "escudo-check": [p("M12 3l7.5 3v5.2c0 4.6-3.1 8.1-7.5 9.8-4.4-1.7-7.5-5.2-7.5-9.8V6z"), p("M8.8 12.2l2.2 2.2 4.2-4.4")],
  conta: [["circle", { cx: 12, cy: 12, r: 9 }], ["circle", { cx: 12, cy: 10, r: 3.2 }], p("M6.6 18.4a6.4 6.4 0 0 1 10.8 0")],
  sol: [["circle", { cx: 12, cy: 12, r: 4 }], p("M12 2.5v2"), p("M12 19.5v2"), p("M4.9 4.9l1.4 1.4"), p("M17.7 17.7l1.4 1.4"),
    p("M2.5 12h2"), p("M19.5 12h2"), p("M4.9 19.1l1.4-1.4"), p("M17.7 6.3l1.4-1.4")],
  estrela: [p("M12 3.2l2.7 5.6 6.1.8-4.5 4.2 1.1 6.1-5.4-3-5.4 3 1.1-6.1L3.2 9.6l6.1-.8z")],
  lua: [p("M20 14.6A8.2 8.2 0 1 1 9.4 4a6.6 6.6 0 0 0 10.6 10.6z")],
  sair: [p("M9.5 20H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h3.5"), p("M16 16.5l4.5-4.5L16 7.5"), p("M20.5 12H9.5")],
  busca: [["circle", { cx: 11, cy: 11, r: 7 }], p("M20.5 20.5l-4.6-4.6")],
  voltar: [p("M19 12H5"), p("M11 6l-6 6 6 6")],
  fechar: [p("M6 6l12 12"), p("M18 6L6 18")],
  cima: [p("M6 15l6-6 6 6")],
  baixo: [p("M6 9l6 6 6-6")],
  esquerda: [p("M15 6l-6 6 6 6")],
  direita: [p("M9 6l6 6-6 6")],
  primeira: [p("M5 5h14"), p("M6 14.5l6-6 6 6"), p("M12 8.5V20")],
  ultima: [p("M5 19h14"), p("M6 9.5l6 6 6-6"), p("M12 15.5V4")],
  "ajustar-largura": [p("M3 5v14"), p("M21 5v14"), p("M6.5 12h11"), p("M9.5 9l-3 3 3 3"), p("M14.5 9l3 3-3 3")],
  "ajustar-pagina": [["rect", { x: 5, y: 2.5, width: 14, height: 19, rx: 2 }], p("M12 6.5v11"), p("M9.5 9L12 6.5 14.5 9"), p("M9.5 15l2.5 2.5 2.5-2.5")],
  teclado: [["rect", { x: 2.5, y: 6, width: 19, height: 12, rx: 2 }], p("M6.5 10h.01"), p("M10 10h.01"), p("M14 10h.01"), p("M17.5 10h.01"), p("M8 14.2h8")],
  arrastar: [["circle", { cx: 9, cy: 6, r: 1.1, fill: "currentColor" }], ["circle", { cx: 15, cy: 6, r: 1.1, fill: "currentColor" }],
    ["circle", { cx: 9, cy: 12, r: 1.1, fill: "currentColor" }], ["circle", { cx: 15, cy: 12, r: 1.1, fill: "currentColor" }],
    ["circle", { cx: 9, cy: 18, r: 1.1, fill: "currentColor" }], ["circle", { cx: 15, cy: 18, r: 1.1, fill: "currentColor" }]],
  enviar: [p("M12 15.5V4"), p("M7 9l5-5 5 5"), p("M4 15.5v2.5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2.5")],
  baixar: [p("M12 4v11.5"), p("M7 10.5l5 5 5-5"), p("M4 15.5v2.5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2.5")],
  imprimir: [p("M7 8.5V4h10v4.5"), p("M7 17H5.5a2 2 0 0 1-2-2v-4.5a2 2 0 0 1 2-2h13a2 2 0 0 1 2 2V15a2 2 0 0 1-2 2H17"), p("M7 13.5h10V20H7z")],
  lixeira: [p("M4 7h16"), p("M10 11v6"), p("M14 11v6"), p("M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12"), p("M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2")],
  girar: [p("M20 12a8 8 0 1 1-2.4-5.7"), p("M20 4v4.3h-4.3")],
  "girar-anti": [p("M4 12a8 8 0 1 0 2.4-5.7"), p("M4 4v4.3h4.3")],
  olho: [p("M2.5 12s3.4-6.5 9.5-6.5 9.5 6.5 9.5 6.5-3.4 6.5-9.5 6.5S2.5 12 2.5 12z"), ["circle", { cx: 12, cy: 12, r: 2.8 }]],
  paginas: [["rect", { x: 3, y: 3.5, width: 7.5, height: 9.5, rx: 1.5 }], ["rect", { x: 13.5, y: 3.5, width: 7.5, height: 9.5, rx: 1.5 }],
    p("M3 17h18"), p("M3 20.5h12")],
  arquivos: [PAGINA, DOBRA, p("M8.5 13h7"), p("M8.5 17h5")],
  info: [["circle", { cx: 12, cy: 12, r: 9 }], p("M12 11v5.5"), p("M12 7.8h.01")],
  alerta: [p("M10.3 4.2a2 2 0 0 1 3.4 0l7.6 13.2A2 2 0 0 1 19.6 20.5H4.4a2 2 0 0 1-1.7-3.1z"), p("M12 9.5v4"), p("M12 17h.01")],
  check: [p("M5 12.5l4.5 4.5L19 7.5")],
  mais: [p("M12 5v14"), p("M5 12h14")],
  menos: [p("M5 12h14")],
  "zoom-mais": [["circle", { cx: 11, cy: 11, r: 7 }], p("M20.5 20.5l-4.6-4.6"), p("M8 11h6"), p("M11 8v6")],
  "zoom-menos": [["circle", { cx: 11, cy: 11, r: 7 }], p("M20.5 20.5l-4.6-4.6"), p("M8 11h6")],
  atualizar: [p("M20 11a8 8 0 0 0-14.6-4.4"), p("M4.5 3.5v4h4"), p("M4 13a8 8 0 0 0 14.6 4.4"), p("M19.5 20.5v-4h-4")],
  lista: [p("M9 6h11.5"), p("M9 12h11.5"), p("M9 18h11.5"), ["circle", { cx: 4.5, cy: 6, r: 1, fill: "currentColor" }],
    ["circle", { cx: 4.5, cy: 12, r: 1, fill: "currentColor" }], ["circle", { cx: 4.5, cy: 18, r: 1, fill: "currentColor" }]],
  "mais-opcoes": [["circle", { cx: 12, cy: 5.5, r: 1.3, fill: "currentColor" }], ["circle", { cx: 12, cy: 12, r: 1.3, fill: "currentColor" }],
    ["circle", { cx: 12, cy: 18.5, r: 1.3, fill: "currentColor" }]],
  chave: [["circle", { cx: 8, cy: 15.5, r: 4 }], p("M10.9 12.6L19.5 4"), p("M16.5 7l2.2 2.2"), p("M14.2 9.3l1.8 1.8")],
  link: [p("M10 14a4.2 4.2 0 0 0 6 0l3-3a4.2 4.2 0 0 0-6-6l-1 1"), p("M14 10a4.2 4.2 0 0 0-6 0l-3 3a4.2 4.2 0 0 0 6 6l1-1")],
  copiar: [["rect", { x: 8.5, y: 8.5, width: 12, height: 12, rx: 2 }], p("M15.5 8.5V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7.5a2 2 0 0 0 2 2h2.5")],
  nuvem: [p("M7.5 18.5a4.5 4.5 0 0 1-.6-9 6 6 0 0 1 11.4 1.6A3.7 3.7 0 0 1 17.8 18.5z")],
  painel: [["rect", { x: 3, y: 4, width: 18, height: 16, rx: 2.5 }], p("M15 4v16")],
  servidor: [["rect", { x: 3.5, y: 4, width: 17, height: 7, rx: 2 }], ["rect", { x: 3.5, y: 13, width: 17, height: 7, rx: 2 }], p("M7.5 7.5h.01M7.5 16.5h.01M11 7.5h6M11 16.5h6")],
  usuario: [["circle", { cx: 12, cy: 8, r: 4 }], p("M4.5 20.5a7.5 7.5 0 0 1 15 0")],
  equipe: [["circle", { cx: 9, cy: 8, r: 3.2 }], p("M3 20a6 6 0 0 1 12 0"), p("M15.5 5a3.2 3.2 0 0 1 0 6"), p("M18 14.6a6 6 0 0 1 3 5.4")],
  engrenagem: [["circle", { cx: 12, cy: 12, r: 3 }], p("M12 2.8v2.4"), p("M12 18.8v2.4"), p("M2.8 12h2.4"), p("M18.8 12h2.4"),
    p("M5.5 5.5l1.7 1.7"), p("M16.8 16.8l1.7 1.7"), p("M5.5 18.5l1.7-1.7"), p("M16.8 7.2l1.7-1.7"), ["circle", { cx: 12, cy: 12, r: 6.5 }]],

  // ---------------------------------------------------------------- copiados do Stirling-PDF (MIT)
  pdf: [PAGINA, DOBRA, ["g", { "stroke-width": 1.3 }, [p("M6.1 18.4v-5"), p("M6.1 13.4h1.1a1.2 1.2 0 0 1 0 2.4H6.1"), p("M10.5 18.4v-5"),
    p("M10.5 13.4h0.8a2.5 2.5 0 0 1 0 5h-0.8"), p("M15.6 18.4v-5"), p("M15.6 13.4h2"), p("M15.6 15.9h1.6")]]], // [Stirling] file-pdf.svg
  tarjar: [p("M2.875 5.5H12.458"), ["rect", { x: 15.333, y: 3.5, width: 6.667, height: 4, rx: 1, fill: "currentColor", stroke: "none" }],
    ["rect", { x: 2, y: 10, width: 20, height: 4, rx: 1, fill: "currentColor", stroke: "none" }],
    ["rect", { x: 2, y: 16.5, width: 9, height: 4, rx: 1, fill: "currentColor", stroke: "none" }], p("M13.875 18.5H21.125")], // [Stirling] redact.svg
  "marca-dagua": [["rect", { x: 3, y: 3, width: 18, height: 18, rx: 2.5 }], p("M7.5 16 12 11.5"), p("M11 16.5 16.5 11"), p("M14.5 16.5 17 14")], // [Stirling] watermark.svg
  cadeado: [["rect", { width: 18, height: 11, x: 3, y: 11, rx: 2, ry: 2 }], p("M7 11V7a5 5 0 0 1 10 0v4"), p("M8 16.5h.01"), p("M12 16.5h.01"), p("M16 16.5h.01")], // [Stirling] lock-password.svg
  "cadeado-aberto": [["rect", { width: 18, height: 11, x: 3, y: 11, rx: 2, ry: 2 }], p("M7 11V7a5 5 0 0 1 9.9-1"), p("M8 16.5h.01"), p("M12 16.5h.01"), p("M16 16.5h.01")], // [Stirling] lock-open-password.svg
  comparar: [["rect", { width: 18, height: 18, x: 3, y: 3, rx: 2, ry: 2 }], p("M12 3v18"), ["circle", { cx: 7.4, cy: 8, r: 1.4 }],
    p("m3.4 17.2 2.7-2.7a1.8 1.8 0 0 1 2.5 0l2.4 2.4"), ["circle", { cx: 16.6, cy: 8, r: 1.4, fill: "currentColor" }],
    p("m12.5 17.4 2.7-2.7a1.8 1.8 0 0 1 2.5 0l2.9 2.9v.4a2 2 0 0 1-2 2h-6.1z")], // [Stirling] image-compare.svg (sem o preenchimento final)
  converter: [PAGINA, DOBRA, p("M8 13h7"), p("m13.5 11.5 1.5 1.5-1.5 1.5"), p("M16 18H9"), p("m10.5 16.5-1.5 1.5 1.5 1.5")], // [Stirling] file-convert.svg
  "selecionar-todos": [["rect", { x: 3, y: 3, width: 18, height: 18, rx: 2.5, "stroke-dasharray": "4 3.2" }], ["rect", { x: 8.25, y: 8.25, width: 7.5, height: 7.5, rx: 1.25 }]], // [Stirling] select-all.svg
  "limpar-selecao": [["rect", { x: 3, y: 3, width: 18, height: 18, rx: 2.5, "stroke-dasharray": "4 3.2" }], p("M9 9l6 6"), p("M15 9l-6 6")], // [Stirling] remove-selection.svg
  editar: [p("M12 20h9"), p("M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z")], // [Stirling] editor.svg
  ocr: [p("M3 7V5a2 2 0 0 1 2-2h2"), p("M17 3h2a2 2 0 0 1 2 2v2"), p("M21 17v2a2 2 0 0 1-2 2h-2"), p("M7 21H5a2 2 0 0 1-2-2v-2"),
    p("M13.5 5H7.5A1.5 1.5 0 0 0 6 6.5v11A1.5 1.5 0 0 0 7.5 19h9a1.5 1.5 0 0 0 1.5-1.5V9.5Z"), p("M13.5 5v3A1.5 1.5 0 0 0 15 9.5h3"),
    ["g", { "stroke-width": 1.25 }, [p("M8.4 12.6h7.8"), p("M8.4 16h4.6")]]], // [Stirling] form-scan.svg

  // ---------------------------------------------------------------- ferramentas (desenhos próprios)
  unir: [p("M7 4v4.5a5 5 0 0 0 5 5"), p("M17 4v4.5a5 5 0 0 1-5 5"), p("M12 13.5V20"), p("M9 17l3 3 3-3")],
  dividir: [["circle", { cx: 6, cy: 7, r: 2.6 }], ["circle", { cx: 6, cy: 17, r: 2.6 }], p("M8.3 8.4L20 18"), p("M8.3 15.6L20 6")],
  comprimir: [p("M12 3v6"), p("M9 6l3 3 3-3"), p("M12 21v-6"), p("M9 18l3-3 3 3"), p("M4 12h16")],
  numerar: [p("M5 9h14"), p("M5 15h14"), p("M10 4l-2 16"), p("M16 4l-2 16")],
  "remover-pagina": [PAGINA, DOBRA, p("M9 15h6")],
  "pagina-branca": [PAGINA, DOBRA, p("M9.5 13l5 5"), p("M14.5 13l-5 5")],
  reordenar: [p("M8 4v16"), p("M4 8l4-4 4 4"), p("M16 20V4"), p("M12 16l4 4 4-4")],
  sanitizar: [p("M11 3.5l1.8 4.2 4.2 1.8-4.2 1.8L11 15.5l-1.8-4.2L5 9.5l4.2-1.8z"), p("M18.5 14.5l.8 1.7 1.7.8-1.7.8-.8 1.7-.8-1.7-1.7-.8 1.7-.8z")],
  achatar: [p("M12 3.5l9 4.8-9 4.8-9-4.8z"), p("M3 13l9 4.8 9-4.8")],
  reparar: [p("M15 3.5a5 5 0 0 0-4.7 6.7L3.8 16.7a2.1 2.1 0 0 0 3 3l6.5-6.5A5 5 0 0 0 20.2 8.5l-3 3-3.2-.7-.7-3.2 3-3a5 5 0 0 0-1.3-.1z")],
  marcador: [p("M6.5 3.5h11v17l-5.5-3.8-5.5 3.8z")],
  caneta: [p("M4 20l1.2-4.6L15.6 5a2.1 2.1 0 0 1 3 0l.4.4a2.1 2.1 0 0 1 0 3L8.6 18.8z"), p("M13.5 7.1l3.4 3.4"), p("M12.5 20.5c2-1.6 3.6-1.6 4.8-.6s2 .8 3.2-.2")],
  linha: [p("M5 19L19 5")],
  "linha-quebrada": [p("M3.5 17l5-9 6 8 6-10")],
  retangulo: [["rect", { x: 3.5, y: 6, width: 17, height: 12, rx: 1 }]],
  seta: [p("M5 19L19 5"), p("M10.5 5H19v8.5")],
  elipse: [["ellipse", { cx: 12, cy: 12, rx: 9, ry: 6 }]],
  poligono: [p("M12 3.5l8.5 6.2-3.2 10H6.7l-3.2-10z")],
  "nuvem-revisao": [p("M6 7a3 3 0 0 1 5.5-1.6 3 3 0 0 1 5.3 1.2A3 3 0 0 1 20 11.4a3 3 0 0 1-2.2 5.2 3 3 0 0 1-5.4 1.5 3 3 0 0 1-5.6-1.2A3 3 0 0 1 4 12a3 3 0 0 1 2-5z")],
  carimbo: [p("M9.5 13V9.8A3.5 3.5 0 1 1 14.5 9.8V13"), p("M5 16.5V15a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v1.5z"), p("M5 20h14")],
  assinatura: [p("M3 16.5c2.8-.6 4.7-5.5 6.6-5.5 2 0-.8 5.5 1.2 5.5 1.6 0 2.6-2.7 3.7-2.7 1 0 1.1 2.7 3 2.7H21"), p("M3 20.5h18")],
  sublinhar: [p("M7 4v7a5 5 0 0 0 10 0V4"), p("M5 20.5h14")],
  riscar: [p("M16.5 7.5C16 5.5 14.2 4.5 12 4.5c-2.6 0-4.5 1.3-4.5 3.4 0 1 .4 1.8 1.2 2.4"),
    p("M7.5 16c.4 2.2 2.2 3.5 4.7 3.5 2.7 0 4.6-1.4 4.6-3.5 0-.8-.2-1.5-.7-2"), p("M4 12h16")],
  "selecionar-texto": [p("M9 4.5c1.7 0 3 .8 3 2.5v10c0 1.7-1.3 2.5-3 2.5"), p("M15 4.5c-1.7 0-3 .8-3 2.5"), p("M12 17c0 1.7 1.3 2.5 3 2.5"), p("M4 9v6"), p("M20 9v6")],
  "tarjar-area": [["rect", { x: 3, y: 3, width: 18, height: 18, rx: 2.5, "stroke-dasharray": "3.4 3" }],
    ["rect", { x: 7, y: 9.5, width: 10, height: 5, rx: 1, fill: "currentColor", stroke: "none" }]],
  certificado: [["rect", { x: 3, y: 4, width: 18, height: 12.5, rx: 2 }], p("M7 8.5h10"), p("M7 11.5h4.5"), ["circle", { cx: 16, cy: 15, r: 2.6 }],
    p("M14.4 17.1 13.8 21l2.2-1.2 2.2 1.2-.6-3.9")],
  renomear: [p("M4 7.5V5.5h11v2"), p("M9.5 5.5v13"), p("M7.5 18.5h4"), p("M17.5 9v10"), p("M15.8 9h3.4"), p("M15.8 19h3.4")],
  mover: [p("M3 7.5A2.5 2.5 0 0 1 5.5 5H9l2 2.2h7.5A2.5 2.5 0 0 1 21 9.7v7.8a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 17.5z"),
    p("M8.5 13.5h7"), p("M13 11l2.5 2.5L13 16")],
  imagem: [["rect", { x: 3, y: 4, width: 18, height: 16, rx: 2 }], ["circle", { cx: 8.5, cy: 9.5, r: 1.7 }], p("M21 15.5l-5-5L5.5 20")],
  "documento-word": [PAGINA, DOBRA, p("M7.8 12.2l1.3 5.3 1.9-4.3 1.9 4.3 1.3-5.3")],
  texto: [PAGINA, DOBRA, p("M8 12.5h8"), p("M8 15.5h8"), p("M8 18.5h5")],
  markdown: [["rect", { x: 2.5, y: 5.5, width: 19, height: 13, rx: 2 }], p("M6 15V9l2.5 3L11 9v6"), p("M16.5 9v6"), p("M14.5 13l2 2 2-2")],
  zip: [PAGINA, DOBRA, p("M10 4v1.5"), p("M10 8v1.5"), p("M10 12v1.5"), ["rect", { x: 8.6, y: 15.5, width: 2.8, height: 3.2, rx: 0.8 }]],
  organizar: [["rect", { x: 3, y: 3, width: 7.5, height: 9, rx: 1.5 }], ["rect", { x: 13.5, y: 3, width: 7.5, height: 9, rx: 1.5 }],
    ["rect", { x: 3, y: 15, width: 7.5, height: 6, rx: 1.5 }], p("M14 18h7"), p("M18.5 15.5 21 18l-2.5 2.5")],
  recortar: [p("M7 2.5V17h14.5"), p("M2.5 7H17v14.5")],
  margens: [["rect", { x: 3, y: 3, width: 18, height: 18, rx: 2.5, "stroke-dasharray": "3.4 3" }], ["rect", { x: 7.5, y: 7.5, width: 9, height: 9, rx: 1 }]],
  redimensionar: [["rect", { x: 3, y: 3, width: 18, height: 18, rx: 2.5 }], p("M13 7h4v4"), p("M17 7l-4.5 4.5"), p("M11 17H7v-4"), p("M7 17l4.5-4.5")],
  "varias-folha": [["rect", { x: 3, y: 3, width: 18, height: 18, rx: 2.5 }], p("M12 3v18"), p("M3 12h18")],
  livreto: [p("M12 6c-2.4-1.6-5.2-2-9-2v14c3.8 0 6.6.4 9 2 2.4-1.6 5.2-2 9-2V4c-3.8 0-6.6.4-9 2z"), p("M12 6v14")],
  "pagina-unica": [["rect", { x: 7, y: 2.5, width: 10, height: 19, rx: 1.5 }], p("M10 7h4"), p("M10 12h4"), p("M10 17h4")],
  poster: [["rect", { x: 3, y: 3, width: 8, height: 8, rx: 1 }], ["rect", { x: 13, y: 3, width: 8, height: 8, rx: 1 }],
    ["rect", { x: 3, y: 13, width: 8, height: 8, rx: 1 }], ["rect", { x: 13, y: 13, width: 8, height: 8, rx: 1 }]],
  sobrepor: [["rect", { x: 3, y: 3, width: 13, height: 13, rx: 2 }], ["rect", { x: 8, y: 8, width: 13, height: 13, rx: 2 }]],
  endireitar: [["rect", { x: 5, y: 8, width: 12, height: 13, rx: 1.5 }], p("M9 4.5a8 8 0 0 1 11 6"), p("M20.5 6.5v4h-4")],
  formulario: [PAGINA, ["rect", { x: 7.5, y: 8, width: 9, height: 3.5, rx: 0.8 }], ["rect", { x: 7.5, y: 14.5, width: 3, height: 3, rx: 0.6 }], p("M13 16h3.5")],
  "cabecalho-rodape": [["rect", { x: 4, y: 2.5, width: 16, height: 19, rx: 2 }], p("M7.5 6.5h9"), p("M7.5 17.5h9"), p("M9 12h.01"), p("M12 12h.01"), p("M15 12h.01")],
  "dividir-tamanho": [["rect", { x: 4, y: 3, width: 16, height: 7, rx: 1.5 }], ["rect", { x: 4, y: 14, width: 16, height: 7, rx: 1.5 }], p("M2.5 12h2"), p("M8 12h2"), p("M14 12h2"), p("M19.5 12h2")],
  "dividir-capitulos": [p("M5 4h8"), p("M8 8.5h6"), p("M5 15.5h8"), p("M8 20h6"), p("M18 4.5v4.8"), p("M16.2 7.5 18 9.3l1.8-1.8"), p("M18 15v4.8"), p("m16.2 18 1.8 1.8 1.8-1.8")],
  "qr-code": [["rect", { x: 3, y: 3, width: 7, height: 7, rx: 1 }], ["rect", { x: 14, y: 3, width: 7, height: 7, rx: 1 }], ["rect", { x: 3, y: 14, width: 7, height: 7, rx: 1 }],
    p("M14 14h3v3"), p("M21 14v.01"), p("M14 21v-1"), p("M17.5 21H21v-3.5")],
  "dividir-secoes": [["rect", { x: 3, y: 4, width: 18, height: 16, rx: 2 }], p("M12 2v3.5"), p("M12 8.5v2"), p("M12 13.5v2"), p("M12 18.5V22")],
  apresentacao: [["rect", { x: 3, y: 4, width: 18, height: 12, rx: 2 }], p("M12 16v4.5"), p("M8 20.5h8"), p("M8 12V9.5"), p("M12 12V7.5"), p("M16 12v-1.5")],
  "planilha-csv": [PAGINA, DOBRA, p("M8 12.5h8"), p("M8 15.5h8"), p("M8 18.5h8"), p("M12 12.5v6")],
  executar: [["circle", { cx: 12, cy: 12, r: 9 }], p("M10 8.5v7l6-3.5z")],
  codigo: [p("M8 7l-5 5 5 5"), p("M16 7l5 5-5 5"), p("M13.5 4.5l-3 15")],
  "codigo-arquivo": [PAGINA, DOBRA, p("M10 12.5 7.5 15l2.5 2.5"), p("m14 12.5 2.5 2.5-2.5 2.5")],
  livro: [p("M5 5.5A2.5 2.5 0 0 1 7.5 3H19v15H7.5A2.5 2.5 0 0 0 5 20.5z"), p("M5 20.5A2.5 2.5 0 0 0 7.5 21H19v-3"), p("M9 7.5h6")],
  quadrinhos: [["rect", { x: 3, y: 3, width: 18, height: 18, rx: 2 }], p("M3 11h18"), p("M13 3l-2 8"), p("M10 11l2 10")],
  "campo-novo": [["rect", { x: 2.5, y: 6, width: 19, height: 8, rx: 1.5 }], p("M6 8.5v3"), p("M12 17.5h6"), p("M15 14.5v6")],
  "campo-editar": [["rect", { x: 2.5, y: 4, width: 19, height: 8, rx: 1.5 }], p("M6 6.5v3"), p("M18.6 14.6a1.4 1.4 0 0 1 2 2L16 21l-2.6.6.6-2.6z")],
  planilha: [["rect", { x: 3, y: 4, width: 18, height: 16, rx: 2 }], p("M3 9.5h18"), p("M3 14.8h18"), p("M9.5 4v16")],
  anexo: [p("M20 11.5l-8 8a5 5 0 0 1-7-7l8.5-8.5a3.4 3.4 0 0 1 4.8 4.8L10 17a1.7 1.7 0 0 1-2.4-2.4l7.4-7.4")],
  "anexo-extrair": [p("M12.5 7.5L7 13a2 2 0 0 0 2.8 2.8L15 10.6a3.8 3.8 0 0 0-5.4-5.4L4.5 10.4"), p("M17.5 13.5v7"), p("M14.5 17.5l3 3 3-3")],
  portfolio: [["rect", { x: 3, y: 7, width: 18, height: 13, rx: 2 }], p("M9 7V5a1.5 1.5 0 0 1 1.5-1.5h3A1.5 1.5 0 0 1 15 5v2"), p("M3 12.5h18"), p("M12 11v3")],
  bates: [["rect", { x: 3, y: 4, width: 18, height: 16, rx: 2 }], p("M7 9.5l1.5-1v7"), p("M12 9.2a1.6 1.6 0 1 1 2.8 1.2L12 15.5h3.4"), p("M18 15.5h.01")],
  automacao: [p("M13 2.5 5 13.5h6l-1 8 8-11h-6z")],
  lote: [["rect", { x: 7, y: 3, width: 13, height: 15, rx: 2 }], p("M4 7v12a2 2 0 0 0 2 2h10"), p("M10.5 9.5h6"), p("M10.5 12.5h6")],
  comentario: [p("M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v8a2.5 2.5 0 0 1-2.5 2.5H10l-4.5 4v-4h0A1.5 1.5 0 0 1 4 14.5z"),
    p("M8 8h8"), p("M8 11.5h5")],
  responder: [p("M9.5 6 4 11.5 9.5 17"), p("M4.5 11.5H14a6 6 0 0 1 6 6V19")],
  assistente: [p("M11 3.5 12.6 8a2 2 0 0 0 1.4 1.4l4.5 1.6-4.5 1.6a2 2 0 0 0-1.4 1.4L11 18.5 9.4 14a2 2 0 0 0-1.4-1.4L3.5 11 8 9.4A2 2 0 0 0 9.4 8z"),
    p("M18.5 3v4"), p("M16.5 5h4"), p("M19 16.5v3"), p("M17.5 18h3")],
  grafico: [p("M4 4v16h16"), ["rect", { x: 7.5, y: 11, width: 3, height: 6, rx: 0.8 }], ["rect", { x: 12.5, y: 7, width: 3, height: 10, rx: 0.8 }],
    ["rect", { x: 17.5, y: 13, width: 2.5, height: 4, rx: 0.8 }]],
  acessibilidade: [["circle", { cx: 12, cy: 12, r: 9 }], ["circle", { cx: 12, cy: 7.3, r: 1.3 }], p("M7.5 10h9"), p("M12 10v4"),
    p("M9.5 18l2.5-4 2.5 4")],
  destaque: [p("M14.5 4.5l5 5-8.5 8.5H6v-5z"), p("M12 7l5 5"), p("M4 21h16")],
  celular: [["rect", { x: 6.5, y: 2.5, width: 11, height: 19, rx: 2.2 }], p("M10.5 18.5h3")],
  sino: [p("M18 9a6 6 0 1 0-12 0c0 6-2.5 7.5-2.5 7.5h17S18 15 18 9z"), p("M10 20a2.2 2.2 0 0 0 4 0")],
  relogio: [["circle", { cx: 12, cy: 12, r: 8.5 }], p("M12 7.5V12l3 1.8")],
  versoes: [p("M4.5 12a7.5 7.5 0 1 0 2.2-5.3"), p("M4.5 4v3.5H8"), p("M12 8.5V12l2.5 2")],
  carimbo_tempo: [["circle", { cx: 12, cy: 10, r: 6.5 }], p("M12 6.8V10l2 1.6"), p("M8 16.2 7 21l5-2 5 2-1-4.8")],
};

const ICONE_OPERACAO = {
  unir: "unir", dividir: "dividir", dividir_tamanho: "dividir-tamanho", dividir_capitulos: "dividir-capitulos", dividir_qr: "qr-code", dividir_secoes: "dividir-secoes", verificar_tarjas: "escudo-check", comprimir: "comprimir", girar: "girar",
  remover_paginas: "remover-pagina", reorganizar_paginas: "reordenar", organizar_paginas: "organizar", numerar_paginas: "numerar",
  cabecalho_rodape: "cabecalho-rodape", marca_dagua: "marca-dagua", proteger_senha: "cadeado", remover_senha: "cadeado-aberto", sanitizar: "sanitizar",
  achatar: "achatar", reparar: "reparar", remover_em_branco: "pagina-branca", metadados: "editar", converter_pdfa: "converter",
  ocr: "ocr", ler_ocr: "ocr", aplicar_revisao_ocr: "editar", tarjar_texto: "tarjar", tarjar_regioes: "tarjar-area", editar_marcadores: "marcador", comparar: "comparar",
  validar_assinaturas: "assinatura", pdf_para_imagens: "imagem", pdf_para_word: "documento-word", pdf_para_texto: "texto",
  pdf_para_markdown: "markdown", pdf_para_powerpoint: "apresentacao", pdf_para_excel: "planilha", pdf_para_csv: "planilha-csv", pdf_para_html: "codigo",
  pdf_para_xml: "codigo-arquivo", pdf_para_epub: "livro", pdf_para_cbz: "quadrinhos", assinar_certificado: "certificado", assinar_token: "certificado", assinatura_visual: "editar",
  automatizar: "automacao", executar_automacao: "automacao",
  recortar: "recortar", remover_margens: "margens", redimensionar_paginas: "redimensionar", varias_por_folha: "varias-folha", livreto: "livreto",
  pagina_unica: "pagina-unica", poster: "poster", sobrepor: "sobrepor", endireitar_paginas: "endireitar", bates_varios: "bates",
  preencher_formulario: "formulario", criar_campos: "campo-novo", editar_campos: "campo-editar", desbloquear_formulario: "cadeado-aberto", exportar_formulario: "planilha",
  adicionar_anexos: "anexo", renomear_anexo: "renomear", excluir_anexos: "lixeira", extrair_anexos: "anexo-extrair", criar_portfolio: "portfolio", achatar_portfolio: "achatar",
  remover_imagens: "imagem", extrair_imagens: "imagem", separar_fotos: "recortar", adicionar_imagem: "imagem", carimbo_texto: "texto", carimbo_qr: "qr-code",
  marca_dagua_imagem: "marca-dagua", cores: "sol", ajustar_imagem: "sol", efeito_digitalizacao: "lote", informacoes_pdf: "info", verificar_pdfa: "escudo-check",
  javascript_pdf: "codigo", executar_javascript: "executar", incorporar_fontes: "texto", remover_assinatura_digital: "assinatura", renomear_pelo_titulo: "renomear",
  gravar_comentarios: "comentario", carimbo_tempo: "carimbo_tempo", informacao_oculta: "olho", remover_informacao_oculta: "sanitizar",
    remover_anotacoes: "comentario", recuperar_revisao: "versoes",
  verificar_acessibilidade: "acessibilidade", corrigir_acessibilidade: "acessibilidade", anotar: "destaque", desenhar: "caneta", substituir_texto: "editar", ler_paragrafos: "texto", editar_paragrafos: "editar",
  verificar_prompts_citacoes: "balanca",
};

function montar(pai, itens) {
  for (const [tag, attrs, filhos] of itens) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v));
    if (filhos) montar(e, filhos);
    pai.append(e);
  }
}

/** Cria um <svg> decorativo (aria-hidden). `nome` desconhecido cai no ícone de arquivo. */
export function icone(nome, tamanho = 18) {
  const s = document.createElementNS(NS, "svg");
  for (const [k, v] of Object.entries({ viewBox: "0 0 24 24", width: tamanho, height: tamanho, fill: "none", stroke: "currentColor",
    "stroke-width": 1.75, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", focusable: "false" }))
    s.setAttribute(k, String(v));
  s.classList.add("icone");
  montar(s, ICONES[nome] || ICONES.arquivos);
  return s;
}

export const iconeOperacao = (id) => ICONE_OPERACAO[id] || "arquivos";
