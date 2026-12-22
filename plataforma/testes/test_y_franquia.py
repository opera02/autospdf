"""Regra de créditos do fornecedor (USO-01): o AutosPDF não depende dela.

Pela documentação pública do Stirling (docs/creditos-fornecedor.md), um servidor não vinculado tem 1.000 unidades de
documento por mês para automação, IA e chamadas de API; cada arquivo usa uma unidade a cada 25 páginas ou 5 MB. O núcleo
que compilamos não tem o módulo que mede e cobra, não se vincula à nuvem do fornecedor e não tem saída para a internet.
Este teste passa da franquia com chamadas de API seguidas e confere que nenhuma é recusada."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import httpx

from autospdf import sinteticos
from conftest import URL_NUCLEO

ACIMA_DA_FRANQUIA = 1001


def test_nucleo_sem_conta_licenca_nem_vinculacao():
    cfg = httpx.get(f"{URL_NUCLEO}/api/v1/config/app-config", timeout=30).json()
    assert cfg["accountLinkAvailable"] is False and cfg["premiumEnabled"] is False and cfg["runningEE"] is False
    assert cfg["enableAnalytics"] is False and cfg["shouldShowUpdate"] is False
    assert httpx.get(f"{URL_NUCLEO}/api/v1/account-link/status", timeout=30).status_code == 404  # módulo ausente


def test_franquia_do_fornecedor_nao_se_aplica():
    pdf = sinteticos.anexo()  # 1 página, poucos KB: 1 unidade por chamada na regra do fornecedor

    def girar(i: int) -> int:
        with httpx.Client(timeout=120) as c:
            r = c.post(f"{URL_NUCLEO}/api/v1/general/rotate-pdf", files={"fileInput": (f"f{i}.pdf", pdf, "application/pdf")},
                       data={"angle": "90"})
            return r.status_code if r.content.startswith(b"%PDF") or r.status_code != 200 else -1

    with ThreadPoolExecutor(8) as ex:
        codigos = list(ex.map(girar, range(ACIMA_DA_FRANQUIA)))
    assert codigos.count(200) == ACIMA_DA_FRANQUIA, {c: codigos.count(c) for c in set(codigos)}
