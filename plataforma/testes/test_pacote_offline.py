"""Pacote de instalação sem internet (OFF-02, ADR 64): conferência das somas e do manifesto (scripts/pacote_offline.py) e
instalador em shell (scripts/instalar-offline.sh), com um "docker" de mentira no PATH. O ensaio com Docker de verdade,
numa rede sem saída, é scripts/ensaio_offline.py."""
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
    shutil.copy2(RAIZ / "scripts" / "instalar-offline.sh", p / "instalar-offline.sh")
    imagens = [{"referencia": f"caddy:2.10-alpine@{DIGEST_CADDY}", "id": DIGEST_CADDY, "servicos": ["proxy"],
                "arquivo": "imagens/01-caddy.tar"},
               {"referencia": "autospdf/plataforma:0.1.0", "id": DIGEST_PLATAFORMA, "servicos": ["plataforma", "trabalhador"],
                "arquivo": "imagens/02-autospdf-plataforma-0.1.0.tar"}]
    (p / "manifesto.json").write_text(json.dumps({"formato": pacote_offline.FORMATO, "imagens": imagens}), encoding="utf-8")
    pacote_offline.escrever_lista_imagens(p, imagens)
    pacote_offline.escrever_somas(p)
    return p


def test_pacote_integro_e_cada_alteracao_e_recusada(tmp_path, capsys):
    p = _pacote(tmp_path)
    assert pacote_offline.conferir(p) == 0
    somas = (p / "SHA256SUMS").read_text(encoding="utf-8")
    assert "  imagens/01-caddy.tar\n" in somas and "SHA256SUMS" not in somas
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
    recusa(lambda q: (q / "projeto" / "SHA256SUMS").write_text("x\n"), "arquivo fora da lista de somas: projeto/SHA256SUMS")


def test_conferir_compara_com_a_soma_recebida_por_outro_caminho(tmp_path, capsys):
    """As somas vêm dentro do pacote: quem o troca também as refaz. Só a soma recebida à parte diz que é o pacote certo."""
    p = _pacote(tmp_path)
    soma = pacote_offline.soma_do_pacote(p)
    assert soma == hashlib.sha256((p / "SHA256SUMS").read_bytes()).hexdigest()
    assert pacote_offline.main(["conferir", str(p)]) == 0
    assert soma in capsys.readouterr().out
    assert pacote_offline.main(["conferir", str(p), "--soma", soma.upper()]) == 0
    (p / "projeto" / "compose.yaml").write_text("services: {invasor: {}}\n", encoding="utf-8")
    pacote_offline.escrever_somas(p)
    assert pacote_offline.main(["conferir", str(p)]) == 0, "coerente por dentro"
    assert pacote_offline.main(["conferir", str(p), "--soma", soma]) == 2
    assert "não é o pacote" in capsys.readouterr().err


def _ligacao(q: Path) -> None:
    try:
        (q / "projeto" / "atalho").symlink_to(q.parent)
    except OSError:
        pytest.skip("esta máquina não deixa criar ligação simbólica")


def test_conferir_recusa_ligacao_simbolica(tmp_path, capsys):
    p = _pacote(tmp_path)
    _ligacao(p)
    assert pacote_offline.conferir(p) == 2
    assert "projeto/atalho" in capsys.readouterr().err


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


def _instalar(p: Path, env: dict, *args: str) -> tuple[int, str]:
    r = subprocess.run([SH, str(p / "instalar-offline.sh"), *args], capture_output=True, env=env, timeout=120)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


@pytest.mark.skipif(SH is None, reason="sem sh nesta máquina")
def test_instalador_exige_a_soma_recebida_por_outro_caminho(tmp_path):
    p = _pacote(tmp_path)
    soma = pacote_offline.soma_do_pacote(p)
    env = _docker_falso(tmp_path, {f"caddy:2.10-alpine@{DIGEST_CADDY}": DIGEST_CADDY, "autospdf/plataforma:0.1.0": DIGEST_PLATAFORMA})
    destino, carregadas = tmp_path / "instalado", tmp_path / "carregadas.txt"
    for args in ((str(p), str(destino)), (str(p), str(destino), "abc"), (str(p), str(destino), "0" * 64)):
        codigo, saida = _instalar(p, env, *args)
        assert codigo == 2 and "soma" in saida, saida
        assert soma not in saida, "a soma calculada do próprio pacote não pode ser oferecida como se conferisse algo"
    # pacote trocado por inteiro, com as somas refeitas: coerente por dentro, mas não é o que foi montado
    q = tmp_path / "trocado"
    shutil.copytree(p, q)
    (q / "projeto" / "compose.yaml").write_text("services: {invasor: {}}\n", encoding="utf-8")
    pacote_offline.escrever_somas(q)
    assert _instalar(q, env, str(q), str(destino), soma)[0] == 2
    assert not carregadas.exists() and not destino.exists()
    # sem pasta de instalação: só as imagens
    codigo, saida = _instalar(p, env, str(p), "", soma.upper())
    assert codigo == 0 and carregadas.exists(), saida


