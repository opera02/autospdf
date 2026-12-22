"""Pacote de instalação sem internet (OFF-02, ADR 64): inventário autenticado e bootstrap confiável
(scripts/instalar-offline.sh), com um "docker" de mentira no PATH. O ensaio com Docker de verdade, numa rede sem saída,
é scripts/ensaio_offline.py."""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ / "scripts"))
import pacote_offline  # noqa: E402

DIGEST_CADDY = "sha256:" + "a" * 64
DIGEST_PLATAFORMA = "sha256:" + "b" * 64
SH = shutil.which("sh")


def _imagem_salva(arquivo: Path, digest: str) -> None:
    """Um arquivo no formato do docker save (OCI): index.json com um descritor e um blob qualquer."""
    with tarfile.open(arquivo, "w") as t:
        for nome, dados in (("blobs/sha256/" + "0" * 64, os.urandom(4096)),
                            ("index.json", json.dumps({"schemaVersion": 2, "manifests": [{"digest": digest}]}).encode())):
            info = tarfile.TarInfo(nome)
            info.size = len(dados)
            t.addfile(info, io.BytesIO(dados))


def _pacote(tmp_path: Path) -> Path:
    p = tmp_path / "pacote"
    (p / "imagens").mkdir(parents=True)
    _imagem_salva(p / "imagens" / "01-caddy.tar", DIGEST_CADDY)
    _imagem_salva(p / "imagens" / "02-autospdf-plataforma-0.1.0.tar", DIGEST_PLATAFORMA)
    (p / "projeto" / "scripts").mkdir(parents=True)
    (p / "projeto" / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (p / "projeto" / "scripts" / "gerar-segredos.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    imagens = [{"referencia": f"caddy:2.10-alpine@{DIGEST_CADDY}", "id": DIGEST_CADDY, "servicos": ["proxy"],
                "arquivo": "imagens/01-caddy.tar"},
               {"referencia": "autospdf/plataforma:0.1.0", "id": DIGEST_PLATAFORMA, "servicos": ["plataforma", "trabalhador"],
                "arquivo": "imagens/02-autospdf-plataforma-0.1.0.tar"}]
    (p / "manifesto.json").write_text(json.dumps({"formato": pacote_offline.FORMATO, "imagens": imagens}), encoding="utf-8")
    pacote_offline.escrever_lista_imagens(p, imagens)
    pacote_offline.escrever_somas(p)
    pacote_offline.escrever_manifesto_autenticado(p)
    return p


def _digest_confiavel(pacote: Path) -> str:
    return "sha256:" + pacote_offline.sha256(pacote / pacote_offline.MANIFESTO_AUTENTICADO)


