#!/usr/bin/env python3
"""Pacote de instalação sem internet (OFF-02, ADR 64).

  python scripts/pacote_offline.py criar [--destino build/pacote-offline] [--com-observabilidade]
  python scripts/pacote_offline.py conferir build/pacote-offline

`criar` salva (docker save) as imagens da pilha, cada uma identificada pelo digest, junto com os arquivos do Compose, a
configuração da implantação, os scripts de operação e conferência, o guia de instalação e as licenças. Escreve o
manifesto da pilha, as somas e MANIFESTO.autenticado, cujo digest precisa ser publicado por um canal independente.

Na máquina sem internet, uma cópia confiável de `scripts/instalar-offline.sh`, que não integra o pacote, exige esse digest,
confere o conjunto exato e os metadados antes de carregar imagens ou copiar o projeto. Depois, use
`docker compose up -d --no-build --pull never` (docs/instalacao.md, seção 2, "Instalação sem internet"). `conferir` repete
a conferência estrutural sem Docker e recusa pacote com entrada a mais, a menos, de outro tipo ou alterada.

O pacote não leva segredos, chaveiro, .env, dados nem relatórios: só a lista fixa abaixo. As imagens precisam do
armazenamento de imagens do containerd (padrão do Docker Engine 29 e do Docker Desktop) para que a referência por digest
sobreviva ao docker save/load; o instalador confere e explica se não for o caso.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
FORMATO = "autospdf-pacote-offline/1"
FORMATO_MANIFESTO_AUTENTICADO = "autospdf-manifesto-autenticado/1"
MANIFESTO_AUTENTICADO = "MANIFESTO.autenticado"
# O que vai para projeto/: só o necessário para instalar, operar e conferir. Nada de segredos/, .env, build/ ou dados.
PROJETO = ["compose.yaml", "compose.observabilidade.yaml", "compose.s3-externo.yaml", "compose.token.yaml", "compose.pagina-web.yaml",
           "compose.servidores.yaml", "compose.servidor-adicional.yaml", ".env.example", "README.md", "implantacao", "scripts/gerar-segredos.sh",
           "scripts/verificar_implantacao.py", "docs/instalacao.md", "docs/licencas"]
PROIBIDOS = re.compile(r"(^|/)(segredos|build|dados|relatorios|\.venv|__pycache__)(/|$)|(^|/)\.env$|\.(pem|key|p12|pfx|jks)$|chaves\.json$")
REF_FIXADA = re.compile(r"^[a-z0-9./_-]+(:[\w.-]+)?@sha256:[0-9a-f]{64}$")
CAMINHO_MANIFESTO = re.compile(r"^[A-Za-z0-9._@+:-]+(?:/[A-Za-z0-9._@+:-]+)*$")


def docker(*args: str, tempo: int = 1800, entrada: bytes | None = None, verificar: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    r = subprocess.run(["docker", *args], capture_output=True, timeout=tempo, input=entrada, env=env, cwd=RAIZ)
    if verificar and r.returncode != 0:
        raise SystemExit(f"docker {' '.join(args[:3])}: {r.stderr.decode('utf-8', 'replace').strip()[-500:]}")
    return r


def sha256(arq: Path) -> str:
    h = hashlib.sha256()
    with open(arq, "rb") as f:
        for bloco in iter(lambda: f.read(1024 * 1024), b""):
            h.update(bloco)
    return h.hexdigest()


def imagens_da_pilha(com_observabilidade: bool) -> dict[str, list[str]]:
    """{referência: [serviços]} como o Compose resolve agora (com o .env desta máquina, se houver)."""
    arquivos = ["-f", "compose.yaml"] + (["-f", "compose.observabilidade.yaml"] if com_observabilidade else [])
    cfg = json.loads(docker("compose", *arquivos, "config", "--format", "json").stdout)
    refs: dict[str, list[str]] = {}
    for nome, svc in sorted(cfg["services"].items()):
        refs.setdefault(svc["image"], []).append(nome)
    return refs


def _arquivo_da_imagem(i: int, ref: str) -> str:
    nome = re.sub(r"[^a-z0-9.-]+", "-", ref.split("@")[0].lower()).strip("-")
    return f"{i:02d}-{nome}.tar"


def criar(destino: Path, com_observabilidade: bool) -> int:
    if destino.exists() and any(destino.iterdir()):
        print(f"erro: o destino já existe e não está vazio: {destino}", file=sys.stderr)
        return 2
    driver = docker("info", "--format", "{{json .DriverStatus}}").stdout.decode()
    if "io.containerd.snapshotter" not in driver:
        print("erro: o Docker desta máquina não usa o armazenamento de imagens do containerd; sem ele o digest das imagens "
              "não sobrevive ao docker save/load (ative-o no Docker Desktop ou use o Docker Engine 29+)", file=sys.stderr)
        return 2
    (destino / "imagens").mkdir(parents=True)
    imagens = []
    for i, (ref, servicos) in enumerate(sorted(imagens_da_pilha(com_observabilidade).items()), 1):
        info = json.loads(docker("image", "inspect", "--format", "{{json .}}", ref).stdout)
        if REF_FIXADA.match(ref) and info["Id"] != "sha256:" + ref.rsplit("@sha256:", 1)[1]:
            raise SystemExit(f"erro: {ref} não corresponde à imagem local ({info['Id']}); baixe-a de novo")
        if not REF_FIXADA.match(ref) and not ref.startswith("autospdf/"):
            raise SystemExit(f"erro: imagem de terceiros sem digest fixado: {ref}")
        plataforma = f"{info.get('Os', 'linux')}/{info.get('Architecture', 'amd64')}"
        arquivo = _arquivo_da_imagem(i, ref)
        print(f"salvando {ref} ({', '.join(servicos)})...", flush=True)
        # sem --platform: com ele o docker save grava um índice novo só com o manifesto da plataforma, e o docker load
        # registra outro digest (achado do ensaio). Sem ele, vai o índice original, com o conteúdo que existe aqui.
        # pela etiqueta (nome:tag), que vai anotada no índice: salva pela referência com digest, a imagem carregada fica
        # sem nome e o Compose não a encontra (achado do ensaio). A etiqueta precisa apontar para o digest fixado.
        salvar = ref.split("@", 1)[0]
        if salvar != ref:
            local = docker("image", "inspect", "--format", "{{.Id}}", salvar, verificar=False)
            if local.returncode != 0 or local.stdout.decode().strip() != info["Id"]:
                raise SystemExit(f"erro: a etiqueta local {salvar} não aponta para {info['Id']}; rode docker pull {ref} "
                                 f"e docker tag {ref} {salvar}")
        docker("save", "-o", str(destino / "imagens" / arquivo), salvar)
        if digest_salvo(destino / "imagens" / arquivo) != info["Id"]:
            raise SystemExit(f"erro: o arquivo salvo de {ref} não preserva o digest {info['Id']}")
        imagens.append({"referencia": ref, "id": info["Id"], "servicos": servicos, "plataforma": plataforma,
                        "arquivo": f"imagens/{arquivo}", "bytes": (destino / "imagens" / arquivo).stat().st_size,
                        "origem": "construida neste projeto" if ref.startswith("autospdf/") else "registro público, fixada por digest"})

    for item in PROJETO:
        orig = RAIZ / item
        alvo = destino / "projeto" / item
        alvo.parent.mkdir(parents=True, exist_ok=True)
        if orig.is_dir():
            shutil.copytree(orig, alvo, ignore=shutil.ignore_patterns("*.pem", "*.key", "__pycache__"))
        else:
            shutil.copy2(orig, alvo)
    escrever_lista_imagens(destino, imagens)

    versao = docker("version", "--format", "{{.Server.Version}}").stdout.decode().strip()
    manifesto = {
        "formato": FORMATO, "criado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"), "docker_origem": versao,
        "imagens": imagens, "com_observabilidade": com_observabilidade,
        "instalar": ["sh /caminho/confiavel/instalar-offline.sh . /opt/autospdf sha256:<digest-publicado>",
                     "cd /opt/autospdf && sh scripts/gerar-segredos.sh",
                     "docker compose up -d --no-build --pull never",
                     "conferência: docs/instalacao.md, seção 2, Instalação sem internet (verificar_implantacao.py com a própria imagem da plataforma)"],
    }
    (destino / "manifesto.json").write_text(json.dumps(manifesto, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    escrever_somas(destino)
    digest_autenticado = escrever_manifesto_autenticado(destino)
    r = conferir(destino)
    total = sum(f.stat().st_size for f in destino.rglob("*") if f.is_file())
    print(f"pacote pronto em {destino}: {len(imagens)} imagens, {total / 2**20:.0f} MiB; conferência {'ok' if r == 0 else 'FALHOU'}")
    print(f"digest para publicar por um canal independente: sha256:{digest_autenticado}")
    return r


def digest_salvo(arquivo: Path) -> str | None:
    """O digest que o docker load vai registrar: o do único descritor do index.json do arquivo salvo (formato OCI)."""
    try:
        with tarfile.open(arquivo) as t:
            membro = t.extractfile("index.json")
            indice = json.loads(membro.read(1 << 20)) if membro else {}
        descritores = indice.get("manifests", [])
        return descritores[0].get("digest") if len(descritores) == 1 else None
    except (OSError, tarfile.TarError, ValueError, AttributeError, KeyError):
        return None


def escrever_lista_imagens(pacote: Path, imagens: list[dict]) -> None:
    """imagens.txt, lido pelo instalador em shell: "referência id arquivo" por linha, sempre com fim de linha \\n (no
    Windows, o modo texto gravaria \\r\\n e o shell leria o nome do arquivo com um \\r no fim)."""
    (pacote / "imagens.txt").write_text("".join(f"{im['referencia']} {im['id']} {im['arquivo']}\n" for im in imagens),
                                        encoding="utf-8", newline="\n")


def escrever_somas(pacote: Path) -> None:
    linhas: list[str] = []
    for entrada in sorted(pacote.rglob("*")):
        if entrada.name in {"SHA256SUMS", MANIFESTO_AUTENTICADO}:
            continue
        tipo, _modo, _tamanho, digest = _metadados_entrada(entrada)
        if tipo == "f":
            linhas.append(f"{digest}  {entrada.relative_to(pacote).as_posix()}\n")
    (pacote / "SHA256SUMS").write_text("".join(linhas), encoding="utf-8", newline="\n")


def _caminho_manifesto_seguro(caminho: str) -> bool:
    return (bool(CAMINHO_MANIFESTO.fullmatch(caminho))
            and all(p not in {".", ".."} and not p.startswith("-") for p in caminho.split("/")))


def _metadados_entrada(caminho: Path) -> tuple[str, str, str, str]:
    info = caminho.lstat()
    modo = stat.S_IMODE(info.st_mode)
    if modo & 0o7000:
        raise ValueError(f"modo especial não permitido: {caminho}")
    if stat.S_ISLNK(info.st_mode):
        raise ValueError(f"link simbólico não permitido: {caminho}")
    if stat.S_ISREG(info.st_mode):
        if info.st_nlink != 1:
            raise ValueError(f"hard link não permitido: {caminho}")
        return "f", f"{modo:03o}", str(info.st_size), sha256(caminho)
    if stat.S_ISDIR(info.st_mode):
        return "d", f"{modo:03o}", "-", "-"
    raise ValueError(f"tipo de entrada não permitido: {caminho}")


def escrever_manifesto_autenticado(pacote: Path) -> str:
    """Escreve o inventário canônico cujo digest precisa chegar ao servidor por outro canal."""
    alvo = pacote / MANIFESTO_AUTENTICADO
    alvo.unlink(missing_ok=True)
    linhas = [FORMATO_MANIFESTO_AUTENTICADO + "\n"]
    for entrada in sorted(pacote.rglob("*")):
        relativo = entrada.relative_to(pacote).as_posix()
        if not _caminho_manifesto_seguro(relativo):
            raise ValueError(f"caminho não representável no manifesto autenticado: {relativo!r}")
        tipo, modo, tamanho, digest = _metadados_entrada(entrada)
        linhas.append(f"{tipo}\t{modo}\t{tamanho}\t{digest}\t{relativo}\n")
    alvo.write_text("".join(linhas), encoding="utf-8", newline="\n")
    return sha256(alvo)


def _problemas_manifesto_autenticado(pacote: Path) -> list[str]:
    problemas: list[str] = []
    alvo = pacote / MANIFESTO_AUTENTICADO
    try:
        info = alvo.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return [f"{MANIFESTO_AUTENTICADO} precisa ser arquivo regular sem hard links"]
        linhas = alvo.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as e:
        return [f"{MANIFESTO_AUTENTICADO} ilegível: {e}"]
    if not linhas or linhas[0] != FORMATO_MANIFESTO_AUTENTICADO:
        return [f"formato desconhecido em {MANIFESTO_AUTENTICADO}"]
    esperadas: dict[str, tuple[str, str, str, str]] = {}
    for numero, linha in enumerate(linhas[1:], 2):
        campos = linha.split("\t")
        if len(campos) != 5:
            problemas.append(f"linha {numero} inválida em {MANIFESTO_AUTENTICADO}")
            continue
        tipo, modo, tamanho, digest, relativo = campos
        if (tipo not in {"f", "d"} or not re.fullmatch(r"[0-7]{3}", modo)
                or not _caminho_manifesto_seguro(relativo)
                or (tipo == "f" and (not tamanho.isdecimal() or not re.fullmatch(r"[0-9a-f]{64}", digest)))
                or (tipo == "d" and (tamanho != "-" or digest != "-"))):
            problemas.append(f"linha {numero} inválida em {MANIFESTO_AUTENTICADO}")
            continue
        if relativo in esperadas:
            problemas.append(f"entrada repetida em {MANIFESTO_AUTENTICADO}: {relativo}")
            continue
        esperadas[relativo] = (tipo, modo, tamanho, digest)

    atuais: dict[str, Path] = {}
    for entrada in pacote.rglob("*"):
        relativo = entrada.relative_to(pacote).as_posix()
        if relativo != MANIFESTO_AUTENTICADO:
            atuais[relativo] = entrada
    problemas += [f"entrada fora do manifesto autenticado: {a}" for a in sorted(set(atuais) - set(esperadas))]
    problemas += [f"entrada ausente do pacote: {a}" for a in sorted(set(esperadas) - set(atuais))]
    for relativo in sorted(set(atuais) & set(esperadas)):
        try:
            obtidos = _metadados_entrada(atuais[relativo])
        except (OSError, ValueError) as e:
            problemas.append(str(e))
            continue
        if obtidos != esperadas[relativo]:
            problemas.append(f"metadados não conferem: {relativo}")
    return problemas


def conferir(pacote: Path) -> int:
    """0 se o pacote está íntegro; senão imprime os problemas e devolve 2."""
    problemas: list[str] = []
    somas_arq = pacote / "SHA256SUMS"
    if not somas_arq.is_file():
        print("erro: SHA256SUMS ausente", file=sys.stderr)
        return 2
    somas: dict[str, str] = {}
    for n, linha in enumerate(somas_arq.read_text(encoding="utf-8").splitlines(), 1):
        m = re.fullmatch(r"([0-9a-f]{64})  (\S.*)", linha)
        if not m or ".." in m.group(2).split("/") or m.group(2).startswith("/"):
            problemas.append(f"linha {n} do SHA256SUMS inválida")
            continue
        somas[m.group(2)] = m.group(1)
    presentes = {f.relative_to(pacote).as_posix() for f in pacote.rglob("*")
                 if stat.S_ISREG(f.lstat().st_mode) and f.name not in {"SHA256SUMS", MANIFESTO_AUTENTICADO}}
    problemas += [f"arquivo fora da lista de somas: {a}" for a in sorted(presentes - set(somas))]
    problemas += [f"arquivo ausente: {a}" for a in sorted(set(somas) - presentes)]
    problemas += [f"soma não confere: {a}" for a in sorted(presentes & set(somas)) if sha256(pacote / a) != somas[a]]
    problemas += [f"arquivo que não pode ir no pacote: {a}" for a in sorted(presentes) if PROIBIDOS.search(a)]
    problemas += _problemas_manifesto_autenticado(pacote)
    for lido_pelo_shell in ("SHA256SUMS", "imagens.txt"):
        if (pacote / lido_pelo_shell).is_file() and b"\r" in (pacote / lido_pelo_shell).read_bytes():
            problemas.append(f"{lido_pelo_shell} com fim de linha do Windows (o instalador em shell não o lê)")
    try:
        manifesto = json.loads((pacote / "manifesto.json").read_text(encoding="utf-8"))
        if manifesto.get("formato") != FORMATO:
            problemas.append(f"formato de pacote desconhecido: {manifesto.get('formato')}")
        listadas = [ln.split() for ln in (pacote / "imagens.txt").read_text(encoding="utf-8").splitlines() if ln.strip()]
        if [[im["referencia"], im["id"], im["arquivo"]] for im in manifesto["imagens"]] != listadas:
            problemas.append("imagens.txt não corresponde ao manifesto")
        for im in manifesto["imagens"]:
            if im["arquivo"] not in presentes:
                problemas.append(f"imagem sem arquivo: {im['referencia']}")
            elif digest_salvo(pacote / im["arquivo"]) != im["id"]:
                problemas.append(f"imagem salva com outro digest: {im['referencia']} (o docker load não daria {im['id']})")
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", im["id"]) or (REF_FIXADA.match(im["referencia"])
                                                                     and im["id"] != "sha256:" + im["referencia"].rsplit("@sha256:", 1)[1]):
                problemas.append(f"digest inconsistente: {im['referencia']}")
    except (OSError, ValueError, KeyError, TypeError) as e:
        problemas.append(f"manifesto ilegível: {e}")
    for p in problemas:
        print(f"erro: {p}", file=sys.stderr)
    if not problemas:
        print(f"pacote íntegro: {len(somas)} arquivos conferidos")
    return 2 if problemas else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("criar")
    c.add_argument("--destino", type=Path, default=RAIZ / "build" / "pacote-offline")
    c.add_argument("--com-observabilidade", action="store_true", help="inclui Prometheus, Grafana e Jaeger (opcionais)")
    v = sub.add_parser("conferir")
    v.add_argument("pacote", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "criar":
        return criar(args.destino.resolve(), args.com_observabilidade)
    return conferir(args.pacote.resolve())


if __name__ == "__main__":
    sys.exit(main())
