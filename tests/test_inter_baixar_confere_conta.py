# -*- coding: utf-8 -*-
"""O Baixar comprovantes do Inter confere de QUEM é a conta aberta antes de
baixar. No Inter quem decide a conta é o celular que lê o QR, não o perfil do
Chrome: com a empresa errada escolhida, os comprovantes de uma caíam no lote
da outra. Chrome é dublê; nomes e números fictícios."""
import playwright.sync_api as pw_api
import pytest

from baixar_comprovantes import inter_baixar as m
from baixar_comprovantes import inter_saldo

RAZAO = "EMPRESA FICTICIA SPE LTDA"
CERTO = "Saldo\nR$ 1,00\n123456789\nEMPRESA FICTICIA SPE"
OUTRO = "Saldo\nR$ 1,00\n987654321\nOUTRA FICTICIA LTDA"


class _Pagina:
    """O cabeçalho de cada tela; o corpo traz SEMPRE o nome esperado, como
    contraparte de um Pix."""

    def __init__(self, cabecalhos):
        self.cabecalhos, self.url, self.idas = cabecalhos, "", []

    def goto(self, url, **kw):
        self.url = url
        self.idas.append(url)

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, js, args=None):
        cabecalho = self.cabecalhos.get(self.url, "")
        if args == inter_saldo.SELETOR_AREA_SALDO:
            return cabecalho
        return cabecalho + "\nPix recebido\n" + RAZAO


@pytest.fixture
def rodar(monkeypatch, tmp_path):
    def _rodar(cabecalhos, **kw):
        pagina, feito = _Pagina(cabecalhos), []
        ctx = type("C", (), {"pages": [pagina], "close": lambda self: feito.append("fechou")})()
        chromium = type("B", (), {"launch_persistent_context": lambda self, *a, **k: (
            feito.append("abriu"), ctx)[1]})()

        class _PW:
            def __enter__(self):
                return type("P", (), {"chromium": chromium})()

            def __exit__(self, *a):
                return False
        monkeypatch.setattr(pw_api, "sync_playwright", _PW)
        monkeypatch.setattr(m, "pasta_do_perfil", lambda c: tmp_path / "perfil")
        monkeypatch.setattr(m, "escutar_autorizacao", lambda p: {"valor": "x"})
        monkeypatch.setattr(m, "esperar_login", lambda p, **k: None)
        monkeypatch.setattr(m, "baixar_pix_pela_api",
                            lambda *a, **k: feito.append("pix " + pagina.url))
        monkeypatch.setattr(m, "baixar_2via_pela_api", lambda *a, **k: feito.append("2via"))
        r = m.baixar("ALFA", "01/12/2026", "04/12/2026", tmp_path / "raiz" / "dia",
                     log=lambda s: None, **kw)
        return r, feito, pagina
    return _rodar


def test_outra_empresa_aberta_nao_baixa_nada(rodar, tmp_path):
    r, feito, _ = rodar({m.URL_LOGIN: OUTRO, m.URL_EXTRATO: OUTRO}, razoes=(RAZAO,))
    assert feito == ["abriu", "fechou"]
    assert not r.ok and "OUTRA FICTICIA LTDA" in r.motivo and "celular" in r.motivo
    assert [p for p in (tmp_path / "raiz").rglob("*") if p.is_file()] == []   # nem o registro


def test_empresa_certa_baixa_os_dois_passes_na_tela_do_pix(rodar):
    r, feito, _ = rodar({m.URL_LOGIN: CERTO, m.URL_EXTRATO: CERTO}, razoes=(RAZAO,))
    assert feito == ["abriu", "pix " + m.URL_EXTRATO, "2via", "fechou"] and r.motivo == ""


def test_cabecalho_ilegivel_nas_duas_telas_nao_baixa(rodar):
    r, feito, pagina = rodar({}, razoes=(RAZAO,))
    assert feito == ["abriu", "fechou"] and r.motivo == inter_saldo.SEM_NUMERO
    assert pagina.idas[-1] == inter_saldo.URL_EXTRATO_COMPLETO


def test_tela_inicial_ilegivel_confere_pelo_extrato(rodar):
    """Guarda: a mesma 2ª fonte que a leitura do saldo já usa."""
    r, feito, _ = rodar({inter_saldo.URL_EXTRATO_COMPLETO: CERTO}, razoes=(RAZAO,))
    assert feito == ["abriu", "pix " + m.URL_EXTRATO, "2via", "fechou"] and r.motivo == ""


def test_sem_razao_social_no_cadastro_nem_pede_o_qr(rodar):
    for kw in ({}, {"razoes": ("", " ")}):
        r, feito, _ = rodar({m.URL_LOGIN: CERTO}, **kw)
        assert feito == [] and "razão social" in r.motivo


def test_a_aba_manda_a_razao_social_da_empresa_da_linha(monkeypatch, tmp_path):
    import queue
    import threading
    from types import SimpleNamespace as NS

    from baixar_comprovantes import comprovantes_frame as cf
    from tela_do_dia import prova_na_tela
    empresas = [NS(nome="ALFA", razao_social=RAZAO), NS(nome="BETA", razao_social="BETA LTDA")]
    monkeypatch.setattr(prova_na_tela, "_carregar_cadastros", lambda: (None, empresas, []))
    vistos = []
    monkeypatch.setattr(m, "baixar", lambda conta, *a, razoes=(), **k: (
        vistos.append((conta, razoes)), m.Resultado(conta=conta, motivo="outra empresa"))[1])
    aba = NS(linhas={c: {"banco": "Inter", "conta": c, "empresa": c, "marcada": True}
                     for c in ("ALFA", "BETA", "GAMA")},
             q=queue.Queue(), _parar=threading.Event())
    cf.ComprovantesFrame._fazer_inter(aba, "01/12/2026", "04/12/2026", tmp_path)
    assert vistos == [("ALFA", (RAZAO,)), ("BETA", ("BETA LTDA",)), ("GAMA", ())]
    assert ("log", "  ⚠ Inter ALFA: outra empresa") in list(aba.q.queue)
