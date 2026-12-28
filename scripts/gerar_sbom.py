"""Gera o inventário de licenças (CSV) e o SBOM CycloneDX 1.6 (JSON) dos três componentes entregues.

Fontes, todas locais e conferíveis:
  plataforma   ambiente Python testado (.venv) restrito ao fechamento de plataforma/restricoes.txt
  verificador  `cargo tree -p pdfcraft-cli --no-default-features -e normal` em upstream/pdfcraft e `cargo tree -e normal` em
               plataforma/traco (alvo do host)
  núcleo       JARs em BOOT-INF/lib do JAR compilado do Stirling (pom.properties/pom.xml embutidos)

Saídas: docs/licencas/inventario.csv e relatorios/sbom/autospdf.cdx.json
Uso: .venv/Scripts/python scripts/gerar_sbom.py
"""

from __future__ import annotations

import csv
import hashlib
import importlib.metadata as md
import io
import json
import os
import re
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
JAR = RAIZ / "build" / "nucleo-src" / "app" / "core" / "build" / "libs" / "stirling-pdf-3.6.2.jar"
TRACO = re.search(r'^version = "(.+)"', (RAIZ / "plataforma" / "traco" / "Cargo.toml").read_text(encoding="utf-8"), re.M)[1]
LOCK = dict(l.split("=", 1) for l in (RAIZ / "upstream.lock").read_text(encoding="utf-8").splitlines() if "=" in l and not l.startswith("#"))


def licenca_python(d: md.Distribution) -> str:
    m = d.metadata
    if d.metadata["Name"].lower() in LICENCA_CONFERIDA:
        return LICENCA_CONFERIDA[d.metadata["Name"].lower()]
    if m.get("License-Expression"):
        return m["License-Expression"]
    classif = [c.split(" :: ")[-1] for c in m.get_all("Classifier") or [] if c.startswith("License ::")]
    lic = (m.get("License") or "").strip()
    if lic and len(lic) < 80 and "\n" not in lic:
        return lic
    return " / ".join(classif) or "NOASSERTION"


# Pacotes cujos metadados só trazem o classificador genérico; a licença foi conferida no texto incluído no pacote.
LICENCA_CONFERIDA = {
    "segno": "BSD-3-Clause",  # segno-1.6.6.dist-info/licenses/LICENSE (cópia em docs/licencas/terceiros/segno/)
}

def python() -> list[dict]:
    itens = []
    for linha in (RAIZ / "plataforma" / "restricoes.txt").read_text(encoding="utf-8").splitlines():
        if "==" not in linha or linha.startswith("#"):
            continue
        nome, versao = linha.split("==")
        lic = licenca_python(md.distribution(nome))
        itens.append({"componente": "plataforma", "ecossistema": "pypi", "nome": nome, "versao": versao, "licenca": lic,
                      "fonte": "metadados do pacote instalado", "purl": f"pkg:pypi/{nome}@{versao}"})
    return itens


def rust() -> list[dict]:
    env = {**os.environ, "PATH": str(Path.home() / ".cargo" / "bin") + os.pathsep + os.environ.get("PATH", "")}
    saida = "".join(subprocess.run(["cargo", "tree", *alvo, "-e", "normal", "--prefix", "none", "--format", "{p}|{l}", "--offline"], cwd=RAIZ / pasta,
                                   env=env, capture_output=True, text=True, check=True).stdout
                    for pasta, alvo in (("upstream/pdfcraft", ("-p", "pdfcraft-cli", "--no-default-features")), ("plataforma/traco", ())))
    vistos, itens = {("autospdf-traco", TRACO)}, []   # o nosso está em principais()
    for linha in saida.splitlines():
        linha = linha.replace(" (*)", "").strip()
        if not linha or "|" not in linha:
            continue
        pacote, lic = linha.split("|", 1)
        partes = pacote.split()
        nome, versao = partes[0], partes[1].lstrip("v")
        if (nome, versao) in vistos:
            continue
        vistos.add((nome, versao))
        local = "(" in pacote and ("pdfcraft" in pacote or "vendor" in pacote)
        itens.append({"componente": "verificador", "ecossistema": "cargo", "nome": nome, "versao": versao,
                      "licenca": lic.strip() or "NOASSERTION", "fonte": "cargo tree (Cargo.toml do pacote)" + ("; código no repositório PdfCraft" if local else ""),
                      "purl": f"pkg:cargo/{nome}@{versao}"})
    return itens


