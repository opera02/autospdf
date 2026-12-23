"""Prepara a árvore de código permitida (MIT) do Stirling-PDF para compilação.

Equivalente ao estágio "fonte" de nucleo/Dockerfile, para uso fora do Docker:
  1. copia upstream/stirling-pdf para o destino, sem os diretórios de licença restrita;
  2. desliga o módulo Gradle :proprietary (settings.gradle e build.gradle);
  3. falha se algum arquivo copiado contiver a "Stirling PDF User License";
  4. grava um manifesto SHA-256 dos arquivos usados (prova de procedência).

Uso: python scripts/preparar_nucleo.py [--origem upstream/stirling-pdf] [--destino build/nucleo-src]
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent

# Diretórios com licença restrita, conforme o LICENSE da raiz do Stirling-PDF.
RESTRITOS = [
    "app/proprietary",
    "app/saas",
    "engine",
    "frontend/src/editor/proprietary",
    "frontend/src/editor/desktop",
    "frontend/src/editor/saas",
    "frontend/src/editor/cloud",
    "frontend/src/processor",
]
# Não usados pelo build do backend (ou que baixam componentes restritos em tempo de execução).
DESNECESSARIOS = [".git", ".github", ".claude", ".devcontainer", "frontend", "docker/engine", "docs", "testing",
                  "scripts/download-security-jar.sh"]
TEXTO_RESTRITO = "Stirling PDF User License"
# O limite de expansão dos documentos do Office vale para o que cresce além do tamanho do arquivo. O mesmo ajuste está em nucleo/Dockerfile (ADR 85).
LIMITE_OFFICE = ("app/common/src/main/java/stirling/software/common/util/OfficeDocumentSanitizer.java",
                 "new ZipBombGuard.Budget()",
                 "new ZipBombGuard.Budget(ZipBombGuard.MAX_ENTRY_BYTES + documentBytes.length, "
                 "ZipBombGuard.MAX_TOTAL_BYTES + documentBytes.length, ZipBombGuard.MAX_ENTRIES)")


def ignorar(origem: Path):
    excluidos = {(origem / p).resolve() for p in RESTRITOS + DESNECESSARIOS}

    def _ignorar(diretorio: str, nomes: list[str]) -> set[str]:
        base = Path(diretorio).resolve()
        fora = {n for n in nomes if (base / n).resolve() in excluidos}
        fora |= {n for n in nomes if n in ("node_modules", ".gradle") or (n == "build" and (base / n).is_dir())}
        return fora

    return _ignorar


def desligar_proprietary(destino: Path) -> None:
    settings = destino / "settings.gradle"
    s = settings.read_text(encoding="utf-8")
    s = s.replace("include 'stirling-pdf', 'common', 'proprietary'", "include 'stirling-pdf', 'common'")
    s = re.sub(r"^project\(':proprietary' \)\.projectDir.*\n", "", s, flags=re.M)
    settings.write_text(s, encoding="utf-8")

    for rel in ("build.gradle", "app/core/build.gradle"):
        f = destino / rel
        t = f.read_text(encoding="utf-8")
        t = re.sub(r"^(\s*)implementation project\(':proprietary'\)", r"\1// removido pelo AutosPDF: implementation project(':proprietary')", t, flags=re.M)
        t = re.sub(r"^(\s*)dependsOn\(\":proprietary:jar\"\)", r"\1// removido pelo AutosPDF", t, flags=re.M)
        t = re.sub(r"^(\s*)bootJar\.dependsOn ':proprietary:jar'", r"\1// removido pelo AutosPDF", t, flags=re.M)
        f.write_text(t, encoding="utf-8")

    s = (destino / "settings.gradle").read_text(encoding="utf-8")
    if re.search(r"^\s*include\b.*'proprietary'", s, flags=re.M) or "project(':proprietary'" in s:
        raise SystemExit("ERRO: settings.gradle ainda inclui o módulo :proprietary")
    for rel in ("build.gradle", "app/core/build.gradle"):
        if re.search(r"^\s*implementation project\(':proprietary'\)", (destino / rel).read_text(encoding="utf-8"), flags=re.M):
            raise SystemExit(f"ERRO: {rel} ainda depende de :proprietary")


def ajustar_limite_do_office(destino: Path) -> None:
    rel, antes, depois = LIMITE_OFFICE
    texto = (destino / rel).read_text(encoding="utf-8")
    if texto.count(antes) != 1:
        raise SystemExit(f"ERRO: o limite de expansão mudou de lugar em {rel}")
    (destino / rel).write_text(texto.replace(antes, depois), encoding="utf-8")


def conferir_procedencia(destino: Path) -> list[str]:
    linhas = []
    for f in sorted(p for p in destino.rglob("*") if p.is_file()):
        dados = f.read_bytes()
        if TEXTO_RESTRITO.encode() in dados:
            raise SystemExit(f"ERRO: arquivo sob licença restrita no código preparado: {f.relative_to(destino)}")
        linhas.append(f"{hashlib.sha256(dados).hexdigest()}  {f.relative_to(destino).as_posix()}")
    return linhas


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--origem", default=str(RAIZ / "upstream" / "stirling-pdf"))
    ap.add_argument("--destino", default=str(RAIZ / "build" / "nucleo-src"))
    a = ap.parse_args()
    origem, destino = Path(a.origem).resolve(), Path(a.destino).resolve()
    revisao = subprocess.run(["git", "-C", str(origem), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    if destino.exists():
        shutil.rmtree(destino)
    shutil.copytree(origem, destino, ignore=ignorar(origem))
    for rel in RESTRITOS + DESNECESSARIOS:
        if (destino / rel).exists():
            raise SystemExit(f"ERRO: {rel} não deveria existir no destino")
    desligar_proprietary(destino)
    ajustar_limite_do_office(destino)
    manifesto = conferir_procedencia(destino)
    (destino / "AUTOSPDF-PROCEDENCIA.txt").write_text(
        f"origem=https://github.com/Stirling-Tools/Stirling-PDF\nrevisao={revisao}\narquivos={len(manifesto)}\n"
        f"excluidos={','.join(RESTRITOS + DESNECESSARIOS)}\n", encoding="utf-8")
    (destino.parent / "nucleo-src-manifest.sha256").write_text("\n".join(manifesto) + "\n", encoding="utf-8")
    print(f"ok: {len(manifesto)} arquivos MIT preparados em {destino} (revisao {revisao})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
