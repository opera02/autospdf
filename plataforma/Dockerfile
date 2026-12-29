# AutosPDF — imagem da plataforma: API + interface web, trabalhador da fila e verificador PdfCraft.
# Um único artefato, quatro papéis (comando do contêiner): servidor | trabalhador | verificador | assinador.
#
# Contexto de build: RAIZ do repositório.   docker build -f plataforma/Dockerfile .
# O arquivo plataforma/Dockerfile.dockerignore restringe o contexto a plataforma/ e upstream/pdfcraft/.
#
# O comprimir usa mais dois programas (ADR 93): o qpdf, do Debian (abertura rápida e recompressão sem perda), e o autospdf-traco, compilado aqui
# de plataforma/traco (imagens em preto e branco).
#
# Imagens-base por versão. Depois do primeiro build no servidor, fixe os digests (ver docs/progresso.md,
# item "fixar digests"); os do núcleo já vêm fixados pelo próprio Stirling-PDF na revisão usada.
ARG RUST_IMAGE=rust:1.100-slim-trixie@sha256:996ea1f6b13cbc7c6af06cca5e109a178aadc9717bfcd58ca64240f9bbc15e7c
ARG PYTHON_IMAGE=python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

############################ 1. pdfcraft-cli (Rust, MIT OR Apache-2.0) ############################
FROM ${RUST_IMAGE} AS pdfcraft
RUN set -eux; apt-get update; \
    apt-get install -y --no-install-recommends build-essential cmake clang pkg-config perl ca-certificates; \
    rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY upstream/pdfcraft/ ./
COPY plataforma/ajustar-pdfcraft.sh /usr/local/bin/
RUN sh /usr/local/bin/ajustar-pdfcraft.sh /src
# Sem recursos padrão: o servidor MCP do PdfCraft NÃO é compilado (a plataforma expõe o seu próprio MCP).
RUN --mount=type=cache,target=/usr/local/cargo/registry,id=autospdf-cargo-registry \
    --mount=type=cache,target=/src/target,id=autospdf-pdfcraft-target \
    set -eux; \
    cargo build --release --locked -p pdfcraft-cli --no-default-features; \
    install -m 0755 target/release/pdfcraft-cli /usr/local/bin/pdfcraft-cli; \
    /usr/local/bin/pdfcraft-cli --version
# Imagens em preto e branco: programa próprio sobre a leitura de PDF do PdfCraft, com as dependências que ele já baixou.
WORKDIR /traco/plataforma/traco
COPY plataforma/traco/ ./
RUN --mount=type=cache,target=/usr/local/cargo/registry,id=autospdf-cargo-registry \
    --mount=type=cache,target=/alvo,id=autospdf-traco-target \
    set -eux; \
    mkdir /traco/upstream; ln -s /src /traco/upstream/pdfcraft; \
    CARGO_TARGET_DIR=/alvo cargo build --release --locked; \
    install -m 0755 /alvo/release/autospdf-traco /usr/local/bin/autospdf-traco

############################ 2. wheels Python ############################
FROM ${PYTHON_IMAGE} AS wheels
WORKDIR /w
COPY plataforma/pyproject.toml plataforma/restricoes.txt plataforma/
COPY plataforma/autospdf plataforma/autospdf
# Extra "ia": SDK oficial da Anthropic (Apache-2.0), usado só se a administração ligar o provedor externo.
# Extra "token": PKCS#11 (MIT) do serviço assinador do token A3 (ADR 65); a biblioteca do fabricante não vem na imagem.
# Extra "navegador": httpcloak (MIT), que só o serviço de consultas usa, para o TJMSP (ADR 110).
RUN pip wheel --no-cache-dir --wheel-dir /w/wheels -c plataforma/restricoes.txt "./plataforma[ia,token,navegador]"

############################ 3. execução ############################
FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LANG=C.UTF-8 LC_ALL=C.UTF-8
RUN --mount=type=bind,from=wheels,source=/w/wheels,target=/tmp/wheels \
    set -eux; \
    apt-get update; \
    # libpcsclite1: cliente do pcscd do host, usado pela biblioteca PKCS#11 do fabricante do token (ADR 65).
    apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-por tesseract-ocr-eng tesseract-ocr-spa libpcsclite1 qpdf; \
    qpdf --version; \
    rm -rf /var/lib/apt/lists/*; \
    pip install --no-index --find-links /tmp/wheels "autospdf[ia,token,navegador]"; \
    groupadd -g 10001 autospdf; \
    useradd -u 10001 -g 10001 -M -d /nonexistent -s /usr/sbin/nologin autospdf; \
    # /estado: volume do assinador (marca do PIN recusado); /consultas: o que o serviço de consultas já baixou das fontes oficiais.
    # Um volume novo herda daqui o dono e o modo.
    mkdir -p /dados /chaves /backups /estado /consultas /tmp/autospdf; \
    chown 10001:10001 /dados /chaves /backups /estado /consultas /tmp/autospdf; chmod 0700 /dados /chaves /backups /estado /consultas
# A mesma opção do OCR do núcleo: sem ela, a borda escura do scanner esconde o texto da página (ADR 78). E duas tarefas, no máximo: ele abriria uma para
# cada processador da máquina, não do contêiner, e a mesma folha levava de 11 a 14 s em vez de 3 (ADR 108).
RUN printf '%s\n' '#!/bin/sh' 'exec env OMP_THREAD_LIMIT=2 /usr/bin/tesseract -c thresholding_method=2 "$@"' > /usr/local/bin/tesseract-autospdf; \
    chmod 755 /usr/local/bin/tesseract-autospdf
COPY --from=pdfcraft /usr/local/bin/pdfcraft-cli /usr/local/bin/autospdf-traco /usr/local/bin/
COPY upstream/pdfcraft/LICENSE-MIT upstream/pdfcraft/LICENSE-APACHE upstream/pdfcraft/NOTICE /usr/share/autospdf/pdfcraft/
COPY LICENSE /usr/share/autospdf/LICENSE
ENV AUTOSPDF_DIR_DADOS=/dados \
    AUTOSPDF_ARQUIVO_CHAVES=/chaves/chaves.json \
    AUTOSPDF_DIR_TEMP=/tmp/autospdf \
    AUTOSPDF_PDFCRAFT_CLI=/usr/local/bin/pdfcraft-cli \
    AUTOSPDF_TESSERACT=/usr/local/bin/tesseract-autospdf \
    AUTOSPDF_QPDF=/usr/bin/qpdf \
    AUTOSPDF_TRACO=/usr/local/bin/autospdf-traco
ARG AUTOSPDF_REVISAO=desconhecida
LABEL org.opencontainers.image.title="AutosPDF plataforma" \
      org.opencontainers.image.revision="${AUTOSPDF_REVISAO}" \
      org.opencontainers.image.licenses="AGPL-3.0-only AND MIT AND (MIT OR Apache-2.0)"
USER 10001:10001
EXPOSE 8000 8090
HEALTHCHECK --interval=20s --timeout=5s --start-period=30s --retries=5 CMD ["autospdf", "saude"]
ENTRYPOINT ["autospdf"]
CMD ["servidor"]