def test_pacote_integro_e_cada_alteracao_e_recusada(tmp_path, capsys):
    p = _pacote(tmp_path)
    assert pacote_offline.conferir(p) == 0
    somas = (p / "SHA256SUMS").read_text(encoding="utf-8")
    assert "  imagens/01-caddy.tar\n" in somas and "SHA256SUMS" not in somas and "MANIFESTO.autenticado" not in somas
    inventario = (p / pacote_offline.MANIFESTO_AUTENTICADO).read_text(encoding="utf-8")
    assert inventario.startswith(pacote_offline.FORMATO_MANIFESTO_AUTENTICADO + "\n")
    assert "d\t755\t-\t-\tprojeto\n" in inventario
    for lido_pelo_shell in ("SHA256SUMS", "imagens.txt"):     # gravados como \n também no Windows (achado do ensaio)
        assert b"\r" not in (p / lido_pelo_shell).read_bytes()

    def recusa(mudar, motivo: str):
        q = tmp_path / f"q{len(list(tmp_path.iterdir()))}"
        shutil.copytree(p, q)
        mudar(q)
        capsys.readouterr()
        assert pacote_offline.conferir(q) == 2
        assert motivo in capsys.readouterr().err

    def um_bit(q):
        dados = bytearray((q / "imagens" / "01-caddy.tar").read_bytes())
        dados[100] ^= 1
        (q / "imagens" / "01-caddy.tar").write_bytes(bytes(dados))

    recusa(um_bit, "soma não confere: imagens/01-caddy.tar")
    recusa(lambda q: (q / "projeto" / "extra.sh").write_text("echo x\n"), "arquivo fora da lista de somas: projeto/extra.sh")
    recusa(lambda q: (q / "projeto" / "compose.yaml").unlink(), "arquivo ausente: projeto/compose.yaml")

    def com_segredo(q):   # mesmo com a soma certa, segredo não vai no pacote
        (q / "projeto" / "segredos").mkdir()
        (q / "projeto" / "segredos" / "admin_senha.txt").write_text("x")
        pacote_offline.escrever_somas(q)
    recusa(com_segredo, "arquivo que não pode ir no pacote: projeto/segredos/admin_senha.txt")

    def com_env(q):
        (q / "projeto" / ".env").write_text("AUTOSPDF_X=1")
        pacote_offline.escrever_somas(q)
    recusa(com_env, "projeto/.env")

    def caminho_para_fora(q):
        with open(q / "SHA256SUMS", "a", encoding="utf-8", newline="\n") as f:
            f.write("0" * 64 + "  ../fora.txt\n")
    recusa(caminho_para_fora, "SHA256SUMS inválida")

    def digest_trocado(q):
        m = json.loads((q / "manifesto.json").read_text(encoding="utf-8"))
        m["imagens"][0]["id"] = DIGEST_PLATAFORMA
        (q / "manifesto.json").write_text(json.dumps(m), encoding="utf-8")
        (q / "imagens.txt").write_text("".join(f"{i['referencia']} {i['id']} {i['arquivo']}\n" for i in m["imagens"]), encoding="utf-8")
        pacote_offline.escrever_somas(q)
    recusa(digest_trocado, "digest inconsistente")

    def lista_divergente(q):
        (q / "imagens.txt").write_text("caddy:2 sha256:x imagens/01-caddy.tar\n", encoding="utf-8")
        pacote_offline.escrever_somas(q)
    recusa(lista_divergente, "imagens.txt não corresponde ao manifesto")

    def salva_so_com_a_plataforma(q):   # docker save --platform: o índice muda e o load daria outro digest (achado do ensaio)
        _imagem_salva(q / "imagens" / "02-autospdf-plataforma-0.1.0.tar", "sha256:" + "d" * 64)
        pacote_offline.escrever_somas(q)
    recusa(salva_so_com_a_plataforma, "imagem salva com outro digest: autospdf/plataforma:0.1.0")

    def fim_de_linha_do_windows(q):   # o Python lê igual, o instalador em shell não (achado do ensaio sem internet)
        (q / "imagens.txt").write_bytes((q / "imagens.txt").read_bytes().replace(b"\n", b"\r\n"))
        pacote_offline.escrever_somas(q)
    recusa(fim_de_linha_do_windows, "imagens.txt com fim de linha do Windows")


def test_lista_do_projeto_existe_e_nao_leva_segredos():
    for item in pacote_offline.PROJETO:
        assert (RAIZ / item).exists(), item
        assert not pacote_offline.PROIBIDOS.search(item), item
    assert (RAIZ / "scripts" / "instalar-offline.sh").read_bytes().count(b"\r") == 0     # roda no sh do Linux
    for proibido in ("segredos/db_senha.txt", ".env", "build/x", "implantacao/certificados/chave.pem", "x/chaves.json"):
        assert pacote_offline.PROIBIDOS.search(proibido), proibido


def _docker_falso(tmp_path: Path, ids: dict[str, str]) -> dict:
    """Um "docker" em shell: `load` registra o arquivo; `image inspect` devolve o id da tabela (como depois do load)."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    tabela = tmp_path / "ids.txt"
    tabela.write_text("".join(f"{r} {i}\n" for r, i in ids.items()), encoding="utf-8")
    (bin_ / "docker").write_text(f"""#!/bin/sh
case "$1" in
  load) echo "$3" >> "{(tmp_path / 'carregadas.txt').as_posix()}" ;;
  image) ref="$5"; awk -v r="$ref" '$1 == r {{ print $2; found=1 }} END {{ exit !found }}' "{tabela.as_posix()}" ;;
  *) exit 0 ;;
