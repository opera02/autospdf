#!/usr/bin/env bash
# Desenvolvimento sem Docker: prepara a fonte MIT do núcleo, compila o JAR e o executa em 127.0.0.1:8180.
# Requer JDK 25 (JAVA_HOME). Para OCR: ocrmypdf + tesseract (por/eng) no PATH.
#   ./scripts/nucleo-local.sh compilar     # build/nucleo-src -> app/core/build/libs/stirling-pdf-<versão>.jar
#   ./scripts/nucleo-local.sh executar
set -euo pipefail
RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
. "$RAIZ/upstream.lock"
JAR="$RAIZ/build/nucleo-src/app/core/build/libs/stirling-pdf-${STIRLING_VERSAO}.jar"
case "${1:-executar}" in
  compilar)
    python3 "$RAIZ/scripts/preparar_nucleo.py" 2>/dev/null || "$RAIZ/.venv/Scripts/python" "$RAIZ/scripts/preparar_nucleo.py"
    cd "$RAIZ/build/nucleo-src"
    STIRLING_FLAVOR=core DISABLE_ADDITIONAL_FEATURES=true ./gradlew :stirling-pdf:bootJar \
      -PbuildWithFrontend=false -PjpdfiumPlatforms=linux-x64,windows-x64 -PbundleOnnxRuntime=false \
      -x spotlessApply -x spotlessCheck -x test --no-daemon
    ls -la "$JAR" ;;
  executar)
    mkdir -p "$RAIZ/build/nucleo-run/tmp"
    cd "$RAIZ/build/nucleo-run"
    SECURITY_ENABLELOGIN=false SYSTEM_ENABLEANALYTICS=false SYSTEM_ENABLEPOSTHOG=false SYSTEM_ENABLESCARF=false \
    SPRING_APPLICATION_JSON='{"logging":{"level":{"stirling.software.SPDF.service.AttachmentService":"ERROR","stirling.software.SPDF.service.PortfolioService":"ERROR","stirling.software.common.util.FormUtils":"ERROR"}},"stirling":{"billing":{"account-link":{"enabled":false}}},"security":{"timestamp":{"customTsaUrls":["'"${AUTOSPDF_TSA_TESTE:-http://127.0.0.1:18318/tsr}"'"]}}}' \
    SYSTEM_SHOWUPDATE=false STIRLING_TEMPFILES_DIRECTORY="$RAIZ/build/nucleo-run/tmp" \
    exec "${JAVA_HOME:?defina JAVA_HOME (JDK 25)}/bin/java" -Xmx1536m -Djava.awt.headless=true \
      -Djava.io.tmpdir="$RAIZ/build/nucleo-run/tmp" -jar "$JAR" --server.address=127.0.0.1 --server.port=8180 ;;
  *) echo "uso: $0 compilar|executar" >&2; exit 2 ;;
esac
