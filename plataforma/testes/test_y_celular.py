"""Envio pelo celular com QR Code (INT-04): sessão curta, só envio, cota, expiração, encerramento e auditoria."""

from __future__ import annotations

from fastapi.testclient import TestClient

from autospdf import celular, sinteticos
from imagem_png import png


def _abrir(u, **corpo):
    r = u.post("/api/v1/envios-celular", json=corpo)
    assert r.status_code == 201, r.text
    s = r.json()
    return s, s["url"].rsplit("/m/", 1)[1]


def _enviar(cel, token, arquivos, nome=""):
    return cel.post(f"/api/v1/celular/{token}/arquivos", data={"nome": nome} if nome else {}, files=[("arquivos", a) for a in arquivos])


def test_fotos_e_pdfs_chegam_na_pasta_do_dono(app, contas, admin):
    ana, bruno = contas["ana"], contas["bruno"]
    s, token = _abrir(ana, pasta="/Do celular", minutos=15)
    assert s["estado"] == "aberto" and s["qr"].startswith("data:image/svg+xml") and s["recebidos"] == []
    assert len(token) >= 40 and "/m/" in s["url"]
    cel = TestClient(app)  # o celular: sem sessão, sem cookie
    assert cel.get(f"/m/{token}").headers["content-type"].startswith("text/html")
    info = cel.get(f"/api/v1/celular/{token}").json()
    assert info["max_fotos"] == celular.MAX_FOTOS and info["envios"] == 0 and "pasta" not in info

    # duas fotos viram um PDF de duas páginas, na conta e na pasta da Ana
    r = _enviar(cel, token, [("1.png", png(600, 800, (200, 30, 30)), "image/png"), ("2.png", png(800, 600, (30, 30, 200)), "image/png")],
                nome="Fotos do celular 21-12-2026 10h00")
    assert r.status_code == 201, r.text
    assert r.json()["recebidos"] == [{"nome": "Fotos do celular 21-12-2026 10h00.pdf", "paginas": 2, "fotos": 2}]
    # um PDF vira um documento com o próprio nome
    r = _enviar(cel, token, [("Contrato assinado.pdf", sinteticos.peticao(), "application/pdf")])
    assert r.status_code == 201 and r.json()["recebidos"][0]["nome"] == "Contrato assinado.pdf"
    docs = {d["nome"]: d for d in ana.post("/api/v1/arquivos/listar", json={"escopo": "meus", "pasta": "/Do celular"}).json()["arquivos"]}
    assert {"Fotos do celular 21-12-2026 10h00.pdf", "Contrato assinado.pdf"} <= set(docs)
    assert all(d["pasta"] == "/Do celular" for d in docs.values())

    # o dono acompanha; outra pessoa não vê a sessão
    vista = ana.get(f"/api/v1/envios-celular/{s['id']}").json()
    assert vista["envios"] == 2 and [x["imagens"] for x in vista["recebidos"]] == [2, 0]
    assert bruno.get(f"/api/v1/envios-celular/{s['id']}").status_code == 404
    assert bruno.delete(f"/api/v1/envios-celular/{s['id']}").status_code == 404

    # formatos: misturar, imagem falsa e arquivo que não é PDF são recusados sem gravar nada
    assert _enviar(cel, token, [("a.png", png(10, 10), "image/png"), ("b.pdf", sinteticos.peticao(), "application/pdf")]).status_code == 422
    assert _enviar(cel, token, [("x.png", b"\x89PNG\r\n\x1a\n" + b"lixo" * 20, "image/png")]).status_code == 422
    assert _enviar(cel, token, [("x.jpg", sinteticos.nao_pdf(), "image/jpeg")]).status_code == 422
    assert ana.get(f"/api/v1/envios-celular/{s['id']}").json()["envios"] == 2

    # o token só envia: não lista nem baixa nada da conta
    assert cel.get("/api/v1/arquivos").status_code == 401
    assert cel.get(f"/api/v1/arquivos/{next(iter(docs.values()))['id']}").status_code == 401

    # encerrado pelo dono: nada mais entra
    assert ana.delete(f"/api/v1/envios-celular/{s['id']}").json()["estado"] == "encerrado"
    assert cel.get(f"/api/v1/celular/{token}").status_code == 404
    assert _enviar(cel, token, [("c.pdf", sinteticos.peticao(), "application/pdf")]).status_code == 404
    assert ana.get(f"/api/v1/envios-celular/{s['id']}").json()["envios"] == 2

    regs = admin.get("/api/v1/auditoria?limite=300").json()["registros"]
    recebidos = [x for x in regs if x["acao"] == "envio_celular.receber" and x["resultado"] == "sucesso"]
    assert len(recebidos) >= 2 and all(x["canal"] == "celular" for x in recebidos)
    assert any(x["acao"] == "envio_celular.receber" and x["resultado"] == "negado" for x in regs)
    assert not any(token in str(x) for x in regs)


def test_expiracao_cota_e_limite_de_sessoes(app, contas, estado):
    carla = contas["carla"]
    cel = TestClient(app)
    s1, t1 = _abrir(carla, minutos=5)
    s2, _ = _abrir(carla)
    s3, _ = _abrir(carla)
    r = carla.post("/api/v1/envios-celular", json={})
    assert r.status_code == 409 and r.json()["erro"]["codigo"] == "limite_envios"
    assert carla.post("/api/v1/envios-celular", json={"minutos": 600}).status_code == 422

    # cota da sessão
    estado.banco.executar("UPDATE envios_celular SET envios = %s WHERE id = %s", (celular.MAX_ENVIOS, s1["id"]))
    r = _enviar(cel, t1, [("a.pdf", sinteticos.peticao(), "application/pdf")])
    assert r.status_code == 429 and r.json()["erro"]["codigo"] == "limite_envios"

    # expirada: some para o celular e libera vaga para outra sessão
    estado.banco.executar("UPDATE envios_celular SET envios = 0, expira_em = now() - interval '1 minute' WHERE id = %s", (s1["id"],))
    assert cel.get(f"/api/v1/celular/{t1}").status_code == 404
    assert _enviar(cel, t1, [("a.pdf", sinteticos.peticao(), "application/pdf")]).status_code == 404
    assert carla.get(f"/api/v1/envios-celular/{s1['id']}").json()["estado"] == "expirado"
    _abrir(carla)
    for s in (s2, s3):
        carla.delete(f"/api/v1/envios-celular/{s['id']}")
    assert cel.get("/api/v1/celular/token-inventado-que-nao-existe").status_code == 404
