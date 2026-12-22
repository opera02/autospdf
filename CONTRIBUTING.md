# Como contribuir

Relatos de erro, sugestões, documentação e código são bem-vindos, em português ou inglês. A interface e a documentação são em português do Brasil.

## Regras que não mudam

- **Só dados fictícios.** Nenhum PDF, nome, CPF, número de processo, certificado ou captura de tela real em issues, testes ou commits.
- **Nada de código restrito do Stirling-PDF.** O AutosPDF usa apenas a parte MIT. Não leia, copie nem adapte `app/proprietary`,
  `app/saas`, `engine`, `frontend/src/editor/{proprietary,desktop,saas,cloud}` ou `frontend/src/processor` para contribuir aqui.
  Funções equivalentes às pagas são escritas do zero, a partir da documentação pública. `plataforma/testes/test_procedencia.py` confere isso.
- **Permissão no servidor.** Toda rota de dados usa as funções de `plataforma/autospdf/autorizacao.py`. Esconder um botão não é controle de acesso.
- **Nada sai do servidor por padrão.** Uma integração nova vem desligada e pede a confirmação de quem usa.
- **Falhas de segurança** seguem o [SECURITY.md](SECURITY.md), nunca uma issue pública.

## Preparar o ambiente

Você precisa de Git, Docker com Compose, Python 3.12 e, para rodar a suíte sem Docker, JDK 25 e o `pdfcraft-cli` compilado.

```bash
./scripts/obter-upstream.sh          # baixa Stirling-PDF e PdfCraft nas revisões fixadas
python -m venv .venv
.venv/bin/pip install -e "plataforma[teste]" -c plataforma/restricoes.txt
```

No Windows, troque `.venv/bin` por `.venv/Scripts`.

## Testes

```bash
cd plataforma
../.venv/bin/python -m pytest -q testes/test_seguranca.py testes/test_procedencia.py testes/test_interface_estatica.py
```

A suíte completa precisa do núcleo em execução (`./scripts/nucleo-local.sh executar`). Sem ele, os testes que o usam são pulados;
informe isso no pull request.

- Uma correção começa por um teste que falha sem ela.
- Uma função nova entra no `plataforma/autospdf/catalogo.py`, na matriz `docs/paridade.csv` e, se mudar uma decisão, em `docs/arquitetura.md`.
- "Validado" na matriz exige um teste que qualquer pessoa possa repetir. Sem ele, use "parcial" e diga o que falta.

## Pull requests

Faça mudanças pequenas, diga o que muda para quem usa e quais testes rodou. Se incluir uma dependência, informe a licença: ela
precisa ser compatível com a AGPL-3.0. Atualize `plataforma/restricoes.txt` e rode `scripts/gerar_sbom.py`.

Ao contribuir, você concorda em licenciar sua contribuição sob a [GNU AGPL versão 3](LICENSE).
