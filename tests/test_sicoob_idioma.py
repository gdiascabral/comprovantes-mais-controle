# -*- coding: utf-8 -*-
"""O Chrome do Sicoob abre SEMPRE em português do Brasil — e como Chrome de
verdade, não como navegador de automação.

O Sicoob reconhece o "PC cadastrado" por um retrato que inclui o idioma do
navegador (`navigator.language`). Em 05/10/2026 o perfil do app estava com o
idioma das páginas vazio, o Chrome caiu em pt-PT, e o banco passou a pedir o
cadastro do PC a cada login — provado ao vivo: com pt-PT o "identificar
dispositivo" responde 3 (desconhecido), com pt-BR responde 2 (reconhecido).

Em 07/12/2026 a Cloudflare do Sicoob passou a recusar (403) as chamadas da
página quando o Chrome é aberto pelo Playwright. Desde então o app abre o
chrome.exe e conecta por CDP; o idioma, que era o `locale` do Playwright,
passou a ser gravado no perfil e conferido antes de ir ao banco. Nada aqui
abre navegador.
"""
import json

import pytest

from extratos_sicoob import sicoob_client as sc


# ------------------------------------------------------------- argumentos

def test_argumentos_sem_nada_de_automacao_e_em_pt_br(tmp_path):
    args = sc.argumentos_chrome("chrome.exe", tmp_path, 9411)
    assert args[0] == "chrome.exe"
    assert "--remote-debugging-port=9411" in args
    assert "--remote-debugging-address=127.0.0.1" in args
    assert f"--user-data-dir={tmp_path}" in args
    assert "--lang=pt-BR" in args and "--accept-lang=pt-BR,pt" in args
    assert "--start-maximized" in args
    for proibido in ("--enable-automation", "--no-sandbox", "--disable-extensions",
                     "--headless", "--remote-debugging-pipe"):
        assert not any(a.startswith(proibido) for a in args), proibido


def test_porta_zero_e_recusada_porque_marca_o_chrome_como_robo(tmp_path):
    """Medido em 07/12/2026: `--remote-debugging-port=0` deixa
    `navigator.webdriver` true e a Cloudflare recusa."""
    with pytest.raises(ValueError):
        sc.argumentos_chrome("chrome.exe", tmp_path, 0)


# ------------------------------------------------------------------ idioma

def _perfil(tmp_path, intl):
    (tmp_path / "Default").mkdir()
    arq = tmp_path / "Default" / "Preferences"
    arq.write_text(json.dumps({"intl": intl, "outra": {"chave": 1}}), encoding="utf-8")
    return arq


def test_perfil_em_pt_pt_e_regravado_em_pt_br_sem_mexer_no_resto(tmp_path):
    arq = _perfil(tmp_path, {"accept_languages": "pt-PT,pt,en-US,en",
                             "selected_languages": "pt-PT,pt,en-US,en"})
    assert sc.fixar_idioma_do_perfil(tmp_path) is True
    dados = json.loads(arq.read_text(encoding="utf-8"))
    assert dados["intl"] == {"accept_languages": "pt-BR,pt", "selected_languages": "pt-BR,pt"}
    assert dados["outra"] == {"chave": 1}


def test_perfil_ja_em_pt_br_nao_e_tocado(tmp_path):
    _perfil(tmp_path, {"accept_languages": "pt-BR,pt", "selected_languages": "pt-BR,pt"})
    assert sc.fixar_idioma_do_perfil(tmp_path) is False


def test_perfil_novo_sem_preferences_nao_quebra(tmp_path):
    assert sc.fixar_idioma_do_perfil(tmp_path) is False


# ------------------------------------------------------------ abrir_chrome

class _Proc:
    def __init__(self, saiu=None):
        self.saiu, self.terminado, self.pid = saiu, False, 1234

    def poll(self):
        return self.saiu

    def terminate(self):
        self.terminado = True

    def wait(self, timeout=None):
        return 0