def _licencas_pom(xml: bytes) -> list[str]:
    try:
        raiz = ET.fromstring(xml)
    except ET.ParseError:
        return []
    ns = {"m": raiz.tag.split("}")[0].strip("{")} if raiz.tag.startswith("{") else {}
    caminho = ".//m:licenses/m:license/m:name" if ns else ".//licenses/license/name"
    return [e.text.strip() for e in raiz.findall(caminho, ns) if e.text]


def _pai_pom(xml: bytes) -> tuple[str, str, str] | None:
    try:
        raiz = ET.fromstring(xml)
    except ET.ParseError:
        return None
    ns = {"m": raiz.tag.split("}")[0].strip("{")} if raiz.tag.startswith("{") else {}
    q = (lambda t: f"m:{t}") if ns else (lambda t: t)
    pai = raiz.find(q("parent"), ns)
    if pai is None:
        return None
    campos = [pai.findtext(q(t), default="", namespaces=ns).strip() for t in ("groupId", "artifactId", "version")]
    return tuple(campos) if all(campos) else None


def _indice_gradle() -> dict[tuple[str, str], tuple[str, list[str]]]:
    """(artefato, versão) -> (grupo, licenças) a partir dos POMs do cache do Gradle usado no build,
    seguindo a cadeia de POMs pais (até 4 níveis) quando o POM do artefato não declara licença."""
    base = Path.home() / ".gradle" / "caches" / "modules-2" / "files-2.1"
    poms: dict[tuple[str, str, str], bytes] = {}
    if base.exists():
        for pom in base.glob("*/*/*/*/*.pom"):
            poms[(pom.parts[-5], pom.parts[-4], pom.parts[-3])] = pom.read_bytes()
    idx = {}
    for (g, a, v), xml in poms.items():
        lic, atual, nivel = _licencas_pom(xml), xml, 0
        while not lic and nivel < 4:
            pai = _pai_pom(atual)
            if not pai or pai not in poms:
                break
            atual = poms[pai]
            lic = [f"{x} (herdada de {pai[1]})" for x in _licencas_pom(atual)]
            nivel += 1
        idx[(a, v)] = (g, lic)
    return idx


def java() -> list[dict]:
    itens = []
    gradle = _indice_gradle()
    with zipfile.ZipFile(JAR) as z:
        for nome_lib in sorted(n for n in z.namelist() if n.startswith("BOOT-INF/lib/") and n.endswith(".jar")):
            dados = z.read(nome_lib)
            grupo = artefato = versao = None
            lic = []
            with zipfile.ZipFile(io.BytesIO(dados)) as lib:
                props = [n for n in lib.namelist() if n.startswith("META-INF/maven/") and n.endswith("pom.properties")]
                if props:
                    p = dict(l.split("=", 1) for l in lib.read(props[0]).decode("utf-8", "replace").splitlines() if "=" in l and not l.startswith("#"))
                    grupo, artefato, versao = p.get("groupId"), p.get("artifactId"), p.get("version")
                    pom = props[0].replace("pom.properties", "pom.xml")
                    if pom in lib.namelist():
                        try:
                            raiz = ET.fromstring(lib.read(pom))
                            ns = {"m": raiz.tag.split("}")[0].strip("{")} if raiz.tag.startswith("{") else {}
                            caminho = ".//m:licenses/m:license/m:name" if ns else ".//licenses/license/name"
                            lic = [e.text.strip() for e in raiz.findall(caminho, ns) if e.text]
                        except ET.ParseError:
                            pass
                if not lic and "META-INF/MANIFEST.MF" in lib.namelist():
                    mf = lib.read("META-INF/MANIFEST.MF").decode("utf-8", "replace")
                    m = re.search(r"^Bundle-License: (.+)$", mf, re.M)
                    if m:
                        lic = [m.group(1).strip()]
            arquivo = nome_lib.rsplit("/", 1)[-1]
            if not artefato:
                m = re.match(r"(.+?)-(\d[\w.\-]*)\.jar$", arquivo)
                artefato, versao = (m.group(1), m.group(2)) if m else (arquivo[:-4], "")
            fonte = "pom.xml embutido no JAR" if lic else ""
            if artefato == "common" and versao == LOCK["STIRLING_VERSAO"]:
                grupo, lic, fonte = "stirling-pdf", ["MIT"], "módulo app/common do Stirling, compilado da fonte MIT"
            if not lic and (artefato, versao) in gradle:
                grupo = grupo or gradle[(artefato, versao)][0]
                lic = gradle[(artefato, versao)][1]
                fonte = "POM publicado (cache do Gradle do build)" if lic else ""
            itens.append({"componente": "nucleo", "ecossistema": "maven", "nome": f"{grupo}:{artefato}" if grupo else artefato,
                          "versao": versao or "", "licenca": " / ".join(lic) or "NOASSERTION",
                          "fonte": fonte or "sem declaração de licença no JAR nem no POM publicado",
                          "purl": f"pkg:maven/{grupo}/{artefato}@{versao}" if grupo else "",
                          "sha256": hashlib.sha256(dados).hexdigest()})
    return itens


