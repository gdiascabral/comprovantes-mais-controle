# -*- coding: utf-8 -*-
"""O Sicoob lento para abrir não derruba a leitura antes do login, e o
recorte da tela em branco é refeito em vez de virar print vazio.

Em 10/12/2026 a Prova de saldos deu "Timeout 45000ms exceeded" nas 24 contas
do Sicoob sem nem pedir o login: o `goto` da tela de login esperava a página
carregar por inteiro. Na mesma Prova (e em 08 e 09/12) os prints do Inter da
BURITIS e da VXZ saíram como uma faixa branca. Página falsa, sem navegador.
"""
import io

import pytest
from PIL import Image
from playwright.sync_api import TimeoutError as PWTimeout

import util
from extratos_sicoob import sicoob_client as sc


class _Pagina:
    """`goto` que estoura (`falhas` vezes) depois de, ou não, ter saído da aba
    em branco."""

    def __init__(self, falhas=0, chega_no_sicoob=True, url="about:blank"):
        self.falhas = falhas
        self.chega_no_sicoob = chega_no_sicoob
        self.url = url
        self.gotos = []

    def goto(self, url, wait_until=None, timeout=None):
        self.gotos.append((url, wait_until, timeout))
        if self.chega_no_sicoob:
            self.url = url
        if self.falhas:
            self.falhas -= 1
            raise PWTimeout(f"Timeout {timeout}ms exceeded.")


def _cliente(pagina, linhas):
    cli = sc.SicoobClient(log=linhas.append)
    cli.page = pagina
    return cli


def test_abre_o_login_sem_esperar_a_pagina_inteira():
    linhas, p = [], _Pagina()
    _cliente(p, linhas)._abrir_login()
    assert p.gotos == [(sc.cfg.URL_LOGIN, "domcontentloaded", sc.TEMPO_ABRIR_LOGIN)]
    assert sc.TEMPO_ABRIR_LOGIN > sc.TEMPO_PADRAO


def test_lento_mas_ja_no_sicoob_segue_para_o_login():
    """O caso de 10/12: a tela está no Chrome, só não terminou de carregar."""
    linhas, p = [], _Pagina(falhas=1)
    _cliente(p, linhas)._abrir_login()
    assert len(p.gotos) == 1
    assert any("lento" in l for l in linhas)


def test_sem_resposta_tenta_de_novo_e_entao_para_com_recado():
    linhas, p = [], _Pagina(falhas=2, chega_no_sicoob=False)
    with pytest.raises(sc.ChromeNaoAbriu) as erro:
        _cliente(p, linhas)._abrir_login(tempo=1000)
    assert len(p.gotos) == 2
    assert "não abriu" in str(erro.value)
    assert "Timeout" not in str(erro.value)


def test_segunda_tentativa_que_abre_basta():
    linhas, p = [], _Pagina(falhas=1, chega_no_sicoob=False)

    def goto(url, wait_until=None, timeout=None):
        p.gotos.append(url)
        if len(p.gotos) == 1:
            raise PWTimeout("Timeout")
        p.url = url

    p.goto = goto
    _cliente(p, linhas)._abrir_login()
    assert len(p.gotos) == 2


def test_ja_no_sicoob_nao_navega():
    """Sessão aberta no perfil: recarregar o login a derrubaria."""
    p = _Pagina(url="https://ib.sicoob.com.br/sicoobnet/ib/#/home")
    _cliente(p, [])._abrir_login()
    assert p.gotos == []


def test_aguardar_login_usa_a_abertura_tolerante():
    import inspect
    fonte = inspect.getsource(sc.SicoobClient.aguardar_login)
    assert "_abrir_login" in fonte
    assert "goto(" not in fonte


# ------------------------------------------------------------ recorte em branco

def _png(cor_de_fundo, com_texto):
    img = Image.new("RGB", (200, 100), cor_de_fundo)
    if com_texto:
        img.paste((0, 0, 0), (10, 10, 60, 30))
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


class _Elemento:
    def bounding_box(self):
        return {"x": 0, "y": 0, "width": 100, "height": 50}


class _PaginaQuePinta:
    """Os `brancas` primeiros prints saem sem o elemento desenhado."""

    def __init__(self, brancas):
        self.brancas = brancas
        self.prints = 0
        self.esperas = 0

    def evaluate(self, _js):
        return 1

    def screenshot(self):
        self.prints += 1
        return _png("white", com_texto=self.prints > self.brancas)

    def wait_for_timeout(self, _ms):
        self.esperas += 1


def test_em_branco():
    assert util.em_branco(Image.new("RGB", (5, 5), "white"))
    assert util.em_branco(Image.new("RGB", (5, 5), (30, 30, 30)))
    assert util.em_branco(None)
    img = Image.new("RGB", (5, 5), "white")
    img.putpixel((2, 2), (0, 0, 0))
    assert not util.em_branco(img)


def test_recorte_em_branco_e_refeito():
    p = _PaginaQuePinta(brancas=2)
    pedaco, x = util.recorte_da_tela(p, _Elemento())
    assert not util.em_branco(pedaco)
    assert p.prints == 3 and p.esperas == 2
    assert x == 0


def test_recorte_que_nunca_pinta_devolve_none():
    """Quem chamou cai no print da tela inteira, nunca numa faixa branca."""
    p = _PaginaQuePinta(brancas=99)
    assert util.recorte_da_tela(p, _Elemento()) is None
    assert p.prints == util.TENTATIVAS_RECORTE


def test_recorte_pintado_de_primeira_nao_espera():
    p = _PaginaQuePinta(brancas=0)
    assert util.recorte_da_tela(p, _Elemento()) is not None
    assert p.prints == 1 and p.esperas == 0
