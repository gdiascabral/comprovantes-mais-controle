# -*- coding: utf-8 -*-
"""A verificação da Cloudflare na frente do Sicoob não derruba a rodada.

Em 07/12/2026 o Sicoob pôs o desafio "Verificando se você é humano" da
Cloudflare na frente do internet banking (403 + `Cf-Mitigated: challenge`).
A primeira passagem no Chrome do app levou ~2 min. No login o robô já espera
10 min, mas no meio da rodada (troca de conta, extrato) a tela do desafio
fazia o clique estourar em 45 s ou ser lida como "sessão caiu". Página falsa,
sem navegador.
"""
import pytest

from extratos_sicoob import sicoob_client as sc


class _Loc:
    def __init__(self, n):
        self.n = n

    def count(self):
        return self.n


class _Pagina:
    """Fica `voltas` leituras na tela da Cloudflare e depois sai dela."""

    def __init__(self, voltas=0, titulo_desafio="Um momento...", por_elemento=False,
                 erro_no_meio=False):
        self.voltas = voltas
        self.titulo_desafio = titulo_desafio
        self.por_elemento = por_elemento
        self.erro_no_meio = erro_no_meio
        self.esperas = 0
        self.url = "https://ib.sicoob.com.br/sicoobnet/ib/#/home"

    def _no_desafio(self):
        return self.voltas > 0

    def title(self):
        if self.erro_no_meio and self.esperas == 1:
            raise RuntimeError("Execution context was destroyed")
        if self._no_desafio() and not self.por_elemento:
            return self.titulo_desafio
        return "Sicoob | Internet banking"

    def locator(self, sel):
        if sel == sc.SEL_CLOUDFLARE:
            return _Loc(1 if (self._no_desafio() and self.por_elemento) else 0)
        return _Loc(0)

    def wait_for_timeout(self, _ms):
        self.esperas += 1
        if self.voltas > 0:
            self.voltas -= 1


def _cliente(pagina, linhas):
    cli = sc.SicoobClient(log=linhas.append)
    cli.page = pagina
    return cli


def test_sem_desafio_nao_espera_nem_avisa():
    linhas, p = [], _Pagina(voltas=0)
    assert _cliente(p, linhas).esperar_cloudflare() is False
    assert p.esperas == 0 and linhas == []


@pytest.mark.parametrize("titulo", ["Um momento...", "Just a moment..."])
def test_espera_o_desafio_pelo_titulo_e_avisa_a_pessoa(titulo):
    linhas, p = [], _Pagina(voltas=3, titulo_desafio=titulo)
    assert _cliente(p, linhas).esperar_cloudflare() is True
    assert p.esperas == 3
    assert any("Cloudflare" in linha for linha in linhas)


def test_reconhece_o_desafio_pelo_elemento_da_pagina():
    """Sem JavaScript o título é outro ("Captcha"); o elemento é o mesmo."""
    linhas, p = [], _Pagina(voltas=2, por_elemento=True)
    assert _cliente(p, linhas).esperar_cloudflare() is True
    assert p.esperas == 2


def test_leitura_que_falha_no_meio_nao_conta_como_desafio_vencido():
    """A página recarrega quando o desafio passa; um erro de leitura nesse
    instante não pode ser lido como "já saiu"."""
    linhas, p = [], _Pagina(voltas=3, erro_no_meio=True)
    _cliente(p, linhas).esperar_cloudflare()
    assert p.voltas == 0 and p.esperas == 3


def test_desafio_que_nao_termina_para_a_rodada_como_sessao_perdida():
    linhas, p = [], _Pagina(voltas=10_000)
    with pytest.raises(sc.SessaoPerdida) as erro:
        _cliente(p, linhas).esperar_cloudflare(tempo=5_000)
    assert isinstance(erro.value, sc.DesafioCloudflare)
    assert "Cloudflare" in str(erro.value)
    assert p.esperas == 5


def test_conferir_sessao_espera_o_desafio_antes_de_julgar_a_sessao():
    """Na tela do desafio o endereço continua o do banco; depois dela a sessão
    é julgada normalmente."""
    linhas, p = [], _Pagina(voltas=2)
    _cliente(p, linhas)._conferir_sessao()
    assert p.voltas == 0

    p2 = _Pagina(voltas=0)
    p2.url = "https://ib.sicoob.com.br/sicoobnet/ib/#/login"
    with pytest.raises(sc.SessaoPerdida):
        _cliente(p2, [])._conferir_sessao()
