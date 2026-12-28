"""Ambiente de desenvolvimento local, sem Docker: PostgreSQL embutido (pgserver), núcleo já em execução,
pdfcraft-cli compilado e a plataforma em http://127.0.0.1:8000.

Uso:  .venv/Scripts/python scripts/dev_local.py [--novo]
  --novo  apaga banco e dados de desenvolvimento (build/dev) e começa vazio.
  --nuvem-simulada  liga o Google Drive e o Microsoft com os contratos simulados dos testes (testes/nuvem_simulada.py)
                    e troca a página de login dos provedores por uma página local de consentimento. Só para conferir a tela.
  --ia-simulada [local|externo]  liga o assistente de IA com os modelos simulados dos testes (testes/ia_simulada.py):
                    "local" imita um modelo do escritório; "externo" imita a API da Anthropic (pede confirmação a cada envio).
  --pagina-simulada  liga "Página da web em PDF" com o coletor de verdade e o site sintético dos testes
                    (testes/test_z_pagina_web.py): http://site.teste/ abre esse site; nada sai para a rede.
  --icp-simulada  liga a busca da conferência ICP-Brasil com o serviço de verdade e autoridades sintéticas (testes/icp_simulada.py), e
                    grava em build/dev/icp-simulada o pacote de raízes, as LCRs e PDFs assinados para experimentar. As autoridades
                    mudam a cada partida: use com --novo.
  --consultas-simuladas  liga a conferência de jurisprudência e leis pela internet com o serviço de verdade e sites oficiais sintéticos
                    (testes/consultas_simuladas.py), e grava em build/dev/verificacao-simulada documentos para experimentar. Falta ligar a
                    busca em Configurações. Nada sai para a rede.
  --email-simulado  liga as notificações por e-mail com um servidor SMTP simulado (testes/smtp_simulado.py). Nada é entregue: cada mensagem
                    fica em build/dev/emails, em HTML e em texto. Os avisos saem em 10 segundos, em vez de 2 minutos.
  --tsa-simulada  liga o carimbo de tempo com a autoridade simulada dos testes (testes/tsa_simulada.py) em
                    http://127.0.0.1:18318/tsr, endereço que o núcleo local (scripts/nucleo-local.sh) aceita.
  --keycloak-teste  liga o login único (OIDC e SAML) e o SCIM com o Keycloak de teste já no ar
                    (scripts/keycloak_teste.py subir). Com --sso-exclusivo, a senha passa a valer só para administradores.
  --minio-teste     guarda os objetos cifrados no MinIO de teste já no ar (scripts/minio_teste.py subir), com a conta de
                    política mínima, sob autospdf/dev/. Use com --novo ou copie antes: autospdf copiar-objetos --de local --para s3.
  --token-teste     liga a assinatura com o token do servidor (SIG-06) usando o assinador com SoftHSM já no ar
                    (scripts/token_teste.py subir). Nenhum token físico é usado.
A senha do administrador inicial é gerada em build/dev/segredos/admin_senha.txt (não é impressa).
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "plataforma"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--novo", action="store_true")
    ap.add_argument("--porta", type=int, default=8000)
    ap.add_argument("--nuvem-simulada", action="store_true")
    ap.add_argument("--ia-simulada", nargs="?", const="local", choices=("local", "externo"))
    ap.add_argument("--pagina-simulada", action="store_true")
    ap.add_argument("--icp-simulada", action="store_true")
    ap.add_argument("--consultas-simuladas", action="store_true")
    ap.add_argument("--tsa-simulada", action="store_true")
    ap.add_argument("--email-simulado", action="store_true")
    ap.add_argument("--keycloak-teste", action="store_true")
    ap.add_argument("--sso-exclusivo", action="store_true")
    ap.add_argument("--minio-teste", action="store_true")
    ap.add_argument("--token-teste", action="store_true")
    a = ap.parse_args()
    dev = RAIZ / "build" / "dev"
    if a.novo and dev.exists():
        shutil.rmtree(dev)
    (dev / "segredos").mkdir(parents=True, exist_ok=True)
    senha = dev / "segredos" / "admin_senha.txt"
    if not senha.exists():
        senha.write_text(secrets.token_urlsafe(18), encoding="utf-8")

    import pgserver

    srv = pgserver.get_server(dev / "pgdata", cleanup_mode="stop")
    exe = "pdfcraft-cli.exe" if sys.platform == "win32" else "pdfcraft-cli"
    os.environ.update({
        "AUTOSPDF_URL_BANCO": srv.get_uri(),
        "AUTOSPDF_DIR_DADOS": str(dev / "dados"),
        "AUTOSPDF_ARQUIVO_CHAVES": str(dev / "chaves" / "chaves.json"),
        "AUTOSPDF_URL_NUCLEO": os.environ.get("AUTOSPDF_URL_NUCLEO", "http://127.0.0.1:8180"),
        "AUTOSPDF_PDFCRAFT_MODO": "processo",
        "AUTOSPDF_PDFCRAFT_CLI": str(RAIZ / "build" / "pdfcraft-target" / "release" / exe),
        "AUTOSPDF_TRACO": os.environ.get("AUTOSPDF_TRACO") or str(RAIZ / "build" / "traco-target" / "release" / exe.replace("pdfcraft-cli", "autospdf-traco")),
        "AUTOSPDF_QPDF": os.environ.get("AUTOSPDF_QPDF") or "qpdf",   # sem eles, o comprimir só não mostra as opções que os usam
        "AUTOSPDF_URL_PUBLICA": f"http://127.0.0.1:{a.porta}",
        "AUTOSPDF_COOKIE_SEGURO": "false",
        "AUTOSPDF_TRABALHADORES": "2",
        "AUTOSPDF_ADMIN_EMAIL": "admin@exemplo.local",
        "AUTOSPDF_ADMIN_SENHA_ARQUIVO": str(senha),
    })
    if a.nuvem_simulada:
        simular_nuvens(a.porta)
    if a.ia_simulada:
        simular_ia(a.ia_simulada)
    if a.pagina_simulada:
        simular_pagina()
    if a.icp_simulada:
        simular_icp(dev / "icp-simulada")
    if a.consultas_simuladas:
        simular_consultas(dev / "verificacao-simulada")
    if a.email_simulado:
        simular_email(dev / "emails")
    if a.keycloak_teste:
        ligar_keycloak(a.sso_exclusivo)
    if a.minio_teste:
        ligar_minio()
    if a.token_teste:
        ligar_token()
    if a.tsa_simulada:
        sys.path.insert(0, str(RAIZ / "plataforma" / "testes"))
        from tsa_simulada import TsaSimulada

        os.environ["AUTOSPDF_TSA_URL"] = TsaSimulada(porta=18318).iniciar().url
    from autospdf.__main__ import main as cli

    cli(["servidor", "--host", "127.0.0.1", "--porta", str(a.porta)])


def ligar_keycloak(exclusivo: bool) -> None:
    """Variáveis do login único a partir de build/dev/keycloak-teste/ambiente.json (os segredos ficam nos arquivos)."""
    import json

    arquivo = RAIZ / "build" / "dev" / "keycloak-teste" / "ambiente.json"
    if not arquivo.exists():
        sys.exit("Keycloak de teste fora do ar: rode antes  .venv/Scripts/python scripts/keycloak_teste.py subir")
    amb = json.loads(arquivo.read_text(encoding="utf-8"))
    o, s = amb["oidc"], amb["saml"]
    os.environ.update({
        "AUTOSPDF_OIDC_EMISSOR": o["emissor"], "AUTOSPDF_OIDC_CLIENT_ID": o["client_id"],
        "AUTOSPDF_OIDC_CLIENT_SECRET_ARQUIVO": o["segredo_arquivo"], "AUTOSPDF_OIDC_NOME": "Keycloak (teste)",
        "AUTOSPDF_SAML_IDP_ENTIDADE": s["idp_entidade"], "AUTOSPDF_SAML_IDP_URL": s["idp_url"],
        "AUTOSPDF_SAML_IDP_CERT_ARQUIVO": s["idp_cert_arquivo"], "AUTOSPDF_SAML_SP_ENTIDADE": s["sp_entidade"],
        "AUTOSPDF_SAML_SP_CHAVE_ARQUIVO": s["sp_chave_arquivo"], "AUTOSPDF_SAML_SP_CERT_ARQUIVO": s["sp_cert_arquivo"],
        "AUTOSPDF_SAML_NOME": "Keycloak por SAML (teste)", "AUTOSPDF_SCIM": "true",
        "AUTOSPDF_SSO_EXCLUSIVO": "true" if exclusivo else "false",
    })


def ligar_minio() -> None:
    """Variáveis do armazenamento S3 a partir de build/dev/minio-teste/ambiente.json (o segredo fica no arquivo)."""
    import json

    arquivo = RAIZ / "build" / "dev" / "minio-teste" / "ambiente.json"
    if not arquivo.exists():
        sys.exit("MinIO de teste fora do ar: rode antes  .venv/Scripts/python scripts/minio_teste.py subir")
    amb = json.loads(arquivo.read_text(encoding="utf-8"))
    os.environ.update({
        "AUTOSPDF_ARMAZENAMENTO": "s3", "AUTOSPDF_S3_ENDPOINT": amb["endpoint"], "AUTOSPDF_S3_BALDE": amb["balde"],
        "AUTOSPDF_S3_REGIAO": amb["regiao"], "AUTOSPDF_S3_CHAVE_ACESSO": amb["plataforma"]["chave"],
        "AUTOSPDF_S3_SEGREDO_ARQUIVO": amb["plataforma"]["segredo_arquivo"], "AUTOSPDF_S3_PREFIXO": amb["prefixo_permitido"] + "dev/",
        "AUTOSPDF_S3_ENDERECOS_PRIVADOS": "true", "AUTOSPDF_S3_CA": amb["ca"],
    })


def ligar_token() -> None:
    """Variáveis do assinador de teste a partir de build/dev/token-teste/ambiente.json (o segredo fica no arquivo)."""
    import json

    arquivo = RAIZ / "build" / "dev" / "token-teste" / "ambiente.json"
    if not arquivo.exists():
        sys.exit("Token de teste fora do ar: rode antes  .venv/Scripts/python scripts/token_teste.py subir")
    amb = json.loads(arquivo.read_text(encoding="utf-8"))
    os.environ.update({"AUTOSPDF_URL_ASSINADOR": amb["url"], "AUTOSPDF_ASSINADOR_TOKEN_ARQUIVO": amb["segredo_arquivo"]})


def simular_email(pasta: Path) -> None:
    sys.path.insert(0, str(RAIZ / "plataforma" / "testes"))
    from autospdf import notificacoes
    from smtp_simulado import SmtpSimulado

    pasta.mkdir(parents=True, exist_ok=True)

    class Caixa(list):
        def append(self, m: dict) -> None:
            super().append(m)
            for tipo, fim in (("html", "html"), ("plain", "txt")):
                (pasta / f"{len(self):03d}-{m['para'][0].split('@')[0]}.{fim}").write_text(
                    f"<!-- {m['mensagem']['Subject']} -->\n" + m["mensagem"].get_body((tipo,)).get_content(), encoding="utf-8")

    s = SmtpSimulado().iniciar()
    s.mensagens = Caixa()
    os.environ.update({"AUTOSPDF_SMTP_SERVIDOR": "127.0.0.1", "AUTOSPDF_SMTP_PORTA": str(s.porta), "AUTOSPDF_SMTP_USUARIO": "autospdf",
                       "AUTOSPDF_SMTP_SENHA": secrets.token_urlsafe(16), "AUTOSPDF_SMTP_REMETENTE": "AutosPDF <avisos@exemplo.local>", "AUTOSPDF_SMTP_CA": s.ca})
    notificacoes.ESPERA_S, notificacoes.INTERVALO_PESSOA_S = 10, 0
    iniciar = notificacoes.iniciar
    notificacoes.iniciar = lambda banco, config, parar: iniciar(banco, config, parar, 5)


def simular_nuvens(porta: int) -> None:
    """Provedores simulados em memória (as conexões se perdem ao reiniciar). Nada sai para a rede."""
    sys.path.insert(0, str(RAIZ / "plataforma" / "testes"))
    from html import escape
    from urllib.parse import urlencode

    from fastapi.responses import HTMLResponse, RedirectResponse

    import autospdf.app as modulo_app
    from autospdf.adaptadores import nuvem
    from nuvem_simulada import GoogleSimulado, MicrosoftSimulado, transporte

    sims = {"google": GoogleSimulado(), "microsoft": MicrosoftSimulado()}
    for nome, s in sims.items():
        os.environ.update({f"AUTOSPDF_{nome.upper()}_CLIENT_ID": s.client_id, f"AUTOSPDF_{nome.upper()}_CLIENT_SECRET": s.client_secret,
                           f"AUTOSPDF_{nome.upper()}_EXPORTAR": "true"})
    os.environ["AUTOSPDF_MICROSOFT_TENANT"] = sims["microsoft"].locatario
    rede = transporte(*sims.values())
    original_url = nuvem.OAuth.url_autorizacao

    def url_local(self, *args, **kw):
        real = original_url(self, *args, **kw)
        return f"http://127.0.0.1:{porta}/_simulador/{self.provedor}/autorizar?" + real.split("?", 1)[1]
    nuvem.OAuth.url_autorizacao = url_local
    criar_original = modulo_app.criar_app

    def criar_app(*args, **kw):
        app = criar_original(*args, **kw)

        @app.middleware("http")
        async def injetar(request, chamar):
            e = getattr(app.state, "st", {}).get("e")
            if e is not None and e.transporte_nuvem is None:
                e.transporte_nuvem = rede
            return await chamar(request)

        @app.get("/_simulador/{provedor}/autorizar", include_in_schema=False)
        def consentimento(provedor: str, request: __import__("fastapi").Request):
            q = str(request.url.query)
            estado = escape(request.query_params.get("state", ""))
            recusar = f"/api/v1/integracoes/{provedor}/retorno?" + urlencode({"error": "access_denied", "state": request.query_params.get("state", "")})
            return HTMLResponse(
                '<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8"><title>Provedor simulado</title>'
                '<link rel="stylesheet" href="/web/tokens.css"><link rel="stylesheet" href="/web/estilo.css"></head>'
                f'<body><main class="retorno-nuvem"><h1>{escape(provedor)} (simulado)</h1>'
                f'<p>O AutosPDF pede acesso aos arquivos da conta de teste. Escopos: {escape(request.query_params.get("scope", ""))}</p>'
                f'<p><a href="/_simulador/{escape(provedor)}/permitir?{escape(q)}">Permitir</a> · <a href="{escape(recusar)}">Recusar</a></p>'
                f'<p class="sutil">state: {estado[:8]}…</p></main></body></html>')

        @app.get("/_simulador/{provedor}/permitir", include_in_schema=False)
        def permitir(provedor: str, request: __import__("fastapi").Request):
            conta = "pessoa@exemplo.com" if provedor == "google" else "pessoa@contoso.com"
            volta = sims[provedor].consentir("https://simulado/?" + str(request.url.query), conta)
            return RedirectResponse(f"/api/v1/integracoes/{provedor}/retorno?" + urlencode(volta), status_code=302)
        return app
    modulo_app.criar_app = criar_app


def simular_pagina() -> None:
    """Coletor de verdade (ADR 70), com a resolução de nomes e a conexão trocadas pelas do site sintético dos testes."""
    sys.path.insert(0, str(RAIZ / "plataforma" / "testes"))
    import threading
    from http.server import ThreadingHTTPServer

    from autospdf import coletor
    from test_z_pagina_web import Site, _resolver, conectar_ao

    os.environ["AUTOSPDF_COLETOR_TOKEN"] = secrets.token_urlsafe(32)
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    servico = coletor.criar_servidor(0, "127.0.0.1", lambda: coletor.Buscador(resolver=_resolver, conectar=conectar_ao(site.server_address[1])))
    for s in (site, servico):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    os.environ["AUTOSPDF_URL_COLETOR"] = f"http://127.0.0.1:{servico.server_address[1]}"


def simular_icp(pasta: Path) -> None:
    """Serviço de busca de verdade (ADR 84), com a resolução de nomes e a conexão trocadas pelas do repositório sintético dos testes."""
    sys.path.insert(0, str(RAIZ / "plataforma" / "testes"))
    import threading
    from http.server import ThreadingHTTPServer

    import icp_simulada as sim
    from autospdf import icp_rede
    from test_z_icp_brasil import LIBERADOS, NOMES, PUBLICO, Repositorio, _buscador

    m = sim.Mundo()
    titular = m.ac2.emitir()
    pacote, conferencia = sim.pacote_zip(m.raiz, m.ac1, m.ac2, m.tempo)
    govbr, conferencia_govbr = sim.pacote_p7b(m.gov_raiz, m.gov)
    boa = sim.assinar(titular)
    arquivos = {"raizes.zip": pacote, "raizes-sha512.txt": conferencia.encode(), "govbr.p7b": govbr, "govbr-sha512.txt": conferencia_govbr.encode(),
                "raiz.crl": m.raiz.lcr(), "ac1.crl": m.ac1.lcr(), "ac2.crl": m.ac2.lcr(), "boa.pdf": boa, "adulterada.pdf": sim.adulterar(boa),
                "govbr.pdf": sim.assinar(m.gov.emitir("PESSOA DO GOVBR")), "de-fora.pdf": sim.assinar(m.estranha.emitir("DE FORA"))}
    pasta.mkdir(parents=True, exist_ok=True)
    for nome, dados in arquivos.items():
        (pasta / nome).write_bytes(dados)
    Repositorio.conteudo = {f"/{n}": d for n, d in arquivos.items() if n.endswith(".crl")} | {
        "/credenciadas/CertificadosAC-ICP-Brasil/ACcompactado.zip": pacote, "/credenciadas/CertificadosAC-ICP-Brasil/hashsha512.txt": conferencia.encode()}
    NOMES["acraiz.icpbrasil.gov.br"] = [PUBLICO]
    icp_rede.PACOTES = {k: tuple(u.replace("https:", "http:").replace("ACcompactadox", "ACcompactado").replace("hashsha512x", "hashsha512") for u in v)
                        for k, v in icp_rede.PACOTES.items()}
    repositorio = ThreadingHTTPServer(("127.0.0.1", 0), Repositorio)
    os.environ["AUTOSPDF_ICP_TOKEN"] = secrets.token_urlsafe(32)
    servico = icp_rede.criar_servidor(0, "127.0.0.1", lambda: _buscador(repositorio.server_address[1], liberados=(*LIBERADOS, "acraiz.icpbrasil.gov.br")))
    for s in (repositorio, servico):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    os.environ["AUTOSPDF_URL_ICP"] = f"http://127.0.0.1:{servico.server_address[1]}"


def simular_consultas(pasta: Path) -> None:
    """Serviço de consultas de verdade (ADR 92), com a internet de mentira dos testes no lugar dos sites oficiais."""
    sys.path.insert(0, str(RAIZ / "plataforma" / "testes"))
    import threading

    import consultas_simuladas as sim
    from autospdf.consultas import servico
    from autospdf.consultas.guarda import Guarda

    internet = sim.Internet()
    sim.oficiais(internet)
    pasta.mkdir(parents=True, exist_ok=True)
    for nome, dados in sim.documentos().items():
        (pasta / nome).write_bytes(dados)
    os.environ["AUTOSPDF_CONSULTAS_TOKEN"] = secrets.token_urlsafe(32)
    s = servico.criar_servidor(0, "127.0.0.1", internet.rede(servico.todas_as_fontes()[1], dormir=lambda s: None), Guarda(None))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    os.environ["AUTOSPDF_URL_CONSULTAS"] = f"http://127.0.0.1:{s.server_address[1]}"


def simular_ia(tipo: str) -> None:
    """Modelo simulado, determinístico e em memória: nada sai para a rede."""
    sys.path.insert(0, str(RAIZ / "plataforma" / "testes"))
    import socket

    import autospdf.app as modulo_app
    from ia_simulada import AnthropicSimulado, ModeloLocalSimulado

    if tipo == "local":
        sim = ModeloLocalSimulado()
        os.environ.update({"AUTOSPDF_IA_PROVEDOR": "local", "AUTOSPDF_IA_URL": sim.url, "AUTOSPDF_IA_MODELO": sim.modelo})
    else:
        sim = AnthropicSimulado()
        os.environ.update({"AUTOSPDF_IA_PROVEDOR": "anthropic", "AUTOSPDF_IA_ENVIO_EXTERNO": "true", "AUTOSPDF_IA_CHAVE": sim.chave})
    criar_original = modulo_app.criar_app

    def criar_app(*args, **kw):
        app = criar_original(*args, **kw)

        @app.middleware("http")
        async def injetar(request, chamar):
            e = getattr(app.state, "st", {}).get("e")
            if e is not None and e.transporte_ia is None and e.http_ia is None:
                if tipo == "local":
                    e.transporte_ia = sim.transporte()
                    e.resolver_ia = lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 0))]
                else:
                    e.http_ia = sim.http_client()
            return await chamar(request)
        return app
    modulo_app.criar_app = criar_app


if __name__ == "__main__":
    main()
