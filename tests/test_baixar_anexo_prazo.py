"""Download de anexo com prazo (15/12/2026).

O "Pagamentos do dia" (PF) ficou parado mais de meia hora em "Baixando e
lendo 67 anexo(s)": o `fetch` de dentro da página não tinha prazo, o servidor
não respondeu e o app esperou para sempre — sem erro, sem log, e o Parar só é
olhado entre um anexo e outro. Com prazo, o anexo que não chega vira "anexo
não lido" (a linha sai com ATENÇÃO) e a leitura segue.
"""
import json
import shutil
import socket
import subprocess
import threading
import time

import pytest

from anexar import mc_api


class _Pagina:
    def __init__(self, respostas):
        self.respostas, self.chamadas = list(respostas), []

    def evaluate(self, js, args):
        self.chamadas.append(args)
        return self.respostas.pop(0)


def _api(pagina):
    api = mc_api.MCApi.__new__(mc_api.MCApi)
    pagina.on = lambda *_a: None
    api._cliente = type("C", (), {"page": pagina})()
    api._pagina_ouvida = pagina
    api._req_anexos = ("https://exemplo.invalid/attachments/v2", {"authorization": "x"})
    return api


def test_pede_o_download_com_prazo():
    p = _Pagina([{"b64": "YWJj"}])
    assert _api(p).baixar_anexo("https://s3.invalid/a.pdf") == b"abc"
    assert p.chamadas[0]["prazoMs"] == mc_api.PRAZO_ANEXO_MS


def test_prazo_estourado_nao_tenta_de_novo_e_vira_nao_lido(monkeypatch):
    diag = []
    monkeypatch.setattr(mc_api, "_diag", diag.append)
    p = _Pagina([{"__erro": mc_api.ERRO_PRAZO}])
    assert _api(p).baixar_anexo("https://s3.invalid/a.pdf") is None
    # Tentar de novo com cabeçalhos dobraria a espera em cada anexo travado.
    assert len(p.chamadas) == 1
    assert "prazo" in diag[0]


def test_erro_http_ainda_tenta_com_cabecalhos():
    p = _Pagina([{"__erro": 403}, {"b64": "YWJj"}])
    assert _api(p).baixar_anexo("https://erp.invalid/a.pdf") == b"abc"
    assert [c["headers"] for c in p.chamadas] == [{}, {"authorization": "x"}]


@pytest.mark.skipif(not shutil.which("node"), reason="sem node na máquina")
def test_js_desiste_quando_o_servidor_nao_responde():
    """O JS de verdade, num servidor que aceita a conexão e nunca responde."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    presos = []
    threading.Thread(target=lambda: presos.append(srv.accept()), daemon=True).start()
    url = f"http://127.0.0.1:{srv.getsockname()[1]}/anexo.pdf"
    roteiro = (f"const f = {mc_api._JS_FETCH_B64};\n"
               f"f({json.dumps({'url': url, 'headers': {}, 'prazoMs': 300})})"
               ".then(r => { console.log(JSON.stringify(r)); process.exit(0); });")
    inicio = time.monotonic()
    try:
        r = subprocess.run(["node", "-e", roteiro], capture_output=True,
                           text=True, timeout=20)
    finally:
        srv.close()
    assert time.monotonic() - inicio < 10
    assert json.loads(r.stdout) == {"__erro": mc_api.ERRO_PRAZO}, r.stderr


def test_api_conta_o_prazo_so_do_ultimo_download(monkeypatch):
    monkeypatch.setattr(mc_api, "_diag", lambda *_a: None)
    p = _Pagina([{"__erro": mc_api.ERRO_PRAZO}, {"b64": "YWJj"}])
    api = _api(p)
    api.baixar_anexo("https://s3.invalid/a.pdf")
    assert api.estourou_prazo()
    api.baixar_anexo("https://s3.invalid/b.pdf")
    assert not api.estourou_prazo()


# ------------------------------------------------- servidor mudo em TODOS
# Revisão do PR: com prazo e o servidor calado em todos, 67 anexos ainda
# davam ~67 min (o Parar só é olhado entre anexos). Três prazos SEGUIDOS
# desistem do resto — todos viram "anexo não lido", o lado seguro.

LEITORES = dict(ler_qr=lambda d, pdf: [], texto_pdf=lambda d: "texto",
                ocr_pdf=lambda d, log=print: "", ocr_imagem=lambda d: "")


class _Mudo:
    """Download que estoura o prazo nas URLs de `mudas`."""
    def __init__(self, mudas):
        self.mudas, self.baixados, self._prazo = set(mudas), [], False

    def baixar(self, url):
        self.baixados.append(url)
        self._prazo = url in self.mudas
        return None if self._prazo else b"%PDF"

    def estourou_prazo(self):
        return self._prazo


def test_tres_prazos_seguidos_desistem_do_resto():
    from pagamentos_dia import leitura_do_dia as ld
    urls = [f"u{i}" for i in range(10)]
    m, avisos = _Mudo(urls), []
    textos, _o, nao_lidos, _q = ld.baixar_textos(
        m.baixar, [(u, True, True) for u in urls], log=avisos.append,
        estourou_prazo=m.estourou_prazo, **LEITORES)
    assert m.baixados == urls[:ld.PRAZOS_PARA_DESISTIR]
    assert nao_lidos == set(urls) and textos == {}
    assert any("não respondeu" in a for a in avisos)


def test_prazo_isolado_nao_desiste():
    from pagamentos_dia import leitura_do_dia as ld
    urls = [f"u{i}" for i in range(6)]
    m = _Mudo({"u0", "u1", "u3", "u4"})      # nunca três seguidos
    _t, _o, nao_lidos, _q = ld.baixar_textos(
        m.baixar, [(u, True, True) for u in urls],
        estourou_prazo=m.estourou_prazo, **LEITORES)
    assert m.baixados == urls
    assert nao_lidos == {"u0", "u1", "u3", "u4"}


def test_aba_de_pagamentos_tambem_desiste(monkeypatch):
    import queue
    import threading
    from types import SimpleNamespace
    from pagamentos_dia import pagamentos_frame as pf

    urls = [f"https://exemplo.invalid/{i}.pdf" for i in range(8)]
    m = _Mudo(urls)
    api = SimpleNamespace(baixar_anexo=m.baixar, estourou_prazo=m.estourou_prazo,
                          garantir_credenciais_anexos=lambda log=None: True)
    dono = pf.PagamentosDiaFrame.__new__(pf.PagamentosDiaFrame)
    dono.anx = SimpleNamespace(api=api, garantir_sessao=lambda log=None: api)
    dono.q = queue.Queue()
    dono._parar = threading.Event()
    dono._log = lambda *_a: None
    dono._anexos_a_ler = lambda _sel: [(u, True, True) for u in urls]
    _t, _o, nao_lidos, _q = dono._baixar_textos([{"id": "L1"}])
    assert len(m.baixados) == pf.leitura_do_dia.PRAZOS_PARA_DESISTIR
    assert nao_lidos == set(urls)