def principais() -> list[dict]:
    return [
        {"componente": "nucleo", "ecossistema": "github", "nome": "Stirling-PDF (somente código MIT)", "versao": LOCK["STIRLING_VERSAO"],
         "licenca": "MIT", "fonte": f"LICENSE na revisão {LOCK['STIRLING_REV'][:7]}; diretórios restritos excluídos e conferidos no build",
         "purl": f"pkg:github/Stirling-Tools/Stirling-PDF@{LOCK['STIRLING_REV']}"},
        {"componente": "verificador", "ecossistema": "github", "nome": "PdfCraft (pdfcraft-cli sem MCP)", "versao": LOCK["PDFCRAFT_VERSAO"],
         "licenca": "MIT OR Apache-2.0", "fonte": f"LICENSE-MIT, LICENSE-APACHE e NOTICE na revisão {LOCK['PDFCRAFT_REV'][:7]}",
         "purl": f"pkg:github/storytold/pdfcraft@{LOCK['PDFCRAFT_REV']}"},
        {"componente": "plataforma", "ecossistema": "local", "nome": "autospdf", "versao": "0.1.0", "licenca": "AGPL-3.0-only",
         "fonte": "plataforma/pyproject.toml", "purl": "pkg:generic/autospdf@0.1.0"},
        {"componente": "verificador", "ecossistema": "local", "nome": "autospdf-traco", "versao": TRACO, "licenca": "AGPL-3.0-only",
         "fonte": "plataforma/traco/Cargo.toml", "purl": f"pkg:generic/autospdf-traco@{TRACO}"},
    ]


def main() -> None:
    itens = principais() + python() + rust() + java()
    destino = RAIZ / "docs" / "licencas"
    destino.mkdir(parents=True, exist_ok=True)
    campos = ["componente", "ecossistema", "nome", "versao", "licenca", "fonte", "purl"]
    with open(destino / "inventario.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=campos, extrasaction="ignore")
        w.writeheader()
        w.writerows(itens)
    comps = []
    for it in itens:
        c = {"type": "library", "name": it["nome"], "version": it["versao"], "group": it["componente"],
             "properties": [{"name": "autospdf:componente", "value": it["componente"]}, {"name": "autospdf:fonte", "value": it["fonte"]}]}
        if it.get("purl"):
            c["purl"] = it["purl"]
            c["bom-ref"] = it["purl"]
        if it["licenca"] != "NOASSERTION":
            c["licenses"] = [{"expression": it["licenca"]}] if re.fullmatch(r"[A-Za-z0-9.\-+ ()]+( (AND|OR|WITH) [A-Za-z0-9.\-+ ()]+)*", it["licenca"]) and " " not in it["licenca"].replace(" OR ", "").replace(" AND ", "").replace(" WITH ", "") else [{"license": {"name": it["licenca"]}}]
        if it.get("sha256"):
            c["hashes"] = [{"alg": "SHA-256", "content": it["sha256"]}]
        comps.append(c)
    bom = {"bomFormat": "CycloneDX", "specVersion": "1.6", "serialNumber": f"urn:uuid:{uuid.uuid4()}", "version": 1,
           "metadata": {"timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "component": {"type": "application", "name": "autospdf", "version": "0.1.0"},
                        "tools": {"components": [{"type": "application", "name": "scripts/gerar_sbom.py"}]},
                        "properties": [{"name": "autospdf:limite", "value": "Rust: árvore do alvo do host de build; dependências só de Linux podem diferir na imagem"}]},
           "components": comps}
    rel = RAIZ / "relatorios" / "sbom"
    rel.mkdir(parents=True, exist_ok=True)
    (rel / "autospdf.cdx.json").write_text(json.dumps(bom, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter

    por = Counter((i["componente"], i["licenca"]) for i in itens)
    sem = [i for i in itens if i["licenca"] == "NOASSERTION"]
    print(f"{len(itens)} componentes; sem licença declarada: {len(sem)}")
    for (comp, lic), n in sorted(por.items(), key=lambda x: (-x[1], x[0])):
        print(f"{n:4d}  {comp:12s} {lic}")


if __name__ == "__main__":
    sys.exit(main())
