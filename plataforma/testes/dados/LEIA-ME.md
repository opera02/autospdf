# Amostras sintéticas

`planilha-antiga.xls` (Excel 97-2003) e `apresentacao-antiga.ppt` (PowerPoint 97-2003) foram geradas para os testes com o
Apache POI (HSSF e HSLF), só com texto inventado. Nenhuma veio de cliente, de processo ou da internet. O Word 97-2003 não
precisa de arquivo: `autospdf.sinteticos.doc_antigo` escreve um em Python puro.

`borda-de-scanner.pdf` é uma folha com 306 palavras sorteadas que passou pelo "Efeito de digitalização" do núcleo: folha torta
sobre fundo cinza, em 108 dpi. O método padrão do Tesseract perde metade do texto dela (ADR 78).