@pytest.mark.skipif(SH is None, reason="sem sh nesta máquina")
def test_destino_relativo_vale_a_partir_de_onde_o_comando_foi_dado(tmp_path):
    p = _pacote(tmp_path)
    soma = pacote_offline.soma_do_pacote(p)
    env = _docker_falso(tmp_path, {f"caddy:2.10-alpine@{DIGEST_CADDY}": DIGEST_CADDY, "autospdf/plataforma:0.1.0": DIGEST_PLATAFORMA})
    r = subprocess.run([SH, "pacote/instalar-offline.sh", "pacote", "instalado", soma], capture_output=True, env=env, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert (tmp_path / "instalado" / "compose.yaml").is_file() and not (p / "instalado").exists()
    (tmp_path / "carregadas.txt").unlink()
    r = subprocess.run([SH, "pacote/instalar-offline.sh", "pacote", "-instalado", soma], capture_output=True, env=env, timeout=120, cwd=tmp_path)
    assert r.returncode == 0 and (tmp_path / "-instalado" / "compose.yaml").is_file(), r.stderr.decode("utf-8", "replace")


@pytest.mark.skipif(SH is None, reason="sem sh nesta máquina")
def test_instalador_recusa_ligacao_simbolica(tmp_path):
    p = _pacote(tmp_path)
    _ligacao(p)
    env = _docker_falso(tmp_path, {})
    codigo, saida = _instalar(p, env, str(p), str(tmp_path / "instalado"), pacote_offline.soma_do_pacote(p))
    assert codigo == 2 and "projeto/atalho" in saida, saida
    assert not (tmp_path / "carregadas.txt").exists()


@pytest.mark.skipif(SH is None, reason="sem sh nesta máquina")
def test_comando_do_guia_confere_o_instalador_antes_de_executar(tmp_path):
    """O instalador vem no pacote: o guia manda conferi-lo com ferramentas da máquina antes de rodar qualquer coisa dele."""
    p = _pacote(tmp_path)
    soma, comando = pacote_offline.soma_do_pacote(p), pacote_offline.comando_de_instalacao(pacote_offline.soma_do_pacote(p), "../instalado")
    guia = (RAIZ / "docs" / "instalacao.md").read_text(encoding="utf-8")
    assert pacote_offline.comando_de_instalacao("$SOMA", "/opt/autospdf") in guia
    env = _docker_falso(tmp_path, {f"caddy:2.10-alpine@{DIGEST_CADDY}": DIGEST_CADDY, "autospdf/plataforma:0.1.0": DIGEST_PLATAFORMA})
    with open(p / "instalar-offline.sh", "a", encoding="utf-8", newline="\n") as f:
        f.write("\n")
    (p / "instalar-offline.sh").write_text("touch ../executado\n", encoding="utf-8", newline="\n")
    for refazer in (False, True):
        if refazer:
            pacote_offline.escrever_somas(p)
        assert soma in comando and subprocess.run([SH, "-c", comando], cwd=p, env=env, capture_output=True, timeout=120).returncode != 0
        assert not (tmp_path / "executado").exists()


@pytest.mark.skipif(SH is None, reason="sem sh nesta máquina")
def test_instalador_em_shell_confere_somas_e_digests(tmp_path):
    p = _pacote(tmp_path)
    certos = {f"caddy:2.10-alpine@{DIGEST_CADDY}": DIGEST_CADDY, "autospdf/plataforma:0.1.0": DIGEST_PLATAFORMA}
    destino = tmp_path / "instalado"
    env = _docker_falso(tmp_path, certos)
    soma = pacote_offline.soma_do_pacote(p)
    r = subprocess.run([SH, str(p / "instalar-offline.sh"), str(p), str(destino), soma], capture_output=True, env=env, timeout=120)
    saida = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, saida
    assert saida.count("   ok  ") == 2 and (destino / "compose.yaml").is_file() and (destino / "scripts" / "gerar-segredos.sh").is_file()
    assert len((tmp_path / "carregadas.txt").read_text().splitlines()) == 2

    # imagem que não ficou com o digest do manifesto: para com erro 3
    errado = tmp_path / "errado"
    errado.mkdir()
    env = _docker_falso(errado, {**certos, "autospdf/plataforma:0.1.0": "sha256:" + "c" * 64})
    r = subprocess.run([SH, str(p / "instalar-offline.sh"), str(p), "", soma], capture_output=True, env=env, timeout=120)
    assert r.returncode == 3 and "digest esperado" in r.stderr.decode("utf-8", "replace")

    # pacote alterado ou com arquivo a mais: para antes de carregar qualquer imagem
    def crlf_com_somas_novas(q):
        (q / "imagens.txt").write_bytes((q / "imagens.txt").read_bytes().replace(b"\n", b"\r\n"))
        pacote_offline.escrever_somas(q)
    for mudar in (lambda q: (q / "projeto" / "compose.yaml").write_text("services: {x: {}}\n"),
                  lambda q: (q / "projeto" / "intruso.sh").write_text("echo\n"),
                  lambda q: (q / "projeto" / "SHA256SUMS").write_text("x\n"),
                  crlf_com_somas_novas):
        q = tmp_path / f"alterado{len(list(tmp_path.iterdir()))}"
        shutil.copytree(p, q)
        mudar(q)
        z = tmp_path / f"z{len(list(tmp_path.iterdir()))}"
        z.mkdir()
        env = _docker_falso(z, certos)
        r = subprocess.run([SH, str(q / "instalar-offline.sh"), str(q), "", pacote_offline.soma_do_pacote(q)], capture_output=True, env=env, timeout=120)
        assert r.returncode == 2, (r.stdout + r.stderr).decode("utf-8", "replace")
        assert not (z / "carregadas.txt").exists()
