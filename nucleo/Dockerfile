#
# AutosPDF — núcleo de processamento: Stirling-PDF compilado a partir do código-fonte,
# somente com a parte MIT ("core flavor"). Contexto de build: upstream/stirling-pdf
# (revisão fixada em upstream.lock). O arquivo Dockerfile.dockerignore ao lado exclui
# do contexto os diretórios de licença restrita; o estágio "fonte" confere a exclusão
# e falha o build se sobrar qualquer arquivo sob a "Stirling PDF User License".

ARG GRADLE_IMAGE=gradle:9.9.2-jdk25@sha256:a16370cdf4fab2bdec80810ba7f7d577fc2ce86eb1332b067031fcc19d947ed5
ARG RUNTIME_IMAGE=eclipse-temurin:25-jre-noble@sha256:a98128a57de944a72bd31fbc79b898edd5a5864d3652071d5bbd2160ab7d7dce

############################ 1. fonte permitida ############################
FROM ${GRADLE_IMAGE} AS fonte
WORKDIR /src
COPY . .
# Remoção defensiva (caso o .dockerignore não seja aplicado pelo cliente de build).
RUN rm -rf app/proprietary app/saas engine docker/engine \
           frontend/src/editor/proprietary frontend/src/editor/desktop \
           frontend/src/editor/saas frontend/src/editor/cloud frontend/src/processor \
           scripts/download-security-jar.sh
# Desliga o módulo :proprietary do build Gradle (o upstream sempre o inclui em settings.gradle
# e o root build.gradle o adiciona quando DISABLE_ADDITIONAL_FEATURES=true).
RUN set -eux; \
    sed -i "s/^include 'stirling-pdf', 'common', 'proprietary'$/include 'stirling-pdf', 'common'/" settings.gradle; \
    sed -i "/^project(':proprietary' ).projectDir/d" settings.gradle; \
    sed -i "s/^\(\s*\)implementation project(':proprietary')/\1\/\/ removido pelo AutosPDF: implementation project(':proprietary')/" build.gradle app/core/build.gradle; \
    sed -i "s/^\(\s*\)dependsOn(\":proprietary:jar\")/\1\/\/ removido pelo AutosPDF/" build.gradle; \
    sed -i "s/^\(\s*\)bootJar.dependsOn ':proprietary:jar'/\1\/\/ removido pelo AutosPDF/" app/core/build.gradle; \
    ! grep -nE "^\s*include\b.*'proprietary'|project\(':proprietary'" settings.gradle; \
    ! grep -nE "^\s*implementation project\(':proprietary'\)" build.gradle app/core/build.gradle
# Documento do Office grande: o limite de expansão passa a valer para o que cresce além do tamanho do arquivo, como em office.py. Um só de fotos,
# com 598 MB, era recusado pelo total de 500 MB, e um com vídeo de 110 MB, pelo de 100 MB por parte (ADR 85).
RUN set -eux; f=app/common/src/main/java/stirling/software/common/util/OfficeDocumentSanitizer.java; \
    sed -i 's/new ZipBombGuard.Budget()/new ZipBombGuard.Budget(ZipBombGuard.MAX_ENTRY_BYTES + documentBytes.length, ZipBombGuard.MAX_TOTAL_BYTES + documentBytes.length, ZipBombGuard.MAX_ENTRIES)/' "$f"; \
    grep -q 'MAX_TOTAL_BYTES + documentBytes.length' "$f"
# Prova de procedência: nenhum arquivo restante pode carregar a licença restrita.
RUN set -eu; \
    if grep -rIl --exclude-dir=node_modules "Stirling PDF User License" . ; then \
      echo "ERRO: arquivo sob licença restrita no contexto de build" >&2; exit 1; \
    fi; \
    echo "ok: nenhum arquivo sob 'Stirling PDF User License'"; \
    find . -type f -not -path './.git/*' -print0 | sort -z | xargs -0 sha256sum > /src-manifest.sha256

############################ 2. compilação ############################
FROM ${GRADLE_IMAGE} AS build
ENV JDK_JAVA_OPTIONS="--add-exports=jdk.compiler/com.sun.tools.javac.api=ALL-UNNAMED \
  --add-exports=jdk.compiler/com.sun.tools.javac.file=ALL-UNNAMED \
  --add-exports=jdk.compiler/com.sun.tools.javac.parser=ALL-UNNAMED \
  --add-exports=jdk.compiler/com.sun.tools.javac.tree=ALL-UNNAMED \
  --add-exports=jdk.compiler/com.sun.tools.javac.util=ALL-UNNAMED" \
    STIRLING_FLAVOR=core \
    DISABLE_ADDITIONAL_FEATURES=true
WORKDIR /app
COPY --from=fonte /src /app
COPY --from=fonte /src-manifest.sha256 /app/src-manifest.sha256
ARG TARGETARCH
RUN --mount=type=cache,target=/home/gradle/.gradle/caches,id=autospdf-gradle \
    JPDFIUM_PLATFORM="$([ "$TARGETARCH" = arm64 ] && echo linux-arm64 || echo linux-x64)" && \
    gradle :stirling-pdf:bootJar \
      -PbuildWithFrontend=false \
      -PjpdfiumPlatforms="$JPDFIUM_PLATFORM" \
      -PbundleOnnxRuntime=false \
      -x spotlessApply -x spotlessCheck -x test \
      --no-daemon --console=plain && \
    ls -la app/core/build/libs/

