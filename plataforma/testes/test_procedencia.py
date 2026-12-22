"""Procedência: o que é entregue vem só de código de licença permissiva, nas revisões fixadas."""

from __future__ import annotations

import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from conftest import PDFCRAFT, RAIZ

LOCK = dict(l.split("=", 1) for l in (RAIZ / "upstream.lock").read_text(encoding="utf-8").splitlines() if "=" in l and not l.startswith("#"))
RESTRITOS = ["app/proprietary", "app/saas", "engine", "frontend/src/editor/proprietary", "frontend/src/editor/desktop",
             "frontend/src/editor/saas", "frontend/src/editor/cloud", "frontend/src/processor"]
JAR = RAIZ / "build" / "nucleo-src" / "app" / "core" / "build" / "libs" / f"stirling-pdf-{LOCK['STIRLING_VERSAO']}.jar"


def _rev(diretorio: Path) -> str:
    return subprocess.run(["git", "-C", str(diretorio), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()


def test_revisoes_fixadas():
    assert _rev(RAIZ / "upstream" / "stirling-pdf") == LOCK["STIRLING_REV"]
    assert _rev(RAIZ / "upstream" / "pdfcraft") == LOCK["PDFCRAFT_REV"]


def test_licencas_de_origem():
    lic = (RAIZ / "upstream" / "stirling-pdf" / "LICENSE").read_text(encoding="utf-8")
    assert lic.startswith("MIT License")
    for d in RESTRITOS[:3]:
        assert f'"{d}/"' in lic  # as exceções listadas no LICENSE são exatamente as que o build remove
    assert (RAIZ / "upstream" / "pdfcraft" / "LICENSE-MIT").exists() and (RAIZ / "upstream" / "pdfcraft" / "LICENSE-APACHE").exists()
    toml = (RAIZ / "upstream" / "pdfcraft" / "Cargo.toml").read_text(encoding="utf-8")
    assert re.search(r'license\s*=\s*"MIT OR Apache-2.0"', toml)


@pytest.mark.skipif(not (RAIZ / "build" / "nucleo-src").exists(), reason="fonte preparada do núcleo ausente")
def test_fonte_do_nucleo_sem_codigo_restrito():
    src = RAIZ / "build" / "nucleo-src"
    for d in RESTRITOS:
        assert not (src / d).exists(), d
    achados = []
    for arq in src.rglob("*"):
        if arq.is_file() and arq.suffix in (".java", ".kt", ".ts", ".tsx", ".js", ".gradle", ".md", ".txt", ".yml", ".properties") \
                and "build" not in arq.relative_to(src).parts and "node_modules" not in arq.parts:
            if "Stirling PDF User License" in arq.read_text(encoding="utf-8", errors="ignore"):
                achados.append(str(arq.relative_to(src)))
    assert achados == []
    settings = (src / "settings.gradle").read_text(encoding="utf-8")
    assert "'proprietary'" not in settings.split("//")[0]


@pytest.mark.skipif(not JAR.exists(), reason="JAR do núcleo não compilado")
def test_jar_do_nucleo_sem_classes_restritas():
    with zipfile.ZipFile(JAR) as z:
        nomes = z.namelist()
    assert not [n for n in nomes if "proprietary" in n.lower() or "/saas/" in n.lower()]
    assert any(n.startswith("BOOT-INF/classes/stirling/software/SPDF/controller/api/MergeController") for n in nomes)


def test_pdfcraft_sem_servidor_mcp():
    if not Path(PDFCRAFT).exists():
        pytest.skip("pdfcraft-cli ausente")
    ajuda = subprocess.run([PDFCRAFT, "--help"], capture_output=True, text=True, timeout=30).stdout.lower()
    assert "audit" in ajuda and "mcp" not in ajuda


def test_compose_isola_nucleo_e_verificador():
    c = yaml.safe_load((RAIZ / "compose.yaml").read_text(encoding="utf-8"))
    s, redes = c["services"], c["networks"]
    publicados = {n for n, d in s.items() if d.get("ports")}
    assert publicados == {"proxy"}
    for nome in ("nucleo", "verificador", "banco"):
        assert all(redes[r] and redes[r].get("internal") for r in s[nome]["networks"]), nome
        assert "volumes" not in s[nome] or nome == "banco"
    assert s["verificador"]["networks"] == ["isolada"] and s["verificador"]["read_only"] is True
    assert s["nucleo"]["read_only"] is True
    assert "chaves" not in str(s["verificador"]) and "/dados" not in str(s["verificador"])
    assert "/chaves:ro" in str(s["trabalhador"]["volumes"])
    for nome in ("nucleo", "verificador"):  # quem processa PDF não confiável não chega nem à porta do banco
        assert not set(s[nome]["networks"]) & set(s["banco"]["networks"]), nome
    for nome, d in s.items():
        assert d.get("mem_limit") and d.get("pids_limit"), f"{nome} sem limite de memória ou de processos"


def test_envios_esperam_no_disco_e_nao_na_memoria_do_conteiner():
    """/tmp é tmpfs e conta no limite de memória: 6 envios de 90 MB ali enchem o contêiner (achado do teste de carga, ADR 73)."""
    c = yaml.safe_load((RAIZ / "compose.yaml").read_text(encoding="utf-8"))
    for nome in ("plataforma", "trabalhador"):
        s = c["services"][nome]
        pasta = s["environment"]["AUTOSPDF_DIR_ENVIOS"]
        assert pasta.startswith("/dados/") and any(v.endswith(":/dados") for v in s["volumes"]), nome
        assert not any(pasta.startswith(t.split(":")[0]) for t in s["tmpfs"]), nome


def test_segredos_oauth_so_no_servico_que_fala_com_os_provedores():
    """Google e Microsoft: segredo do cliente em arquivo, só no serviço "plataforma", desligado por padrão."""
    import re

    c = yaml.safe_load((RAIZ / "compose.yaml").read_text(encoding="utf-8"))
    for nome in ("google_client_secret", "microsoft_client_secret"):
        assert c["secrets"][nome]["file"].endswith(f"/{nome}.txt")
        assert [s for s, d in c["services"].items() if nome in (d.get("secrets") or [])] == ["plataforma"], nome
    env = c["x-plataforma-env"]
    assert env["AUTOSPDF_GOOGLE_EXPORTAR"].endswith(":-false}") and env["AUTOSPDF_MICROSOFT_EXPORTAR"].endswith(":-false}")
    assert not any("SECRET" in k for k in env), "segredo não vai no ambiente compartilhado com o trabalhador"
    exemplo = (RAIZ / ".env.example").read_text(encoding="utf-8")
    assert not re.search(r"^AUTOSPDF_\w*SECRET\w*=", exemplo, re.M)
    gerar = (RAIZ / "scripts" / "gerar-segredos.sh").read_text(encoding="utf-8")
    assert "vazio google_client_secret.txt" in gerar and "vazio microsoft_client_secret.txt" in gerar


def test_plataforma_nao_chama_servicos_do_fornecedor():
    codigo = "\n".join(p.read_text(encoding="utf-8") for p in (RAIZ / "plataforma" / "autospdf").rglob("*.py"))
    for proibido in ("stirlingpdf.com", "stirling.com", "api.stirling", "posthog", "scarf.sh", "app.stirling"):
        assert proibido not in codigo.lower(), proibido


def test_registro_do_proxy_sem_nomes_de_arquivos_nem_credenciais():
    """O Caddy registra os cabeçalhos da resposta; o Content-Disposition traz o nome do documento baixado."""
    filtro = (RAIZ / "implantacao" / "Caddyfile").read_text(encoding="utf-8").split("format filter", 1)[1]
    for campo in ("resp_headers>Content-Disposition", "request>headers>Cookie", "request>headers>Authorization", "request>headers>X-Csrf-Token"):
        assert f"{campo} delete" in filtro, campo