esac
""", encoding="utf-8", newline="\n")
    (bin_ / "docker").chmod(0o755)
    return {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}


@pytest.mark.skipif(SH is None, reason="sem sh nesta máquina")
def test_bootstrap_confere_inventario_e_digests(tmp_path):
    p = _pacote(tmp_path)
    digest_confiavel = _digest_confiavel(p)
    bootstrap = RAIZ / "scripts" / "instalar-offline.sh"
    certos = {f"caddy:2.10-alpine@{DIGEST_CADDY}": DIGEST_CADDY, "autospdf/plataforma:0.1.0": DIGEST_PLATAFORMA}
    destino = tmp_path / "instalado"
    env = _docker_falso(tmp_path, certos)
    r = subprocess.run([SH, str(bootstrap), str(p), str(destino), digest_confiavel], capture_output=True, env=env, timeout=120)
    saida = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, saida
    assert saida.count("   ok  ") == 2 and (destino / "compose.yaml").is_file() and (destino / "scripts" / "gerar-segredos.sh").is_file()
    assert not (p / "instalar-offline.sh").exists()     # o bootstrap não pode vir do mesmo transporte que ele autentica
    assert len((tmp_path / "carregadas.txt").read_text().splitlines()) == 2

    # imagem que não ficou com o digest do manifesto: para com erro 3
    errado = tmp_path / "errado"
    errado.mkdir()
    env = _docker_falso(errado, {**certos, "autospdf/plataforma:0.1.0": "sha256:" + "c" * 64})
    r = subprocess.run([SH, str(bootstrap), str(p), "-", digest_confiavel], capture_output=True, env=env, timeout=120)
    assert r.returncode == 3 and "digest esperado" in r.stderr.decode("utf-8", "replace")

    # pacote alterado ou com arquivo a mais: para antes de carregar qualquer imagem
    def crlf_com_somas_novas(q):
        (q / "imagens.txt").write_bytes((q / "imagens.txt").read_bytes().replace(b"\n", b"\r\n"))
        pacote_offline.escrever_somas(q)
    for mudar in (lambda q: (q / "projeto" / "compose.yaml").write_text("services: {x: {}}\n"),
                  lambda q: (q / "projeto" / "intruso.sh").write_text("echo\n"),
                  crlf_com_somas_novas):
        q = tmp_path / f"alterado{len(list(tmp_path.iterdir()))}"
        shutil.copytree(p, q)
        mudar(q)
        z = tmp_path / f"z{len(list(tmp_path.iterdir()))}"
        z.mkdir()
        env = _docker_falso(z, certos)
        r = subprocess.run([SH, str(bootstrap), str(q), "-", digest_confiavel], capture_output=True, env=env, timeout=120)
        assert r.returncode == 2, (r.stdout + r.stderr).decode("utf-8", "replace")
        assert not (z / "carregadas.txt").exists()


@pytest.mark.skipif(SH is None, reason="sem sh nesta máquina")
def test_bootstrap_exige_ancora_externa_e_recusa_tipos_ou_pacote_substituido(tmp_path):
    p = _pacote(tmp_path)
    digest_confiavel = _digest_confiavel(p)
    bootstrap = RAIZ / "scripts" / "instalar-offline.sh"
    certos = {f"caddy:2.10-alpine@{DIGEST_CADDY}": DIGEST_CADDY, "autospdf/plataforma:0.1.0": DIGEST_PLATAFORMA}

    sem_ancora = tmp_path / "sem-ancora"
    sem_ancora.mkdir()
    r = subprocess.run([SH, str(bootstrap), str(p), "-"], capture_output=True, env=_docker_falso(sem_ancora, certos), timeout=120)
    assert r.returncode == 2 and "digest-publicado-por-canal-independente" in r.stderr.decode("utf-8", "replace")
    assert not (sem_ancora / "carregadas.txt").exists()

    def recusado_antes_do_docker(nome: str, mudar) -> str:
        q = tmp_path / nome
        shutil.copytree(p, q)
        mudar(q)
        falso = tmp_path / f"docker-{nome}"
        falso.mkdir()
        r = subprocess.run([SH, str(bootstrap), str(q), "-", digest_confiavel], capture_output=True,
                           env=_docker_falso(falso, certos), timeout=120)
        assert r.returncode == 2 and not (falso / "carregadas.txt").exists()
        return (r.stdout + r.stderr).decode("utf-8", "replace")

    saida = recusado_antes_do_docker("override-simbolico",
                                    lambda q: (q / "projeto" / "compose.override.yaml").symlink_to("/etc/passwd"))
    assert "fora do manifesto autenticado" in saida

    def hard_link(q: Path) -> None:
        os.link(q / "projeto" / "compose.yaml", q / "projeto" / "compose.copia.yaml")
    assert "hard links" in recusado_antes_do_docker("hard-link", hard_link)

    def substituicao_autoconsistente(q: Path) -> None:
        (q / "projeto" / "compose.yaml").write_text("services: {intruso: {privileged: true}}\n", encoding="utf-8")
        pacote_offline.escrever_somas(q)
        pacote_offline.escrever_manifesto_autenticado(q)
    assert "não corresponde ao valor confiável" in recusado_antes_do_docker("substituido", substituicao_autoconsistente)