FROM ${RUNTIME_IMAGE} AS extract
WORKDIR /tmp
COPY --from=build /app/app/core/build/libs/ /tmp/libs/
RUN set -eux; jar=$(ls /tmp/libs/*.jar | grep -v plain | head -1); cp "$jar" app.jar; \
    java -Djarmode=tools -jar app.jar extract --layers --destination /layers  # layout app.jar + lib/ (executado com java -jar)

############################ 3. execução ############################
FROM ${RUNTIME_IMAGE} AS runtime
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8 \
    TESS_BASE_PATH=/usr/share/tesseract-ocr/5/tessdata
# Dependências nativas usadas pelo núcleo: Ghostscript, qpdf, poppler, Tesseract (por/eng/spa),
# OCRmyPDF (venv), unpaper, pngquant. Sem LibreOffice: o núcleo converte Office com a
# biblioteca stirling-office-convert (ver docs/analise.md, seção 4).
RUN set -eux; apt-get update; \
    apt-get install -y --no-install-recommends \
      ca-certificates tini curl fontconfig \
      ghostscript qpdf poppler-utils unpaper pngquant \
      tesseract-ocr tesseract-ocr-por tesseract-ocr-eng tesseract-ocr-spa tesseract-ocr-osd \
      python3 python3-venv libxml2 libxslt1.1 \
      fonts-dejavu fonts-liberation2 fonts-noto-core \
      libfreetype6 libfontconfig1 libx11-6 libxext6 libxrender1 libxtst6 libxi6; \
    python3 -m venv /opt/venv; \
    /opt/venv/bin/pip install --no-cache-dir --prefer-binary "ocrmypdf>=16,<18" pdf2image; \
    rm -rf /var/lib/apt/lists/* /root/.cache; \
    if getent passwd 1000 >/dev/null; then userdel -r "$(getent passwd 1000 | cut -d: -f1)" 2>/dev/null || true; fi; \
    if getent group 1000 >/dev/null; then groupdel "$(getent group 1000 | cut -d: -f1)" 2>/dev/null || true; fi; \
    groupadd -g 1000 stirling; useradd -u 1000 -g 1000 -m -d /home/stirling stirling; \
    mkdir -p /configs /logs /customFiles /pipeline /storage /tmp/stirling-pdf; \
    chown -R stirling:stirling /configs /logs /customFiles /pipeline /storage /tmp/stirling-pdf
ENV PATH="/opt/venv/bin:${PATH}"
# O método padrão do Tesseract faz da borda escura do scanner uma moldura preta e perde o texto de dentro, sem erro (ADR 78).
# O núcleo não tem opção para isso, mas aceita o caminho do programa.
RUN printf '%s\n' '#!/bin/sh' 'exec /opt/venv/bin/ocrmypdf --tesseract-thresholding sauvola "$@"' > /usr/local/bin/ocrmypdf-autospdf; \
    chmod 755 /usr/local/bin/ocrmypdf-autospdf
WORKDIR /app
COPY --from=extract --chown=1000:1000 /layers/dependencies/ /app/
COPY --from=extract --chown=1000:1000 /layers/spring-boot-loader/ /app/
COPY --from=extract --chown=1000:1000 /layers/snapshot-dependencies/ /app/
COPY --from=extract --chown=1000:1000 /layers/application/ /app/
COPY --from=build /app/src-manifest.sha256 /usr/share/autospdf/nucleo-src-manifest.sha256
COPY --from=build /app/LICENSE /usr/share/autospdf/LICENSE-stirling-pdf-MIT
RUN ln -s /configs /app/configs && ln -s /logs /app/logs && ln -s /customFiles /app/customFiles \
    && ln -s /pipeline /app/pipeline && ln -s /storage /app/storage
ARG STIRLING_REVISION=desconhecida
LABEL org.opencontainers.image.title="AutosPDF núcleo (Stirling-PDF core, MIT)" \
      org.opencontainers.image.source="https://github.com/Stirling-Tools/Stirling-PDF" \
      org.opencontainers.image.revision="${STIRLING_REVISION}" \
      org.opencontainers.image.licenses="MIT"
ENV STIRLING_TEMPFILES_DIRECTORY=/tmp/stirling-pdf TMPDIR=/tmp/stirling-pdf \
    SECURITY_ENABLELOGIN=false \
    SYSTEM_ENABLEANALYTICS=false SYSTEM_ENABLEPOSTHOG=false SYSTEM_ENABLESCARF=false \
    SYSTEM_SHOWUPDATE=false SYSTEM_SHOWUPDATEONLYADMIN=true \
    UI_APPNAME="AutosPDF" \
    SYSTEM_CUSTOMPATHS_OPERATIONS_OCRMYPDF=/usr/local/bin/ocrmypdf-autospdf \
    JAVA_TOOL_OPTIONS="-XX:+UseG1GC -XX:MaxRAMPercentage=50 -XX:G1PeriodicGCInterval=15000 -XX:TrimNativeHeapInterval=15000 -XX:+ExitOnOutOfMemoryError -Djava.awt.headless=true -Dspring.threads.virtual.enabled=true"
USER 1000:1000
EXPOSE 8080
HEALTHCHECK --interval=20s --timeout=10s --start-period=180s --retries=10 \
  CMD curl -fs --max-time 8 http://localhost:8080/api/v1/info/status || exit 1
ENTRYPOINT ["tini", "--", "java", "-jar", "/app/app.jar"]
