"""Observabilidade (OBS-03, ADR 61): rastreamento distribuído no formato do OpenTelemetry (OTLP/HTTP em JSON),
desligado por padrão, com atributos só de uma lista fechada e envio externo recusado sem decisão da administração;
métricas de cada servidor do conjunto pelo sinal de vida (ADR 60); painel do Grafana e regras de alerta conferidos
contra as métricas que a plataforma publica de verdade."""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import httpx
import pytest
import yaml

from autospdf import observabilidade as obs
from autospdf import servidores
from autospdf.adaptadores.stirling import Stirling
from autospdf.armazenamento import Armazenamento, DestinoLocal

RAIZ = Path(__file__).resolve().parents[2]
OBS = RAIZ / "implantacao" / "observabilidade"
NOME_SENTINELA = "PecaSigilosaCliente9137"


class Coletor:
    """Coletor OTLP/HTTP simulado: guarda cada pedido recebido em /v1/traces."""

    def __init__(self, status: int = 200, falhar: bool = False) -> None:
        self.pedidos: list[dict] = []
        self.cabecalhos: list[dict] = []
        self.status = status
        self.falhar = falhar

    def __call__(self, pedido: httpx.Request) -> httpx.Response:
        if self.falhar:
            raise httpx.ConnectError("coletor fora do ar", request=pedido)
        assert pedido.method == "POST" and pedido.url.path == "/v1/traces"
        self.cabecalhos.append(dict(pedido.headers))
        self.pedidos.append(json.loads(pedido.content))
        return httpx.Response(self.status, json={})

    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def trechos(self) -> list[dict]:
        return [s for p in self.pedidos for rs in p["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]

    def recursos(self) -> list[dict]:
        return [rs["resource"] for p in self.pedidos for rs in p["resourceSpans"]]


def _privado(host, porta, *a, **k):
    return [(2, 1, 6, "", ("10.0.0.7", porta))]


def _publico(host, porta, *a, **k):
    return [(2, 1, 6, "", ("93.184.216.34", porta))]


def _rastreador(coletor: Coletor, endpoint: str = "http://coletor:4318", **kw) -> obs.Rastreador:
    return obs.Rastreador(endpoint, recurso={"service.instance.id": "teste", "autospdf.servidor": "srv-teste"},
                          transporte=coletor.transporte(), resolver=kw.pop("resolver", _privado), **kw)


def _attrs(trecho: dict) -> dict:
    out = {}
    for a in trecho.get("attributes", []):
        v = a["value"]
        out[a["key"]] = v.get("stringValue", v.get("intValue", v.get("boolValue", v.get("doubleValue"))))
    return out


# ------------------------------------------------------------------ contexto W3C
def test_traceparent_ler_e_escrever():
    c = obs.Contexto.ler("00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01")
    assert c and c.trace_id == "4bf92f3577b34da6a3ce929d0e0e4736" and c.span_id == "00f067aa0ba902b7" and c.amostrado
    assert c.traceparent == "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    assert obs.Contexto.ler("00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-00").amostrado is False
    for ruim in ("", "lixo", "00-" + "0" * 32 + "-00f067aa0ba902b7-01", "00-4bf92f3577b34da6a3ce929d0e0e4736-" + "0" * 16 + "-01",
                 "ff-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01", "00-4BF92F3577B34DA6A3CE929D0E0E4736-00f067aa0ba902b7-01",
                 "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01-extra", None):
        assert obs.Contexto.ler(ruim) is None, ruim


# ------------------------------------------------------------------ desligado por padrão
def test_rastreamento_desligado_por_padrao(config, estado):
    assert config.otel_endpoint == "" and config.otel_envio_externo is False
    r = obs.Rastreador.da_config(config, recurso={})
    assert r.ligado is False
    with r.trecho("GET /x", "servidor") as t:
        t.atributo("http.route", "/x")
        assert obs.traceparent() is None and obs.cabecalhos() == {}
    assert r.exportar() == 0 and r.contadores["exportados"] == 0
    assert estado.rastreador.ligado is False


# ------------------------------------------------------------------ atributos só da lista fechada
def test_atributos_fora_da_lista_ou_com_texto_livre_sao_descartados():
    col = Coletor()
    r = _rastreador(col)
    with r.trecho("trabalho unir", "consumidor") as t:
        t.atributo("autospdf.operacao", "unir")
        t.atributo("documento.nome", "Contrato Cliente.pdf")          # chave fora da lista
        t.atributo("enduser.id", "Cliente_9137")                         # chave fora da lista, mesmo com valor simples
        t.atributo("autospdf.erro.codigo", "Contrato do João")          # valor com texto livre
        t.atributo("autospdf.erro.codigo", "x" * 500)                   # valor longo demais
        t.atributo("http.response.status_code", 200)
        t.erro(ValueError("Arquivo do cliente Fulano corrompido"))
    assert r.exportar() == 1
    s = col.trechos()[0]
    a = _attrs(s)
    assert a == {"autospdf.operacao": "unir", "http.response.status_code": "200", "error.type": "ValueError"}
    assert s["status"]["code"] == 2 and "message" not in s["status"]
    assert r.contadores["atributos_descartados"] == 4
    texto = json.dumps(col.pedidos)
    assert "Fulano" not in texto and "Contrato" not in texto and "João" not in texto and "Cliente_9137" not in texto


def test_formato_otlp_json_com_pai_e_filho():
    col = Coletor()
    r = _rastreador(col)
    with r.trecho("POST /api/v1/operacoes/{op_id}", "servidor") as pai:
        tp = obs.traceparent()
        assert tp and tp.startswith("00-" + pai.contexto.trace_id)
        assert obs.cabecalhos() == {"traceparent": tp}
        with obs.filho("POST /api/v1/general/rotate-pdf", "cliente", {"autospdf.componente": "nucleo"}):
            pass
    assert obs.traceparent() is None
    assert r.exportar() == 2
    pedido = col.pedidos[0]
    assert col.cabecalhos[0]["content-type"] == "application/json"
    recurso = {a["key"]: a["value"]["stringValue"] for a in pedido["resourceSpans"][0]["resource"]["attributes"]}
    assert recurso["service.name"] == "autospdf" and recurso["autospdf.servidor"] == "srv-teste" and "service.version" in recurso
    filho, raiz = sorted(col.trechos(), key=lambda s: "parentSpanId" not in s)
    assert raiz["kind"] == 2 and filho["kind"] == 3
    assert filho["traceId"] == raiz["traceId"] and filho["parentSpanId"] == raiz["spanId"]
    assert re.fullmatch(r"[0-9a-f]{32}", raiz["traceId"]) and re.fullmatch(r"[0-9a-f]{16}", raiz["spanId"])
    assert int(raiz["endTimeUnixNano"]) >= int(filho["endTimeUnixNano"]) >= int(filho["startTimeUnixNano"]) >= int(raiz["startTimeUnixNano"])


def test_filho_nao_termina_depois_do_pai_com_relogio_em_saltos(monkeypatch):
    """No Windows o relógio de parede anda em saltos de ~15 ms: um filho que lesse o relógio depois de um salto parecia
    terminar depois do pai (falha intermitente da suíte). O filho mede pelo relógio do pai; só a raiz lê o de parede."""
    col = Coletor()
    r = _rastreador(col)
    saltos = iter(range(1_800_000_000_000_000_000, 1_900_000_000_000_000_000, 15_600_000))
    monkeypatch.setattr(obs.time, "time_ns", lambda: next(saltos))
    with r.trecho("GET /api/v1/arquivos", "servidor"):
        with obs.filho("consulta", "interno"):
            with r.trecho("neto", "interno"):
                pass
    monkeypatch.undo()
    assert r.exportar() == 3
    por_nome = {t["name"]: t for t in col.trechos()}
    raiz, filho, neto = por_nome["GET /api/v1/arquivos"], por_nome["consulta"], por_nome["neto"]
    for de_fora, de_dentro in ((raiz, filho), (filho, neto)):
        assert int(de_fora["startTimeUnixNano"]) <= int(de_dentro["startTimeUnixNano"]) <= int(de_dentro["endTimeUnixNano"]) <= int(de_fora["endTimeUnixNano"])
    assert int(raiz["endTimeUnixNano"]) - int(raiz["startTimeUnixNano"]) < 15_600_000   # o salto não entrou em nada


def test_pai_vindo_da_fila_e_amostragem():
    col = Coletor()
    r = _rastreador(col)
    with r.trecho("trabalho", "consumidor", pai="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"):
        pass
    with r.trecho("trabalho", "consumidor", pai="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-00"):
        assert obs.traceparent().endswith("-00")       # não amostrado: o contexto segue, nada é gravado
    with r.trecho("trabalho", "consumidor", pai="lixo"):  # pai inválido: começa um rastro novo
        pass
    r.exportar()
    ts = col.trechos()
    assert len(ts) == 2
    assert ts[0]["traceId"] == "4bf92f3577b34da6a3ce929d0e0e4736" and ts[0]["parentSpanId"] == "00f067aa0ba902b7"
    assert "parentSpanId" not in ts[1]
    nenhum = _rastreador(Coletor(), amostra=0.0)
    with nenhum.trecho("x", "servidor"):
        assert obs.traceparent().endswith("-00")
    assert nenhum.exportar() == 0


# ------------------------------------------------------------------ envio externo
def test_coletor_publico_recusado_sem_envio_externo():
    col = Coletor()
    r = _rastreador(col, "https://coletor.exemplo.com", resolver=_publico)
    with r.trecho("x", "servidor"):
        pass
    assert r.exportar() == 0 and col.pedidos == []
    assert r.contadores["descartados"] == 1 and r.ultimo_erro == "endereco_externo"

    http_publico = _rastreador(col, "http://coletor.exemplo.com", resolver=_publico, envio_externo=True)
    with http_publico.trecho("x", "servidor"):
        pass
    assert http_publico.exportar() == 0 and http_publico.ultimo_erro == "http_externo"   # fora da rede interna, só https

    liberado = _rastreador(col, "https://coletor.exemplo.com", resolver=_publico, envio_externo=True)
    with liberado.trecho("x", "servidor"):
        pass
    assert liberado.exportar() == 1 and len(col.pedidos) == 1


def test_coletor_fora_do_ar_nao_afeta_quem_usa():
    col = Coletor(falhar=True)
    r = _rastreador(col, max_fila=3)
    for _ in range(5):
        with r.trecho("x", "servidor"):
            pass
    assert r.contadores["descartados"] == 2                 # fila cheia: os mais novos ficam de fora
    assert r.exportar() == 0
    assert r.contadores["descartados"] == 5 and r.ultimo_erro == "coletor_indisponivel"


def test_exportador_em_segundo_plano_e_descarga_final():
    col = Coletor()
    r = _rastreador(col, intervalo_s=60)
    parar = threading.Event()
    t = r.iniciar(parar)
    with r.trecho("x", "servidor"):
        pass
    parar.set()
    t.join(timeout=10)
    assert not t.is_alive() and len(col.trechos()) == 1       # o que estava na fila sai no desligamento


# ------------------------------------------------------------------ clientes dos componentes
def test_chamada_ao_nucleo_leva_o_traceparent_e_vira_trecho_cliente():
    vistos = []

    def nucleo(pedido: httpx.Request) -> httpx.Response:
        vistos.append(pedido.headers.get("traceparent"))
        return httpx.Response(200, content=b"%PDF-1.7 resultado", headers={"content-type": "application/pdf"})

    st = Stirling("http://nucleo:8080")
    st._cliente = httpx.Client(transport=httpx.MockTransport(nucleo))
    col = Coletor()
    r = _rastreador(col)
    st.chamar("/api/v1/general/rotate-pdf", [("a.pdf", b"%PDF-1.7")])
    assert vistos == [None]                                    # sem rastro ativo, nenhum cabeçalho
    with r.trecho("trabalho girar", "consumidor") as tr:
        st.chamar("/api/v1/general/rotate-pdf", [(NOME_SENTINELA + ".pdf", b"%PDF-1.7")])
    r.exportar()
    cliente = next(s for s in col.trechos() if s["kind"] == 3)
    assert vistos[1] == f"00-{tr.contexto.trace_id}-{cliente['spanId']}-01"
    a = _attrs(cliente)
    assert a["url.path"] == "/api/v1/general/rotate-pdf" and a["autospdf.componente"] == "nucleo" and a["server.address"] == "nucleo"
    assert a["http.response.status_code"] == "200"
    assert NOME_SENTINELA not in json.dumps(col.pedidos)


# ------------------------------------------------------------------ ponta a ponta na plataforma
def test_rastro_atravessa_web_fila_trabalhador_e_nucleo(estado, contas, pdfs, executor):
    col = Coletor()
    antes = estado.rastreador
    estado.rastreador = _rastreador(col)
    exe = estado.executor()
    try:
        ana = contas["ana"]
        r = ana.enviar(NOME_SENTINELA + ".pdf", pdfs["peticao.pdf"])
        assert r.status_code == 201, r.text
        vid = r.json()["versao_atual"]["id"]
        r = ana.post("/api/v1/operacoes/girar", json={"entradas": [vid], "parametros": {"angulo": 90}})
        assert r.status_code == 202, r.text
        assert exe.executar_pendentes() >= 1
        assert ana.get(f"/api/v1/trabalhos/{r.json()['id']}").json()["estado"] == "concluido"
        estado.rastreador.exportar()
    finally:
        estado.rastreador = antes
    ts = col.trechos()
    servidor = next(s for s in ts if s["kind"] == 2 and s["name"] == "POST /api/v1/operacoes/{op_id}")
    assert _attrs(servidor)["http.route"] == "/api/v1/operacoes/{op_id}" and _attrs(servidor)["http.response.status_code"] == "202"
    trabalho = next(s for s in ts if s["kind"] == 5)
    assert trabalho["name"] == "trabalho girar" and trabalho["traceId"] == servidor["traceId"]
    assert trabalho["parentSpanId"] == servidor["spanId"]
    assert _attrs(trabalho)["autospdf.operacao"] == "girar" and _attrs(trabalho)["autospdf.resultado"] == "concluido"
    nucleo = [s for s in ts if s["kind"] == 3 and _attrs(s).get("autospdf.componente") == "nucleo" and s["traceId"] == trabalho["traceId"]]
    assert nucleo and all(n["parentSpanId"] in {s["spanId"] for s in ts if s["traceId"] == trabalho["traceId"]} for n in nucleo)
    texto = json.dumps(col.pedidos, ensure_ascii=False)
    for proibido in (NOME_SENTINELA, "Ana Teste", "ana@teste.local", contas["senhas"]["ana@teste.local"], "autospdf_sessao"):
        assert proibido not in texto, proibido
    assert "/l/" not in texto


def test_rotas_de_saude_e_metricas_nao_geram_rastro(estado, app, admin):
    col = Coletor()
    antes = estado.rastreador
    estado.rastreador = _rastreador(col)
    try:
        assert admin.get("/saude").status_code == 200
        admin.get("/pronto")
        assert admin.get("/api/v1/metricas").status_code == 200
        assert admin.get("/web/app.js").status_code == 200
        estado.rastreador.exportar()
    finally:
        estado.rastreador = antes
    assert col.trechos() == []


# ------------------------------------------------------------------ métricas por servidor (ADR 60)
def _serie(texto: str, nome: str, **rotulos) -> float | None:
    for linha in texto.splitlines():
        if not linha.startswith(nome + "{") and linha.split(" ")[0] != nome:
            continue
        if all(f'{k}="{v}"' in linha for k, v in rotulos.items()):
            return float(linha.rsplit(" ", 1)[1])
    return None


def test_metricas_de_cada_servidor_vem_do_sinal(estado, admin, banco_vazio, tmp_path):
    assert admin.get("/api/v1/eu").status_code == 200
    estado.no.sinal()
    texto = admin.get("/api/v1/metricas").text
    no = str(estado.no.id)[:8]
    assert _serie(texto, "autospdf_no_apto", no=no, papel=estado.no.papel, servidor=estado.no.servidor) == 1
    assert (_serie(texto, "autospdf_http_requisicoes_total", no=no, classe="2xx") or 0) >= 1
    assert _serie(texto, "autospdf_http_duracao_segundos_count", no=no) >= 1
    assert _serie(texto, "autospdf_http_duracao_segundos_bucket", no=no, le="+Inf") == _serie(texto, "autospdf_http_duracao_segundos_count", no=no)
    assert _serie(texto, "autospdf_no_ultimo_sinal_segundos", no=no) is not None
    assert _serie(texto, "autospdf_pronto", componente="banco") == 1
    assert _serie(texto, "autospdf_rastros_descartados_total", no=no) == 0

    # outro processo do conjunto (um trabalhador em outro servidor), no mesmo banco: aparece com os seus rótulos
    from autospdf.armazenamento import Chaveiro
    ch = Chaveiro.carregar(estado.config.arquivo_chaves)
    med = obs.Medidor()
    med.trabalho("concluido")
    med.trabalho("falhou")
    outro = servidores.No(estado.banco, ch, Armazenamento(DestinoLocal(estado.config.dir_dados), ch), papel="trabalhador",
                          servidor="srv-2", caminho_chaves=estado.config.arquivo_chaves, medidor=med)
    try:
        outro.sinal()
        texto = admin.get("/api/v1/metricas").text
        o = str(outro.id)[:8]
        assert _serie(texto, "autospdf_no_trabalhos_total", no=o, servidor="srv-2", papel="trabalhador", resultado="falhou") == 1
        assert _serie(texto, "autospdf_no_trabalhos_total", no=o, resultado="concluido") == 1
        assert _serie(texto, "autospdf_no_apto", no=o, servidor="srv-2") == 1
    finally:
        outro.encerrar()
    assert _serie(admin.get("/api/v1/metricas").text, "autospdf_no_apto", no=o) is None   # encerrado sai das séries


def test_metricas_sem_nomes(admin, contas, pdfs):
    contas["bruno"].enviar(NOME_SENTINELA + "-2.pdf", pdfs["anexo.pdf"])
    texto = admin.get("/api/v1/metricas").text
    for proibido in (NOME_SENTINELA, "Bruno Teste", "bruno@teste.local", "Contencioso", "Tributário"):
        assert proibido not in texto


# ------------------------------------------------------------------ painel e alertas
def _nomes_de_metricas(expr: str) -> set[str]:
    return set(re.findall(r"\bautospdf_[a-z0-9_]+", expr))


def _base(nome: str) -> str:
    return re.sub(r"_(bucket|sum|count)$", "", nome)


def test_painel_e_regras_usam_so_metricas_publicadas(admin, estado):
    estado.no.sinal()
    texto = admin.get("/api/v1/metricas").text
    # publicada = com amostra ou declarada (# TYPE): uma série sem amostra agora (ex.: uso da cota sem nenhuma cota
    # definida) é válida no formato do Prometheus, e o alerta só não dispara
    publicadas = {_base(l.split("{")[0].split(" ")[0]) for l in texto.splitlines() if l and not l.startswith("#")}
    publicadas |= {l.split()[2] for l in texto.splitlines() if l.startswith("# TYPE ")}
    regras = yaml.safe_load((OBS / "prometheus" / "regras-alerta.yml").read_text(encoding="utf-8"))
    exprs = [r["expr"] for g in regras["groups"] for r in g["rules"]]
    alertas = [r for g in regras["groups"] for r in g["rules"] if "alert" in r]
    assert len(alertas) >= 8 and all(r["annotations"]["summary"] and r["labels"]["severity"] in ("aviso", "critico") for r in alertas)
    painel = json.loads((OBS / "grafana" / "paineis" / "autospdf.json").read_text(encoding="utf-8"))
    alvos = [t["expr"] for p in painel["panels"] for t in p.get("targets", []) if "expr" in t]
    assert painel["uid"] == "autospdf" and len(alvos) >= 12
    usados = {_base(n) for e in exprs + alvos for n in _nomes_de_metricas(e)}
    assert usados and usados <= publicadas, sorted(usados - publicadas)
    fontes = {p["datasource"]["uid"] for p in painel["panels"] if "datasource" in p}
    prov = yaml.safe_load((OBS / "grafana" / "provisionamento" / "datasources" / "fontes.yml").read_text(encoding="utf-8"))
    assert fontes <= {d["uid"] for d in prov["datasources"]}
    prom = yaml.safe_load((OBS / "prometheus" / "prometheus.yml").read_text(encoding="utf-8"))
    jobs = {j["job_name"] for j in prom["scrape_configs"]}
    for e in exprs + alvos:
        for job in re.findall(r'job="([^"]+)"', e):
            assert job in jobs
    autospdf = next(j for j in prom["scrape_configs"] if j["job_name"] == "autospdf")
    assert autospdf["metrics_path"] == "/api/v1/metricas" and autospdf["authorization"]["credentials_file"]
    assert "credentials" not in autospdf["authorization"]          # a chave fica em arquivo, nunca no yml


def test_rastros_do_painel_sem_envio_externo():
    """O conjunto de observabilidade de exemplo fica numa rede interna: nenhum destino de fora da máquina. Só o Grafana
    tem uma porta, publicada em 127.0.0.1, e vem com as consultas a serviços de fora desligadas."""
    compose = yaml.safe_load((RAIZ / "compose.observabilidade.yaml").read_text(encoding="utf-8"))
    base = yaml.safe_load((RAIZ / "compose.yaml").read_text(encoding="utf-8"))
    for nome, s in compose["services"].items():
        if nome in ("plataforma", "trabalhador"):
            env = s.get("environment", {})
            assert env.get("AUTOSPDF_OTEL_ENDPOINT", "").startswith("http://jaeger:")
            assert str(env.get("AUTOSPDF_OTEL_ENVIO_EXTERNO", "false")).lower() == "false"
            # a lista de redes substitui a do compose.yaml: nenhuma rede original pode sumir
            assert set(base["services"][nome]["networks"]) | {"observabilidade"} == set(s["networks"]), nome
            continue
        assert "@sha256:" in s["image"], nome                               # imagens fixadas por digest
        assert s.get("read_only") is True and s.get("cap_drop") == ["ALL"], nome
        for p in s.get("ports", []):
            assert str(p).startswith("127.0.0.1:"), (nome, p)             # só nesta máquina
        assert set(s.get("networks", [])) <= ({"observabilidade", "painel"} if nome == "grafana" else {"observabilidade"}), nome
        assert not s.get("ports") or nome == "grafana", nome
    assert compose["networks"]["observabilidade"].get("internal") is True
    env = compose["services"]["grafana"]["environment"]
    for k in ("GF_ANALYTICS_REPORTING_ENABLED", "GF_ANALYTICS_CHECK_FOR_UPDATES", "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES",
              "GF_NEWS_NEWS_FEED_ENABLED", "GF_SNAPSHOTS_EXTERNAL_ENABLED", "GF_AUTH_ANONYMOUS_ENABLED", "GF_USERS_ALLOW_SIGN_UP"):
        assert str(env[k]).lower() == "false", k
    assert str(env["GF_PLUGINS_PREINSTALL_DISABLED"]).lower() == "true" and "GF_SECURITY_ADMIN_PASSWORD" not in env
    prom = yaml.safe_load((OBS / "prometheus" / "prometheus.yml").read_text(encoding="utf-8"))
    chave = next(j for j in prom["scrape_configs"] if j["job_name"] == "autospdf")["authorization"]["credentials_file"]
    assert chave == "/run/secrets/prometheus_chave" and "prometheus_chave" in compose["services"]["prometheus"]["secrets"]


def test_escopo_metricas_so_le_metricas(app, admin, contas):
    """O Prometheus usa uma chave de administrador com só o escopo "metricas": lê /api/v1/metricas e nada mais. Contas
    sem papel de administrador não criam chaves com esse escopo (nem com "admin")."""
    from fastapi.testclient import TestClient
    r = admin.post("/api/v1/chaves-api", json={"nome": "prometheus", "escopos": ["metricas"]})
    assert r.status_code == 201, r.text
    api, h = TestClient(app), {"Authorization": "Bearer " + r.json()["chave"]}
    m = api.get("/api/v1/metricas", headers=h)
    assert m.status_code == 200 and "autospdf_fila_pendentes" in m.text
    for rota in ("/api/v1/usuarios", "/api/v1/arquivos", "/api/v1/auditoria", "/api/v1/admin/servidores"):
        assert api.get(rota, headers=h).status_code in (403, 404), rota
    outra = admin.post("/api/v1/chaves-api", json={"nome": "leitura", "escopos": ["arquivos:ler"]}).json()["chave"]
    assert api.get("/api/v1/metricas", headers={"Authorization": "Bearer " + outra}).status_code == 403
    ana = contas["ana"]
    for escopos in (["metricas"], ["admin"], ["arquivos:ler", "metricas"]):
        assert ana.post("/api/v1/chaves-api", json={"nome": "x", "escopos": escopos}).status_code == 422, escopos
    assert ana.get("/api/v1/metricas").status_code == 403
