"""Verificação pós-implantação: repete o fluxo da primeira entrega contra uma instalação NOVA já publicada.

Cria contas de teste (Ana / Bruno), equipes e PDFs sintéticos; nunca usa documentos reais.
Rode só em instalação nova ou de homologação: os dados de teste ficam registrados (e auditados).

Uso no servidor (Python 3.12 com httpx e pypdf num ambiente à parte):
  python3 -m venv .venv-verif && .venv-verif/bin/pip install httpx pypdf
  mkdir -p build
  docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt ./build/caddy-raiz.crt   # se AUTOSPDF_TLS=internal
  .venv-verif/bin/python scripts/verificar_implantacao.py --url https://localhost:8443 \
      --ca ./build/caddy-raiz.crt --admin-email admin@exemplo.local --admin-senha-arquivo ./segredos/admin_senha.txt
Relatório: relatorios/testes/verificacao-implantacao-<data>.json
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from pypdf import PdfReader

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "plataforma"))
from autospdf import sinteticos  # noqa: E402

etapas: list[dict] = []


def etapa(nome: str, ok: bool, **det) -> None:
    etapas.append({"etapa": nome, "ok": bool(ok), "fim": datetime.now(timezone.utc).isoformat(timespec="seconds"), **det})
    print("OK   " if ok else "FALHA", nome, det or "")


class Sessao:
    def __init__(self, url: str, verify, email: str, senha: str):
        self.c = httpx.Client(base_url=url, verify=verify, timeout=120)
        r = self.c.post("/api/v1/sessao", json={"email": email, "senha": senha})
        r.raise_for_status()
        self.id = r.json()["usuario"]["id"]
        self.c.headers["X-CSRF-Token"] = self.c.cookies["autospdf_csrf"]
        self.troca_exigida = bool(r.json()["usuario"].get("deve_trocar_senha"))
        if self.troca_exigida:  # primeiro acesso com senha provisória: troca, como o usuário faria na interface
            self.c.post("/api/v1/eu/senha", json={"atual": senha, "nova": secrets.token_urlsafe(18)}).raise_for_status()

    def enviar(self, nome: str, dados: bytes) -> dict:
        r = self.c.post("/api/v1/arquivos", files={"arquivo": (nome, dados, "application/pdf")})
        r.raise_for_status()
        return r.json()

    def operar(self, op: str, entradas: list[str], **params) -> dict:
        r = self.c.post(f"/api/v1/operacoes/{op}", json={"entradas": entradas, "parametros": params})
        r.raise_for_status()
        tid = r.json()["id"]
        fim = time.monotonic() + 300
        while time.monotonic() < fim:
            t = self.c.get(f"/api/v1/trabalhos/{tid}").json()
            if t["estado"] in ("concluido", "falhou", "cancelado"):
                return t
            time.sleep(0.5)
        raise TimeoutError(op)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--ca", help="certificado raiz para conferir o TLS (ex.: CA interna do Caddy)")
    ap.add_argument("--inseguro", action="store_true", help="não conferir o certificado (só em homologação)")
    ap.add_argument("--admin-email", required=True)
    ap.add_argument("--admin-senha-arquivo", required=True, type=Path)
    a = ap.parse_args()
    verify = False if a.inseguro else (a.ca or True)
    sufixo = secrets.token_hex(3)
    try:
        saude = httpx.get(a.url + "/pronto", verify=verify, timeout=30)
        etapa("prontidão (banco, núcleo, armazenamento, servidores, verificador)", saude.status_code == 200, componentes=saude.json().get("componentes"))
        cab = saude.headers
        etapa("cabeçalhos de segurança e HSTS", "default-src 'self'" in cab.get("content-security-policy", "")
              and ("max-age" in cab.get("strict-transport-security", "") or not a.url.startswith("https://")))
        adm = Sessao(a.url, verify, a.admin_email, a.admin_senha_arquivo.read_text(encoding="utf-8").strip())
        etapa("administrador inicial entra", True)
        eq = {n: adm.c.post("/api/v1/equipes", json={"nome": f"{n} verif-{sufixo}"}).json()["id"] for n in ("Contencioso", "Tributário")}
        senhas, ids = {}, {}
        for k, eqn in (("ana", "Contencioso"), ("bruno", "Tributário")):
            r = adm.c.post("/api/v1/usuarios", json={"nome": f"{k.title()} (verificação {sufixo})", "email": f"{k}-{sufixo}@verificacao.local"}).json()
            senhas[k], ids[k] = r["senha_inicial"], r["id"]
            adm.c.post(f"/api/v1/equipes/{eq[eqn]}/membros", json={"usuario_id": r["id"]}).raise_for_status()
        ana = Sessao(a.url, verify, f"ana-{sufixo}@verificacao.local", senhas["ana"])
        bruno = Sessao(a.url, verify, f"bruno-{sufixo}@verificacao.local", senhas["bruno"])
        etapa("senha provisória exige troca no primeiro acesso", ana.troca_exigida and bruno.troca_exigida)
        orig = {"pet": sinteticos.peticao(), "anx": sinteticos.anexo()}
        anx = ana.enviar("Anexo 1.pdf", orig["anx"])          # Ana seleciona o anexo antes...
        pet = ana.enviar("Petição.pdf", orig["pet"])          # ...e move a petição para o primeiro lugar
        t = ana.operar("unir", [pet["versao_atual"]["id"], anx["versao_atual"]["id"]])
        etapa("união pelo núcleo Stirling", t["estado"] == "concluido", conferencia=t.get("resultado", {}).get("conferencia", {}).get("estado"))
        vid = t["resultado"]["saidas"][0]["versao_id"]
        did = t["resultado"]["saidas"][0]["documento_id"]
        saida = ana.c.get(f"/api/v1/versoes/{vid}/conteudo").content
        prim = [((p.extract_text() or "").strip().splitlines() or [""])[0] for p in PdfReader(io.BytesIO(saida)).pages]
        etapa("3 páginas na ordem Petição 1, Petição 2, Anexo 1 (pypdf)", prim == ["Petição 1", "Petição 2", "Anexo 1"], paginas=prim)
        intactos = all(hashlib.sha256(ana.c.get(f"/api/v1/versoes/{d['versao_atual']['id']}/conteudo").content).hexdigest()
                       == hashlib.sha256(orig[k]).hexdigest() for k, d in (("pet", pet), ("anx", anx)))
        etapa("originais intactos (SHA-256)", intactos)
        cen = {}
        for nome, dados, esperado in (("tarja falsa", sinteticos.anexo_tarja_falsa(), "indicios"),
                                      ("marcação pendente", sinteticos.anexo_marca_pendente(), "indicios"),
                                      ("tarja aplicada", sinteticos.anexo_tarja_aplicada(), "sem_indicios"),
                                      ("arquivo ilegível", sinteticos.corrompido_com_fim(), "inconclusiva")):
            try:
                d = ana.enviar(f"Verificação {nome}.pdf", dados)
                cen[nome] = ana.operar("verificar_tarjas", [d["versao_atual"]["id"]])["resultado"]["estado"]
            except httpx.HTTPStatusError as e:
                cen[nome] = f"recusado no envio ({e.response.status_code})"
            etapa(f"verificar tarjas: {nome}", cen[nome] == esperado or (esperado == "inconclusiva" and cen[nome].startswith("recusado")), estado=cen[nome])
        v = ana.operar("verificar_tarjas", [vid])
        etapa("união sem indícios", v["resultado"]["estado"] == "sem_indicios")
        url_conteudo = f"/api/v1/versoes/{vid}/conteudo"
        negados = [bruno.c.get(url_conteudo).status_code, bruno.c.get(f"/api/v1/versoes/{vid}/miniatura").status_code,
                   bruno.c.get(f"/api/v1/arquivos/{did}").status_code]
        etapa("Bruno sem acesso (conteúdo, miniatura, metadados)", negados == [404, 404, 404], status=negados)
        for rodada in (1, 2):
            comp = ana.c.post(f"/api/v1/arquivos/{did}/compartilhamentos", json={"tipo": "usuario", "alvo_id": ids["bruno"]})
            le = bruno.c.get(url_conteudo)
            ana.c.delete(f"/api/v1/compartilhamentos/{comp.json()['id']}")
            depois = bruno.c.get(url_conteudo).status_code
            etapa(f"compartilhar, ler e revogar (rodada {rodada})", comp.status_code == 201 and le.status_code == 200 and le.content == saida and depois == 404)
        # Google Drive e Microsoft: sem aplicativo OAuth informado pela administração ficam desligados (instalação nova);
        # se ligados, a autorização só pode levar à página oficial de login do provedor.
        oficiais = {"google": "https://accounts.google.com/", "microsoft": "https://login.microsoftonline.com/"}
        nuv = {n["id"]: n["habilitado"] for n in ana.c.get("/api/v1/integracoes/nuvens").json()["provedores"]}
        aut = {n: ana.c.post(f"/api/v1/integracoes/{n}/autorizar") for n in oficiais}
        etapa("Google Drive e Microsoft: desligados sem aplicativo OAuth, ou login só no provedor oficial",
              set(nuv) == set(oficiais) and all((not nuv[n] and aut[n].status_code == 404) or (nuv[n] and aut[n].status_code == 200
                  and aut[n].json()["url"].startswith(oficiais[n])) for n in oficiais),
              habilitados=nuv, autorizar={n: r.status_code for n, r in aut.items()})
        # Assistente de IA (ADR 47): desligado numa instalação nova. Se a administração o ligou com provedor
        # externo, nenhum texto sai sem a confirmação de quem pede (o pedido sem confirmação é recusado antes).
        ia_info = ana.c.get("/api/v1/ia").json()
        pedido = ana.c.post("/api/v1/ia/perguntar", json={"versao_id": vid, "pergunta": "Qual o número do processo?"})
        codigo_ia = pedido.json().get("erro", {}).get("codigo")
        etapa("assistente de IA: desligado por padrão, ou envio externo só com confirmação",
              (not ia_info.get("habilitado") and pedido.status_code == 404 and codigo_ia == "ia_desativada")
              or (ia_info.get("habilitado") and ia_info.get("externo") and pedido.status_code == 409
                  and codigo_ia == "envio_externo_requer_confirmacao")
              or (ia_info.get("habilitado") and not ia_info.get("externo") and pedido.status_code in (200, 502, 503, 504)),
              habilitado=ia_info.get("habilitado"), externo=ia_info.get("externo"), status=pedido.status_code, codigo=codigo_ia)
        # Login único e SCIM (ADR 58): desligados numa instalação nova. Ligados, os botões só levam a caminhos da
        # própria plataforma, os metadados SAML existem só com o SAML configurado e o SCIM exige o token.
        anon = httpx.Client(base_url=a.url, verify=verify, timeout=30)
        sso_info = anon.get("/api/v1/sso/provedores").json()
        provs = {p["id"]: p["url"] for p in sso_info.get("provedores", [])}
        metad = anon.get("/api/v1/sso/saml/metadados")
        scim = anon.get("/scim/v2/ServiceProviderConfig")
        etapa("login único e SCIM: desligados por padrão, ou só com caminhos próprios e token",
              all(u.startswith("/api/v1/sso/") for u in provs.values())
              and (bool(provs) or sso_info.get("senha") == "todos")
              and (metad.status_code == 200) == ("saml" in provs)
              and (scim.status_code == 404 or (scim.status_code == 401 and "Bearer" in scim.headers.get("www-authenticate", ""))),
              provedores=sorted(provs), senha=sso_info.get("senha"), metadados_saml=metad.status_code, scim=scim.status_code)
        anon.close()
        r = ana.c.post("/api/v1/arquivos", files={"arquivo": ("texto.pdf", b"isto nao e um PDF", "application/pdf")})
        etapa("arquivo inválido recusado com erro legível", r.status_code == 422 and "PDF" in r.json()["erro"]["mensagem"],
              codigo=r.json().get("erro", {}).get("codigo"))
        aud = adm.c.get("/api/v1/auditoria/verificar").json()
        etapa("cadeia de auditoria íntegra", aud.get("integra") is True, registros=aud.get("registros"))
    except Exception as e:  # registra a falha e segue para o relatório
        etapa("execução", False, erro=type(e).__name__, detalhe=str(e)[:300])
    rel = RAIZ / "relatorios" / "testes"
    rel.mkdir(parents=True, exist_ok=True)
    quando = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    resultado = "ok" if etapas and all(e["ok"] for e in etapas) else "falha"
    (rel / f"verificacao-implantacao-{quando}.json").write_text(json.dumps(
        {"quando": quando, "url": a.url, "etapas": etapas, "resultado": resultado}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("resultado:", resultado)
    sys.exit(0 if resultado == "ok" else 1)


if __name__ == "__main__":
    main()
