"""Limites de tempo dos conversores (PRO-03), vistos pela plataforma.

O prazo do PdfCraft já é coberto em test_a_fluxo_entrega1 e test_r_pdfcraft; os limites de memória, CPU, processos e
disco dos contêineres, e os do processo do PdfCraft no Linux, são conferidos no Docker por scripts/verificar_limites.py.
Aqui: o núcleo que não responde dentro do prazo vira erro "tempo_excedido", sem prender o trabalho."""

from __future__ import annotations

import http.server
import threading
import time

import pytest

from autospdf.adaptadores.stirling import ErroNucleo, Stirling


class _Lento(http.server.BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        time.sleep(3)
        try:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"%PDF-1.7")
        except OSError:
            pass

    def log_message(self, *a):
        pass


@pytest.fixture()
def nucleo_lento():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Lento)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_nucleo_lento_vira_tempo_excedido(nucleo_lento):
    st = Stirling(nucleo_lento, timeout_s=1)
    inicio = time.monotonic()
    with pytest.raises(ErroNucleo) as e:
        st.chamar("/api/v1/general/rotate-pdf", [("a.pdf", b"%PDF-1.7\n%%EOF")], {"angle": "90"})
    assert e.value.codigo == "tempo_excedido"
    assert time.monotonic() - inicio < 2.5  # não espera a resposta do núcleo