def test_abrir_chrome_espera_a_porta_responder(tmp_path):
    abertos, respostas = [], iter([False, False, True])
    proc, endereco = sc.abrir_chrome(
        tmp_path, exe="chrome.exe", porta=9412,
        popen=lambda args: abertos.append(args) or _Proc(),
        responde=lambda _e: next(respostas), dormir=lambda _s: None)
    assert endereco == "http://127.0.0.1:9412"
    assert "--remote-debugging-port=9412" in abertos[0]


def test_janela_do_sicoob_ja_aberta_vira_recado_claro(tmp_path):
    """O chrome.exe entrega a vez à janela que já usa o perfil e sai."""
    with pytest.raises(sc.ChromeNaoAbriu, match="já está aberto"):
        sc.abrir_chrome(tmp_path, exe="chrome.exe", porta=9413,
                        popen=lambda _a: _Proc(saiu=0),
                        responde=lambda _e: False, dormir=lambda _s: None)


# ------------------------------------------------------- __enter__/fechar

class _Pagina:
    def __init__(self, idioma="pt-BR", robo=False):
        self.idioma, self.robo = idioma, robo

    def evaluate(self, _js):
        return [self.idioma, self.robo]


class _Sessao:
    def __init__(self, browser):
        self.browser = browser

    def send(self, metodo):
        self.browser.enviados.append(metodo)


class _Contexto:
    def __init__(self, pagina):
        self.pages = [pagina]
        self.fechado = False

    def set_default_timeout(self, _ms):
        pass

    def close(self):
        self.fechado = True


class _Browser:
    def __init__(self, pagina):
        self.contexts = [_Contexto(pagina)]
        self.enviados = []

    def new_browser_cdp_session(self):
        return _Sessao(self)

    def close(self):
        pass


class _Chromium:
    def __init__(self, pagina):
        self.browser = _Browser(pagina)
        self.endereco = None
        self.lancou = False

    def connect_over_cdp(self, endereco):
        self.endereco = endereco
        return self.browser

    def launch_persistent_context(self, *_a, **_k):
        self.lancou = True
        raise AssertionError("o Sicoob não abre mais pelo Playwright")


class _Playwright:
    def __init__(self, pagina):
        self.chromium = _Chromium(pagina)

    def start(self):
        return self

    def stop(self):
        pass


def _preparar(monkeypatch, tmp_path, pagina):
    pw = _Playwright(pagina)
    proc = _Proc()
    monkeypatch.setattr(sc, "sync_playwright", lambda: pw)
    monkeypatch.setattr(sc.cfg, "PASTA_PERFIL_CHROME", tmp_path / "perfil")
    monkeypatch.setattr(sc.util, "limpar_historico_de_downloads", lambda _p: False)
    monkeypatch.setattr(sc, "abrir_chrome", lambda _p: (proc, "http://127.0.0.1:9414"))
    return pw, proc


def test_chrome_do_sicoob_abre_como_programa_e_conecta_por_cdp(monkeypatch, tmp_path):
    pw, proc = _preparar(monkeypatch, tmp_path, _Pagina())
    cli = sc.SicoobClient(log=lambda *_a, **_k: None)
    cli.__enter__()
    assert pw.chromium.endereco == "http://127.0.0.1:9414"
    assert not pw.chromium.lancou
    cli.fechar()
    # fecha pelo próprio Chrome, que é quando ele grava cookies no perfil
    assert pw.chromium.browser.enviados == ["Browser.close"]
    assert not proc.terminado


@pytest.mark.parametrize("pagina, erro", [
    (_Pagina(idioma="pt-PT"), sc.IdiomaErrado),
    (_Pagina(robo=True), sc.ChromeNaoAbriu),
])
def test_idioma_errado_ou_marca_de_robo_param_antes_do_banco(monkeypatch, tmp_path,
                                                            pagina, erro):
    pw, _proc = _preparar(monkeypatch, tmp_path, pagina)
    cli = sc.SicoobClient(log=lambda *_a, **_k: None)
    with pytest.raises(erro):
        cli.__enter__()
    # e não deixa o Chrome aberto para trás
    assert pw.chromium.browser.enviados == ["Browser.close"]
    assert cli.page is None
